"""Zentrales Risk-Budget-Freigabe-Gate (RISK-BUDGET-FINALIZATION-001, Rest).

Vorher pruefte NUR die Finalisierung (routers/review.py::
_validate_recommendation_for_finalization) die Risikobudget-Treue der
verankerten Soll-Allokation -- und selbst dort war ein fehlender
Ist-Risikoanteil nur eine Warnung. Die staerkeren Freigabekanaele
(Advisory-Report-PDF, Signatur eines Empfehlungsdokuments, Weiterleitung
an das Asset Management) riefen die Pruefung gar nicht auf: eine
Allokation, die das Risikobudget des Kunden verletzt oder deren
Budget-Treue nicht belegbar ist, konnte damit als Kunden-PDF exportiert,
unterzeichnet oder zur Ausfuehrung weitergeleitet werden.

Diese Datei ist die EINE Quelle der Pruefung:

- ``risk_budget_release_findings(allocation)`` -- reine Pruefung der
  typisierten Spalten ``risk_budget_bps_at_generation`` und
  ``risky_fraction_bps_at_generation`` der verankerten Allokation. Die
  Finalisierung nutzt sie fuer ihre Fehlerliste (422 wie bisher).
- ``assert_recommendation_release_eligible(...)`` -- das Gate fuer die
  Freigabekanaele. Wirft ``DomainError`` (409) mit stabilem Reason-Code,
  BEVOR der Kanal irgendeine Wirkung hat (kein PDF, keine Signatur, kein
  Handoff).

Fail-closed: fehlt der Nachweis (Budget oder Ist-Risikoanteil fehlt bzw.
ist nicht lesbar), wird blockiert -- "nicht belegbar" ist nicht
"eingehalten". Heilmittel ist immer dasselbe: Allokation neu generieren
(liefert den Nachweis) bzw. Risikoprofil/Bausteine anpassen (bei
Verletzung).
"""
from __future__ import annotations

import json
import re as _re
import unicodedata as _unicodedata
from dataclasses import dataclass as _dataclass
from datetime import date, date as _date, datetime, timezone
from zoneinfo import ZoneInfo
from types import SimpleNamespace
from typing import Any, Callable, Optional

from sqlalchemy import bindparam, text
from sqlalchemy import text as _sql_text
from sqlalchemy.orm import Session

from core import product_evidence
from core import sustainability_preference as sustainability
from core.client_signature_proof import ANY_MANDATE_TYPE
from core.client_signature_proof import client_signed_at as _proof_client_signed_at
from core.client_signature_proof import client_signed_document as _proof_client_signed_document
from core.customer_terms import (
    CONTRACT_MANDATE_TYPE_MISMATCH_TEXT,
    contract_default_texts as _contract_default_texts,
    contract_mandate_type_key,
    evidence_mandate_type_binding,
    stored_contract_mandate_type,
)
from core.evidence import SCHEME_V1, evidence_hash
from core.reason_codes import DomainError, ReasonCode
from models.allocation import TargetAllocation
from services.portfolio_engine import run_exclusion_evidence_status

RISK_BUDGET_EVIDENCE_MISSING = "RISK_BUDGET_EVIDENCE_MISSING"
RISK_BUDGET_VIOLATED = "RISK_BUDGET_VIOLATED"
RELEASE_ALLOCATION_MISSING = "RELEASE_ALLOCATION_MISSING"

CHANNEL_ADVISORY_PDF = "advisory_pdf"
CHANNEL_SIGNATURE = "signature"

# CCX P5 (Vertrag §8.4): Envelope-/Artefakt-Gate der Berater- und Vor-Ort-
# Signatur. Implementiert im P4/P5-Gate (services/allocation_publication_gate.py),
# das sich beim Import hier registriert -- Abhaengigkeit umgedreht, weil der
# P4-Gate dieses Modul importiert (kein Zyklus, keine neue Modulkante der
# Signatur-Router). Nicht registriert = fail-closed.
_SIGNATURE_ENVELOPE_GATE: dict = {}


def register_signature_envelope_gate(require, record, advisor_channel: str, replay=None) -> None:
    _SIGNATURE_ENVELOPE_GATE.update(require=require, record=record, advisor_channel=advisor_channel)
    if replay is not None:
        _SIGNATURE_ENVELOPE_GATE["replay"] = replay


def _signature_gate(name: str):
    gate = _SIGNATURE_ENVELOPE_GATE.get(name)
    if gate is None:
        raise DomainError(
            ReasonCode.CCX_CHANNEL_BINDING_MISSING,
            "Signatur gesperrt: das Kanal-Gate des Beratungsentscheids ist nicht verfügbar.",
            http_status=409, extra={"channel": CHANNEL_SIGNATURE},
        )
    return gate


def require_signature_envelope(db: Session, mandate: Any, document: Any, *, channel: str, user: Any,
                               ip_address: Optional[str] = None):
    """CCX P5: ``(decision, publication)`` fuer Entscheid-Dokumente, ``None`` fuer
    Dokumente ohne Entscheidbezug; sonst 409 (``CCX_SIGNATURE_ENVELOPE_OUTDATED``
    bzw. FX-Code)."""
    return _signature_gate("require")(db, mandate, document, channel=channel, user=user, ip_address=ip_address)


def verify_archive_replay(db: Session, document: Any, pdf_bytes: bytes):
    """P5b / N-925-04 (§8.3): Archiv-Wiedergabe nur bei Bytes-Hash-Gleichheit
    mit der Kanalzeile; Rueckgabe = Envelope-Bezug (Pruefnummer, Fassung) oder
    ``None`` fuer Dokumente ohne Kanalzeile (Wiedergabe wie bisher)."""
    return _signature_gate("replay")(db, document, pdf_bytes)


def record_signature_publication(db: Session, binding, *, mandate: Any, artifact_id: str, user: Any,
                                 channel: Optional[str] = None):
    """CCX P5: Kanalzeile der Signatur (Envelope-, Payload-, Render-Hash)."""
    decision, publication = binding
    return _signature_gate("record")(
        db, decision, mandate=mandate, channel=channel or _signature_gate("advisor_channel"),
        artifact_id=artifact_id, channel_payload_hash=publication.channel_payload_hash,
        render_hash=publication.render_hash, user=user,
    )
CHANNEL_HANDOFF = "handoff"
# H8: Finalisierung als eigener Kanal des Kundeninformations-/KYC-Gates.
CHANNEL_FINALIZATION = "finalization"
# CCX-P4: Publikation der Soll-Allokation (services/allocation_publication_gate.py).
CHANNEL_PUBLICATION = "allocation_publication"

_CHANNEL_LABELS = {
    CHANNEL_ADVISORY_PDF: "Der Advisory-Report kann nicht exportiert werden",
    CHANNEL_SIGNATURE: "Das Dokument kann nicht unterzeichnet werden",
    CHANNEL_HANDOFF: "Die Handelsliste kann nicht weitergeleitet werden",
    CHANNEL_FINALIZATION: "Die Empfehlung kann nicht finalisiert werden",
    CHANNEL_PUBLICATION: "Die Soll-Allokation kann nicht publiziert werden",
}

# Dokumenttypen, die die Anlageempfehlung/Soll-Allokation verkoerpern. Ein
# Beratungsvertrag, eine Risikoprofilierung oder "Sonstiges" haengen nicht
# an der Allokation und bleiben unabhaengig vom Risikobudget signierbar.
RECOMMENDATION_DOCUMENT_TYPES = frozenset({
    "Anlagestrategie",
    "Anlagerezept",
    "Beratungsprotokoll",
    "Eignungsprüfung",
    "Override-Zustimmung",
    "Kostenausweis",
})

_EVIDENCE_MISSING_MESSAGE = (
    "Die Einhaltung des Risikobudgets ist für die aktuelle Soll-Allokation "
    "nicht nachgewiesen (Risikobudget oder Ist-Risikoanteil fehlt bzw. ist "
    "nicht lesbar). Bitte die Allokation neu generieren, damit der Nachweis "
    "vorliegt."
)


def risk_budget_release_findings(allocation: Any) -> list[tuple[str, str]]:
    """``[(reason_code, message)]`` fuer die Risikobudget-Treue der Allokation.

    Leere Liste = Nachweis vorhanden und Budget eingehalten.
    """
    budget = getattr(allocation, "risk_budget_bps_at_generation", None)
    realized = getattr(allocation, "risky_fraction_bps_at_generation", None)
    if budget is None or realized is None:
        return [(RISK_BUDGET_EVIDENCE_MISSING, _EVIDENCE_MISSING_MESSAGE)]
    try:
        budget_int = int(budget)
        realized_int = int(realized)
    except (TypeError, ValueError):
        return [(RISK_BUDGET_EVIDENCE_MISSING, _EVIDENCE_MISSING_MESSAGE)]
    if realized_int > budget_int:
        # Zahlen in die Meldung: der Berater muss sehen, WIE weit er
        # darueber liegt, um Risikoprofil oder Bausteine als Stellschraube
        # zu waehlen.
        return [(
            RISK_BUDGET_VIOLATED,
            "Die Soll-Allokation verletzt das Risikobudget des "
            f"Risikoprofils: Ist-Risikoanteil {realized_int / 100:.2f} % "
            f"gegen Budget {budget_int / 100:.2f} %. Risikoprofil oder "
            "Bausteine anpassen und die Allokation neu generieren.",
        )]
    return []


def risk_budget_release_errors(allocation: Any) -> list[str]:
    """Nur die Meldungen -- fuer die Fehlerliste der Finalisierung."""
    return [message for _code, message in risk_budget_release_findings(allocation)]


def _current_allocation(db: Session, mandate: Any) -> Any:
    return (
        db.query(TargetAllocation)
        .filter(
            TargetAllocation.mandate_id == mandate.id,
            TargetAllocation.is_current == 1,
            TargetAllocation.deleted_at.is_(None),
        )
        .first()
    )


def _run_allocation(db: Session, mandate: Any, run: Any) -> Any:
    if not getattr(run, "target_allocation_id", None):
        return None
    return (
        db.query(TargetAllocation)
        .filter(
            TargetAllocation.id == run.target_allocation_id,
            TargetAllocation.mandate_id == mandate.id,
            TargetAllocation.deleted_at.is_(None),
        )
        .first()
    )


# H285-17a: Nachweis-Gueltigkeit nach Kalendertag Europe/Zurich (wie die
# Erfassung «gueltig ab heute»), nicht nach UTC-Datum (00:00-01/02:00 Lokalzeit
# galt ein Nachweis von heute sonst als noch nicht gueltig).
def _today_utc() -> str:
    return datetime.now(ZoneInfo("Europe/Zurich")).date().isoformat()


def _evidence_query(db: Session):
    return lambda sql, params: db.execute(_sql_text(sql), params).mappings().all()


def _assert_product_evidence_release(db: Session, run_id: str, *, channel: str, audit=None) -> None:
    """C-COMP-02: der gebundene Evidenzsatz des Laufs muss HEUTE unveraendert
    wirksam sein (core.product_evidence, dieselbe Regel wie das Gate)."""
    defect, payload, _items = product_evidence.run_evidence_state(
        _evidence_query(db), run_id, today=_today_utc(),
    )
    if defect is None:
        return
    if audit is not None:
        audit(json.dumps({
            "event": "product_evidence_blocked", "code": defect.code, "channel": channel, "run_id": run_id,
            "product_id": defect.product_id, "evidence_kind": defect.kind,
            "bound_items": len((payload or {}).get("items") or ()),
        }, sort_keys=True), {
            "decision_id": run_id, "audit_table": "product_evidence_snapshots",
            "audit_field": "product_evidence_blocked",
        })
    raise DomainError(
        ReasonCode(defect.code),
        f"{_CHANNEL_LABELS.get(channel, 'Freigabe nicht möglich')}: {defect.message()} "
        "Bitte den Produktnachweis klären und die Empfehlung neu berechnen.",
        http_status=409,
        extra={"channel": channel, "product_id": defect.product_id, "evidence_kind": defect.kind},
    )


def _evidence_run_ids(db: Session, mandate: Any, allocation: Any, run: Any) -> list[str]:
    """Laeufe, deren Produkte der Kanal zeigen kann: der uebergebene Lauf; sonst
    der gezeigte und der finale Lauf der Allokation. Ohne Produktposition gibt
    es kein empfohlenes Produkt zu belegen (reine Strategie)."""
    if run is not None:
        return [str(run.id)]
    rows = db.execute(text(
        "SELECT r.id FROM recommendation_runs r WHERE r.mandate_id = :mandate_id "
        "AND r.target_allocation_id = :target_allocation_id AND (r.result_status = 'Final' OR r.id = :current) "
        "AND EXISTS (SELECT 1 FROM recommendation_positions rp WHERE rp.run_id = r.id) ORDER BY r.id"
    ), {"mandate_id": mandate.id, "target_allocation_id": allocation.id,
        "current": current_run_id(db, mandate, allocation)}).all()
    return [str(row[0]) for row in rows]


PRODUCT_DATA_LOCK_PREFIX = "ares-product-data:"


def _sqlite_read_snapshot(db: Session):
    """SQLite: oeffnet eine verzoegerte Lesetransaktion, falls keine laeuft, und
    gibt (rohe Verbindung, Schreibzaehler) zurueck (sonst None). Alle Lesebefehle bis zum
    Schliessen sehen denselben Stand; pysqlite liest sonst Befehl fuer Befehl
    im Autocommit. Eine bereits laufende Transaktion (z. B. die Schreibsperre
    der Finalisierung) bleibt unangetastet."""
    if db.get_bind().dialect.name != "sqlite":
        return None
    db.flush()  # offene ORM-Aenderungen zuerst: dann laeuft bereits eine Schreibtransaktion
    raw = db.connection().connection.dbapi_connection
    if raw.in_transaction:
        return None
    raw.execute("BEGIN")
    return raw, raw.total_changes


def _close_sqlite_read_snapshot(snapshot) -> None:
    """Beendet nur die eigene, reine Lesetransaktion; hat jemand darin
    geschrieben (z. B. das Sperr-Audit committet selbst), bleibt sie stehen."""
    if snapshot is None:
        return
    raw, changes = snapshot
    if raw.in_transaction and raw.total_changes == changes:
        raw.rollback()


PRODUCT_DATA_REAPPROVAL_MESSAGE = (
    "Wesentliche Produktdaten wurden geändert und sind noch nicht erneut freigegeben "
    "(Vier-Augen-Freigabe der Eignungsregel ausstehend). Bitte die Freigabe einholen "
    "und die Empfehlung danach neu berechnen."
)


def _assert_product_data_release(db: Session, mandate: Any, run_ids: list[str], *, channel: str,
                                 audit=None) -> None:
    """Codex H-291 3.1 (#1072 x #1073): ein Produkt, dessen wesentliche Daten
    seit der Freigabe geaendert wurden, wirkt in keinem Kundenkanal, bevor eine
    zweite Person die Aenderung freigegeben hat. Massgebend ist die fuer das
    Mandat sichtbare, ausgesetzte Eignungsregel des Produkts (Status
    ``approved`` mit ``valid_to``: services.product_eligibility_governance.
    rule_awaits_product_reapproval). Die Aussetzung erfasst jede
    Jurisdiktion des Produkts (suspend_rules_for_material_change); das Gate
    sperrt deshalb jurisdiktionsunabhaengig (kein eigener Jurisdiktions-
    Fallback neben resolve_pack).

    Codex H-297 C297-01: massgebend ist zuerst der Pruefstatus AM Produkt
    (offene wesentliche Version, ``products.product_data_version`` <>
    ``product_data_approved_version``) -- er sperrt auch bei Zulassung nur
    ueber eine Selektor-/Gruppenregel.

    PostgreSQL: die Produktzeilen werden bis zum Ende der Kanal-Transaktion
    geteilt gesperrt; eine gleichzeitige Produktdatenaenderung (Zeilensperre
    ``FOR UPDATE``) wartet, bis der Kanal abgeschlossen ist, und ein Kanal
    nach ihr sieht die Sperre."""
    if not run_ids:
        return
    params = {
        "run_ids": list(run_ids),
        "tenant": str(getattr(mandate, "tenant_id", None) or _DEFAULT_TENANT_ID),
    }
    products_of_runs = "SELECT rp.product_id FROM recommendation_positions rp WHERE rp.run_id IN :run_ids"
    if str(db.get_bind().dialect.name).startswith("postgresql"):
        # Codex H-297b F5: geteilte Transaktions-Advisory-Sperre je Produkt
        # (die Aenderung nimmt sie exklusiv, routers/review.py::
        # _lock_product_for_change). Sie wirkt auch fuer Plattformprodukte
        # (tenant_id NULL): deren Zeilen darf eine Tenant-Sitzung unter RLS
        # nicht sperren, FOR SHARE trifft sie dort nicht.
        for (product_id,) in db.execute(text(
            f"SELECT DISTINCT p.product_id FROM ({products_of_runs}) p ORDER BY p.product_id"
        ).bindparams(bindparam("run_ids", expanding=True)), {"run_ids": params["run_ids"]}).all():
            db.execute(text("SELECT pg_advisory_xact_lock_shared(hashtextextended(:key, 0))"),
                       {"key": f"{PRODUCT_DATA_LOCK_PREFIX}{product_id}"})
        db.execute(text(
            f"SELECT p.id FROM products p WHERE p.id IN ({products_of_runs}) ORDER BY p.id FOR SHARE"
        ).bindparams(bindparam("run_ids", expanding=True)), {"run_ids": params["run_ids"]}).all()
    # Codex H-297b F5 (SQLite): alle Lesebefehle des Gates (ausgesetzte Regeln,
    # Aenderung nach der Berechnung) aus EINEM Stand; die Lesetransaktion endet
    # mit dem Gate (keine Sperre ueber das Rendern hinaus). Zwischen Gate und
    # finaler Archivablage prueft _archive_final erneut (F2).
    snapshot = _sqlite_read_snapshot(db)
    try:
        _assert_product_data_state(db, params, products_of_runs, run_ids, channel=channel, audit=audit)
    finally:
        _close_sqlite_read_snapshot(snapshot)


def _assert_product_data_state(db: Session, params: dict, products_of_runs: str, run_ids: list[str], *,
                               channel: str, audit=None) -> None:
    visible = (
        "(({a}.tenant_scope = 'global' AND {a}.tenant_id IS NULL) "
        "OR ({a}.tenant_scope IN ('global', 'tenant') AND {a}.tenant_id = :tenant))"
    )
    rows = db.execute(text(
        "SELECT DISTINCT r.product_id FROM product_eligibility_rules r "
        "JOIN product_eligibility_rule_sets s ON s.id = r.rule_set_id "
        "WHERE r.status = 'approved' AND r.valid_to IS NOT NULL "
        f"AND r.product_id IN ({products_of_runs}) "
        f"AND {visible.format(a='r')} AND {visible.format(a='s')} ORDER BY r.product_id"
    ).bindparams(bindparam("run_ids", expanding=True)), params).all()
    # Codex H-297 C297-01: offener Pruefstatus AM Produkt (wesentliche Version
    # nicht freigegeben) -- unabhaengig davon, ob eine exakte Regel existiert.
    pending = db.execute(text(
        f"SELECT DISTINCT p.id FROM products p WHERE p.id IN ({products_of_runs}) "
        "AND COALESCE(p.product_data_version, 0) <> COALESCE(p.product_data_approved_version, 0) "
        "ORDER BY p.id"
    ).bindparams(bindparam("run_ids", expanding=True)), params).all()
    product_ids = sorted({str(row[0]) for row in rows} | {str(row[0]) for row in pending})
    if not product_ids:
        _assert_runs_calculated_after_product_changes(db, params, visible, channel=channel, audit=audit)
        return
    if audit is not None:
        audit(json.dumps({
            "event": "product_data_reapproval_blocked", "code": ReasonCode.PRODUCT_DATA_REAPPROVAL_REQUIRED.value,
            "channel": channel, "run_ids": sorted(run_ids), "product_ids": product_ids,
        }, sort_keys=True), {
            "decision_id": sorted(run_ids)[0], "audit_table": "product_eligibility_rules",
            "audit_field": "product_data_reapproval_blocked",
        })
    raise DomainError(
        ReasonCode.PRODUCT_DATA_REAPPROVAL_REQUIRED,
        f"{_CHANNEL_LABELS.get(channel, 'Freigabe nicht möglich')}: {PRODUCT_DATA_REAPPROVAL_MESSAGE}",
        http_status=409,
        extra={"channel": channel, "product_ids": product_ids},
    )


PRODUCT_DATA_CHANGED_AFTER_CALCULATION_MESSAGE = (
    "Die Empfehlung wurde vor einer wesentlichen Änderung der Produktdaten berechnet; "
    "sie zeigt nicht mehr die freigegebenen Produktdaten. Bitte die Empfehlung neu "
    "berechnen und finalisieren."
)


