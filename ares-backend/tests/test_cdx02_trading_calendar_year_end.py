"""Codex H-333 C-H333-02 (P1): volles Kalenderjahr nur laut Handelskalender.

Befund (Integrationsstand e741309f): eine Datumsheuristik «ab 28.12.» ersetzte
den tatsaechlichen letzten Kurstag. Tagesdaten 31.12.2019-30.12.2024 (der
Schlusskurs vom Dienstag, 31.12.2024 fehlt) zaehlten als fuenf volle Jahre mit
Rendite p.a.; richtig sind vier volle Jahre, Kennzahlen gesperrt, 2024 als
Teiljahr mit Grund.

Vertrag:
* ``services.trading_calendar``: Feiertage je Handelsplatz (NYSE, SIX, LSE,
  Xetra) 2000-2026 Tag fuer Tag gleich der unabhaengigen Referenz
  ``tests/fixtures/trading_calendar_reference_2000_2030.json``; spaetere Jahre
  und unbekannte Plaetze sind nicht belegt (``None``), nie geraten.
* ``services.backtest_year_coverage``: ein Jahr ist voll, wenn Basis = letzter
  Handelstag des Vorjahres und Ende = letzter Handelstag des Jahres, alle
  Plaetze einig und Devisenkurse an beiden Tagen erfasst; sonst Teiljahr mit
  Grund. Eine Entscheidung fuer Jahresrenditen, Hinweis, Mindestdauer und
  Kennzahlensperre, gespeichert in ``period_dates["year_coverage"]``.
* Gegenprobe: ist der 28.12. nachweislich der letzte Kurstag (SIX 2018), zaehlt
  das Jahr voll.

Jede Probe auf einer frischen SQLite-Datei in tmp_path (nie Live-DB).
"""
from __future__ import annotations

import json
import uuid
from datetime import date, timedelta
from fractions import Fraction
from pathlib import Path

import pytest

from models.snapshots import AssetClassFxHistory, AssetClassPriceHistory
from tests.test_h292_bt01_backtest_fx import DE, _mandate, _now, _run, sf  # noqa: F401
from tests.test_h310a_backtest_daily_truth import BALANCED, _random_walk

# D1-8 (H-328 P1-1): ein CHF-Mandat rechnet gewichtete Obligationen/Liquiditaet
# nur mit Reihen in CHF (USD-Tageskurse -> Jahresmodus mit Schweizer Reihen).
# Die Wechselkurs-Faelle mit USD-Tageskursen laufen darum mit Aktien allein.
EQUITY_ONLY = {"equities": 10000, "bonds": 0, "real_estate": 0, "alternatives": 0, "liquidity": 0}

KEYS = ("equities", "bonds", "real_estate", "alternatives", "liquidity")
REFERENCE = json.loads(
    (Path(__file__).parent / "fixtures" / "trading_calendar_reference_2000_2030.json").read_text("utf-8")
)
CLOSED = {mic: {date.fromisoformat(d) for d in days} for mic, days in REFERENCE["closed_weekdays"].items()}


def _sessions(mic: str, start: date, end: date) -> list[date]:
    """Handelstage laut Referenz (nicht ueber das Produkt)."""
    d, out = start, []
    while d <= end:
        if d.weekday() < 5 and d not in CLOSED[mic]:
            out.append(d)
        d += timedelta(days=1)
    return out


def _seed(SF, prices, *, source, currency="CHF"):
    t = _now()
    # int4c I-3c (#1177 v3 C-H343-04): das Symbol jeder Zeile ist das, das die
    # Systemquelle vorgibt (``backfill:[<Anbieter>:]<Symbol>``, ``daily:<Symbol>``).
    symbol = source.rsplit(":", 1)[-1] if source.startswith(("backfill:", "daily:")) else "SYN"
    with SF() as s:
        for de, series in prices.items():
            for d, close in series.items():
                # int4c I-3: Herkunft wie der heutige Tagesabruf (#1177: nur
                # belegte Gesamtrenditen rechnen, Rohkurs belegt Bewegungen).
                s.add(AssetClassPriceHistory(id=str(uuid.uuid4()), asset_class=de, price_date=d,
                                             close_rappen=int(close), currency=currency, source=source,
                                             raw_close_rappen=int(close), provider="test", symbol=symbol,
                                             return_basis="TR", adjustment_as_of="2026-12-26T00:00:00",
                                             created_at=t, updated_at=t))
        s.commit()


def _m(res):
    return res["soll"]["rebalanced"]["metrics"]


# ---------------------------------------------------------------------------
# Kalender gegen unabhaengige Referenz und bekannte Tage
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("mic", ["XNYS", "XSWX", "XLON", "XETR"])
def test_calendar_equals_reference_day_by_day(mic):
    from services.trading_calendar import CALENDAR_CONFIRMED_THROUGH_YEAR_BY_VENUE, venue_holidays

    import time_machine

    # H-359: Reichweite je Platz (die Referenz reicht bis 2030). H-379: die
    # Regeln vor Beginn eines Jahres unter Vorbehalt (danach unbestimmt).
    from datetime import datetime as _dt, timezone as _tz

    with time_machine.travel(_dt(2027, 12, 31, 12, 0, tzinfo=_tz.utc), tick=False):
        for year in range(2000, CALENDAR_CONFIRMED_THROUGH_YEAR_BY_VENUE[mic] + 1):
            expected = {d for d in CLOSED[mic] if d.year == year}
            assert set(venue_holidays(mic, year)) == expected, (mic, year)


def test_known_closing_days_and_last_trading_days():
    from services.trading_calendar import is_trading_day, last_trading_day

    assert is_trading_day("XSWX", date(2024, 12, 24)) is False
    assert is_trading_day("XSWX", date(2024, 12, 31)) is False
    assert is_trading_day("XNYS", date(2024, 3, 29)) is False  # Karfreitag
    assert is_trading_day("XNYS", date(2024, 12, 31)) is True
    assert is_trading_day("XNYS", date(2021, 12, 31)) is True  # Neujahr 2022 an einem Samstag
    assert is_trading_day("XNYS", date(2025, 1, 9)) is False  # ausserordentlich geschlossen
    assert is_trading_day("XLON", date(2022, 9, 19)) is False
    assert is_trading_day("XETR", date(2017, 10, 31)) is False
    assert last_trading_day("XNYS", 2024) == date(2024, 12, 31)
    assert last_trading_day("XSWX", 2024) == date(2024, 12, 30)
    assert last_trading_day("XSWX", 2018) == date(2018, 12, 28)
    assert last_trading_day("XNYS", 2018) == date(2018, 12, 31)


