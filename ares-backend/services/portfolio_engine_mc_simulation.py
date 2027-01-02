"""ADR-014, Schritt 5: MC-Simulation, extrahiert aus
`services/portfolio_engine.py` (God-Modul-Split, Welle 3.2).

Reine Datei-Grenz-Verschiebung, 0 Zeilen Fachlogik-Aenderung: die Funktionen
unten sind Byte-fuer-Byte-Kopien ihrer vormaligen Definitionen in
`portfolio_engine.py`. Zum Zeitpunkt dieser Extraktion (nach den bereits
angewandten Schritten 1-3 -- Gesamtvermoegen, Live-Rebalancing, CMA) lag der
Cluster in zwei physisch getrennten Blöcken: Zeilen 1096-1322 (Simulation-
Preferences-Parsing + deterministische Bucket-Pfad-Simulation) und Zeilen
1393-1549 (`_build_simulation_payload`) sowie Zeilen 2016-2769 (Monte-Carlo-
Statistik-Primitiven bis zum Kern-MC-Loop). Dazwischen (Zeilen 1323-1392 und
1550-2015) liegen Payload-Bau-/Goal-Metadaten-Funktionen (`_build_asset_class_
assumptions`, `_goal_hardness_key`, `_build_goal_analysis` etc.), die NICHT
Teil dieses Clusters sind und unangetastet in `portfolio_engine.py` bleiben.
`portfolio_engine.py` re-exportiert die Namen unten weiterhin unter denselben
Namen (Rueckwaerts-Kompatibilitaet fuer `services/advisory_report.py`, das
`_simulation_horizon_years` direkt importiert, sowie fuer alle bestehenden
Tests, die z.B. `from services.portfolio_engine import _run_allocation_monte_
carlo` o.ae. nutzen).

Exhaustive Grep-Verifikation (siehe Task-Report fuer Details): der einzige
tatsaechliche EXTERNE Nicht-Test-Konsument des gesamten Clusters ist
`_simulation_horizon_years` (importiert von `services/advisory_report.py`,
Zeile 3140). Alle anderen scheinbaren Treffer in `services/optimizer/*.py`,
`models/allocation.py`, `schemas/allocation.py`, `services/cma_import.py`
und `services/rates/ns_calibration_2024.py` sind entweder Doc-Kommentare
("konsistent zu portfolio_engine._run_allocation_monte_carlo") oder
unabhaengige DB-/Schema-Felder mit zufaellig gleichem `*_return_bps`-Suffix
(z.B. `bonds_chf_ig_return_bps`) -- KEINE echten Imports/Aufrufe. Ebenso ist
`_annualized_return_bps` intern in `portfolio_engine.py` inzwischen toter
Code (0 Aufrufe -- durch die time-weighted `_twr_annualized_bps`, #AA-5,
abgeloest); nur Tests importieren sie noch direkt beim Namen, daher bleibt
sie Teil dieser Extraktion.

Goal-Metadaten-Helfer-Aufloesung fuer `_monte_carlo_goal_summary` (Auftrag
dieser Extraktion): die Funktion ruft `_norm_text`, `_goal_hardness_key`,
`_compute_goal_score`, `_annualize_goal_amount`, `_goal_target_wealth_rappen`
sowie `_goal_reserve_for_goal`, `_goal_probability_factor` und
`_goal_pension_state_funded` auf. Per `services/portfolio_engine_reserve.py`
(Schritt-4-Entwurf, von der Koordination noch NICHT auf `portfolio_engine.py`
angewandt) sind `_goal_probability_factor` und `_goal_pension_state_funded`
im Reserve-Cluster-Entwurf bereits definiert -- SIE LIEGEN ABER, solange
dieser Entwurf nicht angewandt ist, PHYSISCH NOCH in `portfolio_engine.py`
(verifiziert per `grep -n "^def "`: Zeilen 184 bzw. 224 der aktuellen Datei).
`_goal_reserve_for_goal` liegt ebenfalls noch physisch in `portfolio_engine.py`
(Zeile 1793, wandert laut Reserve-Entwurf spaeter dorthin um). `_goal_hardness_
key`, `_compute_goal_score`, `_annualize_goal_amount`, `_goal_target_wealth_
rappen` sind Payload-Bau-Helfer und bleiben laut ADR ohnehin in
`portfolio_engine.py`. Konsequenz fuer DIESES Modul: alle 7 Namen werden ganz
normal per Lazy-Import aus `services.portfolio_engine` bezogen -- so wie
jeder andere Konsument dieser (noch) nicht verschobenen Namen auch, unabhaengig
davon, ob sie kuenftig in `portfolio_engine_reserve.py` landen oder dauerhaft
in `portfolio_engine.py` bleiben. Sollte der Reserve-Schritt spaeter angewandt
werden, aendert sich an dieser Extraktion nichts: der Lazy-Import-Zielpfad
(`services.portfolio_engine`) bleibt gueltig, weil `portfolio_engine.py` diese
Namen dann per Re-Export aus `portfolio_engine_reserve.py` weiterreicht --
exakt das gleiche Verhalten wie bereits fuer die CMA- und Gesamtvermoegen-
Cluster etabliert.

Zirkular-Import-Haertung (identisches Muster zu den Schritten 1-4): Funktionen,
die Konstanten/Helfer aus `services.portfolio_engine` selbst brauchen
(`BUCKET_FIELDS`, `BUCKET_LABELS`, `_bps`,
`DEFAULT_SIMULATION_STRESS_MULTIPLIER`, `DEFAULT_REBALANCE_TRANSACTION_COST_
BPS`, `ALLOWED_SIMULATION_REBALANCE_MODES`, `DEFAULT_MONTE_CARLO_SIMULATIONS`,
`_norm_text`, `_parse_iso_date`, `_goal_projection_years`, `_annualize_goal_
amount`, `_goal_hardness_key`, `_goal_target_wealth_rappen`, `_compute_goal_
score`, `_goal_reserve_for_goal`, `_goal_probability_factor`,
`_goal_pension_state_funded`) sowie aus dem bereits extrahierten CMA-Cluster
(`_weighted_bucket_metrics`, `_build_cholesky_from_cma`, `_cornish_fisher_
transform`, `_inflation_path_series`, `_real_series_from_nominal` -- physisch
in `services/portfolio_engine_cma.py`, aber unter `services.portfolio_engine`
re-exportiert) und dem Gesamtvermoegen-Cluster (`_goal_uses_total_scope`,
`_external_assets_inflation_value` -- physisch in
`services/portfolio_engine_gesamtvermoegen.py`, ebenso re-exportiert)
importieren diese function-local (lazy) aus `services.portfolio_engine`,
NICHT auf Modul-Ebene -- ein Modul-Top-Level-Import waere nur sicher, wenn
`portfolio_engine.py` IMMER der Einstiegspunkt der Import-Kette ist, was
nicht garantiert ist. Modelle (`Goal`, `Mandate`, `OptimizerPolicy`,
`CapitalMarketAssumption`, `PortfolioSummary`) werden in diesem Cluster
ausschliesslich als Typ-Annotationen bzw. fuer Attributzugriffe verwendet
(nie fuer `isinstance`/Konstruktion) -- sie stehen daher nur unter
`TYPE_CHECKING`, ergaenzt durch `from __future__ import annotations`, damit
gar kein Laufzeit-Import noetig ist. `services.mortality.horizon.
life_expectancy_year_from_mandate` (Kontrollrunde 2026-09-23, Phase 2 der
Mortalitaetsmodell-Vereinheitlichung -- ersetzt das vormals hier genutzte
`services.planning_horizon.life_expectancy_year_for`) ist dagegen ein ganz
normaler Modul-Top-Level-Import -- das Modul haengt nicht von
`services.portfolio_engine` ab, also kein Zyklus moeglich.
"""
from __future__ import annotations

import copy
import hashlib
from collections import OrderedDict
import json
import math
import sys
import threading
from types import SimpleNamespace
from dataclasses import fields, is_dataclass, replace
from datetime import date
from typing import TYPE_CHECKING

import numpy as np

from core.bucket_apportionment import apportion_rappen, apportion_weights_bps, outside_band
from services.valuation_clock import parse_valuation_date, valuation_date
from services.cashflow_timeline import (
    recurring_occurrence_series,
    required_calendar_buckets,
)
from core.priority_cover import rank_group_charges  # S-02 (CIO 31.12.)
from services.goal_success_status import GOAL_EVALUATED, due_after_path_end, not_evaluated_summary  # H301-02 (#1142)
from services.mortality.horizon import household_horizon_note, horizon_stale_causes, life_expectancy_year_from_mandate, longevity_planning_summary, mortality_table_constraint_fields, mortality_table_snapshot_fields, mortality_table_stale_cause  # noqa: F401 (H-310/H-318c: Re-Export fuer den Snapshot-Hash)
from core.customer_terms import longevity_advisor_lines, longevity_limit_lines, longevity_lines  # W4-4, H-325 N7
from core.longevity_policy import depleted_paths_at_year, depletion_lower_bound_pct, depletion_pct_at_year, depletion_paths  # W4-4, C-H333-01
from core.depletion_display import fan_axis_tick_indices, fan_axis_year_labels  # H-321 P1-1/P2-3
from core.fee_agreement import current_side_rate, forecast_annual_cost_rate as annual_cost_rate, forecast_comparison, forecast_fee_on_reserve  # R-00c (H-307 Q2) / H-310c / H-316
from services.reserve_funding_ledger import RESERVE_ACCOUNTING_BASIS
from core.presentation_rounding import probability_pct as _rate_pct_of  # mcq4 (N4): DIE Rundung
from core.mc_precision import (  # mcq (H-375 F1): Anzeige an die Praezision (reines Blatt)
    MC_PRECISION_POLICY,
    depletion_columns,
    display_step_rappen,
    Z_95,
    probability_band_text,
    quantile_order_bounds,
    quantile_standard_error,
    scalar_display_step_bps,
)
# mcq (H-375 F1): der Pfadkern traegt Ziehung, Pfade und die Drawdown-Bruecke
# auf den Pfadmatrizen (services.drawdown_refinement, ueber den Kern).
from services.portfolio_engine_mc_kernel import (
    DRAWDOWN_REFINEMENT_MODEL_VERSION,
    refine_max_drawdowns,
    MC_DRAW_SCHEME,
    MC_KERNEL_MODEL_VERSION,
    PathColumns,
    draw_standard_normals,
    first_depletion_offsets,
    paid_on_time,
    simulate_allocation_paths,
)
from services.return_moments import (
    RETURN_MOMENT_MODEL_VERSION,
    arithmetic_moments_to_log_parameters,
    risk_free_reference_from_cma,
    tail_distribution_state,  # H-311 WM-01 (nur Kundentext)
)

if TYPE_CHECKING:
    from models.allocation import CapitalMarketAssumption, OptimizerPolicy
    from models.mandates import Mandate
    from models.wealth import Goal
    from services.portfolio_engine import PortfolioSummary


def _rate_pct(hits: int, n: int) -> int:
    """mcq4 (N4): Erfolgsquote in ganzen Prozent ueber DIE eine Regel
    (``core.presentation_rounding.probability_pct``: HALF_UP direkt aus hits/n,
    0 < p < 1 auf 1..99 geklemmt) statt Banker's ``round()``."""
    return _rate_pct_of(hits / max(1, n))


def dated_goal_calendar_buckets(goal) -> int:
    """Benoetigte KALENDERJAHR-Buckets dieses Ziels.

    GOAL-RECURRENCE-SCHEDULE-001 / ADR-2 (2026-10-11): in derselben
    Einheit gezaehlt, in der die Buckets indiziert sind. Vorher stand
    hier ``calendar_years_until()``, ein Jahrestag-Mass -- ein Ziel am
    exakten 12-Jahres-Jahrestag verlangte 12 Buckets, lag aber im
    Kalenderjahr-Bucket 13 und fiel damit aus dem simulierten Fenster
    (Liability 0 statt Zielbetrag). ``life_horizon`` unten rechnete
    schon immer ``life_year - today.year + 1``, also bereits in
    Kalenderjahren.

    Fuer wiederkehrende Stroeme zaehlt die LETZTE FAELLIGKEIT, nicht das
    Kalenderjahr des Enddatums: aus ``end_date.year`` abgeleitet waere
    der Horizont ein Jahr zu lang, sobald Monat/Tag des Enddatums vor
    dem Anker-Tag liegen. Ein zu langer Horizont gibt dem Optimizer ein
    zusaetzliches Wachstumsjahr und verschiebt die Allokation Richtung
    Risiko.
    """
    base_year = valuation_date().year
    candidates = [int(getattr(goal, "horizon_years", 0) or 0)]

    if _is_recurring_outflow_goal(goal):
        # Lazy Import (Zirkular-Import-Haertung, siehe Modul-Docstring).
        from services.portfolio_engine import _parse_iso_date

        candidates.append(required_calendar_buckets(
            amount_per_occurrence_rappen=int(goal.target_amount_rappen or 0),
            frequency=goal.frequency,
            start_date=_parse_iso_date(goal.start_date),
            end_date=_parse_iso_date(goal.target_date),
            is_ongoing=bool(int(goal.is_ongoing or 0)),
            base_year=base_year,
        ))
        return max(candidates)

    for field in ("start_date", "target_date"):
        raw_date = str(getattr(goal, field, "") or "").strip()[:10]
        if not raw_date:
            continue
        try:
            goal_date = date.fromisoformat(raw_date)
        except ValueError:
            continue
        candidates.append(max(1, int(goal_date.year) - base_year + 1))
    return max(candidates)


# SIM-HORIZON-FROM-RISK-PROFILE-001 (CIO-Entscheid 2026-10-18): der Prognose-
# Horizont ist keine Berater-Einstellung mehr. Er wird fuer Solver, Report-MC
# und Zielanalyse EINHEITLICH hergeleitet als
#     max(10, Anlagehorizont des aktuellen Risikoprofils,
#         letztes datiertes Ziel, Lebenserwartung)
# ``simulation.horizonYears`` / ``horizonExplicit`` aus den Praeferenzen werden
# ignoriert (das Schema verwirft sie, siehe schemas/allocation.py).
#
# Untergrenze 10 Jahre (geprueft, bewusst beibehalten): fachlich wuerde die
# technische Mindestdauer von 7 Jahren genuegen, weil jede Strategie ein
# strategy-ready Risikoprofil verlangt und damit immer ein belegter Horizont
# vorliegt. Der stochastische Solver rechnet aber mit max(10, Projektions-
# laenge) Jahren (portfolio_engine_optimizer_integration) und verlangt, dass
# alle Projektionsreihen (u.a. external_wealth_series_rappen) diesen Horizont
# abdecken -- eine kuerzere Projektion bricht den Solver-Vertrag
# (OptimizerInputError). Solver-, Report- und Zielanalyse-Horizont bleiben nur
# mit derselben Untergrenze deckungsgleich. Eine Senkung auf 7 ist ein eigener
# Methodik-Entscheid (Solver-Horizont, verschiebt alle Optimierungen).
SIMULATION_HORIZON_MIN_YEARS = 10

_HORIZON_SOURCE_ORDER = ("risk_profile", "goals", "life_expectancy")
_HORIZON_SOURCE_LABELS = {
    "risk_profile": "dem Anlagehorizont des Risikoprofils",
    "goals": "dem letzten datierten Ziel",
    "life_expectancy": "der Lebenserwartung",
    "minimum": f"der Mindestdauer von {SIMULATION_HORIZON_MIN_YEARS} Jahren",
}


def _assessment_horizon_years(assessment) -> int:
    """Anlagehorizont (Jahre) eines Risikoprofils; 0 = nicht bekannt."""
    if assessment is None:
        return 0
    raw = getattr(assessment, "investment_horizon_years", None)
    if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0:
        return min(120, raw)
    # Defensiv: Jahreszahl fehlt/ungueltig -> aus dem kanonischen Label.
    from services.risk_scoring import HORIZON_YEARS, canonicalize_horizon_label

    label = canonicalize_horizon_label(
        str(getattr(assessment, "investment_horizon_label", "") or "")
    )
    return int(HORIZON_YEARS.get(label, 0))


def _risk_profile_horizon_years(mandate) -> int:
    """Anlagehorizont des AKTUELLEN Risikoprofils des Mandats (0 = keins).

    Liest ueber die Session des Mandats; ein nicht gemapptes Objekt
    (Test-Double) hat kein Risikoprofil.
    """
    if mandate is None:
        return 0
    from sqlalchemy.orm import object_session
    from sqlalchemy.orm.exc import UnmappedInstanceError

    try:
        session = object_session(mandate)
    except UnmappedInstanceError:
        return 0
    if session is None:
        return 0
    from services.portfolio_engine import _current_risk_assessment_or_none

    return _assessment_horizon_years(
        _current_risk_assessment_or_none(session, mandate.id)
    )


def _join_horizon_sources(labels: list[str]) -> str:
    if len(labels) <= 1:
        return "".join(labels)
    return ", ".join(labels[:-1]) + " und " + labels[-1]


_ASSESSMENT_FROM_MANDATE = object()


def _simulation_horizon_derivation(
    goals: list[Goal],
    mandate: Mandate | None = None,
    *,
    fixed_years: int | None = None,
    assessment=_ASSESSMENT_FROM_MANDATE,
) -> dict:
    """Prognosehorizont samt bestimmender Groesse (fuer Reasoning/Report).

    ``fixed_years`` ist ausschliesslich fuer interne Laeufe gedacht, die einen
    gemeinsamen Szenario-Horizont brauchen (Ziel-Sensitivitaet); Zielhorizonte
    werden auch dann nicht abgeschnitten. Berater-Praeferenzen fliessen nie ein.
    ``assessment``: Risikoprofil-Anker des Aufrufers (z.B. der Payload-Reload
    einer gespeicherten Allokation); ohne Angabe das aktuelle des Mandats.
    """
    # A dated liability must never be truncated merely because horizon_years
    # was left NULL. This is especially important for pension/recurring goals,
    # where target_date is the final due year rather than optional metadata.
    goal_horizon = max(
        (dated_goal_calendar_buckets(goal) for goal in goals), default=0
    )
    if fixed_years is not None:
        years = max(SIMULATION_HORIZON_MIN_YEARS, int(fixed_years), goal_horizon)
        return {
            "years": years,
            "sources": ["fixed"],
            "components": {"fixed": int(fixed_years), "goals": goal_horizon},
            "sentence": f"{_horizon_span_text(years)} (gemeinsamer Szenario-Horizont).",
        }
    # Kontrollrunde 2026-09-23 (Phase 2, Mortalitaetsmodell-Vereinheitlichung):
    # BFS-Periodentafel (altersbedingt) bzw. Mandats-Override.
    life_year = life_expectancy_year_from_mandate(
        mandate, client=getattr(mandate, "client", None),
    )
    life_horizon = max(0, life_year - valuation_date().year + 1) if life_year else 0
    components = {
        "risk_profile": (
            _risk_profile_horizon_years(mandate)
            if assessment is _ASSESSMENT_FROM_MANDATE
            else _assessment_horizon_years(assessment)
        ),
        "goals": goal_horizon,
        "life_expectancy": life_horizon,
    }
    years = max(SIMULATION_HORIZON_MIN_YEARS, *components.values())
    sources = [key for key in _HORIZON_SOURCE_ORDER if components[key] == years]
    if not sources:
        sources = ["minimum"]
    labels = [_HORIZON_SOURCE_LABELS[key] for key in sources]
    sentence = f"{_horizon_span_text(years)}, hergeleitet aus {_join_horizon_sources(labels)}."
    # H-318c P1-1: ein unplausibles Partner-Geburtsdatum wird nie still
    # uebergangen -- der Horizont nennt, dass ohne Partner gerechnet wurde.
    household_note = household_horizon_note(mandate, client=getattr(mandate, "client", None)) if mandate is not None else None
    if household_note:
        sentence = f"{sentence} {household_note}"
    # W4-4 (H-314): Planungs- und Vergleichsjahr der Lebensdauer (eine Quelle,
    # dieselbe Zahl wie ``life_year``); nur mit Tafel- bzw. Vorgabebezug.
    longevity = longevity_planning_summary(mandate, client=getattr(mandate, "client", None)) if mandate is not None else None
    return {
        "years": years,
        "sources": sources,
        "components": components,
        "sentence": sentence,
        **({"longevity": longevity} if longevity is not None else {}),
    }


def with_longevity_depletion(projection_horizon, monte_carlo):
    """W4-4 (H-314 §2): Verzehrwahrscheinlichkeit am Planungs- und am
    Vergleichsjahr aus DENSELBEN Pfaden des Laufs (kein zweiter Lauf, gleicher
    Seed): gelesen aus ``target_depletion_cumulative_pct_by_column`` der
    Monte-Carlo-Auswertung. Ein Jahr nach dem Ende der Simulation ergibt
    ``pct = None`` (Kundentext «nicht berechnet» samt Grund, H-321 P1-2), nie
    einen hochgerechneten Wert. Dazu die Kundensaetze (core.customer_terms.longevity_lines) -- App, PDF und
    Reporting drucken sie, keiner rechnet nach."""
    if not isinstance(projection_horizon, dict) or not isinstance(projection_horizon.get("longevity"), dict):
        return projection_horizon
    longevity = dict(projection_horizon["longevity"])
    mc = monte_carlo if isinstance(monte_carlo, dict) else {}
    series, start = mc.get("target_depletion_cumulative_pct_by_column"), mc.get("start_year")
    counts = depletion_paths(mc.get("target_depletion_cumulative_paths_by_column"))  # C-H333-01
    if counts is not None and len(counts[0]) != len(series or []):
        counts = None
    if isinstance(series, list) and len(series) >= 2 and start is not None:
        years = sorted({y for y in (longevity.get("planning_year"), longevity.get("comparison_year")) if y is not None})
        end_year = int(start) + len(series) - 2
        longevity["depletion"] = {
            "source": "target_depletion_cumulative_pct_by_column",
            "seed": mc.get("seed"),
            "start_year": int(start),
            "horizon_end_year": end_year,
            "paths": counts[1] if counts else None,
            "items": [_longevity_depletion_item(series, start, end_year, y, counts) for y in years],
        }
    longevity["lines"] = longevity_lines(longevity)
    longevity["limit_lines"] = longevity_limit_lines(longevity)
    longevity["advisor_lines"] = longevity_advisor_lines(longevity)  # H-325 N7: nur App/Daten
    return {**projection_horizon, "longevity": longevity}


def _longevity_depletion_item(series, start, end_year: int, year, counts=None) -> dict:
    """Ein Jahr der Verzehrwahrscheinlichkeit. H-325 N5: liegt es nach dem Ende
    der Simulation, ist der Wert nicht berechnet. C-H333-01: zulaessig ist dann
    nur, was am Ende der Simulation gezaehlt ist (die Reihe ist kumuliert und
    damit monoton): ``depleted_paths`` von ``paths`` und die abgerundete
    Untergrenze floor(100 k / N) -- nie der gerundete Anteil (996 von 1'000
    ergaebe sonst «mindestens 100 %»). Ohne Zaehler (Altdaten): keine Schranke."""
    item = {"year": int(year), "pct": depletion_pct_at_year(series, start, year)}
    if counts is None:
        return item
    depleted, paths = counts
    if item["pct"] is not None:
        item["depleted_paths"], item["paths"] = depleted_paths_at_year(depleted, start, year), paths
    elif int(year) > end_year:
        item["depleted_paths"], item["paths"] = depleted[-1], paths
        item["lower_bound_pct"] = depletion_lower_bound_pct(depleted[-1], paths)
    return item


def _horizon_span_text(years: int) -> str:
    """H-318c P2-4: eindeutig «bis Ende 2074 (49 Kalenderjahre 2026–2074)» --
    gezaehlt wird inklusive Startjahr (Engine-Raster), nicht «2026 + 49»."""
    start = valuation_date().year
    end = start + int(years) - 1
    return f"Prognosehorizont bis Ende {end} ({int(years)} Kalenderjahre {start}–{end})"


def _simulation_horizon_years(
    simulation_prefs: dict | None,
    goals: list[Goal],
    mandate: Mandate | None = None,
    *,
    fixed_years: int | None = None,
) -> int:
    """Prognosehorizont in Jahren -- siehe ``_simulation_horizon_derivation``.

    ``simulation_prefs`` bleibt nur aus Signatur-Kompatibilitaet erhalten:
    ein darin enthaltenes ``horizonYears`` wird bewusst NICHT ausgewertet.
    """
    del simulation_prefs  # SIM-HORIZON-FROM-RISK-PROFILE-001
    return int(
        _simulation_horizon_derivation(goals, mandate, fixed_years=fixed_years)["years"]
    )


def _simulation_stress_multiplier(simulation_prefs: dict | None) -> float:
    # Lazy Import (Zirkular-Import-Haertung, siehe Modul-Docstring).
    from services.portfolio_engine import DEFAULT_SIMULATION_STRESS_MULTIPLIER

    raw = (simulation_prefs or {}).get("stressMultiplier")
    try:
        value = float(str(raw).strip()) if raw not in (None, "", False) else DEFAULT_SIMULATION_STRESS_MULTIPLIER
    except (TypeError, ValueError):
        value = DEFAULT_SIMULATION_STRESS_MULTIPLIER
    return max(0.25, min(2.5, value))


