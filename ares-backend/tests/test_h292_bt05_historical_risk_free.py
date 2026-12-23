"""H-292 BT-05 (D9): Sharpe im historischen Backtest mit der historischen
Liquiditaetsrendite derselben Periode, Mittel der Ueberrenditen.

Befund: Der risikofreie Satz war die HEUTIGE Liquiditaetsrendite der
wirksamen Kapitalmarktannahmen (Look-ahead, Periodenmix); im Zaehler stand
die CAGR statt der mittleren Ueberrendite.
"""
from __future__ import annotations

import math
import uuid

from models.allocation import CapitalMarketAssumption
from services.backtest_strategy import compute_metrics
from tests.test_h292_bt01_backtest_fx import _annual, _mandate, _now, _run, sf  # noqa: F401

EQ = [1500, -500, 2000, 300, 800]
LIQ = [100, 50, 0, 200, 150]


def _seed(sf):
    for i, (eq, liq) in enumerate(zip(EQ, LIQ)):
        _annual(sf, 2015 + i, {"Aktien": eq, "Obligationen": 200, "Immobilien": 300,
                               "Alternative": 100, "Liquiditaet": liq}, currency="CHF")
    with sf() as s:
        t = _now()
        s.add(CapitalMarketAssumption(id=str(uuid.uuid4()), valid_from=t, is_current=1,
                                      liquidity_return_bps=300, created_by="t",
                                      created_at=t, updated_at=t))
        s.commit()


def _expected_sharpe_x100(returns, rf):
    ex = [r - f for r, f in zip(returns, rf)]
    mean = sum(ex) / len(ex)
    sd = math.sqrt(sum((e - mean) ** 2 for e in ex) / (len(ex) - 1))
    return int(round(mean / sd * 100))


def test_sharpe_uses_same_year_liquidity_not_today_cma(sf):
    mid = _mandate(sf)  # 100 % Aktien
    _seed(sf)
    res = _run(sf, mid)
    assert res["risk_free_bps"] == round(sum(LIQ) / len(LIQ))  # 100, nicht CMA 300
    assert res["risk_free_basis"] == "historical_liquidity_same_period"
    m = res["soll"]["rebalanced"]["metrics"]
    assert m["sharpe_x100"] == _expected_sharpe_x100(EQ, LIQ)


def test_pure_liquidity_portfolio_has_no_sharpe(sf):
    mid = _mandate(sf, weights={"equities": 0, "bonds": 0, "real_estate": 0,
                                "alternatives": 0, "liquidity": 10000})
    _seed(sf)
    res = _run(sf, mid)
    assert res["soll"]["rebalanced"]["metrics"]["sharpe_x100"] is None  # Ueberrendite 0, Streuung 0


def test_compute_metrics_with_period_risk_free_series():
    path = [(2014, 100_00), (2015, 115_00), (2016, 109_25)]
    m = compute_metrics(path, [1500, -500], risk_free_bps=[100, 50])
    assert m["sharpe_x100"] == _expected_sharpe_x100([1500, -500], [100, 50])
    assert compute_metrics(path[:2], [1500], risk_free_bps=[100])["sharpe_x100"] is None
