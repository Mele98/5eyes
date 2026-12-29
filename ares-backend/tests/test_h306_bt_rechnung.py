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
                                             close_rappen=close, currency=currency, source="backfill:SYN",
                                             raw_close_rappen=close, provider="test", symbol="SYN", return_basis="TR", adjustment_as_of="2026-12-26T00:00:00",  # H-328: belegte Gesamtrendite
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
    # Anker 31.12.2014, erstes Renditejahr 2015 (AUD-BT-09; 2014 waere vor Datenbeginn, Rest 2)
    res = _run(sf, mid, start_year=2015, end_year=2024, resolution="daily")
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


# ---------------------------------------------------------------------------
# AUD-BT-02: Luecken in den Jahresrenditen nie still verketten
# ---------------------------------------------------------------------------
def _years_with_gap(SF, gap=(2011, 2012), years=range(2005, 2025)):
    for y in years:
        bps = {de: 500 for de in DE}
        if y in gap:
            bps.pop("Liquiditaet")  # Jahr unvollstaendig -> fehlt in der Matrix
        _annual(SF, y, bps, currency="CHF")


def test_bt02_chosen_period_with_gap_is_rejected_typed(sf):
    from core.reason_codes import ReasonCode

    _years_with_gap(sf)
    res = _run(sf, _mandate(sf, weights=BALANCED), start_year=2005, end_year=2024)
    assert res["soll"] is None
    assert res["blocked"]["reason_code"] == ReasonCode.BACKTEST_DATA_GAP
    assert res["blocked"]["missing_years"] == [2011, 2012]
    assert "Lücke" in res["blocked"]["message"]


def test_bt02_default_period_is_limited_to_latest_gapless_block_with_warning(sf):
    _years_with_gap(sf)
    res = _run(sf, _mandate(sf, weights=BALANCED))
    years = [y for y, _v in res["soll"]["rebalanced"]["wealth_path_rappen"]]
    assert years == list(range(2012, 2025))  # Start = Ende 2012, Renditen 2013-2024
    assert (res["start_year"], res["end_year"]) == (2013, 2024)
    assert res["data_gap"]["missing_years"] == [2011, 2012]
    assert any("Lücke" in w and "2013–2024" in w for w in res["warnings"])
    assert res["period"]["full_calendar_years"] == 12


def test_bt02_gapless_period_has_no_gap_status(sf):
    _years_with_gap(sf, gap=())
    res = _run(sf, _mandate(sf, weights=BALANCED), start_year=2005, end_year=2024)
    assert res["data_gap"] is None and res.get("blocked") is None
    assert res["period"]["full_calendar_years"] == 20


def test_bt02_sub_asset_benchmark_gap_is_not_chained(sf):
    from core.reason_codes import ReasonCode

    _years_with_gap(sf, gap=())
    for y in range(2005, 2025):
        if y != 2015:
            _annual(sf, y, {"Aktien_CH_Large": 700}, currency="CHF", sub=True)
    res = _run(sf, _mandate(sf, weights=BALANCED), start_year=2005, end_year=2024,
               benchmark_sub_weights_bps={"Aktien_CH_Large": 10000})
    assert res["benchmark_sub_asset"] is None
    assert res["benchmark_sub_asset_status"]["reason_code"] == ReasonCode.BACKTEST_DATA_GAP
    assert res["benchmark_sub_asset_status"]["missing_years"] == [2015]
    assert res["period"]["full_calendar_years"] == 20  # Strategie unveraendert lueckenlos


# ---------------------------------------------------------------------------
# AUD-BT-05: risikofreier Satz nur in der Referenzwaehrung
# ---------------------------------------------------------------------------
def _ten_years(SF, *, liq_currency, other_currency="CHF"):
    for i, y in enumerate(range(2015, 2025)):
        _annual(SF, y, {de: 400 + 37 * i * (1 if i % 2 else -1) for de in DE[:4]}, currency=other_currency)
        _annual(SF, y, {"Liquiditaet": 50 + 5 * i}, currency=liq_currency)


