"""Sprint U-P17 (2026-05-21): Strategie-Backtest auf Annual-Returns.

Wendet die SOLL-Strategie (TargetAllocation Bucket-Gewichte) eines Mandates
auf die historischen Jahresrenditen pro Asset-Klasse an
(asset_class_annual_returns) und liefert einen Asset-Manager-Backtest:
Wealth-Index-Pfad, CAGR, Volatilität, Sharpe, Max-Drawdown, Best/Worst-Year
und Win-Rate.

Zwei Modi werden parallel geliefert:
1. Mit jährlichem Rebalancing zur SOLL-Quote (klassischer Asset-Manager-
   Backtest: Jahresende → zurück zu Soll-Gewichten).
2. Buy-and-Hold ohne Rebalancing — Initial-Allokation einmal investiert,
   die Bucket-Werte driften mit ihren individuellen Renditen.

Optional zusätzlich ein Benchmark-Mix (z.B. 100% Aktien oder 60/40) mit
identischer Methode und Zeitraum.

KEINE Cashflows, KEINE Spar-/Bezugspläne — der Backtest zeigt die reine
Strategie-Performance auf einem fixen Initial-Kapital. Der Initial-Wert
ist `advisory_wealth_at_generation_rappen` aus der aktiven
TargetAllocation; Fallback: aktuelle Beratungsvermögen-Summe.

Wechselwirkungen:
- U-P14 admin/system/annual-returns als Datenquelle.
- U-P10 TargetAllocation als SOLL-Quelle.
- Read-only Service: keine DB-Mutation, kein Audit-Log.

Granularität: jährlich. Daily-Auflösung kommt mit U-P11 (Marktdaten-
Pipeline) — dieselbe Endpoint-Signatur, dann nur intern andere Datenquelle.
"""
from __future__ import annotations

import math
import sys
from bisect import bisect_right
from dataclasses import asdict, dataclass, field, replace
from typing import Any, Iterable, Mapping

from sqlalchemy import or_
from sqlalchemy.orm import Session

from datetime import date as Date

from core.customer_terms import drawdown_label, required_notices
from core.presentation_rounding import format_bps_as_pct
from core.evidence import SCHEME_V1_STR_DEFAULT, evidence_hash
from core.reason_codes import DomainError, ReasonCode
from core.risk_parameter_set import ReferenceDataPackageMissing
from models.allocation import TargetAllocation
from models.mandates import Mandate
from models.snapshots import AssetClassAnnualReturn, AssetClassFxHistory, AssetClassPriceHistory
from models.wealth import WealthPosition


BUCKETS = ("equities", "bonds", "real_estate", "alternatives", "liquidity")

# Annual-Returns-Tabelle nutzt deutsche Asset-Klassen-Namen; Engine + UI
# verwenden englische Bucket-Keys.
ASSET_CLASS_DE_TO_EN: dict[str, str] = {
    "Aktien": "equities",
    "Obligationen": "bonds",
    "Immobilien": "real_estate",
    "Alternative": "alternatives",
    "Liquiditaet": "liquidity",
}
ASSET_CLASS_EN_TO_DE: dict[str, str] = {v: k for k, v in ASSET_CLASS_DE_TO_EN.items()}

BUCKET_LABELS_DE = {
    "equities": "Aktien",
    "bonds": "Obligationen",
    "real_estate": "Immobilien",
    "alternatives": "Alternative Anlagen",
    "liquidity": "Liquidität",
}


# ---------------------------------------------------------------------------
# Datenquelle
# ---------------------------------------------------------------------------


def load_annual_returns_matrix(
    db: Session, *, production_mode: bool | None = None,
) -> dict[int, dict[str, int]]:
    """Lädt die annual_returns-Tabelle und liefert {year: {bucket_en: bps}}.

    Nur Jahre, in denen ALLE 5 Asset-Klassen gepflegt sind, werden
    zurückgegeben. Unvollständige Jahre würden Phantom-Returns auf 0
    bedeuten und das Bild verzerren.

    Phase 3 Sub-Asset (2026-06-09): Filter sub_asset_class IS NULL, damit
    Top-Level-Aggregate getrennt von Sub-Asset-Returns bleiben.

    N-935R-03 (ROL-b): in Produktion/EXE zaehlen Zeilen mit ``source='seed'``
    (Start-Seeding des Quellbetriebs, keine freigegebenen Daten) nie -- auch
    nicht aus einer uebernommenen Bestands-DB.
    """
    if production_mode is None:
        production_mode = bool(getattr(sys, "frozen", False))
    query = db.query(AssetClassAnnualReturn).filter(AssetClassAnnualReturn.sub_asset_class.is_(None))
    if production_mode:
        query = query.filter(_released_annual_return_source())
    rows = query.order_by(AssetClassAnnualReturn.year, AssetClassAnnualReturn.asset_class).all()
    by_year: dict[int, dict[str, int]] = {}
    for row in rows:
        bucket_en = ASSET_CLASS_DE_TO_EN.get(str(row.asset_class or "").strip())
        if not bucket_en:
            continue
        try:
            year = int(row.year)
            bps = int(row.return_bps)
        except (TypeError, ValueError):
            continue
        by_year.setdefault(year, {})[bucket_en] = bps
    # Filter: nur vollständige Jahre (alle 5 Buckets vorhanden)
    complete = {
        y: m
        for y, m in by_year.items()
        if all(b in m for b in BUCKETS)
    }
    # N-935-05 (H-187): in Produktion bzw. der gepackten EXE gibt es kein
    # Start-Seeding der Jahresrenditen; ohne freigegebene Daten typisierte
    # Ablehnung (REFERENCE_DATA_PACKAGE_MISSING, 409) statt eines leeren Backtests.
    # ``production_mode`` reicht der Aufrufer herein (``settings.production_mode``);
    # ohne Angabe gilt die gepackte EXE (``sys.frozen``) immer als Produktion.
    if not complete and production_mode:
        raise ReferenceDataPackageMissing(
            "Es fehlen freigegebene historische Jahresrenditen (Backtest). Die installierte "
            "Version legt keine Referenzdaten automatisch an; sie kommen nur aus einem "
            "freigegebenen Paket."
        )
    return complete


# ---------------------------------------------------------------------------
# Phase 3 Sub-Asset-Sprint (2026-06-09)
# ---------------------------------------------------------------------------


SEED_ANNUAL_RETURN_SOURCE = "seed"


def _released_annual_return_source():
    """N-935R-03: Filter "nicht aus dem Start-Seeding" (NULL-Quelle zaehlt
    als nicht geseedet, wie bisher manuell erfasste Zeilen)."""
    return (AssetClassAnnualReturn.source.is_(None)) | (AssetClassAnnualReturn.source != SEED_ANNUAL_RETURN_SOURCE)


def load_sub_asset_annual_returns_matrix(
    db: Session, *, production_mode: bool | None = None,
) -> dict[int, dict[str, int]]:
    """Laedt Sub-Asset-Annual-Returns -> {year: {sub_asset_key: bps}}.

    Im Unterschied zu load_annual_returns_matrix:
    - Filter sub_asset_class IS NOT NULL
    - Liefert ALLE Jahre/Sub-Assets (kein 'vollstaendigkeits'-Filter, weil
      Sub-Asset-Verfuegbarkeit historisch unterschiedlich ist - SMI ab
      1988, EM ab 1988, Bonds ab 2007 etc.)
    - Caller (compute_sub_asset_portfolio_returns) entscheidet pro
      Benchmark welche Sub-Assets gebraucht sind und welche Jahre nutzbar.
    - N-935R-03: in Produktion/EXE ohne ``source='seed'``-Zeilen.
    """
    if production_mode is None:
        production_mode = bool(getattr(sys, "frozen", False))
    query = db.query(AssetClassAnnualReturn).filter(AssetClassAnnualReturn.sub_asset_class.isnot(None))
    if production_mode:
        query = query.filter(_released_annual_return_source())
    rows = query.order_by(AssetClassAnnualReturn.year, AssetClassAnnualReturn.sub_asset_class).all()
    by_year: dict[int, dict[str, int]] = {}
    for row in rows:
        sub_key = str(row.sub_asset_class or "").strip()
        if not sub_key:
            continue
        try:
            year = int(row.year)
            bps = int(row.return_bps)
        except (TypeError, ValueError):
            continue
        by_year.setdefault(year, {})[sub_key] = bps
    return by_year


def _years_with_all_sub_assets(
    matrix: Mapping[int, Mapping[str, int]],
    required_sub_keys: Iterable[str],
) -> list[int]:
    """Jahre in denen ALLE benoetigten Sub-Assets gepflegt sind."""
    needed = set(required_sub_keys)
    return sorted(
        y for y, m in matrix.items() if needed.issubset(set(m.keys()))
    )


def _normalize_sub_asset_weights(
    sub_weights_bps: Mapping[str, int] | None,
) -> dict[str, int] | None:
    """Normalisiert Sub-Asset-Weights auf Summe 10000bps.

    None / leeres Dict / Summe<=0 -> None (kein Benchmark).
    Negative Werte werden zu 0 geklemmt. Korrektur fuer Round-Off geht
    auf den ersten Schluessel mit positivem Gewicht.
    """
    if not sub_weights_bps:
        return None
    raw = {k: max(0, int(v or 0)) for k, v in sub_weights_bps.items()}
    total = sum(raw.values())
    if total <= 0:
        return None
    if total == 10000:
        return raw
    scaled: dict[str, int] = {}
    allocated = 0
    for k, v in raw.items():
        share = v / total
        scaled[k] = int(round(share * 10000))
        allocated += scaled[k]
    diff = 10000 - allocated
    if diff != 0:
        # Korrektur auf ersten Schluessel mit positivem Gewicht
        for k in scaled:
            if scaled[k] > 0:
                scaled[k] += diff
                break
    return scaled


