"""Sprint U-P15 (2026-05-21): A/B-HouseMatrix-Backtest.

Zwei OptimizerPolicy-Versionen (A und B) werden auf das Risikoprofil eines
Mandates angewandt und auf identische CMA/Stress-Szenarien gerechnet.
Liefert pro Policy: Bucket-Gewichtung, Risk-Metriken (Return/Vol/Sharpe/TER)
und alle 5 historischen Stress-Replays — plus die Diff-Strukturen.

Strikt READ-ONLY: keine DB-Mutation, kein Audit-Log, kein Optimizer-Lauf.
Wir nutzen den reinen House-Matrix-Pfad (`_baseline_target_bands`) — Tilts,
Goals, Reserve-Logik etc. werden bewusst NICHT angewandt, weil sie
mandant-/situations-spezifisch sind und den Policy-Diff verwässern würden.

Wechselwirkungen:
- U-P7 OptimizerPolicy-Versionierung (Snapshot via policy_id)
- U-P13 Stress-Replays (Wiederverwendung von compute_stress_for_weights)
- Reiner Read-Pfad (analog Sprint U-P12/U-P13).
"""
from __future__ import annotations

from typing import Any, Mapping

from core.fee_agreement import SIDE_POLICY_A, SIDE_POLICY_B, TER_NOT_BOUND_REASON, policy_comparison, policy_net_return  # R-00c / H-316

from sqlalchemy.orm import Session

from models.allocation import (
    CapitalMarketAssumption,
    HouseMatrix,
    OptimizerPolicy,
    TargetAllocation,
)
from models.mandates import Mandate
from core.customer_terms import AB_SHARPE_NOT_MEASURABLE
from services.backtest_stress import StressFx, compute_stress_bundle
from services.portfolio_engine import (
    _baseline_target_bands,
    _expected_metrics,
    _house_matrix_or_default,
    _rebalance_to_total,
    _risk_score_bucket,
    mandate_reference_currency,
    mandate_vat_setting,
    require_strategy_ready_assessment,
    schedule_effective_bps,
)


BUCKET_LABELS = {
    "equities": "Aktien",
    "bonds": "Obligationen",
    "real_estate": "Immobilien",
    "alternatives": "Alternative Anlagen",
    "liquidity": "Liquidität",
}
BUCKETS = ("equities", "bonds", "real_estate", "alternatives", "liquidity")


def _policy_or_404(db: Session, policy_id: str) -> OptimizerPolicy:
    policy = (
        db.query(OptimizerPolicy)
        .filter(OptimizerPolicy.id == policy_id)
        .first()
    )
    if policy is None:
        raise ValueError(f"OptimizerPolicy {policy_id} nicht gefunden")
    return policy


