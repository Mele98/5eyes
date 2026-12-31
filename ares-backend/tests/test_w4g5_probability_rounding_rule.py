"""H-358 w4g5: EINE Rundungsregel fuer jede Wahrscheinlichkeitsanzeige.

Befund (Koordinator, Bildpruefung w4g4): bei 745 von 1'000 zeigte IST «74 %»
(Python-``round`` = Banker's Rounding von 74.5), SOLL beim selben Anteil
«< 75 %» bzw. «75 %». Die Repo-Policy (``core/presentation_rounding``,
Regel 2) ist kaufmaennisch: ``ROUND_HALF_UP``, kein Float-``round``.

Regel: Wahrscheinlichkeit 0..1 -> ganze bps exakt half-up (Gleitkomma ueber
``repr``/``String(n)``, ein Simulationsanteil exakt aus Zaehler/Nenner), nur
exakt 0/1 wird 0/10000 (H-318c); Anzeige danach ueber den gemeinsamen
Formatter. Python, Classic-JS und React-TS identisch
(``test_presentation_rounding_parity``). ``success_rate_pct`` bleibt die
unveraenderte Rechengroesse des Scores; angezeigt wird ``success_rate_bps``.
"""
from __future__ import annotations

import json
import random
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.presentation_rounding import (
    format_bps_as_probability, format_goal_bps_as_probability, probability_bps, share_probability_bps, share_whole_pct,
)
from services.portfolio_engine import _monte_carlo_goal_summary
from test_goal_scoring_horizon import _make_policy

N = 1000
T = 10_000_000
_FRONT = Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend"


def _ist(count: int, target: int = T):
    rng = random.Random(5000 + count)
    values = [T] * count + [0] * (N - count)
    rng.shuffle(values)
    goal = SimpleNamespace(
        id="haus", label="Haus", goal_type="Vermoegensziel", goal_scope="Beratungsvermoegen",
        pension_pillar=None, rank=1, hardness="Primaer", weight_bps=0, probability_pct=None,
        target_amount_rappen=0, target_wealth_rappen=target, target_return_bps=0, start_date=None,
        target_date=None, horizon_years=5, is_ongoing=0, frequency=None, value_mode="nominal",
    )
    return _monte_carlo_goal_summary(
        goal, path_values_by_year=[list(values) for _ in range(6)],
        annualized_return_samples_bps=[300] * N, inflation_series_bps=[0] * 6,
        advisory_wealth_rappen=100_000_00, total_wealth_rappen=100_000_00, start_year=2026,
        horizon_years=5, policy=_make_policy(),
    )


# ── Python: Regel, Simulation, Payload, Bericht, Strategie-PDF ────────────


def test_rule_is_commercial_half_up_and_identical_for_float_and_exact_share():
    assert round(74.5) == 74  # Banker's Rounding -- genau das darf keine Anzeige mehr treffen
    assert probability_bps(0.745) == share_probability_bps(745, N) == 7450
    assert format_bps_as_probability(7450) == "75 %"
    assert format_goal_bps_as_probability(7450, 4_000_000) == "< 75 %"
    assert probability_bps(0.74505) == 7451  # Banker's auf bps-Ebene gab 7450
    assert probability_bps(0.99996) == 9999 and probability_bps(0.00004) == 1  # H-318c
    assert share_whole_pct(745, N) == 75 and share_whole_pct(744, N) == 74 and share_whole_pct(1, 200) == 1


def test_simulation_shows_bps_and_keeps_the_score_input_unchanged():
    summary = _ist(745)
    assert summary["success_rate_bps"] == 7450
    assert summary["success_rate_pct"] == 74  # Rechengroesse des Scores: unveraendert
    assert format_goal_bps_as_probability(summary["success_rate_bps"], summary["pessimistic_shortfall_rappen"]) \
        == "< 75 %"
    assert format_bps_as_probability(summary["success_rate_bps"]) == "75 %"


def test_payload_carries_the_display_bps_and_derives_the_whole_percent_with_the_same_rule():
    from services.portfolio_engine_payload import _merge_goal_analysis_with_monte_carlo

    summary = _ist(745)
    rows = _merge_goal_analysis_with_monte_carlo(
        [{"goal_id": "haus", "label": "Haus", "goal_type": "Vermoegensziel"}],
        {"goal_summaries": [summary], "start_year": 2026, "horizon_years": 5},
    )
    row = rows[0]
    assert row["path_success_rate_pct"] == 74  # Rechengroesse wie bisher
    assert row["path_success_rate_bps"] == 7450
    assert row["success_probability_source"] == "simulation"
    assert row["success_probability"] == pytest.approx(0.745)
    assert row["success_probability_pct"] == 75  # vorher 74 (Banker's)


