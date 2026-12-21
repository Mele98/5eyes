"""WP3 (Backend-Router fuer Jurisdiktions-Verwaltung + CMA-Freigabe, 2026-07-31):
Verwaltungs-Endpunkte fuer JurisdictionProfile/JurisdictionHomeBiasDefault
(models/jurisdiction.py, WP1) + CMA-Kandidaten-Berechnung (services/
jurisdiction/data_pipeline.py) + CMA-Freigabe (CapitalMarketAssumption.status
-> "committee_approved").

# Rollen-Wahl (dokumentiert, wie in der Aufgabenstellung gefordert)
- Lesen (GET, auch home-bias-defaults): require_advisor. Ein Berater muss
  wissen, welche Jurisdiktionen ueberhaupt existieren/freigegeben sind und
  welche Home-Bias-Defaults fuer ein Mandat greifen wuerden -- reine
  Lesezugriffe, kein Risiko.
- Schreiben von Stammdaten (PUT Profile, POST/PUT/DELETE Home-Bias-Defaults):
  require_admin (Stammdaten-Pflege, analog zu ProductUniverseEntry in
  routers/review.py).
- CMA-Kandidaten-Berechnung + CMA-Freigabe: require_portfolio_management
  (dedizierte IC-Rolle, siehe services/auth.py Docstring).

# CH-Lock (harter Constraint der Aufgabenstellung)
code=="CH" darf NIEMALS ueber diese Routen veraendert werden -- weder das
JurisdictionProfile noch (fachlich wirkungslos, da CH nie aus dieser Tabelle
liest -- siehe services/jurisdiction/resolve.py::resolve_home_bias_defaults)
die Home-Bias-Defaults. Jeder Mutationsversuch mit code=="CH" wirft 403 MIT
klarer Fehlermeldung. Es gibt bewusst KEINE DELETE-Route fuer JurisdictionProfile
selbst (Profile werden ausschliesslich per Seed angelegt, siehe
services/jurisdiction/de_seed.py) -- der CH-Lock ist dadurch fuer den
Loeschfall bereits strukturell erfuellt (keine Route existiert, die geloescht
werden koennte).
"""
from __future__ import annotations

from datetime import date, datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.db_integrity import raise_if_check_violation
from database import get_db, new_uuid, settings  # H-292: settings ueber bestehende Kante (kein neuer Fan-out)
from models.allocation import CapitalMarketAssumption
from models.jurisdiction import JurisdictionHomeBiasDefault, JurisdictionProfile
from models.users import User
from schemas.allocation import CapitalMarketAssumptionResponse
from schemas.jurisdiction import (
    JurisdictionHomeBiasDefaultCreate,
    JurisdictionHomeBiasDefaultResponse,
    JurisdictionHomeBiasDefaultUpdate,
    JurisdictionProfileResponse,
    JurisdictionProfileUpdate,
)
from services.audit import log
from services.auth import (
    require_admin, require_admin_global_reference_writer, assert_row_in_own_tenant,
    require_advisor,
    require_portfolio_management,
    require_reference_data_reader,
)
# Bugfix 2026-08-07 (CEO/CFO/CIO-Audit): Quell-IP fuer Jurisdiktions-/CMA-Admin-Aktionen.
from routers.auth import _extract_client_ip
from services.jurisdiction.exceptions import CMAValidityWindowError
from services.jurisdiction.resolve import (
    assert_cma_activatable_on,
    cma_name_conflict_message,
    current_cma_name_conflict,
    is_current_cma_name_violation,
)
from services.jurisdiction.data_pipeline import (
    InsufficientYieldCurveDataError,
    NoYieldCurveSourceConfiguredError,
    compute_cma_candidate_for_jurisdiction,
)

router = APIRouter(prefix="/jurisdictions", tags=["Jurisdiktionen"])

