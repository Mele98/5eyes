"""H-294 (Zusatz): Drawdown-Basis im Ergebnis («Jahresend-Drawdown» im
Jahresmodus); Tagesreihen mit Luecken werden nicht ungeprueft mit sqrt(252)
annualisiert."""
from __future__ import annotations

from services.backtest_strategy import compute_metrics_daily
from tests.test_h292_bt01_backtest_fx import DE, _annual, _daily, _mandate, _run, sf  # noqa: F401


def _path(days):
    # Labels als Kalendertage seit 2020-01-01 (365.25 Tage = 1 Jahr).
    return [(2020.0 + d / 365.25, 100_00 + i) for i, d in enumerate(days)]


def test_gap_in_daily_axis_suppresses_annualized_vol():
    m = compute_metrics_daily(_path([0, 1, 2, 30, 31]), [10, -10, 50, 20], risk_free_bps=0)
    assert m["annualization"]["status"] == "gaps" and m["annualization"]["max_gap_days"] == 28
    assert m["vol_bps"] is None and m["sharpe_x100"] is None
    assert "Lücken" in m["metric_notes"]["vol_bps"]


def test_regular_trading_days_are_annualized():
    m = compute_metrics_daily(_path([0, 1, 2, 3, 6, 7]), [10, -10, 50, 20, -5], risk_free_bps=0)
    assert m["annualization"]["status"] == "ok"
    assert m["vol_bps"] is not None and m["vol_bps"] > 0


def test_annual_result_names_year_end_drawdown(sf):
    mid = _mandate(sf)
    _annual(sf, 2022, {de: 500 for de in DE}, currency="CHF")
    res = _run(sf, mid)
    assert res["drawdown_basis"]["basis"] == "year_end"
    assert res["drawdown_basis"]["label"] == "Maximaler Verlust (Jahresendwerte)"  # pk69c


def test_daily_result_names_daily_drawdown(sf):
    mid = _mandate(sf)
    _daily(sf, "CHF", [("2023-01-02", 100_00), ("2023-01-03", 101_00)])
    res = _run(sf, mid, resolution="daily")
    assert res["drawdown_basis"]["basis"] == "daily_close"
