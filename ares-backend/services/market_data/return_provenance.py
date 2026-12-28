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

# H-328 (Koordinator-Entscheid 27.12.2026): Instrumente OHNE Ausschuettung --
# ihre Kursrendite ist nachweislich gleich der Gesamtrendite. Nur diese
# Instrumente duerfen als ``PR`` in Backtest und Benchmark eingehen; jede
# andere Kursrendite (und eine unbekannte oder geschaetzte Basis) sperrt.
# Belegt je (Reihe, Anbieter, Symbol), nicht pauschal je Symbol oder Klasse
# (Pruefer A1177 P2-4): ein Gold-Symbol auf der Aktienreihe zaehlt nicht.
#   GLD        physisch hinterlegter Gold-Trust, schuettet nicht aus
#              (Kosten werden ueber den Goldbestand belastet, nicht ausbezahlt)
#   xauusd     Gold-Kassakurs (kein Ertrag)
#   XAU Curncy Gold-Kassakurs (kein Ertrag)
#   BTC-USD    Kassakurs Kryptowaehrung (kein Ertrag)
#   XBT Curncy Kassakurs Kryptowaehrung (kein Ertrag)
# Anbieter ``None`` = Jahresreihe des Standard-Abrufs (``backfill:<Symbol>``,
# Anbieter dort nicht erfasst). Gueltig ist das Merkmal nur fuer Zeilen, die
# ein Systemabruf geschrieben hat (Quelle ``backfill:``, Tagesreihe mit
# Anbieter); eine Admin-Eingabe traegt die feste Quelle ``manual:<Konto>``
# und passt nie (routers/system.py).
# Nicht aufgenommen: Futures (z. B. GC=F: Rollrendite und
# Sicherheitenverzinsung sind nicht im Kurs, P2-8), ausschuettende Fonds und
# Kursindizes. Ein thesaurierender Fonds wird als ``TR`` erfasst (belegte
# Thesaurierung), nicht hier.
PRICE_EQUALS_TOTAL_RETURN_INSTRUMENTS: frozenset[tuple[str, Optional[str], str]] = frozenset({
    ("alternatives", None, "GLD"),
    # Tagesreihe Alternative: GLD ueber die Anbieter der Abruf-Kaskade
    # (dasselbe boersenkotierte Instrument; Kurs ohne Bereinigung = Gesamtrendite).
    ("alternatives", "yfinance", "GLD"),
    ("alternatives", "stooq", "GLD"),
    ("alternatives", "twelvedata", "GLD"),
    ("alternatives", "alphavantage", "GLD"),
    ("Alternative_Gold", "yfinance", "GLD"),
    ("Alternative_Gold", "stooq", "xauusd"),
    ("Alternative_Gold", "bloomberg", "XAU Curncy"),
    ("Alternative_Krypto", "yfinance", "BTC-USD"),
    ("Alternative_Krypto", "bloomberg", "XBT Curncy"),
})
# Symbole der Liste (Lesehilfe, z. B. Inventar); massgeblich ist die Liste.
PRICE_EQUALS_TOTAL_RETURN_SYMBOLS: frozenset[str] = frozenset(
    symbol for _series, _provider, symbol in PRICE_EQUALS_TOTAL_RETURN_INSTRUMENTS
)
# Feste Quelle einer Admin-Eingabe (Jahresrendite): ``manual:<Konto>``.
MANUAL_SOURCE_PREFIX = "manual:"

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


def _backfill_parts(source: Optional[str]) -> Optional[tuple[Optional[str], Optional[str]]]:
    text = str(source or "").strip()
    if not text.startswith("backfill:"):
        return None
    rest = text[len("backfill:"):]
    for suffix in (PRICE_RETURN_SOURCE_SUFFIX, YIELD_ACCRUAL_SOURCE_SUFFIX):
        if rest.endswith(suffix):
            rest = rest[: -len(suffix)]
    rest = rest.partition("+div_estimate_")[0]
    provider, sep, symbol = rest.partition(":")
    return (provider, symbol or None) if sep else (None, provider or None)