def _evaluate_policy(
    db: Session,
    policy: OptimizerPolicy,
    score_bucket: int,
    cma: CapitalMarketAssumption,
    stress_fx: StressFx,
    side: str = SIDE_POLICY_A,
    vat: Any = None,
    basis_rappen: int = 0,
    basis_currency: str | None = None,
) -> dict:
    """Reiner House-Matrix-Pfad für eine einzelne Policy.

    Liefert Bucket-Gewichtung, House-Matrix-Bands, Risk-Metriken und
    Stress-Replays. Keine Side-Effects.

    AB-MODEL-001 (CERT-ALLOCATION-INTENT-001): die rohen HouseMatrix-
    `*_target_bps`-Werte aus `_baseline_target_bands()` koennen eine Policy-
    Band (z.B. ein verschaerftes `max_alternatives_bps`) selbst verletzen --
    dieselbe Klemmung, die der echte Allokations-Pfad per
    `_rebalance_to_total()` immer anwendet, bevor irgendeine Metrik/Stress
    gerechnet wird, lief hier nie. `weights_bps`/Metriken/Stress muessen auf
    der EFFEKTIVEN (in die eigenen Bounds projizierten) Allokation stehen,
    nicht auf dem rohen, ggf. bandueberschreitenden HouseMatrix-Target.
    """
    hm: HouseMatrix = _house_matrix_or_default(db, policy, score_bucket)
    raw_targets, minimums, maximums = _baseline_target_bands(hm, policy)
    targets = _rebalance_to_total(raw_targets, minimums, maximums)
    metrics = _expected_metrics(targets, cma, sub_allocations=None, products=None)
    return {
        "policy_id": str(policy.id),
        "policy_name": str(policy.policy_name),
        "version": int(policy.version),
        "is_current": bool(policy.is_current),
        "profile_name": str(hm.profile_name),
        "max_risky_fraction_bps": int(hm.max_risky_fraction_bps),
        "weights_bps": dict(targets),
        "bands": {
            bucket: {"min_bps": int(minimums[bucket]), "max_bps": int(maximums[bucket])}
            for bucket in BUCKETS
        },
        "expected_return_bps": int(metrics.get("expected_return_bps", 0) or 0),
        "expected_return_gross_bps": int(metrics.get("expected_return_gross_bps", 0) or 0),
        # H-316 §5.4: nach der EIGENEN Gebuehrenvereinbarung der Policy (MWST der Firma).
        **policy_net_return(side, getattr(policy, "fee_model_json", None), vat,
                            int(metrics.get("expected_return_bps", 0) or 0),
                            # H-324 P1-1 (b): Staffel = effektiver Satz auf dem Beratungsvermoegen
                            schedule_effective_bps=schedule_effective_bps(getattr(policy, "fee_model_json", None), basis_rappen),
                            schedule_basis_rappen=basis_rappen,
                            basis_currency=basis_currency),
        "expected_volatility_bps": int(metrics.get("expected_volatility_bps", 0) or 0),
        # R-00c: der Vergleich bindet keine Produktauswahl (products=None) --
        # keine TER, nie 0 als Ersatz.
        "expected_ter_bps": None,
        "ter_status": "not_bound",
        "ter_reason": TER_NOT_BOUND_REASON,
        # H-306: «nicht messbar» (K-25a: kein risikofreier Satz) bleibt None,
        # nie eine Sharpe-Ratio bzw. ein Satz von 0.
        "sharpe_ratio_x100": _optional_int(metrics.get("sharpe_ratio_x100")),
        "risk_free_bps": _optional_int(metrics.get("risk_free_bps")),
        # H-306 (Darstellung): Grund fuer «nicht messbar» in App/PDF.
        "sharpe_missing_reason": (
            AB_SHARPE_NOT_MEASURABLE if metrics.get("sharpe_ratio_x100") is None else None
        ),
        # H-306 Rest 1: Stresszahlen in der Referenzwaehrung des Mandats;
        # nicht umrechenbare Szenarien mit Grund, ohne Zahlen.
        **_stress_view(compute_stress_bundle(targets, stress_fx)),
    }


def _advisory_basis_rappen(db: Session, mandate: Mandate) -> int:
    """H-324 P1-1 (b): Beratungsvermoegen der aktuellen Soll-Allokation (wie
    der Backtest-Start); ohne sie 0 -> eine Staffel bleibt ohne Nettowert."""
    ta = (db.query(TargetAllocation)
          .filter(TargetAllocation.mandate_id == mandate.id, TargetAllocation.is_current == 1).first())
    return int(getattr(ta, "advisory_wealth_at_generation_rappen", 0) or 0)


def _stress_view(bundle: dict) -> dict:
    return {
        "stress_scenarios": bundle["scenarios"],
        "stress_unavailable_scenarios": bundle["unavailable_scenarios"],
        "stress_currency_note": bundle["currency_note"],
        "stress_reference_currency": bundle["reference_currency"],
    }


def _ab_stress_note(view_a: dict, view_b: dict) -> str:
    """Ein Waehrungshinweis fuer den Vergleich (der laengere nennt auch die
    nicht ausgewiesenen Szenarien beider Seiten)."""
    notes = [view_a["stress_currency_note"], view_b["stress_currency_note"]]
    return max(notes, key=len)