def compound_sub_asset_wealth_path(
    initial_value_rappen: int,
    sub_weights_bps: Mapping[str, int],
    years_returns: list[tuple[int, Mapping[str, int]]],
    *,
    rebalance: bool,
    fee_bps_per_year: int = 0,
) -> dict:
    """Sub-Asset-Variante von compound_wealth_path.

    Strukturell identisch, aber arbeitet mit beliebigen Sub-Asset-Keys
    statt der fixen 5 Top-Level-BUCKETS. Round-Off-Korrektur geht auf den
    ersten Sub-Asset-Key mit positivem Gewicht.

    sub_weights_bps muss auf 10000 normalisiert sein (siehe
    _normalize_sub_asset_weights).
    """
    initial_value_rappen = int(initial_value_rappen)
    keys = tuple(sub_weights_bps.keys())
    if not keys:
        raise ValueError("sub_weights_bps darf nicht leer sein.")
    total_weight = sum(int(sub_weights_bps.get(k, 0) or 0) for k in keys)
    if total_weight <= 0:
        raise ValueError("Sub-Asset-Gewichte summieren auf 0.")

    sub_values: dict[str, float] = {}
    allocated = 0
    first_positive_key = next((k for k in keys if int(sub_weights_bps.get(k, 0) or 0) > 0), keys[0])
    for k in keys:
        share = int(sub_weights_bps.get(k, 0) or 0) / total_weight
        amount = int(round(initial_value_rappen * share))
        sub_values[k] = float(amount)
        allocated += amount
    sub_values[first_positive_key] += float(initial_value_rappen - allocated)

    wealth_path: list[tuple[int, int]] = []
    annual_returns_bps: list[int] = []
    sub_path: list[dict] = []

    start_label = (years_returns[0][0] - 1) if years_returns else None
    initial_total = int(round(sum(sub_values.values())))
    wealth_path.append((start_label if start_label is not None else 0, initial_total))
    sub_path.append({"year": start_label, **{k: int(round(sub_values[k])) for k in keys}})

    fee_bps_clamped = max(0, min(int(fee_bps_per_year or 0), 10000))
    fee_factor = 1.0 - (fee_bps_clamped / 10000.0)

    for year, ret_map in years_returns:
        prev_total = sum(sub_values.values())
        if prev_total <= 0:
            annual_returns_bps.append(0)
            wealth_path.append((year, 0))
            sub_path.append({"year": year, **{k: 0 for k in keys}})
            continue

        new_values = {
            k: sub_values[k] * (1.0 + float(ret_map.get(k, 0) or 0) / 10000.0)
            for k in keys
        }
        if fee_factor != 1.0:
            new_values = {k: v * fee_factor for k, v in new_values.items()}
        new_total = sum(new_values.values())
        portfolio_ret = (new_total - prev_total) / prev_total
        annual_returns_bps.append(int(round(portfolio_ret * 10000)))

        if rebalance:
            sub_values = {}
            allocated_f = 0.0
            for k in keys:
                share = int(sub_weights_bps.get(k, 0) or 0) / total_weight
                sub_values[k] = new_total * share
                allocated_f += sub_values[k]
            sub_values[first_positive_key] += new_total - allocated_f
        else:
            sub_values = new_values

        total_int = int(round(sum(sub_values.values())))
        wealth_path.append((year, total_int))
        sub_path.append({"year": year, **{k: int(round(sub_values[k])) for k in keys}})

    return {
        "start_year_label": start_label,
        "wealth_path_rappen": wealth_path,
        "annual_returns_bps": annual_returns_bps,
        "sub_path_rappen": sub_path,
        "fee_bps_per_year": fee_bps_clamped,
        "sub_asset_keys": list(keys),
    }


def _years_in_range(
    matrix: Mapping[int, Mapping[str, int]],
    start_year: int | None,
    end_year: int | None,
) -> list[int]:
    if not matrix:
        return []
    years = sorted(matrix.keys())
    if start_year is not None:
        years = [y for y in years if y >= int(start_year)]
    if end_year is not None:
        years = [y for y in years if y <= int(end_year)]
    return years


# ---------------------------------------------------------------------------
# Berechnung der Pfade
# ---------------------------------------------------------------------------


def compound_wealth_path(
    initial_value_rappen: int,
    weights_bps: Mapping[str, int],
    years_returns: list[tuple[int, Mapping[str, int]]],
    *,
    rebalance: bool,
    fee_bps_per_year: int = 0,
) -> dict:
    """Berechnet Wealth-Index-Pfad + jährliche Portfolio-Renditen.

    Args:
        initial_value_rappen: Startkapital in Rappen (Beratungsvermögen)
        weights_bps: Soll-Gewichte (must sum to 10000)
        years_returns: aufsteigend sortiert [(year, {bucket: bps}), ...]
        rebalance: True = jährlich auf Soll-Gewichte zurücksetzen.
            False = passive Drift, Bucket-Werte werden einzeln aufgezinst.
        fee_bps_per_year: Bug-#8a (2026-06-07). Jährliche Gesamtkosten in bps
            (TER + Beratungs-/Depotgebühren). 0 = brutto. Modell:
            r_net = (1 + r_gross) * (1 - fee_bps/10000) - 1
            (geometrische Abzugs-Form, Standard für Performance-Reporting).

    Returns:
        {
            "start_year_label": int | None — z.B. years[0]-1 (Jahr VOR
                erster Performance), oder years[0] wenn keine Jahre da
            "wealth_path_rappen": [(year, total_rappen), ...] inkl. Start
            "annual_returns_bps": [bps, ...] pro Jahr (NACH fee_bps)
            "bucket_path_rappen": [{year, bucket: value}, ...] inkl. Start
            "fee_bps_per_year": int — fuer Audit-Trail
        }
    """
    initial_value_rappen = int(initial_value_rappen)
    total_weight = sum(int(weights_bps.get(b, 0) or 0) for b in BUCKETS)
    if total_weight <= 0:
        raise ValueError("Bucket-Gewichte summieren auf 0 — Backtest unmöglich.")

    # Initial-Bucket-Werte (gerundet auf Rappen). Round-Off geht auf liquidity.
    bucket_values: dict[str, float] = {}
    allocated = 0
    for b in BUCKETS:
        share = (int(weights_bps.get(b, 0) or 0) / total_weight)
        amount = int(round(initial_value_rappen * share))
        bucket_values[b] = float(amount)
        allocated += amount
    # Korrigiere Rundungsdifferenz
    bucket_values["liquidity"] += float(initial_value_rappen - allocated)

    wealth_path: list[tuple[int, int]] = []
    annual_returns_bps: list[int] = []
    bucket_path: list[dict] = []

    start_label = (years_returns[0][0] - 1) if years_returns else None
    initial_total = int(round(sum(bucket_values.values())))
    wealth_path.append((start_label if start_label is not None else 0, initial_total))
    bucket_path.append({"year": start_label, **{b: int(round(bucket_values[b])) for b in BUCKETS}})

    # Bug-#8a (2026-06-07): Gebuehrenfaktor pro Jahr clampen, damit absurde
    # Eingaben (negativ oder >100%) die Pfade nicht zerstoeren.
    fee_bps_clamped = max(0, min(int(fee_bps_per_year or 0), 10000))
    fee_factor = 1.0 - (fee_bps_clamped / 10000.0)

    for year, ret_map in years_returns:
        prev_total = sum(bucket_values.values())
        if prev_total <= 0:
            # Totalverlust-Pfad: alle Werte 0
            annual_returns_bps.append(0)
            wealth_path.append((year, 0))
            bucket_path.append({"year": year, **{b: 0 for b in BUCKETS}})
            continue

        # Anwenden der Bucket-Returns
        new_values = {
            b: bucket_values[b] * (1.0 + float(ret_map.get(b, 0) or 0) / 10000.0)
            for b in BUCKETS
        }
        # Bug-#8a: Jahres-Fee proportional auf alle Buckets anwenden (TER
        # wirkt am NAV, nicht selektiv auf einzelne Klassen).
        if fee_factor != 1.0:
            new_values = {b: v * fee_factor for b, v in new_values.items()}
        new_total = sum(new_values.values())
        portfolio_ret = (new_total - prev_total) / prev_total
        annual_returns_bps.append(int(round(portfolio_ret * 10000)))

        if rebalance:
            # Reset Bucket-Werte auf Soll-Gewichte des neuen Total-Wealth
            bucket_values = {}
            allocated_f = 0.0
            for b in BUCKETS:
                share = int(weights_bps.get(b, 0) or 0) / total_weight
                bucket_values[b] = new_total * share
                allocated_f += bucket_values[b]
            # mini-Korrektur für float-drift auf liquidity
            bucket_values["liquidity"] += new_total - allocated_f
        else:
            bucket_values = new_values

        total_int = int(round(sum(bucket_values.values())))
        wealth_path.append((year, total_int))
        bucket_path.append({"year": year, **{b: int(round(bucket_values[b])) for b in BUCKETS}})

    return {
        "start_year_label": start_label,
        "wealth_path_rappen": wealth_path,
        "annual_returns_bps": annual_returns_bps,
        "bucket_path_rappen": bucket_path,
        "fee_bps_per_year": fee_bps_clamped,
    }


# ---------------------------------------------------------------------------
# Metriken
# ---------------------------------------------------------------------------


def _sharpe_x100(cagr_bps: int, vol_bps: int, risk_free_bps: int | None) -> int | None:
    """Sharpe x100; None ohne risikofreien Satz (K-25a), 0 ohne Streuung."""
    if risk_free_bps is None:
        return None
    if vol_bps <= 0:
        return 0
    return int(round((cagr_bps - int(risk_free_bps)) / vol_bps * 100))


def compute_metrics(
    wealth_path_rappen: list[tuple[int, int]],
    annual_returns_bps: list[int],
    *,
    risk_free_bps: int | None,
) -> dict:
    """Klassische Asset-Manager-Backtest-Metriken.

    Args:
        wealth_path_rappen: [(year, total_rappen), ...] inkl. Startwert
            (also len == n_years + 1)
        annual_returns_bps: jährliche Portfolio-Returns in bps
            (len == n_years)
        risk_free_bps: Annualisierte risikolose Rate für Sharpe (K-25a:
            Liquiditätsrendite der wirksamen CMA, kein Festwert). None =
            kein Satz verfügbar -> sharpe_x100 ist None (keine Sharpe-Ratio).

    Returns:
        Alle Werte als Integer (bps oder x100 wo dezimale Präzision nötig):
        cagr_bps, vol_bps, sharpe_x100, max_drawdown_bps, best_year_bps,
        best_year_label, worst_year_bps, worst_year_label, win_rate_x100,
        total_return_bps, start_value_rappen, end_value_rappen,
        years_count, positive_years, negative_years
    """
    if not wealth_path_rappen or not annual_returns_bps:
        return {
            "cagr_bps": 0, "vol_bps": 0, "sharpe_x100": 0,
            "max_drawdown_bps": 0, "best_year_bps": 0,
            "best_year_label": None, "worst_year_bps": 0, "worst_year_label": None,
            "win_rate_x100": 0, "total_return_bps": 0,
            "start_value_rappen": 0, "end_value_rappen": 0,
            "years_count": 0, "positive_years": 0, "negative_years": 0,
        }

    start_value = int(wealth_path_rappen[0][1])
    end_value = int(wealth_path_rappen[-1][1])
    n_years = len(annual_returns_bps)

    # CAGR — Compound Annual Growth Rate
    if start_value > 0 and end_value > 0 and n_years > 0:
        cagr = (end_value / start_value) ** (1.0 / n_years) - 1.0
        cagr_bps = int(round(cagr * 10000))
    else:
        cagr_bps = 0

    # Annualisierte Volatilität — Stichproben-StdDev der jährlichen Returns
    if n_years >= 2:
        mean = sum(annual_returns_bps) / n_years
        var = sum((r - mean) ** 2 for r in annual_returns_bps) / (n_years - 1)
        vol = math.sqrt(var)
        vol_bps = int(round(vol))
    else:
        vol_bps = 0

    # Sharpe (annualisiert); ohne risikofreien Satz keine Kennzahl (K-25a).
    sharpe_x100 = _sharpe_x100(cagr_bps, vol_bps, risk_free_bps)

    # Max-Drawdown über den Wealth-Pfad
    peak = 0
    max_dd = 0.0
    for _yr, value in wealth_path_rappen:
        peak = max(peak, int(value))
        if peak > 0:
            dd = (peak - int(value)) / peak
            if dd > max_dd:
                max_dd = dd
    max_dd_bps = int(round(max_dd * 10000))

    # Best/Worst Year
    best_idx = max(range(n_years), key=lambda i: annual_returns_bps[i])
    worst_idx = min(range(n_years), key=lambda i: annual_returns_bps[i])
    # Year-Labels stammen aus wealth_path[1:] (path[0] ist Initialjahr)
    year_labels = [int(yr) for yr, _val in wealth_path_rappen[1:]]
    best_year_label = year_labels[best_idx] if best_idx < len(year_labels) else None
    worst_year_label = year_labels[worst_idx] if worst_idx < len(year_labels) else None

    # Win-Rate
    positive = sum(1 for r in annual_returns_bps if r > 0)
    negative = sum(1 for r in annual_returns_bps if r < 0)
    win_rate_x100 = int(round(positive / n_years * 10000)) if n_years > 0 else 0

    # Total Return
    if start_value > 0:
        total_return_bps = int(round((end_value - start_value) / start_value * 10000))
    else:
        total_return_bps = 0

    return {
        "cagr_bps": cagr_bps,
        "vol_bps": vol_bps,
        "sharpe_x100": sharpe_x100,
        "risk_free_bps": risk_free_bps,
        "max_drawdown_bps": max_dd_bps,
        "best_year_bps": int(annual_returns_bps[best_idx]),
        "best_year_label": best_year_label,
        "worst_year_bps": int(annual_returns_bps[worst_idx]),
        "worst_year_label": worst_year_label,
        "win_rate_x100": win_rate_x100,
        "total_return_bps": total_return_bps,
        "start_value_rappen": start_value,
        "end_value_rappen": end_value,
        "years_count": n_years,
        "positive_years": positive,
        "negative_years": negative,
    }


