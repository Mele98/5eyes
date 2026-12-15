"""A-11 (H-284): der Solver zaehlt bei Vermoegenszielen das Reservekonto des
eigenen Scopes mit -- wie die Berichtssimulation.

Befund: Der Solver investiert ``A - E`` und bewertete ein Vermoegensziel
(``wealth_at_t``) auf diesem Pfad allein. Der Bericht fuehrt die noch nicht
freigegebene externe Reserve als Vermoegen des Kunden
(``RESERVE_ACCOUNTING_BASIS`` = ``economic_total_incl_external_reserve_v1``)
und liest ein Vermoegensziel auf Scope-Pfad + Reservekonto des Scopes
(``scope_reserve_balance``, A-10). Der Solver unterschaetzte die Erreichung um
das Reservekonto.

Fix: ``PriorityScopeWealth.for_goal`` liefert fuer ``wealth_at_t`` den
Scope-Pfad plus ``ScopeReplayInputs.scope_reserve_balance``. Reservekonto des
Scopes in Spalte ``c``::

    Kontostand[c] - Summe der ab Jahr c noch ausstehenden Freigaben der Ziele
                    ausserhalb des Scopes (Rang > eigener Rang)

Ausgabenziele (``cashflow_in_year``/``outflow_stream``), Rendite- und
Maximierungsziele lesen unveraendert den Scope-Pfad ohne Reservekonto.

Nachrechnungen von Hand (0 % Rendite, 1 Mio. Liquiditaet, davon 200'000
externe Reserve; SOLL/Solver investieren 800'000; Vermoegensziel Ende 2028 =
Spalte 3):

(1) 200'000 dauerhafter Mindestbestand. Vermoegen 2028 = 800'000 + 200'000 =
    1'000'000. Ziel 1'000'000 erreicht (100 %), Ziel 1'000'000.01 nicht (0 %).
    Vor A-11 sah der Solver 800'000.

(2) Mindestbestand 80'000 + Tranche 120'000 des nachrangigen Ziels «b»
    (Rang 2, Freigabe 2031). Dem Rang-1-Scope steht die Tranche nie zu:
    800'000 + 200'000 - 120'000 = 880'000. Ziel 880'000 erreicht, 880'000.01
    nicht. Der Plan-Scope (Rang 2) saehe 2028 volle 1'000'000.

(3) Tranche 200'000 des vorrangigen Ziels «haus» (Rang 1, 300'000 im Jahr
    2027, Freigabe 2027), Vermoegensziel Rang 2. Ende 2026 (Spalte 1):
    800'000 + 200'000 = 1'000'000. Ende 2028 (Spalte 3): 800'000 + 200'000 -
    300'000 = 700'000, Reservekonto 0 -- jeder Franken genau einmal.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from test_a6_wealth_goal_priority_scope import _goal  # noqa: E402
from test_a7_scope_reserve_releases import HORIZON, RESERVE, START, _haus, _ledger, _row, _run  # noqa: E402
from test_a10_scope_reserve_balance_parity import _b_late, _floor_ledger, _solver, _wealth_2028  # noqa: E402

from services.optimizer.priority_scope import PriorityScopeWealth, ScopeReplayInputs  # noqa: E402
from services.optimizer.scenario_engine import N_BUCKETS  # noqa: E402
from services.reserve_funding_ledger import (  # noqa: E402
    ReserveFundedSolverInputs,
    ReserveFundingLedgerV1,
    ReserveRelease,
)

COLUMN_2028 = 3


def _mixed_ledger(floor=80_000_00, tranche=120_000_00, year_index=5):
    """Mindestbestand + Tranche des nachrangigen Ziels «b» (Freigabe 2031)."""
    series = [0] * HORIZON
    series[year_index] = tranche
    return ReserveFundingLedgerV1(
        horizon_years=HORIZON, reserve_needed_rappen=floor + tranche, total_external_rappen=floor + tranche,
        total_internal_rappen=0, tranches=(),
        releases=(ReserveRelease(year_index=year_index, tranche_id="goal:b", destination_kind="goal",
                                 destination_id="b", amount_rappen=tranche),),
        release_series_rappen=tuple(series), unspent_floor_rappen=floor, unreleased_need_rappen=0,
    )


# ---------------------------------------------------------------------------
# Nachrechnung (1): dauerhafter Mindestbestand
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("target, reached", [(1_000_000_00, 100), (1_000_000_01, 0), (800_000_01, 100)])
def test_hand_calculation_permanent_floor(target, reached):
    goals = [_wealth_2028(wealth=target)]
    ledger = _floor_ledger()
    solver_pct, path, liability = _solver(goals, "familie", releases={}, ledger=ledger)
    assert liability.target_year_index == COLUMN_2028
    assert int(path[COLUMN_2028]) == 800_000_00 + 200_000_00
    assert solver_pct == reached
    row = _row(_run(goals, ledger=ledger), "familie")
    assert row["success_rate_pct"] == solver_pct
    assert row["projected_value_p50_rappen"] == int(path[COLUMN_2028])


def test_before_a11_the_solver_measured_the_path_without_the_reserve_account():
    """Ohne Reservekonto im Replay-Kontext (Stand vor A-11): 800'000."""
    solver_pct, path, _liability = _solver([_wealth_2028()], "familie", releases={})
    assert int(path[COLUMN_2028]) == 800_000_00 and solver_pct == 0.0


