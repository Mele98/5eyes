"""H-294 C294-05: wechselt die Notierungswaehrung innerhalb einer Reihe, wird
nicht mit der letzten Waehrung umetikettiert, sondern typisiert gesperrt."""
from __future__ import annotations

from tests.test_h292_bt01_backtest_fx import _daily, _fx, _mandate, _run, sf  # noqa: F401


def test_usd_then_chf_series_is_blocked_with_switch_reason(sf):
    mid = _mandate(sf)
    _daily(sf, "USD", [("2023-01-02", 100_00), ("2023-01-03", 100_00)])
    _daily(sf, "CHF", [("2023-01-04", 100_00), ("2023-01-05", 100_00)])
    _fx(sf, "USD", [("2023-01-02", 9000), ("2023-01-03", 9000), ("2023-01-04", 9000), ("2023-01-05", 9000)])
    res = _run(sf, mid, resolution="daily")
    assert res["soll"] is None
    assert res["blocked"]["reason_code"] == "BACKTEST_RETURN_CURRENCY_SWITCH"
    msg = res["blocked"]["message"]
    assert "USD ab 2023-01-02" in msg and "CHF ab 2023-01-04" in msg


def test_single_currency_series_still_runs(sf):
    mid = _mandate(sf)
    _daily(sf, "USD", [("2023-01-02", 100_00), ("2023-01-03", 110_00)])
    _fx(sf, "USD", [("2023-01-02", 9000), ("2023-01-03", 9000)])
    res = _run(sf, mid, resolution="daily")
    assert res["resolution_used"] == "daily" and res.get("blocked") is None
