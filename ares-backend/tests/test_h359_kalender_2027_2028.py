"""H-359 A1190-05: Handelskalender 2027 und 2028 (Zeitbombe 01.01.2027).

Befund: Die Kalender waren nur bis 2026 bestaetigt. Ab dem 01.01.2027 waere
jeder Tag «nicht belegt» (``is_trading_day`` -> ``None``): neue Tageskurse ohne
Beobachtungsstatus, NAV-Import mit ``NAV_CALENDAR_UNPROVEN``, Tagesbacktest
und Jahresmodus 2027 gesperrt.

Vertrag:
* Reichweite je Platz (``CALENDAR_CONFIRMED_THROUGH_YEAR_BY_VENUE``): NYSE,
  LSE und Xetra bis 2028, SIX bis 2027 (Kalender 2028 der SIX noch nicht
  veroeffentlicht -> 2028 bleibt unbestaetigt, nie geraten).
* Orakel: Schliesstage je Boerse und Jahr, von Hand aus der veroeffentlichten
  Quelle abgeschrieben (tests/fixtures/trading_calendar_official_2027_2028.json),
  Tag fuer Tag gegen den Code.
* Fundstelle je Platz und Jahr (``CALENDAR_YEAR_SOURCES``), ohne Link im Code.
* Halbtage und Feiertage mit Handel sind Handelstage.
* Waechter: ab dem 1.10. des letzten bestaetigten Jahres eines Platzes ist das
  Folgejahr faellig. Der Wanduhr-Test unten schlaegt dann an, bevor die
  naechste Zeitbombe zuendet (einziger Test mit Systemzeit, absichtlich).
* Eingefrorene Daten 2027-01-04, 2027-12-31, 2028-06-30: Tagesbacktest und
  Jahresschluss (NAV-Import: tests/test_h359_kalender_2027_nav_import.py).

Jede Probe auf einer frischen SQLite-Datei in tmp_path (nie Live-DB).
"""
from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

OFFICIAL = json.loads(
    (Path(__file__).parent / "fixtures" / "trading_calendar_official_2027_2028.json").read_text("utf-8")
)
CLOSED_OFFICIAL = {
    (mic, int(y)): {date.fromisoformat(d) for d in days}
    for mic, by_year in OFFICIAL["closed_weekdays"].items() for y, days in by_year.items()
}
FROZEN = (date(2027, 1, 4), date(2027, 12, 31), date(2028, 6, 30))
# Letzter Handelstag laut Quelle (von Hand: 31.12. bzw. der Werktag davor, der
# nicht in der Schliessliste steht).
LAST_DAY = {
    ("XNYS", 2027): date(2027, 12, 31), ("XNYS", 2028): date(2028, 12, 29),
    ("XSWX", 2027): date(2027, 12, 30),
    ("XLON", 2027): date(2027, 12, 31), ("XLON", 2028): date(2028, 12, 29),
    ("XETR", 2027): date(2027, 12, 30), ("XETR", 2028): date(2028, 12, 29),
}


def _weekdays(year):
    d = date(year, 1, 1)
    while d.year == year:
        if d.weekday() < 5:
            yield d
        d += timedelta(days=1)


def _official_sessions(mic, start, end):
    """Handelstage laut veroeffentlichtem Kalender (2026 und frueher: Referenz).
    Ein Jahr ohne veroeffentlichten Kalender (SIX 2028): alle Werktage, wie ein
    Anbieter sie liefern koennte (Testdaten, kein Kalenderbeleg)."""
    from tests.test_cdx02_trading_calendar_year_end import CLOSED

    d, out = start, []
    while d <= end:
        closed = CLOSED_OFFICIAL.get((mic, d.year), set()) if d.year >= 2027 else CLOSED[mic]
        if d.weekday() < 5 and d not in closed:
            out.append(d)
        d += timedelta(days=1)
    return out


