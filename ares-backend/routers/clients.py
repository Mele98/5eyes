from fastapi import APIRouter, Depends, HTTPException, Query, Request
from core.db_integrity import is_check_constraint_violation, raise_if_check_violation
from pydantic import ValidationError
from core.reason_codes import DomainError, ReasonCode
from typing import Annotated, Optional
from sqlalchemy.orm import Session
from sqlalchemy import func, text
from sqlalchemy.exc import IntegrityError
from datetime import datetime, timezone
import json
from types import SimpleNamespace
from core.evidence import SCHEME_V1, evidence_hash
from database import get_db, new_uuid
from models.users import User
from models.clients import (
    Client, ClientNationality, ClientOptHistory,
    ClientDueDiligence, ClientTaxResidency,
    ClientRepresentation, KycConfirmation, KycConfirmationApproval, KycConfirmationDecision,
    KycConfirmationRejection,
    KYC_PROCESS_EXTERNAL, KYC_RISK_NORMAL,
)
from models.mandates import Mandate
from models.wealth import Cashflow, WealthPosition, WealthInflow
from schemas.clients import (
    ClientCreate, ClientUpdate, ClientResponse,
    ClientErasureRequest, ClientErasureResponse,
    ClientLoginCreate, NationalityCreate, NationalityResponse,
    OptHistoryCreate, OptHistoryResponse,
    ClientDueDiligenceCreate, ClientDueDiligenceUpdate, ClientDueDiligenceResponse,
    ClientRepresentationCreate, ClientRepresentationResponse, ClientRepresentationRevoke,
    KYC_REVIEW_BINDING_CONTEXT_KEY, personal_data_hints,
    KycConfirmationApprovalCreate, KycConfirmationApprovalResponse,
    KycConfirmationCreate, KycConfirmationRequest, KycConfirmationResponse,
    KycPendingApproval, KycPendingApprovalList, KycSecondApprovalDecision,
    KycSecondApprovalDecisionResponse,
    ClientTaxResidencyCreate, ClientTaxResidencyResponse,
    WealthSummaryResponse, CashflowSummaryResponse,
    CashflowYearRow, CashflowProjectionResponse, LifeExpectancyPreviewResponse,
    DerivedCashflowAdjustRequest, DerivedCashflowAdjustResponse,
)
from services.auth import (
    extract_client_ip as _extract_client_ip,  # K-27: Router importieren keine Router
    _apply_tenant_filter_to_client_query,
    get_client_for_erasure_or_404 as _get_client_for_erasure_or_404,
    get_client_for_user_or_404,
    get_current_user,
    get_mandate_for_user_or_404,
    has_global_client_access,
    _resolve_tenant_id_for_user,
    require_admin,
    require_tenant_for_new_record,
    require_advisor,
    assert_compliance_reviewer_ready,
    compliance_reviewer_readiness,
    require_compliance_approver,
    short_user_agent,
    same_person,
)
from services.audit import KYC_REVIEW_BLOCK_AUDIT_FIELD, kyc_review_block_audit_value, log
from services import client_portal_access as portal_access
from services.cashflow_timeline import _projection_cutoff, totals_for_year, valuation_year_months
from services.data_classification import enforce_data_classification
from services.planning_horizon import LifeExpectancyUnavailableError, life_expectancy_basis_for
from services.quota import assert_within_quota
from services.recommendation_release_gate import (
    KYC_REVIEW_DUE_EXCEEDS_POLICY,
    KYC_REVIEW_STATUS_BY_CODE,
    kyc_approver_account,
    kyc_review_entry_binding,
    kyc_review_message,
)
from services.fx_basis import compute_wealth_totals, load_fx_basis, normalize_currency  # CCX-P3-FX, K1 CK-01
from services.wealth_cashflows import (
    ADJUSTABLE_DERIVED_KINDS,
    adjusted_cashflow_id,
    adjusted_derived_ids,
    adjusted_derived_target,
    derive_wealth_cashflows,
    mortgage_amortization_adjustment_series,
    mortgage_interest_adjustment_series,
)

router = APIRouter(prefix="/clients", tags=["Kunden"])
# C-890-01 Nachtrag 2: Ansicht "Offene Freigaben" der zweiten Person (Admin oder
# externe Compliance-Person) -- ohne Kundenakte, nur entscheidrelevante Angaben.
kyc_approvals_router = APIRouter(prefix="/compliance/kyc-approvals", tags=["Kunden"])


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _get_client_or_404(client_id: str, db: Session, current_user: User) -> Client:
    return get_client_for_user_or_404(client_id, db, current_user)


# ── CRUD ───────────────────────────────────────────────────────────────────────

@router.get("", response_model=list[ClientResponse])
def list_clients(
    search: str = Query(None),
    advisor_id: str = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    q = db.query(Client).filter(Client.deleted_at.is_(None))
    global_access = has_global_client_access(current_user)
    if not global_access:
        q = q.filter(Client.advisor_id == current_user.id)
    # SECURITY (Mandanten-Trennung): Tenant-Filter IMMER anwenden — auch fuer
    # globale Admins. Sonst sieht ein tenant-gebundener Admin (role=admin)
    # Clients fremder Tenants. Spiegelt get_accessible_client_ids.
    # H-224 (Sicherheits-Vollaudit): is_global_access mitgeben -- ein Admin/
    # Lesend-Konto OHNE Firma sah im Mehrfirmenbetrieb sonst ALLE Kunden.
    q = _apply_tenant_filter_to_client_query(q, current_user, is_global_access=global_access)
    if search:
        safe = search.replace('\\', '\\\\').replace('%', r'\%').replace('_', r'\_')
        like = f"%{safe}%"
        q = q.filter(
            (Client.first_name.ilike(like, escape='\\')) |
            (Client.last_name.ilike(like, escape='\\')) |
            (Client.client_number.ilike(like, escape='\\'))
        )
    if advisor_id:
        q = q.filter(Client.advisor_id == advisor_id)
    return q.order_by(Client.last_name, Client.first_name).all()


@router.post("", response_model=ClientResponse, status_code=201)
def create_client(
    body: ClientCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor)
):
    payload = body.model_dump()
    enforce_data_classification(payload.pop("data_classification", None))
    existing = db.query(Client).filter(
        Client.client_number == body.client_number,
        Client.deleted_at.is_(None)
    ).first()
    if existing:
        raise HTTPException(status_code=409, detail="Kundennummer bereits vergeben")
    now = _now()
    advisor_id = body.advisor_id
    if not has_global_client_access(current_user):
        advisor_id = current_user.id
    client = Client(
        id=new_uuid(), created_at=now, updated_at=now,
        # E1 (2026-06-14): Client erbt den Tenant des anlegenden Users -> nie
        # NULL-tenant_id, harte Firmen-Trennung (Voraussetzung fuer strict mode).
        # KN3-B / N-917R2-01: ohne User-Tenant im Einzelmandanten-Betrieb
        # sofort der Default-Mandant (sonst setzt ihn erst der Start-Backfill
        # nach der Versiegelung und entwertet die Publikation).
        **{**payload, "advisor_id": advisor_id,
           "tenant_id": require_tenant_for_new_record(current_user, "Ein Kunde")}
    )
    db.add(client)
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="clients", record_id=client.id, action="CREATE",
        client_id=client.id)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        # RC-CH-1-F1 (N-903-01): eine CHECK-Verletzung (z.B. civil_status
        # ausserhalb der Werteliste) ist keine doppelte Kundennummer; sie geht
        # an den zentralen Handler (422 DB_CHECK_CONSTRAINT_VIOLATION).
        if is_check_constraint_violation(exc):
            raise
        # 2026-07-24 (Generalaudit): der Pre-Check oben ist TOCTOU-racy --
        # zwei parallele Requests (z.B. Doppelklick) koennen beide den
        # Check passieren, bevor einer committet. Der UNIQUE-Constraint auf
        # client_number (models/clients.py) verhindert zuverlaessig ein
        # Duplikat, gab dem VERLIERENDEN Request bisher aber einen 500
        # statt eines klaren 409. Kein Datenintegritaets-Bug (kein Duplikat
        # persistiert), nur eine falsche HTTP-Statuscode-Antwort.
        raise HTTPException(status_code=409, detail="Kundennummer bereits vergeben")
    db.refresh(client)
    return client


@router.get("/life-expectancy-preview", response_model=LifeExpectancyPreviewResponse)
def life_expectancy_preview(
    date_of_birth: Optional[str] = Query(default=None, max_length=10),
    salutation: Optional[str] = Query(default=None, max_length=40),
    partner_date_of_birth: Optional[str] = Query(default=None, max_length=10),
    partner_salutation: Optional[str] = Query(default=None, max_length=40),
    client_id: Optional[str] = Query(default=None, max_length=64),
    mandate_id: Optional[str] = Query(default=None, max_length=64),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """H-299 (Owner-Frage Q7): der Stammdaten-Dialog schlaegt den Mandats-
    horizont aus noch nicht gespeicherten Eingaben vor. Statt einer eigenen
    Browser-Formel (Geburtsjahr + 83/85) rechnet dieselbe Quelle wie die
    Engine (BFS-Sterbetafel bedingt auf das heutige Alter). Schreibt nichts.

    H300-03 (Probelauf 3b, 23.12.2026): mit ``client_id`` bzw. ``mandate_id``
    gilt dasselbe Mandat wie in ``/clients/{id}/cashflow-projection``
    (_projection_mandate) und damit derselbe Pfad wie
    expected_death_year_offset_from_mandate: Rueckfall auf Geburtsjahr und
    Geschlecht im Mandat, Berater-Override, Mortalitaets-Simulation. Vorher
    kannte die Vorschau das Mandat nicht -- Kundin ohne Anrede, Geschlecht nur
    im Mandat: Cashflow-Seite 2060, Stammdaten «—». Fremde Firma: 404."""
    mandate = None
    if mandate_id:
        mandate = get_mandate_for_user_or_404(mandate_id, db, current_user)
        if client_id:
            mandate = _projection_mandate(_get_client_or_404(client_id, db, current_user), db, mandate_id)
    elif client_id:
        mandate = _projection_mandate(_get_client_or_404(client_id, db, current_user), db)
    person = SimpleNamespace(
        date_of_birth=date_of_birth, salutation=salutation,
        partner_date_of_birth=partner_date_of_birth, partner_salutation=partner_salutation,
    )
    try:
        basis = life_expectancy_basis_for(client=person, mandate=mandate)
    except LifeExpectancyUnavailableError as exc:
        return LifeExpectancyPreviewResponse(reason_code=exc.reason_code, note=str(exc))
    return LifeExpectancyPreviewResponse(
        year=(basis or {}).get("year"), note=(basis or {}).get("text"),
        label=(basis or {}).get("label"),
    )


@router.get("/{client_id}", response_model=ClientResponse)
def get_client(
    client_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    return _get_client_or_404(client_id, db, current_user)


@router.put("/{client_id}", response_model=ClientResponse)
def update_client(
    client_id: str,
    body: ClientUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor)
):
    updates = body.model_dump(exclude_unset=True)
    enforce_data_classification(updates.pop("data_classification", None))
    client = _get_client_or_404(client_id, db, current_user)
    if "advisor_id" in updates and not has_global_client_access(current_user):
        if updates["advisor_id"] != current_user.id:
            raise HTTPException(status_code=403, detail="Berater duerfen Kunden nicht einem anderen Berater zuweisen")
        updates["advisor_id"] = current_user.id
    for field, value in updates.items():
        setattr(client, field, value)
    client.updated_at = _now()
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="clients", record_id=client_id, action="UPDATE",
        client_id=client_id)
    db.commit()
    db.refresh(client)
    return client


@router.delete("/{client_id}", status_code=204)
def delete_client(
    client_id: str,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor)
):
    client = _get_client_or_404(client_id, db, current_user)
    client.deleted_at = _now()
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="clients", record_id=client_id, action="DELETE",
        client_id=client_id, ip_address=_extract_client_ip(request))
    db.commit()


