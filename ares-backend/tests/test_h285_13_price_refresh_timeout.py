"""H285-13: Kursaktualisierung ohne erreichbaren Anbieter blockiert nicht.

Audit: ``POST /admin/prices/refresh`` lief 449'555 ms, weil kein Anbieter
erreichbar war; die Anfrage blockierte so lange. Jetzt hat jeder
Anbieteraufruf (Primaer, Fallback) ein Zeitlimit und der ganze Abruf eine
Frist (Default 60 s); offene Kurse gelten als "Zeitlimit" (Fehler, deutsche
Meldung), bestehende Kurse bleiben unveraendert.

Die Anbieter sind hier Attrappen, die "haengen" (sleep).
"""
from __future__ import annotations

import threading
import time
from datetime import date as Date

import pytest

import price_updater
from config import settings
from models.review import Product

HANG_SECONDS = 4.0


def _product(pid: str, symbol: str) -> Product:
    return Product(
        id=pid, symbol=symbol, isin=None, product_name=f"Produkt {pid}", provider="Test",
        product_type="ETF", asset_class="Equities", currency="CHF", exchange_code="SW", is_active=1,
        created_at="2026-10-01T00:00:00.000Z", updated_at="2026-10-01T00:00:00.000Z",
    )


@pytest.fixture()
def limits(monkeypatch):
    for name, value in (("price_refresh_provider_timeout_seconds", 0.5), ("price_refresh_deadline_seconds", 0.8)):
        if hasattr(settings, name):  # ohne Fix fehlen die Felder: Test prueft dann die Blockade
            monkeypatch.setattr(settings, name, value)
    monkeypatch.setattr(price_updater, "PRICE_SOURCE", "yfinance")
    monkeypatch.setattr(price_updater, "FALLBACK_PRICE_SOURCE", "stooq")
    monkeypatch.setattr(price_updater, "primary_allows_fallback", lambda: True)
    release = threading.Event()
    yield release
    release.set()  # haengende Attrappen-Threads freigeben


def test_hanging_providers_end_within_the_deadline_with_german_reason(monkeypatch, limits):
    calls: list[str] = []

    def hanging(name):
        def fetch(symbols, **_kwargs):
            calls.append(name)
            limits.wait(HANG_SECONDS)
            return {s: (Date.today().isoformat(), 1234500, name) for s in symbols}, {}
        return fetch

    monkeypatch.setattr(price_updater, "_fetch_yfinance_symbol_points", lambda symbols: hanging("yfinance")(symbols))
    monkeypatch.setattr(price_updater, "_fetch_stooq_symbol_points", hanging("stooq"))
    started = time.monotonic()
    points, failures = price_updater.fetch_latest_prices_batch([_product("p-1", "UBSG"), _product("p-2", "NESN")])
    elapsed = time.monotonic() - started
    assert elapsed < 2.0, f"Abruf blockierte {elapsed:.1f} s"
    assert points == {}
    assert set(failures) == {"p-1", "p-2"}
    for failure in failures.values():
        assert price_updater.is_timeout_failure(failure), failure["error"]
        assert "hat nicht innerhalb von" in failure["error"] and "geantwortet" in failure["error"]
    assert calls[0] == "yfinance"  # Primaer zuerst; Fallback nur mit Restzeit


def test_fast_provider_is_unaffected(monkeypatch, limits):
    monkeypatch.setattr(
        price_updater, "_fetch_yfinance_symbol_points",
        lambda symbols: ({s: (Date.today().isoformat(), 1234500, "yfinance") for s in symbols}, {}),
    )
    points, failures = price_updater.fetch_latest_prices_batch([_product("p-1", "UBSG")])
    assert failures == {} and points["p-1"].price_rappen == 1234500


def test_provider_exception_stays_a_per_symbol_error(monkeypatch, limits):
    def boom(symbols):
        raise RuntimeError("Verbindung abgelehnt")

    monkeypatch.setattr(price_updater, "_fetch_yfinance_symbol_points", boom)
    monkeypatch.setattr(price_updater, "_fetch_stooq_symbol_points", lambda symbols, **_k: ({}, {}))
    _points, failures = price_updater.fetch_latest_prices_batch([_product("p-1", "UBSG")])
    assert "Verbindung abgelehnt" in failures["p-1"]["error"]
    assert not price_updater.is_timeout_failure(failures["p-1"])


def test_summary_counts_timeouts_and_explains_in_german():
    summary = {"failures": [
        {"product_id": "p-1", "error": price_updater._provider_timeout_message("yfinance", 30)},
        {"product_id": "p-2", "error": "Keine Kursdaten"},
    ]}
    price_updater.apply_timeout_summary(summary)
    assert summary["timed_out"] == 1
    assert summary["warnings"] and "Zeitlimit" in summary["warnings"][0]
    assert "höchstens" in summary["warnings"][0] and "unverändert" in summary["warnings"][0]


def test_defaults_bound_the_request_to_about_a_minute():
    assert settings.price_refresh_deadline_seconds == 60.0
    assert 0 < settings.price_refresh_provider_timeout_seconds <= settings.price_refresh_deadline_seconds
