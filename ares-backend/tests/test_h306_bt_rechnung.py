"""H-306 (Audit «bt»): Backtest-Rechnung exakt.

Je Befund ein Abschnitt; die Proben spiegeln die roten Proben des Audits
(docs/audits/reproducers/h306_bt/test_h306_bt_edges.py) auf der Dienstebene.
Jede Probe arbeitet auf einer frischen SQLite-Datei in tmp_path (nie Live-DB).
"""
from __future__ import annotations

import uuid
from datetime import date, timedelta

from models.snapshots import AssetClassPriceHistory
from tests.test_h292_bt01_backtest_fx import DE, _annual, _fx, _mandate, _now, _run, sf  # noqa: F401

LIQ_ONLY = {"equities": 0, "bonds": 0, "real_estate": 0, "alternatives": 0, "liquidity": 10000}
BALANCED = {"equities": 4500, "bonds": 3500, "real_estate": 1000, "alternatives": 500, "liquidity": 500}


def _bdays(start: date, end: date) -> list[date]:
    d, out = start, []
    while d <= end:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def _daily_prices(SF, closes_by_day, *, currency="CHF"):
    t = _now()
    with SF() as s:
        for d, close in closes_by_day:
            for de in DE:
                s.add(AssetClassPriceHistory(id=str(uuid.uuid4()), asset_class=de, price_date=d.isoformat(),
                                             close_rappen=close, currency=currency, source="t",
                                             created_at=t, updated_at=t))
        s.commit()


def _one_percent_series(start=date(2014, 12, 31), end=date(2024, 12, 31)):
    days = _bdays(start, end)
    p, out = 100_000.0, []
    for i, d in enumerate(days):
        if i:
            p *= 1.01 ** ((d - days[i - 1]).days / 365.0)
        out.append((d, int(round(p * 100))))
    return out


# ---------------------------------------------------------------------------
# AUD-BT-01: Tagesrenditen nicht auf ganze bps runden
# ---------------------------------------------------------------------------
def test_bt01_daily_low_vol_series_keeps_its_return(sf):
    """1 % p.a. sind ~0.4 bp je Tag; frueher auf 0 bp gerundet -> CAGR 52 statt 100 bp."""
    _daily_prices(sf, _one_percent_series())
    mid = _mandate(sf, weights=LIQ_ONLY)
    res = _run(sf, mid, start_year=2014, end_year=2024, resolution="daily")
    m = res["soll"]["rebalanced"]["metrics"]
    assert res["resolution_used"] == "daily"
    assert abs(m["cagr_bps"] - 100) <= 1, m["cagr_bps"]
    # Ø risikofrei = Mittel der Tagesrenditen x 252 (Konvention wie Volatilitaet);
    # frueher 0.50 %, weil fast jede Tagesrendite auf 0 bp gerundet wurde.
    closes = [c for _d, c in _one_percent_series()]
    steps = [(b / a - 1) * 1e4 for a, b in zip(closes, closes[1:])]
    assert abs(res["risk_free_bps"] - sum(steps) / len(steps) * 252) <= 0.5, res["risk_free_bps"]
    assert res["risk_free_bps"] > 90
    # Gesamtrendite = 1.01^(Kalendertage/365) - 1, exakt aus den Kursen.
    days = (date(2024, 12, 31) - date(2014, 12, 31)).days
    assert abs(m["total_return_bps"] - (1.01 ** (days / 365.0) - 1) * 1e4) <= 1


def test_bt01_daily_series_values_are_not_whole_bps(sf):
    from services.backtest_data import load_daily_returns_series

    _daily_prices(sf, _one_percent_series(date(2023, 12, 29), date(2024, 1, 10)))
    with sf() as s:
        _anchor, series, _meta = load_daily_returns_series(s)
    liq = [r["liquidity"] for _d, r in series]
    assert all(0.0 < v < 1.0 for v in liq[1:]), liq  # ~0.27..0.82 bp, nie 0 oder 1


def test_bt01_converted_annual_returns_keep_sub_bp_precision(sf):
    """Umgerechnete Jahresrenditen: 1.05 * 0.9123/0.9 - 1 = 643.5 bp, nicht 644."""
    from services.backtest_data import convert_annual_returns, load_annual_return_rows

    _annual(sf, 2022, {de: 500 for de in DE}, currency="USD")
    _fx(sf, "USD", [("2021-12-31", 9000), ("2022-12-30", 9123)])
    with sf() as s:
        matrix = load_annual_return_rows(s, production_mode=False)
        years, _meta = convert_annual_returns(s, matrix, [2022], ["equities"], "CHF")
    assert abs(years[0][1]["equities"] - (1.05 * 9123 / 9000 - 1) * 1e4) < 1e-5


def test_bt01_metrics_use_exact_path_not_rounded_rappen():
    """Indexbasis 100.00 (10'000 Rappen): die Kennzahl rechnet auf dem exakten Pfad."""
    from services.backtest_strategy import compound_wealth_path, compute_metrics

    years = [(2015 + i, {b: 0.3 for b in ("equities", "bonds", "real_estate", "alternatives", "liquidity")})
             for i in range(10)]
    path = compound_wealth_path(100_00, LIQ_ONLY, years, rebalance=True)
    exact = compute_metrics(path["wealth_path_exact"], path["period_returns_exact_bps"], risk_free_bps=None)
    # Rappenpfad: 10'000 -> 10'000.3 -> gerundet 10'000 (0 bp); exakt 3 bp.
    assert exact["total_return_bps"] == round((1.00003 ** 10 - 1) * 1e4) == 3
    assert path["period_returns_exact_bps"] == [0.3] * 10
