"""H-325 (Pruefer A1173b, PR #1173 Runde 2 «ACCEPTED mit Auflagen»): Darstellung
und Wortlaut der Langlebigkeit.

N1 Beschriftungen im Faecher (85 mm, weisser Hintergrund, Ausweichen vor
Medianlinie, Ziellinien und anderen Texten), N2 Zieltabelle nie mit nur einer
Zeile am Seitenende, N3 eine Schreibweise «aufgebraucht bis Ende JJJJ» in allen
Kanaelen (Quelle core/depletion_display, Waechter), N4 erste Achsenmarke
«heute», N5 Untergrenze und Weg zum Wert nach dem Ende der Simulation, N6
Wortlaut passend zu S(t), N7 Herkunft des Planungsstandards nur Beratersicht,
Nebenbefund EIN Satz fuer Prognose- und Planungshorizont. Isoliert: keine
Live-DB, keine Datenbank.
"""
from __future__ import annotations

import json
import random
from fractions import Fraction
import re
from pathlib import Path

import pytest

from tests.test_w4_4_longevity_planning_quantile import COUPLE, _mandate, clock  # noqa: F401 (Fixture)

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "ares-backend"
FRONTEND = ROOT / "ares-desktop" / "frontend"

# Faecher der Bilder (feste UUIDs, H-325-Render), in CHF 1'000: Fixture B (Paar,
# 80-%-Wert) und Fixture A (Mortalitaets-Simulation). Start 2026, 50 Spalten.
FAN_B = {
    "p10": [2700, 2519, 2663, 2581, 2776, 2998, 3118, 3249, 2877, 2579, 2230, 1883, 1505, 1144, 718, 323, -91, -539, -760, -983, -1208, -1436, -1665, -1897, -2131, -2368, -2606, -2847, -3091, -3336, -3584, -3834, -4087, -4342, -4600, -4860, -5123, -5389, -5656, -5927, -6200, -6476, -6755, -7036, -7320, -7607, -7897, -8189, -8485, -8783],
    "p25": [2700, 2647, 2850, 2816, 3093, 3363, 3566, 3736, 3454, 3180, 2884, 2575, 2252, 1931, 1574, 1216, 809, 399, 202, -17, -242, -470, -699, -931, -1165, -1402, -1640, -1881, -2125, -2370, -2618, -2868, -3121, -3376, -3634, -3894, -4157, -4423, -4691, -4961, -5234, -5510, -5789, -6070, -6354, -6641, -6931, -7223, -7519, -7817],
    "p50": [2700, 2803, 3075, 3114, 3467, 3824, 4077, 4374, 4201, 4036, 3814, 3567, 3296, 3062, 2703, 2434, 2123, 1742, 1596, 1457, 1301, 1106, 924, 744, 550, 335, 107, -135, -378, -624, -872, -1122, -1375, -1630, -1888, -2148, -2411, -2676, -2944, -3215, -3488, -3764, -4042, -4324, -4608, -4895, -5184, -5477, -5772, -6071],
    "p75": [2700, 2967, 3319, 3441, 3922, 4380, 4767, 5148, 5057, 4981, 4888, 4815, 4629, 4554, 4328, 4112, 3885, 3655, 3609, 3566, 3554, 3504, 3461, 3356, 3316, 3220, 3203, 3171, 2985, 2951, 2907, 2679, 2606, 2493, 2336, 2117, 1974, 1798, 1590, 1476, 1260, 992, 725, 451, 188, -92, -381, -674, -969, -1268],
    "p90": [2700, 3130, 3559, 3808, 4349, 4996, 5435, 6026, 6089, 6092, 6123, 6195, 6219, 6178, 6193, 6207, 6260, 6074, 6353, 6493, 6676, 6728, 6867, 7029, 7120, 7238, 7307, 7436, 7698, 7859, 7959, 8148, 8305, 8769, 8903, 8702, 8867, 9116, 9263, 9458, 9886, 9927, 10390, 10583, 10926, 11446, 11509, 12087, 11825, 12206],
}
FAN_A = {
    "p10": [2700, 2481, 2600, 2481, 2660, 2855, 2923, 3009, 2614, 2267, 1874, 1453, 1061, 676, 2211, 1800, 1389, 982, 785, 584, 352, 143, -79, -311, -545, -781, -1020, -1261, -1504, -1750, -1998, -2248, -2501, -2756, -3014, -3274, -3537, -3802, -4070, -4341, -4614, -4890, -5168, -5450, -5734, -6021, -6310, -6603, -6898, -7197],
    "p25": [2700, 2608, 2785, 2708, 2931, 3175, 3314, 3459, 3116, 2756, 2418, 2054, 1683, 1289, 2855, 2506, 2146, 1736, 1540, 1361, 1195, 1031, 818, 606, 379, 161, -64, -305, -548, -794, -1042, -1292, -1545, -1800, -2058, -2318, -2581, -2846, -3114, -3385, -3658, -3934, -4212, -4494, -4778, -5065, -5354, -5647, -5942, -6241],
    "p50": [2700, 2771, 2991, 2978, 3277, 3594, 3808, 4040, 3794, 3526, 3194, 2903, 2603, 2290, 3906, 3592, 3287, 2976, 2857, 2765, 2602, 2460, 2340, 2166, 1987, 1842, 1654, 1478, 1277, 1085, 880, 642, 400, 154, -98, -359, -621, -887, -1155, -1425, -1698, -1974, -2253, -2534, -2818, -3105, -3395, -3687, -3983, -4281],
    "p75": [2700, 2930, 3239, 3303, 3699, 4117, 4412, 4764, 4582, 4428, 4213, 4035, 3789, 3550, 5193, 5018, 4827, 4505, 4508, 4472, 4446, 4418, 4385, 4308, 4186, 4145, 4037, 3901, 3801, 3671, 3569, 3400, 3333, 3179, 3113, 2946, 2852, 2732, 2619, 2350, 2139, 1970, 1757, 1491, 1283, 1099, 802, 503, 212, -72],
    "p90": [2700, 3091, 3486, 3647, 4122, 4611, 5040, 5509, 5443, 5467, 5394, 5218, 5056, 4898, 6719, 6537, 6534, 6370, 6546, 6602, 6746, 6977, 7018, 7014, 7009, 7129, 7213, 7258, 7295, 7344, 7484, 7534, 7612, 7735, 7605, 7796, 7818, 8190, 8309, 8297, 8187, 8350, 8365, 8790, 8523, 8844, 8842, 9051, 8916, 9297],
}
GOALS = [
    {"goal_id": "g1", "label": "Eigenmittel Ferienhaus 2028", "target_amount_rappen": 600_000_00,
     "target_date": "2028-09-30", "status": "erreichbar"},
    {"goal_id": "g2", "label": "Familienvermögen 2035", "target_amount_rappen": 8_500_000_00,
     "target_date": "2035-12-31", "status": "nicht_erreichbar"},
    {"goal_id": "g3", "label": "Einkommensbrücke Pension", "target_amount_rappen": 180_000_00,
     "target_date": "2042-12-31", "status": "erreichbar"},
]


