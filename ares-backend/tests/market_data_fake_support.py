"""Test-Anbieter wie echte Anbieter: Balken tragen das angefragte Symbol.

H-379 A1209-01: Jeder Schreiber von Anbieterbalken prueft jetzt die Identitaet
(``identity_refusal``). Aeltere Doppel lieferten ``SimpleNamespace``-Balken
ohne ``symbol``; echte Anbieter setzen es immer (mindestens als Echo der
Anfrage). ``echo_symbol`` stempelt deshalb NUR fehlende Symbole mit dem
angefragten; ein gesetztes (auch fremdes) Symbol bleibt unveraendert, damit
Proben mit fremdem Instrument weiter rot werden.

H-394 A1209c-01: die Schreibseite glaubt nur Balken der Provider-Schicht
(``base.provider_issued``). Test-Doppel sind hier die Provider-Schicht: ihre
Balken werden wie die einer Provider-Klasse gestempelt (``issued``). Proben,
die einen selbst gebauten Balken zeigen, verwenden den Stempel bewusst NICHT.
"""
from __future__ import annotations

import dataclasses
import functools
from types import SimpleNamespace


def issued(bar):
    """Balken wie aus einer Provider-Klasse (A1209c-01)."""
    from services.market_data.base import _issue

    return _issue(bar)


def issued_bar(symbol: str, day, close, *, currency: str = "CHF", source: str = "yfinance",
               symbol_source: str = "request_echo", adjusted_close=None):
    """Gestempelter ``Bar`` (Schlusskurs als Dezimaltext)."""
    import datetime as _dt
    from decimal import Decimal

    from services.market_data.base import Bar

    when = _dt.date.fromisoformat(day) if isinstance(day, str) else day
    value = Decimal(str(close))
    return issued(Bar(symbol=symbol, date=when, open=value, high=value, low=value, close=value, currency=currency,
                      adjusted_close=None if adjusted_close is None else Decimal(str(adjusted_close)),
                      source=source, symbol_source=symbol_source))


def with_symbol(bar, symbol: str):
    if getattr(bar, "symbol", None) is not None:
        return issued(bar)
    if dataclasses.is_dataclass(bar):
        return issued(dataclasses.replace(bar, symbol=symbol))
    return issued(SimpleNamespace(**{**vars(bar), "symbol": symbol}))


def echo_symbol(get_history):
    """Dekorator fuer ``get_history(self, symbol, start, end)`` eines Test-Doppels."""

    @functools.wraps(get_history)
    def wrapper(self, symbol, *args, **kwargs):
        bars = get_history(self, symbol, *args, **kwargs)
        return [with_symbol(b, symbol) for b in bars or []]

    return wrapper


def confirmed_point(product, **fields):
    """A1209b-01: Produktkurs wie aus dem einen Abrufweg -- angefragt ist das
    Nachschlagesymbol des Produkts beim Anbieter der Quelle, der Balken traegt
    es als Echo der Anfrage. Fuer Proben, die den Abruf ueberspringen
    (``fetch_latest_prices_batch`` gepatcht); fremde Instrumente pruefen
    tests/test_h388_a1209b_schreibseite.py an der Anbietergrenze."""
    import price_updater as pu

    source = fields.get("source", pu.PRICE_SOURCE)
    provider = source if source in (pu.PRICE_SOURCE, pu.FALLBACK_PRICE_SOURCE) else pu.PRICE_SOURCE
    symbol = pu.lookup_symbol_for_provider(pu.resolve_market_profile(product), provider)
    fields.setdefault("currency", "CHF")
    bar = issued_bar(symbol, fields["price_date"], _rappen_text(fields["price_rappen"]), source=source)
    return pu.PricePoint(requested_symbol=symbol, bar=bar, **fields)


def _rappen_text(rappen: int) -> str:
    """Rappen -> Dezimaltext des Schlusskurses (exakt, ohne float)."""
    sign, value = ("-" if rappen < 0 else ""), abs(int(rappen))
    return f"{sign}{value // 100}.{value % 100:02d}"


def fake_symbol_fetch(by_provider, real=None):
    """A1209b-01: Doppel des einen Abrufwegs ``price_updater._fetch_symbol_points``.

    ``by_provider``: Anbieter -> (Punkte, Fehler) je Symbol, Punkt =
    (Datum, Rappen, Quelle); ``"*"`` gilt fuer jedes angefragte Symbol, ein
    aufrufbarer Wert wird mit den Symbolen aufgerufen. Punkte tragen einen
    gestempelten Balken mit dem angefragten Symbol als Echo (``request_echo``). Anbieter ohne Eintrag gehen
    an ``real`` (z. B. Bloomberg-Stub, unbekannter Anbieter), sonst leer.
    Liefert (Doppel, Aufrufe der gedoubelten Anbieter)."""
    calls = []

    def fake(symbols, *, provider, product_by_symbol=None):
        if provider not in by_provider and real is not None:
            return real(symbols, provider=provider, product_by_symbol=product_by_symbol)
        calls.append((provider, list(symbols)))
        entry = by_provider.get(provider, ({}, {}))
        points, errors = entry(list(symbols)) if callable(entry) else entry
        got = {sym: (*point, issued_bar(sym, point[0], _rappen_text(point[1]), source=point[2]))
               for sym in symbols if (point := points.get(sym, points.get("*"))) is not None}
        return got, {sym: errors.get(sym, errors.get("*")) for sym in symbols
                     if sym not in got and (sym in errors or "*" in errors)}

    return fake, calls
