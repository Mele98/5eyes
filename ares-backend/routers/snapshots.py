from datetime import datetime, timezone
from uuid import uuid4
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from core.customer_terms import DRIFT_UNAVAILABLE_TEXTS
from database import annual_returns_release_required, get_db
from services.auth import get_current_user, get_mandate_for_user_or_404, require_advisor
from services.audit import log
from services.data_classification import enforce_data_classification
# CCX-P4: direkt aus services.auth (derselbe Helfer, den routers.auth nur
# weiterreicht) -- Router importieren keine Router.
from services.auth import extract_client_ip as _extract_client_ip
# CCX-P4: "Portfolio umsetzen" nur mit publizierter, frischer Soll-Allokation.
from services.allocation_publication_gate import (
    published_allocation_matches_snapshot,
    require_published_allocation,
)
from models.snapshots import StrategySnapshot, AssetClassAnnualReturn
from models.mandates import Mandate
from schemas.snapshots import StrategySnapshotCreate, StrategySnapshotResponse, DriftResult

router = APIRouter(prefix="/mandates/{mandate_id}/strategy-snapshots", tags=["snapshots"])

ASSET_CLASSES = ["Aktien", "Obligationen", "Immobilien", "Liquiditaet", "Alternative"]
SOLL_FIELDS = {
    "Aktien":       "soll_equities_bps",
    "Obligationen": "soll_bonds_bps",
    "Immobilien":   "soll_real_estate_bps",
    "Liquiditaet":  "soll_liquidity_bps",
    "Alternative":  "soll_alternatives_bps",
}
BAND_LO_FIELDS = {
    "Aktien":       "band_equities_lo_bps",
    "Obligationen": "band_bonds_lo_bps",
    "Immobilien":   "band_real_estate_lo_bps",
    "Liquiditaet":  "band_liquidity_lo_bps",
    "Alternative":  "band_alternatives_lo_bps",
}
BAND_HI_FIELDS = {
    "Aktien":       "band_equities_hi_bps",
    "Obligationen": "band_bonds_hi_bps",
    "Immobilien":   "band_real_estate_hi_bps",
    "Liquiditaet":  "band_liquidity_hi_bps",
    "Alternative":  "band_alternatives_hi_bps",
}

# Synthetische Benchmarks für Chart (Gewichte als Dezimalzahlen, Summe = 1.0)
SPI_PROXY = {"Aktien": 0.70, "Obligationen": 0.20, "Immobilien": 0.05, "Liquiditaet": 0.05, "Alternative": 0.00}
CONSERVATIVE_PROXY = {"Aktien": 0.20, "Obligationen": 0.55, "Immobilien": 0.15, "Liquiditaet": 0.10, "Alternative": 0.00}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _get_mandate(mandate_id: str, db: Session, current_user) -> Mandate:
    return get_mandate_for_user_or_404(mandate_id, db, current_user)


def _classify_status(ac: str, drifted_bps: dict, original_bps: dict, snapshot: StrategySnapshot) -> str:
    lo = getattr(snapshot, BAND_LO_FIELDS[ac])
    hi = getattr(snapshot, BAND_HI_FIELDS[ac])
    drifted_val = drifted_bps[ac]
    delta = drifted_val - original_bps[ac]
    if lo is None or hi is None:
        if abs(delta) <= 100:
            return "green"
        if abs(delta) <= 300:
            return "yellow"
        return "red"
    if lo <= drifted_val <= hi:
        return "green"
    band_width = hi - lo
    tolerance = max(200, round(band_width * 0.25))
    if (lo - tolerance) <= drifted_val <= (hi + tolerance):
        return "yellow"
    return "red"


def _compute_cumulative(weights: dict, returns_by_year: dict, years: list) -> list:
    """Berechnet kumulierten Portfolio-Return normiert auf 100."""
    w = dict(weights)
    result = [100.0]
    for year in years:
        year_returns = returns_by_year.get(year, {})
        new_w = {}
        for ac in ASSET_CLASSES:
            r = year_returns.get(ac, 0) / 10000.0
            new_w[ac] = w.get(ac, 0.0) * (1 + r)
        total = sum(new_w.values())
        if total > 0:
            w = {ac: v / total for ac, v in new_w.items()}
        result.append(round(result[-1] * (total if total > 0 else 1.0), 4))
    return result


