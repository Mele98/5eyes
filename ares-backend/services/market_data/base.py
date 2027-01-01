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

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import date as Date
from decimal import Decimal
from typing import Optional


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
    unveraendert stehen -- die Identitaetspruefung lehnt sie ab."""
    if not isinstance(reported, str) or not reported.strip():
        return canonical, SYMBOL_SOURCE_REQUEST_ECHO
    if not reported.isascii():
        return reported, SYMBOL_SOURCE_PROVIDER_RESPONSE
    if reported.strip().upper() == str(provider_native).strip().upper():
        return canonical, SYMBOL_SOURCE_PROVIDER_RESPONSE
    return reported.strip(), SYMBOL_SOURCE_PROVIDER_RESPONSE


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
