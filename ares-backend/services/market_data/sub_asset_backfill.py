"""Sub-Asset-Annual-Returns-Backfill (Phase 2 von SMI-1988 + Sub-Anlageklassen).

Erweitert annual_returns_backfill.py auf Sub-Anlageklassen via symbol_catalog.
Pro Sub-Asset:
  1. Provider-Cascade aus catalog.cascade() (fruehester data_starts zuerst)
  2. Pro Jahr: erster Provider mit data_starts <= year wird versucht
  3. Bei Misserfolg naechster Provider in der Liste
  4. Total-Return-Approximation: wenn das gewinnende Symbol Price-Only ist
     UND year < tr_start_year, wird pre_tr_dividend_yield_bps addiert
     (z.B. SMI 1988-1998 + 250bps fuer CH-Dividendenrendite)

Sanity-Verification:
- annual_return_bps muss in [-9000, +20000] liegen (= -90% bis +200%)
- Provider liefert chronologisch sortierte Bars
- Year-Spruenge > 1 Jahr fuehren zu Skip + Error-Entry

Persistenz:
- asset_class_annual_returns mit sub_asset_class != NULL
- source-Format: 'backfill:<provider>:<symbol>' bzw.
  'backfill:<provider>:<symbol>+div_estimate_<bps>bps' bei TR-Approximation
  bzw. 'backfill:<provider>:<symbol>:price_return' bei reiner Kursrendite
- H-292 BT-12: return_currency = Waehrung des Sub-Assets (Katalog),
  return_basis = TR (Gesamtrendite-Symbol) | TR_EST (Kursrendite +
  Dividendenschaetzung) | PR (Kursrendite ohne Dividenden) |
  MODEL_ACCRUAL (Zinssatzreihe, modellierte Wiederanlage nach belegter
  Quotierung; C297-05)
"""
from __future__ import annotations

from datetime import date as Date, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Iterable, Mapping, Optional
from uuid import uuid4

from sqlalchemy.orm import Session

from models.snapshots import AssetClassAnnualReturn
from services.market_data.annual_returns_backfill import (
    _bar_price,
    _compute_annual_return_bps,
    incomplete_year_error,
    KNOWN_RETURN_CURRENCIES,  # noqa: F401  (Einstieg fuer routers.system)
    MANUAL_SOURCE_PREFIX,  # noqa: F401  (int4c I-2: erfasste Jahresrenditen, #1177)
    RETURN_BASIS_VALUES,  # noqa: F401
    calendar_maintenance_status,  # noqa: F401
    normalize_basis,  # noqa: F401
    normalize_currency,  # noqa: F401
    series_label,  # noqa: F401
    year_end_unproven,  # noqa: F401
    RETIRING_CODES,
    RETURN_TRADING_CALENDAR_MISSING,
    is_completed_year,
    retire_unproven_row,
    year_end_error_for,
    year_end_points,
)
import services.market_data.annual_returns_backfill as annual_returns_backfill
from services.market_data.exceptions import MarketDataError
from services.market_data.macro.providers.snb import SNBMacroProvider
from services.market_data.return_provenance import identity_error, identity_refusal  # A1209-01
from services.market_data.return_provenance import (
    PRICE_RETURN_SOURCE_SUFFIX,
    TRADING_CALENDAR_VERSION,
    RETURN_BASIS_MODEL_ACCRUAL,
    RETURN_BASIS_PR,
    RETURN_BASIS_TR,
    RETURN_BASIS_TR_EST,
    YIELD_ACCRUAL_SOURCE_SUFFIX,
    last_trading_day,
)
from services.market_data.symbol_catalog import (
    PROVIDER_REFERENCE,
    PROVIDER_SNB,
    REFERENCE_ANNUAL_RETURNS,
    REFERENCE_PACKAGE_ERROR,
    REFERENCE_PACKAGE_VERSION,
    REFERENCE_SOURCE_KIND,
    RETURN_SERIES_CURRENCY_MISMATCH,
    SUB_ASSET_CATALOG,
    YIELD_QUOTE_DISCOUNT_ACT360,
    YIELD_QUOTE_MONEY_MARKET_ACT360,
    ProviderSymbol,
    SubAssetClass,
    get_sub_asset,
    reference_annual_return_bps,
    series_currency_label,
    series_matches_sub_asset,
)

if TYPE_CHECKING:  # nur Typannotationen
    from services.market_data.aggregator import MarketDataAggregator
    from services.market_data.base import MarketDataProvider


def _provider_by_name(
    aggregator: MarketDataAggregator,
    provider_name: str,
) -> Optional[MarketDataProvider]:
    """Direkter Provider-Zugriff per Name.

    Der Aggregator macht eigene Symbol-Cascade ueber ALLE Provider mit dem
    gleichen Symbol — fuer Sub-Asset-Backfill brauchen wir aber das
    konkrete Provider-Symbol-Paar (^smi geht nur an Stooq, nicht an
    yfinance). Daher umgehen wir den Aggregator-Loop hier bewusst und
    holen den genannten Provider direkt.
    """
    for p in aggregator.providers:
        if p.name == provider_name:
            return p
    return None


# Plausibilitaets-Range fuer Annual-Returns: -90% bis +200%.
# Werte ausserhalb sind mit hoher Wahrscheinlichkeit Daten-Bugs.
SANITY_MIN_RETURN_BPS = -9000
SANITY_MAX_RETURN_BPS = 20000


