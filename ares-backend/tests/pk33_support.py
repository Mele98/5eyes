"""PK-33: Testhilfe -- eine freigegebene Gebuehrenvereinbarung je Mandat anlegen.

Schreibt den Datensatz direkt (wie nach Erfassung und Vier-Augen-Freigabe),
mit dem Pruefwert aus ``core.fee_agreement.mandate_agreement_content_sha256``.
Fuer die Wege Erfassen/Freigeben selbst: tests/test_pk33_mandate_fee_agreement.py.
"""
from __future__ import annotations

import uuid

from core.fee_agreement import MANDATE_AGREEMENT_APPROVED, MANDATE_AGREEMENT_CONTENT_FIELDS, \
    mandate_agreement_content_sha256
from models.mandates import Mandate, MandateFeeAgreement
from models.tenant import DEFAULT_TENANT_ID, Tenant

CREATED_AT = "2026-12-20T09:00:00.000Z"


def add_agreement(session, mandate_id: str, fee_model_json: str, *, valid_from: str = "2026-01-01",
                  valid_until: str | None = None, status: str = MANDATE_AGREEMENT_APPROVED, version: int | None = None,
                  supersedes_id: str | None = None, vat_treatment: str | None = None, agreement_id: str | None = None,
                  created_by: str = "pk33-advisor") -> MandateFeeAgreement:
    """Fassung im Stand ``status`` (Standard: freigegeben); der Mandant kommt aus
    dem Mandat (Altmandat ohne Mandant: Standardmandant). Ohne ``vat_treatment``
    passt die MWST-Behandlung zur Firma (MWST-pflichtig: zzgl. MWST, sonst ohne)."""
    mandate = session.get(Mandate, mandate_id)
    if not mandate.tenant_id:
        mandate.tenant_id = DEFAULT_TENANT_ID
        session.flush()
    if vat_treatment is None:
        tenant = session.get(Tenant, mandate.tenant_id)
        vat_treatment = "plus_vat" if tenant is not None and int(tenant.vat_liable or 0) == 1 else "no_vat"
    if version is None:
        version = 1 + session.query(MandateFeeAgreement).filter(MandateFeeAgreement.mandate_id == mandate_id).count()
    row = MandateFeeAgreement(
        id=agreement_id or str(uuid.uuid4()), tenant_id=mandate.tenant_id, mandate_id=mandate_id,
        client_id=mandate.client_id, version=version, supersedes_id=supersedes_id, status=status,
        valid_from=valid_from, valid_until=valid_until, fee_model_json=fee_model_json, vat_treatment=vat_treatment,
        billing_frequency="quarterly", evidence_kind="signed_agreement", evidence_date="2026-12-15",
        evidence_reference="Ablage Mandat / Gebühren", evidence_document_sha256=None, created_by=created_by,
        created_at=CREATED_AT,
        decided_by="pk33-admin" if status != "pending_approval" else None,
        decided_at="2026-12-21T09:00:00.000Z" if status != "pending_approval" else None,
    )
    row.content_sha256 = mandate_agreement_content_sha256({c: getattr(row, c) for c in MANDATE_AGREEMENT_CONTENT_FIELDS})
    session.add(row)
    session.flush()
    return row


def record_of(row: MandateFeeAgreement) -> dict:
    """Datensatz wie ``services.portfolio_engine_payload.mandate_fee_agreement_by_id``."""
    from core.fee_agreement import MANDATE_AGREEMENT_COLUMNS, mandate_fee_agreement_record

    return mandate_fee_agreement_record({c: getattr(row, c) for c in MANDATE_AGREEMENT_COLUMNS})


def mandate_evidence(row: MandateFeeAgreement) -> str:
    """Beleg eines Laufs auf diese Fassung (wie ``mandate_run_fee_fields``)."""
    from core.fee_agreement import RUN_FEE_SOURCE_MANDATE, run_fee_origin_evidence

    return run_fee_origin_evidence(RUN_FEE_SOURCE_MANDATE, row.id, row.fee_model_json, version=row.version,
                                   mandate_id=row.mandate_id, record_sha256=row.content_sha256)
