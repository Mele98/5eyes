"""H-292 BT-06: keine interne Ticketnummer und kein Fachjargon im Kunden-PDF
Strategie-Backtest.

Der Abschnitt zum Kostenvergleich hiess «Brutto vs. Netto (Bug-#8b)», die
Spaltenkoepfe «Fee p.a.» und «Fee-Drag total». Kundentext ist Deutsch und
nennt keine internen Bezeichner.
"""
from __future__ import annotations

import datetime as _dt


def _blob(**kw) -> str:
    from services.pdf.base import BacktestData, PDFContext
    from services.pdf.documents.backtest import build_backtest_flowables

    ctx = PDFContext(mandate_name="Test", advisor_name="A",
                     report_date=_dt.date(2026, 12, 21), base_currency="CHF")
    base = dict(
        mandate_number="M-1", initial_value_rappen=1_000_000_00,
        soll_weights_bps={"equities": 6000, "bonds": 4000},
        start_year=2010, end_year=2022,
        soll_wealth_path_rappen=[(2009, 1_000_000_00), (2022, 1_600_000_00)],
        soll_metrics={"cagr_bps": 370, "vol_bps": 900, "max_drawdown_bps": 1200, "years_count": 13},
        strategy_fee_bps=100,
        soll_gross_wealth_path_rappen=[(2009, 1_000_000_00), (2022, 1_800_000_00)],
        benchmark_weights_bps={"equities": 6000, "bonds": 4000},
        benchmark_wealth_path_rappen=[(2009, 1_000_000_00), (2022, 1_500_000_00)],
        benchmark_fee_bps=30,
        benchmark_gross_wealth_path_rappen=[(2009, 1_000_000_00), (2022, 1_550_000_00)],
        fee_basis="fee_agreement",  # H-292 BT-07/D2: Kostenblock nur mit Vereinbarung
    )
    base.update(kw)
    out = []
    for f in build_backtest_flowables(ctx, BacktestData(**base)):
        txt = getattr(f, "text", None)
        if txt:
            out.append(str(txt))
    return "\n".join(out)


def test_fee_section_title_is_customer_text_without_ticket():
    blob = _blob()
    assert "Brutto und netto nach Kosten" in blob
    assert "Bug-#" not in blob
    assert "Brutto vs. Netto" not in blob


def test_fee_table_headers_are_german():
    blob = _blob()
    for jargon in ("Fee p.a.", "Fee-Drag", "Fee-Abzug", "Bucket-Update"):
        assert jargon not in blob, jargon
    for header in ("Kosten p.a.", "Endwert brutto", "Endwert netto", "Kostenwirkung gesamt"):
        assert header in blob, header