@contextmanager
def _freeze(day):
    """Uhr auf ``day``; A1208b-03: jedes bestaetigte Jahr bis ``day`` gilt als
    im Q4 des Vorjahres erneut abgeglichen (Jahrespflege ausgeliefert) --
    diese Proben pruefen die Kalenderinhalte, nicht die Faelligkeit
    (die prueft tests/test_h388_a1208b_kalender.py)."""
    import time_machine

    import services.trading_calendar as tc

    done = {key: date(key[1] - 1, 11, 15) for key in tc.CALENDAR_YEAR_SOURCES if key[1] <= day.year}
    with patch.dict(tc.CALENDAR_YEAR_CHECKED_ON, done), \
            time_machine.travel(datetime(day.year, day.month, day.day, 12, 0, tzinfo=timezone.utc), tick=False):
        yield


# ---------------------------------------------------------------------------
# Orakel je Boerse und Jahr
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("mic,year", sorted(CLOSED_OFFICIAL))
def test_official_calendar_day_by_day(mic, year):
    from services.trading_calendar import is_trading_day, last_trading_day, venue_holidays

    official = CLOSED_OFFICIAL[(mic, year)]
    with _freeze(date(2027, 12, 31)):  # H-379: vor Beginn eines Jahres unter Vorbehalt
        assert set(venue_holidays(mic, year)) == official
        for d in _weekdays(year):
            assert is_trading_day(mic, d) is (d not in official), (mic, d)
        for d in (date(year, 1, 2), date(year, 6, 3)):  # Wochenende bleibt geschlossen
            while d.weekday() < 5:
                d += timedelta(days=1)
            assert is_trading_day(mic, d) is False
        assert last_trading_day(mic, year) == LAST_DAY[(mic, year)]


def test_reach_per_venue_and_sources():
    from services.trading_calendar import (
        CALENDAR_CONFIRMED_THROUGH_YEAR,
        CALENDAR_CONFIRMED_THROUGH_YEAR_BY_VENUE,
        CALENDAR_YEAR_SOURCES,
        TRADING_CALENDAR_VERSION,
        VENUES,
    )

    assert CALENDAR_CONFIRMED_THROUGH_YEAR_BY_VENUE == {"XNYS": 2028, "XLON": 2028, "XETR": 2028, "XSWX": 2027}
    assert CALENDAR_CONFIRMED_THROUGH_YEAR == 2027
    assert TRADING_CALENDAR_VERSION == "ares-trading-calendar/2026-12-30"
    # Jedes Jahr ab 2027 innerhalb der Reichweite hat eine Fundstelle und ein
    # Orakel; ausserhalb gibt es keine.
    expected = {(v, y) for v in VENUES for y in range(2027, CALENDAR_CONFIRMED_THROUGH_YEAR_BY_VENUE[v] + 1)}
    assert set(CALENDAR_YEAR_SOURCES) == expected == set(CLOSED_OFFICIAL)
    for key, text in CALENDAR_YEAR_SOURCES.items():
        assert text.startswith("primaer: "), key
        assert "http" not in text and ".com" not in text  # Egress: Links nur im Runbook
    for mic, years in OFFICIAL["not_published"].items():
        for y in years:
            assert (mic, y) not in CALENDAR_YEAR_SOURCES and y > CALENDAR_CONFIRMED_THROUGH_YEAR_BY_VENUE[mic]


def test_six_2028_stays_undetermined():
    """SIX hat 2028 noch nicht veroeffentlicht: kein Tag 2028 ist belegt."""
    from services.trading_calendar import is_trading_day, last_trading_day, venue_holidays

    assert venue_holidays("XSWX", 2028) is None
    assert last_trading_day("XSWX", 2028) is None
    for d in _weekdays(2028):
        assert is_trading_day("XSWX", d) is None, d
    # Bewertungskalender eines Fonds: nur der 31.12. aus dem Fondsvertrag ist belegt.
    assert is_trading_day("NAV-CAL:XSWX+DEC31", date(2028, 6, 30)) is None
    assert is_trading_day("NAV-CAL:XSWX+DEC31", date(2028, 12, 31)) is True
    assert is_trading_day("NAV-CAL:XSWX+DEC31", date(2027, 12, 31)) is True
    assert is_trading_day("NAV-CAL:XSWX+DEC31", date(2027, 12, 30)) is True
    assert is_trading_day("NAV-CAL:XSWX+DEC31", date(2027, 12, 24)) is False