# Separater Router (kein "/jurisdictions"-Prefix): die CMA-Freigabe haengt
# an der bestehenden CapitalMarketAssumption-Resource, nicht an einer
# konkreten Jurisdiktion (eine id ist bereits eindeutig).
cma_approval_router = APIRouter(tags=["Kapitalmarktannahmen"])

_CH_LOCK_DETAIL = "Schweiz-Jurisdiktion ist gesperrt -- Aenderungen ueber diese API sind nicht erlaubt."
_COMMITTEE_APPROVED_STATUS = "committee_approved"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _assert_not_ch(code: str) -> None:
    if code == "CH":
        raise HTTPException(status_code=403, detail=_CH_LOCK_DETAIL)


def _get_profile_or_404(code: str, db: Session) -> JurisdictionProfile:
    profile = db.query(JurisdictionProfile).filter(JurisdictionProfile.code == code).first()
    if not profile:
        raise HTTPException(status_code=404, detail=f"Jurisdiktion '{code}' nicht gefunden")
    return profile


def _get_home_bias_row_or_404(code: str, row_id: str, db: Session) -> JurisdictionHomeBiasDefault:
    row = db.query(JurisdictionHomeBiasDefault).filter(
        JurisdictionHomeBiasDefault.id == row_id,
        JurisdictionHomeBiasDefault.jurisdiction_code == code,
        JurisdictionHomeBiasDefault.deleted_at.is_(None),
    ).first()
    if not row:
        raise HTTPException(
            status_code=404,
            detail=f"Home-Bias-Default {row_id} fuer Jurisdiktion '{code}' nicht gefunden",
        )
    return row


# ── JurisdictionProfile ─────────────────────────────────────────────────────


@router.get("", response_model=list[JurisdictionProfileResponse])
def list_jurisdictions(
    db: Session = Depends(get_db),
    # H-210: Jurisdiktionsprofile sind globale Referenzdaten (keine Kundendaten);
    # Portfolio Management braucht sie fuer CMA-Kandidat und Freigabe.
    current_user: User = Depends(require_reference_data_reader),
):
    return db.query(JurisdictionProfile).order_by(JurisdictionProfile.code.asc()).all()


@router.get("/{code}", response_model=JurisdictionProfileResponse)
def get_jurisdiction(
    code: str,
    db: Session = Depends(get_db),
    # H-210: Jurisdiktionsprofile sind globale Referenzdaten (keine Kundendaten);
    # Portfolio Management braucht sie fuer CMA-Kandidat und Freigabe.
    current_user: User = Depends(require_reference_data_reader),
):
    return _get_profile_or_404(code, db)


@router.put("/{code}", response_model=JurisdictionProfileResponse)
def update_jurisdiction(
    code: str,
    body: JurisdictionProfileUpdate,
    request: Request,
    db: Session = Depends(get_db),
    # H-224 (Sicherheits-Vollaudit): global fuer alle Firmen -> im Mehrfirmenbetrieb nur Plattformbetreiber.
    current_user: User = Depends(require_admin_global_reference_writer),
):
    _assert_not_ch(code)
    profile = _get_profile_or_404(code, db)
    payload = body.model_dump(exclude_unset=True)
    for field_name, value in payload.items():
        setattr(profile, field_name, value)
    profile.updated_at = _now()
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="jurisdiction_profiles", record_id=profile.id, action="UPDATE",
        ip_address=_extract_client_ip(request))
    db.commit()
    db.refresh(profile)
    return profile


# ── JurisdictionHomeBiasDefault ─────────────────────────────────────────────


@router.get("/{code}/home-bias-defaults", response_model=list[JurisdictionHomeBiasDefaultResponse])
def list_home_bias_defaults(
    code: str,
    preference_key: str | None = Query(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor),
):
    q = db.query(JurisdictionHomeBiasDefault).filter(
        JurisdictionHomeBiasDefault.jurisdiction_code == code,
        JurisdictionHomeBiasDefault.deleted_at.is_(None),
    )
    if preference_key is not None:
        q = q.filter(JurisdictionHomeBiasDefault.preference_key == preference_key)
    return q.order_by(
        JurisdictionHomeBiasDefault.preference_key.asc(),
        JurisdictionHomeBiasDefault.preference_value.asc(),
        JurisdictionHomeBiasDefault.sort_order.asc().nulls_last(),
    ).all()


