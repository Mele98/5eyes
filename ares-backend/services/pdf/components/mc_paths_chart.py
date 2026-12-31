"""ReportLab Monte-Carlo wealth path chart for Advisory-Report Section 11.

Pure ReportLab implementation of the reporting frontend's SVG chart
(MonteCarloPathsChart.tsx): quantile fan, p50 median, CHF axis labels,
sparse year ticks, and goal markers coloured by the same achievability
classification.

REPORT-FAN-CHART-BANDS-001 (2026-10-18): two SYMMETRIC bands P10-P90
(central 80 % of paths) and P25-P75 (central 50 %) plus median, like the
report and the app's P10/P90 figures. Before: one asymmetric p5-p75 band
(70 % of paths). Payloads without p10/p25/p90 fall back to p5-p75, labelled
honestly as "70 %, asymmetrisch". Goal targets above the fan extend the
scale up to GOAL_SCALE_CAP x fan maximum; higher targets get an edge marker
(triangle) with the exact value instead of being silently clamped.

H-318c P1-3: the chart never draws outside its plot area. Wealth below zero
(the engine carries unfunded outflows as a negative balance after the wealth
is used up, see ``_apply_cashflow_to_bucket_values``) is not drawn as a
negative path: the scale starts at 0, every value is clamped to the plot area,
and the year from which the median (and P25/P10) is used up is marked on the
zero line and stated in text (``fan_depletion_note``) -- same rule as the app,
whose axis also starts at 0.
"""
from __future__ import annotations

import math
from typing import Any

from reportlab.graphics.shapes import Circle, Drawing, Line, Polygon, PolyLine, Rect, String
from reportlab.lib import colors
from reportlab.lib.units import mm
from reportlab.pdfbase.pdfmetrics import stringWidth

from services.pdf.components.advisory_palette import (
    COLOR_INK,
    COLOR_INK_MUTED,
    COLOR_INK_SUBTLE,
    COLOR_RULE,
    FONT_SANS_TABULAR,
    FONT_SANS,
    FONT_SANS_BOLD,
)
from core.depletion_display import fan_depletion_note, fan_depletion_points  # noqa: F401 (H-318c, Re-Export)
from core.depletion_display import depletion_by_end_text, fan_axis_tick_indices, fan_axis_tick_text, fan_axis_year_labels  # H-321 P2-3, H-325
from core.customer_terms import (  # H-338 N1 / C-H340-01
    FAN_ABOVE_SCALE_LABEL_TEXT,
    FAN_BAND_INNER_LEGEND_TEXT,
    FAN_BAND_LEGACY_LEGEND_TEXT,
    FAN_BAND_OUTER_LEGEND_TEXT,
    FAN_KEY_ABOVE_SCALE_TEXT,
    FAN_KEY_UNNAMED_GOAL_TEXT,
    FAN_LEGEND_ABOVE_SCALE_KEYED_TEXT,
    FAN_LEGEND_ABOVE_SCALE_LABELLED_TEXT,
)
from core.goal_metric_contract import goal_status_fields
from services.pdf.components.goal_classification import classify_goals
from services.pdf.components.swiss_numbers import format_chf_rappen


# Outer band (P10-P90) light, inner band (P25-P75) drawn on top, darker --
# same visual order as the report's two translucent layers.
COLOR_BAND_FILL = colors.HexColor("#DDE8EA")
COLOR_BAND_INNER_FILL = colors.HexColor("#B9CDD6")
COLOR_P50 = colors.HexColor("#2E5477")

# Same constants as MonteCarloPathsChart.tsx
GOAL_SCALE_CAP = 2.0
MAX_Y_INTERVALS = 4
_MIO_RAPPEN = 1_000_000 * 100

# P5c / N-930-01: Markerfarbe = Farbe des M-3-Status des Ziels
# (core/goal_metric_contract.GOAL_STATUS_DISPLAY). Die Faecherquantile bestimmen
# nur die Lage des Markers (t_index), nie einen eigenen Status.


def build_mc_paths_drawing(
    paths: dict[str, Any] | None,
    goals: list[dict[str, Any]],
    *,
    width_mm: float = 180,
    height_mm: float = 85,
    currency: str | None = None,
) -> Drawing | None:
    """Build a ReportLab Drawing for the Monte-Carlo quantile fan.

    Returns None when data is pending or malformed, matching the frontend's
    defensive `return null` path.

    H-330 R1: Finden die Namen der Ziele keinen freien Platz (Text auf Text,
    auf einer Achsenmarke oder ausserhalb der Flaeche), stehen im Faecher
    Nummern und die Namen in einem Schluessel unter der Achse.

    H-338 N2/N3: Stufen in fester Reihenfolge -- Namen, Nummern, dann Nummern
    benachbarter Zielpunkte zusammengefasst («3–5»), mit wachsendem Abstand.
    Gewaehlt wird die erste Stufe ohne harten (Text auf Text, Achsenmarke,
    ausserhalb) und ohne weichen Konflikt (fremder Zielpunkt verdeckt,
    Fuehrungslinien kreuzen sich oder laufen durch einen Text, Linie zu lang);
    gibt es keine, die mit den wenigsten harten, dann weichen Konflikten.
    """
    best = None
    for numbered, merge in PLACEMENT_STAGES:
        built = _build_mc_paths_drawing(paths, goals, width_mm=width_mm, height_mm=height_mm,
                                        currency=currency, numbered=numbered, merge_mm=merge)
        if built is None:
            return None
        drawing, hard, soft = built
        if not hard and not soft:
            return drawing
        if best is None or (hard, soft) < best[1:]:
            best = (drawing, hard, soft)
    return best[0]


