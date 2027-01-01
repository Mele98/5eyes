from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session
from sqlalchemy import or_, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from core.db_integrity import raise_if_check_violation
import logging
from datetime import date, datetime, timezone
from typing import Annotated, Literal, Optional

from core.fee_agreement import FeeAgreementInvalid, FeeScheduleInvalid, benchmark_side_fee_query, normalize_fee_agreement  # H-316 / H-324
from core.fee_schedule import annual_fee_rappen, effective_fee_bps, schedule_amount_text, schedule_tiers_text, whole_mode_drops  # H-324 P1-1 (d), H-340
import json
from types import SimpleNamespace

from config import (
    backtest_customer_release, backtest_withheld, require_backtest_customer_release, settings,
)
from database import get_db, new_uuid, validity_day, validity_end, validity_instant
from models.users import User
from models.mandates import Mandate
from models.allocation import TargetAllocation, OptimizerPolicy, OptimizerRun, CapitalMarketAssumption, HouseMatrix, BuildingBlock
from models.allocation import ReferencePackage, ReferencePackageDecision
from models.profiling import RiskAssessment, current_investment_preference
from models.review import MandateReportNotes
from services import notes_versioning as _notes_versioning
from schemas.allocation import (  # A1210-02: Antrag/Entscheid/Widerruf der Stress-Modellfreigabe
    StressModelReleaseDecisionIn, StressModelReleaseProposal, StressModelReleaseRevocation,
)
from schemas.allocation import (
    TargetAllocationCreate, TargetAllocationResponse,
    AllocationPublicationOverviewResponse, AllocationPublicationResponse, AllocationPublishRequest,
    PublicationInboxApproveRequest, PublicationInboxItem,
    IstProjectionBasisResponse,
    HouseMatrixResponse,
    CapitalMarketAssumptionCreate, CapitalMarketAssumptionResponse,
    TargetAllocationGenerateRequest, TargetAllocationGenerateResponse,
    BuildingBlockResponse,
    AllocationSensitivityRequest, AllocationSensitivityResponse,
    OptimizerRunResponse,
    OptimizerPolicyCreate, OptimizerPolicyUpdate, OptimizerPolicyResponse,
    OptimizerPolicyDetailResponse, HouseMatrixRowsReplace,
    ExternalHoldingsResponse, ExternalHoldingsUpdate,
    BenchmarkFeeResponse, BenchmarkFeeUpdate, ProviderFeesResponse, ProviderFeeUpdate,
    ReferencePackageApprove, ReferencePackageApproveResult, ReferencePackageDecisionOut,
    ReferencePackageImport, ReferencePackageImportResult, ReferencePackageOut,
    ReferencePackageReason, ReferencePackageRevokeResult,
    FeeSchedulePreviewRequest, FeeSchedulePreviewResponse, StrategyBacktestResponse,
)
from schemas.review import ReportNotesResponse, ReportNotesUpdate
from core import sustainability_preference as sustainability
from core.reason_codes import DomainError, ReasonCode
from core.presentation_rounding import ROUNDING_POLICY_VERSION
from core.reference_package import build_template_payload
from core.risk_parameter_set import PARAMETER_CONTRACT_VERSION, RELEASE_HOUSE_MATRIX_FIELDS, stored_risk_parameter_set
from services.auth import (
    require_client_flow_reader, require_reference_package_reader,
    get_current_user, get_mandate_for_user_or_404, require_advisor, require_admin, require_admin_global_reference_writer,
    require_portfolio_management, require_reference_data_reader,
    enforce_cma_cross_tenant_read_scope, set_tenant_context,
    COMPLIANCE_REVIEWER_ROLE, assert_compliance_reviewer_ready, require_compliance_approver,
    same_person, tenant_id_for_new_record,
    require_installation_operator,
)
from services.audit import gate_block_audit, log, release_block_audit
from services.recommendation_release_gate import (
    CHANNEL_CLIENT_PDF, KYC_DRAFT_NOTICE, assert_client_output_product_release, assert_kyc_review_release_eligible,
    kyc_release_is_draft,
)
from services.optimizer_policy_lifecycle import (
    REASON_CODE_HOUSE_MATRIX_INCOMPLETE,
    ReferencePackageError,
    approve_reference_package,
    assert_policy_activatable,
    copy_policy_children,
    house_matrix_coverage_problems,
    import_reference_package,
    new_draft_version,
    next_policy_version,
    policy_is_frozen,
    policy_is_referenced,
    reference_package_summary,
    reject_reference_package,
    revoke_reference_package,
    submit_reference_package,
)
from services.allocation_concurrency import (
    AllocationVersionConflict,
    assert_expected_predecessor,
)
from services.data_classification import enforce_data_classification
# Bugfix 2026-08-07 (CEO/CFO/CIO-Audit): Quell-IP fuer CMA-/Policy-/Allokations-
# Aenderungen im Audit-Log. CCX-P4: direkt aus services.auth (derselbe Helfer,
# den routers.auth nur weiterreicht) -- Router importieren keine Router.
from services.auth import extract_client_ip as _extract_client_ip
# CCX-P4: die eine Publish-Gatefunktion (nur sie macht eine Allocation aktiv).
from services.allocation_publication_gate import (  # load_fx_basis: Re-Export von services.fx_basis
    STATUS_DRAFT as PUBLICATION_STATUS_DRAFT,
    load_fx_basis,
    active_publication_state,
    decision_envelope_reference,
    allocation_publication_status,
    approval_mode_label,
    publication_inbox_envelopes,
    publication_overview,
    publish_allocation,
    require_published_allocation,
)
# C-890-01 Nachtrag 3: die Ausnahmen kommen ueber die Fassade
# services.jurisdiction.resolve (bereits Abhaengigkeit, importiert sie selbst) --
# so bleibt der Fan-out konstant, obwohl der React-Bericht das zentrale
# Wiedervorlage-Gate braucht.
from services.jurisdiction.resolve import (
    CMAValidityWindowError,
    JurisdictionReferenceDataMissingError,
    assert_cma_activatable_on,
    cma_name_conflict_message,
    current_cma_name_conflict,
    is_current_cma_name_violation,
    resolve_cma_for_jurisdiction,
)
from jurisdictions.resolve import resolve_pack
from services.cma_currency_guard import attach_to_strategy_payload as attach_cma_currency_guard
from services.portfolio_engine import (
    ALLOWED_HOUSE_MATRIX_PROFILES,
    BUCKET_FIELDS,
    _reference_template_values,
    current_reference_template_sha256,
    _allocation_snapshot_preferences,
    _asset_class_expected_metrics,
    _build_total_wealth_allocation,
    _load_allocation_inputs,
    _current_risk_assessment_or_none,
    _current_target_allocation_or_none,
    build_target_payload_from_allocation,
    ensure_runtime_reference_data,
    evaluate_goal_sensitivity,
    generate_target_allocation,
    require_strategy_ready_assessment,
)
from services.portfolio_engine_house_matrix import (
    AllocationInputError,
    _building_block_rows_for_policy,
)
from services.manual_target_allocation import (
    ManualAllocationRejected,
    allocation_audit_snapshot,
    build_manual_target_allocation,
)
from services.override_reason_quality import (
    OverrideReasonQualityError,
    validate_override_reason_quality,
)
from services.advisory_report_cache import (
    cached_compute_advisory_report,
    invalidate_mandate as invalidate_advisory_cache,
)
from core.customer_terms import FEE_SCHEDULE_PREVIEW_TEXT, FEE_SCHEDULE_WHOLE_DROP_TEXT, sector_labels
from services.depot_check import (
    wealth_basis_breakdown,
    ExternalHoldingsWriteError,
    SideFeeWriteError,
    benchmark_fee_overview,
    compute_depot_check,
    soll_event_basis,  # H-314 W4-1
    external_holdings_overview,
    live_cost_comparison,
    provider_fees_overview,
    replace_external_holdings,
    replace_provider_fee,
    set_benchmark_fee,
)
from services.backtest_stress import StressFx, gated_stress_replays
from services.backtest_stress import (  # h357b / A1210-02/05 (H-380): Freigabe als DB-Datensatz
    decide_stress_model_release, gate_stored_solver_stress, propose_stress_model_release,
    revoke_stress_model_release, stress_model_admin_view,
)
from services.backtest_ab import run_ab_backtest
# H-292 BT-04: Parser beim Benchmark-Kontext (JSON- und PDF-Route teilen ihn).
from services.backtest_strategy import (
    parse_sub_asset_benchmark_query as _parse_sub_asset_benchmark_query,
    run_strategy_backtest,
)
from services.house_matrix_benchmark import resolve_house_matrix_reference
from services.report_projection_gate import (
    apply_publication_freshness,
    publication_freshness,
    resolve_current_allocation_projection_gate,
)
from services.review_engine import ReviewAnchorDataError, refresh_system_review_triggers
from services.suitability_audit import audit_mandate_suitability, suitability_gate_blocks
from services.knowledge_asset_class_gap import (
    attach_to_strategy_payload as attach_knowledge_gap_check,
)
from services.risk_capacity_plausibility import (
    attach_to_strategy_payload,
    audit_if_inconsistent,
    evaluate_mandate_safely,
)
from services.risk_capacity_evaluation_snapshot import (
    CONTEXT_ALLOCATION_GENERATED,
    record_snapshot as record_plausibility_snapshot,
)
from services.solver_admission import admit as _admit_solver_slot

router = APIRouter(tags=["Allokation"])
_bootstrap_logger = logging.getLogger(__name__)


def _now() -> str:
    return validity_instant()


_GENERATE_CONFLICT_DETAIL = (
    "Eine andere Soll-Allokation wurde gleichzeitig generiert -- bitte Seite neu laden und erneut versuchen."
)
logger = logging.getLogger(__name__)


_ONE_CURRENT_INDEX = "ux_target_alloc_one_current"
_ONE_CURRENT_SQLITE_COLUMNS = ("target_allocations.mandate_id",)
_PG_UNIQUE_VIOLATION_SQLSTATE = "23505"


def _is_one_current_allocation_conflict(exc: BaseException) -> bool:
    """Verstoss gegen den Unique-Index ``ux_target_alloc_one_current`` (eine
    aktuelle Soll-Allokation je Mandat) -- und nur dieser.

    E-4 (Abnahme 15.12.2026): FK-, NOT-NULL- und fremde Unique-Fehler sind
    Programm- oder Datenfehler, kein Parallel-Konflikt.

    * PostgreSQL: SQLSTATE 23505 UND ``diag.constraint_name`` (bei einem
      Unique-Index der Indexname).
    * SQLite/SQLCipher: "UNIQUE constraint failed: target_allocations.mandate_id"
      (SQLite nennt die Spalten des Index, nicht seinen Namen) bzw.
      "... failed: index '<name>'".
    """
    orig = getattr(exc, "orig", None)
    sqlstate = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    if sqlstate is not None:
        if sqlstate != _PG_UNIQUE_VIOLATION_SQLSTATE:
            return False
        return getattr(getattr(orig, "diag", None), "constraint_name", None) == _ONE_CURRENT_INDEX
    lines = str(orig if orig is not None else exc).splitlines()
    first = lines[0].strip() if lines else ""
    prefix = "UNIQUE constraint failed:"
    if not first.startswith(prefix):
        return False
    failed = first[len(prefix):].strip()
    if failed == f"index '{_ONE_CURRENT_INDEX}'":
        return True
    return tuple(part.strip() for part in failed.split(",")) == _ONE_CURRENT_SQLITE_COLUMNS


_WINNER_ID_HEADER = "X-Ares-Current-Target-Allocation-Id"


def _generate_conflict(db: Session, mandate_id: str, request: Request) -> HTTPException:
    """409 des Verlierers eines parallelen Generates (Codex H-287, 17.12.2026).

    Der Text bleibt; neu sagt die Antwort eindeutig, WELCHE Soll-Allokation
    gewonnen hat und wo sie in derselben Form wie die Generate-Antwort liegt:
    ``Location`` = ``.../target-allocation/current/payload`` (gleiches
    Response-Modell), ``X-Ares-Current-Target-Allocation-Id`` = ID der nach dem
    Rollback aktuellen Zeile. Stimmt die ID der nachgeladenen Antwort nicht mit
    dem Header ueberein, hat inzwischen ein weiterer Lauf gespeichert. Ist die
    aktuelle Zeile nicht eindeutig lesbar, fehlt der ID-Header (nie geraten).
    """
    path = request.url.path
    suffix = "/generate"
    base = path[:-len(suffix)] if path.endswith(suffix) else f"/mandates/{mandate_id}/target-allocation"
    headers = {"Location": f"{base}/current/payload"}
    try:
        winner = _current_target_allocation_or_none(db, mandate_id)
    except (SQLAlchemyError, ValueError):
        db.rollback()
        winner = None
        logger.warning("Generate-Konflikt: aktuelle Soll-Allokation nicht eindeutig lesbar | mandate_id=%s", mandate_id)
    if winner is not None:
        headers[_WINNER_ID_HEADER] = str(winner.id)
    return HTTPException(status_code=409, detail=_GENERATE_CONFLICT_DETAIL, headers=headers)


def _integrity_error_label(exc: BaseException) -> str:
    """Log-taugliche Ursache eines Integritaetsfehlers, NIE Zeilenwerte.
    PostgreSQL: ``SQLSTATE tabelle.constraint`` aus ``diag`` (ohne ``DETAIL``).
    SQLite: erste Zeile der Treibermeldung (Tabelle/Spalte bzw. Constraint,
    keine Werte), auf 200 Zeichen gekuerzt."""
    orig = getattr(exc, "orig", None)
    sqlstate = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    if sqlstate is not None:
        diag = getattr(orig, "diag", None)
        table = getattr(diag, "table_name", None)
        name = getattr(diag, "constraint_name", None) or getattr(diag, "column_name", None)
        return f"{sqlstate} {table or '?'}.{name or '?'}"
    lines = str(orig if orig is not None else exc).splitlines()
    return (lines[0].strip() if lines else "?")[:200] or "?"


def _get_mandate_or_404(mandate_id: str, db: Session, current_user: User) -> Mandate:
    return get_mandate_for_user_or_404(mandate_id, db, current_user)


def seed_reference_data_at_bootstrap(db: Session, user_id: str) -> bool:
    """H11: CH-Referenzdaten (Policy, House-Matrix, Bausteine, CMA) einmalig im
    Bootstrap anlegen statt als Seiteneffekt der GET-Pfade (die lesen jetzt mit
    ``seed=False`` und antworten ohne Daten mit 409). Idempotent; in Produktion
    ist Autoseeding unzulaessig -- dann bleibt es beim fail-closed 409, bis
    freigegebene Daten importiert sind. Die Ersteinrichtung scheitert nie daran.
    Registriert als ``app.state.post_bootstrap_hooks`` (main.py), damit
    routers.auth keine Engine-Abhaengigkeit bekommt."""
    try:
        ensure_runtime_reference_data(db, user_id, jurisdiction="CH")
        db.commit()
        return True
    except Exception as exc:  # noqa: BLE001 -- N-907-04: die Ersteinrichtung scheitert nie
        db.rollback()
        # Nur der Fehlertyp, keine Personen- oder Kontodaten.
        _bootstrap_logger.warning("Bootstrap: CH-Referenzdaten nicht angelegt (%s)", type(exc).__name__)
        return False


def _attach_decision_envelope(db: Session, mandate, ta) -> None:
    """P5b / N-925-04 (Tier 1): Envelope-Bezug (Pruefnummer, Fassung,
    Kanalzeilen) und der gespeicherte Risikoparametersatz in der Antwort."""
    ta.decision_envelope = decision_envelope_reference(db, mandate)
    ta.risk_parameter_set = stored_risk_parameter_set(ta)


@router.get("/mandates/{mandate_id}/target-allocation/current",
            response_model=TargetAllocationResponse)
