"""Daily market-data refresh for advisory positions and strategy proxies.

The job updates data sources only. It does not create recommendations,
trigger rebalancing, or change target allocations.
"""
from __future__ import annotations

import logging
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterable

from sqlalchemy.orm import Session

from config import settings
from models.review import Product, RecommendationPosition
from services.market_data.asset_class_price_backfill import (
    DEFAULT_SYMBOL_MAP,
    RETURN_BASIS_PR,
    _bar_rate_x10000,
    _bar_raw_close_rappen,
    _resolve_currency,
    bar_observation,
    SymbolIdentityRefused,
    identity_error,
    series_terms,
    _fx_symbol_for,
    _upsert_fx,
    _upsert_price,
    zurich_day,
    backfill_event_observation,
    pending_event_observation,
)

logger = logging.getLogger(__name__)

DAILY_PRICE_SOURCE_PREFIX = "daily"
DEFAULT_FX_CURRENCIES = ("USD", "EUR", "JPY", "GBP")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _active_position_products(db: Session, *, max_symbols: int) -> list[Product]:
    """Products currently used by client holdings in recommendation positions."""
    if max_symbols <= 0:
        return []
    return (
        db.query(Product)
        .join(RecommendationPosition, RecommendationPosition.product_id == Product.id)
        .filter(
            RecommendationPosition.current_amount_rappen.isnot(None),
            Product.is_active == 1,
            Product.deleted_at.is_(None),
        )
        .distinct()
        .order_by(Product.product_name.asc())
        .limit(max_symbols)
        .all()
    )


def _update_live_reference_positions(
    db: Session,
    *,
    product_id: str,
    price_point: Any,
) -> int:
    rows = (
        db.query(RecommendationPosition)
        .filter(
            RecommendationPosition.product_id == product_id,
            RecommendationPosition.current_amount_rappen.isnot(None),
        )
        .all()
    )
    fetched_at = _utc_now_iso()
    for row in rows:
        row.reference_price_rappen = int(price_point.price_rappen)
        row.reference_price_date = str(price_point.price_date)
        row.reference_price_source = str(price_point.source or "market_data")
        row.reference_price_fetched_at = fetched_at
        row.updated_at = fetched_at
    return len(rows)


def _refresh_product_prices(db: Session, products: Iterable[Product], errors: list[dict]) -> dict[str, int]:
    from price_updater import fetch_latest_prices_batch, upsert_price_history

    product_list = list(products)
    if not product_list:
        return {
            "products_refreshed": 0,
            "product_positions_updated": 0,
            "product_price_inserted": 0,
            "product_price_updated": 0,
            "product_price_unchanged": 0,
            "product_failures": 0,
        }

    points, failures = fetch_latest_prices_batch(product_list)
    counts = {
        "products_refreshed": 0,
        "product_positions_updated": 0,
        "product_price_inserted": 0,
        "product_price_updated": 0,
        "product_price_unchanged": 0,
        "product_failures": 0,
    }

    for product in product_list:
        price_point = points.get(product.id)
        if price_point is None:
            failure = failures.get(product.id) or {}
            errors.append({
                "scope": "product",
                "product_id": product.id,
                "product_name": product.product_name,
                "lookup_symbol": failure.get("lookup_symbol"),
                "reason": failure.get("error") or "Kein Preis vom Provider erhalten.",
            })
            counts["product_failures"] += 1
            continue
        scope = {"scope": "product", "product_id": product.id, "product_name": product.product_name}
        try:
            with db.begin_nested():
                _, outcome = upsert_price_history(db, product, price_point)
                updated_positions = _update_live_reference_positions(
                    db,
                    product_id=product.id,
                    price_point=price_point,
                )
        except SymbolIdentityRefused as exc:  # A1209b-01: Sperre der Schreibseite
            errors.append(identity_error(scope, exc.refusal))
            counts["product_failures"] += 1
            continue
        except Exception as exc:  # noqa: BLE001
            errors.append({
                "scope": "product",
                "product_id": product.id,
                "product_name": product.product_name,
                "reason": f"Persistenzfehler: {exc}",
            })
            counts["product_failures"] += 1
            continue

        counts["products_refreshed"] += 1
        counts["product_positions_updated"] += updated_positions
        if outcome == "inserted":
            counts["product_price_inserted"] += 1
        elif outcome == "updated":
            counts["product_price_updated"] += 1
        else:
            counts["product_price_unchanged"] += 1

    return counts


