"""A-8 (H-283): deterministische Projektion auf dem Vertrag der Pfadsimulation.

Befund: Die sichtbare Hauptlinie (``simulation.target_mix_series_rappen``,
``current_mix_*``, ``total_mix_*``, Bandlinien) und die deterministische
Zielanalyse (``_build_goal_analysis``) rechneten ohne Zielabfluesse und ohne
die dynamische Steuer. Seit A-3/A-4/A-6/A-7 traegt der Faecher beides -- die
Hauptlinie widersprach dem Faecher, den sie erklaeren soll (Demo-Fall: Linie
endet bei +6.8 Mio., Median des Faechers bei -3.1 Mio.).

Vertrag jetzt: Hauptpfad = Pfad der Berichtssimulation ohne Volatilitaet
(Plan-Scope-Abfluesse, Scope-Freigaben, Steuervertrag). Bei 0 % Volatilitaet
sind Hauptlinie und Median des Faechers deshalb Rappen fuer Rappen gleich.

Nachrechnung (1 Mio. Liquiditaet, 0 % Rendite, Ausgabe 600'000 im Jahr 2028
Rang 1, CH-ZH 35 bps): siehe test_a4_a7_tax_on_scope_paths -- Ende 2035
380'092.68 mit Steuer, 400'000 ohne.
"""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from test_a4_a7_tax_on_scope_paths import HORIZON, START, _hand_path  # noqa: E402
from test_a4_report_tax_parity import _contract  # noqa: E402
from test_a6_wealth_goal_priority_scope import _family, _goal, _house  # noqa: E402
from test_a7_scope_reserve_releases import _b, _haus, _ledger  # noqa: E402
from test_k01_goal_success_with_outflows import _cma as _k01_cma  # noqa: E402

import services.portfolio_engine as pe  # noqa: E402
from services.portfolio_engine import BUCKET_FIELDS, PortfolioSummary, _run_allocation_monte_carlo  # noqa: E402
from services.portfolio_engine_mc_simulation import (  # noqa: E402
    _build_simulation_payload,
    build_deterministic_projection,
)
from services.portfolio_engine_payload import _build_goal_analysis  # noqa: E402
from services.valuation_clock import bound_valuation_date  # noqa: E402

PREFS = {"transactionCostBps": 0, "rebalanceMode": "calendar"}


def _cma(bonds_return_bps: int = 0):
    """0 % Volatilitaet; Inflationspfad 0 (die deterministische Projektion
    verlangt einen freigegebenen Pfad)."""
    cma = _k01_cma()
    cma.bonds_chf_ig_return_bps = cma.bonds_fx_hedged_return_bps = bonds_return_bps
    cma.inflation_path_json = '{"2026": 0}'
    return cma

PAIRS = (
    ("target_mix_series_rappen", "target_p50_series_rappen"),
    ("current_mix_series_rappen", "current_p50_series_rappen"),
    ("total_mix_target_series_rappen", "total_target_p50_series_rappen"),
    ("total_mix_current_series_rappen", "total_current_p50_series_rappen"),
)


def _inputs(*, bucket="liquidity", cma=None, cashflows=None, total_extra=None, target_total=START):
    summary = PortfolioSummary(
        amounts_rappen={key: (START if key == bucket else 0) for key in BUCKET_FIELDS}, total_rappen=START,
    )
    kwargs = dict(
        advisory_summary=summary,
        cashflow_projection_series_rappen=list(cashflows if cashflows is not None else [0] * HORIZON),
        targets={key: (10_000 if key == bucket else 0) for key in BUCKET_FIELDS},
        minimums={key: 0 for key in BUCKET_FIELDS}, maximums={key: 10_000 for key in BUCKET_FIELDS},
        cma=cma or _cma(), simulation_prefs=PREFS, start_year=2026, target_total_rappen=target_total,
    )
    if total_extra is not None:
        total = START + total_extra
        kwargs["total_summary"] = PortfolioSummary(
            amounts_rappen={key: (total if key == bucket else 0) for key in BUCKET_FIELDS}, total_rappen=total,
        )
        kwargs["total_liabilities_rappen"] = 0
    return kwargs


