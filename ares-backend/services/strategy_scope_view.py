"""PK-02 / PK-08 (H-323 M3-M5, H-361): Sicht des Strategiedokuments auf das
Gesamtvermögen und auf den Verlauf je Vermögensbasis.

Rechnet nichts neu. Die Quellen:
- Überleitung: ``services.advisory_report._build_wealth_summary``, dieselbe
  Funktion wie Sektion 4 des Beratungsberichts (Etiketten und Werte gleich),
  dazu Strategiebasis und Reserve der Strategieseite.
- Aufteilung IST/SOLL: ``total_allocation`` der Strategie-Payload
  (``portfolio_engine_gesamtvermoegen._build_total_wealth_allocation``).
- Verlauf und Kennzahlen: ``monte_carlo`` derselben Payload. Der SOLL-Fächer
  des Beratungsvermögens kommt aus ``report_fan_from_artifact`` wie der Fächer
  des Beratungsberichts.

Die Funktionen liefern nur Daten (Beträge in Rappen, Gewichte in bps); das PDF
formatiert sie.
"""
from __future__ import annotations

from typing import Any, Mapping

from core.customer_terms import (
    ADVISORY_WEALTH_LABEL,
    BRIDGE_GROSS_LABEL,
    BRIDGE_LIABILITIES_LABEL,
    BRIDGE_OTHER_LABEL,
    BRIDGE_PENSION_LABEL,
    BRIDGE_PENSION_OUTSIDE_LABEL,
    BRIDGE_PROPERTY_LABEL,
    BRIDGE_PROPERTY_OUTSIDE_LABEL,
    BRIDGE_RESERVE_LABEL,
    BRIDGE_STRATEGY_BASE_LABEL,
    TOTAL_WEALTH_LABEL,
)

_BUCKETS = ("equities", "bonds", "real_estate", "alternatives", "liquidity")
PENSION_KEY = "pension_bound"


def _int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def total_wealth_bridge(summary: Mapping[str, Any] | None, *, strategy_base_rappen: int | None,
                        reserve_rappen: int | None) -> dict[str, Any]:
    """Überleitung Beratungsvermögen -> brutto -> Kredite -> Gesamtvermögen.

    ``status``: ``blocked`` (kein belegter Kurs, keine Summe), ``advisory_only``
    (Gesamtvermögen = Beratungsvermögen, keine weiteren Zeilen) oder ``ok``.
    ``rows``: (Etikett, Rappen, Art) mit Art ``item`` / ``sub`` / ``minus`` /
    ``total``. Die Summe ist exakt: Beratung + ausserhalb - Kredite = Gesamt.
    """
    summary = summary or {}
    total = _int(summary.get("gesamtvermoegen_rappen"))
    advisory = _int(summary.get("beratungsvermoegen_rappen"))
    credits = _int(summary.get("kredite_rappen"))
    outside = summary.get("ausserhalb_beratung_rappen")
    if total is None or advisory is None or credits is None or not isinstance(outside, Mapping):
        return {"status": "blocked", "rows": [], "currency": summary.get("amount_currency")}
    prop = _int(outside.get("immobilien")) or 0
    pension = _int(outside.get("vorsorge")) or 0
    other = _int(outside.get("uebrige")) or 0
    if advisory + prop + pension + other - credits != total:
        # Nie eine Überleitung zeigen, die nicht aufgeht.
        return {"status": "blocked", "rows": [], "currency": summary.get("amount_currency")}
    base = {"currency": summary.get("amount_currency"), "total_rappen": total, "advisory_rappen": advisory}
    if prop == pension == other == credits == 0:
        return {**base, "status": "advisory_only", "rows": []}
    # Gleiches Etikett, gleicher Wert: «Immobilien»/«Vorsorge» wie im Bericht nur,
    # wenn der Teil ausserhalb dem Berichtswert entspricht.
    prop_label = BRIDGE_PROPERTY_LABEL if prop == (_int(summary.get("immobilien_rappen")) or 0) \
        else BRIDGE_PROPERTY_OUTSIDE_LABEL
    pension_label = BRIDGE_PENSION_LABEL if pension == (_int(summary.get("vorsorge_rappen")) or 0) \
        else BRIDGE_PENSION_OUTSIDE_LABEL
    rows: list[tuple[str, int, str]] = [(ADVISORY_WEALTH_LABEL, advisory, "item")]
    reserve = max(0, _int(reserve_rappen) or 0)
    strategy_base = _int(strategy_base_rappen)
    if reserve and strategy_base is not None and strategy_base + reserve == advisory:
        rows += [(BRIDGE_STRATEGY_BASE_LABEL, strategy_base, "sub"), (BRIDGE_RESERVE_LABEL, reserve, "sub")]
    for label, amount in ((prop_label, prop), (pension_label, pension), (BRIDGE_OTHER_LABEL, other)):
        if amount:
            rows.append((label, amount, "item"))
    if credits:
        rows.append((BRIDGE_GROSS_LABEL, advisory + prop + pension + other, "subtotal"))
        rows.append((BRIDGE_LIABILITIES_LABEL, credits, "minus"))
    rows.append((TOTAL_WEALTH_LABEL, total, "total"))
    return {**base, "status": "ok", "rows": rows, "other_rappen": other}


