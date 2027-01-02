"""Live-Rebalancing Payload-Bau — extrahiert aus ``services/portfolio_engine.py``.

ADR-014 (`docs/adr/ADR-014-engine-module-split-plan.md`), Schritt 2 von 8
("Payload-Bau Phase A — Live-Rebalancing"). Dieses Modul ist eine
**byte-fuer-byte Extraktion** der 17 Funktionen, die im Original-Modul die
Live-Rebalancing-Payload aufgebaut haben (Referenzpreis-/Holdings-Snapshots,
Buy/Sell/Hold-Klassifikation, Bucket-/Positions-Drift, Handlungsempfehlungen).

**0 Zeilen Fachlogik-Aenderung** — nur die Datei-Grenze wurde verschoben.
Jede Funktion wurde unveraendert aus `services/portfolio_engine.py` kopiert
(vormals Zeilen 723-1256, Stand vor dieser Extraktion; die Zeilen davor
wurden durch die vorherige Extraktion des Gesamtvermoegen-Clusters nicht
verschoben, da jener Cluster physisch spaeter im File stand).

Abhaengigkeiten: nur CORE-Helfer aus `services.portfolio_engine`
(`StoredReferencePrice`, `BUCKET_LABELS`, `_bucket_key`, `_bps`,
`_amount_from_weight_bps`) sowie externe Preis-/Produkt-Services
(`price_updater`, `services.product_market_data`). Keine Abhaengigkeit auf
CMA/House-Matrix/Reserve/Monte-Carlo.

**Zirkular-Import-Hinweis (Lektion aus Schritt 1):** die CORE-Namen aus
`services.portfolio_engine` werden hier bewusst NICHT auf Modul-Ebene
importiert, sondern lazy (funktionslokal) innerhalb jeder Funktion, die sie
tatsaechlich zur Laufzeit braucht. Grund: `portfolio_engine.py` re-exportiert
am Dateiende die Namen aus diesem Modul; wuerde dieses Modul umgekehrt CORE-
Namen auf Modul-Ebene aus `portfolio_engine.py` importieren, koennte ein
Import-Einstieg ueber DIESES Modul (statt ueber `portfolio_engine.py`) zu
einem ImportError auf einem partiell initialisierten Modul fuehren. Reine
Typ-Hinweise (kein Laufzeit-Gebrauch) laufen stattdessen ueber
`from __future__ import annotations` + `TYPE_CHECKING`.

Public entry point: `build_live_rebalancing_payload` (3 interne Call-Sites
in `portfolio_engine.py`, alle in Orchestratoren: `generate_target_allocation`,
`build_target_payload_from_allocation`, `generate_recommendation_run`).
"""

from __future__ import annotations

from collections import defaultdict
from fractions import Fraction
from datetime import date
from typing import TYPE_CHECKING

from sqlalchemy.orm import Session

from models.allocation import TargetAllocation
from models.review import (
    PriceHistory,
    Product,
    RecommendationHolding,
    RecommendationPosition,
    RecommendationRun,
)
from price_updater import latest_price_snapshot, parse_iso_date, summarize_price_quality
from core import external_holdings_rule as external_rule
from core.band_rule import band_breach_bps, fixed_reserve_breach_rappen, is_fixed_band
from core.holdings_rule import CURRENT_RUN_STATUSES, holding_selection_order, select_valuation_runs
from services.product_market_data import resolve_market_profile

if TYPE_CHECKING:
    from services.portfolio_engine import StoredReferencePrice


def _reference_price_snapshot_for_run(
    db: Session,
    product_ids: list[str],
    run_created_at: str | None,
) -> dict[str, PriceHistory]:
    if not product_ids:
        return {}
    run_anchor = str(run_created_at or "")[:10]
    rows = db.query(PriceHistory).filter(
        PriceHistory.product_id.in_(product_ids),
    ).order_by(
        PriceHistory.product_id.asc(),
        PriceHistory.price_date.desc(),
        PriceHistory.fetched_at.desc(),
    ).all()
    snapshots: dict[str, PriceHistory] = {}
    for row in rows:
        if row.product_id in snapshots:
            continue
        if not run_anchor:
            snapshots[row.product_id] = row
            continue
        if str(row.price_date or "") > run_anchor:
            continue
        snapshots[row.product_id] = row
    return snapshots


def _stored_reference_price_for_position(position: RecommendationPosition) -> StoredReferencePrice | None:
    from services.portfolio_engine import StoredReferencePrice

    price_rappen = getattr(position, "reference_price_rappen", None)
    if price_rappen is None:
        return None
    try:
        price_rappen_int = int(price_rappen or 0)
    except (TypeError, ValueError):
        return None
    if price_rappen_int <= 0:
        return None
    return StoredReferencePrice(
        price_date=getattr(position, "reference_price_date", None),
        price_rappen=price_rappen_int,
        source=getattr(position, "reference_price_source", None),
        fetched_at=getattr(position, "reference_price_fetched_at", None),
    )


def _holdings_snapshot_for_run(
    db: Session,
    run_id: str,
    position_ids: list[str],
) -> dict[str, RecommendationHolding]:
    if not position_ids:
        return {}
    rows = db.query(RecommendationHolding).filter(
        RecommendationHolding.run_id == run_id,
        RecommendationHolding.recommendation_position_id.in_(position_ids),
    ).order_by(
        RecommendationHolding.recommendation_position_id.asc(),
        RecommendationHolding.id.asc(),
    ).all()
    # A1205e A2: je Position die erste nach ``holding_selection_order`` (Inhalt
    # und Kennung, nicht ``updated_at``); nur geloeschte -> kein Bestand.
    grouped: dict[str, list[RecommendationHolding]] = {}
    for row in rows:
        grouped.setdefault(row.recommendation_position_id, []).append(row)
    holdings: dict[str, RecommendationHolding] = {}
    for position_id, items in grouped.items():
        first = holding_selection_order(items)[0]
        if first.deleted_at is None:
            holdings[position_id] = first
    return holdings


def _latest_holdings_by_product_for_mandate(
    db: Session,
    mandate_id: str,
) -> dict[str, RecommendationHolding]:
    """Holding je Produkt aus dem aktuellen Lauf des Mandats.

    Red-Team 2026-10-28 / CIO-Entscheid (b): dieselbe Quelle wie der
    Depot-Snapshot (``current_run_holdings``) -- juengster Draft/Final-Lauf,
    nie abgeloeste Laeufe, keine Mischung ueber Laeufe. Bestaende, die nur
    in einem frueheren Lauf stehen, meldet ``holdings_not_carried_over``.
    Bei mehreren Positionen desselben Produkts zaehlt die erste nach
    ``holding_selection_order`` (juengster Bestandsstichtag, dann Kennung;
    A1205e A2: nie ``updated_at``, das ein PUT ohne Inhaltsaenderung neu setzt).
    """
    _run, rows = current_run_holdings(db, mandate_id)
    holdings: dict[str, RecommendationHolding] = {}
    for row in holding_selection_order(rows):
        holdings.setdefault(row.product_id, row)
    return holdings