def test_calendar_unknown_or_unconfirmed_is_never_guessed():
    from services.trading_calendar import (
        CALENDAR_CONFIRMED_THROUGH_YEAR_BY_VENUE, TRADING_CALENDAR_VERSION, is_trading_day, last_trading_day,
    )

    assert TRADING_CALENDAR_VERSION.startswith("ares-trading-calendar/")
    for mic, last in CALENDAR_CONFIRMED_THROUGH_YEAR_BY_VENUE.items():  # H-359: je Platz
        assert last_trading_day(mic, last + 1) is None
        assert is_trading_day(mic, date(last + 1, 6, 14)) is None
    assert last_trading_day("XNYS", 1984) is None  # H-341: NYSE ab 1985
    assert last_trading_day("XHKG", 2024) is None
    assert is_trading_day("XHKG", date(2024, 12, 31)) is None


def test_series_venue_only_for_recorded_proxies():
    from services.market_data.return_provenance import series_trading_venue

    assert series_trading_venue("backfill:URTH") == "XNYS"
    assert series_trading_venue("backfill:URTH:price_return") == "XNYS"
    assert series_trading_venue("backfill:UNMAPPED.SW") is None  # kein Suffix-Raten
    assert series_trading_venue("manual") is None


# ---------------------------------------------------------------------------
# Entscheidung je Jahr (Randtage 24., 28., 30., 31.12.)
# ---------------------------------------------------------------------------
def _cov(dates, venue="XNYS", fx=None):
    from services.backtest_year_coverage import daily_year_coverage

    return daily_year_coverage(sorted(dates), {k: venue for k in KEYS}, fx)


def _years(cov):
    return {y["year"]: y["reasons"] for y in cov["years"]}


@pytest.mark.parametrize("last,full", [
    (date(2024, 12, 24), False), (date(2024, 12, 27), False), (date(2024, 12, 28), False),
    (date(2024, 12, 30), False), (date(2024, 12, 31), True),
])
def test_nyse_2024_full_only_on_last_trading_day(last, full):
    dates = _sessions("XNYS", date(2023, 12, 29), last)
    years = _years(_cov(dates))
    assert (years[2024] == []) is full
    if not full:
        assert years[2024] == ["end_not_last_trading_day"]


@pytest.mark.parametrize("last,full", [
    (date(2018, 12, 21), False), (date(2018, 12, 27), False), (date(2018, 12, 28), True),
])
def test_six_2018_december_28_counts_when_it_is_the_last_trading_day(last, full):
    dates = _sessions("XSWX", date(2017, 12, 29), last)
    assert (_years(_cov(dates, "XSWX"))[2018] == []) is full


def test_price_on_a_closed_day_after_the_last_trading_day_is_not_full():
    # SIX hat am 31.12.2024 keinen Handel; ein Kurs an diesem Tag ist kein Schlusskurs.
    dates = _sessions("XSWX", date(2023, 12, 29), date(2024, 12, 30)) + [date(2024, 12, 31)]
    cov = _cov(dates, "XSWX")
    assert _years(cov)[2024] == ["end_not_last_trading_day"]
    from core.customer_terms import partial_years_notice
    from services.backtest_year_coverage import partial_years

    text = partial_years_notice(partial_years(cov))
    assert "2024 (bis 31.12.2024; Kurs vom 31.12.2024 nach dem letzten Handelstag 30.12.2024)" in text


def test_start_needs_previous_year_last_trading_day():
    later = _sessions("XNYS", date(2024, 1, 2), date(2024, 12, 31))
    assert _years(_cov(later))[2024] == ["start_not_previous_year_end"]
    early = _sessions("XNYS", date(2023, 12, 20), date(2024, 12, 31))
    early.remove(date(2023, 12, 29))  # letzter Handelstag 2023 fehlt
    years = _years(_cov(early))
    assert years[2023] == ["start_not_previous_year_end", "end_not_last_trading_day"]
    assert years[2024] == ["start_not_previous_year_end"]


def test_unknown_venue_mixed_venues_and_unconfirmed_years_are_partial():
    from services.backtest_year_coverage import daily_year_coverage

    dates = _sessions("XNYS", date(2023, 12, 29), date(2024, 12, 31))
    assert _years(_cov(dates, None))[2024] == ["calendar_unknown"]
    assert _years(daily_year_coverage(dates, {}))[2024] == ["calendar_unknown"]
    # H-345 N6: verschiedene Plaetze sperren nicht mehr pauschal -- jede Reihe
    # wird an ihrem eigenen letzten Handelstag bewertet, der Jahresschluss der
    # Achse ist der spaeteste (NYSE 31.12.2024, SIX 30.12.2024).
    mixed = daily_year_coverage(dates, {"equities": "XNYS", "bonds": "XSWX"})
    assert _years(mixed)[2024] == []
    assert mixed["years"][-1]["series_year_end"] == {"bonds": "2024-12-30", "equities": "2024-12-31"}
    assert mixed["years"][-1]["expected_to_date"] == "2024-12-31"
    # H-359: SIX 2028 ist noch nicht veroeffentlicht -> nicht bestaetigt.
    future = _sessions("XSWX", date(2027, 12, 1), date(2028, 1, 31))
    assert _years(_cov(future, "XSWX"))[2028] == ["calendar_not_confirmed"]


def test_fx_must_be_observed_on_base_and_end_day():
    dates = _sessions("XNYS", date(2023, 12, 29), date(2024, 12, 31))
    iso = {d.isoformat() for d in dates}
    assert _years(_cov(dates, fx={"USD": iso}))[2024] == []
    assert _years(_cov(dates, fx={"USD": iso - {"2024-12-31"}}))[2024] == ["fx_not_observed"]
    assert _years(_cov(dates, fx={"USD": iso - {"2023-12-29"}}))[2024] == ["fx_not_observed"]


# ---------------------------------------------------------------------------
# Ende zu Ende: Codex-Fall, Gegenprobe 28.12., Orakel calendar333
# ---------------------------------------------------------------------------
BENCHMARK = {"equities": 6000, "bonds": 4000}


def _codex_case(SF, end, seed=318, source="backfill:URTH"):
    days = _sessions("XNYS", date(2019, 12, 31), end)
    prices = _random_walk(days, seed)
    _seed(SF, prices, source=source)
    return _run(SF, _mandate(SF, weights=BALANCED), resolution="daily", benchmark_weights_bps=BENCHMARK)


