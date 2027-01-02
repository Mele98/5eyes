"""GOAL-STATUS-BY-SUCCESS-001: Cockpit-Kachel folgt der Erfolgswahrscheinlichkeit,
nicht dem Mischwert ``achievement_score``.

P5c / N-930-01 (CTO 2026-11-21): Der Zielstatus kommt NICHT mehr aus der
Erfolgswahrscheinlichkeit (Ampel 70/45 entfallen), sondern ausschliesslich aus
dem M-3-Status der kanonischen Zielzeile; ohne M-3 "nicht_bewertbar". Die Tests
unten sind entsprechend umgestellt (Gegenprobe: alter Code -> rot).

Backend: ``_merge_goal_analysis_with_monte_carlo`` leitete ``status`` aus
``summary["score"]`` (alpha * Erfolgsquote + (1 - alpha) * Deckungsgrad) ab.
Ein Ziel mit 30 % Erfolgswahrscheinlichkeit und hohem Median-Deckungsgrad
hiess "On Track", obwohl die Ampel derselben Zeile "kritisch" zeigt.

CIO-Entscheid zu #667 (EINE Quelle): kanonisch ist die priorisierte,
vom Optimizer publizierte Erfolgswahrscheinlichkeit (``goal_achievability``,
``priority_funded``) -- dieselbe Quelle wie der Bericht. Nur ohne
Optimizer-Evidenz faellt alles auf ``success_rate_pct`` der Simulation zurueck
("Schaetzung aus Simulation").

Monolith: Kachel ``sr-goal-score`` mittelte ``achievement_score``.
"""
import json
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from services import advisory_report
from core.goal_metric_contract import GOAL_STATUS_DISPLAY
from services.goal_success_status import goal_items_weighted_success_bps
from services.portfolio_engine_payload import _merge_goal_analysis_with_monte_carlo
from tests.monolith_source import read_monolith_bundle  # H3/I-04: inkl. ausgelagerter Teile
from tests.monolith_source import rounding_module_source  # G7: AresRounding fuer extrahierte Formatter

HTML_PATH = Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend" / "ares.html"


def _merge(score: int, success: int, achievability=None) -> dict:
    item = {"goal_id": "g1", "label": "Ziel", "achievement_score": 50, "status": "Pruefen", "weight_bps": 100}
    mc = {"goal_summaries": [{"goal_id": "g1", "score": score, "success_rate_pct": success}]}
    return _merge_goal_analysis_with_monte_carlo([item], mc, achievability=achievability)[0]


def _row(goal_id, probability, scope="priority_funded", rank=1):
    return {"goal_id": goal_id, "probability": probability, "evaluation_scope": scope, "funding_rank": rank}


def _m3(goal_id, probability, status, rank=1):
    """Kanonische Zeile wie aus core/goal_metric_contract.canonical_goal_rows."""
    return {**_row(goal_id, probability, rank=rank), "status": status, "goal_metric_payload_hash": "h" * 64}


def test_status_never_from_success_probability_without_m3():
    # Alt: 30 % -> "Gefaehrdet", 75 % -> "On Track" (Ampel 70/45).
    low, high = _merge(score=82, success=30), _merge(score=40, success=75)
    assert low["status"] == high["status"] == "nicht_bewertbar"
    assert low["status_label"] == "nicht bewertbar"
    assert low["path_success_rate_pct"] == 30
    # Der Mischwert bleibt als eigenes Feld erhalten, traegt aber keinen Status.
    assert low["achievement_score"] == 82


def test_m3_status_wins_over_a_good_point_estimate():
    """H-183-Pruefung N-930-01: Punktschaetzer 95, M-3 "knapp" -> "knapp". H-399 D6:
    nur eine zertifizierte Zeile (mit tau) traegt einen Status; die Nachbewertung
    derselben Simulation (1'810 von 2'000 = 90.5 %, Wilson-Grenze unter tau 0.9)
    bestaetigt «knapp»."""
    item = {"goal_id": "g1", "label": "Ziel", "achievement_score": 95, "status": "Pruefen", "weight_bps": 100}
    mc = {"goal_summaries": [{"goal_id": "g1", "score": 95, "success_rate_pct": 91, "evaluation_status": "evaluated",
                              "success_paths": 1_810, "sample_paths": 2_000}]}
    merged = _merge_goal_analysis_with_monte_carlo(
        [item], mc, achievability=[{**_m3("g1", 0.91, "knapp"), "tau": 0.9}])[0]
    assert merged["status"] == "knapp"
    label, tone, color, background = GOAL_STATUS_DISPLAY["knapp"]
    assert (merged["status_label"], merged["status_tone"], merged["status_color"], merged["status_bg"]) == (
        label, tone, color, background)


