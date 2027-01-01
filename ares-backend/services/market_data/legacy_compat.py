"""Legacy-Compat Layer fuer den Multi-Source-Aggregator.

Zweck: der EINE Abrufweg der Produktkurse (``price_updater``). Jeder
Anbieter des Preis-Updaters (yfinance, stooq, twelvedata bzw. der ganze
Aggregator) laeuft ueber einen MarketDataAggregator (P5) + Cache (P6) und
damit ueber die Provider-Klassen (A1209b-01); es gibt keinen zweiten
Abrufcode.

    from services.market_data.legacy_compat import fetch_latest_prices_via_aggregator
    resolved, failures = fetch_latest_prices_via_aggregator(symbols)

Output-Format:
    resolved = {
        "UBSG.SW": {
            "price_date": "2026-05-08",       # ISO
            "price_rappen": 2875,             # Close in Rappen (base.market_units)
            "source": "yfinance|stooq|...",
            "symbol": "UBSG.SW",              # Symbol des Balkens (A1209b-01)
            "symbol_source": "provider_response|request_echo",
            "bar": Bar,                       # A1209c-01: gestempelter Balken
        },
        ...
    }
    failures = {"XX0000": "Provider error message"}
"""
from __future__ import annotations

import logging
import time
from datetime import date as Date
from datetime import datetime, timezone
from typing import Any, Callable

from .aggregator import PRICE_DECIMALS, MarketDataAggregator, bar_symbol_source, market_units
from .exceptions import AuthoritativeSymbolNotFound, ProviderError, RateLimitError, SymbolNotFound

logger = logging.getLogger(__name__)

# N-862-4 (Audit 2026-11/06): Markiert Fehler, bei denen die massgebliche
# Quelle (authoritative, z. B. Bloomberg) bzw. eine ungueltige explizite
# Aggregator-Konfiguration die Ursache ist. Der Preis-Updater faellt fuer
# so markierte Symbole NICHT auf seinen eigenen Fallback (stooq) zurueck.
AUTHORITATIVE_FAILURE_MARKER = "[AUTHORITATIVE_SOURCE_FAILED]"
# Fehlercode (provider_code) fuer eine ungueltige explizite Konfiguration.
AGGREGATOR_CONFIGURATION_INVALID = "AGGREGATOR_CONFIGURATION_INVALID"


def fetch_latest_prices_via_aggregator(
    symbols: list[str],
    on_date: Date | None = None,
    aggregator: MarketDataAggregator | None = None,
    cached: Any | None = None,
    *,
    provider: str | None = None,
    should_stop: Callable[[], bool] | None = None,
    stopped_message: str = "",
    pause_seconds: float = 0.0,
) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    """Letzter Kurs je Symbol ueber den Aggregator.

    Args:
        symbols: Liste der Symbol-Strings (z.B. ['UBSG.SW', 'AAPL']).
        on_date: optional Datum (default heute UTC).
        aggregator: optional vorgebauter Aggregator (sonst build_default).
        cached: optional CachedAggregator (sonst direkt Aggregator).
        provider: ohne vorgebauten Aggregator genau dieser eingebaute Anbieter
            (``build_provider_aggregator``), sonst die konfigurierte Kette.
        should_stop: Abbruchsignal zwischen zwei Symbolen (Zeitlimit des
            Aufrufers, Codex H-287 B5); die restlichen Symbole erhalten
            ``stopped_message``.
        pause_seconds: Pause vor jedem Abruf ausser dem ersten (Drosselung
            eines Anbieters ohne Batch-Abruf, z. B. Stooq).

    Returns:
        (resolved, failures). ``resolved`` traegt Symbol und Symbolherkunft
        des Balkens; geprueft wird die Identitaet auf der Schreibseite
        (``price_updater.upsert_price_history``, A1209b-01).

    Notiz: aggregator hat eingebauten Fallback (yfinance -> stooq -> ...)
    inklusive Cache, daher pro Symbol nur 1 Aufruf.
    """
    cleaned = [s.strip() for s in (symbols or []) if s and s.strip()]
    if not cleaned:
        return {}, {}

    target_date = on_date or datetime.now(timezone.utc).date()
    fetcher = cached if cached is not None else aggregator
    if fetcher is None:
        # Lazy default-Aggregator (ohne Cache; Cache braucht DB-Session-Factory)
        from .factory import ProviderConfigurationError, build_default_aggregator, build_provider_aggregator
        try:
            fetcher = build_provider_aggregator(provider) if provider else build_default_aggregator()
        except ProviderConfigurationError as exc:
            # Explizite Konfiguration nicht erfuellbar (W2-804-02, N-862-3):
            # fail-closed, auch kein Fallback im Preis-Updater.
            message = f"{AUTHORITATIVE_FAILURE_MARKER} [{AGGREGATOR_CONFIGURATION_INVALID}] {exc}"
            return {}, {symbol: message for symbol in cleaned}

    resolved: dict[str, dict[str, Any]] = {}
    failures: dict[str, str] = {}

    for index, symbol in enumerate(cleaned):
        if should_stop is not None and should_stop():
            for rest in cleaned[index:]:
                failures[rest] = stopped_message
            break
        if index > 0 and pause_seconds > 0:
            time.sleep(pause_seconds)
        try:
            bar = fetcher.get_eod(symbol, target_date)
        except AuthoritativeSymbolNotFound as exc:
            failures[symbol] = f"{AUTHORITATIVE_FAILURE_MARKER} symbol-not-found: {exc}"
            continue
        except SymbolNotFound as exc:
            failures[symbol] = f"symbol-not-found: {exc}"
            continue
        except RateLimitError as exc:
            failures[symbol] = f"rate-limited: {exc}"
            continue
        except ProviderError as exc:
            marker = f"{AUTHORITATIVE_FAILURE_MARKER} " if getattr(exc, "authoritative_failure", False) else ""
            failures[symbol] = f"{marker}provider-error: {exc}"
            continue
        except Exception as exc:  # noqa: BLE001
            logger.warning("aggregator unexpected error for %s: %s", symbol, exc)
            failures[symbol] = f"unexpected: {exc}"
            continue
        # OR-1 / A1209c-03: die eine Rappen-Regel (Dezimaltext, exakt half-up).
        price_rappen = market_units(getattr(bar, "close", None), PRICE_DECIMALS)
        if price_rappen is None:
            failures[symbol] = f"price-conversion: kein Dezimalkurs ({getattr(bar, 'close', None)!r})"
            continue
        resolved[symbol] = {
            "price_date": bar.date.isoformat(),
            "price_rappen": price_rappen,
            "source": bar.source or "aggregator",
            "symbol": bar.symbol,
            "symbol_source": bar_symbol_source(bar),
            # A1209c-01: der Balken selbst -- nur er belegt Symbol und Herkunft
            # an der Schreibseite (``upsert_price_history``).
            "bar": bar,
        }
    return resolved, failures
