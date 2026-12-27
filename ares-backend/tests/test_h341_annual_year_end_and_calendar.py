"""H-341 (Pruefer A1179): Jahresmodus und Handelskalender auf echten Daten.

P1-1: Massgeblich ist der Kurs AM letzten Handelstag L(Y), per Datum, nicht
die letzte Bar des Jahres. Anbieter fuehren den SMI am geschlossenen 24. und
31.12. mit Volumen 0 und dem Vortageskurs (echte Kurse unten); das sperrte
2008-2010. Solche Bars werden ignoriert und vermerkt; weicht ihr Kurs ab,
widerspricht die Quelle dem Kalender (``RETURN_NON_SESSION_BAR_CONFLICT``).

P1-2: Der Kalender ist Voraussetzung, keine Rangfolge; nie eine Reihe anderer
Waehrung oder Absicherung als Ersatz (AGGG.L in USD fuer «CHF gehedgt»).

P2-D: automatisch abgerufene Jahreszeilen ohne Kalendernachweis sperren.

Kalender: NYSE und LSE ab 1985, SIX ab 1996 (vorher kein Primaerbeleg).
"""
from __future__ import annotations

import json
from datetime import date as Date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from models.snapshots import AssetClassAnnualReturn
from services.market_data.annual_returns_backfill import backfill_annual_returns
from services.market_data.sub_asset_backfill import backfill_sub_asset_annual_returns
from tests.test_d1_12_annual_calendar_year_end import _Agg, sf  # noqa: F401

# Echte Tagesschlusskurse SMI (Kursindex) 20.-31.12.2007-2010, Abruf des
# Pruefers A1179 (C:/tmp/a1179-probe/yahoo_bars.json). 24.12. und 31.12. sind
# an der SIX geschlossen; der Anbieter fuehrt sie mit dem Vortageskurs.
SMI_DECEMBER = [
    ("2007-12-20", "8402.80"), ("2007-12-21", "8468.40"), ("2007-12-27", "8518.20"),
    ("2007-12-28", "8484.50"),
    ("2008-12-22", "5419.52"), ("2008-12-23", "5399.58"), ("2008-12-24", "5399.58"),
    ("2008-12-29", "5464.96"), ("2008-12-30", "5534.53"), ("2008-12-31", "5534.53"),
    ("2009-12-21", "6504.44"), ("2009-12-22", "6582.90"), ("2009-12-23", "6579.98"),
    ("2009-12-24", "6579.98"), ("2009-12-28", "6591.01"), ("2009-12-29", "6608.52"),
    ("2009-12-30", "6545.91"), ("2009-12-31", "6545.91"),
    ("2010-12-20", "6521.25"), ("2010-12-21", "6558.17"), ("2010-12-22", "6553.70"),
    ("2010-12-23", "6599.43"), ("2010-12-27", "6568.21"), ("2010-12-28", "6569.06"),
    ("2010-12-29", "6566.65"), ("2010-12-30", "6436.04"),
]
PHANTOMS = {"2008-12-24", "2008-12-31", "2009-12-24", "2009-12-31"}


def _smi_bars(overrides=None):
    out = []
    for d, v in SMI_DECEMBER:
        v = (overrides or {}).get(d, v)
        out.append(SimpleNamespace(date=Date.fromisoformat(d), close=Decimal(v), adjusted_close=Decimal(v),
                                   currency="CHF", volume=0 if d in PHANTOMS else 1000))
    return out


class _Prov:
    name = "yfinance"

    def __init__(self, bars):
        self._bars = bars

    def get_history(self, symbol, start, end):
        return list(self._bars)


def _bps(curr, prev):
    return int(round(float(Decimal(curr) / Decimal(prev) - 1) * 10000))