def test_advisory_report_bps_and_strategy_pdf_use_the_same_rule():
    from services.advisory_report import _probability_bps
    from services.pdf.components.goal_achievability import _prob_cell

    for p in (0.745, 0.74505, 0.00145, 0.99996, 0.00004, 0.0, 1.0, 0.5):
        assert _probability_bps(p) == probability_bps(p), p
        assert _prob_cell(p) == format_bps_as_probability(probability_bps(p)), p
    assert _prob_cell(0.745) == "75 %" and _prob_cell(745 / N) == "75 %"


def test_depletion_probability_is_half_up_from_the_exact_share():
    from services.portfolio_engine_mc_simulation import _depletion_cumulative_pct, _sequence_of_returns_depletion

    offsets = [1] * 745 + [None] * 255  # 74.5 % aufgebraucht
    pct, _year = _sequence_of_returns_depletion(offsets, 2026)
    assert pct == 75  # Banker's gab 74
    assert _depletion_cumulative_pct(offsets, 3)[-1] == 75


# ── App (Classic-JS): SOLL/IST-Tabelle, Simulationskarte ──────────────────


def _node():
    if shutil.which("node") is None:
        pytest.skip("node fehlt")


def _app_table(soll_rows, ist_rows):
    from test_w4g4_goal_probability_boundary import _app_cells

    _node()
    return _app_cells(soll_rows, ist_rows)


def _screen(text: str) -> str:
    return " ".join(text.replace("\u202f", " ").replace("\u00a0", " ").split())


def test_app_soll_and_ist_show_the_same_share_identically():
    summary = _ist(745)
    soll = [{"goal_id": "o", "label": "Optimierung", "success_probability_source": "optimizer",
             "success_probability": 745 / N},
            {"goal_id": "s", "label": "Simulation", "success_probability_source": "simulation",
             "path_success_rate_pct": 74, "path_success_rate_bps": 7450},
            {"goal_id": "b", "label": "Bps-Grenze", "success_probability_source": "optimizer",
             "success_probability": 0.74505},
            {"goal_id": "x", "label": "Nahe 1", "success_probability_source": "optimizer",
             "success_probability": 0.99996}]
    ist = [{"goal_id": "o", "path_success_rate_pct": summary["success_rate_pct"],
            "path_success_rate_bps": summary["success_rate_bps"], "pessimistic_shortfall_rappen": None},
           {"goal_id": "s", "path_success_rate_pct": 74, "path_success_rate_bps": 7450},
           {"goal_id": "b", "path_success_rate_pct": 75, "path_success_rate_bps": share_probability_bps(14901, 20000)},
           {"goal_id": "x", "path_success_rate_pct": 100, "path_success_rate_bps": share_probability_bps(99996, 100000)}]
    cells = [(_screen(a), _screen(b)) for a, b in _app_table(soll, ist)]
    assert cells == [("75 %", "75 %"), ("75 %", "75 %"), ("75 %", "75 %"), ("> 99 %", "> 99 %")], cells


def test_app_legacy_ist_row_without_bps_keeps_the_whole_percent():
    cells = _app_table([{"goal_id": "g", "label": "Alt", "path_success_rate_pct": 74}],
                       [{"goal_id": "g", "path_success_rate_pct": 74}])
    assert [(_screen(a), _screen(b)) for a, b in cells] == [("74 %", "74 %")]


def test_app_simulation_card_shows_the_display_bps():
    from test_monolith_fan_annotations_contract import _extract_function
    from tests.monolith_source import read_monolith_bundle

    _node()
    bundle = read_monolith_bundle()
    _HELPERS = "\n" + (_FRONT / "goal-analysis-integrity.js").read_text(encoding="utf-8")
    src = _extract_function(bundle, "buildMonteCarloGoalsHtml")
    harness = (
        "var AresRounding=require(" + json.dumps(str(_FRONT / "presentation-rounding.js")) + ");"
        "function fmtProbPct(p){return AresRounding.formatProbabilityPct(p,{typography:'screen'});}"
        + _extract_function(_HELPERS, "fmtProbBps") + _extract_function(_HELPERS, "fmtProb") +  # H-365: echte Anzeige
        "function escapeHtml(v){return String(v==null?'':v);}function formatRappen(v){return 'CHF '+v;}"
        "function engineRuntimeInfoBox(t){return t;}var GOAL_SUCCESS_PROBABILITY_TOOLTIP='t';"
    )
    mc = {"goal_summaries": [
        {"goal_id": "a", "label": "Neu", "success_rate_pct": 74, "success_rate_bps": 7450, "years": 5},
        {"goal_id": "b", "label": "Alt", "success_rate_pct": 74, "years": 5},
    ]}
    script = harness + src + "\nconsole.log(JSON.stringify(buildMonteCarloGoalsHtml(" + json.dumps(mc) + ")));"
    done = subprocess.run(["node", "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr[-2000:]
    html = _screen(json.loads(done.stdout.strip().splitlines()[-1]))
    assert html.count("Erfolgs-Wkt. 75 %") == 1 and html.count("Erfolgs-Wkt. 74 %") == 1, html
