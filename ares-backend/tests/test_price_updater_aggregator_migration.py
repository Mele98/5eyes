"""P14: Test fuer price_updater.py-Migration auf den Multi-Source-Aggregator.

Verifiziert:
- `_fetch_symbol_points()` ruft `fetch_latest_prices_via_aggregator` und
  konvertiert das Output in `(price_date, price_rappen, source, symbol,
  symbol_source)` (A1209b-01: ein Abrufweg fuer alle Anbieter).
- Provider-Routing: "aggregator" ueber die Kette, jeder eingebaute Anbieter
  ueber seine Provider-Klasse.
- Fehler im Aggregator-Layer werden als symbol_errors zurueckgegeben.
"""
from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import price_updater


# ============================================================================
# _fetch_symbol_points (A1209b-01: der eine Abrufweg, auch fuer "aggregator")
# ============================================================================


def _via(return_value=None, side_effect=None):
    return patch.object(price_updater, "fetch_latest_prices_via_aggregator",
                        return_value=return_value, side_effect=side_effect)


def test_aggregator_symbol_points_maps_resolved_to_tuples():
    bars = {"UBSG.SW": object(), "AAPL": object()}  # A1209c-01: Balken werden durchgereicht
    fake_resolved = {
        "UBSG.SW": {"price_date": "2026-05-08", "price_rappen": 2875, "source": "yfinance",
                    "symbol": "UBSG.SW", "symbol_source": "provider_response", "bar": bars["UBSG.SW"]},
        "AAPL": {"price_date": "2026-05-08", "price_rappen": 25010, "source": "stooq",
                 "symbol": "AAPL", "symbol_source": "request_echo", "bar": bars["AAPL"]},
    }
    with _via((fake_resolved, {})):
        points, errors = price_updater._fetch_symbol_points(["UBSG.SW", "AAPL"], provider="aggregator")
    assert points == {
        "UBSG.SW": ("2026-05-08", 2875, "yfinance", bars["UBSG.SW"]),
        "AAPL": ("2026-05-08", 25010, "stooq", bars["AAPL"]),
    }
    assert errors == {}


def test_aggregator_symbol_points_passes_failures_through():
    with _via(({}, {"XX": "symbol-not-found: XX"})):
        points, errors = price_updater._fetch_symbol_points(["XX"], provider="aggregator")
    assert points == {}
    assert errors == {"XX": "symbol-not-found: XX"}


def test_aggregator_symbol_points_handles_aggregator_crash():
    """Wenn fetch_latest_prices_via_aggregator selbst eine Exception wirft,
    werden alle Symbole als Fehler zurueckgegeben — kein Crash."""
    with _via(side_effect=RuntimeError("aggregator init failed")):
        points, errors = price_updater._fetch_symbol_points(["A", "B"], provider="aggregator")
    assert points == {}
    assert set(errors.keys()) == {"A", "B"}
    assert "aggregator init failed" in errors["A"]


def test_aggregator_symbol_points_empty_source_falls_back_to_aggregator_label():
    """Wenn die source leer ist, sollte 'aggregator' als Label gesetzt werden."""
    with _via(({"X": {"price_date": "2026-05-08", "price_rappen": 100, "source": ""}}, {})):
        points, _ = price_updater._fetch_symbol_points(["X"], provider="aggregator")
    assert points["X"][2] == "aggregator"


# ============================================================================
# Provider-Routing: jeder Anbieter ueber denselben Weg
# ============================================================================


@pytest.mark.parametrize("name,expected", [("aggregator", None), ("yfinance", "yfinance"),
                                           ("stooq", "stooq"), ("twelvedata", "twelvedata")])
def test_every_provider_routes_through_the_one_fetch_path(name, expected):
    with _via(({}, {})) as call:
        price_updater._fetch_symbol_points(["UBSG.SW"], provider=name)
    assert call.call_count == 1
    assert call.call_args.args == (["UBSG.SW"],)
    assert call.call_args.kwargs["provider"] == expected


def test_fallback_aggregator_skipped_if_same_as_primary(monkeypatch):
    """Wenn primary == fallback == 'aggregator', laeuft Fallback NICHT
    (waere doppelte Anfrage). Existierendes Verhalten wird beibehalten."""
    monkeypatch.setattr(price_updater, "PRICE_SOURCE", "aggregator")
    monkeypatch.setattr(price_updater, "FALLBACK_PRICE_SOURCE", "aggregator")
    assert price_updater._fallback_configured() is False


def test_unknown_provider_returns_friendly_error():
    with _via(({}, {})) as call:
        points, errors = price_updater._fetch_symbol_points(["X"], provider="nonexistent")
    assert call.call_count == 0
    assert points == {}
    assert "nicht implementiert" in errors["X"]
