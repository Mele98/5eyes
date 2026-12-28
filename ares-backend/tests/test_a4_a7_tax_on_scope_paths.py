"""Integration A-4 x A-6/A-7 (H-283): Steuervertrag auf allen Scope-Pfaden.

A-4 zieht die dynamische Vermoegenssteuer je Pfadjahr nach dem Wachstum und
vor dem Cashflow ab (``ReportWealthTaxContract``). A-6/A-7 fuehren die
Prioritaets-Scope-Pfade fuer Vermoegensziele, den Gesamtvermoegens-Faecher und
die Reserve-Freigaben ein. Zusammen muss gelten: JEDE Pfadfamilie traegt die
Steuer -- auch die Gesamtvermoegens-Scope-Pfade (Betrag ihres Beratungs-Scope-
Pfads, Regel der Gesamtpfade aus A-4) --, die ersetzte statische Scheibe wird
auf keinem Pfad doppelt gezaehlt, und ohne Steuervertrag bleibt alles
bitidentisch.

Nachrechnung (CH-ZH pauschal 35 bps, 0 % Rendite/Vola, 1 Mio. Liquiditaet,
Ausgabe 600'000 im Jahr 2028 Rang 1, Vermoegensziel Ende 2035 Rang 2):

    Ende 2026   1'000'000.00 * 0.9965             =   996'500.00
    Ende 2027     996'500.00 * 0.9965             =   993'012.25
    Ende 2028     993'012.25 * 0.9965 - 600'000   =   389'536.71
    Ende 2035     389'536.71 * 0.9965^7           =   380'092.68

Ohne Steuer bleiben 400'000. Ein Vermoegensziel von 390'000 ist also ohne
Steuer zu 100 % und nach Steuer zu 0 % erreicht (Deckungsgrad
380'092.68 / 390'000 = 0.9746).
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from test_a4_report_tax_parity import _contract  # noqa: E402
from test_a6_wealth_goal_priority_scope import _family, _house, _row  # noqa: E402
from test_a7_scope_reserve_releases import _b, _haus, _ledger  # noqa: E402
from test_k01_goal_success_with_outflows import _cma  # noqa: E402

import services.portfolio_engine as pe  # noqa: E402
from services.portfolio_engine import BUCKET_FIELDS, PortfolioSummary, _run_allocation_monte_carlo  # noqa: E402

START = 1_000_000_00
HORIZON = 10
RATE = 0.0035
WEALTH_TARGET = 390_000_00


def _hand_path(start=START, *, outflow_column=3, outflow=600_000_00, cashflow=0) -> list[int]:
    """Pfad von Hand: je Jahr Steuer (auf Rappen gerundet), dann Cashflow und
    im Faelligkeitsjahr der Abfluss."""
    out, value = [start], start
    for column in range(1, HORIZON + 1):
        if value > 0:
            value = int(round(value * (1 - RATE)))
        value += cashflow - (outflow if column == outflow_column else 0)
        out.append(value)
    return out


def _run(goals, *, contract=None, cashflows=None, total_extra=None, ledger=None, target_total=START, sims=20):
    summary = PortfolioSummary(
        amounts_rappen={key: (START if key == "liquidity" else 0) for key in BUCKET_FIELDS}, total_rappen=START,
    )
    kwargs = {}
    if total_extra is not None:
        total = START + total_extra
        kwargs["total_summary"] = PortfolioSummary(
            amounts_rappen={key: (total if key == "liquidity" else 0) for key in BUCKET_FIELDS}, total_rappen=total,
        )
        kwargs["total_liabilities_rappen"] = 0
    if contract is not None:
        kwargs["wealth_tax_contract"] = contract
    if ledger is not None:
        kwargs["reserve_ledger"] = ledger
    cashflows = list(cashflows if cashflows is not None else [0] * HORIZON)
    original = pe._monte_carlo_simulations
    pe._monte_carlo_simulations = lambda prefs: sims
    try:
        return _run_allocation_monte_carlo(
            advisory_summary=summary, cashflow_projection_series_rappen=cashflows,
            goal_inflation_series_bps=[0] * HORIZON,
            targets={key: (10_000 if key == "liquidity" else 0) for key in BUCKET_FIELDS},
            minimums={key: 0 for key in BUCKET_FIELDS}, maximums={key: 10_000 for key in BUCKET_FIELDS},
            cma=_cma(), goals=list(goals), advisory_wealth_rappen=START,
            total_wealth_rappen=START + (total_extra or 0), policy=None, mandate_id="m-a4a7",
            simulation_prefs={"transactionCostBps": 0, "rebalanceMode": "calendar"},
            start_year=2026, target_total_rappen=target_total, **kwargs,
        )
    finally:
        pe._monte_carlo_simulations = original


def test_hand_calculation_matches_the_docstring():
    path = _hand_path()
    assert path[1] == 996_500_00
    assert path[2] == 993_012_25
    assert path[3] == 389_536_71
    assert path[10] == pytest.approx(380_092_68, abs=5)
    assert path[10] == pytest.approx((START * (1 - RATE) ** 3 - 600_000_00) * (1 - RATE) ** 7, abs=5)


def test_wealth_goal_rank_2_is_judged_after_tax_and_higher_ranked_outflow():
    goals = [_family(wealth=WEALTH_TARGET), _house()]
    hand = _hand_path()

    untaxed = _run(goals)
    for key in ("goal_summaries", "current_goal_summaries"):
        row = _row(untaxed, key=key)
        assert row["success_rate_pct"] == 100, (key, row)
        assert row["projected_value_p50_rappen"] == 400_000_00

    taxed = _run(goals, contract=_contract())
    for key in ("goal_summaries", "current_goal_summaries"):
        row = _row(taxed, key=key)
        assert row["years"] == 10
        assert row["success_rate_pct"] == 0, (key, row)
        assert row["projected_value_p50_rappen"] == hand[10]
        assert row["funded_ratio_p50"] == pytest.approx(hand[10] / WEALTH_TARGET, abs=1e-4)
        assert row["funded_ratio_p50"] == pytest.approx(0.9746, abs=1e-4)
        assert row["pessimistic_shortfall_rappen"] == WEALTH_TARGET - hand[10]
    # Das vorrangige Ausgabenziel bleibt gedeckt (993'012.25 * 0.9965 > 600'000).
    assert _row(taxed, "haus")["success_rate_pct"] == 100
    # Der Faecher (Plan-Scope, A-3) ist derselbe Pfad.
    for side in ("target", "current"):
        assert taxed[f"{side}_p50_series_rappen"] == hand, side


def test_boundary_wealth_goal_exactly_at_the_after_tax_value():
    hand = _hand_path()
    met = _row(_run([_family(wealth=hand[10]), _house()], contract=_contract()))
    assert met["success_rate_pct"] == 100
    assert met["funded_ratio_p50"] == pytest.approx(1.0)
    missed = _row(_run([_family(wealth=hand[10] + 1), _house()], contract=_contract()))
    assert missed["success_rate_pct"] == 0


def test_wealth_goal_rank_1_ignores_the_outflow_but_not_the_tax():
    """Vermoegensziel vorrangig: Hauptpfad ohne den Abfluss, aber nach Steuer
    (965'546.13 statt 1 Mio.)."""
    after_tax = _hand_path(outflow=0)[10]
    assert after_tax == 96_554_613
    row = _row(_run([_family(rank=1, wealth=970_000_00), _house(rank=2)], contract=_contract()))
    assert row["projected_value_p50_rappen"] == after_tax
    assert row["success_rate_pct"] == 0
    assert _row(_run([_family(rank=1, wealth=970_000_00), _house(rank=2)]))["success_rate_pct"] == 100


def test_total_wealth_scope_paths_carry_the_tax_of_their_advisory_scope_path():
    """Gesamtvermoegen 1.5 Mio. (0.5 Mio. ausserhalb der Beratung, ohne eigene
    Steuer im Pfad): Gesamt-Scope-Pfad = 0.5 Mio. + Beratungs-Scope-Pfad, also
    1.5 Mio. - 600'000 - Steuern des Beratungs-Scope-Pfads. Vor der Integration
    liefen die Gesamt-Scope-Pfade (A-6) ganz ohne Steuer: 900'000."""
    hand = _hand_path()
    extra = 500_000_00
    goals = [_family(wealth=890_000_00, scope="Gesamtvermögen"), _house()]
    untaxed = _run(goals, total_extra=extra)
    assert _row(untaxed)["projected_value_p50_rappen"] == 900_000_00
    assert _row(untaxed)["success_rate_pct"] == 100
    taxed = _run(goals, total_extra=extra, contract=_contract())
    for key in ("goal_summaries", "current_goal_summaries"):
        row = _row(taxed, key=key)
        assert row["projected_value_p50_rappen"] == pytest.approx(extra + hand[10], abs=10), (key, row)
        assert row["success_rate_pct"] == 0, (key, row)
        assert row["funded_ratio_p50"] == pytest.approx((extra + hand[10]) / 890_000_00, abs=1e-4)
    for side in ("target", "current"):
        series = taxed[f"total_{side}_p50_series_rappen"]
        for column in range(HORIZON + 1):
            assert series[column] == pytest.approx(extra + hand[column], abs=10), (side, column)


def test_replaced_static_slice_is_not_double_counted_on_scope_paths():
    """Die statische Steuerschaetzung (-3'500/Jahr) steht im Cashflow und wird
    vom dynamischen Abzug ersetzt: Scope-Pfade (Beratung und Gesamtvermoegen)
    duerfen sie nicht zusaetzlich abziehen."""
    hand = _hand_path()
    static = [-350_000] * HORIZON
    goals = [_family(wealth=WEALTH_TARGET), _house()]
    contract = _contract(target_slice=static, current_slice=static)
    taxed = _run(goals, cashflows=static, contract=contract, total_extra=500_000_00)
    assert taxed["target_p50_series_rappen"] == hand
    assert taxed["current_p50_series_rappen"] == hand
    assert _row(taxed)["projected_value_p50_rappen"] == hand[10]
    for side in ("target", "current"):
        assert taxed[f"total_{side}_p50_series_rappen"][10] == pytest.approx(500_000_00 + hand[10], abs=10)
    # Gegenprobe: ohne die Ersetzung laege der Pfad um die Scheibe tiefer.
    double = _run(goals, cashflows=static, contract=_contract())
    assert double["target_p50_series_rappen"][10] < hand[10] - 3_000_000


def test_a7_scope_without_lower_ranked_release_is_taxed_too():
    """A-7-Fall mit Steuer: 1 Mio., davon 200'000 externe Reserve fuer Ziel b
    (Rang 2, Freigabe 2027). Der Scope von «haus» (Rang 1, 2028) erhaelt die
    Freigabe nicht: SOLL 800'000 * 0.9965^3 = 791'629.37 vor dem Abfluss."""
    ledger = _ledger()
    result = _run([_haus(amount=790_000_00), _b()], ledger=ledger, contract=_contract(),
                  target_total=START - 200_000_00)
    value = 800_000_00
    for _ in range(3):
        value = int(round(value * (1 - RATE)))
    assert value == pytest.approx(791_629_37, abs=3)
    row = _row(result, "haus")
    assert row["success_rate_pct"] == 100
    tight = _run([_haus(amount=792_000_00), _b()], ledger=ledger, contract=_contract(),
                 target_total=START - 200_000_00)
    assert _row(tight, "haus")["success_rate_pct"] == 0
    # ohne Steuer reichen die 800'000
    assert _row(_run([_haus(amount=792_000_00), _b()], ledger=ledger,
                     target_total=START - 200_000_00), "haus")["success_rate_pct"] == 100


def test_without_contract_scope_paths_are_bit_identical():
    goals = [_family(wealth=WEALTH_TARGET, scope="Gesamtvermögen"), _house()]
    assert _run(goals, total_extra=500_000_00) == _run(goals, total_extra=500_000_00, contract=None)