def compute_drawdown_path_bps(wealth_path_rappen: list[tuple[int, int]]) -> list[dict]:
    """Drawdown-Pfad als bps pro Year (negativ = unter Peak).

    Returns: [{"year": int, "drawdown_bps": int}, ...]
        drawdown_bps <= 0; 0 = auf Peak.
    """
    out: list[dict] = []
    peak = 0
    for yr, value in wealth_path_rappen:
        peak = max(peak, int(value))
        dd_bps = 0
        if peak > 0:
            dd_bps = int(round((int(value) - peak) / peak * 10000))
        out.append({"year": int(yr) if yr is not None else 0, "drawdown_bps": dd_bps})
    return out


# ---------------------------------------------------------------------------
# Daily-Resolution (U-P19): Datenquelle, Pfad, Metriken
# ---------------------------------------------------------------------------

DAILY_PERIODS_PER_YEAR = 252  # Handelstage p.a. für Vol-Annualisierung
MAX_PATH_POINTS = 260  # Downsampling-Grenze für Charts (Metriken nutzen Vollpfad)


def _float_year_label(d: Date) -> float:
    """Kalenderdatum → kontinuierliches Jahr-Label (z.B. 2020-07-02 ≈ 2020.5).

    Erlaubt zeit-proportionale X-Achse in denselben Charts, die für den
    Annual-Modus ganzzahlige Jahre nutzen.
    """
    year_start = Date(d.year, 1, 1)
    days_in_year = (Date(d.year + 1, 1, 1) - year_start).days
    return d.year + (d.toordinal() - year_start.toordinal()) / days_in_year


CHF = "CHF"


def _load_fx_to_chf(db: Session, currencies: set[str]) -> dict[str, tuple[list[str], dict[str, float]]]:
    """Lädt pro Währung die tägliche FX→CHF-Reihe. Returns
    {ccy: (sorted_iso_dates, {iso_date: rate_to_chf})}. ISO-Datumsstrings
    sortieren lexikografisch korrekt → bisect-tauglich für Forward-Fill."""
    out: dict[str, tuple[list[str], dict[str, float]]] = {}
    for ccy in currencies:
        rows = (
            db.query(AssetClassFxHistory)
            .filter(AssetClassFxHistory.currency == ccy)
            .order_by(AssetClassFxHistory.price_date)
            .all()
        )
        rate_by_date: dict[str, float] = {}
        for row in rows:
            try:
                rate = int(row.rate_to_chf_x10000) / 10000.0
            except (TypeError, ValueError):
                continue
            if rate > 0:
                rate_by_date[str(row.price_date)] = rate
        if rate_by_date:
            out[ccy] = (sorted(rate_by_date.keys()), rate_by_date)
    return out


def load_daily_returns_series(
    db: Session,
    start_year: int | None = None,
    end_year: int | None = None,
) -> tuple[Date | None, list[tuple[Date, dict[str, int]]], dict]:
    """Lädt die tägliche EOD-Serie je Asset-Klasse, rechnet die Tagesrenditen
    WÄHRUNGSKORREKT nach CHF um und liefert sie als bps.

    Nur Handelstage, an denen ALLE 5 Asset-Klassen einen Kurs haben
    (Kalender-Schnittmenge), gehen in den Pfad. CHF-Tagesrendite je Asset:
        r_chf = (p_t/p_{t-1}) · (fx_t/fx_{t-1}) − 1
    wobei fx der native→CHF-Kurs der Asset-Währung ist (Forward-Fill bei
    FX-Lücken). CHF-Assets (oder ohne FX-Daten) laufen mit fx-Ratio 1.

    Returns:
        (anchor_date, series, fx_meta). fx_meta = {"converted": {bucket: ccy},
        "unconverted": [ccy,...]} (Nicht-CHF-Währungen ohne FX-Daten — als CHF
        approximiert). Leer (None, [], {}) wenn Daten unvollständig oder < 2 Tage.
    """
    rows = (
        db.query(AssetClassPriceHistory)
        .order_by(AssetClassPriceHistory.price_date)
        .all()
    )
    by_class: dict[str, dict[str, int]] = {}
    bucket_currency: dict[str, str] = {}
    for row in rows:
        bucket_en = ASSET_CLASS_DE_TO_EN.get(str(row.asset_class or "").strip())
        if not bucket_en:
            continue
        try:
            close = int(row.close_rappen)
        except (TypeError, ValueError):
            continue
        if close <= 0:
            continue
        by_class.setdefault(bucket_en, {})[str(row.price_date)] = close
        ccy = str(getattr(row, "currency", "") or "").upper()
        if ccy:
            bucket_currency[bucket_en] = ccy

    if not all(b in by_class and by_class[b] for b in BUCKETS):
        return (None, [], {})

    common = set(by_class[BUCKETS[0]].keys())
    for b in BUCKETS[1:]:
        common &= set(by_class[b].keys())

    dated: list[Date] = []
    for ds in sorted(common):
        try:
            d = Date.fromisoformat(ds)
        except ValueError:
            continue
        if start_year is not None and d.year < int(start_year):
            continue
        if end_year is not None and d.year > int(end_year):
            continue
        dated.append(d)

    if len(dated) < 2:
        return (None, [], {})

    # FX-Reihen für alle benötigten Nicht-CHF-Währungen laden
    needed_ccys = {c for c in bucket_currency.values() if c and c != CHF}
    fx_series = _load_fx_to_chf(db, needed_ccys)
    converted: dict[str, str] = {}
    unconverted: set[str] = set()
    for b in BUCKETS:
        ccy = bucket_currency.get(b)
        if ccy and ccy != CHF:
            if ccy in fx_series:
                converted[b] = ccy
            else:
                unconverted.add(ccy)

    def _fx_at(ccy: str, d_iso: str) -> float | None:
        dates, rate_by_date = fx_series[ccy]
        idx = bisect_right(dates, d_iso) - 1  # letzter FX-Tag <= d_iso (Forward-Fill)
        if idx < 0:
            return None
        return rate_by_date[dates[idx]]

    anchor = dated[0]
    series: list[tuple[Date, dict[str, int]]] = []
    for i in range(1, len(dated)):
        d_prev = dated[i - 1].isoformat()
        d_cur = dated[i].isoformat()
        ret_map: dict[str, int] = {}
        for b in BUCKETS:
            p_prev = by_class[b][d_prev]
            p_cur = by_class[b][d_cur]
            if p_prev <= 0:
                ret_map[b] = 0
                continue
            fx_ratio = 1.0
            ccy = converted.get(b)
            if ccy:
                fx_prev = _fx_at(ccy, d_prev)
                fx_cur = _fx_at(ccy, d_cur)
                if fx_prev and fx_cur and fx_prev > 0:
                    fx_ratio = fx_cur / fx_prev
            ret_map[b] = int(round(((p_cur / p_prev) * fx_ratio - 1.0) * 10000))
        series.append((dated[i], ret_map))

    fx_meta = {"converted": converted, "unconverted": sorted(unconverted)}
    return (anchor, series, fx_meta)


def compound_daily_path(
    initial_value_rappen: int,
    weights_bps: Mapping[str, int],
    anchor_date: Date,
    series: list[tuple[Date, Mapping[str, int]]],
    *,
    rebalance: bool,
) -> dict:
    """Wie compound_wealth_path, aber täglich + Rebalancing nur am Jahreswechsel.

    Args:
        rebalance: True = beim ersten Handelstag eines neuen Kalenderjahres
            zurück auf Soll-Gewichte (Compounding bleibt täglich).
            False = passive Drift (Buy-and-Hold) über den ganzen Zeitraum.

    Returns:
        {
            "wealth_path_rappen": [(float_year_label, total_rappen), ...] inkl. Start,
            "annual_returns_bps": [bps, ...] — hier TAGES-Returns (Key-Parität
                zum Annual-Modus; von der Vol-Berechnung genutzt),
        }
    """
    initial_value_rappen = int(initial_value_rappen)
    total_weight = sum(int(weights_bps.get(b, 0) or 0) for b in BUCKETS)
    if total_weight <= 0:
        raise ValueError("Bucket-Gewichte summieren auf 0 — Backtest unmöglich.")

    def _alloc_to_weights(total: float) -> dict[str, float]:
        values: dict[str, float] = {}
        allocated = 0.0
        for b in BUCKETS:
            values[b] = total * (int(weights_bps.get(b, 0) or 0) / total_weight)
            allocated += values[b]
        values["liquidity"] += total - allocated  # float-drift-Korrektur
        return values

    bucket_values = _alloc_to_weights(float(initial_value_rappen))
    wealth_path: list[tuple[float, int]] = [
        (_float_year_label(anchor_date), int(round(sum(bucket_values.values()))))
    ]
    period_returns_bps: list[int] = []
    prev_year = anchor_date.year

    for d, ret_map in series:
        if rebalance and d.year != prev_year:
            bucket_values = _alloc_to_weights(sum(bucket_values.values()))
        prev_total = sum(bucket_values.values())
        if prev_total <= 0:
            period_returns_bps.append(0)
            wealth_path.append((_float_year_label(d), 0))
            prev_year = d.year
            continue
        bucket_values = {
            b: bucket_values[b] * (1.0 + float(ret_map.get(b, 0) or 0) / 10000.0)
            for b in BUCKETS
        }
        new_total = sum(bucket_values.values())
        period_returns_bps.append(int(round((new_total - prev_total) / prev_total * 10000)))
        wealth_path.append((_float_year_label(d), int(round(new_total))))
        prev_year = d.year

    return {
        "wealth_path_rappen": wealth_path,
        "annual_returns_bps": period_returns_bps,
    }


