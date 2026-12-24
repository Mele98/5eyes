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


# ---------------------------------------------------------------------------
# Auflage unabhaengige Abnahme 15.12.: Screen, Zertifikat und Zielfunktion
# lesen dieselbe Groesse (REJECTED-Befund zu A-11)
# ---------------------------------------------------------------------------


def _screen_case(target=990_000_00, **extra):
    """800'000 investiert + 200'000 dauerhaftes Reservekonto, einziges Ziel
    Vermoegen Ende 2028, kein Ausgabenziel: Scope = gemeinsamer Pfad
    (``_scope_differs`` False). 100 % Liquiditaet (0.5 % Rendite/Vola) ergibt
    rund 1 Mio. >= 990'000 auf jedem Pfad; ohne Reservekonto rund 800'000."""
    from mortality.test_optimizer_context import _MockCMA, _MockHouseMatrixRow
    from services.optimizer import solver

    context = solver.build_optimizer_context(
        cma=_MockCMA(), goals=[_wealth_2028(wealth=target)], house_matrix_row=_MockHouseMatrixRow(),
        score_x10=50, advisory_wealth_rappen=START - RESERVE, cashflow_series_rappen=[0] * HORIZON,
        horizon_years=HORIZON, n_paths=200, seed=42,
        reserve_balance_series_rappen=_floor_ledger().balance_series(HORIZON), **extra,
    )
    liquidity = solver._weights_bps_to_array(
        {bucket: (10_000 if bucket == "liquidity" else 0) for bucket in solver.BUCKET_ORDER}
    )
    return solver, context, liquidity


def test_reachability_screen_reads_the_same_wealth_as_the_objective():
    """Reproducer der Abnahme: Zielfunktion 1.0, Screen vorher 0.28 /
    ``reachable`` False / «Revision empfohlen»."""
    from services.optimizer.goal_reachability import goal_reachability_screen
    from services.optimizer.objective import goal_probability_per_path
    from services.optimizer.priority_scope import _scope_differs

    solver, context, liquidity = _screen_case()
    goal = context.liabilities[0]
    assert not _scope_differs(goal)
    wealth, scopes = solver._simulate_context_scope_wealth(context, liquidity)
    objective = float(goal_probability_per_path(
        wealth, goal, context.advisory_wealth_rappen, scope_wealth=scopes,
    ).mean())
    assert objective == 1.0
    from services.optimizer.goal_reachability import _build_screening_context

    screening_context, _seed, _hash = _build_screening_context(context)
    for row in (goal_reachability_screen(context)["goals"][0], context.goal_reachability["goals"][0]):
        assert row["reachable"] is True and row["tau_reachable"] is True, row  # vorher False
        assert row["revision_suggested"] is False, row  # vorher True
        assert row["status"] != "not_found_reachable_in_screen_set", row
        # Screen = Zielfunktion am selben Punkt des Screening-Wuerfels (der
        # Screen bricht ab, sobald tau erreicht ist; vorher hoechstens 0.28).
        best = np.asarray(row["best_candidate_bps"], dtype=np.float64) / 10000.0
        s_wealth, s_scopes = solver._simulate_context_scope_wealth(screening_context, best)
        at_best = float(goal_probability_per_path(
            s_wealth, goal, screening_context.advisory_wealth_rappen, scope_wealth=s_scopes,
        ).mean())
        assert row["max_probability"] == pytest.approx(at_best, abs=1e-12), row
        assert row["max_probability"] >= 0.8, row


def test_reachability_certificate_reads_the_same_wealth_as_the_objective():
    """Das Zertifikat (lokale Suche) bewertet denselben Punkt auf dem
    Screening-Wuerfel wie die Zielfunktion: mit Reservekonto 1.0, vorher der
    rohe Pfad ohne Reservekonto (0.0 an diesem Punkt)."""
    from services.optimizer.goal_reachability import _build_screening_context, certify_goal_reachability
    from services.optimizer.objective import goal_probability_per_path

    solver, context, liquidity = _screen_case()
    goal = context.liabilities[0]
    screening_context, _seed, cube_hash = _build_screening_context(context)
    wealth, scopes = solver._simulate_context_scope_wealth(screening_context, liquidity)
    objective = float(goal_probability_per_path(
        wealth, goal, screening_context.advisory_wealth_rappen, scope_wealth=scopes,
    ).mean())
    certificate = certify_goal_reachability(
        context, screening_context, goal, [liquidity], tau=0.8, cube_hash=cube_hash,
    )
    assert objective == 1.0
    assert certificate["max_probability"] == objective
    assert certificate["status"] == "reachable"


