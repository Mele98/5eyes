"""H-292 BT-13 (RETURN-TIME-001): angebrochenes Jahr als Jahresrendite gespeichert.

Befund: Der Backfill akzeptierte das laufende Jahr; die Rendite bis zum letzten
Handelstag (z. B. Ende Q1) wurde als volle Jahresrendite gespeichert. Auch ein
fehlender Dezember-Kurs (letzter Kurs im Herbst) ergab eine "Jahresrendite".
Fix: nur abgeschlossene Kalenderjahre; Jahresendkurs ab dem 20.12.; Admin-PUT
lehnt nicht abgeschlossene Jahre mit 422 ab.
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
from services.market_data.sub_asset_backfill import backfill_sub_asset_annual_returns  # noqa: E402
from test_optimizer_shadow_mode import session_factory  # noqa: E402,F401


@pytest.fixture()
def sf(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'bt13.db'}")
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    yield factory
    engine.dispose()


def _bar(d, v):
    return SimpleNamespace(date=d, close=Decimal(v), adjusted_close=Decimal(v), currency="USD")


class _Agg:
    providers: list = []

    def __init__(self, bars):
        self._bars = bars

    @echo_symbol  # H-379: Balken tragen das angefragte Symbol
    def get_history(self, symbol, start, end):
        return list(self._bars)


def _count(factory):
    with factory() as s:
        return s.query(AssetClassAnnualReturn).count()


def test_running_year_is_not_stored_even_with_december_bar(sf):
    # as_of im laufenden Jahr: auch ein Kurs vom 20.12. ist kein Jahresende.
    bars = [_bar(Date(2025, 12, 31), "100"), _bar(Date(2026, 12, 20), "95")]
    with sf() as s:
        res = backfill_annual_returns(s, _Agg(bars), from_year=2026, to_year=2026,
                                      symbol_map={"Aktien": "URTH"}, as_of=Date(2026, 12, 21))
        s.commit()
    assert res["summary"]["rows_written"] == 0
    assert [e["code"] for e in res["errors"]] == ["RETURN_YEAR_INCOMPLETE"]
    assert _count(sf) == 0


def test_completed_year_is_stored_after_new_year(sf):
    bars = [_bar(Date(2025, 12, 31), "100"), _bar(Date(2026, 12, 31), "95")]
    with sf() as s:
        res = backfill_annual_returns(s, _Agg(bars), from_year=2026, to_year=2026,
                                      symbol_map={"Aktien": "URTH"}, as_of=Date(2027, 1, 4))
        s.commit()
    assert res["summary"]["rows_written"] == 1
    assert res["processed"][0]["return_bps"] == -500


@pytest.mark.parametrize("stale", [Date(2020, 9, 30), Date(2020, 12, 19)])
def test_missing_december_close_is_not_a_year_return(sf, stale):
    bars = [_bar(Date(2019, 12, 31), "100"), _bar(stale, "90")]
    with sf() as s:
        res = backfill_annual_returns(s, _Agg(bars), from_year=2020, to_year=2020,
                                      symbol_map={"Aktien": "URTH"})
        s.commit()
    assert res["summary"]["rows_written"] == 0
    assert [e["code"] for e in res["errors"]] == ["RETURN_YEAR_END_BAR_MISSING"]


def test_stale_anchor_year_is_rejected(sf):
    bars = [_bar(Date(2019, 11, 29), "100"), _bar(Date(2020, 12, 30), "110")]
    with sf() as s:
        res = backfill_annual_returns(s, _Agg(bars), from_year=2020, to_year=2020,
                                      symbol_map={"Aktien": "URTH"})
    assert res["summary"]["rows_written"] == 0
    assert res["errors"][0]["code"] == "RETURN_YEAR_END_BAR_MISSING"
    # H-341: ``year`` = Renditejahr, ``year_end_of`` = Jahr des fehlenden Jahresendkurses.
    assert (res["errors"][0]["year"], res["errors"][0]["year_end_of"]) == (2020, 2019)


class _Prov:
    name = "yfinance"

    def __init__(self, pts):
        self._pts = pts

    @echo_symbol  # H-379: Balken tragen das angefragte Symbol
    def get_history(self, symbol, start, end):
        return [SimpleNamespace(date=d, close=Decimal(v), adjusted_close=None) for d, v in self._pts]


def test_sub_asset_backfill_refuses_incomplete_and_stale_years(sf):
    prov = _Prov([(Date(2024, 12, 31), "100"), (Date(2025, 12, 31), "110"), (Date(2026, 3, 31), "120")])
    agg = SimpleNamespace(providers=[prov])
    with sf() as s:
        res = backfill_sub_asset_annual_returns(s, agg, from_year=2025, to_year=2026,
                                                sub_asset_keys=["Aktien_EM"], as_of=Date(2026, 12, 21))
        s.commit()
    assert [p["year"] for p in res["processed"]] == [2025]
    assert [(e["year"], e["code"]) for e in res["errors"]] == [(2026, "RETURN_YEAR_INCOMPLETE")]
    prov2 = _Prov([(Date(2009, 12, 31), "100"), (Date(2010, 10, 29), "120")])
    with sf() as s:
        res2 = backfill_sub_asset_annual_returns(s, SimpleNamespace(providers=[prov2]), from_year=2010,
                                                 to_year=2010, sub_asset_keys=["Aktien_EM"])
    assert res2["summary"]["rows_written"] == 0
    assert res2["errors"][0]["code"] == "RETURN_YEAR_END_BAR_MISSING"


def test_admin_put_rejects_running_year(session_factory):  # noqa: F811
    from main import app
    from services.market_data.annual_returns_backfill import utc_today
    from test_system_admin_audit_trail import _client

    year = utc_today().year
    try:
        with _client(session_factory) as client:
            running = client.put(f"/admin/system/annual-returns/{year}/Aktien", json={"return_bps": 100})
            future = client.put(f"/admin/system/annual-returns/{year + 5}/Aktien", json={"return_bps": 100})
            past = client.put(f"/admin/system/annual-returns/{year - 1}/Aktien", json={"return_bps": 100})
    finally:
        app.dependency_overrides.clear()
    assert running.status_code == 422
    assert future.status_code == 422
    assert past.status_code == 200, past.text
