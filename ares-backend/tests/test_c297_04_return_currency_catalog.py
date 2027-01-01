"""Codex H-297 / C297-04: drei Buchstaben sind keine belegte Waehrung.

Befund (#1096): ``normalize_currency`` (return_provenance.py) pruefte nur drei
alphabetische Zeichen; ``ZZZ`` aus einer Provider-Reihe wurde als belegte
Renditewaehrung gespeichert (annual_returns_backfill._series_currency) und vom
Admin-PUT angenommen.

Vertrag: belegt ist nur eine Waehrung aus dem Waehrungskatalog von Ares
(ISO-4217-Tabelle ``CURRENCY_EXPONENTS``). Unbekannt -> Provenienz unbekannt
(None), Backfill schreibt nichts, Admin-PUT antwortet 422. Die Trennung
TR/PR bleibt unberuehrt.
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
from services.market_data.return_provenance import (  # noqa: E402
    DEFAULT_PROXY_CURRENCY,
    KNOWN_RETURN_CURRENCIES,
    SEED_CURRENCY,
    normalize_currency,
    resolve_row_provenance,
)


@pytest.fixture()
def sf(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'c297_04.db'}")
    Base.metadata.create_all(bind=engine)
    yield sessionmaker(bind=engine, expire_on_commit=False)
    engine.dispose()


class _Agg:
    def __init__(self, bars_by_symbol):
        self._bars = bars_by_symbol
        self.providers = []

    @echo_symbol  # H-379: Balken tragen das angefragte Symbol
    def get_history(self, symbol, start, end):
        return list(self._bars.get(symbol, []))


def _bars(currency):
    return [SimpleNamespace(date=d, close=Decimal(c), adjusted_close=Decimal(c), currency=currency)
            for d, c in ((Date(2019, 12, 31), "100"), (Date(2020, 12, 31), "110"))]


@pytest.mark.parametrize("code", ["ZZZ", "zzz", "XXX", "ABC", "Franken", "", None])
def test_unknown_code_is_not_a_documented_currency(code):
    assert normalize_currency(code) is None


@pytest.mark.parametrize("code, expected", [("chf", "CHF"), (" usd ", "USD"), ("EUR", "EUR"), ("jpy", "JPY")])
def test_known_codes_are_normalised(code, expected):
    assert normalize_currency(code) == expected


def test_backfill_with_unknown_provider_currency_writes_nothing(sf):
    with sf() as s:
        res = backfill_annual_returns(s, _Agg({"ZZ1": _bars("ZZZ")}), from_year=2020, to_year=2020,
                                      symbol_map={"Aktien": "ZZ1"})
        s.commit()
    with sf() as s:
        assert s.query(AssetClassAnnualReturn).count() == 0
    assert any("Währung" in e["reason"] for e in res["errors"])


def test_backfill_with_known_provider_currency_still_writes_tr(sf, monkeypatch):  # Kontrolle
    from services.market_data import return_provenance as rp

    # D1-12: ein eigenes Symbol braucht einen hinterlegten Handelsplatz (nur fuer den Test).
    monkeypatch.setitem(rp.PROXY_TRADING_VENUES, "CH1", "XNYS")
    with sf() as s:
        backfill_annual_returns(s, _Agg({"CH1": _bars("chf")}), from_year=2020, to_year=2020,
                                symbol_map={"Aktien": "CH1"})
        s.commit()
    with sf() as s:
        (row,) = s.query(AssetClassAnnualReturn).all()
    assert (row.return_currency, row.return_basis) == ("CHF", "TR")


def test_stored_unknown_code_resolves_to_unknown_provenance():
    row = SimpleNamespace(source="admin", sub_asset_class=None, return_currency="ZZZ", return_basis="PR")
    assert resolve_row_provenance(row) == (None, "PR")


def test_local_symbol_and_source_contracts_use_known_currencies():
    from services.market_data.symbol_catalog import SUB_ASSET_CATALOG

    assert SEED_CURRENCY in KNOWN_RETURN_CURRENCIES
    assert set(DEFAULT_PROXY_CURRENCY.values()) <= KNOWN_RETURN_CURRENCIES
    assert {sub.currency for sub in SUB_ASSET_CATALOG.values()} <= KNOWN_RETURN_CURRENCIES


def test_admin_put_rejects_unknown_currency(session_factory):  # noqa: F811
    from main import app
    from test_system_admin_audit_trail import _client

    try:
        with _client(session_factory) as client:
            bad = client.put("/admin/system/annual-returns/2019/Aktien",
                             json={"return_bps": 100, "return_currency": "ZZZ", "return_basis": "TR"})
            listing = client.get("/admin/system/annual-returns")
    finally:
        app.dependency_overrides.clear()
    assert bad.status_code == 422
    assert "bekannte Währung" in bad.json()["detail"]
    assert "2019" not in listing.json()


from test_optimizer_shadow_mode import session_factory  # noqa: E402,F401
