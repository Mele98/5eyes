"""H-352 (Teil A, #1179): Schliesstage mit «Beleg offen» und ihre Belege.

Befund H-352 P2-2: Seit H-349 Runde 5 galt der Martin Luther King Jr. Day an
der NYSE ab 1998 als «Beleg offen» (``closure_unproven``). Ein taeglicher
NYSE-Fonds war damit ueber Mitte Januar hinaus nicht importierbar, und im
Tagesmodus blieb ein Phantomkurs am MLK-Tag als Nullrenditetag stehen.

Vertrag:
* MLK-Regel primaer belegt (SEC Release No. 34-38818, SR-NYSE-97-22, Federal
  Register 62 FR 38179): bestaetigter Schliesstag ab 1998, nicht vorher.
* Restliche «Beleg offen»-Tage genau benannt; nur sie sind ``undetermined_day``
  (auch ueber einen Bewertungskalender ``NAV-CAL:<MIC>+DEC31``).
* Jahresende an einem unbestimmten Tag sperrt weiterhin, und die Meldung nennt
  den konkreten Tag (Tagesmodus wie Jahresmodus).

Jede Probe auf einer frischen SQLite-Datei in tmp_path (nie Live-DB).
"""
from __future__ import annotations

from datetime import date

import pytest

from tests.test_cdx02_trading_calendar_year_end import _seed, _sessions
from tests.test_h292_bt01_backtest_fx import _mandate, _run, sf  # noqa: F401
from tests.test_h310a_backtest_daily_truth import BALANCED, _random_walk

MLK = [date(y, 1, d) for y, d in ((2020, 20), (2021, 18), (2022, 17), (2023, 16), (2024, 15))]
# Nach H-352 noch ohne Beleg (Eurex-Handelskalender nennen nur Derivate; der
# Rundschreiben 164/2014 schliesst den 3.10.2014 nur fuer Derivate).
STILL_OPEN = {
    ("XETR", date(2014, 10, 3)), ("XETR", date(2019, 6, 10)), ("XETR", date(2019, 10, 3)),
    ("XETR", date(2020, 6, 1)), ("XETR", date(2021, 5, 24)),
}


def test_mlk_rule_is_primary_and_a_confirmed_closure_from_1998():
    from services.trading_calendar import MLK_RULE_SOURCE, closure_unproven, is_trading_day

    assert MLK_RULE_SOURCE.startswith("primaer:")
    assert "34-38818" in MLK_RULE_SOURCE and "SR-NYSE-97-22" in MLK_RULE_SOURCE
    assert "http" not in MLK_RULE_SOURCE  # Egress: Links nur im Runbook
    for d in MLK + [date(1998, 1, 19)]:
        assert closure_unproven("XNYS", d) is False
        assert is_trading_day("XNYS", d) is False
    assert is_trading_day("XNYS", date(1997, 1, 20)) is True  # vor der Regel: Handel


def test_open_evidence_days_are_exactly_the_remaining_ones():
    from services.trading_calendar import closure_unproven, special_day_source, special_days

    open_days = {(v, d) for v, d in special_days() if closure_unproven(v, d)}
    assert open_days == STILL_OPEN
    assert special_day_source("XNYS", date(1994, 4, 27)).startswith("sekundaer: NBC News")
    assert "030/07" in special_day_source("XETR", date(2007, 5, 28))
    assert "055/2018" in special_day_source("XETR", date(2018, 10, 3))
    for v, d in special_days():
        assert "http" not in special_day_source(v, d)


def test_undetermined_day_over_plain_and_valuation_calendars():
    from services.trading_calendar import is_trading_day, undetermined_day

    d = date(2019, 6, 10)
    assert undetermined_day("XETR", d) is True and is_trading_day("XETR", d) is None
    assert undetermined_day("NAV-CAL:XETR+DEC31", d) is True
    assert is_trading_day("NAV-CAL:XETR+DEC31", d) is None
    assert undetermined_day("NAV-CAL:CALENDAR_DAYS", d) is False
    assert undetermined_day("XETR", date(2019, 6, 11)) is False  # Handelstag
    assert undetermined_day("XETR", date(2019, 12, 24)) is False  # bestaetigter Schliesstag
    assert undetermined_day("XNYS", date(2023, 1, 16)) is False  # MLK belegt
    assert undetermined_day("XETR", date(2030, 6, 10)) is False  # Jahr nicht bestaetigt: kein Sondertag
    assert undetermined_day("XXXX", d) is False and undetermined_day(None, d) is False