def test_raw_optimizer_row_without_m3_payload_is_not_assessable():
    merged = _merge(score=90, success=85, achievability=[{**_row("g1", 0.30), "status": "nicht_erreichbar"}])
    # H-399 D6 (CIO): ohne Zertifikat keine Optimierer-Zahl neben den Simulationszahlen.
    assert merged.get("success_probability") is None
    assert merged["status"] == "nicht_bewertbar"
    # Simulationswert bleibt fuer den SOLL/IST-Vergleich (gleiche Basis) erhalten.
    assert merged["path_success_rate_pct"] == 85


def test_simulation_is_fallback_only_for_the_number_never_for_the_status():
    merged = _merge(score=90, success=60, achievability=None)
    assert merged["success_probability_source"] == "simulation"
    assert merged["success_probability_pct"] == 60
    assert merged["status"] == "nicht_bewertbar"


@pytest.mark.parametrize("scope", ["joint_plan", ""])
def test_plan_solvency_and_legacy_rows_are_not_goal_evidence(scope):
    row = {**_m3("g1", 0.10, "erreichbar"), "evaluation_scope": scope}
    merged = _merge(score=10, success=75, achievability=[row])
    assert merged["success_probability_source"] == "simulation"
    assert merged["status"] == "nicht_bewertbar"


def test_m3_status_without_simulation_summary_is_fail_closed():
    # mcq3 (B1): ohne Simulation keine Zielzahl und kein Status aus der Optimierung
    # (vorher: Optimizer-Status «nicht erreichbar» mit Quelle «optimizer»).
    item = {"goal_id": "g1", "label": "Ziel", "achievement_score": 95, "status": "On Track"}
    merged = _merge_goal_analysis_with_monte_carlo([item], None, achievability=[_m3("g1", 0.2, "nicht_erreichbar")])[0]
    assert merged["status"] == "nicht_bewertbar"
    assert merged["status_label"] == "nicht bewertbar"
    assert merged.get("success_probability") is None and merged.get("success_probability_source") is None


def test_no_ampel_status_words_remain_in_the_backend_contract():
    src = (Path(__file__).resolve().parents[1] / "services" / "goal_success_status.py").read_text(encoding="utf-8")
    assert "def goal_status_from_success_pct" not in src
    payload = (Path(__file__).resolve().parents[1] / "services" / "portfolio_engine_payload.py").read_text(encoding="utf-8")
    assert '"On Track" if' not in payload


def test_foundation_example_uses_same_weighted_success():
    items = [
        {"success_probability": 0.4, "success_weight_bps": 3000, "achievement_score": 99},
        {"success_probability": 0.8, "success_weight_bps": 1000, "achievement_score": 1},
        {"achievement_score": 50},  # ohne Wert: zaehlt nicht
    ]
    assert goal_items_weighted_success_bps(items) == 5000
    src = (Path(__file__).resolve().parents[1] / "services" / "foundation_example.py").read_text(encoding="utf-8")
    assert "goal_items_weighted_success_bps(goal_analysis)" in src
    assert 'item.get("achievement_score")' not in src


# --------------------------------------------------------------------------
# Monolith: Kachel sr-goal-score
# --------------------------------------------------------------------------

def _html() -> str:
    # mcq3: goalSuccessPct/goalSuccessIsEstimate liegen in goal-analysis-integrity.js (Monolith-Budget).
    module = Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend" / "goal-analysis-integrity.js"
    return read_monolith_bundle() + "\n" + module.read_text(encoding="utf-8").replace("\r\n", "\n")


def _function_source(html: str, name: str) -> str:
    match = re.search(r"function " + re.escape(name) + r"\(", html)
    assert match, name
    i = html.index("{", match.end())
    depth, j = 1, i + 1
    while depth:
        if html[j] == "{":
            depth += 1
        elif html[j] == "}":
            depth -= 1
        j += 1
    return html[match.start():j]