@router.post("/{client_id}/erase", response_model=ClientErasureResponse)
def erase_client(
    client_id: str,
    body: ClientErasureRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Stillgelegt (H7 C-1): Loeschgesuche laufen nur ueber den
    Datenschutz-Workflow ``/privacy/erasure-cases``.

    Dieser Endpoint hat frueher sofort redigiert -- ohne Pruefung von
    Aufbewahrungsfrist, Legal Hold oder aktivem Mandat. Dabei wurden auch
    KYC-Belege (GwG Art. 7 Abs. 3: mindestens 10 Jahre nach Ende der
    Geschaeftsbeziehung) und die Schluessel fuer versiegelte Nachweise
    vernichtet. Ein zweiter Weg zur Vernichtung vor Fristablauf darf nicht
    bestehen. Der Endpoint antwortet deshalb immer mit 409 und verweist auf
    den Workflow (Loeschvorgang eroeffnen -> Entscheid je Nachweisart nach
    genehmigter Aufbewahrungsmatrix und Legal Hold -> Ausfuehrung). Die
    Ablehnung wird im Audit-Log festgehalten; Daten werden nicht veraendert.
    """
    _get_client_for_erasure_or_404(client_id, db, current_user)
    reason_code = ReasonCode.LEGACY_ERASURE_DISABLED.value
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="clients", record_id=client_id, action="CLIENT_ERASE",
        field_name="erase_refused", client_id=client_id,
        new_value=str({"refused": True, "reason_code": reason_code, "request_reason": body.reason}),
        ip_address=_extract_client_ip(request))
    db.commit()
    raise HTTPException(status_code=409, detail={
        "reason_code": reason_code,
        "message": (
            "Die direkte Löschung ist stillgelegt. Löschgesuche laufen über den "
            "Datenschutz-Workflow: Löschvorgang eröffnen (POST /privacy/erasure-cases), "
            "Entscheid je Nachweisart nach freigegebener Aufbewahrungsmatrix und "
            "Legal Hold, danach Ausführung (POST /privacy/erasure-cases/{id}/execute). "
            "Aufbewahrungspflichtige Belege (u. a. GwG Art. 7 Abs. 3) bleiben bis "
            "Fristablauf gesperrt erhalten."
        ),
        "workflow": "/privacy/erasure-cases",
    })


# ── Nationalities ──────────────────────────────────────────────────────────────

@router.get("/{client_id}/nationalities", response_model=list[NationalityResponse])
def list_nationalities(
    client_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    _get_client_or_404(client_id, db, current_user)
    # Vollaudit H-224: client_nationalities hat kein deleted_at (Loeschung nur
    # ueber die Kunden-Loeschung); der fruehere Filter brach jeden Aufruf mit 500 ab.
    return db.query(ClientNationality).filter(
        ClientNationality.client_id == client_id,
    ).order_by(ClientNationality.is_primary.desc(), ClientNationality.created_at).all()


_NATIONALITY_DUPLICATE_DETAIL = "Diese Nationalität ist für den Kunden bereits erfasst."


@router.post("/{client_id}/nationalities", response_model=NationalityResponse, status_code=201)
def add_nationality(
    client_id: str,
    body: NationalityCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor)
):
    enforce_data_classification(body.data_classification)
    _get_client_or_404(client_id, db, current_user)
    # K-26 (Kaeuferpruefung H-282): UNIQUE(client_id, country_code) -- dieselbe
    # Nationalitaet ein zweites Mal endete als 500 statt als Konflikt.
    if db.query(ClientNationality.id).filter(
        ClientNationality.client_id == client_id,
        ClientNationality.country_code == body.country_code,
    ).first():
        raise HTTPException(status_code=409, detail=_NATIONALITY_DUPLICATE_DETAIL)
    if body.is_primary:
        # Clear existing primary
        db.query(ClientNationality).filter(
            ClientNationality.client_id == client_id,
            ClientNationality.is_primary == 1
        ).update({"is_primary": 0})
    nat = ClientNationality(
        id=new_uuid(), client_id=client_id,
        country_code=body.country_code,
        is_primary=1 if body.is_primary else 0,
        created_at=_now()
    )
    db.add(nat)
    try:
        log(db, user_id=current_user.id, user_name=current_user.full_name,
            table_name="client_nationalities", record_id=nat.id, action="CREATE",
            client_id=client_id)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        # CHECK (Laenge des Laendercodes) -> zentraler Handler (422); sonst hat
        # eine gleichzeitige Anfrage dieselbe Nationalitaet zuerst gespeichert.
        raise_if_check_violation(exc)
        raise HTTPException(status_code=409, detail=_NATIONALITY_DUPLICATE_DETAIL) from exc
    db.refresh(nat)
    return nat


# ── Opt History ────────────────────────────────────────────────────────────────

@router.get("/{client_id}/opt-history", response_model=list[OptHistoryResponse])
def get_opt_history(
    client_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    _get_client_or_404(client_id, db, current_user)
    return db.query(ClientOptHistory).filter(
        ClientOptHistory.client_id == client_id
    ).order_by(ClientOptHistory.documented_at.desc()).all()


_PRIVATE_CLIENT = "Privatkunde"
# Schutzniveau nach FIDLEG: Privat > Professionell > Institutionell.
_PROTECTION_LEVEL = {"Privatkunde": 3, "Professioneller Kunde": 2, "Institutioneller Kunde": 1}

# N-890-13: Ereignisbezeichnungen gemaess FIDLEG (Opting-out = Verzicht auf
# Schutz, Opting-in = Rueckkehr zu mehr Schutz). Die frueheren, vertauschten
# Bezeichnungen bleiben nur in Altzeilen (DB-CHECK) bestehen.
EVENT_OPT_OUT_PROFESSIONAL = "Opting-out zu Professionell"
EVENT_OPT_OUT_INSTITUTIONAL = "Opting-out zu Institutionell"
EVENT_OPT_IN_PRIVATE = "Opting-in zu Privatkunde"
EVENT_OPT_IN_PROFESSIONAL = "Opting-in zu Professionell"
EVENT_QUALIFIED_INVESTOR = "Qualifizierter Anleger bestätigt"
EVENT_REVIEWED = "Klassifizierung überprüft"


def _opting_event(body: OptHistoryCreate) -> str:
    """Ereignis aus dem Uebergang abgeleitet (N-890-13); widerspricht ein
    mitgeschicktes ``event_type`` dem Uebergang -> 422."""
    src = _PROTECTION_LEVEL[body.from_classification]
    dst = _PROTECTION_LEVEL[body.to_classification]
    if src == 3 and dst == 1:
        raise HTTPException(status_code=422, detail={
            "reason_code": "OPTING_TRANSITION_INVALID",
            "message": (
                "Ein Privatkunde wird nicht direkt institutionell (Art. 4/5 FIDLEG); "
                "zuerst Opting-out zu Professionell, dann gesondert."
            ),
        })
    if dst < src:
        derived = EVENT_OPT_OUT_PROFESSIONAL if dst == 2 else EVENT_OPT_OUT_INSTITUTIONAL
    elif dst > src:
        derived = EVENT_OPT_IN_PRIVATE if dst == 3 else EVENT_OPT_IN_PROFESSIONAL
    elif body.to_professional_opt_out is True:
        derived = EVENT_OPT_OUT_PROFESSIONAL
    elif body.to_professional_opt_out is False:
        derived = EVENT_OPT_IN_PRIVATE
    elif body.to_qualified_investor is not None:
        derived = EVENT_QUALIFIED_INVESTOR
    else:
        derived = EVENT_REVIEWED
    if body.event_type is not None and body.event_type != derived:
        raise HTTPException(status_code=422, detail={
            "reason_code": "OPTING_TRANSITION_INVALID",
            "message": f"event_type '{body.event_type}' passt nicht zum Uebergang ({derived}).",
        })
    return derived


def _enforce_opting_evidence(body: OptHistoryCreate) -> None:
    """H8 Luecke 7 / N-890-05 (Art. 5 FIDLEG).

    Jeder Wechsel auf ein TIEFERES Schutzniveau (Privat -> professionell,
    professionell -> institutionell, Opting-out-Flag -> True) braucht den Beleg
    der Erklaerung (``document_id``). Die Kriterien-Checkliste
    (``opt_out_criteria``) gilt fuer das Opting-out vermoegender Privatkunden
    (Art. 5 Abs. 2 FIDLEG). Jede Rueckkehr zu mehr Schutz (Opting-in) braucht
    den Beleg, keine Kriterien.
    """
    has_document = bool((body.document_id or "").strip())
    src = _PROTECTION_LEVEL[body.from_classification]
    dst = _PROTECTION_LEVEL[body.to_classification]
    lowers = dst < src or body.to_professional_opt_out is True
    raises = dst > src or body.to_professional_opt_out is False
    needs_criteria = body.from_classification == _PRIVATE_CLIENT and lowers
    if lowers and not has_document:
        raise HTTPException(status_code=422, detail={
            "reason_code": "OPT_OUT_EVIDENCE_MISSING",
            "message": (
                "Ein Wechsel auf ein tieferes Schutzniveau (Art. 5 FIDLEG) nur mit "
                "Beleg der Erklaerung des Kunden (document_id)."
            ),
        })
    if needs_criteria and body.opt_out_criteria is None:
        raise HTTPException(status_code=422, detail={
            "reason_code": "OPT_OUT_EVIDENCE_MISSING",
            "message": (
                "Opting-out eines Privatkunden nach Art. 5 Abs. 2 FIDLEG nur mit "
                "vollstaendiger Kriterien-Checkliste (opt_out_criteria)."
            ),
        })
    if body.opt_out_criteria is not None and not needs_criteria:
        raise HTTPException(status_code=422, detail={
            "reason_code": "OPT_OUT_EVIDENCE_MISSING",
            "message": "opt_out_criteria gilt nur fuer das Opting-out eines Privatkunden.",
        })
    if raises and not has_document:
        raise HTTPException(status_code=422, detail={
            "reason_code": "OPT_OUT_EVIDENCE_MISSING",
            "message": "Opting-in (Rueckkehr zu mehr Schutz) nur mit Beleg (document_id).",
        })


@router.post("/{client_id}/opt-history", response_model=OptHistoryResponse, status_code=201)
def add_opt_history(
    client_id: str,
    body: OptHistoryCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor)
):
    """FIDLEG-STATE-001 (2026-08-27-Audit): dies ist der einzige Pfad, ueber
    den sich client_classification aendern darf (siehe ClientUpdate, die das
    Feld bewusst nicht mehr besitzt). from_classification muss serverseitig
    mit dem tatsaechlich gespeicherten Ausgangszustand uebereinstimmen --
    vorher akzeptierte der Router jeden behaupteten Ausgangszustand
    (reproduziert: claimed_from='Institutioneller Kunde' bei einem
    tatsaechlichen Privatkunden) und stampfte den Client trotzdem auf
    to_classification um. Ein stale/falscher from-Wert (z.B. durch eine
    zwischenzeitliche parallele Aenderung) wird jetzt mit 409 abgelehnt,
    statt eine fachlich unmoegliche History-Zeile zu erzeugen.

    DUAL-STACK-01-Nachtrag (2026-10-07): derselbe Stale-Schutz gilt jetzt
    auch fuer is_professional_opt_out/is_qualified_investor, die ansonsten
    (seit ClientUpdate sie ausschliesst) gar keinen Aenderungspfad mehr
    haetten. Beide Flag-Uebergaenge sind optional und unabhaengig von der
    Klassifikationsaenderung -- eine reine Flag-Aenderung ohne
    Klassifikationswechsel ist gueltig (from_classification ==
    to_classification), ebenso eine reine Reklassifikation ohne
    Flag-Aenderung (from_*/to_* fuer die Flags bleiben None)."""
    enforce_data_classification(body.data_classification)
    client = _get_client_or_404(client_id, db, current_user)
    _enforce_opting_evidence(body)
    event_type = _opting_event(body)
    if body.from_classification != client.client_classification:
        raise HTTPException(
            status_code=409,
            detail=(
                "from_classification stimmt nicht mit dem aktuellen "
                f"Klassifikationsstatus des Kunden ueberein "
                f"(aktuell: '{client.client_classification}', "
                f"angegeben: '{body.from_classification}')."
            ),
        )
    current_opt_out = bool(client.is_professional_opt_out)
    if (
        body.from_professional_opt_out is not None
        and body.from_professional_opt_out != current_opt_out
    ):
        raise HTTPException(
            status_code=409,
            detail=(
                "from_professional_opt_out stimmt nicht mit dem aktuellen "
                f"Zustand des Kunden ueberein (aktuell: {current_opt_out}, "
                f"angegeben: {body.from_professional_opt_out})."
            ),
        )
    current_qualified = bool(client.is_qualified_investor)
    if (
        body.from_qualified_investor is not None
        and body.from_qualified_investor != current_qualified
    ):
        raise HTTPException(
            status_code=409,
            detail=(
                "from_qualified_investor stimmt nicht mit dem aktuellen "
                f"Zustand des Kunden ueberein (aktuell: {current_qualified}, "
                f"angegeben: {body.from_qualified_investor})."
            ),
        )
    now = _now()
    entry = ClientOptHistory(
        id=new_uuid(), client_id=client_id,
        event_type=event_type,
        from_classification=body.from_classification,
        to_classification=body.to_classification,
        client_requested=1 if body.client_requested else 0,
        documented_by=current_user.id,
        documented_at=now,
        document_id=(body.document_id or "").strip() or None,
        notes=body.notes,
        created_at=now,
        opt_out_criteria_json=(
            json.dumps(body.opt_out_criteria.model_dump(), sort_keys=True, ensure_ascii=False)
            if body.opt_out_criteria is not None else None
        ),
        from_professional_opt_out=(
            None if body.from_professional_opt_out is None
            else int(body.from_professional_opt_out)
        ),
        to_professional_opt_out=(
            None if body.to_professional_opt_out is None
            else int(body.to_professional_opt_out)
        ),
        from_qualified_investor=(
            None if body.from_qualified_investor is None
            else int(body.from_qualified_investor)
        ),
        to_qualified_investor=(
            None if body.to_qualified_investor is None
            else int(body.to_qualified_investor)
        ),
    )
    # Update classification + optional flags on client (atomic, same
    # transaction/commit as the history row below).
    client.client_classification = body.to_classification
    if body.to_professional_opt_out is not None:
        client.is_professional_opt_out = 1 if body.to_professional_opt_out else 0
    if body.to_qualified_investor is not None:
        client.is_qualified_investor = 1 if body.to_qualified_investor else 0
    db.add(entry)
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="client_opt_history", record_id=entry.id, action="CREATE",
        client_id=client_id)
    db.commit()
    db.refresh(entry)
    return entry


# ── Due Diligence (KYC-01: GwG Art. 3-6 / GwV-FINMA) ────────────────────

@router.get("/{client_id}/due-diligence", response_model=ClientDueDiligenceResponse)
def get_due_diligence(
    client_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    _get_client_or_404(client_id, db, current_user)
    record = db.query(ClientDueDiligence).filter(
        ClientDueDiligence.client_id == client_id
    ).first()
    if not record:
        raise HTTPException(status_code=404, detail="Keine Sorgfaltspflicht-Erfassung vorhanden")
    return record


@router.put("/{client_id}/due-diligence", response_model=ClientDueDiligenceResponse)
def upsert_due_diligence(
    client_id: str,
    body: ClientDueDiligenceUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor)
):
    """1:1-Erfassung (GwG Art. 3-6 / GwV-FINMA Sorgfaltspflichten) --
    anders als Nationalitaeten/Opt-History keine Liste, sondern genau eine
    Zeile pro Kunde. Upsert: legt die Zeile beim ersten Aufruf an, aktualisiert
    sie bei jedem weiteren -- ein PUT-nur-Create haette erzwungen, dass der
    Client vorher weiss, ob schon eine Erfassung existiert."""
    enforce_data_classification(body.data_classification)
    _get_client_or_404(client_id, db, current_user)
    now = _now()
    record = db.query(ClientDueDiligence).filter(
        ClientDueDiligence.client_id == client_id
    ).first()
    action = "UPDATE" if record else "CREATE"
    if record is None:
        record = ClientDueDiligence(id=new_uuid(), client_id=client_id, created_at=now)
        db.add(record)
    previous_pep = None if action == "CREATE" else int(record.pep_status or 0)
    record.pep_status = 1 if body.pep_status else 0
    if previous_pep is not None and previous_pep != record.pep_status:
        # N-890-03: PEP-Aenderung eigens auditiert; eine Ruecknahme wirkt im
        # KYC-Gate erst ueber eine neue, zweitfreigegebene Bestaetigung.
        log(db, user_id=current_user.id, user_name=current_user.full_name,
            table_name="client_due_diligence", record_id=record.id, action="UPDATE",
            field_name="pep_status", old_value=str(previous_pep),
            new_value=str(record.pep_status), client_id=client_id)
    record.pep_details = body.pep_details
    # H8 C-5: unbeantwortet bleibt unbeantwortet (KYC-Gate rot); der Rohwert
    # wird dann konservativ 0 ("nicht auf eigene Rechnung") gespeichert.
    record.acting_for_own_account = 1 if body.acting_for_own_account is True else 0
    record.acting_for_own_account_answered = 0 if body.acting_for_own_account is None else 1
    record.beneficial_owner_name = body.beneficial_owner_name
    record.source_of_wealth = body.source_of_wealth
    record.id_document_type = body.id_document_type
    record.id_document_number = body.id_document_number
    record.id_document_issuing_country = body.id_document_issuing_country
    record.id_document_expiry = body.id_document_expiry
    record.fatca_crs_self_certified = 1 if body.fatca_crs_self_certified else 0
    record.updated_at = now
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="client_due_diligence", record_id=record.id, action=action,
        client_id=client_id)
    db.commit()
    db.refresh(record)
    return record


# ── H8 C-5: KYC-Bestaetigung (GwG-Abklaerung im SRO-/Fremdprozess) ─────────────

def _row_seal(record, seal_column: str) -> str:
    """N-890-10: Siegel = core.evidence-Hash (SCHEME_V1) ueber alle Spalten
    ausser der Siegelspalte -- dieselbe Regel, mit der das Freigabe-Gate
    (services/recommendation_release_gate.py::row_seal) nachrechnet."""
    return evidence_hash(
        {column.name: getattr(record, column.name)
         for column in record.__table__.columns if column.name != seal_column},
        scheme=SCHEME_V1,
    )


_RISK_RANK = {KYC_RISK_NORMAL: 0, "erhoeht": 1}


def _reference_kyc_level(db: Session, client_id: str) -> tuple[int, int] | None:
    """Massgebender Stand fuer die Herabstufungspruefung (N-890-03/-15): das
    hoechste Risiko bzw. PEP aller Bestaetigungen seit (und inklusive) der
    zuletzt WIRKSAMEN -- wirksam ist eine Bestaetigung, die keine Freigabe
    brauchte oder von einer zweiten Person freigegeben wurde. Noch nicht
    freigegebene Hoeherstufungen bleiben so massgebend, bis eine zweite
    Person eine Herabstufung freigibt.

    N-890-15 (Entscheid konservativ, GwG/FINMA best practice): eine
    auditierte PEP-Ruecknahme in der Sorgfaltspflicht-Erfassung (pep_status
    1 -> 0) nach der zuletzt wirksamen Bestaetigung -- oder ueberhaupt, wenn
    es noch keine gibt -- zaehlt ebenfalls als Referenz "PEP". Die erste
    Bestaetigung "kein PEP" danach braucht die Zweitfreigabe."""
    rows = db.query(KycConfirmation).filter(
        KycConfirmation.client_id == client_id
    ).order_by(KycConfirmation.recorded_at.desc(), KycConfirmation.id.desc()).all()
    risk = pep = None
    effective_at = None
    for row in rows:
        risk = max(risk or 0, _RISK_RANK.get(row.risk_category, 1))
        pep = max(pep or 0, int(row.is_pep or 0))
        if not int(row.requires_second_approval or 0):
            effective_at = row.recorded_at
            break
        approval = db.query(KycConfirmationApproval).filter(
            KycConfirmationApproval.confirmation_id == row.id
        ).first()
        if approval is not None and str(approval.approved_by) != str(row.recorded_by):
            effective_at = approval.approved_at
            break
    sql = (
        "SELECT 1 FROM audit_log WHERE client_id = :cid AND table_name = 'client_due_diligence' "
        "AND field_name = 'pep_status' AND old_value = '1' AND new_value = '0'"
    )
    params: dict = {"cid": client_id}
    if effective_at is not None:
        sql += " AND created_at > :since"
        params["since"] = str(effective_at)
    withdrawal = db.execute(text(sql + " LIMIT 1"), params).first()
    if withdrawal is not None:
        risk = risk if risk is not None else 0
        pep = 1
    return None if risk is None else (risk, pep)


def _kyc_requires_second_approval(record: KycConfirmation) -> bool:
    return bool(int(record.requires_second_approval or 0))


def _kyc_response(db: Session, record: KycConfirmation) -> KycConfirmationResponse:
    approval = db.query(KycConfirmationApproval).filter(
        KycConfirmationApproval.confirmation_id == record.id
    ).first()
    return KycConfirmationResponse.model_validate(record).model_copy(update={
        "requires_second_approval": _kyc_requires_second_approval(record),
        "approval": (
            KycConfirmationApprovalResponse.model_validate(approval).model_copy(update={
                "approver_account": kyc_approver_account(db, approval.approved_by),
            })
            if approval is not None else None
        ),
    })


def _assert_latest_confirmation(db: Session, record: KycConfirmation) -> None:
    """N-897-06: entschieden wird nur ueber die juengste Bestaetigung des
    Kunden -- gleiche Regel in Kundenmaske und Freigabe-Ansicht."""
    latest = db.query(KycConfirmation).filter(
        KycConfirmation.client_id == record.client_id,
    ).order_by(KycConfirmation.recorded_at.desc(), KycConfirmation.id.desc()).first()
    if latest is not None and latest.id != record.id:
        raise HTTPException(status_code=409, detail={
            "reason_code": "KYC_APPROVAL_SUPERSEDED",
            "message": "Fuer den Kunden liegt eine neuere Bestaetigung vor.",
        })


def _record_decision(db: Session, record: KycConfirmation, decision: str, user: User, at: str,
                     entry_id: str) -> None:
    """N-897-08: genau ein Entscheid je Bestaetigung (UNIQUE confirmation_id);
    ein paralleler zweiter Entscheid scheitert beim Flush mit 409."""
    # N-897-13: Bereitschaft des Entscheiders wird hier geprueft (Route) und
    # gesiegelt eingefroren -- spaetere 2FA-Abschaltung entwertet sie nicht.
    entry = KycConfirmationDecision(
        id=new_uuid(), confirmation_id=record.id, tenant_id=record.tenant_id, decision=decision,
        decided_by=user.id, decided_at=at, record_id=entry_id,
        approver_ready=1 if compliance_reviewer_readiness(user) is None else 0,
    )
    entry.decision_hash = _row_seal(entry, "decision_hash")
    db.add(entry)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise_if_check_violation(exc)
        raise HTTPException(status_code=409, detail={
            "reason_code": "KYC_SECOND_APPROVAL_ALREADY_DECIDED",
            "message": "Ueber diese Bestaetigung wurde bereits entschieden.",
        }) from exc


def _account_audit_suffix(db: Session, user_id: str, request: Request | None = None) -> str:
    acc = kyc_approver_account(db, user_id) or {}
    ua = f"; ua={short_user_agent(request)}" if request is not None else ""
    return (f"; Konto {acc.get('role')}: eingeladen von {acc.get('invited_by_name') or '-'} am "
            f"{acc.get('invited_at') or '-'}, aktiviert {acc.get('activated_at') or '-'}, "
            f"Zugangsdaten {acc.get('credentials_set_by')}, 2FA {acc.get('totp_set_by')}{ua}")


def _mandate_of_client_or_404(db: Session, client_id: str, mandate_id: str | None) -> str | None:
    if not mandate_id:
        return None
    mandate = db.query(Mandate).filter(
        Mandate.id == mandate_id, Mandate.client_id == client_id,
    ).first()
    if mandate is None:
        raise HTTPException(status_code=404, detail="Mandat gehoert nicht zu diesem Kunden")
    return mandate.id


def _kyc_review_detail(code: str, review: dict, *, message: str | None = None) -> dict:
    """Fehlerdetail einer Wiedervorlage-Sperre bei der Erfassung (C-890-01):
    derselbe Reason-Code/Status wie Gate, Status-Maske und Kunden-PDF."""
    default_message, owner_action = kyc_review_message(code)
    if code == KYC_REVIEW_DUE_EXCEEDS_POLICY:
        default_message += f" Obergrenze: {review.get('max_due')}."
    policy = review.get("policy") or {}
    return {
        "reason_code": code,
        "message": message or default_message,
        "owner_action": owner_action,
        "kyc_review_status": KYC_REVIEW_STATUS_BY_CODE.get(code),
        "policy_ref": {
            "policy_row_id": policy.get("id"), "policy_id": policy.get("policy_id"),
            "version": policy.get("version"), "jurisdiction": review.get("jurisdiction"),
            "tenant_id": review.get("tenant_id"),
        },
        "max_due": review.get("max_due"),
        "risk_class": review.get("risk_class"),
        "interval_months": review.get("interval_months"),
    }


def _audit_kyc_review_block(db: Session, current_user: User, request: Request, client_id: str,
                            mandate_id: str | None, tenant_id: str, code: str, review: dict) -> None:
    """Tenantgebundener Auditbeleg einer gesperrten Erfassung (ohne Freitext)."""
    ref = _kyc_review_detail(code, review)["policy_ref"]
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="kyc_review_policies",
        record_id=str(ref["policy_row_id"] or "-"), action="CREATE",
        field_name=KYC_REVIEW_BLOCK_AUDIT_FIELD,
        new_value=kyc_review_block_audit_value(code, "kyc_confirmation_create", ref),
        client_id=client_id, mandate_id=mandate_id,
        ip_address=_extract_client_ip(request), tenant_id=tenant_id)
    db.commit()


@router.get("/{client_id}/kyc-confirmations", response_model=list[KycConfirmationResponse])
def list_kyc_confirmations(
    client_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Verlauf der KYC-Bestaetigungen (juengste zuerst; es gilt die juengste)."""
    _get_client_or_404(client_id, db, current_user)
    rows = db.query(KycConfirmation).filter(
        KycConfirmation.client_id == client_id
    ).order_by(KycConfirmation.recorded_at.desc(), KycConfirmation.id.desc()).all()
    return [_kyc_response(db, row) for row in rows]


@router.post("/{client_id}/kyc-confirmations", response_model=KycConfirmationResponse, status_code=201)
def create_kyc_confirmation(
    client_id: str,
    body: KycConfirmationRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor),
):
    """H8 C-5: Ares fuehrt die GwG-Abklaerung nicht selbst; sie erfolgt im
    Prozess der SRO/AO bzw. im Fremdsystem. Erfasst wird die Pflicht-
    Bestaetigung (Formular A/K/S/T, Datum, Referenz, Risikokategorie, PEP,
    naechste Aktualisierung). Append-only: eine Korrektur ist eine neue
    Bestaetigung. Bei PEP oder erhoehtem Risiko erst nach Freigabe durch eine
    zweite Person wirksam (Gate vor Finalisierung/Vertragsunterzeichnung).

    C-890-01: ``next_review_due`` darf hoechstens bis zur serverseitig
    berechneten Obergrenze der wirksamen, freigegebenen Wiedervorlage-Policy
    der Firma reichen (Abschlussdatum plus freigegebener Abstand je
    Risikoklasse; PEP/erhoehtes Risiko = strengere Frist). Ohne wirksame Policy
    ist keine Erfassung moeglich (409 mit Reason-Code der Policy). Die Bindung
    (Policy, Version, Hash, Risikoklasse, Abstand, Obergrenze) steht im Siegel."""
    enforce_data_classification(body.data_classification)
    client = _get_client_or_404(client_id, db, current_user)
    mandate_id = _mandate_of_client_or_404(db, client_id, body.mandate_id)
    tenant_id = client.tenant_id or _resolve_tenant_id_for_user(current_user)
    now = _now()
    review = kyc_review_entry_binding(
        db, tenant_id=tenant_id, form_completed_on=body.form_completed_on,
        risk_category=body.risk_category, is_pep=body.is_pep, at=now,
    )
    if review.get("reason_code"):
        _audit_kyc_review_block(db, current_user, request, client_id, mandate_id, tenant_id,
                                review["reason_code"], review)
        raise HTTPException(status_code=409, detail=_kyc_review_detail(review["reason_code"], review))
    if body.next_review_due > review["max_due"]:
        _audit_kyc_review_block(db, current_user, request, client_id, mandate_id, tenant_id,
                                KYC_REVIEW_DUE_EXCEEDS_POLICY, review)
        raise HTTPException(status_code=422, detail=_kyc_review_detail(KYC_REVIEW_DUE_EXCEEDS_POLICY, review))
    try:
        # Zweite Verteidigungslinie: die fachliche Bestaetigung existiert nur
        # mit der serverseitigen Policy-Bindung (schemas/clients.py).
        body = KycConfirmationCreate.model_validate(
            body.model_dump(), context={KYC_REVIEW_BINDING_CONTEXT_KEY: review},
        )
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=_kyc_review_detail(
            KYC_REVIEW_DUE_EXCEEDS_POLICY, review, message=str(exc.errors()[0].get("msg")),
        )) from exc
    dd = db.query(ClientDueDiligence).filter(ClientDueDiligence.client_id == client_id).first()
    # N-890-03: Vier-Augen auch bei Herabstufung. Massgebend bleibt der zuletzt
    # wirksame Stand, bis eine zweite Person die Herabstufung freigibt.
    reference = _reference_kyc_level(db, client_id)
    downgrade = reference is not None and (
        _RISK_RANK.get(body.risk_category, 1) < reference[0]
        or (reference[1] and not body.is_pep)
    )
    requires_second_approval = bool(body.is_pep) or body.risk_category != KYC_RISK_NORMAL or downgrade
    if dd is not None and int(dd.pep_status or 0) and not body.is_pep:
        raise HTTPException(status_code=409, detail={
            "reason_code": "KYC_PEP_INCONSISTENT",
            "message": (
                "Die Sorgfaltspflicht-Erfassung fuehrt den Kunden als PEP; die "
                "KYC-Bestaetigung muss PEP = ja ausweisen oder die Erfassung "
                "ist zuerst zu korrigieren."
            ),
        })
    record = KycConfirmation(
        id=new_uuid(), tenant_id=tenant_id,
        client_id=client_id, mandate_id=mandate_id, process_scope=KYC_PROCESS_EXTERNAL,
        form_type=body.form_type, form_completed_on=body.form_completed_on,
        external_reference=body.external_reference, risk_category=body.risk_category,
        is_pep=1 if body.is_pep else 0,
        identification_confirmed=1, identification_date=body.identification_date,
        next_review_due=body.next_review_due,
        requires_second_approval=1 if requires_second_approval else 0,
        note=(body.note or "").strip() or None,
        recorded_by=current_user.id, recorded_at=now,
        **review["binding"],
    )
    record.confirmation_hash = _row_seal(record, "confirmation_hash")
    db.add(record)
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="kyc_confirmations", record_id=record.id, action="CREATE",
        field_name="kyc_confirmation",
        new_value=f"Formular {record.form_type}; Identifizierung {record.identification_date}; "
                  f"Risiko {record.risk_category}; PEP {'ja' if record.is_pep else 'nein'}; "
                  f"naechste Aktualisierung {record.next_review_due}; "
                  f"Wiedervorlage-Policy {record.review_policy_id} v{record.review_policy_version} "
                  f"({record.review_risk_class}, {record.review_interval_months} Monate, "
                  f"Obergrenze {record.review_max_due})"
                  + ("; Herabstufung, Zweitfreigabe noetig" if downgrade else ""),
        client_id=client_id, mandate_id=mandate_id,
        ip_address=_extract_client_ip(request))
    db.commit()
    db.refresh(record)
    warnings = sorted({
        hint for text_value in (record.external_reference, record.note)
        for hint in personal_data_hints(text_value, (client.first_name, client.last_name))
    })
    return _kyc_response(db, record).model_copy(update={"personal_data_warnings": warnings})