def _provider_available_for_year(
    cascade: tuple[ProviderSymbol, ...],
    year: int,
    active_providers: frozenset[str],
) -> Optional[ProviderSymbol]:
    """Liefert das beste aktive Provider-Symbol mit data_starts <= year.

    Prioritaet:
      1. Total-Return-Symbol mit data_starts <= year (kein Dividenden-
         Schaetzfehler).
      2. Price-Only-Symbol mit data_starts <= year (TR-Approximation via
         pre_tr_dividend_yield_bps kommt dann zum Tragen).

    Innerhalb jeder Tier-Stufe gewinnt der fruehere Daten-Start. Dadurch
    wird z.B. fuer SMI Year 2000 das Bloomberg-SMIC-Index (TR, 1999)
    bevorzugt vor dem SMI-Price-Index (1988, Price-Only) — und fuer
    1990 wird Stooq-SMI (Price-Only, 1988) verwendet mit
    Dividenden-Approximation.

    H-341 P1-2: Der Handelskalender ist Voraussetzung, keine Rangfolge. Hat
    die gewaehlte Reihe keinen belegten Kalender, wird fuer sie nichts
    geschrieben (typisierter Grund), nie still auf eine andere Reihe
    gewechselt. Reihen in anderer Waehrung oder Absicherung als die
    Sub-Anlageklasse stehen gar nicht in ``cascade``
    (``series_matches_sub_asset``).

    None wenn weder TR- noch Price-Symbol fuer year verfuegbar.
    """
    # d1chf3 (H-354 B-9): veroeffentlichte Jahreswerte des Referenzpakets gehen
    # vor, wo das Paket das Jahr belegt -- auch bei lizenzierten Anbietern. So
    # rechnen Backtest und Stress (der die Paketwerte liest) aus derselben Quelle.
    for ps in cascade:
        if (ps.provider == PROVIDER_REFERENCE and ps.provider in active_providers
                and reference_annual_return_bps(ps, year) is not None):
            return ps
    # Tier 1: TR-Symbole, Tier 2: Price-Only-Symbole
    for total_return in (True, False):
        for ps in cascade:
            if ps.provider not in active_providers or ps.data_starts is None:
                continue
            if ps.is_total_return != total_return:
                continue
            if ps.data_starts <= year:
                return ps
    return None


def _provable_by_catalog(cascade: Iterable[ProviderSymbol], year: int,
                         exclude: Iterable[ProviderSymbol] = ()) -> bool:
    """H-349 P3-3: Kann irgendeine Katalogzeile der Klasse (in Waehrung und
    Absicherung passend, GLEICH WELCHER Anbieter, auch nicht konfigurierte)
    die Jahresrendite ``year`` belegen -- Kurse ab dem Vorjahr und ein
    belegter letzter Handelstag fuer Vorjahr und Jahr? ``exclude``: Zeilen,
    deren echter Abruf das Jahr schon widerlegt hat. Eine belegbare Altzeile
    wird nie in die Quarantaene verschoben."""
    skip = set(exclude)
    return any(
        ps not in skip and ps.data_starts is not None and ps.data_starts <= year - 1
        and last_trading_day(ps.trading_venue, year - 1) is not None
        and last_trading_day(ps.trading_venue, year) is not None
        for ps in cascade
    )


def _upsert_sub_asset_return(
    db: Session,
    *,
    year: int,
    asset_class: str,
    sub_asset_class: str,
    return_bps: int,
    source: str,
    overwrite: bool,
    return_currency: str | None = None,
    return_basis: str | None = None,
    trading_venue: str | None = None,
    calendar_version: str | None = None,
) -> tuple[bool, str]:
    """Schreibt Sub-Asset-Annual-Return-Row.

    UniqueKey logisch: (year, asset_class, sub_asset_class). Top-Level-
    Rows (sub_asset_class NULL) bleiben unberuehrt.

    Returns (was_written, action) mit action ∈ {'created','updated','skipped_exists'}.
    """
    now = datetime.utcnow().isoformat()
    existing = (
        db.query(AssetClassAnnualReturn)
        .filter_by(
            year=year,
            asset_class=asset_class,
            sub_asset_class=sub_asset_class,
        )
        .first()
    )
    if existing:
        if not overwrite:
            return (False, "skipped_exists")
        existing.return_bps = return_bps
        existing.source = source
        existing.return_currency = return_currency
        existing.return_basis = return_basis
        existing.trading_venue = trading_venue
        existing.calendar_version = calendar_version
        existing.updated_at = now
        return (True, "updated")
    db.add(AssetClassAnnualReturn(
        id=str(uuid4()),
        year=year,
        asset_class=asset_class,
        return_bps=return_bps,
        source=source,
        return_currency=return_currency,
        return_basis=return_basis,
        trading_venue=trading_venue,
        calendar_version=calendar_version,
        created_at=now,
        updated_at=now,
        sub_asset_class=sub_asset_class,
    ))
    return (True, "created")


# H-345 N1: kein Katalogeintrag deckt das Jahr (typisiert).
RETURN_NO_SERIES_FOR_YEAR = "RETURN_NO_SERIES_FOR_YEAR"


# H-292 BT-18: Zinssatzreihen (symbol_catalog.ProviderSymbol.is_yield).
# YIELD_ACCRUAL_SOURCE_SUFFIX lebt in return_provenance (Ableitung der Basis).
YIELD_SERIES_NOT_CONVERTIBLE = "YIELD_SERIES_NOT_CONVERTIBLE"
# Codex H-297 / C297-05: Quotierung der Reihe nicht belegt -> nicht rechnen.
YIELD_QUOTE_UNDOCUMENTED = "YIELD_QUOTE_UNDOCUMENTED"
# Groesste Luecke zwischen zwei Zinsbeobachtungen (Kalendertage; deckt
# Wochenenden und Feiertagsbruecken ab, nicht Monats- oder Jahreswerte).
YIELD_MAX_GAP_DAYS = 10
# Plausibler Zinssatz in Prozent p.a. (negativ fuer CHF-Geldmarkt moeglich).
YIELD_MIN_PCT = Decimal("-5")
YIELD_MAX_PCT = Decimal("30")


