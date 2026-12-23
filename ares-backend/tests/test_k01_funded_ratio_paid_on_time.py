"""C-H283-K01-01 (Codex, H-283-Antwort §3): Deckungsgrad eines Zahlungsstroms.

Deckungsgrad = bei Faelligkeit bezahlter Betrag / faelliger Gesamtbetrag,
begrenzt auf 0..100 %. Vorher: Scope-Wert an der letzten Faelligkeit plus
eigene Zahlungen -- ein spaeter Zufluss machte aus 6 von 10 bezahlten Raten
150 % Deckung.

Szenario (Codex, deterministisch, Rendite 0): Start 500'000, Rate 100'000
jaehrlich 2026-2035, Zufluss 1'000'000 im Jahr 2035. Raten 2026-2030 aus dem
Vermoegen, 2031-2034 verpasst, 2035 aus dem Zufluss im selben Jahr -> 6/10.
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from sqlalchemy.orm import configure_mappers  # noqa: E402

from database import Base  # noqa: E402,F401
from models import allocation, clients, mandates, profiling, review, snapshots, users, wealth  # noqa: E402,F401

configure_mappers()

import services.portfolio_engine as pe  # noqa: E402
from models.allocation import CapitalMarketAssumption  # noqa: E402
from services.portfolio_engine import BUCKET_FIELDS, PortfolioSummary, _run_allocation_monte_carlo  # noqa: E402
from services.portfolio_engine_mc_simulation import _paid_on_time_rappen  # noqa: E402


@pytest.fixture(autouse=True)
def _valuation_date_first_of_january():
    """Auflage Abnahme 15.12.: die Szenarien rechnen ``start_year=2026`` als
    volles Jahr. Ohne gebundenen Stichtag kuerzt K-03/H285-01 (#995/#1069) das
    laufende Jahr nach der Wanduhr (z.B. 0.2778 statt 0.25)."""
    from datetime import date

    from services.valuation_clock import bound_valuation_date

    with bound_valuation_date(date(2026, 1, 1)):
        yield


def _cma() -> CapitalMarketAssumption:
    zero = {f"{k}_{m}_bps": 0 for k in (
        "bonds_chf_ig", "bonds_fx_hedged", "equity_ch", "equity_intl",
        "real_estate_ch", "alternatives_gold", "liquidity") for m in ("return", "vol")}
    return CapitalMarketAssumption(
        id="cma-k01", assumption_set_name="K01", version=1, valid_from="2026-01-01", is_current=1,
        correlation_matrix_json="", sub_asset_class_assumptions_json="",
        created_by="test", created_at="2026-01-01T00:00:00.000Z", updated_at="2026-01-01T00:00:00.000Z", **zero,
    )


def _stream(goal_id: str, amount: int, *, rank: int = 1, start="2026-01-01", end="2035-12-31"):
    return SimpleNamespace(
        id=goal_id, label=goal_id, goal_type="Wiederkehrende_Ausgabe", goal_family="Cashflow",
        goal_scope="Beratungsvermoegen", rank=rank, weight_bps=10_000, hardness="Primaer",
        value_mode="nominal", probability_pct=None, target_amount_rappen=amount,
        target_wealth_rappen=0, target_return_bps=0, frequency="jaehrlich",
        start_date=start, target_date=end, horizon_years=None, is_ongoing=0,
    )


def _summaries(goals, *, start: int, cashflows: list[int]) -> dict:
    summary = PortfolioSummary(
        amounts_rappen={key: (start if key == "liquidity" else 0) for key in BUCKET_FIELDS}, total_rappen=start,
    )
    original = pe._monte_carlo_simulations
    pe._monte_carlo_simulations = lambda prefs: 20
    try:
        result = _run_allocation_monte_carlo(
            advisory_summary=summary, cashflow_projection_series_rappen=cashflows,
            goal_inflation_series_bps=[0] * len(cashflows),
            targets={key: (10_000 if key == "liquidity" else 0) for key in BUCKET_FIELDS},
            minimums={key: 0 for key in BUCKET_FIELDS}, maximums={key: 10_000 for key in BUCKET_FIELDS},
            cma=_cma(), goals=goals, advisory_wealth_rappen=start, total_wealth_rappen=start,
            policy=None, mandate_id="m-k01", simulation_prefs={"transactionCostBps": 0, "rebalanceMode": "calendar"},
            start_year=2026, target_total_rappen=start,
        )
    finally:
        pe._monte_carlo_simulations = original
    return {row["goal_id"]: row for row in result["goal_summaries"]}


def test_late_inflow_does_not_heal_missed_installments():
    row = _summaries([_stream("late", 10_000_000)], start=50_000_000,
                     cashflows=[0] * 9 + [100_000_000])["late"]
    assert row["success_rate_pct"] == 0
    assert row["funded_ratio_p50"] == pytest.approx(0.60, abs=0.001), row  # vorher 1.50


def test_fully_paid_stream_is_exactly_one_hundred_percent_not_more():
    row = _summaries([_stream("rich", 10_000_000)], start=500_000_000, cashflows=[0] * 10)["rich"]
    assert row["success_rate_pct"] == 100
    assert row["funded_ratio_p50"] == pytest.approx(1.0)  # vorher (Rest + Raten) / Raten > 1


def test_partially_paid_installment_counts_the_paid_part():
    # 250'000 Start, 100'000/Jahr: 2026, 2027 voll, 2028 nur 50'000, danach nichts.
    row = _summaries([_stream("part", 10_000_000)], start=25_000_000, cashflows=[0] * 10)["part"]
    assert row["funded_ratio_p50"] == pytest.approx(0.25, abs=0.001), row


def test_equal_rank_streams_share_a_shortfall_and_higher_rank_goes_first():
    # Gleichrang: zwei Raten je 100'000, 300'000 Start -> 2026 beide, 2027 je die Haelfte.
    rows = _summaries([_stream("a", 10_000_000, end="2027-12-31"), _stream("b", 10_000_000, end="2027-12-31")],
                      start=30_000_000, cashflows=[0] * 2)
    assert rows["a"]["funded_ratio_p50"] == pytest.approx(0.75, abs=0.001), rows["a"]
    assert rows["b"]["funded_ratio_p50"] == pytest.approx(0.75, abs=0.001), rows["b"]
    # Rang 1 vor Rang 2: Rang 1 voll, Rang 2 traegt den Fehlbetrag (2027 nichts).
    rows = _summaries([_stream("first", 10_000_000, rank=1, end="2027-12-31"),
                       _stream("second", 10_000_000, rank=2, end="2027-12-31")],
                      start=30_000_000, cashflows=[0] * 2)
    assert rows["first"]["funded_ratio_p50"] == pytest.approx(1.0)
    assert rows["second"]["funded_ratio_p50"] == pytest.approx(0.50, abs=0.001), rows["second"]


def test_helper_never_exceeds_own_due_or_goes_negative():
    plan = {"own_by_column": {1: 100, 2: 100}, "rank_by_column": {1: 100, 2: 100}}
    columns = [[0], [-500], [-50]]  # Defizit groesser als die Rate, dann teilweise getilgt
    assert _paid_on_time_rappen(plan, columns, 0) == 100  # Spalte 1: 0 bezahlt, Spalte 2: Tilgung = 100 bezahlt


# ---------------------------------------------------------------------------
# S-02 (Codex H-284 / H-287): Rappen bei gleichem Rang nur einmal verteilen.
# ---------------------------------------------------------------------------
from services.portfolio_engine_mc_simulation import (  # noqa: E402
    _allocate_rank_unpaid_rappen,
    _goal_scope_outflow_plan,
)


def _group_paid(goals, *, deficit: int, order=None) -> dict[str, int]:
    """Bezahlter Betrag je Ziel einer Gleichrang-Gruppe im Jahr 2026, wenn der
    Scope-Pfad nach der Faelligkeit ``deficit`` Rappen im Minus steht."""
    ordered = list(goals) if order is None else [goals[i] for i in order]
    _scopes, plan, *_excluded = _goal_scope_outflow_plan(  # A-7: dritter Rueckgabewert
        ordered, start_year=2026, horizon_years=1, inflation_series_bps=[0],
    )
    columns = [[0], [-deficit]]
    return {goal.id: _paid_on_time_rappen(plan[goal.id], columns, 0) for goal in goals}


@pytest.mark.parametrize(
    "due, deficit",
    [
        (1, 1),        # Codex: 2 x 1 Rp, 1 Rp fehlt -> vorher 2 Rp bezahlt bei 1 Rp verfuegbar
        (10_001, 1),   # Codex: 2 x 10'001 Rp, 1 Rp fehlt -> vorher 1 Rp zu viel bezahlt
        (10_001, 3),
        (100, 50),     # Kontrolle: glatt teilbar
        (100, 200),    # Fehlbetrag = ganze Gruppe
        (100, 999),    # Fehlbetrag groesser als die Gruppe (hoeherer Rang betroffen)
    ],
)
def test_equal_rank_payments_sum_to_the_amount_actually_available(due, deficit):
    goals = [_stream("a", due, end="2026-12-31"), _stream("b", due, end="2026-12-31")]
    paid = _group_paid(goals, deficit=deficit)
    available = max(0, 2 * due - deficit)
    assert sum(paid.values()) == available, (paid, available)
    assert all(0 <= value <= due for value in paid.values()), paid


def test_equal_rank_single_rappen_goes_to_exactly_one_goal_independent_of_input_order():
    goals = [_stream("a", 1, end="2026-12-31"), _stream("b", 1, end="2026-12-31")]
    forward = _group_paid(goals, deficit=1)
    backward = _group_paid(goals, deficit=1, order=[1, 0])
    assert forward == backward  # stabile Restverteilung
    assert sorted(forward.values()) == [0, 1], forward
    # Gleichstand: das spaetere Ziel (hoeherer Schluessel) traegt den Restrappen.
    assert forward == {"a": 1, "b": 0}


def test_equal_rank_three_unequal_goals_conserve_every_rappen_in_any_order():
    import itertools

    dues = {"x": 3, "y": 10_001, "z": 77_777}
    goals = [_stream(name, due, end="2026-12-31") for name, due in dues.items()]
    for deficit in (1, 2, 5, 9_999, 44_444, 87_780, 87_781):
        reference = _group_paid(goals, deficit=deficit)
        assert sum(reference.values()) == sum(dues.values()) - deficit, (deficit, reference)
        for name, value in reference.items():
            assert 0 <= value <= dues[name]
            # hoechstens 1 Rp neben dem exakten proportionalen Anteil
            exact_unpaid = deficit * dues[name] / sum(dues.values())
            assert abs((dues[name] - value) - exact_unpaid) < 1, (deficit, name, value)
        for order in itertools.permutations(range(3)):
            assert _group_paid(goals, deficit=deficit, order=list(order)) == reference


def test_allocation_helper_invariants_exhaustive_small_cases():
    for due_a in range(0, 6):
        for due_b in range(0, 6):
            for due_c in range(0, 4):
                members = [((0, 1, "1"), due_a), ((0, 2, "2"), due_b), ((0, 10, "10"), due_c)]
                group = due_a + due_b + due_c
                for unpaid in range(0, group + 3):
                    shares = _allocate_rank_unpaid_rappen(unpaid, members)
                    assert sum(shares.values()) == min(unpaid, group)
                    for key, due in members:
                        assert 0 <= shares[key] <= due
                    assert shares == _allocate_rank_unpaid_rappen(unpaid, list(reversed(members)))


def test_numeric_goal_ids_break_ties_numerically_not_lexically():
    # IDs 2 und 10: numerisch ist 10 das spaetere Ziel und traegt den Restrappen.
    shares = _allocate_rank_unpaid_rappen(1, [((0, 2, "2"), 1), ((0, 10, "10"), 1)])
    assert shares == {(0, 2, "2"): 0, (0, 10, "10"): 1}


def test_shared_rank_without_member_list_fails_closed():
    plan = {"own_by_column": {1: 1}, "rank_by_column": {1: 2}}
    with pytest.raises(ValueError):
        _paid_on_time_rappen(plan, [[0], [-1]], 0)


def test_equal_rank_report_rows_conserve_the_single_missing_rappen():
    # Durch die Berichtssimulation: 2 x 10'001 Rp faellig 2026, Start 20'001 Rp.
    rows = _summaries(
        [_stream("a", 10_001, end="2026-12-31"), _stream("b", 10_001, end="2026-12-31")],
        start=20_001, cashflows=[0],
    )
    shortfalls = sorted(int(rows[name]["pessimistic_shortfall_rappen"]) for name in ("a", "b"))
    assert shortfalls == [0, 1], rows