def test_real_smi_2008_to_2010_return_from_last_trading_day(sf):  # noqa: F811
    with sf() as s:
        res = backfill_sub_asset_annual_returns(
            s, SimpleNamespace(providers=[_Prov(_smi_bars())]), from_year=2008, to_year=2010,
            sub_asset_keys=["Aktien_CH_Large"], as_of=Date(2026, 12, 27))
        s.commit()
        rows = {r.year: r for r in s.query(AssetClassAnnualReturn)}
    assert res["errors"] == [] and sorted(rows) == [2008, 2009, 2010]
    # Kursindex (Kursrendite, PR), Basis/Ende am 28.12.2007, 30.12.2008,
    # 30.12.2009, 30.12.2010 (L(Y) der SIX).
    assert rows[2008].return_bps == _bps("5534.53", "8484.50") == -3477
    assert rows[2009].return_bps == _bps("6545.91", "5534.53")
    assert rows[2010].return_bps == _bps("6436.04", "6545.91")
    assert {(r.trading_venue, r.return_basis) for r in rows.values()} == {("XSWX", "PR")}
    ignored = {(i["date"], i["same_as_date"], i["volume"]) for i in res["non_session_bars_ignored"]}
    assert ignored == {("2008-12-24", "2008-12-23", 0), ("2008-12-31", "2008-12-30", 0),
                       ("2009-12-24", "2009-12-23", 0), ("2009-12-31", "2009-12-30", 0)}
    assert {i["code"] for i in res["non_session_bars_ignored"]} == {"RETURN_NON_SESSION_BAR_IGNORED"}


def test_real_smi_in_annual_mode(sf):  # noqa: F811
    with sf() as s:
        res = backfill_annual_returns(s, _Agg(_smi_bars()), from_year=2008, to_year=2010,
                                      symbol_map={"Aktien": "^SSMI"}, as_of=Date(2026, 12, 27))
        s.commit()
        rows = {r.year: r.return_bps for r in s.query(AssetClassAnnualReturn)}
    assert res["errors"] == []
    assert rows == {2008: _bps("5534.53", "8484.50"), 2009: _bps("6545.91", "5534.53"),
                    2010: _bps("6436.04", "6545.91")}
    assert len(res["non_session_bars_ignored"]) == 4


def test_bar_on_closed_day_with_other_price_is_a_conflict(sf):  # noqa: F811
    with sf() as s:
        res = backfill_annual_returns(s, _Agg(_smi_bars({"2008-12-31": "5600.00"})), from_year=2008,
                                      to_year=2010, symbol_map={"Aktien": "^SSMI"}, as_of=Date(2026, 12, 27))
        s.commit()
        years = sorted(r.year for r in s.query(AssetClassAnnualReturn))
    assert years == [2010]  # 2008 (Ende) und 2009 (Basis) gesperrt
    conflict = [e for e in res["errors"] if e["code"] == "RETURN_NON_SESSION_BAR_CONFLICT"]
    assert [(e["year"], e["year_end_of"], e["date"]) for e in conflict] == [
        (2008, 2008, "2008-12-31"), (2009, 2008, "2008-12-31")]
    assert conflict[0]["reason"] == (
        "Kein Jahresendkurs 2008: die Quelle führt am 31.12.2008 einen Kurs, obwohl SIX Swiss Exchange "
        "geschlossen ist, und er weicht vom Kurs des Handelstags 30.12.2008 ab; keine Jahresrendite "
        "gespeichert (Quelle prüfen).")


# H-341 P1-2: Waehrung und Absicherung je Katalogzeile (None = wie die Klasse).
EXPECTED_MISMATCH = {("yfinance", "AGGG.L"): "USD gehedgt", ("bloomberg", "LPX50TR Index"): "EUR"}


def test_every_catalog_series_matches_currency_and_hedging_of_its_class():
    from services.market_data.symbol_catalog import (
        SUB_ASSET_CATALOG, series_currency_label, series_matches_sub_asset,
    )

    mismatch = {}
    for sub in SUB_ASSET_CATALOG.values():
        for ps in sub.provider_symbols:
            if not series_matches_sub_asset(ps, sub):
                mismatch[(ps.provider, ps.symbol)] = series_currency_label(ps, sub)
    assert mismatch == EXPECTED_MISMATCH
    hedged = SUB_ASSET_CATALOG["Obligationen_Welt_IG_HedgedCHF"]
    assert series_currency_label(None, hedged) == "CHF gehedgt"
    agg = next(ps for ps in hedged.provider_symbols if ps.symbol == "AGGG.L")
    assert (agg.data_starts, agg.currency) == (2017, "USD")