def _both(goals, *, contract=None, ledger=None, sims=20, **inputs):
    """(deterministisches Payload, Scope-Projektion, Monte Carlo) auf denselben Eingaben."""
    kwargs = _inputs(**inputs)
    simulation, scopes = build_deterministic_projection(
        **kwargs, goals=list(goals), goal_inflation_series_bps=[0] * HORIZON,
        wealth_tax_contract=contract, reserve_ledger=ledger,
    )
    original = pe._monte_carlo_simulations
    pe._monte_carlo_simulations = lambda prefs: sims
    try:
        monte_carlo = _run_allocation_monte_carlo(
            **kwargs, goals=list(goals), goal_inflation_series_bps=[0] * HORIZON,
            advisory_wealth_rappen=START, total_wealth_rappen=START + (inputs.get("total_extra") or 0),
            policy=None, mandate_id="m-a8", wealth_tax_contract=contract, reserve_ledger=ledger,
        )
    finally:
        pe._monte_carlo_simulations = original
    return simulation, scopes, monte_carlo


GOALS = [_family(wealth=390_000_00), _house()]


def test_main_line_carries_the_goal_outflows_like_the_fan():
    simulation, _scopes, mc = _both(GOALS, total_extra=500_000_00)
    target = simulation["target_mix_series_rappen"]
    assert target[2] == START and target[3] == 400_000_00 and target[-1] == 400_000_00  # vorher 1 Mio. konstant
    assert simulation["total_mix_target_series_rappen"][-1] == 900_000_00  # vorher 1.5 Mio.
    for det_key, mc_key in PAIRS:
        assert simulation[det_key] == mc[mc_key], det_key
    for key in ("downside_series_rappen", "upside_series_rappen", "real_target_series_rappen"):
        assert simulation[key][3] == 400_000_00, key
    assert simulation["goal_outflow_series_rappen"] == [0, 0, 600_000_00] + [0] * 7
    assert simulation["projection_basis"] == "plan_scope_goal_outflows_v1"


def test_main_line_carries_the_tax_contract_like_the_fan():
    hand = _hand_path()
    simulation, _scopes, mc = _both(GOALS, contract=_contract(), total_extra=500_000_00)
    assert simulation["target_mix_series_rappen"] == hand
    assert simulation["current_mix_series_rappen"] == hand
    assert hand[10] == pytest.approx(380_092_68, abs=5)
    for det_key, mc_key in PAIRS:
        assert simulation[det_key] == mc[mc_key], det_key
    # Gesamtpfad traegt den Steuerbetrag des Beratungs-Pfads.
    assert simulation["total_mix_target_series_rappen"][10] == pytest.approx(500_000_00 + hand[10], abs=10)
    assert simulation["projection_basis"] == "plan_scope_goal_outflows_v1_after_wealth_tax"


def test_replaced_static_slice_is_not_double_counted_on_the_main_line():
    static = [-350_000] * HORIZON
    contract = _contract(target_slice=static, current_slice=static)
    simulation, _scopes, mc = _both(GOALS, contract=contract, cashflows=static, total_extra=500_000_00)
    assert simulation["target_mix_series_rappen"] == _hand_path()
    for det_key, mc_key in PAIRS:
        assert simulation[det_key] == mc[mc_key], det_key


def test_zero_vol_growth_with_tax_and_cashflows_matches_the_fan_median():
    """Bonds 2 % ohne Volatilitaet, -20'000/Jahr, Steuer, Ausgabe 2028."""
    simulation, _scopes, mc = _both(
        GOALS, contract=_contract(), bucket="bonds", cma=_cma(200), cashflows=[-2_000_000] * HORIZON,
        total_extra=500_000_00,
    )
    for det_key, mc_key in PAIRS:
        for year in range(HORIZON + 1):
            assert simulation[det_key][year] == pytest.approx(mc[mc_key][year], abs=20), (det_key, year)
    assert simulation["target_mix_series_rappen"][-1] < 400_000_00 * 1.02 ** 7


def test_a7_main_line_uses_the_releases_of_the_plan_scope():
    """A-7-Fall: Plan-Scope enthaelt beide Ziele, also alle Freigaben; Linie = Faecher."""
    simulation, _scopes, mc = _both([_haus(amount=700_000_00), _b()], ledger=_ledger(),
                                    target_total=START - 200_000_00)
    assert simulation["target_mix_series_rappen"] == mc["target_p50_series_rappen"]
    assert simulation["target_mix_series_rappen"][-1] == 0  # 1 Mio. - 300'000 - 700'000