def _holding_growth(rate_pct: Decimal, days: int, quote: str) -> Decimal:
    """Wachstumsfaktor einer Anlage ueber ``days`` Tage zum Satz ``rate_pct``
    (Prozent p.a.) nach der Quotierung der Reihe (Codex H-297 / C297-05):

    * Geldmarktsatz ACT/360: 1 + r*t
    * Diskontsatz ACT/360:  Preis 1 - d*t, Ertrag bis Faelligkeit
      1/(1 - d*t) - 1 (nicht d*t)

    mit t = days/360. Unbekannte Quotierung -> ValueError (kein Rechenfall).
    """
    t = Decimal(days) / Decimal("360")
    r = Decimal(rate_pct) / Decimal("100")
    if quote == YIELD_QUOTE_MONEY_MARKET_ACT360:
        return Decimal("1") + r * t
    if quote == YIELD_QUOTE_DISCOUNT_ACT360:
        price = Decimal("1") - r * t
        if price <= 0:
            raise ValueError(f"Diskontsatz {rate_pct} % ueber {days} Tage ergibt keinen positiven Preis")
        return Decimal("1") / price
    raise ValueError(f"Quotierung {quote!r} nicht belegt")


def _yield_accrual_return_bps(
    bars: list, start: Date, end: Date, quote: Optional[str],
) -> tuple[Optional[int], Optional[str]]:
    """MODELL-Periodenertrag einer Zinssatzreihe (Prozent p.a.) zwischen den
    beiden Jahresendbeobachtungen: Wiederanlage zum jeweils zuletzt
    beobachteten Satz bis zur naechsten Beobachtung, je Intervall nach der
    Quotierung der Reihe (``_holding_growth``), zusammengesetzt. Das ist ein
    Modell (kein beobachteter Ertrag eines konkreten Papiers) und wird als
    ``MODEL_ACCRUAL`` gespeichert, nie als ``TR``.

    Liefert (bps, None) oder (None, Grund), wenn die Quotierung nicht belegt
    oder die Reihe zu lueckenhaft oder unplausibel ist -- dann wird nichts
    gespeichert.
    """
    if quote not in (YIELD_QUOTE_MONEY_MARKET_ACT360, YIELD_QUOTE_DISCOUNT_ACT360):
        return (None, "Quotierung der Zinssatzreihe nicht belegt")
    points = sorted(
        (b for b in bars if start <= b.date <= end and getattr(b, "close", None) is not None),
        key=lambda b: b.date,
    )
    if len(points) < 2 or points[0].date != start or points[-1].date != end:
        return (None, "Zinssatzreihe ohne Beobachtungen am Periodenrand")
    growth = Decimal("1")
    for prev, cur in zip(points, points[1:]):
        gap = (cur.date - prev.date).days
        if gap > YIELD_MAX_GAP_DAYS:
            return (None, f"Zinssatzreihe zu lückenhaft ({gap} Tage ohne Beobachtung bis {cur.date})")
        rate = Decimal(prev.close)
        if not (YIELD_MIN_PCT <= rate <= YIELD_MAX_PCT):
            return (None, f"Zinssatz {rate} % am {prev.date} unplausibel")
        growth *= _holding_growth(rate, gap, quote)
    return (int(round(float(growth - Decimal("1")) * 10000)), None)


# D1-8 (H-328 P1-1): EINE Definition der Liquiditaet CHF fuer Backtest und
# Stresskatalog (core.stress_catalog, Liquiditaet «SARON taeglich aufgezinst»):
# jeder Kalendertag im Zeitraum [Beginn, Ende) traegt den Satz des letzten
# Fixings an oder vor diesem Tag, je Fixing-Intervall einfach verzinst
# (ACT/360), die Intervalle zusammengesetzt. Kalenderjahr: Beginn 31.12. des
# Vorjahres, Ende 31.12. des Jahres. Die Stresswerte sind die Ausgabe genau
# dieser Funktion auf den SNB-Daten (Beleg tests/test_h328_d1_8_chf_proxys.py).
MONEY_MARKET_CALENDAR_VERSION = "kalendertage-act360"
REFERENCE_CALENDAR_VERSION = "amtliche-jahreskennzahl"
RETURN_REFERENCE_YEAR_MISSING = "RETURN_REFERENCE_YEAR_MISSING"


def reference_calendar_version() -> str:
    """d1chf2 (H-354 P2-G): Kalenderkennung einer Referenzzeile mit der
    Paketversion -- die gespeicherte Zeile und damit der Fingerabdruck des
    Backtests (``_annual_rows``) binden die Version des Werteblocks."""
    return f"{REFERENCE_CALENDAR_VERSION}:{REFERENCE_PACKAGE_VERSION or 'nicht-ladbar'}"


