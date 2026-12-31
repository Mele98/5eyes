"""Sprint U-P17c (2026-05-22): Drawdown-Chart für Backtest-PDF.

ReportLab Drawing mit Area-Fill (Polygon zwischen Linie und Zero-Achse).
DD-Werte sind ≤ 0, Anzeige als negatives Prozent.
"""
from __future__ import annotations
from core.presentation_rounding import format_bps_loss_pct

from typing import Mapping, Sequence

from reportlab.graphics.shapes import Drawing, Line, Polygon, PolyLine, String
from reportlab.lib import colors as rl_colors
from reportlab.lib.units import mm

from services.pdf.styles import (
    COLOR_BORDER,
    COLOR_TEXT,
    COLOR_TEXT_LIGHT,
    FONT_BOLD,
    FONT_DEFAULT,
    PAGE_SIZE,
    nice_axis_ticks,
    year_axis_labels,
)

SOLL_COLOR = rl_colors.HexColor("#1e4b8f")
BENCHMARK_COLOR = rl_colors.HexColor("#92400e")


def _fmt_neg_pct(bps: int) -> str:
    # H-306 Rest 3: zentral, auf 0 gerundet ohne Vorzeichen (nie «-0 %»).
    return format_bps_loss_pct(abs(int(bps or 0)), decimals=0)