def test_screen_without_reserve_account_is_unchanged_and_still_unreachable():
    """Gegenprobe: dasselbe Ziel ohne Reservekonto bleibt am 100-%-Liquiditaet-
    Punkt unerreicht -- der Fix zaehlt nur, was da ist."""
    from mortality.test_optimizer_context import _MockCMA, _MockHouseMatrixRow
    from services.optimizer import solver
    from services.optimizer.objective import goal_probability_per_path

    context = solver.build_optimizer_context(
        cma=_MockCMA(), goals=[_wealth_2028(wealth=990_000_00)], house_matrix_row=_MockHouseMatrixRow(),
        score_x10=50, advisory_wealth_rappen=START - RESERVE, cashflow_series_rappen=[0] * HORIZON,
        horizon_years=HORIZON, n_paths=200, seed=42,
    )
    liquidity = solver._weights_bps_to_array(
        {bucket: (10_000 if bucket == "liquidity" else 0) for bucket in solver.BUCKET_ORDER}
    )
    wealth, scopes = solver._simulate_context_scope_wealth(context, liquidity)
    goal = context.liabilities[0]
    assert float(goal_probability_per_path(
        wealth, goal, context.advisory_wealth_rappen, scope_wealth=scopes,
    ).mean()) == 0.0
    assert scopes.for_goal(goal) is wealth  # kein Reservekonto: dasselbe Pfad-Objekt


def test_priority_protected_wealth_paths_counts_the_reserve_account_without_a_scope():
    from services.optimizer.objective import _priority_protected_wealth_paths

    goal = _liability("wealth_at_t")
    joint, scopes = _scopes([goal], balance=(200, 200, 200, 200))
    paths, replayed = _priority_protected_wealth_paths(joint, goal, scope_wealth=scopes)
    assert replayed is False
    assert np.array_equal(paths, np.asarray(joint) + 200)
    assert paths is scopes.for_goal(goal)
    # Ohne Kontext bleibt es der uebergebene Pfad.
    plain = np.ones((2, 4))
    assert _priority_protected_wealth_paths(plain, goal)[0] is plain


# ---------------------------------------------------------------------------
# Auflage Abnahme 15.12. (A-4): Reservekonto mit derselben Steuerbasis im Solver
# ---------------------------------------------------------------------------


def test_solver_charges_the_reserve_account_tax_like_the_report():
    """ZH 35 bps, 800'000 investiert + 200'000 dauerhaftes Reservekonto,
    Rendite 0. Von Hand wie im Bericht (#1040):
    Jahr 1: 800'000 x 0.9965 - 200'000 x 0.0035 = 797'200 - 700 = 796'500,
            + Konto 200'000 = 996'500.00
    Jahr 2: 796'500 x 0.9965 - 700 + 200'000 = 993'012.25
    Vorher 997'200.00 / 994'409.80 (Reservekonto unversteuert)."""
    from mortality.test_optimizer_context import _MockCMA, _MockHouseMatrixRow
    from services.optimizer import solver
    from services.optimizer.scenario_engine import reserve_account_tax_series_rappen, simulate_wealth_paths
    from services.tax.regimes.ch import CHTaxRegime
    from test_a4_report_tax_parity import _contract

    zh = CHTaxRegime.for_canton("ZH")
    balance = _floor_ledger().balance_series(HORIZON)
    tax_kwargs = dict(tax_regime=zh, base_calendar_year=2026, mandate_age_at_start=60)
    series = reserve_account_tax_series_rappen(balance, horizon_years=HORIZON, **tax_kwargs)
    assert series == [70_000] * HORIZON  # 200'000 x 0.35 % = 700 CHF je Jahr
    # dieselbe Rechnung wie der Steuervertrag des Berichts
    assert series == [_contract().reserve_account_tax_rappen(t, balance[t]) for t in range(HORIZON)]
    assert reserve_account_tax_series_rappen(balance, horizon_years=HORIZON) == [0] * HORIZON
    assert reserve_account_tax_series_rappen((), horizon_years=HORIZON, **tax_kwargs) == [0] * HORIZON

    # Verdrahtung: der Solver-Kontext traegt die Steuer als Abfluss.
    common = dict(
        cma=_MockCMA(), goals=[_wealth_2028(wealth=990_000_00)], house_matrix_row=_MockHouseMatrixRow(),
        score_x10=50, advisory_wealth_rappen=START - RESERVE, cashflow_series_rappen=[0] * HORIZON,
        horizon_years=HORIZON, n_paths=50, seed=42,
    )
    taxed = solver.build_optimizer_context(**common, reserve_balance_series_rappen=balance, **tax_kwargs)
    assert list(taxed.cashflow_series_rappen) == [-70_000] * HORIZON
    assert list(solver.build_optimizer_context(**common, **tax_kwargs).cashflow_series_rappen) == [0] * HORIZON
    assert list(solver.build_optimizer_context(
        **common, reserve_balance_series_rappen=balance).cashflow_series_rappen) == [0] * HORIZON

    # Nachrechnung auf dem Solver-Kern (Rendite 0) mit genau dieser Serie.
    weights = np.full(N_BUCKETS, 1.0 / N_BUCKETS)
    returns = np.ones((1, HORIZON, N_BUCKETS))
    wealth = simulate_wealth_paths(
        initial_wealth_rappen=START - RESERVE, weights=weights, return_paths=returns,
        cashflow_series_rappen=list(taxed.cashflow_series_rappen), tax_regime=zh,
        base_calendar_year=2026, mandate_age_at_start=60,
    )
    economic = [float(wealth[0, c]) + balance[c] for c in range(3)]
    assert economic == pytest.approx([100_000_000, 99_650_000, 99_301_225], abs=1)


