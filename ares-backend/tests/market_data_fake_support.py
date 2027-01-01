"""Test-Anbieter wie echte Anbieter: Balken tragen das angefragte Symbol.

H-379 A1209-01: Jeder Schreiber von Anbieterbalken prueft jetzt die Identitaet
(``identity_refusal``). Aeltere Doppel lieferten ``SimpleNamespace``-Balken
ohne ``symbol``; echte Anbieter setzen es immer (mindestens als Echo der
Anfrage). ``echo_symbol`` stempelt deshalb NUR fehlende Symbole mit dem
angefragten; ein gesetztes (auch fremdes) Symbol bleibt unveraendert, damit
Proben mit fremdem Instrument weiter rot werden.
"""
from __future__ import annotations

import dataclasses
import functools
from types import SimpleNamespace


def with_symbol(bar, symbol: str):
    if getattr(bar, "symbol", None) is not None:
        return bar
    if dataclasses.is_dataclass(bar):
        return dataclasses.replace(bar, symbol=symbol)
    return SimpleNamespace(**{**vars(bar), "symbol": symbol})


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
    return pu.PricePoint(requested_symbol=symbol, symbol=symbol, symbol_source="request_echo", **fields)


def fake_symbol_fetch(by_provider, real=None):
    """A1209b-01: Doppel des einen Abrufwegs ``price_updater._fetch_symbol_points``.

    ``by_provider``: Anbieter -> (Punkte, Fehler) je Symbol, Punkt =
    (Datum, Rappen, Quelle); ``"*"`` gilt fuer jedes angefragte Symbol, ein
    aufrufbarer Wert wird mit den Symbolen aufgerufen. Punkte tragen das
    angefragte Symbol als Echo (``request_echo``). Anbieter ohne Eintrag gehen
    an ``real`` (z. B. Bloomberg-Stub, unbekannter Anbieter), sonst leer.
    Liefert (Doppel, Aufrufe der gedoubelten Anbieter)."""
    calls = []

    def fake(symbols, *, provider, product_by_symbol=None):
        if provider not in by_provider and real is not None:
            return real(symbols, provider=provider, product_by_symbol=product_by_symbol)
        calls.append((provider, list(symbols)))
        entry = by_provider.get(provider, ({}, {}))
        points, errors = entry(list(symbols)) if callable(entry) else entry
        got = {sym: (*point, sym, "request_echo") for sym in symbols
               if (point := points.get(sym, points.get("*"))) is not None}
        return got, {sym: errors.get(sym, errors.get("*")) for sym in symbols
                     if sym not in got and (sym in errors or "*" in errors)}

    return fake, calls
