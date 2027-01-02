from __future__ import annotations

import logging
import random
import threading
import time
from io import StringIO
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any
from urllib.parse import quote
from urllib.request import urlopen

import csv
import re

from sqlalchemy.orm import Session

from config import RESTORE_STAGED_CODE, RestoreStagedWritesBlocked, assert_restore_writes_allowed, settings
from database import SessionLocal, new_uuid, system_session
from models.review import PriceHistory, Product
from services.market_data_stack import get_market_data_provider_roles, get_market_data_setup_status
from services.product_market_data import (
    is_market_mapped,
    lookup_symbol_for_provider,
    provider_market_warning,
    resolve_market_profile,
)
from services.twelvedata_client import fetch_twelvedata_latest_prices
from services.market_data.legacy_compat import (
    AGGREGATOR_CONFIGURATION_INVALID,
    AUTHORITATIVE_FAILURE_MARKER,
    fetch_latest_prices_via_aggregator,
)

try:
    import yfinance as yf
except ImportError:  # pragma: no cover
    yf = None

try:
    from apscheduler.schedulers.background import BackgroundScheduler
    from apscheduler.triggers.cron import CronTrigger
except ImportError:  # pragma: no cover
    BackgroundScheduler = None
    CronTrigger = None


logger = logging.getLogger(__name__)
PRICE_SOURCE = settings.price_refresh_primary_provider
FALLBACK_PRICE_SOURCE = settings.price_refresh_fallback_provider
scheduler = None
_last_refresh_summary: dict[str, Any] | None = None


@dataclass(slots=True)
class PricePoint:
    price_date: str
    price_rappen: int
    currency: str
    source: str = PRICE_SOURCE
    # BBG-1 / Audit P2: gesetzt, wenn der Kurs NICHT vom Primaerprovider kommt,
    # sondern vom (erlaubten) Fallback. ``source`` nennt dann die tatsaechliche
    # Quelle, ``fallback_reason`` den Grund. None = Primaerquelle.
    fallback_reason: str | None = None


# BBG-1 / Audit 2026-11/06 P2: Nur diese Primaerprovider sind im Preis-Updater
# implementiert UND frei austauschbar. Steht der Primaerprovider auf einer
# lizenzierten bzw. massgeblichen Quelle (Bloomberg) oder auf einem unbekannten
# Namen, springt der konfigurierte Fallback NICHT ein: die Kurse duerfen nicht
# still von einer Gratisquelle kommen. Ein Tenant-konfigurierter, markierter
# Fallback fuer lizenzierte Quellen folgt mit der Tenant-Konfiguration (BBG-2).
FREE_PRICE_PROVIDERS = frozenset({"yfinance", "twelvedata", "stooq", "aggregator"})
LICENSED_PRICE_PROVIDERS = frozenset({"bloomberg"})
PRICE_PROVIDER_NOT_IMPLEMENTED = "PRICE_PROVIDER_NOT_IMPLEMENTED"
_ERROR_CODE_PATTERN = re.compile(r"\[([A-Z][A-Z0-9_]+)\]")


def _normalized_provider(value: Any) -> str:
    return str(value or "").strip().lower()


def primary_allows_fallback(provider: Any = None) -> bool:
    """True nur fuer freie, implementierte Primaerprovider."""
    name = _normalized_provider(PRICE_SOURCE if provider is None else provider)
    return name in FREE_PRICE_PROVIDERS and name not in LICENSED_PRICE_PROVIDERS


def _fallback_configured() -> bool:
    fallback = _normalized_provider(FALLBACK_PRICE_SOURCE)
    return bool(fallback) and fallback != _normalized_provider(PRICE_SOURCE)


def _error_code(message: Any) -> str | None:
    match = _ERROR_CODE_PATTERN.search(str(message or ""))
    return match.group(1) if match else None


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def parse_iso_date(value: str | None) -> date | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None


def resolve_lookup_symbol(product: Product) -> str | None:
    return resolve_market_profile(product).get("lookup_symbol")