def _utc_instant(value: Any) -> Optional[datetime]:
    """ISO-Zeitstempel ('Z' oder '+00:00', mit/ohne Bruchteil) -> UTC; unlesbar -> None."""
    raw = str(value or "").strip()
    if not raw:
        return None
    if raw[-1] in "Zz":
        raw = raw[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def _assert_runs_calculated_after_product_changes(db: Session, params: dict, visible: str, *, channel: str,
                                                  audit=None) -> None:
    """Codex H-297b F3 (zu H-291 3.1): ein Lauf, dessen Produktdaten sich NACH
    seiner Berechnung wesentlich geaendert haben, ist veraltet -- auch wenn die
    neue Fassung inzwischen freigegeben ist. Sonst ginge der alte Entscheid
    (berechnet mit den alten Daten) mit den neuen Daten an den Kunden; das ist
    weder die alte genehmigte Fassung noch eine Sperre.

    Vergleich Lauf <-> heutige Produktdaten ueber die Kette der Eignungsregeln:
    jede wesentliche Aenderung setzt die freigegebene Regel des Produkts zum
    Aenderungszeitpunkt aus (``valid_to``); die Folgeregel wird erst spaeter
    freigegeben (Luecke, services/product_eligibility_governance.py::
    supersession_chain_violations). Eine gewoehnliche Abloesung endet dagegen
    genau mit der Freigabe der Folgeregel (``valid_to == approved_at``). Liegt
    ein solches Aenderungsende nicht vor der Berechnung des Laufs
    (``recommendation_runs.created_at``; gleicher Zeitpunkt = veraltet,
    fail-closed), sperrt jeder Kanal typisiert:
    ``PRODUCT_DATA_CHANGED_AFTER_CALCULATION`` -- Neuberechnung Pflicht.

    Codex H-297 C297-01: zusaetzlich (und auch ohne exakte Regel, z. B. bei
    Zulassung ueber eine Selektorregel) der Zeitpunkt der letzten wesentlichen
    Aenderung am Produkt (``products.product_data_changed_at``). Der versiegelte
    Entscheid selbst wird nicht veraendert: das unveraenderte Archivexemplar
    bleibt byte-identisch abrufbar (GET .../documents/{id}/pdf); gesperrt ist
    nur jede NEUE Kundenverwendung (Druck, Signatur, Publikation, Handoff)."""
    rows = db.execute(text(
        "SELECT DISTINCT rp.run_id, run.created_at, r.id, r.product_id, r.valid_to "
        "FROM recommendation_positions rp "
        "JOIN recommendation_runs run ON run.id = rp.run_id "
        "JOIN product_eligibility_rules r ON r.product_id = rp.product_id "
        "JOIN product_eligibility_rule_sets s ON s.id = r.rule_set_id "
        "WHERE rp.run_id IN :run_ids AND r.status IN ('approved', 'retired') "
        "AND r.approved_at IS NOT NULL AND r.valid_to IS NOT NULL "
        f"AND {visible.format(a='r')} AND {visible.format(a='s')}"
    ).bindparams(bindparam("run_ids", expanding=True)), params).all()
    stale: dict[str, set] = {}
    # Codex H-297 C297-01: Zeitpunkt der letzten wesentlichen Aenderung AM
    # Produkt (auch ohne exakte Regel, z. B. Selektorregel).
    for run_id, calculated_at, product_id, changed_at in db.execute(text(
        "SELECT DISTINCT rp.run_id, run.created_at, p.id, p.product_data_changed_at "
        "FROM recommendation_positions rp "
        "JOIN recommendation_runs run ON run.id = rp.run_id "
        "JOIN products p ON p.id = rp.product_id "
        "WHERE rp.run_id IN :run_ids AND p.product_data_changed_at IS NOT NULL"
    ).bindparams(bindparam("run_ids", expanding=True)), params).all():
        changed, calculated = _utc_instant(changed_at), _utc_instant(calculated_at)
        if changed is None or calculated is None or changed >= calculated:
            stale.setdefault(str(run_id), set()).add(str(product_id))
    successor_starts: dict[str, set] = {}
    for supersedes_id, approved_at in db.execute(text(
        "SELECT n.supersedes_id, n.approved_at FROM product_eligibility_rules n "
        "WHERE n.supersedes_id IN :rule_ids AND n.approved_at IS NOT NULL "
        "AND n.status IN ('approved', 'retired')"
    ).bindparams(bindparam("rule_ids", expanding=True)), {"rule_ids": sorted({str(r[2]) for r in rows} or {""})}).all():
        successor_starts.setdefault(str(supersedes_id), set()).add(_utc_instant(approved_at))
    for run_id, calculated_at, rule_id, product_id, valid_to in rows:
        ended = _utc_instant(valid_to)
        calculated = _utc_instant(calculated_at)
        if ended is not None and ended in successor_starts.get(str(rule_id), set()):
            continue  # gewoehnliche Abloesung, keine Datenaenderung
        if ended is None or calculated is None or ended >= calculated:
            stale.setdefault(str(run_id), set()).add(str(product_id))
    if not stale:
        return
    product_ids = sorted(set().union(*stale.values()))
    if audit is not None:
        audit(json.dumps({
            "event": "product_data_changed_after_calculation",
            "code": ReasonCode.PRODUCT_DATA_CHANGED_AFTER_CALCULATION.value,
            "channel": channel, "run_ids": sorted(stale), "product_ids": product_ids,
        }, sort_keys=True), {
            "decision_id": sorted(stale)[0], "audit_table": "product_eligibility_rules",
            "audit_field": "product_data_changed_after_calculation",
        })
    raise DomainError(
        ReasonCode.PRODUCT_DATA_CHANGED_AFTER_CALCULATION,
        f"{_CHANNEL_LABELS.get(channel, 'Freigabe nicht möglich')}: {PRODUCT_DATA_CHANGED_AFTER_CALCULATION_MESSAGE}",
        http_status=409,
        extra={"channel": channel, "run_ids": sorted(stale), "product_ids": product_ids},
    )


def assert_client_output_product_release(db: Session, mandate: Any, *, channel: str, audit=None) -> None:
    """Codex H-297b F1/F2 (zu H-291 3.1): das EINE Vorgate der Produktfreigabe
    fuer jede kundenwirksame Ausgabe ausserhalb des zentralen Gates --
    Kunden-PDFs (Anlagestrategie, Asset Allocation, Anlagerezept, Protokoll,
    Kostenausweis, Beratungsentscheid, Depotcheck), React-Beratungsbericht,
    Kundenportal und die finale Archivablage (``_archive_final``). Geprueft
    werden dieselben Laeufe wie im zentralen Gate (der gezeigte und der finale
    Lauf der aktuellen Soll-Allokation, ``_evidence_run_ids``) mit derselben
    Logik (``_assert_product_data_release``); ohne Soll-Allokation zeigt die
    Ausgabe keine empfohlenen Produkte. VOR jedem Rendern/Archivieren.
    tests/test_h297b_client_output_product_gate.py prueft statisch, dass jede
    kundenwirksame Route (REPORT_ROUTE_CLASSIFICATION) dieses Vorgate ruft."""
    allocation = _current_allocation(db, mandate)
    if allocation is None:
        return
    _assert_product_data_release(
        db, mandate, _evidence_run_ids(db, mandate, allocation, None), channel=channel, audit=audit,
    )


def assert_recommendation_release_eligible(
    db: Session,
    mandate: Any,
    *,
    channel: str,
    run: Optional[Any] = None,
    audit: Optional[Any] = None,
) -> None:
    """Zentrales Freigabe-Gate fuer PDF, Signatur und Handoff.

    Bezug:
    - mit ``run`` (Handoff): die im Run verankerte Allokation. Ein Run ohne
      gueltige Allokation ist nicht freigebbar (409).
    - ohne ``run`` (Advisory-PDF, Signatur): die aktuelle Soll-Allokation
      des Mandats -- genau die, die der Advisory-Report publiziert
      (services/advisory_report.py::_cached_current_ta). Existiert keine,
      wird keine Strategie publiziert und es gibt kein Risikobudget zu
      belegen.

    Wirft ``DomainError`` (409, detail={reason_code, message, channel, ...});
    neben dem Risikobudget auch ``CMA_ADR12A_HOLD`` (KGV-aktive CMA).
    """
    if run is not None:
        allocation = _run_allocation(db, mandate, run)
        if allocation is None:
            raise DomainError(
                RELEASE_ALLOCATION_MISSING,
                (
                    f"{_CHANNEL_LABELS.get(channel, 'Freigabe nicht möglich')}: "
                    "die Empfehlung ist keiner gültigen Soll-Allokation "
                    "zugeordnet. Bitte die Allokation neu generieren."
                ),
                http_status=409,
                extra={"channel": channel},
            )
    else:
        allocation = _current_allocation(db, mandate)
        if allocation is None:
            return
    # Codex H-291 3.1: wesentlich geaenderte, noch nicht erneut freigegebene
    # Produktdaten sperren PDF, Signatur, Handoff und Publikation typisiert.
    _assert_product_data_release(
        db, mandate, _evidence_run_ids(db, mandate, allocation, run), channel=channel, audit=audit,
    )
    # E2b / N-888-01: Kundenausschluesse (Nachhaltigkeitspraeferenz) als
    # Untergrenze -- dieselbe Pruefung wie Produktlauf und Finalize.
    assert_sustainability_preference_floor(
        db, mandate, allocation=allocation, channel=channel, audit=audit,
    )
    # E2b Nachtrag 1: die Produktauswahl muss die Kundenausschluesse am
    # Produkt belegt erfuellen (Handoff: der Lauf; sonst der juengste Lauf
    # der Allokation).
    assert_run_evidence(
        db, mandate, run.id if run is not None else current_run_id(db, mandate, allocation),
        channel=channel, audit=audit,
    )
    # CMA-001 / ADR-12a-Release-Hold: keine Freigabe, solange die CMA der
    # Allokation eine ungeklaerte KGV-Bewertungsanpassung traegt
    # (services/cma_valuation_hold.py).
    from services.cma_valuation_hold import assert_allocation_cma_without_adr12a_hold

    assert_allocation_cma_without_adr12a_hold(
        db,
        allocation,
        channel=channel,
        channel_label=_CHANNEL_LABELS.get(channel, "Freigabe nicht möglich"),
    )
    findings = risk_budget_release_findings(allocation)
    if not findings:
        # C-COMP-02: derselbe versiegelte Produktnachweis schuetzt Publikation,
        # Kunden-PDF, Signatur, Vor-Ort-Signatur und Handoff.
        for evidence_run_id in _evidence_run_ids(db, mandate, allocation, run):
            _assert_product_evidence_release(db, evidence_run_id, channel=channel, audit=audit)
        return
    reason_code, message = findings[0]
    raise DomainError(
        reason_code,
        (
            f"{_CHANNEL_LABELS.get(channel, 'Freigabe nicht möglich')}. "
            f"{message}"
        ),
        http_status=409,
        extra={
            "channel": channel,
            "target_allocation_id": getattr(allocation, "id", None),
        },
    )


# ---------------------------------------------------------------------------
# Risikoprofil-Signoff (CIO-Entscheid 2026-10-24)
# ---------------------------------------------------------------------------
#
# Ein Signoff im Zustand ``integrity_mismatch`` (Zeile oder fachliche Bindung
# passt nicht mehr zum Assessment, services/risk_profile_signoff.py::
# verify_signoff_binding) wurde in Kundendokumenten bisher nur als "nicht
# gueltig" ausgewiesen. Jetzt sperren dieselben Freigabekanaele fail-closed.
# Legacy-Zustaende (unsigniert, Altsignatur ohne Signoff, "neue Signatur
# erforderlich") bleiben wie bisher -- sie behaupten keine gueltige Signatur.
# Der interne Advisory-Report zeigt den Zustand weiter an; die
# Kundenportal-Sicht desselben Reports ist gesperrt (neutrale Meldung).

RISK_PROFILE_SIGNOFF_MISMATCH = "RISK_PROFILE_SIGNOFF_MISMATCH"

CHANNEL_CLIENT_PDF = "client_pdf"
_CHANNEL_LABELS[CHANNEL_CLIENT_PDF] = "Das Kundendokument kann nicht erstellt werden"
CHANNEL_CLIENT_PORTAL = "client_portal"
_CHANNEL_LABELS[CHANNEL_CLIENT_PORTAL] = "Der Kundenportal-Bericht kann nicht angezeigt werden"

# Neutrale Kundenmeldung (Kundenportal): keine internen Details, der
# Reason-Code steht nur in Log und Audit.
CLIENT_PORTAL_UNAVAILABLE_MESSAGE = (
    "Ihr Bericht wird derzeit aktualisiert – bitte wenden Sie sich an Ihre "
    "Beraterin oder Ihren Berater."
)

# Kundenrelevante bzw. kundensignierbare Dokumenttypen, die das Risikoprofil
# des Kunden tragen und deshalb eine gueltige Signoff-Bindung voraussetzen.
SIGNOFF_BOUND_DOCUMENT_TYPES = frozenset({
    "Anlagestrategie",
    "Risikoprofilierung",
    "Beratungsprotokoll",
    "Eignungsprüfung",
    "Override-Zustimmung",
    "Kostenausweis",
    "Anlagerezept",
})

_SIGNOFF_MISMATCH_MESSAGE = (
    "Die Risikoprofil-Signatur passt nicht mehr zum gespeicherten Profil – "
    "Profil prüfen und neu signieren."
)


def assert_risk_signoff_release_eligible(
    db: Session,
    mandate: Any,
    *,
    channel: str,
) -> None:
    """409, wenn der Signoff des aktuellen Risikoprofils ``integrity_mismatch``
    ist -- dieselbe Pruefung wie API/PDF-Anzeige (``signoff_state`` +
    ``resolve_signoff_binding``), VOR jeder Wirkung des Kanals.

    Ohne aktuelles Risikoprofil oder ohne gebundene Signatur passiert nichts
    (unveraendertes Verhalten; andere Gates sind dafuer zustaendig)."""
    from services.portfolio_engine import _current_risk_assessment_or_none
    from services.risk_profile_signoff import (
        STATUS_SIGNED,
        resolve_signoff_binding,
        signoff_state,
    )

    try:
        assessment = _current_risk_assessment_or_none(db, mandate.id)
    except ValueError:
        # Mehrdeutiger Anker: eigener Fehlerpfad der Kanaele, hier nichts
        # zusaetzlich zu belegen.
        return
    if assessment is None or signoff_state(assessment) != STATUS_SIGNED:
        return
    binding = resolve_signoff_binding(db, assessment)
    if binding is not None and binding.verified:
        return
    mismatches = list(binding.mismatches) if binding is not None else ["signoff_missing"]
    if binding is not None and not binding.row_verified and "signoff_row" not in mismatches:
        mismatches.append("signoff_row")
    raise DomainError(
        RISK_PROFILE_SIGNOFF_MISMATCH,
        (
            f"{_CHANNEL_LABELS.get(channel, 'Freigabe nicht möglich')}. "
            f"{_SIGNOFF_MISMATCH_MESSAGE}"
        ),
        http_status=409,
        extra={
            "channel": channel,
            "risk_assessment_id": getattr(assessment, "id", None),
            "signoff_id": getattr(assessment, "signoff_id", None),
            "integrity_mismatches": mismatches,
        },
    )


def assert_current_allocation_without_adr12a_hold(
    db: Session,
    mandate: Any,
    *,
    channel: str,
) -> None:
    """CMA-001 / ADR-12a-Release-Hold fuer Kundenkanaele ohne Risikobudget-
    Gate (Kunden-PDFs mit Strategie/Positionen, Kundenportal): 409
    ``CMA_ADR12A_HOLD``, wenn die CMA der aktuellen Soll-Allokation eine
    ungeklaerte KGV-Bewertungsanpassung traegt. Ohne aktuelle Allokation
    wird keine Strategie publiziert -- nichts zu sperren."""
    from services.cma_valuation_hold import assert_allocation_cma_without_adr12a_hold

    allocation = _current_allocation(db, mandate)
    if allocation is None:
        return
    assert_allocation_cma_without_adr12a_hold(
        db,
        allocation,
        channel=channel,
        channel_label=_CHANNEL_LABELS.get(channel, "Freigabe nicht möglich"),
    )


# ---------------------------------------------------------------------------
# H8 C-2 / C-5 (Compliance-Audit 2026-11-07, Luecken 2 und 5):
# Kundeninformation nach Art. 8/9 FIDLEG und GwG-Bestaetigung als Gate vor
# Finalisierung und Vertragsunterzeichnung.
# ---------------------------------------------------------------------------
#
# Fail-closed, ohne Override:
# - Rechtliche Angaben der Firma (models/tenant.py::TenantLegalProfile) fehlen
#   oder sind unvollstaendig -> Sperre mit Liste der fehlenden Angaben. Ares
#   belegt keinen Wert vor (keine Firma, Adresse, Ombudsstelle, Aufsicht).
# - Sitz ausserhalb der abgebildeten Regime (heute nur Schweiz = FIDLEG) ->
#   Sperre statt stiller Freigabe.
# - Kein gueltiger Abgabenachweis der Kundeninformation (archiviertes PDF,
#   Byte-Hash stimmt) oder Abgabe erst NACH dem Vertragsabschluss -> Sperre.
# - GwG: Frage "handelt auf eigene Rechnung" unbeantwortet, keine KYC-
#   Bestaetigung, fehlende Vier-Augen-Freigabe bei PEP/erhoehtem Risiko,
#   ueberfaellige Aktualisierung, PEP-Widerspruch -> Sperre.
#
# Gelesen wird per SQL (Muster H7 N-884-04 oben): dieses Modul ist das eine
# Freigabe-Gate der Kanaele und bekommt dafuer keine neuen Modulkanten.

CLIENT_ONBOARDING_INCOMPLETE = "CLIENT_ONBOARDING_INCOMPLETE"
CLIENT_INFORMATION_TENANT_DATA_MISSING = "CLIENT_INFORMATION_TENANT_DATA_MISSING"
CLIENT_INFORMATION_REGIME_UNSUPPORTED = "CLIENT_INFORMATION_REGIME_UNSUPPORTED"
CLIENT_INFORMATION_NOT_DELIVERED = "CLIENT_INFORMATION_NOT_DELIVERED"
CLIENT_INFORMATION_DELIVERED_AFTER_CONTRACT = "CLIENT_INFORMATION_DELIVERED_AFTER_CONTRACT"
KYC_BENEFICIAL_OWNER_UNANSWERED = "KYC_BENEFICIAL_OWNER_UNANSWERED"
KYC_CONFIRMATION_MISSING = "KYC_CONFIRMATION_MISSING"
KYC_SECOND_APPROVAL_MISSING = "KYC_SECOND_APPROVAL_MISSING"
KYC_CONFIRMATION_REVIEW_OVERDUE = "KYC_CONFIRMATION_REVIEW_OVERDUE"
KYC_PEP_INCONSISTENT = "KYC_PEP_INCONSISTENT"
KYC_CONFIRMATION_SEAL_INVALID = "KYC_CONFIRMATION_SEAL_INVALID"
# C-890-01 Nachtrag 2: Zweitfreigabe begruendet abgelehnt -> nie wirksam.
KYC_CONFIRMATION_REJECTED = "KYC_CONFIRMATION_REJECTED"
# Wer als zweite Person freigeben darf; gleiche Liste wie
# services/auth.py::COMPLIANCE_APPROVER_ROLES (Test prueft die Gleichheit).
KYC_APPROVER_ROLES: tuple[str, ...] = ("admin", "super_admin", "compliance_reviewer")


CLIENT_INFORMATION_DOCUMENT_TYPE = "Kundeninformation"
# RC-CH-1 Teil 2b: -2 = Zahlendarstellung ueber den G7-Formatter (Half-up,
# fehlender Betrag "—" statt 0) und Mandatswaehrung ohne CHF-Ersatz.
# H-179 -4: Abschnitt Datenbearbeitung (Art. 19 DSG) und Zuwendungen der Depotbank.
# N-935-03 (H-187 Fixrunde 1): ohne Gebuehrenvereinbarung "Dienstleistungsgebühr: nicht vereinbart" statt Total.
# H-318b: Kostenzeilen per groesstem Rest auf das ausgewiesene Total (Zeilen = Total);
# eine Zeile kann um eine ganze Einheit vom Einzelrunden abweichen -> neue Fassung.
CLIENT_INFORMATION_TEMPLATE_VERSION = "ARES-KI-FIDLEG-6"
# Dokumenttypen, deren Unterzeichnung die Vertragsschicht beruehrt: vor jeder
# Unterschrift (auch der des Beraters allein) auf einem davon gelten die Gates
# Kundeninformation/KYC/Vertragsschicht, und die Kundeninformation gilt danach
# als «nachtraeglich» (``contract_concluded_at``). Bewusst weit: das Gate ist
# konservativ. pk69e (A1182b P1-1): diese Liste ist KEIN Nachweis, dass ein
# Vertrag abgeschlossen ist -- dafuer gilt ``CONTRACT_EVIDENCE_DOCUMENT_TYPES``.
CONTRACT_CONCLUSION_DOCUMENT_TYPES = frozenset({
    "Beratungsvertrag",
    "Anlagestrategie",
    "Anlagerezept",
})
# pk69e (A1182b P1-1): nur die Kundenunterschrift auf dem Vertrag selbst belegt
# einen abgeschlossenen Vertrag (Auftrag, Haftung, «Ihr Vertrag»). Eine
# unterschriebene Anlagestrategie oder ein Anlagerezept ist kein Vertrag; sie
# belegt nur, dass der Kunde genau diese Strategiefassung angenommen hat
# (``STRATEGY_EVIDENCE_DOCUMENT_TYPES``, ``strategy_agreed_for``).
CONTRACT_EVIDENCE_DOCUMENT_TYPES = frozenset({"Beratungsvertrag"})
STRATEGY_EVIDENCE_DOCUMENT_TYPES = frozenset({"Anlagestrategie", "Anlagerezept"})
# Sitzlaender, fuer die Ares ein Informationsregime abbildet (Art. 8/9 FIDLEG).
CLIENT_INFORMATION_SEAT_REGIMES = {"CH": "FIDLEG"}

CLIENT_INFORMATION_DELIVERY_CHANNELS = (
    "persoenlich_papier",
    "post",
    "email",
    "kundenportal",
)

# (Feld, Bezeichnung fuer den Owner-Hinweis) -- Reihenfolge = Anzeige.
LEGAL_PROFILE_FIELDS: tuple[tuple[str, str], ...] = (
    ("legal_name", "Firma (vollständiger Name)"),
    ("address_street", "Adresse: Strasse und Nummer"),
    ("address_postal_code", "Adresse: PLZ"),
    ("address_city", "Adresse: Ort"),
    ("address_country", "Adresse: Land (Sitz, ISO-Code)"),
    ("business_activity", "Tätigkeitsfeld"),
    ("supervision_type", "Aufsichtsstatus"),
    ("supervisory_authority", "Aufsichtsbehörde"),
    ("supervisory_organisation", "Aufsichtsorganisation (AO)"),
    ("license_reference", "Bewilligungs- bzw. Registerangabe"),
    ("ombudsman_name", "Ombudsstelle: Name"),
    ("ombudsman_address", "Ombudsstelle: Adresse"),
    ("contact_phone", "Kontakt: Telefon"),
    ("contact_email", "Kontakt: E-Mail"),
    ("contact_website", "Kontakt: Website"),
)
_LEGAL_PROFILE_LABELS = dict(LEGAL_PROFILE_FIELDS)
_BASE_REQUIRED = (
    "legal_name", "address_street", "address_postal_code", "address_city",
    "address_country", "business_activity", "supervision_type",
    "ombudsman_name", "ombudsman_address",
)
# Aufsichtsstatus -> zusaetzlich verlangte Angaben (Werte aus models/tenant.py).
SUPERVISION_REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "vermoegensverwalter_finig": ("supervisory_authority", "supervisory_organisation"),
    "andere_finma_bewilligung": ("supervisory_authority",),
    "anlageberater_ohne_prudenzielle_aufsicht": ("license_reference",),
}
SUPERVISION_LABELS: dict[str, str] = {
    "vermoegensverwalter_finig": "Vermögensverwalter mit Bewilligung der FINMA (FINIG)",
    "andere_finma_bewilligung": "Finanzinstitut mit anderer Bewilligung der FINMA",
    "anlageberater_ohne_prudenzielle_aufsicht": (
        "Kundenberater ohne prudenzielle Aufsicht (Eintrag in einem Beraterregister)"
    ),
}
_OWNER_PROFILE_ACTION = (
    "Ein Firmen-Admin ergänzt unter Administration > Rechtliche Angaben "
    "(Kundeninformation FIDLEG): "
)


def _clean(value: Any) -> str:
    return str(value or "").strip()


def legal_profile_missing_fields(profile: Optional[dict]) -> list[str]:
    """Fehlende Pflichtangaben (Feldnamen) der rechtlichen Angaben."""
    profile = profile or {}
    missing = [name for name in _BASE_REQUIRED if not _clean(profile.get(name))]
    supervision = _clean(profile.get("supervision_type"))
    if supervision and supervision not in SUPERVISION_REQUIREMENTS:
        missing.append("supervision_type")
    for name in SUPERVISION_REQUIREMENTS.get(supervision, ()):
        if not _clean(profile.get(name)):
            missing.append(name)
    if not (_clean(profile.get("contact_phone")) or _clean(profile.get("contact_email"))):
        missing.append("contact_phone")
    seen: set[str] = set()
    return [name for name in missing if not (name in seen or seen.add(name))]


def legal_profile_hash(profile: Optional[dict]) -> str:
    """SHA-256 (core.evidence, SCHEME_V1) ueber die Inhaltsfelder (ohne Metadaten)."""
    payload = {name: _clean((profile or {}).get(name)) for name, _label in LEGAL_PROFILE_FIELDS}
    return evidence_hash(payload, scheme=SCHEME_V1)


def row_seal(row: dict, seal_column: str) -> str:
    """N-890-10: Siegel einer append-only Nachweiszeile = core.evidence-Hash
    (SCHEME_V1) ueber ALLE Spalten der Tabelle ausser der Siegelspalte. Die
    Router bilden es beim Schreiben aus dem ORM-Objekt, das Gate rechnet es
    aus der gelesenen Zeile nach (Abweichung = Nachweis ungueltig)."""
    return evidence_hash(
        {key: value for key, value in row.items() if key != seal_column}, scheme=SCHEME_V1,
    )


def load_tenant_legal_profile(db: Session, tenant_id: Optional[str]) -> Optional[dict]:
    if not tenant_id:
        return None
    row = db.execute(
        _sql_text("SELECT * FROM tenant_legal_profiles WHERE tenant_id = :tid"),
        {"tid": str(tenant_id)},
    ).mappings().first()
    if row is None:
        return None
    profile = dict(row)
    # N-890-04: Retro-Grundsatz liegt auf der Firma (tenants), nicht in den
    # rechtlichen Angaben -- fuer die Kundeninformation mitlesen.
    tenant = db.execute(
        _sql_text("SELECT default_retrocession_reimbursement FROM tenants WHERE id = :tid"),
        {"tid": str(tenant_id)},
    ).first()
    profile["tenant_default_retrocession_reimbursement"] = (
        int(tenant[0] or 0) if tenant is not None else None
    )
    return profile


# Gleicher Wert wie models/tenant.py::DEFAULT_TENANT_ID (Test
# test_h8_c2_client_information prueft die Gleichheit); hier als Literal,
# damit das Freigabe-Gate keine neue Modulkante bekommt.
_DEFAULT_TENANT_ID = "main"


def mandate_tenant_id(db: Session, mandate: Any) -> str:
    """Mandant des Mandats: eigene Spalte, sonst die des Kunden, sonst der
    Standard-Mandant -- dieselbe Semantik wie routers/mandates.py (Anlage)
    und services/auth.py::_resolve_tenant_id_for_user (NULL = 'main', Tier 1)."""
    tenant_id = getattr(mandate, "tenant_id", None)
    if tenant_id:
        return str(tenant_id)
    row = db.execute(
        _sql_text("SELECT tenant_id FROM clients WHERE id = :cid"),
        {"cid": str(getattr(mandate, "client_id", "") or "")},
    ).first()
    return str(row[0]) if row is not None and row[0] else _DEFAULT_TENANT_ID


# Platzhalter der Default-Mandantenzeile (database.ensure_default_tenant), solange
# die Ersteinrichtung keinen Firmennamen gesetzt hat -- nie eine Firmenmarke.
_PLACEHOLDER_TENANT_NAMES = frozenset({"default tenant"})