def _units_milli_from_amount(amount_rappen: int, reference_price_rappen: int | Fraction | None) -> int | None:
    if amount_rappen <= 0 or not reference_price_rappen or reference_price_rappen <= 0:
        return None
    return int(round(amount_rappen * 1000 / reference_price_rappen))


def _value_from_units_milli(units_milli: int | None, price_rappen: int | Fraction | None, fallback_amount_rappen: int = 0) -> int:
    if not units_milli or not price_rappen or price_rappen <= 0:
        return max(0, int(fallback_amount_rappen or 0))
    return max(0, int(round(units_milli * price_rappen / 1000)))


def _convert_price_rappen_to_target_currency(
    price_rappen: int | None,
    product_currency: str | None,
    fx_source,
    target_currency: str,
) -> tuple[int | None, bool]:
    """Mega-Audit (2026-08-04): Preise aus PriceHistory/Marktdaten-Pipeline
    sind in product.currency notiert (z.B. USD fuer einen US-ETF), nicht
    zwingend im Mandats-Basiswaehrung. Diese Funktion wurde bisher NIE
    aufgerufen -- _value_from_units_milli multiplizierte units_milli direkt
    mit dem unkonvertierten price_rappen, was den Marktwert einer echten
    Fremdwaehrungsposition systematisch verzerrte (Audit-Beispiel: ein
    USD-ETF wurde um ~15% ueberzeichnet dargestellt).

    Bewusst NICHT angewendet auf holding.market_value_rappen/
    avg_cost_price_rappen (manuelle Depotbestand-Eingabe) -- das Eingabe-
    Formular (ares.html, formatInputCHF) geht von einer CHF-Eingabe
    durch den Berater aus, unabhaengig von product.currency. Das ist ein
    separates, im Mega-Audit als DACH/i18n-Thema (base_currency-Hardcoding)
    dokumentiertes Problem, nicht Teil dieses Fixes.

    Analog zu services.portfolio_engine._convert_position_amount_to_target_currency
    (WealthPosition-FX-Fix, 2026-07-27): fx_source=None -> Backwards-Compat,
    keine Konvertierung (Aufrufer kennt FX-Kontext nicht). Unbekannte/gleiche
    Currency -> Betrag unveraendert.

    Kontrollrunde 2026-09-23: eine fehlgeschlagene Konvertierung (Waehrung
    ausserhalb der von fx_source abgedeckten Paare, z.B. PLN/TRY/ZAR/KRW)
    gab bisher den UNKONVERTIERTEN Rohbetrag zurueck, OHNE jedes Signal an
    den Aufrufer -- der Marktwert war dadurch um den vollen FX-Faktor falsch
    (bis zu ~159x fuer JPY), floss aber unveraendert in Bucket-Drift und
    BUY/SELL/HOLD-Entscheidung ein. Gibt jetzt (Wert, conversion_failed)
    zurueck; der Aufrufer behandelt eine fehlgeschlagene Konvertierung wie
    einen fehlenden Preis (konsistent mit dem bestehenden MISSING_PRICE-Pfad)
    statt einen unbemerkt falschen Wert weiterzureichen.
    """
    exact, failed = _convert_price_exact(price_rappen, product_currency, fx_source, target_currency)
    return _display_price_rappen(exact), failed


def _convert_price_exact(
    price_rappen: int | None,
    product_currency: str | None,
    fx_source,
    target_currency: str,
) -> tuple[Fraction | None, bool]:
    """K-04 (H-282 P0): umgerechneter Stueckpreis OHNE Rundung.

    Vorher wurde der Fremdwaehrungspreis auf ganze Rappen gerundet und erst
    danach mit der Stueckzahl multipliziert: 1 Mio. Stueck zu USD 1.05 bei
    0.8812 ergab 925'000 statt 925'260 CHF (Rundungsfehler je Stueck mal
    Stueckzahl; SEK-Fall +2.07 %). Bewertung und implizite Stueckzahl rechnen
    deshalb mit dem exakten Preis; gerundet wird einmal am Ende auf den Wert.
    Der gerundete Preis bleibt nur Anzeige (``_display_price_rappen``).
    """
    if price_rappen is None:
        return None, False
    exact = Fraction(int(price_rappen))
    if fx_source is None:
        return exact, False
    source_ccy = str(product_currency or "CHF").upper().strip() or "CHF"
    target_ccy = str(target_currency or "CHF").upper().strip() or "CHF"
    if source_ccy == target_ccy:
        return exact, False
    try:
        rate = fx_source.cross_rate(source_ccy, target_ccy)
    except (ValueError, AttributeError):
        return None, True
    return exact * Fraction(repr(float(rate))), False


def _display_price_rappen(price: Fraction | int | None) -> int | None:
    if price is None:
        return None
    return int(round(price))


def _canonical_asset_class_label(value: str | None) -> str:
    from services.portfolio_engine import BUCKET_LABELS, _bucket_key

    key = _bucket_key(value)
    return BUCKET_LABELS.get(key or "", str(value or "Unbekannt"))


def _rebalancing_action(delta_weight_bps: int, rebalance_amount_rappen: int, price_available: bool) -> str:
    return _rebalancing_action_meta(delta_weight_bps, rebalance_amount_rappen, price_available)[1]


def _rebalancing_action_meta(delta_weight_bps: int, rebalance_amount_rappen: int, price_available: bool) -> tuple[str, str]:
    if not price_available:
        return "MISSING_PRICE", "Preis fehlt"
    if abs(delta_weight_bps) < 25 and abs(rebalance_amount_rappen) < 5000:
        return "HOLD", "Im Soll"
    if rebalance_amount_rappen > 0:
        return "BUY", "Aufbauen"
    if rebalance_amount_rappen < 0:
        return "SELL", "Reduzieren"
    return "CHECK", "Beobachten"