@router.post(
    "/{code}/home-bias-defaults",
    response_model=JurisdictionHomeBiasDefaultResponse,
    status_code=201,
)
def create_home_bias_default(
    code: str,
    body: JurisdictionHomeBiasDefaultCreate,
    request: Request,
    db: Session = Depends(get_db),
    # H-224 (Sicherheits-Vollaudit): global fuer alle Firmen -> im Mehrfirmenbetrieb nur Plattformbetreiber.
    current_user: User = Depends(require_admin_global_reference_writer),
):
    # CH-Splits sind hartcodiertes Python (services/portfolio_engine.py::
    # _build_sub_allocations) -- eine DB-Zeile fuer CH waere wirkungslos und
    # wuerde eine Aenderbarkeit suggerieren, die nicht existiert.
    if code == "CH":
        raise HTTPException(
            status_code=403,
            detail=(
                "CH-Home-Bias-Splits sind hartcodiert (services/portfolio_engine.py) "
                "und werden NIE aus dieser Tabelle gelesen -- ein Eintrag hier waere wirkungslos."
            ),
        )
    now = _now()
    row = JurisdictionHomeBiasDefault(
        id=new_uuid(),
        jurisdiction_code=code,
        preference_key=body.preference_key,
        preference_value=body.preference_value,
        sub_asset_class=body.sub_asset_class,
        split_bps=body.split_bps,
        rationale_text=body.rationale_text,
        is_provisional=body.is_provisional,
        sort_order=body.sort_order,
        created_by=current_user.id,
        created_at=now,
        updated_at=now,
    )
    db.add(row)
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="jurisdiction_home_bias_defaults", record_id=row.id, action="CREATE",
        ip_address=_extract_client_ip(request))
    db.commit()
    db.refresh(row)
    return row


@router.put(
    "/{code}/home-bias-defaults/{row_id}",
    response_model=JurisdictionHomeBiasDefaultResponse,
)
def update_home_bias_default(
    code: str,
    row_id: str,
    body: JurisdictionHomeBiasDefaultUpdate,
    request: Request,
    db: Session = Depends(get_db),
    # H-224 (Sicherheits-Vollaudit): global fuer alle Firmen -> im Mehrfirmenbetrieb nur Plattformbetreiber.
    current_user: User = Depends(require_admin_global_reference_writer),
):
    _assert_not_ch(code)
    row = _get_home_bias_row_or_404(code, row_id, db)
    payload = body.model_dump(exclude_unset=True)
    for field_name, value in payload.items():
        setattr(row, field_name, value)
    row.updated_at = _now()
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="jurisdiction_home_bias_defaults", record_id=row.id, action="UPDATE",
        ip_address=_extract_client_ip(request))
    db.commit()
    db.refresh(row)
    return row


@router.delete("/{code}/home-bias-defaults/{row_id}", status_code=204)
def delete_home_bias_default(
    code: str,
    row_id: str,
    request: Request,
    db: Session = Depends(get_db),
    # H-224 (Sicherheits-Vollaudit): global fuer alle Firmen -> im Mehrfirmenbetrieb nur Plattformbetreiber.
    current_user: User = Depends(require_admin_global_reference_writer),
):
    _assert_not_ch(code)
    row = _get_home_bias_row_or_404(code, row_id, db)
    row.deleted_at = _now()
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="jurisdiction_home_bias_defaults", record_id=row.id, action="DELETE",
        ip_address=_extract_client_ip(request))
    db.commit()
    return None


