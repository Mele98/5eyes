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
from dataclasses import asdict, dataclass, field, replace
from fractions import Fraction
from typing import Any, Iterable, Mapping, Sequence

from sqlalchemy import or_
from sqlalchemy.orm import Session

from datetime import date as Date, timedelta

from core.backtest_relative import (  # H-314 W4-2: eine Rechenstelle (reines Blatt)
    FEW_YEARS_THRESHOLD,
    WINDOW_KEYS,
    annual_return_table,
    compute_relative_metrics,
    standard_windows,
)
from core.customer_terms import (  # C305-01: Herkunft getrennt vom Abzug
    ADVISOR_ACTION_MAINTAIN_DAILY,
    FUND_NAV_SOURCE_KIND,
    FUND_SERIES_COSTS_GROSS_TEXT,
    FUND_SERIES_DAILY_FALLBACK_TEXT,
    FUND_SERIES_NOT_SHOWN_TEXT,
    fund_costs_block,
    fund_series_used,
    FUND_SERIES_HEADERS,
    FUND_SERIES_METRIC_HEADERS,
    FUND_SERIES_TITLE,
    fund_metric_origin_rows,
    fund_series_rows,
    with_fund_series_notices,
    BACKTEST_DAILY_FALLBACK_TEXT,
    BACKTEST_DAILY_STANDARD_TEXT,
    BACKTEST_FEW_YEARS_TEXT,
    BACKTEST_FEE_SCHEDULE_APPLIED_DAILY_TEXT,
    BACKTEST_FEE_SCHEDULE_APPLIED_TEXT,
    BACKTEST_FEE_SCHEDULE_CURRENCY_TEXT,
    BACKTEST_FEE_SCHEDULE_INDEX_TEXT,
    BACKTEST_FEE_SCHEDULE_NOT_MODELLED_TEXT,
    BACKTEST_GROUP_GROSS_LABEL,
    BACKTEST_GROUP_NET_LABEL,
    BACKTEST_NO_BENCHMARK_TEXT,
    BACKTEST_NOT_EQUIVALENT_NOT_SHOWN_TEXT,
    BACKTEST_NOT_EQUIVALENT_TABLE_TEXT,
    BACKTEST_RELATIVE_NOT_MEASURABLE_TEXT,
    BACKTEST_ROLLING_GAP_TEXT,  # H-340
    BACKTEST_ROLLING_SHORT_TEXT,
    BACKTEST_ANNUAL_TABLE_GAP_TEXT,  # H-340
    BACKTEST_ANNUAL_TABLE_TEXT,  # H-340
    BACKTEST_WINDOW_GAP_NOTE_TEXT,  # H-340
    BACKTEST_WINDOW_GAPS_NOTE_TEXT,  # H-340
    BACKTEST_WINDOW_SPAN_GAP_TEXT,  # H-340
    BACKTEST_WINDOW_SPAN_TEXT,  # H-340
    gap_years_text,  # H-340
    BACKTEST_WINDOW_WHOLE_PERIOD_LABEL,  # H-340
    BACKTEST_ROUNDING_NOTE_TEXT,
    BACKTEST_TE_ZERO_TEXT,
    BACKTEST_WINDOW_LABELS,
    BACKTEST_METRIC_PCT_DECIMALS,
    VARIANT_LABELS,
    backtest_period_label,
    partial_years_notice,
    fx_carried_end_note,
    incomplete_years_text,
    trading_calendar_missing_text,
    FEE_ORIGIN_AGREED_MANDATE,
    fund_cost_basis,
    series_cost_basis,
    FEE_ORIGIN_ASSUMED,
    FEE_ORIGIN_FIRM_POLICY,
    FEE_VAT_INCLUDED,
    FEE_VAT_NOT_APPLICABLE,
    FEE_VAT_UNKNOWN,
    benchmark_fee_origin,
    cost_basis_for_origin,
    drawdown_label,
    fee_origin,
    is_agreed_origin,
    required_notices,
)
from core.presentation_rounding import format_bps_as_pct
from core.fee_agreement import (  # H-316: Gebuehr je Vergleichsseite
    CONVENTION_YEAR_END,
    FEE_SCHEDULE_CURRENCY_MISMATCH,
    FEE_ORIGIN_NONE,
    SIDE_BENCHMARK,
    SIDE_SOLL,
    SIDE_VAT_PLUS,
    SideFeeInvalid,
    benchmark_fee_notice_label,
    comparison_equivalence,
    normalize_side_fee,
    parse_side_fee_json,
    side_fee,
    side_fee_from_agreement,
    schedule_currency,
    schedule_currency_mismatch,
    side_fee_from_canonical,
    with_side_fee_notices,
)
from core.evidence import SCHEME_V1_STR_DEFAULT, evidence_hash
from core.reason_codes import DomainError, ReasonCode
from models.allocation import TargetAllocation
from models.mandates import Mandate
from models.wealth import WealthPosition
# H-292 BT-01: Datenquelle und Waehrungsumrechnung liegen in services.backtest_data;
# die Namen bleiben hier importierbar (Aufrufer und Tests).
from services.backtest_data import RETURN_BPS_DECIMALS  # A1201c-04 (Rauschgrenze Sharpe)
from services.backtest_data import (  # noqa: F401
    coverage_full_years,
    coverage_metrics_block_cause,
    coverage_partial_years,
    daily_year_coverage,
    ASSET_CLASS_DE_TO_EN,
    ASSET_CLASS_EN_TO_DE,
    ASSET_CLASS_EN_TO_DE,
    BUCKET_LABELS_DE,
    BUCKETS,
    CHF,
    DAILY_MAX_GAP_DAYS,
    FX_YEAR_END_WINDOW_DAYS,
    SEED_ANNUAL_RETURN_SOURCE,
    BacktestBlocked,
    BACKTEST_COST_BASIS_NOT_RECORDED_TEXT,
    FEE_SOURCE_SCHEDULE_NOT_MODELLED,
    FEE_BASIS_AGREEMENT,
    FEE_SOURCE_STRATEGY_BASIS_MISSING,
    FEE_BASIS_GROSS,
    FEE_BASIS_USER_INPUT,
    convert_annual_returns,
    currency_note,
    daily_return_basis_fields,
    total_return_blocked,
    exact_bps,
    FX_SOURCE_PRIORITY_VERSION,
    is_monthly_reference_fx_source,
    PRICE_SOURCE_PRIORITY_VERSION,
    daily_series_blocked,
    fx_conflict_detail,
    fx_conflict_note,
    price_source_conflict_detail,
    price_source_conflict_note,
    load_annual_return_rows,
    load_annual_returns_matrix,
    mandate_fee_vat,
    load_daily_returns_series,
    load_sub_asset_annual_returns_matrix,
    model_accrual_note,
    resolve_fee_terms,
    schedule_fee_terms,
    validate_backtest_inputs,
    # PK-36: eigene Fonds der Soll-Strategie (NAV-Reihe statt Ersatzreihe).
    FUND_SERIES_METHOD_VERSION,
    fund_instant,
    fund_series_binding,
    fund_series_binding_content,
    fund_sleeve_annual,
    soll_fund_positions,
    # [INT] BT-16 x Engine: Modelle ueber die Datenschicht (Fan-out-Ratsche <= 5).
    AssetClassAnnualReturn,
    AssetClassFxHistory,
    AssetClassPriceHistory,
)


def _reference_currency(mandate: Mandate) -> str:
    return str(getattr(mandate, "base_currency", None) or CHF).strip().upper() or CHF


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
    return _largest_remainder_bps(raw)


def _largest_remainder_bps(raw: Mapping[str, int]) -> dict[str, int]:
    """H-294 C294-07: auf 10000 bps skalieren, ohne negative Gewichte.
    Abgerundete Anteile, der Rest geht in bps-Schritten an die POSITIVEN
    Komponenten mit dem groessten Nachkommaanteil (Gleichstand: Reihenfolge).
    Ein Nullgewicht bleibt null."""
    total = sum(raw.values())
    exact = {k: v * 10000 / total for k, v in raw.items()}
    out = {k: int(math.floor(x)) for k, x in exact.items()}
    rest = 10000 - sum(out.values())
    order = sorted((k for k in raw if raw[k] > 0), key=lambda k: -(exact[k] - out[k]))
    for k in order[:rest]:
        out[k] += 1
    return out


