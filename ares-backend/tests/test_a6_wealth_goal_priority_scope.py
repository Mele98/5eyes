"""A-6 (H-283): Vermoegensziele auf dem Prioritaets-Scope wie im Solver.

Befund: Der Solver bewertet jedes Vermoegensziel (``wealth_at_t``) auf dem
Scope der Ziele mit Rang <= eigenem Rang (``goals_to_liabilities``,
``goal_probability_per_path``). Die Berichtssimulation zog seit K-01 nur bei
Ausgabenzielen die Abfluesse hoeher priorisierter Ziele ab; ein Vermoegensziel
lief weiter auf dem Pfad OHNE diese Abfluesse. Demo-Fall: «Eigenmittel
Ferienhaus 2028» (600'000, Rang 1) und «Familienvermoegen 2035» (Rang 2) --
der Bericht ignorierte die 600'000 beim Urteil ueber 2035.

Fall hier: 1 Mio. Liquiditaet, 0 % Rendite/Vola, Ausgabe 600'000 2028
(Rang 1), Vermoegensziel 500'000 Ende 2035 (Rang 2). Richtig: 0 % (400'000
bleiben), vorher 100 %.
"""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from test_k01_goal_success_with_outflows import _cma  # noqa: E402

import services.portfolio_engine as pe  # noqa: E402
from services.portfolio_engine import BUCKET_FIELDS, PortfolioSummary, _run_allocation_monte_carlo  # noqa: E402

START = 1_000_000_00
HORIZON = 10  # Spalten 0..10 = Ende 2025 .. Ende 2035


def _goal(goal_id, goal_type, *, rank, amount=0, wealth=0, target_date, scope="Beratungsvermögen"):
    return SimpleNamespace(
        id=goal_id, label=goal_id, goal_type=goal_type, goal_family="Ziel", goal_scope=scope,
        rank=rank, weight_bps=5000, hardness="Primär", value_mode="nominal", probability_pct=None,
        target_amount_rappen=amount, target_wealth_rappen=wealth, target_return_bps=0,
        frequency="einmalig", start_date=None, target_date=target_date, horizon_years=None, is_ongoing=0,
        pension_pillar=None,
    )


def _house(rank=1):
    return _goal("haus", "Einmalige_Ausgabe", rank=rank, amount=600_000_00, target_date="2028-06-30")


def _family(rank=2, wealth=500_000_00, scope="Beratungsvermögen"):
    return _goal("familie", "Vermögensziel", rank=rank, wealth=wealth, target_date="2035-12-31", scope=scope)


def _run(goals, *, total_extra: int | None = None, sims: int = 20) -> dict:
    summary = PortfolioSummary(
        amounts_rappen={key: (START if key == "liquidity" else 0) for key in BUCKET_FIELDS}, total_rappen=START,
    )
    total_kwargs = {}
    if total_extra is not None:
        total = START + total_extra
        total_kwargs = {
            "total_summary": PortfolioSummary(
                amounts_rappen={key: (total if key == "liquidity" else 0) for key in BUCKET_FIELDS},
                total_rappen=total,
            ),
            "total_liabilities_rappen": 0,
        }
    original = pe._monte_carlo_simulations
    pe._monte_carlo_simulations = lambda prefs: sims
    try:
        return _run_allocation_monte_carlo(
            advisory_summary=summary, cashflow_projection_series_rappen=[0] * HORIZON,
            goal_inflation_series_bps=[0] * HORIZON,
            targets={key: (10_000 if key == "liquidity" else 0) for key in BUCKET_FIELDS},
            minimums={key: 0 for key in BUCKET_FIELDS}, maximums={key: 10_000 for key in BUCKET_FIELDS},
            cma=_cma(), goals=goals, advisory_wealth_rappen=START,
            total_wealth_rappen=START + (total_extra or 0),
            policy=None, mandate_id="m-a6", simulation_prefs={"transactionCostBps": 0, "rebalanceMode": "calendar"},
            start_year=2026, target_total_rappen=START, **total_kwargs,
        )
    finally:
        pe._monte_carlo_simulations = original


