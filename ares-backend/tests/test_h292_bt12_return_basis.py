"""H-292 BT-12 (+ Grundlage BT-01): Waehrung und Renditebasis je Jahresrendite.

Befund: Ohne bereinigten Schlusskurs nahm der Backfill still den Schlusskurs
(Kursrendite ohne Dividenden) und speicherte ihn unter derselben Quelle wie
eine Gesamtrendite. Die Tabelle kannte weder Waehrung noch Renditebasis.

Fix: Spalten ``return_currency``/``return_basis``; Kursrendite wird als
``PR`` mit Quelle ``...:price_return`` gespeichert; gemischte Kursbasis und
unbekannte Waehrung werden nicht gespeichert.
"""
from __future__ import annotations

import sys
from datetime import date as Date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.market_data_fake_support import echo_symbol  # noqa: E402
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import configure_mappers, sessionmaker

BACKEND_ROOT = Path(__file__).resolve().parents[1]
TESTS_ROOT = Path(__file__).resolve().parent
for _p in (BACKEND_ROOT, TESTS_ROOT):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from database import Base  # noqa: E402
from models import allocation, clients, mandates, profiling, review, snapshots, users, wealth  # noqa: E402,F401

configure_mappers()

from models.snapshots import AssetClassAnnualReturn  # noqa: E402
from services.market_data.annual_returns_backfill import backfill_annual_returns  # noqa: E402
from services.market_data.sub_asset_backfill import backfill_sub_asset_annual_returns  # noqa: E402


@pytest.fixture()
def sf(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'bt12.db'}")
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    yield factory
    engine.dispose()


def _bar(d, close, adj=None, currency="USD"):
    return SimpleNamespace(date=d, close=Decimal(str(close)), currency=currency,
                           adjusted_close=None if adj is None else Decimal(str(adj)))


class _Agg:
    def __init__(self, bars_by_symbol):
        self._bars = bars_by_symbol
        self.providers = []

    @echo_symbol  # H-379: Balken tragen das angefragte Symbol
    def get_history(self, symbol, start, end):
        return list(self._bars.get(symbol, []))


def _rows(factory):
    with factory() as s:
        return s.query(AssetClassAnnualReturn).order_by(AssetClassAnnualReturn.year).all()


def test_price_return_fallback_is_stored_as_pr_with_marked_source(sf):
    agg = _Agg({"AGG": [_bar(Date(2019, 12, 31), 100), _bar(Date(2020, 12, 31), 104)]})
    with sf() as s:
        res = backfill_annual_returns(s, agg, from_year=2020, to_year=2020,
                                      symbol_map={"Obligationen": "AGG"})
        s.commit()
    (row,) = _rows(sf)
    assert row.return_bps == 400
    assert row.return_basis == "PR"
    assert row.return_currency == "USD"
    assert row.source == "backfill:AGG:price_return"
    assert res["processed"][0]["return_basis"] == "PR"


def test_adjusted_close_is_stored_as_total_return(sf):
    agg = _Agg({"URTH": [_bar(Date(2019, 12, 31), 100, 90), _bar(Date(2020, 12, 31), 104, 99)]})
    with sf() as s:
        backfill_annual_returns(s, agg, from_year=2020, to_year=2020, symbol_map={"Aktien": "URTH"})
        s.commit()
    (row,) = _rows(sf)
    assert (row.return_bps, row.return_basis, row.return_currency, row.source) == (
        1000, "TR", "USD", "backfill:URTH")


def test_mixed_price_basis_between_year_ends_is_rejected(sf):
    # Vorjahr bereinigt, Jahresende nicht: Verhaeltnis waere kein Renditevergleich.
    agg = _Agg({"URTH": [_bar(Date(2019, 12, 31), 100, 80), _bar(Date(2020, 12, 31), 104)]})
    with sf() as s:
        res = backfill_annual_returns(s, agg, from_year=2020, to_year=2020, symbol_map={"Aktien": "URTH"})
        s.commit()
    assert _rows(sf) == []
    assert any("Kursbasis" in e["reason"] for e in res["errors"])


def test_unknown_series_currency_writes_nothing(sf):
    bars = [_bar(Date(2019, 12, 31), 100, 100, currency=None), _bar(Date(2020, 12, 31), 110, 110, currency=None)]
    with sf() as s:
        res = backfill_annual_returns(s, _Agg({"XYZ": bars}), from_year=2020, to_year=2020,
                                      symbol_map={"Aktien": "XYZ"})
        s.commit()
    assert _rows(sf) == []
    assert any("Währung" in e["reason"] for e in res["errors"])


def test_custom_symbol_takes_provider_currency(sf, monkeypatch):
    from services.market_data import return_provenance as rp

    # D1-12: ein eigenes Symbol braucht einen hinterlegten Handelsplatz (nur fuer den Test).
    monkeypatch.setitem(rp.PROXY_TRADING_VENUES, "CH1", "XNYS")
    bars = [_bar(Date(2019, 12, 31), 100, 100, currency="chf"), _bar(Date(2020, 12, 31), 110, 110, currency="CHF")]
    with sf() as s:
        backfill_annual_returns(s, _Agg({"CH1": bars}), from_year=2020, to_year=2020,
                                symbol_map={"Aktien": "CH1"})
        s.commit()
    (row,) = _rows(sf)
    assert row.return_currency == "CHF"


