"""H-226 B9 (AC-53, AC-54): Export der Sicherheitsereignisse an das SIEM des Instituts.

Quelle ist die Fachauditkette (``audit_log``): global fortlaufende Nummer und
Hash-Verkettung. Der Worker schickt jeden Eintrag in der Reihenfolge der Kette
als OTLP/HTTP-Log (JSON) an den Sammelpunkt des Instituts:

* **Ziel (AC-53):** nur ``https``, TLS ab 1.2. Vertraut wird allein der CA-Datei
  des Instituts (nicht dem Systemspeicher), der Hostname muss passen; Ares weist
  sich mit einem Client-Zertifikat aus. Weiterleitungen werden nie befolgt.
* **Vollstaendigkeit (AC-54):** Die Position rueckt erst nach bestaetigtem Empfang
  vor (2xx ohne abgewiesene Eintraege). Wiederholungen sind moeglich; Empfaenger
  deduplizieren ueber ``ares.audit.id``. Nummer, Hash und Vorgaenger-Hash stehen in
  jedem Eintrag: Luecken und Umstellungen sind im SIEM erkennbar. Bricht die
  Kette schon in Ares, traegt der Eintrag ``ares.audit.chain_ok=false`` (ERROR).
* **Wiederherstellung:** Nummer und Hash der Position muessen in der Auditkette
  stehen. Fehlt der Eintrag oder traegt die Nummer einen anderen Hash (Datenbank
  auf aelterem Stand, Nummern neu vergeben), sperrt der Export sichtbar mit
  ``cursor_not_in_chain``, bis der Betrieb ``restart`` ausfuehrt.
* **Massgeblich bleibt die Auditkette:** ``reconcile`` vergleicht, was im SIEM
  angekommen ist, mit der Kette und nennt fehlende, veraenderte und erfundene
  Eintraege.
* **Inhalt (AC-25):** nur Nummern, Zeitpunkt, Aktion, Objektart und opake Kennungen;
  nie Namen, Feldwerte, IP-Adressen oder freie Texte.

Ein Ausfall des Ziels haelt das Fachgeschaeft nicht auf (eigener Worker-Thread,
``siem_export_gate=continue``); die Position bleibt stehen und holt spaeter auf.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import logging
import re
import ssl
from datetime import datetime, timezone
from typing import Callable
from urllib.parse import urlsplit

from sqlalchemy.orm import Session

from config import settings
from core.logging_setup import redact
from database import check_worker_fence, system_session
from models.integration import SiemExportState
from models.review import AuditLog

logger = logging.getLogger("ares.siem")

BATCH = 500
MAX_BATCHES_PER_CYCLE = 20
REPORT_MAX_LISTED = 100
CURSOR_NOT_IN_CHAIN = "cursor_not_in_chain"
_USER_AGENT = "Ares-SIEM/1"
# Nur Kennungen dieser Form verlassen Ares; alles andere (Pfade, Dateinamen,
# zusammengesetzte Schluessel) koennte Personenbezug tragen.
_OPAQUE_ID = re.compile(r"[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}|[0-9a-f]{32}|[0-9a-f]{64}")
_TENANT_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")  # Kennung der Firma, kein Personenbezug
_CODE = re.compile(r"[A-Za-z][A-Za-z0-9_.:-]{0,127}")


class SiemDeliveryError(Exception):
    """Zustellung nicht bestaetigt; ``str`` ist eine feste Fehlerklasse ohne Inhalte."""


def _iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _opaque(value: object) -> str:
    text = str(value or "")
    return text if _OPAQUE_ID.fullmatch(text) else ""


def _code(value: object) -> str:
    text = str(value or "")
    return text if _CODE.fullmatch(text) and redact(text) == text else "[nicht exportiert]"


# --- Inhalt -----------------------------------------------------------------------

def export_attributes(row: AuditLog) -> dict[str, str | int]:
    """Fester Inhalt eines Eintrags; ``reconcile`` vergleicht genau diese Felder."""
    tenant = str(row.tenant_id or "")
    return {
        "ares.audit.sequence": int(row.sequence),
        "ares.audit.id": _opaque(row.id),
        "ares.audit.hash": str(row.integrity_hash or ""),
        "ares.audit.previous_hash": str(row.previous_hash or ""),
        "ares.audit.created_at": str(row.created_at),
        "ares.audit.action": _code(row.action),
        "ares.audit.object_type": _code(row.table_name),
        "ares.audit.object_id": _opaque(row.record_id),
        "ares.tenant.id": tenant if _TENANT_ID.fullmatch(tenant) else "",
        "ares.actor.id": _opaque(row.user_id),
    }


def _unix_nano(created_at: str) -> str:
    try:
        moment = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
    except ValueError:
        return "0"  # OTLP: unbekannter Zeitpunkt; created_at steht als Attribut
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return str(round(moment.timestamp() * 1000) * 1_000_000)


def _otlp_value(value: str | int | bool) -> dict:
    if isinstance(value, bool):
        return {"boolValue": value}
    return {"intValue": str(value)} if isinstance(value, int) else {"stringValue": value}


def log_record(attributes: dict, chain_ok: bool) -> dict:
    return {
        "timeUnixNano": _unix_nano(str(attributes["ares.audit.created_at"])),
        "severityNumber": 9 if chain_ok else 17,
        "severityText": "INFO" if chain_ok else "ERROR",
        "body": {"stringValue": f"{attributes['ares.audit.object_type']} {attributes['ares.audit.action']}"},
        "attributes": [{"key": key, "value": _otlp_value(value)}
                       for key, value in {**attributes, "ares.audit.chain_ok": chain_ok}.items()],
    }


def payload(records: list[dict]) -> bytes:
    return json.dumps({"resourceLogs": [{
        "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "ares"}}]},
        "scopeLogs": [{"scope": {"name": "ares.audit"}, "logRecords": records}],
    }]}, separators=(",", ":")).encode("utf-8")


# --- Transport (AC-53) ------------------------------------------------------------

def tls_context() -> ssl.SSLContext:
    """Nur die CA des Instituts; ``PROTOCOL_TLS_CLIENT`` prueft Zertifikat und Hostnamen."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_verify_locations(cafile=settings.siem_ca_file)
    context.load_cert_chain(settings.siem_client_cert_file, settings.siem_client_key_file)
    return context


