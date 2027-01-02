"""H-338 (Pruefer A1173d, N1-N3) / Codex H-340 C-H340-01 zu W4-4c: Faecher mit vielen Zielen.

N1 (P2): Im Nummern-Modus uebernimmt der Schluessel bei einem Ziel ueber der
Skala den Betrag samt Kennzeichnung; die Legende verspricht nur, was gezeigt
wird («Wert im Schlüssel» statt «Wert beschriftet»). Jede Nummer hat einen
Schluesseleintrag, auch ein Ziel ohne Namen.
N2: Nummern beruehren sich nie (eigener Mindestabstand); sonst werden
benachbarte Nummern zusammengefasst («3–5»). Text auf Text gibt es nie.
N3: Lange oder sich kreuzende Fuehrungslinien, Linien durch einen Text und
Beschriftungen ueber einem fremden Zielpunkt loesen die naechste Stufe aus.
Pruefung am Faecher des echten Berichts mit 8 Zielen (S. 12, mitgeschnitten).
Isoliert: keine DB.
"""
from __future__ import annotations

import json
import math
import random
from pathlib import Path

import pytest

from tests.test_h325_w4_4_review import FAN_A, FAN_B, GOALS, _paths

REPORT_8_GOALS = Path(__file__).resolve().parent / "fixtures" / "w4_4c_fan_report_8_goals.json"
FAN_UP = {key: [v + 9000 for v in values] for key, values in FAN_B.items()}  # ohne Verzehr
NAMES = ["Eigenmittel Ferienhaus", "Weltreise mit Familie", "Ausbildung Kinder", "Schenkung an Tochter", "Neues Auto",
         "Renovation Dach", "Pflegereserve", "Boot", "Sabbatical Ehepartner", "Erbvorbezug Sohn", "Stiftung",
         "Einkommensbrücke Pension"]


def _goal(k, label, date, chf, status="erreichbar"):
    return {"goal_id": f"s{k}", "label": label, "target_amount_rappen": chf * 100, "target_date": date, "status": status}


def _numbers_of(text: str) -> list[int]:
    if "–" in text:
        first, last = text.split("–")
        return list(range(int(first), int(last) + 1))
    return [int(part) for part in text.split(", ")]


def _picture(drawing):
    """Alles, was die Pruefungen brauchen, aus der fertigen Zeichnung."""
    from reportlab.graphics.shapes import Circle, Line, Polygon, String

    from services.pdf.components.advisory_palette import COLOR_INK_MUTED, FONT_SANS, FONT_SANS_BOLD, FONT_SANS_TABULAR
    from services.pdf.components.mc_paths_chart import label_box, tick_label_box

    items = list(drawing.contents)
    axis = next(i for i in items if isinstance(i, Line) and i.x1 == i.x2 and i.strokeColor == COLOR_INK_MUTED)
    base = next(i for i in items if isinstance(i, Line) and i.y1 == i.y2 and i.strokeColor == COLOR_INK_MUTED)
    bounds = (axis.x1, min(axis.y1, axis.y2), base.x2, max(axis.y1, axis.y2))
    labels = [(i.text, label_box(i.x, i.y, i.text, i.textAnchor)) for i in items
              if isinstance(i, String) and i.fontName == FONT_SANS_BOLD and i.fontSize == 7]
    below = [i for i in items if isinstance(i, String) and i.textAnchor == "start" and i.y < bounds[1] - 7 * 2.835]
    key = {}
    for k, item in enumerate(below):
        if item.fontName == FONT_SANS_TABULAR and k + 1 < len(below) and below[k + 1].fontName == FONT_SANS:
            key[item.text] = below[k + 1].text
    dots = [(i.cx, i.cy) for i in items if isinstance(i, Circle)]
    triangles = [(i.points[0], i.points[1]) for i in items if isinstance(i, Polygon) and len(i.points) == 6
                 and i.points[1] > bounds[1] + 6]
    legend = [i.text for i in items if isinstance(i, String) and "über der Skala" in i.text and i.fontName == FONT_SANS
              and i.y > bounds[3]]
    return {
        "bounds": bounds, "labels": labels, "key": key, "legend": legend,
        "ticks": [tick_label_box(i.x, i.y, i.text) for i in items
                  if isinstance(i, String) and i.fontName == FONT_SANS_TABULAR and i.textAnchor == "middle"],
        "leaders": [(i.x1, i.y1, i.x2, i.y2) for i in items if isinstance(i, Line) and i.strokeWidth == 0.4],
        "points": dots + triangles,
    }