def _build_mc_paths_drawing(paths, goals, *, width_mm, height_mm, currency, numbered: bool,
                            merge_mm: float | None = None):
    """Ein Durchgang: (Drawing, harte Konflikte, weiche Konflikte) oder None.
    ``merge_mm``: im Nummern-Modus aufeinanderfolgende Nummern, deren Punkte
    hoechstens so viele Millimeter auseinander liegen, zusammenfassen."""
    if not paths or paths.get("data_pending"):
        return None

    time_axis = list(paths.get("time_axis") or [])
    p5 = [_as_float(v) for v in (paths.get("p5") or [])]
    p50 = [_as_float(v) for v in (paths.get("p50") or [])]
    p75 = [_as_float(v) for v in (paths.get("p75") or [])]
    n = len(time_axis)
    if n < 2 or len(p5) != n or len(p50) != n or len(p75) != n:
        return None
    if any(v is None or not math.isfinite(v) for v in p5 + p50 + p75):
        return None
    fan = select_fan_bands(paths, n)
    if fan is None:
        return None

    width = float(width_mm) * mm
    height = float(height_mm) * mm
    pad_right = 6 * mm
    pad_top = 9.5 * mm
    pad_bottom = 15 * mm

    classifications = classify_goals(goals, paths)
    goal_by_id = {str(g.get("goal_id") or ""): g for g in goals}
    in_horizon_targets: list[float] = []
    for c in classifications:
        if c.get("t_index") is None:
            continue
        goal = goal_by_id.get(str(c.get("goal_id") or "")) or {}
        target = _as_float(goal.get("target_amount_rappen"))
        if _span_years(goal) is not None:
            continue  # P3-3: Zahlungsstrom = Zeitmarke, kein Wert fuer die Skala
        if target is not None and math.isfinite(target):
            in_horizon_targets.append(target)
    fan_max = max(max(fan["outer_hi"]), max(float(v) for v in p50))  # type: ignore[arg-type]
    depletion = fan_depletion_points(paths)
    max_value, y_step = compute_y_scale(fan_max, in_horizon_targets)
    format_y_tick = make_y_tick_formatter(max_value, y_step, currency)
    min_value = 0.0
    value_range = max_value - min_value or 1.0
    y_tick_values = [k * y_step for k in range(int(round(max_value / y_step)) + 1)]
    # Linker Rand nach der breitesten Achsenbeschriftung (Monospace), damit
    # "CHF 12.25 Mio." nicht abgeschnitten wird.
    widest_tick = max(stringWidth(format_y_tick(v), FONT_SANS_TABULAR, 7) for v in y_tick_values)
    pad_left = max(17.5 * mm, widest_tick + 5 * mm)
    rows = _goal_rows(classifications, goal_by_id, max_value, currency, time_axis=time_axis)
    key_lines = _goal_key_lines(rows, width - pad_left - pad_right) if numbered else []
    pad_bottom += KEY_LINE_HEIGHT * max(0, len(key_lines) - 1)
    plot_w = width - pad_left - pad_right
    plot_h = height - pad_top - pad_bottom
    plot_bottom = pad_bottom
    plot_top = plot_bottom + plot_h

    def x_for(i: int) -> float:
        return pad_left + (i / (n - 1)) * plot_w

    def y_for(value: float) -> float:
        # H-318c P1-3: nie ausserhalb der Zeichenflaeche (unter 0 = aufgebraucht).
        clamped = min(max(float(value), min_value), max_value)
        return plot_bottom + ((clamped - min_value) / value_range) * plot_h

    drawing = Drawing(width, height)

    for k, value in enumerate(y_tick_values):
        y = y_for(float(value))
        drawing.add(Line(
            pad_left, y, width - pad_right, y,
            strokeColor=COLOR_RULE,
            strokeWidth=1 if k == 0 else 0.5,
        ))
        drawing.add(String(
            pad_left - 3 * mm,
            y - 2,
            format_y_tick(value),
            textAnchor="end",
            fontName=FONT_SANS_TABULAR,
            fontSize=7,
            fillColor=COLOR_INK_SUBTLE,
        ))

    drawing.add(Polygon(
        _band_points(fan["outer_lo"], fan["outer_hi"], x_for, y_for),
        fillColor=COLOR_BAND_FILL,
        strokeColor=None,
    ))
    if fan["inner_lo"] is not None and fan["inner_hi"] is not None:
        drawing.add(Polygon(
            _band_points(fan["inner_lo"], fan["inner_hi"], x_for, y_for),
            fillColor=COLOR_BAND_INNER_FILL,
            strokeColor=None,
        ))

    p50_points: list[float] = []
    for i, value in enumerate(p50):
        p50_points.extend([x_for(i), y_for(float(value))])  # type: ignore[arg-type]
    drawing.add(PolyLine(
        p50_points,
        strokeColor=COLOR_P50,
        strokeWidth=1.8,
    ))

    # H-325 N1: zuerst alle Ziellinien und Punkte, danach die Beschriftungen
    # (weisser Hintergrund, ausweichend), damit keine Linie ueber einem Text liegt.
    any_above_scale = False
    pending_labels: list[dict[str, Any]] = []
    goal_line_xs: list[float] = []
    dot_boxes: list[tuple[float, float, float, float]] = []
    for row in rows:
        goal, t_index, target_amount, above_scale = row["goal"], row["t_index"], row["target"], row["above_scale"]
        marker_color = colors.HexColor(goal_status_fields(goal)["status_color"])
        x = x_for(int(t_index))
        if row.get("span") is not None:
            # P3-3 (CIO 31.12.): Zahlungsstrom als Zeitmarke von der ersten bis
            # zur letzten Zahlung auf der Nulllinie -- keine Vermoegensschwelle.
            x_first = x_for(int(row["span"][0]))
            bar_h = 2.4 * mm
            # Ueberlappende Stroeme in eigener Bahn (sonst verdeckt einer den anderen).
            y_bar = plot_bottom + int(row.get("lane") or 0) * (bar_h + 0.6 * mm)
            drawing.add(Rect(x_first - 1.2, y_bar, max(2.4, x - x_first + 2.4), bar_h,
                             fillColor=marker_color, fillOpacity=0.45, strokeColor=marker_color, strokeWidth=0.6))
            goal_line_xs.extend([x_first, x])
            dot_boxes.append((x_first - 1.2, y_bar, x + 1.2, y_bar + bar_h))
            y_label = y_bar + bar_h
            if numbered:
                pending_labels.append({"x": x_first, "y": y_label, "number": row["number"], "t_index": int(row["span"][0]),
                                       "above_scale": False, "marker": len(dot_boxes) - 1})
            elif row["label"]:
                pending_labels.append({"x": x_first, "y": y_label, "text": row["label"], "above_scale": False,
                                       "marker": len(dot_boxes) - 1})
            continue
        any_above_scale = any_above_scale or above_scale
        y_target = y_for(min(max(float(target_amount), min_value), max_value))
        drawing.add(Line(
            x, plot_bottom, x, plot_top,
            strokeColor=marker_color,
            strokeWidth=0.8,
            strokeDashArray=[3, 3],
        ))
        goal_line_xs.append(x)
        if above_scale:
            # Edge marker: target above the scale -> upward triangle + exact
            # value instead of a dot that seems to sit on the band.
            drawing.add(Polygon(
                [x, y_target + 1, x - 3.6, y_target - 5, x + 3.6, y_target - 5],
                fillColor=marker_color,
                strokeColor=None,
            ))
            dot_boxes.append((x - 3.6, y_target - 5, x + 3.6, y_target + 1))
        else:
            drawing.add(Circle(x, y_target, 3.6, fillColor=marker_color, strokeColor=None))
            dot_boxes.append((x - 3.6, y_target - 3.6, x + 3.6, y_target + 3.6))

        if numbered:
            # H-338 N1: jede Nummer hat einen Eintrag im Schluessel (auch ohne Namen).
            pending_labels.append({"x": x, "y": y_target, "number": row["number"], "t_index": int(t_index),
                                   "above_scale": above_scale, "marker": len(dot_boxes) - 1})
        elif row["label"]:
            pending_labels.append({"x": x, "y": y_target, "text": row["label"], "above_scale": above_scale,
                                   "marker": len(dot_boxes) - 1})

    median_depleted = next((d for d in depletion if d["key"] == "p50"), None)
    depletion_x = x_for(int(median_depleted["index"])) if median_depleted is not None else None
    if depletion_x is not None:
        # H-318c P1-3: Zeitpunkt «aufgebraucht» des Medians auf der Nulllinie.
        drawing.add(Polygon(
            [depletion_x, plot_bottom + 4.5, depletion_x - 3.2, plot_bottom - 0.5,
             depletion_x + 3.2, plot_bottom - 0.5],
            fillColor=COLOR_P50, strokeColor=None,
        ))
        dot_boxes.append((depletion_x - 3.2, plot_bottom - 0.5, depletion_x + 3.2, plot_bottom + 4.5))
    depletion_marker = len(dot_boxes) - 1

    # Integrationsbefund 2 (#1169): Marken als Jahresende (Server-Feld
    # axis_year_labels), damit die Achse beim Jahr des Horizont-Satzes endet.
    axis_labels = list(paths.get("axis_year_labels") or [])
    if len(axis_labels) != n:
        axis_labels = fan_axis_year_labels(time_axis)
    # H-321 P2-3: regelmaessige Marken (Server-Feld axis_tick_indices, sonst dieselbe Regel).
    x_tick_indices = [i for i in (paths.get("axis_tick_indices") or []) if isinstance(i, int) and 0 <= i < n]
    if not x_tick_indices:
        x_tick_indices = fan_axis_tick_indices(axis_labels)
    tick_boxes = []  # H-330 R1: Achsenmarken sind Hindernis fuer die Beschriftungen
    for i in x_tick_indices:
        tick_text = fan_axis_tick_text(axis_labels, i)  # H-325 N4: Spalte 0 = «heute»
        tick_boxes.append(tick_label_box(x_for(i), plot_bottom - 5 * mm, tick_text))
        drawing.add(String(
            x_for(i),
            plot_bottom - 5 * mm,
            tick_text,
            textAnchor="middle",
            fontName=FONT_SANS_TABULAR,
            fontSize=7,
            fillColor=COLOR_INK_SUBTLE,
        ))

    series_lines = [(_polyline(p50, x_for, y_for), LABEL_COST_MEDIAN)] + [
        (_polyline(edge, x_for, y_for), LABEL_COST_BAND_EDGE)
        for edge in (fan["outer_lo"], fan["outer_hi"], fan["inner_lo"], fan["inner_hi"]) if edge is not None
    ]
    placer = _LabelPlacer(
        bounds=(pad_left, plot_bottom, width - pad_right, plot_top),
        series=series_lines, goal_line_xs=goal_line_xs, marker_boxes=dot_boxes,
        obstacles=tick_boxes,
    )
    if median_depleted is not None:
        # H-321 P2-2 / H-325 N3: dasselbe Jahr wie die Achsenmarke (Stand Ende Jahr).
        # H-330 R1: zuerst gesetzt (sie gehoert an ihre Marke), die Ziele weichen ihr aus.
        text = f"Median {depletion_by_end_text(median_depleted['year'])}"
        candidates = [
            (anchor, depletion_x + side * 3 * mm, plot_bottom + 2.2 * mm + lift, _displacement_cost(lift, side))
            for lift in DEPLETION_LIFTS for anchor, side in (("start", 1), ("end", -1))
        ]
        placer.place(text, candidates, COLOR_P50, own_x=depletion_x, own_markers=(depletion_marker,))
    groups = _number_groups(pending_labels, merge_mm) if numbered else [[item] for item in pending_labels]
    for group in groups:
        # Bezugspunkt: der oberste Punkt der Gruppe; Linien zu jedem Punkt.
        ref = max(group, key=lambda item: (item["y"], -item["x"]))
        x, y_target = ref["x"], ref["y"]
        text = _group_text(group) if numbered else ref["text"]
        if ref["above_scale"]:
            offsets = LABEL_OFFSETS_ABOVE_SCALE
        else:
            offsets = NUMBER_OFFSETS if numbered else LABEL_OFFSETS
        steps = NUMBER_SIDE_STEPS if numbered else LABEL_SIDE_STEPS
        text_w = stringWidth(text, FONT_SANS_BOLD, LABEL_FONT_SIZE)
        candidates = [
            (anchor, x + side * (2.5 * mm + step * (text_w + TEXT_MIN_GAP_X)), y_target + dy,
             _displacement_cost(dy - offsets[0], side) + step * (LABEL_COST_LEADER + LABEL_COST_PER_MM * (text_w + TEXT_MIN_GAP_X) / mm))
            for step in steps for dy in offsets for anchor, side in (("start", 1), ("end", -1))
        ]
        # Eine Linie zum Bezugspunkt; die Punkte der Gruppe liegen benachbart.
        placer.place(text, candidates, COLOR_INK, own_x=[item["x"] for item in group],
                     anchor_points=[(x, y_target)], own_markers=[item["marker"] for item in group],
                     numeric=numbered)

    placer.draw(drawing)
    for row, entries in enumerate(key_lines):
        _draw_key_line(drawing, pad_left, plot_bottom - 10 * mm - row * KEY_LINE_HEIGHT, entries)

    drawing.add(Line(
        pad_left, plot_bottom, pad_left, plot_top,
        strokeColor=COLOR_INK_MUTED,
        strokeWidth=1,
    ))
    drawing.add(Line(
        pad_left, plot_bottom, width - pad_right, plot_bottom,
        strokeColor=COLOR_INK_MUTED,
        strokeWidth=1,
    ))

    _draw_legend(drawing, pad_left, height - 5 * mm, fan, any_above_scale, keyed=numbered)
    return drawing, placer.hard_conflicts, placer.soft_conflicts


