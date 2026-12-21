"""H-294 C294-01: Totalverlust ergibt −100 % CAGR, nicht 0 % (Jahres- und Tagespfad)."""
from __future__ import annotations

from services.backtest_strategy import compute_metrics, compute_metrics_daily


def test_annual_total_loss_is_minus_100_percent():
    m = compute_metrics([(2020, 100_00), (2021, 0)], [-10000], risk_free_bps=0)
    assert m["cagr_bps"] == -10000
    assert m["total_return_bps"] == -10000


def test_daily_total_loss_is_minus_100_percent():
    m = compute_metrics_daily([(2020.0, 100_00), (2020.5, 50_00), (2021.0, 0)], [-5000, -10000],
                              risk_free_bps=0)
    assert m["cagr_bps"] == -10000


def test_positive_controls_unchanged():
    assert compute_metrics([(2020, 100), (2021, 110)], [1000], risk_free_bps=0)["cagr_bps"] == 1000
    assert compute_metrics_daily([(2020.0, 100), (2021.0, 110)], [1000], risk_free_bps=0)["cagr_bps"] == 1000
