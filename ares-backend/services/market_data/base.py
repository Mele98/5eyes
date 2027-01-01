"""Provider-Interface fuer Market-Data-Quellen.

Ueberlegen: jeder Provider (yfinance, stooq, alphavantage, twelvedata, ...)
muss dieselben drei Operationen sauber liefern: EOD-Preis, History und
ID-Lookup. Mehr braucht der Aggregator vorerst nicht. FX-Spezifika kommen
ueber denselben get_eod-Pfad mit FX-Symbol-Konvention (z.B. 'EURCHF=X').

Die Datenklassen Bar/ProductInfo sind frozen (Wertobjekte). Preise sind
Decimal-basiert, damit kein Float-Drift in Audit-Pfaden entsteht.

Health-Check ist Default-True, jeder Provider kann das ueberschreiben.
"""
from __future__ import annotations

import dataclasses
import functools
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import date as Date
from decimal import Decimal
from typing import Optional

# OR-1 / A1209c-03: die Half-up-Bausteine des gemeinsamen Rundungsblatts
# (``ares-rounding/1``), keine zweite Rundungsarithmetik.
from core.presentation_rounding import _round_units, to_decimal


#: A1209-02 (H-379): Herkunft von ``Bar.symbol``. ``provider_response`` = der
#: Anbieter hat das Instrument in seiner Antwort selbst gemeldet (und es ist das
#: angefragte bzw. dessen anbietereigene Schreibweise); ``request_echo`` = die
#: Antwort traegt kein Symbol, ``symbol`` ist das Argument der Anfrage. Nur
#: ``provider_response`` belegt das Instrument; ``request_echo`` ist «Symbol der
#: Anfrage». Standard ist das Echo -- nie ein Beleg ohne Bau.
SYMBOL_SOURCE_PROVIDER_RESPONSE = "provider_response"
SYMBOL_SOURCE_REQUEST_ECHO = "request_echo"
SYMBOL_SOURCES = (SYMBOL_SOURCE_PROVIDER_RESPONSE, SYMBOL_SOURCE_REQUEST_ECHO)


def response_symbol(canonical: str, provider_native: str, reported) -> tuple[str, str]:
    """(``Bar.symbol``, ``Bar.symbol_source``) aus dem Symbol der Antwort.

    ``reported`` = Symbol, das der Anbieter in seiner Antwort meldet (``None``
    = keines). Meldet er die Schreibweise, mit der angefragt wurde
    (``provider_native``, Gross-/Kleinschreibung wie beim Anbieter ohne
    Bedeutung), gilt das kanonische Symbol als belegt. Meldet er ein anderes,
    traegt der Balken genau dieses fremde Symbol (die Identitaetspruefung
    lehnt ihn dann ab). Ohne Meldung bleibt es beim Echo der Anfrage.

    A1209b-03: gefaltet (Rand-Leerraum, Gross-/Kleinschreibung) wird nur
    reines ASCII. Eine Meldung mit einem Nicht-ASCII-Zeichen (z. B. ``\u0131``,
    ``\ufb01``, ``\xdf``, ``\u017f``, geschuetztes Leerzeichen) bleibt
    unveraendert stehen -- die Identitaetspruefung lehnt sie ab.

    A1209c-07: am Rand entfernt werden nur ASCII-Leerzeichen und Tab
    (``SYMBOL_EDGE_SPACE``). Eine Meldung mit einem Steuerzeichen (z. B.
    ``\x1f``, ``\n``, ``\x00``; ``str.strip()`` entfernte ``\x1c``-``\x1f``
    still) bleibt unveraendert stehen und wird abgelehnt."""
    if not isinstance(reported, str) or not reported.strip(SYMBOL_EDGE_SPACE):
        return canonical, SYMBOL_SOURCE_REQUEST_ECHO
    folded = reported.strip(SYMBOL_EDGE_SPACE)
    if not folded.isascii() or not folded.isprintable():
        return reported, SYMBOL_SOURCE_PROVIDER_RESPONSE
    if folded.upper() == str(provider_native).strip(SYMBOL_EDGE_SPACE).upper():
        return canonical, SYMBOL_SOURCE_PROVIDER_RESPONSE
    return folded, SYMBOL_SOURCE_PROVIDER_RESPONSE


#: A1209c-07: einzige Randzeichen, die an einem Antwortsymbol gefaltet werden.
SYMBOL_EDGE_SPACE = " \t"