def firm_display_name(db: Session, mandate: Any) -> Optional[str]:
    """KN3-B / E2E3-04: Firmenname fuer den Kopf der Kunden-PDFs.

    Quelle sind die Firmenangaben des Mandanten -- zuerst der rechtliche Name
    aus "Rechtliche Angaben" (``tenant_legal_profiles.legal_name``, derselbe
    Wert wie in der Kundeninformation), sonst der Anzeigename des Mandanten
    (``tenants.display_name``, Ersteinrichtung bzw. PUT /tenants/me). Fehlt
    beides, ist das Ergebnis ``None``: der Kopf bleibt ohne Firmenzeile, die
    Kundeninformation sperrt ueber ``CLIENT_INFORMATION_TENANT_DATA_MISSING``.
    Nie der Name des Beraters (vorher Rueckfall in routers/pdf_reports.py)."""
    tenant_id = mandate_tenant_id(db, mandate)
    legal = db.execute(
        _sql_text("SELECT legal_name FROM tenant_legal_profiles WHERE tenant_id = :tid"),
        {"tid": tenant_id},
    ).scalar()
    if str(legal or "").strip():
        return str(legal).strip()
    display = str(db.execute(
        _sql_text("SELECT display_name FROM tenants WHERE id = :tid"), {"tid": tenant_id},
    ).scalar() or "").strip()
    if display and display.lower() not in _PLACEHOLDER_TENANT_NAMES:
        return display
    return None


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _finding(reason_code: str, message: str, owner_action: str, scope: str, **extra: Any) -> dict:
    return {"reason_code": reason_code, "message": message,
            "owner_action": owner_action, "scope": scope, **extra}


def contract_concluded_at(db: Session, mandate_id: str) -> Optional[str]:
    """Frueheste Unterschrift (auch des Beraters allein) auf einem Dokument der
    Vertragsschicht (``CONTRACT_CONCLUSION_DOCUMENT_TYPES``) oder Vor-Ort-
    Signatur dazu. Nur fuer die Zeitlage der Kundeninformation (N-890-02:
    «nachtraeglich», sobald irgendeine Unterschrift vorliegt -- die frueheste
    ist dort die konservative Wahl). pk69e (A1182b P1-1): KEIN Nachweis eines
    abgeschlossenen Vertrags; Kundentexte lesen ``contract_concluded_for``."""
    placeholders = ", ".join(f":t{i}" for i in range(len(CONTRACT_CONCLUSION_DOCUMENT_TYPES)))
    params = {f"t{i}": value for i, value in enumerate(sorted(CONTRACT_CONCLUSION_DOCUMENT_TYPES))}
    params["mid"] = str(mandate_id)
    candidates: list[str] = []
    for sql in (
        "SELECT MIN(signed_at) FROM contract_documents WHERE mandate_id = :mid "
        "AND deleted_at IS NULL AND signed_at IS NOT NULL "
        f"AND document_type IN ({placeholders})",
        "SELECT MIN(signed_at) FROM onsite_signature_evidence WHERE mandate_id = :mid "
        f"AND signed_at IS NOT NULL AND document_type IN ({placeholders})",
    ):
        row = db.execute(_sql_text(sql), params).first()
        if row is not None and row[0]:
            candidates.append(str(row[0]))
    return min(candidates) if candidates else None


# pk69f (A1182c P3-1/P3-3): EINE Nachweisregel der Kundenunterschrift fuer
# #1182 und #1197 im reinen Blatt ``core.client_signature_proof`` (PK-33c):
# E-Signing nur abgeschlossen ('Unterzeichnet', Kunde, Zeitpunkt), Vor Ort nur
# mit Kundenrolle, Pruefwert = Dokument-Pruefwert, aktueller Fassung und
# geprueftem Ausweis; immer archivierte Bytes mit sha256 = Pruefwert; ein
# ersetztes Dokument zaehlt nie. Keine eigene SQL-Kopie mehr.
# Bindung an Lauf und Fassung: das unterschriebene Strategie-Dokument traegt
# die gerenderte Soll-Allokation (Fassung) und wurde als Artefakt genau des
# versiegelten Beratungsentscheids ausgeliefert, den das Dokument jetzt zeigt
# (der Envelope-Hash bindet den Lauf, seine Positionen und die Fassung), und
# zwar mit genau diesen Bytes (render_hash = Pruefwert des Dokuments).
_STRATEGY_BINDING_FILTER = (
    " AND cd.bound_target_allocation_id = :ta AND EXISTS (SELECT 1 FROM"
    " advisory_channel_publications p WHERE p.mandate_id = cd.mandate_id"
    " AND p.artifact_id = cd.id AND p.bound_envelope_hash = :eh"
    " AND p.render_hash = cd.checksum_sha256)"
)


def _evidence_binding(db: Session, mandate_id: str, types: Any) -> dict:
    """pk69h (A1182e P2-3): Typbindung nach der einen Regel
    (``core.customer_terms.evidence_mandate_type_binding``)."""
    current = db.execute(text("SELECT mandate_type FROM mandates WHERE id = :m"), {"m": str(mandate_id)}).scalar()
    return evidence_mandate_type_binding(types, CONTRACT_DOCUMENT_TYPE, current, unbound=ANY_MANDATE_TYPE)


def _client_signed_at(db: Session, mandate_id: str, types: frozenset, *, doc_filter: str = "",
                      mandate_type: Any, mandate_type_of: Any, **params: Any) -> Optional[str]:
    return _proof_client_signed_at(_evidence_query(db), mandate_id, types, doc_filter=doc_filter,
                                   mandate_type=mandate_type, mandate_type_of=mandate_type_of, **params)


def contract_concluded_for(db: Session, mandate_id: str) -> Optional[str]:
    """pk69e (A1182b P1-1): Vertragsabschluss dieses Mandats = frueheste
    Unterschrift des KUNDEN auf einem nicht geloeschten Vertrag
    (``CONTRACT_EVIDENCE_DOCUMENT_TYPES``). Grundlage fuer den allgemeinen
    Vertragswortlaut (Auftrag, Haftung, «Ihr Vertrag»); sonst ``None``.
    pk69h (A1182e P2-3/P3-2): nur ein Vertrag des aktuellen Mandatstyps und nur
    aus einer eindeutigen Kette zaehlt (Regel im Blatt)."""
    return _client_signed_at(db, mandate_id, CONTRACT_EVIDENCE_DOCUMENT_TYPES,
                             **_evidence_binding(db, mandate_id, CONTRACT_EVIDENCE_DOCUMENT_TYPES))


def strategy_agreed_for(db: Session, mandate_id: str, *, target_allocation_id: Optional[str],
                        envelope_hash: Optional[str]) -> bool:
    """pk69e (A1182b P1-1): «vereinbarte Strategie/Bandbreiten» nur, wenn der
    Vertrag abgeschlossen ist (``contract_concluded_for``) UND der Kunde genau
    diese Strategiefassung unterschrieben hat: ein nicht geloeschtes
    Strategie-Dokument (``STRATEGY_EVIDENCE_DOCUMENT_TYPES``) zur gerenderten
    Soll-Allokation, ausgeliefert unter dem gerenderten versiegelten Entscheid
    (Lauf). Ohne Allokation oder Entscheid nie (fail-closed)."""
    if not target_allocation_id or not envelope_hash:
        return False
    if contract_concluded_for(db, mandate_id) is None:
        return False
    # ANY_MANDATE_TYPE (begruendet): Strategie-Dokumente tragen keinen
    # Mandatstyp; sie zaehlen nur nach dem typgebundenen Vertragsabschluss oben.
    return _client_signed_at(
        db, mandate_id, STRATEGY_EVIDENCE_DOCUMENT_TYPES, doc_filter=_STRATEGY_BINDING_FILTER,
        mandate_type=ANY_MANDATE_TYPE, mandate_type_of=None,
        ta=str(target_allocation_id), eh=str(envelope_hash),
    ) is not None


def contract_and_strategy_wording(db: Session, mandate_id: str, decision: Any) -> tuple[bool, bool]:
    """pk69i (A1182f P3): die eine Nachweisregel fuer «Vertrag abgeschlossen» und
    «vereinbarte Strategie» -- Kunden-PDFs (``PDFContext``) und App (Strategie-
    Antwort ``strategy_wording_agreed``) lesen dieselbe Funktion. ``decision`` ist
    der ausgewertete Kanal-Entscheid (``evaluate_channel_envelope``) oder ``None``."""
    concluded = bool(contract_concluded_for(db, str(mandate_id)))
    agreed = bool(concluded and decision is not None and getattr(decision, "ok", False) and strategy_agreed_for(
        db, str(mandate_id), target_allocation_id=getattr(decision, "target_allocation_id", None),
        envelope_hash=getattr(decision, "envelope_hash", None)))
    return concluded, agreed


def client_information_deliveries(db: Session, mandate_id: str) -> list[dict]:
    """Abgabenachweise des Mandats mit Integritaetspruefung gegen das Archiv."""
    rows = db.execute(
        _sql_text(
            "SELECT d.*, c.checksum_sha256 AS archived_sha256, c.document_type AS archived_type, "
            "c.mandate_id AS archived_mandate_id, c.deleted_at AS archived_deleted_at "
            "FROM client_information_deliveries d "
            "LEFT JOIN contract_documents c ON c.id = d.contract_document_id "
            "WHERE d.mandate_id = :mid ORDER BY d.delivered_at, d.recorded_at"
        ),
        {"mid": str(mandate_id)},
    ).mappings().all()
    out: list[dict] = []
    for row in rows:
        item = dict(row)
        archived_keys = ("archived_sha256", "archived_type", "archived_mandate_id", "archived_deleted_at")
        own = {key: value for key, value in item.items() if key not in archived_keys}
        item["seal_verified"] = bool(item.get("delivery_hash")) and (
            row_seal(own, "delivery_hash") == item.get("delivery_hash")
        )
        item["archive_verified"] = bool(
            item.get("archived_sha256")
            and item.get("archived_sha256") == item.get("pdf_sha256")
            and item.get("archived_type") == CLIENT_INFORMATION_DOCUMENT_TYPE
            and str(item.get("archived_mandate_id") or "") == str(mandate_id)
            and not item.get("archived_deleted_at")
        )
        for key in ("archived_sha256", "archived_type", "archived_mandate_id", "archived_deleted_at"):
            item.pop(key, None)
        out.append(item)
    return out


def latest_kyc_confirmation(db: Session, client_id: str, mandate_id: Optional[str]) -> Optional[dict]:
    """Juengste Bestaetigung samt Freigabe; ``seal_verified`` bzw.
    ``approval_by`` nur, wenn das jeweilige Siegel nachgerechnet stimmt."""
    row = db.execute(
        _sql_text(
            "SELECT * FROM kyc_confirmations "
            "WHERE client_id = :cid AND (mandate_id IS NULL OR mandate_id = :mid) "
            "ORDER BY recorded_at DESC, id DESC LIMIT 1"
        ),
        {"cid": str(client_id), "mid": str(mandate_id or "")},
    ).mappings().first()
    if row is None:
        return None
    confirmation = dict(row)
    # C-890-01: eine Bestandsbestaetigung (vor der Policy-Bindung erfasst) hat
    # die Bindungsspalten NULL; ihr Siegel deckt nur die damaligen Spalten.
    # Sie bleibt nachpruefbar, gilt aber als "policy_binding_missing".
    seal_input = dict(row)
    if all(seal_input.get(column) is None for column in KYC_REVIEW_BINDING_COLUMNS):
        for column in KYC_REVIEW_BINDING_COLUMNS:
            seal_input.pop(column, None)
    confirmation["seal_verified"] = row_seal(seal_input, "confirmation_hash") == row["confirmation_hash"]
    approval = db.execute(
        _sql_text("SELECT * FROM kyc_confirmation_approvals WHERE confirmation_id = :id"),
        {"id": str(row["id"])},
    ).mappings().first()
    # C-890-01 Nachtrag 2: eine Freigabe zaehlt nur mit gueltigem Siegel, von
    # einer freigabeberechtigten Rolle (admin oder compliance_reviewer) und
    # nicht von derselben Person (gleiche ID oder E-Mail wie der Erfasser).
    decision = db.execute(
        _sql_text("SELECT * FROM kyc_confirmation_decisions WHERE confirmation_id = :id"),
        {"id": str(row["id"])},
    ).mappings().first()
    frozen_ready = bool(
        approval is not None and decision is not None
        and decision["decision"] == "approve"
        and str(decision["decided_by"]) == str(approval["approved_by"])
        and int(decision["approver_ready"] or 0) == 1
        and row_seal(dict(decision), "decision_hash") == decision["decision_hash"]
    )
    approval_ok = approval is not None and (
        row_seal(dict(approval), "approval_hash") == approval["approval_hash"]
    ) and kyc_second_person_valid(db, approval["approved_by"], row["recorded_by"],
                                  frozen_ready=frozen_ready, decided_at=approval["approved_at"])
    rejection = db.execute(
        _sql_text("SELECT * FROM kyc_confirmation_rejections WHERE confirmation_id = :id"),
        {"id": str(row["id"])},
    ).mappings().first()
    # Eine Ablehnung gilt auch bei defektem Siegel als "nicht freigegeben";
    # fail-closed bleibt die Bestaetigung damit in jedem Fall unwirksam.
    confirmation["rejected"] = rejection is not None
    confirmation["rejection_id"] = rejection["id"] if rejection is not None else None
    confirmation["approval_id"] = approval["id"] if approval_ok else None
    confirmation["approval_by"] = approval["approved_by"] if approval_ok else None
    confirmation["approval_at"] = approval["approved_at"] if approval_ok else None
    return confirmation


def _email_identity(value: Any) -> str:
    """Gleiche Regel wie services/auth.py::normalize_email_identity (Test):
    Gross-/Kleinschreibung, Leerzeichen und ``+alias`` zaehlen nicht."""
    raw = _clean(value).lower()
    if "@" not in raw:
        return raw
    local, _, domain = raw.rpartition("@")
    return local.split("+", 1)[0] + "@" + domain


def kyc_reviewer_account_ready(row: Any) -> bool:
    """N-897-02: Konto der Rolle compliance_reviewer zaehlt nur, wenn es per
    Einladung aktiviert wurde und Passwort sowie 2FA zuletzt von der Person
    selbst gesetzt wurden (nie von einem Admin)."""
    return bool(
        row["invited_at"] and row["activated_at"]
        and str(row["credentials_set_by"] or "") == "self"
        and int(row["totp_enabled"] or 0)
        and str(row["totp_set_by"] or "") == "self"
    )


def kyc_second_person_valid(db: Session, approver_id: Any, recorder_id: Any, *,
                            frozen_ready: bool = False, decided_at: Optional[str] = None) -> bool:
    """Vier-Augen nachgerechnet (KYC-Zweitfreigabe UND Policy-Aktivierung):
    Freigeber existiert mit einer Freigaberolle (``KYC_APPROVER_ROLES``), ist
    nicht der Erfasser -- weder gleiche ID noch gleiche normalisierte E-Mail
    (zweites Konto, ``+alias``) -- und ist, falls externe Compliance-Person,
    ein selbst aktiviertes Konto mit selbst gesetzter 2FA (N-897-02).

    Nachtrag 4 (N-897-13): ``frozen_ready`` = Bereitschaft wurde beim Entscheid
    geprueft und gesiegelt festgehalten -- eine spaetere 2FA-Abschaltung macht
    die Freigabe dann NICHT ungueltig. Ausnahme: ein auditierter Widerruf des
    Kontos wegen Kompromittierung (``users.compromised_since``) entwertet jede
    Freigabe ab diesem Zeitpunkt."""
    if not approver_id or str(approver_id) == str(recorder_id or ""):
        return False
    rows = {
        str(r["id"]): r for r in db.execute(
            _sql_text(
                "SELECT id, role, email, invited_at, activated_at, credentials_set_by, "
                "totp_enabled, totp_set_by, compromised_since FROM users WHERE id IN (:a, :b)"
            ),
            {"a": str(approver_id), "b": str(recorder_id or "")},
        ).mappings().all()
    }
    approver = rows.get(str(approver_id))
    if approver is None or str(approver["role"] or "") not in KYC_APPROVER_ROLES:
        return False
    if approver["compromised_since"] and (decided_at is None or str(decided_at) >= str(approver["compromised_since"])):
        return False
    if str(approver["role"]) == "compliance_reviewer" and not frozen_ready and not kyc_reviewer_account_ready(approver):
        return False
    recorder = rows.get(str(recorder_id or ""))
    a_mail = _email_identity(approver["email"])
    r_mail = _email_identity(recorder["email"]) if recorder is not None else ""
    return not (a_mail and a_mail == r_mail)


def kyc_approver_account(db: Session, user_id: Any) -> Optional[dict]:
    """Freigabenachweis (N-897-02): Herkunft des Freigeberkontos -- Rolle,
    Identitaet der externen Person, wer es wann eingeladen hat, wann es
    aktiviert wurde und wer Passwort/2FA zuletzt gesetzt hat."""
    if not user_id:
        return None
    row = db.execute(
        _sql_text(
            "SELECT id, full_name, role, invited_by, invited_at, activated_at, credentials_set_by, "
            "totp_enabled, totp_set_by, reviewer_organisation, reviewer_reference, compromised_since, "
            "compromised_at, compromised_by FROM users WHERE id = :id"
        ),
        {"id": str(user_id)},
    ).mappings().first()
    if row is None:
        return None
    inviter = None
    if row["invited_by"]:
        found = db.execute(_sql_text("SELECT full_name FROM users WHERE id = :id"),
                           {"id": str(row["invited_by"])}).first()
        inviter = found[0] if found is not None else None
    return {
        "user_id": row["id"], "name": row["full_name"], "role": row["role"],
        "organisation": row["reviewer_organisation"], "reference": row["reviewer_reference"],
        "invited_by": row["invited_by"], "invited_by_name": inviter, "invited_at": row["invited_at"],
        "activated_at": row["activated_at"],
        "credentials_set_by": ("selbst" if row["credentials_set_by"] == "self"
                               else ("Admin" if row["credentials_set_by"] else "unbekannt")),
        "totp_enabled": bool(int(row["totp_enabled"] or 0)),
        "totp_set_by": ("selbst" if row["totp_set_by"] == "self"
                        else ("Admin" if row["totp_set_by"] else "unbekannt")),
        "compromised_since": row["compromised_since"],
        "compromised_at": row["compromised_at"],
        "compromised_by": row["compromised_by"],
        "compromise_notice": _compromise_notice(db, row),
        **_invite_origin_hints(db, row["id"], row["invited_at"], row["activated_at"]),
    }


def _compromise_notice(db: Session, row: Any) -> Optional[str]:
    """N-897-16: deutlicher Satz im Freigabenachweis."""
    if not row["compromised_since"]:
        return None
    admin = None
    if row["compromised_by"]:
        found = db.execute(_sql_text("SELECT full_name FROM users WHERE id = :id"),
                           {"id": str(row["compromised_by"])}).first()
        admin = found[0] if found is not None else None
    return (f"durch Admin {admin or row['compromised_by']} am {str(row['compromised_at'] or '')[:16]} "
            f"als kompromittiert gemeldet, wirksam ab {str(row['compromised_since'])[:16]}")


_LOCAL_IPS = frozenset({"127.0.0.1", "::1", "localhost"})


def _ua_of(value: Any) -> str:
    raw = str(value or "")
    return raw.split("ua=", 1)[1].strip() if "ua=" in raw else raw.strip()


