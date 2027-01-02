"""PK-33 (H-361, 30.12.): Gebuehrenvereinbarung je Mandat -- REST-Schnittstelle.

* Angemeldete Mitarbeitende (Sitzungstoken); der Mandant kommt aus der
  Anmeldung, nie aus dem Auftrag. Ein fremdes oder unbekanntes Mandat bzw.
  eine fremde Fassung ergibt auf jeder Route dasselbe neutrale 404.
* Lesen: Firmen-Admin, Beratung (eigene Kunden), Lesesicht. Erfassen:
  Beratung und Firmen-Admin. Freigeben/Ablehnen: Firmen-Admin als zweite
  Person (nie die erfassende). Zurueckziehen: erfassende Person oder
  Firmen-Admin. Die Plattformrolle ``super_admin`` ist gesperrt (403).
* Fehler im Format der Anwendung (``detail.reason_code``, ``detail.message``);
  413 ueber ``MAX_BODY_BYTES``, 422 bei ungueltigen Angaben, 409 bei einem
  verlorenen gleichzeitigen Entscheid.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from core.fee_agreement import (
    FEE_KEYS,
    MANDATE_BILLING_FREQUENCIES,
    MANDATE_EVIDENCE_KINDS,
    MANDATE_VAT_TREATMENTS,
    SCHEDULE_MAX_TIERS,
    SCHEDULE_MODES,
)
from database import get_db
from models.mandates import Mandate
from models.users import User
from services import mandate_fee_agreements as mfa
from services.auth import get_current_user, get_mandate_for_user_or_404
from services.portfolio_engine_payload import mandate_fee_agreement_records

router = APIRouter(tags=["Gebührenvereinbarung je Mandat"])

_TEXT = {"type": ["string", "null"]}
_FEE_CHOICE = {"type": ["string", "null"], "description": "Satz in % p.a. als Text (z. B. «0.80»), "
               "«not_applicable» oder «schedule» (Staffel)"}
_BODY_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["valid_from", "fees", "vat_treatment", "billing_frequency", "evidence"],
    "properties": {
        "valid_from": {"type": "string", "format": "date"},
        "valid_until": {"type": ["string", "null"], "format": "date", "description": "inklusiv; leer = unbefristet"},
        "fees": {"type": "object", "additionalProperties": False,
                 "properties": {key: _FEE_CHOICE for key in FEE_KEYS}},
        "schedule": {"type": ["object", "null"], "additionalProperties": False, "properties": {
            "mode": {"type": "string", "enum": list(SCHEDULE_MODES)},
            "tiers": {"type": "array", "minItems": 1, "maxItems": SCHEDULE_MAX_TIERS, "items": {
                "type": "object", "additionalProperties": False, "properties": {
                    "up_to_chf": {**_TEXT, "description": "Obergrenze der Stufe in CHF; letzte Stufe leer"},
                    "rate_percent": {"type": "string"}}}},
            "minimum_fee_chf": _TEXT, "flat_fee_chf": _TEXT}},
        "vat_treatment": {"type": "string", "enum": list(MANDATE_VAT_TREATMENTS)},
        "billing_frequency": {"type": "string", "enum": list(MANDATE_BILLING_FREQUENCIES)},
        "evidence": {"type": "object", "additionalProperties": False, "required": ["kind", "date", "reference"],
                     "properties": {"kind": {"type": "string", "enum": list(MANDATE_EVIDENCE_KINDS)},
                                    "date": {"type": "string", "format": "date"},
                                    "reference": {"type": "string", "maxLength": mfa.TEXT_MAX_CHARS},
                                    "document_id": _TEXT}},
        "supersedes_version": {"type": ["integer", "null"], "minimum": 1},
    },
}
_CREATE_BODY = {"requestBody": {"required": True, "content": {"application/json": {"schema": _BODY_SCHEMA}}}}
_REJECT_BODY = {"requestBody": {"required": True, "content": {"application/json": {"schema": {
    "type": "object", "additionalProperties": False, "required": ["reason"],
    "properties": {"reason": {"type": "string", "maxLength": mfa.REASON_MAX_CHARS}}}}}}}


async def _bounded_json(request: Request) -> object:
    """Body hoechstens ``MAX_BODY_BYTES``: Content-Length vorab, sonst beim
    Lesen abbrechen (413)."""
    declared = request.headers.get("content-length")
    if declared is not None and (not declared.isdigit() or int(declared) > mfa.MAX_BODY_BYTES):
        raise mfa.MandateFeeAgreementError(413, "MFA_BODY_TOO_LARGE", max_bytes=mfa.MAX_BODY_BYTES)
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > mfa.MAX_BODY_BYTES:
            raise mfa.MandateFeeAgreementError(413, "MFA_BODY_TOO_LARGE", max_bytes=mfa.MAX_BODY_BYTES)
        chunks.append(chunk)
    return mfa.loads_body(b"".join(chunks))


def _mandate(mandate_id: str, db: Session, user: User) -> Mandate:
    mfa.assert_reader(user)
    return get_mandate_for_user_or_404(mandate_id, db, user)


def _one(db: Session, user: User, mandate: Mandate, agreement_id: str) -> dict:
    records = mandate_fee_agreement_records(db, mandate.id)
    by_id = {str(r["id"]): r for r in records}
    record = by_id.get(str(agreement_id))
    if record is None:
        raise mfa.MandateFeeAgreementError(404, "MFA_NOT_FOUND")
    return mfa.agreement_out(record, user, by_id, mfa.user_names(db, [record]))


def require_fee_agreement_reader(user: User = Depends(get_current_user)) -> User:
    """Rollen-Dependency (H-180-Inventar): lesen Admin, Beratung, Nur-Lesen;
    die Plattformrolle nie (MFA_PLATFORM_ROLE)."""
    mfa.assert_reader(user)
    return user


def require_fee_agreement_writer(user: User = Depends(get_current_user)) -> User:
    """Rollen-Dependency (H-180-Inventar): schreiben nur Admin und Beratung;
    wer freigeben darf (Firmen-Admin, zweite Person), prueft der Dienst."""
    mfa.assert_writer(user)
    return user


@router.get("/mandate-fee-agreements/terms", summary="Texte der Maske (eine Quelle: customer_terms)")
def terms(user: User = Depends(require_fee_agreement_reader)) -> dict:
    return mfa.terms_out()


@router.get("/mandates/{mandate_id}/fee-agreements", summary="Fassungen der Gebührenvereinbarung des Mandats")
def list_agreements(mandate_id: str, user: User = Depends(require_fee_agreement_reader), db: Session = Depends(get_db)) -> dict:
    return mfa.list_out(db, user, _mandate(mandate_id, db, user))


@router.post("/mandates/{mandate_id}/fee-agreements", status_code=201, openapi_extra=_CREATE_BODY,
             summary="Neue Fassung erfassen (wartet auf die Vier-Augen-Freigabe)")
async def create_agreement(mandate_id: str, request: Request, user: User = Depends(require_fee_agreement_writer),
                           db: Session = Depends(get_db)) -> dict:
    mandate = _mandate(mandate_id, db, user)
    data = await _bounded_json(request)
    row = mfa.create_agreement(db, user, mandate, data)
    db.commit()
    return _one(db, user, mandate, row.id)


@router.get("/mandates/{mandate_id}/fee-agreements/{agreement_id}", summary="Eine Fassung")
def read_agreement(mandate_id: str, agreement_id: str, user: User = Depends(require_fee_agreement_reader),
                   db: Session = Depends(get_db)) -> dict:
    return _one(db, user, _mandate(mandate_id, db, user), agreement_id)


@router.post("/mandates/{mandate_id}/fee-agreements/{agreement_id}/approve",
             summary="Freigeben (Firmen-Admin, zweite Person)")
def approve_agreement(mandate_id: str, agreement_id: str, user: User = Depends(require_fee_agreement_writer),
                      db: Session = Depends(get_db)) -> dict:
    mandate = _mandate(mandate_id, db, user)
    mfa.approve_agreement(db, user, mandate, agreement_id)
    db.commit()
    return _one(db, user, mandate, agreement_id)


@router.post("/mandates/{mandate_id}/fee-agreements/{agreement_id}/reject", openapi_extra=_REJECT_BODY,
             summary="Ablehnen (Firmen-Admin, zweite Person, mit Begründung)")
async def reject_agreement(mandate_id: str, agreement_id: str, request: Request,
                           user: User = Depends(require_fee_agreement_writer), db: Session = Depends(get_db)) -> dict:
    mandate = _mandate(mandate_id, db, user)
    data = await _bounded_json(request)
    if not isinstance(data, dict) or set(data) - {"reason"}:
        raise mfa.MandateFeeAgreementError(422, "MFA_BODY_INVALID")
    mfa.reject_agreement(db, user, mandate, agreement_id, data.get("reason"))
    db.commit()
    return _one(db, user, mandate, agreement_id)


@router.post("/mandates/{mandate_id}/fee-agreements/{agreement_id}/withdraw", openapi_extra=_REJECT_BODY,
             summary="Offene Fassung zurückziehen (einreichende Person oder Firmen-Admin, mit Begründung)")
async def withdraw_agreement(mandate_id: str, agreement_id: str, request: Request,
                             user: User = Depends(require_fee_agreement_writer), db: Session = Depends(get_db)) -> dict:
    mandate = _mandate(mandate_id, db, user)
    data = await _bounded_json(request)
    if not isinstance(data, dict) or set(data) - {"reason"}:
        raise mfa.MandateFeeAgreementError(422, "MFA_BODY_INVALID")
    mfa.withdraw_agreement(db, user, mandate, agreement_id, data.get("reason"))
    db.commit()
    return _one(db, user, mandate, agreement_id)
