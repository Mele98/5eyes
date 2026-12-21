"""H-292 BT-04: ein typisierter Benchmark-Kontext fuer App, JSON und PDF.

Vorher kannte die PDF-Route den in der App gewaehlten Sub-Asset-Benchmark
nicht (``benchmark_sub_assets`` wurde still verworfen, das PDF zeigte keinen
Benchmark) und das PDF-Datenmodell kannte weder die Aufloesung noch die
Herkunft des Benchmarks. Jetzt leitet EINE Funktion aus dem Backtest-Ergebnis
den Kontext ab:

* welcher Benchmark gilt (keiner, freier Mix der Anlageklassen, freier Mix
  von Sub-Anlageklassen),
* seine Gewichte und seine neutrale Bezeichnung (keine Indexnamen Dritter,
  Entscheid D7),
* Zeitraum, Aufloesung und Kosten, mit denen er gerechnet wurde.

Die JSON-Antwort traegt ihn als ``benchmark_context``, das PDF uebernimmt
ihn 1:1 (``BacktestData.benchmark_context``), die App zeigt sein Label.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Mapping

from core.presentation_rounding import format_bps_as_pct

BENCHMARK_KIND_NONE = "none"
BENCHMARK_KIND_FREE_MIX = "free_mix"
BENCHMARK_KIND_FREE_SUB_ASSET_MIX = "free_sub_asset_mix"
BENCHMARK_KINDS = (BENCHMARK_KIND_NONE, BENCHMARK_KIND_FREE_MIX, BENCHMARK_KIND_FREE_SUB_ASSET_MIX)

RESOLUTION_LABELS_DE = {"annual": "jährlich", "daily": "täglich"}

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
