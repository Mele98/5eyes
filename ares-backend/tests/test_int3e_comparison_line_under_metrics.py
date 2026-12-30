"""[INT] Integrationsrunde 3e: Satz «Vergleich (nicht) gleichwertig» steht
direkt unter der Kennzahlentabelle, im selben Block.

#1168 (H-318a F-6) fasst Titel «Kennzahlen» und Tabelle in einen
KeepTogether-Block; #1165 (H-316/H-318a Abnahmefall) haengt den
Vergleichssatz nach der Tabelle an ``flowables``. Automatisch gemischt landete
der Satz VOR dem Block (also ueber dem Titel «Kennzahlen») und konnte von der
Tabelle getrennt umbrechen.
"""
from __future__ import annotations

import datetime as _dt

from reportlab.platypus import KeepTogether, Paragraph

from services.pdf.base import BacktestData, PDFContext
from services.pdf.documents.backtest import build_backtest_flowables

LABEL = ("Vergleich nicht gleichwertig: Ares-Strategie nach Gebühren, Benchmark vor Gebühren. "
         "Die Differenz ist kein Ergebnis nach Gebühren beider Seiten.")


def _metrics(end: int) -> dict:
    return {
        "cagr_bps": 400, "vol_bps": 1200, "sharpe_x100": 40, "max_drawdown_bps": 1500,
        "best_year_bps": 2000, "best_year_label": 2021, "worst_year_bps": -1500, "worst_year_label": 2022,
        "win_rate_x100": 6000, "positive_years": 2, "negative_years": 1, "total_return_bps": 800,
        "start_value_rappen": 1_000_000_00, "end_value_rappen": end, "years_count": 3,
    }


def _data() -> BacktestData:
    path = lambda end: [(2020, 1_000_000_00), (2021, int(end * 0.9)), (2022, end)]  # noqa: E731
    weights = {"equities": 6000, "bonds": 4000, "real_estate": 0, "alternatives": 0, "liquidity": 0}
    return BacktestData(
        mandate_number="M-1", initial_value_rappen=1_000_000_00,
        soll_weights_bps=weights, benchmark_weights_bps=dict(weights),
        start_year=2020, end_year=2022,
        soll_wealth_path_rappen=path(1_080_000_00), benchmark_wealth_path_rappen=path(1_100_000_00),
        soll_metrics=_metrics(1_080_000_00), benchmark_metrics=_metrics(1_100_000_00),
        strategy_fee_bps=120, fee_basis="fee_agreement", fee_source="mandate_recommendation_run",
        comparison_equivalence={"equivalent": False, "label": LABEL},
    )


def _text(flowable) -> str:
    return str(getattr(flowable, "text", "") or "")


def _is_sentence(flowable) -> bool:
    """Der hervorgehobene Satz (der Pflichthinweis wiederholt den Text grau)."""
    return isinstance(flowable, Paragraph) and f'color="#7f1d1d">{LABEL}' in _text(flowable)


def test_comparison_sentence_sits_in_metrics_block_after_the_table():
    ctx = PDFContext(mandate_name="Test", advisor_name="A", report_date=_dt.date(2026, 6, 8), base_currency="CHF")
    flows = build_backtest_flowables(ctx, _data())

    top_level = [f for f in flows if _is_sentence(f)]
    assert top_level == [], "Vergleichssatz steht ausserhalb des Kennzahlenblocks"

    blocks = [f for f in flows if isinstance(f, KeepTogether)
              and any("Kennzahlen" in _text(c) for c in f._content)]
    assert len(blocks) == 1
    content = blocks[0]._content
    idx = [i for i, c in enumerate(content) if _is_sentence(c)]
    assert len(idx) == 1, "Vergleichssatz fehlt im Kennzahlenblock oder steht doppelt"
    title_idx = next(i for i, c in enumerate(content) if "Kennzahlen" in _text(c))
    assert title_idx < idx[0], "Satz steht vor dem Titel «Kennzahlen»"
    assert idx[0] == len(content) - 1, "Satz ist nicht das letzte Element unter der Tabelle"
