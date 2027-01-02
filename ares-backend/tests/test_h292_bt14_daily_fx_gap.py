"""H-292 BT-14: FX-Luecken im Tagesmodus sind fail-closed.

Befund: Fehlte der Kurs vor Beginn der FX-Reihe, rechnete der Code still mit
Verhaeltnis 1; fehlte eine Waehrung ganz, rechnete er sie «näherungsweise als
CHF» und warnte nur. Jetzt: typisierte Ablehnung BACKTEST_FX_RATE_MISSING ohne
Pfade/Kennzahlen; ein Kurs wird hoechstens FX_DAILY_MAX_STALENESS_DAYS
vorgetragen (Wochenende/Feiertage), nie laenger.
"""
from __future__ import annotations

from core.reason_codes import ReasonCode
from tests.test_h292_bt01_backtest_fx import _daily, _fx, _mandate, _run, sf  # noqa: F401

PTS = [("2023-01-02", 100_00), ("2023-01-03", 100_00), ("2023-01-04", 101_00)]


def test_fx_missing_before_series_start_blocks(sf):
    mid = _mandate(sf)
    _daily(sf, "USD", PTS)
    _fx(sf, "USD", [("2023-01-03", 9000), ("2023-01-04", 9000)])  # 02.01. fehlt
    res = _run(sf, mid, resolution="daily")
    assert res["soll"] is None
    assert res["blocked"]["reason_code"] == ReasonCode.BACKTEST_FX_RATE_MISSING
    assert "2023-01-02" in res["blocked"]["message"]


def test_currency_without_any_fx_series_blocks_instead_of_chf_approximation(sf):
    mid = _mandate(sf)
    _daily(sf, "USD", PTS)
    res = _run(sf, mid, resolution="daily")
    assert res["soll"] is None
    assert res["blocked"]["reason_code"] == ReasonCode.BACKTEST_FX_RATE_MISSING
    assert not any("als CHF" in w for w in res["warnings"])


def test_stale_fx_beyond_limit_blocks(sf):
    mid = _mandate(sf)
    _daily(sf, "USD", [("2023-01-02", 100_00), ("2023-02-01", 100_00)])
    _fx(sf, "USD", [("2023-01-02", 9000)])  # 30 Tage alt am 01.02.
    res = _run(sf, mid, resolution="daily")
    assert res["blocked"]["reason_code"] == ReasonCode.BACKTEST_FX_RATE_MISSING
    from services.backtest_data import FX_DAILY_MAX_STALENESS_DAYS

    assert FX_DAILY_MAX_STALENESS_DAYS < 30


def test_short_gap_is_carried_forward(sf):
    mid = _mandate(sf)
    _daily(sf, "USD", PTS)
    _fx(sf, "USD", [("2023-01-02", 9000), ("2023-01-04", 9000)])  # 03.01. fehlt, 1 Tag
    res = _run(sf, mid, resolution="daily")
    assert res.get("blocked") is None
    assert res["soll"]["rebalanced"]["annual_returns_bps"] == [0, 100]
