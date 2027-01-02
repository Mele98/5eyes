"""D1-12 (H-334): Jahresrendite nur mit Kursen genau am letzten Handelstag.

Befund: Der Jahres-Backfill (annual_returns_backfill / sub_asset_backfill)
nahm jeden Kurs ab dem 20.12. als Jahresende (``is_year_end_date``). Ein Kurs
vom 27.12. ergab so eine «Jahresrendite», obwohl am 30./31.12. noch gehandelt
wurde -- dieselbe Datumsfaustregel, die C-H333-02 im Tagesmodus beseitigt hat.

Fix: Basis- und Endkurs muessen auf L(Y-1) und L(Y) des Handelsplatzes der
Reihe liegen (services.trading_calendar). Handelsplatz je Symbol
(``ProviderSymbol.trading_venue`` bzw. ``PROXY_TRADING_VENUES``); ohne Platz
oder ausserhalb des bestaetigten Kalenders wird nichts geschrieben
(``RETURN_TRADING_CALENDAR_MISSING``). Platz und Kalenderversion werden mit
der Zeile gespeichert.
"""
from __future__ import annotations
from tests.alembic_head import ALEMBIC_HEAD

import sqlite3
import sys
from datetime import date as Date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.market_data_fake_support import echo_symbol  # noqa: E402
from sqlalchemy import create_engine
from sqlalchemy.orm import configure_mappers, sessionmaker

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from database import Base  # noqa: E402
from models import allocation, clients, mandates, profiling, review, snapshots, users, wealth  # noqa: E402,F401

configure_mappers()

from models.snapshots import AssetClassAnnualReturn  # noqa: E402
from services.market_data.annual_returns_backfill import backfill_annual_returns  # noqa: E402
from services.market_data.sub_asset_backfill import backfill_sub_asset_annual_returns  # noqa: E402
from services.trading_calendar import TRADING_CALENDAR_VERSION  # noqa: E402


@pytest.fixture()
def sf(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'd1_12.db'}")
    Base.metadata.create_all(bind=engine)
    yield sessionmaker(bind=engine, expire_on_commit=False)
    engine.dispose()


def _bar(d, v, ccy="USD"):
    return SimpleNamespace(date=d, close=Decimal(v), adjusted_close=Decimal(v), currency=ccy)


class _Agg:
    providers: list = []

    def __init__(self, bars):
        self._bars = bars

    @echo_symbol  # H-379: Balken tragen das angefragte Symbol
    def get_history(self, symbol, start, end):
        return list(self._bars)


def _annual(sf, bars, symbol, year, **kw):
    with sf() as s:
        res = backfill_annual_returns(s, _Agg(bars), from_year=year, to_year=year,
                                      symbol_map={"Aktien": symbol}, **kw)
        s.commit()
    return res


def _rows(sf):
    with sf() as s:
        return [(r.year, r.trading_venue, r.calendar_version, r.return_bps)
                for r in s.query(AssetClassAnnualReturn).order_by(AssetClassAnnualReturn.year)]


# NYSE 2024: L(2023) = Fr 29.12.2023, L(2024) = Di 31.12.2024 (24.12. offen,
# 25.12. geschlossen). Nur der 31.12. ist Jahresende.
@pytest.mark.parametrize("end,ok", [
    (Date(2024, 12, 24), False), (Date(2024, 12, 27), False),
    (Date(2024, 12, 30), False), (Date(2024, 12, 31), True),
])
def test_nyse_year_end_only_on_last_trading_day(sf, end, ok):
    res = _annual(sf, [_bar(Date(2023, 12, 29), "100"), _bar(end, "110")], "URTH", 2024)
    if ok:
        assert res["summary"]["rows_written"] == 1 and res["errors"] == []
        assert _rows(sf) == [(2024, "XNYS", TRADING_CALENDAR_VERSION, 1000)]
        assert res["processed"][0]["trading_venue"] == "XNYS"
        return
    assert res["summary"]["rows_written"] == 0 and _rows(sf) == []
    err = res["errors"][0]
    assert (err["code"], err["year"], err["trading_venue"]) == ("RETURN_YEAR_END_BAR_MISSING", 2024, "XNYS")
    # H-341 P2-F: Klartext (Platzname, CH-Datum), kein MIC- oder ISO-Code im Text.
    assert err["reason"] == ("Kein Jahresendkurs 2024: kein Kurs am letzten Handelstag (31.12.2024, "
                             f"New Yorker Börse), letzter Kurs vom {end.strftime('%d.%m.%Y')}; keine "
                             "Jahresrendite berechenbar.")


