"""H-375 F2/F5/F6/F7 (mcq): Common Random Numbers der Allokations-MC.

Befund H-375 F2: der Seed (Schema v2) enthielt Strategie-Inputs (Gewichte,
Sub-Verteilung, CMA-Momente, Korrelation, Stress, Rebalancing, Kosten). Jede
noch so kleine Aenderung zog neue Wuerfel: 1 bp von Alternativen zu
Obligationen verschob den P50 nach 20 Jahren im Fundament-Fall um CHF 15'390,
ein Strategievergleich mass vor allem Rauschen. Jetzt (Schema v3) beschreibt
der Seed nur den Zufallsraum (Horizont, Pfadzahl, Anlageklassen); dieselben
Zufallszahlen fuer jede Strategie.

G1: an 54afcef4 (v2) rot -- verschiedene Seeds, sprunghafte P50-Aenderung.
"""
from __future__ import annotations

import json

import numpy as np
import pytest

import services.portfolio_engine_mc_simulation as sim
from models.allocation import CapitalMarketAssumption
from services.portfolio_engine import BUCKET_FIELDS, PortfolioSummary


def _cma(**overrides) -> CapitalMarketAssumption:
    values = {
        "id": "cma-h375",
        "assumption_set_name": "H375",
        "version": 1,
        "valid_from": "2027-01-02",
        "is_current": 1,
        "bonds_chf_ig_return_bps": 220,
        "bonds_chf_ig_vol_bps": 380,
        "bonds_fx_hedged_return_bps": 230,
        "bonds_fx_hedged_vol_bps": 420,
        "equity_ch_return_bps": 640,
        "equity_ch_vol_bps": 1500,
        "equity_intl_return_bps": 680,
        "equity_intl_vol_bps": 1550,
        "real_estate_ch_return_bps": 440,
        "real_estate_ch_vol_bps": 850,
        "alternatives_gold_return_bps": 120,
        "alternatives_gold_vol_bps": 1200,
        "liquidity_return_bps": 50,
        "liquidity_vol_bps": 20,
        "correlation_matrix_json": "",
        "inflation_path_json": '{"2027": 100}',
        "created_by": "advisor-h375",
        "created_at": "2027-01-02T00:00:00.000Z",
        "updated_at": "2027-01-02T00:00:00.000Z",
    }
    values.update(overrides)
    return CapitalMarketAssumption(**values)


TARGETS = {"equities": 5000, "bonds": 3000, "real_estate": 1000, "alternatives": 500, "liquidity": 500}
YEARS = 20


def _run(*, targets=None, cma=None, prefs=None, cashflow_chf=-140_000, runs="250") -> dict:
    targets = dict(targets or TARGETS)
    total = 200_000_000  # CHF 2 Mio.
    amounts = {"equities": 90_000_000, "bonds": 70_000_000, "real_estate": 20_000_000,
               "alternatives": 10_000_000, "liquidity": 10_000_000}
    return sim._run_allocation_monte_carlo(
        advisory_summary=PortfolioSummary(amounts_rappen=amounts, total_rappen=total),
        cashflow_projection_series_rappen=[cashflow_chf * 100] * YEARS,
        goal_inflation_series_bps=[100] * YEARS,
        targets=targets,
        minimums={k: max(0, v - 1000) for k, v in targets.items()},
        maximums={k: v + 1000 for k, v in targets.items()},
        cma=cma or _cma(),
        goals=[],
        advisory_wealth_rappen=total,
        total_wealth_rappen=total,
        policy=None,
        mandate_id="mandate-h375",
        simulation_prefs={"monteCarloRuns": runs, **(prefs or {})},
        start_year=2027,
    )