def test_bands_mode_rebalances_a_zero_band_bucket_like_the_fan(monkeypatch):
    """Auflage Abnahme 15.12. (Hinweis H8): Bandbreiten-Rebalancing,
    Obligationen 2 % (Volatilitaet 0), Liquiditaet Band 0/0, Zufluss
    100'000/Jahr. Der Zufluss landet in der Liquiditaet; Band 0/0 mit Bestand
    ist verletzt (``core/band_rule``), also wird wie in der Pfadsimulation
    zurueck auf 100 % Obligationen gestellt.
    Von Hand: W1 = 1'000'000 x 1.02 + 100'000 = 1'120'000;
              W2 = 1'120'000 x 1.02 + 100'000 = 1'242'400.
    Vorher blieb der Zufluss unverzinst liegen: 1'000'000 x 1.02^2 + 200'000
    = 1'240'400, nach 10 Jahren 2'218 statt 2'313 Tausend."""
    monkeypatch.setitem(PREFS, "rebalanceMode", "bands")
    kwargs = _inputs(bucket="bonds", cma=_cma(200), cashflows=[100_000_00] * HORIZON)
    kwargs["maximums"] = {key: (10_000 if key == "bonds" else 0) for key in BUCKET_FIELDS}
    sim, _ = build_deterministic_projection(**kwargs, goals=[], goal_inflation_series_bps=[0] * HORIZON)
    monkeypatch.setattr(pe, "_monte_carlo_simulations", lambda prefs: 20)
    mc = _run_allocation_monte_carlo(
        **kwargs, goals=[], goal_inflation_series_bps=[0] * HORIZON,
        advisory_wealth_rappen=START, total_wealth_rappen=START, policy=None, mandate_id="m-a8",
    )
    assert sim["target_mix_series_rappen"][:3] == [100_000_000, 112_000_000, 124_240_000]
    assert sim["target_mix_series_rappen"] == mc["target_p50_series_rappen"]


def test_without_expense_goals_and_tax_nothing_changes():
    kwargs = _inputs(bucket="bonds", cma=_cma(200), cashflows=[1_000_000] * HORIZON, total_extra=500_000_00)
    legacy = _build_simulation_payload(**kwargs)
    with_wealth_goal = _build_simulation_payload(
        **kwargs, goals=[_family(rank=1)], goal_inflation_series_bps=[0] * HORIZON,
    )
    assert with_wealth_goal == legacy
    assert legacy["goal_outflow_series_rappen"] == [0] * HORIZON
    # 2 % p. a. plus 10'000 je Jahr, von Hand:
    value = START
    for _ in range(HORIZON):
        value = int(round(value * 1.02)) + 1_000_000
    assert legacy["target_mix_series_rappen"][-1] == value


# ---------------------------------------------------------------------------
# Deterministische Zielanalyse auf dem Prioritaets-Scope
# ---------------------------------------------------------------------------


# int4d: fester Stichtag im Jahr der Projektion (start_year=2026). Vorher las
# _build_goal_analysis den Zielhorizont ueber calendar_years_until von der Wanduhr:
# ab dem 31.12.2026 ist der 31.12.2035 ein exakter Jahrestag (9 statt 10 Jahre),
# der Test war ab diesem Tag rot (CI 52869966456, Shard 1).
STICHTAG = date(2026, 10, 18)


def _analysis(goals, *, contract=None, total_extra=None):
    with bound_valuation_date(STICHTAG):
        return _analysis_unbound(goals, contract=contract, total_extra=total_extra)


def _analysis_unbound(goals, *, contract=None, total_extra=None):
    kwargs = _inputs(total_extra=total_extra)
    _simulation, scopes = build_deterministic_projection(
        **kwargs, goals=list(goals), goal_inflation_series_bps=[0] * HORIZON, wealth_tax_contract=contract,
    )
    rows = _build_goal_analysis(
        goals=list(goals), advisory_wealth_rappen=START, total_wealth_rappen=START + (total_extra or 0),
        cashflow_projection_series_rappen=[0] * HORIZON, inflation_series_bps=[0] * HORIZON,
        expected_return_bps=0, reserve_needed_rappen=0, policy=None, scope_projection=scopes,
    )
    return {row["goal_id"]: row for row in rows}, scopes


def test_wealth_goal_is_valued_after_higher_ranked_outflow():
    rows, _ = _analysis([_family(wealth=390_000_00), _house()])
    assert rows["familie"]["projected_value_rappen"] == 400_000_00  # vorher 1 Mio.
    swapped, _ = _analysis([_family(rank=1, wealth=390_000_00), _house(rank=2)])
    assert swapped["familie"]["projected_value_rappen"] == START


