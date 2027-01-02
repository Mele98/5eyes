"""PK-33 (H-361, 30.12.): Gebuehrenvereinbarung je Mandat erfassen und freigeben.

Ares ist ein Rechner, kein Vertragsprodukt: erfasst werden die mit dem Kunden
vereinbarten Konditionen als Rechengrundlage, mit Nachweis (Art, Datum,
Ablage-Referenz, optional ein vom Kunden unterzeichnetes Dokument im Archiv).
Ares erstellt keinen Vertrag und keine Vorlage; die Felder sind generisch.

PK-33b (A1197 F1): «gemäss Vereinbarung» nur mit gebundenem Kundennachweis
(``services.client_signature_evidence``); Prüfwert des Dokuments rechnet der
Server aus den archivierten Bytes, nie eine Eingabe. Ohne Nachweis rechnet
Ares mit dem Mandatstarif und weist «Kundenbestätigung ausstehend» aus.

Ablauf: Beraterin/Berater erfasst (Stand ``pending_approval``) -> eine zweite
Person (Firmen-Admin) gibt frei oder lehnt ab; die erfassende Person oder der
Firmen-Admin kann eine offene Fassung zurueckziehen. Danach ist die Fassung
unveraenderlich (Trigger); eine Aenderung erzeugt eine neue Fassung, die die
alte ab ihrem Beginn ersetzt (``supersedes_id``). Zwei gleichzeitige
Entscheide: genau einer gewinnt, der andere erhaelt 409 (bedingtes UPDATE).

Regeln der Rechnung und der Herkunft: ``core.fee_agreement`` (Blatt). Welche
Fassung an einem Stichtag gilt und wie Engine, Prognose, Backtest und
Kostenausweis sie lesen: ``services.portfolio_engine_payload``.
"""
from __future__ import annotations

import json
import re
import unicodedata
from datetime import date, datetime, timedelta, timezone
from typing import Any, Mapping

from fastapi import HTTPException
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core import customer_terms as ct
from core.db_integrity import raise_if_check_violation
from core.fee_agreement import (
    FEE_FIELDS,
    FEE_ORIGIN_AGREED_MANDATE,
    MANDATE_AGREEMENT_APPROVED,
    MANDATE_AGREEMENT_CONTENT_FIELDS,
    MANDATE_AGREEMENT_PENDING,
    MANDATE_AGREEMENT_REJECTED,
    MANDATE_AGREEMENT_WITHDRAWN,
    MANDATE_BILLING_FREQUENCIES,
    MANDATE_EVIDENCE_KINDS,
    MANDATE_EVIDENCE_MINUTES,
    MANDATE_EVIDENCE_SIGNED,
    MANDATE_AGREEMENT_INTEGRITY_FAILED,
    MANDATE_VAT_TREATMENTS,
    NOT_APPLICABLE_KEY,
    SCHEDULE_APPLIES_TO,
    SCHEDULE_KEY,
    SCHEDULE_MAX_TIERS,
    SCHEDULE_MODES,
    FeeAgreementInvalid,
    fee_agreement_gaps,
    fee_model_json_from_agreement,
    fee_agreement_default_block,
    fee_agreement_ended_on,
    firm_default_fee_present,
    MANDATE_VAT_NONE,
    MANDATE_VAT_PLUS,
    mandate_agreement_content_sha256,
    mandate_agreement_decision_sha256,
    mandate_agreement_origin,
    mandate_agreement_vat_conflict,
    normalize_fee_agreement,
    parse_fee_model_json,
    vat_status_and_rate,
)
from database import new_uuid
from models.allocation import OptimizerPolicy  # PK-33d: Firmenvorgabe der Strategie (Maske)
from models.mandates import Mandate, MandateFeeAgreement
from models.snapshots import invalidate_mandate_dependents
from models.users import User
from core.fee_schedule import whole_mode_drops
from services.audit import log as audit_log
from services.client_signature_evidence import client_signed_document, client_signed_documents
from services.allocation_publication_gate import current_target_allocation  # PK-33d (A1197c P2-2)
from services.auth import same_person, user_tenant_id
from services.portfolio_engine_payload import (
    effective_mandate_fees, fee_agreement_wall_day, mandate_fee_agreement_records, mandate_vat_setting,
    strategy_fee_agreement_stale,
)

MAX_BODY_BYTES = 16_384
TEXT_MAX_CHARS = 200
REASON_MAX_CHARS = 500
WRITE_ROLES = ("admin", "advisor")
APPROVER_ROLES = ("admin",)
READ_ROLES = ("admin", "advisor", "readonly")
FEE_CHOICE_NOT_APPLICABLE = NOT_APPLICABLE_KEY
FEE_CHOICE_SCHEDULE = SCHEDULE_KEY
INPUT_FIELDS = ("valid_from", "valid_until", "fees", "schedule", "vat_treatment", "billing_frequency",
                "evidence", "supersedes_version")