def _optional_int(value: Any) -> int | None:
    """H-306: fehlender Wert bleibt fehlend (frueher ``int(x or 0)`` -> 0)."""
    return None if value is None else int(value)


def _optional_delta(a: int | None, b: int | None) -> int | None:
    return None if a is None or b is None else b - a


def _buckets_diff(
    weights_a: Mapping[str, int], weights_b: Mapping[str, int]
) -> dict[str, dict[str, int]]:
    diff: dict[str, dict[str, int]] = {}
    for bucket in BUCKETS:
        a = int(weights_a.get(bucket, 0) or 0)
        b = int(weights_b.get(bucket, 0) or 0)
        diff[bucket] = {
            "label": BUCKET_LABELS[bucket],
            "a_bps": a,
            "b_bps": b,
            "delta_bps": b - a,
        }
    return diff


def _stress_diff(
    scenarios_a: list[dict], scenarios_b: list[dict]
) -> list[dict]:
    """Diff zwischen den zwei Stress-Replay-Listen. Match per scenario-id."""
    by_id_b = {s.get("id"): s for s in scenarios_b}
    result: list[dict] = []
    for sa in scenarios_a:
        sid = sa.get("id")
        sb = by_id_b.get(sid)
        if sb is None:
            # H-306 Rest 1: Szenario fuer B nicht umrechenbar -> kein Vergleich
            # (frueher 0 % fuer B); der Grund steht im Waehrungshinweis.
            continue
        a_cum = int(sa.get("cumulative_return_bps", 0) or 0)
        b_cum = int(sb.get("cumulative_return_bps", 0) or 0)
        a_dd = int(sa.get("max_drawdown_bps", 0) or 0)
        b_dd = int(sb.get("max_drawdown_bps", 0) or 0)
        result.append({
            "id": sid,
            "label": str(sa.get("label", "") or ""),
            "period": str(sa.get("period", "") or ""),
            "a_cumulative_return_bps": a_cum,
            "b_cumulative_return_bps": b_cum,
            "delta_cumulative_return_bps": b_cum - a_cum,
            "a_max_drawdown_bps": a_dd,
            "b_max_drawdown_bps": b_dd,
            "delta_max_drawdown_bps": b_dd - a_dd,
            # H-306 / D6: ohne Verlust bzw. Katalogwert keine Erholungsdauer
            # (None, Anzeige «—»), nie «0 Monate».
            "a_recovery_months": _optional_int(sa.get("recovery_months")),
            "b_recovery_months": _optional_int(sb.get("recovery_months")),
        })
    return result


def _risk_metrics_diff(a: dict, b: dict) -> dict[str, int | None]:
    return {
        "delta_expected_return_bps": int(b["expected_return_bps"]) - int(a["expected_return_bps"]),
        "delta_expected_volatility_bps": int(b["expected_volatility_bps"]) - int(a["expected_volatility_bps"]),
        "delta_expected_ter_bps": (
            None if a.get("expected_ter_bps") is None or b.get("expected_ter_bps") is None
            else int(b["expected_ter_bps"]) - int(a["expected_ter_bps"])
        ),
        "delta_sharpe_ratio_x100": _optional_delta(a["sharpe_ratio_x100"], b["sharpe_ratio_x100"]),
    }


SCENARIO_COMPARISON_RETURN_BASIS = "expected_cma_returns"
SCENARIO_COMPARISON_LABEL = (
    "Szenariovergleich (Erwartungswerte) – erwartete Renditen, keine historische Wertentwicklung"
)


