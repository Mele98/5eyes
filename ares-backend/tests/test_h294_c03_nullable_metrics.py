"""H-294 C294-03: nicht messbare Kennzahlen sind None mit Grund, nie 0."""
from __future__ import annotations

import re

from services.backtest_strategy import compute_metrics, compute_metrics_daily


def test_one_observation_has_no_volatility():
    m = compute_metrics([(2020, 100), (2021, 110)], [1000], risk_free_bps=0)
    assert m["vol_bps"] is None and m["sharpe_x100"] is None
    assert "zwei" in m["metric_notes"]["vol_bps"]
    assert m["cagr_bps"] == 1000  # messbar bleibt messbar


def test_empty_input_is_not_measurable():
    # [INT] K-25a: kein Default-Satz -> der fruehere Default 80 explizit.
    for m in (compute_metrics([], [], risk_free_bps=80), compute_metrics_daily([], [], risk_free_bps=80)):
        assert m["total_return_bps"] is None and m["cagr_bps"] is None and m["vol_bps"] is None
        assert m["metric_notes"]["all"]


def test_daily_one_observation_and_no_start_value():
    m = compute_metrics_daily([(2020.0, 100), (2020.01, 101)], [100], risk_free_bps=0)
    assert m["vol_bps"] is None
    m0 = compute_metrics([(2020, 0), (2021, 10)], [1000], risk_free_bps=0)
    assert m0["cagr_bps"] is None and m0["total_return_bps"] is None
    assert "Startwert" in m0["metric_notes"]["cagr_bps"]


def test_measurable_zero_volatility_stays_zero():
    # Drei gleiche Renditen: Volatilitaet ist gemessen 0 (nicht «nicht messbar»).
    m = compute_metrics([(2019, 100), (2020, 108), (2021, 117), (2022, 126)], [800, 800, 800], risk_free_bps=80)
    assert m["vol_bps"] == 0


def test_pdf_shows_dash_not_zero_for_unmeasurable_total_return():
    from services.pdf.components.backtest_metrics import make_backtest_metrics_table

    table = make_backtest_metrics_table(compute_metrics([], [], risk_free_bps=80))
    texts = [getattr(c, "text", "") for row in table._cellvalues for c in row]
    row = next(i for i, t in enumerate(texts) if "Gesamtrendite" in t)
    # Platzhalter «—» bzw. «nicht messbar» (Darstellung #1102), nie «0».
    assert re.sub(r"<[^>]+>", "", texts[row + 1]).strip() in ("—", "nicht messbar")