SCHEDULE_INPUT_FIELDS = ("mode", "tiers", "minimum_fee_chf", "flat_fee_chf")
TIER_INPUT_FIELDS = ("up_to_chf", "rate_percent")
# PK-33b: statt eines eingetippten Pruefwerts die Kennung eines vom Kunden
# unterzeichneten Archivdokuments (der Server rechnet den Pruefwert).
EVIDENCE_INPUT_FIELDS = ("kind", "date", "reference", "document_id")
# PK-33b (A1197 F4): Plausibilitaet der Gueltigkeit. Untergrenze 01.01.2000
# (vor der Einfuehrung von Ares und vor jeder Datenreihe des Backtests gibt es
# keine erfassbare Mandatsgebuehr; ein frueheres Datum ist ein Tippfehler),
# Obergrenze heute + 10 Jahre (eine laengere Vorausfestlegung ist kein
# praxisnaher Fall; 2099 war ein Tippfehler, der angenommen wurde).
VALIDITY_EARLIEST = date(2000, 1, 1)
VALIDITY_MAX_YEARS_AHEAD = 10
FEE_LABELS = {key: label for key, _kind, label in FEE_FIELDS}
_RATE_RE = re.compile(r"^(\d{1,3})(?:\.(\d{1,2}))?$")
_AMOUNT_RE = re.compile(r"^(\d{1,13})(?:\.(\d{1,2}))?$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_THOUSANDS = ("'", "\u2019")
# Steuer-, Format- (u. a. Richtungs- und Nullbreitenzeichen), private und
# Ersatzzeichen sowie Zeilen-/Absatztrenner sind in keinem Feld zulaessig.
_FORBIDDEN_CATEGORIES = frozenset({"Cc", "Cf", "Co", "Cs", "Cn", "Zl", "Zp"})


class MandateFeeAgreementError(HTTPException):
    """Fehler im Format der Anwendung (``detail.reason_code``, ``detail.message``)."""

    def __init__(self, http_status: int, code: str, /, **values: Any) -> None:
        # positional: «status» ist ein Platzhalter der Meldungen (MFA_OVERLAP, MFA_NOT_PENDING)
        super().__init__(status_code=http_status, detail={"reason_code": code,
                                                     "message": ct.mandate_fee_agreement_message(code, **values)})


def _invalid(code: str, **values: Any) -> MandateFeeAgreementError:
    return MandateFeeAgreementError(422, code, **values)


def today() -> date:
    """Heute fuer Pruefungen (Nachweisdatum) und den Stichtag der Maske:
    PK-33c/d (A1197b P3-1, A1197c P3-3) derselbe Zuercher Kalendertag der
    Wanduhr wie Drift, Backtest-Hinweis und Freigabe-Frische
    (``fee_agreement_wall_day``; Generate nimmt den gebundenen Stichtag seines
    Laufs, ``fee_agreement_today``)."""
    return fee_agreement_wall_day()


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


# --- Eingabe pruefen ----------------------------------------------------------


def clean_text(value: Any, field: str, *, required: bool, max_chars: int = TEXT_MAX_CHARS) -> str | None:
    """Freitext: ohne Steuer-/Richtungszeichen, getrimmt, hoechstens ``max_chars``."""
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise _invalid("MFA_REQUIRED", field=field)
        return None
    if not isinstance(value, str):
        raise _invalid("MFA_REQUIRED", field=field)
    if any(unicodedata.category(ch) in _FORBIDDEN_CATEGORIES for ch in value):
        raise _invalid("MFA_TEXT_CONTROL", field=field)
    text = unicodedata.normalize("NFC", value.strip())
    if len(text) > max_chars:
        raise _invalid("MFA_TEXT_LENGTH", field=field, max_chars=max_chars)
    return text


def parse_rate_bps(value: Any, field: str) -> int:
    """Satz in Prozent als Text («0.80») exakt in Basispunkte; 0..100 %."""
    if not isinstance(value, str):
        raise _invalid("MFA_RATE", field=field)
    text = clean_text(value, field, required=True, max_chars=10)
    match = _RATE_RE.match(text)
    if not match:
        raise _invalid("MFA_RATE", field=field)
    bps = int(match.group(1)) * 100 + int((match.group(2) or "0").ljust(2, "0"))
    if bps > 10_000:
        raise _invalid("MFA_RATE", field=field)
    return bps


def parse_amount_rappen(value: Any, field: str, *, required: bool) -> int | None:
    """Betrag in CHF als Text («5000», «5'000.00») exakt in Rappen; >= 0."""
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise _invalid("MFA_REQUIRED", field=field)
        return None
    if not isinstance(value, str):
        raise _invalid("MFA_AMOUNT", field=field)
    text = clean_text(value, field, required=True, max_chars=24)
    for sep in _THOUSANDS:
        text = text.replace(sep, "")
    match = _AMOUNT_RE.match(text)
    if not match:
        raise _invalid("MFA_AMOUNT", field=field)
    return int(match.group(1)) * 100 + int((match.group(2) or "0").ljust(2, "0"))


def parse_iso_day(value: Any, field: str, *, required: bool) -> str | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise _invalid("MFA_REQUIRED", field=field)
        return None
    if not isinstance(value, str) or not _DATE_RE.match(value.strip()):
        raise _invalid("MFA_DATE", field=field)
    try:
        return date.fromisoformat(value.strip()).isoformat()
    except ValueError:
        raise _invalid("MFA_DATE", field=field) from None


def _choice(value: Any, options: tuple[str, ...], field: str) -> str:
    if not isinstance(value, str) or value not in options:
        raise _invalid("MFA_CHOICE", field=field)
    return value


def _only(data: Mapping[str, Any], allowed: tuple[str, ...]) -> None:
    unknown = sorted(set(map(str, data)) - set(allowed))
    if unknown:
        raise _invalid("MFA_UNKNOWN_FIELD", field=unknown[0])


def _fee_model(fees: Any, schedule_in: Any, currency: str) -> str:
    """Gebuehren der Maske -> kanonische Vereinbarung (``fee_model_json``)."""
    labels = ct.MANDATE_FEE_AGREEMENT_LABELS
    if not isinstance(fees, Mapping):
        raise _invalid("MFA_REQUIRED", field=labels["fees"])
    _only(fees, tuple(FEE_LABELS))
    data: dict[str, Any] = {}
    not_applicable: list[str] = []
    scheduled: list[str] = []
    for key, value in fees.items():
        if value == FEE_CHOICE_NOT_APPLICABLE:
            not_applicable.append(key)
        elif value == FEE_CHOICE_SCHEDULE:
            if key not in SCHEDULE_APPLIES_TO:
                raise _invalid("MFA_CHOICE", field=FEE_LABELS[key])
            scheduled.append(key)
        elif value is not None:
            data[key] = parse_rate_bps(value, FEE_LABELS[key])
    if len(scheduled) > 1:
        raise _invalid("MFA_CHOICE", field=labels["schedule_applies_to"])
    if scheduled:
        data[SCHEDULE_KEY] = _schedule(schedule_in, scheduled[0], currency)
    elif schedule_in is not None:
        raise _invalid("MFA_CHOICE", field=labels["schedule_applies_to"])
    if not_applicable:
        data[NOT_APPLICABLE_KEY] = not_applicable
    try:
        agreement = normalize_fee_agreement(data)
    except FeeAgreementInvalid as exc:
        raise _invalid("MFA_FEE_MODEL", detail=str(exc)) from None
    gaps = fee_agreement_gaps(agreement)
    if gaps:
        raise _invalid("MFA_INCOMPLETE", gaps="; ".join(gaps))
    return fee_model_json_from_agreement(agreement)


def _schedule(schedule_in: Any, applies_to: str, currency: str) -> dict[str, Any]:
    labels = ct.MANDATE_FEE_AGREEMENT_LABELS
    if not isinstance(schedule_in, Mapping):
        raise _invalid("MFA_REQUIRED", field=labels["schedule"])
    _only(schedule_in, SCHEDULE_INPUT_FIELDS)
    mode = _choice(schedule_in.get("mode"), SCHEDULE_MODES, labels["schedule_mode"])
    tiers_in = schedule_in.get("tiers")
    if not isinstance(tiers_in, list) or not 1 <= len(tiers_in) <= SCHEDULE_MAX_TIERS:
        raise _invalid("MFA_FEE_MODEL", detail=f"«tiers» braucht 1 bis {SCHEDULE_MAX_TIERS} Stufen.")
    tiers = []
    for index, tier in enumerate(tiers_in):
        if not isinstance(tier, Mapping):
            raise _invalid("MFA_REQUIRED", field=labels["tier_rate"])
        _only(tier, TIER_INPUT_FIELDS)
        field = f"{labels['schedule']}, Stufe {index + 1}"
        tiers.append([parse_amount_rappen(tier.get("up_to_chf"), f"{field}: {labels['tier_up_to']}", required=False),
                      parse_rate_bps(tier.get("rate_percent"), f"{field}: {labels['tier_rate']}")])
    return {"applies_to": applies_to, "currency": currency, "mode": mode, "tiers": tiers,
            "minimum_fee_rappen": parse_amount_rappen(schedule_in.get("minimum_fee_chf"), labels["minimum_fee"],
                                                      required=False),
            "flat_fee_rappen": parse_amount_rappen(schedule_in.get("flat_fee_chf"), labels["flat_fee"],
                                                   required=False)}


def parse_agreement_input(data: Any, *, currency: str, on_day: date) -> dict[str, Any]:
    """Eingabe der Maske/API pruefen und kanonisch abbilden (422 bei Fehlern)."""
    labels = ct.MANDATE_FEE_AGREEMENT_LABELS
    if not isinstance(data, Mapping):
        raise _invalid("MFA_BODY_INVALID")
    _only(data, INPUT_FIELDS)
    valid_from = parse_iso_day(data.get("valid_from"), labels["valid_from"], required=True)
    valid_until = parse_iso_day(data.get("valid_until"), labels["valid_until"], required=False)
    if valid_until is not None and valid_until < valid_from:
        raise _invalid("MFA_VALIDITY")
    evidence = data.get("evidence")
    if not isinstance(evidence, Mapping):
        raise _invalid("MFA_REQUIRED", field=labels["evidence"])
    _only(evidence, EVIDENCE_INPUT_FIELDS)
    evidence_date = parse_iso_day(evidence.get("date"), labels["evidence_date"], required=True)
    if evidence_date > on_day.isoformat():
        raise _invalid("MFA_EVIDENCE_FUTURE")
    latest = _years_ahead(on_day, VALIDITY_MAX_YEARS_AHEAD)
    for key, value in (("valid_from", valid_from), ("valid_until", valid_until)):
        if value is not None and not VALIDITY_EARLIEST.isoformat() <= value <= latest.isoformat():
            raise _invalid("MFA_DATE_RANGE", field=labels[key], earliest=ct.swiss_date(VALIDITY_EARLIEST.isoformat()),
                           latest=ct.swiss_date(latest.isoformat()))
    if valid_from < evidence_date:
        raise _invalid("MFA_BACKDATED", date=ct.swiss_date(evidence_date))
    document_id = clean_text(evidence.get("document_id"), labels["evidence_document"], required=False, max_chars=64)
    kind = _choice(evidence.get("kind"), MANDATE_EVIDENCE_KINDS, labels["evidence_kind"])
    if document_id is not None and kind == MANDATE_EVIDENCE_MINUTES:
        raise _invalid("MFA_EVIDENCE_MINUTES_DOCUMENT")
    if document_id is None and kind == MANDATE_EVIDENCE_SIGNED:  # PK-33c (A1197b P3-3): nie ohne Dokument
        raise _invalid("MFA_EVIDENCE_SIGNED_DOCUMENT", field=labels["evidence_document"])
    supersedes = data.get("supersedes_version")
    if supersedes is not None and (isinstance(supersedes, bool) or not isinstance(supersedes, int) or supersedes < 1):
        raise _invalid("MFA_CHOICE", field=labels["supersedes"])
    return {
        "valid_from": valid_from,
        "valid_until": valid_until,
        "fee_model_json": _fee_model(data.get("fees"), data.get("schedule"), currency),
        "vat_treatment": _choice(data.get("vat_treatment"), MANDATE_VAT_TREATMENTS, labels["vat"]),
        "billing_frequency": _choice(data.get("billing_frequency"), MANDATE_BILLING_FREQUENCIES, labels["billing"]),
        "evidence_kind": kind,
        "evidence_date": evidence_date,
        "evidence_reference": clean_text(evidence.get("reference"), labels["evidence_reference"], required=True),
        "evidence_document_id": document_id,
        "evidence_document_sha256": None,
        "supersedes_version": supersedes,
    }


def _years_ahead(day: date, years: int) -> date:
    try:
        return day.replace(year=day.year + years)
    except ValueError:  # 29. Februar
        return day.replace(year=day.year + years, day=28)


def bind_evidence_document(db: Session, mandate: Mandate, fields: dict[str, Any]) -> None:
    """PK-33b (A1197 F1): das gewaehlte Dokument muss ein vom KUNDEN
    unterzeichnetes, nicht geloeschtes Archivdokument dieses Mandats sein; der
    Pruefwert kommt aus den archivierten Bytes (serverseitig), das Datum des
    Nachweises ist das Datum der Kundenunterschrift."""
    if fields.get("evidence_document_id") is None:
        return
    labels = ct.MANDATE_FEE_AGREEMENT_LABELS
    doc = client_signed_document(db, mandate.id, fields["evidence_document_id"])  # Bytes immer neu geprueft
    if doc is None:
        raise _invalid("MFA_EVIDENCE_DOCUMENT", field=labels["evidence_document"])
    signed_day = doc["client_signed_day"]  # PK-33c (A1197b P2-5): Kalendertag Europe/Zurich, nie [:10] auf UTC
    if fields["evidence_date"] != signed_day:
        raise _invalid("MFA_EVIDENCE_DATE_MISMATCH", date=ct.swiss_date(signed_day))
    fields["evidence_document_sha256"] = doc["checksum_sha256"]


def loads_body(raw: bytes) -> Any:
    if len(raw) > MAX_BODY_BYTES:
        raise MandateFeeAgreementError(413, "MFA_BODY_TOO_LARGE", max_bytes=MAX_BODY_BYTES)
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise _invalid("MFA_BODY_INVALID") from None


# --- Gueltigkeit und Ueberschneidung -------------------------------------------


def _day_before(iso_day: str) -> str:
    return (date.fromisoformat(iso_day) - timedelta(days=1)).isoformat()


def effective_range(record: Mapping[str, Any], records: list[Mapping[str, Any]]) -> tuple[str, str | None]:
    """Gueltigkeit einer Fassung nach Abloesung: Ende hoechstens am Tag vor dem
    Beginn einer freigegebenen Nachfolgefassung (inklusiv; None = offen)."""
    end = record.get("valid_until")
    for other in records:
        if other.get("supersedes_id") == record.get("id") and other.get("status") == MANDATE_AGREEMENT_APPROVED:
            cut = _day_before(str(other["valid_from"]))
            end = cut if end is None or cut < end else end
    return str(record["valid_from"]), end


def _overlaps(a: tuple[str, str | None], b: tuple[str, str | None]) -> bool:
    return (a[1] is None or b[0] <= a[1]) and (b[1] is None or a[0] <= b[1])


def check_validity(fields: Mapping[str, Any], records: list[dict], *, superseded: dict | None,
                   own_id: str | None = None) -> None:
    """422, wenn die neue Fassung sich mit einer offenen oder freigegebenen
    ueberschneidet (die ersetzte Fassung endet am Tag vor ihrem Beginn) oder die
    ersetzte Fassung nicht ersetzbar ist."""
    new = (fields["valid_from"], fields["valid_until"])
    if superseded is not None:
        taken = [r for r in records if r.get("supersedes_id") == superseded["id"] and r.get("id") != own_id
                 and r.get("status") in (MANDATE_AGREEMENT_APPROVED, MANDATE_AGREEMENT_PENDING)]
        if superseded.get("status") != MANDATE_AGREEMENT_APPROVED or taken \
                or not str(superseded["valid_from"]) < new[0]:
            raise _invalid("MFA_SUPERSEDES")
    for record in records:
        if record.get("id") in (own_id, (superseded or {}).get("id")):
            continue
        if record.get("status") not in (MANDATE_AGREEMENT_APPROVED, MANDATE_AGREEMENT_PENDING):
            continue
        if _overlaps(new, effective_range(record, records)):
            raise _invalid("MFA_OVERLAP", version=record["version"],
                           status=ct.MANDATE_FEE_AGREEMENT_STATUS_LABELS[record["status"]])


# --- Schreiben -----------------------------------------------------------------


def assert_writer(user: User) -> None:
    if user.role == "super_admin":
        raise MandateFeeAgreementError(403, "MFA_PLATFORM_ROLE")
    if user.role not in WRITE_ROLES:
        raise MandateFeeAgreementError(403, "MFA_WRITE_ROLE")


def assert_reader(user: User) -> None:
    if user.role == "super_admin":
        raise MandateFeeAgreementError(403, "MFA_PLATFORM_ROLE")
    if user.role not in READ_ROLES:
        raise MandateFeeAgreementError(403, "MFA_WRITE_ROLE")


def firm_vat_treatment(db: Session, mandate: Mandate) -> str:
    """Die zur MWST-Einstellung der Firma passende Behandlung (Vorbelegung der Maske)."""
    status = vat_status_and_rate(mandate_vat_setting(db, mandate))[0]
    return MANDATE_VAT_NONE if mandate_agreement_vat_conflict({"vat_treatment": MANDATE_VAT_PLUS}, status) \
        else MANDATE_VAT_PLUS


def check_vat_treatment(db: Session, mandate: Mandate, treatment: str) -> None:
    """422, wenn die MWST-Behandlung heute nicht zur Firma passt (sonst rechnete
    die Fassung nie: Ruecksprung auf die Firmenvorgabe)."""
    expected = firm_vat_treatment(db, mandate)
    if treatment != expected:
        raise _invalid("MFA_VAT_TREATMENT", expected=ct.MANDATE_FEE_VAT_LABELS[expected])


def create_agreement(db: Session, user: User, mandate: Mandate, data: Any) -> MandateFeeAgreement:
    """Neue Fassung erfassen (Stand ``pending_approval``)."""
    assert_writer(user)
    currency = str(getattr(mandate, "base_currency", None) or "CHF").strip().upper() or "CHF"
    fields = parse_agreement_input(data, currency=currency, on_day=today())
    bind_evidence_document(db, mandate, fields)
    records = mandate_fee_agreement_records(db, mandate.id)
    pending = [r for r in records if r.get("status") == MANDATE_AGREEMENT_PENDING]
    if pending:
        raise MandateFeeAgreementError(409, "MFA_PENDING_EXISTS", version=pending[0]["version"])
    superseded = None
    if fields["supersedes_version"] is not None:
        superseded = next((r for r in records if r.get("version") == fields["supersedes_version"]), None)
        if superseded is None:
            raise _invalid("MFA_SUPERSEDES")
    check_validity(fields, records, superseded=superseded)
    check_vat_treatment(db, mandate, fields["vat_treatment"])
    row = MandateFeeAgreement(
        id=new_uuid(), tenant_id=user_tenant_id(user), mandate_id=mandate.id, client_id=mandate.client_id,
        version=max([int(r["version"]) for r in records] or [0]) + 1,
        supersedes_id=(superseded or {}).get("id"), status=MANDATE_AGREEMENT_PENDING,
        valid_from=fields["valid_from"], valid_until=fields["valid_until"], fee_model_json=fields["fee_model_json"],
        vat_treatment=fields["vat_treatment"], billing_frequency=fields["billing_frequency"],
        evidence_kind=fields["evidence_kind"], evidence_date=fields["evidence_date"],
        evidence_reference=fields["evidence_reference"],
        evidence_document_sha256=fields["evidence_document_sha256"],
        evidence_document_id=fields["evidence_document_id"], created_by=user.id, created_at=_now(),
    )
    row.content_sha256 = mandate_agreement_content_sha256({c: getattr(row, c) for c in MANDATE_AGREEMENT_CONTENT_FIELDS})
    db.add(row)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise_if_check_violation(exc)
        # Gleichzeitige Erfassung (gleiche Fassungsnummer): die andere hat gewonnen.
        raise MandateFeeAgreementError(409, "MFA_PENDING_EXISTS", version=row.version) from None
    _audit(db, user, row, "CREATE", f"version={row.version};sha={row.content_sha256}")
    return row


def _audit(db: Session, user: User, row: MandateFeeAgreement, action: str, value: str) -> None:
    audit_log(db, user_id=user.id, user_name=user.username, table_name="mandate_fee_agreements", record_id=row.id,
              action=action, field_name="status", new_value=value, mandate_id=row.mandate_id,
              client_id=row.client_id, tenant_id=row.tenant_id)


def record_for(db: Session, mandate: Mandate, agreement_id: str) -> MandateFeeAgreement:
    row = (db.query(MandateFeeAgreement)
           .filter(MandateFeeAgreement.id == str(agreement_id), MandateFeeAgreement.mandate_id == mandate.id)
           .first())
    if row is None:
        raise MandateFeeAgreementError(404, "MFA_NOT_FOUND")
    return row


def _decide(db: Session, row: MandateFeeAgreement, user: User, status: str, reason: str | None) -> None:
    """Bedingter Uebergang aus ``pending_approval``; verloren -> 409. PK-33b
    (A1197 F3): der Entscheid traegt seinen Pruefwert (``decision_sha256``)."""
    decision = {"id": row.id, "content_sha256": row.content_sha256, "status": status, "decided_by": user.id,
                "decided_at": _now(), "decision_reason": reason}
    result = db.execute(
        update(MandateFeeAgreement)
        .where(MandateFeeAgreement.id == row.id, MandateFeeAgreement.status == MANDATE_AGREEMENT_PENDING)
        .values(status=status, decided_by=decision["decided_by"], decided_at=decision["decided_at"],
                decision_reason=reason, decision_sha256=mandate_agreement_decision_sha256(decision))
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        db.rollback()
        db.expire_all()
        current = db.get(MandateFeeAgreement, row.id)
        raise MandateFeeAgreementError(409, "MFA_NOT_PENDING", status=ct.MANDATE_FEE_AGREEMENT_STATUS_LABELS.get(
            getattr(current, "status", ""), str(getattr(current, "status", ""))))
    db.expire(row)


def _assert_pending(row: MandateFeeAgreement) -> None:
    if row.status != MANDATE_AGREEMENT_PENDING:
        raise MandateFeeAgreementError(409, "MFA_NOT_PENDING",
                                       status=ct.MANDATE_FEE_AGREEMENT_STATUS_LABELS.get(row.status, row.status))


FRESHNESS_KIND = "fee_agreement"


def approve_agreement(db: Session, user: User, mandate: Mandate, agreement_id: str) -> MandateFeeAgreement:
    """Vier-Augen-Freigabe: Firmen-Admin, nicht die erfassende Person."""
    row = record_for(db, mandate, agreement_id)
    _assert_decider(db, user, row)
    _assert_pending(row)
    records = mandate_fee_agreement_records(db, mandate.id)
    superseded = next((r for r in records if r.get("id") == row.supersedes_id), None) if row.supersedes_id else None
    check_validity({"valid_from": row.valid_from, "valid_until": row.valid_until}, records,
                   superseded=superseded, own_id=row.id)
    check_vat_treatment(db, mandate, row.vat_treatment)
    _decide(db, row, user, MANDATE_AGREEMENT_APPROVED, None)
    _audit(db, user, row, "APPROVE", f"version={row.version};sha={row.content_sha256}")
    # Die Kostenbasis des Mandats ist neu: bisherige Entscheide sind veraltet
    # (typisierte Ursache, core.fx_freshness). Erfassen/Ablehnen/Zurueckziehen nie.
    invalidate_mandate_dependents(db, source_kind=FRESHNESS_KIND, source_table="mandate_fee_agreements",
                                  source_object_id=str(row.id), mandate_id=str(mandate.id), operation="update",
                                  new_hash=str(row.content_sha256))
    return row


def reject_agreement(db: Session, user: User, mandate: Mandate, agreement_id: str, reason: Any) -> MandateFeeAgreement:
    row = record_for(db, mandate, agreement_id)
    _assert_decider(db, user, row)
    _assert_pending(row)
    text = clean_text(reason, ct.MANDATE_FEE_AGREEMENT_LABELS["reason"], required=False, max_chars=REASON_MAX_CHARS)
    if text is None:
        raise _invalid("MFA_REASON_REQUIRED")
    _decide(db, row, user, MANDATE_AGREEMENT_REJECTED, text)
    _audit(db, user, row, "REJECT", f"version={row.version}")
    return row


def may_withdraw(user: User, created_by: Any) -> bool:
    """Zurueckziehen: nur die einreichende Person oder der Firmen-Admin (A1197
    F6/M12: nie eine andere Beraterin mit Zugriff auf das Mandat)."""
    return user.role != "super_admin" and (str(created_by) == str(user.id) or user.role in APPROVER_ROLES)


def withdraw_agreement(db: Session, user: User, mandate: Mandate, agreement_id: str,
                       reason: Any = None) -> MandateFeeAgreement:
    row = record_for(db, mandate, agreement_id)
    if user.role == "super_admin":
        raise MandateFeeAgreementError(403, "MFA_PLATFORM_ROLE")
    if not may_withdraw(user, row.created_by):
        raise MandateFeeAgreementError(403, "MFA_WITHDRAW_ROLE")
    _assert_pending(row)
    text = clean_text(reason, ct.MANDATE_FEE_AGREEMENT_LABELS["reason"], required=False, max_chars=REASON_MAX_CHARS)
    if text is None:
        raise _invalid("MFA_WITHDRAW_REASON_REQUIRED")  # PK-33b: begruendet
    _decide(db, row, user, MANDATE_AGREEMENT_WITHDRAWN, text)
    _audit(db, user, row, "WITHDRAW", f"version={row.version}")
    return row


def _assert_decider(db: Session, user: User, row: MandateFeeAgreement) -> None:
    if user.role == "super_admin":
        raise MandateFeeAgreementError(403, "MFA_PLATFORM_ROLE")
    if user.role not in APPROVER_ROLES:
        raise MandateFeeAgreementError(403, "MFA_APPROVER_ROLE")
    if same_person(db, row.created_by, user.id):
        raise MandateFeeAgreementError(403, "MFA_SAME_PERSON")


# --- Lesen (Maske) ----------------------------------------------------------------


def percent_text(bps: Any) -> str:
    whole, frac = divmod(int(bps), 100)
    return f"{whole}.{frac:02d}"


def chf_text(rappen: Any) -> str | None:
    if rappen is None:
        return None
    francs, cents = divmod(int(rappen), 100)
    grouped = f"{francs:,}".replace(",", "'")
    return f"{grouped}.{cents:02d}"


def _fee_lines(rows: list[dict[str, Any]], schedule: Mapping[str, Any] | None) -> list[str]:
    """Fertige Anzeigezeilen (die Maske setzt keine Texte zusammen)."""
    t = ct.MANDATE_FEE_AGREEMENT_LINES
    lines: list[str] = []
    for row in rows:
        if row["choice"] == "rate":
            lines.append(t["rate"].format(label=row["label"], rate=row["rate_percent"]))
        elif row["choice"] == FEE_CHOICE_NOT_APPLICABLE:
            lines.append(t["not_applicable"].format(label=row["label"]))
        else:
            lines.append(t["schedule"].format(label=row["label"],
                                              mode=ct.MANDATE_FEE_SCHEDULE_MODE_LABELS[schedule["mode"]]))
    if schedule:
        currency = schedule.get("currency") or "CHF"
        for hi, bps in schedule["tiers"]:
            lines.append(t["tier"].format(currency=currency, up_to=chf_text(hi), rate=percent_text(bps))
                         if hi is not None else t["tier_rest"].format(rate=percent_text(bps)))
        if schedule.get("minimum_fee_rappen") is not None:
            lines.append(t["minimum"].format(currency=currency, amount=chf_text(schedule["minimum_fee_rappen"])))
        if schedule.get("flat_fee_rappen") is not None:
            lines.append(t["flat"].format(currency=currency, amount=chf_text(schedule["flat_fee_rappen"])))
    return lines


def _schedule_notes(agreement: Mapping[str, Any], schedule: Mapping[str, Any] | None) -> list[str]:
    """PK-33b (A1197 F7): Hinweis auf jeden Gebuehrensprung an einer
    Stufengrenze im Modus «ganzes Vermögen» (core.fee_schedule.whole_mode_drops,
    derselbe Satz wie die Vorschau der Firmenvorgabe)."""
    if not schedule:
        return []
    currency = schedule.get("currency") or "CHF"
    return [ct.FEE_SCHEDULE_WHOLE_DROP_TEXT.format(limit=f"{currency} {chf_text(lim)}", at=f"{currency} {chf_text(at)}",
                                                   above=f"{currency} {chf_text(above)}")
            for lim, at, above in whole_mode_drops(schedule, agreement.get("rates") or {})]


def fees_out(fee_model_json: Any) -> dict[str, Any]:
    """Gebuehren einer Fassung fuer die Anzeige (Texte vom Server)."""
    try:
        agreement = parse_fee_model_json(fee_model_json) or {}
    except FeeAgreementInvalid:
        agreement = {}
    rates = agreement.get("rates") or {}
    na = set(agreement.get(NOT_APPLICABLE_KEY) or [])
    schedule = agreement.get(SCHEDULE_KEY)
    rows = []
    for key, label in FEE_LABELS.items():
        if key in rates:
            rows.append({"key": key, "label": label, "choice": "rate", "rate_percent": percent_text(rates[key])})
        elif key in na:
            rows.append({"key": key, "label": label, "choice": FEE_CHOICE_NOT_APPLICABLE})
        elif schedule and schedule.get("applies_to") == key:
            rows.append({"key": key, "label": label, "choice": FEE_CHOICE_SCHEDULE})
    lines = _fee_lines(rows, schedule)
    # PK-33c (A1197b P3-3): Staffel als eigener Abschnitt der Maske.
    out: dict[str, Any] = {"rows": rows, "schedule": None, "lines": lines, "base_lines": lines[:len(rows)],
                           "tier_lines": lines[len(rows):], "notes": _schedule_notes(agreement, schedule)}
    if schedule:
        out["schedule"] = {
            "applies_to": schedule["applies_to"], "currency": schedule.get("currency"), "mode": schedule["mode"],
            "mode_label": ct.MANDATE_FEE_SCHEDULE_MODE_LABELS[schedule["mode"]],
            "tiers": [{"up_to_chf": chf_text(hi), "rate_percent": percent_text(bps)} for hi, bps in schedule["tiers"]],
            "minimum_fee_chf": chf_text(schedule.get("minimum_fee_rappen")),
            "flat_fee_chf": chf_text(schedule.get("flat_fee_rappen")),
        }
    return out


def _local_stamp(iso_ts: Any) -> str:
    """UTC-Zeitpunkt als «TT.MM.JJJJ HH:MM» in Europe/Zurich (Kundentext, nie ISO)."""
    from zoneinfo import ZoneInfo

    try:
        moment = datetime.fromisoformat(str(iso_ts).replace("Z", "+00:00"))
    except ValueError:
        return str(iso_ts or "")
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(ZoneInfo("Europe/Zurich")).strftime("%d.%m.%Y %H:%M")


def user_names(db: Session, records: list[Mapping[str, Any]]) -> dict[str, str]:
    """Anzeigenamen der erfassenden und entscheidenden Personen (ein Abruf)."""
    ids = {str(r.get(k)) for r in records for k in ("created_by", "decided_by") if r.get(k)}
    if not ids:
        return {}
    rows = db.query(User.id, User.full_name, User.username).filter(User.id.in_(sorted(ids))).all()
    return {str(r.id): str(r.full_name or r.username) for r in rows}


def agreement_out(record: Mapping[str, Any], user: User, by_id: Mapping[str, Mapping[str, Any]],
                  names: Mapping[str, str] | None = None) -> dict[str, Any]:
    names = names or {}
    status = str(record.get("status") or "")
    pending = status == MANDATE_AGREEMENT_PENDING
    supersedes = by_id.get(str(record.get("supersedes_id") or ""))
    return {
        "id": record["id"], "version": int(record["version"]), "status": status,
        "status_label": _status_label(record, by_id),
        "valid_from": record["valid_from"], "valid_until": record.get("valid_until"),
        "fees": fees_out(record.get("fee_model_json")),
        "vat_treatment": record["vat_treatment"], "vat_label": ct.MANDATE_FEE_VAT_LABELS[record["vat_treatment"]],
        "billing_frequency": record["billing_frequency"],
        "billing_label": ct.MANDATE_FEE_BILLING_LABELS[record["billing_frequency"]],
        "evidence": {"kind": record["evidence_kind"], "kind_label": ct.MANDATE_FEE_EVIDENCE_LABELS[record["evidence_kind"]],
                     "date": record["evidence_date"], "reference": record["evidence_reference"],
                     "document_id": record.get("evidence_document_id"),
                     "document_sha256": record.get("evidence_document_sha256")},
        "client_evidence_ok": bool(record.get("client_evidence_ok")),
        "client_evidence_text": _client_evidence_text(record),
        "intact": bool(record.get("intact")),
        "supersedes_version": int(supersedes["version"]) if supersedes else None,
        "content_sha256": record["content_sha256"], "content_ok": bool(record.get("content_ok")),
        "integrity_text": None if record.get("intact") else ct.MANDATE_FEE_AGREEMENT_LABELS["integrity_failed"],
        "created_by": record["created_by"], "created_at": record["created_at"],
        "decided_by": record.get("decided_by"), "decided_at": record.get("decided_at"),
        "decision_reason": record.get("decision_reason"),
        # Anzeige (Schweizer Datum, Name statt Kennung)
        "valid_from_text": ct.swiss_date(record["valid_from"]),
        "valid_until_text": ct.swiss_date(record["valid_until"]) if record.get("valid_until") else None,
        # PK-33c (A1197b P3-3): der Nachweis einmal; die freie Referenz des Beraters
        # getrennt; Pruefwerte nur gekuerzt (12 Zeichen).
        "evidence_text": _client_evidence_text(record),
        "reference_text": str(record["evidence_reference"]),
        "checksums_text": ", ".join(f"{label} {str(value)[:12]}" for label, value in (
            (ct.MANDATE_FEE_AGREEMENT_LABELS["content_sha256"], record.get("content_sha256")),
            (ct.MANDATE_FEE_AGREEMENT_LABELS["evidence_document_sha256"], record.get("evidence_document_sha256")))
            if value),
        "created_text": ", ".join((names.get(str(record["created_by"]), str(record["created_by"])),
                                   _local_stamp(record["created_at"]))),
        "decided_text": ", ".join((names.get(str(record["decided_by"]), str(record["decided_by"])),
                                   _local_stamp(record["decided_at"]))) if record.get("decided_by") else None,
        "may_approve": pending and user.role in APPROVER_ROLES and str(record["created_by"]) != str(user.id),
        "may_withdraw": pending and may_withdraw(user, record["created_by"]),
    }


def _status_label(record: Mapping[str, Any], by_id: Mapping[str, Mapping[str, Any]]) -> str:
    """PK-33c (A1197b P3-3): beschaedigt -> «gesperrt – beschädigt» (nie
    «freigegeben»); abgeloest -> «freigegeben, gültig bis …»."""
    labels, status = ct.MANDATE_FEE_AGREEMENT_LABELS, str(record.get("status") or "")
    if not record.get("intact"):
        return labels["status_damaged"]
    if status == MANDATE_AGREEMENT_APPROVED:
        successor = next((r for r in by_id.values() if str(r.get("supersedes_id") or "") == str(record["id"])
                          and r.get("status") == MANDATE_AGREEMENT_APPROVED), None)
        ends = [str(e) for e in (ct.iso_day_before(str(successor["valid_from"])) if successor else None,
                                 record.get("valid_until")) if e]
        if successor and ends:
            return labels["status_ended"].format(date=ct.swiss_date(min(ends)))
    return ct.MANDATE_FEE_AGREEMENT_STATUS_LABELS.get(status, status)


def _client_evidence_text(record: Mapping[str, Any]) -> str:
    labels = ct.MANDATE_FEE_AGREEMENT_LABELS
    doc = record.get("client_evidence") if record.get("client_evidence_ok") else None
    if not doc:
        return labels["client_evidence_missing"].format(
            kind=ct.MANDATE_FEE_EVIDENCE_LABELS.get(str(record.get("evidence_kind")), ""),
            date=ct.swiss_date(record.get("evidence_date")))
    return labels["client_evidence_ok"].format(date=ct.swiss_date(doc["client_signed_day"]),
                                               document_type=doc["document_type"], title=doc["title"])


def evidence_documents_out(db: Session, mandate: Mandate) -> list[list[str]]:
    """Auswahl der Maske: vom Kunden unterzeichnete Archivdokumente des Mandats."""
    labels = ct.MANDATE_FEE_AGREEMENT_LABELS
    return [[doc["id"], labels["evidence_document_option"].format(
        document_type=doc["document_type"], title=doc["title"], date=ct.swiss_date(doc["client_signed_day"]))]
        for doc in client_signed_documents(db, mandate.id)]


def list_out(db: Session, user: User, mandate: Mandate, policy: Any = None) -> dict[str, Any]:
    """Fassungen des Mandats und die am Stichtag geltende (wie die Engine)."""
    records = mandate_fee_agreement_records(db, mandate.id)
    by_id = {str(r["id"]): r for r in records}
    names = user_names(db, records)
    day = today()
    fees = effective_mandate_fees(db, mandate, policy, day, strict=False)
    labels = ct.MANDATE_FEE_AGREEMENT_LABELS
    active = fees["record"]
    integrity_failed = fees["reason"] == MANDATE_AGREEMENT_INTEGRITY_FAILED
    if integrity_failed:
        status_text = labels["inactive_integrity"].format(date=ct.swiss_date(day.isoformat()))
    elif active is not None:
        key = "active_on" if mandate_agreement_origin(active) == FEE_ORIGIN_AGREED_MANDATE else "active_on_recorded"
        status_text = labels[key].format(date=ct.swiss_date(day.isoformat()), version=active["version"])
    else:
        status_text = _inactive_text(db, mandate, records, fees["reason"], day)
    if not integrity_failed:
        # PK-33d (A1197c P2-1): nur hier (Berateransicht) die Anweisung -- gilt
        # heute nicht mehr die Fassung der gespeicherten Strategie, derselbe Text
        # wie die Veraltet-Meldung der Prognose.
        stale = _strategy_stale_text(db, mandate)
        if stale:  # PK-33e (A1197d P3-6): kein Sachverhalt doppelt -- die Veraltet-Meldung nennt,
            status_text = stale  # was heute gilt (andere Fassung, Ablauf, keine Firmenvorgabe)
    return {
        "items": [agreement_out(r, user, by_id, names) for r in reversed(records)],
        "stichtag": day.isoformat(), "active_version": int(active["version"]) if active else None,
        "active_reason": fees["reason"], "integrity_failed": integrity_failed,
        "active_client_evidence_ok": bool(active and active.get("client_evidence_ok")),
        "evidence_documents": evidence_documents_out(db, mandate),
        "status_text": status_text, "currency": str(getattr(mandate, "base_currency", None) or "CHF"),
        "may_create": user.role in WRITE_ROLES,
        "vat_default": firm_vat_treatment(db, mandate),
    }


def _strategy_policy(db: Session, mandate: Mandate) -> tuple[Any, Any]:
    """Aktuelle Soll-Allokation des Mandats und ihre Policy (Firmenvorgabe)."""
    try:
        ta = current_target_allocation(db, mandate.id)
    except ValueError:
        return None, None
    policy_id = getattr(ta, "policy_id", None)
    policy = db.query(OptimizerPolicy).filter(OptimizerPolicy.id == str(policy_id)).first() if policy_id else None
    return ta, policy


def _inactive_text(db: Session, mandate: Mandate, records: list[dict], reason: str, day: date) -> str:
    """PK-33d/e (A1197c P2-2, A1197d P3-6): ohne Firmenvorgabe (der Policy der
    Strategie bzw. ohne Strategie der einen aktuellen Policy; ohne Policy gibt es
    keine) der Sperrgrund -- dieselbe Regel wie jeder Lauf
    (``fee_agreement_default_block``); abgelaufen ohne Nachfolgerin «ist am
    … abgelaufen; seither gilt die Firmenvorgabe» (wie Kostenausweis, Backtest
    und Veraltet-Meldung); sonst der Grund."""
    labels = ct.MANDATE_FEE_AGREEMENT_LABELS
    iso = day.isoformat()
    _ta, policy = _strategy_policy(db, mandate)
    if policy is None:  # ohne Strategie: die Firmenvorgabe, mit der ein neuer Lauf rechnen wuerde
        current = db.query(OptimizerPolicy).filter(OptimizerPolicy.is_current == 1).limit(2).all()
        policy = current[0] if len(current) == 1 else None
    policy_fee_model_json = getattr(policy, "fee_model_json", None)
    block = fee_agreement_default_block(records, policy_fee_model_json, iso, None)
    if block is not None:
        return ct.fee_agreement_no_default_message(block)
    ended_on = fee_agreement_ended_on(records, iso, reason)
    if ended_on:
        return ct.FEE_AGREEMENT_ENDED[FEE_ORIGIN_AGREED_MANDATE].format(date=ct.swiss_date(ended_on))
    key = "inactive_on" if firm_default_fee_present(policy_fee_model_json) else "inactive_on_no_default"
    return labels[key].format(date=ct.swiss_date(iso), reason=ct.MANDATE_FEE_AGREEMENT_REASONS[reason])


def _strategy_stale_text(db: Session, mandate: Mandate) -> str:
    """Veraltet-Meldung der gespeicherten Strategie wegen der Gebuehrenvereinbarung
    (``strategy_fee_agreement_stale``), sonst leer."""
    ta, policy = _strategy_policy(db, mandate)
    if ta is None:
        return ""
    # G5-Befund (PK-33d): die gespeicherten Randbedingungen sind JSON-Text --
    # ungelesen fehlte die Fassung der Strategie («Berechnet mit der Firmenvorgabe»).
    try:
        stored = json.loads(getattr(ta, "effective_constraints_json", None) or "{}")
    except (TypeError, ValueError):
        stored = {}
    reason, _records = strategy_fee_agreement_stale(db, mandate, stored, policy)
    return str(reason) if reason else ""


def terms_out() -> dict[str, Any]:
    """Alle Texte der Maske (eine Quelle: core.customer_terms)."""
    return {
        "labels": dict(ct.MANDATE_FEE_AGREEMENT_LABELS),
        "fee_kinds": [[key, label] for key, label in FEE_LABELS.items()],
        "schedule_applies_to": list(SCHEDULE_APPLIES_TO),
        "choices": [[k, v] for k, v in ct.MANDATE_FEE_AGREEMENT_CHOICES.items()],
        "schedule_modes": [[k, ct.MANDATE_FEE_SCHEDULE_MODE_LABELS[k]] for k in SCHEDULE_MODES],
        "vat_treatments": [[k, ct.MANDATE_FEE_VAT_LABELS[k]] for k in MANDATE_VAT_TREATMENTS],
        "billing_frequencies": [[k, ct.MANDATE_FEE_BILLING_LABELS[k]] for k in MANDATE_BILLING_FREQUENCIES],
        "evidence_kinds": [[k, ct.MANDATE_FEE_EVIDENCE_LABELS[k]] for k in MANDATE_EVIDENCE_KINDS],
        "statuses": [[k, v] for k, v in ct.MANDATE_FEE_AGREEMENT_STATUS_LABELS.items()],
    }