def _paths(fan: dict) -> dict:
    from core.depletion_display import fan_axis_tick_indices, fan_axis_year_labels

    time_axis = [str(2026 + c) for c in range(len(fan["p50"]))]
    axis = fan_axis_year_labels(time_axis)
    out = {"time_axis": time_axis, "axis_year_labels": axis, "axis_tick_indices": fan_axis_tick_indices(axis)}
    out.update({k: [v * 100_000 for v in values] for k, values in fan.items()})
    out["p5"] = out["p10"]
    return out


def _labels(drawing):
    """In-Plot-Beschriftungen (fett, 7 pt) samt Rechteck und Hintergrund davor."""
    from reportlab.graphics.shapes import Rect, String

    from services.pdf.components.advisory_palette import FONT_SANS_BOLD
    from services.pdf.components.mc_paths_chart import label_box

    items = list(drawing.contents)
    out = []
    for i, item in enumerate(items):
        if isinstance(item, String) and item.fontName == FONT_SANS_BOLD and item.fontSize == 7:
            halo = items[i - 1]
            out.append({"text": item.text, "box": label_box(item.x, item.y, item.text, item.textAnchor),
                        "halo": halo if isinstance(halo, Rect) else None})
    return out


def _geometry(drawing):
    from reportlab.graphics.shapes import Line, PolyLine

    median = next(i for i in drawing.contents if isinstance(i, PolyLine) and i.strokeWidth == 1.8)
    pts = list(median.points)
    median_points = list(zip(pts[0::2], pts[1::2]))
    goal_xs = [i.x1 for i in drawing.contents if isinstance(i, Line) and i.strokeDashArray]
    return median_points, goal_xs


# ------------------------------------------------------------- N1 ----------

