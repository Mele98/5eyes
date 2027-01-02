"""CIO-Folgeauftrag 31.12.: Zielwert doppelt (P2-1), Medianvermoegen nach den
Abfluessen hoeher priorisierter Ziele (P2-2), Zeitmarke eines Zahlungsstroms im
Faecher (P3-3) und Strategie-Notiz ohne fremde Spalte (P3-5).

Orakel mit Fraction bzw. von Hand; Stichtage eingefroren.
"""
from __future__ import annotations

import re
import sys
from datetime import date
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import pytest

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from test_zielwk_recurring_goal_measurement import START, STICHTAGE, _run, _stream  # noqa: E402

from core.customer_terms import (  # noqa: E402
    GOAL_VALUE_COLUMN_NOTE,
    GOAL_VALUE_DUE_LABEL,
    GOAL_VALUE_TODAY_LABEL,
    goal_date_text,
    goal_value_parts,
    goal_value_text,
)
from core.goal_metric_contract import build_goal_shortfall_snapshot, goal_shortfall_entries, goal_shortfall_note  # noqa: E402
from services.valuation_clock import bound_valuation_date  # noqa: E402

REPO = TESTS_DIR.parent.parent
FRONTEND = REPO / "ares-desktop" / "frontend"


def _one_time(year0: int, *, amount=300_000_00, value_mode="nominal", rank=1, goal_id="haus", offset=4):
    return SimpleNamespace(
        id=goal_id, label=goal_id, goal_type="Einmalige_Ausgabe", goal_family="Ausgabe",
        goal_scope="Beratungsvermögen", rank=rank, weight_bps=5000, hardness="Primär", value_mode=value_mode,
        probability_pct=None, target_amount_rappen=amount, target_wealth_rappen=0, target_return_bps=0,
        frequency=None, start_date=None, target_date=f"{year0 + offset}-06-30",
        horizon_years=None, is_ongoing=0, pension_pillar=None,
    )


# ── P2-1: beide Werte, eine Wertbasis je Spalte ─────────────────────────────

def test_goal_value_text_format_is_fixed():
    """zielwk2 (CIO 8): hoechstens zwei Teile, «heute · fällig»; Strom mit
    «Jahresbetrag» und dem Jahr der ersten Zahlung; Renditeziel «4.50 % p.a.»."""
    assert goal_value_text(goal_value_parts("CHF 180'000", "CHF 196'820")) == "CHF 180'000 heute · CHF 196'820 fällig"
    assert goal_value_parts("CHF 180'000", "CHF 196'820") == ["CHF 180'000 heute ·", "CHF 196'820 fällig"]
    assert goal_value_parts(None, "CHF 5") == [f"CHF 5 {GOAL_VALUE_DUE_LABEL}"]
    assert goal_value_parts("CHF 5", None) == [f"CHF 5 {GOAL_VALUE_TODAY_LABEL}"]
    assert goal_value_parts("CHF 180'000", "CHF 196'820", payment_span=[2033, 2042]) == [
        "Jahresbetrag CHF 180'000", "heute · CHF 196'820 fällig"]
    assert goal_value_parts(None, "CHF 5", payment_span=[2033, 2042]) == ["Jahresbetrag CHF 5 fällig"]
    assert goal_value_parts(None, None, return_text="4.50 %") == ["4.50 % p.a."]
    assert goal_value_parts("CHF 1", None, return_text="4.50 %") == ["CHF 1 heute"]  # Betrag vor Rendite
    assert goal_value_parts(None, None, fallback_text="CHF 60'000 real") == ["CHF 60'000 real"]
    assert goal_value_text(goal_value_parts(None, None)) == "—"
    assert goal_date_text("31.12.2042", [2033, 2042]) == "2033–2042"
    assert goal_date_text("31.12.2033", [2033, 2033]) == "2033"
    assert goal_date_text("30.09.2028", None) == "30.09.2028"
    assert goal_date_text(None, [2042, 2033]) == "—"  # ungueltige Spanne
    assert "ß" not in GOAL_VALUE_COLUMN_NOTE + GOAL_VALUE_TODAY_LABEL + GOAL_VALUE_DUE_LABEL


