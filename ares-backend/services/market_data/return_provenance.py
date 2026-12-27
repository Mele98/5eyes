"""H-292 BT-12 / BT-01-Grundlage: Provenienz je Jahresrendite-Zeile.

Jede Zeile in ``asset_class_annual_returns`` traegt (ab dieser Revision):

- ``return_currency``: ISO-4217-Waehrung aus dem Waehrungskatalog
  (``KNOWN_RETURN_CURRENCIES``), in der die Rendite gemessen wurde
  (z. B. ``"USD"`` fuer die USD-Proxys des Standard-Backfills); ein
  unbekannter Code ist keine belegte Waehrung (C297-04).
- ``return_basis``: ``"TR"`` (Gesamtrendite inkl. Ausschuettungen),
  ``"PR"`` (Kursrendite, ohne Dividenden), ``"TR_EST"`` (Kursrendite plus
  geschaetzte Dividendenrendite, Naeherung fuer Jahre vor einem
  Gesamtrendite-Index) oder ``"MODEL_ACCRUAL"`` (modellierte Wiederanlage
  einer Zinssatzreihe nach dokumentierter Quotierung, C297-05; keine
  beobachtete Gesamtrendite).

``NULL`` bedeutet: Altbestand, nicht belegbar. Verbraucher, die eine
Gesamtrendite bzw. eine bekannte Waehrung brauchen, behandeln ``NULL``
fail-closed (nie still als CHF oder als Gesamtrendite).

``resolve_row_provenance`` liefert fuer Altbestand (Spalten NULL) die Werte,
die aus der Quellenangabe eindeutig ableitbar sind -- beim Lesen, auf SQLite
und PostgreSQL identisch; der Bestand selbst wird nicht umgeschrieben.
"""
from __future__ import annotations

from typing import Any, Optional

from core.presentation_rounding import CURRENCY_EXPONENTS
from services.market_data.symbol_catalog import SUB_ASSET_CATALOG, yield_series_symbols
# H-334: Handelskalender; ``calendar_maintenance_status`` ist ueber
# annual_returns_backfill (Re-Export) fuer die Administration erreichbar.
from services.trading_calendar import VENUES as TRADING_VENUES
from services.trading_calendar import calendar_maintenance_status  # noqa: F401
from services.trading_calendar import TRADING_CALENDAR_VERSION, is_trading_day, last_trading_day, venue_label  # noqa: F401 - Jahres-Backfill (D1-12)

RETURN_BASIS_TR = "TR"
RETURN_BASIS_PR = "PR"
RETURN_BASIS_TR_EST = "TR_EST"
# Codex H-297 / C297-05: modellierter Ertrag aus einer Zinssatzreihe
# (Wiederanlage zum beobachteten Satz nach dokumentierter Quotierung). Kein
# beobachteter Gesamtertrag eines konkreten Instruments, also nie ``TR``.
RETURN_BASIS_MODEL_ACCRUAL = "MODEL_ACCRUAL"
RETURN_BASIS_VALUES: frozenset[str] = frozenset(
    {RETURN_BASIS_TR, RETURN_BASIS_PR, RETURN_BASIS_TR_EST, RETURN_BASIS_MODEL_ACCRUAL}
)

# Kennzeichen in der Quellenangabe: Kursrendite ohne Dividenden.
PRICE_RETURN_SOURCE_SUFFIX = ":price_return"
# Kennzeichen in der Quellenangabe: Modellertrag aus einer Zinssatzreihe (BT-18).
YIELD_ACCRUAL_SOURCE_SUFFIX = ":yield_accrual"

# Proxy-Symbole des Standard-Backfills (annual_returns_backfill.DEFAULT_SYMBOL_MAP)
# und ihre Notierungswaehrung. Nur diese Symbole sind fuer den Altbestand
# eindeutig zuordenbar; frei gewaehlte Symbole bleiben NULL.
DEFAULT_PROXY_CURRENCY: dict[str, str] = {
    "URTH": "USD",
    "AGG": "USD",
    "VNQ": "USD",
    "GLD": "USD",
    "BIL": "USD",
}