def test_daily_backtest_nyse_over_january_drops_flat_mlk_bars(sf):
    """Tagesmodus mit NYSE-Reihen ueber jeden Januar 2020-2024: Anbieter-Kurse am
    MLK-Tag mit dem Vortageskurs sind keine Handelstage (entfernt, vermerkt);
    alle fuenf Jahre sind voll."""
    days = _sessions("XNYS", date(2019, 12, 31), date(2024, 12, 31))
    assert not set(MLK) & set(days)
    prices = _random_walk(days, 352)
    for ph in MLK:
        prev = max(d for d in days if d < ph).isoformat()
        for series in prices.values():
            series[ph.isoformat()] = series[prev]
    _seed(sf, prices, source="backfill:URTH")
    res = _run(sf, _mandate(sf, weights=BALANCED), resolution="daily",
               benchmark_weights_bps={"equities": 6000, "bonds": 4000})
    assert res["period_dates"]["non_session_dates_ignored"] == [d.isoformat() for d in MLK]
    assert res["period"]["full_calendar_years"] == 5 and res["partial_years"] == []
    assert res["metrics_status"] is None


@pytest.fixture()
def nyse_open_dec31(monkeypatch):
    """Konstruierter Fall: NYSE-Schliessung am 31.12.2019 ohne Fundstelle."""
    from services import trading_calendar as tc

    monkeypatch.setattr(tc, "_NYSE_SPECIAL", tc._NYSE_SPECIAL | {date(2019, 12, 31)})
    tc.venue_holidays.cache_clear()
    tc._special_day_set.cache_clear()
    yield tc
    monkeypatch.undo()
    tc.venue_holidays.cache_clear()
    tc._special_day_set.cache_clear()


def test_year_end_on_undetermined_day_blocks_and_names_the_day(nyse_open_dec31):
    from core.customer_terms import partial_years_notice, trading_calendar_missing_text
    from services.backtest_year_coverage import daily_year_coverage, partial_years

    tc = nyse_open_dec31
    assert tc.undetermined_day("XNYS", date(2019, 12, 31)) is True
    dates = _sessions("XNYS", date(2018, 12, 31), date(2020, 12, 31))
    dates = [d for d in dates if d != date(2019, 12, 31)]
    cov = daily_year_coverage(dates, {"equities": "XNYS", "bonds": "XSWX"})
    years = {y["year"]: y for y in cov["years"]}
    for y in (2019, 2020):  # Ende 2019 und Basis 2020 haengen am unbestimmten Tag
        assert years[y]["full"] is False
        assert "calendar_closure_unproven" in years[y]["reasons"]
        assert years[y]["unproven_closures"] == ["2019-12-31"]
    parts = partial_years(cov)
    assert all(p["unproven_closures"] == ["2019-12-31"] for p in parts)
    notice = partial_years_notice(parts)
    assert "Börsenschliessung am 31.12.2019 nicht belegt" in notice
    assert "Jahr 2019 nicht belegt" not in notice
    blocked = trading_calendar_missing_text(parts, 0, 3)
    assert "ist die Börsenschliessung am 31.12.2019 nicht belegt" in blocked


def test_years_without_undetermined_day_keep_their_payload():
    """Kein neues Feld, wo kein unbestimmter Tag beteiligt ist (Goldens)."""
    from services.backtest_year_coverage import daily_year_coverage, partial_years

    dates = _sessions("XNYS", date(2022, 12, 30), date(2024, 12, 30))
    cov = daily_year_coverage(dates, {"equities": "XNYS"})
    assert all("unproven_closures" not in y for y in cov["years"])
    assert all("unproven_closures" not in p for p in partial_years(cov))
