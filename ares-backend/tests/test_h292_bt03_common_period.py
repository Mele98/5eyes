"""H-292 BT-03: Strategie und Sub-Asset-Benchmark ueber denselben Zeitraum.

Befund: Der Sub-Asset-Benchmark nutzte die Jahre seiner Sub-Assets, ohne sie
mit dem SOLL-Zeitraum zu schneiden (SOLL 2000-2005 gegen Benchmark
2003-2005); App und PDF verglichen dann CAGR/Drawdown ueber verschiedene
Zeitraeume. Jetzt: beide Pfade auf der Schnittmenge, mit Hinweis.
"""
from __future__ import annotations

from tests.test_h292_bt01_backtest_fx import DE, _annual, _mandate, _run, sf  # noqa: F401


def _seed(sf):
    for y in range(2000, 2006):
        _annual(sf, y, {de: 500 for de in DE}, currency="CHF")
    for y in range(2003, 2006):
        _annual(sf, y, {"Aktien_CH_Large": 800}, currency="CHF", sub=True)


def test_strategy_is_cut_to_common_period_with_benchmark(sf):
    mid = _mandate(sf)
    _seed(sf)
    res = _run(sf, mid, benchmark_sub_weights_bps={"Aktien_CH_Large": 10000},
               benchmark_weights_bps={"equities": 10000})
    meta = res["benchmark_sub_asset_meta"]
    assert (res["start_year"], res["end_year"]) == (2003, 2005)
    assert (meta["start_year"], meta["end_year"]) == (2003, 2005)
    assert res["soll"]["rebalanced"]["metrics"]["years_count"] == 3
    assert res["benchmark"]["rebalanced"]["metrics"]["years_count"] == 3
    assert any("gekürzt" in w for w in res["warnings"])


def test_without_sub_benchmark_full_period_stays(sf):
    mid = _mandate(sf)
    _seed(sf)
    res = _run(sf, mid)
    assert (res["start_year"], res["end_year"]) == (2000, 2005)
    assert not any("gekürzt" in w for w in res["warnings"])


def test_no_common_years_keeps_strategy_and_drops_benchmark(sf):
    mid = _mandate(sf)
    _seed(sf)
    res = _run(sf, mid, start_year=2000, end_year=2002,
               benchmark_sub_weights_bps={"Aktien_CH_Large": 10000})
    assert (res["start_year"], res["end_year"]) == (2000, 2002)
    assert res["benchmark_sub_asset"] is None
    assert any("Sub-Asset-Benchmark konnte nicht" in w for w in res["warnings"])
