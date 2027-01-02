"""H301-02 (Codex H-301, 22.12.2026): Ziel mit Faelligkeit nach Pfadende.

Simulation 2026-2030, Vermoegensziel 2099: vorher 100 %, Score 100,
Fehlbetrag 0 ohne Hinweis (Spalte am Pfadende als Ersatz gemessen). Jetzt
"nicht bewertet" mit typisiertem Grund -- nie 100 % und nie 0 % als Ersatz.
Regression auch fuer den Reload-/Import-Pfad (_merge_goal_analysis_with_
monte_carlo) und alte gespeicherte Zeilen ohne Status.
"""
from __future__ import annotations

import pytest

from services.goal_success_status import canonical_success_by_goal
from services.portfolio_engine_payload import (
    _build_mandate_score,
    _merge_goal_analysis_with_monte_carlo,
)
from schemas.allocation import GoalAnalysisResponse, MonteCarloGoalSummaryResponse

from test_goals_conditional_probability_mc_path import _conditional_expense_goal, _summary_for

_METRICS = ("success_rate_pct", "funded_ratio_p50", "median_achievement_pct",
            "pessimistic_shortfall_rappen", "projected_value_p50_rappen", "score")


def _wealth_goal(target_date):
    goal = _conditional_expense_goal(None)
    goal.goal_type = "Vermoegensziel"
    goal.target_wealth_rappen = 2_400_000
    goal.target_date = target_date
    return goal


def test_goal_inside_path_is_measured():
    summary = _summary_for(_wealth_goal("2027-06-01"))
    assert summary["success_rate_pct"] == 100
    assert summary["evaluation_status"] == "evaluated"
    assert summary["not_evaluated_reason"] is None


@pytest.mark.parametrize("goal_type", ["Vermoegensziel", "Kapitalerhalt", "Einmalige_Ausgabe"])
def test_goal_due_after_path_end_is_not_evaluated(goal_type):
    goal = _wealth_goal("2099-06-01")
    goal.goal_type = goal_type
    summary = _summary_for(goal)
    assert summary["evaluation_status"] == "not_evaluated"
    assert summary["not_evaluated_reason"] == "due_after_path_end"
    for name in _METRICS:
        assert summary[name] is None, (name, summary)
    assert summary["evaluation_note"] == (
        "Nicht bewertet: Fälligkeit liegt nach dem Ende der Simulation (2030)."
    )
    # API-Vertrag: das Antwortschema akzeptiert die nicht bewertete Zeile.
    assert MonteCarloGoalSummaryResponse(**summary).success_rate_pct is None


def test_last_simulated_year_is_still_measured():
    """Grenzfall: Faelligkeit im letzten Pfadjahr (Ende 2030) ist messbar."""
    assert _summary_for(_wealth_goal("2030-12-31"))["evaluation_status"] == "evaluated"
    assert _summary_for(_wealth_goal("2031-01-01"))["evaluation_status"] == "not_evaluated"


def _analysis_row(target_date="2099-06-01", **extra):
    return {
        "goal_id": "cond-1", "label": "Ziel", "goal_type": "Vermoegensziel", "goal_scope": "advisory",
        "rank": 1, "weight_bps": 10000, "target_amount_rappen": 2_400_000,
        "projected_value_rappen": 0, "achievement_score": 0, "status": "nicht_bewertbar",
        "start_date": None, "target_date": target_date, "horizon_years": 5, "hardness": "Primaer",
        **extra,
    }


def test_merge_carries_not_evaluated_without_substitute_numbers():
    mc = {"start_year": 2026, "horizon_years": 5, "goal_summaries": [_summary_for(_wealth_goal("2099-06-01"))]}
    (row,) = _merge_goal_analysis_with_monte_carlo([_analysis_row()], mc)
    assert row["evaluation_status"] == "not_evaluated"
    assert row["not_evaluated_reason"] == "due_after_path_end"
    for name in ("success_rate_pct", "path_success_rate_pct", "median_achievement_pct",
                 "pessimistic_shortfall_rappen", "achievement_score", "success_probability_pct"):
        assert row.get(name) is None, (name, row)
    GoalAnalysisResponse(**row)