# ---------------------------------------------------------------------------
# Nachrechnung (2): Tranche eines Ziels ausserhalb des Scopes zaehlt nie
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("target, reached", [(880_000_00, 100), (880_000_01, 0)])
def test_hand_calculation_floor_plus_tranche_of_a_lower_ranked_goal(target, reached):
    goals = [_wealth_2028(wealth=target), _b_late()]
    ledger = _mixed_ledger()
    assert ledger.balance_series(HORIZON) == (200_000_00,) * 6 + (80_000_00,) * 5
    solver_pct, path, _liability = _solver(
        goals, "familie", releases={"b": list(ledger.release_series_rappen)}, ledger=ledger,
    )
    assert int(path[COLUMN_2028]) == 800_000_00 + 200_000_00 - 120_000_00
    assert solver_pct == reached
    row = _row(_run(goals, ledger=ledger), "familie")
    assert row["success_rate_pct"] == solver_pct
    assert row["projected_value_p50_rappen"] == 880_000_00


def test_plan_scope_wealth_goal_keeps_the_tranche_until_its_release():
    """Rang 3 (nach «b»): der Scope enthaelt «b» und seine Tranche. Ende 2028
    800'000 + 200'000 = 1 Mio.; Ende 2032 800'000 + 120'000 - 300'000 +
    80'000 Mindestbestand = 700'000."""
    ledger = _mixed_ledger()
    releases = {"b": list(ledger.release_series_rappen)}
    goals = [_wealth_2028(rank=3, wealth=1_000_000_00), _b_late()]
    solver_pct, path, _liability = _solver(goals, "familie", releases=releases, ledger=ledger)
    assert int(path[COLUMN_2028]) == START and solver_pct == 100.0
    assert int(path[7]) == 800_000_00 + 120_000_00 - 300_000_00 + 80_000_00
    row = _row(_run(goals, ledger=ledger), "familie")
    assert row["success_rate_pct"] == solver_pct and row["projected_value_p50_rappen"] == START


# ---------------------------------------------------------------------------
# Nachrechnung (3): freigegebene Tranche wird nicht doppelt gezaehlt
# ---------------------------------------------------------------------------