# Codex H-333 C-H333-02: Handelsplatz der Standard-Proxies (MIC des
# Handelskalenders, services.trading_calendar). Alle fuenf sind an der NYSE
# Arca kotiert, die den Feiertagskalender der NYSE fuehrt. Ein anderes Symbol
# hat keinen hinterlegten Handelsplatz: ohne Kalender ist kein Jahr voll (nie
# aus Symbol-Suffixen geraten, vgl. DEFAULT_CURRENCY_MAP im Tageskurs-Backfill).
PROXY_TRADING_VENUES: dict[str, str] = {
    "URTH": "XNYS",
    "AGG": "XNYS",
    "VNQ": "XNYS",
    "GLD": "XNYS",
    "BIL": "XNYS",
}


# Handelsplaetze mit hinterlegtem Kalender.
KNOWN_TRADING_VENUES: frozenset[str] = frozenset(TRADING_VENUES)

# H-334 P2-3: ausdruecklich erklaerter Handelsplatz einer Reihe in ihrer
# Quellenangabe, «<Quelle>@<MIC>» (z. B. «nav:CH0012345678@XSWX» fuer den
# Kursimport eines eigenen Fonds). Der Import schreibt ihn mit
# ``source_with_trading_venue``; er ist Teil der gespeicherten Provenienz
# jeder Kurszeile, kein Raten.
TRADING_VENUE_SOURCE_SEPARATOR = "@"
_VENUE_PREFIXES = ("backfill:", "daily:")


def source_with_trading_venue(source: str, venue: str) -> str:
    """Quellenangabe mit erklaertem Handelsplatz fuer Importe (D1-6).
    Unbekannter Platz oder bereits gesetzter Platz: ``ValueError``."""
    text = str(source or "").strip()
    mic = str(venue or "").strip().upper()
    if not text or TRADING_VENUE_SOURCE_SEPARATOR in text:
        raise ValueError(f"Quellenangabe ungültig für einen Handelsplatz: {source!r}")
    if mic not in KNOWN_TRADING_VENUES:
        raise ValueError(f"Handelsplatz ohne hinterlegten Kalender: {venue!r}")
    return f"{text}{TRADING_VENUE_SOURCE_SEPARATOR}{mic}"


def series_trading_venue(source: Optional[str]) -> Optional[str]:
    """Handelsplatz einer Tageskursreihe; ``None`` = nicht belegt.

    * erklaerter Platz «<Quelle>@<MIC>» (nur ein bekannter MIC);
    * sonst die Standard-Proxies ``backfill:<Symbol>`` bzw. ``daily:<Symbol>``
      (gleiches Symbol aus DEFAULT_SYMBOL_MAP; auch mit ``:price_return``).
    Widerspricht ein erklaerter Platz dem hinterlegten des Symbols, ist der
    Platz nicht belegt (``None``)."""
    text = str(source or "").strip()
    declared: Optional[str] = None
    if TRADING_VENUE_SOURCE_SEPARATOR in text:
        text, _sep, mic = text.rpartition(TRADING_VENUE_SOURCE_SEPARATOR)
        if mic not in KNOWN_TRADING_VENUES:
            return None
        declared = mic
    recorded: Optional[str] = None
    for prefix in _VENUE_PREFIXES:
        if text.startswith(prefix):
            symbol = text[len(prefix):]
            if symbol.endswith(PRICE_RETURN_SOURCE_SUFFIX):
                symbol = symbol[: -len(PRICE_RETURN_SOURCE_SUFFIX)]
            recorded = PROXY_TRADING_VENUES.get(symbol)
            break
    if declared and recorded and declared != recorded:
        return None
    return declared or recorded