def _bm(res):
    return res["benchmark"]["rebalanced"]["metrics"]


def test_codex_case_end_december_30_is_four_years_and_blocked(sf):
    res = _codex_case(sf, date(2024, 12, 30))
    assert res["period"]["full_calendar_years"] == 4
    assert res["metrics_status"]["reason_code"] == "BACKTEST_PERIOD_TOO_SHORT"
    m = _m(res)
    assert m["cagr_bps"] is None and m["vol_bps"] is None and m["years_count"] == 4
    assert [p["year"] for p in m["partial_periods"]] == [2024]
    assert res["partial_years"] == [{
        "year": 2024, "from_date": "2023-12-29", "to_date": "2024-12-30",
        "expected_from_date": "2023-12-29", "expected_to_date": "2024-12-31",
        "reasons": ["end_not_last_trading_day"], "fx_missing": [], "series_without_calendar": [],
        "year_end_conflicts": [],
    }]
    # H-334 P2-1: der Benchmark-Pfad bekommt dieselbe Entscheidung.
    assert _bm(res)["years_count"] == 4 and _bm(res)["cagr_bps"] is None
    assert [p["year"] for p in _bm(res)["partial_periods"]] == [2024]
    note = next(w for w in res["warnings"] if w.startswith("Teiljahre:"))
    assert note.startswith("Teiljahre: 2024 (bis 30.12.2024; letzter Handelstag 31.12.2024 fehlt).")
    assert "end_not_last_trading_day" not in " ".join(res["warnings"])
    cov = res["period_dates"]["year_coverage"]
    assert cov["calendar_version"].startswith("ares-trading-calendar/")
    assert cov["venues"] == {k: "XNYS" for k in KEYS}
    assert [y["year"] for y in cov["years"] if y["full"]] == [2020, 2021, 2022, 2023]


def test_codex_case_end_december_31_is_five_full_years(sf):
    res = _codex_case(sf, date(2024, 12, 31))
    assert res["period"]["full_calendar_years"] == 5
    assert res["metrics_status"] is None and res["partial_years"] == []
    assert _m(res)["cagr_bps"] is not None and _m(res)["years_count"] == 5
    assert _bm(res)["years_count"] == 5 and _bm(res)["partial_periods"] == []
    assert _bm(res)["best_year_label"] in range(2020, 2025)


def test_same_data_without_recorded_venue_has_no_full_year(sf):
    res = _codex_case(sf, date(2024, 12, 31), source="backfill:UNMAPPED")
    assert res["period"]["full_calendar_years"] == 0
    assert _m(res)["cagr_bps"] is None and _bm(res)["years_count"] == 0
    assert {tuple(p["reasons"]) for p in res["partial_years"]} == {("calendar_unknown",)}
    # Ein Abschnitt statt fuenfmal derselbe Grund (keine Textwand), Reihen neutral benannt.
    assert any(w.startswith("Teiljahre: 2020–2024 (31.12.2019–31.12.2024; Handelskalender der "
                            "Kursreihen Aktien, Obligationen, Immobilien, Alternative Anlagen und "
                            "Liquidität nicht hinterlegt).") for w in res["warnings"])
    assert not any("UNMAPPED" in w or "calendar_unknown" in w for w in res["warnings"])
    # H-334 P2-5: eigener Sperrgrund statt «Zeitraum zu kurz».
    status = res["metrics_status"]
    assert status["reason_code"] == "BACKTEST_TRADING_CALENDAR_MISSING"
    assert status["calendar_blocked_years"] == [2020, 2021, 2022, 2023, 2024]
    assert status["message"].startswith(
        "Kennzahlen gesperrt: Für 2020–2024 ist der Handelskalender von fünf Kursreihen (Aktien, "
        "Obligationen, Immobilien, Alternative Anlagen und Liquidität) nicht hinterlegt, volle "
        "Kalenderjahre sind dort nicht belegbar. Belegt sind 0 volle Kalenderjahre, mindestens 5 "
        "sind nötig.")
    assert not any(w.startswith("Zeitraum zu kurz") for w in res["warnings"])


def _span_years(a: date, b: date) -> Fraction:
    def frac(d):
        start = date(d.year, 1, 1)
        return d.year + Fraction((d - start).days, (date(d.year + 1, 1, 1) - start).days)

    return frac(b) - frac(a)


@pytest.mark.parametrize("end,expected", [(date(2024, 12, 31), 192), (date(2024, 12, 30), None)])
def test_oracle_calendar333_constant_then_ten_percent_on_last_day(sf, end, expected):
    """Codex calendar333: konstant 100 bis 30.12., 110 am 31.12.2024 ->
    (1,10^(1/5) - 1) x 10'000 ~ 192 bp; ohne den 31.12. keine Fuenfjahreszahl
    (gesperrt, nicht 0 bp)."""
    days = _sessions("XNYS", date(2019, 12, 31), end)
    last = date(2024, 12, 31)
    _seed(sf, {de: {d.isoformat(): 110_00 if d == last else 100_00 for d in days} for de in DE},
          source="backfill:URTH")
    res = _run(sf, _mandate(sf, weights=BALANCED), resolution="daily")
    got = _m(res)["cagr_bps"]
    if expected is None:
        assert got is None and res["period"]["full_calendar_years"] == 4
        return
    span = _span_years(days[0], days[-1])
    oracle = (1.10 ** (1 / float(span)) - 1) * 10_000
    assert round(oracle) == expected == got
    assert res["period"]["full_calendar_years"] == 5


def test_six_series_ending_december_28_2018_counts_five_years(sf, monkeypatch):
    from services.market_data import return_provenance as rp

    monkeypatch.setitem(rp.PROXY_TRADING_VENUES, "SIXTEST", "XSWX")
    days = _sessions("XSWX", date(2013, 12, 30), date(2018, 12, 28))
    _seed(sf, _random_walk(days, 2018), source="backfill:SIXTEST")
    res = _run(sf, _mandate(sf, weights=BALANCED), resolution="daily")
    assert res["period"]["full_calendar_years"] == 5 and res["partial_years"] == []
    assert _m(res)["cagr_bps"] is not None
    assert res["period_dates"]["year_coverage"]["venues"] == {k: "XSWX" for k in KEYS}