def test_hand_calculation_released_tranche_counts_exactly_once():
    haus = _goal("haus", "Einmalige_Ausgabe", rank=1, amount=300_000_00, target_date="2027-06-30")
    ledger = _ledger(destination="haus", year_index=1)
    releases = {"haus": list(ledger.release_series_rappen)}
    assert ledger.balance_series(HORIZON) == (RESERVE, RESERVE) + (0,) * 9

    early = _goal("familie", "Vermögensziel", rank=2, wealth=1_000_000_00, target_date="2026-12-31")
    solver_pct, path, liability = _solver([haus, early], "familie", releases=releases, ledger=ledger)
    assert liability.target_year_index == 1
    assert int(path[1]) == 800_000_00 + 200_000_00 and solver_pct == 100.0
    assert _row(_run([haus, early], ledger=ledger), "familie")["success_rate_pct"] == 100

    for target, reached in ((700_000_00, 100), (700_000_01, 0)):
        late = _wealth_2028(rank=2, wealth=target)
        solver_pct, path, _liability = _solver([haus, late], "familie", releases=releases, ledger=ledger)
        assert int(path[COLUMN_2028]) == 800_000_00 + 200_000_00 - 300_000_00
        assert solver_pct == reached
        row = _row(_run([haus, late], ledger=ledger), "familie")
        assert row["success_rate_pct"] == solver_pct and row["projected_value_p50_rappen"] == 700_000_00


# ---------------------------------------------------------------------------
# Abgrenzung: alles ausser Vermoegenszielen bleibt
# ---------------------------------------------------------------------------


def test_expense_goal_still_reads_the_path_without_the_reserve_account():
    """«haus» 900'000 aus 800'000 + Mindestbestand: weiterhin 0 % (A-10 a);
    der Pfad ist das unveraenderte Objekt des gemeinsamen Laufs."""
    ledger = _floor_ledger()
    solver_pct, path, _liability = _solver([_haus()], "haus", releases={}, ledger=ledger)
    assert solver_pct == 0.0 and int(path[COLUMN_2028]) == -100_000_00


def _scopes(liabilities, *, balance=(), death=None, n_paths=2):
    joint = np.full((n_paths, 4), 800.0)
    replay = ScopeReplayInputs(
        initial_wealth_rappen=800, weights=np.full(N_BUCKETS, 1.0 / N_BUCKETS),
        return_paths=np.ones((n_paths, 3, N_BUCKETS)), cashflow_series_rappen=(0, 0, 0),
        joint_liability_path_rappen=(0, 0, 0), death_year_index_per_path=death,
        reserve_balance_series_rappen=tuple(balance),
    )
    return joint, PriorityScopeWealth(joint=joint, liabilities=liabilities, replay=replay)


def _liability(kind):
    from types import SimpleNamespace

    return SimpleNamespace(
        goal_id=kind, rank=1, target_kind=kind, target_amount_rappen=900, target_year_index=3,
        liability_path_rappen=(0, 0, 0), priority_scope_liability_path_rappen=(0, 0, 0),
        joint_liability_path_rappen=(0, 0, 0),
    )


@pytest.mark.parametrize("kind", ["cashflow_in_year", "outflow_stream", "return_rate", "maximize"])
def test_other_goal_kinds_get_the_identical_path_object(kind):
    goal = _liability(kind)
    joint, scopes = _scopes([goal], balance=(200, 200, 200, 200))
    assert scopes.for_goal(goal) is joint


def test_without_a_reserve_account_a_wealth_goal_gets_the_identical_path_object():
    goal = _liability("wealth_at_t")
    for balance in ((), (0, 0, 0, 0)):
        joint, scopes = _scopes([goal], balance=balance)
        assert scopes.for_goal(goal) is joint


def test_wealth_goal_path_is_cached_read_only_and_survives_subset():
    goal = _liability("wealth_at_t")
    joint, scopes = _scopes([goal], balance=(200, 200, 150, 100), n_paths=3)
    path = scopes.for_goal(goal)
    assert path.tolist() == [[1000.0, 1000.0, 950.0, 900.0]] * 3
    assert scopes.for_goal(goal) is path and not path.flags.writeable
    assert joint.tolist() == [[800.0] * 4] * 3  # gemeinsamer Pfad unveraendert
    subset = scopes.subset(np.array([0, 2]))
    assert subset.for_goal(goal).tolist() == [[1000.0, 1000.0, 950.0, 900.0]] * 2