@router.post(
    "/{client_id}/kyc-confirmations/{confirmation_id}/approve",
    response_model=KycConfirmationResponse,
)
def approve_kyc_confirmation(
    client_id: str,
    confirmation_id: str,
    body: KycConfirmationApprovalCreate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Vier-Augen-Freigabe (PEP/erhoehtes Risiko/Herabstufung): nur eine zweite Person mit
    Admin-Rolle (Geschaeftsleitung/Compliance), nie die erfassende Person."""
    _get_client_or_404(client_id, db, current_user)
    record = db.query(KycConfirmation).filter(
        KycConfirmation.id == confirmation_id,
        KycConfirmation.client_id == client_id,
    ).first()
    if record is None:
        raise HTTPException(status_code=404, detail="KYC-Bestaetigung nicht gefunden")
    if not _kyc_requires_second_approval(record):
        raise HTTPException(status_code=409, detail={
            "reason_code": "KYC_SECOND_APPROVAL_NOT_REQUIRED",
            "message": (
                "Diese Bestaetigung (kein PEP, normales Risiko, keine Herabstufung) "
                "braucht keine Freigabe."
            ),
        })
    if same_person(db, record.recorded_by, current_user.id):
        raise HTTPException(status_code=403, detail={
            "reason_code": "KYC_SECOND_APPROVAL_SAME_PERSON",
            "message": "Die Freigabe muss durch eine zweite Person erfolgen.",
        })
    existing = db.query(KycConfirmationApproval).filter(
        KycConfirmationApproval.confirmation_id == record.id
    ).first()
    if existing is not None:
        raise HTTPException(status_code=409, detail="KYC-Bestaetigung ist bereits freigegeben")
    if db.query(KycConfirmationRejection).filter(
        KycConfirmationRejection.confirmation_id == record.id
    ).first() is not None:
        raise HTTPException(status_code=409, detail={
            "reason_code": "KYC_SECOND_APPROVAL_ALREADY_DECIDED",
            "message": "Die Zweitfreigabe wurde abgelehnt; es braucht eine neue Bestaetigung.",
        })
    _assert_latest_confirmation(db, record)
    now = _now()
    approval = KycConfirmationApproval(
        id=new_uuid(), tenant_id=record.tenant_id, confirmation_id=record.id,
        client_id=client_id, approved_by=current_user.id, approved_at=now,
        note=(body.note or "").strip() or None,
    )
    approval.approval_hash = _row_seal(approval, "approval_hash")
    _record_decision(db, record, "approve", current_user, now, approval.id)
    db.add(approval)
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="kyc_confirmation_approvals", record_id=approval.id, action="CREATE",
        field_name="kyc_second_approval", new_value=record.id + _account_audit_suffix(db, current_user.id, request),
        client_id=client_id, mandate_id=record.mandate_id,
        ip_address=_extract_client_ip(request))
    db.commit()
    return _kyc_response(db, record)


# ── C-890-01 Nachtrag 2: offene KYC-Zweitfreigaben (Admin / externe Compliance) ──

def _approver_tenant(current_user: User) -> str:
    return _resolve_tenant_id_for_user(current_user)


def _tenant_matches(row_tenant, tenant_id: str) -> bool:
    # Tier 1: NULL-Tenant = Standard-Mandant 'main' (wie _resolve_tenant_id_for_user).
    return str(row_tenant or "main") == str(tenant_id)


def _effective_kyc(db: Session, row: KycConfirmation) -> bool:
    if not int(row.requires_second_approval or 0):
        return True
    approval = db.query(KycConfirmationApproval).filter(
        KycConfirmationApproval.confirmation_id == row.id).first()
    return approval is not None and not same_person(db, approval.approved_by, row.recorded_by)


def _decided(db: Session, confirmation_id: str) -> bool:
    if db.query(KycConfirmationDecision).filter(
            KycConfirmationDecision.confirmation_id == confirmation_id).first() is not None:
        return True
    return (
        db.query(KycConfirmationApproval).filter(KycConfirmationApproval.confirmation_id == confirmation_id).first()
        is not None
        or db.query(KycConfirmationRejection).filter(KycConfirmationRejection.confirmation_id == confirmation_id).first()
        is not None
    )


def _pending_item(db: Session, row: KycConfirmation, history: list[KycConfirmation],
                  current_user: User) -> KycPendingApproval:
    """Datenminimiert: nur die Angaben, die die zweite Person fuer den
    Entscheid braucht (Feldliste schemas.clients.KYC_PENDING_APPROVAL_FIELDS)."""
    previous = next((h for h in history if h.id != row.id and h.recorded_at <= row.recorded_at
                     and _effective_kyc(db, h)), None)
    since = previous.recorded_at if previous is not None else None
    sql = ("SELECT 1 FROM audit_log WHERE client_id = :cid AND table_name = 'client_due_diligence' "
           "AND field_name = 'pep_status' AND old_value = '1' AND new_value = '0' AND created_at <= :until")
    params = {"cid": row.client_id, "until": str(row.recorded_at)}
    if since is not None:
        sql += " AND created_at > :since"
        params["since"] = str(since)
    withdrawal = db.execute(text(sql + " LIMIT 1"), params).first() is not None
    reasons: list[str] = []
    if int(row.is_pep or 0):
        reasons.append("pep")
    if row.risk_category != KYC_RISK_NORMAL:
        reasons.append("erhoehtes_risiko")
    if previous is not None and (
        _RISK_RANK.get(row.risk_category, 1) < _RISK_RANK.get(previous.risk_category, 1)
        or (int(previous.is_pep or 0) and not int(row.is_pep or 0))
    ):
        reasons.append("herabstufung")
    if withdrawal and not int(row.is_pep or 0):
        reasons.append("pep_ruecknahme")
    client = db.query(Client.client_number).filter(Client.id == row.client_id).first()
    recorder = db.query(User.full_name).filter(User.id == row.recorded_by).first()
    return KycPendingApproval(
        confirmation_id=row.id,
        client_number=client[0] if client else None,
        form_type=row.form_type,
        external_reference=row.external_reference,
        risk_category_previous=previous.risk_category if previous is not None else None,
        risk_category_new=row.risk_category,
        is_pep_previous=(bool(int(previous.is_pep or 0)) if previous is not None else None),
        is_pep_new=bool(int(row.is_pep or 0)),
        pep_withdrawal_recorded=withdrawal,
        approval_reasons=reasons,
        recorded_by_name=recorder[0] if recorder else None,
        recorded_by_self=same_person(db, row.recorded_by, current_user.id),
        recorded_at=row.recorded_at,
        note=row.note,
        confirmation_hash=row.confirmation_hash,
    )


def _latest_by_client(db: Session, tenant_id: str) -> dict[str, list[KycConfirmation]]:
    rows = db.query(KycConfirmation).order_by(
        KycConfirmation.recorded_at.desc(), KycConfirmation.id.desc()).all()
    by_client: dict[str, list[KycConfirmation]] = {}
    for row in rows:
        if _tenant_matches(row.tenant_id, tenant_id):
            by_client.setdefault(row.client_id, []).append(row)
    return by_client


@kyc_approvals_router.get("", response_model=KycPendingApprovalList)
def list_pending_kyc_approvals(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_compliance_approver),
):
    """Offene KYC-Zweitfreigaben der eigenen Firma (PEP, erhoehtes Risiko,
    Herabstufung, PEP-Ruecknahme): je Kunde nur die juengste, noch nicht
    entschiedene Bestaetigung, datenminimiert (Kundennummer statt Stammdaten,
    keine Vermoegens-, Depot- oder Kontaktdaten)."""
    tenant_id = _approver_tenant(current_user)
    items = []
    for history in _latest_by_client(db, tenant_id).values():
        latest = history[0]
        if int(latest.requires_second_approval or 0) and not _decided(db, latest.id):
            items.append(_pending_item(db, latest, history, current_user))
    items.sort(key=lambda i: i.recorded_at)
    return KycPendingApprovalList(tenant_id=tenant_id, items=items)


@kyc_approvals_router.post("/{confirmation_id}/decision", response_model=KycSecondApprovalDecisionResponse)
def decide_kyc_second_approval(
    confirmation_id: str,
    body: KycSecondApprovalDecision,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_compliance_approver),
):
    """Vier-Augen-Entscheid (freigeben oder ablehnen) mit Pflicht-Begruendung
    und Bestaetigung des Siegel-Hashes. Nie durch die erfassende Person (auch
    nicht ueber ein zweites Konto mit derselben E-Mail). Gleiche Siegel-Logik
    wie die Freigabe in der Kundenmaske; das Gate rechnet sie nach."""
    tenant_id = _approver_tenant(current_user)
    record = db.query(KycConfirmation).filter(KycConfirmation.id == confirmation_id).first()
    if record is None or not _tenant_matches(record.tenant_id, tenant_id):
        raise HTTPException(status_code=404, detail="KYC-Bestaetigung nicht gefunden")
    if not _kyc_requires_second_approval(record):
        raise HTTPException(status_code=409, detail={
            "reason_code": "KYC_SECOND_APPROVAL_NOT_REQUIRED",
            "message": "Diese Bestaetigung braucht keine Freigabe.",
        })
    if same_person(db, record.recorded_by, current_user.id):
        raise HTTPException(status_code=403, detail={
            "reason_code": "KYC_SECOND_APPROVAL_SAME_PERSON",
            "message": "Die Freigabe muss durch eine zweite Person erfolgen.",
        })
    # N-897-02: externe Compliance-Person nur mit selbst aktiviertem Konto + 2FA.
    assert_compliance_reviewer_ready(current_user)
    if _decided(db, record.id):
        raise HTTPException(status_code=409, detail={
            "reason_code": "KYC_SECOND_APPROVAL_ALREADY_DECIDED",
            "message": "Ueber diese Bestaetigung wurde bereits entschieden.",
        })
    history = _latest_by_client(db, tenant_id).get(record.client_id, [])
    if not history or history[0].id != record.id:
        raise HTTPException(status_code=409, detail={
            "reason_code": "KYC_APPROVAL_SUPERSEDED",
            "message": "Fuer den Kunden liegt eine neuere Bestaetigung vor.",
        })
    if body.confirmation_hash != record.confirmation_hash or (
        _row_seal(record, "confirmation_hash") != record.confirmation_hash
    ):
        raise HTTPException(status_code=409, detail={
            "reason_code": "KYC_APPROVAL_HASH_MISMATCH",
            "message": "Der bestaetigte Pruefwert stimmt nicht mit der Bestaetigung ueberein.",
        })
    now = _now()
    if body.decision == "approve":
        entry = KycConfirmationApproval(
            id=new_uuid(), tenant_id=record.tenant_id, confirmation_id=record.id,
            client_id=record.client_id, approved_by=current_user.id, approved_at=now, note=body.reason,
        )
        entry.approval_hash = _row_seal(entry, "approval_hash")
        field = "kyc_second_approval"
    else:
        entry = KycConfirmationRejection(
            id=new_uuid(), tenant_id=record.tenant_id, confirmation_id=record.id,
            client_id=record.client_id, rejected_by=current_user.id, rejected_at=now,
            reason=body.reason, confirmation_hash=record.confirmation_hash,
        )
        entry.rejection_hash = _row_seal(entry, "rejection_hash")
        field = "kyc_second_approval_rejected"
    _record_decision(db, record, body.decision, current_user, now, entry.id)
    db.add(entry)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise_if_check_violation(exc)
        raise HTTPException(status_code=409, detail={
            "reason_code": "KYC_SECOND_APPROVAL_ALREADY_DECIDED",
            "message": "Ueber diese Bestaetigung wurde gleichzeitig entschieden.",
        }) from exc
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name=entry.__tablename__, record_id=entry.id, action="CREATE",
        field_name=field, new_value=record.id + _account_audit_suffix(db, current_user.id, request),
        client_id=record.client_id, mandate_id=record.mandate_id,
        ip_address=_extract_client_ip(request), tenant_id=str(record.tenant_id or tenant_id))
    db.commit()
    return KycSecondApprovalDecisionResponse(
        confirmation_id=record.id, decision=body.decision, decided_by=current_user.id,
        decided_at=now, record_id=entry.id, approver_account=kyc_approver_account(db, current_user.id),
    )


# ── H8 Luecke 10: Vertretung / Verfuegungsberechtigung (ZGB, dokumentarisch) ──

@router.get("/{client_id}/representations", response_model=list[ClientRepresentationResponse])
def list_representations(
    client_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _get_client_or_404(client_id, db, current_user)
    return db.query(ClientRepresentation).filter(
        ClientRepresentation.client_id == client_id
    ).order_by(ClientRepresentation.recorded_at.desc()).all()


@router.post("/{client_id}/representations", response_model=ClientRepresentationResponse, status_code=201)
def create_representation(
    client_id: str,
    body: ClientRepresentationCreate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor),
):
    """Vollmacht, Vorsorgeauftrag, Beistandschaft oder Gemeinschaftsdepot mit
    Umfang, Beleg und Wirksamkeit. Dokumentarisch (kein Gate); erscheint im
    Beratungsprotokoll-PDF."""
    enforce_data_classification(body.data_classification)
    client = _get_client_or_404(client_id, db, current_user)
    mandate_id = _mandate_of_client_or_404(db, client_id, body.mandate_id)
    record = ClientRepresentation(
        id=new_uuid(), tenant_id=client.tenant_id or _resolve_tenant_id_for_user(current_user),
        client_id=client_id, mandate_id=mandate_id, representation_type=body.representation_type,
        representative_name=body.representative_name, scope=body.scope,
        evidence_reference=body.evidence_reference,
        effective_from=body.effective_from, effective_until=body.effective_until,
        disposal_rule=body.disposal_rule, note=(body.note or "").strip() or None,
        recorded_by=current_user.id, recorded_at=_now(),
    )
    db.add(record)
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="client_representations", record_id=record.id, action="CREATE",
        field_name="representation_type", new_value=record.representation_type,
        client_id=client_id, mandate_id=mandate_id,
        ip_address=_extract_client_ip(request))
    db.commit()
    db.refresh(record)
    return record


@router.post(
    "/{client_id}/representations/{representation_id}/revoke",
    response_model=ClientRepresentationResponse,
)
def revoke_representation(
    client_id: str,
    representation_id: str,
    body: ClientRepresentationRevoke,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor),
):
    """Widerruf statt Loeschen: der Eintrag bleibt als Nachweis erhalten."""
    _get_client_or_404(client_id, db, current_user)
    record = db.query(ClientRepresentation).filter(
        ClientRepresentation.id == representation_id,
        ClientRepresentation.client_id == client_id,
    ).first()
    if record is None:
        raise HTTPException(status_code=404, detail="Vertretung nicht gefunden")
    if record.revoked_at:
        raise HTTPException(status_code=409, detail="Vertretung ist bereits widerrufen")
    record.revoked_at = _now()
    record.revoked_by = current_user.id
    record.revocation_reason = body.reason
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="client_representations", record_id=record.id, action="UPDATE",
        field_name="revoked_at", new_value=record.revoked_at,
        client_id=client_id, mandate_id=record.mandate_id,
        ip_address=_extract_client_ip(request))
    db.commit()
    db.refresh(record)
    return record


# ── Tax Residencies (FATCA/CRS) ────────────────────────────────────────────────

@router.get("/{client_id}/tax-residencies", response_model=list[ClientTaxResidencyResponse])
def list_tax_residencies(
    client_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    _get_client_or_404(client_id, db, current_user)
    return db.query(ClientTaxResidency).filter(
        ClientTaxResidency.client_id == client_id
    ).all()


@router.post("/{client_id}/tax-residencies", response_model=ClientTaxResidencyResponse, status_code=201)
def add_tax_residency(
    client_id: str,
    body: ClientTaxResidencyCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor)
):
    enforce_data_classification(body.data_classification)
    _get_client_or_404(client_id, db, current_user)
    if body.is_primary:
        # Clear existing primary -- analog add_nationality oben.
        db.query(ClientTaxResidency).filter(
            ClientTaxResidency.client_id == client_id,
            ClientTaxResidency.is_primary == 1
        ).update({"is_primary": 0})
    residency = ClientTaxResidency(
        id=new_uuid(), client_id=client_id,
        country_code=body.country_code,
        tax_id_number=body.tax_id_number,
        is_primary=1 if body.is_primary else 0,
        created_at=_now()
    )
    db.add(residency)
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="client_tax_residencies", record_id=residency.id, action="CREATE",
        client_id=client_id)
    db.commit()
    db.refresh(residency)
    return residency


# ── Wealth & Cashflow Summary Views ───────────────────────────────────────────

@router.get("/{client_id}/wealth-summary", response_model=WealthSummaryResponse)
def wealth_summary(
    client_id: str,
    mandate_id: Optional[str] = None,
    target_currency: Annotated[Optional[str], Query(pattern=r"^[A-Z]{3}$")] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Vermoegenssummen des Kunden (K1 / CK-01).

    Nie eine Nominalsumme ueber Waehrungen: jede aktive Position wird mit EINER
    gebundenen, strikten FX-Basis (P3) in die Zielwaehrung konvertiert, erst
    danach summiert. Zielwaehrung: ``mandate_id`` -> Mandatswaehrung, sonst
    ``target_currency``, sonst die einheitliche Positionswaehrung (ohne
    Umrechnung), sonst die eindeutige Mandatswaehrung des Kunden. Fehlender,
    abgelaufener oder ersetzter Kurs (bzw. keine eindeutige Zielwaehrung) ->
    die Maske bleibt lesbar (200), aber ohne jeden Betrag: alle Summen ``None``,
    ``amount_currency`` ``None`` und ``amount_block_reason_code``
    (``CCX_FX_BASIS_*``) samt blockierten Waehrungen -- nie eine Rohsumme.
    Die Felder ``*_chf`` tragen den Betrag in ``amount_currency`` (historischer
    Name)."""
    client = _get_client_or_404(client_id, db, current_user)
    client_name = f"{client.first_name or ''} {client.last_name or ''}".strip()
    try:
        totals = _client_wealth_totals(db, client_id, mandate_id, target_currency, current_user)
    except DomainError as exc:
        detail = exc.as_detail()
        return WealthSummaryResponse(
            client_id=client_id,
            client_name=client_name,
            client_classification=client.client_classification,
            mandate_id=mandate_id,
            amount_block_reason_code=detail["reason_code"],
            amount_block_message=detail["message"],
            amount_block_currencies=list(detail.get("currencies") or []),
        )
    return WealthSummaryResponse(
        client_id=client_id,
        client_name=client_name,
        client_classification=client.client_classification,
        gross_wealth_rappen=totals.gross_wealth_rappen,
        liabilities_rappen=totals.liabilities_rappen,
        net_worth_rappen=totals.net_worth_rappen,
        advisory_wealth_rappen=totals.advisory_wealth_rappen,
        amount_currency=totals.amount_currency,
        gross_wealth_chf=totals.gross_wealth_rappen / 100,
        liabilities_chf=totals.liabilities_rappen / 100,
        net_worth_chf=totals.net_worth_rappen / 100,
        advisory_wealth_chf=totals.advisory_wealth_rappen / 100,
        fx_basis_hash=totals.fx_basis_hash,
        valuation_as_of=totals.valuation_as_of,
        mandate_id=mandate_id,
    )


def _client_wealth_totals(db, client_id, mandate_id, target_currency, current_user):
    """CK-01: Kundensummen ueber die strikte FX-Basis (services.fx_basis)."""
    positions = db.query(WealthPosition).filter(
        WealthPosition.client_id == client_id,
        WealthPosition.deleted_at.is_(None),
        WealthPosition.is_active == 1,
    ).all()
    tenant_id = getattr(current_user, "tenant_id", None)
    mandate_currency = None
    if mandate_id:
        mandate = get_mandate_for_user_or_404(mandate_id, db, current_user)
        if str(mandate.client_id) != str(client_id):
            raise HTTPException(status_code=404, detail="Mandat gehoert nicht zu diesem Kunden.")
        mandate_currency = normalize_currency(mandate.base_currency)
        tenant_id = getattr(mandate, "tenant_id", None) or tenant_id
    mandates = db.query(Mandate).filter(
        Mandate.client_id == client_id, Mandate.deleted_at.is_(None),
    ).all()
    return compute_wealth_totals(
        db, positions, mandates, mandate_currency=mandate_currency,
        target_currency=target_currency, tenant_id=tenant_id,
    )


@router.get("/{client_id}/cashflow-summary", response_model=CashflowSummaryResponse)
def cashflow_summary(
    client_id: str,
    mandate_id: Optional[str] = None,
    target_currency: Annotated[Optional[str], Query(pattern=r"^[A-Z]{3}$")] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Cashflow-Kennzahlen des Kunden (CCX-P3-FX).

    Zielwaehrung nie still CHF: im Mandatskontext (``mandate_id``) die
    Mandatswaehrung, sonst eine explizite ``target_currency``; ohne beides nur,
    wenn alle Cashflows dieselbe belegte Waehrung tragen (dann ohne Umrechnung).
    Umgerechnet wird zeilenweise mit EINER gebundenen, strikten FX-Basis (kein
    Ersatzkurs); fehlt/veraltet ein Kurs oder ist die Waehrung gemischt ohne
    Ziel, endet der Aufruf typisiert (``CCX_FX_BASIS_*``). Die Antwort traegt
    Betrag, Waehrung, ``fx_basis_hash`` und Bewertungsstichtag.
    """
    client = _get_client_or_404(client_id, db, current_user)
    cashflows = db.query(Cashflow).filter(
        Cashflow.client_id == client_id,
        Cashflow.deleted_at.is_(None),
        Cashflow.is_active == 1,
        Cashflow.is_included == 1,
    ).all()
    # 2026-06-14: vermögensgetriebene Cashflows (Hypothekarzins, Amortisation,
    # Miet-/Zinserträge) zählen MIT in die Summe — sie sind echte Cashflows, nur
    # automatisch aus dem Vermögen abgeleitet statt manuell erfasst.
    cashflows = list(cashflows) + _derived_cashflows_for_client(client_id, db)
    currencies = {normalize_currency(getattr(cf, "currency", None)) for cf in cashflows}
    basis = _client_amount_basis(db, client_id, mandate_id, target_currency, currencies, current_user)
    totals = totals_for_year(cashflows, fx_source=basis, target_currency=basis.target_currency)
    client_name = f"{client.first_name or ''} {client.last_name or ''}".strip() or client.client_number or client.id
    return CashflowSummaryResponse(
        client_id=client_id,
        client_name=client_name,
        summary_year=totals["year"],
        recurring_income_rappen=totals["recurring_income_rappen"],
        capital_inflow_rappen=totals["capital_inflow_rappen"],
        total_income_rappen=totals["income_rappen"],
        recurring_expense_rappen=totals["recurring_expense_rappen"],
        capital_outflow_rappen=totals["capital_outflow_rappen"],
        total_expense_rappen=totals["expense_rappen"],
        recurring_net_rappen=totals["recurring_income_rappen"] - totals["recurring_expense_rappen"],
        capital_net_rappen=totals["capital_inflow_rappen"] - totals["capital_outflow_rappen"],
        surplus_rappen=totals["net_rappen"],
        total_income_chf=totals["income_rappen"] / 100,
        total_expense_chf=totals["expense_rappen"] / 100,
        surplus_chf=totals["net_rappen"] / 100,
        amount_currency=basis.target_currency,
        fx_basis_hash=basis.fx_basis_hash,
        valuation_as_of=basis.as_of,
        mandate_id=mandate_id,
    )


def _client_amount_basis(db, client_id, mandate_id, target_currency, currencies, current_user):
    """CCX-P3-FX: Zielwaehrung kundenweiter Summen -- nie still CHF.

    Mandatskontext -> Mandatswaehrung; sonst explizite ``target_currency``;
    ohne beides nur bei einheitlicher, belegter Waehrung (dann ohne Umrechnung),
    sonst ``CCX_FX_BASIS_MISMATCH``. Strikte, gebundene FX-Basis: fehlende
    Waehrung oder fehlender/abgelaufener Kurs -> typisierter Blocker."""
    currencies = set(currencies)
    tenant_id = getattr(current_user, "tenant_id", None)
    if mandate_id:
        mandate = get_mandate_for_user_or_404(mandate_id, db, current_user)
        if str(mandate.client_id) != str(client_id):
            raise HTTPException(status_code=404, detail="Mandat gehoert nicht zu diesem Kunden.")
        summary_currency = normalize_currency(mandate.base_currency)
        tenant_id = getattr(mandate, "tenant_id", None) or tenant_id
    elif target_currency:
        summary_currency = normalize_currency(target_currency)
    elif len(currencies) <= 1 and "" not in currencies:
        summary_currency = next(iter(currencies)) if currencies else None
    else:
        raise DomainError(
            ReasonCode.CCX_FX_BASIS_MISMATCH,
            "Die Betraege liegen in verschiedenen Waehrungen vor; fuer eine Summe ist ein "
            "Mandatskontext (mandate_id) oder eine Zielwaehrung (target_currency) erforderlich.",
            extra={"currencies": sorted(currencies)},
        )
    basis = load_fx_basis(db, summary_currency or "CHF", currencies - {""}, tenant_id=tenant_id)
    basis.require_convertible(currencies)
    return basis


def _adjusted_derived_ids_for_client(client_id: str, db: Session) -> frozenset:
    """H-299 P3: abgeleitete Posten, die eine aktive uebernommene Zeile ersetzt
    (auch wenn sie voruebergehend ausgeschlossen ist)."""
    rows = db.query(Cashflow).filter(
        Cashflow.client_id == client_id,
        Cashflow.deleted_at.is_(None),
        Cashflow.is_active == 1,
        Cashflow.id.like("auto.%"),
    ).all()
    return adjusted_derived_ids(rows)


def _derived_cashflows_for_client(client_id: str, db: Session, *, include_adjusted: bool = False) -> list:
    """Lädt aktive Vermögenspositionen und leitet die periodischen Cashflows ab
    (Hypothekarzins, Amortisation, Miet-/Zinserträge). Read-only, kein DB-Eintrag.
    H-299 P3: vom Berater uebernommene Posten entfallen (die Zeile zaehlt selbst)."""
    positions = db.query(WealthPosition).filter(
        WealthPosition.client_id == client_id,
        WealthPosition.deleted_at.is_(None),
        WealthPosition.is_active == 1,
    ).all()
    return derive_wealth_cashflows(
        positions,
        adjusted_ids=_adjusted_derived_ids_for_client(client_id, db),
        include_adjusted=include_adjusted,
    )


@router.get("/{client_id}/cashflows-derived")
def cashflows_derived(
    client_id: str,
    include_adjusted: bool = False,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Vermögensgetriebene, schreibgeschützte Cashflows (Hypothekarzins,
    Amortisation, Miet-/Zinserträge) — damit die UI sie sichtbar UND klar als
    'automatisch aus Vermögen' gekennzeichnet anzeigen kann.

    H-299 P3: ``adjustable`` = der Berater kann den Posten als eigene Zeile
    uebernehmen und anpassen. Uebernommene Posten fehlen in der Standardliste
    (sie zaehlen als Zeile); mit ``include_adjusted=true`` erscheinen sie als
    automatischer Vorschlag mit ``adjusted_by`` (Id der Zeile)."""
    _get_client_or_404(client_id, db, current_user)
    adjusted = _adjusted_derived_ids_for_client(client_id, db)
    by_target = {}
    if include_adjusted and adjusted:
        for cf in db.query(Cashflow).filter(
            Cashflow.client_id == client_id,
            Cashflow.deleted_at.is_(None),
            Cashflow.is_active == 1,
            Cashflow.id.like("auto.%"),
        ).all():
            target = adjusted_derived_target(cf.id)
            if target:
                by_target[target] = cf.id
    out = []
    for d in _derived_cashflows_for_client(client_id, db, include_adjusted=include_adjusted):
        row = d.to_dict()
        row["adjustable"] = d.id.split(":")[1] in ADJUSTABLE_DERIVED_KINDS
        if d.id in adjusted:
            row["adjusted_by"] = by_target.get(d.id)
        out.append(row)
    return out


# Kategorie der Cashflow-Maske (Feld notes) je uebernommenem Posten.
_ADJUSTED_CATEGORY = {
    "mortgage_interest": "Hypothek / Kredit",
    "rental_income": "Mieteinnahmen",
    "liquidity_interest": "Kapitalertrag",
}


@router.post("/{client_id}/cashflows-derived/adjust",
             response_model=DerivedCashflowAdjustResponse, status_code=201)
def adjust_derived_cashflow(
    client_id: str,
    body: DerivedCashflowAdjustRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor)
):
    """H-299 P3 (Owner-Test 21.12.2026): einen automatisch abgeleiteten Posten
    (Hypothekarzins, Mietertrag, Liquiditaetszins) als eigene Cashflow-Zeile
    uebernehmen, damit der Berater Betrag, Beginn und Ende anpassen kann.

    Die Zeile startet mit genau dem heutigen Vorschlag (keine stille
    Aenderung); ab dann ersetzt sie den Vorschlag in allen Berechnungen
    (``services.wealth_cashflows.adjusted_derived_ids``). Bearbeiten und
    Zuruecksetzen (= Loeschen) laufen ueber die bestehenden Cashflow-Endpunkte."""
    _get_client_or_404(client_id, db, current_user)
    derived_id = body.derived_id.strip()
    parts = derived_id.split(":")
    if len(parts) != 3 or parts[0] != "derived":
        raise HTTPException(status_code=422, detail="Unbekannter automatischer Cashflow.")
    if parts[1] not in ADJUSTABLE_DERIVED_KINDS:
        raise HTTPException(
            status_code=422,
            detail="Dieser automatische Cashflow wird in der Vermögensposition bearbeitet.",
        )
    adjusted = _adjusted_derived_ids_for_client(client_id, db)
    if derived_id in adjusted:
        raise HTTPException(status_code=409, detail="Dieser Cashflow ist bereits angepasst.")
    positions = db.query(WealthPosition).filter(
        WealthPosition.client_id == client_id,
        WealthPosition.deleted_at.is_(None),
        WealthPosition.is_active == 1,
    ).all()
    suggestion = next(
        (d for d in derive_wealth_cashflows(positions, adjusted_ids=adjusted) if d.id == derived_id), None,
    )
    if suggestion is None:
        raise HTTPException(status_code=404, detail="Automatischer Cashflow nicht gefunden.")
    now = _now()
    cf = Cashflow(
        id=adjusted_cashflow_id(derived_id, new_uuid().replace("-", "")[:12]),
        client_id=client_id,
        cashflow_type=suggestion.cashflow_type,
        label=suggestion.label,
        amount_rappen=int(suggestion.amount_rappen),
        currency=suggestion.currency,
        frequency=suggestion.frequency,
        nature=suggestion.nature,
        valid_from=suggestion.valid_from,
        valid_until=suggestion.valid_until,
        is_inflation_linked=1 if suggestion.is_inflation_linked else 0,
        notes=_ADJUSTED_CATEGORY[parts[1]],
        is_active=1, created_at=now, updated_at=now,
    )
    db.add(cf)
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="cashflows", record_id=cf.id, action="CREATE",
        client_id=client_id)
    db.commit()
    db.refresh(cf)
    # Kein Cache-Verwerfen noetig: die Zeile traegt genau den bisherigen
    # Vorschlag, alle Summen bleiben gleich. Jede spaetere Aenderung laeuft
    # ueber PUT/DELETE /clients/{id}/cashflows/{cf_id}, die den Cache verwerfen.
    return {"id": cf.id, "derived_id": derived_id}


