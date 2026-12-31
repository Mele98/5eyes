"""GOAL-STATUS-BY-SUCCESS-001: Erfolgswahrscheinlichkeit je Ziel (Kennzahl).

P5c / N-930-01 (CTO 2026-11-21): Der Zielstatus kommt NICHT mehr von hier.
Einzige Quelle ist der M-3-Status (``core/goal_metric_contract.py``,
``GOAL_STATUS_DISPLAY``); die Ampel 70/45 und die Statuswoerter
``On Track``/``Pruefen``/``Gefaehrdet`` sind entfallen. Der Rest dieses
Docstrings beschreibt die Vorgeschichte der Kennzahl.

Seit #654 ist die Erfolgswahrscheinlichkeit (Anteil der simulierten
Verlaeufe, in denen ein Ziel vollstaendig erreicht wird) die EINE
Primaerkennzahl mit der Ampel 70/45 (>= 70 % gut, 45-69 % knapp,
< 45 % kritisch). Der Ziel-Status in ``goal_analysis`` /
``current_goal_analysis`` beruhte bis dahin auf dem Mischwert
``achievement_score`` (alpha * Erfolgsquote + (1 - alpha) * Deckungsgrad,
B5). Folge: ein Ziel mit 30 % Erfolgswahrscheinlichkeit, aber hohem
Median-Deckungsgrad, konnte "On Track" heissen, waehrend dieselbe Zeile in
der Ampel "kritisch" zeigte.

Die Statuswoerter ``On Track`` / ``Pruefen`` / ``Gefaehrdet`` bleiben
unveraendert: sie sind Teil des Backend-Vertrags (``GoalAnalysisResponse.
status``; der Monolith uebersetzt sie in ``goalTimingLabel`` und in der
Ziel-Liste). Geaendert ist nur die Berechnungsgrundlage. Zuordnung zur
Ampel: On Track = gut, Pruefen = knapp, Gefaehrdet = kritisch.

``achievement_score`` (Mischwert) bleibt als eigenes Feld erhalten, traegt
aber keinen Status mehr.

EINE Quelle (CIO-Entscheid zu #667): kanonisch ist die priorisierte, vom
Optimizer publizierte Erfolgswahrscheinlichkeit (``goal_achievability``,
``evaluation_scope=priority_funded``) -- seit #659 im Scope des Objectives
und dieselbe Quelle wie im Bericht (``_compute_goal_achievement_score_bps``).
Nur wenn sie fuer ein Ziel fehlt (Altbestand/IST, keine Optimizer-Evidenz),
gilt ``success_rate_pct`` der Simulation als Schaetzung
(``success_probability_source = "simulation"``).
"""

from __future__ import annotations

import math
from fractions import Fraction
from typing import Iterable, Mapping

from core.presentation_rounding import exact_ratio, share_probability_bps

SUCCESS_SOURCE_OPTIMIZER = "optimizer"
SUCCESS_SOURCE_SIMULATION = "simulation"

# H301-02 (Codex H-301, 22.12.2026): ein Ziel, dessen Faelligkeit nach dem
# Ende der simulierten Pfade liegt, ist NICHT bewertet -- nie 100 %/Score 100/
# Fehlbetrag 0 und nie 0 % als Ersatz. Typisierter Zustand je Zielzeile.
GOAL_EVALUATED = "evaluated"
GOAL_NOT_EVALUATED = "not_evaluated"
NOT_EVALUATED_DUE_AFTER_PATH_END = "due_after_path_end"
GOAL_METRIC_FIELDS = (
    "success_rate_pct", "path_success_rate_pct", "success_rate_bps", "path_success_rate_bps",  # H-358 w4g5
    "funded_ratio_p50", "median_achievement_pct",
    "pessimistic_shortfall_rappen", "projected_value_p10_rappen", "projected_value_p25_rappen",
    "projected_value_p50_rappen", "projected_value_p90_rappen", "score",
)
_UNDATED_GOAL_TYPES = ("Renditeziel", "Maximierung")
_RECURRING_GOAL_TYPES = ("Wiederkehrende_Ausgabe", "Pensionsausgabe")