@pytest.mark.parametrize("stichtag", STICHTAGE)
@pytest.mark.parametrize("value_mode", ["real", "nominal"])
def test_one_time_goal_carries_today_and_due_value(stichtag, value_mode):
    """Hand: Teuerung 200 bps; Faelligkeit 30.6. (year0+4). zielwk2 (CIO
    01.01.2027 Punkt 6): Faktor aus der exakten Laufzeit ab Stichtag
    (ACT/365.25, Fraction-Orakel) wie Solver/Reserve -- vorher (1.02)^4 ab
    Jahresbeginn, unabhaengig vom Stichtag."""
    from test_zielwk2_inflation_time import _oracle_factor

    year0 = stichtag.year
    with bound_valuation_date(stichtag):
        goal = _one_time(year0, value_mode=value_mode)
        rows, _summaries, _scopes, _mc = _run([goal], year0, inflation_bps=200)
    row = rows["haus"]
    factor = _oracle_factor([200], stichtag, date(year0 + 4, 6, 30))
    if value_mode == "real":
        assert row["target_today_rappen"] == 300_000_00
        assert row["target_due_rappen"] == round(Fraction(300_000_00) * factor)
    else:
        assert row["target_due_rappen"] == 300_000_00
        assert row["target_today_rappen"] == round(Fraction(300_000_00) / factor)
    # zielwk2 (CIO 7): keine Bezeichnungsfelder mehr; den Text bildet der Server.
    assert "target_value_today_label" not in row and "target_value_due_label" not in row
    # Geteiltes Feld unveraendert: target_amount_rappen bleibt der gerechnete Wert.
    assert row["target_amount_rappen"] == row["target_due_rappen"]


def test_stream_value_pair_is_the_annual_amount_at_first_payment():
    year0 = 2027
    with bound_valuation_date(date(2027, 1, 2)):
        goal = _stream(year0, amount=100_000_00, value_mode="real")
        rows, _s, _sc, _mc = _run([goal], year0, inflation_bps=100)
    row = rows["rente"]
    # erste Zahlung 1.1. (year0+2): exakte Laufzeit ab 02.01.2027 (zielwk2, CIO 6)
    from test_zielwk2_inflation_time import _oracle_factor

    assert row["target_today_rappen"] == 100_000_00
    assert row["target_due_rappen"] == round(Fraction(100_000_00) * _oracle_factor([100], date(2027, 1, 2),
                                                                                  date(year0 + 2, 1, 1)))


def test_snapshot_and_entries_carry_the_pair_and_span():
    rows = [{"goal_id": "g", "label": "g", "rank": 1, "goal_type": "Wiederkehrende_Ausgabe",
             "evaluation_status": "evaluated", "pessimistic_shortfall_rappen": 0,
             "target_today_rappen": 180_000_00, "target_due_rappen": 196_820_00,
             "payment_span_years": [2029, 2036]}]
    snap = build_goal_shortfall_snapshot(rows, currency="CHF", as_of="2026-12-31")
    import json

    entries = goal_shortfall_entries(json.dumps(snap))
    assert entries["g"]["target_today_rappen"] == 180_000_00
    assert entries["g"]["target_due_rappen"] == 196_820_00
    assert entries["g"]["payment_span_years"] == [2029, 2036]
    bad = dict(rows[0], payment_span_years=[2036, 2029], target_due_rappen=-1)
    entries = goal_shortfall_entries(json.dumps(build_goal_shortfall_snapshot([bad], currency="CHF", as_of="x")))
    assert entries["g"]["payment_span_years"] is None and entries["g"]["target_due_rappen"] is None