def test_usd_series_is_never_stored_as_chf_hedged(sf):  # noqa: F811
    bars = [(Date(2022, 12, 30), "100"), (Date(2023, 12, 29), "104")]
    prov = _Prov([SimpleNamespace(date=d, close=Decimal(v), adjusted_close=Decimal(v)) for d, v in bars])
    with sf() as s:
        res = backfill_sub_asset_annual_returns(s, SimpleNamespace(providers=[prov]), from_year=2023,
                                                to_year=2023, sub_asset_keys=["Obligationen_Welt_IG_HedgedCHF"],
                                                as_of=Date(2026, 12, 27))
        s.commit()
        assert s.query(AssetClassAnnualReturn).count() == 0
    codes = [(e.get("code"), e.get("symbol")) for e in res["errors"]]
    assert ("RETURN_SERIES_CURRENCY_MISMATCH", "AGGG.L") in codes
    reason = next(e["reason"] for e in res["errors"] if e.get("symbol") == "AGGG.L")
    assert reason == ("Reihe AGGG.L lautet auf USD gehedgt, die Anlageklasse auf CHF gehedgt; sie wird nie "
                      "als Ersatz verwendet.")


def test_index_without_calendar_blocks_instead_of_switching(sf):  # noqa: F811
    """Indexanbieter aktiv: MSCI-EM-Index (ohne belegten Indexkalender) bleibt
    die Wahl und sperrt; der ETF wird nicht still als Ersatz genommen."""
    bars = [SimpleNamespace(date=d, close=Decimal(v), adjusted_close=Decimal(v))
            for d, v in ((Date(2023, 12, 29), "100"), (Date(2024, 12, 31), "105"))]
    yf, bb = _Prov(bars), _Prov(bars)
    bb.name = "bloomberg"
    with sf() as s:
        res = backfill_sub_asset_annual_returns(s, SimpleNamespace(providers=[yf, bb]), from_year=2024,
                                                to_year=2024, sub_asset_keys=["Aktien_EM"],
                                                as_of=Date(2026, 12, 27))
        assert s.query(AssetClassAnnualReturn).count() == 0
    assert [(e["code"], e["symbol"]) for e in res["errors"]] == [("RETURN_TRADING_CALENDAR_MISSING", "MXEF Index")]