# H-325 N1: Platzierung der Beschriftungen im Faecher. Jede Beschriftung hat
# einen weissen Hintergrund und waehlt unter festen Kandidaten (rechts/links,
# darueber/darunter) den mit den geringsten Kosten: nie auf einer anderen
# Beschriftung (Mindestabstand), moeglichst nicht auf Punkten und Marken, nicht
# auf der Medianlinie, den Ziellinien und den Bandraendern. Feste Reihenfolge,
# keine Zufallselemente: dasselbe Bild bei denselben Daten.
LABEL_FONT_SIZE = 7
LABEL_ASCENT = 5.3  # pt ueber der Grundlinie (Inter Bold 7 pt)
LABEL_DESCENT = 1.7  # pt unter der Grundlinie
LABEL_HALO_PAD = 1.0  # pt weisser Rand um den Text
LABEL_HALO_OPACITY = 0.85
TEXT_MIN_GAP_X = 3 * mm  # Mindestabstand zwischen zwei Texten (waagrecht)
TEXT_MIN_GAP_Y = 1 * mm  # ... und senkrecht
LABEL_COST_TEXT = 1000.0
LABEL_COST_MARKER = 60.0
LABEL_COST_MEDIAN = 8.0
LABEL_COST_GOAL_LINE = 6.0
LABEL_COST_BAND_EDGE = 1.5
LABEL_COST_OUTSIDE = 2000.0  # H-330 R1: teurer als ein Konflikt mit einem Text
LABEL_COST_LEADER = 2.0  # waagrecht abgesetzt, mit Fuehrungslinie zum Punkt
LABEL_COST_PER_MM = 0.35  # Abstand zur bevorzugten Lage (nah am eigenen Punkt bleiben)
LABEL_COST_SIDE = 0.8  # Beschriftung links statt rechts vom Punkt
LABEL_OFFSETS = tuple(v * mm for v in (2.5, -4.6, 5.6, -7.6, 8.7, -10.6, 11.8, 14.9))
LABEL_OFFSETS_ABOVE_SCALE = tuple(v * mm for v in (-4.5, -7.8, -11.1, -14.4))
DEPLETION_LIFTS = tuple(v * mm for v in (0.0, 3.6, 7.2, 10.8, 14.4))
LABEL_SIDE_STEPS = (0, 1, 2)  # H-330 R1: 0/1/2 Beschriftungsbreiten neben dem Punkt
NUMBER_SIDE_STEPS = (0, 1, 2, 3, 4)  # H-338 N2: Nummern sind schmal, mehr Schritte
NUMBER_OFFSETS = tuple(v * mm for v in (2.5, 4.2, 5.9, -4.6, 7.6, -6.3, 9.3, 11.0, -8.0, 12.7, 14.9))
LABEL_COST_SOFT = 900.0  # H-338 N3: weicher Konflikt (loest die naechste Stufe aus), billiger als Text auf Text
LEADER_MAX_LEN = 18.0 * mm  # H-338 N3: laengere Fuehrungslinien gelten als Konflikt
NUMBER_MIN_GAP_X = 1.5 * mm  # H-338 N2: Mindestabstand zweier Nummern (dazu je 1 pt weisser Rand)
# H-338 N2/N3: (Nummern-Modus, Abstand der Punkte fuer Gruppen) in fester Reihenfolge.
PLACEMENT_STAGES = ((False, None), (True, None), (True, 4 * mm), (True, 8 * mm), (True, 12 * mm))
LEADER_MIN_GAP_Y = 3.0 * mm  # senkrechter Abstand Punkt-Beschriftung ab dem eine Linie hilft
KEY_LINE_HEIGHT = 3.6 * mm  # Schluessel «1 Name · 2 Name» unter der Achse
TICK_FONT_SIZE = 7


