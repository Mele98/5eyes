"""H-333 (Codex, C-H333-01, P1) und H-330 (Pruefer A1173c, Runde 3) zu W4-4.

C-H333-01: Die Untergrenze «mindestens x %» kam aus einem auf ganze Prozent
GERUNDETEN Anteil -- 996 von 1'000 Verlaeufen ergaben «mindestens 100 %».
Jetzt traegt die Reihe Zaehler und Nenner, der Satz nennt die gezaehlten
Verlaeufe («in 996 von 1'000 simulierten Verläufen»), die Untergrenze im
Datensatz ist floor(100 k / N), Altdaten ohne Zaehler behaupten keine Schranke.
Raender 0, 1, N-1, N in API, PDF (Bericht, Anlagestrategie), App, Reporting.

H-330: R1 Platzierung vieler Ziele (Achsenmarken als Hindernis, «ausserhalb»
teurer als ein Konflikt, waagrechte Kandidaten, Nummern mit Schluessel), R2
HeadKeepingTable ohne LayoutError, R3 kein Hinweis bei Mandatsvorgabe, R4
Querschnitt mit Reserve, H1 Alter im Satz, H2 erste Zeile in Bericht und
Anlagestrategie gleich, H3 beide Definitionen dokumentiert. Isoliert: keine DB.
"""
from __future__ import annotations

import json
import random
import re
from pathlib import Path

import pytest

from tests.test_h325_w4_4_review import FAN_A, FAN_B, GOALS, _paths, _render_app_longevity
from tests.test_w4_4_longevity_planning_quantile import COUPLE, _mandate, clock  # noqa: F401 (Fixture)

ROOT = Path(__file__).resolve().parents[2]
REPORTING_TEST = ROOT / "ares-desktop" / "frontend" / "reporting" / "src" / "pages" / "goalsLongevity.test.tsx"
EDGE_KS = (0, 1, 750, 756, 996, 999, 1000)