def _fx_eur_ye(SF):
    _fx(SF, "EUR", [(f"{y}-12-31", 10000 + (y - 2014) * 137 * (1 if y % 2 else -1)) for y in range(2014, 2025)])


def test_bt05_eur_mandate_with_chf_liquidity_has_no_sharpe_typed(sf):
    from core.reason_codes import ReasonCode

    _ten_years(sf, liq_currency="CHF", other_currency="EUR")
    _fx_eur_ye(sf)
    res = _run(sf, _mandate(sf, base_currency="EUR", weights=BALANCED), start_year=2015, end_year=2024)
    assert res.get("blocked") is None
    m = res["soll"]["rebalanced"]["metrics"]
    assert res["risk_free_bps"] is None and m["sharpe_x100"] is None
    assert res["risk_free_status"]["reason_code"] == ReasonCode.BACKTEST_RISK_FREE_CURRENCY_MISMATCH
    assert res["risk_free_status"]["series_currencies"] == ["CHF"]
    assert res["risk_free_basis"] is None and "Währungsrisiko" in res["risk_free_missing_reason"]
    assert m["metric_notes"]["sharpe_x100"] == res["risk_free_missing_reason"]
    assert any("Kein risikofreier Satz in EUR" in w for w in res["warnings"])
    assert m["cagr_bps"] is not None and m["vol_bps"] is not None  # uebrige Kennzahlen bleiben


def test_bt05_chf_mandate_with_usd_liquidity_proxy_is_blocked(sf):
    """D1-8 (H-328 P1-1): Liquiditaet eines CHF-Mandats nur aus SARON (CHF);
    eine USD-Geldmarktreihe wird nicht umgerechnet verwendet -> gesperrt
    (vorher: gerechnet, nur Sharpe ohne Wert)."""
    from core.reason_codes import ReasonCode

    _ten_years(sf, liq_currency="USD")
    _fx(sf, "USD", [(f"{y}-12-31", 9000 + (y - 2014) * 50) for y in range(2014, 2025)])
    res = _run(sf, _mandate(sf, weights=BALANCED), start_year=2015, end_year=2024)
    assert res["blocked"]["reason_code"] == ReasonCode.BACKTEST_REFERENCE_SERIES_MISSING.value
    assert res["soll"] is None


def test_bt05_eur_mandate_with_eur_liquidity_keeps_historical_rate(sf):
    _ten_years(sf, liq_currency="EUR", other_currency="CHF")
    _fx_eur_ye(sf)
    res = _run(sf, _mandate(sf, base_currency="EUR", weights=BALANCED), start_year=2015, end_year=2024)
    assert res["risk_free_status"] is None
    assert res["risk_free_basis"] == "historical_liquidity_same_period"
    assert res["risk_free_bps"] == round(sum(50 + 5 * i for i in range(10)) / 10)  # ohne FX
    assert res["soll"]["rebalanced"]["metrics"]["sharpe_x100"] is not None


def test_bt05_daily_eur_mandate_with_chf_liquidity_has_no_sharpe(sf):
    days = _bdays(date(2014, 12, 31), date(2021, 1, 8))
    t = _now()
    with sf() as s:
        for i, d in enumerate(days):
            for de in DE:
                s.add(AssetClassPriceHistory(id=str(uuid.uuid4()), asset_class=de, price_date=d.isoformat(),
                                             close_rappen=10_000_000 + i * (300 if de != "Liquiditaet" else 5)
                                             + (2000 if i % 3 == 0 else 0),
                                             currency="EUR" if de != "Liquiditaet" else "CHF", source="backfill:SYN",
                                             provider="test", symbol="SYN", return_basis="TR", adjustment_as_of="2026-12-26T00:00:00",  # H-328: belegte Gesamtrendite
                                             created_at=t, updated_at=t))
        s.commit()
    _fx(sf, "EUR", [(d.isoformat(), 10000 + (i % 7) * 3) for i, d in enumerate(days)])
    res = _run(sf, _mandate(sf, base_currency="EUR", weights=BALANCED), resolution="daily")
    assert res["resolution_used"] == "daily" and res.get("blocked") is None
    assert res["risk_free_bps"] is None
    assert res["soll"]["rebalanced"]["metrics"]["sharpe_x100"] is None
    assert res["risk_free_status"]["series_currencies"] == ["CHF"]