def send(body: bytes) -> None:
    """Kehrt nur nach bestaetigtem Empfang aller Eintraege zurueck."""
    target = urlsplit(settings.siem_otlp_url)
    connection = None
    try:
        connection = http.client.HTTPSConnection(
            target.hostname, target.port or 443, timeout=float(settings.siem_export_timeout_seconds),
            context=tls_context())
        connection.request("POST", target.path or "/", body=body,
                           headers={"content-type": "application/json", "user-agent": _USER_AGENT})
        response = connection.getresponse()
        answer = response.read(65536)
        status = int(response.status)
    except ssl.SSLError as exc:
        raise SiemDeliveryError("tls") from exc
    except TimeoutError as exc:
        raise SiemDeliveryError("timeout") from exc
    except OSError as exc:
        raise SiemDeliveryError("connection") from exc
    except http.client.HTTPException as exc:
        raise SiemDeliveryError("protocol") from exc
    finally:
        if connection is not None:
            connection.close()
    if not 200 <= status < 300:
        raise SiemDeliveryError("redirect_refused" if 300 <= status < 400 else f"http_{status}")
    try:
        parsed = json.loads(answer) if answer.strip() else {}
        rejected = int((parsed.get("partialSuccess") or {}).get("rejectedLogRecords") or 0)
    except (ValueError, TypeError, AttributeError) as exc:
        raise SiemDeliveryError("answer_unreadable") from exc
    if rejected:
        raise SiemDeliveryError("records_rejected")


# --- Export (Worker) --------------------------------------------------------------

def target_id() -> str:
    """Position je Ziel: ein neues SIEM erhaelt die Kette von Anfang an."""
    return hashlib.sha256(settings.siem_otlp_url.encode("utf-8")).hexdigest()