def _aligned_reference_price(
    reference_price: PriceHistory | StoredReferencePrice | None,
    latest_price: PriceHistory | None,
    lookup_mode: str | None,
) -> tuple[PriceHistory | StoredReferencePrice | None, bool]:
    if not latest_price:
        return reference_price, False
    if not reference_price:
        return latest_price, latest_price is not None

    reference_rappen = int(reference_price.price_rappen or 0)
    latest_rappen = int(latest_price.price_rappen or 0)
    if reference_rappen <= 0 or latest_rappen <= 0:
        return latest_price, True

    ratio = max(reference_rappen, latest_rappen) / max(1, min(reference_rappen, latest_rappen))
    recalibration_threshold = 1.5 if str(lookup_mode or "").strip() in {"proxy", "synthetic_par"} else 3
    if ratio < recalibration_threshold:
        return reference_price, False

    reference_source = str(reference_price.source or "").strip()
    latest_source = str(latest_price.source or "").strip()
    if str(lookup_mode or "").strip() in {"proxy", "synthetic_par"}:
        return latest_price, True
    if reference_source and latest_source and reference_source != latest_source:
        return latest_price, True
    return reference_price, False


def _load_live_rebalancing_sources(
    db: Session,
    run: RecommendationRun,
    recommendation_positions: list[RecommendationPosition],
) -> dict:
    product_ids = [position.product_id for position in recommendation_positions if position.product_id]
    position_ids = [position.id for position in recommendation_positions if position.id]
    if not product_ids:
        return {}
    market_data_quality = summarize_price_quality(db, product_ids)
    return {
        "product_ids": product_ids,
        "position_ids": position_ids,
        "products_by_id": {
            product.id: product
            for product in db.query(Product).filter(Product.id.in_(product_ids)).all()
        },
        "latest_prices": latest_price_snapshot(db, product_ids),
        "reference_prices": _reference_price_snapshot_for_run(db, product_ids, run.created_at),
        "holdings_by_position_id": _holdings_snapshot_for_run(db, run.id, position_ids),
        "holdings_by_product_id": _latest_holdings_by_product_for_mandate(db, run.mandate_id),
        "market_data_quality": market_data_quality,
        "stale_after_days": int(market_data_quality.get("stale_after_days") or 5),
        "today": date.today(),
    }


def _build_live_rebalancing_entry(
    position: RecommendationPosition,
    product: Product,
    holding: RecommendationHolding | None,
    latest_price: PriceHistory | None,
    reference_price: PriceHistory | StoredReferencePrice | None,
    reference_recalibrated: bool,
    target_amount_rappen: int,
    target_weight_bps: int,
    stale_after_days: int,
    today: date,
    fx_source=None,
    target_currency: str = "CHF",
) -> tuple[dict, dict]:
    latest_price_rappen = int(latest_price.price_rappen or 0) if latest_price else None
    reference_price_date = reference_price.price_date if reference_price else None
    reference_price_rappen = int(reference_price.price_rappen or 0) if reference_price else None
    reference_price_source = getattr(reference_price, "source", None) if reference_price else None
    reference_price_fetched_at = getattr(reference_price, "fetched_at", None) if reference_price else None

    # Mega-Audit (2026-08-04): beide Preise stammen aus PriceHistory/
    # Marktdaten-Pipeline (product.currency) -- VOR einer moeglichen
    # avg_cost_price_rappen-Ueberschreibung unten (die ist eine manuelle,
    # CHF-angenommene Berater-Eingabe, siehe Docstring von
    # _convert_price_rappen_to_target_currency, und wird bewusst NICHT
    # konvertiert).
    # K-04: Bewertung mit exaktem Preis, Anzeige mit gerundetem.
    latest_price_exact, latest_fx_failed = _convert_price_exact(
        latest_price_rappen, product.currency, fx_source, target_currency,
    )
    reference_price_exact, reference_fx_failed = _convert_price_exact(
        reference_price_rappen, product.currency, fx_source, target_currency,
    )
    latest_price_rappen = _display_price_rappen(latest_price_exact)
    reference_price_rappen = _display_price_rappen(reference_price_exact)
    fx_conversion_failed = latest_fx_failed or reference_fx_failed
    # Kontrollrunde 2026-09-23: fx_converted meldet jetzt eine TATSAECHLICH
    # erfolgreiche Konvertierung, nicht mehr nur "Waehrungen unterscheiden
    # sich" -- eine fehlgeschlagene Konvertierung (oben auf None gesetzt)
    # darf hier nicht als "konvertiert" durchgehen.
    fx_converted = bool(
        fx_source is not None
        and str(product.currency or "CHF").upper().strip() != str(target_currency or "CHF").upper().strip()
        and not fx_conversion_failed
    )

    holding_present = False
    holding_source = None
    holding_as_of_date = None
    holding_units_milli = None
    holding_market_value_rappen = None
    holding_avg_cost_price_rappen = None
    holding_depot_bank = None
    holding_custody_account_number = None
    holding_notes = None
    valuation_basis = "implied_from_target"
    current_units_milli = None

    if holding:
        raw_units = int(holding.units_milli or 0)
        raw_market_value = int(holding.market_value_rappen or 0)
        holding_present = raw_units > 0 or raw_market_value > 0
        if holding_present:
            holding_source = str(holding.source or "").strip() or "manual"
            holding_as_of_date = str(holding.as_of_date or "").strip() or None
            holding_units_milli = raw_units if raw_units > 0 else None
            holding_market_value_rappen = raw_market_value if raw_market_value > 0 else None
            # N-858-13 (bewusst): 0 gilt hier als "kein Einstand erfasst".
            # Das Erfassungsformular sendet fuer <= 0 null (die API nimmt 0
            # an). Vor allem dient der Einstand unten als Referenzpreis fuer
            # die implizite Stueckzahl und Bewertung; ein Einstand 0 wuerde
            # dort eine Bewertung 0 erzeugen. Ein echter Einstand 0
            # (Schenkung) braucht zuerst ein eigenes Feld (N-873-05).
            holding_avg_cost_price_rappen = int(holding.avg_cost_price_rappen or 0) or None
            holding_depot_bank = str(holding.depot_bank or "").strip() or None
            holding_custody_account_number = str(holding.custody_account_number or "").strip() or None
            holding_notes = str(holding.notes or "").strip() or None
            if holding_avg_cost_price_rappen:
                reference_price_rappen = holding_avg_cost_price_rappen
                reference_price_exact = Fraction(holding_avg_cost_price_rappen)
                reference_price_date = holding_as_of_date or reference_price_date
                reference_recalibrated = False
            if holding_units_milli:
                current_units_milli = holding_units_milli
                valuation_basis = "actual_holding_units"
            else:
                current_units_milli = _units_milli_from_amount(
                    holding_market_value_rappen or 0,
                    latest_price_exact or reference_price_exact,
                )
                # rp-ueberarbeitung: semantisch klarer — die units sind IMPLIED
                # vom market_value (nicht direkt vom Holding), daher 'implied_'.
                valuation_basis = "implied_from_holding_market_value"

    implied_units_milli = _units_milli_from_amount(target_amount_rappen, reference_price_exact)
    if not current_units_milli:
        current_units_milli = implied_units_milli
        if not holding_present:
            valuation_basis = "implied_from_target"

    reference_value_rappen = _value_from_units_milli(current_units_milli, reference_price_exact, target_amount_rappen)
    current_market_value_rappen = _value_from_units_milli(
        current_units_milli,
        latest_price_exact or reference_price_exact,
        holding_market_value_rappen or reference_value_rappen or target_amount_rappen,
    )

    price_date = parse_iso_date(latest_price.price_date) if latest_price else None
    price_age_days = (today - price_date).days if price_date else None
    price_is_fresh = bool(price_age_days is not None and price_age_days <= stale_after_days)
    price_change_bps = None
    if latest_price_rappen and reference_price_rappen and reference_price_rappen > 0:
        price_change_bps = int(round((latest_price_rappen / reference_price_rappen - 1) * 10000))

    entry = {
        "id": position.id,
        "product_id": product.id,
        "product_name": product.product_name,
        "asset_class": _canonical_asset_class_label(product.asset_class),
        "sub_asset_class": product.sub_asset_class,
        "target_weight_bps": target_weight_bps,
        "target_amount_rappen": target_amount_rappen,
        "reference_price_date": reference_price_date,
        "reference_price_rappen": reference_price_rappen,
        "reference_price_source": reference_price_source,
        "reference_lookup_mode": getattr(position, "reference_lookup_mode", None),
        "reference_price_fetched_at": reference_price_fetched_at,
        "reference_recalibrated": reference_recalibrated,
        "latest_price_date": latest_price.price_date if latest_price else None,
        "latest_price_rappen": latest_price_rappen,
        "price_age_days": price_age_days,
        "price_is_fresh": price_is_fresh if latest_price else None,
        "holding_present": holding_present,
        "holding_source": holding_source,
        "holding_as_of_date": holding_as_of_date,
        "holding_units_milli": holding_units_milli,
        "current_units_milli": current_units_milli,
        "holding_market_value_rappen": holding_market_value_rappen,
        "holding_avg_cost_price_rappen": holding_avg_cost_price_rappen,
        "holding_depot_bank": holding_depot_bank,
        "holding_custody_account_number": holding_custody_account_number,
        "holding_notes": holding_notes,
        "valuation_basis": valuation_basis,
        "implied_units_milli": implied_units_milli,
        "current_market_value_rappen": current_market_value_rappen,
        "price_change_bps": price_change_bps,
        "fx_converted": fx_converted,
        "fx_conversion_failed": fx_conversion_failed,
        "product_currency": product.currency,
    }
    stats = {
        "current_total_value_rappen": current_market_value_rappen,
        "missing_prices_count": 0 if latest_price else 1,
        "stale_positions_count": 1 if latest_price and not price_is_fresh else 0,
        "priced_positions_count": 1 if latest_price else 0,
        "as_of_dates": [latest_price.price_date] if latest_price and latest_price.price_date else [],
        "recalibrated_positions_count": 1 if reference_recalibrated else 0,
        "holding_positions_count": 1 if holding_present else 0,
        "implied_positions_count": 0 if holding_present else 1,
        "fx_converted_positions_count": 1 if fx_converted else 0,
        "fx_conversion_failed_count": 1 if fx_conversion_failed else 0,
    }
    return entry, stats