@router.post("", response_model=StrategySnapshotResponse, status_code=201)
def create_snapshot(
    mandate_id: str,
    body: StrategySnapshotCreate,
    request: Request,
    db: Session = Depends(get_db),
    current_user=Depends(require_advisor),
):
    enforce_data_classification(body.data_classification)
    mandate = _get_mandate(mandate_id, db, current_user)
    # CCX-P4: der Strategie-Snapshot ("Portfolio umsetzen") haelt nur die
    # publizierte, frische Soll-Allokation fest -- und genau deren Quoten und
    # Baender (kein Browserstand, kein Entwurf).
    state = require_published_allocation(
        db, mandate, channel="strategy_snapshot", user=current_user,
        ip_address=_extract_client_ip(request),
    )
    if not published_allocation_matches_snapshot(db, state, body):
        raise HTTPException(status_code=409, detail={
            "reason_code": "CCX_VALIDATION_HASH_MISMATCH",
            "message": "Die Quoten weichen von der publizierten Soll-Allokation ab. Bitte neu laden.",
            "channel": "strategy_snapshot",
        })
    now = _now()
    snap = StrategySnapshot(
        id=str(uuid4()),
        mandate_id=mandate_id,
        snapshot_date=body.snapshot_date,
        advisory_assets_rappen=body.advisory_assets_rappen,
        risk_profile_score=body.risk_profile_score,
        risk_profile_label=body.risk_profile_label,
        soll_equities_bps=body.soll_equities_bps,
        soll_bonds_bps=body.soll_bonds_bps,
        soll_real_estate_bps=body.soll_real_estate_bps,
        soll_liquidity_bps=body.soll_liquidity_bps,
        soll_alternatives_bps=body.soll_alternatives_bps,
        band_equities_lo_bps=body.band_equities_lo_bps,
        band_equities_hi_bps=body.band_equities_hi_bps,
        band_bonds_lo_bps=body.band_bonds_lo_bps,
        band_bonds_hi_bps=body.band_bonds_hi_bps,
        band_real_estate_lo_bps=body.band_real_estate_lo_bps,
        band_real_estate_hi_bps=body.band_real_estate_hi_bps,
        band_liquidity_lo_bps=body.band_liquidity_lo_bps,
        band_liquidity_hi_bps=body.band_liquidity_hi_bps,
        band_alternatives_lo_bps=body.band_alternatives_lo_bps,
        band_alternatives_hi_bps=body.band_alternatives_hi_bps,
        advisor_note=body.advisor_note,
        goals_summary_json=body.goals_summary_json,
        created_by=current_user.id,
        created_at=now,
        updated_at=now,
    )
    db.add(snap)
    log(
        db,
        user_id=current_user.id,
        user_name=current_user.full_name,
        table_name="strategy_snapshots",
        record_id=snap.id,
        action="CREATE",
        mandate_id=mandate_id,
        ip_address=_extract_client_ip(request),
    )
    db.commit()
    db.refresh(snap)
    return snap