def test_wealth_goal_is_valued_after_tax_and_outflow():
    rows, _ = _analysis([_family(wealth=390_000_00), _house()], contract=_contract())
    assert rows["familie"]["projected_value_rappen"] == _hand_path()[10]
    assert rows["familie"]["achievement_score"] < 100  # 380'092.68 < 390'000


def test_expense_goal_does_not_double_count_its_own_outflow():
    """Das Ziel wird am Vermoegen VOR seiner eigenen Zahlung gemessen: 1 Mio.
    fuer 600'000 -- nicht 400'000 (Pfad nach der Zahlung)."""
    goals = [_family(wealth=390_000_00), _house()]
    rows, scopes = _analysis(goals)
    house = goals[1]
    assert scopes["target"][scopes["plan"]["haus"]["scope"]][3] == 400_000_00
    assert scopes.value(house, 3) == START
    assert scopes.value(house, 2) == START
    assert scopes.value(house, 10) == START
    assert rows["haus"]["projected_value_rappen"] == START


def test_lower_ranked_expense_goal_sees_the_higher_ranked_outflow_but_not_its_own():
    first = _goal("erst", "Einmalige_Ausgabe", rank=1, amount=600_000_00, target_date="2028-06-30")
    second = _goal("zweit", "Einmalige_Ausgabe", rank=2, amount=300_000_00, target_date="2030-06-30")
    _rows, scopes = _analysis([first, second])
    assert scopes.value(first, 10) == START  # Rang 1 sieht den Rang-2-Abfluss nicht
    assert scopes.value(second, 5) == 400_000_00  # nach «erst», vor der eigenen Zahlung
    assert scopes.value(second, 4) == 400_000_00


def test_total_scope_wealth_goal_uses_the_total_scope_path():
    rows, _ = _analysis([_family(wealth=890_000_00, scope="Gesamtvermögen"), _house()], total_extra=500_000_00)
    assert rows["familie"]["projected_value_rappen"] == 900_000_00  # vorher 1.5 Mio.
    taxed, _ = _analysis([_family(wealth=890_000_00, scope="Gesamtvermögen"), _house()],
                         total_extra=500_000_00, contract=_contract())
    assert taxed["familie"]["projected_value_rappen"] == pytest.approx(500_000_00 + _hand_path()[10], abs=10)


def test_goal_analysis_without_projection_keeps_the_formula_fallback():
    rows = _build_goal_analysis(
        goals=[_family(wealth=390_000_00), _house()], advisory_wealth_rappen=START, total_wealth_rappen=START,
        cashflow_projection_series_rappen=[0] * HORIZON, inflation_series_bps=[0] * HORIZON,
        expected_return_bps=0, reserve_needed_rappen=0, policy=None,
    )
    assert {row["goal_id"]: row["projected_value_rappen"] for row in rows}["familie"] == START


# ---------------------------------------------------------------------------
# Frontend: IST-Vergleichslinie auf derselben Basis wie der SOLL-Hauptpfad
# ---------------------------------------------------------------------------

_FE_PRELUDE = r"""
function projectionHorizonYears(){return 3;}
function projectionYearLabels(r,h,labels){return labels||['2026','2027','2028'];}
function resultCashflowProjectionComponentSeries(){
  return [0,1,2].map(function(){return {recurringNetRappen:1000,capitalNetRappen:0,netCashflowRappen:1000};});
}
function currentMixExpectedReturnBps(){return 0;}
function currentRecurringNetCashflowRappen(){return 1000;}
function currentCapitalNetCashflowRappen(){return 0;}
function currentAnnualNetCashflowRappen(){return 1000;}
function appCurrency(){return 'CHF';}
function sameCcy(a){return a;}
function cashflowSummaryCurrency(){return 'CHF';}
"""


def _baseline(simulation_js: str):
    from tests.livetest_monolith_js import run_js

    return run_js(
        ("simulationPayload", "buildBaselineProjectionFromComponentSeries", "projectionSeriesCagrBps",
         "istBaselineWithGoalOutflows", "buildCurrentBaselineProjection"),
        "var p=buildCurrentBaselineProjection({advisory_wealth_rappen:100000000,recurring_net_cashflow_rappen:1000,"
        "simulation:" + simulation_js + "},3,['2026','2027','2028']);"
        "return {series:p.seriesRappen,net:p.netCashflowSeriesRappen};",
        prelude=_FE_PRELUDE,
    )