def _most_recent_business_day(d: date) -> date:
    """MD-06: jüngster Werktag <= d (Sa -> Fr, So -> Fr).

    An Wochenenden gibt es keinen Handelstag; eine Anfrage mit dem Wochenend-Datum
    als kanonischem Ziel ist irreführend. Feiertage werden nicht modelliert — der
    Provider-Contract (get_eod liefert letzten Handelstag <= on_date, MD-04) deckt
    die verbleibende Rückschau ab.
    """
    weekday = d.weekday()  # Mo=0 .. So=6
    if weekday == 5:       # Samstag
        return d - timedelta(days=1)
    if weekday == 6:       # Sonntag
        return d - timedelta(days=2)
    return d


def _target_day(now: datetime | None) -> date:
    """H-398 «Zuercher Tag»: Zieltag des Abrufs aus EINEM injizierbaren
    Zeitpunkt (Standard: jetzt, UTC), umgerechnet auf den Zuercher
    Kalendertag (``zurich_day``) -- nie das lokale Hostdatum. 31.12. 23:30 UTC
    ist in Zuerich schon der 01.01. Ein Zeitpunkt ohne Zone wirft ValueError."""
    moment = datetime.now(timezone.utc) if now is None else now
    return _most_recent_business_day(zurich_day(moment))


def _refresh_asset_class_prices(db: Session, aggregator: Any, errors: list[dict], *,
                                now: datetime | None = None) -> int:
    target_date = _target_day(now)
    rows_written = 0
    for asset_class, symbol in dict(DEFAULT_SYMBOL_MAP).items():
        try:
            bar = aggregator.get_eod(symbol, target_date)
            # H-328 P0-1a: der Tagesabruf ist eine Kursreihe OHNE Ausschuettungen
            # (je Tag der damalige Schlusskurs; ein Ex-Tag fehlt in der Reihe).
            # Gespeichert wird daher der Rohkurs mit Basis PR, nie als TR.
            close_rappen = _bar_raw_close_rappen(bar)
            if close_rappen is None or close_rappen <= 0:
                raise ValueError("Provider lieferte keinen gueltigen Schlusskurs.")
        except Exception as exc:  # noqa: BLE001
            errors.append({
                "scope": "asset_class",
                "asset_class": asset_class,
                "symbol": symbol,
                "reason": str(exc),
            })
            continue
        # Kontrollrunde 2026-09-21: db.begin_nested() (SAVEPOINT) isoliert
        # die Persistenz genau wie bereits bei _refresh_product_prices --
        # ohne dieses SAVEPOINT flusht _upsert_price nie separat (Session
        # ist autoflush=False), sodass ein Flush-/Commit-Zeit-Konflikt bei
        # EINEM asset_class (z.B. Unique-Constraint-Kollision durch einen
        # ueberlappenden Lauf) den kompletten Batch zurueckrollt, obwohl
        # errors[] fuer die anderen asset_classes leer bleibt und
        # rows_written faelschlich Erfolg vorspiegelt.
        scope = {"scope": "asset_class", "asset_class": asset_class, "symbol": symbol}
        try:
            with db.begin_nested():
                written, _action = _upsert_price(
                    db,
                    asset_class=asset_class,
                    price_date=bar.date.isoformat(),
                    close_rappen=close_rappen,
                    # Codex C-H351-05: belegte Waehrung des Symbols, sonst die Anbieterangabe.
                    currency=_resolve_currency(asset_class, getattr(bar, "currency", None), symbol),
                    source=f"{DAILY_PRICE_SOURCE_PREFIX}:{symbol}",
                    overwrite=True,
                    provider=str(getattr(bar, "source", None) or "unknown"),
                    # A1209b-01 / A1209c-01: der Balken selbst; die Schreibseite
                    # prueft sein Symbol gegen die Quelle (derselbe Identitaetsweg
                    # wie der Backfill).
                    bar=bar,
                    return_basis=RETURN_BASIS_PR,
                    fetched_at=datetime.utcnow().isoformat(),
                    raw_close_rappen=close_rappen,
                    observation=bar_observation(
                        bar, (series_terms(asset_class, symbol) or {}).get("venue")),
                )
        except SymbolIdentityRefused as exc:
            errors.append(identity_error(scope, exc.refusal))
            continue
        except Exception as exc:  # noqa: BLE001
            errors.append({
                "scope": "asset_class",
                "asset_class": asset_class,
                "symbol": symbol,
                "reason": f"Persistenzfehler: {exc}",
            })
            continue
        if written:
            rows_written += 1
    return rows_written


