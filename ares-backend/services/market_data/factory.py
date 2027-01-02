"""Factory zum Bauen eines MarketDataAggregators aus den Settings.

Liest `MARKET_DATA_PROVIDERS` aus config.settings (komma-separierte
Reihenfolge) und baut daraus einen fertig konfigurierten Aggregator.

Die Provider-Aufloesung liegt in ``provider_registry``: eingebaute Provider
(yfinance, stooq, alphavantage, twelvedata) und per Entry-Point entdeckte
externe Provider werden zu einer kollisionsgeprueften Map vereinigt. Ein
explizit konfigurierter, aber nicht verfuegbarer Provider ist ein harter
Fehler (``ProviderConfigurationError``) — kein stiller Rueckfall. Nur ohne
Konfiguration gelten die Defaults `yfinance,stooq` (W2-804-02).
"""
from __future__ import annotations

from .aggregator import MarketDataAggregator
from .provider_registry import BUILTIN_PROVIDERS, ProviderConfigurationError, resolve_providers

__all__ = ["ProviderConfigurationError", "build_default_aggregator", "build_provider_aggregator"]


def _settings(settings: object | None) -> object:
    if settings is None:
        from config import settings as _global_settings  # type: ignore[import-not-found]
        return _global_settings
    return settings


def _health_registry():
    try:
        from .provider_health_registry import build_default_registry
        return build_default_registry()
    except Exception:  # noqa: BLE001 - registry is observational only
        return None


def build_provider_aggregator(name: str, settings: object | None = None) -> MarketDataAggregator:
    """A1209b-01: Aggregator mit genau EINEM eingebauten Anbieter (Preis-Updater
    mit ``PRICE_REFRESH_PRIMARY_PROVIDER=yfinance|stooq|twelvedata``). Damit
    laeuft jeder Kursabruf ueber die Provider-Klasse -- kein zweiter Abrufcode."""
    settings = _settings(settings)
    key = str(name or "").strip().lower()
    if key not in BUILTIN_PROVIDERS:
        raise ProviderConfigurationError(f"Marktdaten-Provider {name!r} ist nicht eingebaut.")
    ttl = int(getattr(settings, "market_data_unhealthy_ttl_seconds", 300) or 300)
    return MarketDataAggregator(providers=[BUILTIN_PROVIDERS[key](settings)], unhealthy_ttl_seconds=ttl,
                                health_registry=_health_registry())


def build_default_aggregator(settings: object | None = None) -> MarketDataAggregator:
    """Baut den Aggregator anhand der Settings (oder importierter Default).

    Wenn keine Provider konfiguriert sind, wird `yfinance,stooq` genutzt.
    Ist eine Konfiguration vorhanden, muss jeder genannte Provider eindeutig
    verfuegbar sein, sonst ``ProviderConfigurationError`` (fail-closed).
    """
    settings = _settings(settings)
    providers = resolve_providers(settings)
    ttl = int(getattr(settings, "market_data_unhealthy_ttl_seconds", 300) or 300)
    return MarketDataAggregator(
        providers=providers,
        unhealthy_ttl_seconds=ttl,
        health_registry=_health_registry(),
    )
