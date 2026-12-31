"""H-358 N1 (A1189b, = F7): an der 75-%-Grenze nie «75 %» neben einem
Fehlbetrag (P25) > 0.

Erfolgswahrscheinlichkeit und Fehlbetrag (P25) folgen derselben Schwelle:
exakter Erfolgsanteil >= 3/4 <=> Fehlbetrag 0.

- SOLL (Optimierung): ``weighted_shortfall_p25`` ist exakt (ganzzahlige
  Gewichtsbrueche); die publizierte Wahrscheinlichkeit ist die Gleitkommasumme.
- IST/Simulation: Erfolgsanteil ``value >= target`` und der Fehlbetrag aus der
  Schwelle ohne Interpolation (``_shortfall_threshold_value``); vorher
  interpolierte ``_percentile`` (750/1'000 -> 75 % neben CHF 25'000).
- Anzeige (``format_goal_probability_pct``, App ``goalPct``, Reporting
  ``formatGoalBpsAsProbability``): Fehlbetrag > 0 heisst exakt unter 75 %;
  ergaebe die Rundung 75 %, steht «< 75 %».

Orakel: ``fractions.Fraction`` (exakter Anteil, Half-up auf ganze Prozent).
"""
from __future__ import annotations

import json
import random
import shutil
import subprocess
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from core.presentation_rounding import format_goal_bps_as_probability, format_goal_probability_pct, probability_bps
from services.optimizer.goal_attribution import weighted_shortfall_p25
from services.optimizer.objective import certify_success_indicator
from services.portfolio_engine import _monte_carlo_goal_summary
from services.portfolio_engine_mc_simulation import _percentile, _shortfall_threshold_value
from test_goal_scoring_horizon import _make_policy

N = 1000
COUNTS = (745, 749, 750, 751)
_FRONT = Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend"


def _oracle_text(exact: Fraction, shortfall_positive: bool) -> str:
    """Erwartete Anzeige aus dem exakten Anteil (ganze Prozent, Half-up)."""
    pct = exact * 100
    rounded = int(pct + Fraction(1, 2))  # Half-up, pct >= 0
    if exact < Fraction(3, 4) and rounded == 75:
        assert shortfall_positive
        return "< 75 %"
    return f"{rounded} %"


# ── SOLL: Optimierung (gleich und ungleich gewichtet) ─────────────────────


def _soll(count: int, weights: np.ndarray | None):
    rng = random.Random(count)
    success = np.array([1] * count + [0] * (N - count), dtype=np.int8)
    order = list(range(N))
    rng.shuffle(order)
    success = success[order]
    shortfall = np.where(success == 1, 0.0, 4_000_000.0)
    weight_sum = None if weights is None else float(np.sum(weights))
    estimate = certify_success_indicator(success, tau=0.5, weights_arr=weights, weight_sum=weight_sum,
                                         validation_seed=None)
    p25 = weighted_shortfall_p25(shortfall, weights)
    if weights is None:
        exact = Fraction(count, N)
    else:
        ratios = [Fraction(*float(w).as_integer_ratio()) for w in weights]
        exact = sum((r for r, s in zip(ratios, success) if s), Fraction(0)) / sum(ratios, Fraction(0))
    return estimate["probability"], p25, exact


@pytest.mark.parametrize("count", COUNTS)
def test_soll_equal_weights_boundary_display_matches_the_fraction_oracle(count):
    probability, p25, exact = _soll(count, None)
    assert (p25 == 0) == (exact >= Fraction(3, 4))
    text = format_goal_probability_pct(probability * 100, p25)
    assert text == _oracle_text(exact, p25 > 0), (count, probability, p25, text)
    if count < 750:
        assert text == "< 75 %" and p25 == 4_000_000  # vorher «75 %» neben CHF 40'000
    else:
        assert text == "75 %" and p25 == 0


@pytest.mark.parametrize("seed", range(40))
def test_soll_weighted_display_never_shows_75_next_to_a_shortfall(seed):
    rng = np.random.default_rng(seed)
    weights = rng.uniform(0.2, 1.8, N)
    weights = weights / weights.sum()
    count = int(rng.integers(740, 760))
    probability, p25, exact = _soll(count, weights)
    assert (p25 == 0) == (exact >= Fraction(3, 4))  # exakte Schwelle (C-H355-02)
    text = format_goal_probability_pct(probability * 100, p25)
    assert not (text == "75 %" and p25 > 0), (seed, probability, exact, p25)
    if p25 > 0:
        assert exact < Fraction(3, 4)
    bps = int(round(probability * 10_000))  # Bericht/Reporting: probability_bps
    assert not (format_goal_bps_as_probability(bps, p25) == "75 %" and p25 > 0)