# ---------------------------------------------------------------------------
# AUD-BT-04: Sub-Asset-Benchmark im Tagesmodus nicht still verwerfen
# ---------------------------------------------------------------------------
def test_bt04_daily_sub_asset_benchmark_is_reported_unavailable(sf):
    from core.reason_codes import ReasonCode

    days = _bdays(date(2014, 12, 31), date(2021, 12, 31))
    _daily_prices(sf, [(d, 10_000_000 + i * 100) for i, d in enumerate(days)])
    # erstes Renditejahr nach dem Anker 31.12.2014 (H-306 Rest 2)
    res = _run(sf, _mandate(sf, weights=BALANCED), start_year=2015, end_year=2021, resolution="daily",
               benchmark_sub_weights_bps={"Aktien_CH_Large": 10000})
    assert res["resolution_used"] == "daily"
    assert res["benchmark_sub_asset"] is None
    status = res["benchmark_sub_asset_status"]
    assert status["reason_code"] == ReasonCode.BACKTEST_SUB_ASSET_DAILY_UNAVAILABLE
    assert status["requested_sub_asset_keys"] == ["Aktien_CH_Large"]
    assert status["message"] in res["warnings"]
    assert res["soll"]["rebalanced"]["metrics"]["cagr_bps"] is not None  # Strategie bleibt


def test_bt04_daily_without_sub_asset_benchmark_has_no_status(sf):
    days = _bdays(date(2014, 12, 31), date(2021, 12, 31))
    _daily_prices(sf, [(d, 10_000_000 + i * 100) for i, d in enumerate(days)])
    res = _run(sf, _mandate(sf, weights=BALANCED), resolution="daily")
    assert res["benchmark_sub_asset_status"] is None


# ---------------------------------------------------------------------------
# AUD-BT-09: eine Periodendefinition fuer Tages- und Jahresmodus
# ---------------------------------------------------------------------------
def test_bt09_daily_period_starts_with_first_return_year_like_annual(sf):
    days = _bdays(date(2014, 12, 31), date(2024, 12, 31))
    _daily_prices(sf, [(d, 10_000_000 + i * 1000) for i, d in enumerate(days)])
    for y in range(2015, 2025):
        _annual(sf, y, {de: 500 for de in DE}, currency="CHF")
    mid = _mandate(sf, weights=BALANCED)
    daily = _run(sf, mid, resolution="daily")
    annual = _run(sf, mid, start_year=2015, end_year=2024)
    assert (daily["start_year"], daily["end_year"]) == (annual["start_year"], annual["end_year"]) == (2015, 2024)
    assert daily["period"]["start_year"] == 2015 and daily["period"]["available_start_year"] == 2015
    assert daily["period"]["full_calendar_years"] == annual["period"]["full_calendar_years"] == 10
    # Der Pfad beginnt weiterhin am Ankertag (Basis 31.12.2014).
    assert int(daily["soll"]["rebalanced"]["wealth_path_rappen"][0][0]) == 2014


# ---------------------------------------------------------------------------
# AUD-BT-06: FX-Genauigkeit -- grobe Kurse nie still verwenden
# ---------------------------------------------------------------------------
JPY_TRUE = {2014: 0.008300, 2015: 0.008310, 2016: 0.008710, 2017: 0.008650, 2018: 0.008940,
            2019: 0.008910, 2020: 0.008570, 2021: 0.007920, 2022: 0.007050, 2023: 0.005960, 2024: 0.005750}
ALL_EQ = {"equities": 10000, "bonds": 0, "real_estate": 0, "alternatives": 0, "liquidity": 0}


def test_bt06_low_value_currency_with_coarse_rates_is_rejected_typed(sf):
    from core.reason_codes import ReasonCode

    for y in range(2015, 2025):
        _annual(sf, y, {"Aktien": 0}, currency="JPY")
        _annual(sf, y, {de: 0 for de in DE[1:]}, currency="CHF")
    _fx(sf, "JPY", [(f"{y}-12-30", int(round(r * 10000))) for y, r in JPY_TRUE.items()])
    res = _run(sf, _mandate(sf, weights=ALL_EQ), start_year=2015, end_year=2024)
    assert res["soll"] is None
    assert res["blocked"]["reason_code"] == ReasonCode.BACKTEST_FX_PRECISION_INSUFFICIENT
    assert res["blocked"]["currency"] == "JPY"


