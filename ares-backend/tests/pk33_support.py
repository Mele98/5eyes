"""PK-33: Testhilfe -- eine freigegebene Gebuehrenvereinbarung je Mandat anlegen.

Schreibt den Datensatz direkt wie Erfassung und Vier-Augen-Freigabe: INSERT als
offen (die DB erlaubt nichts anderes, PK-33b F3), danach der Entscheid samt
Entscheid-Pruefwert. PK-33b (A1197 F1): mit ``client_signed=True`` (Standard)
zusaetzlich ein ECHTES, vom Kunden unterzeichnetes Archivdokument
(``contract_documents``), an das die Fassung gebunden ist -- nie ein
weggepatchter Nachweis. Fuer die Wege Erfassen/Freigeben selbst:
tests/test_pk33_mandate_fee_agreement.py.
"""
from __future__ import annotations

import base64
import hashlib
import uuid

from sqlalchemy import update

from core.client_signature_proof import zurich_day  # PK-33c: Kalendertag Europe/Zurich
from core.fee_agreement import MANDATE_AGREEMENT_APPROVED, MANDATE_AGREEMENT_CONTENT_FIELDS, \
    MANDATE_AGREEMENT_PENDING, mandate_agreement_content_sha256, mandate_agreement_decision_sha256
from models.mandates import Mandate, MandateFeeAgreement
from models.review import ContractDocument
from models.tenant import DEFAULT_TENANT_ID, Tenant

CREATED_AT = "2026-12-20T09:00:00.000Z"
DECIDED_AT = "2026-12-21T09:00:00.000Z"
CLIENT_SIGNED_AT = "2025-12-15T10:00:00.000Z"


def add_client_signed_contract(session, mandate_id: str, *, signed_at: str = CLIENT_SIGNED_AT,
                               document_type: str = "Beratungsvertrag", signed_by_client: int = 1,
                               deleted_at: str | None = None, pdf: bytes | None = None) -> ContractDocument:
    """Archivierter Vertrag dieses Mandats; Pruefwert aus den Bytes (wie
    services.document_archive)."""
    mandate = session.get(Mandate, mandate_id)
    raw = pdf if pdf is not None else b"%PDF-1.4 pk33b " + uuid.uuid4().hex.encode()
    doc = ContractDocument(
        id=str(uuid.uuid4()), tenant_id=mandate.tenant_id or DEFAULT_TENANT_ID, mandate_id=mandate_id,
        document_type=document_type, title="Vermögensverwaltungsvertrag mit Gebührenteil",
        pdf_base64=base64.b64encode(raw).decode(), checksum_sha256=hashlib.sha256(raw).hexdigest(),
        status="Unterzeichnet" if signed_by_client else "Entwurf", signed_by_advisor=1,
        signed_by_client=signed_by_client, signed_at=signed_at,
        signature_client_signed_at=signed_at if signed_by_client else None,
        signature_client_document_sha256=hashlib.sha256(raw).hexdigest() if signed_by_client else None,
        created_by="pk33-advisor", created_at=CREATED_AT, updated_at=CREATED_AT, deleted_at=deleted_at,
    )
    session.add(doc)
    session.flush()
    return doc


def add_agreement(session, mandate_id: str, fee_model_json: str, *, valid_from: str = "2026-01-01",
                  valid_until: str | None = None, status: str = MANDATE_AGREEMENT_APPROVED, version: int | None = None,
                  supersedes_id: str | None = None, vat_treatment: str | None = None, agreement_id: str | None = None,
                  created_by: str = "pk33-advisor", client_signed: bool = True,
                  document: ContractDocument | None = None) -> MandateFeeAgreement:
    """Fassung im Stand ``status`` (Standard: freigegeben); der Mandant kommt aus
    dem Mandat (Altmandat ohne Mandant: Standardmandant). Ohne ``vat_treatment``
    passt die MWST-Behandlung zur Firma (MWST-pflichtig: zzgl. MWST, sonst ohne).
    ``client_signed``: gebunden an ein vom Kunden unterzeichnetes Archivdokument
    (``document`` oder ein neues); sonst Gesprächsprotokoll ohne Dokument."""
    mandate = session.get(Mandate, mandate_id)
    if not mandate.tenant_id:
        mandate.tenant_id = DEFAULT_TENANT_ID
        session.flush()
    if vat_treatment is None:
        tenant = session.get(Tenant, mandate.tenant_id)
        vat_treatment = "plus_vat" if tenant is not None and int(tenant.vat_liable or 0) == 1 else "no_vat"
    if version is None:
        version = 1 + session.query(MandateFeeAgreement).filter(MandateFeeAgreement.mandate_id == mandate_id).count()
    if client_signed and document is None:
        document = add_client_signed_contract(session, mandate_id)
    row = MandateFeeAgreement(
        id=agreement_id or str(uuid.uuid4()), tenant_id=mandate.tenant_id, mandate_id=mandate_id,
        client_id=mandate.client_id, version=version, supersedes_id=supersedes_id, status=MANDATE_AGREEMENT_PENDING,
        valid_from=valid_from, valid_until=valid_until, fee_model_json=fee_model_json, vat_treatment=vat_treatment,
        billing_frequency="quarterly",
        evidence_kind="signed_agreement" if client_signed else "meeting_minutes",
        evidence_date=zurich_day(document.signature_client_signed_at) if client_signed else "2025-12-15",
        evidence_reference="Ablage Mandat / Gebühren",
        evidence_document_sha256=document.checksum_sha256 if client_signed else None,
        evidence_document_id=document.id if client_signed else None,
        created_by=created_by, created_at=CREATED_AT,
    )
    row.content_sha256 = mandate_agreement_content_sha256({c: getattr(row, c) for c in MANDATE_AGREEMENT_CONTENT_FIELDS})
    session.add(row)
    session.flush()
    if status != MANDATE_AGREEMENT_PENDING:
        decide(session, row, status)
    return row


def decide(session, row: MandateFeeAgreement, status: str = MANDATE_AGREEMENT_APPROVED, *,
           decided_by: str = "pk33-admin", reason: str | None = None) -> None:
    """Entscheid wie services.mandate_fee_agreements._decide (mit Pruefwert)."""
    decision = {"id": row.id, "content_sha256": row.content_sha256, "status": status, "decided_by": decided_by,
                "decided_at": DECIDED_AT, "decision_reason": reason}
    session.execute(update(MandateFeeAgreement).where(MandateFeeAgreement.id == row.id).values(
        status=status, decided_by=decided_by, decided_at=DECIDED_AT, decision_reason=reason,
        decision_sha256=mandate_agreement_decision_sha256(decision)))
    session.flush()
    session.refresh(row)


def record_of(row: MandateFeeAgreement) -> dict:
    """Datensatz wie ``core.fee_agreement.mandate_fee_agreement_record`` (ohne
    DB: Kundennachweis nicht geprueft, ``client_evidence_ok`` False)."""
    from core.fee_agreement import MANDATE_AGREEMENT_COLUMNS, mandate_fee_agreement_record

    return mandate_fee_agreement_record({c: getattr(row, c) for c in MANDATE_AGREEMENT_COLUMNS})


def mandate_evidence(row: MandateFeeAgreement) -> str:
    """Beleg eines Laufs auf diese Fassung (wie ``mandate_run_fee_fields``)."""
    from core.fee_agreement import RUN_FEE_SOURCE_MANDATE, run_fee_origin_evidence

    return run_fee_origin_evidence(RUN_FEE_SOURCE_MANDATE, row.id, row.fee_model_json, version=row.version,
                                   mandate_id=row.mandate_id, record_sha256=row.content_sha256)
