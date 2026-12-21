"""H9/H-292 -- Vermoegensentwicklung "heute" zeigt nur die IST-Situation.

Owner-Vorgabe H9 (2026-11-08): keine erfundene optimierte Kurve (ohne Default-
Profil, ohne pauschale Mehrrendite). H9 zeigte die verbesserte Kurve im
Cashflow-Schritt noch, sobald eine gueltige Strategie existierte.

Owner-Vorgabe H-292 (2026-12-21, verbindliche Methodik): Kundenreise
Stammdaten -> Cashflows & Ziele -> Risikoprofil -> Asset Allokation ->
Portfolio. Die Grafik ``#ch-ist`` im Cashflow-Schritt ist die Ausgangslage
ohne Optimierung; die SOLL-Situation wird erst in der Asset Allokation
hergeleitet und dort verglichen. Darum hier NIE eine SOLL-/verbesserte Kurve,
SOLL-Legende oder SOLL-Kennzahl -- auch nicht mit gueltiger Strategie. Die
frueheren Tests, die die verbesserte Kurve bei gueltiger Strategie verlangten
(``test_valid_strategy_keeps_improved_curve`` u. a.), widersprachen dieser
Methodik und sind umgekehrt.

Die Tests fuehren die echten Funktionen aus dem Monolithen-Bundle
(``ares.html`` + ``ist-projection-gate.js``) in Node aus.
"""
from __future__ import annotations

import pytest
from tests.livetest_monolith_js import html, run_js
from tests.monolith_source import FRONTEND_DIR

GATE_FUNCS = (
    "istProjectionStrategyValid",
    "istProjectionHasOverlay",
    "renderIstWithoutStrategy",
    "syncIstProjectionStrategyGate",
)

PRELUDE = r"""
var calls={overview:0,wealthOnly:0};
function mkChart(){return {data:{labels:[],datasets:[{label:'x',data:[]}]},options:{plugins:{legend:{display:false}}},
  update:function(){this.updated=(this.updated||0)+1;}};}
var charts={ist:mkChart(),opt:null,aaCurrent:null};
function loadIstHorizonOverride(){return null;}
function projectionHorizonYears(){return 3;}
function projectionYearLabels(r,h,labels){return labels||['2026','2027','2028','2029'];}
function buildCurrentBaselineProjection(){return {seriesK:[100,101,102,103],projectedRappen:10300000000};}
function buildCurrentWealthProjection(){return {seriesK:[500,505,510,515],labels:['2026','2027','2028','2029'],
  projectedRappen:51500000000,expectedReturnBps:250,cagrBps:240,annualNetCashflowRappen:0};}
function buildImprovedTotalProjectionFromStrategy(){return {projectedRappen:53000000000,cagrBps:300};}
function simulationCagrBps(){return 410;}
function projectionHorizonYearLabel(){return '2029';}
function sollColor(){return '#1e4b8f';}
function applyDepletionMarkerToDataset(){}
function syncIstProjectionAxisScale(){}
function refreshIstGoalMarkers(){}
function normalizeProjectionChartsPresentation(){}
function syncAaProjectionAxisScales(){}
function wireProjectionChartHoverSync(){}
function renderOverviewProjectionSummary(c){calls.overview++;calls.lastTarget=c.targetProjectedRappen;}
function renderCurrentWealthOnlyProjectionSummary(){calls.wealthOnly++;}
var ALLOC={buckets:[{asset_class:'Aktien'}],simulation:{year_labels:['2026','2027','2028','2029'],
  target_mix_series_rappen:[10000000000,10600000000,11200000000,11800000000]}};
var strategyState=null;
var RISK={id:'ra-1',is_current:1};
"""

NEEDED = ("updateProjectionChartsFromSimulation", "simulationPayload", "simulationSeriesK")


def _gate_module() -> str:
    return (FRONTEND_DIR / "ist-projection-gate.js").read_text(encoding="utf-8")


def _run(scenario: str, extra_prelude: str = ""):
    # Der ausgelagerte Teil wird vollstaendig geladen (inkl. Modulzustand).
    return run_js(NEEDED, scenario, prelude=_gate_module() + chr(10) + PRELUDE + extra_prelude)  # Stubs nach dem Teil (ueberschreiben)


def _overlay_after(state_js: str):
    return _run(
        "strategyState=" + state_js + ";"
        "updateProjectionChartsFromSimulation(strategyState.allocation);"
        "return {n:charts.ist.data.datasets.length,labels:charts.ist.data.datasets.map(function(d){return d.label;})};"
    )


def test_no_improved_curve_without_risk_profile():
    """Soll-Allokation (z. B. Altbestand) ohne gueltiges Risikoprofil -> nur IST."""
    out = _overlay_after("{allocation:ALLOC,risk:null,dirty:false}")
    assert out["n"] == 1, out
    assert out["labels"] == ["Ist-Situation (Gesamtvermögen)"]


def test_no_improved_curve_while_strategy_is_stale():
    out = _overlay_after("{allocation:ALLOC,risk:RISK,dirty:true,staleNotice:'Risikoprofil geändert'}")
    assert out["n"] == 1, out


