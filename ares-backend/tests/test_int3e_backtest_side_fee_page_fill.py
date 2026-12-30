"""[INT] Integrationsrunde 3e: Backtest-PDF mit Gebuehr je Vergleichsseite
ohne halbleere Hauptseite.

#1168 (H-318a F-6) passt den Wealth-Chart knappem Platz an, aber nur bis
``WEALTH_CHART_MIN_HEIGHT_MM`` (50 mm, abgestimmt auf die damaligen
Hinweistexte). #1165 (H-316) verlaengert den Kostenhinweis, sobald die
Benchmark eine eigene Gebuehr traegt («Benchmark nach angenommener Gebuehr ...
Beide Seiten nach Vermoegensverwaltungsgebuehr ...»). Kombiniert fehlte im
Abnahmefall (SOLL gegen Benchmark, Gebuehr je Seite) eine Zeile: der Chart
brach auf Seite 3 um, die Hauptseite blieb zu rund 40 % leer, die Kennzahlen
standen allein auf Seite 4 (6 statt 5 Seiten).
"""
from __future__ import annotations

import json
from datetime import date
from io import BytesIO

import pytest
from pypdf import PdfReader

from models.mandates import Mandate
from tests.test_h292_bt01_backtest_fx import sf  # noqa: F401
from tests.test_h318a_backtest_fee_basis import W, _seed

SIDE_FEE = {"annual_bps": 120, "fee_origin": "assumed_user_input", "v": 1,
            "vat_status": "plus_vat", "vat_rate_bps": 810}


def _pages(SF, *, benchmark_fee: bool) -> list[str]:
    from routers.pdf_reports import _build_backtest_data
    from services.pdf.base import PDFContext
    from services.pdf.reportlab_renderer import ReportLabRenderer

    mid = _seed(SF, ta_policy_fee=100)
    if benchmark_fee:
        with SF() as s:
            s.get(Mandate, mid).benchmark_fee_json = json.dumps(SIDE_FEE, sort_keys=True, separators=(",", ":"))
            s.commit()
    with SF() as s:
        data = _build_backtest_data(s.get(Mandate, mid), s, start_year=None, end_year=None,
                                    benchmark_weights_bps=dict(W))
    assert data.comparison_equivalence["equivalent"] is benchmark_fee
    ctx = PDFContext(mandate_name="Muster Grüter", advisor_name="Zoë Ärni", report_date=date(2026, 12, 26),
                     base_currency="CHF", mandate_type="Anlageberatung", jurisdiction="CH")
    pdf = ReportLabRenderer().render_backtest(ctx, data)
    return [p.extract_text() or "" for p in PdfReader(BytesIO(pdf)).pages]


@pytest.mark.parametrize("benchmark_fee", [False, True], ids=["benchmark-brutto", "gebuehr-je-seite"])
def test_main_page_carries_the_wealth_chart_and_metrics_follow_on_page_3(sf, benchmark_fee):  # noqa: F811
    pages = _pages(sf, benchmark_fee=benchmark_fee)
    main, charts = pages[1], pages[2]
    assert "Kosten:" in main
    assert "Wertentwicklung in CHF" in main, "Wealth-Chart nicht auf der Hauptseite (Hauptseite halb leer)"
    # H-314 W4-2 (Koordinator Punkte 1-3): Seite 3 traegt das Ergebnis --
    # Kennzahlen vor/nach Gebuehren und die Tabelle Brutto/netto als Einheit.
    assert "Kennzahlen" in charts and "Brutto und netto nach Kosten" in charts, \
        "Kennzahlen allein auf einer Folgeseite"
    assert any("Rückgang vom Höchststand" in p for p in pages[2:4])  # pk69c
    assert len(pages) == 5
