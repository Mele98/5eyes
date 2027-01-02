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
from functools import partial
from datetime import date as Date

import pytest

import price_updater
from config import settings
from models.review import Product
from tests.market_data_fake_support import fake_symbol_fetch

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
    _wait_until_idle()


def _wait_until_idle(seconds: float = 3.0) -> None:
    """Codex H-287 (B5): je Anbieter lebt hoechstens ein Arbeits-Thread; der
    naechste Test darf erst starten, wenn er beendet ist."""
    count = getattr(price_updater, "provider_inflight_count", lambda: 0)
    end = time.monotonic() + seconds
    while (count() or _live_workers()) and time.monotonic() < end:
        time.sleep(0.01)


def _fetch(monkeypatch, by_provider):
    fake, calls = fake_symbol_fetch(by_provider)
    monkeypatch.setattr(price_updater, "_fetch_symbol_points", fake)
    return calls


def test_hanging_providers_end_within_the_deadline_with_german_reason(monkeypatch, limits):
    calls: list[str] = []

    def hanging(name):
        def fetch(symbols):
            calls.append(name)
            limits.wait(HANG_SECONDS)
            return {"*": (Date.today().isoformat(), 1234500, name)}, {}
        return fetch

    _fetch(monkeypatch, {"yfinance": hanging("yfinance"), "stooq": hanging("stooq")})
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
    _fetch(monkeypatch, {"yfinance": ({"*": (Date.today().isoformat(), 1234500, "yfinance")}, {})})
    points, failures = price_updater.fetch_latest_prices_batch([_product("p-1", "UBSG")])
    assert failures == {} and points["p-1"].price_rappen == 1234500


def test_provider_exception_stays_a_per_symbol_error(monkeypatch, limits):
    def boom(*_a, **_k):
        raise RuntimeError("Verbindung abgelehnt")

    monkeypatch.setattr(price_updater, "fetch_latest_prices_via_aggregator", boom)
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


# --- Codex H-287 (17.12.), B5: das Zeitlimit begrenzt auch die Arbeit ---------

def _live_workers() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name.startswith("price-provider-") and t.is_alive()]


def test_repeated_timeouts_keep_one_worker_per_provider_and_recover(limits):
    """Codex-Gegenprobe ``bounded``: ein haengender Anbieter, drei Folgeaufrufe.

    Ohne Begrenzung leben danach drei Arbeits-Threads. Jetzt: einer; die
    Folgeaufrufe bekommen sofort einen lesbaren Teilfehler; nach dem Ende
    des haengenden Aufrufs liefert derselbe Anbieter wieder Kurse."""
    started: list[str] = []

    def stalled(symbols, **_kwargs):
        started.append(threading.current_thread().name)
        limits.wait(HANG_SECONDS)
        return {}, {}

    call = price_updater._call_provider_with_deadline
    results = []
    durations = []
    for _ in range(3):
        t0 = time.monotonic()
        results.append(call(stalled, ["S"], provider="synthetic", deadline=time.monotonic() + 0.3))
        durations.append(time.monotonic() - t0)

    assert len(started) == 1, f"{len(started)} Anbieteraufrufe gestartet statt 1"
    assert len(_live_workers()) == 1
    assert price_updater.provider_inflight_count() == 1
    for points, errors in results:
        assert points == {} and set(errors) == {"S"}
        assert errors["S"].startswith(price_updater.PROVIDER_TIMEOUT_PREFIX)
    assert "hat nicht innerhalb von" in results[0][1]["S"]
    for _points, errors in results[1:]:
        assert "früheren Abruf" in errors["S"] and "kein weiterer Abruf gestartet" in errors["S"]
    assert max(durations[1:]) < 0.2, f"Folgeaufruf wartete {max(durations[1:]):.2f} s"

    # Erholung: der haengende Aufruf endet, der Anbieter ist wieder frei.
    limits.set()
    _wait_until_idle()
    assert price_updater.provider_inflight_count() == 0 and _live_workers() == []
    assert call(lambda symbols: ({"S": 1}, {}), ["S"], provider="synthetic", deadline=time.monotonic() + 1) == ({"S": 1}, {})
    assert price_updater.provider_inflight_count() == 0


def test_other_provider_is_not_blocked_by_a_stalled_one(limits):
    call = price_updater._call_provider_with_deadline

    def stalled(symbols, **_kwargs):
        limits.wait(HANG_SECONDS)
        return {}, {}

    assert call(stalled, ["S"], provider="yfinance", deadline=time.monotonic() + 0.2)[0] == {}
    assert call(lambda symbols: ({"S": 2}, {}), ["S"], provider="stooq", deadline=time.monotonic() + 1) == ({"S": 2}, {})
    assert price_updater.provider_inflight_count() == 1


def test_parallel_refresh_waits_for_a_running_call_instead_of_stacking(limits):
    """Zwei Refreshes zur selben Zeit: der zweite wartet auf den laufenden
    Aufruf (innerhalb seines Budgets) und startet erst dann seinen eigenen."""
    peak = {"now": 0, "max": 0}
    lock = threading.Lock()

    def slow(symbols, **_kwargs):
        with lock:
            peak["now"] += 1
            peak["max"] = max(peak["max"], peak["now"])
        time.sleep(0.15)
        with lock:
            peak["now"] -= 1
        return {s: 7 for s in symbols}, {}

    out: list = []
    threads = [
        threading.Thread(target=lambda: out.append(
            price_updater._call_provider_with_deadline(slow, ["S"], provider="synthetic", deadline=time.monotonic() + 0.8)
        ))
        for _ in range(3)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(3)
    assert peak["max"] == 1, f"{peak['max']} gleichzeitige Aufrufe desselben Anbieters"
    assert out == [({"S": 7}, {})] * 3


def test_abandoned_stooq_batch_stops_before_the_next_symbol(monkeypatch, limits):
    """Nach dem Zeitlimit macht die Stooq-Schleife keine weiteren Abrufe
    (eine Schleife fuer alle Anbieter: ``legacy_compat``, A1209b-01)."""
    import services.market_data.factory as factory

    monkeypatch.setattr(settings, "stooq_batch_throttle_seconds", 0)
    fetched: list[str] = []

    class Hanging:
        def get_eod(self, symbol, _day):
            fetched.append(symbol)
            limits.wait(HANG_SECONDS)
            raise RuntimeError("keine Antwort")

    monkeypatch.setattr(factory, "build_provider_aggregator", lambda name: Hanging())
    _points, errors = price_updater._call_provider_with_deadline(
        partial(price_updater._fetch_symbol_points, provider="stooq"), ["A", "B", "C"], provider="stooq",
        deadline=time.monotonic() + 0.2, product_by_symbol={},
    )
    assert set(errors) == {"A", "B", "C"}
    limits.set()
    _wait_until_idle()
    assert fetched == ["A"], f"nach dem Zeitlimit weiter abgerufen: {fetched}"