def test_special_trading_days_are_sessions():
    """Halbtage (NYSE 13:00, LSE 12:30) und Xetra-Feiertage mit Handel sind Handelstage."""
    from services.trading_calendar import is_trading_day

    with _freeze(date(2028, 12, 31)):  # Inhalt; der Abgleich 2028 gilt als ausgeliefert (_freeze)
        for mic, days in OFFICIAL["special_trading_days"].items():
            for iso in days:
                assert is_trading_day(mic, date.fromisoformat(iso)) is True, (mic, iso)
        # SIX: Halbtage 2027 gibt es nicht; Auffahrt und Pfingstmontag sind geschlossen.
        assert is_trading_day("XSWX", date(2027, 5, 6)) is False
        assert is_trading_day("XSWX", date(2027, 5, 17)) is False


def test_nyse_independence_day_2028_is_july_4():
    """Die Textextraktion des Abrufs vom 30.12.2026 ergab «Tuesday, July 5»
    2028; die Seite zeigt «Tuesday, July 4» mit Fussnote 5 (historische
    Extraktion, C-H357-06, kein Quellenfehler). Belegt ist der 4.7.2028:
    Wochentag der Tabelle, Fruehschluss am Montag 3.7.2028 (Fussnote 5) und
    NYSE Rule 7.2 (Independence Day, keine Verschiebung an einem Dienstag)."""
    from services.trading_calendar import is_trading_day

    assert date(2028, 7, 4).weekday() == 1 and date(2028, 7, 5).weekday() == 2
    with _freeze(date(2028, 12, 31)):  # Inhalt; der Abgleich 2028 gilt als ausgeliefert (_freeze)
        assert is_trading_day("XNYS", date(2028, 7, 4)) is False
        assert is_trading_day("XNYS", date(2028, 7, 5)) is True
        assert is_trading_day("XNYS", date(2028, 7, 3)) is True  # Fruehschluss, Handelstag


def test_no_open_evidence_day_in_2027_2028():
    from services.trading_calendar import undetermined_day, year_end_unproven_closure

    for mic, year in CLOSED_OFFICIAL:
        assert year_end_unproven_closure(mic, year) is None
        assert not any(undetermined_day(mic, d) for d in _weekdays(year))


# ---------------------------------------------------------------------------
# Waechter gegen die naechste Zeitbombe
# ---------------------------------------------------------------------------
def _reach_overdue(today):
    """Plaetze, deren Folgejahr ab dem Pflege-Vorlauf faellig ist."""
    from services.trading_calendar import calendar_maintenance_status

    return calendar_maintenance_status(today)["due_venues"]


@pytest.mark.parametrize("today,due", [
    (date(2026, 12, 30), []), (date(2027, 1, 4), []), (date(2027, 9, 30), []),
    # A1208b-03: ab 1.10.2027 SIX 2028 bestaetigen, NYSE/LSE/Xetra 2028 erneut abgleichen
    (date(2027, 10, 1), ["XNYS", "XSWX", "XLON", "XETR"]), (date(2028, 9, 30), ["XNYS", "XSWX", "XLON", "XETR"]),
    (date(2028, 10, 1), ["XNYS", "XSWX", "XLON", "XETR"]),
])
def test_reach_watchdog_on_frozen_dates(today, due):
    from services.trading_calendar import calendar_maintenance_status

    assert _reach_overdue(today) == due
    status = calendar_maintenance_status(today)
    assert status["venues"]["XNYS"]["confirmed_through_year"] == 2028
    assert status["venues"]["XSWX"]["next_year"] == 2028


@pytest.mark.wallclock
def test_reach_watchdog_wall_clock():
    """Einziger Test mit Systemzeit (absichtlich, Marker ``wallclock``): ab
    dem 1.10. des letzten bestaetigten Jahres eines Platzes wird er rot, bis
    die Jahrespflege (docs/HANDELSKALENDER_JAHRESPFLEGE.md) ausgeliefert ist.
    Die PR-CI waehlt ihn ab (A1208b-04); die Faelligkeit meldet der
    woechentliche Wartungslauf (.github/workflows/calendar_maintenance.yml)."""
    from services.trading_calendar import calendar_today

    today = calendar_today()
    assert _reach_overdue(today) == [], (
        f"Handelskalender-Jahrespflege faellig ({today}): {_reach_overdue(today)} -- Folgejahr gemaess "
        "Runbook bestaetigen, bevor das Jahr beginnt.")