def _projection_mandate(client: Client, db: Session, mandate_id: str | None = None) -> Mandate | None:
    """Mandat der Lebensende-Ableitung: das angefragte, sonst das juengste
    nicht geloeschte Mandat des Kunden. Gemeinsam fuer Cashflow-Projektion
    und Stammdaten-Vorschau (H300-03: eine Horizontquelle).

    H300-03 Nachtrag (Probelauf 3b): der Browser schickt die mandate_id des
    aktiven Mandats; ein angefragtes Mandat, das nicht (mehr) zu diesem Kunden
    gehoert, ist 404 statt still das juengste Mandat oder gar keines."""
    query = db.query(Mandate).filter(Mandate.client_id == client.id, Mandate.deleted_at.is_(None))
    if mandate_id:
        mandate = query.filter(Mandate.id == mandate_id).first()
        if mandate is None:
            raise HTTPException(status_code=404, detail="Mandat gehoert nicht zu diesem Kunden")
        return mandate
    return query.order_by(Mandate.created_at.desc()).first()


def _projection_life_expectancy(
    client: Client, db: Session, mandate_id: str | None = None,
) -> tuple[int | None, str | None, str | None, dict | None]:
    """H-299: Lebensende-Jahr aus der EINEN Quelle (BFS-Sterbetafel, wie die
    Engine) fuer das angefragte Mandat, sonst das juengste aktive Mandat bzw.
    nur den Kunden. Rueckgabe (Jahr, reason_code, Hinweis); ist keine Tafel
    anwendbar, bleibt das Jahr leer und der Grund wird ausgewiesen -- kein
    still angenommenes Geburtsjahr + 83/85."""
    mandate = _projection_mandate(client, db, mandate_id)
    try:
        basis = life_expectancy_basis_for(client=client, mandate=mandate)
    except LifeExpectancyUnavailableError as exc:
        return None, exc.reason_code, str(exc), None
    return (basis or {}).get("year"), None, None, basis