# ── CMA-Kandidaten-Berechnung (echte Marktdaten) ────────────────────────────


@router.post("/{code}/cma/compute-candidate", response_model=CapitalMarketAssumptionResponse)
def compute_cma_candidate(
    code: str,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_portfolio_management),
):
    # CH nutzt diese Pipeline nie (CH-CMA wird manuell/IC gepflegt, siehe
    # routers/allocation.py::update_cma) -- ein Aufruf hier waere sinnlos.
    if code == "CH":
        raise HTTPException(
            status_code=403,
            detail="CH nutzt die Kapitalmarktdaten-Pipeline nicht (CMA wird manuell/IC gepflegt).",
        )
    try:
        cma = compute_cma_candidate_for_jurisdiction(
            db, code, date.today().isoformat(), created_by_user_id=current_user.id,
            # H-292: derselbe Schluessel wie in der Admin-Uebersicht (settings inkl. .env).
            fred_api_key=settings.fred_api_key,
        )
    except (NoYieldCurveSourceConfiguredError, InsufficientYieldCurveDataError) as exc:
        # Harte Vorgabe: NIEMALS eine erfundene Zahl als Fallback -- der
        # Client bekommt die genaue Fehlerursache, kein generisches 500.
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="capital_market_assumptions", record_id=cma.id, action="CREATE",
        new_value=f"data_pipeline candidate jurisdiction={code} status={cma.status}",
        ip_address=_extract_client_ip(request))
    db.commit()
    db.refresh(cma)
    return cma


# ── CMA-Freigabe ─────────────────────────────────────────────────────────────


def _current_cma_scope_query(db: Session, jurisdiction: str | None, tenant_id: str | None):
    q = db.query(CapitalMarketAssumption).filter(
        CapitalMarketAssumption.is_current == 1,
        CapitalMarketAssumption.deleted_at.is_(None),
    )
    q = q.filter(
        CapitalMarketAssumption.jurisdiction.is_(None)
        if jurisdiction is None
        else CapitalMarketAssumption.jurisdiction == jurisdiction
    )
    q = q.filter(
        CapitalMarketAssumption.tenant_id.is_(None)
        if tenant_id is None
        else CapitalMarketAssumption.tenant_id == tenant_id
    )
    return q


def _has_any_return_assumption(cma: CapitalMarketAssumption) -> bool:
    """Mindestens ein *_return_bps-Feld der Zeile ist gesetzt.

    Bewusst nur die Untergrenze "nicht vollstaendig leer": welche Felder je
    Jurisdiktion Pflicht sind, ist ein offener Owner-Entscheid und wird hier
    nicht erfunden."""
    return any(
        getattr(cma, column.name, None) is not None
        for column in CapitalMarketAssumption.__table__.columns
        if column.name.endswith("_return_bps")
    )


