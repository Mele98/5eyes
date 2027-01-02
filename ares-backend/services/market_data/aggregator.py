"""MarketDataAggregator — Provider-Fallback-Chain mit Health-Backoff.

Setzt das Multi-Source-Versprechen um: rufe Provider in Reihenfolge auf;
erster gibt Result -> done. RateLimit/Provider-Error -> nachster Versuch.
SymbolNotFound -> ebenfalls naechster Versuch (verschiedene Provider-
Symbol-Maps).

Provider werden mit ihrem .name identifiziert. Health-State (TTL-Backoff
nach Fehler) lebt im HealthState-Helper, in-memory pro Aggregator.

Exception-Strategie:
- Wenn ALLE Provider fehlgeschlagen sind: letzte Exception re-raise
- Wenn Liste leer ist (z.B. alle unhealthy): MarketDataError

Massgebliche Quellen (BBG-1, Audit 2026-11/06, B4): Ein Provider mit
``authoritative = True`` (z. B. Bloomberg) wird NIE still uebersprungen.
Ist er ungesund, im Backoff oder liefert er einen Fehler, bricht die Kette
mit ``ProviderUnavailableError`` (bzw. ``SymbolNotFound``) ab, und der
Provider wird als ungesund markiert. Nur mit dem expliziten Schalter
``allow_fallback_from_authoritative=True`` (Policy-Hook fuer die
Tenant-Konfiguration in BBG-2; Default aus) springen die folgenden Provider
ein, und jedes Ergebnis traegt dann ``source`` UND ``fallback_reason``.
"""
from __future__ import annotations

import dataclasses
import logging
from datetime import date as Date
from types import MappingProxyType
from typing import Any, Iterable, Mapping

from .base import (
    SYMBOL_SOURCE_PROVIDER_RESPONSE,
    SYMBOL_SOURCE_REQUEST_ECHO,
    SYMBOL_SOURCES,
    Bar,
    MarketDataProvider,
    ProductInfo,
    provider_issued,
    reissue,
)
# OR-1 / A1209c-03: die eine Rappen-Regel fuer jeden Kurs- und FX-Schreiber;
# die Schreiber importieren sie hier, zusammen mit dem Identitaetsweg.
from .base import FX_DECIMALS, PRICE_DECIMALS, market_units  # noqa: F401 - Re-Export
from .exceptions import (
    AuthoritativeSymbolNotFound,
    MarketDataError,
    ProviderError,
    ProviderOrderError,
    ProviderUnavailableError,
    RateLimitError,
    SymbolNotFound,
    is_egress_refusal,
)
from .health import HealthState

logger = logging.getLogger(__name__)

AUTHORITATIVE_PROVIDER_UNAVAILABLE = "AUTHORITATIVE_PROVIDER_UNAVAILABLE"
# N-862-6: ein Rate-Limit der massgeblichen Quelle bleibt als eigener Code
# sichtbar und geht nicht im generischen Code auf.
AUTHORITATIVE_PROVIDER_RATE_LIMITED = "AUTHORITATIVE_PROVIDER_RATE_LIMITED"


# --- A1209-01 / A1209b-01: der EINE Identitaetsweg fuer Anbieterkurse -------
# Hier, beim Aggregator, weil jeder Schreiber von Anbieterkursen ihn ohnehin
# importiert. Die Regel steht genau einmal (``symbol_identity``); geprueft
# wird sie auf der Schreibseite (``confirm_identity``): jede Schreibfunktion
# fuer Anbieterkurse (``price_updater.upsert_price_history``,
# ``asset_class_price_backfill._upsert_price``/``_upsert_fx``) verlangt Symbol
# und Symbolherkunft des Kurses und ruft sie auf. ``identity_refusal`` ist
# dieselbe Pruefung fuer einen ganzen Abruf (alles oder nichts, vor jeder
# Aenderung); ``asset_class_price_backfill`` exportiert die Namen weiter.

#: C-H357-02 (h357a): explizit belegte Alias-Abbildungen, angefragtes
#: kanonisches Symbol -> vom Anbieter zurueckgemeldetes Symbol. Versioniert;
#: ohne Eintrag gilt nur exakte Gleichheit. Alle angebundenen Anbieter melden
#: das angefragte Symbol unveraendert zurueck, die Liste ist deshalb leer.
SYMBOL_ALIAS_VERSION = "symbol-alias.v1:empty"
SYMBOL_ALIASES: Mapping[str, frozenset[str]] = MappingProxyType({})

