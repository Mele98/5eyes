"""H-294 C294-02: Sharpe = Mittel / Streuung DERSELBEN periodischen Ueberrenditen,
auch mit konstantem Satz; Definitionsversion im Ergebnis."""
from __future__ import annotations

import math

from services.backtest_strategy import compute_metrics, compute_metrics_daily
from tests.test_h292_bt01_backtest_fx import DE, _annual, _mandate, _run, sf  # noqa: F401


def test_plus50_minus50_with_zero_rate_is_zero():
    # Mittlere Ueberrendite 0 -> Sharpe 0 (vorher -0.19 aus CAGR/Vol).
    m = compute_metrics([(0, 100), (1, 150), (2, 75)], [5000, -5000], risk_free_bps=0)
    assert m["sharpe_x100"] == 0


def test_constant_rate_uses_mean_excess_over_sd():
    rets = [2800, -1200, 2800, -1200]
    m = compute_metrics([(2019 + i, 100) for i in range(5)], rets, risk_free_bps=80)
    excess = [r - 80 for r in rets]
    mean = sum(excess) / 4
    sd = math.sqrt(sum((e - mean) ** 2 for e in excess) / 3)
    assert m["sharpe_x100"] == int(round(mean / sd * 100))


def test_daily_constant_rate_uses_same_definition():
    rets = [100, -50, 80, -20]
    path = [(2020.0 + i / 252, 100_00) for i in range(5)]
    m = compute_metrics_daily(path, rets, risk_free_bps=0)
    mean = sum(rets) / 4
    sd = math.sqrt(sum((r - mean) ** 2 for r in rets) / 3)
    assert m["sharpe_x100"] == int(round(mean / sd * math.sqrt(252) * 100))


def test_definition_version_is_stored(sf):
    mid = _mandate(sf)
    for y in range(2015, 2021):
        _annual(sf, y, {de: (800 if y % 2 else -300) for de in DE}, currency="CHF")
    res = _run(sf, mid)
    assert res["sharpe_definition_version"] == "mean_excess_over_sd_v2"