def _displacement_cost(dy: float, side: int) -> float:
    return LABEL_COST_PER_MM * abs(dy) / mm + (LABEL_COST_SIDE if side < 0 else 0.0)


def label_box(x: float, y: float, text: str, anchor: str) -> tuple[float, float, float, float]:
    """Rechteck (x0, y0, x1, y1) einer 7-pt-Beschriftung samt weissem Rand."""
    w = stringWidth(text, FONT_SANS_BOLD, LABEL_FONT_SIZE)
    x0 = x if anchor == "start" else x - w
    return (x0 - LABEL_HALO_PAD, y - LABEL_DESCENT - LABEL_HALO_PAD,
            x0 + w + LABEL_HALO_PAD, y + LABEL_ASCENT + LABEL_HALO_PAD)


def boxes_too_close(a, b, gap_x: float = TEXT_MIN_GAP_X, gap_y: float = TEXT_MIN_GAP_Y) -> bool:
    """Zwei Textrechtecke naeher als der Mindestabstand (oder ueberlappend)."""
    return a[0] < b[2] + gap_x and b[0] < a[2] + gap_x and a[1] < b[3] + gap_y and b[1] < a[3] + gap_y


def boxes_overlap(a, b) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def segment_hits_box(x1: float, y1: float, x2: float, y2: float, box) -> bool:
    """Strecke schneidet oder liegt im Rechteck (Liang-Barsky)."""
    bx0, by0, bx1, by1 = box
    t0, t1, dx, dy = 0.0, 1.0, x2 - x1, y2 - y1
    for p, q in ((-dx, x1 - bx0), (dx, bx1 - x1), (-dy, y1 - by0), (dy, by1 - y1)):
        if p == 0:
            if q < 0:
                return False
            continue
        r = q / p
        if p < 0:
            t0 = max(t0, r)
        else:
            t1 = min(t1, r)
        if t0 > t1:
            return False
    return True


