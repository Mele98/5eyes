"""Sprint U-P21 (2026-05-24): Advisory-Report-Aggregator.

Liefert die vollständige Daten-Struktur für den 15-Seiten institutionellen
Depotcheck-Report. Konsumiert die bestehenden Ares-Engines (portfolio_engine,
depot_check, foundation_example, risk_matrix etc.) und aggregiert sie in
ein stabiles JSON-Schema, das sowohl die React-Sub-App (ares-desktop/
frontend/reporting/) als auch das Server-PDF (services/pdf/documents/
advisory_report.py, kommt in U-P26) konsumieren.

Architektur-Prinzipien:
- 1 Funktion pro Sektion (private `_build_<sektion>`), das Modul bleibt
  modular ohne aufgeblähten Single-Page-Code.
- Daten kommen primär aus Engine-Berechnungen. Berater-Texte (Anmerkungen,
  Vorgehen) sind Override-Punkte: heute Default-Platzhalter, später per
  `MandateReportOverrides`-Tabelle persistierbar (folgt in eigenem Sprint).
- Statische Inhalte (Pruefpunkte-Beschreibungen, Investmentgrundsaetze,
  Disclaimer) leben in Konstanten am Modul-Ende — der Berater darf sie
  per Admin-UI editieren, default ist Ares-Hauspruefung.

Branding-Disziplin (per Memory): KEINE Dritt-Marken in Code/Texten/PDF.
Alle Bezeichnungen sind Ares-eigen.

Bezug: docs/planning/2026-05-24-sprint-u-p21-advisory-report-backend.md
"""
from __future__ import annotations
from core.customer_terms import goal_value_display, status_legend_for_rows  # zielwk2 (CIO 3/5/7/8)
from core.goal_fan_marks import fan_marks  # zielwk2 (CIO 7)
from core.customer_terms import MC_RANGE_BLOCKED_TEXT, fx_basis_blocked_text, sector_label  # H-306 rest2; mcq2 A10; mcq4 N9
from core.goal_metric_contract import (
    GOAL_STATUS_NOT_ASSESSABLE,
    TAU_UNREACHABLE_PPM,
    canonical_goal_rows,
    goal_shortfall_note,
    goal_status_display,
    goal_status_fields,
)

from core.holdings_rule import ist_partially_derived
from core.mc_precision import KPI_KEYS, display_kpi_bps  # mcq2 (A1212 A3)
from core.presentation_rounding import format_bps_as_pct, format_pp_difference_bps, goal_value_formatters

import json
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from contextlib import nullcontext

from services.valuation_clock import bound_valuation_date, parse_valuation_date, valuation_date  # zb31 / ADR-1b
from typing import Any, Mapping

from sqlalchemy import or_, text as _sql_text
from sqlalchemy.orm import Session

from config import BACKTEST_WITHHELD_NOTE, OBJECTIVE_CUSTOMER_LABELS, backtest_customer_release, backtest_withheld, objective_customer_text, reasoning_reports_variant_fallback
from models.clients import Client
from models.mandates import Mandate
from core.product_evidence import bound_rate_terms, bound_term
from core.reason_codes import DomainError, ReasonCode
from models.users import User
from models.allocation import OptimizerPolicy
from models.wealth import Cashflow, WealthInflow, WealthPosition
from services.valuation_clock import bound_valuation_date, bound_valuation_date_or_none, parse_valuation_date  # H-375 F4
from core.presentation_rounding import probability_bps  # mcq3 (B8)
from services.fx_basis import FxBasisError, compute_wealth_totals, load_fx_basis, strict_model_fx_source
from services.product_exposures import (  # H-306 AUD-DC-01 / H-310b A2
    UNASSIGNED_EXPOSURE_KEY,
    assignment_from_coverage_bps,
    coverage_block_note,
    coverage_reaches_statement_minimum,
    exposure_assignment,
)
from services.portfolio_engine_mc_simulation import _simulation_horizon_derivation  # K-41
# A-7 Auflage (Codex H-291, #1050): Bewertungsbasis eines Ausgabenziels mit
# Bezug Gesamtvermoegen -- dieselbe Regel wie die Zielzeile der Simulation.
from services.portfolio_engine_mc_simulation import _is_recurring_outflow_goal, expense_goal_advisory_basis_note  # zielwk
from services.cashflow_timeline import annual_amount_rappen  # zielwk: Jahresbetrag eines Zahlungsstroms
# KN9a / N-934-01..02: eine Integritaetsregel fuer alle Kundenkanaele.
from services.advisory_log_service import (  # noqa: F401  (Re-Export)
    PROTOCOL_TEXT_TAMPERED, AdvisoryLogIntegrityFailed, advisory_log_integrity_message,
    assert_shown_entries_intact, conflict_text_view, customer_protocol_entry, ProtocolReader, report_notes_view)


def assert_report_advisory_log_integrity(payload: dict[str, Any], *, document: str) -> None:
    """Fail-closed: der Report zeigt in Sektion 16 genau einen Eintrag
    (``beratungsprotokoll.latest_entry``). Passt dessen Pruefsumme nicht zum
    Inhalt (``integrity_verified is False``), geht der Report an keinen Kunden
    (Advisory-Report-PDF 409, Kundenportal neutral). True und None bleiben
    erlaubt."""
    protocol = payload.get("beratungsprotokoll") if isinstance(payload, dict) else None
    entry = protocol.get("latest_entry") if isinstance(protocol, dict) else None
    if isinstance(entry, dict):
        assert_shown_entries_intact([entry], document=document, latest_only=True)
    # L2c (H-192): veraenderte versiegelte Freitexte der Berichtsnotizen und
    # Interessenkonflikte sperren denselben Kanal (gleiche 409-Form).
    failures = payload.get(PROTOCOL_TEXT_FAILURES_KEY) if isinstance(payload, dict) else None
    for failure in failures or ():
        raise AdvisoryLogIntegrityFailed(
            failure.get("entry_id"), document=document, entry_kind=failure.get("entry_kind", ""),
            message=(
                f"{document} kann nicht als Kunden-PDF erzeugt werden: Die Prüfsumme "
                f"{failure.get('label', 'eines Eintrags')} passt nicht zu ihrem Inhalt. Der "
                "Eintrag wurde nach dem Speichern verändert oder ist beschädigt. Bitte die "
                "Datenbank prüfen lassen (Sicherung) und den Eintrag neu erfassen."
            ),
        )


PROTOCOL_TEXT_FAILURES_KEY = "protocol_text_integrity_failures"


def _protocol_text_failures(notes: Any, conflicts: Any) -> list[dict[str, Any]]:
    failures: list[dict[str, Any]] = []
    if notes is not None and getattr(notes, "text_state", None) == PROTOCOL_TEXT_TAMPERED:
        failures.append({"entry_kind": "report_notes", "entry_id": getattr(notes, "id", None),
                         "label": "der Berichtsnotizen des Beraters"})
    for conflict_id in (conflicts or {}).get("integrity_failed_ids") or () if isinstance(conflicts, dict) else ():
        failures.append({"entry_kind": "conflict_disclosure", "entry_id": conflict_id,
                         "label": "der Beschreibung eines Interessenkonflikts"})
    return failures


# ---------------------------------------------------------------------------
# Entry-Point
# ---------------------------------------------------------------------------

_CACHE_KEY = "_advisory_aggregator_call_cache"


def _aggregator_cache_get(db: Session, key: Any, factory) -> Any:
    """Sprint U-18: Call-scoped Cache fuer Sub-Queries innerhalb eines
    compute_advisory_report()-Aufrufs.

    Wenn der Aufruf-Cache nicht gesetzt ist (Funktion direkt aufgerufen
    ohne compute() drumherum -> z.B. in Helper-Tests), faellt der Helper
    auf factory() zurueck — kein Crash, nur kein Caching.
    """
    cache = db.info.get(_CACHE_KEY)
    if cache is None:
        return factory()
    if key not in cache:
        cache[key] = factory()
    return cache[key]


def _cached_fx_source(db: Session, mandate: Any = None) -> Any:
    """Eine FX-Quelle je Report-Aufruf (Wealth-Summary und Reserve-Sektion
    teilen sie; TOTAL-WEALTH-LIABILITY-001 ohne zusaetzliche Query).

    Fallback auf FXRateSource() statt None (Generalaudit 2026-07-24):
    from_db() faengt Fehler selbst ab; None wuerde die Umrechnung abschalten.
    """
    # CCX-P3-FX (N-909-01): auch der Engine-Spiegel (Reserve) nur mit strikter
    # Quelle; ein Ersatzkurs fuehrt zur typisierten Sperre bzw. zum Ausblenden.
    return _aggregator_cache_get(db, ("fx_source",), lambda: strict_model_fx_source(db, tenant_id=getattr(mandate, "tenant_id", None)))


def _cached_active_positions(db: Session, client_id: str) -> list[Any]:
    """Aktive Vermoegenspositionen je Bericht (eine Query fuer Summen und FX-Basis)."""
    return _aggregator_cache_get(db, ("active_positions", client_id), lambda: (
        db.query(WealthPosition)
        .filter(
            WealthPosition.client_id == client_id,
            WealthPosition.is_active == 1,
            WealthPosition.deleted_at.is_(None),
        )
        .all()
    ))


def _cached_active_inflows(db: Session, client_id: str) -> list[Any]:
    """Aktive Vermoegenszufluesse je Bericht (eine Query fuer Reserve, Prognose, FX-Basis)."""
    return _aggregator_cache_get(db, ("active_inflows", client_id), lambda: (
        db.query(WealthInflow)
        .filter(
            WealthInflow.client_id == client_id,
            WealthInflow.deleted_at.is_(None),
            WealthInflow.is_active == 1,
        )
        .all()
    ))


def _report_currencies(db: Session, mandate: Mandate) -> set[str]:
    """Alle Waehrungen, die in eine kundenweite Summe oder die Prognose
    einfliessen: aktive Vermoegenspositionen, Cashflows, Zufluesse."""
    client_id = str(getattr(mandate, "client_id", "") or "")
    currencies = {
        str(getattr(wp, "currency", "") or "").upper().strip()
        for wp in _cached_active_positions(db, client_id)
    }
    currencies |= {
        str(getattr(cf, "currency", "") or "").upper().strip()
        for cf in _cached_active_cashflows(db, client_id)
    }
    currencies |= {
        str(getattr(inflow, "currency", "") or "").upper().strip()
        for inflow in _cached_active_inflows(db, client_id)
    }
    return currencies


def _cached_report_fx_basis(db: Session, mandate: Mandate) -> Any:
    """CCX-P3-FX: genau EINE gebundene FX-Basis je Bericht (Zielwaehrung =
    Mandatswaehrung). Strikt: nur belegte, frische DB-Kurse; ein Ersatzkurs
    (DEFAULT_FX_RATES) ist fehlend und wird nie kundenwirksam."""
    target = str(getattr(mandate, "base_currency", "") or "").upper().strip()
    return _aggregator_cache_get(
        db, ("report_fx_basis", str(mandate.id)),
        lambda: load_fx_basis(db, target, _report_currencies(db, mandate) - {""},
                              tenant_id=getattr(mandate, "tenant_id", None)),
    )


def _fx_reason(code: Any) -> ReasonCode:
    """Katalogisierter FX-Blocker (statisch aufloesbar)."""
    if code == ReasonCode.CCX_FX_BASIS_STALE:
        return ReasonCode.CCX_FX_BASIS_STALE
    if code == ReasonCode.CCX_FX_BASIS_MISMATCH:
        return ReasonCode.CCX_FX_BASIS_MISMATCH
    return ReasonCode.CCX_FX_BASIS_MISSING


def _fx_block_status(exc: Any, basis: Any = None) -> dict[str, Any]:
    """Typisierter Blocker statt Summe (nie 0, nie Ersatzkurs)."""
    extra = getattr(exc, "extra", {}) or {}
    return {
        "reason_code": str(_fx_reason(getattr(exc, "reason_code", None))),
        "message": str(getattr(exc, "message", "") or exc),
        "currencies": list(extra.get("currencies") or []),
        "fx_basis_hash": extra.get("fx_basis_hash") or getattr(basis, "fx_basis_hash", None),
    }


def _cached_latest_recommendation_run(db: Session, mandate: Mandate) -> Any:
    """U-18: einmal pro compute() statt 4x (Sektionen 5, 8-10, 13).

    REP-002 (Codex-Audit 2026-08-25): im client_facing-Modus (siehe
    compute_advisory_report()) wird NUR ein Final-Run beruecksichtigt, der
    entweder keine Target-Allocation-Bindung traegt (Altbestand vor dieser
    Bindung) oder an die AKTUELLE TargetAllocation gebunden ist -- ein
    Draft/Superseded-Run oder ein Final-Run einer inzwischen ueberholten
    Allokation darf nie in den Kundenportal-Report gelangen.

    PDF-RUN-RESOLVER-001: der Berater-/PDF-/React-Pfad (der auch das
    "kundenfertige" Advisory-Report-PDF erzeugt) nahm bisher den juengsten
    Run JEDES Status und JEDER Allokation. Er nutzt jetzt dieselbe Regel wie
    das Portfolio-PDF (services/recommendation_run_resolver.py): Final, sonst
    Draft, gebunden an die aktuelle TargetAllocation; Superseded nie. Kein
    passender Run -> None (Sektionen zeigen "keine Empfehlung").
    """
    from models.review import RecommendationRun
    from services.recommendation_run_resolver import resolve_current_recommendation_run
    cache = db.info.get(_CACHE_KEY) or {}
    client_facing = bool(cache.get("_client_facing"))

    def _factory():
        if not client_facing:
            current_ta = _cached_current_ta(db, mandate)
            return resolve_current_recommendation_run(
                db, mandate.id, getattr(current_ta, "id", None)
            )
        query = db.query(RecommendationRun).filter(RecommendationRun.mandate_id == mandate.id)
        if client_facing:
            query = query.filter(RecommendationRun.result_status == "Final")
            current_ta = _cached_current_ta(db, mandate)
            if current_ta is not None:
                query = query.filter(
                    or_(
                        RecommendationRun.target_allocation_id.is_(None),
                        RecommendationRun.target_allocation_id == current_ta.id,
                    )
                )
        return query.order_by(RecommendationRun.created_at.desc()).first()

    return _aggregator_cache_get(db, ("latest_run", mandate.id, client_facing), _factory)


def _cached_latest_rec_positions(db: Session, mandate: Mandate) -> list[Any]:
    """U-18: einmal pro compute() statt 4x."""
    from models.review import RecommendationPosition
    def _factory():
        run = _cached_latest_recommendation_run(db, mandate)
        if run is None:
            return []
        return (
            db.query(RecommendationPosition)
            .filter(RecommendationPosition.run_id == run.id)
            .all()
        )
    return _aggregator_cache_get(db, ("rec_positions", mandate.id), _factory)


def _cached_rec_products_by_id(db: Session, mandate: Mandate) -> dict[str, Any]:
    """U-18: einmal pro compute() statt 3x. Liefert dict id -> Product."""
    from models.review import Product
    def _factory():
        positions = _cached_latest_rec_positions(db, mandate)
        product_ids = [p.product_id for p in positions if p.product_id]
        if not product_ids:
            return {}
        products = (
            db.query(Product).filter(Product.id.in_(product_ids)).all()
        )
        return {p.id: p for p in products}
    return _aggregator_cache_get(db, ("rec_products_by_id", mandate.id), _factory)


def _cached_current_ta(db: Session, mandate: Mandate) -> Any:
    """U-18: einmal pro compute() statt 5+ Lookups (Sektionen 4, 7, 11, 12, 13)."""
    from models.allocation import TargetAllocation
    return _aggregator_cache_get(
        db,
        ("current_ta", mandate.id),
        lambda: (
            db.query(TargetAllocation)
            .filter(
                TargetAllocation.mandate_id == mandate.id,
                TargetAllocation.is_current == 1,
                TargetAllocation.deleted_at.is_(None),
            )
            .first()
        ),
    )


def _cached_projection_gate(db: Session, mandate: Mandate) -> Any:
    """MC-CONTEXT-001 (Codex-Review PR #645): EIN Staleness-Urteil fuer alle
    Sektionen, die Werte der Soll-Allokation projizieren (Sektion 4 Key-
    Metrics, 7 Zielkompatibilitaet, 11 Zielerreichung + Monte-Carlo-Pfade,
    17 Stress-Replay). Nutzt den im Aggregator bereits berechneten
    Depot-Check (dieselbe Regel wie Sektionen 7/8/13), sonst eigene Pruefung.
    Siehe services/report_projection_gate.py."""
    from services.report_projection_gate import (
        gate_error,
        resolve_report_projection_gate,
    )

    def _factory():
        cache = db.info.get(_CACHE_KEY) or {}
        try:
            return resolve_report_projection_gate(
                db, mandate, _cached_current_ta(db, mandate),
                depot_check=cache.get("_depot_check"),
                assessment=_cached_current_ra_is_current(db, mandate),
                assessment_preloaded=True,
            )
        except Exception:  # noqa: BLE001 - Gate-Fehler = fail-closed
            # MC-CONTEXT-001: eine nicht pruefbare Allokation ist nie
            # "current"; der Report bleibt erzeugbar, projiziert aber nichts.
            return gate_error()

    return _aggregator_cache_get(db, ("projection_gate", mandate.id), _factory)


def _allocation_projection_hidden(db: Session, mandate: Mandate) -> bool:
    """True, wenn Projektionen der Soll-Allokation (Zielerreichung, MC-KPIs,
    Stress-Replay, Benchmark-Attribution, Soll-Werte der Sektionen 7-10/13)
    fail-closed ausgeblendet werden muessen.

    MC-CONTEXT-001 (Codex-Closure-Review PR #652): delegiert an den
    kanonischen Vertrag ``ProjectionGate.is_hidden`` -- ``stale`` UND
    ``blocked`` (und jeder unbekannte Status). Die fruehere Abgrenzung
    "blocked sperrt nur die Live-Neuberechnung" publizierte Kennzahlen und
    Stress-Szenarien einer Allokation, die derselbe Bericht im MC-Abschnitt
    als nicht verifizierbar auswies. Konsistenz gilt jetzt in die strengere
    Richtung: ist der Anker nicht pruefbar, sind auch die persistierten
    Projektionswerte nicht publizierbar."""
    return bool(_cached_projection_gate(db, mandate).is_hidden)


def _depot_check_gate_blocked(dc: Mapping[str, Any]) -> bool:
    """True, wenn der Report-Gate (nicht die Depot-Check-Drift) den Grund
    fuer die Ausblendung liefert: ``blocked`` bzw. unbekannter Status."""
    from services.report_projection_gate import STATUS_STALE

    status = dc.get("projection_gate_status")
    return bool(status) and status != STATUS_STALE and bool(
        dc.get("projection_gate_hinweis")
    )


# MC-CONTEXT-001: typisierte Trennung der Kanaele im API-Payload. Die
# Projektionskanaele werden bei ``projections_hidden`` kanalgleich genullt;
# die IST-/Bestandskanaele bleiben sichtbar (keine Prognose, keine Sollzahl).
_PROJECTION_CHANNELS = (
    "ausgangslage.key_metrics",
    "goal_based_investing.goal_achievement_score_bps",
    "goal_based_investing.goal_achievement_score_probability",  # mcq4 (N5): Quelle der Anzeige
    "goal_based_investing.goals.probability_bps",
    "goal_based_investing.goals.probability",  # mcq4 (N5): Quelle der Anzeige
    "goal_based_investing.goals.failure_event_distribution",
    "goal_based_investing.goals.failure_cause_summary",
    "goal_based_investing.goals.goal_shortfall",  # R-00d: gespeicherter Fehlbetrag (P25)
    "goal_based_investing.plan_solvency",
    "goal_based_investing.monte_carlo_paths",
    "erkenntnisse.zielkompatibilitaet",
    "erkenntnisse.asset_allocation",
    "asset_allocation.soll",
    "risikowaehrungen.soll",
    "branchen.soll",
    "building_blocks.blocks",
    "stress_replay.scenarios",
    "performance_attribution",
    # MC-CONTEXT-001 (Codex-Closure-Review PR #663): Risikoquote der Soll-
    # Allokation in der Risikoprofil-Sektion -- gehoert zur Allokation, nicht
    # zum (ggf. neueren) Assessment.
    "risikoprofilierung.risky_fraction_bps",
)
_HISTORICAL_IST_CHANNELS = (
    "ausgangslage.wealth_summary",
    "positionen",
    "asset_allocation.ist",
)


def _projection_gate_payload(gate: Any) -> dict[str, Any]:
    payload = gate.to_payload()
    payload["hidden_channels"] = (
        list(_PROJECTION_CHANNELS) if payload["projections_hidden"] else []
    )
    payload["historical_ist_channels"] = list(_HISTORICAL_IST_CHANNELS)
    return payload


def _apply_projection_gate_to_depot_check(
    dc: dict[str, Any], gate: Any,
) -> dict[str, Any]:
    """MC-CONTEXT-001: der Report-Gate-Entscheid gilt auch fuer die aus dem
    Depot-Check abgeleiteten Soll-Sektionen (7/8/9/10/13).

    Der Depot-Check kennt nur Risikoprofil- und Input-Drift; ``blocked``
    (kein eindeutiges aktuelles Risikoprofil, Policy nicht aktuell,
    Gate-Fehler) erkennt er z.B. bei Alt-Allokationen nicht. Ist der Gate
    ausgeblendet, werden die Soll-Werte wie bei Staleness genullt -- IST-
    Werte (Bestand/Exposures) bleiben unveraendert sichtbar. Liefert eine
    Kopie; das Original-Ergebnis bleibt unangetastet."""
    if not dc or not gate.is_hidden:
        return dc
    gated = dict(dc)
    gated["projection_gate_status"] = gate.status
    gated["projection_gate_hinweis"] = gate.hint
    if dc.get("target_allocation_stale"):
        return gated
    gated["target_allocation_stale"] = True
    gated["soll_ausgeblendet"] = True
    gated["buckets"] = {
        key: {
            **info,
            "soll_bps": None, "drift_bps": None,
            "band_min_bps": None, "band_max_bps": None, "in_band": None,
        }
        for key, info in (dc.get("buckets") or {}).items()
    }
    for key in (
        "soll_country_exposure_bps", "soll_sector_exposure_bps",
        "soll_currency_exposure_bps", "country_exposure_drift_bps",
        "sector_exposure_drift_bps", "currency_exposure_drift_bps",
        "soll_equity_sector_exposure_bps",
    ):
        if key in gated:
            gated[key] = {}
    return gated


def _cached_current_ra_is_current(db: Session, mandate: Mandate) -> Any:
    """U-18: einmal pro compute() statt 4x (Sektionen 4, 7, 12, 25), gecached.

    Kontrollrunde 2026-09-20 (FIDLEG-STATE-003-Bugklasse, zweite Instanz):
    vorher gab es HIER zwei Varianten -- eine mit is_current=1+deleted_at-
    Filter (diese), und eine zweite, schwaechere `_cached_current_ra` (nur
    "juengste per created_at", KEIN Filter), die 3 der 4 Konsumenten nutzten.
    Ein soft-geloeschtes RiskAssessment (is_current=1, aber deleted_at
    gesetzt -- von der DB bewusst erlaubt, der partielle Unique-Index greift
    nur WHERE deleted_at IS NULL) konnte dadurch in Sektion 4 (Profil-Label),
    Sektion 7 (Ampel) und Sektion 25 (Performance-Attribution-Benchmark)
    faelschlich als aktuelles Profil durchgehen, obwohl Sektion 12 (die
    bereits korrekt gefilterte Variante nutzte) und der FIDLEG-Compliance-
    Audit (services/suitability_audit.py, seit demselben Bugfix-Precedent)
    das Mandat korrekt als non-current/non-compliant auswiesen -- ein intern
    widerspruechliches Dokument. Jetzt: EIN Weg, EINE Query, fuer alle 4
    Konsumenten.
    """
    from models.profiling import RiskAssessment
    def _factory():
        return (
            db.query(RiskAssessment)
            .filter(
                RiskAssessment.mandate_id == mandate.id,
                RiskAssessment.is_current == 1,
                RiskAssessment.deleted_at.is_(None),
            )
            .order_by(RiskAssessment.created_at.desc())
            .first()
        )
    return _aggregator_cache_get(db, ("current_ra_is_current", mandate.id), _factory)


def _cached_active_goals(db: Session, mandate: Mandate) -> list[Any]:
    """U-18: einmal pro compute() statt 3x (Sektionen 4, 4-Header, 11)."""
    from models.wealth import Goal
    def _factory():
        return (
            db.query(Goal)
            .filter(
                Goal.mandate_id == mandate.id,
                Goal.is_active == 1,
                Goal.is_included == 1,
            )
            .all()
        )
    return _aggregator_cache_get(db, ("active_goals", mandate.id), _factory)


def _cached_risk_capacity_plausibility(db: Session, mandate: Mandate) -> Any:
    """RISK-CAPACITY-REPORT-001: betragsfreier Auszug der Plausibilitaets-
    pruefung Risikofaehigkeit (gegen das aktuelle Risikoprofil) fuer den
    Beraterteil. Ohne aktuelles Profil sichtbar ``not_evaluable`` mit
    ``NO_CURRENT_RISK_ASSESSMENT``; der Block traegt die bewertete
    ``risk_assessment_id``. Hinweis-Layer, blockiert nie.

    Kundenkanal (``client_facing``): ``None`` -- Beraterhinweise bleiben
    intern (CIO-Entscheid PR #677, Kundensicht ruhig).

    Laeuft ueber den Call-Cache: Risikoprofil, Cashflows und Ziele kommen
    aus denselben gecachten Zeilen wie die uebrigen Sektionen (keine
    zusaetzlichen Queries, siehe test_aggregator_n1_baseline)."""
    from services.risk_capacity_plausibility_report import (
        compact_view, evaluate_for_assessment,
    )

    cache = db.info.get(_CACHE_KEY) or {}
    if cache.get("_client_facing"):
        return None

    def _factory():
        return compact_view(evaluate_for_assessment(
            db, mandate, _cached_current_ra_is_current(db, mandate),
            preloaded_rows={
                # inkl. ausgeschlossener Zeilen: die Pruefung filtert is_included
                # selbst und braucht sie fuer die Anpassungen (H-299 P3).
                "cashflows": _cached_active_cashflow_rows(db, str(mandate.client_id)),
                "goals": _cached_active_goals(db, mandate),
            },
        ))
    return _aggregator_cache_get(
        db, ("risk_capacity_plausibility", mandate.id), _factory,
    )


def _cached_active_cashflow_rows(db: Session, client_id: str) -> list[Any]:
    """Aktive Cashflow-Zeilen inkl. voruebergehend ausgeschlossener (eine
    Abfrage). H-299 P3: auch eine ausgeschlossene uebernommene Zeile ersetzt
    den automatischen Vorschlag."""
    def _factory():
        return (
            db.query(Cashflow)
            .filter(
                Cashflow.client_id == client_id,
                Cashflow.is_active == 1,
            )
            .all()
        )
    return _aggregator_cache_get(db, ("active_cashflow_rows", client_id), _factory)


def _cached_active_cashflows(db: Session, client_id: str) -> list[Any]:
    """U-18: einmal pro compute() statt 2x (Sektionen 4, 4-Header)."""
    def _factory():
        return [
            cf for cf in _cached_active_cashflow_rows(db, client_id)
            if getattr(cf, "is_included", None) == 1
        ]
    return _aggregator_cache_get(db, ("active_cashflows", client_id), _factory)


def compute_advisory_report(
    db: Session,
    mandate: Mandate,
    *,
    advisor: User | None = None,
    client_facing: bool = False,
) -> dict[str, Any]:
    """Aggregate the full 15-section advisory report payload for a mandate.

    Parameter
    ---------
    db
        Active SQLAlchemy session.
    mandate
        The mandate the report is generated for. Must be a loaded ORM
        instance with `client_id` set.
    advisor
        Optional. The advisor on record (used for cover.advisor_name).
        Falls back to "—" when None.
    client_facing
        REP-002 (Codex-Audit 2026-08-25): True nur fuer den tatsaechlichen
        Kundenportal-Konsumenten (routers/client_portal.py). Beschraenkt die
        zugrundeliegende RecommendationRun-Auswahl auf einen Final-Run, der
        an die aktuelle TargetAllocation gebunden ist (siehe
        _cached_latest_recommendation_run). Default False -- Berater-/PDF-/
        React-Pfade nutzen den Final-, sonst Draft-Run der aktuellen
        TargetAllocation (PDF-RUN-RESOLVER-001), nie einen veralteten Run.

    Returns
    -------
    dict
        Stable JSON-Schema (see `advisory_report_schema_v2` in
        docs/planning/2026-05-24-sprint-u-p21-advisory-report-backend.md).
        All values are either primitive types, lists, or dicts — directly
        JSON-serializable.
    """
    # U-18 (Roadmap-Punkt 18): Call-scoped Cache aktivieren. Ohne den
    # Cache werden TargetAllocation 7x, RecommendationRun 4x, RiskAssessment
    # 4x, Goals 3x etc. abgefragt — die Call-Helper unten greifen auf
    # db.info[_CACHE_KEY] zu und liefern jeden Eintrag nur 1x pro compute().
    # Try/Finally garantiert dass der Cache am Ende sauber abgeraeumt wird,
    # auch im Exception-Pfad.
    db.info[_CACHE_KEY] = {"_client_facing": client_facing}
    try:
        result = _compute_advisory_report_inner(db, mandate, advisor=advisor)
        if client_facing:
            # w41b3 (A1190-04): E1/E2 im Kundenportal nur mit dem neutralen
            # Kundengrund -- kein Beraterhinweis, keine technische Quellenmeldung.
            from services.backtest_stress import customer_chf_events_in

            result = customer_chf_events_in(result)
        return _apply_hidden_sections_filter(result, mandate)
    finally:
        db.info.pop(_CACHE_KEY, None)


# 2026-07-27 (HUD-Konfiguration): diese Sektionen lassen sich NIE ausblenden,
# unabhaengig von mandate.hidden_report_sections -- FIDLEG-Pflichtbestandteile
# (Disclaimer, Kostenausweis, Eignungspruefung, Beratungsprotokoll) plus
# "cover", weil dessen Felder (mandate_number/client_name/generated_at)
# auch fuer den PDF-Dokument-Titel und die Seiten-Kopf-/Fusszeile auf JEDER
# Seite verwendet werden (render_advisory_report_pdf_from_payload) -- ein
# fehlendes "cover" wuerde nicht nur die Cover-Seite treffen, sondern die
# gesamte Seiten-Chrome. Bewusster Sicherheits-Default; keine explizite
# Rueckmeldung erhalten, ob weichere Compliance-Sektionen ebenfalls gesperrt
# sein sollen -- diese Liste kann bei Bedarf spaeter gelockert werden.
PROTECTED_REPORT_SECTIONS = frozenset({
    "cover",
    "disclaimer",
    "cost_disclosure",
    "suitability_compliance",
    "suitability_summary",
    "beratungsprotokoll",
    # 2026-09-27 (PROVISORIK-WARNBANNER-JSON-001): darf niemals per
    # hidden_report_sections versteckt werden -- sonst liesse sich genau die
    # Compliance-Warnung wegkonfigurieren, die dieses Feld herstellen soll.
    "provisional_data_warning",
    # TAX-01 (Audit-Finding, 2026-10-07): analoger Schutz -- der Steuersitz-
    # Abgleichs-Hinweis darf nicht per hidden_report_sections wegkonfiguriert
    # werden koennen.
    "tax_domicile_mismatch_warning",
    # MC-CONTEXT-001: der Hinweis "Projektionen ausgeblendet" darf nicht
    # wegkonfiguriert werden.
    "projection_gate",
})


def _apply_hidden_sections_filter(payload: dict[str, Any], mandate: Mandate) -> dict[str, Any]:
    """2026-07-27 (HUD-Konfiguration): entfernt die in
    mandate.hidden_report_sections gelisteten Top-Level-Sektionen aus dem
    Aggregator-Payload. NULL/leer/kaputtes JSON -> Payload unveraendert
    (Backwards-Compat, betrifft alle Bestandsmandate ohne diese Konfiguration
    nicht -- Default ist "alles sichtbar", exakt wie bisher). Sektionen in
    PROTECTED_REPORT_SECTIONS werden NIE entfernt, selbst wenn explizit
    gelistet -- gilt fuer JEDEN Konsumenten dieses Payloads (PDF, JSON-API,
    Frontend), nicht nur den PDF-Renderer."""
    raw = getattr(mandate, "hidden_report_sections", None)
    if not raw:
        return payload
    try:
        hidden = json.loads(raw)
    except (TypeError, ValueError):
        return payload
    if not isinstance(hidden, list) or not hidden:
        return payload
    # L2c (H-192): der Sperrgrund veraenderter versiegelter Freitexte steht nur
    # bei einem Befund im Payload und ist nie ausblendbar.
    hidden_keys = {str(key) for key in hidden} - PROTECTED_REPORT_SECTIONS - {PROTOCOL_TEXT_FAILURES_KEY}
    if not hidden_keys:
        return payload
    return {key: value for key, value in payload.items() if key not in hidden_keys}