#: A1209-01: Grund einer Identitaetsablehnung (``symbol_mismatch``).
SYMBOL_MISMATCH_REASON = (
    "Quelle und Symbol der Kurszeilen widersprechen sich; eine Reihe stammt aus genau einem "
    "Instrument. Nichts geschrieben."
)


def symbol_identity(expected: str | None, returned, aliases: Mapping[str, frozenset[str]] | None = None) -> bool:
    """C-H357-02: traegt der Balken das angefragte Symbol? Exakt gleich
    oder ein explizit gelisteter Alias; fehlend oder fremd = nein. Ob das
    Symbol vom Anbieter stammt, sagt ``bar_symbol_source`` (A1209-02)."""
    if not expected or not isinstance(returned, str) or not returned:
        return False
    if returned == expected:
        return True
    return returned in (SYMBOL_ALIASES if aliases is None else aliases).get(expected, frozenset())


def bar_symbol_source(bar) -> str:
    """A1209-02: Herkunft des Balkensymbols; unbekannt = Echo der Anfrage
    (nie ein Anbieterbeleg ohne Angabe des Anbieters)."""
    value = getattr(bar, "symbol_source", None)
    return SYMBOL_SOURCE_PROVIDER_RESPONSE if value == SYMBOL_SOURCE_PROVIDER_RESPONSE else SYMBOL_SOURCE_REQUEST_ECHO


class SymbolIdentityRefused(ValueError):
    """A1209b-01: typisierte Sperre der Schreibseite -- der Kurs traegt nicht
    das angefragte Symbol (oder keine belegte Symbolherkunft). Nichts
    geschrieben. ``refusal`` wie ``identity_refusal``."""

    cause = "symbol_mismatch"

    def __init__(self, refusal: Mapping) -> None:
        self.refusal = dict(refusal)
        super().__init__(
            f"{SYMBOL_MISMATCH_REASON} Angefragt {self.refusal.get('expected')!r}, "
            f"geliefert {self.refusal.get('returned')!r}."
        )


def confirm_identity(expected_symbol: str | None, bar, *, day=None) -> tuple[str, str]:
    """A1209b-01 / A1209c-01: DIE Identitaetspruefung der Schreibseite.

    Sie glaubt dem Aufrufer nichts: geprueft wird der Balken selbst, und nur
    ein Balken aus der Provider-Schicht (``base.provider_issued``) belegt
    Symbol und Symbolherkunft. Liefert (Symbol, Herkunft) des Balkens, wenn
    er das angefragte Symbol traegt (``symbol_identity``); sonst
    ``SymbolIdentityRefused`` (auch fuer einen selbst gebauten Balken)."""
    issued = provider_issued(bar)
    returned = getattr(bar, "symbol", None)
    source = bar_symbol_source(bar) if issued else None
    if day is None:
        day = getattr(bar, "date", None)
    if not issued or not symbol_identity(expected_symbol, returned):
        raise SymbolIdentityRefused({
            "cause": SymbolIdentityRefused.cause, "expected": expected_symbol, "returned": returned,
            "symbol_source": source, "date": day.isoformat() if hasattr(day, "isoformat") else day,
            # A1209c-01: ein Balken ohne Stempel der Provider-Schicht belegt nichts.
            **({} if issued else {"provider_issued": False}),
        })
    return returned, source


def identity_refusal(expected_symbol: str, bars) -> dict | None:
    """C-H357-02 / A1209-01: ``confirm_identity`` fuer jeden Balken eines
    Abrufs -- die Ablehnung ``symbol_mismatch`` mit dem ersten fremden Balken,
    vor jeder Aenderung, fuer den ganzen Abruf (alles oder nichts)."""
    for bar in bars or ():
        try:
            confirm_identity(expected_symbol, bar)
        except SymbolIdentityRefused as exc:
            return exc.refusal
    return None


