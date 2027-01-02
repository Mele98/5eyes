import csv
import difflib
import hashlib
import io
import json
from types import SimpleNamespace
import logging
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, Response, UploadFile
from pydantic import ValidationError
from sqlalchemy.orm import Session
from sqlalchemy import bindparam, func, or_, text, update
from sqlalchemy.exc import IntegrityError
from core.db_integrity import is_check_constraint_violation, raise_if_check_violation
from datetime import date, datetime, timezone
from config import settings
from database import get_db, new_uuid
from models.users import User
from core.http_filenames import content_disposition
from core.product_beta import format_equity_beta
from core.holdings_rule import holding_selection_order  # A1205e A2
from core.fee_agreement import RUN_FEE_SOURCE_POLICY, agreement_record_sha256, run_fee_origin_evidence  # fee6d
from core import sustainability_preference
from core.reason_codes import DomainError, ReasonCode
from models.mandates import Mandate
from models.review import (
    ReviewTrigger, AdvisoryLog, ContractDocument,
    ConflictOfInterestDisclosure, Product, ProductSuitability,
    ProductUniverseEntry,
    RecommendationRun, RecommendationPosition, RecommendationHolding, AuditLog,
    ClientInformationDelivery, CONFLICT_MITIGATION_ACTIONS,
)
from models.allocation import BuildingBlock, CapitalMarketAssumption, OptimizerPolicy, TargetAllocation
from models.profiling import RiskAssessment, SuitabilityCheck
from models.tenant import (
    DEFAULT_TENANT_ID, KYC_REVIEW_GENESIS, KycReviewPolicy, KycReviewPolicyActivation, Tenant, TenantLegalProfile,
)
from schemas.review import (
    StrategyOptionCoverageResponse,
    master_data_consistency_errors, format_validation_error_de, normalize_csv_import_formats,
    ReviewTriggerCreate, ReviewTriggerResolve, ReviewTriggerResponse,
    ReviewTriggerFrequencyUpdate, CalendarFeedTokenResponse,
    normalize_trigger_frequency, trigger_frequency_months,
    AdvisoryLogCreate, AdvisoryLogUpdate, AdvisoryLogResponse,
    ContractDocumentCreate, ContractDocumentSign, ContractDocumentResponse,
    ConflictDisclosureCreate, ConflictDisclosureResponse,
    ConflictDiscloseRequest, ConflictAcknowledgeRequest,
    ConflictMitigateRequest, ConflictAttachDocumentRequest,
    ProductCreate, ProductUpdate, ProductResponse,
    ProductEligibilityApprovalRequest, ProductEligibilityApprovalResponse,
    ProductEligibilityDraftItem, ProductEligibilityDraftsResponse,
    ProductBulkImportRequest, ProductImportResponse, ProductImportResultItem,
    ProductMarketOverrideRequest, ProductMarketOverrideResponse,
    ProductIdMappingPreviewRequest, ProductIdMappingPreviewResponse,
    ProductIdMappingApplyRequest, ProductIdMappingApplyResponse,
    ProductIdMappingBatchApplyRequest, ProductIdMappingBatchApplyResponse,
    ProductReferencePreviewRequest, ProductReferencePreviewResponse,
    ProductReferenceApplyRequest, ProductReferenceApplyResponse,
    ProductReferenceBatchApplyRequest, ProductReferenceBatchApplyResponse,
    ProductUniverseEntryCreate, ProductUniverseEntryUpdate, ProductUniverseEntryResponse,
    RecommendationRunCreate, RecommendationRunResponse, RecommendationFinalizeResponse, finalize_warning_codes,
    AdvisoryEnvelopeFreshnessResponse,
    AdvisoryEnvelopeResponse,
    RecommendationPositionCreate, RecommendationPositionResponse,
    RecommendationHoldingUpsert, RecommendationHoldingResponse,
    RecommendationGenerateRequest, RecommendationGenerateResponse,
    TenantLegalProfileUpdate, TenantLegalProfileResponse,
    ClientInformationDeliveryCreate, ClientInformationDeliveryResponse,
    ClientOnboardingStatusResponse,
    KycReviewPolicyActivate, KycReviewPolicyCreate, KycReviewPolicyOverview, KycReviewPolicyResponse,
    ProductEvidenceApprovalRequest, ProductEvidenceImportItem, ProductEvidenceImportRequest,
    ProductEvidenceImportResponse, ProductEvidenceItemCreate, ProductEvidenceItemResponse,
    ProductEvidenceLifecycleRequest, ProductEvidenceOverviewEntry,
)
from price_updater import summarize_price_quality
from services import advisory_log_service as _advisory_log
from services.auth import COMPLIANCE_APPROVER_ROLES, get_accessible_client_ids, get_accessible_mandate_ids, get_client_for_user_or_404, get_current_user, get_mandate_for_user_or_404, has_global_client_access, require_advisor, require_admin, require_client_flow_reader, require_compliance_approver, require_reference_package_reader, require_staff, same_person, COMPLIANCE_REVIEWER_ROLE, READONLY_ROLE, assert_compliance_reviewer_ready, short_user_agent, _resolve_tenant_id_for_user, _effective_strict_tenant_isolation, set_tenant_context, operator_bypass, bind_session_to_account, require_tenant_for_new_record, grant_global_reference_write
from services.auth import require_product_catalog_reader, require_product_data_manager  # H285-11
from services.recommendation_release_gate import assert_contract_layer_release_eligible  # H-179 L2/L3
from services.audit import gate_block_audit, log, release_block_audit, restore_tenant_after_rollback
# Bugfix 2026-08-07 (CEO/CFO/CIO-Audit): Quell-IP fuer Review-/Suitability-/
# Empfehlungs-Aenderungen im Audit-Log.
# CCX-P1: direkt aus services.auth (derselbe Helfer, den routers.auth nur
# weiterreicht) -- Router importieren keine Router (Architektur-Ratsche).
from services.auth import extract_client_ip as _extract_client_ip
from services.advisory_finalization import (
    call_with_fx_basis_audit,
    current_advisory_envelope,
    current_envelope_freshness,
    finalize_advisory_decision,
)
from services.advisory_report_cache import invalidate_mandate as invalidate_advisory_cache
from services.data_classification import enforce_data_classification
# RateLimitError ueber den Client, der ihn wirft: ausdruecklicher Re-Export
# (``services.eodhd_client.__all__``), dieselbe Klasse wie in
# services.market_data.exceptions. Offen benannt: das spart die direkte
# Modulkante, die E4-5 fuer services.solver_admission braucht (Fan-out bleibt
# 43, Basis nicht angehoben); die fachliche Abhaengigkeit von der Ausnahme
# besteht weiter. Begruendung und gepruefte Alternativen im PR-Text (#1081).
from services.eodhd_client import RateLimitError, preview_eodhd_reference
from services.solver_admission import admit_recommendation as _admit_recommendation_slot  # E4-5
from services.openfigi_client import map_openfigi_exchange_code, preview_openfigi_mapping
from services.preference_snapshot import (
    ReasonCodedConflictError,
    enforce_products_against_allocation_snapshot,
)
from services.portfolio_data_release_gate import assert_portfolio_data_release_eligible
from services.portfolio_engine import (
    _current_target_allocation_or_none,
    run_ter_lookup,
    ensure_default_products,
    _norm_text, _reference_template_values,
    _normalize_preferences,
    _resolve_jurisdiction_context,
    _risk_score_bucket,
    strategy_option_coverage,
    build_recommendation_payload_from_run,
    build_run_context,
    build_target_payload_from_allocation,
    generate_recommendation_run,
    require_strategy_ready_assessment,
    ensure_runtime_reference_data,
    resolve_product_pool,
    _coverage_needed_sub_asset_classes,
    firm_liquidity_slots,
    _current_risk_assessment_or_none,
    _tenant_visible_products_query,
    eligible_slot_products,
    resolve_recommendation_preferences,
    slot_choice, firm_has_own_product_universe,
)
from services.product_market_data import (
    currency_mismatch_warning,
    normalize_exchange_code,
    resolve_market_profile,
)
from services.recommendation_release_gate import (
    PRODUCT_DATA_LOCK_PREFIX,
    CHANNEL_FINALIZATION,
    CHANNEL_SIGNATURE,
    CLIENT_INFORMATION_DOCUMENT_TYPE,
    CLIENT_INFORMATION_TEMPLATE_VERSION,
    CLIENT_INFORMATION_TENANT_DATA_MISSING,
    CONTRACT_CONCLUSION_DOCUMENT_TYPES,
    LEGAL_PROFILE_FIELDS,
    RECOMMENDATION_DOCUMENT_TYPES,
    SIGNOFF_BOUND_DOCUMENT_TYPES,
    SUPERVISION_LABELS,
    assert_client_onboarding_release_eligible,
    assert_document_sustainability_floor,
    assert_preference_document_bound,
    assert_preference_release_ready,
    assert_recommendation_release_eligible,
    assert_retrocession_release_eligible,
    assert_sustainability_preference_floor,
    preference_state,
    verify_archive_replay,
    assert_risk_signoff_release_eligible,
    client_onboarding_status,
    kyc_approver_account,
    kyc_review_effective_from,
    kyc_review_jurisdiction,
    kyc_review_policy_chain,
    kyc_review_policy_defect,
    resolve_kyc_review_policy,
    legal_profile_hash,
    legal_profile_missing_fields,
    load_tenant_legal_profile,
    mandate_tenant_id,
    row_seal,
    contract_concluded_at,
    risk_budget_release_errors,
    record_signature_publication,
    require_signature_envelope,
)
from services.review_engine import (
    SYSTEM_REVIEW_REFRESH_ATTEMPTS,
    ReviewAnchorDataError,
    SystemReviewInputsChanged,
    _add_months,
    apply_system_review_refresh,
    prepare_system_review_refresh,
    refresh_system_review_triggers,
    zurich_calendar_day,
)
from services.signature_artifact import CLIENT_SIGNATURE_REQUIRES_CLIENT_PRINCIPAL
from services.suitability_audit import audit_mandate_suitability, suitability_gate_blocks
from services.product_eligibility_finalization import finalization_eligibility_findings, saa_bucket_reconciliation_warnings
from services.product_eligibility_governance import (
    ProductDataVersionMismatch,
    RuleApprovalConflict,
    approve_product_data_version,
    parse_utc_timestamp,
)
from services.product_eligibility import (
    assert_product_evidenced,
    assert_run_positions_evidenced,
    derive_service_mode,
    is_eligible_candidate,
    # RC-CH-1 Teil 2b: Alias -- gleichnamige Funktion (db, mandate) aus
    # recommendation_release_gate (H8) wird oben importiert.
    mandate_tenant_id as eligibility_mandate_tenant_id,
    approve_product_evidence_items,
    bind_run_product_evidence,
    close_product_evidence_item,
    create_product_evidence_draft,
    product_evidence_overview,
    ProductEvidenceContext,
    customer_exclusion_evidence,
    PRODUCT_UNIVERSE_NOT_CONFIGURED_MESSAGE,
    require_product_in_pool,
    snapshot_run_product_evidence,
    # Codex H-291 3.1: wesentliche Produktaenderung -> Sperre bis Freigabe.
    PRODUCT_DATA_NON_MATERIAL_FIELDS,
    material_product_changes,
    product_data_pending,
    material_product_view,
    reapproval_jurisdictions,
    reauthor_tenant_product_rule_on_import,
    suspend_rules_for_material_change,
)
from services.review_calendar_feed import (
    build_ics_feed,
    issue_calendar_feed_token,
    resolve_user_by_calendar_feed_token,
    revoke_calendar_feed_token,
)
from services.risk_assessment_semantics import (
    OVERRIDE_AFTER_ALLOCATION_MESSAGE as _OVERRIDE_AFTER_ALLOCATION_MESSAGE,
    assessment_overridden_after_allocation as _assessment_overridden_after_allocation,
)

router = APIRouter(tags=["Review & Dokumente"])
products_router = APIRouter(prefix="/products", tags=["Produkte"])
recommendations_router = APIRouter(tags=["Empfehlungen"])
dashboard_router = APIRouter(prefix="/dashboard", tags=["Dashboard"])
logger = logging.getLogger(__name__)

_HOLDING_MUTABLE_FIELDS = (
    "depot_bank",
    "custody_account_number",
    "as_of_date",
    "units_milli",
    "market_value_rappen",
    "avg_cost_price_rappen",
    "source",
    "notes",
)


def _legacy_text_variants(value: str) -> tuple[str, ...]:
    variants = {value}
    variants.add(
        value.replace("ä", "ae").replace("ö", "oe").replace("ü", "ue")
    )
    try:
        latin1_variant = value.encode("utf-8").decode("latin1")
        variants.add(latin1_variant)
        variants.add(latin1_variant.encode("utf-8").decode("latin1"))
    except UnicodeError:
        pass
    return tuple(item for item in variants if item)


ACTIVE_TRIGGER_STATUS_VALUES = _legacy_text_variants("Ausgelöst")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _get_mandate_or_404(mandate_id: str, db: Session, current_user: User) -> Mandate:
    return get_mandate_for_user_or_404(mandate_id, db, current_user)


def _get_recommendation_run_or_404(
    mandate_id: str,
    run_id: str,
    db: Session,
    current_user: User,
) -> RecommendationRun:
    _get_mandate_or_404(mandate_id, db, current_user)
    run = db.query(RecommendationRun).filter(
        RecommendationRun.id == run_id,
        RecommendationRun.mandate_id == mandate_id,
    ).first()
    if not run:
        raise HTTPException(status_code=404, detail="Empfehlung nicht gefunden")
    return run


def _get_product_or_404(product_id: str, db: Session, current_user: User | None = None) -> Product:
    """AUTH-TEN-05 (Codex-Audit 2026-08-25): analog zu _active_products_query
    oben -- ein Produkt mit gesetztem tenant_id ist PRIVAT fuer genau diesen
    Tenant (siehe models/review.py::Product.tenant_id-Docstring). Dieser
    Einzel-Lookup liess bisher trotzdem JEDEN Admin/Advisor (auch einer
    ANDEREN Firma) ein fremdes privates Produkt aendern/mappen/als manuelle
    Position referenzieren -- der zentrale Produktlookup hatte schlicht
    keinen Tenant-Filter. Durchgesetzt nur in einer echten Multi-Tenant-
    Installation (strict_tenant_isolation) -- Tier-1 (kein Tenant-Konzept,
    ein einzelner Betreiber) bleibt komplett unveraendert. Fremde IDs
    liefern 404 (nicht 403), damit die Existenz nicht geleakt wird."""
    product = db.query(Product).filter(
        Product.id == product_id,
        Product.deleted_at.is_(None),
    ).first()
    if not product:
        raise HTTPException(status_code=404, detail="Produkt nicht gefunden")
    if current_user is not None and _effective_strict_tenant_isolation(settings):
        product_tid = str(getattr(product, "tenant_id", None) or "").strip()
        if product_tid:
            user_tid = _resolve_tenant_id_for_user(current_user)
            if product_tid != str(user_tid).strip():
                raise HTTPException(status_code=404, detail="Produkt nicht gefunden")
    return product


GLOBAL_CATALOG_WRITE_FORBIDDEN_DETAIL = (
    "Globale Katalogfonds gelten fuer alle Verwaltungen und koennen hier nicht "
    "geaendert oder deaktiviert werden. Nutzen Sie fuer Ihre Verwaltung die "
    "Positivliste (Fonds-Universum) oder erfassen Sie einen eigenen Fonds."
)


def _may_write_global_catalog(current_user: User) -> bool:
    """AUDIT-FIX Fondsuniversum R3/F1 (2026-11): globale Katalogfonds
    (Product.tenant_id IS NULL) wirken fuer JEDEN Tenant. In einer echten
    Multi-Tenant-Installation (strict_tenant_isolation) darf sie nur die
    bestehende Plattform-Rolle super_admin aendern -- ein firmengebundener
    admin bekam bisher 200 und konnte fremden Firmen Fonds deaktivieren oder
    die TER verfaelschen. Tier-1 (ein Betreiber, kein Tenant-Konzept) bleibt
    unveraendert, gleiches Muster wie CMA/FX in services/auth.py
    (require_portfolio_management / *_for_global_reference_data)."""
    if getattr(current_user, "role", None) == "super_admin":
        return True
    return not _effective_strict_tenant_isolation(settings)


def _get_product_for_write_or_404(product_id: str, db: Session, current_user: User) -> Product:
    """Wie _get_product_or_404, plus 403 (fail-closed) fuer Schreibzugriffe
    auf globale Katalogfonds ohne Plattform-Recht (R3/F1)."""
    product = _get_product_or_404(product_id, db, current_user)
    if product.tenant_id is None and not _may_write_global_catalog(current_user):
        raise HTTPException(status_code=403, detail=GLOBAL_CATALOG_WRITE_FORBIDDEN_DETAIL)
    if product.tenant_id is None:
        # H-222 (PostgreSQL-Knopf-Sweep): globale Katalogzeilen sind unter RLS nur per
        # Operator-Bypass schreibbar. Der Schreibzugriff ist hier bereits erlaubt
        # (Tier 1 bzw. Plattformbetreiber); ohne Freigabe traf das UPDATE 0 Zeilen
        # (StaleDataError, 500). Der Bypass oeffnet sich nur fuer den Flush dieser
        # globalen Zeilen (services.tenant_context.grant_global_reference_write).
        grant_global_reference_write(db)
    return product


def _writable_products_query(db: Session, current_user: User):
    """Kandidaten fuer die Batch-Schreibpfade (OpenFIGI/EODHD auto-apply):
    ohne Plattform-Recht nur die eigenen Fonds, nie der globale Katalog."""
    tenant_id = _resolve_tenant_id_for_user(current_user)
    q = _active_products_query(db, tenant_id=tenant_id)
    if not _may_write_global_catalog(current_user):
        q = q.filter(Product.tenant_id == tenant_id)
    return q


def _enforce_run_preferences(
    db: Session, mandate: Mandate, run: RecommendationRun, *, context: str, products=None,
) -> str | None:
    """ESG-P0-3: Positionen (bzw. ``products`` = [(position_id, Product)]) des
    Runs gegen den Praeferenz-Snapshot seiner TA pruefen. Verstoss -> 409 mit
    Reason-Code und betroffenen Positionen; Legacy-TA -> Warnung (Rueckgabe)."""
    allocation = db.query(TargetAllocation).filter(
        TargetAllocation.id == run.target_allocation_id,
        TargetAllocation.mandate_id == mandate.id,
    ).first() if run.target_allocation_id else None
    if allocation is None:
        return None  # Finalisierung meldet die fehlende TA bereits als Fehler.
    if products is None:
        positions = db.query(RecommendationPosition).filter(RecommendationPosition.run_id == run.id).all()
        by_id = {
            product.id: product for product in db.query(Product).filter(
                Product.id.in_([p.product_id for p in positions if p.product_id])
            ).all()
        } if positions else {}
        products = [(p.id, by_id[p.product_id]) for p in positions if p.product_id in by_id]
    assessment = db.query(RiskAssessment).filter(RiskAssessment.id == run.assessment_id).first() if run.assessment_id else None
    try:
        return enforce_products_against_allocation_snapshot(
            db, mandate, allocation, products,
            score_bucket=_risk_score_bucket(assessment) if assessment else 0, context=context,
        )
    except ReasonCodedConflictError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=exc.http_detail()) from exc
    except ValueError as exc:
        # Beschaedigter Snapshot o.ae.: fail-closed statt ungeprueft.
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def _enforce_run_cma_currency(db: Session, mandate: Mandate, run: RecommendationRun) -> str | None:
    """CMA-CURRENCY-GUARD-001: Basiswaehrung des Mandats != Waehrungsbasis der
    CMA des Runs -> 409 CMA_CURRENCY_MISMATCH, ausser der Berater hat die
    Abweichung im Praeferenz-Snapshot der Soll-Allokation dokumentiert
    bestaetigt (``cmaCurrencyMismatchReason``). Rueckgabe: Audit-Warnung bei
    bestaetigter Abweichung, sonst None."""
    from services.cma_currency_guard import (
        STATUS_ACKNOWLEDGED,
        CmaCurrencyMismatchError,
        enforce_release,
        evaluate_cma_currency,
    )
    from services.portfolio_engine import _allocation_snapshot_preferences

    cma = db.query(CapitalMarketAssumption).filter(
        CapitalMarketAssumption.id == run.capital_market_assumptions_id,
    ).first() if run.capital_market_assumptions_id else None
    if cma is None:
        return None  # "keine gueltige CMA-Version" meldet die Validierung.
    allocation = db.query(TargetAllocation).filter(
        TargetAllocation.id == run.target_allocation_id,
        TargetAllocation.mandate_id == mandate.id,
    ).first() if run.target_allocation_id else None
    try:
        preferences = _allocation_snapshot_preferences(allocation)
    except ValueError:
        preferences = None
    guard = evaluate_cma_currency(db, mandate, cma, preferences)
    try:
        enforce_release(guard, context="finalization")
    except CmaCurrencyMismatchError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=exc.http_detail()) from exc
    if guard["status"] == STATUS_ACKNOWLEDGED:
        return f"{guard['message']} Beraterbestaetigung: {guard['acknowledgement_reason']}"
    return None


def _validate_recommendation_for_finalization(db: Session, mandate: Mandate, run: RecommendationRun) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    if run.result_status != "Draft":
        errors.append("Nur Draft-Empfehlungen koennen finalisiert werden.")
    assessment = db.query(RiskAssessment).filter(
        RiskAssessment.id == run.assessment_id,
        RiskAssessment.mandate_id == mandate.id,
        RiskAssessment.deleted_at.is_(None),
    ).first() if run.assessment_id else None
    if not assessment:
        errors.append("Empfehlung hat kein gueltiges Risikoprofil.")
    elif not assessment.is_current:
        errors.append("Empfehlung basiert nicht auf dem aktuellen Risikoprofil.")
    allocation = db.query(TargetAllocation).filter(
        TargetAllocation.id == run.target_allocation_id,
        TargetAllocation.mandate_id == mandate.id,
        TargetAllocation.deleted_at.is_(None),
    ).first() if run.target_allocation_id else None
    if not allocation:
        errors.append("Empfehlung hat keine gueltige Soll-Allokation.")
    elif not allocation.is_current:
        # Analog zum Risikoprofil-Gate oben: eine finalisierte Empfehlung MUSS auf der
        # aktuellen Soll-Allokation basieren. Sonst wird der Run zwar Final, ist aber
        # ueber get_current_recommendation_payload (filtert auf is_current-Allokation)
        # nicht mehr auffindbar -> verwaister Final-Zustand.
        errors.append("Empfehlung basiert nicht auf der aktuellen Soll-Allokation.")
    elif assessment and allocation.based_on_assessment_id and allocation.based_on_assessment_id != assessment.id:
        errors.append("Soll-Allokation und Risikoprofil der Empfehlung passen nicht zusammen.")
    elif assessment and _assessment_overridden_after_allocation(allocation, assessment):
        # RISK-OVERRIDE-STALENESS-001: Override in place (gleiche id) nach der
        # Generierung -- die Allokation gehoert zum alten Profil.
        errors.append(_OVERRIDE_AFTER_ALLOCATION_MESSAGE)
    # RISK-BUDGET-FINALIZATION-001 (Audit 2026-10-04, Kontrollrunde 46):
    # `services/mandate_lock_audit.py` berechnet seit laengerem einen harten
    # Lock-Reason `risk_budget_violated`, sobald die Risky-Fraktion einer
    # Allokation ihr Risikobudget uebersteigt -- und diese Validierung las ihn
    # nie. Eine Empfehlung, deren verankerte Soll-Allokation das Budget des
    # Kunden krass verletzt (Audit-Groessenordnung: 5627 gegen 100 bps), wurde
    # klaglos "Final". Das ist derselbe Befund wie COST-FINALIZATION-001 eine
    # Ebene weiter: die Engine ERKENNT den Zustand, das Zertifizierungs-Gate
    # fragt ihn nicht ab.
    #
    # Geprueft wird die ALLOKATION DIESES RUNS, nicht der mandatsweite Lock.
    # Der Lock liest die jeweils aktuelle TargetAllocation; das ist fuer eine
    # Mandatsmaske richtig, fuer die Zertifizierung eines konkreten Runs aber
    # der falsche Bezug -- er koennte einen Run an einer fremden, neueren
    # Allokation scheitern lassen oder umgekehrt durchlassen. Die typisierten
    # Spalten der verankerten Allokation sind der praezise Bezug.
    #
    # Heilmittel vorhanden (sonst waere das Gate nicht sicher, sondern
    # funktionsunfaehig): die Verletzung entsteht, wenn das Budget mit den
    # gewaehlten Bausteinen und Pflicht-Bandbreiten strukturell nicht
    # erreichbar ist. Genau das sagt die Engine dem Berater bereits im
    # Reasoning-Trail ("bitte Risikoprofil oder Bausteine im
    # Beratungsgespraech pruefen"); nach einer Anpassung und Neugenerierung
    # liegt die Allokation im Budget. Eine Empfehlung, die das Risikobudget
    # verletzt, DARF nicht zertifizierbar sein -- #AA-1 gibt dem Berater eine
    # Strategie zum Ansehen, nicht eine zum Freigeben.
    #
    # RISK-BUDGET-RELEASE-GATE (2026-10-21): die Pruefung lebt jetzt in
    # services/recommendation_release_gate.py, damit Finalisierung,
    # Advisory-PDF, Signatur und Handoff EIN Urteil teilen. Ein fehlender
    # Nachweis (Ist-Risikoanteil oder Budget fehlt/unlesbar) ist ein FEHLER,
    # keine Warnung mehr: "nicht belegbar" ist nicht "eingehalten" -- eine
    # Allokation, deren Nachweis-Spalten (samt context_artifacts_required)
    # auf "legacy" zurueckgeschrieben wurden, darf nicht als Warnung
    # durchrutschen. Ein fehlendes Budget meldet die Integritaetspruefung
    # unten nicht mehr doppelt, weil sie nur bei leerer Fehlerliste laeuft.
    if allocation is not None:
        errors.extend(risk_budget_release_errors(allocation))
    # COST-FINALIZATION-001 (CERT-COST-CONFLICT-001, 2026-10-13): die
    # Validierung prueft Risikoprofil, Soll-Allokation und Policy -- aber
    # nie den Nachweiszustand der Interessenkonflikte. Ein Mandat mit einer
    # nie offengelegten Retrozession liess sich damit zertifizieren, und das
    # FIDLEG-Dokument ging mit genau dem Konflikt an den Kunden, dessen
    # Offenlegung Art. 25/26 verlangt.
    #
    # Das Gate steht ABSICHTLICH erst jetzt im Code: vor den
    # Aufloesungs-Endpunkten (/disclose, /acknowledge, /mitigate,
    # /attach-document) haette es jedes Mandat mit einer einzigen
    # Konfliktzeile blockiert, OHNE dass ein Berater sie aufloesen koennte.
    # Fail-closed waere dann nicht sicher gewesen, sondern funktionsunfaehig.
    #
    # Der Zustand kommt aus demselben Resolver wie der Advisory-Report
    # (CONFLICT-STATE-001), damit Gate und Bericht nicht auseinanderlaufen.
    from services.advisory_report import _build_conflict_disclosures

    conflicts = _build_conflict_disclosures(db, mandate)
    evidence_status = str(conflicts.get("evidence_status") or "")
    if evidence_status == "indeterminate":
        # Widerspruechlich oder nicht lesbar -- hier ist nicht einmal klar,
        # WAS zu tun ist. Eine Zertifizierung auf unklarer Grundlage ist
        # schlechter als keine.
        errors.append(
            "Der Nachweiszustand der Interessenkonflikte ist unklar "
            "(widersprüchliche Daten oder nicht lesbar). Eine Freigabe auf "
            "dieser Grundlage ist nicht möglich."
        )
    elif evidence_status == "action_required":
        open_entries = [
            entry for entry in (conflicts.get("entries") or [])
            if str(entry.get("resolution_state") or "") != "resolved"
        ]
        details = "; ".join(
            f"{entry.get('conflict_type') or 'Konflikt'}: "
            f"{', '.join(entry.get('missing_evidence') or []) or 'offen'}"
            for entry in open_entries[:5]
        )
        errors.append(
            "Interessenkonflikte sind nicht abschliessend offengelegt und "
            f"belegt ({len(open_entries)} offen). {details}. Offenlegung, "
            "Kenntnisnahme und Dokument über die Konflikt-Endpunkte erfassen."
        )

    policy = db.query(OptimizerPolicy).filter(
        OptimizerPolicy.id == run.policy_id,
    ).first() if run.policy_id else None
    if not policy:
        errors.append("Empfehlung hat keine gueltige Policy-Version.")
    elif not policy.is_current:
        # 2026-07-24 (Generalaudit): dasselbe Muster wie der Risikoprofil-/
        # Soll-Allokation-Guard oben (F4, PROAKTIV-AUDIT Runde 4) -- eine
        # finalisierte Empfehlung darf nicht auf einer bereits ersetzten
        # Policy-Version basieren, sonst ist der Final-Zustand fachlich
        # veraltet ohne dass das erkennbar waere.
        errors.append("Empfehlung basiert nicht auf der aktuellen Policy-Version.")
    cma = db.query(CapitalMarketAssumption).filter(
        CapitalMarketAssumption.id == run.capital_market_assumptions_id,
        CapitalMarketAssumption.deleted_at.is_(None),
    ).first() if run.capital_market_assumptions_id else None
    if not cma:
        errors.append("Empfehlung hat keine gueltige CMA-Version.")
    elif not cma.is_current:
        errors.append("Empfehlung basiert nicht auf der aktuellen CMA-Version.")
    if allocation and policy and str(allocation.policy_id) != str(policy.id):
        errors.append("Soll-Allokation und RecommendationRun referenzieren verschiedene Policies.")
    if (
        allocation
        and cma
        and str(getattr(allocation, "capital_market_assumptions_id", "") or "")
        != str(cma.id)
    ):
        errors.append("Soll-Allokation und RecommendationRun referenzieren verschiedene CMA.")
    # CMA-001 / ADR-12a-Release-Hold: eine CMA mit ungeklaerter KGV-
    # Bewertungsanpassung ist bis zum Ausschussentscheid nicht finalisierbar
    # (services/cma_valuation_hold.py). Fehlt die CMA, meldet das schon die
    # Pruefung oben.
    if cma:
        from services.cma_valuation_hold import adr12a_hold_finding

        hold = adr12a_hold_finding(cma)
        if hold is not None:
            errors.append(hold[1])
    if not errors and allocation and assessment and policy and cma:
        try:
            anchored_payload = build_target_payload_from_allocation(
                db=db,
                mandate=mandate,
                allocation=allocation,
                policy=policy,
                cma=cma,
                assessment=assessment,
                preferences=None,
            )
        except ValueError as exc:
            errors.append(
                "Der verankerte Allocation-Kontext ist nicht mehr integer: "
                f"{exc}"
            )
        else:
            # RESERVE-LEDGER-SNAPSHOT-001: nur ein replay-verifizierter
            # Reserve-Funding-Ledger ist finalisierbar (stale/Legacy fail-closed).
            from services.reserve_funding_ledger_snapshot import (
                reserve_ledger_finalization_error,
            )

            ledger_error = reserve_ledger_finalization_error(anchored_payload)
            if ledger_error:
                errors.append(ledger_error)
    if allocation and assessment and policy:
        # BAND-OVERRIDE-DISCLOSURE-001 (F-BAND-1) +
        # BAND-DEVIATION-REASON-REQUIRED-001 (Produktentscheid 2026-10-14):
        # eine Mandatsbandbreite ausserhalb der Hausmatrix-Bandbreite des
        # Risikoprofils bleibt erlaubt, braucht aber eine dokumentierte
        # Begruendung im Praeferenz-Snapshot der Soll-Allokation
        # (``bandDeviationReason``). Ohne tragfaehige Begruendung ist die
        # Freigabe BLOCKIERT -- Fehler, keine Warnung.
        from services.override_reason_quality import (
            OverrideReasonQualityError,
            validate_override_reason_quality,
        )
        from services.portfolio_engine_house_matrix import (
            house_band_deviation_disclosure_for_allocation,
        )

        try:
            band_disclosure = house_band_deviation_disclosure_for_allocation(
                db, allocation, assessment, policy,
            )
        except ValueError as exc:
            band_disclosure = None
            errors.append(
                "Abweichung vom Eignungsrahmen des Risikoprofils: Abgleich der "
                f"Mandatsbandbreiten mit der Hausmatrix war nicht moeglich: {exc}"
            )
        if band_disclosure and band_disclosure["notes"]:
            notes_text = " ".join(band_disclosure["notes"])
            reason = band_disclosure["reason"]
            try:
                validate_override_reason_quality(reason)
            except OverrideReasonQualityError as exc:
                errors.append(
                    "Abweichung vom Eignungsrahmen des Risikoprofils ohne "
                    f"tragfaehige Begruendung: {notes_text} Bitte im "
                    "Bandbreiten-Editor eine dokumentierte Begruendung erfassen "
                    f"und die Strategie neu berechnen ({exc})."
                )
            else:
                warnings.append(
                    f"Abweichung vom Eignungsrahmen des Risikoprofils: {notes_text} "
                    f"Dokumentierte Begruendung: {reason}"
                )
    positions = db.query(RecommendationPosition).filter(RecommendationPosition.run_id == run.id).all()
    if not positions:
        errors.append("Empfehlung enthaelt keine Positionen.")
        return errors, warnings
    total_weight = sum(int(position.target_weight_bps or 0) for position in positions)
    if total_weight < 9900 or total_weight > 10100:
        errors.append(f"Positionsgewichte summieren auf {total_weight} bps statt ca. 10000 bps.")
    product_ids = [position.product_id for position in positions if position.product_id]
    products = {product.id: product for product in db.query(Product).filter(Product.id.in_(product_ids)).all()} if product_ids else {}
    ter_terms = run_ter_lookup(db, run)  # C-COMP-02: nur gebundene Evidenz
    for position in positions:
        product = products.get(position.product_id)
        if not product or product.deleted_at is not None or int(product.is_active or 0) != 1:
            errors.append(f"Produkt {position.product_id} ist nicht aktiv oder nicht verfuegbar.")
            continue
        if ter_terms(product.id)[0] == "missing":
            warnings.append(f"TER fehlt fuer {product.product_name}.")
        profile = resolve_market_profile(product)
        if not (profile.get("lookup_symbol") or profile.get("isin")):
            warnings.append(f"Marktdaten-Mapping fehlt fuer {product.product_name}.")
    # PO-16 (Audit 2026-11): Anlageklassen-Quoten der Positionen gegen die SAA
    # -- nur Warnung (Blockieren ist Owner-Entscheid Q2).
    warnings.extend(saa_bucket_reconciliation_warnings(allocation, positions, products))
    if assessment is not None:
        # ELIG-FINAL-001: Produkteignung jeder aggregierten Position mit
        # demselben Kern wie Generate (inkl. Angemessenheit/Override).
        eligibility_errors, eligibility_warnings = finalization_eligibility_findings(
            db, mandate=mandate, run=run, assessment=assessment,
            positions=positions, products=products,
            run_context=build_run_context(mandate),  # X2b: einmal pro Request
        )
        errors.extend(eligibility_errors)
        warnings.extend(eligibility_warnings)
    quality = summarize_price_quality(db, product_ids)
    if int(quality.get("missing_prices_count") or 0):
        warnings.append("Mindestens eine Position hat keinen aktuellen Marktpreis.")
    if int(quality.get("stale_positions_count") or 0):
        warnings.append("Mindestens ein Marktpreis ist veraltet.")
    return errors, warnings


def _active_products_query(db: Session, tenant_id: str | None = None, include_inactive: bool = False):
    """Fondsuniversum (2026-08-05): zeigt den globalen/geteilten Katalog
    (Product.tenant_id IS NULL) plus die privaten Fonds des UEBERGEBENEN
    Tenants -- NIE die privaten Fonds anderer Tenants. tenant_id=None
    (Default) zeigt NUR den globalen Katalog, unveraendert wie vor dieser
    Aenderung (Backwards-Compat fuer Aufrufer ohne User-Kontext).
    K-46: include_inactive=True laesst deaktivierte Fonds mit drin (nur die
    Fondssuche der Administration, zum Wiederaktivieren)."""
    q = db.query(Product).filter(Product.deleted_at.is_(None))
    if not include_inactive:
        q = q.filter(Product.is_active == 1)
    if tenant_id:
        q = q.filter(or_(Product.tenant_id.is_(None), Product.tenant_id == tenant_id))
    else:
        q = q.filter(Product.tenant_id.is_(None))
    return q


def _get_trigger_or_404(mandate_id: str, trigger_id: str, db: Session) -> ReviewTrigger:
    trigger = db.query(ReviewTrigger).filter(
        ReviewTrigger.id == trigger_id,
        ReviewTrigger.mandate_id == mandate_id,
        ReviewTrigger.deleted_at.is_(None),
    ).first()
    if not trigger:
        raise HTTPException(status_code=404, detail="Trigger nicht gefunden")
    return trigger


def _get_document_or_404(mandate_id: str, doc_id: str, db: Session) -> ContractDocument:
    document = db.query(ContractDocument).filter(
        ContractDocument.id == doc_id,
        ContractDocument.mandate_id == mandate_id,
        ContractDocument.deleted_at.is_(None),
    ).first()
    if not document:
        raise HTTPException(status_code=404, detail="Dokument nicht gefunden")
    return document


# TEN-COMP-002 (Codex-Audit 2026-08-27): Beratungsprotokoll-Erstellung nahm
# trigger_id/document_id/conflict_disclosure_ids/suitability_check_id bisher
# ungeprueft entgegen -- ein Berater konnte Evidence-IDs eines FREMDEN
# Mandats anhaengen, der Integrity-Hash haette diesen inkonsistenten Zustand
# klaglos signiert. Analog zu _get_recommendation_run_or_404 wird jede
# angegebene ID jetzt gegen dasselbe Mandat geprueft, bevor der Eintrag
# entsteht.
def _get_conflict_disclosure_or_404(
    mandate_id: str, disclosure_id: str, db: Session,
) -> ConflictOfInterestDisclosure:
    disclosure = db.query(ConflictOfInterestDisclosure).filter(
        ConflictOfInterestDisclosure.id == disclosure_id,
        ConflictOfInterestDisclosure.mandate_id == mandate_id,
        ConflictOfInterestDisclosure.deleted_at.is_(None),
    ).first()
    if not disclosure:
        raise HTTPException(
            status_code=404, detail="Interessenkonflikt-Offenlegung nicht gefunden",
        )
    return disclosure


def _get_suitability_check_or_404(
    mandate_id: str, check_id: str, db: Session,
) -> SuitabilityCheck:
    check = db.query(SuitabilityCheck).filter(
        SuitabilityCheck.id == check_id,
        SuitabilityCheck.mandate_id == mandate_id,
    ).first()
    if not check:
        raise HTTPException(status_code=404, detail="Geeignetheitspruefung nicht gefunden")
    return check


def _normalize_holding_date(value: str | None) -> str | None:
    raw = str(value or "").strip()[:10]
    return raw or None


def _is_blank(value: str | None) -> bool:
    return not str(value or "").strip()


def _reference_context(product: Product) -> dict[str, str | None]:
    return {
        "product_id": product.id,
        "product_name": product.product_name,
        "isin": product.isin,
        "symbol": product.symbol,
        "exchange_code": product.exchange_code,
        "currency": product.currency,
    }


def _openfigi_context(
    product: Product | None,
    *,
    isin: str | None,
    symbol: str | None,
    currency: str | None,
) -> dict[str, str | None]:
    return {
        "product_id": product.id if product else None,
        "product_name": product.product_name if product else None,
        "isin": isin or (product.isin if product else None),
        "symbol": symbol or (product.symbol if product else None),
        "currency": currency or (product.currency if product else None),
    }


def _apply_reference_candidate(
    *,
    product: Product,
    candidate: dict,
    now: str,
    overwrite_symbol: bool,
    overwrite_name: bool,
    overwrite_currency: bool,
) -> None:
    if candidate.get("isin") and _is_blank(product.isin):
        product.isin = candidate.get("isin")
    if candidate.get("symbol") and (overwrite_symbol or _is_blank(product.symbol)):
        product.symbol = candidate.get("symbol")
    if candidate.get("exchange_code") and _is_blank(product.exchange_code):
        product.exchange_code = candidate.get("exchange_code")
    if candidate.get("currency") and (overwrite_currency or _is_blank(product.currency)):
        product.currency = candidate.get("currency")
    if candidate.get("name") and (overwrite_name or _is_blank(product.product_name)):
        product.product_name = candidate.get("name")
    if candidate.get("instrument_type") and _is_blank(product.security_type):
        product.security_type = candidate.get("instrument_type")
    product.reference_data_provider = "eodhd"
    product.reference_data_refreshed_at = now
    product.updated_at = now


class OpenFigiExchangeCodeUnmapped(ValueError):
    """OF-1 / Audit O5: Der Bloomberg-Boersencode des Kandidaten steht nicht in
    der expliziten Tabelle (services.product_market_data.
    OPENFIGI_EXCHANGE_CODE_MAP). Es wird KEIN Suffix geraten und nichts
    uebernommen; das Produkt braucht eine manuelle Zuordnung."""


def _openfigi_internal_exchange_code(candidate: dict) -> str | None:
    """Interner Boersencode des Kandidaten oder OpenFigiExchangeCodeUnmapped."""
    raw = str(candidate.get("exch_code") or "").strip().upper() or None
    mapped = candidate.get("exchange_code") or map_openfigi_exchange_code(raw)
    if raw and not mapped:
        raise OpenFigiExchangeCodeUnmapped(
            f"OpenFIGI-Boersencode {raw!r} ist keiner Boerse zugeordnet; kein Symbol-Suffix geraten. "
            "Bitte Boerse bzw. Symbol manuell pflegen."
        )
    return mapped


FieldChange = tuple[str, Any, Any]

# OF-1 / Audit OF-b: Felder, die ein OpenFIGI-Kandidat setzen darf
# (Produktfeld, Kandidatenfeld). Leere Kandidatenwerte ueberschreiben nie.
_OPENFIGI_FIELD_MAP: tuple[tuple[str, str], ...] = (
    ("figi", "figi"),
    ("composite_figi", "composite_figi"),
    ("share_class_figi", "share_class_figi"),
    ("market_sector", "market_sector"),
    ("security_type", "security_type"),
    ("security_type2", "security_type2"),
)


def _apply_openfigi_candidate(
    *,
    product: Product,
    candidate: dict,
    now: str,
    overwrite_symbol: bool,
) -> list[FieldChange]:
    """Kandidat uebernehmen; liefert (Feld, alt, neu) je echter Aenderung.

    OF-1 / Audit OF-b: Ein leerer (None/"") Kandidatenwert ueberschreibt nie
    einen gepflegten Wert. ``mapping_provider`` wird immer protokolliert,
    damit jede Uebernahme im Audit-Log steht.
    """
    exchange_code = _openfigi_internal_exchange_code(candidate)
    changes: list[FieldChange] = []

    def _set(field: str, value: Any) -> None:
        if _is_blank(value):
            return
        old = getattr(product, field, None)
        if old == value:
            return
        setattr(product, field, value)
        changes.append((field, old, value))

    for product_field, candidate_field in _OPENFIGI_FIELD_MAP:
        _set(product_field, candidate.get(candidate_field))
    _set("exchange_code", exchange_code)
    if (_is_blank(product.symbol) or overwrite_symbol) and candidate.get("ticker"):
        _set("symbol", candidate.get("ticker"))
    changes.append(("mapping_provider", product.mapping_provider, "openfigi"))
    product.mapping_provider = "openfigi"
    product.mapping_resolved_at = now
    product.updated_at = now
    return changes


def _log_field_changes(db: Session, *, product: Product, current_user: User, changes: list[FieldChange]) -> None:
    """OF-1 / Audit OF-a: je geaendertem Feld ein Audit-Eintrag mit Altwert."""
    for field_name, old_value, new_value in changes:
        log(
            db,
            user_id=current_user.id,
            user_name=current_user.full_name,
            table_name="products",
            record_id=product.id,
            action="UPDATE",
            field_name=field_name,
            old_value=None if old_value is None else str(old_value),
            new_value=None if new_value is None else str(new_value),
        )


def _openfigi_candidate_key(candidate: dict) -> tuple:
    figi = str(candidate.get("figi") or "").strip()
    if figi:
        return ("figi", figi)
    return ("listing", str(candidate.get("ticker") or "").strip(), str(candidate.get("exch_code") or "").strip().upper())


def _distinct_openfigi_candidates(candidates: list[dict]) -> list[dict]:
    seen: set[tuple] = set()
    result: list[dict] = []
    for candidate in candidates:
        key = _openfigi_candidate_key(candidate)
        if key in seen:
            continue
        seen.add(key)
        result.append(candidate)
    return result


def _unique_openfigi_candidate(candidates: list[dict], product: Product) -> tuple[dict | None, list[dict]]:
    """OF-1 / Audit OF-a: eindeutigen Kandidaten bestimmen, nie candidates[0] raten.

    Eindeutig ist ein Kandidat, wenn genau ein Listing (FIGI) geliefert wurde
    oder genau eines zur bereits gepflegten Boerse des Produkts passt.
    Rueckgabe: (Kandidat oder None, unterscheidbare Kandidaten).
    """
    distinct = _distinct_openfigi_candidates(candidates)
    product_exchange = normalize_exchange_code(getattr(product, "exchange_code", None))
    if product_exchange:
        matching = [
            c for c in distinct
            if (c.get("exchange_code") or map_openfigi_exchange_code(c.get("exch_code"))) == product_exchange
        ]
        if len(matching) == 1:
            return matching[0], distinct
        if matching:
            return None, matching
        return None, distinct
    if len(distinct) == 1:
        return distinct[0], distinct
    return None, distinct


def _commit_product_batch_update(
    db: Session,
    *,
    product: Product,
    current_user: User,
    field_name: str,
    new_value: str,
    apply_change: Callable[[], Any],
) -> str | None:
    try:
        with db.begin_nested():
            # Codex H-291 3.1: auch eine uebernommene Referenzdaten-Aenderung
            # (Waehrung, Symbol, ISIN) wirkt erst nach erneuter Freigabe.
            _lock_product_for_change(db, product)
            before = material_product_view(product)
            changes = apply_change()
            _require_product_reapproval(db, product, before, current_user, _now())
            if isinstance(changes, list):
                # OF-1: Aenderungen je Feld mit Altwert protokollieren.
                _log_field_changes(db, product=product, current_user=current_user, changes=changes)
            else:
                log(
                    db,
                    user_id=current_user.id,
                    user_name=current_user.full_name,
                    table_name="products",
                    record_id=product.id,
                    action="UPDATE",
                    field_name=field_name,
                    new_value=new_value,
                )
            db.flush()
        db.commit()
    except Exception as exc:
        db.rollback()
        try:
            db.refresh(product)
        except Exception:
            pass
        return f"DB-Fehler beim Speichern: {exc}"
    return None


def _preview_openfigi_or_raise(
    *,
    product: Product | None,
    isin: str | None,
    symbol: str | None,
    exchange_code: str | None,
    mic_code: str | None,
    currency: str | None,
) -> dict:
    try:
        return preview_openfigi_mapping(
            isin=isin or (product.isin if product else None),
            symbol=symbol or (product.symbol if product else None),
            exchange_code=exchange_code or (product.exchange_code if product else None),
            mic_code=mic_code,
            currency=currency or (product.currency if product else None),
            context=_openfigi_context(
                product,
                isin=isin,
                symbol=symbol,
                currency=currency,
            ),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


def _preview_eodhd_or_raise(
    *,
    product: Product | None,
    isin: str | None,
    symbol: str | None,
    product_name: str | None,
    exchange_code: str | None,
    currency: str | None,
) -> dict:
    context = _reference_context(product) if product else {
        "isin": isin,
        "symbol": symbol,
        "product_name": product_name,
        "exchange_code": exchange_code,
        "currency": currency,
    }
    try:
        return preview_eodhd_reference(
            isin=isin or (product.isin if product else None),
            symbol=symbol or (product.symbol if product else None),
            product_name=product_name or (product.product_name if product else None),
            exchange_code=exchange_code or (product.exchange_code if product else None),
            currency=currency or (product.currency if product else None),
            context=context,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RateLimitError as exc:
        # Mega-Audit (2026-08-04): eodhd_client wirft jetzt typisiert
        # RateLimitError statt generischem RuntimeError bei HTTP 429 --
        # RateLimitError erbt NICHT von RuntimeError, also eigener Catch
        # (sonst unbehandelter 500 statt aussagekraeftigem 429).
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


def _select_preview_candidate(
    *,
    preview: dict,
    candidate_index: int,
    preferred_figi: str | None = None,
    empty_detail: str,
) -> dict:
    candidates = list(preview.get("candidates") or [])
    if not candidates:
        raise HTTPException(status_code=409, detail=preview.get("warning") or preview.get("error") or empty_detail)
    if preferred_figi:
        selected = next((item for item in candidates if item.get("figi") == preferred_figi), None)
        if selected is None:
            raise HTTPException(status_code=409, detail="Bevorzugter FIGI-Kandidat nicht gefunden")
        return selected
    if candidate_index >= len(candidates):
        raise HTTPException(status_code=409, detail="candidate_index ausserhalb der gefundenen Kandidaten")
    return candidates[candidate_index]


def _collect_product_market_data_status(db: Session, tenant_id: str | None = None) -> dict:
    products = (
        _active_products_query(db, tenant_id=tenant_id)
        .order_by(Product.product_name.asc())
        .all()
    )
    openfigi_pending = []
    reference_pending = []
    # Bugfix 2026-08-07 (CEO/CFO/CIO-Audit, MD-01): Stammdaten-Waehrung vs.
    # Boerse-des-Symbols abgleichen (rein lokal, kein Netzwerk-Call).
    currency_mismatches = []
    openfigi_mapped_count = 0
    reference_synced_count = 0
    lookup_mode_override_count = 0
    symbol_count = 0
    isin_only_count = 0
    for product in products:
        mismatch_warning = currency_mismatch_warning(product)
        if mismatch_warning:
            currency_mismatches.append({
                "product_id": product.id,
                "product_name": product.product_name,
                "currency": product.currency,
                "exchange_code": product.exchange_code,
                "warning": mismatch_warning,
            })
        has_symbol = not _is_blank(product.symbol)
        has_isin = not _is_blank(product.isin)
        if not _is_blank(product.lookup_mode_override):
            lookup_mode_override_count += 1
        if has_symbol:
            symbol_count += 1
        elif has_isin:
            isin_only_count += 1
        if str(product.mapping_provider or "").strip().lower() == "openfigi":
            openfigi_mapped_count += 1
        if not _is_blank(product.reference_data_provider):
            reference_synced_count += 1
        if has_isin and not has_symbol:
            openfigi_pending.append(
                {
                    "product_id": product.id,
                    "product_name": product.product_name,
                    "isin": product.isin,
                    "currency": product.currency,
                }
            )
        normalized_asset_class = str(product.asset_class or "").strip().lower().replace("ä", "ae")
        normalized_product_type = str(product.product_type or "").strip().lower().replace("ä", "ae")
        is_liquidity_without_market_ids = (
            not has_symbol
            and not has_isin
            and ("liquid" in normalized_asset_class or "cash" in normalized_product_type)
        )
        if is_liquidity_without_market_ids:
            continue
        if (has_symbol or has_isin or not _is_blank(product.product_name)) and _is_blank(product.reference_data_provider):
            reference_pending.append(
                {
                    "product_id": product.id,
                    "product_name": product.product_name,
                    "isin": product.isin,
                    "symbol": product.symbol,
                    "currency": product.currency,
                }
            )
    return {
        "active_products": len(products),
        "symbol_count": symbol_count,
        "isin_only_count": isin_only_count,
        "lookup_mode_override_count": lookup_mode_override_count,
        "openfigi_mapped_count": openfigi_mapped_count,
        "reference_synced_count": reference_synced_count,
        "openfigi_pending_count": len(openfigi_pending),
        "reference_pending_count": len(reference_pending),
        "currency_mismatch_count": len(currency_mismatches),
        "samples": {
            "openfigi_pending": openfigi_pending[:8],
            "reference_pending": reference_pending[:8],
            "currency_mismatches": currency_mismatches[:8],
        },
        "price_quality": summarize_price_quality(db),
    }


def _trigger_is_due(next_due_at: str | None, today: date) -> bool:
    """REVIEW-STATE-003: ein Aktiv-aber-noch-nicht-faelliger Zeit-Trigger ist
    NIE 'due' -- weder bei einem echten Datum in der Zukunft noch bei einem
    fehlenden/kaputten next_due_at (fail-closed statt Crash oder Rateversuch).
    """
    if not next_due_at:
        return False
    try:
        return date.fromisoformat(str(next_due_at)[:10]) <= today
    except ValueError:
        return False


# ── Review Triggers ────────────────────────────────────────────────────────────

@router.get("/mandates/{mandate_id}/triggers", response_model=list[ReviewTriggerResponse])
def list_triggers(
    mandate_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    _get_mandate_or_404(mandate_id, db, current_user)
    return db.query(ReviewTrigger).filter(
        ReviewTrigger.mandate_id == mandate_id,
        ReviewTrigger.deleted_at.is_(None)
    ).order_by(ReviewTrigger.next_due_at).all()


@router.post("/mandates/{mandate_id}/triggers",
             response_model=ReviewTriggerResponse, status_code=201)
def create_trigger(
    mandate_id: str,
    body: ReviewTriggerCreate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor)
):
    _get_mandate_or_404(mandate_id, db, current_user)
    now = _now()
    # REVIEW-STATE-002 (Codex-Audit 2026-08-27): jegliche Alias-Normalisierung
    # und Feldisolierung passiert jetzt AUSSCHLIESSLICH im Schema
    # (ReviewTriggerCreate.validate_type_specific_fields) -- ein unbekannter
    # Frequenzwert wurde dort bereits mit 422 abgelehnt, statt hier
    # kommentarlos auf "jährlich" umgedeutet zu werden.
    payload = body.model_dump()
    trigger = ReviewTrigger(
        id=new_uuid(), mandate_id=mandate_id,
        status="Aktiv", is_system=0,
        calendar_exported=0,
        created_at=now, updated_at=now,
        **payload
    )
    db.add(trigger)
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="review_triggers", record_id=trigger.id, action="CREATE",
        mandate_id=mandate_id, ip_address=_extract_client_ip(request))
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if "review_triggers" in str(exc).lower() and "frequency" in str(exc).lower():
            raise HTTPException(status_code=422, detail="Ungültige Review-Trigger-Frequenz für das aktuelle Schema")
        raise
    db.refresh(trigger)
    return trigger


@router.post("/mandates/{mandate_id}/triggers/system-refresh",
             response_model=list[ReviewTriggerResponse])
def refresh_system_triggers(
    mandate_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor)
):
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    # R5 sqlock (PK-33): erst lesen und rechnen (Drift-/Zielanalyse, beim
    # ersten Besuch bis ~50 s) OHNE offene Schreibtransaktion, dann die
    # Trigger in einem kurzen Schritt schreiben. Vorher hielt der Refresh die
    # SQLite-Schreibsperre waehrend der ganzen Berechnung; ein Berater, der
    # in dieser Zeit speicherte, bekam 500 «database is locked».
    # C-H372-03 (Codex H-372): die Schreibphase vergleicht atomar, ob Eingaben
    # und System-Trigger noch dem Stand vor der Berechnung entsprechen. Ist die
    # Pruefung veraltet (z. B. juengerer Alarm, neues Ziel, neuer Review-
    # Anker), wird nichts aufgeloest; sie wird verworfen und neu angefordert
    # -- jede Runde mit neuer Transaktion und frischem Stand (idempotent).
    for _attempt in range(SYSTEM_REVIEW_REFRESH_ATTEMPTS):
        try:
            plan = prepare_system_review_refresh(
                db, mandate, current_user.id, reference_data_ready=db.commit,
            )
        except ReviewAnchorDataError as exc:
            # REVIEW-STATE-001: fail-closed statt eines stillen today()-Fallbacks
            # bei beschaedigtem/mehrdeutigem Review-Anker.
            db.rollback()
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        db.commit()  # Rechenphase schreibt nichts; beendet nur die Lesetransaktion
        try:
            triggers = apply_system_review_refresh(db, mandate, plan)
        except SystemReviewInputsChanged:
            db.rollback()
            continue
        db.commit()
        return triggers
    raise SystemReviewInputsChanged(f"Mandat {mandate.id}: nach {SYSTEM_REVIEW_REFRESH_ATTEMPTS} Runden veraltet.")


@router.put("/mandates/{mandate_id}/triggers/{trigger_id}/resolve",
            response_model=ReviewTriggerResponse)
def resolve_trigger(
    mandate_id: str, trigger_id: str,
    body: ReviewTriggerResolve,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor)
):
    """REVIEW-STATE-003 (Codex-Audit 2026-08-27): resolve() verwarf bisher
    das Pflichtfeld `decision` komplett (nur `triggered_notes` wurde
    gelesen), pruefte weder Status noch Faelligkeit vor der Mutation und war
    dadurch beliebig oft replaybar -- jeder Aufruf verschob die naechste
    Jahresfrist aus der aktuellen Serverzeit neu, ohne Entscheidnachweis.

    Jetzt: (1) nur tatsaechlich ausgeloeste oder faellige Trigger duerfen
    aufgeloest werden, (2) `decision` wird gelesen UND append-only mit
    Actor/Zeitpunkt/vorherigem Faelligkeitsanker persistiert, (3) die Mutation
    ist ein atomares Compare-and-Set gegen den zuvor gelesenen Status -- ein
    paralleler oder frueher zweiter Resolve trifft auf 409 statt die Frist
    ein zweites Mal zu verschieben.
    """
    _get_mandate_or_404(mandate_id, db, current_user)
    trigger = _get_trigger_or_404(mandate_id, trigger_id, db)
    now = _now()
    # A1205c N3: Zuercher Stichtag, dieselbe Uhr wie die Systempruefung.
    today = date.fromisoformat(zurich_calendar_day(now))  # A1205e A4: eine Uhrablesung

    previous_status = trigger.status
    previous_next_due_at = trigger.next_due_at

    is_triggered = previous_status in ACTIVE_TRIGGER_STATUS_VALUES
    is_due_time_trigger = (
        trigger.trigger_type == "Zeit"
        and previous_status == "Aktiv"
        and _trigger_is_due(previous_next_due_at, today)
    )
    if not (is_triggered or is_due_time_trigger):
        raise HTTPException(
            status_code=409,
            detail=(
                "Trigger ist weder ausgelöst noch fällig -- Resolve ist nur für "
                "tatsächlich ausgelöste oder fällige Trigger zulässig "
                f"(aktueller Status: {previous_status!r}, nächste Fälligkeit: "
                f"{previous_next_due_at!r})."
            ),
        )

    new_status = "Erledigt"
    new_next_due_at = None
    if trigger.trigger_type == "Zeit":
        canonical_frequency = normalize_trigger_frequency(trigger.frequency)
        if canonical_frequency is None:
            # Legacy/beschaedigte Frequenz -- NICHT stillschweigend auf 12
            # Monate (oder irgendetwas anderes) defaulten. Das war der Kern
            # des REVIEW-STATE-002-Bugs fuer Altbestand: ein unbekannter Wert
            # verschwand einfach zu "jährlich".
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Trigger hat eine unbekannte oder beschädigte Frequenz "
                    f"({trigger.frequency!r}) -- kann nicht automatisch verlängert "
                    "werden. Bitte Trigger-Frequenz zuerst korrigieren."
                ),
            )

        months = trigger_frequency_months(trigger.frequency)
        if months is not None:
            new_next_due_at = _add_months(previous_next_due_at or today.isoformat(), months)
            new_status = "Aktiv"
        # canonical_frequency == "einmalig" -> months is None -> Trigger
        # bleibt "Erledigt", keine neue Fälligkeit (vorher wurde ein
        # "einmalig"-Trigger fälschlich auf 12 Monate weiterverlängert).

    # Atomares Compare-and-Set: die WHERE-Klausel bindet die Mutation an
    # exakt den Status, den wir oben geprüft haben. Ein paralleler zweiter
    # Resolve-Aufruf (oder ein Replay nach einem bereits erfolgreichen
    # Resolve) trifft auf rowcount=0 und bekommt 409, statt die Fälligkeit
    # ein zweites Mal zu verschieben.
    result = db.execute(
        update(ReviewTrigger)
        .where(
            ReviewTrigger.id == trigger_id,
            ReviewTrigger.mandate_id == mandate_id,
            ReviewTrigger.status == previous_status,
            # A1205b B2: auch an die gelesene Generation gebunden -- hat eine
            # Systempruefung den Trigger inzwischen geschrieben, gilt der oben
            # gepruefte Stand nicht mehr (kein verlorenes Update).
            ReviewTrigger.generation == trigger.generation,
        )
        .values(
            status=new_status,
            last_triggered_at=now,
            triggered_notes=body.triggered_notes,
            resolution_decision=body.decision,
            resolved_by=current_user.id,
            resolved_at=now,
            previous_next_due_at=previous_next_due_at,
            next_due_at=(
                new_next_due_at if trigger.trigger_type == "Zeit" else trigger.next_due_at
            ),
            updated_at=now,
            # C-H372-03: Massen-UPDATE umgeht das ORM-Ereignis; Generation hier selbst.
            generation=ReviewTrigger.generation + 1,
        )
    )
    if result.rowcount != 1:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail=(
                "Trigger wurde inzwischen von einem anderen Vorgang geändert oder aufgelöst -- "
                "bitte neu laden."
            ),
        )
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="review_triggers", record_id=trigger_id, action="UPDATE",
        field_name="decision",
        old_value=previous_next_due_at,
        new_value=f"{body.decision} -> next_due_at={new_next_due_at}",
        mandate_id=mandate_id,
        ip_address=_extract_client_ip(request))
    db.commit()
    db.refresh(trigger)
    return trigger


@router.put("/mandates/{mandate_id}/triggers/{trigger_id}/frequency",
            response_model=ReviewTriggerResponse)
def update_trigger_frequency(
    mandate_id: str, trigger_id: str,
    body: ReviewTriggerFrequencyUpdate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor),
):
    """REVIEW-STATE-004 (Kontrollrunde 2026-09-24): erlaubt dem Berater, das
    Intervall eines Zeit-Triggers (z.B. den System-Jahresreview auf
    "halbjährlich" bei erhöhtem Risiko) explizit zu setzen. Ohne diesen
    Endpoint gab es keine Moeglichkeit, ein Intervall dauerhaft zu aendern --
    `refresh_system_review_triggers` hat den System-Review-Trigger vorher bei
    JEDEM Refresh hart auf "jährlich" zurueckgesetzt.
    """
    _get_mandate_or_404(mandate_id, db, current_user)
    trigger = _get_trigger_or_404(mandate_id, trigger_id, db)
    if trigger.trigger_type != "Zeit":
        raise HTTPException(
            status_code=409,
            detail="Nur Zeit-Trigger besitzen ein Wiederholungsintervall.",
        )
    if trigger.is_system == 1 and body.frequency == "einmalig":
        raise HTTPException(
            status_code=409,
            detail=(
                "Der System-Review-Trigger muss wiederkehrend bleiben -- "
                "'einmalig' ist hierfür nicht zulässig."
            ),
        )
    old_frequency = trigger.frequency
    trigger.frequency = body.frequency
    trigger.updated_at = _now()
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="review_triggers", record_id=trigger_id, action="UPDATE",
        field_name="frequency",
        old_value=old_frequency,
        new_value=body.frequency,
        mandate_id=mandate_id,
        ip_address=_extract_client_ip(request))
    db.commit()
    db.refresh(trigger)
    return trigger


# ── Kalender-Abo-Feed (REVIEW-CALENDAR-001, Kontrollrunde 2026-09-24) ───────────

@router.post("/me/calendar-feed-token", response_model=CalendarFeedTokenResponse)
def issue_my_calendar_feed_token(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor),
):
    """Erzeugt (bzw. rotiert) den persoenlichen .ics-Abo-Token. Der Klartext
    wird ausschliesslich in dieser Antwort zurueckgegeben -- der Berater muss
    ihn direkt in Outlook als 'Internetkalender abonnieren' hinterlegen. Ein
    bereits bestehendes Abo mit dem vorherigen Token wird durch die Rotation
    invalidiert."""
    user = db.query(User).filter(User.id == current_user.id).first()
    if not user:
        raise HTTPException(status_code=404, detail="Benutzer nicht gefunden")
    token = issue_calendar_feed_token(user)
    db.commit()
    return CalendarFeedTokenResponse(
        feed_path=f"/calendar/reviews.ics?token={token}",
        token=token,
    )


@router.delete("/me/calendar-feed-token", status_code=204)
def revoke_my_calendar_feed_token(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor),
):
    user = db.query(User).filter(User.id == current_user.id).first()
    if not user:
        raise HTTPException(status_code=404, detail="Benutzer nicht gefunden")
    revoke_calendar_feed_token(user)
    db.commit()


@router.get("/calendar/reviews.ics")
def get_my_review_calendar_feed(
    token: str,
    db: Session = Depends(get_db),
):
    """Oeffentlicher (nicht per Bearer-Auth geschuetzter) Kalender-Feed-
    Endpoint -- Outlook kann beim automatischen periodischen Abo-Refresh
    keine interaktive Anmeldung durchfuehren, daher traegt die Abo-URL
    selbst das Geheimnis (siehe services/review_calendar_feed.py-Docstring).
    """
    # H-219 (Review R1-3): oeffentlicher Feed ohne Anmeldung -> kein
    # Mandantenkontext; unter PostgreSQL-RLS waere das Konto unsichtbar (immer 404).
    with operator_bypass(db):
        user = resolve_user_by_calendar_feed_token(db, token)
    if user:
        bind_session_to_account(db, user)
    if not user:
        raise HTTPException(status_code=404, detail="Ungültiger oder abgelaufener Kalender-Token")
    ics_text = build_ics_feed(db, user, domain=settings.ares_domain)
    return Response(
        content=ics_text,
        media_type="text/calendar; charset=utf-8",
        headers={"Content-Disposition": "inline; filename=ares-reviews.ics"},
    )


# ── Advisory Log ───────────────────────────────────────────────────────────────

@router.get("/mandates/{mandate_id}/advisory-log", response_model=list[AdvisoryLogResponse])
def list_advisory_log(
    mandate_id: str,
    include_history: bool = False,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Sprint U-FINMA-2.1: Listet die *aktuellen* (non-superseded) Einträge.

    Mit `?include_history=true` werden alle Versionen geliefert (für
    Compliance-Audit). Default: nur aktuelle Köpfe der Versions-Ketten.
    """
    from services.advisory_log_service import serialize_entries

    _get_mandate_or_404(mandate_id, db, current_user)
    q = db.query(AdvisoryLog).filter(AdvisoryLog.mandate_id == mandate_id)
    if not include_history:
        q = q.filter(AdvisoryLog.superseded_by_id.is_(None))
    rows = q.order_by(AdvisoryLog.entry_date.desc()).all()
    return serialize_entries(rows, db)


@router.get(
    "/mandates/{mandate_id}/advisory-log/{log_id}",
    response_model=AdvisoryLogResponse,
)
def get_advisory_log_entry(
    mandate_id: str,
    log_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Sprint U-FINMA-2.1: Einzelner Eintrag mit Read-Audit-Tracking."""
    from services.advisory_log_service import mark_read, serialize_response

    _get_mandate_or_404(mandate_id, db, current_user)
    entry = db.query(AdvisoryLog).filter(
        AdvisoryLog.id == log_id,
        AdvisoryLog.mandate_id == mandate_id,
    ).first()
    if not entry:
        raise HTTPException(status_code=404, detail="Advisory-Log-Eintrag nicht gefunden")
    mark_read(db, entry=entry, reader=current_user)
    db.commit()
    db.refresh(entry)
    return serialize_response(entry, db)


@router.post("/mandates/{mandate_id}/advisory-log",
             response_model=AdvisoryLogResponse, status_code=201)
def create_advisory_log_entry(
    mandate_id: str,
    body: AdvisoryLogCreate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor)
):
    """Sprint U-FINMA-2.1: FINMA-konforme Eintragserstellung mit Hash,
    Aufbewahrungs-Datum und vollem Audit-Log.
    """
    from services.advisory_log_integrity import AdvisoryLogDatetimeError
    from services.advisory_log_service import AdvisoryLogCostEvidenceError, ProtocolTextSealError
    from services.advisory_log_service import create_advisory_log, serialize_response

    enforce_data_classification(body.data_classification)
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    if body.recommendation_run_id:
        _get_recommendation_run_or_404(mandate_id, body.recommendation_run_id, db, current_user)
    # TEN-COMP-002: Evidence-Anker muessen alle zum SELBEN Mandat gehoeren --
    # sonst signiert der Integrity-Hash ein inkonsistentes Beweis-Bündel.
    if body.trigger_id:
        _get_trigger_or_404(mandate_id, body.trigger_id, db)
    linked_document = None
    if body.document_id:
        linked_document = _get_document_or_404(mandate_id, body.document_id, db)
    for disclosure_id in body.conflict_disclosure_ids:
        _get_conflict_disclosure_or_404(mandate_id, disclosure_id, db)
    if body.suitability_check_id:
        _get_suitability_check_or_404(mandate_id, body.suitability_check_id, db)
    if body.client_signed and linked_document is not None:
        # FIDLEG-STATE-002 (Codex-Audit 2026-08-27): wenn der Advisor beim
        # Beratungsprotokoll explizit ein Vertragsdokument referenziert, MUSS
        # dieses Dokument bereits echt vom Kunden signiert sein (Canvas-
        # Signaturbild + Signer-Name + serverseitiger Zeitstempel + IP, siehe
        # routers/review.py::sign_document / models/review.py::
        # ContractDocument). Der behauptete client_signed_at-String wird
        # DURCH den tatsaechlichen, serverseitig erfassten Signaturzeitpunkt
        # ersetzt -- ein Advisor kann sich damit nicht mehr selbst einen
        # frei erfundenen Zeitpunkt zuschreiben, sobald er sich auf ein
        # konkretes Dokument beruft. Ohne document_id bleibt client_signed
        # weiterhin ein (schwaecheres, aber jetzt wenigstens echtes
        # Zeitstempel-) Advisor-Attest -- siehe schemas/review.py::
        # AdvisoryLogCreate.validate_signature. Eine vollstaendige
        # Neugestaltung des Bestaetigungs-Workflows ist ADV-WORKFLOW-002
        # (separat, bewusst NICHT Teil dieses Fixes).
        if not linked_document.signed_by_client or not linked_document.signature_client_signed_at:
            raise HTTPException(
                status_code=422,
                detail=(
                    "client_signed=true mit document_id verlangt, dass dieses "
                    "Dokument bereits echt vom Kunden signiert wurde "
                    "(signed_by_client)."
                ),
            )
        body = body.model_copy(
            update={"client_signed_at": linked_document.signature_client_signed_at}
        )
    try:
        entry = create_advisory_log(
            db, mandate_id=mandate_id, advisor=current_user, payload=body, mandate=mandate,
        )
    except AdvisoryLogDatetimeError as exc:
        # ADV-WORKFLOW-003: fail-closed statt eines stillen now()-Fallbacks,
        # falls entry_datetime trotz Schema-Validierung eine nicht
        # darstellbare Aufbewahrungsfrist ergibt (z.B. Jahr 9999 + 10).
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ProtocolTextSealError as exc:
        # L2c: Kunde nach DSG geloescht (Schluessel vernichtet) -> kein neuer
        # Freitext, nie Klartext.
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except AdvisoryLogCostEvidenceError as exc:
        # COST-SNAPSHOT-BINDING-001: ungueltiger Kostennachweis -> 409 mit
        # stabilem Reason-Code, kein Protokoll mit Live-Ersatzzahlen.
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail={
                "reason_code": "COST_EVIDENCE_INVALID",
                "evidence_error": exc.reason,
                "recommendation_run_id": exc.run_id,
                "message": str(exc),
            },
        ) from exc
    db.flush()
    log(
        db,
        user_id=current_user.id,
        user_name=current_user.full_name,
        table_name="advisory_log",
        record_id=entry.id,
        action="CREATE",
        mandate_id=mandate_id,
        client_id=mandate.client_id,
        new_value=entry.integrity_hash,
        ip_address=_extract_client_ip(request),
    )
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if "advisory_log" in str(exc).lower() and "decision" in str(exc).lower():
            raise HTTPException(
                status_code=422,
                detail="Ungültiger Advisory-Entscheid für das aktuelle Schema",
            )
        raise
    db.refresh(entry)
    # U-19: Cache invalidieren — Beratungsprotokoll-Sektion zeigt diesen
    # Eintrag ab dem naechsten GET, statt 60s zu warten.
    invalidate_advisory_cache(mandate_id)
    return serialize_response(entry, db)


# ── Contract Documents ─────────────────────────────────────────────────────────

_STATUS_TRANSITIONS = {
    "Empfohlen": {"Beschlossen", "Abgelehnt"},
    "Beschlossen": {"Umgesetzt"},
    "Umgesetzt": {"Überarbeitung nötig"},
    "Überarbeitung nötig": {"Beschlossen", "Abgelehnt"},
    "Abgelehnt": set(),
}


@router.post(
    "/mandates/{mandate_id}/advisory-log/from-report-generation",
    response_model=AdvisoryLogResponse, status_code=201,
)
def create_advisory_log_from_report_generation(
    mandate_id: str,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor),
):
    """Sprint U-FINMA-2.2: Erzeugt ein Beratungsprotokoll mit pre-filled
    Defaults — Topics aus Mandat-Kontext, Risk-Warnings aus aktiven
    Suitability-Mismatches. Berater editiert anschliessend via PUT.

    Endpoint ist explizit — Auto-Log passiert NICHT beim normalen
    Report-Abruf (sonst Audit-Spam).
    """
    from services.advisory_log_service import (
        ProtocolTextSealError,
        build_auto_log_payload,
        create_advisory_log,
        serialize_response,
    )

    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    payload_dict = build_auto_log_payload(
        db, mandate=mandate, advisor=current_user,
        entry_datetime=_now(),
    )
    payload = AdvisoryLogCreate(**payload_dict)
    try:
        entry = create_advisory_log(
            db, mandate_id=mandate_id, advisor=current_user, payload=payload, mandate=mandate,
        )
    except ProtocolTextSealError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    db.flush()
    log(
        db,
        user_id=current_user.id,
        user_name=current_user.full_name,
        table_name="advisory_log",
        record_id=entry.id,
        action="CREATE",
        field_name="auto_generated",
        new_value=entry.integrity_hash,
        mandate_id=mandate_id,
        client_id=mandate.client_id,
        ip_address=_extract_client_ip(request),
    )
    db.commit()
    db.refresh(entry)
    invalidate_advisory_cache(mandate_id)
    return serialize_response(entry, db)


@router.put("/mandates/{mandate_id}/advisory-log/{log_id}", response_model=AdvisoryLogResponse)
def update_advisory_log_entry(
    mandate_id: str,
    log_id: str,
    body: AdvisoryLogUpdate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor)
):
    """Sprint U-FINMA-2.1: Update erzeugt eine *neue Version*, der alte
    Eintrag wird markiert als superseded (FINMA-Pflicht: keine destructive
    Updates am Beratungsprotokoll).
    """
    from services.advisory_log_service import (
        ProtocolTextSealError, serialize_response, supersede_advisory_log,
    )

    _get_mandate_or_404(mandate_id, db, current_user)
    entry = db.query(AdvisoryLog).filter(
        AdvisoryLog.id == log_id,
        AdvisoryLog.mandate_id == mandate_id,
    ).first()
    if not entry:
        raise HTTPException(status_code=404, detail="Advisory-Log-Eintrag nicht gefunden")
    if entry.superseded_by_id:
        raise HTTPException(
            status_code=409,
            detail=(
                "Dieser Eintrag wurde bereits durch eine neuere Version ersetzt. "
                f"Aktuelle Version: {entry.superseded_by_id}"
            ),
        )
    if _advisory_log.entry_integrity_failed(entry):
        # N-938-04: nie einen veraenderten Vorgaenger durch eine neue,
        # frisch gesiegelte Fassung «heilen».
        raise HTTPException(status_code=409, detail={
            "reason_code": "ADVISORY_LOG_INTEGRITY_FAILED", "entry_kind": "advisory_log",
            "entry_id": entry.id,
            "message": (
                "Die Prüfsumme dieses Beratungsprotokoll-Eintrags passt nicht zu seinem Inhalt. "
                "Der Eintrag wurde nach dem Speichern verändert oder ist beschädigt und kann "
                "nicht durch eine neue Version ersetzt werden. Bitte neu erfassen."
            ),
        })

    if body.status is not None:
        current_status = entry.status or "Empfohlen"
        allowed = _STATUS_TRANSITIONS.get(current_status, set())
        if body.status not in allowed:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"Übergang '{current_status}'→'{body.status}' nicht erlaubt. "
                    f"Erlaubt: {sorted(allowed) or ['keine weiteren']}"
                ),
            )
        if body.status in {"Abgelehnt", "Überarbeitung nötig"} and not str(body.description or "").strip():
            raise HTTPException(
                status_code=422,
                detail=f"Status '{body.status}' erfordert einen Kommentar in description.",
            )
    if body.recommendation_run_id:
        _get_recommendation_run_or_404(
            mandate_id, body.recommendation_run_id, db, current_user,
        )
    if body.client_signed and entry.document_id:
        # FIDLEG-STATE-002: dieselbe Regel wie beim Create (siehe
        # create_advisory_log_entry) -- document_id ist bei Update nicht
        # veraenderbar (AdvisoryLogUpdate hat kein eigenes document_id-Feld,
        # es wird immer von `previous` uebernommen), daher hier gegen
        # `entry.document_id` geprueft.
        linked_document = _get_document_or_404(mandate_id, entry.document_id, db)
        if not linked_document.signed_by_client or not linked_document.signature_client_signed_at:
            raise HTTPException(
                status_code=422,
                detail=(
                    "client_signed=true mit verknuepftem document_id verlangt, "
                    "dass dieses Dokument bereits echt vom Kunden signiert "
                    "wurde (signed_by_client)."
                ),
            )
        body = body.model_copy(
            update={"client_signed_at": linked_document.signature_client_signed_at}
        )

    try:
        new_entry = supersede_advisory_log(
            db, previous=entry, advisor=current_user, update=body,
        )
    except ProtocolTextSealError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    log(
        db,
        user_id=current_user.id,
        user_name=current_user.full_name,
        table_name="advisory_log",
        record_id=new_entry.id,
        action="UPDATE",
        field_name="version",
        old_value=str(entry.version),
        new_value=str(new_entry.version),
        mandate_id=mandate_id,
        ip_address=_extract_client_ip(request),
    )
    db.commit()
    db.refresh(new_entry)
    invalidate_advisory_cache(mandate_id)
    return serialize_response(new_entry, db)


@router.get("/mandates/{mandate_id}/documents", response_model=list[ContractDocumentResponse])
def list_documents(
    mandate_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    _get_mandate_or_404(mandate_id, db, current_user)
    rows = db.query(ContractDocument).filter(
        ContractDocument.mandate_id == mandate_id,
        ContractDocument.deleted_at.is_(None)
    ).order_by(ContractDocument.created_at.desc()).all()
    # Dokumenten-Archiv (2026-08-20): has_pdf/created_by_name sind auf
    # ContractDocument selbst nicht vorhanden -- werden hier fuer die Liste
    # angereichert, ohne pdf_base64 (potenziell mehrere MB je Version) je
    # in die Listen-Antwort zu ziehen. Siehe ContractDocumentResponse-
    # Docstring-Kommentar in schemas/review.py.
    creator_ids = {row.created_by for row in rows if row.created_by}
    creator_names = {
        u.id: u.full_name
        for u in (db.query(User).filter(User.id.in_(creator_ids)).all() if creator_ids else [])
    }
    return [
        ContractDocumentResponse.model_validate(row).model_copy(update={
            "has_pdf": bool(row.pdf_base64),
            "created_by_name": creator_names.get(row.created_by),
            "source_document_id": _archived_contract_source(row),
        })
        for row in rows
    ]


def _archived_contract_source(row) -> str | None:
    """L2c (N-936-02): Quell-Entwurf eines archivierten Beratungsvertrags."""
    if row.document_type != "Beratungsvertrag" or not row.pdf_base64 or not row.content_json:
        return None
    try:
        value = json.loads(row.content_json).get("source_document_id")
    except (TypeError, ValueError, AttributeError):
        return None
    return str(value) if value else None


@router.get("/mandates/{mandate_id}/documents/{doc_id}/pdf")
def get_document_pdf(
    mandate_id: str, doc_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Liefert die archivierten PDF-Bytes genau dieser Version zurueck.

    Dokumenten-Archiv (2026-08-20): getrennt von /reports/*.pdf
    (routers/pdf_reports.py), die IMMER frisch aus den aktuellen Daten
    rendern -- dieser Endpoint liefert stattdessen die zum
    Generierungszeitpunkt tatsaechlich abgelegten Bytes einer aelteren
    Version unveraendert zurueck (FINMA-Nachweis: "was wurde dem Kunden
    damals gezeigt").
    """
    import base64
    _get_mandate_or_404(mandate_id, db, current_user)
    doc = _get_document_or_404(mandate_id, doc_id, db)
    if not doc.pdf_base64:
        raise HTTPException(status_code=404, detail="Fuer dieses Dokument liegt kein PDF vor.")
    if current_user.role == READONLY_ROLE:
        # ROL-b: der Abruf eines Archivexemplars durch "Lesend" wird auditiert
        # (nichts Neues archiviert; die Bytes bleiben das Archivexemplar).
        log(db, user_id=current_user.id, user_name=current_user.full_name,
            table_name="contract_documents", record_id=doc.id, action="EXPORT",
            field_name="client_pdf_readonly_view", new_value=f"Archivexemplar v{doc.version}",
            mandate_id=mandate_id)
        db.commit()
    safe_title = str(doc.title or "dokument")[:40]
    # N-897-12: als Archivexemplar gekennzeichnet (Dateiname + Header). Die
    # Bytes bleiben unveraendert -- ein Wasserzeichen wuerde die gesiegelte
    # Pruefsumme des Archivs brechen (Nachweis "was wurde dem Kunden gezeigt").
    archived_on = str(doc.pdf_generated_at or doc.created_at or "")[:10] or "unbekannt"
    filename = f"Archivexemplar_{archived_on}_{safe_title}_v{doc.version}.pdf"
    pdf_bytes = base64.b64decode(doc.pdf_base64)
    # P5b / N-925-04 (§8.3): Entscheid-Artefakte nur bei Bytes-Hash-Gleichheit
    # mit der Kanalzeile; Bezug (Pruefnummer, Fassung) im Header.
    reference = verify_archive_replay(db, doc, pdf_bytes)
    headers = {
        "Content-Disposition": content_disposition(filename),
        "X-Ares-Archive-Copy": "true",
        "X-Ares-Archived-On": archived_on,
    }
    if reference is not None:
        headers["X-Ares-Pruefnummer"] = str(reference["pruefnummer"])
        headers["X-Ares-Fassung"] = str(reference["fassung"] or "")
    return Response(content=pdf_bytes, media_type="application/pdf", headers=headers)


@router.post("/mandates/{mandate_id}/documents",
             response_model=ContractDocumentResponse, status_code=201)
def create_document(
    mandate_id: str,
    body: ContractDocumentCreate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor)
):
    _get_mandate_or_404(mandate_id, db, current_user)
    fields = body.model_dump()
    # 2026-07-25 (Generalaudit): data_classification hat kein DB-Spalten-
    # Aequivalent auf ContractDocument (nur Enforcement) -- vor dem Spread
    # in den Konstruktor entfernen, sonst TypeError: unexpected keyword arg.
    enforce_data_classification(fields.pop("data_classification", None))
    now = _now()
    doc = ContractDocument(
        id=new_uuid(), mandate_id=mandate_id,
        status="Entwurf", version=1,
        signed_by_advisor=0, signed_by_client=0,
        created_by=current_user.id,
        created_at=now, updated_at=now,
        **fields
    )
    db.add(doc)
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="contract_documents", record_id=doc.id, action="CREATE",
        mandate_id=mandate_id, ip_address=_extract_client_ip(request))
    db.commit()
    db.refresh(doc)
    return doc


def _floor_audit(db: Session, current_user, mandate, request):
    """E2b: Audit-Callback der Untergrenze (N-888-01); IP erst beim Block lesen."""
    def _audit(payload: str, result: dict) -> None:
        ip = _extract_client_ip(request) if request is not None else None
        gate_block_audit(
            db, user=current_user, mandate=mandate, ip_address=ip,
            table_name="investment_preference_decisions", field_name="sustainability_floor_blocked",
            set_tenant_context=set_tenant_context,
        )(payload, result)

    return _audit


def _product_evidence_block(db: Session, current_user, mandate, request, *, channel: str, run_id=None):
    """C-COMP-02: Sperre auditieren (Mandat, Lauf, Produkt, Nachweisart, Kanal)
    und die ganze offene Transaktion verwerfen, bevor der Fehler geworfen wird."""
    def _audit(exc: DomainError) -> None:
        if not str(exc.reason_code).startswith("PRODUCT_EVIDENCE_"):
            return
        # H285-08: Name/ISIN VOR dem Rollback lesen (ein im Lauf angelegtes Produkt waere danach weg).
        named = db.get(Product, exc.extra["product_id"]) if exc.extra.get("product_id") else None
        label = None if named is None else f"«{named.product_name}»" + (f" (ISIN {named.isin})" if named.isin else "")
        gate_block_audit(
            db, user=current_user, mandate=mandate,
            ip_address=_extract_client_ip(request) if request is not None else None,
            table_name="product_evidence_snapshots", field_name="product_evidence_blocked",
            set_tenant_context=set_tenant_context,
        )(json.dumps({
            "reason_code": exc.reason_code, "channel": channel, "run_id": run_id,
            "product_id": exc.extra.get("product_id"), "evidence_kind": exc.extra.get("evidence_kind"),
        }, sort_keys=True), {"decision_id": run_id})
        if label is not None:  # die Meldung nennt das Produkt, nicht nur die interne Kennung
            exc.message = f"{exc.message} Betroffenes Produkt: {label}."

    return _audit


def _keep_default_catalog_after_evidence_block(db: Session, mandate, exc: DomainError) -> None:
    """Entwicklungs-/Demobetrieb: der Standard-Fondskatalog entsteht im Lauf und
    ginge mit der Sperre verloren -- dann liesse sich nie ein Nachweis erfassen.
    Reine Referenzdaten, kein Lauf; nie in der Produktivinstallation (H-187)."""
    if settings.production_mode or not str(exc.reason_code).startswith("PRODUCT_EVIDENCE_"):
        return
    if firm_has_own_product_universe(db, mandate):  # H285-14: nie Musterprodukte neben eigenen
        return
    ensure_default_products(db, jurisdiction=build_run_context(mandate).jurisdiction)
    db.commit()


def _floor_target_allocation(db: Session, mandate, target_allocation_id=None):
    """Allokation, deren Praeferenz-Snapshot Produktlauf/Finalize nutzen:
    die explizit genannte (Mandat, nicht geloescht) bzw. die aktuelle."""
    query = db.query(TargetAllocation).filter(
        TargetAllocation.mandate_id == mandate.id, TargetAllocation.deleted_at.is_(None),
    )
    if target_allocation_id:
        return query.filter(TargetAllocation.id == target_allocation_id).first()
    return query.filter(TargetAllocation.is_current == 1).first()


def _preference_audit(db: Session, current_user, mandate, request):
    """E2a: Audit-Callback der Praeferenz-Gates; IP erst beim Block lesen."""
    def _audit(payload: str, result: dict) -> None:
        ip = _extract_client_ip(request) if request is not None else None
        gate_block_audit(
            db, user=current_user, mandate=mandate, ip_address=ip,
            table_name="investment_preference_decisions", field_name="sustainability_preference_blocked",
            set_tenant_context=set_tenant_context,
        )(payload, result)

    return _audit


@router.post("/mandates/{mandate_id}/documents/{doc_id}/sign",
             response_model=ContractDocumentResponse)
def sign_document(
    mandate_id: str, doc_id: str,
    body: ContractDocumentSign,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor)
):
    # 2026-08-05 (User-Direktive, E-Signing): schreibt jetzt zusaetzlich zu
    # den bestehenden Checkbox-Flags das tatsaechliche Signatur-Artefakt
    # (Bild + Name + Zeitstempel + IP) fuer genau den Unterzeichner, der in
    # diesem Aufruf gesetzt ist -- siehe ContractDocumentSign-Docstring.
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    doc = _get_document_or_404(mandate_id, doc_id, db)
    # SIGN-IDENTITY-001 / SIGN-001 (2026-10-27): dieser Endpoint kennt nur
    # Berater-/Admin-Principals (require_advisor). Ein Berater darf die
    # Kundenrolle nie behaupten und nie stellvertretend fuer den Kunden
    # bestaetigen -- die Kundensignatur braucht einen kundeneigenen Faktor
    # (services/onsite_signature/, bis zur Freigabe gesperrt).
    if body.signed_by_client:
        raise HTTPException(
            status_code=403,
            detail={
                "reason_code": CLIENT_SIGNATURE_REQUIRES_CLIENT_PRINCIPAL,
                "message": (
                    "Die Kundenunterschrift kann nicht im Berater-Login erfasst "
                    "werden. Sie braucht einen kundeneigenen Faktor (Vor-Ort-"
                    "Signatur, noch nicht freigegeben) oder eine eigenhaendige "
                    "Unterschrift auf Papier."
                ),
                "channel": "signature",
            },
        )
    # CIO-Entscheid 2026-10-24: kein kundensignierbares Dokument, solange die
    # Risikoprofil-Signatur nicht mehr zum gespeicherten Profil passt
    # (integrity_mismatch) -- zentrales Gate, VOR jeder Mutation.
    if str(doc.document_type or "") in SIGNOFF_BOUND_DOCUMENT_TYPES:
        assert_risk_signoff_release_eligible(
            db, mandate, channel=CHANNEL_SIGNATURE,
        )
    # RISK-BUDGET-RELEASE-GATE (2026-10-21): ein Empfehlungsdokument darf
    # nur unterzeichnet werden, wenn die Soll-Allokation, die es
    # verkoerpert, ihr Risikobudget nachweislich einhaelt -- dasselbe
    # zentrale Gate wie Advisory-PDF und Handoff, VOR jeder Mutation.
    if str(doc.document_type or "") in RECOMMENDATION_DOCUMENT_TYPES:
        assert_recommendation_release_eligible(
            db, mandate, channel=CHANNEL_SIGNATURE,
            audit=_floor_audit(db, current_user, mandate, request),
        )
        # H7 N-884-04: keine Signatur, solange die finale Empfehlung keinen
        # geklaerten Retrozessions-Ausweis traegt (fail-closed, Audit).
        assert_retrocession_release_eligible(
            db, mandate, channel=CHANNEL_SIGNATURE,
            on_block=release_block_audit(
                db, user=current_user, ip_address=_extract_client_ip(request),
                mandate_id=mandate.id, field_name="signature_blocked",
                set_tenant_context=set_tenant_context,
            ),
        )
        # PORTFOLIO-DATA-001: Depot-Frische/Abgleich; wirkt nur mit aktiver Policy.
        assert_portfolio_data_release_eligible(db, mandate, action="signature")
    # H8 C-2/C-5 (Compliance-Audit 2026-11-07): kein Vertragsabschluss ohne
    # vorher abgegebene Kundeninformation (Art. 8/9 FIDLEG), vollstaendige
    # rechtliche Angaben der Firma und GwG-Bestaetigung -- VOR jeder Mutation.
    if str(doc.document_type or "") in CONTRACT_CONCLUSION_DOCUMENT_TYPES:
        assert_client_onboarding_release_eligible(
            db, mandate, channel=CHANNEL_SIGNATURE,
            on_block=release_block_audit(
                db, user=current_user, ip_address=_extract_client_ip(request),
                mandate_id=mandate.id, field_name="signature_blocked",
                set_tenant_context=set_tenant_context,
            ),
        )
        # H-179 L2/L3: kein Vertragsabschluss ohne freigegebene Vertragsvorlage,
        # Datenschutzabschnitt, Angabe zu Zuwendungen der Depotbank und W033-
        # Bestaetigungen; beim Beratungsvertrag zusaetzlich Ort und aktuelle
        # Vorlage (fail-closed, auditiert, VOR jeder Mutation).
        assert_contract_layer_release_eligible(
            db, mandate, channel=CHANNEL_SIGNATURE, document=doc,
            on_block=release_block_audit(
                db, user=current_user, ip_address=_extract_client_ip(request),
                mandate_id=mandate.id, field_name="signature_blocked",
                set_tenant_context=set_tenant_context,
            ),
        )
    # CERT-SIGNED-PUBLICATION-001: signiert wird nur ein archiviertes,
    # pruefsummengesichertes PDF -- nie ein leerer Entwurf (VOR jeder
    # Mutation, nach den fachlichen Freigabe-Gates).
    # E2a (Codex-Vertrag E2, Negativfaelle 4/6/7): nur ein an die AKTUELLE
    # Nachhaltigkeitspraeferenz gebundenes Kundendokument ist signierbar;
    # veraltete/nicht lesbare Erfassung sperrt (mit Audit-Eintrag).
    assert_preference_document_bound(
        db, mandate, doc, channel=CHANNEL_SIGNATURE,
        audit=_preference_audit(db, current_user, mandate, request),
    )
    # E2b / N-888-09: genau den gebundenen Strategie-Inhalt des Dokuments
    # gegen die Kundenausschluesse pruefen (nicht die aktuelle Allokation).
    assert_document_sustainability_floor(
        db, mandate, doc, channel=CHANNEL_SIGNATURE,
        audit=_floor_audit(db, current_user, mandate, request),
    )
    from services.signature_artifact import assert_signable_artifact

    assert_signable_artifact(doc)
    # CCX P5 (Vertrag §8.4): ein Empfehlungsdokument ist nur signierbar, wenn
    # der aktuelle Entscheid auslieferbar ist (SEALED+FRESH, FX jetzt,
    # Parametersatz/Zielkennzahl) und -- fuer Entscheid-Dokumente -- genau
    # dieses archivierte PDF als Artefakt dieses Envelopes ausgeliefert wurde.
    p5_signature = require_signature_envelope(
        db, mandate, doc, channel="ADVISOR_SIGNATURE", user=current_user,
        ip_address=_extract_client_ip(request),
    )
    # REC-006 (Codex-Audit 2026-08-25): dieser Endpoint hatte keinerlei
    # Status-Gate -- ein zweiter Aufruf mit signed_by_advisor/signed_by_client
    # ueberschrieb klaglos Bild/Name/Zeitstempel/IP einer bereits geleisteten
    # Signatur. Fuer FINMA-E-Signing muss eine einmal geleistete Signatur
    # unveraenderlich bleiben -- ein Korrektur-Bedarf gehoert in einen neuen
    # Signaturvorgang (Dokument zuruecksetzen), nicht in ein stilles Ueberschreiben.
    if body.signed_by_advisor and doc.signed_by_advisor:
        raise HTTPException(
            status_code=409,
            detail="Dokument wurde bereits vom Berater unterzeichnet -- Signatur ist unveraenderlich.",
        )
    if body.signed_by_client and doc.signed_by_client:
        raise HTTPException(
            status_code=409,
            detail="Dokument wurde bereits vom Kunden unterzeichnet -- Signatur ist unveraenderlich.",
        )
    now = _now()
    signer_ip = _extract_client_ip(request)
    signer_name = body.signer_name.strip()
    if body.signed_by_advisor:
        doc.signed_by_advisor = 1
        doc.signature_advisor_image = body.signature_image
        doc.signature_advisor_signer_name = signer_name
        doc.signature_advisor_signed_at = now
        doc.signature_advisor_ip = signer_ip
    if body.signed_by_client:
        doc.signed_by_client = 1
        doc.signature_client_image = body.signature_image
        doc.signature_client_signer_name = signer_name
        doc.signature_client_signed_at = now
        doc.signature_client_ip = signer_ip
    if not doc.signed_at:
        doc.signed_at = now
    doc.status = (
        "Unterzeichnet"
        if doc.signed_by_advisor and doc.signed_by_client
        else "Teilweise unterzeichnet"
    )
    doc.updated_at = now
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="contract_documents", record_id=doc_id, action="UPDATE",
        field_name="status", new_value=doc.status, mandate_id=mandate_id,
        ip_address=signer_ip)
    if p5_signature is not None:
        record_signature_publication(
            db, p5_signature, mandate=mandate,
            artifact_id=f"{doc.id}:{'advisor' if body.signed_by_advisor else 'client'}", user=current_user,
        )
    db.commit()
    db.refresh(doc)
    return doc


# ── H8 C-2: Rechtliche Angaben + Kundeninformation (Art. 8/9 FIDLEG) ──────────

def _legal_profile_response(tenant_id: str, profile: dict | None) -> TenantLegalProfileResponse:
    missing = legal_profile_missing_fields(profile)
    labels = dict(LEGAL_PROFILE_FIELDS)
    data = {name: (profile or {}).get(name) for name in labels}
    return TenantLegalProfileResponse(
        tenant_id=tenant_id,
        present=profile is not None,
        **data,
        revision=int((profile or {}).get("revision") or 0),
        profile_hash=(profile or {}).get("profile_hash"),
        updated_by=(profile or {}).get("updated_by"),
        updated_at=(profile or {}).get("updated_at"),
        missing_fields=missing,
        missing_labels=[labels.get(name, name) for name in missing],
        field_labels=labels,
        supervision_labels=dict(SUPERVISION_LABELS),
        complete=not missing,
    )


@router.get("/compliance/legal-profile", response_model=TenantLegalProfileResponse)
def get_tenant_legal_profile(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_client_flow_reader),
):
    """Rechtliche Angaben der eigenen Firma fuer die Kundeninformation nach
    Art. 8 Abs. 1 FIDLEG, samt Liste der fehlenden Pflichtangaben."""
    tenant_id = _resolve_tenant_id_for_user(current_user)
    return _legal_profile_response(tenant_id, load_tenant_legal_profile(db, tenant_id))


@router.put("/compliance/legal-profile", response_model=TenantLegalProfileResponse)
def update_tenant_legal_profile(
    body: TenantLegalProfileUpdate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Pflege durch einen Firmen-Admin. Jede geaenderte Angabe wird feldweise
    (alt/neu) im Audit-Log festgehalten; Revision und Inhalts-Hash werden
    nachgefuehrt. Ares belegt keinen Wert vor."""
    # N-890-08: im Strict-Modus (Multi-Tenant) schreibt ein Admin ohne eigene
    # Firma nie die Angaben des Standard-Mandanten (Kundendokument einer
    # anderen Firma).
    if not getattr(current_user, "tenant_id", None) and _effective_strict_tenant_isolation(settings):
        raise HTTPException(status_code=403, detail={
            "reason_code": "LEGAL_PROFILE_TENANT_REQUIRED",
            "message": "Im Mehrmandanten-Betrieb braucht der Admin eine eigene Firma.",
        })
    tenant_id = _resolve_tenant_id_for_user(current_user)
    tenant = db.query(Tenant).filter(Tenant.id == tenant_id, Tenant.deleted_at.is_(None)).first()
    if tenant is None:
        raise HTTPException(status_code=404, detail="Eigene Firma nicht gefunden")
    now = _now()
    profile = db.query(TenantLegalProfile).filter(TenantLegalProfile.tenant_id == tenant_id).first()
    created = profile is None
    if created:
        profile = TenantLegalProfile(
            id=new_uuid(), tenant_id=tenant_id, revision=0, created_at=now, updated_at=now,
        )
        db.add(profile)
    changes: list[tuple[str, str | None, str | None]] = []
    for name, value in body.model_dump(exclude_unset=True).items():
        new_value = (str(value).strip() or None) if value is not None else None
        old_value = getattr(profile, name)
        if (old_value or None) != new_value:
            setattr(profile, name, new_value)
            changes.append((name, old_value, new_value))
    if changes or created:
        profile.revision = int(profile.revision or 0) + (1 if changes else 0)
        profile.profile_hash = legal_profile_hash(
            {name: getattr(profile, name) for name, _label in LEGAL_PROFILE_FIELDS}
        )
        profile.updated_by = current_user.id
        profile.updated_at = now
        ip_address = _extract_client_ip(request)
        for name, old_value, new_value in changes:
            log(db, user_id=current_user.id, user_name=current_user.full_name,
                table_name="tenant_legal_profiles", record_id=tenant_id, action="UPDATE",
                field_name=name, old_value=old_value, new_value=new_value,
                ip_address=ip_address, tenant_id=tenant_id)
        db.commit()
    return _legal_profile_response(tenant_id, load_tenant_legal_profile(db, tenant_id))


# ── C-890-01: Wiedervorlage-Policy der KYC-Bestaetigung ────────────────────────
#
# Ares erfindet keine Frist: der Owner erfasst je Jurisdiktion eine Policy-
# Version (Normalfrist, optional strengere PEP-/Hochrisiko-Frist, Gueltigkeit,
# Quelle), eine ZWEITE Person mit Admin-Rolle aktiviert sie mit dem gesehenen
# Inhalts-Hash und der Freigabereferenz. Beide Tabellen sind append-only; eine
# Aenderung ist eine neue Version. Ohne wirksame Policy sperrt das Gate
# (services/recommendation_release_gate.py::kyc_review_findings).

def _kyc_review_tenant(current_user: User) -> str:
    # Wie die rechtlichen Angaben (N-890-08): im Strict-Modus nie die Policy
    # des Standard-Mandanten fuer einen Admin ohne eigene Firma.
    if not getattr(current_user, "tenant_id", None) and _effective_strict_tenant_isolation(settings):
        raise HTTPException(status_code=403, detail={
            "reason_code": "KYC_REVIEW_POLICY_TENANT_REQUIRED",
            "message": "Im Mehrmandanten-Betrieb braucht der Admin eine eigene Firma.",
        })
    return _resolve_tenant_id_for_user(current_user)


def _kyc_review_defect_or_422(policy: dict) -> None:
    defect = kyc_review_policy_defect(policy)
    if defect is None:
        return
    if defect == "elevated_looser_than_normal":
        detail = {"reason_code": "KYC_REVIEW_POLICY_ELEVATED_LOOSER", "message": (
            "Die Frist fuer PEP/erhoehtes Risiko darf nicht laenger sein als die Normalfrist.")}
    elif defect in ("valid_from", "valid_until"):
        detail = {"reason_code": "KYC_REVIEW_POLICY_VALIDITY_INVALID", "message": (
            "Das Gueltigkeitsende liegt vor dem Gueltigkeitsbeginn.")}
    else:
        detail = {"reason_code": "KYC_REVIEW_POLICY_INTERVAL_INVALID", "message": (
            "Der Abstand muss eine positive Zahl ganzer Monate sein.")}
    raise HTTPException(status_code=422, detail={**detail, "defect": defect})


def _kyc_review_policy_status(policy: dict, activation: dict | None, current: dict, today: str) -> str:
    if activation is None:
        return "entwurf"
    effective = current.get("policy") or {}
    if str(effective.get("id")) == str(policy["id"]):
        if current["reason_code"] == "KYC_REVIEW_POLICY_EXPIRED":
            return "abgelaufen"
        if current["reason_code"] == "KYC_REVIEW_POLICY_NOT_YET_EFFECTIVE":
            return "freigegeben_noch_nicht_wirksam"
        return "wirksam" if not current["reason_code"] else "gesperrt"
    if kyc_review_effective_from(policy, activation) > today:
        return "freigegeben_noch_nicht_wirksam"
    return "abgeloest"


def _kyc_review_policy_response(policy: dict, activation: dict | None, current: dict,
                                today: str, approver_account: dict | None = None) -> KycReviewPolicyResponse:
    return KycReviewPolicyResponse(
        **{key: policy.get(key) for key in (
            "id", "tenant_id", "jurisdiction", "policy_id", "version", "normal_max_months",
            "elevated_max_months", "valid_from", "valid_until", "source_reference",
            "created_by", "created_at", "policy_hash",
        )},
        status=_kyc_review_policy_status(policy, activation, current, today),
        activation_id=(activation or {}).get("id"),
        predecessor_activation_id=(activation or {}).get("predecessor_activation_id"),
        approved_by=(activation or {}).get("approved_by"),
        approved_at=(activation or {}).get("approved_at"),
        approval_reference=(activation or {}).get("approval_reference"),
        effective_from=kyc_review_effective_from(policy, activation) if activation else None,
        approver_account=approver_account,
    )


def _kyc_review_row_response(db: Session, tenant_id: str, jurisdiction: str,
                             policy_row_id: str) -> KycReviewPolicyResponse:
    today = _now()[:10]
    policies, activations = kyc_review_policy_chain(db, tenant_id, jurisdiction)
    current = resolve_kyc_review_policy(db, tenant_id, jurisdiction, today)
    activation = next((a for a in activations if str(a["policy_row_id"]) == str(policy_row_id)), None)
    return _kyc_review_policy_response(
        policies[str(policy_row_id)], activation, current, today,
        kyc_approver_account(db, activation["approved_by"]) if activation else None,
    )


@router.get("/compliance/kyc-review-policies", response_model=KycReviewPolicyOverview)
def list_kyc_review_policies(
    jurisdiction: str | None = Query(default=None, min_length=2, max_length=2),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_client_flow_reader),
):
    """Wiedervorlage-Policies der eigenen Firma (alle Versionen samt Status)
    und die heute wirksame Version. Ohne Angabe gilt das Sitzland der Firma
    aus den rechtlichen Angaben."""
    tenant_id = _resolve_tenant_id_for_user(current_user)
    jur = (jurisdiction or "").upper() or kyc_review_jurisdiction(db, tenant_id)
    today = _now()[:10]
    current = resolve_kyc_review_policy(db, tenant_id, jur, today)
    rows: list[KycReviewPolicyResponse] = []
    if jur:
        policies, activations = kyc_review_policy_chain(db, tenant_id, jur)
        by_policy = {str(a["policy_row_id"]): a for a in activations}
        for policy in sorted(policies.values(), key=lambda p: int(p.get("version") or 0), reverse=True):
            act = by_policy.get(str(policy["id"]))
            rows.append(_kyc_review_policy_response(
                policy, act, current, today, kyc_approver_account(db, act["approved_by"]) if act else None,
            ))
    return KycReviewPolicyOverview(
        tenant_id=tenant_id, jurisdiction=jur, status=current["status"],
        reason_code=current["reason_code"], effective_policy=current["policy"], policies=rows,
    )


@router.post("/compliance/kyc-review-policies", response_model=KycReviewPolicyResponse, status_code=201)
def create_kyc_review_policy(
    body: KycReviewPolicyCreate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Neue Version der Wiedervorlage-Policy erfassen (Firmen-Admin). Wirksam
    erst nach Freigabe durch eine zweite Person (``/activate``). Ares belegt
    keinen Wert vor; die Version vergibt der Server fortlaufend."""
    tenant_id = _kyc_review_tenant(current_user)
    data = body.model_dump()
    _kyc_review_defect_or_422(data)
    policies, _activations = kyc_review_policy_chain(db, tenant_id, body.jurisdiction)
    version = max((int(p.get("version") or 0) for p in policies.values()), default=0) + 1
    now = _now()
    record = KycReviewPolicy(
        id=new_uuid(), tenant_id=tenant_id, jurisdiction=body.jurisdiction, policy_id=body.policy_id,
        version=version, normal_max_months=int(body.normal_max_months),
        elevated_max_months=(int(body.elevated_max_months) if body.elevated_max_months is not None else None),
        valid_from=body.valid_from, valid_until=body.valid_until, source_reference=body.source_reference,
        created_by=current_user.id, created_at=now,
    )
    record.policy_hash = row_seal(
        {c.name: getattr(record, c.name) for c in record.__table__.columns}, "policy_hash",
    )
    db.add(record)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise_if_check_violation(exc)
        raise HTTPException(status_code=409, detail={
            "reason_code": "KYC_REVIEW_POLICY_VERSION_CONFLICT",
            "message": "Gleichzeitig wurde eine andere Version erfasst; bitte neu laden.",
        }) from exc
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="kyc_review_policies", record_id=record.id, action="CREATE",
        field_name="kyc_review_policy_proposed",
        new_value=(f"{record.policy_id} v{record.version} ({record.jurisdiction}); normal "
                   f"{record.normal_max_months} Monate; PEP/erhoeht "
                   f"{record.elevated_max_months if record.elevated_max_months is not None else 'wie normal'}; "
                   f"gueltig ab {record.valid_from}; hash {record.policy_hash}"),
        ip_address=_extract_client_ip(request), tenant_id=tenant_id)
    db.commit()
    return _kyc_review_row_response(db, tenant_id, record.jurisdiction, record.id)


@router.post("/compliance/kyc-review-policies/{policy_row_id}/activate", response_model=KycReviewPolicyResponse)
def activate_kyc_review_policy(
    policy_row_id: str,
    body: KycReviewPolicyActivate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_compliance_approver),
):
    """Vier-Augen-Freigabe und Aktivierung einer Policy-Version: nur eine
    ZWEITE Person -- Firmen-Admin oder externe Compliance-Person (Rolle
    ``compliance_reviewer``, nur Freigabe/Lesen) --, mit dem gesehenen Inhalts-Hash und der
    Freigabereferenz. Die Aktivierungen bilden eine lineare Kette; zwei
    gleichzeitige Aktivierungen auf denselben Stand koennen nie beide gelingen
    (UNIQUE auf den Vorgaenger, 409)."""
    tenant_id = _kyc_review_tenant(current_user)
    policy_obj = db.query(KycReviewPolicy).filter(
        KycReviewPolicy.id == policy_row_id, KycReviewPolicy.tenant_id == tenant_id,
    ).first()
    if policy_obj is None:
        raise HTTPException(status_code=404, detail="Policy-Version nicht gefunden")
    policy = {c.name: getattr(policy_obj, c.name) for c in policy_obj.__table__.columns}
    existing = db.query(KycReviewPolicyActivation).filter(
        KycReviewPolicyActivation.policy_row_id == policy_obj.id,
    ).first()
    if existing is not None:
        raise HTTPException(status_code=409, detail={
            "reason_code": "KYC_REVIEW_POLICY_ALREADY_ACTIVATED",
            "message": "Diese Policy-Version ist bereits freigegeben.",
        })
    if same_person(db, policy_obj.created_by, current_user.id):
        raise HTTPException(status_code=403, detail={
            "reason_code": "KYC_REVIEW_POLICY_SAME_PERSON",
            "message": "Die Freigabe muss durch eine zweite Person erfolgen.",
        })
    # N-897-02: externe Compliance-Person nur mit selbst aktiviertem Konto + 2FA.
    assert_compliance_reviewer_ready(current_user)
    if row_seal(policy, "policy_hash") != policy_obj.policy_hash or body.policy_hash != policy_obj.policy_hash:
        raise HTTPException(status_code=409, detail={
            "reason_code": "KYC_REVIEW_POLICY_HASH_MISMATCH",
            "message": "Der bestaetigte Inhalts-Hash stimmt nicht mit der Policy-Version ueberein.",
        })
    _kyc_review_defect_or_422(policy)
    now = _now()
    if policy_obj.valid_until and str(policy_obj.valid_until) < now[:10]:
        raise HTTPException(status_code=422, detail={
            "reason_code": "KYC_REVIEW_POLICY_VALIDITY_INVALID",
            "message": "Eine bereits abgelaufene Policy-Version kann nicht freigegeben werden.",
        })
    # Kopf der bestehenden Kette (Stichtag weit in der Zukunft = juengste
    # Aktivierung); eine defekte oder mehrdeutige Kette wird nicht verlaengert.
    head = resolve_kyc_review_policy(db, tenant_id, policy_obj.jurisdiction, "9999-12-31")
    if head["activation_row"] is None:
        if head["reason_code"] not in ("KYC_REVIEW_POLICY_MISSING", "KYC_REVIEW_POLICY_UNAPPROVED"):
            raise HTTPException(status_code=409, detail={
                "reason_code": head["reason_code"], "message": "Die bestehende Policy-Kette ist nicht eindeutig.",
            })
        predecessor = KYC_REVIEW_GENESIS
    else:
        if head["reason_code"] not in (None, "KYC_REVIEW_POLICY_EXPIRED"):
            raise HTTPException(status_code=409, detail={
                "reason_code": head["reason_code"], "message": "Die bestehende Policy-Kette ist ungueltig.",
            })
        if int(policy_obj.version) <= int(head["policy_row"]["version"]):
            raise HTTPException(status_code=409, detail={
                "reason_code": "KYC_REVIEW_POLICY_VERSION_STALE",
                "message": "Es ist bereits eine neuere Version freigegeben; bitte eine neue Version erfassen.",
            })
        predecessor = str(head["activation_row"]["id"])
    activation = KycReviewPolicyActivation(
        id=new_uuid(), tenant_id=tenant_id, jurisdiction=policy_obj.jurisdiction,
        policy_row_id=policy_obj.id, predecessor_activation_id=predecessor,
        approved_by=current_user.id, approved_at=now,
        approval_reference=body.approval_reference.strip(), policy_hash=policy_obj.policy_hash,
        # N-897-13: Bereitschaft (oben geprueft) im Aktivierungssiegel eingefroren.
        approver_ready=1,
    )
    activation.activation_hash = row_seal(
        {c.name: getattr(activation, c.name) for c in activation.__table__.columns}, "activation_hash",
    )
    db.add(activation)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise_if_check_violation(exc)
        raise HTTPException(status_code=409, detail={
            "reason_code": "KYC_REVIEW_POLICY_ACTIVATION_CONFLICT",
            "message": "Gleichzeitig wurde eine andere Version freigegeben; bitte neu laden.",
        }) from exc
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="kyc_review_policy_activations", record_id=activation.id, action="CREATE",
        field_name="kyc_review_policy_activated",
        new_value=(f"{policy_obj.policy_id} v{policy_obj.version} ({policy_obj.jurisdiction}); "
                   f"Vorgaenger {predecessor}; hash {policy_obj.policy_hash}; "
                   f"ua={short_user_agent(request)}; Freigeberkonto "
                   f"{(kyc_approver_account(db, current_user.id) or {}).get('role')}, eingeladen "
                   f"{(kyc_approver_account(db, current_user.id) or {}).get('invited_at') or '-'}, aktiviert "
                   f"{(kyc_approver_account(db, current_user.id) or {}).get('activated_at') or '-'}"),
        ip_address=_extract_client_ip(request), tenant_id=tenant_id)
    db.commit()
    return _kyc_review_row_response(db, tenant_id, policy_obj.jurisdiction, policy_obj.id)


@router.get("/mandates/{mandate_id}/client-onboarding/status",
            response_model=ClientOnboardingStatusResponse)
def get_client_onboarding_status(
    mandate_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Stand von Kundeninformation (Art. 8/9 FIDLEG) und GwG-Bestaetigung --
    dieselbe Quelle wie das Gate vor Finalisierung und Vertragsunterzeichnung."""
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    return client_onboarding_status(db, mandate)


def _utc_storage_timestamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


@router.post("/mandates/{mandate_id}/client-information/deliveries",
             response_model=ClientInformationDeliveryResponse, status_code=201)
def record_client_information_delivery(
    mandate_id: str,
    body: ClientInformationDeliveryCreate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor),
):
    """Abgabenachweis der Kundeninformation: archivierte Fassung (Byte-Hash),
    Vorlagenversion, Revision/Hash der rechtlichen Angaben, Zeitpunkt und Kanal.
    Append-only. Nur die zu den aktuellen rechtlichen Angaben passende Fassung
    ist abgebbar; der Zeitpunkt darf nicht in der Zukunft liegen."""
    enforce_data_classification(body.data_classification)
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    doc = _get_document_or_404(mandate_id, body.contract_document_id, db)
    if doc.document_type != CLIENT_INFORMATION_DOCUMENT_TYPE or not doc.checksum_sha256:
        raise HTTPException(status_code=422, detail={
            "reason_code": "CLIENT_INFORMATION_DOCUMENT_INVALID",
            "message": "Das Dokument ist keine archivierte Kundeninformation (PDF mit Pruefsumme).",
        })
    tenant_id = mandate_tenant_id(db, mandate)
    profile = load_tenant_legal_profile(db, tenant_id)
    missing = legal_profile_missing_fields(profile)
    if missing:
        raise HTTPException(status_code=409, detail={
            "reason_code": CLIENT_INFORMATION_TENANT_DATA_MISSING,
            "message": "Rechtliche Angaben der Firma unvollstaendig: " + ", ".join(missing),
            "missing_fields": missing,
        })
    try:
        meta = json.loads(doc.content_json or "{}")
    except (TypeError, ValueError):
        meta = {}
    current_hash = legal_profile_hash(profile)
    if (
        not isinstance(meta, dict)
        or meta.get("legal_profile_hash") != current_hash
        or meta.get("template_version") != CLIENT_INFORMATION_TEMPLATE_VERSION
    ):
        raise HTTPException(status_code=409, detail={
            "reason_code": "CLIENT_INFORMATION_OUTDATED",
            "message": (
                "Diese Fassung der Kundeninformation entspricht nicht den aktuellen "
                "rechtlichen Angaben bzw. der aktuellen Vorlage. Bitte das PDF neu "
                "erstellen und die neue Fassung uebergeben."
            ),
        })
    delivered = datetime.fromisoformat(body.delivered_at)
    now_dt = datetime.now(timezone.utc)
    if delivered > now_dt:
        raise HTTPException(status_code=422, detail={
            "reason_code": "CLIENT_INFORMATION_DELIVERY_IN_FUTURE",
            "message": "Der Uebergabezeitpunkt darf nicht in der Zukunft liegen.",
        })
    delivered_at = _utc_storage_timestamp(delivered)
    # N-890-02: eine Fassung kann nicht vor ihrer Erstellung uebergeben worden sein.
    document_created = str(doc.pdf_generated_at or doc.created_at or "")
    if not document_created or delivered_at < document_created:
        raise HTTPException(status_code=422, detail={
            "reason_code": "CLIENT_INFORMATION_DELIVERY_BEFORE_DOCUMENT",
            "message": (
                "Der Uebergabezeitpunkt liegt vor der Erstellung dieser Fassung "
                f"({document_created or 'unbekannt'})."
            ),
        })
    # N-890-02: Rueckdatierung ueber 24 h nur mit Begruendung (auditiert).
    backdating_reason = (body.backdating_reason or "").strip() or None
    if (now_dt - delivered).total_seconds() > 24 * 3600 and (
        backdating_reason is None or len(backdating_reason) < 10
    ):
        raise HTTPException(status_code=422, detail={
            "reason_code": "CLIENT_INFORMATION_BACKDATING_REASON_REQUIRED",
            "message": (
                "Die Uebergabe liegt mehr als 24 Stunden zurueck; bitte begruenden "
                "(mind. 10 Zeichen), warum sie erst jetzt erfasst wird."
            ),
        })
    now = _now()
    # N-890-02: ist bereits ein Vertrag unterzeichnet, gilt die Abgabe als
    # "nachtraeglich" -- sie zaehlt nie als vorvertragliche Abgabe.
    concluded = contract_concluded_at(db, mandate.id)
    record = ClientInformationDelivery(
        id=new_uuid(), tenant_id=tenant_id, mandate_id=mandate.id,
        client_id=mandate.client_id, contract_document_id=doc.id,
        template_version=CLIENT_INFORMATION_TEMPLATE_VERSION,
        legal_profile_revision=int(profile.get("revision") or 0),
        legal_profile_hash=current_hash, pdf_sha256=doc.checksum_sha256,
        delivered_at=delivered_at, delivery_channel=body.delivery_channel,
        delivery_timing="nachtraeglich" if concluded else "vor_vertragsabschluss",
        backdating_reason=backdating_reason,
        recorded_by=current_user.id, recorded_at=now,
    )
    record.delivery_hash = row_seal(
        {column.name: getattr(record, column.name) for column in record.__table__.columns},
        "delivery_hash",
    )
    db.add(record)
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="client_information_deliveries", record_id=record.id, action="CREATE",
        field_name="delivered_at",
        new_value=f"{delivered_at} ({body.delivery_channel}; {record.delivery_timing})"
        + (f"; Begruendung Nachtrag: {backdating_reason}" if backdating_reason else ""),
        mandate_id=mandate.id, client_id=mandate.client_id,
        ip_address=_extract_client_ip(request))
    db.commit()
    db.refresh(record)
    return record


# ── Conflicts of Interest ──────────────────────────────────────────────────────

@router.get("/mandates/{mandate_id}/conflict-disclosures",
            response_model=list[ConflictDisclosureResponse])
@router.get("/mandates/{mandate_id}/conflicts",
            response_model=list[ConflictDisclosureResponse])
def list_conflicts(
    mandate_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    rows = db.query(ConflictOfInterestDisclosure).filter(
        ConflictOfInterestDisclosure.mandate_id == mandate_id,
        ConflictOfInterestDisclosure.deleted_at.is_(None)
    ).all()
    # L2c (H-192): Freitexte geoeffnet, nie als Umschlag.
    reader = _advisory_log.ProtocolReader(db)
    return [_conflict_response(row, db, client_id=mandate.client_id, reader=reader) for row in rows]


@router.post("/mandates/{mandate_id}/conflicts",
             response_model=ConflictDisclosureResponse, status_code=201)
def create_conflict(
    mandate_id: str,
    body: ConflictDisclosureCreate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor)
):
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    fields = body.model_dump()
    # N-861-1: eine Produktbindung muss auf ein fuer diesen Tenant sichtbares
    # Produkt zeigen (fremde private Produkte -> 404, kein Existenz-Leck).
    # Unabhaengig von strict_tenant_isolation: global oder eigener Tenant.
    if fields.get("product_id"):
        bound = db.query(Product).filter(
            Product.id == str(fields["product_id"]), Product.deleted_at.is_(None),
        ).first()
        bound_tid = str(getattr(bound, "tenant_id", None) or "").strip() if bound else ""
        if bound is None or (bound_tid and bound_tid != str(_resolve_tenant_id_for_user(current_user)).strip()):
            raise HTTPException(status_code=404, detail="Produkt nicht gefunden")
        fields["product_id"] = bound.id
    # 2026-07-25 (Generalaudit): siehe create_document -- kein DB-Spalten-
    # Aequivalent auf ConflictOfInterestDisclosure, nur Enforcement.
    enforce_data_classification(fields.pop("data_classification", None))
    # 2026-07-27 (Retrozessions-Feature): reimbursed_to_client=None bedeutet
    # "nicht angegeben" -- aus der firmenweiten Tenant-Vorbelegung auffuellen
    # (Spalte ist NOT NULL, kann nicht als None persistiert werden).
    if fields.get("reimbursed_to_client") is None:
        tenant_id = getattr(mandate, "tenant_id", None)
        tenant = db.query(Tenant).filter(Tenant.id == tenant_id).first() if tenant_id else None
        fields["reimbursed_to_client"] = bool(getattr(tenant, "default_retrocession_reimbursement", 0)) if tenant else False
    now = _now()
    conflict = ConflictOfInterestDisclosure(
        id=new_uuid(), mandate_id=mandate_id,
        disclosed_by=current_user.id,
        disclosed_to_client=0, client_acknowledged=0,
        created_at=now, updated_at=now,
        **fields
    )
    # L2c (H-192): Beschreibung mit dem Kundenschluessel versiegeln
    # (DSG-Loeschung per Crypto-Shred), Siegel ueber den Umschlag. Die
    # Massnahme ist eine Kategorie (CHECK-Liste), kein Freitext.
    try:
        _advisory_log.seal_conflict_texts(db, conflict, mandate.client_id)
    except _advisory_log.ProtocolTextSealError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    db.add(conflict)
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="conflict_of_interest_disclosures", record_id=conflict.id,
        action="CREATE", mandate_id=mandate_id, client_id=mandate.client_id,
        ip_address=_extract_client_ip(request))
    db.commit()
    db.refresh(conflict)
    return _conflict_response(conflict, db, client_id=mandate.client_id)


# ── Interessenkonflikte: Aufloesung ───────────────────────────────────────────
# CONFLICT-RESOLUTION-001 (2026-10-13). Vorher gab es nur GET und CREATE, und
# CREATE erzwang `disclosed_to_client=0, client_acknowledged=0`. Es existierte
# KEIN Weg, diese Flags je zu aendern -- der Zustand war produktiv ueberhaupt
# nicht aufloesbar (Codex-Review zu PR #585, Punkt 3). Ein
# Finalisierungs-Gate auf dem Konfliktzustand (COST-FINALIZATION-001) haette
# damit jedes Mandat mit einer einzigen Konfliktzeile unaufloesbar blockiert:
# fail-closed waere nicht sicher gewesen, sondern funktionsunfaehig.
#
# KEINE eigene Transitionstabelle wie bei den Goal-Lifecycle-Entscheidungen
# (ADR-3). Dort traegt jede Entscheidung eine BEGRUENDUNG und einen
# typisierten Von/Nach-Zustand, die das generische Audit-Log nicht ausdruecken
# kann. Eine Offenlegung ist dagegen eine Handlung, keine Abwaegung -- und
# `audit_log` ist bereits ein append-only Ereignisspeicher mit Hash-Kette
# (SEC-003) und Unveraenderlichkeits-Trigger. Eine zweite Tabelle waere
# Duplikation.


def _get_conflict_or_404(
    mandate_id: str, conflict_id: str, db: Session, current_user: User,
):
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    conflict = db.query(ConflictOfInterestDisclosure).filter(
        ConflictOfInterestDisclosure.id == conflict_id,
        # An das Mandat gebunden: ein Konflikt eines ANDEREN Mandats darf
        # ueber diesen Pfad nicht erreichbar sein.
        ConflictOfInterestDisclosure.mandate_id == mandate_id,
        ConflictOfInterestDisclosure.deleted_at.is_(None),
    ).first()
    if conflict is None:
        raise HTTPException(status_code=404, detail="Interessenkonflikt nicht gefunden.")
    return mandate, conflict


def _validated_event_timestamp(
    raw, *, conflict, field_label: str, not_before: str | None = None,
    not_before_label: str | None = None,
) -> str:
    """Ein nachgetragener Zeitpunkt, in plausible Grenzen gezwungen.

    Ohne Angabe die Serverzeit. Mit Angabe sind zwei Dinge ausgeschlossen:
    ein Zeitpunkt in der ZUKUNFT, und einer VOR der Erfassung des Konflikts.
    Ein Gespraech von gestern nachzutragen ist legitim und der Normalfall;
    ein Datum zu erfinden, das vor der Existenz des Konflikts liegt, oder
    eines in der Zukunft, ist kein Nachtrag mehr.
    """
    now = _now()
    if not raw:
        return now
    candidate = str(raw).strip()
    # C-860-01-Folgebefund: Grenzen auf echten UTC-Zeitpunkten pruefen, nicht
    # als Text. Ein erfasster Zeitpunkt mit Offset (z. B. '+01:00') oder in
    # anderer Schreibweise als '...Z' wurde als Text falsch eingeordnet.
    candidate_at = parse_utc_timestamp(candidate) if len(candidate) >= 10 else None
    if candidate_at is None:
        raise HTTPException(
            status_code=422,
            detail=f"{field_label} ist kein gueltiger Zeitpunkt: {candidate!r}",
        )
    if candidate_at > parse_utc_timestamp(now):
        raise HTTPException(
            status_code=422,
            detail=f"{field_label} darf nicht in der Zukunft liegen.",
        )
    created_at = str(getattr(conflict, "created_at", "") or "")
    created_at_utc = parse_utc_timestamp(created_at) if created_at else None
    if created_at_utc is not None and candidate_at < created_at_utc:
        raise HTTPException(
            status_code=422,
            detail=(
                f"{field_label} liegt vor der Erfassung des Konflikts "
                f"({created_at}) -- bitte den tatsaechlichen Zeitpunkt erfassen."
            ),
        )
    # C-867-01: zusaetzliche Untergrenze (Kenntnisnahme nie vor der
    # Offenlegung). Der Aufrufer stellt sicher, dass sie lesbar ist.
    if not_before is not None:
        not_before_utc = parse_utc_timestamp(not_before)
        if not_before_utc is None or candidate_at < not_before_utc:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"{field_label} liegt vor der {not_before_label or 'Untergrenze'} "
                    f"({not_before}) -- bitte den tatsaechlichen Zeitpunkt erfassen."
                ),
            )
    return candidate


def _conflict_response(
    conflict, db: Session | None = None, *, client_id: str | None = None, reader=None,
) -> dict:
    """Die Konfliktzeile samt abgeleitetem Nachweiszustand.

    Derselbe Resolver wie im Advisory-Report (CONFLICT-STATE-001), damit der
    Berater nach jedem Aufruf SIEHT, was noch fehlt, statt es zu raten -- und
    damit beide Kanaele nicht auseinanderlaufen koennen.
    """
    from services.advisory_report import _conflict_resolution_state

    state, missing = _conflict_resolution_state(
        conflict,
        disclosed=bool(int(getattr(conflict, "disclosed_to_client", 0) or 0)),
        acknowledged=bool(int(getattr(conflict, "client_acknowledged", 0) or 0)),
    )
    payload = {
        column.name: getattr(conflict, column.name, None)
        for column in ConflictOfInterestDisclosure.__table__.columns
    }
    # L2c: versiegelte Freitexte geoeffnet; geloescht -> «Gelöscht (DSG).»,
    # veraendert -> leer (Kundenkanaele sperren separat).
    texts = _advisory_log.conflict_text_view(db, conflict, client_id=client_id, reader=reader)
    payload["description"] = texts["description"]
    payload["mitigation_action"] = texts["mitigation_action"]
    payload.pop("text_seal", None)
    payload["resolution_state"] = state
    payload["missing_evidence"] = missing
    return payload


@router.post("/mandates/{mandate_id}/conflicts/{conflict_id}/disclose",
             response_model=ConflictDisclosureResponse)
def disclose_conflict(
    mandate_id: str,
    conflict_id: str,
    body: ConflictDiscloseRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor),
):
    """Die Offenlegung an den Kunden protokollieren (FIDLEG Art. 25/26)."""
    mandate, conflict = _get_conflict_or_404(mandate_id, conflict_id, db, current_user)
    if int(getattr(conflict, "disclosed_to_client", 0) or 0):
        # NICHT ueberschreiben. Der urspruengliche Zeitpunkt IST der
        # Nachweis; ihn durch einen neuen zu ersetzen wuerde ihn vernichten.
        raise HTTPException(
            status_code=409,
            detail=(
                "Dieser Interessenkonflikt ist bereits als offengelegt erfasst "
                f"({getattr(conflict, 'disclosed_at', None)}). Der "
                "urspruengliche Zeitpunkt wird nicht ueberschrieben."
            ),
        )
    disclosed_at = _validated_event_timestamp(
        body.disclosed_at, conflict=conflict, field_label="disclosed_at",
    )
    conflict.disclosed_to_client = 1
    conflict.disclosed_at = disclosed_at
    # `disclosed_by` wurde beim Anlegen auf den Ersteller gesetzt, obwohl
    # nichts offengelegt war -- jetzt traegt es, was der Name sagt.
    conflict.disclosed_by = current_user.id
    if body.document_id:
        conflict.document_id = body.document_id
    conflict.updated_at = _now()
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="conflict_of_interest_disclosures", record_id=conflict.id,
        action="UPDATE", field_name="disclosed_to_client",
        old_value="0", new_value="1",
        mandate_id=mandate_id, client_id=mandate.client_id,
        ip_address=_extract_client_ip(request))
    db.commit()
    db.refresh(conflict)
    return _conflict_response(conflict, db, client_id=mandate.client_id)


@router.post("/mandates/{mandate_id}/conflicts/{conflict_id}/acknowledge",
             response_model=ConflictDisclosureResponse)
def acknowledge_conflict(
    mandate_id: str,
    conflict_id: str,
    body: ConflictAcknowledgeRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor),
):
    """Die Kenntnisnahme des Kunden protokollieren."""
    mandate, conflict = _get_conflict_or_404(mandate_id, conflict_id, db, current_user)
    if not int(getattr(conflict, "disclosed_to_client", 0) or 0):
        # Der Kunde kann nicht bestaetigen, was ihm nie offengelegt wurde.
        # Genau dieser Widerspruch wird im Report als
        # `acknowledged_without_disclosure` gemeldet (CONFLICT-STATE-001) --
        # hier wird er von vornherein verhindert, statt ihn erzeugbar zu
        # lassen und nachtraeglich zu beklagen.
        raise HTTPException(
            status_code=409,
            detail=(
                "Der Konflikt ist noch nicht als offengelegt erfasst. Eine "
                "Kenntnisnahme ohne vorangehende Offenlegung ist kein "
                "gueltiger Zustand -- zuerst /disclose."
            ),
        )
    if int(getattr(conflict, "client_acknowledged", 0) or 0):
        raise HTTPException(
            status_code=409,
            detail=(
                "Die Kenntnisnahme ist bereits erfasst "
                f"({getattr(conflict, 'client_acknowledged_at', None)}). Der "
                "urspruengliche Zeitpunkt wird nicht ueberschrieben."
            ),
        )
    # C-867-01: Die Kenntnisnahme kann nicht vor der Offenlegung liegen.
    # Ohne lesbaren Offenlegungszeitpunkt ist der Zustand nicht belegbar ->
    # fail-closed (409), statt eine zeitlich unpruefbare Kenntnisnahme zu
    # protokollieren.
    disclosed_at = str(getattr(conflict, "disclosed_at", "") or "").strip()
    if not disclosed_at or parse_utc_timestamp(disclosed_at) is None:
        raise HTTPException(
            status_code=409,
            detail=(
                "Der Offenlegungszeitpunkt fehlt oder ist nicht lesbar. Eine "
                "Kenntnisnahme laesst sich zeitlich nicht gegen die Offenlegung "
                "pruefen und wird nicht erfasst."
            ),
        )
    # Ohne Angabe gilt die Serverzeit -- auch sie wird gegen die Untergrenzen
    # geprueft.
    acknowledged_at = _validated_event_timestamp(
        body.acknowledged_at or _now(), conflict=conflict, field_label="acknowledged_at",
        not_before=disclosed_at, not_before_label="Offenlegung",
    )
    conflict.client_acknowledged = 1
    conflict.client_acknowledged_at = acknowledged_at
    conflict.updated_at = _now()
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="conflict_of_interest_disclosures", record_id=conflict.id,
        action="UPDATE", field_name="client_acknowledged",
        old_value="0", new_value="1",
        mandate_id=mandate_id, client_id=mandate.client_id,
        ip_address=_extract_client_ip(request))
    db.commit()
    db.refresh(conflict)
    return _conflict_response(conflict, db, client_id=mandate.client_id)


@router.post("/mandates/{mandate_id}/conflicts/{conflict_id}/mitigate",
             response_model=ConflictDisclosureResponse)
def mitigate_conflict(
    mandate_id: str,
    conflict_id: str,
    body: ConflictMitigateRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor),
):
    """Die getroffene organisatorische Massnahme protokollieren.

    Anders als Offenlegung und Kenntnisnahme ist das KEIN einmaliger
    Zustandsuebergang: eine Massnahme kann praezisiert oder ersetzt werden.
    Der alte Wert bleibt deshalb im Audit-Log, nicht in der Zeile.
    """
    mandate, conflict = _get_conflict_or_404(mandate_id, conflict_id, db, current_user)
    if _advisory_log.conflict_text_view(db, conflict, client_id=mandate.client_id)["text_state"] == (
        _advisory_log.PROTOCOL_TEXT_TAMPERED
    ):
        raise HTTPException(status_code=409, detail={
            "reason_code": "ADVISORY_LOG_INTEGRITY_FAILED", "entry_kind": "conflict_disclosure",
            "entry_id": conflict.id,
            "message": "Die Prüfsumme dieses Interessenkonflikts passt nicht zu seinem Inhalt "
                       "(nach dem Speichern verändert oder beschädigt). Er wird nicht geändert.",
        })
    previous = getattr(conflict, "mitigation_action", None)
    conflict.mitigation_action = body.mitigation_action
    conflict.updated_at = _now()
    # L2d / N-938-01: ins Audit-Log nur Kategorien, nie ein Freitext. Ein
    # Altwert ausserhalb der Liste erscheint nur als Hinweis.
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="conflict_of_interest_disclosures", record_id=conflict.id,
        action="UPDATE", field_name="mitigation_action",
        old_value=_mitigation_audit_value(previous), new_value=conflict.mitigation_action,
        mandate_id=mandate_id, client_id=mandate.client_id,
        ip_address=_extract_client_ip(request))
    db.commit()
    db.refresh(conflict)
    return _conflict_response(conflict, db, client_id=mandate.client_id)


def _mitigation_audit_value(value):
    """Audit-Wert der Massnahme: Kategorie oder Hinweis, nie ein Freitext (L2d)."""
    if value is None or value in CONFLICT_MITIGATION_ACTIONS:
        return value
    return "geändert (früherer Wert ohne Kategorie, nicht protokolliert)"


@router.post("/mandates/{mandate_id}/conflicts/{conflict_id}/attach-document",
             response_model=ConflictDisclosureResponse)
def attach_conflict_document(
    mandate_id: str,
    conflict_id: str,
    body: ConflictAttachDocumentRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor),
):
    """Das Offenlegungsdokument nachtraeglich ablegen.

    Noetig, weil `/disclose` einmalig ist: wer die Offenlegung protokolliert,
    bevor das Dokument abgelegt war, bliebe sonst dauerhaft bei
    `evidence_incomplete` -- und mit einem Finalisierungs-Gate darauf waere
    das Mandat unaufloesbar blockiert. Genau die Falle, die dieser ganze
    Endpunkt-Satz vermeiden soll, nur eine Ebene tiefer.

    Ein BEREITS abgelegtes Dokument wird NICHT ersetzt: die Referenz ist Teil
    des Nachweises, und sie stillschweigend umzuhaengen wuerde ihn
    entwerten. Ein Austausch braucht eine eigene, bewusste Entscheidung --
    die es heute nicht gibt und die hier nicht nebenbei erfunden wird.
    """
    mandate, conflict = _get_conflict_or_404(mandate_id, conflict_id, db, current_user)
    existing = str(getattr(conflict, "document_id", "") or "").strip()
    if existing:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Es ist bereits ein Dokument abgelegt ({existing}). Eine "
                "bestehende Nachweis-Referenz wird nicht ersetzt."
            ),
        )
    conflict.document_id = body.document_id.strip()
    conflict.updated_at = _now()
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="conflict_of_interest_disclosures", record_id=conflict.id,
        action="UPDATE", field_name="document_id",
        old_value=None, new_value=conflict.document_id,
        mandate_id=mandate_id, client_id=mandate.client_id,
        ip_address=_extract_client_ip(request))
    db.commit()
    db.refresh(conflict)
    return _conflict_response(conflict, db, client_id=mandate.client_id)


# ── Products ───────────────────────────────────────────────────────────────────

_SFDR_VALID_CLASSES = frozenset({"6", "8", "9"})


@products_router.get("", response_model=list[ProductResponse])
def list_products(
    asset_class: str = None,
    sfdr_class: str | None = Query(
        default=None,
        description=(
            "SFDR-Klassifizierung (Sustainable Finance Disclosure Regulation). "
            "Erlaubte Werte: '6' (Standard, keine ESG-Werbung), "
            "'8' (ESG-Werbung mit nachhaltigen Merkmalen), "
            "'9' (Nachhaltigkeits-Ziel als Anlage-Ziel). "
            "Sprint U-95 (2026-06-05)."
        ),
    ),
    esg_rating: str | None = Query(
        default=None,
        description=(
            "ESG-Rating-Filter (case-insensitive exact match). "
            "Sprint U-95 (2026-06-05)."
        ),
    ),
    q: str | None = Query(
        default=None,
        description=(
            "Freitext-Suche ueber Produktname/Anbieter/ISIN/Symbol "
            "(case-insensitive, Substring). Fondsuniversum (2026-08-05)."
        ),
    ),
    include_inactive: bool = Query(
        default=False,
        description=(
            "Auch deaktivierte Fonds liefern (is_active=0), damit sie sich wieder "
            "aktivieren lassen. Nur fuer die Administration (sonst 403). K-46."
        ),
    ),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_product_catalog_reader)
):
    """Sprint U-95 (2026-06-05): ESG/SFDR-Filter ergaenzt.
    Fondsuniversum (2026-08-05): Freitext-Suche (q) + Tenant-Scoping ergaenzt
    -- zeigt den globalen Katalog PLUS die eigenen, privat erfassten Fonds
    des aufrufenden Users' Tenants (nie die eines anderen Tenants).

    Berater kann nach SFDR-Klassifizierung (Art. 6/8/9) und ESG-Rating
    filtern um Anlageprodukte zu finden die zu den ESG-Preferences des
    Kunden passen. Filter sind additiv (AND-Verknuepfung).
    """
    if include_inactive:
        # K-46: gleiche Rollenpruefung wie das Wiederaktivieren (PUT /products/{id}).
        require_admin(current_user)
    query = _active_products_query(
        db, tenant_id=_resolve_tenant_id_for_user(current_user), include_inactive=include_inactive,
    )
    if asset_class:
        query = query.filter(Product.asset_class == asset_class)
    if sfdr_class is not None:
        normalized = str(sfdr_class).strip()
        if normalized not in _SFDR_VALID_CLASSES:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"sfdr_class muss einer von {sorted(_SFDR_VALID_CLASSES)} sein, "
                    f"erhalten: {sfdr_class!r}"
                ),
            )
        query = query.filter(Product.sfdr_class == normalized)
    if esg_rating is not None:
        normalized_rating = str(esg_rating).strip()
        if not normalized_rating:
            raise HTTPException(
                status_code=422,
                detail="esg_rating darf nicht leer sein.",
            )
        # Case-insensitive Match (ESG-Ratings haben Schreibweise-Varianten wie 'AAA'/'aaa')
        query = query.filter(Product.esg_rating.ilike(normalized_rating))
    if q is not None:
        needle = str(q).strip()
        if needle:
            pattern = f"%{needle}%"
            query = query.filter(or_(
                Product.product_name.ilike(pattern),
                Product.provider.ilike(pattern),
                Product.isin.ilike(pattern),
                Product.symbol.ilike(pattern),
            ))
    return query.order_by(Product.asset_class, Product.product_name).all()


@products_router.post("", response_model=ProductResponse, status_code=201)
def create_product(
    body: ProductCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_product_data_manager)
):
    """Fondsuniversum (2026-08-05, User-Direktive): manuell erfasste Fonds
    (kotiert MIT isin/symbol, oder nicht-kotiert OHNE -- beide Felder sind
    bereits optional auf Product) werden serverseitig dem Tenant des
    erfassenden Admins zugeordnet -- NIE aus dem Client-Payload uebernommen
    (ProductCreate hat gar kein tenant_id-Feld), sonst waere ein Tenant-
    Spoofing moeglich (Firma A koennte sich als Firma B ausgeben). So kann
    jedes Assetmanagement seine eigenen Fonds erfassen, ohne dass sie fuer
    andere Tenants sichtbar werden (siehe _active_products_query).

    D1-6 (H-328 P1-6): products.isin ist je Tenant eindeutig
    (ux_products_tenant_isin_active), nie global -- zwei Firmen fuehren
    dieselbe Anteilsklasse unabhaengig, und die Antwort verraet nie, ob eine
    andere Firma die ISIN fuehrt. Geprueft wird der sichtbare Bereich: eigene
    Produkte und gemeinsamer Katalog (sonst waere die ISIN in der eigenen
    Liste doppelt). Ohne Vorab-Check kaeme bei einer Kollision ein rohes 500."""
    if body.isin:
        conflict = _visible_isin_conflict(db, _resolve_tenant_id_for_user(current_user), body.isin)
        if conflict is not None:
            raise HTTPException(
                status_code=409,
                detail=f"ISIN {body.isin} ist bereits einem Fonds zugeordnet.",
            )
    if _internal_product_id_taken(db, _resolve_tenant_id_for_user(current_user), body.internal_product_id):
        raise HTTPException(
            status_code=409,
            detail=f"Interne Produkt-ID {body.internal_product_id} ist in Ihrer Verwaltung bereits vergeben.",
        )
    now = _now()
    product_fields = body.model_dump(exclude={
        "suitability_profile_from", "suitability_profile_to",
        "suitability_service_modes", "suitability_prohibited",
        "suitability_requires_appropriateness", "suitability_requires_override",
        "suitability_max_position_bps",
    })
    product = Product(
        id=new_uuid(), is_active=1,
        # Ersatzpruefung H-222 P2: kein stilles Ausweichen auf 'main' im Mehrmandanten-Betrieb.
        tenant_id=require_tenant_for_new_record(current_user, "Ein Produkt"),
        created_at=now, updated_at=now,
        **_product_master_data_columns(product_fields)
    )
    db.add(product)
    db.flush()
    # CERT-PRODUCT-ELIGIBILITY-001 (2026-10-09): ohne diese Zeile waere das
    # frisch erfasste Produkt fuer generate_recommendation_run() sofort
    # `indeterminate` und nie waehlbar -- siehe ProductCreate-Docstring in
    # schemas/review.py und services/product_eligibility.py.
    from services.product_eligibility import author_tenant_product_rule
    author_tenant_product_rule(
        db,
        product=product,
        created_by_user_id=current_user.id,
        jurisdiction=_product_rule_jurisdiction(product),
        profile_from=body.suitability_profile_from,
        profile_to=body.suitability_profile_to,
        service_modes=[] if body.suitability_prohibited else list(body.suitability_service_modes),
        max_position_bps=body.suitability_max_position_bps,
        requires_appropriateness=body.suitability_requires_appropriateness,
        requires_override=body.suitability_requires_override,
        now=now,
    )
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="products", record_id=product.id, action="CREATE")
    db.commit()
    db.refresh(product)
    return product


def _product_rule_jurisdiction(product: Product) -> str:
    """Jurisdiktion der Eignungsregel eines Tenant-Produkts (NULL = CH,
    Altsemantik); eine Stelle fuer Erfassen, Import und Re-Import."""
    return product.jurisdiction or "CH"


def _lock_product_for_change(db: Session, product: Product) -> None:
    """Codex H-291 3.1: Produktdaten-Aenderung und Freigabe der Eignungsregel
    desselben Produkts laufen nacheinander, nie verschraenkt. PostgreSQL:
    Zeilensperre auf dem Produkt bis zum Commit (frisch gelesen). SQLite:
    Schreibsperre der Datenbank ab hier (ein Schreibbefehl ohne Wirkung), dann
    frisch lesen -- ab dann kann keine andere Verbindung committen.

    Codex H-297b F5 (PostgreSQL): zusaetzlich die exklusive Advisory-Sperre des
    Produkts; Kanaele halten sie geteilt (recommendation_release_gate.
    _assert_product_data_release). Eine Aenderung wartet auf laufende Kanaele,
    ein Kanal auf eine laufende Aenderung -- auch bei Plattformprodukten, deren
    Zeile eine Tenant-Sitzung unter RLS nicht sperren kann."""
    if db.get_bind().dialect.name == "sqlite":
        db.execute(text("UPDATE products SET updated_at = updated_at WHERE id = :id"), {"id": product.id})
        db.refresh(product)
    else:
        db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                   {"key": f"{PRODUCT_DATA_LOCK_PREFIX}{product.id}"})
        db.query(Product).filter(Product.id == product.id).with_for_update().populate_existing().first()


def _require_product_reapproval(
    db: Session, product: Product, before: dict, current_user: User, now: str, *,
    skip_jurisdiction: str | None = None,
) -> list[str]:
    """Codex H-291 3.1 (#1072 x #1073): wesentlich geaenderte Produktdaten
    wirken erst nach erneuter Vier-Augen-Freigabe. Vergleicht die
    wesentlichen Felder mit ``before``; bei einer Aenderung:

    1. jede freigegebene Regel des Produkts wird ausgesetzt -- ab sofort sperren
       Empfehlung, Finalisierung, PDF, Signatur und Handoff typisiert
       (PRODUCT_DATA_REAPPROVAL_REQUIRED);
    2. je betroffene Jurisdiktion entsteht ein neuer Entwurf der aendernden
       Person (offene Entwuerfe anderer werden zurueckgezogen): die Freigabe
       muss eine andere Person geben (Vier Augen gegen den Autor).

    ``skip_jurisdiction``: dort legt der Aufrufer (Import) den Entwurf selbst an.
    Gibt die geaenderten wesentlichen Felder zurueck (leer = nichts zu tun)."""
    changes = material_product_changes(before, product)
    if not changes:
        return []
    suspended_rules = suspend_rules_for_material_change(db, product, now=now, changed_by=current_user.id)
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="products", record_id=product.id, action="UPDATE",
        field_name="product_data_version", old_value=str(product.product_data_version - 1),
        new_value=(f"{product.product_data_version};pending_review;material_fields={','.join(changes)}"))
    for rule in suspended_rules:
        log(db, user_id=current_user.id, user_name=current_user.full_name,
            table_name="product_eligibility_rules", record_id=rule.id, action="UPDATE",
            field_name="valid_to", old_value=None,
            new_value=(f"suspended;reason=material_product_change;product={product.id};"
                       f"material_fields={','.join(changes)};valid_to={rule.valid_to}"))
    db.flush()
    for jurisdiction in reapproval_jurisdictions(db, product):
        if jurisdiction == skip_jurisdiction:
            continue
        draft, retired_ids = reauthor_tenant_product_rule_on_import(
            db, product=product, jurisdiction=jurisdiction, created_by_user_id=current_user.id,
            row={}, explicit_fields=set(), now=now, force_reapproval=True,
        )
        _log_reapproval_draft(db, product, current_user, draft, retired_ids, changes)
        db.flush()
    return changes


def _log_reapproval_draft(db: Session, product: Product, current_user: User, draft, retired_ids, changes) -> None:
    for retired_id in retired_ids:
        log(db, user_id=current_user.id, user_name=current_user.full_name,
            table_name="product_eligibility_rules", record_id=retired_id, action="UPDATE",
            field_name="status", old_value="draft",
            new_value=f"retired;reason=material_product_change;product={product.id}")
    if draft is not None:
        log(db, user_id=current_user.id, user_name=current_user.full_name,
            table_name="product_eligibility_rules", record_id=draft.id, action="CREATE",
            new_value=(f"draft;reason=material_product_change;product={product.id};"
                       f"supersedes={draft.supersedes_id or ''};material_fields={','.join(changes)}"))


PRODUCT_REAPPROVAL_NOTE = (
    "Wesentliche Produktdaten geändert ({fields}): Das Produkt ist bis zur erneuten Vier-Augen-Freigabe "
    "für Empfehlung, Finalisierung, PDF, Signatur und Handoff gesperrt (Entwurf offen)."
)


# AUDIT-2026-11 P1 (PO-6): Ja/Nein-Stammdaten liegen als 0/1-Integer in der
# DB (gleiches Muster wie is_active). Ein Python-bool direkt an eine
# INTEGER-Spalte zu binden funktioniert unter SQLite, nicht aber unter
# Postgres -- deshalb hier an EINER Stelle fuer Erfassen, Import und
# Bearbeiten umgewandelt.
_PRODUCT_FLAG_FIELDS = ("is_hedged", "is_house_product", "has_gating")


def _visible_isin_conflict(db: Session, tenant_id, isin: str):
    """D1-6 (H-328 P1-6): aktives Produkt mit dieser ISIN im sichtbaren
    Bereich (eigener Tenant und gemeinsamer Katalog) oder None. Fremde
    Tenants werden nie geprueft (je Tenant eindeutig, neutrale Meldung)."""
    scope = Product.tenant_id.is_(None) if tenant_id is None else or_(
        Product.tenant_id == tenant_id, Product.tenant_id.is_(None))
    return db.query(Product).filter(Product.isin == isin, Product.deleted_at.is_(None), scope).first()


def _internal_product_id_taken(
    db: Session, tenant_id, internal_product_id, *, exclude_product_id: str | None = None,
) -> bool:
    """Owner-Anforderung P1: interne Produkt-ID eindeutig je Tenant (aktive
    Zeilen). Nur der eigene Tenant wird geprueft -- die Antwort verraet nie,
    ob ein fremder Tenant dieselbe ID fuehrt (vgl. FU-F7)."""
    if not internal_product_id:
        return False
    query = db.query(Product.id).filter(
        Product.internal_product_id == internal_product_id,
        Product.deleted_at.is_(None),
        Product.tenant_id.is_(None) if tenant_id is None else Product.tenant_id == tenant_id,
    )
    if exclude_product_id is not None:
        query = query.filter(Product.id != exclude_product_id)
    return query.first() is not None


def _product_master_data_columns(fields: dict) -> dict:
    converted = dict(fields)
    for field in _PRODUCT_FLAG_FIELDS:
        if field in converted and converted[field] is not None:
            converted[field] = 1 if converted[field] else 0
    return converted


_PRODUCT_IMPORT_CSV_FIELDS = (
    "product_name", "provider", "product_type", "asset_class", "sub_asset_class",
    "currency", "isin", "symbol", "ter_bps", "sfdr_class", "esg_rating", "liquidity_tier",
    # CERT-PRODUCT-ELIGIBILITY-001 (2026-10-09): ohne diese Spalten wuerde
    # _normalize_csv_import_row() sie stillschweigend verwerfen und jede
    # Zeile wuerde an ProductCreate's Pflichtfeldern scheitern (siehe
    # create_product()-Docstring in schemas/review.py).
    "suitability_profile_from", "suitability_profile_to", "suitability_service_modes",
    "suitability_prohibited", "suitability_requires_appropriateness",
    "suitability_requires_override", "suitability_max_position_bps",
    # ESG-PREMIUM-CRITERIA-001 (2026-10-14): Daten fuer die ESG-Policy-
    # Kriterien (best_in_class: esg_score_x10; net_zero: climate_benchmark)
    # und die Themen-Zuordnung (theme_tags, Semikolon-getrennt). Am Ende
    # angehaengt, damit bestehende Dateien spaltengleich bleiben.
    "esg_score_x10", "climate_benchmark", "theme_tags",
    # AUDIT-2026-11 P1 (PO-6, L1): Produkt-Stammdaten und Retrozession. Am
    # Ende angehaengt, damit bestehende Dateien spaltengleich bleiben.
    # Leere Zellen = nicht erfasst (beim Re-Import: unveraendert).
    "domicile", "is_hedged", "hedge_currency", "ter_source", "ter_as_of",
    "retrocession_bps", "retrocession_source", "is_house_product",
    "distribution_policy", "valor", "minimum_investment_minor_units",
    # Owner-Anforderung P1: eigene Fonds, Bewertung, Liquiditaetsrhythmus.
    "listing_status", "internal_product_id", "price_source", "nav_frequency", "nav_as_of",
    "redemption_period_days", "notice_period_days", "has_gating", "gating_terms",
    # H-314 W4-1 / H-322 P1-3: erfasstes Aktien-Beta mit Quelle und Stichtag
    # (Faktorschock H5, CHF-Ereignisse). Am Ende angehaengt. H-332: das Beta
    # nur dezimal (1.30; 1 = 1.00), Import und Export (core.product_beta).
    "equity_beta", "beta_source", "beta_as_of",
)
_PRODUCT_IMPORT_SUITABILITY_FIELDS = (
    "suitability_profile_from", "suitability_profile_to", "suitability_service_modes",
    "suitability_prohibited", "suitability_requires_appropriateness",
    "suitability_requires_override", "suitability_max_position_bps",
)
_PRODUCT_IMPORT_MAX_ROWS = 1000
_PRODUCT_IMPORT_MAX_FILE_BYTES = 2 * 1024 * 1024


_format_validation_error = format_validation_error_de  # H285-12: deutsche Feldmeldungen
_IMPORT_FORMAT_ERRORS_KEY = "__format_errors__"


def _unknown_csv_columns_detail(fieldnames) -> str | None:
    """H285-12: eine unbekannte Spalte (z. B. «TER» statt ``ter_bps``) wurde
    still verworfen -- die Werte fehlten dann ohne Hinweis. Jetzt wird die
    Datei abgelehnt und die Spalte genannt (auch ``tenant_id``: nie uebernommen)."""
    unknown = [str(name).strip() for name in fieldnames
               if name is not None and str(name).strip() and str(name).strip().lower() not in _PRODUCT_IMPORT_CSV_FIELDS]
    if not unknown:
        return None
    hints = []
    for name in unknown:
        close = difflib.get_close_matches(name.lower(), _PRODUCT_IMPORT_CSV_FIELDS, n=1, cutoff=0.6) or [
            field for field in _PRODUCT_IMPORT_CSV_FIELDS if name.lower() in field.split("_")][:1]
        hints.append(f"«{name}»" + (f" (gemeint ist vermutlich «{close[0]}»)" if close else ""))
    return ("Die CSV-Datei enthält unbekannte Spalten: " + ", ".join(hints) + ". Es wurde nichts importiert. "
            "Bitte die Spaltennamen der Vorlage verwenden: " + ", ".join(_PRODUCT_IMPORT_CSV_FIELDS) + ".")


def _canonical_sub_asset_classes(db: Session) -> dict[str, dict[str, str]]:
    """H285-12: zulaessige Anlagebausteine je Anlageklasse -- die aktiven
    Strategiebausteine der aktuellen Hauspolitik (ohne Hauspolitik: die der
    Referenzvorlage). ``{norm(Anlageklasse): {norm(Baustein): Baustein}}``."""
    policy = db.query(OptimizerPolicy).filter(OptimizerPolicy.is_current == 1).first()
    pairs = [(b.asset_class, b.sub_asset_class) for b in db.query(BuildingBlock).filter(
        BuildingBlock.policy_id == policy.id, BuildingBlock.is_active == 1).all()] if policy is not None else []
    if not pairs:
        pairs = [(asset, sub) for asset, sub, _cap in _reference_template_values()[1]]
    allowed: dict[str, dict[str, str]] = {}
    for asset, sub in pairs:
        if asset and sub:
            allowed.setdefault(_norm_text(asset).casefold(), {})[_norm_text(sub).casefold()] = str(sub)
    return allowed


def _import_row_key(raw: dict) -> tuple[str, str] | None:
    """Abgleichsschluessel einer Importzeile -- dieselbe Reihenfolge wie der Upsert."""
    for label, field in (("ISIN", "isin"), ("Symbol", "symbol"), ("interne Produkt-ID", "internal_product_id"),
                         ("Produktname", "product_name")):
        value = str(raw.get(field) or "").strip()
        if value:
            return label, value.upper() if field == "isin" else value
    return None


def _duplicate_import_rows(rows: list[dict]) -> dict[int, str]:
    """H285-12: derselbe Schluessel mehrfach in einer Datei -- bisher ueberschrieb
    die spaetere Zeile die fruehere still. Jetzt sind alle betroffenen Zeilen Fehler."""
    seen: dict[tuple[str, str], list[int]] = {}
    for idx, raw in enumerate(rows, start=1):
        key = _import_row_key(raw)
        if key is not None:
            seen.setdefault(key, []).append(idx)
    return {idx: f"{label} {value} kommt in der Datei mehrfach vor (Zeilen {', '.join(map(str, lines))}). "
                 "Jedes Produkt darf nur einmal enthalten sein."
            for (label, value), lines in seen.items() if len(lines) > 1 for idx in lines}


_IMPORT_IDENTIFIER_LABELS = {"isin": "ISIN", "symbol": "Symbol", "internal_product_id": "interne Produkt-ID",
                             "product_name": "Produktname ohne ISIN und Symbol"}


def _import_lookup_key(payload: dict) -> tuple[str, str]:
    """Schluessel, mit dem der Upsert sein Ziel sucht (eine Kennung, feste Reihenfolge)."""
    for field in ("isin", "symbol", "internal_product_id"):
        if payload.get(field):
            return field, str(payload[field])
    return "product_name", str(payload.get("product_name") or "")


def _import_identifiers(payload: dict) -> set[tuple[str, str]]:
    """Alle Kennungen, unter denen das Ziel dieser Zeile NACH dem Schreiben
    auffindbar ist (der Name nur fuer Produkte ohne ISIN und Symbol)."""
    found = {(field, str(payload[field])) for field in ("isin", "symbol", "internal_product_id") if payload.get(field)}
    if not payload.get("isin") and not payload.get("symbol") and payload.get("product_name"):
        found.add(("product_name", str(payload["product_name"])))
    return found


def _import_target(db: Session, tenant_id, payload: dict) -> Product | None:
    """Bestehendes Ziel einer Importzeile im Katalog der Firma (sonst None =
    Neuanlage). Strikt tenant-gescoped; wird fuer ALLE Zeilen bestimmt, bevor
    irgendetwas geschrieben wird (Codex H-287, B8)."""
    field, value = _import_lookup_key(payload)
    query = db.query(Product).filter(Product.tenant_id == tenant_id, Product.deleted_at.is_(None))
    if field == "product_name":
        # 2026-08-05 (Live-Smoketest-Fund): ein nicht-kotierter Fonds hat weder
        # ISIN noch Symbol -- Abgleich ueber den Namen, bewusst nur gegen
        # ebenfalls nicht-kotierte Zeilen desselben Tenants.
        query = query.filter(Product.product_name == value, Product.isin.is_(None), Product.symbol.is_(None))
    else:
        query = query.filter(getattr(Product, field) == value)
    return query.order_by(Product.created_at, Product.id).first()


def _import_target_collisions(resolved: dict[int, tuple[dict, str | None]]) -> dict[int, str]:
    """Codex H-287 (B8): verschiedene Kennungen duerfen denselben
    Katalogdatensatz nicht zweimal treffen (z. B. Zeile 1 mit ISIN + Symbol,
    Zeile 2 nur mit demselben Symbol).

    ``resolved``: Zeile -> (geprueftes Payload, ID des bestehenden Ziels oder
    None). Zwei Zeilen kollidieren, wenn sie dasselbe bestehende Ziel haben
    oder wenn der Suchschluessel der einen eine Kennung ist, die die andere
    auf ihr Ziel schreibt. Die Regel haengt nicht von der Zeilenreihenfolge ab;
    ALLE beteiligten Zeilen werden abgelehnt."""
    groups: dict[tuple[str, str], set[int]] = {}
    keys: dict[int, tuple[str, str]] = {}
    for idx, (payload, target_id) in resolved.items():
        keys[idx] = _import_lookup_key(payload)
        if target_id is not None:
            groups.setdefault(("target", target_id), set()).add(idx)
        for identifier in _import_identifiers(payload) | {keys[idx]}:
            groups.setdefault(identifier, set()).add(idx)
    partners: dict[int, set[int]] = {}
    reasons: dict[int, tuple[str, str]] = {}
    for group_key, members in groups.items():
        if len(members) < 2:
            continue
        # Eine gemeinsame Kennung zaehlt nur, wenn sie fuer mindestens eine
        # der Zeilen der Suchschluessel ist (zwei Anteilsklassen mit gleichem
        # Symbol und verschiedener ISIN bleiben zwei Produkte).
        if group_key[0] != "target" and not any(keys[idx] == group_key for idx in members):
            continue
        for idx in members:
            partners.setdefault(idx, set()).update(members)
            reasons.setdefault(idx, group_key)
    messages: dict[int, str] = {}
    for idx, rows in partners.items():
        kind, value = reasons[idx]
        what = ("denselben bestehenden Katalogeintrag" if kind == "target"
                else f"dasselbe Produkt ({_IMPORT_IDENTIFIER_LABELS[kind]}: {value})")
        messages[idx] = (f"Die Zeilen {', '.join(map(str, sorted(rows)))} treffen {what}. Jedes Produkt darf in der "
                         "Datei nur einmal enthalten sein; keine dieser Zeilen wurde übernommen.")
    return messages


# Codex H-287 (#1072 x #1073): Stammdaten, deren Aenderung an einem
# bestehenden Produkt KEINE erneute Freigabe braucht (Bezeichnung, Herkunft und
# Stichtag eines Belegs, interne Ordnungsnummern). Jedes andere geaenderte
# Stammdatenfeld gilt als wesentliche Produktaenderung.
# Codex H-291 3.1: eine Quelle (services.product_eligibility), auch fuer
# Bearbeiten und Referenzdaten-Uebernahme.
_IMPORT_NON_MATERIAL_FIELDS = PRODUCT_DATA_NON_MATERIAL_FIELDS


def _import_material_changes(existing: Product, columns: dict, explicit_fields: set[str]) -> list[str]:
    return sorted(
        field for field, value in columns.items()
        if field in explicit_fields and value is not None and field not in _IMPORT_NON_MATERIAL_FIELDS
        and getattr(existing, field, None) != value
    )


def _normalize_csv_import_row(raw: dict) -> dict:
    """CSV-Header werden case-insensitiv auf die ProductCreate-Feldnamen
    gemappt. Unbekannte Spalten lehnt import_products_csv() vorab ab
    (H285-12); hier werden sie weiterhin nie uebernommen (z.B. ein
    Spoofing-Versuch per 'tenant_id'-Spalte) -- dieselbe
    Anti-Spoofing-Logik wie bei ProductCreate (siehe create_product),
    nur eine Ebene frueher. Leere Zellen werden zu None (sonst wuerde
    z.B. ein leeres ter_bps-Feld als leerer String statt als 'nicht
    angegeben' interpretiert)."""
    normalized: dict = {}
    for key, value in raw.items():
        if key is None:
            continue
        field = str(key).strip().lower()
        if field not in _PRODUCT_IMPORT_CSV_FIELDS:
            continue
        if isinstance(value, str):
            value = _csv_unescape_cell(value.strip())
        if field == "suitability_service_modes" and isinstance(value, str) and value:
            # CSV-Zelle kann nur eine Liste nicht direkt abbilden -- Semikolon
            # ODER Komma als Trenner zulassen (Komma ist bereits das
            # Spalten-Trennzeichen bei Standard-CSV, daher Semikolon
            # empfohlen; Komma wird fuer Semikolon-delimitierte Dateien --
            # siehe import_products_csv() -- trotzdem unterstuetzt).
            value = [part.strip() for part in value.replace(";", ",").split(",") if part.strip()]
        normalized[field] = value if value else None
    format_errors = normalize_csv_import_formats(normalized)  # H285-12: 31.10.2026, 0.20%
    if format_errors:
        normalized[_IMPORT_FORMAT_ERRORS_KEY] = format_errors
    return normalized


def _import_products(rows: list[dict], db: Session, current_user: User, *, dry_run: bool = False,
                     all_or_nothing: bool = False) -> ProductImportResponse:
    """Gemeinsame Import-Logik fuer CSV- und JSON-Bulk-Import (Fondsuniversum,
    2026-08-05, User-Direktive: "Schnittstelle machen ... damit jedes
    Assetmanagement seine eigene Fonds der Software fuettern kann").

    - tenant_id wird IMMER serverseitig aus current_user gestempelt (siehe
      create_product) -- nie aus der Zeile uebernommen.
    - Upsert-Verhalten: hat eine Zeile eine ISIN (oder ersatzweise ein
      Symbol) und existiert bereits ein Produkt MIT DERSELBEN tenant_id UND
      ISIN/Symbol, wird es aktualisiert statt dupliziert -- ein Asset
      Manager kann seinen Fondskatalog also monatlich neu hochladen, ohne
      dass sich die Liste jedes Mal verdoppelt. Fehlen BEIDE (nicht-kotierter
      Fonds), wird ersatzweise auf den Produktnamen abgeglichen (nur gegen
      andere ebenfalls-nicht-kotierte Zeilen desselben Tenants) -- sonst
      wuerde ausgerechnet die Fondsklasse, fuer die dieser Import gebaut
      wurde, bei jedem Re-Upload dupliziert. Der Abgleich ist in jedem Fall
      strikt tenant-gescoped, sodass ein Re-Upload NIE ein Produkt eines
      anderen Tenants ueberschreiben kann (identisch zur Isolationsgarantie
      von _active_products_query).
    - Eine fehlerhafte Zeile bricht den gesamten Import NICHT ab (partial
      success) -- die Fehlermeldung landet stattdessen im Item-Report,
      damit ein Asset Manager mit 300 Fonds nicht wegen einer einzigen
      Tippfehler-Zeile neu anfangen muss.
    - H285-09/12: ``dry_run`` prueft alle Zeilen und speichert nichts;
      ``all_or_nothing`` speichert nur, wenn keine Zeile fehlerhaft ist.
      Jede Zeile wird vollstaendig geprueft (Waehrung nach ISO 4217,
      Anlagebaustein aus den Strategiebausteinen, Schluessel nur einmal je
      Datei), bevor etwas geschrieben wird.
    """
    # CERT-PRODUCT-ELIGIBILITY-001 (2026-10-09): siehe create_product();
    # R7/F3: reauthor_tenant_product_rule_on_import fuer den Upsert-Pfad (Modulebene).
    from services.product_eligibility import author_tenant_product_rule

    # Ersatzpruefung H-222 P2: kein stilles Ausweichen auf 'main' im Mehrmandanten-Betrieb.
    tenant_id = require_tenant_for_new_record(current_user, "Ein Produktimport")
    now = _now()
    items: list[ProductImportResultItem] = []
    created = 0
    updated = 0
    duplicates = _duplicate_import_rows(rows)
    sub_classes = _canonical_sub_asset_classes(db)
    failed_items: dict[int, ProductImportResultItem] = {}
    prepared: dict[int, tuple] = {}
    for idx, raw in enumerate(rows, start=1):
        raw = dict(raw)
        name_hint = str(raw.get("product_name") or "").strip() or None
        row_errors = list(raw.pop(_IMPORT_FORMAT_ERRORS_KEY, None) or [])
        body = None
        try:
            body = ProductCreate(**raw)
        except ValidationError as exc:
            row_errors.append(_format_validation_error(exc))
        sub_name = str(raw.get("sub_asset_class") or "").strip()
        if sub_name:
            allowed = sub_classes.get(_norm_text(raw.get("asset_class") or "").casefold(), {})
            canonical = allowed.get(_norm_text(sub_name).casefold())
            if canonical is None and allowed:
                row_errors.append(
                    f"sub_asset_class: «{sub_name}» ist kein Anlagebaustein der Anlageklasse "
                    f"{raw.get('asset_class')}. Erlaubt: " + ", ".join(sorted(allowed.values())) + ".")
            elif canonical is None and body is not None:
                row_errors.append(f"sub_asset_class: «{sub_name}» ist kein bekannter Anlagebaustein.")
        if idx in duplicates:
            row_errors.append(duplicates[idx])
        if row_errors or body is None:
            failed_items[idx] = ProductImportResultItem(
                row=idx, status="failed", product_name=name_hint, error="; ".join(row_errors),
            )
            continue
        payload = body.model_dump()
        if sub_name:
            payload["sub_asset_class"] = canonical  # kanonische Schreibweise des Bausteins
        suitability = {k: payload.pop(k) for k in _PRODUCT_IMPORT_SUITABILITY_FIELDS}
        # Codex H-287 (B8): stabiles Ziel je Zeile VOR dem ersten Schreiben.
        prepared[idx] = (body, payload, suitability, name_hint, _import_target(db, tenant_id, payload))
    collisions = _import_target_collisions({
        idx: (entry[1], entry[4].id if entry[4] is not None else None) for idx, entry in prepared.items()})
    for idx, message in collisions.items():
        failed_items[idx] = ProductImportResultItem(
            row=idx, status="failed", product_name=prepared.pop(idx)[3], error=message)

    def _apply_row(idx: int, body, payload: dict, suitability: dict, name_hint, existing) -> ProductImportResultItem:
        if existing is not None:
            # Codex H-291 3.1: gesperrt und frisch gelesen (keine verschraenkte Freigabe).
            _lock_product_for_change(db, existing)
            # AUDIT-FIX Fondsuniversum R7/F3 (2026-11): nur explizit gelieferte,
            # nicht leere Felder ueberschreiben. Vorher setzte der Upsert JEDES
            # Feld aus model_dump() -- auch nicht gelieferte (None) --, und ein
            # Re-Upload loeschte gepflegte Exposures, Liquiditaet, Rating usw.
            # Leere Importfelder bedeuten "unveraendert".
            if payload.get("internal_product_id") and _internal_product_id_taken(
                db, tenant_id, payload["internal_product_id"], exclude_product_id=existing.id,
            ):
                return ProductImportResultItem(
                    row=idx, status="failed", product_name=name_hint,
                    error=f"Interne Produkt-ID {payload['internal_product_id']} ist bereits vergeben.",
                )
            merged_errors = _merged_master_data_errors(existing, {
                field: value for field, value in payload.items()
                if field in body.model_fields_set and value is not None
            })
            if merged_errors:
                return ProductImportResultItem(
                    row=idx, status="failed", product_name=name_hint,
                    error="; ".join(merged_errors),
                )
            columns = _product_master_data_columns(payload)
            # Codex H-287 (#1072 x #1073): eine wesentliche Stammdatenaenderung
            # an einem bestehenden Produkt verlangt eine erneute
            # Vier-Augen-Freigabe -- auch im Teilimport und auch, wenn die
            # Eignungsfelder selbst gleich bleiben.
            # Codex H-291 3.1: und sie wirkt nicht vorher -- die freigegebene
            # Regel ist ab dieser Zeile ausgesetzt (_require_product_reapproval).
            material_changes = _import_material_changes(existing, columns, set(body.model_fields_set))
            before = material_product_view(existing)
            for field, value in columns.items():
                if field in body.model_fields_set and value is not None:
                    setattr(existing, field, value)
            existing.updated_at = now
            primary_jurisdiction = _product_rule_jurisdiction(existing)
            if material_changes:
                _require_product_reapproval(db, existing, before, current_user, now,
                                            skip_jurisdiction=primary_jurisdiction)
            eligibility_draft, retired_draft_ids = reauthor_tenant_product_rule_on_import(
                db, product=existing, jurisdiction=primary_jurisdiction,
                created_by_user_id=current_user.id,
                row={**payload, **suitability}, explicit_fields=set(body.model_fields_set), now=now,
                force_reapproval=bool(material_changes),
            )
            # N-855-4: Zurueckziehen und neuer Entwurf je eigener Audit-Eintrag.
            for retired_id in retired_draft_ids:
                log(db, user_id=current_user.id, user_name=current_user.full_name,
                    table_name="product_eligibility_rules", record_id=retired_id, action="UPDATE",
                    field_name="status", old_value="draft",
                    new_value=f"retired;reason=reimport_superseded_draft;product={existing.id}")
            if eligibility_draft is not None:
                log(db, user_id=current_user.id, user_name=current_user.full_name,
                    table_name="product_eligibility_rules", record_id=eligibility_draft.id, action="CREATE",
                    new_value=(f"draft;reason=reimport_eligibility_change;product={existing.id};"
                               f"supersedes={eligibility_draft.supersedes_id or ''}"
                               + (f";material_fields={','.join(material_changes)}" if material_changes else "")))
            note = ("Geaenderte Eignung als Entwurf angelegt; die bisherige Regel gilt bis zur "
                    "Vier-Augen-Freigabe weiter." if eligibility_draft is not None else None)
            if material_changes:
                note = PRODUCT_REAPPROVAL_NOTE.format(fields=", ".join(material_changes))
            return ProductImportResultItem(
                row=idx, status="updated", product_id=existing.id, product_name=existing.product_name,
                eligibility_note=note,
            )
        else:
            # D1-6 (H-328 P1-6): products.isin ist je Tenant eindeutig
            # (ux_products_tenant_isin_active, siehe create_product). Geprueft
            # wird nur der sichtbare Bereich (eigene Produkte, gemeinsamer
            # Katalog) -- nie fremde Firmen. Ohne den Check braeche der INSERT
            # mit einem IntegrityError den ganzen Import ab statt nur diese
            # Zeile als Fehler zu melden.
            if _internal_product_id_taken(db, tenant_id, payload.get("internal_product_id")):
                return ProductImportResultItem(
                    row=idx, status="failed", product_name=name_hint,
                    error=f"Interne Produkt-ID {payload['internal_product_id']} ist bereits vergeben.",
                )
            if payload.get("isin"):
                global_conflict = _visible_isin_conflict(db, tenant_id, payload["isin"])
                if global_conflict is not None:
                    return ProductImportResultItem(
                        row=idx, status="failed", product_name=name_hint,
                        error=f"ISIN {payload['isin']} ist bereits einem Fonds zugeordnet.",
                    )
            product = Product(
                id=new_uuid(), is_active=1, tenant_id=tenant_id,
                created_at=now, updated_at=now, **_product_master_data_columns(payload),
            )
            db.add(product)
            db.flush()
            # CERT-PRODUCT-ELIGIBILITY-001 (2026-10-09): siehe create_product()
            author_tenant_product_rule(
                db,
                product=product,
                created_by_user_id=current_user.id,
                jurisdiction=_product_rule_jurisdiction(product),
                profile_from=suitability["suitability_profile_from"],
                profile_to=suitability["suitability_profile_to"],
                service_modes=(
                    [] if suitability["suitability_prohibited"]
                    else list(suitability["suitability_service_modes"])
                ),
                max_position_bps=suitability["suitability_max_position_bps"],
                requires_appropriateness=suitability["suitability_requires_appropriateness"],
                requires_override=suitability["suitability_requires_override"],
                now=now,
            )
            return ProductImportResultItem(
                row=idx, status="created", product_id=product.id, product_name=product.product_name,
            )

    if db.get_bind().dialect.name == "sqlite":
        # SQLite-Treiber eroeffnen die Transaktion erst mit der ersten
        # Schreibanweisung. Ohne offene Transaktion wuerde die Freigabe des
        # ersten Savepoints dessen Zeile sofort festschreiben -- Probelauf und
        # "alles oder nichts" koennten sie nicht mehr verwerfen. Eine
        # Schreibanweisung ohne Treffer eroeffnet die Transaktion vorab.
        db.execute(text("UPDATE products SET updated_at = updated_at WHERE 1 = 0"))
    for idx in range(1, len(rows) + 1):
        if idx in failed_items:
            items.append(failed_items[idx])
            continue
        body, payload, suitability, name_hint, existing = prepared[idx]
        # Codex H-287 (B8): jede Zeile in ihrem eigenen Savepoint. Ein
        # Datenbankfehler (z. B. ein gleichzeitig angelegtes Produkt mit
        # derselben Kennung) verwirft nur diese Zeile; die Vorabpruefung
        # ersetzt keine Transaktionsgrenze.
        savepoint = db.begin_nested()
        try:
            item = _apply_row(idx, body, payload, suitability, name_hint, existing)
            if item.status == "failed":
                savepoint.rollback()
            else:
                db.flush()
                savepoint.commit()
        except IntegrityError as exc:
            savepoint.rollback()
            item = ProductImportResultItem(
                row=idx, status="failed", product_name=name_hint,
                error=("Ein Wert liegt ausserhalb des zulässigen Wertebereichs."
                       if is_check_constraint_violation(exc)
                       else "Die Zeile widerspricht einem bereits vorhandenen Produkt (Kennung schon vergeben); "
                            "sie wurde nicht übernommen."),
            )
        items.append(item)
        created += item.status == "created"
        updated += item.status == "updated"
    failed = len(rows) - created - updated
    written = bool(created or updated) and not dry_run and not (all_or_nothing and failed)
    if written:
        log(db, user_id=current_user.id, user_name=current_user.full_name,
            table_name="products", record_id="bulk-import", action="CREATE",
            new_value=f"{created} erstellt, {updated} aktualisiert")
        db.commit()
    else:
        # Probelauf bzw. "alles oder nichts" mit Fehlern: jede geflushte Zeile verwerfen.
        db.rollback()
        for item in items:
            item.product_id = None if item.status == "created" else item.product_id
    return ProductImportResponse(processed=len(rows), created=created, updated=updated, failed=failed, items=items,
                                 dry_run=dry_run, all_or_nothing=all_or_nothing, written=written)


_IMPORT_DRY_RUN_DOC = ("Probelauf: alle Zeilen werden vollständig geprüft, es wird nichts gespeichert "
                       "(Antwort 200 mit dry_run=true, written=false).")
_IMPORT_ALL_OR_NOTHING_DOC = ("Alles oder nichts: gespeichert wird nur, wenn keine Zeile fehlerhaft ist "
                              "(sonst Antwort 200 mit written=false). Standard: fehlerfreie Zeilen werden "
                              "importiert, fehlerhafte je Zeile gemeldet.")


def _import_result(response: Response | None, result: ProductImportResponse) -> ProductImportResponse:
    """201 nur, wenn gespeichert wurde oder nichts zu speichern war (bisheriges
    Verhalten); Probelauf und verworfener Alles-oder-nichts-Import antworten 200."""
    if response is not None and (result.dry_run or (result.all_or_nothing and not result.written and result.failed)):
        response.status_code = 200
    return result


@products_router.post("/import", response_model=ProductImportResponse, status_code=201)
def import_products_bulk(
    body: ProductBulkImportRequest,
    dry_run: bool = Query(default=False, description=_IMPORT_DRY_RUN_DOC),
    all_or_nothing: bool = Query(default=False, description=_IMPORT_ALL_OR_NOTHING_DOC),
    response: Response = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_product_data_manager),
):
    """Fondsuniversum Bulk-API-Import: fuer externe Asset-Manager-Systeme,
    die ihren Fondskatalog programmatisch pushen wollen. Nutzt dieselbe
    Bearer-Token-Authentifizierung wie jeder andere Endpoint (kein
    separates API-Key-System noetig) -- ein Asset Manager erhaelt einen
    Tenant-User-Account, meldet sich ueber POST /auth/login an und ruft
    diesen Endpoint mit dem erhaltenen Token auf. Siehe _import_products
    fuer die Upsert-/Isolationslogik."""
    # R7/F3: exclude_unset, damit _import_products nicht gelieferte Felder
    # von gelieferten unterscheiden kann (Upsert ueberschreibt nur diese).
    rows = [p.model_dump(exclude_unset=True) for p in body.products]
    return _import_result(response, _import_products(
        rows, db, current_user, dry_run=dry_run, all_or_nothing=all_or_nothing))


@products_router.post("/import/csv", response_model=ProductImportResponse, status_code=201)
def import_products_csv(
    file: UploadFile = File(...),
    dry_run: bool = Query(default=False, description=_IMPORT_DRY_RUN_DOC),
    all_or_nothing: bool = Query(default=False, description=_IMPORT_ALL_OR_NOTHING_DOC),
    response: Response = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_product_data_manager),
):
    """Fondsuniversum CSV-Import: erlaubt einem Asset Manager, seinen
    Fondskatalog per Datei-Upload statt Einzel-Erfassung einzuspielen.
    Spalten-Reihenfolge ist egal (Header-basiertes Mapping), Trennzeichen
    wird automatisch erkannt (Komma oder Semikolon -- Schweizer/deutsches
    Excel exportiert standardmaessig mit Semikolon). Siehe
    /products/import/csv/template fuer die erwarteten Spaltennamen."""
    # RESOURCE-001 (Codex-Audit 2026-08-27): file.file.read() materialisierte
    # den KOMPLETTEN Upload in den Prozessspeicher, BEVOR die Groessenpruefung
    # ueberhaupt lief -- der bestehende 2-MiB-Grenzwert schuetzte damit nicht
    # vor dem eigentlichen Speicherverbrauch. In Chunks lesen und sofort mit
    # 413 abbrechen, sobald das Limit ueberschritten wird, ohne den Rest
    # jemals zu materialisieren.
    _CHUNK_SIZE = 64 * 1024
    chunks: list[bytes] = []
    total_read = 0
    while True:
        chunk = file.file.read(_CHUNK_SIZE)
        if not chunk:
            break
        total_read += len(chunk)
        if total_read > _PRODUCT_IMPORT_MAX_FILE_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"CSV-Datei zu gross (max. {_PRODUCT_IMPORT_MAX_FILE_BYTES // 1024} KB)",
            )
        chunks.append(chunk)
    raw_bytes = b"".join(chunks)
    text_content = _decode_csv_upload(raw_bytes)
    try:
        dialect = csv.Sniffer().sniff(text_content[:2048], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(text_content), dialect=dialect)
    if not reader.fieldnames:
        raise HTTPException(status_code=422, detail="CSV-Datei hat keine Kopfzeile")
    unknown_columns = _unknown_csv_columns_detail(reader.fieldnames)
    if unknown_columns:
        raise HTTPException(status_code=422, detail=unknown_columns)
    rows = [_normalize_csv_import_row(raw) for raw in reader]
    if not rows:
        raise HTTPException(status_code=422, detail="CSV-Datei enthält keine Datenzeilen")
    if len(rows) > _PRODUCT_IMPORT_MAX_ROWS:
        raise HTTPException(
            status_code=422,
            detail=f"Maximal {_PRODUCT_IMPORT_MAX_ROWS} Fonds pro Import (erhalten: {len(rows)})",
        )
    return _import_result(response, _import_products(
        rows, db, current_user, dry_run=dry_run, all_or_nothing=all_or_nothing))


@products_router.get("/import/csv/template")
def download_products_csv_template(
    current_user: User = Depends(require_product_data_manager),
):
    """CSV-Vorlage mit den vom Import erwarteten Spaltennamen -- je ein
    Beispiel fuer einen kotierten (mit ISIN/Symbol) und einen
    nicht-kotierten Fonds (ISIN/Symbol leer)."""
    header = ",".join(_PRODUCT_IMPORT_CSV_FIELDS)
    # AUDIT-2026-11 P1: Beispiel-ISIN mit gueltiger Pruefziffer (ISO 6166),
    # aber dem nicht vergebenen Praefix "ZZ" -- kann keinem echten
    # Wertpapier gehoeren. Die vorherige Beispiel-ISIN war 13 Zeichen lang
    # und waere am eigenen Import gescheitert. Die Stammdaten-Spalten zeigen
    # beide Faelle: Retrozession erfasst (0 = frei, mit Quelle) und leer
    # (= unbekannt; das Produkt gilt dann NICHT als retrozessionsfrei).
    example_listed = (
        "Global Equity UCITS ETF,Beispiel Asset Management,Fonds,Aktien,"
        "Aktien Global,CHF,ZZEXAMPLE019,GEQC,25,8,AA,daily,"
        "4,10,investment_advice;portfolio_management,false,false,false,2500,"
        "720,PAB,,"
        "IE,ja,CHF,Basisinformationsblatt,2026-01-31,0,Bestätigung Anbieter,nein,"
        "accumulating,,,"
        "listed,,market,daily,,,,,,"
        # H-322 P1-3: Aktien-Beta mit Quelle und Stichtag (leer = nicht erfasst).
        "1.05,Factsheet Anbieter,2026-11-30"
    )
    example_unlisted = (
        "Privatmarkt-Anlagestiftung,Beispiel Asset Management,Fonds,Alternative,"
        "Private Equity,CHF,,,150,,,illiquid,"
        "7,10,investment_advice;portfolio_management,false,true,false,4000,"
        ",,,"
        "CH,nein,,Factsheet,2026-01-31,,,ja,"
        "accumulating,,10000000,"
        "unlisted,PM-ANST-01,manual_nav,quarterly,2026-09-30,30,90,ja,Rücknahmen je Quartal begrenzbar,"
        ",,"
    )
    csv_content = "\n".join([header, example_listed, example_unlisted]) + "\n"
    return Response(
        content=csv_content,
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=fondsuniversum-import-vorlage.csv"},
    )


# N-861-4 (Pruefrunde #861): CSV-/Formel-Injection. Eine Zelle, die mit
# = + - @ Tab oder CR beginnt, wird von Tabellenprogrammen als Formel
# ausgewertet. Export: mit ' praefixen (OWASP-Empfehlung). Import: ein so
# praefixierter Wert wird wieder ohne ' gelesen (Export -> Import verlustfrei).
_CSV_FORMULA_TRIGGERS = ("=", "+", "-", "@", "\t", "\r")


def _csv_needs_escape(value: str) -> bool:
    """Trigger am Anfang -- oder bereits ein ' vor einem (rekursiv) zu
    schuetzenden Wert. N-861-10: so bleibt auch ein Originalwert wie
    "'=x" beim Export -> Import verlustfrei ("''=x" -> "'=x")."""
    if value.startswith(_CSV_FORMULA_TRIGGERS):
        return True
    return value.startswith("'") and _csv_needs_escape(value[1:])


def _csv_safe_cell(value: str) -> str:
    return "'" + value if _csv_needs_escape(value) else value


def _csv_unescape_cell(value: str) -> str:
    if value.startswith("'") and _csv_needs_escape(value[1:]):
        return value[1:]
    return value


@products_router.get("/export/csv")
def export_products_csv(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_product_data_manager),
):
    """AUDIT-2026-11 P1 (PO-6): Export der fuer diesen Tenant sichtbaren,
    aktiven Fonds im Spaltenformat des CSV-Imports (globaler Katalog plus
    eigene Fonds, nie die eines anderen Tenants -- dieselbe Abfrage wie
    GET /products).

    Zweck: Stammdaten (ISIN, Domizil, TER-Quelle, Retrozession ...) extern
    ergaenzen und wieder einspielen. Die Eignungsspalten bleiben leer: die
    Eignung wird ueber die Vier-Augen-Regeln gepflegt und ist kein
    Stammdatum. Fuer einen Re-Import muessen sie ergaenzt werden (eine
    geaenderte Eignung wird dabei als Regel-Entwurf angelegt). Leere Zellen
    bedeuten "nicht erfasst" -- es wird nichts vorbelegt.
    """
    products = (
        _active_products_query(db, tenant_id=_resolve_tenant_id_for_user(current_user))
        .order_by(Product.asset_class, Product.product_name)
        .all()
    )
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(_PRODUCT_IMPORT_CSV_FIELDS)
    for product in products:
        row = []
        for field in _PRODUCT_IMPORT_CSV_FIELDS:
            if field in _PRODUCT_IMPORT_SUITABILITY_FIELDS:
                row.append("")
                continue
            value = getattr(product, field, None)
            if field == "equity_beta":  # H-332: dezimal wie beim Import
                value = format_equity_beta(product.equity_beta_x100) or None
            elif field in _PRODUCT_FLAG_FIELDS and value is not None:
                value = "ja" if int(value) else "nein"
            elif field == "theme_tags" and value:
                try:
                    parsed = json.loads(str(value))
                except (TypeError, ValueError):
                    parsed = None
                value = ";".join(str(tag) for tag in parsed) if isinstance(parsed, list) else ""
            row.append(_csv_safe_cell("" if value is None else str(value)))
        writer.writerow(row)
    return Response(
        content=buffer.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=fondsuniversum-export.csv"},
    )


_PRODUCT_CLEARABLE_ESG_FIELDS = ("sfdr_class", "esg_rating", "esg_score_x10", "climate_benchmark")
# AUDIT-2026-11 P1 (PO-6, L1): Stammdaten lassen sich per explizitem null
# wieder auf "nicht erfasst" setzen (z.B. ein falsch erfasster Retro-Satz:
# zurueck auf unbekannt statt auf eine erfundene 0).
_PRODUCT_CLEARABLE_MASTER_DATA_FIELDS = (
    "domicile", "is_hedged", "hedge_currency", "ter_source", "ter_as_of",
    "retrocession_bps", "retrocession_source", "is_house_product",
    "distribution_policy", "valor", "minimum_investment_minor_units",
    "listing_status", "internal_product_id", "price_source", "nav_frequency", "nav_as_of",
    "redemption_period_days", "notice_period_days", "has_gating", "gating_terms",
    "equity_beta_x100", "beta_source", "beta_as_of",  # H-314 W4-1
)


def _merged_master_data_errors(product: Product, changes: dict) -> list[str]:
    """Querpruefung der Stammdaten auf dem Stand NACH der Aenderung
    (Bearbeiten und Re-Import liefern nur Teilmengen der Felder)."""
    merged = {
        field: getattr(product, field, None)
        for field in ("ter_bps", "isin", *_PRODUCT_CLEARABLE_MASTER_DATA_FIELDS)
    }
    for field in _PRODUCT_FLAG_FIELDS:
        if merged.get(field) is not None:
            merged[field] = bool(merged[field])
    merged.update(changes)
    return master_data_consistency_errors(merged)
# AUDIT-FIX Fondsuniversum R6/F6 (2026-11): Identifikation und Produkttyp sind
# nach dem Erfassen fix (ISIN global eindeutig, Marktdaten-Mapping haengt daran).
_PRODUCT_IMMUTABLE_FIELDS = ("isin", "symbol", "product_type")


def _normalized_identifier(value) -> str | None:
    text_value = str(value).strip() if value is not None else ""
    return text_value or None


@products_router.put("/{product_id}", response_model=ProductResponse)
def update_product(
    product_id: str,
    body: ProductUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_product_data_manager),
):
    """Sprint U-P10: Admin editiert Produkt-Metadaten + Diversifikations-Tiefe.

    Alle Felder optional; nur gesetzte werden ueberschrieben. JSON-Strings
    (country/sector/currency_exposure_json) werden bereits am Schema-Rand
    validiert (siehe schemas/review.py::ProductUpdate -- PROD-DOMAIN-001,
    2026-09-05): Form (dict[str,number]), Non-Negativitaet, Summe ~10000bps.
    services/product_exposures.py::_parse_or_proxy bleibt zusaetzlich
    fault-tolerant fuer bereits vor dem Fix gespeicherte Legacy-Daten.
    """
    product = _get_product_for_write_or_404(product_id, db, current_user)
    changed_immutable = [
        field for field in _PRODUCT_IMMUTABLE_FIELDS
        if field in body.model_fields_set
        and _normalized_identifier(getattr(body, field)) != _normalized_identifier(getattr(product, field))
    ]
    if changed_immutable:
        raise HTTPException(
            status_code=422,
            detail=(
                f"Nicht editierbar: {', '.join(changed_immutable)}. ISIN, Symbol und Produkttyp "
                "koennen nach dem Erfassen nicht geaendert werden; die Aenderung wurde nicht gespeichert."
            ),
        )
    # Codex H-291 3.1: gesperrt und frisch gelesen, bevor verglichen wird.
    _lock_product_for_change(db, product)
    payload = body.model_dump(exclude_none=True, exclude=set(_PRODUCT_IMMUTABLE_FIELDS))
    # ESG-PREMIUM-CRITERIA-001 (Self-Review 2026-10-18): ESG-Nachweisfelder
    # lassen sich per explizitem null wieder entfernen. Sonst blieb z.B. ein
    # einmal gesetztes climate_benchmark='PAB' fuer immer und das Produkt
    # galt weiter als net_zero-zulaessig, obwohl der Nachweis entfallen ist.
    # Nicht gesendete Felder bleiben unveraendert (model_fields_set).
    for field in (*_PRODUCT_CLEARABLE_ESG_FIELDS, *_PRODUCT_CLEARABLE_MASTER_DATA_FIELDS):
        if field in body.model_fields_set and getattr(body, field) is None:
            payload[field] = None
    if not payload:
        return product
    merged_errors = _merged_master_data_errors(product, payload)
    if merged_errors:
        raise HTTPException(status_code=422, detail="; ".join(merged_errors))
    if payload.get("internal_product_id") and _internal_product_id_taken(
        db, product.tenant_id, payload["internal_product_id"], exclude_product_id=product.id,
    ):
        raise HTTPException(
            status_code=409,
            detail=f"Interne Produkt-ID {payload['internal_product_id']} ist in Ihrer Verwaltung bereits vergeben.",
        )
    before = material_product_view(product)
    for field, value in _product_master_data_columns(payload).items():
        setattr(product, field, value)
    now = _now()
    product.updated_at = now
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="products", record_id=product_id, action="UPDATE",
        new_value=", ".join(f"{k}" for k in payload.keys()))
    # Codex H-291 3.1: dieselbe Regel wie der Import -- eine wesentliche
    # Aenderung wirkt erst nach erneuter Vier-Augen-Freigabe (vorher legte
    # PUT keinen Entwurf an und die alte Freigabe galt fuer die neuen Daten).
    _require_product_reapproval(db, product, before, current_user, now)
    db.commit()
    db.refresh(product)
    return product


@products_router.get("/eligibility-drafts", response_model=ProductEligibilityDraftsResponse)
def list_product_eligibility_drafts(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_compliance_approver),
):
    """ELIG-GOVERNANCE-001 (2026-10-22): offene Entwurfs-Eignungsregeln der
    eigenen Verwaltung (fuer den Status "Entwurf -- Freigabe ausstehend" im
    Fondsuniversum) plus die Angabe, ob die Einzelberater-Ausnahme fuer den
    aktuellen Benutzer ueberhaupt in Frage kommt.

    ROL-b (CTO-Entscheid H-187 Nachtrag 3): auch die externe Pruefperson
    (``compliance_reviewer``) liest die offenen Regeln ihrer Firma, um sie als
    zweite Person freizugeben (nicht zu erfassen). Dafuer je Produkt Name/ISIN,
    erfassende Person und der Inhalt der Regel -- keine Kundendaten."""
    from models.product_eligibility import ProductEligibilityRule, ProductEligibilityRuleSet
    from services.product_eligibility_governance import rule_visible_to_tenant, tenant_approver_ids

    tenant_id = _resolve_tenant_id_for_user(current_user)
    rows = (
        db.query(ProductEligibilityRule, ProductEligibilityRuleSet)
        .join(ProductEligibilityRuleSet, ProductEligibilityRuleSet.id == ProductEligibilityRule.rule_set_id)
        .filter(ProductEligibilityRule.status == "draft", ProductEligibilityRule.product_id.isnot(None))
        .order_by(ProductEligibilityRule.created_at, ProductEligibilityRule.id)
        .all()
    )
    by_product: dict[str, ProductEligibilityDraftItem] = {}
    for rule, rule_set in rows:
        if not rule_visible_to_tenant(rule, rule_set, tenant_id):
            continue
        item = by_product.setdefault(rule.product_id, ProductEligibilityDraftItem(
            product_id=rule.product_id, rule_ids=[], authored_by_current_user=False,
        ))
        item.rule_ids.append(rule.id)
        item.rules.append(_eligibility_draft_rule_view(rule))
        if rule.created_by == current_user.id:
            item.authored_by_current_user = True
    # Codex H-297 C297-01: Produkte mit offener wesentlicher Produktdaten-
    # Version ohne eigenen Entwurf (z. B. nur ueber eine Selektorregel
    # zugelassen) -- sonst gaebe es keinen Weg zur Freigabe.
    for product in _writable_products_query(db, current_user).filter(
        func.coalesce(Product.product_data_version, 0) != func.coalesce(Product.product_data_approved_version, 0)
    ).order_by(Product.id).all():
        if str(product.id) in by_product:
            continue
        by_product[str(product.id)] = ProductEligibilityDraftItem(
            product_id=str(product.id), rule_ids=[],
            authored_by_current_user=str(product.product_data_changed_by or "") == str(current_user.id),
            authored_by_names=[],
        )
    _attach_eligibility_draft_labels(db, by_product)
    pending_products = {str(p.id): p for p in db.query(Product).filter(Product.id.in_(list(by_product))).all()} \
        if by_product else {}
    for product_id, item in by_product.items():
        product = pending_products.get(str(product_id))
        if product is not None and product_data_pending(product):
            item.product_data_version = int(product.product_data_version or 0)
            if not item.rules and product.product_data_changed_by:
                changer = db.get(User, product.product_data_changed_by)
                item.authored_by_names = [getattr(changer, "full_name", None) or str(product.product_data_changed_by)]
    approvers = tenant_approver_ids(db, tenant_id)
    return ProductEligibilityDraftsResponse(
        approver_count=len(approvers),
        current_user_is_sole_approver=approvers == [str(current_user.id)],
        drafts=list(by_product.values()),
    )


def _eligibility_draft_rule_view(rule) -> dict:
    """ROL-b: Inhalt einer offenen Eignungsregel fuer die Freigabe-Ansicht
    (die Felder, die der rule_hash bindet; keine Kundendaten)."""
    def _json_list(raw):
        try:
            value = json.loads(raw or "[]")
        except (TypeError, ValueError):
            return []
        return value if isinstance(value, list) else []

    return {
        "rule_id": rule.id,
        "jurisdiction": rule.jurisdiction,
        "client_classifications": _json_list(rule.client_classifications_json),
        "service_modes": _json_list(rule.service_modes_json),
        "profile_from": rule.profile_from,
        "profile_to": rule.profile_to,
        "requires_knowledge_categories": _json_list(rule.requires_knowledge_categories_json),
        "minimum_experience_level": rule.minimum_experience_level,
        "requires_appropriateness": bool(rule.requires_appropriateness),
        "requires_suitability": bool(rule.requires_suitability),
        "requires_override": bool(rule.requires_override),
        "max_position_bps": rule.max_position_bps,
        "prohibited": bool(rule.prohibited),
        "created_by": rule.created_by,
        "created_at": rule.created_at,
        "rule_hash": rule.rule_hash,
    }


def _attach_eligibility_draft_labels(db: Session, by_product: dict) -> None:
    """ROL-b: Produktname/ISIN und Name der erfassenden Person je offenem
    Entwurf -- die Pruefperson hat keinen Zugriff auf das Fondsuniversum."""
    if not by_product:
        return
    products = {str(p.id): p for p in db.query(Product).filter(Product.id.in_(list(by_product))).all()}
    author_ids = {r["created_by"] for item in by_product.values() for r in item.rules if r.get("created_by")}
    names = {
        str(u.id): u.full_name
        for u in (db.query(User).filter(User.id.in_(author_ids)).all() if author_ids else [])
    }
    for product_id, item in by_product.items():
        product = products.get(str(product_id))
        item.product_name = getattr(product, "product_name", None)
        item.isin = getattr(product, "isin", None)
        item.asset_class = getattr(product, "asset_class", None)
        item.authored_by_names = sorted(
            {names.get(r["created_by"]) or r["created_by"] for r in item.rules if r.get("created_by")}
        )


def _seen_rules_mismatch() -> DomainError:
    return DomainError(
        ReasonCode.PRODUCT_ELIGIBILITY_SEEN_VERSION_MISMATCH,
        "Die Eignungsregeln haben sich seit der Anzeige geändert. Bitte die aktuelle Fassung prüfen.",
        http_status=409,
    )


def _approve_pending_product_data(db: Session, product: Product, body, current_user: User, tenant_id, is_reviewer: bool):
    """Codex H-297 C297-01: Vier-Augen-Freigabe der offenen wesentlichen
    Produktdaten-Version (``approve_product_data_version``). Gleiche Regeln wie
    bei den Eignungsregeln: zweite Person gegen die aendernde Person (auch nicht
    dieselbe Postfach-Identitaet), Pruefperson nie als Einzelfreigabe, die
    gesehene Version ist Pflicht; Sperre, Vergleich, Freigabe und Audit sind
    eine Transaktion."""
    author = product.product_data_changed_by
    if author and (is_reviewer or str(author) != str(current_user.id)) and same_person(db, author, current_user.id):
        raise HTTPException(status_code=409, detail=(
            "Vier-Augen-Prinzip: Die geänderten Produktdaten müssen von einer anderen Person freigegeben "
            "werden als von der Person, die sie geändert hat (gleiche Person oder gleiche E-Mail-Adresse)."))
    if is_reviewer:
        assert_compliance_reviewer_ready(current_user)
    if body.seen_product_data_version is None:
        raise DomainError(
            ReasonCode.PRODUCT_ELIGIBILITY_SEEN_VERSION_REQUIRED,
            "Die Freigabe braucht die angezeigte Fassung der Produktdaten. Bitte neu laden und prüfen.",
            http_status=409,
        )
    try:
        _lock_product_for_change(db, product)
        mode = approve_product_data_version(
            db, product, approver_id=current_user.id, tenant_id=tenant_id,
            seen_version=body.seen_product_data_version,
            single_approver_attestation=body.single_approver_attestation and not is_reviewer,
            attestation_reason=body.attestation_reason,
        )
        value = f"product_data_approved:{product.product_data_version};approval_mode={mode}"
        if mode == "single_approver_attested":
            value += f";attestation_reason={(body.attestation_reason or '').strip()}"
        log(db, user_id=current_user.id, user_name=current_user.full_name,
            table_name="products", record_id=product.id, action="UPDATE",
            field_name="product_data_approved_version", new_value=value)
        db.commit()
    except ProductDataVersionMismatch as exc:
        db.rollback()
        raise DomainError(
            ReasonCode.PRODUCT_ELIGIBILITY_SEEN_VERSION_MISMATCH,
            "Die Produktdaten haben sich seit der Anzeige geändert. Bitte die aktuelle Fassung prüfen.",
            http_status=409,
        ) from exc
    except RuleApprovalConflict as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception:
        db.rollback()
        raise
    return ProductEligibilityApprovalResponse(product_id=product.id, approved_rule_ids=[], approval_mode=mode)


@products_router.post("/{product_id}/eligibility-rule/approve", response_model=ProductEligibilityApprovalResponse)
def approve_product_eligibility_rule(
    product_id: str,
    body: ProductEligibilityApprovalRequest | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_compliance_approver),
):
    """ELIG-GOVERNANCE-001 (2026-10-21/22): Freigabe der beim Erfassen/Import
    eines Tenant-Produkts angelegten Entwurfs-Eignungsregel
    (services/product_eligibility.py::author_tenant_product_rule). Bis dahin
    ist das Produkt `indeterminate` und fuer Generate nicht waehlbar.

    Standard Vier-Augen: 409, wenn der Genehmiger die Regel selbst verfasst
    hat. Einzelberater-Ausnahme (fail-closed): Selbstfreigabe nur mit
    single_approver_attestation=true + Begruendung UND genau einer
    freigabeberechtigten Person in der Verwaltung; gespeichert als
    approval_mode='single_approver_attested' (Teil des rule_hash, Audit-Log).
    409 auch, wenn keine Entwurfsregel offen ist.

    ROL-b (CTO-Entscheid H-187 Nachtrag 3): auch die externe Pruefperson darf
    freigeben (nicht erfassen), analog KYC-Policy und Owner-Inhalte: nur als
    zweite Person (nie Einzelfreigabe), eigene Firma (fremde -> 404), erst nach
    Einladung + selbst gesetzter 2FA, und mit anderer Postfach-Identitaet als
    die erfassende Person. Die Postfach-Regel gilt fuer jede freigebende Rolle;
    die Einzelfreigabe des Admins bleibt als begruendeter Weg bestehen.

    H-193 (N-939-02): die Pruefperson sendet die angezeigte, vollstaendige Menge
    ``seen_rules`` mit. Fehlt sie: 409 PRODUCT_ELIGIBILITY_SEEN_VERSION_REQUIRED;
    weicht sie vom offenen Stand ab: 409 PRODUCT_ELIGIBILITY_SEEN_VERSION_MISMATCH.
    Sperre, Vergleich, Freigabe und Audit sind eine Transaktion."""
    from services.product_eligibility_governance import (
        RuleApprovalConflict, SeenRulesMismatch, approve_rule, claim_seen_rules, open_draft_rules,
        rule_visible_to_tenant, seen_rules_exist, seen_rules_sha256,
    )

    body = body or ProductEligibilityApprovalRequest()
    is_reviewer = current_user.role == COMPLIANCE_REVIEWER_ROLE
    product = _get_product_for_write_or_404(product_id, db, current_user)
    tenant_id = _resolve_tenant_id_for_user(current_user)
    drafts = open_draft_rules(db, product.id)
    if is_reviewer:
        # Fremde Firma: keine Auskunft, ob dort ein Entwurf offen ist (404).
        drafts = [(r, rs) for r, rs in drafts if rule_visible_to_tenant(r, rs, tenant_id)]
    if not drafts and product_data_pending(product):
        # Codex H-297 C297-01: keine eigene Regel neu freizugeben (z. B. nur
        # ueber eine Selektorregel zugelassen) -- die offene wesentliche
        # Produktdaten-Version wird selbst freigegeben.
        return _approve_pending_product_data(db, product, body, current_user, tenant_id, is_reviewer)
    if is_reviewer:
        if not drafts:
            # Gesehene eigene Regel ist inzwischen nicht mehr offen: geaenderte Fassung (409).
            if seen_rules_exist(db, product.id, tenant_id, [r.rule_id for r in body.seen_rules or []]):
                raise _seen_rules_mismatch()
            raise HTTPException(status_code=404, detail="Eignungsregel nicht gefunden.")
    draft_ids = [rule.id for rule, _rule_set in drafts]
    if not draft_ids:
        raise HTTPException(status_code=409, detail="Keine offene Entwurfs-Eignungsregel fuer dieses Produkt.")
    for rule, rule_set in drafts:
        authors = {rule.created_by, rule_set.created_by if rule_set.status == "draft" else None}
        # Die Pruefperson ist immer die zweite Person -- nie eine Einzelfreigabe.
        if any(a and (is_reviewer or str(a) != str(current_user.id)) and same_person(db, a, current_user.id) for a in authors):
            raise HTTPException(status_code=409, detail=(
                "Vier-Augen-Prinzip: Die Eignungsregel muss von einer anderen Person genehmigt werden "
                "als von ihrem Autor (gleiche Person oder gleiche E-Mail-Adresse)."))
    if is_reviewer:
        assert_compliance_reviewer_ready(current_user)
    # N-939-02: Freigabe nur der gesehenen Fassung (fuer die Pruefperson Pflicht;
    # wird sie mitgesendet, gilt sie fuer jede Rolle).
    seen = None if body.seen_rules is None else [(r.rule_id, r.rule_hash) for r in body.seen_rules]
    if is_reviewer and seen is None:
        raise DomainError(
            ReasonCode.PRODUCT_ELIGIBILITY_SEEN_VERSION_REQUIRED,
            "Die Freigabe braucht die angezeigte Fassung der Eignungsregeln. Bitte neu laden und prüfen.",
            http_status=409,
        )
    approved: list[str] = []
    superseded: list[str] = []
    modes: set[str] = set()
    now = _now()
    try:
        # Codex H-291 3.1: keine Produktdaten-Aenderung zwischen Lesen und
        # Freigabe. Unter der Produktsperre wird die offene Menge frisch
        # gelesen; hat eine wesentliche Aenderung den gelesenen Entwurf
        # inzwischen ersetzt, gibt diese Freigabe nichts frei (409) -- die
        # neue Fassung braucht ihre eigene Freigabe.
        _lock_product_for_change(db, product)
        if seen is None:
            current_drafts = open_draft_rules(db, product.id, refresh=True)
            if is_reviewer:
                current_drafts = [(r, rs) for r, rs in current_drafts if rule_visible_to_tenant(r, rs, tenant_id)]
            if sorted(rule.id for rule, _rule_set in current_drafts) != sorted(draft_ids):
                raise SeenRulesMismatch
        if seen is not None:  # Sperre und Vergleich in derselben Transaktion wie Freigabe und Audit
            draft_ids = claim_seen_rules(db, product_id=product.id, tenant_id=tenant_id, pairs=seen, now=now)
        for rule_id in draft_ids:
            rule = approve_rule(
                db, rule_id=rule_id, approver_id=current_user.id, tenant_id=tenant_id, now=now,
                single_approver_attestation=body.single_approver_attestation and not is_reviewer,
                attestation_reason=body.attestation_reason,
            )
            approved.append(rule_id)
            modes.add(rule.approval_mode)
            if rule.supersedes_id:
                previous = db.get(type(rule), rule.supersedes_id)
                if previous is not None and previous.status == "retired":
                    superseded.append(previous.id)
                    # N-855-4: Abloesung der bisher geltenden Regel als eigener Eintrag.
                    log(db, user_id=current_user.id, user_name=current_user.full_name,
                        table_name="product_eligibility_rules", record_id=previous.id, action="UPDATE",
                        field_name="status", old_value="approved",
                        new_value=f"retired;superseded_by={rule.id};valid_to={previous.valid_to}")
        approval_mode = ",".join(sorted(modes))
        audit_value = f"approved:{','.join(approved)};approval_mode={approval_mode}"
        if seen is not None:
            audit_value += f";seen_rules_sha256={seen_rules_sha256(seen)}"
        if superseded:
            audit_value += f";superseded:{','.join(superseded)}"
        if "single_approver_attested" in modes:
            audit_value += f";attestation_reason={(body.attestation_reason or '').strip()}"
        log(db, user_id=current_user.id, user_name=current_user.full_name,
            table_name="product_eligibility_rules", record_id=product.id, action="UPDATE",
            new_value=audit_value)
        db.commit()
    except SeenRulesMismatch as exc:
        db.rollback()
        raise _seen_rules_mismatch() from exc
    except LookupError:
        db.rollback()
        raise HTTPException(status_code=404, detail="Eignungsregel nicht gefunden.")
    except RuleApprovalConflict as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception:
        db.rollback()
        raise
    return ProductEligibilityApprovalResponse(
        product_id=product.id, approved_rule_ids=approved, approval_mode=approval_mode,
    )


@products_router.put("/{product_id}/market-override", response_model=ProductMarketOverrideResponse)
def set_product_market_override(
    product_id: str,
    body: ProductMarketOverrideRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_product_data_manager),
):
    product = _get_product_for_write_or_404(product_id, db, current_user)
    product.lookup_mode_override = body.lookup_mode_override or None
    product.lookup_symbol_override = body.lookup_symbol_override.strip() if body.lookup_symbol_override else None
    product.updated_at = _now()
    log(
        db,
        user_id=current_user.id,
        user_name=current_user.full_name,
        table_name="products",
        record_id=product.id,
        action="UPDATE",
        field_name="market_override",
        new_value=(product.lookup_mode_override or "") + "|" + (product.lookup_symbol_override or ""),
    )
    db.commit()
    db.refresh(product)
    return ProductMarketOverrideResponse(
        id=product.id,
        product_name=product.product_name,
        lookup_mode_override=product.lookup_mode_override,
        lookup_symbol_override=product.lookup_symbol_override,
        resolved_market_profile=resolve_market_profile(product),
    )


@products_router.get("/market-data/status")
def get_product_market_data_status(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_product_data_manager),
):
    return _collect_product_market_data_status(db, tenant_id=_resolve_tenant_id_for_user(current_user))


@products_router.post("/openfigi/resolve", response_model=ProductIdMappingPreviewResponse)
def resolve_product_id_mapping(
    body: ProductIdMappingPreviewRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_product_data_manager),
):
    product = _get_product_or_404(body.product_id, db, current_user) if body.product_id else None
    return _preview_openfigi_or_raise(
        product=product,
        isin=body.isin,
        symbol=body.symbol,
        exchange_code=body.exchange_code,
        mic_code=body.mic_code,
        currency=body.currency,
    )


@products_router.post("/openfigi/apply", response_model=ProductIdMappingApplyResponse)
def apply_product_id_mapping(
    body: ProductIdMappingApplyRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_product_data_manager),
):
    product = _get_product_for_write_or_404(body.product_id, db, current_user)
    preview = _preview_openfigi_or_raise(
        product=product,
        isin=body.isin,
        symbol=body.symbol,
        exchange_code=body.exchange_code,
        mic_code=body.mic_code,
        currency=body.currency,
    )
    distinct = _distinct_openfigi_candidates(list(preview.get("candidates") or []))
    explicit_choice = bool(body.preferred_figi) or "candidate_index" in body.model_fields_set
    if len(distinct) > 1 and not explicit_choice:
        # OF-1 / Audit OF-a: bei mehreren Listings nie stillschweigend den
        # ersten Kandidaten nehmen; der Aufrufer muss waehlen.
        figis = ", ".join(str(c.get("figi") or "?") for c in distinct)
        raise HTTPException(
            status_code=409,
            detail=(
                f"OpenFIGI lieferte {len(distinct)} Listings ({figis}). "
                "Bitte Kandidat per preferred_figi oder candidate_index waehlen."
            ),
        )
    selected = _select_preview_candidate(
        preview=preview,
        candidate_index=body.candidate_index,
        preferred_figi=body.preferred_figi,
        empty_detail="Kein Mapping-Kandidat gefunden",
    )
    now = _now()
    _lock_product_for_change(db, product)  # Codex H-291 3.1
    before = material_product_view(product)
    try:
        changes = _apply_openfigi_candidate(
            product=product,
            candidate=selected,
            now=now,
            overwrite_symbol=body.overwrite_symbol,
        )
    except OpenFigiExchangeCodeUnmapped as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    _log_field_changes(db, product=product, current_user=current_user, changes=changes)
    _require_product_reapproval(db, product, before, current_user, now)
    db.commit()
    db.refresh(product)
    return {
        "product": product,
        "applied": selected,
        "preview_warning": preview.get("warning"),
    }


@products_router.post("/openfigi/auto-apply", response_model=ProductIdMappingBatchApplyResponse)
def auto_apply_product_id_mappings(
    body: ProductIdMappingBatchApplyRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_product_data_manager),
):
    products = (
        _writable_products_query(db, current_user)
        .filter(
            Product.isin.is_not(None),
            (Product.symbol.is_(None) | (Product.symbol == "")),
        )
        .order_by(Product.updated_at.asc(), Product.product_name.asc())
        .limit(body.limit)
        .all()
    )
    items = []
    applied_count = 0
    skipped_count = 0
    failed_count = 0
    for product in products:
        product_name = product.product_name
        product_isin = product.isin
        try:
            preview = _preview_openfigi_or_raise(
                product=product,
                isin=product.isin,
                symbol=None,
                exchange_code=product.exchange_code,
                mic_code=None,
                currency=product.currency,
            )
        except Exception as exc:
            failed_count += 1
            items.append(
                {
                    "product_id": product.id,
                    "product_name": product.product_name,
                    "isin": product.isin,
                    "status": "failed",
                    "detail": str(exc),
                }
            )
            continue

        candidates = list(preview.get("candidates") or [])
        if not candidates:
            skipped_count += 1
            items.append(
                {
                    "product_id": product.id,
                    "product_name": product.product_name,
                    "isin": product.isin,
                    "status": "skipped",
                    "detail": preview.get("warning") or preview.get("error") or "Kein Kandidat",
                }
            )
            continue

        selected, distinct = _unique_openfigi_candidate(candidates, product)
        if selected is None:
            # OF-1 / Audit OF-a: mehrdeutig -> kein Auto-Apply, Auswahl anbieten.
            skipped_count += 1
            items.append(
                {
                    "product_id": product.id,
                    "product_name": product.product_name,
                    "isin": product.isin,
                    "status": "ambiguous",
                    "detail": (
                        f"{len(distinct)} Listings gefunden, kein eindeutiger Kandidat. "
                        "Bitte ueber /products/openfigi/apply mit preferred_figi auswaehlen."
                    ),
                    "applied_candidate": None,
                    "candidates": distinct,
                }
            )
            continue
        try:
            _openfigi_internal_exchange_code(selected)
            if not str(selected.get("exch_code") or "").strip():
                # N-862-5: ohne Boersencode ergaebe das blanke Symbol ein
                # US-Listing (O5-Klasse). Nie automatisch uebernehmen.
                raise OpenFigiExchangeCodeUnmapped(
                    "OpenFIGI-Kandidat ohne Boersencode; das blanke Symbol waere ein geratenes Listing. "
                    "Bitte Boerse bzw. Symbol manuell pflegen."
                )
        except OpenFigiExchangeCodeUnmapped as exc:
            skipped_count += 1
            items.append(
                {
                    "product_id": product.id,
                    "product_name": product.product_name,
                    "isin": product.isin,
                    "status": "needs_review",
                    "detail": str(exc),
                    "applied_candidate": None,
                }
            )
            continue
        if body.dry_run:
            skipped_count += 1
            items.append(
                {
                    "product_id": product.id,
                    "product_name": product.product_name,
                    "isin": product.isin,
                    "status": "preview",
                    "detail": "Eindeutiger Kandidat ermittelt, dry_run aktiv",
                    "applied_candidate": selected,
                }
            )
            continue

        now = _now()
        item = {
            "product_id": product.id,
            "product_name": product_name,
            "isin": product_isin,
            "status": "applied",
            "detail": "OpenFIGI-Mapping uebernommen",
            "applied_candidate": selected,
        }
        error_detail = _commit_product_batch_update(
            db,
            product=product,
            current_user=current_user,
            field_name="mapping_provider",
            new_value="openfigi",
            apply_change=lambda: _apply_openfigi_candidate(
                product=product,
                candidate=selected,
                now=now,
                overwrite_symbol=body.overwrite_symbol,
            ),
        )
        if error_detail:
            failed_count += 1
            item["status"] = "failed"
            item["detail"] = error_detail
        else:
            applied_count += 1
        items.append(item)
    return {
        "processed": len(products),
        "applied": applied_count,
        "skipped": skipped_count,
        "failed": failed_count,
        "dry_run": body.dry_run,
        "items": items,
    }


@products_router.post("/eodhd/resolve", response_model=ProductReferencePreviewResponse)
def resolve_product_reference_data(
    body: ProductReferencePreviewRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_product_data_manager),
):
    product = _get_product_or_404(body.product_id, db, current_user) if body.product_id else None
    return _preview_eodhd_or_raise(
        product=product,
        isin=body.isin,
        symbol=body.symbol,
        product_name=body.product_name,
        exchange_code=body.exchange_code,
        currency=body.currency,
    )


@products_router.post("/eodhd/apply", response_model=ProductReferenceApplyResponse)
def apply_product_reference_data(
    body: ProductReferenceApplyRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_product_data_manager),
):
    product = _get_product_for_write_or_404(body.product_id, db, current_user)
    preview = _preview_eodhd_or_raise(
        product=product,
        isin=body.isin,
        symbol=body.symbol,
        product_name=body.product_name,
        exchange_code=body.exchange_code,
        currency=body.currency,
    )
    selected = _select_preview_candidate(
        preview=preview,
        candidate_index=body.candidate_index,
        empty_detail="Kein Referenzdaten-Kandidat gefunden",
    )
    now = _now()
    _lock_product_for_change(db, product)  # Codex H-291 3.1
    before = material_product_view(product)
    _apply_reference_candidate(
        product=product,
        candidate=selected,
        now=now,
        overwrite_symbol=body.overwrite_symbol,
        overwrite_name=body.overwrite_name,
        overwrite_currency=body.overwrite_currency,
    )
    log(
        db,
        user_id=current_user.id,
        user_name=current_user.full_name,
        table_name="products",
        record_id=product.id,
        action="UPDATE",
        field_name="reference_data_provider",
        new_value="eodhd",
    )
    _require_product_reapproval(db, product, before, current_user, now)
    db.commit()
    db.refresh(product)
    return {
        "product": product,
        "applied": selected,
        "preview_warning": preview.get("warning"),
    }


@products_router.post("/eodhd/auto-apply", response_model=ProductReferenceBatchApplyResponse)
def auto_apply_product_reference_data(
    body: ProductReferenceBatchApplyRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_product_data_manager),
):
    products = (
        _writable_products_query(db, current_user)
        .filter(
            (Product.reference_data_provider.is_(None) | (Product.reference_data_provider == "")),
        )
        .order_by(Product.updated_at.asc(), Product.product_name.asc())
        .limit(body.limit)
        .all()
    )
    items = []
    applied_count = 0
    skipped_count = 0
    failed_count = 0
    for product in products:
        product_name = product.product_name
        product_isin = product.isin
        product_symbol = product.symbol
        try:
            preview = _preview_eodhd_or_raise(
                product=product,
                isin=product.isin,
                symbol=product.symbol,
                product_name=product.product_name,
                exchange_code=product.exchange_code,
                currency=product.currency,
            )
        except Exception as exc:
            failed_count += 1
            items.append(
                {
                    "product_id": product.id,
                    "product_name": product.product_name,
                    "isin": product.isin,
                    "symbol": product.symbol,
                    "status": "failed",
                    "detail": str(exc),
                }
            )
            continue

        candidates = list(preview.get("candidates") or [])
        if not candidates:
            skipped_count += 1
            items.append(
                {
                    "product_id": product.id,
                    "product_name": product.product_name,
                    "isin": product.isin,
                    "symbol": product.symbol,
                    "status": "skipped",
                    "detail": preview.get("warning") or "Kein Referenzdaten-Kandidat gefunden",
                }
            )
            continue
        selected = candidates[0]
        if body.dry_run:
            skipped_count += 1
            items.append(
                {
                    "product_id": product.id,
                    "product_name": product.product_name,
                    "isin": product.isin,
                    "symbol": product.symbol,
                    "status": "preview",
                    "detail": "EODHD-Kandidat gefunden",
                    "applied_candidate": selected,
                }
            )
            continue
        now = _now()
        item = {
            "product_id": product.id,
            "product_name": product_name,
            "isin": product_isin,
            "symbol": product_symbol,
            "status": "applied",
            "detail": "EODHD-Referenzdaten uebernommen",
            "applied_candidate": selected,
        }
        error_detail = _commit_product_batch_update(
            db,
            product=product,
            current_user=current_user,
            field_name="reference_data_provider",
            new_value="eodhd",
            apply_change=lambda: _apply_reference_candidate(
                product=product,
                candidate=selected,
                now=now,
                overwrite_symbol=body.overwrite_symbol,
                overwrite_name=body.overwrite_name,
                overwrite_currency=body.overwrite_currency,
            ),
        )
        if error_detail:
            failed_count += 1
            item["status"] = "failed"
            item["detail"] = error_detail
        else:
            applied_count += 1
        items.append(item)
    return {
        "processed": len(products),
        "applied": applied_count,
        "skipped": skipped_count,
        "failed": failed_count,
        "dry_run": body.dry_run,
        "items": items,
    }


# ── Fonds-Universum (Laender-Skalierung, Fonds-Kuratierung) ────────────────────
# 2026-07-27: Kuratierte Positivliste je Tenant+Jurisdiktion. Ohne Eintraege
# fuer ein (tenant_id, jurisdiction)-Paar bleibt der volle Produktkatalog
# unveraendert nutzbar (Backwards-Compat) -- siehe models/review.py Docstring.

product_universe_router = APIRouter(prefix="/product-universe", tags=["Fonds-Universum"])


def _effective_tenant_id(user: User) -> str:
    """Sprint T2 (2026-06-08) etabliertes Muster (siehe services/auth.py
    ::_resolve_tenant_id_for_user): user.tenant_id ist in Stage 9 nullable
    (Backwards-Compat, Single-Tenant-Boot-Backfill setzt es i.d.R. auf
    DEFAULT_TENANT_ID='main'). NULL als Fehler zu behandeln wuerde admins
    VOR dem naechsten Boot-Zyklus komplett aussperren -- stattdessen wie
    ueberall sonst im Code auf 'main' fallen lassen."""
    raw = getattr(user, "tenant_id", None)
    return raw.strip() if raw and isinstance(raw, str) and raw.strip() else DEFAULT_TENANT_ID


def _get_product_universe_entry_or_404(entry_id: str, tenant_id: str | None, db: Session) -> ProductUniverseEntry:
    entry = db.query(ProductUniverseEntry).filter(
        ProductUniverseEntry.id == entry_id,
        ProductUniverseEntry.deleted_at.is_(None),
    ).first()
    if not entry:
        raise HTTPException(status_code=404, detail=f"ProductUniverseEntry {entry_id} nicht gefunden")
    if entry.tenant_id != tenant_id:
        raise HTTPException(status_code=404, detail=f"ProductUniverseEntry {entry_id} nicht gefunden")
    return entry


# --- H-214 (H-212 §2): nur lesende Bereitschaftsanzeige des Produktuniversums ----------
# Gleicher Resolver wie der Empfehlungslauf (resolve_product_pool), gleiche Kandidaten-
# und Slot-Regel (eligible_slot_products/slot_choice, H-215), auf Mandatsebene dieselben
# Pflichtbausteine und Kundenfilter wie der Lauf, gleiche Nachweisbewertung (C-COMP-02).
# Der GET-Pfad schreibt nichts: kein Musterkatalog, kein Nachweis, kein Lauf.
UNIVERSE_READY = "READY"


def _mandate_slot_basis(db: Session, mandate, run_context, pool: list):
    """H-215 C-H215-960-01: Kandidatenbasis exakt wie generate_recommendation_run()
    -- aktuelle Soll-Allokation (Gewicht > 0), TA-Praeferenzen, Risikoband,
    Restriktionen, Eignung und belegte Kundenausschluesse; schreibfrei.
    ``None``, wenn keine gueltige, aktuelle Strategie vorliegt (der Lauf sperrt
    dann selbst mit eigenem Grund)."""
    assessment = _current_risk_assessment_or_none(db, mandate.id)
    try:
        allocation = _current_target_allocation_or_none(db, mandate.id)
    except ValueError:
        return None
    if not assessment or not allocation:
        return None
    policy = db.get(OptimizerPolicy, allocation.policy_id) if allocation.policy_id else None
    cma = (db.get(CapitalMarketAssumption, allocation.capital_market_assumptions_id)
           if getattr(allocation, "capital_market_assumptions_id", None) else None)
    if policy is None or cma is None or int(getattr(policy, "is_current", 0) or 0) != 1:
        return None
    try:
        preferences, _legacy = resolve_recommendation_preferences(allocation, None, mandate)
        payload = build_target_payload_from_allocation(
            db=db, mandate=mandate, allocation=allocation, policy=policy, cma=cma,
            assessment=assessment, preferences=preferences)
    except ValueError:
        return None
    jurisdiction = run_context.jurisdiction
    score_bucket = _risk_score_bucket(assessment)
    service_mode, tenant_id = derive_service_mode(mandate), eligibility_mandate_tenant_id(mandate)
    exclusion = customer_exclusion_evidence(db, mandate)
    eligible = eligible_slot_products(
        pool, _normalize_preferences(preferences), score_bucket,
        jurisdiction_ctx=_resolve_jurisdiction_context(db, mandate, jurisdiction), exclusion_evidence=exclusion,
        is_eligible=lambda product: is_eligible_candidate(db, product, service_mode=service_mode, score_bucket=score_bucket,
                                                          jurisdiction=jurisdiction, tenant_id=tenant_id))
    subs = [sub for sub in payload["sub_allocations"] if int(sub.get("target_weight_bps") or 0) > 0]
    return {"slots": [(str(sub["sub_asset_class"]), str(sub["asset_class"])) for sub in subs], "eligible": eligible,
            "verified": ProductEvidenceContext(db, mandate, eligible).verified, "exclusion": exclusion, "subs": subs}


def _universe_readiness(db: Session, scope, *, tenant_id: str, jurisdiction: str, needed, run_context=None,
                        detail: bool = True, mandate_basis=None, optional=None) -> dict:
    visible = _tenant_visible_products_query(db, scope).all()
    pool = resolve_product_pool(db, scope, run_context=run_context)
    rows = db.query(ProductUniverseEntry).filter(
        ProductUniverseEntry.tenant_id == tenant_id, ProductUniverseEntry.jurisdiction == jurisdiction,
    ).order_by(ProductUniverseEntry.id).all()
    active = [row for row in rows if row.deleted_at is None]
    visible_ids = {str(p.id) for p in visible}
    invalid = []
    for row in active:
        if str(row.product_id) in visible_ids:
            continue
        product = db.get(Product, row.product_id)  # nur zur Einordnung, nie Inhalt einer fremden Firma
        reason = ("fehlt" if product is None else "geloescht" if product.deleted_at else
                  "inaktiv" if not product.is_active else "fremd")
        invalid.append({"entry_id": str(row.id), "reason": reason,
                        "product_id": None if reason == "fremd" else str(row.product_id)})
    evidence = product_evidence_overview(db, tenant_id, jurisdiction, pool) if pool else []
    verified_ids = {item["product_id"] for item in evidence if item["status"] == "verified"}
    basis = mandate_basis(pool) if (mandate_basis is not None and pool) else None
    if basis is not None:  # Mandatsebene: Kandidaten und Nachweis exakt wie der Lauf
        slots, eligible, verified = basis["slots"], basis["eligible"], basis["verified"]
    else:  # Firmenebene bzw. ohne gueltige Strategie: ganzer Pool, ohne Kundenfilter
        slots, eligible = needed, pool
        verified = lambda product: str(product.id) in verified_ids  # noqa: E731
    coverage = []
    firm_level, optional = optional is not None, list(optional or ())
    for sub, asset in list(slots) + optional:
        # H-215 C-H215-960-01: dieselbe Slot-Regel wie der Lauf (exakt, sonst Fallback der
        # Anlageklasse); der Lauf waehlt belegte Kandidaten zuerst und sperrt ohne belegten.
        _exact, candidates, used_fallback = slot_choice(eligible, sub, asset, _norm_text)
        coverage.append({"sub_asset_class": sub, "asset_class": asset, "products": len(candidates),
                         "verified_products": sum(1 for p in candidates if verified(p)), "fallback": used_fallback,
                         "required": (sub, asset) not in optional})
    missing = [item["sub_asset_class"] for item in coverage if item["required"] and not item["verified_products"]]
    optional_missing = [item["sub_asset_class"] for item in coverage
                        if not item["required"] and not item["verified_products"]]
    exclusion_message = None
    if basis is not None and basis["exclusion"] is not None and not missing:
        try:
            basis["exclusion"].raise_if_uncovered(
                eligible, basis["subs"], lambda ps, sub_name, asset: slot_choice(ps, sub_name, asset, _norm_text)[1])
        except DomainError as exc:
            exclusion_message = exc
    stamps = [str(v) for row in rows for v in (row.created_at, row.updated_at, row.deleted_at) if v]
    stamps += [str(p.updated_at or p.created_at or "") for p in pool]
    # Anzeige-Pruefwert (kein Evidenzbeleg): erkennt jede Aenderung von Liste, Pool und Nachweisstand.
    tokens = sorted(["E:" + "|".join((str(r.id), str(r.product_id), str(r.deleted_at or ""))) for r in rows]
                    + ["P:" + str(p.id) for p in pool] + ["V:" + v for v in verified_ids])
    digest = hashlib.sha256("\n".join(tokens).encode("utf-8")).hexdigest()
    if not pool:
        state, code, message = (ReasonCode.PRODUCT_UNIVERSE_NOT_CONFIGURED.value, ReasonCode.PRODUCT_UNIVERSE_NOT_CONFIGURED.value,
                                PRODUCT_UNIVERSE_NOT_CONFIGURED_MESSAGE)
    elif missing:
        state = code = ReasonCode.PRODUCT_UNIVERSE_INCOMPLETE.value
        message = ("Für " + str(len(missing)) + " benötigte Anlagebausteine fehlt ein freigegebenes, belegtes "
                   + ("und für diesen Kunden geeignetes " if basis is not None else "")
                   + "Produkt (" + ", ".join(missing) + "). Bitte die Administration informieren: Produkte "
                   "bzw. Nachweise im Fonds-Universum ergänzen.")
    elif exclusion_message is not None:
        state, code = ReasonCode.PRODUCT_UNIVERSE_INCOMPLETE.value, str(exclusion_message.reason_code)
        message = str(exclusion_message.message)
    else:
        state, code, message = UNIVERSE_READY, None, "Das Produktuniversum deckt alle benötigten Anlagebausteine mit belegten Produkten ab."
    out = {"jurisdiction": jurisdiction, "state": state, "reason_code": code, "message": message,
           "missing_sub_asset_classes": missing, "basis": "mandate" if basis is not None else "firm"}
    if firm_level:  # H285-08: nur auf Kundenwunsch benoetigte Bausteine (kein Sperrgrund der Firma)
        out["optional_missing_sub_asset_classes"] = optional_missing
    if detail:
        out.update({
            "visible_products": len(visible), "pool_products": len(pool), "positive_list": bool(rows),
            "positive_list_active_entries": len(active), "invalid_references": invalid,
            "evidence_complete_products": sum(1 for p in pool if str(p.id) in verified_ids), "coverage": coverage,
            "last_change_at": max(stamps) if stamps else None, "catalog_hash": digest,
        })
    return out


@product_universe_router.get("/readiness")
def get_product_universe_readiness(
    jurisdiction: str = Query(default="CH", pattern="^[A-Z]{2}$"),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_reference_package_reader),
):
    """Firmenebene (Admin, Portfolio Management): Pflichtbausteine aus den aktiven
    Strategiebausteinen der aktuellen Hauspolitik."""
    tenant_id = _effective_tenant_id(current_user)
    policy = db.query(OptimizerPolicy).filter(OptimizerPolicy.is_current == 1).first()
    blocks = db.query(BuildingBlock).filter(
        BuildingBlock.policy_id == policy.id, BuildingBlock.is_active == 1,
        or_(BuildingBlock.jurisdiction.is_(None), BuildingBlock.jurisdiction == jurisdiction),
    ).all() if policy is not None else []
    needed = _coverage_needed_sub_asset_classes(db, SimpleNamespace(id=None), [
        SimpleNamespace(sub_asset_class=b.sub_asset_class, asset_class=b.asset_class) for b in blocks])
    # H285-08: der Liquiditaetsbaustein der Hausmatrix steht in jeder Soll-Allokation und
    # braucht im Lauf ein belegtes Produkt; vom Kunden waehlbare Alternativen sind optional.
    required_liquidity, optional = firm_liquidity_slots(blocks)
    scope = SimpleNamespace(id=None, tenant_id=tenant_id, jurisdiction=jurisdiction)
    return _universe_readiness(db, scope, tenant_id=tenant_id, jurisdiction=jurisdiction,
                               needed=needed + required_liquidity, optional=optional)


@recommendations_router.get("/mandates/{mandate_id}/product-universe/readiness")
def get_mandate_product_universe_readiness(
    mandate_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_staff),
):
    """Mandatsebene vor dem Empfehlungslauf: Pflichtbausteine aus der aktuellen
    Soll-Allokation. Berater sehen Ergebnis, fehlende Bausteine und Weg; Details
    (Zeilen, Hash) nur der Firmen-Admin."""
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    run_context = build_run_context(mandate)
    pool = resolve_product_pool(db, mandate, run_context=run_context)
    needed = _coverage_needed_sub_asset_classes(db, mandate, pool)
    return _universe_readiness(db, mandate, tenant_id=eligibility_mandate_tenant_id(mandate),
                               jurisdiction=run_context.jurisdiction, needed=needed, run_context=run_context,
                               detail=current_user.role == "admin",
                               mandate_basis=lambda products: _mandate_slot_basis(db, mandate, run_context, products))


@product_universe_router.get("", response_model=list[ProductUniverseEntryResponse])
def list_product_universe_entries(
    jurisdiction: str | None = Query(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_product_data_manager),
):
    tenant_id = _effective_tenant_id(current_user)
    q = db.query(ProductUniverseEntry).filter(
        ProductUniverseEntry.tenant_id == tenant_id,
        ProductUniverseEntry.deleted_at.is_(None),
    )
    if jurisdiction is not None:
        # R5/F5: gleiche Normalisierung wie beim Anlegen (trim, Grossschreibung).
        q = q.filter(ProductUniverseEntry.jurisdiction == jurisdiction.strip().upper())
    return q.order_by(ProductUniverseEntry.jurisdiction, ProductUniverseEntry.created_at).all()


@product_universe_router.post("", response_model=ProductUniverseEntryResponse, status_code=201)
def create_product_universe_entry(
    body: ProductUniverseEntryCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_product_data_manager),
):
    tenant_id = _effective_tenant_id(current_user)
    # AUTH-TEN-05 (Codex-Audit 2026-08-25): dieselbe zentrale, tenant-aware
    # Produktlookup wie update_product() etc. -- sonst koennte Firma A ueber
    # eine erratene/bekannte product_id ein PRIVATES Produkt von Firma B in
    # die eigene Fondsuniversum-Kuratierung aufnehmen.
    product = _get_product_or_404(body.product_id, db, current_user)
    existing = db.query(ProductUniverseEntry).filter(
        ProductUniverseEntry.tenant_id == tenant_id,
        ProductUniverseEntry.jurisdiction == body.jurisdiction,
        ProductUniverseEntry.product_id == body.product_id,
        ProductUniverseEntry.deleted_at.is_(None),
    ).first()
    if existing:
        raise HTTPException(
            status_code=409,
            detail=f"Eintrag fuer Produkt {body.product_id} in Jurisdiktion {body.jurisdiction!r} existiert bereits.",
        )
    now = _now()
    entry = ProductUniverseEntry(
        id=new_uuid(),
        tenant_id=tenant_id,
        jurisdiction=body.jurisdiction,
        product_id=body.product_id,
        override_ter_bps=body.override_ter_bps,
        created_by=current_user.id,
        created_at=now,
        updated_at=now,
    )
    db.add(entry)
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="product_universe_entries", record_id=entry.id, action="CREATE")
    # REC-008 (Codex-Audit 2026-08-25): der Precheck oben ist TOCTOU-anfaellig
    # -- ux_product_universe_active_entry (DB-seitig, siehe models/review.py)
    # ist die eigentliche Absicherung. Ein Race, der den Precheck passiert,
    # faellt hier als sauberer 409 statt als 500/IntegrityError durch.
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        # RC-CH-1-F1: CHECK-Verstoss -> zentraler Handler (422), kein Konflikt.
        raise_if_check_violation(exc)
        raise HTTPException(
            status_code=409,
            detail=f"Eintrag fuer Produkt {body.product_id} in Jurisdiktion {body.jurisdiction!r} existiert bereits.",
        )
    db.refresh(entry)
    return entry


@product_universe_router.put("/{entry_id}", response_model=ProductUniverseEntryResponse)
def update_product_universe_entry(
    entry_id: str,
    body: ProductUniverseEntryUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_product_data_manager),
):
    entry = _get_product_universe_entry_or_404(entry_id, _effective_tenant_id(current_user), db)
    entry.override_ter_bps = body.override_ter_bps
    entry.updated_at = _now()
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="product_universe_entries", record_id=entry.id, action="UPDATE",
        field_name="override_ter_bps", new_value=str(body.override_ter_bps))
    db.commit()
    db.refresh(entry)
    return entry


@product_universe_router.delete("/{entry_id}", status_code=204)
def delete_product_universe_entry(
    entry_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_product_data_manager),
):
    entry = _get_product_universe_entry_or_404(entry_id, _effective_tenant_id(current_user), db)
    entry.deleted_at = _now()
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="product_universe_entries", record_id=entry.id, action="DELETE")
    # H-212 C-H212-958-01: war das der letzte Eintrag der Jurisdiktion, ist das
    # Universum ab jetzt LEER (kein Rueckfall auf den Vollkatalog) -- eigener
    # Audit-Eintrag; Empfehlungen sperren typisiert (PRODUCT_UNIVERSE_NOT_CONFIGURED).
    # Betroffene Entscheide setzt der Speicher-Hook STALE (models/snapshots.py,
    # C-H212-958-03) -- fuer jeden Schreibweg, nicht nur diese Route.
    db.flush()
    remaining = db.query(ProductUniverseEntry.id).filter(
        ProductUniverseEntry.tenant_id == entry.tenant_id,
        ProductUniverseEntry.jurisdiction == entry.jurisdiction,
        ProductUniverseEntry.deleted_at.is_(None),
    ).first()
    if remaining is None:
        log(db, user_id=current_user.id, user_name=current_user.full_name,
            table_name="product_universe_entries", record_id=entry.id, action="UPDATE",
            field_name="universe_scope",
            new_value=f"Positivliste {entry.jurisdiction} leer: Empfehlungen gesperrt bis zur Neuerfassung")
    db.commit()
    return None


# ── Recommendations ────────────────────────────────────────────────────────────

@recommendations_router.get("/mandates/{mandate_id}/recommendations",
                             response_model=list[RecommendationRunResponse])
def list_recommendations(
    mandate_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    _get_mandate_or_404(mandate_id, db, current_user)
    return db.query(RecommendationRun).filter(
        RecommendationRun.mandate_id == mandate_id
    ).order_by(RecommendationRun.created_at.desc()).all()


@recommendations_router.post("/mandates/{mandate_id}/recommendations",
                              response_model=RecommendationRunResponse, status_code=201)
def create_recommendation_run(
    mandate_id: str,
    body: RecommendationRunCreate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor)
):
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    # C1: Hard-Gate. Auch der direkte Draft-Create muss auf einem aktuellen,
    # strategie-fertigen Risikoprofil + aktueller Policy + aktueller CMA basieren
    # und darf keine fremden / stale TargetAllocation referenzieren.
    try:
        assessment = require_strategy_ready_assessment(db, mandate_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    # Mega-Audit (2026-08-04): die obige Pruefung deckt nur VOLLSTAENDIGKEIT
    # ab, nicht die 365-Tage-Freshness aus audit_mandate_suitability -- ein
    # Mandat mit vollstaendigem, aber veraltetem Risikoprofil erzeugte hier
    # bisher klaglos eine Empfehlung, unabhaengig vom Suitability-Gate-Flag
    # in routers/allocation.py::generate_target_allocation_endpoint.
    # Identisches Opt-in-Gate (Welle 2.1), hier ergaenzt.
    if settings.require_suitability_before_recommendation:
        suitability = audit_mandate_suitability(db, mandate)
        if suitability_gate_blocks(suitability, creates_target_allocation=False):
            raise HTTPException(
                status_code=409,
                detail=(
                    "FIDLEG: Eignungsprüfung fehlt oder ist nicht aktuell — "
                    "Empfehlung blockiert "
                    "(require_suitability_before_recommendation=True)."
                ),
            )
    if body.assessment_id and body.assessment_id != assessment.id:
        raise HTTPException(status_code=422, detail=(
            "assessment_id muss auf das aktuelle Risikoprofil zeigen "
            f"(erwartet {assessment.id})."
        ))
    try:
        policy, cma = ensure_runtime_reference_data(
            db,
            current_user.id,
            # X2b: Kontext einmal pro Request (== mandate.jurisdiction or "CH").
            jurisdiction=build_run_context(mandate).jurisdiction,
            tenant_id=getattr(mandate, "tenant_id", None) or None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if str(body.policy_id or "") != str(policy.id):
        raise HTTPException(
            status_code=422,
            detail=f"policy_id muss auf die aktuelle Policy zeigen (erwartet {policy.id}).",
        )
    if body.capital_market_assumptions_id and body.capital_market_assumptions_id != cma.id:
        raise HTTPException(status_code=422, detail=(
            "capital_market_assumptions_id muss auf die aktuellen CMA zeigen "
            f"(erwartet {cma.id})."
        ))
    if body.target_allocation_id:
        ta = db.query(TargetAllocation).filter(
            TargetAllocation.id == body.target_allocation_id,
            TargetAllocation.mandate_id == mandate_id,
            TargetAllocation.deleted_at.is_(None),
        ).first()
        if not ta:
            raise HTTPException(status_code=409, detail=(
                "target_allocation_id gehoert nicht zu diesem Mandat oder ist gelöscht."
            ))
        if int(getattr(ta, "is_current", 0) or 0) != 1:
            raise HTTPException(
                status_code=409,
                detail="target_allocation_id muss auf die aktuelle Soll-Allokation zeigen.",
            )
        anchor_mismatches = []
        if str(getattr(ta, "policy_id", "") or "") != str(policy.id):
            anchor_mismatches.append("Optimizer Policy")
        if str(getattr(ta, "capital_market_assumptions_id", "") or "") != str(cma.id):
            anchor_mismatches.append("CMA")
        if str(getattr(ta, "based_on_assessment_id", "") or "") != str(assessment.id):
            anchor_mismatches.append("Risikoprofil")
        if anchor_mismatches:
            raise HTTPException(
                status_code=409,
                detail=(
                    "Die Soll-Allokation stimmt nicht mit den Run-Ankern ueberein: "
                    + ", ".join(anchor_mismatches)
                    + ". Bitte Strategie neu berechnen."
                ),
            )
        if int(getattr(ta, "is_current", 0) or 0) != 1:
            raise HTTPException(
                status_code=409,
                detail="target_allocation_id muss auf die aktuelle Soll-Allokation zeigen.",
            )
        anchor_mismatches = []
        if str(getattr(ta, "policy_id", "") or "") != str(policy.id):
            anchor_mismatches.append("Optimizer Policy")
        if str(getattr(ta, "capital_market_assumptions_id", "") or "") != str(cma.id):
            anchor_mismatches.append("CMA")
        if str(getattr(ta, "based_on_assessment_id", "") or "") != str(assessment.id):
            anchor_mismatches.append("Risikoprofil")
        if anchor_mismatches:
            raise HTTPException(
                status_code=409,
                detail=(
                    "Die Soll-Allokation stimmt nicht mit den Run-Ankern ueberein: "
                    + ", ".join(anchor_mismatches)
                    + ". Bitte Strategie neu berechnen."
                ),
            )
    payload = body.model_dump()
    payload.pop("other_assets_included", None)
    if not payload.get("assessment_id"):
        payload["assessment_id"] = assessment.id
    if not payload.get("capital_market_assumptions_id"):
        payload["capital_market_assumptions_id"] = cma.id
    now = _now()
    # fee6d: Herkunft nur, wenn die erfasste Vereinbarung die der Policy ist
    # (Pruefwert gleich); eine freie Eingabe bleibt «Herkunft nicht dokumentiert».
    fee_origin_json = None
    if agreement_record_sha256(payload.get("fee_assumptions_json")) is not None and agreement_record_sha256(
            payload.get("fee_assumptions_json")) == agreement_record_sha256(policy.fee_model_json):
        fee_origin_json = run_fee_origin_evidence(RUN_FEE_SOURCE_POLICY, policy.id, policy.fee_model_json,
                                                  version=policy.version)
    run = RecommendationRun(
        id=new_uuid(),
        mandate_id=mandate_id,
        client_id=mandate.client_id,
        fee_origin_json=fee_origin_json,
        result_status="Draft",
        other_assets_included=1 if body.other_assets_included else 0,
        created_by=current_user.id,
        created_at=now, updated_at=now,
        **payload,
    )
    db.add(run)
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="recommendation_runs", record_id=run.id, action="CREATE",
        mandate_id=mandate_id, client_id=mandate.client_id,
        ip_address=_extract_client_ip(request))
    db.commit()
    db.refresh(run)
    return run


@recommendations_router.post("/mandates/{mandate_id}/recommendations/generate",
                             response_model=RecommendationGenerateResponse)
def generate_recommendation_run_endpoint(
    mandate_id: str,
    body: RecommendationGenerateRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor)
):
    # E4-5 (Audit H-284): Zulassungsschranke VOR jedem Datenladen, wie bei
    # target-allocation/generate (RESOURCE-003). Ueber der Grenze 429 mit
    # Retry-After statt eines Laufs, der den Verbindungspool mitbelegt.
    with _admit_recommendation_slot():
        return _generate_recommendation_run_admitted(mandate_id, body, request, db, current_user)


def _generate_recommendation_run_admitted(
    mandate_id: str,
    body: RecommendationGenerateRequest,
    request: Request,
    db: Session,
    current_user: User,
):
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    # Mega-Audit (2026-08-04): dieser Endpoint hatte bisher UEBERHAUPT
    # keinen Suitability-Bezug -- weder Vollstaendigkeit noch Freshness --
    # und war damit der breiteste der drei gefundenen Umgehungspfade des
    # FIDLEG-Suitability-Gates (Welle 2.1, routers/allocation.py). Identisches
    # Opt-in-Gate hier ergaenzt.
    if settings.require_suitability_before_recommendation:
        suitability = audit_mandate_suitability(db, mandate)
        if suitability_gate_blocks(suitability, creates_target_allocation=False):
            raise HTTPException(
                status_code=409,
                detail=(
                    "FIDLEG: Eignungsprüfung fehlt oder ist nicht aktuell — "
                    "Empfehlung blockiert "
                    "(require_suitability_before_recommendation=True)."
                ),
            )
    # E2b / N-888-01: der Produktlauf waehlt Produkte aus dem Praeferenz-
    # Snapshot der (aktuellen bzw. angeforderten) Soll-Allokation; dieser muss
    # die Kundenausschluesse einhalten -- vor jeder Berechnung.
    assert_sustainability_preference_floor(
        db, mandate, allocation=_floor_target_allocation(db, mandate, body.target_allocation_id),
        channel="recommendation", audit=_floor_audit(db, current_user, mandate, request),
    )
    try:
        result = generate_recommendation_run(
            db=db,
            mandate=mandate,
            user_id=current_user.id,
            preferences=body.preferences.model_dump() if body.preferences else None,
            target_allocation_id=body.target_allocation_id,
            run_type=body.run_type,
            depot_bank=body.depot_bank,
        )
    except DomainError as exc:
        _product_evidence_block(db, current_user, mandate, request, channel="recommendation_generate")(exc)
        _keep_default_catalog_after_evidence_block(db, mandate, exc)
        raise exc
    except ReasonCodedConflictError as exc:
        # PREF-CONTEXT-001 / THEME-MISSINGNESS-001: stabiler Reason-Code statt
        # Freitext; kein Run persistiert.
        db.rollback()
        logger.warning("generate_recommendation_run rejected for mandate %s: %s", mandate_id, exc)
        raise HTTPException(status_code=409, detail=exc.http_detail()) from exc
    except ValueError as exc:
        logger.warning("generate_recommendation_run failed for mandate %s: %s", mandate_id, exc)
        # H-214 (Lauf N der gepackten EXE): ``from exc`` -- typisierte Ablehnungen
        # (REFERENCE_DATA_PACKAGE_MISSING u. a.) behalten ihren Reason-Code
        # (core.middleware, nur __cause__), wie in routers/allocation.py.
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    try:
        refresh_system_review_triggers(
            db,
            mandate,
            current_user.id,
            allocation_payload=result.get("allocation_payload"),
        )
    except ReviewAnchorDataError as exc:
        # REVIEW-STATE-001: fail-closed statt eines stillen today()-Fallbacks
        # bei beschaedigtem/mehrdeutigem Review-Anker.
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="recommendation_runs", record_id=result["run"].id, action="CREATE",
        mandate_id=mandate_id, client_id=mandate.client_id,
        ip_address=_extract_client_ip(request))
    db.commit()
    db.refresh(result["run"])
    # N-888-04: Praeferenz-Zustand als Hinweis (nicht erfasst / veraltet).
    _notice = preference_state(db, mandate).get("notice")
    if _notice:
        result["warnings"] = list(result.get("warnings") or []) + [_notice]
    return result


@recommendations_router.get("/mandates/{mandate_id}/recommendations/current/payload",
                            response_model=RecommendationGenerateResponse)
def get_current_recommendation_payload(
    mandate_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    try:
        current_allocation = _current_target_allocation_or_none(db, mandate_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not current_allocation:
        raise HTTPException(status_code=409, detail="Keine aktuelle Soll-Allokation gefunden.")
    runs = db.query(RecommendationRun).filter(
        RecommendationRun.mandate_id == mandate_id
    ).order_by(RecommendationRun.created_at.desc()).all()
    if not runs:
        raise HTTPException(status_code=404, detail="Keine Empfehlung gefunden")
    runs_for_current_allocation = [
        item for item in runs
        if str(item.target_allocation_id or "") == str(current_allocation.id or "")
        and item.result_status != "Superseded"
    ]
    if not runs_for_current_allocation:
        raise HTTPException(
            status_code=409,
            detail=(
                "Die gespeicherte Portfolio-Empfehlung basiert nicht auf der aktuellen "
                "Soll-Allokation. Bitte Empfehlung neu berechnen."
            ),
        )
    run = (
        next((item for item in runs_for_current_allocation if item.result_status == "Final"), None)
        or next((item for item in runs_for_current_allocation if item.result_status == "Draft"), None)
        or runs_for_current_allocation[0]
    )
    try:
        return build_recommendation_payload_from_run(
            db=db,
            mandate=mandate,
            run=run,
            user_id=current_user.id,
            preferences=None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@recommendations_router.get("/mandates/{mandate_id}/recommendations/{run_id}/payload",
                            response_model=RecommendationGenerateResponse)
def get_recommendation_payload_by_id(
    mandate_id: str,
    run_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    run = _get_recommendation_run_or_404(mandate_id, run_id, db, current_user)
    try:
        return build_recommendation_payload_from_run(
            db=db,
            mandate=mandate,
            run=run,
            user_id=current_user.id,
            preferences=None,
        )
    except ValueError as exc:
        logger.warning("build_recommendation_payload_from_run failed for mandate %s: %s", mandate_id, exc)
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@recommendations_router.put("/mandates/{mandate_id}/recommendations/{run_id}/finalize",
                             response_model=RecommendationFinalizeResponse)
def finalize_recommendation(
    mandate_id: str, run_id: str,
    request: Request,
    confirm_no_existing_holdings: bool = False,
    confirm_valuations_current: bool = False,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor),
    expected_input_manifest_hash: str | None = Query(
        default=None, min_length=64, max_length=64, pattern="^[0-9a-f]{64}$",
        description=(
            "CCX-P2: beim Start der Berechnung gelesener Manifest-Hash; weicht er beim "
            "Siegel ab, ist das Ergebnis ueberholt (CCX_RESULT_SUPERSEDED)."
        ),
    ),
):
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    # 2026-07-26 (Generalaudit-Nachtrag): sperrt die Mandats-Zeile fuer die
    # Dauer der Transaktion. Der Bulk-UPDATE unten (alle anderen "Final"-Runs
    # -> "Superseded") schuetzt NUR, wenn bereits ein Final-Run existiert --
    # bei der ERSTEN Finalisierung eines Mandats (noch kein Final-Run) matcht
    # das Bulk-UPDATE 0 Zeilen, und zwei nahezu gleichzeitige Finalize-Calls
    # fuer zwei verschiedene Runs koennten dann BEIDE "Final" werden (zwei
    # gleichzeitig gueltige, unterschiedliche Empfehlungen fuer denselben
    # Kunden). Das Sperren der Mandate-Zeile serialisiert JEDEN Finalize-Call
    # fuer dasselbe Mandat, unabhaengig vom Vorzustand.
    db.query(Mandate).filter(Mandate.id == mandate_id).with_for_update().first()
    run = _get_recommendation_run_or_404(mandate_id, run_id, db, current_user)
    cma_currency_warning = _enforce_run_cma_currency(db, mandate, run)
    # CMA-001: sobald das CMA_POLICY-Modell aktiv geschaltet ist (erste
    # Policy-Aktivierung), verlangt jede neue Finalisierung eine aktive,
    # gueltige und integre Policy fuer die CMA des Laufs; die Bindung wird
    # am Lauf persistiert (services/cma_policy.py). Vor der inhaltlichen
    # Validierung: ohne gueltige Policy ist keine Finalisierung moeglich.
    from services.cma_policy import finalization_policy_check

    cma_policy, cma_policy_block = finalization_policy_check(
        db, run.capital_market_assumptions_id,
    )
    if cma_policy_block is not None:
        raise HTTPException(status_code=422, detail={
            "reason_code": cma_policy_block[0],
            "message": cma_policy_block[1],
            "errors": [cma_policy_block[1]],
        })
    # CCX-P3-FX (N-909-12): die fruehe FX-Sperre (strikte Payload-Neuberechnung)
    # wird typisiert auditiert wie die Bewertungssperre im Siegel.
    errors, warnings = call_with_fx_basis_audit(
        lambda: _validate_recommendation_for_finalization(db, mandate, run),
        db, mandate=mandate, run=run, user=current_user, ip_address=_extract_client_ip(request),
    )
    if errors:
        # RESERVE-LEDGER-SNAPSHOT-001: die Ledger-Sperre ist eine Handlungs-
        # anweisung (neu berechnen) -> strukturierte 422 mit reason_code; alle
        # uebrigen Sperren bleiben unveraendert ein Text. Der ADR-12a-Hold
        # (CMA-001) hat Vorrang: ohne Ausschussentscheid hilft kein Neuberechnen.
        from services.cma_valuation_hold import ADR12A_HOLD_MESSAGE, CMA_ADR12A_HOLD
        from services.reserve_funding_ledger_snapshot import finalization_reason_code

        structured_reason = finalization_reason_code(errors)
        if ADR12A_HOLD_MESSAGE in errors:
            structured_reason = CMA_ADR12A_HOLD
        if structured_reason:
            raise HTTPException(status_code=422, detail={
                "reason_code": structured_reason,
                "message": "; ".join(errors),
                "errors": errors,
            })
        raise HTTPException(status_code=422, detail="; ".join(errors))
    # C-COMP-02: gebundenen Evidenzsatz unter Sperre erneut pruefen (Ablauf,
    # Widerruf, Ersatz seit Generate -> 409); Kosten/Siegel lesen nur ihn.
    try:
        bind_run_product_evidence(db, mandate, run, channel="finalize")
    except DomainError as exc:
        _product_evidence_block(db, current_user, mandate, request, channel="finalize", run_id=run_id)(exc)
        raise exc
    # H7 C-4 (Compliance-Audit 2026-11-07): Retro-Gate. Der Kostenausweis
    # kennt seit L1 unbekannte/ungeregelte Retrozessionen (is_complete=False),
    # die Finalisierung fror ihn trotzdem ein. Jetzt fail-closed, ohne
    # Override (Dok. 10 L1); die Sperre wird im Audit-Log festgehalten.
    from services.cost_disclosure import (
        TURNOVER_NOT_VALUED_TEXT,
        freeze_cost_disclosure_for_run,
        retrocession_finalization_block,
        transaction_costs_disclosable,
    )

    retro_block = retrocession_finalization_block(db, mandate, run)
    if retro_block is not None:
        # N-884-09: Tenant-Kontext nach dem Rollback wieder setzen (PG/RLS).
        restore_tenant_after_rollback(db, set_tenant_context)
        log(db, user_id=current_user.id, user_name=current_user.full_name,
            table_name="recommendation_runs", record_id=run_id, action="UPDATE",
            field_name="finalization_blocked",
            new_value=json.dumps({
                "reason_code": retro_block["reason_code"],
                "unknown": retro_block["unknown"],
                "unresolved": retro_block["unresolved"],
                "unresolved_items": retro_block["unresolved_items"],
            }, ensure_ascii=False, sort_keys=True),
            mandate_id=mandate_id, ip_address=_extract_client_ip(request))
        db.commit()
        raise HTTPException(status_code=422, detail={
            "reason_code": retro_block["reason_code"],
            "message": retro_block["message"],
            "errors": [retro_block["message"]],
        })
    # H8 C-2/C-5 (Compliance-Audit 2026-11-07): Finalisierung nur mit vor
    # Vertragsabschluss abgegebener Kundeninformation (Art. 8/9 FIDLEG),
    # vollstaendigen rechtlichen Angaben der Firma und GwG-Bestaetigung
    # (fail-closed, kein Override; Reason-Code je offenem Punkt in findings).
    # N-890-07: die Sperre wird wie H7 im Audit-Log festgehalten.
    assert_client_onboarding_release_eligible(
        db, mandate, channel=CHANNEL_FINALIZATION, http_status=422,
        on_block=release_block_audit(
            db, user=current_user, ip_address=_extract_client_ip(request),
            mandate_id=mandate.id, field_name="finalization_blocked",
            set_tenant_context=set_tenant_context,
        ),
    )
    # H-179 L2/L3: Finalisierung nur mit freigegebener Vertragsvorlage,
    # Datenschutzabschnitt, Zuwendungsangabe der Depotbank, W033-Bestaetigungen
    # und (Anlageberatung) dokumentierten Gruenden der Empfehlung (Art. 15 FIDLEG).
    assert_contract_layer_release_eligible(
        db, mandate, channel=CHANNEL_FINALIZATION, run_id=run_id, http_status=422,
        on_block=release_block_audit(
            db, user=current_user, ip_address=_extract_client_ip(request),
            mandate_id=mandate.id, field_name="finalization_blocked",
            set_tenant_context=set_tenant_context,
        ),
    )
    # PORTFOLIO-DATA-001: Depot-Frische/Abgleich; wirkt nur mit aktiver Policy.
    assert_portfolio_data_release_eligible(db, mandate, action="finalize")
    # E2a (Negativfall 4): veraltete Text-/Policy-Version der
    # Nachhaltigkeitspraeferenz blockiert die Finalisierung (mit Audit).
    assert_preference_release_ready(
        db, mandate, channel="finalize",
        audit=_preference_audit(db, current_user, mandate, request),
    )
    # E2b / N-888-01: Finalize nur, wenn die Allokation des Laufs die
    # Kundenausschluesse einhaelt (auch fuer Laeufe von VOR der Erfassung) und
    # die Ausschluesse im Produktuniversum noch belegt erfuellbar sind.
    _floor_ta = _floor_target_allocation(db, mandate, getattr(run, "target_allocation_id", None))
    assert_sustainability_preference_floor(
        db, mandate, allocation=_floor_ta, preferences=getattr(_floor_ta, "preferences_json", None),
        channel="finalize", audit=_floor_audit(db, current_user, mandate, request),
    )
    # Nachtrag 1/2: jede Position muss den Ausschluss HEUTE belegt erfuellen
    # (abgelaufener/zurueckgezogener Nachweis -> 409, kurze Meldung, Audit).
    try:
        assert_run_positions_evidenced(db, mandate, run, label="Die Empfehlung kann nicht finalisiert werden")
    except DomainError as exc:
        _floor_audit(db, current_user, mandate, request)(json.dumps({
            "event": "sustainability_evidence_missing", "channel": "finalize", "run_id": run.id,
        }, sort_keys=True), {"decision_id": None})
        raise exc
    assert_customer_exclusions_offerable(db, mandate, channel="finalize")
    if cma_currency_warning:
        warnings.append(cma_currency_warning)
    # PREF-FINAL-001 (ESG-P0-3): jede Position wird mit demselben Matcher wie
    # die Auto-Selektion gegen den Praeferenz-Snapshot der TA geprueft --
    # erfasst manuelle Positionen und nachtraeglich geaenderte Produktdaten.
    legacy_warning = _enforce_run_preferences(db, mandate, run, context="finalization")
    if legacy_warning:
        warnings.append(legacy_warning)
    db.query(RecommendationRun).filter(
        RecommendationRun.mandate_id == mandate_id,
        RecommendationRun.result_status == "Final",
        RecommendationRun.id != run_id
    ).update({"result_status": "Superseded"})
    run.result_status = "Final"
    run.cma_policy_row_id = cma_policy.id if cma_policy is not None else None
    run.updated_at = _now()
    # COST-CONTEXT-001b / COST-EVIDENCE-001 (2026-10-13): die Finalisierung
    # IST der Zertifizierungszeitpunkt -- hier wird der Kostenausweis
    # eingefroren. Vorher rechnete `build_cost_disclosure()` bei jedem
    # Aufruf neu und las dabei live `Product.ter_bps`; eine spaetere
    # TER-Korrektur aenderte damit die Totale eines bereits ausgehaendigten
    # FIDLEG-Dokuments rueckwirkend.
    #
    # NACH dem Setzen auf 'Final', damit der Snapshot den Status traegt, den
    # er zertifiziert. Fail-soft: liefert die Berechnung keinen Ausweis,
    # bleibt die Spalte NULL und der Leser legt das offen
    # (`evidence_frozen=False`) -- die Finalisierung daran scheitern zu
    # lassen waere eine Blockade, die dieser Befund nicht verlangt.
    run.cost_disclosure_snapshot_json = freeze_cost_disclosure_for_run(
        db, mandate, run, confirm_no_existing_holdings=confirm_no_existing_holdings,
    )
    # H-310b A1: ohne bewertete Umschlagsbasis keine Zahl im Nachweis -- und
    # keine Finalisierung (fail-closed, Audit wie H7).
    _frozen_costs = json.loads(run.cost_disclosure_snapshot_json or "{}").get("payload")
    if _frozen_costs is not None and not transaction_costs_disclosable(_frozen_costs):
        _basis = _frozen_costs.get("transaction_cost_basis") or {}
        db.rollback()
        restore_tenant_after_rollback(db, set_tenant_context)
        log(db, user_id=current_user.id, user_name=current_user.full_name,
            table_name="recommendation_runs", record_id=run_id, action="UPDATE",
            field_name="finalization_blocked",
            new_value=json.dumps({"reason_code": ReasonCode.TURNOVER_BASIS_NOT_VALUED.value,
                                  "grund": _basis.get("grund")}, sort_keys=True),
            mandate_id=mandate_id, ip_address=_extract_client_ip(request))
        db.commit()
        raise DomainError(ReasonCode.TURNOVER_BASIS_NOT_VALUED, TURNOVER_NOT_VALUED_TEXT,
                          http_status=409, extra={"grund": _basis.get("grund")})
    # CCX-P1 (Vertrag 2026-11-13 §4): der Beratungsentscheid wird hier genau
    # einmal als unveraenderlicher Envelope versiegelt (Manifest, Bindungen,
    # Snapshot-Fence). Scheitert das Siegel, scheitert die Finalisierung --
    # kein finaler Lauf ohne Envelope, kein Fallback (Audit im Service).
    # CCX-P3: ein leerer Bestand gilt nur mit ausdruecklicher Bestaetigung
    # "kein Bestand / Neugeld" (confirm_no_existing_holdings) -- und auch dann
    # nur, wenn Cashflows oder Zufluesse erfasst sind.
    envelope = finalize_advisory_decision(
        db, mandate=mandate, run=run, user=current_user, ip_address=_extract_client_ip(request),
        confirm_no_existing_holdings=confirm_no_existing_holdings,
        confirm_valuations_current=confirm_valuations_current,
        # Direktaufruf (ohne FastAPI) liefert den Query-Default, nie einen Hash.
        expected_manifest_hash=expected_input_manifest_hash if isinstance(expected_input_manifest_hash, str) else None,
    )
    envelope_ref = {"advisory_envelope_id": envelope.id, "advisory_envelope_hash": envelope.envelope_hash}
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="recommendation_runs", record_id=run_id, action="UPDATE",
        field_name="result_status",
        new_value=("Final; Warnungen: " + " | ".join(warnings)) if warnings else "Final",
        mandate_id=mandate_id, ip_address=_extract_client_ip(request))
    db.commit()
    db.refresh(run)
    # N-856-7: Warnungen (u. a. [SAA_BUCKET_DEVIATION]) auch in der Antwort,
    # nicht nur im Audit-Log; Codes strukturiert.
    return RecommendationFinalizeResponse.model_validate(run).model_copy(
        update={"warnings": list(warnings), "warning_codes": finalize_warning_codes(warnings), **envelope_ref},
    )


@recommendations_router.get("/mandates/{mandate_id}/advisory-envelopes/current",
                             response_model=AdvisoryEnvelopeResponse)
def get_current_advisory_envelope(
    mandate_id: str,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """CCX-P1: aktueller versiegelter Beratungsentscheid des Mandats, vor der
    Auslieferung integritaetsgeprueft (Root-Hash, Bindungen, Manifest).
    Fehlt er oder bricht eine Kette: katalogisierter Reason-Code
    (``CCX_ENVELOPE_MISSING`` 404, sonst 409), kein aelterer Entscheid."""
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    return current_advisory_envelope(
        db, mandate=mandate, user=current_user, ip_address=_extract_client_ip(request),
    )


@recommendations_router.get("/mandates/{mandate_id}/advisory-envelopes/current/freshness",
                             response_model=AdvisoryEnvelopeFreshnessResponse)
def get_current_advisory_envelope_freshness(
    mandate_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """CCX-P2: Serverstatus der Frische des aktuellen versiegelten Entscheids
    (FRESH/STALE/UNKNOWN, stale_at, Reason-Code, Ereignisse) fuer die Anzeige.
    Liefert NIE den Entscheid selbst -- ausgeliefert wird er nur FRESH ueber
    ``/advisory-envelopes/current``. Ohne Entscheid: ``CCX_ENVELOPE_MISSING``."""
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    return current_envelope_freshness(db, mandate=mandate)


@recommendations_router.get("/mandates/{mandate_id}/recommendations/{run_id}/positions",
                             response_model=list[RecommendationPositionResponse])
def list_positions(
    mandate_id: str, run_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    _get_recommendation_run_or_404(mandate_id, run_id, db, current_user)
    return db.query(RecommendationPosition).filter(
        RecommendationPosition.run_id == run_id
    ).order_by(RecommendationPosition.target_weight_bps.desc()).all()


@recommendations_router.post("/mandates/{mandate_id}/recommendations/{run_id}/positions",
                              response_model=RecommendationPositionResponse, status_code=201)
def add_position(
    mandate_id: str, run_id: str,
    body: RecommendationPositionCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor)
):
    run = _get_recommendation_run_or_404(mandate_id, run_id, db, current_user)
    # REC-004 (Codex-Audit 2026-08-25): der Gate blockte bisher nur "Final",
    # nicht "Superseded" -- ein durch finalize_recommendation() abgeloester
    # Run (siehe Bulk-UPDATE oben, Zeile ~2361) blieb ueber diesen Endpoint
    # trotzdem mutierbar, obwohl er kein aktiver Empfehlungsstand mehr ist.
    if run.result_status in ("Final", "Superseded"):
        raise HTTPException(status_code=400, detail="Finalisierte oder abgeloeste Runs können nicht mehr geändert werden")
    product = _get_product_or_404(body.product_id, db, current_user)
    # PREF-MANUAL-001 (ESG-P0-3): manuelles Hinzufuegen = derselbe Matcher wie
    # die Auto-Selektion gegen den TA-Snapshot; Verstoss -> 409, nichts gespeichert.
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    # H-212 C-H212-958-02: derselbe Resolver wie der automatische Lauf.
    run_context = build_run_context(mandate)  # eine Jurisdiktionsaufloesung (X2b)
    require_product_in_pool(resolve_product_pool(db, mandate, run_context=run_context), product,
                            jurisdiction=run_context.jurisdiction)
    legacy_warning = _enforce_run_preferences(
        db, mandate, run, context="manual_position", products=[(None, product)],
    )
    now = _now()
    pos = RecommendationPosition(
        id=new_uuid(), run_id=run_id,
        created_at=now, updated_at=now,
        **body.model_dump()
    )
    # N-901-02: bei aktivem Kundenausschluss nur belegte Produkte (409).
    # C-COMP-02: allgemeine Evidenz vor der Position; danach bindet der Lauf
    # den vollstaendigen Satz atomar neu (sonst bleibt keine Zeile zurueck).
    try:
        assert_product_evidenced(db, mandate, product)
        db.add(pos)
        snapshot_run_product_evidence(db, mandate, run, channel="position_add")
    except DomainError as exc:
        _product_evidence_block(db, current_user, mandate, None, channel="position_add", run_id=run_id)(exc)
        raise exc
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="recommendation_positions", record_id=pos.id, action="CREATE",
        mandate_id=mandate_id, new_value=legacy_warning)
    db.commit()
    db.refresh(pos)
    response = RecommendationPositionResponse.model_validate(pos)
    return response.model_copy(update={"warnings": [legacy_warning] if legacy_warning else []})


# ── Dashboard ──────────────────────────────────────────────────────────────────

@recommendations_router.get("/mandates/{mandate_id}/recommendations/{run_id}/holdings",
                             response_model=list[RecommendationHoldingResponse])
def list_holdings(
    mandate_id: str, run_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    _get_recommendation_run_or_404(mandate_id, run_id, db, current_user)
    return db.query(RecommendationHolding).filter(
        RecommendationHolding.run_id == run_id,
        RecommendationHolding.deleted_at.is_(None)
    ).order_by(RecommendationHolding.updated_at.desc()).all()


# Red-Team 2026-10-28 Befund 2: Holdings eines abgeloesten Laufs sind nie
# IST-Quelle (services/portfolio_engine_live_rebalancing.py::
# current_run_holdings); Aenderungen daran werden abgelehnt statt still
# wirkungslos oder irrefuehrend gespeichert.
_HOLDINGS_LOCKED_RUN_STATUSES = ("Superseded", "Rejected")


def _reject_holding_edit_on_superseded_run(run: RecommendationRun) -> None:
    if run.result_status in _HOLDINGS_LOCKED_RUN_STATUSES:
        raise HTTPException(status_code=409, detail={
            "reason_code": "HOLDINGS_RUN_SUPERSEDED",
            "message": (
                f"Der Lauf hat den Status '{run.result_status}' und ist nicht mehr der "
                "aktuelle Lauf: Bestaende bitte im aktuellen Lauf erfassen."
            ),
            "result_status": run.result_status,
        })


@recommendations_router.put("/mandates/{mandate_id}/recommendations/{run_id}/positions/{position_id}/holding",
                             response_model=RecommendationHoldingResponse)
def upsert_position_holding(
    mandate_id: str, run_id: str, position_id: str,
    body: RecommendationHoldingUpsert,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor)
):
    run = _get_recommendation_run_or_404(mandate_id, run_id, db, current_user)
    _reject_holding_edit_on_superseded_run(run)
    position = db.query(RecommendationPosition).filter(
        RecommendationPosition.id == position_id,
        RecommendationPosition.run_id == run_id
    ).first()
    if not position:
        raise HTTPException(status_code=404, detail="Empfehlungsposition nicht gefunden")
    now = _now()
    payload = body.model_dump(exclude_unset=True)
    if "as_of_date" in payload:
        payload["as_of_date"] = _normalize_holding_date(payload.get("as_of_date"))
    # A1205e A2: dieselbe Holding, die die Leser waehlen (Inhalt/Kennung, nie updated_at).
    holding = next(iter(holding_selection_order(db.query(RecommendationHolding).filter(
        RecommendationHolding.run_id == run_id,
        RecommendationHolding.recommendation_position_id == position_id,
        RecommendationHolding.deleted_at.is_(None)
    ).all())), None)
    if holding:
        for field in _HOLDING_MUTABLE_FIELDS:
            if field in payload:
                setattr(holding, field, payload[field])
        holding.updated_at = now
        action = "UPDATE"
    else:
        holding = RecommendationHolding(
            id=new_uuid(),
            run_id=run_id,
            recommendation_position_id=position_id,
            product_id=position.product_id,
            created_at=now,
            updated_at=now,
            **payload
        )
        db.add(holding)
        action = "CREATE"
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="recommendation_holdings", record_id=holding.id, action=action,
        mandate_id=mandate_id, client_id=run.client_id)
    db.commit()
    db.refresh(holding)
    return holding


@recommendations_router.delete("/mandates/{mandate_id}/recommendations/{run_id}/positions/{position_id}/holding",
                                status_code=204)
def delete_position_holding(
    mandate_id: str, run_id: str, position_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor)
):
    run = _get_recommendation_run_or_404(mandate_id, run_id, db, current_user)
    _reject_holding_edit_on_superseded_run(run)
    # A1205e A2: dieselbe Holding, die die Leser waehlen (Inhalt/Kennung, nie updated_at).
    holding = next(iter(holding_selection_order(db.query(RecommendationHolding).filter(
        RecommendationHolding.run_id == run_id,
        RecommendationHolding.recommendation_position_id == position_id,
        RecommendationHolding.deleted_at.is_(None)
    ).all())), None)
    if not holding:
        raise HTTPException(status_code=404, detail="Holding nicht gefunden")
    holding.deleted_at = _now()
    holding.updated_at = holding.deleted_at
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="recommendation_holdings", record_id=holding.id, action="DELETE",
        mandate_id=mandate_id, client_id=run.client_id)
    db.commit()


@dashboard_router.get("/summary")
def dashboard_summary(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Aggregated dashboard: all clients with wealth, active alerts count.

    SECURITY (Mandanten-Trennung): KEIN ungescopter Admin-Zweig mehr. Auch
    globale Admins laufen ueber get_accessible_client_ids/-mandate_ids — diese
    ueberspringen den advisor_id-Filter, wenden aber IMMER den Tenant-Filter an.
    Ein Firma-A-Admin sieht so alle Clients SEINES Tenants, aber nie fremde.
    (Legacy-Admin ohne tenant_id: Tier-1-Single-Tenant, sieht weiter alles.)
    """
    client_ids = get_accessible_client_ids(db, current_user)
    mandate_ids = get_accessible_mandate_ids(db, current_user)
    if not client_ids:
        return {
            "clients": [],
            "active_alerts": 0,
            "total_clients": 0,
        }
    summary_stmt = text(
        "SELECT * FROM v_client_wealth_summary WHERE client_id IN :client_ids ORDER BY client_name"
    ).bindparams(bindparam("client_ids", expanding=True))
    rows = db.execute(summary_stmt, {"client_ids": client_ids}).fetchall()
    if mandate_ids:
        trigger_stmt = text(
            "SELECT COUNT(*) FROM v_active_triggers WHERE status IN :active_statuses AND mandate_id IN :mandate_ids"
        ).bindparams(
            bindparam("active_statuses", expanding=True),
            bindparam("mandate_ids", expanding=True),
        )
        trigger_count = db.execute(
            trigger_stmt,
            {"active_statuses": ACTIVE_TRIGGER_STATUS_VALUES, "mandate_ids": mandate_ids},
        ).scalar()
    else:
        trigger_count = 0
    clients = [dict(r._mapping) for r in rows]
    # K1 / CK-01: Betraege nicht aus der View (nominale Mischsumme), sondern je
    # Kunde ueber die strikte FX-Basis; FX-Block nur fuer diesen Kunden.
    from services.advisory_report import apply_fx_wealth_totals

    apply_fx_wealth_totals(db, clients, tenant_id=getattr(current_user, "tenant_id", None))
    return {
        "clients": clients,
        "active_alerts": trigger_count,
        "total_clients": len(clients),
    }


@dashboard_router.get("/active-triggers")
def active_triggers(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    # SECURITY (Mandanten-Trennung): kein ungescopter Admin-Zweig — alle laufen
    # ueber get_accessible_mandate_ids (tenant-gefiltert, advisor-Filter fuer
    # Admins uebersprungen).
    mandate_ids = get_accessible_mandate_ids(db, current_user)
    if not mandate_ids:
        return []
    stmt = text(
        "SELECT * FROM v_active_triggers WHERE mandate_id IN :mandate_ids"
    ).bindparams(bindparam("mandate_ids", expanding=True))
    rows = db.execute(stmt, {"mandate_ids": mandate_ids}).fetchall()
    return [dict(r._mapping) for r in rows]


# ===========================================================================
# AUDIT-2026-11 T1 (Audit 05 §4.1/§4.2, Entscheide T-E1..T-E3):
# Nachhaltigkeits- und Ausschlussnachweise je Produkt, Hausstandard je Tenant.
#
# - Jeder Nachweis entsteht als Entwurf (Erfassen oder Import) und zaehlt erst
#   nach der Vier-Augen-Freigabe durch eine andere Person (sonst 409).
# - Plattform-Nachweise (tenant_id NULL, nur fuer globale Katalogfonds) darf
#   in Multi-Tenant nur super_admin anlegen, aendern, freigeben oder
#   zurueckziehen (R3, gleiche Regel wie _may_write_global_catalog); ein
#   Tenant-Admin bekommt 403. Tenant-Nachweise sind ein Overlay und nur fuer
#   den eigenen Tenant sichtbar.
# - Keine Engine-Wirkung in T1: die Auswertung
#   services/product_eligibility_governance.py::is_criterion_satisfied wird
#   erst in T3 verdrahtet.
# Eigener, am Dateiende abgegrenzter Abschnitt (Konfliktflaeche zu #855/#861
# klein halten); Importe auf Modulebene, keine neuen Module (Ratschen).
# ===========================================================================

from models.product_eligibility import (  # noqa: E402
    SFDR_CLASSIFICATION_VALUES,
    SUSTAINABILITY_CATEGORIES,
    SUSTAINABILITY_CLIENT_SOURCE_LABELS,
    SUSTAINABILITY_DEFAULT_THRESHOLDS_BPS,
    SUSTAINABILITY_EVIDENCE_VALIDITY_MONTHS,
    SUSTAINABILITY_KINDS_BY_CATEGORY,
    SUSTAINABILITY_SOURCE_TYPES,
    SUSTAINABILITY_STATUSES,
    ProductSustainabilityAttribute,
    ProductEvidenceItem,
)
from schemas.review import (  # noqa: E402
    ProductSustainabilityApprovalRequest,
    ProductSustainabilityApprovalResponse,
    ProductSustainabilityAttributeCreate,
    ProductSustainabilityAttributeImportItem,
    ProductSustainabilityAttributeImportRequest,
    ProductSustainabilityAttributeResponse,
    ProductSustainabilityAttributeUpdate,
    ProductSustainabilityBatchApprovalRequest,
    ProductSustainabilityImportResponse,
    ProductSustainabilityImportResultItem,
    ProductSustainabilityRetireRequest,
    SustainabilityCatalogResponse,
    SustainabilityStandardsResponse,
    SustainabilityStandardUpdate,
)
from services.product_eligibility_governance import (  # noqa: E402
    MIN_ATTESTATION_REASON_LENGTH,
    RuleApprovalConflict,
    SustainabilityAttributeConflict,
    approve_sustainability_attribute,
    approve_sustainability_standard,
    criterion_type as sustainability_criterion_type,
    effective_sustainability_threshold,
    evaluate_criterion,
    client_source_label_text,
    default_client_source_label,
    default_evidence_valid_until,
    discard_pending_sustainability_standard,
    effective_sustainability_standard,
    effective_sustainability_standards,
    reset_sustainability_standard,
    set_sustainability_standard,
    evidence_status as sustainability_evidence_status,
    retire_sustainability_attribute,
    sustainability_attribute_errors,
    sustainability_attribute_visible_to_tenant,
    sustainability_standard_categories,
    tenant_approver_ids,
)

GLOBAL_SUSTAINABILITY_WRITE_FORBIDDEN_DETAIL = (
    "Plattform-Nachweise globaler Katalogfonds gelten fuer alle Verwaltungen und koennen hier "
    "nicht geaendert werden. Erfassen Sie fuer Ihre Verwaltung einen eigenen Nachweis (Scope 'tenant')."
)

_SUSTAINABILITY_CSV_FIELDS = (
    "product_id", "isin", "scope", "category", "kind",
    "revenue_threshold_bps", "measured_exposure_bps", "value",
    "source_type", "source_reference", "source_provider", "source_retrieved_on",
    "source_document_title", "source_document_version", "source_document_date", "source_document_sha256",
    "client_source_label",
    "as_of", "valid_until", "note",
)
_SUSTAINABILITY_EXPORT_EXTRA_FIELDS = (
    "id", "status", "evidence_status", "created_by", "created_at", "approved_by", "approved_at",
    "approval_mode", "retired_at", "supersedes_id",
)
_SUSTAINABILITY_EDITABLE_FIELDS = (
    "revenue_threshold_bps", "measured_exposure_bps", "value", "source_type", "source_reference",
    "source_provider", "source_retrieved_on", "source_document_title", "source_document_version",
    "source_document_date", "source_document_sha256", "client_source_label", "as_of", "valid_until", "note",
)


def _sustainability_csv_cell(value) -> str:
    """CSV-Zelle gegen Formel-Injection schuetzen (gemeinsame Regel N-861-4)."""
    return "" if value is None else _csv_safe_cell(str(value))


def _sustainability_response(attribute: ProductSustainabilityAttribute) -> ProductSustainabilityAttributeResponse:
    data = {column.name: getattr(attribute, column.name) for column in ProductSustainabilityAttribute.__table__.columns}
    data["scope"] = "global" if attribute.tenant_id is None else "tenant"
    data["evidence_status"] = sustainability_evidence_status(attribute)
    data["client_source_label_text"] = client_source_label_text(attribute.client_source_label)
    return ProductSustainabilityAttributeResponse(**data)


def _visible_sustainability_query(db: Session, tenant_id: str):
    return db.query(ProductSustainabilityAttribute).filter(or_(
        ProductSustainabilityAttribute.tenant_id.is_(None),
        ProductSustainabilityAttribute.tenant_id == tenant_id,
    ))


def _get_sustainability_attribute_or_404(
    attribute_id: str, db: Session, current_user: User, *, for_write: bool,
) -> ProductSustainabilityAttribute:
    attribute = db.get(ProductSustainabilityAttribute, attribute_id)
    tenant_id = _resolve_tenant_id_for_user(current_user)
    if attribute is None or not sustainability_attribute_visible_to_tenant(attribute, tenant_id):
        raise HTTPException(status_code=404, detail="Nachhaltigkeitsnachweis nicht gefunden")
    if for_write and attribute.tenant_id is None and not _may_write_global_catalog(current_user):
        raise HTTPException(status_code=403, detail=GLOBAL_SUSTAINABILITY_WRITE_FORBIDDEN_DETAIL)
    return attribute


def _sustainability_values(body) -> dict:
    values = body.model_dump()
    for name in ("as_of", "valid_until", "source_retrieved_on", "source_document_date"):
        if values.get(name) is not None:
            values[name] = values[name].isoformat()
    return values


def _create_sustainability_attribute(
    db: Session, current_user: User, product: Product, body: ProductSustainabilityAttributeCreate, now: str,
) -> ProductSustainabilityAttribute:
    """Gemeinsamer Pfad fuer Erfassen und Import (HTTPException bei Fehlern)."""
    tenant_id = _resolve_tenant_id_for_user(current_user)
    if body.scope == "global":
        if product.tenant_id is not None:
            raise HTTPException(
                status_code=422,
                detail="Plattform-Nachweise gibt es nur fuer globale Katalogfonds; eigene Fonds tragen Tenant-Nachweise.",
            )
        if not _may_write_global_catalog(current_user):
            raise HTTPException(status_code=403, detail=GLOBAL_SUSTAINABILITY_WRITE_FORBIDDEN_DETAIL)
        attribute_tenant_id = None
    else:
        if product.tenant_id is not None and str(product.tenant_id) != str(tenant_id):
            raise HTTPException(status_code=404, detail="Produkt nicht gefunden")
        attribute_tenant_id = tenant_id
    values = _sustainability_values(body)
    if values.get("valid_until") is None:
        values["valid_until"] = default_evidence_valid_until(body.as_of).isoformat()
    errors = sustainability_attribute_errors(values)
    # N-863-8: immer aus dem Quellentyp abgeleitet (eine abweichende Angabe ist oben 422).
    values["client_source_label"] = default_client_source_label(values.get("source_type"))
    if errors:
        raise HTTPException(status_code=422, detail=" ".join(errors))
    duplicate = db.query(ProductSustainabilityAttribute.id).filter(
        ProductSustainabilityAttribute.product_id == product.id,
        ProductSustainabilityAttribute.category == values["category"],
        ProductSustainabilityAttribute.kind == values["kind"],
        ProductSustainabilityAttribute.as_of == values["as_of"],
        ProductSustainabilityAttribute.status != "retired",
        (ProductSustainabilityAttribute.tenant_id.is_(None) if attribute_tenant_id is None
         else ProductSustainabilityAttribute.tenant_id == attribute_tenant_id),
    ).first()
    if duplicate is not None:
        raise HTTPException(
            status_code=409,
            detail=(f"Fuer dieses Produkt besteht bereits ein Nachweis {values['category']}/{values['kind']} "
                    f"mit Stichtag {values['as_of']} (Entwurf bearbeiten oder Nachweis zurueckziehen)."),
        )
    attribute = ProductSustainabilityAttribute(
        id=new_uuid(), product_id=product.id, tenant_id=attribute_tenant_id,
        category=values["category"], kind=values["kind"],
        revenue_threshold_bps=values.get("revenue_threshold_bps"),
        measured_exposure_bps=values.get("measured_exposure_bps"),
        value=values.get("value"), source_type=values["source_type"],
        source_reference=values["source_reference"], source_provider=values.get("source_provider"),
        source_retrieved_on=values.get("source_retrieved_on"),
        source_document_title=values.get("source_document_title"),
        source_document_version=values.get("source_document_version"),
        source_document_date=values.get("source_document_date"),
        source_document_sha256=values.get("source_document_sha256"),
        client_source_label=values.get("client_source_label"), as_of=values["as_of"],
        valid_until=values["valid_until"], status="draft", note=values.get("note"),
        created_by=current_user.id, created_at=now, updated_at=now,
    )
    db.add(attribute)
    db.flush()
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="product_sustainability_attributes", record_id=attribute.id, action="CREATE",
        new_value=(f"product={product.id};scope={body.scope};category={attribute.category};kind={attribute.kind};"
                   f"source_type={attribute.source_type};as_of={attribute.as_of};valid_until={attribute.valid_until}"))
    return attribute


@products_router.get("/sustainability/catalog", response_model=SustainabilityCatalogResponse)
def get_sustainability_catalog(current_user: User = Depends(require_staff)):
    """Kategorien, zulaessige Arten, Quellentypen und Haus-Defaults (T-E1)."""
    standard_categories = set(sustainability_standard_categories())
    return SustainabilityCatalogResponse(
        categories=[
            {
                "category": category,
                "criterion_type": sustainability_criterion_type(category),
                "kinds": list(SUSTAINABILITY_KINDS_BY_CATEGORY[category]),
                "default_threshold_bps": SUSTAINABILITY_DEFAULT_THRESHOLDS_BPS.get(category),
                "has_house_standard": category in standard_categories,
            }
            for category in SUSTAINABILITY_CATEGORIES
        ],
        source_types=list(SUSTAINABILITY_SOURCE_TYPES),
        statuses=list(SUSTAINABILITY_STATUSES),
        sfdr_values=list(SFDR_CLASSIFICATION_VALUES),
        evidence_validity_months=SUSTAINABILITY_EVIDENCE_VALIDITY_MONTHS,
        client_source_labels=dict(SUSTAINABILITY_CLIENT_SOURCE_LABELS),
    )


@products_router.get("/sustainability/standards", response_model=SustainabilityStandardsResponse)
def get_sustainability_standards(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_staff),
):
    """Hausstandard der eigenen Verwaltung: Default (T-E1), Tenant-Wert, wirksam."""
    tenant_id = _resolve_tenant_id_for_user(current_user)
    return SustainabilityStandardsResponse(tenant_id=tenant_id, items=effective_sustainability_standards(db, tenant_id))


def _get_standard_category_or_422(category: str) -> str:
    if category not in sustainability_standard_categories():
        raise HTTPException(
            status_code=422,
            detail=f"Fuer {category!r} gibt es keinen Hausstandard (nur Umsatz- und Verhaltenskriterien).",
        )
    return category


def _standard_label(item: dict) -> str:
    if item["is_disabled"]:
        return "tenant:disabled"
    prefix = "tenant" if item["is_overridden"] else "default"
    return f"{prefix}:{item['effective_threshold_bps']}"


def _log_standard_change(db: Session, current_user: User, tenant_id: str, category: str, record_id: str,
                         before: dict, requested: str, change: str) -> None:
    """N-863-5: Modus wahrheitsgemaess im Audit (tightening | relaxation_draft)."""
    mode = "tightening" if change == "tightening" else "relaxation_draft"
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="sustainability_exclusion_standards", record_id=record_id, action="UPDATE",
        field_name=f"{category}.max_revenue_threshold_bps", old_value=_standard_label(before),
        new_value=f"{requested};mode={mode}" if mode == "tightening"
        else f"pending:{requested};mode={mode};vier_augen_erforderlich", tenant_id=tenant_id)


def _standards_response(db: Session, tenant_id: str) -> SustainabilityStandardsResponse:
    return SustainabilityStandardsResponse(tenant_id=tenant_id, items=effective_sustainability_standards(db, tenant_id))


@products_router.put("/sustainability/standards/{category}", response_model=SustainabilityStandardsResponse)
def set_sustainability_standard_endpoint(
    category: str,
    body: SustainabilityStandardUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Hausschwelle der eigenen Verwaltung setzen (neue Version, auditiert).

    H-1/N-863-5: Richtung relativ zur GELTENDEN Version. Verschaerfung wirkt
    sofort; Lockerung (hoehere Schwelle als die geltende oder Kategorie
    deaktiviert) entsteht als Entwurf (``pending``) und wirkt erst nach der
    Vier-Augen-Freigabe (POST .../approve). Unveraendert -> keine neue
    Version. UN Global Compact kennt keine Umsatzschwelle (null)."""
    _get_standard_category_or_422(category)
    ctype = sustainability_criterion_type(category)
    if ctype == "conduct" and body.max_revenue_threshold_bps is not None:
        raise HTTPException(status_code=422, detail="UN Global Compact hat keine Umsatzschwelle (null setzen).")
    if ctype == "revenue_threshold" and body.max_revenue_threshold_bps is None and not body.is_disabled:
        raise HTTPException(status_code=422, detail="Schwelle (max_revenue_threshold_bps) fehlt.")
    tenant_id = _resolve_tenant_id_for_user(current_user)
    before = effective_sustainability_standard(db, tenant_id, category)
    row, change = set_sustainability_standard(
        db, tenant_id=tenant_id, category=category,
        threshold=None if body.is_disabled and ctype == "conduct" else body.max_revenue_threshold_bps,
        disabled=body.is_disabled, note=(body.note or "").strip() or None,
        actor_id=current_user.id, now=_now(),
    )
    if row is None:
        return _standards_response(db, tenant_id)  # unveraendert, keine neue Version
    requested = "tenant:disabled" if body.is_disabled else f"tenant:{body.max_revenue_threshold_bps}"
    _log_standard_change(db, current_user, tenant_id, category, row.id, before, requested, change)
    db.commit()
    return _standards_response(db, tenant_id)


@products_router.post("/sustainability/standards/{category}/approve", response_model=SustainabilityStandardsResponse)
def approve_sustainability_standard_endpoint(
    category: str,
    body: ProductSustainabilityApprovalRequest | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Vier-Augen-Freigabe einer offenen Lockerung: 409, wenn die Person, die
    sie beantragt hat, selbst freigibt (Einzelberater-Ausnahme wie bei den
    Eignungsregeln); 409 auch ohne offenen Entwurf."""
    _get_standard_category_or_422(category)
    body = body or ProductSustainabilityApprovalRequest()
    tenant_id = _resolve_tenant_id_for_user(current_user)
    before = effective_sustainability_standard(db, tenant_id, category)
    try:
        row, previous = approve_sustainability_standard(
            db, tenant_id=tenant_id, category=category, approver_id=current_user.id, now=_now(),
            single_approver_attestation=body.single_approver_attestation,
            attestation_reason=body.attestation_reason,
        )
    except LookupError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except RuleApprovalConflict as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    after = effective_sustainability_standard(db, tenant_id, category)
    audit_value = f"{_standard_label(after)};mode=relaxation_approved;approval_mode={row.approval_mode}"
    if previous is not None:
        audit_value += f";superseded={previous.id}"
    if row.approval_mode == "single_approver_attested":
        audit_value += f";attestation_reason={(body.attestation_reason or '').strip()}"
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="sustainability_exclusion_standards", record_id=row.id, action="UPDATE",
        field_name=f"{category}.max_revenue_threshold_bps", old_value=_standard_label(before),
        new_value=audit_value, tenant_id=tenant_id)
    db.commit()
    return _standards_response(db, tenant_id)


@products_router.delete("/sustainability/standards/{category}/pending", response_model=SustainabilityStandardsResponse)
def discard_sustainability_standard_endpoint(
    category: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Offene Lockerung verwerfen (auditiert)."""
    _get_standard_category_or_422(category)
    tenant_id = _resolve_tenant_id_for_user(current_user)
    draft = discard_pending_sustainability_standard(
        db, tenant_id=tenant_id, category=category, actor_id=current_user.id, now=_now(),
    )
    if draft is not None:
        log(db, user_id=current_user.id, user_name=current_user.full_name,
            table_name="sustainability_exclusion_standards", record_id=draft.id, action="UPDATE",
            field_name=f"{category}.pending", old_value="draft", new_value="retired;verworfen", tenant_id=tenant_id)
        db.commit()
    return _standards_response(db, tenant_id)


@products_router.delete("/sustainability/standards/{category}", response_model=SustainabilityStandardsResponse)
def reset_sustainability_standard_endpoint(
    category: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Zurueck auf den Haus-Default (T-E1), auditiert. N-863-5: ist die
    geltende Version strenger als der Default, entsteht ein Entwurf
    (Vier-Augen-Freigabe); sonst wirkt der Reset sofort."""
    _get_standard_category_or_422(category)
    tenant_id = _resolve_tenant_id_for_user(current_user)
    before = effective_sustainability_standard(db, tenant_id, category)
    row, change = reset_sustainability_standard(
        db, tenant_id=tenant_id, category=category, actor_id=current_user.id, now=_now(),
    )
    default_label = f"default:{SUSTAINABILITY_DEFAULT_THRESHOLDS_BPS[category]}"
    if row is not None and change == "draft_withdrawn":
        # E-2: ohne geltende Version zieht der Reset die offene Lockerung zurueck.
        log(db, user_id=current_user.id, user_name=current_user.full_name,
            table_name="sustainability_exclusion_standards", record_id=row.id, action="UPDATE",
            field_name=f"{category}.pending", old_value="draft", new_value="retired;mode=relaxation_withdrawn",
            tenant_id=tenant_id)
        db.commit()
    elif row is not None and change != "unchanged":
        _log_standard_change(db, current_user, tenant_id, category, row.id, before, default_label, change)
        db.commit()
    elif row is not None:
        log(db, user_id=current_user.id, user_name=current_user.full_name,
            table_name="sustainability_exclusion_standards", record_id=row.id, action="UPDATE",
            field_name=f"{category}.max_revenue_threshold_bps", old_value=_standard_label(before),
            new_value=f"{default_label};mode=unchanged", tenant_id=tenant_id)
        db.commit()
    return _standards_response(db, tenant_id)


@products_router.get("/sustainability/attributes", response_model=list[ProductSustainabilityAttributeResponse])
def list_sustainability_attributes(
    status: str | None = Query(default=None),
    category: str | None = Query(default=None),
    product_id: str | None = Query(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_staff),
):
    """Alle fuer die eigene Verwaltung sichtbaren Nachweise (Plattform +
    eigener Tenant), z. B. ``status=draft`` als Freigabe-Warteschlange."""
    query = _visible_sustainability_query(db, _resolve_tenant_id_for_user(current_user))
    if status:
        query = query.filter(ProductSustainabilityAttribute.status == status)
    if category:
        query = query.filter(ProductSustainabilityAttribute.category == category)
    if product_id:
        query = query.filter(ProductSustainabilityAttribute.product_id == product_id)
    rows = query.order_by(
        ProductSustainabilityAttribute.product_id, ProductSustainabilityAttribute.category,
        ProductSustainabilityAttribute.as_of.desc(), ProductSustainabilityAttribute.id,
    ).all()
    return [_sustainability_response(row) for row in rows]


def _sustainability_import_item(
    db: Session, current_user: User, row_number: int, item: ProductSustainabilityAttributeImportItem, now: str,
) -> ProductSustainabilityImportResultItem:
    tenant_id = _resolve_tenant_id_for_user(current_user)
    product = None
    if item.product_id:
        try:
            product = _get_product_or_404(item.product_id, db, current_user)
        except HTTPException:
            product = None
    elif item.isin:
        product = _active_products_query(db, tenant_id=tenant_id).filter(Product.isin == item.isin.upper()).first()
    if product is None or (item.isin and product.isin and product.isin != item.isin.upper()):
        return ProductSustainabilityImportResultItem(
            row=row_number, status="failed", product_id=item.product_id, error="Produkt nicht gefunden",
        )
    savepoint = db.begin_nested()
    try:
        body = ProductSustainabilityAttributeCreate(**item.model_dump(exclude={"product_id", "isin"}))
        attribute = _create_sustainability_attribute(db, current_user, product, body, now)
    except HTTPException as exc:
        savepoint.rollback()
        return ProductSustainabilityImportResultItem(
            row=row_number, status="failed", product_id=product.id, error=str(exc.detail),
        )
    except IntegrityError as exc:
        savepoint.rollback()
        # RC-CH-1-F1: eine CHECK-Verletzung ist kein Duplikat; die Zeile scheitert
        # mit eigenem Grund (ohne Werte), der Import der uebrigen Zeilen laeuft weiter.
        if is_check_constraint_violation(exc):
            return ProductSustainabilityImportResultItem(
                row=row_number, status="failed", product_id=product.id,
                error="Wert ausserhalb des zulaessigen Wertebereichs",
            )
        return ProductSustainabilityImportResultItem(
            row=row_number, status="failed", product_id=product.id, error="Nachweis existiert bereits",
        )
    savepoint.commit()
    return ProductSustainabilityImportResultItem(
        row=row_number, status="created", attribute_id=attribute.id, product_id=product.id,
    )


def _sustainability_import_response(items: list[ProductSustainabilityImportResultItem]) -> ProductSustainabilityImportResponse:
    created = sum(1 for item in items if item.status == "created")
    return ProductSustainabilityImportResponse(
        processed=len(items), created=created, failed=len(items) - created, items=items,
    )


@products_router.post(
    "/sustainability/attributes/import", response_model=ProductSustainabilityImportResponse, status_code=201,
)
def import_sustainability_attributes(
    body: ProductSustainabilityAttributeImportRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """JSON-Import. Jede Zeile wird als ENTWURF angelegt (nie direkt
    freigegeben); die Freigabe erfolgt danach durch eine andere Person
    (Vier-Augen, POST .../approve). Fehlerhafte Zeilen werden einzeln
    gemeldet, gueltige trotzdem angelegt."""
    now = _now()
    items = [
        _sustainability_import_item(db, current_user, index, item, now)
        for index, item in enumerate(body.attributes, start=1)
    ]
    db.commit()
    return _sustainability_import_response(items)


def _decode_csv_upload(raw_bytes: bytes) -> str:
    """CSV-Upload als Text (H-282 §8: CSV nur UTF-8).

    Excel unter Windows speichert «CSV (Trennzeichen-getrennt)» als
    Windows-1252, «Unicode-Text» als UTF-16 mit BOM. Reihenfolge: UTF-16 nur
    mit BOM, sonst UTF-8 (mit/ohne BOM), sonst Windows-1252. Steuerzeichen
    ausser Tab/Zeilenumbruch nach der Dekodierung gelten als falsche
    Kodierung (422 statt verstuemmelter Texte).
    """
    if raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff")):
        candidates = ("utf-16",)
    else:
        candidates = ("utf-8-sig", "cp1252")
    for encoding in candidates:
        try:
            text = raw_bytes.decode(encoding)
        except UnicodeDecodeError:
            continue
        if not any(ord(ch) < 32 and ch not in "\t\r\n" for ch in text):
            return text
    raise HTTPException(
        status_code=422,
        detail="CSV-Datei: Kodierung nicht erkannt (erlaubt: UTF-8, UTF-16 mit BOM, Windows-1252/Excel).",
    )


@products_router.post(
    "/sustainability/attributes/import/csv", response_model=ProductSustainabilityImportResponse, status_code=201,
)
def import_sustainability_attributes_csv(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """CSV-Import (Komma/Semikolon/Tab, UTF-8/UTF-16/Excel-Windows-1252, Kopfzeile = Spaltennamen des
    Exports). Wie der JSON-Import: nur Entwuerfe, Fehler je Zeile."""
    raw_bytes = file.file.read(_PRODUCT_IMPORT_MAX_FILE_BYTES + 1)
    if len(raw_bytes) > _PRODUCT_IMPORT_MAX_FILE_BYTES:
        raise HTTPException(
            status_code=413, detail=f"CSV-Datei zu gross (max. {_PRODUCT_IMPORT_MAX_FILE_BYTES // 1024} KB)",
        )
    text_content = _decode_csv_upload(raw_bytes)
    try:
        dialect = csv.Sniffer().sniff(text_content[:2048], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(text_content), dialect=dialect)
    if not reader.fieldnames:
        raise HTTPException(status_code=422, detail="CSV-Datei hat keine Kopfzeile")
    rows = []
    for raw in reader:
        normalized = {}
        for key, value in raw.items():
            field = str(key or "").strip().lower()
            if field in _SUSTAINABILITY_CSV_FIELDS:
                # Schutz-Apostroph eines eigenen Exports wieder entfernen
                # (Export -> Import verlustfrei, gleiche Regel wie N-861-4).
                value = _csv_unescape_cell(value.strip()) if isinstance(value, str) else value
                normalized[field] = value if value else None
        rows.append(normalized)
    if not rows:
        raise HTTPException(status_code=422, detail="CSV-Datei enthaelt keine Datenzeilen")
    if len(rows) > _PRODUCT_IMPORT_MAX_ROWS:
        raise HTTPException(status_code=422, detail=f"Maximal {_PRODUCT_IMPORT_MAX_ROWS} Zeilen pro Import")
    now = _now()
    items = []
    for index, row in enumerate(rows, start=1):
        if row.get("scope") is None:
            row.pop("scope", None)
        try:
            item = ProductSustainabilityAttributeImportItem.model_validate(row)
        except ValidationError as exc:
            items.append(ProductSustainabilityImportResultItem(
                row=index, status="failed", product_id=row.get("product_id"), error=_format_validation_error(exc),
            ))
            continue
        items.append(_sustainability_import_item(db, current_user, index, item, now))
    db.commit()
    return _sustainability_import_response(items)


@products_router.get("/sustainability/attributes/export")
def export_sustainability_attributes(
    format: str = Query(default="csv", pattern="^(csv|json)$"),
    status: str | None = Query(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Export der sichtbaren Nachweise (Plattform + eigener Tenant). Die
    ersten Spalten entsprechen dem Import; leerer Export = CSV-Vorlage."""
    query = _visible_sustainability_query(db, _resolve_tenant_id_for_user(current_user))
    if status:
        query = query.filter(ProductSustainabilityAttribute.status == status)
    rows = query.order_by(
        ProductSustainabilityAttribute.product_id, ProductSustainabilityAttribute.category,
        ProductSustainabilityAttribute.as_of.desc(), ProductSustainabilityAttribute.id,
    ).all()
    isins = {
        product.id: product.isin
        for product in db.query(Product).filter(Product.id.in_({row.product_id for row in rows})).all()
    } if rows else {}
    records = []
    for row in rows:
        data = _sustainability_response(row).model_dump()
        data["isin"] = isins.get(row.product_id)
        records.append(data)
    if format == "json":
        return {"attributes": records}
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    header = _SUSTAINABILITY_CSV_FIELDS + _SUSTAINABILITY_EXPORT_EXTRA_FIELDS
    writer.writerow(header)
    for record in records:
        writer.writerow([_sustainability_csv_cell(record.get(name)) for name in header])
    return Response(
        content=buffer.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=nachhaltigkeitsnachweise.csv"},
    )


@products_router.post(
    "/sustainability/attributes/approve", response_model=ProductSustainabilityApprovalResponse,
)
def approve_sustainability_attributes_batch(
    body: ProductSustainabilityBatchApprovalRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Sammelfreigabe (z. B. nach einem Import). Alles oder nichts: ein
    Vier-Augen-Verstoss oder ein ungueltiger Entwurf -> 409, nichts wird
    freigegeben."""
    return _approve_sustainability(db, current_user, list(dict.fromkeys(body.attribute_ids)), body)


@products_router.post(
    "/sustainability/attributes/{attribute_id}/approve", response_model=ProductSustainabilityApprovalResponse,
)
def approve_sustainability_attribute_endpoint(
    attribute_id: str,
    body: ProductSustainabilityApprovalRequest | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Vier-Augen-Freigabe eines Entwurfs: 409, wenn die erfassende Person
    selbst freigibt (Einzelberater-Ausnahme wie bei den Eignungsregeln);
    403 fuer Plattform-Nachweise ohne Plattform-Recht."""
    return _approve_sustainability(db, current_user, [attribute_id], body or ProductSustainabilityApprovalRequest())


def _approve_sustainability(db: Session, current_user: User, attribute_ids: list[str], body) -> ProductSustainabilityApprovalResponse:
    tenant_id = _resolve_tenant_id_for_user(current_user)
    approved: list[str] = []
    retired: list[str] = []
    modes: set[str] = set()
    now = _now()
    try:
        for attribute_id in attribute_ids:
            _get_sustainability_attribute_or_404(attribute_id, db, current_user, for_write=True)
            attribute, previous = approve_sustainability_attribute(
                db, attribute_id=attribute_id, approver_id=current_user.id, tenant_id=tenant_id, now=now,
                single_approver_attestation=body.single_approver_attestation,
                attestation_reason=body.attestation_reason,
            )
            approved.append(attribute.id)
            modes.add(attribute.approval_mode)
            for old in previous:
                retired.append(old.id)
                log(db, user_id=current_user.id, user_name=current_user.full_name,
                    table_name="product_sustainability_attributes", record_id=old.id, action="UPDATE",
                    field_name="status", old_value="approved", new_value=f"retired;superseded_by={attribute.id}")
            audit_value = f"approved;approval_mode={attribute.approval_mode}"
            if attribute.approval_mode == "single_approver_attested":
                audit_value += f";attestation_reason={(body.attestation_reason or '').strip()}"
            log(db, user_id=current_user.id, user_name=current_user.full_name,
                table_name="product_sustainability_attributes", record_id=attribute.id, action="UPDATE",
                field_name="status", old_value="draft", new_value=audit_value)
    except HTTPException:
        db.rollback()
        raise
    except LookupError:
        db.rollback()
        raise HTTPException(status_code=404, detail="Nachhaltigkeitsnachweis nicht gefunden")
    except RuleApprovalConflict as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    db.commit()
    return ProductSustainabilityApprovalResponse(
        approved_ids=approved, retired_ids=retired, approval_mode=",".join(sorted(modes)),
    )


@products_router.post(
    "/sustainability/attributes/{attribute_id}/retire", response_model=ProductSustainabilityAttributeResponse,
)
def retire_sustainability_attribute_endpoint(
    attribute_id: str,
    body: ProductSustainabilityRetireRequest | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Freigegebenen Nachweis zurueckziehen; er zaehlt danach nie mehr."""
    _get_sustainability_attribute_or_404(attribute_id, db, current_user, for_write=True)
    try:
        attribute = retire_sustainability_attribute(
            db, attribute_id=attribute_id, actor_id=current_user.id,
            tenant_id=_resolve_tenant_id_for_user(current_user), now=_now(),
        )
    except SustainabilityAttributeConflict as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    reason = ((body.reason if body else None) or "").strip()
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="product_sustainability_attributes", record_id=attribute.id, action="UPDATE",
        field_name="status", old_value="approved", new_value=f"retired;reason={reason}" if reason else "retired")
    db.commit()
    return _sustainability_response(attribute)


@products_router.patch(
    "/sustainability/attributes/{attribute_id}", response_model=ProductSustainabilityAttributeResponse,
)
def update_sustainability_attribute(
    attribute_id: str,
    body: ProductSustainabilityAttributeUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Entwurf bearbeiten -- nur durch die erfassende Person, damit die
    freigebende Person nie Inhalte freigibt, die sie selbst geschrieben hat.
    Freigegebene Nachweise sind unveraenderlich (Korrektur = neuer Entwurf)."""
    attribute = _get_sustainability_attribute_or_404(attribute_id, db, current_user, for_write=True)
    if attribute.status != "draft":
        raise HTTPException(
            status_code=409,
            detail="Nur Entwuerfe koennen bearbeitet werden; fuer eine Korrektur einen neuen Nachweis erfassen.",
        )
    if attribute.created_by != current_user.id:
        raise HTTPException(
            status_code=409,
            detail="Einen Entwurf bearbeitet nur die Person, die ihn erfasst hat (Vier-Augen-Prinzip).",
        )
    changes = body.model_dump(exclude_unset=True)
    for name in ("as_of", "valid_until", "source_retrieved_on", "source_document_date"):
        if changes.get(name) is not None:
            changes[name] = changes[name].isoformat()
    if "as_of" in changes and "valid_until" not in changes:
        changes["valid_until"] = default_evidence_valid_until(body.as_of).isoformat()
    merged = {name: getattr(attribute, name) for name in ("category", "kind", *_SUSTAINABILITY_EDITABLE_FIELDS)}
    merged.update(changes)
    if "client_source_label" not in changes:
        # N-863-8: abgeleitet, folgt einem geaenderten Quellentyp
        merged["client_source_label"] = default_client_source_label(merged.get("source_type"))
    if merged.get("valid_until") is None and merged.get("as_of"):
        merged["valid_until"] = default_evidence_valid_until(date.fromisoformat(str(merged["as_of"])[:10])).isoformat()
    errors = sustainability_attribute_errors(merged)
    if errors:
        raise HTTPException(status_code=422, detail=" ".join(errors))
    merged["client_source_label"] = default_client_source_label(merged.get("source_type"))
    for name in _SUSTAINABILITY_EDITABLE_FIELDS:
        setattr(attribute, name, merged.get(name))
    attribute.updated_at = _now()
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        # RC-CH-1-F1: CHECK-Verstoss -> zentraler Handler (422), kein Konflikt.
        raise_if_check_violation(exc)
        raise HTTPException(status_code=409, detail="Nachweis mit diesem Stichtag existiert bereits.")
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="product_sustainability_attributes", record_id=attribute.id, action="UPDATE",
        new_value=", ".join(sorted(changes)))
    db.commit()
    return _sustainability_response(attribute)


@products_router.delete("/sustainability/attributes/{attribute_id}", status_code=204)
def delete_sustainability_attribute_draft(
    attribute_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Nur Entwuerfe loeschen (sie waren nie Nachweis). Freigegebene
    Nachweise werden zurueckgezogen, nicht geloescht (Audit-Spur)."""
    attribute = _get_sustainability_attribute_or_404(attribute_id, db, current_user, for_write=True)
    if attribute.status != "draft":
        raise HTTPException(status_code=409, detail="Nur Entwuerfe koennen geloescht werden; freigegebene Nachweise zurueckziehen.")
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="product_sustainability_attributes", record_id=attribute.id, action="DELETE",
        old_value=f"draft;category={attribute.category};kind={attribute.kind};as_of={attribute.as_of}")
    db.delete(attribute)
    db.commit()
    return Response(status_code=204)


@products_router.get(
    "/{product_id}/sustainability-attributes", response_model=list[ProductSustainabilityAttributeResponse],
)
def list_product_sustainability_attributes(
    product_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_staff),
):
    product = _get_product_or_404(product_id, db, current_user)
    rows = _visible_sustainability_query(db, _resolve_tenant_id_for_user(current_user)).filter(
        ProductSustainabilityAttribute.product_id == product.id,
    ).order_by(
        ProductSustainabilityAttribute.category, ProductSustainabilityAttribute.as_of.desc(),
        ProductSustainabilityAttribute.id,
    ).all()
    return [_sustainability_response(row) for row in rows]


@products_router.post(
    "/{product_id}/sustainability-attributes", response_model=ProductSustainabilityAttributeResponse, status_code=201,
)
def create_product_sustainability_attribute(
    product_id: str,
    body: ProductSustainabilityAttributeCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Nachweis als Entwurf erfassen (Quelle und Stichtag Pflicht; gueltig
    bis leer = Stichtag + 12 Monate). Zaehlt erst nach Vier-Augen-Freigabe."""
    product = _get_product_or_404(product_id, db, current_user)
    try:
        attribute = _create_sustainability_attribute(db, current_user, product, body, _now())
    except IntegrityError as exc:
        db.rollback()
        # RC-CH-1-F1: CHECK-Verstoss -> zentraler Handler (422), kein Konflikt.
        raise_if_check_violation(exc)
        raise HTTPException(status_code=409, detail="Nachweis existiert bereits.")
    db.commit()
    return _sustainability_response(attribute)



# ── E2b: Erfuellbarkeit der Strategie-Optionen (nur Erfuellbares anbieten) ────
# Komposition aus dem Produktuniversum + Matcher des Produktlaufs (services/
# portfolio_engine_payload.py::strategy_option_coverage) und den Ausschluss-
# nachweisen (services/product_eligibility_governance.py::evaluate_criterion,
# einzige Stelle fuer "erfuellt": nur freigegebene, gueltige, sichtbare
# Nachweise mit Quelle und Stichtag; Seed-/Katalogfelder zaehlen nie).
def strategy_option_coverage_for_mandate(db: Session, mandate, base_exclusions=None, *, only_exclusions=False) -> dict:
    """``base_exclusions``: Ausschluesse, mit denen jede Option KOMBINIERT
    geprueft wird (Default: die aktuell erfassten)."""
    as_of = date.today().isoformat()
    tenant_id = getattr(mandate, "tenant_id", None)
    categories = sustainability_preference.EXCLUSION_EVIDENCE_CATEGORIES
    thresholds = {
        theme: effective_sustainability_threshold(db, tenant_id, category, as_of)
        for theme, category in categories.items()
    }
    by_product: dict[str, list] = {}
    for attribute in db.query(ProductSustainabilityAttribute).filter(
        ProductSustainabilityAttribute.status == "approved",
    ).all():
        by_product.setdefault(attribute.product_id, []).append(attribute)

    cache: dict[tuple, bool] = {}

    def _evidence(product, themes):
        """Alle Themen am SELBEN Produkt belegt (N-901-03)."""
        rows = by_product.get(product.id)
        if not rows:
            return False
        for theme in themes:
            key = (product.id, theme)
            if key not in cache:
                cache[key] = evaluate_criterion(
                    db, product, categories[theme], thresholds[theme], as_of, tenant_id=tenant_id, attributes=rows,
                ).satisfied
            if not cache[key]:
                return False
        return True

    assessment = (
        db.query(RiskAssessment).filter(RiskAssessment.mandate_id == mandate.id)
        .order_by(RiskAssessment.created_at.desc()).first()
    )
    service_mode, run_tenant = derive_service_mode(mandate), eligibility_mandate_tenant_id(mandate)
    jurisdiction = build_run_context(mandate).jurisdiction  # X2b: eine Aufloesung
    bucket = _risk_score_bucket(assessment) if assessment else 0

    def _eligible(product):
        return is_eligible_candidate(
            db, product, service_mode=service_mode, score_bucket=bucket, jurisdiction=jurisdiction,
            tenant_id=run_tenant,
        )

    if base_exclusions is None:
        try:
            base_exclusions = sustainability_preference.effective_exclusions(preference_state(db, mandate).get("decision"))
        except (TypeError, ValueError):
            base_exclusions = []
    current_ta = _current_target_allocation_or_none(db, mandate.id)
    try:
        base_preferences = json.loads(current_ta.preferences_json) if current_ta is not None and current_ta.preferences_json else None
    except (TypeError, ValueError):
        base_preferences = None
    return strategy_option_coverage(
        db, mandate, exclusion_evidence=_evidence, as_of=as_of, eligible=_eligible,
        normalize_preferences=_normalize_preferences, norm=_norm_text,
        jurisdiction_ctx=_resolve_jurisdiction_context(db, mandate, jurisdiction),
        base_preferences=base_preferences if isinstance(base_preferences, dict) else None,
        base_exclusions=base_exclusions, only_exclusions=only_exclusions,
    )


def customer_exclusion_options(db: Session, mandate, base_exclusions=None) -> list[dict]:
    """Ausschlusswuensche der Erhebung mit Abdeckung (exclusion:<thema>),
    jeweils kombiniert mit ``base_exclusions`` geprueft (N-901-03)."""
    coverage = strategy_option_coverage_for_mandate(db, mandate, base_exclusions, only_exclusions=True)
    by_key = {option["key"]: option for option in coverage["options"]}
    return [
        {**by_key["exclusion:" + theme], "key": theme}
        for theme in sustainability_preference.EXCLUSION_KEYS
    ]


def assert_customer_exclusions_offerable(db: Session, mandate, *, channel: str) -> None:
    """Fail-closed: ein erfasster Ausschluss, dessen Abdeckung im Produkt-
    universum nicht (mehr) belegt ist, sperrt den Kanal (kurze Meldung +
    Detail)."""
    decision = preference_state(db, mandate).get("decision")
    try:
        exclusions = sustainability_preference.effective_exclusions(decision)
    except (TypeError, ValueError):
        exclusions = []
    if not exclusions:
        return
    options = {o["key"]: o for o in customer_exclusion_options(db, mandate, exclusions)}
    blocked = [key for key in exclusions if not options.get(key, {}).get("available")]
    if blocked:
        label = sustainability_preference.FLOOR_CHANNEL_LABELS.get(channel, "Freigabe nicht möglich")
        raise DomainError(
            ReasonCode.SUSTAINABILITY_OPTION_NOT_OFFERABLE,
            f"{label}: Ausschluss ({', '.join(sustainability_preference.exclusion_labels(blocked))}) "
            "nicht mehr belegt erfüllbar. Einstellung: Nachhaltigkeitspräferenz. "
            "Bitte neu erheben oder belegte Produkte aufnehmen.",
            http_status=409,
            extra={"channel": channel, "detail": "; ".join(
                f"{sustainability_preference.EXCLUSION_LABELS[k]}: {options.get(k, {}).get('reason') or ''}"
                for k in blocked
            )},
        )


@recommendations_router.get(
    "/mandates/{mandate_id}/strategy-option-coverage",
    response_model=StrategyOptionCoverageResponse,
)
def get_strategy_option_coverage(
    mandate_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """E2b: welche Strategie-Optionen (Restriktionen, Themen, Kunden-
    ausschluesse) das aktive Produktuniversum des Mandats belegt erfuellen
    kann. Nicht erfuellbare Optionen tragen einen kurzen Grund."""
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    return strategy_option_coverage_for_mandate(db, mandate)




# ---------------------------------------------------------------------------
# H-179 L2/L3 Vertragsschicht: Owner-Inhalte mit Vier-Augen-Freigabe (Muster
# KYC-Wiedervorlage oben), Gruende der Empfehlung (Art. 15 FIDLEG) und
# W033-Kundenbestaetigungen. Ares belegt keinen Text und keinen Wert vor.
# ---------------------------------------------------------------------------

from models.review import AdviceRationale, W033ClientDeclaration  # noqa: E402
from models.tenant import OWNER_CONTENT_GENESIS, OwnerContentApproval, OwnerContentVersion  # noqa: E402
from schemas.review import (  # noqa: E402
    AdviceRationaleCreate, OwnerContentApprove, OwnerContentCreate, W033DeclarationCreate,
)
from services import recommendation_release_gate as _gate  # noqa: E402


def _oc_seal(record, column: str) -> str:
    return row_seal({c.name: getattr(record, c.name) for c in record.__table__.columns}, column)


def _oc_owner_tenant(current_user: User) -> str:
    if not getattr(current_user, "tenant_id", None) and _effective_strict_tenant_isolation(settings):
        raise HTTPException(status_code=403, detail={
            "reason_code": ReasonCode.OWNER_CONTENT_TENANT_REQUIRED.value,
            "message": "Im Mehrmandanten-Betrieb braucht der Admin eine eigene Firma.",
        })
    return _resolve_tenant_id_for_user(current_user)


def _oc_row_dict(row) -> dict:
    return {c.name: getattr(row, c.name) for c in row.__table__.columns}


def _oc_resolution_view(resolution: dict, entry: _gate.OwnerCatalogEntry | None) -> dict:
    version = resolution.get("version") or {}
    draft = resolution.get("latest_draft") or {}
    return {
        "key": resolution["key"],
        "group": entry.group if entry else None,
        "label": entry.label if entry else resolution["key"],
        "kind": entry.kind if entry else None,
        "placeholder": entry.placeholder if entry else None,
        "owner_input": entry.owner_input if entry else None,
        "visible_in": entry.visible_in if entry else None,
        "required": entry.required if entry else None,
        "status": resolution["status"],
        "effective_version": version.get("version"),
        "effective_row_id": version.get("id"),
        "effective_content_hash": version.get("content_hash"),
        "effective_body_text": version.get("body_text"),
        "effective_value_json": version.get("value_json"),
        "approved_at": (resolution.get("approval") or {}).get("approved_at"),
        "draft_row_id": draft.get("id"),
        "draft_version": draft.get("version"),
        "draft_content_hash": draft.get("content_hash"),
        "draft_body_text": draft.get("body_text"),
        "draft_value_json": draft.get("value_json"),
        "draft_created_by": draft.get("created_by"),
    }


@router.get("/compliance/owner-content")
def list_owner_content(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_client_flow_reader),
):
    """Katalog der Owner-Inhalte der eigenen Firma mit Status (fehlt, Entwurf,
    freigegeben, Kette ungültig), wirksamer Version und offenem Entwurf.
    Zusätzlich die bereits erfassten Bank-Schlüssel (Zuwendungen der Depotbank)."""
    tenant_id = _resolve_tenant_id_for_user(current_user)
    items = [
        _oc_resolution_view(_gate.resolve_owner_content(db, tenant_id, entry.key), entry)
        for entry in _gate.owner_content_catalog()
    ]
    bank_keys = sorted({
        str(row[0]) for row in db.query(OwnerContentVersion.content_key).filter(
            OwnerContentVersion.tenant_id == tenant_id,
            OwnerContentVersion.content_key.like(_gate.DEPOT_BANK_KEY_PREFIX + "%"),
        ).all()
    })
    for key in bank_keys:
        items.append(_oc_resolution_view(_gate.resolve_owner_content(db, tenant_id, key), _gate.owner_catalog_entry(key)))
    return {
        "tenant_id": tenant_id,
        "catalog_version": _gate.OWNER_CATALOG_VERSION,
        "contract_mandate_types": list(_gate.CONTRACT_MANDATE_TYPES),
        "contract_clauses": [{"clause": c[0], "label": c[1], "placeholder": c[3]} for c in _gate.CONTRACT_CLAUSES],
        "items": items,
    }


@router.post("/compliance/owner-content", status_code=201)
def create_owner_content(
    body: OwnerContentCreate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Neue Version eines Owner-Inhalts (Firmen-Admin). Wirksam erst nach der
    Freigabe durch eine zweite Person (``/approve``)."""
    tenant_id = _oc_owner_tenant(current_user)
    key = body.content_key.strip()
    entry = _gate.owner_catalog_entry(key)
    if entry is None:
        raise HTTPException(status_code=422, detail={
            "reason_code": ReasonCode.OWNER_CONTENT_KEY_UNKNOWN.value,
            "message": "Unbekannter Schlüssel; erlaubt sind nur Schlüssel aus dem Katalog.",
        })
    try:
        body_text, value_json = _gate.normalize_owner_payload(entry, body.body_text, body.value)
    except _gate.OwnerContentInvalid as exc:
        raise HTTPException(status_code=422, detail={
            "reason_code": ReasonCode.OWNER_CONTENT_VALUE_INVALID.value, "message": str(exc),
        }) from exc
    versions, _approvals = _gate.owner_content_chain(db, tenant_id, key)
    version = max((int(v["version"]) for v in versions.values()), default=0) + 1
    record = OwnerContentVersion(
        id=new_uuid(), tenant_id=tenant_id, content_key=key, catalog_version=_gate.OWNER_CATALOG_VERSION,
        version=version, body_text=body_text, value_json=value_json,
        source_reference=body.source_reference.strip(), created_by=current_user.id, created_at=_now(),
    )
    record.content_hash = _oc_seal(record, "content_hash")
    db.add(record)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise_if_check_violation(exc)
        raise HTTPException(status_code=409, detail={
            "reason_code": ReasonCode.OWNER_CONTENT_VERSION_CONFLICT.value,
            "message": "Gleichzeitig wurde eine andere Version erfasst; bitte neu laden.",
        }) from exc
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="owner_content_versions", record_id=record.id, action="CREATE",
        field_name="owner_content_proposed",
        new_value=f"{key} v{version}; hash {record.content_hash}",
        ip_address=_extract_client_ip(request), tenant_id=tenant_id)
    db.commit()
    return _oc_resolution_view(_gate.resolve_owner_content(db, tenant_id, key), entry) | {"created_row_id": record.id}


@router.post("/compliance/owner-content/{row_id}/approve")
def approve_owner_content(
    row_id: str,
    body: OwnerContentApprove,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_compliance_approver),
):
    """Vier-Augen-Freigabe einer Version durch eine zweite Person mit dem
    gesehenen Inhalts-Hash. Die Freigaben bilden je Schlüssel eine lineare
    Kette; zwei gleichzeitige Freigaben auf denselben Stand scheitern (409)."""
    tenant_id = _oc_owner_tenant(current_user)
    record = db.query(OwnerContentVersion).filter(
        OwnerContentVersion.id == row_id, OwnerContentVersion.tenant_id == tenant_id,
    ).first()
    if record is None:
        raise HTTPException(status_code=404, detail="Version nicht gefunden")
    if db.query(OwnerContentApproval).filter(OwnerContentApproval.content_row_id == record.id).first():
        raise HTTPException(status_code=409, detail={
            "reason_code": ReasonCode.OWNER_CONTENT_ALREADY_APPROVED.value,
            "message": "Diese Version ist bereits freigegeben.",
        })
    if same_person(db, record.created_by, current_user.id):
        raise HTTPException(status_code=403, detail={
            "reason_code": ReasonCode.OWNER_CONTENT_SAME_PERSON.value,
            "message": "Die Freigabe muss durch eine zweite Person erfolgen.",
        })
    assert_compliance_reviewer_ready(current_user)
    if _oc_seal(record, "content_hash") != record.content_hash or body.content_hash != record.content_hash:
        raise HTTPException(status_code=409, detail={
            "reason_code": ReasonCode.OWNER_CONTENT_HASH_MISMATCH.value,
            "message": "Der bestätigte Prüfwert stimmt nicht mit der Version überein.",
        })
    head = _gate.resolve_owner_content(db, tenant_id, record.content_key)
    if head["status"] == _gate.OWNER_STATUS_INVALID:
        # Nur ein STRUKTURFEHLER (Siegel, Luecke, Versionsfolge) sperrt; ein
        # entwertetes Glied (Mangel der Person, N-927R-01) nicht.
        raise HTTPException(status_code=409, detail={
            "reason_code": ReasonCode.OWNER_CONTENT_CHAIN_INVALID.value,
            "message": "Die bestehende Freigabekette ist ungültig; bitte Compliance informieren.",
        })
    chain_head = head.get("chain_head")
    if chain_head is not None:
        if int(record.version) <= int(chain_head["version"]["version"]):
            raise HTTPException(status_code=409, detail={
                "reason_code": ReasonCode.OWNER_CONTENT_VERSION_STALE.value,
                "message": "Es ist bereits eine neuere Version freigegeben; bitte eine neue Version erfassen.",
            })
        # Die neue Freigabe haengt am letzten Glied an -- auch an einem
        # entwerteten (z.B. widerrufenes Konto); so bleibt die Kette lueckenlos.
        predecessor = str(chain_head["approval"]["id"])
    else:
        predecessor = OWNER_CONTENT_GENESIS
    approval_id = new_uuid()
    approval = OwnerContentApproval(
        id=approval_id, tenant_id=tenant_id, content_key=record.content_key, content_row_id=record.id,
        predecessor_approval_id=predecessor, approved_by=current_user.id, approved_at=_now(),
        approval_reference=body.approval_reference.strip(), content_hash=record.content_hash,
        # N-927R-01: Rolle und Bereitschaft beim Freigeben gesiegelt einfrieren
        # (assert_compliance_reviewer_ready oben hat die Bereitschaft geprueft).
        approver_role=str(current_user.role), approver_ready=1,
        # N-927S-01: Postfach-Identitaeten von Freigeber und Erfasser ebenso
        # (eine spaetere E-Mail-Aenderung aendert dann nichts mehr).
        **_gate.owner_approval_frozen_identities(db, approval_id, current_user.id, record.created_by),
    )
    approval.approval_hash = _oc_seal(approval, "approval_hash")
    db.add(approval)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise_if_check_violation(exc)
        raise HTTPException(status_code=409, detail={
            "reason_code": ReasonCode.OWNER_CONTENT_VERSION_CONFLICT.value,
            "message": "Gleichzeitig wurde eine andere Freigabe erteilt; bitte neu laden.",
        }) from exc
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="owner_content_approvals", record_id=approval.id, action="CREATE",
        field_name="owner_content_approved",
        new_value=f"{record.content_key} v{record.version}; hash {record.content_hash}",
        ip_address=_extract_client_ip(request), tenant_id=tenant_id)
    db.commit()
    return _oc_resolution_view(_gate.resolve_owner_content(db, tenant_id, record.content_key),
                            _gate.owner_catalog_entry(record.content_key))


@router.get("/mandates/{mandate_id}/contract-layer")
def get_contract_layer_status(
    mandate_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_staff),
):
    """Status der Vertragsschicht des Mandats (gleiche Quelle wie das Gate)."""
    mandate = get_mandate_for_user_or_404(mandate_id, db, current_user)
    return _gate.contract_layer_status(db, mandate)


@router.post("/mandates/{mandate_id}/recommendations/{run_id}/advice-rationale", status_code=201)
def create_advice_rationale(
    mandate_id: str,
    run_id: str,
    body: AdviceRationaleCreate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor),
):
    """P-1 (Art. 15 FIDLEG): Kundenbedürfnisse und Gründe der Empfehlung zu
    einem Empfehlungslauf erfassen. Korrektur = neue Zeile."""
    mandate = get_mandate_for_user_or_404(mandate_id, db, current_user)
    run = db.query(RecommendationRun).filter(
        RecommendationRun.id == run_id, RecommendationRun.mandate_id == mandate.id,
    ).first()
    if run is None:
        raise HTTPException(status_code=404, detail={
            "reason_code": ReasonCode.ADVICE_RATIONALE_RUN_UNKNOWN.value,
            "message": "Empfehlung nicht gefunden.",
        })
    # L2b (H-190, DSG): Freitexte VOR dem Siegeln mit dem Kundenschluessel
    # versiegeln (pii_vault); das Siegel bindet den Umschlag. Fuer einen nach
    # DSG geloeschten Kunden wird nichts gespeichert (409, nie Klartext).
    needs, reasons = body.client_needs.strip(), body.recommendation_reasons.strip()
    try:
        sealed_needs, sealed_reasons = _gate.seal_advice_rationale_texts(db, mandate.client_id, needs, reasons)
    except _gate.AdviceRationaleSealError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    record = AdviceRationale(
        id=new_uuid(), tenant_id=mandate.tenant_id, mandate_id=mandate.id, client_id=mandate.client_id,
        recommendation_run_id=run.id, client_needs=sealed_needs, recommendation_reasons=sealed_reasons,
        recorded_by=current_user.id, recorded_at=_now(),
    )
    record.rationale_hash = _oc_seal(record, "rationale_hash")
    db.add(record)
    db.flush()
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="advice_rationales", record_id=record.id, action="CREATE",
        field_name="advice_rationale_recorded", new_value=f"run {run.id}; hash {record.rationale_hash}",
        mandate_id=mandate.id, ip_address=_extract_client_ip(request))
    db.commit()
    return {**_oc_row_dict(record), "client_needs": needs, "recommendation_reasons": reasons, "sealed": True}


@router.post("/mandates/{mandate_id}/w033-declarations", status_code=201)
def create_w033_declaration(
    mandate_id: str,
    body: W033DeclarationCreate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor),
):
    """E-1: Bestätigung des Kunden zum aktuellen Risikoprofil erfassen, gebunden
    an die gezeigte, freigegebene Textversion der Firma (Prüfwert)."""
    mandate = get_mandate_for_user_or_404(mandate_id, db, current_user)
    state = _gate.w033_state(db, mandate)
    if state["assessment_id"] is None:
        raise HTTPException(status_code=409, detail={
            "reason_code": ReasonCode.W033_DECLARATION_NOT_APPLICABLE.value,
            "message": "Für das Mandat liegt kein aktuelles Risikoprofil vor.",
        })
    binding = state["declaration_binding"] if body.declaration_kind == "angaben_wahr_meldepflicht" \
        else state["advice_binding"]
    if binding is None:
        raise HTTPException(status_code=409, detail={
            "reason_code": ReasonCode.W033_TEXT_UNAPPROVED.value,
            "message": "Der Text der Firma ist nicht freigegeben.",
        })
    if body.content_hash != binding["content_hash"]:
        raise HTTPException(status_code=409, detail={
            "reason_code": ReasonCode.OWNER_CONTENT_HASH_MISMATCH.value,
            "message": "Der bestätigte Prüfwert passt nicht zur freigegebenen Textversion.",
        })
    if body.declaration_kind == "horizont_abraten" and not state["advice_required"]:
        raise HTTPException(status_code=409, detail={
            "reason_code": ReasonCode.W033_DECLARATION_NOT_APPLICABLE.value,
            "message": "Der Anlagehorizont liegt nicht unter dem Mindesthorizont der Firma.",
        })
    record = W033ClientDeclaration(
        id=new_uuid(), tenant_id=mandate.tenant_id, mandate_id=mandate.id, client_id=mandate.client_id,
        risk_assessment_id=state["assessment_id"], declaration_kind=body.declaration_kind,
        content_key=binding["key"], content_row_id=binding["content_row_id"],
        content_hash=binding["content_hash"], horizon_years=state["horizon_years"],
        min_horizon_years=state["min_horizon_years"], capture_channel=body.capture_channel,
        confirmed_at=body.confirmed_at, recorded_by=current_user.id, recorded_at=_now(),
    )
    record.declaration_hash = _oc_seal(record, "declaration_hash")
    db.add(record)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise_if_check_violation(exc)
        raise
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="w033_client_declarations", record_id=record.id, action="CREATE",
        field_name="w033_declaration_recorded",
        new_value=f"{body.declaration_kind}; assessment {state['assessment_id']}; hash {record.declaration_hash}",
        mandate_id=mandate.id, ip_address=_extract_client_ip(request))
    db.commit()
    return _oc_row_dict(record)


# C-COMP-02 -- Pflege- und Freigabeweg der Produktevidenz (Regeln im Service).
def _product_evidence_or_404(evidence_id, db, current_user):
    row = db.get(ProductEvidenceItem, evidence_id)
    if row is None or (
        row.tenant_id is not None and str(row.tenant_id) != str(_resolve_tenant_id_for_user(current_user))
    ):
        raise HTTPException(status_code=404, detail="Produktnachweis nicht gefunden")
    if row.tenant_id is None and not _may_write_global_catalog(current_user):
        raise HTTPException(status_code=403, detail=GLOBAL_CATALOG_WRITE_FORBIDDEN_DETAIL)
    return row


def _product_evidence_audit_row(db, row, request, current_user, *, action, field_name, new_value):
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="product_evidence_items", record_id=row.id, action=action,
        field_name=field_name, new_value=new_value, ip_address=_extract_client_ip(request),
        tenant_id=_resolve_tenant_id_for_user(current_user))


def _commit_product_evidence(db):
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise_if_check_violation(exc)
        raise DomainError(
            ReasonCode.PRODUCT_EVIDENCE_CONFLICT,
            "Für diese Nachweislinie besteht bereits ein freigegebener Nachweis. Bitte neu laden.",
            http_status=409,
        ) from exc


@products_router.get("/evidence/overview", response_model=list[ProductEvidenceOverviewEntry])
def get_product_evidence_overview(jurisdiction: str = Query(default="CH", pattern="^[A-Z]{2,8}$"),
                                  db: Session = Depends(get_db),
                                  current_user: User = Depends(require_product_data_manager)):
    """Je aktivem Produkt: vollständig belegt oder welche Nachweise fehlen."""
    products = _active_products_query(db, _resolve_tenant_id_for_user(current_user)).order_by(
        Product.sub_asset_class, Product.product_name, Product.id).all()
    return product_evidence_overview(db, _resolve_tenant_id_for_user(current_user), jurisdiction, products)


@products_router.get("/{product_id}/evidence", response_model=list[ProductEvidenceItemResponse])
def list_product_evidence(product_id: str, db: Session = Depends(get_db),
                          current_user: User = Depends(get_current_user)):
    product = _get_product_or_404(product_id, db, current_user)
    tenant_id = _resolve_tenant_id_for_user(current_user)
    return db.query(ProductEvidenceItem).filter(
        ProductEvidenceItem.product_id == product.id,
        or_(ProductEvidenceItem.tenant_id.is_(None), ProductEvidenceItem.tenant_id == tenant_id),
    ).order_by(ProductEvidenceItem.evidence_kind, ProductEvidenceItem.as_of.desc(), ProductEvidenceItem.id).all()


@products_router.post("/{product_id}/evidence", response_model=ProductEvidenceItemResponse, status_code=201)
def create_product_evidence(product_id: str, body: ProductEvidenceItemCreate, request: Request,
                            db: Session = Depends(get_db),
                            current_user: User = Depends(require_product_data_manager)):
    row = _create_product_evidence_row(product_id, body, request, db, current_user)
    _commit_product_evidence(db)
    db.refresh(row)
    return row


@products_router.post("/evidence/import", response_model=ProductEvidenceImportResponse, status_code=201)
def import_product_evidence(body: ProductEvidenceImportRequest, request: Request,
                            db: Session = Depends(get_db),
                            current_user: User = Depends(require_admin)):
    """K-28 (H-282): Sammelimport. Jede Zeile in eigenem Savepoint mit denselben
    Regeln wie der Einzelweg; Fehler werden je Zeile gemeldet, nur Entwuerfe."""
    created, errors = [], []
    for index, raw in enumerate(body.items):
        raw_product = str((raw or {}).get("product_id") or "") or None
        raw_kind = str((raw or {}).get("evidence_kind") or "") or None
        savepoint = db.begin_nested()
        try:
            item = ProductEvidenceImportItem.model_validate(raw)
            row = _create_product_evidence_row(
                item.product_id, ProductEvidenceItemCreate.model_validate(item.model_dump(exclude={"product_id"})),
                request, db, current_user)
            db.flush()
            savepoint.commit()
            created.append(row)
        except ValidationError as exc:
            savepoint.rollback()
            errors.append({"index": index, "product_id": raw_product, "evidence_kind": raw_kind,
                           "detail": _format_validation_error(exc)})
        except HTTPException as exc:
            savepoint.rollback()
            errors.append({"index": index, "product_id": raw_product, "evidence_kind": raw_kind, "detail": str(exc.detail)})
        except DomainError as exc:
            savepoint.rollback()
            errors.append({"index": index, "product_id": raw_product, "evidence_kind": raw_kind, "detail": str(exc)})
        except IntegrityError as exc:
            savepoint.rollback()
            detail = ("Ungültiger Wert (Datenbankregel verletzt)." if is_check_constraint_violation(exc)
                      else "Für diese Nachweislinie besteht bereits ein Nachweis (Konflikt).")
            errors.append({"index": index, "product_id": raw_product, "evidence_kind": raw_kind, "detail": detail})
    _commit_product_evidence(db)
    for row in created:
        db.refresh(row)
    return {"created": created, "errors": errors}


def _create_product_evidence_row(product_id, body, request, db, current_user):
    product = _get_product_or_404(product_id, db, current_user)
    row_tenant = _resolve_tenant_id_for_user(current_user)
    if product.tenant_id is not None and str(product.tenant_id) != str(row_tenant):
        raise HTTPException(status_code=404, detail="Produkt nicht gefunden")
    if body.scope == "global":
        if product.tenant_id is not None or not _may_write_global_catalog(current_user):
            raise HTTPException(status_code=403, detail=GLOBAL_CATALOG_WRITE_FORBIDDEN_DETAIL)
        row_tenant = None
    values = body.model_dump(mode="json", exclude={"scope", "payload", "retrieved_at"})
    values["payload"] = body.payload
    values["retrieved_at"] = body.retrieved_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    row = create_product_evidence_draft(
        db, product, values=values, tenant_id=row_tenant, actor_id=current_user.id)
    _product_evidence_audit_row(
        db, row, request, current_user, action="CREATE", field_name="product_evidence_draft",
        new_value=f"product={product.id};kind={row.evidence_kind};hash={row.canonical_payload_hash}")
    return row


@products_router.post("/{product_id}/evidence/approve", response_model=list[ProductEvidenceItemResponse])
def approve_product_evidence(product_id: str, body: ProductEvidenceApprovalRequest, request: Request,
                             db: Session = Depends(get_db),
                             current_user: User = Depends(require_compliance_approver)):
    """Freigabe genau der gesehenen ``(Nachweis, Inhalts-Hash)``-Menge."""
    product = _get_product_or_404(product_id, db, current_user)
    assert_compliance_reviewer_ready(current_user)
    tenant_id = _resolve_tenant_id_for_user(current_user)
    for item in body.items:
        _product_evidence_or_404(item.item_id, db, current_user)
    rows = approve_product_evidence_items(
        db, product, seen=[(item.item_id, item.canonical_payload_hash) for item in body.items],
        tenant_id=tenant_id, actor_id=current_user.id, attestation=body.attestation,
        is_same_person=lambda creator: same_person(db, creator, current_user.id),
        approver_ids=tenant_approver_ids(db, tenant_id, roles=COMPLIANCE_APPROVER_ROLES),
        min_attestation_length=MIN_ATTESTATION_REASON_LENGTH)
    for row in rows:
        audit_value = f"hash={row.canonical_payload_hash};approval_mode={row.approval_mode}"
        if row.approval_mode == "single_approver_attested":
            audit_value += f";attestation={(body.attestation or '').strip()}"
        _product_evidence_audit_row(
            db, row, request, current_user, action="UPDATE", field_name="product_evidence_approved",
            new_value=audit_value)
    _commit_product_evidence(db)
    for row in rows:
        db.refresh(row)
    return rows


def _close_product_evidence(evidence_id, body, request, db, current_user, *, status):
    row = close_product_evidence_item(
        db, _product_evidence_or_404(evidence_id, db, current_user), status=status,
        reason=body.reason_code, actor_id=current_user.id)
    _product_evidence_audit_row(
        db, row, request, current_user, action="UPDATE", field_name=f"product_evidence_{status}",
        new_value=body.reason_code)
    _commit_product_evidence(db)
    db.refresh(row)
    return row


@products_router.post("/evidence/{evidence_id}/retire", response_model=ProductEvidenceItemResponse)
def retire_product_evidence(evidence_id: str, body: ProductEvidenceLifecycleRequest, request: Request,
                            db: Session = Depends(get_db),
                            current_user: User = Depends(require_admin)):
    return _close_product_evidence(evidence_id, body, request, db, current_user, status="retired")


@products_router.post("/evidence/{evidence_id}/revoke", response_model=ProductEvidenceItemResponse)
def revoke_product_evidence(evidence_id: str, body: ProductEvidenceLifecycleRequest, request: Request,
                            db: Session = Depends(get_db),
                            current_user: User = Depends(require_admin)):
    return _close_product_evidence(evidence_id, body, request, db, current_user, status="revoked")