def run_ab_backtest(
    db: Session,
    mandate: Mandate,
    policy_a_id: str,
    policy_b_id: str,
) -> dict:
    """A/B-HouseMatrix-Backtest für ein Mandat.

    Wendet beide Policies (A und B) auf das Risikoprofil des Mandates an,
    rechnet pro Policy:
      - Bucket-Gewichtung aus HouseMatrix-Row
      - Expected-Return / Vol / Sharpe / TER (aus aktueller CMA)
      - Stress-Replays über alle 5 historischen Szenarien
    Liefert beide Snapshots + Diff-Strukturen.

    Raises:
        ValueError: wenn Policy nicht gefunden, Assessment fehlt, oder
            keine aktive CMA hinterlegt ist.
    """
    if policy_a_id == policy_b_id:
        raise ValueError("policy_a und policy_b müssen unterschiedlich sein.")

    policy_a = _policy_or_404(db, policy_a_id)
    policy_b = _policy_or_404(db, policy_b_id)

    assessment = require_strategy_ready_assessment(db, mandate.id)
    score_bucket = _risk_score_bucket(assessment)

    # CMA-EFFECTIVE-DATE-001: dieselbe CMA wie die Engine.
    from services.jurisdiction.resolve import (
        resolve_effective_cma_or_none,
        resolve_mandate_jurisdiction,
    )
    cma = resolve_effective_cma_or_none(
        db, resolve_mandate_jurisdiction(mandate), getattr(mandate, "tenant_id", None),
    )
    if cma is None:
        raise ValueError(
            "Keine aktive Kapitalmarktannahme gefunden — der Szenariovergleich "
            "(Erwartungswerte) benötigt sie für die Risikokennzahlen."
        )

    stress_fx = StressFx(db, getattr(mandate, "base_currency", None))
    vat = mandate_vat_setting(db, mandate)  # H-316: MWST wie Kostenausweis/Prognose
    basis = _advisory_basis_rappen(db, mandate)
    ccy = mandate_reference_currency(mandate)  # H-329 N1: Staffel nur in der Referenzwaehrung
    view_a = _evaluate_policy(db, policy_a, score_bucket, cma, stress_fx, SIDE_POLICY_A, vat, basis, ccy)
    view_b = _evaluate_policy(db, policy_b, score_bucket, cma, stress_fx, SIDE_POLICY_B, vat, basis, ccy)

    warnings: list[str] = []
    if view_a["profile_name"] != view_b["profile_name"]:
        warnings.append(
            f"Unterschiedliche House-Matrix-Profile (A: {view_a['profile_name']}, "
            f"B: {view_b['profile_name']}) — Score-Bucket {score_bucket} wird "
            f"in beiden Strategiemodellen abgedeckt, aber das Profil-Konzept ist nicht "
            f"identisch."
        )

    return {
        "mandate_id": str(mandate.id),
        "score_bucket": score_bucket,
        "cma_id": str(cma.id),
        "cma_version": int(getattr(cma, "version", 0) or 0),
        "policy_a": view_a,
        "policy_b": view_b,
        "buckets_diff": _buckets_diff(view_a["weights_bps"], view_b["weights_bps"]),
        "risk_metrics_diff": _risk_metrics_diff(view_a, view_b),
        "stress_diff": _stress_diff(view_a["stress_scenarios"], view_b["stress_scenarios"]),
        "stress_currency_note": _ab_stress_note(view_a, view_b),
        **policy_comparison(view_a, view_b),
        "warnings": warnings,
        # H-294 (D8): auch Export/JSON nennen die Basis -- erwartete Renditen,
        # keine historische Wertentwicklung.
        "return_basis": SCENARIO_COMPARISON_RETURN_BASIS,
        "label": SCENARIO_COMPARISON_LABEL,
        "note": (
            "Reiner House-Matrix-Pfad — Tilts, Goals und Reserve-Logik werden "
            # H-187: Kundentext (erscheint im Advisory-Report, sobald eine Firma ihr
            # Strategiemodell aendert, z. B. die Gebuehrenvereinbarung erfasst).
            "bewusst nicht angewandt, damit der Unterschied der Strategiemodelle "
            "sichtbar bleibt. Beide Strategiemodelle werden gegen die aktuelle CMA gemessen."
        ),
    }