def _derive_cashflow_projection_horizon(
    client: Client, db: Session, *, cashflows: list | None = None,
    default_years: int = 40, cap: int = 60, life_year: int | None = None,
) -> int:
    """Cashflow-/Vermoegensverzehr-Projektions-Horizont aus den Stammdaten.

    Anders als der ANLAGEhorizont (endet typischerweise an der Pensionierung)
    soll die IST-Cashflow-Projektion bis zum LEBENSENDE laufen, damit die
    Nach-Pensionierungs-Phase (AHV-Einkommen < Ausgaben -> Vermoegensverzehr)
    ueberhaupt sichtbar wird. Vorher: hartes Default 40, unabhaengig von der Person.

    Genommen wird das spaeteste plausible Jahr aus:
      - dem letzten erfassten Cashflow-Ende (valid_until/valid_from) — die
        Projektion MUSS alle vom Berater erfassten Cashflows abdecken (z.B.
        AHV/Verzehr bis 2060), sonst wird der Verzehr abgeschnitten;
      - ``client.investment_horizon_end`` (explizites Stammdatum);
      - manuell gesetztem ``Mandate.life_expectancy_year``;
      - sonst ``life_year`` aus _projection_life_expectancy (H-299: BFS-
        Sterbetafel bedingt auf das heutige Alter, Paar = Median des letzten
        Ueberlebenden; vorher flach Geburtsjahr +83/+85).
    Fallback ``default_years``.
    """
    from datetime import date as _date

    today_year = _date.today().year

    def _year(value) -> int | None:
        s = str(value or "").strip()
        if len(s) < 4:
            return None
        try:
            return int(s[:4])
        except ValueError:
            return None

    end_years: list[int] = []

    # Letztes erfasstes Cashflow-Jahr (valid_until bevorzugt, sonst valid_from) —
    # die Projektion muss alle Cashflows vollstaendig abbilden.
    for cf in (cashflows or []):
        cf_year = _year(getattr(cf, "valid_until", None)) or _year(getattr(cf, "valid_from", None))
        if cf_year:
            end_years.append(cf_year)

    horizon_end = _year(getattr(client, "investment_horizon_end", None))
    if horizon_end:
        end_years.append(horizon_end)

    if life_year:
        end_years.append(life_year)

    plausible = [y for y in end_years if y > today_year]
    if plausible:
        # +1: das Lebensende-Jahr selbst soll in der Projektion enthalten sein
        # (range startet beim laufenden Jahr), damit der Verzehr bis dahin zu sehen ist.
        return max(1, min(cap, max(plausible) - today_year + 1))
    return default_years