def money_market_period_return(
    fixings: Iterable[tuple[Date, Decimal]], start: Date, end: Date,
    quote: Optional[str] = YIELD_QUOTE_MONEY_MARKET_ACT360,
) -> tuple[Optional[Decimal], Optional[str]]:
    """Modellierter Geldmarktertrag (Wachstum - 1, exakt als Decimal) ueber
    Kalendertage; ``(None, Grund)``, wenn ein Fixing am Beginn, im Zeitraum
    oder vor dem Ende laenger als ``YIELD_MAX_GAP_DAYS`` fehlt, ein Satz
    unplausibel oder die Quotierung nicht belegt ist."""
    if quote != YIELD_QUOTE_MONEY_MARKET_ACT360:
        return (None, "Quotierung der Zinssatzreihe nicht belegt")
    if end <= start:
        return (None, "leerer Zeitraum")
    points = sorted({d: Decimal(r) for d, r in fixings if d < end}.items())
    before = [p for p in points if p[0] <= start]
    if not before or (start - before[-1][0]).days > YIELD_MAX_GAP_DAYS:
        return (None, f"kein Fixing bis {YIELD_MAX_GAP_DAYS} Tage vor dem {start.isoformat()}")
    window = [before[-1]] + [p for p in points if p[0] > start]
    growth = Decimal("1")
    for i, (day, rate) in enumerate(window):
        nxt = window[i + 1][0] if i + 1 < len(window) else end
        if (nxt - day).days > YIELD_MAX_GAP_DAYS:
            return (None, f"Zinssatzreihe zu lückenhaft ({(nxt - day).days} Tage ohne Fixing nach {day.isoformat()})")
        if not (YIELD_MIN_PCT <= rate <= YIELD_MAX_PCT):
            return (None, f"Zinssatz {rate} % am {day.isoformat()} unplausibel")
        days = (nxt - max(day, start)).days
        growth *= _holding_growth(rate, days, quote)
    return (growth - Decimal("1"), None)


def money_market_return_bps(growth_minus_one: Decimal) -> int:
    """Gespeicherte Jahresrendite in ganzen bp (wie jede Renditezeile)."""
    return int(round(float(growth_minus_one) * 10000))


def _snb_fixings(snb: SNBMacroProvider, ps: ProviderSymbol, start: Date, end: Date) -> list:
    """SNB-Reihe als Liste ``(Datum, Satz)``; Abruf ab einem Monat vor ``start``."""
    points = snb.get_series(ps.symbol, start - timedelta(days=31), end)
    return [(p.date, Decimal(p.value)) for p in points]


def _is_sanity_ok(return_bps: int) -> bool:
    return SANITY_MIN_RETURN_BPS <= return_bps <= SANITY_MAX_RETURN_BPS


def _adjust_for_total_return(
    return_bps: int,
    sub_asset: SubAssetClass,
    year: int,
    provider_symbol: ProviderSymbol,
) -> tuple[int, bool]:
    """Wenn Price-Only-Symbol UND year < tr_start_year: addiere
    pre_tr_dividend_yield_bps. Returns (adjusted_bps, was_adjusted).
    """
    if provider_symbol.is_total_return:
        return (return_bps, False)
    if year >= sub_asset.tr_start_year:
        return (return_bps, False)
    if sub_asset.pre_tr_dividend_yield_bps <= 0:
        return (return_bps, False)
    return (return_bps + sub_asset.pre_tr_dividend_yield_bps, True)


def _external_year_return(ps: ProviderSymbol, year: int, bars: list) -> Optional[tuple[Optional[int], Optional[dict]]]:
    """D1-8: Jahresrendite einer Reihe ausserhalb des Kursabgleichs --
    ``None`` fuer gewoehnliche Kursreihen; sonst ``(bp, None)`` oder
    ``(None, Fehler)``. SNB-Zinssatz: Kalendertage 31.12.-31.12.
    (``money_market_period_return``); eingebettete Reihe: publizierte Zahl."""
    if ps.provider == PROVIDER_REFERENCE:
        bps = reference_annual_return_bps(ps, year)
        if bps is None:
            detail = f" ({REFERENCE_PACKAGE_ERROR})" if REFERENCE_PACKAGE_ERROR else ""
            return (None, {"code": RETURN_REFERENCE_YEAR_MISSING, "provider": ps.provider, "symbol": ps.symbol,
                           "reason": (f"Keine {REFERENCE_SOURCE_KIND} für {year} hinterlegt{detail}; keine "
                                      "Jahresrendite gespeichert.")})
        return (bps, None)
    if not ps.calendar_day_accrual:
        return None
    growth, reason = money_market_period_return(bars, Date(year - 1, 12, 31), Date(year, 12, 31), ps.yield_quote)
    if growth is None:
        return (None, {"code": YIELD_SERIES_NOT_CONVERTIBLE, "provider": ps.provider, "symbol": ps.symbol,
                       "reason": f"{reason} (Provider {ps.provider}, Symbol {ps.symbol})."})
    return (money_market_return_bps(growth), None)