def test_legacy_stored_summary_without_status_is_not_evaluated_on_reload():
    """Alte gespeicherte/importierte Zeile: 100 %/Score 100/Fehlbetrag 0 ohne
    Status, Ziel 2099 hinter Pfadende 2030 -> nicht als bewertet zeigen."""
    legacy = {"goal_id": "cond-1", "label": "Ziel", "years": 5, "success_rate_pct": 100,
              "funded_ratio_p50": 1.5, "median_achievement_pct": 100, "pessimistic_shortfall_rappen": 0,
              "projected_value_p10_rappen": 1, "projected_value_p50_rappen": 1,
              "projected_value_p90_rappen": 1, "score": 100, "evaluation_note": None}
    mc = {"start_year": 2026, "horizon_years": 5, "goal_summaries": [legacy]}
    (row,) = _merge_goal_analysis_with_monte_carlo([_analysis_row()], mc)
    assert row["evaluation_status"] == "not_evaluated"
    assert row["success_rate_pct"] is None and row["achievement_score"] is None
    assert row.get("success_probability_pct") is None
    # dieselbe Altzeile mit Ziel im Pfad bleibt bewertet
    (inside,) = _merge_goal_analysis_with_monte_carlo([_analysis_row("2028-06-01")], mc)
    assert inside["evaluation_status"] == "evaluated" and inside["success_rate_pct"] == 100


def test_not_evaluated_goal_is_not_averaged_as_zero():
    rows = [
        {**_analysis_row("2028-01-01"), "achievement_score": 80, "evaluation_status": "evaluated"},
        {**_analysis_row(), "achievement_score": None, "evaluation_status": "not_evaluated"},
    ]
    assert _build_mandate_score(rows)["weighted_score"] == 80


def test_optimizer_outside_horizon_row_is_no_success_probability():
    rows = [{"goal_id": "g1", "probability": 0.0, "status": "ausserhalb_horizont",
             "outside_simulation_horizon": True, "evaluation_scope": "priority_funded"}]
    assert canonical_success_by_goal(rows) == {}


def test_recurring_stream_uses_first_due_date():
    from services.goal_success_status import due_after_path_end, summary_is_not_evaluated

    assert due_after_path_end("Wiederkehrende_Ausgabe", "2099-12-31", None, 2026, 5, "2027-01-01") is False
    assert due_after_path_end("Wiederkehrende_Ausgabe", "2099-12-31", None, 2026, 5, "2040-01-01") is True
    assert due_after_path_end("Renditeziel", "2099-12-31", None, 2026, 5) is False
    assert summary_is_not_evaluated({"evaluation_status": "evaluated"}, _analysis_row(), {"start_year": 2026, "horizon_years": 5}) is False


# ---------------------------------------------------------------------------
# Classic-App: Anzeige (node, echte Funktionsquelle)
# ---------------------------------------------------------------------------
import json as _json
import re as _re
import shutil as _shutil
import subprocess as _subprocess
from pathlib import Path as _Path

_FRONTEND = _Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend"


def _function_source(text: str, name: str) -> str:
    match = _re.search(r"function " + _re.escape(name) + r"\s*\(", text)
    assert match, name
    depth, i = 0, text.index("{", match.end())
    for j in range(i, len(text)):
        depth += {"{": 1, "}": -1}.get(text[j], 0)
        if depth == 0:
            return text[match.start():j + 1]
    raise AssertionError(name)


