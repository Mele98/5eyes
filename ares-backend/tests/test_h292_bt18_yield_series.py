"""H-292 BT-18: Zinssatzreihe als Kurs gerechnet (+77 % "Geldmarktrendite").

Befund: Fuer Liquiditaet USD vor dem ersten Gesamtrendite-Symbol waehlte der
Sub-Asset-Backfill die 13-Wochen-T-Bill-ZINSSATZ-Reihe und rechnete das
Verhaeltnis zweier Zinssaetze als Rendite (2.2 % -> 3.9 % = +77.27 %).
Fix: Zinssatzreihen sind als ``is_yield`` gekennzeichnet und werden per
Zinsabgrenzung in einen Periodenertrag umgerechnet (sonst nichts gespeichert);
der Top-Level-Backfill lehnt sie ab; bestehende falsche Zeilen wandern mit
Originalzeile in die Quarantaene (SQLite-Startpfad und Alembic, idempotent).
"""
from __future__ import annotations

import importlib.util
import json
import sys
from datetime import date as Date, timedelta
from decimal import Decimal
from io import StringIO
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.market_data_fake_support import echo_symbol  # noqa: E402
from sqlalchemy import create_engine, text
from sqlalchemy.orm import configure_mappers, sessionmaker

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import database  # noqa: E402
from database import Base  # noqa: E402
from models import allocation, clients, mandates, profiling, review, snapshots, users, wealth  # noqa: E402,F401

configure_mappers()

from models.snapshots import AssetClassAnnualReturn  # noqa: E402
from services.market_data.annual_returns_backfill import backfill_annual_returns  # noqa: E402
from services.market_data.sub_asset_backfill import backfill_sub_asset_annual_returns  # noqa: E402

MIGRATION = BACKEND_ROOT / "alembic" / "versions" / "c5a8e3f2b7d4_yield_series_return_quarantine.py"


@pytest.fixture(autouse=True)
def _yield_series_test_venue(monkeypatch):
    """D1-12: Zinssatzreihen haben keinen hinterlegten Handelskalender und
    werden produktiv gesperrt (test_d1_12_annual_calendar_year_end). Damit die
    Zinsabgrenzung selbst pruefbar bleibt, fuehren sie hier -- nur im Test --
    den NYSE-Kalender (Jahresenden der Testreihen: 31.12.2004, 30.12.2005)."""
    import dataclasses

    from services.market_data import symbol_catalog as sc

    sub = sc.SUB_ASSET_CATALOG["Liquiditaet_USD"]
    symbols = tuple(dataclasses.replace(ps, trading_venue="XNYS") if ps.is_yield else ps
                    for ps in sub.provider_symbols)
    monkeypatch.setitem(sc.SUB_ASSET_CATALOG, "Liquiditaet_USD",
                        dataclasses.replace(sub, provider_symbols=symbols))


@pytest.fixture()
def sf(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'bt18.db'}")
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    factory.engine = engine
    yield factory
    engine.dispose()


class _Prov:
    name = "yfinance"

    def __init__(self, series):
        self.series = series

    @echo_symbol  # H-379: Balken tragen das angefragte Symbol
    def get_history(self, symbol, start, end):
        return [SimpleNamespace(date=d, close=Decimal(v), adjusted_close=None)
                for d, v in self.series.get(symbol, [])]


def _weekly(start: Date, end: Date, rate: str):
    pts, d = [], start
    while d < end:
        pts.append((d, rate))
        d += timedelta(days=7)
    pts.append((end, rate))
    return pts


def _run_liquidity_usd(factory, series, year=2005):
    with factory() as s:
        res = backfill_sub_asset_annual_returns(s, SimpleNamespace(providers=[_Prov(series)]),
                                                from_year=year, to_year=year,
                                                sub_asset_keys=["Liquiditaet_USD"])
        s.commit()
        rows = s.query(AssetClassAnnualReturn).all()
    return res, rows