def _build_live_bucket_targets(allocation: TargetAllocation) -> dict[str, dict[str, int]]:
    return {
        "Aktien": {
            "target_weight_bps": int(allocation.target_equities_bps or 0),
            "band_min_bps": int(allocation.band_equities_min_bps or 0),
            "band_max_bps": int(allocation.band_equities_max_bps or 0),
        },
        "Obligationen": {
            "target_weight_bps": int(allocation.target_bonds_bps or 0),
            "band_min_bps": int(allocation.band_bonds_min_bps or 0),
            "band_max_bps": int(allocation.band_bonds_max_bps or 0),
        },
        "Immobilien": {
            "target_weight_bps": int(allocation.target_real_estate_bps or 0),
            "band_min_bps": int(allocation.band_real_estate_min_bps or 0),
            "band_max_bps": int(allocation.band_real_estate_max_bps or 0),
        },
        "Alternative": {
            "target_weight_bps": int(allocation.target_alternatives_bps or 0),
            "band_min_bps": int(allocation.band_alternatives_min_bps or 0),
            "band_max_bps": int(allocation.band_alternatives_max_bps or 0),
        },
        "Liquiditaet": {
            "target_weight_bps": int(allocation.target_liquidity_bps or 0),
            "band_min_bps": int(allocation.band_liquidity_min_bps or 0),
            "band_max_bps": int(allocation.band_liquidity_max_bps or 0),
        },
    }