def symbol_trading_venue(symbol: str) -> str | None:
    """D1-12: Handelsplatz eines Provider-Symbols fuer den Jahres-Backfill.

    Standard-Proxies aus ``PROXY_TRADING_VENUES``, sonst der im Sub-Asset-
    Katalog hinterlegte Platz (nur wenn eindeutig). ``None`` = kein Kalender
    hinterlegt -> kein Jahreswert."""
    text = str(symbol or "").strip()
    if text in PROXY_TRADING_VENUES:
        return PROXY_TRADING_VENUES[text]
    venues = {ps.trading_venue for sub in SUB_ASSET_CATALOG.values()
              for ps in sub.provider_symbols if ps.symbol == text}
    return venues.pop() if len(venues) == 1 else None


# H-306 (CIO-Punkt): neutrale Bezeichnung der Standard-Proxies fuer Kunden-
# texte (keine Produkt- oder Indexmarken, BT-19/D7).
PROXY_NEUTRAL_NAMES: dict[str, str] = {
    "URTH": "Aktien Welt (Industrieländer)",
    "AGG": "Anleihen USA (Gesamtmarkt, Investment Grade)",
    "VNQ": "Immobilienaktien USA (REIT)",
    "GLD": "Gold",
    "BIL": "Geldmarkt USA (Staatspapiere 1–3 Monate)",
}


# H-310a (d): neutrale Bezeichnung der Sub-Asset-Reihen (Schluessel aus
# ``SUB_ASSET_CATALOG``) fuer Kundentexte, ohne Produkt-, Index- oder
# Referenzsatzmarken (BT-19/D7) -- wie ``PROXY_NEUTRAL_NAMES`` der Hauptreihen.
SUB_ASSET_PROXY_NEUTRAL_NAMES: dict[str, str] = {
    "Aktien_CH_Large": "Aktien Schweiz (grosse Unternehmen)",
    "Aktien_CH_SmallMid": "Aktien Schweiz (kleine und mittlere Unternehmen)",
    "Aktien_EU_Large": "Aktien Europa (grosse Unternehmen)",
    "Aktien_US_Large": "Aktien USA (grosse Unternehmen)",
    "Aktien_US_Small": "Aktien USA (kleine Unternehmen)",
    "Aktien_EM": "Aktien Schwellenländer",
    "Aktien_Welt": "Aktien Welt (Industrieländer)",
    "Obligationen_CH_IG": "Anleihen Schweiz (Investment Grade)",
    "Obligationen_Welt_IG_HedgedCHF": "Anleihen Welt (Investment Grade, in CHF abgesichert)",
    "Obligationen_Welt_HY": "Anleihen Welt (Hochzins)",
    "Obligationen_EM": "Anleihen Schwellenländer",
    "Immobilien_CH": "Immobilien Schweiz (Fonds und Gesellschaften)",
    "Immobilien_Welt": "Immobilienaktien Welt (REIT)",
    "Alternative_Gold": "Gold",
    "Alternative_Krypto": "Kryptowährung (Bitcoin)",
    "Alternative_PrivateEquity": "Private Equity (börsenkotiert)",
    "Liquiditaet_CHF": "Geldmarkt Schweiz",
    "Liquiditaet_USD": "Geldmarkt USA (Staatspapiere 1–3 Monate)",
}


def proxy_neutral_name(source: Optional[str], series_key: Optional[str] = None) -> Optional[str]:
    """Neutrale Proxy-Bezeichnung einer Quelle; ``None`` = keine Standard-Proxy-Quelle.

    * Hauptreihe: ``backfill:<Symbol>`` (mit oder ohne Kennzeichen) eines
      Standard-Proxys (``PROXY_NEUTRAL_NAMES``).
    * H-310a (d): Sub-Asset-Reihe ``series_key`` (Schluessel aus
      ``SUB_ASSET_CATALOG``): der Sub-Asset-Backfill schreibt
      ``backfill:<Provider>:<Symbol>`` plus Kennzeichen (``:yield_accrual``,
      ``+div_estimate_<n>bps``, ``:price_return``); die Reihe ist dann der
      Proxy dieser Sub-Anlageklasse, benannt nach ``SUB_ASSET_PROXY_NEUTRAL_NAMES``.
    """
    text = str(source or "").strip()
    if not text.startswith("backfill:"):
        return None
    symbol = text[len("backfill:"):]
    if series_key is not None and series_key in SUB_ASSET_PROXY_NEUTRAL_NAMES:
        provider, sep, rest = symbol.partition(":")
        if sep and provider and rest:
            return SUB_ASSET_PROXY_NEUTRAL_NAMES[series_key]
        return None
    for suffix in (PRICE_RETURN_SOURCE_SUFFIX, YIELD_ACCRUAL_SOURCE_SUFFIX):
        if symbol.endswith(suffix):
            symbol = symbol[: -len(suffix)]
    return PROXY_NEUTRAL_NAMES.get(symbol)


