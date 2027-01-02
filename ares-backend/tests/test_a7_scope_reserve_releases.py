"""A-7 (H-283): Reserve-Freigaben auf den Scope-Pfaden wie im Solver.

Befund (a): Der Solver laesst auf dem Prioritaets-Scope von Rang ``r`` die
Reserve-Freigaben aller Ziele mit Rang > ``r`` weg
(``PriorityScopeWealth._excluded_ids`` -> ``ScopeReplayInputs._scope_cashflow``):
Abfluss und quellengebundene Finanzierung gehoeren zusammen. Die SOLL-Scope-
Pfade der Berichtssimulation behielten alle Freigaben -- die Reserve eines
nachrangigen Ziels finanzierte so ein vorrangiges Ziel mit.

Fall: 1 Mio. Liquiditaet, davon 200'000 externe Reserve (SOLL investiert
800'000), 0 % Rendite. Ziel «b» (Rang 2) 300'000 im Jahr 2027, seine
Reserve-Tranche 200'000 wird 2027 freigegeben. Ziel «haus» (Rang 1) 900'000
im Jahr 2028. Richtig (Solver): haus sieht 800'000 -> 0 %. Vorher: 1 Mio. ->
100 %.

Befund (b): Ein Ausgabenziel mit ``goal_scope = Gesamtvermoegen`` bewertet der
Solver wie jedes Ausgabenziel auf dem Beratungs-Pfad (``goal_to_liability``
wertet ``goal_scope`` nur bei ``wealth_at_t`` aus). Der Bericht tut dasselbe;
die Tests hier pinnen diese Paritaet.
"""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import numpy as np
import pytest

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from test_a6_wealth_goal_priority_scope import _goal  # noqa: E402
from test_k01_goal_success_with_outflows import _cma  # noqa: E402

import services.portfolio_engine as pe  # noqa: E402
from services.portfolio_engine import BUCKET_FIELDS, PortfolioSummary, _run_allocation_monte_carlo  # noqa: E402
from services.reserve_funding_ledger import ReserveFundingLedgerV1, ReserveRelease  # noqa: E402

START = 1_000_000_00
RESERVE = 200_000_00
HORIZON = 10


def _ledger(destination="b", year_index=1, amount=RESERVE):
    series = [0] * HORIZON
    series[year_index] = amount
    return ReserveFundingLedgerV1(
        horizon_years=HORIZON, reserve_needed_rappen=amount, total_external_rappen=amount,
        total_internal_rappen=0, tranches=(),
        releases=(ReserveRelease(year_index=year_index, tranche_id=f"goal:{destination}",
                                 destination_kind="goal", destination_id=destination, amount_rappen=amount),),
        release_series_rappen=tuple(series), unspent_floor_rappen=0, unreleased_need_rappen=0,
    )


def _haus(rank=1, amount=900_000_00, scope="Beratungsvermögen"):
    return _goal("haus", "Einmalige_Ausgabe", rank=rank, amount=amount, target_date="2028-06-30", scope=scope)


def _b(rank=2):
    return _goal("b", "Einmalige_Ausgabe", rank=rank, amount=300_000_00, target_date="2027-06-30")


def _familie(rank=1, wealth=900_000_00):
    return _goal("familie", "Vermögensziel", rank=rank, wealth=wealth, target_date="2035-12-31")


def _run(goals, *, ledger=None, series_only=False, bucket="liquidity", cma=None, sims=20,
         total_extra=None, reserve=RESERVE):
    summary = PortfolioSummary(
        amounts_rappen={key: (START if key == bucket else 0) for key in BUCKET_FIELDS}, total_rappen=START,
    )
    kwargs = {}
    if ledger is not None:
        kwargs = ({"reserve_release_series_rappen": ledger.release_series_rappen} if series_only
                  else {"reserve_ledger": ledger})
    if total_extra is not None:
        total = START + total_extra
        kwargs["total_summary"] = PortfolioSummary(
            amounts_rappen={key: (total if key == bucket else 0) for key in BUCKET_FIELDS}, total_rappen=total,
        )
    original = pe._monte_carlo_simulations
    pe._monte_carlo_simulations = lambda prefs: sims
    try:
        return _run_allocation_monte_carlo(
            advisory_summary=summary, cashflow_projection_series_rappen=[0] * HORIZON,
            goal_inflation_series_bps=[0] * HORIZON,
            targets={key: (10_000 if key == bucket else 0) for key in BUCKET_FIELDS},
            minimums={key: 0 for key in BUCKET_FIELDS}, maximums={key: 10_000 for key in BUCKET_FIELDS},
            cma=cma or _cma(), goals=goals, advisory_wealth_rappen=START,
            total_wealth_rappen=START + (total_extra or 0), policy=None, mandate_id="m-a7",
            simulation_prefs={"transactionCostBps": 0, "rebalanceMode": "calendar"},
            start_year=2026, target_total_rappen=START - reserve, **kwargs,
        )
    finally:
        pe._monte_carlo_simulations = original


