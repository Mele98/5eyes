"""Sprint U-P11a (2026-05-22): Annual-Returns-Backfill via Aggregator.

Füllt die Tabelle `asset_class_annual_returns` automatisch aus historischen
EOD-Bars eines Marktdaten-Providers (yfinance / stooq als Fallback). Dadurch
muss niemand die Tabelle manuell pflegen, und U-P17 (Strategie-Backtest) hat
sofort 10-20 Jahre Daten zum Arbeiten.

Methodik:
- Pro Asset-Klasse ein Proxy-Symbol (USD-denominierte ETFs als robuste
  Standard-Defaults; siehe DEFAULT_SYMBOL_MAP).
- Aggregator liefert das History-Fenster (from_year-1, to_year).
- Pro Jahr wird die letzte verfügbare Bar (= Year-End) genommen, mit
  adjusted_close wenn vorhanden (Total Return inkl. Dividenden), sonst
  close.
- Annual Return = (price_y / price_{y-1}) - 1, persistiert als bps.
- H-292 BT-12: Jede Zeile traegt ``return_currency`` und ``return_basis``.
  Ohne bereinigten Kurs an beiden Jahresenden ist die Rendite eine
  Kursrendite ohne Dividenden: ``return_basis='PR'`` und Quelle
  ``backfill:<Symbol>:price_return``. Gemischte Basis (ein Ende bereinigt,
  das andere nicht) ist kein Renditevergleich und wird abgelehnt. Ohne
  bekannte Waehrung der Reihe wird nichts geschrieben.

Idempotenz: existierende (year, asset_class) Rows werden überschrieben
wenn overwrite=True (Default). Bei overwrite=False werden bestehende
Rows übersprungen — nützlich um Lücken zu füllen ohne manuell gepflegte
Werte zu überschreiben.

Read-only auf Marktdaten, write-only auf asset_class_annual_returns.
"""
from __future__ import annotations

import logging
from datetime import date as Date
from datetime import datetime, timezone
from decimal import Decimal
from typing import TYPE_CHECKING, Mapping
from uuid import uuid4

from sqlalchemy.orm import Session

import json

from models.snapshots import AssetClassAnnualReturn, AssetClassAnnualReturnQuarantine
from services.market_data.exceptions import MarketDataError
from services.market_data.return_provenance import identity_error, identity_refusal  # A1209-01
from services.market_data.return_provenance import (  # noqa: F401 - Datenschicht-API (Re-Export)
    DEFAULT_PROXY_CURRENCY,
    MANUAL_SOURCE_PREFIX,
    KNOWN_RETURN_CURRENCIES,
    PRICE_RETURN_SOURCE_SUFFIX,
    RETURN_BASIS_PR,
    RETURN_BASIS_TR,
    RETURN_BASIS_VALUES,
    TRADING_CALENDAR_VERSION,
    calendar_maintenance_status,
    catalog_series_terms,
    is_trading_day,
    zurich_day,  # H-398 Zuercher Tag (Re-Export fuer den Tagesabruf)
    is_yield_series_symbol,
    last_trading_day,
    venue_label,
    year_end_unproven_closure,
    symbol_trading_venue,
    normalize_basis,
    normalize_currency,
    series_source_symbol,
    source_symbol_conflict,
    series_label,
    year_end_unproven,
)

if TYPE_CHECKING:  # nur Typannotation
    from services.market_data.aggregator import MarketDataAggregator

logger = logging.getLogger(__name__)


# Default-Symbol-Map: USD-Total-Return-ETFs, robust verfügbar via
# yfinance + stooq. Berater können den Map per Endpoint-Body überschreiben.
# Asset-Class-Schlüssel müssen exakt mit _VALID_ASSET_CLASSES in
# routers/system.py übereinstimmen.
DEFAULT_SYMBOL_MAP: dict[str, str] = {
    "Aktien": "URTH",          # iShares MSCI World (Developed Equity TR)
    "Obligationen": "AGG",     # iShares Core US Aggregate Bond
    "Immobilien": "VNQ",       # Vanguard Real Estate
    "Alternative": "GLD",      # SPDR Gold
    "Liquiditaet": "BIL",      # SPDR 1-3M T-Bill
}


