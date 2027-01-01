"""S-02 (CIO-Entscheid 31.12.2026): Rang r wird auf dem Pfad bewertet, auf dem
alle Zahlungen der Raenge 1..r-1 reserviert sind, auch die kuenftigen.

Befund (K3, 0 % Rendite, CHF 1 Mio.): Rang 1 = 8 x 80'000, Rang 2 = 8 x
100'000 in denselben Jahren. Ausgewiesen waren Rang 1 = 640'000 und Rang 2 =
520'000 gedeckt, zusammen 1.16 Mio. -- mehr Geld, als vorhanden ist. Richtig:
Rang 2 bekommt nur, was nach der vollen Reservierung fuer Rang 1 bleibt
(360'000).

Orakel mit Fraction, unabhaengig von der Produktfunktion:

* ``_simulate``: Scope-Pfad je Rang wie die Simulation (Wachstum nur auf
  positivem Vermoegen, dann Cashflow, dann Abfluesse der Raenge <= r).
* ``_priority_oracle`` (0 % Rendite, keine Cashflows): Rang k erhaelt
  ``max(0, Start - Summe aller Zahlungen der Raenge < k)`` und zahlt damit
  seine Raten in der Reihenfolge der Faelligkeit; gleichrangig am selben
  Datum anteilig zum Betrag.
* Invariante je Pfad (Renditen -40 % .. +40 %, Zufluesse): der Plan, der
  GENAU die ausgewiesenen Deckungen aller Raenge auszahlt, ist auf demselben
  Pfad finanzierbar -- Vermoegen plus Ertraege des Pfads reichen, er wird nie
  negativ. Ausgewiesen wird also nie mehr, als vorhanden ist.
"""
from __future__ import annotations

import random
import sys
from datetime import date
from fractions import Fraction
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from core.priority_cover import rank_group_charges  # noqa: E402


def _simulate(start, factors, cashflows, outflow):
    path = [Fraction(start)]
    for t in range(1, len(factors) + 1):
        prev = path[-1]
        grown = prev * factors[t - 1] if prev > 0 else prev
        path.append(grown + cashflows[t - 1] - outflow[t - 1])
    return path


def _case(rng: random.Random, *, flat: bool):
    horizon = rng.randint(3, 9)
    goals = []
    for index in range(rng.randint(2, 5)):
        rank = rng.randint(1, 3)
        first = rng.randint(1, horizon)
        last = rng.randint(first, horizon) if rng.random() < 0.6 else first
        amount = rng.randint(1, 60) * 1_000
        series = [amount if first <= t <= last else 0 for t in range(1, horizon + 1)]
        goals.append({"id": f"g{index}", "rank": rank, "series": series})
    start = rng.randint(0, 200) * 1_000
    if flat:
        factors = [Fraction(1)] * horizon
        cashflows = [Fraction(0)] * horizon
    else:
        factors = [Fraction(rng.randint(60, 140), 100) for _ in range(horizon)]
        cashflows = [Fraction(rng.randint(-20, 30) * 1_000) for _ in range(horizon)]
    return horizon, goals, start, factors, cashflows


def _ranks(goals):
    return sorted({goal["rank"] for goal in goals})


def _due(goals, horizon, predicate):
    return [sum(goal["series"][t] for goal in goals if predicate(goal["rank"])) for t in range(horizon)]


def _product_charges(horizon, goals, start, factors, cashflows):
    """Gruppenanlastung je Rang ueber die Produktfunktion, auf Orakel-Pfaden."""
    out = {}
    ranks = _ranks(goals)
    for position, rank in enumerate(ranks):
        le = _simulate(start, factors, cashflows, _due(goals, horizon, lambda r, k=rank: r <= k))
        lt = None
        if position:
            lt = _simulate(start, factors, cashflows, _due(goals, horizon, lambda r, k=rank: r < k))
        group = {t + 1: v for t, v in enumerate(_due(goals, horizon, lambda r, k=rank: r == k)) if v}
        higher = {t + 1: v for t, v in enumerate(_due(goals, horizon, lambda r, k=rank: r < k)) if v}
        growth = None if all(f == 1 for f in factors) else [Fraction(1)] + list(factors)
        out[rank] = rank_group_charges(le, lt, group, higher, growth=growth)
    return out