def _split_anchor(rows: list[AuditLog], last_sequence: int, last_hash: str) -> list[AuditLog]:
    """Eintraege nach der Position. Verlangt genau den Eintrag, auf dem sie steht;
    Position 0 ist der Anfang der Kette und hat keinen (C-H280-P2-01)."""
    anchors = [row for row in rows if int(row.sequence) <= last_sequence]
    expected = [last_hash] if last_sequence else []
    if [str(row.integrity_hash or "") for row in anchors] != expected or (not last_sequence and last_hash):
        raise SiemDeliveryError(CURSOR_NOT_IN_CHAIN)
    return rows[len(anchors):]


def _next_batch(db: Session, last_sequence: int, last_hash: str) -> list[tuple[dict, bool]]:
    """Naechste Eintraege mit dem Ergebnis der Kettenpruefung zum Vorgaenger. Die
    Nummer wird unter einer Sperre bis zum Commit vergeben; eine Luecke ist daher
    nie ein noch laufender Vorgang, sondern ein fehlender Eintrag. Position und
    Folgeeintraege kommen aus EINER Abfrage, also aus demselben Datenstand."""
    rows = _split_anchor(
        db.query(AuditLog).filter(AuditLog.sequence >= max(last_sequence, 1)).order_by(
            AuditLog.sequence).limit(BATCH + 1).all(), last_sequence, last_hash)[:BATCH]
    out = []
    for row in rows:
        attributes = export_attributes(row)
        sequence = attributes["ares.audit.sequence"]
        chain_ok = sequence == last_sequence + 1 and attributes["ares.audit.previous_hash"] == last_hash
        out.append((attributes, chain_ok))
        last_sequence, last_hash = sequence, str(attributes["ares.audit.hash"])
    return out


def _record_failure(db: Session, state: SiemExportState, error: SiemDeliveryError) -> None:
    state.consecutive_failures = int(state.consecutive_failures) + 1
    state.last_error = str(error)
    state.updated_at = _iso_now()
    db.commit()


def export_next(db: Session, *, sender: Callable[[bytes], None] = send) -> int:
    """Ein Stapel. Rueckgabe: Zahl bestaetigter Eintraege (0 = nichts offen).
    Ohne Bestaetigung bleibt die Position stehen und ``SiemDeliveryError`` geht an
    den Aufrufer."""
    state = db.get(SiemExportState, target_id())
    if state is None:
        state = SiemExportState(id=target_id(), last_sequence=0, last_hash="", consecutive_failures=0,
                                updated_at=_iso_now())
        db.add(state)
        db.flush()
    position = (int(state.last_sequence), str(state.last_hash))
    try:
        batch = _next_batch(db, *position)
    except SiemDeliveryError as exc:
        logger.critical("SIEM-Export gesperrt: Position %s steht nicht in der Auditkette", position[0])
        _record_failure(db, state, exc)
        raise
    # Waehrend des Netzaufrufs ist keine Transaktion offen; der Commit prueft
    # zugleich die Worker-Lease (nie senden ohne gueltige Lease).
    db.commit()
    if not batch:
        return 0
    check_worker_fence(db)
    db.rollback()
    try:
        sender(payload([log_record(attributes, ok) for attributes, ok in batch]))
    except SiemDeliveryError as exc:
        _record_failure(db, state, exc)
        raise
    broken = [attributes["ares.audit.sequence"] for attributes, ok in batch if not ok]
    if broken:
        logger.critical("Auditkette beim Export gebrochen (Nummern %s)", broken[:REPORT_MAX_LISTED])
    # Waehrend des Versands neu gesetzt (restart): die alte Position gilt nicht mehr.
    db.refresh(state, with_for_update=True)
    if (int(state.last_sequence), str(state.last_hash)) != position:
        db.rollback()
        raise SiemDeliveryError("cursor_changed")
    last = batch[-1][0]
    state.last_sequence, state.last_hash = last["ares.audit.sequence"], last["ares.audit.hash"]
    state.consecutive_failures, state.last_error = 0, None
    state.updated_at = state.last_success_at = _iso_now()
    db.commit()
    return len(batch)