# Orakel unabhaengig vom Platzierer: Abstaende in pt (1 mm = 72/25.4 pt).
MM = 72 / 25.4
TEXT_GAP_X = 3 * MM  # zwei Texte waagrecht
NUMBER_GAP_X = 1.5 * MM  # zwei Nummern waagrecht (dazu je 1 pt weisser Rand)
LEADER_MAX = 18 * MM


def _cross(a, b) -> bool:
    """Echter Schnitt zweier Strecken (gemeinsamer Anfangs- oder Endpunkt zaehlt nicht)."""
    (x1, y1, x2, y2), (x3, y3, x4, y4) = a, b
    if math.isclose(x1, x3, abs_tol=0.01) and math.isclose(y1, y3, abs_tol=0.01):
        return False
    if math.isclose(x2, x4, abs_tol=0.01) and math.isclose(y2, y4, abs_tol=0.01):
        return False

    def side(ax, ay, bx, by, cx, cy):
        return (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)

    return (side(x3, y3, x4, y4, x1, y1) * side(x3, y3, x4, y4, x2, y2) < 0
            and side(x1, y1, x2, y2, x3, y3) * side(x1, y1, x2, y2, x4, y4) < 0)


def _defects(pic) -> list[str]:
    """Jede Verletzung von N2/N3 als Text (leer = sauber)."""
    from services.pdf.components.mc_paths_chart import boxes_overlap, boxes_too_close, segment_hits_box

    out = []
    b = pic["bounds"]
    labels = pic["labels"]
    for k, (text, box) in enumerate(labels):
        if box[0] < b[0] or box[2] > b[2] or box[1] < b[1] or box[3] > b[3]:
            out.append(f"ausserhalb {text}")
        if any(boxes_overlap(box, tick) for tick in pic["ticks"]):
            out.append(f"auf Achsenmarke {text}")
        for other, obox in labels[k + 1:]:
            gap = NUMBER_GAP_X if text[0].isdigit() and other[0].isdigit() else TEXT_GAP_X
            if boxes_too_close(box, obox, gap):
                out.append(f"Text an Text {text} / {other}")
    leaders = pic["leaders"]
    for k, line in enumerate(leaders):
        if math.hypot(line[2] - line[0], line[3] - line[1]) > LEADER_MAX + 0.01:
            out.append("lange Linie")
        out += ["Kreuzung" for other in leaders[k + 1:] if _cross(line, other)]
        for text, box in labels:
            if not _ends_at(line, box) and segment_hits_box(*line, box):
                out.append(f"Linie durch {text}")
    # Beschriftung ueber einem Zielpunkt, zu dem sie nicht gehoert. Eigene Punkte:
    # Anfang einer Linie, die an ihr endet, sonst der naechste Punkt; bei einer
    # Gruppe («3–5») dazu Punkte bis 12 mm daneben (groesster Gruppenabstand).
    for text, box in labels:
        cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        own = [(l[0], l[1]) for l in leaders if _ends_at(l, box)]
        if not own and pic["points"]:
            own = [min(pic["points"], key=lambda p: math.hypot(p[0] - cx, p[1] - cy))]
        group = "–" in text or "," in text
        for px, py in pic["points"]:
            if not boxes_overlap(box, (px - 3.6, py - 3.6, px + 3.6, py + 3.6)):
                continue
            mine = any(math.hypot(px - ox, py - oy) < (12 * MM if group else 0.01) for ox, oy in own)
            if not mine:
                out.append(f"{text} auf fremdem Zielpunkt")
    return out