def test_frontend_ist_baseline_deducts_the_same_goal_outflows():
    """1 Mio., 0 % Rendite, +10/Jahr, Zielabfluss 600'000 im Jahr 2028 (Index 2)."""
    out = _baseline(
        "{start_year:2026,target_mix_series_rappen:[1,2,3,4],goal_outflow_series_rappen:[0,0,60000000]}"
    )
    assert out["net"] == [1000, 1000, 1000 - 60_000_000]
    assert out["series"] == [100_000_000, 100_001_000, 100_002_000, 40_003_000]


def test_frontend_ist_baseline_without_outflow_series_is_unchanged():
    out = _baseline("{start_year:2026,target_mix_series_rappen:[1,2,3,4]}")  # Alt-Payload ohne Feld
    assert out["net"] == [1000, 1000, 1000]
    assert out["series"] == [100_000_000, 100_001_000, 100_002_000, 100_003_000]


# ---------------------------------------------------------------------------
# zb31 (Jahreswechsel 31.12.2026): Pfadspalte der Zielanalyse = Spalte des Faechers
# ---------------------------------------------------------------------------
#
# Ursache der Zeitbombe: _build_goal_analysis las die Pfadspalte ueber
# _goal_projection_years (calendar_years_until, Jahrestag-Mass ADR-1a) -- auf
# der Kalenderjahr-Achse der Pfade (ADR-2, Spalte t = Ende Jahr start_year+t-1).
# Ziel 31.12.2035 bei start_year 2026: Faecher (_year_index_for_goal) Spalte 10;
# die Zielanalyse ab Stichtag 31.12.2026 Spalte 9 (Jahrestag). Von Hand,
# 0 % Rendite, 35 bps Vermoegenssteuer, Abfluss 600'000 in Spalte 3:
#   Spalte 9  = 381'427.68, Spalte 10 = round(381'427.68 x 0.9965) = 380'092.68
#   Differenz 1'335.00 = genau ein Jahr Steuer (CI: 38142768 statt 38009268).
# Derselbe Fehler trifft JEDEN Stichtag, sobald Monat/Tag des Zieldatums auf
# oder vor dem Stichtag liegt (Ziel 30.06.2030, Stichtag 18.10.2026).

STICHTAGE_2026 = (date(2026, 1, 1), date(2026, 6, 30), date(2026, 10, 18), date(2026, 12, 30), date(2026, 12, 31))


@pytest.mark.parametrize("stichtag", STICHTAGE_2026, ids=str)
def test_goal_analysis_reads_the_calendar_column_on_every_valuation_day(stichtag):
    """Ziel 31.12.2035, start_year 2026: an jedem Stichtag in 2026 Spalte 10."""
    with bound_valuation_date(stichtag):
        rows, _ = _analysis_unbound([_family(wealth=390_000_00), _house()], contract=_contract())
        taxed, _ = _analysis_unbound([_family(wealth=890_000_00, scope="Gesamtvermögen"), _house()],
                                     total_extra=500_000_00, contract=_contract())
    hand = _hand_path()
    assert hand[9] - hand[10] == 133_500  # ein Jahr Steuer: der CI-Unterschied
    assert rows["familie"]["projected_value_rappen"] == hand[10]
    assert taxed["familie"]["projected_value_rappen"] == pytest.approx(500_000_00 + hand[10], abs=10)


@pytest.mark.parametrize("stichtag", (date(2026, 10, 18), date(2026, 12, 31)), ids=str)
def test_goal_dated_before_the_valuation_anniversary_matches_the_fan_column(stichtag):
    """Ziel 30.06.2030 (Monat/Tag vor dem Stichtag): Jahrestag 4, Kalenderspalte 5.
    Deterministische Zielanalyse = Spalte des Faechers (Ende 2030)."""
    from services.portfolio_engine_mc_simulation import _year_index_for_goal

    goal = _goal("mitte", "Vermögensziel", rank=2, wealth=390_000_00, target_date="2030-06-30")
    with bound_valuation_date(stichtag):
        rows, scopes = _analysis_unbound([goal, _house()], contract=_contract())
        column = _year_index_for_goal(goal, 2026, HORIZON)
    assert column == 5
    assert rows["mitte"]["projected_value_rappen"] == scopes.value(goal, 5) == _hand_path()[5]