def compute_metrics_daily(
    wealth_path_rappen: list[tuple[float, int]],
    period_returns_bps: list[int],
    *,
    risk_free_bps: int | None,
    periods_per_year: int = DAILY_PERIODS_PER_YEAR,
) -> dict:
    """Asset-Manager-Metriken für den täglichen Pfad.

    Output-Keys identisch zu compute_metrics. Unterschiede zur Annual-Variante:
    - CAGR aus echtem Datums-Span (float-Jahr-Differenz der Endpunkte).
    - Volatilität aus TAGES-Returns × √periods_per_year (Annualisierung).
    - Max-Drawdown über den vollen täglichen Pfad.
    - Best/Worst-JAHR + Win-Rate aus Year-End-Aggregation (Asset-Manager-Konvention).
    """
    empty = {
        "cagr_bps": 0, "vol_bps": 0, "sharpe_x100": 0, "max_drawdown_bps": 0,
        "best_year_bps": 0, "best_year_label": None, "worst_year_bps": 0,
        "worst_year_label": None, "win_rate_x100": 0, "total_return_bps": 0,
        "start_value_rappen": 0, "end_value_rappen": 0, "years_count": 0,
        "positive_years": 0, "negative_years": 0,
    }
    if not wealth_path_rappen or not period_returns_bps:
        return empty

    start_value = int(wealth_path_rappen[0][1])
    end_value = int(wealth_path_rappen[-1][1])
    span_years = float(wealth_path_rappen[-1][0]) - float(wealth_path_rappen[0][0])

    # CAGR aus Datums-Span
    if start_value > 0 and end_value > 0 and span_years > 0:
        cagr = (end_value / start_value) ** (1.0 / span_years) - 1.0
        cagr_bps = int(round(cagr * 10000))
    else:
        cagr_bps = 0

    # Annualisierte Volatilität aus Tages-Returns
    n = len(period_returns_bps)
    if n >= 2:
        mean = sum(period_returns_bps) / n
        var = sum((r - mean) ** 2 for r in period_returns_bps) / (n - 1)
        vol_bps = int(round(math.sqrt(var) * math.sqrt(periods_per_year)))
    else:
        vol_bps = 0

    sharpe_x100 = _sharpe_x100(cagr_bps, vol_bps, risk_free_bps)

    # Max-Drawdown über täglichen Pfad
    peak = 0
    max_dd = 0.0
    for _label, value in wealth_path_rappen:
        peak = max(peak, int(value))
        if peak > 0:
            max_dd = max(max_dd, (peak - int(value)) / peak)
    max_dd_bps = int(round(max_dd * 10000))

    # Year-End-Aggregation für Jahres-Returns
    year_end: dict[int, int] = {}
    for label, value in wealth_path_rappen:
        year_end[int(label)] = int(value)
    yearly: list[tuple[int, int]] = []  # (year, return_bps)
    prev_val = start_value
    for yr in sorted(year_end.keys()):
        ye = year_end[yr]
        if prev_val > 0:
            yearly.append((yr, int(round((ye - prev_val) / prev_val * 10000))))
        prev_val = ye

    if yearly:
        best = max(yearly, key=lambda t: t[1])
        worst = min(yearly, key=lambda t: t[1])
        positive = sum(1 for _y, r in yearly if r > 0)
        negative = sum(1 for _y, r in yearly if r < 0)
        years_count = len(yearly)
        win_rate_x100 = int(round(positive / years_count * 10000)) if years_count else 0
        best_year_bps, best_year_label = best[1], best[0]
        worst_year_bps, worst_year_label = worst[1], worst[0]
    else:
        positive = negative = years_count = win_rate_x100 = 0
        best_year_bps = worst_year_bps = 0
        best_year_label = worst_year_label = None

    total_return_bps = int(round((end_value - start_value) / start_value * 10000)) if start_value > 0 else 0

    return {
        "cagr_bps": cagr_bps,
        "vol_bps": vol_bps,
        "sharpe_x100": sharpe_x100,
        "risk_free_bps": risk_free_bps,
        "max_drawdown_bps": max_dd_bps,
        "best_year_bps": best_year_bps,
        "best_year_label": best_year_label,
        "worst_year_bps": worst_year_bps,
        "worst_year_label": worst_year_label,
        "win_rate_x100": win_rate_x100,
        "total_return_bps": total_return_bps,
        "start_value_rappen": start_value,
        "end_value_rappen": end_value,
        "years_count": years_count,
        "positive_years": positive,
        "negative_years": negative,
    }


def compute_drawdown_path_float(wealth_path_rappen: list[tuple[float, int]]) -> list[dict]:
    """Drawdown-Pfad mit float-Jahr-Label (Daily). {"year": float, "drawdown_bps": int}."""
    out: list[dict] = []
    peak = 0
    for label, value in wealth_path_rappen:
        peak = max(peak, int(value))
        dd_bps = int(round((int(value) - peak) / peak * 10000)) if peak > 0 else 0
        out.append({"year": float(label), "drawdown_bps": dd_bps})
    return out