@pytest.mark.parametrize("fan", [FAN_B, FAN_A], ids=["B", "A"])
def test_fan_labels_never_overlap_and_keep_off_the_median_and_goal_lines(fan):
    """Bilder 62 mm (H-325 N1): Medianlinie durch «Eigenmittel Ferienhaus 2028»
    und «Einkommensbrücke Pension», Ziellinien durch Beschriftungen,
    «Einkommensbrücke Pension» und die Verzehr-Marke 1 mm nebeneinander. Jetzt:
    85 mm, jede Beschriftung mit weissem Hintergrund, kein Text naeher als der
    Mindestabstand, keiner auf der Medianlinie oder einer fremden Ziellinie."""
    from reportlab.lib import colors
    from reportlab.lib.units import mm

    from services.pdf.components.mc_paths_chart import (
        LABEL_HALO_OPACITY, boxes_overlap, boxes_too_close, build_mc_paths_drawing, polyline_hits_box,
    )
    from services.pdf.documents.advisory_report import FAN_HEIGHT_MM

    drawing = build_mc_paths_drawing(_paths(fan), GOALS, currency="CHF", height_mm=FAN_HEIGHT_MM)
    labels = _labels(drawing)
    texts = [label["text"] for label in labels]
    # H-330 R1: die Verzehr-Marke wird zuerst gesetzt, die Ziele weichen ihr aus.
    assert texts[0].startswith("Median aufgebraucht bis Ende ") and texts[1:] == [g["label"] for g in GOALS]
    median, goal_xs = _geometry(drawing)
    for k, label in enumerate(labels):
        halo = label["halo"]
        assert halo is not None and halo.fillColor == colors.white and halo.fillOpacity == LABEL_HALO_OPACITY
        assert (halo.x, halo.y, halo.x + halo.width, halo.y + halo.height) == pytest.approx(label["box"])
        assert not polyline_hits_box(median, label["box"]), label["text"]
        x0, _, x1, _ = label["box"]
        crossed = [gx for gx in goal_xs if x0 < gx < x1]
        # Eine fremde Ziellinie nur, wenn es keine Lage ohne sie gibt (Text breiter
        # als der Abstand der Ziele); der weisse Hintergrund unterbricht die Linie.
        assert not crossed or _unavoidable(drawing, label, crossed), label["text"]
        for other in labels[k + 1:]:
            assert not boxes_too_close(label["box"], other["box"]), (label["text"], other["text"])
    # Kontrolle der Pruefung selbst: die alte Lage (62 mm, H-321) waere aufgefallen.
    assert boxes_overlap((0, 0, 10, 10), (5, 5, 15, 15)) and not boxes_overlap((0, 0, 4, 4), (5, 5, 9, 9))
    assert boxes_too_close((0, 0, 10, 10), (10 + 2 * mm, 0, 20, 10))
    assert not boxes_too_close((0, 0, 10, 10), (10 + 3.1 * mm, 0, 20, 10))


def _unavoidable(drawing, label, crossed) -> bool:
    from reportlab.lib.units import mm

    from services.pdf.components.mc_paths_chart import LABEL_OFFSETS, label_box

    own = next(g for g in _geometry(drawing)[1] if abs(g + 2.5 * mm - label["box"][0] - 1.0) < 0.5
               or abs(g - 2.5 * mm - label["box"][2] + 1.0) < 0.5)
    plot_left = min(_geometry(drawing)[0])[0]
    for side, anchor in ((1, "start"), (-1, "end")):
        for dy in LABEL_OFFSETS:
            x0, _, x1, _ = label_box(own + side * 2.5 * mm, 100 + dy, label["text"], anchor)
            if x0 >= plot_left and not any(x0 < gx < x1 for gx in crossed):
                return False
    return True


def test_depletion_label_stays_at_its_marker():
    from reportlab.lib.units import mm

    from services.pdf.components.mc_paths_chart import COLOR_P50, build_mc_paths_drawing

    for fan in (FAN_B, FAN_A):
        drawing = build_mc_paths_drawing(_paths(fan), GOALS, currency="CHF")
        marker = next(i for i in drawing.contents if type(i).__name__ == "Polygon" and i.fillColor == COLOR_P50
                      and len(i.points) == 6)
        x = marker.points[0]
        label = next(lb for lb in _labels(drawing) if lb["text"].startswith("Median aufgebraucht"))
        x0, y0, x1, _ = label["box"]
        assert x0 - 4 * mm <= x <= x1 + 4 * mm, (x0, x, x1)
        assert y0 - marker.points[3] < 15 * mm


def test_label_geometry_helpers():
    from services.pdf.components.mc_paths_chart import polyline_hits_box, segment_hits_box

    box = (10, 10, 20, 20)
    assert segment_hits_box(0, 15, 30, 15, box)        # quer durch
    assert segment_hits_box(12, 12, 14, 14, box)       # ganz innen
    assert not segment_hits_box(0, 0, 30, 5, box)      # darunter
    assert not segment_hits_box(0, 30, 9, 21, box)     # daneben
    assert polyline_hits_box([(0, 0), (15, 25), (30, 0)], box)
    assert not polyline_hits_box([(0, 0), (30, 0)], box)


def test_fan_height_stays_85_mm_in_the_report():
    source = (BACKEND / "services" / "pdf" / "documents" / "advisory_report.py").read_text(encoding="utf-8")
    assert "height_mm=FAN_HEIGHT_MM)" in source and "FAN_HEIGHT_WITH_LONGEVITY_MM" not in source


# ------------------------------------------------------------- N2 ----------