def _build_live_bucket_drifts(
    allocation: TargetAllocation,
    entries: list[dict],
    live_total_value_rappen: int,
) -> tuple[list[dict], list[str], int]:
    from services.portfolio_engine import _amount_from_weight_bps, _bps

    bucket_targets = _build_live_bucket_targets(allocation)
    bucket_current_values: defaultdict[str, int] = defaultdict(int)
    # H-310b: verlangte Betraege je Klasse (Zielbetraege des Laufs) -- beim
    # Punktband die Reserve in CHF (core.band_rule.fixed_reserve_in_band).
    bucket_run_targets: defaultdict[str, int] = defaultdict(int)
    for entry in entries:
        bucket_current_values[str(entry["asset_class"])] += int(entry["current_market_value_rappen"] or 0)
        bucket_run_targets[str(entry["asset_class"])] += max(0, int(entry.get("target_amount_rappen") or 0))

    bucket_drifts = []
    breached_asset_classes = []
    total_rebalance_abs_rappen = 0
    for asset_class in ("Aktien", "Obligationen", "Immobilien", "Alternative", "Liquiditaet"):
        config = bucket_targets[asset_class]
        current_value_rappen = int(bucket_current_values.get(asset_class) or 0)
        current_weight_bps = _bps(current_value_rappen, live_total_value_rappen)
        target_weight_bps = int(config["target_weight_bps"])
        target_market_value_rappen = _amount_from_weight_bps(live_total_value_rappen, target_weight_bps)
        rebalance_amount_rappen = target_market_value_rappen - current_value_rappen
        delta_weight_bps = current_weight_bps - target_weight_bps
        min_weight = int(config["band_min_bps"])
        max_weight = int(config["band_max_bps"])
        # KN3-B Nachtrag 2 (CTO): Band 0/0 = Obergrenze 0, nicht "keine Grenze"
        # (core/band_rule.py). Die Bandspalten der Soll-Allokation sind NOT NULL
        # mit CHECK min <= Ziel <= max; 0/0 heisst also immer Ziel 0 und ist eine
        # echte Grenze (z. B. Aktien bei Kapitalschutz), nie ein Platzhalter.
        breach_bps = band_breach_bps(current_weight_bps, min_weight, max_weight) or 0
        fixed_reserve_rappen = None
        if is_fixed_band(min_weight, max_weight) and bucket_run_targets.get(asset_class):
            # H-310b: dieselbe Regel wie der Depotcheck -- IST CHF gegen Reserve CHF.
            fixed_reserve_rappen = int(bucket_run_targets[asset_class])
            gap = fixed_reserve_breach_rappen(current_value_rappen, fixed_reserve_rappen) or 0
            breach_bps = max(1, _bps(gap, live_total_value_rappen)) if gap else 0
        breached = breach_bps > 0
        if breached:
            breached_asset_classes.append(asset_class)
        total_rebalance_abs_rappen += abs(rebalance_amount_rappen)
        bucket_drifts.append(
            {
                "asset_class": asset_class,
                "current_weight_bps": current_weight_bps,
                "target_weight_bps": target_weight_bps,
                "band_min_bps": min_weight,
                "band_max_bps": max_weight,
                "current_market_value_rappen": current_value_rappen,
                "target_market_value_rappen": target_market_value_rappen,
                "delta_weight_bps": delta_weight_bps,
                "rebalance_amount_rappen": rebalance_amount_rappen,
                "breached": breached,
                "breach_bps": breach_bps,
                "fixed_reserve_rappen": fixed_reserve_rappen,
            }
        )
    return bucket_drifts, breached_asset_classes, total_rebalance_abs_rappen


def _build_live_position_drifts(entries: list[dict], live_total_value_rappen: int) -> list[dict]:
    from services.portfolio_engine import _amount_from_weight_bps, _bps

    position_drifts = []
    for entry in entries:
        current_weight_bps = _bps(int(entry["current_market_value_rappen"] or 0), live_total_value_rappen)
        # HANDOFF-MATH-001: SOLL, IST und Delta auf DERSELBEN Live-Basis
        # (wie _build_live_bucket_drifts). Der Run-Betrag bleibt separat.
        # K-02 (H-282): die Weiterleitung kann den SOLL-Betrag fest vorgeben
        # (Produkte auf Basis ohne Reserve, Liquiditaet = Reserve); das
        # Zielgewicht ist dann dessen Anteil an derselben Basis.
        fixed_target = entry.get("basis_target_amount_rappen")
        if fixed_target is None:
            target_weight_bps = int(entry["target_weight_bps"] or 0)
            live_target_amount_rappen = _amount_from_weight_bps(live_total_value_rappen, target_weight_bps)
        else:
            live_target_amount_rappen = int(fixed_target)
            target_weight_bps = _bps(live_target_amount_rappen, live_total_value_rappen)
        rebalance_amount_rappen = live_target_amount_rappen - int(entry["current_market_value_rappen"] or 0)
        delta_weight_bps = current_weight_bps - target_weight_bps
        latest_price_available = entry["latest_price_rappen"] is not None or entry["reference_price_rappen"] is not None
        action_code, action_label = _rebalancing_action_meta(delta_weight_bps, rebalance_amount_rappen, latest_price_available)
        position_drifts.append(
            {
                **entry,
                "run_target_amount_rappen": entry["target_amount_rappen"],
                **({} if fixed_target is None else {
                    "run_target_weight_bps": entry["target_weight_bps"],
                    "target_weight_bps": target_weight_bps,
                }),
                "target_amount_rappen": live_target_amount_rappen,
                "current_weight_bps": current_weight_bps,
                "delta_weight_bps": delta_weight_bps,
                "rebalance_amount_rappen": rebalance_amount_rappen,
                "rebalance_action": action_label,
                "rebalance_action_code": action_code,
                "rebalance_action_label": action_label,
            }
        )
    return sorted(position_drifts, key=lambda item: abs(int(item["rebalance_amount_rappen"] or 0)), reverse=True)

# H285-16: Anlageklassen-Schluessel (Datenwert "Liquiditaet") in Texten an den
# Berater mit echtem Umlaut; der Schluessel selbst bleibt unveraendert.
_ASSET_CLASS_DISPLAY = {"Liquiditaet": "Liquidität"}


def asset_class_display(name: object) -> str:
    text = str(name or "")
    return _ASSET_CLASS_DISPLAY.get(text, text)


def _build_live_action_summary(bucket_drifts: list[dict]) -> list[str]:
    action_summary = []
    for bucket in sorted(bucket_drifts, key=lambda item: abs(int(item["rebalance_amount_rappen"] or 0)), reverse=True):
        if abs(int(bucket["rebalance_amount_rappen"] or 0)) < 5000:
            continue
        direction = "aufbauen" if int(bucket["rebalance_amount_rappen"]) > 0 else "reduzieren"
        amount_chf = int(round(abs(int(bucket["rebalance_amount_rappen"])) / 100))
        band_note = " / Band verletzt" if bucket["breached"] else ""
        action_summary.append(
            f"{asset_class_display(bucket['asset_class'])} {direction}: ca. CHF {amount_chf:,.0f}{band_note}".replace(",", "'")
        )
    if not action_summary:
        action_summary.append("Live-Bewertung liegt aktuell innerhalb der strategischen Zielbandbreiten.")
    return action_summary


