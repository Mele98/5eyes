from __future__ import annotations

from collections.abc import Iterable, Mapping

from sqlalchemy.orm import Session

from models.allocation import HouseMatrix, OptimizerPolicy
from services.optimizer.constraints import BUCKET_ORDER, bucket_risky_fractions_from_building_blocks


class RiskBudgetExceeded(ValueError):
    """Raised when a generated allocation exceeds the strict risk budget."""

    def __init__(self, realized_bps: int, max_bps: int) -> None:
        self.realized_bps = int(realized_bps)
        self.max_bps = int(max_bps)
        super().__init__(
            f"Risikobudget ueberschritten: Ist={self.realized_bps} bps, "
            f"Limit={self.max_bps} bps."
        )


def score_bucket_from_assessment(assessment) -> int:
    from services.risk_assessment_semantics import (
        risk_score_bucket_from_validated_score,
        validate_risk_assessment_model_input,
    )

    return risk_score_bucket_from_validated_score(
        validate_risk_assessment_model_input(assessment)
    )


def max_risky_fraction_for_mandate(
    db: Session,
    mandate,
    assessment,
    policy: OptimizerPolicy | None = None,
) -> int:
    """Return the strict suitability cap from HouseMatrix for the assessment bucket."""
    del mandate  # reserved for future mandate-specific policy selection
    active_policy = policy
    if active_policy is None:
        active_policy = db.query(OptimizerPolicy).filter(OptimizerPolicy.is_current == 1).first()
    if active_policy is None:
        raise ValueError("Keine aktive Optimizer Policy gefunden.")
    score_bucket = score_bucket_from_assessment(assessment)
    house_matrix = db.query(HouseMatrix).filter(
        HouseMatrix.policy_id == active_policy.id,
        HouseMatrix.score_from <= score_bucket,
        HouseMatrix.score_to >= score_bucket,
        HouseMatrix.is_active == 1,
    ).first()
    if house_matrix is None:
        raise ValueError(f"HouseMatrix unvollstaendig fuer Score {score_bucket}")
    return int(house_matrix.max_risky_fraction_bps)


def compute_portfolio_risky_fraction_bps(
    allocation_bps: Mapping[str, int],
    building_blocks: Iterable,
) -> int:
    """Compute sum_b weight_b * risky_fraction_b in bps."""
    rf_by_bucket_bps = bucket_risky_fraction_bps_from_building_blocks(building_blocks)
    realized = 0.0
    for bucket in BUCKET_ORDER:
        weight_bps = int((allocation_bps or {}).get(bucket, 0) or 0)
        realized += float(weight_bps) * float(rf_by_bucket_bps.get(bucket, 0)) / 10000.0
    return max(0, min(10000, int(round(realized))))


def bucket_risky_fraction_bps_from_building_blocks(building_blocks: Iterable) -> dict[str, int]:
    rf_by_bucket = bucket_risky_fractions_from_building_blocks(list(building_blocks))
    return {
        bucket: max(0, min(10000, int(round(float(rf_by_bucket.get(bucket, 0.0)) * 10000))))
        for bucket in BUCKET_ORDER
    }


def assert_risk_budget_ok(
    realized_risky_bps: int,
    max_risky_bps: int,
    *,
    slack_bps: int = 0,
) -> None:
    if int(realized_risky_bps) > int(max_risky_bps) + int(slack_bps):
        raise RiskBudgetExceeded(int(realized_risky_bps), int(max_risky_bps))


def _hardness_key(value: str | None) -> str:
    raw = str(value or "").strip().lower()
    if raw in ("hart", "hard"):
        return "hart"
    if raw in ("primär", "primaer", "primary"):
        return "primär"
    if raw in ("opportunistisch", "opportunistic", "opp"):
        return "opportunistisch"
    return raw