def _ends_at(line, box) -> bool:
    return box[0] - 0.01 <= line[2] <= box[2] + 0.01 and box[1] - 0.01 <= line[3] <= box[3] + 0.01


def _numbers_cover(pic, n_goals: int) -> bool:
    shown = sorted(n for text, _ in pic["labels"] if text[0].isdigit() for n in _numbers_of(text))
    return shown == list(range(1, n_goals + 1)) and sorted(pic["key"], key=int) == [str(k) for k in range(1, n_goals + 1)]


# ------------------------------------------------------------- N1 ----------

def test_numbered_key_carries_the_amount_of_a_goal_above_the_scale():
    """C-H340-01: Ziel ueber der Skala im Nummern-Modus -- Nummer im Faecher am
    Dreieck, im Schluessel Name, Betrag und Kennzeichnung; Legende «im Schlüssel»."""
    from services.pdf.components.mc_paths_chart import build_mc_paths_drawing

    # Fall des Pruefers (stress_d_numbered_above_B, find_num_above.py Versuch 6):
    # zehn Ziele in drei Jahren, eines CHF 50 Mio.; stand schon vorher in Nummern.
    goals = [_goal(k, label, date, chf) for k, (label, date, chf) in enumerate([
        ("Hauskauf", "2027-06-30", 50_000_000), ("Weltreise mit Familie", "2027-07-28", 600_000),
        ("Ausbildung Kinder", "2027-01-28", 1_200_000), ("Schenkung an Tochter", "2028-03-28", 1_200_000),
        ("Neues Auto", "2029-03-28", 1_200_000), ("Renovation Dach", "2028-12-28", 600_000),
        ("Pflegereserve", "2028-05-28", 600_000), ("Boot", "2028-07-28", 300_000),
        ("Eigenmittel Ferienhaus II", "2027-07-28", 300_000), ("Weltreise mit Familie II", "2029-08-28", 600_000)])]
    pic = _picture(build_mc_paths_drawing(_paths(FAN_B), goals, currency="CHF"))
    assert pic["key"], "dichtes Bild: Nummern mit Schluessel erwartet"
    assert _numbers_cover(pic, len(goals))
    entry = [(number, text) for number, text in pic["key"].items() if text.startswith("Hauskauf")]
    assert entry == [(entry[0][0], "Hauskauf – Ziel CHF 50'000'000, über der Skala")]
    number = entry[0][0]
    # Die Nummer steht am Dreieck (oberer Rand), nicht bei den Punkten unten.
    tri_x, tri_y = next(p for p in pic["points"] if p[1] > pic["bounds"][3] - 10)
    label = next(box for text, box in pic["labels"] if text[0].isdigit() and number in [str(n) for n in _numbers_of(text)])
    assert abs((label[0] + label[2]) / 2 - tri_x) < 25 * 2.835 and label[1] > pic["bounds"][3] - 25 * 2.835
    assert pic["legend"] == ["Ziel über der Skala (Wert im Schlüssel)"]
    assert not any("CHF 50'000'000" in text for text, _ in pic["labels"])  # Betrag nur im Schluessel


def test_names_mode_keeps_the_amount_in_the_label_and_the_legend():
    from services.pdf.components.mc_paths_chart import build_mc_paths_drawing

    goals = [dict(g, target_amount_rappen=50_000_000_00) if g["goal_id"] == "g2" else g for g in GOALS]
    pic = _picture(build_mc_paths_drawing(_paths(FAN_B), goals, currency="CHF"))
    assert not pic["key"]
    assert "Familienvermögen 2035 · Ziel CHF 50'000'000 (über Skala)" in [text for text, _ in pic["labels"]]
    assert pic["legend"] == ["Ziel über der Skala (Wert beschriftet)"]