# ── IST: Simulation ohne Interpolation ─────────────────────────────────────

T = 10_000_000


def _wealth_goal():
    return SimpleNamespace(
        id="haus", label="Haus", goal_type="Vermoegensziel", goal_scope="Beratungsvermoegen",
        pension_pillar=None, rank=1, hardness="Primaer", weight_bps=0, probability_pct=None,
        target_amount_rappen=0, target_wealth_rappen=T, target_return_bps=0, start_date=None,
        target_date=None, horizon_years=5, is_ongoing=0, frequency=None, value_mode="nominal",
    )


def _ist(count: int):
    rng = random.Random(1000 + count)
    values = [T] * count + [0] * (N - count)
    rng.shuffle(values)
    return _monte_carlo_goal_summary(
        _wealth_goal(), path_values_by_year=[list(values) for _ in range(6)],
        annualized_return_samples_bps=[300] * N, inflation_series_bps=[0] * 6,
        advisory_wealth_rappen=100_000_00, total_wealth_rappen=100_000_00, start_year=2026,
        horizon_years=5, policy=_make_policy(),
    )


@pytest.mark.parametrize("count", COUNTS)
def test_ist_success_and_shortfall_follow_the_same_threshold(count):
    summary = _ist(count)
    exact = Fraction(count, N)
    assert summary["success_rate_pct"] == int(round(count / N * 100))
    shortfall = summary["pessimistic_shortfall_rappen"]
    assert (shortfall == 0) == (exact >= Fraction(3, 4)), (count, shortfall)
    # H-358 w4g5: angezeigt wird success_rate_bps (exakt half-up), nie das Float-round.
    assert summary["success_rate_bps"] == count * 10
    text = format_goal_bps_as_probability(summary["success_rate_bps"], shortfall)
    assert text == _oracle_text(exact, shortfall > 0), (count, text)
    if count == 750:
        assert text == "75 %" and shortfall == 0  # vorher «75 %» neben CHF 25'000 (Interpolation)
    if count in (745, 749):
        assert text == "< 75 %" and shortfall == T


def test_interpolation_was_the_cause_at_exactly_750():
    """Gegenprobe: die alte Rechnung (interpoliertes P25) gibt bei 750/1'000
    einen Fehlbetrag > 0, die Schwelle ohne Interpolation 0."""
    values = [0] * 250 + [T] * 750
    assert T - _percentile(values, 0.25) == 2_500_000
    assert T - _shortfall_threshold_value(values) == 0


@pytest.mark.parametrize("n", [1, 2, 3, 4, 7, 999, 1000, 1001, 1002])
def test_threshold_is_the_largest_value_reached_by_three_quarters(n):
    rng = random.Random(n)
    values = [rng.randint(0, 5) for _ in range(n)]
    threshold = _shortfall_threshold_value(values)
    assert Fraction(sum(v >= threshold for v in values), n) >= Fraction(3, 4)
    larger = [v for v in set(values) if v > threshold]
    assert all(Fraction(sum(x >= v for x in values), n) < Fraction(3, 4) for v in larger)


# ── App (SOLL/IST-Tabelle) und PDF ───────────────────────────────────────


def _app_cells(soll_rows, ist_rows):
    import html as _html
    import re

    out = _app_html(soll_rows, ist_rows)
    assert "<\u00a075" not in out and "< 75" not in out  # «<» escaped im HTML
    rows = re.findall(r"<tr style=\"border-bottom:1px solid var\(--bg2\)\">(.*?)</tr>", out)
    cells = [[_html.unescape(c) for c in re.findall(r"<td[^>]*>([^<]*)", row)] for row in rows]
    return [(c[1], c[2]) for c in cells]