# H-292 BT-13 (RETURN-TIME-001): nur abgeschlossene Kalenderjahre.
# D1-12 (H-334): Basis- und Endkurs liegen genau auf dem letzten Handelstag
# von Vorjahr und Jahr am Handelsplatz der Reihe (services.trading_calendar),
# nie ueber eine Datumsfaustregel (frueher «ab dem 20.12.»: ein Kurs vom
# 27.12. galt als Jahresende, obwohl der 31.12. ein Handelstag war).
RETURN_YEAR_INCOMPLETE = "RETURN_YEAR_INCOMPLETE"
RETURN_YEAR_END_BAR_MISSING = "RETURN_YEAR_END_BAR_MISSING"
RETURN_TRADING_CALENDAR_MISSING = "RETURN_TRADING_CALENDAR_MISSING"


def utc_today() -> Date:
    return datetime.now(timezone.utc).date()


def is_completed_year(year: int, as_of: Date | None = None) -> bool:
    """Kalenderjahr abgeschlossen (liegt vor dem laufenden Jahr)?"""
    return int(year) < (as_of or utc_today()).year


RETURN_NON_SESSION_BAR_CONFLICT = "RETURN_NON_SESSION_BAR_CONFLICT"
RETURN_NON_SESSION_BAR_IGNORED = "RETURN_NON_SESSION_BAR_IGNORED"


def _ch(day: Date) -> str:
    return day.strftime("%d.%m.%Y")


def _calendar_error(year: int, venue: str | None, **extra) -> dict | None:
    if venue is None:
        return {
            "year": year, **extra, "code": RETURN_TRADING_CALENDAR_MISSING,
            "reason": (
                f"Kein Jahresendkurs {year}: für diese Kursreihe ist kein Handelskalender "
                "hinterlegt; der letzte Handelstag ist nicht belegbar, keine Jahresrendite "
                "gespeichert."
            ),
        }
    open_day = year_end_unproven_closure(venue, year)
    if open_day is not None:
        # H-349: der letzte Handelstag haengt an einem Schliesstag ohne Beleg.
        return {
            "year": year, **extra, "code": RETURN_TRADING_CALENDAR_MISSING, "trading_venue": venue,
            "calendar_version": TRADING_CALENDAR_VERSION, "unproven_closure": open_day.isoformat(),
            "reason": (
                f"Kein Jahresendkurs {year}: die Schliessung {venue_label(venue)} am {_ch(open_day)} ist "
                "nicht belegt (Beleg offen), daher ist der letzte Handelstag nicht belegt; keine "
                "Jahresrendite gespeichert."
            ),
        }
    if last_trading_day(venue, year) is None:
        return {
            "year": year, **extra, "code": RETURN_TRADING_CALENDAR_MISSING, "trading_venue": venue,
            "calendar_version": TRADING_CALENDAR_VERSION,
            "reason": (
                f"Kein Jahresendkurs {year}: Handelskalender {venue_label(venue)} für {year} nicht "
                "hinterlegt oder noch nicht bestätigt; keine Jahresrendite gespeichert."
            ),
        }
    return None