def _refresh_fx_rates(
    db: Session,
    aggregator: Any,
    errors: list[dict],
    *,
    currencies: Iterable[str] = DEFAULT_FX_CURRENCIES,
    now: datetime | None = None,
) -> int:
    target_date = _target_day(now)
    rows_written = 0
    for currency in sorted({str(c or "").upper() for c in currencies if str(c or "").strip()}):
        if currency == "CHF":
            continue
        symbol = _fx_symbol_for(currency)
        try:
            bar = aggregator.get_eod(symbol, target_date)
            rate = _bar_rate_x10000(bar)  # OR-1: dieselbe Regel wie der Backfill
            if rate is None or rate <= 0:
                raise ValueError("Provider lieferte keinen gueltigen FX-Schlusskurs.")
        except Exception as exc:  # noqa: BLE001
            errors.append({
                "scope": "fx",
                "currency": currency,
                "symbol": symbol,
                "reason": str(exc),
            })
            continue
        # Kontrollrunde 2026-09-21: siehe Kommentar in
        # _refresh_asset_class_prices -- dasselbe SAVEPOINT-Muster wie
        # _refresh_product_prices, isoliert einen Flush-/Commit-Zeit-
        # Konflikt bei EINER Waehrung vom Rest des Batches.
        scope = {"scope": "fx", "currency": currency, "symbol": symbol}
        try:
            with db.begin_nested():
                written = _upsert_fx(
                    db,
                    currency=currency,
                    price_date=bar.date.isoformat(),
                    rate_to_chf_x10000=rate,
                    source=f"{DAILY_PRICE_SOURCE_PREFIX}:{symbol}",
                    overwrite=True,
                    observation=bar_observation(bar, fx=True),
                    bar=bar,
                    provider=str(getattr(bar, "source", None) or "unknown"),
                    fetched_at=datetime.utcnow().isoformat(),
                )
        except SymbolIdentityRefused as exc:  # A1209b-01: Sperre der Schreibseite
            errors.append(identity_error(scope, exc.refusal))
            continue
        except Exception as exc:  # noqa: BLE001
            errors.append({
                "scope": "fx",
                "currency": currency,
                "symbol": symbol,
                "reason": f"Persistenzfehler: {exc}",
            })
            continue
        if written:
            rows_written += 1
    return rows_written


def _default_aggregator():
    """Ein Ort fuer den spaeten Import (zur Aufrufzeit, ersetzbar in Tests)."""
    from services.market_data.factory import build_default_aggregator

    return build_default_aggregator()


def run_daily_market_data_refresh(db: Session, *, now: datetime | None = None) -> dict[str, Any]:
    """Refresh product prices, asset-class proxy prices and FX rates.

    H-398: ``now`` (mit Zone) ist der eine Zeitpunkt des Laufs; Klassenkurse
    und Wechselkurse holen denselben Zuercher Zieltag.

    Provider/data errors are collected in the returned summary. A partial
    refresh commits successful rows so advisors can recover manually later.
    """
    started_at = _utc_now_iso()
    started_perf = time.perf_counter()
    errors: list[dict] = []
    max_symbols = int(getattr(settings, "market_data_daily_refresh_max_symbols", 500) or 500)

    products = _active_position_products(db, max_symbols=max_symbols)
    product_counts = _refresh_product_prices(db, products, errors)

    aggregator = _default_aggregator()
    moment = datetime.now(timezone.utc) if now is None else now
    prices_added = _refresh_asset_class_prices(db, aggregator, errors, now=moment)
    fx_added = _refresh_fx_rates(db, aggregator, errors, now=moment)

    try:
        db.commit()
    except Exception:
        db.rollback()
        raise

    finished_at = _utc_now_iso()
    duration_seconds = max(time.perf_counter() - started_perf, 0.000001)
    summary: dict[str, Any] = {
        "status": "ok" if not errors else "degraded",
        "started_at": started_at,
        "finished_at": finished_at,
        "duration_seconds": round(duration_seconds, 6),
        "products_considered": len(products),
        "products_refreshed": product_counts["products_refreshed"],
        "product_positions_updated": product_counts["product_positions_updated"],
        "product_price_inserted": product_counts["product_price_inserted"],
        "product_price_updated": product_counts["product_price_updated"],
        "product_price_unchanged": product_counts["product_price_unchanged"],
        "product_failures": product_counts["product_failures"],
        "prices_added": prices_added,
        "fx_added": fx_added,
        "errors": errors,
        "max_symbols": max_symbols,
    }
    logger.info(
        "Daily market-data refresh complete: products=%s prices_added=%s fx_added=%s errors=%s",
        summary["products_refreshed"],
        summary["prices_added"],
        summary["fx_added"],
        len(errors),
    )
    return summary


