"""VARIANT-NEVER-WORSE-THAN-DEFAULT-001 (H-310, CIO-Entscheid 2026-12-24).

Vertrag: eine Risikovariante (``min_volatility``, ``max_drawdown``) macht ihr
EIGENES Mass nie schlechter als der Default (``goal_shortfall``) auf
demselben Mandat, denselben Szenarien und demselben Seed -- per Konstruktion,
nicht per Toleranz.

Befund (Shard 7 auf PR #1163, BFS-Tafel 2025): auf dem Fundament-Mandat lag
``max_drawdown`` nach der Streckensuche unter der Stufe-1-Schranke (11
Punkte w1* -> w2) 11.1 bps mittleren Drawdown UEBER dem Default (Toleranz
10 bps). Die Streckensuche ist ein Gitter; ihr Aufloesungsfehler kann
das eigene Mass der Variante gegen den Default verschlechtern.

Fix: ``run_solver`` rechnet in den Risikovarianten zuerst den Default-Punkt
auf demselben Context; die Variante wird nur uebernommen, wenn sie ihr Mass
STRIKT verbessert, sonst gilt der Default-Punkt
(``variant_fallback_to_default``, Grund im Erklaertext). Eigenes Mass:
``max_drawdown`` = verfeinerter mittlerer Drawdown auf dem finalen Holdout
(dasselbe Mass wie der Signifikanztest), ``min_volatility`` = analytische
Portfolio-Volatilitaet ``sqrt(w' Sigma w)``.

Oracle hier unabhaengig vom Solver-Helfer: Drawdown direkt ueber
``validated_drawdown_evaluation`` auf dem Holdout des DEFAULT-Laufs,
Volatilitaet direkt aus der Szenario-Kovarianz. Exakt, ohne Toleranz.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
TESTS_ROOT = Path(__file__).resolve().parent
for _p in (BACKEND_ROOT, TESTS_ROOT):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import services.optimizer.solver as solver_module  # noqa: E402
from services.optimizer.drawdown_certification import (  # noqa: E402
    validated_drawdown_evaluation,
)
from services.optimizer.objective_contract import ObjectiveContractV1  # noqa: E402
from services.optimizer.resampling import SINGLE_CUBE, ResamplingConfig  # noqa: E402
from services.optimizer.scenario_engine import BUCKET_ORDER  # noqa: E402
from test_engine_reference_mandates import _make_goal  # noqa: E402
from test_maximize_goal_and_hardness import _inputs, _wealth_goal  # noqa: E402
from test_saa_resampled_stability import foundation  # noqa: E402,F401

VARIANTS = ("min_volatility", "max_drawdown")


def _w(result) -> np.ndarray:
    return np.array([result.weights_bps[b] for b in BUCKET_ORDER], dtype=float) / 10000.0


def _oracle_measure(default_result, mode: str, result) -> float:
    w = _w(result)
    if mode == "max_drawdown":
        validation_context, seed, _hash = solver_module._build_validation_context(
            default_result.context,
        )
        return validated_drawdown_evaluation(
            validation_context, w, validation_seed=seed,
        )["refined_mean_drawdown"]
    cov = np.asarray(default_result.context.scenario_cov_bps2, dtype=float) / 1e8
    return float(np.sqrt(w @ cov @ w))


def _runs(kwargs: dict, goal_weighting: str) -> dict:
    return {
        mode: solver_module.run_solver(**{
            **kwargs,
            "objective_contract": ObjectiveContractV1(
                objective_mode=mode, goal_weighting_mode=goal_weighting,
            ),
        })
        for mode in ("goal_shortfall", *VARIANTS)
    }


def _assert_never_worse(runs: dict, *, resampled: bool) -> dict:
    default = runs["goal_shortfall"]
    outcome = {}
    for mode in VARIANTS:
        variant = runs[mode]
        v = _oracle_measure(default, mode, variant)
        d = _oracle_measure(default, mode, default)
        assert v <= d, f"{mode}: eigenes Mass {v!r} schlechter als Default {d!r}"
        fell_back = any(
            line.startswith("Die gewählte Variante ‹")
            for line in variant.reasoning
        )
        if resampled:
            audit = variant.resampling["variant_default_guard"]
            assert audit["objective_mode"] == mode
            assert audit["variant_fallback_to_default"] is fell_back
        if fell_back:
            # Rueckfall: exakt der Default-Punkt, exakt dasselbe Mass.
            assert variant.weights_bps == default.weights_bps
            assert v == d
        else:
            assert v < d
        # Der Rueckfall bleibt ein Lauf der Variante (Vertrag, Screen).
        assert variant.context.objective_contract.objective_mode == mode
        outcome[mode] = fell_back
    if resampled:
        assert "variant_default_guard" not in default.resampling
    return outcome


def test_foundation_variants_never_worse_than_default(foundation):
    """Fundament-Mandat, Produktions-Resampling: der Shard-7-Fall.

    Rot ohne Fix: ``max_drawdown`` 0.34324 gegen Default 0.34213."""
    goal_weighting = foundation["result"].context.objective_contract.goal_weighting_mode
    runs = _runs(foundation["kwargs"], goal_weighting)
    outcome = _assert_never_worse(runs, resampled=True)
    # Auf diesem Mandat findet max_drawdown keine Verbesserung.
    assert outcome["max_drawdown"] is True
    # H-318c P1-5: Kundensatz statt Fachsprache.
    assert (
        "Die gewählte Variante ‹möglichst geringer Wertrückgang› hat das Risiko "
        "gegenüber der Standard-Strategie nicht verringert; deshalb wird die "
        "Standard-Strategie empfohlen." in runs["max_drawdown"].reasoning
    )


def _near_hard_goal():
    return _make_goal(
        goal_id="vz", label="VZ", hardness="Hart", goal_type="Vermoegensziel",
        target_rappen=480_000_00, target_date_offset_days=365 * 2,
    )


SYNTHETIC_CASES = {
    "hart_wachstum_25j": ([_wealth_goal(1_200_000_00, "Hart")], 25),
    "primaer_wachstum_25j": ([_wealth_goal(1_200_000_00, "Primär")], 25),
    "wunsch_wachstum_25j": ([_wealth_goal(1_200_000_00, "Opportunistisch")], 25),
    "hart_kurz_2j": ([_near_hard_goal()], 3),
}


@pytest.mark.parametrize("resampling", ["resampled", "single_cube"])
@pytest.mark.parametrize("case", sorted(SYNTHETIC_CASES))
def test_variants_never_worse_than_default_property(case, resampling):
    """Property ueber mehrere Mandate und beide Solver-Pfade."""
    goals, horizon = SYNTHETIC_CASES[case]
    config = (
        ResamplingConfig(n_bags=4, bag_n_paths=300)
        if resampling == "resampled" else SINGLE_CUBE
    )
    kwargs = {**_inputs(goals, horizon), "seed": 11, "resampling": config}
    _assert_never_worse(_runs(kwargs, "equal"), resampled=resampling == "resampled")


def test_tie_and_non_finite_measure_fall_back_to_default(monkeypatch):
    """Nicht besser heisst Rueckfall: Gleichstand und nicht endliches Mass."""
    context = solver_module.build_optimizer_context(
        seed=11,
        objective_contract=ObjectiveContractV1(
            objective_mode="max_drawdown", goal_weighting_mode="equal",
        ),
        **_inputs([_near_hard_goal()], 3),
    )
    guard = {"default_weights_bps": {b: 0 for b in BUCKET_ORDER}}
    w = np.full(len(BUCKET_ORDER), 1.0 / len(BUCKET_ORDER))
    for values in ((0.3, 0.3), (float("nan"), 0.3), (0.31, 0.3)):
        it = iter(values)
        monkeypatch.setattr(solver_module, "variant_own_measure", lambda *a, it=it: next(it))
        reasoning: list[str] = []
        payload: dict = {}
        assert solver_module._variant_default_guard(context, guard, w, reasoning, payload)
        assert payload["variant_default_guard"]["variant_fallback_to_default"] is True
        assert reasoning == [
            "Die gewählte Variante ‹möglichst geringer Wertrückgang› hat das Risiko "
            "gegenüber der Standard-Strategie nicht verringert; deshalb wird die "
            "Standard-Strategie empfohlen."
        ]
    it = iter((0.29, 0.3))
    monkeypatch.setattr(solver_module, "variant_own_measure", lambda *a: next(it))
    reasoning = []
    assert not solver_module._variant_default_guard(context, guard, w, reasoning, {})
    assert reasoning == []
