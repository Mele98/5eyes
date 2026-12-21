"""H-292 BT-16 / Entscheid D10: Eingangs-Fingerabdruck des Strategie-Backtests.

Ein ausgehaendigter Backtest muss nachstellbar sein. Das Ergebnis traegt
deshalb einen SHA-256 ueber die kanonische Form seiner Eingaben:

* Parameter (angefragt und verwendet: Zeitraum, Aufloesung, Kosten,
  Benchmark-Eingaben, Produktionsmodus),
* Gewichte (Soll, Benchmark, Sub-Asset-Benchmark), Startkapital, risikofreier
  Satz,
* die Datenzeilen des verwendeten Zeitraums MIT ihrer Version (Quelle und
  ``updated_at``; Waehrung/Renditebasis, sobald die Spalten bestehen):
  Jahresrenditen (Top-Level und gewaehlte Sub-Assets), im Tagesmodus die
  Kurszeilen, und die FX-Kurse des Zeitraums.

Eine still ueberschriebene Datenzeile aendert damit den Fingerabdruck; ein
archiviertes Backtest-PDF (``routers/pdf_reports.get_backtest_pdf``) bindet
ihn ueber seinen Inhalts-Hash.

Das Schema des Payloads (``BACKTEST_INPUT_EVIDENCE_KIND``) ist ein Vertrag:
ein neues Format bekommt eine neue Kennung, ein bestehendes wird nie
umdefiniert.
"""
from __future__ import annotations

from typing import Any, Mapping

from sqlalchemy import or_
from sqlalchemy.orm import Session

from core.evidence import SCHEME_V1_STR_DEFAULT, evidence_hash
from models.snapshots import (
    AssetClassAnnualReturn,
    AssetClassFxHistory,
    AssetClassPriceHistory,
)

BACKTEST_INPUT_EVIDENCE_KIND = "ares.backtest.input.v1"
BACKTEST_INPUT_EVIDENCE_HASH_SCHEME = SCHEME_V1_STR_DEFAULT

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
    return {
        "input_evidence_hash": evidence_hash(payload, scheme=BACKTEST_INPUT_EVIDENCE_HASH_SCHEME),
        "input_evidence": {
            "kind": BACKTEST_INPUT_EVIDENCE_KIND,
            "hash_scheme": BACKTEST_INPUT_EVIDENCE_HASH_SCHEME,
            "annual_return_rows": len(annual),
            "daily_price_rows": len(prices),
            "fx_rate_rows": len(fx),
        },
    }