def _pct_half_up(k: int, n: int) -> int:
    """mcq4 (N1/N4): DIE Prozentregel als exaktes Orakel -- HALF_UP aus dem Bruch
    k/n, 0 < p < 1 auf 1..99 (nur k=0 / k=n zeigen 0 / 100). Z. B. 1/1000 -> 1,
    996/1000 -> 99 (vorher Banker's round: 0 bzw. 100)."""
    if k <= 0:
        return 0
    if k >= n:
        return 100
    return min(99, max(1, (200 * k + n) // (2 * n)))


def _longevity_for(k: int, n: int = 1000, *, end: int = 2070, comparison: int = 2074, basis: str = "firm",
                   counts: bool = True):
    """Lauf mit ``n`` Pfaden, davon ``k`` bis Ende ``end`` aufgebraucht (letzte
    Spalte), echte Reihen-Funktionen der Engine aus Offsets."""
    from services.portfolio_engine_mc_simulation import (
        _depletion_cumulative_paths, _depletion_cumulative_pct, with_longevity_depletion,
    )

    columns = end - 2026 + 2
    offsets = [columns - 1] * k + [None] * (n - k)
    mc = {"seed": 1, "start_year": 2026, "target_depletion_cumulative_pct_by_column": _depletion_cumulative_pct(offsets, columns)}
    if counts:
        mc["target_depletion_cumulative_paths_by_column"] = _depletion_cumulative_paths(offsets, columns)
    longevity = {"planning_year": end, "planning_quantile_bps": 5000, "planning_basis": basis,
                 "comparison_year": comparison, "comparison_quantile_bps": 8000, "couple": True,
                 "table_verified": True}
    return with_longevity_depletion({"years": end - 2026 + 1, "sentence": "x", "longevity": longevity}, mc)["longevity"]


def _paths_text(k: int, n: int = 1000) -> str:
    n_text = f"{n:,}".replace(",", "'")
    if k == 0:
        return f"in keinem der {n_text} simulierten Verläufe aufgebraucht"
    if k == n:
        return f"in allen {n_text} simulierten Verläufen aufgebraucht"
    return f"in {k:,} von {n_text} simulierten Verläufen aufgebraucht".replace(",", "'")


# ------------------------------------------------------------ C-H333-01 -----

@pytest.mark.parametrize("k,lower,shown", [(750, 75, "75 %"), (756, 75, "76 %"), (996, 99, "> 99 %"),
                                           (1000, 100, "100 %"), (0, 0, "0 %"), (1, 0, "< 1 %"), (999, 99, "> 99 %")])
def test_codex_case_never_claims_more_than_counted(k, lower, shown):
    """Probe lower.py (H-333): 1'000 Pfade, Ende der Simulation 2026, Vergleich
    2027. 756 und 996 ergaben «mindestens 76 %» bzw. «mindestens 100 %» --
    tatsaechlich belegt sind 75.6 und 99.6 %."""
    longevity = _longevity_for(k, end=2026, comparison=2027)
    items = longevity["depletion"]["items"]
    assert items[0] == {"year": 2026, "pct": _pct_half_up(k, 1000), "depleted_paths": k, "paths": 1000,
                        "probability_text": shown}
    assert items[1] == {"year": 2027, "pct": None, "depleted_paths": k, "paths": 1000, "lower_bound_pct": lower}
    assert lower * 1000 <= 100 * k < (lower + 1) * 1000  # floor, nie aufgerundet
    lines = longevity["lines"]
    assert lines[-2] == f"Wahrscheinlichkeit, dass das Vermögen der Anlagestrategie aufgebraucht ist, bis Ende 2026: {shown}."
    assert lines[-1] == (f"Bis Ende 2026 ist das Vermögen der Anlagestrategie {_paths_text(k)}; die Jahre danach "
                         "bis Ende 2027 sind nicht simuliert; mit dem Planungsstandard 80-%-Wert reicht die "
                         "Simulation bis Ende 2027.")
    assert not any("mindestens" in line for line in lines)


def test_lower_bound_is_the_floor_for_any_count():
    from core.longevity_policy import depletion_lower_bound_pct

    rng = random.Random(333)
    for _ in range(2000):
        n = rng.randint(1, 20_000)
        k = rng.choice([0, 1, n - 1, n, rng.randint(0, n)])
        k = max(0, min(n, k))
        lower = depletion_lower_bound_pct(k, n)
        assert 100 * lower <= 100 * 100 * k / n * 1 and lower <= 100 * k / n < lower + 1
    assert depletion_lower_bound_pct(996, 1000) == 99 and depletion_lower_bound_pct(756, 1000) == 75


# H-399 D3 (CIO): «< 1 %» nur, wenn HALF_UP 0 ergibt und p > 0. 5/1000 -> 100 p =
# Fraction(1, 2) -> HALF_UP 1 -> «1 %» (vorher «< 1 %», Rest der Banker's-Grenze).
@pytest.mark.parametrize("k,n,text", [
    (0, 1000, "0 %"), (1, 1000, "< 1 %"), (4, 1000, "< 1 %"), (5, 1000, "1 %"), (6, 1000, "1 %"),
    (994, 1000, "99 %"), (995, 1000, "> 99 %"), (999, 1000, "> 99 %"), (1000, 1000, "100 %"), (1, 3, "33 %"),
    (2, 3, "67 %"),
])
def test_probability_text_never_shows_0_or_100_unless_exact(k, n, text):
    """H-399 D4: EINE Regel -- der Rechenkern setzt ``format_probability(k/n)``
    ein, customer_terms fuegt nur ein; ohne Zaehler (Altdaten) «nicht berechnet»."""
    from core.customer_terms import _longevity_depletion_part
    from services.portfolio_engine_mc_simulation import _longevity_depletion_item

    series = [0, _pct_half_up(k, n)]
    item = _longevity_depletion_item(series, 2026, 2026, 2026, ([0, k], n))
    assert item["probability_text"] == text
    assert _longevity_depletion_part(item) == f"bis Ende 2026: {text}"
    assert _longevity_depletion_part({"year": 2026, "pct": 76}) == "bis Ende 2026: nicht berechnet"


def test_old_runs_without_counts_claim_no_bound():
    for k in (0, 756, 996, 1000):
        longevity = _longevity_for(k, end=2026, comparison=2027, counts=False)
        assert longevity["depletion"]["items"][1] == {"year": 2027, "pct": None}
        assert longevity["lines"][-1] == (
            "Wahrscheinlichkeit, dass das Vermögen der Anlagestrategie bis Ende 2027 aufgebraucht ist: nicht "
            "berechnet (die Simulation reicht bis Ende 2026; mit dem Planungsstandard 80-%-Wert reicht die "
            "Simulation bis Ende 2027).")
        assert not any("mindestens" in line for line in longevity["lines"])


@pytest.mark.parametrize("bad", [
    {"paths": 1000, "depleted": [0, 5, 3]},          # fallend
    {"paths": 10, "depleted": [0, 11, 11]},          # k > N
    {"paths": 0, "depleted": [0, 0, 0]},             # kein Nenner
    {"paths": 1000, "depleted": [0, 5]},             # andere Laenge als die Reihe
    {"paths": True, "depleted": [0, 1, 1]},
    [0, 1, 1],
])
def test_inconsistent_counts_give_no_bound(bad):
    from services.portfolio_engine_mc_simulation import with_longevity_depletion

    mc = {"seed": 1, "start_year": 2026, "target_depletion_cumulative_pct_by_column": [0, 1, 1],
          "target_depletion_cumulative_paths_by_column": bad}
    longevity = {"planning_year": 2027, "planning_quantile_bps": 5000, "planning_basis": "firm",
                 "comparison_year": 2030, "comparison_quantile_bps": 8000, "couple": False}
    out = with_longevity_depletion({"years": 2, "sentence": "x", "longevity": longevity}, mc)["longevity"]
    assert "lower_bound_pct" not in out["depletion"]["items"][1]
    assert "nicht berechnet" in out["lines"][-1]


def test_engine_counts_come_from_the_same_offsets():
    from services.portfolio_engine_mc_simulation import (
        _depletion_cumulative_paths, _depletion_cumulative_pct, _sequence_of_returns_depletion,
    )

    rng = random.Random(1333)
    for _ in range(200):
        columns = rng.randint(2, 50)
        offsets = [rng.choice([None, rng.randint(0, columns + 2)]) for _ in range(rng.randint(1, 400))]
        counts = _depletion_cumulative_paths(offsets, columns)
        assert counts["paths"] == len(offsets) and len(counts["depleted"]) == columns
        assert counts["depleted"] == sorted(counts["depleted"]) and counts["depleted"][-1] <= len(offsets)
        assert _depletion_cumulative_pct(offsets, columns) == [_pct_half_up(k, len(offsets)) for k in counts["depleted"]]
        assert counts["depleted"][-1] == sum(1 for o in offsets if o is not None and 0 <= o < columns)
        if all(o is None or o < columns for o in offsets):
            assert _depletion_cumulative_pct(offsets, columns)[-1] == _sequence_of_returns_depletion(offsets, 2026)[0]


@pytest.mark.parametrize("k", EDGE_KS)
def test_edges_identical_in_report_strategy_and_app(k):
    """Dieselben Saetze vom Server in Beratungsbericht, Anlagestrategie und App."""
    from reportlab.platypus import KeepTogether, Paragraph

    from services.pdf.documents.advisory_report import _longevity_flowables, make_advisory_styles
    from services.pdf.documents.anlagestrategie import _longevity_section
    from services.pdf.styles import make_paragraph_styles

    longevity = _longevity_for(k)
    lines = longevity["lines"]

    def texts(flowables):
        out = []
        for f in flowables:
            for p in (f._content if isinstance(f, KeepTogether) else [f]):
                if isinstance(p, Paragraph):
                    out.append(p.getPlainText())
        return out

    report = texts(_longevity_flowables(longevity, make_advisory_styles()))
    strategy = texts(_longevity_section(longevity, make_paragraph_styles()))
    for line in lines[-2:]:
        assert line in report and line in strategy, line
    assert _render_app_longevity({"lines": lines}) == lines
    assert not any("mindestens" in t and "%" in t for t in report + strategy)


def test_reporting_edge_table_equals_the_server_lines():
    """Reporting druckt die Serverzeilen; die Tabelle im Vitest-Test
    (goalsLongevity.test.tsx) ist genau die Ausgabe von customer_terms."""
    source = REPORTING_TEST.read_text(encoding="utf-8")
    block = source[source.index("const DEPLETION_EDGE_LINES"):source.index("};", source.index("const DEPLETION_EDGE_LINES"))]
    table = {}
    for match in re.finditer(r"(\d+): \[\s*(['\"])(.*?)\2,\s*(['\"])(.*?)\4,\s*\]", block, re.S):
        table[int(match.group(1))] = [match.group(3), match.group(5)]
    assert sorted(table) == [0, 1, 750, 756, 996, 1000]
    for k, expected in table.items():
        assert _longevity_for(k)["lines"][-2:] == expected, k
    assert "it.each([0, 1, 750, 756, 996, 1000])" in source


def test_no_longevity_text_says_mindestens_percent():
    from core import customer_terms

    for name in dir(customer_terms):
        if name.startswith("LONGEVITY_") and isinstance(getattr(customer_terms, name), str):
            assert not re.search(r"mindestens \{?\w*\}? ?%", getattr(customer_terms, name)), name


# ------------------------------------------------------------- R3 ----------

def test_override_gets_no_hint_about_the_planning_standard():
    """Vorgabe im Mandat: ein anderer Standard aenderte nichts -- kein Hinweis."""
    longevity = _longevity_for(300, end=2060, comparison=2070, basis="override")
    assert longevity["lines"][-1] == ("Bis Ende 2060 ist das Vermögen der Anlagestrategie in 300 von 1'000 "
                                      "simulierten Verläufen aufgebraucht; die Jahre danach bis Ende 2070 sind "
                                      "nicht simuliert.")
    old = _longevity_for(300, end=2060, comparison=2070, basis="override", counts=False)
    assert old["lines"][-1].endswith("(die Simulation reicht bis Ende 2060).")


# ------------------------------------------------------------- R1 ----------

def _analyse(drawing):
    from reportlab.graphics.shapes import Line, String

    from services.pdf.components.advisory_palette import COLOR_INK_MUTED, FONT_SANS_BOLD, FONT_SANS_TABULAR
    from services.pdf.components.mc_paths_chart import label_box, tick_label_box

    items = list(drawing.contents)
    axis = next(i for i in items if isinstance(i, Line) and i.x1 == i.x2 and i.strokeColor == COLOR_INK_MUTED)
    base = next(i for i in items if isinstance(i, Line) and i.y1 == i.y2 and i.strokeColor == COLOR_INK_MUTED)
    bounds = (axis.x1, min(axis.y1, axis.y2), base.x2, max(axis.y1, axis.y2))
    labels = [(i.text, label_box(i.x, i.y, i.text, i.textAnchor)) for i in items
              if isinstance(i, String) and i.fontName == FONT_SANS_BOLD and i.fontSize == 7]
    ticks = [tick_label_box(i.x, i.y, i.text) for i in items
             if isinstance(i, String) and i.fontName == FONT_SANS_TABULAR and i.textAnchor == "middle"]
    return bounds, labels, ticks, items


def _goal_set(rng, n_goals):
    names = ["Eigenmittel Ferienhaus", "Ausbildung Kinder", "Schenkung an Tochter", "Weltreise",
             "Einkommensbrücke Pension", "Ziel Nummer 2", "Renovation Wohnung", "Auto", "Familienvermögen"]
    span, first = rng.randint(1, 8), rng.randint(2027, 2045)
    return [{"goal_id": f"g{k}", "label": f"{rng.choice(names)} {first + rng.randint(0, span - 1)}",
             "target_amount_rappen": rng.randint(50_000, 1_200_000) * 100,
             "target_date": f"{first + rng.randint(0, span - 1)}-{rng.randint(1, 12):02d}-28",
             "status": rng.choice(["erreichbar", "nicht_erreichbar"])} for k in range(n_goals)]


@pytest.mark.parametrize("fan", [FAN_B, FAN_A], ids=["B", "A"])
def test_random_dense_goals_never_overlap_texts_or_ticks(fan):
    """Eigenschaftstest (H-330 R1): 3-8 Ziele in 1-8 Jahren, Betraege CHF
    50'000-1.2 Mio. -- nie Text auf Text (Mindestabstand), nie Text auf einer
    Achsenmarke, nie ausserhalb der Zeichenflaeche. Vorher: ab 4 Zielen 63-78 %
    auf Achsenmarken, ab 5 Zielen Text auf Text."""
    from services.pdf.components.mc_paths_chart import (
        NUMBER_MIN_GAP_X, TEXT_MIN_GAP_X, boxes_overlap, boxes_too_close, build_mc_paths_drawing,
    )

    rng = random.Random(330)
    paths = _paths(fan)
    for n_goals in range(3, 9):
        for _ in range(12):
            goals = _goal_set(rng, n_goals)
            bounds, labels, ticks, _ = _analyse(build_mc_paths_drawing(paths, goals, currency="CHF"))
            for k, (text, box) in enumerate(labels):
                assert bounds[0] <= box[0] and box[2] <= bounds[2] and bounds[1] <= box[1] and box[3] <= bounds[3], (text, goals)
                assert not any(boxes_overlap(box, tick) for tick in ticks), (text, goals)
                for other, obox in labels[k + 1:]:
                    # H-338 N2: zwei Nummern mit eigenem (kleinerem) Mindestabstand, nie beruehrend.
                    gap = NUMBER_MIN_GAP_X if text[0].isdigit() and other[0].isdigit() else TEXT_MIN_GAP_X
                    assert not boxes_too_close(box, obox, gap), (text, other, goals)


def test_axis_ticks_are_obstacles_for_the_labels(monkeypatch):
    """H-330 R1: Achsenmarken sind Hindernis. Der Platzierer bekommt genau die
    gezeichneten Marken; eine Beschriftung auf einer Marke zaehlt als Konflikt
    (dann Nummern), «ausserhalb» kostet mehr als ein Konflikt."""
    from services.pdf.components import mc_paths_chart as chart

    seen = []
    real = chart._LabelPlacer

    class Spy(real):
        def __init__(self, **kwargs):
            seen.append(list(kwargs.get("obstacles") or ()))
            super().__init__(**kwargs)

    monkeypatch.setattr(chart, "_LabelPlacer", Spy)
    _, _, ticks, _ = _analyse(chart.build_mc_paths_drawing(_paths(FAN_B), GOALS, currency="CHF"))
    assert seen and seen[0] and sorted(seen[0]) == sorted(ticks)

    bounds = (0.0, 0.0, 400.0, 200.0)
    placer = real(bounds=bounds, series=[], goal_line_xs=[], marker_boxes=[], obstacles=[(90.0, 90.0, 210.0, 110.0)])
    placer.place("Ziel", [("middle", 150.0, 98.0, 0.0)], None)
    assert placer.conflicts == 1
    assert chart.LABEL_COST_OUTSIDE > chart.LABEL_COST_TEXT
    free = real(bounds=bounds, series=[], goal_line_xs=[], marker_boxes=[])
    free.place("Ziel", [("middle", 150.0, 98.0, 0.0)], None)
    assert free.conflicts == 0


def test_dense_goals_fall_back_to_numbers_with_a_key():
    from reportlab.graphics.shapes import String

    from services.pdf.components.advisory_palette import FONT_SANS, FONT_SANS_TABULAR
    from services.pdf.components.mc_paths_chart import build_mc_paths_drawing

    goals = [{"goal_id": f"g{k}", "label": f"Einkommensbrücke Pension Teil {k}", "target_amount_rappen": (60_000 + 40_000 * k) * 100,
              "target_date": f"{2040 + k % 2}-06-30", "status": "erreichbar"} for k in range(1, 9)]
    for k in range(9, 13):
        goals.append({"goal_id": f"g{k}", "label": f"Familienvermögen Stufe {k}", "target_amount_rappen": 80_000_00 * k,
                      "target_date": "2041-06-30", "status": "nicht_erreichbar"})
    bounds, labels, ticks, items = _analyse(build_mc_paths_drawing(_paths(FAN_A), goals, currency="CHF"))
    # H-338 N2: Nummern (einzeln oder benachbart zusammengefasst «3–5») decken 1..N genau einmal.
    shown = []
    for text, _ in labels:
        if text[0].isdigit():
            if "–" in text:
                first, last = text.split("–")
                shown += list(range(int(first), int(last) + 1))
            else:
                shown += [int(part) for part in text.split(", ")]
    assert sorted(shown) == list(range(1, len(goals) + 1))
    below = [i for i in items if isinstance(i, String) and i.textAnchor == "start" and i.y < bounds[1] - 7 * 2.835]
    key_numbers = [i.text for i in below if i.fontName == FONT_SANS_TABULAR]
    key_names = [i.text for i in below if i.fontName == FONT_SANS]
    # Nummern in der Zeitfolge, dann nach Betrag (H-338: Nachbarn haben Nachbarnummern).
    order = sorted(goals, key=lambda g: (g["target_date"][:4], g["target_amount_rappen"]))
    assert key_numbers == [str(k) for k in range(1, len(goals) + 1)] and key_names == [g["label"] for g in order]


def test_fixture_fans_keep_names_and_leaders_point_at_their_dot():
    from reportlab.graphics.shapes import Line

    from services.pdf.components.mc_paths_chart import build_mc_paths_drawing

    for fan in (FAN_B, FAN_A):
        _, labels, _, items = _analyse(build_mc_paths_drawing(_paths(fan), GOALS, currency="CHF"))
        assert not any(text.isdigit() for text, _ in labels)  # Fixtures: Namen, kein Schluessel
    stack = [{"goal_id": f"g{k}", "label": f"Ziel Nummer {k}", "target_amount_rappen": (100_000 + 150_000 * k) * 100,
              "target_date": "2033-06-30", "status": "erreichbar"} for k in range(1, 7)]
    _, labels, _, items = _analyse(build_mc_paths_drawing(_paths(FAN_B), stack, currency="CHF"))
    leaders = [i for i in items if isinstance(i, Line) and i.strokeWidth == 0.4]
    assert leaders, "abgesetzte Beschriftungen brauchen eine Fuehrungslinie"
    goal_x = next(i.x1 for i in items if isinstance(i, Line) and i.strokeDashArray)
    assert all(abs(line.x1 - goal_x) < 0.01 for line in leaders)


# ------------------------------------------------------------- R2 ----------

def test_head_keeping_table_never_raises_on_very_tall_rows():
    from io import BytesIO

    from pypdf import PdfReader
    from reportlab.lib.pagesizes import A4
    from reportlab.platypus import SimpleDocTemplate, Spacer, Table

    from services.pdf.fonts import HeadKeepingTable

    height = SimpleDocTemplate(BytesIO(), pagesize=A4).height
    rows = [["Kopf", "x"]] + [[f"Zeile{i}", "y"] for i in range(3)]
    for cls in (Table, HeadKeepingTable):
        for before in ([], [Spacer(1, 100)]):
            buf = BytesIO()
            table = cls(rows, colWidths=[200, 100], repeatRows=1, rowHeights=[20] + [0.6 * height] * 3)
            SimpleDocTemplate(buf, pagesize=A4).build([*before, table])  # kein LayoutError
            text = " ".join(page.extract_text() or "" for page in PdfReader(BytesIO(buf.getvalue())).pages)
            assert all(f"Zeile{i}" in text for i in range(3)), (cls.__name__, before)


# ------------------------------------------------------------- R4 ----------

def test_strategy_depletion_year_with_reserve():
    """Neue Laeufe: Reservekonto im SOLL-Pfad (reserve_accounting_basis) ->
    Sockel 0 -> dasselbe Jahr wie Faecher und App. Altlauf mit Sockel: nennt er
    ein anderes Jahr, steht «einschliesslich externer Reserve» dabei."""
    from core.depletion_display import depletion_note, fan_depletion_points
    from routers.pdf_reports import strategy_target_depletion_note
    from tests.test_k2_nachtrag1_frontend_units import _run

    labels = [str(2026 + i) for i in range(8)]
    series = [500_000_00, 300_000_00, 100_000_00, -50_000_00, -200_000_00, -350_000_00, -500_000_00, -650_000_00]
    fan_year = next(p for p in fan_depletion_points({"time_axis": labels, **{k: series for k in
                    ("p5", "p10", "p25", "p50", "p75", "p90")}}) if p["key"] == "p50")["year"]
    app = _run("EL['v']={previousElementSibling:{textContent:''},title:''};"
               "F.markProjectionDepletion('v',-1,{monte_carlo:{target_p50_series_rappen:" + json.dumps(series)
               + ",year_labels:" + json.dumps(labels) + "}});return EL['v'].previousElementSibling.textContent;")
    plain = strategy_target_depletion_note(labels, series, 0)
    assert plain == app == f"Vermögen aufgebraucht bis Ende {fan_year}" == depletion_note(labels, series)
    shifted = strategy_target_depletion_note(labels, series, 100_000_00)  # Jahr verschiebt sich
    assert shifted == f"Vermögen aufgebraucht bis Ende {int(fan_year) + 1} (einschliesslich externer Reserve)"
    assert strategy_target_depletion_note(labels, series, 10_000_00) == plain  # gleiches Jahr: kein Zusatz
    source = (ROOT / "ares-backend" / "routers" / "pdf_reports.py").read_text(encoding="utf-8")
    assert '0 if mc.get("reserve_accounting_basis")' in source
    main12 = (ROOT / "ares-desktop" / "frontend" / "ares-main-12.js").read_text(encoding="utf-8")
    assert "function aaReserveSockelRappen(result,mc){if(mc&&mc.reserve_accounting_basis)return 0;" in main12


# ------------------------------------------------------------- H1 ----------

def test_sentence_names_the_age_in_the_year(clock):
    from core.customer_terms import _longevity_share_text, longevity_lines
    from services.mortality.horizon import longevity_planning_summary

    s = longevity_planning_summary(_mandate(5000), client=COUPLE, reference_year=2026)
    assert s["ages_at_reference"] == [65, 63]  # 1961 / 1963
    assert longevity_lines(s)[0].endswith("im Jahr 2055 noch ihren Geburtstag (94 bzw. 92 Jahre).")
    single = longevity_planning_summary(_mandate(5000), client=None, reference_year=2026)
    assert longevity_lines(single)[0].endswith(f"im Jahr {single['planning_year']} noch "
                                               f"{single['planning_year'] - 1961} Jahre alt.")
    assert _longevity_share_text(44, True, 2070, [94, 94]).endswith("(beide 94 Jahre).")
    # Raender: nie «0 von 100» und nie «100 von 100».
    assert " Weniger als 1 von 100 Personen" in _longevity_share_text(0, False, 2070, [99])
    assert "Bei mehr als 99 von 100 Paaren" in _longevity_share_text(100, True, 2030, [70, 68])
    assert " 1 von 100 Personen Ihres Alters und Geschlechts wird " in _longevity_share_text(1, False, 2080, [110])
    # Altdaten ohne Alter: bisheriger Satz.
    assert _longevity_share_text(44, True, 2070).endswith("ihren Geburtstag im Jahr 2070.")


# ------------------------------------------------------------- H2 ----------

def test_first_line_is_the_same_in_report_and_strategy(clock):
    from reportlab.platypus import KeepTogether, Paragraph

    from core.customer_terms import longevity_horizon_lines
    from services.mortality.horizon import longevity_planning_summary
    from services.pdf.documents.anlagestrategie import _longevity_section
    from services.pdf.styles import make_paragraph_styles
    from services.portfolio_engine_mc_simulation import with_longevity_depletion

    sentence = "Prognosehorizont bis Ende 2059 (34 Kalenderjahre 2026–2059), hergeleitet aus der Lebenserwartung."
    summary = longevity_planning_summary(_mandate(8000), client=COUPLE, reference_year=2026)
    longevity = with_longevity_depletion({"years": 34, "sentence": sentence, "longevity": summary}, {})["longevity"]
    merged = longevity_horizon_lines(sentence, longevity)
    block = _longevity_section(longevity, make_paragraph_styles(), horizon_sentence=sentence)[0]
    texts = [p.getPlainText() for p in block._content if isinstance(p, Paragraph)] if isinstance(block, KeepTogether) else []
    assert texts[1:1 + len(merged)] == merged  # [0] ist der Titel
    # Ohne Satz (Altlauf) die Zeilen wie bisher.
    block = _longevity_section(longevity, make_paragraph_styles())[0]
    assert [p.getPlainText() for p in block._content if isinstance(p, Paragraph)][1] == longevity["lines"][0]
    source = (ROOT / "ares-backend" / "routers" / "pdf_reports.py").read_text(encoding="utf-8")
    assert 'horizon_sentence=((engine_payload or {}).get("projection_horizon") or {}).get("sentence")' in source


# ------------------------------------------------------------- H3 ----------

def test_both_depletion_definitions_are_documented():
    import core.depletion_display as dd

    doc = dd.__doc__
    assert "Pfad-Ebene" in doc and "<= 0" in doc and "strikt < 0" in doc and "_first_depletion_offset" in doc