def _simulation_transaction_cost_bps(simulation_prefs: dict | None) -> int:
    # Lazy Import (Zirkular-Import-Haertung, siehe Modul-Docstring).
    from services.portfolio_engine import DEFAULT_REBALANCE_TRANSACTION_COST_BPS

    raw = (simulation_prefs or {}).get("transactionCostBps")
    # Cave: `0 in (None, "", False)` ist True (0 == False in Python).
    # Daher explizit auf None/leer pruefen, damit ein User-Input 0 NICHT zum
    # Default-Fallback fuehrt.
    if raw is None or raw == "" or raw is False:
        return DEFAULT_REBALANCE_TRANSACTION_COST_BPS
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        value = DEFAULT_REBALANCE_TRANSACTION_COST_BPS
    return max(0, min(200, value))


def _simulation_rebalance_mode(simulation_prefs: dict | None) -> str:
    # Lazy Import (Zirkular-Import-Haertung, siehe Modul-Docstring).
    from services.portfolio_engine import ALLOWED_SIMULATION_REBALANCE_MODES

    raw = str((simulation_prefs or {}).get("rebalanceMode") or "bands").strip().lower()
    aliases = {
        "band": "bands",
        "bands": "bands",
        "calendar": "calendar",
        "jaehrlich": "calendar",
        "none": "none",
        "off": "none",
        "aus": "none",
    }
    mode = aliases.get(raw, "bands")
    return mode if mode in ALLOWED_SIMULATION_REBALANCE_MODES else "bands"


def _simulation_crisis_strength(simulation_prefs: dict | None) -> float:
    """Sprint U-P4 Fix M5: Crisis-Korrelations-Stärke aus simulation-Prefs.

    Default 0.0 (off). Akzeptiert Bool ("crisisMode": true → 1.0) ODER Float
    in [0,1] für graduellen Übergang Normal→Crisis-Regime.
    """
    if not simulation_prefs:
        return 0.0
    raw = simulation_prefs.get("crisisMode") or simulation_prefs.get("crisisStrength")
    if raw is None:
        return 0.0
    if isinstance(raw, bool):
        return 1.0 if raw else 0.0
    try:
        return max(0.0, min(1.0, float(raw)))
    except (TypeError, ValueError):
        return 0.0


def _simulation_use_tail_risk(simulation_prefs: dict | None) -> bool:
    """Wendet die Tail-Momente der CMA an (Cornish-Fisher). Default: True.

    CMA-TAIL-ACTIVATION-GOVERNANCE-001 (2026-10-10): der Default war vorher
    False ("Sprint U-P4 Fix M6, Backwards-Compat"). Der stochastische
    Optimizer (services/optimizer/scenario_engine.py) wendet Cornish-Fisher
    aber BEDINGUNGSLOS auf jeden Bucket an. Gleiche CMA-Zeile, gleiche
    (mu, sigma) aus `_weighted_bucket_metrics()`, gleiche
    `arithmetic_moments_to_log_parameters()`-Kalibrierung -- nur dieses Flag
    unterschied sich. Folge: der Optimizer entschied unter einer
    fat-tail-Verteilung, waehrend die KUNDENSICHTBARE Projektion still auf
    eine reine Lognormalverteilung zurueckfiel. Zwei verschiedene
    Erfolgswahrscheinlichkeits-Modelle aus denselben Eingaben.

    Skewness/Kurtosis sind KEINE Simulations-Praeferenz, sondern Teil der
    (committee-freigegebenen) Kapitalmarktannahme. Eine Praeferenz darf
    governance-freigegebene CMA-Daten in der Kundenprojektion nicht
    stillschweigend verwerfen.

    Auswirkung bewusst minimal: bei skew=0 UND excess_kurt=0 liefert
    `arithmetic_moments_to_log_parameters()` mit und ohne Cornish-Fisher
    bit-identische Parameter (verifiziert) -- die Umstellung aendert also
    ausschliesslich Projektionen fuer CMA-Zeilen, die tatsaechlich
    Tail-Momente tragen.

    Ein EXPLIZIT gesetztes False wird weiterhin respektiert (bewusster
    Berater-Entscheid), erzeugt dann aber eine dokumentierte Divergenz zum
    Optimizer -- nur der stille Default-Fall ist gefixt.
    """
    if not simulation_prefs:
        return True
    raw = simulation_prefs.get("tailRisk")
    if raw is None:
        raw = simulation_prefs.get("cornishFisher")
    if raw is None:
        return True
    if isinstance(raw, bool):
        return raw
    return str(raw or "").strip().lower() in ("1", "true", "yes", "on")


def path_simulation_distribution_phrase(simulation_prefs: dict | None, cma=None) -> str:
    """AUDIT-2026-11 D1: kundensichtbare Beschreibung der Renditeverteilung.

    Der Methodentext sprach von normalverteilten Jahresrenditen. Gerechnet
    wird mit lognormalen Jahresrenditen, seit CMA-TAIL-ACTIVATION-GOVERNANCE-
    001 standardmaessig mit Cornish-Fisher-Korrektur fuer die Schiefe und
    Woelbung aus den Kapitalmarktannahmen (``_simulation_use_tail_risk``).
    Der Text folgt demselben Schalter wie die Rechnung.

    H-311 WM-01: mit ``cma`` folgt er auch den Momenten -- ohne Schiefe/
    Kurtosis (NULL oder 0) ist die Korrektur wirkungslos und die Rechnung
    lognormal; das wird dann so gesagt. Ohne ``cma`` (Altaufrufer) wie bisher.
    """
    use_tail = _simulation_use_tail_risk(simulation_prefs)
    state = (
        tail_distribution_state(cma, tail_applied=use_tail) if cma is not None else None
    )
    if state == "lognormal" and use_tail:
        return (
            "lognormalen Jahresrenditen ohne zusätzliche Schiefe und ohne Fat Tails "
            "(für keine Anlageklasse sind Schiefe oder Kurtosis hinterlegt; "
            "Extremverluste können unterschätzt sein)"
        )
    if state == "partial":
        return (
            "lognormalen Jahresrenditen mit Cornish-Fisher-Korrektur für Schiefe und "
            "Wölbung nur für die Anlageklassen mit hinterlegter Schiefe oder Kurtosis; "
            "für die übrigen ohne zusätzliche Schiefe und Fat Tails"
        )
    if use_tail:
        return (
            "lognormalen Jahresrenditen mit Cornish-Fisher-Korrektur für "
            "Schiefe und Wölbung (Tail-Risiken der Renditeverteilung)"
        )
    return (
        "lognormalen Jahresrenditen ohne Tail-Korrektur "
        "(Cornish-Fisher per Simulations-Einstellung deaktiviert)"
    )


def path_simulation_method_sentence(simulation_prefs: dict | None, cma=None) -> str:
    return (
        "Eine Pfadsimulation mit "
        f"{path_simulation_distribution_phrase(simulation_prefs, cma)} quantifiziert "
        "Zielwahrscheinlichkeit, Verlustband und Rebalancing-Risiko."
    )


def path_simulation_projection_sentence(simulation_prefs: dict | None, cma=None) -> str:
    return (
        "Die Projektion wird zusätzlich als Pfadsimulation mit "
        f"{path_simulation_distribution_phrase(simulation_prefs, cma)} verdichtet."
    )


def _target_bucket_values(total_rappen: int, weights_bps: dict[str, int]) -> dict[str, int]:
    # H301-04 (Codex H-301): groesste Reste statt Rest auf die Liquiditaet;
    # Regel und Invarianten in core/bucket_apportionment.py.
    # Lazy Import (Zirkular-Import-Haertung, siehe Modul-Docstring).
    from services.portfolio_engine import BUCKET_FIELDS

    weights = {key: int(weights_bps.get(key, 0) or 0) for key in BUCKET_FIELDS}
    return apportion_rappen(int(total_rappen or 0), weights, BUCKET_FIELDS)


def _weights_from_bucket_values(values: dict[str, int]) -> dict[str, int]:
    # H301-05 (Codex H-301): Summe exakt 10'000 bp (groesste Reste).
    # Lazy Import (Zirkular-Import-Haertung, siehe Modul-Docstring).
    from services.portfolio_engine import BUCKET_FIELDS

    return apportion_weights_bps(values, BUCKET_FIELDS)


def _bucket_outside_band(values: dict[str, int], total: int, key: str, minimums: dict[str, int], maximums: dict[str, int]) -> bool:
    # H301-05: Bandbruch per Kreuzprodukt auf den Originalbetraegen, nicht auf
    # gerundeten Gewichten (ein Rest-Basispunkt ist kein Bandbruch). ``total``
    # wie fuer die Gewichte: Summe der nichtnegativen Bucket-Bestaende.
    return outside_band(int(values.get(key, 0)), total, int(minimums.get(key, 0)), int(maximums.get(key, 0)))


def _apply_cashflow_to_bucket_values(
    values: dict[str, int],
    cashflow_rappen: int,
    outstanding_deficit_rappen: int = 0,
) -> int:
    """Applies cashflow to bucket values. Returns the SIGNED delta to add to the
    caller's deficit accumulator (``deficit += _apply_cashflow_to_bucket_values(...)``).

    DECUM-DEFICIT-001 (2026-09): previously a positive cashflow always landed
    100% in the ``liquidity`` bucket, even while an accumulated deficit
    (Lebensluecke) already existed from an earlier unmet outflow. That let a
    later inflow get invested and earn market return while the old debt sat
    frozen, un-repaid, until the terminal summation -- diverging from
    services/optimizer/scenario_engine.py's already-correct convention
    (``grown = where(prev > 0, prev * growth_factor, prev)`` then the
    cashflow is added DIRECTLY to the single scalar wealth value, so a
    positive inflow nets against negative wealth immediately, before any
    further growth applies to it). This function now nets a positive
    cashflow against ``outstanding_deficit_rappen`` FIRST (debt-first
    repayment, no growth on money that is conceptually still owed); only the
    residual (inflow minus repaid deficit, floored at zero) is invested into
    the liquidity bucket. The two engine paths now agree.

    Negative cashflow draws from buckets in order (liquidity, bonds,
    equities, alternatives, real_estate). If all buckets are zero and a
    negative remainder still exists, it is returned as a positive int so the
    caller can accumulate it as additional deficit.
    """
    amount = int(cashflow_rappen or 0)
    if amount >= 0:
        outstanding = max(0, int(outstanding_deficit_rappen or 0))
        repayment = min(outstanding, amount)
        residual = amount - repayment
        values["liquidity"] = int(values.get("liquidity", 0)) + residual
        return -repayment
    remaining = abs(amount)
    for key in ("liquidity", "bonds", "equities", "alternatives", "real_estate"):
        available = max(0, int(values.get(key, 0)))
        if available <= 0:
            continue
        used = min(available, remaining)
        values[key] = available - used
        remaining -= used
        if remaining <= 0:
            break
    return remaining


def _rebalance_bucket_values_to_targets(values: dict[str, int], targets: dict[str, int]) -> tuple[dict[str, int], int]:
    # Lazy Import (Zirkular-Import-Haertung, siehe Modul-Docstring).
    from services.portfolio_engine import BUCKET_FIELDS

    total = sum(max(0, int(values.get(key, 0))) for key in BUCKET_FIELDS)
    target_values = _target_bucket_values(total, targets)
    turnover = int(round(sum(abs(int(target_values[key]) - int(values.get(key, 0))) for key in BUCKET_FIELDS) / 2))
    return target_values, turnover


def _simulate_bucket_path(
    *,
    start_values: dict[str, int],
    returns_by_asset: dict[str, int],
    cashflow_series_rappen: list[int],
    targets: dict[str, int],
    minimums: dict[str, int],
    maximums: dict[str, int],
    start_year: int,
    rebalance_mode: str,
    transaction_cost_bps: int = 0,
    initial_deficit_rappen: int = 0,
    vols_by_asset: dict[str, int] | None = None,  # momententreues Lognormal-Mapping
    tax=None,  # A-8: ReportWealthTaxContract -> Steuer am eigenen Pfad (wie MC)
    carried_tax_rappen: list[int] | None = None,  # A-8: Gesamtpfad traegt die Steuer seines Beratungs-Pfads
    tax_paid_out: list[int] | None = None,
    annual_cost_rate: float = 0.0,  # R-00c: Mandatskosten auf das Vermoegen zu Jahresbeginn
    carried_fee_rappen: list[int] | None = None,  # R-00c: Gesamtpfad traegt die Kosten seines Beratungs-Pfads
    fee_paid_out: list[int] | None = None,
    fee_base_extra_rappen: list[int] | None = None,  # H-310c (6.3): Reservekonto je Jahresbeginn (SOLL)
) -> tuple[list[int], list[dict]]:
    # Lazy Import (Zirkular-Import-Haertung, siehe Modul-Docstring).
    from services.portfolio_engine import BUCKET_FIELDS, BUCKET_LABELS

    values = {key: max(0, int(start_values.get(key, 0))) for key in BUCKET_FIELDS}
    # Z8-W2: Lebensluecke wird als positiver Schuldenstand mitgefuehrt.
    # initial_deficit_rappen erlaubt es, externe Verbindlichkeiten (Hypothek etc.)
    # in die Total-Pfad-Simulation einzubringen; sie wachsen nicht mit, weil
    # Schuldzinsen ohnehin als recurring expense in cashflow_series_rappen liegen.
    accumulated_deficit = max(0, int(initial_deficit_rappen or 0))
    totals = [sum(values.values()) - accumulated_deficit]
    events: list[dict] = []
    for offset, contribution in enumerate(cashflow_series_rappen):
        year = start_year + offset
        start_of_year_rappen = sum(max(0, int(v)) for v in values.values())
        for key in BUCKET_FIELDS:
            r = int(returns_by_asset.get(key, 0)) / 10000
            if vols_by_asset:
                # Deterministic median under the same arithmetic CMA moments.
                sigma = int(vols_by_asset.get(key, 0)) / 10000
                # CMA returns are arithmetic expected returns. Convert their
                # gross factor to log space before applying volatility drag;
                # using ``r`` directly would make 10% become exp(.10)-1.
                log_location, _ = arithmetic_moments_to_log_parameters(
                    r,
                    sigma,
                )
                growth = math.exp(log_location)
            else:
                growth = 1 + r
            values[key] = int(round(max(0, values[key]) * growth))
        # R-00c: Mandatskosten nach dem Wachstum, vor Steuer und Cashflow --
        # dieselbe Regel wie ``_run_allocation_monte_carlo``.
        fee_extra = int(fee_base_extra_rappen[offset]) if fee_base_extra_rappen and offset < len(fee_base_extra_rappen) else 0
        accumulated_deficit += _deduct_annual_fee(
            values, start_of_year_rappen + fee_extra, annual_cost_rate, carried_fee_rappen, offset, fee_paid_out,
        )
        # A-8: Steuer nach dem Wachstum, vor dem Cashflow -- dieselbe Regel wie
        # in ``_run_allocation_monte_carlo`` (A-4).
        if tax is not None:
            paid = _deduct_path_wealth_tax(values, accumulated_deficit, tax, offset)
            if tax_paid_out is not None:
                tax_paid_out.append(paid)
        elif carried_tax_rappen is not None and offset < len(carried_tax_rappen):
            accumulated_deficit += _deduct_amount_from_bucket_values(values, carried_tax_rappen[offset])
        # DECUM-DEFICIT-001: pass the outstanding deficit so a positive
        # contribution nets against it debt-first (see function docstring).
        accumulated_deficit += _apply_cashflow_to_bucket_values(
            values, int(contribution or 0), accumulated_deficit
        )
        breached = []
        band_total = sum(max(0, int(values.get(k, 0))) for k in BUCKET_FIELDS)
        for key in BUCKET_FIELDS:
            # Auflage Abnahme 15.12. (Hinweis H8): dieselbe Bandregel wie die
            # Pfadsimulation und ``core/band_rule`` (KN3-B): Band 0/0 mit
            # Bestand > 0 ist verletzt. Die alte Ausnahme "0/0 = keine Grenze"
            # liess Zufluesse in einem 0/0-Bucket unverzinst liegen (nach 10
            # Jahren 2'218 statt 2'313 Tausend gegenueber dem MC-Median).
            # H301-05 (#1145): Kreuzprodukt auf den Originalbetraegen statt
            # gerundeter Gewichte.
            if _bucket_outside_band(values, band_total, key, minimums, maximums):
                breached.append(BUCKET_LABELS[key])
        should_rebalance = False
        note = ""
        if rebalance_mode == "calendar":
            should_rebalance = sum(values.values()) > 0
            note = "Kalender-Rebalancing auf strategische Sollgewichte."
        elif rebalance_mode == "bands" and breached:
            should_rebalance = True
            note = "Bandbreiten-Rebalancing wegen Drift ausserhalb der Zielbaender."
        if should_rebalance:
            values, turnover = _rebalance_bucket_values_to_targets(values, targets)
            if transaction_cost_bps > 0 and turnover > 0:
                cost_rappen = int(round(turnover * transaction_cost_bps / 10000))
                total_after = max(1, sum(values.values()))
                for key in BUCKET_FIELDS:
                    values[key] = max(0, int(round(
                        values[key] * (1 - cost_rappen / total_after)
                    )))
            if turnover > 0 or breached:
                events.append(
                    {
                        "year": year,
                        "mode": rebalance_mode,
                        "breached_buckets": breached,
                        "turnover_rappen": turnover,
                        "notes": note,
                    }
                )
        # Z8-W2: Asset-Buckets bleiben physisch >= 0; akkumulierter Defizit
        # (Lebensluecke) macht totals negativ wenn Vermoegen aufgezehrt ist.
        totals.append(sum(max(0, int(values.get(key, 0))) for key in BUCKET_FIELDS) - accumulated_deficit)
    return totals, events


def _coerce_external_foundation_projection(
    projection: dict | None,
    horizon_years: int,
) -> tuple[list[int], list[int], list[int]] | None:
    if projection is None:
        return None
    if not isinstance(projection, dict):
        raise ValueError("external_foundation_projection must be an object")
    expected_length = max(0, int(horizon_years)) + 1
    property_series = projection.get("property_series_rappen")
    liability_series = projection.get("liability_series_rappen")
    pledged_asset_series = projection.get("pledged_asset_series_rappen")
    if not all(
        isinstance(series, list)
        for series in (
            property_series,
            liability_series,
            pledged_asset_series,
        )
    ):
        raise ValueError(
            "external_foundation_projection requires property, liability and "
            "pledged-asset series"
        )
    if any(
        len(series) != expected_length
        for series in (
            property_series,
            liability_series,
            pledged_asset_series,
        )
    ):
        raise ValueError(
            "external_foundation_projection length must match the simulation horizon"
        )
    if any(
        type(value) is not int or value < 0
        for series in (
            property_series,
            liability_series,
            pledged_asset_series,
        )
        for value in series
    ):
        raise ValueError(
            "external_foundation_projection values must be non-negative "
            "integer Rappen"
        )
    return (
        list(property_series),
        list(liability_series),
        list(pledged_asset_series),
    )


def _total_financial_summary_without_direct_property(
    total_summary: PortfolioSummary,
    property_start_rappen: int,
    bucket_fields,
) -> PortfolioSummary:
    from services.portfolio_engine import PortfolioSummary as _PortfolioSummary

    amounts = {
        key: max(0, int(total_summary.amounts_rappen.get(key, 0)))
        for key in bucket_fields
    }
    property_start = max(0, int(property_start_rappen or 0))
    if property_start > amounts["real_estate"]:
        raise ValueError(
            "External direct-property principal exceeds the total real-estate bucket"
        )
    amounts["real_estate"] -= property_start
    return _PortfolioSummary(
        amounts_rappen=amounts,
        total_rappen=sum(amounts.values()),
    )


def _combine_financial_and_foundation_series(
    financial_series: list[int],
    property_series: list[int],
    liability_series: list[int],
    pledged_asset_series: list[int],
) -> list[int]:
    return [
        int(financial)
        + int(property_value)
        + int(pledged_asset)
        - int(liability)
        for financial, property_value, liability, pledged_asset in zip(
            financial_series,
            property_series,
            liability_series,
            pledged_asset_series,
        )
    ]


def _pension_series(
    projection: dict | None,
    horizon_years: int,
) -> list[int] | None:
    """VORSORGE-PROJECTION-001: optionale deterministische Vorsorge-Serie.

    Externe Vorsorge steht nicht in total_summary.amounts_rappen (eigene
    Kategorie) und wird im Total-Pfad wie die Direktimmobilie als
    deterministische Serie addiert -- bis zum Bezug, danach steckt sie als
    Zufluss im Cashflow-Pfad."""
    if not isinstance(projection, dict):
        return None
    series = projection.get("pension_series_rappen")
    if series is None:
        return None
    expected_length = max(0, int(horizon_years)) + 1
    if (
        not isinstance(series, list)
        or len(series) != expected_length
        or any(type(value) is not int or value < 0 for value in series)
    ):
        raise ValueError(
            "pension series must contain non-negative integer Rappen "
            "covering the simulation horizon"
        )
    return list(series)


def _external_reserve_account(
    advisory_summary: PortfolioSummary,
    target_total_rappen: int | None,
    reserve_release_series_rappen,
    horizon_years: int,
) -> tuple[list[int], list[int]]:
    """RESERVE-FUNDING-LEDGER-001: Reservekonto neben dem SOLL-Strategiepfad.

    Der SOLL-Pfad investiert nur ``target_total`` (= A - E); die Differenz zum
    IST-Startwert ist die externe Reserve, weiterhin Kundengeld. Sie liegt als
    Bargeld (ohne Rendite) auf einem eigenen Konto und fliesst nur gemaess
    Ledger-Release in den Strategiepfad. Liefert (Release je Jahr, Kontostand
    je Jahr inkl. Start). SOLL-Ausweis = Strategiepfad + Kontostand: IST und
    SOLL erklaeren damit dieselbe wirtschaftliche Basis.
    """
    remaining = (
        0 if target_total_rappen is None
        else max(0, int(advisory_summary.total_rappen) - int(target_total_rappen))
    )
    series = list(reserve_release_series_rappen or [])
    releases: list[int] = []
    balance = [remaining]
    for index in range(horizon_years):
        released = min(remaining, max(0, int(series[index]) if index < len(series) else 0))
        remaining -= released
        releases.append(released)
        balance.append(remaining)
    return releases, balance


def _build_simulation_payload(**kwargs) -> dict:
    """Nur das Payload von ``build_deterministic_projection``."""
    return build_deterministic_projection(**kwargs)[0]


