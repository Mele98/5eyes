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

from dataclasses import dataclass
from datetime import date as Date
from typing import Any, Optional
from urllib.parse import quote, unquote

from core.presentation_rounding import CURRENCY_EXPONENTS
from core.customer_terms import SUB_ASSET_CLASS_LABELS
from services.market_data.symbol_catalog import (
    KIND_ETF, KIND_FUTURE, KIND_INDEX, KIND_RATE, KIND_SPOT, PROVIDER_REFERENCE, SUB_ASSET_CATALOG,
    ProviderSymbol,
    yield_series_symbols,
)
# H-334: Handelskalender; ``calendar_maintenance_status`` ist ueber
# annual_returns_backfill (Re-Export) fuer die Administration erreichbar.
from services.market_data.aggregator import (  # noqa: F401 - Re-Export Jahres-/Sub-Backfill (A1209-01)
    identity_error,
    identity_refusal,
    symbol_identity,
)
from services.trading_calendar import VENUES as TRADING_VENUES
from services.trading_calendar import VALUATION_CALENDAR_PREFIX, is_known_calendar
from services.trading_calendar import calendar_maintenance_status  # noqa: F401
from services.trading_calendar import TRADING_CALENDAR_VERSION, is_trading_day, last_trading_day, venue_label  # noqa: F401 - Jahres-Backfill (D1-12), Tagesmodus (H-341 P1-1)
from services.trading_calendar import year_end_unproven_closure  # noqa: F401 - H-349 «Beleg offen»
from services.trading_calendar import zurich_day  # noqa: F401 - H-398 Zuercher Tag (Tagesabruf)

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

# H-334 P2-3 / H-341 / H-345: ausdruecklich erklaerter Kalender einer Reihe in
# ihrer Quellenangabe, «<Quelle>@<Kalender>»: ein Handelsplatz (MIC, z. B.
# «nav:CH0012345678@XSWX») oder ein Bewertungskalender eines eigenen Fonds
# («nav:CH0012345678@NAV-CAL:XSWX+DEC31;fundstelle=…;ab=2019-01-01», siehe
# services.trading_calendar). Ein Bewertungskalender braucht die Fundstelle
# (Fondsvertrag/Prospekt) und das Gueltig-ab-Datum (H-345 N6): Fondsvertraege
# aendern ihn. Der Import schreibt die Angabe mit ``source_with_trading_venue``,
# gelesen wird sie mit ``series_calendar`` -- demselben Aufloeser.
TRADING_VENUE_SOURCE_SEPARATOR = "@"
_CALENDAR_FIELD_SEPARATOR = ";"
_FIELD_REFERENCE = "fundstelle"
_FIELD_VALID_FROM = "ab"
# Automatisch abgerufene Reihen: ihr Kalender kommt nur aus dem Katalog
# (H-345 N4). Eine erklaerte Angabe muss ihm entsprechen; ohne Katalogeintrag
# ist sie nicht belegt.
_VENUE_PREFIXES = ("backfill:", "daily:")


@dataclass(frozen=True)
class SeriesCalendar:
    """Belegter Kalender einer Reihe. ``reference``/``valid_from`` nur beim
    Bewertungskalender eines eigenen Fonds (Fundstelle, gueltig ab)."""
    calendar: str
    reference: Optional[str] = None
    valid_from: Optional[Date] = None


def _calendar_declaration(calendar: str, reference: Optional[str], valid_from: Optional[Date]) -> str:
    if not calendar.startswith(VALUATION_CALENDAR_PREFIX):
        if reference is not None or valid_from is not None:
            raise ValueError("Fundstelle und Gültig-ab gehören nur zu einem Bewertungskalender.")
        return calendar
    ref = str(reference or "").strip()
    if not ref:
        raise ValueError("Bewertungskalender ohne Fundstelle (Fondsvertrag oder Prospekt).")
    if not isinstance(valid_from, Date):
        raise ValueError("Bewertungskalender ohne Gültig-ab-Datum.")
    return (f"{calendar}{_CALENDAR_FIELD_SEPARATOR}{_FIELD_REFERENCE}={quote(ref, safe='')}"
            f"{_CALENDAR_FIELD_SEPARATOR}{_FIELD_VALID_FROM}={valid_from.isoformat()}")