def _unique_retirement_year(db: Session, client_id: str, mandate_id: Optional[str]) -> Optional[int]:
    """KN-B Nachtrag 1: Pensionierungsjahr fuer die indirekte Amortisation --
    vom angefragten Mandat bzw. eindeutig ueber die aktiven Mandate des Kunden;
    sonst None (bestehende Horizontregel)."""
    query = db.query(Mandate).filter(Mandate.client_id == client_id, Mandate.deleted_at.is_(None))
    if mandate_id:
        query = query.filter(Mandate.id == mandate_id)
    years = {int(m.retirement_year) for m in query.all() if getattr(m, "retirement_year", None)}
    return next(iter(years)) if len(years) == 1 else None

@router.get("/{client_id}/cashflow-projection", response_model=CashflowProjectionResponse)
def cashflow_projection(
    client_id: str,
    horizon_years: int | None = Query(default=None, ge=1, le=60),
    indexation: bool = Query(default=True),
    mandate_id: Optional[str] = None,
    target_currency: Annotated[Optional[str], Query(pattern=r"^[A-Z]{3}$")] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from datetime import date as _date

    client = _get_client_or_404(client_id, db, current_user)
    cashflows = db.query(Cashflow).filter(
        Cashflow.client_id == client_id,
        Cashflow.deleted_at.is_(None),
        Cashflow.is_active == 1,
        Cashflow.is_included == 1,
    ).all()
    # #Zeitraum-Fix (2026-06-12): ohne expliziten Override wird der Horizont aus
    # den Stammdaten + erfassten Cashflows bis zum Lebensende abgeleitet (statt
    # hartes Default 40), damit der Vermoegensverzehr nach der Pensionierung
    # vollstaendig sichtbar ist (alle Cashflows abgedeckt).
    life_year, life_reason, life_note, life_basis = _projection_life_expectancy(client, db, mandate_id)
    effective_horizon = (
        int(horizon_years)
        if horizon_years is not None
        else _derive_cashflow_projection_horizon(client, db, cashflows=cashflows, life_year=life_year)
    )
    # 2026-06-14: abgeleitete Vermögens-Cashflows in die Projektion einbeziehen
    # (nach Horizont-Ableitung, damit der Horizont weiterhin aus den erfassten
    # Cashflows + Stammdaten bestimmt wird — die abgeleiteten sind wiederkehrend).
    cashflows = list(cashflows) + _derived_cashflows_for_client(client_id, db)
    start_year = _date.today().year
    horizon = int(effective_horizon or 40)
    # CF-1/CF-2 (2026-07-16): Cashflow-Ansicht mit der Strategie-Engine angleichen.
    # Vorher rief dieser Endpoint totals_for_year(cashflows, yr) OHNE Inflation/FX/
    # Inflows -> die dem Berater/Kunden gezeigte Tabelle divergierte von den
    # Strategie-Zahlen (_load_allocation_inputs in portfolio_engine.py) -> FIDLEG-
    # Vertrauensrisiko. Hier werden dieselben drei Angleichungen angewandt:
    #   1. Inflation: is_inflation_linked-Cashflows werden per CMA-Inflationspfad
    #      aufgezinst (AHV/Lohn/Miete wachsen; Bonus/Erbschaft bleiben nominal).
    #   2. FX: Fremdwaehrungs-Cashflows werden zu CHF konvertiert.
    #   3. Wealth-Inflows: erwartete Zufluesse (Erbschaft/Bonus/Saeule3b) werden als
    #      zusaetzliche Zufluss-Beitraege addiert (KEINE Cashflow-Rows).
    #
    # ARCHITEKTUR: Dieser Endpoint ist CLIENT-scoped, die Engine ist MANDAT-scoped.
    # Fuer die client-weite Ansicht daher:
    #   - Inflation: aktuell gueltige CMA (is_current=1) — Inflation ist CMA-Ebene,
    #     kein mandat-spezifischer Wert noetig. Ohne CMA -> None -> nominale Darstellung.
    #   - Waehrung: Ziel = 'CHF' (Schweizer Berater-Default), da am Client-Level kein
    #     eindeutiges Mandat/base_currency existiert.
    #   - Wealth-Inflows: ALLE aktiven WealthInflow-Records des Clients (mandate-
    #     spezifische UND client-weite), da client-scoped ueber alle Mandate aggregiert.
    from services.portfolio_engine import (
        _inflation_path_series,
        _wealth_inflow_series_rappen,
    )

    # FX-Source spiegelt die Engine (_load_allocation_inputs): bei Lade-Fehler
    # 2026-07-24 (Generalaudit): Fallback auf FXRateSource() (Default-Kurse)
    # statt None -- FXRateSource.from_db() faengt intern schon jeden Fehler ab
    # und faellt selbst auf Default-Kurse zurueck, dieser aeussere except
    # greift praktisch nie. Faellt er doch, ist fx_source=None schlechter
    # (deaktiviert Konvertierung komplett statt Naeherung zu zeigen).
    # CCX-P3-FX: wie cashflow-summary -- Mandatskontext oder explizite
    # Zielwaehrung, strikte gebundene FX-Basis (kein Ersatzkurs), nie still CHF.
    wealth_inflow_rows = db.query(WealthInflow).filter(
        WealthInflow.client_id == client_id,
        WealthInflow.deleted_at.is_(None),
        WealthInflow.is_active == 1,
    ).all()
    # N-909-10: ein Zufluss ohne Waehrung wird benannt (Bezeichnung/Jahr, keine
    # Betraege) statt einer anonymen Sperre; die Waehrung wird nie geraten.
    missing_ccy = [i for i in wealth_inflow_rows if not normalize_currency(getattr(i, "currency", None))]
    if missing_ccy:
        names = ", ".join(
            f"«{getattr(i, 'label', '') or 'Zufluss'}» ({getattr(i, 'expected_year', '—')})" for i in missing_ccy
        )
        raise DomainError(
            ReasonCode.CCX_FX_BASIS_MISSING,
            f"Vermoegenszufluss ohne Waehrung: {names}. Bitte die Waehrung erfassen -- sie wird nie geraten.",
            extra={"inflows": [
                {"id": str(i.id), "label": getattr(i, "label", None), "expected_year": getattr(i, "expected_year", None)}
                for i in missing_ccy
            ]},
        )
    amount_currencies = {normalize_currency(getattr(cf, "currency", None)) for cf in cashflows}
    amount_currencies |= {normalize_currency(getattr(i, "currency", None)) for i in wealth_inflow_rows}
    fx_source = _client_amount_basis(
        db, client_id, mandate_id, target_currency, amount_currencies, current_user,
    )
    target_currency = fx_source.target_currency

    # 2026-06-14 (#31 B-2): Hypothek-Amortisation/Refinanzierung jahresabhängig
    # einrechnen — konsistent mit der Strategie-Engine. Positiv = weniger Zinslast
    # (direkte Amortisation), negativ = mehr (3% nach Ablauf/5J-SARON).
    #
    # CASHFLOW-FX-MORTGAGE-001 (Audit-Finding, 2026-10-07): dieser Call stand
    # bisher VOR der fx_source/target_currency-Ermittlung oben und lief daher
    # immer mit den Funktions-Defaults (fx_source=None, target_currency="CHF").
    # Fuer jede Hypothekenposition in Fremdwaehrung wirft
    # _convert_position_rappen() dann einen harten ValueError (keine stille
    # 1:1-Konvertierung zulaessig) -- der komplette Cashflow-Tab wurde fuer
    # diesen Client unbenutzbar. portfolio_engine.py ruft dieselbe Funktion
    # an allen Stellen bereits korrekt mit fx_source/target_currency auf;
    # dieser Endpoint (laut eigenem CF-1/CF-2-Kommentar unten explizit "mit
    # der Strategie-Engine angleichen") war die einzige Ausnahme.
    #
    # CASHFLOW-AMORTIZATION-CAP-001 (Audit-Finding, 2026-10-07): bislang wurde
    # NUR mortgage_interest_adjustment_series() aufgerufen, nie
    # mortgage_amortization_adjustment_series() -- eine direkte Amortisation
    # wurde dadurch in dieser Ansicht (anders als in der Strategie-Engine,
    # siehe portfolio_engine.py) auf ewig als laufende Ausgabe weitergezaehlt,
    # auch nachdem die Restschuld bereits auf 0 getilgt war. Beide Serien
    # nutzen dieselbe additive Vorzeichen-Konvention (positiv = Ausgabe um
    # diesen Betrag reduzieren, siehe jeweilige Docstrings in
    # services/wealth_cashflows.py) und werden daher elementweise summiert,
    # bevor sie unten wie zuvor auf recurring_expense_rappen/net_rappen
    # angewendet werden.
    # H300-01: EIN Stichtag fuer Tabelle, IST-Kurve und Engine (K-03/H285-01).
    # Das Ausgangsvermoegen ist per Stichtag bewertet; Zahlungen davor stecken
    # schon darin und zaehlen im ersten Jahr nicht nochmals.
    projection_cutoff = _projection_cutoff(start_year)
    first_year_months = valuation_year_months(start_year)
    _mort_positions = db.query(WealthPosition).filter(
        WealthPosition.client_id == client_id,
        WealthPosition.deleted_at.is_(None),
        WealthPosition.is_active == 1,
    ).all()
    _mort_interest_adj = mortgage_interest_adjustment_series(
        _mort_positions, horizon, start_year,
        fx_source=fx_source, target_currency=target_currency,
        adjusted_ids=_adjusted_derived_ids_for_client(client_id, db),  # H-299 P3
        first_year_months=first_year_months,  # H300-01: wie die Engine
    )
    # KN-B Nachtrag 1: indirekte Amortisation bis zum Pensionierungsjahr.
    _mort_amortization_adj = mortgage_amortization_adjustment_series(
        _mort_positions, horizon,
        fx_source=fx_source, target_currency=target_currency,
        start_year=start_year, retirement_year=_unique_retirement_year(db, client_id, mandate_id),
        first_year_months=first_year_months,
    )
    _mort_adj = [
        int(a) + int(b) for a, b in zip(_mort_interest_adj, _mort_amortization_adj)
    ]

    # CMA-EFFECTIVE-DATE-001: derselbe Resolver (inkl. Gueltigkeitsfenster)
    # wie die Engine statt "irgendeine is_current-Zeile". Fehlt eine wirksame
    # CMA, bleibt es beim bisherigen Verhalten ohne Inflationspfad; eine
    # mehrdeutige/unlesbare Referenz wird nicht still aufgeloest.
    from services.jurisdiction.exceptions import JurisdictionReferenceDataConflictError
    from services.jurisdiction.resolve import resolve_effective_cma_or_none
    try:
        cma = resolve_effective_cma_or_none(db, "CH")
    except JurisdictionReferenceDataConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    # Indexierungs-Schalter (2026-07-19, wie Referenzmethodik): Globaler Master-Toggle fuer
    # die Cashflow-Projektions-Ansicht. indexation=True (Default) = heutiges
    # CF-Verhalten (is_inflation_linked-Cashflows werden per CMA-Inflationspfad
    # aufgezinst, gilt fuer Einnahmen UND Ausgaben sowie Wealth-Inflows).
    # indexation=False = alles nominal (keine Aufzinsung). FX bleibt unabhaengig
    # aktiv, da Waehrungsumrechnung keine Indexierung ist.
    inflation_series_bps = (
        _inflation_path_series(cma, horizon, start_year)
        if (cma is not None and indexation)
        else None
    )

    wealth_inflows = db.query(WealthInflow).filter(
        WealthInflow.client_id == client_id,
        WealthInflow.deleted_at.is_(None),
        WealthInflow.is_active == 1,
    ).all()
    # INFLOW-CERTAINTY-001: wie in der Strategie-Engine nur sichere Zufluesse
    # (unsichere Erbschaft/Bonus ohne Zusage sind nicht eingerechnet).
    from services.wealth_inflow_certainty import certain_inflows

    inflow_series = _wealth_inflow_series_rappen(
        certain_inflows(wealth_inflows), horizon, start_year, inflation_series_bps,
        fx_source=fx_source, target_currency=target_currency,
    )
    # CASHFLOW-TAB-PENSION-PAYOUTS-001 (2026-10-21): automatische Vorsorge-
    # bezuege (3a/FZ/Police, #642/#651) aus DERSELBEN Ledger-Quelle wie die
    # Engine (PensionTransferLedgerV1 via pension_payout_view) -- keine zweite
    # Formel. Verknuepfte Bezuege stehen bereits als erfasster Zufluss in
    # inflow_series und werden nicht doppelt gezaehlt. Geburts-/Pensionierungs-
    # jahr aus dem juengsten Mandat (wie die Horizont-Ableitung oben).
    # Fail-closed wie die Engine: inkonsistente Verknuepfung -> 409 mit
    # reason_code statt still falscher Projektion.
    from models.mandates import Mandate
    from services.pension_transfer_ledger import PensionTransferLedgerError
    from services.portfolio_engine_pension_positions import pension_payout_view

    _pension_mandate = (
        db.query(Mandate)
        .filter(Mandate.client_id == client.id, Mandate.deleted_at.is_(None))
        .order_by(Mandate.created_at.desc())
        .first()
    )
    try:
        pension_view = pension_payout_view(
            inflow_series, _mort_positions, wealth_inflows,
            start_year=start_year, fx_source=fx_source,
            target_currency=target_currency, mandate=_pension_mandate,
        )
    except PensionTransferLedgerError as exc:
        raise HTTPException(
            status_code=409,
            detail={"reason_code": exc.reason_code, "message": exc.message},
        ) from exc
    pension_series = pension_view.pension_payout_series_rappen

    rows = []
    for offset in range(horizon):
        yr = start_year + offset
        t = totals_for_year(
            cashflows,
            yr,
            inflation_series_bps=inflation_series_bps,
            start_year=start_year,
            fx_source=fx_source,
            target_currency=target_currency,
            not_before=projection_cutoff,
        )
        adj = int(_mort_adj[offset]) if offset < len(_mort_adj) else 0
        # Wealth-Inflows als Zufluss-Beitrag (Erbschaft/Bonus sind Kapital-Zufluesse).
        inflow = int(inflow_series[offset]) if offset < len(inflow_series) else 0
        pension = int(pension_series[offset]) if offset < len(pension_series) else 0
        rows.append(CashflowYearRow(
            year=yr,
            recurring_income_rappen=t["recurring_income_rappen"],
            capital_inflow_rappen=t["capital_inflow_rappen"] + inflow,
            income_rappen=t["income_rappen"] + inflow + pension,
            recurring_expense_rappen=max(0, t["recurring_expense_rappen"] - adj),
            capital_outflow_rappen=t["capital_outflow_rappen"],
            expense_rappen=max(0, t["expense_rappen"] - adj),
            net_rappen=t["net_rappen"] + adj + inflow + pension,
            pension_payout_rappen=pension,
        ))
    return CashflowProjectionResponse(
        client_id=client_id,
        start_year=start_year,
        years=rows,
        pension_transfers=list(pension_view.transfers),
        pension_ledger_hash=pension_view.ledger_hash,
        amount_currency=target_currency,
        life_expectancy_year=life_year,
        life_expectancy_reason_code=life_reason,
        life_expectancy_note=life_note or (life_basis or {}).get("text"),
        life_expectancy_basis=life_basis,
        valuation_date=projection_cutoff.isoformat() if projection_cutoff else None,
        first_year_months=first_year_months,
    )


# ---------------------------------------------------------------------------
# Sprint U-36 (2026-06-06): Client-Login-Verwaltung (Berater erstellt Kunden-
# Login fuer einen seiner Klienten).
# ---------------------------------------------------------------------------

@router.post("/{client_id}/client-login", status_code=201)
def create_client_login(
    client_id: str,
    body: dict,
    request: Request = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor),
):
    """Sprint U-36: Erstellt User mit role='client' + ClientLogin-Linkage.

    Body (Pflicht):
      - username: str
    Optional:
      - full_name: str (Default: Kunde.first_name + last_name)
      - email: str

    K-27: KEIN Passwort. Das Konto entsteht ohne nutzbares Passwort; die Antwort
    enthaelt einen einmaligen Aktivierungslink (72 Stunden gueltig, nur als Hash
    gespeichert), mit dem die Kundin oder der Kunde das Passwort selbst setzt
    (``POST /auth/invite/accept``). Wurde der Link per E-Mail zugestellt, steht
    er NICHT in der Antwort (``link_delivery = "nur_email"``). Ein mitgeschicktes
    Passwortfeld wird mit 422 abgelehnt.

    Bedingungen:
      - Berater muss den Client besitzen (oder Admin sein)
      - Username darf nicht vergeben sein
      - Pro Client darf nur EINE aktive Linkage existieren
    """
    from models.client_login import ClientLogin

    client = _get_client_or_404(client_id, db, current_user)

    # K-27: kein Mitarbeitender setzt oder kennt ein Kundenpasswort.
    portal_access.refuse_password_fields(body)
    # K-26: Typen wie zuvor ueber das Schema pruefen (422 statt 500).
    try:
        body = ClientLoginCreate.model_validate(body)
    except ValidationError as exc:
        from fastapi.exceptions import RequestValidationError
        raise RequestValidationError(exc.errors()) from exc
    username = body.username.strip()
    if not username:
        raise HTTPException(status_code=422, detail="username erforderlich")

    existing_user = db.query(User).filter(
        User.username == username,
        User.deleted_at.is_(None),
    ).first()
    if existing_user:
        raise HTTPException(status_code=409, detail="Benutzername bereits vergeben")

    existing_link = db.query(ClientLogin).filter(
        ClientLogin.client_id == client.id,
        ClientLogin.is_active == 1,
    ).first()
    if existing_link:
        raise HTTPException(status_code=409, detail="Fuer diesen Kunden existiert bereits ein aktiver Login")

    now = _now()
    full_name = (body.full_name or "").strip() or f"{client.first_name} {client.last_name}".strip()
    email = str(body.email) if body.email else None
    # K-26: ux_users_email_active -- eine bereits vergebene E-Mail ist ein
    # Konflikt, kein Serverfehler.
    if email and db.query(User.id).filter(
        func.lower(User.email) == email.lower(), User.deleted_at.is_(None),
    ).first():
        raise HTTPException(status_code=409, detail="E-Mail-Adresse bereits vergeben")
    # SEC-1 (2026-07-04): Client-Login-User erbt tenant_id vom Parent-Client
    # (Fallback: Tenant des anlegenden Beraters), analog create_mandate. Damit
    # entstehen keine "herrenlosen" NULL-Tenant-Client-User mehr (harte Mandanten-
    # trennung / FINMA/FIDLEG/DSG; Vorbedingung fuer spaetere NOT-NULL-Constraint).
    client_user_tenant_id = getattr(client, "tenant_id", None) or getattr(current_user, "tenant_id", None)
    # Guard: Ist kein Tenant ableitbar, darf im Strict-/Multi-Kontext KEIN NULL-
    # Tenant-User entstehen (waere fuer JEDEN Tenant sichtbar). Legacy-Single/
    # non-strict bleibt zulaessig (BC).
    if not (client_user_tenant_id and str(client_user_tenant_id).strip()):
        from config import settings as _settings
        _strict = getattr(_settings, "strict_tenant_isolation", False)
        _multi = getattr(_settings, "tenancy_mode", "single") == "multi"
        if _strict or _multi:
            raise HTTPException(
                status_code=409,
                detail="Tenant nicht bestimmbar — Client-Login kann im Multi-/Strict-Modus nicht ohne Mandant angelegt werden",
            )
    # 2026-07-25 (Generalaudit): assert_within_quota fehlte hier -- anders als
    # create_user/invite_user (routers/auth.py) liess sich max_users durch
    # beliebig viele Client-Portal-Logins umgehen (Lizenzmodell-Bypass), da
    # services.quota zaehlt ALLE User-Zeilen des Tenants unabhaengig von role.
    assert_within_quota(db, client_user_tenant_id, "users")
    client_user = User(
        id=new_uuid(),
        username=username,
        # K-27: Platzhalter; issue_activation setzt einen zufaelligen, nie mitgeteilten Hash.
        password_hash="!",
        full_name=full_name,
        email=email,
        role="client",
        tenant_id=client_user_tenant_id,
        is_active=1,
        created_at=now,
        updated_at=now,
    )
    db.add(client_user)
    db.flush()

    link = ClientLogin(
        id=new_uuid(),
        user_id=client_user.id,
        client_id=client.id,
        created_by=current_user.id,
        created_at=now,
        is_active=1,
    )
    db.add(link)

    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="client_logins", record_id=link.id, action="CREATE",
        new_value=f"client_id={client.id} user_id={client_user.id}")
    activation = portal_access.issue_activation(
        db, user=client_user, issued_by=current_user, request=request,
        client_id=client.id, reason="neuer_zugang", existing_account=False,
    )
    db.commit()

    return {
        "client_login_id": link.id,
        "user_id": client_user.id,
        "username": client_user.username,
        "client_id": client.id,
        "status": "activation_pending",
        **activation,
    }