def test_bt06_daily_low_value_currency_is_rejected_typed(sf):
    from core.reason_codes import ReasonCode

    days = _bdays(date(2023, 1, 2), date(2023, 1, 10))
    _daily_prices(sf, [(d, 10_000_000) for d in days], currency="JPY")
    _fx(sf, "JPY", [(d.isoformat(), 62) for d in days])
    res = _run(sf, _mandate(sf, weights=ALL_EQ), resolution="daily")
    assert res["blocked"]["reason_code"] == ReasonCode.BACKTEST_FX_PRECISION_INSUFFICIENT


def test_bt06_usd_at_market_precision_converts_exactly(sf):
    """Kurse ab 0.5 CHF: 4 Dezimalen sind Marktpraezision; Umrechnung ohne bp-Rundung."""
    for y in range(2015, 2025):
        _annual(sf, y, {"Aktien": 0}, currency="USD")
        _annual(sf, y, {de: 0 for de in DE[1:]}, currency="CHF")
    rates = {y: 9000 + 37 * (y - 2014) * (1 if y % 2 else -1) for y in range(2014, 2025)}
    _fx(sf, "USD", [(f"{y}-12-30", r) for y, r in rates.items()])
    res = _run(sf, _mandate(sf, weights=ALL_EQ), start_year=2015, end_year=2024)
    m = res["soll"]["rebalanced"]["metrics"]
    total = rates[2024] / rates[2014] - 1
    assert abs(m["total_return_bps"] - total * 1e4) <= 0.5
    assert abs(m["end_value_rappen"] - 100_000_00 * (1 + total)) <= 0.5  # rappengenau


# ---------------------------------------------------------------------------
# AUD-BT-07: doppelte FX-Quellen -- feste Prioritaet, Widersprueche ausweisen
# ---------------------------------------------------------------------------
def _fx_sources(SF, currency, points_by_source, order):
    t = _now()
    from models.snapshots import AssetClassFxHistory

    with SF() as s:
        for src in order:
            for ds, rate in points_by_source[src]:
                s.add(AssetClassFxHistory(id=str(uuid.uuid4()), currency=currency, price_date=ds,
                                          rate_to_chf_x10000=rate, source=src, created_at=t, updated_at=t))
        s.commit()


def _usd_equity_years(SF):
    for y in range(2015, 2025):
        _annual(SF, y, {"Aktien": 500}, currency="USD")
        _annual(SF, y, {de: 100 for de in DE[1:]}, currency="CHF")


def test_bt07_insertion_order_does_not_decide(tmp_path):
    from tests.test_h292_bt01_backtest_fx import Base, create_engine, sessionmaker

    pts = {src: [(f"{y}-12-30", base + (y - 2014) * 10) for y in range(2014, 2025)]
           for src, base in (("src_a", 9000), ("src_b", 9500))}
    out = []
    for order in (("src_a", "src_b"), ("src_b", "src_a")):
        engine = create_engine(f"sqlite:///{tmp_path / ('o' + order[0] + '.db')}")
        Base.metadata.create_all(bind=engine)
        SF = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
        _usd_equity_years(SF)
        _fx_sources(SF, "USD", pts, order)
        res = _run(SF, _mandate(SF, weights=ALL_EQ), start_year=2015, end_year=2024)
        engine.dispose()
        out.append(res)
    assert out[0]["soll"]["rebalanced"]["annual_returns_bps"] == out[1]["soll"]["rebalanced"]["annual_returns_bps"]
    conflicts = out[0]["fx_source_conflicts"]
    assert len(conflicts) == 11 and conflicts[0]["chosen_source"] == "src_a"  # alphabetisch erste
    # H-337 A1: Kunde sieht den neutralen Satz, die Beratung die Quellen.
    assert any("Wechselkurse aus mehreren Abrufen" in w and "src_a" not in w for w in out[0]["warnings"])
    assert any("Widersprüchliche Wechselkurse" in n and "src_a" in n for n in out[0]["advisor_notes"])


