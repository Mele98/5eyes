"""H-306 Nachaudit (CIO-Sicht): lesbare Diagramme und keine Ueberlappungen.

Befunde (Seitenbilder):
- Depotcheck «Performancevergleich»: Vermoegensverlauf nur 30 mm hoch, sechs
  Achsenbeschriftungen uebereinander, Legende ueberlappt.
- Beratungsbericht Sektion 17: der Verlustbalken (Label 24 mm + Balken 48 mm)
  ragte aus seiner 42-mm-Spalte in die Zeitraumspalte; in der Fusszeile lag der
  zentrierte Entscheid-/IC-Hinweis ueber «Generiert ...».
"""
from __future__ import annotations

from dataclasses import replace
from io import BytesIO

from pypdf import PdfReader
from reportlab.graphics.shapes import Drawing
from reportlab.lib.units import mm
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.platypus import Table

from services.pdf.reportlab_renderer import ReportLabRenderer
from tests.pdf.test_depotcheck_soll_analysis import _context, _data


def _drawings(flowables):
    for f in flowables:
        if isinstance(f, Drawing):
            yield f
        elif isinstance(f, Table):
            for row in f._cellvalues:
                for cell in row:
                    yield from _drawings(cell if isinstance(cell, (list, tuple)) else [cell])


def _dense():
    return replace(
        _data(),
        soll_country_exposure_bps={f"Land {i:02d}": max(50, 2200 - i * 150) for i in range(12)},
        soll_sector_exposure_bps={f"Sektor {i:02d}": max(50, 2400 - i * 165) for i in range(12)},
        top_positions=[{"product_name": f"Zielposition {i:02d}", "sub_asset_class": f"Subanlageklasse {i:02d}",
                        "weight_bps": 1600 - i * 100, "amount_rappen": (160_000 - i * 10_000) * 100}
                       for i in range(10)])


def test_depotcheck_performance_chart_is_readable_height():
    from services.pdf.documents.depotcheck import build_depotcheck_flowables

    flows = build_depotcheck_flowables(_context(), _dense())
    charts = [d for d in _drawings(flows)
              if any(getattr(c, "text", "") == "Historischer Vermögensverlauf" for c in d.contents)]
    assert len(charts) == 1
    assert charts[0].height >= 65 * mm, f"Diagramm nur {charts[0].height / mm:.0f} mm hoch"


def test_depotcheck_dense_page_count_unchanged_and_notes_with_chart():
    pdf = ReportLabRenderer().render_depotcheck(_context(), _dense())
    pages = [p.extract_text() or "" for p in PdfReader(BytesIO(pdf)).pages]
    assert len(pages) == 11, len(pages)
    perf = [t for t in pages if "Performancevergleich" in t and "Historischer Vermögensverlauf" in t]
    assert len(perf) == 1 and "Simulierte, hypothetische Wertentwicklung" in perf[0]


def _stress_scenarios():
    from services.backtest_stress import compute_stress_for_weights
    from tests.stress_fx_helpers import IDENTITY_FX

    return compute_stress_for_weights({"equities": 7000, "bonds": 1500, "real_estate": 500,
                                       "alternatives": 700, "liquidity": 300}, IDENTITY_FX)


def test_advisory_stress_bar_fits_its_column():
    from services.pdf.documents import advisory_report as ar

    table = ar._stress_replay_table(_stress_scenarios(), ar.make_advisory_styles())
    col_w = table._colWidths[2]
    pad = 2 * ar._STRESS_CELL_PADDING
    for row in table._cellvalues[1:]:
        cell = row[2]
        assert isinstance(cell, Table)
        width = sum(cell._colWidths)
        assert width <= col_w - pad + 0.01, f"Balkenzelle {width / mm:.1f} mm > Spalte {(col_w - pad) / mm:.1f} mm"


class _Canvas:
    def __init__(self):
        self.font = ("Helvetica", 8)
        self.strings = []

    def __getattr__(self, name):
        return lambda *a, **k: None

    def setFont(self, name, size, *a):
        self.font = (name, size)

    def _add(self, x0, y, text):
        w = stringWidth(text, *self.font)
        self.strings.append((y, x0, x0 + w, text))

    def drawString(self, x, y, text, *a, **k):
        self._add(x, y, text)

    def drawRightString(self, x, y, text, *a, **k):
        self._add(x - stringWidth(text, *self.font), y, text)

    def drawCentredString(self, x, y, text, *a, **k):
        self._add(x - stringWidth(text, *self.font) / 2, y, text)


def test_advisory_footer_strings_do_not_overlap():
    from core.customer_terms import decision_footer_label
    from services.pdf.components.advisory_page_chrome import _draw_advisory_page_chrome

    c = _Canvas()
    _draw_advisory_page_chrome(
        c, page_number=18, total_pages=24, mandate_number="M-M3_EUR_dynamisch-1797974965279",
        generated_at_pretty="22.12.2026 22:29",
        decision_label=decision_footer_label({"ic_release_status": "DRAFT"}),
    )
    from core.customer_terms import IC_UNRELEASED_FOOTER  # H-396 (A1210c-07): Kundenbegriff statt «IC»
    assert any(IC_UNRELEASED_FOOTER in s[3] for s in c.strings)
    for i, a in enumerate(c.strings):
        for b in c.strings[i + 1:]:
            if abs(a[0] - b[0]) < 6:  # gleiche Zeile
                assert a[2] + 2 <= b[1] or b[2] + 2 <= a[1], f"ueberlappend: {a[3]!r} / {b[3]!r}"