def polyline_hits_box(points: list[tuple[float, float]], box) -> bool:
    return any(segment_hits_box(*points[i], *points[i + 1], box) for i in range(len(points) - 1))


def _polyline(values, x_for, y_for) -> list[tuple[float, float]]:
    return [(x_for(i), y_for(float(v))) for i, v in enumerate(values)]


def tick_label_box(x: float, y: float, text: str) -> tuple[float, float, float, float]:
    """Rechteck einer mittig gesetzten Achsenmarke (7 pt)."""
    w = stringWidth(text, FONT_SANS_TABULAR, TICK_FONT_SIZE)
    return (x - w / 2, y - LABEL_DESCENT, x + w / 2, y + LABEL_ASCENT)


class _LabelPlacer:
    """Waehlt je Beschriftung den guenstigsten Kandidaten; gezeichnet wird am
    Schluss (Fuehrungslinien zuerst, dann Hintergrund und Text), damit keine
    Linie ueber einer Beschriftung liegt. ``conflicts`` zaehlt Beschriftungen,
    die nur auf einem Text, einer Achsenmarke oder ausserhalb Platz fanden."""

    def __init__(self, *, bounds, series, goal_line_xs, marker_boxes, obstacles=()):
        self.bounds = bounds
        self.series = series
        self.goal_line_xs = goal_line_xs
        self.marker_boxes = marker_boxes
        self.obstacles = list(obstacles)
        self.placed: list[tuple[float, float, float, float]] = []
        self.numeric: list[bool] = []
        self.leaders: list[tuple[float, float, float, float]] = []
        self.items: list[dict] = []
        self.hard_conflicts = 0
        self.soft_conflicts = 0
        self.soft_log: list[tuple[str, list[str]]] = []

    @property
    def conflicts(self) -> int:
        return self.hard_conflicts + self.soft_conflicts

    def cost(self, box, own_x=None, *, leaders=(), own_markers=(), numeric=False) -> tuple[float, bool, bool]:
        """(Kosten, harter Konflikt, weicher Konflikt) einer Lage."""
        x0, y0, x1, y1 = self.bounds
        own_xs = [] if own_x is None else (list(own_x) if isinstance(own_x, (list, tuple)) else [own_x])
        cost = 0.0
        outside = box[0] < x0 or box[2] > x1 or box[1] < y0 or box[3] > y1
        if outside:
            cost += LABEL_COST_OUTSIDE
        close = sum(
            boxes_too_close(box, other, NUMBER_MIN_GAP_X if numeric and other_numeric else TEXT_MIN_GAP_X)
            for other, other_numeric in zip(self.placed, self.numeric)
        ) + sum(boxes_too_close(box, other) for other in self.obstacles)
        cost += LABEL_COST_TEXT * close
        cost += LABEL_COST_MARKER * sum(boxes_overlap(box, marker) for marker in self.marker_boxes)
        soft = len(self.soft_reasons(box, leaders, own_markers))
        cost += LABEL_COST_SOFT * soft
        cost += LABEL_COST_GOAL_LINE * sum(
            box[0] < gx < box[2] for gx in self.goal_line_xs if not any(abs(gx - ox) <= 0.01 for ox in own_xs)
        )
        cost += sum(weight for points, weight in self.series if polyline_hits_box(points, box))
        return cost, bool(outside or close), bool(soft)

    def soft_reasons(self, box, leaders=(), own_markers=()) -> list[str]:
        """H-338 N3: fremder Zielpunkt verdeckt, Text ueber einer fremden Linie,
        Linien kreuzen sich, laufen durch einen Text oder sind zu lang."""
        own = set(own_markers)
        reasons = ["Zielpunkt" for k, marker in enumerate(self.marker_boxes)
                   if k not in own and boxes_overlap(box, marker)]
        reasons += ["Text auf Linie" for line in self.leaders if segment_hits_box(*line, box)]
        for line in leaders:
            if math.hypot(line[2] - line[0], line[3] - line[1]) > LEADER_MAX_LEN:
                reasons.append("lange Linie")
            reasons += ["Kreuzung" for other in self.leaders if segments_cross(line, other)]
            reasons += ["Linie durch Text" for other in self.placed if segment_hits_box(*line, other)]
        return reasons

    def place(self, text: str, candidates, color, *, own_x=None, anchor_point=None, anchor_points=None,
              own_markers=(), numeric=False):
        points = list(anchor_points or ([anchor_point] if anchor_point is not None else []))
        best = None
        for rank, (anchor, lx, ly, penalty) in enumerate(candidates):
            box = label_box(lx, ly, text, anchor)
            # Waagrecht in die Zeichenflaeche schieben statt abzuschneiden (am
            # rechten Rand bleibt die Beschriftung so neben ihrer Marke).
            shift = max(0.0, self.bounds[0] - box[0]) or min(0.0, self.bounds[2] - box[2])
            if shift:
                lx += shift
                box = (box[0] + shift, box[1], box[2] + shift, box[3])
                penalty += LABEL_COST_PER_MM * abs(shift) / mm
            leaders = [line for line in (_leader_line(box, point) for point in points) if line is not None]
            cost, hard, soft = self.cost(box, own_x, leaders=leaders, own_markers=own_markers, numeric=numeric)
            score = (cost + penalty, rank)
            if best is None or score < best[0]:
                best = (score, anchor, lx, ly, box, hard, soft, leaders)
        _, anchor, lx, ly, box, hard, soft, leaders = best
        if hard:
            self.hard_conflicts += 1
        elif soft:
            self.soft_conflicts += 1
            self.soft_log.append((text, self.soft_reasons(box, leaders, own_markers)))
        self.items.append({"text": text, "anchor": anchor, "x": lx, "y": ly, "box": box,
                           "color": color, "leaders": leaders})
        self.placed.append(box)
        self.numeric.append(bool(numeric))
        self.leaders.extend(leaders)
        return box

    def draw(self, drawing: Drawing) -> None:
        for item in self.items:
            for line in item["leaders"]:
                drawing.add(Line(*line, strokeColor=COLOR_INK_SUBTLE, strokeWidth=0.4))
        for item in self.items:
            box = item["box"]
            drawing.add(Rect(box[0], box[1], box[2] - box[0], box[3] - box[1], rx=1, ry=1,
                             fillColor=colors.white, fillOpacity=LABEL_HALO_OPACITY, strokeColor=None))
            drawing.add(String(item["x"], item["y"], item["text"], textAnchor=item["anchor"],
                               fontName=FONT_SANS_BOLD, fontSize=LABEL_FONT_SIZE, fillColor=item["color"]))