def test_bt07_backfill_beats_daily_and_equal_duplicates_are_no_conflict(sf):
    from services.backtest_data import _load_fx_to_chf

    _fx_sources(sf, "USD", {
        "daily:USDCHF=X": [("2023-01-02", 9100), ("2023-01-03", 9200)],
        "backfill:USDCHF=X": [("2023-01-02", 9150), ("2023-01-03", 9200)],
        "manual": [("2023-01-02", 9000)],
    }, ("daily:USDCHF=X", "manual", "backfill:USDCHF=X"))
    with sf() as s:
        series = _load_fx_to_chf(s, {"USD"})
    _dates, rates = series["USD"]
    assert rates == {"2023-01-02": 0.915, "2023-01-03": 0.92}
    assert list(series.conflicts) == [("USD", "2023-01-02")]
    assert [a["source"] for a in series.conflicts[("USD", "2023-01-02")]["alternatives"]] == [
        "daily:USDCHF=X", "manual"]


# ---------------------------------------------------------------------------
# Hinweise ohne rote Probe, die Zahlen verfaelschen
# ---------------------------------------------------------------------------
def test_house_matrix_reference_date_is_zurich_calendar_day():
    from datetime import datetime, timezone

    from services.house_matrix_benchmark import swiss_today

    # 23:30 UTC am 21.12. ist in Zuerich schon der 22.12.
    assert swiss_today(datetime(2026, 12, 21, 23, 30, tzinfo=timezone.utc)) == "2026-12-22"
    # Sommerzeit: 22:30 UTC am 30.06. = 00:30 am 01.07.
    assert swiss_today(datetime(2026, 6, 30, 22, 30, tzinfo=timezone.utc)) == "2026-07-01"
    assert swiss_today(datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)) == "2026-12-22"


def test_house_matrix_reference_uses_zurich_day(monkeypatch):
    import services.house_matrix_benchmark as hmb

    seen = {}

    def _policy_valid_on(_policy, as_of):
        seen["as_of"] = as_of
        return False

    class _Res:
        available, weights_bps, note = True, {"equities": 10000}, None

    monkeypatch.setattr(hmb, "_current_target_allocation", lambda db, m: type("TA", (), {
        "policy": type("P", (), {"version": 1, "valid_from": "2026-12-22"})(), "policy_id": "p"})())
    monkeypatch.setattr(hmb, "resolve_depotcheck_benchmark", lambda *a, **k: _Res())
    monkeypatch.setattr(hmb, "_policy_valid_on", _policy_valid_on)
    from datetime import datetime, timezone

    class _Clock(datetime):
        @classmethod
        def now(cls, tz=None):  # 23:30 UTC am 21.12. = 00:30 am 22.12. in Zuerich
            return datetime(2026, 12, 21, 23, 30, tzinfo=timezone.utc).astimezone(tz)

    monkeypatch.setattr(hmb, "datetime", _Clock)
    hmb.resolve_house_matrix_reference(None, object())
    assert seen["as_of"] == "2026-12-22"


def test_ab_comparison_keeps_unmeasurable_values_none():
    from services.backtest_ab import _risk_metrics_diff, _stress_diff

    a = {"expected_return_bps": 300, "expected_volatility_bps": 800, "expected_ter_bps": 20,
         "sharpe_ratio_x100": None}
    b = {"expected_return_bps": 350, "expected_volatility_bps": 900, "expected_ter_bps": 25,
         "sharpe_ratio_x100": 40}
    assert _risk_metrics_diff(a, b)["delta_sharpe_ratio_x100"] is None
    rows = _stress_diff([{"id": "x", "cumulative_return_bps": 0, "max_drawdown_bps": 0, "recovery_months": None}],
                        [{"id": "x", "cumulative_return_bps": -500, "max_drawdown_bps": 500, "recovery_months": 14}])
    assert rows[0]["a_recovery_months"] is None and rows[0]["b_recovery_months"] == 14
