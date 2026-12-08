"""H-226 B5a: Integrationskernel fuer ``/api/v1`` (Fremdzuordnung, Idempotenz).

* Fremdzuordnung (``external_references``): Ein Integrationsclient ordnet
  seine Fremd-ID einem Ares-Objekt seines Mandanten zu. Aufgeloest wird nur im
  Mandanten des Clients und nur fuer seine eigene Quelle (AC-14); das
  Ares-Objekt muss im Mandanten existieren (AC-38). Zuordnungen sind
  unveraenderlich; eine abweichende zweite Zuordnung sperrt
  (``SYNC_MAPPING_CONFLICT``).
* Idempotenz: jeder Schreibbefehl verlangt ``Idempotency-Key``. Gebunden an
  Mandant, Client, Methode, Pfad und SHA-256 des Bodys. Gleicher Key + gleicher
  Inhalt -> gespeichertes Ergebnis; gleicher Key + anderer Inhalt -> 422
  ``IDEMPOTENCY_KEY_REUSED`` (AC-10). Ergebnis, Fachwirkung und Audit werden
  in einer Transaktion geschrieben; zwei gleichzeitige identische Befehle
  wirken genau einmal (eindeutiger Schluessel). Aufbewahrung und Key-Laenge sind
  Institutswerte (``api.idempotency_policy``).
* Jede Fachwirkung steht mit ``machine:<client_id>``, Key und Body-Hash in
  der Auditkette und im unveraenderlichen ``sync_ledger`` (AC-32).
* Schreiben von Kundenstammdaten (B5c): nur Felder, fuer die der Client
  Feldhoheit hat (``api_field_authority_events``, Vier-Augen, Vorlage
  ``bank_data_authority.json``: client.identity/address_and_tax sind
  ``connector_matrix``). Alles andere ist ``ares_exclusive``
  (``AUTHORITY_ARES_EXCLUSIVE``), insbesondere FIDLEG-Klassifizierung, Opting,
  Berater, KYC und Freigaben (AC-03). ``If-Match`` auf dem ETag des
  kanonischen Exportstands ist Pflicht (AC-11); Validierung serverseitig mit
  denselben Regeln wie die Oberflaeche (``schemas.clients.ClientUpdate``,
  E8, AC-38), Audit in derselben Kette.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from datetime import datetime, timezone
from typing import Callable

from sqlalchemy import delete, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from config import settings
from core.db_integrity import raise_if_check_violation
from core.evidence import SCHEME_V1, evidence_hash
from core.reason_codes import DomainError, ReasonCode
from models.clients import Client
from models.integration import ApiFieldAuthorityEvent, ApiIdempotencyRecord, ExternalReference, SyncLedgerEntry
from models.machine_auth import MachineClient
from pydantic import ValidationError
from schemas.clients import ClientUpdate
from services import dual_control
from services.audit import log
from services.machine_auth import (MachinePrincipal, machine_scopes, register_machine_client,
                                   set_machine_client_status)
from services.privacy_erasure import evidence_types_for_table, restricted_evidence_types
from services.tenant_context import is_postgres_bind, set_tenant_context

OBJECT_TYPES = {"client": Client}
_KEY_RE = re.compile(r"^[A-Za-z0-9._:-]+$")
_EXTERNAL_ID_RE = re.compile(r"^[^\x00-\x1f]{1,200}$")


def _now() -> float:
    return time.time()


def _iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def canonical_body_sha256(body: bytes) -> str:
    """Hash des kanonischen JSON-Bodys (Schluessel sortiert), damit gleiche
    Inhalte in anderer Formatierung als gleich gelten."""
    try:
        parsed = json.loads(body.decode("utf-8") or "null")
    except (UnicodeDecodeError, ValueError) as exc:
        raise DomainError(ReasonCode.API_BODY_INVALID, "Body ist kein JSON.", http_status=400) from exc
    return evidence_hash(parsed, scheme=SCHEME_V1)


def resource_etag(payload: dict) -> str:
    return '"' + evidence_hash(payload, scheme=SCHEME_V1)[:32] + '"'


def _policy() -> tuple[int, int]:
    retention = settings.api_idempotency_retention_seconds
    max_length = settings.api_idempotency_max_key_length
    if retention is None or max_length is None or retention < 1 or max_length < 1:
        raise DomainError(ReasonCode.IDEMPOTENCY_POLICY_MISSING,
                          "Schreibbefehle sind gesperrt, bis das Institut die Idempotenz-Richtlinie festlegt "
                          "(api.idempotency_policy).", http_status=503)
    return int(retention), int(max_length)


def normalized_precondition(value: str | None) -> str | None:
    """``If-Match`` als Teil der Befehlsidentitaet: Tags getrimmt, ohne
    Leereintraege, sortiert und dedupliziert (C-H260-03)."""
    if value is None:
        return None
    return ",".join(sorted({tag.strip() for tag in value.split(",") if tag.strip()}))


def command_sha256(body_hash: str, precondition: str | None) -> str:
    """Fingerabdruck des Befehls: ohne Vorbedingung der Body-Hash, mit
    Vorbedingung Body-Hash plus normalisiertes ``If-Match`` (gespeichert in
    ``api_idempotency_records.body_sha256``)."""
    if precondition is None:
        return body_hash
    return evidence_hash({"body_sha256": body_hash, "if_match": precondition}, scheme=SCHEME_V1)


def _serialize_command(db: Session, principal: MachinePrincipal, key: str) -> None:
    """C-H260-02: identische Befehle (Mandant, Client, Key) laufen nacheinander.
    PostgreSQL: transaktionsgebundene Advisory-Sperre vor der Key-Pruefung --
    ein paralleler Befehl wartet bis Commit/Rollback des ersten und sieht
    danach dessen Ergebnis. SQLite serialisiert Schreiber ohnehin."""
    if not is_postgres_bind(db):
        return
    digest = hashlib.sha256(f"api-idempotency|{principal.tenant_id}|{principal.client_id}|{key}".encode()).digest()
    db.execute(text("SELECT pg_advisory_xact_lock(:lock_id)"),
               {"lock_id": int.from_bytes(digest[:8], "big", signed=True)})


def run_idempotent(db: Session, principal: MachinePrincipal, *, key: str | None, method: str, path: str,
                   body: bytes, action: Callable[[], tuple[int, dict]],
                   precondition: str | None = None) -> tuple[int, dict, bool]:
    """Fuehrt ``action`` hoechstens einmal je Key aus. Rueckgabe: Status, Body,
    ``replayed``. ``action`` schreibt nur in die Session, committet nicht.
    ``precondition``: ``If-Match`` konditionaler Befehle (gehoert zur
    Befehlsidentitaet)."""
    retention, max_length = _policy()
    key = (key or "").strip()
    if not key:
        raise DomainError(ReasonCode.IDEMPOTENCY_KEY_REQUIRED, "Header Idempotency-Key fehlt.", http_status=400)
    if len(key) > max_length or not _KEY_RE.match(key):
        raise DomainError(ReasonCode.IDEMPOTENCY_KEY_INVALID, "Idempotency-Key ist ungueltig.", http_status=400)
    body_hash = command_sha256(canonical_body_sha256(body), normalized_precondition(precondition))
    now = int(_now())

    def _existing() -> ApiIdempotencyRecord | None:
        return db.query(ApiIdempotencyRecord).filter(
            ApiIdempotencyRecord.tenant_id == principal.tenant_id,
            ApiIdempotencyRecord.source_client_id == principal.client_id,
            ApiIdempotencyRecord.idempotency_key == key,
        ).one_or_none()

    def _replay(record: ApiIdempotencyRecord) -> tuple[int, dict, bool]:
        if (record.method, record.path, record.body_sha256) != (method, path, body_hash):
            raise DomainError(ReasonCode.IDEMPOTENCY_KEY_REUSED,
                              "Idempotency-Key wurde bereits fuer einen anderen Befehl verwendet.", http_status=422)
        return record.status_code, json.loads(record.response_body), True

    _serialize_command(db, principal, key)
    db.execute(delete(ApiIdempotencyRecord).where(ApiIdempotencyRecord.expires_at < now))
    record = _existing()
    if record is not None:
        return _replay(record)
    try:
        status, response = action()
    except DomainError:
        # Ein identischer Befehl kann waehrend des Wartens (Zeilensperre)
        # committet haben: dann gilt dessen Ergebnis, nicht unser Folgefehler.
        try:
            record = _existing()
        except SQLAlchemyError:
            record = None  # Transaktion bereits abgebrochen: urspruenglicher Fehler gilt
        if record is not None:
            return _replay(record)
        raise
    db.add(ApiIdempotencyRecord(
        id=str(uuid.uuid4()), tenant_id=principal.tenant_id, source_client_id=principal.client_id, idempotency_key=key, method=method,
        path=path, body_sha256=body_hash, status_code=status,
        response_body=json.dumps(response, ensure_ascii=False, sort_keys=True), created_at=now,
        expires_at=now + retention))
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()  # paralleler identischer Befehl war schneller: dessen Ergebnis gilt, unsere Wirkung entfaellt
        raise_if_check_violation(exc)
        set_tenant_context(db, principal.tenant_id)
        record = _existing()
        if record is None:
            raise
        return _replay(record)
    return status, response, False


def reference_payload(row: ExternalReference) -> dict:
    return {"object_type": row.object_type, "external_id": row.external_id, "ares_id": row.ares_object_id,
            "source": row.source_client_id, "created_at": row.created_at}


def find_reference(db: Session, principal: MachinePrincipal, object_type: str, external_id: str) -> ExternalReference:
    if object_type not in OBJECT_TYPES:
        raise DomainError(ReasonCode.API_OBJECT_TYPE_UNSUPPORTED, "Objekttyp nicht unterstuetzt.", http_status=404)
    row = db.query(ExternalReference).filter(
        ExternalReference.tenant_id == principal.tenant_id, ExternalReference.source_client_id == principal.client_id,
        ExternalReference.object_type == object_type, ExternalReference.external_id == external_id,
    ).one_or_none()
    if row is None:
        raise DomainError(ReasonCode.SYNC_MAPPING_MISSING, "Keine Zuordnung fuer diese Fremd-ID.", http_status=404)
    return row


def create_reference(db: Session, principal: MachinePrincipal, payload: dict, *, payload_sha256: str,
                     idempotency_key: str) -> tuple[int, dict]:
    object_type = str(payload.get("object_type") or "")
    external_id = str(payload.get("external_id") or "")
    ares_id = str(payload.get("ares_id") or "")
    if set(payload) - {"object_type", "external_id", "ares_id"} or not _EXTERNAL_ID_RE.match(external_id) \
            or not ares_id:
        raise DomainError(ReasonCode.API_BODY_INVALID, "Erwartet: object_type, external_id, ares_id.",
                          http_status=422)
    model = OBJECT_TYPES.get(object_type)
    if model is None:
        raise DomainError(ReasonCode.API_OBJECT_TYPE_UNSUPPORTED, "Objekttyp nicht unterstuetzt.", http_status=422)
    target = db.query(model).filter(model.id == ares_id, model.tenant_id == principal.tenant_id).one_or_none()
    if target is None or getattr(target, "deleted_at", None):
        raise DomainError(ReasonCode.API_OBJECT_NOT_FOUND, "Ares-Objekt nicht gefunden.", http_status=404)
    existing = db.query(ExternalReference).filter(
        ExternalReference.tenant_id == principal.tenant_id, ExternalReference.source_client_id == principal.client_id,
        ExternalReference.object_type == object_type,
        (ExternalReference.external_id == external_id) | (ExternalReference.ares_object_id == ares_id),
    ).all()
    if existing:
        same = [r for r in existing if r.external_id == external_id and r.ares_object_id == ares_id]
        if same:
            return 200, reference_payload(same[0])
        raise DomainError(ReasonCode.SYNC_MAPPING_CONFLICT,
                          "Fremd-ID oder Ares-Objekt ist bereits anders zugeordnet.", http_status=409)
    row = ExternalReference(id=str(uuid.uuid4()), tenant_id=principal.tenant_id,
                            source_client_id=principal.client_id, object_type=object_type, external_id=external_id,
                            ares_object_id=ares_id, created_at=_iso_now(), created_by=principal.audit_actor)
    db.add(row)
    db.flush()
    log(db, user_id=principal.audit_actor, user_name=principal.audit_actor, table_name="external_references",
        record_id=row.id, action="CREATE", field_name=object_type, new_value=f"{external_id}->{ares_id}",
        client_id=ares_id if object_type == "client" else None, tenant_id=principal.tenant_id)
    payload = reference_payload(row)
    record_ledger(db, principal, object_type=object_type, ares_id=ares_id, operation="reference_create",
                  fields=["external_id"], payload_sha256=payload_sha256, idempotency_key=idempotency_key,
                  etag_before=None, etag_after=resource_etag(payload))
    return 201, payload


# --- Lesen von Kundenstammdaten (B5b) -------------------------------------------

# Feste Exportauswahl (Datenminimierung): nur Identitaets- und Zuordnungsfelder
# der Feldgruppe client.identity; keine Beratungs-, Vermoegens- oder KYC-Daten.
CLIENT_EXPORT_FIELDS = ("id", "client_number", "first_name", "last_name", "date_of_birth", "language",
                        "country_of_residence", "client_classification", "updated_at")


def _load_client(db: Session, principal: MachinePrincipal, ares_id: str, *, for_update: bool = False) -> Client:
    query = db.query(Client).filter(Client.id == ares_id, Client.tenant_id == principal.tenant_id)
    client = (query.with_for_update() if for_update else query).one_or_none()
    if client is None or client.deleted_at or client.erased_at:
        raise DomainError(ReasonCode.API_OBJECT_NOT_FOUND, "Ares-Objekt nicht gefunden.", http_status=404)
    return client


def _is_restricted(db: Session, client: Client) -> bool:
    return bool(evidence_types_for_table("clients") & restricted_evidence_types(db, client_id=client.id))


def client_payload(db: Session, principal: MachinePrincipal, client: Client) -> dict:
    """Kanonischer Exportstand (Grundlage von ETag und If-Match)."""
    payload = {field: getattr(client, field) for field in CLIENT_EXPORT_FIELDS}
    refs = db.query(ExternalReference).filter(
        ExternalReference.tenant_id == principal.tenant_id, ExternalReference.source_client_id == principal.client_id,
        ExternalReference.object_type == "client", ExternalReference.ares_object_id == client.id,
    ).all()
    payload["external_ids"] = sorted(ref.external_id for ref in refs)
    return payload


def export_client(db: Session, principal: MachinePrincipal, ares_id: str) -> dict:
    """Stammdaten eines Kunden des eigenen Mandanten fuer den Integrationsclient.

    Geloeschte Kunden gelten als nicht vorhanden; bei Sperre (Legal Hold bzw.
    eingeschraenkte Bearbeitung) der Kundenstammdaten wird nichts herausgegeben
    (``API_EXPORT_RESTRICTED``). Jeder Abruf steht als EXPORT in der Auditkette."""
    client = _load_client(db, principal, ares_id)
    if _is_restricted(db, client):
        raise DomainError(ReasonCode.API_EXPORT_RESTRICTED,
                          "Die Bearbeitung dieser Kundendaten ist eingeschraenkt; kein Export.", http_status=409)
    payload = client_payload(db, principal, client)
    log(db, user_id=principal.audit_actor, user_name=principal.audit_actor, table_name="clients",
        record_id=client.id, action="EXPORT", field_name="api_v1", client_id=client.id,
        tenant_id=principal.tenant_id)
    db.commit()
    return payload


# --- Sync-Ledger (B5c, AC-32) ---------------------------------------------------

def record_ledger(db: Session, principal: MachinePrincipal, *, object_type: str, ares_id: str, operation: str,
                  fields: list[str], payload_sha256: str, idempotency_key: str, etag_before: str | None,
                  etag_after: str) -> SyncLedgerEntry:
    entry = SyncLedgerEntry(
        id=str(uuid.uuid4()), tenant_id=principal.tenant_id, source_client_id=principal.client_id,
        object_type=object_type, ares_object_id=ares_id, operation=operation,
        fields=json.dumps(sorted(fields)), payload_sha256=payload_sha256, idempotency_key=idempotency_key,
        etag_before=etag_before, etag_after=etag_after, created_at=_iso_now())
    db.add(entry)
    db.flush()
    return entry


def ledger_payload(entry: SyncLedgerEntry) -> dict:
    return {"id": entry.id, "object_type": entry.object_type, "ares_id": entry.ares_object_id,
            "operation": entry.operation, "fields": json.loads(entry.fields),
            "payload_sha256": entry.payload_sha256, "idempotency_key": entry.idempotency_key,
            "etag_before": entry.etag_before, "etag_after": entry.etag_after, "source": entry.source_client_id,
            "created_at": entry.created_at}


def find_ledger_entry(db: Session, principal: MachinePrincipal, entry_id: str) -> SyncLedgerEntry:
    """Nur eigene Eintraege (Mandant und Quelle des Aufrufers)."""
    entry = db.query(SyncLedgerEntry).filter(
        SyncLedgerEntry.id == entry_id, SyncLedgerEntry.tenant_id == principal.tenant_id,
        SyncLedgerEntry.source_client_id == principal.client_id).one_or_none()
    if entry is None:
        raise DomainError(ReasonCode.API_OBJECT_NOT_FOUND, "Ledger-Eintrag nicht gefunden.", http_status=404)
    return entry


# --- Feldhoheit (B5c) -----------------------------------------------------------

# Obergrenze dessen, was ein Integrationsclient je schreiben kann: Felder der
# Feldgruppen client.identity und client.address_and_tax (Klasse
# connector_matrix) auf der Tabelle clients. Alles andere ist ares_exclusive.
CLIENT_WRITABLE_FIELDS = ("salutation", "first_name", "last_name", "date_of_birth", "language",
                          "country_of_residence", "canton")
WRITABLE_FIELDS = {"client": CLIENT_WRITABLE_FIELDS}
_NOT_NULL_FIELDS = {"first_name", "last_name", "language", "country_of_residence"}


def _authority_events(db: Session, tenant_id: str, source_client_id: str, object_type: str, field: str):
    return db.query(ApiFieldAuthorityEvent).filter(
        ApiFieldAuthorityEvent.tenant_id == tenant_id, ApiFieldAuthorityEvent.source_client_id == source_client_id,
        ApiFieldAuthorityEvent.object_type == object_type, ApiFieldAuthorityEvent.field == field,
    ).order_by(ApiFieldAuthorityEvent.sequence.desc())


def granted_fields(db: Session, tenant_id: str, source_client_id: str, object_type: str) -> set[str]:
    granted = set()
    for field in WRITABLE_FIELDS.get(object_type, ()):
        latest = _authority_events(db, tenant_id, source_client_id, object_type, field).first()
        if latest is not None and latest.action == "grant":
            granted.add(field)
    return granted


def _prepare_field_authority(db: Session, tenant_id: str, params: dict) -> tuple[str, dict]:
    """Vier-Augen-Aktion ``field_authority``: Parameter pruefen (nur Felder der
    Obergrenze, Client im Mandanten registriert)."""
    unknown = sorted(set(params) - {"source_client_id", "object_type", "field", "action"})
    canonical = {name: str(params.get(name) or "").strip()
                 for name in ("source_client_id", "object_type", "field", "action")}
    if unknown or not all(canonical.values()) or canonical["action"] not in ("grant", "revoke"):
        raise DomainError(ReasonCode.API_BODY_INVALID, "Erwartet: source_client_id, object_type, field, "
                          "action (grant|revoke).", http_status=422)
    if canonical["field"] not in WRITABLE_FIELDS.get(canonical["object_type"], ()):
        raise DomainError(ReasonCode.AUTHORITY_ARES_EXCLUSIVE, "Dieses Feld fuehrt ausschliesslich Ares.",
                          http_status=422)
    registration = db.query(MachineClient).filter(MachineClient.client_id == canonical["source_client_id"],
                                                  MachineClient.tenant_id == tenant_id).one_or_none()
    if registration is None:
        raise DomainError(ReasonCode.MACHINE_CLIENT_UNKNOWN, "Integrationsclient im Mandanten unbekannt.",
                          http_status=404)
    subject = "/".join((canonical["source_client_id"], canonical["object_type"], canonical["field"]))
    return subject, canonical


def _execute_field_authority(db: Session, request, params: dict) -> dict:
    """Wirkung einer freigegebenen Feldhoheit: neues Ereignis mit Antrag und
    beiden Benutzern. Committet nicht."""
    latest = _authority_events(db, request.tenant_id, params["source_client_id"], params["object_type"],
                               params["field"]).first()
    event_row = ApiFieldAuthorityEvent(
        id=str(uuid.uuid4()), tenant_id=request.tenant_id, source_client_id=params["source_client_id"],
        object_type=params["object_type"], field=params["field"],
        sequence=(latest.sequence + 1) if latest is not None else 1, action=params["action"],
        request_id=request.id, requested_by=request.requested_by_user_id, approved_by=request.decided_by_user_id,
        created_at=_iso_now())
    db.add(event_row)
    try:
        db.flush()
    except IntegrityError as exc:
        raise_if_check_violation(exc)
        raise
    return {"event_id": event_row.id, "sequence": event_row.sequence, "action": event_row.action}


dual_control.register_action(dual_control.ActionSpec(
    name="field_authority", block_reason=ReasonCode.DUAL_CONTROL_POLICY_MISSING,
    prepare=_prepare_field_authority, execute=_execute_field_authority))


def _prepare_machine_client_register(db: Session, tenant_id: str, params: dict) -> tuple[str, dict]:
    """Vier-Augen-Aktion ``machine_client_register``: neuer Integrationsclient."""
    unknown = sorted(set(params) - {"client_id", "display_name", "scopes", "dpop_jkt_pins"})
    client_id = str(params.get("client_id") or "").strip()
    display_name = str(params.get("display_name") or "").strip()
    scopes, pins = params.get("scopes"), params.get("dpop_jkt_pins")
    if (unknown or not client_id or not display_name or not isinstance(scopes, list)
            or not (pins is None or isinstance(pins, list))):
        raise DomainError(ReasonCode.API_BODY_INVALID, "Erwartet: client_id, display_name, scopes (Liste), "
                          "optional dpop_jkt_pins (Liste).", http_status=422)
    if db.query(MachineClient).filter(MachineClient.client_id == client_id).one_or_none() is not None:
        raise DomainError(ReasonCode.MACHINE_CLIENT_EXISTS, "client_id ist bereits registriert.", http_status=409)
    canonical = {"client_id": client_id, "display_name": display_name,
                 "scopes": machine_scopes(scopes),
                 "dpop_jkt_pins": None if pins is None else sorted({str(pin) for pin in pins if str(pin)})}
    return client_id, canonical


def _execute_machine_client_register(db: Session, request, params: dict) -> dict:
    client = register_machine_client(
        db, tenant_id=request.tenant_id, client_id=params["client_id"], display_name=params["display_name"],
        scopes=params["scopes"], requested_by=request.requested_by_user_id, approved_by=request.decided_by_user_id,
        dpop_jkt_pins=params["dpop_jkt_pins"])
    return {"client_id": client.client_id, "status": client.status}


def _suspended_client(db: Session, tenant_id: str, params: dict) -> tuple[str, dict]:
    """Vier-Augen-Aktion ``machine_client_reactivate``: nur ein gesperrter
    Client des Mandanten; ``revoked`` ist endgueltig."""
    client_id = str(params.get("client_id") or "").strip()
    if set(params) - {"client_id"} or not client_id:
        raise DomainError(ReasonCode.API_BODY_INVALID, "Erwartet: client_id.", http_status=422)
    client = db.query(MachineClient).filter(MachineClient.client_id == client_id,
                                            MachineClient.tenant_id == tenant_id).one_or_none()
    if client is None:
        raise DomainError(ReasonCode.MACHINE_CLIENT_UNKNOWN, "Integrationsclient im Mandanten unbekannt.",
                          http_status=404)
    if client.status != "suspended":
        raise DomainError(ReasonCode.DUAL_CONTROL_STATE_CHANGED, "Nur ein gesperrter Client kann wieder "
                          "freigegeben werden.", http_status=409)
    return client_id, {"client_id": client_id}


def _execute_machine_client_reactivate(db: Session, request, params: dict) -> dict:
    client = db.query(MachineClient).filter(MachineClient.client_id == params["client_id"],
                                            MachineClient.tenant_id == request.tenant_id).one()
    set_machine_client_status(db, client, "active")
    return {"client_id": client.client_id, "status": client.status}


dual_control.register_action(dual_control.ActionSpec(
    name="machine_client_register", block_reason=ReasonCode.DUAL_CONTROL_POLICY_MISSING,
    prepare=_prepare_machine_client_register, execute=_execute_machine_client_register))
dual_control.register_action(dual_control.ActionSpec(
    name="machine_client_reactivate", block_reason=ReasonCode.DUAL_CONTROL_POLICY_MISSING,
    prepare=_suspended_client, execute=_execute_machine_client_reactivate))


# --- Schreiben von Kundenstammdaten (B5c) ---------------------------------------

def _validated_updates(body: dict) -> dict:
    try:
        model = ClientUpdate(**body)
    except ValidationError as exc:
        fields = [{"field": ".".join(str(p) for p in error.get("loc", ())), "error": error.get("type")}
                  for error in exc.errors()]
        raise DomainError(ReasonCode.API_BODY_INVALID, "Anfrage verletzt die Feldregeln.", http_status=422,
                          details={"errors": fields}) from exc
    updates = model.model_dump(include=set(body))
    if any(updates.get(field) is None for field in _NOT_NULL_FIELDS & set(body)):
        raise DomainError(ReasonCode.API_BODY_INVALID, "Pflichtfeld darf nicht leer sein.", http_status=422)
    return updates


def check_client_fields(db: Session, principal: MachinePrincipal, body: object) -> dict:
    """Body -> Obergrenze -> Feldhoheit -> Validierung. Rueckgabe: validierte
    Felder. Gemeinsam fuer PATCH (B5c) und Importe (B6)."""
    if not isinstance(body, dict) or not body:
        raise DomainError(ReasonCode.API_BODY_INVALID, "Erwartet: Objekt mit mindestens einem Feld.",
                          http_status=422)
    exclusive = sorted(set(body) - set(CLIENT_WRITABLE_FIELDS))
    if exclusive:
        raise DomainError(ReasonCode.AUTHORITY_ARES_EXCLUSIVE, "Mindestens ein Feld fuehrt ausschliesslich Ares.",
                          http_status=403, details={"fields": exclusive})
    missing = sorted(set(body) - granted_fields(db, principal.tenant_id, principal.client_id, "client"))
    if missing:
        raise DomainError(ReasonCode.CONNECTOR_AUTHORITY_UNAPPROVED,
                          "Fuer mindestens ein Feld ist keine Feldhoheit freigegeben.", http_status=403,
                          details={"fields": missing})
    return _validated_updates(body)


def lock_writable_client(db: Session, principal: MachinePrincipal, ares_id: str) -> tuple[Client, str]:
    """Kunde des Mandanten sperren (FOR UPDATE), Verarbeitungssperre pruefen.
    Rueckgabe: (Kunde, aktueller ETag)."""
    record = _load_client(db, principal, ares_id, for_update=True)
    if _is_restricted(db, record):
        raise DomainError(ReasonCode.API_PROCESSING_RESTRICTED,
                          "Die Bearbeitung dieser Kundendaten ist eingeschraenkt.", http_status=409)
    return record, resource_etag(client_payload(db, principal, record))


def apply_client_fields(db: Session, principal: MachinePrincipal, record: Client, updates: dict, *, before: str,
                        payload_sha256: str, idempotency_key: str, source: str) -> tuple[dict, SyncLedgerEntry]:
    """Wirkung, Audit (``machine:<client_id>``, nur Feldnamen) und Ledger in die
    Session. Rueckgabe: neuer Exportstand und Ledger-Eintrag."""
    for field, value in updates.items():
        setattr(record, field, value)
    record.updated_at = _iso_now()
    log(db, user_id=principal.audit_actor, user_name=principal.audit_actor, table_name="clients",
        record_id=record.id, action="UPDATE", field_name=",".join(sorted(updates)), new_value=source,
        client_id=record.id, tenant_id=principal.tenant_id)
    db.flush()
    payload = client_payload(db, principal, record)
    entry = record_ledger(db, principal, object_type="client", ares_id=record.id, operation="update",
                          fields=list(updates), payload_sha256=payload_sha256, idempotency_key=idempotency_key,
                          etag_before=before, etag_after=resource_etag(payload))
    return payload, entry


def update_client(db: Session, principal: MachinePrincipal, ares_id: str, body: object, *, if_match: str | None,
                  payload_sha256: str, idempotency_key: str) -> tuple[int, dict]:
    """PATCH-Semantik fuer Kundenstammdaten. Reihenfolge der Sperren:
    Body -> Feldhoheit -> Objekt (Mandant) -> Verarbeitungssperre -> If-Match.
    Schreibt Fachwirkung, Audit und Ledger in die Session (Commit durch
    ``run_idempotent``)."""
    updates = check_client_fields(db, principal, body)
    if not if_match:
        raise DomainError(ReasonCode.API_PRECONDITION_REQUIRED, "Header If-Match fehlt.", http_status=428)
    record, before = lock_writable_client(db, principal, ares_id)
    if before not in [tag.strip() for tag in if_match.split(",")]:
        raise DomainError(ReasonCode.API_PRECONDITION_FAILED,
                          "Der Stand wurde inzwischen geaendert; bitte neu lesen.", http_status=412)
    payload, entry = apply_client_fields(db, principal, record, updates, before=before,
                                         payload_sha256=payload_sha256, idempotency_key=idempotency_key,
                                         source="api_v1")
    payload["ledger_id"] = entry.id
    return 200, payload
