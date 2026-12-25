"""H-316 (Owner-Konzept H-315): Gebuehr je Vergleichsseite -- Datenzugriff.

Regeln und Texte liegen im Stdlib-Blatt ``core.fee_agreement`` (eine Quelle);
dieses Modul liest und schreibt nur:

* IST: ``wealth_positions.provider_fee_json`` je aktivem Wertschriftendepot im
  Beratungsvermoegen (Vertrag beim heutigen Anbieter gehoert zum Depot; die
  Position haengt am Kunden, gilt also fuer alle seine Mandate).
* Benchmark: ``mandates.benchmark_fee_json`` (angenommene Gebuehr eines
  investierbaren Benchmarks; NULL = Index vor Kosten).

Schreiben nur ueber die eigenen Routen (``routers/allocation.py``) mit
Aenderungsprotokoll. Kein Commit hier.
"""
from __future__ import annotations

from datetime import date
from typing import Any, Callable

from sqlalchemy.orm import Session

from core.fee_agreement import (
    IST_STALE_MONTHS,
    SIDE_BENCHMARK,
    SIDE_IST,
    SideFeeInvalid,
    blended_ist_status_text,
    ist_fee_blend_from_positions,
    is_provider_fee_depot,
    normalize_side_fee,
    parse_side_fee_json,
    provider_fee_of,
    side_fee_audit_text,
    side_fee_json,
)
from models.wealth import WealthPosition


class SideFeeWriteError(Exception):
    def __init__(self, status_code: int, detail) -> None:
        super().__init__(str(detail))
        self.status_code = status_code
        self.detail = detail


def advisory_depots(db: Session, client_id) -> list[WealthPosition]:
    rows = db.query(WealthPosition).filter(
        WealthPosition.client_id == client_id, WealthPosition.deleted_at.is_(None),
        WealthPosition.position_type == "Depot",
    ).order_by(WealthPosition.created_at, WealthPosition.id).all()
    return [row for row in rows if is_provider_fee_depot(row)]


def ist_fee_blend(db: Session, mandate: Any, *, convert: Callable[[Any], int], total_rappen: int) -> dict:
    return ist_fee_blend_from_positions(advisory_depots(db, mandate.client_id), convert, total_rappen)


def fee_age_note(canonical: dict | None, today: date | None = None) -> str | None:
    """H-316 F10: Hinweis, wenn die Angabe aelter als 12 Monate ist (keine Sperre)."""
    if not canonical or not canonical.get("as_of"):
        return None
    today = today or date.today()
    as_of = date.fromisoformat(str(canonical["as_of"]))
    months = (today.year - as_of.year) * 12 + today.month - as_of.month - (today.day < as_of.day)
    if months >= IST_STALE_MONTHS:
        return f"Angabe zur Vermögensverwaltungsgebühr älter als {IST_STALE_MONTHS} Monate."
    return None


def provider_fees_overview(db: Session, mandate: Any) -> dict:
    """Je Beratungsdepot: Gebuehr (kanonisch), Kundensatz und Status des Mandats.
    Werte in der Erfassungswaehrung der Position (Anzeige); der gewichtete Satz
    der Prognose rechnet in der Referenzwaehrung."""
    depots = advisory_depots(db, mandate.client_id)
    same_ccy = len({str(d.currency or "CHF").upper() for d in depots}) <= 1
    blend = ist_fee_blend_from_positions(depots, lambda p: int(p.current_value_rappen or 0),
                                         sum(int(d.current_value_rappen or 0) for d in depots))
    items = []
    for depot, row in zip(depots, blend["depots"]):
        fee = row["fee"]
        items.append({
            "wp_id": row["wp_id"], "label": row["label"], "depot_bank": depot.depot_bank,
            "value_rappen": int(depot.current_value_rappen or 0), "currency": str(depot.currency or "CHF"),
            "fee": fee, "invalid": row["invalid"], "fee_text": row["text"],
            "age_note": fee_age_note(fee),
        })
    return {
        "mandate_id": str(mandate.id), "status": blend["status"],
        "status_text": blended_ist_status_text(blend),
        "depot_count": blend["depot_count"], "recorded_count": blend["recorded_count"],
        "missing": blend["missing"], "same_currency": same_ccy, "depots": items,
    }