def backfill_sub_asset_annual_returns(
    db: Session,
    aggregator: MarketDataAggregator,
    *,
    from_year: int,
    to_year: int,
    sub_asset_keys: Optional[Iterable[str]] = None,
    overwrite: bool = True,
    dry_run: bool = False,
    as_of: Optional[Date] = None,
    snb_provider: Optional[SNBMacroProvider] = None,
) -> dict:
    """Backfillt asset_class_annual_returns fuer Sub-Anlageklassen.

    Args:
        db: SQLAlchemy-Session (Transaktion bleibt offen, commit beim Aufrufer)
        aggregator: konfigurierter MarketDataAggregator
        from_year, to_year: Jahre inklusive
        sub_asset_keys: Optionale Whitelist; None = alle 18 Sub-Assets
        overwrite: True = bestehende Sub-Asset-Rows ueberschreiben
        dry_run: True = nichts persistieren, nur planen + verifizieren

    Returns:
        {
            "from_year", "to_year",
            "active_providers": [...],
            "sub_assets_requested": [...],
            "processed": [{year, sub_asset_class, asset_class, provider, symbol,
                           return_bps, tr_adjusted, source, action, written}],
            "errors": [{year?, sub_asset_class, reason}],
            "summary": {...},
            "started_at", "finished_at",
            "dry_run": bool
        }
    """
    if from_year > to_year:
        raise ValueError("from_year > to_year")
    if from_year < 1900 or to_year > 2100:
        raise ValueError("Unrealistischer Zeitraum (erwarte 1900-2100).")
    # H-292 BT-13: nur abgeschlossene Kalenderjahre (siehe annual_returns_backfill).
    target_years = [y for y in range(from_year, to_year + 1) if is_completed_year(y, as_of)]

    requested_keys = (
        list(sub_asset_keys) if sub_asset_keys is not None
        else list(SUB_ASSET_CATALOG.keys())
    )
    # Validate vor irgendeiner Aktion
    for key in requested_keys:
        if key not in SUB_ASSET_CATALOG:
            raise ValueError(f"Unbekannter Sub-Asset-Schluessel: {key!r}")

    active_providers = frozenset(p.name for p in aggregator.providers)
    # D1-8: SNB-Datenportal und eingebettete amtliche Jahreswerte stehen
    # ausserhalb des Aggregators und sind immer verfuegbar.
    choosable = active_providers | {PROVIDER_SNB, PROVIDER_REFERENCE}
    started_at = datetime.utcnow().isoformat()
    processed: list[dict] = []
    errors: list[dict] = []
    non_session_bars: list[dict] = []
    retired: list[dict] = []

    def _retire(year: int, cause: dict) -> None:
        """H-345 N1: Altzeile ohne Kalendernachweis eines nicht mehr
        schreibbaren Jahres ausser Gebrauch nehmen (nur mit «überschreiben»)."""
        if overwrite and not dry_run:
            entry = retire_unproven_row(db, year=year, asset_class=sub_asset.top_level,
                                        sub_asset_class=key, cause=cause)
            if entry:
                retired.append(entry)

    # Wir brauchen einen Anchor-Tag VOR from_year fuer den from_year-Return
    fetch_start = Date(from_year - 1, 12, 1)
    fetch_end = Date(to_year, 12, 31)
    years_to_fetch = list(range(from_year - 1, to_year + 1))

    for key in requested_keys:
        sub_asset = get_sub_asset(key)
        # H-341 P1-2: nie eine Reihe anderer Waehrung oder Absicherung als
        # Ersatz (z. B. eine USD-Reihe fuer «CHF gehedgt»).
        cascade = tuple(ps for ps in sub_asset.cascade() if series_matches_sub_asset(ps, sub_asset))
        errors.extend(
            {
                "sub_asset_class": key, "provider": ps.provider, "symbol": ps.symbol,
                "code": RETURN_SERIES_CURRENCY_MISMATCH,
                "reason": (
                    f"Reihe {ps.symbol} lautet auf {series_currency_label(ps, sub_asset)}, die "
                    f"Anlageklasse auf {series_currency_label(None, sub_asset)}; sie wird nie als "
                    "Ersatz verwendet."
                ),
            }
            for ps in sub_asset.cascade()
            if ps.provider in active_providers and not series_matches_sub_asset(ps, sub_asset)
        )

        # Pro Jahr den fruehesten verfuegbaren Provider waehlen.
        # Wir gruppieren: pro Provider-Symbol einen einzigen fetch-Call,
        # dann fuer die abgedeckten Jahre auswerten.
        # Erste Pass: pro Jahr -> gewinnender Provider-Symbol bestimmen.
        provider_choice_per_year: dict[int, Optional[ProviderSymbol]] = {}
        for year in years_to_fetch:
            provider_choice_per_year[year] = _provider_available_for_year(
                cascade, year, choosable
            )

        # Zweite Pass: pro einzigartigem Provider-Symbol einen fetch
        used_symbols = {
            ps for ps in provider_choice_per_year.values() if ps is not None
        }
        if not used_symbols:
            errors.append({
                "sub_asset_class": key,
                "reason": (
                    f"Kein Provider aus Cascade aktiv im Aggregator. "
                    f"Cascade-Provider: {[ps.provider for ps in cascade]}. "
                    f"Aktive Provider: {sorted(active_providers)}."
                ),
            })
            if not cascade:
                # Keine Reihe in Waehrung und Absicherung der Klasse: die
                # Jahre sind mit keinem Anbieter schreibbar.
                for year in target_years:
                    _retire(year, {"code": RETURN_SERIES_CURRENCY_MISMATCH,
                                   "reason": "Keine Reihe in Währung und Absicherung der Anlageklasse."})
            else:
                # H-349 P3-3: unabhaengig vom konfigurierten Anbieter -- nur
                # Jahre, die keine Katalogzeile belegen kann.
                for year in target_years:
                    if not _provable_by_catalog(cascade, year):
                        _retire(year, {"code": RETURN_TRADING_CALENDAR_MISSING, "reason": (
                            f"Keine Reihe des Katalogs belegt den Jahresendkurs {year - 1} und {year} am "
                            "letzten Handelstag.")})
            continue

        # Bar-Cache pro Provider-Symbol (vermeidet doppel-fetches).
        # Direkter Provider-Aufruf statt Aggregator-Cascade — siehe
        # _provider_by_name-Docstring.
        bars_cache: dict[ProviderSymbol, list] = {}
        fetched: set[ProviderSymbol] = set()  # Abruf mit Kursen (kein voruebergehender Fehler)
        for ps in used_symbols:
            if ps.provider == PROVIDER_REFERENCE:
                # D1-8: eingebettete Jahreswerte, kein Abruf.
                bars_cache[ps] = []
                fetched.add(ps)
                continue
            if ps.provider == PROVIDER_SNB:
                try:
                    bars_cache[ps] = _snb_fixings(snb_provider or SNBMacroProvider(), ps, fetch_start, fetch_end)
                    if bars_cache[ps]:
                        fetched.add(ps)
                except MarketDataError as exc:
                    errors.append({"sub_asset_class": key, "provider": ps.provider, "symbol": ps.symbol,
                                   "reason": f"history-Fehler: {exc}"})
                    bars_cache[ps] = []
                continue
            provider = _provider_by_name(aggregator, ps.provider)
            if provider is None:
                errors.append({
                    "sub_asset_class": key,
                    "provider": ps.provider,
                    "symbol": ps.symbol,
                    "reason": f"Provider {ps.provider!r} nicht im Aggregator.",
                })
                bars_cache[ps] = []
                continue
            try:
                bars = provider.get_history(ps.symbol, fetch_start, fetch_end)
                # A1209-01 (C-H357-02): derselbe Identitaetsweg wie die
                # Tageskurse; ein fremdes Instrument liefert keine Jahresrendite.
                refusal = identity_refusal(ps.symbol, bars)
                if refusal is not None:
                    errors.append(identity_error(
                        {"sub_asset_class": key, "provider": ps.provider, "symbol": ps.symbol}, refusal))
                    bars = []
                bars_cache[ps] = list(bars or [])
                if bars_cache[ps]:
                    fetched.add(ps)
            except MarketDataError as exc:
                errors.append({
                    "sub_asset_class": key,
                    "provider": ps.provider,
                    "symbol": ps.symbol,
                    "reason": f"history-Fehler: {exc}",
                })
                bars_cache[ps] = []
            except Exception as exc:  # noqa: BLE001
                errors.append({
                    "sub_asset_class": key,
                    "provider": ps.provider,
                    "symbol": ps.symbol,
                    "reason": f"unerwarteter Fehler: {exc}",
                })
                bars_cache[ps] = []

        # H-341 P1-1: Jahresendkurs je Provider-Symbol per Datum am letzten
        # Handelstag seines Platzes (Phantom-Bars ignoriert und vermerkt).
        year_end_points_per_symbol: dict[ProviderSymbol, tuple[dict, dict]] = {}
        for ps, bars in bars_cache.items():
            if ps.provider in (PROVIDER_SNB, PROVIDER_REFERENCE):
                continue  # D1-8: Kalendertage bzw. amtliche Jahreswerte, kein Kursabgleich
            points, point_errors, ignored = year_end_points(
                bars, years_to_fetch, ps.trading_venue,
                sub_asset_class=key, provider=ps.provider, symbol=ps.symbol)
            year_end_points_per_symbol[ps] = (points, point_errors)
            non_session_bars.extend(ignored)

        errors.extend(
            incomplete_year_error(y, as_of, sub_asset_class=key)
            for y in range(from_year, to_year + 1) if y not in target_years
        )
        # Dritte Pass: pro Jahr Return berechnen
        for year in target_years:
            chosen = provider_choice_per_year.get(year)
            chosen_prev = provider_choice_per_year.get(year - 1)
            if chosen is None:
                error = {
                    "year": year,
                    "sub_asset_class": key,
                    "code": RETURN_NO_SERIES_FOR_YEAR,
                    "reason": f"Kein Provider abdeckt Jahr {year} (Sub-Asset "
                              f"index_start={sub_asset.index_start_year}).",
                }
                errors.append(error)
                # H-345 N1: nur wenn KEINE Reihe des Katalogs (gleich welcher
                # Anbieter) das Jahr abdeckt -- nicht bloss, weil ein Anbieter
                # gerade nicht konfiguriert ist.
                if not _provable_by_catalog(cascade, year):
                    _retire(year, error)
                continue
            # D1-8: Zinssatz ueber Kalendertage bzw. amtliche Jahreszahl -- kein
            # Kursniveau des Vorjahres, also auch kein Anbieterwechsel-Problem.
            external = _external_year_return(chosen, year, bars_cache.get(chosen, []))
            if external is not None:
                return_bps, ext_error = external
                if ext_error is not None:
                    errors.append({"year": year, "sub_asset_class": key, **ext_error})
                    continue
                source_label = f"backfill:{chosen.provider}:{chosen.symbol}"
                if chosen.is_yield:
                    source_label += YIELD_ACCRUAL_SOURCE_SUFFIX
                record = {
                    "year": year, "sub_asset_class": key, "asset_class": sub_asset.top_level,
                    "provider": chosen.provider, "symbol": chosen.symbol, "return_bps": return_bps,
                    "tr_adjusted": False, "source": source_label, "return_currency": sub_asset.currency,
                    "return_basis": RETURN_BASIS_MODEL_ACCRUAL if chosen.is_yield else RETURN_BASIS_TR,
                    "trading_venue": chosen.trading_venue,
                    "calendar_version": (MONEY_MARKET_CALENDAR_VERSION if chosen.calendar_day_accrual
                                         else reference_calendar_version()),
                }
                written, action = (False, "dry_run") if dry_run else _upsert_sub_asset_return(
                    db, year=year, asset_class=sub_asset.top_level, sub_asset_class=key,
                    return_bps=return_bps, source=source_label, overwrite=overwrite,
                    return_currency=sub_asset.currency, return_basis=record["return_basis"],
                    trading_venue=chosen.trading_venue, calendar_version=record["calendar_version"])
                processed.append({**record, "action": action, "written": written})
                continue
            # Wenn Vorjahr von anderem Provider abgedeckt, koennen wir nicht
            # ueber Provider-Grenzen hinweg Returns berechnen — Price-Niveaus
            # sind nicht vergleichbar.
            # d1chf3 (H-354 B-9): Vorjahr aus amtlichen Jahreswerten (kein Kurs) ->
            # die gewaehlte Reihe braucht nur ihren eigenen Vorjahreskurs.
            prev_is_annual_value = (chosen_prev is not None
                                    and chosen_prev.provider in (PROVIDER_REFERENCE, PROVIDER_SNB)
                                    and chosen.data_starts is not None and chosen.data_starts <= year - 1)
            if chosen_prev != chosen and not prev_is_annual_value:
                if chosen.data_starts is not None and chosen.data_starts >= year:
                    # d1chf3 (H-354 B-5): kein Anbieterwechsel -- die Reihe beginnt erst.
                    reason = (f"Reihe erst ab Renditejahr {chosen.data_starts + 1} belegt "
                              f"(erster Jahresendkurs {chosen.data_starts}).")
                else:
                    reason = (f"Provider-Wechsel zwischen Jahresende {year-1} und {year} "
                              f"erlaubt keine Return-Berechnung.")
                errors.append({"year": year, "sub_asset_class": key, "reason": reason})
                continue
            points, point_errors = year_end_points_per_symbol.get(chosen, ({}, {}))
            # D1-12: Basis und Ende genau am letzten Handelstag des Platzes der Reihe.
            stale = year_end_error_for(point_errors, year)
            if stale is not None:
                errors.append(stale)
                code = stale.get("code")
                # H-349 P3-3: nur wenn keine Katalogzeile das Jahr belegen kann
                # (die gewaehlte zaehlt nicht mehr, wenn ihr echter Abruf es
                # widerlegt hat; ein Abruffehler widerlegt nichts).
                if code in RETIRING_CODES and not _provable_by_catalog(
                        cascade, year, exclude=(chosen,) if chosen in fetched else ()):
                    _retire(year, stale)
                continue
            price_curr = _bar_price(points[year])[0]
            price_prev = _bar_price(points[year - 1])[0]
            dates = {y: points[y].date for y in (year - 1, year)}
            if chosen.is_yield:
                # H-292 BT-18: Zinssatzreihe -> Periodenertrag ueber die
                # Zinsabgrenzung, nie als Verhaeltnis zweier Zinssaetze.
                # C297-05: nur mit belegter Quotierung, sonst typisiert nichts.
                if chosen.yield_quote not in (YIELD_QUOTE_MONEY_MARKET_ACT360, YIELD_QUOTE_DISCOUNT_ACT360):
                    errors.append({
                        "year": year,
                        "sub_asset_class": key,
                        "code": YIELD_QUOTE_UNDOCUMENTED,
                        "reason": (
                            "Quotierung der Zinssatzreihe nicht belegt (Geldmarkt- oder "
                            f"Diskontsatz?); kein Ertrag berechnet (Provider {chosen.provider}, "
                            f"Symbol {chosen.symbol})."
                        ),
                    })
                    continue
                return_bps, yield_reason = _yield_accrual_return_bps(
                    bars_cache.get(chosen, []), dates[year - 1], dates[year], chosen.yield_quote
                )
                if return_bps is None:
                    errors.append({
                        "year": year,
                        "sub_asset_class": key,
                        "code": YIELD_SERIES_NOT_CONVERTIBLE,
                        "reason": f"{yield_reason} (Provider {chosen.provider}, Symbol {chosen.symbol}).",
                    })
                    continue
            else:
                return_bps = _compute_annual_return_bps(price_curr, price_prev)
            if return_bps is None:
                errors.append({
                    "year": year,
                    "sub_asset_class": key,
                    "reason": "Annual-Return-Berechnung lieferte None.",
                })
                continue
            adjusted_bps, tr_adjusted = (
                (return_bps, False) if chosen.is_yield
                else _adjust_for_total_return(return_bps, sub_asset, year, chosen)
            )
            if not _is_sanity_ok(adjusted_bps):
                errors.append({
                    "year": year,
                    "sub_asset_class": key,
                    "reason": (
                        f"Return {adjusted_bps}bps ausserhalb Sanity-Range "
                        f"[{SANITY_MIN_RETURN_BPS}, {SANITY_MAX_RETURN_BPS}] "
                        f"(Provider {chosen.provider}, Symbol {chosen.symbol})."
                    ),
                })
                continue
            source_label = f"backfill:{chosen.provider}:{chosen.symbol}"
            if chosen.is_yield:
                # C297-05: modellierte Wiederanlage einer Zinssatzreihe ist kein
                # beobachteter Gesamtertrag -> eigene Basis, nie TR.
                source_label += YIELD_ACCRUAL_SOURCE_SUFFIX
                return_basis = RETURN_BASIS_MODEL_ACCRUAL
            elif tr_adjusted:
                source_label += f"+div_estimate_{sub_asset.pre_tr_dividend_yield_bps}bps"
                return_basis = RETURN_BASIS_TR_EST
            elif chosen.is_total_return:
                return_basis = RETURN_BASIS_TR
            else:
                # BT-12: Kursrendite ohne Dividenden sichtbar kennzeichnen.
                return_basis = RETURN_BASIS_PR
                source_label += PRICE_RETURN_SOURCE_SUFFIX
            if dry_run:
                processed.append({
                    "year": year,
                    "sub_asset_class": key,
                    "asset_class": sub_asset.top_level,
                    "provider": chosen.provider,
                    "symbol": chosen.symbol,
                    "return_bps": adjusted_bps,
                    "tr_adjusted": tr_adjusted,
                    "source": source_label,
                    "return_currency": sub_asset.currency,
                    "return_basis": return_basis,
                    "trading_venue": chosen.trading_venue,
                    "calendar_version": TRADING_CALENDAR_VERSION,
                    "action": "dry_run",
                    "written": False,
                })
            else:
                written, action = _upsert_sub_asset_return(
                    db,
                    year=year,
                    asset_class=sub_asset.top_level,
                    sub_asset_class=key,
                    return_bps=adjusted_bps,
                    source=source_label,
                    overwrite=overwrite,
                    return_currency=sub_asset.currency,
                    return_basis=return_basis,
                    trading_venue=chosen.trading_venue,
                    calendar_version=TRADING_CALENDAR_VERSION,
                )
                processed.append({
                    "year": year,
                    "sub_asset_class": key,
                    "asset_class": sub_asset.top_level,
                    "provider": chosen.provider,
                    "symbol": chosen.symbol,
                    "return_bps": adjusted_bps,
                    "tr_adjusted": tr_adjusted,
                    "source": source_label,
                    "return_currency": sub_asset.currency,
                    "return_basis": return_basis,
                    "trading_venue": chosen.trading_venue,
                    "calendar_version": TRADING_CALENDAR_VERSION,
                    "action": action,
                    "written": written,
                })

    finished_at = datetime.utcnow().isoformat()
    return {
        "from_year": from_year,
        "to_year": to_year,
        "active_providers": sorted(active_providers),
        "sub_assets_requested": requested_keys,
        "processed": processed,
        "errors": errors,
        # H-341 P1-1: Pruefspur der ignorierten Bars an geschlossenen Tagen.
        "non_session_bars_ignored": non_session_bars,
        # H-345 N1: ausser Gebrauch genommene Altzeilen (Quarantaene).
        "legacy_rows_retired": retired,
        "summary": {
            "rows_written": sum(1 for p in processed if p["written"]),
            "rows_skipped": sum(1 for p in processed if not p["written"]),
            "tr_adjusted_count": sum(1 for p in processed if p.get("tr_adjusted")),
            "error_count": len(errors),
            "legacy_rows_retired": len(retired),
        },
        "started_at": started_at,
        "finished_at": finished_at,
        "dry_run": dry_run,
    }