def build_deterministic_projection(
    *,
    advisory_summary: PortfolioSummary,
    cashflow_projection_series_rappen: list[int],
    cma: CapitalMarketAssumption,
    targets: dict[str, int],
    minimums: dict[str, int],
    maximums: dict[str, int],
    start_year: int,
    simulation_prefs: dict | None,
    sub_allocations: list[dict] | None = None,
    target_total_rappen: int | None = None,
    target_start_value_rappen: int | None = None,  # alias from rp-ueberarbeitung
    total_summary: PortfolioSummary | None = None,
    total_liabilities_rappen: int = 0,
    external_foundation_projection: dict | None = None,
    reserve_release_series_rappen=None,
    reserve_ledger=None,
    goals: list | None = None,
    goal_inflation_series_bps: list[int] | None = None,
    wealth_tax_contract=None,
    cost_basis: dict | None = None,
) -> tuple[dict, "DeterministicGoalScopeProjection"]:
    """Deterministische Projektion (Hauptpfad) und Ziel-Scope-Werte.

    A-8 (H-283): Der Hauptpfad ist der Pfad der Berichtssimulation
    (``_run_allocation_monte_carlo``) OHNE Volatilitaet -- derselbe
    Cashflow-Vertrag: Abfluesse aller Ausgabenziele (Plan-Scope, A-3),
    Reserve-Freigaben des Scopes (A-7), Steuervertrag nach dem Wachstum und
    vor dem Cashflow (A-4; Gesamtpfade tragen den Betrag ihres Beratungs-
    Pfads, die ersetzte statische Scheibe verlaesst den Cashflow). Vorher
    liefen ``*_mix_series_rappen`` ohne Zielabfluesse und ohne Steuer: die
    sichtbare Hauptlinie lag ueber dem Faecher, den sie erklaeren soll.
    Ohne Ausgabenziele und ohne Steuervertrag ist jede Serie wie bisher.

    Rueckgabe: (Payload, Scope-Projektion). Die Scope-Projektion traegt je
    Prioritaets-Scope (K-01/A-6) den SOLL-Pfad und den Gesamtvermoegens-SOLL-
    Pfad sowie den Pfad ohne Zielabfluesse (``base_*``) -- fuer die
    deterministische Zielanalyse (``DeterministicGoalScopeProjection.value``).
    """
    # Lazy Import (Zirkular-Import-Haertung, siehe Modul-Docstring).
    from services.portfolio_engine import (
        BUCKET_FIELDS,
        _inflation_path_series,
        _real_series_from_nominal,
        _weighted_bucket_metrics,
    )
    from services.portfolio_engine_gesamtvermoegen import (
        _total_financial_target_weights,
    )

    if target_start_value_rappen is not None and target_total_rappen is None:
        target_total_rappen = target_start_value_rappen
    horizon_years = max(1, len(cashflow_projection_series_rappen))
    external_foundation = _coerce_external_foundation_projection(
        external_foundation_projection,
        horizon_years,
    )
    stress_multiplier = _simulation_stress_multiplier(simulation_prefs)
    rebalance_mode = _simulation_rebalance_mode(simulation_prefs)
    transaction_cost_bps = _simulation_transaction_cost_bps(simulation_prefs)
    # C3: gewichtete Bucket-Metriken aus Sub-Allocation, falls vorhanden.
    returns, vols = _weighted_bucket_metrics(cma, sub_allocations)
    # 2026-06-17 (User-Fachentscheid): Liquidität wertet in der PROJEKTION NICHT auf
    # (Cash = 0%, sofern nicht anders gesetzt). Tatsächliche Zinsen kommen ausschliesslich
    # über den abgeleiteten Zinsertrag-Cashflow rein -> kein Doppelzählen, ein 0%-Konto
    # bleibt flach. cma.liquidity_return_bps bleibt fuer risk-free/Sharpe/Optimizer unberührt.
    returns = {**returns, "liquidity": 0}
    vols = {**vols, "liquidity": 0}
    target_start_total = int(target_total_rappen if target_total_rappen is not None else advisory_summary.total_rappen)
    target_values = _target_bucket_values(target_start_total, targets)
    if reserve_ledger is not None and reserve_release_series_rappen is None:
        reserve_release_series_rappen = reserve_ledger.release_series_rappen
    reserve_releases, reserve_balance = _external_reserve_account(
        advisory_summary, target_total_rappen, reserve_release_series_rappen, horizon_years,
    )
    # A-8: dieselben Scopes wie die Berichtssimulation.
    goal_releases = _goal_release_series(reserve_ledger, horizon_years)
    scope_outflows, scope_plan, scope_excluded = _goal_scope_outflow_plan(
        list(goals or []), start_year=start_year, horizon_years=horizon_years,
        inflation_series_bps=goal_inflation_series_bps,
        released_goal_ids=frozenset(goal_id for goal_id, series in goal_releases.items() if any(series)),
    )
    plan_scope = _plan_scope_index(scope_outflows)
    base_cashflows = [int(value or 0) for value in cashflow_projection_series_rappen]
    tax_years = range(len(base_cashflows))  # leere Serie: kein Projektionsjahr (wie bisher)
    # Auflage Abnahme 15.12.: SOLL mit derselben Steuerbasis wie IST -- inklusive
    # Reservekonto (Kontostand zu Jahresbeginn), wie in der Pfadsimulation.
    target_replaced = [
        0 if wealth_tax_contract is None else wealth_tax_contract.replaced_tax_rappen(
            t, current=False, reserve_rappen=reserve_balance[min(t, len(reserve_balance) - 1)],
        ) for t in tax_years
    ]
    current_replaced = [
        0 if wealth_tax_contract is None else wealth_tax_contract.replaced_tax_rappen(t, current=True) for t in tax_years
    ]
    # Z8-W2 Phase 2: Total-Pfad nutzt Asset-Buckets aus Gesamtvermoegen,
    # Liabilities werden als initial_deficit eingebracht. Schuldzinsen
    # liegen ohnehin als recurring expense im cashflow_series.
    total_liabilities_rappen = max(0, int(total_liabilities_rappen or 0))
    downside_returns = {
        key: int(max(-9500, round(returns[key] - vols[key] * stress_multiplier)))
        for key in BUCKET_FIELDS
    }
    upside_returns = {
        key: int(round(returns[key] + vols[key] * stress_multiplier))
        for key in BUCKET_FIELDS
    }
    common = dict(targets=targets, minimums=minimums, maximums=maximums, start_year=start_year)
    # R-00c: dieselben Mandatskosten wie die Pfadsimulation (Median-Linie netto).
    fee_rate = annual_cost_rate(cost_basis)
    current_fee_rate = current_side_rate(cost_basis, fee_rate)  # H-316: IST mit Gebuehr des heutigen Anbieters, sonst wie SOLL
    reserve_fee_base = reserve_balance if forecast_fee_on_reserve(cost_basis) else None  # H-310c (6.3)
    target_mode = dict(rebalance_mode=rebalance_mode, transaction_cost_bps=transaction_cost_bps)
    current_mode = dict(rebalance_mode="none", transaction_cost_bps=0)
    if total_summary is not None and external_foundation is not None:
        property_series, liability_series, pledged_asset_series = external_foundation
        # VORSORGE-PROJECTION-001: externe Vorsorge laeuft als deterministische
        # Serie neben dem Finanzpfad (wie das verpfaendete 3a-Guthaben der
        # indirekten Amortisation).
        pension_series = _pension_series(external_foundation_projection, horizon_years)
        if pension_series is not None:
            pledged_asset_series = [
                int(pledged) + int(pension)
                for pledged, pension in zip(pledged_asset_series, pension_series)
            ]
        financial_summary = _total_financial_summary_without_direct_property(
            total_summary, property_series[0], BUCKET_FIELDS,
        )
        total_current_start = financial_summary.amounts_rappen
        total_target_start = _target_bucket_values(
            financial_summary.total_rappen, _total_financial_target_weights(targets),
        )
        total_current_deficit = 0
    elif total_summary is not None:
        # Backwards compatibility for direct low-level callers that have
        # not supplied the position-derived foundation contract yet.
        total_current_start = total_summary.amounts_rappen
        total_target_start = _target_bucket_values(
            max(0, int(total_summary.total_rappen) - total_liabilities_rappen), targets,
        )
        total_current_deficit = total_liabilities_rappen

    def _paths(outflows: list[int] | None, scope_release: list[int], *, bands: bool = False) -> dict:
        """Alle Pfade eines Scopes: ``outflows`` = Zielabfluesse je Jahr (None =
        keine), ``scope_release`` = Reserve-Freigaben, die der Scope erhaelt.

        Hauptpfade (current/target) nutzen dieselbe momententreue lognormale
        Wachstumskonvention wie die Monte-Carlo-Simulation. Fuer arithmetische
        CMA-Momente gilt v=log(1+(sigma/(1+mu))^2) und der Medianfaktor ist
        exp(log(1+mu)-v/2). Dadurch konvergiert die deterministische Hauptlinie
        zum MC-Median; Mean und einfache Return-Volatilitaet bleiben zugleich
        die publizierten CMA-Momente.
        """
        out = outflows or [0] * horizon_years
        current_cashflows = [base_cashflows[t] - current_replaced[t] - int(out[t]) for t in tax_years]
        target_cashflows = [
            base_cashflows[t] - target_replaced[t] + scope_release[t] - int(out[t]) for t in tax_years
        ]
        current_tax_paid: list[int] = []
        target_tax_paid: list[int] = []
        current_fee_paid: list[int] = []
        target_fee_paid: list[int] = []
        result: dict = {}
        result["current"], _ = _simulate_bucket_path(
            start_values=advisory_summary.amounts_rappen, returns_by_asset=returns, vols_by_asset=vols,
            cashflow_series_rappen=current_cashflows, tax=wealth_tax_contract, tax_paid_out=current_tax_paid,
            annual_cost_rate=current_fee_rate, fee_paid_out=current_fee_paid, **common, **current_mode,
        )
        target_series, result["events"] = _simulate_bucket_path(
            start_values=target_values, returns_by_asset=returns, vols_by_asset=vols,
            cashflow_series_rappen=target_cashflows, tax=wealth_tax_contract, tax_paid_out=target_tax_paid,
            annual_cost_rate=fee_rate, fee_paid_out=target_fee_paid, fee_base_extra_rappen=reserve_fee_base,
            **common, **target_mode,
        )
        # A-10: Tranchen ausserhalb des Scopes zaehlen auch vor der Freigabe nicht.
        pending = _scope_pending_withheld(reserve_releases, scope_release, len(target_series))
        result["target_ex_reserve"] = [int(value) for value in target_series]
        result["target"] = [
            int(value) + balance - held for value, balance, held in zip(target_series, reserve_balance, pending)
        ]
        if bands:
            for name, stressed in (("downside", downside_returns), ("upside", upside_returns)):
                series, _ = _simulate_bucket_path(
                    start_values=target_values, returns_by_asset=stressed,
                    cashflow_series_rappen=target_cashflows, tax=wealth_tax_contract,
                    annual_cost_rate=fee_rate, fee_base_extra_rappen=reserve_fee_base, **common, **target_mode,
                )
                result[name] = [int(value) + balance for value, balance in zip(series, reserve_balance)]
        result["total_current"] = result["total_target"] = []
        if total_summary is None:
            return result
        # Total-wealth paths keep direct property outside the listed-real-estate
        # bucket. Only financial assets receive CMA returns/rebalancing; the
        # position-derived property series and outstanding mortgage principal
        # are added afterwards. Rent remains exactly once in the common
        # cashflow path. Der Gesamtpfad haelt die Reserve im Vermoegen; die
        # Tranche eines Ziels ausserhalb des Scopes verlaesst ihn im
        # Freigabejahr (A-7). Steuer: Betrag des Beratungs-Pfads (A-4).
        total_target_cashflows = [
            base_cashflows[t] - target_replaced[t] - int(out[t]) - (reserve_releases[t] - scope_release[t])
            for t in tax_years
        ]
        total_current, _ = _simulate_bucket_path(
            start_values=total_current_start, returns_by_asset=returns, vols_by_asset=vols,
            cashflow_series_rappen=current_cashflows, carried_tax_rappen=current_tax_paid,
            initial_deficit_rappen=total_current_deficit, carried_fee_rappen=current_fee_paid,
            **common, **current_mode,
        )
        total_target, _ = _simulate_bucket_path(
            start_values=total_target_start, returns_by_asset=returns, vols_by_asset=vols,
            cashflow_series_rappen=total_target_cashflows, carried_tax_rappen=target_tax_paid,
            carried_fee_rappen=target_fee_paid, **common, **target_mode,
        )
        if external_foundation is not None:
            total_current = _combine_financial_and_foundation_series(
                total_current, property_series, liability_series, pledged_asset_series,
            )
            total_target = _combine_financial_and_foundation_series(
                total_target, property_series, liability_series, pledged_asset_series,
            )
        result["total_current"] = total_current
        result["total_target"] = [int(value) - held for value, held in zip(total_target, pending)]
        return result

    def _scope_release(excluded: tuple[str, ...]) -> list[int]:
        # wie ``scope_releases`` in ``_run_allocation_monte_carlo`` (A-7)
        return [
            reserve_releases[t] - min(reserve_releases[t], sum(goal_releases[g][t] for g in excluded))
            for t in tax_years
        ]

    scope_paths = [
        _paths(outflows, _scope_release(scope_excluded[index]), bands=index == plan_scope)
        for index, outflows in enumerate(scope_outflows)
    ]
    base_paths = _paths(None, list(reserve_releases), bands=plan_scope is None)
    main = scope_paths[plan_scope] if plan_scope is not None else base_paths
    current_series, target_series = main["current"], main["target"]
    downside_series, upside_series = main["downside"], main["upside"]
    total_current_series, total_target_series = main["total_current"], main["total_target"]
    rebalance_events = main["events"]
    scope_projection = DeterministicGoalScopeProjection({
        "plan": scope_plan,
        "target": [paths["target"] for paths in scope_paths],
        "target_ex_reserve": [paths["target_ex_reserve"] for paths in scope_paths],
        "total_target": [paths["total_target"] for paths in scope_paths],
        "base_target": base_paths["target"],
        "base_total_target": base_paths["total_target"],
    })
    # zb31: Spaltenachse der Pfade (Spalte t = Ende Kalenderjahr start_year+t-1),
    # als Attribut, nicht als Schluessel (kein Payload-/Hash-Feld).
    scope_projection.start_year, scope_projection.horizon_years = int(start_year), int(horizon_years)
    # S-02: Marktfaktor der SOLL-Strategie (Probe ohne Cashflow, mit Kosten und
    # Rebalancing wie der Pfad, ohne Steuer -- wie der Faktor der Pfadsimulation).
    probe, _ = _simulate_bucket_path(
        start_values=_target_bucket_values(1_000_000_000_00, targets), returns_by_asset=returns, vols_by_asset=vols,
        cashflow_series_rappen=[0] * horizon_years, annual_cost_rate=fee_rate, **common, **target_mode,
    )
    scope_projection.growth = [[1.0]] + [
        [probe[t] / probe[t - 1] if probe[t - 1] > 0 else 1.0] for t in range(1, len(probe))
    ]
    inflation_series_bps = _inflation_path_series(cma, horizon_years, start_year)
    return {
        "horizon_years": horizon_years,
        "start_year": start_year,
        "year_labels": [start_year + offset for offset in range(horizon_years + 1)],
        "rebalance_mode": rebalance_mode,
        "stress_multiplier": stress_multiplier,
        "current_mix_series_rappen": current_series,
        "target_mix_series_rappen": target_series,
        "total_mix_current_series_rappen": total_current_series,
        "total_mix_target_series_rappen": total_target_series,
        "downside_series_rappen": downside_series,
        "upside_series_rappen": upside_series,
        "real_target_series_rappen": _real_series_from_nominal(target_series, inflation_series_bps),
        "inflation_series_bps": inflation_series_bps,
        "rebalancing_events": rebalance_events,
        "reserve_accounting_basis": RESERVE_ACCOUNTING_BASIS,
        "external_reserve_balance_series_rappen": reserve_balance,
        # A-8: Vertrag der Serien oben -- Abfluesse aller Ausgabenziele je Jahr
        # (Plan-Scope, Index t = Kalenderjahr start_year + t) sind abgezogen;
        # mit Steuervertrag nach der modellierten Vermoegenssteuer.
        "projection_basis": DETERMINISTIC_PROJECTION_BASIS + (
            "_after_wealth_tax" if wealth_tax_contract is not None else ""
        ) + ("_after_mandate_fees" if fee_rate else ""),
        "goal_outflow_series_rappen": (
            [int(v) for v in scope_outflows[plan_scope]] if plan_scope is not None else [0] * horizon_years
        ),
    }, scope_projection


DETERMINISTIC_PROJECTION_BASIS = "plan_scope_goal_outflows_v1"


class DeterministicGoalScopeProjection(dict):
    """A-8: deterministische SOLL-Pfade je Prioritaets-Scope (K-01/A-6) fuer
    die Zielanalyse. Schluessel: ``plan`` (wie ``_goal_scope_outflow_plan``),
    ``target`` / ``total_target`` (Pfad je Scope), ``target_ex_reserve`` (SOLL-
    Pfad je Scope ohne Reservekonto, A-10), ``base_target`` /
    ``base_total_target`` (ohne Zielabfluesse)."""

    start_year: int | None = None
    horizon_years: int | None = None
    # S-02 (CIO 31.12.): Marktfaktor der SOLL-Strategie je Spalte (ein Pfad),
    # fuer die Reservierung hoeher priorisierter Zahlungen; kein Schluessel.
    growth: list[list[float]] | None = None

    def goal_column(self, goal, fallback: int) -> int:
        """Pfadspalte, an der ein DATIERTES Ziel (ohne wiederkehrenden Strom)
        gemessen wird: die Kalenderjahr-Spalte seines Zieldatums wie in der
        Pfadsimulation (``_year_index_for_goal``) und im Solver.

        zb31 (Jahreswechsel 31.12.2026): vorher las die deterministische
        Zielanalyse die Spalte ``_goal_projection_years`` -- ein Jahrestag-Mass
        (ADR-1a), auf einer Kalenderjahr-Achse (ADR-2). Liegt Monat/Tag des
        Zieldatums auf oder vor dem Stichtag (z. B. Ziel 31.12.2035, Stichtag
        31.12.2026: 9 statt 10), wurde das Ziel ein Jahr zu frueh bewertet und
        widersprach der Zielerreichung des Faechers. Jenseits des Pfads bleibt
        die Spalte unbegrenzt (``value`` liefert dann None, Formel-Rueckfall wie
        bisher). Wiederkehrende/undatierte Ziele: unveraendert ``fallback``."""
        if self.start_year is None or _is_recurring_outflow_goal(goal):
            return int(fallback)
        anchor = parse_valuation_date(getattr(goal, "target_date", None))
        if anchor is None:
            return int(fallback)
        return max(1, int(anchor.year) - int(self.start_year) + 1)

    def value(self, goal, column: int, *, total: bool = False) -> int | None:
        """Wert des Ziels auf seinem Scope in Spalte ``column``: Pfad nach
        den Abfluessen der Ausgabenziele mit Rang <= eigenem Rang und nach
        Steuer. Die EIGENEN bis ``column`` gebuchten Abfluesse eines
        Ausgabenziels kommen wieder dazu -- das Ziel wird am Vermoegen
        gemessen, das fuer es bereitsteht, nicht am Rest nach seiner eigenen
        Zahlung (keine Doppelzaehlung). Ziele ohne Scope (Rendite-/
        Maximierungsziel, Vermoegensziel ohne vorrangige Ausgabe) lesen den
        Pfad ohne Zielabfluesse. None, wenn kein Pfad vorliegt."""
        entry = self["plan"].get(str(getattr(goal, "id", "")))
        key = "total_target" if total else "target"
        if entry and entry.get("due_columns") and not total:
            # A-10: ein Ausgabenziel wird nicht aus dem Reservekonto anderer
            # Quellen finanziert (wie ``_goal_scope_success``).
            key = "target_ex_reserve"
        series = self[key][entry["scope"]] if entry else self[f"base_{key}"]
        if not 0 <= int(column) < len(series):
            return None
        own = sum(int(v) for c, v in ((entry or {}).get("own_by_column") or {}).items() if c <= int(column))
        return int(series[int(column)]) + own

    def stream_result(self, goal) -> dict | None:
        """zielwk: Zahlungsstrom auf dem deterministischen Scope-Pfad nach
        DERSELBEN Definition wie Faecher (``_goal_scope_success``) und Solver
        (``goal_attribution.goal_shortfall_per_path``): erfuellt, wenn JEDE
        Zahlung bis zur letzten Faelligkeit im Pfad gedeckt ist; bezahlt = bei
        Faelligkeit bezahlte Summe, Bezug = Summe aller Zahlungen im Pfad;
        Messspalte = letzte Faelligkeit (``_year_index_for_goal``). Vorher las
        die Zielanalyse den Pfad VOR der ersten Faelligkeit gegen einen
        Jahresbetrag. None ohne Faelligkeit im Pfad (Formel-Rueckfall)."""
        entry = self["plan"].get(str(getattr(goal, "id", "")))
        # S-02 (CIO 31.12.): jedes Ausgabenziel mit Faelligkeit im Pfad (ein
        # Einmalziel ist ein Strom mit einer Rate) -- dieselbe Regel nach Rang
        # wie Faecher und Solver; vorher bewertete die Zielanalyse ein
        # Einmalziel mit der Reserve-Naeherung ohne vorrangige Ziele.
        if not entry or not entry.get("due_columns") or not entry.get("own_by_column"):
            return None
        single = [[[int(value)] for value in series] for series in self["target_ex_reserve"]]
        result = _goal_scope_success(entry, single, growth=self.growth)
        return None if result is None else {**result, "column": int(entry["due_columns"][-1]),
                                            "first_column": int(entry["due_columns"][0])}


# mcq (H-375 F1, C-H376-01 Pkt. 3): Kappung der Pfadzahl. Obergrenze 20'000 =
# Standard (vektorisierter Kern, antithetisch; Laufzeit und Standardfehler
# gemessen in H-377). Untergrenze 250 bleibt fuer Entwickler- und Testlaeufe;
# die Anzeige bindet ihre Rundung an die tatsaechlich gerechnete Pfadzahl
# (core/mc_precision.py), ein kleinerer Lauf zeigt also gröbere Werte statt
# falscher Genauigkeit.
MIN_MONTE_CARLO_SIMULATIONS = 250
MAX_MONTE_CARLO_SIMULATIONS = 20_000


def _monte_carlo_simulations(simulation_prefs: dict | None) -> int:
    # Lazy Import (Zirkular-Import-Haertung, siehe Modul-Docstring).
    from services.portfolio_engine import DEFAULT_MONTE_CARLO_SIMULATIONS

    raw = (simulation_prefs or {}).get("monteCarloRuns")
    try:
        value = int(str(raw).strip()) if raw not in (None, "", False) else DEFAULT_MONTE_CARLO_SIMULATIONS
    except (TypeError, ValueError):
        value = DEFAULT_MONTE_CARLO_SIMULATIONS
    return max(MIN_MONTE_CARLO_SIMULATIONS, min(MAX_MONTE_CARLO_SIMULATIONS, value))


# mcdet (H-370): Version der Seed-Konstruktion der Allokations-Simulation.
# v2 = Inhalts-Seed ohne Datenbank-IDs (vorher mandate_id + cma.id).
# v3 (mcq, H-375 F2) = Common Random Numbers: der Seed beschreibt nur noch den
# Zufallsraum -- Horizont (Jahre), Pfadzahl und die Anlageklassen in ihrer
# Reihenfolge (Dimension der Ziehung). Keine Strategie-Inputs mehr (Gewichte,
# Sub-Verteilung, CMA-Momente, Korrelation, Stress, Rebalancing, Kosten):
# jede Strategie desselben Falls laeuft auf denselben Zufallszahlen, ein
# Vergleich A gegen B misst die Strategie und nicht das MC-Rauschen. Vorher
# verschob 1 bp von Alternativen zu Obligationen den P50 nach 20 Jahren im
# Fundament-Fall um CHF 15'390 (neue Wuerfel), jetzt um Franken.
MC_SEED_SCHEME = "allocation-mc-seed-v3-crn"


def _mc_seed_part(part):
    """F6 (H-375): typtreue, kanonische Form eines Seed-Teils. Vorher
    ``str(part or "")``: 0, None und "" fielen zusammen (z. B. 0 bp und
    "kein Wert"), ebenso 1 und "1"."""
    if part is None or isinstance(part, (bool, str)):
        return [type(part).__name__, part]
    if isinstance(part, int):
        return ["int", int(part)]
    if isinstance(part, float):
        return ["float", repr(float(part))]
    if isinstance(part, (list, tuple)):
        return ["list", [_mc_seed_part(item) for item in part]]
    raise TypeError(f"Seed-Teil ohne kanonische Form: {type(part).__name__}")


def _monte_carlo_seed(*parts) -> int:
    payload = json.dumps([_mc_seed_part(part) for part in parts], separators=(",", ":"), ensure_ascii=True)
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return int(digest[:16], 16)


MC_CALCULATION_BASIS_SCHEMA = "allocation-mc-calculation-basis-v1"


def _mc_calculation_basis(*, seed, simulations, start_year, goals, goal_inflation, stress_multiplier,
                          crisis_strength, cost_basis, kernel_inputs: dict, moment_inputs) -> dict:
    """Kanonische, ID-freie Eingaben eines Laufs (H-375 F4 / C-H376-01 Pkt. 2).

    ``kernel_inputs`` sind GENAU die Argumente des Pfadkerns (ohne die
    Ziehungen, die Seed und ``draw_scheme`` festlegen): Zeitreihen der
    Cashflows, Reserve, Ziel-Scopes und Fundament, Startbestaende, Startschuld,
    Ziel-/Bandgewichte, Rebalancing, Kosten (wirksame Saetze, nicht die
    Beschriftung der Kostenbasis), Steuervertrag, Cholesky-Faktor
    (Korrelation unter Krise und Stress) und Verteilungsparameter. Floats
    exakt (``repr``); Ziele ueber ihren wirtschaftlichen Fingerabdruck."""
    inputs = dict(kernel_inputs)
    # Plattformtreu: die Log-Parameter entstehen ueber ``math.log``/``log1p``
    # (libm: Windows und Linux koennen im letzten Bit abweichen). Der Nachweis
    # bindet deshalb ihre Eingaben (arithmetische Rendite/Volatilitaet je
    # Klasse, Stressfaktor, Schiefe/Kurtosis, Tail-Schalter) plus die Version
    # der Umrechnung (``return_moment_model``) -- dieselbe Rechnung, derselbe
    # Nachweis auf jeder Maschine.
    inputs.pop("log_parameters", None)
    inputs["moment_inputs"] = moment_inputs
    contract = inputs.pop("wealth_tax_contract", None)
    if contract is None:
        tax = None
    else:
        try:
            tax = {"basis_id": contract.basis_id(), "contract": _mc_fingerprint(contract)}
        except TypeError:
            regime = type(contract.tax_regime)
            tax = {"basis_id": contract.basis_id(), "regime": f"{regime.__module__}.{regime.__qualname__}"}
    return {
        "schema": MC_CALCULATION_BASIS_SCHEMA,
        "valuation_date": valuation_date().isoformat(),
        "start_year": int(start_year),
        "simulations": int(simulations),
        "seed": int(seed),
        "seed_scheme": MC_SEED_SCHEME,
        "draw_scheme": MC_DRAW_SCHEME,
        "mc_model_version": MC_KERNEL_MODEL_VERSION,
        "return_moment_model": RETURN_MOMENT_MODEL_VERSION,
        "drawdown_model": DRAWDOWN_REFINEMENT_MODEL_VERSION,
        "stress_multiplier": _mc_fingerprint(float(stress_multiplier)),
        "crisis_strength": _mc_fingerprint(float(crisis_strength)),
        "goal_inflation_bps": [int(v or 0) for v in goal_inflation],
        "goals": _mc_goal_fingerprint(goals),
        "tax": tax,
        "kernel": _mc_fingerprint(inputs),
    }


def _mc_volatile_column(name: str) -> bool:
    return name == "id" or name.endswith("_id") or name.endswith("_at")


def _mc_goal_fingerprint(goals) -> list:
    """Ziele des Laufs typtreu und ID-frei (alle Spalten ausser Schluesseln
    ``id``/``*_id`` und Zeitstempeln ``*_at``), sortiert -- dieselben Ziele
    ergeben in jeder Datenbank denselben Nachweis (H-370)."""
    rows = []
    for goal in goals or ():
        table = getattr(goal, "__table__", None)
        if table is not None:
            row = {c.name: _mc_fingerprint(getattr(goal, c.key, None)) for c in table.columns if not _mc_volatile_column(c.name)}
        elif isinstance(goal, dict):
            row = {str(k): _mc_fingerprint(v) for k, v in goal.items() if not _mc_volatile_column(str(k))}
        else:
            row = {"repr": repr(goal)}
        rows.append(json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=True))
    return sorted(rows)