def test_usd_series_without_fx_on_last_trading_day_is_partial(sf):
    days = _sessions("XNYS", date(2019, 12, 31), date(2024, 12, 31))
    _seed(sf, _random_walk(days, 77), source="backfill:URTH", currency="USD")
    t = _now()
    with sf() as s:
        for i, d in enumerate(days):
            if d == date(2024, 12, 31):
                continue  # Kurs am Schlusstag fehlt -> Fortschreibung vom 30.12.
            s.add(AssetClassFxHistory(id=str(uuid.uuid4()), currency="USD", price_date=d.isoformat(),
                                      rate_to_chf_x10000=9000 + i % 11, source="backfill:CHF=X",
                                      created_at=t, updated_at=t))
        s.commit()
    res = _run(sf, _mandate(sf, weights=EQUITY_ONLY), resolution="daily")
    assert res["resolution_used"] == "daily" and res.get("blocked") is None
    assert res["period"]["full_calendar_years"] == 4
    assert [(p["year"], p["reasons"]) for p in res["partial_years"]] == [(2024, ["fx_not_observed"])]
    assert res["partial_years"][0]["fx_missing"] == [{"currency": "USD", "date": "2024-12-31"}]
    # H-334 P2-6: der konkret fehlende Devisentag im Kundentext.
    assert any("2024 (29.12.2023–31.12.2024; Devisenkurs USD am 31.12.2024 nicht erfasst)" in w
               for w in res["warnings"])
    assert res["period_dates"]["year_coverage"]["fx_currencies"] == ["USD"]
    assert "fx_observed_dates" not in json.dumps(res, default=str)
    # H-341 P2-C: 5 Jahre im Zeitraum, eines wegen des Devisenkurses nicht voll
    # belegt -- Grund ist der Devisenkurs, nicht «Zeitraum zu kurz».
    status = res["metrics_status"]
    assert status["reason_code"] == "BACKTEST_FX_RATE_MISSING"
    assert status["message"].startswith(
        "Kennzahlen gesperrt: nur 4 der 5 Kalenderjahre sind vollständig belegt, mindestens 5 "
        "sind nötig. Nicht vollständig: 2024 (Devisenkurs nicht erfasst, siehe Teiljahre).")
    assert not any(w.startswith("Zeitraum zu kurz") for w in res["warnings"])
    # H-341 P2-E: Endwert/Gesamtrendite mit fortgeschriebenem Kurs -> Hinweis an der Kennzahl.
    note = "Gesamtrendite und Endwert: Devisenkurs USD am 31.12.2024 nicht erfasst, verwendet ist der Kurs vom 30.12.2024."
    assert res["end_fx_carried"] == [{"currency": "USD", "date": "2024-12-31", "rate_date": "2024-12-30"}]
    for variant in ("rebalanced", "no_rebalance"):
        notes = res["soll"][variant]["metrics"]["metric_notes"]
        assert notes["total_return_bps"] == notes["end_value_rappen"] == note
    assert note in res["warnings"]


def _usd_fx(sf, days, skip):
    t = _now()
    with sf() as s:
        for i, d in enumerate(days):
            if d in skip:
                continue
            s.add(AssetClassFxHistory(id=str(uuid.uuid4()), currency="USD", price_date=d.isoformat(),
                                      rate_to_chf_x10000=9000 + i % 11, source="backfill:CHF=X",
                                      created_at=t, updated_at=t))
        s.commit()


def test_usd_mandate_with_usd_series_needs_no_fx_on_year_end(sf):
    """H-334 P2-2: ohne Umrechnung (Referenz = Notierungswaehrung) zaehlt ein
    fehlender Devisenkurs am Jahresende nicht."""
    days = _sessions("XNYS", date(2019, 12, 31), date(2024, 12, 31))
    _seed(sf, _random_walk(days, 78), source="backfill:URTH", currency="USD")
    _usd_fx(sf, days, {date(2022, 12, 30)})
    res = _run(sf, _mandate(sf, base_currency="USD", weights=BALANCED), resolution="daily")
    assert res["resolution_used"] == "daily" and res.get("blocked") is None
    assert res["period"]["full_calendar_years"] == 5 and res["partial_years"] == []
    assert res["period_dates"]["year_coverage"]["fx_currencies"] == []


def test_chf_mandate_with_usd_series_needs_fx_on_inner_year_end(sf):
    days = _sessions("XNYS", date(2019, 12, 31), date(2024, 12, 31))
    _seed(sf, _random_walk(days, 78), source="backfill:URTH", currency="USD")
    _usd_fx(sf, days, {date(2022, 12, 30)})
    res = _run(sf, _mandate(sf, weights=EQUITY_ONLY), resolution="daily")
    assert [(p["year"], p["reasons"]) for p in res["partial_years"]] == [
        (2022, ["fx_not_observed"]), (2023, ["fx_not_observed"])]
    assert res["period"]["full_calendar_years"] == 3
    assert res["metrics_status"]["message"].startswith(
        "Kennzahlen gesperrt: nur 3 der 5 Kalenderjahre sind vollständig belegt")


def test_venue_from_daily_source_and_declared_venue():
    from services.market_data.return_provenance import (
        KNOWN_TRADING_VENUES, series_trading_venue, source_with_trading_venue,
    )
    from services.trading_calendar import VENUES

    assert KNOWN_TRADING_VENUES == set(VENUES)
    assert series_trading_venue("daily:BIL") == "XNYS"  # H-334 P2-3
    assert series_trading_venue("daily:UNMAPPED") is None
    # Eigener Fonds: Handelsplatz beim Import erklaert (Provenienz der Kurszeile).
    declared = source_with_trading_venue("nav:CH0012345678", "xswx")
    assert declared == "nav:CH0012345678@XSWX"
    assert series_trading_venue(declared) == "XSWX"
    assert series_trading_venue("nav:CH0012345678@XHKG") is None  # Platz ohne Kalender
    assert series_trading_venue("backfill:URTH@XSWX") is None  # Widerspruch -> nicht belegt
    assert series_trading_venue("backfill:URTH@XNYS") == "XNYS"
    for bad in (("nav:X", "XHKG"), ("", "XSWX"), ("nav:X@XSWX", "XSWX")):
        with pytest.raises(ValueError):
            source_with_trading_venue(*bad)


def test_daily_refresh_source_counts_like_backfill(sf):
    res = _codex_case(sf, date(2024, 12, 31), source="daily:URTH")
    assert res["period"]["full_calendar_years"] == 5 and res["partial_years"] == []