def seed_reference_annual_returns(db: Session) -> dict:
    """d1chf2 (H-354 P2-C): Jahresrenditen aus dem Referenzpaket beim Start
    bzw. Deploy (Seed wie die Steuerparameter, main.lifespan und
    scripts/server_migrate.py) -- ohne Netz. Bestehende CHF-Mandate rechnen
    nach dem Update damit ohne manuellen Backfill fuer die Obligationen.

    Schreibt je Paketjahr die Zeile der Sub-Anlageklasse, wenn sie fehlt oder
    selbst aus dem Referenzpaket stammt (dann auf den aktuellen Paketwert);
    eine Zeile aus einer anderen Quelle (lizenzierter Anbieter, manuell) bleibt
    unveraendert. Rueckgabe: ``{"created", "updated", "kept", "version",
    "error"}``; bei nicht ladbarem Paket nichts geschrieben (fail-closed)."""
    out = {"created": 0, "updated": 0, "kept": 0, "version": REFERENCE_PACKAGE_VERSION,
           "error": REFERENCE_PACKAGE_ERROR}
    if REFERENCE_PACKAGE_ERROR:
        return out
    calendar = reference_calendar_version()
    for key, sub_asset in SUB_ASSET_CATALOG.items():
        for ps in sub_asset.provider_symbols:
            if ps.provider != PROVIDER_REFERENCE:
                continue
            source = f"backfill:{ps.provider}:{ps.symbol}"
            for year in sorted(REFERENCE_ANNUAL_RETURNS.get((ps.provider, ps.symbol), {})):
                bps = reference_annual_return_bps(ps, year)
                existing = (db.query(AssetClassAnnualReturn)
                            .filter_by(year=year, asset_class=sub_asset.top_level, sub_asset_class=key).first())
                if existing is not None and str(existing.source or "") != source:
                    out["kept"] += 1
                    continue
                if existing is not None and (existing.return_bps, existing.calendar_version,
                                             existing.return_currency, existing.return_basis) == (
                        bps, calendar, sub_asset.currency, RETURN_BASIS_TR):
                    out["kept"] += 1
                    continue
                _written, action = _upsert_sub_asset_return(
                    db, year=year, asset_class=sub_asset.top_level, sub_asset_class=key, return_bps=bps,
                    source=source, overwrite=True, return_currency=sub_asset.currency,
                    return_basis=RETURN_BASIS_TR, trading_venue=ps.trading_venue, calendar_version=calendar)
                out[action] += 1
    return out