def _table_pages(space_rows: float, cls=None):
    """Ein Abstand fuellt die Seite bis auf Platz fuer Kopf + ``space_rows``
    Zeilen (je 20 pt), danach eine Tabelle mit 4 Zeilen; Rueckgabe: Text je Seite."""
    from io import BytesIO

    from pypdf import PdfReader
    from reportlab.lib.pagesizes import A4
    from reportlab.platypus import SimpleDocTemplate, Spacer

    from services.pdf.fonts import HeadKeepingTable

    rows = [["Kopf", "Wert"]] + [[f"Zeile{i}", str(i)] for i in range(1, 5)]
    table = (cls or HeadKeepingTable)(rows, colWidths=[200, 100], repeatRows=1, rowHeights=20)
    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4)
    available = doc.height - 12  # Frame-Innenabstand 6 pt oben und unten
    doc.build([Spacer(1, available - 20 * (1 + space_rows)), table])
    return [page.extract_text() or "" for page in PdfReader(BytesIO(buf.getvalue())).pages]


def test_table_never_starts_with_a_single_row_at_the_page_end():
    from reportlab.platypus import Table

    plain = _table_pages(1.5, Table)  # Gegenprobe: die normale Tabelle bricht nach 1 Zeile um
    assert "Zeile1" in plain[0] and "Zeile2" not in plain[0]
    one = _table_pages(1.5)  # Platz fuer Kopf + 1 Zeile
    assert len(one) == 2 and "Zeile1" not in one[0] and "Kopf" not in one[0]
    assert all(f"Zeile{i}" in one[1] for i in range(1, 5))
    two = _table_pages(2.5)  # Platz fuer Kopf + 2 Zeilen: Umbruch danach, Kopf wiederholt
    assert "Zeile1" in two[0] and "Zeile2" in two[0] and "Zeile3" not in two[0]
    assert "Kopf" in two[1] and "Zeile3" in two[1] and "Zeile4" in two[1]


def test_goal_tables_of_report_and_strategy_keep_their_head():
    from services.pdf.fonts import HeadKeepingTable

    for rel, needle in (
        ("services/pdf/documents/advisory_report.py", "table = HeadKeepingTable(rows, colWidths=widths, repeatRows=1)"),
        ("services/pdf/components/ziele_table.py", "table = HeadKeepingTable(rows, colWidths=col_widths, repeatRows=1)"),
        ("services/pdf/components/sollist_vergleich.py", "table = HeadKeepingTable("),
        ("services/pdf/components/goal_achievability.py", "table = HeadKeepingTable("),
    ):
        assert needle in (BACKEND / rel).read_text(encoding="utf-8"), rel
    from services.pdf.documents.advisory_report import _goals_table, make_advisory_styles

    table = _goals_table(GOALS, make_advisory_styles())
    assert isinstance(table, HeadKeepingTable) and table.repeatRows == 1


def test_identical_goal_notes_stand_once():
    from reportlab.platypus import Paragraph

    from services.pdf.documents.advisory_report import _goal_evaluation_note_flowables, make_advisory_styles

    note = "Ausgabenziel: bewertet auf dem Beratungsvermögen."
    goals = [{"label": "A", "evaluation_note": note}, {"label": "B"}, {"label": "C", "evaluation_note": note},
             {"label": "D", "evaluation_note": "Anders."}]
    texts = [f.text for f in _goal_evaluation_note_flowables(goals, make_advisory_styles()) if isinstance(f, Paragraph)]
    assert texts == [f"<b>A und C:</b> {note}", "<b>D:</b> Anders."]


# ------------------------------------------------------------- N3 ----------

OLD_WORDING = re.compile(r"[Aa]ufgebraucht ab\b|\(ab Anfang\b|«ab Anfang\b|ab Anfang '\+")


def _product_sources():
    for path in BACKEND.rglob("*.py"):
        rel = path.relative_to(BACKEND).as_posix()
        if rel.startswith(("tests/", "alembic/")) or "/node_modules/" in rel:
            continue
        yield path
    for pattern in ("*.js", "*.html"):
        for path in FRONTEND.glob(pattern):
            yield path
    for path in (FRONTEND / "reporting" / "src").rglob("*.ts*"):
        if ".test." not in path.name:
            yield path


def test_waechter_one_spelling_for_depletion():
    """Waechter H-325 N3: keine zweite Schreibweise («aufgebraucht ab JJJJ»,
    «ab Anfang JJJJ») im Produkt -- Kachel, Anlagestrategie, Faecher, App und
    Reporting sagen «aufgebraucht bis Ende JJJJ» im Achsenjahr."""
    hits = []
    for path in _product_sources():
        for no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if OLD_WORDING.search(line):
                hits.append(f"{path.relative_to(ROOT).as_posix()}:{no}: {line.strip()[:120]}")
    assert not hits, hits
    assert OLD_WORDING.search("Vermögen aufgebraucht ab 2053") and OLD_WORDING.search("(ab Anfang 2056)")
    assert OLD_WORDING.search("' (ab Anfang '+year+')'") and not OLD_WORDING.search("Faktor ab Anfang des Jahres")