def year_end_points(bars: list, years: list[int], venue: str | None,
                    **extra) -> tuple[dict[int, object], dict[int, dict], list[dict]]:
    """D1-12 / H-341 P1-1: Jahresendkurs je Jahr = die Bar AM letzten
    Handelstag L(Y) des Platzes ``venue``, nachgeschlagen per Datum (nie die
    letzte Bar des Jahres).

    Bars an Tagen, an denen der Platz laut Kalender geschlossen ist, sind
    keine Handelstage (Anbieter fuehren z. B. den SMI am geschlossenen 24.
    und 31.12. mit Volumen 0 und dem Vortageskurs):
    * gleicher Kurs wie am letzten Handelstag davor -> ignoriert, in der
      Pruefspur (``ignored``, ``RETURN_NON_SESSION_BAR_IGNORED``) vermerkt;
    * abweichender Kurs im Dezember -> ``RETURN_NON_SESSION_BAR_CONFLICT``:
      die Quelle widerspricht dem Kalender, das Jahr wird nicht gerechnet.

    Returns ``(Bar je Jahr, Fehler je Jahr, ignorierte Bars)``."""
    by_date: dict[Date, object] = {}
    for bar in sorted(bars, key=lambda b: b.date):
        by_date[bar.date] = bar
    points: dict[int, object] = {}
    errors: dict[int, dict] = {}
    ignored: list[dict] = []
    for year in years:
        err = _calendar_error(year, venue, **extra)
        if err is not None:
            errors[year] = err
            continue
        expected = last_trading_day(venue, year)
        place = venue_label(venue)
        bar = by_date.get(expected)
        if bar is None or _bar_price(bar)[0] is None:
            seen = [d for d in by_date if d.year == year and d <= expected]
            last = f"letzter Kurs vom {_ch(max(seen))}" if seen else "kein Kurs im Jahr"
            errors[year] = {
                "year": year, **extra, "code": RETURN_YEAR_END_BAR_MISSING, "trading_venue": venue,
                "reason": (
                    f"Kein Jahresendkurs {year}: kein Kurs am letzten Handelstag ({_ch(expected)}, "
                    f"{place}), {last}; keine Jahresrendite berechenbar."
                ),
            }
            continue
        conflict = None
        for day in sorted(d for d in by_date if d.year == year and d.month == 12):
            if is_trading_day(venue, day) is not False:
                continue  # True = Handelstag; None = unbestimmt, nie als Schliesstag behandeln (A1184b P3-a)
            sessions = [d for d in by_date if d < day and is_trading_day(venue, d) is True]
            ref_day = max(sessions) if sessions else None
            price = _bar_price(by_date[day])[0]
            ref = _bar_price(by_date[ref_day])[0] if ref_day else None
            if ref is None or price == ref:
                ignored.append({
                    "year": year, **extra, "code": RETURN_NON_SESSION_BAR_IGNORED,
                    "date": day.isoformat(), "volume": getattr(by_date[day], "volume", None),
                    "same_as_date": ref_day.isoformat() if ref_day else None,
                })
                continue
            conflict = {
                "year": year, **extra, "code": RETURN_NON_SESSION_BAR_CONFLICT, "trading_venue": venue,
                "date": day.isoformat(),
                "reason": (
                    f"Kein Jahresendkurs {year}: die Quelle führt am {_ch(day)} einen Kurs, obwohl "
                    f"{place} geschlossen ist, und er weicht vom Kurs des Handelstags "
                    f"{_ch(ref_day)} ab; keine Jahresrendite gespeichert (Quelle prüfen)."
                ),
            }
            break
        if conflict is not None:
            errors[year] = conflict
            continue
        points[year] = bar
    return points, errors, ignored


def year_end_error_for(point_errors: Mapping[int, dict], year: int) -> dict | None:
    """Fehler der Jahresrendite ``year``: fehlt der Jahresendkurs des Vorjahres
    (Basis) oder des Jahres. ``year`` ist das Renditejahr, ``year_end_of`` das
    Jahr des fehlenden Jahresendkurses."""
    for y in (year - 1, year):
        err = point_errors.get(y)
        if err is not None:
            return {**err, "year": year, "year_end_of": y}
    return None


# H-345 N1: eine automatisch abgerufene Altzeile ohne Kalendernachweis (vor
# D1-12), deren Jahr nach der neuen Regel nicht mehr schreibbar ist, wird beim
# Neuladen mit «überschreiben» ausser Gebrauch genommen: in die Quarantaene
# (Originalzeile vollstaendig mit Grund, wie BT-18) und aus der
# Renditetabelle entfernt. Sie zaehlt nicht mehr und lebt nicht still weiter.
RETURN_LEGACY_ROW_RETIRED = "RETURN_LEGACY_ROW_RETIRED"
# Regelgruende (keine voruebergehenden Abruffehler): nur sie nehmen eine
# Altzeile ausser Gebrauch.
RETIRING_CODES = frozenset({RETURN_TRADING_CALENDAR_MISSING, RETURN_YEAR_END_BAR_MISSING,
                            RETURN_NON_SESSION_BAR_CONFLICT})