def source_symbol(source: Optional[str]) -> Optional[str]:
    """Symbol einer Backfill-Quelle: ``backfill:<Symbol>[:price_return]``
    (Hauptreihe) bzw. ``backfill:<Provider>:<Symbol>[+div_estimate_<n>bps]
    [:Kennzeichen]`` (Sub-Asset); sonst ``None``."""
    parts = _backfill_parts(source)
    return parts[1] if parts else None


# Quelle des Tagesabrufs (services.market_data_daily_refresh): ``daily:<Symbol>``.
DAILY_SOURCE_PREFIX = "daily:"


def series_source_symbol(source: Optional[str]) -> Optional[str]:
    """H-343 (C-H343-04): Symbol, das eine Systemquelle einer Kurszeile
    vorgibt (``backfill:...`` wie ``source_symbol``, Tagesabruf
    ``daily:<Symbol>``); andere Quellen geben keines vor -> ``None``."""
    text = str(source or "").strip()
    if text.startswith(DAILY_SOURCE_PREFIX):
        return text[len(DAILY_SOURCE_PREFIX):] or None
    return source_symbol(text)


def source_symbol_conflict(source: Optional[str], symbol: Optional[str]) -> bool:
    """H-343 (C-H343-04): ``True``, wenn eine Zeile mit Systemquelle ein
    anderes (oder kein) Symbol traegt, als die Quelle vorgibt. Je Zeile
    geprueft, beim Schreiben (Ablehnung) und beim Lesen (Befund)."""
    expected = series_source_symbol(source)
    return expected is not None and symbol != expected


# H-328: Ursachen, warum eine Reihe nicht als Gesamtrendite gilt.
NON_TR_PRICE_RETURN = "price_return"
NON_TR_ESTIMATED = "estimated"
NON_TR_UNKNOWN = "unknown"


def source_instrument(source: Optional[str]) -> Optional[tuple[Optional[str], str]]:
    """``(Anbieter, Symbol)`` einer Systemquelle ``backfill:<Symbol>``
    (Hauptreihe, Anbieter ``None``) bzw. ``backfill:<Anbieter>:<Symbol>``
    (Sub-Asset); jede andere Quelle (z. B. ``manual:``) -> ``None``."""
    parts = _backfill_parts(source)
    if not parts or not parts[1]:
        return None
    return (parts[0], parts[1])


def price_equals_total_return(series: Optional[str], provider: Optional[str], symbol: Optional[str]) -> bool:
    """H-328 P2-4: (Reihe, Anbieter, Symbol) steht auf der Positivliste."""
    return (str(series or ""), provider, str(symbol or "")) in PRICE_EQUALS_TOTAL_RETURN_INSTRUMENTS


def total_return_gap(basis: Any, series: Optional[str] = None, *, source: Optional[str] = None,
                     provider: Optional[str] = None, symbol: Optional[str] = None) -> Optional[str]:
    """``None``, wenn die Zeile als Gesamtrendite rechnen darf: ``TR``, ein
    modellierter Geldmarktertrag (``MODEL_ACCRUAL``, Zinssatz wieder angelegt)
    oder ``PR`` eines Instruments ohne Ausschuettung auf seiner Reihe
    (``PRICE_EQUALS_TOTAL_RETURN_INSTRUMENTS``; Jahreszeile: Instrument aus
    der Systemquelle ``source``, Tageszeile: ``provider``/``symbol``). Sonst
    die Ursache: ``price_return``, ``estimated`` (``TR_EST``) oder
    ``unknown`` (Basis nicht belegt, Altbestand -- gleich behandelt wie PR)."""
    norm = normalize_basis(basis)
    if norm in (RETURN_BASIS_TR, RETURN_BASIS_MODEL_ACCRUAL):
        return None
    if norm == RETURN_BASIS_PR:
        if source is not None:
            instrument = source_instrument(source)
            ok = instrument is not None and price_equals_total_return(series, *instrument)
        else:
            ok = provider is not None and price_equals_total_return(series, provider, symbol)
        return None if ok else NON_TR_PRICE_RETURN
    if norm == RETURN_BASIS_TR_EST:
        return NON_TR_ESTIMATED
    return NON_TR_UNKNOWN