# ---------------------------------------------------------------------------
# Codex H-287 (17.12.): der Screen beruecksichtigt mindestens den gefundenen
# zulaessigen Zeugen; Zielzeile und Zertifikat nennen dieselbe Bewertungsbasis
# ---------------------------------------------------------------------------


def _missed(screen):
    """Der von Codex beobachtete Zustand (Screen 28 %, lokale Suche 28.5 %,
    Revision empfohlen) als Screen-Objekt: was die endliche Pruefmenge
    meldet, wenn sie den Zeugen nicht enthaelt."""
    import copy

    out = copy.deepcopy(screen)
    row = out["goals"][0]
    row.update(
        max_probability=0.28, max_upper_bound=0.35, reachable=False, tau_reachable=False,
        status="not_found_reachable_in_screen_set", revision_suggested=True, witness=None,
        certificate={"status": "not_found_reachable_locally", "max_probability": 0.285,
                     "max_upper_bound": 0.352},
    )
    gid = row["goal_id"]
    out["unreachable_goal_ids"] = [gid]
    out["not_found_reachable_goal_ids"] = [gid]
    out["revision_suggested_goal_ids"] = [gid]
    return out


def _on_screening_cube(solver, context, weights):
    from services.optimizer.goal_reachability import _build_screening_context
    from services.optimizer.objective import goal_probability_per_path

    screening_context, _seed, _hash = _build_screening_context(context)
    wealth, scopes = solver._simulate_context_scope_wealth(screening_context, weights)
    goal = screening_context.liabilities[0]
    return float(goal_probability_per_path(
        wealth, goal, screening_context.advisory_wealth_rappen, scope_wealth=scopes,
    ).mean())


def test_published_witness_overrules_a_screen_that_missed_it():
    """Codex-Fall: zulaessiges 100-%-Liquiditaet-Portfolio erreicht das
    Bestandsziel (1.0), der Screen meldet 28 % und empfiehlt die Revision.
    Mit dem Zeugen: gefunden, keine Revision, kein Beraterhinweis -- und die
    Zahl des Zeugen ist die der Zielfunktion am selben Punkt."""
    from services.optimizer import goal_reachability as reachability

    solver, context, liquidity = _screen_case()
    missed = _missed(context.goal_reachability)
    assert reachability.reachability_reasoning(missed)  # Vorher: Hinweis "nicht erreicht"
    assert "28.5 %" in reachability.reachability_reasoning(missed)[0]

    folded = reachability.with_published_witness(context, missed, liquidity)
    row = folded["goals"][0]
    objective = _on_screening_cube(solver, context, liquidity)
    assert objective == 1.0
    assert row["witness"]["kind"] == "published_allocation"
    assert row["witness"]["probability"] == row["max_probability"] == objective
    assert row["witness"]["bps"] == row["best_candidate_bps"] == [
        int(round(x * 10000.0)) for x in liquidity
    ]
    assert row["witness"]["screening_cube_hash"] == folded["screening_cube_hash"]
    assert row["reachable"] is True and row["tau_reachable"] is True
    assert row["revision_suggested"] is False
    assert row["status"] == "found_reachable_in_screen_set"
    assert folded["unreachable_goal_ids"] == []
    assert folded["not_found_reachable_goal_ids"] == []
    assert folded["revision_suggested_goal_ids"] == []
    assert reachability.reachability_reasoning(folded) == []
    # Der Screen des Kontexts (Suchbudget, Inhalts-Hash) bleibt unberuehrt.
    assert missed["goals"][0]["witness"] is None and missed["revision_suggested_goal_ids"]

    published = reachability.annotate_rows(
        [{"goal_id": row["goal_id"], "probability": 1.0}], folded,
    )[0]
    assert published["screen_upper_bound_meets_half_tau"] is True
    assert published["goal_revision"]["status"] == "found_reachable_in_screen_set"
    assert published["goal_revision"]["revision_suggested"] is False
    assert published["goal_revision"]["best_probability"] == objective
    assert published["goal_revision"]["witness_kind"] == "published_allocation"