def test_nyse_base_must_be_previous_last_trading_day(sf):
    # 28.12.2023 (Do) statt 29.12.2023: Basis fehlt -> Vorjahr gemeldet.
    res = _annual(sf, [_bar(Date(2023, 12, 28), "100"), _bar(Date(2024, 12, 31), "110")], "URTH", 2024)
    assert res["summary"]["rows_written"] == 0
    err = res["errors"][0]
    assert (err["code"], err["year"], err["year_end_of"]) == ("RETURN_YEAR_END_BAR_MISSING", 2024, 2023)


# SIX 2018: 24. und 31.12. geschlossen -> L(2018) = Fr 28.12.2018;
# L(2017) = Fr 29.12.2017. Ein Kurs am geschlossenen 31.12. ist kein Jahresende.
@pytest.mark.parametrize("end,ok", [
    (Date(2018, 12, 27), False), (Date(2018, 12, 28), True), (Date(2018, 12, 31), False),
])
def test_six_year_end_december_28(sf, end, ok):
    res = _annual(sf, [_bar(Date(2017, 12, 29), "100", "CHF"), _bar(end, "95", "CHF")], "^SSMI", 2018)
    assert res["summary"]["rows_written"] == (1 if ok else 0)
    if ok:
        assert _rows(sf) == [(2018, "XSWX", TRADING_CALENDAR_VERSION, -500)]
    else:
        assert res["errors"][0]["code"] == "RETURN_YEAR_END_BAR_MISSING"


def test_nyse_holiday_week_2022(sf):
    # 26.12.2022 (Mo) Ersatzfeiertag; L(2022) = Fr 30.12.2022, L(2021) = Fr 31.12.2021.
    bars = [_bar(Date(2021, 12, 31), "100"), _bar(Date(2022, 12, 23), "90"), _bar(Date(2022, 12, 30), "80")]
    assert _annual(sf, bars, "URTH", 2022)["summary"]["rows_written"] == 1
    assert _rows(sf) == [(2022, "XNYS", TRADING_CALENDAR_VERSION, -2000)]


def test_unmapped_symbol_is_blocked_with_reason(sf):
    res = _annual(sf, [_bar(Date(2023, 12, 29), "100"), _bar(Date(2024, 12, 31), "110")], "UNMAPPED", 2024)
    assert res["summary"]["rows_written"] == 0 and _rows(sf) == []
    err = res["errors"][0]
    assert err["code"] == "RETURN_TRADING_CALENDAR_MISSING" and err["symbol"] == "UNMAPPED"
    assert "kein Handelskalender hinterlegt" in err["reason"]


def test_year_outside_confirmed_calendar_is_blocked(sf):
    # H-359: NYSE ist bis 2028 bestaetigt; 2029 nicht.
    bars = [_bar(Date(2028, 12, 29), "100"), _bar(Date(2029, 12, 31), "110")]
    res = _annual(sf, bars, "URTH", 2029, as_of=Date(2030, 1, 10))
    assert res["summary"]["rows_written"] == 0
    err = res["errors"][0]
    assert (err["code"], err["year"]) == ("RETURN_TRADING_CALENDAR_MISSING", 2029)
    assert "New Yorker Börse für 2029 nicht hinterlegt oder noch nicht bestätigt" in err["reason"]
    assert err["calendar_version"] == TRADING_CALENDAR_VERSION and TRADING_CALENDAR_VERSION not in err["reason"]
    # Basis vor dem ersten Kalenderjahr der NYSE (L(1984)) ist ebenso nicht belegt.
    res2 = _annual(sf, [_bar(Date(1984, 12, 31), "100"), _bar(Date(1985, 12, 31), "90")], "URTH", 1985)
    assert (res2["errors"][0]["code"], res2["errors"][0]["year_end_of"]) == ("RETURN_TRADING_CALENDAR_MISSING", 1984)


def test_overwrite_replaces_venue_and_calendar_version(sf):
    with sf() as s:
        s.add(AssetClassAnnualReturn(id="old", year=2024, asset_class="Aktien", return_bps=1,
                                     source="manual", created_at="x", updated_at="x"))
        s.commit()
    res = _annual(sf, [_bar(Date(2023, 12, 29), "100"), _bar(Date(2024, 12, 31), "105")], "URTH", 2024,
                  overwrite=True)
    assert res["processed"][0]["action"] == "updated"
    assert _rows(sf) == [(2024, "XNYS", TRADING_CALENDAR_VERSION, 500)]


class _Prov:
    name = "yfinance"

    def __init__(self, pts, ccy="USD"):
        self._pts = pts

    @echo_symbol  # H-379: Balken tragen das angefragte Symbol
    def get_history(self, symbol, start, end):
        return [SimpleNamespace(date=d, close=Decimal(v), adjusted_close=Decimal(v)) for d, v in self._pts]