def _leader_line(box, point):
    """Fuehrungslinie vom Punkt zum Rand der Beschriftung, sobald diese nicht
    mehr unmittelbar am Punkt steht (waagrecht abgesetzt oder mehr als eine
    Zeile hoeher/tiefer); sonst None."""
    px, py = point
    gap_x = box[0] - px if box[0] > px else (px - box[2] if px > box[2] else 0.0)
    gap_y = box[1] - py if box[1] > py else (py - box[3] if py > box[3] else 0.0)
    if gap_x <= 3.5 * mm and gap_y <= LEADER_MIN_GAP_Y:
        return None
    edge_x = min(max(px, box[0]), box[2])
    edge_y = min(max(py, box[1]), box[3])
    if gap_x > 3.5 * mm:
        edge_x = box[0] if box[0] > px else box[2]
    return (px, py, edge_x, edge_y)


def segments_cross(a, b) -> bool:
    """Zwei Strecken schneiden sich echt (gemeinsamer Anfangspunkt zaehlt nicht)."""
    (x1, y1, x2, y2), (x3, y3, x4, y4) = a, b
    if (abs(x1 - x3) < 0.01 and abs(y1 - y3) < 0.01) or (abs(x2 - x4) < 0.01 and abs(y2 - y4) < 0.01):
        return False

    def orient(ax, ay, bx, by, cx, cy):
        return (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)

    d1 = orient(x3, y3, x4, y4, x1, y1)
    d2 = orient(x3, y3, x4, y4, x2, y2)
    d3 = orient(x1, y1, x2, y2, x3, y3)
    d4 = orient(x1, y1, x2, y2, x4, y4)
    return d1 * d2 < 0 and d3 * d4 < 0


def _span_years(goal: Any) -> list[int] | None:
    """P3-3: erstes und letztes Zahlungsjahr eines Zahlungsstroms (Server-Feld
    ``payment_span_years``), sonst None."""
    span = goal.get("payment_span_years") if isinstance(goal, dict) else None
    if not isinstance(span, (list, tuple)) or len(span) != 2:
        return None
    if any(isinstance(v, bool) or not isinstance(v, int) for v in span) or span[0] > span[1]:
        return None
    return [int(span[0]), int(span[1])]


def goal_span_indices(goal: Any, time_axis) -> tuple[int, int] | None:
    """Spalten der ersten und letzten Zahlung (Spalte t = Ende Kalenderjahr
    Start-Jahr + t - 1, wie ``classify_goals``), auf den Horizont begrenzt;
    None ausserhalb des Horizonts."""
    span = _span_years(goal)
    axis = list(time_axis or [])
    if span is None or len(axis) < 2:
        return None
    try:
        start = int(str(axis[0])[:4])
    except ValueError:
        return None
    first, last = span[0] - start + 1, span[1] - start + 1
    if last < 1 or first > len(axis) - 1:
        return None
    return max(1, first), min(len(axis) - 1, last)