def run_cycle(*, sender: Callable[[bytes], None] = send) -> int:
    """Ein Worker-Durchlauf ueber alle Mandanten (Systemsitzung, AC-65)."""
    total = 0
    with system_session() as db:
        for _ in range(MAX_BATCHES_PER_CYCLE):
            count = export_next(db, sender=sender)
            total += count
            if count < BATCH:
                break
    return total


# --- Abgleich und Status (Betreiber) ----------------------------------------------

def status(db: Session) -> dict:
    state = db.get(SiemExportState, target_id())
    exported = int(state.last_sequence) if state else 0
    last_error = state.last_error if state else None
    valid = True
    try:
        _split_anchor(db.query(AuditLog).filter(AuditLog.sequence == exported).limit(2).all() if exported else [],
                      exported, str(state.last_hash) if state else "")
    except SiemDeliveryError as exc:
        # Was angekommen ist, laesst sich nicht mehr sagen: alles gilt als offen.
        valid, last_error = False, str(exc)
    pending = db.query(AuditLog.id).filter(AuditLog.sequence > (exported if valid else 0)).count()
    return {"exported_through": exported, "position_valid": valid, "pending": pending,
            "consecutive_failures": int(state.consecutive_failures) if state else 0,
            "last_error": last_error,
            "last_success_at": state.last_success_at if state else None}


def restart(db: Session, *, actor: str) -> dict:
    """Entscheid des Betriebs nach einer Wiederherstellung: die ganze Kette geht
    erneut an das Ziel (Empfaenger deduplizieren ueber ``ares.audit.id``). Der
    Entscheid steht selbst in der Auditkette."""
    from services.audit import log

    state = db.query(SiemExportState).filter(SiemExportState.id == target_id()).with_for_update().one_or_none()
    previous = int(state.last_sequence) if state else 0
    if state is not None:
        state.last_sequence, state.last_hash = 0, ""
        state.consecutive_failures, state.last_error = 0, None
        state.updated_at = _iso_now()
    log(db, user_id=actor, user_name=actor, table_name="siem_export_state", record_id=target_id(), action="UPDATE",
        field_name="last_sequence", old_value=str(previous), new_value="0")
    db.commit()
    return {"status": "restarted", "previous_position": previous}


def reconcile(db: Session, received: list[dict]) -> dict:
    """Vergleicht im SIEM angekommene Eintraege (Attribute wie exportiert) mit der
    Auditkette im Bereich ihrer Nummern. ``altered``: Nummer bekannt, Inhalt
    anders; ``unknown``: Nummer gibt es in Ares nicht; ``missing``: nie angekommen."""
    valid: dict[int, list[dict]] = {}
    unreadable = 0
    for row in received:
        sequence = row.get("ares.audit.sequence") if isinstance(row, dict) else None
        if isinstance(sequence, str) and sequence.isascii() and sequence.isdigit():  # OTLP: int64 als Text
            sequence = int(sequence)
        if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence < 1:
            unreadable += 1
            continue
        valid.setdefault(sequence, []).append({**row, "ares.audit.sequence": sequence})
    altered, missing, known = [], [], set()
    if valid:
        rows = db.query(AuditLog).filter(AuditLog.sequence >= min(valid), AuditLog.sequence <= max(valid)).order_by(
            AuditLog.sequence).yield_per(BATCH)
        for row in rows:
            expected = export_attributes(row)
            sequence = expected["ares.audit.sequence"]
            known.add(sequence)
            if sequence not in valid:
                missing.append(sequence)
            # Jede Kopie zaehlt: neben dem echten Eintrag darf kein zweiter,
            # abweichender mit derselben Nummer stehen.
            elif any(entry.get(key) != value for entry in valid[sequence] for key, value in expected.items()):
                altered.append(sequence)
    unknown = sorted(set(valid) - known)
    return {"status": "ok" if not (altered or missing or unknown or unreadable) and valid else "mismatch",
            "checked": len(valid), "unreadable": unreadable,
            "counts": {"missing": len(missing), "altered": len(altered), "unknown": len(unknown)},
            "missing": missing[:REPORT_MAX_LISTED], "altered": altered[:REPORT_MAX_LISTED],
            "unknown": unknown[:REPORT_MAX_LISTED]}