def _sub(sf, pts, key, year):
    with sf() as s:
        res = backfill_sub_asset_annual_returns(s, SimpleNamespace(providers=[_Prov(pts)]), from_year=year,
                                                to_year=year, sub_asset_keys=[key])
        s.commit()
    return res


def test_sub_asset_six_series_uses_six_calendar(sf):
    ok = _sub(sf, [(Date(2017, 12, 29), "100"), (Date(2018, 12, 28), "90")], "Aktien_CH_Large", 2018)
    assert ok["summary"]["rows_written"] == 1
    assert (ok["processed"][0]["trading_venue"], ok["processed"][0]["calendar_version"]) == (
        "XSWX", TRADING_CALENDAR_VERSION)
    with sf() as s:
        row = s.query(AssetClassAnnualReturn).one()
        assert (row.sub_asset_class, row.trading_venue) == ("Aktien_CH_Large", "XSWX")


def test_sub_asset_nyse_series_rejects_december_30(sf):
    res = _sub(sf, [(Date(2023, 12, 29), "100"), (Date(2024, 12, 30), "90")], "Aktien_EM", 2024)
    assert res["summary"]["rows_written"] == 0
    assert (res["errors"][0]["code"], res["errors"][0]["symbol"]) == ("RETURN_YEAR_END_BAR_MISSING", "EEM")


def test_sub_asset_without_venue_is_blocked(sf):
    # Europa-Aktien (^STOXX): Indexkalender nicht hinterlegt -> nichts gespeichert.
    res = _sub(sf, [(Date(2023, 12, 29), "100"), (Date(2024, 12, 30), "90")], "Aktien_EU_Large", 2024)
    assert res["summary"]["rows_written"] == 0
    err = res["errors"][0]
    assert (err["code"], err["symbol"], err["sub_asset_class"]) == (
        "RETURN_TRADING_CALENDAR_MISSING", "^STOXX", "Aktien_EU_Large")


# Folgen (dokumentiert im PR): Reihen ohne hinterlegten Kalender. Aendert sich
# diese Liste, muss die Folgenabschaetzung nachgefuehrt werden.
EXPECTED_WITHOUT_VENUE = {
    ("yfinance", "^STOXX"), ("stooq", "^stoxx"), ("bloomberg", "SXXP Index"), ("bloomberg", "SXXR Index"),
    ("bloomberg", "MXEF Index"), ("bloomberg", "MXWO Index"), ("bloomberg", "LEGATRCH Index"),
    ("bloomberg", "LF98TRUU Index"), ("bloomberg", "JPEIDIVR Index"), ("bloomberg", "FNERTR Index"),
    ("yfinance", "GC=F"),  # H-345: xauusd und XAU Curncy entfernt (Schlusszeit unbelegt)
    ("yfinance", "BTC-USD"), ("bloomberg", "XBT Curncy"), ("bloomberg", "LPX50TR Index"),
    # d1chf2 (H-354 P1-B): SSARON/SF0001M aus der Liquiditaet CHF entfernt.
    ("yfinance", "^IRX"), ("bloomberg", "USGG3M Index"),
    # D1-8: SARON ueber Kalendertage (31.12.-31.12.), kein Handelskalender noetig.
    ("snb", "zirepo/D0(H0)"),
}


def test_catalog_venues_are_known_calendars():
    from services.market_data.return_provenance import KNOWN_TRADING_VENUES, symbol_trading_venue
    from services.market_data.symbol_catalog import SUB_ASSET_CATALOG

    symbols = [ps for sub in SUB_ASSET_CATALOG.values() for ps in sub.provider_symbols]
    assert {ps.trading_venue for ps in symbols} - {None} <= KNOWN_TRADING_VENUES
    assert {(ps.provider, ps.symbol) for ps in symbols if ps.trading_venue is None} == EXPECTED_WITHOUT_VENUE
    assert symbol_trading_venue("^SSMI") == "XSWX" and symbol_trading_venue("AGGG.L") == "XLON"
    assert symbol_trading_venue("AGG") == "XNYS" and symbol_trading_venue("^STOXX") is None


def test_migration_runtime_patch_and_model_agree(tmp_path):
    from alembic import command
    from alembic.script import ScriptDirectory

    import database
    from tests.h10_support import alembic_cfg

    script = ScriptDirectory.from_config(alembic_cfg("sqlite://"))
    assert script.get_heads() == [ALEMBIC_HEAD]  # Kopf und Kette: tests/alembic_head.py
    assert script.get_revision("d3b9f6a1c8e7").down_revision == "c4d8e2a6f9b1"  # int4c: hinter #1177
    path = tmp_path / "d1_12.db"
    cfg = alembic_cfg(f"sqlite:///{path}")

    def cols():
        with sqlite3.connect(path) as conn:
            return {r[1]: r for r in conn.execute("PRAGMA table_info(asset_class_annual_returns)")}

    command.upgrade(cfg, "head")
    for name in ("trading_venue", "calendar_version"):
        row = cols()[name]
        assert row[2].upper() in {"TEXT", "VARCHAR"} and row[3] == 0 and row[4] is None
    command.downgrade(cfg, "c4d8e2a6f9b1")
    assert "trading_venue" not in cols() and "calendar_version" not in cols()
    command.upgrade(cfg, "head")
    assert "calendar_version" in cols()
    source = Path(database.__file__).read_text(encoding="utf-8")
    assert "('trading_venue', 'TEXT')" in source and "('calendar_version', 'TEXT')" in source
    assert {"trading_venue", "calendar_version"} <= set(AssetClassAnnualReturn.__table__.columns.keys())