# --- OR-1 / A1209c-03: DIE Rappen-Regel fuer Marktdaten --------------------
#: Regelkennung (Evidenz, PR): Dezimaltext, exakt, half-up vom Nullpunkt weg.
MARKET_UNITS_RULE = "market-units.v1:decimal-text+half-up"
#: Speichermasse der Kurstabellen (Nachkommastellen der Ganzzahl).
PRICE_DECIMALS = 2  # Rappen bzw. Hundertstel der Kurswaehrung
FX_DECIMALS = 4  # Kurs x10000
NAV_DECIMALS = 6  # NAV x10^6 (Millionstel)


def market_units(value, decimals: int) -> int | None:
    """Anbieterwert -> ganzzahliger Speicherwert mit ``decimals`` Stellen.

    DIE eine Umrechnung fuer jeden Kurs- und FX-Schreiber (Tagesjob,
    Backfill, Preis-Updater, NAV-Import): gelesen wird die Dezimal-
    Zeichenkette (``Decimal(str(value))``; ein ``Decimal`` unveraendert),
    gerundet exakt half-up vom Nullpunkt weg (``ares-rounding/1``,
    ``core.presentation_rounding``), nie ueber ``float`` und nie Banker's
    Rounding: ``100.005 -> 10001``, ``0.125 -> 13``, ``1.005 -> 101``,
    ``4.935 -> 494`` (Rappen), ``0.88125 -> 8813`` (x10000).
    ``None`` = kein Zahlwert (``None``, bool, NaN, unendlich, kein Dezimaltext)."""
    if value is None or isinstance(value, bool):
        return None
    try:
        exact = value if isinstance(value, Decimal) else Decimal(str(value))
    except (ArithmeticError, ValueError, TypeError):
        return None
    if not exact.is_finite():
        return None
    parsed = to_decimal(exact)
    if parsed is None:
        return None
    negative, units = _round_units(parsed, int(decimals))
    return -units if negative else units


@dataclass(frozen=True)
class Bar:
    """Ein End-of-Day OHLC-Eintrag fuer ein Symbol.

    volume kann None sein, wenn der Provider kein Volumen liefert (z.B. FX).
    currency ist die Quotierungswaehrung (z.B. 'CHF' bei UBSG.SW).
    """
    symbol: str
    date: Date
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    currency: str
    volume: Optional[int] = None
    adjusted_close: Optional[Decimal] = None
    source: str = "unknown"
    # BBG-1: gesetzt, wenn der Wert NICHT von der massgeblichen Quelle stammt,
    # sondern von einer explizit erlaubten Ersatzquelle (``source``). None =
    # kein Fallback. Ein Fallback ist damit im Ergebnis immer sichtbar.
    fallback_reason: Optional[str] = None
    # A1209-02: Herkunft von ``symbol`` (siehe SYMBOL_SOURCES).
    symbol_source: str = SYMBOL_SOURCE_REQUEST_ECHO


# --- A1209c-01: Herkunft eines Balkens nur aus der Provider-Schicht --------
# Symbol und Symbolherkunft eines Kurses sind fuer Aufrufer nicht frei
# waehlbar: geschrieben wird nur ein Balken, den eine Provider-Klasse geliefert
# hat (``get_eod``/``get_history`` jeder Unterklasse von
# ``MarketDataProvider`` stempeln ihr Ergebnis, ``__init_subclass__``) bzw. den
# der Cache des Aggregators aus einem solchen Balken wiederherstellt. Ein selbst
# gebauter ``Bar(..., symbol_source="provider_response")`` traegt den Stempel
# nicht und wird von ``aggregator.confirm_identity`` abgelehnt. Den Stempel
# setzen nur dieses Modul, der Aggregator und der Cache (Strukturwaechter
# tests/test_h388_a1209b_schreibseite.py, Laufzeit tests/test_h394_a1209c_herkunft.py).
_PROVIDER_SEAL = object()
_SEAL_ATTR = "_ares_provider_issued"


def _issue(bar):
    """Stempelt einen Balken als Ergebnis der Provider-Schicht."""
    if bar is not None:
        try:
            object.__setattr__(bar, _SEAL_ATTR, _PROVIDER_SEAL)
        except (AttributeError, TypeError):  # unveraenderlicher Typ: kein Stempel (fail-closed)
            pass
    return bar