def test_every_number_has_a_key_entry_even_without_a_name():
    from services.pdf.components.mc_paths_chart import build_mc_paths_drawing

    goals = [_goal(k, NAMES[k], "2029-06-30", 150_000 + 100_000 * k) for k in range(9)]
    goals.append({"goal_id": "", "label": "", "target_amount_rappen": 50_000_000_00, "target_date": "2029-06-30",
                  "status": "erreichbar"})
    pic = _picture(build_mc_paths_drawing(_paths(FAN_B), goals, currency="CHF"))
    assert _numbers_cover(pic, len(goals))
    # H-338 N1 Nebenpunkt: ohne Namen und ohne Kennung -- Nummer und Schluesseleintrag.
    assert "Ziel ohne Bezeichnung – Ziel CHF 50'000'000, über der Skala" in pic["key"].values()


def test_unnamed_goal_inside_the_scale_gets_a_key_entry():
    from services.pdf.components.mc_paths_chart import build_mc_paths_drawing

    goals = [_goal(k, NAMES[k], "2029-06-30", 150_000 + 100_000 * k) for k in range(9)]
    goals.append({"goal_id": "", "label": "", "target_amount_rappen": 250_000_00, "target_date": "2029-06-30",
                  "status": "erreichbar"})
    pic = _picture(build_mc_paths_drawing(_paths(FAN_B), goals, currency="CHF"))
    assert _numbers_cover(pic, len(goals))
    assert list(pic["key"].values()).count("Ziel ohne Bezeichnung") == 1


def test_fan_texts_come_from_customer_terms():
    from core import customer_terms as ct

    assert ct.FAN_KEY_ABOVE_SCALE_TEXT.format(name="Hauskauf", amount="CHF 50'000'000") == \
        "Hauskauf – Ziel CHF 50'000'000, über der Skala"
    assert ct.FAN_LEGEND_ABOVE_SCALE_KEYED_TEXT == "Ziel über der Skala (Wert im Schlüssel)"
    source = (Path(__file__).resolve().parents[1] / "services" / "pdf" / "components" / "mc_paths_chart.py").read_text(
        encoding="utf-8")
    assert "über der Skala" not in source and "über Skala" not in source


# ------------------------------------------------------------- N2/N3 -------

@pytest.mark.parametrize("fan", [FAN_B, FAN_A, FAN_UP], ids=["B", "A", "UP"])
def test_random_3_to_12_goals_in_1_to_10_years_are_clean(fan):
    """N2/N3: 3-12 Ziele in 1-10 Jahren, CHF 50'000-1.2 Mio., gelegentlich ein
    Ziel ueber der Skala: keine Beruehrung von Texten (auch Nummern nicht),
    keine Marke, nichts ausserhalb, keine kreuzenden oder zu langen Linien,
    keine Linie durch einen Text, kein Text auf einem fremden Punkt; die
    Nummern decken 1..N, der Schluessel genauso."""
    from services.pdf.components.mc_paths_chart import build_mc_paths_drawing

    rng = random.Random(338)
    paths = _paths(fan)
    for n_goals in range(3, 13):
        for _ in range(5):
            span, first = rng.randint(1, 10), rng.randint(2027, 2045)
            goals = [_goal(k, f"{rng.choice(NAMES)} {first + rng.randint(0, span - 1)}",
                           f"{first + rng.randint(0, span - 1)}-{rng.randint(1, 12):02d}-28",
                           50_000_000 if rng.random() < 0.08 else rng.randint(50_000, 1_200_000),
                           rng.choice(["erreichbar", "nicht_erreichbar"])) for k in range(n_goals)]
            pic = _picture(build_mc_paths_drawing(paths, goals, currency="CHF"))
            assert _defects(pic) == [], goals
            if pic["key"]:
                assert _numbers_cover(pic, n_goals), goals