# H-318a F-2: Art der Ersatzreihe fuer den Kundentext (Werte wie
# core.customer_terms.PROXY_KIND_*). Die Standard-Proxies der Hauptreihen
# (``PROXY_NEUTRAL_NAMES``) sind boersengehandelte Indexfonds: Kurse nach
# deren laufenden Fondskosten. Sub-Asset-Reihen mischen Index- und Fondsdaten
# und heissen neutral «Marktreihe».
PROXY_KIND_INDEX_FUND = "index_fund"
PROXY_KIND_MARKET_SERIES = "market_series"


def proxy_series_kind(source: Optional[str], series_key: Optional[str] = None) -> Optional[str]:
    """``"index_fund"`` fuer einen Standard-Proxy der Hauptreihen (Kurse eines
    Indexfonds, auch als Kursrendite), ``"market_series"`` fuer eine andere
    benannte Ersatzreihe, ``None`` ohne Ersatzreihe (erfasst/Seed)."""
    name = proxy_neutral_name(source, series_key=series_key)
    if name is None:
        return None
    symbol = str(source or "").strip()[len("backfill:"):]
    if symbol.endswith(PRICE_RETURN_SOURCE_SUFFIX):
        symbol = symbol[: -len(PRICE_RETURN_SOURCE_SUFFIX)]
    if (series_key is None or series_key not in SUB_ASSET_PROXY_NEUTRAL_NAMES) and symbol in PROXY_NEUTRAL_NAMES:
        return PROXY_KIND_INDEX_FUND
    return PROXY_KIND_MARKET_SERIES


# Start-Seeding des Quellbetriebs (database.SEED_ASSET_CLASS_RETURNS):
# Schweizer Gesamtrendite-Indizes, in CHF kalibriert.
SEED_SOURCE = "seed"
SEED_CURRENCY = "CHF"


def is_yield_series_symbol(symbol: str) -> bool:
    """H-292 BT-18: Symbol einer Zinssatzreihe (kein Kurs), providerunabhaengig."""
    return any(sym == symbol for _provider, sym in yield_series_symbols())


# Codex H-297 / C297-04: drei Buchstaben sind noch keine Waehrung ("ZZZ").
# Belegt ist nur, was der Waehrungskatalog von Ares kennt (ISO-4217-Tabelle
# ``CURRENCY_EXPONENTS``, dieselbe Quelle wie Rundung und FX-Basis): nur in
# diesen Waehrungen kann eine Rendite ueberhaupt umgerechnet werden. Alles
# andere bleibt unbekannt (None) -- Verbraucher sperren fail-closed, der
# Admin-PUT antwortet 422.
KNOWN_RETURN_CURRENCIES: frozenset[str] = frozenset(CURRENCY_EXPONENTS)


def normalize_currency(value: Any) -> Optional[str]:
    text = str(value or "").strip().upper()
    if text in KNOWN_RETURN_CURRENCIES:
        return text
    return None


def normalize_basis(value: Any) -> Optional[str]:
    text = str(value or "").strip().upper()
    return text if text in RETURN_BASIS_VALUES else None


def is_total_return_basis(basis: Any) -> bool:
    """Nur ``TR`` ist eine belegte Gesamtrendite."""
    return normalize_basis(basis) == RETURN_BASIS_TR


