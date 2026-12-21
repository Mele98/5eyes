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

from dataclasses import asdict, dataclass, field, replace
from typing import Any, Mapping

from core.presentation_rounding import format_bps_as_pct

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
APPROVAL_NOT_APPROVED = "not_approved"
HOUSE_MATRIX_LABEL_PREFIX = "Referenz der Hausmatrix"
FREE_CHOICE_LABEL_PREFIX = "frei gewählter Vergleich – nicht freigegeben"
# Passungswarnung, wenn der Aktienanteil des Benchmarks um mehr als
# 20 Prozentpunkte von der Strategie abweicht.
SUITABILITY_EQUITY_GAP_BPS = 2000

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
    # H-292 BT-09: Freigabe-Status, Herkunft (Hausmatrix-Referenz) und Passung.
    approval: str | None = None
    reference: dict | None = None
    equity_share_bps: int | None = None
    strategy_equity_share_bps: int | None = None
    suitability_warning: str | None = None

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


def benchmark_context_with_governance(
    result: Mapping[str, Any], *, reference: Mapping[str, Any] | None = None,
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
    if reference is not None and base.kind == BENCHMARK_KIND_FREE_MIX:
        profile = str(reference.get("profile_name") or "").strip()
        label = f"{HOUSE_MATRIX_LABEL_PREFIX}{f' ({profile})' if profile else ''}: {summary}"
        return replace(base, kind=BENCHMARK_KIND_HOUSE_MATRIX_REFERENCE, label=label,
                       approval=APPROVAL_HOUSE_MATRIX, reference=dict(reference))
    equity = _equity_share_bps(base)
    strategy = _strategy_equity_share_bps(result)
    return replace(
        base,
        label=f"{FREE_CHOICE_LABEL_PREFIX[0].upper()}{FREE_CHOICE_LABEL_PREFIX[1:]}: {summary}",
        approval=APPROVAL_NOT_APPROVED,
        equity_share_bps=equity,
        strategy_equity_share_bps=strategy,
        suitability_warning=_suitability_warning(equity, strategy),
    )


def resolve_house_matrix_reference(db, mandate) -> tuple[dict | None, dict | None, str | None]:
    """Referenzzeile der Hausmatrix (Policy der aktuellen Soll-Allokation,
    aktuelles Risikoprofil): ``(Gewichte, Herkunft, Hinweis)``. Fehlt sie,
    ``(None, None, Hinweis)`` -- kein stiller Ersatz-Benchmark."""
    from core.evidence import SCHEME_V1, evidence_hash
    from models.allocation import OptimizerPolicy
    from services.benchmark_evidence import benchmark_identity
    from services.house_matrix_benchmark import _current_target_allocation, resolve_depotcheck_benchmark

    ta = _current_target_allocation(db, mandate)
    resolution = resolve_depotcheck_benchmark(db, mandate, target_allocation=ta,
                                              use_current_target_allocation=False)
    if not resolution.available or not resolution.weights_bps:
        return None, None, resolution.note
    policy_id = str(getattr(ta, "policy_id", "") or "") or None
    policy = db.get(OptimizerPolicy, policy_id) if policy_id else None
    version = getattr(policy, "version", None)
    row_hash = evidence_hash(
        {"score_bucket": resolution.score_bucket, "profile_name": resolution.profile_name,
         "weights_bps": dict(resolution.weights_bps)}, scheme=SCHEME_V1,
    )
    reference = {
        "source": "house_matrix",
        "policy_id": policy_id,
        "policy_version": version,
        "score_bucket": resolution.score_bucket,
        "profile_name": resolution.profile_name,
        "identity": benchmark_identity(policy_id, version, row_hash),
    }
    return dict(resolution.weights_bps), reference, None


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