def _external_live_entries(external_depots, *, fx_source, target_currency: str, run_isins: set,
                           today, bucket_labels: dict) -> dict:
    """H-306 AUD-DC-15: Titel ausserhalb der Empfehlung als Live-Zeilen (IST =
    Wert in Mandatswaehrung, SOLL 0) -- dieselbe Regel wie Depotcheck, Snapshot
    und Handelsliste (core.external_holdings_rule). Nicht bewertbare Titel
    bleiben draussen und werden gezaehlt (Basis dann unvollstaendig)."""
    depots = [(wp_id, raw) for wp_id, raw in (external_depots or ()) if raw]
    if not depots:
        return {"recorded": False, "entries": [], "total": 0, "unvalued": 0}
    target = str(target_currency or "CHF").upper().strip() or "CHF"
    valuation = external_rule.evaluate(
        depots, convert=external_rule.strict_converter(fx_source, target),
        exclude_isins=run_isins, today=str(today)[:10])
    entries = [{
        "id": item["id"], "product_id": None, "product_name": item["label"], "isin": item["isin"],
        "asset_class": bucket_labels.get(item["bucket"], str(item["asset_class"] or "")),
        "sub_asset_class": None, "target_weight_bps": 0, "target_amount_rappen": 0,
        "reference_price_date": None, "reference_price_rappen": None, "latest_price_date": None,
        "latest_price_rappen": None, "price_age_days": None, "price_is_fresh": None,
        "holding_present": True, "holding_source": "external", "holding_as_of_date": item["valuation_date"],
        "valuation_basis": external_rule.VALUATION_BASIS_EXTERNAL,
        "current_market_value_rappen": int(item["amount_base_rappen"]), "product_currency": item["currency"],
        "fx_converted": item["currency"] != target, "fx_conversion_failed": False,
        "holding_origin": external_rule.ORIGIN_EXTERNAL,
    } for item in valuation["items"] if item["status"] == external_rule.STATUS_OK]
    return {"recorded": bool(valuation["items"]), "entries": entries,
            "total": sum(e["current_market_value_rappen"] for e in entries), "unvalued": valuation["unvalued_count"]}


def build_live_rebalancing_payload(
    db: Session,
    allocation: TargetAllocation,
    run: RecommendationRun,
    advisory_wealth_rappen: int,
    positions: list[RecommendationPosition] | None = None,
    fx_source=None,
    target_currency: str = "CHF",
    external_depots=None,
) -> dict | None:
    """H-306 AUD-DC-15: mit ``external_depots`` (``(Id, Fremdtitel-JSON)`` der
    Beratungsdepots) umfasst die Basis das ganze Depot wie der Depotcheck:
    Fremdtitel mit IST = Wert und SOLL 0 (Aktion «Verkauf pruefen»), und ein
    Titel der Empfehlung ohne Bestand zaehlt bei erfasstem Depot 0 statt seines
    Zielbetrags (K3). Ohne den Parameter unveraendert (nur Empfehlungstitel)."""
    from services.portfolio_engine import BUCKET_LABELS, _amount_from_weight_bps

    recommendation_positions = positions or db.query(RecommendationPosition).filter(
        RecommendationPosition.run_id == run.id,
    ).order_by(RecommendationPosition.target_weight_bps.desc()).all()
    if not recommendation_positions:
        return None

    sources = _load_live_rebalancing_sources(db, run, recommendation_positions)
    if not sources:
        return None

    entries: list[dict] = []
    aggregate = {
        "current_total_value_rappen": 0,
        "missing_prices_count": 0,
        "stale_positions_count": 0,
        "priced_positions_count": 0,
        "as_of_dates": [],
        "recalibrated_positions_count": 0,
        "holding_positions_count": 0,
        "implied_positions_count": 0,
        "fx_converted_positions_count": 0,
        "fx_conversion_failed_count": 0,
    }

    for position in recommendation_positions:
        product = sources["products_by_id"].get(position.product_id)
        if not product:
            continue
        market_profile = resolve_market_profile(product)
        target_weight_bps = int(position.target_weight_bps or 0)
        target_amount_rappen = int(position.target_amount_rappen or 0)
        if target_amount_rappen <= 0:
            target_amount_rappen = _amount_from_weight_bps(advisory_wealth_rappen, target_weight_bps)
        holding = sources["holdings_by_position_id"].get(position.id) or sources["holdings_by_product_id"].get(position.product_id)
        latest_price = sources["latest_prices"].get(product.id)
        reference_price, reference_recalibrated = _aligned_reference_price(
            _stored_reference_price_for_position(position) or sources["reference_prices"].get(product.id),
            latest_price,
            market_profile.get("lookup_mode"),
        )
        entry, stats = _build_live_rebalancing_entry(
            position=position,
            product=product,
            holding=holding,
            latest_price=latest_price,
            reference_price=reference_price,
            reference_recalibrated=reference_recalibrated,
            target_amount_rappen=target_amount_rappen,
            target_weight_bps=target_weight_bps,
            stale_after_days=sources["stale_after_days"],
            today=sources["today"],
            fx_source=fx_source,
            target_currency=target_currency,
        )
        entries.append(entry)
        aggregate["current_total_value_rappen"] += stats["current_total_value_rappen"]
        aggregate["missing_prices_count"] += stats["missing_prices_count"]
        aggregate["stale_positions_count"] += stats["stale_positions_count"]
        aggregate["priced_positions_count"] += stats["priced_positions_count"]
        aggregate["as_of_dates"].extend(stats["as_of_dates"])
        aggregate["recalibrated_positions_count"] += stats["recalibrated_positions_count"]
        aggregate["fx_converted_positions_count"] += stats["fx_converted_positions_count"]
        aggregate["fx_conversion_failed_count"] += stats["fx_conversion_failed_count"]
        aggregate["holding_positions_count"] += stats["holding_positions_count"]
        aggregate["implied_positions_count"] += stats["implied_positions_count"]

    external = _external_live_entries(
        external_depots, fx_source=fx_source, target_currency=target_currency, today=sources["today"],
        run_isins={str(p.isin) for p in sources["products_by_id"].values() if getattr(p, "isin", None)},
        bucket_labels=BUCKET_LABELS)
    if external["recorded"]:
        for entry in entries:  # K3: erfasstes Depot -- ohne Bestand IST 0, nie der Zielbetrag
            if not entry["holding_present"]:
                aggregate["current_total_value_rappen"] -= int(entry["current_market_value_rappen"] or 0)
                entry.update(current_market_value_rappen=0, valuation_basis="not_held")
        entries.extend(external["entries"])
        aggregate["current_total_value_rappen"] += external["total"]
    live_total_value_rappen = aggregate["current_total_value_rappen"] or max(
        advisory_wealth_rappen,
        sum(int(item["target_amount_rappen"] or 0) for item in entries),
    )
    if live_total_value_rappen <= 0:
        return None

    bucket_drifts, breached_asset_classes, total_rebalance_abs_rappen = _build_live_bucket_drifts(
        allocation=allocation,
        entries=entries,
        live_total_value_rappen=live_total_value_rappen,
    )
    position_drifts = [
        {**e, "rebalance_action_code": external_rule.ACTION_REVIEW, "rebalance_action": external_rule.ACTION_REVIEW_LABEL,
         "rebalance_action_label": external_rule.ACTION_REVIEW_LABEL}
        if e.get("holding_origin") == external_rule.ORIGIN_EXTERNAL else e
        for e in _build_live_position_drifts(entries, live_total_value_rappen)
    ]
    action_summary = _build_live_action_summary(bucket_drifts)

    return {
        "as_of_date": max(aggregate["as_of_dates"]) if aggregate["as_of_dates"] else None,
        "reference_anchor_date": str(run.created_at or "")[:10] or None,
        "methodology": (
            f"Echte Bestandsbasis fuer {aggregate['holding_positions_count']} Position(en); "
            f"{aggregate['implied_positions_count']} Position(en) weiterhin implizit aus Zielbetrag und Referenzpreis zum Run-Zeitpunkt. "
            "Live-Werte aus dem letzten verfuegbaren Preis-Snapshot."
        ) + (" Referenzanker wurden fuer einzelne Proxy-/Synthetic-Positionen auf das aktuelle Preisregime rekalibriert." if aggregate["recalibrated_positions_count"] else "")
        + (f" {aggregate['fx_converted_positions_count']} Position(en) mit Fremdwaehrungs-Kursen wurden auf {target_currency} umgerechnet." if aggregate["fx_converted_positions_count"] else "")
        + (
            f" ACHTUNG: fuer {aggregate['fx_conversion_failed_count']} Position(en) konnte der "
            f"Fremdwaehrungs-Kurs nicht auf {target_currency} umgerechnet werden (Waehrungspaar "
            "nicht unterstuetzt) -- diese Positionen werden als 'Preis fehlt' statt mit falschem "
            "Marktwert ausgewiesen."
            if aggregate["fx_conversion_failed_count"]
            else ""
        ),
        "live_total_value_rappen": live_total_value_rappen,
        "priced_positions_count": aggregate["priced_positions_count"],
        "stale_positions_count": aggregate["stale_positions_count"],
        "missing_prices_count": aggregate["missing_prices_count"],
        "holding_positions_count": aggregate["holding_positions_count"],
        "implied_positions_count": aggregate["implied_positions_count"],
        "turnover_required_rappen": int(round(total_rebalance_abs_rappen / 2)),
        # H-306 AUD-DC-15: Fremdtitel in der Basis (Anzahl, Wert) und nicht
        # bewertbare Fremdtitel (> 0 = Basis unvollstaendig, keine Aussage ueber das ganze Depot).
        "external_positions_count": len(external["entries"]),
        "external_total_value_rappen": external["total"],
        "external_unvalued_count": external["unvalued"],
        "breached_asset_classes": breached_asset_classes,
        "action_summary": action_summary,
        "market_data_quality": sources["market_data_quality"],
        "recalibrated_positions_count": aggregate["recalibrated_positions_count"],
        "fx_converted_positions_count": aggregate["fx_converted_positions_count"],
        "fx_conversion_failed_count": aggregate["fx_conversion_failed_count"],
        "bucket_drifts": bucket_drifts,
        "position_drifts": position_drifts,
        # CIO-Entscheid 2026-10-28 (a): Bestaende aus frueheren Laeufen, die im
        # aktuellen Lauf fehlen -- die Handelsliste sperrt (fail-closed).
        "holdings_not_carried_over": holdings_not_carried_over(db, run.mandate_id),
    }


