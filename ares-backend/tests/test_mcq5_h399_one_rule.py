"""mcq5 (H-399, Pruefer A1212d, CIO/CTO-Entscheid 02.01.2027): EINE Regel je Anzeige.

* D1: die Meldung «Ziel knapp erreichbar» rechnet keine zweite Rundung (kein
  Banker's ``round``) -- sie setzt ``format_probability`` ein, dieselbe Zahl wie
  die Zielliste (k = 14'500/20'000: «73 %», nie «ca. 72%»).
* D2: Verzehr-, Verlust-1J- und Downside-Quote tragen das exakte p = k/n; die App
  zeigt nur ``fmtProb(p)``, nie das geklemmte Ganzzahlfeld. 19/20'000 ist in App,
  Bericht und Anlagestrategie «< 1 %».
* D6: eine Zeile ohne Zertifikat ist «nicht bewertbar» mit Grund, ohne Zahl (nie
  «76 %» neben «nicht bewertbar»), und zaehlt nicht im Score.
* D8: bei FX-Sperre keine Berechnungsaufforderung, sondern derselbe Grund.
* D11: «in mehr als der Hälfte der Verläufe» nur aus der gezaehlten Quote.

Das Orakel rechnet mit ``fractions.Fraction``; isoliert, keine DB.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from fractions import Fraction
from pathlib import Path

import pytest

from core import customer_terms as T
from core.presentation_rounding import format_probability

ROOT = Path(__file__).resolve().parents[2]
FRONTEND = ROOT / "ares-desktop" / "frontend"
NB = "\u00a0"
NODE = pytest.mark.skipif(shutil.which("node") is None, reason="node not available")


def _oracle(k: int, n: int) -> str:
    """CIO-Regel (H-399 D3) aus dem Bruch: HALF_UP(100 k/n), «< 1 %» nur bei 0
    und k > 0, «> 99 %» nur bei 100 und k < n."""
    if k == 0 or k == n:
        return "0 %" if k == 0 else "100 %"
    pct = (Fraction(100 * k, n) + Fraction(1, 2)).__floor__()
    return "< 1 %" if pct == 0 else "> 99 %" if pct == 100 else f"{pct} %"


def _node(script: str) -> dict:
    out = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert out.returncode == 0, out.stderr[-2000:]
    return json.loads(out.stdout)


# -------------------------------------------------------------------- D1

def _row(probability, status="knapp"):
    return {"goal_id": "g1", "label": "Einkommensbrücke", "probability": probability, "status": status,
            "hardness": "hart"}


@pytest.mark.parametrize("k", [14_500, 2_500, 60, 10_000])
def test_tight_goal_message_shows_the_list_number(k):
    from services.allocation_messages import OK_TIGHT, classify_messages
    from tests.test_allocation_messages import _allocation, _assessment

    p = k / 20_000
    msg = classify_messages(_allocation(), [_row(p)], "converged", mandate=None, assessment=_assessment())[0]
    assert msg["code"] == OK_TIGHT
    shown = format_probability(p)
    assert shown == _oracle(k, 20_000)
    assert f"mit ca. {shown} knapper" in msg["body_client"], msg["body_client"]
    assert f"von ca. {shown} —" in msg["body_advisor"], msg["body_advisor"]
    assert "50-%-Schwelle" in msg["body_advisor"] and "Niveau von 80 %." in msg["body_advisor"]
    assert not re.search(r"\d%", msg["body_client"] + msg["body_advisor"]), msg


def test_no_banker_round_on_a_probability_in_the_message_module():
    src = (ROOT / "ares-backend" / "services" / "allocation_messages.py").read_text(encoding="utf-8")
    assert "_prob_pct" not in src and "round(float(row.get(\"probability\")" not in src


# -------------------------------------------------------------------- D2

def _mc_case(k: int, n: int = 20_000) -> dict:
    """MC-Ergebnis mit k von n Pfaden aufgebraucht (letzte Spalte 2038)."""
    from core.presentation_rounding import probability_pct

    depleted = [0] * 12 + [k]
    return {"seed": 7, "start_year": 2026, "target_depletion_probability": k / n,
            "target_depletion_probability_pct": probability_pct(k / n),
            "target_depletion_cumulative_pct_by_column": [probability_pct(d / n) for d in depleted],
            "target_depletion_cumulative_paths_by_column": {"paths": n, "depleted": depleted}}


def _report_text(mc: dict) -> str:
    """Bericht und Anlagestrategie lesen denselben Satz (longevity lines)."""
    from services.portfolio_engine_mc_simulation import with_longevity_depletion

    horizon = {"years": 13, "sentence": "x", "longevity": {
        "planning_year": 2037, "planning_quantile_bps": 5000, "planning_basis": "firm",
        "comparison_year": None, "comparison_quantile_bps": 8000, "couple": False,
        "table_period": "2025", "table_verified": True}}
    lines = with_longevity_depletion(horizon, mc)["longevity"]["lines"]
    line = next(line for line in lines if line.startswith("Wahrscheinlichkeit, dass das Vermögen"))
    return line.rsplit(": ", 1)[1].rstrip(".")


def _app_depletion(mc: dict) -> str:
    """Die App-Zelle ``aa-proj-depletion`` (``_fmtDepletion`` aus dem Quelltext)."""
    from tests.monolith_source import read_monolith_bundle, rounding_module_source
    from tests.test_goal_status_by_success_probability import _function_source

    html = read_monolith_bundle()
    body = re.search(r"var _fmtDepletion=function\(p,year\)\{(.*?)\n  \};", html, re.DOTALL).group(0)
    call = re.search(r"setText\('aa-proj-depletion',(_fmtDepletion\([^;]*)\);", html).group(1)
    script = (rounding_module_source() + _function_source(html, "fmtProb") + "\nvar mc=" + json.dumps(mc) + ";\n"
              + body + "\nprocess.stdout.write(JSON.stringify({t:" + call + "}));")
    return _node(script)["t"].replace(NB, " ")


@NODE
@pytest.mark.parametrize("k,text", [(19, "< 1 %"), (2, "< 1 %"), (100, "1 %"), (14_500, "73 %"),
                                    (19_999, "> 99 %"), (20_000, "100 %"), (0, "0 %")])
def test_channel_table_app_report_strategy_show_one_number(k, text):
    """Kanaltabelle (H-399 D2): 19/20'000 «< 1 %» in App, Bericht und Strategie
    (vorher App «1 %» aus dem geklemmten Ganzzahlfeld); 14'500/20'000 «73 %»."""
    mc = _mc_case(k)
    assert _oracle(k, 20_000) == text
    report = _report_text(mc)
    assert report == text, report
    app = _app_depletion({**mc, "target_depletion_median_year": None})
    assert app == text, app


def test_simulation_publishes_the_exact_rate_next_to_the_integer_field():
    src = (ROOT / "ares-backend" / "services" / "portfolio_engine_mc_simulation.py").read_text(encoding="utf-8")
    for key in ("target_loss_probability_1y", "current_loss_probability_1y", "target_downside_probability",
                "target_depletion_probability", "current_depletion_probability"):
        assert f'"{key}": _rate_exact(' in src, key
    from schemas.allocation import MonteCarloResponse

    for key in ("target_loss_probability_1y", "target_downside_probability", "target_depletion_probability"):
        assert key in MonteCarloResponse.model_fields, key


def test_app_never_shows_the_clamped_integer_fields():
    """D2: keine App-Anzeige aus ``*_probability_pct`` bzw. ``*_probability_1y_pct``."""
    for name in ("ares-main-09.js", "ares-main-12.js"):
        src = (FRONTEND / name).read_text(encoding="utf-8")
        assert not re.search(r"fmtProb(?:Pct)?\([^)]*(?:downside|loss|depletion)_probability(?:_1y)?_pct", src), name
        assert not re.search(r"(?<![.\w])formatProbabilityPct\(", src), name  # Altfunktion entfaellt
    main = (FRONTEND / "ares-main-12.js").read_text(encoding="utf-8")
    assert "setText('aa-proj-lossprob',fmtProb(mc&&mc.target_loss_probability_1y));" in main
    assert "_fmtDepletion(mc&&mc.target_depletion_probability, mc&&mc.target_depletion_median_year)" in main


# -------------------------------------------------------------------- D6

def test_uncertified_row_carries_no_optimizer_number_and_no_score():
    """PDF-Fall aus H-399 (probe_uncert): «nicht bewertbar» mit p = 0.763 und
    Simulation mit Zaehlern -> keine Zahl («—»), Grund in der Zeile, Score leer."""
    from services.goal_success_status import reevaluate_achievability
    from services.pdf.components.goal_achievability import _prob_cell

    rows = [{"goal_id": "g1", "label": "A", "evaluation_scope": "priority_funded", "probability": 0.763,
             "lower_confidence_bound": 0.74, "status": "nicht_bewertbar", "tau": 0.8}]
    mc = {"goal_summaries": [{"goal_id": "g1", "success_paths": 15_957, "sample_paths": 20_000,
                              "evaluation_status": "evaluated"}]}
    out = reevaluate_achievability(rows, mc)[0]
    assert out["probability"] is None and out["lower_confidence_bound"] is None
    assert out["status"] == "nicht_bewertbar" and out["optimizer_probability"] == 0.763
    assert out["reevaluation_unavailable_reason"] == "uncertified"
    assert out["status_reevaluation_note"] == T.GOAL_NOT_CERTIFIED_NOTE
    assert _prob_cell(out["probability"]) == "—" and _prob_cell(0.763) == "76 %"
    assert reevaluate_achievability([out], mc) == [out]  # idempotent


# -------------------------------------------------------------------- D8

@NODE
def test_fx_lock_card_names_the_reason_not_a_calculation_request():
    """Die Pending-Karte (Tabelle und Quoten-Modal) ist bei FX-Sperre DIESELBE
    Sperrkarte wie der Leerzustand (aaChartPendingHtml): Grund, kein Knopf,
    keine Aufforderung «Anlagestrategie berechnen», kein «Strategiebasis»-Zusatz."""
    from tests.test_goal_status_by_success_probability import _function_source

    src = (FRONTEND / "ares-main-09.js").read_text(encoding="utf-8")
    chart = (FRONTEND / "aa-chart.js").read_text(encoding="utf-8")
    text = T.fx_basis_blocked_text(["USD"])
    stubs = ("var escapeHtml=function(s){return String(s);};var aaChartEsc=escapeHtml;"
             "var currentAllocationInputSnapshot=function(){return {riskReady:true,riskLabel:'x',riskStorageLabel:'y',"
             "recurringNetCashflowRappen:null,goalCount:1,cashflowCount:1};};"
             "var aresSnapshotAmount=function(){return 'CHF 1';};var formatSignedRappen=function(){return 'CHF 1';};")
    fns = _function_source(src, "buildAllocationPendingSummaryHtml") + "\n" + _function_source(chart, "aaChartPendingHtml")
    res = _node(stubs + fns + "\nvar strategyState={allocation:null,blockNotice:" + json.dumps(text) + "};"
                "var a=buildAllocationPendingSummaryHtml('table'),b=buildAllocationPendingSummaryHtml('modal');"
                "strategyState.blockNotice=null;var c=buildAllocationPendingSummaryHtml('table');"
                "process.stdout.write(JSON.stringify({a:a,b:b,c:c}));")
    for html in (res["a"], res["b"]):
        assert "Prognose gesperrt" in html and text in html, html
        assert "berechnen" not in html and "nächsten Berechnung" not in html and "Strategiebasis" not in html, html
        assert "<button" not in html, html
    assert "Bitte «Anlagestrategie berechnen» ausführen" in res["c"]  # Gegenprobe ohne Sperre
    # G5 (fx, b892ff48): invalidateStrategyOutputs rendert die Pending-Karte VOR dem
    # Setzen der Sperre -- der Sperrzweig muss sie danach neu rendern.
    loader = (FRONTEND / "ares-main-12.js").read_text(encoding="utf-8")
    assert re.search(r"if\(strategyState\.blockNotice\)\{[^}]*syncAllocationPendingViews\(\);", loader)


# -------------------------------------------------------------------- D11

@NODE
@pytest.mark.parametrize("p,majority", [(0.6, True), (0.5, False), (0.4, False), (None, False)])
def test_majority_clause_only_from_the_counted_rate(p, majority):
    guidance = (FRONTEND / "advisor-guidance.js").read_text(encoding="utf-8")
    rounding = (FRONTEND / "presentation-rounding.js").read_text(encoding="utf-8")
    harness = ("var document={readyState:'complete',addEventListener:function(){},getElementById:function(){return null;},"
               "querySelector:function(){return null;},querySelectorAll:function(){return [];}};var window={};")
    labels = ["2026", "2027", "2028", "2029", "2030"]
    script = (harness + rounding + guidance + "\nprocess.stdout.write(JSON.stringify({t:window.fanDepletionSentence("
              + json.dumps(labels) + ",[1,0,-1,-2,-3],[2,1,0.5,-0.5,-1],[3,3,3,3,2]," + json.dumps(p) + ")}));")
    text = _node(script)["t"]
    assert "(mittlerer Verlauf" in text
    assert ("in mehr als der Hälfte der Verläufe" in text) is majority, text