def source_with_trading_venue(source: str, venue: str, *, reference: Optional[str] = None,
                              valid_from: Optional[Date] = None) -> str:
    """Quellenangabe mit erklaertem Kalender fuer Importe (D1-6).

    Leere Quelle, bereits gesetzter Kalender, unbekannter Kalender, ein
    Bewertungskalender ohne Fundstelle oder Gueltig-ab, oder eine Angabe, die
    der Leser nicht genau so belegt (z. B. Widerspruch zum Katalog einer
    automatisch abgerufenen Reihe): ``ValueError`` -- nie eine Angabe
    schreiben, die beim Lesen nicht gilt (H-345 N4)."""
    text = str(source or "").strip()
    calendar = str(venue or "").strip()
    if calendar.upper() in KNOWN_TRADING_VENUES:
        calendar = calendar.upper()
    if not text or TRADING_VENUE_SOURCE_SEPARATOR in text:
        raise ValueError(f"Quellenangabe ungültig für einen Handelskalender: {source!r}")
    if not is_known_calendar(calendar):
        raise ValueError(f"Kalender nicht hinterlegt: {venue!r}")
    result = f"{text}{TRADING_VENUE_SOURCE_SEPARATOR}{_calendar_declaration(calendar, reference, valid_from)}"
    if series_calendar(result) != SeriesCalendar(calendar, reference and str(reference).strip(), valid_from):
        raise ValueError(
            f"Kalender {calendar!r} widerspricht der hinterlegten Angabe der Reihe {text!r}.")
    return result


def _symbol_of_source(text: str) -> Optional[str]:
    """Symbol einer Backfill-/Tageskurs-Quelle (``backfill:<Symbol>``,
    ``daily:<Symbol>``, auch mit ``:price_return``); sonst ``None``."""
    for prefix in _VENUE_PREFIXES:
        if text.startswith(prefix):
            symbol = text[len(prefix):]
            if symbol.endswith(PRICE_RETURN_SOURCE_SUFFIX):
                symbol = symbol[: -len(PRICE_RETURN_SOURCE_SUFFIX)]
            return symbol
    return None


def _parse_declaration(declaration: str) -> Optional[SeriesCalendar]:
    calendar, *fields = declaration.split(_CALENDAR_FIELD_SEPARATOR)
    if not is_known_calendar(calendar):
        return None
    if not calendar.startswith(VALUATION_CALENDAR_PREFIX):
        return None if fields else SeriesCalendar(calendar)
    values: dict[str, str] = {}
    for field in fields:
        key, sep, value = field.partition("=")
        if not sep or key in values or key not in (_FIELD_REFERENCE, _FIELD_VALID_FROM):
            return None
        values[key] = value
    reference = unquote(values.get(_FIELD_REFERENCE, "")).strip()
    try:
        valid_from = Date.fromisoformat(values.get(_FIELD_VALID_FROM, ""))
    except ValueError:
        return None
    if not reference or len(fields) != 2:
        return None
    return SeriesCalendar(calendar, reference, valid_from)


def series_calendar(source: Optional[str]) -> Optional[SeriesCalendar]:
    """H-341 / H-345: der eine Aufloeser fuer den Kalender einer Reihe (Schreiben
    und Lesen); ``None`` = nicht belegt.

    * automatisch abgerufene Reihe (``backfill:``/``daily:``): der im Katalog
      hinterlegte Platz des Symbols; eine erklaerte Angabe muss ihm genau
      entsprechen, ohne Katalogeintrag oder bei Widerspruch -> ``None``;
    * sonst nur ein erklaerter Kalender «<Quelle>@<Kalender>» (genau ein «@»,
      nicht leere Quelle; Bewertungskalender mit Fundstelle und Gueltig-ab)."""
    text = str(source or "").strip()
    base, sep, declaration = text.partition(TRADING_VENUE_SOURCE_SEPARATOR)
    if sep and not base:
        return None
    symbol = _symbol_of_source(base)
    if symbol is not None:
        recorded = symbol_trading_venue(symbol)
        if recorded is None or (sep and declaration != recorded):
            return None
        return SeriesCalendar(recorded)
    return _parse_declaration(declaration) if sep else None


def series_trading_venue(source: Optional[str]) -> Optional[str]:
    """Kalender einer Reihe laut ``series_calendar``; ``None`` = nicht belegt."""
    resolved = series_calendar(source)
    return resolved.calendar if resolved else None


def symbol_trading_venue(symbol: Optional[str]) -> Optional[str]:
    """D1-12 / H-341 P2-A: hinterlegter Handelsplatz eines Provider-Symbols
    (Jahres-Backfill und, ueber ``series_trading_venue``, Tagesmodus).

    Standard-Proxies aus ``PROXY_TRADING_VENUES``, sonst der im Sub-Asset-
    Katalog hinterlegte Platz (nur wenn eindeutig). ``None`` = kein Kalender
    hinterlegt -> kein Jahreswert."""
    text = str(symbol or "").strip()
    if text in PROXY_TRADING_VENUES:
        return PROXY_TRADING_VENUES[text]
    venues = {ps.trading_venue for sub in SUB_ASSET_CATALOG.values()
              for ps in sub.provider_symbols if ps.symbol == text}
    return venues.pop() if len(venues) == 1 else None