def _run_js(goals: list, extra: str = "") -> dict:
    html = _html()
    names = (
        # H-318c P2-5 / mcq4 (N5): die Kachel formatiert ueber fmtProb (exakte Wkt.).
        "fmtNumber", "fmtProbPct", "fmtProb", "goalSuccessProbability", "goalSuccessPct", "goalSuccessIsEstimate", "goalStatusView",
        "goalSuccessSummary", "goalSuccessTileText", "goalSuccessSubText",
    )
    script = (
        rounding_module_source()
        + "var GOAL_SUCCESS_ESTIMATE_HINT='Schaetzung aus Simulation';\n"
        + "var GOAL_STATUS_TONE_UI={good:['tg','fg','o'],warn:['ta','fa','o'],bad:['tr2','fr','o'],neutral:['tn','fa','o']};\n"
        + "\n".join(_function_source(html, n) for n in names)
        + "\nvar r=goalSuccessSummary(" + json.dumps(goals) + ");"
        + "r.tile=goalSuccessTileText(r);r.sub=goalSuccessSubText(r);" + extra
        + "process.stdout.write(JSON.stringify(r));"
    )
    out = subprocess.run(["node", "-"], input=script.encode("utf-8"), capture_output=True, timeout=10, check=False)
    assert out.returncode == 0, out.stderr.decode("utf-8", "replace")
    return json.loads(out.stdout.decode("utf-8"))


def test_tile_value_is_weighted_success_probability_not_mixed_score():
    goals = [
        {"success_weight_bps": 3000, "achievement_score": 95, "success_probability": 0.4,
         "success_probability_pct": 40, "success_probability_source": "optimizer"},
        {"success_weight_bps": 1000, "achievement_score": 10, "success_probability": 0.8,
         "success_probability_pct": 80, "success_probability_source": "optimizer"},
    ]
    s = _run_js(goals)
    # (3000*40 + 1000*80) / 4000 = 50 -- der Mischwert ergaebe 74.
    assert s["weighted"] == 50 and s["weightedBps"] == 5000
    # P5c / N-930-01: ohne M-3-Status keine Einstufung (frueher 1 kritisch, 1 gut).
    assert s["critical"] == 0 and s["tight"] == 0 and s["good"] == 0
    assert "ampel" not in s and s["sub"] == "2 Ziel(e) nicht bewertbar"
    assert s["estimated"] == 0 and "Simulation" not in s["sub"]


def test_tile_counts_follow_the_m3_status():
    def g(status, label, pct):
        return {"success_probability_pct": pct, "success_probability_source": "optimizer", "status": status,
                "status_label": label, "status_color": "#000000", "status_tone": "good"}
    s = _run_js([g("erreichbar", "erreichbar", 40), g("knapp", "knapp", 91), g("nicht_erreichbar", "nicht erreichbar", 75)])
    assert (s["good"], s["tight"], s["critical"]) == (1, 1, 1)
    assert s["sub"].startswith("1 Ziel(e) nicht erreichbar") and s["sub"].endswith("1 knapp")
    s = _run_js([g("erreichbar", "erreichbar", 10)])
    assert s["sub"] == "Alle Ziele erreichbar"


def test_tile_without_any_value_shows_no_number():
    s = _run_js([{"weight_bps": 1000, "achievement_score": 80}])
    assert s["weighted"] is None and s["scored"] == 0 and s["tile"] == "—"


def test_simulation_fallback_is_marked_as_estimate():
    s = _run_js([{"weight_bps": 0, "path_success_rate_pct": 44}])
    assert s["critical"] == 0 and s["estimated"] == 1
    assert "Schaetzung aus Simulation" in s["sub"]
    s = _run_js([{"success_probability_pct": 70, "success_probability_source": "simulation"}])
    assert s["good"] == 0 and s["estimated"] == 1
    assert "var GOAL_SUCCESS_ESTIMATE_HINT='Sch\\u00e4tzung aus Simulation';" in _html()


REPORT_CASES = [
    # (Optimizer-Wahrscheinlichkeiten, Goal.weight_bps)
    ([0.3127, 0.8891, 0.555], [3000, 0, 1250]),
    ([0.455, 0.7049], [0, 0]),
    ([0.1, 0.92, 0.6666, 0.4449], [5000, 2500, 1250, 625]),
]