def _priority_oracle(horizon, goals, start):
    """0 % Rendite, keine Cashflows: Reservierung von Hand (siehe Modul)."""
    covered = {}
    reserved = Fraction(0)
    for rank in _ranks(goals):
        free = max(Fraction(0), Fraction(start) - reserved)
        paid_by_column = {}
        for t in range(horizon):
            due = sum(goal["series"][t] for goal in goals if goal["rank"] == rank)
            if not due:
                continue
            part = min(Fraction(due), free)
            free -= part
            paid_by_column[t + 1] = part
        covered[rank] = paid_by_column
        reserved += sum(sum(goal["series"]) for goal in goals if goal["rank"] == rank)
    return covered


def _pay_covered(horizon, goals, start, factors, cashflows, charges):
    """Pfad des Plans, der je Rang und Faelligkeit genau die Deckung zahlt."""
    paid = [Fraction(0)] * horizon
    for rank, by_column in charges.items():
        for column, charge in by_column.items():
            due = sum(g["series"][column - 1] for g in goals if g["rank"] == rank)
            paid[column - 1] += due - charge
    return _simulate(start, factors, cashflows, paid)


def test_k3_rank_two_gets_only_what_remains_after_reserving_rank_one():
    """Befund des CIO: 640'000 + 520'000 bei 1 Mio. -> neu 640'000 + 360'000."""
    horizon = 10
    goals = [{"id": "erst", "rank": 1, "series": [0, 0] + [80_000_00] * 8},
             {"id": "zweit", "rank": 2, "series": [0, 0] + [100_000_00] * 8}]
    flat = [Fraction(1)] * horizon
    charges = _product_charges(horizon, goals, 1_000_000_00, flat, [Fraction(0)] * horizon)
    assert sum(charges[1].values()) == 0
    assert sum(charges[2].values()) == 440_000_00  # bezahlt 800'000 - 440'000 = 360'000
    # Kuerzung nach Faelligkeit: die spaetesten Raten zuerst (Spalten 7..10)
    assert {c: v for c, v in charges[2].items() if v} == {6: 40_000_00, 7: 100_000_00, 8: 100_000_00,
                                                          9: 100_000_00, 10: 100_000_00}


def test_rank_two_before_rank_one_is_cut_when_rank_one_needs_the_money():
    """Rang 2 faellig VOR Rang 1: auf seinem Scope gedeckt, aber das Geld fehlt
    spaeter Rang 1 -- Rang 2 traegt den Fehlbetrag."""
    goals = [{"id": "spaet", "rank": 1, "series": [0, 0, 640]}, {"id": "frueh", "rank": 2, "series": [520, 0, 0]}]
    charges = _product_charges(3, goals, 1_000, [Fraction(1)] * 3, [Fraction(0)] * 3)
    assert charges[1] == {3: 0}
    assert charges[2] == {1: 160}  # bezahlt 360 = 1'000 - 640


def test_equal_rank_same_date_is_cut_pro_rata_and_different_dates_by_due_date():
    goals = [{"id": "a", "rank": 2, "series": [30, 0, 30]}, {"id": "hoch", "rank": 1, "series": [0, 60, 0]}]
    charges = _product_charges(3, goals, 100, [Fraction(1)] * 3, [Fraction(0)] * 3)
    assert charges[2] == {1: 0, 3: 20}  # frei 40: Rate 1 voll, Rate 3 zu 10


def test_higher_rank_shortfall_on_its_own_path_is_not_charged_to_the_lower_rank():
    """Hand: Start 100, Rang 2 zahlt 30 in Spalte 1 (bleibt 70), Ausgabe
    ausserhalb der Ziele -100 in Spalte 2, Rang 1 faellig 50 in Spalte 3.
    Auf S<2 (nur Rang 1) fehlen Rang 1 dort ohnehin 50 -- das ist nicht Folge
    von Rang 2: Rang 2 sah in Spalte 1 100 - 50 reserviert = 50 >= 30 und ist
    gedeckt (Abzug des Defizitzuwachses von S<r)."""
    lt = [100, 100, 0, -50]
    le = [100, 70, -30, -80]
    assert rank_group_charges(le, lt, {1: 30}, {3: 50}) == {1: 0}