def _row(result, goal_id="familie", key="goal_summaries"):
    return next(r for r in result[key] if r["goal_id"] == goal_id)


def test_wealth_goal_after_higher_ranked_expense_is_not_met():
    result = _run([_family(), _house()])
    for key in ("goal_summaries", "current_goal_summaries"):
        row = _row(result, key=key)
        assert row["years"] == 10
        assert row["success_rate_pct"] == 0, (key, row)  # vorher 100
        assert row["funded_ratio_p50"] == pytest.approx(0.8)  # 400'000 / 500'000, vorher 2.0
        assert row["projected_value_p50_rappen"] == 400_000_00
        assert row["pessimistic_shortfall_rappen"] == 100_000_00  # vorher 0
    assert _row(result, "haus")["success_rate_pct"] == 100


def test_boundary_exactly_funded_after_the_expense():
    row = _row(_run([_family(wealth=400_000_00), _house()]))
    assert row["success_rate_pct"] == 100
    assert row["funded_ratio_p50"] == pytest.approx(1.0)
    assert row["pessimistic_shortfall_rappen"] == 0


@pytest.mark.parametrize("goals", [
    [_family(rank=1), _house(rank=2)],  # Vermoegensziel vorrangig
    [_family(rank=1)],  # kein Ausgabenziel
])
def test_wealth_goal_without_higher_ranked_expense_is_unchanged(goals):
    row = _row(_run(goals))
    assert row["success_rate_pct"] == 100
    assert row["funded_ratio_p50"] == pytest.approx(2.0)
    assert row["projected_value_p50_rappen"] == START
    assert row["pessimistic_shortfall_rappen"] == 0


def test_equal_rank_shares_the_scope():
    row = _row(_run([_family(rank=1), _house(rank=1)]))
    assert row["success_rate_pct"] == 0
    assert row["projected_value_p50_rappen"] == 400_000_00


def test_wealth_goal_without_higher_ranked_expense_is_bit_identical_with_random_returns():
    """Mit Rendite/Vola: das Vermoegensziel Rang 1 liest weiter den Hauptpfad,
    also exakt dieselben Zahlen wie ohne das nachrangige Ausgabenziel."""
    def run(goals):
        summary = PortfolioSummary(
            amounts_rappen={key: (START if key == "equities" else 0) for key in BUCKET_FIELDS}, total_rappen=START,
        )
        original = pe._monte_carlo_simulations
        pe._monte_carlo_simulations = lambda prefs: 200
        try:
            return _run_allocation_monte_carlo(
                advisory_summary=summary, cashflow_projection_series_rappen=[0] * HORIZON,
                goal_inflation_series_bps=[0] * HORIZON,
                targets={key: (10_000 if key == "equities" else 0) for key in BUCKET_FIELDS},
                minimums={key: 0 for key in BUCKET_FIELDS}, maximums={key: 10_000 for key in BUCKET_FIELDS},
                cma=_cma(500, 1500), goals=goals, advisory_wealth_rappen=START, total_wealth_rappen=START,
                policy=None, mandate_id="m-a6-bit", simulation_prefs={"transactionCostBps": 0, "rebalanceMode": "calendar"},
                start_year=2026, target_total_rappen=START,
            )
        finally:
            pe._monte_carlo_simulations = original

    alone = _row(run([_family(rank=1, wealth=1_200_000_00)]))
    with_expense = _row(run([_family(rank=1, wealth=1_200_000_00), _house(rank=2)]))
    assert 0 < alone["success_rate_pct"] < 100
    assert with_expense == alone