def retire_unproven_row(db: Session, *, year: int, asset_class: str, sub_asset_class: str | None,
                        cause: Mapping) -> dict | None:
    """Altzeile des Jahres ohne Kalendernachweis in die Quarantaene verschieben.
    ``cause``: der typisierte Grund, warum das Jahr nicht schreibbar ist.
    Returns den Pruefspur-Eintrag oder ``None`` (keine solche Altzeile)."""
    query = db.query(AssetClassAnnualReturn).filter(
        AssetClassAnnualReturn.year == year, AssetClassAnnualReturn.asset_class == asset_class)
    query = query.filter(AssetClassAnnualReturn.sub_asset_class.is_(None) if sub_asset_class is None
                         else AssetClassAnnualReturn.sub_asset_class == sub_asset_class)
    row = query.first()
    if row is None or not year_end_unproven(row.source, row.calendar_version):
        return None
    original = {c.name: getattr(row, c.name) for c in AssetClassAnnualReturn.__table__.columns}
    reason = str(cause.get("reason") or "")
    db.add(AssetClassAnnualReturnQuarantine(
        id=str(uuid4()), original_id=row.id, year=row.year, asset_class=row.asset_class,
        sub_asset_class=row.sub_asset_class, return_bps=row.return_bps, source=row.source,
        row_json=json.dumps({**original, "retired_because": {"code": cause.get("code"), "reason": reason}},
                            sort_keys=True, ensure_ascii=False, default=str),
        reason_code=RETURN_LEGACY_ROW_RETIRED, quarantined_at=datetime.utcnow().isoformat(),
    ))
    db.delete(row)
    return {"code": RETURN_LEGACY_ROW_RETIRED, "year": year, "asset_class": asset_class,
            "sub_asset_class": sub_asset_class, "series": sub_asset_class or asset_class,
            "old_source": original["source"], "old_return_bps": original["return_bps"],
            "cause_code": cause.get("code"), "reason": reason}


def incomplete_year_error(year: int, as_of: Date | None = None, **extra) -> dict:
    return {
        "year": year,
        **extra,
        "code": RETURN_YEAR_INCOMPLETE,
        "reason": (
            f"Jahr {year} ist nicht abgeschlossen (Stand {(as_of or utc_today()).isoformat()}); "
            "es werden nur volle Kalenderjahre gespeichert."
        ),
    }


def _year_end_bars(bars: list, years: list[int]) -> dict[int, object]:
    """Letzte verfügbare Bar je Jahr (Years ohne Bar fehlen im Output)."""
    # Sortiere bars by date aufsteigend — yfinance liefert i.d.R. sortiert,
    # aber defensiv.
    sorted_bars = sorted(bars, key=lambda b: b.date)
    wanted = set(years)
    result: dict[int, object] = {}
    for bar in sorted_bars:
        if bar.date.year in wanted:
            result[bar.date.year] = bar
    return result


def _bar_price(bar) -> tuple[Decimal | None, bool]:
    """(Preis, bereinigt?) -- adjusted_close (Total Return) bevorzugt."""
    adjusted = getattr(bar, "adjusted_close", None)
    if adjusted is not None:
        return (Decimal(adjusted), True)
    close = getattr(bar, "close", None)
    if close is None:
        return (None, False)
    return (Decimal(close), False)


def _year_end_prices(
    bars: list,
    years: list[int],
) -> dict[int, Decimal]:
    """Extrahiert pro Jahr die letzte verfügbare Bar (= Year-End-Close).

    Bevorzugt adjusted_close (Total Return inkl. Dividenden) wenn vorhanden,
    sonst close. Years die keine Bar im Datensatz haben fehlen im Output.
    """
    result: dict[int, Decimal] = {}
    for year, bar in _year_end_bars(bars, years).items():
        price, _adjusted = _bar_price(bar)
        if price is not None:
            result[year] = price
    return result


def _series_currency(symbol: str, bars: list) -> str | None:
    """Waehrung der Proxy-Reihe: bekannte Standard-Proxys, sonst die
    einheitliche Provider-Angabe der Bars; sonst None (fail-closed)."""
    known = DEFAULT_PROXY_CURRENCY.get(symbol)
    if known:
        return known
    currencies = {normalize_currency(getattr(bar, "currency", None)) for bar in bars}
    if len(currencies) == 1:
        return next(iter(currencies))
    return None


def _compute_annual_return_bps(price_curr: Decimal, price_prev: Decimal) -> int | None:
    """(curr/prev - 1) als bps. None wenn prev <= 0 oder ungültig."""
    if price_prev <= 0:
        return None
    try:
        ratio = (price_curr / price_prev) - Decimal("1")
        return int(round(float(ratio) * 10000))
    except (ArithmeticError, ValueError, TypeError):
        return None


