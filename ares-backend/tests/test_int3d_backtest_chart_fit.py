"""[INT] Integration 3d (#1160 x #1156/#1162): Wertentwicklungs-Chart im
Backtest-PDF bleibt bei seinem Titel.

Befund CI #1161 @9629b8a9 (test_backtest_projection_gate): die Entwurfszeile
(#1160, +6 mm oben) und der laengere Hinweisblock (#1156-Kostenhinweise,
#1162 Jahresend-Drawdown) liessen den 72-mm-Chart um 0.4 mm nicht mehr auf
Seite 2 passen -- Titel «Wertentwicklung in CHF» allein am Seitenende, halbe
Seite leer, Chart (mit «SOLL-Strategie») auf Seite 3. ``_TitledFitChart``:
Titel und Chart eine Einheit; fehlt wenig Platz, schrumpft der Chart
gleichmaessig bis ``WEALTH_CHART_MIN_HEIGHT_MM``; fehlt mehr, bricht die
Einheit samt Titel um. H-318a F-6 (d): statt zu skalieren wird der Chart mit der
verfuegbaren Hoehe neu gezeichnet (volle Breite).
"""
from __future__ import annotations

import sys
from io import BytesIO
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pypdf import PdfReader  # noqa: E402
from reportlab.graphics.shapes import Drawing, String  # noqa: E402
from reportlab.lib.pagesizes import A4, landscape  # noqa: E402
from reportlab.lib.units import mm  # noqa: E402
from reportlab.platypus import SimpleDocTemplate, Spacer  # noqa: E402

from services.pdf.documents import backtest as bt  # noqa: E402

PAGE = landscape(A4)
TOP = BOTTOM = 10 * mm


def _pages(room_mm: float) -> list[str]:
    """Seite mit Platz ``room_mm`` fuer Titel + Chart nach einem Fueller."""
    title = bt._section_title("Wertentwicklung in CHF")
    unit = bt._TitledFitChart(title, _drawing, height=72 * mm,
                              min_height=bt.WEALTH_CHART_MIN_HEIGHT_MM * mm)
    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=PAGE, topMargin=TOP, bottomMargin=BOTTOM,
                            leftMargin=10 * mm, rightMargin=10 * mm)
    frame_h = PAGE[1] - TOP - BOTTOM - 12  # Frame-Padding 2 x 6 pt
    filler = frame_h - room_mm * mm - unit.getSpaceBefore()
    doc.build([Spacer(1, filler), unit])
    return [p.extract_text() or "" for p in PdfReader(BytesIO(buf.getvalue())).pages]


def _drawing(height_mm: float) -> Drawing:
    drawing = Drawing(200 * mm, height_mm * mm)
    drawing.add(String(10, 10, "SOLL-Strategie"))
    return drawing


def _title_h() -> float:
    t = bt._section_title("Wertentwicklung in CHF")
    _w, h = t.wrap(270 * mm, 1000)
    return h + t.getSpaceAfter()


@pytest.mark.parametrize("missing_mm", [0.4, 5.0, 11.0])
def test_slightly_short_page_keeps_title_and_chart_together(missing_mm):
    room = (_title_h() / mm) + 72.0 - missing_mm
    pages = _pages(room)
    assert len(pages) == 1, [p[:60] for p in pages]
    assert "Wertentwicklung in CHF" in pages[0] and "SOLL-Strategie" in pages[0]


def test_much_too_short_page_moves_title_with_chart():
    room = (_title_h() / mm) + bt.WEALTH_CHART_MIN_HEIGHT_MM - 5.0
    pages = _pages(room)
    assert len(pages) == 2
    assert "Wertentwicklung" not in pages[0], "Titel allein am Seitenende"
    assert "Wertentwicklung in CHF" in pages[1] and "SOLL-Strategie" in pages[1]


def test_enough_room_keeps_full_height():
    unit = bt._TitledFitChart(bt._section_title("x"), _drawing, height=72 * mm, min_height=60 * mm)
    _w, h = unit.wrap(270 * mm, 500 * mm)
    assert abs(unit.drawing.height - 72 * mm) < 1e-6 and abs(h - unit._title_h - 72 * mm) < 1e-6
    _w, h = unit.wrap(270 * mm, unit._title_h + 66 * mm)
    # neu gezeichnet: Hoehe 66 mm, Breite unveraendert (keine Skalierung)
    assert abs(unit.drawing.height - 66 * mm) < 1e-6 and abs(h - unit._title_h - 66 * mm) < 1e-6
    assert abs(unit.drawing.width - 200 * mm) < 1e-6