@cma_approval_router.post(
    "/capital-market-assumptions/{id}/approve",
    response_model=CapitalMarketAssumptionResponse,
)
def approve_capital_market_assumption(
    id: str,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_portfolio_management),
):
    """Setzt CapitalMarketAssumption.status="committee_approved" fuer die
    Zeile mit der gegebenen id.

    Design-Entscheidung (dokumentiert wie in der Aufgabenstellung erlaubt):
    ein frisch freigegebener Kandidat wird SOFORT aktiv (is_current=1) --
    eine IC-Freigabe ohne Aktivierung waere ein toter Zustand, den niemand
    explizit anfordert (das WP-Doc nennt genau diesen Use-Case: "data_derived"
    -> "committee_approved" Freigabe). Die zuvor aktuelle Zeile DERSELBEN
    Jurisdiktion+Tenant-Scope wird dabei mit with_for_update() gelockt und auf
    is_current=0 gesetzt (analog zum Muster in routers/allocation.py::
    update_cma). CH-Zeilen (jurisdiction IS NULL) sind i.d.R. bereits
    committee_approved + is_current=1 -- ein Aufruf darauf ist dann ein
    No-Op-Erfolg (kein Fehler), aendert aber nichts an der bestehenden
    CH-Versionierung durch routers/allocation.py::update_cma.
    """
    cma = db.query(CapitalMarketAssumption).filter(
        CapitalMarketAssumption.id == id,
        CapitalMarketAssumption.deleted_at.is_(None),
    ).first()
    if not cma:
        raise HTTPException(status_code=404, detail=f"CapitalMarketAssumption {id} nicht gefunden")
    # H-224 (Sicherheits-Vollaudit): firmengebundene Zeile einer ANDEREN Firma
    # nie per blosser ID freigeben (Rolle ist firmengebunden). 404 statt 403,
    # damit fremde Existenz nicht sichtbar wird.
    assert_row_in_own_tenant(cma.tenant_id, current_user, f"CapitalMarketAssumption {id} nicht gefunden")

    # CMA-APPROVAL-PREFLIGHT-001: ein Kandidat ohne eine einzige Rendite-
    # annahme kann keine Marktbasis fuer Solver/MC/Bericht sein -> fail-closed,
    # Status und is_current bleiben unveraendert.
    if not _has_any_return_assumption(cma):
        raise HTTPException(
            status_code=409,
            detail=(
                f"CapitalMarketAssumption {id} enthaelt keine einzige "
                "Renditeannahme (*_return_bps) und kann nicht freigegeben werden."
            ),
        )
    if not cma.is_current:
        # CMA-EFFECTIVE-DATE-001: die Freigabe aktiviert den Kandidaten und
        # loest die Vorgaengerin ab -- nur, wenn er heute wirksam ist.
        try:
            assert_cma_activatable_on(cma.valid_from, cma.valid_until)
        except CMAValidityWindowError as exc:
            raise HTTPException(
                status_code=422,
                detail={"reason_code": exc.reason_code, "message": exc.message},
            ) from exc
    cma.status = _COMMITTEE_APPROVED_STATUS
    activate, prev = not cma.is_current, None
    if activate:
        prev = _current_cma_scope_query(db, cma.jurisdiction, cma.tenant_id).filter(
            CapitalMarketAssumption.id != cma.id,
        ).with_for_update().first()
        # K-26: eine abgeloeste Version (oder ein Kandidat), deren Name bereits
        # in einem anderen Geltungsbereich aktuell ist, wuerde ux_cma_one_current
        # verletzen -- Konflikt statt 500, nichts wird veraendert.
        if current_cma_name_conflict(
            db, cma.assumption_set_name, [cma.id, prev.id if prev is not None else None],
            cma.tenant_id,
        ) is not None:
            db.rollback()
            raise HTTPException(status_code=409, detail=cma_name_conflict_message(cma.assumption_set_name))
    conflict_name = cma.assumption_set_name
    # Codex H-287: die Vorpruefung schliesst weder eine gleichzeitige zweite
    # Freigabe noch eine fuer diese Sitzung unsichtbare Zeile (PostgreSQL-RLS)
    # aus -- dann meldet erst der Index den Konflikt (am Flush oder am Commit).
    try:
        if activate:
            if prev is not None:
                prev.is_current = 0
                # Gleicher Name wie die Vorgaengerin: erst abloesen, dann aktivieren
                # (SQLAlchemy ordnet UPDATEs derselben Tabelle nach Primaerschluessel).
                db.flush()
            cma.is_current = 1
        cma.updated_at = _now()

        log(db, user_id=current_user.id, user_name=current_user.full_name,
            table_name="capital_market_assumptions", record_id=cma.id, action="APPROVE",
            ip_address=_extract_client_ip(request))
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise_if_check_violation(exc)
        if not is_current_cma_name_violation(exc):
            raise
        raise HTTPException(status_code=409, detail=cma_name_conflict_message(conflict_name)) from exc
    db.refresh(cma)
    return cma