def replace_provider_fee(db: Session, mandate: Any, wp_id: str, data: dict | None, *, now: str):
    """Setzt (oder entfernt mit ``None``) die Gebuehr eines Beratungsdepots.
    Rueckgabe ``(wp_id, alt, neu)`` als Kurzsatz fuer das Protokoll oder
    ``None`` ohne Aenderung. Kein Commit."""
    depot = db.query(WealthPosition).filter(
        WealthPosition.id == wp_id, WealthPosition.client_id == mandate.client_id,
        WealthPosition.deleted_at.is_(None),
    ).first()
    if depot is None:
        raise SideFeeWriteError(404, "Vermögensposition nicht gefunden")
    if not is_provider_fee_depot(depot):
        raise SideFeeWriteError(422, {
            "reason_code": "PROVIDER_FEE_NOT_ADVISORY_DEPOT", "field": "wp_id",
            "message": ("Die Vermögensverwaltungsgebühr des heutigen Anbieters lässt sich nur an "
                        "einem aktiven Wertschriftendepot im Beratungsvermögen erfassen."),
        })
    canonical = None
    if data is not None:
        payload = dict(data)
        if payload.get("fee_origin") == "assumed_user_input" and not payload.get("as_of"):
            payload["as_of"] = date.today().isoformat()  # Erfassungstag
        try:
            canonical = normalize_side_fee(payload, side=SIDE_IST, today=date.today().isoformat())
        except SideFeeInvalid as exc:
            raise SideFeeWriteError(422, exc.as_detail()) from exc
    new_json = side_fee_json(canonical)
    if new_json == depot.provider_fee_json:
        return None
    old, _invalid = provider_fee_of(depot)
    depot.provider_fee_json = new_json
    depot.updated_at = now
    return depot.id, side_fee_audit_text(old, SIDE_IST), side_fee_audit_text(canonical, SIDE_IST)


def mandate_benchmark_fee(mandate: Any) -> dict | None:
    """Gespeicherte Benchmark-Gebuehr; unlesbar -> ``SideFeeInvalid`` (fail-closed)."""
    return parse_side_fee_json(getattr(mandate, "benchmark_fee_json", None), side=SIDE_BENCHMARK)


def set_benchmark_fee(mandate: Any, data: dict | None, *, now: str):
    canonical = None
    if data is not None:
        payload = dict(data)
        payload.setdefault("fee_origin", "assumed_user_input")
        if not payload.get("as_of"):
            payload["as_of"] = date.today().isoformat()
        try:
            canonical = normalize_side_fee(payload, side=SIDE_BENCHMARK, today=date.today().isoformat())
        except SideFeeInvalid as exc:
            raise SideFeeWriteError(422, exc.as_detail()) from exc
    new_json = side_fee_json(canonical)
    if new_json == getattr(mandate, "benchmark_fee_json", None):
        return None
    try:
        old = mandate_benchmark_fee(mandate)
    except SideFeeInvalid:
        old = None
    mandate.benchmark_fee_json = new_json
    mandate.updated_at = now
    return side_fee_audit_text(old, SIDE_BENCHMARK), side_fee_audit_text(canonical, SIDE_BENCHMARK)


def benchmark_fee_from_query(annual_bps, vat_status, vat_rate_bps, product_costs_bps) -> dict | None:
    """Backtest-Eingabe (exploratorisch) -> kanonische Benchmark-Gebuehr; wirft
    ``SideFeeInvalid`` (H-316 N5: 422 statt stillem Klemmen)."""
    if annual_bps is None and vat_status is None and vat_rate_bps is None and product_costs_bps is None:
        return None
    payload = {"annual_bps": 0 if annual_bps is None else annual_bps,
               "vat_status": vat_status or "no_vat", "fee_origin": "assumed_user_input"}
    if vat_rate_bps is not None:
        payload["vat_rate_bps"] = vat_rate_bps
    if product_costs_bps is not None:
        payload["product_costs_bps"] = product_costs_bps
    return normalize_side_fee(payload, side=SIDE_BENCHMARK)


__all__ = [
    "SideFeeWriteError",
    "advisory_depots",
    "benchmark_fee_from_query",
    "fee_age_note",
    "ist_fee_blend",
    "mandate_benchmark_fee",
    "provider_fees_overview",
    "replace_provider_fee",
    "set_benchmark_fee",
]