def test_declared_venue_series_end_to_end(sf):
    days = _sessions("XSWX", date(2013, 12, 30), date(2018, 12, 28))
    _seed(sf, _random_walk(days, 2019), source="nav:CH0012345678@XSWX")
    res = _run(sf, _mandate(sf, weights=BALANCED), resolution="daily")
    assert res["period"]["full_calendar_years"] == 5
    assert res["period_dates"]["year_coverage"]["venues"] == {k: "XSWX" for k in KEYS}


@pytest.mark.parametrize("today,due,overdue", [
    (date(2027, 9, 30), False, False), (date(2027, 10, 1), True, False),
    (date(2027, 12, 31), True, False), (date(2028, 1, 4), True, True),
])
def test_calendar_maintenance_notice_from_october_first(today, due, overdue):
    """H-334 P2-4, H-359: eingefrorenes Datum, kein Bezug auf die Systemzeit.
    Faellig ab 1.10. des letzten bestaetigten Jahres (hier SIX 2027)."""
    from core.customer_terms import trading_calendar_maintenance_notice
    from services.trading_calendar import CALENDAR_CONFIRMED_THROUGH_YEAR, calendar_maintenance_status

    assert CALENDAR_CONFIRMED_THROUGH_YEAR == 2027  # Grenzjahr dieser Probe (SIX)
    status = calendar_maintenance_status(today)
    assert (status["confirmation_due"], status["overdue"], status["next_year"]) == (due, overdue, 2028)
    # C-H357-06: Xetra 2028 (Aenderungsvorbehalt) ist ab demselben Tag erneut abzugleichen.
    assert status["due_venues"] == (["XSWX", "XETR"] if due else [])
    notice = trading_calendar_maintenance_notice(status)
    if not due:
        assert notice is None
    elif overdue:
        assert notice == ("Handelskalender 2028 (SIX Swiss Exchange) nicht bestätigt: Backtests werten 2028 als "
                          "Teiljahr, bis der Kalender gemäss Jahrespflege-Checkliste bestätigt und ausgeliefert ist. "
                          "Handelskalender 2028 (Xetra) nicht erneut abgeglichen: Die Börse behält sich Änderungen "
                          "vor. Bis zum Abgleich gelten die Börsentage 2028 dieses Platzes als unbestimmt: "
                          "Backtests, die sie brauchen, sind gesperrt, und neue Tageskurse erhalten keinen "
                          "Beobachtungsstatus. Gemäss Jahrespflege-Checkliste gegen den veröffentlichten "
                          "Jahreskalender prüfen und ausliefern.")  # H-379 CIO-Entscheid: fail-closed
    else:
        assert notice == ("Handelskalender 2028 (SIX Swiss Exchange) bestätigen: bis 31.12.2027 gemäss "
                          "Jahrespflege-Checkliste prüfen und ausliefern, sonst gilt 2028 in Backtests als Teiljahr. "
                          "Handelskalender 2028 (Xetra) erneut abgleichen: Die Börse behält sich Änderungen vor; vor "
                          "dem ersten Einsatz 2028 bis 31.12.2027 gegen den veröffentlichten Jahreskalender prüfen "
                          "und ausliefern.")


def test_admin_status_and_app_show_the_calendar_notice():
    import inspect
    from pathlib import Path as _P

    from routers import system

    src = inspect.getsource(system.get_asset_class_prices_status)
    assert "calendar_maintenance_status(" in src and "trading_calendar_maintenance_notice(" in src
    assert 'f"Handelskalender: {maintenance}"' in src and 'f"Marktdaten: {legacy}"' in src
    js = (_P(__file__).resolve().parents[2] / "ares-desktop" / "frontend" / "ares-main-12.js").read_text("utf-8")
    body = js[js.index("function renderAdminAssetClassPriceStatus"):]
    body = body[: body.index("\nfunction ")]
    # Text nur als textContent (kein HTML-Einfuegepunkt, H-217-Ratsche).
    assert "payload.trading_calendar.notice" in body and "calEl.textContent = calNotice" in body  # H-345 N7: Ueberschrift vom Server
    doc = _P(__file__).resolve().parents[2] / "docs" / "HANDELSKALENDER_JAHRESPFLEGE.md"
    assert "CALENDAR_CONFIRMED_THROUGH_YEAR" in doc.read_text("utf-8")


def test_h341_metrics_block_cause_follows_the_reasons():
    """H-341 P2-C: Kalendergrund nur, wenn die Kalender-Teiljahre die
    Mindestdauer erreicht haetten; sonst Datenmangel; erst dann zu kurz."""
    from services.backtest_year_coverage import metrics_block_cause

    def cov(*years):
        return {"years": [{"year": y, "full": not r, "reasons": list(r)} for y, r in years]}

    full = [(y, ()) for y in (2020, 2021, 2022)]
    cal, fx, end = ("calendar_unknown",), ("fx_not_observed",), ("end_not_last_trading_day",)
    assert metrics_block_cause(cov(*full, (2023, cal), (2024, cal)), 3, 5)[0] == "calendar"
    cause, parts = metrics_block_cause(cov(*full, (2023, cal), (2024, fx)), 3, 5)
    assert cause == "incomplete" and [p["year"] for p in parts] == [2023, 2024]
    assert metrics_block_cause(cov(*full, (2023, cal)), 3, 5)[0] == "too_short"
    # Angebrochenes letztes Jahr ist der Rand des Zeitraums, kein Datenmangel.
    assert metrics_block_cause(cov(*full, (2023, ()), (2024, end)), 4, 5)[0] == "too_short"
    assert metrics_block_cause(cov(*full, (2023, end), (2024, ())), 4, 5)[0] == "incomplete"


def test_h341_calendar_text_names_count_and_reason():
    from core.customer_terms import trading_calendar_missing_text

    one = trading_calendar_missing_text(
        [{"year": 2024, "reasons": ["calendar_unknown"], "series_without_calendar": ["equities"]}], 4, 5)
    assert "ist der Handelskalender von einer Kursreihe (Aktien) nicht hinterlegt" in one
    dis = trading_calendar_missing_text([{"year": 2024, "reasons": ["venues_disagree"]}], 4, 5)
    assert "Für 2024 schliessen die Handelsplätze der Kursreihen das Jahr an verschiedenen Tagen" in dis
    unconf = trading_calendar_missing_text([{"year": 2027, "reasons": ["calendar_not_confirmed"]}], 4, 5)
    assert "Für 2027 ist der Handelskalender noch nicht bestätigt" in unconf
    for text in (one, dis, unconf):
        assert not any(t in text for t in ("XNYS", "XSWX", "calendar_", "ares-trading-calendar"))