def provider_issued(bar) -> bool:
    """True nur fuer einen Balken aus der Provider-Schicht (siehe oben)."""
    return getattr(bar, _SEAL_ATTR, None) is _PROVIDER_SEAL


def reissue(bar, **changes):
    """``dataclasses.replace`` mit Stempel: eine Kopie traegt ihn nur, wenn
    das Original ihn trug (Aggregator: Fallback-Grund)."""
    copy = dataclasses.replace(bar, **changes)
    return _issue(copy) if provider_issued(bar) else copy


def _issuing(method):
    @functools.wraps(method)
    def issued(self, *args, **kwargs):
        result = method(self, *args, **kwargs)
        for item in (result if isinstance(result, list) else [result]):
            _issue(item)
        return result

    issued._ares_issuing = True
    return issued


@dataclass(frozen=True)
class ProductInfo:
    """Master-Daten zu einem Wertpapier.

    Mindestens isin oder ticker muss gesetzt sein. name ist meist gesetzt.
    Andere Felder sind Best-Effort, je nach Provider-Coverage.
    """
    isin: Optional[str]
    ticker: Optional[str]
    name: Optional[str]
    exchange: Optional[str] = None
    currency: Optional[str] = None
    asset_class: Optional[str] = None
    country: Optional[str] = None
    figi: Optional[str] = None
    source: str = "unknown"
    fallback_reason: Optional[str] = None  # BBG-1, siehe Bar.fallback_reason


class MarketDataProvider(ABC):
    """Abstract-Class fuer alle Market-Data-Quellen.

    Konkrete Implementierungen liegen in services/market_data/providers/.
    Aggregator (Phase 5) instantiiert eine Liste von Providern und ruft
    diese Methoden in Reihenfolge.

    Eine konkrete Implementierung MUSS:
    - eindeutigen `name` haben (z.B. 'yfinance', 'stooq')
    - get_eod liefern oder SymbolNotFound werfen
    - Provider-Fehler in ProviderError/RateLimitError mappen
    - is_healthy() True liefern wenn nutzbar (kein Default-Override noetig)
    """

    name: str = "abstract"

    def __init_subclass__(cls, **kwargs):
        """A1209c-01: ``get_eod``/``get_history`` jeder Provider-Klasse
        stempeln ihre Balken (Herkunft aus der Provider-Schicht)."""
        super().__init_subclass__(**kwargs)
        for name in ("get_eod", "get_history"):
            method = cls.__dict__.get(name)
            if callable(method) and not getattr(method, "_ares_issuing", False):
                setattr(cls, name, _issuing(method))

    # BBG-1 (Audit 2026-11/06, B4): massgebliche (lizenzierte bzw. explizit
    # gewaehlte) Quelle. Faellt sie aus, bricht der Aggregator mit
    # ProviderUnavailableError ab, statt still auf die naechste (Gratis-)
    # Quelle zu wechseln. Gratisquellen bleiben False (bisherige Kaskade).
    authoritative: bool = False

    @abstractmethod
    def get_eod(self, symbol: str, on_date: Date) -> Bar:
        """End-of-Day Bar fuer ein Symbol an einem konkreten Datum.

        Wenn das Datum auf einem Wochenende/Feiertag liegt, soll der
        Provider den letzten verfuegbaren Handelstag <= on_date liefern.
        Raises:
            SymbolNotFound: Symbol unbekannt
            RateLimitError: Provider-Limit erreicht
            ProviderError: alle anderen Fehler (Netz, Parsing, 5xx)
        """

    @abstractmethod
    def get_history(self, symbol: str, start: Date, end: Date) -> list[Bar]:
        """Bars im Datumsbereich [start, end] (inklusive beider).

        Liefert leere Liste statt SymbolNotFound, wenn Bereich leer ist.
        """

    @abstractmethod
    def lookup_isin(self, isin: str) -> ProductInfo:
        """Master-Daten fuer eine ISIN.

        Raises:
            SymbolNotFound: ISIN beim Provider unbekannt
            ProviderError: andere Fehler
        """

    def is_healthy(self) -> bool:
        """Schneller Health-Check (default True).

        Konkrete Provider koennen z.B. einen leichten Ping-Call machen.
        Aggregator nutzt das fuer Fallback-Reihenfolge.
        """
        return True