def test_strategy_inputs_share_the_random_numbers_and_move_results_smoothly():
    base = _run()
    shifted = dict(TARGETS, alternatives=499, bonds=3001)  # 1 bp Alternativen -> Obligationen
    one_bp = _run(targets=shifted)
    # Querschnitt: es ist ein Verzehrfall mit echter Streuung.
    p50 = base["target_p50_series_rappen"]
    assert base["target_p10_series_rappen"][YEARS] < p50[YEARS] < base["target_p90_series_rappen"][YEARS]
    assert base["target_depletion_probability_pct"] > 0

    # CRN: derselbe Seed fuer jede Strategie ...
    assert one_bp["seed"] == base["seed"]
    # ... und die Ergebnisse folgen der Eingabe glatt: 1 bp bewegt den P50
    # jedes Jahres um weniger als CHF 2'000 (bei CHF 2 Mio. Start). Mit
    # neuen Wuerfeln (v2) springt er um das MC-Rauschen (bei 250 Pfaden
    # ein Vielfaches davon).
    deltas = [abs(a - b) for a, b in zip(base["target_p50_series_rappen"], one_bp["target_p50_series_rappen"])]
    assert max(deltas) < 200_000, deltas
    assert one_bp["target_p50_series_rappen"] != base["target_p50_series_rappen"]  # die Eingabe wirkt

    # Gleiches fuer Momente, Korrelation, Stress, Rebalancing und Kosten.
    for kwargs in (
        {"cma": _cma(equity_intl_vol_bps=1551)},
        {"cma": _cma(correlation_matrix_json=json.dumps(
            [[1.0 if i == j else 0.2 for j in range(5)] for i in range(5)]))},
        {"prefs": {"stressMultiplier": "1.1"}},
        {"prefs": {"rebalanceMode": "calendar"}},
        {"prefs": {"transactionCostBps": 15}},
    ):
        assert _run(**kwargs)["seed"] == base["seed"], kwargs


def test_seed_still_separates_the_random_space():
    base = _run()
    assert _run(runs="300")["seed"] != base["seed"]
    longer = sim._monte_carlo_seed(sim.MC_SEED_SCHEME, YEARS + 1, 250, list(BUCKET_FIELDS))
    assert longer != base["seed"]
    assert sim._monte_carlo_seed(sim.MC_SEED_SCHEME, YEARS, 250, list(BUCKET_FIELDS)) == base["seed"]
    assert sim._monte_carlo_seed(sim.MC_SEED_SCHEME, YEARS, 250, list(reversed(BUCKET_FIELDS))) != base["seed"]


def test_seed_parts_are_typed_and_canonical():
    """F6: 0, None und "" (und 1 gegen "1") sind verschiedene Seed-Teile."""
    seeds = {sim._monte_carlo_seed("x", part) for part in (0, None, "", "0", False, 0.0, [])}
    assert len(seeds) == 7
    assert sim._monte_carlo_seed("x", 1) != sim._monte_carlo_seed("x", "1")
    assert sim._monte_carlo_seed("x", [1, 2]) != sim._monte_carlo_seed("x", [2, 1])
    assert sim._monte_carlo_seed("x", (1, 2)) == sim._monte_carlo_seed("x", [1, 2])
    with pytest.raises(TypeError):
        sim._monte_carlo_seed("x", {"a": 1})


def test_correlation_no_longer_enters_the_seed_as_raw_text():
    """F5: gleicher Inhalt, andere Formatierung -> derselbe Seed (die
    Korrelation ist gar kein Seed-Teil mehr) und dieselben Zahlen."""
    matrix = [[1.0 if i == j else 0.25 for j in range(5)] for i in range(5)]
    compact = _run(cma=_cma(correlation_matrix_json=json.dumps(matrix, separators=(",", ":"))))
    spaced = _run(cma=_cma(correlation_matrix_json=json.dumps(matrix, indent=3).replace("0.25", "2.5e-1")))
    assert compact["seed"] == spaced["seed"]
    assert compact["target_p50_series_rappen"] == spaced["target_p50_series_rappen"]


def test_mortality_sampler_without_seed_is_reproducible_and_content_bound():
    """F7: ohne Seed zog ``sample_age_at_death`` aus der OS-Entropie."""
    from services.mortality import BFS_PERIOD_TABLE, sample_age_at_death
    from services.mortality.sampler import mortality_content_seed

    first = sample_age_at_death(n_paths=500, current_age=65, sex="M", table=BFS_PERIOD_TABLE)
    second = sample_age_at_death(n_paths=500, current_age=65, sex="M", table=BFS_PERIOD_TABLE)
    assert np.array_equal(first, second)
    assert not np.array_equal(first, sample_age_at_death(n_paths=500, current_age=66, sex="M", table=BFS_PERIOD_TABLE))
    assert not np.array_equal(first, sample_age_at_death(n_paths=500, current_age=65, sex="F", table=BFS_PERIOD_TABLE))
    seed = mortality_content_seed(500, 65, "M", BFS_PERIOD_TABLE)
    assert np.array_equal(first, sample_age_at_death(
        n_paths=500, current_age=65, sex="M", table=BFS_PERIOD_TABLE, seed=seed))
    # Ein ausdruecklicher Seed bleibt wie bisher.
    explicit = sample_age_at_death(n_paths=500, current_age=65, sex="M", table=BFS_PERIOD_TABLE, seed=42)
    assert np.array_equal(explicit, sample_age_at_death(
        n_paths=500, current_age=65, sex="M", table=BFS_PERIOD_TABLE, seed=42))