def get_current_allocation(
    mandate_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    try:
        ta = _current_target_allocation_or_none(db, mandate_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not ta:
        raise HTTPException(status_code=404, detail="Keine Soll-Allokation gefunden")
    # CCX-P4: Arbeitsstand -- als Entwurf ausgewiesen, solange er nicht genau
    # die gueltig publizierte Allokation ist (Serverstatus, Anzeige).
    ta.publication_status = allocation_publication_status(
        active_publication_state(db, mandate, deep=False), ta.id,
    )
    _attach_decision_envelope(db, mandate, ta)
    return _withhold_solver_stress(ta, TargetAllocationResponse, db)


@router.get("/mandates/{mandate_id}/target-allocation/current/analysis-integrity")
def get_current_allocation_analysis_integrity(
    mandate_id: str,
    db: Session = Depends(get_db),
    # H-224 (Rollen-Vollaudit): reine Leseabfrage -- auch Rolle "Lesend".
    current_user: User = Depends(require_client_flow_reader),
):
    """GOAL-ANALYSIS-INTEGRITY-001 / SHADOW-ANALYSIS-INTEGRITY-001: Status der
    gespeicherten Zielanalyse und des Shadow-Containers der aktuellen
    Soll-Allokation fuer den ruhigen Berater-Hinweis. Read-only, wirft nie
    wegen einer Integritaetsverletzung (die erscheint als ``integrity_mismatch``).
    """
    from services.portfolio_engine_allocation_integrity import analysis_integrity_report

    _get_mandate_or_404(mandate_id, db, current_user)
    ta = (
        db.query(TargetAllocation)
        .filter(
            TargetAllocation.mandate_id == mandate_id,
            TargetAllocation.is_current == 1,
            TargetAllocation.deleted_at.is_(None),
        )
        .order_by(TargetAllocation.version.desc())
        .first()
    )
    if ta is None:
        raise HTTPException(status_code=404, detail="Keine Soll-Allokation gefunden")
    return analysis_integrity_report(ta)


@router.get("/mandates/{mandate_id}/optimizer-runs",
            response_model=list[OptimizerRunResponse])
def list_optimizer_runs(
    mandate_id: str,
    limit: int = 50,
    offset: int = 0,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """V3 Sprint 2: Liste der persistierten Solver-Laufe fuer ein Mandat.

    Sortiert absteigend nach run_at (neueste zuerst). Default-Pagination
    50/Anfrage. Wenn der Solver in keinem Modus lief, ist die Liste leer.
    """
    _get_mandate_or_404(mandate_id, db, current_user)
    if limit < 1 or limit > 500:
        raise HTTPException(status_code=422, detail="limit muss in [1, 500] sein")
    if offset < 0:
        raise HTTPException(status_code=422, detail="offset darf nicht negativ sein")
    runs = db.query(OptimizerRun).filter(
        OptimizerRun.mandate_id == mandate_id,
    ).order_by(OptimizerRun.run_at.desc()).offset(offset).limit(limit).all()
    return [_withhold_solver_stress(run, OptimizerRunResponse, db) for run in runs]


@router.get("/mandates/{mandate_id}/target-allocation/current/payload",
            response_model=TargetAllocationGenerateResponse)
def get_current_allocation_payload(
    mandate_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    try:
        ta = _current_target_allocation_or_none(db, mandate_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not ta:
        raise HTTPException(status_code=404, detail="Keine Soll-Allokation gefunden")
    # rp-ueberarbeitung: pruefe ob die referenzierte Policy noch aktuell ist,
    # BEVOR ensure_runtime_reference_data eine neue Policy/CMA erstellt. Eine
    # Allocation auf einer archivierten Policy soll 404 zurueckgeben.
    ta_policy = db.query(OptimizerPolicy).filter(
        OptimizerPolicy.id == ta.policy_id,
    ).first()
    if not ta_policy or ta_policy.is_current != 1:
        raise HTTPException(
            status_code=404,
            detail="Soll-Allokation referenziert eine nicht-aktuelle Optimizer Policy."
        )
    try:
        assessment = _current_risk_assessment_or_none(db, mandate_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not assessment:
        raise HTTPException(status_code=409, detail="Bitte zuerst ein aktuelles Risikoprofil speichern.")
    try:
        # H11: Lesepfad ohne Seeding (Referenzdaten legt der Bootstrap an).
        policy, current_cma = ensure_runtime_reference_data(
            db,
            current_user.id,
            jurisdiction=resolve_pack(mandate).code,
            tenant_id=getattr(mandate, "tenant_id", None),
            seed=False,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    # CCX-P4: Publikationsstatus der Strategie (Entwurf, solange nicht publiziert).
    ta.publication_status = allocation_publication_status(
        active_publication_state(db, mandate, deep=False), ta.id,
    )
    _attach_decision_envelope(db, mandate, ta)
    # Sprint U-P6 Fix H6: CMA-Reload-Asymmetrie behoben — Metrics/MC werden
    # mit der zum Generate-Zeitpunkt persistierten CMA berechnet, nicht mit
    # der aktuellen. Vorher: Bands aus Snapshot, Returns/Vola aus aktueller CMA
    # → silent Drift wenn CMA-Update zwischen Generate und Reload. Drift-Warning
    # in _strategy_drift_warnings macht die Differenz weiterhin sichtbar.
    try:
        payload = build_target_payload_from_allocation(
            db=db,
            mandate=mandate,
            allocation=ta,
            policy=ta_policy,
            cma=current_cma,
            assessment=assessment,
            preferences=None,
        )
        # KNOWLEDGE-GAP-ASSET-CLASS-001: SAA-Klassen <-> Kenntnisse (Hinweis).
        attach_knowledge_gap_check(payload, mandate, assessment)
        # RISK-CAPACITY-PLAUSIBILITY-001: live gegen die aktuellen Daten.
        attach_to_strategy_payload(
            payload, evaluate_mandate_safely(db, mandate, assessment),
        )
        # CMA-CURRENCY-GUARD-001 (zuletzt = zuoberst im Reasoning, blockierend).
        return _withhold_solver_stress(
            attach_cma_currency_guard(db, mandate, payload), TargetAllocationGenerateResponse, db,
        )
    except ValueError as exc:
        # Invalid legacy/raw position semantics and persisted-context integrity
        # failures are repairable domain conflicts, not opaque server errors.
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/mandates/{mandate_id}/target-allocation",
             response_model=TargetAllocationResponse, status_code=201)
def create_target_allocation(
    mandate_id: str,
    body: TargetAllocationCreate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor)
):
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    # rp-ueberarbeitung: zuerst Policy pruefen (404 fuer archivierte/fehlende),
    # dann FIDLEG-Risikoprofil-Gate (409 fuer fehlende Risikoprofilierung).
    # Damit ist die Fehlermeldung bei archivierter Policy eindeutig 404.
    policy = db.query(OptimizerPolicy).filter(
        OptimizerPolicy.id == body.policy_id,
        OptimizerPolicy.is_current == 1,
    ).first()
    if not policy:
        raise HTTPException(status_code=404, detail="Optimizer Policy nicht gefunden oder nicht aktuell")
    # FIDLEG: jede gespeicherte Soll-Allokation muss auf einer strategie-fertigen
    # Risikoprofilierung beruhen. Direktes POST darf das nicht umgehen.
    try:
        assessment = require_strategy_ready_assessment(db, mandate_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    # Mega-Audit (2026-08-04): require_strategy_ready_assessment prueft nur
    # VOLLSTAENDIGKEIT (alle 11 Fragen beantwortet), NICHT die 365-Tage-
    # Freshness, die audit_mandate_suitability zusaetzlich verlangt -- ein
    # Mandat mit vollstaendigem, aber Jahre altem Risikoprofil passierte
    # dieses Gate bisher klaglos. Identisches Opt-in-Gate wie in
    # generate_target_allocation_endpoint (Welle 2.1), hier ergaenzt, damit
    # der direkte POST-Pfad es nicht mehr umgehen kann.
    if settings.require_suitability_before_recommendation:
        suitability = audit_mandate_suitability(db, mandate)
        if suitability_gate_blocks(suitability, creates_target_allocation=True):
            raise HTTPException(
                status_code=409,
                detail=(
                    "FIDLEG: Eignungsprüfung fehlt oder ist nicht aktuell — "
                    "Speichern blockiert "
                    "(require_suitability_before_recommendation=True)."
                ),
            )
    if body.based_on_assessment_id and body.based_on_assessment_id != assessment.id:
        raise HTTPException(status_code=422, detail=(
            "based_on_assessment_id muss auf das aktuelle Risikoprofil zeigen "
            f"(erwartet {assessment.id})."
        ))
    # Kontrollrunde 2026-09-21: Phase-0-Datenklassifizierungs-Gate (403) vor
    # der Begruendungspruefung (422).
    enforce_data_classification(body.data_classification)
    # MANUAL-SAVE-DEADEND-001 (2026-10-14): jede manuelle Uebersteuerung ist
    # begruendungspflichtig (FIDLEG Art. 13, gleiche Qualitaetspruefung wie
    # der Risikoprofil-Override). Vor allen teuren Schritten, damit eine
    # fehlende Begruendung nichts anfasst.
    try:
        validate_override_reason_quality(body.override_reason)
    except OverrideReasonQualityError as exc:
        raise HTTPException(
            status_code=422,
            detail=(
                "Begründung der manuellen Soll-Allokation fehlt oder ist nicht "
                f"aussagekräftig: {exc}"
            ),
        ) from exc
    override_reason = str(body.override_reason).strip()
    # TA-EDITOR-WRITE-CONTRACT-001 (CERT-TA-WRITE-LIFECYCLE-001, 2026-10-09):
    # kein pauschales optimizer_mode-Gate mehr; ein gueltiger manueller
    # Datensatz wird in jedem Modus akzeptiert.
    #
    # MANUAL-SAVE-DEADEND-001: der bisherige Schreibpfad setzte die vorherige
    # Allokation zuerst auf is_current=0 und schrieb dann einen Datensatz, den
    # _verified_persisted_allocation_context nie akzeptierte -- Payload,
    # Empfehlung, Finalisierung und PDFs scheiterten bis zum naechsten
    # Generate. Jetzt: Kandidat aus denselben Bausteinen wie Generate bauen,
    # mit demselben Verifier pruefen, und ERST DANN den Bestand umhaengen.
    now = _now()
    jurisdiction = resolve_pack(mandate).code
    # TA-LEGACY-FABRICATION-001 / TA-RECOMMENDATION-DEADEND-001: aktueller
    # CMA-Anker wie im Generate-Pfad, ohne stillen Fallback.
    try:
        _ref_policy, cma = ensure_runtime_reference_data(
            db,
            current_user.id,
            jurisdiction=jurisdiction,
            tenant_id=getattr(mandate, "tenant_id", None) or None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    # Sprint U-P0 Fix C8: with_for_update gegen parallele POSTs.
    try:
        prev = _current_target_allocation_or_none(
            db,
            mandate_id,
            for_update=True,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    # ALLOC-EDITOR-STALE-001: Lost-Update-Schutz. Der unter Sperre geladene
    # Stand muss genau der sein, den der Editor bearbeitet hat.
    try:
        assert_expected_predecessor(
            prev,
            body.expected_current_allocation_id,
            body.expected_current_allocation_version,
        )
    except AllocationVersionConflict as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    # TA-LEGACY-FABRICATION-001: risky_fraction_bps des Clients wird nie
    # uebernommen (Feld bleibt nur aus API-Kompatibilitaet im Schema).
    new_targets_bps = {
        bucket: int(getattr(body, f"target_{bucket}_bps")) for bucket in BUCKET_FIELDS
    }
    new_bounds_bps = {
        bucket: (
            int(getattr(body, f"band_{bucket}_min_bps")),
            int(getattr(body, f"band_{bucket}_max_bps")),
        )
        for bucket in BUCKET_FIELDS
    }
    try:
        candidate = build_manual_target_allocation(
            db,
            mandate=mandate,
            policy=policy,
            cma=cma,
            assessment=assessment,
            previous=prev,
            targets_bps=new_targets_bps,
            bounds_bps=new_bounds_bps,
            reason=override_reason,
            user_id=current_user.id,
            now=now,
        )
    except ManualAllocationRejected as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    ta = candidate.allocation
    # N-888-01: der manuelle Datensatz uebernimmt die Praeferenzen der
    # bisherigen Allokation -- dieselbe Untergrenze wie Generate.
    assert_sustainability_preference_floor(
        db, mandate, json.loads(ta.preferences_json or "{}"), channel="manual_allocation",
        audit=_floor_audit(db, current_user, mandate, request),
    )
    if prev:
        prev.is_current = 0
        # Release the existing partial-unique anchor before inserting the new
        # version; database uniqueness is immediate, not deferred.
        db.flush()
    db.add(ta)
    old_snapshot = allocation_audit_snapshot(prev)
    new_snapshot = {
        **allocation_audit_snapshot(ta),
        "reason": override_reason,
        "house_band_deviations": candidate.house_band_deviations,
    }
    # CON-001 (Codex-Audit 2026-08-25): log() kann einen Autoflush der
    # ausstehenden INSERT ausloesen -- der try-Block umfasst log() mit.
    try:
        log(db, user_id=current_user.id, user_name=current_user.full_name,
            table_name="target_allocations", record_id=ta.id, action="CREATE",
            field_name="soll_allokation",
            old_value=(
                json.dumps(old_snapshot, sort_keys=True, ensure_ascii=False)
                if old_snapshot is not None else None
            ),
            new_value=json.dumps(new_snapshot, sort_keys=True, ensure_ascii=False),
            mandate_id=mandate_id, client_id=mandate.client_id,
            ip_address=_extract_client_ip(request))
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        # RC-CH-1-F1: CHECK-Verstoss -> zentraler Handler (422), kein Konflikt.
        raise_if_check_violation(exc)
        raise HTTPException(
            status_code=409,
            detail="Eine andere Soll-Allokation wurde gleichzeitig gespeichert -- bitte Seite neu laden und erneut versuchen.",
        )
    db.refresh(ta)
    invalidate_advisory_cache(mandate_id)
    # Nicht persistiertes Antwortfeld: Hausmatrix-Abweichungen sofort im
    # Editor anzeigen (persistiert sind sie in effective_constraints_json
    # und optimizer_reasoning_json).
    ta.manual_override_warnings = list(candidate.warnings)
    # CCX-P4: eine manuelle Allokation ist ein Entwurf; kundenwirksam wird sie
    # nur ueber denselben Publish-Gate (POST /allocation-publication).
    ta.publication_status = PUBLICATION_STATUS_DRAFT
    return _withhold_solver_stress(ta, TargetAllocationResponse, db)


@router.get("/house-matrix/{score}", response_model=HouseMatrixResponse)
def get_house_matrix_for_score(
    score: int,
    db: Session = Depends(get_db),
    # REF-READ-001 (Codex-Audit 2026-09-05): war plain get_current_user ohne
    # Rollen-Check -- ein role='client'-Login konnte die interne House-Matrix
    # (Bandbreiten/Profilnamen) lesen. Siehe require_reference_data_reader()
    # Docstring in services/auth.py.
    current_user: User = Depends(require_reference_data_reader)
):
    """Get house matrix band for a given risk score (1–10)."""
    if not 1 <= score <= 10:
        raise HTTPException(status_code=400, detail="Score muss zwischen 1 und 10 liegen")
    # Get current policy
    policy = db.query(OptimizerPolicy).filter(OptimizerPolicy.is_current == 1).first()
    if not policy:
        raise HTTPException(status_code=404, detail="Keine aktive Optimizer Policy gefunden")
    hm = db.query(HouseMatrix).filter(
        HouseMatrix.policy_id == policy.id,
        HouseMatrix.score_from <= score,
        HouseMatrix.score_to >= score,
        HouseMatrix.is_active == 1
    ).first()
    if not hm:
        raise HTTPException(status_code=404, detail=f"Kein House Matrix Eintrag für Score {score}")
    return hm


@router.get("/optimizer-policies/current")
def get_current_policy(
    db: Session = Depends(get_db),
    # REF-READ-001 (Codex-Audit 2026-09-05): war plain get_current_user ohne
    # Rollen-Check -- ein role='client'-Login konnte die interne Optimizer-
    # Policy (Notizen, Fee-Modell etc.) lesen.
    current_user: User = Depends(require_reference_data_reader)
):
    policy = db.query(OptimizerPolicy).filter(OptimizerPolicy.is_current == 1).first()
    if not policy:
        raise HTTPException(status_code=404, detail="Keine aktive Optimizer Policy gefunden")
    return policy


@router.get("/building-blocks/current", response_model=list[BuildingBlockResponse])
def get_current_building_blocks(
    # REF-BASIS-001 (Codex-Audit 2026-09-05): jurisdiction/investment_universe
    # Query-Parameter, gleiches Default-Muster wie get_current_cma() ("CH" =
    # unveraendertes Bestandsverhalten). Ohne Parameter identisch zum
    # bisherigen Verhalten (alle aktiven Bloecke der aktuellen Policy).
    jurisdiction: str = "CH",
    investment_universe: Optional[str] = None,
    db: Session = Depends(get_db),
    # REF-READ-001 (Codex-Audit 2026-09-05): war plain get_current_user ohne
    # Rollen-Check -- ein role='client'-Login konnte den vollen internen
    # Produktkatalog (Building Blocks) lesen.
    current_user: User = Depends(require_reference_data_reader)
):
    policy = db.query(OptimizerPolicy).filter(OptimizerPolicy.is_current == 1).first()
    if not policy:
        raise HTTPException(status_code=404, detail="Keine aktive Optimizer Policy gefunden")
    jur = jurisdiction if jurisdiction not in (None, "") else "CH"
    # REF-BASIS-001: mirror der echten Solver-Referenzdaten-Aufloesung
    # (services/portfolio_engine_house_matrix.py::_building_block_rows_for_policy,
    # delegiert fuer jede Jurisdiktion -- inkl. CH -- an
    # services/jurisdiction/resolve.py::resolve_building_blocks_for_jurisdiction).
    # Vorher wurde hier eine reine policy_id+is_active-Query ohne jeden
    # Jurisdiktions-/Universum-Filter und ohne Dedup von geteilten/exakten
    # Overrides gefahren -- ein DE-Mandat haette (ausserhalb dieses Endpoints)
    # nie diese Rohdaten gesehen, aber der generische Referenz-Endpoint
    # zeigte den gemischten CH+DE-Bestand unsortiert. jurisdiction in
    # (None, "CH") bleibt exakt das bisherige Bestandsverhalten (Sortierung
    # nach asset_class/sub_asset_class via _prefer_exact_jurisdiction_rows'
    # Ergebnis unten neu sortiert erhalten).
    try:
        rows = _building_block_rows_for_policy(
            db, policy.id, investment_universe, jur,
        )
    except JurisdictionReferenceDataMissingError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return sorted(rows, key=lambda row: (row.asset_class, row.sub_asset_class))


# H9 Nachtrag 2 (2026-11-12, Entscheid Owner-Vertretung): EINE CMA-Quelle fuer
# die IST-Vermoegensprojektion. Der Browser rechnete ohne Strategie mit Client-
# Konstanten, mit Strategie mit der Soll-gewichteten Server-CMA und dem Snapshot
# der Strategie -- derselbe Kunde hatte je nach Zustand eine andere IST-Kurve.
# Dieser Lesepfad liefert die Basis unabhaengig vom Strategie-Zustand mit der
# wirksamen CMA des Allokationspfads; fehlt sie, gibt es keine Projektion
# (fail-closed, Reason-Code IST_PROJECTION_BASIS_UNAVAILABLE).


def _require_ist_projection_fx(db: Session, mandate) -> None:
    """KN4-B / E2E4-07: alle Waehrungen der aktiven Positionen und Cashflows des
    Kunden gegen die strikte FX-Basis der Mandatswaehrung pruefen."""
    params = {"cid": str(getattr(mandate, "client_id", "") or "")}
    currencies = {
        str(row[0] or "").upper().strip()
        for sql in (
            "SELECT DISTINCT currency FROM wealth_positions WHERE client_id = :cid "
            "AND is_active = 1 AND deleted_at IS NULL",
            "SELECT DISTINCT currency FROM cashflows WHERE client_id = :cid AND is_active = 1 AND deleted_at IS NULL",
        )
        for row in db.execute(text(sql), params).all()
    }
    if not currencies:
        return
    basis = load_fx_basis(db, getattr(mandate, "base_currency", None) or "CHF", currencies - {""},
                          tenant_id=getattr(mandate, "tenant_id", None))
    basis.require_convertible(currencies)


@router.get("/mandates/{mandate_id}/ist-projection-basis",
            response_model=IstProjectionBasisResponse)
def get_ist_projection_basis(
    mandate_id: str,
    horizon_years: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    # Tenant-/Besitz-Pruefung (IDOR): fremdes Mandat -> 404.
    mandate = get_mandate_for_user_or_404(mandate_id, db, current_user)
    if horizon_years is not None and not 1 <= int(horizon_years) <= 80:
        raise HTTPException(status_code=422, detail="horizon_years muss zwischen 1 und 80 liegen.")
    try:
        # Dieselbe Aufloesung wie der Allokationspfad (Jurisdiktion + Tenant),
        # H11: rein lesend -- ohne Referenzdaten 409 statt Seeding.
        _policy, cma = ensure_runtime_reference_data(
            db,
            current_user.id,
            jurisdiction=resolve_pack(mandate).code,
            tenant_id=getattr(mandate, "tenant_id", None) or None,
            seed=False,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail={
            "reason_code": "IST_PROJECTION_BASIS_UNAVAILABLE",
            "message": "Keine wirksamen Kapitalmarktannahmen fuer dieses Mandat; "
                       "die Ist-Projektion wird nicht berechnet.",
        }) from exc
    # KN4-B / E2E4-07: fehlende Kurse vorab gesammelt pruefen -- die Sperre nennt
    # alle betroffenen Waehrungen (Positionen und Cashflows), nicht nur die erste.
    _require_ist_projection_fx(db, mandate)
    try:
        inputs = _load_allocation_inputs(
            db, mandate, simulation_prefs={}, cma=cma,
            horizon_years_override=int(horizon_years) if horizon_years else None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail={
            "reason_code": "IST_PROJECTION_BASIS_UNAVAILABLE",
            "message": "Die erfassten Vermoegensdaten sind fuer die Ist-Projektion "
                       "nicht lesbar: " + str(exc),
        }) from exc
    try:
        returns, _vols = _asset_class_expected_metrics(cma)
        total = _build_total_wealth_allocation(
            inputs["total_summary"],
            inputs["mortgage_liabilities_rappen"],
            inputs["total_wealth_rappen"],
            {key: 0 for key in BUCKET_FIELDS},
            foundation_projection=inputs["external_foundation_projection"],
            other_liabilities_rappen=max(
                0, int(inputs["total_liabilities_rappen"]) - int(inputs["mortgage_liabilities_rappen"])
            ),
        )
    except (ValueError, TypeError, KeyError, ArithmeticError) as exc:
        # N-892-08: auch die Basis-Berechnung ist fail-closed (409 statt 500).
        raise HTTPException(status_code=409, detail={
            "reason_code": "IST_PROJECTION_BASIS_UNAVAILABLE",
            "message": "Die Gesamtvermoegens-Basis der Ist-Projektion ist nicht "
                       "berechenbar: " + str(exc),
        }) from exc
    return {
        "mandate_id": mandate.id,
        "cma": {
            "id": cma.id,
            "assumption_set_name": cma.assumption_set_name,
            "version": int(cma.version or 1),
            "valid_from": cma.valid_from,
            "valid_until": cma.valid_until,
            "jurisdiction": getattr(cma, "jurisdiction", None),
        },
        "expected_return_bps": {key: int(returns.get(key, 0) or 0) for key in BUCKET_FIELDS},
        "total_base_rappen": int(total.get("total_base_rappen") or 0),
        "foundation_in_net_wealth_rappen": int(total.get("foundation_in_net_wealth_rappen") or 0),
        "projection_basis": dict(total.get("projection_basis") or {}),
    }


@router.get("/capital-market-assumptions/current",
            response_model=CapitalMarketAssumptionResponse)
def get_current_cma(
    # 2026-07-31 (WP3): bewusst PLAIN defaults statt fastapi.Query(...) --
    # tests/test_runtime_contracts.py ruft diesen Endpoint direkt als Python-
    # Funktion auf (body=..., db=..., current_user=...) unter Umgehung der
    # FastAPI-Dependency-Injection; mit Query(...) als Default wuerde der
    # ungeloeste Query-Sentinel statt "CH"/None durchgereicht. Scalar-Typ-
    # Parameter ohne Body-Model werden von FastAPI ohnehin automatisch als
    # Query-Parameter behandelt (siehe FastAPI-Doku), Query(...) ist hier
    # nicht notwendig.
    jurisdiction: str = "CH",
    tenant_id: Optional[str] = None,
    db: Session = Depends(get_db),
    # REF-READ-001 (Codex-Audit 2026-09-05): war plain get_current_user ohne
    # Rollen-Check -- ein role='client'-Login konnte die internen
    # Kapitalmarktannahmen lesen; der frei waehlbare tenant_id-Parameter
    # erlaubte zusaetzlich JEDEM authentifizierten User, per fremder
    # tenant_id die private CMA-Zeile eines ANDEREN Tenants zu lesen (siehe
    # enforce_cma_cross_tenant_read_scope() unten).
    current_user: User = Depends(require_reference_data_reader)
):
    """2026-07-31 (WP3, Jurisdiktions-Verwaltung): optionaler jurisdiction/
    tenant_id Query-Parameter, Default "CH" -- unveraendertes Verhalten fuer
    alle bestehenden Aufrufer (kein Query-Parameter gesetzt = exakt die
    bisherige Query, siehe services/jurisdiction/resolve.py::
    resolve_cma_for_jurisdiction, das fuer jurisdiction in (None,'CH') die
    identische Query ohne jurisdiction-Filter faehrt und tenant_id ignoriert)."""
    # REF-READ-001: tenant_id-Ownership-Check VOR der eigentlichen Query --
    # siehe enforce_cma_cross_tenant_read_scope()-Docstring in services/auth.py
    # fuer das Tier-1-vs-strict_tenant_isolation-Scoping (identisches Prinzip
    # zu AUTH-TEN-04/AUTH-TEN-06).
    enforce_cma_cross_tenant_read_scope(current_user, tenant_id)
    jur = jurisdiction if jurisdiction not in (None, "") else "CH"
    resolved_jurisdiction = None if jur == "CH" else jur
    try:
        cma = resolve_cma_for_jurisdiction(db, resolved_jurisdiction, tenant_id=tenant_id)
    except JurisdictionReferenceDataMissingError:
        # Byte-identische 404-Message zum bisherigen CH-Verhalten.
        raise HTTPException(status_code=404, detail="Keine Kapitalmarktannahmen gefunden")
    return cma


@router.put("/capital-market-assumptions",
            response_model=CapitalMarketAssumptionResponse)
def update_cma(
    body: CapitalMarketAssumptionCreate,
    request: Request,
    # 2026-07-31 (WP3): siehe Kommentar in get_current_cma() -- bewusst PLAIN
    # defaults statt fastapi.Query(...) fuer Direktaufruf-Kompatibilitaet.
    jurisdiction: str = "CH",
    tenant_id: Optional[str] = None,
    db: Session = Depends(get_db),
    # AUTH-TEN-04 (Codex-Audit 2026-08-25): require_admin allein liess JEDEN
    # firmengebundenen Admin ueber den frei waehlbaren tenant_id-Query-
    # Parameter beliebige (fremde/globale) CMA-Zeilen aendern. Siehe
    # require_portfolio_management()-Docstring fuer die Tier-1-Kompatibilitaet.
    current_user: User = Depends(require_portfolio_management)
):
    """Admin only — update capital market assumptions (creates new version).

    rp-ueberarbeitung: nicht im Body gesetzte Felder werden von der vorigen
    Version uebernommen, damit ein partial-Update keine zuvor gepflegten
    sub_asset_class/correlation/etc. Werte unbeabsichtigt loescht.

    2026-07-31 (WP3, Jurisdiktions-Verwaltung): optionaler jurisdiction/
    tenant_id Query-Parameter, Default "CH". Fuer jurisdiction="CH" (Default)
    bleibt die Vorgaenger-Suche UNVERAENDERT (kein jurisdiction-Filter noetig,
    weil bestehende CH-Zeilen jurisdiction IS NULL haben und das vor WP3 die
    einzigen is_current=1-Zeilen ueberhaupt waren) -- die Versionierungslogik
    selbst (Snapshot/Supersede/version+1) ist NICHT angefasst. Fuer eine
    andere jurisdiction wird die Vorgaenger-Suche zusaetzlich auf
    (jurisdiction, tenant_id) eingeschraenkt, damit ein DE-Update nicht
    versehentlich die CH-Zeile (oder eine andere Jurisdiktion/Tenant)
    superseded.
    """
    now = _now()
    payload = body.model_dump(exclude_unset=True)
    jur = jurisdiction if jurisdiction not in (None, "") else "CH"
    # Archive previous
    # 2026-07-25 (Generalaudit, Wave 11): with_for_update() ergaenzt --
    # fehlte hier als einzige is_current-Supersede-Stelle im gesamten
    # Codebase (anders als OptimizerPolicy/TargetAllocation/RiskAssessment/
    # ClientKnowledge). Zwei nahezu gleichzeitige Admin-Edits (Doppelklick/
    # Retry) haetten sonst zwei CMA-Versionen mit is_current=1 erzeugen koennen.
    prev_query = db.query(CapitalMarketAssumption).filter(
        CapitalMarketAssumption.is_current == 1,
        CapitalMarketAssumption.deleted_at.is_(None)
    )
    # Firma der neuen Zeile = Geltungsbereich von ux_cma_one_current(_tenant).
    cma_tenant = None
    if jur == "CH":
        prev_query = prev_query.filter(
            or_(
                CapitalMarketAssumption.jurisdiction.is_(None),
                CapitalMarketAssumption.jurisdiction == "CH",
            ),
            CapitalMarketAssumption.tenant_id.is_(None),
        )
    else:
        cma_tenant = tenant_id or None
        prev_query = prev_query.filter(CapitalMarketAssumption.jurisdiction == jur)
        prev_query = prev_query.filter(
            CapitalMarketAssumption.tenant_id.is_(None)
            if not tenant_id
            else CapitalMarketAssumption.tenant_id == tenant_id
        )
    previous_rows = prev_query.with_for_update().all()
    if len(previous_rows) > 1:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Mehrere aktuelle CMA-Versionen fuer {jur} und den gewaehlten "
                "Tenant-Scope gefunden; Update blockiert, bis der "
                "Referenzdatenkonflikt bereinigt ist."
            ),
        )
    prev = previous_rows[0] if previous_rows else None
    prev_dict: dict = {}
    prev_version = 0
    if prev:
        immutable_or_scope_fields = {
            "id", "version", "is_current", "created_by", "created_at",
            "updated_at", "deleted_at", "jurisdiction", "tenant_id",
        }
        # Preserve every persisted model input, including optimizer-effective
        # tail moments and future additive CMA columns.  Copying only Pydantic
        # request fields silently erased model inputs on a partial version bump.
        for column in CapitalMarketAssumption.__table__.columns:
            if column.name not in immutable_or_scope_fields:
                prev_dict[column.name] = getattr(prev, column.name, None)
        prev_version = prev.version
    merged = {**prev_dict, **payload}
    # CMA-EFFECTIVE-DATE-001: die neue Version loest die Vorgaengerin sofort
    # ab -- sie muss heute wirksam sein, sonst blieben alle Allokationen bis
    # zum Stichtag gesperrt. Pruefung VOR dem Supersede: die Vorgaengerin
    # bleibt bei Ablehnung unangetastet.
    try:
        assert_cma_activatable_on(merged.get("valid_from"), merged.get("valid_until"))
    except CMAValidityWindowError as exc:
        raise HTTPException(
            status_code=422,
            detail={"reason_code": exc.reason_code, "message": exc.message},
        ) from exc
    # K-26 (Kaeuferpruefung H-282): ux_cma_one_current -- derselbe Name ist
    # bereits in einem anderen Geltungsbereich aktuell -> Konflikt statt 500.
    cma_name = merged.get("assumption_set_name") or "Standard"
    if current_cma_name_conflict(db, cma_name, [prev.id if prev else None], cma_tenant) is not None:
        db.rollback()
        raise HTTPException(status_code=409, detail=cma_name_conflict_message(cma_name))
    if prev:
        prev.is_current = 0
    cma = CapitalMarketAssumption(
        id=new_uuid(),
        version=prev_version + 1,
        is_current=1,
        created_by=current_user.id,
        created_at=now,
        updated_at=now,
        **merged
    )
    if jur == "CH":
        cma.jurisdiction = "CH"
        cma.tenant_id = None
    else:
        cma.jurisdiction = jur
        cma.tenant_id = cma_tenant
    # Codex H-287: die Vorpruefung oben schliesst weder eine gleichzeitige
    # zweite Freigabe noch eine fuer diese Sitzung unsichtbare Zeile
    # (PostgreSQL-RLS) aus -- dann meldet erst der Index den Konflikt.
    try:
        db.add(cma)
        log(db, user_id=current_user.id, user_name=current_user.full_name,
            table_name="capital_market_assumptions", record_id=cma.id, action="CREATE",
            ip_address=_extract_client_ip(request))
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise_if_check_violation(exc)
        if not is_current_cma_name_violation(exc):
            raise
        raise HTTPException(status_code=409, detail=cma_name_conflict_message(cma_name)) from exc
    db.refresh(cma)
    return cma


_FLOOR_UNSET = object()


def assert_sustainability_preference_floor(
    db: Session,
    mandate,
    preferences=_FLOOR_UNSET,
    *,
    channel: str = "generate",
    audit=None,
) -> dict:
    """E2b / N-888-01 (Dok. 106): Ausschlusswuensche der aktuellen
    Nachhaltigkeitspraeferenz sind die Untergrenze der Strategiebausteine.

    Gleiche Entscheidung wie services/recommendation_release_gate.py::
    assert_sustainability_preference_floor (Produktlauf, Finalize, Signatur,
    PDF, Handoff): ausschliesslich core/sustainability_preference.py::
    evaluate_floor. ``preferences``: wirksame Praeferenzen (dict/JSON);
    ``None`` = die der aktuellen Soll-Allokation (wie Generate). Gelockert ->
    422 SUSTAINABILITY_PREFERENCE_FLOOR_VIOLATED (kurze Meldung, Detail),
    unlesbar -> 409, beides mit Audit-Eintrag (``audit``). Wirkung nur ueber
    den bestehenden Restriktionsmechanismus (Validierung, keine neue
    Engine-Logik)."""
    row = current_investment_preference(db, mandate.id)
    decision = None if row is None else {"id": row.id, "exclusions_json": row.exclusions_json}
    if preferences is None or preferences is _FLOOR_UNSET:
        preferences = _allocation_snapshot_preferences(
            _current_target_allocation_or_none(db, mandate.id)
        ) or {}
    result = sustainability.evaluate_floor(decision, preferences)
    if not sustainability.floor_blocks(result):
        return result
    if audit is not None:
        audit(sustainability.floor_audit_payload(result, channel), result)
    unreadable = result["status"] == sustainability.FLOOR_UNREADABLE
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


def _floor_audit(db: Session, current_user, mandate, request):
    """Audit-Callback; Request/IP werden erst beim Block gelesen."""
    def _audit(payload: str, result: dict) -> None:
        gate_block_audit(
            db, user=current_user, mandate=mandate,
            ip_address=_extract_client_ip(request) if request is not None else None,
            table_name="investment_preference_decisions", field_name="sustainability_floor_blocked",
            set_tenant_context=set_tenant_context,
        )(payload, result)

    return _audit


@router.post("/mandates/{mandate_id}/target-allocation/generate",
             response_model=TargetAllocationGenerateResponse)
def generate_target_allocation_endpoint(
    mandate_id: str,
    body: TargetAllocationGenerateRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor)
):
    # RESOURCE-003 (Codex-Audit 2026-08-27): Admission-Check MUSS vor jedem
    # Datenladen stehen, sonst hat ein abgelehnter Request die teure Arbeit
    # (Mandats-Query, Suitability-Audit) schon bezahlt.
    with _admit_solver_slot():
        mandate = _get_mandate_or_404(mandate_id, db, current_user)
        # Welle 2.1 (2026-07): Opt-in FIDLEG-Hard-Gate. Default AUS
        # (require_suitability_before_recommendation=False) → heutiges Verhalten,
        # der Suitability-Check bleibt reiner Sichtbarkeits-Layer und blockiert
        # NICHT. Nur wenn das Flag aktiv ist, wird VOR der Generierung geprueft,
        # ob eine aktuelle/konforme Eignungspruefung vorliegt (FIDLEG Art. 11-13).
        # Konservativ: blockiert ausschliesslich wenn audit_mandate_suitability
        # is_compliant=False meldet (fehlende/nicht-konforme Pruefung).
        if settings.require_suitability_before_recommendation:
            suitability = audit_mandate_suitability(db, mandate)
            if suitability_gate_blocks(suitability, creates_target_allocation=True):
                raise HTTPException(
                    status_code=409,
                    detail=(
                        "FIDLEG: Eignungsprüfung fehlt oder ist nicht aktuell — "
                        "Empfehlung blockiert "
                        "(require_suitability_before_recommendation=True)."
                    ),
                )
        preferences = body.preferences.model_dump() if body.preferences else None
        try:
            # E2b: Kunden-Ausschluesse als Untergrenze (vor jeder Berechnung).
            assert_sustainability_preference_floor(
                db, mandate, preferences, channel="generate",
                audit=_floor_audit(db, current_user, mandate, request),
            )
            result = generate_target_allocation(
                db=db,
                mandate=mandate,
                user_id=current_user.id,
                preferences=preferences,
                # H-306 rest2: Solver-Stress in der Referenzwaehrung des Mandats
                stress_fx=StressFx(db, mandate.base_currency),
            )
        except AllocationInputError as exc:
            # AUDIT-2026-11 A5 / H-859-5: unerfuellbare oder widerspruechliche
            # Bandbreiten/Ziele sind ein Eingabefehler (422) mit deutscher
            # Meldung, kein Zustandskonflikt -- einheitlich fuer Ziel ausserhalb
            # der Bandbreite, Min > Max, Minima ueber 100 % und Maxima unter 100 %.
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except ValueError as exc:
            # EXE-P (H-187): ``from exc`` -- typisierte Ablehnungen (z. B.
            # REFERENCE_DATA_PACKAGE_MISSING, CCX_PARAMETER_SET_MISSING) behalten
            # ihren Reason-Code (core.middleware, nur __cause__).
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except IntegrityError as exc:
            # E-4 (Audit H-284, Lastprobe auf PostgreSQL): zwei gleichzeitige
            # Generates fuer ein Mandat OHNE bisherige Soll-Allokation. Die
            # Zeilensperre (FOR UPDATE auf der bisherigen aktuellen Zeile) greift
            # dann nicht -- es gibt keine Zeile. Der Verlierer scheitert am
            # Unique-Index ux_target_alloc_one_current schon beim flush() im
            # Service, also VOR dem try-Block unten: live 6 von 6 Versuchen 500.
            # Gleiche Antwort wie beim spaeten Konflikt (CON-001).
            db.rollback()
            # RC-CH-1-F1: CHECK-Verstoss -> zentraler Handler (422), kein Konflikt.
            raise_if_check_violation(exc)
            # Auflage der Abnahme vom 15.12.2026: NUR der Verstoss gegen den
            # Unique-Index "eine aktuelle Soll-Allokation je Mandat" ist dieser
            # Konflikt. FK-, NOT-NULL- und fremde Unique-Fehler aus dem Service
            # sind Programm-/Datenfehler: wie vor E-4 weiterwerfen (500), mit
            # Ursache im Log (ohne Zeilenwerte).
            if not _is_one_current_allocation_conflict(exc):
                logger.error(
                    "Generate Soll-Allokation: Integritaetsfehler, kein Parallel-Konflikt | mandate_id=%s ursache=%s",
                    mandate_id, _integrity_error_label(exc),
                )
                raise
            raise _generate_conflict(db, mandate_id, request) from exc
        # CON-001 (Codex-Audit 2026-08-25): siehe create_target_allocation oben --
        # derselbe Partial-Unique-Index-Race, mit demselben SQLite-Luecken-Risiko.
        # refresh_system_review_triggers()/log() fuehren eigene Queries aus, die
        # einen Autoflush der noch ausstehenden INSERT ausloesen koennen -- der
        # try-Block muss beide mit umfassen, nicht nur commit().
        try:
            refresh_system_review_triggers(db, mandate, current_user.id)
            log(db, user_id=current_user.id, user_name=current_user.full_name,
                table_name="target_allocations", record_id=result["target_allocation"].id, action="CREATE",
                mandate_id=mandate_id, client_id=mandate.client_id,
                ip_address=_extract_client_ip(request))
            # RISK-CAPACITY-PLAUSIBILITY-001: Datenfeld + Evidenz + Audit,
            # keine Profilaenderung, kein Blockieren. H9 (Owner 2026-11-08):
            # kein Hinweis mehr im Reasoning (attach_to_strategy_payload).
            # KNOWLEDGE-GAP-ASSET-CLASS-001: Hinweis, keine Allokationsaenderung.
            attach_knowledge_gap_check(result, mandate, result.get("risk_assessment"))
            captured: dict = {}
            plausibility = evaluate_mandate_safely(
                db, mandate, result.get("risk_assessment"), capture=captured,
            )
            # RISK-CAPACITY-EVALUATION-SNAPSHOT-001: genau diese Bewertung als
            # unveraenderliche Evidenz an die neue Soll-Allokation binden.
            record_plausibility_snapshot(
                db, mandate, result.get("risk_assessment"), plausibility, captured,
                actor=current_user, binding_context=CONTEXT_ALLOCATION_GENERATED,
                binding_record_id=result["target_allocation"].id,
            )
            attach_to_strategy_payload(result, plausibility)
            # CMA-CURRENCY-GUARD-001: berechenbar, aber "nicht freigegeben"
            # (zuoberst im Reasoning).
            attach_cma_currency_guard(db, mandate, result)
            audit_if_inconsistent(
                db, plausibility, user=current_user, table_name="target_allocations",
                record_id=result["target_allocation"].id, mandate=mandate,
                ip_address=_extract_client_ip(request),
            )
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            # RC-CH-1-F1: CHECK-Verstoss -> zentraler Handler (422), kein Konflikt.
            raise_if_check_violation(exc)
            # Codex H-287 (17.12.2026): auch hier ist NUR der Index "eine aktuelle
            # Soll-Allokation je Mandat" der Parallel-Konflikt. FK-, NOT-NULL- und
            # fremde Unique-Fehler (z. B. Audit, Evidenz) sind Programm-/Datenfehler
            # und werden nicht mehr als "gleichzeitig generiert" gemeldet (500).
            if not _is_one_current_allocation_conflict(exc):
                logger.error(
                    "Generate Soll-Allokation: Integritaetsfehler, kein Parallel-Konflikt | mandate_id=%s ursache=%s",
                    mandate_id, _integrity_error_label(exc),
                )
                raise
            raise _generate_conflict(db, mandate_id, request) from exc
        except ReviewAnchorDataError as exc:
            # REVIEW-STATE-001 (Codex-Audit 2026-08-27): fail-closed statt
            # eines stillen today()-Fallbacks bei beschaedigtem/mehrdeutigem
            # Review-Anker -- die neue Soll-Allokation bleibt unbestaetigt.
            db.rollback()
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        db.refresh(result["target_allocation"])
        invalidate_advisory_cache(mandate_id)
        # CCX-P4: eine neu generierte Allokation ist ein Entwurf (nie aktiv).
        result["target_allocation"].publication_status = PUBLICATION_STATUS_DRAFT
        return _withhold_solver_stress(result, TargetAllocationGenerateResponse, db)


# ---------------------------------------------------------------------------
# CCX-P4 Allocation-Publish (Vertrag 2026-11-13 §7)
# ---------------------------------------------------------------------------

ALLOCATION_DRAFT_NOTICE = "Entwurf – Soll-Allokation nicht publiziert"


@router.get("/mandates/{mandate_id}/allocation-publication",
            response_model=AllocationPublicationOverviewResponse)
def get_allocation_publication(
    mandate_id: str,
    db: Session = Depends(get_db),
    # H-224 (Rollen-Vollaudit): Pruefung ohne Schreibwirkung -- auch Rolle "Lesend".
    current_user: User = Depends(require_client_flow_reader),
):
    """CCX-P4: Publikationsstatus der aktuellen Soll-Allokation (Pruefung ohne
    Schreibwirkung). ``can_publish`` nur, wenn alle Gates gruen sind; sonst
    katalogisierte ``blocker_codes``.

    KN-B / E2E2-05: ``freshness`` (abgeleitet, Datensatz append-only): eine
    publizierte, aber nicht mehr FRESHe Allokation erscheint als
    ``PUBLICATION_INVALID`` mit konkreter Ursache (z. B. "Wechselkurs USD
    geändert")."""
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    overview = publication_overview(db, mandate)
    state = active_publication_state(db, mandate)
    out = apply_publication_freshness(overview, publication_freshness(db, mandate, state))
    # P5b / N-925-04: Envelope-Bezug (Pruefnummer, Fassung) fuer Classic.
    return {**out, "decision_envelope": decision_envelope_reference(db, mandate)}


@router.post("/mandates/{mandate_id}/allocation-publication",
             response_model=AllocationPublicationResponse, status_code=201)
def post_allocation_publication(
    mandate_id: str,
    body: AllocationPublishRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor),
):
    """CCX-P4: publiziert genau den geprueften Stand (``validation_hash``) der
    aktuellen Soll-Allokation -- generiert oder manuell, derselbe Gate.
    Ablehnung: ``CCX_ALLOCATION_NOT_PUBLISHABLE`` (Blocker-Codes),
    ``CCX_VALIDATION_HASH_MISMATCH`` (Mutation nach Pruefung),
    ``CCX_APPROVAL_BINDING_MISSING`` (Vier Augen), ``CCX_PUBLICATION_RACE``
    (paralleler Publisher); jeweils mit Audit, ohne Fallback."""
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    decision = publish_allocation(
        db, mandate, user=current_user,
        expected_validation_hash=body.validation_hash,
        expected_target_allocation_id=body.target_allocation_id,
        single_approver_attestation=body.single_approver_attestation,
        attestation_reason=body.attestation_reason,
        ip_address=_extract_client_ip(request),
    )
    invalidate_advisory_cache(mandate_id)
    return AllocationPublicationResponse(
        publication_id=decision.id, mandate_id=decision.mandate_id,
        target_allocation_id=decision.target_allocation_id, envelope_id=decision.envelope_id,
        publication_sequence=decision.publication_sequence, validation_hash=decision.validation_hash,
        approval_hash=decision.approval_hash, approval_mode=decision.approval_mode,
        approval_mode_label=approval_mode_label(decision.approval_mode),
        approved_at=decision.approved_at, approved_by=decision.approved_by,
        published_envelope_hash=decision.published_envelope_hash,
        eligible_approver_count=decision.eligible_approver_count,
        single_person_firm=decision.single_person_firm,
    )


# ---------------------------------------------------------------------------
# ROL-05 (CTO-Entscheid H-180): Freigabe-Inbox fuer die Vier-Augen-Publikation
# ---------------------------------------------------------------------------
# Die Zweitperson (Firmen-Admin oder die benannte externe Pruefperson) sieht
# hier NUR die zur Freigabe vorgelegten Akten ihrer Firma (versiegelter
# Beratungsentscheid ohne aktive Publikation), datenminimiert, und gibt genau
# den geprueften Stand frei -- ohne volle Kundensicht. Eigene Vorbereitungen
# erscheinen nicht (Vier Augen); Berater publizieren nicht allein, die
# Einzelfreigabe der Ein-Personen-Firma bleibt im Mandat (POST oben).
PUBLICATION_INBOX_ROLES: tuple[str, ...] = ("admin", COMPLIANCE_REVIEWER_ROLE)
_INBOX_BUCKETS = ("equities", "bonds", "real_estate", "alternatives", "liquidity")


def _publication_inbox_user(current_user: User = Depends(require_compliance_approver)) -> User:
    if current_user.role not in PUBLICATION_INBOX_ROLES:
        raise HTTPException(status_code=403, detail="Nur fuer die Zweitperson der Firma (Admin oder Pruefperson)")
    return current_user


def _inbox_allocation_fields(db: Session, target_allocation_id: str | None) -> dict:
    ta = (db.query(TargetAllocation).filter(TargetAllocation.id == target_allocation_id).first()
          if target_allocation_id else None)
    if ta is None:
        return {}
    return {
        "targets_bps": {b: int(getattr(ta, f"target_{b}_bps") or 0) for b in _INBOX_BUCKETS},
        "bands_bps": {b: [int(getattr(ta, f"band_{b}_min_bps") or 0), int(getattr(ta, f"band_{b}_max_bps") or 0)]
                      for b in _INBOX_BUCKETS},
    }


def _inbox_client_name(mandate: Mandate) -> str | None:
    client = getattr(mandate, "client", None)
    if client is None:
        return None
    name = " ".join(
        part for part in (str(getattr(client, "first_name", "") or "").strip(),
                          str(getattr(client, "last_name", "") or "").strip()) if part
    )
    return name or None


def _publication_inbox(db: Session, user: User) -> list[tuple[Mandate, dict]]:
    tenant_id = tenant_id_for_new_record(user)
    items: list[tuple[Mandate, dict]] = []
    for envelope in publication_inbox_envelopes(db, tenant_id):
        if envelope.sealed_by and same_person(db, user.id, envelope.sealed_by):
            continue
        mandate = db.query(Mandate).filter(
            Mandate.id == envelope.mandate_id, Mandate.tenant_id == tenant_id, Mandate.deleted_at.is_(None),
        ).first()
        if mandate is None:
            continue
        overview = publication_overview(db, mandate)
        if overview.get("already_published") or overview.get("envelope_id") != envelope.id:
            continue
        preparer = db.query(User).filter(User.id == envelope.sealed_by).first() if envelope.sealed_by else None
        items.append((mandate, {
            "mandate_id": str(mandate.id),
            "mandate_number": mandate.mandate_number,
            # ROL-b (CTO-Entscheid H-187): die freigebende Person darf die
            # vorgelegte Akte identifizieren -- Kundenname, sonst nichts.
            "client_name": _inbox_client_name(mandate),
            "mandate_type": getattr(mandate, "mandate_type", None),
            "prepared_by": envelope.sealed_by,
            "prepared_by_name": getattr(preparer, "full_name", None),
            "sealed_at": envelope.sealed_at,
            "target_allocation_id": overview.get("target_allocation_id"),
            "validation_hash": overview["validation_hash"],
            "can_publish": bool(overview.get("can_publish")),
            "blocker_codes": list(overview.get("blocker_codes") or []),
            **_inbox_allocation_fields(db, overview.get("target_allocation_id")),
        }))
    return items


@router.get("/publication-inbox", response_model=list[PublicationInboxItem])
def get_publication_inbox(
    db: Session = Depends(get_db),
    current_user: User = Depends(_publication_inbox_user),
):
    """ROL-05: zur Freigabe vorgelegte Akten der eigenen Firma (datenminimiert)."""
    return [item for _mandate, item in _publication_inbox(db, current_user)]


@router.post("/publication-inbox/{mandate_id}/approve",
             response_model=AllocationPublicationResponse, status_code=201)
def approve_from_publication_inbox(
    mandate_id: str,
    body: PublicationInboxApproveRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(_publication_inbox_user),
):
    """ROL-05: Vier-Augen-Freigabe einer vorgelegten Akte. Nicht vorgelegt,
    fremde Firma oder eigene Vorbereitung -> 404 (keine Auskunft)."""
    if current_user.role == COMPLIANCE_REVIEWER_ROLE:
        assert_compliance_reviewer_ready(current_user)
    match = next((m for m, item in _publication_inbox(db, current_user) if item["mandate_id"] == mandate_id), None)
    if match is None:
        raise HTTPException(status_code=404, detail="Keine zur Freigabe vorgelegte Akte gefunden")
    decision = publish_allocation(
        db, match, user=current_user,
        expected_validation_hash=body.validation_hash,
        expected_target_allocation_id=body.target_allocation_id,
        single_approver_attestation=False,
        attestation_reason=None,
        ip_address=_extract_client_ip(request),
    )
    invalidate_advisory_cache(mandate_id)
    return AllocationPublicationResponse(
        publication_id=decision.id, mandate_id=decision.mandate_id,
        target_allocation_id=decision.target_allocation_id, envelope_id=decision.envelope_id,
        publication_sequence=decision.publication_sequence, validation_hash=decision.validation_hash,
        approval_hash=decision.approval_hash, approval_mode=decision.approval_mode,
        approval_mode_label=approval_mode_label(decision.approval_mode),
        approved_at=decision.approved_at, approved_by=decision.approved_by,
        published_envelope_hash=decision.published_envelope_hash,
        eligible_approver_count=decision.eligible_approver_count,
        single_person_firm=decision.single_person_firm,
    )


@router.get("/mandates/{mandate_id}/target-allocation/published",
            response_model=TargetAllocationResponse)
def get_published_allocation(
    mandate_id: str,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """CCX-P4: die aktive, gueltig publizierte Soll-Allokation -- der einzige
    Lesepfad, der eine Allocation als aktiv liefert. Ohne gueltige
    Publikation ``CCX_ALLOCATION_NOT_PUBLISHABLE`` (409, Audit), nie ein
    Entwurf und nie eine aeltere Publikation."""
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    state = require_published_allocation(
        db, mandate, channel="api_published_allocation", user=current_user,
        ip_address=_extract_client_ip(request),
    )
    ta = db.query(TargetAllocation).filter(
        TargetAllocation.id == state.target_allocation_id,
        TargetAllocation.mandate_id == mandate_id,
    ).first()
    if ta is None:
        raise DomainError(ReasonCode.CCX_ALLOCATION_NOT_PUBLISHABLE,
                          "Die publizierte Soll-Allokation ist nicht mehr vorhanden.", http_status=409)
    ta.publication_status = state.status
    return _withhold_solver_stress(ta, TargetAllocationResponse, db)


@router.post("/mandates/{mandate_id}/target-allocation/sensitivity",
             response_model=AllocationSensitivityResponse)
def goal_target_sensitivity(
    mandate_id: str,
    body: AllocationSensitivityRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor),
):
    """Phase 6 FE-Optimizer-Panel: ein einzelnes Goal um delta_pct verschieben
    und neuen Solver-Lauf zurueckliefern (mit gepinntem Seed = identische
    Scenarios = sauberes Apples-to-Apples-Delta).

    Gibt 409 wenn OPTIMIZER_MODE != 'stochastic' oder kein Risikoprofil.
    Gibt 404 wenn Goal nicht zum Mandanten gehoert.

    FINMA-Trace: jeder Aufruf wird als SENSITIVITY-Eintrag im AuditLog
    persistiert (mandate, goal, delta).
    """
    # RESOURCE-003 (Codex-Audit 2026-08-27): siehe generate_target_allocation_endpoint
    # oben -- Admission-Check vor jedem Datenladen, Sensitivity ruft den
    # Solver sogar zweimal (Baseline + Counterfactual) auf.
    with _admit_solver_slot():
        mandate = _get_mandate_or_404(mandate_id, db, current_user)
        # N-888-01: Sensitivity rechnet auf der aktuellen Allokation; deren
        # Praeferenzen muessen die Kundenausschluesse einhalten.
        assert_sustainability_preference_floor(
            db, mandate, None, channel="sensitivity",
            audit=_floor_audit(db, current_user, mandate, request),
        )
        try:
            result = evaluate_goal_sensitivity(
                db=db,
                mandate=mandate,
                user_id=current_user.id,
                goal_id=body.goal_id,
                target_delta_pct=body.target_delta_pct,
                # Sprint U-P5 Fix H9: Horizon-Perturbation optional
                horizon_delta_years=getattr(body, "horizon_delta_years", 0),
            )
        except ValueError as exc:
            msg = str(exc)
            if "nicht gefunden" in msg.lower():
                raise HTTPException(status_code=404, detail=msg)
            raise HTTPException(status_code=409, detail=msg)
        # Phase 6.3: AuditLog-Eintrag fuer FINMA-Trace. record_id = goal_id, weil
        # die Sensitivity sich auf ein konkretes Goal bezieht; new_value = delta_pct
        # damit forensisch nachvollziehbar ist welche Schieber bewegt wurden.
        log(db, user_id=current_user.id, user_name=current_user.full_name,
            table_name="goals", record_id=body.goal_id, action="SENSITIVITY",
            new_value=str(body.target_delta_pct),
            mandate_id=mandate_id, client_id=mandate.client_id,
            ip_address=_extract_client_ip(request))
        db.commit()
    return result


# ============================================================================
# Sprint U-P12 (2026-05-20): Depot-Check pro Mandant
#
# Endpoint liefert eine vollstaendige Diversifikations-Analyse:
# - IST-vs-SOLL pro Asset-Klasse (Bands)
# - Country/Sector/Currency-Exposure aggregiert aus Produkt-Tiefe
# - Konzentrations-HHI pro Dimension
# - Top-10-Positionen + Fund-Charakteristika (TER/Duration/ESG)
# - Liquiditaets-Profil + automatische Warnings
# ============================================================================


@router.get("/mandates/{mandate_id}/external-holdings", response_model=ExternalHoldingsResponse)
def list_external_holdings(
    mandate_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """K3 / N-915-06: Titel ausserhalb der Empfehlung je Depot, mit Status
    (dieselbe Bewertung wie Depotcheck, Depot-Snapshot und Handelsliste)."""
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    return ExternalHoldingsResponse(**external_holdings_overview(db, mandate))


@router.put("/mandates/{mandate_id}/external-holdings/{wp_id}", response_model=ExternalHoldingsResponse)
def put_external_holdings(
    mandate_id: str,
    wp_id: str,
    body: ExternalHoldingsUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor),
):
    """K3 / N-915-06: ersetzt die Fremdtitel eines Depots im Beratungsvermoegen.
    Wie jede Bestandsaenderung macht das den versiegelten Entscheid STALE
    (Freshness-Hook ``positions``); nichts wird automatisch neu berechnet."""
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    items = [{**item.model_dump(), "valuation_date": item.valuation_date.isoformat() if item.valuation_date else None}
             for item in body.items]
    try:
        changed = replace_external_holdings(db, mandate, wp_id, items, now=_now())
    except ExternalHoldingsWriteError as exc:
        db.rollback()
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    if changed is not None:
        depot_id, old_count, new_count = changed
        log(db, user_id=current_user.id, user_name=current_user.full_name,
            table_name="wealth_positions", record_id=str(depot_id), action="UPDATE",
            field_name="external_holdings_json", old_value=f"{old_count} Titel", new_value=f"{new_count} Titel",
            client_id=mandate.client_id, mandate_id=str(mandate.id))
        db.commit()
        # Die Titel haengen am Kunden: alle seine Mandate (wie routers/wealth.py).
        for (other_id,) in db.query(Mandate.id).filter(Mandate.client_id == mandate.client_id).all():
            invalidate_advisory_cache(str(other_id))
    return ExternalHoldingsResponse(**external_holdings_overview(db, mandate))


def _side_fee_payload(model) -> dict | None:
    if model is None:
        return None
    data = model.model_dump(exclude_none=True)
    if data.get("as_of") is not None:
        data["as_of"] = data["as_of"].isoformat()
    return data


def _invalidate_client_mandates(db: Session, client_id) -> None:
    for (other_id,) in db.query(Mandate.id).filter(Mandate.client_id == client_id).all():
        invalidate_advisory_cache(str(other_id))


@router.get("/mandates/{mandate_id}/provider-fees", response_model=ProviderFeesResponse)
def list_provider_fees(
    mandate_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """H-316: Vermoegensverwaltungsgebuehr des heutigen Anbieters je Depot im
    Beratungsvermoegen, mit Status der Erfassung (erfasst fuer k von n Depots)."""
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    return ProviderFeesResponse(**provider_fees_overview(db, mandate))


@router.put("/mandates/{mandate_id}/provider-fees/{wp_id}", response_model=ProviderFeesResponse)
def put_provider_fee(
    mandate_id: str,
    wp_id: str,
    body: ProviderFeeUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor),
):
    """H-316: setzt oder entfernt (``fee`` = null) die Gebuehr eines Depots.
    Wie jede Bestandsaenderung meldet das die gespeicherte Prognose als
    veraltet (Input-Hash); nichts wird still neu gerechnet."""
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    try:
        changed = replace_provider_fee(db, mandate, wp_id, _side_fee_payload(body.fee), now=_now())
    except SideFeeWriteError as exc:
        db.rollback()
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    if changed is not None:
        depot_id, old_text, new_text = changed
        log(db, user_id=current_user.id, user_name=current_user.full_name,
            table_name="wealth_positions", record_id=str(depot_id), action="UPDATE",
            field_name="provider_fee_json", old_value=old_text, new_value=new_text,
            client_id=mandate.client_id, mandate_id=str(mandate.id))
        db.commit()
        _invalidate_client_mandates(db, mandate.client_id)  # Depot haengt am Kunden
    return ProviderFeesResponse(**provider_fees_overview(db, mandate))


@router.get("/mandates/{mandate_id}/benchmark-fee", response_model=BenchmarkFeeResponse)
def get_benchmark_fee(
    mandate_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """H-316: angenommene Gebuehr eines investierbaren Benchmarks (sonst Index vor Kosten)."""
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    return BenchmarkFeeResponse(**benchmark_fee_overview(mandate))


@router.put("/mandates/{mandate_id}/benchmark-fee", response_model=BenchmarkFeeResponse)
def put_benchmark_fee(
    mandate_id: str,
    body: BenchmarkFeeUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor),
):
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    try:
        changed = set_benchmark_fee(mandate, _side_fee_payload(body.fee), now=_now())
    except SideFeeWriteError as exc:
        db.rollback()
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    if changed is not None:
        old_text, new_text = changed
        log(db, user_id=current_user.id, user_name=current_user.full_name,
            table_name="mandates", record_id=str(mandate.id), action="UPDATE",
            field_name="benchmark_fee_json", old_value=old_text, new_value=new_text,
            client_id=mandate.client_id, mandate_id=str(mandate.id))
        db.commit()
        invalidate_advisory_cache(str(mandate.id))
    return BenchmarkFeeResponse(**benchmark_fee_overview(mandate))


@router.get("/mandates/{mandate_id}/depot-check")
def get_depot_check(
    mandate_id: str,
    analysis_snapshot_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Vollstaendiger Depot-Check fuer das Mandat.

    Defensive: kein Crash bei fehlenden Daten. Returnt was berechnen geht +
    Liste der Warnings/Empfehlungen.

    DEPOT-E2E-SNAPSHOT-001: mit ``analysis_snapshot_id`` der gespeicherte,
    an einen Depot-Snapshot gebundene Depot-Check (derselbe, den das PDF
    liest) statt einer Live-Berechnung; Manipulation -> 409.
    """
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    if analysis_snapshot_id is not None:
        return _stored_depot_check_or_http(db, mandate, analysis_snapshot_id)
    result = compute_depot_check(db, mandate)
    # SUITABILITY-DETECTOR-AVAILABILITY-001: Status der HouseMatrix-Referenz
    # (dieselbe Aufloesung wie im Depotcheck-PDF) ausgewiesen statt still
    # weggelassen; bei "unavailable" mit Reason-Code + Hinweistext.
    from services.house_matrix_benchmark import resolve_depotcheck_benchmark

    result["house_matrix_benchmark"] = resolve_depotcheck_benchmark(
        db, mandate,
    ).public()
    # H-310b (Pruefer B 5.6): die App liest diese LIVE-Antwort -- deutsche
    # Sektornamen wie in der gespeicherten Antwort und im PDF.
    result["sector_labels"] = sector_labels(
        result.get("sector_exposure_bps"), result.get("soll_sector_exposure_bps"))
    # H-310b A2: Ueberleitung je Vermoegensposition (nur Antwort).
    result["vermoegensbasis_aufschluesselung"] = wealth_basis_breakdown(db, mandate, result)
    # H-316 §5.1: Kostenvergleich heute (Anbietergebuehr) gegen vorgeschlagen (nur Antwort).
    result["cost_comparison"] = live_cost_comparison(db, mandate)
    return result


@router.get("/mandates/{mandate_id}/advisory-report")
def get_advisory_report(
    mandate_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Sprint U-P21: Voller 15-Seiten Advisory-Report als JSON.

    Konsumiert von der React-Sub-App (ares-desktop/frontend/reporting/,
    folgt in U-P22) und vom Server-PDF (U-P26). Berater-Auth via
    get_current_user, gleiche Pattern wie Depot-Check-Endpoint.
    """
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    # C-890-01 N-897-01: kundenwirksamer Bericht -> zentrales Wiedervorlage-Gate.
    assert_kyc_review_release_eligible(
        db, mandate, channel=CHANNEL_CLIENT_PDF,
        on_block=release_block_audit(
            db, user=current_user, ip_address=None, mandate_id=mandate.id,
            field_name="client_report_blocked", set_tenant_context=set_tenant_context,
        ),
    )
    # Codex H-297b F1: dasselbe Produktfreigabe-Vorgate wie die Kunden-PDFs.
    assert_client_output_product_release(
        db, mandate, channel=CHANNEL_CLIENT_PDF,
        audit=gate_block_audit(
            db, user=current_user, mandate=mandate, ip_address=None,
            table_name="product_eligibility_rules", field_name="product_data_reapproval_blocked",
            set_tenant_context=set_tenant_context,
        ),
    )
    report = cached_compute_advisory_report(db, mandate, advisor=current_user)
    # N-897-12: ohne jede KYC-Bestaetigung als Entwurf vor Vertragsabschluss.
    if isinstance(report, dict):
        report = {**report, "kyc_draft_notice": KYC_DRAFT_NOTICE if kyc_release_is_draft(db, mandate) else None}
        # CCX-P4: der Bericht zeigt die Strategie nur als publiziert, wenn sie
        # gueltig publiziert ist (tiefe Pruefung); sonst als Entwurf.
        state = active_publication_state(db, mandate)
        # KN-B / E2E2-05: abgeleitete Frische (veraltet mit Ursache).
        freshness = publication_freshness(db, mandate, state)
        published = state.published and freshness.get("status") != "STALE"
        publication = {"status": state.status, "reason_code": state.reason_code,
                       "approval_mode_label": approval_mode_label(state.approval_mode) if published else None,
                       "freshness": freshness}
        if state.published and not published:
            publication.update(status="PUBLICATION_INVALID", reason_code=ReasonCode.CCX_INPUT_STALE.value)
        # P5b / N-925-04: Envelope-Bezug (Pruefnummer, Fassung) fuer React.
        publication["decision_envelope"] = decision_envelope_reference(db, mandate)
        report = {
            **report,
            # N-910-02: Kennzeichnung der Freigabeart in der Berater-Ansicht
            # (nicht in Kunden-PDFs -- interne Governance).
            "allocation_publication": publication,
            "allocation_draft_notice": None if published else ALLOCATION_DRAFT_NOTICE,
        }
    # Codex H-297 C297-01 (c): Gate und ausgegebene Werte aus derselben
    # freigegebenen Produktdaten-Version -- nach dem Lesen erneut pruefen.
    assert_client_output_product_release(
        db, mandate, channel=CHANNEL_CLIENT_PDF,
        audit=gate_block_audit(
            db, user=current_user, mandate=mandate, ip_address=None,
            table_name="product_eligibility_rules", field_name="product_data_reapproval_blocked",
            set_tenant_context=set_tenant_context,
        ),
    )
    return report


# ---------------------------------------------------------------------------
# Sprint U-P28 — Berater-Overrides für den Advisory-Report.
# Eine Zeile pro Mandat (UNIQUE auf mandate_id); GET liefert die Override-
# Texte falls vorhanden, sonst leere Defaults. PUT macht Upsert. Der
# Aggregator (services.advisory_report) konsumiert diese Tabelle und fällt
# pro Feld auf den Auto-Default-Text zurück, wenn keine Override gepflegt ist.

def _parse_json_list(raw: Optional[str]) -> list[str]:
    """Defensiv: kein JSON in der DB → leere Liste, nicht Crash."""
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if not isinstance(parsed, list):
        return []
    return [str(item) for item in parsed if item is not None]


def _serialize_notes(
    notes, *, history_limit: int = 20, history_offset: int = 0
) -> dict:
    # L2c (H-192): ``notes`` ist die geoeffnete Sicht aus
    # services.notes_versioning.report_notes_current (versiegelte, append-only
    # Versionen); die Historie wird paginiert (RESOURCE-002 Teil 2).
    page, total = _notes_versioning.history_page(
        notes, limit=history_limit, offset=history_offset
    )
    return {
        "id": notes.id,
        "mandate_id": notes.mandate_id,
        "aa_anmerkungen": notes.aa_anmerkungen,
        "waehrungen_erklaerung": notes.waehrungen_erklaerung,
        "branchen_analyse": notes.branchen_analyse,
        "vorgehen_block_optimierungen": notes.vorgehen_block_optimierungen,
        "vorgehen_block_zielstrategie": notes.vorgehen_block_zielstrategie,
        "vorgehen_offene_fragen": _parse_json_list(notes.vorgehen_offene_fragen_json),
        "vorgehen_naechster_termin": notes.vorgehen_naechster_termin,
        "vorgehen_todos": _parse_json_list(notes.vorgehen_todos_json),
        "vorgehen_dokumente": _parse_json_list(notes.vorgehen_dokumente_json),
        "last_edited_by": notes.last_edited_by,
        "last_edited_at": notes.last_edited_at,
        "created_at": notes.created_at,
        "updated_at": notes.updated_at,
        "previous_versions": page,
        "previous_versions_total": total,
    }


_REPORT_NOTES_TAMPERED_DETAIL = {
    "reason_code": "ADVISORY_LOG_INTEGRITY_FAILED",
    "entry_kind": "report_notes",
    "message": (
        "Die Prüfsumme der Berichtsnotizen passt nicht zu ihrem Inhalt. Eine "
        "gespeicherte Fassung wurde nach dem Speichern verändert oder ist "
        "beschädigt. Bitte die Datenbank prüfen lassen (Sicherung); neue "
        "Notizen werden bis dahin nicht gespeichert."
    ),
}


@router.get("/mandates/{mandate_id}/report-notes", response_model=ReportNotesResponse)
def get_report_notes(
    mandate_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    # RESOURCE-002 Teil 2 (Codex-Audit 2026-08-27): History-Pagination statt
    # immer voller, unbegrenzt wachsender Liste. Default (20/0) ist
    # rueckwaertskompatibel fuer bestehende Clients, die previous_versions
    # gar nicht konsumieren (siehe reportNotes.ts) -- neuere Versionen bleiben
    # ueber history_offset weiterhin abrufbar, previous_versions_total
    # zeigt an ob mehr existiert (kein stilles Abschneiden).
    history_limit: int = Query(default=20, ge=1, le=200),
    history_offset: int = Query(default=0, ge=0),
):
    """U-P28: Berater-Overrides fuer den Advisory-Report.

    Leere Zeile (noch nichts gepflegt) → leere Response mit nur `mandate_id`
    gesetzt. Die Sub-App und das PDF konsumieren denselben Aggregator und
    fallen pro Feld auf den Auto-Default-Text zurueck.
    """
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    notes = _notes_versioning.report_notes_current(db, mandate.id, client_id=mandate.client_id)
    if notes is None:
        return ReportNotesResponse(mandate_id=mandate.id)
    return ReportNotesResponse(
        **_serialize_notes(notes, history_limit=history_limit, history_offset=history_offset)
    )


@router.put("/mandates/{mandate_id}/report-notes", response_model=ReportNotesResponse)
def put_report_notes(
    mandate_id: str,
    body: ReportNotesUpdate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor),
):
    """U-P28: Upsert der Berater-Overrides.

    L2c (H-192): Versionierung statt Ueberschreiben -- jede Aenderung legt
    eine append-only Version mit versiegelten Freitexten an (DSG-Loeschung
    per Crypto-Shred). Die Kopfzeile traegt nur Metadaten (Audit-Anchor
    `last_edited_by` + `last_edited_at`, `created_at` beim ersten Insert).
    """
    report_notes_current = _notes_versioning.report_notes_current
    enforce_data_classification(body.data_classification)
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    current = report_notes_current(db, mandate.id, client_id=mandate.client_id)
    if current is not None and current.text_state == "veraendert":
        raise HTTPException(status_code=409, detail=_REPORT_NOTES_TAMPERED_DETAIL)
    notes = (
        db.query(MandateReportNotes)
        .filter(MandateReportNotes.mandate_id == mandate.id)
        .first()
    )

    now = _now()
    if notes is None:
        notes = MandateReportNotes(
            id=new_uuid(),
            mandate_id=mandate.id,
            created_at=now,
            updated_at=now,
            last_edited_by=current_user.id,
            last_edited_at=now,
        )
        db.add(notes)

    # Felder — None laesst das bestehende Feld unangetastet
    # (Schritt-fuer-Schritt-Bearbeitung in der Sub-App), `""` setzt explizit
    # auf leer und triggert damit den Auto-Default-Fallback im Aggregator.
    values: dict[str, Any] = {}
    for field in (
        "aa_anmerkungen", "waehrungen_erklaerung", "branchen_analyse",
        "vorgehen_block_optimierungen", "vorgehen_block_zielstrategie",
        "vorgehen_naechster_termin",
    ):
        raw = getattr(body, field)
        if raw is not None:
            values[field] = raw or None
    for field in ("vorgehen_offene_fragen", "vorgehen_todos", "vorgehen_dokumente"):
        raw = getattr(body, field)
        if raw is not None:
            values[f"{field}_json"] = json.dumps([str(item) for item in raw])

    try:
        _notes_versioning.save_report_notes_version(
            db, notes, client_id=mandate.client_id, values=values,
            edited_by=current_user.id, edited_at=now,
        )
    except _notes_versioning.ProtocolTextSealError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    notes.last_edited_by = current_user.id
    notes.last_edited_at = now
    notes.updated_at = now

    # Audit-Eintrag in dieselbe Transaktion einbinden, damit Notes und
    # Audit-Log zusammen committed werden (FINMA-Anforderung).
    db.flush()
    log(
        db,
        user_id=current_user.id,
        user_name=current_user.full_name,
        table_name="mandate_report_notes",
        record_id=notes.id,
        action="UPDATE",
        mandate_id=mandate.id,
        client_id=mandate.client_id,
        ip_address=_extract_client_ip(request),
    )
    db.commit()
    # U-19: Cache invalidieren, damit die naechste GET /advisory-report den
    # frisch gespeicherten Override sofort sieht (statt bis zu TTL-Sekunden
    # auf Auto-Default-Cache zu zeigen).
    invalidate_advisory_cache(mandate.id)
    return ReportNotesResponse(
        **_serialize_notes(report_notes_current(db, mandate.id, client_id=mandate.client_id))
    )


@router.get("/admin/stress-model")
def get_stress_model_status(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_installation_operator),
):
    """h357b (Codex C-H357-04) / A1210-02: Sicht auf die Modellreihe
    Obligationen Schweiz im Stress -- Freigabestand (Datensatz mit Gremium,
    Datum, Version, Hash, zwei Benutzer-IDs), offene Antraege, Vorschlag,
    Kalibrierung mit MAE, Bias und Rundungsunsicherheit der Referenz
    (+-5 bp) und die Modellwerte; ohne gueltige Freigabe «nicht freigegeben»."""
    return stress_model_admin_view(db)


@router.post("/admin/stress-model/releases", status_code=201)
def propose_stress_model_release_endpoint(
    body: StressModelReleaseProposal,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_installation_operator),
):
    """A1210-02: Antrag auf Freigabe (gibt nie selbst frei)."""
    row = propose_stress_model_release(db, current_user, committee=body.committee, decided_on=body.decided_on,
                                       decision_reference=body.decision_reference, terms=body.terms)
    db.commit()
    return {"id": row.id, "status": row.status}


@router.post("/admin/stress-model/releases/{release_id}/decision")
def decide_stress_model_release_endpoint(
    release_id: str,
    body: StressModelReleaseDecisionIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_installation_operator),
):
    """A1210-02: Freigabe oder Ablehnung durch eine zweite Person (Benutzer-ID)."""
    row = decide_stress_model_release(db, current_user, release_id, approve=body.approve)
    db.commit()
    return {"id": row.id, "status": row.status}


@router.post("/admin/stress-model/releases/{release_id}/revocation")
def revoke_stress_model_release_endpoint(
    release_id: str,
    body: StressModelReleaseRevocation,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_installation_operator),
):
    """A1210-02: Widerruf einer Freigabe (wirkt ab der naechsten Rechnung)."""
    row = revoke_stress_model_release(db, current_user, release_id, reason=body.reason)
    db.commit()
    return {"id": row.id, "status": row.status}


@router.get("/mandates/{mandate_id}/backtest/stress-replays")
def get_backtest_stress_replays(
    mandate_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Sprint U-P13: Historische Stress-Szenarien (Dotcom 2000-2002, GFC
    2008, Covid 2020, Bonds-Crash 2022, Stagflation 1973-74) angewandt
    auf die SOLL-Gewichtung der gueltigen Target-Allocation des Mandates.

    Stress-Replay der empfohlenen SOLL-Allokation (nicht des aktuellen
    Depots): IST-Bestaende fliessen nicht ein (``scope`` =
    ``approved_target_allocation``, ``scope_label`` fuer die Anzeige).

    Foundation-Variante mit hartcodierten Returns. Voll-Pipeline mit
    historischer Time-Series kommt in Sprint U-P11.
    """
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    require_backtest_customer_release()  # H-294
    return gated_stress_replays(db, mandate, event_basis=soll_event_basis(db, mandate))  # H-314 W4-1


@router.get("/optimizer-policies", response_model=list[OptimizerPolicyResponse])
def list_optimizer_policies_read(
    include_historic: bool = True,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_reference_data_reader),
):
    """Sprint U-P15: Read-only Policy-Liste für Advisor-UI (A/B-Backtest-
    Selektoren). Im Gegensatz zu /admin/optimizer-policies erfordert dieser
    Endpoint kein Admin-Recht — er liefert nur die schlanke Liste ohne
    HouseMatrix-Detail-Rows.
    """
    q = db.query(OptimizerPolicy)
    if not include_historic:
        q = q.filter(OptimizerPolicy.is_current == 1)
    return q.order_by(
        OptimizerPolicy.policy_name.asc(),
        OptimizerPolicy.version.desc(),
    ).all()


@router.get("/mandates/{mandate_id}/backtest/ab")
def get_backtest_ab(
    mandate_id: str,
    policy_a: str,
    policy_b: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Sprint U-P15: A/B-HouseMatrix-Backtest.

    Vergleicht zwei OptimizerPolicy-Versionen auf dem Risikoprofil des
    Mandates und liefert Bucket-Gewichtung, Risk-Metriken (Return/Vol/
    Sharpe/TER) und Stress-Replays pro Policy + Diff-Strukturen.

    Read-only: kein DB-Mutation, kein Audit-Log nötig.

    Fehler:
        400: policy_a == policy_b
        404: eine der Policies nicht gefunden
        409: Assessment fehlt oder keine aktive CMA
    """
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    require_backtest_customer_release()  # H-294
    try:
        return run_ab_backtest(db, mandate, policy_a, policy_b)
    except ValueError as exc:
        msg = str(exc)
        if "müssen unterschiedlich" in msg:
            raise HTTPException(status_code=400, detail=msg)
        if "nicht gefunden" in msg:
            raise HTTPException(status_code=404, detail=msg)
        raise HTTPException(status_code=409, detail=msg)


@router.get("/mandates/{mandate_id}/backtest/strategy", response_model=StrategyBacktestResponse,
            response_model_exclude_unset=True)
def get_strategy_backtest(
    mandate_id: str,
    start_year: int | None = None,
    end_year: int | None = None,
    benchmark_equities_bps: int | None = None,
    benchmark_bonds_bps: int | None = None,
    benchmark_real_estate_bps: int | None = None,
    benchmark_alternatives_bps: int | None = None,
    benchmark_liquidity_bps: int | None = None,
    resolution: str = "annual",
    # Bug-#8a (2026-06-07): Fee-Inputs in bps p.a.
    # strategy_fee_bps = TER + Beratungs-/Depotgebuehren der SOLL-Strategie.
    # benchmark_fee_bps = Fee, die der Benchmark (z.B. ein passives ETF-
    # Mandat) realistisch traegt. Bei 0 = Brutto-Index (theoretisch nicht
    # investierbar, aber als oberer Vergleichsanker nuetzlich).
    # H-316 N5: Grenzen 0 bis 500 bp (0 % bis 5 %) -- 422 statt stillem Klemmen.
    strategy_fee_bps: Annotated[int | None, Query(ge=0, le=500)] = None,
    benchmark_fee_bps: Annotated[int | None, Query(ge=0, le=500)] = None,
    # H-316: MWST und Produktkosten (offengelegt, nicht abgezogen) des Benchmarks.
    benchmark_fee_vat_status: Literal["plus_vat", "incl_vat", "no_vat"] | None = None,
    benchmark_fee_vat_rate_bps: Annotated[int | None, Query(ge=1, le=3000)] = None,
    benchmark_product_costs_bps: Annotated[int | None, Query(ge=0, le=500)] = None,
    # Phase 3 Sub-Asset (2026-06-09): Optional Benchmark auf Sub-Asset-
    # Granularitaet (z.B. SMI/SPI/SPX statt nur 'Aktien'). Format:
    # 'Key1:bps,Key2:bps' (Komma-getrennt, Doppelpunkt zwischen
    # Sub-Asset-Schluessel und Gewicht). Sub-Asset-Catalog in
    # services/market_data/symbol_catalog.py.
    benchmark_sub_assets: str | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Sprint U-P17: SOLL-Strategie-Backtest auf historischen Jahresrenditen.

    Wendet die aktuelle TargetAllocation (Bucket-Gewichte) auf die Jahres-
    renditen aus admin/system/annual-returns an. Beratungsvermögen als
    Initial-Kapital (Snapshot aus advisory_wealth_at_generation_rappen,
    fallback aktuelle WealthPositions-Summe).

    Liefert für SOLL beide Pfade (mit / ohne jährlichem Rebalancing).
    Optional gleiche Methode auf einen frei konfigurierbaren Benchmark-Mix.

    Query-Params:
        start_year, end_year — optional, default = max verfügbarer Bereich
        benchmark_*_bps — optional, alle 5 zusammen ergeben den Benchmark.
            Wenn alle None, kein Benchmark. Summe wird auf 10000 normalisiert.
        benchmark_sub_assets — optional Sub-Asset-Benchmark, Format
            'Key1:bps,Key2:bps' (Phase 3 Sub-Asset-Sprint 2026-06-09).

    Read-only, kein Audit-Log.
    """
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    require_backtest_customer_release()  # H-294
    bm_inputs = {
        "equities": benchmark_equities_bps,
        "bonds": benchmark_bonds_bps,
        "real_estate": benchmark_real_estate_bps,
        "alternatives": benchmark_alternatives_bps,
        "liquidity": benchmark_liquidity_bps,
    }
    benchmark = (
        {k: int(v) for k, v in bm_inputs.items() if v is not None}
        if any(v is not None for v in bm_inputs.values())
        else None
    )
    sub_benchmark = _parse_sub_asset_benchmark_query(benchmark_sub_assets)
    # MC-CONTEXT-001: derselbe Gate-Entscheid wie der Advisory-Report --
    # bei stale/blocked kein Soll-Backtest, Benchmark-Historie bleibt.
    # H-292 BT-09 / D3: ohne Wahl die Hausmatrix-Referenz des Risikoprofils.
    # H-294 (D3): die verbindliche Referenz wird immer bestimmt; eine freie
    # Wahl ist explorativ und ersetzt sie nicht.
    reference = note = binding = None
    hm_weights, hm_reference, hm_note = resolve_house_matrix_reference(db, mandate)
    if not benchmark and not sub_benchmark:
        benchmark, reference, note = hm_weights, hm_reference, hm_note
    else:
        binding = hm_reference
    return run_strategy_backtest(
        db,
        mandate,
        start_year=start_year,
        end_year=end_year,
        benchmark_weights_bps=benchmark,
        resolution=resolution,
        strategy_fee_bps=strategy_fee_bps,
        benchmark_fee_bps=benchmark_fee_bps,
        benchmark_sub_weights_bps=sub_benchmark,
        projection_gate=resolve_current_allocation_projection_gate(db, mandate),
        production_mode=settings.production_mode,
        benchmark_reference=reference,
        benchmark_note=note,
        binding_reference=binding,
        benchmark_side_fee=benchmark_side_fee_query(
            benchmark_fee_bps, benchmark_fee_vat_status, benchmark_fee_vat_rate_bps, benchmark_product_costs_bps),
    )


@router.post("/mandates/{mandate_id}/portfolio/refresh-prices")
def refresh_portfolio_live_prices(
    mandate_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor),
):
    """Sprint U-P11b (2026-05-22): Live-Preise für die Produkte dieses
    Mandates via Marktdaten-Aggregator (yfinance/stooq-Fallback) holen
    und in price_history persistieren.

    Engerer Scope als /admin/prices/refresh — nur Produkte aus dem
    aktuellsten RecommendationRun des Mandates werden aktualisiert.

    Returns Summary mit processed/inserted/updated/unchanged/failed +
    Failure-Liste pro Produkt.
    """
    from price_updater import refresh_prices_for_mandate
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    return refresh_prices_for_mandate(db, mandate.id)


# ============================================================================
# Sprint U-P7 (2026-05-20): OptimizerPolicy + HouseMatrix Admin-CRUD
#
# Versionierung: jeder strukturelle Edit erzeugt eine neue Policy-Row
# (vorige is_current=0). House-Matrix-Rows einer Policy werden bulk-ersetzt
# (atomar). Bestehende TargetAllocation-Records bleiben auf ihrer
# urspruenglichen policy_id verankert → Snapshot-faehig fuer Backtest.
#
# RBAC: alle Admin-Endpoints require_admin (HTTP 403 fuer advisor-only).
# ============================================================================


@router.get("/admin/optimizer-policies", response_model=list[OptimizerPolicyResponse])
def list_optimizer_policies(
    include_historic: bool = False,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    q = db.query(OptimizerPolicy)
    if not include_historic:
        q = q.filter(OptimizerPolicy.is_current == 1)
    return q.order_by(OptimizerPolicy.policy_name.asc(), OptimizerPolicy.version.desc()).all()


@router.get("/admin/optimizer-policies/{policy_id}", response_model=OptimizerPolicyDetailResponse)
def get_optimizer_policy_detail(
    policy_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    policy = db.query(OptimizerPolicy).filter(OptimizerPolicy.id == policy_id).first()
    if not policy:
        raise HTTPException(status_code=404, detail=f"OptimizerPolicy {policy_id} nicht gefunden")
    rows = db.query(HouseMatrix).filter(
        HouseMatrix.policy_id == policy_id,
        HouseMatrix.is_active == 1,
    ).order_by(HouseMatrix.score_from.asc()).all()
    payload = {c.name: getattr(policy, c.name) for c in policy.__table__.columns}
    payload["house_matrix_rows"] = [
        HouseMatrixResponse.model_validate(r, from_attributes=True) for r in rows
    ]
    return OptimizerPolicyDetailResponse(**payload)


def _raise_if_policy_house_matrix_incomplete(house_matrix_rows) -> None:
    """POLICY-ACTIVATION-COMPLETENESS-001: aktiv wird nur eine Policy, deren
    aktive House Matrix die Scores 1..10 lueckenlos und ohne Ueberlappung
    abdeckt. Geprueft wird VOR dem Deaktivieren der bisherigen Policy, damit
    ein Fehlschlag die funktionierende Current-Policy unveraendert laesst."""
    problems = house_matrix_coverage_problems(house_matrix_rows)
    if not problems:
        return
    raise HTTPException(
        status_code=422,
        detail={
            "reason_code": REASON_CODE_HOUSE_MATRIX_INCOMPLETE,
            "message": "Policy nicht aktiviert: House Matrix unvollstaendig ("
                       + "; ".join(problems) + ").",
            "problems": problems,
        },
    )


def _policy_engine_check(house_matrix_rows, policy) -> tuple[str, list[dict]]:
    """``(Reason-Code, Zeilen)``: Zeilen, fuer die die Engine unter ``policy``
    keine Allokation bilden kann (Aktivierung und H-206-Referenzpaketpruefung
    nutzen dieselbe Regel)."""
    from services.house_matrix_feasibility import REASON_CODE_INFEASIBLE, policy_activation_violations

    return REASON_CODE_INFEASIBLE, policy_activation_violations(house_matrix_rows, policy)


def _policy_engine_violations(house_matrix_rows, policy) -> list[dict]:
    return _policy_engine_check(house_matrix_rows, policy)[1]


def _raise_if_policy_engine_infeasible(house_matrix_rows, policy) -> None:
    """ADMIN-HOUSE-MATRIX-PERCENT-001 (CIO-Entscheid 3): eine Policy, unter der
    die Engine fuer ein Score-Band keine Allokation bilden kann (wirksame
    Minima > 100 % oder wirksame Maxima < 100 %, inkl. Aktien-Mindestquote und
    Policy-Grenzen), wird nicht aktiviert -- 409 mit Reason-Code und Zeilen.
    Dieselbe Regel prueft der Admin-Editor live
    (services/house_matrix_feasibility.py)."""
    infeasible_code, violations = _policy_engine_check(house_matrix_rows, policy)
    if not violations:
        return
    raise HTTPException(
        status_code=409,
        detail={
            "reason_code": infeasible_code,
            "message": (
                "Policy nicht aktiviert: Fuer folgende Score-Baender kann die "
                "Berechnung keine Allokation bilden (wirksame Mindestquoten "
                "ueber 100 % oder wirksame Maxima unter 100 %, inkl. "
                "Aktien-Mindestquote und Policy-Grenzen): "
                + ", ".join(
                    f"{v['score_from']}-{v['score_to']} {v['profile_name']}"
                    for v in violations
                )
            ),
            "rows": violations,
        },
    )


@router.post("/admin/optimizer-policies", response_model=OptimizerPolicyDetailResponse, status_code=201)
def create_optimizer_policy(
    body: OptimizerPolicyCreate,
    request: Request,
    activate: bool = False,
    db: Session = Depends(get_db),
    # K-14 (Kaeuferpruefung H-282): dieselbe Regel wie Aktivieren, Aendern und
    # Klonen. Vorher genuegte hier require_admin -- ein Firmen-Admin schaltete
    # ueber ?activate=true eine Policy fuer ALLE Firmen scharf, obwohl ihm der
    # direkte Aktivierungsweg gesperrt war. Auch der Entwurf ist eine globale
    # Zeile (keine tenant_id) und im Mehrfirmenbetrieb Sache des Plattformbetreibers.
    current_user: User = Depends(require_admin_global_reference_writer),
):
    now = _now()
    if activate:
        # Gleiches Gate wie POST .../activate (Create+Aktivieren ist ein
        # zweiter Aktivierungsweg).
        _raise_if_policy_house_matrix_incomplete(body.house_matrix_rows)
        _raise_if_policy_engine_infeasible(
            [SimpleNamespace(**row.model_dump()) for row in body.house_matrix_rows],
            SimpleNamespace(
                max_real_estate_bps=body.max_real_estate_bps,
                max_alternatives_bps=body.max_alternatives_bps,
                min_liquidity_bps=body.min_liquidity_bps,
            ),
        )
        # H-206: dieselbe Aktivierungsregel wie POST .../activate (neue
        # Policy ohne IC-Bindung; Gebuehrenvereinbarung lesbar/vollstaendig).
        assert_policy_activatable(
            db, SimpleNamespace(ic_release_ref=None, fee_model_json=body.fee_model_json),
            production_mode=settings.production_mode,
        )
        prev = db.query(OptimizerPolicy).filter(
            OptimizerPolicy.is_current == 1,
        ).with_for_update().first()
        if prev:
            prev.is_current = 0
            prev.valid_to = validity_end(prev.valid_from, now)
            prev.updated_at = now
            # The new active row is inserted below.  Persist deactivation
            # first so the immediate partial unique index never sees two
            # current policies in a single flush.
            db.flush()

    policy = OptimizerPolicy(
        id=new_uuid(),
        policy_name=body.policy_name,
        version=1,
        is_current=1 if activate else 0,
        valid_from=now,
        optimizer_engine=body.optimizer_engine,
        max_real_estate_bps=int(body.max_real_estate_bps),
        max_alternatives_bps=int(body.max_alternatives_bps),
        min_liquidity_bps=int(body.min_liquidity_bps),
        fee_model_json=body.fee_model_json,
        notes=body.notes,
        created_by=current_user.id,
        created_at=now,
        updated_at=now,
    )
    db.add(policy)
    db.flush()

    for row in body.house_matrix_rows:
        hm = HouseMatrix(
            id=new_uuid(),
            policy_id=policy.id,
            **row.model_dump(),
            is_active=1,
            created_at=now,
            updated_at=now,
        )
        db.add(hm)

    # CON-001 (Codex-Audit 2026-08-25): with_for_update() oben serialisiert
    # zwei parallele activate=True-Creates korrekt unter Postgres, ist aber
    # unter SQLite ein stiller No-Op -- der Verlierer der globalen
    # Current-Policy-Unique-Constraint bekam bisher 500 statt 409. log()
    # unten fuehrt selbst eine Query aus, die einen Autoflush der noch
    # ausstehenden INSERT ausloesen kann -- der try-Block muss log() mit
    # umfassen, nicht nur commit().
    try:
        log(db, user_id=current_user.id, user_name=current_user.full_name,
            table_name="optimizer_policies", record_id=policy.id, action="CREATE",
            new_value=body.policy_name, ip_address=_extract_client_ip(request))
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        # RC-CH-1-F1: CHECK-Verstoss -> zentraler Handler (422), kein Konflikt.
        raise_if_check_violation(exc)
        raise HTTPException(
            status_code=409,
            detail="Eine andere Policy wurde gleichzeitig aktiviert -- bitte Seite neu laden und erneut versuchen.",
        )
    db.refresh(policy)
    return get_optimizer_policy_detail(policy.id, db, current_user)


def _amount_rappen_text(rappen: int, currency: str) -> str:
    """Betrag in der Waehrung der Staffel (H-329 N1): ein Formatierer mit
    ``core.fee_schedule`` (Rappen nur wenn vorhanden)."""
    return schedule_amount_text(rappen, currency)


@router.post("/admin/fee-schedule/preview", response_model=FeeSchedulePreviewResponse)
def preview_fee_schedule(
    body: FeeSchedulePreviewRequest,
    current_user: User = Depends(require_admin),
):
    """H-324 P1-1 (d): Pruefung (dieselbe Regel wie beim Speichern,
    FEE_SCHEDULE_INVALID) und effektiver Satz fuer einen Beispielbetrag --
    gerechnet von ``core.fee_schedule`` (eine Rechenstelle, keine im Browser)."""
    try:
        agreement = normalize_fee_agreement(body.fee_agreement)
    except FeeAgreementInvalid as exc:
        code = (ReasonCode.FEE_SCHEDULE_INVALID.value if isinstance(exc, FeeScheduleInvalid)
                else ReasonCode.FEE_AGREEMENT_INVALID.value)
        return FeeSchedulePreviewResponse(valid=False, reason_code=code, message=str(exc))
    schedule = agreement.get("schedule")
    if not schedule:
        return FeeSchedulePreviewResponse(valid=True)
    fee = annual_fee_rappen(agreement, body.amount_rappen)
    bps = int(effective_fee_bps(agreement, body.amount_rappen))
    whole, frac = divmod(bps, 100)
    # H-340 C-H340-02: nur belegte Spruenge der effektiven Gebuehr, mit Betraegen
    drops = whole_mode_drops(schedule, (agreement.get("rates") or {}))
    ccy = str(schedule["currency"])
    return FeeSchedulePreviewResponse(
        valid=True, fee_rappen=fee, effective_bps=bps, tiers_text=schedule_tiers_text(schedule),
        text=FEE_SCHEDULE_PREVIEW_TEXT.format(amount=_amount_rappen_text(body.amount_rappen, ccy),
                                              fee=_amount_rappen_text(fee, ccy), c_eff=f"{whole}.{frac:02d}"),
        warnings=[FEE_SCHEDULE_WHOLE_DROP_TEXT.format(
            limit=_amount_rappen_text(lim, ccy), at=_amount_rappen_text(at, ccy),
            above=_amount_rappen_text(above, ccy)) for lim, at, above in drops],
    )


@router.put("/admin/optimizer-policies/{policy_id}", response_model=OptimizerPolicyResponse)
def update_optimizer_policy(
    policy_id: str,
    body: OptimizerPolicyUpdate,
    request: Request,
    db: Session = Depends(get_db),
    # H-224 (Sicherheits-Vollaudit): global fuer alle Firmen -> im Mehrfirmenbetrieb nur Plattformbetreiber.
    current_user: User = Depends(require_admin_global_reference_writer),
):
    policy = db.query(OptimizerPolicy).filter(OptimizerPolicy.id == policy_id).first()
    if not policy:
        raise HTTPException(status_code=404, detail=f"Policy {policy_id} nicht gefunden")
    # H-206 S3: ``fee_agreement`` ist bereits in ``fee_model_json`` (kanonisch)
    # ueberfuehrt und keine Spalte.
    payload = body.model_dump(exclude_none=True, exclude={"fee_agreement"})
    if not payload:
        return policy
    now = _now()
    # POLICY-VERSION-IDENTITY-001: aktive oder referenzierte Versionen sind
    # unter ihrer ID unveraenderlich. Die Aenderung landet in einer neuen
    # Entwurfsversion (neue ID, House Matrix + Building Blocks kopiert); die
    # bisherige Version bleibt unveraendert und aktiv, bis der Entwurf ueber
    # POST .../activate scharf geschaltet wird.
    if policy_is_frozen(db, policy):
        target = new_draft_version(
            db, policy, now=now, created_by=current_user.id, overrides=payload,
        )
        action, old_value = "CLONE", policy.id
    else:
        target = policy
        for field, value in payload.items():
            setattr(target, field, value)
        target.updated_at = now
        action, old_value = "UPDATE", None
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="optimizer_policies", record_id=target.id, action=action,
        old_value=old_value,
        new_value=", ".join(f"{k}={v}" for k, v in payload.items()),
        ip_address=_extract_client_ip(request))
    db.commit()
    db.refresh(target)
    return target


@router.put("/admin/optimizer-policies/{policy_id}/house-matrix",
            response_model=OptimizerPolicyDetailResponse)
def replace_house_matrix_rows(
    policy_id: str,
    body: HouseMatrixRowsReplace,
    request: Request,
    db: Session = Depends(get_db),
    # H-224 (Sicherheits-Vollaudit): global fuer alle Firmen -> im Mehrfirmenbetrieb nur Plattformbetreiber.
    current_user: User = Depends(require_admin_global_reference_writer),
):
    policy = db.query(OptimizerPolicy).filter(OptimizerPolicy.id == policy_id).first()
    if not policy:
        raise HTTPException(status_code=404, detail=f"Policy {policy_id} nicht gefunden")

    # Redesign 2026-06-10: Versionstreue serverseitig durchsetzen. Die House-Matrix-
    # Rows werden hier in-place ersetzt (kein Archiv-Snapshot wie beim Policy-PUT).
    # Auf der AKTIVEN Policy wuerde das alle laufenden Mandate still veraendern und
    # das UI-Versprechen "jeder Edit erzeugt eine neue Version" brechen. Editieren
    # daher nur auf Draft/Klon erlauben; danach via /activate scharf schalten.
    if policy.is_current == 1:
        raise HTTPException(
            status_code=409,
            detail="Aktive Policy kann nicht direkt überschrieben werden — bitte zuerst klonen und die neue Version aktivieren.",
        )
    # POLICY-VERSION-IDENTITY-001: auch eine historische, aber referenzierte
    # Version darf ihre Bandbreiten nicht nachtraeglich aendern.
    if policy_is_referenced(db, policy_id):
        raise HTTPException(
            status_code=409,
            detail="Diese Policy-Version wird von bestehenden Allokationen referenziert und ist unveränderlich — bitte klonen.",
        )

    now = _now()
    db.query(HouseMatrix).filter(HouseMatrix.policy_id == policy_id).delete()
    for row in body.rows:
        hm = HouseMatrix(
            id=new_uuid(),
            policy_id=policy_id,
            **row.model_dump(),
            is_active=1,
            created_at=now,
            updated_at=now,
        )
        db.add(hm)
    policy.updated_at = now
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="house_matrix", record_id=policy_id, action="REPLACE_ALL",
        new_value=f"{len(body.rows)} rows", ip_address=_extract_client_ip(request))
    db.commit()
    return get_optimizer_policy_detail(policy_id, db, current_user)


@router.post("/admin/optimizer-policies/{policy_id}/activate",
             response_model=OptimizerPolicyResponse)
def activate_optimizer_policy(
    policy_id: str,
    request: Request,
    db: Session = Depends(get_db),
    # H-224 (Sicherheits-Vollaudit): global fuer alle Firmen -> im Mehrfirmenbetrieb nur Plattformbetreiber.
    current_user: User = Depends(require_admin_global_reference_writer),
):
    policy = db.query(OptimizerPolicy).filter(OptimizerPolicy.id == policy_id).first()
    if not policy:
        raise HTTPException(status_code=404, detail=f"Policy {policy_id} nicht gefunden")
    if policy.is_current == 1:
        return policy

    active_rows = db.query(HouseMatrix).filter(
        HouseMatrix.policy_id == policy_id,
        HouseMatrix.is_active == 1,
    ).all()
    _raise_if_policy_house_matrix_incomplete(active_rows)
    # ADMIN-HOUSE-MATRIX-PERCENT-001 (CIO-Entscheid 3): fail-closed.
    _raise_if_policy_engine_infeasible(active_rows, policy)
    # H-206: keine Aktivierung auf widerrufener/ersetzter IC-Freigabe; die
    # Gebuehrenvereinbarung muss lesbar und in Produktion vollstaendig sein.
    assert_policy_activatable(db, policy, production_mode=settings.production_mode)

    now = _now()
    prev = db.query(OptimizerPolicy).filter(
        OptimizerPolicy.is_current == 1,
    ).with_for_update().first()
    if prev and prev.id != policy_id:
        prev.is_current = 0
        prev.valid_to = validity_end(prev.valid_from, now)
        prev.updated_at = now
        # SQLAlchemy orders same-table UPDATEs by primary key.  Without this
        # boundary it can activate ``policy`` before clearing ``prev`` and
        # trip the immediate global-current unique index.
        db.flush()

    policy.is_current = 1
    policy.valid_from = now
    policy.valid_to = None
    policy.updated_at = now
    # CON-001 (Codex-Audit 2026-08-25): siehe create_optimizer_policy oben --
    # derselbe SQLite-Luecken-Risiko fuer die globale Current-Policy-
    # Unique-Constraint. log() unten fuehrt selbst eine Query aus, die einen
    # Autoflush der noch ausstehenden UPDATE/INSERT ausloesen kann -- der
    # try-Block muss log() mit umfassen, nicht nur commit().
    try:
        log(db, user_id=current_user.id, user_name=current_user.full_name,
            table_name="optimizer_policies", record_id=policy_id, action="ACTIVATE",
            ip_address=_extract_client_ip(request))
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        # RC-CH-1-F1: CHECK-Verstoss -> zentraler Handler (422), kein Konflikt.
        raise_if_check_violation(exc)
        raise HTTPException(
            status_code=409,
            detail="Eine andere Policy wurde gleichzeitig aktiviert -- bitte Seite neu laden und erneut versuchen.",
        )
    db.refresh(policy)
    return policy


@router.post("/admin/optimizer-policies/{policy_id}/clone",
             response_model=OptimizerPolicyDetailResponse, status_code=201)
def clone_optimizer_policy(
    policy_id: str,
    request: Request,
    new_name: str | None = None,
    db: Session = Depends(get_db),
    # H-224 (Sicherheits-Vollaudit): global fuer alle Firmen -> im Mehrfirmenbetrieb nur Plattformbetreiber.
    current_user: User = Depends(require_admin_global_reference_writer),
):
    source = db.query(OptimizerPolicy).filter(OptimizerPolicy.id == policy_id).first()
    if not source:
        raise HTTPException(status_code=404, detail=f"Source-Policy {policy_id} nicht gefunden")

    now = _now()
    clone = OptimizerPolicy(
        id=new_uuid(),
        policy_name=(new_name or source.policy_name),
        version=next_policy_version(db, source.policy_name),
        is_current=0,
        valid_from=now,
        optimizer_engine=source.optimizer_engine,
        max_real_estate_bps=source.max_real_estate_bps,
        max_alternatives_bps=source.max_alternatives_bps,
        min_liquidity_bps=source.min_liquidity_bps,
        allow_other_assets_for_goals=source.allow_other_assets_for_goals,
        fee_model_json=source.fee_model_json,
        notes=f"Geklont aus {source.id} ({source.policy_name} v{source.version})",
        created_by=current_user.id,
        created_at=now,
        updated_at=now,
    )
    db.add(clone)
    db.flush()
    # POLICY-ACTIVATION-COMPLETENESS-001: der Klon ist ein vollstaendiges
    # Aggregat -- House Matrix UND Building Blocks (Risikofraktion,
    # Jurisdiktion, Universum, Rolle, Provisorik) werden spaltengetreu kopiert.
    copy_policy_children(db, source_id=source.id, target_id=clone.id, now=now)

    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="optimizer_policies", record_id=clone.id, action="CLONE",
        old_value=source.id, new_value=clone.policy_name,
        ip_address=_extract_client_ip(request))
    db.commit()
    return get_optimizer_policy_detail(clone.id, db, current_user)


# --- DEPOT-E2E-SNAPSHOT-001 / DEPOT-E2E-STRESS-001 Option 2 -----------------
# IST-Stress: dieselben historischen Szenarien wie der SOLL-Stress-Replay,
# aber auf den IST-Gewichten eines persistierten, hash-gebundenen
# DepotSnapshotV1 (services/depot_snapshot.py). Erfassen = POST (idempotent,
# gleicher Inhalt = gleicher Snapshot), Abspielen = GET mit Verifikation;
# ein manipulierter Snapshot liefert 409 statt Zahlen.

@router.post("/mandates/{mandate_id}/depot-snapshots", status_code=201)
def create_depot_snapshot(
    mandate_id: str,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor),
):
    from services.currency.fx_rates import FXRateLoadError
    from services.depot_snapshot import (
        DepotSnapshotIntegrityError,
        build_depot_snapshot,
        compute_ist_stress,
        persist_depot_snapshot,
    )

    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    try:
        # L2d: Stichtag = Kalendertag der Prozess-Zeitzone (KN7), wie Preise,
        # Bestandsstichtage und FX-Erfassung; vorher UTC-Datum (00:00-01:00 CH falsch).
        snapshot = build_depot_snapshot(
            db, mandate, as_of=date.fromisoformat(validity_day()),
        )
        row, created = persist_depot_snapshot(
            db, snapshot, mandate=mandate, created_by=current_user.id, created_at=_now(),
        )
    except (FXRateLoadError, DepotSnapshotIntegrityError, ValueError) as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if created:
        log(db, user_id=current_user.id, user_name=current_user.full_name,
            table_name="depot_snapshots", record_id=row.id, action="CREATE",
            new_value=snapshot["snapshot_hash"], mandate_id=mandate.id,
            client_id=getattr(mandate, "client_id", None),
            ip_address=_extract_client_ip(request))
        db.commit()
    from services.portfolio_data_release_gate import assess_mandate_portfolio_data

    return {
        "snapshot": snapshot,
        "created": created,
        # H-294: historische Stresszahlen nur nach Kundenfreigabe.
        "ist_stress": (
            compute_ist_stress(snapshot, StressFx(db, snapshot["currency"]), db=db) if backtest_customer_release()
            else backtest_withheld(scenarios=[])
        ),
        # PORTFOLIO-DATA-001: Frische/Abgleich sichtbar; blockiert nur mit aktiver Policy.
        "portfolio_data": assess_mandate_portfolio_data(db, mandate, snapshot=snapshot),
    }


@router.get("/mandates/{mandate_id}/portfolio-data/assessment")
def get_portfolio_data_assessment(
    mandate_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """PORTFOLIO-DATA-001: komponentenweise Depot-Frische, Abgleich-Status und
    Gate je Aktion (Entwurf, Finalisierung, PDF, Signatur, Handoff). Mit einer
    nicht freigegebenen Policy (heute PROPOSED) nur Anzeige: ``enforced``
    False, ``would_block`` zeigt, was eine aktive Policy sperren wuerde."""
    from services.portfolio_data_release_gate import assess_mandate_portfolio_data

    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    return assess_mandate_portfolio_data(db, mandate)


@router.post("/mandates/{mandate_id}/depot-snapshots/{snapshot_id}/depot-check", status_code=201)
def create_depot_check_analysis(
    mandate_id: str,
    snapshot_id: str,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor),
):
    """DEPOT-E2E-SNAPSHOT-001: Depot-Check auf dem Bestand eines gespeicherten
    Depot-Snapshots berechnen und gebunden speichern (idempotent). JSON
    (``GET /depot-check?analysis_snapshot_id=``) und PDF lesen ihn."""
    from services.depot_check_snapshot import (
        build_depot_check_analysis,
        persist_depot_check_analysis,
        public_depot_check_payload,
    )

    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    snapshot = _verified_depot_snapshot_or_http(db, mandate, snapshot_id)
    try:
        analysis = build_depot_check_analysis(db, mandate, snapshot)
        row, created = persist_depot_check_analysis(
            db, analysis, mandate=mandate, created_by=current_user.id, created_at=_now(),
        )
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if created:
        log(db, user_id=current_user.id, user_name=current_user.full_name,
            table_name="depot_check_analysis_snapshots", record_id=row.id, action="CREATE",
            new_value=analysis["analysis_hash"], mandate_id=mandate.id,
            client_id=getattr(mandate, "client_id", None),
            ip_address=_extract_client_ip(request))
        db.commit()
    return {**_withhold_bound_stress(public_depot_check_payload(analysis)), "created": created}


def _verified_depot_snapshot_or_http(db: Session, mandate: Mandate, snapshot_id: str) -> dict:
    from models.snapshots import DepotSnapshot
    from services.depot_snapshot import (
        DepotSnapshotIntegrityError,
        verify_persisted_depot_snapshot,
    )

    row = (
        db.query(DepotSnapshot)
        .filter(DepotSnapshot.id == snapshot_id, DepotSnapshot.mandate_id == mandate.id)
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Depot-Snapshot nicht gefunden.")
    try:
        return verify_persisted_depot_snapshot(row, mandate_id=mandate.id)
    except DepotSnapshotIntegrityError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def _stored_depot_check_or_http(db: Session, mandate: Mandate, analysis_snapshot_id: str) -> dict:
    from services.depot_check_snapshot import (
        load_depot_check_analysis,
        public_depot_check_payload,
    )
    from services.depot_snapshot import DepotSnapshotIntegrityError

    try:
        analysis = load_depot_check_analysis(db, mandate, analysis_snapshot_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except DepotSnapshotIntegrityError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    payload = public_depot_check_payload(analysis)
    # H-310b A2: Ueberleitung je Vermoegensposition (nur Antwort, nicht im gebundenen Ergebnis).
    payload["vermoegensbasis_aufschluesselung"] = wealth_basis_breakdown(db, mandate, payload)
    return _withhold_bound_stress(payload)


def _withhold_bound_stress(payload: dict) -> dict:
    """H-294/H-297 A4: gespeicherte Stresszahlen eines Depot-Checks gehen nur
    nach Kundenfreigabe hinaus; der Snapshot selbst (Hash-Bindung) bleibt
    unveraendert, ersetzt wird nur die Antwort."""
    inputs = payload.get("inputs")
    if backtest_customer_release() or not isinstance(inputs, dict) or "stress" not in inputs:
        return payload
    return {**payload, "inputs": {**inputs, "stress": backtest_withheld(scenarios=[])}}


# H-297 A4 (Codex): die Krisen-Szenarien des Solvers (optimizer/stress_scenarios.py,
# Beraterpanel «Stress-Tests (historisch)», Begruendungszeilen «Stress '...'»)
# sind Stresskennzahlen mit historischem Etikett. Ohne Kundenfreigabe liefern
# die Strategie-Antworten weder Werte noch Zeilen; gespeichert bleibt alles.
_SOLVER_STRESS_LINE = ("Stress '", "Stress-Auswertung")


def _without_solver_stress_lines(value):
    if isinstance(value, list):
        return [_without_solver_stress_lines(v) for v in value
                if not (isinstance(v, str) and v.startswith(_SOLVER_STRESS_LINE))]
    if isinstance(value, dict):
        return {k: _without_solver_stress_lines(v) for k, v in value.items()}
    return value


def _without_solver_stress_json(raw):
    try:
        parsed = json.loads(raw) if raw else None
    except (TypeError, ValueError):
        return raw
    cleaned = _without_solver_stress_lines(parsed)
    return raw if cleaned == parsed else json.dumps(cleaned, ensure_ascii=False)


def _gate_solver_stress_model(obj, model, db):
    """A1210-05 (H-380): gespeicherte Solver-Stresswerte mit Modellwerten nur
    mit heute gueltiger Freigabe genau dieser Fassung (Gate und Widerruf beim
    Lesen); sonst «nicht berechnet» und ohne Begruendungszeile. Der
    Freigabestand wird nur gelesen, wenn ein Eintrag Modellwerte traegt."""
    if obj is None:
        return obj
    if model is TargetAllocationGenerateResponse:
        inner = obj.get("target_allocation")
        if inner is not None and not isinstance(inner, dict):
            inner = _gate_solver_stress_model(inner, TargetAllocationResponse, db)
        gated = gate_stored_solver_stress(db, obj.get("stress_evaluations"), list(obj.get("reasoning") or []))
        if gated is None:
            return {**obj, "target_allocation": inner} if inner is not obj.get("target_allocation") else obj
        return {**obj, "stress_evaluations": gated[0], "reasoning": gated[1], "target_allocation": inner}
    def _raw(name):  # ORM-Zeile, Payload oder Antwortmodell unveraendert lesen
        return obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)

    try:
        parsed = json.loads(_raw("stress_evaluations_json")) if _raw("stress_evaluations_json") else None
    except (TypeError, ValueError):
        return obj
    field = "optimizer_reasoning_json" if model is TargetAllocationResponse else "reasoning_json"
    try:
        lines = json.loads(_raw(field)) if _raw(field) else None
    except (TypeError, ValueError):
        lines = None
    gated = gate_stored_solver_stress(db, parsed, lines)
    if gated is None:
        return obj  # nichts zurueckzuhalten: Antwort unveraendert (wie vor A1210-05)
    resp = model.model_validate(obj)
    update = {"stress_evaluations_json": json.dumps(gated[0], ensure_ascii=False, sort_keys=True)}
    if isinstance(gated[1], list):
        update[field] = json.dumps(gated[1], ensure_ascii=False)
    return resp.model_copy(update=update)


def _withhold_solver_stress(obj, model, db=None):
    """Antwort (ORM-Zeile oder Payload) ohne Solver-Stress, solange gesperrt;
    A1210-05: mit Kundenfreigabe zusaetzlich das Modell-Gate beim Lesen."""
    if obj is None:
        return obj
    if backtest_customer_release():
        return _gate_solver_stress_model(obj, model, db)
    if model is TargetAllocationGenerateResponse:
        return {
            **obj, "stress_evaluations": None,
            "reasoning": _without_solver_stress_lines(list(obj.get("reasoning") or [])),
            "target_allocation": _withhold_solver_stress(obj.get("target_allocation"), TargetAllocationResponse),
        }
    resp = model.model_validate(obj)
    field = "optimizer_reasoning_json" if model is TargetAllocationResponse else "reasoning_json"
    return resp.model_copy(update={
        "stress_evaluations_json": None, field: _without_solver_stress_json(getattr(resp, field)),
    })


@router.get("/mandates/{mandate_id}/depot-snapshots/{snapshot_id}/stress-replays")
def get_depot_snapshot_stress_replays(
    mandate_id: str,
    snapshot_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Stress-Replay des IST-Depots aus einem gespeicherten Depot-Snapshot
    (``scope`` = ``current_holdings_snapshot``). Positionen ohne eindeutige
    Anlageklasse -> keine Szenariozahlen (fail-closed, ausgewiesen)."""
    from services.depot_snapshot import compute_ist_stress

    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    require_backtest_customer_release()  # H-294
    snapshot = _verified_depot_snapshot_or_http(db, mandate, snapshot_id)
    return compute_ist_stress(snapshot, StressFx(db, snapshot["currency"]), db=db)


# ===========================================================================
# H-206 S1/S2: Referenzpakete importieren, pruefen und vieraeugig freigeben.
#
# Lesen: interne Rollen (require_reference_data_reader). Import, Einreichen,
# Freigeben, Ablehnen und Widerrufen: Portfolio Management bzw. Administrator
# der Einzelplatz-Installation (require_portfolio_management, dieselbe Linie
# wie die CMA-Freigabe). Die Paketdatei liest der Client per Dateiauswahl und
# uebergibt den Text -- der Server oeffnet keinen Dateipfad. Fehler: 422
# ungueltiges Paket, 409 Zustand/Vier Augen/Hash, 403 ohne Berechtigung. Jede
# Entscheidung und jede Blockade steht im audit_log; jede Entscheidung
# zusaetzlich hash-verkettet in reference_package_decisions.
# ===========================================================================
_REFERENCE_PACKAGE_TABLE = "reference_packages"


def _reference_package_out(db: Session, package: ReferencePackage) -> ReferencePackageOut:
    result = ReferencePackageOut.model_validate(package)
    result.summary = reference_package_summary(json.loads(package.canonical_payload_json))
    result.decisions = [
        ReferencePackageDecisionOut.model_validate(row)
        for row in db.query(ReferencePackageDecision)
        .filter(ReferencePackageDecision.package_row_id == package.id)
        .order_by(ReferencePackageDecision.seq.asc())
        .all()
    ]
    return result


def _reference_package_or_404(db: Session, package_id: str, *, lock: bool = False) -> ReferencePackage:
    query = db.query(ReferencePackage).filter(ReferencePackage.id == package_id)
    package = (query.with_for_update() if lock else query).first()
    if package is None:
        raise HTTPException(status_code=404, detail="Referenzpaket nicht gefunden")
    return package


def _reference_package_audit(db: Session, user: User, request: Request, record_id: str, action: str,
                             field: str, new_value: str | None = None) -> None:
    log(db, user_id=user.id, user_name=user.full_name, table_name=_REFERENCE_PACKAGE_TABLE,
        record_id=record_id, action=action, field_name=field, new_value=new_value,
        ip_address=_extract_client_ip(request))


def _reference_package_step(db: Session, user: User, request: Request, record_id: str, step: str, fn, *args, **kwargs):
    """Fuehrt einen Uebergang aus; eine typisierte Blockade wird nach dem
    Zuruecksetzen der Transaktion eigens protokolliert und dann gemeldet."""
    try:
        return fn(*args, **kwargs)
    except ReferencePackageError as exc:
        db.rollback()
        _reference_package_audit(db, user, request, record_id, "UPDATE", f"{step}_blocked", exc.reason_code)
        db.commit()
        raise


@router.get("/admin/reference-packages", response_model=list[ReferencePackageOut])
def list_reference_packages(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_reference_package_reader),  # H-212: Verwaltungsansicht
):
    rows = db.query(ReferencePackage).order_by(
        ReferencePackage.package_id.asc(), ReferencePackage.package_version.desc(),
    ).all()
    return [_reference_package_out(db, row) for row in rows]


@router.get("/admin/reference-packages/template")
def download_reference_package_template(
    current_user: User = Depends(require_portfolio_management),
):
    """Vorlagewerte dieser Version im Paketformat -- ausdruecklich als vom
    Anlagekomitee zu pruefende, nicht freigegebene Vorlage gekennzeichnet.
    Speichert und aktiviert nichts."""
    defaults, building_blocks, _cma = _reference_template_values()
    rows = [dict(zip(RELEASE_HOUSE_MATRIX_FIELDS, (
        entry[0], entry[1], entry[2], *entry[3:18], entry[19], entry[18],
    ))) for entry in defaults]
    blocks = sorted(
        ({
            "asset_class": asset_class, "sub_asset_class": sub_asset_class, "universe": "Standard",
            "advisory": 1, "risky_fraction_bps": risky, "contribution_standard_bps": risky,
            "contribution_alternative_bps": risky, "jurisdiction": None, "is_provisional": 0, "role": None,
        } for asset_class, sub_asset_class, risky in building_blocks),
        key=lambda block: (block["asset_class"], block["sub_asset_class"], ""),
    )
    return build_template_payload(
        house_matrix=rows, building_blocks=blocks, template_sha256=current_reference_template_sha256(),
        contract_version=PARAMETER_CONTRACT_VERSION, rounding_version=ROUNDING_POLICY_VERSION,
        created_at=date.today().isoformat(),
    )


@router.get("/admin/reference-packages/{package_id}", response_model=ReferencePackageOut)
def get_reference_package(
    package_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_reference_data_reader),
):
    return _reference_package_out(db, _reference_package_or_404(db, package_id))


@router.post("/admin/reference-packages/import", response_model=ReferencePackageImportResult, status_code=201)
def import_reference_package_endpoint(
    body: ReferencePackageImport,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_portfolio_management),
):
    package, created = _reference_package_step(
        db, current_user, request, "import", "import", import_reference_package, db,
        raw_text=body.content, filename=body.filename, actor=current_user,
        allowed_profiles=ALLOWED_HOUSE_MATRIX_PROFILES, feasibility=_policy_engine_violations,
    )
    if created:
        _reference_package_audit(db, current_user, request, package.id, "CREATE", "import", package.content_sha256)
    db.commit()
    return ReferencePackageImportResult(package=_reference_package_out(db, package), created=created)