def test_h341_one_venue_resolver_and_malformed_declarations():
    """H-341 P2-A: ein Aufloeser; Erklaerung gegen das Hinterlegte geprueft,
    leere Quelle oder mehrere «@» sind nicht belegt."""
    from services.market_data.return_provenance import series_trading_venue, symbol_trading_venue

    assert series_trading_venue("backfill:URTH@XSWX") is None
    assert series_trading_venue("@XSWX") is None
    assert series_trading_venue("nav:A@B@XSWX") is None
    assert series_trading_venue("nav:A@") is None
    assert series_trading_venue("backfill:URTH") == symbol_trading_venue("URTH") == "XNYS"
    assert series_trading_venue("daily:URTH:price_return") == "XNYS"


def test_h341_fund_valuation_calendar_declaration():
    """H-341 P2-B: eigener Fonds mit Bewertungskalender statt Boersenplatz;
    L(Y) folgt dem Bewertungskalender (Bewertung per 31.12.)."""
    from services.market_data.return_provenance import series_trading_venue, source_with_trading_venue
    from services.trading_calendar import (
        VALUATION_CALENDAR_DAYS, is_known_calendar, is_trading_day, last_trading_day,
        valuation_calendar_with_year_end,
    )

    six_dec31 = valuation_calendar_with_year_end("XSWX")
    assert six_dec31 == "NAV-CAL:XSWX+DEC31"
    for cal in (VALUATION_CALENDAR_DAYS, six_dec31):
        src = source_with_trading_venue("nav:CH0012345678", cal, reference=FUND_REFERENCE,
                                        valid_from=date(2015, 1, 1))
        assert series_trading_venue(src) == cal
        assert last_trading_day(cal, 2022) == date(2022, 12, 31)  # Samstag
    assert is_trading_day(six_dec31, date(2022, 12, 31)) is True
    assert is_trading_day(six_dec31, date(2022, 12, 30)) is True
    assert is_trading_day(six_dec31, date(2022, 12, 26)) is False  # SIX geschlossen
    assert is_trading_day(VALUATION_CALENDAR_DAYS, date(2022, 12, 25)) is True
    for bad in ("NAV-CAL:XHKG+DEC31", "NAV-CAL:", "NAV-CAL:XSWX", "NAV-CAL:CALENDAR_DAYS+DEC31"):
        assert not is_known_calendar(bad)
        assert series_trading_venue(f"nav:CH0012345678@{bad}") is None
        with pytest.raises(ValueError):
            source_with_trading_venue("nav:CH0012345678", bad)
    with pytest.raises(ValueError):
        valuation_calendar_with_year_end("XHKG")


def test_h341_fund_with_valuation_on_december_31_counts_full_years(sf):
    """Ein CH-Fonds mit NAV per 31.12. (auch am Wochenende): volle Jahre nach
    seinem Bewertungskalender; nach dem SIX-Kalender waeren sie Teiljahre."""
    days = sorted(set(_sessions("XSWX", date(2018, 1, 1), date(2022, 12, 30)))
                  | {date(y, 12, 31) for y in range(2017, 2023)})
    _seed(sf, _random_walk(days, 3141), source=_nav_source("CH0012345678", "NAV-CAL:XSWX+DEC31"))
    res = _run(sf, _mandate(sf, weights=BALANCED), resolution="daily")
    assert res["period"]["full_calendar_years"] == 5 and res["partial_years"] == []
    assert res["period_dates"]["year_coverage"]["venues"] == {k: "NAV-CAL:XSWX+DEC31" for k in KEYS}


FUND_REFERENCE = "Fondsvertrag § 18 Ziff. 2 (Bewertung per 31.12.)"


def _nav_source(isin, calendar, valid_from=date(2015, 1, 1)):
    from services.market_data.return_provenance import source_with_trading_venue

    return source_with_trading_venue(f"nav:{isin}", calendar, reference=FUND_REFERENCE, valid_from=valid_from)


def test_h345_n4_one_resolver_for_writing_and_reading():
    """H-345 N4: eine automatisch abgerufene Reihe hat ihren Kalender nur aus
    dem Katalog. Eine Angabe ohne Katalogeintrag oder im Widerspruch dazu ist
    nicht belegt und wird beim Schreiben abgelehnt -- derselbe Aufloeser."""
    from services.market_data.return_provenance import (
        SeriesCalendar, series_calendar, series_trading_venue, source_with_trading_venue,
    )

    for bad in ("backfill:^SSMI@XNYS", "backfill:^SSMI@NAV-CAL:XSWX+DEC31", "backfill:URTH@XSWX",
                "backfill:URTH@NAV-CAL:XSWX+DEC31", "daily:URTH@XLON", "backfill:URTH@XNYS;ab=2020-01-01"):
        assert series_trading_venue(bad) is None, bad
    assert series_trading_venue("backfill:URTH@XNYS") == "XNYS"
    for source, cal in (("backfill:^SSMI", "XNYS"), ("backfill:URTH", "XSWX"),
                        ("backfill:URTH", "NAV-CAL:XSWX+DEC31"), ("daily:URTH", "XLON")):
        with pytest.raises(ValueError):
            source_with_trading_venue(source, cal)
    assert source_with_trading_venue("backfill:URTH", "xnys") == "backfill:URTH@XNYS"
    assert series_calendar("nav:CH1@XSWX") == SeriesCalendar("XSWX")
    with pytest.raises(ValueError):  # Fundstelle nur beim Bewertungskalender
        source_with_trading_venue("nav:CH1", "XSWX", reference="Fondsvertrag", valid_from=date(2020, 1, 1))