# H-341: letzte Handelstage 1985-2026, einmal mit exchange_calendars 4.13.4
# erzeugt (Pruefer A1179, C:/tmp/a1179-probe/oracle_cal.json; Quelle auch
# pandas_market_calendars, beide gleich). Keine Laufzeitabhaengigkeit.
LAST_TRADING_DAYS = {
    "XNYS": "1985:12-31 1986:12-31 1987:12-31 1988:12-30 1989:12-29 1990:12-31 1991:12-31 1992:12-31 "
            "1993:12-31 1994:12-30 1995:12-29 1996:12-31 1997:12-31 1998:12-31 1999:12-31 2000:12-29 "
            "2001:12-31 2002:12-31 2003:12-31 2004:12-31 2005:12-30 2006:12-29 2007:12-31 2008:12-31 "
            "2009:12-31 2010:12-31 2011:12-30 2012:12-31 2013:12-31 2014:12-31 2015:12-31 2016:12-30 "
            "2017:12-29 2018:12-31 2019:12-31 2020:12-31 2021:12-31 2022:12-30 2023:12-29 2024:12-31 "
            "2025:12-31 2026:12-31",
    "XLON": "1985:12-31 1986:12-31 1987:12-31 1988:12-30 1989:12-29 1990:12-31 1991:12-31 1992:12-31 "
            "1993:12-31 1994:12-30 1995:12-29 1996:12-31 1997:12-31 1998:12-31 1999:12-30 2000:12-29 "
            "2001:12-31 2002:12-31 2003:12-31 2004:12-31 2005:12-30 2006:12-29 2007:12-31 2008:12-31 "
            "2009:12-31 2010:12-31 2011:12-30 2012:12-31 2013:12-31 2014:12-31 2015:12-31 2016:12-30 "
            "2017:12-29 2018:12-31 2019:12-31 2020:12-31 2021:12-31 2022:12-30 2023:12-29 2024:12-31 "
            "2025:12-31 2026:12-31",
    "XSWX": "1996:12-30 1997:12-30 1998:12-30 1999:12-30 2000:12-29 2001:12-28 2002:12-30 2003:12-30 "
            "2004:12-30 2005:12-30 2006:12-29 2007:12-28 2008:12-30 2009:12-30 2010:12-30 2011:12-30 "
            "2012:12-28 2013:12-30 2014:12-30 2015:12-30 2016:12-30 2017:12-29 2018:12-28 2019:12-30 "
            "2020:12-30 2021:12-30 2022:12-30 2023:12-29 2024:12-30 2025:12-30 2026:12-30",
    "XETR": "2000:12-29 2001:12-28 2002:12-30 2003:12-30 2004:12-30 2005:12-30 2006:12-29 2007:12-28 "
            "2008:12-30 2009:12-30 2010:12-30 2011:12-30 2012:12-28 2013:12-30 2014:12-30 2015:12-30 "
            "2016:12-30 2017:12-29 2018:12-28 2019:12-30 2020:12-30 2021:12-30 2022:12-30 2023:12-29 "
            "2024:12-30 2025:12-30 2026:12-30",
}


@pytest.mark.parametrize("venue", sorted(LAST_TRADING_DAYS))
def test_last_trading_day_reference_table(venue):
    from services.trading_calendar import last_trading_day

    for item in LAST_TRADING_DAYS[venue].split():
        year, md = item.split(":")
        assert last_trading_day(venue, int(year)) == Date.fromisoformat(f"{year}-{md}"), (venue, year)


@pytest.mark.parametrize("venue", ["XNYS", "XLON", "XSWX"])
def test_calendar_1985_1999_equals_two_references_day_by_day(venue):
    from services.trading_calendar import CALENDAR_FIRST_YEAR_BY_VENUE, venue_holidays

    fixture = Path(__file__).parent / "fixtures" / "trading_calendar_reference_1985_1999.json"
    ref = set(json.loads(fixture.read_text(encoding="utf-8"))["closed_weekdays"][venue])
    first = CALENDAR_FIRST_YEAR_BY_VENUE[venue]
    mine = {d.isoformat() for y in range(first, 2000) for d in venue_holidays(venue, y)}
    assert mine == {d for d in ref if int(d[:4]) >= first}


def test_calendar_start_years_and_special_days():
    from services.trading_calendar import is_trading_day, last_trading_day, venue_holidays

    assert venue_holidays("XSWX", 1995) is None and last_trading_day("XSWX", 1995) is None  # kein Primaerbeleg
    assert venue_holidays("XNYS", 1984) is None and venue_holidays("XLON", 1984) is None
    assert venue_holidays("XETR", 1999) is None
    assert is_trading_day("XNYS", Date(1997, 1, 20)) is True  # MLK erst ab 1998 geschlossen
    assert is_trading_day("XNYS", Date(1998, 1, 19)) is False
    assert is_trading_day("XNYS", Date(1985, 9, 27)) is False  # Hurrikan Gloria
    assert is_trading_day("XNYS", Date(1994, 4, 27)) is False  # Staatstrauer Nixon
    assert is_trading_day("XLON", Date(1995, 5, 1)) is True  # VE-Day: auf den 8.5. verschoben
    assert is_trading_day("XLON", Date(1995, 5, 8)) is False
    assert is_trading_day("XLON", Date(1999, 12, 31)) is False  # Jahrtausendwechsel