def _row(result, goal_id, key="goal_summaries"):
    return next(r for r in result[key] if r["goal_id"] == goal_id)


def test_expense_goal_does_not_receive_release_of_lower_ranked_goal():
    result = _run([_haus(), _b()], ledger=_ledger())
    haus = _row(result, "haus")
    assert haus["success_rate_pct"] == 0, haus  # vorher 100 (1 Mio. - 900'000)
    assert haus["funded_ratio_p50"] == pytest.approx(800_000 / 900_000, abs=1e-4)  # vorher 1.1111
    assert haus["pessimistic_shortfall_rappen"] == 100_000_00  # vorher 0
    old = _run([_haus(), _b()], ledger=_ledger(), series_only=True)
    # S-02 (CIO 31.12.): Rang 2 bekommt nur, was nach der Reservierung fuer
    # Rang 1 bleibt. Mit Ledger gehoert die Tranche 200'000 «b»; haus braucht
    # alle 800'000 investierten Franken (und mehr) -> b bezahlt 200'000 von
    # 300'000, haus 800'000: zusammen 1 Mio. Ohne Ledger (nur Gesamtserie) ist
    # die Reserve nicht gebunden: haus 900'000 voll, b der Rest 100'000.
    assert _row(result, "b")["funded_ratio_p50"] == pytest.approx(200_000 / 300_000, abs=1e-4)
    assert _row(old, "b")["funded_ratio_p50"] == pytest.approx(100_000 / 300_000, abs=1e-4)
    assert _row(result, "b")["success_rate_pct"] == _row(old, "b")["success_rate_pct"] == 0
    assert _row(old, "haus")["success_rate_pct"] == 100  # Altverhalten (nur Gesamtserie bekannt)
    # IST hat keine Freigaben (1 Mio. ohne Reserve-Split): unveraendert.
    assert _row(result, "haus", "current_goal_summaries") == _row(old, "haus", "current_goal_summaries")
    # Faecher = Plan-Scope, erhaelt alle Freigaben: unveraendert.
    assert result["target_p50_series_rappen"] == old["target_p50_series_rappen"]


def test_wealth_goal_without_expense_in_scope_loses_the_withheld_release():
    """Rang-1-Vermoegensziel neben einer Rang-2-Ausgabe mit Freigabe: der
    Solver simuliert einen Scope ohne Abfluss UND ohne die Freigabe
    (800'000); der Bericht las bisher den Hauptpfad (1 Mio.)."""
    result = _run([_familie(), _b()], ledger=_ledger())
    row = _row(result, "familie")
    assert row["success_rate_pct"] == 0, row  # vorher 100
    assert row["projected_value_p50_rappen"] == 800_000_00  # vorher 1'000'000
    assert row["pessimistic_shortfall_rappen"] == 100_000_00
    old = _run([_familie(), _b()], ledger=_ledger(), series_only=True)
    assert _row(old, "familie")["projected_value_p50_rappen"] == START


def test_release_into_a_goal_inside_the_scope_is_kept_and_bit_identical():
    """Mit Rendite/Vola: Freigabe an das vorrangige Ziel selbst -> kein Scope
    verliert eine Freigabe, das Ergebnis ist bit-identisch zur reinen
    Gesamtserie (Altverhalten)."""
    goals = [_haus(amount=500_000_00), _b(), _familie(rank=3, wealth=300_000_00)]
    ledger = _ledger(destination="haus", year_index=2)
    kwargs = {"bucket": "equities", "cma": _cma(500, 1500), "sims": 200}
    new = _run(goals, ledger=ledger, **kwargs)
    old = _run(goals, ledger=ledger, series_only=True, **kwargs)
    assert new == old
    assert 0 < _row(new, "haus")["success_rate_pct"] <= 100