def catalog_series_terms(symbol: Optional[str], provider: Optional[str] = None) -> Optional[tuple]:
    """Codex C-H351-05: ``(Waehrung, Basis)`` eines Kurssymbols laut Sub-Asset-
    Katalog (Zinssaetze ausgenommen): Anbieter und Symbol, sonst das Symbol,
    wenn alle Katalogzeilen dasselbe sagen. ``Basis`` ``TR`` oder ``PR``
    (Kursindex ohne Ausschuettungen). ``None`` = nicht oder widerspruechlich belegt."""
    text = str(symbol or "").strip()
    rows = [ps for sub in SUB_ASSET_CATALOG.values() for ps in sub.provider_symbols
            if ps.symbol == text and not ps.is_yield] if text else []
    pick = [ps for ps in rows if provider and ps.provider == provider] or rows
    found = {(ps.currency, RETURN_BASIS_TR if ps.is_total_return else RETURN_BASIS_PR) for ps in pick}
    return next(iter(found)) if len(found) == 1 else None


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
# D1-8: eine Quelle (core.customer_terms.SUB_ASSET_CLASS_LABELS).
SUB_ASSET_PROXY_NEUTRAL_NAMES: dict[str, str] = dict(SUB_ASSET_CLASS_LABELS)
assert set(SUB_ASSET_PROXY_NEUTRAL_NAMES) == set(SUB_ASSET_CATALOG)


# H-349 P2-1: Instrumentart der Standard-Proxies der Hauptreihen (wie
# ``ProviderSymbol.instrument_kind`` im Katalog; alle fuenf sind ETF).
PROXY_INSTRUMENT_KINDS: dict[str, str] = {
    "URTH": KIND_ETF,
    "AGG": KIND_ETF,
    "VNQ": KIND_ETF,
    "GLD": KIND_ETF,
    "BIL": KIND_ETF,
}
assert set(PROXY_INSTRUMENT_KINDS) == set(PROXY_NEUTRAL_NAMES)


_TOP_LEVEL_SERIES_LABELS = {"Liquiditaet": "Liquidität"}


def series_label(key: Optional[str]) -> str:
    """H-345 N7: Kundenbezeichnung einer Renditereihe (Sub-Asset-Schluessel ueber
    die neutralen Namen, Hauptreihe mit Umlaut), nie der rohe Schluessel."""
    text = str(key or "")
    return SUB_ASSET_PROXY_NEUTRAL_NAMES.get(text) or _TOP_LEVEL_SERIES_LABELS.get(text, text)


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


# H-318a F-2 / H-349 P2-1: Art der Ersatzreihe fuer Kundentext und
# Kostenbasis (Werte wie core.customer_terms.PROXY_KIND_*), je Reihe aus der
# Instrumentart der Katalogzeile bzw. ``PROXY_INSTRUMENT_KINDS`` -- nie aus
# «hat einen Proxy-Namen». ``index_fund`` = ETF (Kurse nach Fondskosten).
PROXY_KIND_INDEX_FUND = "index_fund"
PROXY_KIND_INDEX_TOTAL_RETURN = "index_total_return"
# d1chf2 (H-354 P3-4): Index, aber nur als publizierte, auf 0.1 % gerundete
# Jahreswerte belegt (Referenzpaket) -- die Art sagt das in jedem Kanal.
PROXY_KIND_INDEX_PUBLISHED_ANNUAL = "index_published_annual"
PROXY_KIND_INDEX_PRICE_RETURN = "index_price_return"
PROXY_KIND_FUTURE = "future"
PROXY_KIND_SPOT = "spot"
PROXY_KIND_RATE = "rate"
# Altbestand gespeicherter Ergebnisse (vor H-349): Sub-Asset-Reihe ohne Art.
PROXY_KIND_MARKET_SERIES = "market_series"
_KIND_BY_INSTRUMENT = {KIND_ETF: PROXY_KIND_INDEX_FUND, KIND_FUTURE: PROXY_KIND_FUTURE,
                       KIND_SPOT: PROXY_KIND_SPOT, KIND_RATE: PROXY_KIND_RATE}