def test_report_with_8_goals_page_12_is_clean():
    """N3 am echten Bericht (8 Ziele, S. 12): vorher «Renovation Dach» auf dem
    Punkt von «Eigenmittel Ferienhaus 2028», diese Beschriftung rund 9 Jahre
    neben ihrem Punkt, zusammenlaufende Linien."""
    from services.pdf.components.mc_paths_chart import build_mc_paths_drawing

    data = json.loads(REPORT_8_GOALS.read_text(encoding="utf-8"))
    pic = _picture(build_mc_paths_drawing(data["paths"], data["goals"], **data["kwargs"]))
    assert _defects(pic) == []
    assert _numbers_cover(pic, 8)
    assert pic["key"]["7"] == "Familienvermögen 2035 – Ziel CHF 8'500'000, über der Skala"
    assert pic["legend"] == ["Ziel über der Skala (Wert im Schlüssel)"]


def test_group_text_and_spatial_groups():
    from services.pdf.components.mc_paths_chart import _group_text, _number_groups

    items = [{"number": k, "x": x, "y": 10.0} for k, x in ((1, 0.0), (2, 5.0), (3, 9.0), (4, 60.0), (5, 64.0))]
    assert _number_groups(items, None) == [[i] for i in items]
    groups = _number_groups(items, 6 * 2.835)
    assert [[i["number"] for i in g] for g in groups] == [[1, 2, 3], [4, 5]]
    assert [_group_text(g) for g in groups] == ["1–3", "4, 5"]
    assert _group_text([items[3]]) == "4"


def test_placer_counts_soft_conflicts():
    """N3 im Platzierer: fremder Punkt, kreuzende Linie, Linie durch Text, zu
    lange Linie sind weiche Konflikte; der eigene Punkt nicht."""
    from reportlab.lib.units import mm

    from services.pdf.components.mc_paths_chart import LABEL_COST_SOFT, LABEL_COST_TEXT, _LabelPlacer

    assert LABEL_COST_SOFT < LABEL_COST_TEXT
    bounds = (0.0, 0.0, 500.0, 300.0)

    def placer(**kw):
        return _LabelPlacer(bounds=bounds, series=[], goal_line_xs=[], marker_boxes=kw.pop("markers", []), **kw)

    dot = (95.0, 95.0, 105.0, 105.0)
    p = placer(markers=[dot])
    p.place("Ziel", [("start", 90.0, 98.0, 0.0)], None, own_markers=())
    assert (p.hard_conflicts, p.soft_conflicts) == (0, 1) and p.soft_log == [("Ziel", ["Zielpunkt"])]
    p = placer(markers=[dot])
    p.place("Ziel", [("start", 90.0, 98.0, 0.0)], None, own_markers=(0,))
    assert p.conflicts == 0
    p = placer()
    p.place("Lang", [("start", 10.0 + 30 * mm, 10.0, 0.0)], None, anchor_points=[(10.0, 10.0)])
    assert p.soft_log == [("Lang", ["lange Linie"])]
    p = placer()
    p.place("A", [("start", 110.0, 150.0, 0.0)], None, anchor_points=[(90.0, 120.0)])
    p.place("B", [("end", 80.0, 150.0, 0.0)], None, anchor_points=[(100.0, 120.0)])
    assert "Kreuzung" in p.soft_log[-1][1] and p.soft_log[-1][0] == "B"
    p = placer()
    p.place("Mitte", [("start", 100.0, 120.0, 0.0)], None)
    p.place("Fern", [("start", 100.0, 160.0, 0.0)], None, anchor_points=[(110.0, 100.0)])
    assert p.soft_log and "Linie durch Text" in p.soft_log[-1][1]


def test_first_clean_stage_wins_and_names_stay_for_the_fixtures():
    from services.pdf.components import mc_paths_chart as chart

    assert chart.PLACEMENT_STAGES[0] == (False, None) and chart.PLACEMENT_STAGES[1] == (True, None)
    for fan in (FAN_B, FAN_A):
        pic = _picture(chart.build_mc_paths_drawing(_paths(fan), GOALS, currency="CHF"))
        assert not pic["key"] and _defects(pic) == []