def test_without_reserve_ledger_the_result_is_unchanged():
    goals = [_haus(), _b(), _familie(rank=2)]
    kwargs = {"bucket": "equities", "cma": _cma(500, 1500), "sims": 200, "reserve": 0}
    empty = _ledger(amount=0)
    empty = ReserveFundingLedgerV1(**{**empty.__dict__, "releases": ()})
    assert _run(goals, ledger=empty, **kwargs) == _run(goals, **kwargs)


def _solver_pct(goals, goal_id, *, releases, external=0):
    from services.optimizer.goal_liabilities import goals_to_liabilities
    from services.optimizer.objective import goal_probability_per_path
    from services.optimizer.priority_scope import PriorityScopeWealth, ScopeReplayInputs, release_mapping
    from services.optimizer.scenario_engine import N_BUCKETS, simulate_wealth_paths

    liabilities = goals_to_liabilities(goals, horizon_years=HORIZON, as_of=date(2026, 1, 15),
                                       external_wealth_rappen=external)
    goal = next(liab for liab in liabilities if liab.goal_id == goal_id)
    weights = np.full(N_BUCKETS, 1.0 / N_BUCKETS, dtype=np.float64)
    return_paths = np.ones((1, HORIZON, N_BUCKETS), dtype=np.float64)
    cashflow = [0] * HORIZON
    for series in releases.values():
        cashflow = [c + s for c, s in zip(cashflow, series)]
    initial = START - sum(cashflow)
    joint = tuple(goal.joint_liability_path_rappen)
    wealth_paths = simulate_wealth_paths(
        initial_wealth_rappen=initial, weights=weights, return_paths=return_paths,
        cashflow_series_rappen=cashflow, liability_path_rappen=list(joint),
    )
    replay = ScopeReplayInputs(
        initial_wealth_rappen=initial, weights=weights, return_paths=return_paths,
        cashflow_series_rappen=tuple(cashflow), joint_liability_path_rappen=joint,
        goal_reserve_release_series_rappen=release_mapping(releases),
    )
    scopes = PriorityScopeWealth(joint=wealth_paths, liabilities=list(liabilities), replay=replay)
    pct = 100 * float(goal_probability_per_path(wealth_paths, goal, initial, scope_wealth=scopes).mean())
    return pct, goal


@pytest.mark.parametrize("goals, goal_id", [
    ([_haus(), _b()], "haus"),
    ([_haus(), _b()], "b"),
    ([_familie(), _b()], "familie"),
    ([_familie(rank=2, wealth=100_000_00), _haus(amount=600_000_00), _b(rank=3)], "familie"),
    ([_haus(amount=700_000_00), _b(rank=1)], "haus"),
])
def test_report_matches_the_solver_with_goal_releases(goals, goal_id):
    """Paritaet mit ``goal_probability_per_path`` (direkter Scope-Replay mit
    Freigaben je Ziel) auf demselben deterministischen Fall."""
    ledger = _ledger()
    releases = {"b": list(ledger.release_series_rappen)}
    solver_pct, liability = _solver_pct(goals, goal_id, releases=releases)
    row = _row(_run(goals, ledger=ledger), goal_id)
    assert row["success_rate_pct"] == pytest.approx(solver_pct), (row, solver_pct)
    if liability.target_kind == "wealth_at_t":
        assert row["years"] == liability.target_year_index


def test_total_scope_expense_goal_is_evaluated_like_the_solver():
    """(b) Ausgabenziel mit goal_scope Gesamtvermoegen: Solver und Bericht
    bewerten es auf dem Beratungs-Scope-Pfad; externes Vermoegen (hier
    500'000) deckt keine Ausgabe des Beratungsportfolios."""
    total_haus = _haus(scope="Gesamtvermögen")
    for extra in (None, 500_000_00):
        result = _run([total_haus, _b()], ledger=_ledger(), total_extra=extra)
        advisory = _run([_haus(), _b()], ledger=_ledger(), total_extra=extra)
        # Zahlen identisch; nur der Hinweis zur Bewertungsbasis unterscheidet
        # die Zeilen (Auflage Codex H-287, eigener Test unten).
        assert {**_row(result, "haus"), "evaluation_note": None} == _row(advisory, "haus")
        assert _row(result, "haus")["success_rate_pct"] == 0
    solver_pct, liability = _solver_pct([total_haus, _b()], "haus", releases={"b": list(_ledger().release_series_rappen)})
    assert liability.target_kind == "cashflow_in_year"
    assert solver_pct == 0.0


