"""Exception-Hierarchie fuer Market-Data-Provider.

Alle Provider-Fehler erben von MarketDataError. Spezifische Exceptions
erlauben dem Aggregator zwischen "weiter zum naechsten Provider" und
"harter Abbruch" zu unterscheiden.
"""
from __future__ import annotations

from services.egress_manifest import EgressBlocked


class MarketDataError(Exception):
    """Basisklasse fuer alle Market-Data-Probleme."""


class ProviderError(MarketDataError):
    """Genereller Provider-Fehler (Netzwerk, 5xx, Parsing).

    Aggregator soll bei diesem Fehler den naechsten Provider in der Chain
    versuchen.
    """


class RateLimitError(ProviderError):
    """Provider hat das Rate-Limit erreicht.

    Aggregator soll den naechsten Provider versuchen UND den aktuellen
    Provider fuer eine Weile als unhealthy markieren (Backoff).
    """


class SymbolNotFound(MarketDataError):
    """Das angefragte Symbol existiert beim Provider nicht.

    Bei diesem Fehler ist Provider-Fallback meist sinnlos: der Symbol-Code
    war wahrscheinlich falsch. Aggregator soll dennoch einen Fallback
    versuchen, weil verschiedene Provider unterschiedliche Symbol-Maps
    haben.
    """


class ProviderUnavailableError(ProviderError):
    """Die Quelle ist gar nicht erreichbar bzw. nicht betriebsbereit.

    BBG-1 (Audit 2026-11/06, B2/B3): z. B. Bloomberg ohne installiertes
    ``blpapi``, ohne laufendes Terminal/Session oder ohne Refdata-Service.
    Das ist ausdruecklich KEIN ``SymbolNotFound`` ("Symbol unbekannt"):
    der Aufrufer muss "Quelle nicht verfuegbar" sehen. ``code`` traegt einen
    maschinenlesbaren Grund (z. B. ``BLOOMBERG_SESSION_UNAVAILABLE``).

    Fuer massgebliche Provider (``MarketDataProvider.authoritative``) bricht
    der Aggregator bei diesem Fehler ab, statt still auf Gratisquellen
    zurueckzufallen.
    """

    def __init__(self, message: str, *, code: str = "PROVIDER_UNAVAILABLE", provider: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.provider = provider


class ProviderOrderError(MarketDataError, ValueError):
    """N-862-3: Eine massgebliche Quelle (``authoritative``) ist konfiguriert,
    steht aber nicht an erster Stelle. Eine davor stehende Gratisquelle wuerde
    sonst still liefern, obwohl die massgebliche Quelle gesund ist. Die
    Konfiguration wird deshalb abgelehnt statt umsortiert."""


class AuthoritativeSymbolNotFound(SymbolNotFound):
    """N-862-6: Die massgebliche Quelle kennt das Symbol nicht. Die Kette
    bricht ab (kein Fallback auf eine Gratisquelle, die denselben String
    haeufig einem anderen Instrument zuordnet)."""

    def __init__(self, message: str, *, provider: str | None = None) -> None:
        super().__init__(message)
        self.provider = provider


def egress_refusal(exc: BaseException | None) -> BaseException | None:
    """Die Egress-Sperre in der Ursachenkette von ``exc``. requests/urllib3
    verpacken sie in einen Verbindungsfehler; sie ist aber keine Provider-
    Stoerung, sondern eine Freigabeentscheidung, und ihr Grund muss beim
    Aufrufer ankommen.

    A1209c-06: als Sperre gilt NUR die eigene typisierte Ausnahme
    ``services.egress_manifest.EgressBlocked`` -- eine gewoehnliche
    ``PermissionError`` (Dateirechte, Cache-Ordner) ist ein Providerfehler.
    Besucht werden alle Zweige: ``__cause__`` UND ``__context__``, ``.reason``
    (urllib3 ``MaxRetryError``), Ausnahmen in ``args`` und die Glieder einer
    ``ExceptionGroup``; Zyklen terminieren."""
    seen: set[int] = set()
    pending = [exc]
    while pending:
        current = pending.pop(0)
        if not isinstance(current, BaseException) or id(current) in seen:
            continue
        if isinstance(current, EgressBlocked):
            return current
        seen.add(id(current))
        pending.extend([current.__cause__, current.__context__, getattr(current, "reason", None),
                        *getattr(current, "exceptions", ()), *current.args])
    return None


def is_egress_refusal(exc: BaseException | None) -> bool:
    """A1209c-06: liegt eine typisierte Egress-Sperre in der Kette?"""
    return egress_refusal(exc) is not None