def _series_cases():
    rng = random.Random(325)
    cases = [[450, 300, 150, 10, -50, -200], [5, 2, -1, -3], [100, -1, -2], [0, -1, -2], [3, 2, 1, 0, -1]]
    for _ in range(40):
        n = rng.randint(3, 30)
        start = rng.randint(1, 500)
        drop = rng.randint(1, 60)
        cases.append([start - drop * c for c in range(n)])
    return [[v * 100_000 for v in case] for case in cases]


def _k2_run(script: str):
    from tests.test_k2_nachtrag1_frontend_units import _run

    return _run(script)


def test_same_year_in_tile_fan_strategy_app_and_report():
    """Querschnitt H-325 N3: gleiches Jahr und gleicher Wortlaut in Kachel
    (depletion_note), Anlagestrategie (derselbe Aufruf in routers/pdf_reports),
    Faecher (fan_depletion_points, Marke, Satz), Reporting (Server-Satz), App
    (advisor-guidance depletionYear/depletionPhrase, Reichweite)."""
    from reportlab.graphics.shapes import String

    from core.depletion_display import (
        depletion_axis_year, depletion_note, fan_axis_year_labels, fan_depletion_note, fan_depletion_points,
    )
    from services.pdf.components.mc_paths_chart import build_mc_paths_drawing

    cases = [c for c in _series_cases() if c[0] > 0 and any(v < 0 for v in c)]
    labels_all = [[str(2026 + i) for i in range(len(c))] for c in cases]
    app = _k2_run("var cases=" + json.dumps([[labels, case] for labels, case in zip(labels_all, cases)]) + ";"
                  "return cases.map(function(c){EL['v']={previousElementSibling:{textContent:''},title:''};"
                  "var y=F.markProjectionDepletion('v',-1,{monte_carlo:{target_p50_series_rappen:c[1],year_labels:c[0]}});"
                  "return [y,EL['v'].previousElementSibling.textContent];});")
    runway = _node_runway(labels_all, cases)
    for case, labels, (app_year, app_phrase), runway_label in zip(cases, labels_all, app, runway):
        index = next(i for i, v in enumerate(case) if v < 0)
        year = depletion_axis_year(labels, index)
        assert year == fan_axis_year_labels(labels)[index]
        tile = depletion_note(labels, case)
        assert tile == f"Vermögen aufgebraucht bis Ende {year}"
        paths = {"time_axis": labels, **{k: case for k in ("p5", "p10", "p25", "p50", "p75", "p90")}}
        point = next(p for p in fan_depletion_points(paths) if p["key"] == "p50")
        assert point["year"] == year
        assert fan_depletion_note(paths).startswith(f"Vermögen im Median aufgebraucht bis Ende {year}")
        if len(labels) >= 2:
            texts = [i.text for i in build_mc_paths_drawing(paths, []).contents if isinstance(i, String)]
            assert f"Median aufgebraucht bis Ende {year}" in texts
        assert (app_year, app_phrase) == (year, tile)
        assert runway_label == f"bis Ende {year} / {index} J."
    pdf_reports = (BACKEND / "routers" / "pdf_reports.py").read_text(encoding="utf-8")
    # H-375: derselbe Aufruf, auf der Anzeige-Reihe (an die Praezision gebunden) und mit Praezisionsblock.
    assert ('target_depletion_note = strategy_target_depletion_note(\n'
            '                _mc_labels, display_series(mc, "target_p50_series_rappen"), reserve_rappen, _precision)') in pdf_reports


def _node_runway(labels_all, cases):
    from tests.test_h321_w4_4_review import _node

    return _node("var cases=" + json.dumps([[l, c] for l, c in zip(labels_all, cases)]) + ";"
                 "return cases.map(function(c){return projectionRunwayInfo(c[1],c[0]).label;});",
                 ("projectionEndOfYearText", "projectionRunwayInfo"))


def test_app_review_tile_uses_the_axis_year():
    from core.depletion_display import depletion_note
    from tests.test_kn_u_frontend_units import _run

    out = _run("""
      strategyState.allocation={buckets:[1],monte_carlo:{target_p50_series_rappen:[45000000,1000,-500,-80333600],year_labels:[2026,2044,2045,2055]},
        simulation:{year_labels:[2026,2044,2045,2055]}};
      renderStrategySummary();
      return {v:EL['sr-proj-wealth'].textContent,s:EL['sr-proj-sub'].textContent};
    """)
    note = depletion_note(["2026", "2044", "2045", "2055"], [45000000, 1000, -500, -80333600])
    assert note == "Vermögen aufgebraucht bis Ende 2044"
    assert out == {"v": "Aufgebraucht bis Ende 2044", "s": note + " (mittlerer Verlauf)"}