def test_admin_notice_names_the_venue_on_october_first():
    from core.customer_terms import trading_calendar_maintenance_notice
    from services.trading_calendar import calendar_maintenance_status

    assert trading_calendar_maintenance_notice(calendar_maintenance_status(date(2027, 9, 30))) is None
    notice = trading_calendar_maintenance_notice(calendar_maintenance_status(date(2027, 10, 1)))
    assert "Handelskalender 2028 (SIX Swiss Exchange) bestätigen: bis 31.12.2027" in notice
    both = trading_calendar_maintenance_notice(calendar_maintenance_status(date(2028, 10, 1)))
    assert "Handelskalender 2028 (SIX Swiss Exchange) nicht bestätigt" in both
    assert "Handelskalender 2029 (New Yorker Börse, Londoner Börse und Xetra) bestätigen: bis 31.12.2028" in both
    assert "XSWX" not in both and "XNYS" not in both


# ---------------------------------------------------------------------------
# Eingefrorene Daten: Jahresschluss (Jahresmodus und Tagesachse)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("today", FROZEN)
def test_year_close_on_frozen_date(today):
    from services.backtest_year_coverage import daily_year_coverage

    with _freeze(today):
        assert datetime.now(timezone.utc).date() == today
        for mic in ("XNYS", "XSWX", "XLON", "XETR"):
            dates = _official_sessions(mic, date(2026, 12, 1), today)
            cov = daily_year_coverage(dates, {"equities": mic})
            years = {y["year"]: y for y in cov["years"]}
            assert years[2027]["expected_from_date"] == {"XNYS": "2026-12-31", "XSWX": "2026-12-30",
                                                         "XLON": "2026-12-31", "XETR": "2026-12-30"}[mic]
            if today == date(2027, 1, 4):
                # Jahr laeuft: Teiljahr nur wegen des Endes, nie wegen des Kalenders.
                assert years[2027]["reasons"] == ["end_not_last_trading_day"], (mic, years[2027])
            else:
                assert years[2027]["full"] is True, (mic, years[2027])
                assert years[2027]["to_date"] == LAST_DAY[(mic, 2027)].isoformat()
            if today == date(2028, 6, 30):
                # Abgleich im Q4 2027 ausgeliefert (_freeze); ohne ihn: calendar_recheck_overdue
                # an jedem Platz (tests/test_h388_a1208b_kalender.py).
                expected = {"XSWX": ["calendar_not_confirmed"]}.get(mic, ["end_not_last_trading_day"])
                assert years[2028]["reasons"] == expected, (mic, years[2028])
            assert cov["calendar_confirmed_through_year_by_venue"] == {
                mic: {"XNYS": 2028, "XSWX": 2027, "XLON": 2028, "XETR": 2028}[mic]}