def test_total_wealth_goal_and_total_fan_deduct_the_expense():
    """Gesamtvermoegen 1.5 Mio. (1 Mio. beraten + 0.5 Mio. extern), Ziel
    Gesamtvermoegen 1 Mio. 2035 (Rang 2) nach 600'000 (Rang 1): 900'000 ->
    0 % (vorher 1.5 Mio. -> 100 %). Gesamt-Faecher endet bei 900'000."""
    goals = [_family(wealth=1_000_000_00, scope="Gesamtvermögen"), _house()]
    result = _run(goals, total_extra=500_000_00)
    for key in ("goal_summaries", "current_goal_summaries"):
        row = _row(result, key=key)
        assert row["success_rate_pct"] == 0, (key, row)
        assert row["projected_value_p50_rappen"] == 900_000_00
        assert row["pessimistic_shortfall_rappen"] == 100_000_00
    for side in ("current", "target"):
        p50 = result[f"total_{side}_p50_series_rappen"]
        assert p50[0] == 1_500_000_00 and p50[2] == 1_500_000_00, side
        assert p50[3] == 900_000_00 and p50[-1] == 900_000_00, side  # vorher 1.5 Mio. konstant
        assert result[f"total_{side}_p10_series_rappen"][-1] == 900_000_00
        assert result[f"total_{side}_p90_series_rappen"][-1] == 900_000_00

    swapped = _run([_family(rank=1, wealth=1_000_000_00, scope="Gesamtvermögen"), _house(rank=2)],
                   total_extra=500_000_00)
    row = _row(swapped)
    assert row["success_rate_pct"] == 100
    assert row["projected_value_p50_rappen"] == 1_500_000_00
    # Faecher = Plan-Scope (alle Ausgaben), unabhaengig von der Rangfolge.
    assert swapped["total_target_p50_series_rappen"][-1] == 900_000_00

    no_expense = _run([_family(wealth=1_000_000_00, scope="Gesamtvermögen")], total_extra=500_000_00)
    assert _row(no_expense)["success_rate_pct"] == 100
    assert no_expense["total_target_p50_series_rappen"][-1] == 1_500_000_00


@pytest.mark.parametrize("family_rank, house_rank, wealth", [
    (2, 1, 500_000_00), (2, 1, 400_000_00), (1, 2, 500_000_00), (1, 1, 500_000_00),
])
def test_report_matches_the_solver_goal_probability(family_rank, house_rank, wealth):
    """Paritaet mit ``objective.goal_probability_per_path`` auf demselben
    deterministischen Fall (0 % Rendite, ein Pfad)."""
    from services.optimizer.goal_liabilities import goals_to_liabilities
    from services.optimizer.objective import goal_probability_per_path
    from services.optimizer.priority_scope import PriorityScopeWealth, retained_replay_inputs
    from services.optimizer.scenario_engine import N_BUCKETS, simulate_wealth_paths

    goals = [_family(rank=family_rank, wealth=wealth), _house(rank=house_rank)]
    liabilities = goals_to_liabilities(goals, horizon_years=HORIZON, as_of=date(2026, 1, 15))
    family = next(liab for liab in liabilities if liab.goal_id == "familie")
    weights = np.full(N_BUCKETS, 1.0 / N_BUCKETS, dtype=np.float64)
    wealth_paths = simulate_wealth_paths(
        initial_wealth_rappen=START, weights=weights,
        return_paths=np.ones((1, HORIZON, N_BUCKETS), dtype=np.float64),
        cashflow_series_rappen=[0] * HORIZON,
        liability_path_rappen=family.joint_liability_path_rappen,
    )
    scopes = PriorityScopeWealth(joint=wealth_paths, liabilities=list(liabilities),
                                 replay=retained_replay_inputs(wealth_paths))
    solver_pct = 100 * float(goal_probability_per_path(wealth_paths, family, START, scope_wealth=scopes).mean())
    report_pct = _row(_run(goals))["success_rate_pct"]
    assert report_pct == pytest.approx(solver_pct)
    assert family.target_year_index == _row(_run(goals))["years"]