def test_app_depletion_risk_cell_uses_the_axis_year():
    """«Verzehr-Risiko»: target_depletion_median_year = erstes Jahr, zu dessen
    Beginn aufgebraucht (Spalte Offset) -> Achsenjahr Offset>0 ? Jahr-1 : Jahr."""
    from core.depletion_display import depletion_axis_year
    from tests.monolith_source import read_monolith_bundle

    bundle = read_monolith_bundle()
    expr = "' (bis Ende '+(year-(year>mc.start_year))+')'"
    assert expr in bundle
    labels = [str(2026 + i) for i in range(10)]
    for offset in range(10):
        median_year = 2026 + offset
        shown = median_year - (median_year > 2026)
        assert str(shown) == depletion_axis_year(labels, offset)


def test_app_helpers_are_reachable_for_the_cross_check():
    """Die Querschnitt-Pruefung ruft die echten App-Funktionen (Ausleitung im
    Harness, keine Kopie)."""
    src = (FRONTEND / "advisor-guidance.js").read_text(encoding="utf-8")
    assert "function depletionYear(labels, series){" in src and "function depletionPhrase(series, year){" in src
    # H-375: Achsenjahr und «um JJJJ/JJJJ» im gemeinsamen Rundungsmodul (AresRounding).
    assert "'Vermögen aufgebraucht ' + AresRounding.mcDepletionWhen(year)" in src
    assert "return AresRounding.mcDepletionYear(labels, series);" in src
    rounding = (FRONTEND / "presentation-rounding.js").read_text(encoding="utf-8")
    assert "return y && i ? String(y - 1) : y;" in rounding and "'bis Ende ' + year" in rounding


# ------------------------------------------------------------- N4 ----------

def test_first_axis_mark_is_today_in_every_channel():
    from reportlab.graphics.shapes import String

    from core.depletion_display import FAN_AXIS_TODAY_LABEL, fan_axis_tick_text
    from services.pdf.components.mc_paths_chart import build_mc_paths_drawing

    assert FAN_AXIS_TODAY_LABEL == "heute"
    assert fan_axis_tick_text(["2026", "2026", "2027"], 0) == "heute"
    assert fan_axis_tick_text(["2026", "2026", "2027"], 2) == "2027"
    assert fan_axis_tick_text(["2026"], 0) == "2026"  # nur eine Spalte: kein Abstand, kein «heute»
    paths = _paths(FAN_B)
    texts = [i.text for i in build_mc_paths_drawing(paths, GOALS).contents if isinstance(i, String)]
    assert "heute" in texts and "2026" not in texts
    app = (FRONTEND / "goal-analysis-integrity.js").read_text(encoding="utf-8")
    assert "var FAN_AXIS_TODAY_LABEL='heute';" in app
    tsx = (FRONTEND / "reporting" / "src" / "components" / "MonteCarloPathsChart.tsx").read_text(encoding="utf-8")
    assert 'export const FAN_AXIS_TODAY_LABEL = "heute";' in tsx and "{axisTickText(axisLabels, i)}" in tsx


# ------------------------------------------------------------- N5 ----------

def test_depletion_series_is_cumulative_so_the_lower_bound_holds():
    """«mindestens X %» ist nur zulaessig, weil die Reihe kumuliert ist: was bis
    Ende der Simulation aufgebraucht ist, bleibt es -- nie faellt sie."""
    from services.portfolio_engine_mc_simulation import _depletion_cumulative_pct, _sequence_of_returns_depletion

    rng = random.Random(1325)
    for _ in range(200):
        columns = rng.randint(2, 60)
        offsets = [rng.choice([None, rng.randint(0, columns + 3)]) for _ in range(rng.randint(1, 300))]
        series = _depletion_cumulative_pct(offsets, columns)
        assert len(series) == columns
        assert all(a <= b for a, b in zip(series, series[1:])), series
        counted = sum(1 for o in offsets if o is not None and o < columns)
        # mcq4: DIE Prozentregel (HALF_UP direkt aus k/n, 0 < p < 1 auf 1..99) --
        # Orakel ueber den exakten Bruch; z. B. 52/160 = 32.5 % -> 33 (Banker's round: 32).
        units = Fraction(100 * counted, len(offsets))
        half_up = (units.numerator * 2 + units.denominator) // (2 * units.denominator)
        expected = int(units) if counted in (0, len(offsets)) else min(99, max(1, half_up))
        assert series[-1] == expected
        if all(o is None or o < columns for o in offsets):
            assert series[-1] == _sequence_of_returns_depletion(offsets, 2026)[0]