@router.get("", response_model=list[StrategySnapshotResponse])
def list_snapshots(
    mandate_id: str,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    _get_mandate(mandate_id, db, current_user)
    return (
        db.query(StrategySnapshot)
        .filter(
            StrategySnapshot.mandate_id == mandate_id,
            StrategySnapshot.deleted_at.is_(None),
        )
        # Sekundaer nach created_at: snapshot_date ist ein client-gesetzter Tages-
        # String -> bei zwei Snapshots am selben Kalendertag sonst nicht-deterministisch.
        .order_by(StrategySnapshot.snapshot_date.desc(), StrategySnapshot.created_at.desc())
        .all()
    )


@router.get("/latest/drift", response_model=DriftResult)
def get_drift(
    mandate_id: str,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    mandate = _get_mandate(mandate_id, db, current_user)

    snapshot = (
        db.query(StrategySnapshot)
        .filter(
            StrategySnapshot.mandate_id == mandate_id,
            StrategySnapshot.deleted_at.is_(None),
        )
        # Sekundaer nach created_at (siehe list_snapshots): sonst kann bei zwei
        # Snapshots am selben Tag der aeltere als "latest" fuer die Drift-Ampel gewinnen.
        .order_by(StrategySnapshot.snapshot_date.desc(), StrategySnapshot.created_at.desc())
        .first()
    )
    if not snapshot:
        raise HTTPException(status_code=404, detail="Kein Snapshot vorhanden")

    snapshot_year = int(snapshot.snapshot_date[:4])
    current_year = datetime.now(timezone.utc).year

    # D1-8 (H-328 P1-1): nur Hauptreihen (Sub-Anlageklassen ueberschrieben
    # frueher still die Hauptreihe ihrer Klasse).
    returns_query = db.query(AssetClassAnnualReturn).filter(
        AssetClassAnnualReturn.year >= snapshot_year,
        AssetClassAnnualReturn.year < current_year,
        AssetClassAnnualReturn.sub_asset_class.is_(None),
    )
    if annual_returns_release_required():
        # N-935R-03 (ROL-b): in Produktion/EXE nie Jahresrenditen aus dem
        # Start-Seeding (source='seed'), auch nicht aus einer Bestands-DB.
        returns_query = returns_query.filter(
            (AssetClassAnnualReturn.source.is_(None)) | (AssetClassAnnualReturn.source != "seed")
        )
    returns_rows = returns_query.all()

    # Jahres-Returns als Dict aufbauen
    returns_by_year: dict[int, dict[str, int]] = {}
    for row in returns_rows:
        if row.year not in returns_by_year:
            returns_by_year[row.year] = {}
        returns_by_year[row.year][row.asset_class] = row.return_bps

    # D1-8: Waehrung, Basis und Jahresende wie im Backtest, ohne Umrechnung
    # -> sonst fail-closed (keine Drift, Grund benannt).
    unavailable = _drift_unavailable_cause(
        returns_rows, returns_by_year, str(getattr(mandate, "base_currency", None) or "CHF"))
    if unavailable is not None:
        returns_by_year = {}

    has_drift_data = len(returns_by_year) > 0
    sorted_years = sorted(returns_by_year.keys())

    # Originale SOLL-Allokation
    original_bps = {ac: getattr(snapshot, SOLL_FIELDS[ac]) for ac in ASSET_CLASSES}

    # Theoretische Drift berechnen
    weights = {ac: original_bps[ac] / 10000.0 for ac in ASSET_CLASSES}
    for year in sorted_years:
        year_returns = returns_by_year[year]
        new_weights = {}
        for ac in ASSET_CLASSES:
            r = year_returns.get(ac, 0) / 10000.0
            new_weights[ac] = weights[ac] * (1 + r)
        total = sum(new_weights.values())
        weights = {ac: v / total for ac, v in new_weights.items()} if total > 0 else weights

    drifted_bps = {ac: round(weights[ac] * 10000) for ac in ASSET_CLASSES}
    delta_bps = {ac: drifted_bps[ac] - original_bps[ac] for ac in ASSET_CLASSES}

    # Bandgrenzen
    bands = {
        ac: {
            "lo": getattr(snapshot, BAND_LO_FIELDS[ac]),
            "hi": getattr(snapshot, BAND_HI_FIELDS[ac]),
        }
        for ac in ASSET_CLASSES
    }

    # Ampel-Status
    status = {ac: _classify_status(ac, drifted_bps, original_bps, snapshot) for ac in ASSET_CLASSES}

    # Chart: kumulierter Return, Startwert = 100
    # Y-Achse: index 0 = Snapshot-Jahr-Beginn, dann ein Wert pro Jahr
    chart_years = [snapshot_year] + sorted_years
    strat_weights = {ac: original_bps[ac] / 10000.0 for ac in ASSET_CLASSES}
    spi_weights = dict(SPI_PROXY)
    cons_weights = dict(CONSERVATIVE_PROXY)

    chart_strategy = [100.0]
    chart_spi = [100.0]
    chart_cons = [100.0]

    for year in sorted_years:
        yr = returns_by_year[year]

        def step(w):
            new_w = {ac: w.get(ac, 0.0) * (1 + yr.get(ac, 0) / 10000.0) for ac in ASSET_CLASSES}
            tot = sum(new_w.values())
            if tot > 0:
                new_w = {ac: v / tot for ac, v in new_w.items()}
            port_ret = sum(w.get(ac, 0.0) * yr.get(ac, 0) / 10000.0 for ac in ASSET_CLASSES)
            return new_w, port_ret

        strat_weights, r_s = step(strat_weights)
        spi_weights, r_p = step(spi_weights)
        cons_weights, r_c = step(cons_weights)

        chart_strategy.append(round(chart_strategy[-1] * (1 + r_s), 4))
        chart_spi.append(round(chart_spi[-1] * (1 + r_p), 4))
        chart_cons.append(round(chart_cons[-1] * (1 + r_c), 4))

    return DriftResult(
        snapshot_id=snapshot.id,
        snapshot_date=snapshot.snapshot_date,
        advisory_assets_rappen=snapshot.advisory_assets_rappen,
        risk_profile_label=snapshot.risk_profile_label,
        original=original_bps,
        drifted=drifted_bps,
        delta=delta_bps,
        bands=bands,
        status=status,
        chart_years=[str(y) for y in chart_years],
        chart_strategy=chart_strategy,
        chart_spi_proxy=chart_spi,
        chart_conservative=chart_cons,
        has_drift_data=has_drift_data,
        unavailable_reason=DRIFT_UNAVAILABLE_TEXTS[unavailable] if unavailable else None,
    )


# D1-8: belegte Renditebasen (Gesamtrendite bzw. modellierter Geldmarktertrag).
_DRIFT_BASES = ("TR", "MODEL_ACCRUAL")


def _drift_unavailable_cause(rows, returns_by_year, currency: str) -> str | None:
    """Grund (Schluessel von ``DRIFT_UNAVAILABLE_TEXTS``) oder ``None``."""
    if not rows:
        return None
    years = sorted(returns_by_year)
    if years != list(range(years[0], years[0] + len(years))) or any(
            set(returns_by_year[y]) != set(ASSET_CLASSES) for y in years):
        return "incomplete"
    for row in rows:
        if str(row.return_currency or "").upper() != currency.upper():
            return "currency"
    for row in rows:
        if str(row.return_basis or "").upper() not in _DRIFT_BASES:
            return "basis"
    for row in rows:
        if str(row.source or "").startswith("backfill:") and not str(getattr(row, "calendar_version", None) or "").strip():
            return "year_end_unproven"
    return None
