"""H-292 BT-20: geschlossene Eingabedomaene (Aufloesung, Benchmark-Gewichte).

Befund: Eine unbekannte Aufloesung (Tippfehler «dialy») lief still als
Jahres-Backtest; Benchmark-Gewichte 120 % / -20 % wurden still zu 100 % / 0 %;
ungueltige Sub-Asset-Eintraege wurden im Router uebersprungen. Jetzt: typisierte
Ablehnung mit HTTP 422.
"""
from __future__ import annotations

import pytest

from core.reason_codes import DomainError, ReasonCode
from tests.test_h292_bt01_backtest_fx import DE, _annual, _mandate, _run, sf  # noqa: F401


@pytest.fixture()
def mid(sf):
    m = _mandate(sf)
    _annual(sf, 2020, {de: 300 for de in DE}, currency="CHF")
    return m


def _expect(sf, mid, code, **kw):
    with pytest.raises(DomainError) as exc:
        _run(sf, mid, **kw)
    assert exc.value.reason_code == code
    assert exc.value.http_status == 422
    return exc.value


def test_unknown_resolution_is_rejected(sf, mid):
    err = _expect(sf, mid, ReasonCode.BACKTEST_RESOLUTION_INVALID, resolution="dialy")
    assert "Auflösung" in err.message


@pytest.mark.parametrize("weights", [
    {"equities": 12000, "bonds": -2000},
    {"equities": 6000, "bonds": 3999},
    {"equities": 5000, "gold": 5000},
    {"equities": 0},
])
def test_benchmark_weights_outside_domain_are_rejected(sf, mid, weights):
    _expect(sf, mid, ReasonCode.BACKTEST_BENCHMARK_WEIGHTS_INVALID, benchmark_weights_bps=weights)


def test_sub_asset_weights_outside_domain_are_rejected(sf, mid):
    _expect(sf, mid, ReasonCode.BACKTEST_BENCHMARK_WEIGHTS_INVALID,
            benchmark_sub_weights_bps={"Aktien_CH_Large": 12000, "Aktien_US_Large": -2000})
    _expect(sf, mid, ReasonCode.BACKTEST_BENCHMARK_WEIGHTS_INVALID,
            benchmark_sub_weights_bps={"Unbekannt_XY": 10000})


def test_valid_inputs_pass_unchanged(sf, mid):
    res = _run(sf, mid, resolution="ANNUAL", benchmark_weights_bps={"equities": 6000, "bonds": 4000})
    assert res["resolution_used"] == "annual"
    assert res["benchmark"]["weights_bps"]["equities"] == 6000


@pytest.mark.parametrize("raw", ["Aktien_CH_Large", "Aktien_CH_Large:abc", ":5000", "A:1,A:2"])
def test_router_rejects_malformed_sub_asset_query(raw):
    from routers.allocation import _parse_sub_asset_benchmark_query

    with pytest.raises(DomainError) as exc:
        _parse_sub_asset_benchmark_query(raw)
    assert exc.value.reason_code == ReasonCode.BACKTEST_BENCHMARK_WEIGHTS_INVALID
    assert exc.value.http_status == 422