def make_drawdown_chart(
    soll_dd: Sequence[Mapping],
    benchmark_dd: Sequence[Mapping] | None = None,
    *,
    width_mm: float | None = None,
    height_mm: float = 38.0,
    title: str | None = None,
    primary_label: str = "SOLL-Strategie",
    resolution: str | None = None,
    benchmark_label: str = "Benchmark",
) -> Drawing:
    """Drawdown-Chart als ReportLab Drawing.

    Args:
        soll_dd: [{"year": int, "drawdown_bps": int}, ...] — bps ≤ 0
        benchmark_dd: optional gleiches Format
        resolution: "annual"/"daily" -- H-318a F-6 wie make_wealth_chart
            (Jahresmitte, Legende ueber der Zeichenflaeche).
    """
    page_width, _ = PAGE_SIZE
    inner_w_mm = (page_width - 24 * mm) / mm
    W = (width_mm if width_mm is not None else inner_w_mm) * mm
    H = height_mm * mm
    margin_left = 20 * mm
    margin_right = 6 * mm
    period_axis = resolution in ("annual", "daily")
    margin_top = (8 * mm) if title else ((7 * mm) if period_axis else (3 * mm))
    margin_bottom = 8 * mm
    inner_w = W - margin_left - margin_right
    inner_h = H - margin_top - margin_bottom

    drawing = Drawing(W, H)

    if not soll_dd:
        drawing.add(String(W / 2, H / 2, "Kein Verlauf der Rückgänge",
                           textAnchor="middle", fontName=FONT_DEFAULT, fontSize=9,
                           fillColor=COLOR_TEXT_LIGHT))
        return drawing

    if title:
        drawing.add(String(margin_left, H - margin_top + 2,
                           title, fontName=FONT_BOLD, fontSize=10,
                           fillColor=COLOR_TEXT))

    series: list[tuple[Sequence[Mapping], rl_colors.Color, str]] = [
        (soll_dd, SOLL_COLOR, primary_label),
    ]
    if benchmark_dd:
        series.append((benchmark_dd, BENCHMARK_COLOR, benchmark_label))  # H-318a F-7

    all_x = [float(d["year"]) for path, _c, _l in series for d in path]
    all_bps = [int(d.get("drawdown_bps", 0) or 0) for path, _c, _l in series for d in path]
    x_min, x_max = min(all_x), max(all_x)
    if x_max == x_min:
        x_max = x_min + 1
    # H-306: runde Teilstriche (1-2-5-Raster in bps, mind. 1 %), oben bei 0.
    y_ticks = nice_axis_ticks(min(all_bps + [-100]), 0, target=3, min_step=100)
    y_min, y_max = y_ticks[0], 0

    def x_px(year: float) -> float:
        return margin_left + (float(year) - x_min) / (x_max - x_min) * inner_w

    def y_px(bps: int) -> float:
        return margin_bottom + (bps - y_min) / (y_max - y_min) * inner_h

    # Gridlines + y-Labels an den runden Teilstrichen
    for bps_val in y_ticks:
        y = y_px(bps_val)
        drawing.add(Line(margin_left, y, W - margin_right, y,
                         strokeColor=COLOR_BORDER, strokeWidth=0.4))
        drawing.add(String(margin_left - 3, y - 2.5,
                           _fmt_neg_pct(int(bps_val)),
                           textAnchor="end", fontName=FONT_DEFAULT, fontSize=7,
                           fillColor=COLOR_TEXT_LIGHT))

    # Zero-Linie betonen
    zero_y = y_px(0)
    drawing.add(Line(margin_left, zero_y, W - margin_right, zero_y,
                     strokeColor=COLOR_TEXT_LIGHT, strokeWidth=0.6, strokeDashArray=[2, 2]))

    # X-Labels: ganzzahlige Jahre aus numerischer Domäne (Annual + Daily)
    # H-318a F-6: mit Aufloesung Jahresmitte, Teilstriche an den Jahresgrenzen.
    if period_axis:
        import math as _math
        for yr in range(int(_math.ceil(x_min)), int(_math.floor(x_max)) + 1):
            drawing.add(Line(x_px(yr), margin_bottom, x_px(yr), margin_bottom - 2,
                             strokeColor=COLOR_BORDER, strokeWidth=0.4))
    for xv, text in year_axis_labels(x_min, x_max, resolution):
        drawing.add(String(x_px(xv), margin_bottom - (7 if period_axis else 6), text,
                           textAnchor="middle", fontName=FONT_DEFAULT, fontSize=7,
                           fillColor=COLOR_TEXT_LIGHT))

    # Area-Polygons + Linien
    for path, color, _label in series:
        sorted_path = sorted(path, key=lambda d: float(d["year"]))
        # Polygon-Punkte: erst Wertelinie, dann zurück auf 0 für Area-Fill
        coords: list[float] = []
        for d in sorted_path:
            coords.extend([x_px(float(d["year"])), y_px(int(d.get("drawdown_bps", 0) or 0))])
        if len(coords) >= 4:
            area_coords = list(coords)
            # close back along zero
            area_coords.extend([x_px(float(sorted_path[-1]["year"])), y_px(0)])
            area_coords.extend([x_px(float(sorted_path[0]["year"])), y_px(0)])
            drawing.add(Polygon(area_coords,
                                fillColor=color,
                                fillOpacity=0.10,
                                strokeColor=None))
            drawing.add(PolyLine(coords, strokeColor=color, strokeWidth=1.2))

    # Legende (oben rechts)
    if period_axis and not title:
        # H-318a F-6 (c): Legende ueber der Null-Linie, nicht auf den Linien.
        _legend_row(drawing, margin_left + 4, H - margin_top + 2.5 * mm, series, stroke_width=1.6)
        return drawing
    legend_x = margin_left + 4
    legend_y = H - margin_top + 1 if not title else H - margin_top - 5
    for idx, (_path, color, label) in enumerate(series):
        yy = legend_y - idx * 10  # H-306: Zeilenabstand > Schriftgroesse 8 (vorher ueberlappend)
        drawing.add(Line(legend_x, yy, legend_x + 8, yy,
                         strokeColor=color, strokeWidth=1.6))
        drawing.add(String(legend_x + 10, yy - 2,
                           label, fontName=FONT_DEFAULT, fontSize=8,
                           fillColor=COLOR_TEXT))

    return drawing


def _legend_row(drawing: Drawing, x: float, y: float, series, *, stroke_width: float) -> None:
    """Legende in einer Zeile (wie wealth_chart._legend_row, ohne Modulkante)."""
    from reportlab.pdfbase.pdfmetrics import stringWidth

    for _path, color, label in series:
        drawing.add(Line(x, y + 2, x + 8, y + 2, strokeColor=color, strokeWidth=stroke_width))
        drawing.add(String(x + 10, y, label, fontName=FONT_DEFAULT, fontSize=8, fillColor=COLOR_TEXT))
        x += 10 + stringWidth(str(label), FONT_DEFAULT, 8) + 14