def _mc_calculation_digest(basis: dict) -> str:
    payload = json.dumps(basis, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return "sha256:" + hashlib.sha256(payload.encode("ascii")).hexdigest()


_DISPLAY_QUANTILES = (("p5", 0.05), ("p10", 0.10), ("p25", 0.25), ("p50", 0.50), ("p75", 0.75), ("p90", 0.90))
# Batch-Means: Standardfehler der Quantile aus B unabhaengigen Teilstichproben
# (antithetische Paare bleiben zusammen). Unter MIN_BATCH_PATHS Pfaden je
# Teilstichprobe die verteilungsfreie Ordnungsstatistik (vorsichtiger).
_SE_BATCHES = 20
_MIN_BATCH_PATHS = 100


def _quantile_standard_errors(columns, n_paths: int) -> dict:
    """SE je Quantil und Spalte (Rappen). Antithetische Paare (Pfad i und
    i + ceil(N/2)) sind negativ korreliert; die Formel fuer unabhaengige Pfade
    ueberschaetzte das SE des Medians um Faktor ~4 (H-377, 30 Seeds). Darum
    Batch-Means ueber ganze Paare."""
    if isinstance(columns, PathColumns) and n_paths // _SE_BATCHES >= _MIN_BATCH_PATHS:
        matrix = columns.matrix.astype(np.float64)
        half = (n_paths + 1) // 2
        batch_of = (np.arange(n_paths) % half) % _SE_BATCHES
        members = [np.flatnonzero(batch_of == b) for b in range(_SE_BATCHES)]
        qs = [q for _key, q in _DISPLAY_QUANTILES]
        per_batch = np.stack([np.quantile(matrix[:, idx], qs, axis=1) for idx in members])  # (B, Q, Y)
        se = per_batch.std(axis=0, ddof=1) / math.sqrt(_SE_BATCHES)
        out = {key: se[i].tolist() for i, (key, _q) in enumerate(_DISPLAY_QUANTILES)}
        filled = matrix.shape[0]
        return {key: values + [0.0] * (len(columns) - filled) for key, values in out.items()}
    rows = columns.sorted_rows() if isinstance(columns, PathColumns) else [
        np.sort(np.asarray(values, dtype=np.float64)) for values in columns
    ]
    return {key: [quantile_standard_error(row, q) for row in rows] for key, q in _DISPLAY_QUANTILES}


_KPI_MIN_STEP_BPS = 10  # hoechstens eine Nachkommastelle in Prozent


def _batch_statistic_se(values, statistic, n_paths: int) -> float | None:
    """Batch-Means-SE einer Kennzahl ueber ganze antithetische Paare (wie die
    Faecherquantile); unter 2'000 Pfaden None (verteilungsfrei nicht definiert)."""
    arr = np.asarray(values, dtype=np.float64)
    if arr.size != n_paths or n_paths // _SE_BATCHES < _MIN_BATCH_PATHS:
        return None
    half = (n_paths + 1) // 2
    batch_of = (np.arange(n_paths) % half) % _SE_BATCHES
    stats = np.asarray([statistic(arr[batch_of == b]) for b in range(_SE_BATCHES)], dtype=np.float64)
    return float(stats.std(ddof=1) / math.sqrt(_SE_BATCHES))


def _lower_tail_mean(values: np.ndarray) -> float:
    ordered = np.sort(values)
    k = max(1, int(math.ceil(0.05 * ordered.size)))
    return float(ordered[:k].mean())


def _kpi_display_steps(n_paths: int, samples: dict) -> dict:
    """mcq2 (A1212 A3): Rundungsstufe je skalarer MC-Kennzahl (bp, Reihe 1-2-5,
    >= 2 SE, mindestens 10 bp). Ohne SE (kleine Pfadzahl) ganze Prozent."""
    statistics = {
        "var_95_1y_bps": (lambda v: float(np.quantile(v, 0.05))),
        "cvar_95_1y_bps": _lower_tail_mean,
        "volatility_1y_bps": (lambda v: float(np.std(v))),
        "max_drawdown_p50_bps": (lambda v: float(np.quantile(v, 0.50))),
    }
    steps = {}
    for scope, (returns, drawdowns) in samples.items():
        for name, statistic in statistics.items():
            values = drawdowns if name.startswith("max_drawdown") else returns
            se = _batch_statistic_se(values, statistic, n_paths) if values else None
            steps[f"{scope}_{name}"] = 100 if se is None else max(_KPI_MIN_STEP_BPS, scalar_display_step_bps(se))
    return steps


def _display_precision(simulations: int, fans: dict, kpi_samples: dict | None = None) -> dict:
    """H-375 F1: Rundungsstufe je Quantil und Spalte (>= 2 SE) und Anzahl
    Pfade unter null je Spalte (Aufbrauchjahr, Wilson) -- die Anzeige rundet
    nur mit diesen Werten (core/mc_precision.py)."""
    n = int(simulations)
    block: dict = {"policy": MC_PRECISION_POLICY, "n_paths": n, "probability_band_pp": probability_band_text(n)}
    for name, columns in fans.items():
        rows = columns.sorted_rows() if isinstance(columns, PathColumns) else [
            np.sort(np.asarray(values, dtype=np.float64)) for values in columns
        ]
        errors = _quantile_standard_errors(columns, n)
        steps = {key: [display_step_rappen(se) for se in values] for key, values in errors.items()}
        block[f"{name}_fan_steps_rappen"] = steps
        negatives = [int(np.searchsorted(row, 0.0, side="left")) for row in rows]
        block[f"{name}_negative_paths_by_column"] = negatives
        # mcq2 (A1212 A4): Aufbrauchjahr aus der UNGERUNDETEN Reihe (Wilson auf
        # denselben Rohpfaden); gerundet wird erst die Anzeige. Die Kanaele lesen
        # Spalte und unsicheren Bereich aus diesem Eintrag.
        quantiles = {key: [_percentile_sorted(row, q) for row in rows] for key, q in _DISPLAY_QUANTILES}
        block[f"{name}_depletion_columns"] = depletion_columns(quantiles, negatives, n)
    if kpi_samples:
        block["kpi_steps_bps"] = _kpi_display_steps(n, kpi_samples)
    return block


def _percentile(values, quantile: float) -> int:
    # mcq (H-375 F1): Sortierung per numpy (gleiche Ordnung, gleiche
    # float64-Werte wie ``sorted(float(v))``), Interpolation unveraendert.
    if isinstance(values, np.ndarray):
        if values.size == 0:
            return 0
        ordered = np.sort(values.astype(np.float64, copy=False))
    else:
        if not values:
            return 0
        ordered = np.sort(np.asarray(values, dtype=np.float64))
    return _percentile_sorted(ordered, quantile)


def _percentile_sorted(ordered: np.ndarray, quantile: float) -> int:
    """Lineare Interpolation auf bereits aufsteigend sortierten Werten."""
    if len(ordered) == 0:
        return 0
    if len(ordered) == 1:
        return int(round(float(ordered[0])))
    q = max(0.0, min(1.0, float(quantile)))
    index = q * (len(ordered) - 1)
    lower = int(math.floor(index))
    upper = int(math.ceil(index))
    if lower == upper:
        return int(round(float(ordered[lower])))
    weight = index - lower
    value = float(ordered[lower]) * (1 - weight) + float(ordered[upper]) * weight
    return int(round(value))


def _quantile_series(columns, quantile: float) -> list[int]:
    """Quantil je Spalte; fuer ``PathColumns`` wird jede Spalte einmal
    sortiert und fuer alle Quantile wiederverwendet."""
    if isinstance(columns, PathColumns):
        return [_percentile_sorted(row, quantile) for row in columns.sorted_rows()]
    return [_percentile(values, quantile) for values in columns]


def _annualized_return_bps(start_value: int, end_value: int, years: int) -> int:
    # #AA-6 Fix (2026-06-12): Aufgebrauchte Pfade (end_value <= 0) sind ein
    # Totalverlust und muessen mit -100% (-10000 bps) einfliessen, nicht mit 0
    # (das verzerrte Median + Erfolgsrate nach oben). Konsistent zu _return_bps.
    if end_value <= 0:
        return -10000
    if years <= 0 or start_value <= 0:
        return 0
    return int(round((math.pow(end_value / start_value, 1 / years) - 1) * 10000))


def _twr_annualized_bps(growth_product: float, years: int) -> int:
    # #AA-5 (2026-06-12): annualisierte time-weighted Rendite aus dem Produkt der
    # jaehrlichen Markt-Wachstumsfaktoren (cashflow-bereinigt). Eingebrochene Pfade
    # (Produkt <= 0) -> -100% (analog _annualized_return_bps Floor, #AA-6).
    if years <= 0:
        return 0
    if growth_product <= 0:
        return -10000
    return int(round((math.pow(growth_product, 1 / years) - 1) * 10000))


def _return_bps(start_value: int, end_value: int) -> int:
    if start_value <= 0 or end_value <= 0:
        return -10000 if end_value <= 0 else 0
    return int(round((end_value / start_value - 1) * 10000))


def _loss_bps(start_value: int, end_value: int) -> int:
    return max(0, -_return_bps(start_value, end_value))


def _stddev_bps(values: list[int | float]) -> int:
    """Populations-Standardabweichung (in bps) einer Return-Verteilung — fuer die
    simulierte 1-Jahres-Volatilitaet (SOLL/IST-Kennzahlenvergleich)."""
    if not values or len(values) < 2:
        return 0
    mean = sum(float(v) for v in values) / len(values)
    var = sum((float(v) - mean) ** 2 for v in values) / len(values)
    return int(round(math.sqrt(var)))


def _conditional_percentile_average(values: list[int | float], quantile: float, *, upper_tail: bool = False) -> int:
    if not values:
        return 0
    threshold = _percentile(values, quantile)
    if upper_tail:
        tail = [float(value) for value in values if float(value) >= float(threshold)]
    else:
        tail = [float(value) for value in values if float(value) <= float(threshold)]
    if not tail:
        return int(threshold)
    return int(round(sum(tail) / len(tail)))


def _max_drawdown_bps(path_values: list[int]) -> int:
    peak = 0
    max_drawdown = 0
    for raw_value in path_values:
        value = max(0, int(raw_value or 0))
        peak = max(peak, value)
        if peak <= 0:
            continue
        drawdown = int(round((peak - value) / peak * 10000))
        if drawdown > max_drawdown:
            max_drawdown = drawdown
    return max_drawdown


_RECURRING_GOAL_TYPES = ("Wiederkehrende_Ausgabe", "Pensionsausgabe")


def _is_recurring_outflow_goal(goal: Goal) -> bool:
    # Lazy Import (Zirkular-Import-Haertung, siehe Modul-Docstring).
    from services.portfolio_engine import _norm_text

    return _norm_text(goal.goal_type).strip() in _RECURRING_GOAL_TYPES


def _shared_recurring_series(
    goal: Goal, start_year: int, horizon_years: int,
    inflation_series_bps: list[int] | None = None,
) -> list[int]:
    """Der kanonische Occurrence-Pfad, identisch zum Solver.

    GOAL-RECURRENCE-SCHEDULE-001 / ADR-2 (Owner-Entscheid 2026-10-11):
    dieselbe Funktion, die services/optimizer/goal_liabilities.py aufruft.
    Vorher rechnete diese Seite ``annualisierter Betrag x Anzahl beruehrter
    Kalenderjahr-Labels`` (``_full_goal_duration_years`` /
    ``_goal_duration_years``) -- dieselbe Ueberbuchung von Teiljahren wie
    beim Solver, nur unabhaengig implementiert.

    Index ``i`` ist das Kalenderjahr ``start_year + i``, konsistent zur
    Cashflow-Serie. ``inflation_series_bps`` (nur fuer value_mode='real'):
    derselbe Ziel-Inflationspfad wie im Solver, je Bucket kumulativ mit
    Faktor 1.0 im laufenden Jahr (GOAL-REAL-SPENDING-INFLATION-PARITY-001).
    Ohne Angabe nominal -- fuer Faelligkeitsindex und Abschneide-Anteil.

    Die Wahrscheinlichkeitsgewichtung wird IM Enumerator angewandt, damit
    Solver und Reporting identisch runden (Codex-Review 2026-10-11): vorher
    rundete der Solver pro Bucket und das Reporting die Gesamtsumme mit
    ``int()``, was bei zwei Raten zu 101 Rappen und 50 % zu 100 gegen 101
    Rappen fuehrte. Aufrufer duerfen den Faktor deshalb NICHT erneut
    anwenden.
    """
    # Lazy Import (Zirkular-Import-Haertung, siehe Modul-Docstring).
    from services.portfolio_engine import _parse_iso_date

    # Lazy Import (Zirkular-Import-Haertung, siehe Modul-Docstring).
    from services.portfolio_engine import _goal_probability_factor

    return recurring_occurrence_series(
        amount_per_occurrence_rappen=int(goal.target_amount_rappen or 0),
        frequency=goal.frequency,
        start_date=_parse_iso_date(goal.start_date),
        end_date=_parse_iso_date(goal.target_date),
        is_ongoing=bool(int(goal.is_ongoing or 0)),
        base_year=int(start_year),
        horizon_years=int(horizon_years),
        inflation_series_bps=inflation_series_bps,
        probability_factor=_goal_probability_factor(goal),
    )


def _year_index_for_goal(goal: Goal, start_year: int, horizon_years: int) -> int:
    if _is_recurring_outflow_goal(goal):
        # GOAL-RECURRENCE-SCHEDULE-001 / ADR-2: der Auswertungsindex ist das
        # LETZTE Kalenderjahr-Bucket mit einer tatsaechlichen Faelligkeit --
        # dort muss der kumulierte Strom finanziert sein. Vorher war es das
        # letzte beruehrte Kalenderjahr-LABEL, also auch dann ein Jahr
        # spaeter, wenn in jenem Jahr gar keine Zahlung mehr anfiel.
        series = _shared_recurring_series(goal, start_year, horizon_years)
        paid = [i for i, value in enumerate(series) if value > 0]
        if paid:
            return max(1, min(paid[-1] + 1, int(horizon_years)))
        # Keine Faelligkeit im Horizont: der Index ist fuer das Ergebnis
        # irrelevant, _monte_carlo_goal_summary behandelt das separat.
        return max(1, min(int(horizon_years), int(horizon_years)))

    # GOAL-CALENDAR-HORIZON-PARITY-001: derselbe KALENDERJAHR-Bucket wie der
    # Solver (goal_liabilities._resolve_target_year_index /
    # _build_einmalige_ausgabe): Spalte t ist das Vermoegen am Ende des
    # Kalenderjahres start_year + t - 1. Vorher stand hier der Jahrestag-
    # Horizont (_goal_projection_years); er bewertete ein Ziel mit Datum im
    # Jahr Y meist am Ende von Y - 1, also ein Jahr zu frueh, und konnte fuer
    # dasselbe Ziel ein anderes Verdikt liefern als der Solver.
    from services.portfolio_engine import _parse_iso_date

    anchor = _parse_iso_date(goal.target_date)
    if anchor is not None:
        years = int(anchor.year) - int(start_year) + 1
    else:
        years = int(goal.horizon_years or 1)
    return max(1, min(int(years or 1), int(horizon_years)))


_EXPENSE_GOAL_TYPES = ("Einmalige_Ausgabe", "Wiederkehrende_Ausgabe", "Pensionsausgabe")
# A-7 Auflage (Codex H-287): Hinweis an Ausgabenzielen mit Bezug Gesamtvermoegen.
EXPENSE_GOAL_ADVISORY_BASIS_NOTE = (
    "Ausgabenziel: bewertet auf dem Beratungsvermögen, nicht auf dem Gesamtvermögen. "
    "Vermögen ausserhalb des Beratungsportfolios deckt diese Ausgabe in der Rechnung nicht."
)
_WEALTH_GOAL_TYPES = ("Kapitalerhalt", "Vermoegensziel")


def expense_goal_advisory_basis_note(goal: Goal) -> str | None:
    """Hinweis zur Bewertungsbasis eines Ausgabenziels mit Bezug Gesamtvermoegen.

    A-7 Auflage (Codex H-287/H-291, #1050): EINE Regel fuer die Zielzeile der
    Simulation und die Kundenkanaele (Beratungsbericht/PDF), damit der Hinweis
    nicht nur im Payload steht. ``None`` fuer Ziele mit Beratungsbezug,
    Vermoegensziele und durch Vorsorge gedeckte Pensionsausgaben."""
    helpers = _goal_metric_helpers()
    if (
        helpers._norm_text(getattr(goal, "goal_type", None)) in _EXPENSE_GOAL_TYPES
        and helpers._goal_uses_total_scope(goal)
        and not helpers._goal_pension_state_funded(goal)
    ):
        return EXPENSE_GOAL_ADVISORY_BASIS_NOTE
    return None


def _goal_metric_helpers() -> SimpleNamespace:
    """Ziel-Helfer der Engine, an EINER Stelle lazy importiert (Zirkular-
    Import-Haertung, siehe Modul-Docstring) -- fuer die Zusammenfassung je Ziel
    und den Abflussplan der Scope-Pfade (K-01)."""
    from services.portfolio_engine import (
        _annualize_goal_amount,
        _compute_goal_score,
        _external_assets_inflation_value,
        _goal_hardness_key,
        _goal_pension_state_funded,
        _goal_probability_factor,
        _goal_reserve_for_goal,
        _goal_target_wealth_rappen,
        _goal_uses_total_scope,
        _norm_text,
    )
    from services.portfolio_engine_reserve import _real_expense_value_rappen

    return SimpleNamespace(
        _annualize_goal_amount=_annualize_goal_amount,
        _compute_goal_score=_compute_goal_score,
        _external_assets_inflation_value=_external_assets_inflation_value,
        _goal_hardness_key=_goal_hardness_key,
        _goal_pension_state_funded=_goal_pension_state_funded,
        _goal_probability_factor=_goal_probability_factor,
        _goal_reserve_for_goal=_goal_reserve_for_goal,
        _goal_target_wealth_rappen=_goal_target_wealth_rappen,
        _goal_uses_total_scope=_goal_uses_total_scope,
        _norm_text=_norm_text,
        _real_expense_value_rappen=_real_expense_value_rappen,
    )


def _goal_rank(goal: Goal) -> int:
    """Rang wie ``goal_liabilities._resolve_rank`` (GOAL-FUNDING-PRIORITY-001):
    ``goal.rank`` als positive Zahl, sonst 1."""
    try:
        value = int(getattr(goal, "rank", None))
    except (TypeError, ValueError):
        return 1
    return value if value > 0 else 1


def _goal_scope_outflow_plan(
    goals: list[Goal],
    *,
    start_year: int,
    horizon_years: int,
    inflation_series_bps: list[int] | None,
    released_goal_ids: frozenset[str] = frozenset(),
) -> tuple[list[list[int]], dict[str, dict], list[tuple[str, ...]]]:
    """K-01 (H-282): Zielabfluesse fuer die Erfolgsquote der Simulation.

    Befund: Die Berichtssimulation zog Ausgabenziele nie vom Pfad ab und
    verglich bei wiederkehrenden Zielen das Endvermoegen OHNE Entnahmen mit
    der Summe der Raten (1 Mio., 80'000/Jahr, 25 Raten: 84 % statt ~38 %;
    IST 80 % statt ~22 %). Das Geld frueher Raten verzinste sich weiter, und
    ein Pfad, der mitten im Strom leer ist, galt als erfolgreich.

    Jetzt wie der Solver (GOAL-ACHIEVABILITY-ATTRIBUTION-001,
    ``priority_funded``): je Ziel ein Scope aus den Abfluessen aller
    Ausgabenziele mit Rang <= eigenem Rang (Gleichrang teilt den Scope). Die
    Simulation fuehrt je eindeutigem Scope einen eigenen Pfad mit denselben
    Zufallszahlen, Cashflows, Reserve-Freigaben und Rebalancings; das Ziel ist
    auf einem Pfad erreicht, wenn dieser an jeder eigenen Faelligkeit >= 0 ist
    (``objective._goal_probability_core``).

    Betraege aus denselben Helfern wie bisher im Bericht: wiederkehrend
    occurrence-exakt (``_shared_recurring_series``, Wahrscheinlichkeitsfaktor
    darin), einmalig der Zielbetrag im Faelligkeitsjahr
    (``_year_index_for_goal``). Bucket ``i`` wird in Spalte ``i + 1``
    abgezogen (Kalenderjahr ``start_year + i``, wie die Cashflow-Serie).

    A-7: wie ``PriorityScopeWealth._scope_key`` gehoeren zum Scope von Rang
    ``r`` auch die Ziele, deren Reserve-Freigaben er NICHT erhaelt: jedes Ziel
    mit Rang > ``r``, das Freigaben aus dem Ledger bekommt
    (``released_goal_ids``). Abfluss und quellengebundene Finanzierung
    gehoeren zusammen. Ein Scope ist damit (Abflussserie, entfallende
    Freigaben); ohne Freigaben bleibt alles wie bisher.

    Rueckgabe: (Abflussserie je Scope, goal_id -> {scope, due_columns,
    own_total_rappen}, entfallende Freigabe-Ziel-IDs je Scope).
    """
    helpers = _goal_metric_helpers()
    horizon = max(1, int(horizon_years))
    own: list[tuple[Goal, int, list[int]]] = []
    for goal in goals:
        goal_type = helpers._norm_text(goal.goal_type)
        if goal_type not in _EXPENSE_GOAL_TYPES or helpers._goal_pension_state_funded(goal):
            continue
        if goal_type in ("Wiederkehrende_Ausgabe", "Pensionsausgabe"):
            is_real = str(getattr(goal, "value_mode", "") or "").strip().lower() == "real"
            series = [
                max(0, int(value))
                for value in _shared_recurring_series(
                    goal, start_year, horizon, inflation_series_bps if is_real else None,
                )[:horizon]
            ]
            series += [0] * (horizon - len(series))
        else:
            amount = int(
                helpers._real_expense_value_rappen(goal, helpers._annualize_goal_amount(goal), inflation_series_bps)
                * helpers._goal_probability_factor(goal)
            )
            series = [0] * horizon
            series[_year_index_for_goal(goal, start_year, horizon) - 1] = max(0, amount)
        own.append((goal, _goal_rank(goal), series))

    scopes: list[list[int]] = []
    scope_index: dict[tuple, int] = {}
    scope_excluded: list[tuple[str, ...]] = []
    plan: dict[str, dict] = {}

    def _excluded(rank: int) -> tuple[str, ...]:
        # PriorityScopeWealth._excluded_ids, gefiltert auf Ziele mit Freigaben.
        return tuple(sorted({
            str(other.id) for other in goals
            if _goal_rank(other) > rank and str(other.id) in released_goal_ids
        }))

    def _index(scope: list[int], excluded: tuple[str, ...]) -> int:
        key = (tuple(scope), excluded)
        if key not in scope_index:
            scope_index[key] = len(scopes)
            scopes.append(scope)
            scope_excluded.append(excluded)
        return scope_index[key]

    def _cumulative(rank: int, strict: bool) -> list[int]:
        out = [0] * horizon
        for _sibling, sibling_rank, sibling_series in own:
            if sibling_rank < rank or (not strict and sibling_rank == rank):
                for i, value in enumerate(sibling_series):
                    out[i] += value
        return out

    for _goal, rank, _series in own:  # Scope-Nummern in Eingabereihenfolge (wie bisher)
        _index(_cumulative(rank, False), _excluded(rank))
    for goal, rank, series in own:
        scope_number = _index(_cumulative(rank, False), _excluded(rank))
        # S-02 (CIO 31.12./01.01.): Faelligkeiten der hoeheren Raenge -- Rang r
        # wird auf seinem Bezahlt-Pfad bewertet (Raten der Raenge 1..r-1 voll
        # gebucht, kuenftige reserviert; core.priority_cover).
        higher = _cumulative(rank, True)
        higher_groups = []
        for other_rank in sorted({other_rank for _o, other_rank, _s in own if other_rank < rank}):
            group_series = [0] * horizon
            for _sibling, sibling_rank, sibling_series in own:
                if sibling_rank == other_rank:
                    for i, value in enumerate(sibling_series):
                        group_series[i] += value
            above = _cumulative(other_rank, True)
            higher_groups.append((
                _index(_cumulative(other_rank, False), _excluded(other_rank)),
                {i + 1: value for i, value in enumerate(group_series) if value > 0},
                {i + 1: value for i, value in enumerate(above) if value > 0},
            ))
        rank_series = [0] * horizon
        rank_members: list[list[tuple[tuple, int]]] = [[] for _ in range(horizon)]
        for sibling, sibling_rank, sibling_series in own:
            if sibling_rank == rank:
                for i, value in enumerate(sibling_series):
                    rank_series[i] += value
                    if value > 0:
                        rank_members[i].append((_rank_member_key(sibling.id), value))
        plan[str(goal.id)] = {
            "scope": scope_number,
            "due_columns": tuple(i + 1 for i, value in enumerate(series) if value > 0),
            "own_total_rappen": sum(series),
            # C-H283-K01-01: Betraege je Faelligkeit (Spalte i + 1) fuer die
            # puenktlich gedeckte Summe; Gleichrang teilt einen Fehlbetrag anteilig.
            "own_by_column": {i + 1: value for i, value in enumerate(series) if value > 0},
            "rank_by_column": {i + 1: rank_series[i] for i, value in enumerate(series) if value > 0},
            # S-02 (Codex H-284/H-287): alle gleichrangigen Faelligkeiten je
            # Spalte, stabil sortiert -- der Fehlbetrag wird EINMAL je Gruppe
            # ganzzahlig verteilt, nicht je Ziel einzeln abgerundet.
            "member_key": _rank_member_key(goal.id),
            "group_due_by_column": {i + 1: value for i, value in enumerate(rank_series) if value > 0},
            "higher_due_by_column": {i + 1: value for i, value in enumerate(higher) if value > 0},
            # S-02 (CIO 01.01.): je hoeherem Rang (aufsteigend) sein Scope und
            # seine Faelligkeiten -- sein unbezahlter Teil geht in den
            # Bezahlt-Pfad dieses Rangs ein (core.priority_cover).
            "higher_groups": tuple(higher_groups),
            "rank_members_by_column": {
                i + 1: tuple(sorted(rank_members[i])) for i, value in enumerate(series) if value > 0
            },
        }
    # A-6: Vermoegensziele (Solver: target_kind "wealth_at_t") auf dem Scope der
    # Ausgabenziele mit Rang <= eigenem Rang (Gleichrang inklusive), ohne
    # eigenen Abfluss -- wie ``goal_liabilities.goals_to_liabilities``. Dieser
    # Scope ist stets der eines Ausgabenziels (kein neuer Pfad); ohne hoeher
    # oder gleich priorisierte Ausgaben bleibt das Ziel auf dem Hauptpfad --
    # ausser es entfallen Freigaben nachrangiger Ziele (A-7, eigener Pfad).
    # Rendite- und Maximierungsziele sind scope-unabhaengig (TWR, wie Solver).
    for goal in goals:
        if helpers._norm_text(goal.goal_type) not in _WEALTH_GOAL_TYPES:
            continue
        rank = _goal_rank(goal)
        scope = [0] * horizon
        for _sibling, sibling_rank, sibling_series in own:
            if sibling_rank <= rank:
                for i, value in enumerate(sibling_series):
                    scope[i] += value
        excluded = _excluded(rank)
        if not any(scope) and not excluded:
            continue
        plan[str(goal.id)] = {"scope": _index(scope, excluded), "due_columns": (), "own_total_rappen": 0}
    return scopes, plan, scope_excluded


def _goal_release_series(reserve_ledger, horizon_years: int) -> dict[str, list[int]]:
    """A-7: Reserve-Freigaben je Ziel-ID aus dem Ledger, wie
    ``priority_scope.goal_release_series_from_ledger`` (nur ``goal``-Ziele,
    Jahresindex im Horizont)."""
    by_goal: dict[str, list[int]] = {}
    for release in getattr(reserve_ledger, "releases", ()) or ():
        index = int(release.year_index)
        if str(release.destination_kind) == "goal" and 0 <= index < int(horizon_years):
            by_goal.setdefault(str(release.destination_id), [0] * int(horizon_years))[index] += int(release.amount_rappen)
    return by_goal


def _scope_pending_withheld(reserve_releases: list[int], scope_release: list[int], columns: int) -> list[int]:
    """A-10: je Spalte die Summe der noch ausstehenden Freigaben, die ein Scope
    NICHT erhaelt (Tranchen der Ziele ausserhalb des Scopes, A-7). Der Solver
    fuehrt diese Tranchen im Scope gar nicht (Start ``A - E``, Freigabe aus dem
    Cashflow entfernt); im Bericht standen sie bis zum Freigabejahr noch im
    Reservekonto des Scope-Pfads. Ohne entfallende Freigaben ueberall 0."""
    withheld = [int(total) - int(kept) for total, kept in zip(reserve_releases, scope_release)]
    return [sum(withheld[column:]) for column in range(int(columns))]


def _scope_year_step(
    state: list,
    year_growth: dict[str, float],
    cashflow_rappen: int,
    *,
    rebalance: tuple | None,
    tax: tuple | int | None = None,
    fee_rate: float = 0.0,
    carried_fee: int = 0,
    fee_out: list | None = None,
    fee_base_extra: int = 0,
) -> int:
    """Ein Jahr eines Scope-Pfads (K-01), Schritt fuer Schritt wie der
    Hauptpfad in ``_run_allocation_monte_carlo``: Wachstum je Bucket, Steuer
    (A-4, ``tax`` = (Steuervertrag, Jahresindex): Steuer am eigenen
    Pfadvermoegen; ``tax`` = Betrag: Gesamtvermoegens-Scope-Pfad traegt die
    Steuer seines Beratungs-Scope-Pfads, Rest ins Defizit; None/0: keine), Cashflow
    netto (Zufluss tilgt zuerst das Defizit), dann -- nur SOLL -- Rebalancing
    mit Transaktionskosten. ``state`` = [Bucketwerte, Defizit].
    ``rebalance`` = (Modus, Ziele, Minima, Maxima, Kosten-bps) oder None."""
    values = state[0]
    start_of_year_rappen = sum(max(0, int(v)) for v in values.values())
    for key, growth_factor in year_growth.items():
        values[key] = int(round(max(0, values[key]) * growth_factor))
    # R-00c: Mandatskosten wie im Hauptpfad (Satz) bzw. Betrag des
    # Beratungs-Scope-Pfads (Gesamtvermoegens-Scope).
    state[1] += _deduct_annual_fee(  # H-310c: ``fee_base_extra`` = Reservekonto (SOLL, Regel v2)
        values, start_of_year_rappen + int(fee_base_extra), fee_rate, None if fee_rate else [carried_fee], 0, fee_out,
    )
    tax_paid = 0
    if isinstance(tax, tuple):
        tax_paid = _deduct_path_wealth_tax(values, state[1], tax[0], tax[1])
    elif tax:
        state[1] += _deduct_amount_from_bucket_values(values, int(tax))
    state[1] += _apply_cashflow_to_bucket_values(values, int(cashflow_rappen), state[1])
    if rebalance is None:
        return tax_paid
    mode, targets, minimums, maximums, transaction_cost_bps = rebalance
    if mode not in ("bands", "calendar"):
        return tax_paid
    # H301-05 (#1145, Integration 2026-12-22b): dritte Bandstelle (nur #1082-Linie)
    # ebenfalls per Kreuzprodukt auf den Originalbetraegen, nicht auf gerundeten Gewichten.
    # Schluessel wie bisher die Gewichte (BUCKET_FIELDS), ohne zusaetzlichen Lazy-Import.
    fields = tuple(_weights_from_bucket_values(values))
    band_total = sum(max(0, int(values.get(key, 0))) for key in fields)
    breached = [key for key in fields if _bucket_outside_band(values, band_total, key, minimums, maximums)]
    if mode == "calendar" or breached:
        values, turnover = _rebalance_bucket_values_to_targets(values, targets)
        if transaction_cost_bps > 0 and turnover > 0:
            cost_rappen = int(round(turnover * transaction_cost_bps / 10000))
            total_after = max(1, sum(values.values()))
            for key in values:
                values[key] = max(0, int(round(values[key] * (1 - cost_rappen / total_after))))
        state[0] = values
    return tax_paid


def _deduct_path_wealth_tax(values: dict[str, int], deficit: int, tax, year_index: int) -> int:
    """A-4 (H-283 §3): Steuer eines Pfads nach dem Wachstum, vor dem Cashflow
    -- wie ``scenario_engine.simulate_wealth_paths`` (nur positives
    Pfadvermoegen, Satz am eigenen Pfadvermoegen, siehe
    ``wealth_cashflows.ReportWealthTaxContract``). Der Abzug wirkt
    multiplikativ auf jeden Bucket (wie ``grown * drag`` im Solver), die
    Zusammensetzung des Pfads bleibt erhalten. Gibt den abgezogenen Betrag
    zurueck."""
    gross = sum(values.values())
    wealth = gross - max(0, int(deficit or 0))
    if gross <= 0 or wealth <= 0:
        return 0
    amount = float(tax.annual_tax_rappen(year_index, values, wealth))
    if amount <= 0:
        return 0
    factor = 1.0 - amount / gross
    for key in values:
        values[key] = int(round(max(0, values[key]) * factor))
    return gross - sum(values.values())


def _deduct_amount_from_bucket_values(values: dict[str, int], amount: int) -> int:
    """A-4: Betrag anteilig von allen Buckets abziehen (Gesamtvermoegens-Pfad
    traegt die Steuer seines Beratungs-Pfads). Rueckgabe: nicht gedeckter
    Rest fuer das Defizit des Pfads."""
    amount = max(0, int(amount))
    gross = sum(values.values())
    if amount <= 0 or gross <= 0:
        return amount
    take = min(amount, gross)
    factor = 1.0 - take / gross
    for key in values:
        values[key] = int(round(max(0, values[key]) * factor))
    return amount - (gross - sum(values.values()))


def _deduct_annual_fee(
    values: dict[str, int],
    start_of_year_rappen: int,
    rate: float,
    carried=None,
    year_index: int = 0,
    paid_out: list[int] | None = None,
) -> int:
    """R-00c (H-307 Q2): jaehrliche Mandatskosten eines Pfads.

    ``rate`` > 0: Satz auf das Vermoegen zu Jahresbeginn (Jahresfaktor
    ``1 + r - c``, wie ``scenario_engine.simulate_wealth_paths``), nach dem
    Wachstum anteilig von allen Buckets abgezogen. Sonst traegt ein
    Gesamtvermoegens-Pfad den Betrag seines Beratungs-Pfads (``carried``,
    Regel der Steuer A-4): nur das beratene Vermoegen kostet. Rueckgabe: der
    nicht gedeckte Rest (Defizit des Pfads). Ohne Satz und ohne Betrag: 0."""
    if rate:
        fee = int(round(max(0, int(start_of_year_rappen)) * float(rate)))
        if paid_out is not None:
            paid_out.append(fee)
    elif carried is not None and year_index < len(carried):
        fee = int(carried[year_index])
    else:
        return 0
    return _deduct_amount_from_bucket_values(values, fee) if fee > 0 else 0


def _goal_scope_success(
    plan_entry: dict | None,
    scope_paths: list[list[list[int]]] | None,
    scope_reserve_balance: list[list[int]] | None = None,
    *,
    growth: list[list[float]] | None = None,
) -> dict | None:
    """Erfolg und Deckung eines Ausgabenziels auf seinem Scope-Pfad (K-01).

    S-02 (CIO 31.12./01.01.): ``growth`` = Marktfaktor je Spalte und Pfad;
    Reservierung und nicht ausgegebene Betraege des Bezahlt-Pfads rechnen mit
    ihm (``core.priority_cover``). Ohne: 0 % (G = 1).

    A-10: ``scope_reserve_balance`` = Reservekonto je Scope und Spalte, das im
    SOLL-Scope-Pfad als wirtschaftlicher Gesamtwert mitgefuehrt ist. Es gehoert
    anderen Quellen (quellengebundener Ledger: spaetere Abfluesse anderer
    Ziele, Cashflow-Fehlbetrag, dauerhafter Mindestbestand) und finanziert das
    Ziel nicht mit -- wie im Solver, der das Ziel auf ``A - E`` plus den
    freigegebenen Tranchen bewertet. Erfolg, puenktlich bezahlte Summe und
    Deckung lesen den Pfad deshalb ohne Reservekonto; erst dann ist ein
    negatives Vorzeichen wieder gleichbedeutend mit einem Defizit
    (``_paid_on_time_rappen``).

    ``success``: Anteil der Pfade, auf denen jede eigene Zahlung gedeckt ist
    (S-02, CIO 31.12.: Fehlbetrag 0; vorher ">= 0 an jeder Faelligkeit" --
    ein Pfad im Minus, dessen Defizit im Faelligkeitsjahr nicht wuchs, galt
    als verfehlt, obwohl die Rate bezahlt war).
    ``paid_on_time``: je Pfad der bei Faelligkeit bezahlte Betrag
    (``_paid_on_time_rappen``), 0 .. eigener Gesamtbetrag. Deckungsgrad und
    Fehlbetrag lesen diese Groesse -- fuer Zahlungsstroeme UND Einmalziele
    (Auflage Abnahme 15.12.: ein Einmalziel ist ein Strom mit einer Rate; der
    fruehere Scope-Wert plus eigene Zahlung wurde bei einem Defizit negativ).
    """
    if not plan_entry or scope_paths is None or not plan_entry["due_columns"]:
        return None
    columns = _scope_columns_ex_reserve(plan_entry["scope"], scope_paths, scope_reserve_balance)
    if isinstance(columns, np.ndarray):
        # mcq (H-375 F1) + zielwk2 Phase B: S-02 Bezahlt-Pfad (core.priority_cover)
        # vektorisiert auf der Pfadmatrix -- EINE Zielmessung: die Erfolgsmaske
        # je Pfad ist die Quelle von Erfolgs-Wkt., Plan-Solvenz und Nachbewertung.
        due = plan_entry["due_columns"]
        if due[-1] >= columns.shape[0]:
            return None
        samples = int(columns.shape[1])
        if samples <= 0:
            return None
        charges = _rank_charges_all_paths(plan_entry, scope_paths, scope_reserve_balance, growth, samples)
        unpaid_due = [charges[c] for c in due if c in charges]
        mask = ~np.any(np.vstack(unpaid_due) > 0, axis=0) if unpaid_due else np.ones(samples, dtype=bool)
        reached = int(mask.sum())
        paid = paid_on_time(plan_entry, columns, charges=charges)
        ordered = np.sort(paid.astype(np.float64))
        return {
            "success_rate_pct": _rate_pct(reached, samples),  # mcq4 (N4)
            "own_total_rappen": int(plan_entry["own_total_rappen"]),
            "paid_on_time_p25": _percentile_sorted(ordered, 0.25),
            "paid_on_time_p50": _percentile_sorted(ordered, 0.50),
            "paid_on_time_p25_se": quantile_standard_error(ordered, 0.25),
            "success_mask": mask,
        }
    due = plan_entry["due_columns"]
    samples = len(columns[due[-1]])
    if samples <= 0:
        return None
    own_total = int(plan_entry["own_total_rappen"])
    reached = 0
    paid: list[int] = []
    flags: list[bool] = []
    all_charges = _rank_charges_all_paths(plan_entry, scope_paths, scope_reserve_balance, growth, samples)
    for k in range(samples):
        charges = {c: int(v[k]) for c, v in all_charges.items()}
        # Erfolg <=> jede eigene Zahlung gedeckt (keine Gruppenanlastung an einer
        # eigenen Faelligkeit) <=> Fehlbetrag 0 auf dem Pfad (CIO 31.12.). Jeder
        # Rang tilgt zuerst ein fremdes Defizit (Bezahlt-Pfad, CIO 01.01.): ein
        # dauerhaft negativer Pfad ist auf keinem Rang «erreicht».
        flags.append(not any(charges.get(c) for c in due))
        reached += int(flags[-1])
        paid.append(_paid_on_time_rappen(plan_entry, columns, k, charges))
    mask = np.asarray(flags, dtype=bool)
    return {
        "success_rate_pct": _rate_pct(reached, samples),  # mcq4 (N4)
        "own_total_rappen": own_total,
        "paid_on_time_p25": _percentile(paid, 0.25),
        "paid_on_time_p50": _percentile(paid, 0.50),
        "paid_on_time_p25_se": quantile_standard_error(np.sort(np.asarray(paid, dtype=np.float64)), 0.25),
        "success_mask": mask,
    }


def _scope_columns_ex_reserve(scope: int, scope_paths, scope_reserve_balance):
    """A-10: Scope-Pfad ohne Reservekonto (je Spalte die Werte aller Pfade).
    Pfadmatrix (``PathColumns``, mcq): ``int64``-Matrix (Spalten, Pfade)."""
    columns = scope_paths[scope]
    balance = scope_reserve_balance[scope] if scope_reserve_balance else None
    if isinstance(columns, PathColumns):
        matrix = columns.matrix
        if balance and any(balance):
            matrix = matrix - np.asarray([int(balance[c]) for c in range(matrix.shape[0])], dtype=np.int64)[:, None]
        return matrix
    if balance and any(balance):
        columns = [[value - int(balance[c]) for value in column] for c, column in enumerate(columns)]
    return columns


def _rank_charges_all_paths(plan_entry: dict, scope_paths, scope_reserve_balance, growth, samples: int) -> dict:
    """S-02 (CIO 31.12./01.01.): unbezahlter Betrag der Ranggruppe je
    Faelligkeit auf allen Pfaden (Spalte -> Rappen je Pfad) -- Bezahlt-Pfad
    des Rangs r (``core.priority_cover``, dieselbe Funktion wie im Solver).
    Die hoeheren Raenge werden aufsteigend je auf ihrem eigenen Scope gerechnet
    und gehen mit ihrem unbezahlten Teil ein."""
    import numpy as np

    def _matrix(scope: int):
        return np.asarray(_scope_columns_ex_reserve(scope, scope_paths, scope_reserve_balance), dtype=np.float64)

    grown = None
    if isinstance(growth, np.ndarray):
        # Kern (mcq): Marktfaktor je Spalte und Pfad, Zeile 0 = 1
        grown = growth[:, :samples]
    elif growth is not None and len(growth) > 1 and all(len(growth[c]) >= samples for c in range(1, len(growth))):
        grown = np.asarray([[1.0] * samples] + [list(growth[c])[:samples] for c in range(1, len(growth))],
                           dtype=np.float64)

    def _charges(scope: int, group: dict, higher: dict, unpaid: dict) -> dict:
        le = _matrix(scope)
        last = max([max(group)] + [c for c in higher if c > min(group)])
        if last >= le.shape[0]:
            raise ValueError("Scope-Pfad endet vor der letzten reservierten Faelligkeit")
        return rank_group_charges(
            le, group, higher, unpaid, growth=grown,
            maximum=np.maximum, minimum=np.minimum, where=np.where,
        )

    group = plan_entry.get("group_due_by_column")
    if group is None:  # Alt-Plan ohne Gruppenreihe: nur eigene Faelligkeiten
        group = {c: int(plan_entry["rank_by_column"].get(c) or v) for c, v in plan_entry["own_by_column"].items()}
    unpaid: dict = {}
    for scope, higher_group, above in plan_entry.get("higher_groups") or ():
        for column, value in _charges(scope, higher_group, above, unpaid).items():
            unpaid[column] = unpaid[column] + value if column in unpaid else value
    raw = _charges(plan_entry["scope"], group, plan_entry.get("higher_due_by_column") or {}, unpaid)
    # Rappen: eine mit Wachstum gerechnete Kuerzung kaufmaennisch gerundet,
    # nie ueber die Gruppenfaelligkeit.
    return {c: np.clip(np.floor(np.asarray(v, dtype=np.float64) + 0.5), 0, int(group[c])).astype(np.int64)
            for c, v in raw.items()}


def _scope_goal_value_percentiles(goal, goal_scope: dict | None, column: int) -> tuple | None:
    """P10/P25/P50/P90 des Vermoegens, das einem Ausgabenziel in ``column``
    bereitsteht (A-8-Regel, siehe ``DeterministicGoalScopeProjection.value``)."""
    entry = (goal_scope or {}).get("plan", {}).get(str(goal.id))
    paths = (goal_scope or {}).get("paths")
    if not entry or not entry.get("due_columns") or paths is None:
        return None
    columns = _scope_columns_ex_reserve(entry["scope"], paths, (goal_scope or {}).get("reserve_balance"))
    if not 0 <= int(column) < len(columns) or not len(columns[int(column)]):
        return None
    own = sum(int(v) for c, v in (entry.get("own_by_column") or {}).items() if c <= int(column))
    values = [int(value) + own for value in columns[int(column)]]
    return tuple(_percentile(values, q) for q in (0.10, 0.25, 0.50, 0.90))


def _rank_member_key(goal_id) -> tuple:
    """Stabiler Sortierschluessel eines Ziels in seiner Ranggruppe (S-02):
    unabhaengig von der Eingabereihenfolge; numerische IDs numerisch."""
    text = str(goal_id)
    try:
        return (0, int(text), text)
    except (TypeError, ValueError):
        return (1, 0, text)


def _allocate_rank_unpaid_rappen(unpaid_rappen: int, members) -> dict:
    """S-02 (Codex H-284/H-287): unbezahlten Betrag einer Ranggruppe EINMAL
    ganzzahlig auf die gleichrangigen Faelligkeiten verteilen.

    ``members``: (Schluessel, faelliger Betrag) je Ziel der Gruppe. Verteilt
    wird proportional zum faelligen Betrag (abgerundet); die Restrappen gehen
    einzeln an die groessten Bruchteile, bei Gleichstand an den hoeheren
    Schluessel (das spaeter erfasste Ziel traegt den Restrappen). Invarianten:
    Summe der Anteile = min(unbezahlt, Gruppenfaelligkeit); 0 <= Anteil <=
    eigene Faelligkeit; Ergebnis unabhaengig von der Reihenfolge von
    ``members``. Die fruehere Einzelrechnung ``unbezahlt * eigen // Gruppe``
    rundete bei 2 x 1 Rp und 1 Rp Fehlbetrag beide Anteile auf 0 ab und
    meldete 2 Rp bezahlt bei 1 Rp verfuegbar."""
    ordered = sorted((key, int(due)) for key, due in members)
    group_due = sum(due for _key, due in ordered)
    unpaid = max(0, min(int(unpaid_rappen), group_due))
    if unpaid <= 0 or group_due <= 0:
        return {key: 0 for key, _due in ordered}
    shares = {key: unpaid * due // group_due for key, due in ordered}
    rest = unpaid - sum(shares.values())
    # Groesster Bruchteil zuerst; Gleichstand: hoeherer Schluessel zuerst.
    by_remainder = sorted(ordered, key=lambda item: item[0], reverse=True)
    by_remainder.sort(key=lambda item: unpaid * item[1] % group_due, reverse=True)
    for key, _due in by_remainder[:rest]:
        shares[key] += 1
    return shares


def _paid_on_time_rappen(plan_entry: dict, columns: list[list[int]], k: int, charges: dict | None = None) -> int:
    """C-H283-K01-01 (Codex) / S-02 (CIO 31.12.): bei Faelligkeit bezahlter
    Betrag eines Ziels auf Pfad ``k``.

    Unbezahlt ist je eigener Faelligkeit der Anteil am unbezahlten
    Gruppenbetrag (``core.priority_cover.rank_group_charges``: was der
    Bezahlt-Pfad des Rangs an der Faelligkeit nicht hergibt). Er wird EINMAL je
    Ranggruppe, Faelligkeit und Pfad ganzzahlig auf die gleichrangigen
    Faelligkeiten verteilt (S-02 Codex H-284/H-287,
    ``_allocate_rank_unpaid_rappen``): die Summe der Einzelzahlungen ist der
    tatsaechlich bezahlte Gruppenbetrag. Ergebnis 0 .. eigener Gesamtbetrag."""
    if charges is None:
        if plan_entry.get("higher_groups"):
            raise ValueError("Rang mit hoeher priorisierten Zielen braucht die Gruppenanlastung (charges)")
        group = plan_entry.get("group_due_by_column")
        if group is None:  # Alt-Plan ohne Gruppenreihe: nur eigene Faelligkeiten
            group = {c: int(plan_entry["rank_by_column"].get(c) or v) for c, v in plan_entry["own_by_column"].items()}
        charges = rank_group_charges([int(column[k]) for column in columns], group)  # ganzzahlig exakt
    paid = 0
    own_key = plan_entry.get("member_key")
    members_by_column = plan_entry.get("rank_members_by_column") or {}
    for column, own_due in plan_entry["own_by_column"].items():
        own_due = int(own_due)
        group_unpaid = int(charges.get(column) or 0)
        if group_unpaid <= 0:
            paid += own_due
            continue
        members = members_by_column.get(column)
        if members is None:
            rank_due = max(own_due, int(plan_entry["rank_by_column"].get(column) or own_due))
            if rank_due != own_due:
                # Fail-closed: ohne Gruppenmitglieder ist der Restrappen nicht
                # eindeutig zuteilbar (keine stille Einzelabrundung mehr).
                raise ValueError("rank_members_by_column fehlt fuer eine geteilte Ranggruppe")
            members = ((own_key, own_due),)
        own_unpaid = _allocate_rank_unpaid_rappen(group_unpaid, members)[own_key]
        paid += own_due - own_unpaid
    return paid


def _recurring_outflow_total_rappen(
    goal: Goal, start_year: int, horizon_years: int,
    inflation_series_bps: list[int] | None = None,
) -> int:
    """In-Horizon-Gesamtbetrag eines wiederkehrenden Ziels, occurrence-exakt.

    Ersetzt ``annualisierter Betrag x Dauer in Jahren``. Die beiden alten
    Helfer ``_full_goal_duration_years`` und der wiederkehrende Zweig von
    ``_goal_duration_years`` sind damit ersatzlos entfallen (ADR-2c).
    """
    return sum(_shared_recurring_series(goal, start_year, horizon_years, inflation_series_bps))


def _recurring_outflow_full_total_rappen(
    goal: Goal, start_year: int, horizon_years: int
) -> int:
    """Gesamtbetrag OHNE Horizont-Begrenzung, fuer die Abschneide-Offenlegung.

    Bei laufenden Zielen (``is_ongoing`` ohne Enddatum) ist der Strom
    unbegrenzt; dort gibt es nichts abzuschneiden, was sich als Anteil
    ausweisen liesse, und die Funktion liefert den In-Horizon-Betrag.
    """
    # Lazy Import (Zirkular-Import-Haertung, siehe Modul-Docstring).
    from services.portfolio_engine import _parse_iso_date

    target_date = _parse_iso_date(goal.target_date)
    if target_date is None:
        return _recurring_outflow_total_rappen(goal, start_year, horizon_years)
    full_years = max(
        int(horizon_years), int(target_date.year) - int(start_year) + 1
    )
    return sum(_shared_recurring_series(goal, start_year, full_years))


def _goal_duration_years(goal: Goal, start_year: int, horizon_years: int) -> int:
    """Dauer in Jahren -- nur noch fuer NICHT-wiederkehrende Zieltypen.

    GOAL-RECURRENCE-SCHEDULE-001 / ADR-2: fuer wiederkehrende Ziele gibt es
    keine Jahres-Dauer mehr, weil zwei "Jahre" unter Occurrence-Semantik
    verschieden viel Geld sind; dort tritt
    ``_recurring_outflow_total_rappen`` an ihre Stelle.
    """
    # Lazy Import (Zirkular-Import-Haertung, siehe Modul-Docstring).
    from services.portfolio_engine import _parse_iso_date

    if _is_recurring_outflow_goal(goal):
        raise AssertionError(
            "_goal_duration_years ist fuer wiederkehrende Ziele nicht mehr "
            "zulaessig -- _recurring_outflow_total_rappen benutzen (ADR-2c)."
        )

    start_date = _parse_iso_date(goal.start_date)
    target_date = _parse_iso_date(goal.target_date)
    if start_date and target_date and target_date >= start_date:
        sim_end_year = int(start_year) + int(horizon_years)
        overlap_start = max(start_date.year, int(start_year))
        overlap_end = min(target_date.year, sim_end_year)
        return max(0, overlap_end - overlap_start + 1)
    if int(goal.is_ongoing or 0):
        anchor = max(start_year, start_date.year if start_date else start_year)
        return max(1, horizon_years - (anchor - start_year))
    return 1


def goal_path_measures(
    goals: list[Goal],
    *,
    path_values_by_year: list[list[int]],
    total_path_values_by_year: list[list[int]] | None,
    annualized_return_samples_bps: list[int],
    inflation_series_bps: list[int],
    advisory_wealth_rappen: int,
    total_wealth_rappen: int,
    start_year: int,
    horizon_years: int,
    policy: OptimizerPolicy,
    goal_scope: dict | None = None,
    mask_sink: dict | None = None,
) -> list[dict]:
    """mcq2 (A1, #1207-Schnittstelle): die EINE Zielmessung des MC-Kerns.

    Eingang: Pfadmatrix je Jahr (``path_values_by_year[jahr][pfad]``, dazu
    Gesamtvermoegens- und Scope-Pfade in ``goal_scope``) und die Ziele.
    Ausgang je Ziel (Reihenfolge der Ziele): Erfolg (``success_paths`` /
    ``sample_paths``, ``success_rate_pct``), Fehlbetrag P25
    (``pessimistic_shortfall_rappen`` + ``shortfall_p25_display_step_rappen``)
    und Median (``median_achievement_pct``, ``projected_value_p50_rappen``);
    ``mask_sink`` erhaelt je Ziel die Erfolgsmaske (numpy, je Pfad) fuer die
    Plan-Solvenz. Die Messung je Ziel ist ueber die Pfade vektorisiert.
    Nachbewertung, Ampel, Plan-Solvenz, Faecher-Pillen, Bericht und PDF lesen
    nur diese Ausgabe. Der CRN-Seed haengt nicht von Zielen oder Allokation ab
    (MC_SEED_SCHEME v3: Horizont, Pfadzahl, Anlageklassen)."""
    return [
        _monte_carlo_goal_summary(
            goal, path_values_by_year=path_values_by_year, total_path_values_by_year=total_path_values_by_year,
            annualized_return_samples_bps=annualized_return_samples_bps, inflation_series_bps=inflation_series_bps,
            advisory_wealth_rappen=advisory_wealth_rappen, total_wealth_rappen=total_wealth_rappen,
            start_year=start_year, horizon_years=horizon_years, policy=policy, goal_scope=goal_scope,
            mask_sink=mask_sink)
        for goal in goals
    ]


def _monte_carlo_goal_summary(
    goal: Goal,
    *,
    path_values_by_year: list[list[int]],
    total_path_values_by_year: list[list[int]] | None = None,
    annualized_return_samples_bps: list[int],
    inflation_series_bps: list[int],
    advisory_wealth_rappen: int,
    total_wealth_rappen: int,
    start_year: int,
    horizon_years: int,
    policy: OptimizerPolicy,
    goal_scope: dict | None = None,
    mask_sink: dict | None = None,
) -> dict:
    helpers = _goal_metric_helpers()
    _annualize_goal_amount = helpers._annualize_goal_amount
    _compute_goal_score = helpers._compute_goal_score
    _external_assets_inflation_value = helpers._external_assets_inflation_value
    _goal_hardness_key = helpers._goal_hardness_key
    _goal_pension_state_funded = helpers._goal_pension_state_funded
    _goal_probability_factor = helpers._goal_probability_factor
    _goal_reserve_for_goal = helpers._goal_reserve_for_goal
    _goal_target_wealth_rappen = helpers._goal_target_wealth_rappen
    _goal_uses_total_scope = helpers._goal_uses_total_scope
    _norm_text = helpers._norm_text
    _real_expense_value_rappen = helpers._real_expense_value_rappen

    index = _year_index_for_goal(goal, start_year, horizon_years)
    # H301-02: Faelligkeit VOR der Messung gegen das Pfadende pruefen. Den Pfad
    # verlaengert der Horizontbauer (_simulation_horizon_derivation); ist er
    # trotzdem zu kurz, ist das Ziel nicht bewertet -- keine Spalte am
    # Pfadende als Ersatz (vorher 100 %/Score 100/Fehlbetrag 0).
    if not _is_recurring_outflow_goal(goal) and due_after_path_end(
        goal.goal_type, goal.target_date, goal.horizon_years, start_year, horizon_years,
    ):
        return not_evaluated_summary(goal.id, goal.label, index, start_year, horizon_years)
    # Advisory goals use the advised portfolio paths. Total-wealth goals can
    # additionally consume the exact total paths (direct property, liabilities
    # and pledged assets included) built by this same Monte-Carlo run.
    scaled_values = list(path_values_by_year[index])
    p10 = _percentile(scaled_values, 0.10)
    p25 = _percentile(scaled_values, 0.25)
    p50 = _percentile(scaled_values, 0.50)
    p90 = _percentile(scaled_values, 0.90)
    goal_type = _norm_text(goal.goal_type)
    hardness_key = _goal_hardness_key(goal)
    evaluation_note = None
    target = 0
    # K-01: Erfolg/Deckung eines Ausgabenziels auf seinem Scope-Pfad (mit den
    # Abfluessen aller Ziele bis und mit eigenem Rang). Fehlt der Scope (direkte
    # Alt-Aufrufer ohne Plan), gilt die bisherige Rechnung.
    scope_result = _goal_scope_success(
        (goal_scope or {}).get("plan", {}).get(str(goal.id)),
        (goal_scope or {}).get("paths"),
        (goal_scope or {}).get("reserve_balance"),
        growth=(goal_scope or {}).get("growth"),
    )
    shortfall_p25 = None
    # 2026-07-24 (goals-1, Formel-Audit): siehe Kommentar an der Verzweigung
    # unten -- ein Flag statt der Bedingung zweimal zu wiederholen, weil sie
    # auch den pessimistic_shortfall_rappen-Block betrifft.
    # PENSION-AHV-001 (Phase 0, 2026-09): _goal_pension_state_funded() liefert
    # jetzt immer False (siehe services/portfolio_engine_reserve.py), also ist
    # dieses Flag aktuell immer False und der elif-Zweig unten unerreichbar.
    # Bewusst NICHT entfernt: er bleibt der vorgesehene Re-Entry-Punkt fuer
    # eine kuenftige Phase-1-Benefit-Reconciliation (echter AHV/BVG-Betrag).
    pension_state_funded_goal = (
        goal_type in ("Einmalige_Ausgabe", "Wiederkehrende_Ausgabe", "Pensionsausgabe")
        and _goal_pension_state_funded(goal)
    )

    # B5: Score = alpha * success_rate_pct + (1-alpha) * funded_ratio_pct
    # Pro Goal-Typ: success_rate_pct (binaer/MC) und funded_ratio_pct als
    # einheitliche Inputs in _compute_goal_score.
    if goal_type == "Renditeziel":
        target = int(goal.target_return_bps or 0)
        success_rate_pct = _rate_pct(sum(1 for sample in annualized_return_samples_bps if sample >= target), len(annualized_return_samples_bps))
        median_return = _percentile(annualized_return_samples_bps, 0.50) if annualized_return_samples_bps else 0
        funded_ratio_p50 = 0.0 if target <= 0 else round(max(0.0, min(2.0, median_return / target)), 4)
        funded_ratio_pct = 100 if target <= 0 else max(0, min(200, int(round(median_return / target * 100))))
        score = _compute_goal_score(
            success_rate_pct=success_rate_pct,
            funded_ratio_pct=funded_ratio_pct,
            hardness_key=hardness_key,
        )
    elif pension_state_funded_goal:
        # 2026-07-24 (goals-1, Formel-Audit): AHV/Renten-Goals sind staatlich
        # gedeckt -- der deterministische Pfad (_goal_reserve_for_goal,
        # Sprint B3) behandelt sie deshalb als voll erfuellt (keine
        # Portfolio-Finanzierung noetig), UNABHAENGIG von den Jahren bis
        # Zieleintritt. Der MC-Pfad rief _goal_pension_state_funded nie ab
        # und bewertete dasselbe Goal wie ein normales, voll aus dem
        # simulierten Portfolio zu finanzierendes Ausgabenziel -- Folge: der
        # MC-Bericht zeigte einen unabhaengig (und meist niedrigeren)
        # berechneten Score als der deterministische Bericht fuer dasselbe
        # Ziel. Fix: identische Formel wie _goal_reserve_for_goal (target *
        # Wahrscheinlichkeitsfaktor), damit beide Berichte konsistent sind.
        base_target = max(1, int(
            _annualize_goal_amount(goal)
            if goal_type in ("Wiederkehrende_Ausgabe", "Pensionsausgabe")
            else int(goal.target_amount_rappen or 0)
        ))
        target = base_target
        available = _goal_reserve_for_goal(goal, inflation_series_bps)
        success_rate_pct = 100 if available >= base_target else 0
        funded_ratio_p50 = round(available / base_target, 4)
        funded_ratio_pct = max(0, min(200, int(round(funded_ratio_p50 * 100))))
        score = _compute_goal_score(
            success_rate_pct=success_rate_pct,
            funded_ratio_pct=funded_ratio_pct,
            hardness_key=hardness_key,
        )
    elif goal_type in ("Einmalige_Ausgabe", "Wiederkehrende_Ausgabe", "Pensionsausgabe"):
        # GOAL-REAL-SPENDING-INFLATION-PARITY-001: reale Ziele in Nominalwerten
        # des Faelligkeitsjahres, wie im Solver (Pfadwerte sind nominal).
        target = _real_expense_value_rappen(goal, _annualize_goal_amount(goal), inflation_series_bps)
        # 2026-07-24 (Formel-Audit, Folgefund zu goals-1): bedingte Goals
        # (probability_pct < 100, Sprint B6) wurden im deterministischen Pfad
        # ueber _goal_reserve_for_goal() bereits mit dem Wahrscheinlichkeits-
        # faktor gewichtet -- der MC-Pfad wendete ihn fuer Ausgabenziele nie
        # an (nur fuer Renditeziel, Zeile ~3082). Ein 50%-wahrscheinliches
        # Ausgabenziel wurde im MC-Bericht wie ein sicheres (100%) behandelt.
        # Fix: denselben Faktor auf das Ziel anwenden -- ein bedingtes Ziel
        # braucht proportional weniger Deckung, konsistent zur Reserve-Logik.
        target = target * _goal_probability_factor(goal)
        if goal_type in ("Wiederkehrende_Ausgabe", "Pensionsausgabe"):
            # GOAL-RECURRENCE-SCHEDULE-001 / ADR-2: der zu finanzierende
            # Betrag ist die Summe der tatsaechlichen Faelligkeiten im
            # Horizont, nicht annualisierter Betrag x Jahres-Labels.
            # ``target`` traegt an dieser Stelle schon den
            # Wahrscheinlichkeitsfaktor (siehe oben), deshalb wird er hier
            # auf die occurrence-exakte Summe angewandt statt auf das
            # Produkt mit einer Jahreszahl.
            in_horizon_total = _recurring_outflow_total_rappen(
                goal, start_year, horizon_years,
                inflation_series_bps if str(getattr(goal, "value_mode", "") or "").strip().lower() == "real" else None,
            )
            if in_horizon_total <= 0:
                # H301-02: keine Faelligkeit im Pfad -> nicht bewertet (vorher 0 % als Ersatz).
                return not_evaluated_summary(goal.id, goal.label, index, start_year, horizon_years)
            else:
                # KEINE zweite Gewichtung: in_horizon_total kommt aus dem
                # gemeinsamen Enumerator und traegt probability_pct bereits
                # pro Bucket gerundet. Vorher wurde der Faktor hier erneut
                # auf die Summe angewandt und mit int() abgeschnitten --
                # daher die Divergenz 100 vs. 101 Rappen zum Solver.
                target = max(1, in_horizon_total)
                if scope_result is not None:
                    # K-01: frueher Endvermoegen OHNE Entnahmen gegen die
                    # Ratensumme -- jetzt jede Rate auf dem Pfad mit Abfluessen.
                    # C-H283-K01-01: Deckungsgrad eines Zahlungsstroms = bei
                    # Faelligkeit bezahlter Betrag / faelliger Betrag (0..100 %);
                    # ein spaeter Zufluss heilt keine verpasste Rate.
                    success_rate_pct = scope_result["success_rate_pct"]
                    funded_ratio_p50 = round(min(1.0, scope_result["paid_on_time_p50"] / target), 4)
                    shortfall_p25 = scope_result["paid_on_time_p25"]
                else:
                    success_rate_pct = _rate_pct(sum(1 for value in scaled_values if value >= target), len(scaled_values))
                    funded_ratio_p50 = round(max(0.0, p50 / target), 4)
                funded_ratio_pct = max(0, min(200, int(round(funded_ratio_p50 * 100))))
                score = _compute_goal_score(
                    success_rate_pct=success_rate_pct,
                    funded_ratio_pct=funded_ratio_pct,
                    hardness_key=hardness_key,
                )
                # Abschneide-Offenlegung als Betrags-Anteil, nicht als
                # Jahreszahl: unter Occurrence-Semantik sind zwei "Jahre"
                # verschieden viel Geld, wenn eines ein Teiljahr ist.
                full_total = _recurring_outflow_full_total_rappen(
                    goal, start_year, horizon_years
                )
                if full_total > in_horizon_total:
                    share = 100.0 * in_horizon_total / full_total
                    evaluation_note = (
                        f"Bewertet werden {share:.0f} % des Zahlungsstroms "
                        f"(Simulationshorizont: {horizon_years} Jahre)."
                    )
        else:
            target = max(1, int(target))
            if scope_result is not None:
                # K-01: Einmalziel nach den Abfluessen hoeher priorisierter Ziele.
                # Auflage Abnahme 15.12.: Deckungsgrad wie beim Zahlungsstrom
                # = bei Faelligkeit bezahlt / faellig (0..100 %). Vorher
                # Scope-Wert plus eigene Zahlung: bei einem Defizit aus
                # anderen Abfluessen negativ (-2.67) und der Fehlbetrag
                # groesser als das Ziel (1.1 Mio. bei 300'000).
                success_rate_pct = scope_result["success_rate_pct"]
                funded_ratio_p50 = round(min(1.0, scope_result["paid_on_time_p50"] / target), 4)
                shortfall_p25 = scope_result["paid_on_time_p25"]
            else:
                success_rate_pct = _rate_pct(sum(1 for value in scaled_values if value >= target), len(scaled_values))
                funded_ratio_p50 = round(max(0.0, p50 / target), 4)
            funded_ratio_pct = max(0, min(200, int(round(funded_ratio_p50 * 100))))
            score = _compute_goal_score(
                success_rate_pct=success_rate_pct,
                funded_ratio_pct=funded_ratio_pct,
                hardness_key=hardness_key,
            )
    elif goal_type in _WEALTH_GOAL_TYPES:
        # A-6: Vermoegensziel nach den Abfluessen hoeher (und gleich)
        # priorisierter Ausgabenziele -- Scope-Pfad statt Hauptpfad, auch fuer
        # den Gesamtvermoegens-Pfad. Fehlt ein Scope, gilt der Hauptpfad.
        wealth_scope = (goal_scope or {}).get("plan", {}).get(str(goal.id))
        if wealth_scope is not None:
            scaled_values = list(goal_scope["paths"][wealth_scope["scope"]][index])
            p10, p25, p50, p90 = (_percentile(scaled_values, q) for q in (0.10, 0.25, 0.50, 0.90))
            if total_path_values_by_year is not None and goal_scope.get("total_paths"):
                total_path_values_by_year = goal_scope["total_paths"][wealth_scope["scope"]]
        probability_factor = _goal_probability_factor(goal)
        target = int(round(
            _goal_target_wealth_rappen(goal, index, inflation_series_bps)
            * probability_factor
        ))
        # Total-scope goals use the exact pathwise external foundation instead
        # of reconstructing it as a CPI-grown scalar.  Expected-funding
        # semantics for contingent goals remain unchanged:
        #   advisory + p * (total - advisory) >= p * target.
        # At p=100% this is exactly the visible total-wealth path.
        if _goal_uses_total_scope(goal):
            exact_total_values = None
            if total_path_values_by_year is not None:
                if index >= len(total_path_values_by_year):
                    raise ValueError(
                        "Total-wealth goal path does not cover the goal horizon"
                    )
                exact_total_values = list(total_path_values_by_year[index])
                if len(exact_total_values) != len(scaled_values):
                    raise ValueError(
                        "Advisory and total goal paths must contain identical samples"
                    )
            if exact_total_values is not None:
                scaled_values = [
                    int(round(
                        advisory_value
                        + probability_factor * (total_value - advisory_value)
                    ))
                    for advisory_value, total_value in zip(
                        scaled_values, exact_total_values, strict=True
                    )
                ]
            else:
                # Backwards compatibility for direct low-level callers that do
                # not yet provide total paths. Production passes the exact path.
                external_projected = _external_assets_inflation_value(
                    max(
                        0,
                        int(total_wealth_rappen or 0)
                        - int(advisory_wealth_rappen or 0),
                    ),
                    index,
                    inflation_series_bps,
                )
                scaled_values = [
                    int(round(value + external_projected * probability_factor))
                    for value in scaled_values
                ]
            p10 = _percentile(scaled_values, 0.10)
            p25 = _percentile(scaled_values, 0.25)
            p50 = _percentile(scaled_values, 0.50)
            p90 = _percentile(scaled_values, 0.90)
        if target <= 0:
            success_rate_pct = 100
            funded_ratio_p50 = 2.0
            funded_ratio_pct = 200
        else:
            success_rate_pct = _rate_pct(sum(1 for value in scaled_values if value >= target), len(scaled_values))
            funded_ratio_p50 = round(p50 / target, 4)
            funded_ratio_pct = max(0, min(200, int(round(funded_ratio_p50 * 100))))
        score = _compute_goal_score(
            success_rate_pct=success_rate_pct,
            funded_ratio_pct=funded_ratio_pct,
            hardness_key=hardness_key,
        )
    elif goal_type == "Maximierung":
        target = max(1, advisory_wealth_rappen)
        success_rate_pct = 100
        funded_ratio_p50 = round(p50 / target, 4)
        score = 100
    else:
        target = max(1, advisory_wealth_rappen)
        success_rate_pct = 100
        funded_ratio_p50 = round(p50 / target, 4)
        score = max(0, min(100, int(round((_percentile(annualized_return_samples_bps, 0.50) / 100))))) if annualized_return_samples_bps else 50

    # PAR-3/PAR-6: Methodik-konforme Anzeige. Die Zielerreichung ist
    # effektiv/gewuenscht im Median, auf 100 % gedeckelt. Der pessimistische
    # CHF-Fehlbetrag basiert auf dem schlechtesten Quartil (P25-Pfad) —
    # so wie in der Beratungs-Methodik fuer Nicht-Cashflow-Ziele das
    # schlechteste Quartil ausgewiesen wird. Beim Renditeziel wird die
    # Rendite in ein implizites Endvermoegen umgerechnet, damit die Differenz
    # ebenfalls als CHF-Betrag ausweisbar ist.
    if pension_state_funded_goal:
        # 2026-07-24 (goals-1): der "pessimistische" Fehlbetrag darf hier
        # NICHT vom simulierten Portfolio-P25 abhaengen -- die Deckung kommt
        # von der staatlichen Saeule, nicht vom Portfolio. Fehlbetrag =
        # Ziel minus das, was _goal_reserve_for_goal als gedeckt ausweist
        # (0, ausser das Ziel ist bedingt/wahrscheinlichkeitsgewichtet).
        median_achievement_pct = max(0, min(100, int(round(funded_ratio_p50 * 100))))
        pessimistic_shortfall_rappen = max(0, int(target) - int(round(target * funded_ratio_p50)))
    elif goal_type == "Renditeziel":
        if target <= 0:
            median_achievement_pct = 100
            pessimistic_shortfall_rappen = 0
        else:
            median_achievement_pct = max(0, min(100, int(round(funded_ratio_p50 * 100))))
            pessimistic_return_bps = (
                _percentile(annualized_return_samples_bps, 0.25)
                if annualized_return_samples_bps
                else -10000
            )
            desired_growth = max(0.0, 1.0 + target / 10000.0) ** index
            pessimistic_growth = max(0.0, 1.0 + pessimistic_return_bps / 10000.0) ** index
            desired_value = int(round(max(0, advisory_wealth_rappen) * desired_growth))
            pessimistic_value = int(round(max(0, advisory_wealth_rappen) * pessimistic_growth))
            pessimistic_shortfall_rappen = max(0, desired_value - pessimistic_value)
    elif goal_type == "Maximierung":
        median_achievement_pct = 100
        pessimistic_shortfall_rappen = 0
    else:
        median_achievement_pct = max(0, min(100, int(round(funded_ratio_p50 * 100))))
        pessimistic_shortfall_rappen = max(0, int(target) - int(p25 if shortfall_p25 is None else shortfall_p25))
        if goal_type in ("Einmalige_Ausgabe", "Wiederkehrende_Ausgabe", "Pensionsausgabe"):
            # Ein Ausgabenziel kann hoechstens um den faelligen Betrag verfehlt werden.
            pessimistic_shortfall_rappen = min(max(0, int(target)), pessimistic_shortfall_rappen)

    # A-7 Auflage (Codex H-287, #1050): ein Ausgabenziel mit Bezug
    # "Gesamtvermoegen" wird -- wie im Solver -- auf dem Beratungsvermoegen
    # bewertet; externes Vermoegen deckt keine Ausgabe des Beratungsportfolios.
    # Die Zeile sagt das ausdruecklich, statt den gewaehlten Bezug still zu
    # uebergehen. Zahlen unveraendert.
    basis_note = expense_goal_advisory_basis_note(goal)
    if basis_note:
        evaluation_note = " ".join(part for part in (evaluation_note, basis_note) if part)
    if scope_result is not None:
        # Offen-P2-2 (CIO 31.12.): «Medianvermoegen» eines Ausgabenziels = Pfad
        # NACH den Abfluessen der vorrangigen Ziele wie A-8 deterministisch
        # (``DeterministicGoalScopeProjection.value``): eigener Scope-Pfad ohne
        # Reservekonto plus die eigenen bis zur Messspalte gebuchten Abfluesse.
        # Vorher: Pfad OHNE jede Zielzahlung (bis 1 Mio. hoeher als A-8).
        p10, p25, p50, p90 = _scope_goal_value_percentiles(goal, goal_scope, index) or (p10, p25, p50, p90)
    success_mask, shortfall_se = _summary_success_mask_and_shortfall_se(
        goal_type=goal_type, pension_state_funded=pension_state_funded_goal, success_rate_pct=success_rate_pct,
        scope_result=scope_result,
        target=target, scaled_values=scaled_values, returns_bps=annualized_return_samples_bps,
        years=index, advisory_wealth_rappen=advisory_wealth_rappen)
    if mask_sink is not None:  # mcq2: Maske fuer die Plan-Solvenz (nicht in der Payload)
        mask_sink[str(goal.id)] = success_mask
    return {
        "goal_id": goal.id,
        "label": goal.label,
        "years": index,
        "success_rate_pct": success_rate_pct,
        # mcq2 (A1): Zaehler und Nenner der Erfolgs-Wkt. (Wilson, Nachbewertung,
        # services.goal_success_status.reevaluate_achievability); die Maske selbst bleibt ausserhalb der Payload.
        "success_paths": int(success_mask.sum()),
        "sample_paths": int(success_mask.size),
        # mcq2 (P25): Rundungsstufe des Fehlbetrags >= 2 SE (Ordnungsstatistik).
        "shortfall_p25_display_step_rappen": (
            display_step_rappen(shortfall_se) if shortfall_se is not None and pessimistic_shortfall_rappen > 0 else None),
        "funded_ratio_p50": funded_ratio_p50,
        "median_achievement_pct": median_achievement_pct,
        "pessimistic_shortfall_rappen": pessimistic_shortfall_rappen,
        # H-310c (7.1): Bezugsgroesse des Fehlbetrags (Zielbetrag bzw. Summe aller Zahlungen, nominal).
        "shortfall_reference_rappen": None if goal_type in ("Renditeziel", "Maximierung") else int(target),
        "projected_value_p10_rappen": p10,
        "projected_value_p25_rappen": p25,
        "projected_value_p50_rappen": p50,
        "projected_value_p90_rappen": p90,
        "score": max(0, min(100, score)),
        "evaluation_note": evaluation_note,
        "evaluation_status": GOAL_EVALUATED,
        "not_evaluated_reason": None,
    }


def _plan_solvency_from_masks(goals, summaries, masks_by_goal: dict, plan_entries: dict | None = None,
                              scope_paths=None, scope_reserve_balance=None, plan_index: int | None = None,
                              total_scope_paths=None, growth=None, measure: dict | None = None) -> dict | None:
    """mcq2 (A1): Plan-Solvenz = Anteil der Pfade, in denen ALLE bewerteten Ziele
    (ohne Maximierung) gemeinsam finanziert sind -- wie die Plan-Zeile des
    Optimierers: Ausgabenziele mit DERSELBEN Zielmessung (``_goal_scope_success``,
    #1207 aendert nur sie) auf dem Plan-Pfad mit den Abfluessen aller Ziele,
    Vermoegensziele auf dem Plan-Pfad inkl. Reservekonto, Renditeziele mit ihrer
    Erfolgsmaske. Dieselben Pfade wie der Faecher.

    zielwk2 (Phase B, Pruefer A1212b B7): Ausgaben- UND Vermoegensziele auf dem
    Plan-Pfad misst ``goal_path_measures`` (die eine Zielmessung, Scope =
    Plan-Scope) -- keine eigene Formel mehr; ``measure`` traegt deren
    uebrige Eingaben (wie der Aufruf je Ziel)."""
    plan_columns = scope_paths[plan_index] if scope_paths is not None and plan_index is not None else None
    if not isinstance(plan_columns, PathColumns):
        plan_columns = None
    helpers = _goal_metric_helpers()
    masks, ids = {}, []
    plan_goals, plan_map = [], {}
    for goal, summary in zip(goals, summaries):
        mask = masks_by_goal.get(str(goal.id))
        goal_type = helpers._norm_text(goal.goal_type)
        if mask is None or summary.get("evaluation_status") != GOAL_EVALUATED or goal_type == "Maximierung":
            continue
        ids.append(str(goal.id))
        masks[str(goal.id)] = mask
        entry = (plan_entries or {}).get(str(goal.id))
        if plan_columns is None:
            continue
        if measure is None:
            return None  # fail-closed: keine zweite Formel ohne die Messeingaben
        if entry and entry.get("due_columns"):
            # Ausgabenziel: eigene Faelligkeiten auf dem Plan-Scope (ohne
            # Reservekonto), S-02-Bezahlt-Pfad mit dem Marktfaktor wie je Ziel.
            plan_map[str(goal.id)] = {**entry, "scope": plan_index}
            plan_goals.append(goal)
        elif (goal_type in _WEALTH_GOAL_TYPES
              and isinstance(summary.get("shortfall_reference_rappen"), int) and summary["shortfall_reference_rappen"] > 0
              and 0 <= int(summary.get("years") or 0) < plan_columns.matrix.shape[0]):
            # Vermoegensziel auf dem Plan-Pfad inkl. Reservekonto (Optimizer:
            # ``plan_paths``), Gesamtvermoegen wie in der Zielzeile gewichtet.
            if helpers._goal_uses_total_scope(goal) and not (
                    total_scope_paths and isinstance(total_scope_paths[plan_index], PathColumns)):
                return None
            plan_map[str(goal.id)] = {**(entry or {}), "due_columns": (), "scope": plan_index}
            plan_goals.append(goal)
    if not ids:
        return None
    if plan_goals:
        plan_sink: dict = {}
        goal_path_measures(
            plan_goals, goal_scope={"plan": plan_map, "paths": scope_paths, "total_paths": total_scope_paths,
                                    "reserve_balance": scope_reserve_balance, "growth": growth},
            mask_sink=plan_sink, **measure)
        for goal in plan_goals:
            if str(goal.id) not in plan_sink:
                return None
            masks[str(goal.id)] = plan_sink[str(goal.id)]
    used = [np.asarray(masks[goal_id], dtype=bool) for goal_id in ids]
    joint = np.logical_and.reduce(used)
    return {"success_paths": int(joint.sum()), "sample_paths": int(joint.size), "goal_ids": sorted(ids)}


def _summary_success_mask_and_shortfall_se(*, goal_type, pension_state_funded, success_rate_pct, scope_result, target,
                                           scaled_values, returns_bps, years, advisory_wealth_rappen):
    """mcq2 (A1): Erfolgsmaske je Pfad (dieselbe Zaehlung wie ``success_rate_pct``
    jedes Zweigs) und SE des P25, aus dem der Fehlbetrag stammt (Rappen; None =
    kein Simulationsfehler, z. B. staatlich gedeckt oder Maximierung)."""
    n = len(scaled_values)
    if goal_type == "Renditeziel":
        returns = np.asarray(returns_bps, dtype=np.int64)
        mask = returns >= int(target)
        if int(target) <= 0 or not returns.size:
            return mask, None
        ordered = np.sort(returns.astype(np.float64))
        low, high = quantile_order_bounds(int(ordered.size), 0.25)
        base = max(0, int(advisory_wealth_rappen))
        value = [base * max(0.0, 1.0 + float(ordered[i]) / 10000.0) ** years for i in (low, high)]
        return mask, (value[1] - value[0]) / (2.0 * Z_95)
    if pension_state_funded:  # deterministisch gedeckt oder nicht (kein Simulationsfehler)
        return np.full(n, int(success_rate_pct) >= 100, dtype=bool), None
    if goal_type in ("Einmalige_Ausgabe", "Wiederkehrende_Ausgabe", "Pensionsausgabe") and scope_result is not None:
        return np.asarray(scope_result["success_mask"], dtype=bool), float(scope_result["paid_on_time_p25_se"])
    if goal_type in ("Einmalige_Ausgabe", "Wiederkehrende_Ausgabe", "Pensionsausgabe") or goal_type in _WEALTH_GOAL_TYPES:
        values = np.asarray(scaled_values, dtype=np.float64)
        if int(target) <= 0:
            return np.ones(n, dtype=bool), None
        return values >= int(target), quantile_standard_error(np.sort(values), 0.25)
    return np.ones(n, dtype=bool), None


def _first_depletion_offset(path: list[int], has_start: bool) -> int | None:
    """#96: erster Jahres-Offset mit aufgezehrtem Vermoegen (Pfad-Total <= 0).
    H-224: ohne Startbestand ist Offset 0 kein "Aufzehren" (nichts da)."""
    return next((offset for offset, value in enumerate(path) if value <= 0 and (offset > 0 or has_start)), None)


def _plan_scope_index(goal_scope_outflows: list[list[int]]) -> int | None:
    """A-3: Index des Plan-Scopes (Abfluesse aller Ausgabenziele). Die Scopes
    sind kumulativ nach Rang, der des niedrigsten Rangs hat die groesste
    Abflusssumme. None ohne Ausgabenziel mit Abfluss im Horizont."""
    if not goal_scope_outflows:
        return None
    index = max(range(len(goal_scope_outflows)), key=lambda i: sum(goal_scope_outflows[i]))
    return index if sum(goal_scope_outflows[index]) > 0 else None


def _depletion_offsets_from_columns(columns, start_flags: list[bool]) -> list[int | None]:
    """A-3: Verzehr-Offsets je Pfad aus spaltenweise gespeicherten Pfadwerten."""
    if isinstance(columns, PathColumns) and len(set(start_flags)) <= 1:
        return first_depletion_offsets(columns, bool(start_flags[0]) if start_flags else False)
    return [
        _first_depletion_offset([column[k] for column in columns if len(column) > k], start_flags[k])
        for k in range(len(start_flags))
    ]


# A-3-Auflage (Codex H-284 / H-287): Kalenderkonvention des Verzehrjahrs,
# ausdruecklich. Spalte ``c`` eines Pfads ist der Stand NACH Wertentwicklung
# und Zahlungen des Kalenderjahres ``start_year + c - 1`` (Spalte 0 = Stand am
# Stichtag). Der Offset ist die erste Spalte mit Pfad-Total <= 0; ausgewiesen
# wird ``start_year + Offset`` = das erste Kalenderjahr, zu dessen BEGINN das
# Vermoegen aufgebraucht ist. Der Abfluss, der es aufbraucht, faellt ins
# Vorjahr -- und ist dort nur dann ganz bezahlt, wenn der Pfad genau bei 0
# endet (5 Raten aus 500'000 -> 2031, alle bezahlt; 3 x 400'000 aus 800'000 ->
# 2029, die Rate 2028 ist ungedeckt). Das Jahr ist kein weiterer bezahlter
# Jahresabfluss. Oberflaeche (H-325 N3): "(bis Ende JJJJ-1)", Jahr wie die Achse.
DEPLETION_YEAR_CONVENTION = "first_calendar_year_starting_depleted"


def _depletion_cumulative_pct(depletion_offsets: list[int | None], columns: int) -> list[int]:
    """W4-4: Anteil der Pfade (ganze %), deren Vermoegen spaetestens in Spalte
    ``c`` aufgebraucht ist, fuer c = 0..columns-1 -- dieselben Offsets und
    dieselbe Rundung wie ``_sequence_of_returns_depletion`` (letzte Spalte =
    ``target_depletion_probability_pct``). Gerundet: nur als Anzeigewert, nie
    als Schranke (C-H333-01, dafuer ``_depletion_cumulative_paths``)."""
    n = max(1, len(depletion_offsets))
    return [_rate_pct(running, n) for running in _depletion_cumulative_counts(depletion_offsets, columns)]


def _depletion_cumulative_counts(depletion_offsets: list[int | None], columns: int) -> list[int]:
    counts = [0] * max(0, int(columns))
    for offset in depletion_offsets:
        if offset is not None and 0 <= int(offset) < len(counts):
            counts[int(offset)] += 1
    out, running = [], 0
    for count in counts:
        running += count
        out.append(running)
    return out


def _depletion_cumulative_paths(depletion_offsets: list[int | None], columns: int) -> dict:
    """C-H333-01: Zaehler und Nenner derselben Reihe -- Anzahl Pfade, deren
    Vermoegen spaetestens in Spalte ``c`` aufgebraucht ist, und die Anzahl
    Pfade. Daraus allein entsteht eine Untergrenze (floor) bzw. der Satz
    «in k von N simulierten Verlaeufen»; keine neuen Zufallszahlen."""
    return {"paths": len(depletion_offsets),
            "depleted": _depletion_cumulative_counts(depletion_offsets, columns)}


def _sequence_of_returns_depletion(
    depletion_offsets: list[int | None], start_year: int
) -> tuple[int, int | None]:
    """#96 Sequence-of-Returns / Verzehr-Kennzahl: Anteil der MC-Pfade, deren
    Vermoegen VOR Horizontende aufgezehrt ist (Pfad-Total <= 0), plus mittleres
    Erschoepfungsjahr (Median der betroffenen Pfade). Misst das Sequence-of-
    Returns-Risiko: schlechte Renditen frueh im Verzehr zehren das Kapital
    schneller auf. In der Akkumulation (keine Netto-Entnahmen) ist die Quote ~0%.

    depletion_offsets: pro Simulation der Jahres-Offset der ersten Erschoepfung
    (Pfad-Total <= 0) oder None, wenn der Pfad nie erschoepft.

    Jahr nach ``DEPLETION_YEAR_CONVENTION``: ``start_year + Offset`` ist das
    erste Kalenderjahr, zu dessen Beginn das Vermoegen aufgebraucht ist (Stand
    Ende Vorjahr <= 0) -- nicht das Jahr des letzten Abflusses."""
    n = max(1, len(depletion_offsets))
    depleted = sorted(offset for offset in depletion_offsets if offset is not None)
    probability_pct = _rate_pct(len(depleted), n)  # mcq4: eine Prozentregel
    median_year = (start_year + int(depleted[len(depleted) // 2])) if depleted else None
    return probability_pct, median_year


# CCX-P3-FX (eine Simulation fuer App und Bericht): reine Memoisierung der
# deterministischen Monte-Carlo-Funktion. Der Schluessel ist ein kanonischer
# Fingerabdruck ALLER Eingaben (ORM-Spalten, Dataclasses, Listen/Dicts, exakte
# Float-Darstellung) plus Bewertungsstichtag und Modellversion -- identische
# Eingaben ergeben per Definition identische Pfade (fester Seed), jede Aenderung
# eines Inputs ergibt einen neuen Schluessel. Keine Fachaenderung: Laeufe,
# Seed, Horizont und Estimand bleiben unveraendert; der persistente,
# invalidierbare Artefakt-Speicher ist PERF-RC-01.
_MC_MEMO_LIMIT = 32
_MC_MEMO: "OrderedDict[str, dict]" = OrderedDict()
_MC_MEMO_LOCK = threading.Lock()
_MC_MEMO_STATS = {"hits": 0, "misses": 0}


def _mc_fingerprint(value):
    """Kanonische, typtreue Darstellung fuer den Memo-Schluessel."""
    if value is None or isinstance(value, (bool, int, str)):
        return [type(value).__name__, value]
    if isinstance(value, float):
        return ["float", repr(value)]
    if isinstance(value, dict):
        # Schluessel typtreu ({1: x} != {"1": x}); Ordnung ueber die kanonische Form.
        items = [[_mc_fingerprint(k), _mc_fingerprint(v)] for k, v in value.items()]
        return ["dict", sorted(items, key=lambda item: json.dumps(item[0], sort_keys=True))]
    if isinstance(value, (list, tuple)):
        return [type(value).__name__, [_mc_fingerprint(v) for v in value]]
    if is_dataclass(value):
        return [type(value).__name__, [[f.name, _mc_fingerprint(getattr(value, f.name))] for f in fields(value)]]
    table = getattr(value, "__table__", None)
    if table is not None:
        return [table.name, [[c.name, _mc_fingerprint(getattr(value, c.key, None))] for c in table.columns]]
    raise TypeError(f"Monte-Carlo-Input ohne kanonischen Fingerabdruck: {type(value).__name__}")


# Module, deren Namensraum die Simulation liest (Funktionen, Konstanten). Ihr
# Zustand ist Teil des Schluessels: wird eine Funktion oder Konstante ersetzt
# (z. B. Modellversion, Drawdown-Verfeinerung, Pfadzahl), entsteht ein neuer
# Schluessel -- nie ein alter Treffer.
_MC_ENVIRONMENT_MODULES = (
    "services.portfolio_engine_mc_simulation", "services.portfolio_engine_mc_kernel", "services.portfolio_engine",
    "services.portfolio_engine_gesamtvermoegen", "services.portfolio_engine_reserve",
    "services.drawdown_refinement", "services.return_moments", "services.reserve_funding_ledger",
    "services.cashflow_timeline", "services.calendar_horizon", "services.mortality.horizon",
    "services.risk_scoring", "services.valuation_clock",
)


def _mc_environment_fingerprint() -> list:
    out = []
    for name in _MC_ENVIRONMENT_MODULES:
        module = sys.modules.get(name)
        if module is None:
            out.append([name, None])
            continue
        out.append([name, hashlib.sha256(repr(sorted(
            (key, id(value)) for key, value in vars(module).items() if not key.startswith("__")
        )).encode("ascii")).hexdigest()])
    return out


# CI-1 (H-344): Felder der Vermoegens-Zusammenfassungen, die die Simulation
# nie liest (reine Begruendungstexte fuer die Anzeige). Sie stehen nicht im
# Schluessel: Strategie und Empfehlung uebergeben dieselben Betraege einmal
# mit, einmal ohne Vorsorge-Hinweistexte, und die zweite, identische
# Simulation lief bisher erneut. Waechter: tests/test_ci1_mc_memo_display_notes.py
# (kein Simulationsmodul liest das Feld; Ergebnis mit und ohne Texte gleich).
_MC_KEY_DISPLAY_ONLY_FIELDS = ("assumption_notes",)


def _mc_key_kwargs(kwargs: dict) -> dict:
    out = dict(kwargs)
    for name in ("advisory_summary", "total_summary"):
        summary = out.get(name)
        if is_dataclass(summary) and any(getattr(summary, f, None) for f in _MC_KEY_DISPLAY_ONLY_FIELDS):
            out[name] = replace(summary, **{f: () for f in _MC_KEY_DISPLAY_ONLY_FIELDS})
    return out


def memoized_allocation_monte_carlo(**kwargs) -> dict:
    """Memoisiert ``_run_allocation_monte_carlo`` (siehe oben)."""
    try:
        key_payload = json.dumps(
            [valuation_date().isoformat(), _mc_environment_fingerprint(), _mc_fingerprint(_mc_key_kwargs(kwargs))],
            sort_keys=True, separators=(",", ":"), ensure_ascii=True,
        )
    except TypeError:
        _MC_MEMO_STATS["misses"] += 1
        return _run_allocation_monte_carlo(**kwargs)
    # Memo-Schluessel ist der kanonische Text selbst (kein Evidenz-Hash).
    key = key_payload
    with _MC_MEMO_LOCK:
        cached = _MC_MEMO.get(key)
        if cached is not None:
            _MC_MEMO.move_to_end(key)  # LRU: zuletzt genutzt bleibt
    if cached is not None:
        _MC_MEMO_STATS["hits"] += 1
        return copy.deepcopy(cached)
    _MC_MEMO_STATS["misses"] += 1
    result = _run_allocation_monte_carlo(**kwargs)
    with _MC_MEMO_LOCK:
        _MC_MEMO[key] = copy.deepcopy(result)
        _MC_MEMO.move_to_end(key)
        while len(_MC_MEMO) > _MC_MEMO_LIMIT:
            _MC_MEMO.popitem(last=False)  # am laengsten ungenutzter Eintrag
    return result


_STRATEGY_BASE_RAPPEN = 100_000_000  # rechnerische Basis (CHF 1 Mio.) fuer Jahr-1-Kennzahlen ohne Bestand


def _strategy_growth_factor(weights: dict[str, int], growth: dict[str, float]) -> float:
    """H-224: Marktfaktor einer Strategie ohne Bestand (gewichtetes Mittel der
    Bucket-Wachstumsfaktoren). Ohne Gewichte neutral (1.0) statt Totalverlust."""
    total = sum(max(0, int(w)) for w in weights.values())
    if total <= 0:
        return 1.0
    return sum(max(0, int(weights.get(k, 0))) * growth[k] for k in growth) / total


def _strategy_year_one_values(factor: float) -> tuple[int, int]:
    return _STRATEGY_BASE_RAPPEN, int(round(_STRATEGY_BASE_RAPPEN * factor))


def _run_allocation_monte_carlo(
    *,
    advisory_summary: PortfolioSummary,
    cashflow_projection_series_rappen: list[int],
    goal_inflation_series_bps: list[int],
    targets: dict[str, int],
    minimums: dict[str, int],
    maximums: dict[str, int],
    cma: CapitalMarketAssumption,
    goals: list[Goal],
    advisory_wealth_rappen: int,
    total_wealth_rappen: int,
    policy: OptimizerPolicy,
    mandate_id: str,  # mcdet (H-370): Kontext, bewusst nicht im Seed
    simulation_prefs: dict | None,
    start_year: int,
    sub_allocations: list[dict] | None = None,
    target_total_rappen: int | None = None,
    target_start_value_rappen: int | None = None,  # alias from rp-ueberarbeitung
    total_summary: "PortfolioSummary | None" = None,
    total_liabilities_rappen: int = 0,
    external_foundation_projection: dict | None = None,
    reserve_release_series_rappen=None,
    reserve_ledger=None,
    wealth_tax_contract=None,
    cost_basis: dict | None = None,
) -> dict:
    """``cost_basis`` (R-00c, H-307 Q2): Kostenbasis des Mandats
    (``core.fee_agreement.forecast_cost_basis``). Mit Gebuehrenvereinbarung zahlt jeder
    Beratungs-Pfad (SOLL, IST, Scopes) nach dem Wachstum und vor Steuer und
    Cashflow den Jahressatz auf sein Vermoegen zu Jahresbeginn; die
    Gesamtvermoegens-Pfade tragen den Betrag ihres Beratungs-Pfads. Markt-
    kennzahlen (TWR, VaR, Drawdown) sind damit nach Mandatskosten. Ohne
    Vereinbarung (brutto) bitidentisch wie bisher, gleicher Zufallsstrom.

    ``wealth_tax_contract`` (A-4, H-283 §3): ``wealth_cashflows.
    ReportWealthTaxContract`` -- dieselbe Steuer wie im Optimierer (nach dem
    Wachstum, vor dem Cashflow, nur auf positivem Pfadvermoegen) auf SOLL-,
    IST- und Ziel-Scope-Pfaden; die Gesamtvermoegens-Pfade tragen den Betrag
    ihres Beratungs-Pfads. Die ersetzte statische Steuerscheibe wird aus dem
    Cashflow genommen wie in der Solver-Serie. ``None`` (kein Steuersitz bzw.
    keine effektive Steuer): bitidentisch wie bisher, keine zusaetzliche
    Zufallszahl. Marktkennzahlen (TWR, VaR/CVaR, Verlustwahrscheinlichkeit,
    Max Drawdown) bleiben Marktgroessen vor Steuern, wie sie vor Cashflows
    gemessen werden."""
    # Lazy Import (Zirkular-Import-Haertung, siehe Modul-Docstring).
    from services.portfolio_engine import (
        BUCKET_FIELDS,
        _build_cholesky_from_cma,
        _weighted_bucket_metrics,
    )
    from services.portfolio_engine_gesamtvermoegen import (
        _total_financial_target_weights,
    )

    if target_start_value_rappen is not None and target_total_rappen is None:
        target_total_rappen = target_start_value_rappen
    horizon_years = max(1, len(cashflow_projection_series_rappen))
    external_foundation = _coerce_external_foundation_projection(
        external_foundation_projection,
        horizon_years,
    )
    simulations = _monte_carlo_simulations(simulation_prefs)
    stress_multiplier = _simulation_stress_multiplier(simulation_prefs)
    rebalance_mode = _simulation_rebalance_mode(simulation_prefs)
    # Sprint U-P4 Fix M5+M6: Crisis-Korrelations-Mode + Tail-Risk-Cornish-Fisher
    crisis_strength = _simulation_crisis_strength(simulation_prefs)
    use_tail_risk = _simulation_use_tail_risk(simulation_prefs)
    # C3: gewichtete Bucket-Metriken aus Sub-Allocation.
    returns, vols = _weighted_bucket_metrics(cma, sub_allocations)
    # 2026-06-17 (User-Fachentscheid): Liquidität wertet in der PROJEKTION NICHT auf
    # (Cash = 0%). mu=0 & sigma=0 -> growth_factor=exp(0)=1.0 -> Liquidität flach im MC.
    # Echte Zinsen laufen nur über den abgeleiteten Zinsertrag-Cashflow (kein Doppelzählen).
    returns = {**returns, "liquidity": 0}
    vols = {**vols, "liquidity": 0}
    chol = _build_cholesky_from_cma(cma, crisis_strength=crisis_strength)
    # Sprint U-P4 Fix M6: Skewness/Kurtosis pro Bucket aus CMA (Cornish-Fisher)
    skew_per_bucket = [
        float(getattr(cma, f"{b}_skewness_bps", 0) or 0) / 10000.0
        for b in BUCKET_FIELDS
    ]
    excess_kurt_per_bucket = [
        float(getattr(cma, f"{b}_excess_kurt_bps", 0) or 0) / 10000.0
        for b in BUCKET_FIELDS
    ]
    log_parameters = [
        arithmetic_moments_to_log_parameters(
            returns[bucket] / 10_000.0,
            vols[bucket] / 10_000.0 * stress_multiplier,
            skew=skew_per_bucket[index],
            excess_kurtosis=excess_kurt_per_bucket[index],
            use_cornish_fisher=use_tail_risk,
        )
        for index, bucket in enumerate(BUCKET_FIELDS)
    ]
    n_assets = len(BUCKET_FIELDS)
    transaction_cost_bps = _simulation_transaction_cost_bps(simulation_prefs)
    fee_rate = annual_cost_rate(cost_basis)  # R-00c; bewusst nicht im Seed (gepaart)
    current_fee_rate = current_side_rate(cost_basis, fee_rate)  # H-316: IST-Seite (eigene Gebuehr oder wie SOLL); nicht im Seed
    fee_on_reserve = forecast_fee_on_reserve(cost_basis)  # H-310c (6.3): SOLL zahlt auch auf das Reservekonto
    target_start_total = int(target_total_rappen if target_total_rappen is not None else advisory_summary.total_rappen)
    target_start_values = _target_bucket_values(target_start_total, targets)
    # RESERVE-FUNDING-LEDGER-001: Reservekonto, siehe _external_reserve_account.
    if reserve_ledger is not None and reserve_release_series_rappen is None:
        reserve_release_series_rappen = reserve_ledger.release_series_rappen
    reserve_releases, reserve_balance = _external_reserve_account(
        advisory_summary, target_total_rappen, reserve_release_series_rappen, horizon_years,
    )
    goal_releases = _goal_release_series(reserve_ledger, horizon_years)
    # mcq (H-375 F2): Common Random Numbers, Seed-Schema v3 (siehe
    # ``MC_SEED_SCHEME``). Der Seed beschreibt nur den Zufallsraum: Horizont,
    # Pfadzahl und die Anlageklassen in ihrer Reihenfolge. Strategie, Sub-
    # Verteilung, CMA-Momente, Korrelation (F5: geht damit gar nicht mehr ein),
    # Stress, Rebalancing und Kosten wirken nur ueber die Rechnung auf
    # denselben Zufallszahlen. Nie Datenbank-IDs, nie Uhr oder Stichtag
    # (mcdet H-370; der Stichtag wirkt ueber Zeitachse und Cashflows, Reprints
    # binden ihn ueber ``valuation_date``).
    seed = _monte_carlo_seed(
        MC_SEED_SCHEME,
        horizon_years,
        simulations,
        list(BUCKET_FIELDS),
    )
    # mcq (H-375 F1): Zufallszahlen einmal fuer alle Pfade (Schema v3, CRN;
    # antithetisch, ``MC_DRAW_SCHEME``). Der vektorisierte Kern
    # (services/portfolio_engine_mc_kernel.py) rechnet dieselbe Fachlogik wie
    # die fruehere Schleife je Pfad, bitgleich bei gleichen Zufallszahlen
    # (tests/test_h375_mc_kernel_parity.py).
    draws = draw_standard_normals(seed, simulations, len(cashflow_projection_series_rappen), n_assets)

    # F23: Total-Vermoegen-Pfade in MC parallel zu advisory. Liabilities werden
    # als initial deficit auf den IST-Total getragen; SOLL-Total bekommt sie
    # bereits beim Start abgezogen. Ohne total_summary bleiben die Reihen leer
    # und der Caller bekommt [] zurueck.
    total_liabilities_rappen = max(0, int(total_liabilities_rappen or 0))
    if total_summary is not None:
        if external_foundation is not None:
            (
                foundation_property_series,
                foundation_liability_series,
                foundation_pledged_asset_series,
            ) = external_foundation
            # VORSORGE-PROJECTION-001: siehe _build_simulation_payload.
            pension_series = _pension_series(
                external_foundation_projection, horizon_years,
            )
            if pension_series is not None:
                foundation_pledged_asset_series = [
                    int(pledged) + int(pension)
                    for pledged, pension in zip(
                        foundation_pledged_asset_series, pension_series,
                    )
                ]
            total_financial_summary = (
                _total_financial_summary_without_direct_property(
                    total_summary,
                    foundation_property_series[0],
                    BUCKET_FIELDS,
                )
            )
            total_target_start = total_financial_summary.total_rappen
        else:
            foundation_property_series = [0] * (horizon_years + 1)
            foundation_liability_series = [0] * (horizon_years + 1)
            foundation_pledged_asset_series = [0] * (horizon_years + 1)
            total_financial_summary = total_summary
            total_target_start = max(
                0,
                int(total_summary.total_rappen) - total_liabilities_rappen,
            )
        total_target_start_values = _target_bucket_values(
            total_target_start,
            _total_financial_target_weights(targets),
        )
    else:
        foundation_property_series = [0] * (horizon_years + 1)
        foundation_liability_series = [0] * (horizon_years + 1)
        foundation_pledged_asset_series = [0] * (horizon_years + 1)
        total_financial_summary = None
        total_target_start = 0
        total_target_start_values = {key: 0 for key in BUCKET_FIELDS}
    # K-01: je eindeutigem Rang-Scope ein Pfad MIT den Zielabfluessen.
    goal_scope_outflows, goal_scope_plan, goal_scope_excluded = _goal_scope_outflow_plan(
        goals,
        start_year=start_year,
        horizon_years=horizon_years,
        inflation_series_bps=goal_inflation_series_bps,
        released_goal_ids=frozenset(goal_id for goal_id, series in goal_releases.items() if any(series)),
    )
    # A-7: SOLL-Scope-Pfade erhalten wie im Solver (ScopeReplayInputs.
    # _scope_cashflow) keine Freigaben der Ziele ausserhalb des Scopes;
    # gedeckelt auf die tatsaechlich freigegebene Jahressumme.
    scope_releases = [
        [
            reserve_releases[t] - min(reserve_releases[t], sum(goal_releases[g][t] for g in excluded))
            for t in range(horizon_years)
        ]
        for excluded in goal_scope_excluded
    ]
    # A-10: die Tranche eines Ziels ausserhalb des Scopes steht dem Scope auch
    # VOR ihrer Freigabe nicht zu (Solver: nie im Scope-Vermoegen).
    scope_pending_withheld = [
        _scope_pending_withheld(reserve_releases, kept, horizon_years + 1) for kept in scope_releases
    ]
    scope_reserve_balance = [
        [reserve_balance[c] - pending[c] for c in range(horizon_years + 1)] for pending in scope_pending_withheld
    ]
    # A-6: dieselben Scopes auf den Gesamtvermoegens-Pfaden (F23), fuer
    # Gesamtvermoegensziele und den Gesamtvermoegens-Faecher (Plan-Scope, A-3).
    total_scope_count = len(goal_scope_outflows) if total_summary is not None else 0

    # Startbestaende (fuer alle Pfade gleich). H-224: ohne Bestand misst der
    # Marktfaktor die Strategie selbst (Gewichte), siehe Kern.
    current_start_values = {key: max(0, int(advisory_summary.amounts_rappen.get(key, 0))) for key in BUCKET_FIELDS}
    target_start_clipped = {key: max(0, int(target_start_values.get(key, 0))) for key in BUCKET_FIELDS}
    target_has_start = sum(target_start_clipped.values()) > 0
    current_has_start = sum(current_start_values.values()) > 0
    target_start = max(1, sum(target_start_clipped.values()))
    current_start = max(1, sum(current_start_values.values()))
    # Schuld zu Beginn des IST-Gesamtpfads: ohne Fundament-Projektion die
    # Verbindlichkeiten (F23), sonst traegt die Projektion sie (eine Stelle).
    total_current_deficit_start = 0 if external_foundation is not None else total_liabilities_rappen
    kernel_inputs = dict(
        bucket_fields=tuple(BUCKET_FIELDS),
        chol=chol,
        log_parameters=log_parameters,
        use_tail_risk=use_tail_risk,
        skew_per_bucket=skew_per_bucket,
        excess_kurt_per_bucket=excess_kurt_per_bucket,
        cashflows=[int(value or 0) for value in cashflow_projection_series_rappen],
        horizon_years=horizon_years,
        current_start=current_start_values,
        target_start=target_start_clipped,
        total_current_start=(
            {key: max(0, int(total_financial_summary.amounts_rappen.get(key, 0))) for key in BUCKET_FIELDS}
            if total_summary is not None else None
        ),
        total_target_start=(
            {key: max(0, int(total_target_start_values.get(key, 0))) for key in BUCKET_FIELDS}
            if total_summary is not None else None
        ),
        total_current_deficit_start=total_current_deficit_start,
        targets=targets,
        minimums=minimums,
        maximums=maximums,
        rebalance_mode=rebalance_mode,
        transaction_cost_bps=transaction_cost_bps,
        fee_rate=fee_rate,
        current_fee_rate=current_fee_rate,
        fee_on_reserve=fee_on_reserve,
        wealth_tax_contract=wealth_tax_contract,
        reserve_balance=reserve_balance,
        reserve_releases=reserve_releases,
        goal_scope_outflows=goal_scope_outflows,
        scope_releases=scope_releases,
        scope_pending_withheld=scope_pending_withheld,
        scope_reserve_balance=scope_reserve_balance,
        foundation_property_series=foundation_property_series,
        foundation_pledged_asset_series=foundation_pledged_asset_series,
        foundation_liability_series=foundation_liability_series,
    )
    paths = simulate_allocation_paths(draws=draws, **kernel_inputs)
    current_by_year, target_by_year = paths.current_by_year, paths.target_by_year
    total_current_by_year, total_target_by_year = paths.total_current_by_year, paths.total_target_by_year
    target_scope_by_year, current_scope_by_year = paths.target_scope_by_year, paths.current_scope_by_year
    total_target_scope_by_year = paths.total_target_scope_by_year
    total_current_scope_by_year = paths.total_current_scope_by_year
    # #AA-5: time-weighted (cashflow-bereinigt) statt money-weighted end/start.
    current_annualized_returns = [_twr_annualized_bps(p, horizon_years) for p in paths.current_twr_product.tolist()]
    target_annualized_returns = [_twr_annualized_bps(p, horizon_years) for p in paths.target_twr_product.tolist()]
    # #AA-4: cashflow-bereinigt -- Markt-Rendite (vor Cashflow) im Jahr 1.
    target_year_one_returns: list[int] = []
    target_year_one_losses: list[int] = []
    current_year_one_returns: list[int] = []
    current_year_one_losses: list[int] = []
    if paths.target_year1_market_value is not None:
        for value, factor in zip(paths.target_year1_market_value.tolist(), paths.target_year1_factor.tolist()):
            t_base, t_value = (target_start, value) if target_has_start else _strategy_year_one_values(factor)
            target_year_one_returns.append(_return_bps(t_base, t_value))
            target_year_one_losses.append(_loss_bps(t_base, t_value))
        for value, factor in zip(paths.current_year1_market_value.tolist(), paths.current_year1_factor.tolist()):
            c_base, c_value = (current_start, value) if current_has_start else _strategy_year_one_values(factor)
            current_year_one_returns.append(_return_bps(c_base, c_value))
            current_year_one_losses.append(_loss_bps(c_base, c_value))
    # #AA-10: Max Drawdown auf dem cashflow-neutralen Markt-Index-Pfad.
    target_market_paths = paths.target_market_paths
    current_market_paths = paths.current_market_paths
    # #96: erster Jahres-Offset mit aufgezehrtem Vermoegen (Pfad-Total <= 0).
    # H-224: ohne Startbestand ist Offset 0 kein "Aufzehren" (nichts da).
    target_depletion_offsets = first_depletion_offsets(target_by_year, target_has_start)
    current_depletion_offsets = first_depletion_offsets(current_by_year, current_has_start)
    target_start_flags = [target_has_start] * simulations
    current_start_flags = [current_has_start] * simulations

    # DRAWDOWN-TIME-GRID-001: Zeitgitter-Verfeinerung des Max-Drawdown.
    #
    # Laeuft NACH der Simulationsschleife und auf einem eigenen Zufallsstrom
    # (`bridge_seed(seed)`), damit `rng` exakt dieselbe Zahlenfolge liefert wie
    # vorher -- jede andere Kennzahl dieses Laufs bleibt dadurch bit-identisch.
    #
    # SOLL und IST bekommen bewusst DENSELBEN Bruecken-Seed: das sind Common
    # Random Numbers fuer den zweispaltigen Vergleich, die Varianz der
    # ausgewiesenen SOLL-vs-IST-Differenz sinkt dadurch, ohne eine der beiden
    # Kennzahlen zu verzerren (die Bruecke ist pro Pfad an dessen eigene
    # Jahresinkremente gebunden).
    target_drawdown_refinement = refine_max_drawdowns(
        target_market_paths, seed=seed
    )
    current_drawdown_refinement = refine_max_drawdowns(
        current_market_paths, seed=seed
    )
    target_max_drawdowns = target_drawdown_refinement.refined_bps
    current_max_drawdowns = current_drawdown_refinement.refined_bps

    target_success_masks: dict = {}
    measure_context = {"inflation_series_bps": goal_inflation_series_bps, "advisory_wealth_rappen": advisory_wealth_rappen,
                       "total_wealth_rappen": total_wealth_rappen, "start_year": start_year,
                       "horizon_years": horizon_years, "policy": policy}
    goal_summaries = goal_path_measures(
        goals, path_values_by_year=target_by_year,
        total_path_values_by_year=total_target_by_year if total_summary is not None else None,
        annualized_return_samples_bps=target_annualized_returns,
        goal_scope={"plan": goal_scope_plan, "paths": target_scope_by_year,
                    "total_paths": total_target_scope_by_year,
                    "reserve_balance": scope_reserve_balance,  # A-10
                    "growth": paths.target_growth_by_year},  # S-02 Bezahlt-Pfad

        mask_sink=target_success_masks, **measure_context)
    current_goal_summaries = goal_path_measures(
        goals, path_values_by_year=current_by_year,
        total_path_values_by_year=total_current_by_year if total_summary is not None else None,
        annualized_return_samples_bps=current_annualized_returns,
        goal_scope={"plan": goal_scope_plan, "paths": current_scope_by_year,
                    "total_paths": total_current_scope_by_year,
                    "growth": paths.current_growth_by_year},  # S-02
        **measure_context)

    _plan_index = _plan_scope_index(goal_scope_outflows)
    target_plan_solvency = _plan_solvency_from_masks(
        goals, goal_summaries, target_success_masks, goal_scope_plan, target_scope_by_year,
        scope_reserve_balance, _plan_index, total_target_scope_by_year, growth=paths.target_growth_by_year,
        measure={"path_values_by_year": target_by_year,
                 "total_path_values_by_year": total_target_by_year if total_summary is not None else None,
                 "annualized_return_samples_bps": target_annualized_returns, **measure_context})

    # A-3 (H-283-Antwort, Releaseblocker): Faecher und Verzehr aus demselben
    # Plan-Scope wie die Zielerreichung -- dem Scope des niedrigsten Rangs, der
    # die Abfluesse ALLER Ausgabenziele enthaelt. Vorher kamen beide aus dem
    # Pfad ohne Zielabfluesse: ein Ziel konnte 0 % Erfolg und das Mandat
    # zugleich 0 % Verzehrrisiko und einen wachsenden Faecher zeigen.
    target_fan_by_year, current_fan_by_year = target_by_year, current_by_year
    # A-6: der Gesamtvermoegens-Faecher (F23) folgt derselben Regel.
    total_target_fan_by_year, total_current_fan_by_year = total_target_by_year, total_current_by_year
    plan_scope = _plan_scope_index(goal_scope_outflows)
    if plan_scope is not None:
        target_fan_by_year = target_scope_by_year[plan_scope]
        current_fan_by_year = current_scope_by_year[plan_scope]
        if total_scope_count:
            total_target_fan_by_year = total_target_scope_by_year[plan_scope]
            total_current_fan_by_year = total_current_scope_by_year[plan_scope]
        target_depletion_offsets = _depletion_offsets_from_columns(target_fan_by_year, target_start_flags)
        current_depletion_offsets = _depletion_offsets_from_columns(current_fan_by_year, current_start_flags)

    # Auflage Abnahme 15.12.: das Verlustrisiko ("Anteil der Verlaeufe unter
    # Startwert") liest denselben Plan-Scope wie Faecher und Verzehrrisiko.
    # Vorher der Pfad ohne Zielabfluesse: 0 % Verlustrisiko bei einem Faecher,
    # der auf -200'000 endet.
    target_terminal_values = target_fan_by_year[-1]
    economic_target_start = target_start_total + reserve_balance[0]
    downside_probability_pct = _rate_pct(sum(1 for value in target_terminal_values if value < economic_target_start), len(target_terminal_values))

    # #96 Verzehr/Sequence-of-Returns-Kennzahl (SOLL + IST).
    target_depletion_probability_pct, target_depletion_median_year = _sequence_of_returns_depletion(
        target_depletion_offsets, start_year
    )
    current_depletion_probability_pct, current_depletion_median_year = _sequence_of_returns_depletion(
        current_depletion_offsets, start_year
    )

    has_total_paths = total_summary is not None and total_current_by_year[0]
    # mcq (H-375 F4, C-H376-01 Pkt. 2): Rechennachweis getrennt vom Seed. Der
    # Seed beschreibt nur den Zufallsraum (CRN); welche Rechnung lief, belegt
    # der SHA-256 ueber alle wirksamen Eingaben (Stichtag, Zeitreihen, Ziele,
    # Steuer, Kosten, Krisen-/Verteilungsparameter, Pfadzahl, Modell-, Seed-
    # und Ziehungsversion, Seed). 64 bit Seed sind kein Identitaetsnachweis.
    calculation_basis = _mc_calculation_basis(
        seed=seed, simulations=simulations, start_year=start_year, goals=goals,
        goal_inflation=goal_inflation_series_bps, stress_multiplier=stress_multiplier,
        crisis_strength=crisis_strength, cost_basis=cost_basis, kernel_inputs=kernel_inputs,
        moment_inputs=[[returns[bucket], vols[bucket]] for bucket in BUCKET_FIELDS],
    )
    return {
        "simulations": simulations,
        "seed": seed,
        # F4: Versionen der Seed-Konstruktion, der Ziehung und des Kerns.
        "seed_scheme": MC_SEED_SCHEME,
        "draw_scheme": MC_DRAW_SCHEME,
        "mc_model_version": MC_KERNEL_MODEL_VERSION,
        "calculation_digest": _mc_calculation_digest(calculation_basis),
        "horizon_years": horizon_years,
        "start_year": start_year,
        "year_labels": [start_year + offset for offset in range(horizon_years + 1)],
        # mcq (H-375 F1): Grundlagen der Anzeige-Rundung (core/mc_precision.py).
        "display_precision": _display_precision(
            simulations,
            {
                "target": target_fan_by_year,
                "current": current_fan_by_year,
                **({"total_target": total_target_fan_by_year, "total_current": total_current_fan_by_year}
                   if has_total_paths else {}),
            },
            kpi_samples={"target": (target_year_one_returns, target_max_drawdowns),
                         "current": (current_year_one_returns, current_max_drawdowns)},
        ),
        # H-321 P1-1/P2-3: Achse als Jahresende und regelmaessige Marken -- dieselbe
        # Quelle wie PDF und Reporting (core.depletion_display), App liest sie.
        "axis_year_labels": fan_axis_year_labels(range(start_year, start_year + horizon_years + 1)),
        "axis_tick_indices": fan_axis_tick_indices(fan_axis_year_labels(range(start_year, start_year + horizon_years + 1))),
        "current_p10_series_rappen": _quantile_series(current_fan_by_year, 0.10),
        "current_p50_series_rappen": _quantile_series(current_fan_by_year, 0.50),
        "current_p90_series_rappen": _quantile_series(current_fan_by_year, 0.90),
        "target_p10_series_rappen": _quantile_series(target_fan_by_year, 0.10),
        "target_p50_series_rappen": _quantile_series(target_fan_by_year, 0.50),
        "target_p90_series_rappen": _quantile_series(target_fan_by_year, 0.90),
        # CCX-P3-FX: weitere Quantile DERSELBEN Pfade fuer den Faecher des
        # Beratungsberichts (eine Simulation fuer App und Bericht; keine
        # Methodik-Aenderung, nur zusaetzliche Auswertung).
        "target_p5_series_rappen": _quantile_series(target_fan_by_year, 0.05),
        "target_p25_series_rappen": _quantile_series(target_fan_by_year, 0.25),
        "target_p75_series_rappen": _quantile_series(target_fan_by_year, 0.75),
        # F23: Total-Vermoegen-Pfade (Gesamtvermoegen, Liabilities mit Lebensluecke).
        # Leer wenn der Aufrufer kein total_summary uebergeben hat.
        "total_current_p10_series_rappen": (
            _quantile_series(total_current_fan_by_year, 0.10) if has_total_paths else []
        ),
        "total_current_p50_series_rappen": (
            _quantile_series(total_current_fan_by_year, 0.50) if has_total_paths else []
        ),
        "total_current_p90_series_rappen": (
            _quantile_series(total_current_fan_by_year, 0.90) if has_total_paths else []
        ),
        "total_target_p10_series_rappen": (
            _quantile_series(total_target_fan_by_year, 0.10) if has_total_paths else []
        ),
        "total_target_p50_series_rappen": (
            _quantile_series(total_target_fan_by_year, 0.50) if has_total_paths else []
        ),
        "total_target_p90_series_rappen": (
            _quantile_series(total_target_fan_by_year, 0.90) if has_total_paths else []
        ),
        "current_annualized_return_p50_bps": _percentile(current_annualized_returns, 0.50),
        "target_annualized_return_p50_bps": _percentile(target_annualized_returns, 0.50),
        # Sprint U-P1 Fix C3: VaR_95 = -(5%-Quantil der Returns), als positive
        # Loss-Zahl (Industriekonvention). Vorher: 95%-Quantil einer auf [0,∞)
        # abgeschnittenen Loss-Verteilung. Bug: wenn <5% der Pfade negativ
        # waren, lieferte das verfaelschte (zu kleine) VaR-Werte, weil viele
        # Loss-Werte exakt 0 waren und das 95%-Quantil somit den Median-Loss
        # statt das echte Tail-Quantil traf.
        "target_var_95_1y_bps": max(0, -_percentile(target_year_one_returns, 0.05)),
        "target_cvar_95_1y_bps": max(0, -_conditional_percentile_average(target_year_one_returns, 0.05, upper_tail=False)),
        "target_loss_probability_1y_pct": _rate_pct(sum(1 for value in target_year_one_returns if value < 0), len(target_year_one_returns)),
        "target_max_drawdown_p50_bps": _percentile(target_max_drawdowns, 0.50),
        # 2026-06-14: IST-Risiko symmetrisch (gleiche MC-Methodik) fuer den
        # zweispaltigen SOLL-vs-IST-Kennzahlenvergleich im Frontend.
        "current_var_95_1y_bps": max(0, -_percentile(current_year_one_returns, 0.05)),
        "current_cvar_95_1y_bps": max(0, -_conditional_percentile_average(current_year_one_returns, 0.05, upper_tail=False)),
        "current_loss_probability_1y_pct": _rate_pct(sum(1 for value in current_year_one_returns if value < 0), len(current_year_one_returns)),
        "current_max_drawdown_p50_bps": _percentile(current_max_drawdowns, 0.50),
        "target_volatility_1y_bps": _stddev_bps(target_year_one_returns),
        "current_volatility_1y_bps": _stddev_bps(current_year_one_returns),
        # K-25a: risikofreier Satz der Sharpe-Ratio = Liquiditaetsrendite der
        # CMA dieses Laufs (kein Festwert), samt Quelle fuer App und PDF.
        **risk_free_reference_from_cma(cma),
        "target_max_drawdown_p95_bps": _percentile(target_max_drawdowns, 0.95),
        # DRAWDOWN-TIME-GRID-001 Nachweis: Methodenkennung, Teilschrittzahl und
        # die Kennzahl auf dem alten Jahresgitter. Damit ist fuer jeden Lauf
        # pruefbar, wie gross die Zeitgitter-Korrektur war, statt dass die
        # Methodenaenderung nur als Zahlensprung erscheint.
        "max_drawdown_model_version": DRAWDOWN_REFINEMENT_MODEL_VERSION,
        "max_drawdown_sub_steps_per_year": target_drawdown_refinement.sub_steps,
        "max_drawdown_bridge_log_volatility_bps": int(
            round(target_drawdown_refinement.log_volatility * 10000)
        ),
        "target_max_drawdown_annual_grid_p50_bps": _percentile(
            target_drawdown_refinement.annual_bps, 0.50
        ),
        "target_max_drawdown_annual_grid_p95_bps": _percentile(
            target_drawdown_refinement.annual_bps, 0.95
        ),
        "current_max_drawdown_annual_grid_p50_bps": _percentile(
            current_drawdown_refinement.annual_bps, 0.50
        ),
        "target_downside_probability_pct": downside_probability_pct,
        # #96 Verzehr/Sequence-of-Returns: Anteil Pfade mit aufgezehrtem Vermoegen
        # vor Horizontende + mittleres Erschoepfungsjahr (None = kein Verzehr-Risiko).
        "target_depletion_probability_pct": target_depletion_probability_pct,
        "target_depletion_median_year": target_depletion_median_year,
        # W4-4: kumuliert je Spalte (Stand Ende Jahr start_year + c - 1), dieselben
        # Pfade -- Verzehr am Planungs- und am Vergleichsjahr (with_longevity_depletion).
        "target_depletion_cumulative_pct_by_column": _depletion_cumulative_pct(target_depletion_offsets, horizon_years + 1),
        "target_depletion_cumulative_paths_by_column": _depletion_cumulative_paths(target_depletion_offsets, horizon_years + 1),  # C-H333-01
        "current_depletion_probability_pct": current_depletion_probability_pct,
        "current_depletion_median_year": current_depletion_median_year,
        "goal_summaries": goal_summaries,
        "current_goal_summaries": current_goal_summaries,
        # mcq2 (A1): Plan-Solvenz derselben Pfade (alle bewerteten Ziele im selben Pfad erreicht).
        "target_plan_solvency": target_plan_solvency,
        "reserve_accounting_basis": RESERVE_ACCOUNTING_BASIS,
        "external_reserve_balance_series_rappen": reserve_balance,
        # A-4: Steuerbasis der Zahlen oben (nur mit Steuervertrag -- ohne
        # bleibt das Ergebnis Schluessel fuer Schluessel wie bisher).
        **(
            {
                "wealth_tax_basis": wealth_tax_contract.basis_id(),
                "wealth_tax_disclosure": wealth_tax_contract.disclosure(),
            }
            if wealth_tax_contract is not None else {}
        ),
        # R-00c: Kostenbasis der Zahlen oben (App, Bericht, PDF lesen sie hier).
        **({"cost_basis": dict(cost_basis)} if isinstance(cost_basis, dict) else {}),
        # H-316: Satz zum Vergleich IST gegen SOLL (eine Quelle fuer App/PDF/Bericht).
        **({"comparison_label": forecast_comparison(cost_basis)["label"]} if isinstance(cost_basis, dict) else {}),
    }