def test_witness_that_is_not_better_or_not_feasible_changes_nothing():
    """Gegenproben: (a) Screen ohne offenes Ziel, (b) Zeuge schlechter als das
    schon Gefundene, (c) unzulaessige Gewichte, (d) fremder Wuerfel --
    jeweils dasselbe Screen-Objekt, keine Zahl bewegt sich."""
    from services.optimizer import goal_reachability as reachability

    solver, context, liquidity = _screen_case()
    found = context.goal_reachability
    assert reachability.with_published_witness(context, found, liquidity) is found  # (a)
    assert reachability.with_published_witness(context, None, liquidity) is None

    better = _missed(found)
    better["goals"][0]["certificate"]["max_probability"] = 1.0
    assert reachability.with_published_witness(context, better, liquidity) is better  # (b)

    missed = _missed(found)
    assert reachability.with_published_witness(context, missed, liquidity * 1.5) is missed  # (c) Summe 150 %
    assert reachability.with_published_witness(context, missed, None) is missed
    foreign = _missed(found)
    foreign["screening_cube_hash"] = "0" * 64
    assert reachability.with_published_witness(context, foreign, liquidity) is foreign  # (d)


def test_weak_witness_raises_the_best_found_figure_but_not_the_verdict():
    """Ohne Reservekonto erreicht derselbe Punkt das Ziel auf keinem Pfad;
    ein Zeuge mit kleiner Wahrscheinlichkeit hebt nur die ausgewiesene beste
    gefundene Zahl -- das Urteil «nicht gefunden» und der Vorschlag bleiben."""
    from mortality.test_optimizer_context import _MockCMA, _MockHouseMatrixRow
    from services.optimizer import goal_reachability as reachability
    from services.optimizer import solver
    from services.optimizer.goal_reachability import _build_screening_context

    def build(target):
        return solver.build_optimizer_context(
            cma=_MockCMA(), goals=[_wealth_2028(wealth=target)], house_matrix_row=_MockHouseMatrixRow(),
            score_x10=50, advisory_wealth_rappen=START - RESERVE, cashflow_series_rappen=[0] * HORIZON,
            horizon_years=HORIZON, n_paths=200, seed=42,
            reserve_balance_series_rappen=_floor_ledger().balance_series(HORIZON),
        )

    liquidity = solver._weights_bps_to_array(
        {bucket: (10_000 if bucket == "liquidity" else 0) for bucket in solver.BUCKET_ORDER}
    )
    probe = build(990_000_00)
    screening_context, _seed, _hash = _build_screening_context(probe)
    column = probe.liabilities[0].target_year_index
    wealth = solver._simulate_context_wealth(screening_context, liquidity)[:, column] + RESERVE
    # Ziel knapp unter dem 3.-groessten Pfad: rund 1.5 % der Pfade erreichen es.
    target = int(np.sort(wealth)[-3])
    context = build(target)
    probability = _on_screening_cube(solver, context, liquidity)
    assert 0.0 < probability < 0.1, probability

    missed = _missed(context.goal_reachability)
    missed["goals"][0].update(max_probability=0.0, max_upper_bound=0.0)
    missed["goals"][0]["certificate"].update(max_probability=0.0, max_upper_bound=0.0)
    folded = reachability.with_published_witness(context, missed, liquidity)
    row = folded["goals"][0]
    assert row["witness"]["probability"] == row["max_probability"] == probability
    assert row["witness"]["upper_bound"] < 0.5 * row["tau"]
    assert row["reachable"] is False and row["revision_suggested"] is True
    assert row["status"] == "not_found_reachable_in_screen_set"
    assert folded["revision_suggested_goal_ids"] == missed["revision_suggested_goal_ids"]
    hint = reachability.reachability_reasoning(folded)[0]
    assert f"{100.0 * probability:.1f} %" in hint  # beste gefundene Allokation = Zeuge