def to_rappen(amount: Any) -> int:
    value = Decimal(str(amount)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return int(value * 100)


def _retry_backoff_seconds(attempt: int, base_delay: float) -> float:
    """MD-05: exponentielles Backoff + Jitter statt fixer Sleep-Dauer.

    Vorher: time.sleep(retry_delay_seconds) unveraendert bei jedem Versuch ->
    bei Rate-Limits/temporaeren Ausfaellen wird der Provider im selben Takt
    erneut angefragt (kein Backoff), und bei vielen parallelen Retries (z.B.
    Batch-Refresh ueber mehrere Prozesse) entsteht ein Thundering-Herd-Effekt
    (alle schlagen synchron zur selben Sekunde erneut auf).

    attempt ist 1-indiziert (der Versuch, der gerade fehlgeschlagen ist).
    Verdoppelt den Basis-Delay pro Versuch und addiert zufaelligen Jitter
    (0..50% des Basis-Delays), damit parallele Retries entzerrt werden.
    """
    base = max(0.0, float(base_delay or 0.0))
    backoff = base * (2 ** max(0, int(attempt) - 1))
    jitter = random.uniform(0.0, base * 0.5) if base > 0 else 0.0
    return backoff + jitter


def fetch_latest_price(product: Product) -> PricePoint:
    market_profile = resolve_market_profile(product)
    if market_profile.get("lookup_mode") == "synthetic_par":
        return PricePoint(
            price_date=date.today().isoformat(),
            price_rappen=int(market_profile.get("synthetic_price_rappen") or 100),
            currency=(market_profile.get("currency") or product.currency or "CHF"),
            source="synthetic_par",
        )

    if yf is None:
        raise RuntimeError("yfinance ist nicht installiert. Bitte requirements.txt installieren.")

    lookup_symbol = str(market_profile.get("lookup_symbol") or "").strip() or None
    if not lookup_symbol:
        raise ValueError("Produkt hat weder Symbol noch ISIN")

    last_error: Exception | None = None
    for attempt in range(1, settings.price_refresh_max_attempts + 1):
        try:
            ticker = yf.Ticker(lookup_symbol)
            history = ticker.history(period="5d", interval="1d", auto_adjust=False, actions=False)
            if history is None or history.empty or "Close" not in history:
                raise ValueError(f"Keine Kursdaten für {lookup_symbol} gefunden")

            closes = history["Close"].dropna()
            if closes.empty:
                raise ValueError(f"Keine gültigen Schlusskurse für {lookup_symbol} gefunden")

            last_index = closes.index[-1]
            raw_price = closes.iloc[-1]
            if raw_price is None:
                raise ValueError(f"Ungültiger Schlusskurs für {lookup_symbol}")

            price_rappen = to_rappen(raw_price)
            # MD-02: nicht-positiver Kurs ist kein gültiger Preis -> als Fehlversuch
            # behandeln (Retry/last_error), nicht als 0-Kurs zurückgeben.
            if price_rappen <= 0:
                raise ValueError(f"Nicht-positiver Schlusskurs ({raw_price}) für {lookup_symbol}")

            return PricePoint(
                price_date=getattr(last_index, "strftime", lambda x: str(last_index))("%Y-%m-%d"),
                price_rappen=price_rappen,
                currency=(product.currency or "CHF"),
            )
        except Exception as exc:
            last_error = exc
            logger.warning(
                "Price fetch attempt %s/%s failed for %s: %s",
                attempt,
                settings.price_refresh_max_attempts,
                lookup_symbol,
                exc,
            )
            if attempt < settings.price_refresh_max_attempts:
                # MD-05: exponentielles Backoff + Jitter statt fixer Sleep-Dauer.
                time.sleep(_retry_backoff_seconds(attempt, settings.price_refresh_retry_delay_seconds))

    raise RuntimeError(f"Preisabruf für {lookup_symbol} fehlgeschlagen: {last_error}") from last_error


def _download_frame_for_symbol(history: Any, symbol: str) -> Any:
    if history is None or getattr(history, "empty", False):
        raise ValueError(f"Keine Kursdaten fuer {symbol} gefunden")
    columns = getattr(history, "columns", None)
    if columns is None:
        raise ValueError(f"Download-Payload fuer {symbol} enthaelt keine Spalten")
    nlevels = int(getattr(columns, "nlevels", 1) or 1)
    if nlevels <= 1:
        return history
    try:
        if symbol in set(columns.get_level_values(0)):
            return history[symbol]
    except Exception:
        pass
    try:
        if symbol in set(columns.get_level_values(nlevels - 1)):
            return history.xs(symbol, axis=1, level=nlevels - 1)
    except Exception:
        pass
    raise ValueError(f"Ticker {symbol} nicht im Batch-Download enthalten")


def _latest_close_point_from_frame(frame: Any, symbol: str) -> tuple[str, int]:
    closes = frame["Close"].dropna()
    if closes is None or closes.empty:
        raise ValueError(f"Keine gueltigen Schlusskurse fuer {symbol} gefunden")
    last_index = closes.index[-1]
    raw_price = closes.iloc[-1]
    if raw_price is None:
        raise ValueError(f"Ungueltiger Schlusskurs fuer {symbol}")
    return (
        getattr(last_index, "strftime", lambda x: str(last_index))("%Y-%m-%d"),
        to_rappen(raw_price),
    )


def _stooq_symbol(symbol: str) -> str:
    raw = str(symbol or "").strip().lower()
    if not raw:
        raise ValueError("Leeres Symbol fuer Stooq-Fallback")
    if "." in raw or "=" in raw:
        return raw
    return raw + ".us"


def fetch_stooq_price(symbol: str, *, currency: str | None = None) -> PricePoint:
    stooq_symbol = _stooq_symbol(symbol)
    url = f"https://stooq.com/q/l/?s={quote(stooq_symbol, safe='')}&f=sd2t2ohlcvn&e=csv"
    with urlopen(url, timeout=10) as response:
        payload = response.read().decode("utf-8", errors="replace")
    rows = [row for row in csv.reader(StringIO(payload)) if row]
    if not rows or len(rows[-1]) < 6:
        raise ValueError(f"Keine Stooq-Kursdaten fuer {symbol} gefunden")
    last = rows[-1]
    price_date = str(last[1] or "").strip()
    close_value = str(last[5] or "").strip()
    if not price_date or not close_value or close_value == "N/D":
        raise ValueError(f"Keine gueltigen Stooq-Kursdaten fuer {symbol} gefunden")
    return PricePoint(
        price_date=price_date,
        price_rappen=to_rappen(close_value),
        currency=(currency or "CHF"),
        source=FALLBACK_PRICE_SOURCE,
    )


def _fetch_yfinance_symbol_points(symbols: list[str]) -> tuple[dict[str, tuple[str, int, str]], dict[str, str]]:
    if yf is None:
        return {}, {symbol: "yfinance ist nicht installiert. Bitte requirements.txt installieren." for symbol in symbols}
    try:
        history = yf.download(
            tickers=" ".join(symbols),
            period="5d",
            interval="1d",
            auto_adjust=False,
            actions=False,
            threads=False,
            group_by="ticker",
            progress=False,
        )
        symbol_points: dict[str, tuple[str, int, str]] = {}
        symbol_errors: dict[str, str] = {}
        for symbol in symbols:
            try:
                frame = _download_frame_for_symbol(history, symbol)
                price_date, price_rappen = _latest_close_point_from_frame(frame, symbol)
                symbol_points[symbol] = (price_date, price_rappen, "yfinance")
            except Exception as exc:
                symbol_errors[symbol] = str(exc)
        return symbol_points, symbol_errors
    except Exception as exc:
        return {}, {symbol: str(exc) for symbol in symbols}


def _fetch_stooq_symbol_points(
    symbols: list[str],
    *,
    product_by_symbol: dict[str, list[Product]],
) -> tuple[dict[str, tuple[str, int, str]], dict[str, str]]:
    symbol_points: dict[str, tuple[str, int, str]] = {}
    symbol_errors: dict[str, str] = {}
    for index, symbol in enumerate(symbols):
        if provider_call_abandoned():
            # Codex H-287 (B5): Aufrufer hat das Zeitlimit gemeldet -> keine
            # weiteren Netzabrufe fuer ein verworfenes Ergebnis.
            for rest in symbols[index:]:
                symbol_errors[rest] = _provider_timeout_message("stooq", 0)
            break
        # Mega-Audit (2026-08-04): ohne diese Pause feuert dieser Loop eine
        # ungebremste Serie von HTTP-GETs gegen Stooq ab -- am staerksten
        # genau dann, wenn der PRIMARY-Provider bereits ausfaellt und ALLE
        # Symbole hierher zurueckfallen. Keine Pause vor dem ERSTEN Request.
        if index > 0 and settings.stooq_batch_throttle_seconds > 0:
            time.sleep(settings.stooq_batch_throttle_seconds)
        try:
            currency = None
            products = product_by_symbol.get(symbol) or []
            if products:
                currency = products[0].currency
            stooq_point = fetch_stooq_price(symbol, currency=currency)
            symbol_points[symbol] = (stooq_point.price_date, stooq_point.price_rappen, stooq_point.source)
        except Exception as exc:
            symbol_errors[symbol] = str(exc)
    return symbol_points, symbol_errors


def _collect_symbol_points(
    resolved: dict[str, dict[str, Any]],
    *,
    default_source: str,
) -> tuple[dict[str, tuple[str, int, str]], dict[str, str]]:
    """MD-02: Provider-Payloads in symbol_points überführen, OHNE einen fehlenden
    Preis via 'or 0' als gültigen 0-Kurs zu maskieren. Nicht-positive oder nicht
    parsebare price_rappen landen in symbol_errors, damit das Produkt sauber als
    'failed' gezählt wird statt einen 0-Kurs zu persistieren.
    """
    symbol_points: dict[str, tuple[str, int, str]] = {}
    symbol_errors: dict[str, str] = {}
    for symbol, payload in resolved.items():
        raw = payload.get("price_rappen")
        try:
            price_rappen = int(raw)
        except (TypeError, ValueError):
            price_rappen = 0
        source = str(payload.get("source") or default_source)
        if price_rappen <= 0:
            symbol_errors[symbol] = (
                f"Ungültiger Kurs (price_rappen={raw!r}) von {source} verworfen."
            )
            continue
        symbol_points[symbol] = (
            str(payload.get("price_date") or ""),
            price_rappen,
            source,
        )
    return symbol_points, symbol_errors


def _fetch_twelvedata_symbol_points(symbols: list[str]) -> tuple[dict[str, tuple[str, int, str]], dict[str, str]]:
    try:
        resolved, failures = fetch_twelvedata_latest_prices(symbols)
    except Exception as exc:
        return {}, {symbol: str(exc) for symbol in symbols}
    symbol_points, symbol_errors = _collect_symbol_points(resolved, default_source="twelvedata")
    for symbol, message in failures.items():
        symbol_errors.setdefault(symbol, str(message))
    return symbol_points, symbol_errors


def _fetch_aggregator_symbol_points(symbols: list[str]) -> tuple[dict[str, tuple[str, int, str]], dict[str, str]]:
    """P14: Multi-Source-Aggregator-Pfad (yfinance + stooq + alphavantage + ...).

    Drop-in fuer die direkten Provider-Pfade. Wird gewaehlt wenn
    PRICE_REFRESH_PRIMARY_PROVIDER (oder _FALLBACK_) = "aggregator".
    """
    try:
        resolved, failures = fetch_latest_prices_via_aggregator(symbols)
    except Exception as exc:  # noqa: BLE001
        return {}, {symbol: str(exc) for symbol in symbols}
    symbol_points, symbol_errors = _collect_symbol_points(resolved, default_source="aggregator")
    for symbol, message in failures.items():
        symbol_errors.setdefault(symbol, str(message))
    return symbol_points, symbol_errors


def _fetch_bloomberg_symbol_points(symbols: list[str]) -> tuple[dict[str, tuple[str, int, str]], dict[str, str]]:
    """BBG-1 / Audit P2: Der Preis-Updater hat (noch) keinen Bloomberg-Abruf.

    Der Request-Aufbau folgt in BBG-3; bis dahin meldet jeder Kurs
    eindeutig "nicht verfuegbar" mit Code. Ohne Kurs springt wegen
    LICENSED_PRICE_PROVIDERS auch kein Gratis-Fallback ein.
    """
    message = (
        "Preisprovider bloomberg nicht verfügbar [BLOOMBERG_REQUEST_NOT_IMPLEMENTED]: "
        "Kursabruf ueber Bloomberg ist noch nicht implementiert (BBG-3)."
    )
    return {}, {symbol: message for symbol in symbols}


def _append_market_warning(message: str | None, *warnings: str | None) -> str:
    base = str(message or "").strip() or "Unbekannter Preisfehler"
    seen = {base}
    parts = [base]
    for warning in warnings:
        hint = str(warning or "").strip()
        if not hint or hint in seen:
            continue
        seen.add(hint)
        parts.append(f"Hinweis: {hint}")
    return " ".join(parts)


def _fetch_primary_symbol_points(
    symbols: list[str],
    *,
    product_by_symbol: dict[str, list[Product]],
) -> tuple[dict[str, tuple[str, int, str]], dict[str, str]]:
    provider = str(PRICE_SOURCE or "").strip().lower()
    if provider == "yfinance":
        return _fetch_yfinance_symbol_points(symbols)
    if provider == "twelvedata":
        return _fetch_twelvedata_symbol_points(symbols)
    if provider == "stooq":
        return _fetch_stooq_symbol_points(symbols, product_by_symbol=product_by_symbol)
    if provider == "aggregator":
        return _fetch_aggregator_symbol_points(symbols)
    if provider == "bloomberg":
        return _fetch_bloomberg_symbol_points(symbols)
    return {}, {
        symbol: f"Preisprovider {provider or 'unbekannt'} ist nicht implementiert [{PRICE_PROVIDER_NOT_IMPLEMENTED}]."
        for symbol in symbols
    }


def _fetch_fallback_symbol_points(
    symbols: list[str],
    *,
    product_by_symbol: dict[str, list[Product]],
) -> tuple[dict[str, tuple[str, int, str]], dict[str, str]]:
    provider = str(FALLBACK_PRICE_SOURCE or "").strip().lower()
    if not provider or provider == str(PRICE_SOURCE or "").strip().lower():
        return {}, {}
    if provider == "stooq":
        return _fetch_stooq_symbol_points(symbols, product_by_symbol=product_by_symbol)
    if provider == "yfinance":
        return _fetch_yfinance_symbol_points(symbols)
    if provider == "twelvedata":
        return _fetch_twelvedata_symbol_points(symbols)
    if provider == "aggregator":
        return _fetch_aggregator_symbol_points(symbols)
    return {}, {symbol: f"Fallback-Provider {provider} ist nicht implementiert." for symbol in symbols}


# H285-13: Zeitlimit je Anbieteraufruf und fuer den ganzen Abruf.
PROVIDER_TIMEOUT_PREFIX = "Zeitlimit:"


def _provider_timeout_message(provider: str, seconds: float) -> str:
    return (
        f"{PROVIDER_TIMEOUT_PREFIX} Kursanbieter {_normalized_provider(provider) or 'unbekannt'} hat nicht "
        f"innerhalb von {max(0, int(round(seconds)))} s geantwortet; kein Kurs abgerufen."
    )


def _provider_busy_message(provider: str, seconds: float) -> str:
    return (
        f"{PROVIDER_TIMEOUT_PREFIX} Kursanbieter {_normalized_provider(provider) or 'unbekannt'} arbeitet seit "
        f"{max(0, int(round(seconds)))} s an einem früheren Abruf, der noch nicht beendet ist; "
        "kein weiterer Abruf gestartet, kein Kurs abgerufen. Bitte später erneut aktualisieren."
    )


class _ProviderCall:
    """Ein laufender Anbieteraufruf (hoechstens einer je Anbieter)."""

    def __init__(self) -> None:
        self.started = time.monotonic()
        self.abandoned = threading.Event()  # Aufrufer hat das Warten aufgegeben
        self.outcome: dict[str, Any] = {}
        self.thread: threading.Thread | None = None


# Codex H-287 (B5): das Zeitlimit beendete nur das Warten. Jeder weitere
# Refresh startete einen neuen Thread, waehrend die alten weiterliefen. Jetzt
# gibt es je Anbieter hoechstens EINEN Arbeits-Thread: solange er lebt, startet
# kein zweiter (keine Warteschlange von Threads).
_PROVIDER_INFLIGHT_LOCK = threading.Lock()
_PROVIDER_INFLIGHT: dict[str, _ProviderCall] = {}
_PROVIDER_CALL_LOCAL = threading.local()


def provider_call_abandoned() -> bool:
    """True im Arbeits-Thread, sobald sein Aufrufer das Zeitlimit gemeldet hat.

    Anbieter-Schleifen fragen das zwischen zwei Symbolen ab und hoeren auf,
    statt fuer ein verworfenes Ergebnis weiter Netzabrufe zu machen."""
    call = getattr(_PROVIDER_CALL_LOCAL, "call", None)
    return bool(call is not None and call.abandoned.is_set())


def provider_inflight_count() -> int:
    with _PROVIDER_INFLIGHT_LOCK:
        return sum(1 for call in _PROVIDER_INFLIGHT.values() if call.thread is not None and call.thread.is_alive())


def _call_provider_with_deadline(fetch, symbols: list[str], *, provider: str, deadline: float, **kwargs):
    """H285-13: Anbieteraufruf mit Zeitlimit (min(Anbieterlimit, Restzeit)).

    Der Aufruf laeuft in einem Daemon-Thread; ueberschreitet er das Limit,
    antwortet der Refresh sofort mit "Zeitlimit" fuer alle Symbole dieses
    Aufrufs. Der Thread beruehrt keine DB-Session (reine Netzabrufe); sein
    Ergebnis wird verworfen, und er bekommt das Abbruchsignal
    (provider_call_abandoned).

    Codex H-287 (B5): je Anbieter laeuft hoechstens ein Arbeits-Thread.
    - Laeuft ein frueherer, bereits aufgegebener Aufruf noch: sofort ein
      lesbarer Teilfehler, kein neuer Thread.
    - Laeuft ein frueherer Aufruf noch innerhalb seines Limits (zweiter
      Refresh zur selben Zeit): dieser Aufruf wartet hoechstens sein eigenes
      Budget auf das Ende und startet erst dann; sonst Teilfehler.
    Sobald der Arbeits-Thread endet, ist der Anbieter wieder frei."""
    key = _normalized_provider(provider) or "unbekannt"
    call = _ProviderCall()
    while True:
        budget = min(float(settings.price_refresh_provider_timeout_seconds), deadline - time.monotonic())
        if budget <= 0:
            return {}, {symbol: _provider_timeout_message(provider, 0) for symbol in symbols}
        with _PROVIDER_INFLIGHT_LOCK:
            running = _PROVIDER_INFLIGHT.get(key)
            if running is None or running.thread is None or not running.thread.is_alive():
                def _run(call: _ProviderCall = call) -> None:
                    _PROVIDER_CALL_LOCAL.call = call
                    try:
                        call.outcome["value"] = fetch(symbols, **kwargs)
                    except Exception as exc:  # noqa: BLE001 - wie die Provider selbst: Fehler je Symbol
                        call.outcome["error"] = exc
                    finally:
                        with _PROVIDER_INFLIGHT_LOCK:
                            if _PROVIDER_INFLIGHT.get(key) is call:
                                del _PROVIDER_INFLIGHT[key]

                call.thread = threading.Thread(target=_run, name=f"price-provider-{key}", daemon=True)
                call.started = time.monotonic()
                _PROVIDER_INFLIGHT[key] = call
                call.thread.start()
                break
        if not running.abandoned.is_set():
            running.thread.join(budget)  # begrenzt durch das eigene Budget
            if not running.thread.is_alive():
                continue
        busy_for = time.monotonic() - running.started
        logger.warning("Price provider %s still busy after %.1fs; no new call for %d symbols", key, busy_for, len(symbols))
        return {}, {symbol: _provider_busy_message(provider, busy_for) for symbol in symbols}

    call.thread.join(budget)
    if call.thread.is_alive():
        call.abandoned.set()
        logger.warning("Price provider %s exceeded %.1fs for %d symbols", provider, budget, len(symbols))
        return {}, {symbol: _provider_timeout_message(provider, budget) for symbol in symbols}
    if "error" in call.outcome:
        return {}, {symbol: str(call.outcome["error"]) for symbol in symbols}
    return call.outcome["value"]


def is_timeout_failure(failure: dict[str, Any] | None) -> bool:
    return str((failure or {}).get("error") or "").startswith(PROVIDER_TIMEOUT_PREFIX)


def apply_timeout_summary(summary: dict[str, Any]) -> dict[str, Any]:
    """H285-13: Zeitlimit-Ausfaelle zaehlen und deutsch melden."""
    timed_out = sum(1 for item in summary.get("failures") or [] if is_timeout_failure(item))
    summary["timed_out"] = timed_out
    summary["deadline_seconds"] = float(settings.price_refresh_deadline_seconds)
    if timed_out:
        summary.setdefault("warnings", []).append(
            f"Kursaktualisierung nach höchstens {int(settings.price_refresh_deadline_seconds)} s beendet: "
            f"{timed_out} Produkte ohne Antwort des Kursanbieters (Zeitlimit). Bitte Netzwerk bzw. "
            "Anbieter prüfen und später erneut aktualisieren; bestehende Kurse bleiben unverändert."
        )
    return summary


def fetch_latest_prices_batch(products: list[Product]) -> tuple[dict[str, PricePoint], dict[str, dict[str, Any]]]:
    deadline = time.monotonic() + float(settings.price_refresh_deadline_seconds)
    resolved_points: dict[str, PricePoint] = {}
    failures: dict[str, dict[str, Any]] = {}
    primary_symbols: dict[str, list[Product]] = {}
    fallback_symbol_by_product_id: dict[str, str | None] = {}

    for product in products:
        market_profile = resolve_market_profile(product)
        lookup_mode = str(market_profile.get("lookup_mode") or "unmapped")
        identifier_basis = str(market_profile.get("identifier_basis") or "").strip().lower()
        if lookup_mode == "synthetic_par":
            resolved_points[product.id] = PricePoint(
                price_date=date.today().isoformat(),
                price_rappen=int(market_profile.get("synthetic_price_rappen") or 100),
                currency=(product.currency or "CHF"),
                source="synthetic_par",
            )
            continue

        primary_lookup_symbol = lookup_symbol_for_provider(market_profile, PRICE_SOURCE)
        fallback_lookup_symbol = lookup_symbol_for_provider(market_profile, FALLBACK_PRICE_SOURCE)
        fallback_symbol_by_product_id[product.id] = fallback_lookup_symbol
        if primary_lookup_symbol and identifier_basis == "isin":
            failures[product.id] = {
                "product": product,
                "lookup_mode": "direct_isin",
                "lookup_symbol": primary_lookup_symbol,
                "error": "Produkt hat nur ISIN. Fuer Preisfeeds wird ein handelbares Symbol oder explizites externes Mapping benoetigt.",
            }
            continue
        if not primary_lookup_symbol:
            failures[product.id] = {
                "product": product,
                "lookup_mode": lookup_mode,
                "lookup_symbol": None,
                "error": "Produkt hat kein Marktprofil fuer den Preisabruf.",
            }
            continue
        primary_symbols.setdefault(primary_lookup_symbol, []).append(product)

    if not primary_symbols:
        return resolved_points, failures

    symbols = sorted(primary_symbols.keys())
    symbol_points, symbol_errors = _call_provider_with_deadline(
        _fetch_primary_symbol_points, symbols, provider=PRICE_SOURCE, deadline=deadline,
        product_by_symbol=primary_symbols,
    )
    primary_errors = dict(symbol_errors)
    fallback_allowed = primary_allows_fallback()

    # N-862-4: Auch wenn der Primaerpfad frei ist ("aggregator"), darf fuer ein
    # Symbol kein Fallback greifen, wenn der Aggregator wegen seiner
    # massgeblichen Quelle abgebrochen hat.
    blocked_symbols = {
        symbol for symbol, message in primary_errors.items() if AUTHORITATIVE_FAILURE_MARKER in str(message)
    }

    def _fallback_allowed_for(symbol: str) -> bool:
        return fallback_allowed and symbol not in blocked_symbols

    unresolved_products: list[tuple[Product, str]] = []
    for primary_symbol, mapped_products in primary_symbols.items():
        if primary_symbol in symbol_points or not _fallback_allowed_for(primary_symbol):
            continue
        for product in mapped_products:
            unresolved_products.append((product, primary_symbol))

    fallback_symbols: dict[str, list[Product]] = {}
    if unresolved_products:
        for product, _primary_symbol in unresolved_products:
            fallback_lookup_symbol = str(fallback_symbol_by_product_id.get(product.id) or "").strip() or None
            if not fallback_lookup_symbol:
                continue
            fallback_symbols.setdefault(fallback_lookup_symbol, []).append(product)

    fallback_points: dict[str, tuple[str, int, str]] = {}
    fallback_errors: dict[str, str] = {}
    if fallback_symbols:
        fallback_points, fallback_errors = _call_provider_with_deadline(
            _fetch_fallback_symbol_points, sorted(fallback_symbols.keys()), provider=FALLBACK_PRICE_SOURCE,
            deadline=deadline, product_by_symbol=fallback_symbols,
        )
        for symbol, payload in fallback_points.items():
            symbol_points[symbol] = payload
            symbol_errors.pop(symbol, None)
        for symbol, message in fallback_errors.items():
            symbol_errors[symbol] = symbol_errors.get(symbol) or message

    # MD-02: zentrales Safety-Net über ALLE Provider (auch yfinance/stooq/Fallback) —
    # ein nicht-positiver price_rappen ist nie ein gültiger Kurs. Aus symbol_points
    # entfernen und als Fehler markieren, damit kein 0-Kurs in resolved_points/DB
    # gelangt.
    for symbol in list(symbol_points.keys()):
        point_date, point_rappen, point_source = symbol_points[symbol]
        if point_rappen <= 0:
            del symbol_points[symbol]
            symbol_errors[symbol] = symbol_errors.get(symbol) or (
                f"Ungültiger Kurs (price_rappen={point_rappen}) von {point_source} verworfen."
            )

    for primary_symbol, mapped_products in primary_symbols.items():
        if primary_symbol in symbol_points:
            price_date, price_rappen, price_source = symbol_points[primary_symbol]
            for product in mapped_products:
                resolved_points[product.id] = PricePoint(
                    price_date=price_date,
                    price_rappen=price_rappen,
                    currency=(product.currency or "CHF"),
                    source=price_source,
                )
            continue

        for product in mapped_products:
            fallback_lookup_symbol = str(fallback_symbol_by_product_id.get(product.id) or "").strip() or None
            symbol_fallback_allowed = _fallback_allowed_for(primary_symbol)
            if symbol_fallback_allowed and fallback_lookup_symbol and fallback_lookup_symbol in fallback_points:
                price_date, price_rappen, price_source = fallback_points[fallback_lookup_symbol]
                primary_reason = primary_errors.get(primary_symbol) or f"kein Kurs fuer {primary_symbol}"
                resolved_points[product.id] = PricePoint(
                    price_date=price_date,
                    price_rappen=price_rappen,
                    currency=(product.currency or "CHF"),
                    source=price_source,
                    fallback_reason=f"Primaerquelle {_normalized_provider(PRICE_SOURCE)}: {primary_reason}",
                )
                continue

            primary_error = primary_errors.get(primary_symbol)
            error = symbol_errors.get(primary_symbol)
            if symbol_fallback_allowed and fallback_lookup_symbol:
                error = error or fallback_errors.get(fallback_lookup_symbol)
            # N-862-7: Der interne Steuermarker gehoert nicht in die
            # Betreibermeldung (er steuert nur den Fallback-Entscheid).
            if error:
                error = str(error).replace(f"{AUTHORITATIVE_FAILURE_MARKER} ", "").replace(
                    AUTHORITATIVE_FAILURE_MARKER, ""
                )
            if not symbol_fallback_allowed and _fallback_configured():
                if _error_code(str(primary_error or "").replace(AUTHORITATIVE_FAILURE_MARKER, "")) == (
                    AGGREGATOR_CONFIGURATION_INVALID
                ):
                    # Bei ungueltiger Konfiguration ist gar keine massgebliche
                    # Quelle wirksam; der Grund ist die Konfiguration selbst.
                    fallback_reason = "Marktdaten-Konfiguration ungueltig, bitte MARKET_DATA_PROVIDERS korrigieren"
                else:
                    fallback_reason = (
                        f"massgebliche bzw. nicht freigegebene Primaerquelle {_normalized_provider(PRICE_SOURCE)}"
                    )
                error = (
                    f"{error or f'Kein Batch-Ergebnis fuer {primary_symbol}'} "
                    f"(kein Fallback auf {_normalized_provider(FALLBACK_PRICE_SOURCE)}: {fallback_reason})"
                )
            error = _append_market_warning(
                error or f"Kein Batch-Ergebnis fuer {primary_symbol}",
                provider_market_warning(PRICE_SOURCE, getattr(product, "exchange_code", None)),
                provider_market_warning(FALLBACK_PRICE_SOURCE, getattr(product, "exchange_code", None)) if symbol_fallback_allowed else None,
            )
            failures[product.id] = {
                "product": product,
                "lookup_mode": resolve_market_profile(product).get("lookup_mode"),
                "lookup_symbol": (fallback_lookup_symbol if symbol_fallback_allowed else None) or primary_symbol,
                "error": error,
            }
            provider_code = _error_code(str(primary_error or "").replace(AUTHORITATIVE_FAILURE_MARKER, ""))
            if provider_code:
                failures[product.id]["provider_code"] = provider_code

    return resolved_points, failures


def primary_provider_status(
    points: dict[str, PricePoint],
    failures: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """BBG-1 / Audit P2: tatsaechlicher Zustand des Primaerproviders im Lauf.

    ``status``: ``verfuegbar`` (alle Marktkurse von der Primaerquelle),
    ``teilweise`` (Fallback-Kurse oder Providerfehler neben Primaerkursen),
    ``nicht_verfuegbar`` (kein einziger Primaerkurs, Fehler vorhanden),
    ``keine_abfrage`` (nichts abzufragen).
    """
    market_points = [p for p in points.values() if p.source != "synthetic_par"]
    primary_hits = sum(1 for p in market_points if not p.fallback_reason)
    fallback_hits = sum(1 for p in market_points if p.fallback_reason)
    codes = sorted({str(f["provider_code"]) for f in failures.values() if f.get("provider_code")})
    if codes and not primary_hits:
        status = "nicht_verfuegbar"
    elif fallback_hits or codes:
        status = "teilweise"
    elif primary_hits:
        status = "verfuegbar"
    elif failures:
        status = "nicht_verfuegbar"
    else:
        status = "keine_abfrage"
    return {
        "provider": _normalized_provider(PRICE_SOURCE),
        "status": status,
        "code": codes[0] if len(codes) == 1 else (",".join(codes) if codes else None),
        "fallback_provider": _normalized_provider(FALLBACK_PRICE_SOURCE) or None,
        "fallback_allowed": bool(primary_allows_fallback() and _fallback_configured()),
        "primary_prices": primary_hits,
        "fallback_prices": fallback_hits,
    }


def _record_price_source(summary: dict[str, Any], product: Product, price_point: PricePoint) -> None:
    """Tatsaechliche Quelle je gespeichertem Kurs im Laufstatus festhalten."""
    summary["prices"].append({
        "product_id": product.id,
        "source": price_point.source,
        "fallback_reason": price_point.fallback_reason,
    })
    sources = summary["price_sources"]
    sources[price_point.source] = int(sources.get(price_point.source, 0)) + 1


def upsert_price_history(db: Session, product: Product, price_point: PricePoint) -> tuple[PriceHistory, str]:
    # MD-02: letzte Verteidigungslinie — nie einen nicht-positiven Kurs persistieren,
    # egal über welchen Pfad er hereinkommt. Callers fangen das pro Produkt ab.
    if price_point.price_rappen <= 0:
        raise ValueError(
            f"Ungültiger Kurs (price_rappen={price_point.price_rappen}) für "
            f"Produkt {product.id} — wird nicht gespeichert."
        )
    existing = (
        db.query(PriceHistory)
        .filter(
            PriceHistory.product_id == product.id,
            PriceHistory.price_date == price_point.price_date,
            PriceHistory.source == price_point.source,
        )
        .first()
    )

    if existing:
        current_values = (existing.price_rappen, existing.currency)
        new_values = (price_point.price_rappen, price_point.currency)
        existing.fetched_at = utc_now_iso()
        if current_values == new_values:
            return existing, "unchanged"
        existing.price_rappen = price_point.price_rappen
        existing.currency = price_point.currency
        return existing, "updated"

    row = PriceHistory(
        id=new_uuid(),
        product_id=product.id,
        price_date=price_point.price_date,
        price_rappen=price_point.price_rappen,
        currency=price_point.currency,
        source=price_point.source,
        fetched_at=utc_now_iso(),
    )
    db.add(row)
    return row, "inserted"


def list_price_mapping_gaps(db: Session) -> list[dict[str, Any]]:
    rows = (
        db.query(Product)
        .filter(Product.is_active == 1, Product.deleted_at.is_(None))
        .order_by(Product.product_name.asc())
        .all()
    )
    return [
        {
            "product_id": row.id,
            "product_name": row.product_name,
            "isin": row.isin,
            "lookup_symbol": profile.get("lookup_symbol"),
            "lookup_mode": profile.get("lookup_mode"),
            "pricing_note": profile.get("pricing_note"),
            "currency": row.currency,
        }
        for row in rows
        for profile in [resolve_market_profile(row)]
        if not is_market_mapped(profile)
    ]


def latest_price_snapshot(db: Session, product_ids: list[str] | None = None) -> dict[str, PriceHistory]:
    query = db.query(PriceHistory)
    if product_ids is not None:
        if not product_ids:
            return {}
        query = query.filter(PriceHistory.product_id.in_(product_ids))
    rows = query.order_by(
        PriceHistory.product_id.asc(),
        PriceHistory.price_date.desc(),
        PriceHistory.fetched_at.desc(),
    ).all()
    latest: dict[str, PriceHistory] = {}
    for row in rows:
        if row.product_id not in latest:
            latest[row.product_id] = row
    return latest


def summarize_price_quality(
    db: Session,
    product_ids: list[str] | None = None,
    *,
    stale_after_days: int = 5,
) -> dict[str, Any]:
    product_query = db.query(Product).filter(Product.is_active == 1, Product.deleted_at.is_(None))
    if product_ids is not None:
        if not product_ids:
            return {
                "scope": "selection",
                "stale_after_days": stale_after_days,
                "active_products_count": 0,
                "mapped_products_count": 0,
                "mapping_gap_count": 0,
                "direct_lookup_products_count": 0,
                "direct_symbol_lookup_products_count": 0,
                "direct_isin_lookup_products_count": 0,
                "proxy_lookup_products_count": 0,
                "synthetic_lookup_products_count": 0,
                "priced_products_count": 0,
                "fresh_products_count": 0,
                "stale_products_count": 0,
                "missing_price_count": 0,
                "coverage_pct": 0,
                "fresh_coverage_pct": 0,
                "latest_price_date": None,
            }
        product_query = product_query.filter(Product.id.in_(product_ids))
    products = product_query.order_by(Product.product_name.asc()).all()
    latest_prices = latest_price_snapshot(db, [product.id for product in products])
    today = date.today()

    mapped_count = 0
    direct_count = 0
    symbol_direct_count = 0
    isin_direct_count = 0
    proxy_count = 0
    synthetic_count = 0
    priced_count = 0
    fresh_count = 0
    stale_count = 0
    latest_dates: list[str] = []
    for product in products:
        profile = resolve_market_profile(product)
        lookup_mode = str(profile.get("lookup_mode") or "unmapped")
        identifier_basis = str(profile.get("identifier_basis") or "").strip().lower()
        if is_market_mapped(profile):
            mapped_count += 1
        if lookup_mode == "direct":
            direct_count += 1
            if identifier_basis == "symbol":
                symbol_direct_count += 1
            elif identifier_basis == "isin":
                isin_direct_count += 1
        elif lookup_mode == "proxy":
            proxy_count += 1
        elif lookup_mode == "synthetic_par":
            synthetic_count += 1
        latest = latest_prices.get(product.id)
        if not latest:
            continue
        priced_count += 1
        latest_dates.append(latest.price_date)
        price_date = parse_iso_date(latest.price_date)
        age_days = (today - price_date).days if price_date else stale_after_days + 1
        if age_days <= stale_after_days:
            fresh_count += 1
        else:
            stale_count += 1

    active_count = len(products)
    return {
        "scope": "selection" if product_ids is not None else "universe",
        "stale_after_days": stale_after_days,
        "active_products_count": active_count,
        "mapped_products_count": mapped_count,
        "direct_lookup_products_count": direct_count,
        "direct_symbol_lookup_products_count": symbol_direct_count,
        "direct_isin_lookup_products_count": isin_direct_count,
        "proxy_lookup_products_count": proxy_count,
        "synthetic_lookup_products_count": synthetic_count,
        "mapping_gap_count": max(0, active_count - mapped_count),
        "priced_products_count": priced_count,
        "fresh_products_count": fresh_count,
        "stale_products_count": stale_count,
        "missing_price_count": max(0, active_count - priced_count),
        "coverage_pct": int(round(priced_count / active_count * 100)) if active_count else 0,
        "fresh_coverage_pct": int(round(fresh_count / active_count * 100)) if active_count else 0,
        "latest_price_date": max(latest_dates) if latest_dates else None,
    }


def _product_ids_for_mandate(db: Session, mandate_id: str) -> list[str]:
    """Sprint U-P11b (2026-05-22): Liefert die Product-IDs, die im
    letzten RecommendationRun dieses Mandates verwendet wurden.

    Wenn das Mandat noch keinen RecommendationRun hat, liefert die
    Funktion eine leere Liste (kein Crash).
    """
    from models.review import RecommendationPosition, RecommendationRun

    latest_run = (
        db.query(RecommendationRun)
        .filter(RecommendationRun.mandate_id == mandate_id)
        .order_by(RecommendationRun.created_at.desc())
        .first()
    )
    if latest_run is None:
        return []
    pids = (
        db.query(RecommendationPosition.product_id)
        .filter(RecommendationPosition.run_id == latest_run.id)
        .distinct()
        .all()
    )
    return [pid for (pid,) in pids if pid]


def _is_stale_redundant_fetch(
    price_point: "PricePoint",
    existing_latest_row: Any,
    today: date,
    stale_after_days: int,
) -> tuple[bool, int | None]:
    """MD-03: erkennt einen erfolgreichen, aber veralteten Fetch.

    Gibt (is_stale, age_days) zurück. is_stale=True nur wenn der gefetchte Kurs
    älter als stale_after_days ist UND STRIKT älter als der bereits gespeicherte
    jüngste Kurs — dann ist er eine Regression auf ein älteres Datum und soll als
    'stale' gezählt werden statt still als inserted/updated.

    Bewusst `<` statt `<=`: eine Preis-KORREKTUR für dasselbe (alte) Datum bleibt
    so ein legitimes Update. Existiert noch gar kein Kurs, wird auch ein alter
    Wert gespeichert (besser als nichts) -> is_stale=False.
    """
    fetched_date = parse_iso_date(price_point.price_date)
    if fetched_date is None:
        return False, None
    age_days = (today - fetched_date).days
    if age_days <= stale_after_days:
        return False, age_days
    latest_date = (
        parse_iso_date(existing_latest_row.price_date) if existing_latest_row else None
    )
    if latest_date is not None and fetched_date < latest_date:
        return True, age_days
    return False, age_days


_AFFECTED_IN_MESSAGE = 5


def apply_refresh_outcome(summary: dict[str, Any]) -> dict[str, Any]:
    """P2-8 (H-284): Gesamtergebnis eines Kurs-Refreshs ehrlich melden.

    Bisher stand im Ergebnis nur die Zaehlung; die Oberflaeche meldete
    «Erfolg» auch mit 5 Fehlern. Jetzt: ``status`` = ``ok`` (alle Kurse
    aktuell), ``partial`` (mindestens einer ohne aktuellen Kurs),
    ``error`` (kein Produkt mit aktuellem Kurs) oder ``empty`` (nichts zu
    aktualisieren); ``problem_count`` (fehlgeschlagen + veraltet),
    ``affected_instruments`` (Name, Symbol, Grund) und eine deutsche
    ``message`` fuer die Anzeige."""
    processed = int(summary.get("processed") or 0)
    problems = int(summary.get("failed") or 0) + int(summary.get("stale") or 0)
    affected = [
        {
            "product_id": item.get("product_id"),
            "product_name": item.get("product_name") or item.get("product_id"),
            "lookup_symbol": item.get("lookup_symbol"),
            "error": item.get("error"),
        }
        for item in summary.get("failures") or []
    ]
    refreshed = int(summary.get("inserted") or 0) + int(summary.get("updated") or 0)
    unchanged = int(summary.get("unchanged") or 0)
    if processed == 0:
        status = "empty"
        warnings = summary.get("warnings") or []
        message = str(warnings[0]) if warnings else "Keine aktiven Produkte zu aktualisieren."
    elif problems == 0:
        status = "ok"
        message = (f"Kurse aktualisiert: {processed} Produkte geprüft, {refreshed} aktualisiert, "
                   f"{unchanged} unverändert.")
    else:
        names = [str(a["product_name"]) + (f" ({a['lookup_symbol']})" if a.get("lookup_symbol") else "")
                 for a in affected[:_AFFECTED_IN_MESSAGE]]
        more = len(affected) - len(names)
        listing = ", ".join(names) + (f" und {more} weitere" if more > 0 else "")
        if problems >= processed:
            status = "error"
            message = (f"Kursaktualisierung fehlgeschlagen: kein Produkt hat einen aktuellen Kurs erhalten "
                       f"({problems} von {processed} betroffen: {listing}).")
        else:
            status = "partial"
            message = (f"Kurse nur teilweise aktualisiert: {problems} von {processed} Produkten ohne aktuellen "
                       f"Kurs ({listing}); {refreshed} aktualisiert, {unchanged} unverändert.")
    summary["status"] = status
    summary["problem_count"] = problems
    summary["affected_instruments"] = affected
    summary["message"] = message
    return summary


def refresh_prices_for_mandate(db: Session, mandate_id: str) -> dict[str, Any]:
    """Sprint U-P11b (2026-05-22): Per-Mandate Live-Preise-Refresh.

    Engerer Scope als refresh_all_prices: nur die Products, die im
    aktuellsten RecommendationRun dieses Mandates auftauchen, werden
    via Marktdaten-Aggregator (yfinance/stooq-Fallback) geholt und
    in price_history persistiert.

    Idempotent (UPSERT-Pattern aus upsert_price_history bleibt).

    Returns Summary analog refresh_all_prices: processed, inserted,
    updated, unchanged, failed, failures, mandate_id, started_at,
    finished_at.

    Wenn das Mandat noch keinen RecommendationRun hat: leeres
    Summary mit warning.
    """
    product_ids = _product_ids_for_mandate(db, mandate_id)
    summary: dict[str, Any] = {
        "mandate_id": mandate_id,
        "processed": 0,
        "inserted": 0,
        "updated": 0,
        "unchanged": 0,
        "reused_fresh": 0,
        "stale": 0,
        "failed": 0,
        "failures": [],
        "started_at": utc_now_iso(),
        "provider": PRICE_SOURCE,
        "fallback_provider": FALLBACK_PRICE_SOURCE,
        "warnings": [],
        "prices": [],
        "price_sources": {},
        "primary_provider_status": None,
    }
    if not product_ids:
        summary["finished_at"] = utc_now_iso()
        summary["warnings"].append(
            "Kein Recommendation-Run für dieses Mandat — bitte zuerst die "
            "Anlagestrategie berechnen und Portfolio aufbauen."
        )
        return apply_refresh_outcome(summary)

    products = (
        db.query(Product)
        .filter(
            Product.id.in_(product_ids),
            Product.is_active == 1,
            Product.deleted_at.is_(None),
        )
        .order_by(Product.product_name.asc())
        .all()
    )
    summary["processed"] = len(products)
    if not products:
        summary["finished_at"] = utc_now_iso()
        summary["warnings"].append(
            "Keine aktiven Produkte im aktuellsten Recommendation-Run."
        )
        return apply_refresh_outcome(summary)

    existing_latest = latest_price_snapshot(db, [product.id for product in products])
    today = date.today()
    stale_after_days = 5
    points, failures = fetch_latest_prices_batch(products)
    summary["primary_provider_status"] = primary_provider_status(points, failures)

    for product in products:
        price_point = points.get(product.id)
        if price_point is None:
            latest_existing = existing_latest.get(product.id)
            latest_date = parse_iso_date(latest_existing.price_date) if latest_existing else None
            latest_age_days = (today - latest_date).days if latest_date else None
            if latest_existing and latest_age_days is not None and latest_age_days <= stale_after_days:
                summary["reused_fresh"] += 1
                summary["unchanged"] += 1
                continue
            failure = failures.get(product.id) or {
                "lookup_symbol": resolve_lookup_symbol(product),
                "lookup_mode": resolve_market_profile(product).get("lookup_mode"),
                "error": "Unbekannter Preisfehler",
            }
            summary["failed"] += 1
            summary["failures"].append({
                "product_id": product.id,
                "product_name": product.product_name,
                "lookup_symbol": failure.get("lookup_symbol"),
                "lookup_mode": failure.get("lookup_mode"),
                "error": failure.get("error"),
            })
            continue

        # MD-03: erfolgreicher, aber veralteter Fetch nicht still als frischen
        # Kurs verbuchen. Älter als stale_after_days UND nicht neuer als Bestand
        # -> als 'stale' zählen und überspringen.
        latest_existing = existing_latest.get(product.id)
        is_stale, fetched_age = _is_stale_redundant_fetch(
            price_point, latest_existing, today, stale_after_days
        )
        if is_stale:
            summary["stale"] += 1
            summary["failures"].append({
                "product_id": product.id,
                "product_name": product.product_name,
                "lookup_symbol": resolve_lookup_symbol(product),
                "lookup_mode": resolve_market_profile(product).get("lookup_mode"),
                "error": (
                    f"Kurs veraltet ({fetched_age}d > {stale_after_days}d) und nicht "
                    "neuer als gespeicherter Wert — übersprungen."
                ),
            })
            continue

        try:
            with db.begin_nested():
                _, outcome = upsert_price_history(db, product, price_point)
        except ValueError as exc:
            # MD-02: ungültiger Kurs (<=0) -> als Fehler zählen, Batch läuft weiter.
            logger.warning("Price upsert rejected for product %s: %s", product.id, exc)
            summary["failed"] += 1
            summary["failures"].append({
                "product_id": product.id,
                "product_name": product.product_name,
                "lookup_symbol": resolve_lookup_symbol(product),
                "lookup_mode": resolve_market_profile(product).get("lookup_mode"),
                "error": str(exc),
            })
            continue

        _record_price_source(summary, product, price_point)
        if outcome == "inserted":
            summary["inserted"] += 1
        elif outcome == "updated":
            summary["updated"] += 1
        else:
            summary["unchanged"] += 1

    db.commit()
    apply_timeout_summary(summary)  # H285-13
    summary["finished_at"] = utc_now_iso()
    return apply_refresh_outcome(summary)


def refresh_all_prices(db: Session) -> dict[str, Any]:
    global _last_refresh_summary

    products = (
        db.query(Product)
        .filter(Product.is_active == 1, Product.deleted_at.is_(None))
        .order_by(Product.product_name.asc())
        .all()
    )

    summary: dict[str, Any] = {
        "processed": 0,
        "inserted": 0,
        "updated": 0,
        "unchanged": 0,
        "reused_fresh": 0,
        "stale": 0,
        "failed": 0,
        "failures": [],
        "started_at": utc_now_iso(),
        "provider": PRICE_SOURCE,
        "fallback_provider": FALLBACK_PRICE_SOURCE,
        "prices": [],
        "price_sources": {},
        "primary_provider_status": None,
    }

    summary["processed"] = len(products)
    existing_latest = latest_price_snapshot(db, [product.id for product in products])
    today = date.today()
    stale_after_days = 5
    points, failures = fetch_latest_prices_batch(products)
    summary["primary_provider_status"] = primary_provider_status(points, failures)

    for product in products:
        price_point = points.get(product.id)
        if price_point is None:
            latest_existing = existing_latest.get(product.id)
            latest_date = parse_iso_date(latest_existing.price_date) if latest_existing else None
            latest_age_days = (today - latest_date).days if latest_date else None
            if latest_existing and latest_age_days is not None and latest_age_days <= stale_after_days:
                summary["reused_fresh"] += 1
                summary["unchanged"] += 1
                continue
            failure = failures.get(product.id) or {
                "lookup_symbol": resolve_lookup_symbol(product),
                "lookup_mode": resolve_market_profile(product).get("lookup_mode"),
                "error": "Unbekannter Preisfehler",
            }
            logger.warning("Price refresh failed for product %s: %s", product.id, failure["error"])
            summary["failed"] += 1
            summary["failures"].append(
                {
                    "product_id": product.id,
                    "product_name": product.product_name,
                    "lookup_symbol": failure.get("lookup_symbol"),
                    "lookup_mode": failure.get("lookup_mode"),
                    "error": failure.get("error"),
                }
            )
            continue

        # MD-03: erfolgreicher, aber veralteter Fetch nicht still als frischen
        # Kurs verbuchen. Älter als stale_after_days UND nicht neuer als Bestand
        # -> als 'stale' zählen und überspringen.
        latest_existing = existing_latest.get(product.id)
        is_stale, fetched_age = _is_stale_redundant_fetch(
            price_point, latest_existing, today, stale_after_days
        )
        if is_stale:
            summary["stale"] += 1
            summary["failures"].append({
                "product_id": product.id,
                "product_name": product.product_name,
                "lookup_symbol": resolve_lookup_symbol(product),
                "lookup_mode": resolve_market_profile(product).get("lookup_mode"),
                "error": (
                    f"Kurs veraltet ({fetched_age}d > {stale_after_days}d) und nicht "
                    "neuer als gespeicherter Wert — übersprungen."
                ),
            })
            continue

        try:
            with db.begin_nested():
                _, outcome = upsert_price_history(db, product, price_point)
        except ValueError as exc:
            # MD-02: ungültiger Kurs (<=0) -> als Fehler zählen, Batch läuft weiter.
            logger.warning("Price upsert rejected for product %s: %s", product.id, exc)
            summary["failed"] += 1
            summary["failures"].append({
                "product_id": product.id,
                "product_name": product.product_name,
                "lookup_symbol": resolve_lookup_symbol(product),
                "lookup_mode": resolve_market_profile(product).get("lookup_mode"),
                "error": str(exc),
            })
            continue

        _record_price_source(summary, product, price_point)
        if outcome == "inserted":
            summary["inserted"] += 1
        elif outcome == "updated":
            summary["updated"] += 1
        else:
            summary["unchanged"] += 1

    db.commit()
    apply_timeout_summary(summary)  # H285-13
    summary["finished_at"] = utc_now_iso()
    summary["setup"] = get_market_data_setup_status()
    _last_refresh_summary = apply_refresh_outcome(summary)
    return summary


def _restore_staged_skip(job: str) -> dict[str, Any] | None:
    """K-06 (Codex H-287): waehrend einer vorbereiteten Wiederherstellung laeuft
    kein Kurs-/Marktdatenjob -- kein Anbieterabruf, kein Schreibversuch. Die
    Datenbankgrenze (``database._restore_write_fence``) sperrt zusaetzlich."""
    try:
        assert_restore_writes_allowed(job)
    except RestoreStagedWritesBlocked as blocked:
        logger.warning("Job uebersprungen: Wiederherstellung vorbereitet | job=%s code=%s", job, RESTORE_STAGED_CODE)
        return {"status": "skipped", "reason_code": RESTORE_STAGED_CODE, "message": blocked.message}
    return None


def scheduler_job() -> dict[str, Any]:
    skipped = _restore_staged_skip("daily_price_refresh")
    if skipped is not None:
        return skipped
    logger.info("Starting scheduled price refresh job")
    with SessionLocal() as db:
        return refresh_all_prices(db)


def get_price_runtime_status(db: Session | None = None) -> dict[str, Any]:
    next_run_at = None
    is_running = bool(scheduler and scheduler.running)
    provider_roles = get_market_data_provider_roles()
    if is_running:
        job = scheduler.get_job("daily_price_refresh")
        if job and job.next_run_time is not None:
            next_run_at = job.next_run_time.isoformat()
    payload = {
        "scheduler_enabled": settings.price_scheduler_enabled,
        "scheduler_running": is_running,
        "provider": PRICE_SOURCE,
        # BBG-1 / Audit P2: konfigurierter Provider != tatsaechliche Quelle.
        # Hier stehen die Quellen der zuletzt gespeicherten Kurse.
        "effective_price_sources": dict((_last_refresh_summary or {}).get("price_sources") or {}),
        "primary_provider_status": (_last_refresh_summary or {}).get("primary_provider_status"),
        "provider_roles": provider_roles,
        "setup": get_market_data_setup_status(provider_roles),
        "client_library_available": yf is not None,
        "timezone": settings.price_scheduler_timezone,
        "cron": {
            "hour": settings.price_scheduler_hour,
            "minute": settings.price_scheduler_minute,
        },
        "next_run_at": next_run_at,
        "last_refresh_summary": _last_refresh_summary,
        # w41b3 (A1190-09): Stand des Nachlaufs Beobachtungsstatus (Versuche, Grund).
        "event_observation_followup": _daily_refresh_module().event_observation_followup_status(),
    }
    if db is not None:
        payload["quality"] = summarize_price_quality(db)
        payload["mapping_gaps_count"] = int(payload["quality"]["mapping_gap_count"])
    return payload


def start_price_scheduler() -> None:
    global scheduler

    if not settings.price_scheduler_enabled:
        logger.info("Price scheduler disabled by configuration")
        return

    if BackgroundScheduler is None or CronTrigger is None:
        logger.warning("APScheduler ist nicht installiert. Preis-Scheduler bleibt deaktiviert.")
        return

    if scheduler and scheduler.running:
        return

    scheduler = BackgroundScheduler(
        timezone=settings.price_scheduler_timezone,
        job_defaults={"coalesce": True, "max_instances": 1},
    )
    scheduler.add_job(
        scheduler_job,
        trigger=CronTrigger(
            hour=settings.price_scheduler_hour,
            minute=settings.price_scheduler_minute,
            timezone=settings.price_scheduler_timezone,
        ),
        id="daily_price_refresh",
        replace_existing=True,
    )
    _register_market_data_jobs(scheduler)
    _register_event_observation_followup(scheduler)
    scheduler.start()
    logger.info(
        "Price scheduler started for %02d:%02d %s",
        settings.price_scheduler_hour,
        settings.price_scheduler_minute,
        settings.price_scheduler_timezone,
    )


def _daily_cache_purge_wrapper() -> int:
    """Wrapper fuer APScheduler, importiert spaet damit ImportError nicht
    den ganzen Scheduler killt."""
    if _restore_staged_skip("daily_cache_purge") is not None:
        return 0
    try:
        from services.market_data import daily_cache_purge_job
        return daily_cache_purge_job(SessionLocal)
    except Exception:  # noqa: BLE001
        logger.exception("daily_cache_purge_job failed")
        return 0


def _weekly_validation_wrapper() -> tuple[int, int]:
    """Wrapper fuer APScheduler."""
    if _restore_staged_skip("weekly_validation") is not None:
        return (0, 0)
    try:
        from services.market_data import weekly_validation_job
        raw = str(settings.market_data_validation_symbols or "").strip()
        symbols = [s.strip() for s in raw.split(",") if s.strip()]
        if not symbols:
            logger.info("weekly_validation_job: keine Symbole konfiguriert — skip")
            return (0, 0)
        return weekly_validation_job(
            symbols=symbols,
            session_factory=SessionLocal,
            threshold_bps=settings.market_data_validation_threshold_bps,
            webhook_url=(settings.market_data_alert_webhook_url or None),
            webhook_timeout_seconds=settings.market_data_alert_webhook_timeout_seconds,
        )
    except Exception:  # noqa: BLE001
        logger.exception("weekly_validation_job failed")
        return (0, 0)


def _daily_market_data_refresh_wrapper() -> dict[str, Any]:
    """Wrapper fuer den taeglichen U-31 Marktdaten-Refresh."""
    skipped = _restore_staged_skip("daily_market_data_refresh")
    if skipped is not None:
        return skipped
    try:
        # H-226 B5f: Systemjob ueber alle Mandanten (Referenzkurse der
        # Positionen); recommendation_positions steht unter RLS.
        with system_session() as db:
            return _daily_refresh_module().run_daily_market_data_refresh(db)
    except Exception:  # noqa: BLE001
        logger.exception("daily_market_data_refresh failed")
        return {
            "status": "failed",
            "products_refreshed": 0,
            "prices_added": 0,
            "fx_added": 0,
            "errors": [{"scope": "scheduler", "reason": "daily_market_data_refresh failed"}],
            "finished_at": utc_now_iso(),
        }


def _daily_refresh_module():
    """Spaeter Import (Zyklus mit services.market_data_daily_refresh), an einem Ort."""
    import services.market_data_daily_refresh as module

    return module


def _event_observation_followup_wrapper() -> dict[str, Any]:
    """w41b2: Nachlauf Beobachtungsstatus (idempotent, Fehler gefangen)."""
    skipped = _restore_staged_skip("event_observation_followup")
    if skipped is not None:
        return skipped
    try:
        with system_session() as db:
            return _daily_refresh_module().run_event_observation_followup(db)
    except Exception:  # noqa: BLE001
        logger.exception("event_observation_followup failed")
        return {"status": "failed", "errors": [{"scope": "scheduler", "reason": "event_observation_followup failed"}]}


def _register_event_observation_followup(target_scheduler: Any) -> None:
    """w41b2: einmal kurz nach dem Start (erster Start nach dem Update) und
    taeglich nach dem Marktdaten-Refresh, solange Altzeilen offen sind; nur
    wenn der taegliche Marktdatenabruf eingeschaltet ist (gleiche Freigabe)."""
    if (CronTrigger is None or not settings.market_data_daily_refresh_enabled
            or not settings.market_data_event_followup_enabled):
        return  # w41b3 (A1190-10): in Tests abgeschaltet (conftest)
    target_scheduler.add_job(
        _event_observation_followup_wrapper, trigger="date",
        run_date=datetime.now(timezone.utc) + timedelta(minutes=2),
        id="event_observation_followup_start", replace_existing=True, misfire_grace_time=3600,
    )
    minute = settings.market_data_daily_refresh_minute + 30
    target_scheduler.add_job(
        _event_observation_followup_wrapper,
        trigger=CronTrigger(hour=(settings.market_data_daily_refresh_hour + minute // 60) % 24, minute=minute % 60,
                            timezone=settings.price_scheduler_timezone),
        id="event_observation_followup", replace_existing=True, misfire_grace_time=7200,
    )


def _register_market_data_jobs(target_scheduler: Any) -> None:
    """P15/U-31 — registriert Market-Data-Jobs am Price-Scheduler."""
    if CronTrigger is None:
        return
    if settings.market_data_daily_refresh_enabled:
        target_scheduler.add_job(
            _daily_market_data_refresh_wrapper,
            trigger=CronTrigger(
                hour=settings.market_data_daily_refresh_hour,
                minute=settings.market_data_daily_refresh_minute,
                timezone=settings.price_scheduler_timezone,
            ),
            id="daily_market_data_refresh",
            replace_existing=True,
            misfire_grace_time=7200,
        )
        logger.info(
            "daily_market_data_refresh registered for %02d:%02d %s",
            settings.market_data_daily_refresh_hour,
            settings.market_data_daily_refresh_minute,
            settings.price_scheduler_timezone,
        )
    if settings.market_data_cache_purge_enabled:
        target_scheduler.add_job(
            _daily_cache_purge_wrapper,
            trigger=CronTrigger(
                hour=settings.market_data_cache_purge_hour,
                minute=settings.market_data_cache_purge_minute,
                timezone=settings.price_scheduler_timezone,
            ),
            id="daily_cache_purge",
            replace_existing=True,
            misfire_grace_time=3600,
        )
        logger.info(
            "daily_cache_purge registered for %02d:%02d %s",
            settings.market_data_cache_purge_hour,
            settings.market_data_cache_purge_minute,
            settings.price_scheduler_timezone,
        )
    if settings.market_data_validation_enabled:
        target_scheduler.add_job(
            _weekly_validation_wrapper,
            trigger=CronTrigger(
                day_of_week=settings.market_data_validation_day_of_week,
                hour=settings.market_data_validation_hour,
                minute=settings.market_data_validation_minute,
                timezone=settings.price_scheduler_timezone,
            ),
            id="weekly_market_data_validation",
            replace_existing=True,
        )
        logger.info(
            "weekly_market_data_validation registered for %s %02d:%02d %s",
            settings.market_data_validation_day_of_week,
            settings.market_data_validation_hour,
            settings.market_data_validation_minute,
            settings.price_scheduler_timezone,
        )


def stop_price_scheduler(wait: bool = False) -> None:
    """``wait=True`` (Worker-Stopp, C-H276-01): wartet, bis laufende Jobs fertig
    sind; der Aufrufer begrenzt die Wartezeit."""
    global scheduler

    current, scheduler = scheduler, None
    if current and current.running:
        current.shutdown(wait=wait)
