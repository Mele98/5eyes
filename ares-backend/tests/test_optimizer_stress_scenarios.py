"""Tests fuer services/optimizer/stress_scenarios.py.

Verifiziert:
- Stress-Pfade = der eine Replay-Katalog (core.stress_catalog, H-306 rest2)
- Pad-Funktion: kurzer Stress + langer Horizon -> Padding mit Faktor 1.0
- evaluate_stress_scenarios berechnet end_wealth, min_year_wealth, max_drawdown
- 100% Cash-Allocation hat keinen Drawdown in Stress-Tests
- 100% Equity-Allocation hat hohen Drawdown in der Finanzkrise 2008
- stress_results_to_dict liefert JSON-serialisierbares Format
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from services.optimizer.scenario_engine import BUCKET_ORDER, N_BUCKETS
from services.optimizer.stress_scenarios import (
    STRESS_SCENARIOS,
    StressResult,
    _pad_stress_to_horizon,
    evaluate_stress_scenarios,
    stress_results_to_dict,
)


# ============================================================================
# Definitionen
# ============================================================================


def test_scenarios_are_the_one_catalog():
    """H-306 rest2 (Zusatzpunkt 6): die Optimierer-Pfade sind der Replay-
    Katalog (core.stress_catalog), keine eigene Liste mehr."""
    from core.stress_catalog import STRESS_CATALOG

    assert list(STRESS_SCENARIOS) == [sc["id"] for sc in STRESS_CATALOG]
    assert "great_depression_1929" not in STRESS_SCENARIOS


def test_each_scenario_has_correct_shape():
    for name, arr in STRESS_SCENARIOS.items():
        assert arr.ndim == 2, f"{name} should be 2D"
        assert arr.shape[1] == N_BUCKETS, f"{name} should have {N_BUCKETS} buckets"
        assert arr.shape[0] >= 1, f"{name} should have at least 1 year"


def test_2008_factors_equal_catalog_returns():
    """2008: Aktien -40.71 % (Faktor 0.5929), 2009 +29.99 % (1.2999) wie im Katalog (H-317 belegt)."""
    eq_idx = BUCKET_ORDER.index("equities")
    sc = STRESS_SCENARIOS["global_financial_crisis_2008"]
    assert sc[0, eq_idx] == pytest.approx(0.5929)
    assert sc[1, eq_idx] == pytest.approx(1.2999)


def test_2022_bonds_lose_value():
    """2022 Zinsschock: Obligationen -13.01 % (= 0.8699, H-317 belegt)."""
    bonds_idx = BUCKET_ORDER.index("bonds")
    assert STRESS_SCENARIOS["bonds_crash_2022"][0, bonds_idx] == pytest.approx(0.8699)


# ============================================================================
# Pad
# ============================================================================


def test_pad_to_longer_horizon_appends_neutral_returns():
    short = np.array([[0.5, 1.0, 1.0, 1.0, 1.0]], dtype=np.float64)
    padded = _pad_stress_to_horizon(short, horizon_years=5)
    assert padded.shape == (5, N_BUCKETS)
    # Erstes Jahr aus Stress
    assert padded[0, 0] == 0.5
    # Spaeter: Faktor 1.0 (= 0% Return)
    assert np.allclose(padded[1:], 1.0)


def test_pad_to_shorter_horizon_truncates():
    long_path = np.full((10, N_BUCKETS), 0.95, dtype=np.float64)
    padded = _pad_stress_to_horizon(long_path, horizon_years=3)
    assert padded.shape == (3, N_BUCKETS)


def test_pad_to_equal_horizon_returns_copy():
    same = np.full((5, N_BUCKETS), 0.95, dtype=np.float64)
    padded = _pad_stress_to_horizon(same, horizon_years=5)
    assert padded.shape == (5, N_BUCKETS)
    assert not np.shares_memory(padded, same)  # ist Copy


# ============================================================================
# evaluate_stress_scenarios
# ============================================================================


def test_100_pct_cash_has_no_drawdown_in_any_scenario():
    """Liquiditaet ueberlebt jede Krise (Faktor ~1.0)."""
    weights = np.array([0, 0, 0, 0, 1.0])  # all liquidity
    results = evaluate_stress_scenarios(
        weights=weights,
        initial_wealth_rappen=1_000_000_00,
        cashflow_series_rappen=[0] * 10,
        liability_path_rappen=None,
        horizon_years=10,
    )
    for name, r in results.items():
        assert r.max_drawdown_bps <= 100, (
            f"{name}: Liquidity should have ~0 drawdown, got {r.max_drawdown_bps}bps"
        )


def test_100_pct_equity_has_severe_drawdown_in_2008():
    """100% Aktien -> in der Finanzkrise 2008 massive Verluste (-40.71 %, H-317 belegt)."""
    weights = np.array([1.0, 0, 0, 0, 0])  # all equities
    results = evaluate_stress_scenarios(
        weights=weights,
        initial_wealth_rappen=1_000_000_00,
        cashflow_series_rappen=[0] * 5,
        liability_path_rappen=None,
        horizon_years=5,
    )
    gd = results["global_financial_crisis_2008"]
    assert gd.max_drawdown_bps == 4071, gd.max_drawdown_bps


def test_evaluate_returns_stress_result_per_scenario():
    weights = np.array([0.5, 0.3, 0.05, 0.05, 0.10])
    results = evaluate_stress_scenarios(
        weights=weights,
        initial_wealth_rappen=500_000_00,
        cashflow_series_rappen=[0] * 5,
        liability_path_rappen=None,
        horizon_years=5,
    )
    assert len(results) == len(STRESS_SCENARIOS)
    for name, r in results.items():
        assert isinstance(r, StressResult)
        assert r.scenario_name == name
        # End-Wealth muss != initial sein bei Stress
        assert r.end_wealth_rappen != 500_000_00


def test_evaluate_with_liability_subtracts_outflows():
    """Mit Liability 100k in Y2 sinkt das Min-Vermoegen um genau 100k
    (flacher Pfad, Faktor 1.0: 500k - 100k = 400k)."""
    weights = np.array([0, 0, 0, 0, 1.0])  # all liquidity
    results = evaluate_stress_scenarios(
        weights=weights,
        initial_wealth_rappen=500_000_00,
        cashflow_series_rappen=[0, 0, 0, 0, 0],
        liability_path_rappen=[0, 100_000_00, 0, 0, 0],
        horizon_years=5,
        scenarios={"flat": np.ones((3, N_BUCKETS))},
    )
    assert results["flat"].min_year_wealth_rappen == 400_000_00


def test_2008_v_shape_recovery_partial_makeback():
    """2008 V-shape: 100% equity verliert zuerst stark, erholt sich stark."""
    weights = np.array([1.0, 0, 0, 0, 0])
    results = evaluate_stress_scenarios(
        weights=weights,
        initial_wealth_rappen=1_000_000_00,
        cashflow_series_rappen=[0, 0, 0],
        liability_path_rappen=None,
        horizon_years=3,
    )
    crisis = results["global_financial_crisis_2008"]
    # End-Wealth = 1M * 0.5929 * 1.2999 = 770'710.71 (Jahr 3: Padding 1.0; H-317 belegt)
    assert crisis.end_wealth_rappen == 770_710_71
    # Min Wealth = 1M * 0.5929 = 592'900 (nach Y1)
    assert crisis.min_year_wealth_rappen == 592_900_00


# ============================================================================
# JSON-Serialisierung
# ============================================================================


def test_stress_results_to_dict_is_json_serializable():
    """Output muss in JSON dump funktionieren (alle Werte primitives)."""
    import json
    weights = np.array([0.5, 0.3, 0.05, 0.05, 0.10])
    results = evaluate_stress_scenarios(
        weights=weights,
        initial_wealth_rappen=500_000_00,
        cashflow_series_rappen=[0] * 5,
        liability_path_rappen=None,
        horizon_years=5,
    )
    serializable = stress_results_to_dict(results)
    json_str = json.dumps(serializable)  # Wirft wenn nicht serializable
    assert "global_financial_crisis_2008" in json_str
    parsed = json.loads(json_str)
    for name in STRESS_SCENARIOS:
        assert name in parsed
        assert "end_wealth_rappen" in parsed[name]
        assert "max_drawdown_bps" in parsed[name]


def _solver_kwargs() -> dict:
    from types import SimpleNamespace

    cma = SimpleNamespace(
        id="cma-stress-test",
        bonds_chf_ig_return_bps=220, bonds_chf_ig_vol_bps=350,
        bonds_fx_hedged_return_bps=220, bonds_fx_hedged_vol_bps=430,
        equity_ch_return_bps=620, equity_ch_vol_bps=1450,
        equity_intl_return_bps=700, equity_intl_vol_bps=1600,
        real_estate_ch_return_bps=450, real_estate_ch_vol_bps=820,
        alternatives_gold_return_bps=300, alternatives_gold_vol_bps=1200,
        liquidity_return_bps=80, liquidity_vol_bps=20,
        correlation_matrix_json="",
        equities_skewness_bps=0, equities_excess_kurt_bps=0,
        bonds_skewness_bps=0, bonds_excess_kurt_bps=0,
        real_estate_skewness_bps=0, real_estate_excess_kurt_bps=0,
        alternatives_skewness_bps=0, alternatives_excess_kurt_bps=0,
        liquidity_skewness_bps=0, liquidity_excess_kurt_bps=0,
    )
    house_matrix = SimpleNamespace(
        equity_min_bps=4500, equity_max_bps=7000,
        bonds_min_bps=2000, bonds_max_bps=4500,
        real_estate_min_bps=0, real_estate_max_bps=1500,
        alt_min_bps=0, alt_max_bps=1000,
        liq_min_bps=200, liq_max_bps=2000,
    )
    return dict(
        cma=cma, goals=[], house_matrix_row=house_matrix, score_x10=70,
        advisory_wealth_rappen=500_000_00, cashflow_series_rappen=[0] * 5,
        horizon_years=5, n_paths=100, seed=42,
    )


def test_solver_attaches_stress_evaluations_when_converged():
    """End-to-End: Solver-Result hat stress_evaluations gefuellt (H-306 rest2:
    mit Kursbasis im Context; Kursverhaeltnis 1 = Katalogwerte)."""
    from dataclasses import replace

    from services.optimizer.solver import build_optimizer_context, run_solver
    from services.optimizer.stress_scenarios import convert_stress_scenarios
    from core.reason_codes import ReasonCode
    from tests.stress_fx_helpers import CHF_BOND_CUSTOMER_REASONS, IDENTITY_FX

    kwargs = _solver_kwargs()
    ctx = replace(build_optimizer_context(**kwargs),
                  stress_scenario_set=convert_stress_scenarios(IDENTITY_FX))
    result = run_solver(**kwargs, optimizer_context=ctx)
    if result.status == "converged":
        assert result.stress_evaluations is not None
        # d1chf2 (H-354 P2-D): CHF-Mandat mit Obligationen -> Schweizer
        # Anleihenreihe; Szenarien ohne deren Jahreswert sind «nicht berechnet».
        bonds = result.weights_bps["bonds"] > 0
        for name in STRESS_SCENARIOS:
            assert name in result.stress_evaluations
            ev = result.stress_evaluations[name]
            # h357b: ohne Freigabe der Modellreihe auch 2008/09 und Covid nicht berechnet.
            if bonds and name in CHF_BOND_CUSTOMER_REASONS:
                assert ev["available"] is False
                assert ev["reason_code"] == ReasonCode(CHF_BOND_CUSTOMER_REASONS[name])
            else:
                assert ev["available"] is True
