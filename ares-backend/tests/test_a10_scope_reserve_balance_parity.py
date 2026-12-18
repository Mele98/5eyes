"""A-10 (H-283): nicht freigegebene Reserve auf den SOLL-Scope-Pfaden.

Befund (Autor A-7): Die SOLL-Scope-Pfade des Berichts fuehren den Stand des
Reservekontos als Vermoegen (``RESERVE_ACCOUNTING_BASIS`` =
``economic_total_incl_external_reserve_v1``: Strategiepfad + noch nicht
freigegebene externe Reserve). Der Solver bewertet jedes Ziel auf
``A - E`` plus den bis dahin freigegebenen Tranchen
(``ScopeReplayInputs._scope_cashflow``); die Reserve ist quellengebunden
(``reserve_funding_ledger``: jede Tranche fliesst nur in die Abfluesse ihrer
eigenen Quelle, der Policy-Floor nie). Vor einer Freigabe war der Bericht
dadurch milder als der Optimierer.

Geprueft und entschieden:

(a) Ausgabenziele -- Solver richtig, Bericht angeglichen. Ein Ausgabenziel
    ist erreicht, wenn der Scope-Pfad an der Faelligkeit >= 0 ist. Das noch
    nicht freigegebene Reservekonto gehoert anderen Quellen (spaetere
    Abfluesse anderer Ziele, Cashflow-Fehlbetrag, dauerhafter Mindestbestand)
    und darf das Ziel nicht mitfinanzieren. Erfolg, puenktlich bezahlte Summe
    und Deckung lesen den Scope-Pfad jetzt ohne Reservekonto.

(b) Tranche eines Ziels AUSSERHALB des Scopes -- Solver richtig, Bericht
    angeglichen. A-7 nahm dem Scope die Freigabe weg; bis zum Freigabejahr
    stand die Tranche aber noch im Reservekonto des Scope-Pfads (Vermoegensziel
    2028 sah 1 Mio., 2032 ohne jeden Abfluss 800'000). Jetzt verlaesst sie
    den Scope von Anfang an (Beratungs- und Gesamtvermoegens-Scope).

(c) Vermoegensziel und Reserve INNERHALB des Scopes (Policy-Floor, Tranchen
    der Ziele im Scope) -- hier weicht der Solver ab, und der Bericht bleibt:
    die Reserve ist laut Ledger-Vertrag weiterhin Geld des Kunden («Was nicht
    freigegeben wird, bleibt als Reservekonto beim Kunden und erscheint im
    Reporting im wirtschaftlichen Gesamtwert»). Ein Vermoegensziel fragt nach
    dem Vermoegen des Kunden im Zieljahr; der Solver misst es auf ``A - E``
    und unterschaetzt es um das Reservekonto (zudem laege SOLL sonst um ``E``
    unter IST, das die Reserve mitsimuliert -- die kuenstliche Differenz, die
    RESERVE-FUNDING-LEDGER-001 beseitigt hat). Der Solver wird hier NICHT
    geaendert. B2 (Codex H-285/H-287): die Differenz ist ein offener Defekt,
    kein Sollzustand -- ``test_wealth_goal_counts_in_scope_reserve_in_solver_and_report``
    behauptet die Paritaet und ist bis A-11 (PR #1082) ``xfail(strict)``.

Fall: 1 Mio. Liquiditaet, davon 200'000 externe Reserve (SOLL investiert
800'000), 0 % Rendite, 10 Jahre.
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
from test_a7_scope_reserve_releases import HORIZON, RESERVE, START, _haus, _ledger, _row, _run  # noqa: E402

from services.reserve_funding_ledger import ReserveFundingLedgerV1  # noqa: E402

LATE = 5  # Freigabe im Jahr 2031 (Index 5) -- nach der Faelligkeit 2028


@pytest.fixture(autouse=True)
def _valuation_date_first_of_january():
    """Auflage Abnahme 15.12.: die Szenarien rechnen ``start_year=2026`` als
    volles Jahr. Ohne gebundenen Stichtag kuerzt K-03/H285-01 (#995/#1069) das
    laufende Jahr nach der Wanduhr (z.B. 0.2778 statt 0.25)."""
    from datetime import date

    from services.valuation_clock import bound_valuation_date

    with bound_valuation_date(date(2026, 1, 1)):
        yield


def _b_late(rank=2):
    return _goal("b", "Einmalige_Ausgabe", rank=rank, amount=300_000_00, target_date="2031-06-30")


def _wealth_2028(rank=1, wealth=900_000_00, scope="Beratungsvermögen"):
    return _goal("familie", "Vermögensziel", rank=rank, wealth=wealth, target_date="2028-12-31", scope=scope)


def _floor_ledger():
    """200'000 dauerhafter Mindestbestand: nie freigegeben."""
    return ReserveFundingLedgerV1(
        horizon_years=HORIZON, reserve_needed_rappen=RESERVE, total_external_rappen=RESERVE,
        total_internal_rappen=0, tranches=(), releases=(), release_series_rappen=tuple([0] * HORIZON),
        unspent_floor_rappen=RESERVE, unreleased_need_rappen=0,
    )


def _solver(goals, goal_id, *, releases, external=0):
    """Solver-Sicht: Start ``A - E``, Freigaben im Cashflow, direkter Scope-Replay."""
    from services.optimizer.goal_liabilities import goals_to_liabilities
    from services.optimizer.objective import goal_probability_per_path
    from services.optimizer.priority_scope import PriorityScopeWealth, ScopeReplayInputs, release_mapping
    from services.optimizer.scenario_engine import N_BUCKETS, simulate_wealth_paths

    liabilities = goals_to_liabilities(goals, horizon_years=HORIZON, as_of=date(2026, 1, 1),  # Stichtag 01.01. wie die Fixture
                                       external_wealth_rappen=external)
    goal = next(liab for liab in liabilities if liab.goal_id == goal_id)
    weights = np.full(N_BUCKETS, 1.0 / N_BUCKETS, dtype=np.float64)
    return_paths = np.ones((1, HORIZON, N_BUCKETS), dtype=np.float64)
    cashflow = [0] * HORIZON
    for series in releases.values():
        cashflow = [c + s for c, s in zip(cashflow, series)]
    initial = START - RESERVE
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
    return pct, scopes.for_goal(goal)[0], goal


# ---------------------------------------------------------------------------
# (a) Ausgabenziele: Reservekonto finanziert kein Ziel mit
# ---------------------------------------------------------------------------


def test_expense_goal_before_the_release_of_a_lower_ranked_tranche():
    """«haus» 900'000 (Rang 1, 2028); die 200'000 gehoeren «b» (Rang 2, 2031).
    Solver: 800'000 < 900'000 -> 0 %. Bericht vorher: -100'000 + 200'000
    Reservekonto >= 0 -> 100 %."""
    goals = [_haus(), _b_late()]
    ledger = _ledger(year_index=LATE)
    solver_pct, _path, _liab = _solver(goals, "haus", releases={"b": list(ledger.release_series_rappen)})
    assert solver_pct == 0.0
    row = _row(_run(goals, ledger=ledger), "haus")
    assert row["success_rate_pct"] == solver_pct, row  # vorher 100
    assert row["funded_ratio_p50"] == pytest.approx(800_000 / 900_000, abs=1e-4)  # vorher 1.1111
    assert row["pessimistic_shortfall_rappen"] == 100_000_00  # vorher 0


def test_expense_goal_is_not_funded_by_the_permanent_floor():
    """200'000 Policy-Floor, nie freigegeben: «haus» 900'000 aus 800'000."""
    ledger = _floor_ledger()
    solver_pct, _path, _liab = _solver([_haus()], "haus", releases={})
    assert solver_pct == 0.0
    row = _row(_run([_haus()], ledger=ledger), "haus")
    assert row["success_rate_pct"] == solver_pct, row  # vorher 100
    assert row["funded_ratio_p50"] == pytest.approx(800_000 / 900_000, abs=1e-4)
    # Grenzfall: genau 800'000 sind gedeckt.
    assert _row(_run([_haus(amount=800_000_00)], ledger=ledger), "haus")["success_rate_pct"] == 100
    assert _solver([_haus(amount=800_000_00)], "haus", releases={})[0] == 100.0


def test_recurring_goal_paid_on_time_ignores_the_reserve_account():
    """Rente 250'000/Jahr 2026-2029 (1 Mio.) aus 800'000 + Floor 200'000:
    Solver zahlt drei Raten und 50'000 der vierten. Vorher galt der Pfad dank
    Reservekonto als nie negativ (Deckungsgrad 1.0, Erfolg 100 %)."""
    rente = _goal("rente", "Wiederkehrende_Ausgabe", rank=1, amount=250_000_00, target_date="2029-12-31")
    rente.frequency, rente.start_date = "jaehrlich", "2026-01-01"
    row = _row(_run([rente], ledger=_floor_ledger()), "rente")
    assert row["success_rate_pct"] == 0, row
    assert row["funded_ratio_p50"] == pytest.approx(800_000 / 1_000_000, abs=1e-4), row
    assert _solver([rente], "rente", releases={})[0] == 0.0


def test_own_tranche_released_at_the_due_date_still_funds_the_goal():
    """Tranche des Ziels selbst, Freigabe im Faelligkeitsjahr 2028: 800'000 +
    200'000 - 900'000 = 100'000 -> erreicht (Solver und Bericht)."""
    ledger = _ledger(destination="haus", year_index=2)
    solver_pct, _path, _liab = _solver([_haus()], "haus", releases={"haus": list(ledger.release_series_rappen)})
    row = _row(_run([_haus()], ledger=ledger), "haus")
    assert row["success_rate_pct"] == solver_pct == 100.0
    # K-01-Auflage Abnahme 15.12.: Deckungsgrad = bezahlt / faellig, voll bezahlt
    # ist genau 100 % (vorher 1'000'000 / 900'000 = 1.1111).
    assert row["funded_ratio_p50"] == pytest.approx(1.0)


# ---------------------------------------------------------------------------
# (b) Tranche eines Ziels ausserhalb des Scopes verlaesst ihn von Anfang an
# ---------------------------------------------------------------------------


def test_wealth_goal_before_the_release_of_a_lower_ranked_tranche():
    """Vermoegensziel 900'000 Ende 2028 (Rang 1), die 200'000 gehoeren «b»
    (Rang 2, Freigabe 2031). Solver: 800'000 -> 0 %. Bericht vorher 1 Mio."""
    goals = [_wealth_2028(), _b_late()]
    ledger = _ledger(year_index=LATE)
    solver_pct, path, liability = _solver(goals, "familie", releases={"b": list(ledger.release_series_rappen)})
    assert solver_pct == 0.0 and int(path[liability.target_year_index]) == 800_000_00
    result = _run(goals, ledger=ledger)
    row = _row(result, "familie")
    assert row["years"] == liability.target_year_index
    assert row["success_rate_pct"] == solver_pct, row  # vorher 100
    assert row["projected_value_p50_rappen"] == 800_000_00  # vorher 1'000'000
    assert row["pessimistic_shortfall_rappen"] == 100_000_00
    # Faecher = Plan-Scope (enthaelt «b» und seine Tranche): wirtschaftlicher
    # Gesamtwert inkl. Reservekonto, unveraendert.
    assert result["target_p50_series_rappen"][3] == START
    assert result["target_p50_series_rappen"][-1] == START - 300_000_00


def test_total_wealth_goal_before_the_release_of_a_lower_ranked_tranche():
    """Gesamtvermoegen 1.5 Mio.: Rang-1-Gesamtvermoegensziel 1.4 Mio. Ende 2028
    sieht ohne die Tranche von «b» 1.3 Mio. (Solver: 800'000 gegen 900'000)."""
    goals = [_wealth_2028(wealth=1_400_000_00, scope="Gesamtvermögen"), _b_late()]
    ledger = _ledger(year_index=LATE)
    solver_pct, _path, liability = _solver(goals, "familie", releases={"b": list(ledger.release_series_rappen)},
                                           external=500_000_00)
    assert liability.target_amount_rappen == 900_000_00 and solver_pct == 0.0
    row = _row(_run(goals, ledger=ledger, total_extra=500_000_00), "familie")
    assert row["success_rate_pct"] == solver_pct, row  # vorher 100
    assert row["projected_value_p50_rappen"] == 1_300_000_00  # vorher 1'500'000


# ---------------------------------------------------------------------------
# (c) Gepinnte Differenz: Reserve im Scope ist Vermoegen des Kunden
# ---------------------------------------------------------------------------


@pytest.mark.xfail(
    strict=True,
    reason="B2 (Codex H-285/H-287): Solver misst das Vermoegensziel auf A - E ohne das Reservekonto "
    "des eigenen Scopes (0 %), der Bericht mit (100 %). Offener Defekt, kein Sollzustand; "
    "behoben in A-11 (PR #1082) -- dort faellt diese Markierung weg.",
)
def test_wealth_goal_counts_in_scope_reserve_in_solver_and_report():
    """Vermoegensziel 900'000 Ende 2028, 200'000 dauerhafter Mindestbestand.
    Bericht: 800'000 investiert + 200'000 Reservekonto = 1 Mio. -> erreicht.
    Soll: Solver und Bericht urteilen gleich. Am Stand dieses PR misst der
    Solver ``A - E`` = 800'000 -> 0 %.

    B2 (Codex H-285/H-287): frueher pinnte dieser Test die Differenz
    (Bericht 100 %, Solver 0 %) als gruenen Zustand und konservierte damit
    den Widerspruch. Jetzt behauptet er die Paritaet und ist als erwarteter
    Fehlschlag markiert (strict: wird der Solver angeglichen, ohne die
    Markierung zu entfernen, ist der Test rot)."""
    goals = [_wealth_2028()]
    ledger = _floor_ledger()
    solver_pct, path, liability = _solver(goals, "familie", releases={})
    result = _run(goals, ledger=ledger)
    row = _row(result, "familie")
    # Berichtsseite (unabhaengig vom Solver, weiterhin hart geprueft):
    assert row["success_rate_pct"] == 100
    assert row["projected_value_p50_rappen"] == START
    # IST simuliert die Reserve mit: gleiche wirtschaftliche Basis wie SOLL.
    assert _row(result, "familie", "current_goal_summaries")["projected_value_p50_rappen"] == START
    # Paritaet Solver = Bericht: Erreichung und Vermoegen im Zieljahr.
    assert solver_pct == row["success_rate_pct"]
    assert int(path[liability.target_year_index]) == row["projected_value_p50_rappen"]


def test_report_side_of_the_in_scope_reserve_case_is_checked_without_the_solver():
    """Die Berichtswerte des B2-Falls haengen nicht an der xfail-Markierung."""
    result = _run([_wealth_2028()], ledger=_floor_ledger())
    row = _row(result, "familie")
    assert row["success_rate_pct"] == 100
    assert row["projected_value_p50_rappen"] == START
    assert _row(result, "familie", "current_goal_summaries")["projected_value_p50_rappen"] == START


def test_without_external_reserve_nothing_changes():
    goals = [_haus(), _b_late(), _wealth_2028(rank=3)]
    empty = ReserveFundingLedgerV1(**{**_ledger(amount=0).__dict__, "releases": ()})
    assert _run(goals, ledger=empty, reserve=0) == _run(goals, reserve=0)


def test_reserve_account_tax_basis_is_the_same_in_target_and_current_and_in_both_engines():
    """Auflage Abnahme 15.12. (Reproducer H3): 1 Mio., davon 200'000
    dauerhaftes Reservekonto, ZH 35 bps, Rendite 0, keine Steuerschaetzung im
    Cashflow. Von Hand: Jahr 1 IST 1'000'000 x 0.9965 = 996'500.00; SOLL
    800'000 x 0.9965 - 200'000 x 0.0035 + 200'000 = 996'500.00; Jahr 2 beide
    993'012.25. Vorher SOLL 997'200.00 / 994'409.80 -- in der Pfadsimulation
    und in der deterministischen Projektion."""
    from test_a4_report_tax_parity import _contract
    from test_a8_deterministic_projection_parity import _both

    sim, _scopes, mc = _both([], contract=_contract(), ledger=_floor_ledger(), target_total=START - RESERVE)
    expected = [100_000_000, 99_650_000, 99_301_225]
    assert mc["current_p50_series_rappen"][:3] == expected
    assert mc["target_p50_series_rappen"][:3] == expected
    assert sim["current_mix_series_rappen"][:3] == expected
    assert sim["target_mix_series_rappen"][:3] == expected
    assert mc["target_p50_series_rappen"] == mc["current_p50_series_rappen"]
    assert sim["target_mix_series_rappen"] == sim["current_mix_series_rappen"] == mc["target_p50_series_rappen"]