def _goal_rows(classifications, goal_by_id, max_value: float, currency, *, time_axis=None) -> list[dict]:
    """Die gezeichneten Ziele mit Name, Beschriftung, Schluesseltext und Nummer.
    H-338 N1: dieselbe Auswahl fuer Faecher und Schluessel; Nummern in der
    Zeitfolge (dann Betrag), damit benachbarte Ziele benachbarte Nummern haben.
    P3-3: ein Zahlungsstrom ist eine Zeitmarke (``span``), ohne Betrag."""
    rows: list[dict] = []
    for classification in classifications:
        goal = goal_by_id.get(str(classification.get("goal_id") or ""))
        if not goal:
            continue
        if _span_years(goal) is not None:
            span = goal_span_indices(goal, time_axis)
            if span is None:
                continue
            name = str(goal.get("label") or goal.get("goal_id") or "").strip()
            rows.append({"goal": goal, "t_index": span[1], "target": 0.0, "above_scale": False, "span": span,
                         "label": _shorten(name, 30), "key": _shorten(name, 40) or FAN_KEY_UNNAMED_GOAL_TEXT})
            continue
        t_index = classification.get("t_index")
        if t_index is None:
            continue
        target = _as_float(goal.get("target_amount_rappen"))
        if target is None:
            continue
        name = str(goal.get("label") or goal.get("goal_id") or "").strip()
        above_scale = float(target) > max_value
        if above_scale:
            amount = _tick_amount(int(round(float(target))), currency)
            label = FAN_ABOVE_SCALE_LABEL_TEXT.format(name=_shorten(name, 24), amount=amount).strip(" ·")
            key = FAN_KEY_ABOVE_SCALE_TEXT.format(name=_shorten(name or FAN_KEY_UNNAMED_GOAL_TEXT, 40), amount=amount)
        else:
            label = _shorten(name, 30)
            key = _shorten(name, 40) or FAN_KEY_UNNAMED_GOAL_TEXT
        rows.append({"goal": goal, "t_index": int(t_index), "target": float(target), "above_scale": above_scale,
                     "label": label, "key": key})
    order = sorted(range(len(rows)), key=lambda k: ((rows[k].get("span") or (rows[k]["t_index"],))[0], rows[k]["target"], k))
    for number, k in enumerate(order, start=1):
        rows[k]["number"] = number
    placed: list[tuple[int, int, int]] = []
    for k in order:
        span = rows[k].get("span")
        if span is None:
            continue
        busy = {lane for first, last, lane in placed if first <= span[1] and span[0] <= last}
        rows[k]["lane"] = next(lane for lane in range(len(placed) + 1) if lane not in busy)
        placed.append((span[0], span[1], rows[k]["lane"]))
    return rows


def _number_groups(items: list[dict], merge_mm: float | None) -> list[list[dict]]:
    """H-338 N2: Nummern in Folge zu Gruppen, solange die Punkte zweier
    aufeinanderfolgender Ziele hoechstens ``merge_mm`` auseinander liegen."""
    ordered = sorted(items, key=lambda item: item["number"])
    if merge_mm is None:
        return [[item] for item in ordered]
    groups: list[list[dict]] = []
    for item in ordered:
        last = groups[-1][-1] if groups else None
        if last is not None and math.hypot(item["x"] - last["x"], item["y"] - last["y"]) <= merge_mm:
            groups[-1].append(item)
        else:
            groups.append([item])
    return groups


def _group_text(group: list[dict]) -> str:
    numbers = [item["number"] for item in group]
    if len(numbers) == 1:
        return str(numbers[0])
    if len(numbers) == 2:
        return f"{numbers[0]}, {numbers[1]}"
    return f"{numbers[0]}–{numbers[-1]}"


def _goal_key_lines(rows: list[dict], max_width: float) -> list[list[tuple[str, str]]]:
    """H-330 R1 / H-338 N1: Schluessel «1 Name», bei einem Ziel ueber der Skala
    mit Betrag und Kennzeichnung, nach Nummer, umbrochen auf ``max_width``."""
    entries = [(str(row["number"]), row["key"]) for row in sorted(rows, key=lambda row: row["number"])]
    lines: list[list[tuple[str, str]]] = []
    width = 0.0
    for number, label in entries:
        w = _key_entry_width(number, label)
        if lines and width + w <= max_width:
            lines[-1].append((number, label))
            width += w
        else:
            lines.append([(number, label)])
            width = w
    return lines


def _key_entry_width(number: str, label: str) -> float:
    return (stringWidth(number, FONT_SANS_TABULAR, LABEL_FONT_SIZE) + 1.2 * mm
            + stringWidth(label, FONT_SANS, LABEL_FONT_SIZE) + 4 * mm)


def _draw_key_line(drawing: Drawing, x: float, y: float, entries) -> None:
    for number, label in entries:
        # Nummer in der Ziffernschrift (die Beschriftungen im Faecher sind fett).
        drawing.add(String(x, y, number, fontName=FONT_SANS_TABULAR, fontSize=LABEL_FONT_SIZE, fillColor=COLOR_INK))
        nx = x + stringWidth(number, FONT_SANS_TABULAR, LABEL_FONT_SIZE) + 1.2 * mm
        drawing.add(String(nx, y, label, fontName=FONT_SANS, fontSize=LABEL_FONT_SIZE, fillColor=COLOR_INK_MUTED))
        x += _key_entry_width(number, label)


def select_fan_bands(paths: dict[str, Any], n: int) -> dict[str, Any] | None:
    """Same rule as selectFanBands() in MonteCarloPathsChart.tsx.

    Prefers P10-P90 + P25-P75. If p10/p25/p90 are all absent (older
    payload): p5-p75, labelled as 70 %, asymmetric. Partially present or
    malformed: None (no chart instead of a silently different band).
    Expects already validated p5/p50/p75 of length n.
    """
    raw = {k: list(paths.get(k) or []) for k in ("p10", "p25", "p90")}
    p5 = [float(v) for v in (paths.get("p5") or [])]
    p75 = [float(v) for v in (paths.get("p75") or [])]
    if not any(raw.values()):
        return {
            "outer_lo": p5,
            "outer_hi": p75,
            "inner_lo": None,
            "inner_hi": None,
            "outer_legend": FAN_BAND_LEGACY_LEGEND_TEXT,  # C-H340-06
            "inner_legend": None,
        }
    parsed: dict[str, list[float]] = {}
    for key, values in raw.items():
        floats = [_as_float(v) for v in values]
        if len(floats) != n or any(v is None or not math.isfinite(v) for v in floats):
            return None
        parsed[key] = [float(v) for v in floats]  # type: ignore[arg-type]
    return {
        "outer_lo": parsed["p10"],
        "outer_hi": parsed["p90"],
        "inner_lo": parsed["p25"],
        "inner_hi": p75,
        "outer_legend": FAN_BAND_OUTER_LEGEND_TEXT,  # C-H340-06: Schwelle statt Haeufigkeit
        "inner_legend": FAN_BAND_INNER_LEGEND_TEXT,
    }