def test_report_pdf_cell_shows_both_values():
    from services.pdf.documents.advisory_report import _goal_target_cell

    text = _goal_target_cell({"target_amount_rappen": 196_820_00, "target_today_rappen": 180_000_00,
                              "target_due_rappen": 196_820_00}, "CHF")
    assert text.replace("\u00a0", " ") == "CHF 180'000 heute · CHF 196'820 fällig"
    # je Teil unbrechbar, umbrechen nur nach « · » (hoechstens zwei Zeilen)
    assert text.split(" ") == ["CHF\u00a0180'000\u00a0heute\u00a0·", "CHF\u00a0196'820\u00a0fällig"]


def test_strategy_table_gets_target_column_and_note_matches_columns():
    """P3-5: der Satz «der Zielwert ist dort der Jahresbetrag» steht nur, wenn die
    Tabelle eine Spalte Zielwert hat."""
    from services.pdf.components.ziele_table import make_goal_shortfall_section

    entry = {"goal_id": "g", "evaluation_status": "evaluated", "shortfall_p25_rappen": 0, "currency": "CHF",
             "source": "simulation", "reference_kind": "payment_stream_total_nominal", "reference_rappen": 800_000_00,
             "success_probability_ppm": 1_000_000}
    from core.customer_terms import goal_value_display
    from core.presentation_rounding import goal_value_formatters

    without = make_goal_shortfall_section([{"rank": 1, "label": "g", "goal_shortfall": entry}])
    text_without = _flow_text(without)
    assert "Zielwert" not in text_without
    pair = dict(entry, target_today_rappen=180_000_00, target_due_rappen=196_820_00, payment_span_years=[2033, 2042])
    with_pair = make_goal_shortfall_section([{"rank": 1, "label": "g", "goal_shortfall": pair,
                                              **goal_value_display(pair, amount=goal_value_formatters("CHF")[0],
                                                                   percent=goal_value_formatters("CHF")[1])}])
    text_with = _flow_text(with_pair)
    assert "Jahresbetrag CHF 180'000 heute · CHF 196'820 fällig" in text_with.replace("\u2019", "'").replace("\u00a0", " ")  # zielwk2: Teile ungebrochen
    # zielwk2 (Strategie-Fussnote): «Jahresbetrag» genau einmal in der Fussnote
    assert GOAL_VALUE_COLUMN_NOTE in text_with
    assert text_with.count("der Zielwert ist dort der Jahresbetrag") == 0
    assert goal_shortfall_note([entry], target_column=False).count("Zielwert") == 0


def _flow_text(flowables) -> str:
    from reportlab.platypus import Paragraph, Table

    out: list[str] = []

    def walk(obj):
        if isinstance(obj, Paragraph):
            out.append(obj.getPlainText())
        elif isinstance(obj, Table):
            for row in obj._cellvalues:
                for cell in row:
                    walk(cell)
        elif isinstance(obj, (list, tuple)):
            for item in obj:
                walk(item)
        elif hasattr(obj, "_content"):
            walk(obj._content)
        elif isinstance(obj, str):
            out.append(obj)

    walk(flowables)
    return " ".join(out)


# ── P2-2: Medianvermoegen nach den Abfluessen hoeher priorisierter Ziele ─────

@pytest.mark.parametrize("stichtag", STICHTAGE)
def test_median_wealth_of_lower_goal_is_after_higher_outflows(stichtag):
    """Hand (0 % Rendite): Rang 1 Einmalziel 300'000 in Spalte 3, Rang 2
    Einmalziel 200'000 in Spalte 5. Medianvermoegen von Rang 2 an seiner
    Faelligkeit = 1 Mio. - 300'000 (nach Rang 1, vor dem eigenen Abfluss, A-8);
    deterministisch und Faecher identisch."""
    year0 = stichtag.year
    with bound_valuation_date(stichtag):
        first = _one_time(year0, amount=300_000_00, goal_id="erst", offset=2)
        second = _one_time(year0, amount=200_000_00, goal_id="zweit", rank=2, offset=4)
        rows, summaries, _scopes, _mc = _run([first, second], year0)
    assert rows["zweit"]["projected_value_rappen"] == START - 300_000_00
    assert summaries["zweit"]["projected_value_p50_rappen"] == START - 300_000_00
    assert summaries["zweit"]["success_rate_pct"] == 100 == summaries["erst"]["success_rate_pct"]


