"""Sprint U-P17c (2026-05-22): Wealth-Index-Chart für Backtest-PDF.

ReportLab Drawing mit Polyline + Gitter + Achsen + Legende. Eine oder
zwei Linien (SOLL + optional Benchmark). Inline-SVG-freier Ansatz, der
identisch funktioniert wie das Frontend-SVG aber als ReportLab-Drawing.
"""
from __future__ import annotations
from core.presentation_rounding import format_amount_minor, format_minor_number

from typing import Sequence

from reportlab.graphics.shapes import Drawing, Line, Polygon, PolyLine, Rect, String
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



def _format_chf(rappen: int, currency: str, value_basis: str = "amount") -> str:
    # N-894-10: Achsenbeschriftung in Mandatswaehrung (Dokument reicht ctx.base_currency).
    # H-306 AUD-BT-08: indexierter Pfad (Start = 100) ohne Waehrungsbetrag.
    if value_basis == "index":
        return format_minor_number(int(rappen), decimals=0)
    return format_amount_minor(int(rappen), currency)


def make_wealth_chart(
    soll_path: Sequence[Sequence],
    benchmark_path: Sequence[Sequence] | None = None,
    *,
    width_mm: float | None = None,
    height_mm: float = 70.0,
    title: str | None = None,
    primary_label: str = "SOLL-Strategie",
    benchmark_label: str = "Benchmark",
    currency: str = "CHF",
    value_basis: str = "amount",
    resolution: str | None = None,
) -> Drawing:
    """Wealth-Index-Chart als ReportLab Drawing.

    Args:
        soll_path: [(year, rappen), ...] inkl. Initial-Eintrag
        benchmark_path: [(year, rappen), ...] optional
        width_mm: Drawing-Breite, default = Page-Innenbreite
        height_mm: Drawing-Höhe
        title: optionaler Chart-Titel (nicht der Section-Header)
        resolution: "annual"/"daily" -- H-318a F-6: Jahresbeschriftung in der
            Mitte des Jahres (Achse beginnt beim ersten Jahr des Zeitraums),
            Legende ueber der Zeichenflaeche; ``None`` = bisherige Darstellung.
    """
    page_width, _ = PAGE_SIZE
    inner_w_mm = (page_width - 24 * mm) / mm
    W = (width_mm if width_mm is not None else inner_w_mm) * mm
    H = height_mm * mm
    margin_left = 20 * mm
    margin_right = 6 * mm
    period_axis = resolution in ("annual", "daily")
    margin_top = (10 * mm) if title else ((8 * mm) if period_axis else (4 * mm))
    margin_bottom = 10 * mm
    inner_w = W - margin_left - margin_right
    inner_h = H - margin_top - margin_bottom

    drawing = Drawing(W, H)

    if not soll_path:
        drawing.add(String(W / 2, H / 2, "Keine Daten zur Wertentwicklung",
                           textAnchor="middle", fontName=FONT_DEFAULT, fontSize=9,
                           fillColor=COLOR_TEXT_LIGHT))
        return drawing

    if title:
        drawing.add(String(margin_left, H - margin_top + 4,
                           title, fontName=FONT_BOLD, fontSize=10,
                           fillColor=COLOR_TEXT))

    series: list[tuple[Sequence[Sequence], rl_colors.Color, str]] = [
        (soll_path, SOLL_COLOR, primary_label),
    ]
    if benchmark_path:
        series.append((benchmark_path, BENCHMARK_COLOR, benchmark_label))  # H-318a F-7

    # x-Domain (numerisch: ganzzahlige Jahre im Annual-Modus,
    # float-Jahr-Labels im Daily-Modus)
    all_x = [float(pt[0]) for path, _c, _l in series for pt in path]
    all_vals = [int(pt[1]) for path, _c, _l in series for pt in path]
    x_min, x_max = min(all_x), max(all_x)
    if x_max == x_min:
        x_max = x_min + 1

    # y-Domain: runde Teilstriche (1-2-5-Raster, kleinster Schritt 1 Einheit
    # = 100 Minor), die Achse umschliesst alle Werte inkl. des Startwerts.
    y_ticks = nice_axis_ticks(min(all_vals), max(all_vals), target=5, min_step=100)
    y_min, y_max = y_ticks[0], y_ticks[-1]

    def x_px(year: float) -> float:
        return margin_left + (float(year) - x_min) / (x_max - x_min) * inner_w

    def y_px(val: int) -> float:
        # 0 = bottom, h = top
        return margin_bottom + (val - y_min) / (y_max - y_min) * inner_h

    # Gridlines + y-Labels an den runden Teilstrichen
    for y_val in y_ticks:
        y = y_px(y_val)
        drawing.add(Line(margin_left, y, W - margin_right, y,
                         strokeColor=COLOR_BORDER, strokeWidth=0.4))
        drawing.add(String(margin_left - 3, y - 2.5,
                           _format_chf(y_val, currency, value_basis),
                           textAnchor="end", fontName=FONT_DEFAULT, fontSize=7,
                           fillColor=COLOR_TEXT_LIGHT))

    # x-Labels: ganzzahlige Jahre aus der numerischen Domäne ableiten
    # (funktioniert für Annual = ganze Jahre und Daily = float-Labels).
    # H-318a F-6: mit Aufloesung Jahresmitte, Teilstriche an den Jahresgrenzen.
    if period_axis:
        import math as _math
        for yr in range(int(_math.ceil(x_min)), int(_math.floor(x_max)) + 1):
            drawing.add(Line(x_px(yr), margin_bottom, x_px(yr), margin_bottom - 2,
                             strokeColor=COLOR_BORDER, strokeWidth=0.4))
    for xv, text in year_axis_labels(x_min, x_max, resolution):
        drawing.add(String(x_px(xv), margin_bottom - (8 if period_axis else 7), text,
                           textAnchor="middle", fontName=FONT_DEFAULT, fontSize=7,
                           fillColor=COLOR_TEXT_LIGHT))

    # Polylines
    for path, color, _label in series:
        coords: list[float] = []
        for pt in path:
            coords.extend([x_px(float(pt[0])), y_px(int(pt[1]))])
        drawing.add(PolyLine(coords, strokeColor=color, strokeWidth=1.4))

    # Legende oben rechts (oder unter Titel)
    if period_axis and not title:
        # H-318a F-6 (c): Legende nebeneinander UEBER der Zeichenflaeche, nie
        # ueber den Linien.
        _legend_row(drawing, margin_left + 4, H - margin_top + 3 * mm, series, stroke_width=1.8)
        return drawing
    legend_x = margin_left + 4
    legend_y = H - margin_top + 1 if not title else H - margin_top - 6
    for idx, (_path, color, label) in enumerate(series):
        yy = legend_y - idx * 10  # H-306: Zeilenabstand > Schriftgroesse 8 (vorher ueberlappend)
        drawing.add(Line(legend_x, yy, legend_x + 8, yy,
                         strokeColor=color, strokeWidth=1.8))
        drawing.add(String(legend_x + 10, yy - 2,
                           label, fontName=FONT_DEFAULT, fontSize=8,
                           fillColor=COLOR_TEXT))

    return drawing


def _legend_row(drawing: Drawing, x: float, y: float, series, *, stroke_width: float) -> None:
    """Legende in einer Zeile (Strich + Bezeichnung je Reihe)."""
    from reportlab.pdfbase.pdfmetrics import stringWidth

    for _path, color, label in series:
        drawing.add(Line(x, y + 2, x + 8, y + 2, strokeColor=color, strokeWidth=stroke_width))
        drawing.add(String(x + 10, y, label, fontName=FONT_DEFAULT, fontSize=8, fillColor=COLOR_TEXT))
        x += 10 + stringWidth(str(label), FONT_DEFAULT, 8) + 14
