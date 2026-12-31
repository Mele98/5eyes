"""H-317 (G5, Bildpruefung): Stresstabelle im PDF ohne verwaiste Zeile.

Befund: im gerenderten Beratungsbericht stand die letzte Tabellenzeile (1973/74)
allein, ohne Kopfzeile, auf einer neuen Seite; der Spaltenkopf «Erholungsdauer
des Referenzereignisses (Markt) (in Monaten, ...)» brach mitten im Wort um.
Fix: Tabelle zusammengehalten (KeepTogether), Kopf wiederholt (repeatRows=1),
kurzer Kopf «Erholung (Mt.)», Definition im Hinweis zur Datengrundlage.

Pruefung: die Tabelle wird hinter Fuellraum jeder Hoehe (2-mm-Schritte ueber
eine ganze Seite) gesetzt; auf jeder Seite mit einer Szenariozeile muessen der
Kopf und alle fuenf Szenarien stehen. Ohne Fix gibt es Hoehen, bei denen eine
Zeile allein auf die naechste Seite faellt.
"""
from __future__ import annotations

from io import BytesIO

from pypdf import PdfReader
from reportlab.lib.units import mm
from reportlab.platypus import KeepTogether, SimpleDocTemplate, Spacer, Table

from core.customer_terms import STRESS_RECOVERY_SHORT_LABEL
from services.pdf import styles as dc_geo  # Depotcheck: A4 quer
from services.pdf.components import advisory_palette as ar_geo  # Beratungsbericht: A4 hoch

LABELS = ("Szenario-A", "Szenario-B", "Szenario-C", "Szenario-D", "Szenario-E")
SCENARIOS = [
    {"id": f"s{i}", "label": label, "period": "Jan 2000 – Dez 2002", "cumulative_return_bps": -1000 - i,
     "max_drawdown_bps": 1500 + i, "recovery_months": 49, "recovery_status": "recovered"}
    for i, label in enumerate(LABELS)
]


def _pages(flowables_factory, filler_mm: float, geo) -> list[str]:
    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=geo.PAGE_SIZE, leftMargin=geo.MARGIN_LEFT, rightMargin=geo.MARGIN_RIGHT,
                            topMargin=geo.MARGIN_TOP, bottomMargin=geo.MARGIN_BOTTOM)
    doc.build([Spacer(1, filler_mm * mm), *flowables_factory()])
    return [p.extract_text() or "" for p in PdfReader(BytesIO(buf.getvalue())).pages]


def _assert_never_orphaned(flowables_factory, geo, closing: str | None = None):
    page_mm = (geo.PAGE_SIZE[1] - geo.MARGIN_TOP - geo.MARGIN_BOTTOM) / mm
    checked = 0
    for step in range(0, int(page_mm) - 4, 2):
        for text in _pages(flowables_factory, step, geo):
            on_page = [lb for lb in LABELS if lb in text]
            if not on_page:
                continue
            checked += 1
            assert "Szenario" in text.replace("Szenario-", "") and STRESS_RECOVERY_SHORT_LABEL in text, (step, text)
            assert on_page == list(LABELS), (step, on_page)  # nie eine einzelne Zeile allein
            if closing:  # Schlussnotiz steht bei der Tabelle, nie allein auf der Folgeseite
                assert closing in text, (step, text)
    assert checked >= int(page_mm) // 2 - 3


def _stress_table_in(flowables) -> tuple[KeepTogether, Table]:
    for f in flowables:
        if isinstance(f, KeepTogether):
            tables = [c for c in f._content if isinstance(c, Table) and "Szenario" in repr(c._cellvalues[0])]
            if tables:
                return f, tables[0]
    raise AssertionError("Stresstabelle nicht in KeepTogether")


def test_advisory_report_stress_table_is_kept_together_with_header():
    from services.pdf.documents import advisory_report as ar

    styles = ar.make_advisory_styles()
    sr = {"scenarios": SCENARIOS, "currency_note": "Hinweis Datengrundlage.", "note": "Schlussnotiz-X."}
    _keep, table = _stress_table_in(ar._build_stress_replay_flowables(sr, styles))
    assert table.repeatRows == 1
    _assert_never_orphaned(lambda: ar._build_stress_replay_flowables(sr, styles), ar_geo, "Schlussnotiz-X.")


def _depotcheck_data():
    from tests.pdf.test_depotcheck_soll_analysis import _context, _data
    from dataclasses import replace

    return _context(), replace(_data(), stress_scenarios=SCENARIOS, stress_currency_note="Hinweis.")


def test_depotcheck_stress_table_is_kept_together_with_header():
    from services.pdf.documents.depotcheck import build_depotcheck_flowables

    ctx, data = _depotcheck_data()
    keep, table = _stress_table_in(build_depotcheck_flowables(ctx, data))
    assert table.repeatRows == 1
    _assert_never_orphaned(lambda: [_stress_table_in(build_depotcheck_flowables(ctx, data))[0]], dc_geo)


def test_recovery_header_is_short_and_defined_in_the_note():
    from core.customer_terms import STRESS_RECOVERY_DEFINITION
    from services.pdf.components.stress_table import make_stress_table
    from services.pdf.documents import advisory_report as ar

    assert STRESS_RECOVERY_SHORT_LABEL == "Erholung (Mt.)"
    assert STRESS_RECOVERY_DEFINITION.startswith(STRESS_RECOVERY_SHORT_LABEL)
    heads = [repr(make_stress_table(SCENARIOS)._cellvalues[0]),
             repr(ar._stress_replay_table(SCENARIOS, ar.make_advisory_styles())._cellvalues[0])]
    for head in heads:
        assert STRESS_RECOVERY_SHORT_LABEL in head
        assert "Referenzereignisses" not in head and "Szenariokatalog" not in head