def _conflict_cause_signature(row: Mapping) -> object | None:
    """Best-effort dedup signature for a `nicht_erreichbar` achievability row.

    GOAL-ACHIEVABILITY-ATTRIBUTION-001 (CERT-GOAL-FUNDING-001), Spec Sec. 5.5:
    a shared failure event must be deduplicated by typed cause fields, not by
    free display text. Since 2026-10-14 every published optimizer row carries
    a typed ``failure_event_id`` (first insolvency year of the goal's
    priority-funded funding path, or the goal's own threshold), produced by
    ``services.optimizer.goal_attribution.publish_goal_achievability``.
    Callers that attach the older descriptive keys (``due_year`` +
    ``shortfall_source``) are still honoured. Rows without any such key are, conservatively,
    treated as their OWN independent cause (today's exact behaviour) so no
    legacy caller silently gets merged into a shared-cause event it never
    declared.
    """
    # GOAL-FAILURE-EVENT-MODE-COLLAPSE-001 (Engine v10): only a cause that
    # carries the goal's ENTIRE failure mass may be shared. A row whose
    # dominant event covers 60 % and other causes 40 % is its own cause --
    # the 40 % do not disappear behind the mode.
    from services.optimizer.goal_attribution import full_mass_failure_event

    if row.get("failure_event_id") or row.get("failure_event_distribution"):
        event_id = full_mass_failure_event(row)
        return ("failure_event_id", event_id) if event_id else None
    due_year = row.get("due_year")
    shortfall_source = row.get("shortfall_source")
    if due_year is not None and shortfall_source:
        return ("due_year", due_year, "shortfall_source", shortfall_source)
    return None


def classify_limiting_factor(
    allocation_bps: Mapping[str, int],
    risky_fraction: int,
    max_risky_fraction: int,
    min_liquidity_bps: int,
    bands: Mapping[str, tuple[int, int]],
    achievability: list[dict],
    optimization_status: str | None,
) -> str:
    del bands  # reserved for Stage-4 message classification refinements
    if optimization_status == "fallback_house_matrix":
        return "solver_konvergenz"
    nicht_erreicht = [
        row for row in (achievability or [])
        # GOAL-ACHIEVABILITY-ATTRIBUTION-001: die eine Plan-Solvenz-Zeile ist
        # kein Ziel und darf nie als zusaetzlicher Zielkonflikt zaehlen.
        if str(row.get("evaluation_scope") or "") != "joint_plan"
        and row.get("status") == "nicht_erreichbar"
        and _hardness_key(row.get("hardness")) in ("hart", "primär")
    ]
    if len(nicht_erreicht) >= 2:
        # GOAL-ACHIEVABILITY-ATTRIBUTION-001: do not double-count a single
        # shared failure event as an independent multi-goal conflict. Rows
        # without a recognizable cause signature are each counted as their
        # own independent cause (unchanged legacy behaviour: len(...) >= 2 of
        # UNKNOWN causes still means "at least 2 distinct problems").
        distinct_causes: list[object] = []
        for index, row in enumerate(nicht_erreicht):
            signature = _conflict_cause_signature(row)
            cause_key = signature if signature is not None else ("__unattributed__", index)
            if cause_key not in distinct_causes:
                distinct_causes.append(cause_key)
        if len(distinct_causes) >= 2:
            return "zielkonflikt"
        return "gemeinsamer_engpass"
    if nicht_erreicht and int(risky_fraction) >= int(max_risky_fraction) - 50:
        return "risikoprofil"
    if int((allocation_bps or {}).get("liquidity", 0) or 0) <= int(min_liquidity_bps) + 1:
        return "liquiditaetsreserve"
    return "bandbreite"


def displayed_limiting_factor(*, allocation_bps: Mapping[str, int], risky_fraction: int, max_risky_fraction: int,
                              min_liquidity_bps: int, achievability: list[dict], optimization_status: str | None) -> str:
    """mcq3 (B3): limitierender Faktor der Strategie aus den ANGEZEIGTEN Zielzeilen
    (``goal_success_status.reevaluate_achievability``: derselbe Status wie Tabelle,
    Texte und Revisionsvorschlag), nicht aus den Optimierer-Zeilen davor. Ohne
    Zielzeilen und bei ausgeschoepftem Risikobudget: «risikoprofil» (wie bisher)."""
    if not achievability and int(risky_fraction) >= int(max_risky_fraction) - 50:
        return "risikoprofil"
    return classify_limiting_factor(
        allocation_bps=allocation_bps, risky_fraction=risky_fraction, max_risky_fraction=max_risky_fraction,
        min_liquidity_bps=min_liquidity_bps, bands={}, achievability=achievability,
        optimization_status=optimization_status)