# CURRENT_RUN_STATUSES: aus core.holdings_rule (KN5 / N-917R4-03, eine Regel).


def current_run_holdings(db: Session, mandate_id: str) -> tuple[RecommendationRun | None, list[RecommendationHolding]]:
    """Juengster nicht abgeloester Lauf des Mandats und seine Holdings.

    ``result_status`` kennt 'Draft', 'Final', 'Rejected', 'Superseded'
    (CHECK im Bootstrap-Schema); 'Superseded' setzt die Finalisierung fuer
    jeden frueheren Final-Lauf (routers/review.py::finalize_recommendation).
    Quelle sind nur 'Draft'/'Final'. Je Position zaehlt die erste nicht
    geloeschte Holding nach ``holding_selection_order`` (A1205e A2; dieselbe,
    die ``upsert_position_holding`` bearbeitet).
    """
    # KN5 / N-917R4-03: Holdings-Lauf nach der gemeinsamen Regel
    # (core.holdings_rule.select_valuation_runs, wie Depotcheck).
    run = select_valuation_runs(db.query(RecommendationRun).filter(
        RecommendationRun.mandate_id == mandate_id,
        RecommendationRun.result_status.in_(CURRENT_RUN_STATUSES),
    ).order_by(RecommendationRun.created_at.desc(), RecommendationRun.id.desc()).all())[1]
    if run is None:
        return None, []
    rows = db.query(RecommendationHolding).filter(
        RecommendationHolding.run_id == run.id,
        RecommendationHolding.deleted_at.is_(None),
    ).order_by(
        RecommendationHolding.recommendation_position_id.asc(),
        RecommendationHolding.id.asc(),
    ).all()
    by_position: dict[str, list[RecommendationHolding]] = {}
    for row in rows:
        by_position.setdefault(row.recommendation_position_id, []).append(row)
    return run, [holding_selection_order(items)[0] for items in by_position.values()]