def test_s02_one_time_goal_after_reserved_stream():
    """S-02 deterministisch auch fuer ein Einmalziel: Rang 1 Strom 8 x 100'000
    (Spalten 3..10), Rang 2 Einmalziel 300'000 in Spalte 5. Frei nach voller
    Reservierung: 1 Mio. - 800'000 = 200'000 -> gedeckt 200'000, Fehlbetrag
    100'000. Vorher (S-02 alt): Pfad in Spalte 5 = 1 Mio. - 300'000 (drei
    Raten) >= 300'000 -> «erreicht», zusammen 1.1 Mio. gedeckt."""
    year0 = 2027
    with bound_valuation_date(date(2027, 1, 2)):
        stream = _stream(year0, amount=100_000_00, goal_id="rente", rank=1)
        house = _one_time(year0, amount=300_000_00, goal_id="haus", rank=2, offset=4)
        rows, summaries, _scopes, _mc = _run([stream, house], year0)
    assert summaries["haus"]["success_rate_pct"] == 0
    assert summaries["haus"]["pessimistic_shortfall_rappen"] == 100_000_00
    assert rows["haus"]["achievement_score"] == summaries["haus"]["score"]
    assert summaries["rente"]["success_rate_pct"] == 100


# ── P3-3: Zeitmarke eines Zahlungsstroms ────────────────────────────────────

@pytest.mark.parametrize("stichtag", STICHTAGE)
def test_stream_row_carries_payment_span(stichtag):
    year0 = stichtag.year
    with bound_valuation_date(stichtag):
        rows, _s, _sc, _mc = _run([_stream(year0), _one_time(year0, rank=2)], year0)
    assert rows["rente"]["payment_span_years"] == [year0 + 2, year0 + 9]
    assert rows["haus"]["payment_span_years"] is None


def test_pdf_fan_draws_stream_as_time_span_without_threshold():
    from reportlab.graphics.shapes import Circle, Rect

    from services.pdf.components.mc_paths_chart import _build_mc_paths_drawing, goal_span_indices

    axis = [str(2027 + i) for i in range(11)]
    paths = {"time_axis": axis, "p5": [100.0] * 11, "p10": [100.0] * 11, "p25": [100.0] * 11,
             "p50": [100.0] * 11, "p75": [100.0] * 11, "p90": [100.0] * 11, "p95": [100.0] * 11}
    goal = {"goal_id": "rente", "label": "Rente", "target_amount_rappen": 10_000_000.0,
            "target_date": "2036-12-31", "payment_span_years": [2029, 2036], "status": "erreicht"}
    assert goal_span_indices(goal, axis) == (3, 10)
    assert goal_span_indices(dict(goal, payment_span_years=[2020, 2050]), axis) == (1, 10)
    assert goal_span_indices(dict(goal, payment_span_years=[2040, 2050]), axis) is None
    drawing, _hard, _soft = _build_mc_paths_drawing(paths, [goal], width_mm=160, height_mm=80, currency="CHF",
                                                     numbered=False, merge_mm=None)
    shapes = list(drawing.contents)
    # kein Punkt auf einer Vermoegenshoehe, dafuer ein Zeitbalken
    assert not [s for s in shapes if isinstance(s, Circle)]
    bars = [s for s in shapes if isinstance(s, Rect) and getattr(s, "fillOpacity", None) == 0.45]
    assert len(bars) == 1
    # Skala nicht auf den Jahresbetrag (100'000) erweitert: Faecher 100 Rappen
    ticks = [s.text for s in shapes if getattr(s, "text", None) and "CHF" in str(s.text)]
    assert not any("Mio" in t or "100'000" in t for t in ticks)