def test_lower_bound_only_after_the_end_of_the_simulation():
    from services.portfolio_engine_mc_simulation import with_longevity_depletion

    horizon = {"years": 5, "sentence": "x", "longevity": {
        "planning_year": 2030, "planning_quantile_bps": 5000, "planning_basis": "firm",
        "comparison_year": 2033, "comparison_quantile_bps": 8000, "couple": True,
        "table_period": "2025", "table_verified": True}}
    mc = {"seed": 7, "start_year": 2026, "target_depletion_cumulative_pct_by_column": [0, 10, 20, 40, 60, 75],
          "target_depletion_cumulative_paths_by_column": {"paths": 20, "depleted": [0, 2, 4, 8, 12, 15]}}
    out = with_longevity_depletion(horizon, mc)["longevity"]
    assert out["depletion"]["items"] == [
        {"year": 2030, "pct": 75, "depleted_paths": 15, "paths": 20, "probability_text": "75 %"},
        {"year": 2033, "pct": None, "depleted_paths": 15, "paths": 20, "lower_bound_pct": 75}]
    assert out["lines"][-1] == (
        "Bis Ende 2030 ist das Vermögen der Anlagestrategie in 15 von 20 simulierten Verläufen aufgebraucht; "
        "die Jahre danach bis Ende 2033 sind nicht simuliert; mit dem Planungsstandard 80-%-Wert reicht die "
        "Simulation bis Ende 2033.")
    # C-H333-01: Altdaten ohne Zaehler -- keine Schranke, nur «nicht berechnet».
    old = with_longevity_depletion(horizon, {k: v for k, v in mc.items() if "paths" not in k})["longevity"]
    assert old["depletion"]["items"][1] == {"year": 2033, "pct": None}
    assert old["lines"][-1] == (
        "Wahrscheinlichkeit, dass das Vermögen der Anlagestrategie bis Ende 2033 aufgebraucht ist: nicht "
        "berechnet (die Simulation reicht bis Ende 2030; mit dem Planungsstandard 80-%-Wert reicht die "
        "Simulation bis Ende 2033).")
    horizon["longevity"]["comparison_year"] = 2024  # vor dem Start: keine Untergrenze, kein Satz
    out = with_longevity_depletion(horizon, mc)["longevity"]
    assert {"year": 2024, "pct": None} in out["depletion"]["items"]
    assert not any("mindestens" in line or "simuliert" in line for line in out["lines"])


def test_not_computed_planning_year_has_no_hint():
    from core.customer_terms import longevity_lines

    s = {"planning_year": 2059, "planning_quantile_bps": 8000, "planning_basis": "firm", "comparison_year": 2055,
         "comparison_quantile_bps": 5000, "depletion": {"horizon_end_year": 2057, "items": [
             {"year": 2055, "pct": 7}, {"year": 2059, "pct": None, "depleted_paths": 93, "paths": 1000,
                                        "lower_bound_pct": 9}]}}
    assert longevity_lines(s)[-1] == ("Bis Ende 2057 ist das Vermögen der Anlagestrategie in 93 von 1'000 "
                                      "simulierten Verläufen aufgebraucht; die Jahre danach bis Ende 2059 sind "
                                      "nicht simuliert.")


# ------------------------------------------------------------- N6 ----------

def test_share_sentence_names_the_birthday_year_of_s_t(clock):
    """S(t): Anteil, der das Alter des Jahres Referenz + t erreicht (Alter =
    Kalenderjahr - Geburtsjahr) = den Geburtstag in diesem Jahr erlebt."""
    from core.customer_terms import longevity_lines
    from services.mortality.horizon import longevity_planning_summary

    for bps, client in ((8000, COUPLE), (5000, COUPLE), (8000, None), (5000, None)):
        s = longevity_planning_summary(_mandate(bps), client=client, reference_year=2026)
        lines = longevity_lines(s)
        for line, year, share in ((lines[0], s["planning_year"], s["planning_share_longer_pct"]),
                                  (lines[1], s["comparison_year"], s["comparison_share_longer_pct"])):
            ages = [a + year - 2026 for a in s["ages_at_reference"]]
            if client is COUPLE:  # H-330 H1: Alter im Jahr genannt
                assert line.endswith(f"im Jahr {year} noch ihren Geburtstag ({ages[0]} bzw. {ages[1]} Jahre)."), line
            else:
                assert line.endswith(f"im Jahr {year} noch {ages[0]} Jahre alt."), line
            assert f" {share} von 100 " in line, line
            assert "länger" not in line and "Ende des Jahres" not in line


# ------------------------------------------------------------- N7 ----------

