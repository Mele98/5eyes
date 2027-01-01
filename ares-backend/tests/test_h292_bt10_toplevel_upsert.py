"""H-292 BT-10: Top-Level-Upsert (Backfill und Admin-PUT) traf Sub-Asset-Zeilen.

Befund: Beide Schreibpfade suchten nur nach (year, asset_class). Existierte eine
Sub-Asset-Zeile derselben Klasse, wurde sie ueberschrieben (Aktien CH 380 ->
1250 bps), die Top-Level-Zeile entstand nie und das Jahr galt als
unvollstaendig. Der Admin-GET legte beide unter denselben Schluessel.
"""
from __future__ import annotations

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
TESTS_ROOT = Path(__file__).resolve().parent
for _p in (BACKEND_ROOT, TESTS_ROOT):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from database import Base  # noqa: E402
from models import allocation, clients, mandates, profiling, review, snapshots, users, wealth  # noqa: E402,F401

configure_mappers()

from models.snapshots import AssetClassAnnualReturn  # noqa: E402
from services.market_data.annual_returns_backfill import backfill_annual_returns  # noqa: E402
from test_optimizer_shadow_mode import session_factory  # noqa: E402,F401


@pytest.fixture()
def sf(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'bt10.db'}")
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    yield factory
    engine.dispose()


def _seed_sub(factory, year=2020, bps=380):
    with factory() as s:
        s.add(AssetClassAnnualReturn(id="sub-ch", year=year, asset_class="Aktien",
                                     sub_asset_class="Aktien_CH_Large", return_bps=bps,
                                     source="backfill:stooq:^smi", created_at="t", updated_at="t"))
        s.commit()


class _Agg:
    providers: list = []

    @echo_symbol  # H-379: Balken tragen das angefragte Symbol
    def get_history(self, symbol, start, end):
        return [SimpleNamespace(date=Date(2019, 12, 31), close=Decimal("100"), adjusted_close=Decimal("100")),
                SimpleNamespace(date=Date(2020, 12, 31), close=Decimal("112.5"), adjusted_close=Decimal("112.5"))]


def test_backfill_creates_top_level_row_next_to_sub_asset_row(sf):
    _seed_sub(sf)
    with sf() as s:
        res = backfill_annual_returns(s, _Agg(), from_year=2020, to_year=2020, symbol_map={"Aktien": "URTH"})
        s.commit()
        sub = s.get(AssetClassAnnualReturn, "sub-ch")
        top = s.query(AssetClassAnnualReturn).filter(AssetClassAnnualReturn.sub_asset_class.is_(None)).all()
    assert res["processed"][0]["action"] == "created"
    assert (sub.return_bps, sub.source) == (380, "backfill:stooq:^smi")
    assert [(t.asset_class, t.return_bps) for t in top] == [("Aktien", 1250)]


def test_backfill_overwrite_false_does_not_skip_because_of_sub_asset_row(sf):
    _seed_sub(sf)
    with sf() as s:
        res = backfill_annual_returns(s, _Agg(), from_year=2020, to_year=2020,
                                      symbol_map={"Aktien": "URTH"}, overwrite=False)
        s.commit()
    assert res["processed"][0]["action"] == "created"


def test_admin_put_and_get_keep_sub_asset_rows_separate(session_factory):  # noqa: F811
    from main import app
    from test_system_admin_audit_trail import _client

    _seed_sub(session_factory, year=2019)
    try:
        with _client(session_factory) as client:
            put = client.put("/admin/system/annual-returns/2019/Aktien", json={"return_bps": 1250})
            listing = client.get("/admin/system/annual-returns")
    finally:
        app.dependency_overrides.clear()
    assert put.status_code == 200, put.text
    with session_factory() as s:
        sub = s.get(AssetClassAnnualReturn, "sub-ch")
        tops = s.query(AssetClassAnnualReturn).filter(AssetClassAnnualReturn.sub_asset_class.is_(None)).all()
    assert sub.return_bps == 380
    assert [(t.year, t.asset_class, t.return_bps) for t in tops] == [(2019, "Aktien", 1250)]
    assert listing.json()["2019"]["Aktien"]["return_bps"] == 1250


def test_admin_get_lists_no_sub_asset_row_as_top_level(session_factory):  # noqa: F811
    from main import app
    from test_system_admin_audit_trail import _client

    _seed_sub(session_factory, year=2017)
    try:
        with _client(session_factory) as client:
            listing = client.get("/admin/system/annual-returns")
    finally:
        app.dependency_overrides.clear()
    assert "2017" not in listing.json()