def goal_due_column(goal_type, target_date, goal_horizon_years, start_year, start_date=None) -> int | None:
    """Pfadspalte der (ersten) Faelligkeit (Spalte t = Ende Kalenderjahr
    start_year+t-1), OHNE Begrenzung auf den Pfad; ``None`` ohne Bezug.
    Wiederkehrende Stroeme: erste Faelligkeit (``start_date``); ein Strom, der
    im Pfad beginnt, ist teilweise bewertet (Offenlegung im MC-Kanal)."""
    if str(goal_type or "") in _UNDATED_GOAL_TYPES:
        return None
    if str(goal_type or "") in _RECURRING_GOAL_TYPES:
        text = str(start_date or "").strip()
        return int(text[:4]) - int(start_year) + 1 if len(text) >= 4 and text[:4].isdigit() else None
    text = str(target_date or "").strip()
    if len(text) >= 4 and text[:4].isdigit():
        return int(text[:4]) - int(start_year) + 1
    try:
        years = int(goal_horizon_years or 0)
    except (TypeError, ValueError):
        return None
    return years if years > 0 else None


def due_after_path_end(goal_type, target_date, goal_horizon_years, start_year, path_horizon_years,
                       start_date=None) -> bool:
    """True, wenn die Faelligkeit hinter der letzten simulierten Spalte liegt."""
    column = goal_due_column(goal_type, target_date, goal_horizon_years, start_year, start_date)
    return column is not None and column > int(path_horizon_years or 0)


def not_evaluated_note(start_year, path_horizon_years) -> str:
    end_year = int(start_year) + int(path_horizon_years or 0) - 1
    return f"Nicht bewertet: Fälligkeit liegt nach dem Ende der Simulation ({end_year})."


def not_evaluated_summary(goal_id, label, years, start_year, path_horizon_years) -> dict:
    """MC-Zielzeile ohne Messung: alle Kennzahlen ``None``, Grund typisiert."""
    return {
        "goal_id": goal_id, "label": label, "years": int(years),
        **{name: None for name in GOAL_METRIC_FIELDS if name not in ("path_success_rate_pct", "path_success_rate_bps")},
        "evaluation_note": not_evaluated_note(start_year, path_horizon_years),
        "evaluation_status": GOAL_NOT_EVALUATED,
        "not_evaluated_reason": NOT_EVALUATED_DUE_AFTER_PATH_END,
    }


def summary_is_not_evaluated(summary: Mapping, goal: Mapping, monte_carlo: Mapping | None) -> bool:
    """Gespeicherte/importierte Zielzeile: ausdruecklich nicht bewertet ODER
    Altbestand ohne Status, dessen Faelligkeit hinter dem Pfadende liegt."""
    status = summary.get("evaluation_status")
    if status:
        return status == GOAL_NOT_EVALUATED
    mc = monte_carlo or {}
    if mc.get("start_year") is None or mc.get("horizon_years") is None:
        return False
    return due_after_path_end(
        goal.get("goal_type"), goal.get("target_date"), goal.get("horizon_years"),
        mc["start_year"], mc["horizon_years"], goal.get("start_date"),
    )


def _individual_goal_rows(achievability: Iterable[Mapping] | None) -> list[Mapping]:
    """Zielindividuelle Optimizer-Zeilen (ohne Plan-Solvenz/Altbewertungen)."""
    from services.optimizer.goal_attribution import (
        is_individual_goal_row,
        split_goal_achievability,
    )

    rows, _plan = split_goal_achievability(achievability or [])
    return [row for row in rows if is_individual_goal_row(row)]