def test_top_rank_pays_off_a_foreign_deficit_first():
    """Oberster Rang: ein Defizit, das nicht aus eigenen Raten stammt (Defizit
    schon zu Beginn, Ausgabe ausserhalb der Ziele), wird zuerst getilgt. Pfad
    dauerhaft -100 (jede Rate nur durch einen gleich hohen Zufluss gedeckt):
    vorher «bezahlt» (kein Defizitzuwachs), jetzt unbezahlt -- wie der
    bisherige Erfolg (Pfad an der Faelligkeit < 0 = nicht erreicht). Ein
    Defizit aus den eigenen, schon angelasteten Raten zaehlt nicht doppelt."""
    assert rank_group_charges([-100, -100, -100], None, {1: 30, 2: 30}) == {1: 30, 2: 30}
    assert rank_group_charges([100, -30, -100], None, {1: 130, 2: 100}) == {1: 30, 2: 70}
    # Defizit aus eigener Rate, danach Zufluss und erneut Defizit: bisherige
    # Regel (Defizitzuwachs) bleibt die Untergrenze -- konservativ.
    assert rank_group_charges([0, -30, 70, -30], None, {1: 30, 3: 100}) == {1: 30, 3: 30}


def test_back_charge_per_column_is_bounded_by_what_is_due_there():
    """Hand: eine Ausgabe ausserhalb der Ziele ist keine Reservierung (K-01:
    bezahlt bei Faelligkeit). Oberster Rang: Start 90, faellig 100 in Spalte 1
    (fehlen 10), 50 in Spalte 2 mit Ausgabe 240 -- angelastet 10 und 50, nicht
    die Ausgabe. Rang 2: 90 in Spalte 1, in Spalte 2 Rang 1 faellig 50 und
    Ausgabe 100 -- zurueckbelastet hoechstens die 50, die Rang 1 dort
    reserviert (konservativ: die Ausgabe allein haette Rang 1 schon
    aufgezehrt)."""
    assert rank_group_charges([90, -10, -300], None, {1: 100, 2: 50}) == {1: 10, 2: 50}
    assert rank_group_charges([100, 10, -140], [100, 100, -50], {1: 90}, {2: 50}) == {1: 50}


@pytest.mark.parametrize("seed", range(120))
def test_property_flat_paths_match_the_reservation_oracle(seed):
    rng = random.Random(seed)
    horizon, goals, start, factors, cashflows = _case(rng, flat=True)
    charges = _product_charges(horizon, goals, start, factors, cashflows)
    oracle = _priority_oracle(horizon, goals, start)
    for rank in _ranks(goals):
        group = {t + 1: sum(g["series"][t] for g in goals if g["rank"] == rank) for t in range(horizon)}
        for column, paid in oracle[rank].items():
            assert group[column] - charges[rank].get(column, 0) == paid, (seed, rank, column, charges, oracle)
    covered = sum(sum(paid.values()) for paid in oracle.values())
    assert covered <= start  # Invariante: nie mehr als vorhanden


@pytest.mark.parametrize("seed", range(200))
def test_property_paying_the_reported_cover_is_financeable_on_the_path(seed):
    """Renditen -40 % .. +40 %, Zufluesse >= 0: zahlt man genau die
    ausgewiesenen Deckungen, bleibt der Pfad >= 0 (Summe der Deckungen <=
    Vermoegen + Zufluesse + Ertraege des Pfads). Je Rate 0 .. Betrag; der
    oberste Rang: Defizitzuwachs, mindestens das Defizit abzueglich der
    bisher angelasteten Raten, hoechstens die Rate."""
    rng = random.Random(10_000 + seed)
    horizon, goals, start, factors, cashflows = _case(rng, flat=False)
    cashflows = [abs(value) for value in cashflows]
    charges = _product_charges(horizon, goals, start, factors, cashflows)
    for rank in _ranks(goals):
        for column, charge in charges[rank].items():
            due = sum(g["series"][column - 1] for g in goals if g["rank"] == rank)
            assert 0 <= charge <= due, (seed, rank, column)
    path = _pay_covered(horizon, goals, start, factors, cashflows, charges)
    assert min(path) >= 0, (seed, path)
    top = _ranks(goals)[0]
    le = _simulate(start, factors, cashflows, _due(goals, horizon, lambda r: r <= top))
    carried = Fraction(0)
    for column, charge in sorted(charges[top].items()):
        due = sum(g["series"][column - 1] for g in goals if g["rank"] == top)
        new = max(Fraction(0), max(Fraction(0), -le[column]) - max(Fraction(0), -le[column - 1]))
        assert charge == min(Fraction(due), max(new, max(Fraction(0), -le[column]) - carried))
        carried += charge