def test_reserve_account_freezes_at_death_like_the_masked_release():
    """Todesmaske: nach dem Tod fliesst keine Freigabe mehr in den Pfad
    (``cashflow * alive``); das Reservekonto bleibt je Pfad auf dem Stand des
    Todesjahrs -- sonst verschwaende die Freigabe aus beiden Groessen."""
    goal = _liability("wealth_at_t")
    _joint, scopes = _scopes([goal], balance=(200, 200, 0, 0), death=np.array([1, 3]), n_paths=2)
    balance = scopes.replay.scope_reserve_balance((), 4)
    assert balance.tolist() == [[200.0, 200.0, 200.0, 200.0], [200.0, 200.0, 0.0, 0.0]]
    assert scopes.for_goal(goal)[:, 3].tolist() == [1000.0, 800.0]


# ---------------------------------------------------------------------------
# Publikation: Plan-Solvenz und Ursache
# ---------------------------------------------------------------------------


def _published(goals, ledger):
    """``publish_goal_achievability`` auf dem Solver-Kontext des Falls
    (ein Pfad, 0 % Rendite, Start ``A - E``, Freigaben im Cashflow)."""
    from datetime import date

    from services.optimizer.goal_attribution import publish_goal_achievability
    from services.optimizer.goal_liabilities import goals_to_liabilities
    from services.optimizer.priority_scope import goal_release_series_from_ledger
    from services.optimizer.scenario_engine import simulate_wealth_paths

    liabilities = goals_to_liabilities(goals, horizon_years=HORIZON, as_of=date(2026, 1, 15),
                                       external_wealth_rappen=0)
    weights = np.full(N_BUCKETS, 1.0 / N_BUCKETS, dtype=np.float64)
    return_paths = np.ones((1, HORIZON, N_BUCKETS), dtype=np.float64)
    cashflow = ledger.effective_cashflow_series([0] * HORIZON)
    initial = START - int(ledger.total_external_rappen)
    joint = tuple(liabilities[0].joint_liability_path_rappen)
    wealth = simulate_wealth_paths(
        initial_wealth_rappen=initial, weights=weights, return_paths=return_paths,
        cashflow_series_rappen=cashflow, liability_path_rappen=list(joint),
    )
    scopes = PriorityScopeWealth(joint=wealth, liabilities=list(liabilities), replay=ScopeReplayInputs(
        initial_wealth_rappen=initial, weights=weights, return_paths=return_paths,
        cashflow_series_rappen=tuple(cashflow), joint_liability_path_rappen=joint,
        goal_reserve_release_series_rappen=goal_release_series_from_ledger(ledger, HORIZON),
        reserve_balance_series_rappen=ledger.balance_series(HORIZON),
    ))
    rows = publish_goal_achievability(wealth, liabilities, initial, scope_wealth=scopes)
    return {str(row["goal_id"] or "plan"): row for row in rows}


def test_plan_solvency_row_counts_the_reserve_account_for_wealth_goals():
    """Mindestbestand 200'000, Vermoegensziel 900'000: Zielzeile UND
    Plan-Solvenz 100 % (1 Mio.). Ohne A-11 beide 0 % (800'000)."""
    rows = _published([_wealth_2028()], _floor_ledger())
    assert rows["familie"]["probability"] == 1.0
    assert rows["plan"]["probability"] == 1.0
    # Im Plan-Scope zaehlt auch die Tranche des nachrangigen Ziels (bis zur
    # Freigabe): Zielzeile 880'000 < 900'000, Plan 1 Mio. >= 900'000 und «b»
    # bezahlt (800'000 + 120'000 - 300'000 >= 0).
    rows = _published([_wealth_2028(), _b_late()], _mixed_ledger())
    assert rows["familie"]["probability"] == 0.0
    assert rows["b"]["probability"] == 1.0
    assert rows["plan"]["probability"] == 1.0


