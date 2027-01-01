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