def test_total_wealth_goal_scope_loses_the_tranche_of_a_lower_ranked_goal():
    """SOLL-Gesamtpfad (1.5 Mio., Reserve darin enthalten): das Rang-1-
    Gesamtvermoegensziel 1.4 Mio. sieht ohne die 200'000-Tranche von «b»
    1.3 Mio. -> 0 % (vorher 1.5 Mio. -> 100 %). Solver: 800'000 beraten +
    500'000 extern = 1.3 Mio. IST kennt keine Reserve-Aufteilung: unveraendert."""
    goals = [_goal("familie", "Vermögensziel", rank=1, wealth=1_400_000_00, target_date="2035-12-31",
                   scope="Gesamtvermögen"), _b()]
    new = _run(goals, ledger=_ledger(), total_extra=500_000_00)
    old = _run(goals, ledger=_ledger(), series_only=True, total_extra=500_000_00)
    row = _row(new, "familie")
    assert row["success_rate_pct"] == 0, row
    assert row["projected_value_p50_rappen"] == 1_300_000_00
    assert _row(old, "familie")["projected_value_p50_rappen"] == 1_500_000_00
    assert _row(new, "familie", "current_goal_summaries") == _row(old, "familie", "current_goal_summaries")
    # Gesamt-Faecher = Plan-Scope (alle Freigaben): unveraendert.
    assert new["total_target_p50_series_rappen"] == old["total_target_p50_series_rappen"]

    releases = {"b": list(_ledger().release_series_rappen)}
    solver_pct, liability = _solver_pct(goals, "familie", releases=releases, external=500_000_00)
    assert liability.target_amount_rappen == 900_000_00  # 1.4 Mio. - 500'000 extern, Pfad 800'000
    assert row["success_rate_pct"] == solver_pct == 0.0
    # Grenzfall genau gedeckt: Ziel 1.3 Mio. -> Solver 800'000 >= 800'000, Bericht 1.3 Mio. >= 1.3 Mio.
    goals[0] = _goal("familie", "Vermögensziel", rank=1, wealth=1_300_000_00, target_date="2035-12-31",
                     scope="Gesamtvermögen")
    solver_pct, _ = _solver_pct(goals, "familie", releases=releases, external=500_000_00)
    assert _row(_run(goals, ledger=_ledger(), total_extra=500_000_00), "familie")["success_rate_pct"] == solver_pct == 100.0


def test_total_scope_expense_goal_states_its_advisory_basis():
    """Auflage Codex H-287 (#1050): der Bezug "Gesamtvermoegen" eines
    Ausgabenziels wird nicht still uebergangen -- die Zeile nennt die
    Bewertungsbasis. Ziele mit Beratungsbezug und Vermoegensziele mit
    Gesamtbezug tragen den Hinweis nicht; die Zahlen bleiben gleich."""
    from services.portfolio_engine_mc_simulation import EXPENSE_GOAL_ADVISORY_BASIS_NOTE

    assert "Beratungsvermögen" in EXPENSE_GOAL_ADVISORY_BASIS_NOTE
    assert "Gesamtvermögen" in EXPENSE_GOAL_ADVISORY_BASIS_NOTE
    total = _row(_run([_haus(scope="Gesamtvermögen"), _b()], ledger=_ledger(), total_extra=500_000_00), "haus")
    advisory = _row(_run([_haus(), _b()], ledger=_ledger(), total_extra=500_000_00), "haus")
    assert total["evaluation_note"] == EXPENSE_GOAL_ADVISORY_BASIS_NOTE
    assert advisory["evaluation_note"] is None
    assert {k: v for k, v in total.items() if k != "evaluation_note"} == {
        k: v for k, v in advisory.items() if k != "evaluation_note"
    }