def test_overwrite_replaces_provenance_with_the_value(sf):
    tr = _Agg({"URTH": [_bar(Date(2019, 12, 31), 100, 100), _bar(Date(2020, 12, 31), 110, 110)]})
    pr = _Agg({"URTH": [_bar(Date(2019, 12, 31), 100), _bar(Date(2020, 12, 31), 105)]})
    with sf() as s:
        backfill_annual_returns(s, tr, from_year=2020, to_year=2020, symbol_map={"Aktien": "URTH"})
        s.commit()
        backfill_annual_returns(s, pr, from_year=2020, to_year=2020, symbol_map={"Aktien": "URTH"})
        s.commit()
    (row,) = _rows(sf)
    assert (row.return_bps, row.return_basis) == (500, "PR")


class _Prov:
    def __init__(self, name, series):
        self.name = name
        self._series = series

    @echo_symbol  # H-379: Balken tragen das angefragte Symbol
    def get_history(self, symbol, start, end):
        return [SimpleNamespace(date=d, close=Decimal(v), adjusted_close=None)
                for d, v in self._series.get(symbol, [])]


class _SubAgg:
    def __init__(self, *providers):
        self.providers = list(providers)


@pytest.mark.parametrize(
    ("year", "expected_basis", "expected_suffix"),
    [
        # Aktien_CH_Large: tr_start 1999 -> ab 1999 reine Kursrendite (^SSMI).
        (2005, "PR", ":price_return"),
    ],
)
def test_sub_asset_backfill_records_basis_and_currency(sf, year, expected_basis, expected_suffix):
    yf = _Prov("yfinance", {"^SSMI": [(Date(year - 1, 12, 30), "100"), (Date(year, 12, 30), "110")]})
    with sf() as s:
        backfill_sub_asset_annual_returns(s, _SubAgg(yf), from_year=year, to_year=year,
                                          sub_asset_keys=["Aktien_CH_Large"])
        s.commit()
    (row,) = _rows(sf)
    assert row.return_currency == "CHF"
    assert row.return_basis == expected_basis
    assert expected_suffix in row.source


def test_sub_asset_before_trading_calendar_writes_no_dividend_estimate(sf):
    """Vorher: 1995 als Kursrendite + Dividendenschaetzung (TR_EST) gespeichert.
    D1-12: vor 2001 ist kein Jahresende belegbar (Kalender ab 2000) -> nichts."""
    yf = _Prov("yfinance", {"^SSMI": [(Date(1994, 12, 30), "100"), (Date(1995, 12, 29), "110")]})
    with sf() as s:
        res = backfill_sub_asset_annual_returns(s, _SubAgg(yf), from_year=1995, to_year=1995,
                                                sub_asset_keys=["Aktien_CH_Large"])
        s.commit()
    assert _rows(sf) == []
    assert [e["code"] for e in res["errors"]] == ["RETURN_TRADING_CALENDAR_MISSING"]


def test_sub_asset_total_return_symbol_is_tr(sf):
    yf = _Prov("yfinance", {"EEM": [(Date(2009, 12, 31), "100"), (Date(2010, 12, 31), "120")]})
    with sf() as s:
        backfill_sub_asset_annual_returns(s, _SubAgg(yf), from_year=2010, to_year=2010,
                                          sub_asset_keys=["Aktien_EM"])
        s.commit()
    (row,) = _rows(sf)
    assert (row.return_currency, row.return_basis, row.source) == ("USD", "TR", "backfill:yfinance:EEM")


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        (SimpleNamespace(source="seed", sub_asset_class=None), ("CHF", "TR")),
        # Altbestand Top-Level: Waehrung belegt, Basis nicht (stiller PR-Rueckfall moeglich).
        (SimpleNamespace(source="backfill:URTH", sub_asset_class=None), ("USD", None)),
        (SimpleNamespace(source="backfill:CUSTOM", sub_asset_class=None), (None, None)),
        (SimpleNamespace(source="admin", sub_asset_class=None), (None, None)),
        (SimpleNamespace(source="backfill:stooq:^smi+div_estimate_250bps", sub_asset_class="Aktien_CH_Large"),
         ("CHF", "TR_EST")),
        (SimpleNamespace(source="backfill:yfinance:^SSMI", sub_asset_class="Aktien_CH_Large"), ("CHF", "PR")),
        (SimpleNamespace(source="backfill:yfinance:EEM", sub_asset_class="Aktien_EM"), ("USD", "TR")),
        # explizite Spalten gehen vor
        (SimpleNamespace(source="seed", sub_asset_class=None, return_currency="eur", return_basis="pr"),
         ("EUR", "PR")),
    ],
)
def test_resolve_row_provenance_for_existing_rows(row, expected):
    from services.market_data.return_provenance import resolve_row_provenance

    assert resolve_row_provenance(row) == expected