def _downsample_points(points: list, max_points: int, value_index_or_key) -> list:
    """Dünnt einen Pfad auf max_points aus; behält Start, Ende und globales
    Min/Max (Peak/Trough), damit Drawdown-Extreme im Chart erhalten bleiben.

    value_index_or_key: int (Tuple-Index) oder str (Dict-Key) für den Wert.
    """
    if len(points) <= max_points:
        return points

    def val(pt):
        return pt[value_index_or_key] if isinstance(value_index_or_key, int) else pt[value_index_or_key]

    n = len(points)
    keep_idx = {0, n - 1}
    keep_idx.add(max(range(n), key=lambda i: val(points[i])))
    keep_idx.add(min(range(n), key=lambda i: val(points[i])))
    # ceil-Division, damit das Sampling-Raster garantiert <= max_points Punkte
    # liefert (n//max_points kann 1 sein und nichts ausduennen).
    stride = max(2, -(-n // max_points))
    keep_idx.update(range(0, n, stride))
    return [points[i] for i in sorted(keep_idx)]


def _build_daily_path_views(
    initial_value_rappen: int,
    weights_bps: Mapping[str, int],
    anchor_date: Date,
    series: list[tuple[Date, Mapping[str, int]]],
    risk_free_bps: int | None,
) -> dict:
    """Rebal- + No-Rebal-Pfad für den Daily-Modus inkl. Metriken (Vollpfad)
    und downgesampelten Chart-Pfaden."""
    out = {"weights_bps": dict(weights_bps)}
    for key, rebal in (("rebalanced", True), ("no_rebalance", False)):
        path = compound_daily_path(initial_value_rappen, weights_bps, anchor_date, series, rebalance=rebal)
        full_wealth = path["wealth_path_rappen"]
        metrics = compute_metrics_daily(full_wealth, path["annual_returns_bps"], risk_free_bps=risk_free_bps)
        drawdown_full = compute_drawdown_path_float(full_wealth)
        out[key] = {
            "wealth_path_rappen": _downsample_points(full_wealth, MAX_PATH_POINTS, 1),
            "annual_returns_bps": path["annual_returns_bps"],
            "drawdown_path_bps": _downsample_points(drawdown_full, MAX_PATH_POINTS, "drawdown_bps"),
            "metrics": metrics,
        }
    return out


# ---------------------------------------------------------------------------
# Master-Service
# ---------------------------------------------------------------------------


def _soll_weights_bps_from_target_allocation(ta: TargetAllocation) -> dict[str, int]:
    return {
        "equities": int(getattr(ta, "target_equities_bps", 0) or 0),
        "bonds": int(getattr(ta, "target_bonds_bps", 0) or 0),
        "real_estate": int(getattr(ta, "target_real_estate_bps", 0) or 0),
        "alternatives": int(getattr(ta, "target_alternatives_bps", 0) or 0),
        "liquidity": int(getattr(ta, "target_liquidity_bps", 0) or 0),
    }


def _resolve_initial_value_rappen(db: Session, mandate: Mandate, ta: TargetAllocation) -> int:
    """Beratungsvermögen-Startwert für den Backtest.

    Bevorzugt advisory_wealth_at_generation_rappen aus der TA (Snapshot
    zum Strategie-Zeitpunkt). Fallback: aktuelle WealthPosition-Summe
    mit assignment='Beratungsvermögen'.
    """
    snapshot = int(getattr(ta, "advisory_wealth_at_generation_rappen", 0) or 0)
    if snapshot > 0:
        return snapshot
    client_id = getattr(mandate, "client_id", None)
    if not client_id:
        return 0
    rows = (
        db.query(WealthPosition)
        .filter(
            WealthPosition.client_id == client_id,
            WealthPosition.is_active == 1,
            WealthPosition.deleted_at.is_(None),
            WealthPosition.assignment == "Beratungsvermögen",
        )
        .all()
    )
    # N-913-04 (K1-Nachtrag 1): nie eine nominale Summe ueber Waehrungen. Der
    # Fallback (nur Alt-Allokationen ohne Snapshot) summiert ausschliesslich
    # Positionen in der Mandatswaehrung; jede andere Waehrung sperrt typisiert
    # (die strikte Umrechnung liegt im Generate-Pfad, der den Snapshot setzt).
    base = str(getattr(mandate, "base_currency", None) or "CHF").upper()
    foreign = sorted({str(getattr(r, "currency", None) or "").upper() for r in rows} - {base})
    if foreign:
        raise DomainError(
            ReasonCode.CCX_FX_BASIS_MISMATCH,
            "Der Backtest-Startwert ist ohne Strategie-Snapshot nicht ohne Umrechnung bestimmbar "
            f"(Positionen in {', '.join(foreign) or 'unbekannter Waehrung'}). Bitte Strategie neu berechnen.",
            extra={"currencies": foreign},
        )
    return sum(int(getattr(r, "current_value_rappen", 0) or 0) for r in rows)


def _resolve_risk_free_bps(db: Session, mandate: Mandate | None = None) -> int | None:
    return _resolve_risk_free_reference(db, mandate)["risk_free_bps"]


def _resolve_risk_free_reference(db: Session, mandate: Mandate | None = None) -> dict:
    """K-25a: risikofreier Satz der Sharpe-Ratio aus der wirksamen CMA des
    Mandats (Geldmarkt-Rendite `liquidity_return_bps`, derselbe Resolver wie
    die Engine). Kein Ersatzwert: ohne CMA oder Wert ist `risk_free_bps` None
    und es wird keine Sharpe-Ratio ausgewiesen (Grund im Ergebnis)."""
    from services.sharpe_reference import resolve_risk_free_reference
    return resolve_risk_free_reference(db, mandate)


def _normalize_benchmark_weights(weights: Mapping[str, int] | None) -> dict[str, int] | None:
    """Konvertiert Benchmark-Mix in normalisierte Gewichte (Summe 10000).

    None wenn weights leer ist oder Summe 0. Rest-bps gehen auf liquidity.
    """
    if not weights:
        return None
    raw = {b: max(0, int(weights.get(b, 0) or 0)) for b in BUCKETS}
    total = sum(raw.values())
    if total <= 0:
        return None
    # Normalisieren auf 10000 (User-Input kann 9999 oder 10001 sein)
    scaled: dict[str, int] = {}
    allocated = 0
    for b in BUCKETS:
        share = raw[b] / total
        scaled[b] = int(round(share * 10000))
        allocated += scaled[b]
    # Korrekturbps auf liquidity, damit Summe exakt 10000
    scaled["liquidity"] += 10000 - allocated
    return scaled


def _build_path_views(
    initial_value_rappen: int,
    weights_bps: Mapping[str, int],
    years_data: list[tuple[int, Mapping[str, int]]],
    risk_free_bps: int | None,
    fee_bps_per_year: int = 0,
) -> dict:
    """Erzeugt sowohl Rebal als auch No-Rebal Pfad + Metriken + Drawdown-Pfad.

    Bug-#8a (2026-06-07): `fee_bps_per_year` wird an `compound_wealth_path`
    durchgereicht. Damit der Berater Brutto vs. Netto vergleichen kann,
    liefert die Funktion bei fee>0 zusaetzlich einen `gross`-Block (gleicher
    Backtest mit fee=0) — wichtig fuer die Aussage 'Strategie schlaegt
    Benchmark erst nach Fee-Adjustierung'.
    """
    rebal = compound_wealth_path(initial_value_rappen, weights_bps, years_data, rebalance=True, fee_bps_per_year=fee_bps_per_year)
    norebal = compound_wealth_path(initial_value_rappen, weights_bps, years_data, rebalance=False, fee_bps_per_year=fee_bps_per_year)
    view = {
        "weights_bps": dict(weights_bps),
        "fee_bps_per_year": int(fee_bps_per_year or 0),
        "rebalanced": {
            "wealth_path_rappen": rebal["wealth_path_rappen"],
            "annual_returns_bps": rebal["annual_returns_bps"],
            "drawdown_path_bps": compute_drawdown_path_bps(rebal["wealth_path_rappen"]),
            "metrics": compute_metrics(rebal["wealth_path_rappen"], rebal["annual_returns_bps"], risk_free_bps=risk_free_bps),
        },
        "no_rebalance": {
            "wealth_path_rappen": norebal["wealth_path_rappen"],
            "annual_returns_bps": norebal["annual_returns_bps"],
            "drawdown_path_bps": compute_drawdown_path_bps(norebal["wealth_path_rappen"]),
            "metrics": compute_metrics(norebal["wealth_path_rappen"], norebal["annual_returns_bps"], risk_free_bps=risk_free_bps),
        },
    }
    if int(fee_bps_per_year or 0) > 0:
        gross_rebal = compound_wealth_path(initial_value_rappen, weights_bps, years_data, rebalance=True, fee_bps_per_year=0)
        gross_norebal = compound_wealth_path(initial_value_rappen, weights_bps, years_data, rebalance=False, fee_bps_per_year=0)
        view["gross"] = {
            "rebalanced": {
                "wealth_path_rappen": gross_rebal["wealth_path_rappen"],
                "annual_returns_bps": gross_rebal["annual_returns_bps"],
                "drawdown_path_bps": compute_drawdown_path_bps(gross_rebal["wealth_path_rappen"]),
                "metrics": compute_metrics(gross_rebal["wealth_path_rappen"], gross_rebal["annual_returns_bps"], risk_free_bps=risk_free_bps),
            },
            "no_rebalance": {
                "wealth_path_rappen": gross_norebal["wealth_path_rappen"],
                "annual_returns_bps": gross_norebal["annual_returns_bps"],
                "drawdown_path_bps": compute_drawdown_path_bps(gross_norebal["wealth_path_rappen"]),
                "metrics": compute_metrics(gross_norebal["wealth_path_rappen"], gross_norebal["annual_returns_bps"], risk_free_bps=risk_free_bps),
            },
        }
    return view


def _build_sub_asset_path_views(
    initial_value_rappen: int,
    sub_weights_bps: Mapping[str, int],
    sub_years_data: list[tuple[int, Mapping[str, int]]],
    risk_free_bps: int | None,
    fee_bps_per_year: int = 0,
) -> dict:
    """Sub-Asset-Variante von _build_path_views.

    Liefert rebalanced + no_rebalance + (bei fee>0) gross-Block, analog
    zur Top-Level-Variante.
    """
    rebal = compound_sub_asset_wealth_path(
        initial_value_rappen, sub_weights_bps, sub_years_data,
        rebalance=True, fee_bps_per_year=fee_bps_per_year,
    )
    norebal = compound_sub_asset_wealth_path(
        initial_value_rappen, sub_weights_bps, sub_years_data,
        rebalance=False, fee_bps_per_year=fee_bps_per_year,
    )
    view = {
        "sub_weights_bps": dict(sub_weights_bps),
        "sub_asset_keys": rebal["sub_asset_keys"],
        "fee_bps_per_year": int(fee_bps_per_year or 0),
        "rebalanced": {
            "wealth_path_rappen": rebal["wealth_path_rappen"],
            "annual_returns_bps": rebal["annual_returns_bps"],
            "drawdown_path_bps": compute_drawdown_path_bps(rebal["wealth_path_rappen"]),
            "metrics": compute_metrics(rebal["wealth_path_rappen"], rebal["annual_returns_bps"], risk_free_bps=risk_free_bps),
        },
        "no_rebalance": {
            "wealth_path_rappen": norebal["wealth_path_rappen"],
            "annual_returns_bps": norebal["annual_returns_bps"],
            "drawdown_path_bps": compute_drawdown_path_bps(norebal["wealth_path_rappen"]),
            "metrics": compute_metrics(norebal["wealth_path_rappen"], norebal["annual_returns_bps"], risk_free_bps=risk_free_bps),
        },
    }
    if int(fee_bps_per_year or 0) > 0:
        gross_rebal = compound_sub_asset_wealth_path(
            initial_value_rappen, sub_weights_bps, sub_years_data,
            rebalance=True, fee_bps_per_year=0,
        )
        gross_norebal = compound_sub_asset_wealth_path(
            initial_value_rappen, sub_weights_bps, sub_years_data,
            rebalance=False, fee_bps_per_year=0,
        )
        view["gross"] = {
            "rebalanced": {
                "wealth_path_rappen": gross_rebal["wealth_path_rappen"],
                "annual_returns_bps": gross_rebal["annual_returns_bps"],
                "drawdown_path_bps": compute_drawdown_path_bps(gross_rebal["wealth_path_rappen"]),
                "metrics": compute_metrics(gross_rebal["wealth_path_rappen"], gross_rebal["annual_returns_bps"], risk_free_bps=risk_free_bps),
            },
            "no_rebalance": {
                "wealth_path_rappen": gross_norebal["wealth_path_rappen"],
                "annual_returns_bps": gross_norebal["annual_returns_bps"],
                "drawdown_path_bps": compute_drawdown_path_bps(gross_norebal["wealth_path_rappen"]),
                "metrics": compute_metrics(gross_norebal["wealth_path_rappen"], gross_norebal["annual_returns_bps"], risk_free_bps=risk_free_bps),
            },
        }
    return view


def _run_strategy_backtest(
    db: Session,
    mandate: Mandate,
    *,
    start_year: int | None = None,
    end_year: int | None = None,
    benchmark_weights_bps: Mapping[str, int] | None = None,
    resolution: str = "annual",
    strategy_fee_bps: int | None = None,
    benchmark_fee_bps: int | None = None,
    benchmark_sub_weights_bps: Mapping[str, int] | None = None,
    projection_gate: Any = None,
    production_mode: bool | None = None,
) -> dict:
    """Master-Service: führt den SOLL-Strategie-Backtest für das Mandat aus.

    projection_gate: optional ``services.report_projection_gate.ProjectionGate``
        (MC-CONTEXT-001). Ist es ausgeblendet (``is_hidden``: stale, blocked,
        unbekannt), wird KEIN Soll-Pfad, keine Soll-Kennzahl und kein Soll-
        Gewicht publiziert; ein frei gewaehlter Benchmark-Mix bleibt, weil er
        nicht von der Soll-Allokation abhaengt. Startkapital ist dann das
        aktuelle Beratungsvermoegen statt des Allokations-Snapshots. Alle
        HTTP-/PDF-Routen uebergeben das Gate; ``None`` = reine Rechnung
        (Service-/Unit-Tests).

    Liefert beide Varianten (mit / ohne Rebal) für SOLL und optional für
    einen Benchmark-Mix. Keine DB-Mutation. Falls keine TargetAllocation
    oder keine Annual-Returns vorhanden: leeres Ergebnis + Warning.

    resolution: "annual" (default, Jahresrenditen) oder "daily" (tägliche
        EOD-Serie aus asset_class_price_history). Fehlen tägliche Daten,
        fällt der Backtest automatisch auf "annual" zurück (resolution_used).
    """
    warnings: list[str] = []
    requested_resolution = "daily" if str(resolution).lower() == "daily" else "annual"

    ta = (
        db.query(TargetAllocation)
        .filter(
            TargetAllocation.mandate_id == mandate.id,
            TargetAllocation.is_current == 1,
            TargetAllocation.deleted_at.is_(None),
        )
        .first()
    )
    if ta is None:
        return {
            "mandate_id": str(mandate.id),
            "warnings": ["Keine aktive Target-Allocation gefunden — bitte erst Anlagestrategie berechnen."],
            "available_years": [],
            "soll": None,
            "benchmark": None,
            "resolution_used": "annual",
        }

    soll_hidden = bool(projection_gate is not None and projection_gate.is_hidden)
    if soll_hidden:
        warnings.append(str(projection_gate.advisor_message))

    soll_weights = (
        {} if soll_hidden else _soll_weights_bps_from_target_allocation(ta)
    )
    if not soll_hidden and sum(soll_weights.values()) <= 0:
        return {
            "mandate_id": str(mandate.id),
            "warnings": ["SOLL-Strategie ist leer (alle Bucket-Gewichte 0)."],
            "available_years": [],
            "soll": None,
            "benchmark": None,
            "resolution_used": "annual",
        }

    # Bei ausgeblendeter Soll-Allokation auch nicht deren Vermoegens-Snapshot
    # verwenden: der Benchmark startet auf dem aktuellen Beratungsvermoegen.
    initial_value = _resolve_initial_value_rappen(
        db, mandate, None if soll_hidden else ta,
    )
    if initial_value <= 0:
        # Backtest auf einem Standard-Initial-Kapital (100k CHF in Rappen),
        # damit relative Renditen zumindest sichtbar sind. Warning explizit.
        initial_value = 100_000_00
        warnings.append(
            "Beratungsvermögen-Startwert konnte nicht ermittelt werden — Backtest läuft auf "
            "Standard-Initial-Kapital von CHF 100'000 für indikative Darstellung."
        )

    # U-P19b: Risk-free für Sharpe aus aktueller CMA (Geldmarkt-Rendite), nicht fix.
    risk_free_reference = _resolve_risk_free_reference(db, mandate)
    risk_free_bps = risk_free_reference["risk_free_bps"]
    if risk_free_bps is None:
        warnings.append(risk_free_reference["risk_free_missing_reason"])

    # --- Daily-Modus (U-P19): persistierte tägliche Serie, sonst Fallback ---
    if requested_resolution == "daily":
        anchor, daily_series, fx_meta = load_daily_returns_series(db, start_year, end_year)
        if anchor is not None and daily_series:
            daily_years = sorted({anchor.year, *(d.year for d, _r in daily_series)})
            benchmark_norm = _normalize_benchmark_weights(benchmark_weights_bps)
            if fx_meta.get("unconverted"):
                warnings.append(
                    "Für folgende Notierungswährungen fehlen FX-Daten, sie wurden "
                    "näherungsweise als CHF behandelt: " + ", ".join(fx_meta["unconverted"])
                    + ". Bitte Tageskurs-Backfill erneut ausführen."
                )
            return {
                "mandate_id": str(mandate.id),
                "initial_value_rappen": initial_value,
                "soll_weights_bps": soll_weights,
                "available_years": daily_years,
                "start_year": daily_years[0],
                "end_year": daily_years[-1],
                **risk_free_reference,
                "soll": (
                    None if soll_hidden else
                    _build_daily_path_views(initial_value, soll_weights, anchor, daily_series, risk_free_bps)
                ),
                "benchmark": (
                    _build_daily_path_views(initial_value, benchmark_norm, anchor, daily_series, risk_free_bps)
                    if benchmark_norm is not None else None
                ),
                "warnings": warnings,
                "resolution_used": "daily",
                "fx_converted": fx_meta.get("converted", {}),
                "note": (
                    "Daily-Auflösung — tägliche EOD-Serie je Asset-Klasse aus "
                    "asset_class_price_history. Compounding täglich, Rebalancing jährlich. "
                    "Renditen währungskorrekt nach CHF umgerechnet (asset_class_fx_history)."
                ),
            }
        warnings.append(
            "Keine ausreichenden täglichen Kursdaten gepflegt — Backtest fällt auf jährliche "
            "Auflösung zurück (Admin > Asset-Class-Prices befüllen)."
        )

    # Phase 3 Sub-Asset-Sprint (2026-06-09): Wenn der Caller ein Sub-Asset-
    # Benchmark mitgibt, laden wir ZUSAETZLICH die Sub-Asset-Annual-Returns
    # und liefern einen parallelen benchmark-Block. Die SOLL-Strategie bleibt
    # auf Top-Level (5 Buckets), weil TargetAllocation aktuell nur Top-Level-
    # Gewichte kennt. Sub-Asset-SOLL ist eine spaetere Sprint-Erweiterung.
    matrix = load_annual_returns_matrix(db, production_mode=production_mode)
    available_years_all = sorted(matrix.keys())
    if not available_years_all:
        return {
            "mandate_id": str(mandate.id),
            "warnings": warnings + [
                "Keine vollständigen Jahresrenditen gepflegt — bitte Admin > Annual-Returns ausfüllen."
            ],
            "available_years": [],
            "soll": None,
            "benchmark": None,
            "resolution_used": "annual",
        }

    years_in_range = _years_in_range(matrix, start_year, end_year)
    if not years_in_range:
        return {
            "mandate_id": str(mandate.id),
            "warnings": warnings + [
                "Im gewählten Zeitraum sind keine vollständigen Jahresrenditen verfügbar."
            ],
            "available_years": available_years_all,
            "soll": None,
            "benchmark": None,
            "resolution_used": "annual",
        }

    years_data: list[tuple[int, dict[str, int]]] = [(y, matrix[y]) for y in years_in_range]

    # Bug-#8a (2026-06-07): Fee-Inputs sauberer Audit-Trail. None = 0 bps
    # (Brutto-Backtest, wie bisher). Clamp auf [0, 10000] passiert in
    # compound_wealth_path.
    strategy_fee_used = max(0, int(strategy_fee_bps or 0))
    benchmark_fee_used = max(0, int(benchmark_fee_bps or 0))

    soll_view = None if soll_hidden else _build_path_views(
        initial_value, soll_weights, years_data, risk_free_bps,
        fee_bps_per_year=strategy_fee_used,
    )

    benchmark_view = None
    benchmark_norm = _normalize_benchmark_weights(benchmark_weights_bps)
    if benchmark_norm is not None:
        benchmark_view = _build_path_views(initial_value, benchmark_norm, years_data, risk_free_bps, fee_bps_per_year=benchmark_fee_used)

    # Phase 3 Sub-Asset (2026-06-09): Sub-Asset-Benchmark als zusaetzlicher
    # Block, wenn Caller benchmark_sub_weights_bps angibt. Laeuft parallel
    # zum klassischen Top-Level-Benchmark — beide koennen koexistieren.
    benchmark_sub_view = None
    sub_normalized = _normalize_sub_asset_weights(benchmark_sub_weights_bps)
    sub_benchmark_meta: dict | None = None
    if sub_normalized is not None:
        sub_matrix = load_sub_asset_annual_returns_matrix(db, production_mode=production_mode)
        sub_keys_used = list(sub_normalized.keys())
        sub_years_available = _years_with_all_sub_assets(sub_matrix, sub_keys_used)
        # Schnittmenge mit start_year/end_year
        sub_years_in_range = sub_years_available
        if start_year is not None:
            sub_years_in_range = [y for y in sub_years_in_range if y >= int(start_year)]
        if end_year is not None:
            sub_years_in_range = [y for y in sub_years_in_range if y <= int(end_year)]
        if not sub_years_in_range:
            warnings.append(
                f"Sub-Asset-Benchmark konnte nicht berechnet werden: keine vollstaendigen "
                f"Jahresrenditen fuer die gewaehlten Sub-Assets {sub_keys_used} im Zeitraum. "
                f"Bitte Backfill via Admin > Sub-Asset-Backfill ausfuehren."
            )
        else:
            sub_years_data = [
                (y, {k: sub_matrix[y].get(k, 0) for k in sub_keys_used})
                for y in sub_years_in_range
            ]
            benchmark_sub_view = _build_sub_asset_path_views(
                initial_value, sub_normalized, sub_years_data, risk_free_bps,
                fee_bps_per_year=benchmark_fee_used,
            )
            sub_benchmark_meta = {
                "sub_asset_keys": sub_keys_used,
                "sub_weights_bps": dict(sub_normalized),
                "available_years": sub_years_available,
                "start_year": sub_years_in_range[0],
                "end_year": sub_years_in_range[-1],
            }

    return {
        "mandate_id": str(mandate.id),
        "initial_value_rappen": initial_value,
        "soll_weights_bps": soll_weights,
        "available_years": available_years_all,
        "start_year": years_in_range[0],
        "end_year": years_in_range[-1],
        **risk_free_reference,
        "strategy_fee_bps": strategy_fee_used,
        "benchmark_fee_bps": benchmark_fee_used,
        "soll": soll_view,
        "benchmark": benchmark_view,
        "benchmark_sub_asset": benchmark_sub_view,
        "benchmark_sub_asset_meta": sub_benchmark_meta,
        "warnings": warnings,
        "resolution_used": "annual",
        "note": (
            "Jahres-Auflösung — historische Jahresrenditen pro Asset-Klasse aus "
            "admin/system/annual-returns. Für tägliche Auflösung (Intra-Jahr-Drawdown) "
            "asset_class_price_history befüllen und resolution=daily wählen. "
            "Bug-#8a: Jahres-Fees (TER+Beratungs-/Depotgebühren) werden geometrisch "
            "vom Pfad abgezogen; bei Strategy-Fee>0 ist zusätzlich der Brutto-Pfad "
            "(soll.gross / benchmark.gross) als Vergleichsbasis verfügbar."
        ),
    }


def run_strategy_backtest(
    db: Session,
    mandate: Mandate,
    *,
    start_year: int | None = None,
    end_year: int | None = None,
    benchmark_weights_bps: Mapping[str, int] | None = None,
    resolution: str = "annual",
    strategy_fee_bps: int | None = None,
    benchmark_fee_bps: int | None = None,
    benchmark_sub_weights_bps: Mapping[str, int] | None = None,
    projection_gate: Any = None,
    production_mode: bool | None = None,
    benchmark_reference: Mapping[str, Any] | None = None,
    benchmark_note: str | None = None,
    binding_reference: Mapping[str, Any] | None = None,
) -> dict:
    """Oeffentlicher Einstieg; siehe ``_run_strategy_backtest``.

    Mit ``projection_gate`` traegt JEDES Ergebnis (auch die Fruehausstiege)
    den maschinenlesbaren Gate-Kontext unter ``projection_gate``.

    H-292 BT-09 / D3: Die Routen setzen ohne gewaehlten Benchmark die
    Referenzzeile der Hausmatrix (services.house_matrix_benchmark.
    resolve_house_matrix_reference) und uebergeben ihre Herkunft als
    ``benchmark_reference``; fehlt sie, kommt der Grund als ``benchmark_note``.
    Jeder andere Benchmark gilt als frei gewaehlt, nicht freigegeben, und wird
    auf Passung geprueft (Aktienanteil > 20 Prozentpunkte -> Hinweis).
    """
    result = _run_strategy_backtest(
        db, mandate,
        start_year=start_year,
        end_year=end_year,
        benchmark_weights_bps=benchmark_weights_bps,
        resolution=resolution,
        strategy_fee_bps=strategy_fee_bps,
        benchmark_fee_bps=benchmark_fee_bps,
        benchmark_sub_weights_bps=benchmark_sub_weights_bps,
        projection_gate=projection_gate,
        production_mode=production_mode,
    )
    if projection_gate is not None:
        result["projection_gate"] = projection_gate.to_payload()
    # H-292 BT-04: ein typisierter Benchmark-Kontext fuer App, JSON und PDF
    # (BT-09: mit Freigabe-Status und Passungspruefung).
    context = benchmark_context_with_governance(
        result, reference=benchmark_reference, binding_reference=binding_reference,
    )
    warnings = result.setdefault("warnings", [])
    if context.suitability_warning:
        warnings.append(context.suitability_warning)
    if context.binding_note:
        warnings.append(context.binding_note)
    if benchmark_note:
        warnings.append(f"Kein Standard-Benchmark: {benchmark_note}")
    result["benchmark_context"] = context.to_payload()
    # H-292 BT-07 (D5): Pflichthinweise (simuliert, Kosten, Waehrung,
    # Aufloesung, Basis des maximalen Verlusts) -- gleicher Text wie im PDF.
    result["required_notices"] = required_notices_for_result(
        result, currency=str(getattr(mandate, "base_currency", None) or "CHF"),
    )
    # H-294: «Jahresend-Drawdown» bei Jahreswerten (App und PDF lesen dies).
    result["drawdown_label"] = drawdown_label(result.get("resolution_used"))
    # H-292 BT-16 / D10: Fingerabdruck der Eingaben (Parameter, Gewichte,
    # Datenzeilen mit Version, FX-Kurse) -- jedes Ergebnis ist nachstellbar.
    result.update(backtest_input_evidence(db, result, parameters={
        "start_year": start_year,
        "end_year": end_year,
        "resolution": resolution,
        "strategy_fee_bps": strategy_fee_bps,
        "benchmark_fee_bps": benchmark_fee_bps,
        "benchmark_weights_bps": dict(benchmark_weights_bps) if benchmark_weights_bps else None,
        "benchmark_sub_weights_bps": (
            dict(benchmark_sub_weights_bps) if benchmark_sub_weights_bps else None
        ),
        "production_mode": production_mode,
        "projection_hidden": bool(projection_gate is not None and projection_gate.is_hidden),
    }))
    return result

# ---------------------------------------------------------------------------
# H-292 BT-04: Benchmark-Kontext (frueher services/backtest_context.py; hier,
# damit Routen und PDF ihn ohne neue Modulkante nutzen -- Architektur-Ratsche)
# ---------------------------------------------------------------------------
# H-292 BT-04: ein typisierter Benchmark-Kontext fuer App, JSON und PDF.
#
# Vorher kannte die PDF-Route den in der App gewaehlten Sub-Asset-Benchmark
# nicht (``benchmark_sub_assets`` wurde still verworfen, das PDF zeigte keinen
# Benchmark) und das PDF-Datenmodell kannte weder die Aufloesung noch die
# Herkunft des Benchmarks. Jetzt leitet EINE Funktion aus dem Backtest-Ergebnis
# den Kontext ab:
#
# * welcher Benchmark gilt (keiner, freier Mix der Anlageklassen, freier Mix
#   von Sub-Anlageklassen),
# * seine Gewichte und seine neutrale Bezeichnung (keine Indexnamen Dritter,
#   Entscheid D7),
# * Zeitraum, Aufloesung und Kosten, mit denen er gerechnet wurde.
#
# Die JSON-Antwort traegt ihn als ``benchmark_context``, das PDF uebernimmt
# ihn 1:1 (``BacktestData.benchmark_context``), die App zeigt sein Label.
BENCHMARK_KIND_NONE = "none"
BENCHMARK_KIND_FREE_MIX = "free_mix"
BENCHMARK_KIND_FREE_SUB_ASSET_MIX = "free_sub_asset_mix"
BENCHMARK_KIND_HOUSE_MATRIX_REFERENCE = "house_matrix_reference"
BENCHMARK_KINDS = (
    BENCHMARK_KIND_NONE, BENCHMARK_KIND_FREE_MIX, BENCHMARK_KIND_FREE_SUB_ASSET_MIX,
    BENCHMARK_KIND_HOUSE_MATRIX_REFERENCE,
)

# H-292 BT-09 / Entscheid D3: Standard ist die Referenzzeile der freigegebenen
# Hausmatrix fuer das Risikoprofil des Kunden; eine freie Wahl bleibt moeglich,
# ist aber als nicht freigegeben gekennzeichnet und wird auf Passung geprueft.
APPROVAL_HOUSE_MATRIX = "house_matrix_reference"
# H-294 (D3): freie Wahl ist «explorativ» und ersetzt nie die verbindliche
# Referenz; diese gilt nur fuer genau diese Nutzung, Waehrung und datierte Version.
APPROVAL_EXPLORATORY = "exploratory"
APPROVAL_NOT_APPROVED = APPROVAL_EXPLORATORY
REFERENCE_USE_STRATEGY_BACKTEST = "strategy_backtest_benchmark"
HOUSE_MATRIX_LABEL_PREFIX = "Referenz der Hausmatrix"
FREE_CHOICE_LABEL_PREFIX = "explorativer Vergleich – frei gewählt, nicht freigegeben"
UNCONFIRMED_REFERENCE_LABEL_PREFIX = "explorativer Vergleich – Hausmatrix-Referenz nicht bestätigt"
# Passungswarnung, wenn der Aktienanteil des Benchmarks um mehr als
# 20 Prozentpunkte von der Strategie abweicht.
SUITABILITY_EQUITY_GAP_BPS = 2000

_BUCKET_ORDER = ("equities", "bonds", "real_estate", "alternatives", "liquidity")
_BUCKET_LABELS_DE = {
    "equities": "Aktien",
    "bonds": "Obligationen",
    "real_estate": "Immobilien",
    "alternatives": "Alternative",
    "liquidity": "Liquidität",
}

# Neutrale Bezeichnungen der Sub-Anlageklassen (gleich wie die Auswahl in der
# App, ares-main-12.js BT_SUB_ASSET_CATALOG; Entscheid D7: keine Indexnamen).
SUB_ASSET_LABELS_DE: dict[str, str] = {
    "Aktien_CH_Large": "Aktien CH gross (Proxy)",
    "Aktien_CH_SmallMid": "Aktien CH klein/mittel (Proxy)",
    "Aktien_EU_Large": "Aktien Europa gross (Proxy)",
    "Aktien_US_Large": "Aktien USA gross (Proxy)",
    "Aktien_US_Small": "Aktien USA klein (Proxy)",
    "Aktien_EM": "Aktien Emerging Markets",
    "Aktien_Welt": "Aktien Welt (Proxy)",
    "Obligationen_CH_IG": "Obligationen CH Investment Grade",
    "Obligationen_Welt_IG_HedgedCHF": "Obligationen Welt IG (CHF gehedgt)",
    "Obligationen_Welt_HY": "Obligationen Welt High Yield",
    "Obligationen_EM": "Obligationen Emerging Markets",
    "Immobilien_CH": "Immobilien Schweiz (Fonds + AG)",
    "Immobilien_Welt": "Immobilien Welt (Listed REITs)",
    "Alternative_Gold": "Gold (Spot)",
    "Alternative_Krypto": "Krypto (Bitcoin)",
    "Alternative_PrivateEquity": "Private Equity (Listed)",
    "Liquiditaet_CHF": "Liquidität CHF (Proxy)",
    "Liquiditaet_USD": "Liquidität USD (T-Bill)",
}


@dataclass(frozen=True)
class BacktestBenchmarkContext:
    kind: str
    label: str
    weights_bps: dict[str, int] | None = None
    sub_weights_bps: dict[str, int] | None = None
    start_year: int | None = None
    end_year: int | None = None
    resolution_used: str = "annual"
    benchmark_fee_bps: int = 0
    # Ergebnis-Schluessel, unter dem der gewaehlte Benchmark-Pfad liegt
    # ("benchmark" oder "benchmark_sub_asset"; None ohne Benchmark).
    result_key: str | None = None
    components: tuple[dict, ...] = field(default_factory=tuple)
    # H-292 BT-09: Freigabe-Status, Herkunft (Hausmatrix-Referenz) und Passung.
    approval: str | None = None
    reference: dict | None = None
    equity_share_bps: int | None = None
    strategy_equity_share_bps: int | None = None
    suitability_warning: str | None = None
    # H-294 (D3): verbindliche Referenz bleibt neben einer explorativen Wahl sichtbar.
    binding_reference: dict | None = None
    binding_note: str | None = None

    def to_payload(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["components"] = [dict(c) for c in self.components]
        return payload


def _weights_summary(components: list[dict]) -> str:
    return " · ".join(f"{c['label']} {format_bps_as_pct(c['weight_bps'], decimals=0)}"
                      for c in components)


def _bucket_components(weights: Mapping[str, Any]) -> list[dict]:
    out = []
    for bucket in _BUCKET_ORDER:
        bps = int((weights or {}).get(bucket, 0) or 0)
        if bps > 0:
            out.append({"key": bucket, "label": _BUCKET_LABELS_DE[bucket], "weight_bps": bps})
    return out


def _sub_components(weights: Mapping[str, Any]) -> list[dict]:
    out = []
    for key in sorted(weights or {}, key=lambda k: (list(SUB_ASSET_LABELS_DE).index(k)
                                                    if k in SUB_ASSET_LABELS_DE else 999, k)):
        bps = int(weights[key] or 0)
        if bps > 0:
            out.append({"key": key, "label": SUB_ASSET_LABELS_DE.get(key, key), "weight_bps": bps})
    return out


def _equity_share_bps(ctx: BacktestBenchmarkContext) -> int | None:
    if ctx.kind == BENCHMARK_KIND_FREE_SUB_ASSET_MIX:
        weights = ctx.sub_weights_bps or {}
        total = sum(max(0, int(v)) for v in weights.values())
        equity = sum(max(0, int(v)) for k, v in weights.items() if str(k).startswith("Aktien_"))
    else:
        weights = ctx.weights_bps or {}
        total = sum(max(0, int(v)) for v in weights.values())
        equity = max(0, int(weights.get("equities", 0) or 0))
    if total <= 0:
        return None
    return int(round(equity * 10000 / total))


def _strategy_equity_share_bps(result: Mapping[str, Any]) -> int | None:
    weights = result.get("soll_weights_bps") or {}
    total = sum(max(0, int(v or 0)) for v in weights.values())
    if total <= 0:
        return None
    return int(round(max(0, int(weights.get("equities", 0) or 0)) * 10000 / total))


def _suitability_warning(benchmark_bps: int | None, strategy_bps: int | None) -> str | None:
    if benchmark_bps is None or strategy_bps is None:
        return None
    if abs(benchmark_bps - strategy_bps) <= SUITABILITY_EQUITY_GAP_BPS:
        return None
    return (
        "Benchmark passt nicht zur Strategie: Aktienanteil des Benchmarks "
        f"{format_bps_as_pct(benchmark_bps, decimals=0)} gegenüber "
        f"{format_bps_as_pct(strategy_bps, decimals=0)} in der Strategie "
        "(Abweichung über 20 Prozentpunkte). Der Vergleich ist für dieses "
        "Risikoprofil nur bedingt aussagekräftig."
    )


def reference_mismatch(result: Mapping[str, Any], reference: Mapping[str, Any]) -> str | None:
    """H-294 (D3): Grund, warum die Hausmatrix-Referenz fuer DIESES Ergebnis
    nicht verbindlich ist (Nutzung, Waehrung, datierte Version) -- sonst None."""
    if reference.get("use") != REFERENCE_USE_STRATEGY_BACKTEST:
        return "Referenz der Hausmatrix ist nicht für den Strategie-Backtest bestimmt."
    if reference.get("policy_version") is None or not reference.get("valid_from"):
        return "Referenz der Hausmatrix ohne datierte Version."
    currency = result.get("return_currency")
    if currency and str(currency) != str(reference.get("currency") or ""):
        return (
            f"Referenz der Hausmatrix gilt für {reference.get('currency') or '—'}, "
            f"der Backtest rechnet in {currency}."
        )
    return None


def _binding_note(reference: Mapping[str, Any]) -> str:
    profile = str(reference.get("profile_name") or "").strip()
    return (
        "Explorativer Vergleich; verbindliche Referenz bleibt die Hausmatrix-Version "
        f"{reference.get('policy_version')}{f' ({profile})' if profile else ''}, "
        f"gültig ab {reference.get('valid_from') or '—'}, {reference.get('currency') or '—'}."
    )


def benchmark_context_with_governance(
    result: Mapping[str, Any], *, reference: Mapping[str, Any] | None = None,
    binding_reference: Mapping[str, Any] | None = None,
) -> BacktestBenchmarkContext:
    """H-292 BT-09 / D3: Kontext inkl. Freigabe-Status und Passungspruefung.

    ``reference`` (nur, wenn der Anlageklassen-Benchmark die Referenzzeile der
    Hausmatrix IST): Herkunft ``{policy_id, policy_version, score_bucket,
    profile_name, identity}``. Jeder andere Benchmark ist frei gewaehlt.
    """
    base = benchmark_context_from_result(result)
    if base.kind == BENCHMARK_KIND_NONE:
        return base
    summary = base.label
    mismatch = reference_mismatch(result, reference) if reference is not None else None
    if mismatch:
        binding_reference, reference = None, None
    if reference is not None and base.kind == BENCHMARK_KIND_FREE_MIX:
        profile = str(reference.get("profile_name") or "").strip()
        label = f"{HOUSE_MATRIX_LABEL_PREFIX}{f' ({profile})' if profile else ''}: {summary}"
        return replace(base, kind=BENCHMARK_KIND_HOUSE_MATRIX_REFERENCE, label=label,
                       approval=APPROVAL_HOUSE_MATRIX, reference=dict(reference))
    equity = _equity_share_bps(base)
    strategy = _strategy_equity_share_bps(result)
    prefix = UNCONFIRMED_REFERENCE_LABEL_PREFIX if mismatch else FREE_CHOICE_LABEL_PREFIX
    return replace(
        base,
        label=f"{prefix[0].upper()}{prefix[1:]}: {summary}",
        approval=APPROVAL_NOT_APPROVED,
        equity_share_bps=equity,
        strategy_equity_share_bps=strategy,
        suitability_warning=_suitability_warning(equity, strategy),
        binding_reference=dict(binding_reference) if binding_reference else None,
        binding_note=mismatch or (_binding_note(binding_reference) if binding_reference else None),
    )


def benchmark_context_from_result(result: Mapping[str, Any]) -> BacktestBenchmarkContext:
    """Leitet den Benchmark-Kontext aus einem ``run_strategy_backtest``-Ergebnis ab.

    Ein Sub-Asset-Benchmark (App-Modus «Sub-Anlageklassen») hat Vorrang vor
    einem gleichzeitig angegebenen Anlageklassen-Mix -- dieselbe Regel wie die
    Anzeige in der App.
    """
    resolution = str(result.get("resolution_used") or "annual")
    fee = int(result.get("benchmark_fee_bps") or 0)
    sub_view = result.get("benchmark_sub_asset")
    sub_meta = result.get("benchmark_sub_asset_meta") or {}
    if isinstance(sub_view, Mapping) and sub_meta:
        weights = {str(k): int(v) for k, v in (sub_meta.get("sub_weights_bps") or {}).items()}
        comps = _sub_components(weights)
        return BacktestBenchmarkContext(
            kind=BENCHMARK_KIND_FREE_SUB_ASSET_MIX,
            label=_weights_summary(comps) or "—",
            sub_weights_bps=weights,
            start_year=sub_meta.get("start_year"),
            end_year=sub_meta.get("end_year"),
            resolution_used=resolution,
            benchmark_fee_bps=fee,
            result_key="benchmark_sub_asset",
            components=tuple(comps),
        )
    view = result.get("benchmark")
    if isinstance(view, Mapping):
        weights = {str(k): int(v) for k, v in (view.get("weights_bps") or {}).items()}
        comps = _bucket_components(weights)
        return BacktestBenchmarkContext(
            kind=BENCHMARK_KIND_FREE_MIX,
            label=_weights_summary(comps) or "—",
            weights_bps=weights,
            start_year=result.get("start_year"),
            end_year=result.get("end_year"),
            resolution_used=resolution,
            benchmark_fee_bps=fee,
            result_key="benchmark",
            components=tuple(comps),
        )
    return BacktestBenchmarkContext(
        kind=BENCHMARK_KIND_NONE, label="Kein Benchmark", resolution_used=resolution,
    )


def parse_sub_asset_benchmark_query(value: str | None) -> dict[str, int] | None:
    """Phase 3 (2026-06-09): Parsed Query-Param 'benchmark_sub_assets'.

    Format: 'Aktien_CH_Large:5000,Aktien_US_Large:5000,Obligationen_CH_IG:0'
    Whitespace toleriert. Leerer/None -> None (kein Sub-Asset-Benchmark).
    Ungueltige Eintraege werden geskippt (kein Crash); Endsumme wird im
    Service _normalize_sub_asset_weights normalisiert.
    """
    if not value or not value.strip():
        return None
    out: dict[str, int] = {}
    for part in value.split(","):
        if ":" not in part:
            continue
        key, bps_str = part.split(":", 1)
        key = key.strip()
        bps_str = bps_str.strip()
        if not key:
            continue
        try:
            out[key] = int(bps_str)
        except (TypeError, ValueError):
            continue
    return out or None


def _fee_label(fee_bps: Any) -> str | None:
    fee = max(0, int(fee_bps or 0))
    return format_bps_as_pct(fee, decimals=2) if fee > 0 else None


def required_notices_for_result(result: Mapping[str, Any], *, currency: str) -> list[dict[str, str]]:
    """H-292 BT-07 (D5): Pflichthinweise zu einem Backtest-Ergebnis
    (Texte: core/customer_terms.py, Abschnitt H-292 BT-07)."""
    fx = result.get("fx_conversion") or {}
    return required_notices(
        currency=currency,
        resolution_used=result.get("resolution_used"),
        fee_label=_fee_label(result.get("strategy_fee_bps")),
        fee_basis=result.get("fee_basis"),
        return_currency=result.get("return_currency"),
        converted_currencies=fx.get("converted_currencies") if isinstance(fx, Mapping) else None,
    )

# ---------------------------------------------------------------------------
# H-292 BT-16: Eingangs-Fingerabdruck (hier statt eigenem Modul, damit keine
# neue Modulkante entsteht -- Architektur-Ratsche)
# ---------------------------------------------------------------------------
# H-292 BT-16 / Entscheid D10: Eingangs-Fingerabdruck des Strategie-Backtests.
#
# Ein ausgehaendigter Backtest muss nachstellbar sein. Das Ergebnis traegt
# deshalb einen SHA-256 ueber die kanonische Form seiner Eingaben:
#
# * Parameter (angefragt und verwendet: Zeitraum, Aufloesung, Kosten,
#   Benchmark-Eingaben, Produktionsmodus),
# * Gewichte (Soll, Benchmark, Sub-Asset-Benchmark), Startkapital, risikofreier
#   Satz,
# * die Datenzeilen des verwendeten Zeitraums MIT ihrer Version (Quelle und
#   ``updated_at``; Waehrung/Renditebasis, sobald die Spalten bestehen):
#   Jahresrenditen (Top-Level und gewaehlte Sub-Assets), im Tagesmodus die
#   Kurszeilen, und die FX-Kurse des Zeitraums.
#
# Eine still ueberschriebene Datenzeile aendert damit den Fingerabdruck; ein
# archiviertes Backtest-PDF (``routers/pdf_reports.get_backtest_pdf``) bindet
# ihn ueber seinen Inhalts-Hash.
#
# Das Schema des Payloads (``BACKTEST_INPUT_EVIDENCE_KIND``) ist ein Vertrag:
# ein neues Format bekommt eine neue Kennung, ein bestehendes wird nie
# umdefiniert.
# H-294 (D10): v2 bindet zusaetzlich die Methodenversion und liefert einen
# getrennten Parameter-Hash (Datenkorrektur vs. andere Eingaben).
# v3 (22.12.): + Kostenbasis (fee_basis/benchmark_fee_basis, Vertrag mit der
# Engine H-292 BT-02/D2) -- neues Format, neue Kennung.
BACKTEST_INPUT_EVIDENCE_KIND = "ares.backtest.input.v3"
BACKTEST_METHOD_VERSION = "ares.backtest.method.2026-12-21"
BACKTEST_INPUT_EVIDENCE_HASH_SCHEME = SCHEME_V1_STR_DEFAULT  # Inventar: test_core_evidence_byte_equality

# Spalten, die das Daten-Schema-Paket (H-292 BT-01/BT-12) ergaenzt; vorher
# fehlen sie und gehen als None ein.
_OPTIONAL_RETURN_COLUMNS = ("return_currency", "return_basis")


def _year(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _annual_rows(db: Session, start: int, end: int, sub_keys: list[str]) -> list[list]:
    sub_filter = AssetClassAnnualReturn.sub_asset_class.is_(None)
    if sub_keys:
        sub_filter = or_(sub_filter, AssetClassAnnualReturn.sub_asset_class.in_(sub_keys))
    rows = (
        db.query(AssetClassAnnualReturn)
        .filter(AssetClassAnnualReturn.year >= start, AssetClassAnnualReturn.year <= end)
        .filter(sub_filter)
        .all()
    )
    out = [
        [int(r.year), str(r.asset_class or ""), r.sub_asset_class, int(r.return_bps),
         r.source, r.updated_at, *(getattr(r, c, None) for c in _OPTIONAL_RETURN_COLUMNS)]
        for r in rows
    ]
    return sorted(out, key=lambda x: [str(v) for v in x])


def _price_rows(db: Session, start_date: str, end_date: str) -> list[list]:
    rows = (
        db.query(AssetClassPriceHistory)
        .filter(AssetClassPriceHistory.price_date >= start_date,
                AssetClassPriceHistory.price_date <= end_date)
        .all()
    )
    out = [
        [str(r.asset_class or ""), str(r.price_date), int(r.close_rappen), r.currency,
         r.source, r.updated_at]
        for r in rows
    ]
    return sorted(out, key=lambda x: [str(v) for v in x])


def _fx_rows(db: Session, start_date: str, end_date: str) -> list[list]:
    rows = (
        db.query(AssetClassFxHistory)
        .filter(AssetClassFxHistory.price_date >= start_date,
                AssetClassFxHistory.price_date <= end_date)
        .all()
    )
    out = [
        [str(r.currency or ""), str(r.price_date), int(r.rate_to_chf_x10000), r.source, r.updated_at]
        for r in rows
    ]
    return sorted(out, key=lambda x: [str(v) for v in x])


def _weights(view: Any) -> Any:
    if isinstance(view, Mapping):
        return dict(view.get("weights_bps") or {}) or None
    return None


def backtest_input_evidence(
    db: Session,
    result: Mapping[str, Any],
    *,
    parameters: Mapping[str, Any],
) -> dict[str, Any]:
    """Liefert ``{"input_evidence_hash": <sha256>, "input_evidence": {...}}``.

    ``parameters`` sind die Eingaben des Aufrufers (unveraendert);
    ``result`` das Backtest-Ergebnis (verwendete Werte). Rein lesend.
    """
    start = _year(result.get("start_year"))
    end = _year(result.get("end_year"))
    resolution_used = str(result.get("resolution_used") or "")
    sub_meta = result.get("benchmark_sub_asset_meta") or {}
    sub_keys = sorted(str(k) for k in (sub_meta.get("sub_asset_keys") or []))
    # Sub-Asset-Benchmark kann eigene Jahre haben -> Fenster ueber beide.
    sub_start = _year(sub_meta.get("start_year"))
    sub_end = _year(sub_meta.get("end_year"))
    starts = [y for y in (start, sub_start) if y is not None]
    ends = [y for y in (end, sub_end) if y is not None]

    annual: list[list] = []
    prices: list[list] = []
    fx: list[list] = []
    if starts and ends:
        lo, hi = min(starts), max(ends)
        annual = _annual_rows(db, lo, hi, sub_keys)
        # Ankerjahr (Vorjahresende) gehoert zum Zeitraum: Jahres- und
        # Tagesrenditen rechnen ab dem letzten Wert des Vorjahres.
        window = (f"{lo - 1:04d}-01-01", f"{hi:04d}-12-31")
        if resolution_used == "daily":
            prices = _price_rows(db, *window)
        fx = _fx_rows(db, *window)

    payload = {
        "kind": BACKTEST_INPUT_EVIDENCE_KIND,
        "method_version": BACKTEST_METHOD_VERSION,
        "mandate_id": str(result.get("mandate_id") or ""),
        "parameters": {k: parameters[k] for k in sorted(parameters)},
        "used": {
            "start_year": start,
            "end_year": end,
            "resolution_used": resolution_used,
            "initial_value_rappen": result.get("initial_value_rappen"),
            "risk_free_bps": result.get("risk_free_bps"),
            "strategy_fee_bps": result.get("strategy_fee_bps"),
            "benchmark_fee_bps": result.get("benchmark_fee_bps"),
            # Kostenbasis (H-292 BT-02/D2): gleiche Kosten aus Vereinbarung bzw.
            # freier Eingabe ergeben ein anderes PDF (netto/brutto).
            "fee_basis": result.get("fee_basis"),
            "benchmark_fee_basis": result.get("benchmark_fee_basis"),
            "soll_weights_bps": dict(result.get("soll_weights_bps") or {}),
            "benchmark_weights_bps": _weights(result.get("benchmark")),
            "benchmark_sub_asset_meta": {
                "sub_asset_keys": sub_keys,
                "sub_weights_bps": dict(sub_meta.get("sub_weights_bps") or {}),
                "start_year": sub_start,
                "end_year": sub_end,
            } if sub_meta else None,
        },
        "data": {"annual_returns": annual, "daily_prices": prices, "fx_rates": fx},
    }
    without_data = {k: v for k, v in payload.items() if k != "data"}
    return {
        "input_evidence_hash": evidence_hash(payload, scheme=SCHEME_V1_STR_DEFAULT),
        # H-294 (D10): gleiche Parameter, anderer Daten-Hash = Datenkorrektur.
        "input_parameters_hash": evidence_hash(without_data, scheme=SCHEME_V1_STR_DEFAULT),
        "input_evidence": {
            "kind": BACKTEST_INPUT_EVIDENCE_KIND,
            "method_version": BACKTEST_METHOD_VERSION,
            "hash_scheme": BACKTEST_INPUT_EVIDENCE_HASH_SCHEME,
            "annual_return_rows": len(annual),
            "daily_price_rows": len(prices),
            "fx_rate_rows": len(fx),
        },
    }