def identity_error(scope: Mapping, refusal: Mapping) -> dict:
    """A1209-01: Fehlerzeile eines abgelehnten Abrufs -- Umfang, Ursache,
    Grund und Einzelheiten der Ablehnung; nichts geschrieben."""
    return {**scope, "cause": refusal["cause"], "reason": SYMBOL_MISMATCH_REASON,
            "detail": {k: v for k, v in refusal.items() if k != "cause"}}


def _is_authoritative(provider: MarketDataProvider) -> bool:
    return bool(getattr(provider, "authoritative", False))


def validate_authoritative_order(providers: Iterable[MarketDataProvider]) -> None:
    """N-862-3: Ist eine massgebliche Quelle konfiguriert, muss sie an erster
    Stelle stehen. Sonst ``ProviderOrderError`` (kein stilles Umsortieren)."""
    ordered = list(providers)
    names = [getattr(p, "name", "?") for p in ordered]
    authoritative = [n for p, n in zip(ordered, names) if _is_authoritative(p)]
    if authoritative and not _is_authoritative(ordered[0]):
        raise ProviderOrderError(
            f"Massgebliche Quelle(n) {', '.join(authoritative)} muessen an erster Stelle stehen "
            f"(konfiguriert: {', '.join(names)}). Eine vorangestellte Quelle wuerde still liefern."
        )