@pytest.mark.parametrize("seed", range(60))
def test_property_no_rank_is_cut_more_than_needed_on_flat_paths(seed):
    """Gegenprobe zur Finanzierbarkeit: 0 % Rendite, keine Cashflows -- der
    Plan mit den Deckungen endet genau bei max(0, Start - Summe aller Raten)
    (keine Kuerzung ohne Not)."""
    rng = random.Random(20_000 + seed)
    horizon, goals, start, factors, cashflows = _case(rng, flat=True)
    charges = _product_charges(horizon, goals, start, factors, cashflows)
    path = _pay_covered(horizon, goals, start, factors, cashflows, charges)
    total = sum(sum(goal["series"]) for goal in goals)
    assert path[-1] == max(0, start - total)


def test_vectorised_solver_form_equals_the_per_path_form():
    """Solver (numpy, alle Pfade) = Simulation (ein Pfad, Ganzzahlen)."""
    np = pytest.importorskip("numpy")
    rng = random.Random(7)
    cases = [_case(rng, flat=False) for _ in range(30)]
    for horizon, goals, start, factors, cashflows in cases:
        per_path = _product_charges(horizon, goals, start, factors, cashflows)
        for position, rank in enumerate(_ranks(goals)):
            le = [float(v) for v in _simulate(start, factors, cashflows, _due(goals, horizon, lambda r, k=rank: r <= k))]
            lt = None
            if position:
                lt = [float(v) for v in _simulate(start, factors, cashflows,
                                                  _due(goals, horizon, lambda r, k=rank: r < k))]
            group = {t + 1: v for t, v in enumerate(_due(goals, horizon, lambda r, k=rank: r == k)) if v}
            higher = {t + 1: v for t, v in enumerate(_due(goals, horizon, lambda r, k=rank: r < k)) if v}
            growth = np.array([[1.0]] + [[float(f)] for f in factors])
            vector = rank_group_charges(np.array([le]).T, None if lt is None else np.array([lt]).T, group, higher,
                                        growth=growth, maximum=np.maximum, minimum=np.minimum, where=np.where)
            for column, value in per_path[rank].items():
                assert float(np.asarray(vector[column]).reshape(-1)[0]) == pytest.approx(float(value), abs=1e-6)


def test_solver_entry_point_equals_the_per_path_form():
    """``priority_scope.rank_charges_on_paths`` (vorab vektorisierter
    Ueberhang, nur Pfade mit Defizit) = Simulation je Pfad: dieselbe Regel,
    dieselben Zahlen (Laufzeitpfad des Optimierers)."""
    np = pytest.importorskip("numpy")
    from types import SimpleNamespace

    from services.optimizer.priority_scope import rank_charges_on_paths

    rng = random.Random(11)
    checked = 0
    for _ in range(40):
        horizon, goals, start, factors, cashflows = _case(rng, flat=False)
        per_path = _product_charges(horizon, goals, start, factors, cashflows)
        liabilities = [SimpleNamespace(target_kind="cashflow_in_year", rank=g["rank"],
                                       liability_path_rappen=tuple(g["series"])) for g in goals]
        growth = np.array([[1.0]] + [[float(f)] for f in factors])
        for position, rank in enumerate(_ranks(goals)):
            le = np.array([[float(v) for v in _simulate(start, factors, cashflows,
                                                        _due(goals, horizon, lambda r, k=rank: r <= k))]])
            lt = None
            if position:
                lt = np.array([[float(v) for v in _simulate(start, factors, cashflows,
                                                            _due(goals, horizon, lambda r, k=rank: r < k))]])
            vector = rank_charges_on_paths(le, lt, rank, liabilities, growth=growth if position else None)
            for column, value in per_path[rank].items():
                assert float(vector[column][0]) == pytest.approx(float(value), abs=1e-6)
                checked += int(value > 0)
    assert checked > 20  # Anlastungen wirklich belegt