@pytest.mark.parametrize("probabilities,weights", REPORT_CASES)
def test_tile_and_report_show_the_same_value(monkeypatch, probabilities, weights):
    """CIO-Entscheid #667: bei vorhandener Optimizer-Evidenz zeigen Cockpit-
    Kachel und Bericht (Sektion 11 / Key-Metric) denselben Wert."""
    ids = [f"g{i}" for i in range(len(probabilities))]
    # H-399 D6: nur zertifizierte Zeilen (tau, Status) zaehlen; Zahl = Nachbewertung
    # derselben Simulation (k von 20'000 Pfaden), in Kachel und Bericht gleich.
    counts = [round(p * 20_000) for p in probabilities]
    rows = [{**_row(gid, p, rank=i + 1), "tau": 0.5, "status": "knapp"}
            for i, (gid, p) in enumerate(zip(ids, probabilities))]
    goals = [SimpleNamespace(id=gid, weight_bps=w) for gid, w in zip(ids, weights)]
    achievability = rows + [{"evaluation_scope": "joint_plan", "probability": 0.05, "goal_ids": ids}]
    ta = SimpleNamespace(goal_achievability_json=json.dumps(achievability))
    monkeypatch.setattr(advisory_report, "_allocation_projection_hidden", lambda db, m: False)
    monkeypatch.setattr(advisory_report, "_cached_current_ta", lambda db, m: ta)
    monkeypatch.setattr(advisory_report, "_cached_active_goals", lambda db, m: goals)
    # mcq3 (B1): der Faecher muss gerechnet sein; ohne ihn gibt es keinen Score.
    summaries = [{"goal_id": gid, "evaluation_status": "evaluated", "success_paths": k, "sample_paths": 20_000,
                  "score": 99, "success_rate_pct": 99} for gid, k in zip(ids, counts)]
    monkeypatch.setattr(advisory_report, "_report_strategy_monte_carlo", lambda db, m: {"goal_summaries": summaries})
    # Die Zeilen sind hier schon kanonisch (M-3-Status, tau); der Test prueft Kachel = Bericht.
    monkeypatch.setattr(advisory_report, "canonical_goal_rows", lambda rows, ta: rows)
    report_bps = advisory_report.probability_bps(advisory_report._compute_goal_achievement_score(None, None))  # mcq4
    assert report_bps is not None

    # goal_analysis wie aus _build_goal_analysis: weight_bps (Engine-Gewicht)
    # weicht absichtlich ab; massgebend ist success_weight_bps (= Goal.weight_bps).
    items = [
        {"goal_id": gid, "label": gid, "achievement_score": 99, "weight_bps": 7777, "success_weight_bps": w}
        for gid, w in zip(ids, weights)
    ]
    mc = {"goal_summaries": summaries}
    merged = _merge_goal_analysis_with_monte_carlo(items, mc, achievability=achievability)
    assert all(m["success_probability_source"] == "reevaluation" for m in merged)

    js = _run_js(merged, extra="r.reportTile=fmtNumber(" + str(report_bps) + "/100,0)+'\\u00a0%';")
    assert js["weightedBps"] == report_bps
    assert goal_items_weighted_success_bps(merged) == report_bps
    assert js["tile"] == js["reportTile"]


def test_goals_tab_shows_current_allocation_success_not_db_score_and_draft_removed():
    html = _html()
    goal_list = _function_source(html, "renderGoalList")
    assert "goal.achievement_score" not in goal_list
    assert "goalSuccessFromCurrentAllocation(goal.id)" in goal_list
    lookup = _function_source(html, "goalSuccessFromCurrentAllocation")
    assert "strategyState.dirty" in lookup
    assert "function buildAnlagestrategieDocHtmlV2Draft(" not in html
    # kein erfundener Default-Score mehr beim lokalen Ziel-Upsert
    assert "existingGoal.achievement_score:50" not in html


def test_cockpit_renderers_no_longer_use_mixed_score_for_tile_or_status():
    html = _html()
    for name in ("renderStrategySummary", "renderSrApiSummary", "buildAnlagestrategieDocHtml"):
        src = _function_source(html, name)
        assert "achievement_score" not in src, name
    for name in ("renderStrategySummary", "renderSrApiSummary"):
        assert "goalSuccessSummary(" in _function_source(html, name), name
    # Ueberschreibender Wrapper der Prioritaetenliste
    wrapper = html[html.index("renderStrategySummary=function(){"):]
    wrapper = wrapper[: wrapper.index("sr-allocation-bars")]
    assert "achievement_score" not in wrapper
    assert "'Im Blick'" not in html and "'Im Plan'" not in html
    tile = html[html.index('id="sr-goal-score"') - 400: html.index('id="sr-goal-score"')]
    # H-318c P1-4: nie «gesamt»; gewichtet je Ziel und Plan-Solvenz nebeneinander.
    assert "Erfolgs-Wkt. &middot; Plan-Solvenz" in tile and "gesamt" not in tile