def canonical_success_by_goal(achievability: Iterable[Mapping] | None) -> dict[str, float]:
    """goal_id -> priorisierte Erfolgswahrscheinlichkeit (0..1) aus der
    Optimizer-Evidenz. Plan-Solvenz und Altbewertungen ohne Scope zaehlen
    nicht (keine zielindividuelle Evidenz)."""
    out: dict[str, float] = {}
    for row in _individual_goal_rows(achievability):
        # H301-02: "ausserhalb Horizont" ist keine Messung (die 0 der Zeile
        # ist eine Konvention) -> keine Erfolgs-Wkt., nie 0 % als Ersatz.
        if row.get("outside_simulation_horizon") or row.get("status") == "ausserhalb_horizont":
            continue
        goal_id = str(row.get("goal_id") or "")
        try:
            probability = float(row.get("probability"))
        except (TypeError, ValueError):
            continue
        if goal_id and math.isfinite(probability):
            out[goal_id] = max(0.0, min(1.0, probability))
    return out


def canonical_shortfall_by_goal(achievability: Iterable[Mapping] | None) -> dict[str, dict]:
    """H-310c (7.5): goal_id -> Fehlbetrag P25 der Optimierer-Zeile (dieselben
    Pfade wie ``canonical_success_by_goal``). Nur Zeilen, die den Fehlbetrag
    mitfuehren (Altbestand: kein Eintrag)."""
    out: dict[str, dict] = {}
    for row in _individual_goal_rows(achievability):
        if "shortfall_p25_rappen" not in row:
            continue
        goal_id = str(row.get("goal_id") or "")
        if goal_id:
            out[goal_id] = {
                "shortfall_p25_rappen": row.get("shortfall_p25_rappen"),
                "shortfall_reference_rappen": row.get("shortfall_reference_rappen"),
            }
    return out


def report_goal_weight(weight_bps) -> float:
    """Zielgewicht wie im Bericht (AR-2): ``Goal.weight_bps`` roh, <= 0 -> 1."""
    try:
        weight = float(weight_bps or 0)
    except (TypeError, ValueError):
        weight = 0.0
    return weight if weight > 0 else 1.0


def weighted_success_probability_bps(
    pairs: Iterable[tuple[float, float]],
) -> int | None:
    """Gewichtete Erfolgswahrscheinlichkeit in bps aus (probability 0..1,
    Gewicht). Einzige Formel fuer Bericht, Cockpit-Kachel (JS-Spiegel
    ``goalSuccessSummary``) und Foundation-Beispiel."""
    # H-365 N-c1: exakt als Bruch (Dezimalform jedes Werts, wie probability_bps)
    # und dieselbe Regel wie jede Zeile (half-up, nur exakt 0/1 ergibt 0/10000,
    # Halbstelle treu) -- vorher Float-Summe und Banker's Rounding ohne Clamp:
    # eine Zeile «> 99 %» ergab im Kopf «100 %».
    weighted_sum = Fraction(0)
    weight_total = Fraction(0)
    for probability, weight in pairs:
        p, w = exact_ratio(probability), exact_ratio(weight)
        if p is None or w is None:
            continue
        p_f = min(Fraction(1), max(Fraction(0), Fraction(*p)))
        w_f = Fraction(*w)
        weighted_sum += p_f * w_f
        weight_total += w_f
    if weight_total <= 0:
        return None
    mean = weighted_sum / weight_total
    return share_probability_bps(mean.numerator, mean.denominator)


def goal_items_weighted_success_bps(goal_analysis: Iterable[Mapping]) -> int | None:
    """Dieselbe Kennzahl aus ``goal_analysis``-Zeilen (nach Merge)."""
    pairs = [
        (float(item["success_probability"]), report_goal_weight(item.get("success_weight_bps")))
        for item in goal_analysis or []
        if item.get("success_probability") is not None
    ]
    return weighted_success_probability_bps(pairs)


__all__ = [
    "GOAL_EVALUATED",
    "GOAL_NOT_EVALUATED",
    "NOT_EVALUATED_DUE_AFTER_PATH_END",
    "due_after_path_end",
    "goal_due_column",
    "not_evaluated_summary",
    "summary_is_not_evaluated",
    "SUCCESS_SOURCE_OPTIMIZER",
    "SUCCESS_SOURCE_SIMULATION",
    "canonical_shortfall_by_goal",
    "canonical_success_by_goal",
    "goal_items_weighted_success_bps",
    "report_goal_weight",
    "weighted_success_probability_bps",
]