def total_wealth_allocation_rows(total_allocation: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Zeilen IST/SOLL auf dem Gesamtvermögen aus ``total_allocation`` (Engine).

    Je Zeile: ``key`` (Anlageklasse bzw. ``pension_bound``), Beträge und bps
    unverändert aus der Payload. ``None`` ohne Payload.
    """
    if not isinstance(total_allocation, Mapping):
        return None
    entries = list(total_allocation.get("allocation") or [])
    rows: list[dict[str, Any]] = []
    for idx, entry in enumerate(entries):
        if not isinstance(entry, Mapping):
            return None
        key = PENSION_KEY if entry.get("is_pension_bound") else (_BUCKETS[idx] if idx < len(_BUCKETS) else None)
        if key is None:
            return None
        rows.append({
            "key": key,
            "is_foundation": bool(entry.get("is_foundation")),
            "current_amount_rappen": int(entry.get("current_amount_rappen") or 0),
            "target_amount_rappen": int(entry.get("target_amount_rappen") or 0),
            "current_weight_bps": int(entry.get("current_weight_bps") or 0),
            "target_weight_bps": int(entry.get("target_weight_bps") or 0),
        })
    return {
        "rows": rows,
        "total_base_rappen": int(total_allocation.get("total_base_rappen") or 0),
        "foundation_rappen": int(total_allocation.get("foundation_in_net_wealth_rappen") or 0),
        "reserve_kept_rappen": int(total_allocation.get("reserve_kept_rappen") or 0),
        "net_wealth_non_positive": bool(total_allocation.get("net_wealth_non_positive")),
    }


def _series(mc: Mapping[str, Any], key: str) -> list[int]:
    values = mc.get(key)
    if not isinstance(values, list):
        return []
    out = []
    for value in values:
        number = _int(value)
        if number is None:
            return []
        out.append(number)
    return out


def _fan(mc: Mapping[str, Any], prefix: str, n: int) -> dict[str, list[int]] | None:
    fan = {q: _series(mc, f"{prefix}_{q}_series_rappen") for q in ("p10", "p50", "p90")}
    return fan if all(len(v) == n for v in fan.values()) and n >= 2 else None


def scope_projection(payload: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Verlauf IST/SOLL und Kennzahlen je Vermögensbasis aus der Strategie-Payload.

    Beratungsvermögen: SOLL = Fächer des Beratungsberichts
    (``report_fan_from_artifact``, Reserve-Sockel eingerechnet), IST =
    ``current_*``-Reihen. Gesamtvermögen: ``total_target_*``/``total_current_*``.
    Kennzahlen nur, wo die Simulation sie liefert; sonst ``None``.
    """
    from services.monte_carlo_paths import report_fan_from_artifact

    if not isinstance(payload, Mapping):
        return None
    mc = payload.get("monte_carlo")
    if not isinstance(mc, Mapping) or not _series(mc, "target_p50_series_rappen"):
        return None
    labels = _series(mc, "year_labels")
    n = len(labels)
    fan = report_fan_from_artifact(payload)
    soll_adv = {q: [int(v) for v in fan.get(q) or []] for q in ("p10", "p50", "p90")}
    if not all(len(v) == n for v in soll_adv.values()):
        return None
    ist_adv = _fan(mc, "current", n)
    if ist_adv is None:
        return None
    axis = {
        "time_axis": [str(label) for label in labels],
        "axis_year_labels": list(fan.get("axis_year_labels") or []),
        "axis_tick_indices": list(fan.get("axis_tick_indices") or []),
    }

    def metrics(side: str) -> dict[str, int | None]:
        return {
            "return_bps": _int(mc.get(f"{side}_annualized_return_p50_bps")),
            "var_95_bps": _int(mc.get(f"{side}_var_95_1y_bps")),
            "volatility_bps": _int(mc.get(f"{side}_volatility_1y_bps")),
            "max_drawdown_bps": _int(mc.get(f"{side}_max_drawdown_p50_bps")),
        }

    return {
        **axis,
        "end_year_label": str(labels[-1]) if labels else None,
        "advisory": {"soll": soll_adv, "ist": ist_adv,
                     "soll_metrics": metrics("target"), "ist_metrics": metrics("current")},
        "total": (
            {"soll": soll_total, "ist": ist_total}
            if (soll_total := _fan(mc, "total_target", n)) and (ist_total := _fan(mc, "total_current", n))
            else None
        ),
        "currency": None,
    }