@router.post("/admin/reference-packages/{package_id}/submit", response_model=ReferencePackageOut)
def submit_reference_package_endpoint(
    package_id: str,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_portfolio_management),
):
    package = _reference_package_or_404(db, package_id)
    _reference_package_step(db, current_user, request, package.id, "submit",
                            submit_reference_package, db, package, current_user)
    _reference_package_audit(db, current_user, request, package.id, "UPDATE", "submit", package.content_sha256)
    db.commit()
    return _reference_package_out(db, package)


@router.post("/admin/reference-packages/{package_id}/approve", response_model=ReferencePackageApproveResult)
def approve_reference_package_endpoint(
    package_id: str,
    body: ReferencePackageApprove,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_portfolio_management),
):
    package = _reference_package_or_404(db, package_id, lock=True)
    policy = _reference_package_step(db, current_user, request, package.id, "approve",
                                     approve_reference_package, db, package, current_user,
                                     seen_sha256=body.seen_sha256)
    _reference_package_audit(db, current_user, request, package.id, "APPROVE", "approve",
                             f"{package.content_sha256} -> policy {policy.id}")
    db.commit()
    return ReferencePackageApproveResult(package=_reference_package_out(db, package), policy_id=policy.id,
                                         policy_version=int(policy.version))


@router.post("/admin/reference-packages/{package_id}/reject", response_model=ReferencePackageOut)
def reject_reference_package_endpoint(
    package_id: str,
    body: ReferencePackageReason,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_portfolio_management),
):
    package = _reference_package_or_404(db, package_id)
    _reference_package_step(db, current_user, request, package.id, "reject",
                            reject_reference_package, db, package, current_user, reason=body.reason)
    _reference_package_audit(db, current_user, request, package.id, "UPDATE", "reject", package.rejection_reason)
    db.commit()
    return _reference_package_out(db, package)


@router.post("/admin/reference-packages/{package_id}/revoke", response_model=ReferencePackageRevokeResult)
def revoke_reference_package_endpoint(
    package_id: str,
    body: ReferencePackageReason,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_portfolio_management),
):
    package = _reference_package_or_404(db, package_id)
    unbound = _reference_package_step(db, current_user, request, package.id, "revoke",
                                      revoke_reference_package, db, package, current_user, reason=body.reason)
    _reference_package_audit(db, current_user, request, package.id, "UPDATE", "revoke",
                             f"{package.revocation_reason} | entbunden: {', '.join(unbound) or '-'}")
    db.commit()
    return ReferencePackageRevokeResult(package=_reference_package_out(db, package), unbound_policy_ids=unbound)