_STUBS = (
    "var escapeHtml=function(s){return String(s==null?'':s);};"
    "var formatRappen=function(r){return 'CHF '+Math.round(Number(r||0)/100);};"
    "var fmtProbPct=function(v){return Math.round(Number(v))+' %';};"
    "var fmtProb=function(p){return p==null?'\u2014':Math.round(p*100)+' %';};"  # mcq4 (N5)
    "var GOAL_SUCCESS_PROBABILITY_TOOLTIP='t';"
    "var engineRuntimeInfoBox=function(t){return t;};"
    "var goalStatusView=function(){return {tone:'x'};};var goalAmpelLegendHtml=function(){return '';};"
    "var renderForecastFeeScopeNotes=function(){};var FORECAST_FEE_SCOPE_NOTE='';"  # nur in der Integration
    "var forecastFeeScopeNote=function(){return FORECAST_FEE_SCOPE_NOTE;};"  # R-00c: Kostenbasis-Text
)


@pytest.mark.skipif(_shutil.which("node") is None, reason="node nicht verfuegbar")
def test_classic_app_shows_not_evaluated_instead_of_numbers():
    main09 = (_FRONTEND / "ares-main-09.js").read_text(encoding="utf-8")
    integrity = (_FRONTEND / "goal-analysis-integrity.js").read_text(encoding="utf-8")
    not_evaluated = _summary_for(_wealth_goal("2099-06-01"))
    mc = {"goal_summaries": [not_evaluated]}
    row = {"goal_id": "cond-1", "label": "Ziel", "evaluation_status": "not_evaluated",
           "evaluation_note": not_evaluated["evaluation_note"], "path_success_rate_pct": None,
           "median_achievement_pct": None, "pessimistic_shortfall_rappen": None}
    script = (
        _STUBS + _function_source(main09, "buildMonteCarloGoalsHtml") + ";"
        + _function_source(integrity, "goalSuccessProbability") + ";"
        + _function_source(integrity, "renderGoalAchievementSollIst") + ";"
        + "var el={style:{}};var document={getElementById:function(){return el;}};"
        + f"var mcHtml=buildMonteCarloGoalsHtml({_json.dumps(mc)});"
        + f"renderGoalAchievementSollIst({{goal_analysis:[{_json.dumps(row)}],current_goal_analysis:[{_json.dumps(row)}]}});"
        + "console.log(JSON.stringify({mc:mcHtml,table:el.innerHTML}));"
    )
    proc = _subprocess.run(["node", "-e", script], capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, proc.stderr[-2000:]
    out = _json.loads(proc.stdout)
    assert "Nicht bewertet: Fälligkeit liegt nach dem Ende der Simulation (2030)." in out["mc"]
    assert "Erfolgs-Wkt." not in out["mc"] and "100 %" not in out["mc"] and "0 %" not in out["mc"]
    assert "(nicht bewertet)" in out["table"]
    assert "0 %" not in out["table"] and "100 %" not in out["table"]


# ---------------------------------------------------------------------------
# PDF: SOLL/IST-Zielvergleich und Zielzeile des Beratungsberichts
# ---------------------------------------------------------------------------


def _cell_text(cell) -> str:
    return getattr(cell, "text", None) or str(cell)


def test_pdf_goal_comparison_says_not_evaluated_never_zero():
    from services.pdf.components.sollist_vergleich import make_sollist_goal_comparison_table

    row = {"goal_id": "g-1", "label": "Ziel 2099", "median_achievement_pct": None,
           "evaluation_status": "not_evaluated"}
    table = make_sollist_goal_comparison_table([row], [row])[0]
    cells = [_cell_text(c) for c in table._cellvalues[1]]
    assert cells[1:] == ["nicht bewertet", "nicht bewertet"], cells


def test_pdf_report_goal_row_outside_horizon_says_not_evaluated():
    from services.pdf.components.advisory_palette import make_advisory_styles
    from services.pdf.documents.advisory_report import _goals_table

    goals = [{"label": "Ziel 2099", "goal_type": "Vermoegensziel", "hardness": "hart",
              "target_date": "2099-06-01", "target_amount_rappen": 8_000_000, "goal_id": "g1",
              "status": "ausserhalb_horizont", "probability_bps": None, "outside_simulation_horizon": True}]
    table = _goals_table(goals, make_advisory_styles())
    row = [_cell_text(c) for c in table._cellvalues[1]]
    assert row[-1] == "nicht bewertet", row