def test_dense_yield_series_is_converted_by_accrual(sf):
    res, rows = _run_liquidity_usd(sf, {"^IRX": _weekly(Date(2004, 12, 31), Date(2005, 12, 30), "3.0")})
    (row,) = rows
    # 3 % p.a. act/360 ueber 364 Tage, woechentlich zusammengesetzt: ca. +3.08 %
    assert 300 <= row.return_bps <= 310, row.return_bps
    assert row.source == "backfill:yfinance:^IRX:yield_accrual"
    # C297-05: modellierte Wiederanlage, keine beobachtete Gesamtrendite.
    assert (row.return_currency, row.return_basis) == ("USD", "MODEL_ACCRUAL")


def test_sparse_yield_series_writes_nothing(sf):
    res, rows = _run_liquidity_usd(sf, {"^IRX": [(Date(2004, 12, 31), "2.2"), (Date(2005, 12, 30), "3.9")]})
    assert rows == []
    assert [e["code"] for e in res["errors"]] == ["YIELD_SERIES_NOT_CONVERTIBLE"]


def test_rising_rates_do_not_turn_into_a_rate_ratio(sf):
    first = _weekly(Date(2004, 12, 31), Date(2005, 6, 30), "2.2")
    second = _weekly(Date(2005, 7, 7), Date(2005, 12, 30), "3.9")
    res, rows = _run_liquidity_usd(sf, {"^IRX": first + second})
    (row,) = rows
    assert 280 <= row.return_bps <= 330, row.return_bps  # nie ~ +7727 bps


def test_top_level_backfill_rejects_yield_symbol(sf):
    class _Agg:
        providers: list = []

        def get_history(self, *a):  # pragma: no cover - darf nicht aufgerufen werden
            raise AssertionError("Zinsreihe darf nicht als Kurs geladen werden")

    with sf() as s:
        res = backfill_annual_returns(s, _Agg(), from_year=2005, to_year=2005,
                                      symbol_map={"Liquiditaet": "^IRX"})
    assert res["summary"]["rows_written"] == 0
    assert res["errors"][0]["code"] == "YIELD_SERIES_NOT_A_PRICE"