def test_screen_certificate_and_goal_row_name_the_same_evaluation_basis():
    """Zielzeile, Screen und Zertifikat kennen dieselbe Bewertungsbasis: den
    Scope-Vertrag der Zielfunktion (``goal_scope_replay_policy``)."""
    from services.optimizer import goal_reachability as reachability
    from services.optimizer.goal_reachability import _build_screening_context, certify_goal_reachability
    from services.optimizer.objective_contract import resolve_objective_contract
    from services.optimizer.priority_scope import PRIORITY_SCOPE_POLICY_VERSION

    solver, context, liquidity = _screen_case()
    basis = resolve_objective_contract().as_evidence()["goal_scope_replay_policy"]
    assert basis == PRIORITY_SCOPE_POLICY_VERSION == "direct_crn_replay_per_rank_v2"
    screen = context.goal_reachability
    assert screen["evaluation_basis"] == basis
    screening_context, _seed, cube_hash = _build_screening_context(context)
    certificate = certify_goal_reachability(
        context, screening_context, context.liabilities[0], [liquidity], tau=0.8, cube_hash=cube_hash,
    )
    assert certificate["evaluation_basis"] == basis
    row = reachability.annotate_rows([{"goal_id": screen["goals"][0]["goal_id"]}], screen)[0]
    assert row["goal_revision"]["evaluation_basis"] == basis
    folded = reachability.with_published_witness(context, _missed(screen), liquidity)
    assert folded["goals"][0]["witness"]["evaluation_basis"] == basis


def test_solver_result_publishes_the_screen_with_its_witness_basis():
    """Ganzer Solver-Lauf: das publizierte Screen-Objekt traegt Version v7,
    Bewertungsbasis und Engine-ID v19."""
    from mortality.test_optimizer_context import _MockCMA, _MockHouseMatrixRow
    from services.optimizer import solver

    result = solver.run_solver(
        cma=_MockCMA(), goals=[_wealth_2028(wealth=990_000_00)], house_matrix_row=_MockHouseMatrixRow(),
        score_x10=50, advisory_wealth_rappen=START - RESERVE, cashflow_series_rappen=[0] * HORIZON,
        horizon_years=HORIZON, n_paths=200, seed=42,
        reserve_balance_series_rappen=_floor_ledger().balance_series(HORIZON),
    )
    assert result.goal_reachability["version"].endswith("published_witness")
    assert result.goal_reachability["revision_suggested_goal_ids"] == []
    assert result.goal_reachability["goals"][0]["witness"] is None
    row = next(r for r in result.goal_achievability if r.get("goal_revision"))
    assert row["goal_revision"]["evaluation_basis"] == "direct_crn_replay_per_rank_v2"
    assert row["goal_revision"]["engine_version"] == "saa_resampled_v19"


def test_solver_folds_its_published_allocation_into_a_screen_that_missed_it(monkeypatch):
    """Verdrahtung im ganzen Solver-Lauf: meldet der Screen vor dem Solve das
    Ziel als nicht gefunden (Codex-Zustand 28 %), publiziert der Solver den
    Screen mit seiner eigenen zulaessigen Allokation als Zeugen -- Zielzeile,
    Begruendung und Screen-Objekt sagen dasselbe; der Kontext-Screen
    (Suchbudget) bleibt der vor dem Solve."""
    from mortality.test_optimizer_context import _MockCMA, _MockHouseMatrixRow
    from services.optimizer import goal_reachability as reachability
    from services.optimizer import solver

    original = solver.goal_reachability_screen
    seen = []

    def missed_screen(context):
        screen = _missed(original(context))
        seen.append(screen)
        return screen

    monkeypatch.setattr(solver, "goal_reachability_screen", missed_screen)
    result = solver.run_solver(
        cma=_MockCMA(), goals=[_wealth_2028(wealth=990_000_00)], house_matrix_row=_MockHouseMatrixRow(),
        score_x10=50, advisory_wealth_rappen=START - RESERVE, cashflow_series_rappen=[0] * HORIZON,
        horizon_years=HORIZON, n_paths=200, seed=42,
        reserve_balance_series_rappen=_floor_ledger().balance_series(HORIZON),
    )
    assert seen and all(s["revision_suggested_goal_ids"] for s in seen)  # Kontext unveraendert
    published = result.goal_reachability
    row = published["goals"][0]
    assert row["witness"]["kind"] == "published_allocation", row
    assert row["witness"]["bps"] == [int(round(x * 10000.0)) for x in solver._weights_bps_to_array(result.weights_bps)]
    assert row["revision_suggested"] is False and published["revision_suggested_goal_ids"] == []
    assert not any("nicht" in line and "erreicht" in line for line in reachability.reachability_reasoning(published))
    goal_row = next(r for r in result.goal_achievability if r.get("goal_revision"))
    assert goal_row["goal_revision"]["witness_kind"] == "published_allocation"
    assert goal_row["goal_revision"]["revision_suggested"] is False