def _compute_advisory_report_inner(
    db: Session,
    mandate: Mandate,
    *,
    advisor: User | None = None,
) -> dict[str, Any]:
    """Innere Implementierung — Cache-Lifecycle wird vom Wrapper gemanagt."""
    client = _load_client_or_raise(db, mandate)
    generated_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    # Depot-Check einmal berechnen, an mehrere Sektionen weiterreichen
    # (Erkenntnisse-Ampel, Asset Allocation, Währungen, Branchen).
    from services.depot_check import compute_depot_check
    # H-314 W4-1: aktuelle Soll-Allokation aus dem call-scoped Cache (die
    # Tageskurse der Franken-Ereignisse kosten eine Abfrage, die TA keine zweite).
    dc = compute_depot_check(db, mandate, current_ta=_cached_current_ta(db, mandate)) or {}
    # MC-CONTEXT-001: Projektionssektionen (4/7/11/17) urteilen ueber
    # _cached_projection_gate mit GENAU diesem Depot-Check-Ergebnis.
    _call_cache = db.info.get(_CACHE_KEY)
    if _call_cache is not None:
        _call_cache["_depot_check"] = dc
    # MC-CONTEXT-001 (Codex-Closure-Review PR #652): EIN Gate-Entscheid fuer
    # alle Projektionskanaele -- auch die Soll-Sektionen 7-10/13 folgen ihm.
    projection_gate = _cached_projection_gate(db, mandate)
    dc = _apply_projection_gate_to_depot_check(dc, projection_gate)
    # PROVISORIK-WARNBANNER-JSON-001 (Kontrollrunde 2026-09-27): dieselbe
    # Provisorik-Gate-Logik, die im PDF-Export laengst ein sichtbares
    # "PROVISORISCH -- NICHT IC-FREIGEGEBEN"-Banner erzeugt, war im
    # JSON-Aggregator (und damit auch im Kundenportal, das
    # compute_advisory_report() 1:1 weiterreicht) nicht verdrahtet -- ein
    # Kunde mit einem Nicht-CH-Mandat und noch nicht IC-freigegebenen
    # Kapitalmarktannahmen sah in seinem eigenen Portal WENIGER Warnung als
    # der Berater im PDF. Fuer CH (jurisdiction None/"CH") liefert der
    # Resolver GARANTIERT None ohne jeden DB-Zugriff (Constraint 1).
    from services.pdf.provisional_notice import resolve_pdf_provisional_notice
    provisional_data_warning = resolve_pdf_provisional_notice(db, mandate)
    # KN4-B / EXT-01: dieselbe Definition und Bestandsquelle wie der Depotcheck.
    ist_basiert_auf_soll = (
        bool(dc.get("ist_teilweise_abgeleitet") or dc.get("ist_basiert_auf_soll")
             # H-306 AUD-DC-09: nicht bewertbarer Titel -> kein IST (wie abgeleitet ausgeblendet)
             or dc.get("ist_bewertung_status") == "unvollstaendig")
        if "ist_teilweise_abgeleitet" in dc else _current_amounts_missing_for_latest_run(db, mandate)
    )
    # H-306 AUD-DC-01: Branchen aus derselben Bewertung wie der Depotcheck
    # (Fremdaktien inklusive, IST nie aus Zielbetraegen); Altpfad nur ohne Feld.
    equity_sector_context = ({
        "ist": dc.get("equity_sector_exposure_bps") or {},
        "soll": dc.get("soll_equity_sector_exposure_bps") or {},
        "anteil_aktien_bps": int(dc.get("equity_share_bps") or 0),
        # C-H333-09: ungerundete Abdeckung der Aktiensektoren (Schwelle 80 %)
        "zuordnung": (dc.get("exposure_zuordnung") or {}).get("equity_sector"),
    } if "equity_sector_exposure_bps" in dc else _build_equity_sector_context(db, mandate))
    # Sprint U-P28 PR B: Berater-Overrides werden EINMAL geladen und an die
    # vier betroffenen Sektion-Builder weitergegeben. Leere/fehlende Felder
    # fallen automatisch auf den Auto-Default-Text der jeweiligen Sektion
    # zurück (Default-Disziplin, siehe `_override_or_default`).
    notes = _load_report_notes(db, mandate)

    payload = {
        "schema_version": 2,
        "mandate_id": str(getattr(mandate, "id", "") or ""),
        "generated_at": generated_at,
        # Bugfix 2026-08-07 (CEO/CFO/CIO-Audit): immer verfuegbares Top-Level-
        # Feld (unabhaengig von ausgeblendeten Sektionen wie "ausgangslage"),
        # damit die PDF-Rendering-Schicht Betraege korrekt beschriften kann
        # statt hartcodiert "CHF" zu zeigen.
        "mandate_currency": str(getattr(mandate, "base_currency", "") or "CHF").upper().strip() or "CHF",
        # Bugfix 2026-09-27 (PROVISORIK-WARNBANNER-JSON-001): wie
        # mandate_currency ein immer verfuegbares Top-Level-Feld, NIE ueber
        # hidden_report_sections ausblendbar (siehe PROTECTED_REPORT_SECTIONS)
        # -- None fuer CH bzw. bereits IC-freigegebene Nicht-CH-CMA, sonst
        # {jurisdiction, cma_status, message}.
        "provisional_data_warning": provisional_data_warning,
        # TAX-01 (Audit-Finding, 2026-10-07): wie provisional_data_warning ein
        # immer verfuegbares, nicht-blockierendes Top-Level-Feld (NIE ueber
        # hidden_report_sections ausblendbar, siehe PROTECTED_REPORT_SECTIONS)
        # -- None wenn kein Abgleichs-Mismatch bzw. tax_jurisdiction NULL
        # (steuer-naiv), sonst ein Hinweistext.
        "tax_domicile_mismatch_warning": _build_tax_domicile_mismatch_warning(client, mandate),
        # MC-CONTEXT-001 (Codex-Closure-Review PR #652): der EINE Gate-
        # Entscheid maschinenlesbar (status/reason_code/projections_hidden/
        # hinweis). Nie ausblendbar (PROTECTED_REPORT_SECTIONS).
        "projection_gate": _projection_gate_payload(projection_gate),
        # --- Sektion 1
        "cover": _build_cover(mandate, client, advisor, generated_at),
        # --- Sektion 2
        "disclaimer": _build_disclaimer(),
        # --- Sektion 3
        "inhaltsverzeichnis": _build_inhaltsverzeichnis(),
        # --- Sektion 4
        "ausgangslage": _build_ausgangslage(db, mandate, client),
        # --- Sektion 5
        "positionen": _build_positionen(db, mandate),
        # --- Sektion 6
        "pruefpunkte": _build_pruefpunkte(),
        # --- Sektion 7
        "erkenntnisse": _build_erkenntnisse(db, mandate, dc=dc),
        # --- Sektion 8
        "asset_allocation": _build_asset_allocation(
            dc, notes=notes, ist_basiert_auf_soll=ist_basiert_auf_soll
        ),
        # --- Sektion 9
        "risikowaehrungen": _build_risikowaehrungen(
            dc, notes=notes, ist_basiert_auf_soll=ist_basiert_auf_soll
        ),
        # --- Sektion 10
        "branchen": _build_branchen(
            dc,
            notes=notes,
            equity_sector_context=equity_sector_context,
            ist_basiert_auf_soll=ist_basiert_auf_soll,
        ),
        # --- Sektion 11
        "goal_based_investing": _build_goal_based_investing(db, mandate),
        # --- Sektion 12
        "risikoprofilierung": _build_risikoprofilierung(db, mandate),
        # --- Sektion 13
        "building_blocks": _build_building_blocks(db, mandate, dc=dc),
        # --- Sektion 14
        "statement_pm": _build_statement_pm(),
        # --- Sektion 15
        "weiteres_vorgehen": _build_weiteres_vorgehen(notes=notes),
        # --- Sektion 16 (additiv, U-FINMA-2.2)
        "beratungsprotokoll": _build_beratungsprotokoll(db, mandate),
        # --- Sektion 17 (additiv, U-70)
        "stress_replay": _build_stress_replay(db, mandate, dc=dc),
        # --- Sektion 18 (additiv, U-68): FIDLEG Art. 9/26 Interessenkonflikte
        "conflict_disclosures": _build_conflict_disclosures(db, mandate),
        # --- Kostenausweis Ex-ante (FIDLEG Art. 8/9): bisher nur im PDF-Renderer
        # (self-populate). Jetzt auch im Aggregator-Payload, damit ALLE Konsumenten
        # (React-Reporting, API) den Kostenausweis konsistent erhalten.
        "cost_disclosure": _build_cost_disclosure_section(db, mandate, turnover_basis=dc.get("umschlagsbasis")),
        # --- Sektion 19 (additiv, U-66): FIDLEG-Suitability-Compliance-Audit
        "suitability_compliance": _build_suitability_compliance(db, mandate),
        # --- Sektion 20 (additiv, U-73+U-74): Engine-Modell-Audit
        "methodology_models": _build_methodology_models(db),
        # --- Sektion 21 (additiv, U-69): Recommendation-Methodology-Audit
        "recommendation_methodology": _build_recommendation_methodology(db, mandate),
        # --- Sektion 22 (additiv, U-22): Mandate-Lock-Status
        "mandate_lock_status": _build_mandate_lock_status(db, mandate),
        # --- Sektion 23 (additiv, U-21): Liquidity-Cascade Stage-3 Warning
        "liquidity_cascade": _build_liquidity_cascade(db, mandate),
        # --- Sektion 28 (additiv, Roadmap #61): Reserve-Erklaerbarkeit
        "reserve_explainability": _build_reserve_explainability(db, mandate),
        # --- Sektion 24 (additiv, U-94): Optimizer-Run-History
        "optimizer_run_history": _build_optimizer_run_history(db, mandate),
        # --- Sektion 25 (additiv, U-97): Performance-Attribution (Brinson)
        "performance_attribution": _build_performance_attribution(db, mandate),
        # --- Sprint C2 (2026-06-08): Engine-Configuration
        "engine_configuration": _build_engine_configuration(db, mandate),
        # --- Sektion 26 (additiv, U-71): Policy-A/B-Backtest
        "ab_backtest": _build_ab_backtest(db, mandate),
        # --- Sektion 27 (additiv, U-FINMA-3, re-architektiert 2026-06-09):
        # SuitabilityCheck-Summary fuer Berater-Sicht (vs. suitability_compliance
        # in Sektion 19, das eine Aggregat-Statistik aller AdvisoryLogs ist).
        "suitability_summary": _build_suitability_summary(db, mandate),
    }
    # MC-CONTEXT-001 (Codex-Closure-Review PR #663): zentrale Publikations-
    # grenze nach dem Aggregator -- skalare Projektionsfelder sind bei
    # ausgeblendetem Gate None, auch wenn ein Builder den Guard vergisst.
    _bind_key_metric_plan_solvency(payload)
    _bind_strategy_objective(payload, _cached_current_ta(db, mandate))
    failures = _protocol_text_failures(notes, payload.get("conflict_disclosures"))
    if failures:
        payload[PROTOCOL_TEXT_FAILURES_KEY] = failures
    from services.report_projection_redaction import redact_projection_channels
    return redact_projection_channels(payload, projection_gate)


def objective_customer_label(mode: str | None) -> str | None:
    """H-331 N5: Kundenetikett der Zielfunktion (eine Quelle:
    config.OBJECTIVE_CUSTOMER_LABELS); unbekannt -> None."""
    return OBJECTIVE_CUSTOMER_LABELS.get(mode) if isinstance(mode, str) else None


def strategy_objective_text(allocation: Any) -> str | None:
    """H-318c P1-5: Kundentext zur Zielfunktion der aktuellen Empfehlung.

    Quelle: der gespeicherte Nachweis der Empfehlung (Modellbasis
    ``objective.mode``) und ihre Begruendung (Rueckfall-Satz des Solvers,
    ``solver._variant_default_guard``). Nichts aus der heutigen Umgebung."""
    if allocation is None:
        return None
    try:
        constraints = json.loads(getattr(allocation, "effective_constraints_json", None) or "{}")
        reasoning = json.loads(getattr(allocation, "optimizer_reasoning_json", None) or "[]")
    except (TypeError, ValueError):
        return None
    basis = constraints.get("optimization_model_basis") if isinstance(constraints, dict) else None
    objective = basis.get("objective") if isinstance(basis, dict) else None
    mode = objective.get("mode") if isinstance(objective, dict) else None
    return objective_customer_text(mode, fallback=reasoning_reports_variant_fallback(reasoning))


def _bind_strategy_objective(payload: dict[str, Any], allocation: Any) -> None:
    """Sektion 8 nennt die Zielfunktion; bei veralteter Soll-Allokation nicht
    (die Zielzahlen sind dann ausgeblendet)."""
    aa = payload.get("asset_allocation")
    if isinstance(aa, dict):
        aa["strategy_objective_text"] = (
            None if aa.get("soll_ausgeblendet") else strategy_objective_text(allocation)
        )


def _goal_target_value_rappen(meta: Any) -> int:
    """Zielwert eines Ziels im Bericht. zielwk: beim Zahlungsstrom der
    Jahresbetrag (wie App-Zielanalyse und Textvertrag «der Zielwert ist dort der
    Jahresbetrag», goal_metric_contract) -- vorher der Betrag JE ZAHLUNG (bei
    monatlich CHF 6'000 statt 72'000) neben dem Fehlbetrag als Summe aller
    fehlenden Zahlungen."""
    amount = _safe_int(getattr(meta, "target_amount_rappen", 0))
    if amount and _is_recurring_outflow_goal(meta):
        return annual_amount_rappen(amount, getattr(meta, "frequency", None))
    return _safe_int(amount or getattr(meta, "target_wealth_rappen", 0))


def _goal_value_fields(meta: Any, entry: Any) -> dict[str, Any]:
    """Offen-P2-1 (CIO 31.12.): Zielwert in heutiger Kaufkraft und bei
    Faelligkeit aus dem gespeicherten Snapshot der Soll-Allokation (dieselbe
    Quelle wie App und Anlagestrategie-PDF); den Text bildet
    ``core.customer_terms.goal_value_display``. Nur wenn der gespeicherte Erfassungswert noch dem
    heutigen Ziel entspricht (real: heutige Kaufkraft, nominal: Betrag bei
    Faelligkeit); sonst beide None (Anzeige wie bisher)."""
    today = entry.get("target_today_rappen") if isinstance(entry, Mapping) else None
    due = entry.get("target_due_rappen") if isinstance(entry, Mapping) else None
    entered = today if _goal_value_mode(meta) == "real" else due
    if meta is None or entered is None or entered != _goal_target_value_rappen(meta):
        today = due = None
    span = entry.get("payment_span_years") if isinstance(entry, Mapping) else None
    return {
        "payment_span_years": span,  # P3-3: Zeitmarke eines Zahlungsstroms
        "target_today_rappen": today,
        "target_due_rappen": due,
    }


def _bind_goal_value_display(row: dict[str, Any], mandate: Any) -> None:
    """zielwk2 (CIO 3/4/8): Zielwert-Text aus ``core.customer_terms.goal_value_display``
    (derselbe wie App, Reporting und Anlagestrategie)."""
    amount, percent = goal_value_formatters(str(getattr(mandate, "base_currency", None) or "CHF"))
    row.update(goal_value_display(row, amount=amount, percent=percent, return_bps=row.get("target_return_bps")))


def _bind_span_marks(goals: list[dict[str, Any]], paths: dict[str, Any]) -> dict[str, Any]:
    """zielwk2 (CIO 7): Lage jedes Ziels im Faecher vom Server -- Spalte des
    Markers (``fan_t_index``) und beim Zahlungsstrom die Zeitmarke
    (``payment_span_mark``) aus ``core.goal_fan_marks`` (dieselbe Regel wie
    das Bericht-PDF). Die Reporting-App liest beides statt einer eigenen
    Formel. Gibt ``paths`` unveraendert zurueck."""
    marks = fan_marks(goals, (paths or {}).get("time_axis") if isinstance(paths, dict) else None)
    for goal in goals:
        goal.update(marks.get(str(goal.get("goal_id") or ""), {"fan_t_index": None, "payment_span_mark": None}))
    return paths


def _goal_target_return_bps(meta: Any) -> int | None:
    """Zielrendite eines Renditeziels in bps (nur ohne Betrag), sonst None."""
    if meta is None or _safe_int(getattr(meta, "target_amount_rappen", 0) or getattr(meta, "target_wealth_rappen", 0)):
        return None
    value = getattr(meta, "target_return_bps", None)
    return int(value) if isinstance(value, int) and not isinstance(value, bool) else None


def _bind_key_metric_plan_solvency(payload: dict[str, Any]) -> None:
    """H-318c P1-4: die Kennzahlen (Sektion 4) zeigen neben der gewichteten
    Erfolgswahrscheinlichkeit je Ziel gleichrangig die Plan-Solvenz -- derselbe
    Wert wie Sektion 11 (keine zweite Herleitung). Der gewichtete Mittelwert
    erscheint nie allein als Gesamterfolg."""
    metrics = (payload.get("ausgangslage") or {}).get("key_metrics")
    if not isinstance(metrics, dict):
        return
    plan = (payload.get("goal_based_investing") or {}).get("plan_solvency")
    metrics["plan_solvency_bps"] = plan.get("probability_bps") if isinstance(plan, dict) else None
    metrics["plan_solvency_probability"] = plan.get("probability") if isinstance(plan, dict) else None  # mcq4 (N5)


# ---------------------------------------------------------------------------
# Section helpers
# ---------------------------------------------------------------------------

def _load_client_or_raise(db: Session, mandate: Mandate) -> Client:
    client_id = getattr(mandate, "client_id", None)
    if not client_id:
        raise ValueError(f"Mandat {getattr(mandate, 'id', '?')!r} ohne client_id.")
    client = db.query(Client).filter(Client.id == client_id).first()
    if client is None:
        raise ValueError(f"Client {client_id!r} für Mandat nicht gefunden.")
    return client


# ---------------------------------------------------------------------------
# Sprint U-P28 PR B — Berater-Overrides für die 4 betroffenen Sektionen.
# ---------------------------------------------------------------------------

def _load_report_notes(db: Session, mandate: Mandate) -> Any | None:
    """Lädt die `MandateReportNotes`-Zeile für ein Mandat, oder None.

    Lazy-Import, damit der Aggregator auch in Test-Szenarien funktioniert,
    in denen die Tabelle nicht angelegt wurde. Das ist konsistent zu den
    anderen Sektion-Buildern, die ihre Modelle ebenfalls lazy importieren.
    """
    # L2c (H-192): geoeffnete Sicht der versiegelten, versionierten Notizen
    # (gleiche Attributnamen wie die Kopfzeile). ``veraendert`` liefert leere
    # Felder (Standardtexte) und sperrt die Kundenkanaele.
    try:
        return report_notes_view(db, str(mandate.id), client_id=getattr(mandate, "client_id", None),
                                 with_history=False)
    except Exception:  # noqa: BLE001 — robust gegen Schema-Mismatch in alten DBs
        return None


def _override_or_default(value: Any, default: str) -> str:
    """Wenn `value` (Berater-Override) gesetzt und nicht leer ist → nutzen.

    Sonst Auto-Default (Status-Quo-Verhalten vor U-P28). Leerzeichen-only
    gilt als „nicht gepflegt" und triggert ebenfalls den Default.
    """
    if value is None:
        return default
    text = str(value).strip()
    if not text:
        return default
    return str(value)


def _parse_notes_json_list(raw: Any) -> list[str]:
    """Defensiv: kaputtes JSON in der DB → leere Liste, kein Crash.

    Identisches Verhalten wie `routers.allocation._parse_json_list`, hier
    lokal um zirkuläre Imports zu vermeiden.
    """
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if not isinstance(parsed, list):
        return []
    return [str(item) for item in parsed if item is not None]


def _latest_recommendation_positions(db: Session, mandate: Mandate) -> list[Any]:
    # U-18: Cache-aware; vorher 3 separate Aufrufe, jetzt 1 Lookup.
    return _cached_latest_rec_positions(db, mandate)


def _latest_recommendation_positions_with_products(
    db: Session,
    mandate: Mandate,
) -> list[tuple[Any, Any]]:
    # U-18: Beide Sub-Queries (rec_positions + Products) sind cached.
    rec_positions = _cached_latest_rec_positions(db, mandate)
    if not rec_positions:
        return []
    products_by_id = _cached_rec_products_by_id(db, mandate)
    return [
        (pos, products_by_id[pos.product_id])
        for pos in rec_positions
        if pos.product_id in products_by_id
    ]


def _current_or_target_amount_rappen(rec_pos: Any) -> int:
    current_amount = _safe_int(getattr(rec_pos, "current_amount_rappen", 0))
    if current_amount > 0:
        return current_amount
    return _safe_int(getattr(rec_pos, "target_amount_rappen", 0))


def _current_amounts_missing_for_latest_run(db: Session, mandate: Mandate) -> bool:
    """True, wenn das IST (teilweise) aus Zielbetraegen stammt -- KN4-B /
    N-917R3-04: dieselbe Definition wie der Depotcheck
    (services.depot_check.ist_partially_derived)."""
    return ist_partially_derived(_latest_recommendation_positions(db, mandate))


def _build_equity_sector_context(db: Session, mandate: Mandate) -> dict[str, Any]:
    """Sector distribution normalized within the equity sleeve only."""
    from services.product_exposures import aggregate_exposures, sector_exposure_for_product

    rows = _latest_recommendation_positions_with_products(db, mandate)
    total_amount = 0
    equity_amount = 0
    equity_rows: list[tuple[Any, Any, int]] = []
    for rec_pos, product in rows:
        amount = _current_or_target_amount_rappen(rec_pos)
        if amount <= 0:
            continue
        total_amount += amount
        if _bucket_key_from_asset_class(str(getattr(product, "asset_class", "") or "")) != "equities":
            continue
        equity_amount += amount
        equity_rows.append((rec_pos, product, amount))

    if total_amount <= 0 or equity_amount <= 0:
        return {
            "ist": {},
            "soll": {},
            "anteil_aktien_bps": 0,
        }

    sector_inputs: dict[str, dict[str, int]] = {}
    ist_weights: dict[str, int] = {}
    soll_weights: dict[str, int] = {}
    target_equity_amount = sum(
        _safe_int(getattr(rec_pos, "target_amount_rappen", 0))
        for rec_pos, _product, _amount in equity_rows
    )

    for rec_pos, product, amount in equity_rows:
        row_id = str(getattr(rec_pos, "id", "") or "")
        sector_inputs[row_id] = sector_exposure_for_product(
            getattr(product, "sector_exposure_json", None),
            getattr(product, "sub_asset_class", None),
        )
        ist_weights[row_id] = int(round(amount / equity_amount * 10000))
        target_amount = _safe_int(getattr(rec_pos, "target_amount_rappen", 0))
        if target_equity_amount > 0 and target_amount > 0:
            soll_weights[row_id] = int(round(target_amount / target_equity_amount * 10000))

    return {
        # C-H333-09: Abdeckung aus den Betraegen, nicht aus den gerundeten Gewichten
        "zuordnung": exposure_assignment(
            {str(getattr(rec_pos, "id", "") or ""): amount for rec_pos, _product, amount in equity_rows},
            sector_inputs),
        "ist": aggregate_exposures(ist_weights, sector_inputs) if ist_weights else {},
        "soll": aggregate_exposures(soll_weights, sector_inputs) if soll_weights else {},
        "anteil_aktien_bps": int(round(equity_amount / total_amount * 10000)),
    }


def _build_cover(
    mandate: Mandate,
    client: Client,
    advisor: User | None,
    generated_at: str,
) -> dict[str, Any]:
    """Sektion 1 — Cover. Minimalistisch, keine Marketing-Elemente."""
    client_name = " ".join(
        part for part in (
            str(getattr(client, "first_name", "") or "").strip(),
            str(getattr(client, "last_name", "") or "").strip(),
        ) if part
    ) or "—"
    return {
        "title": "Strategische Portfolioanalyse",
        "subtitle": "Persönlicher Beratungsbericht",
        "client_name": client_name,
        "mandate_number": str(getattr(mandate, "mandate_number", "") or ""),
        "report_date": generated_at[:10],  # YYYY-MM-DD
        "advisor_name": (
            str(getattr(advisor, "full_name", "") or "").strip() or "—"
        ),
    }


def _build_inhaltsverzeichnis() -> dict[str, Any]:
    """Inhaltsverzeichnis entlang der aktuellen PDF-Render-Reihenfolge.
    U-13 (2026-06-02) + Aggregator-Sprint #163 + Bug-#7 Contract-Signoff.
    Wird via TocCollector mit echten Seitenzahlen versorgt."""
    return {
        "kapitel": [
            {"nr": 1, "title": "Rechtliche Hinweise"},
            {"nr": 2, "title": "Inhaltsverzeichnis"},
            {"nr": 3, "title": "Ausgangslage"},
            {"nr": 4, "title": "Übersicht Ihrer Positionen"},
            {"nr": 5, "title": "Was wir im Depotcheck prüfen"},
            {"nr": 6, "title": "Erkenntnisse aus dem Depotcheck"},
            {"nr": 7, "title": "Asset Allocation"},
            {"nr": 8, "title": "Risikowährungen"},
            {"nr": 9, "title": "Diversifikation Branchen"},
            {"nr": 10, "title": "Zielbasierte Optimierung"},
            {"nr": 11, "title": "Risikoprofilierung"},
            {"nr": 12, "title": "Building Blocks / iSAA"},
            {"nr": 13, "title": "Statement aus dem Portfoliomanagement"},
            {"nr": 14, "title": "Weiteres Vorgehen"},
            {"nr": 15, "title": "Beratungsprotokoll"},
            {"nr": 16, "title": "Historische Stress-Szenarien"},
            # H-292 D8: Vergleich auf Erwartungswerten, keine Historie -> kein «Backtest».
            {"nr": 17, "title": "Szenariovergleich (Erwartungswerte)"},
            {"nr": 18, "title": "Ex-ante Kostenausweis"},
            {"nr": 19, "title": "Compliance-Audit"},
            {"nr": 20, "title": "Unterschrift"},
        ],
    }


def _build_ausgangslage(
    db: Session,
    mandate: Mandate,
    client: Client,
) -> dict[str, Any]:
    """Sektion 4 — Ausgangslage. Kundeninformation links, Vermögen rechts,
    Key Metrics unten. Daten kommen aus dem Mandat selbst plus aus den
    bestehenden Aggregations-Helpern (portfolio_engine, depot_check).

    Sprint U-P30: 4 Felder werden jetzt aus existierenden Quell-Daten
    abgeleitet, statt aus nicht-persistierten Mandate-Attributen zu lesen
    (siehe _derive_age / _derive_investment_horizon / _derive_primary_goal_label
    / _derive_liquidity_need).
    """
    # Linke Spalte: Kundeninformation
    # zb31 / ADR-1b: Alter und Anlagehorizont am GESPEICHERTEN Stichtag der
    # aktuellen Soll-Allokation -- wie Prognose und Zielspalten (Sektion
    # Monte Carlo). Vorher Wanduhr: ein Reprint nach dem Jahreswechsel zeigte
    # einen um ein Jahr kuerzeren Horizont als die Prognose desselben Laufs.
    stored = parse_valuation_date(getattr(_cached_current_ta(db, mandate), "valuation_date", None))
    with bound_valuation_date(stored) if stored is not None else nullcontext():
        alter = _derive_age(client)
        anlagehorizont_jahre = _derive_investment_horizon(mandate, client, db)
    client_info = {
        "alter": alter,
        "anlagehorizont_jahre": anlagehorizont_jahre,
        "risikoprofil": str(getattr(mandate, "risk_profile_label", "") or "")
            or _resolve_risk_profile_from_assessment(db, mandate),
        "anlageziel": _derive_primary_goal_label(db, mandate),
        # CCX-P3-FX: zeilenweise in die Mandatswaehrung konvertiert; bei
        # fehlendem/abgelaufenem Kurs None + Blocker (nie Rohsumme).
        "liquiditaetsbedarf_rappen": _derive_liquidity_need(db, mandate),
        "liquiditaetsbedarf_currency": _liquidity_need_currency(db, mandate),
        "steuerdomizil": str(getattr(client, "country_of_residence", "") or "CH"),
        "referenzwaehrung": str(getattr(mandate, "base_currency", "") or "CHF"),
    }
    # Rechte Spalte: Zusammenfassung des Vermögens. Lazy-Imports vermeiden
    # zirkuläre Abhängigkeiten zum portfolio_engine (das wiederum advisory_report
    # nie konsumiert).
    wealth_summary = _build_wealth_summary(db, mandate, client)
    # Unten: Key Metrics — aus dem aktuellen TargetAllocation-Stand.
    key_metrics = _build_key_metrics(db, mandate)
    return {
        "client_info": client_info,
        "wealth_summary": wealth_summary,
        "key_metrics": key_metrics,
    }


def _build_tax_domicile_mismatch_warning(client: Client, mandate: Mandate) -> str | None:
    """TAX-01 (Audit-Finding, 2026-10-07): advisory-only Abgleich zwischen
    Client.country_of_residence (im Report als "Steuerdomizil" angezeigt,
    siehe _build_ausgangslage) und Mandate.tax_jurisdiction (vom
    steuer-bewussten Monte-Carlo-/Cashflow-Pfad unabhaengig genutzt, siehe
    services/tax/registry.py + services.wealth_cashflows.derive_tax_cashflow).
    Bisher existierte KEIN Abgleich: zieht ein Kunde um, aktualisiert sich
    das im Report angezeigte Steuerdomizil sofort, waehrend die
    Projektions-Engine die alte tax_jurisdiction unveraendert weiterverwendet,
    bis ein Berater sie manuell nachzieht.

    Rein informativ/nicht-blockierend -- tax_jurisdiction bleibt bewusst
    advisor-gesteuert und wird hier NIE automatisch angepasst. NULL/leere
    tax_jurisdiction bedeutet "steuer-naiv" (Backwards-Compat) -- der Check
    wird dann uebersprungen (kein Mismatch moeglich/sinnvoll).
    tax_jurisdiction kann kantonal sein (z.B. "CH-ZH") -- es wird nur der
    Laender-Praefix (Teil vor dem ersten "-") verglichen.
    """
    residence = str(getattr(client, "country_of_residence", "") or "").strip().upper()
    jurisdiction_raw = str(getattr(mandate, "tax_jurisdiction", "") or "").strip().upper()
    if not residence or not jurisdiction_raw:
        return None
    jurisdiction_country = jurisdiction_raw.split("-", 1)[0]
    if not jurisdiction_country or jurisdiction_country == residence:
        return None
    return (
        f"Steuersitz-Hinweis: Client-Wohnsitz ({residence}) weicht vom "
        f"hinterlegten Steuerjurisdiktions-Code des Mandats ({jurisdiction_raw}) "
        "ab -- bitte prüfen."
    )


def _build_wealth_summary(
    db: Session,
    mandate: Mandate,
    client: Client,
) -> dict[str, Any]:
    """Aggregiert WealthPositions des Kunden in die Berichts-Kategorien.

    Kategorien gemäss Spec §3:
    - gesamtvermoegen_rappen (Nettovermögen: alle Aktiven minus Verbindlichkeiten)
    - beratungsvermoegen_rappen (assignment="Beratungsvermögen")
    - immobilien_rappen (position_type contains "Immobilie")
    - vorsorge_rappen (position_type contains "Vorsorge"/"Pensionskasse"/"3a")
    - kredite_rappen (Summe der Verbindlichkeits-Positionen, immer >= 0)
    Plus Listen für cashflows und ziele (Goals).

    LIABILITY-PUBLICATION-001 (Audit 2026-09-14): `current_value_rappen` ist
    fuer JEDE Position nichtnegativ (Vorzeichen laeuft ueber `assignment`,
    siehe schemas/wealth.py). Die Richtung einer Position (Aktivum vs.
    Verbindlichkeit) muss deshalb ueber die kanonische Assignment-Klassifikation
    (`is_liability_assignment`) bestimmt werden, nicht ueber Positionstyp-
    Stichworte kombiniert mit einem (fuer Verbindlichkeiten nie erfuellbaren)
    Betragsvorzeichen-Check. Eine gueltige Hypothek wurde sonst zugleich als
    positives Vermoegen addiert und nie als Kredit ausgewiesen.

    U-18: cashflows + goals kommen aus dem call-scoped Cache. WealthPosition
    bleibt direkter Query (wird nur in dieser einen Sektion gebraucht).

    TOTAL-WEALTH-LIABILITY-001 (Snapshot-Paritaet): alle Betraege werden wie
    in der Engine (`_convert_position_amount_to_target_currency`, Quelle
    `FXRateSource.from_db`) in die Mandats-Basiswaehrung umgerechnet. Vorher
    summierte dieser Block rohe `current_value_rappen` und zeigte z.B. einen
    USD-Kredit 1:1 als CHF -- Bericht und Gesamtvermoegens-Snapshot
    (`total_allocation.total_base_rappen`) wichen voneinander ab.
    """
    from models.wealth import WealthPosition
    from services.wealth_position_semantics import is_liability_assignment

    target_currency = str(getattr(mandate, "base_currency", "CHF") or "CHF").upper()
    wp_rows = _cached_active_positions(db, str(client.id))
    # CCX-P3-FX: eine gebundene, strikte FX-Basis (kein Ersatzkurs); jede
    # Zeile wird vor der Addition konvertiert. Fehlt/veraltet ein Kurs, gibt
    # es keine Summe (None + Blocker), nie eine Rohsumme oder einen Default.
    basis = _cached_report_fx_basis(db, mandate)
    fx_status: dict[str, Any] | None = None
    converted_rows: list[tuple[Any, int]] = []
    for wp in wp_rows:
        try:
            line = basis.convert(_safe_int(getattr(wp, "current_value_rappen", 0)), getattr(wp, "currency", None))
        except FxBasisError as exc:
            fx_status = _fx_block_status(exc, basis)
            break
        converted_rows.append((wp, line.converted_amount_minor))
    gesamtvermoegen = 0
    beratungsvermoegen = 0
    immobilien = 0
    vorsorge = 0
    kredite = 0
    for wp, converted in ([] if fx_status else converted_rows):
        amount = max(0, _safe_int(converted))
        assignment = str(getattr(wp, "assignment", "") or "").strip()
        position_type = str(getattr(wp, "position_type", "") or "").strip().lower()
        if is_liability_assignment(assignment):
            kredite += amount
            gesamtvermoegen -= amount
            continue
        gesamtvermoegen += amount
        if assignment == "Beratungsvermögen":
            beratungsvermoegen += amount
        if "immobilie" in position_type:
            immobilien += amount
        if any(key in position_type for key in ("vorsorge", "pensionskasse", "3a", "saeule")):
            vorsorge += amount

    cashflow_rows = _cached_active_cashflows(db, str(client.id))
    cashflows = [
        {
            "label": str(getattr(cf, "label", "") or ""),
            "type": str(getattr(cf, "cashflow_type", "") or ""),
            "amount_rappen": _safe_int(getattr(cf, "amount_rappen", 0)),
            # G7-Grundregel: Originalbetrag in seiner tatsaechlichen Waehrung.
            "currency": str(getattr(cf, "currency", "") or "").upper().strip() or None,
            "frequency": str(getattr(cf, "frequency", "") or ""),
        }
        for cf in cashflow_rows
    ]

    goal_rows = _cached_active_goals(db, mandate)
    ziele = [
        {
            "label": str(getattr(g, "label", "") or ""),
            "goal_type": str(getattr(g, "goal_type", "") or ""),
            "target_amount_rappen": _safe_int(getattr(g, "target_amount_rappen", 0)),
            "target_date": str(getattr(g, "target_date", "") or ""),
            "hardness": str(getattr(g, "hardness", "") or ""),
        }
        for g in goal_rows
    ]

    blocked = fx_status is not None
    return {
        "gesamtvermoegen_rappen": None if blocked else gesamtvermoegen,
        "beratungsvermoegen_rappen": None if blocked else beratungsvermoegen,
        "immobilien_rappen": None if blocked else immobilien,
        "vorsorge_rappen": None if blocked else vorsorge,
        "kredite_rappen": None if blocked else kredite,
        # CCX-P3-FX: Betrag, Waehrung, FX-Basis und Bewertungsstichtag stets
        # gemeinsam; Browser und PDF rechnen nicht nach.
        "amount_currency": None if blocked else target_currency,
        "fx_basis_hash": basis.fx_basis_hash,
        "valuation_as_of": basis.as_of,
        "fx_status": fx_status,
        "cashflows": cashflows,
        "ziele": ziele,
    }


