"""H-292 BT-02 (D2): Kosten im Tagesmodus wie im Jahresmodus.

Befund: ``resolution=daily`` ignorierte strategy_fee_bps/benchmark_fee_bps
(Netto == Brutto, keine Kostenfelder), die App beschriftete trotzdem «Netto».
Jetzt: dieselben Jahreskosten zeitanteilig abgegrenzt (volles Jahr = (1-f)
wie im Jahresmodus), Kostenfelder, Brutto-Block und Kostenbasis im Ergebnis.
"""
from __future__ import annotations

from datetime import date

from services.backtest_strategy import BUCKETS, compound_daily_path, compound_wealth_path
from tests.test_h292_bt01_backtest_fx import _daily, _mandate, _run, sf  # noqa: F401

W = {"equities": 6000, "bonds": 4000, "real_estate": 0, "alternatives": 0, "liquidity": 0}


def test_full_year_daily_fee_equals_annual_fee():
    flat = {b: 0 for b in BUCKETS}
    series = [(date(2021, 6, 30), flat), (date(2021, 12, 31), flat)]
    daily = compound_daily_path(100_000_00, W, date(2020, 12, 31), series, rebalance=True,
                                fee_bps_per_year=200)
    annual = compound_wealth_path(100_000_00, W, [(2021, flat)], rebalance=True, fee_bps_per_year=200)
    assert abs(daily["wealth_path_rappen"][-1][1] - annual["wealth_path_rappen"][-1][1]) <= 1
    assert daily["fee_bps_per_year"] == 200


def test_daily_backtest_applies_fees_and_reports_them(sf):
    mid = _mandate(sf)
    _daily(sf, "CHF", [("2023-01-02", 100_00), ("2023-06-30", 110_00), ("2023-12-29", 120_00)])
    gross = _run(sf, mid, resolution="daily")
    net = _run(sf, mid, resolution="daily", strategy_fee_bps=200,
               benchmark_weights_bps={"equities": 10000}, benchmark_fee_bps=100)
    g_end = gross["soll"]["rebalanced"]["metrics"]["end_value_rappen"]
    n_end = net["soll"]["rebalanced"]["metrics"]["end_value_rappen"]
    assert n_end < g_end
    assert net["strategy_fee_bps"] == 200 and net["benchmark_fee_bps"] == 100
    assert net["soll"]["gross"]["rebalanced"]["metrics"]["end_value_rappen"] == g_end
    assert "gross" in net["benchmark"]
    assert net["cost_basis"] == {"strategy": "net", "benchmark": "net"}
    assert net["cost_source"] == "eingabe"
    assert gross["cost_basis"] == {"strategy": "gross", "benchmark": "gross"}
    assert gross["cost_source"] is None