def test_insolvency_cause_reads_the_invested_path_not_the_reserve_account():
    """«haus» 900'000 (Rang 1, 2028) aus 800'000: investierter Pfad -100'000.
    Vermoegensziel 300'000 (Rang 2, Ende 2028): -100'000 + 200'000
    Mindestbestand = 100'000 -> verfehlt. Ursache bleibt der
    Liquiditaetsengpass im Jahr 3 (Reservekonto deckt ihn nicht), nicht die
    eigene Zielschwelle."""
    rows = _published([_haus(), _wealth_2028(rank=2, wealth=300_000_00)], _floor_ledger())
    assert rows["haus"]["probability"] == 0.0
    assert rows["haus"]["failure_event_id"] == "liquiditaetsengpass-jahr-3"
    assert rows["familie"]["probability"] == 0.0
    assert rows["familie"]["failure_event_id"] == "liquiditaetsengpass-jahr-3"
    assert rows["plan"]["failure_event_id"] == "liquiditaetsengpass-jahr-3"


# ---------------------------------------------------------------------------
# Verdrahtung: Ledger -> Solver-Kontext -> Bewertung
# ---------------------------------------------------------------------------


def test_ledger_balance_series_equals_the_report_reserve_account():
    from services.portfolio_engine import PortfolioSummary
    from services.portfolio_engine_mc_simulation import _external_reserve_account

    summary = PortfolioSummary(amounts_rappen={}, total_rappen=START)
    for ledger in (_floor_ledger(), _mixed_ledger(), _ledger(year_index=1), _ledger(amount=0)):
        external = int(ledger.total_external_rappen)
        _releases, balance = _external_reserve_account(
            summary, START - external, ledger.release_series_rappen, HORIZON,
        )
        assert list(ledger.balance_series(HORIZON)) == balance


def test_solver_kwargs_carry_the_reserve_account():
    ledger = _mixed_ledger()
    kwargs = ReserveFundedSolverInputs(
        start_wealth_rappen=START - RESERVE, cashflow_series_rappen=tuple([0] * HORIZON), ledger=ledger,
    ).solver_kwargs()
    assert kwargs["reserve_balance_series_rappen"] == ledger.balance_series(HORIZON)


def test_optimizer_context_evaluates_a_wealth_goal_with_the_reserve_account():
    """Ganze Solver-Kette (``build_optimizer_context`` -> ``_context_scope_wealth``
    -> ``goal_probability_per_path``) mit echtem Szenario-Wuerfel: 100 %
    Liquiditaet (0.5 % Rendite/Vola) kann aus 800'000 in zehn Jahren keine
    950'000 machen; mit 200'000 Reservekonto ist das Ziel auf jedem Pfad
    erreicht."""
    from mortality.test_optimizer_context import _MockCMA, _MockHouseMatrixRow
    from services.optimizer import solver
    from services.optimizer.objective import goal_probability_per_path

    def probability(balance):
        context = solver.build_optimizer_context(
            cma=_MockCMA(), goals=[_wealth_2028(wealth=950_000_00)], house_matrix_row=_MockHouseMatrixRow(),
            score_x10=50, advisory_wealth_rappen=START - RESERVE, cashflow_series_rappen=[0] * HORIZON,
            horizon_years=HORIZON, n_paths=200, seed=42, reserve_balance_series_rappen=balance,
        )
        assert context.reserve_balance_series_rappen == tuple(balance or ())
        weights = solver._weights_bps_to_array(
            {bucket: (10_000 if bucket == "liquidity" else 0) for bucket in solver.BUCKET_ORDER}
        )
        wealth, scopes = solver._simulate_context_scope_wealth(context, weights)
        goal = context.liabilities[0]
        assert goal.target_kind == "wealth_at_t"
        return float(goal_probability_per_path(
            wealth, goal, context.advisory_wealth_rappen, scope_wealth=scopes,
        ).mean())

    assert probability(None) == 0.0
    assert probability(_floor_ledger().balance_series(HORIZON)) == 1.0