def displayed_goal_rows(db: Session, mandate: Mandate) -> list[dict]:
    """mcq4 (N7): die angezeigten Zielzeilen der aktuellen Strategie (dieselbe
    Nachbewertung wie Sektion 11, App und Anlagestrategie) -- Grundlage des
    Revisions-Gates (``goal_revision_decision.record_goal_revision_decision``)."""
    ta = _cached_current_ta(db, mandate)
    return _load_goal_achievability_view(ta, _report_strategy_monte_carlo(db, mandate))[0] if ta is not None else []


def _load_goal_achievability_view(ta, monte_carlo: dict | None = None) -> tuple[list[dict], dict | None]:
    """GOAL-ACHIEVABILITY-ATTRIBUTION-001: (Zielzeilen, Plan-Solvenz) aus
    ``TargetAllocation.goal_achievability_json``.

    Einzige Lesestelle dieses Moduls. Die Plan-Solvenz-Zeile
    (``evaluation_scope=joint_plan``) ist kein Ziel; Zeilen ohne Scope sind
    Altbewertungen (``legacy_aggregate_unknown``) -- gemeinsame Aggregatwerte
    unbekannter Semantik, die keine individuelle Ampel tragen duerfen.
    """
    from services.optimizer.goal_attribution import split_goal_achievability

    parsed = _stored_goal_rows(ta)
    if not parsed:
        return [], None
    # P5b / N-925-03: Anzeige aus dem kanonischen M-3-Payload; mcq2 (A1): mit
    # der Simulation des Faechers nachbewertet (eine Quelle je Kundengroesse).
    from services.goal_success_status import reevaluate_achievability
    return split_goal_achievability(reevaluate_achievability(canonical_goal_rows(parsed, ta), monte_carlo))


def _stored_goal_rows(ta) -> list[dict]:
    """Gespeicherte Optimierer-Zeilen aus ``goal_achievability_json`` (gebunden,
    roh). Leser: ``_load_goal_achievability_view`` (Anzeige ueber M-3) und die
    Zielkompatibilitaet (N-933-03: gespeicherte Warnung als zusaetzliche Quelle)."""
    return _stored_goal_evidence(ta, rows=True)


def _stored_goal_shortfall(ta, monte_carlo: dict | None = None) -> dict[str, dict]:
    """R-00d (H-307 Q4): goal_id -> gespeicherter Fehlbetrag (gebundener Snapshot)."""
    return _stored_goal_evidence(ta, rows=False, monte_carlo=monte_carlo)


def _stored_goal_evidence(ta, *, rows: bool, monte_carlo: dict | None = None):
    import json

    from services.portfolio_engine_allocation_integrity import (
        bound_goal_achievability_json,
        bound_goal_shortfall_snapshot,
    )

    if not rows:
        return bound_goal_shortfall_snapshot(ta, monte_carlo)
    # GOAL-ANALYSIS-INTEGRITY-001: nur eine an den Context gebundene Analyse.
    raw = bound_goal_achievability_json(ta)
    if not raw:
        return []
    try:
        parsed = json.loads(raw) or []
    except (TypeError, ValueError):
        return []
    if not isinstance(parsed, list):
        return []
    return [r for r in parsed if isinstance(r, dict)]


# Wahrscheinlichkeit 0..1 -> bps (H-318c P2-5: nur exakt 0/1 wird 0/10000).
# mcq3 (B8): die EINE Rundung der Kundenanzeige (HALF_UP, exakt), nicht round().
_probability_bps = probability_bps


def _plan_solvency_payload(plan_row: dict | None) -> dict[str, Any] | None:
    """Plan-Solvenz fuer Bericht/React: genau ein Wert, klar beschriftet."""
    from services.optimizer.goal_attribution import PLAN_SOLVENCY_LABEL

    if not plan_row or plan_row.get("probability") is None:
        return None  # mcq3 (B1/B6): nicht bewertet -> kein Wert, nie 0 %
    try:
        probability = float(plan_row.get("probability"))
    except (TypeError, ValueError):
        return None
    goal_ids = plan_row.get("goal_ids") or []
    return {
        "label": PLAN_SOLVENCY_LABEL,
        "evaluation_scope": "joint_plan",
        # mcq4 (N5): exakter Wert = Quelle DER Anzeige (format_probability); bps daraus (tau, Sortierung).
        "probability": probability,
        "probability_bps": _probability_bps(probability),
        "status": str(plan_row.get("status", "") or ""),
        "goal_count": len(goal_ids) if isinstance(goal_ids, list) else 0,
        "failure_event_id": plan_row.get("failure_event_id"),
    }


def _compute_goal_achievement_score(db: Session, mandate: Mandate) -> float | None:
    """AR-2: einzige Quelle für den Zielerreichungs-Score (gewichteter Mittelwert der
    Goal-Wahrscheinlichkeiten aus goal_achievability_json, weight_bps-gewichtet bzw.
    gleichgewichtet). Genutzt von _build_key_metrics (Karte) UND der Goal-Based-Sektion,
    damit beide denselben Wert zeigen. None = keine TA/keine bewertbaren Goals → Karte '—'.
    """
    from services.optimizer.goal_attribution import is_individual_goal_row

    # MC-CONTEXT-001: Zielerreichung einer veralteten Allokation ist keine
    # aktuelle Aussage -> kein Score (Karte und Sektion 11 zeigen '—').
    if _allocation_projection_hidden(db, mandate):
        return None
    ta = _cached_current_ta(db, mandate)
    rows, _plan_row = _load_goal_achievability_view(ta, _report_strategy_monte_carlo(db, mandate))
    if not rows:
        return None
    # GOAL-ACHIEVABILITY-ATTRIBUTION-001: der Score mittelt ZIELINDIVIDUELLE
    # Werte. Altbewertungen ohne Scope sind gemeinsame Aggregatwerte -- ein
    # daraus gemittelter "Zielerreichungs-Score" waere genau die Fehlaussage
    # des Befunds. Dann lieber kein Wert bis zur Neuberechnung.
    if not all(is_individual_goal_row(r) for r in rows):
        return None
    from services.goal_success_status import (
        report_goal_weight,
        weighted_success_probability,
    )

    goal_by_id = {str(g.id): g for g in _cached_active_goals(db, mandate)}
    # GOAL-STATUS-BY-SUCCESS-001: dieselbe Formel wie Cockpit-Kachel und
    # Zielstatus (services/goal_success_status.py); Gewicht Goal.weight_bps
    # roh, <= 0 -> gleichgewichtet.
    pairs = []
    for r in rows:
        # H301-02: ausserhalb Horizont ist keine Messung -> nicht als 0 mitteln.
        if r.get("outside_simulation_horizon") or r.get("status") == "ausserhalb_horizont":
            continue
        meta = goal_by_id.get(str(r.get("goal_id", "") or ""))
        if r.get("probability") is None:
            return None  # mcq3 (B1) / mcq4 (N3): ohne Zielzahl («nicht bewertbar») kein Score (nie eine Teilmenge), nie 0 %
        probability = float(r.get("probability"))  # 0..1
        pairs.append((probability, report_goal_weight(getattr(meta, "weight_bps", 0) if meta else 0)))
    # mcq4 (N5): exakter gewichteter Wert -- Quelle der Anzeige UND der bps (eine Kette).
    return weighted_success_probability(pairs)


def _build_key_metrics(db: Session, mandate: Mandate) -> dict[str, Any]:
    """Aggregiert die 6 Key-Metric-Karten aus dem aktuellen TA-Snapshot.

    Risky-Fraction, erwartete Vol/Return, MaxDD und VaR kommen aus den
    persistierten Audit-Feldern der TargetAllocation. Wenn keine TA
    existiert, sind alle Werte None — die UI rendert dann ein „—".

    U-18: TA aus call-scoped Cache.
    """
    ta = _cached_current_ta(db, mandate)
    # MC-CONTEXT-001: Risikoquote und MC-KPIs einer veralteten Soll-Allokation
    # werden wie deren Zielgewichte (STALE-ALLOCATION-HIDE-TARGETS-001)
    # ausgeblendet -- nie als aktuelle Kennzahl.
    if ta is None or _allocation_projection_hidden(db, mandate):
        return {
            "risky_fraction_bps": None,
            "zielerreichung_bps": None,
            "zielerreichung_probability": None,
            "exp_vol_bps": None,
            "exp_return_bps": None,
            "max_drawdown_bps": None,
            "var_95_bps": None,
        }
    score = _compute_goal_achievement_score(db, mandate)
    return {
        "risky_fraction_bps": _safe_int(getattr(ta, "risky_fraction_bps", 0)) or None,
        # AR-2: Zielerreichung aus dem geteilten Helper — identisch zum Wert der
        # Goal-Based-Sektion (vorher hartkodiert None → Karte zeigte immer '—',
        # obwohl die Sektion einen echten Score auswies = Inkonsistenz im Bericht).
        "zielerreichung_bps": _probability_bps(score),
        "zielerreichung_probability": score,  # mcq4 (N5): Quelle der Anzeige
        # AR-2: Erwartete Vola/Return, Max-Drawdown und VaR95 aus den beim
        # Strategie-Lauf persistierten Monte-Carlo-KPIs (Beratungsvermoegens-
        # Ebene, target_*). Alt-TAs ohne diese Spalten -> None (Karte zeigt "—",
        # kein Bruch). Werte sind bereits in bps; _safe_int-Wrapper hier robust
        # gegen fehlende Attribute (getattr default None) und 0-Werte -> None.
        # mcq (H-375 F4): kein Mischdruck -- mit Live-Faecher lesen die Karten
        # dieselbe Strategie-Payload (gleicher Lauf, gleicher Rechennachweis);
        # die gespeicherten mc_* nur, wenn keine Live-Payload rechenbar ist.
        **_key_metric_mc_values(db, mandate, ta),
    }


_KEY_METRIC_MC_FIELDS = (
    ("exp_vol_bps", "target_volatility_1y_bps", "mc_exp_vol_bps"),
    ("exp_return_bps", "target_annualized_return_p50_bps", "mc_exp_return_bps"),
    ("max_drawdown_bps", "target_max_drawdown_p50_bps", "mc_max_drawdown_bps"),
    ("var_95_bps", "target_var_95_1y_bps", "mc_var_95_bps"),
)


def _key_metric_mc_values(db: Session, mandate: Mandate, ta: Any) -> dict[str, Any]:
    """mcq2 (A1212 A9): die Karten lesen DIESELBE Simulation wie der Faecher
    (``_report_strategy_monte_carlo``: gleiche Sperren -- Projektions-Gate,
    FX-Sperre, Mortalitaet). Zeigt der Faecher nichts, zeigen die Karten «—»
    (vorher Live-Werte neben einem gesperrten Faecher). Die beim Lauf
    gespeicherten ``mc_*`` erscheinen nie (H-375 F4, kein Mischdruck)."""
    empty = {key: None for key, _live, _stored in _KEY_METRIC_MC_FIELDS}
    monte_carlo = _report_strategy_monte_carlo(db, mandate)
    if not isinstance(monte_carlo, dict) or not monte_carlo.get("target_p50_series_rappen"):
        return empty
    live = {key: _safe_int(monte_carlo.get(name)) for key, name, _stored in _KEY_METRIC_MC_FIELDS}
    shown = dict(live)
    for key, name, _stored in _KEY_METRIC_MC_FIELDS:
        if name in KPI_KEYS:  # mcq2 (A1212 A3): VaR/Vol./Drawdown >= 2 SE, wie Anlagestrategie und App
            shown[key] = display_kpi_bps(monte_carlo, name)
    return {key: value or None for key, value in shown.items()}


def _derive_age(client: Client) -> int:
    """Sprint U-P30: Alter aus `client.date_of_birth` (ISO YYYY-MM-DD).

    Robust gegen leeres / kaputtes Format → 0 (Frontend zeigt "—" wenn 0).
    """
    dob = str(getattr(client, "date_of_birth", "") or "")
    if not dob or len(dob) < 10:
        return 0
    try:
        from datetime import date

        birth = date.fromisoformat(dob[:10])
    except ValueError:
        return 0
    today = valuation_date()  # zb31: gebundener Stichtag, sonst Wanduhr
    age = today.year - birth.year - (
        (today.month, today.day) < (birth.month, birth.day)
    )
    return max(0, age)


def _derive_investment_horizon(
    mandate: Mandate, client: Client, db: Session
) -> int:
    """Sprint U-P30 (2026-05-28 Live-Smoke-Fix):
    Horizont aus dem Pensionierungs-Zeitpunkt minus aktuelles Jahr.

    Fallback-Cascade:
    1. `mandate.retirement_year` (direkt gesetzt) — beste Quelle
    2. `PlanningAssumption.retirement_age_primary` + `client.date_of_birth`
       → Pensions-Jahr abgeleitet (Foundation-Case nutzt diesen Pfad)
    3. `mandate.life_expectancy_year` — wenn Pension nicht definiert
    4. Prognosehorizont der Engine (K-41: vorher erfundene 10 Jahre)

    Bezug: Live-Smoke 2026-05-28 mit MX-FOUNDATION-01 zeigte Horizont = 10
    statt 14 (Daniel 49 + Pension 63), weil U-P30 nur `Mandate.retirement_year`
    abfragte, aber Foundation seedet `PlanningAssumption.retirement_age_primary`.
    """
    today_year = valuation_date().year  # zb31: gebundener Stichtag, sonst Wanduhr

    # 1. Direkt am Mandate gesetzt
    retirement = _safe_int(getattr(mandate, "retirement_year", None))
    if retirement and retirement > today_year:
        return retirement - today_year

    # 2. Via PlanningAssumption + Geburtsdatum ableiten
    derived = _retirement_year_from_planning(db, mandate, client)
    if derived and derived > today_year:
        return derived - today_year

    # 3. Lebenserwartung am Mandate als letzte konkrete Quelle
    life_exp = _safe_int(getattr(mandate, "life_expectancy_year", None))
    if life_exp and life_exp > today_year:
        return life_exp - today_year

    # 4. K-41 (H-282): kein erfundener Default (vorher fest 10 Jahre), sondern
    # derselbe Prognosehorizont wie Solver und Zielanalyse (Risikoprofil /
    # Ziele / Lebenserwartung, SIM-HORIZON-FROM-RISK-PROFILE-001).
    goals = [g for g in _cached_active_goals(db, mandate) if getattr(g, "deleted_at", None) is None]
    return int(_simulation_horizon_derivation(goals, mandate)["years"])


def _retirement_year_from_planning(
    db: Session, mandate: Mandate, client: Client
) -> int | None:
    """Errechnet das Pensions-Jahr aus `PlanningAssumption.retirement_age_primary`
    + Geburtsjahr des Kunden. Returns None wenn eines der Felder fehlt.
    """
    from models.wealth import PlanningAssumption

    pa = (
        db.query(PlanningAssumption)
        .filter(
            PlanningAssumption.mandate_id == mandate.id,
            PlanningAssumption.is_current == 1,
        )
        .order_by(PlanningAssumption.valid_from.desc())
        .first()
    )
    if pa is None:
        return None
    age_primary = _safe_int(getattr(pa, "retirement_age_primary", 0))
    if age_primary <= 0:
        return None

    dob = str(getattr(client, "date_of_birth", "") or "")
    if not dob or len(dob) < 4:
        return None
    try:
        birth_year = int(dob[:4])
    except ValueError:
        return None
    return birth_year + age_primary


def _derive_primary_goal_label(db: Session, mandate: Mandate) -> str:
    """Sprint U-P30: Label des Goals mit niedrigstem `rank` (= wichtigstes Ziel).

    Fallback "—" wenn keine aktiven Goals. Nutzt `goal_type` als Sub-Default,
    falls `label` leer ist (Backwards-Compat zu alten Datensätzen).

    U-18: nutzt _cached_active_goals — kein eigener DB-Roundtrip.
    """
    goals = _cached_active_goals(db, mandate)
    if not goals:
        return "—"
    # In-memory min nach rank ist O(N) und vermeidet die separate ORDER BY-Query
    goal = min(goals, key=lambda g: _safe_int(getattr(g, "rank", 0) or 0))
    label = str(getattr(goal, "label", "") or "").strip()
    if label:
        return label
    fallback = str(getattr(goal, "goal_type", "") or "").strip()
    return fallback or "—"


def _native_sum_currency(rows: list[Any]) -> str | None:
    """G7 N4 (Grundregel): Waehrung einer Rohsumme ohne FX-Umrechnung.

    Eindeutig nur, wenn alle beitragenden Datensaetze dieselbe ``currency``
    tragen; sonst (gemischt oder leer) ``None`` -> Anzeige "—" statt einer
    geratenen Einheit. Rechnet nichts um.
    """
    currencies = {str(getattr(r, "currency", "") or "").upper().strip() for r in rows}
    if len(currencies) == 1 and "" not in currencies:
        return next(iter(currencies))
    return None


def _liquidity_need_rows(db: Session, mandate: Mandate) -> list[Any]:
    client_id = getattr(mandate, "client_id", None)
    if not client_id:
        return []
    return [
        cf for cf in _cached_active_cashflows(db, str(client_id))
        if str(getattr(cf, "cashflow_type", "")) == "Expense" and _safe_int(getattr(cf, "amount_rappen", 0)) > 0
    ]


def _liquidity_need_currency(db: Session, mandate: Mandate) -> str | None:
    try:
        basis = _cached_report_fx_basis(db, mandate)
        for cf in _liquidity_need_rows(db, mandate):
            basis.convert(_safe_int(getattr(cf, "amount_rappen", 0)), getattr(cf, "currency", None))
    except FxBasisError:
        return None
    return basis.target_currency


def _derive_liquidity_need(db: Session, mandate: Mandate) -> int | None:
    """Sprint U-P30: Liquiditätsbedarf ≈ 6 Monate Ausgaben aus Cashflows.

    Konservative Schweizer-Beratungs-Faustregel (Notgroschen 3-6 Monate;
    wir nehmen 6 als oberen Wert für Wealth-Architecture-Mandate).

    Summiert alle aktiven Expense-Cashflows des Kunden, normalisiert auf
    Jahreswerte (jährlich/monatlich/quartalsweise erkannt) und nimmt die
    Hälfte als 6-Monats-Notgroschen.

    U-18: nutzt _cached_active_cashflows (kein eigener DB-Roundtrip);
    Expense-Filter wird in-memory angewandt.
    """
    client_id = getattr(mandate, "client_id", None)
    if not client_id:
        return 0
    all_cashflows = _cached_active_cashflows(db, str(client_id))
    rows = [cf for cf in all_cashflows if str(getattr(cf, "cashflow_type", "")) == "Expense"]
    annual_expenses_rappen = 0
    basis = _cached_report_fx_basis(db, mandate)
    for cf in rows:
        amount = _safe_int(getattr(cf, "amount_rappen", 0))
        if amount <= 0:
            continue
        # CCX-P3-FX: erst konvertieren (Zeile, Basis, Stichtag), dann summieren.
        try:
            amount = basis.convert(amount, getattr(cf, "currency", None)).converted_amount_minor
        except FxBasisError:
            return None
        freq = str(getattr(cf, "frequency", "") or "").lower()
        if "jährlich" in freq or "jahr" in freq:
            annual_expenses_rappen += amount
        elif "monatlich" in freq or "monat" in freq:
            annual_expenses_rappen += amount * 12
        elif "quartal" in freq:
            annual_expenses_rappen += amount * 4
        else:
            # Unbekannte Frequenz: konservativ als Jahresbetrag annehmen
            annual_expenses_rappen += amount
    return int(annual_expenses_rappen * 0.5)


def _resolve_risk_profile_from_assessment(db: Session, mandate: Mandate) -> str:
    """Lookup risk profile label from the mandate's latest RiskAssessment.

    U-18: nutzt _cached_current_ra_is_current (kein eigener DB-Roundtrip).
    Kontrollrunde 2026-09-20: vorher _cached_current_ra (kein deleted_at/
    is_current-Filter) -- ein soft-geloeschtes Risikoprofil konnte hier als
    aktuelles Profil-Label ausgewiesen werden (FIDLEG-STATE-003-Bugklasse).
    """
    ra = _cached_current_ra_is_current(db, mandate)
    if ra is None:
        return "—"
    label = str(
        getattr(ra, "risk_willingness_profile", None)
        or getattr(ra, "final_profile_label", None)
        or "—"
    )
    return label


def _build_positionen(db: Session, mandate: Mandate) -> dict[str, Any]:
    """Sektion 5 — Übersicht der EMPFOHLENEN Positionen (SOLL, nicht IST).

    Quelle: aktueller RecommendationRun + RecommendationPositions + Products.
    Falls kein Run vorhanden: leere Liste + klarer Hinweis. Berater pflegt
    den IST extern (per User-Entscheid, 2026-05-24).

    Gruppierung gemäss Spec §4 in 5 Anlageklassen, sortiert nach Marktwert
    absteigend innerhalb der Gruppe.
    """
    # U-18: latest_run + rec_positions + products kommen alle aus dem
    # call-scoped Cache (kein Sektion-spezifischer DB-Roundtrip mehr).
    # Initial-Struktur mit allen 5 Gruppen (auch wenn leer — UI rendert
    # konsistent, keine Sprünge).
    bucket_order = [
        ("liquidity", "Liquidität"),
        ("bonds", "Obligationen"),
        ("equities", "Aktien"),
        ("real_estate", "Immobilien"),
        ("alternatives", "Alternative Anlagen"),
    ]
    groups: list[dict[str, Any]] = [
        {"key": key, "label": label, "positions": [], "total_rappen": 0}
        for key, label in bucket_order
    ]

    latest_run = _cached_latest_recommendation_run(db, mandate)
    if latest_run is None:
        return {
            "groups": groups,
            "total_rappen": 0,
            "has_recommendation_run": False,
            "hinweis": (
                "Keine aktuelle Empfehlung für die gültige Asset "
                "Allokation (keine aktuelle Produktempfehlung). Bitte Asset "
                "Allokation berechnen und Produktauswahl im Portfolio-Tab "
                "vornehmen."
            ),
        }

    rec_positions = _cached_latest_rec_positions(db, mandate)
    products_map = _cached_rec_products_by_id(db, mandate)
    ter_terms = bound_rate_terms(
        lambda sql, params: db.execute(_sql_text(sql), params).mappings().all(),
        latest_run.id if latest_run.product_evidence_status else None,
        today=datetime.now(ZoneInfo("Europe/Zurich")).date().isoformat(),  # H285-17a
    )
    groups_by_key = {g["key"]: g for g in groups}
    total_rappen = 0
    for rp in rec_positions:
        prod = products_map.get(rp.product_id)
        if prod is None:
            continue
        amount = _safe_int(getattr(rp, "target_amount_rappen", 0))
        if amount <= 0:
            continue
        bucket_key = _bucket_key_from_asset_class(
            str(getattr(prod, "asset_class", "") or "")
        )
        # AR-3: nicht zugeordnete Anlageklasse -> sichtbare 'Sonstige'-Gruppe
        # (lazy, nur wenn tatsächlich eine solche Position existiert, damit die
        # Standard-5-Gruppen-Struktur unverändert bleibt). So wird die fehlende
        # Klassifizierung als Datenqualitäts-Hinweis sichtbar statt in Alternatives
        # verschleiert.
        if bucket_key not in groups_by_key:
            sonstige = {
                "key": "unknown",
                "label": "Sonstige / nicht zugeordnet",
                "positions": [],
                "total_rappen": 0,
            }
            groups.append(sonstige)
            groups_by_key["unknown"] = sonstige
            bucket_key = "unknown"
        groups_by_key[bucket_key]["positions"].append({
            "isin": str(getattr(prod, "isin", "") or ""),
            "product_name": str(getattr(prod, "product_name", "") or "—"),
            "product_type": str(getattr(prod, "product_type", "") or ""),
            "sub_asset_class": str(getattr(prod, "sub_asset_class", "") or ""),
            "currency": str(getattr(prod, "currency", "") or ""),
            "market_value_rappen": amount,
            "ter_bps": bound_term(ter_terms, rp.product_id, "costs")[1],  # C-COMP-02: nur gebundene Evidenz
            "provider": str(getattr(prod, "provider", "") or ""),
        })
        groups_by_key[bucket_key]["total_rappen"] += amount
        total_rappen += amount

    # Anteils-Prozent + Sortierung innerhalb Gruppe
    for group in groups:
        for pos in group["positions"]:
            pos["share_bps"] = (
                int(round(pos["market_value_rappen"] / total_rappen * 10000))
                if total_rappen > 0 else 0
            )
        group["positions"].sort(
            key=lambda p: -p["market_value_rappen"]
        )
        group["share_bps"] = (
            int(round(group["total_rappen"] / total_rappen * 10000))
            if total_rappen > 0 else 0
        )

    return {
        "groups": groups,
        "total_rappen": total_rappen,
        "has_recommendation_run": True,
        "hinweis": (
            "Empfohlenes Portfolio gemäss aktueller Anlagestrategie. "
            "IST-Bestände werden ausserhalb des Systems geführt."
        ),
    }


def _goal_value_mode(meta) -> str | None:
    """H-311 WM-17: Wertbasis des Zielbetrags (Goal.value_mode), None ohne Ziel."""
    if meta is None:
        return None
    mode = str(getattr(meta, "value_mode", "") or "nominal").strip().lower()
    return mode if mode in ("nominal", "real") else None


def _build_pruefpunkte() -> dict[str, Any]:
    """Sektion 6 — Was wir im Depotcheck prüfen. 10 statische Beschreibungs-
    Blöcke. Berater-Override-Mechanismus folgt in eigenem Sprint (kein
    blockierendes Element für U-P21).
    """
    return {
        "bloecke": [
            {
                "key": "diversifikation",
                "title": "Diversifikation",
                "beschreibung": (
                    "Streuung über Anlageklassen, Regionen und Branchen, "
                    "damit kein einzelnes Ereignis das gesamte Portfolio "
                    "überproportional belastet."
                ),
            },
            {
                "key": "waehrungsrisiken",
                "title": "Währungsrisiken",
                "beschreibung": (
                    "Anteil Fremdwährungen in Bezug auf die "
                    "Referenzwährung des Mandats. Bewertung mit Blick "
                    "auf Sicherungsmöglichkeiten und langfristige "
                    "Tragbarkeit."
                ),
            },
            {
                "key": "konzentrationsrisiken",
                "title": "Konzentrationsrisiken",
                # H-311 WM-02: nur, was der Depotcheck rechnet (Gewicht und
                # Herfindahl-Index der Positionen, services/depot_check.py);
                # es gibt kein Emittentenfeld und keine Themenzuordnung.
                "beschreibung": (
                    "Gewicht der grössten Einzelpositionen und Herfindahl-Index "
                    "über die Positionen, Länder und Branchen. Klumpen bei "
                    "einem Emittenten über mehrere Produkte hinweg werden "
                    "nicht geprüft."
                ),
            },
            {
                "key": "branchenrisiken",
                "title": "Branchenrisiken",
                "beschreibung": (
                    "Verteilung der Aktien-Allokation über die Wirtschaftssektoren. "
                    "Übergewichtungen in einzelnen Sektoren werden "
                    "im Kontext der Anlagestrategie eingeordnet."
                ),
            },
            {
                "key": "home_bias",
                "title": "Home Bias",
                "beschreibung": (
                    "Übergewichtung des Heimmarkts gegenüber der "
                    "globalen Marktkapitalisierung. Hinweis auf "
                    "mögliche Renditeeinbusse durch fehlende "
                    "internationale Streuung."
                ),
            },
            {
                "key": "liquiditaetsquote",
                "title": "Liquiditätsquote",
                "beschreibung": (
                    "Anteil täglich, wöchentlich, monatlich verfügbarer "
                    "und illiquider Mittel im Verhältnis zum "
                    "Liquiditätsbedarf des Kunden."
                ),
            },
            {
                "key": "strategische_aa",
                "title": "Strategische Asset Allocation",
                "beschreibung": (
                    "Abgleich der Ist-Allokation mit der zielbasiert "
                    "optimierten Soll-Allokation, inklusive Toleranz"
                    "bändern und Risikobudget."
                ),
            },
            {
                "key": "gebuehrenstruktur",
                "title": "Gebührenstruktur",
                "beschreibung": (
                    "Gewichtete Gesamtkostenquote (TER) sowie Vergleich "
                    "mit institutionellen Benchmarks für vergleichbare "
                    "Anlageklassen."
                ),
            },
            {
                "key": "zielkompatibilitaet",
                "title": "Zielkompatibilität",
                "beschreibung": (
                    "Bewertung, ob die Anlagestrategie die "
                    "definierten Vermögens- und Lebensziele unter "
                    "stochastischen Markt-Szenarien erreichen kann."
                ),
            },
            {
                "key": "risiko_passung",
                "title": "Risikofähigkeit vs. Risikobereitschaft",
                "beschreibung": (
                    "Vergleich der finanziellen Tragfähigkeit von "
                    "Schwankungen (Risikofähigkeit) mit der "
                    "psychologischen Akzeptanz (Risikobereitschaft). "
                    "Massgebend ist das schwächere von beidem."
                ),
            },
        ],
    }