def nice_step(raw: float) -> float:
    """Smallest step from 1/2/2.5/5 x 10^k that is >= raw."""
    if not (raw > 0) or not math.isfinite(raw):
        return 1.0
    base = 10.0 ** math.floor(math.log10(raw))
    for m in (1.0, 2.0, 2.5, 5.0):
        candidate = m * base
        if candidate >= raw * (1 - 1e-12):
            return candidate
    return 10.0 * base


def compute_y_scale(fan_max: float, goal_targets: list[float]) -> tuple[float, float]:
    """Upper bound = smallest multiple of a round step covering 105 % of
    max(fan maximum, goals <= GOAL_SCALE_CAP x fan maximum); at most
    MAX_Y_INTERVALS intervals. Returns (max_value, step)."""
    safe_fan_max = fan_max if fan_max > 0 and math.isfinite(fan_max) else 1.0
    cap = safe_fan_max * GOAL_SCALE_CAP
    in_scale = [v for v in goal_targets if 0 < v <= cap]
    top = max([safe_fan_max, *in_scale]) * 1.05
    step = nice_step(top / MAX_Y_INTERVALS)
    max_value = math.ceil(top / step - 1e-9) * step
    return max_value, step


def _tick_amount(rappen: int, currency: str | None) -> str:
    """G7 N4: Betrag mit Waehrung; ist die Waehrung unbekannt, ohne Einheit (nicht raten)."""
    if not currency:
        return format_chf_rappen(rappen, with_unit=False)
    return format_chf_rappen(rappen, currency=currency)


def make_y_tick_formatter(max_value_rappen: float, step_rappen: float, currency: str | None = None):
    """One fixed number of decimals for the whole axis. From 1 Mio.:
    "<Waehrung> x.xx Mio." with as many decimals as the step needs; below: full
    amount with apostrophe (swiss_numbers.format_chf_rappen)."""
    if max_value_rappen < _MIO_RAPPEN:
        return lambda rappen: _tick_amount(int(round(rappen)), currency)
    step_mio = step_rappen / _MIO_RAPPEN
    decimals = 0
    while decimals < 3 and abs(step_mio * 10**decimals - round(step_mio * 10**decimals)) > 1e-9:
        decimals += 1

    def _fmt(rappen: float) -> str:
        if rappen == 0:
            return f"{currency} 0" if currency else "0"
        text = f"{rappen / _MIO_RAPPEN:.{decimals}f} Mio."
        return f"{currency} {text}" if currency else text

    return _fmt


def _band_points(lo, hi, x_for, y_for) -> list[float]:
    """Polygon: upper edge forward, lower edge backward."""
    points: list[float] = []
    for i, value in enumerate(hi):
        points.extend([x_for(i), y_for(float(value))])
    for i, value in reversed(list(enumerate(lo))):
        points.extend([x_for(i), y_for(float(value))])
    return points


def _draw_legend(
    drawing: Drawing, x: float, y: float, fan: dict[str, Any], any_above_scale: bool, *, keyed: bool = False,
) -> None:
    font_size = 7
    gap = 5 * mm

    def swatch_item(cx: float, fill, text: str) -> float:
        drawing.add(Polygon(
            [cx, y - 3, cx + 9, y - 3, cx + 9, y + 3, cx, y + 3],
            fillColor=fill,
            strokeColor=COLOR_P50,
            strokeWidth=0.4,
        ))
        drawing.add(String(
            cx + 12, y - 2, text,
            fontName=FONT_SANS, fontSize=font_size, fillColor=COLOR_INK_SUBTLE,
        ))
        return cx + 12 + stringWidth(text, FONT_SANS, font_size) + gap

    cursor = swatch_item(x, COLOR_BAND_FILL, fan["outer_legend"])
    if fan["inner_legend"]:
        cursor = swatch_item(cursor, COLOR_BAND_INNER_FILL, fan["inner_legend"])
    drawing.add(Line(
        cursor, y, cursor + 10, y,
        strokeColor=COLOR_P50,
        strokeWidth=1.8,
    ))
    median_text = "Median (P50)"
    drawing.add(String(
        cursor + 13, y - 2, median_text,
        fontName=FONT_SANS, fontSize=font_size, fillColor=COLOR_INK_SUBTLE,
    ))
    if any_above_scale:
        # Second legend line (still above the plot area, inside pad_top)
        y2 = y - 8
        drawing.add(Polygon(
            [x + 3.6, y2 + 3, x, y2 - 3, x + 7.2, y2 - 3],
            fillColor=COLOR_INK_SUBTLE,
            strokeColor=None,
        ))
        drawing.add(String(
            x + 12, y2 - 2, FAN_LEGEND_ABOVE_SCALE_KEYED_TEXT if keyed else FAN_LEGEND_ABOVE_SCALE_LABELLED_TEXT,
            fontName=FONT_SANS, fontSize=font_size, fillColor=COLOR_INK_SUBTLE,
        ))


def fan_value_basis_note(currency: str | None) -> str:
    """H-311 WM-17: Wertbasis des Faechers -- die Pfade sind nominal gerechnet
    (core.goal_metric_contract: «Die Pfade der Simulation sind nominal»).
    Wortgleich mit reporting/src/components/MonteCarloPathsChart.tsx."""
    unit = f" in {currency}" if currency else ""
    return f"Werte nominal{unit} des jeweiligen Jahres (nicht teuerungsbereinigt)."


def _as_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _shorten(value: str, max_len: int) -> str:
    if len(value) <= max_len:
        return value
    return value[: max_len - 3].rstrip() + "..."


__all__ = [
    "build_mc_paths_drawing",
    "fan_depletion_note",
    "fan_depletion_points",
    "fan_value_basis_note",
    "compute_y_scale",
    "make_y_tick_formatter",
    "nice_step",
    "select_fan_bands",
]