def compound_sub_asset_wealth_path(
    initial_value_rappen: int,
    sub_weights_bps: Mapping[str, int],
    years_returns: list[tuple[int, Mapping[str, int]]],
    *,
    rebalance: bool,
    fee_bps_per_year: float = 0,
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
    # H-306 AUD-BT-01: exakte Werte fuer die Kennzahlen (Anzeige bleibt ganzzahlig).
    exact_path: list[tuple[int, float]] = []
    exact_returns: list[float] = []

    start_label = (years_returns[0][0] - 1) if years_returns else None
    initial_total = int(round(sum(sub_values.values())))
    wealth_path.append((start_label if start_label is not None else 0, initial_total))
    exact_path.append((start_label if start_label is not None else 0, float(sum(sub_values.values()))))
    sub_path.append({"year": start_label, **{k: int(round(sub_values[k])) for k in keys}})

    fee_bps_clamped = _fee_value(fee_bps_per_year)
    fee_factor = 1.0 - (fee_bps_clamped / 10000.0)

    for year, ret_map in years_returns:
        prev_total = sum(sub_values.values())
        if prev_total <= 0:
            annual_returns_bps.append(0)
            exact_returns.append(0.0)
            wealth_path.append((year, 0))
            exact_path.append((year, 0.0))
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
        exact_returns.append(exact_bps(portfolio_ret))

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
        exact_path.append((year, float(sum(sub_values.values()))))
        sub_path.append({"year": year, **{k: int(round(sub_values[k])) for k in keys}})

    return {
        "start_year_label": start_label,
        "wealth_path_rappen": wealth_path,
        "annual_returns_bps": annual_returns_bps,
        "wealth_path_exact": exact_path,
        "period_returns_exact_bps": exact_returns,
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


def _missing_years(years: Sequence[int]) -> list[int]:
    """H-306 AUD-BT-02: Jahre ohne vollstaendige Renditen ZWISCHEN dem ersten
    und dem letzten Jahr (eine Luecke, ueber die nicht verkettet werden darf)."""
    if not years:
        return []
    have = set(years)
    return [y for y in range(min(years), max(years) + 1) if y not in have]


def _latest_contiguous_block(years: Sequence[int]) -> list[int]:
    """Laengster lueckenloser Abschnitt, der am letzten Jahr endet."""
    out = [max(years)]
    have = set(years)
    while out[0] - 1 in have:
        out.insert(0, out[0] - 1)
    return out


def _format_years(years: Sequence[int]) -> str:
    return ", ".join(str(y) for y in years)


def _period_outside_data(
    start_year: int | None, end_year: int | None, available: Sequence[int], *, resolution: str,
) -> BacktestBlocked | None:
    """H-306 Rest 2: Ein gewaehlter Beginn vor dem Datenbeginn bzw. ein Ende
    nach dem Datenende wird nie still gekuerzt («Seit 2000» bei Daten ab 2003
    hiesse sonst 2003–2024 unter der Ueberschrift «Seit 2000»), sondern
    typisiert abgelehnt, mit dem verfuegbaren Zeitraum."""
    if not available:
        return None
    first, last = int(available[0]), int(available[-1])
    too_early = start_year is not None and int(start_year) < first
    too_late = end_year is not None and int(end_year) > last
    if not (too_early or too_late):
        return None
    kind = "Tageskurse" if resolution == "daily" else "vollständige Jahresrenditen"
    parts = []
    if too_early:
        parts.append(f"der Beginn {int(start_year)} liegt vor dem Datenbeginn {first}")
    if too_late:
        parts.append(f"das Ende {int(end_year)} liegt nach dem Datenende {last}")
    return BacktestBlocked(
        ReasonCode.BACKTEST_PERIOD_OUTSIDE_DATA,
        f"Zeitraum nicht verfügbar: {' und '.join(parts)}. {kind[0].upper() + kind[1:]} "
        f"liegen für {first}–{last} vor; der Backtest wird nicht still auf diesen Zeitraum "
        "gekürzt. Bitte einen Zeitraum innerhalb der Daten wählen.",
        extra={"requested_start_year": start_year, "requested_end_year": end_year,
               "available_start_year": first, "available_end_year": last, "resolution": resolution},
    )


def _data_gap_blocked(missing: Sequence[int], first: int, last: int) -> BacktestBlocked:
    return BacktestBlocked(
        ReasonCode.BACKTEST_DATA_GAP,
        f"Im gewählten Zeitraum {first}–{last} fehlen vollständige Jahresrenditen für "
        f"{_format_years(missing)} (Lücke). Ein Backtest über die Lücke hinweg würde Jahre "
        "verketten, die nicht nacheinander stattgefunden haben; er wird nicht gerechnet. Bitte "
        "einen lückenlosen Zeitraum wählen oder die fehlenden Jahresrenditen ergänzen.",
        extra={"missing_years": list(missing), "first_year": first, "last_year": last},
    )


def _daily_gaps(dates: Sequence[Date]) -> list[dict]:
    """H-310a (b): Schritte der gemeinsamen Tagesachse ueber DAILY_MAX_GAP_DAYS
    Kalendertage. ``years`` = Kalenderjahre, in denen Tage der Luecke liegen."""
    out = []
    for a, b in zip(dates, dates[1:]):
        days = (b - a).days
        if days > DAILY_MAX_GAP_DAYS:
            out.append({"from": a.isoformat(), "to": b.isoformat(), "days": days,
                        "years": list(range((a + timedelta(days=1)).year, (b - timedelta(days=1)).year + 1))})
    return out


def _gap_years(gaps: Sequence[Mapping[str, Any]]) -> list[int]:
    return sorted({y for g in gaps for y in g["years"]})


def _ch_date(iso: str) -> str:
    d = Date.fromisoformat(iso)
    return f"{d.day}.{d.month}.{d.year}"


def _daily_data_gap_blocked(gaps: Sequence[Mapping[str, Any]], first: int, last: int) -> BacktestBlocked:
    """H-310a (b): Luecke in den Tageskursen eines gewaehlten Zeitraums."""
    missing = _gap_years(gaps)
    largest = max(gaps, key=lambda g: g["days"])
    return BacktestBlocked(
        ReasonCode.BACKTEST_DATA_GAP,
        f"Im gewählten Zeitraum {first}–{last} fehlen Tageskurse: {len(gaps)} Lücke(n) von mehr als "
        f"{DAILY_MAX_GAP_DAYS} Kalendertagen ohne gemeinsamen Handelstag aller Anlageklassen (grösste "
        f"Lücke {largest['days']} Tage, {_ch_date(largest['from'])} bis {_ch_date(largest['to'])}), "
        f"betroffen {_format_years(missing)}. Ein Backtest über die Lücke hinweg würde eine "
        "Mehrtagesrendite als Tagesrendite verbuchen; er wird nicht gerechnet. Bitte einen lückenlosen "
        "Zeitraum wählen oder die fehlenden Tageskurse ergänzen.",
        extra={"missing_years": missing, "first_year": first, "last_year": last,
               "gaps": [dict(g) for g in gaps], "max_gap_days": DAILY_MAX_GAP_DAYS,
               "resolution": "daily"},
    )


# ---------------------------------------------------------------------------
# Berechnung der Pfade
# ---------------------------------------------------------------------------


def _fee_value(fee_bps_per_year: Any) -> int | float:
    """Jahreskosten in bp, auf 0..10000 begrenzt. C305-01: mit MWST ist der
    Satz nicht ganzzahlig (120 bp x 1.081 = 129.72 bp) und wird nicht auf
    ganze bp gerundet -- derselbe Faktor wie Prognose und Kostenausweis."""
    value = max(0.0, min(float(fee_bps_per_year or 0), 10000.0))
    return int(value) if value.is_integer() else value


def _schedule_fee(fee: Any) -> Any:
    """H-314 W4-3: Gebuehrenfunktion des Vermoegens (Staffel, Mindest- und
    Pauschalgebuehr; ``core.fee_schedule.WealthFee``) statt eines festen Satzes."""
    return fee if callable(getattr(fee, "annual_fee_rappen", None)) else None


def _has_fee(fee: Any) -> bool:
    return _schedule_fee(fee) is not None or _fee_value(fee) > 0


def _fee_audit(fee: Any) -> int | float:
    """Satz fuer den Audit-Trail: fester Satz bzw. effektiver Satz der Staffel
    auf dem Startvermoegen (``WealthFee.audit_bps``)."""
    schedule = _schedule_fee(fee)
    return schedule.audit_bps if schedule is not None else _fee_value(fee)


def _fee_keep(fee: Any, value: float) -> float:
    """Anteil, der nach der Jahresgebuehr bleibt: 1 - F(V)/V (Staffel auf dem
    Wert ``value``) bzw. 1 - Satz."""
    schedule = _schedule_fee(fee)
    if schedule is None:
        return 1.0 - _fee_value(fee) / 10000.0
    if value <= 0:
        return 1.0
    return max(0.0, 1.0 - schedule.annual_fee_rappen(value) / value)


def compound_wealth_path(
    initial_value_rappen: int,
    weights_bps: Mapping[str, int],
    years_returns: list[tuple[int, Mapping[str, int]]],
    *,
    rebalance: bool,
    fee_bps_per_year: float = 0,
    sleeves: Mapping[str, str] | None = None,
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
    # PK-36: ``sleeves`` {Schluessel: Bucket} -- Positionen mit eigener
    # Fondsreihe als eigene Teile des Pfads (Gewicht in ``weights_bps``, Rendite
    # in ``years_returns`` unter demselben Schluessel); ohne sleeves unveraendert.
    keys: tuple[str, ...] = BUCKETS if not sleeves else (*BUCKETS, *sorted(sleeves))
    total_weight = sum(int(weights_bps.get(b, 0) or 0) for b in keys)
    if total_weight <= 0:
        raise ValueError("Bucket-Gewichte summieren auf 0 — Backtest unmöglich.")

    def _by_bucket(values: Mapping[str, float]) -> dict[str, int]:
        if not sleeves:
            return {b: int(round(values[b])) for b in BUCKETS}
        return {b: int(round(values[b] + sum(values[k] for k in sorted(sleeves) if sleeves[k] == b)))
                for b in BUCKETS}

    # Initial-Bucket-Werte (gerundet auf Rappen). Round-Off geht auf liquidity.
    bucket_values: dict[str, float] = {}
    allocated = 0
    for b in keys:
        share = (int(weights_bps.get(b, 0) or 0) / total_weight)
        amount = int(round(initial_value_rappen * share))
        bucket_values[b] = float(amount)
        allocated += amount
    # Korrigiere Rundungsdifferenz
    bucket_values["liquidity"] += float(initial_value_rappen - allocated)

    wealth_path: list[tuple[int, int]] = []
    annual_returns_bps: list[int] = []
    bucket_path: list[dict] = []
    # H-306 AUD-BT-01: exakte Werte fuer die Kennzahlen (Anzeige bleibt ganzzahlig).
    exact_path: list[tuple[int, float]] = []
    exact_returns: list[float] = []

    start_label = (years_returns[0][0] - 1) if years_returns else None
    initial_total = int(round(sum(bucket_values.values())))
    wealth_path.append((start_label if start_label is not None else 0, initial_total))
    exact_path.append((start_label if start_label is not None else 0, float(sum(bucket_values.values()))))
    bucket_path.append({"year": start_label, **_by_bucket(bucket_values)})

    # Bug-#8a (2026-06-07): Gebuehrenfaktor pro Jahr clampen, damit absurde
    # Eingaben (negativ oder >100%) die Pfade nicht zerstoeren.
    # H-314 W4-3: mit Staffel haengt der Faktor vom Jahresendwert vor Gebuehren ab.
    fee_bps_clamped = _fee_audit(fee_bps_per_year)
    schedule = _schedule_fee(fee_bps_per_year)
    fee_factor = _fee_keep(fee_bps_per_year, 0.0) if schedule is None else None

    for year, ret_map in years_returns:
        prev_total = sum(bucket_values.values())
        if prev_total <= 0:
            # Totalverlust-Pfad: alle Werte 0
            annual_returns_bps.append(0)
            exact_returns.append(0.0)
            wealth_path.append((year, 0))
            exact_path.append((year, 0.0))
            bucket_path.append({"year": year, **{b: 0 for b in BUCKETS}})
            continue

        # Anwenden der Bucket-Returns
        new_values = {
            b: bucket_values[b] * (1.0 + float(ret_map.get(b, 0) or 0) / 10000.0)
            for b in keys
        }
        # Bug-#8a: Jahres-Fee proportional auf alle Buckets anwenden (TER
        # wirkt am NAV, nicht selektiv auf einzelne Klassen).
        factor = fee_factor if schedule is None else _fee_keep(schedule, sum(new_values.values()))
        if factor != 1.0:
            new_values = {b: v * factor for b, v in new_values.items()}
        new_total = sum(new_values.values())
        portfolio_ret = (new_total - prev_total) / prev_total
        annual_returns_bps.append(int(round(portfolio_ret * 10000)))
        exact_returns.append(exact_bps(portfolio_ret))

        if rebalance:
            # Reset Bucket-Werte auf Soll-Gewichte des neuen Total-Wealth
            bucket_values = {}
            allocated_f = 0.0
            for b in keys:
                share = int(weights_bps.get(b, 0) or 0) / total_weight
                bucket_values[b] = new_total * share
                allocated_f += bucket_values[b]
            # mini-Korrektur für float-drift auf liquidity
            bucket_values["liquidity"] += new_total - allocated_f
        else:
            bucket_values = new_values

        total_int = int(round(sum(bucket_values.values())))
        wealth_path.append((year, total_int))
        exact_path.append((year, float(sum(bucket_values.values()))))
        bucket_path.append({"year": year, **_by_bucket(bucket_values)})

    return {
        "start_year_label": start_label,
        "wealth_path_rappen": wealth_path,
        "annual_returns_bps": annual_returns_bps,
        "wealth_path_exact": exact_path,
        "period_returns_exact_bps": exact_returns,
        "bucket_path_rappen": bucket_path,
        "fee_bps_per_year": fee_bps_clamped,
    }


# ---------------------------------------------------------------------------
# Metriken
# ---------------------------------------------------------------------------


# A1201c-04: Datenaufloesung der Renditen in bp (RETURN_BPS_DECIMALS Stellen).
SHARPE_RESOLUTION_BPS = Fraction(1, 10 ** RETURN_BPS_DECIMALS)


def _excess_return_sharpe_x100(
    returns_bps: Sequence[float], risk_free_bps: Sequence[float], periods_per_year: int,
) -> int | None:
    """BT-05: Sharpe = Mittel(r_t - rf_t) / Std(r_t - rf_t) * sqrt(Perioden p.a.),
    rf_t = risikofreie Rendite derselben Periode. Unter 2 Perioden, bei
    Streuung 0 oder ungleich langen Reihen keine Kennzahl (None)."""
    if len(returns_bps) != len(risk_free_bps) or len(returns_bps) < 2:
        return None
    # A1201b P3-2: «keine Streuung» exakt bestimmen -- die Ueberrenditen als
    # Brueche der gespeicherten Dezimalwerte (repr), nie ueber Gleitkomma-
    # Subtraktion (93.4567 konstant ergab sonst einmal 93.45670000000001 und
    # eine Sharpe-Ratio von 10^16). Die Kennzahl selbst wie bisher.
    exact = [Fraction(repr(float(r))) - Fraction(repr(float(f))) for r, f in zip(returns_bps, risk_free_bps)]
    if len(set(exact)) == 1:
        return None
    # A1201c-04: Rauschgrenze. Renditen sind auf SHARPE_RESOLUTION_BPS
    # gerundet; je Ueberrendite (r - rf) ist der Rundungsfehler hoechstens eine
    # Einheit q. Streuung allein aus Rundung hat Summe (e - Mittel)^2 <= n * q^2.
    # Liegt die exakte Quadratsumme darunter (oder gleich), ist die Streuung
    # nicht von der Rundung unterscheidbar: nicht messbar (kein absurder Wert).
    mean_exact = sum(exact, Fraction(0)) / len(exact)
    if sum(((e - mean_exact) ** 2 for e in exact), Fraction(0)) <= len(exact) * SHARPE_RESOLUTION_BPS ** 2:
        return None
    excess = [float(r) - float(f) for r, f in zip(returns_bps, risk_free_bps)]
    mean = sum(excess) / len(excess)
    sd = math.sqrt(sum((e - mean) ** 2 for e in excess) / (len(excess) - 1))
    if sd <= 0:  # nur Gleitkomma-Unterlauf trotz exakter Streuung > 0
        return None
    return int(round(mean / sd * math.sqrt(periods_per_year) * 100))


# H-294 C294-03: «nicht messbar» ist nicht «kein Risiko/Ertrag». Nicht
# messbare Kennzahlen sind None, mit Grund in ``metric_notes``.
NOTE_NO_OBSERVATIONS = "Keine Renditebeobachtung: Kennzahlen nicht messbar."
NOTE_ONE_OBSERVATION = "Weniger als zwei Renditebeobachtungen: Volatilität und Sharpe-Ratio nicht messbar."
NOTE_NO_START_VALUE = "Kein positiver Startwert: Rendite nicht definiert."
NOTE_NO_DISPERSION = ("Keine Streuung der Überrenditen über der Rundung der Daten: "
                      "Sharpe-Ratio nicht messbar.")
# [INT] K-25a x H-294: ohne risikofreien Satz keine Sharpe-Ratio (eigener Grund).
NOTE_NO_RISK_FREE = "Kein risikofreier Satz: Sharpe-Ratio nicht ausgewiesen."
RISK_FREE_BASIS_HISTORICAL = "historical_liquidity_same_period"


def _empty_metrics() -> dict:
    return {
        "cagr_bps": None, "vol_bps": None, "sharpe_x100": None, "max_drawdown_bps": None,
        "best_year_bps": None, "best_year_label": None, "worst_year_bps": None,
        "worst_year_label": None, "win_rate_x100": None, "total_return_bps": None,
        "start_value_rappen": None, "end_value_rappen": None, "years_count": 0,
        "positive_years": 0, "negative_years": 0,
        "metric_notes": {"all": NOTE_NO_OBSERVATIONS},
    }


def _measurability_notes(metrics: dict, n_returns: int) -> dict:
    notes: dict[str, str] = {}
    if metrics.get("cagr_bps") is None or metrics.get("total_return_bps") is None:
        notes["cagr_bps"] = notes["total_return_bps"] = NOTE_NO_START_VALUE
    if n_returns < 2:
        notes["vol_bps"] = notes["sharpe_x100"] = NOTE_ONE_OBSERVATION
    elif metrics.get("sharpe_x100") is None:
        no_rate = "risk_free_bps" in metrics and metrics["risk_free_bps"] is None
        notes["sharpe_x100"] = NOTE_NO_RISK_FREE if no_rate else NOTE_NO_DISPERSION
    metrics["metric_notes"] = notes
    return metrics


# H-294 C294-02: gespeicherte Definitionsversion der Sharpe-Ratio.
SHARPE_DEFINITION_VERSION = "mean_excess_over_sd_v2"


def _risk_free_per_period(
    risk_free_bps: int | float | Sequence[int], n: int, periods_per_year: int,
) -> list[float]:
    """Satz je Periode: eine Folge bleibt (historisch, BT-05); ein konstanter
    Jahressatz wird geometrisch auf die Periode umgerechnet."""
    if not isinstance(risk_free_bps, (int, float)):
        return [float(x) for x in risk_free_bps]
    per = ((1.0 + float(risk_free_bps) / 10000.0) ** (1.0 / periods_per_year) - 1.0) * 10000.0
    return [per] * n


def _risk_free_fields(risk_free_bps: int | float | Sequence[int] | None, periods_per_year: int) -> dict:
    """[INT] K-25a x BT-05: Satz in den Kennzahlen immer als Jahressatz (bps).
    Eine Folge (historisch je Periode) wird als Mittel p.a. ausgewiesen und als
    historische Basis gekennzeichnet; ``None`` bleibt ``None`` (K-25a)."""
    if risk_free_bps is None or isinstance(risk_free_bps, (int, float)):
        return {"risk_free_bps": None if risk_free_bps is None else int(risk_free_bps)}
    seq = [float(x) for x in risk_free_bps]
    mean = int(round(sum(seq) / len(seq) * periods_per_year)) if seq else None
    return {"risk_free_bps": mean, "risk_free_basis": RISK_FREE_BASIS_HISTORICAL}


def compute_metrics(
    wealth_path_rappen: list[tuple[int, float]],
    annual_returns_bps: Sequence[float],
    *,
    risk_free_bps: int | Sequence[float] | None,
) -> dict:
    """Klassische Asset-Manager-Backtest-Metriken.

    Args:
        wealth_path_rappen: [(year, total_rappen), ...] inkl. Startwert
            (also len == n_years + 1)
        annual_returns_bps: jährliche Portfolio-Returns in bps
            (len == n_years)
        risk_free_bps: Annualisierte risikolose Rate für Sharpe (K-25a: kein
            Festwert; None = kein Satz verfügbar -> sharpe_x100 ist None).
            H-292 BT-05: eine Folge = risikofreie Rendite JE PERIODE (historische
            Liquiditaetsrendite desselben Jahres); dann Sharpe =
            Mittel(r_t - rf_t) / Std(r_t - rf_t), ohne Look-ahead.

    Returns:
        Alle Werte als Integer (bps oder x100 wo dezimale Präzision nötig):
        cagr_bps, vol_bps, sharpe_x100, max_drawdown_bps, best_year_bps,
        best_year_label, worst_year_bps, worst_year_label, win_rate_x100,
        total_return_bps, start_value_rappen, end_value_rappen,
        years_count, positive_years, negative_years

    H-306 AUD-BT-01: Pfad und Renditen duerfen (und sollen) die exakten
    Gleitkommawerte sein (``wealth_path_exact`` / ``period_returns_exact_bps``);
    gerundet wird erst in den ausgegebenen Kennzahlen.
    """
    if not wealth_path_rappen or not annual_returns_bps:
        return _empty_metrics()

    start_value = float(wealth_path_rappen[0][1])
    end_value = float(wealth_path_rappen[-1][1])
    n_years = len(annual_returns_bps)

    # CAGR — Compound Annual Growth Rate
    if start_value > 0 and end_value > 0 and n_years > 0:
        cagr = (end_value / start_value) ** (1.0 / n_years) - 1.0
        cagr_bps = int(round(cagr * 10000))
    elif start_value > 0 and n_years > 0:
        cagr_bps = -10000  # H-294 C294-01: Totalverlust ist −100 % p.a., nicht 0 %
    else:
        cagr_bps = None  # C294-03: ohne positiven Startwert nicht definiert

    # Annualisierte Volatilität — Stichproben-StdDev der jährlichen Returns
    if n_years >= 2:
        mean = sum(annual_returns_bps) / n_years
        var = sum((r - mean) ** 2 for r in annual_returns_bps) / (n_years - 1)
        vol = math.sqrt(var)
        vol_bps = int(round(vol))
    else:
        vol_bps = None  # C294-03: eine Beobachtung -> nicht messbar (nicht 0)

    # Sharpe (annualisiert). H-294 C294-02: auch mit konstantem Satz Mittelwert
    # und Streuung DERSELBEN periodischen Ueberrenditen (nicht CAGR / Vol).
    # K-25a: ohne risikofreien Satz keine Kennzahl.
    sharpe_x100 = None if risk_free_bps is None else _excess_return_sharpe_x100(
        annual_returns_bps, _risk_free_per_period(risk_free_bps, n_years, 1), 1,
    )

    # Max-Drawdown über den Wealth-Pfad
    peak = 0.0
    max_dd = 0.0
    for _yr, value in wealth_path_rappen:
        peak = max(peak, float(value))
        if peak > 0:
            dd = (peak - float(value)) / peak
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
        total_return_bps = None  # C294-03

    return _measurability_notes({
        "cagr_bps": cagr_bps,
        "vol_bps": vol_bps,
        "sharpe_x100": sharpe_x100,
        **_risk_free_fields(risk_free_bps, 1),
        "max_drawdown_bps": max_dd_bps,
        "best_year_bps": int(round(annual_returns_bps[best_idx])),
        "best_year_label": best_year_label,
        "worst_year_bps": int(round(annual_returns_bps[worst_idx])),
        "worst_year_label": worst_year_label,
        "win_rate_x100": win_rate_x100,
        "total_return_bps": total_return_bps,
        "start_value_rappen": int(round(start_value)),
        "end_value_rappen": int(round(end_value)),
        "years_count": n_years,
        "positive_years": positive,
        "negative_years": negative,
    }, n_years)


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


def compound_daily_path(
    initial_value_rappen: int,
    weights_bps: Mapping[str, int],
    anchor_date: Date,
    series: list[tuple[Date, Mapping[str, int]]],
    *,
    rebalance: bool,
    fee_bps_per_year: float = 0,
) -> dict:
    """Wie compound_wealth_path, aber täglich + Rebalancing nur am Jahreswechsel.

    Args:
        rebalance: True = beim ersten Handelstag eines neuen Kalenderjahres
            zurück auf Soll-Gewichte (Compounding bleibt täglich).
            False = passive Drift (Buy-and-Hold) über den ganzen Zeitraum.
        fee_bps_per_year: H-292 BT-02 -- dieselben Jahreskosten wie im
            Jahresmodus, zeitanteilig abgegrenzt: je Schritt Faktor
            (1 - f) ** (Jahresanteil des Schritts). Ueber ein volles
            Kalenderjahr ergibt das genau (1 - f) wie in compound_wealth_path.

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

    fee_bps_clamped = _fee_audit(fee_bps_per_year)
    has_fee = _has_fee(fee_bps_per_year)
    bucket_values = _alloc_to_weights(float(initial_value_rappen))
    wealth_path: list[tuple[float, int]] = [
        (_float_year_label(anchor_date), int(round(sum(bucket_values.values()))))
    ]
    # H-306 AUD-BT-01: exakter Pfad + exakte Tagesrenditen fuer die Kennzahlen.
    exact_path: list[tuple[float, float]] = [
        (_float_year_label(anchor_date), float(sum(bucket_values.values())))
    ]
    period_returns_bps: list[int] = []
    exact_returns: list[float] = []
    prev_year = anchor_date.year
    prev_label = _float_year_label(anchor_date)

    for d, ret_map in series:
        if rebalance and d.year != prev_year:
            bucket_values = _alloc_to_weights(sum(bucket_values.values()))
        prev_total = sum(bucket_values.values())
        if prev_total <= 0:
            period_returns_bps.append(0)
            exact_returns.append(0.0)
            wealth_path.append((_float_year_label(d), 0))
            exact_path.append((_float_year_label(d), 0.0))
            prev_year = d.year
            continue
        label = _float_year_label(d)
        bucket_values = {
            b: bucket_values[b] * (1.0 + float(ret_map.get(b, 0) or 0) / 10000.0)
            for b in BUCKETS
        }
        # H-314 W4-3: Staffel zeitanteilig auf dem Wert vor Gebuehren (fester
        # Satz: (1 - f) ** Jahresanteil wie bisher).
        if has_fee:
            step_fee = _fee_keep(fee_bps_per_year, sum(bucket_values.values())) ** max(0.0, label - prev_label)
            bucket_values = {b: v * step_fee for b, v in bucket_values.items()}
        new_total = sum(bucket_values.values())
        period_returns_bps.append(int(round((new_total - prev_total) / prev_total * 10000)))
        exact_returns.append(exact_bps((new_total - prev_total) / prev_total))
        wealth_path.append((label, int(round(new_total))))
        exact_path.append((label, float(new_total)))
        prev_year = d.year
        prev_label = label

    return {
        "wealth_path_rappen": wealth_path,
        "annual_returns_bps": period_returns_bps,
        "wealth_path_exact": exact_path,
        "period_returns_exact_bps": exact_returns,
        "fee_bps_per_year": fee_bps_clamped,
    }


# Codex H-333 C-H333-02: ob ein Kalenderjahr voll ist, entscheidet allein der
# Handelskalender der benoetigten Reihen (services.backtest_year_coverage,
# einmal je Lauf, gespeichert in ``period_dates["year_coverage"]``); keine
# Datumstoleranz und keine Heuristik «ab 28.12.».


def _date_of_label(label: float) -> Date:
    """Umkehrung von ``_float_year_label`` (auf den Kalendertag gerundet)."""
    year = int(math.floor(float(label)))
    days_in_year = (Date(year + 1, 1, 1) - Date(year, 1, 1)).days
    return Date(year, 1, 1) + timedelta(days=int(round((float(label) - year) * days_in_year)))


def _calendar_year_returns(
    wealth_path: list[tuple[float, float]],
    full_years: Iterable[int] | None = None,
) -> tuple[list[tuple[int, float]], list[dict]]:
    """(vollstaendige Jahre [(jahr, rendite_bps)], Teilperioden [{year,
    return_bps, from_label, to_label, from_date, to_date}]). Basis eines
    Jahres ist die letzte Beobachtung davor (Ankertag oder Vorjahresende).
    H-306 AUD-BT-01: die Jahresrenditen bleiben exakt (Gleitkomma-bps);
    gerundet wird in der Ausgabe. H-318a F-3: eine Teilperiode ist die
    Rendite vom Basis- bis zum letzten Kurstag, nicht annualisiert.
    C-H333-02: voll ist ein Jahr nur laut ``full_years`` (Entscheidung aus dem
    Handelskalender); ohne Entscheidung ist jedes Jahr eine Teilperiode."""
    full = frozenset(full_years or ())
    by_year: dict[int, list[tuple[float, float]]] = {}
    for label, value in wealth_path[1:]:
        by_year.setdefault(int(math.floor(float(label))), []).append((float(label), float(value)))
    yearly: list[tuple[int, float]] = []
    partial: list[dict] = []
    prev_label, prev_val = float(wealth_path[0][0]), float(wealth_path[0][1])
    years = sorted(by_year)
    for yr in years:
        end_label, end_val = by_year[yr][-1]
        if prev_val > 0:
            ret = exact_bps((end_val - prev_val) / prev_val)
            if yr in full:
                yearly.append((yr, ret))
            else:
                partial.append({"year": yr, "return_bps": int(round(ret)),
                                "from_label": round(prev_label, 4), "to_label": round(end_label, 4),
                                "from_date": _date_of_label(prev_label).isoformat(),
                                "to_date": _date_of_label(end_label).isoformat()})
        prev_label, prev_val = end_label, end_val
    return yearly, partial


def _year_returns(wealth_path: list[tuple[float, float]], full_years: Iterable[int] | None):
    """H-340 C-H340-03: einzige Weiche zur Jahresentscheidung: genau die
    uebergebene Liste. int4c K1 (#1175 x #1178, C-H333-02): ohne Liste gibt es
    keine Datumsregel mehr -- kein Jahr ist voll (fail-closed); der Tageslauf
    uebergibt immer ``_daily_full_year_decision``."""
    return _calendar_year_returns(wealth_path, full_years)


# H-294: hoechstens DAILY_MAX_GAP_DAYS Kalendertage zwischen zwei Beobachtungen,
# damit eine Rendite als Tagesrendite gilt (Definition und Begruendung in
# services.backtest_data; dieselbe Grenze fuer Anker, Luecke und Annualisierung).


def _daily_annualization_check(
    wealth_path: list[tuple[float, int]], n_returns: int, periods_per_year: int,
) -> dict:
    """Annualisierungsbasis der Tagesrenditen. ``status``: "ok" (Abstaende
    hoechstens DAILY_MAX_GAP_DAYS), "gaps" (groessere Luecke: keine sqrt(252)-
    Annualisierung) oder "unchecked" (Pfad passt nicht zu den Renditen,
    nur direkte Aufrufer)."""
    out = {"periods_per_year": periods_per_year, "max_gap_days": None, "status": "unchecked"}
    if len(wealth_path) != n_returns + 1 or n_returns < 1:
        return out
    labels = [float(label) for label, _v in wealth_path]
    max_gap = max(round((b - a) * 365.25) for a, b in zip(labels, labels[1:]))
    out["max_gap_days"] = int(max_gap)
    out["status"] = "gaps" if max_gap > DAILY_MAX_GAP_DAYS else "ok"
    return out


def compute_metrics_daily(
    wealth_path_rappen: list[tuple[float, float]],
    period_returns_bps: Sequence[float],
    *,
    risk_free_bps: int | Sequence[float] | None,
    periods_per_year: int = DAILY_PERIODS_PER_YEAR,
    full_years: Iterable[int] | None = None,
) -> dict:
    """Asset-Manager-Metriken für den täglichen Pfad.

    Output-Keys identisch zu compute_metrics. Unterschiede zur Annual-Variante:
    - CAGR aus echtem Datums-Span (float-Jahr-Differenz der Endpunkte).
    - Volatilität aus TAGES-Returns × √periods_per_year (Annualisierung).
    - Max-Drawdown über den vollen täglichen Pfad.
    - Best/Worst-JAHR + Win-Rate aus Year-End-Aggregation (Asset-Manager-Konvention).
    """
    if not wealth_path_rappen or not period_returns_bps:
        return _empty_metrics()

    start_value = float(wealth_path_rappen[0][1])
    end_value = float(wealth_path_rappen[-1][1])
    span_years = float(wealth_path_rappen[-1][0]) - float(wealth_path_rappen[0][0])

    # CAGR aus Datums-Span
    if start_value > 0 and end_value > 0 and span_years > 0:
        cagr = (end_value / start_value) ** (1.0 / span_years) - 1.0
        cagr_bps = int(round(cagr * 10000))
    elif start_value > 0 and span_years > 0:
        cagr_bps = -10000  # H-294 C294-01: Totalverlust ist −100 % p.a., nicht 0 %
    else:
        cagr_bps = None  # C294-03: ohne positiven Startwert/Zeitspanne nicht definiert

    # Annualisierte Volatilität aus Tages-Returns
    n = len(period_returns_bps)
    if n >= 2:
        mean = sum(period_returns_bps) / n
        var = sum((r - mean) ** 2 for r in period_returns_bps) / (n - 1)
        vol_bps = int(round(math.sqrt(var) * math.sqrt(periods_per_year)))
    else:
        vol_bps = None  # C294-03

    # BT-05 / H-294 C294-02: Tages-Ueberrenditen gegen den Satz derselben Periode.
    # K-25a: ohne risikofreien Satz keine Kennzahl.
    sharpe_x100 = None if risk_free_bps is None else _excess_return_sharpe_x100(
        period_returns_bps, _risk_free_per_period(risk_free_bps, n, periods_per_year), periods_per_year,
    )

    # H-294: Luecken in der gemeinsamen Tagesachse erzeugen Mehrtagesrenditen;
    # die werden nicht ungeprueft mit sqrt(252) als Tagesrenditen annualisiert.
    annualization = _daily_annualization_check(wealth_path_rappen, n, periods_per_year)
    gap_note = None
    if annualization["status"] == "gaps":
        vol_bps = sharpe_x100 = None
        gap_note = (
            f"Lücken in der Tagesreihe (grösste Lücke {annualization['max_gap_days']} Tage): "
            "Mehrtagesrenditen sind nicht als Tagesrenditen annualisierbar; Volatilität und "
            "Sharpe-Ratio werden nicht ausgewiesen."
        )

    # Max-Drawdown über täglichen Pfad
    peak = 0.0
    max_dd = 0.0
    for _label, value in wealth_path_rappen:
        peak = max(peak, float(value))
        if peak > 0:
            max_dd = max(max_dd, (peak - float(value)) / peak)
    max_dd_bps = int(round(max_dd * 10000))

    # H-294 C294-06 / C-H333-02: Jahresrenditen nur fuer volle Kalenderjahre
    # laut Handelskalender (``full_years``, services.backtest_year_coverage:
    # Basis = letzter Handelstag des Vorjahres, Ende = letzter Handelstag des
    # Jahres). Der Ankertag ist Basis, keine Jahresrendite; Teilperioden stehen
    # gesondert in partial_periods.
    yearly, partial_periods = _year_returns(wealth_path_rappen, full_years)  # H-340

    if yearly:
        best = max(yearly, key=lambda t: t[1])
        worst = min(yearly, key=lambda t: t[1])
        positive = sum(1 for _y, r in yearly if r > 0)
        negative = sum(1 for _y, r in yearly if r < 0)
        years_count = len(yearly)
        win_rate_x100 = int(round(positive / years_count * 10000))
        best_year_bps, best_year_label = int(round(best[1])), best[0]
        worst_year_bps, worst_year_label = int(round(worst[1])), worst[0]
    else:
        positive = negative = years_count = 0
        win_rate_x100 = None  # C294-03: kein Jahr -> nicht messbar
        best_year_bps = worst_year_bps = None
        best_year_label = worst_year_label = None

    total_return_bps = int(round((end_value - start_value) / start_value * 10000)) if start_value > 0 else None

    metrics = _measurability_notes({
        "cagr_bps": cagr_bps,
        "vol_bps": vol_bps,
        "sharpe_x100": sharpe_x100,
        **_risk_free_fields(risk_free_bps, periods_per_year),
        "max_drawdown_bps": max_dd_bps,
        "best_year_bps": best_year_bps,
        "best_year_label": best_year_label,
        "worst_year_bps": worst_year_bps,
        "worst_year_label": worst_year_label,
        "win_rate_x100": win_rate_x100,
        "total_return_bps": total_return_bps,
        "start_value_rappen": int(round(start_value)),
        "end_value_rappen": int(round(end_value)),
        "years_count": years_count,
        "positive_years": positive,
        "negative_years": negative,
        "partial_periods": partial_periods,
        "annualization": annualization,
    }, n)
    if gap_note:
        metrics["metric_notes"]["vol_bps"] = metrics["metric_notes"]["sharpe_x100"] = gap_note
    return metrics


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
    risk_free_bps: int | Sequence[int] | None,
    fee_bps_per_year: float = 0,
    full_years: Iterable[int] | None = None,
) -> dict:
    """Rebal- + No-Rebal-Pfad für den Daily-Modus inkl. Metriken (Vollpfad)
    und downgesampelten Chart-Pfaden. BT-02: Kosten wie im Jahresmodus; bei
    Kosten > 0 zusaetzlich der ``gross``-Block (gleicher Pfad ohne Kosten)."""

    def _views(fee: float) -> dict:
        views = {}
        for key, rebal in (("rebalanced", True), ("no_rebalance", False)):
            path = compound_daily_path(
                initial_value_rappen, weights_bps, anchor_date, series,
                rebalance=rebal, fee_bps_per_year=fee,
            )
            full_wealth = path["wealth_path_rappen"]
            # H-306 AUD-BT-01: Kennzahlen aus dem exakten Pfad, nicht aus Rappen-/bp-Rundungen.
            metrics = compute_metrics_daily(
                path["wealth_path_exact"], path["period_returns_exact_bps"], risk_free_bps=risk_free_bps,
                full_years=full_years,  # H-340: dieselbe Jahresentscheidung in jeder Variante
            )
            drawdown_full = compute_drawdown_path_float(full_wealth)
            exact = path["wealth_path_exact"]
            yearly, partial = _year_returns(exact, full_years)
            views[key] = {
                "wealth_path_rappen": _downsample_points(full_wealth, MAX_PATH_POINTS, 1),
                "annual_returns_bps": path["annual_returns_bps"],
                "drawdown_path_bps": _downsample_points(drawdown_full, MAX_PATH_POINTS, "drawdown_bps"),
                "metrics": metrics,
                # H-314 W4-2: Tagesrenditen (TE/IR mit sqrt(252)) und volle Kalenderjahre.
                EXACT_KEY: {"periods_per_year": DAILY_PERIODS_PER_YEAR,
                            "labels": [float(label) for label, _v in exact[1:]],
                            "returns": list(path["period_returns_exact_bps"]),
                            "span_years": float(exact[-1][0]) - float(exact[0][0]) if len(exact) > 1 else 0.0,
                            "yearly": yearly, "partial": partial},
            }
        return views

    out = {"weights_bps": dict(weights_bps), "fee_bps_per_year": _fee_audit(fee_bps_per_year)}
    out.update(_views(fee_bps_per_year))
    if _has_fee(fee_bps_per_year):
        out["gross"] = _views(0)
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

    None wenn weights leer ist oder Summe 0. Rest-bps nach groesstem
    Nachkommaanteil auf positive Klassen (C294-07).
    """
    if not weights:
        return None
    raw = {b: max(0, int(weights.get(b, 0) or 0)) for b in BUCKETS}
    total = sum(raw.values())
    if total <= 0:
        return None
    # Normalisieren auf 10000; Rundungsrest nach groesstem Nachkommaanteil auf
    # positive Klassen (H-294 C294-07: nie negative Liquiditaet).
    return _largest_remainder_bps(raw)


#: H-314 W4-2: exakte Periodenrenditen je Pfad fuer relative Kennzahlen und
#: Jahrestabelle -- nur intern, ``run_strategy_backtest`` entfernt den
#: Schluessel vor der Ausgabe (Payload unveraendert schlank).
EXACT_KEY = "_exact"


def _annual_variant(path: dict, risk_free_bps: int | Sequence[int] | None) -> dict:
    """Ein Pfad (Jahreswerte) mit Kennzahlen und Drawdown wie bisher."""
    return {
        "wealth_path_rappen": path["wealth_path_rappen"],
        "annual_returns_bps": path["annual_returns_bps"],
        "drawdown_path_bps": compute_drawdown_path_bps(path["wealth_path_rappen"]),
        "metrics": compute_metrics(path["wealth_path_exact"], path["period_returns_exact_bps"],
                                   risk_free_bps=risk_free_bps),
        EXACT_KEY: {"periods_per_year": 1,
                    "labels": [int(y) for y, _v in path["wealth_path_exact"][1:]],
                    "returns": list(path["period_returns_exact_bps"])},
    }


def _build_path_views(
    initial_value_rappen: int,
    weights_bps: Mapping[str, int],
    years_data: list[tuple[int, Mapping[str, int]]],
    risk_free_bps: int | Sequence[int] | None,
    fee_bps_per_year: float = 0,
    sleeves: Mapping[str, tuple[str, Any]] | None = None,
) -> dict:
    """Erzeugt sowohl Rebal als auch No-Rebal Pfad + Metriken + Drawdown-Pfad.

    PK-36: ``sleeves`` {Schluessel: (Bucket, Gewicht in bp als Bruch)} --
    Positionen mit eigener Fondsreihe; ihr Gewicht wird exakt aus dem Bucket
    herausgeloest (gemeinsamer Nenner, ganze Einheiten).

    Bug-#8a (2026-06-07): `fee_bps_per_year` wird an `compound_wealth_path`
    durchgereicht. Damit der Berater Brutto vs. Netto vergleichen kann,
    liefert die Funktion bei fee>0 zusaetzlich einen `gross`-Block (gleicher
    Backtest mit fee=0).
    """
    path_weights, sleeve_buckets = _sleeve_weights(weights_bps, sleeves)

    def variants(fee) -> dict:
        return {key: _annual_variant(compound_wealth_path(
                    initial_value_rappen, path_weights, years_data, rebalance=rebal, fee_bps_per_year=fee,
                    sleeves=sleeve_buckets,
                ), risk_free_bps)
                for key, rebal in (("rebalanced", True), ("no_rebalance", False))}

    view = {"weights_bps": dict(weights_bps), "fee_bps_per_year": _fee_audit(fee_bps_per_year),
            **variants(fee_bps_per_year)}
    if _has_fee(fee_bps_per_year):
        view["gross"] = variants(0)
    return view


def _sleeve_weights(weights_bps: Mapping[str, int], sleeves: Mapping[str, tuple[str, Any]] | None
                    ) -> tuple[Mapping[str, int], dict[str, str] | None]:
    """PK-36: ganze Gewichtseinheiten fuer Buckets und Sleeves (Summe = Summe
    der Bucketgewichte x gemeinsamer Nenner); ohne Sleeves unveraendert."""
    if not sleeves:
        return weights_bps, None
    scale = 1
    for _bucket, weight in sleeves.values():
        scale = math.lcm(scale, Fraction(weight).denominator)
    units = {b: int(weights_bps.get(b, 0) or 0) * scale for b in BUCKETS}
    for key, (bucket, weight) in sleeves.items():
        part = Fraction(weight) * scale
        units[bucket] -= int(part)
        units[key] = int(part)
    if any(v < 0 for v in units.values()):
        raise ValueError("Fondsanteil groesser als das Bucketgewicht.")
    return units, {key: bucket for key, (bucket, _w) in sleeves.items()}


def _build_sub_asset_path_views(
    initial_value_rappen: int,
    sub_weights_bps: Mapping[str, int],
    sub_years_data: list[tuple[int, Mapping[str, int]]],
    risk_free_bps: int | Sequence[int] | None,
    fee_bps_per_year: float = 0,
) -> dict:
    """Sub-Asset-Variante von _build_path_views.

    Liefert rebalanced + no_rebalance + (bei fee>0) gross-Block, analog
    zur Top-Level-Variante.
    """
    def run(rebal: bool, fee) -> dict:
        return compound_sub_asset_wealth_path(
            initial_value_rappen, sub_weights_bps, sub_years_data, rebalance=rebal, fee_bps_per_year=fee,
        )

    rebal = run(True, fee_bps_per_year)
    view = {
        "sub_weights_bps": dict(sub_weights_bps),
        "sub_asset_keys": rebal["sub_asset_keys"],
        "fee_bps_per_year": _fee_value(fee_bps_per_year),
        "rebalanced": _annual_variant(rebal, risk_free_bps),
        "no_rebalance": _annual_variant(run(False, fee_bps_per_year), risk_free_bps),
    }
    if _fee_value(fee_bps_per_year) > 0:
        view["gross"] = {"rebalanced": _annual_variant(run(True, 0), risk_free_bps),
                         "no_rebalance": _annual_variant(run(False, 0), risk_free_bps)}
    return view


# BT-17: Indexbasis (Start = 100,00) in der Rappen-Skala der Pfade.
INDEX_START_VALUE = 100_00


# H-292 BT-08 (D4): Kennzahlen (CAGR, Volatilitaet, Sharpe, Drawdown, beste/
# schlechteste Jahre, Trefferquote) erst ab 5 vollen Kalenderjahren.
MIN_FULL_YEARS_FOR_METRICS = 5
_PERIOD_GATED_METRICS = (
    "cagr_bps", "vol_bps", "sharpe_x100", "max_drawdown_bps", "best_year_bps",
    "best_year_label", "worst_year_bps", "worst_year_label", "win_rate_x100",
)


def _daily_full_year_decision(year_coverage: Mapping[str, Any]) -> list[int]:
    """H-340 C-H340-03: EINE Jahresentscheidung je Tageslauf, an alle Stellen
    durchgereicht (Kennzahlen, Jahreszeilen, Fenster, Teiljahre,
    Periodenzaehler, Mindestdauer; beide Vergleichsseiten, netto/brutto,
    mit/ohne Neugewichtung). int4c K1 (#1175 x #1178): die Entscheidung ist die
    des Handelskalenders (``daily_year_coverage``, C-H333-02) -- volle Jahre
    nur mit belegtem Basis- und Schlusshandelstag, nie eine Datumsregel."""
    return sorted(coverage_full_years(year_coverage))


def _finalize_period(
    result: dict,
    *,
    full_years: int,
    available_years: list[int],
    requested_start_year: int | None,
    requested_end_year: int | None,
    year_coverage: Mapping | None = None,
) -> dict:
    """BT-08: Zeitraum immer ausweisen (gewaehlt, verwendet, verfuegbar); unter
    der Mindestdauer keine Kennzahlen (Werte ``None``), typisierter Grund.
    H-334 P2-5 / H-341 P2-C: der Grund folgt der Jahresentscheidung
    (``year_coverage``, services.backtest_year_coverage.metrics_block_cause):
    Handelskalender, unvollstaendig belegte Jahre (z. B. Devisenkurs) oder
    erst dann «Zeitraum zu kurz»."""
    result["period"] = {
        "start_year": result.get("start_year"),
        "end_year": result.get("end_year"),
        "requested_start_year": requested_start_year,
        "requested_end_year": requested_end_year,
        "available_start_year": available_years[0] if available_years else None,
        "available_end_year": available_years[-1] if available_years else None,
        "full_calendar_years": full_years,
        "min_full_years_for_metrics": MIN_FULL_YEARS_FOR_METRICS,
    }
    if full_years >= MIN_FULL_YEARS_FOR_METRICS:
        result["metrics_status"] = None
        return result
    cause, parts = coverage_metrics_block_cause(year_coverage, full_years, MIN_FULL_YEARS_FOR_METRICS)
    calendar_blocked_years = [int(p["year"]) for p in parts] if cause == "calendar" else []
    if cause == "calendar":
        reason_code = ReasonCode.BACKTEST_TRADING_CALENDAR_MISSING.value
        message = trading_calendar_missing_text(parts, full_years, MIN_FULL_YEARS_FOR_METRICS)
    elif cause == "incomplete" and any("fx_not_observed" in (p.get("reasons") or ()) for p in parts):
        reason_code = ReasonCode.BACKTEST_FX_RATE_MISSING.value
        message = incomplete_years_text(parts, full_years, MIN_FULL_YEARS_FOR_METRICS)
    elif cause == "incomplete":
        reason_code = ReasonCode.BACKTEST_YEARS_INCOMPLETE.value
        message = incomplete_years_text(parts, full_years, MIN_FULL_YEARS_FOR_METRICS)
    else:
        reason_code = ReasonCode.BACKTEST_PERIOD_TOO_SHORT.value
        message = (
            f"Zeitraum zu kurz für Kennzahlen: {full_years} volle Kalenderjahre, mindestens "
            f"{MIN_FULL_YEARS_FOR_METRICS} sind nötig. Es wird nur der Verlauf gezeigt, ohne "
            "Rendite p.a., Volatilität, Sharpe-Ratio und Drawdown."
        )
    result["metrics_status"] = {
        "reason_code": reason_code,
        "message": message,
        "full_calendar_years": full_years,
        "min_full_years": MIN_FULL_YEARS_FOR_METRICS,
    }
    if calendar_blocked_years:
        result["metrics_status"]["calendar_blocked_years"] = list(calendar_blocked_years)
    result.setdefault("warnings", []).append(message)
    for key in ("soll", "benchmark", "benchmark_sub_asset"):
        view = result.get(key)
        if not isinstance(view, dict):
            continue
        for block in (view, view.get("gross") or {}):
            for variant in ("rebalanced", "no_rebalance"):
                metrics = (block.get(variant) or {}).get("metrics")
                if isinstance(metrics, dict):
                    metrics.update({k: None for k in _PERIOD_GATED_METRICS})
    return result


# H-294: Basis des maximalen Verlusts; auf Jahresendwerten heisst er
# «Jahresend-Drawdown» (nicht «grösster zwischenzeitlicher Verlust»).
DRAWDOWN_BASIS = {
    "annual": {
        "basis": "year_end",
        "label": "Jahresend-Drawdown",
        "note": "Maximaler Verlust auf Jahresendwerten; Verluste innerhalb eines Jahres "
                "sind nicht erfasst und können grösser sein.",
    },
    "daily": {
        "basis": "daily_close",
        "label": "Maximaler Drawdown (Tageswerte)",
        "note": "Maximaler Verlust auf täglichen Schlusswerten.",
    },
}


# BT-05: Methode des Sharpe-Ratio im Ergebnis (App/PDF nennen sie).
_RISK_FREE_CONTEXT = {
    "risk_free_basis": RISK_FREE_BASIS_HISTORICAL,
    # [INT] K-25a x BT-05: Quelle des Satzes fuer die Beschriftung in App/PDF
    # (aaSharpeLabel); nicht mehr die Kapitalmarktannahmen.
    "risk_free_source": "Ø historische Liquiditätsrendite derselben Periode",
    "risk_free_missing_reason": None,
    # H-306 AUD-BT-05: typisierter Grund, wenn kein Satz in der Referenzwaehrung vorliegt.
    "risk_free_status": None,
    "sharpe_definition_version": SHARPE_DEFINITION_VERSION,
    "sharpe_method": (
        "Sharpe-Ratio = Mittelwert der Überrenditen gegenüber der historischen "
        "Liquiditätsrendite derselben Periode, geteilt durch deren Standardabweichung "
        "(annualisiert)."
    ),
}


def _risk_free_in_reference_currency(
    series_currencies: Iterable[str | None], reference_currency: str,
) -> dict | None:
    """H-306 AUD-BT-05: Der risikofreie Satz muss in der Referenzwaehrung
    liegen. Ist die Liquiditaetsreihe (auch nur in einem Jahr) in einer anderen
    Waehrung notiert, waere die umgerechnete Rendite mit Waehrungsrisiko
    behaftet (EUR-Mandat mit CHF-Geldmarkt: 5 % Schwankung p.a.) -- dann gibt es
    keinen Satz und keine Sharpe-Ratio, sondern diesen Grund (C294-03/K-25a).
    ``None`` = Satz zulaessig."""
    foreign = sorted({str(c or "") for c in series_currencies} - {reference_currency})
    if not foreign:
        return None
    shown = ", ".join(c or "unbekannter Währung" for c in foreign)
    message = (
        f"Kein risikofreier Satz in {reference_currency}: Die Liquiditätsreihe des Backtests ist in "
        f"{shown} notiert. In {reference_currency} umgerechnet trägt sie Währungsrisiko und ist kein "
        "risikofreier Satz; die Sharpe-Ratio wird deshalb nicht ausgewiesen."
    )
    return {
        "reason_code": ReasonCode.BACKTEST_RISK_FREE_CURRENCY_MISMATCH.value,
        "message": message,
        "series_currencies": foreign,
        "reference_currency": reference_currency,
    }


def _risk_free_unavailable_context(status: dict) -> dict:
    """Ergebnisfelder ohne risikofreien Satz (statt ``_RISK_FREE_CONTEXT``)."""
    return {
        **_RISK_FREE_CONTEXT,
        "risk_free_basis": None,
        "risk_free_source": None,
        "risk_free_missing_reason": status["message"],
        "risk_free_status": status,
    }


def _apply_risk_free_note(result: dict, status: dict | None) -> None:
    """Kennzahlen-Notiz der Sharpe-Ratio mit dem konkreten Grund (statt des
    allgemeinen «Kein risikofreier Satz»), in allen Pfadvarianten."""
    if status is None:
        return
    for key in ("soll", "benchmark", "benchmark_sub_asset"):
        view = result.get(key)
        if not isinstance(view, dict):
            continue
        for block in (view, view.get("gross") or {}):
            for variant in ("rebalanced", "no_rebalance"):
                metrics = (block.get(variant) or {}).get("metrics")
                notes = metrics.get("metric_notes") if isinstance(metrics, dict) else None
                if isinstance(notes, dict) and notes.get("sharpe_x100") == NOTE_NO_RISK_FREE:
                    notes["sharpe_x100"] = status["message"]


def _carried_fx_at(fx_observed: Mapping[str, Iterable[str]] | None, day: Date) -> list[dict]:
    """H-341 P2-E: Waehrungen, deren Kurs am Tag ``day`` nicht erfasst ist
    (die Umrechnung nimmt den letzten erfassten Kurs davor, BT-14)."""
    iso = day.isoformat()
    out = []
    for ccy, observed in sorted((fx_observed or {}).items()):
        obs = set(observed)
        if iso in obs:
            continue
        before = [d for d in obs if d < iso]
        out.append({"currency": ccy, "date": iso, "rate_date": max(before) if before else None})
    return out


def _apply_fx_carried_note(result: dict, carried: list[dict]) -> None:
    """H-341 P2-E: Gesamtrendite und Endwert mit fortgeschriebenem Devisenkurs
    am Schlusstag tragen den Hinweis an der Kennzahl (alle Pfadvarianten)."""
    note = fx_carried_end_note(carried)
    if not note:
        return
    result["end_fx_carried"] = carried
    for key in ("soll", "benchmark", "benchmark_sub_asset"):
        view = result.get(key)
        if not isinstance(view, dict):
            continue
        for block in (view, view.get("gross") or {}):
            for variant in ("rebalanced", "no_rebalance"):
                metrics = (block.get(variant) or {}).get("metrics")
                notes = metrics.get("metric_notes") if isinstance(metrics, dict) else None
                if isinstance(notes, dict):
                    for metric in ("total_return_bps", "end_value_rappen"):
                        notes.setdefault(metric, note)
    result.setdefault("warnings", []).append(note)


def _cost_context(
    strategy_fee_bps: int, benchmark_fee_bps: int, fee_basis: str, fee_source: str | None = None,
    vat: tuple[str, int | None] | None = None, benchmark_side_fee: Mapping[str, Any] | None = None,
) -> dict:
    """H-292 BT-02 (D2): Kostenbasis. ``fee_basis`` (Strategie): ``"fee_agreement"``
    (Kosten aus der Gebührenvereinbarung, einzig zulässige Basis für «nach
    Gebühren gemäss Vereinbarung»/«Netto»), ``"user_input"`` (frei eingegebene
    Annahme, kein «Netto») oder ``"gross"`` («vor Gebühren»). Der Benchmark
    hat keine Vereinbarung: ``benchmark_fee_basis`` ist ``user_input``/``gross``.

    C305-01 (Codex H-305): Herkunft und Geldabzug getrennt -- ``fee_origin``
    (je Seite: vereinbart / Firma nicht mandatsspezifisch / angenommen / keine)
    und ``fee_deduction`` (abgezogener Satz je Seite, MWST). Die Alt-Felder
    ``cost_basis``/``cost_source`` folgen der Herkunft: «net» nur mit
    Vereinbarung (auch beim vereinbarten Nullsatz), nie für eine freie
    Eingabe und nie für die Vergleichsseite (core/customer_terms.py)."""
    benchmark_fee_basis = FEE_BASIS_USER_INPUT if benchmark_fee_bps > 0 else FEE_BASIS_GROSS
    origin = {
        "strategy": fee_origin(fee_basis, fee_source),
        "benchmark": benchmark_fee_origin(benchmark_fee_bps),
    }
    fees = {"strategy": max(0, int(strategy_fee_bps or 0)), "benchmark": max(0, int(benchmark_fee_bps or 0))}
    # MWST nur auf vereinbarte Saetze (exkl. MWST); ohne Angabe «unbekannt».
    if is_agreed_origin(origin["strategy"]):
        vat_status, vat_rate = vat if vat is not None else (FEE_VAT_UNKNOWN, None)
    else:
        vat_status, vat_rate = FEE_VAT_NOT_APPLICABLE, None
    # H-316: Benchmark-MWST aus der Seitengebuehr (zzgl. -> Satz x (1 + MWST)).
    bench_vat = (FEE_VAT_INCLUDED, int(benchmark_side_fee["vat_rate_bps"])) if (
        benchmark_side_fee and benchmark_side_fee.get("vat_status") == SIDE_VAT_PLUS) else (FEE_VAT_NOT_APPLICABLE, None)
    vats = {"strategy": (vat_status, vat_rate), "benchmark": bench_vat}
    source = {FEE_ORIGIN_AGREED_MANDATE: "vereinbarung", FEE_ORIGIN_FIRM_POLICY: "firmenvereinbarung",
              FEE_ORIGIN_ASSUMED: "eingabe"}
    return {
        "fee_basis": fee_basis,
        "benchmark_fee_basis": benchmark_fee_basis,
        "fee_origin": origin,
        "fee_deduction": {
            side: {
                "annual_bps": fees[side],
                "vat_included": vats[side][1] is not None,
                "vat_status": vats[side][0],
                "vat_rate_bps": vats[side][1],
                "effective_annual_bps": _effective_fee_bps(fees[side], vats[side][1]),
            }
            for side in ("strategy", "benchmark")
        },
        "cost_basis": {side: cost_basis_for_origin(origin[side]) for side in ("strategy", "benchmark")},
        "cost_source": source.get(origin["strategy"]) or source.get(origin["benchmark"]),
        **_side_fee_context(fees["strategy"], origin["strategy"], vats["strategy"], benchmark_side_fee),
    }


def _side_fee_context(strategy_bps: int, strategy_origin: str, strategy_vat: tuple,
                      benchmark_side_fee: Mapping[str, Any] | None) -> dict:
    """H-316: Seitengebuehren und Gleichwertigkeit des Vergleichs Strategie
    gegen Benchmark (Konvention Jahresende, (1 + r) x (1 - c))."""
    if strategy_origin == FEE_ORIGIN_NONE:
        soll = side_fee(SIDE_SOLL, origin=FEE_ORIGIN_NONE)
    else:
        soll = side_fee_from_agreement(SIDE_SOLL, origin=strategy_origin, annual_bps=strategy_bps,
                                       vat_status=strategy_vat[0], vat_rate_bps=strategy_vat[1])
    bench = side_fee_from_canonical(SIDE_BENCHMARK, benchmark_side_fee)
    return {
        "benchmark_side_fee": dict(benchmark_side_fee) if benchmark_side_fee else None,
        "comparison_equivalence": comparison_equivalence(soll, bench, convention=CONVENTION_YEAR_END),
    }


def resolve_benchmark_side_fee(
    mandate: Mandate, benchmark_fee_bps: int | None, benchmark_side_fee: Mapping[str, Any] | None,
    warnings: list[str] | None = None,
) -> dict | None:
    """H-316 §3.2: Benchmark-Gebuehr des Laufs. Vorrang: Eingabe dieses Laufs
    (kanonisch), dann der alte Satz ``benchmark_fee_bps`` (Annahme ohne MWST;
    0 = ausdruecklich vor Kosten), sonst die Angabe am Mandat
    (``mandates.benchmark_fee_json``); unlesbar -> nicht verwendet, mit Hinweis."""
    try:
        if benchmark_side_fee is not None:
            fee = normalize_side_fee(dict(benchmark_side_fee), side=SIDE_BENCHMARK)
            return fee if fee["annual_bps"] > 0 or fee.get("product_costs_bps") else None
        if benchmark_fee_bps is not None:
            if int(benchmark_fee_bps) <= 0:
                return None
            return normalize_side_fee({"annual_bps": int(benchmark_fee_bps), "vat_status": "no_vat",
                                       "fee_origin": "assumed_user_input"}, side=SIDE_BENCHMARK)
    except SideFeeInvalid as exc:
        raise DomainError(exc.reason_code, str(exc), http_status=422, extra={"field": exc.field}) from exc
    try:
        return parse_side_fee_json(getattr(mandate, "benchmark_fee_json", None), side=SIDE_BENCHMARK)
    except SideFeeInvalid:
        if warnings is not None:
            warnings.append("Benchmark-Gebühr am Mandat unlesbar – nicht verwendet (Index vor Kosten).")
        return None


def _effective_fee_bps(annual_bps: int, vat_rate_bps: int | None) -> int | float:
    """Abgezogener Satz: Satz x (1 + MWST) wie core.fee_agreement.forecast_annual_cost_rate."""
    if not vat_rate_bps:
        return int(annual_bps)
    return _fee_value(annual_bps * (10_000 + int(vat_rate_bps)) / 10_000)


def _blocked_result(
    mandate: Mandate,
    exc: DomainError,
    *,
    warnings: list[str],
    resolution_used: str,
    reference_currency: str,
    available_years: Iterable[int] = (),
    advisor_notes: list[str] | None = None,
) -> dict:
    """Fail-closed-Ergebnis: keine Pfade, keine Kennzahlen, typisierter Grund.
    H-328 P2-6: eine Handlungsanweisung (``extra["advisor_action"]``) steht
    nur in ``advisor_notes`` (App/API fuer die Beratung), nie in ``warnings``
    (Kunden-PDF)."""
    action = exc.extra.get("advisor_action")
    return {
        "mandate_id": str(mandate.id),
        "warnings": warnings + [exc.message],
        "advisor_notes": list(advisor_notes or []) + ([action] if action else []),
        "available_years": list(available_years),
        "soll": None,
        "benchmark": None,
        "resolution_used": resolution_used,
        "return_currency": reference_currency,
        "blocked": exc.as_detail(),
        "note": "",
    }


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
    benchmark_side_fee: Mapping[str, Any] | None = None,
    known_at: str | None = None,
    strict_tenant: bool = False,
    fund_replay: list | None = None,
) -> dict:
    """Master-Service: führt den SOLL-Strategie-Backtest für das Mandat aus.

    known_at: PK-36 Wissensstand der NAV-Reihen eigener Fonds (ISO-Zeitstempel
        mit Zeitzone, als Zeitpunkt verglichen; ``None`` = heutiger Stand). Nur
        bis dahin freigegebene Werte zaehlen; eine seither ersetzte Reihe
        sperrt. Das Ergebnis traegt den wirksamen Wissensstand (A1201 P2-4).
    strict_tenant: A1201 P3-6 -- strikte Mandantentrennung (Mehrfirmenbetrieb);
        ein Mandat ohne Firma mit Positionen sperrt statt still ohne Fondsreihe.
    fund_replay: A1201b P2-2 -- gespeicherte Bindung eines Depot-Checks
        (``fund_series_binding``); die eigenen Fonds rechnen mit den damals
        gespeicherten Renditen und Kursen (Nachdruck), nie mit heutigen Daten.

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
    # H-328 A1/P2-6: technische Angaben und Handlungsanweisungen fuer die
    # Beratung (App/API), nie im Kunden-PDF.
    advisor_notes: list[str] = []
    # BT-20: unbekannte Aufloesung oder Gewichte ausserhalb der Domaene -> 422.
    requested_resolution = validate_backtest_inputs(
        resolution, benchmark_weights_bps, benchmark_sub_weights_bps,
    )
    # H-292 BT-01 (D1): Referenzwaehrung = Mandatswaehrung; jede Renditereihe
    # wird in sie umgerechnet (Waehrungsrisiko ungesichert).
    ref = _reference_currency(mandate)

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
    # H-292 BT-17: kein erfundenes Startkapital (frueher fest «CHF 100'000»,
    # auch bei EUR-Mandaten). Ohne ermittelbares Beratungsvermoegen wird die
    # Wertentwicklung indexiert (Start = 100), ohne Betrag und ohne Waehrung.
    value_basis = "amount"
    if initial_value <= 0:
        initial_value = INDEX_START_VALUE
        value_basis = "index"
        warnings.append(
            "Beratungsvermögen-Startwert konnte nicht ermittelt werden — die Wertentwicklung "
            "wird indexiert dargestellt (Start = 100), ohne Betrag."
        )

    # H-292 BT-05 (D9): risikofreier Satz = historische Liquiditaetsrendite
    # derselben Periode aus derselben (umgerechneten) Datenreihe, nicht die
    # heutige Kapitalmarktannahme (Look-ahead). Gesetzt je Aufloesung unten.

    # Bug-#8a (2026-06-07): Fee-Inputs sauberer Audit-Trail. None = 0 bps
    # (Brutto-Backtest). H-292 BT-02: dieselben Kosten in beiden Aufloesungen.
    # D2: ohne Eingabe gilt die Gebührenvereinbarung (nur sie ergibt «Netto»);
    # eine freie Eingabe bleibt eine Annahme (user_input), keine Vereinbarung.
    fee_components: list[dict] = []
    fee_source: str | None = None
    fee_schedule, schedule_vat, fee_schedule_blocked = None, None, None
    if strategy_fee_bps is None:
        # H-306 AUD-BT-10: abgezogene Saetze einzeln (Kundentext nennt genau diese).
        # H-306 Rest 6: Vereinbarung des Mandats (Lauf der aktuellen Soll-
        # Allokation), sonst die der Firma -- mit ausgewiesener Herkunft.
        agreed, fee_source, fee_schedule = resolve_fee_terms(db, mandate, getattr(ta, "id", None))
        if agreed is None and fee_source == FEE_SOURCE_STRATEGY_BASIS_MISSING:  # H-318a F-1
            warnings.append(BACKTEST_COST_BASIS_NOT_RECORDED_TEXT)
        if agreed is None and fee_source == FEE_SOURCE_SCHEDULE_NOT_MODELLED:  # H-314 W4-3 / H-324 P2-3
            warnings.append(BACKTEST_FEE_SCHEDULE_NOT_MODELLED_TEXT)
        if fee_schedule is not None and value_basis == "index":
            # H-324 P1-1 (b): eine Staffel braucht Betraege (Schwellen, Minimum).
            warnings.append(BACKTEST_FEE_SCHEDULE_INDEX_TEXT)
            fee_schedule, fee_source = None, None
        elif fee_schedule is not None and schedule_currency_mismatch(fee_schedule.get("schedule"), ref):
            # H-329 N1: Staffel in anderer Waehrung -- keine stille Umrechnung.
            warnings.append(BACKTEST_FEE_SCHEDULE_CURRENCY_TEXT.format(
                schedule=schedule_currency(fee_schedule.get("schedule")), mandate=ref))
            fee_schedule_blocked = {"reason_code": FEE_SCHEDULE_CURRENCY_MISMATCH,
                                    "schedule_currency": schedule_currency(fee_schedule.get("schedule")),
                                    "reference_currency": ref}
            fee_schedule, fee_source = None, None
        elif fee_schedule is not None:
            schedule_vat = mandate_fee_vat(db, mandate)  # einmal abgefragt, unten wiederverwendet
            agreed, fee_schedule = schedule_fee_terms(fee_schedule, int(initial_value), schedule_vat[1])
        fee_components = agreed or []
        agreed_fee = min(sum(c["bps"] for c in agreed), 10_000) if agreed is not None else None
        strategy_fee_used = agreed_fee or 0
        fee_basis = FEE_BASIS_AGREEMENT if agreed_fee is not None else FEE_BASIS_GROSS
    else:
        strategy_fee_used = max(0, int(strategy_fee_bps))
        fee_basis = FEE_BASIS_USER_INPUT if strategy_fee_used > 0 else FEE_BASIS_GROSS
    # H-316: Benchmark-Gebuehr als Seitengebuehr (MWST, Produktkosten offengelegt).
    bench_side = resolve_benchmark_side_fee(mandate, benchmark_fee_bps, benchmark_side_fee, warnings)
    benchmark_fee_used = int(bench_side["annual_bps"]) if bench_side else 0
    if fee_basis != FEE_BASIS_AGREEMENT:
        fee_source = None
    fee_vat = (schedule_vat or mandate_fee_vat(db, mandate)) if fee_basis == FEE_BASIS_AGREEMENT else None
    cost_context = _cost_context(strategy_fee_used, benchmark_fee_used, fee_basis, fee_source, fee_vat, bench_side)
    benchmark_fee_deducted = cost_context["fee_deduction"]["benchmark"]["effective_annual_bps"]
    # Abzug inkl. MWST (vereinbarte Saetze); ``strategy_fee_bps`` bleibt der Satz exkl. MWST.
    strategy_fee_deducted = cost_context["fee_deduction"]["strategy"]["effective_annual_bps"]
    if strategy_fee_bps is None and fee_schedule is not None and fee_basis == FEE_BASIS_AGREEMENT:
        # H-324 P1-1 (b): Staffel jedes Jahr auf das Pfadvermoegen (Jahresende vor Gebuehr).
        strategy_fee_deducted = fee_schedule
        cost_context["fee_deduction"]["strategy"]["effective_annual_bps"] = int(fee_schedule.audit_bps)
        cost_context["fee_schedule"] = _schedule_block(int(fee_schedule.audit_bps), fee_schedule.vat_rate_bps)
    if fee_schedule_blocked is not None:
        cost_context["fee_schedule_not_applied"] = fee_schedule_blocked
    cost_context["fee_components"] = fee_components
    cost_context["fee_source"] = fee_source

    # PK-36: Positionen mit eigener NAV-Reihe (Mandant des Mandats, Lauf der
    # aktuellen Soll-Allokation, Wissensstand ``known_at``).
    fund_positions = [] if soll_hidden else soll_fund_positions(db, mandate, ta, known_at=known_at,
                                                                strict_tenant=strict_tenant, replay=fund_replay)
    if fund_positions and requested_resolution == "daily":
        # Tagesmodell rechnet nur Klassenreihen: nie still die Ersatzreihe,
        # sondern ausdruecklich Jahreswerte (mit Fondsreihe).
        warnings.append(FUND_SERIES_DAILY_FALLBACK_TEXT)
        requested_resolution = "annual"

    # --- Daily-Modus (U-P19): persistierte tägliche Serie, sonst Fallback ---
    if requested_resolution == "daily":
        try:
            anchor, daily_series, fx_meta = load_daily_returns_series(
                db, start_year, end_year, reference_currency=ref,
            )
        except BacktestBlocked as exc:
            return _blocked_result(
                mandate, exc, warnings=warnings, advisor_notes=advisor_notes,
                resolution_used="daily", reference_currency=ref,
            )
        # H-328 P2-1: Naht- und Sprungbefunde sperren nur gewichtete Reihen;
        # danach nur Gesamtrenditen (gewichtete Reihen von SOLL und Benchmark).
        daily_weights = (soll_weights, _normalize_benchmark_weights(benchmark_weights_bps))
        tr_block = (
            daily_series_blocked(fx_meta, daily_weights) or total_return_blocked(fx_meta, daily_weights)
        ) if anchor is not None and daily_series else None
        if tr_block is not None:
            return _blocked_result(
                mandate, tr_block, warnings=warnings, advisor_notes=advisor_notes,
                resolution_used="daily", reference_currency=ref,
            )
        if anchor is not None and daily_series:
            # H-306 AUD-BT-09: eine Periodendefinition fuer beide Aufloesungen --
            # Beginn = erstes Renditejahr. Der Ankertag (z. B. 31.12.2014) ist die
            # Basis, kein Renditejahr; 31.12.2014-31.12.2024 heisst «2015–2024»
            # wie im Jahresmodus (App, PDF und JSON lesen start_year/end_year).
            daily_years = sorted({d.year for d, _r in daily_series})
            # H-306 Rest 2: nie still kuerzen, auch nicht im Tagesmodus.
            outside = _period_outside_data(start_year, end_year, daily_years, resolution="daily")
            if outside is not None:
                return _blocked_result(
                    mandate, outside, warnings=warnings, advisor_notes=advisor_notes, resolution_used="daily",
                    reference_currency=ref, available_years=daily_years,
                )
            # H-310a (b): Luecken der Tagesachse nie still ueberbruecken (wie
            # AUD-BT-02 im Jahresmodus). Gewaehlter Zeitraum -> typisierte
            # Ablehnung mit Jahresliste, keine Kennzahlen; ohne Wahl der
            # juengste lueckenlose Abschnitt, ausdruecklich als Warnung.
            gaps = _daily_gaps([anchor] + [d for d, _r in daily_series])
            data_gap: dict | None = None
            if gaps:
                if start_year is not None or end_year is not None:
                    return _blocked_result(
                        mandate, _daily_data_gap_blocked(gaps, daily_years[0], daily_years[-1]),
                        warnings=warnings, advisor_notes=advisor_notes,
                        resolution_used="daily", reference_currency=ref,
                        available_years=daily_years,
                    )
                cut = Date.fromisoformat(gaps[-1]["to"])
                anchor = cut
                daily_series = [(d, r) for d, r in daily_series if d > cut]
                if not daily_series:
                    return _blocked_result(
                        mandate, _daily_data_gap_blocked(gaps, daily_years[0], daily_years[-1]),
                        warnings=warnings, advisor_notes=advisor_notes,
                        resolution_used="daily", reference_currency=ref,
                        available_years=daily_years,
                    )
                data_gap = {
                    "reason_code": ReasonCode.BACKTEST_DATA_GAP.value,
                    "missing_years": _gap_years(gaps),
                    "gaps": gaps,
                    "used_from_date": cut.isoformat(),
                    "used_start_year": daily_series[0][0].year,
                    "used_end_year": daily_series[-1][0].year,
                }
                warnings.append(
                    f"Lücke in den Tageskursen: {len(gaps)} Lücke(n) von mehr als {DAILY_MAX_GAP_DAYS} "
                    f"Kalendertagen (betroffen {_format_years(data_gap['missing_years'])}). Der Backtest "
                    f"beginnt nach der letzten Lücke am {_ch_date(cut.isoformat())}; Kurse vor der Lücke "
                    "werden nicht mit späteren verkettet."
                )
                daily_years = sorted({d.year for d, _r in daily_series})
            # Codex H-333 C-H333-02: EINE Entscheidung je Kalenderjahr aus dem
            # Handelskalender der Reihen (Basis = letzter Handelstag des
            # Vorjahres, Ende = letzter Handelstag des Jahres, Devisenkurse an
            # beiden Tagen erfasst). Jahresrenditen, Teiljahrhinweis und
            # Mindestdauer lesen nur sie; gespeichert in period_dates.
            year_coverage = daily_year_coverage(
                [anchor] + [d for d, _r in daily_series],
                fx_meta.get("trading_venues") or {},
                fx_meta.get("fx_observed_dates") or {},
                valid_from=fx_meta.get("valuation_calendar_valid_from") or {},
                year_end_conflicts=fx_meta.get("year_end_conflicts") or {},
            )
            # int4c K1: die eine Jahresentscheidung dieses Laufs (H-340 C-H340-03).
            year_decision = _daily_full_year_decision(year_coverage)
            # H-306 AUD-BT-05: Satz nur aus einer Liquiditaetsreihe in der Referenzwaehrung.
            rf_status = _risk_free_in_reference_currency(
                [fx_meta.get("converted", {}).get("liquidity") or ref], ref,
            )
            if rf_status is None:
                risk_free_bps = [float(r.get("liquidity", 0.0) or 0.0) for _d, r in daily_series]
                risk_free_mean_bps = int(round(sum(risk_free_bps) / len(risk_free_bps) * DAILY_PERIODS_PER_YEAR))
            else:
                risk_free_bps = risk_free_mean_bps = None
                warnings.append(rf_status["message"])
            benchmark_norm = _normalize_benchmark_weights(benchmark_weights_bps)
            # H-306 AUD-BT-04: Sub-Anlageklassen haben keine Tageskurse; ein
            # gewaehlter Sub-Asset-Benchmark wird nicht still verworfen, sondern
            # typisiert als nicht verfuegbar ausgewiesen.
            sub_daily_status = None
            if _normalize_sub_asset_weights(benchmark_sub_weights_bps) is not None:
                sub_daily_status = {
                    "reason_code": ReasonCode.BACKTEST_SUB_ASSET_DAILY_UNAVAILABLE.value,
                    "message": (
                        "Sub-Asset-Benchmark in täglicher Auflösung nicht verfügbar: Für "
                        "Sub-Anlageklassen liegen nur Jahresrenditen vor. Für diesen Vergleich "
                        "die jährliche Auflösung wählen."
                    ),
                    "requested_sub_asset_keys": sorted(benchmark_sub_weights_bps or {}),
                }
                warnings.append(sub_daily_status["message"])
            result = {
                "mandate_id": str(mandate.id),
                "initial_value_rappen": initial_value,
                "value_basis": value_basis,
                "soll_weights_bps": soll_weights,
                "available_years": daily_years,
                "start_year": daily_years[0],
                "end_year": daily_years[-1],
                "risk_free_bps": risk_free_mean_bps,
                **(_RISK_FREE_CONTEXT if rf_status is None else _risk_free_unavailable_context(rf_status)),
                "strategy_fee_bps": strategy_fee_used,
                "benchmark_fee_bps": benchmark_fee_used,
                **_daily_cost_context(cost_context),
                "soll": (
                    None if soll_hidden else
                    _build_daily_path_views(
                        initial_value, soll_weights, anchor, daily_series, risk_free_bps,
                        fee_bps_per_year=strategy_fee_deducted, full_years=year_decision,
                    )
                ),
                "benchmark": (
                    _build_daily_path_views(
                        initial_value, benchmark_norm, anchor, daily_series, risk_free_bps,
                        fee_bps_per_year=benchmark_fee_deducted, full_years=year_decision,
                    )
                    if benchmark_norm is not None else None
                ),
                "benchmark_sub_asset": None,
                "benchmark_sub_asset_meta": None,
                "benchmark_sub_asset_status": sub_daily_status,
                "warnings": warnings,
                "advisor_notes": advisor_notes,
                "resolution_used": "daily",
                "drawdown_basis": DRAWDOWN_BASIS["daily"],
                "fx_converted": fx_meta.get("converted", {}),
                # H-306 AUD-BT-07: Quellenprioritaet und ausgewiesene Widersprueche.
                "fx_source_priority": FX_SOURCE_PRIORITY_VERSION,
                "fx_source_conflicts": list(fx_meta.get("fx_source_conflicts") or []),
                # H-310a (c): eine Kursquelle je Klasse nach fester Prioritaet.
                "price_source_priority": PRICE_SOURCE_PRIORITY_VERSION,
                "price_source_conflicts": list(fx_meta.get("price_source_conflicts") or []),
                "data_gap": data_gap,
                "series_provenance": dict(fx_meta.get("series_provenance") or {}),
                "return_currency": ref,
                # H-328 P0-1a: Basis je Reihe wie im Jahresmodus; reiner
                # Altbestand ohne Herkunft bleibt «nicht hinterlegt» (None).
                **daily_return_basis_fields(fx_meta),
                "price_equals_total_return_series": fx_meta.get("price_equals_total_return_series") or [],
                "price_sources_used": dict(fx_meta.get("price_sources_used") or {}),
                "price_jump_checks": list(fx_meta.get("price_jump_checks") or []),
                "price_jump_policy": fx_meta.get("price_jump_policy"),
                "fx_conversion": {
                    "method": "daily",
                    "converted_currencies": sorted(set(fx_meta.get("converted", {}).values())),
                    "hedged": False,
                },
                "currency_note": currency_note({
                    "return_currency": ref,
                    "converted_currencies": sorted(set(fx_meta.get("converted", {}).values())),
                }),
                "note": (
                    "Daily-Auflösung — tägliche EOD-Serie je Asset-Klasse aus "
                    "asset_class_price_history. Compounding täglich, Rebalancing jährlich. "
                    f"Renditen mit Tageskursen in {ref} umgerechnet (asset_class_fx_history), "
                    "Währungsrisiko ungesichert."
                ),
            }
            _apply_risk_free_note(result, rf_status)
            conflict_note = fx_conflict_note(result["fx_source_conflicts"])
            if conflict_note:
                warnings.append(conflict_note)
            price_note = price_source_conflict_note(result["price_source_conflicts"])
            if price_note:
                warnings.append(price_note)
            advisor_notes.extend(n for n in (fx_conflict_detail(result["fx_source_conflicts"]),
                                             price_source_conflict_detail(result["price_source_conflicts"])) if n)
            # H-328 P2-1: Befunde ungewichteter Reihen sperren nicht, bleiben sichtbar.
            result["series_findings"] = dict(fx_meta.get("series_findings") or {})
            # H-310a (a): tatsaechlicher Zeitraum (Anker = Basis, letzter Tag).
            result["period_dates"] = {"anchor_date": anchor.isoformat(),
                                      "first_return_date": daily_series[0][0].isoformat(),
                                      "last_date": daily_series[-1][0].isoformat(),
                                      "year_coverage": year_coverage,
                                      # H-341 P1-1: Pruefspur ignorierter Kurse an Schliesstagen.
                                      "non_session_dates_ignored": list(
                                          fx_meta.get("non_session_dates_ignored") or ())}
            # H-318a F-3 / C-H333-02: Jahre ohne belegten Basis- und
            # Schlusshandelstag sind Teiljahre -- nie still als volles Jahr,
            # sichtbar mit Grund (App, API, PDF).
            # int4c K1: Teiljahre folgen derselben Entscheidung wie Jahreszeilen und Zaehler.
            result["partial_years"] = [p for p in coverage_partial_years(year_coverage)
                                       if p["year"] not in set(year_decision)]
            _apply_fx_carried_note(result, _carried_fx_at(
                fx_meta.get("fx_observed_dates"), daily_series[-1][0]))
            partial_note = partial_years_notice(result["partial_years"])
            if partial_note:
                warnings.append(partial_note)
            return _finalize_period(
                result,
                full_years=len(year_decision),
                year_coverage=year_coverage,
                available_years=daily_years,
                requested_start_year=start_year,
                requested_end_year=end_year,
            )
        warnings.append(BACKTEST_DAILY_FALLBACK_TEXT)
        advisor_notes.append(ADVISOR_ACTION_MAINTAIN_DAILY)  # «Tageskurse in der Administration pflegen.»

    # Phase 3 Sub-Asset-Sprint (2026-06-09): Wenn der Caller ein Sub-Asset-
    # Benchmark mitgibt, laden wir ZUSAETZLICH die Sub-Asset-Annual-Returns
    # und liefern einen parallelen benchmark-Block. Die SOLL-Strategie bleibt
    # auf Top-Level (5 Buckets), weil TargetAllocation aktuell nur Top-Level-
    # Gewichte kennt. Sub-Asset-SOLL ist eine spaetere Sprint-Erweiterung.
    matrix = load_annual_return_rows(db, production_mode=production_mode)
    available_years_all = sorted(matrix.keys())
    if not available_years_all:
        return {
            "mandate_id": str(mandate.id),
            "warnings": warnings + ["Keine vollständigen Jahresrenditen vorhanden."],
            "advisor_notes": advisor_notes + ["Jahresrenditen in der Administration ausfüllen."],
            "available_years": [],
            "soll": None,
            "benchmark": None,
            "resolution_used": "annual",
        }

    outside = _period_outside_data(start_year, end_year, available_years_all, resolution="annual")
    if outside is not None:
        return _blocked_result(
            mandate, outside, warnings=warnings, advisor_notes=advisor_notes,
            resolution_used="annual", reference_currency=ref,
            available_years=available_years_all,
        )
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

    # H-306 AUD-BT-02: Luecken nie still ueberbruecken. Gewaehlter Zeitraum
    # (Start oder Ende angegeben) mit Luecke -> typisierte Ablehnung
    # (fail-closed). Ohne Wahl («alle verfuegbaren Jahre») gilt der juengste
    # lueckenlose Abschnitt, ausdruecklich als Warnung genannt; frueher Jahre
    # werden nicht mit spaeteren verkettet. Die Mindestdauer (D4) gilt danach.
    gap_years = _missing_years(years_in_range)
    data_gap: dict | None = None
    if gap_years:
        if start_year is not None or end_year is not None:
            return _blocked_result(
                mandate, _data_gap_blocked(gap_years, years_in_range[0], years_in_range[-1]),
                warnings=warnings, advisor_notes=advisor_notes,
                resolution_used="annual", reference_currency=ref,
                available_years=available_years_all,
            )
        block = _latest_contiguous_block(years_in_range)
        data_gap = {
            "reason_code": ReasonCode.BACKTEST_DATA_GAP.value,
            "missing_years": gap_years,
            "used_start_year": block[0],
            "used_end_year": block[-1],
        }
        warnings.append(
            f"Lücke in den Jahresrenditen: für {_format_years(gap_years)} fehlen vollständige "
            f"Daten. Der Backtest ist auf den lückenlosen Zeitraum {block[0]}–{block[-1]} begrenzt; "
            "Jahre vor der Lücke werden nicht mit späteren verkettet."
        )
        years_in_range = block

    # H-292 BT-03: Strategie und Sub-Asset-Benchmark ueber DENSELBEN Zeitraum.
    # Der Benchmark nutzt nur Jahre, in denen alle seine Sub-Assets gepflegt
    # sind; die Strategie (und der Top-Level-Benchmark) wird auf die
    # Schnittmenge gekuerzt, damit Pfade und Kennzahlen vergleichbar sind.
    sub_normalized = _normalize_sub_asset_weights(benchmark_sub_weights_bps)
    sub_years_in_range: list[int] = []
    sub_benchmark_gap: BacktestBlocked | None = None
    if sub_normalized is not None:
        sub_matrix = load_annual_return_rows(db, production_mode=production_mode, sub_assets=True)
        sub_keys_used = list(sub_normalized.keys())
        sub_years_available = _years_with_all_sub_assets(sub_matrix, sub_keys_used)
        common_years = sorted(set(years_in_range) & set(sub_years_available))
        sub_gap = _missing_years(common_years)
        if sub_gap:
            # H-306 AUD-BT-02: auch der Sub-Asset-Vergleich verkettet keine
            # Luecke; ohne lueckenlose Jahre kein Benchmark-Pfad (typisiert),
            # die Strategie bleibt auf ihrem lueckenlosen Zeitraum.
            sub_benchmark_gap = _data_gap_blocked(sub_gap, common_years[0], common_years[-1])
            warnings.append("Sub-Asset-Benchmark nicht berechnet: " + sub_benchmark_gap.message)
        elif not common_years:
            warnings.append(
                "Sub-Asset-Benchmark konnte nicht berechnet werden: keine vollständigen "
                f"Jahresrenditen für die gewählten Sub-Assets {sub_keys_used} im Zeitraum "
                f"{years_in_range[0]}–{years_in_range[-1]} der Strategie."
            )
        else:
            if common_years != years_in_range:
                warnings.append(
                    f"Vergleichszeitraum auf {common_years[0]}–{common_years[-1]} gekürzt: "
                    "Für den Sub-Asset-Benchmark liegen nur in diesen Jahren vollständige "
                    "Renditen vor; Strategie und Benchmark werden über dieselben Jahre gerechnet."
                )
                years_in_range = common_years
            sub_years_in_range = common_years

    try:
        years_data, fx_meta = convert_annual_returns(db, matrix, years_in_range, BUCKETS, ref)
    except BacktestBlocked as exc:
        return _blocked_result(
            mandate, exc, warnings=warnings, advisor_notes=advisor_notes, resolution_used="annual",
            reference_currency=ref, available_years=available_years_all,
        )
    # H-328: nur Gesamtrenditen (gewichtete Reihen von SOLL und Benchmark).
    tr_block = total_return_blocked(fx_meta, (soll_weights, _normalize_benchmark_weights(benchmark_weights_bps)))
    if tr_block is not None:
        return _blocked_result(
            mandate, tr_block, warnings=warnings, advisor_notes=advisor_notes, resolution_used="annual",
            reference_currency=ref, available_years=available_years_all,
        )
    # H-306 AUD-BT-05: Satz nur aus einer Liquiditaetsreihe in der Referenzwaehrung.
    rf_status = _risk_free_in_reference_currency(
        [matrix[y]["liquidity"]["currency"] for y in years_in_range], ref,
    )
    if rf_status is None:
        risk_free_bps = [float(r["liquidity"]) for _y, r in years_data]
        risk_free_mean_bps = int(round(sum(risk_free_bps) / len(risk_free_bps)))
    else:
        risk_free_bps = risk_free_mean_bps = None
        warnings.append(rf_status["message"])
    # C297-05: modellierter Zinsertrag wird ausgewiesen, nie als Gesamtrendite.
    bm_weights = _normalize_benchmark_weights(benchmark_weights_bps) or {}
    accrual_weights = {k: max(soll_weights.get(k, 0), bm_weights.get(k, 0)) for k in BUCKETS}
    accrual_note = model_accrual_note(fx_meta, accrual_weights)
    if accrual_note:
        warnings.append(accrual_note)

    # PK-36: Fondsreihen der Soll-Positionen (Sperre statt stiller Ersatzreihe).
    sleeves, fund_series = None, []
    if fund_positions:
        try:
            sleeves, sleeve_returns, fund_series = fund_sleeve_annual(
                db, fund_positions, years_in_range, soll_weights, ref, dict(years_data), known_at=known_at)
        except BacktestBlocked as exc:
            if (exc.extra or {}).get("advisor_action"):
                advisor_notes.append(str(exc.extra["advisor_action"]))
            return _blocked_result(
                mandate, exc, warnings=warnings, advisor_notes=advisor_notes, resolution_used="annual",
                reference_currency=ref, available_years=available_years_all,
            )
        years_data = [(y, {**r, **sleeve_returns.get(y, {})}) for y, r in years_data]
        # A1201 P2-4: wirksamer Wissensstand -- der uebergebene, sonst der
        # juengste gelesene Zeitpunkt (Freigabe der Reihe; A1201b P2-1 auch
        # Erfassung/Aenderung der gelesenen Kurse): mit ihm gelesen ergeben
        # sich genau dieselben Werte; nie «null» in Ergebnis und Fingerabdruck.
        approvals = [str(i["approved_at"]) for i in fund_series]
        stamps = [str(i["_data_stamp"]) for i in fund_series if i.get("_data_stamp")]
        effective = known_at if known_at is not None else max(approvals + stamps, key=fund_instant)
        for item in fund_series:
            item.pop("_data_stamp", None)
            item["known_at"] = effective
            item["known_at_source"] = ("caller" if known_at is not None else
                                       "latest_approval" if effective in approvals else "latest_fx_rate")
        # Umgerechnete Fondswaehrungen gehoeren in Waehrungshinweis und Angaben.
        fund_ccys = {str(i["currency"]) for i in fund_series if i["fund_years"] and str(i["currency"]) != ref}
        if fund_ccys - set(fx_meta["converted_currencies"]):
            fx_meta = {**fx_meta,
                       "source_currencies": sorted(set(fx_meta["source_currencies"]) | fund_ccys),
                       "converted_currencies": sorted(set(fx_meta["converted_currencies"]) | fund_ccys)}

    soll_view = None if soll_hidden else _build_path_views(
        initial_value, soll_weights, years_data, risk_free_bps,
        fee_bps_per_year=strategy_fee_deducted, sleeves=sleeves,
    )

    benchmark_view = None
    benchmark_norm = _normalize_benchmark_weights(benchmark_weights_bps)
    if benchmark_norm is not None:
        benchmark_view = _build_path_views(initial_value, benchmark_norm, years_data, risk_free_bps, fee_bps_per_year=benchmark_fee_deducted)

    # Phase 3 Sub-Asset (2026-06-09): Sub-Asset-Benchmark als zusaetzlicher
    # Block, wenn Caller benchmark_sub_weights_bps angibt. Laeuft parallel
    # zum klassischen Top-Level-Benchmark — beide koennen koexistieren.
    benchmark_sub_view = None
    sub_benchmark_meta: dict | None = None
    sub_benchmark_status: dict | None = (
        sub_benchmark_gap.as_detail() if sub_benchmark_gap is not None else None
    )
    if sub_normalized is not None:
        sub_years_data = None
        if sub_years_in_range:
            try:
                sub_years_data, sub_fx_meta = convert_annual_returns(
                    db, sub_matrix, sub_years_in_range, sub_keys_used, ref,
                )
            except BacktestBlocked as exc:
                # Fail-closed nur fuer den Sub-Asset-Vergleich: ohne Waehrung/Kurs
                # kein Benchmark-Pfad, typisierter Grund im Ergebnis.
                sub_benchmark_status = exc.as_detail()
                warnings.append("Sub-Asset-Benchmark nicht berechnet: " + exc.message)
        if sub_years_data is not None:
            # H-328: nur Gesamtrenditen; sonst kein Sub-Asset-Pfad (typisiert).
            sub_tr_block = total_return_blocked(
                sub_fx_meta, (sub_normalized,), labels=SUB_ASSET_LABELS_DE, scope="sub_benchmark",
            )
            if sub_tr_block is not None:
                sub_benchmark_status = sub_tr_block.as_detail()
                warnings.append("Sub-Asset-Benchmark nicht berechnet: " + sub_tr_block.message)
                advisor_notes.append("Sub-Asset-Benchmark: " + sub_tr_block.extra["advisor_action"])
                sub_years_data = None
        if sub_years_data is not None:
            sub_accrual_note = model_accrual_note(sub_fx_meta, sub_normalized)
            if sub_accrual_note:
                warnings.append("Sub-Asset-Benchmark – " + sub_accrual_note)
            benchmark_sub_view = _build_sub_asset_path_views(
                initial_value, sub_normalized, sub_years_data, risk_free_bps,
                fee_bps_per_year=benchmark_fee_deducted,
            )
            sub_benchmark_meta = {
                "sub_asset_keys": sub_keys_used,
                "sub_weights_bps": dict(sub_normalized),
                "available_years": sub_years_available,
                "start_year": sub_years_in_range[0],
                "end_year": sub_years_in_range[-1],
                "return_currency": ref,
                "return_basis": sub_fx_meta["return_basis"],
                "return_basis_by_series": sub_fx_meta["return_basis_by_series"],
                "series_provenance": sub_fx_meta.get("series_provenance") or {},
                "model_accrual_series": sub_fx_meta["model_accrual_series"],
                "price_equals_total_return_series": sub_fx_meta.get("price_equals_total_return_series") or [],
                "converted_currencies": sub_fx_meta["converted_currencies"],
            }

    fx_conflicts_all = list(fx_meta.get("fx_source_conflicts") or [])
    if sub_benchmark_meta is not None:
        seen = {(c["currency"], c["date"]) for c in fx_conflicts_all}
        fx_conflicts_all += [c for c in sub_fx_meta.get("fx_source_conflicts") or []
                             if (c["currency"], c["date"]) not in seen]
    result = {
        "mandate_id": str(mandate.id),
        "initial_value_rappen": initial_value,
        "value_basis": value_basis,
        "soll_weights_bps": soll_weights,
        "available_years": available_years_all,
        "start_year": years_in_range[0],
        "end_year": years_in_range[-1],
        "risk_free_bps": risk_free_mean_bps,
        **(_RISK_FREE_CONTEXT if rf_status is None else _risk_free_unavailable_context(rf_status)),
        "strategy_fee_bps": strategy_fee_used,
        "benchmark_fee_bps": benchmark_fee_used,
        **cost_context,
        "soll": soll_view,
        "benchmark": benchmark_view,
        "benchmark_sub_asset": benchmark_sub_view,
        "benchmark_sub_asset_meta": sub_benchmark_meta,
        "benchmark_sub_asset_status": sub_benchmark_status,
        # H-306 AUD-BT-02: ausgewiesene Luecke (None = lueckenlos).
        "data_gap": data_gap,
        "warnings": warnings,
        "advisor_notes": advisor_notes,
        "resolution_used": "annual",
        # PK-36: Herkunft je Position mit eigener Fondsreihe (Fassung, Jahre).
        **({"fund_series": fund_series, "fund_series_method_version": FUND_SERIES_METHOD_VERSION}
           if fund_series else {}),
        "drawdown_basis": DRAWDOWN_BASIS["annual"],
        "return_currency": ref,
        "return_basis": fx_meta["return_basis"],
        "return_basis_by_series": fx_meta["return_basis_by_series"],
        "series_provenance": fx_meta.get("series_provenance") or {},
        "model_accrual_series": fx_meta["model_accrual_series"],
        # H-328: Kursrendite von Instrumenten ohne Ausschuettung (= Gesamtrendite).
        "price_equals_total_return_series": fx_meta.get("price_equals_total_return_series") or [],
        # H-306 AUD-BT-07: Quellenprioritaet und ausgewiesene Widersprueche
        # (Strategie und Sub-Asset-Benchmark).
        "fx_source_priority": FX_SOURCE_PRIORITY_VERSION,
        "fx_source_conflicts": fx_conflicts_all,
        "fx_conversion": {
            "method": "year_end",
            "source_currencies": fx_meta["source_currencies"],
            "converted_currencies": fx_meta["converted_currencies"],
            "hedged": False,
        },
        "currency_note": currency_note(fx_meta),
        "note": (
            "Jahres-Auflösung — historische Jahresrenditen pro Asset-Klasse aus "
            "admin/system/annual-returns, mit Wechselkursen per Jahresende in "
            f"{ref} umgerechnet (Währungsrisiko ungesichert). "
            "Für tägliche Auflösung (Intra-Jahr-Drawdown) "
            "asset_class_price_history befüllen und resolution=daily wählen. "
            "Bug-#8a/H-306: Jahreskosten (Gebührenvereinbarung bzw. Eingabe, siehe "
            "fee_basis/fee_components) werden geometrisch vom Pfad abgezogen; "
            "Produktkosten (TER) nur, soweit in der Eingabe enthalten; bei Strategy-Fee>0 ist zusätzlich der Brutto-Pfad "
            "(soll.gross / benchmark.gross) als Vergleichsbasis verfügbar."
        ),
    }
    _apply_risk_free_note(result, rf_status)
    conflict_note = fx_conflict_note(fx_conflicts_all)
    if conflict_note:
        warnings.append(conflict_note)
        advisor_notes.append(fx_conflict_detail(fx_conflicts_all))
    return _finalize_period(
        result,
        full_years=len(years_in_range),
        available_years=available_years_all,
        requested_start_year=start_year,
        requested_end_year=end_year,
    )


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
    benchmark_side_fee: Mapping[str, Any] | None = None,
    known_at: str | None = None,
    strict_tenant: bool = False,
    fund_replay: list | None = None,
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
        benchmark_side_fee=benchmark_side_fee,
        known_at=known_at,
        strict_tenant=strict_tenant,
        fund_replay=fund_replay,
    )
    if projection_gate is not None:
        result["projection_gate"] = projection_gate.to_payload()
    # H-292 BT-04: ein typisierter Benchmark-Kontext fuer App, JSON und PDF
    # (BT-09: mit Freigabe-Status und Passungspruefung).
    context = benchmark_context_with_governance(
        result, reference=benchmark_reference, binding_reference=binding_reference,
    )
    # H-314 W4-2: feste Fenster, Jahresrenditen und relative Kennzahlen gegen den
    # Benchmark des Kontexts (eine Rechenstelle, alle Kanaele lesen sie).
    result.update(relative_backtest_payload(result, context.result_key))
    _strip_exact(result)
    warnings = result.setdefault("warnings", [])
    if context.suitability_warning:
        warnings.append(context.suitability_warning)
    if context.binding_note:
        warnings.append(context.binding_note)
    if benchmark_note:
        warnings.append(f"Kein Standard-Benchmark: {benchmark_note}")
    result["benchmark_context"] = context.to_payload()
    # H-306 AUD-BT-03: Renditebasis je gezeigter Reihe (JSON, App, PDF).
    result["return_basis_series"] = return_basis_series_for_result(result)
    # H-306 (CIO-Punkt): Herkunft je Reihe (Proxy, Ursprungswaehrung, Umrechnung).
    result["data_source_series"] = data_source_series_for_result(result)
    result["daily_price_provenance"] = daily_price_provenance_for_result(result)  # H-328 (App, PDF)
    result["series_cost_basis"] = series_cost_basis(result)  # H-318a F-7: Legende/Spaltenkopf App
    # A1201 P2-2/P2-3: werden Fondsjahre verwendet, und ist der Vergleich nach
    # Kosten gleichwertig? (eine Stelle fuer App, Backtest- und Depot-Check-PDF)
    result["fund_series_used"] = fund_series_used(result.get("fund_series"))
    fund_costs = fund_costs_block(result.get("fund_series"), result.get("data_source_series"),
                                  fee_basis=result.get("fee_basis"), fee_source=result.get("fee_source"),
                                  fee_bps=result.get("strategy_fee_bps"))
    if fund_costs:
        result["fund_costs"] = fund_costs
        if fund_costs["asymmetric"]:
            _mark_fund_costs_not_equivalent(result)
    # PK-36: Herkunft je Position mit eigenem Fonds (App und PDF, eine Textquelle).
    total_soll = sum(int(v or 0) for v in (result.get("soll_weights_bps") or {}).values())
    for item in result.get("fund_series") or ():
        num, den = (int(x) for x in str(item["weight_bps_exact"]).split("/"))
        # Anteil an der Soll-Strategie in bp, exakt als Dezimaltext (Rundung im Formatierer)
        share = Fraction(num * 10000, den * max(total_soll, 1))
        item["share_text"] = format_bps_as_pct(
            f"{share.numerator // share.denominator}.{(share.numerator % share.denominator) * 10**12 // share.denominator:012d}",
            decimals=2)
    rows = fund_series_rows(result.get("fund_series"), str(result.get("return_currency") or _reference_currency(mandate)))
    if rows:
        result["fund_series_rows"] = rows
        result["fund_metric_origin_rows"] = fund_metric_origin_rows(result.get("fund_series"))
        result["fund_series_labels"] = {"title": FUND_SERIES_TITLE, "headers": list(FUND_SERIES_HEADERS),
                                        "metric_headers": list(FUND_SERIES_METRIC_HEADERS)}
    # H-292 BT-07 (D5): Pflichthinweise (simuliert, Kosten, Waehrung,
    # Aufloesung, Basis des maximalen Verlusts) -- gleicher Text wie im PDF.
    result["required_notices"] = required_notices_for_result(
        result, currency=str(getattr(mandate, "base_currency", None) or "CHF"),
    )
    # H-294: «Jahresend-Drawdown» bei Jahreswerten (App und PDF lesen dies).
    result["drawdown_label"] = drawdown_label(result.get("resolution_used"))
    # H-318a F-3: Zeitraum wie im PDF (Tagesmodus mit erstem und letztem Kurstag).
    result["period_label"] = backtest_period_label(
        result.get("start_year"), result.get("end_year"), result.get("period_dates"),
    )
    # H-318a F-5/F-8: Begriffe der zwei Pfade und Nachkommastellen der
    # Prozent-Kennzahlen aus einer Quelle (App und PDF).
    result["variant_labels"] = {k: dict(v) for k, v in VARIANT_LABELS.items()}
    result["metric_display_decimals"] = dict(BACKTEST_METRIC_PCT_DECIMALS)
    # H-292 BT-16 / D10: Fingerabdruck der Eingaben (Parameter, Gewichte,
    # Datenzeilen mit Version, FX-Kurse) -- jedes Ergebnis ist nachstellbar.
    result.update(backtest_input_evidence(db, result, parameters={
        "start_year": start_year,
        "end_year": end_year,
        "resolution": resolution,
        "strategy_fee_bps": strategy_fee_bps,
        "benchmark_fee_bps": benchmark_fee_bps,
        "benchmark_side_fee": dict(benchmark_side_fee) if benchmark_side_fee else None,  # H-316 (v5)
        "benchmark_weights_bps": dict(benchmark_weights_bps) if benchmark_weights_bps else None,
        "benchmark_sub_weights_bps": (
            dict(benchmark_sub_weights_bps) if benchmark_sub_weights_bps else None
        ),
        "production_mode": production_mode,
        "projection_hidden": bool(projection_gate is not None and projection_gate.is_hidden),
        # Wissensstand nur, wenn er etwas bestimmt (eigene Fonds): ohne eigene
        # Fonds bleibt der Fingerabdruck bitgleich.
        **({"known_at": known_at} if known_at is not None and result.get("fund_series") else {}),
    }))
    return result

# ---------------------------------------------------------------------------
# H-314 W4-2: Jahresrenditen, feste Fenster, Tracking Error / Information Ratio
# ---------------------------------------------------------------------------
def _exact_side(view: Any, basis: str) -> dict | None:
    """Exakte Renditen des rebalancierten Pfads: ``gross`` = vor Gebuehren
    (ohne Gebuehr ist der Pfad selbst brutto), ``net`` = wie konfiguriert."""
    if not isinstance(view, Mapping):
        return None
    block = (view.get("gross") or view) if basis == "gross" else view
    return ((block.get("rebalanced") or {}) if isinstance(block, Mapping) else {}).get(EXACT_KEY)


def _full_years(exact: Mapping[str, Any]) -> dict[int, float]:
    if int(exact["periods_per_year"]) == 1:
        return {int(y): float(r) for y, r in zip(exact["labels"], exact["returns"])}
    return {int(y): float(r) for y, r in exact.get("yearly") or ()}


def _window_series(exact: Mapping[str, Any], key: str, window: tuple[int, int]) -> tuple[list, float | None]:
    """Renditen eines Fensters und Laufzeit fuer die CAGR. Standardfenster =
    die ganze Laufzeit (wie die Kennzahlen); Rollfenster = volle Kalenderjahre."""
    p = int(exact["periods_per_year"])
    if key == "standard":
        return list(exact["returns"]), (exact.get("span_years") if p != 1 else None)
    y0, y1 = window
    picked = [float(r) for label, r in zip(exact["labels"], exact["returns"])
              if y0 <= int(math.floor(float(label))) <= y1]
    return picked, (float(y1 - y0 + 1) if p != 1 else None)


def _relative_with_texts(metrics: dict, result: Mapping[str, Any]) -> dict:
    """Gruende als Kundentext; unter der Mindestdauer (BT-08) keine Kennzahl."""
    if metrics["reason_code"] is None and result.get("metrics_status"):
        status = result["metrics_status"]
        metrics.update(te_bps=None, ir_x100=None, cagr_diff_bps=None, active_mean_bps=None,
                       reason_code=status.get("reason_code"),
                       ir_status={"reason_code": status.get("reason_code")})
        metrics["note"] = status.get("message")
        return metrics
    if metrics["reason_code"] == ReasonCode.BACKTEST_RELATIVE_NOT_MEASURABLE.value:
        metrics["note"] = BACKTEST_RELATIVE_NOT_MEASURABLE_TEXT
    elif (metrics["ir_status"] or {}).get("reason_code") == ReasonCode.BACKTEST_TE_ZERO.value:
        metrics["note"] = BACKTEST_TE_ZERO_TEXT
    elif metrics["periods_per_year"] == 1 and metrics["periods"] < FEW_YEARS_THRESHOLD:
        metrics["note"] = BACKTEST_FEW_YEARS_TEXT.format(n=metrics["periods"])
    else:
        metrics["note"] = None
    return metrics


def _has_fee_side(view: Any) -> bool:
    """Seite mit Gebuehrenabzug: neben dem Pfad steht die Brutto-Variante."""
    return isinstance(view, Mapping) and isinstance(view.get("gross"), Mapping) and bool(view.get("gross"))


#: H-324 P1-2: bei nicht gleichwertigem Netto-Vergleich nicht ausgewiesen.
# H-329 N2: auch die mittlere Ueberrendite und die Benchmark-CAGR netto (gleich
# brutto) fehlen -- aus dem Netto-Block ist keine Differenz ableitbar; die
# Benchmark-CAGR steht im Brutto-Block («vor Gebühren»).
# A1201c-05: auch der Tracking Error netto -- der Gebuehrenabzug f x (1 + g)
# schwankt mit der Rendite g und veraendert die Streuung der Differenzen
# (Strategie brutto = Benchmark brutto, f = 1 %: TE netto 26 bp statt 0).
# Der TE vor Gebuehren bleibt (gleichwertig).
NOT_EQUIVALENT_KEYS = ("ir_x100", "cagr_diff_bps", "active_mean_bps", "cagr_benchmark_bps", "te_bps")
#: A1201b P2-3: eigene Fonds nach TER gegen Reihen vor Kosten -- dieselben
#: Kennzahlen, auf beiden Basen (TER im NAV auch vor Gebuehren).
FUND_COSTS_NOT_SHOWN_KEYS = NOT_EQUIVALENT_KEYS


def _comparison_block(soll: Any, bench: Any) -> dict[str, Any]:
    """H-324 P1-2 (H-315 §1/§6): netto ist nur gleichwertig, wenn beide Seiten
    nach Gebuehren stehen (oder keine Seite eine Gebuehr traegt)."""
    equivalent = bench is None or not _has_fee_side(soll) or _has_fee_side(bench)
    return {
        "net_equivalent": equivalent,
        "reason_code": None if equivalent else ReasonCode.BACKTEST_COMPARISON_NOT_EQUIVALENT.value,
        "text": None if equivalent else BACKTEST_NOT_EQUIVALENT_TABLE_TEXT,
        "not_shown_text": None if equivalent else BACKTEST_NOT_EQUIVALENT_NOT_SHOWN_TEXT,
        "group_labels": {"gross": BACKTEST_GROUP_GROSS_LABEL, "net": BACKTEST_GROUP_NET_LABEL},
        "benchmark_labels": {"gross": BACKTEST_GROUP_GROSS_LABEL,
                             "net": BACKTEST_GROUP_NET_LABEL if equivalent else BACKTEST_GROUP_GROSS_LABEL},
    }


def _schedule_block(start_effective_bps: int, vat_rate_bps: Any, *, daily: bool = False) -> dict[str, Any]:
    """H-324 P1-1 (b) / H-329 N4: Staffel-Hinweis je Aufloesung (Jahresende bzw.
    zeitanteilig auf dem Tageswert)."""
    whole, frac = divmod(int(start_effective_bps), 100)
    template = BACKTEST_FEE_SCHEDULE_APPLIED_DAILY_TEXT if daily else BACKTEST_FEE_SCHEDULE_APPLIED_TEXT
    return {"start_effective_bps": int(start_effective_bps), "vat_rate_bps": vat_rate_bps,
            "text": template.format(c_eff=f"{whole}.{frac:02d}", vat=" inkl. MWST" if vat_rate_bps else "")}


def _daily_cost_context(cost_context: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(cost_context)
    block = out.get("fee_schedule")
    if isinstance(block, Mapping):
        out["fee_schedule"] = _schedule_block(block["start_effective_bps"], block.get("vat_rate_bps"), daily=True)
    return out


def _mark_not_equivalent(block: dict) -> dict:
    """IR, Differenz CAGR und Tracking Error netto nicht ausweisen
    (A1201c-05: der Gebuehrenabzug schwankt mit der Rendite, der Netto-TE
    misst dann Gebuehr statt aktives Risiko); der TE vor Gebuehren bleibt."""
    for key in NOT_EQUIVALENT_KEYS:
        block[key] = None
    block["not_shown"] = {"reason_code": ReasonCode.BACKTEST_COMPARISON_NOT_EQUIVALENT.value,
                          "keys": list(NOT_EQUIVALENT_KEYS), "text": BACKTEST_NOT_EQUIVALENT_NOT_SHOWN_TEXT}
    return block


def _mark_fund_costs_not_equivalent(result: dict) -> None:
    """A1201 P2-3: Fondsjahre eigener Fonds (TER im NAV enthalten) gegen Ersatzreihen
    und Vergleichsgroesse vor Kosten -- auf beiden Basen nicht gleichwertig:
    Differenz CAGR, IR und aktive Rendite nicht ausweisen, die jaehrliche
    Differenz ebenso. A1201b P2-3: auch den Tracking Error nicht -- der
    TER-Abzug ist TER x (1 + g), schwankt mit der Rendite g und veraendert
    damit die Streuung der Differenzen (Pruefer: Fonds = Proxy brutto, TER
    1.5 % -> TE 39 bp statt 0)."""
    relative = result.get("relative_metrics")
    if isinstance(relative, dict) and relative.get("available"):
        for key in WINDOW_KEYS:
            block = relative.get(key)
            for basis in ("gross", "net"):
                part = block.get(basis) if isinstance(block, dict) else None
                if isinstance(part, dict) and part.get("reason_code") is None:
                    for metric in FUND_COSTS_NOT_SHOWN_KEYS:
                        part[metric] = None
                    part["not_shown"] = {"reason_code": ReasonCode.BACKTEST_COMPARISON_NOT_EQUIVALENT.value,
                                         "keys": list(FUND_COSTS_NOT_SHOWN_KEYS), "text": FUND_SERIES_NOT_SHOWN_TEXT}
    table = result.get("annual_table")
    if isinstance(table, dict):
        for row in table.get("rows") or ():
            row["active_gross_bps"] = row["active_net_bps"] = None
        table["rounding_note"], table["rounding_note_text"] = False, None
        table["fund_costs_text"] = FUND_SERIES_NOT_SHOWN_TEXT
    comparison = result.get("comparison")
    if isinstance(comparison, dict):
        comparison["fund_costs_not_equivalent"] = True
        comparison["fund_costs_text"] = FUND_SERIES_COSTS_GROSS_TEXT


def relative_backtest_payload(result: Mapping[str, Any], benchmark_key: str | None) -> dict[str, Any]:
    """``windows``, ``annual_table`` und ``relative_metrics`` (H-314 W4-2 §5).

    Brutto = Strategie vor Gebuehren gegen Benchmark vor Gebuehren; netto =
    Strategie nach Gebuehren gegen den Benchmark wie konfiguriert (Index vor
    Kosten bzw. nach seiner Seitengebuehr). Ohne Strategie-Pfad keine Werte.
    Steht der Benchmark vor Gebuehren, die Strategie nach Gebuehren, ist netto
    nicht gleichwertig (``comparison``): IR, Differenz CAGR und jaehrliche
    Differenz netto werden nicht ausgewiesen (H-324 P1-2)."""
    soll = result.get("soll")
    s_net = _exact_side(soll, "net")
    if s_net is None:
        return {"windows": None, "annual_table": None, "relative_metrics": None, "comparison": None}
    bench = result.get(benchmark_key) if benchmark_key else None
    comparison = _comparison_block(soll, bench if _exact_side(bench, "net") is not None else None)
    sides = {basis: (_exact_side(soll, basis), _exact_side(bench, basis)) for basis in ("gross", "net")}
    years_s = _full_years(s_net)
    years_b = _full_years(sides["net"][1]) if sides["net"][1] is not None else None
    common = sorted(set(years_s) & set(years_b)) if years_b is not None else sorted(years_s)
    windows = standard_windows(common)
    out_windows: dict[str, Any] = {"full_years": windows["full_years"]}
    gap_text = gap_years_text(windows["gap_years"]) if windows["gap_years"] else ""
    for key in WINDOW_KEYS:
        span = windows.get(key)
        status = windows["status"].get(key)
        gap = bool(status) and status["reason_code"] == ReasonCode.BACKTEST_ROLLING_WINDOW_GAP.value
        out_windows[key] = {
            # H-340 C-H340-04: mit Luecke ist das Standardfenster die ganze Laufzeit (so beschriftet).
            "label": (BACKTEST_WINDOW_WHOLE_PERIOD_LABEL if key == "standard" and gap_text
                      else BACKTEST_WINDOW_LABELS[key]),
            "start_year": span[0] if span else None, "end_year": span[1] if span else None,
            "years": (span[1] - span[0] + 1) if span else None,
            "gap_years": list(windows["gap_years"]) if key == "standard" else [],
            # H-340: Zeitraum-Zelle als Kundentext (PDF und App gleich)
            "span_text": ((BACKTEST_WINDOW_SPAN_GAP_TEXT if key == "standard" and gap_text
                           else BACKTEST_WINDOW_SPAN_TEXT).format(
                start=span[0], end=span[1], years=span[1] - span[0] + 1, full=windows["full_years"])
                if span else None),
            "reason_code": (ReasonCode.BACKTEST_ROLLING_WINDOW_GAP.value if gap
                            else ReasonCode.BACKTEST_ROLLING_WINDOW_SHORT.value if status else None),
            "note": (BACKTEST_ROLLING_GAP_TEXT.format(gap=gap_text, start=status["block"][0],
                                                      end=status["block"][1], n=status["contiguous_years"])
                     if gap else BACKTEST_ROLLING_SHORT_TEXT.format(n=status["full_years"]) if status
                     else (BACKTEST_WINDOW_GAPS_NOTE_TEXT if len(windows["gap_years"]) > 1
                           else BACKTEST_WINDOW_GAP_NOTE_TEXT).format(gap=gap_text)
                     if key == "standard" and gap_text and span else None),
        }
    gross_s, gross_b = (_full_years(e) if e is not None else None for e in sides["gross"])
    table = annual_return_table(
        common, [gross_s[y] for y in common], [years_s[y] for y in common],
        [gross_b[y] for y in common] if gross_b is not None else None,
        [years_b[y] for y in common] if years_b is not None else None,
    )
    gross_partial = {p["year"]: p["return_bps"] for p in ((sides["gross"][0] or {}).get("partial") or ())}
    table["partial_periods"] = [
        {"year": p["year"], "from_date": p["from_date"], "to_date": p["to_date"],
         "strategy_gross_bps": gross_partial.get(p["year"]), "strategy_net_bps": p["return_bps"]}
        for p in (s_net.get("partial") or ())]
    if not comparison["net_equivalent"]:
        for row in table["rows"]:
            row["active_net_bps"] = None
        table["rounding_note"] = any(
            row.get("active_gross_bps") is not None
            and row["active_gross_bps"] != row["strategy_gross_bps"] - row["benchmark_gross_bps"]
            for row in table["rows"])
    table["rounding_note_text"] = BACKTEST_ROUNDING_NOTE_TEXT if table["rounding_note"] else None
    # H-340: «jedes Kalenderjahr» nur ohne Lücke; sonst wird sie genannt.
    table["intro_text"] = (BACKTEST_ANNUAL_TABLE_GAP_TEXT.format(gap=gap_text) if gap_text
                           else BACKTEST_ANNUAL_TABLE_TEXT)
    if bench is None or sides["net"][1] is None:
        return {"windows": out_windows, "annual_table": table, "comparison": comparison,
                "relative_metrics": {"available": False, "note": BACKTEST_NO_BENCHMARK_TEXT}}
    relative: dict[str, Any] = {"available": True, "note": None,
                                "daily_note": BACKTEST_DAILY_STANDARD_TEXT
                                if int(s_net["periods_per_year"]) != 1 else None}
    daily = int(s_net["periods_per_year"]) != 1
    for key in WINDOW_KEYS:
        span = windows.get(key)
        if span is None and key == "standard" and daily and s_net.get("labels"):
            # Tagesmodus: das Standardfenster ist die ganze Laufzeit (daily_note),
            # auch ohne volles Kalenderjahr -- sonst stuende «nicht messbar» ohne Grund.
            span = (int(math.floor(float(s_net["labels"][0]))), int(math.floor(float(s_net["labels"][-1]))))
        block: dict[str, Any] = {}
        for basis, (s_exact, b_exact) in sides.items():
            if span is None:
                block[basis] = None
                continue
            s_ret, s_span = _window_series(s_exact, key, span)
            b_ret, _b_span = _window_series(b_exact, key, span)
            block[basis] = _relative_with_texts(compute_relative_metrics(
                s_ret, b_ret, int(s_exact["periods_per_year"]), span_years=s_span), result)
            if basis == "net" and not comparison["net_equivalent"] and block[basis]["reason_code"] is None:
                _mark_not_equivalent(block[basis])
        if (out_windows[key]["start_year"] is None and span is not None and block.get("gross")
                and block["gross"]["reason_code"] == ReasonCode.BACKTEST_PERIOD_TOO_SHORT.value):
            # Tagesmodus ohne volles Jahr (immer unter der Mindestdauer, BT-08): der
            # Grund steht beim Fenster (App/PDF zeigen ihn).
            out_windows[key].update(reason_code=ReasonCode.BACKTEST_PERIOD_TOO_SHORT.value,
                                    note=block["gross"]["note"])
        relative[key] = block
    return {"windows": out_windows, "annual_table": table, "relative_metrics": relative,
            "comparison": comparison}


def _strip_exact(result: dict) -> None:
    """Interne exakte Reihen vor der Ausgabe entfernen."""
    for key in ("soll", "benchmark", "benchmark_sub_asset"):
        view = result.get(key)
        if not isinstance(view, dict):
            continue
        for block in (view, view.get("gross") or {}):
            for variant in ("rebalanced", "no_rebalance"):
                if isinstance(block.get(variant), dict):
                    block[variant].pop(EXACT_KEY, None)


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
    "Alternative_Gold": "Gold",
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
    H-292 BT-20: ungueltige Eintraege werden nicht mehr still uebersprungen,
    sondern typisiert abgelehnt (422); Domaene und Summe prueft der Service.
    [INT] eine Fassung fuer App-Route und PDF-Route (#1099 x #1113).
    """
    if not value or not value.strip():
        return None
    out: dict[str, int] = {}
    for part in value.split(","):
        key, sep, bps_str = part.partition(":")
        key = key.strip()
        try:
            bps = int(bps_str.strip())
        except (TypeError, ValueError):
            bps = None
        if not sep or not key or bps is None or key in out:
            raise DomainError(
                ReasonCode.BACKTEST_BENCHMARK_WEIGHTS_INVALID,
                f"Sub-Asset-Benchmark: Eintrag «{part.strip()}» ist ungültig "
                "(Format «Schlüssel:bps», ganze Zahl, jeder Schlüssel einmal).",
                http_status=422,
                extra={"benchmark": "Sub-Asset-Benchmark", "entry": part.strip()},
            )
        out[key] = bps
    return out


def _fee_label(fee_bps: Any) -> str | None:
    fee = max(0, int(fee_bps or 0))
    return format_bps_as_pct(fee, decimals=2) if fee > 0 else None


def _notice_vat(result: Mapping[str, Any]) -> dict[str, Any]:
    """C305-01: Satz exkl. MWST und MWST-Status der Strategie fuer den Kostentext."""
    deduction = ((result.get("fee_deduction") or {}).get("strategy")) or {}
    return {
        "fee_bps": int(result.get("strategy_fee_bps") or 0),
        "fee_vat_status": deduction.get("vat_status"),
        "fee_vat_rate_bps": deduction.get("vat_rate_bps"),
    }


def required_notices_for_result(result: Mapping[str, Any], *, currency: str) -> list[dict[str, str]]:
    """H-292 BT-07 (D5): Pflichthinweise zu einem Backtest-Ergebnis
    (Texte: core/customer_terms.py, Abschnitt H-292 BT-07)."""
    fx = result.get("fx_conversion") or {}
    context = result.get("benchmark_context") or {}
    benchmark_present = bool(context.get("result_key")) if context else bool(result.get("benchmark"))
    notices = required_notices(
        currency=currency,
        resolution_used=result.get("resolution_used"),
        fee_label=_fee_label(result.get("strategy_fee_bps")),
        fee_basis=result.get("fee_basis"),
        **_notice_vat(result),
        return_currency=result.get("return_currency"),
        converted_currencies=fx.get("converted_currencies") if isinstance(fx, Mapping) else None,
        # H-306 AUD-BT-10: abgezogene Komponenten und Kostenbasis des Benchmarks.
        fee_components=fee_component_labels(result.get("fee_components")),
        fee_source=result.get("fee_source"),
        benchmark_present=benchmark_present,
        benchmark_fee_label=_benchmark_fee_label(result),
        return_basis_series=return_basis_series_for_result(result),
        data_source_series=data_source_series_for_result(result),
        daily_price_provenance=daily_price_provenance_for_result(result),
        blocked=bool(result.get("blocked")),
        fee_schedule=bool(result.get("fee_schedule")),  # H-324 P1-1 (b)
    )
    return with_fund_series_notices(_with_side_fee_notices(notices, result, benchmark_present),  # PK-36
                                    fund_series_used(result.get("fund_series")) and not result.get("blocked"),
                                    (result.get("fund_costs") or {}).get("text"))


def _benchmark_fee_label(result: Mapping[str, Any]) -> str | None:
    return benchmark_fee_notice_label(_fee_label(result.get("benchmark_fee_bps")), result.get("benchmark_side_fee"))


def _with_side_fee_notices(notices, result: Mapping[str, Any], benchmark_present: bool):
    return with_side_fee_notices(notices, result.get("benchmark_side_fee"),
                                 result.get("comparison_equivalence"), benchmark_present,
                                 fund_cost_basis(data_source_series_for_result(result)))


def return_basis_series_for_result(result: Mapping[str, Any]) -> list[list] | None:
    """H-306 AUD-BT-03: ``[[Bezeichnung, Basis], ...]`` der Reihen mit Gewicht
    in SOLL oder gezeigtem Benchmark; ``None`` = Daten ohne Basisangabe
    (Tageskurse, blockierte Ergebnisse)."""
    by_series = result.get("return_basis_by_series")
    if not isinstance(by_series, Mapping):
        return None
    context = result.get("benchmark_context") or {}
    bm = result.get(context.get("result_key") or "benchmark") if context.get("result_key") else None
    bm_weights = (bm.get("weights_bps") if isinstance(bm, Mapping) else None) or {}
    weights = result.get("soll_weights_bps") or {}
    no_dist = set(result.get("price_equals_total_return_series") or ())
    out = [
        [_BUCKET_LABELS_DE.get(k, k), _display_basis(by_series.get(k), k in no_dist)]
        for k in _BUCKET_ORDER
        if k in by_series and (int(weights.get(k) or 0) > 0 or int(bm_weights.get(k) or 0) > 0)
    ]
    sub_meta = result.get("benchmark_sub_asset_meta") or {}
    if context.get("result_key") == "benchmark_sub_asset" and sub_meta:
        sub_weights = sub_meta.get("sub_weights_bps") or {}
        sub_no_dist = set(sub_meta.get("price_equals_total_return_series") or ())
        for key, basis in (sub_meta.get("return_basis_by_series") or {}).items():
            if int(sub_weights.get(key) or 0) > 0:
                out.append([SUB_ASSET_LABELS_DE.get(key, str(key).replace("_", " ")),
                            _display_basis(basis, key in sub_no_dist)])
    return out


def _display_basis(basis: str | None, no_distribution: bool) -> str | None:
    """H-328: «PR» eines Instruments ohne Ausschuettung heisst in der Anzeige
    ``PR_NO_DISTRIBUTION`` (Kursrendite = Gesamtrendite); die Rohbasis in
    ``return_basis_by_series`` bleibt unveraendert «PR»."""
    return "PR_NO_DISTRIBUTION" if no_distribution and basis == "PR" else basis


def data_source_series_for_result(result: Mapping[str, Any]) -> list[list] | None:
    """H-306 (CIO-Punkt): ``[[Bezeichnung, Proxy-Name | None, [Waehrungen],
    Art | None]]`` der Reihen mit Gewicht in SOLL oder gezeigtem Benchmark;
    ``None`` = keine Herkunftsangabe (z. B. blockiertes Ergebnis). H-318a F-2:
    Art der Ersatzreihe (``index_fund``/``market_series``) fuer den Kundentext."""
    prov = result.get("series_provenance")
    if not isinstance(prov, Mapping) or not prov:
        return None
    context = result.get("benchmark_context") or {}
    bm = result.get(context.get("result_key") or "benchmark") if context.get("result_key") else None
    bm_weights = (bm.get("weights_bps") if isinstance(bm, Mapping) else None) or {}
    weights = result.get("soll_weights_bps") or {}
    out = [
        [_BUCKET_LABELS_DE.get(k, k), (prov.get(k) or {}).get("proxy_name"),
         list((prov.get(k) or {}).get("currencies") or []), (prov.get(k) or {}).get("proxy_kind")]
        for k in _BUCKET_ORDER
        if k in prov and (int(weights.get(k) or 0) > 0 or int(bm_weights.get(k) or 0) > 0)
    ]
    sub_meta = result.get("benchmark_sub_asset_meta") or {}
    if context.get("result_key") == "benchmark_sub_asset" and sub_meta:
        sub_weights = sub_meta.get("sub_weights_bps") or {}
        for key, item in (sub_meta.get("series_provenance") or {}).items():
            if int(sub_weights.get(key) or 0) > 0:
                out.append([SUB_ASSET_LABELS_DE.get(key, str(key).replace("_", " ")),
                            item.get("proxy_name"), list(item.get("currencies") or []),
                            item.get("proxy_kind")])
    # A1201 P2-1: Reihen eigener Fonds, die wirklich rechnen (Fondsjahre), mit
    # Fondswaehrung -- der Datenquellen-Satz nennt ihre Umrechnung.
    for item in result.get("fund_series") or ():
        if item.get("fund_years"):
            out.append([str(item.get("label") or ""), None, [str(item.get("currency") or "")], FUND_NAV_SOURCE_KIND])
    return out


def daily_price_provenance_for_result(result: Mapping[str, Any]) -> list[list] | None:
    """H-328 P0-1a: ``[[Bezeichnung, Anbieter | None, Basis | None,
    Bereinigungsstand | None]]`` der Reihen mit Gewicht in SOLL oder gezeigtem
    Benchmark, nur im Tagesmodus; ``None`` sonst (Jahresmodus, blockiert)."""
    prov = result.get("series_provenance")
    if result.get("resolution_used") != "daily" or not isinstance(prov, Mapping) or not prov:
        return None
    context = result.get("benchmark_context") or {}
    bm = result.get(context.get("result_key") or "benchmark") if context.get("result_key") else None
    bm_weights = (bm.get("weights_bps") if isinstance(bm, Mapping) else None) or {}
    weights = result.get("soll_weights_bps") or {}
    return [
        [_BUCKET_LABELS_DE.get(k, k), (prov.get(k) or {}).get("provider"), (prov.get(k) or {}).get("return_basis"),
         (prov.get(k) or {}).get("adjustment_as_of")]
        for k in _BUCKET_ORDER
        if k in prov and (int(weights.get(k) or 0) > 0 or int(bm_weights.get(k) or 0) > 0)
    ]


def fee_component_labels(components: Any) -> list[tuple[str, str]]:
    """H-306 AUD-BT-10: ``[{"label", "bps"}]`` -> ``[(Bezeichnung, «1.00 %»)]``."""
    return [
        (str(c.get("label") or c.get("key")), format_bps_as_pct(int(c.get("bps") or 0), decimals=2))
        for c in (components or ()) if isinstance(c, Mapping) and int(c.get("bps") or 0) > 0
    ]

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
# v4 (24.12., C305-01): + Herkunft je Seite (``fee_origin``: Vereinbarung des
# Mandats / der Firma / freie Eingabe / keine) und Abzug (``fee_deduction``) --
# gleiche Saetze aus anderer Herkunft ergeben einen anderen Fingerabdruck.
# v6 (H-328 P2-1): Datenzeilen nur mit ihren Werten und ihrer Herkunft (ohne
# ``updated_at``), Tageskurse nur der verwendeten Quelle je Klasse samt Anbieter,
# Basis, Bereinigungsstand und Rohkurs, Wechselkurse nur der verwendeten
# Waehrungen: ein identisches Nachladen laesst den Fingerabdruck gleich, eine
# geaenderte Zahl oder Herkunft aendert ihn.
BACKTEST_INPUT_EVIDENCE_KIND = "ares.backtest.input.v6"  # v5 (H-316): + Benchmark-Seitengebuehr, Gleichwertigkeit
# H-306 AUD-BT-01 (22.12.): Renditen/Pfade ohne bp-Rundung bis zur Kennzahl --
# gleiche Eingaben ergeben andere (genaue) Kennzahlen, daher neue Methodenversion.
# Sie umfasst auch die feste FX-Quellenprioritaet (AUD-BT-07,
# services.backtest_data.FX_SOURCE_PRIORITY_VERSION).
# H-314 W4-2/W4-3 (26.12.): + Jahresrenditetabelle, feste Fenster, TE/IR und
# Gebuehrenstaffel im Netto-Pfad -- neue Felder und neue PDF-Gliederung.
BACKTEST_METHOD_VERSION = "ares.backtest.method.2026-12-26"
BACKTEST_INPUT_EVIDENCE_HASH_SCHEME = SCHEME_V1_STR_DEFAULT  # Inventar: test_core_evidence_byte_equality

# Spalten, die das Daten-Schema-Paket (H-292 BT-01/BT-12) ergaenzt; vorher
# fehlen sie und gehen als None ein.
_OPTIONAL_RETURN_COLUMNS = ("return_currency", "return_basis")
# H-328 (v6): Herkunft je Tageskurs; die Abrufzeit (``fetched_at``) gehoert
# nicht dazu -- ein bestaetigender Abruf aendert keine Zahl.
_PRICE_PROVENANCE_COLUMNS = ("provider", "symbol", "return_basis", "adjustment_as_of", "raw_close_rappen")


def _fx_currencies_used(result: Mapping[str, Any]) -> list[str] | None:
    """v6: Waehrungen, deren CHF-Kurse die Rechnung liest (umgerechnete
    Reihen und eine Referenzwaehrung ausser CHF); ``None`` = unbekannt (alle)."""
    fx = result.get("fx_conversion") or {}
    converted = fx.get("converted_currencies") if isinstance(fx, Mapping) else None
    sub = (result.get("benchmark_sub_asset_meta") or {}).get("converted_currencies")
    if converted is None and sub is None:
        return None
    ref = str(result.get("return_currency") or "CHF").upper()
    return sorted(set(converted or []) | set(sub or []) | ({ref} - {"CHF"}))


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
         r.source, *(getattr(r, c, None) for c in _OPTIONAL_RETURN_COLUMNS)]
        for r in rows
    ]
    return sorted(out, key=lambda x: [str(v) for v in x])


def _price_rows(db: Session, start_date: str, end_date: str,
                sources_used: Mapping[str, str] | None = None) -> list[list]:
    rows = (
        db.query(AssetClassPriceHistory)
        .filter(AssetClassPriceHistory.price_date >= start_date,
                AssetClassPriceHistory.price_date <= end_date)
        .all()
    )
    if sources_used:
        # v6: nur die verwendete Quelle je Klasse (services.backtest_data).
        used = {(ASSET_CLASS_EN_TO_DE.get(k, k), str(v)) for k, v in sources_used.items()}
        rows = [r for r in rows if (str(r.asset_class or ""), str(r.source or "")) in used]
    out = [
        [str(r.asset_class or ""), str(r.price_date), int(r.close_rappen), r.currency,
         r.source, *(getattr(r, c, None) for c in _PRICE_PROVENANCE_COLUMNS)]
        for r in rows
    ]
    return sorted(out, key=lambda x: [str(v) for v in x])


def _fx_rows(db: Session, start_date: str, end_date: str,
             currencies: Iterable[str] | None = None) -> list[list]:
    # H-317b: die amtliche Monatsendreihe («reference:*») rechnet der Backtest
    # nie (nur Stress) -- sie gehoert daher nicht zu seinen Eingangsdaten.
    rows = (
        db.query(AssetClassFxHistory)
        .filter(AssetClassFxHistory.price_date >= start_date,
                AssetClassFxHistory.price_date <= end_date)
        .all()
    )
    rows = [r for r in rows if not is_monthly_reference_fx_source(r.source)]
    if currencies is not None:
        wanted = {str(c).upper() for c in currencies}
        rows = [r for r in rows if str(r.currency or "").upper() in wanted]
    out = [
        [str(r.currency or ""), str(r.price_date), int(r.rate_to_chf_x10000), r.source]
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
            prices = _price_rows(db, *window, result.get("price_sources_used"))
        fx = _fx_rows(db, *window, _fx_currencies_used(result))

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
            # C305-01 (v4): Herkunft und Abzug getrennt, je Seite.
            "fee_origin": dict(result.get("fee_origin") or {}) or None,
            "fee_deduction": dict(result.get("fee_deduction") or {}) or None,
            # H-316 (v5): Benchmark-Seitengebuehr (kanonisch) und Gleichwertigkeit.
            "benchmark_side_fee": result.get("benchmark_side_fee"),
            "comparison_equivalent": bool((result.get("comparison_equivalence") or {}).get("equivalent")),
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
    if result.get("fund_series"):
        # PK-36: gebundene Fassung je Fondsreihe (Reihe, Version, Pruefwert,
        # Freigabe, Wissensstand) und die verwendeten Werte -- eine spaetere
        # Nachlieferung oder ein Ersatz aendert den Fingerabdruck.
        payload["data"]["fund_series"] = [
            {k: item.get(k) for k in ("product_id", "series_id", "version", "state_sha256", "points_sha256",
                                      "point_count", "approved_at",
                                      "known_at", "known_at_source", "years", "valuation_days",
                                      "returns_exact", "fx_used",
                                      "share_of_bucket", "method_version")}
            for item in result["fund_series"]]
    if resolution_used == "daily":
        # H-328 P2-3 (Pruefer A1177): nicht gewaehlte Tagesquellen gehen nicht
        # in die Zahlen ein, loesen aber Hinweise aus -> Konfliktliste (Quelle,
        # Anzahl, erster/letzter Tag) gehoert zum Fingerabdruck. Wechselkurse
        # aller Quellen der verwendeten Waehrungen stehen bereits in
        # ``data.fx_rates``.
        payload["data"]["price_source_conflicts"] = list(result.get("price_source_conflicts") or [])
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