def test_app_and_react_use_the_span_field():
    main = (FRONTEND / "ares-main-12.js").read_text(encoding="utf-8")
    integrity = (FRONTEND / "goal-analysis-integrity.js").read_text(encoding="utf-8")
    chart = (FRONTEND / "reporting" / "src" / "components" / "MonteCarloPathsChart.tsx").read_text(encoding="utf-8")
    assert "valueK:span?null:target/100000" in main
    assert "if(g.span){aaFanDrawGoalSpan(" in main
    assert "function aaFanGoalSpan(g,labels)" in integrity and "payment_span_years" in integrity
    assert re.search(r"goal\.payment_span_years\)\s*\{", chart) and "goalSpanIndices(goal)" in chart
    assert "!g.payment_span_years ? g.target_amount_rappen" in chart


def test_app_span_function_runs_in_node(tmp_path):
    import shutil
    import subprocess

    node = shutil.which("node")
    if node is None:
        pytest.skip("node fehlt")
    src = (FRONTEND / "goal-analysis-integrity.js").read_text(encoding="utf-8")
    body = src[src.index("function aaFanGoalSpan(g,labels){"):src.index("function aaFanDrawGoalSpan(")]
    script = tmp_path / "span.js"
    script.write_text(body + """
const labels=['2027','2028','2029','2030','2031'];
console.log(JSON.stringify([
  aaFanGoalSpan({payment_span_years:[2029,2030]},labels),
  aaFanGoalSpan({payment_span_years:[2020,2040]},labels),
  aaFanGoalSpan({payment_span_years:[2040,2041]},labels),
  aaFanGoalSpan({},labels)]));
""", encoding="utf-8")
    out = subprocess.run([node, str(script)], capture_output=True, text=True, timeout=60, check=True).stdout.strip()
    assert out == '[{"first":3,"last":4},{"first":1,"last":4},null,null]'


def test_overlapping_streams_get_their_own_lane():
    from reportlab.graphics.shapes import Rect

    from services.pdf.components.mc_paths_chart import _build_mc_paths_drawing

    axis = [str(2027 + i) for i in range(16)]
    flat = [100.0] * 16
    paths = {"time_axis": axis, **{key: flat for key in ("p5", "p10", "p25", "p50", "p75", "p90", "p95")}}
    goals = [
        {"goal_id": "leb", "label": "Lebenshaltung", "target_amount_rappen": 1.0, "target_date": "2039-12-31",
         "payment_span_years": [2030, 2039]},
        {"goal_id": "rente", "label": "Pension", "target_amount_rappen": 1.0, "target_date": "2042-12-31",
         "payment_span_years": [2033, 2042]},
        {"goal_id": "spaet", "label": "Spaet", "target_amount_rappen": 1.0, "target_date": "2041-12-31",
         "payment_span_years": [2040, 2041]},
    ]
    drawing, _h, _s = _build_mc_paths_drawing(paths, goals, width_mm=160, height_mm=80, currency="CHF",
                                               numbered=False, merge_mm=None)
    bars = sorted((s for s in drawing.contents if isinstance(s, Rect) and getattr(s, "fillOpacity", None) == 0.45),
                  key=lambda s: s.x)
    assert len(bars) == 3
    # 2030-39 Bahn 0, 2033-42 ueberlappt -> Bahn 1, 2040-41 ueberlappt nur 2033-42 -> Bahn 0
    assert bars[0].y == bars[2].y < bars[1].y


def test_app_lanes_run_in_node(tmp_path):
    import shutil
    import subprocess

    node = shutil.which("node")
    if node is None:
        pytest.skip("node fehlt")
    src = (FRONTEND / "goal-analysis-integrity.js").read_text(encoding="utf-8")
    body = src[src.index("function aaFanSpanLanes(list){"):]
    script = tmp_path / "lanes.js"
    script.write_text(body + """
const l=aaFanSpanLanes([{span:{first:4,last:13}},{span:null},{span:{first:7,last:16}},{span:{first:14,last:15}}]);
console.log(JSON.stringify(l.map(function(g){return g.lane===undefined?null:g.lane;})));
""", encoding="utf-8")
    out = subprocess.run([node, str(script)], capture_output=True, text=True, timeout=60, check=True).stdout.strip()
    assert out == "[0,null,1,0]"