_ = date  # Stichtage siehe test_zielwk_recurring_goal_measurement (Produktkette)


def test_solver_publication_reserves_the_later_higher_rank_payment():
    """Solver-Kanal (publish_goal_achievability auf PriorityScopeWealth), Hand:
    Start 100, 0 % Rendite. Rang 1 faellig 80 im Jahr 3, Rang 2 faellig 50 im
    Jahr 1. Nach Reservierung der 80 bleiben 20 -> Rang 2 gedeckt 20,
    Fehlbetrag 30, Erfolg 0. Vorher (S-02 alt): gemeinsamer Pfad im Jahr 1 =
    50 >= 0 -> Rang 2 «erreicht», zusammen 130 von 100 gedeckt."""
    import numpy as np

    from test_goal_attribution_priority_replay_contracts import _goal

    from services.optimizer.goal_attribution import publish_goal_achievability
    from services.optimizer.goal_liabilities import goals_to_liabilities
    from services.optimizer.priority_scope import PriorityScopeWealth, ScopeReplayInputs
    from services.optimizer.scenario_engine import N_BUCKETS, simulate_wealth_paths

    first = _goal(goal_id="erst", amount=80, rank=1, hardness="Hart")
    first.horizon_years = 3
    second = _goal(goal_id="zweit", amount=50, rank=2, hardness="Hart")
    liabilities = goals_to_liabilities([first, second], horizon_years=3)
    joint_liability = tuple(liabilities[0].joint_liability_path_rappen)
    weights = np.full(N_BUCKETS, 1.0 / N_BUCKETS)
    returns = np.ones((50, 3, N_BUCKETS))
    joint = simulate_wealth_paths(initial_wealth_rappen=100, weights=weights, return_paths=returns,
                                  cashflow_series_rappen=[0, 0, 0], liability_path_rappen=list(joint_liability))
    scopes = PriorityScopeWealth(joint=joint, liabilities=liabilities, replay=ScopeReplayInputs(
        initial_wealth_rappen=100, weights=weights, return_paths=returns, cashflow_series_rappen=(0, 0, 0),
        joint_liability_path_rappen=joint_liability))
    rows = {row.get("goal_id"): row for row in publish_goal_achievability(joint, liabilities, 100, scope_wealth=scopes)}
    assert joint[0].tolist() == [100, 50, 50, -30]
    assert rows["erst"]["probability"] == 1.0 and rows["erst"]["shortfall_p25_rappen"] == 0
    assert rows["zweit"]["probability"] == 0.0 and rows["zweit"]["shortfall_p25_rappen"] == 30
    assert 80 + (50 - rows["zweit"]["shortfall_p25_rappen"]) <= 100  # Invariante