def test_default_origin_only_in_the_advisor_view(clock):
    from reportlab.platypus import KeepTogether, Paragraph

    from core.customer_terms import LONGEVITY_DEFAULT_SOURCE_TEXT
    from services.mortality.horizon import longevity_planning_summary
    from services.pdf.documents.advisory_report import _longevity_flowables, make_advisory_styles
    from services.portfolio_engine_mc_simulation import with_longevity_depletion

    summary = longevity_planning_summary(_mandate(tenant=False), client=COUPLE, reference_year=2026)
    longevity = with_longevity_depletion({"years": 45, "sentence": "x", "longevity": summary}, {})["longevity"]
    assert longevity["advisor_lines"] == [LONGEVITY_DEFAULT_SOURCE_TEXT]
    assert longevity["firm_quantile_source"] == "default"  # Daten des Laufs (Pruefspur)
    assert not any("Firmeneinstellung" in line for line in longevity["lines"] + longevity["limit_lines"])
    block = _longevity_flowables(longevity, make_advisory_styles())
    texts = [f.text for f in block[0]._content if isinstance(f, Paragraph)] if block and isinstance(block[0], KeepTogether) else []
    assert texts and not any("Firmeneinstellung" in t for t in texts)
    app = _render_app_longevity({"lines": ["Satz A."], "advisor_lines": [LONGEVITY_DEFAULT_SOURCE_TEXT]})
    assert app == ["Satz A.", LONGEVITY_DEFAULT_SOURCE_TEXT]


def _render_app_longevity(longevity: dict) -> list[str]:
    from tests.test_h321_w4_4_review import _node

    prelude = (
        "var made=[];var box=null;var document={getElementById:function(id){return box;},"
        "createElement:function(){var el={style:{},children:[],textContent:'',appendChild:function(c){this.children.push(c);}};"
        "made.push(el);return el;}};"
        "var host={insertBefore:function(el){box=el;}};var grid={parentNode:host};var cell={parentNode:grid};"
        "var anchor={parentNode:cell};\n"
    )
    return _node("renderLongevityPlanningLines(anchor," + json.dumps(longevity) + ");"
                 "return box.children.map(function(c){return c.textContent;});",
                 ("renderLongevityPlanningLines",), prelude)


# ------------------------------------------------------ Nebenbefund --------

def test_horizon_and_planning_sentence_are_one_sentence(clock):
    from core.customer_terms import longevity_horizon_lines, longevity_lines
    from services.mortality.horizon import longevity_planning_summary

    s = longevity_planning_summary(_mandate(8000), client=COUPLE, reference_year=2026)
    s["lines"] = longevity_lines(s)
    sentence = "Prognosehorizont bis Ende 2059 (34 Kalenderjahre 2026–2059), hergeleitet aus der Lebenserwartung."
    merged = longevity_horizon_lines(sentence, s)
    assert merged[0] == (
        "Planungshorizont bis Ende 2059 (34 Kalenderjahre 2026–2059; 80-%-Wert der Lebensdauer), hergeleitet aus "
        "der Lebenserwartung. Bei 19 von 100 Paaren Ihres Alters und Geschlechts erlebt nach der verwendeten "
        "Sterbetafel mindestens eine Person im Jahr 2059 noch ihren Geburtstag (98 bzw. 96 Jahre).")
    assert merged[1:] == s["lines"][1:] and "Prognosehorizont" not in " ".join(merged)
    # Anderes Jahr (z. B. Horizont aus Zielen laenger): zwei Saetze, nichts zusammengelegt.
    assert longevity_horizon_lines(sentence.replace("2059", "2061").replace("34", "36"), s) is None
    assert longevity_horizon_lines(None, s) is None and longevity_horizon_lines(sentence, None) is None


def test_report_prints_the_merged_sentence_once():
    from reportlab.platypus import KeepTogether, Paragraph

    from services.pdf.documents.advisory_report import _build_goals_flowables, make_advisory_styles

    from tests.test_h321_w4_4_review import _fan_paths

    sentence = "Prognosehorizont bis Ende 2055 (30 Kalenderjahre 2026–2055), hergeleitet aus der Lebenserwartung."
    longevity = {"planning_year": 2055, "planning_basis": "firm", "planning_quantile_bps": 5000,
                 "lines": ["Planungshorizont: bis Ende 2055 (Median).", "Zum Vergleich (80-%-Wert nach Sterbetafel): bis Ende 2060."],
                 "limit_lines": []}
    out = _build_goals_flowables({"goals": [], "monte_carlo_paths": {**_fan_paths(), "horizon_note": sentence,
                                                                     "longevity": longevity}}, make_advisory_styles())
    texts = [f.text for f in out if isinstance(f, Paragraph)]
    for f in out:
        if isinstance(f, KeepTogether):
            texts += [p.text for p in f._content if isinstance(p, Paragraph)]
    joined = " ".join(texts)
    assert "Prognosehorizont" not in joined and joined.count("Planungshorizont") == 1
    assert ("Planungshorizont bis Ende 2055 (30 Kalenderjahre 2026–2055; Median der Lebensdauer), "
            "hergeleitet aus der Lebenserwartung.") in joined
    assert "Zum Vergleich (80-%-Wert nach Sterbetafel): bis Ende 2060." in joined
