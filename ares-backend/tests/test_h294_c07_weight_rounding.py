"""H-294 C294-07: Gewichtsrundung erzeugt keine negativen Gewichte; Null bleibt Null."""
from __future__ import annotations

from services.backtest_strategy import (
    BUCKETS,
    _normalize_benchmark_weights,
    _normalize_sub_asset_weights,
)


def test_1_1_1_3_0_has_no_negative_liquidity():
    w = _normalize_benchmark_weights(dict(zip(BUCKETS, [1, 1, 1, 3, 0])))
    assert sum(w.values()) == 10000
    assert min(w.values()) >= 0
    assert w["liquidity"] == 0
    assert sorted(w[b] for b in BUCKETS[:3]) == [1666, 1667, 1667]
    assert w["alternatives"] == 5000


def test_sub_asset_rounding_keeps_zero_and_sums_to_10000():
    w = _normalize_sub_asset_weights({"A": 1, "B": 1, "C": 1, "D": 0})
    assert sum(w.values()) == 10000 and w["D"] == 0 and min(w.values()) >= 0
    assert sorted(w.values()) == [0, 3333, 3333, 3334]


def test_single_bucket_gets_everything():
    assert _normalize_benchmark_weights({"bonds": 1})["bonds"] == 10000