def test_calendar_is_a_precondition_not_a_ranking():
    """H-341 P1-2: Reihenfolge unveraendert (Gesamtrendite vor Kursindex,
    frueher Datenbeginn). Gold: GC=F ist ein Future und keine Gesamtrendite
    (H-328 P2-8) -> GLD ab 2004 als Gesamtrendite; davor GC=F (Kursrendite,
    ohne Kalender gesperrt). Hat die gewaehlte Reihe keinen Kalender, wird nie
    auf eine andere ausgewichen (Aktien EM mit Indexanbieter aktiv: MSCI-Index
    bleibt die Wahl und sperrt, kein stiller Wechsel auf den ETF).
    H-345 N9: MSCI EM ist ein Kursindex -> ab 2003 geht die Gesamtrendite-
    Reihe EEM vor (Regel Gesamtrendite vor Kursindex, nicht der Kalender);
    davor bleibt MXEF die Wahl und sperrt."""
    from services.market_data.sub_asset_backfill import _provider_available_for_year
    from services.market_data.symbol_catalog import SUB_ASSET_CATALOG

    cascade = SUB_ASSET_CATALOG["Alternative_Gold"].cascade()
    active = frozenset({"yfinance"})
    assert _provider_available_for_year(cascade, 2024, active).symbol == "GLD"
    assert _provider_available_for_year(cascade, 2003, active).symbol == "GC=F"
    em = SUB_ASSET_CATALOG["Aktien_EM"].cascade()
    assert _provider_available_for_year(em, 2024, frozenset({"yfinance", "bloomberg"})).symbol == "EEM"
    assert _provider_available_for_year(em, 2000, frozenset({"yfinance", "bloomberg"})).symbol == "MXEF Index"
    reit = SUB_ASSET_CATALOG["Immobilien_Welt"].cascade()
    assert _provider_available_for_year(reit, 2024, frozenset({"yfinance", "bloomberg"})).symbol == "FNERTR Index"
    assert _provider_available_for_year(em, 2024, frozenset({"yfinance"})).symbol == "EEM"
    # Kalender gleich gut: unveraenderte Reihenfolge (TR vor Kursindex, frueher Start).
    smi = SUB_ASSET_CATALOG["Aktien_CH_Large"].cascade()
    assert _provider_available_for_year(smi, 2000, frozenset({"yfinance", "bloomberg"})).symbol == "SMIC Index"


def test_sub_asset_gold_written_from_gld(sf):
    res = _sub(sf, [(Date(2023, 12, 29), "100"), (Date(2024, 12, 31), "127")], "Alternative_Gold", 2024)
    assert res["summary"]["rows_written"] == 1
    assert (res["processed"][0]["symbol"], res["processed"][0]["trading_venue"]) == ("GLD", "XNYS")


def test_yield_series_without_calendar_is_blocked(sf):
    """Liquiditaet USD vor BIL (2007): ^IRX ist ein Zinssatz ohne hinterlegten
    Kalender des US-Anleihenmarkts -> keine Zinsabgrenzung gespeichert."""
    pts = [(Date(2004, 12, 31), "3.0"), (Date(2005, 6, 30), "3.0"), (Date(2005, 12, 30), "3.0")]
    res = _sub(sf, pts, "Liquiditaet_USD", 2005)
    assert res["summary"]["rows_written"] == 0
    assert (res["errors"][0]["code"], res["errors"][0]["symbol"]) == ("RETURN_TRADING_CALENDAR_MISSING", "^IRX")


def test_sub_asset_base_must_be_previous_last_trading_day(sf):
    # EEM: Basis 28.12.2023 (Do) statt L(2023) = 29.12.2023, Ende korrekt 31.12.2024.
    res = _sub(sf, [(Date(2023, 12, 28), "100"), (Date(2024, 12, 31), "90")], "Aktien_EM", 2024)
    assert res["summary"]["rows_written"] == 0
    assert (res["errors"][0]["code"], res["errors"][0]["year_end_of"]) == ("RETURN_YEAR_END_BAR_MISSING", 2023)