def _app_html(soll_rows, ist_rows):
    if shutil.which("node") is None:
        pytest.skip("node fehlt")
    harness = (
        "var DOM={};function mk(id){return {id:id,innerHTML:'',style:{},dataset:{},attrs:{},textContent:'',"
        "setAttribute:function(k,v){this.attrs[k]=v;},parentNode:null};}"
        "DOM['aa-goal-sollist']=mk('aa-goal-sollist');"
        "var document={readyState:'complete',getElementById:function(id){return DOM[id]||null;},"
        "createElement:function(){return mk('');}};"
        "function escapeHtml(v){return String(v==null?'':v).replace(/&/g,'&amp;').replace(/</g,'&lt;')"
        ".replace(/>/g,'&gt;');}"
        "var AresRounding=require(" + json.dumps(str(_FRONT / "presentation-rounding.js")) + ");"
        # wie ares-main-12.js fmtProbPct (Typografie screen)
        "function fmtProbPct(p){return AresRounding.formatProbabilityPct(p,{typography:'screen'});}"
        "function formatRappen(v){return 'CHF '+String(v/100);}"
        "function goalStatusView(){return {tone:'var(--n6)'};}function goalAmpelLegendHtml(){return '';}"
    )
    script = (harness + (_FRONT / "goal-analysis-integrity.js").read_text(encoding="utf-8")
              + "\nrenderGoalAchievementSollIst(" + json.dumps({"goal_analysis": soll_rows,
                                                               "current_goal_analysis": ist_rows})
              + ");console.log(JSON.stringify(DOM['aa-goal-sollist'].innerHTML));")
    done = subprocess.run(["node", "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout.strip().splitlines()[-1])


def _screen(text: str) -> str:
    return " ".join(text.replace("\u202f", " ").replace("\u00a0", " ").split())


def test_app_soll_and_ist_columns_at_the_boundary():
    soll_rows, ist_rows, expected = [], [], []
    for count in COUNTS:
        probability, p25, exact = _soll(count, None)
        summary = _ist(count)
        soll_rows.append({"goal_id": f"g{count}", "label": f"Ziel {count}", "success_probability_source": "optimizer",
                          "success_probability": probability, "path_success_rate_pct": summary["success_rate_pct"],
                          "goal_shortfall": {"evaluation_status": "evaluated", "source": "optimizer",
                                             "shortfall_p25_rappen": p25, "currency": "CHF"}})
        ist_rows.append({"goal_id": f"g{count}", "path_success_rate_pct": summary["success_rate_pct"],
                         "path_success_rate_bps": summary["success_rate_bps"],
                         "pessimistic_shortfall_rappen": summary["pessimistic_shortfall_rappen"]})
        expected.append((
            format_goal_probability_pct(probability_bps(probability) / 100, p25, typography="screen"),
            format_goal_probability_pct(summary["success_rate_bps"] / 100, summary["pessimistic_shortfall_rappen"],
                                        typography="screen"),
        ))
    cells = _app_cells(soll_rows, ist_rows)
    assert cells == expected  # App == Python, Zeichen fuer Zeichen
    flat = [(_screen(s), _screen(i)) for s, i in cells]
    # H-358 w4g5: derselbe Anteil, dieselbe Anzeige in SOLL und IST (vorher IST «74 %» bei 745).
    assert flat == [("< 75 %", "< 75 %"), ("< 75 %", "< 75 %"), ("75 %", "75 %"), ("75 %", "75 %")], flat


def test_app_soll_rule_only_with_shortfall_of_the_same_source():
    """Simulationswert neben einem Fehlbetrag der Optimierung: keine Grenzregel
    ueber zwei Quellen (die Zahl bleibt die gerundete)."""
    row = {"goal_id": "g", "label": "Ziel", "path_success_rate_pct": 75,
           "goal_shortfall": {"evaluation_status": "evaluated", "source": "optimizer",
                              "shortfall_p25_rappen": 100, "currency": "CHF"}}
    cells = _app_cells([row], [{"goal_id": "g", "path_success_rate_pct": 75, "pessimistic_shortfall_rappen": 0}])
    assert [(_screen(s), _screen(i)) for s, i in cells] == [("75 %", "75 %")]


def _strategy_pdf_texts(rows):
    from io import BytesIO

    from pypdf import PdfReader
    from reportlab.lib.pagesizes import A4
    from reportlab.platypus import SimpleDocTemplate

    from services.pdf.components.goal_achievability import make_goal_achievability_table

    buffer = BytesIO()
    SimpleDocTemplate(buffer, pagesize=A4).build([make_goal_achievability_table(rows)])
    return " ".join(" ".join((p.extract_text() or "").split()) for p in PdfReader(BytesIO(buffer.getvalue())).pages)


def test_strategy_pdf_bars_at_the_boundary():
    rows = []
    for count in COUNTS:
        probability, p25, _exact = _soll(count, None)
        rows.append({"goal_id": f"g{count}", "label": f"Ziel {count}", "target_kind": "wealth_at_t",
                     "probability": probability, "status": "knapp", "hardness": "primary",
                     "evaluation_scope": "priority_funded", "shortfall_p25_rappen": p25})
    rows.append({"evaluation_scope": "joint_plan", "probability": 0.5, "goal_ids": []})
    text = _strategy_pdf_texts(rows)
    assert text.count("< 75 %") == 2 and text.count("75 %") == 4, text  # «< 75 %» enthaelt «75 %»


def test_advisory_pdf_goal_table_at_the_boundary():
    from io import BytesIO

    from pypdf import PdfReader
    from reportlab.lib.pagesizes import A4
    from reportlab.platypus import SimpleDocTemplate

    from services.pdf.documents import advisory_report as ar

    goals = []
    for count in COUNTS:
        probability, p25, _exact = _soll(count, None)
        goals.append({"label": f"Ziel {count}", "goal_type": "Vermoegensziel", "target_date": "2031-12-31",
                      "target_amount_rappen": 40_000_00, "hardness": "primär", "status": "knapp",
                      "probability_bps": probability_bps(probability),
                      "goal_shortfall": {"evaluation_status": "evaluated", "source": "optimizer",
                                         "shortfall_p25_rappen": p25, "currency": "CHF",
                                         "reference_kind": "target_amount_nominal"}})
    styles = ar.make_advisory_styles()
    buffer = BytesIO()
    SimpleDocTemplate(buffer, pagesize=A4).build([ar._goals_table(goals, styles, currency="CHF")])
    text = " ".join(" ".join((p.extract_text() or "").split()) for p in PdfReader(BytesIO(buffer.getvalue())).pages)
    assert text.count("< 75 %") == 2 and text.count("75 %") == 4, text
    assert ar._optimizer_shortfall({"evaluation_status": "evaluated", "source": "simulation",
                                    "shortfall_p25_rappen": 5}) is None


def test_reporting_goals_table_uses_the_boundary_formatter_with_the_optimizer_shortfall():
    src = (_FRONT / "reporting" / "src" / "pages" / "Goals.tsx").read_text(encoding="utf-8")
    assert "formatGoalBpsAsProbability(g.probability_bps, optimizerShortfall(g.goal_shortfall))" in src
    assert "entry.source !== 'optimizer'" in src


@pytest.mark.parametrize("count", COUNTS)
def test_ist_payment_stream_scope_paid_on_time_follows_the_same_threshold(count):
    """IST/SOLL-Simulation, Ausgabe auf dem Scope-Pfad (K-01): Erfolg = an jeder
    Faelligkeit gedeckt, Fehlbetrag = Ziel - Schwelle der puenktlich bezahlten
    Betraege (ohne Interpolation)."""
    from services.portfolio_engine_mc_simulation import _goal_scope_success

    own = 100_000
    rng = random.Random(2000 + count)
    column = [0] * count + [-own] * (N - count)  # 0: gedeckt, -own: Rate ganz unbezahlt
    rng.shuffle(column)
    plan_entry = {"scope": 0, "due_columns": (1,), "own_total_rappen": own, "own_by_column": {1: own},
                  "rank_by_column": {1: own}, "member_key": ("g",), "rank_members_by_column": {}}
    result = _goal_scope_success(plan_entry, [[[0] * N, column]])
    exact = Fraction(count, N)
    assert result["success_rate_pct"] == int(round(count / N * 100))
    assert result["success_rate_bps"] == count * 10  # H-358 w4g5
    shortfall = own - result["paid_on_time_p25"]
    assert (shortfall == 0) == (exact >= Fraction(3, 4)), (count, shortfall)
    assert format_goal_bps_as_probability(result["success_rate_bps"], shortfall) == _oracle_text(exact, shortfall > 0)
    if count == 750:
        assert shortfall == 0  # interpoliert waeren es 25'000 Rappen


def test_app_ist_payment_stream_shortfall_is_marked_as_sum():
    """H-358 N6: auch die IST-Zelle eines Zahlungsstroms nennt «(Summe)»; ein
    Einmalziel nicht, ein fehlender Wert bleibt «—»."""
    def soll(goal_id, kind):
        return {"goal_id": goal_id, "label": goal_id, "path_success_rate_pct": 60,
                "goal_shortfall": {"evaluation_status": "evaluated", "source": "simulation",
                                   "shortfall_p25_rappen": 100_000, "currency": "CHF", "reference_kind": kind}}
    rows = [soll("strom", "payment_stream_total_nominal"), soll("haus", "target_amount_nominal"),
            soll("leer", "payment_stream_total_nominal")]
    ist = [{"goal_id": "strom", "path_success_rate_pct": 55, "pessimistic_shortfall_rappen": 150_000},
           {"goal_id": "haus", "path_success_rate_pct": 55, "pessimistic_shortfall_rappen": 150_000},
           {"goal_id": "leer", "path_success_rate_pct": None, "pessimistic_shortfall_rappen": None}]
    if shutil.which("node") is None:
        pytest.skip("node fehlt")
    import re

    cells = _app_cells(rows, ist)  # (SOLL-Wkt., IST-Wkt.) -- Fehlbetrag-Zellen separat lesen
    assert len(cells) == 3
    script_out = _app_html(rows, ist)
    ist_cells = re.findall(r'<td data-shortfall="ist"[^>]*>([^<]*)</td>', script_out)
    assert ist_cells == ["CHF 1500 (Summe)", "CHF 1500", "—"], ist_cells