@router.post("/{client_id}/client-login/activation")
def reissue_client_login_activation(
    client_id: str,
    request: Request = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor),
):
    """K-27: stellt fuer den aktiven Portalzugang dieses Kunden einen NEUEN
    einmaligen Aktivierungslink aus (Link verloren oder abgelaufen, Passwort
    vergessen, Altkonto mit vom Berater gesetztem Passwort).

    Entwertet sofort das bisherige Passwort, einen frueheren Link und alle
    Sitzungen des Kontos; bis zur Aktivierung kann das Konto nichts ansehen und
    nichts signieren. Kein Body: ein Passwort laesst sich hier nicht setzen."""
    client = _get_client_or_404(client_id, db, current_user)
    link, client_user = portal_access.active_portal_account(db, client.id)
    if client_user is None:
        raise HTTPException(status_code=404, detail="Für diesen Kunden besteht kein aktiver Portalzugang.")
    activation = portal_access.issue_activation(
        db, user=client_user, issued_by=current_user, request=request,
        client_id=client.id, reason="neuer_link", existing_account=True,
    )
    db.commit()
    return {
        "client_login_id": link.id,
        "user_id": client_user.id,
        "username": client_user.username,
        "client_id": client.id,
        "status": "activation_pending",
        **activation,
    }

