"""Bugfix 2026-05-09 — FE-Contract-Tests fuer defensive IST-Grafik-Render.

Vor dem Fix returnte updateProjectionChartsFromSimulation early wenn
simulationPayload(result) null war. Folge: nach Mandant-Wechsel zeigte
charts.ist und charts.aaCurrent veraltete Daten vom vorigen Klienten.

Der Fix entfernt das early-return; die deterministischen Current-Pfade
werden immer aus result-Cashflows + advisory_wealth gebaut. Nur das
target_mix-Chart (charts.opt) braucht weiterhin ein simulation-Payload
und faellt sonst auf einen Placeholder.
"""
from pathlib import Path
from tests.monolith_source import read_monolith_bundle  # H3/I-04: inkl. ausgelagerter Teile


HTML_PATH = Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend" / "ares.html"


def _function_block() -> str:
    html = read_monolith_bundle()
    start = html.find("function updateProjectionChartsFromSimulation(result)")
    assert start >= 0, "updateProjectionChartsFromSimulation nicht gefunden"
    rest = html[start:]
    end = rest.find("\nfunction upgradeCurrentAaChartWithMonteCarlo")
    if end < 0:
        end = len(rest)
    return rest[:end]


def test_no_early_return_when_simulation_missing():
    """Das alte 'if(!sim)return;' Pattern ist die Bug-Quelle und darf nicht
    mehr im ersten Block der Funktion stehen."""
    body = _function_block()
    # Erste 5 Zeilen nach var sim=...
    head = body[:body.find("\n}", 0) if body.find("\n}", 0) > 0 else 800][:800]
    assert "if(!sim)return;" not in head, (
        "Regression: updateProjectionChartsFromSimulation hat wieder den "
        "early-return ohne sim — Charts wuerden alte Mandant-Daten zeigen."
    )


def test_horizon_falls_back_to_projectionHorizonYears():
    body = _function_block()
    assert "projectionHorizonYears(result,null)" in body


def test_labels_built_from_projectionYearLabels():
    body = _function_block()
    # Refactor 2026-06-17: Berater-Horizont-Override schiebt eine Bedingung
    # zwischen horizon und sim.year_labels:
    #   projectionYearLabels(result,horizon,(_hOv&&_hOv>0)?null:(sim&&sim.year_labels))
    # Die defensive Absicht (Labels via projectionYearLabels, sim.year_labels
    # bleibt die Quelle wenn kein Override) ist unveraendert — robuste Teilchecks:
    assert "projectionYearLabels(result,horizon," in body
    assert "sim&&sim.year_labels" in body


def test_target_series_only_when_simulation_present():
    body = _function_block()
    # Refactor 2026-06-17: targetSeries wird zusaetzlich per _hCap(...) auf den
    # (ggf. per Override gekuerzten) Horizont getrimmt:
    #   var targetSeries=_hCap(sim?simulationSeriesK(sim.target_mix_series_rappen):[]);
    # Die defensive Ternary (nur bei vorhandener Simulation Daten, sonst []) ist
    # unveraendert — wir pruefen genau diese, unabhaengig vom _hCap-Wrapper:
    assert "sim?simulationSeriesK(sim.target_mix_series_rappen):[]" in body


def test_target_chart_placeholder_when_no_simulation():
    body = _function_block()
    assert "Strategie ausstehend" in body
    # placeholder = labels.map(function(){return null;})
    assert "labels.map(function(){return null;})" in body


def test_current_charts_always_updated_with_deterministic_series():
    body = _function_block()
    # advisoryBaselineProjection und totalBaselineProjection werden gebaut
    # OHNE Pruefung auf sim
    pos_advisory = body.find("var advisoryBaselineProjection=buildCurrentBaselineProjection(result,horizon,labels)")
    assert pos_advisory >= 0
    # H9 Nachtrag 1 (N-892-04): die Gesamtvermoegens-IST-Linie baut
    # renderIstProjectionChart (ausgelagerter Teil) immer auf dem IST-Horizont,
    # ebenfalls ohne Pruefung auf sim. H-292: ohne SOLL-Reihen als Eingabe.
    assert "renderIstProjectionChart();" in body
    ist = _ist_chart_block()
    assert "var total=buildCurrentWealthProjection('total',null,null);" in ist
    assert "ds.data=totalSeries;" in ist
    assert "istProjectionStrategyValid()" not in ist and "datasets[1]" not in ist


def _ist_chart_block() -> str:
    html = read_monolith_bundle()
    start = html.index("function renderIstProjectionChart(")
    return html[start:html.index(chr(10) + "}" + chr(10), start)]


def test_charts_ist_assignment_unchanged():
    # H9 Nachtrag 1: Zuweisung im ausgelagerten Teil (IST-Horizont statt Sim-Horizont).
    assert "ds.data=totalSeries;" in _ist_chart_block()


def test_charts_aaCurrent_assignment_unchanged():
    body = _function_block()
    assert "charts.aaCurrent.data.datasets[0].data=advisoryCurrentSeries" in body