def test_bootstrap_subset_keeps_the_market_factor_of_the_reserved_path():
    """Gepaarter Bootstrap (``PriorityScopeWealth.subset``): die Auswahl hat
    keinen Replay-Kontext mehr. Der S-02-Bewertungspfad eines Ausgabenziels
    im gemeinsamen Scope muss vorher auf dem vollen Wuerfel (mit Marktfaktor)
    gerechnet sein, sonst rechnete die Auswahl mit 0 % Rendite. Hand: -10 %
    p.a., Start 100, Rang 2 zahlt 50 im Jahr 1, Rang 1 80 im Jahr 3.
    Ueberhang in Jahr 3 = 47.6 - 7.1 = 40.5, zurueck auf Jahr 1 mit
    G = 0.9^2 = 0.81 -> 50 (ganz); ohne Marktfaktor waeren es 40.5."""
    import numpy as np

    from test_goal_attribution_priority_replay_contracts import _goal

    from services.optimizer.goal_liabilities import goals_to_liabilities
    from services.optimizer.priority_scope import PriorityScopeWealth, ScopeReplayInputs
    from services.optimizer.scenario_engine import N_BUCKETS, simulate_wealth_paths

    first = _goal(goal_id="erst", amount=80, rank=1, hardness="Hart")
    first.horizon_years = 3
    second = _goal(goal_id="zweit", amount=50, rank=2, hardness="Hart")
    liabilities = goals_to_liabilities([first, second], horizon_years=3)
    joint_liability = tuple(liabilities[0].joint_liability_path_rappen)
    weights = np.full(N_BUCKETS, 1.0 / N_BUCKETS)
    returns = np.full((6, 3, N_BUCKETS), 0.9)
    returns[3:] = 1.0  # zweite Haelfte 0 %: Auswahl muss den Pfad treffen
    kwargs = dict(initial_wealth_rappen=100, weights=weights, return_paths=returns,
                  cashflow_series_rappen=(0, 0, 0), joint_liability_path_rappen=joint_liability)
    joint = simulate_wealth_paths(
        initial_wealth_rappen=100, weights=weights, return_paths=returns,
        cashflow_series_rappen=[0, 0, 0], liability_path_rappen=list(joint_liability))
    full = PriorityScopeWealth(joint=joint, liabilities=liabilities, replay=ScopeReplayInputs(**kwargs))
    index = np.array([0, 4, 1, 1, 5])
    subset = full.subset(index)
    zweit = next(goal for goal in liabilities if goal.goal_id == "zweit")
    assert np.array_equal(subset.for_goal(zweit), full.for_goal(zweit)[index])
    charges = full.rank_charges(zweit)
    assert min(charges[1][:3]) > 0  # -10 %-Pfade: Rang 2 ganz oder teilweise angelastet
    assert np.array_equal(subset.rank_charges(zweit)[1], charges[1][index])


def test_needed_columns_in_one_pass_equal_the_per_key_rule():
    """Laufzeit: ``_needed_columns`` (ein Durchgang) = ``_needed_column`` je
    Scope (Referenz), auch mit Gleichrang, Vermoegensziel und hoeherem Scope."""
    import numpy as np

    from test_goal_attribution_priority_replay_contracts import _goal

    from services.optimizer.goal_liabilities import goals_to_liabilities
    from services.optimizer.priority_scope import PriorityScopeWealth

    goals = []
    for goal_id, amount, rank, years in (("a", 80, 1, 3), ("b", 50, 2, 1), ("c", 40, 2, 5), ("d", 30, 4, 2)):
        goal = _goal(goal_id=goal_id, amount=amount, rank=rank, hardness="Hart")
        goal.horizon_years = years
        goals.append(goal)
    liabilities = goals_to_liabilities(goals, horizon_years=6)
    scopes = PriorityScopeWealth(joint=np.zeros((3, 7)), liabilities=liabilities)
    keys = sorted({scopes._scope_key(goal) for goal in liabilities} - {None}, key=repr) + [None]
    assert scopes._needed_columns(keys, 7) == [scopes._needed_column(key, 7) for key in keys]
    assert max(scopes._needed_columns(keys, 7)) > 0


def test_solver_entry_point_never_writes_into_the_scope_paths():
    """Ein Pfad (Vektor mit Laenge 1): die zeilenweise Rechnung arbeitet auf
    einer Kopie -- die (schreibgeschuetzten) Scope-Pfade bleiben unberuehrt."""
    np = pytest.importorskip("numpy")
    from types import SimpleNamespace

    from services.optimizer.priority_scope import rank_charges_on_paths

    le = np.array([[100.0, -20.0, -60.0, -90.0]]); lt = np.array([[100.0, 10.0, -10.0, -30.0]])
    le.setflags(write=False); lt.setflags(write=False)
    before = (le.copy(), lt.copy())
    liabilities = [SimpleNamespace(target_kind="cashflow_in_year", rank=1, liability_path_rappen=(0, 0, 30)),
                   SimpleNamespace(target_kind="cashflow_in_year", rank=2, liability_path_rappen=(30, 40, 0))]
    charges = rank_charges_on_paths(le, lt, 2, liabilities)
    assert np.array_equal(le, before[0]) and np.array_equal(lt, before[1])
    assert set(charges) == {1, 2}