def _upsert_annual_return(
    db: Session,
    *,
    year: int,
    asset_class: str,
    return_bps: int,
    source: str,
    overwrite: bool,
    return_currency: str | None = None,
    return_basis: str | None = None,
    trading_venue: str | None = None,
    calendar_version: str | None = None,
) -> tuple[bool, str]:
    """Schreibt einen Annual-Return-Eintrag. Returns (was_written, action)
    wobei action ∈ {'created', 'updated', 'skipped_exists'}.

    H-292 BT-12: Waehrung und Renditebasis gehoeren zum Wert und werden mit
    ihm geschrieben (beim Ueberschreiben ersetzt, nie vom Vorwert geerbt).
    """
    now = datetime.utcnow().isoformat()
    # H-292 BT-10: nur die Top-Level-Zeile (sub_asset_class IS NULL) ist
    # gemeint. Ohne Filter traf das Update eine Sub-Asset-Zeile derselben
    # Klasse (z. B. Aktien_CH_Large) und ueberschrieb sie; die Top-Level-Zeile
    # entstand nie, das Jahr galt als unvollstaendig.
    existing = (
        db.query(AssetClassAnnualReturn)
        .filter(
            AssetClassAnnualReturn.year == year,
            AssetClassAnnualReturn.asset_class == asset_class,
            AssetClassAnnualReturn.sub_asset_class.is_(None),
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
    ))
    return (True, "created")