@pytest.mark.parametrize("today", FROZEN)
@pytest.mark.parametrize("symbol,venue,ccy", [("URTH", "XNYS", "USD"), ("^SSMI", "XSWX", "CHF")])
def test_annual_backfill_year_close_on_frozen_date(tmp_path, today, symbol, venue, ccy):
    """Jahresmodus: Rendite 2027 genau aus L(2026) und L(2027) des Platzes,
    erst wenn das Jahr abgeschlossen ist (Wanduhr eingefroren)."""
    from tests.test_d1_12_annual_calendar_year_end import _annual, _bar, _rows
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from database import Base
    from services.trading_calendar import TRADING_CALENDAR_VERSION

    engine = create_engine(f"sqlite:///{tmp_path / 'h359.db'}")
    Base.metadata.create_all(bind=engine)
    sf = sessionmaker(bind=engine, expire_on_commit=False)
    l25 = {"XNYS": date(2025, 12, 31), "XSWX": date(2025, 12, 30)}[venue]
    l26 = {"XNYS": date(2026, 12, 31), "XSWX": date(2026, 12, 30)}[venue]
    l27 = LAST_DAY[(venue, 2027)]
    # Phantombalken an geschlossenen Tagen mit Vortageskurs (SIX 31.12.2027).
    bars = [_bar(l25, "80", ccy), _bar(l26, "100", ccy), _bar(date(2027, 1, 4), "101", ccy),
            _bar(l27, "112.5", ccy)]
    if venue == "XSWX":
        bars.append(_bar(date(2027, 12, 31), "112.5", ccy))
    bars = [b for b in bars if b.date <= today]
    try:
        with _freeze(today):
            res = _annual(sf, bars, symbol, 2027)
            res26 = _annual(sf, bars, symbol, 2026)
        rows = _rows(sf)
    finally:
        engine.dispose()
    if today < date(2028, 1, 1):
        assert res["summary"]["rows_written"] == 0
        assert [e["code"] for e in res["errors"]] == ["RETURN_YEAR_INCOMPLETE"]
        assert f"Stand {today.isoformat()}" in res["errors"][0]["reason"]
        assert rows == [(2026, venue, TRADING_CALENDAR_VERSION, 2500)]
    else:
        assert res["errors"] == [], res["errors"]
        assert rows == [(2026, venue, TRADING_CALENDAR_VERSION, 2500), (2027, venue, TRADING_CALENDAR_VERSION, 1250)]
    assert res26["errors"] == [] and res26["summary"]["rows_written"] == 1


# ---------------------------------------------------------------------------
# Eingefrorene Daten: Backtest im Tagesmodus
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("today", FROZEN)
@pytest.mark.parametrize("source,venue", [("backfill:URTH", "XNYS"), ("backfill:^SSMI", "XSWX")])
def test_daily_backtest_over_2027_on_frozen_date(sf, today, source, venue):  # noqa: F811
    from tests.test_cdx02_trading_calendar_year_end import _seed
    from tests.test_h292_bt01_backtest_fx import _mandate, _run
    from tests.test_h310a_backtest_daily_truth import BALANCED, _random_walk

    start = {"XNYS": date(2021, 12, 31), "XSWX": date(2021, 12, 30)}[venue]
    days = _official_sessions(venue, start, today)
    prices = _random_walk(days, 359)
    # Flache Anbieterbalken an bestaetigten Schliesstagen 2027 (z. B. MLK
    # 18.1.2027, SIX Auffahrt 6.5.2027): im Tagesmodus entfernt und vermerkt.
    phantom = [d for d in sorted(CLOSED_OFFICIAL[(venue, 2027)]) if days[0] < d <= today]
    for ph in phantom:
        prev = max(d for d in days if d < ph).isoformat()
        for series in prices.values():
            series[ph.isoformat()] = series[prev]
    _seed(sf, prices, source=source)
    with _freeze(today):
        res = _run(sf, _mandate(sf, weights=BALANCED), resolution="daily",
                   benchmark_weights_bps={"equities": 6000, "bonds": 4000})
    pd = res["period_dates"]
    assert pd["non_session_dates_ignored"] == [d.isoformat() for d in phantom]
    years = {y["year"]: y for y in pd["year_coverage"]["years"]}
    for y in (2022, 2023, 2024, 2025, 2026):
        assert years[y]["full"] is True, (y, years[y])
    if today == date(2027, 1, 4):
        assert years[2027]["reasons"] == ["end_not_last_trading_day"]
        assert res["period"]["full_calendar_years"] == 5 and res["metrics_status"] is None
    elif today == date(2027, 12, 31):
        assert years[2027]["full"] is True and years[2027]["to_date"] == LAST_DAY[(venue, 2027)].isoformat()
        assert res["period"]["full_calendar_years"] == 6 and res["partial_years"] == []
    else:
        assert years[2027]["full"] is True
        expected = ["calendar_not_confirmed"] if venue == "XSWX" else ["end_not_last_trading_day"]
        assert years[2028]["reasons"] == expected, years[2028]
        assert res["period"]["full_calendar_years"] == 6
    assert "calendar_not_confirmed" not in years[2027]["reasons"]


from tests.test_h292_bt01_backtest_fx import sf  # noqa: E402,F401  (Fixture: frische SQLite in tmp_path)