def test_h345_n6_valuation_calendar_needs_reference_and_valid_from():
    """H-345 N6: ein Bewertungskalender traegt Fundstelle und Gueltig-ab;
    ohne eines davon ist er nicht belegt (Schreiben und Lesen)."""
    from services.market_data.return_provenance import (
        SeriesCalendar, series_calendar, source_with_trading_venue,
    )

    src = source_with_trading_venue("nav:CH1", "NAV-CAL:XSWX+DEC31", reference="Fondsvertrag § 18; Ziff. 2=a",
                                    valid_from=date(2019, 7, 1))
    assert series_calendar(src) == SeriesCalendar("NAV-CAL:XSWX+DEC31", "Fondsvertrag § 18; Ziff. 2=a",
                                                  date(2019, 7, 1))
    for ref, since in ((None, date(2019, 7, 1)), ("  ", date(2019, 7, 1)), ("Fondsvertrag", None),
                       ("Fondsvertrag", "2019-07-01")):
        with pytest.raises(ValueError):
            source_with_trading_venue("nav:CH1", "NAV-CAL:XSWX+DEC31", reference=ref, valid_from=since)
    base = "nav:CH1@NAV-CAL:XSWX+DEC31"
    for bad in (base, f"{base};fundstelle=FV", f"{base};ab=2019-07-01", f"{base};fundstelle=;ab=2019-07-01",
                f"{base};fundstelle=FV;ab=2019-13-01", f"{base};fundstelle=FV;ab=2019-07-01;ab=2019-07-01",
                f"{base};fundstelle=FV;ab=2019-07-01;x=1", f"{base};fundstelle=FV;fundstelle=FW"):
        assert series_calendar(bad) is None, bad
    assert series_calendar(f"{base};ab=2019-07-01;fundstelle=FV") == SeriesCalendar(
        "NAV-CAL:XSWX+DEC31", "FV", date(2019, 7, 1))


def _mixed_fund_and_six(sf, *, bond_dec31=None, valid_from=date(2015, 1, 1)):
    """Aktien = eigener Fonds mit Bewertung per 31.12. (NAV-CAL:XSWX+DEC31),
    die uebrigen vier Klassen SIX-Reihen (L(Y) = letzter SIX-Handelstag)."""
    six = _sessions("XSWX", date(2017, 12, 29), date(2022, 12, 30))
    fund_days = sorted(set(six) | {date(y, 12, 31) for y in range(2017, 2023)})
    fund = _random_walk(fund_days, 2718)
    rest = _random_walk(six, 1618)
    if bond_dec31 is not None:
        rest["Obligationen"]["2022-12-31"] = rest["Obligationen"]["2022-12-30"] + bond_dec31
    _seed(sf, {"Aktien": fund["Aktien"]}, source=_nav_source("CH0012345678", "NAV-CAL:XSWX+DEC31", valid_from))
    _seed(sf, {de: rest[de] for de in DE if de != "Aktien"}, source="nav:CH0099999999@XSWX")
    return fund["Aktien"], rest


def test_h345_n6_fund_on_december_31_next_to_six_series_counts_full_years(sf):
    """H-345 N6: ein NAV-Fonds per 31.12. neben SIX-Reihen sperrt nicht
    pauschal. Jede Reihe wird an ihrem eigenen letzten Handelstag bewertet:
    der Fonds am 31.12., die SIX-Reihen am letzten SIX-Handelstag (30.12.)."""
    from services.backtest_data import load_daily_returns_series

    fund, rest = _mixed_fund_and_six(sf)
    res = _run(sf, _mandate(sf, weights=BALANCED), resolution="daily", start_year=2018, end_year=2022)
    assert res["period"]["full_calendar_years"] == 5 and res["partial_years"] == []
    cov = res["period_dates"]["year_coverage"]
    y2022 = next(y for y in cov["years"] if y["year"] == 2022)
    assert y2022["series_year_end"] == {"alternatives": "2022-12-30", "bonds": "2022-12-30",
                                        "equities": "2022-12-31", "liquidity": "2022-12-30",
                                        "real_estate": "2022-12-30"}
    assert (y2022["from_date"], y2022["to_date"]) == ("2021-12-31", "2022-12-31")
    # Unabhaengige Gegenrechnung: die verketteten Tagesrenditen 2022 ergeben je
    # Reihe genau Kurs(eigenes L(2022)) / Kurs(eigenes L(2021)).
    with sf() as s:
        _anchor, series, meta = load_daily_returns_series(s, 2018, 2022)
    assert meta["year_end_valuation"]["2022"]["bonds"] == "2022-12-30"
    assert meta["year_end_conflicts"] == {}
    growth = {k: Fraction(1) for k in KEYS}
    for d, rets in series:
        if d.year == 2022:
            for k in KEYS:
                growth[k] *= 1 + Fraction(rets[k]) / 10000
    expect = {"equities": Fraction(fund["2022-12-31"], fund["2021-12-31"]),
              "bonds": Fraction(rest["Obligationen"]["2022-12-30"], rest["Obligationen"]["2021-12-30"])}
    for k, ratio in expect.items():
        assert abs(float(growth[k] - ratio)) < 1e-9, k


@pytest.mark.parametrize("move,full", [(0, 5), (37, 4)])
def test_h345_n6_other_price_after_own_year_end_is_a_conflict(sf, move, full):
    """Kurs einer SIX-Reihe am geschlossenen 31.12.: gleicher Kurs wie am
    letzten Handelstag -> ohne Wirkung; abweichender Kurs -> Widerspruch, das
    Jahr wird Teiljahr (nichts gewaehlt)."""
    _mixed_fund_and_six(sf, bond_dec31=move)
    res = _run(sf, _mandate(sf, weights=BALANCED), resolution="daily", start_year=2018, end_year=2022)
    assert res["period"]["full_calendar_years"] == full
    if move:
        part = res["partial_years"][0]
        assert part["year"] == 2022 and "year_end_price_conflict" in part["reasons"]
        assert part["year_end_conflicts"] == ["bonds"]
        note = next(w for w in res["warnings"] if w.startswith("Teiljahre:"))
        assert "Kurs einer Kursreihe (Obligationen) nach ihrem letzten Handelstag weicht ab" in note


def test_h345_n6_valuation_calendar_counts_only_from_valid_from(sf):
    """Gueltig ab 1.1.2020: Basis 31.12.2019 liegt davor -> 2018-2020 sind
    keine vollen Jahre (Grund genannt), 2021 und 2022 schon."""
    _mixed_fund_and_six(sf, valid_from=date(2020, 1, 1))
    res = _run(sf, _mandate(sf, weights=BALANCED), resolution="daily", start_year=2018, end_year=2022)
    cov = res["period_dates"]["year_coverage"]
    assert [y["year"] for y in cov["years"] if y["full"]] == [2021, 2022]
    assert {y["year"]: y["reasons"] for y in cov["years"] if not y["full"]} == {
        2018: ["calendar_not_valid"], 2019: ["calendar_not_valid"], 2020: ["calendar_not_valid"]}
    assert "gilt der Bewertungskalender eines Fonds noch nicht" in res["metrics_status"]["message"]