class MarketDataAggregator:
    """Sequentieller Fallback ueber eine Liste von MarketDataProvidern.

    Reihenfolge entscheidet Prioritaet (Index 0 = Primary).
    """

    def __init__(
        self,
        providers: Iterable[MarketDataProvider],
        unhealthy_ttl_seconds: int = 300,
        health_registry: Any | None = None,
        allow_fallback_from_authoritative: bool = False,
    ) -> None:
        self._providers: list[MarketDataProvider] = list(providers)
        validate_authoritative_order(self._providers)
        self._health = HealthState(unhealthy_ttl_seconds=unhealthy_ttl_seconds)
        self._health_registry = health_registry
        self._allow_fallback_from_authoritative = bool(allow_fallback_from_authoritative)

    @property
    def providers(self) -> list[MarketDataProvider]:
        return list(self._providers)

    @property
    def health(self) -> HealthState:
        return self._health

    @property
    def allow_fallback_from_authoritative(self) -> bool:
        return self._allow_fallback_from_authoritative

    def _record_unhealthy(self, provider: MarketDataProvider, action_name: str, exc: BaseException) -> None:
        if self._health_registry is None:
            return
        try:
            self._health_registry.mark_unhealthy(
                provider.name,
                reason=str(exc),
                operation=action_name,
                error_type=exc.__class__.__name__,
                consecutive_errors=self._health.consecutive_errors(provider.name),
            )
        except Exception:  # noqa: BLE001 - observation must never affect pricing
            logger.debug("provider-health registry unhealthy write failed", exc_info=True)

    def _record_healthy(self, provider: MarketDataProvider, action_name: str) -> None:
        if self._health_registry is None:
            return
        try:
            self._health_registry.mark_healthy(provider.name, operation=action_name)
        except Exception:  # noqa: BLE001
            logger.debug("provider-health registry healthy write failed", exc_info=True)

    # ------------------------------------------------------------------ #
    # Massgebliche Quellen (BBG-1)
    # ------------------------------------------------------------------ #
    @staticmethod
    def _unavailable_from(provider: MarketDataProvider, exc: BaseException | None, detail: str) -> ProviderUnavailableError:
        if isinstance(exc, ProviderUnavailableError):
            return exc
        default_code = (
            AUTHORITATIVE_PROVIDER_RATE_LIMITED if isinstance(exc, RateLimitError) else AUTHORITATIVE_PROVIDER_UNAVAILABLE
        )
        code = getattr(exc, "code", None) or default_code
        message = f"[{code}] Massgebliche Quelle {provider.name} nicht verfuegbar: {detail}"
        return ProviderUnavailableError(message, code=code, provider=provider.name)

    def _authoritative_failed(
        self,
        provider: MarketDataProvider,
        exc: BaseException | None,
        detail: str,
    ) -> str:
        """Massgebliche Quelle ausgefallen: ohne Policy hart abbrechen,
        mit Policy den sichtbaren Fallback-Grund zurueckgeben."""
        if isinstance(exc, SymbolNotFound):
            if not self._allow_fallback_from_authoritative:
                if isinstance(exc, AuthoritativeSymbolNotFound):
                    raise exc
                raise AuthoritativeSymbolNotFound(
                    f"Massgebliche Quelle {provider.name} kennt das Symbol nicht: {exc}",
                    provider=provider.name,
                ) from exc
            return f"{provider.name}: SYMBOL_NOT_FOUND: {exc}"
        unavailable = self._unavailable_from(provider, exc, detail)
        # N-862-4: Abbruch wegen der massgeblichen Quelle ist fuer Aufrufer
        # (Preis-Updater) erkennbar, damit dort kein eigener Fallback greift.
        unavailable.authoritative_failure = True
        if not self._allow_fallback_from_authoritative:
            if unavailable is exc:
                raise unavailable
            raise unavailable from exc
        return f"{provider.name}: {unavailable.code}: {unavailable}"

    def _candidates(self, action_name: str) -> tuple[list[MarketDataProvider], list[str]]:
        """Provider in Reihenfolge, gefiltert auf currently-healthy.

        Liefert zusaetzlich die Fallback-Gruende fuer uebersprungene
        massgebliche Provider (nur bei aktiver Fallback-Policy, sonst
        wird hier bereits abgebrochen).
        """
        result: list[MarketDataProvider] = []
        reasons: list[str] = []
        for p in self._providers:
            authoritative = _is_authoritative(p)
            if not self._health.is_healthy(p.name):
                if authoritative:
                    last = getattr(p, "last_unavailable_error", None)
                    reasons.append(self._authoritative_failed(p, last, "Provider ist im Health-Backoff"))
                continue
            try:
                healthy = bool(p.is_healthy())
                health_exc: BaseException | None = None
            except Exception as exc:  # noqa: BLE001 - defensive
                if is_egress_refusal(exc):
                    # A1209c-06: nur die typisierte Egress-Sperre (EgressBlocked) ist
                    # kein Provider-Ausfall; der Sperrgrund geht an den Aufrufer. Jede
                    # andere PermissionError (z. B. Dateirechte) = Health-Check fehlgeschlagen.
                    raise
                healthy = False
                health_exc = exc
            if not healthy:
                if authoritative:
                    last = getattr(p, "last_unavailable_error", None) or health_exc
                    unavailable = self._unavailable_from(p, last, "Health-Check fehlgeschlagen")
                    self._health.mark_unhealthy(p.name)
                    self._record_unhealthy(p, action_name, unavailable)
                    reasons.append(self._authoritative_failed(p, unavailable, "Health-Check fehlgeschlagen"))
                continue
            result.append(p)
        return result, reasons

    @staticmethod
    def _mark_fallback(result: Any, reasons: list[str]) -> Any:
        if not reasons:
            return result
        reason = "; ".join(reasons)
        if isinstance(result, Bar):
            return reissue(result, fallback_reason=reason)  # A1209c-01: Stempel bleibt
        if isinstance(result, ProductInfo):
            return dataclasses.replace(result, fallback_reason=reason)
        if isinstance(result, list):
            return [
                reissue(item, fallback_reason=reason) if isinstance(item, Bar) else item
                for item in result
            ]
        return result

    def _call_chain(self, action_name: str, action):
        """Generischer Fallback-Loop. action(provider) liefert Result oder
        wirft. Sammelt letzte Exception fuer Re-Raise.
        """
        candidates, reasons = self._candidates(action_name)
        if not candidates:
            raise MarketDataError(
                f"{action_name}: kein gesunder Provider verfuegbar "
                f"(insgesamt {len(self._providers)} konfiguriert)"
            )
        last_exc: BaseException | None = None
        for provider in candidates:
            try:
                result = action(provider)
            except RateLimitError as exc:
                logger.warning("%s: %s rate-limited (%s)", action_name, provider.name, exc)
                self._health.mark_unhealthy(provider.name)
                self._record_unhealthy(provider, action_name, exc)
                last_exc = exc
                if _is_authoritative(provider):
                    reasons.append(self._authoritative_failed(provider, exc, str(exc)))
                continue
            except SymbolNotFound as exc:
                # SymbolNotFound: weitermachen, Provider bleibt healthy
                last_exc = exc
                if _is_authoritative(provider):
                    reasons.append(self._authoritative_failed(provider, exc, str(exc)))
                continue
            except ProviderError as exc:
                logger.warning(
                    "%s: %s provider error (%s)", action_name, provider.name, exc,
                )
                self._health.mark_unhealthy(provider.name)
                self._record_unhealthy(provider, action_name, exc)
                last_exc = exc
                if _is_authoritative(provider):
                    reasons.append(self._authoritative_failed(provider, exc, str(exc)))
                continue
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "%s: %s unexpected error (%s)", action_name, provider.name, exc,
                )
                self._health.mark_unhealthy(provider.name)
                self._record_unhealthy(provider, action_name, exc)
                last_exc = exc
                if _is_authoritative(provider):
                    reasons.append(self._authoritative_failed(provider, exc, str(exc)))
                continue
            # Erfolg: Provider bleibt/wird healthy
            self._health.mark_healthy(provider.name)
            self._record_healthy(provider, action_name)
            return self._mark_fallback(result, reasons)
        # Kein Provider erfolgreich -> letzte Exception werfen
        if isinstance(last_exc, BaseException):
            raise last_exc
        raise MarketDataError(f"{action_name}: alle Provider lieferten kein Resultat")

    # ------------------------------------------------------------------ #
    def get_eod(self, symbol: str, on_date: Date) -> Bar:
        return self._call_chain(
            f"get_eod({symbol}, {on_date})",
            lambda p: p.get_eod(symbol, on_date),
        )

    def get_history(self, symbol: str, start: Date, end: Date) -> list[Bar]:
        # get_history hat speziellere Semantik: leere Liste ist legitim,
        # nicht zwingend ein Fallback-Trigger. Aber wenn ein Provider [] gibt
        # und der naechste echte Daten haette, sollten wir diesen nutzen.
        # Pragmatisch: erste nicht-leere Antwort gewinnt.
        action_name = f"get_history({symbol})"
        candidates, reasons = self._candidates(action_name)
        if not candidates:
            raise MarketDataError(
                f"get_history({symbol}): kein gesunder Provider verfuegbar"
            )
        last_exc: BaseException | None = None
        for provider in candidates:
            try:
                result = provider.get_history(symbol, start, end)
            except (RateLimitError, ProviderError) as exc:
                logger.warning(
                    "get_history(%s): %s error (%s)", symbol, provider.name, exc,
                )
                self._health.mark_unhealthy(provider.name)
                self._record_unhealthy(provider, action_name, exc)
                last_exc = exc
                if _is_authoritative(provider):
                    reasons.append(self._authoritative_failed(provider, exc, str(exc)))
                continue
            except SymbolNotFound as exc:
                last_exc = exc
                if _is_authoritative(provider):
                    reasons.append(self._authoritative_failed(provider, exc, str(exc)))
                continue
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "get_history(%s): %s unexpected (%s)", symbol, provider.name, exc,
                )
                self._health.mark_unhealthy(provider.name)
                self._record_unhealthy(provider, action_name, exc)
                last_exc = exc
                if _is_authoritative(provider):
                    reasons.append(self._authoritative_failed(provider, exc, str(exc)))
                continue
            self._health.mark_healthy(provider.name)
            self._record_healthy(provider, action_name)
            if result:
                return self._mark_fallback(result, reasons)
            # leere Liste: weiter zum naechsten Provider, aber keinen Fehler werfen
            last_exc = SymbolNotFound(f"{provider.name}: leeres history fuer {symbol}")
            if _is_authoritative(provider):
                # Leere Antwort der massgeblichen Quelle ist ein legitimes
                # Ergebnis (leerer Bereich), kein Anlass fuer einen Fallback.
                return []
        # Wenn wir hier sind: kein Provider hatte Daten
        # Wenn der letzte Fehler ein "echter" Provider-Fehler war, raise.
        # Wenn nur leere Listen, leere Liste zurueck.
        if isinstance(last_exc, (RateLimitError, ProviderError)):
            raise last_exc
        return []

    def lookup_isin(self, isin: str) -> ProductInfo:
        return self._call_chain(
            f"lookup_isin({isin})",
            lambda p: p.lookup_isin(isin),
        )