def holdings_not_carried_over(db: Session, mandate_id: str) -> list[dict]:
    """CIO-Entscheid 2026-10-28 (a): Bestaende aus frueheren Laeufen, deren
    Produkt im aktuellen Lauf weder als Holding noch als Position erfasst ist.

    Massgeblich je Produkt ist die Holding des juengsten frueheren Laufs mit
    einer Holding dieses Produkts, dort die erste nach
    ``holding_selection_order`` (A1205e A2: Inhalt und Kennung statt
    ``updated_at``); eine geloeschte Holding oder Menge/Wert 0 gilt als nicht
    gehalten. Jeder Treffer macht
    die IST-Bewertung unvollstaendig, bis der Bestand im aktuellen Lauf
    erfasst oder dort als verkauft (Menge 0) bestaetigt ist -- es wird nichts
    automatisch uebernommen.
    """
    run, run_holdings = current_run_holdings(db, mandate_id)
    if run is None:
        return []
    current_products = {row.product_id for row in run_holdings}
    current_products |= {
        product_id for (product_id,) in db.query(RecommendationPosition.product_id).filter(
            RecommendationPosition.run_id == run.id,
        ).all()
    }
    rows = db.query(RecommendationHolding, RecommendationRun.created_at).join(
        RecommendationRun, RecommendationRun.id == RecommendationHolding.run_id,
    ).filter(
        RecommendationRun.mandate_id == mandate_id,
        RecommendationRun.id != run.id,
    ).order_by(
        RecommendationHolding.product_id.asc(),
        RecommendationRun.created_at.desc(),
        RecommendationRun.id.desc(),
        RecommendationHolding.id.asc(),
    ).all()
    candidates: dict[str, list[RecommendationHolding]] = {}
    for holding, _created_at in rows:
        items = candidates.setdefault(holding.product_id, [])
        if not items or items[0].run_id == holding.run_id:  # nur der juengste fruehere Lauf
            items.append(holding)
    latest = {product_id: holding_selection_order(items)[0] for product_id, items in candidates.items()}
    missing_ids = sorted(
        product_id for product_id, holding in latest.items()
        if product_id not in current_products
        and holding.deleted_at is None
        and (int(holding.units_milli or 0) > 0 or int(holding.market_value_rappen or 0) > 0)
    )
    if not missing_ids:
        return []
    products = {p.id: p for p in db.query(Product).filter(Product.id.in_(missing_ids)).all()}
    return [
        {
            "product_id": product_id,
            "isin": str(getattr(products.get(product_id), "isin", "") or "") or None,
            "product_name": str(getattr(products.get(product_id), "product_name", "") or "") or None,
            "holding_id": latest[product_id].id,
            "run_id": latest[product_id].run_id,
        }
        for product_id in missing_ids
    ]


def value_mandate_holdings(
    db: Session,
    mandate_id: str,
    *,
    fx_source,
    target_currency: str = "CHF",
) -> dict:
    """DEPOT-E2E-STRESS-001 Option 2: bewertet den erfassten Depotbestand des
    Mandats.

    Quelle (Red-Team 2026-10-28, CIO-Entscheid): ausschliesslich die Holdings
    des juengsten nicht abgeloesten Laufs (``current_run_holdings``); es wird
    nicht ueber Laeufe gemischt, abgeloeste Laeufe sind nie Quelle.

    Gleiche Regeln wie ``_build_live_rebalancing_entry``: Wert = Stueckzahl x
    letzter Marktpreis aus PriceHistory, Preis in ``product.currency`` und via
    ``_convert_price_rappen_to_target_currency`` auf ``target_currency``
    umgerechnet, Frische gegen ``summarize_price_quality().stale_after_days``.
    Liefert dieselben Coverage-Aggregate wie ``build_live_rebalancing_payload``
    (fuer ``assert_holdings_valuation_complete``) plus
    ``missing_units_count``, ``missing_product_count`` und
    ``missing_as_of_count``. Eine Position ohne Stueckzahl, Preis oder FX
    erhaelt ``current_market_value_rappen=None`` -- es wird nie ein Wert
    angenommen. ``as_of_date`` ist der AELTESTE Bestandsstichtag (``None``,
    sobald eine Position keinen Stichtag hat).
    """
    run, run_holdings = current_run_holdings(db, mandate_id)
    holdings = [
        row for row in run_holdings
        if int(row.units_milli or 0) > 0 or int(row.market_value_rappen or 0) > 0
    ]
    product_ids = sorted({row.product_id for row in holdings})
    products = {
        product.id: product
        for product in db.query(Product).filter(Product.id.in_(product_ids)).all()
    } if product_ids else {}
    quality = summarize_price_quality(db, product_ids) if product_ids else {}
    stale_after_days = int(quality.get("stale_after_days") or 5)
    latest_prices = latest_price_snapshot(db, product_ids) if product_ids else {}
    today = date.today()
    target = str(target_currency or "CHF").upper().strip() or "CHF"

    counts = {
        "holding_positions_count": len(holdings),
        "implied_positions_count": 0,
        "missing_prices_count": 0,
        "stale_positions_count": 0,
        "fx_conversion_failed_count": 0,
        "missing_units_count": 0,
        "missing_product_count": 0,
        "missing_as_of_count": 0,
    }
    positions: list[dict] = []
    for holding in holdings:
        product = products.get(holding.product_id)
        units_milli = int(holding.units_milli or 0) or None
        latest = latest_prices.get(holding.product_id)
        price_rappen = int(latest.price_rappen or 0) if latest else None
        price_exact = Fraction(price_rappen) if price_rappen is not None else None
        fx_failed = False
        fx_converted = False
        if product is None:
            counts["missing_product_count"] += 1
        else:
            # K-04: Wert aus exaktem Preis, Preis nur zur Anzeige gerundet.
            price_exact, fx_failed = _convert_price_exact(
                price_rappen, product.currency, fx_source, target,
            )
            price_rappen = _display_price_rappen(price_exact)
            fx_converted = bool(
                fx_source is not None and not fx_failed
                and str(product.currency or "CHF").upper().strip() != target
            )
        price_date = parse_iso_date(latest.price_date) if latest else None
        price_is_fresh = bool(price_date and (today - price_date).days <= stale_after_days)
        if latest is None:
            counts["missing_prices_count"] += 1
        elif not price_is_fresh:
            counts["stale_positions_count"] += 1
        if fx_failed:
            counts["fx_conversion_failed_count"] += 1
        if units_milli is None:
            counts["missing_units_count"] += 1
        if not str(holding.as_of_date or "").strip():
            counts["missing_as_of_count"] += 1
        value = (
            _value_from_units_milli(units_milli, price_exact)
            if units_milli and price_rappen and not fx_failed and product is not None
            else None
        )
        positions.append({
            "holding_id": holding.id,
            "product_id": holding.product_id,
            "product_currency": str(getattr(product, "currency", "") or "").upper().strip() or None,
            "holding_as_of_date": str(holding.as_of_date or "").strip() or None,
            "units_milli": units_milli,
            "latest_price_rappen": price_rappen,
            "latest_price_date": latest.price_date if latest else None,
            "price_is_fresh": price_is_fresh if latest else None,
            "fx_converted": fx_converted,
            "fx_conversion_failed": fx_failed,
            "valuation_basis": "actual_holding_units" if units_milli else "holding_market_value_only",
            "current_market_value_rappen": value,
        })
    dates = [p["holding_as_of_date"] for p in positions]
    return {
        **counts,
        "as_of_date": min(dates) if dates and all(dates) else None,
        "source_run_id": getattr(run, "id", None),
        "holdings_not_carried_over": holdings_not_carried_over(db, mandate_id),
        "target_currency": target,
        "positions": positions,
    }