def test_annual_row_without_calendar_proof_blocks_the_backtest(sf):  # noqa: F811
    """H-341 P2-D: automatisch abgerufene Zeile ohne Kalendernachweis (vor D1-12)
    -> Backtest gesperrt mit Grund; erfasste Zeilen (Quelle admin) nicht."""
    from tests.test_h292_bt01_backtest_fx import _annual, _mandate, _run

    keys = ("Aktien", "Obligationen", "Immobilien", "Liquiditaet", "Alternative")
    for y in range(2015, 2025):
        for de in keys:
            legacy = de == "Aktien" and y >= 2023
            _annual(sf, y, {de: 300}, currency="CHF", source="backfill:URTH" if legacy else "admin",
                    calendar_version=None)
    res = _run(sf, _mandate(sf), start_year=2015, end_year=2024)
    blocked = res["blocked"]
    assert blocked["reason_code"] == "BACKTEST_YEAR_END_UNPROVEN"
    assert blocked["message"] == (
        "Backtest gesperrt: Die Jahresrenditen Aktien 2023–2024 wurden automatisch abgerufen, bevor der "
        "Jahresendkurs am letzten Handelstag nachgewiesen wurde; sie sind nicht belegt. Bitte in der "
        "Administration die Jahresrenditen mit «überschreiben» neu laden.")
    assert res.get("soll") is None


def test_admin_status_names_unproven_rows(sf):  # noqa: F811
    """H-341 P2-D: die Admin-Statusmeldung (Tageskurse, wie der
    Kalenderhinweis) nennt die unbelegten Zeilen; GET /annual-returns traegt
    den Nachweis je Zeile."""
    from types import SimpleNamespace as _NS

    from routers.system import get_annual_returns, get_asset_class_prices_status
    from services.market_data.annual_returns_backfill import year_end_unproven
    from tests.test_h292_bt01_backtest_fx import _annual

    assert year_end_unproven("backfill:URTH", None) is True
    assert year_end_unproven("backfill:URTH", "ares-trading-calendar/2026-12-27b") is False
    assert year_end_unproven("admin", None) is False and year_end_unproven(None, None) is False
    for y in (2021, 2022, 2023):
        _annual(sf, y, {"Aktien": 100}, currency="USD", source="backfill:URTH", calendar_version=None)
        _annual(sf, y, {"Obligationen": 100}, currency="USD", source="admin", calendar_version=None)
    _annual(sf, 2024, {"Aktien": 100}, currency="USD", source="backfill:URTH")
    with sf() as s:
        status = get_asset_class_prices_status(db=s, current_user=_NS())
        grid = get_annual_returns(db=s, current_user=_NS())
    cal = status["trading_calendar"]
    assert cal["annual_year_end_unproven"] == [{"series": "Aktien", "year": y} for y in (2021, 2022, 2023)]
    assert ("Jahresrenditen ohne Nachweis des Jahresendkurses am letzten Handelstag: Aktien 2021–2023. "
            "Sie wurden vor dieser Prüfung automatisch abgerufen und sperren den Backtest, bis sie mit "
            "«überschreiben» neu geladen sind.") in cal["notice"]
    assert grid["2022"]["Aktien"]["year_end_unproven"] is True
    assert grid["2022"]["Obligationen"]["year_end_unproven"] is False
    assert grid["2024"]["Aktien"]["year_end_unproven"] is False


def test_one_resolver_reads_the_catalog_for_daily_series():
    """H-341 P2-A nach Integration mit #1178: ein Aufloeser, Katalog inklusive."""
    from services.market_data.return_provenance import series_trading_venue, symbol_trading_venue

    assert symbol_trading_venue("^SSMI") == "XSWX"
    assert series_trading_venue("backfill:^SSMI") == "XSWX"
    assert series_trading_venue("daily:^SSMI") == "XSWX"
    assert series_trading_venue("backfill:^SSMI@XNYS") is None  # Widerspruch zum Katalog
    assert series_trading_venue("backfill:^SSMI@XSWX") == "XSWX"