@pytest.mark.parametrize("phantom_moves,full", [(False, 5), (True, 3)])
def test_h341_daily_bars_on_closed_days_are_ignored_when_flat(sf, phantom_moves, full):
    """H-341 P1-1 im Tagesmodus: Anbieter fuehren den SMI am geschlossenen 24.
    und 31.12. mit dem Vortageskurs. Solche Tage sind keine Handelstage (entfernt
    und vermerkt); bewegt sich der Kurs dort, bleibt der Tag und das Jahr ist
    ein Teiljahr (hier 2020 Ende und 2021 Basis)."""
    days = _sessions("XSWX", date(2017, 12, 29), date(2022, 12, 30))
    prices = _random_walk(days, 4242)
    phantoms = [date(y, 12, 31) for y in (2018, 2019, 2020) if date(y, 12, 31).weekday() < 5]
    phantoms += [date(y, 12, 24) for y in (2018, 2019) if date(y, 12, 24).weekday() < 5]
    for ph in phantoms:
        prev = max(d for d in days if d < ph).isoformat()
        for i, series in enumerate(prices.values()):
            moved = phantom_moves and ph == date(2020, 12, 31) and i == 0
            series[ph.isoformat()] = series[prev] + (7 if moved else 0)
    _seed(sf, prices, source="nav:CH0012345678@XSWX")
    res = _run(sf, _mandate(sf, weights=BALANCED), resolution="daily", start_year=2018, end_year=2022)
    assert res["period"]["full_calendar_years"] == full
    ignored = res["period_dates"]["non_session_dates_ignored"]
    expected = sorted(d.isoformat() for d in phantoms if not (phantom_moves and d == date(2020, 12, 31)))
    assert ignored == expected



def test_h341_pdf_shows_carried_fx_note_at_total_return_and_end_value(sf):
    """H-341 P2-E im PDF: Fussnote «¹» an Gesamtrendite und Endwert."""
    import io

    from pypdf import PdfReader

    from models.mandates import Mandate
    from routers.pdf_reports import _build_backtest_data
    from services.pdf.base import PDFContext
    from services.pdf.reportlab_renderer import ReportLabRenderer

    days = _sessions("XNYS", date(2019, 12, 31), date(2024, 12, 31))
    _seed(sf, _random_walk(days, 318), source="backfill:URTH", currency="USD")
    _usd_fx(sf, days, {date(2024, 12, 31)})
    mid = _mandate(sf, weights=EQUITY_ONLY)
    with sf() as s:
        data = _build_backtest_data(s.get(Mandate, mid), s, start_year=None, end_year=None,
                                    benchmark_weights_bps=None, resolution="daily")
    ctx = PDFContext(mandate_name="T", advisor_name="A", report_date=date(2026, 12, 27),
                     base_currency="CHF", mandate_type="Anlageberatung", jurisdiction="CH")
    pdf = ReportLabRenderer().render_backtest(ctx, data)
    text = " ".join(" ".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(pdf)).pages).split())
    assert "Gesamtrendite ¹" in text and "Endwert ¹" in text
    assert ("¹ Gesamtrendite und Endwert: Devisenkurs USD am 31.12.2024 nicht erfasst, verwendet ist "
            "der Kurs vom 30.12.2024.") in text
    assert not any(code in text for code in ("XNYS", "fx_not_observed", "calendar_"))


FRONTEND = Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend"
_APP_STUBS = """
function escapeHtml(s){return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');}
function fmtPct(x,d){return (Number(x)/100).toFixed(d==null?1:d)+' %';}
function fmtSignedPct(x,d){var t=fmtPct(x,d);return Number(x)>0?'+'+t:t;}
function fmtSharpe(x){return Number(x).toFixed(2);} function fmtNumber(x,d){return Number(x).toFixed(d);}
function formatRappen(r,c){return (c||'CHF')+' '+(Number(r)/100).toFixed(0);}
function aaSharpeLabel(){return 'Sharpe-Ratio';} function sollColor(){return '#36c';}
function btBenchmarkColor(){return '#c63';}
"""


def _app_metrics_table(data, screenshot=None):
    """Echte App-Funktionen (backtest-view.js und btRenderMetricsTable aus
    ares-main-12.js) im Browser mit dem echten Backend-Ergebnis."""
    sync_api = pytest.importorskip("playwright.sync_api", reason="Playwright fehlt; Pflichtlauf im CI")
    main = (FRONTEND / "ares-main-12.js").read_text(encoding="utf-8")
    start = main.index("function btRenderMetricsTable(")
    render = main[start: main.index("\n}\n", start) + 3]
    html = ("<html><body><div id='bt-metrics-table'></div><script>" + _APP_STUBS
            + (FRONTEND / "backtest-view.js").read_text(encoding="utf-8") + "\n" + render + "</script></body></html>")
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 900, "height": 520})
            page.set_content(html)
            page.evaluate("d => btRenderMetricsTable(d, true, false)", data)
            if screenshot:
                page.screenshot(path=screenshot, full_page=True)
            return page.evaluate("""() => ({
                labels: Array.from(document.querySelectorAll('#bt-metrics-table tbody tr td:first-child'))
                    .map(td => td.textContent),
                notes: Array.from(document.querySelectorAll('#bt-metrics-table .bt-fx-carried-note'))
                    .map(n => n.textContent)})""")
        finally:
            browser.close()


@pytest.mark.parametrize("carried", [True, False])
def test_h345_n5_app_marks_total_return_and_end_value_with_carried_fx(sf, carried):
    """H-345 N5: in der App das Zeichen ¹ an Gesamtrendite und Endwert plus
    Fussnote, Text vom Backend (metric_notes) -- wie im PDF. Ohne
    fortgeschriebenen Kurs kein Zeichen."""
    import os

    days = _sessions("XNYS", date(2019, 12, 31), date(2024, 12, 31))
    _seed(sf, _random_walk(days, 318), source="backfill:URTH", currency="USD")
    _usd_fx(sf, days, {date(2024, 12, 31)} if carried else set())
    res = _run(sf, _mandate(sf, weights=EQUITY_ONLY), resolution="daily")
    shot = os.environ.get("H345_APP_SHOT")
    got = _app_metrics_table(res, screenshot=f"{shot}_{int(carried)}.png" if shot else None)
    marked = [label for label in got["labels"] if label.endswith(" ¹")]
    if carried:
        assert marked == ["Gesamtrendite ¹", "Endwert ¹"]
        assert got["notes"] == ["¹ Gesamtrendite und Endwert: Devisenkurs USD am 31.12.2024 nicht erfasst, "
                                "verwendet ist der Kurs vom 30.12.2024."]
    else:
        assert marked == [] and got["notes"] == []
    assert "Gesamtrendite" in " ".join(got["labels"])