def _invite_origin_hints(db: Session, user_id: Any, invited_at: Any, activated_at: Any) -> dict:
    """N-897-10 (Hinweis, keine Sperre): wie schnell und von wo die Einladung
    angenommen wurde -- aus den Audit-Zeilen INVITE / INVITE_ACCEPT."""
    rows = {
        str(r["action"]): r for r in db.execute(
            _sql_text(
                "SELECT action, ip_address, new_value FROM audit_log WHERE table_name = 'users' "
                "AND record_id = :id AND action IN ('INVITE', 'INVITE_ACCEPT') ORDER BY created_at"
            ),
            {"id": str(user_id)},
        ).mappings().all()
    }
    minutes = None
    if invited_at and activated_at:
        try:
            delta = (datetime.fromisoformat(str(activated_at).replace("Z", "+00:00"))
                     - datetime.fromisoformat(str(invited_at).replace("Z", "+00:00")))
            minutes = int(delta.total_seconds() // 60)
        except ValueError:
            minutes = None
    invite, accept = rows.get("INVITE"), rows.get("INVITE_ACCEPT")
    same_ip = same_device = None
    local = False
    if invite is not None and accept is not None:
        # N-897-10: im Desktop-Betrieb ist die IP immer 127.0.0.1 -- kein Indiz.
        local = str(invite["ip_address"] or "") in _LOCAL_IPS and str(accept["ip_address"] or "") in _LOCAL_IPS
        same_ip = None if local else (bool(invite["ip_address"]) and invite["ip_address"] == accept["ip_address"])
        ua_i, ua_a = _ua_of(invite["new_value"]), _ua_of(accept["new_value"])
        same_device = bool(ua_i) and ua_i not in ("-",) and ua_i == ua_a
    return {
        "accepted_after_minutes": minutes,
        "same_ip_as_inviter": same_ip,
        "same_device_as_inviter": same_device,
        "origin_hint": (
            None if minutes is None else
            f"angenommen nach {minutes} Minuten; gleiche IP wie Einladender: "
            f"{'nicht aussagekräftig (lokale Installation)' if local else ('ja' if same_ip else ('nein' if same_ip is False else 'unbekannt'))}; gleiches Gerät: "
            f"{'ja' if same_device else ('nein' if same_device is False else 'unbekannt')}"
        ),
    }


def kyc_requires_second_approval(confirmation: dict) -> bool:
    """Bei der Erfassung festgehalten (N-890-03): PEP, erhoehtes Risiko ODER
    Herabstufung gegenueber dem zuletzt wirksamen Stand."""
    return bool(int(confirmation.get("requires_second_approval") or 0))


# ---------------------------------------------------------------------------
# C-890-01: Wiedervorlage-Policy der KYC-Bestaetigung (Maximalabstand)
# ---------------------------------------------------------------------------
#
# Ares erfindet keine Frist. Wie weit ``next_review_due`` hoechstens nach dem
# Abschluss der GwG-Abklaerung (``form_completed_on``) liegen darf, steht
# ausschliesslich in einer vom Owner erfassten, von einer zweiten Person
# (Admin) freigegebenen und hashgesicherten Policy je Tenant/Jurisdiktion
# (``kyc_review_policies`` + ``kyc_review_policy_activations``, append-only).
# Fehlt sie, ist sie noch nicht wirksam, abgelaufen, mehrdeutig, ohne
# Vier-Augen-Freigabe oder hashungueltig, blockieren Erfassung (API) und jede
# Kundenfreigabe (Finalisierung, Berater-/Vor-Ort-Signatur, Handoff,
# Kunden-PDF) mit demselben Reason-Code -- es gibt keinen Default.
#
# Jurisdiktion = Sitzland der Firma aus den rechtlichen Angaben (gleiche
# Quelle wie das Informationsregime oben, kein Mandats-Fallback).
#
# Kalendervertrag (``add_months_clamped``): Obergrenze = Abschlussdatum plus
# N Kalendermonate. Gibt es den Tag im Zielmonat nicht (31. -> 30. April,
# 29. Februar -> 28. Februar im Nicht-Schaltjahr), gilt der LETZTE Tag des
# Zielmonats -- nie ein Ueberlauf in den Folgemonat (die strengere Lesart).
# Die exakte Obergrenze ist zulaessig: form_completed_on < next_review_due
# <= Obergrenze.

KYC_REVIEW_POLICY_MISSING = "KYC_REVIEW_POLICY_MISSING"
KYC_REVIEW_POLICY_JURISDICTION_UNKNOWN = "KYC_REVIEW_POLICY_JURISDICTION_UNKNOWN"
KYC_REVIEW_POLICY_UNAPPROVED = "KYC_REVIEW_POLICY_UNAPPROVED"
KYC_REVIEW_POLICY_NOT_YET_EFFECTIVE = "KYC_REVIEW_POLICY_NOT_YET_EFFECTIVE"
KYC_REVIEW_POLICY_EXPIRED = "KYC_REVIEW_POLICY_EXPIRED"
KYC_REVIEW_POLICY_AMBIGUOUS = "KYC_REVIEW_POLICY_AMBIGUOUS"
KYC_REVIEW_POLICY_INVALID = "KYC_REVIEW_POLICY_INVALID"
KYC_REVIEW_POLICY_BINDING_MISSING = "KYC_REVIEW_POLICY_BINDING_MISSING"
KYC_REVIEW_POLICY_BINDING_INVALID = "KYC_REVIEW_POLICY_BINDING_INVALID"
KYC_REVIEW_POLICY_SHORTENED = "KYC_REVIEW_POLICY_SHORTENED"
KYC_REVIEW_DUE_EXCEEDS_POLICY = "KYC_REVIEW_DUE_EXCEEDS_POLICY"

# Stabile Status (API, Status-Maske, Fehlerdetail aller Kanaele).
KYC_REVIEW_STATUS_EFFECTIVE = "effective"
KYC_REVIEW_STATUS_OK = "ok"
KYC_REVIEW_STATUS_BY_CODE: dict[str, str] = {
    KYC_REVIEW_POLICY_MISSING: "policy_missing",
    KYC_REVIEW_POLICY_JURISDICTION_UNKNOWN: "jurisdiction_unknown",
    KYC_REVIEW_POLICY_UNAPPROVED: "policy_unapproved",
    KYC_REVIEW_POLICY_NOT_YET_EFFECTIVE: "policy_not_yet_effective",
    KYC_REVIEW_POLICY_EXPIRED: "policy_expired",
    KYC_REVIEW_POLICY_AMBIGUOUS: "policy_ambiguous",
    KYC_REVIEW_POLICY_INVALID: "policy_invalid",
    KYC_REVIEW_POLICY_BINDING_MISSING: "policy_binding_missing",
    KYC_REVIEW_POLICY_BINDING_INVALID: "policy_binding_invalid",
    KYC_REVIEW_POLICY_SHORTENED: "due_under_shortened_policy",
    KYC_REVIEW_DUE_EXCEEDS_POLICY: "due_exceeds_policy",
    KYC_CONFIRMATION_REVIEW_OVERDUE: "review_overdue",
}

KYC_REVIEW_RISK_NORMAL = "normal"
KYC_REVIEW_RISK_ELEVATED = "erhoeht"
# Gleicher Wert wie models/tenant.py::KYC_REVIEW_GENESIS (Test prueft die
# Gleichheit; Literal, damit das Gate keine neue Modulkante bekommt).
KYC_REVIEW_GENESIS = "GENESIS"
# Gleiche Liste wie database.py::KYC_CONFIRMATION_REVIEW_BINDING_COLUMNS.
KYC_REVIEW_BINDING_COLUMNS: tuple[str, ...] = (
    "review_policy_row_id", "review_policy_activation_id", "review_policy_id",
    "review_policy_version", "review_policy_hash", "review_risk_class",
    "review_interval_months", "review_max_due",
)

_REVIEW_OWNER_POLICY_ACTION = (
    "Owner/Compliance: die freigegebene Wiedervorlage-Frist der Firma als neue "
    "Policy-Version erfassen (POST /compliance/kyc-review-policies); eine zweite "
    "Person mit Admin-Rolle gibt sie mit der Freigabereferenz frei."
)
_REVIEW_MESSAGES: dict[str, tuple[str, str]] = {
    KYC_REVIEW_POLICY_MISSING: (
        "Für diese Firma und Jurisdiktion ist keine Wiedervorlage-Policy "
        "(maximaler Abstand bis zur nächsten KYC-Aktualisierung) erfasst; Ares "
        "setzt keine eigene Frist.",
        _REVIEW_OWNER_POLICY_ACTION,
    ),
    KYC_REVIEW_POLICY_JURISDICTION_UNKNOWN: (
        "Die Jurisdiktion der Wiedervorlage-Policy ist unbekannt: das Sitzland "
        "der Firma fehlt in den rechtlichen Angaben.",
        "Ein Firmen-Admin ergänzt unter Administration > Rechtliche Angaben das "
        "Sitzland der Firma.",
    ),
    KYC_REVIEW_POLICY_UNAPPROVED: (
        "Die Wiedervorlage-Policy ist nicht durch eine zweite Person freigegeben "
        "und deshalb nicht wirksam.",
        "Eine zweite Person mit Admin-Rolle gibt die erfasste Policy-Version mit "
        "Freigabereferenz frei.",
    ),
    KYC_REVIEW_POLICY_NOT_YET_EFFECTIVE: (
        "Die freigegebene Wiedervorlage-Policy ist noch nicht wirksam "
        "(Gültigkeitsbeginn liegt in der Zukunft).",
        "Bis zum Gültigkeitsbeginn warten oder eine ab heute gültige Version "
        "erfassen und freigeben lassen.",
    ),
    KYC_REVIEW_POLICY_EXPIRED: (
        "Die Wiedervorlage-Policy ist abgelaufen (Gültigkeitsende überschritten).",
        _REVIEW_OWNER_POLICY_ACTION,
    ),
    KYC_REVIEW_POLICY_AMBIGUOUS: (
        "Die Wiedervorlage-Policy ist mehrdeutig (keine eindeutige Kette der "
        "freigegebenen Versionen); keine Version gilt.",
        "Owner/Compliance: Vorgang prüfen lassen; danach eine neue Version "
        "erfassen und freigeben.",
    ),
    KYC_REVIEW_POLICY_INVALID: (
        "Die Wiedervorlage-Policy ist ungültig (Siegel bzw. Freigabe-Hash "
        "stimmt nicht oder der Inhalt verletzt die Regeln); keine Version gilt.",
        "Owner/Compliance: Vorgang prüfen lassen; danach eine neue Version "
        "erfassen und freigeben.",
    ),
    KYC_REVIEW_POLICY_BINDING_MISSING: (
        "Die KYC-Bestätigung ist an keine freigegebene Wiedervorlage-Policy "
        "gebunden (erfasst vor Einführung der Policy).",
        "Berater: nach Freigabe der Policy eine neue KYC-Bestätigung erfassen.",
    ),
    KYC_REVIEW_POLICY_BINDING_INVALID: (
        "Die Policy-Bindung der KYC-Bestätigung ist ungültig (Policy, Version, "
        "Hash, Mandant, Zeitpunkt oder berechnete Obergrenze stimmen nicht).",
        "Berater: neue KYC-Bestätigung erfassen; Owner/Compliance: Vorgang prüfen.",
    ),
    KYC_REVIEW_POLICY_SHORTENED: (
        "Die heute wirksame Wiedervorlage-Policy ist strenger als die bei der "
        "Erfassung gebundene: der erfasste Termin liegt nach der neuen "
        "Obergrenze, die Aktualisierung ist sofort fällig.",
        "Berater: Aktualisierung im SRO-/Fremdprozess durchführen und eine neue "
        "KYC-Bestätigung erfassen.",
    ),
    KYC_REVIEW_DUE_EXCEEDS_POLICY: (
        "Die nächste Aktualisierung liegt nach der Obergrenze der wirksamen "
        "Wiedervorlage-Policy.",
        "Berater: einen Termin bis zur angegebenen Obergrenze erfassen.",
    ),
}


def kyc_review_message(reason_code: str) -> tuple[str, str]:
    """(Meldung, Owner-Hinweis) eines Wiedervorlage-Reason-Codes."""
    return _REVIEW_MESSAGES[reason_code]


def _iso_day(value: Any) -> str:
    return str(value or "")[:10]


def _days_in_month(year: int, month: int) -> int:
    if month == 12:
        return 31
    return (_date(year, month + 1, 1) - _date(year, month, 1)).days


def add_months_clamped(day: Any, months: int) -> str:
    """Kalendersichere Obergrenze (Vertrag siehe Abschnittskopf): ``day``
    (ISO-Datum) plus ``months`` Kalendermonate; fehlt der Tag im Zielmonat,
    gilt der letzte Tag des Zielmonats. Beispiele: 2024-02-29 + 12 ->
    2025-02-28; 2024-02-29 + 48 -> 2028-02-29; 2026-01-31 + 1 -> 2026-02-28;
    2026-08-31 + 1 -> 2026-09-30."""
    if int(months) <= 0:
        raise ValueError("Abstand muss positiv sein")
    start = _date.fromisoformat(_iso_day(day))
    index = start.year * 12 + (start.month - 1) + int(months)
    year, month = divmod(index, 12)
    month += 1
    return _date(year, month, min(start.day, _days_in_month(year, month))).isoformat()


def kyc_review_risk_class(risk_category: Any, is_pep: Any) -> str:
    """PEP ODER erhoehtes Risiko -> Klasse ``erhoeht`` (strengere Frist)."""
    if bool(int(is_pep or 0)) or str(risk_category or "") != KYC_REVIEW_RISK_NORMAL:
        return KYC_REVIEW_RISK_ELEVATED
    return KYC_REVIEW_RISK_NORMAL


def kyc_review_policy_defect(policy: dict) -> Optional[str]:
    """Inhaltliche Regeln einer Policy (bei Erfassung, Aktivierung und im Gate
    geprueft): Abstand > 0; eine eigene PEP-/Hochrisiko-Frist darf nie
    lockerer sein als die Normalfrist; Gueltigkeitsende nicht vor dem Beginn.
    None = in Ordnung, sonst Kennung der Regel."""
    try:
        normal = int(policy.get("normal_max_months"))
    except (TypeError, ValueError):
        return "normal_max_months"
    if normal <= 0:
        return "normal_max_months"
    elevated = policy.get("elevated_max_months")
    if elevated is not None:
        try:
            elevated = int(elevated)
        except (TypeError, ValueError):
            return "elevated_max_months"
        if elevated <= 0:
            return "elevated_max_months"
        if elevated > normal:
            return "elevated_looser_than_normal"
    valid_from = _iso_day(policy.get("valid_from"))
    valid_until = _iso_day(policy.get("valid_until")) if policy.get("valid_until") else ""
    if not valid_from:
        return "valid_from"
    if valid_until and valid_until < valid_from:
        return "valid_until"
    return None


def kyc_review_interval_months(policy: dict, risk_class: str) -> int:
    if risk_class == KYC_REVIEW_RISK_ELEVATED and policy.get("elevated_max_months") is not None:
        return int(policy["elevated_max_months"])
    return int(policy["normal_max_months"])


def kyc_review_jurisdiction(db: Session, tenant_id: Optional[str]) -> Optional[str]:
    """Sitzland der Firma (rechtliche Angaben), gross geschrieben; None wenn
    nicht erfasst."""
    if not tenant_id:
        return None
    row = db.execute(
        _sql_text("SELECT address_country FROM tenant_legal_profiles WHERE tenant_id = :tid"),
        {"tid": str(tenant_id)},
    ).first()
    country = _clean(row[0] if row is not None else None).upper()
    return country or None


def kyc_review_effective_from(policy: dict, activation: dict) -> str:
    """Wirksam ab Gueltigkeitsbeginn, fruehestens ab dem Tag der Freigabe
    (eine rueckdatierte Policy wirkt nie vor ihrer Freigabe)."""
    return max(_iso_day(policy.get("valid_from")), _iso_day(activation.get("approved_at")))


def kyc_review_public_policy(policy: dict, activation: Optional[dict]) -> dict:
    return {
        "id": policy.get("id"),
        "tenant_id": policy.get("tenant_id"),
        "jurisdiction": policy.get("jurisdiction"),
        "policy_id": policy.get("policy_id"),
        "version": policy.get("version"),
        "normal_max_months": policy.get("normal_max_months"),
        "elevated_max_months": policy.get("elevated_max_months"),
        "valid_from": policy.get("valid_from"),
        "valid_until": policy.get("valid_until"),
        "source_reference": policy.get("source_reference"),
        "created_by": policy.get("created_by"),
        "created_at": policy.get("created_at"),
        "policy_hash": policy.get("policy_hash"),
        "activation_id": (activation or {}).get("id"),
        "approved_by": (activation or {}).get("approved_by"),
        "approved_at": (activation or {}).get("approved_at"),
        "approval_reference": (activation or {}).get("approval_reference"),
        "effective_from": (
            kyc_review_effective_from(policy, activation) if activation is not None else None
        ),
    }


def _review_resolution(code: Optional[str], tenant_id: Any, jurisdiction: Any,
                       policy: Optional[dict] = None, activation: Optional[dict] = None,
                       **extra: Any) -> dict:
    return {
        "status": KYC_REVIEW_STATUS_BY_CODE[code] if code else KYC_REVIEW_STATUS_EFFECTIVE,
        "reason_code": code,
        "tenant_id": tenant_id,
        "jurisdiction": jurisdiction,
        "policy": kyc_review_public_policy(policy, activation) if policy is not None else None,
        "policy_row": policy,
        "activation_row": activation,
        **extra,
    }


def kyc_review_policy_chain(db: Session, tenant_id: str, jurisdiction: str) -> tuple[dict, list[dict]]:
    """Alle Policy-Versionen (nach id) und Aktivierungen eines Tenants/einer
    Jurisdiktion, roh gelesen (per SQL, Muster H7 N-884-04)."""
    params = {"tid": str(tenant_id), "jur": str(jurisdiction)}
    policies = {
        str(row["id"]): dict(row)
        for row in db.execute(
            _sql_text("SELECT * FROM kyc_review_policies WHERE tenant_id = :tid AND jurisdiction = :jur"),
            params,
        ).mappings().all()
    }
    activations = [
        dict(row)
        for row in db.execute(
            _sql_text(
                "SELECT * FROM kyc_review_policy_activations "
                "WHERE tenant_id = :tid AND jurisdiction = :jur ORDER BY approved_at, id"
            ),
            params,
        ).mappings().all()
    ]
    return policies, activations


def resolve_kyc_review_policy(
    db: Session,
    tenant_id: Optional[str],
    jurisdiction: Optional[str],
    on_date: str,
    *,
    as_of: Optional[str] = None,
) -> dict:
    """Die am Tag ``on_date`` wirksame Policy-Version (fail-closed). Mit
    ``as_of`` (Zeitstempel) zaehlen nur Freigaben bis zu diesem Zeitpunkt --
    so rechnet das Gate die Bindung einer frueheren Erfassung nach.

    Ergebnis: ``status`` (``effective`` oder ein Sperrstatus), ``reason_code``
    (None nur bei ``effective``) und die oeffentliche Sicht ``policy``.

    Wirksam ist von der juengsten Aktivierung der Kette rueckwaerts die erste
    Version, deren Wirksamkeitsbeginn (Gueltigkeitsbeginn, fruehestens Tag der
    Freigabe) erreicht ist; ist deren Gueltigkeitsende ueberschritten, gilt
    keine Version (``expired``). Jede Aktivierung muss ihr Siegel, den
    gesehenen Policy-Hash und die Vier-Augen-Regel erfuellen; die Kette muss
    linear sein und die Versionen streng steigen -- sonst gilt keine Version."""
    on_date = _iso_day(on_date)
    if not jurisdiction:
        return _review_resolution(KYC_REVIEW_POLICY_JURISDICTION_UNKNOWN, tenant_id, jurisdiction)
    policies, activations = kyc_review_policy_chain(db, str(tenant_id), str(jurisdiction))
    if as_of is not None:
        activations = [a for a in activations if str(a.get("approved_at") or "") <= str(as_of)]
    if not policies and not activations:
        return _review_resolution(KYC_REVIEW_POLICY_MISSING, tenant_id, jurisdiction)
    for activation in activations:
        policy = policies.get(str(activation.get("policy_row_id")))
        if (
            policy is None
            or row_seal(policy, "policy_hash") != policy.get("policy_hash")
            or row_seal(activation, "activation_hash") != activation.get("activation_hash")
            or activation.get("policy_hash") != policy.get("policy_hash")
            or kyc_review_policy_defect(policy) is not None
        ):
            return _review_resolution(KYC_REVIEW_POLICY_INVALID, tenant_id, jurisdiction, policy, activation)
        if not kyc_second_person_valid(db, activation.get("approved_by"), policy.get("created_by"),
                                       frozen_ready=int(activation.get("approver_ready") or 0) == 1,
                                       decided_at=activation.get("approved_at")):
            # N-897-04: Vier-Augen per Person wie bei der KYC-Zweitfreigabe
            # (ID, normalisierte E-Mail, Freigaberolle, Konto-Herkunft).
            return _review_resolution(KYC_REVIEW_POLICY_UNAPPROVED, tenant_id, jurisdiction, policy, activation)
    if not activations:
        newest = max(policies.values(), key=lambda p: int(p.get("version") or 0))
        return _review_resolution(KYC_REVIEW_POLICY_UNAPPROVED, tenant_id, jurisdiction, newest)
    by_predecessor: dict[str, list[dict]] = {}
    for activation in activations:
        by_predecessor.setdefault(str(activation.get("predecessor_activation_id")), []).append(activation)
    if any(len(items) > 1 for items in by_predecessor.values()):
        return _review_resolution(KYC_REVIEW_POLICY_AMBIGUOUS, tenant_id, jurisdiction)
    chain: list[dict] = []
    seen: set[str] = set()
    cursor = KYC_REVIEW_GENESIS
    while cursor in by_predecessor:
        activation = by_predecessor[cursor][0]
        if str(activation["id"]) in seen:
            return _review_resolution(KYC_REVIEW_POLICY_AMBIGUOUS, tenant_id, jurisdiction)
        chain.append(activation)
        seen.add(str(activation["id"]))
        cursor = str(activation["id"])
    versions = [int(policies[str(a["policy_row_id"])].get("version") or 0) for a in chain]
    if len(chain) != len(activations) or any(b <= a for a, b in zip(versions, versions[1:])):
        return _review_resolution(KYC_REVIEW_POLICY_AMBIGUOUS, tenant_id, jurisdiction)
    chain_pairs = [(policies[str(a["policy_row_id"])], a) for a in chain]
    for activation in reversed(chain):
        policy = policies[str(activation["policy_row_id"])]
        if kyc_review_effective_from(policy, activation) <= on_date:
            valid_until = _iso_day(policy.get("valid_until")) if policy.get("valid_until") else ""
            if valid_until and on_date > valid_until:
                return _review_resolution(KYC_REVIEW_POLICY_EXPIRED, tenant_id, jurisdiction, policy, activation,
                                          chain=chain_pairs)
            return _review_resolution(None, tenant_id, jurisdiction, policy, activation, chain=chain_pairs)
    head = chain[-1]
    return _review_resolution(
        KYC_REVIEW_POLICY_NOT_YET_EFFECTIVE, tenant_id, jurisdiction,
        policies[str(head["policy_row_id"])], head, chain=chain_pairs,
    )


def kyc_review_entry_binding(
    db: Session,
    *,
    tenant_id: str,
    form_completed_on: str,
    risk_category: str,
    is_pep: Any,
    at: str,
) -> dict:
    """Bindung einer NEUEN KYC-Bestaetigung (API): die zum Erfassungszeitpunkt
    ``at`` wirksame Policy, Risikoklasse, Abstand und serverseitig berechnete
    Obergrenze. ``reason_code`` gesetzt = Erfassung gesperrt."""
    jurisdiction = kyc_review_jurisdiction(db, tenant_id)
    resolution = resolve_kyc_review_policy(db, tenant_id, jurisdiction, _iso_day(at), as_of=at)
    if resolution["reason_code"]:
        return resolution
    policy = resolution["policy_row"]
    activation = resolution["activation_row"]
    risk_class = kyc_review_risk_class(risk_category, is_pep)
    interval = kyc_review_interval_months(policy, risk_class)
    max_due = add_months_clamped(form_completed_on, interval)
    return {
        **resolution,
        "form_completed_on": _iso_day(form_completed_on),
        "risk_class": risk_class,
        "interval_months": interval,
        "max_due": max_due,
        "binding": {
            "review_policy_row_id": policy["id"],
            "review_policy_activation_id": activation["id"],
            "review_policy_id": policy["policy_id"],
            "review_policy_version": int(policy["version"]),
            "review_policy_hash": policy["policy_hash"],
            "review_risk_class": risk_class,
            "review_interval_months": interval,
            "review_max_due": max_due,
        },
    }


def kyc_review_binding_defect(db: Session, confirmation: dict, tenant_id: str,
                              jurisdiction: Optional[str]) -> Optional[str]:
    """Rechnet die im Siegel gebundene Policy nach (Hash-, Mandanten-,
    Versions- und Zeitmanipulation). None = Bindung gueltig; sonst Kennung der
    Abweichung. ``missing`` = Bestandsbestaetigung ohne Bindung."""
    values = {column: confirmation.get(column) for column in KYC_REVIEW_BINDING_COLUMNS}
    if all(value is None for value in values.values()):
        return "missing"
    if any(value is None for value in values.values()):
        return "partial"
    policy_row = db.execute(
        _sql_text("SELECT * FROM kyc_review_policies WHERE id = :id"),
        {"id": str(values["review_policy_row_id"])},
    ).mappings().first()
    activation_row = db.execute(
        _sql_text("SELECT * FROM kyc_review_policy_activations WHERE id = :id"),
        {"id": str(values["review_policy_activation_id"])},
    ).mappings().first()
    if policy_row is None or activation_row is None:
        return "policy_row"
    policy, activation = dict(policy_row), dict(activation_row)
    if str(activation.get("policy_row_id")) != str(policy.get("id")):
        return "activation"
    if row_seal(policy, "policy_hash") != policy.get("policy_hash") or (
        row_seal(activation, "activation_hash") != activation.get("activation_hash")
    ):
        return "policy_seal"
    if not (policy.get("policy_hash") == activation.get("policy_hash") == values["review_policy_hash"]):
        return "policy_hash"
    confirmation_tenant = str(confirmation.get("tenant_id") or _DEFAULT_TENANT_ID)
    if not (str(policy.get("tenant_id")) == str(tenant_id) == confirmation_tenant):
        return "tenant"
    if str(policy.get("jurisdiction")) != str(jurisdiction or ""):
        return "jurisdiction"
    if str(policy.get("policy_id")) != str(values["review_policy_id"]) or (
        int(policy.get("version") or 0) != int(values["review_policy_version"])
    ):
        return "version"
    recorded_at = str(confirmation.get("recorded_at") or "")
    at_recording = resolve_kyc_review_policy(
        db, policy.get("tenant_id"), policy.get("jurisdiction"), _iso_day(recorded_at), as_of=recorded_at,
    )
    if at_recording["reason_code"] or (
        str((at_recording["activation_row"] or {}).get("id")) != str(activation.get("id"))
    ):
        return "time"
    risk_class = kyc_review_risk_class(confirmation.get("risk_category"), confirmation.get("is_pep"))
    if risk_class != values["review_risk_class"]:
        return "risk_class"
    interval = kyc_review_interval_months(policy, risk_class)
    if interval != int(values["review_interval_months"]):
        return "interval"
    completed = _iso_day(confirmation.get("form_completed_on"))
    try:
        max_due = add_months_clamped(completed, interval)
    except ValueError:
        return "max_due"
    if max_due != _iso_day(values["review_max_due"]):
        return "max_due"
    due = _iso_day(confirmation.get("next_review_due"))
    if not (completed < due <= max_due):
        return "next_review_due"
    return None


def _review_finding(reason_code: str, scope: str, resolution: Optional[dict] = None, **extra: Any) -> dict:
    message, owner_action = _REVIEW_MESSAGES[reason_code]
    policy = (resolution or {}).get("policy") or {}
    return _finding(
        reason_code, message, owner_action, scope,
        kyc_review_status=KYC_REVIEW_STATUS_BY_CODE.get(reason_code),
        policy_ref={
            "policy_row_id": policy.get("id"),
            "policy_id": policy.get("policy_id"),
            "version": policy.get("version"),
            "jurisdiction": (resolution or {}).get("jurisdiction"),
            "tenant_id": (resolution or {}).get("tenant_id"),
        },
        **extra,
    )


def kyc_review_findings(
    db: Session,
    mandate: Any,
    today: str,
    *,
    confirmation: Optional[dict],
    include_without_confirmation: bool = True,
) -> list[dict]:
    """Die EINE Wiedervorlage-Pruefung aller Kanaele (API-Status,
    Finalisierung, Berater-/Vor-Ort-Signatur, Handoff, Kunden-PDF).

    Reihenfolge: Bindung der juengsten Bestaetigung (fehlend/ungueltig), dann
    die heute wirksame Policy (fehlend/unfreigegeben/... -> deren Code), dann
    "Policy verkuerzt" (der gebundene Termin liegt nach der Obergrenze der
    heute wirksamen Policy -> sofort faellig). Eine spaetere, laengere Policy
    verlaengert einen gebundenen Termin nie: massgebend bleibt der gebundene
    ``next_review_due`` (Ablauf: KYC_CONFIRMATION_REVIEW_OVERDUE)."""
    today = _iso_day(today)
    tenant_id = mandate_tenant_id(db, mandate)
    jurisdiction = kyc_review_jurisdiction(db, tenant_id)
    current = resolve_kyc_review_policy(db, tenant_id, jurisdiction, today)
    findings: list[dict] = []
    if confirmation is None:
        if include_without_confirmation and current["reason_code"]:
            findings.append(_review_finding(current["reason_code"], "tenant", current))
        return findings
    defect = kyc_review_binding_defect(db, confirmation, tenant_id, jurisdiction)
    if defect == "missing":
        findings.append(_review_finding(
            KYC_REVIEW_POLICY_BINDING_MISSING, "client", current, confirmation_id=confirmation.get("id"),
        ))
    elif defect is not None:
        findings.append(_review_finding(
            KYC_REVIEW_POLICY_BINDING_INVALID, "client", current,
            confirmation_id=confirmation.get("id"), binding_defect=defect,
        ))
    if current["reason_code"]:
        findings.append(_review_finding(current["reason_code"], "tenant", current))
    elif defect is None:
        # N-897-05 (Entscheid konservativ): massgebend ist die STRENGSTE
        # Obergrenze aller Versionen, die seit der Erfassung wirksam waren --
        # eine einmal durch Verkuerzung faellig gewordene Bestaetigung wird
        # durch eine spaetere Verlaengerung nicht wieder gruen (Heilung nur
        # durch eine neue KYC-Bestaetigung).
        risk_class = kyc_review_risk_class(confirmation.get("risk_category"), confirmation.get("is_pep"))
        recorded = _iso_day(confirmation.get("recorded_at"))
        bound_version = int(confirmation.get("review_policy_version") or 0)
        strictest = None
        for policy, activation in current.get("chain") or []:
            if int(policy.get("version") or 0) < bound_version:
                continue
            if kyc_review_effective_from(policy, activation) > today:
                continue
            if policy.get("valid_until") and _iso_day(policy.get("valid_until")) < recorded:
                continue
            candidate = add_months_clamped(
                confirmation.get("form_completed_on"), kyc_review_interval_months(policy, risk_class),
            )
            if strictest is None or candidate < strictest[0]:
                strictest = (candidate, policy)
        if strictest is not None and _iso_day(confirmation.get("next_review_due")) > strictest[0]:
            findings.append(_review_finding(
                KYC_REVIEW_POLICY_SHORTENED, "client", current,
                confirmation_id=confirmation.get("id"),
                bound_next_review_due=_iso_day(confirmation.get("next_review_due")),
                current_max_due=strictest[0],
                shortened_by_policy_version=int(strictest[1].get("version") or 0),
            ))
    return findings


def kyc_review_status(db: Session, mandate: Any, confirmation: Optional[dict],
                      today: Optional[str] = None) -> dict:
    """Anzeige-Status der Wiedervorlage-Policy (gleiche Quelle wie das Gate)."""
    today = _iso_day(today or _utc_now_iso())
    tenant_id = mandate_tenant_id(db, mandate)
    jurisdiction = kyc_review_jurisdiction(db, tenant_id)
    current = resolve_kyc_review_policy(db, tenant_id, jurisdiction, today)
    codes = [f["reason_code"] for f in kyc_review_findings(db, mandate, today, confirmation=confirmation)]
    if confirmation is not None and _iso_day(confirmation.get("next_review_due")) < today:
        codes.append(KYC_CONFIRMATION_REVIEW_OVERDUE)
    first = codes[0] if codes else None
    return {
        "status": KYC_REVIEW_STATUS_BY_CODE[first] if first else KYC_REVIEW_STATUS_OK,
        "reason_code": first,
        "finding_codes": codes,
        "policy_status": current["status"],
        "policy_reason_code": current["reason_code"],
        "tenant_id": tenant_id,
        "jurisdiction": jurisdiction,
        "policy": current["policy"],
        "binding": (
            {column: confirmation.get(column) for column in KYC_REVIEW_BINDING_COLUMNS}
            if confirmation is not None else None
        ),
    }


def kyc_review_release_findings(db: Session, mandate: Any, today: Optional[str] = None) -> list[dict]:
    """Kunden-PDF-Kanal: dieselbe Wiedervorlage-Pruefung, sobald eine
    KYC-Bestaetigung vorliegt (Bindung, Policy, Verkuerzung, Ablauf). Ohne
    Bestaetigung bleibt das PDF ein Entwurf vor Vertragsabschluss; den
    Abschluss sperren Finalisierung/Signatur (KYC_CONFIRMATION_MISSING)."""
    today = _iso_day(today or _utc_now_iso())
    confirmation = latest_kyc_confirmation(db, str(getattr(mandate, "client_id", "") or ""),
                                           getattr(mandate, "id", None))
    if confirmation is None:
        return []
    findings = kyc_review_findings(db, mandate, today, confirmation=confirmation)
    if _iso_day(confirmation.get("next_review_due")) < today:
        findings.append(_finding(
            KYC_CONFIRMATION_REVIEW_OVERDUE,
            "Die KYC-Bestätigung ist überfällig (nächste Aktualisierung am "
            f"{confirmation.get('next_review_due')}).",
            "Berater: Aktualisierung im SRO-/Fremdprozess durchführen und eine neue "
            "KYC-Bestätigung erfassen.",
            "client",
            confirmation_id=confirmation.get("id"),
            kyc_review_status=KYC_REVIEW_STATUS_BY_CODE[KYC_CONFIRMATION_REVIEW_OVERDUE],
        ))
    return findings


# N-897-01: ausdrueckliche, zentrale Klassifikation ALLER PDF-/Berichtsrouten.
# "kundenwirksam" = Inhalt geht an den Kunden bzw. dokumentiert Empfehlung/
# Vertrag -> Wiedervorlage-Gate (assert_kyc_review_release_eligible) VOR jeder
# Wirkung. tests/test_c890_01_report_route_classification.py liest die echte
# App-Routentabelle: jede PDF-/Berichtsroute muss hier stehen, jede
# kundenwirksame muss bei faelliger/ungebundener KYC-Bestaetigung sperren.
REPORT_CLIENT_FACING = "kundenwirksam"
REPORT_INTERNAL = "intern"
REPORT_ROUTE_CLASSIFICATION: dict[str, tuple[str, str]] = {
    "GET /mandates/{mandate_id}/reports/anlagestrategie.pdf": (REPORT_CLIENT_FACING, "Anlagestrategie für den Kunden"),
    "GET /mandates/{mandate_id}/reports/assetallocation.pdf": (REPORT_CLIENT_FACING, "Asset-Allocation-Ausdruck für das Kundengespräch"),
    "GET /mandates/{mandate_id}/reports/risikoprofil.pdf": (REPORT_CLIENT_FACING, "Risikoprofil zur Unterschrift des Kunden"),
    "GET /mandates/{mandate_id}/reports/portfolio.pdf": (REPORT_CLIENT_FACING, "Anlagerezept/Portfolio für den Kunden"),
    "GET /mandates/{mandate_id}/reports/vertrag.pdf": (REPORT_CLIENT_FACING, "Vertragsdokumente"),
    "GET /mandates/{mandate_id}/reports/contract-signoff.pdf": (REPORT_CLIENT_FACING, "Kunden-Sign-off"),
    "GET /mandates/{mandate_id}/reports/protokoll.pdf": (REPORT_CLIENT_FACING, "Beratungsprotokoll (Kundenexemplar)"),
    "GET /mandates/{mandate_id}/reports/depotcheck.pdf": (REPORT_CLIENT_FACING, "Depotcheck-Analyse für den Kunden"),
    "GET /mandates/{mandate_id}/reports/backtest.pdf": (REPORT_CLIENT_FACING, "Backtest-Ausdruck für den Kunden"),
    "GET /mandates/{mandate_id}/reports/advisory-report.pdf": (REPORT_CLIENT_FACING, "Beratungsbericht (client-ready, Attachment)"),
    "GET /mandates/{mandate_id}/reports/cost-disclosure.pdf": (REPORT_CLIENT_FACING, "Ex-ante-Kostenausweis (FIDLEG)"),
    "GET /mandates/{mandate_id}/advisory-report": (REPORT_CLIENT_FACING, "React-Beratungsbericht (gleicher Inhalt wie das PDF)"),
    "GET /client-portal/mandates/{mandate_id}/report": (REPORT_CLIENT_FACING, "Bericht im Kundenportal"),
    "GET /mandates/{mandate_id}/reports/kundeninformation.pdf": (REPORT_INTERNAL, (
        "Kundeninformation Art. 8/9 FIDLEG: muss VOR Vertragsabschluss und vor der KYC-Bestätigung "
        "abgegeben werden können; eigenes Gate (rechtliche Angaben)")),
    "GET /mandates/{mandate_id}/documents/{doc_id}/pdf": (REPORT_INTERNAL, (
        "Archivabruf bereits erzeugter, gesiegelter Dokumente als Nachweis; erzeugt keinen neuen Inhalt")),
    "GET /clients/{client_id}/data-export": (REPORT_INTERNAL, (
        "Datenauskunft nach DSG (gesetzlicher Anspruch der betroffenen Person), keine Empfehlung")),
    "GET /mandates/{mandate_id}/report-notes": (REPORT_INTERNAL, "interne Beraternotizen zum Bericht"),
    "PUT /mandates/{mandate_id}/report-notes": (REPORT_INTERNAL, "interne Beraternotizen zum Bericht"),
    "POST /mandates/{mandate_id}/advisory-log/from-report-generation": (REPORT_INTERNAL, "interner Beratungsprotokoll-Eintrag"),
    "GET /products/sustainability/attributes/export": (REPORT_INTERNAL, "Produkt-Referenzdaten, kein Kundenbezug"),
    # RC-CH-1 Teil 2a (Integration H4 x C-890-01): F4-Audit-Anker (H4), Admin/Operator.
    "POST /admin/system/audit-log/anchor/export": (REPORT_INTERNAL, (
        "Audit-Anker (Kettenkopf/Bestandssiegel) für die WORM-Ablage, ohne Kundendaten, kein Bericht")),
    # K-05 (H-282): Wiederherstellungsdatei (Admin), passwortgeschuetzt, kein Kundenbericht.
    "POST /admin/system/recovery-key/export": (REPORT_INTERNAL, (
        "Verschlüsselte Wiederherstellungsdatei der Installation (Admin), keine Kundendaten im Klartext, kein Bericht")),
    # RC-CH-1 Teil 2a (Integration H10 x C-890-01): Datenschutz-Exporte (H10).
    "GET /privacy/processing-register/export": (REPORT_INTERNAL, (
        "Verzeichnis der Bearbeitungstätigkeiten der Firma (DSG Art. 12), keine Empfehlung")),
    "POST /privacy/subject-requests/{request_id}/export": (REPORT_INTERNAL, (
        "Datenauskunft im Betroffenenfall nach DSG (gesetzlicher Anspruch), keine Empfehlung")),
    # N-897-12: Export-/CSV-Routen (Produktstamm, Pflege durch Admin), kein Kundenbezug.
    "GET /products/export/csv": (REPORT_INTERNAL, "Export des Produktstamms (Referenzdaten), kein Kundenbezug"),
    "GET /products/import/csv/template": (REPORT_INTERNAL, "leere CSV-Vorlage für den Produktimport"),
    "POST /products/import/csv": (REPORT_INTERNAL, "Import von Produktstammdaten (Admin), kein Bericht"),
    "POST /products/sustainability/attributes/import/csv": (REPORT_INTERNAL, (
        "Import von Nachhaltigkeitsmerkmalen der Produkte (Admin), kein Bericht")),
}


def is_report_route(path: str, media_types: tuple[str, ...] = ()) -> bool:
    """Erkennung einer PDF-/Berichts-/Exportroute aus der Routentabelle:
    Pfad (``.pdf``, ``/pdf``, ``/reports/``, ``report``/``export``/``csv``/
    ``xlsx`` in einem Segment) ODER deklarierter Medientyp (PDF, CSV, Excel)."""
    segments = [seg.lower() for seg in path.strip("/").split("/")]
    last = segments[-1] if segments else ""
    if any(m in ("application/pdf", "text/csv") or "spreadsheet" in m or "excel" in m for m in media_types):
        return True
    return (path.endswith(".pdf") or path.endswith("/pdf") or "/reports/" in path
            or "report" in last or any(key in seg for seg in segments for key in ("export", "csv", "xlsx")))


KYC_DRAFT_NOTICE = "Entwurf – vor Vertragsabschluss (ohne KYC-Bestätigung)"


def kyc_release_is_draft(db: Session, mandate: Any) -> bool:
    """N-897-12: kundenwirksamer Bericht ohne jede KYC-Bestaetigung = Entwurf
    vor Vertragsabschluss (sichtbar gekennzeichnet, kein fertiges Dokument)."""
    return latest_kyc_confirmation(
        db, str(getattr(mandate, "client_id", "") or ""), getattr(mandate, "id", None),
    ) is None


def _call_on_block(on_block: Callable, reason_code: str, findings: list[dict]) -> None:
    # Ein Callback aus services.audit.release_block_audit protokolliert die
    # Policy-Bezuege der Wiedervorlage-Sperren zusaetzlich (ohne Freitext).
    if getattr(on_block, "accepts_findings", False):
        on_block(reason_code, None, findings=findings)
    else:
        on_block(reason_code, None)


def assert_kyc_review_release_eligible(
    db: Session,
    mandate: Any,
    *,
    channel: str,
    http_status: int = 409,
    on_block: Optional[Callable[..., None]] = None,
) -> None:
    """Kunden-PDF-Gate der Wiedervorlage-Policy (gleiche Hülle wie
    ``assert_client_onboarding_release_eligible``)."""
    findings = kyc_review_release_findings(db, mandate)
    if not findings:
        return
    if on_block is not None:
        _call_on_block(on_block, CLIENT_ONBOARDING_INCOMPLETE, findings)
    raise DomainError(
        CLIENT_ONBOARDING_INCOMPLETE,
        f"{_CHANNEL_LABELS.get(channel, 'Freigabe nicht möglich')}: "
        + " ".join(f["message"] for f in findings),
        http_status=http_status,
        extra={
            "channel": channel,
            "findings": findings,
            "finding_codes": [f["reason_code"] for f in findings],
        },
    )


def _kyc_findings(db: Session, mandate: Any, today: str) -> list[dict]:
    client_id = str(getattr(mandate, "client_id", "") or "")
    findings: list[dict] = []
    dd = db.execute(
        _sql_text(
            "SELECT pep_status, acting_for_own_account, acting_for_own_account_answered "
            "FROM client_due_diligence WHERE client_id = :cid"
        ),
        {"cid": client_id},
    ).mappings().first()
    if dd is None or not int(dd.get("acting_for_own_account_answered") or 0):
        findings.append(_finding(
            KYC_BENEFICIAL_OWNER_UNANSWERED,
            "Die Frage, ob der Kunde auf eigene Rechnung handelt (wirtschaftlich "
            "Berechtigter, GwG Art. 4), ist nicht ausdrücklich beantwortet.",
            "Berater: Sorgfaltspflicht-Erfassung des Kunden öffnen und die Frage "
            "'handelt auf eigene Rechnung' ausdrücklich beantworten.",
            "client",
        ))
    confirmation = latest_kyc_confirmation(db, client_id, getattr(mandate, "id", None))
    if confirmation is None:
        findings.extend(kyc_review_findings(db, mandate, today, confirmation=None))
        findings.append(_finding(
            KYC_CONFIRMATION_MISSING,
            "Bestätigung fehlt: Für diesen Kunden ist nicht erfasst, dass die "
            "GwG-Abklärung (Identifizierung der Vertragspartei nach GwG Art. 3, "
            "wirtschaftlich Berechtigter mit Formular A/K/S/T nach GwG Art. 4, "
            "Risikokategorie, PEP) im SRO- bzw. "
            "Fremdprozess erfolgt ist.",
            "Berater: KYC-Bestätigung erfassen (Formular, Datum, Referenz, "
            "Risikokategorie, PEP, nächste Aktualisierung).",
            "client",
        ))
        return findings
    if not confirmation.get("seal_verified"):
        findings.append(_finding(
            KYC_CONFIRMATION_SEAL_INVALID,
            "Das Siegel der KYC-Bestätigung stimmt nicht mit dem gespeicherten "
            "Inhalt überein; die Bestätigung gilt nicht.",
            "Berater: neue KYC-Bestätigung erfassen; Owner/Compliance: Vorgang prüfen.",
            "client",
            confirmation_id=confirmation.get("id"),
        ))
    # C-890-01: Bindung an die freigegebene Wiedervorlage-Policy und deren
    # heutige Wirksamkeit (dieselbe Pruefung wie API-Status und Kunden-PDF).
    findings.extend(kyc_review_findings(db, mandate, today, confirmation=confirmation))
    if kyc_requires_second_approval(confirmation) and confirmation.get("rejected"):
        findings.append(_finding(
            KYC_CONFIRMATION_REJECTED,
            "Die Zweitfreigabe dieser KYC-Bestätigung wurde begründet abgelehnt; "
            "die Bestätigung wird nie wirksam.",
            "Berater: Sachverhalt klären und eine neue KYC-Bestätigung erfassen, "
            "die erneut durch eine zweite Person freigegeben wird.",
            "client",
            confirmation_id=confirmation.get("id"),
        ))
    elif kyc_requires_second_approval(confirmation):
        approver = str(confirmation.get("approval_by") or "")
        if not approver or approver == str(confirmation.get("recorded_by") or ""):
            findings.append(_finding(
                KYC_SECOND_APPROVAL_MISSING,
                "PEP, erhöhtes Risiko oder Herabstufung gegenüber der zuletzt "
                "wirksamen Bestätigung: die KYC-Bestätigung ist noch nicht "
                "durch eine zweite Person freigegeben.",
                "Eine zweite Person (Admin oder externe Compliance-Freigabe) "
                "gibt die KYC-Bestätigung frei.",
                "client",
                confirmation_id=confirmation.get("id"),
            ))
    if str(confirmation.get("next_review_due") or "") < today:
        findings.append(_finding(
            KYC_CONFIRMATION_REVIEW_OVERDUE,
            "Die KYC-Bestätigung ist überfällig (nächste Aktualisierung am "
            f"{confirmation.get('next_review_due')}).",
            "Berater: Aktualisierung im SRO-/Fremdprozess durchführen und eine neue "
            "KYC-Bestätigung erfassen.",
            "client",
            confirmation_id=confirmation.get("id"),
            kyc_review_status=KYC_REVIEW_STATUS_BY_CODE[KYC_CONFIRMATION_REVIEW_OVERDUE],
        ))
    dd_pep = int(dd.get("pep_status") or 0) if dd is not None else None
    conf_pep = int(confirmation.get("is_pep") or 0)
    if dd_pep is not None and dd_pep != conf_pep:
        findings.append(_finding(
            KYC_PEP_INCONSISTENT,
            "Widerspruch: Sorgfaltspflicht-Erfassung und KYC-Bestätigung führen "
            "den PEP-Status unterschiedlich"
            + (" (PEP in der Erfassung zurückgenommen)." if conf_pep else "."),
            "Berater: PEP-Status klären und eine neue KYC-Bestätigung erfassen; "
            "eine Herabstufung braucht die Freigabe einer zweiten Person.",
            "client",
            confirmation_id=confirmation.get("id"),
        ))
    return findings


def client_onboarding_findings(
    db: Session,
    mandate: Any,
    *,
    reference_time: Optional[str] = None,
) -> list[dict]:
    """Alle offenen Punkte vor Vertragsabschluss/Finalisierung (leer = frei)."""
    findings: list[dict] = []
    now = reference_time or _utc_now_iso()
    profile = load_tenant_legal_profile(db, mandate_tenant_id(db, mandate))
    missing = legal_profile_missing_fields(profile)
    if missing:
        labels = [_LEGAL_PROFILE_LABELS.get(name, name) for name in missing]
        if "contact_phone" in missing:
            labels = [
                "Kontakt: Telefon oder E-Mail" if label == _LEGAL_PROFILE_LABELS["contact_phone"] else label
                for label in labels
            ]
        findings.append(_finding(
            CLIENT_INFORMATION_TENANT_DATA_MISSING,
            "Die Kundeninformation nach Art. 8 FIDLEG kann nicht erstellt werden: "
            "Pflichtangaben der Firma fehlen (" + ", ".join(labels) + ").",
            _OWNER_PROFILE_ACTION + ", ".join(labels) + ".",
            "tenant",
            missing_fields=missing,
            missing_labels=labels,
        ))
    elif _clean(profile.get("address_country")).upper() not in CLIENT_INFORMATION_SEAT_REGIMES:
        findings.append(_finding(
            CLIENT_INFORMATION_REGIME_UNSUPPORTED,
            "Für den Sitz der Firma ("
            f"{_clean(profile.get('address_country')) or 'unbekannt'}) bildet Ares "
            "kein Informationsregime ab (heute nur Schweiz/FIDLEG).",
            "Owner/Compliance: Informationspflichten ausserhalb von Ares regeln; "
            "Ares gibt die Kundeninformation für diesen Sitz nicht frei.",
            "tenant",
        ))
    mandate_id = str(getattr(mandate, "id", "") or "")
    deliveries = [
        d for d in client_information_deliveries(db, mandate_id)
        if d["archive_verified"] and d["seal_verified"]
    ]
    concluded = contract_concluded_at(db, mandate_id)
    cutoff = min(concluded, now) if concluded else now
    if not deliveries:
        findings.append(_finding(
            CLIENT_INFORMATION_NOT_DELIVERED,
            "Für dieses Mandat ist keine Abgabe der Kundeninformation (Art. 8/9 "
            "FIDLEG) mit archivierter Fassung nachgewiesen.",
            "Berater: Kundeninformation als PDF erstellen, dem Kunden vor "
            "Vertragsabschluss übergeben und die Übergabe erfassen.",
            "mandate",
        ))
    elif not any(
        # N-890-02: massgebend sind Uebergabe UND Erfassung (Serverzeit) vor dem
        # Vertragsabschluss -- ein nachtraeglich erfasster Beleg zaehlt nie als
        # vorvertragliche Abgabe.
        str(d.get("delivered_at") or "") <= cutoff and str(d.get("recorded_at") or "") <= cutoff
        for d in deliveries
    ):
        findings.append(_finding(
            CLIENT_INFORMATION_DELIVERED_AFTER_CONTRACT,
            "Die Kundeninformation wurde nachträglich übergeben bzw. erfasst "
            f"(Vertragsabschluss {cutoff}); Art. 9 FIDLEG verlangt die Abgabe vor "
            "Vertragsabschluss.",
            "Owner/Compliance: Vorgang prüfen; der Vertrag ist neu abzuschliessen, "
            "nachdem die Kundeninformation übergeben wurde.",
            "mandate",
            contract_concluded_at=concluded,
        ))
    findings.extend(_kyc_findings(db, mandate, now[:10]))
    return findings


# H-213 (End-to-End-Durchlauf): ohne vereinbarte Dienstleistungsgebuehr entsteht
# die Kundeninformation nur als Entwurf (Wasserzeichen, nie archiviert, nicht
# uebergabefaehig) -- die Maske sagt das jetzt, statt still keine Uebergabe-
# Felder anzuzeigen. Gleiche Quelle wie der Kostenausweis: Gebuehrenmodell des
# letzten Laufs, sonst der Policy.
CLIENT_INFORMATION_FEE_DRAFT_NOTE = (
    "Hinweis: Die Kundeninformation entsteht derzeit nur als Entwurf (nicht übergabefähig), "
    "weil keine Dienstleistungsgebühr vereinbart ist. Firmen-Admin: Gebührenmodell der "
    "Hauspolitik hinterlegen (Administration › Gebühren)."
)
# textgleich mit services/cost_disclosure._ANNUAL_FEE_KEYS (Test)
_ANNUAL_FEE_MODEL_KEYS = ("default_advisory_fee_bps", "advisory_fee_bps", "management_fee_bps",
                          "portfolio_management_fee_bps", "custody_fee_bps", "depot_fee_bps",
                          "platform_fee_bps")


def _client_information_fee_missing(db: Session, mandate: Any) -> bool:
    row = db.execute(_sql_text(
        "SELECT r.fee_assumptions_json, p.fee_model_json FROM recommendation_runs r "
        "LEFT JOIN optimizer_policies p ON p.id = r.policy_id WHERE r.mandate_id = :mid "
        "ORDER BY r.created_at DESC LIMIT 1"), {"mid": str(mandate.id)}).first()
    if row is None:
        return False  # noch kein Lauf: Kostenangaben ausstehend, kein Gebuehrenurteil
    for raw in row:
        try:
            model = json.loads(raw) if raw else None
        except (TypeError, ValueError):
            model = None
        if isinstance(model, dict) and model:
            # H-324 P2-8: eine Gebuehrenstaffel ist eine erfasste Jahresgebuehr.
            return not (isinstance(model.get("schedule"), dict)
                        or any(model.get(key) is not None for key in _ANNUAL_FEE_MODEL_KEYS))
    return True


def client_onboarding_status(db: Session, mandate: Any) -> dict:
    """Anzeige-Status fuer die Maske (gleiche Quelle wie das Gate)."""
    tenant_id = mandate_tenant_id(db, mandate)
    profile = load_tenant_legal_profile(db, tenant_id)
    findings = client_onboarding_findings(db, mandate)
    deliveries = client_information_deliveries(db, str(mandate.id))
    current_hash = legal_profile_hash(profile) if profile else None
    for delivery in deliveries:
        delivery["legal_profile_current"] = bool(
            current_hash and delivery.get("legal_profile_hash") == current_hash
        )
    confirmation = latest_kyc_confirmation(db, str(mandate.client_id), str(mandate.id))
    latest = db.execute(
        _sql_text(
            "SELECT id, version, checksum_sha256, content_json, created_at FROM contract_documents "
            "WHERE mandate_id = :mid AND document_type = :dtype AND deleted_at IS NULL "
            "ORDER BY version DESC LIMIT 1"
        ),
        {"mid": str(mandate.id), "dtype": CLIENT_INFORMATION_DOCUMENT_TYPE},
    ).mappings().first()
    dd = db.execute(
        _sql_text(
            "SELECT pep_status, acting_for_own_account, acting_for_own_account_answered, "
            "beneficial_owner_name FROM client_due_diligence WHERE client_id = :cid"
        ),
        {"cid": str(mandate.client_id)},
    ).mappings().first()
    due_diligence = None
    if dd is not None:
        answered = bool(int(dd["acting_for_own_account_answered"] or 0))
        due_diligence = {
            "acting_for_own_account_answered": answered,
            "acting_for_own_account": (bool(int(dd["acting_for_own_account"] or 0)) if answered else None),
            "beneficial_owner_name": dd["beneficial_owner_name"],
            "pep_status": bool(int(dd["pep_status"] or 0)),
        }
    latest_document = None
    if latest is not None:
        try:
            meta = json.loads(latest["content_json"] or "{}")
        except (TypeError, ValueError):
            meta = {}
        meta = meta if isinstance(meta, dict) else {}
        latest_document = {
            "id": latest["id"],
            "version": latest["version"],
            "checksum_sha256": latest["checksum_sha256"],
            "created_at": latest["created_at"],
            "template_version": meta.get("template_version"),
            "legal_profile_revision": meta.get("legal_profile_revision"),
            "current": bool(
                current_hash
                and meta.get("legal_profile_hash") == current_hash
                and meta.get("template_version") == CLIENT_INFORMATION_TEMPLATE_VERSION
            ),
        }
    if latest_document is None and any(f.get("reason_code") == "CLIENT_INFORMATION_NOT_DELIVERED" for f in findings)             and _client_information_fee_missing(db, mandate):
        findings = [
            {**f, "owner_action": f["owner_action"] + " " + CLIENT_INFORMATION_FEE_DRAFT_NOTE}
            if f.get("reason_code") == "CLIENT_INFORMATION_NOT_DELIVERED" else f
            for f in findings
        ]
    return {
        "mandate_id": str(mandate.id),
        "client_id": str(mandate.client_id),
        "release_ready": not findings,
        "findings": findings,
        "legal_profile": {
            "present": profile is not None,
            "revision": int((profile or {}).get("revision") or 0),
            "profile_hash": current_hash,
            "missing_fields": legal_profile_missing_fields(profile),
        },
        "contract_concluded_at": contract_concluded_at(db, str(mandate.id)),
        "deliveries": deliveries,
        "kyc_confirmation": confirmation,
        "kyc_requires_second_approval": (
            kyc_requires_second_approval(confirmation) if confirmation else None
        ),
        # C-890-01: Wiedervorlage-Policy (Status, wirksame Version, Bindung).
        "kyc_review_policy": kyc_review_status(db, mandate, confirmation),
        "template_version": CLIENT_INFORMATION_TEMPLATE_VERSION,
        "latest_document": latest_document,
        "due_diligence": due_diligence,
    }


def assert_client_onboarding_release_eligible(
    db: Session,
    mandate: Any,
    *,
    channel: str,
    http_status: int = 409,
    on_block: Optional[Callable[[str, Optional[str]], None]] = None,
) -> None:
    """Sperrt Finalisierung bzw. Vertragsunterzeichnung, solange Kunden-
    information (Art. 8/9 FIDLEG) oder GwG-Bestaetigung fehlen. Wirft
    ``DomainError`` mit ``reason_code`` CLIENT_ONBOARDING_INCOMPLETE und der
    Liste ``findings`` (je eigener Reason-Code + Owner-Hinweis), BEVOR der
    Kanal irgendeine Wirkung hat."""
    findings = client_onboarding_findings(db, mandate)
    if not findings:
        return
    if on_block is not None:
        # N-890-07: Audit-Eintrag (H7 release_block_audit) vor dem Raise;
        # C-890-01: Policy-Bezug der Wiedervorlage-Sperren mitprotokolliert.
        _call_on_block(on_block, CLIENT_ONBOARDING_INCOMPLETE, findings)
    raise DomainError(
        CLIENT_ONBOARDING_INCOMPLETE,
        (
            f"{_CHANNEL_LABELS.get(channel, 'Freigabe nicht möglich')}: "
            + " ".join(f["message"] for f in findings)
        ),
        http_status=http_status,
        extra={
            "channel": channel,
            "findings": findings,
            "finding_codes": [f["reason_code"] for f in findings],
        },
    )


# ---------------------------------------------------------------------------
# H7 N-884-04: Retro-Gate auch fuer bereits finale Laeufe (Handoff, Signatur)
# ---------------------------------------------------------------------------
#
# Die Finalisierung sperrt seit H7 C-4 unvollstaendige Retrozessions-Ausweise
# (services/cost_disclosure.py::retrocession_finalization_block). Laeufe, die
# VOR diesem Gate final wurden, koennten sonst weiterhin weitergeleitet oder
# unterzeichnet werden. Gelesen wird das bei der Finalisierung EINGEFRORENE
# L1-Urteil (``product_retrocessions.complete``, ``requires_resolution`` der
# Kostenzeilen) -- keine Neuberechnung, keine zweite Retro-Logik. Fehlt der
# Snapshot oder ist er unlesbar und traegt der Lauf Produkte mit unbekannter
# oder positiver Retrozession, gilt das als nicht nachgewiesen (fail-closed).
# Reason-Codes wie bei der Finalisierung (Art. 26 FIDLEG; Art. 400 OR;
# BGE 137 III 393).

RETRO_RELEASE_INCOMPLETE = "RETROCESSION_DISCLOSURE_INCOMPLETE"
RETRO_RELEASE_UNAVAILABLE = "RETROCESSION_EVIDENCE_UNAVAILABLE"
_RETRO_HEAL = (
    "Retrozession im Fondsuniversum erfassen bzw. Verzicht (Beleg) oder "
    "Rückerstattung im Mandat dokumentieren und die Empfehlung neu finalisieren "
    "(Art. 26 FIDLEG; Art. 400 OR; BGE 137 III 393)."
)


def _release_run_row(db: Session, mandate: Any, run: Optional[Any]):
    if run is not None:
        return (
            str(run.id),
            str(getattr(run, "result_status", "") or ""),
            getattr(run, "cost_disclosure_snapshot_json", None),
        )
    return db.execute(
        _sql_text(
            "SELECT id, result_status, cost_disclosure_snapshot_json FROM recommendation_runs "
            "WHERE mandate_id = :mid AND result_status = 'Final' "
            "ORDER BY updated_at DESC, created_at DESC LIMIT 1"
        ),
        {"mid": str(mandate.id)},
    ).first()


def _run_has_retro_relevant_products(db: Session, run_id: str) -> bool:
    """Positive oder nicht belegte Retrozession (C-COMP-02: gebundene Evidenz)."""
    return product_evidence.unresolved_retrocession(_evidence_query(db), run_id, today=_today_utc())


def retrocession_release_finding(
    db: Session, mandate: Any, run: Optional[Any] = None,
) -> Optional[tuple[str, str, Optional[str]]]:
    """(reason_code, message, run_id) fuer einen finalen Lauf mit nicht
    geklaerter Retrozession, sonst None. Ohne ``run``: der aktuelle finale
    Lauf des Mandats (Signatur). Nicht finale Laeufe prueft die Finalisierung."""
    row = _release_run_row(db, mandate, run)
    if row is None:
        return None
    run_id, status, snapshot_json = row[0], row[1], row[2]
    if status != "Final":
        return None
    payload = None
    if snapshot_json:
        try:
            payload = (json.loads(snapshot_json) or {}).get("payload")
        except (TypeError, ValueError, AttributeError):
            payload = None
    if not isinstance(payload, dict):
        if not _run_has_retro_relevant_products(db, str(run_id)):
            return None
        return (
            RETRO_RELEASE_UNAVAILABLE,
            "Für die finale Empfehlung liegt kein lesbarer, eingefrorener "
            "Retrozessions-Nachweis vor, und sie enthält Produkte mit unbekannter "
            "oder vorhandener Retrozession. " + _RETRO_HEAL,
            str(run_id),
        )
    summary = payload.get("product_retrocessions") or None
    retro_ok = summary is None or bool(summary.get("complete"))
    unresolved_items = any(
        bool(item.get("requires_resolution")) for item in (payload.get("cost_items") or [])
        if isinstance(item, dict)
    )
    if retro_ok and not unresolved_items:
        return None
    return (
        RETRO_RELEASE_INCOMPLETE,
        "Der eingefrorene Retrozessions-Ausweis der finalen Empfehlung ist "
        "unvollständig (unbekannte oder ungeregelte Vergütung von Dritten). "
        + _RETRO_HEAL,
        str(run_id),
    )


def assert_retrocession_release_eligible(
    db: Session,
    mandate: Any,
    *,
    channel: str,
    run: Optional[Any] = None,
    on_block: Optional[Callable[[str, Optional[str]], None]] = None,
) -> None:
    """Fail-closed-Gate fuer Handoff und Signatur (409). ``on_block`` (z.B.
    Audit-Eintrag des Routers) wird vor dem Raise mit (reason_code, run_id)
    aufgerufen."""
    finding = retrocession_release_finding(db, mandate, run)
    if finding is None:
        return
    reason_code, message, run_id = finding
    if on_block is not None:
        on_block(reason_code, run_id)
    raise DomainError(
        reason_code,
        f"{_CHANNEL_LABELS.get(channel, 'Freigabe nicht möglich')}: {message}",
        http_status=409,
        extra={"channel": channel, "recommendation_run_id": run_id},
    )


# ---------------------------------------------------------------------------
# E2a: Zustand und Gates der Nachhaltigkeitspraeferenz (Codex-Vertrag E2)
# ---------------------------------------------------------------------------
#
# Eine Logik (core/sustainability_preference.py::load_state) fuer API, PDF,
# Gates, Eignungspruefung und Archiv (Negativfall 10). Veraltete oder nicht
# lesbare Erfassung blockiert Finalisierung, Signatur, Vor-Ort-Signatur und
# Weiterleitung (Negativfaelle 4/6); ein Kundendokument, das nicht an die
# aktuelle Erfassung gebunden ist, ist nicht signierbar (Negativfall 7).
# ``audit`` (Router-Callback, services/audit.py::gate_block_audit) schreibt
# den Block tenantgebunden VOR dem Fehler. Keine Engine-Wirkung.


def _today() -> str:
    return date.today().isoformat()


def preference_state(db: Session, mandate: Any) -> dict:
    return sustainability.load_state(
        lambda sql, params: db.execute(text(sql), params).mappings().first(),
        lambda sql, params: db.execute(text(sql), params).scalar(),
        evidence_hash,
        mandate_id=mandate.id,
        tenant_id=getattr(mandate, "tenant_id", None),
        mandate_type=getattr(mandate, "mandate_type", None),
        today_iso=_today(),
    )


def _preference_block(info: dict, channel: str, audit, code: str, message: str, state: str) -> None:
    decision_id = (info.get("decision") or {}).get("id")
    if audit is not None:
        audit(
            sustainability.release_audit_payload({**info, "state": state}, channel, decision_id),
            {"decision_id": decision_id},
        )
    raise DomainError(code, message, http_status=409, extra={"channel": channel, "state": state})


def assert_preference_release_ready(
    db: Session, mandate: Any, *, channel: str, audit: Optional[Any] = None,
) -> dict:
    info = preference_state(db, mandate)
    violation = sustainability.release_violation(info, channel)
    if violation is not None:
        _preference_block(info, channel, audit, violation[0], violation[1], info["state"])
    return info


def assert_preference_document_bound(
    db: Session, mandate: Any, document: Any, *, channel: str, audit: Optional[Any] = None,
) -> None:
    if str(getattr(document, "document_type", "") or "") not in sustainability.PREFERENCE_BOUND_DOCUMENT_TYPES:
        return
    info = assert_preference_release_ready(db, mandate, channel=channel, audit=audit)
    violation = sustainability.document_violation(
        info, getattr(document, "document_type", None),
        getattr(document, "bound_preference_decision_hash", None),
        getattr(document, "title", "") or getattr(document, "document_type", ""), channel,
    )
    if violation is not None:
        _preference_block(info, channel, audit, violation[0], violation[1], violation[2])


# ---------------------------------------------------------------------------
# E2b / N-888-01: Untergrenze der Kundenausschluesse (zentral)
# ---------------------------------------------------------------------------
#
# Eine Logik (core/sustainability_preference.py::evaluate_floor), angewandt
# auf den Praeferenz-Snapshot der Soll-Allokation, aus der der Kanal
# publiziert: Produktlauf, Finalize, Signatur, Advisory-PDF, Kunden-PDF,
# Handoff. Ohne Ausschlusswunsch keine Wirkung. Fail-closed: unlesbar 409,
# gelockert 422 (kurze Meldung, Detail aufklappbar). ``audit`` schreibt den
# Block VOR dem Fehler.
_UNSET: Any = object()


def current_preference_decision(db: Session, mandate: Any) -> Optional[dict]:
    row = db.execute(
        text(sustainability.CURRENT_DECISION_SQL), {"mandate_id": mandate.id},
    ).mappings().first()
    return dict(row) if row else None


def sustainability_floor_result(
    db: Session, mandate: Any, *, allocation: Any = None, preferences: Any = _UNSET,
) -> dict:
    decision = current_preference_decision(db, mandate)
    if preferences is _UNSET:
        preferences = getattr(allocation, "preferences_json", None)
        has_strategy = allocation is not None
    else:
        has_strategy = True
    return sustainability.evaluate_floor(decision, preferences, has_strategy=has_strategy)


def raise_sustainability_floor(result: dict, channel: str, audit=None) -> None:
    if not sustainability.floor_blocks(result):
        return
    if audit is not None:
        audit(sustainability.floor_audit_payload(result, channel), result)
    unreadable = result.get("status") == sustainability.FLOOR_UNREADABLE
    extra = {"channel": channel, "themes": list(result.get("themes") or ())}
    if not unreadable:
        extra["detail"] = sustainability.floor_detail(result)
    raise DomainError(
        ReasonCode.SUSTAINABILITY_PREFERENCE_UNREADABLE if unreadable
        else ReasonCode.SUSTAINABILITY_PREFERENCE_FLOOR_VIOLATED,
        sustainability.floor_message(result, channel),
        http_status=409 if unreadable else 422,
        extra=extra,
    )


def assert_sustainability_preference_floor(
    db: Session, mandate: Any, *, channel: str, allocation: Any = None, preferences: Any = _UNSET, audit=None,
) -> dict:
    result = sustainability_floor_result(db, mandate, allocation=allocation, preferences=preferences)
    raise_sustainability_floor(result, channel, audit)
    return result


def assert_document_sustainability_floor(
    db: Session, mandate: Any, document: Any, *, channel: str, audit=None,
) -> None:
    """N-888-09 (uebernommen): Signatur/Vor-Ort-Signatur pruefen GENAU den
    Strategie-Inhalt des Dokuments (gebundene Soll-Allokation + Praeferenz-
    Snapshot-Hash) gegen die Kundenausschluesse -- nicht die aktuelle
    Allokation. Nur bei wirksamen Ausschluessen; ohne Bindung fail-closed."""
    if str(getattr(document, "document_type", "") or "") not in RECOMMENDATION_DOCUMENT_TYPES:
        return
    decision = current_preference_decision(db, mandate)
    base = sustainability.evaluate_floor(decision, {}, has_strategy=False)
    if base["status"] == sustainability.FLOOR_UNREADABLE:
        raise_sustainability_floor(base, channel, audit)
    if base["status"] == sustainability.FLOOR_NONE:
        return
    if (
        str(document.document_type or "") in sustainability.NO_STRATEGY_DOCUMENT_TYPES
        and not getattr(document, "bound_target_allocation_id", None)
        and getattr(document, "bound_preferences_sha256", None) == sustainability.no_strategy_binding(decision)
    ):
        return
    allocation = _run_allocation(
        db, mandate, SimpleNamespace(target_allocation_id=getattr(document, "bound_target_allocation_id", None)),
    )
    if (
        allocation is None
        or sustainability.preferences_sha256(allocation.preferences_json)
        != getattr(document, "bound_preferences_sha256", None)
    ):
        label = sustainability.FLOOR_CHANNEL_LABELS.get(channel, "Freigabe nicht möglich")
        title = getattr(document, "title", "") or document.document_type
        if audit is not None:
            audit(sustainability.floor_audit_payload({**base, "status": "document_unbound"}, channel), base)
        raise DomainError(
            ReasonCode.SUSTAINABILITY_DOCUMENT_UNBOUND,
            f"{label}: Das Dokument «{title}» {sustainability.DOCUMENT_STRATEGY_UNBOUND_TEXT}",
            http_status=409, extra={"channel": channel},
        )
    assert_sustainability_preference_floor(db, mandate, allocation=allocation, channel=channel, audit=audit)


def document_strategy_binding(db: Session, mandate: Any, document_type: str | None = None) -> Optional[dict]:
    """N-888-09/-15: Bindung eines archivierten Empfehlungsdokuments an die
    aktuelle Soll-Allokation (ID + SHA-256 des Praeferenz-Snapshots); ein
    Beratungsprotokoll ohne Strategie an die Erfassung selbst."""
    allocation = _current_allocation(db, mandate)
    if allocation is None:
        if document_type in sustainability.NO_STRATEGY_DOCUMENT_TYPES:
            marker = sustainability.no_strategy_binding(current_preference_decision(db, mandate))
            if marker:
                return {"target_allocation_id": None, "preferences_sha256": marker}
        return None
    return {
        "target_allocation_id": allocation.id,
        "preferences_sha256": sustainability.preferences_sha256(getattr(allocation, "preferences_json", None)),
    }


def current_run_id(db: Session, mandate: Any, allocation: Any) -> Any:
    """Gezeigter Lauf der Allokation (dieselbe Regel wie die Kunden-PDFs)."""
    if allocation is None:
        return None
    return db.execute(
        text(sustainability.CURRENT_RUN_SQL),
        {"mandate_id": mandate.id, "target_allocation_id": allocation.id},
    ).scalar()


def assert_run_evidence(db: Session, mandate: Any, run_id: Any, *, channel: str, audit=None) -> None:
    """N-901-02: Produktauswahl des gezeigten bzw. weitergeleiteten Laufs
    HEUTE neu bewertet (nie ein eingefrorener Snapshot)."""
    if run_id is None:
        return
    status = run_exclusion_evidence_status(db, mandate, run_id)
    if status != sustainability.RUN_EVIDENCE_MISSING:
        return
    decision = current_preference_decision(db, mandate)
    result = {"status": "run_evidence_missing", "themes": [], "decision_id": (decision or {}).get("id")}
    if audit is not None:
        audit(sustainability.floor_audit_payload(result, channel), result)
    final = db.execute(text("SELECT result_status FROM recommendation_runs WHERE id = :r"), {"r": run_id}).scalar()
    raise DomainError(
        ReasonCode.SUSTAINABILITY_EVIDENCE_MISSING,
        sustainability.final_run_unevidenced_message(decision) if final == "Final"
        else sustainability.run_evidence_message(decision, channel),
        http_status=409,
        extra={"channel": channel, "run_id": run_id},
    )


# ---------------------------------------------------------------------------
# H-179 L2/L3 Vertragsschicht (Dok. 112 Kap. 4.1/7.1, Dok. 113 E-113-4/5)
# ---------------------------------------------------------------------------
#
# Ares erfindet keinen Rechtstext und keinen Owner-Wert. Der Katalog kennt nur
# SCHLUESSEL, Bezeichnungen und Platzhalter ``__OWNER_..._REQUIRED__``. Die
# Firma erfasst Inhalte versioniert (owner_content_versions); wirksam ist nur
# die juengste Version mit Vier-Augen-Freigabe (owner_content_approvals) in
# einer lueckenlosen, siegelgleichen Kette (Muster KYC-Wiedervorlage).
# Gruppen: Vertragsklauseln je Mandatstyp (V-1 inkl. A-1/D-1), Abschnitt
# Datenbearbeitung der Kundeninformation (D-1, Art. 19 DSG), W033-Restinhalte
# (E-1), Zuwendungen der Depotbank je Bank (R-1). Dazu die Gruende der
# Empfehlung (P-1, Art. 15 FIDLEG). Gelesen wird per SQL (Muster dieses
# Moduls, keine neuen Modulkanten). Ein Gate (``contract_layer_findings`` /
# ``assert_contract_layer_release_eligible``) fuer Finalisierung, Berater- und
# Vor-Ort-Signatur, Vertrags-PDF und Statusanzeige; bewusst NICHT fuer
# Publikation und Portfolio-Generierung (KW47-Kernkette).
# Schnittstelle P5: ``contract_template_binding``.

OWNER_CONTENT_GENESIS_MARKER = "GENESIS"

OWNER_CATALOG_VERSION = "ARES-OWNER-KATALOG-1"

OWNER_KIND_TEXT = "text"
OWNER_KIND_INTEGER = "integer"
OWNER_KIND_DEPOT_BANK = "depot_bank_inducement"

OWNER_STATUS_APPROVED = "freigegeben"
OWNER_STATUS_UNAPPROVED = "nicht_freigegeben"
OWNER_STATUS_MISSING = "fehlt"
OWNER_STATUS_INVALID = "kette_ungueltig"

# ---------------------------------------------------------------------------
# V-1: Mandatstypen mit Vertragsvorlage und Pflichtklauseln (Dok. 112 7.1 V-1)
# ---------------------------------------------------------------------------

CONTRACT_MANDATE_TYPES: dict[str, str] = {
    "Vermögensverwaltung": "vv",
    "Anlageberatung": "anlageberatung",
    "Finanzplanung": "finanzplanung",
}
CONTRACT_SHARED_SLUG = "gemeinsam"

# (Klauselschluessel, Bezeichnung, was der Owner liefern muss, Platzhalter).
CONTRACT_CLAUSES: tuple[tuple[str, str, str, str], ...] = (
    ("parteien_personalien", "Parteien und Personalien",
     "Wortlaut der Parteienbezeichnung (Firma, Kunde, Vertretung)", "__OWNER_VERTRAG_PARTEIEN_REQUIRED__"),
    ("leistung", "Leistung",
     "Leistungsumfang des Mandatstyps", "__OWNER_VERTRAG_LEISTUNG_REQUIRED__"),
    ("bestandteile", "Vertragsbestandteile",
     "Bestandteile (Strategiedokument, Gebührenvereinbarung, Kundeninformation)",
     "__OWNER_VERTRAG_BESTANDTEILE_REQUIRED__"),
    ("rechenschaft", "Rechenschaft",
     "Abgrenzung der Rechenschaft: wer liefert Vermögensausweis, Performance und Ex-post-Kosten "
     "(Depotbank-Auszüge), mit welcher Periodizität", "__OWNER_REPORTING_MODEL_REQUIRED__"),
    ("kommunikation_zustellung", "Kommunikation und Zustellung",
     "Kanäle, Zustellung über Portal/E-Mail inkl. Risikohinweis", "__OWNER_VERTRAG_KOMMUNIKATION_REQUIRED__"),
    ("datenbearbeitung_geheimnisentbindung", "Datenbearbeitung und Geheimnisentbindung",
     "Datenbearbeitung, Entbindung vom Geheimnis gegenüber Depotbank/Dritten",
     "__OWNER_VERTRAG_DATENBEARBEITUNG_REQUIRED__"),
    ("delegation", "Delegation",
     "Beizug Dritter/Delegation von Aufgaben", "__OWNER_VERTRAG_DELEGATION_REQUIRED__"),
    ("ausschluss_steuer_rechtsberatung", "Keine Steuer- und Rechtsberatung",
     "Abgrenzung Steuer-/Rechtsberatung", "__OWNER_VERTRAG_STEUER_RECHT_REQUIRED__"),
    ("segmentierung_kag_qualifikation", "Kundensegment und KAG-Qualifikation",
     "Kundensegmentierung (FIDLEG) und Qualifikation nach KAG", "__OWNER_VERTRAG_SEGMENTIERUNG_REQUIRED__"),
    ("meldepflicht_kunde", "Meldepflichten des Kunden",
     "Pflicht des Kunden, wesentliche Änderungen zu melden", "__OWNER_VERTRAG_MELDEPFLICHT_REQUIRED__"),
    ("wohnsitzwechsel", "Wohnsitzwechsel",
     "Folgen eines Wohnsitzwechsels", "__OWNER_VERTRAG_WOHNSITZ_REQUIRED__"),
    ("steuerkonformitaet", "Steuerkonformität",
     "Steuerkonformität des Kunden", "__OWNER_VERTRAG_STEUERKONFORMITAET_REQUIRED__"),
    ("beendigung", "Beendigung",
     "Beendigung des Auftrags (OR 404)", "__OWNER_VERTRAG_BEENDIGUNG_REQUIRED__"),
    ("recht_gerichtsstand", "Anwendbares Recht und Gerichtsstand",
     "anwendbares Recht, Gerichtsstand/Sitz (OWN-BRAND-01)", "__OWNER_VERTRAG_GERICHTSSTAND_REQUIRED__"),
)
CONTRACT_CLAUSE_KEYS: tuple[str, ...] = tuple(c[0] for c in CONTRACT_CLAUSES)
CONTRACT_CLAUSE_LABELS: dict[str, str] = {c[0]: c[1] for c in CONTRACT_CLAUSES}

# ---------------------------------------------------------------------------
# D-1: Datenbearbeitung in der Kundeninformation (DSG Art. 19 Abs. 2)
# ---------------------------------------------------------------------------

PRIVACY_SECTIONS: tuple[tuple[str, str, str, str], ...] = (
    ("verantwortlicher", "Verantwortlicher", "Identität des Verantwortlichen", "__OWNER_DSG_VERANTWORTLICHER_REQUIRED__"),
    ("kontakt", "Kontakt Datenschutz", "Kontaktdaten für Datenschutzanliegen", "__OWNER_DSG_KONTAKT_REQUIRED__"),
    ("zwecke", "Bearbeitungszwecke", "Zwecke der Bearbeitung", "__OWNER_DSG_ZWECKE_REQUIRED__"),
    ("empfaenger", "Empfänger", "Empfänger bzw. Kategorien von Empfängern", "__OWNER_DSG_EMPFAENGER_REQUIRED__"),
    ("ausland", "Bekanntgabe ins Ausland", "Staaten und Garantien bzw. «keine Bekanntgabe ins Ausland»",
     "__OWNER_DSG_AUSLAND_REQUIRED__"),
    ("rechte", "Ihre Rechte", "Rechte der betroffenen Person und deren Ausübung", "__OWNER_DSG_RECHTE_REQUIRED__"),
)
PRIVACY_KEY_PREFIX = "kundeninformation.datenschutz."

# ---------------------------------------------------------------------------
# E-1: W033-Restinhalte (Dok. 112 Kap. 4.1)
# ---------------------------------------------------------------------------

W033_DECLARATION_KEY = "w033.angaben_wahr_meldepflicht"
W033_HORIZON_ADVICE_KEY = "w033.horizont_abraten"
W033_MIN_HORIZON_KEY = "w033.mindesthorizont_jahre"
W033_DISTRIBUTION_KEY = "w033.ausschuettung_kapitalunterschreitung"
# N-927-06: Hinweis zum Basisinformationsblatt unter "abgegebene Informationen"
# im Protokoll (P-1) -- nur als Owner-Text, Ares formuliert ihn nicht.
PROTOCOL_BIB_KEY = "protokoll.basisinformationsblatt"

# ---------------------------------------------------------------------------
# R-1: Zuwendungen der Depotbank (Bank-Ebene)
# ---------------------------------------------------------------------------

DEPOT_BANK_KEY_PREFIX = "depotbank_zuwendung."
DEPOT_BANK_STATUSES = ("keine", "satz", "verzicht")
DEPOT_BANK_PLACEHOLDER = "__OWNER_DEPOT_BANK_INDUCEMENT_REQUIRED__"


@_dataclass(frozen=True)
class OwnerCatalogEntry:
    key: str
    group: str
    label: str
    kind: str
    placeholder: str
    owner_input: str
    visible_in: str
    required: bool = True


def contract_clause_key(type_slug: str, clause: str) -> str:
    return f"vertrag.{type_slug}.{clause}"


def owner_content_catalog() -> tuple[OwnerCatalogEntry, ...]:
    """Alle festen Schluessel (ohne Bank-Schluessel, die je Bank entstehen)."""
    entries: list[OwnerCatalogEntry] = []
    for slug in (CONTRACT_SHARED_SLUG, *CONTRACT_MANDATE_TYPES.values()):
        for clause, label, owner_input, placeholder in CONTRACT_CLAUSES:
            entries.append(OwnerCatalogEntry(
                key=contract_clause_key(slug, clause), group="vertrag",
                label=f"Vertrag ({_contract_type_label(slug)}): {label}", kind=OWNER_KIND_TEXT,
                placeholder=placeholder, owner_input=owner_input,
                visible_in=(f"Beratungsvertrag (PDF), Abschnitt «Vertragsbestimmungen», Klausel «{label}» – "
                            + (f"nur Mandatstyp {_contract_type_label(slug)}" if slug != CONTRACT_SHARED_SLUG
                               else "alle Mandatstypen ohne eigenen Text") + "; Prüfwert der Vertragsvorlage"),
                # Je Typ genuegt der typspezifische ODER der gemeinsame Text.
                required=False,
            ))
    for section, label, owner_input, placeholder in PRIVACY_SECTIONS:
        entries.append(OwnerCatalogEntry(
            key=PRIVACY_KEY_PREFIX + section, group="datenschutz",
            label=f"Kundeninformation – Datenbearbeitung: {label}", kind=OWNER_KIND_TEXT,
            placeholder=placeholder, owner_input=owner_input,
            visible_in=f"Kundeninformation (PDF), Abschnitt «Datenbearbeitung», Zeile «{label}»",
        ))
    entries.extend((
        OwnerCatalogEntry(
            key=W033_DECLARATION_KEY, group="w033",
            label="Erklärung: Angaben wahr, wesentliche Änderungen werden gemeldet", kind=OWNER_KIND_TEXT,
            placeholder="__OWNER_W033_ANGABEN_WAHR_REQUIRED__",
            owner_input="Wortlaut der Kundenerklärung",
            visible_in="Risikoprofil (PDF), Abschnitt «Erklärung des Kunden»; Kundenbestätigung unter «Mandat prüfen»",
        ),
        OwnerCatalogEntry(
            key=W033_HORIZON_ADVICE_KEY, group="w033",
            label="Abraten bei kurzem Anlagehorizont", kind=OWNER_KIND_TEXT,
            placeholder="__OWNER_W033_HORIZONT_ABRATEN_REQUIRED__",
            owner_input="Wortlaut des Abraten-Hinweises und der Kundenbestätigung",
            visible_in=("Risikoprofil (PDF), Abschnitt «Hinweis zum Anlagehorizont» (nur bei Horizont unter dem "
                        "Mindestanlagehorizont); Kundenbestätigung unter «Mandat prüfen»"),
        ),
        OwnerCatalogEntry(
            key=W033_MIN_HORIZON_KEY, group="w033",
            label="Mindestanlagehorizont in Jahren (Owner/IC)", kind=OWNER_KIND_INTEGER,
            placeholder="__OWNER_MIN_HORIZON_YEARS_REQUIRED__",
            owner_input="ganze Zahl Jahre (OWN-IC-05/06)",
            visible_in=("kein eigener Text: Grenze für den Abraten-Hinweis im Risikoprofil (PDF), Titel «Hinweis zum "
                        "Anlagehorizont (unter … Jahren)», und Sperre bei Finalisierung/Signatur"),
        ),
        OwnerCatalogEntry(
            key=W033_DISTRIBUTION_KEY, group="w033",
            label="Hinweis Ausschüttung bei Kapitalunterschreitung", kind=OWNER_KIND_TEXT,
            placeholder="__OWNER_W033_AUSSCHUETTUNG_REQUIRED__",
            owner_input="Wortlaut (nur nötig, wenn ausschüttende Lösungen im Universum sind)",
            visible_in="Risikoprofil (PDF), Abschnitt «Ausschüttungen» (nur wenn freigegeben)",
            required=False,
        ),
        OwnerCatalogEntry(
            key=PROTOCOL_BIB_KEY, group="protokoll",
            label="Protokoll: Hinweis zum Basisinformationsblatt (BIB)", kind=OWNER_KIND_TEXT,
            placeholder="__OWNER_PROTOKOLL_BIB_HINWEIS_REQUIRED__",
            owner_input="Wortlaut des BIB-Hinweises unter «abgegebene Informationen»",
            visible_in=("Beratungsprotokoll (PDF), Abschnitt «Abgegebene Informationen» "
                        "(nur Anlageberatung und nur wenn freigegeben)"),
            required=False,
        ),
    ))
    return tuple(entries)


def _contract_type_label(slug: str) -> str:
    if slug == CONTRACT_SHARED_SLUG:
        return "alle Mandatstypen"
    for label, value in CONTRACT_MANDATE_TYPES.items():
        if value == slug:
            return label
    return slug


def depot_bank_slug(name: Any) -> str:
    """Stabiler Schluesselteil einer Depotbank (klein, ASCII, Bindestriche)."""
    raw = str(name or "").strip().lower()
    raw = raw.replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("ß", "ss")
    raw = _unicodedata.normalize("NFKD", raw).encode("ascii", "ignore").decode("ascii")
    return _re.sub(r"[^a-z0-9]+", "-", raw).strip("-")


def depot_bank_key(name: Any) -> Optional[str]:
    slug = depot_bank_slug(name)
    return DEPOT_BANK_KEY_PREFIX + slug if slug else None


def owner_catalog_entry(key: str) -> Optional[OwnerCatalogEntry]:
    for entry in owner_content_catalog():
        if entry.key == key:
            return entry
    if key.startswith(DEPOT_BANK_KEY_PREFIX) and depot_bank_slug(key[len(DEPOT_BANK_KEY_PREFIX):]) == key[
        len(DEPOT_BANK_KEY_PREFIX):
    ] and key != DEPOT_BANK_KEY_PREFIX:
        return OwnerCatalogEntry(
            key=key, group="depotbank", label=f"Zuwendungen der Depotbank ({key[len(DEPOT_BANK_KEY_PREFIX):]})",
            kind=OWNER_KIND_DEPOT_BANK, placeholder=DEPOT_BANK_PLACEHOLDER,
            owner_input="keine | Satz + Basis | Verzicht mit Bandbreite; Beleg, Gültigkeit",
            visible_in=("Kundeninformation (PDF), Abschnitt «Kosten»; Kostenausweis (PDF), Abschnitt «Zuwendungen "
                        "der Depotbank»; Sperre bei Finalisierung/Signatur"),
        )
    return None


class OwnerContentInvalid(ValueError):
    """Inhalt passt nicht zum Katalog (Router: 422 mit ``code``)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _owner_iso_day(value: Any, field: str) -> str:
    try:
        return date.fromisoformat(str(value)[:10]).isoformat()
    except (TypeError, ValueError) as exc:
        raise OwnerContentInvalid("OWNER_CONTENT_VALUE_INVALID", f"{field}: Datum JJJJ-MM-TT erwartet.") from exc


def _owner_non_negative_int(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise OwnerContentInvalid("OWNER_CONTENT_VALUE_INVALID", f"{field}: ganze Zahl ≥ 0 erwartet.")
    return value


def normalize_owner_payload(entry: OwnerCatalogEntry, body_text: Any, value: Any) -> tuple[Optional[str], Optional[str]]:
    """(body_text, value_json) fuer die Speicherung; wirft OwnerContentInvalid."""
    if entry.kind == OWNER_KIND_TEXT:
        text = str(body_text or "").strip()
        if not text:
            raise OwnerContentInvalid("OWNER_CONTENT_VALUE_INVALID", "Der Text der Firma fehlt.")
        if "__OWNER_" in text:
            raise OwnerContentInvalid(
                "OWNER_CONTENT_VALUE_INVALID", "Der Text enthält noch einen Platzhalter.",
            )
        return text, None
    if entry.kind == OWNER_KIND_INTEGER:
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise OwnerContentInvalid("OWNER_CONTENT_VALUE_INVALID", "Erwartet wird eine ganze Zahl > 0.")
        return None, json.dumps({"value": value}, sort_keys=True)
    if not isinstance(value, dict):
        raise OwnerContentInvalid("OWNER_CONTENT_VALUE_INVALID", "Erwartet wird ein strukturierter Wert.")
    status = str(value.get("status") or "")
    if status not in DEPOT_BANK_STATUSES:
        raise OwnerContentInvalid(
            "OWNER_CONTENT_VALUE_INVALID", "status muss «keine», «satz» oder «verzicht» sein.",
        )
    bank = str(value.get("depot_bank") or "").strip()
    evidence = str(value.get("evidence_reference") or "").strip()
    if not bank:
        raise OwnerContentInvalid("OWNER_CONTENT_VALUE_INVALID", "Name der Depotbank fehlt.")
    if depot_bank_key(bank) != entry.key:
        raise OwnerContentInvalid("OWNER_CONTENT_VALUE_INVALID", "Depotbank passt nicht zum Schlüssel.")
    if not evidence:
        raise OwnerContentInvalid("OWNER_CONTENT_VALUE_INVALID", "Beleg (Dokument-Referenz) fehlt.")
    out: dict[str, Any] = {
        "depot_bank": bank, "status": status, "evidence_reference": evidence,
        "valid_from": _owner_iso_day(value.get("valid_from"), "valid_from"),
        "valid_until": _owner_iso_day(value["valid_until"], "valid_until") if value.get("valid_until") else None,
        "rate_bps": None, "basis": None, "range_min_bps": None, "range_max_bps": None,
    }
    if out["valid_until"] and out["valid_until"] < out["valid_from"]:
        raise OwnerContentInvalid("OWNER_CONTENT_VALUE_INVALID", "Gültigkeitsende liegt vor dem Beginn.")
    if status == "satz":
        out["rate_bps"] = _owner_non_negative_int(value.get("rate_bps"), "rate_bps")
        out["basis"] = str(value.get("basis") or "").strip()
        if not out["basis"]:
            raise OwnerContentInvalid("OWNER_CONTENT_VALUE_INVALID", "Bemessungsbasis des Satzes fehlt.")
    elif status == "verzicht":
        low = _owner_non_negative_int(value.get("range_min_bps"), "range_min_bps")
        high = _owner_non_negative_int(value.get("range_max_bps"), "range_max_bps")
        if low > high:
            raise OwnerContentInvalid("OWNER_CONTENT_VALUE_INVALID", "Bandbreite: Minimum über Maximum.")
        out["range_min_bps"], out["range_max_bps"] = low, high
    return None, json.dumps(out, sort_keys=True, ensure_ascii=False)


# ---------------------------------------------------------------------------
# Aufloesung (gelesen per SQL wie die uebrigen Freigabe-Gates)
# ---------------------------------------------------------------------------


def _owner_rows(db: Session, sql: str, params: dict) -> list[dict]:
    return [dict(r) for r in db.execute(_sql_text(sql), params).mappings().all()]


def owner_content_chain(db: Session, tenant_id: str, key: str) -> tuple[dict[str, dict], list[dict]]:
    versions = _owner_rows(
        db, "SELECT * FROM owner_content_versions WHERE tenant_id = :tid AND content_key = :key",
        {"tid": str(tenant_id), "key": key},
    )
    approvals = _owner_rows(
        db, "SELECT * FROM owner_content_approvals WHERE tenant_id = :tid AND content_key = :key",
        {"tid": str(tenant_id), "key": key},
    )
    return {str(v["id"]): v for v in versions}, approvals


OWNER_MAILBOX_DIGEST_KIND = "owner_content_mailbox_identity"


def owner_mailbox_digest(approval_id: Any, email: Any) -> str:
    """N-927S-01: Postfach-Identitaet (``normalize_email_identity``, hier
    ``_email_identity`` -- gleiche Regel, Test) als zeilengebundener Pruefwert.
    Gebunden an die Freigabe-ID: in der Zeile vergleichbar (Freigeber gegen
    Erfasser), ueber Zeilen nicht verknuepfbar und kein Klartext in einer
    append-only Tabelle (Inventar: Akteur nur als Benutzer-ID). Leere E-Mail
    -> "" (dann kein Postfach-Vergleich, wie beim Schreiben ``same_person``)."""
    identity = _email_identity(email)
    if not identity:
        return ""
    return evidence_hash(
        {"kind": OWNER_MAILBOX_DIGEST_KIND, "approval_id": str(approval_id), "identity": identity},
        scheme=SCHEME_V1,
    )


def owner_approval_frozen_identities(db: Session, approval_id: Any, approver_id: Any, creator_id: Any) -> dict:
    """Beim FREIGEBEN einzufrierende Postfach-Identitaeten (N-927S-01)."""
    rows = {
        str(r["id"]): r["email"] for r in db.execute(
            _sql_text("SELECT id, email FROM users WHERE id IN (:a, :b)"),
            {"a": str(approver_id or ""), "b": str(creator_id or "")},
        ).mappings().all()
    }
    return {
        "approver_mailbox_digest": owner_mailbox_digest(approval_id, rows.get(str(approver_id or ""))),
        "creator_mailbox_digest": owner_mailbox_digest(approval_id, rows.get(str(creator_id or ""))),
    }


def owner_content_approver_valid(db: Session, approval: dict, version: dict, tenant_id: str) -> bool:
    """N-927-02 / N-927R-01 / N-927S-01: die zweite Person beim LESEN.

    Rolle, Bereitschaft und die Postfach-Identitaeten von Freigeber und
    Erfasser gelten so, wie sie beim Freigeben gesiegelt in der Freigabezeile
    eingefroren wurden (``approver_role``, ``approver_ready``,
    ``approver_mailbox_digest``, ``creator_mailbox_digest``). Ein spaeterer
    Rollenwechsel, eine Deaktivierung oder eine E-Mail-Aenderung aendert
    nichts (kein Kippschalter). Fehlt ein eingefrorener Wert (NULL), ist das
    Glied unwirksam. Live geprueft werden nur: nicht dieselbe Benutzer-ID,
    dieselbe Firma (NULL = Standard-Mandant) und ein auditierter Widerruf
    wegen Kompromittierung ab dessen Zeitpunkt."""
    approver_id = str(approval.get("approved_by") or "")
    creator_id = str(version.get("created_by") or "")
    if not approver_id or approver_id == creator_id:
        return False
    role = approval.get("approver_role")
    ready = approval.get("approver_ready")
    approver_mail = approval.get("approver_mailbox_digest")
    creator_mail = approval.get("creator_mailbox_digest")
    if role is None or ready is None or approver_mail is None or creator_mail is None:
        return False
    if str(role) not in KYC_APPROVER_ROLES:
        return False
    if str(role) == "compliance_reviewer" and int(ready) != 1:
        return False
    if approver_mail and approver_mail == creator_mail:
        return False
    approver = db.execute(
        _sql_text("SELECT id, tenant_id, compromised_since FROM users WHERE id = :a"), {"a": approver_id},
    ).mappings().first()
    if approver is None:
        return False
    approved_at = str(approval.get("approved_at") or "")
    if approver["compromised_since"] and approved_at >= str(approver["compromised_since"]):
        return False
    approver_tenant = str(approver["tenant_id"]) if approver["tenant_id"] else _DEFAULT_TENANT_ID
    return approver_tenant == str(tenant_id)


def resolve_owner_content(db: Session, tenant_id: Optional[str], key: str) -> dict:
    """Wirksame Version eines Schluessels fuer eine Firma.

    ``status``: freigegeben | nicht_freigegeben | fehlt | kette_ungueltig
    (Fehler der STRUKTUR: Siegel, Luecke, doppelter Vorgaenger, fremde/
    abweichende Version, Versionsfolge -> nie wirksam, keine Freigabe).

    N-927S-01: wirksam kann NUR der Kettenkopf sein (letzte Freigabe der
    hoechsten freigegebenen Version). Ist der Kopf wegen eines Mangels der
    PERSON unwirksam (Firma, Kompromittierung ab Widerruf, eingefrorene Rolle/
    Bereitschaft/Postfach-Identitaet), gilt ``nicht_freigegeben`` -- nie ein
    Rueckfall auf ein aelteres Glied (sonst koennte ein einzelner Admin eine
    ueberholte Fassung wieder wirksam machen). Wiederherstellen geht nur mit
    einer neuen Version und einer neuen gueltigen Freigabe: sie haengt am Kopf
    an (``chain_head``, auch an einem entwerteten; Kette lueckenlos, N-927R-01).
    ``head_revoked`` = Kopf vorhanden, aber unwirksam."""
    result: dict[str, Any] = {"key": key, "status": OWNER_STATUS_MISSING, "version": None, "approval": None,
                              "chain_head": None, "invalid_approvals": 0, "head_revoked": False}
    if not tenant_id:
        return result
    versions, approvals = owner_content_chain(db, tenant_id, key)
    if not versions:
        return result
    by_predecessor: dict[str, dict] = {}
    for approval in approvals:
        pred = str(approval["predecessor_approval_id"])
        if pred in by_predecessor:
            result["status"] = OWNER_STATUS_INVALID
            return result
        by_predecessor[pred] = approval
    head = None
    head_valid = False
    cursor = OWNER_CONTENT_GENESIS_MARKER
    seen = 0
    last_version = 0
    while cursor in by_predecessor:
        approval = by_predecessor[cursor]
        version = versions.get(str(approval["content_row_id"]))
        if (
            version is None
            or row_seal(approval, "approval_hash") != approval["approval_hash"]
            or row_seal(version, "content_hash") != version["content_hash"]
            or approval["content_hash"] != version["content_hash"]
            or int(version["version"]) <= last_version
        ):
            result["status"] = OWNER_STATUS_INVALID
            return result
        last_version = int(version["version"])
        head = (version, approval)
        head_valid = owner_content_approver_valid(db, approval, version, tenant_id)
        if not head_valid:
            result["invalid_approvals"] += 1
        cursor = str(approval["id"])
        seen += 1
    if seen != len(approvals):
        result["status"] = OWNER_STATUS_INVALID
        return result
    result["chain_head"] = {"approval": head[1], "version": head[0]} if head else None
    if head is not None and head_valid:
        result.update(status=OWNER_STATUS_APPROVED, version=head[0], approval=head[1])
    else:
        result["status"] = OWNER_STATUS_UNAPPROVED
        result["head_revoked"] = head is not None
    newer = [v for v in versions.values() if int(v["version"]) > last_version]
    if newer:
        result["latest_draft"] = max(newer, key=lambda v: int(v["version"]))
    return result


def approved_text(resolution: dict) -> Optional[str]:
    if resolution.get("status") != OWNER_STATUS_APPROVED:
        return None
    return str(resolution["version"].get("body_text") or "") or None


def approved_value(resolution: dict) -> Any:
    if resolution.get("status") != OWNER_STATUS_APPROVED:
        return None
    raw = resolution["version"].get("value_json")
    try:
        parsed = json.loads(raw) if raw else None
    except (TypeError, ValueError):
        return None
    return parsed


def binding_of(resolution: dict) -> dict:
    """Kompakte, hashbare Bindung einer aufgeloesten Version."""
    version = resolution.get("version") or {}
    approval = resolution.get("approval") or {}
    return {
        "key": resolution.get("key"),
        "content_row_id": version.get("id"),
        "version": version.get("version"),
        "content_hash": version.get("content_hash"),
        "approval_id": approval.get("id"),
        "approval_hash": approval.get("approval_hash"),
    }


CONTRACT_DOCUMENT_TYPE = "Beratungsvertrag"
CONTRACT_BINDING_KIND = "contract_template"
# Mandatstypen mit Eignungspruefung (W033).
SUITABILITY_MANDATE_TYPES = ("Vermögensverwaltung", "Anlageberatung")
# Ohne erfasste Depotbank fehlt die Zuwendungsangabe nur bei der Vermoegens-
# verwaltung (Verwaltungsvollmacht der Depotbank mit Zuwendungsklausel, Dok. 112
# Kap. 3.2/5). Ist eine Depotbank erfasst, ist die Angabe fuer jeden Typ Pflicht.
DEPOT_BANK_REQUIRED_MANDATE_TYPES = ("Vermögensverwaltung",)
# P-1: Gruende der Empfehlung sind fuer die Anlageberatung Pflicht (Dok. 112 7.1).
RATIONALE_MANDATE_TYPES = ("Anlageberatung",)

_ADMIN_ACTION = (
    "Firmen-Admin: unter Administration > Compliance > Vertragsschicht den Text "
    "bzw. Wert der Firma erfassen; eine zweite Person gibt ihn frei."
)


# ---------------------------------------------------------------------------
# V-1: Vertragsvorlage je Mandatstyp
# ---------------------------------------------------------------------------


def contract_template_state(db: Session, mandate: Any) -> dict:
    """Klauseln der Vertragsvorlage des Mandatstyps mit Status und Text.

    ``template_hash`` nur, wenn jede Pflichtklausel einen freigegebenen Text
    hat (typspezifisch vor gemeinsam)."""
    mandate_type = str(getattr(mandate, "mandate_type", "") or "")
    slug = CONTRACT_MANDATE_TYPES.get(mandate_type)
    tenant_id = mandate_tenant_id(db, mandate)
    state: dict[str, Any] = {
        "catalog_version": OWNER_CATALOG_VERSION, "mandate_type": mandate_type, "supported": slug is not None,
        "tenant_id": tenant_id, "clauses": [], "missing": [], "invalid": [], "template_hash": None,
    }
    if slug is None:
        return state
    for clause in CONTRACT_CLAUSE_KEYS:
        specific = resolve_owner_content(db, tenant_id, contract_clause_key(slug, clause))
        chosen = specific
        # N-927S-01: ein typspezifischer Schluessel mit entwertetem Kopf faellt
        # NICHT auf den gemeinsamen Text zurueck (Sperre statt Rueckfall).
        if specific["status"] != OWNER_STATUS_APPROVED and not specific.get("head_revoked"):
            shared = resolve_owner_content(
                db, tenant_id, contract_clause_key(CONTRACT_SHARED_SLUG, clause),
            )
            if shared["status"] == OWNER_STATUS_APPROVED or specific["status"] == OWNER_STATUS_MISSING:
                chosen = shared
        entry = {
            "clause": clause, "label": CONTRACT_CLAUSE_LABELS[clause], "status": chosen["status"],
            "key": chosen["key"], "text": approved_text(chosen),
            "binding": binding_of(chosen) if chosen["status"] == OWNER_STATUS_APPROVED else None,
            "placeholder": next(c[3] for c in CONTRACT_CLAUSES if c[0] == clause),
        }
        state["clauses"].append(entry)
        if chosen["status"] == OWNER_STATUS_INVALID or specific["status"] == OWNER_STATUS_INVALID:
            state["invalid"].append(clause)
        elif chosen["status"] != OWNER_STATUS_APPROVED:
            state["missing"].append(clause)
    if not state["missing"] and not state["invalid"]:
        state["template_hash"] = evidence_hash({
            "kind": CONTRACT_BINDING_KIND,
            "catalog_version": OWNER_CATALOG_VERSION,
            "mandate_type": mandate_type,
            "tenant_id": tenant_id,
            "clauses": [{"clause": c["clause"], **c["binding"]} for c in state["clauses"]],
        }, scheme=SCHEME_V1)
    return state


def contract_template_binding(db: Session, mandate: Any) -> Optional[dict]:
    """P5-Schnittstelle: Bindung der wirksamen Vertragsvorlage oder ``None``
    (nicht freigegeben -> P5 darf nicht siegeln, das Gate sperrt ohnehin)."""
    state = contract_template_state(db, mandate)
    if not state["template_hash"]:
        return None
    return {
        "kind": CONTRACT_BINDING_KIND,
        "catalog_version": state["catalog_version"],
        "mandate_type": state["mandate_type"],
        "template_hash": state["template_hash"],
        "clauses": [{"clause": c["clause"], **c["binding"]} for c in state["clauses"]],
    }


def _template_findings(state: dict) -> list[dict]:
    if not state["supported"]:
        return [_finding(
            ReasonCode.CONTRACT_TEMPLATE_UNAPPROVED,
            f"Für den Mandatstyp «{state['mandate_type'] or 'unbekannt'}» ist keine "
            "Vertragsvorlage vorgesehen.",
            "Owner/Compliance: Mandatstyp prüfen; Ares bildet Vertragsvorlagen nur für "
            "Vermögensverwaltung, Anlageberatung und Finanzplanung ab.",
            "tenant",
        )]
    labels_invalid = [CONTRACT_CLAUSE_LABELS[c] for c in state["invalid"]]
    labels_missing = [CONTRACT_CLAUSE_LABELS[c] for c in state["missing"]]
    if labels_invalid or len(labels_missing) == len(CONTRACT_CLAUSE_KEYS):
        return [_finding(
            ReasonCode.CONTRACT_TEMPLATE_UNAPPROVED,
            f"Die Vertragsvorlage für «{state['mandate_type']}» ist nicht freigegeben"
            + (f" (Freigabekette ungültig: {', '.join(labels_invalid)})." if labels_invalid else "."),
            _ADMIN_ACTION, "tenant",
            missing_clauses=state["missing"], invalid_clauses=state["invalid"],
        )]
    if labels_missing:
        return [_finding(
            ReasonCode.CONTRACT_TEMPLATE_CLAUSE_MISSING,
            f"In der Vertragsvorlage für «{state['mandate_type']}» fehlen freigegebene "
            "Pflichtklauseln: " + ", ".join(labels_missing) + ".",
            _ADMIN_ACTION, "tenant", missing_clauses=state["missing"],
        )]
    return []


def contract_document_place(content_json: Any) -> str:
    try:
        parsed = json.loads(content_json) if content_json else {}
    except (TypeError, ValueError):
        parsed = {}
    if not isinstance(parsed, dict):
        return ""
    return str(parsed.get("ort_unterzeichnung") or parsed.get("ort") or parsed.get("place") or "").strip()


def contract_document_binding(content_json: Any) -> Optional[str]:
    try:
        parsed = json.loads(content_json) if content_json else {}
    except (TypeError, ValueError):
        return None
    if not isinstance(parsed, dict):
        return None
    binding = parsed.get("contract_template")
    return str(binding.get("template_hash")) if isinstance(binding, dict) and binding.get("template_hash") else None


def _contract_document_findings(state: dict, document: Any) -> list[dict]:
    findings: list[dict] = []
    if not contract_document_place(getattr(document, "content_json", None)):
        findings.append(_finding(
            ReasonCode.CONTRACT_PLACE_MISSING,
            "Im Vertrag fehlt der Ort der Unterzeichnung (Pflichtfeld, kein Vorgabewert).",
            "Berater: Ort der Unterzeichnung im Vertrag erfassen und das Vertrags-PDF neu erstellen.",
            "document", document_id=getattr(document, "id", None),
        ))
    # pk69g (A1182d P2-2): ein Vertrag, der fuer einen anderen Mandatstyp
    # erfasst wurde, ist nach einem Wechsel des Mandatstyps ein Entwurf (und
    # eine solche Archivfassung nicht signierbar).
    try:
        stored_content = json.loads(getattr(document, "content_json", None) or "{}")
    except (TypeError, ValueError):
        stored_content = {}
    stored = stored_contract_mandate_type(stored_content, getattr(document, "title", None))
    current = contract_mandate_type_key(state["mandate_type"])
    if stored is not None and stored != current:
        findings.append(_finding(
            ReasonCode.CONTRACT_MANDATE_TYPE_MISMATCH,
            CONTRACT_MANDATE_TYPE_MISMATCH_TEXT.format(stored=stored, current=state["mandate_type"] or "unbekannt"),
            "Berater: Vertrag in der Vertragsmaske für den aktuellen Mandatstyp neu erfassen.",
            "document", document_id=getattr(document, "id", None),
            document_mandate_type=stored, current_mandate_type=state["mandate_type"],
        ))
    bound = contract_document_binding(getattr(document, "content_json", None))
    # Die Vorlagenbindung traegt erst die Archivfassung; ein Formularvertrag
    # erhaelt die aktuelle Vorlage beim Rendern.
    if state["template_hash"] and getattr(document, "pdf_base64", None) and bound != state["template_hash"]:
        findings.append(_finding(
            ReasonCode.CONTRACT_TEMPLATE_OUTDATED,
            "Der Vertrag beruht nicht auf der aktuell freigegebenen Vertragsvorlage.",
            "Berater: Vertrags-PDF neu erstellen; der neue Vertrag trägt die aktuelle Vorlage.",
            "document", document_id=getattr(document, "id", None),
            document_template_hash=bound, current_template_hash=state["template_hash"],
        ))
    return findings


# ---------------------------------------------------------------------------
# D-1: Datenbearbeitung in der Kundeninformation (DSG Art. 19)
# ---------------------------------------------------------------------------


def privacy_section_state(db: Session, tenant_id: Optional[str]) -> dict:
    lines: list[tuple[str, str]] = []
    missing: list[str] = []
    bindings: list[dict] = []
    for section, label, _input, _placeholder in PRIVACY_SECTIONS:
        resolution = resolve_owner_content(db, tenant_id, PRIVACY_KEY_PREFIX + section)
        text = approved_text(resolution)
        if text is None:
            missing.append(section)
            continue
        lines.append((label, text))
        bindings.append(binding_of(resolution))
    return {
        "lines": tuple(lines), "missing": missing,
        "hash": evidence_hash({"privacy": bindings}, scheme=SCHEME_V1) if not missing else None,
    }


def _privacy_findings(state: dict) -> list[dict]:
    if not state["missing"]:
        return []
    labels = [label for key, label, _i, _p in PRIVACY_SECTIONS if key in state["missing"]]
    return [_finding(
        ReasonCode.CLIENT_INFORMATION_PRIVACY_MISSING,
        "Der Abschnitt Datenbearbeitung der Kundeninformation (Art. 19 DSG) ist nicht "
        "vollständig freigegeben: " + ", ".join(labels) + ".",
        _ADMIN_ACTION, "tenant", missing_sections=state["missing"],
    )]


# ---------------------------------------------------------------------------
# R-1: Zuwendungen der Depotbank
# ---------------------------------------------------------------------------


def depot_bank_inducement_state(db: Session, mandate: Any, today: Optional[str] = None) -> dict:
    """Wirksame Angabe zur Depotbank des Mandats: ``status`` ok | no_bank |
    missing | expired | not_yet_valid; ``line`` = Klartext fuer Kundendokumente."""
    today = today or _today()
    bank = str(getattr(mandate, "depot_bank", "") or "").strip()
    key = depot_bank_key(bank)
    result: dict[str, Any] = {"depot_bank": bank or None, "key": key, "status": "no_bank",
                              "value": None, "binding": None}
    if not key:
        return result
    resolution = resolve_owner_content(db, mandate_tenant_id(db, mandate), key)
    value = approved_value(resolution)
    if not isinstance(value, dict):
        result["status"] = "missing"
        return result
    result.update(value=value, binding=binding_of(resolution))
    if str(value.get("valid_from") or "") > today:
        result["status"] = "not_yet_valid"
        return result
    if value.get("valid_until") and str(value["valid_until"]) < today:
        result["status"] = "expired"
        return result
    result["status"] = "ok"
    return result


def _depot_bank_findings(state: dict, mandate_type: str) -> list[dict]:
    status = state["status"]
    if status == "ok":
        return []
    if status == "no_bank":
        if mandate_type not in DEPOT_BANK_REQUIRED_MANDATE_TYPES:
            return []
        return [_finding(
            ReasonCode.DEPOT_BANK_INDUCEMENT_MISSING,
            "Für das Mandat ist keine Depotbank erfasst; die Angabe zu Zuwendungen der "
            "Depotbank fehlt deshalb.",
            "Berater: Depotbank im Mandat erfassen; Firmen-Admin: Zuwendungen dieser "
            "Depotbank erfassen und freigeben lassen.",
            "mandate",
        )]
    if status == "missing":
        return [_finding(
            ReasonCode.DEPOT_BANK_INDUCEMENT_MISSING,
            f"Zu Zuwendungen der Depotbank «{state['depot_bank']}» liegt keine freigegebene "
            "Angabe der Firma vor (keine / Satz und Basis / Verzicht mit Bandbreite).",
            _ADMIN_ACTION, "tenant", depot_bank=state["depot_bank"], content_key=state["key"],
        )]
    return [_finding(
        ReasonCode.DEPOT_BANK_INDUCEMENT_EXPIRED,
        f"Die freigegebene Angabe zu Zuwendungen der Depotbank «{state['depot_bank']}» ist "
        + ("abgelaufen." if status == "expired" else "noch nicht gültig."),
        _ADMIN_ACTION, "tenant", depot_bank=state["depot_bank"], content_key=state["key"],
    )]


# ---------------------------------------------------------------------------
# P-1: Gruende der Empfehlung (Art. 15 FIDLEG)
# ---------------------------------------------------------------------------


# L2b (H-190, DSG): Beduerfnisse und Gruende liegen versiegelt in der
# append-only Zeile (services/pii_vault.py, Muster SEALED_FREE_TEXT /
# CRYPTO_SHRED). Das Zeilensiegel ``rationale_hash`` bindet den Umschlag und
# wird beim Lesen nachgerechnet. Nach einer DSG-Loeschung (Schluessel
# vernichtet) bleibt es gueltig: die Zeile ist «gelöscht (DSG)», nicht
# manipuliert. Nur ein nicht passendes Siegel heisst «verändert».
ADVICE_RATIONALE_TEXT_COLUMNS = ("client_needs", "recommendation_reasons")
ADVICE_RATIONALE_OK = "ok"
ADVICE_RATIONALE_ERASED = "geloescht_dsg"
ADVICE_RATIONALE_TAMPERED = "veraendert"
ADVICE_RATIONALE_ERASED_TEXT = "Gelöscht (DSG)."


class AdviceRationaleSealError(RuntimeError):
    """Versiegeln nicht moeglich (kein Kunde oder Kunde nach DSG geloescht)."""


def seal_advice_rationale_texts(db: Session, client_id: Optional[str], needs: str, reasons: str) -> tuple[str, str]:
    """Beide Freitexte versiegelt; fail-closed ``AdviceRationaleSealError``."""
    from services.risk_profile_signoff import PiiVaultError, seal_protocol_text

    try:
        return seal_protocol_text(db, client_id, needs), seal_protocol_text(db, client_id, reasons)
    except PiiVaultError as exc:
        raise AdviceRationaleSealError(str(exc)) from exc


def advice_rationale_view(db: Session, row: dict) -> dict:
    """Gelesene Zeile -> Anzeigeform: Klartext (oder None nach Loeschung),
    ``integrity_verified`` (Siegel passt) und ``state``."""
    from services.risk_profile_signoff import reveal_protocol_text

    view = dict(row)
    view["integrity_verified"] = row_seal(row, "rationale_hash") == row.get("rationale_hash")
    statuses = []
    for column in ADVICE_RATIONALE_TEXT_COLUMNS:
        # L2c (N-936-04/-05): Schluessel muss zum Kunden der Zeile gehoeren,
        # «gelöscht» nur mit belegter Loeschung -- sonst «verändert».
        plain, status = reveal_protocol_text(db, row.get(column), str(row.get("client_id") or ""))
        view[column] = plain
        statuses.append(status)
    if not view["integrity_verified"] or "unlesbar" in statuses:
        view["state"] = ADVICE_RATIONALE_TAMPERED
        view["integrity_verified"] = False
    elif "geloescht" in statuses:
        view["state"] = ADVICE_RATIONALE_ERASED
    else:
        view["state"] = ADVICE_RATIONALE_OK
    view["sealed"] = all(str(row.get(c) or "").startswith("pii-sealed:") for c in ADVICE_RATIONALE_TEXT_COLUMNS)
    return view


def latest_advice_rationale(db: Session, mandate_id: str, run_id: Optional[str]) -> Optional[dict]:
    if not run_id:
        return None
    row = db.execute(_sql_text(
        "SELECT * FROM advice_rationales WHERE mandate_id = :mid AND recommendation_run_id = :rid "
        "ORDER BY recorded_at DESC, id DESC LIMIT 1"
    ), {"mid": str(mandate_id), "rid": str(run_id)}).mappings().first()
    return advice_rationale_view(db, dict(row)) if row is not None else None


def _rationale_findings(db: Session, mandate: Any, run_id: Optional[str]) -> list[dict]:
    if str(getattr(mandate, "mandate_type", "") or "") not in RATIONALE_MANDATE_TYPES or not run_id:
        return []
    row = latest_advice_rationale(db, str(mandate.id), run_id)
    if row and row["state"] == ADVICE_RATIONALE_ERASED:
        # erfasst und nach DSG geloescht: kein Fehlen, keine Manipulation.
        return []
    if row and row["state"] == ADVICE_RATIONALE_TAMPERED:
        return [_finding(
            ReasonCode.ADVICE_RATIONALE_MISSING,
            "Die Prüfsumme der erfassten Kundenbedürfnisse und Gründe der Empfehlung passt "
            "nicht zum Inhalt (nach dem Speichern verändert oder beschädigt).",
            "Berater: Bedürfnisse und Gründe der Empfehlung neu erfassen.",
            "mandate", recommendation_run_id=str(run_id), integrity_verified=False,
        )]
    if row and str(row.get("client_needs") or "").strip() and str(row.get("recommendation_reasons") or "").strip():
        return []
    return [_finding(
        ReasonCode.ADVICE_RATIONALE_MISSING,
        "Für diese Empfehlung sind die Kundenbedürfnisse und die Gründe der Empfehlung "
        "nicht dokumentiert (Art. 15 FIDLEG).",
        "Berater: Bedürfnisse und Gründe der Empfehlung zur Empfehlung erfassen.",
        "mandate", recommendation_run_id=str(run_id),
    )]


# ---------------------------------------------------------------------------
# E-1: W033-Restinhalte
# ---------------------------------------------------------------------------


def current_risk_assessment(db: Session, mandate_id: str) -> Optional[dict]:
    row = db.execute(_sql_text(
        "SELECT id, investment_horizon_years FROM risk_assessments "
        "WHERE mandate_id = :mid AND is_current = 1 AND deleted_at IS NULL"
    ), {"mid": str(mandate_id)}).mappings().first()
    return dict(row) if row is not None else None


def w033_declarations(db: Session, mandate_id: str, assessment_id: str) -> list[dict]:
    return [dict(r) for r in db.execute(_sql_text(
        "SELECT * FROM w033_client_declarations WHERE mandate_id = :mid AND risk_assessment_id = :aid "
        "ORDER BY recorded_at"
    ), {"mid": str(mandate_id), "aid": str(assessment_id)}).mappings().all()]


def w033_state(db: Session, mandate: Any) -> dict:
    tenant_id = mandate_tenant_id(db, mandate)
    assessment = current_risk_assessment(db, str(mandate.id))
    declaration = resolve_owner_content(db, tenant_id, W033_DECLARATION_KEY)
    advice = resolve_owner_content(db, tenant_id, W033_HORIZON_ADVICE_KEY)
    minimum = resolve_owner_content(db, tenant_id, W033_MIN_HORIZON_KEY)
    distribution = resolve_owner_content(db, tenant_id, W033_DISTRIBUTION_KEY)
    min_value = approved_value(minimum)
    min_years = int(min_value["value"]) if isinstance(min_value, dict) and isinstance(min_value.get("value"), int) else None
    state: dict[str, Any] = {
        "assessment_id": assessment["id"] if assessment else None,
        "horizon_years": (int(assessment["investment_horizon_years"])
                          if assessment and assessment.get("investment_horizon_years") is not None else None),
        "min_horizon_years": min_years,
        "declaration_text": approved_text(declaration),
        "declaration_binding": binding_of(declaration) if declaration["status"] == OWNER_STATUS_APPROVED else None,
        "advice_text": approved_text(advice),
        "advice_binding": binding_of(advice) if advice["status"] == OWNER_STATUS_APPROVED else None,
        "distribution_text": approved_text(distribution),
        "declaration_confirmed": False,
        "advice_required": None,
        "advice_confirmed": False,
    }
    if assessment is None:
        return state
    rows = w033_declarations(db, str(mandate.id), str(assessment["id"]))

    def confirmed(kind: str, binding: Optional[dict]) -> bool:
        return bool(binding) and any(
            r["declaration_kind"] == kind and r["content_hash"] == binding["content_hash"] for r in rows
        )

    state["declaration_confirmed"] = confirmed("angaben_wahr_meldepflicht", state["declaration_binding"])
    if min_years is not None and state["horizon_years"] is not None:
        state["advice_required"] = state["horizon_years"] < min_years
    state["advice_confirmed"] = confirmed("horizont_abraten", state["advice_binding"])
    return state


def _w033_findings(state: dict, mandate_type: str) -> list[dict]:
    if mandate_type not in SUITABILITY_MANDATE_TYPES or state["assessment_id"] is None:
        return []
    findings: list[dict] = []
    if not state["declaration_confirmed"]:
        findings.append(_finding(
            ReasonCode.W033_DECLARATION_MISSING,
            "Die Kundenerklärung «Angaben wahr, wesentliche Änderungen werden gemeldet» zum "
            "aktuellen Risikoprofil fehlt"
            + (" (Text der Firma nicht freigegeben)." if state["declaration_binding"] is None else "."),
            (_ADMIN_ACTION if state["declaration_binding"] is None
             else "Berater: Bestätigung des Kunden zum aktuellen Risikoprofil erfassen."),
            "tenant" if state["declaration_binding"] is None else "mandate",
        ))
    if state["min_horizon_years"] is None:
        findings.append(_finding(
            ReasonCode.W033_MIN_HORIZON_UNAPPROVED,
            "Der Mindestanlagehorizont der Firma ist nicht freigegeben; Ares setzt keinen "
            "eigenen Wert.",
            _ADMIN_ACTION, "tenant",
        ))
    elif state["advice_required"] and not state["advice_confirmed"]:
        findings.append(_finding(
            ReasonCode.W033_HORIZON_ADVICE_UNCONFIRMED,
            f"Der Anlagehorizont ({state['horizon_years']} Jahre) liegt unter dem Mindesthorizont "
            f"der Firma ({state['min_horizon_years']} Jahre). Der Abraten-Hinweis und die "
            "Bestätigung des Kunden fehlen"
            + (" (Text der Firma nicht freigegeben)." if state["advice_binding"] is None else "."),
            (_ADMIN_ACTION if state["advice_binding"] is None
             else "Berater: Abraten-Hinweis abgeben und die Bestätigung des Kunden erfassen."),
            "tenant" if state["advice_binding"] is None else "mandate",
        ))
    return findings


# ---------------------------------------------------------------------------
# Gate
# ---------------------------------------------------------------------------


def contract_layer_findings(
    db: Session,
    mandate: Any,
    *,
    channel: str,
    run_id: Optional[str] = None,
    document: Any = None,
    today: Optional[str] = None,
) -> list[dict]:
    """Alle offenen L2/L3-Punkte fuer ``channel`` (leer = frei)."""
    mandate_type = str(getattr(mandate, "mandate_type", "") or "")
    template = contract_template_state(db, mandate)
    findings = _template_findings(template)
    findings += _privacy_findings(privacy_section_state(db, mandate_tenant_id(db, mandate)))
    findings += _depot_bank_findings(depot_bank_inducement_state(db, mandate, today), mandate_type)
    findings += _w033_findings(w033_state(db, mandate), mandate_type)
    if channel == CHANNEL_FINALIZATION:
        findings += _rationale_findings(db, mandate, run_id)
    if document is not None and str(getattr(document, "document_type", "") or "") == CONTRACT_DOCUMENT_TYPE:
        findings += _contract_document_findings(template, document)
    return findings


def assert_contract_layer_release_eligible(
    db: Session,
    mandate: Any,
    *,
    channel: str,
    run_id: Optional[str] = None,
    document: Any = None,
    http_status: int = 409,
    on_block: Optional[Callable[..., None]] = None,
) -> None:
    """Fail-closed: wirft ``CONTRACT_LAYER_INCOMPLETE`` (Liste ``findings``),
    BEVOR der Kanal eine Wirkung hat. Fuer die Signatur nur bei Dokumenten,
    deren Unterzeichnung den Vertragsabschluss markiert."""
    if channel == CHANNEL_SIGNATURE and document is not None and (
        str(getattr(document, "document_type", "") or "") not in CONTRACT_CONCLUSION_DOCUMENT_TYPES
    ):
        return
    findings = contract_layer_findings(db, mandate, channel=channel, run_id=run_id, document=document)
    if not findings:
        return
    if on_block is not None:
        _call_on_block(on_block, ReasonCode.CONTRACT_LAYER_INCOMPLETE.value, findings)
    raise DomainError(
        ReasonCode.CONTRACT_LAYER_INCOMPLETE,
        f"{_CHANNEL_LABELS.get(channel, 'Freigabe nicht möglich')}: "
        + " ".join(f["message"] for f in findings),
        http_status=http_status,
        extra={
            "channel": channel,
            "findings": findings,
            "finding_codes": [f["reason_code"] for f in findings],
        },
    )


def _contract_title(mandate_type: Any) -> str:
    return _contract_default_texts(mandate_type)[0]


def document_client_signed_at(db: Session, mandate_id: str, document: Any) -> Optional[str]:
    """pk69g (A1182d P3-4): belegte Kundenunterschrift genau dieses Dokuments
    (eine Regel, ``core.client_signature_proof``) oder None."""
    types = frozenset({str(getattr(document, "document_type", "") or "")})
    proof = _proof_client_signed_document(
        lambda sql, params: db.execute(text(sql), params).mappings().all(), str(mandate_id), str(document.id),
        types=types, **_evidence_binding(db, mandate_id, types))
    return (proof or {}).get("client_signed_at")


def contract_layer_status(db: Session, mandate: Any) -> dict:
    """Anzeige fuer die Maske (gleiche Quelle wie das Gate)."""
    template = contract_template_state(db, mandate)
    w033 = w033_state(db, mandate)
    latest_run = db.execute(_sql_text(
        "SELECT id FROM recommendation_runs WHERE mandate_id = :mid ORDER BY created_at DESC, id DESC LIMIT 1"
    ), {"mid": str(mandate.id)}).first()
    latest_run_id = str(latest_run[0]) if latest_run is not None else None
    return {
        "mandate_id": str(mandate.id),
        "latest_run_id": latest_run_id,
        # H-213: Berater-Maske (Abschluss) zeigt nur, was fuer GENAU diesen Lauf
        # noch fehlt -- gleiche Quelle wie das Finalisierungs-Gate.
        "advice_rationale_missing": bool(_rationale_findings(db, mandate, latest_run_id)),
        "catalog_version": OWNER_CATALOG_VERSION,
        "contract_template": {
            "mandate_type": template["mandate_type"], "supported": template["supported"],
            # pk69g (A1182d P3-2): Vertragstitel des Mandatstyps (Maske, Dokumentliste).
            "contract_title": _contract_title(template["mandate_type"]),
            "template_hash": template["template_hash"],
            "clauses": [{k: c[k] for k in ("clause", "label", "status", "key", "placeholder")}
                        for c in template["clauses"]],
        },
        "depot_bank_inducement": {
            k: v for k, v in depot_bank_inducement_state(db, mandate).items() if k != "binding"
        },
        "w033": {
            **{k: v for k, v in w033.items() if not k.endswith("_binding")},
            "declaration_content_hash": (w033["declaration_binding"] or {}).get("content_hash"),
            "advice_content_hash": (w033["advice_binding"] or {}).get("content_hash"),
        },
        "findings": contract_layer_findings(db, mandate, channel=CHANNEL_SIGNATURE),
    }