def test_no_improved_curve_without_strategy():
    out = _overlay_after("{allocation:null,risk:RISK,dirty:true}")
    assert out["n"] == 1, out


def test_valid_strategy_shows_no_soll_curve_on_cashflow_step():
    """H-292: auch mit gueltiger Strategie nur die IST-Linie, keine Legende."""
    out = _run(
        "strategyState={allocation:ALLOC,risk:RISK,dirty:false,staleNotice:null};"
        "charts.ist.options.plugins.legend.display=true;"
        "updateProjectionChartsFromSimulation(ALLOC);"
        "return {n:charts.ist.data.datasets.length,labels:charts.ist.data.datasets.map(function(d){return d.label;}),"
        "legend:charts.ist.options.plugins.legend.display};"
    )
    assert out == {"n": 1, "labels": ["Ist-Situation (Gesamtvermögen)"], "legend": False}, out


def test_stale_and_recalc_keep_the_cashflow_chart_ist_only():
    out = _run(
        "strategyState={allocation:ALLOC,risk:RISK,dirty:false,staleNotice:null};"
        "updateProjectionChartsFromSimulation(ALLOC);var before=charts.ist.data.datasets.length;"
        "strategyState.dirty=true;strategyState.staleNotice='Eingaben geändert';"
        "syncIstProjectionStrategyGate();var stale=charts.ist.data.datasets.length;var wo=calls.wealthOnly;"
        "strategyState.dirty=false;strategyState.staleNotice=null;"
        "syncIstProjectionStrategyGate();"
        "return {before:before,stale:stale,after:charts.ist.data.datasets.length,wealthOnly:wo,"
        "wealthOnlyAfter:calls.wealthOnly,overview:calls.overview};"
    )
    assert out == {"before": 1, "stale": 1, "after": 1, "wealthOnly": 1, "wealthOnlyAfter": 2, "overview": 0}


def test_gate_strips_a_leftover_second_series():
    """Defensiv: eine zweite Reihe (z. B. aus einem aelteren Renderpfad) wird
    beim naechsten Statuswechsel entfernt, die Legende ausgeblendet."""
    out = _run(
        "strategyState={allocation:ALLOC,risk:RISK,dirty:false,staleNotice:null};"
        "charts.ist.data.datasets.push({label:'Verbesserte Situation (SOLL)',data:[1]});"
        "charts.ist.options.plugins.legend.display=true;syncIstProjectionStrategyGate();"
        "return {n:charts.ist.data.datasets.length,legend:charts.ist.options.plugins.legend.display};"
    )
    assert out == {"n": 1, "legend": False}


def test_mandate_switch_a_b_a_does_not_leak_improved_curve():
    """Mandatswechsel A (gueltige Strategie) -> B (ohne Strategie) -> A.

    Spiegelt loadClientById: strategyState wird fuer B zurueckgesetzt
    (allocation/risk null, dirty) und syncStrategyStaleView ruft das Gate; die
    Hydration von A setzt dirty=false und ruft das Gate erneut.
    """
    out = _run(
        "strategyState={allocation:ALLOC,risk:RISK,dirty:false,staleNotice:null};"
        "updateProjectionChartsFromSimulation(ALLOC);var a1=charts.ist.data.datasets.length;"
        "strategyState={allocation:null,recommendation:null,risk:null,dirty:true,staleNotice:null};"
        "syncIstProjectionStrategyGate();var b=charts.ist.data.datasets.length;"
        "updateProjectionChartsFromSimulation({simulation:ALLOC.simulation,buckets:ALLOC.buckets});"
        "var bAfterLateSim=charts.ist.data.datasets.length;"
        "strategyState={allocation:ALLOC,risk:RISK,dirty:false,staleNotice:null};"
        "syncIstProjectionStrategyGate();"
        "return {a1:a1,b:b,bAfterLateSim:bAfterLateSim,a2:charts.ist.data.datasets.length};"
    )
    assert out == {"a1": 1, "b": 1, "bAfterLateSim": 1, "a2": 1}, out


def test_cashflow_step_has_no_soll_kpis():
    """H-292: keine SOLL-Kennzahl im Cashflow-Schritt (Verbessert, CAGR
    Zielpfad, Mehrwert, optimierte Renditen) -- weder im HTML noch im Code."""
    src = html()
    card = src.split('<canvas id="ch-ist"', 1)[1].split('Zielerreichung IST', 1)[0]
    for needle in ("ub-opt-terminal", "ub-cagr-opt", "ub-delta-terminal", "ub-return-rein", "ub-return-beratung",
                   "Verbessert", "CAGR Zielpfad", "Mehrwert", "(optimiert)"):
        assert needle not in card, needle
    module = _gate_module()
    for needle in ("ub-opt-terminal", "ub-cagr-opt", "ub-delta-terminal", "ub-return-", "Verbesserte Situation",
                   "renderIstStrategyOverview", "renderOverviewProjectionSummary", "sollColor"):
        assert needle not in module, needle
    head = src.split('id="cf-horizon-mode"', 1)[0].rsplit('<span class="cht">Vermögensentwicklung</span>', 1)[1]
    assert "verbessert" not in head.lower()