def _derive_from_source(source: str, sub_asset_class: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    if source == SEED_SOURCE:
        return (SEED_CURRENCY, RETURN_BASIS_TR)
    if not source.startswith("backfill:"):
        return (None, None)
    rest = source[len("backfill:"):]
    basis: Optional[str] = None
    if rest.endswith(PRICE_RETURN_SOURCE_SUFFIX):
        basis = RETURN_BASIS_PR
        rest = rest[: -len(PRICE_RETURN_SOURCE_SUFFIX)]
    elif rest.endswith(YIELD_ACCRUAL_SOURCE_SUFFIX):
        basis = RETURN_BASIS_MODEL_ACCRUAL
        rest = rest[: -len(YIELD_ACCRUAL_SOURCE_SUFFIX)]
    if sub_asset_class:
        # Sub-Asset-Backfill: backfill:<provider>:<symbol>[+div_estimate_<n>bps]
        sub = SUB_ASSET_CATALOG.get(sub_asset_class)
        if sub is None:
            return (None, basis)
        if basis is None:
            symbol_part, _sep, estimate = rest.partition("+div_estimate_")
            provider, _colon, symbol = symbol_part.partition(":")
            match = next(
                (ps for ps in sub.provider_symbols
                 if ps.provider == provider and ps.symbol == symbol),
                None,
            )
            if match is None:
                return (sub.currency, None)
            if estimate:
                basis = RETURN_BASIS_TR_EST
            elif match.is_total_return:
                basis = RETURN_BASIS_TR
            else:
                basis = RETURN_BASIS_PR
        return (sub.currency, basis)
    # Top-Level-Backfill: backfill:<symbol>. Altbestand kann still auf
    # Kursrendite zurueckgefallen sein (BT-12) -> Basis bleibt unbekannt.
    return (DEFAULT_PROXY_CURRENCY.get(rest), basis)


def resolve_row_provenance(row: Any) -> tuple[Optional[str], Optional[str]]:
    """(return_currency, return_basis) einer Zeile; explizite Spalten gehen vor,
    sonst eindeutige Ableitung aus ``source``; sonst ``None``.

    Ausnahme (Codex H-297 / C297-05): eine Zeile aus einer Zinssatzreihe
    (Quelle ``...:yield_accrual``) ist immer ein Modellertrag. Der Vorgaengerstand
    dieser Revision speicherte dafuer ``return_basis = TR``; diese Spalte
    wird nicht als belegte Gesamtrendite uebernommen."""
    currency = normalize_currency(getattr(row, "return_currency", None))
    basis = normalize_basis(getattr(row, "return_basis", None))
    if str(getattr(row, "source", None) or "").strip().endswith(YIELD_ACCRUAL_SOURCE_SUFFIX):
        basis = RETURN_BASIS_MODEL_ACCRUAL
    if currency is not None and basis is not None:
        return (currency, basis)
    derived_currency, derived_basis = _derive_from_source(
        str(getattr(row, "source", None) or "").strip(),
        getattr(row, "sub_asset_class", None),
    )
    return (currency or derived_currency, basis or derived_basis)


# H-341 P2-D: Quellen des automatischen Jahres-Backfills. Eine solche Zeile
# ohne ``calendar_version`` stammt aus der Zeit vor D1-12 (Jahresende per
# Datumsfaustregel «ab dem 20.12.») und gilt als unbelegt, bis sie mit
# «überschreiben» neu geladen ist (Runbook docs/HANDELSKALENDER_JAHRESPFLEGE.md).
AUTOMATIC_ANNUAL_SOURCE_PREFIX = "backfill:"


def year_end_unproven(source: Optional[str], calendar_version: Optional[str]) -> bool:
    """Automatisch abgerufene Jahreszeile ohne Kalendernachweis?"""
    return (str(source or "").startswith(AUTOMATIC_ANNUAL_SOURCE_PREFIX)
            and not str(calendar_version or "").strip())