#: w41b3 (A1190-09): Backoff -- nach 3 erfolglosen Laeufen hintereinander nur
#: noch woechentlich (Stand im Prozess; ein Neustart versucht einmal erneut).
FOLLOWUP_MAX_FAILURES = 3
FOLLOWUP_BACKOFF = timedelta(days=7)
_followup_state: dict[str, Any] = {"failures": 0, "last_attempt_at": None, "last_status": None,
                                   "conflicts": [], "errors": []}


def event_observation_followup_status() -> dict[str, Any]:
    """Stand des Nachlaufs fuer den Admin-Status (Versuche, letzter Grund)."""
    state = dict(_followup_state)
    last = state["last_attempt_at"]
    state["last_attempt_at"] = last.isoformat() if last else None
    state["backoff_until"] = ((last + FOLLOWUP_BACKOFF).isoformat()
                              if last and state["failures"] >= FOLLOWUP_MAX_FAILURES else None)
    return state


def run_event_observation_followup(db: Session, *, now: datetime | None = None) -> dict[str, Any]:
    """w41b2/w41b3: Nachlauf Beobachtungsstatus (Ereignisfenster E1/E2, fuer
    Wechselkurse dazu die unterjaehrigen Katalog-Ereignistage, A1199-01) nach
    dem Update: traegt nur den Status nach, wo der Abruf den gespeicherten
    Wert bestaetigt (``backfill_event_observation``). Ohne offene Altzeilen kein
    Netzabruf. Ein Fehler (kein Netz, Anbieter), eine Abweichung oder eine nicht
    ladbare Quelle laesst die Sperre bestehen; nach ``FOLLOWUP_MAX_FAILURES``
    erfolglosen Laeufen nur noch woechentlich. Je Reihe ein SAVEPOINT: eine
    Reihe mit DB-Fehler bleibt offen, die uebrigen erhalten den Status."""
    pending = pending_event_observation(db)
    if not pending["prices"] and not pending["fx"]:
        _followup_state.update(failures=0, last_status="nothing_pending", conflicts=[], errors=[])
        return {"status": "nothing_pending", "pending_before": pending, "pending_after": pending,
                "confirmed": 0, "conflicts": [], "errors": []}
    now = now or datetime.now(timezone.utc)
    last = _followup_state["last_attempt_at"]
    if _followup_state["failures"] >= FOLLOWUP_MAX_FAILURES and last is not None and now - last < FOLLOWUP_BACKOFF:
        return {"status": "backoff", "pending_before": pending, "pending_after": pending, "confirmed": 0,
                "conflicts": [], "errors": [], "next_attempt_after": (last + FOLLOWUP_BACKOFF).isoformat()}
    _followup_state["last_attempt_at"] = now
    try:
        result = backfill_event_observation(db, _default_aggregator())
        db.commit()
    except Exception as exc:  # noqa: BLE001 - Sperre bleibt, naechster Lauf versucht erneut
        db.rollback()
        logger.warning("event_observation_followup failed: %s", exc)
        result = {"status": "failed", "pending_before": pending, "pending_after": pending, "confirmed": 0,
                  "conflicts": [], "errors": [{"scope": "event_observation_followup", "reason": str(exc)}]}
    failed = result["status"] != "done"
    _followup_state.update(failures=_followup_state["failures"] + 1 if failed else 0,
                           last_status=result["status"], conflicts=result["conflicts"][:20],
                           errors=result["errors"][:20])
    logger.info("event_observation_followup: %s (confirmed=%s conflicts=%s errors=%s)", result["status"],
                result["confirmed"], len(result["conflicts"]), len(result["errors"]))
    return result