def backfill_annual_returns(
    db: Session,
    aggregator: MarketDataAggregator,
    *,
    from_year: int,
    to_year: int,
    symbol_map: Mapping[str, str] | None = None,
    overwrite: bool = True,
    as_of: Date | None = None,
) -> dict:
    """Backfillt asset_class_annual_returns für [from_year, to_year].

    Args:
        db: SQLAlchemy-Session (Transaktion bleibt offen, commit beim Aufrufer)
        aggregator: konfigurierter MarketDataAggregator
        from_year, to_year: Jahre inklusive
        symbol_map: optional, sonst DEFAULT_SYMBOL_MAP
        overwrite: True = bestehende Rows überschreiben

    Returns:
        {
            "from_year", "to_year",
            "symbols_used": dict,
            "processed": [{year, asset_class, return_bps, source, action}],
            "errors": [{year?, asset_class, reason}],
            "started_at", "finished_at",
        }
    """
    if from_year > to_year:
        raise ValueError("from_year > to_year")
    if from_year < 1900 or to_year > 2100:
        raise ValueError("Unrealistischer Zeitraum (erwarte 1900-2100).")

    smap = dict(symbol_map or DEFAULT_SYMBOL_MAP)
    started_at = datetime.utcnow().isoformat()
    processed: list[dict] = []
    errors: list[dict] = []
    non_session_bars: list[dict] = []
    retired: list[dict] = []

    # BT-13: angebrochene Jahre nie speichern (typisiert gemeldet).
    target_years = [y for y in range(from_year, to_year + 1) if is_completed_year(y, as_of)]
    errors.extend(
        incomplete_year_error(y, as_of)
        for y in range(from_year, to_year + 1) if not is_completed_year(y, as_of)
    )
    if not target_years:
        smap = {}

    # Wir brauchen einen Anchor-Tag VOR from_year, um den from_year-Return
    # berechnen zu können: nimm letzten Trading-Day von (from_year-1).
    fetch_start = Date(from_year - 1, 12, 1)
    fetch_end = Date(to_year, 12, 31)
    years_to_fetch = list(range(from_year - 1, to_year + 1))

    for asset_class, symbol in smap.items():
        if is_yield_series_symbol(symbol):
            # H-292 BT-18: ein Zinssatz ist kein Kurs; das Verhaeltnis zweier
            # Zinssaetze ist keine Rendite. Zinsreihen nur ueber den
            # Sub-Asset-Backfill (Zinsabgrenzung).
            errors.append({
                "asset_class": asset_class,
                "symbol": symbol,
                "code": "YIELD_SERIES_NOT_A_PRICE",
                "reason": "Zinssatzreihe ist keine Kursreihe; keine Jahresrendite daraus berechnet.",
            })
            continue
        try:
            bars = aggregator.get_history(symbol, fetch_start, fetch_end)
        except MarketDataError as exc:
            errors.append({
                "asset_class": asset_class,
                "symbol": symbol,
                "reason": f"history-Fehler: {exc}",
            })
            continue
        except Exception as exc:  # noqa: BLE001
            errors.append({
                "asset_class": asset_class,
                "symbol": symbol,
                "reason": f"unerwarteter Fehler: {exc}",
            })
            continue

        if not bars:
            errors.append({
                "asset_class": asset_class,
                "symbol": symbol,
                "reason": "Provider lieferte keine Bars für den Zeitraum.",
            })
            continue
        # A1209-01 (C-H357-02): derselbe Identitaetsweg wie die Tageskurse --
        # eine Jahresrendite aus einem fremden Instrument wird nie gespeichert.
        refusal = identity_refusal(symbol, bars)
        if refusal is not None:
            errors.append(identity_error({"asset_class": asset_class, "symbol": symbol}, refusal))
            continue

        currency = _series_currency(symbol, bars)
        if currency is None:
            errors.append({
                "asset_class": asset_class,
                "symbol": symbol,
                "reason": "Währung der Reihe unbekannt oder uneinheitlich; nichts gespeichert.",
            })
            continue
        venue = symbol_trading_venue(symbol)
        # H-341 P1-1: Kurs am letzten Handelstag per Datum (Phantom-Bars an
        # geschlossenen Tagen ignoriert und vermerkt, Widerspruch gesperrt).
        year_end_bars, point_errors, ignored = year_end_points(
            bars, years_to_fetch, venue, asset_class=asset_class, symbol=symbol)
        non_session_bars.extend(ignored)
        year_end_prices: dict[int, tuple[Decimal, bool]] = {
            y: _bar_price(bar) for y, bar in year_end_bars.items()
        }

        for year in target_years:
            stale = year_end_error_for(point_errors, year)
            if stale is not None:
                errors.append(stale)
                if overwrite and stale.get("code") in RETIRING_CODES:
                    entry = retire_unproven_row(db, year=year, asset_class=asset_class,
                                                sub_asset_class=None, cause=stale)
                    if entry:
                        retired.append(entry)
                continue
            point_curr = year_end_prices[year]
            point_prev = year_end_prices[year - 1]
            price_curr, price_prev = point_curr[0], point_prev[0]
            if point_curr[1] != point_prev[1]:
                errors.append({
                    "year": year,
                    "asset_class": asset_class,
                    "reason": (
                        f"Uneinheitliche Kursbasis zwischen Jahresende {year-1} und {year} "
                        "(nur ein Ende mit bereinigtem Kurs); keine Rendite berechenbar."
                    ),
                })
                continue
            return_bps = _compute_annual_return_bps(price_curr, price_prev)
            if return_bps is None:
                errors.append({
                    "year": year,
                    "asset_class": asset_class,
                    "reason": "Annual-Return-Berechnung lieferte None.",
                })
                continue
            if point_curr[1]:
                return_basis = RETURN_BASIS_TR
                source_label = f"backfill:{symbol}"
            else:
                # BT-12: ohne bereinigten Kurs ist das eine Kursrendite ohne
                # Dividenden -- sichtbar gekennzeichnet, nie als Gesamtrendite.
                return_basis = RETURN_BASIS_PR
                source_label = f"backfill:{symbol}{PRICE_RETURN_SOURCE_SUFFIX}"
            written, action = _upsert_annual_return(
                db,
                year=year,
                asset_class=asset_class,
                return_bps=return_bps,
                source=source_label,
                overwrite=overwrite,
                return_currency=currency,
                return_basis=return_basis,
                trading_venue=venue,
                calendar_version=TRADING_CALENDAR_VERSION,
            )
            processed.append({
                "year": year,
                "asset_class": asset_class,
                "return_bps": return_bps,
                "source": source_label,
                "return_currency": currency,
                "return_basis": return_basis,
                "trading_venue": venue,
                "calendar_version": TRADING_CALENDAR_VERSION,
                "action": action,
                "written": written,
            })

    finished_at = datetime.utcnow().isoformat()
    return {
        "from_year": from_year,
        "to_year": to_year,
        "symbols_used": smap,
        "processed": processed,
        "errors": errors,
        # H-341 P1-1: Pruefspur der ignorierten Bars an geschlossenen Tagen.
        "non_session_bars_ignored": non_session_bars,
        # H-345 N1: ausser Gebrauch genommene Altzeilen (Quarantaene).
        "legacy_rows_retired": retired,
        "started_at": started_at,
        "finished_at": finished_at,
        "summary": {
            "rows_written": sum(1 for p in processed if p["written"]),
            "rows_skipped": sum(1 for p in processed if not p["written"]),
            "error_count": len(errors),
            "legacy_rows_retired": len(retired),
        },
        "note": (
            "Renditen in der Währung der Proxy-Reihe (return_currency, "
            "Standard USD), nicht in die Mandatswährung umgerechnet. "
            "return_basis: TR = Gesamtrendite, PR = Kursrendite ohne Dividenden "
            "(Quelle mit ':price_return' gekennzeichnet)."
        ),
    }
