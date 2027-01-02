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
und dieselbe Quelle wie im Bericht (``_compute_goal_achievement_score``).
Nur wenn sie fuer ein Ziel fehlt (Altbestand/IST, keine Optimizer-Evidenz),
gilt ``success_rate_pct`` der Simulation als Schaetzung
(``success_probability_source = "simulation"``).

mcq2 (CIO-Entscheid 01.01.2027, A1): fuer die gewaehlte Strategie wird die
Optimizer-Evidenz mit dem praezisen Simulationskern nachbewertet
(``reevaluate_achievability`` unten, dieselben Pfade wie der Faecher); gezeigt
wird nur diese Nachbewertung (``success_probability_source = "reevaluation"``).
Der Optimierer bleibt Quelle nur ohne Simulation (Altbestand).
"""

from __future__ import annotations

import math
from typing import Any, Iterable, Mapping

from core.customer_terms import GOAL_NOT_CERTIFIED_NOTE, GOAL_NOT_MEASURED_NOTE, goal_reevaluation_status_note
from core.presentation_rounding import probability_bps  # mcq3 (B8)
from core.goal_metric_contract import (
    GOAL_STATUS_NOT_ASSESSABLE,
    goal_status_display,
    goal_status_from_counts,
    reachable_at_tau,
    simulation_counts,
)
from services.optimizer.goal_attribution import wilson_lower_bound  # mcq2 (A1)

SUCCESS_SOURCE_OPTIMIZER = "optimizer"
SUCCESS_SOURCE_SIMULATION = "simulation"
SUCCESS_SOURCE_REEVALUATION = "reevaluation"  # mcq2 (A1): Nachbewertung der gewaehlten Strategie

# H301-02 (Codex H-301, 22.12.2026): ein Ziel, dessen Faelligkeit nach dem
# Ende der simulierten Pfade liegt, ist NICHT bewertet -- nie 100 %/Score 100/
# Fehlbetrag 0 und nie 0 % als Ersatz. Typisierter Zustand je Zielzeile.
GOAL_EVALUATED = "evaluated"
GOAL_NOT_EVALUATED = "not_evaluated"
NOT_EVALUATED_DUE_AFTER_PATH_END = "due_after_path_end"
GOAL_METRIC_FIELDS = (
    "success_rate_pct", "path_success_rate_pct", "funded_ratio_p50", "median_achievement_pct",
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
        **{name: None for name in GOAL_METRIC_FIELDS if name != "path_success_rate_pct"},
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
                "shortfall_p25_display_step_rappen": row.get("shortfall_p25_display_step_rappen"),
            }
    return out


def report_goal_weight(weight_bps) -> float:
    """Zielgewicht wie im Bericht (AR-2): ``Goal.weight_bps`` roh, <= 0 -> 1."""
    try:
        weight = float(weight_bps or 0)
    except (TypeError, ValueError):
        weight = 0.0
    return weight if weight > 0 else 1.0


def weighted_success_probability(
    pairs: Iterable[tuple[float, float]],
) -> float | None:
    """Gewichtete Erfolgswahrscheinlichkeit 0..1 aus (probability 0..1, Gewicht).
    Einzige Formel fuer Bericht, Cockpit-Kachel (JS-Spiegel ``goalSuccessSummary``,
    dieselbe IEEE-Reihenfolge) und Foundation-Beispiel. mcq4 (N5): Quelle DER
    Anzeige (``format_probability``) und der bps (``probability_bps``)."""
    weighted_sum = 0.0
    weight_total = 0.0
    for probability, weight in pairs:
        weighted_sum += float(probability) * float(weight)
        weight_total += float(weight)
    if weight_total <= 0:
        return None
    return weighted_sum / weight_total


def weighted_success_probability_bps(
    pairs: Iterable[tuple[float, float]],
) -> int | None:
    """bps der gewichteten Erfolgswahrscheinlichkeit -- aus demselben exakten
    Wert wie die Anzeige (mcq3 B8: eine Rundung, HALF_UP)."""
    return probability_bps(weighted_success_probability(pairs))


def goal_items_weighted_success_bps(goal_analysis: Iterable[Mapping]) -> int | None:
    """Dieselbe Kennzahl aus ``goal_analysis``-Zeilen (nach Merge)."""
    pairs = [
        (float(item["success_probability"]), report_goal_weight(item.get("success_weight_bps")))
        for item in goal_analysis or []
        if item.get("success_probability") is not None
    ]
    return weighted_success_probability_bps(pairs)


# ---------------------------------------------------------------------------
# mcq2: Nachbewertung der gewaehlten Strategie
# ---------------------------------------------------------------------------
# mcq2 (CIO-Entscheid 01.01.2027, A1212 A1): eine Quelle je Kundengroesse.
#
# Befund: Die Zieltabelle zeigte die Erfolgswahrscheinlichkeit und den
# Fehlbetrag (P25) des Optimierers (Validierung mit 2'000 Szenarien), der
# Faecher darunter die Simulation mit 20'000 Verlaeufen. Derselbe Begriff trug
# zwei Zahlen (Einkommensbruecke 76 % gegen 80 %, rund 4 Standardfehler), und
# der Genauigkeitssatz unter dem Faecher galt fuer die Zielzahlen nicht.
#
# Regel: Der Optimierer sucht mit seiner eigenen Szenariozahl. Fuer die
# GEWAEHLTE Strategie wird jede Zielzeile mit dem praezisen Simulationskern
# nachbewertet -- dieselben Pfade, derselbe Seed (CRN) und dieselbe Ziehung wie
# Faecher, Verzehr und Median. Angezeigt wird nur diese Nachbewertung, in App,
# Bericht, Anlagestrategie und Reporting gleich:
#
# * Erfolgswahrscheinlichkeit = ``success_paths / sample_paths`` der
#   EINEN Zielmessung der Simulation (``portfolio_engine_mc_simulation.
#   goal_path_measures`` -> ``_monte_carlo_goal_summary`` -> ``_goal_scope_success``
#   fuer Ausgabenziele). Schnittstelle zu #1207
#   (Zielmessung Zahlungsstrom / strikte Rangprioritaet): diese Funktion liest
#   nur Zaehler und Nenner der Simulation; eine neue Zielmessung aendert allein
#   die Erfolgsmaske in ``_goal_scope_success`` bzw.
#   ``_summary_success_mask_and_shortfall_se`` -- hier keine dritte Definition.
# * Untergrenze = einseitige Wilson-Grenze (wie die Optimizer-Zertifizierung)
#   mit n = Pfadzahl (ungewichtet, ESS = n); Status aus derselben Kette
#   (``goal_status_from_counts``).
# * Fehlbetrag P25 = ``pessimistic_shortfall_rappen`` derselben Simulation, mit
#   Rundungsstufe >= 2 SE (``shortfall_p25_display_step_rappen``).
# * Plan-Solvenz = Anteil der Pfade, in denen alle bewerteten Ziele GEMEINSAM
#   finanziert sind, wie die Plan-Zeile des Optimierers: Ausgabenziele auf dem
#   Plan-Pfad (Abfluesse aller Ziele), Vermoegensziele auf dem Plan-Pfad inkl.
#   Reservekonto, Renditeziele mit ihrer Maske
#   (``monte_carlo.target_plan_solvency``, ``_plan_solvency_from_masks``).
#
# Die Optimizer-Werte bleiben in der Zeile (``optimizer_*``) fuer Audit und den
# Hinweis bei knappen Entscheiden: weicht die Einstufung ab, traegt die Zeile
# ``status_reevaluation_note`` (Kundentext aus ``core.customer_terms``).
# Abgeleitete Aussagen folgen dem angezeigten Status (mcq3, B3):
# ``reachable_at_tau`` (dieselbe Regel wie die Optimierer-Zeile, core.goal_metric_contract),
# der Revisionsvorschlag (``goal_revision``; die Optimizer-Evidenz bleibt als
# ``optimizer_goal_revision``) und der limitierende Faktor (``risk_matrix.
# classify_limiting_factor`` auf diesen Zeilen).
# mcq3 (B1, fail-closed): ohne Simulation (gesperrter Faecher: FX-Sperre,
# Mortalitaet, MC_KERNEL_RANGE; Altbestand ohne Pfade) gibt es keine Zielzahl --
# jede bewertbare Zielzeile und die Plan-Solvenz werden «nicht bewertbar» ohne
# Wahrscheinlichkeit und ohne Fehlbetrag (wie die Kennzahlkarten), nie die
# Optimizer-Zahl. Den Grund nennt der Faecher-Hinweis desselben Kanals.

_INDIVIDUAL_SCOPE = "priority_funded"
_JOINT_SCOPE = "joint_plan"
_UNCERTIFIED = (GOAL_STATUS_NOT_ASSESSABLE, "ausserhalb_horizont")


def reevaluated_metric(count: int, n: int, tau: float, outside_horizon: bool = False) -> dict[str, Any]:
    """Wahrscheinlichkeit, Wilson-Untergrenze und Status aus Zaehler/Nenner."""
    # Dieselbe einseitige Wilson-Grenze wie die Optimizer-Zertifizierung
    # (services.optimizer.certification, ueber goal_attribution re-exportiert).
    probability = count / n
    lower = wilson_lower_bound(probability, n)
    return {
        "probability": probability,
        "lower_confidence_bound": lower,
        "effective_sample_size": float(n),
        "status": goal_status_from_counts(probability=probability, lower_bound=lower, tau=float(tau),
                                          n_paths=n, outside_horizon=outside_horizon),
    }


def _tau(row: Mapping[str, Any]) -> float | None:
    try:
        tau = float(row.get("tau"))
    except (TypeError, ValueError):
        return None
    return tau if 0.0 <= tau <= 1.0 else None


def _overlay(row: Mapping[str, Any], count: int, n: int) -> dict[str, Any]:
    tau = _tau(row)
    if tau is None:
        return dict(row)
    metric = reevaluated_metric(count, n, tau)
    optimizer_status = str(row.get("status") or "")
    shown = goal_status_display(metric["status"])
    out = {
        **row,
        "optimizer_probability": row.get("probability"),
        "optimizer_lower_confidence_bound": row.get("lower_confidence_bound"),
        "optimizer_effective_sample_size": row.get("effective_sample_size"),
        "optimizer_status": optimizer_status or None,
        **metric,
        **shown,
        "probability_source": SUCCESS_SOURCE_REEVALUATION,
        "probability_n_paths": n,
        "success_paths": count,
        "status_reevaluation_note": None,
    }
    if optimizer_status and optimizer_status != metric["status"]:
        out["status_reevaluation_note"] = goal_reevaluation_status_note(
            goal_status_display(optimizer_status)["status_label"], shown["status_label"], n)
    return _derived_from_shown_status(out, row)


def _derived_from_shown_status(out: dict[str, Any], row: Mapping[str, Any]) -> dict[str, Any]:
    """mcq3 (B3): abgeleitete Aussagen der Zeile lesen den ANGEZEIGTEN Status.

    * ``reachable_at_tau``: dieselbe Regel wie beim Optimierer
      (``core.goal_metric_contract.reachable_at_tau``: Untergrenze >= tau UND Status
      «erreichbar»), auf den angezeigten Werten.
    * ``goal_revision.revision_suggested``: Vorschlag nur, wenn der Screen ihn
      belegt UND der angezeigte Status das Ziel als nicht sicher erreicht
      ausweist («knapp»/«nicht erreichbar»). Ein Vorschlag neben «erreichbar»
      widerspraeche der Zeile; ohne Screen-Beleg behauptet Ares nie «mit den
      geprueften Allokationen nicht erreicht» (der Satz haengt am Screen).
      Die Optimizer-Evidenz bleibt unveraendert als ``optimizer_goal_revision``
      (Grundlage der Berater-Entscheidung, ``goal_revision_decision``)."""
    if "reachable_at_tau" in row:
        out["reachable_at_tau"] = reachable_at_tau(out)
    revision = row.get("goal_revision")
    if isinstance(revision, Mapping):
        suggested = bool(revision.get("revision_suggested")) and out.get("status") in ("knapp", "nicht_erreichbar")
        out["optimizer_goal_revision"] = dict(revision)
        out["goal_revision"] = {**revision, "revision_suggested": suggested}
    return out


# mcq4 (N3): Gruende einer Zeile ohne Zahl (Feld ``reevaluation_unavailable_reason``).
REEVALUATION_NO_SIMULATION = "no_simulation"
REEVALUATION_NO_GOAL_MEASUREMENT = "no_goal_measurement"
REEVALUATION_UNCERTIFIED = "uncertified"  # H-399 D6: Zeile ohne Zertifikat
_REEVALUATION_NOTES = {REEVALUATION_NO_GOAL_MEASUREMENT: GOAL_NOT_MEASURED_NOTE,
                       REEVALUATION_UNCERTIFIED: GOAL_NOT_CERTIFIED_NOTE}


def _without_simulation(row: Mapping[str, Any], reason: str = REEVALUATION_NO_SIMULATION) -> dict[str, Any]:
    """mcq3 (B1): Zielzeile ohne Simulation -- keine Zahl, kein Fehlbetrag,
    Status «nicht bewertbar» (fail-closed wie die Kennzahlkarten); die
    Optimizer-Werte bleiben nur als ``optimizer_*`` (Audit). mcq4 (N3): auch bei
    vorhandener Simulation ohne gezaehlte Messung dieses Ziels
    (``REEVALUATION_NO_GOAL_MEASUREMENT``) -- dann traegt die Zeile den Grund
    als Kundentext (``GOAL_NOT_MEASURED_NOTE``); den Grund einer gesperrten
    Simulation nennt der Faecher-Hinweis desselben Kanals."""
    out = {
        **row,
        "optimizer_probability": row.get("probability"),
        "optimizer_lower_confidence_bound": row.get("lower_confidence_bound"),
        "optimizer_status": str(row.get("status") or "") or None,
        "probability": None,
        "lower_confidence_bound": None,
        **goal_status_display(GOAL_STATUS_NOT_ASSESSABLE),
        "probability_source": None,
        "reevaluation_unavailable": True,
        "reevaluation_unavailable_reason": reason,
        "status_reevaluation_note": _REEVALUATION_NOTES.get(reason),
    }
    if "shortfall_p25_rappen" in row:
        out.update({"optimizer_shortfall_p25_rappen": row.get("shortfall_p25_rappen"),
                    "shortfall_p25_rappen": None, "shortfall_p25_display_step_rappen": None})
    return _derived_from_shown_status(out, row)


def reevaluate_achievability(rows: Iterable[Mapping[str, Any]] | None,
                             monte_carlo: Mapping[str, Any] | None) -> list[dict]:
    """Optimizer-Zeilen (kanonisch oder frisch beim Generate) -> angezeigte Zeilen.

    Nur bewertbare zielindividuelle Zeilen (Status nicht «nicht bewertbar»,
    nicht ausserhalb des Horizonts, mit tau) und die Plan-Solvenz werden
    nachbewertet; Altbewertungen bleiben unveraendert. Ohne Simulation (Faecher
    gesperrt: ``monte_carlo`` None) fail-closed: zielindividuelle Zeilen und
    Plan-Solvenz ohne Zahl (``_without_simulation``). mcq4 (N3): mit Simulation
    ebenso JEDE zertifizierte Zielzeile ohne gezaehlte Messung (keine bzw. leere
    ``goal_summaries``, fehlende goal_id, Zeile ohne Zaehler): «nicht bewertbar»
    mit Grund, nie still die Optimierer-Zahl und nie ein gemischter Score. Idempotent."""
    rows = [dict(row) for row in rows or [] if isinstance(row, Mapping)]
    if not rows:
        return rows
    if not isinstance(monte_carlo, Mapping):
        return [row if "probability_source" in row
                or str(row.get("evaluation_scope") or "") not in (_INDIVIDUAL_SCOPE, _JOINT_SCOPE)
                else _without_simulation(row) for row in rows]
    mc = monte_carlo
    summaries = {str(item.get("goal_id")): item for item in mc.get("goal_summaries") or []
                 if isinstance(item, Mapping) and item.get("goal_id") is not None}
    out: list[dict] = []
    for row in rows:
        scope = str(row.get("evaluation_scope") or "")
        if "probability_source" in row:  # schon nachbewertet (idempotent)
            out.append(row)
        elif scope == _INDIVIDUAL_SCOPE:
            counts = simulation_counts(summaries.get(str(row.get("goal_id") or "")))
            # Zertifiziert = kanonische Zeile mit bewertbarem Status (der M-3-Payload
            # setzt «nicht bewertbar» bei fehlender Evidenz) bzw. die frische
            # Optimizer-Zeile beim Generate (Status des Optimierers).
            certified = str(row.get("status") or "") not in _UNCERTIFIED and _tau(row) is not None
            if row.get("outside_simulation_horizon") or str(row.get("status") or "") == "ausserhalb_horizont":
                out.append(row)
                continue
            if not certified:  # H-399 D6: nie die Optimierer-Zahl neben Simulationszahlen
                out.append(_without_simulation(row, REEVALUATION_UNCERTIFIED))
                continue
            if counts is None:  # mcq4 (N3): Simulation ohne gezaehlte Messung dieses Ziels
                unmeasured = _without_simulation(row, REEVALUATION_NO_GOAL_MEASUREMENT)
                summary = summaries.get(str(row.get("goal_id") or ""))
                if isinstance(summary, Mapping) and summary.get("evaluation_status") == GOAL_NOT_EVALUATED:
                    # Faelligkeit nach dem Pfadende: der Grund der Simulation, nicht «keine Messung».
                    unmeasured.update(reevaluation_unavailable_reason=str(summary.get("not_evaluated_reason") or GOAL_NOT_EVALUATED),
                                      status_reevaluation_note=summary.get("evaluation_note") or unmeasured["status_reevaluation_note"])
                out.append(unmeasured)
                continue
            overlaid = _overlay(row, *counts)
            summary = summaries[str(row.get("goal_id"))]
            if "shortfall_p25_rappen" in row and row.get("shortfall_p25_rappen") is not None:
                overlaid.update({
                    "optimizer_shortfall_p25_rappen": row.get("shortfall_p25_rappen"),
                    "shortfall_p25_rappen": max(0, int(summary.get("pessimistic_shortfall_rappen") or 0)),
                    "shortfall_reference_rappen": summary.get("shortfall_reference_rappen"),
                    "shortfall_p25_display_step_rappen": summary.get("shortfall_p25_display_step_rappen"),
                })
            out.append(overlaid)
        elif scope == _JOINT_SCOPE:
            out.append(_reevaluate_plan_row(row, mc.get("target_plan_solvency")))
        else:
            out.append(row)
    return out


def _reevaluate_plan_row(row: dict, plan: Any) -> dict:
    """Plan-Solvenz derselben Pfade; passen die Ziele nicht zur Optimizer-Zeile,
    gibt es keinen Wert (nie die Zahl einer anderen Zielmenge). mcq3 (B6): ohne
    Plan-Solvenz der Simulation ebenso (nie die Optimizer-Zahl neben
    nachbewerteten Zielzeilen)."""
    plan = plan if isinstance(plan, Mapping) else {}
    counts = simulation_counts({"success_paths": plan.get("success_paths"), "sample_paths": plan.get("sample_paths")})
    goal_ids = sorted(str(g) for g in row.get("goal_ids") or [])
    if counts is None or goal_ids != sorted(str(g) for g in plan.get("goal_ids") or []):
        return _without_simulation(row)
    return _overlay(row, *counts)


def reevaluated_success_sources(rows: Iterable[Mapping[str, Any]] | None) -> dict[str, str]:
    """goal_id -> Quelle der angezeigten Erfolgs-Wkt. (nur nachbewertete Zeilen)."""
    return {str(row.get("goal_id")): SUCCESS_SOURCE_REEVALUATION for row in rows or []
            if isinstance(row, Mapping) and row.get("probability_source") == SUCCESS_SOURCE_REEVALUATION
            and row.get("goal_id") is not None}


__all__ = [
    "GOAL_EVALUATED",
    "GOAL_NOT_EVALUATED",
    "NOT_EVALUATED_DUE_AFTER_PATH_END",
    "due_after_path_end",
    "goal_due_column",
    "not_evaluated_summary",
    "summary_is_not_evaluated",
    "SUCCESS_SOURCE_OPTIMIZER",
    "SUCCESS_SOURCE_REEVALUATION",
    "SUCCESS_SOURCE_SIMULATION",
    "canonical_shortfall_by_goal",
    "reevaluate_achievability",
    "reevaluated_metric",
    "reevaluated_success_sources",
    "canonical_success_by_goal",
    "goal_items_weighted_success_bps",
    "report_goal_weight",
    "weighted_success_probability",
    "weighted_success_probability_bps",
]