def _migration_module():
    spec = importlib.util.spec_from_file_location("bt18_migration", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_frozen_yield_symbol_lists_match_catalog():
    from services.market_data.symbol_catalog import SUB_ASSET_CATALOG, yield_series_symbols

    # D1-8: SARON (SNB) ist nach den eingefrorenen Listen hinzugekommen und wird
    # nur als Zinsertrag ueber Kalendertage geschrieben (Quelle ``...:yield_accrual``),
    # nie als Kurs -- keine Altzeilen zu quarantaenieren. Die Listen bleiben eingefroren.
    accrual_only = {(ps.provider, ps.symbol) for sub in SUB_ASSET_CATALOG.values()
                    for ps in sub.provider_symbols if ps.calendar_day_accrual}
    assert accrual_only == {("snb", "zirepo/D0(H0)")}
    # d1chf2 (H-354 P1-B): die Bloomberg-Saetze der Liquiditaet CHF sind aus dem
    # Katalog entfernt; die eingefrorenen Listen behalten sie (Altzeilen dieser
    # Quellen werden weiter als Zinssatz-als-Kurs erkannt).
    removed = {("bloomberg", "SF0001M Index"), ("bloomberg", "SSARON Index")}
    assert not removed & set(yield_series_symbols())
    frozen = (set(yield_series_symbols()) - accrual_only) | removed
    assert set(database.YIELD_SERIES_LEGACY_SYMBOLS) == frozen
    assert set(_migration_module().YIELD_SERIES_SYMBOLS) == frozen


_ROWS = [
    # (id, year, asset_class, sub, bps, source, wrong?)
    ("w1", 2005, "Liquiditaet", "Liquiditaet_USD", 7727, "backfill:yfinance:^IRX", True),
    ("w2", 2004, "Liquiditaet", "Liquiditaet_USD", 3300, "backfill:yfinance:^IRX:price_return", True),
    ("w3", 2003, "Liquiditaet", None, 1500, "backfill:^IRX", True),
    ("w4", 2002, "Liquiditaet", "Liquiditaet_USD", 900, "backfill:bloomberg:USGG3M Index", True),
    ("ok1", 2008, "Liquiditaet", "Liquiditaet_USD", 150, "backfill:yfinance:BIL", False),
    ("ok2", 2005, "Liquiditaet", None, 300, "backfill:BIL", False),
    ("ok3", 2006, "Liquiditaet", "Liquiditaet_USD", 480, "backfill:yfinance:^IRX:yield_accrual", False),
    ("ok4", 2020, "Liquiditaet", None, -50, "seed", False),
]


def _seed(conn):
    for rid, year, ac, sub, bps, src, _wrong in _ROWS:
        conn.execute(text(
            "INSERT INTO asset_class_annual_returns (id, year, asset_class, sub_asset_class, return_bps, "
            "source, created_at, updated_at) VALUES (:id, :y, :ac, :sub, :bps, :src, 't', 't')"),
            {"id": rid, "y": year, "ac": ac, "sub": sub, "bps": bps, "src": src})


def _state(engine):
    with engine.begin() as c:
        remaining = c.execute(text("SELECT id FROM asset_class_annual_returns ORDER BY id")).scalars().all()
        quarantined = c.execute(text(
            "SELECT original_id, return_bps, source, row_json, reason_code "
            "FROM asset_class_annual_return_quarantine ORDER BY original_id")).all()
    return remaining, quarantined


def _assert_repaired(engine):
    remaining, quarantined = _state(engine)
    assert remaining == sorted(r[0] for r in _ROWS if not r[6])
    assert [q[0] for q in quarantined] == sorted(r[0] for r in _ROWS if r[6])
    for original_id, bps, source, row_json, reason in quarantined:
        original = json.loads(row_json)
        assert (original["id"], original["return_bps"], original["source"]) == (original_id, bps, source)
        assert reason == "YIELD_SERIES_AS_PRICE"


def test_repair_moves_wrong_rows_to_quarantine_idempotently(sf):
    with sf.engine.begin() as c:
        _seed(c)
    with sf.engine.begin() as c:
        first = database.quarantine_yield_as_price_returns(c)
    with sf.engine.begin() as c:
        second = database.quarantine_yield_as_price_returns(c)
    assert len(first) == 4 and second == []
    _assert_repaired(sf.engine)


def test_startup_path_repairs_existing_database(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'startup.db'}")
    database.init_db(engine)
    with engine.begin() as c:
        c.execute(text("DELETE FROM asset_class_annual_returns"))
        _seed(c)
    database.init_db(engine)
    database.init_db(engine)
    _assert_repaired(engine)
    engine.dispose()


def _cfg(url, buffer=None):
    from alembic.config import Config as AlembicConfig

    cfg = AlembicConfig(str(BACKEND_ROOT / "alembic.ini"), output_buffer=buffer)
    cfg.set_main_option("sqlalchemy.url", url)
    cfg.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    return cfg


def test_alembic_revision_repairs_and_keeps_originals(tmp_path):
    from alembic import command

    url = f"sqlite:///{tmp_path / 'alembic.db'}"
    command.upgrade(_cfg(url), "f1d6b3a8c2e5")
    engine = create_engine(url)
    with engine.begin() as c:
        _seed(c)
    command.upgrade(_cfg(url), "head")
    _assert_repaired(engine)
    engine.dispose()


def test_alembic_offline_postgres_refuses_silent_skip():
    from alembic import command

    out = StringIO()
    command.upgrade(_cfg("postgresql://migration-test:unused@localhost/unused", out), "head", sql=True)
    ddl = out.getvalue()
    assert "CREATE TABLE asset_class_annual_return_quarantine" in ddl
    assert "BT-18 c5a8e3f2b7d4" in ddl and "backfill:yfinance:^IRX" in ddl