def test_existing_sqlite_table_gets_columns_without_data_loss(tmp_path):
    """Bestands-DB (Tabelle ohne die neuen Spalten): Startpfad ergaenzt sie,
    vorhandene Renditen bleiben unveraendert."""
    import database

    engine = create_engine(f"sqlite:///{tmp_path / 'legacy.db'}")
    with engine.begin() as c:
        c.execute(text(
            "CREATE TABLE asset_class_annual_returns (id TEXT PRIMARY KEY, year INTEGER NOT NULL, "
            "asset_class TEXT NOT NULL, return_bps INTEGER NOT NULL, source TEXT, "
            "created_at TEXT NOT NULL, updated_at TEXT NOT NULL, sub_asset_class TEXT)"))
        c.execute(text("INSERT INTO asset_class_annual_returns VALUES "
                       "('r1', 2020, 'Aktien', 1234, 'backfill:URTH', 't', 't', NULL)"))
    Base.metadata.create_all(bind=engine)  # uebrige Tabellen; Bestandstabelle bleibt
    database.ensure_runtime_columns(engine)
    cols = {c["name"] for c in inspect(engine).get_columns("asset_class_annual_returns")}
    with engine.begin() as c:
        row = c.execute(text("SELECT return_bps, source, return_currency, return_basis "
                             "FROM asset_class_annual_returns WHERE id='r1'")).one()
    engine.dispose()
    assert {"return_currency", "return_basis"} <= cols
    assert tuple(row) == (1234, "backfill:URTH", None, None)


def test_alembic_head_has_provenance_columns(tmp_path):
    from alembic import command
    from alembic.config import Config as AlembicConfig

    url = f"sqlite:///{tmp_path / 'alembic.db'}"
    cfg = AlembicConfig(str(BACKEND_ROOT / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url)
    cfg.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    command.upgrade(cfg, "head")
    engine = create_engine(url)
    cols = {c["name"] for c in inspect(engine).get_columns("asset_class_annual_returns")}
    engine.dispose()
    assert cols == set(Base.metadata.tables["asset_class_annual_returns"].columns.keys())


# --- Admin-PUT ---------------------------------------------------------------

def test_admin_put_stores_and_validates_provenance(session_factory):  # noqa: F811
    from main import app
    from test_system_admin_audit_trail import _client

    try:
        with _client(session_factory) as client:
            bad_ccy = client.put("/admin/system/annual-returns/2019/Aktien",
                                 json={"return_bps": 100, "return_currency": "Franken"})
            bad_basis = client.put("/admin/system/annual-returns/2019/Aktien",
                                   json={"return_bps": 100, "return_basis": "netto"})
            ok = client.put("/admin/system/annual-returns/2019/Aktien",
                            json={"return_bps": 100, "return_currency": "chf", "return_basis": "TR"})
            listing = client.get("/admin/system/annual-returns")
    finally:
        app.dependency_overrides.clear()
    assert bad_ccy.status_code == 422
    assert bad_basis.status_code == 422
    assert ok.status_code == 200, ok.text
    assert ok.json()["return_currency"] == "CHF"
    entry = listing.json()["2019"]["Aktien"]
    assert (entry["return_currency"], entry["return_basis"]) == ("CHF", "TR")


from test_optimizer_shadow_mode import session_factory  # noqa: E402,F401


def test_admin_resave_of_unchanged_value_keeps_provenance(session_factory):  # noqa: F811
    """Die Admin-Maske speichert jede ausgefuellte Zelle; ein unveraenderter
    Wert darf Quelle/Waehrung/Basis eines Backfill-Werts nicht loeschen."""
    from main import app
    from test_system_admin_audit_trail import _client

    with session_factory() as s:
        s.add(AssetClassAnnualReturn(id="bf-1", year=2018, asset_class="Aktien", return_bps=-870,
                                     source="backfill:URTH", return_currency="USD", return_basis="TR",
                                     created_at="t", updated_at="t"))
        s.commit()
    try:
        with _client(session_factory) as client:
            same = client.put("/admin/system/annual-returns/2018/Aktien",
                              json={"return_bps": -870, "source": "admin"})
            changed = client.put("/admin/system/annual-returns/2018/Aktien",
                                 json={"return_bps": -800, "source": "admin"})
    finally:
        app.dependency_overrides.clear()
    assert same.status_code == 200 and same.json()["unchanged"] is True
    assert (same.json()["return_currency"], same.json()["return_basis"]) == ("USD", "TR")
    assert changed.status_code == 200
    with session_factory() as s:
        row = s.get(AssetClassAnnualReturn, "bf-1")
    # neuer manueller Wert ohne Angabe: Provenienz unbelegt (fail-closed), nicht geerbt
    # H-337 P2-4: die Quelle einer Admin-Eingabe ist fest «manual:<Konto>».
    assert (row.return_bps, row.source, row.return_currency, row.return_basis) == (
        -800, "manual:admin-u102", None, None)