def backfill_all_annual_returns(
    db: Session,
    aggregator: "MarketDataAggregator",
    *,
    from_year: int,
    to_year: int,
    overwrite: bool = True,
) -> dict:
    """H-345 N1: ein Lauf fuer «Aus Marktdaten füllen» -- Hauptreihen und
    Sub-Anlageklassen (Sub-Asset-Benchmark). Vorher hatte der Sub-Asset-
    Backfill keinen Aufrufer im Produkt; Altzeilen ohne Kalendernachweis liessen
    sich nie neu laden. Ergebnis wie ``backfill_annual_returns`` plus
    ``sub_assets`` (Ergebnis des Sub-Asset-Laufs) und die zusammengefuehrten
    ``legacy_rows_retired``. Dieses Modul ist der Einstieg des Admin-Routers
    in den Jahresrenditen-Backfill."""
    result = annual_returns_backfill.backfill_annual_returns(
        db, aggregator, from_year=from_year, to_year=to_year, overwrite=overwrite)
    sub = backfill_sub_asset_annual_returns(
        db, aggregator, from_year=from_year, to_year=to_year, overwrite=overwrite)
    retired = list(result.get("legacy_rows_retired") or ()) + list(sub.get("legacy_rows_retired") or ())
    summary = dict(result.get("summary") or {})
    summary.update({
        "sub_asset_rows_written": sub["summary"]["rows_written"],
        "sub_asset_error_count": sub["summary"]["error_count"],
        "legacy_rows_retired": len(retired),
    })
    return {**result, "summary": summary, "sub_assets": sub, "legacy_rows_retired": retired}