def test_no_invented_improvement_assumptions_in_bundle():
    """Keine pauschale Mehrrendite (Demo +1.2 pp) und kein 4.5-%-Platzhalterpfad."""
    src = html()
    assert "improvedRate" not in src
    assert "Math.pow(1.045" not in src
    assert ">CHF 6.1 Mio</div>" not in src and ">+700k</div>" not in src
    # H-292: der Cashflow-Schritt zeigt keine Kennzahlen der verbesserten Situation.
    apply_src = src.split("function applyAllocationEngineResult(", 1)[1].split("\nfunction ", 1)[0]
    assert "renderOverviewProjectionSummary(" not in apply_src
    assert "renderIstStrategyOverview(" not in apply_src
    assert "renderIstWithoutStrategy();" in apply_src  # H-292: nur IST-Kennzahlen


def test_wealth_only_summary_text_does_not_claim_an_improved_situation():
    src = html()
    body = src.split("function renderCurrentWealthOnlyProjectionSummary(", 1)[1].split("\nfunction ", 1)[0]
    assert "uebernimmt nur die optimierte" not in body and "verbesserte Situation" not in body
    assert "in der Asset Allokation hergeleitet" in body
    assert "setText('ub-return-" not in body


@pytest.mark.parametrize("name", GATE_FUNCS)
def test_gate_lives_in_extracted_part(name):
    module = (FRONTEND_DIR / "ist-projection-gate.js").read_text(encoding="utf-8")
    assert f"function {name}(" in module


def test_c892_01_invalid_state_resets_kpis_even_without_overlay():
    """Codex C-892-01 (61d8d69d): Bei neu aufgebautem Chart blieben alte
    Strategie-KPIs stehen. H-292: das Gate setzt die Kennzahlen IMMER auf IST."""
    out = _run(
        "strategyState={allocation:ALLOC,risk:RISK,dirty:false,staleNotice:null};"
        "updateProjectionChartsFromSimulation(ALLOC);"
        "charts.ist=mkChart();"  # Chart neu aufgebaut
        "strategyState.dirty=true;strategyState.staleNotice='Eingaben geändert';var w0=calls.wealthOnly;"
        "syncIstProjectionStrategyGate();"
        "return {shown:charts.ist.data.datasets.length,reset:calls.wealthOnly-w0};"
    )
    assert out == {"shown": 1, "reset": 1}


def test_c892_01_mandate_switch_with_chart_rebuild_and_late_simulation():
    """A (gueltig) -> B (neuer Chart, Navigation vor dem Gate, verspaetete
    Simulation von A) -> A: nie eine zweite Reihe, KPIs immer auf IST."""
    out = _run(
        "strategyState={allocation:ALLOC,risk:RISK,dirty:false,staleNotice:null};"
        "updateProjectionChartsFromSimulation(ALLOC);var a1=charts.ist.data.datasets.length;"
        "charts.ist=mkChart();strategyState={allocation:null,risk:null,dirty:true,staleNotice:null};"
        "var w0=calls.wealthOnly;syncIstProjectionStrategyGate();var bReset=calls.wealthOnly-w0;"
        "updateProjectionChartsFromSimulation({simulation:ALLOC.simulation,buckets:ALLOC.buckets});"
        "var bShown=charts.ist.data.datasets.length;"
        "strategyState={allocation:ALLOC,risk:RISK,dirty:false,staleNotice:null};syncIstProjectionStrategyGate();"
        "return {a1:a1,bReset:bReset,bShown:bShown,a2:charts.ist.data.datasets.length,overview:calls.overview};"
    )
    assert out == {"a1": 1, "bReset": 1, "bShown": 1, "a2": 1, "overview": 0}


def test_n892_05_kpis_reset_to_ist_even_without_chart():
    """Codex-Randfall N-892-05: fehlt die Grafik (charts.ist=null), kehrte das
    Gate frueh zurueck und alte Strategie-KPIs blieben stehen. H-292: mit und
    ohne gueltige Strategie werden die IST-Kennzahlen gesetzt."""
    out = _run(
        "strategyState={allocation:ALLOC,risk:RISK,dirty:false,staleNotice:null};"
        "charts.ist=null;strategyState.dirty=true;strategyState.staleNotice='Eingaben geändert';"
        "var w0=calls.wealthOnly;syncIstProjectionStrategyGate();"
        "var invalidReset=calls.wealthOnly-w0;"
        "strategyState.dirty=false;strategyState.staleNotice=null;var w1=calls.wealthOnly;"
        "syncIstProjectionStrategyGate();"
        "return {invalidReset:invalidReset,validNoChart:calls.wealthOnly-w1,overview:calls.overview};"
    )
    assert out == {"invalidReset": 1, "validNoChart": 1, "overview": 0}