def _build_erkenntnisse(
    db: Session,
    mandate: Mandate,
    *,
    dc: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Sektion 7 — Erkenntnisse mit Ampel-Bewertung pro Prüfpunkt.

    Liefert pro Prüfpunkt:
        {pruefpunkt, bewertung, beurteilung, handlungsempfehlung}
    wobei bewertung ∈ {"gruen","gelb","rot","nicht_beurteilbar"}.

    „nicht_beurteilbar" wird wann immer die nötigen Daten fehlen verwendet —
    die UI rendert dann einen neutralen Status statt einer falschen Ampel.
    Schwellen siehe Sprint-Doc §"Klassifizierungs-Schwellen".

    `dc` kann vom Aufrufer vorberechnet übergeben werden, um doppeltes
    Anstoßen von compute_depot_check zu vermeiden.
    """
    if dc is None:
        from services.depot_check import compute_depot_check
        dc = compute_depot_check(db, mandate) or {}

    checks: list[dict[str, Any]] = [
        _check_risikoprofil(db, mandate),
        _check_asset_allocation(dc, mandate),
        _check_waehrungsstruktur(dc),
        _check_waehrungsabsicherung(db, mandate, dc),
        _check_diversifikation(dc),
        _check_branchen_konzentration(dc),
        _check_liquiditaet(dc),
        _check_alternative_anlagen(dc),
        _check_gebuehren(dc),
        _check_zielkompatibilitaet(db, mandate),
    ]
    return {"checks": checks}


def _verdict(
    pruefpunkt: str,
    bewertung: str,
    beurteilung: str,
    handlungsempfehlung: str,
) -> dict[str, Any]:
    """Strukturiert ein Erkenntnis-Item. bewertung ∈
    {gruen, gelb, rot, nicht_beurteilbar}."""
    assert bewertung in ("gruen", "gelb", "rot", "nicht_beurteilbar")
    return {
        "pruefpunkt": pruefpunkt,
        "bewertung": bewertung,
        "beurteilung": beurteilung,
        "handlungsempfehlung": handlungsempfehlung,
    }


def _check_risikoprofil(db: Session, mandate: Mandate) -> dict[str, Any]:
    """GRÜN: Assessment vorhanden und < 12 Monate alt.
    GELB: Assessment vorhanden, älter.
    ROT: kein Assessment.

    U-18: nutzt _cached_current_ra_is_current (kein eigener DB-Roundtrip).
    Kontrollrunde 2026-09-20: vorher _cached_current_ra (kein deleted_at/
    is_current-Filter) -- ein soft-geloeschtes Risikoprofil konnte hier
    faelschlich GRUEN ("aktuell") ausweisen (FIDLEG-STATE-003-Bugklasse).
    """
    from datetime import date
    ra = _cached_current_ra_is_current(db, mandate)
    if ra is None:
        return _verdict(
            "Risikoprofil", "rot",
            "Es liegt kein Risikoprofil zum Mandat vor.",
            "Risikoprofil erfassen, bevor weitere Schritte erfolgen.",
        )
    created_at = str(getattr(ra, "created_at", "") or "")
    try:
        created_date = date.fromisoformat(created_at[:10])
        age_days = (date.today() - created_date).days
    except (ValueError, TypeError):
        age_days = 0
    if age_days > 365:
        return _verdict(
            "Risikoprofil", "gelb",
            f"Risikoprofil ist {age_days} Tage alt.",
            "Aktualisierung des Risikoprofils empfohlen (Standard-Intervall 12 Monate).",
        )
    return _verdict(
        "Risikoprofil", "gruen",
        "Risikoprofil aktuell und vollständig erfasst.",
        "Keine Massnahme erforderlich.",
    )


def _erkenntnisse_is_illiquid_bucket(bucket_key: str) -> bool:
    """2026-07-24: Immobilien sind fuer NIEMANDEN kurzfristig per Rebalancing
    loesbar -- spiegelt _reviewIsIlliquidAssetClass() im Frontend
    (ares.html), das denselben Fund fuer die Live-Review-UI behoben hat."""
    return bucket_key == "real_estate"


def _erkenntnisse_is_discretionary_mandate(mandate: Mandate) -> bool:
    """Spiegelt _reviewIsDiscretionaryMandate() im Frontend: nur Vermoegens-
    verwaltung hat Ausfuehrungsbefugnis fuer eine Rebalancing-Empfehlung."""
    return str(getattr(mandate, "mandate_type", "") or "") == "Vermögensverwaltung"


def _check_asset_allocation(dc: dict[str, Any], mandate: Mandate) -> dict[str, Any]:
    """2026-07-24 (Formel-/Sprach-Audit): Bandverletzungen bei Immobilien
    (illiquide Anlageklasse) UND bei reiner Anlageberatung (mandate_type !=
    'Vermögensverwaltung', keine Ausfuehrungsbefugnis) duerfen nicht als
    'Rebalancing'-Handlungsempfehlung erscheinen -- exakt derselbe Bug, der
    heute Nacht in der Live-Review-UI (reviewBandStateMeta) behoben wurde,
    bestand unabhaengig davon auch im gedruckten Beratungsprotokoll."""
    buckets = dc.get("buckets") or {}
    if not buckets:
        return _verdict(
            "Asset Allocation", "nicht_beurteilbar",
            "Keine Soll-Allokation hinterlegt.",
            "Strategische Asset Allocation berechnen und freigeben.",
        )
    # Kontrollrunde 2026-09-20: eine Band-Uebereinstimmung gegen eine
    # veraltete (nicht mehr zum aktuellen Risikoprofil passende)
    # TargetAllocation ist nicht aussagekraeftig -- sonst kann diese
    # Sektion "gruen" zeigen, waehrend Sektion 19 (Compliance-Audit,
    # services/suitability_audit.py) dasselbe Mandat bereits als nicht-
    # konform ausweist. Siehe depot_check.py::target_allocation_stale.
    if _depot_check_gate_blocked(dc):
        # MC-CONTEXT-001: Anker nicht pruefbar -> kein Band-Urteil.
        return _verdict(
            "Asset Allocation", "nicht_beurteilbar",
            str(dc.get("projection_gate_hinweis"))
            + " Band-Vergleich nicht aussagekräftig.",
            "Risikoprofil prüfen und Strategie neu berechnen.",
        )
    if dc.get("target_allocation_inputs_stale"):
        # ALLOCATION-INPUT-STALENESS-001: gleiche Konsequenz, anderer Grund.
        return _verdict(
            "Asset Allocation", "nicht_beurteilbar",
            _input_stale_allocation_text(dc)
            + " -- Band-Vergleich nicht aussagekräftig.",
            "Strategie neu berechnen.",
        )
    if dc.get("target_allocation_stale"):
        return _verdict(
            "Asset Allocation", "nicht_beurteilbar",
            "Soll-Allokation basiert auf einem früheren, nicht mehr "
            "aktuellen Risikoprofil -- Band-Vergleich nicht aussagekräftig.",
            "Strategie neu berechnen (siehe Compliance-Audit, Sektion 19).",
        )
    out_of_band = [
        (key, b) for key, b in buckets.items()
        if b.get("in_band") is False
    ]
    if not out_of_band and (dc.get("ist_basiert_auf_soll") or dc.get("ist_teilweise_abgeleitet")):
        # H-172 / KN4-B N-917R3-04: IST (teilweise) aus Zielbetraegen -> kein "gruen".
        return _verdict(
            "Asset Allocation", "nicht_beurteilbar",
            "Bestand unvollständig: Für Titel der Empfehlung ist kein aktueller "
            "Bestand erfasst -- Band-Vergleich nicht beurteilbar.",
            "Aktuelle Bestände je Titel der Empfehlung erfassen.",
        )
    if not out_of_band:
        return _verdict(
            "Asset Allocation", "gruen",
            "Alle Anlageklassen liegen innerhalb des Toleranzbandes.",
            "Keine Massnahme erforderlich.",
        )
    liquid_out = [item for item in out_of_band if not _erkenntnisse_is_illiquid_bucket(item[0])]
    labels = ", ".join(str(b.get("label", "")) for _, b in out_of_band)
    discretionary = _erkenntnisse_is_discretionary_mandate(mandate)
    if not liquid_out:
        # Nur illiquide (Immobilien-)Abweichungen: nie 'rot', keine
        # Rebalancing-Sprache -- unabhaengig vom Mandatstyp.
        return _verdict(
            "Asset Allocation", "gelb",
            f"{len(out_of_band)} Anlageklasse(n) ausserhalb des Bandes: {labels}.",
            "Bei nächster Transaktion oder im Kundengespräch berücksichtigen — "
            "keine kurzfristige Rebalancing-Massnahme möglich.",
        )
    if discretionary:
        rebalance_gelb = "Rebalancing prüfen, sofern keine fachliche Begründung vorliegt."
        rebalance_rot = "Rebalancing planen, Eignungsprüfung dokumentieren."
    else:
        rebalance_gelb = "Empfehlung zur Anpassung prüfen und mit dem Kunden besprechen, sofern keine fachliche Begründung vorliegt."
        rebalance_rot = "Empfehlung zur Anpassung mit dem Kunden besprechen, Eignungsprüfung dokumentieren."
    if len(liquid_out) <= 2:
        return _verdict(
            "Asset Allocation", "gelb",
            f"{len(out_of_band)} Anlageklasse(n) ausserhalb des Bandes: {labels}.",
            rebalance_gelb,
        )
    return _verdict(
        "Asset Allocation", "rot",
        f"{len(out_of_band)} Anlageklassen liegen ausserhalb des Bandes: {labels}.",
        rebalance_rot,
    )


def _check_waehrungsstruktur(dc: dict[str, Any]) -> dict[str, Any]:
    fx = dc.get("currency_exposure_bps") or {}
    if not fx:
        return _verdict(
            "Währungsstruktur", "nicht_beurteilbar",
            "Keine Währungs-Daten verfügbar.",
            "Produkte mit Währungs-Exposure pflegen.",
        )
    chf_bps = int(fx.get("CHF", 0) or 0)
    dominant_fx = max(
        ((k, int(v or 0)) for k, v in fx.items() if k != "CHF"),
        default=("—", 0),
    )
    if chf_bps >= 5000:
        return _verdict(
            "Währungsstruktur", "gruen",
            f"CHF-Anteil {chf_bps/100:.1f}%. Fremdwährungsrisiko begrenzt.",
            "Keine Massnahme erforderlich.",
        )
    if chf_bps >= 3000 and dominant_fx[1] < 5000:
        return _verdict(
            "Währungsstruktur", "gelb",
            f"CHF-Anteil {chf_bps/100:.1f}%, dominanter FX {dominant_fx[0]} "
            f"= {dominant_fx[1]/100:.1f}%.",
            "Währungsabsicherung diskutieren, insbesondere bei kurzem Horizont.",
        )
    return _verdict(
        "Währungsstruktur", "rot",
        f"CHF-Anteil nur {chf_bps/100:.1f}%, dominanter FX {dominant_fx[0]} "
        f"= {dominant_fx[1]/100:.1f}%.",
        "Hedging-Strategie für Fremdwährungs-Exposure prüfen.",
    )


def _suggest_hedge_ratio_bps(fx_total_bps: int, horizon_years: int | None) -> tuple[int, str]:
    """Sprint U-98 (2026-06-05): konservative Hedge-Ratio-Empfehlung.

    Heuristik (vereinfachte Referenzmethodik, konservative Variante — Berater bleibt Richter):
      Horizont < 3 J:  hedge 80% der Fremdwaehrungs-Position
      Horizont 3-7 J:  hedge 50%
      Horizont 7-15 J: hedge 25%
      Horizont > 15 J: hedge 0% (Mean-Reversion-Argument fuer Long-Term)
    Kappung:
      FX-Exposure < 15% -> Hedge optional (geringer Impact)
      Kein Horizont bekannt -> konservative Default-Quote 50%

    Returns:
        (hedge_bps, rationale): hedge_bps in 0..10000, Berater-tauglicher Text.
    """
    # 0 oder negative FX-Exposure: nichts zu hedgen
    if fx_total_bps <= 0:
        return 0, "Keine Fremdwährungs-Exposition vorhanden."
    # Sehr kleine FX-Exposure: Hedging selten wirtschaftlich
    if fx_total_bps < 1500:
        return 0, (
            f"Fremdwährungs-Anteil {fx_total_bps/100:.1f}% — Hedging wirtschaftlich "
            "wenig sinnvoll bei dieser Grösse."
        )
    if horizon_years is None:
        return 5000, (
            "Kein Anlagehorizont bekannt — konservative Default-Hedge-Quote 50% "
            "der Fremdwährungs-Exposition empfohlen."
        )
    if horizon_years < 3:
        ratio_bps = 8000
        rationale = (
            f"Kurzer Horizont ({horizon_years} J): Wechselkurs-Volatilität "
            "dominiert vor Mean-Reversion. Hohe Hedge-Quote angezeigt."
        )
    elif horizon_years < 7:
        ratio_bps = 5000
        rationale = (
            f"Mittelfristiger Horizont ({horizon_years} J): Hedge-Quote "
            "ausgewogen — schützt vor Drawdowns ohne Long-Term-Mean-Reversion zu vereiteln."
        )
    elif horizon_years < 15:
        ratio_bps = 2500
        rationale = (
            f"Langer Horizont ({horizon_years} J): teilweise Absicherung "
            "reicht, Mean-Reversion mittelt einen Teil des Risikos."
        )
    else:
        ratio_bps = 0
        rationale = (
            f"Sehr langer Horizont ({horizon_years} J): Hedge nicht zwingend, "
            "Mean-Reversion-Argument tragend, Hedge-Kosten überwiegen oft."
        )
    return ratio_bps, rationale


def _check_waehrungsabsicherung(
    db: Session,
    mandate: Mandate,
    dc: dict[str, Any],
) -> dict[str, Any]:
    """Sprint U-98 (2026-06-05): konkreter Hedge-Ratio-Vorschlag pro Mandat
    statt nur generisches 'Hedging pruefen'. Beraeter-Entscheidung bleibt
    unberuehrt — der Vorschlag ist Diskussions-Grundlage."""
    from models.profiling import RiskAssessment

    fx = dc.get("currency_exposure_bps") or {}
    if not fx:
        return _verdict(
            "Währungsabsicherung", "nicht_beurteilbar",
            "Keine Währungs-Daten verfügbar.",
            "Produkte mit Währungs-Exposure pflegen, anschliessend Hedge-Quote berechnen.",
        )

    fx_total_bps = sum(int(v or 0) for k, v in fx.items() if k != "CHF")
    if fx_total_bps <= 0:
        return _verdict(
            "Währungsabsicherung", "gruen",
            "Keine Fremdwährungs-Exposition vorhanden.",
            "Keine Massnahme erforderlich.",
        )

    horizon_years: int | None = None
    ra = (
        db.query(RiskAssessment)
        .filter(RiskAssessment.mandate_id == mandate.id)
        .order_by(RiskAssessment.created_at.desc())
        .first()
    )
    if ra is not None:
        horizon_raw = getattr(ra, "investment_horizon_years", None)
        if horizon_raw is not None:
            try:
                horizon_years = int(horizon_raw)
            except (ValueError, TypeError):
                horizon_years = None

    hedge_bps, rationale = _suggest_hedge_ratio_bps(fx_total_bps, horizon_years)

    fx_pct = fx_total_bps / 100
    hedge_pct = hedge_bps / 100
    beurteilung = (
        f"Fremdwährungs-Exposition {fx_pct:.1f}%. "
        + rationale
    )
    # PO-06 (Audit 2026-11): Herkunft des Exposures offenlegen -- abgesicherte
    # Produkte zaehlen aus den Produktdaten, der Sub-Klassen-Proxy nur noch
    # als Rueckfall ohne Produktdaten.
    proxy_bps = int((dc.get("currency_exposure_source_bps") or {}).get("sub_klassen_proxy", 0) or 0)
    if proxy_bps > 0:
        beurteilung += (
            f" Herkunft: {proxy_bps / 100:.1f}% des Depots ohne Produktdaten zur "
            "Währung (Schätzung aus der Sub-Anlageklasse)."
        )
    if hedge_bps == 0:
        handlung = (
            "Hedge aktuell nicht empfohlen. Mit Kunde besprechen — Entscheidung dokumentieren."
        )
        bewertung = "gruen" if fx_total_bps < 1500 else "gelb"
    else:
        handlung = (
            f"Empfohlene Hedge-Quote: {hedge_pct:.0f}% der Fremdwährungs-Position "
            f"(~{(fx_total_bps * hedge_bps // 10000)/100:.1f}% des Beratungsvermögens). "
            "Mit Kunde besprechen — Hedge-Kosten gegen Volatilitäts-Reduktion abwägen."
        )
        # Gelb wenn Hedge mittel/klein, rot wenn hohe Quote bei kurzem Horizont noetig
        bewertung = "rot" if hedge_bps >= 6000 else "gelb"

    return _verdict(
        "Währungsabsicherung", bewertung, beurteilung, handlung,
    )


def _check_diversifikation(dc: dict[str, Any]) -> dict[str, Any]:
    hhi = int(dc.get("concentration_hhi", {}).get("country", 0) or 0)
    if hhi == 0:
        return _verdict(
            "Diversifikation", "nicht_beurteilbar",
            "Länder-Verteilung kann nicht ermittelt werden.",
            "Länderdaten der Produkte ergänzen.",
        )
    if hhi < 1500:
        return _verdict(
            "Diversifikation", "gruen",
            f"Länderkonzentration (Herfindahl-Index) {hhi}. Breite Streuung über Regionen.",
            "Keine Massnahme erforderlich.",
        )
    if hhi <= 2500:
        return _verdict(
            "Diversifikation", "gelb",
            f"Länderkonzentration (Herfindahl-Index) {hhi}. Erkennbare Übergewichtung einzelner Märkte.",
            "Globalere Streuung im Aktienanteil prüfen.",
        )
    return _verdict(
        "Diversifikation", "rot",
        f"Länderkonzentration (Herfindahl-Index) {hhi}. Hohe Konzentration auf wenige Märkte.",
        "Globale Diversifikation erweitern.",
    )


def _check_branchen_konzentration(dc: dict[str, Any]) -> dict[str, Any]:
    hhi = int(dc.get("concentration_hhi", {}).get("sector", 0) or 0)
    if hhi == 0:
        return _verdict(
            "Branchenkonzentration", "nicht_beurteilbar",
            "Branchen-Verteilung kann nicht ermittelt werden.",
            "Branchendaten der Produkte ergänzen.",
        )
    if hhi < 1800:
        return _verdict(
            "Branchenkonzentration", "gruen",
            f"Branchenkonzentration (Herfindahl-Index) {hhi}. Breite Branchenstreuung.",
            "Keine Massnahme erforderlich.",
        )
    if hhi <= 2500:
        return _verdict(
            "Branchenkonzentration", "gelb",
            f"Branchenkonzentration (Herfindahl-Index) {hhi}. Einzelne Branchen leicht übergewichtet.",
            "Branchenausgleich über Indexfonds prüfen.",
        )
    return _verdict(
        "Branchenkonzentration", "rot",
        f"Branchenkonzentration (Herfindahl-Index) {hhi}. Starke Übergewichtung einzelner Branchen.",
        "Sektor-Reduktion auf institutionelle Zielstruktur einleiten.",
    )


def _check_liquiditaet(dc: dict[str, Any]) -> dict[str, Any]:
    lp = dc.get("liquidity_profile") or {}
    if not lp:
        return _verdict(
            "Liquidität", "nicht_beurteilbar",
            "Keine Liquiditäts-Daten verfügbar.",
            "Produkt-Liquidity-Tier pflegen.",
        )
    daily = int(lp.get("daily_bps", 0) or 0)
    illiquid = int(lp.get("illiquid_bps", 0) or 0)
    if daily >= 8000 and illiquid <= 1000:
        return _verdict(
            "Liquidität", "gruen",
            f"Täglich liquide {daily/100:.1f}%, illiquid {illiquid/100:.1f}%.",
            "Keine Massnahme erforderlich.",
        )
    if illiquid > 3000:
        return _verdict(
            "Liquidität", "rot",
            f"Illiquider Anteil {illiquid/100:.1f}%. Liquiditätsbedarf gefährdet.",
            "Illiquide Anlagen reduzieren oder Liquiditätsreserve aufstocken.",
        )
    if daily >= 5000:
        return _verdict(
            "Liquidität", "gelb",
            f"Täglich liquide {daily/100:.1f}%. Komfortzone leicht angespannt.",
            "Liquiditätsreserve gegen erwartete Cashflows prüfen.",
        )
    return _verdict(
        "Liquidität", "rot",
        f"Täglich liquide nur {daily/100:.1f}%.",
        "Liquiditätsbuffer prüfen, illiquide Anteile abbauen.",
    )


def _check_alternative_anlagen(dc: dict[str, Any]) -> dict[str, Any]:
    buckets = dc.get("buckets") or {}
    alt = buckets.get("alternatives") or {}
    ist_bps = int(alt.get("ist_bps", 0) or 0)
    if not alt:
        return _verdict(
            "Alternative Anlagen", "nicht_beurteilbar",
            "Anteil Alternative Anlagen unbekannt.",
            "Allokation generieren.",
        )
    if ist_bps < 1500:
        return _verdict(
            "Alternative Anlagen", "gruen",
            f"Anteil {ist_bps/100:.1f}%, innerhalb üblicher Bandbreite.",
            "Keine Massnahme erforderlich.",
        )
    if ist_bps <= 2500:
        return _verdict(
            "Alternative Anlagen", "gelb",
            f"Anteil {ist_bps/100:.1f}%, leicht über Mittelmass.",
            "Liquidität und Bewertungslogik der Alternatives prüfen.",
        )
    return _verdict(
        "Alternative Anlagen", "rot",
        f"Anteil {ist_bps/100:.1f}% überschreitet 25%.",
        "Reduktion zugunsten liquider Anlageklassen prüfen.",
    )


def _check_gebuehren(dc: dict[str, Any]) -> dict[str, Any]:
    ter = int(dc.get("fund_characteristics", {}).get("weighted_ter_bps", 0) or 0)
    covered = int(dc.get("fund_characteristics", {}).get("covered_share_bps", 0) or 0)
    if covered < 5000:
        return _verdict(
            "Gebühren", "nicht_beurteilbar",
            f"Nur {covered/100:.1f}% der Positionen mit gepflegtem TER.",
            "Produkt-TER vervollständigen, bevor Aussage möglich ist.",
        )
    if ter < 50:
        return _verdict(
            "Gebühren", "gruen",
            f"Gewichtete TER {ter/100:.2f}%, institutionelles Niveau.",
            "Keine Massnahme erforderlich.",
        )
    if ter <= 100:
        return _verdict(
            "Gebühren", "gelb",
            f"Gewichtete TER {ter/100:.2f}%, über institutionellem Mittel.",
            "Günstigere Produktalternativen prüfen.",
        )
    return _verdict(
        "Gebühren", "rot",
        f"Gewichtete TER {ter/100:.2f}% deutlich über Markt.",
        "Hochkostige Positionen identifizieren und umschichten.",
    )


def _check_zielkompatibilitaet(db: Session, mandate: Mandate) -> dict[str, Any]:
    """Liest goal_achievability_json aus aktueller TA. Wenn keine TA oder
    keine Goal-Daten: nicht_beurteilbar.

    U-18: nutzt _cached_current_ta (kein eigener DB-Roundtrip).
    """
    from services.optimizer.goal_attribution import is_individual_goal_row

    ta = _cached_current_ta(db, mandate)
    gate = _cached_projection_gate(db, mandate)
    if ta is not None and _allocation_projection_hidden(db, mandate):
        # MC-CONTEXT-001: keine Ampel aus einer veralteten Zielerreichung.
        return _verdict(
            "Zielkompatibilität", "nicht_beurteilbar",
            gate.note,
            "Strategie neu berechnen.",
        )
    if ta is None or not getattr(ta, "goal_achievability_json", None):
        return _verdict(
            "Zielkompatibilität", "nicht_beurteilbar",
            "Keine Zielerreichungs-Daten verfügbar.",
            "Anlagestrategie mit Monte-Carlo-Simulation berechnen.",
        )
    monte_carlo = _report_strategy_monte_carlo(db, mandate)
    rows, _plan_row = _load_goal_achievability_view(ta, monte_carlo)
    if rows and monte_carlo is None:
        # mcq3 (B1): gesperrter Faecher -> keine Zielzahl, auch keine gespeicherte
        # Optimierer-Warnung als Ersatz; Grund wie im Faecher-Hinweis.
        return _verdict(
            "Zielkompatibilität", "nicht_beurteilbar",
            str(_cached_fan_section(db, mandate)[0].get("note") or "") or "Keine Prognose verfügbar.",
            "Grund beheben, danach Bericht neu erstellen.",
        )
    if not rows:
        return _verdict(
            "Zielkompatibilität", "nicht_beurteilbar",
            "Zielerreichungs-Daten leer oder ungültig.",
            "Anlagestrategie neu berechnen.",
        )
    # GOAL-ACHIEVABILITY-ATTRIBUTION-001: eine Altbewertung ohne Scope ist ein
    # gemeinsamer Planwert je Zeile -- sie kann ein hartes Ziel rot melden,
    # obwohl ein tiefer priorisiertes Ziel die Ursache ist (Audit, Wirkung 5).
    if not all(is_individual_goal_row(r) for r in rows):
        return _verdict(
            "Zielkompatibilität", "nicht_beurteilbar",
            "Die gespeicherte Zielerreichung stammt aus einer Altbewertung "
            "ohne Zuordnung nach Priorität.",
            "Anlagestrategie neu berechnen.",
        )
    # AR-1: Engine (services/optimizer/objective.py:_PRIMARY_HARDNESS_KEYS) behandelt
    # SOWOHL "hart" ALS AUCH "primär"/"primaer" als penalty-tragende (bindende) Ziele
    # und persistiert sie via _display_hardness als "hart"/"primär". Der Report flaggte
    # bisher nur ("hart","hard") rot — ein nicht erreichbares primäres Ziel blieb damit
    # unauffällig, obwohl es in der Optimierung bindend ist. Kanonisches Set spiegeln.
    _PRIMARY_HARDNESS = ("hart", "hard", "primaer", "primär", "primary")
    # P5c Fixrunde 1 / N-933-03 (CTO): es gilt die vorsichtigste verfuegbare
    # Information je Ziel. Der M-3-Status traegt den gespeicherten Optimierer-
    # Status bereits in sich (conservative_goal_status); ist M-3 nicht bewertbar,
    # zaehlt eine gespeicherte Warnung ("nicht_erreichbar"/"knapp") trotzdem.
    # Eine gespeicherte Entwarnung ("erreichbar") ohne M-3 ist kein Gruen.
    stored = {str(r.get("goal_id")): str(r.get("status") or "").lower()
              for r in _stored_goal_rows(ta) if r.get("goal_id") and is_individual_goal_row(r)}
    n_hart_unreachable = n_weich_unreachable = n_knapp = n_open = 0
    for r in rows:
        if not isinstance(r, dict):
            continue
        m3 = str(r.get("status", "")).lower()
        known = [m3] if m3 in ("erreichbar", "knapp", "nicht_erreichbar") else []
        saved = stored.get(str(r.get("goal_id") or ""), "")
        if saved in ("knapp", "nicht_erreichbar"):
            known.append(saved)
        if "nicht_erreichbar" in known:
            if str(r.get("hardness", "")).strip().lower() in _PRIMARY_HARDNESS:
                n_hart_unreachable += 1
            else:
                n_weich_unreachable += 1
        elif "knapp" in known:
            n_knapp += 1
        elif m3 != "erreichbar":
            n_open += 1
    open_note = (f" Für {n_open} weitere(s) Ziel(e) liegt keine bewertbare Zielerreichung vor."
                 if n_open else "")
    if n_hart_unreachable > 0:
        return _verdict(
            "Zielkompatibilität", "rot",
            f"{n_hart_unreachable} bindend (hart/primär) definiertes Ziel nicht erreichbar.{open_note}",
            "Zieldefinition oder Anlagestrategie anpassen.",
        )
    if n_weich_unreachable > 0:
        return _verdict(
            "Zielkompatibilität", "gelb",
            f"{n_weich_unreachable} weich definierte(s) Ziel(e) nicht erreichbar.{open_note}",
            "Zieldefinition, Priorität oder Anlagestrategie besprechen.",
        )
    if n_knapp > 0:
        return _verdict(
            "Zielkompatibilität", "gelb",
            f"{n_knapp} Ziel(e) knapp erreichbar.{open_note}",
            "Reserven oder Beitragsdisziplin diskutieren.",
        )
    # P5c / N-930-01: fail-closed -- "komfortabel erreicht" nur, wenn jedes Ziel
    # laut M-3 "erreichbar" ist (nicht bewertbar/nicht beurteilbar/ausserhalb
    # Horizont sind keine Erreichbarkeitsaussage).
    if n_open > 0:
        return _verdict(
            "Zielkompatibilität", "nicht_beurteilbar",
            f"Für {n_open} Ziel(e) liegt keine bewertbare Zielerreichung vor.",
            "Anlagestrategie neu berechnen.",
        )
    return _verdict(
        "Zielkompatibilität", "gruen",
        "Alle definierten Ziele werden komfortabel erreicht.",
        "Keine Massnahme erforderlich.",
    )


# ---------------------------------------------------------------------------
# Sektionen 8-10: Visualisierungs-Daten (gleicher Bauplan: IST | SOLL | Drift)
# ---------------------------------------------------------------------------

# Stabile Reihenfolge der Bucket-Keys für Sektion 8 — entspricht Spec §7.
_ASSET_ALLOCATION_ORDER: tuple[tuple[str, str], ...] = (
    ("liquidity",   "Liquidität"),
    ("bonds",       "Obligationen"),
    ("equities",    "Aktien"),
    ("real_estate", "Immobilien"),
    ("alternatives", "Alternative Anlagen"),
)

# Stabile Reihenfolge der Berichts-Währungs-Kategorien für Sektion 9.
_CURRENCY_DISPLAY_ORDER: tuple[str, ...] = (
    "CHF", "USD", "EUR", "GBP", "JPY", "EM FX", "Andere",
)
# EM-FX Bucket fasst Schwellenländer-Währungen zusammen
_EM_FX_CODES: frozenset[str] = frozenset({
    "BRL", "MXN", "INR", "CNY", "ZAR", "IDR", "TRY", "RUB",
    "ARS", "PHP", "MYR", "THB", "PLN", "HUF", "CZK", "TWD", "KRW", "CLP",
})

# Stabile Reihenfolge der Wirtschaftssektoren (Schluessel der Produktdaten) fuer
# Sektion 10, plus Sammelkategorie fuer Schluessel ausserhalb dieser Liste.
_SECTOR_ORDER: tuple[str, ...] = (
    "Information Technology",
    "Financials",
    "Industrials",
    "Health Care",
    "Consumer Discretionary",
    "Consumer Staples",
    "Energy",
    "Utilities",
    "Materials",
    "Real Estate",
    "Communication Services",
)


def _build_asset_allocation(
    dc: dict[str, Any],
    *,
    notes: Any | None = None,
    ist_basiert_auf_soll: bool = False,
) -> dict[str, Any]:
    """Sektion 8 — Asset Allocation. IST | SOLL | Drift pro Anlageklasse.

    Sprint U-P28 PR B: `notes.aa_anmerkungen` überschreibt den Auto-Drift-
    Text falls vom Berater gepflegt.
    """
    buckets = dc.get("buckets") or {}
    ist_bps: dict[str, int] = {}
    soll_bps: dict[str, int] = {}
    drift_bps: dict[str, int] = {}
    items: list[dict[str, Any]] = []
    for key, label in _ASSET_ALLOCATION_ORDER:
        b = buckets.get(key) or {}
        i = int(b.get("ist_bps", 0) or 0)
        s = int(b.get("soll_bps", 0) or 0)
        ist_bps[label] = i
        soll_bps[label] = s
        drift_bps[label] = i - s
        items.append({
            "key": key,
            "label": label,
            "ist_bps": i,
            "soll_bps": s,
            "drift_bps": i - s,
            "band_min_bps": int(b.get("band_min_bps", 0) or 0),
            "band_max_bps": int(b.get("band_max_bps", 0) or 0),
            "in_band": b.get("in_band"),
        })
    if ist_basiert_auf_soll:
        # KN4-B / E2E4-04: ein (teilweise) aus Zielbetraegen abgeleitetes IST wird
        # nie als "IST" gedruckt -- nur SOLL und der Hinweis.
        _hide_derived_ist(items)
    default_anm = _default_anmerkungen_asset_allocation(items)
    anmerkungen = _override_or_default(
        getattr(notes, "aa_anmerkungen", None) if notes is not None else None,
        default_anm,
    )
    # Kontrollrunde 2026-09-20: dieselbe Staleness wie in _check_asset_
    # allocation (Sektion 7) -- SOLL/Band-Werte hier stammen aus einer
    # TargetAllocation, die nicht mehr zum aktuellen Risikoprofil passt.
    # Berater-Anmerkungen ueberschreiben normalerweise den Auto-Text; der
    # Staleness-Hinweis wird davon unabhaengig IMMER vorangestellt, damit er
    # nicht versehentlich durch eine gepflegte Anmerkung verdeckt wird.
    target_allocation_stale = bool(dc.get("target_allocation_stale"))
    if target_allocation_stale:
        # STALE-ALLOCATION-HIDE-TARGETS-001 (Owner-Entscheid 2026-10-14):
        # die alten Zielzahlen werden NICHT mehr neben dem Hinweis gezeigt,
        # sondern ausgeblendet. Auto-Drift-Text und Berater-Anmerkung
        # beziehen sich auf genau diese alten Ziele -> nur der Hinweis.
        hinweis = _stale_allocation_hinweis(dc) + " Strategie neu berechnen."
        hide_ist = bool(ist_basiert_auf_soll)  # IST = alte Empfehlungswerte
        for it in items:
            it["soll_bps"] = None
            it["drift_bps"] = None
            it["band_min_bps"] = None
            it["band_max_bps"] = None
            it["in_band"] = None
            if hide_ist:
                it["ist_bps"] = None
        return {
            "items": items,
            "ist_bps": None if hide_ist else ist_bps,
            "soll_bps": None,
            "drift_bps": None,
            "ist_basiert_auf_soll": bool(ist_basiert_auf_soll),
            "target_allocation_stale": True,
            "soll_ausgeblendet": True,
            "staleness_hinweis": hinweis,
            "anmerkungen": hinweis,
        }
    return {
        "items": items,
        "ist_bps": None if ist_basiert_auf_soll else ist_bps,
        "soll_bps": soll_bps,
        "drift_bps": None if ist_basiert_auf_soll else drift_bps,
        "ist_basiert_auf_soll": bool(ist_basiert_auf_soll),
        "target_allocation_stale": False,
        "soll_ausgeblendet": False,
        "staleness_hinweis": None,
        "anmerkungen": anmerkungen,
    }


def _build_risikowaehrungen(
    dc: dict[str, Any],
    *,
    notes: Any | None = None,
    ist_basiert_auf_soll: bool = False,
) -> dict[str, Any]:
    """Sektion 9 — Risikowährungen. Aggregiert raw FX-Exposures in die
    7 Berichts-Kategorien (CHF, USD, EUR, GBP, JPY, EM FX, Andere).

    Sprint U-P28 PR B: `notes.waehrungen_erklaerung` überschreibt den
    Auto-CHF-Anteil-Text falls vom Berater gepflegt.
    """
    ist = _aggregate_fx_into_display_buckets(
        dc.get("currency_exposure_bps") or {}
    )
    soll = _aggregate_fx_into_display_buckets(
        dc.get("soll_currency_exposure_bps") or {}
    )
    items: list[dict[str, Any]] = []
    display_codes = _CURRENCY_DISPLAY_ORDER + (
        (UNASSIGNED_EXPOSURE_KEY,) if (ist.get(UNASSIGNED_EXPOSURE_KEY) or soll.get(UNASSIGNED_EXPOSURE_KEY)) else ())
    for code in display_codes:
        i = int(ist.get(code, 0) or 0)
        s = int(soll.get(code, 0) or 0)
        items.append({
            "label": code,
            "ist_bps": i,
            "soll_bps": s,
            "drift_bps": i - s,
        })
    if dc.get("target_allocation_stale"):
        # STALE-ALLOCATION-HIDE-TARGETS-001 (CIO-Entscheid, Nachtrag
        # Sektion 9): die SOLL-Waehrungs-Exposures stammen aus der alten
        # Empfehlung -> ausblenden wie Sektion 8, nur der Hinweis.
        hinweis = _stale_allocation_hinweis(dc) + " Strategie neu berechnen."
        _hide_stale_exposure_items(items)
        return {
            "items": items,
            "ist_bps": None,
            "soll_bps": None,
            "drift_bps": None,
            "ist_basiert_auf_soll": bool(ist_basiert_auf_soll),
            "target_allocation_stale": True,
            "soll_ausgeblendet": True,
            "staleness_hinweis": hinweis,
            "erklaerung": hinweis,
        }
    if ist_basiert_auf_soll:
        # KN4-B / E2E4-04: ein (teilweise) aus Zielbetraegen abgeleitetes IST wird
        # nie als "IST" gedruckt -- nur SOLL und der Hinweis.
        _hide_derived_ist(items)
    default_erkl = _hidden_ist_note(dc) if ist_basiert_auf_soll else _default_erklaerung_waehrungen(items)
    erklaerung = _override_or_default(
        getattr(notes, "waehrungen_erklaerung", None) if notes is not None else None,
        default_erkl,
    )
    return {
        "items": items,
        "ist_bps": None if ist_basiert_auf_soll else {it["label"]: it["ist_bps"] for it in items},
        "soll_bps": {it["label"]: it["soll_bps"] for it in items},
        "drift_bps": None if ist_basiert_auf_soll else {it["label"]: it["drift_bps"] for it in items},
        "ist_basiert_auf_soll": bool(ist_basiert_auf_soll),
        "target_allocation_stale": False,
        "soll_ausgeblendet": False,
        "staleness_hinweis": None,
        "erklaerung": erklaerung,
    }


_DERIVED_IST_NOTE = (
    "Der IST-Vergleich ist nicht beurteilbar: Der Bestand je Titel der Empfehlung "
    "ist nicht vollständig erfasst."
)


def _hidden_ist_note(dc: dict[str, Any]) -> str:
    """H-306 AUD-DC-09: ausgeblendetes IST hat zwei Gruende -- (teilweise) aus
    Zielbetraegen abgeleitet (_DERIVED_IST_NOTE) oder ein erfasstes Depot mit
    nicht bewertbaren Titeln (eigener Hinweis des Depotchecks mit Teilbestand)."""
    if dc.get("ist_bewertung_status") == "unvollstaendig" and dc.get("ist_bewertung_hinweis"):
        return str(dc["ist_bewertung_hinweis"])
    return _DERIVED_IST_NOTE


def _hide_derived_ist(items: list[dict[str, Any]]) -> None:
    """KN4-B / E2E4-04: IST (teilweise) aus Zielbetraegen -> IST, Drift und
    Bandstatus "nicht beurteilbar" (None); SOLL bleibt sichtbar."""
    for it in items:
        it["ist_bps"] = None
        it["drift_bps"] = None
        if "in_band" in it:
            it["in_band"] = None


def _hide_stale_exposure_items(items: list[dict[str, Any]]) -> None:
    """STALE-ALLOCATION-HIDE-TARGETS-001 (Sektion 9/10): nullt IST, SOLL
    und Drift je Item. Anders als in Sektion 8 auch den IST: die Waehrungs-
    und Sektor-Exposures werden ueber die RecommendationPositions der
    Empfehlung zur veralteten Allokation aggregiert, und fehlende Ist-
    Betraege fuellt der Depot-Check mit deren target_amount auf -- der
    Report-Flag ist_basiert_auf_soll erkennt das nicht in jedem Pfad
    (client_facing loest den Run anders auf als der Depot-Check)."""
    for it in items:
        it["ist_bps"] = None
        it["soll_bps"] = None
        it["drift_bps"] = None


def _build_branchen(
    dc: dict[str, Any],
    *,
    notes: Any | None = None,
    equity_sector_context: dict[str, Any] | None = None,
    ist_basiert_auf_soll: bool = False,
) -> dict[str, Any]:
    """Sektion 10 — Diversifikation Branchen. Feste Sektor-Reihenfolge +
    Sammelkategorie «Übrige» für Schlüssel ausserhalb der Liste; Anzeigenamen
    deutsch über core.customer_terms.sector_label (H-306 rest2).

    Sprint U-P28 PR B: `notes.branchen_analyse` überschreibt die Auto-
    Sektor-Drift-Analyse falls vom Berater gepflegt.
    """
    if equity_sector_context is None:
        ist_raw = dc.get("sector_exposure_bps") or {}
        soll_raw = dc.get("soll_sector_exposure_bps") or {}
        anteil_aktien_bps = 0
    else:
        ist_raw = equity_sector_context.get("ist") or {}
        soll_raw = equity_sector_context.get("soll") or {}
        anteil_aktien_bps = int(equity_sector_context.get("anteil_aktien_bps", 0) or 0)
    items: list[dict[str, Any]] = []
    covered_keys: set[str] = set()
    for sector in _SECTOR_ORDER:
        i = int(ist_raw.get(sector, 0) or 0)
        s = int(soll_raw.get(sector, 0) or 0)
        covered_keys.add(sector)
        items.append({
            "label": sector_label(sector),
            "ist_bps": i,
            "soll_bps": s,
            "drift_bps": i - s,
        })
    # Restliche Sektoren (ausserhalb der festen Liste) in einer Sammel-Kategorie;
    # H-306 AUD-DC-01: «nicht zugeordnet» (ohne Sektordaten) bleibt eine eigene Zeile.
    covered_keys.add(UNASSIGNED_EXPOSURE_KEY)
    other_ist = sum(
        int(v or 0) for k, v in ist_raw.items() if k not in covered_keys
    )
    other_soll = sum(
        int(v or 0) for k, v in soll_raw.items() if k not in covered_keys
    )
    if other_ist > 0 or other_soll > 0:
        items.append({
            "label": "Übrige",
            "ist_bps": other_ist,
            "soll_bps": other_soll,
            "drift_bps": other_ist - other_soll,
        })
    open_ist = int(ist_raw.get(UNASSIGNED_EXPOSURE_KEY, 0) or 0)
    open_soll = int(soll_raw.get(UNASSIGNED_EXPOSURE_KEY, 0) or 0)
    if open_ist > 0 or open_soll > 0:
        items.append({
            "label": UNASSIGNED_EXPOSURE_KEY,
            "ist_bps": open_ist,
            "soll_bps": open_soll,
            "drift_bps": open_ist - open_soll,
        })
    if dc.get("target_allocation_stale"):
        # STALE-ALLOCATION-HIDE-TARGETS-001 (CIO-Entscheid, Nachtrag
        # Sektion 10): Sektor-Exposures der alten Empfehlung ausblenden,
        # inkl. Aktienanteil ("basiert auf X % Aktien-Allokation"), der aus
        # denselben Empfehlungspositionen stammt.
        hinweis = _stale_allocation_hinweis(dc) + " Strategie neu berechnen."
        _hide_stale_exposure_items(items)
        return {
            "items": items,
            "ist_bps": None,
            "soll_bps": None,
            "drift_bps": None,
            "anteil_aktien_bps": None,
            "hinweis": None,
            "ist_basiert_auf_soll": bool(ist_basiert_auf_soll),
            "target_allocation_stale": True,
            "soll_ausgeblendet": True,
            "staleness_hinweis": hinweis,
            "analyse": hinweis,
        }
    if ist_basiert_auf_soll:
        # KN4-B / E2E4-04: ein (teilweise) aus Zielbetraegen abgeleitetes IST wird
        # nie als "IST" gedruckt -- nur SOLL und der Hinweis.
        _hide_derived_ist(items)
    default_analyse = _hidden_ist_note(dc) if ist_basiert_auf_soll else _default_analyse_branchen(
        items, (dc.get("exposure_zuordnung") or {}).get("sector") if equity_sector_context is None
        else equity_sector_context.get("zuordnung"))
    analyse = _override_or_default(
        getattr(notes, "branchen_analyse", None) if notes is not None else None,
        default_analyse,
    )
    return {
        "items": items,
        "ist_bps": None if ist_basiert_auf_soll else {it["label"]: it["ist_bps"] for it in items},
        "soll_bps": {it["label"]: it["soll_bps"] for it in items},
        "drift_bps": None if ist_basiert_auf_soll else {it["label"]: it["drift_bps"] for it in items},
        "anteil_aktien_bps": anteil_aktien_bps,
        "hinweis": _sector_basis_note(anteil_aktien_bps),
        "ist_basiert_auf_soll": bool(ist_basiert_auf_soll),
        "target_allocation_stale": False,
        "soll_ausgeblendet": False,
        "staleness_hinweis": None,
        "analyse": analyse,
    }


def _aggregate_fx_into_display_buckets(
    raw_fx: Mapping[str, int],
) -> dict[str, int]:
    """Mappt Roh-Currency-Codes auf die 7 Berichts-Kategorien.
    Alles ausser CHF/USD/EUR/GBP/JPY/EM landet in „Andere"."""
    if not raw_fx:
        return {}
    out: dict[str, int] = {code: 0 for code in _CURRENCY_DISPLAY_ORDER}
    for code, value in raw_fx.items():
        amount = int(value or 0)
        if amount <= 0:
            continue
        if code == UNASSIGNED_EXPOSURE_KEY:
            # H-306 AUD-DC-01: ohne Waehrungsangabe -- eigene Zeile, nicht «Andere».
            out[UNASSIGNED_EXPOSURE_KEY] = out.get(UNASSIGNED_EXPOSURE_KEY, 0) + amount
            continue
        normalized = str(code or "").strip().upper()
        if normalized in {"CHF", "USD", "EUR", "GBP", "JPY"}:
            out[normalized] += amount
        elif normalized in _EM_FX_CODES:
            out["EM FX"] += amount
        else:
            out["Andere"] += amount
    return out


def _default_anmerkungen_asset_allocation(items: list[dict[str, Any]]) -> str:
    """Generisch-neutrale Default-Anmerkung. Berater überschreibt später."""
    out_of_band = [
        it["label"] for it in items
        if it.get("in_band") is False
    ]
    if not out_of_band and any(it.get("in_band") is None for it in items):
        # H-172 / KN4-B: ohne bewertbares IST keine Bandaussage.
        return (
            "Die Einhaltung der Toleranzbänder kann nicht beurteilt werden: "
            "Der Bestand je Titel der Empfehlung ist nicht vollständig erfasst."
        )
    if not out_of_band:
        return (
            "Die aktuelle Allokation liegt innerhalb der definierten "
            "Toleranzbänder. Es besteht aus Sicht der strategischen "
            "Allokation kein unmittelbarer Handlungsbedarf."
        )
    return (
        "Folgende Anlageklassen liegen ausserhalb des Toleranzbandes: "
        + ", ".join(out_of_band)
        + ". Eine Eignungsprüfung im Rahmen des Rebalancings ist sinnvoll."
    )


def _default_erklaerung_waehrungen(items: list[dict[str, Any]]) -> str:
    """Neutrale Erklärung mit Bezug auf CHF-Heimatanteil."""
    chf = next((it for it in items if it["label"] == "CHF"), None)
    if chf is None or chf["ist_bps"] == 0:
        return (
            "Die Währungsstruktur kann nicht beurteilt werden, solange "
            "keine Produkt-Währungs-Exposures gepflegt sind."
        )
    return (
        f"Der CHF-Anteil beträgt {format_bps_as_pct(chf['ist_bps'])}. "  # H-326: wie die Zeile (half-up)
        "Fremdwährungs-Exposure wirkt auf Volatilität und Kaufkraft. "
        "Eine Absicherung kann je nach Anlagehorizont und "
        "Liquiditätsbedarf sinnvoll sein."
    )


def _sector_basis_note(anteil_aktien_bps: int) -> str:
    if anteil_aktien_bps <= 0:
        return (
            "Sektor-Verteilung basiert auf Aktien-Positionen. "
            "Aktuell sind keine Aktien-Positionen mit Sektor-Daten vorhanden."
        )
    return (
        "Sektor-Verteilung basiert auf "
        f"{format_bps_as_pct(anteil_aktien_bps)} Aktien-Allokation."
    )


def _default_analyse_branchen(items: list[dict[str, Any]], assignment: dict[str, int] | None = None) -> str:
    """Hebt grösste Sektor-Übergewichtung hervor (institutionell-knapp)."""
    if not items or all(it["ist_bps"] == 0 for it in items):
        return (
            "Die Sektor-Struktur kann nicht beurteilt werden, solange "
            "keine Produkt-Sektor-Exposures gepflegt sind."
        )
    # H-310b A2: unter der Abdeckungsschwelle keine Ueber-/Untergewichtsaussage
    # (dieselbe Regel wie die Depotcheck-Hinweise), mit Grund.
    # C-H333-09: Schwelle aus den ungerundeten Betraegen; ohne sie (Altdaten)
    # die Untergrenze der gerundeten Quote, nie die gerundete Quote selbst.
    if not assignment or int(assignment.get("gesamt") or 0) <= 0:
        unassigned = sum(int(it.get("ist_bps") or 0) for it in items if it["label"] == UNASSIGNED_EXPOSURE_KEY)
        assignment = assignment_from_coverage_bps(max(0, 10000 - unassigned))
    if not coverage_reaches_statement_minimum(assignment):
        return coverage_block_note("Sektoren der Aktien", assignment)
    # H-306 AUD-DC-01: «nicht zugeordnet» ist kein Sektor und keine Abweichung.
    drift_sorted = sorted((it for it in items if it["label"] != UNASSIGNED_EXPOSURE_KEY),
                          key=lambda it: -abs(it["drift_bps"])) or [{"label": "", "drift_bps": 0}]
    top = drift_sorted[0]
    if abs(top["drift_bps"]) < 500:
        return (
            "Die Sektor-Verteilung folgt im Wesentlichen der "
            "Zielstruktur. Es bestehen keine wesentlichen Klumpen."
        )
    direction = "Übergewicht" if top["drift_bps"] > 0 else "Untergewicht"
    label = top["label"]
    # H-326 A4: die Zahl ist die Abweichung der angezeigten Quoten (wie die Zeile).
    drift_pp = format_pp_difference_bps(top.get("ist_bps") or 0, top.get("soll_bps") or 0)
    drift_pp = drift_pp.lstrip("+-").removesuffix(" Pp")
    return (
        f"Grösste Abweichung im Sektor {label}: "
        f"{direction} von {drift_pp} Prozentpunkten "
        "gegenüber der Zielstruktur. Sektor-Balance prüfen."
    )


# ---------------------------------------------------------------------------
# Sektionen 10-12
# ---------------------------------------------------------------------------

def _build_goal_based_investing(db: Session, mandate: Mandate) -> dict[str, Any]:
    """Sektion 11 — Goal-Based Investing.

    Liest goal_achievability aus aktueller TA. MC-Pfade (p5/p50/p75 über Zeit)
    sind heute nicht persistiert — Resultat-Struktur enthält dafür einen
    `data_pending`-Flag, damit die UI einen Platzhalter rendern kann statt
    eines leeren Charts.

    Goal-Achievement-Score wird aus den Wahrscheinlichkeiten der einzelnen
    Goals abgeleitet (gewichteter Durchschnitt, gewichtet mit `weight_bps`
    falls vorhanden — sonst gleichgewichtet).

    U-18: TA + Goals aus call-scoped Cache.
    """
    ta = _cached_current_ta(db, mandate)
    # GOAL-ACHIEVABILITY-ATTRIBUTION-001: Zielzeilen (priorisiert) und die
    # EINE Plan-Solvenz getrennt -- der gemeinsame Wert wird nie als
    # Zielzeile ausgegeben.
    monte_carlo = _report_strategy_monte_carlo(db, mandate)
    rows, plan_row = _load_goal_achievability_view(ta, monte_carlo)

    # Goal-Metadaten ergänzen (Label, Ziel-Datum) aus Goal-Tabelle, falls
    # die persistierte JSON-Zeile keinen Namen mitbringt.
    goal_rows = _cached_active_goals(db, mandate)
    goal_by_id = {str(g.id): g for g in goal_rows}
    # R-00d (H-307 Q4): Fehlbetrag je Ziel aus dem gespeicherten Snapshot der
    # Soll-Allokation (dieselbe Quelle wie App und Anlagestrategie-PDF).
    # mcq3 (B1): ohne Simulation (gesperrter Faecher) kein Fehlbetrag -- auch kein
    # Optimierer-Eintrag eines Altbestands (fail-closed wie die Zielzeile).
    shortfall = _stored_goal_shortfall(ta, monte_carlo) if monte_carlo is not None else {}

    goals: list[dict[str, Any]] = []
    if not rows and goal_rows:
        staleness = _goal_section_staleness(db, mandate)
        for meta in goal_rows:
            target_amount = _goal_target_value_rappen(meta)
            goals.append({
                "goal_id": str(getattr(meta, "id", "") or ""),
                "label": str(getattr(meta, "label", "") or "") or "—",
                "goal_type": str(getattr(meta, "goal_type", "") or ""),
                "target_amount_rappen": target_amount,
                "target_return_bps": _goal_target_return_bps(meta),
                "target_value_mode": _goal_value_mode(meta),  # H-311 WM-17
                **_goal_value_fields(meta, None if staleness["target_allocation_stale"]
                                     else shortfall.get(str(getattr(meta, "id", "") or ""))),
                "target_date": str(getattr(meta, "target_date", "") or ""),
                "hardness": str(getattr(meta, "hardness", "") or ""),
                "probability_bps": None,
                "probability": None,
                # P5c / N-930-01: ohne M-3 "nicht bewertbar" (fail-closed).
                **goal_status_display(GOAL_STATUS_NOT_ASSESSABLE),
                # Formgleichheit mit dem Pfad unten: driften die beiden
                # Rueckgabeformen auseinander, laeuft ein Konsument genau im
                # Datenlueckenfall in einen KeyError.
                "outside_simulation_horizon": False,
                "evaluation_note": expense_goal_advisory_basis_note(meta),
                "evaluation_scope": "data_pending",
                "funding_rank": None,
                "failure_event_id": None,
                "failure_event_distribution": None,
                "failure_cause_summary": None,
                "failure_evidence_status": "unavailable",
                "goal_shortfall": (None if staleness["target_allocation_stale"]
                                   else shortfall.get(str(getattr(meta, "id", "") or ""))),
            })
            _bind_goal_value_display(goals[-1], mandate)
        return {
            "goals": goals,
            # MC-CONTEXT-001 (PR #663): keine Bewertung = nicht verfuegbar,
            # nie eine gemessene 0 %.
            "goal_achievement_score_bps": None,
            "goal_achievement_score_probability": None,
            "plan_solvency": None,
            "monte_carlo_paths": _bind_span_marks(goals, _build_monte_carlo_paths_section(db, mandate)),
            "shortfall_note": goal_shortfall_note((g["goal_shortfall"] for g in goals), target_column=False),  # R-00d
            **staleness,
        }

    for r in rows:
        gid = str(r.get("goal_id", "") or "")
        meta = goal_by_id.get(gid)
        probability = None if r.get("probability") is None else float(r.get("probability"))  # 0..1; mcq3 (B1): None = keine Zahl
        # H301-02: ausserhalb Horizont = nicht bewertet -> None, nie 0 %.
        shown_probability = (None if probability is None or r.get("outside_simulation_horizon")
                              or r.get("status") == "ausserhalb_horizont" else probability)
        # Goal-Typ-spezifisches Zielmass: Vermögensziele nutzen
        # target_wealth_rappen, Cashflow-/Pension-Ziele target_amount_rappen,
        # Rendite-Ziele target_return_bps (= None hier, da kein Rappen-Wert).
        target_amount = _goal_target_value_rappen(meta) if meta is not None else 0
        goals.append({
            "goal_id": gid,
            "label": str(
                r.get("label")
                or (getattr(meta, "label", "") if meta else "")
                or "—"
            ),
            "goal_type": str(getattr(meta, "goal_type", "") or ""),
            "target_amount_rappen": target_amount,
            # H-318c: Renditeziel zeigt seine Zielrendite statt «CHF 0».
            "target_return_bps": _goal_target_return_bps(meta),
            "target_value_mode": _goal_value_mode(meta),  # H-311 WM-17
            **_goal_value_fields(meta, shortfall.get(gid)),  # Offen-P2-1
            "target_date": str(getattr(meta, "target_date", "") or ""),
            "hardness": str(r.get("hardness", "") or ""),
            # H301-02: ausserhalb Horizont = nicht bewertet -> None, nie 0 %.
            "probability_bps": _probability_bps(shown_probability),
            # mcq4 (N5): exakter Wert = Quelle DER Anzeige (format_probability), bps daraus.
            "probability": shown_probability,
            # P5c / N-930-01: M-3-Status der kanonischen Zeile samt Wort/Farbe.
            "status": str(r.get("status", "") or GOAL_STATUS_NOT_ASSESSABLE),
            **goal_status_fields(r),
            # GOAL-OUTSIDE-HORIZON-001 (2026-10-12): mitgefuehrt, damit ein
            # Konsument die 0 % NICHT als Messung liest. Der Optimizer meldet
            # fuer ein Ziel, dessen Zahlungsplan komplett hinter dem Horizont
            # liegt, 0 statt der frueheren -- erfundenen -- 100 %; das ist
            # Parity zum MC-Kanal, aber eine Konvention mit Offenlegung, kein
            # Messergebnis. Ohne dieses Feld waere "nicht bewertet" von
            # "bewertet und aussichtslos" nicht unterscheidbar.
            "outside_simulation_horizon": bool(
                r.get("outside_simulation_horizon") or False
            ),
            # A-7 Auflage (Codex H-291, #1050): der Hinweis zur Bewertungsbasis
            # steht im konsumierten Kundenkanal (Bericht/PDF), nicht nur im
            # Engine-Payload. Zahlen unveraendert.
            # mcq2 (A1 Pkt. 3): Hinweis bei knappem Entscheid (Optimierung und
            # Nachbewertung stufen verschieden ein), Text aus core.customer_terms.
            "evaluation_note": " ".join(part for part in (
                expense_goal_advisory_basis_note(meta) if meta is not None else None,
                r.get("status_reevaluation_note"),
            ) if part) or None,
            # GOAL-ACHIEVABILITY-ATTRIBUTION-001: was die Zahl bedeutet.
            # `priority_funded` = Zielerreichung nach Prioritaet;
            # `legacy_aggregate_unknown` = Altbewertung, keine Ampel.
            "evaluation_scope": str(r.get("evaluation_scope") or ""),
            "funding_rank": (
                int(r["funding_rank"])
                if isinstance(r.get("funding_rank"), int)
                else None
            ),
            "failure_event_id": r.get("failure_event_id"),
            # GOAL-FAILURE-DISTRIBUTION-REPORT-001: volle Ursachenverteilung
            # (Engine v10) + kompakte Kundengruppen; None bei Altbestand
            # oder nicht deutbarer Verteilung -> keine Anzeige.
            **_failure_cause_fields(r),
            # R-00d: gespeicherter Fehlbetrag (None = kein Snapshot fuer das Ziel).
            "goal_shortfall": shortfall.get(gid),
            "tau": r.get("tau"),  # zielwk2 (CIO 5): Zielniveau = Statusschwelle
        })
        _bind_goal_value_display(goals[-1], mandate)
    # AR-2: Score aus dem geteilten Helper (single source of truth, identisch zur
    # Key-Metric-Karte). MC-CONTEXT-001 (Codex-Closure-Review PR #663): None
    # (Gate ausgeblendet / keine bewertbaren Goals) bleibt None -- "nicht
    # verfuegbar" ist keine gemessene Erfolgswahrscheinlichkeit von 0 %.
    goal_achievement_score = _compute_goal_achievement_score(db, mandate)
    staleness = _goal_section_staleness(db, mandate)
    if staleness["target_allocation_stale"]:
        # MC-CONTEXT-001: die gespeicherte Zielerreichung gehoert zu einer
        # veralteten Soll-Allokation (anderes Risikoprofil / andere Inputs /
        # anderer Horizont) -> Zeilen bleiben sichtbar, Wahrscheinlichkeiten
        # und Ampeln nicht.
        for goal in goals:
            goal.update(
                probability_bps=None,
                probability=None,
                status="data_pending",
                evaluation_scope="data_pending",
                outside_simulation_horizon=False,
                failure_event_id=None,
                failure_event_distribution=None,
                failure_cause_summary=None,
                failure_evidence_status="unavailable",
                goal_shortfall=None,  # R-00d: veralteter Snapshot wird nicht gezeigt
            )
        plan_row = None
    if monte_carlo is None:
        # mcq3 (B1): ohne Simulation auch keine Ursachenverteilung (Optimierer-Evidenz).
        for goal in goals:
            goal.update(failure_event_id=None, failure_event_distribution=None,
                        failure_cause_summary=None, failure_evidence_status="unavailable")

    return {
        "goals": goals,
        # zielwk2 (CIO 5): Statusschwelle je Härtegrad aus der Zielkennzahl.
        "status_legend": None if staleness["target_allocation_stale"] else status_legend_for_rows(
            [g for g in goals if g.get("evaluation_scope") == "priority_funded"], near_miss_ppm=TAU_UNREACHABLE_PPM),
        "goal_achievement_score_bps": _probability_bps(goal_achievement_score),
        "goal_achievement_score_probability": goal_achievement_score,  # mcq4 (N5)
        # GOAL-ACHIEVABILITY-ATTRIBUTION-001: Plan-Solvenz (alle Ziele
        # gemeinsam) genau EINMAL, nie als Zielzeile.
        "plan_solvency": _plan_solvency_payload(plan_row),
        # U-11 (2026-05-31): echte Monte-Carlo-Pfade via stochastische
        # Engine (services.optimizer.scenario_engine). Bei fehlender TA /
        # CMA / Beratungsvermoegen faellt die Funktion auf data_pending=True
        # mit klarer Begruendung zurueck — UI rendert dann Platzhalter.
        "monte_carlo_paths": _bind_span_marks(goals, _build_monte_carlo_paths_section(db, mandate)),
        # R-00d: Definition, Waehrung, Stand und Bezugsgroesse des Fehlbetrags.
        "shortfall_note": goal_shortfall_note((g["goal_shortfall"] for g in goals), target_column=False),
        **staleness,
    }


def _failure_cause_fields(row: Mapping[str, Any]) -> dict[str, Any]:
    """GOAL-FAILURE-DISTRIBUTION-REPORT-001: Payload-Felder einer Zielzeile."""
    from services.goal_failure_causes import (
        is_bound_to_goal_row,
        normalize_failure_event_distribution,
        summarize_failure_causes,
    )
    from services.optimizer.goal_attribution import is_individual_goal_row

    # Nur zielindividuelle Evidenz (priority_funded) traegt eine
    # zielbezogene Verteilung; Altbewertungen zeigen nichts.
    distribution = (
        normalize_failure_event_distribution(row)
        if is_individual_goal_row(row)
        else None
    )
    # Closure-Review PR #671: nur an dieselbe Zielzeile gebundene, mit
    # primaerem Ereignis/Anteil/Wahrscheinlichkeit widerspruchsfreie Evidenz
    # wird publiziert -- sonst nichts (fail-closed).
    # Der Status bindet nur die Zeile in sich; eine dauerhafte Snapshot-
    # Bindung (Run/Goal-Set/Hash) ist damit NICHT belegt.
    evidence_status = "row_consistent" if distribution is not None else "unavailable"
    fields: dict[str, Any] = {}
    if distribution is not None and not is_bound_to_goal_row(row, distribution):
        distribution = None
        evidence_status = "integrity_mismatch"
        # Widerspruechliches primaeres Ereignis wird ebenfalls nicht
        # publiziert -- kein Consumer darf ein Feld derselben Zeile waehlen.
        fields["failure_event_id"] = None
    fields.update({
        "failure_event_distribution": distribution,
        "failure_cause_summary": summarize_failure_causes(distribution),
        "failure_evidence_status": evidence_status,
    })
    return fields


def _goal_section_staleness(db: Session, mandate: Mandate) -> dict[str, Any]:
    """MC-CONTEXT-001: Staleness-Felder der Sektion 11 (Form wie Sektion 8/13)."""
    gate = _cached_projection_gate(db, mandate)
    hidden = _allocation_projection_hidden(db, mandate)
    return {
        "target_allocation_stale": hidden,
        "staleness_hinweis": gate.note if hidden else None,
    }


def _build_monte_carlo_paths_section(db: Session, mandate: Mandate) -> dict[str, Any]:
    """Faecher der Sektion 11 (einmal je Bericht gerechnet, siehe
    ``_compute_monte_carlo_paths_section``)."""
    return dict(_cached_fan_section(db, mandate)[0])


def _report_strategy_monte_carlo(db: Session, mandate: Mandate) -> dict[str, Any] | None:
    """mcq2 (A1212 A9, A1): die Simulation der Strategie NUR, wenn der Faecher sie
    zeigt (gleiche Sperren: Projektions-Gate, FX-Sperre, Mortalitaet, Stand).
    Kennzahlkarten und Zielzeilen lesen diese eine Quelle."""
    return _cached_fan_section(db, mandate)[1]


def _cached_fan_section(db: Session, mandate: Mandate) -> tuple[dict[str, Any], dict[str, Any] | None]:
    return _aggregator_cache_get(db, ("mc_paths_section", str(mandate.id)),
                                 lambda: _compute_monte_carlo_paths_section(db, mandate))


def _compute_monte_carlo_paths_section(
    db: Session, mandate: Mandate
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """U-11 helper — kapselt die Monte-Carlo-Berechnung fuer Sektion 11.

    Holt die Input-Daten (initial_wealth, horizon) und delegiert an
    services.monte_carlo_paths.compute_quantile_paths. Bei jedem Fehler
    in der Pipeline (z.B. defekte CMA, kein TA) gibt das innere Modul
    ein stabiles data_pending=True-Schema zurueck — wir reichen das
    1:1 durch.

    MC-CONTEXT-001 (Codex-Review PR #645): vorher wurden die Gewichte der
    gespeicherten Soll-Allokation auch dann projiziert, wenn der kanonische
    Payload sie bereits verweigert (neues Risikoprofil, geaenderte Inputs)
    -- unter dem NEUEN Horizont und mit der global aktuellen CMA. Jetzt:
    derselbe Preflight (services.report_projection_gate), bei Drift leere
    Quantile + ``projection_status`` stale/blocked + Hinweis "Strategie neu
    berechnen"; die CMA ist die Snapshot-CMA der Allokation.

    MORT-CHANNEL-001: Mortalitaets-Cutoff aus demselben Resolver wie der
    Solver; Feature aus -> ``mortality_mode="disabled"``, kein Cutoff.

    GOAL-CALENDAR-HORIZON-PARITY-001 / ADR-1b: die Simulation laeuft unter dem
    gespeicherten Bewertungsstichtag der aktuellen Soll-Allokation (Zeitachse,
    Cashflow-Buckets, Zielspalten). Ein Reprint nach dem Jahreswechsel zeigt
    damit dieselbe Aussage wie beim Lauf; Bestand ohne Stichtag: Wanduhr.
    """

    stored = parse_valuation_date(
        getattr(_cached_current_ta(db, mandate), "valuation_date", None)
    )
    if stored is not None and bound_valuation_date_or_none() != stored:
        with bound_valuation_date(stored):
            return _compute_monte_carlo_paths_section(db, mandate)
    from services.monte_carlo_paths import (
        _data_pending_response,
        report_fan_from_artifact,
        report_mc_death_year_index,
        resolve_allocation_cma,
    )
    from services.portfolio_engine import build_target_payload_from_allocation
    from services.mortality.horizon import resolve_mortality_cutoff
    from services.portfolio_engine_mc_simulation import (
        _simulation_horizon_derivation,
    )

    client = _load_client_or_raise(db, mandate)
    # SIM-HORIZON-FROM-RISK-PROFILE-001: derselbe Prognosehorizont wie Solver
    # und Zielanalyse (Risikoprofil / Ziele / Lebenserwartung) statt des
    # frueheren Pensionierungs-Horizonts.
    horizon = _simulation_horizon_derivation(
        [
            goal
            for goal in _cached_active_goals(db, mandate)
            if getattr(goal, "deleted_at", None) is None
        ],
        mandate,
    )
    horizon_years = int(horizon["years"])
    unavailable = {
        "horizon_note": horizon["sentence"],
        "mortality_mode": None,
        "mortality_cutoff_year_index": None,
    }
    # CCX-P3-FX: Startvermoegen, Cashflows und Zufluesse gehen nur ueber EINE
    # gebundene FX-Basis in die Prognose (zeilenweise konvertiert). Fehlt oder
    # veraltet ein Kurs, wird keine Prognose publiziert (typisierter Blocker).
    basis = _cached_report_fx_basis(db, mandate)
    unavailable["amount_currency"] = basis.target_currency
    unavailable["fx_basis_hash"] = basis.fx_basis_hash
    unavailable["valuation_as_of"] = basis.as_of
    try:
        initial_wealth = _compute_beratungsvermoegen_rappen(db, client, mandate)
        _assert_flows_convertible(db, mandate, basis)
    except FxBasisError as exc:
        return (_data_pending_response(horizon_years, None) | unavailable | {
            "amount_currency": None,
            "projection_status": "blocked",
            "reason_code": str(_fx_reason(exc.reason_code)),
            "fx_status": _fx_block_status(exc, basis),
            "note": fx_basis_blocked_text(exc.extra.get("currencies")),  # mcq4 (N9): ohne Reason-Code
        }, None)
    gate = _cached_projection_gate(db, mandate)
    if gate.is_hidden:
        return (_data_pending_response(horizon_years, initial_wealth) | unavailable | {
            "note": gate.note,
            "projection_status": gate.status,
        }, None)
    try:
        mortality_mode, offset_years = resolve_mortality_cutoff(mandate)
    except Exception:  # noqa: BLE001 - aktiviertes Feature: Solver waere fail-closed
        return (_data_pending_response(horizon_years, initial_wealth) | unavailable | {
            "note": (
                "Die Mortalitäts-Simulation ist aktiviert, aber die Angaben "
                "zu Geburtsjahr/Geschlecht sind unvollständig. Bitte Angaben "
                "ergänzen und Strategie neu berechnen."
            ),
            "projection_status": "blocked",
        }, None)
    death_year_index = report_mc_death_year_index(
        offset_years, horizon_years=horizon_years,
    )
    # CCX-P3-FX (eine Simulation): der Faecher ist das Monte-Carlo-Artefakt der
    # Strategie-Payload -- dieselbe Funktion, dieselben (konvertierten) Inputs
    # und derselbe Seed wie die App (GET .../target-allocation/current/payload).
    # Keine zweite, stille Neuberechnung im Bericht.
    try:
        payload = _strategy_payload_for_report(
            db, mandate, build=build_target_payload_from_allocation, resolve_cma=resolve_allocation_cma,
        )
    except ValueError as exc:
        # mcq2 (A10): typisierte Sperre des Kerns (MonteCarloRangeError,
        # reason_code MC_KERNEL_RANGE) mit Kundentext statt Rohmeldung.
        range_blocked = getattr(exc, "reason_code", None) == "MC_KERNEL_RANGE"
        return (_data_pending_response(horizon_years, initial_wealth) | unavailable | {
            "projection_status": "blocked",
            **({"reason_code": "MC_KERNEL_RANGE"} if range_blocked else {}),
            "note": MC_RANGE_BLOCKED_TEXT if range_blocked else str(exc),
        }, None)
    if payload is None or not (payload.get("monte_carlo") or {}).get("target_p50_series_rappen"):
        return (_data_pending_response(horizon_years, initial_wealth) | unavailable | {
            "note": (
                "Keine aktuelle Anlagestrategie hinterlegt — bitte zuerst "
                "die Soll-Allokation berechnen und freigeben."
            ),
        }, None)
    result = report_fan_from_artifact(payload)
    result["projection_status"] = "current"
    result["horizon_note"] = horizon["sentence"]
    # W4-4 (H-314): Planungs-/Vergleichsjahr und Verzehr aus der Payload der
    # Strategie (dieselben Pfade wie der Faecher; App liest dieselbe Stelle).
    result["longevity"] = (payload.get("projection_horizon") or {}).get("longevity")
    result["amount_currency"] = basis.target_currency
    result["fx_basis_hash"] = basis.fx_basis_hash
    result["valuation_as_of"] = basis.as_of
    result["mortality_mode"] = mortality_mode
    result["mortality_cutoff_year_index"] = death_year_index
    return result, payload.get("monte_carlo")


def _assert_flows_convertible(db: Session, mandate: Mandate, basis: Any) -> None:
    """Jeder Cashflow und jeder erfasste Zufluss ist konvertierbar (Waehrung
    belegt, Kurs belegt und frisch) -- sonst FxBasisError. Bewusst auch
    unsichere Zufluesse: ein erfasster Betrag ohne Waehrung ist nie gueltig."""
    for cf in _cached_active_cashflows(db, str(getattr(mandate, "client_id", "") or "")):
        basis.convert(_safe_int(getattr(cf, "amount_rappen", 0)), getattr(cf, "currency", None))
    for inflow in _cached_active_inflows(db, str(mandate.client_id)):
        if getattr(inflow, "mandate_id", None) and str(inflow.mandate_id) != str(mandate.id):
            continue
        basis.convert(_safe_int(getattr(inflow, "amount_rappen", 0)), getattr(inflow, "currency", None))


def _strategy_payload_for_report(
    db: Session, mandate: Mandate, *, build: Any, resolve_cma: Any,
) -> dict[str, Any] | None:
    """Dieselbe Strategie-Payload wie die App (Snapshot-Anker der Soll-Allokation)."""
    ta = _cached_current_ta(db, mandate)
    assessment = _cached_current_ra_is_current(db, mandate)
    if ta is None or assessment is None:
        return None
    # MC-CONTEXT-001: zuerst der CMA-Anker (Altbestand ohne Anker -> blockiert,
    # ohne weitere Query); danach die Policy (Identity-Map, meist schon geladen).
    cma, cma_note = resolve_cma(db, ta)
    if cma is None:
        raise ValueError(cma_note)
    policy = db.get(OptimizerPolicy, ta.policy_id) if ta.policy_id else None
    if policy is None:
        raise ValueError("Die Soll-Allokation referenziert keine verfügbare Optimizer-Policy.")
    return _aggregator_cache_get(
        db, ("strategy_payload", str(mandate.id), str(ta.id)),
        lambda: build(
            db=db, mandate=mandate, allocation=ta, policy=policy, cma=cma,
            assessment=assessment, preferences=None,
        ),
    )


def _compute_beratungsvermoegen_rappen(db: Session, client: Client, mandate: Mandate) -> int:
    """Beratungsvermoegen in der Mandatswaehrung (CCX-P3-FX).

    Jede Position wird zuerst einzeln mit der gebundenen FX-Basis des Berichts
    konvertiert (Provenienz je Zeile: source_currency/source_amount_minor,
    target_currency/converted_amount_minor, fx_rate, fx_source,
    source_observed_at, fx_basis_hash); erst die konvertierten Minor Units
    werden summiert. Fehlt/veraltet ein Kurs, wirft ``basis.convert``
    ``FxBasisError`` (CCX_FX_BASIS_MISSING/_STALE/_MISMATCH) -- keine Summe.
    """
    basis = _cached_report_fx_basis(db, mandate)
    lines = [
        basis.convert(_safe_int(getattr(wp, "current_value_rappen", 0)), getattr(wp, "currency", None))
        for wp in _beratungsvermoegen_positions(db, client)
    ]
    if any(
        line.target_currency != basis.target_currency or line.fx_basis_hash != basis.fx_basis_hash
        or (line.source_currency != line.target_currency and not line.source_observed_at)
        for line in lines
    ):
        raise ValueError("Beratungsvermögen: gemischte oder unbelegte FX-Basis")
    return sum(line.converted_amount_minor for line in lines)


def _beratungsvermoegen_positions(db: Session, client: Client) -> list[Any]:
    # Dieselbe Filterung wie bisher (aktiv, nicht geloescht, Beratungsvermoegen),
    # aus der call-scoped Positionsliste (eine Query je Bericht).
    return [
        wp for wp in _cached_active_positions(db, str(client.id))
        if getattr(wp, "assignment", None) == "Beratungsvermögen"
    ]


def _build_risikoprofilierung(db: Session, mandate: Mandate) -> dict[str, Any]:
    """Sektion 12 — Risikoprofilierung.

    Liest:
    - aktuelle RiskAssessment (Score Risikofähigkeit/-bereitschaft, Override)
    - aktuelle TA für risky_fraction_bps

    Default-Fragen (für UI-Score-Bar-Rendering) sind die 7 Standard-Fragen
    aus der Spec §11 + ihre Mapping zu den persistierten Punkten.

    U-18: RA + TA aus call-scoped Cache.
    """
    ra = _cached_current_ra_is_current(db, mandate)
    ta = _cached_current_ta(db, mandate)

    if ra is None:
        return {
            "risky_fraction_bps": None,
            "risk_capacity_score_x10": None,
            "risk_willingness_score_x10": None,
            "final_score_x10": None,
            "final_profile": "—",
            "display_score_x10": None,
            "display_profile": "—",
            "is_overridden": False,
            "override_reason": None,
            "override_reason_quality_issue": None,
            "questions": _default_risk_questions(),
        }

    is_overridden = bool(_safe_int(getattr(ra, "is_overridden", 0)))
    final_score_x10 = _safe_int(getattr(ra, "final_score_x10", 0))
    final_profile = str(getattr(ra, "final_profile", "") or "—")
    # Kontrollrunde 2026-09-20: display_score_x10/display_profile sind die
    # Werte, die TATSAECHLICH die Allokation bestimmt haben (Override wenn
    # gesetzt, siehe services.risk_assessment_semantics.validate_
    # risk_assessment_model_input, das exakt dieser Prioritaet folgt) --
    # nicht identisch mit final_score_x10/final_profile, sobald ein Override
    # aktiv ist. Vorher zeigte die PDF-Kopfzeile hier IMMER final_profile/
    # final_score_x10 (das VOR-Override-Profil), obwohl der Override die
    # tatsaechlich empfohlene Allokation bestimmt -- ein Bericht, der ein
    # anderes Risikoprofil nennt als das, auf dem die Empfehlung beruht.
    # Selbe Prioritaets-Logik wie im bereits korrekten Sibling
    # routers/pdf_reports.py (Zeilen ~461-476).
    display_score_x10 = (
        _safe_int(getattr(ra, "override_score_x10", None))
        if is_overridden and getattr(ra, "override_score_x10", None) is not None
        else final_score_x10
    )
    display_profile = (
        (str(getattr(ra, "override_profile", "") or "") or None)
        if is_overridden
        else None
    ) or final_profile

    # Kontrollrunde 2026-09-21 (Override-Begruendungs-Audit): dieselbe
    # FIDLEG-Art.-13-Qualitaetspruefung, die beim Schreiben (schemas/
    # profiling.py) und beim Live-Engine-Lauf (services.risk_assessment_
    # semantics.validate_risk_assessment_model_input) gilt, lief hier NIE --
    # ein Altbestand-Override (vor Sprint U-28/U-29) oder ein Override,
    # dessen RiskAssessment nie wieder einen Live-Engine-Lauf durchlaeuft,
    # zeigte den rohen override_reason-Text ohne jeden Hinweis, selbst wenn
    # er die Qualitaetsschwelle klar verfehlt (leer/Floskel/zu kurz). Nicht
    # blockierend (Modul-Prinzip: Sichtbarkeit statt Sperre, wie die
    # Allokations-Staleness-Warnung in Sektion 7/8) -- der PDF-Renderer
    # (services/pdf/documents/advisory_report.py::_build_risikoprofil_
    # flowables) zeigt diesen Hinweis zusaetzlich zum Override-Text an.
    override_reason_quality_issue = None
    if is_overridden:
        from services.override_reason_quality import (
            OverrideReasonQualityError,
            validate_override_reason_quality,
        )
        try:
            validate_override_reason_quality(
                getattr(ra, "override_reason", None)
            )
        except OverrideReasonQualityError as exc:
            override_reason_quality_issue = str(exc)

    # MC-CONTEXT-001 (Codex-Closure-Review PR #663): die Risikoquote stammt
    # aus der Soll-Allokation. Ist deren Gate ausgeblendet (z.B. neues
    # Assessment nach der Allokation), wuerde sie neben dem neuen Profil als
    # "Risikobudget" erscheinen -> None; Assessmentdaten bleiben sichtbar.
    risky_fraction_hidden = ta is None or _allocation_projection_hidden(db, mandate)
    return {
        "risky_fraction_bps": (
            None if risky_fraction_hidden
            else _safe_int(getattr(ta, "risky_fraction_bps", 0)) or None
        ),
        "risk_capacity_score_x10": _safe_int(
            getattr(ra, "risk_capacity_score_x10", 0)
        ),
        "risk_willingness_score_x10": _safe_int(
            getattr(ra, "risk_willingness_score_x10", 0)
        ),
        "final_score_x10": final_score_x10,
        "final_profile": final_profile,
        "display_score_x10": display_score_x10,
        "display_profile": display_profile,
        "is_overridden": is_overridden,
        "override_reason": str(getattr(ra, "override_reason", "") or "") or None,
        "override_reason_quality_issue": override_reason_quality_issue,
        "questions": _default_risk_questions(ra=ra),
    }


_INPUT_STALE_ALLOCATION_TEXT = (
    "Soll-Allokation ist veraltet: Vermögen, Cashflows oder Ziele haben "
    "sich seit der Berechnung geändert"
)


def _input_stale_allocation_text(dc: dict[str, Any]) -> str:
    """H-310 «bfs»: veraltet wegen neuer Sterbetafel -> dieser Grund statt
    des pauschalen Satzes (Ursache aus dem Depot-Check); sonst unveraendert."""
    cause = dc.get("target_allocation_inputs_stale_cause")
    text = cause.get("text") if isinstance(cause, dict) else None
    return "Soll-Allokation ist veraltet: " + text if text else _INPUT_STALE_ALLOCATION_TEXT


def _stale_allocation_hinweis(dc: dict[str, Any]) -> str:
    """Hinweistext fuer eine veraltete Soll-Allokation (Grund aus dem
    Depot-Check: geaenderte Inputs vs. frueheres Risikoprofil; bei
    ``blocked`` der Gate-Hinweis, z.B. kein aktuelles Risikoprofil)."""
    if _depot_check_gate_blocked(dc):
        return "Hinweis: " + str(dc.get("projection_gate_hinweis"))
    if dc.get("target_allocation_inputs_stale"):
        return "Hinweis: " + _input_stale_allocation_text(dc) + "."
    return (
        "Hinweis: Soll-Allokation basiert auf einem früheren, nicht "
        "mehr aktuellen Risikoprofil."
    )


def _build_building_blocks(
    db: Session, mandate: Mandate, dc: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Sektion 13 — Building Blocks / iSAA.

    Liefert die 5 Allokations-Buckets der aktuellen TA plus die statische
    Erklärung der institutionellen Portfolio-Konstruktion. Granulare
    Sub-Block-Auflösung (z.B. Aktien-CH vs Aktien-Global) kommt in einem
    späteren Sprint, wenn der Sub-Asset-Class-Mix konfigurierbar wird.

    U-18: TA aus call-scoped Cache.
    """
    ta = _cached_current_ta(db, mandate)
    blocks: list[dict[str, Any]] = []
    for key, label in _ASSET_ALLOCATION_ORDER:
        target_bps = (
            _safe_int(getattr(ta, f"target_{key}_bps", 0))
            if ta else 0
        )
        band_min = (
            _safe_int(getattr(ta, f"band_{key}_min_bps", 0))
            if ta else 0
        )
        band_max = (
            _safe_int(getattr(ta, f"band_{key}_max_bps", 0))
            if ta else 0
        )
        blocks.append({
            "key": key,
            "label": label,
            "target_bps": target_bps,
            "band_min_bps": band_min,
            "band_max_bps": band_max,
        })
    # ALLOCATION-INPUT-STALENESS-001: dieselbe Staleness wie Sektion 7/8
    # (Depot-Check-Flag, deckt Risikoprofil UND geaenderte Inputs ab) --
    # sonst praesentierte der Report hier die alten Zielgewichte als aktuell.
    target_allocation_stale = bool(ta is not None and (dc or {}).get("target_allocation_stale"))
    constraints = _default_isaa_constraints(ta)
    if target_allocation_stale:
        # STALE-ALLOCATION-HIDE-TARGETS-001: alte Zielgewichte, Bandbreiten
        # und die Risikoquote der veralteten TA werden ausgeblendet; nur der
        # Hinweis bleibt.
        for b in blocks:
            b["target_bps"] = None
            b["band_min_bps"] = None
            b["band_max_bps"] = None
        constraints = []
    return {
        "blocks": blocks,
        "target_allocation_stale": target_allocation_stale,
        "soll_ausgeblendet": target_allocation_stale,
        "staleness_hinweis": (
            _stale_allocation_hinweis(dc or {}) + " Strategie neu berechnen."
            if target_allocation_stale
            else None
        ),
        "constraints": constraints,
        "methodologie": (
            "Die Portfolio-Konstruktion folgt einer institutionellen "
            "Strategic-Asset-Allocation-Logik (iSAA): Allokation auf "
            "Anlageklassen-Ebene, restringiert durch das Risikobudget "
            "des Mandats und multiperiodisch geprüft mittels Monte-Carlo-"
            "Simulation. Die konkreten Building Blocks werden aus dem "
            "definierten Produkt-Universum gewählt."
        ),
    }


def _default_risk_questions(*, ra: Any = None) -> list[dict[str, Any]]:
    """7 Standard-Fragen aus Spec §11, optional mit echten Punkten aus RA."""
    def _pts(field: str) -> int | None:
        return _safe_int(getattr(ra, field, None)) if ra is not None else None
    return [
        {"key": "anlagehorizont", "frage": "Anlagehorizont", "points": _pts("investment_horizon_years")},
        {"key": "liquiditaetsreserve", "frage": "Liquiditätsreserve", "points": _pts("q_obligations_points")},
        {"key": "sparquote", "frage": "Sparquote", "points": _pts("q_savings_points")},
        {"key": "vermoegen", "frage": "Vermögen", "points": _pts("q_wealth_points")},
        {"key": "einkommen", "frage": "Einkommen", "points": _pts("q_income_points")},
        {"key": "anlageziel", "frage": "Anlageziel", "points": _pts("q_investment_goal_points")},
        {"key": "risikopraeferenz", "frage": "Risikopräferenz", "points": _pts("q_risk_preference_points")},
        {"key": "marktverlust", "frage": "Reaktion auf Marktverluste", "points": _pts("q_risk_behavior_points")},
    ]


def _default_isaa_constraints(ta: Any) -> list[dict[str, Any]]:
    """Constraints aus aktueller TA (max risky fraction, Bandbreiten).
    Wenn keine TA: leere Liste."""
    if ta is None:
        return []
    out: list[dict[str, Any]] = []
    risky = _safe_int(getattr(ta, "risk_budget_bps_at_generation", 0))
    if risky:
        out.append({
            "key": "max_risky_fraction",
            "label": "Maximale Risikoquote",
            "value_bps": risky,
            "beschreibung": (
                "Obergrenze für den Anteil risikobehafteter Anlagen "
                "gemäss FINMA-Eignungsprüfung."
            ),
        })
    return out


# ---------------------------------------------------------------------------
# Sektionen 13-14
# ---------------------------------------------------------------------------

def _build_statement_pm() -> dict[str, Any]:
    """Sektion 14 — Statement aus dem Portfoliomanagement.

    7 institutionelle Investmentgrundsätze. Statisch — Berater-Override
    via Admin-UI folgt in eigenem Sprint. Texte FINMA-konform, ohne
    Renditeversprechen, ohne Dritt-Marken.
    """
    return {
        "principles": [
            {
                "key": "langfristigkeit",
                "title": "Langfristigkeit",
                "body": (
                    "Die strategische Allokation ist auf den definierten "
                    "Anlagehorizont des Mandats ausgerichtet. Kurzfristige "
                    "Markt-Bewegungen werden bewusst nicht im Tagesgeschäft "
                    "umgesetzt."
                ),
            },
            {
                "key": "diversifikation",
                "title": "Diversifikation",
                "body": (
                    "Streuung über Anlageklassen, Regionen und Sektoren "
                    "reduziert das idiosynkratische Einzelrisiko und "
                    "stabilisiert die Pfadverläufe."
                ),
            },
            {
                "key": "disziplin",
                "title": "Disziplin",
                "body": (
                    "Die Allokation wird über das definierte Toleranzband "
                    "kontrolliert. Rebalancing erfolgt regelgebunden, nicht "
                    "stimmungsabhängig."
                ),
            },
            {
                "key": "markt_timing",
                "title": "Markt-Timing",
                "body": (
                    "Aktives Timing einzelner Markt-Phasen liefert empirisch "
                    "keinen verlässlichen Mehrwert. Der Fokus liegt auf "
                    "Allokations-Treue und Kostenkontrolle."
                ),
            },
            {
                "key": "waehrungsabsicherung",
                "title": "Währungsabsicherung",
                "body": (
                    "Fremdwährungs-Exposure wird im Verhältnis zur "
                    "Referenzwährung und zum Anlagehorizont des Mandats "
                    "geführt. Hedging ist nicht selbstzweckhaft, sondern "
                    "abwägende Entscheidung."
                ),
            },
            {
                "key": "effiziente_maerkte",
                "title": "Effiziente Märkte",
                "body": (
                    "Globale Aktien- und Anleihen-Märkte sind weitgehend "
                    "informationseffizient. Faktorprämien und Sub-Asset-"
                    "Class-Strukturen werden dort eingesetzt, wo eine "
                    "fundierte Begründung vorliegt."
                ),
            },
            {
                "key": "verhaltensfehler",
                "title": "Verhaltensfehler",
                "body": (
                    "Systematische Verzerrungen (z.B. Home Bias, "
                    "Recency Bias) werden im Prozess explizit benannt "
                    "und durch regelgebundene Allokations-Disziplin "
                    "adressiert."
                ),
            },
        ],
    }


def _build_weiteres_vorgehen(*, notes: Any | None = None) -> dict[str, Any]:
    """Sektion 15 — Weiteres Vorgehen.

    Sprint U-P28 PR B: 6 Override-Felder aus `MandateReportNotes`. Jede
    Lücke fällt auf den Default-Platzhalter zurück, sodass alte Mandate
    ohne gepflegte Notizen unverändert weiterlaufen.
    """
    placeholder = (
        "(Vom Berater zu ergänzen — wird beim Druck des Berichts "
        "konkretisiert.)"
    )
    block_optimierungen = _override_or_default(
        getattr(notes, "vorgehen_block_optimierungen", None) if notes is not None else None,
        placeholder,
    )
    block_zielstrategie = _override_or_default(
        getattr(notes, "vorgehen_block_zielstrategie", None) if notes is not None else None,
        placeholder,
    )
    offene_fragen = (
        _parse_notes_json_list(getattr(notes, "vorgehen_offene_fragen_json", None))
        if notes is not None
        else []
    )
    todos = (
        _parse_notes_json_list(getattr(notes, "vorgehen_todos_json", None))
        if notes is not None
        else []
    )
    dokumente = (
        _parse_notes_json_list(getattr(notes, "vorgehen_dokumente_json", None))
        if notes is not None
        else []
    )
    naechster_termin_raw = (
        getattr(notes, "vorgehen_naechster_termin", None) if notes is not None else None
    )
    naechster_termin = (
        str(naechster_termin_raw).strip()
        if naechster_termin_raw and str(naechster_termin_raw).strip()
        else None
    )
    return {
        "block_optimierungen": block_optimierungen,
        "block_zielstrategie": block_zielstrategie,
        "offene_fragen": offene_fragen,
        "naechster_termin": naechster_termin,
        "todos": todos,
        "dokumente": dokumente,
    }


# ---------------------------------------------------------------------------
# Sektion 16 — Beratungsprotokoll (Sprint U-FINMA-2.2, FIDLEG)
# ---------------------------------------------------------------------------

def _build_beratungsprotokoll(db: Session, mandate: Mandate) -> dict[str, Any]:
    """FINMA-konforme Beratungsprotokoll-Übersicht.

    Liefert:
    - total_active: Anzahl aktiver AdvisoryLog-Köpfe (non-superseded)
    - latest_entry: serialisierter letzter Eintrag oder None
    - last_review_date: Datum des letzten Eintrags (ISO YYYY-MM-DD)
    - suitability_mismatches: aktive Mismatches (Risikobudget, Bands)
    - has_active_mismatches: True wenn mindestens ein Mismatch oder die
      HouseMatrix-Cap-Pruefung nicht moeglich war
    - suitability_cap_check: Status ok/violation/unavailable/not_applicable
      + reason_code (SUITABILITY-DETECTOR-AVAILABILITY-001)
    - days_since_last_review: Anzahl Tage seit letzem Eintrag
    - retention_audit_ok: True wenn keine Einträge ablaufen in den nächsten
      30 Tagen (FIDLEG-Aufbewahrungspflicht)
    """
    from datetime import date

    from services.advisory_log_service import (
        count_active_entries,
        evaluate_suitability_mismatches,
        get_latest_active_entry,
        serialize_response,
        zurich_calendar_day,
    )

    total_active = count_active_entries(db, mandate_id=mandate.id)
    latest = get_latest_active_entry(db, mandate_id=mandate.id)
    suitability = evaluate_suitability_mismatches(db, mandate)
    mismatches = suitability["warnings"]
    cap_check = suitability["cap_check"]

    last_review_date: str | None = None
    days_since: int | None = None
    if latest is not None:
        last_review_date = (
            zurich_calendar_day(latest.entry_datetime) or latest.entry_date or None
        )
        if last_review_date:
            try:
                ref = date.fromisoformat(last_review_date)
                days_since = (date.today() - ref).days
            except ValueError:
                days_since = None

    # Retention-Audit: schauen ob ältester ablaufender Eintrag in <30 Tagen
    retention_audit_ok = _check_retention_audit(db, mandate.id)

    return {
        "total_active": total_active,
        "latest_entry": serialize_response(latest, db) if latest else None,
        "last_review_date": last_review_date,
        "days_since_last_review": days_since,
        "suitability_mismatches": mismatches,
        # SUITABILITY-DETECTOR-AVAILABILITY-001: eine nicht pruefbare
        # Cap-Pruefung (status "unavailable") ist ein aktiver Hinweis, nie
        # "geeignet" -- auch falls die Warnungsliste anders gefiltert wuerde.
        "has_active_mismatches": bool(mismatches)
        or cap_check.requires_advisor_attention,
        "suitability_cap_check": cap_check.to_dict(),
        "retention_audit_ok": retention_audit_ok,
    }


# ---------------------------------------------------------------------------
# Sektion 17 — Eignungspruefung (Sprint U-FINMA-3, Roadmap-Punkt 3)
# ---------------------------------------------------------------------------

def _build_suitability_summary(db: Session, mandate: Mandate) -> dict[str, Any]:
    """FINMA-Eignungspruefung im Advisory-Report sichtbar referenziert.

    Liest den juengsten SuitabilityCheck zum Mandat und liefert die
    Felder, die im Web-Sub-App + PDF Sektion 17 dargestellt werden:
    - Wer hat wann was geprueft
    - Ergebnis-Status + Notes
    - Liste fehlender Informationen
    - Warnungs-/Bestaetigungs-Workflow falls Client trotz Mismatch
      fortgefuehrt hat (FINMA Art. 12 FIDLEG)
    - Querverweise auf RiskAssessment, ClientKnowledge, AdvisoryLog,
      RecommendationRun, Document

    Wenn kein Check existiert: stabiles leeres Schema mit has_check=False.
    """
    from models.profiling import SuitabilityCheck

    from services.risk_capacity_plausibility_report import (
        bind_to_suitability_reference,
    )

    risk_capacity_plausibility = _cached_risk_capacity_plausibility(db, mandate)

    check = (
        db.query(SuitabilityCheck)
        .filter(SuitabilityCheck.mandate_id == mandate.id)
        .order_by(SuitabilityCheck.checked_at.desc())
        .first()
    )

    if check is None:
        return {
            "has_check": False,
            "check_id": None,
            "performed_at": None,
            "duty_type": None,
            "result": None,
            "result_notes": None,
            "missing_information": [],
            "client_proceeded_despite": False,
            "warning_delivered": False,
            "warning_delivered_at": None,
            "client_acknowledged": False,
            "client_acknowledged_at": None,
            "references": {
                "risk_assessment_id": None,
                "knowledge_assessment_id": None,
                "advisory_log_id": None,
                "recommendation_run_id": None,
                "document_id": None,
            },
            "checked_by_id": None,
            "checked_by_name": "—",
            "linked_log_present": False,
            "risk_capacity_plausibility": bind_to_suitability_reference(
                risk_capacity_plausibility, None,
            ),
        }

    missing = _parse_notes_json_list(getattr(check, "missing_information_json", None))
    checked_by_name = _resolve_user_full_name(db, getattr(check, "checked_by", None))
    advisory_log_id = getattr(check, "advisory_log_id", None) or None
    linked_log_present = _advisory_log_exists(db, advisory_log_id)

    return {
        "has_check": True,
        "check_id": str(getattr(check, "id", "") or "") or None,
        "performed_at": str(getattr(check, "checked_at", "") or "") or None,
        "duty_type": str(getattr(check, "duty_type", "") or "") or None,
        "result": str(getattr(check, "result", "") or "") or None,
        "result_notes": str(getattr(check, "result_notes", "") or "") or None,
        "missing_information": missing,
        "client_proceeded_despite": bool(
            _safe_int(getattr(check, "client_proceeding_despite", 0))
        ),
        "warning_delivered": bool(
            _safe_int(getattr(check, "warning_delivered", 0))
        ),
        "warning_delivered_at": (
            str(getattr(check, "warning_delivered_at", "") or "") or None
        ),
        "client_acknowledged": bool(
            _safe_int(getattr(check, "client_acknowledged", 0))
        ),
        "client_acknowledged_at": (
            str(getattr(check, "client_acknowledged_at", "") or "") or None
        ),
        "references": {
            "risk_assessment_id": (
                str(getattr(check, "risk_assessment_id", "") or "") or None
            ),
            "knowledge_assessment_id": (
                str(getattr(check, "knowledge_assessment_id", "") or "") or None
            ),
            "advisory_log_id": str(advisory_log_id) if advisory_log_id else None,
            "recommendation_run_id": (
                str(getattr(check, "recommendation_run_id", "") or "") or None
            ),
            "document_id": (
                str(getattr(check, "document_id", "") or "") or None
            ),
        },
        "checked_by_id": str(getattr(check, "checked_by", "") or "") or None,
        "checked_by_name": checked_by_name,
        "linked_log_present": linked_log_present,
        "risk_capacity_plausibility": bind_to_suitability_reference(
            risk_capacity_plausibility, getattr(check, "risk_assessment_id", None),
        ),
    }


def _resolve_user_full_name(db: Session, user_id: Any) -> str:
    """Sicherer Lookup eines Berater-Namens. Fallback "—" wenn nicht da."""
    if not user_id:
        return "—"
    user = db.query(User).filter(User.id == user_id).first()
    if user is None:
        return "—"
    name = str(getattr(user, "full_name", "") or "").strip()
    return name or "—"


def _advisory_log_exists(db: Session, advisory_log_id: Any) -> bool:
    """True wenn referenzierter AdvisoryLog tatsaechlich existiert (nicht
    geloescht). Erlaubt der UI den Tieftext „Verknuepfter Log nicht
    gefunden" zu zeigen, statt eine falsche Sicherheit zu suggerieren.
    """
    if not advisory_log_id:
        return False
    try:
        from models.review import AdvisoryLog
        row = (
            db.query(AdvisoryLog)
            .filter(AdvisoryLog.id == advisory_log_id)
            .first()
        )
        return row is not None
    except Exception:  # noqa: BLE001
        return False


def _check_retention_audit(db: Session, mandate_id: str) -> bool:
    """True wenn kein aktiver Eintrag in den nächsten 30 Tagen abläuft.

    FIDLEG verlangt 10-Jahres-Aufbewahrung — wenn ein Eintrag ablaufen
    soll, muss vorher Archiv-Pflicht erfüllt sein.
    """
    from datetime import date, timedelta

    from models.review import AdvisoryLog

    threshold = (date.today() + timedelta(days=30)).isoformat()
    expiring = (
        db.query(AdvisoryLog)
        .filter(
            AdvisoryLog.mandate_id == mandate_id,
            AdvisoryLog.retain_until.isnot(None),
            AdvisoryLog.retain_until < threshold,
        )
        .first()
    )
    return expiring is None


# ---------------------------------------------------------------------------
# Sektion 17 — Historische Stress-Szenarien (Sprint U-70)
# ---------------------------------------------------------------------------

def _soll_hypothetical(dc: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """H-314 W4-1: Block der hypothetischen Szenarien aus dem Depot-Check
    (eine Rechenstelle); im Beratungsbericht nur die Spalte «Vorschlag»."""
    dc = dc or {}
    block = dc.get("hypothetical_stress")
    # MC-CONTEXT-001: Soll-Werte nur bei projizierbarer, aktueller Allokation.
    if not block or dc.get("soll_ausgeblendet") or dc.get("target_allocation_stale"):
        return None
    return dict(block)


def _build_stress_replay(db: Session, mandate: Mandate, dc: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Historische Stress-Replays für den Advisory-Report.

    Konsumiert den bestehenden U-P13-Service unverändert und mappt dessen
    Ergebnis auf ein stabiles, PDF-/Frontend-taugliches Schema. Fehler sind
    report-tauglich fail-soft: der Bericht bleibt erzeugbar, der Abschnitt
    zeigt dann einen Hinweis statt einer Tabelle.
    """
    if not backtest_customer_release():
        # H-294: Stresszahlen im Kundendokument erst nach Kundenfreigabe --
        # auch die hypothetischen Schocks (sie stehen im selben Abschnitt).
        return backtest_withheld(weights_bps={}, scenarios=[])
    gate = _cached_projection_gate(db, mandate)
    if _allocation_projection_hidden(db, mandate):
        # MC-CONTEXT-001: Stress-Replays projizieren die Gewichte der
        # Soll-Allokation -- bei veralteter Allokation keine Szenariozahlen.
        return {
            "data_pending": True,
            "note": gate.note,
            "weights_bps": {},
            "scenarios": [],
        }
    try:
        from services.backtest_stress import compute_stress_replays, event_basis_of

        # H-306 Rest 1: aktuelle Soll-Allokation aus dem call-scoped Cache --
        # die Kurse des Stresszeitraums kosten eine Abfrage, die TA keine zweite.
        hypothetical = _soll_hypothetical(dc)
        # H-314 W4-1 / H-322 P2: E1/E2 des Vorschlags auf die Zielbetraege des
        # Laufs -- Gewichte und Beta aus demselben Block wie H1-H6.
        raw = compute_stress_replays(db, mandate, current_ta=_cached_current_ta(db, mandate),
                                     event_basis=event_basis_of(hypothetical, "soll")) or {}
    except Exception as exc:  # pragma: no cover - defensive report boundary
        return {
            "data_pending": True,
            "note": f"Stress-Replay aktuell nicht verfügbar: {exc}",
            "weights_bps": {},
            "scenarios": [],
        }

    raw_scenarios = raw.get("scenarios") or []
    if not raw_scenarios:
        return {
            "data_pending": True,
            "note": str(
                raw.get("warning")
                or raw.get("note")
                or "Stress-Replay aktuell nicht verfügbar.",
            ),
            "weights_bps": dict(raw.get("weights_bps") or {}),
            "scenarios": [],
            "hypothetical": hypothetical,
            "chf_events": raw.get("chf_events"),
        }

    scenarios: list[dict[str, Any]] = []
    for scenario in raw_scenarios:
        if not isinstance(scenario, Mapping):
            continue
        scenarios.append({
            "id": str(scenario.get("id") or ""),
            "label": str(
                scenario.get("scenario_name")
                or scenario.get("label")
                or scenario.get("id")
                or "Szenario",
            ),
            "period": str(scenario.get("period") or ""),
            "cumulative_return_bps": int(scenario.get("cumulative_return_bps") or 0),
            "max_drawdown_bps": int(scenario.get("max_drawdown_bps") or 0),
            "recovery_months": scenario.get("recovery_months"),
            # D1-8: Status und Text des Stress-Ergebnisses (z. B. «nicht berechnet»).
            **({"recovery_status": scenario["recovery_status"]} if scenario.get("recovery_status") else {}),
            "annual_breakdown": list(scenario.get("annual_breakdown") or []),
            # H-317b: Kursquelle des Szenarios (Tagesreihe bzw. SNB-Monatsende)
            **({"fx_source": dict(scenario["fx_source"])} if scenario.get("fx_source") else {}),
        })

    return {
        "data_pending": len(scenarios) == 0,
        "note": str(raw.get("note") or ""),
        "weights_bps": dict(raw.get("weights_bps") or {}),
        "scenarios": scenarios,
        # H-306 AUD-BT-11: Waehrungsbasis der Szenariozahlen.
        "reference_currency": raw.get("reference_currency"),
        "currency_converted": bool(raw.get("currency_converted")),
        "currency_note": str(raw.get("currency_note") or ""),
        # H-306 Rest 1: mangels Kursen nicht ausgewiesene Szenarien (mit Grund).
        "unavailable_scenarios": list(raw.get("unavailable_scenarios") or []),
        # H-314 W4-1: Faktorschocks (Depot-Check, SOLL) und CHF-Ereignisse E1/E2.
        "hypothetical": hypothetical,
        "chf_events": raw.get("chf_events"),
    }


# ---------------------------------------------------------------------------
# Sektion 18 — A/B-HouseMatrix-Backtest (Sprint U-71)
# ---------------------------------------------------------------------------

def _build_ab_backtest(db: Session, mandate: Mandate) -> dict[str, Any]:
    """H-294 (D8): jede Fassung der Sektion (auch pending) traegt Basis und
    Bezeichnung -- Export, Berichtsvorlage und Screenreader-Texte lesen sie."""
    from services.backtest_ab import (
        SCENARIO_COMPARISON_LABEL,
        SCENARIO_COMPARISON_RETURN_BASIS,
        run_ab_backtest,
    )

    payload = _build_ab_backtest_section(db, mandate, run_ab_backtest)
    payload["return_basis"] = SCENARIO_COMPARISON_RETURN_BASIS
    payload["label"] = SCENARIO_COMPARISON_LABEL
    return payload


def _build_ab_backtest_section(db: Session, mandate: Mandate, run_ab_backtest) -> dict[str, Any]:
    """Read-only Policy-Vergleich für den Advisory-Report.

    Der bestehende A/B-Service verlangt zwei Policy-IDs. Für den Report wählen
    wir konservativ die aktuelle Policy als B und die jüngste andere Policy als
    A. Gibt es keine Vergleichs-Policy, bleibt die Sektion fail-soft pending.
    """
    from models.allocation import OptimizerPolicy

    current = (
        db.query(OptimizerPolicy)
        .filter(OptimizerPolicy.is_current == 1)
        .order_by(OptimizerPolicy.valid_from.desc(), OptimizerPolicy.created_at.desc())
        .first()
    )
    if current is None:
        return {
            "data_pending": True,
            "note": "Keine aktuelle OptimizerPolicy gefunden.",
            "policy_a": None,
            "policy_b": None,
            "buckets_diff": [],
            "risk_metrics_diff": {},
            "stress_diff": [],
            "warnings": [],
        }

    comparison = (
        db.query(OptimizerPolicy)
        .filter(OptimizerPolicy.id != current.id)
        .order_by(
            OptimizerPolicy.valid_from.desc(),
            OptimizerPolicy.version.desc(),
            OptimizerPolicy.created_at.desc(),
        )
        .first()
    )
    if comparison is None:
        return {
            "data_pending": True,
            "note": "Kein zweites Strategiemodell für einen Szenariovergleich vorhanden.",
            "policy_a": _ab_policy_reference(comparison),
            "policy_b": _ab_policy_reference(current),
            "buckets_diff": [],
            "risk_metrics_diff": {},
            "stress_diff": [],
            "warnings": [],
        }

    try:
        raw = run_ab_backtest(db, mandate, str(comparison.id), str(current.id)) or {}
    except Exception as exc:  # pragma: no cover - defensive report boundary
        return {
            "data_pending": True,
            "note": f"Szenariovergleich (Erwartungswerte) aktuell nicht verfügbar: {exc}",
            "policy_a": _ab_policy_reference(comparison),
            "policy_b": _ab_policy_reference(current),
            "buckets_diff": [],
            "risk_metrics_diff": {},
            "stress_diff": [],
            "warnings": [],
        }

    policy_a = _ab_policy_summary(raw.get("policy_a") or {})
    policy_b = _ab_policy_summary(raw.get("policy_b") or {})
    # H-294: die modellbasierten Kennzahlen (CMA) bleiben; die historischen
    # Stress-Differenzen erst nach Kundenfreigabe, sonst Hinweis statt Zahl.
    released = backtest_customer_release()
    return {
        "data_pending": False,
        "note": str(raw.get("note") or ""),
        "score_bucket": raw.get("score_bucket"),
        "cma_id": str(raw.get("cma_id") or ""),
        "cma_version": int(raw.get("cma_version") or 0),
        "policy_a": policy_a,
        "policy_b": policy_b,
        "buckets_diff": _ab_bucket_diff_list(raw.get("buckets_diff") or {}),
        "risk_metrics_diff": dict(raw.get("risk_metrics_diff") or {}),
        # H-316: Gleichwertigkeit A/B nach Gebuehren (Delta netto nur gleichwertig).
        "fee_equivalence_label": str((raw.get("fee_equivalence") or {}).get("label") or ""),
        "fee_equivalent": bool((raw.get("fee_equivalence") or {}).get("equivalent")),
        "expected_return_net_delta_bps": raw.get("expected_return_net_delta_bps"),
        "stress_diff": _ab_stress_diff_list(raw.get("stress_diff") or []) if released else [],
        # H-306 Rest 1: Waehrungsbasis der Stress-Differenzen (nur mit Zahlen).
        "stress_currency_note": str(raw.get("stress_currency_note") or "") if released else "",
        "warnings": list(raw.get("warnings") or []) + ([] if released else [BACKTEST_WITHHELD_NOTE]),
    }


def _ab_policy_reference(policy) -> dict[str, Any] | None:
    if policy is None:
        return None
    return {
        "policy_id": str(getattr(policy, "id", "") or ""),
        "policy_name": str(getattr(policy, "policy_name", "") or ""),
        "version": int(getattr(policy, "version", 0) or 0),
        "is_current": bool(getattr(policy, "is_current", 0)),
    }


def _ab_policy_summary(view: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "policy_id": str(view.get("policy_id") or ""),
        "policy_name": str(view.get("policy_name") or ""),
        "version": int(view.get("version") or 0),
        "is_current": bool(view.get("is_current")),
        "profile_name": str(view.get("profile_name") or ""),
        "max_risky_fraction_bps": int(view.get("max_risky_fraction_bps") or 0),
        "weights_bps": dict(view.get("weights_bps") or {}),
        "expected_return_bps": int(view.get("expected_return_bps") or 0),
        # H-316 §5.4: nach der eigenen Gebuehrenvereinbarung (None = keine gueltige Vereinbarung).
        "expected_return_net_bps": (
            None if view.get("expected_return_net_bps") is None else int(view["expected_return_net_bps"])
        ),
        "fee_text": str(view.get("fee_text") or ""),
        "expected_volatility_bps": int(view.get("expected_volatility_bps") or 0),
        # R-00c: fehlende TER bleibt None (nie 0 als Ersatz), Grund mitgeben.
        "expected_ter_bps": None if view.get("expected_ter_bps") is None else int(view["expected_ter_bps"]),
        **({"ter_reason": str(view["ter_reason"])} if view.get("ter_reason") else {}),
        # H-306: «nicht messbar» bleibt None (nie Sharpe 0), Grund mitgeben.
        "sharpe_ratio_x100": (
            None if view.get("sharpe_ratio_x100") is None else int(view["sharpe_ratio_x100"])
        ),
        "sharpe_missing_reason": view.get("sharpe_missing_reason"),
    }


def _ab_bucket_diff_list(raw: Mapping[str, Any]) -> list[dict[str, Any]]:
    preferred = ("liquidity", "bonds", "equities", "real_estate", "alternatives")
    rows: list[dict[str, Any]] = []
    for key in preferred:
        item = raw.get(key) or {}
        rows.append({
            "key": key,
            "label": str(item.get("label") or key),
            "a_bps": int(item.get("a_bps") or 0),
            "b_bps": int(item.get("b_bps") or 0),
            "delta_bps": int(item.get("delta_bps") or 0),
        })
    return rows


def _ab_stress_diff_list(raw: list[dict]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        rows.append({
            "id": str(item.get("id") or ""),
            "label": str(item.get("label") or item.get("id") or "Szenario"),
            "period": str(item.get("period") or ""),
            "a_cumulative_return_bps": int(item.get("a_cumulative_return_bps") or 0),
            "b_cumulative_return_bps": int(item.get("b_cumulative_return_bps") or 0),
            "delta_cumulative_return_bps": int(
                item.get("delta_cumulative_return_bps") or 0
            ),
            "a_max_drawdown_bps": int(item.get("a_max_drawdown_bps") or 0),
            "b_max_drawdown_bps": int(item.get("b_max_drawdown_bps") or 0),
            "delta_max_drawdown_bps": int(item.get("delta_max_drawdown_bps") or 0),
            "a_recovery_months": int(item.get("a_recovery_months") or 0),
            "b_recovery_months": int(item.get("b_recovery_months") or 0),
        })
    return rows


def _bucket_key_from_asset_class(asset_class: str) -> str:
    """Mappt Product.asset_class auf die 5 Berichts-Buckets.

    AR-3: Leere/whitespace-only oder nicht gemappte (vertippte/lokalisierte)
    Anlageklassen NICHT mehr still nach 'alternatives' kippen — das verfälschte
    Sektion 5 und blähte die Alternatives-Quote auf. Stattdessen 'unknown'; der
    Caller weist solche Positionen einer sichtbaren 'Sonstige'-Gruppe zu.
    """
    raw = (asset_class or "").strip().lower()
    aliases = {
        "aktien": "equities", "equities": "equities",
        "obligationen": "bonds", "anleihen": "bonds", "bonds": "bonds",
        "immobilien": "real_estate",
        "real estate": "real_estate", "real_estate": "real_estate",
        "alternative": "alternatives", "alternativen": "alternatives",
        "alternatives": "alternatives",
        "liquidität": "liquidity", "liquiditaet": "liquidity",
        "cash": "liquidity", "liquidity": "liquidity",
    }
    return aliases.get(raw, "unknown")


def _build_disclaimer() -> dict[str, Any]:
    """Sektion 2 — Rechtliche Hinweise. Statisch, FINMA-konform formuliert.

    Bestehender Single-Report-Disclaimer wird wiederverwendet, hier nur
    der Aggregator-Struktur-Wrapper.
    """
    return {
        "hinweise": [
            "Dieser Bericht ist keine Anlageempfehlung im Sinne von FIDLEG. "
            "Er beschreibt strategische Überlegungen auf Basis der aktuellen "
            "Markt- und Kundendaten und ersetzt keine individuelle Beratung.",
            "Es wird keine Garantie für die in diesem Bericht enthaltenen "
            "Aussagen, Projektionen oder Modell-Resultate übernommen. "
            "Vergangene Performance ist kein Indikator für künftige Erträge.",
            "Monte-Carlo-Simulationen basieren auf stochastischen "
            "Markt-Annahmen (Capital Market Assumptions). Die Annahmen "
            "spiegeln die Einschätzung zum Stichtag des Berichts wider und "
            "können sich ändern. Modell-Risiken sind nicht vollständig "
            "ausschliessbar.",
            "Sämtliche Anlageklassen sind mit Risiken behaftet, einschliesslich "
            "Marktrisiko, Bonitätsrisiko, Liquiditätsrisiko, Währungsrisiko "
            "und Inflationsrisiko. Eine vollständige Liste wird in den "
            "Produktdokumenten der einzelnen Anlageinstrumente offengelegt.",
            "Dieser Bericht ist vertraulich und ausschliesslich für den "
            "genannten Kunden bestimmt. Weitergabe an Dritte nur mit "
            "ausdrücklicher Zustimmung.",
            "Der Bericht ersetzt keine steuerliche oder rechtliche "
            "Beratung. Für individuelle Steuer- und Rechtsfragen sind "
            "qualifizierte Spezialisten beizuziehen.",
            "Die Umsetzung der im Bericht skizzierten Vorschläge erfolgt "
            "ausschliesslich nach expliziter Freigabe durch den Kunden. "
            "Es findet keine automatische Transaktion statt.",
        ],
    }


# ---------------------------------------------------------------------------
# Sprint U-68 (2026-06-02): FIDLEG Art. 9/26 Interessenkonflikte.
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# CONFLICT-STATE-001: Konflikt-Erledigung aus NACHWEISEN, nicht aus Flags
# ---------------------------------------------------------------------------
# Codex-Review vom 2026-10-12 zu PR #585, zu Recht: die erste Fassung dieses
# Fixes baute `resolved` aus zwei nackten Booleans -- ohne
# Offenlegungszeitpunkt, ohne Bestaetigungszeitpunkt, ohne Dokument. Das war
# eine Inkonsistenz in meiner eigenen Arbeit: im selben Durchgang habe ich bei
# der Retrozession argumentiert, dass ein gesetztes Flag kein Nachweis ist
# (`cost_disclosure._has_documented_waiver`), hier aber genau darauf vertraut.
#
# `resolution_state == "resolved"` behauptet: dem Kunden offengelegt UND von
# ihm bestaetigt. Die Zeitstempel belegen WANN, das Dokument belegt, dass es
# ueberhaupt BEWEISBAR ist -- und FIDLEG Art. 9 verlangt vom Berater genau
# diesen Nachweis. Ohne sie ruht die Aussage auf selbst gesetzten Haken.
#
# AUSDRUECKLICHE FOLGE: solange es keinen produktiven Aufloesungsworkflow gibt
# (disclose/acknowledge/mitigate setzen heute niemand diese Felder), ist KEIN
# Konflikt `resolved`. Das ist die wahrheitsgemaesse Lage, nicht ein
# Nebeneffekt.
#
# REIHENFOLGE-FALLE, bewusst notiert: ein Finalisierungs-Gate
# (COST-FINALIZATION-001) darf NICHT vor diesen Endpunkten verdrahtet werden.
# Sonst blockiert jedes Mandat mit einer einzigen Konfliktzeile die
# Finalisierung, ohne dass ein Berater sie aufloesen KANN -- fail-closed waere
# dann nicht sicher, sondern funktionsunfaehig.

CONFLICT_REASON_NOT_DISCLOSED = "conflict_not_disclosed"
CONFLICT_REASON_DISCLOSURE_TIMESTAMP_MISSING = "conflict_disclosure_timestamp_missing"
CONFLICT_REASON_NOT_ACKNOWLEDGED = "conflict_not_acknowledged"
CONFLICT_REASON_ACK_TIMESTAMP_MISSING = "conflict_acknowledgement_timestamp_missing"
CONFLICT_REASON_DOCUMENT_MISSING = "conflict_disclosure_document_missing"
CONFLICT_REASON_ACK_WITHOUT_DISCLOSURE = "conflict_acknowledged_without_disclosure"

# Zustaende, die KEINE Beraterhandlung sind, sondern einen unklaren bzw.
# widerspruechlichen Datenstand -- sie gehen in den Aggregat-Tri-State
# `indeterminate`, nicht in `action_required`.
_CONFLICT_INDETERMINATE_STATES = frozenset({"acknowledged_without_disclosure"})


def _has_timestamp(value: Any) -> bool:
    """Traegt das Feld einen plausiblen Zeitstempel?

    Geprueft wird ein ISO-Datumspraefix (YYYY-MM-DD), nicht die volle
    Formatvielfalt: ein leerer String, ein Platzhalter oder ein "0" sind kein
    Nachweis, und genau die sollen hier scheitern. Eine strengere Parsung
    wuerde legitime Varianten (mit/ohne Zeitanteil, mit/ohne Zone) ablehnen,
    ohne einen Fehler zu verhindern.
    """
    text_value = str(value or "").strip()
    if len(text_value) < 10:
        return False
    head = text_value[:10]
    if head[4] != "-" or head[7] != "-":
        return False
    return head.replace("-", "").isdigit()


def _conflict_resolution_state(
    row: Any, *, disclosed: bool, acknowledged: bool
) -> tuple[str, list[str]]:
    """Typisierter Erledigungszustand EINES Konflikts plus fehlende Nachweise."""
    missing: list[str] = []

    if acknowledged and not disclosed:
        # Der Kunde kann nicht bestaetigt haben, was ihm nie offengelegt
        # wurde. Kein Zustand, sondern ein Widerspruch in den Daten.
        return "acknowledged_without_disclosure", [
            CONFLICT_REASON_ACK_WITHOUT_DISCLOSURE,
            CONFLICT_REASON_NOT_DISCLOSED,
        ]

    if not disclosed:
        return "undisclosed", [CONFLICT_REASON_NOT_DISCLOSED]

    if not _has_timestamp(getattr(row, "disclosed_at", None)):
        missing.append(CONFLICT_REASON_DISCLOSURE_TIMESTAMP_MISSING)
    if not str(getattr(row, "document_id", "") or "").strip():
        missing.append(CONFLICT_REASON_DOCUMENT_MISSING)

    if not acknowledged:
        missing.append(CONFLICT_REASON_NOT_ACKNOWLEDGED)
        return "disclosed_unacknowledged", missing

    if not _has_timestamp(getattr(row, "client_acknowledged_at", None)):
        missing.append(CONFLICT_REASON_ACK_TIMESTAMP_MISSING)

    if missing:
        # Beide Haken gesetzt, aber die Belegkette ist lueckenhaft. Eigener
        # Zustand, weil die naechste Handlung eine ANDERE ist als bei
        # "offenlegen" oder "Bestaetigung einholen": hier ist nachzutragen,
        # wann es geschah und womit es belegt ist.
        return "evidence_incomplete", missing

    return "resolved", []


def _build_conflict_disclosures(db: Session, mandate: Mandate) -> dict[str, Any]:
    """Aggregiert aktive Interessenkonflikt-Offenlegungen pro Mandat.

    FIDLEG Art. 9 verlangt Offenlegung von Vermittlerentschaedigungen
    (Provisionen, Retrozessionen, Boni). Art. 26 verlangt
    organisatorische Massnahmen zur Vermeidung. Diese Sektion
    aggregiert die ConflictOfInterestDisclosure-Eintraege fuer den
    Berater-Report.

    CONFLICT-STATE-001 (CERT-COST-CONFLICT-001, 2026-10-12)
    -------------------------------------------------------
    `has_unacknowledged` war als `disclosed_to_client and not
    client_acknowledged` berechnet. Damit blieb der SCHLIMMSTE Fall -- ein
    Konflikt, der dem Kunden nie offengelegt wurde -- auf `False`: der
    Report meldete "nichts offen" fuer eine Pflichtverletzung, waehrend er
    bei der blossen fehlenden Kenntnisnahme Alarm gab. Die Logik behandelte
    "nie offengelegt" als erledigt.

    Neue Regel: nur der VOLLSTAENDIG erledigte Fall (offengelegt UND
    bestaetigt) gilt als erledigt. Jeder andere Zustand ist offen.

    Zusaetzlich traegt jeder Eintrag einen typisierten `resolution_state`.
    Ein einziges Boolean waere handlungsunfaehig: "offenlegen" und
    "Bestaetigung einholen" sind verschiedene naechste Schritte, und der
    Fall `client_acknowledged=1` bei `disclosed_to_client=0` ist ueberhaupt
    kein Zustand, sondern ein WIDERSPRUCH in den Daten -- der Kunde kann
    nicht bestaetigt haben, was ihm nie offengelegt wurde. Gleiches Muster
    wie die typisierten Zustaende in services/goal_lifecycle.py (ADR-3).
    """
    try:
        from models.review import ConflictOfInterestDisclosure
        rows = (
            db.query(ConflictOfInterestDisclosure)
            .filter(
                ConflictOfInterestDisclosure.mandate_id == mandate.id,
                ConflictOfInterestDisclosure.deleted_at.is_(None),
            )
            .order_by(ConflictOfInterestDisclosure.disclosed_at.desc())
            .all()
        )
    except Exception:  # noqa: BLE001 — robust gegen Schema-Mismatch
        # ZUSATZ zur Spec-Zeile (2026-10-12), beim Fix daneben gefunden:
        # dieser Zweig meldete `has_unacknowledged=False`, also "nichts
        # offen" -- obwohl wir an dieser Stelle GAR NICHTS wissen. Ein
        # Lesefehler ist keine Entwarnung. Fail-closed, und `data_unavailable`
        # unterscheidet "nicht lesbar" von "keine Konflikte vorhanden"
        # (gleiches Muster wie `data_pending` im Kostenausweis).
        return {
            "entries": [],
            "counts": {"total": 0, "by_type": {}},
            "has_unacknowledged": True,
            "has_undisclosed": True,
            "data_unavailable": True,
            # Nicht lesbar ist weder erledigt noch handlungsbereit: wir
            # wissen nicht, was zu tun waere.
            "evidence_status": "indeterminate",
            "fidleg_basis": "Art. 9 / Art. 26 FIDLEG",
        }

    entries = []
    integrity_failed_ids: list[str] = []
    counts_by_type: dict[str, int] = {}
    has_unacknowledged = False
    has_undisclosed = False
    has_indeterminate = False
    reader = ProtocolReader(db)
    for row in rows:
        ctype = str(getattr(row, "conflict_type", "") or "unknown")
        counts_by_type[ctype] = counts_by_type.get(ctype, 0) + 1
        ack = bool(_safe_int(getattr(row, "client_acknowledged", 0)))
        disclosed = bool(_safe_int(getattr(row, "disclosed_to_client", 0)))
        resolution_state, missing_evidence = _conflict_resolution_state(
            row, disclosed=disclosed, acknowledged=ack
        )
        if resolution_state != "resolved":
            has_unacknowledged = True
        if not disclosed:
            has_undisclosed = True
        if resolution_state in _CONFLICT_INDETERMINATE_STATES:
            has_indeterminate = True
        texts = conflict_text_view(db, row, client_id=getattr(mandate, "client_id", None), reader=reader)
        if texts["text_state"] == PROTOCOL_TEXT_TAMPERED:
            integrity_failed_ids.append(str(getattr(row, "id", "") or ""))
        entries.append({
            "id": getattr(row, "id", None),
            "conflict_type": ctype,
            "description": texts["description"],
            "inducement_provider": getattr(row, "inducement_provider", None),
            "inducement_amount_rappen": getattr(row, "inducement_amount_rappen", None),
            "inducement_frequency": getattr(row, "inducement_frequency", None),
            "disclosed_to_client": disclosed,
            "disclosed_at": getattr(row, "disclosed_at", None),
            "client_acknowledged": ack,
            "client_acknowledged_at": getattr(row, "client_acknowledged_at", None),
            "mitigation_action": texts["mitigation_action"],
            "document_id": getattr(row, "document_id", None),
            "resolution_state": resolution_state,
            "missing_evidence": missing_evidence,
        })

    # Aggregat-Tri-State: EIN Feld, auf das ein Gate oder eine Publikation
    # schauen kann, statt drei Booleans selbst zu verknuepfen (und dabei eine
    # Kombination zu vergessen).
    #
    #   clear            -- alles offengelegt, bestaetigt und belegt
    #   action_required  -- ein Berater muss etwas TUN (offenlegen,
    #                       Bestaetigung einholen, Beleg nachtragen)
    #   indeterminate    -- der Datenstand ist widerspruechlich oder nicht
    #                       lesbar; was zu tun ist, ist selbst unklar
    #
    # `indeterminate` dominiert `action_required`, weil ein widerspruechlicher
    # Satz Zeilen nicht dadurch handlungsreif wird, dass daneben eine klare
    # offene Zeile steht.
    if has_indeterminate:
        evidence_status = "indeterminate"
    elif has_unacknowledged:
        evidence_status = "action_required"
    else:
        evidence_status = "clear"

    result = {
        "entries": entries,
        "counts": {"total": len(entries), "by_type": counts_by_type},
        "has_unacknowledged": has_unacknowledged,
        "has_undisclosed": has_undisclosed,
        "data_unavailable": False,
        "evidence_status": evidence_status,
        "fidleg_basis": "Art. 9 / Art. 26 FIDLEG",
    }
    if integrity_failed_ids:
        # L2c: nur bei veraenderten Freitexten (Kundenkanaele sperren).
        result["integrity_failed_ids"] = integrity_failed_ids
    return result


# ---------------------------------------------------------------------------
# Utilities
# ---------------------------------------------------------------------------

def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------------------
# Sprint U-66 (2026-06-03): FIDLEG-Suitability-Compliance-Audit-Wrapper.
# ---------------------------------------------------------------------------

def _build_cost_disclosure_section(
    db: Session, mandate: Mandate, *, turnover_basis: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Wrapper um services/cost_disclosure.build_cost_disclosure (FIDLEG Art. 8/9
    Kostenausweis Ex-ante) fuer den Advisory-Report-Aggregator. Der Service selbst
    liefert bei fehlender Empfehlung bereits ein 'pending'-Payload; hier zusaetzlich
    fail-closed gegen Import-/Schema-Fehler (degraded, NIE stille 0-Kosten)."""
    try:
        from services.cost_disclosure import build_cost_disclosure
        # COST-RUN-RESOLVER-001: aktuelle TA aus dem Aggregator-Cache, damit
        # der Kostenausweis keine eigene TA-Abfrage braucht (N+1-Guard).
        current_ta = _cached_current_ta(db, mandate)
        # H-306 AUD-DC-05: Umschlagsbasis aus der Depotcheck-Bewertung dieses Berichts.
        return build_cost_disclosure(
            db, mandate, target_allocation_id=getattr(current_ta, "id", None),
            turnover_basis=turnover_basis,
        )
    except Exception:  # noqa: BLE001
        return {
            "available": False,
            "audit_degraded": True,
            "fidleg_basis": "Art. 8 / Art. 9 FIDLEG",
            "note": "Kostenausweis konnte nicht erstellt werden (degraded).",
        }


def _build_suitability_compliance(db: Session, mandate: Mandate) -> dict[str, Any]:
    """Dünner Wrapper über services/suitability_audit.audit_mandate_suitability.

    Liefert pro Mandat einen FIDLEG-Audit-Befund (welche AdvisoryLog-
    Eintraege haben keine Geeignetheitspruefung, welche sind stale,
    welche haben Result-Inkonsistenzen). Read-only, non-breaking.

    Default-Verhalten: bei jedem Schema-/Import-Fehler -> degraded
    leeres Schema, Aggregator crasht NIE.

    Fail-closed (2026-07-18): im Fehlerfall NIE 'is_compliant: True' — ein
    fehlgeschlagenes Audit darf keine Konformitaet behaupten. Stattdessen
    is_compliant=None + audit_degraded=True -> Renderer zeigt 'Pruefung nicht
    moeglich' (amber) statt Gruen.
    """
    try:
        from services.suitability_audit import audit_mandate_suitability
        # N-888-12: Praeferenz-Status nicht laden (Query-Budget, im Report
        # nicht angezeigt); Eignungs-Endpunkt und Gates liefern ihn.
        return audit_mandate_suitability(db, mandate, include_sustainability_preference=False)
    except Exception:  # noqa: BLE001
        return {
            "total_advisory_logs": 0,
            "logs_requiring_suitability": 0,
            "logs_with_suitability": 0,
            "logs_without_suitability": [],
            "freshness_issues": [],
            "result_issues": [],
            "is_compliant": None,
            "audit_degraded": True,
            "fidleg_basis": "Art. 10 / Art. 12 FIDLEG",
        }


# ---------------------------------------------------------------------------
# Sprint U-73+U-74 (2026-06-03): Engine-Modell-Audit-Wrapper.
# ---------------------------------------------------------------------------

def _build_methodology_models(db: Session) -> dict[str, Any]:
    """Wrapper über services/methodology_audit.audit_engine_models.

    Liefert pro Engine-Modell (Nelson-Siegel, KGV-MR, Risikopraemien)
    den Aktivierungs-Status fuer die aktuelle CMA-Version. Read-only,
    non-breaking.

    Robust gegen Schema-/Import-Fehler -> degraded leeres Schema.
    """
    try:
        from services.methodology_audit import audit_engine_models
        return audit_engine_models(db)
    except Exception:  # noqa: BLE001
        return {
            "cma_id": None,
            "cma_version": None,
            "models": [],
            "active_count": 0,
            "methodology_notes": [],
        }


# ---------------------------------------------------------------------------
# Sprint U-69 (2026-06-03): Recommendation-Methodology-Audit-Wrapper.
# ---------------------------------------------------------------------------

def _build_recommendation_methodology(
    db: Session, mandate: Mandate,
) -> dict[str, Any]:
    """Wrapper über services/recommendation_audit.audit_recommendation_methodology.

    Liefert pro Mandat die Methodology-Box (welcher Optimizer-Run lieferte
    die produktive Allokation, mit welchem Status, Seed, n_paths etc.).
    Read-only, non-breaking. Robust gegen Schema-Mismatch -> degraded.
    """
    try:
        from services.recommendation_audit import audit_recommendation_methodology
        # N1-BASELINE-001 (Kontrollrunde 2026-09-25): bereits per-Request
        # gecachte TA uebergeben statt audit_recommendation_methodology()
        # eine zweite, identische TARGET_ALLOCATIONS-Query ausfuehren zu
        # lassen (siehe Docstring dort).
        return audit_recommendation_methodology(db, mandate, current_ta=_cached_current_ta(db, mandate))
    except Exception:  # noqa: BLE001
        # Fail-closed (2026-07-18): kein falsches 'compliant' bei Audit-Fehler.
        return {
            "latest_run": None,
            "latest_active_run": None,
            "total_runs": 0,
            "shadow_count": 0,
            "active_count": 0,
            "fallback_count": 0,
            "is_compliant": None,
            "audit_degraded": True,
            "fidleg_basis": "Art. 16 FIDLEG",
        }


# ---------------------------------------------------------------------------
# Sprint U-22 (2026-06-03): Mandate-Lock-Status-Audit Wrapper.
# ---------------------------------------------------------------------------

def _build_mandate_lock_status(
    db: Session, mandate: Mandate,
) -> dict[str, Any]:
    """Wrapper über services/mandate_lock_audit.audit_mandate_editability.

    Liefert pro Mandat: is_editable + lock_reasons[] + reason-Labels.
    Read-only, non-breaking. Robust gegen Schema-Mismatch -> degraded
    is_editable=True.
    """
    try:
        from services.mandate_lock_audit import audit_mandate_editability
        return audit_mandate_editability(db, mandate)
    except Exception:  # noqa: BLE001
        # Fail-closed (Mega-Audit 2026-08-04, analog Commit 23585cf): ein
        # Totalausfall des Audits (z.B. Import-Fehler) darf NIE als
        # "editierbar" verkauft werden -- is_editable=None statt True.
        return {
            "is_editable": None,
            "lock_reasons": [],
            "lock_reason_labels": {},
            "mandate_status": None,
            "latest_optimizer_status": None,
            "audit_degraded": True,
            "fidleg_basis": "Art. 16 / Art. 11 FIDLEG",
        }


# ---------------------------------------------------------------------------
# Sprint U-21 (2026-06-03): Liquidity-Cascade-Audit Wrapper.
# ---------------------------------------------------------------------------

def _build_liquidity_cascade(
    db: Session, mandate: Mandate,
) -> dict[str, Any]:
    """Wrapper über services/liquidity_cascade_audit.

    Liefert Stage-Classification fuer die aktive TargetAllocation
    (normal/hard_cap/emergency/unknown) + Berater-Hint bei
    Stage-3-Eskalation. Read-only, non-breaking.
    """
    try:
        from services.liquidity_cascade_audit import audit_mandate_liquidity_cascade
        return audit_mandate_liquidity_cascade(db, mandate)
    except Exception:  # noqa: BLE001
        # Mega-Audit (2026-08-04): audit_degraded ergaenzt, damit ein
        # Totalausfall (z.B. Import-Fehler) von "noch keine Allokation
        # vorhanden" unterscheidbar bleibt.
        return {
            "stage": "unknown",
            "stage_label": "Liquidity-Cascade-Stage kann nicht bestimmt werden.",
            "liquidity_bps": None,
            "audit_degraded": True,
            "hard_cap_bps": 300,
            "emergency_cap_bps": 1000,
            "over_hard_cap_by_bps": None,
            "warning_required": False,
            "beratungsgespraech_pruefen": False,
            "fidleg_basis": "Art. 11 / Art. 13 FIDLEG",
        }


# ---------------------------------------------------------------------------
# Roadmap #61 (2026-07-22): Reserve-Erklaerbarkeit im Report.
# ---------------------------------------------------------------------------
#
# Ziel: die Reserve-Herleitung (near-term-shortfall, Ziel-Reserven, SAA-
# Liquiditaets-Ceiling, externe Reserve, "Anderes Vermoegen"-Absorption),
# die services.portfolio_engine._compute_reserve_for_inputs bereits bei der
# Allokations-Generierung berechnet, als Berater-Narrativ im Report sichtbar
# machen. Rein additiv/erklaerend — die angezeigten Reserve-Betraege sind
# IMMER die bei der Allokations-Generierung persistierten Werte
# (reserve_needed_at_generation_rappen / external_reserve_at_generation_rappen)
# und werden hier NIE veraendert.
#
# Luecke (verifiziert 2026-07-22): der Read-/Rebuild-Pfad
# (build_target_payload_from_allocation) ruft _compute_reserve_for_inputs mit
# reasoning=None auf — die granularen Erklaerungstexte, die die Funktion bei
# der Generierung produziert, werden also aktuell NICHT persistiert und
# landen NICHT im Advisory-Report-Payload. Diese Sektion schliesst die
# Luecke, indem sie _compute_reserve_for_inputs — die Single Source of Truth
# fuer die Reserve-Logik — ein zweites Mal rein lesend mit denselben Inputs
# wie der Read-Pfad aufruft, um die reasoning-Liste zu ernten (nicht um neue
# Zahlen zu erzeugen). Nur wenn das frische Ergebnis exakt mit den
# persistierten Totalen uebereinstimmt, wird die Komposition angezeigt
# (fail-closed bei Datendrift seit Generierung — nie eine falsche Herleitung).


def _recompute_reserve_reasoning(
    db: Session, mandate: Mandate, ta: Any, saa_ceiling_bps: int,
) -> dict[str, Any] | None:
    """Ruft die Engine-Funktion `_compute_reserve_for_inputs` (Single Source
    of Truth, services/portfolio_engine.py) mit frischer reasoning-Liste auf,
    unter Verwendung derselben Inputs wie `build_target_payload_from_allocation`
    (Cashflows inkl. vermoegensgetriebener Ableitungen, Ziele, Wealth-Inflows,
    Mandats-Praeferenzen-Snapshot der TA). Reine Lese-Operation ohne DB-Writes.

    Gibt None bei jeglichem Fehler zurueck — der Aufrufer faellt dann auf die
    persistierten Totale ohne granulare Komposition zurueck (fail-closed).

    ADR-1b: Nachrechnung unter dem gespeicherten Bewertungsstichtag der TA;
    reale Ausgabenziele mit demselben Ziel-Inflationspfad wie die Engine
    (GOAL-REAL-SPENDING-INFLATION-PARITY-001).
    """

    stored = parse_valuation_date(getattr(ta, "valuation_date", None))
    if stored is not None and bound_valuation_date_or_none() != stored:
        with bound_valuation_date(stored):
            return _recompute_reserve_reasoning(db, mandate, ta, saa_ceiling_bps)
    from models.wealth import WealthInflow, WealthPosition
    from services.cashflow_timeline import recurring_net_cashflow_series, totals_for_year
    from services.portfolio_engine import (
        _allocation_snapshot_preferences,
        _compute_reserve_for_inputs,
        _convert_position_amount_to_target_currency,
        _current_planning_inflation_bps,
        _goal_inflation_series_bps,
        _inflation_path_series,
        _normalize_preferences,
        _simulation_horizon_years,
        _unlocked_other_assets_rappen,
        _wealth_inflow_series_rappen,
    )
    from services.portfolio_engine_pension_positions import pension_payout_view
    from services.wealth_cashflows import adjusted_derived_ids, derive_tax_cashflow, derive_wealth_cashflows

    prefs = _normalize_preferences(_allocation_snapshot_preferences(ta))
    goals = list(_cached_active_goals(db, mandate))

    positions = (
        db.query(WealthPosition)
        .filter(
            WealthPosition.client_id == mandate.client_id,
            WealthPosition.deleted_at.is_(None),
            WealthPosition.is_active == 1,
        )
        .all()
    )

    # FX-DRIFT-001 (Audit-Finding, 2026-10-07): fx_source/target_currency
    # mussten HIER (vor den Wealth-Summen) verfuegbar sein, nicht erst nach
    # ihnen -- siehe untenstehende Korrektur der Summen selbst.
    # 2026-07-24 (Generalaudit): Fallback auf FXRateSource() statt None --
    # FXRateSource.from_db() faengt intern schon jeden Fehler ab und faellt
    # selbst auf Default-Kurse zurueck; dieser aeussere except greift
    # praktisch nie. fx_source=None wuerde die Konvertierung komplett
    # deaktivieren statt eine Naeherung zu zeigen.
    fx_source = _cached_fx_source(db, mandate)
    target_currency = str(getattr(mandate, "base_currency", "CHF") or "CHF").upper()

    # FX-DRIFT-001 (Audit-Finding, 2026-10-07): diese Summen fielen bisher aus
    # dem Rahmen ihres eigenen Docstrings ("repliziert portfolio_engine.py's
    # Formel") -- sie summierten current_value_rappen roh, ohne die direkt
    # darunter berechnete fx_source/target_currency ueberhaupt zu nutzen.
    # Fuer jede Position in Fremdwaehrung (seit BASE-CURRENCY-HARDCODED-001
    # moeglich) driftete das Ergebnis vom persistierten, korrekt konvertierten
    # advisory_wealth_rappen ab -> faelschlicher drift_detected=True (siehe
    # Aufrufer unten) rein wegen Waehrungsmix, nicht wegen echter Aenderung.
    # Fix: dieselben Engine-Helfer wiederverwenden statt die Formel ein
    # drittes Mal haendisch zu duplizieren (Single Source of Truth).
    advisory_wealth_rappen = sum(
        _convert_position_amount_to_target_currency(pos, fx_source, target_currency)
        for pos in positions
        if str(getattr(pos, "assignment", "")) == "Beratungsvermögen"
    )
    # Sprint B2 (portfolio_engine): Anderes-Vermoegen-Schloss-Pool, der die
    # externe Reserve reduzieren kann. PENSION-AVAILABILITY-001 (Verfuegbarkeits-
    # Pruefung) und PROPERTY-COLLATERAL-001 (Mortgage-Netting) sind beide schon
    # in portfolio_engine._unlocked_other_assets_rappen() umgesetzt -- hier
    # direkt wiederverwendet statt dupliziert (schliesst zugleich FX-DRIFT-001
    # fuer diesen Pool, der vorher ebenfalls unkonvertiert summierte).
    unlocked_other_assets_rappen = _unlocked_other_assets_rappen(
        positions, fx_source=fx_source, target_currency=target_currency
    )
    # Roadmap #39 (2026-08-07): Gesamtvermoegen (netto, wie in portfolio_engine.py
    # _load_allocation_inputs/build_target_payload_from_allocation) als Basis fuer
    # die geschaetzte Vermoegenssteuer -- dieselbe Formel wie dort, damit diese
    # "Nachrechnung" nicht von einer schmaleren Beratungsvermoegen-Basis ausgeht
    # (haette die Steuer sonst unterschaetzt statt nur inkonsistent zu sein).
    total_liabilities_rappen = sum(
        _convert_position_amount_to_target_currency(pos, fx_source, target_currency)
        for pos in positions
        if str(getattr(pos, "assignment", "")) == "Verbindlichkeit"
    )
    total_assets_rappen = sum(
        _convert_position_amount_to_target_currency(pos, fx_source, target_currency)
        for pos in positions
        if str(getattr(pos, "assignment", "")) != "Verbindlichkeit"
    )
    total_wealth_rappen = max(0, total_assets_rappen - total_liabilities_rappen)

    cashflows = list(_cached_active_cashflows(db, str(mandate.client_id)))
    cashflows = (
        cashflows
        # H-299 P3: uebernommene Posten zaehlen als Zeile (auch ausgeschlossen
        # ersetzen sie den Vorschlag), nicht zusaetzlich abgeleitet.
        + derive_wealth_cashflows(positions, adjusted_ids=adjusted_derived_ids(
            _cached_active_cashflow_rows(db, str(mandate.client_id))
        ))
        + derive_tax_cashflow(mandate, total_wealth_rappen)
    )

    # CMA-EFFECTIVE-DATE-001: dieselbe CMA wie die Engine (Jurisdiktion des
    # Mandats, Gueltigkeitsfenster) statt der juengsten is_current-Zeile.
    from services.jurisdiction.resolve import (
        resolve_effective_cma_or_none,
        resolve_mandate_jurisdiction,
    )
    cma = resolve_effective_cma_or_none(
        db, resolve_mandate_jurisdiction(mandate), getattr(mandate, "tenant_id", None),
    )
    if cma is None:
        return None

    cashflow_totals = totals_for_year(cashflows, fx_source=fx_source, target_currency=target_currency)
    recurring_net_cashflow_rappen = (
        cashflow_totals["recurring_income_rappen"] - cashflow_totals["recurring_expense_rappen"]
    )
    projection_years = _simulation_horizon_years(prefs["simulation"], goals, mandate)
    cf_inflation_series_bps = _inflation_path_series(cma, projection_years, cashflow_totals["year"])
    recurring_cashflow_projection_series_rappen = recurring_net_cashflow_series(
        cashflows,
        projection_years,
        start_year=cashflow_totals["year"],
        inflation_series_bps=cf_inflation_series_bps,
        fx_source=fx_source,
        target_currency=target_currency,
    )

    inflows = list(_cached_active_inflows(db, str(mandate.client_id)))
    # CASHFLOW-TAB-PENSION-PAYOUTS-001 (2026-10-21): Zufluss-Scope wie die
    # Engine (mandatslose + dieses Mandat) und automatische Vorsorgebezuege aus
    # DERSELBEN Ledger-Quelle (PensionTransferLedgerV1 via pension_payout_view).
    # INFLOW-CERTAINTY-001: unsichere Zufluesse senken die Reserve nicht
    # (identisch zum Engine-Pfad, services/wealth_inflow_certainty.py);
    # verknuepfte Vorsorgebezuege sind immer "sicher".
    from services.wealth_inflow_certainty import certain_inflows

    inflows = certain_inflows([
        inflow for inflow in inflows
        if not getattr(inflow, "mandate_id", None) or inflow.mandate_id == mandate.id
    ])
    inflow_projection_series_rappen = pension_payout_view(
        _wealth_inflow_series_rappen(
            inflows, projection_years, cashflow_totals["year"], cf_inflation_series_bps,
            fx_source=fx_source, target_currency=target_currency,
        ),
        positions,
        inflows,
        start_year=cashflow_totals["year"],
        fx_source=fx_source,
        target_currency=target_currency,
        mandate=mandate,
    ).inflow_series_rappen

    reasoning: list[str] = []
    fresh_needed_rappen, fresh_external_rappen = _compute_reserve_for_inputs(
        goals=goals,
        limits_prefs=prefs["limits"],
        asset_class_prefs=prefs["assetClasses"],
        recurring_net_cashflow_rappen=recurring_net_cashflow_rappen,
        recurring_cashflow_projection_series_rappen=recurring_cashflow_projection_series_rappen,
        advisory_wealth_rappen=advisory_wealth_rappen,
        saa_liquidity_ceiling_bps=saa_ceiling_bps,
        reasoning=reasoning,
        unlocked_other_assets_rappen=unlocked_other_assets_rappen,
        inflow_projection_series_rappen=inflow_projection_series_rappen,
        goal_inflation_series_bps=_goal_inflation_series_bps(
            cma, projection_years, cashflow_totals["year"],
            planning_inflation_bps=_current_planning_inflation_bps(db, mandate),
        ),
    )
    return {
        "reserve_needed_rappen": fresh_needed_rappen,
        "external_reserve_rappen": fresh_external_rappen,
        "advisory_wealth_rappen": advisory_wealth_rappen,
        "reasoning": reasoning,
    }


def _build_reserve_explainability(db: Session, mandate: Mandate) -> dict[str, Any]:
    """Sektion 28 (additiv, Roadmap #61) — Reserve-Erklaerbarkeit.

    Zeigt, WARUM die aktuelle Soll-Allokation eine Liquiditaetsreserve
    ausweist (near-term-Cashflow-Shortfall, Nahziele, manuelle Vorgabe) und
    ob/warum eine externe Reserve empfohlen wird (SAA-Liquiditaets-Ceiling
    ueberschritten), inkl. "Anderes Vermoegen"-Absorption falls zutreffend.

    Zahlen-Ground-Truth sind ausschliesslich die bei Allokations-Generierung
    persistierten Felder `reserve_needed_at_generation_rappen` /
    `external_reserve_at_generation_rappen` der aktuellen TargetAllocation —
    diese werden hier NIE neu berechnet oder ueberschrieben. Die granulare
    Komposition (Narrativ) wird nur gezeigt, wenn eine frische, rein lesende
    Nachrechnung ueber dieselbe Engine-Funktion exakt dieselben Totale
    liefert (sonst: Datendrift, Komposition wird unterdrueckt, Hinweis statt
    falscher Herleitung).

    Fail-closed: jeder Fehler (fehlende TA, Schema-Mismatch, Exception in der
    Nachrechnung) degradiert auf ein leeres/neutrales Schema statt zu
    crashen oder falsche Zahlen zu zeigen.
    """
    empty: dict[str, Any] = {
        "available": False,
        "reserve_needed_rappen": None,
        "external_reserve_rappen": None,
        "saa_liquidity_ceiling_bps": None,
        "external_reserve_recommended": False,
        "external_reserve_reason": None,
        "other_assets_absorption_rappen": None,
        "composition_available": False,
        "narrative": [],
        "drift_detected": False,
        "hinweis": "Keine Reserve-Herleitung verfügbar (keine aktive Soll-Allokation).",
        "fidleg_basis": "Art. 8 / Art. 9 FIDLEG (Transparenz Kosten- und Anlageentscheid)",
    }
    try:
        ta = _cached_current_ta(db, mandate)
        if ta is None:
            return empty

        raw_needed = getattr(ta, "reserve_needed_at_generation_rappen", None)
        raw_external = getattr(ta, "external_reserve_at_generation_rappen", None)
        if raw_needed is None or raw_external is None:
            return {
                **empty,
                "hinweis": (
                    "Diese Soll-Allokation stammt aus einer Phase ohne persistierte "
                    "Reserve-Audit-Felder (Legacy). Bitte Strategie neu berechnen, "
                    "damit eine Reserve-Herleitung angezeigt werden kann."
                ),
            }

        reserve_needed_rappen = _safe_int(raw_needed)
        external_reserve_rappen = _safe_int(raw_external)

        from services.portfolio_engine import _SAA_LIQUIDITY_HARD_CAP_BPS
        band_liquidity_max_bps = getattr(ta, "band_liquidity_max_bps", None)
        saa_ceiling_bps = min(
            int(band_liquidity_max_bps) if band_liquidity_max_bps is not None
            else int(_SAA_LIQUIDITY_HARD_CAP_BPS),
            int(_SAA_LIQUIDITY_HARD_CAP_BPS),
        )

        if reserve_needed_rappen <= 0:
            return {
                **empty,
                "available": True,
                "reserve_needed_rappen": 0,
                "external_reserve_rappen": 0,
                "saa_liquidity_ceiling_bps": saa_ceiling_bps,
                "composition_available": True,
                "narrative": ["Für dieses Mandat besteht aktuell kein zusätzlicher Liquiditätsreserve-Bedarf."],
                "hinweis": None,
            }

        composition_available = False
        drift_detected = False
        narrative: list[str] = []
        other_assets_absorption_rappen: int | None = None

        try:
            fresh = _recompute_reserve_reasoning(db, mandate, ta, saa_ceiling_bps)
        except Exception:  # noqa: BLE001
            fresh = None

        if fresh is not None and (
            fresh["reserve_needed_rappen"] == reserve_needed_rappen
            and fresh["external_reserve_rappen"] == external_reserve_rappen
        ):
            composition_available = True
            narrative = list(fresh["reasoning"])
            advisory_wealth_rappen = int(fresh["advisory_wealth_rappen"] or 0)
            saa_reserve_rappen = int(round(saa_ceiling_bps * advisory_wealth_rappen / 10000))
            pre_absorption_external_rappen = max(0, reserve_needed_rappen - saa_reserve_rappen)
            other_assets_absorption_rappen = max(
                0, pre_absorption_external_rappen - external_reserve_rappen,
            )
        elif fresh is not None:
            drift_detected = True

        external_reserve_recommended = external_reserve_rappen > 0
        external_reserve_reason = (
            "Der Liquiditätsbedarf übersteigt die strategische SAA-Liquiditäts-"
            f"Obergrenze von {saa_ceiling_bps / 100:.1f}%. Der Überschuss wird als "
            "externe Reserve ausserhalb des Beratungsmandats empfohlen."
            if external_reserve_recommended else None
        )

        hinweis = None
        if drift_detected:
            hinweis = (
                "Hinweis: Die Reserve-Zusammensetzung konnte nicht im Detail "
                "hergeleitet werden, weil sich Cashflows, Ziele oder Präferenzen "
                "seit der letzten Allokations-Generierung geändert haben. Die "
                "angezeigten Reserve-Beträge sind unverändert die bei der "
                "Generierung persistierten Werte. Strategie neu berechnen, um die "
                "Herleitung zu aktualisieren."
            )
        elif not composition_available:
            hinweis = (
                "Hinweis: Reserve-Zusammensetzung konnte nicht ermittelt werden."
            )

        return {
            "available": True,
            "reserve_needed_rappen": reserve_needed_rappen,
            "external_reserve_rappen": external_reserve_rappen,
            "saa_liquidity_ceiling_bps": saa_ceiling_bps,
            "external_reserve_recommended": external_reserve_recommended,
            "external_reserve_reason": external_reserve_reason,
            "other_assets_absorption_rappen": other_assets_absorption_rappen,
            "composition_available": composition_available,
            "narrative": narrative,
            "drift_detected": drift_detected,
            "hinweis": hinweis,
            "fidleg_basis": "Art. 8 / Art. 9 FIDLEG (Transparenz Kosten- und Anlageentscheid)",
        }
    except Exception:  # noqa: BLE001
        return empty


# ---------------------------------------------------------------------------
# Sprint U-94 (2026-06-05): Optimizer-Run-History (Sektion 24).
# ---------------------------------------------------------------------------

# Anzahl der zuletzt persistierten Runs die in der Berater-Sicht
# aufgelistet werden. Mehr als 10 wird unuebersichtlich; Compliance kann
# via Admin-Endpoint die volle Liste abrufen.
_OPTIMIZER_RUN_HISTORY_LIMIT = 10


def _build_optimizer_run_history(
    db: Session, mandate: Mandate,
) -> dict[str, Any]:
    """Liefert die letzten N Solver-Laufe fuer das Mandat als Audit-Trace.

    Quelle: models.allocation.OptimizerRun (persistiert vom
    portfolio_engine bei shadow_stochastic/stochastic-Modus). House-Matrix
    laeuft kein Solver -> kein Run persistiert.

    Liefert pro Run die Berater-relevanten Felder (run_at/mode/role/method/
    status/seed/iterations/objective_value_milli) — *keine* der
    JSON-Reasoning-Payloads, da fuer die Sektion 24 zu lang.

    Robust gegen Schema-Mismatch (Tabelle fehlt/leere FK) -> leere Liste.
    """
    try:
        from models.allocation import OptimizerRun

        runs = (
            db.query(OptimizerRun)
            .filter(OptimizerRun.mandate_id == mandate.id)
            .order_by(OptimizerRun.run_at.desc())
            .limit(_OPTIMIZER_RUN_HISTORY_LIMIT)
            .all()
        )
        items = [
            {
                "id": str(getattr(r, "id", "") or ""),
                "run_at": str(getattr(r, "run_at", "") or ""),
                "optimizer_mode": str(getattr(r, "optimizer_mode", "") or ""),
                "role": str(getattr(r, "role", "") or ""),
                "method": str(getattr(r, "method", "") or ""),
                "status": str(getattr(r, "status", "") or ""),
                "seed": _safe_int(getattr(r, "seed", 0)),
                "n_iterations": _safe_int(getattr(r, "n_iterations", 0)),
                "n_paths": _safe_int(getattr(r, "n_paths", 0)),
                "objective_value_milli": _safe_int(getattr(r, "objective_value_milli", 0)) or None,
                "target_allocation_id": (
                    str(getattr(r, "target_allocation_id", "") or "") or None
                ),
            }
            for r in runs
        ]
        total = (
            db.query(OptimizerRun)
            .filter(OptimizerRun.mandate_id == mandate.id)
            .count()
        )
        return {
            "items": items,
            "limit": _OPTIMIZER_RUN_HISTORY_LIMIT,
            "total_persisted": total,
            "fidleg_basis": "Art. 9 / Art. 14 FIDLEG (Nachvollziehbarkeit Empfehlungs-Methodik)",
        }
    except Exception:  # noqa: BLE001
        return {
            "items": [],
            "limit": _OPTIMIZER_RUN_HISTORY_LIMIT,
            "total_persisted": 0,
            "fidleg_basis": "Art. 9 / Art. 14 FIDLEG (Nachvollziehbarkeit Empfehlungs-Methodik)",
            "error": "Optimizer-Run-History konnte nicht geladen werden.",
        }


# ---------------------------------------------------------------------------
# Sprint C2-Wiring (2026-06-08): Engine-Configuration fuer Compliance-Audit-PDF.
# ---------------------------------------------------------------------------

_IS_AKTIV_PATTERNS = ("importance sampling aktiv", "is aktiv", "is-aktiv")
_IS_INAKTIV_PATTERNS = ("importance sampling inaktiv", "is inaktiv", "is-inaktiv")


def _detect_is_status_from_reasoning(reasoning_text: str) -> tuple[bool, str]:
    """Sprint C2 (2026-06-08): Parst die OptimizerRun.reasoning_json (lowercased)
    nach IS-Status. Konvention aus P1: solver.py schreibt entweder
    'Importance Sampling AKTIV (...)' oder 'Importance Sampling INAKTIV (...)'.

    Returns (is_active, reason_excerpt). reason_excerpt ist der erste relevante
    Reasoning-Eintrag fuer das Audit-Display.
    """
    lower = reasoning_text.lower()
    if any(p in lower for p in _IS_AKTIV_PATTERNS):
        return True, "Importance Sampling aktiv (Tail-Schutz für Shortfall-Berechnung)"
    if any(p in lower for p in _IS_INAKTIV_PATTERNS):
        return False, "Standard-MC (uniformer Sample-Mean)"
    return False, ""


def _detect_tax_mode_from_settings() -> str:
    """Sprint C2: liest Tax-Mode aus Settings/Defaults.

    Aktuell: scenario_engine default 'median' (Backwards-Compat). HNW-Caller
    koennen 'binned' setzen — sichtbar machen ob ein anderes Mode aktiv ist.
    """
    try:
        from config import settings
        # Settings-Hooks falls in Zukunft pro-Mandate-Tax-Mode-Konfiguration
        # eingefuehrt wird. Aktuell: konservativer Default 'median'.
        return str(getattr(settings, "mc_default_tax_mode", "median") or "median")
    except Exception:
        return "median"


def _detect_sub_allocation_aware(db: Session, mandate: Mandate) -> bool:
    """Sprint C2: True wenn das Mandate eine Sub-Allocation gepflegt hat
    (`SubAllocation`-Tabelle oder TargetAllocation-Sub-Felder). False sonst.

    Defensive: bei Schema-Mismatch / Tabelle fehlt -> False, kein Crash.
    """
    try:
        from models.allocation import TargetAllocation
        ta = (
            db.query(TargetAllocation)
            .filter(
                TargetAllocation.mandate_id == mandate.id,
                TargetAllocation.is_active == 1,
            )
            .order_by(TargetAllocation.created_at.desc())
            .first()
        )
        if not ta:
            return False
        sub_json = getattr(ta, "sub_allocation_json", "") or ""
        if sub_json and sub_json.strip() not in ("", "[]", "{}", "null"):
            return True
        return False
    except Exception:
        return False


def _build_engine_configuration(
    db: Session, mandate: Mandate,
) -> dict[str, Any]:
    """Sprint C2-Wiring (2026-06-08): Engine-Configuration fuer
    Compliance-Audit-Block.

    Extrahiert den IS-Status aus der LETZTEN OptimizerRun.reasoning_json.
    Falls keine OptimizerRun existiert (House-Matrix-Mode), wird das mit
    optimizer_mode='house_matrix' kommuniziert.

    Felder im Output (gelesen von services.pdf.components.compliance_audit
    ._engine_configuration_block):
    - importance_sampling_active: bool
    - importance_sampling_reason: str (menschen-lesbar)
    - tax_mode: 'median'|'binned'|'per_path'
    - sub_allocation_aware: bool
    - optimizer_mode: 'house_matrix'|'stochastic'|'shadow_stochastic'
    """
    is_active = False
    is_reason = ""
    optimizer_mode = "house_matrix"
    try:
        from models.allocation import OptimizerRun
        latest_run = (
            db.query(OptimizerRun)
            .filter(OptimizerRun.mandate_id == mandate.id)
            .order_by(OptimizerRun.run_at.desc())
            .first()
        )
        if latest_run is not None:
            optimizer_mode = str(getattr(latest_run, "optimizer_mode", "") or "stochastic")
            reasoning_raw = str(getattr(latest_run, "reasoning_json", "") or "")
            if reasoning_raw:
                # reasoning_json kann list[str] sein — wir suchen text-basiert
                is_active, is_reason = _detect_is_status_from_reasoning(reasoning_raw)
    except Exception:
        # Defensive: Schema-Mismatch / fehlende OptimizerRun-Tabelle -> Defaults
        pass

    tax_mode = _detect_tax_mode_from_settings()
    sub_alloc_aware = _detect_sub_allocation_aware(db, mandate)

    return {
        "importance_sampling_active": is_active,
        "importance_sampling_reason": is_reason,
        "tax_mode": tax_mode,
        "sub_allocation_aware": sub_alloc_aware,
        "optimizer_mode": optimizer_mode,
        "audit_basis": "Risiko-Engine-Konfiguration zum Zeitpunkt der letzten Strategie-Berechnung.",
    }


# ---------------------------------------------------------------------------
# Sprint U-97 (2026-06-06): Performance-Attribution (Brinson) als Sektion 25.
# ---------------------------------------------------------------------------

# H-292 D8: die Attribution rechnet mit Erwartungswerten (Kapitalmarktannahmen).
PERFORMANCE_ATTRIBUTION_RETURN_BASIS = "expected_cma_returns"
PERFORMANCE_ATTRIBUTION_LABEL = "Performance-Attribution auf Basis erwarteter Renditen"

def _build_performance_attribution(
    db: Session, mandate: Mandate,
) -> dict[str, Any]:
    """Liefert Brinson-Attribution (Allocation/Selection/Interaction) der
    aktuellen TargetAllocation vs House-Matrix-Default fuer das Mandat.

    Quelle Portfolio-Weights: aktive TargetAllocation (target_*_bps Felder).
    Quelle Benchmark-Weights: HouseMatrix-Default fuer den Risk-Score des
    Mandat-Risikoprofils.
    Quelle Returns: aktuelle CMA-Erwartungen pro Bucket.

    In Ares' forward-looking Framework sind benchmark_returns == portfolio_returns
    pro Bucket (gleiche CMA). Daher Selection ≈ 0, Interaction ≈ 0; nur
    Allocation-Effekt zeigt den Wert der SAA-Tilts vs Benchmark.

    Robust gegen Schema-Mismatch -> degraded mit `error`-Key.
    """
    try:
        from models.allocation import (
            OptimizerPolicy,
            TargetAllocation,
        )
        from services.performance_attribution import (
            BUCKET_KEYS,
            compute_brinson_attribution,
        )

        ta = (
            db.query(TargetAllocation)
            .filter(
                TargetAllocation.mandate_id == mandate.id,
                TargetAllocation.is_current == 1,
                TargetAllocation.deleted_at.is_(None),
            )
            .first()
        )
        if ta is None:
            return _performance_attribution_empty("Keine aktive TargetAllocation.")
        # MC-CONTEXT-001: die Attribution projiziert die Soll-Gewichte mit
        # CMA-Erwartungen (forward-looking) -- gleicher Gate wie MC/Stress.
        gate = _cached_projection_gate(db, mandate)
        if gate.is_hidden:
            return _performance_attribution_empty(gate.note or str(gate.hint))

        # Portfolio-Weights aus TA
        portfolio_weights = {
            "equities": _safe_int(getattr(ta, "target_equities_bps", 0)),
            "bonds": _safe_int(getattr(ta, "target_bonds_bps", 0)),
            "real_estate": _safe_int(getattr(ta, "target_real_estate_bps", 0)),
            "alternatives": _safe_int(getattr(ta, "target_alternatives_bps", 0)),
            "liquidity": _safe_int(getattr(ta, "target_liquidity_bps", 0)),
        }

        # Benchmark-Weights aus HouseMatrix fuer den Risk-Score des Mandats.
        # Kontrollrunde 2026-09-20: nutzt _cached_current_ra_is_current statt
        # einer eigenen dritten Query ohne deleted_at-Filter -- sonst haette
        # ein soft-geloeschtes RiskAssessment (is_current=1, aber deleted_at
        # gesetzt) hier als Benchmark-Basis durchgehen koennen (identische
        # Bugklasse wie FIDLEG-STATE-003, siehe _cached_current_ra_is_current
        # Docstring).
        ra = _cached_current_ra_is_current(db, mandate)
        # BENCHMARK-ATTRIBUTION-SCORE-001 (Core-Coverage-Audit 2026-10-05):
        # final_score_x10 ist 0..100-skaliert; HouseMatrix.score_from/score_to
        # sind 1..10-skaliert. Der Rohwert direkt verglichen fand fast nie eine
        # passende Zeile und degradierte fuer die meisten gueltigen Scores auf
        # _performance_attribution_empty(). score_bucket_from_assessment()
        # macht exakt dieselbe 0..100 -> 1..10-Abbildung, die
        # _depotcheck_house_matrix_benchmark() (routers/pdf_reports.py) fuer
        # denselben fachlichen Vergleich bereits korrekt verwendet.
        # SUITABILITY-DETECTOR-AVAILABILITY-001: dieselbe eindeutige
        # Bucket-Aufloesung wie Suitability-Detektor und Depotcheck
        # (services.suitability_cap_check). Vorher ``.first()`` (ueberlappende
        # Zeilen still nach DB-Reihenfolge) und ``risk_score > 0`` -- ein
        # gueltiger Score 0 (Kapitalschutz, Bucket 1) bekam nie eine Referenz.
        # Fehlend/mehrdeutig wird mit Reason-Code ausgewiesen.
        from services.suitability_cap_check import (
            resolve_house_matrix_for_assessment,
        )

        resolution = resolve_house_matrix_for_assessment(
            db,
            assessment=ra,
            policy_id=getattr(ta, "policy_id", None),
        )
        if resolution.row is None:
            empty = _performance_attribution_empty(
                "Keine eindeutige House-Matrix-Referenz für das Risikoprofil "
                f"({resolution.reason_code}): {resolution.detail}"
            )
            empty["reason_code"] = resolution.reason_code
            return empty
        hm_row = resolution.row
        benchmark_weights = {
            "equities": _safe_int(getattr(hm_row, "equity_target_bps", 0)),
            "bonds": _safe_int(getattr(hm_row, "bonds_target_bps", 0)),
            "real_estate": _safe_int(getattr(hm_row, "real_estate_target_bps", 0)),
            "alternatives": _safe_int(getattr(hm_row, "alt_target_bps", 0)),
            "liquidity": _safe_int(getattr(hm_row, "liq_target_bps", 0)),
        }

        # Returns aus aktueller CMA (gleich fuer Portfolio + Benchmark)
        # CMA-EFFECTIVE-DATE-001: dieselbe CMA wie die Engine.
        from services.jurisdiction.resolve import (
            resolve_effective_cma_or_none,
            resolve_mandate_jurisdiction,
        )
        cma = resolve_effective_cma_or_none(
            db, resolve_mandate_jurisdiction(mandate), getattr(mandate, "tenant_id", None),
        )
        if cma is None:
            return _performance_attribution_empty(
                "Keine aktuelle CMA verfügbar."
            )
        returns_bps = {
            "equities": _safe_int(getattr(cma, "equity_ch_return_bps", 0)),
            "bonds": _safe_int(getattr(cma, "bonds_chf_ig_return_bps", 0)),
            "real_estate": _safe_int(getattr(cma, "real_estate_ch_return_bps", 0)),
            "alternatives": _safe_int(getattr(cma, "alternatives_gold_return_bps", 0)),
            "liquidity": _safe_int(getattr(cma, "liquidity_return_bps", 0)),
        }

        result = compute_brinson_attribution(
            portfolio_weights_bps=portfolio_weights,
            benchmark_weights_bps=benchmark_weights,
            portfolio_returns_bps=returns_bps,
        )
        payload = result.to_dict()
        payload["method"] = "brinson_fachler_hood_1986"
        payload["benchmark_source"] = "house_matrix_default_for_risk_score"
        # H-292 D8: gerechnet mit den erwarteten Renditen der Kapitalmarkt-
        # annahmen, nicht mit realisierten Renditen -> so beschriftet.
        payload["return_basis"] = PERFORMANCE_ATTRIBUTION_RETURN_BASIS
        payload["label"] = PERFORMANCE_ATTRIBUTION_LABEL
        payload["fidleg_basis"] = (
            "Art. 9 / Art. 14 FIDLEG (Methoden-Transparenz vs Benchmark)"
        )
        return payload
    except Exception as exc:  # noqa: BLE001
        return _performance_attribution_empty(
            f"{PERFORMANCE_ATTRIBUTION_LABEL} konnte nicht berechnet werden: {exc}"
        )


def _performance_attribution_empty(reason: str) -> dict[str, Any]:
    """Default-Payload wenn keine Berechnung moeglich (UI zeigt 'nicht beurteilbar')."""
    return {
        "buckets": [],
        "total_portfolio_return_bps": 0,
        "total_benchmark_return_bps": 0,
        "total_excess_return_bps": 0,
        "total_allocation_effect_bps": 0,
        "total_selection_effect_bps": 0,
        "total_interaction_effect_bps": 0,
        "method": "brinson_fachler_hood_1986",
        "benchmark_source": "house_matrix_default_for_risk_score",
        "return_basis": PERFORMANCE_ATTRIBUTION_RETURN_BASIS,
        "label": PERFORMANCE_ATTRIBUTION_LABEL,
        "fidleg_basis": (
            "Art. 9 / Art. 14 FIDLEG (Methoden-Transparenz vs Benchmark)"
        ),
        "error": reason,
    }


def apply_fx_wealth_totals(db, clients: list[dict], *, tenant_id=None) -> None:
    """K1 / CK-01 (Dashboard-Liste): Betraege je Kunde zeilenweise ueber die
    strikte FX-Basis (services.fx_basis.compute_wealth_totals), nie die nominale
    Mischsumme der View. Ein FX-Block betrifft nur diesen Kunden: Betraege None
    plus ``amount_block_reason_code``; die Liste bleibt lesbar."""
    ids = [c["client_id"] for c in clients]
    if not ids:
        return
    positions: dict = {cid: [] for cid in ids}
    for pos in db.query(WealthPosition).filter(
        WealthPosition.client_id.in_(ids), WealthPosition.deleted_at.is_(None), WealthPosition.is_active == 1,
    ).all():
        positions[pos.client_id].append(pos)
    mandates: dict = {cid: [] for cid in ids}
    for mandate in db.query(Mandate).filter(Mandate.client_id.in_(ids), Mandate.deleted_at.is_(None)).all():
        mandates[mandate.client_id].append(mandate)
    amount_keys = ("gross_wealth_rappen", "liabilities_rappen", "net_worth_rappen", "advisory_wealth_rappen",
                   "net_worth_chf", "advisory_wealth_chf")
    for c in clients:
        cid = c["client_id"]
        try:
            totals = compute_wealth_totals(db, positions[cid], mandates[cid], tenant_id=tenant_id)
        except DomainError as exc:
            c.update({key: None for key in amount_keys})
            c.update(amount_currency=None, fx_basis_hash=None, amount_block_reason_code=str(exc.reason_code))
            continue
        c.update(
            gross_wealth_rappen=totals.gross_wealth_rappen, liabilities_rappen=totals.liabilities_rappen,
            net_worth_rappen=totals.net_worth_rappen, advisory_wealth_rappen=totals.advisory_wealth_rappen,
            net_worth_chf=totals.net_worth_rappen / 100, advisory_wealth_chf=totals.advisory_wealth_rappen / 100,
            amount_currency=totals.amount_currency, fx_basis_hash=totals.fx_basis_hash,
            amount_block_reason_code=None,
        )