# ── DSG-Datenexport (Roadmap-Punkt 10) ────────────────────────────────────────

@router.get("/{client_id}/data-export")
def export_data(
    client_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor),
):
    """DSG-Auskunft (Art. 25) -- H10 C-DSG-02 (DSG-Technikaudit 2026-11-11):
    der direkte Export ist stillgelegt. Ein Admin-Download allein belegt
    keinen Auskunftsprozess (Eingang, Identitaetspruefung, Frist, Entscheid,
    Zustellnachweis). Der Export entsteht nur noch ueber den Betroffenen-
    anfrage-Fall: POST /privacy/subject-requests, Identitaet, Entscheid, dann
    POST /privacy/subject-requests/{id}/export. Es werden keine Daten
    ausgegeben; fremde Kunden bleiben 404.
    """
    _get_client_or_404(client_id, db, current_user)
    raise HTTPException(status_code=409, detail={
        "reason_code": ReasonCode.SUBJECT_REQUEST_REQUIRED.value,
        "message": (
            "Der direkte Datenexport ist stillgelegt. Auskunft und Herausgabe laufen ueber "
            "eine Betroffenenanfrage (Datenschutz > Betroffenenanfragen): Eingang erfassen, "
            "Identitaet pruefen, entscheiden, dann ueber den Fall exportieren und die "
            "Zustellung nachweisen."
        ),
        "workflow": "/privacy/subject-requests",
    })