def instrument_proxy_kind(ps: ProviderSymbol) -> str:
    """Art der Ersatzreihe einer Katalogzeile (Index nach Gesamt- bzw. Kursrendite)."""
    if ps.instrument_kind == KIND_INDEX and ps.provider == PROVIDER_REFERENCE:
        return PROXY_KIND_INDEX_PUBLISHED_ANNUAL
    if ps.instrument_kind == KIND_INDEX:
        return PROXY_KIND_INDEX_TOTAL_RETURN if ps.is_total_return else PROXY_KIND_INDEX_PRICE_RETURN
    return _KIND_BY_INSTRUMENT[ps.instrument_kind]


def _catalog_row(series_key: str, provider: str, symbol: str) -> Optional[ProviderSymbol]:
    sub = SUB_ASSET_CATALOG.get(series_key)
    rows = [ps for ps in (sub.provider_symbols if sub else ()) if (ps.provider, ps.symbol) == (provider, symbol)]
    return rows[0] if len(rows) == 1 else None


def proxy_series_kind(source: Optional[str], series_key: Optional[str] = None) -> Optional[str]:
    """Art der benannten Ersatzreihe (``PROXY_KIND_*``); ``None`` ohne
    Ersatzreihe (erfasst/Seed) oder wenn die Zeile im Katalog fehlt (nicht
    belegt, keine Annahme)."""
    name = proxy_neutral_name(source, series_key=series_key)
    if name is None:
        return None
    symbol = str(source or "").strip()[len("backfill:"):]
    if series_key is None or series_key not in SUB_ASSET_PROXY_NEUTRAL_NAMES:
        if symbol.endswith(YIELD_ACCRUAL_SOURCE_SUFFIX):
            return PROXY_KIND_RATE  # modellierter Zinsertrag, kein Fondskurs
        if symbol.endswith(PRICE_RETURN_SOURCE_SUFFIX):
            symbol = symbol[: -len(PRICE_RETURN_SOURCE_SUFFIX)]
        return _KIND_BY_INSTRUMENT[PROXY_INSTRUMENT_KINDS[symbol]]
    provider, _sep, rest = symbol.partition(":")
    row = _catalog_row(series_key, provider, rest.split(":", 1)[0].split("+", 1)[0])
    return instrument_proxy_kind(row) if row is not None else None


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


def row_series_symbol(source: Optional[str], symbol: Optional[str], *, legacy: bool) -> Optional[str]:
    """H-394 A1209c-04: Symbol einer Kurszeile fuer Backtest und Benchmark.

    Eine Zeile mit Symbol traegt ihr gespeichertes Symbol (geprueft wird es je
    Zeile gegen die Quelle, ``backtest_data._symbol_mismatch``). Eine ALTZEILE
    (``legacy``: ohne Anbieter oder Basis, vor H-328) ohne Symbol gilt nur,
    wenn ihr Stammsatz -- die Systemquelle der Reihe (``backfill:<Symbol>``,
    ``daily:<Symbol>``) -- das Symbol eindeutig vorgibt; genau das traegt der
    einmalige Nachtrag (Alembic ``c7e2a9f4d1b6``) in die Zeile ein. Sonst
    ``None`` = «Herkunft unbelegt»: die Reihe wird mit Grund gesperrt, nie
    still verwendet. Eine belegte Zeile (mit Anbieter und Basis) ohne Symbol
    bleibt ein Befund (H-343) -- ihr Schreiber haette das Symbol setzen muessen."""
    if symbol is not None or not legacy:
        return symbol
    return series_source_symbol(source)


def source_symbol_conflict(source: Optional[str], symbol: Optional[str]) -> bool:
    """H-343 (C-H343-04): ``True``, wenn eine Zeile mit Systemquelle ein
    anderes (oder kein) Symbol traegt, als die Quelle vorgibt. Je Zeile
    geprueft, beim Lesen (Befund) und bei der Planung einer Reihe; dieselbe
    Regel wie die Schreibseite (``symbol_identity``, A1209b-01)."""
    expected = series_source_symbol(source)
    return expected is not None and not symbol_identity(expected, symbol)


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
# H-341 P2-D: Quellen des automatischen Jahres-Backfills. Eine solche Zeile
# ohne ``calendar_version`` stammt aus der Zeit vor D1-12 (Jahresende per
# Datumsfaustregel «ab dem 20.12.») und gilt als unbelegt, bis sie mit
# «überschreiben» neu geladen ist (Runbook docs/HANDELSKALENDER_JAHRESPFLEGE.md).
AUTOMATIC_ANNUAL_SOURCE_PREFIX = "backfill:"


def year_end_unproven(source: Optional[str], calendar_version: Optional[str]) -> bool:
    """Automatisch abgerufene Jahreszeile ohne Kalendernachweis?"""
    return (str(source or "").startswith(AUTOMATIC_ANNUAL_SOURCE_PREFIX)
            and not str(calendar_version or "").strip())

