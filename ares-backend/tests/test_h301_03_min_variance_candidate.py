"""H301-03 (Codex H-301): Minimum-Varianz-Startkandidat gegen unabhaengige Orakel.

Orakel (bewusst ohne Produktcode):
* Zwei Anlagen: exhaustives Gitter in ganzen Basispunkten mit reiner
  Ganzzahl-Arithmetik (Varianz in bp^2, Rendite in bp*bp).
* Drei Anlagen mit Korrelation und Bands: exhaustives Gitter (Schritt 0,5 %).
* Fuenf Anlagen in bps^2-Einheiten: unabhaengiges Referenzverfahren
  (scipy trust-constr, Innere-Punkte-Methode, nicht SLSQP).

Der Abstand Produkt - Orakel in der Zielfunktion wird je Fall ausgewiesen.
"""
from __future__ import annotations

import itertools
import logging

import numpy as np
import pytest
from scipy.optimize import LinearConstraint, minimize

from services.optimizer import solver as mvc
from services.optimizer.solver import (
    _covariance_bps_from_scenario_inputs,
    _markowitz_min_variance_candidate,
    _normalize_to_bounds,
)

TWO_ASSET_BOUNDS = [(0.0, 1.0), (0.0, 1.0), (0.0, 0.0), (0.0, 0.0), (0.0, 0.0)]


def _grid_two_assets(mean1: int, mean2: int, var1: int, var2_x100: int) -> tuple[int, int]:
    """Exaktes Gitter-Minimum (w1 in bp) von w1^2*var1 + (1-w1)^2*var2.

    Nebenbedingung wie im Produkt: Rendite >= Rendite des Mittelpunkts der
    Bands (hier 50/50). Alles ganzzahlig: Rendite*10'000, Varianz*100*10'000^2.
    Gleichstand: kleineres w1 (deterministisch).
    """
    target_x2 = 10_000 * (mean1 + mean2)  # 2 * 10'000 * Mittelpunktsrendite
    best = None
    for w1 in range(10_001):
        w2 = 10_000 - w1
        if 2 * (w1 * mean1 + w2 * mean2) < target_x2:
            continue
        variance = w1 * w1 * var1 * 100 + w2 * w2 * var2_x100
        if best is None or variance < best[1]:
            best = (w1, variance)
    assert best is not None
    return best


@pytest.mark.parametrize("var2_x100", [399, 400, 401])
@pytest.mark.parametrize(
    "means, expected_floor",
    [
        ((200, 200), mvc.MV_RETURN_FLOOR_REDUNDANT),  # gleiche Mittelwerte (Codex-Fall)
        ((201, 200), mvc.MV_RETURN_FLOOR_INACTIVE),  # +1 bp: Untergrenze bindet nicht
        ((200, 201), mvc.MV_RETURN_FLOOR_ACTIVE),  # -1 bp: Untergrenze bindet
    ],
)
def test_two_asset_candidate_matches_integer_grid(means, expected_floor, var2_x100):
    mean1, mean2 = means
    mu = np.array([mean1, mean2, 200, 200, 200], dtype=float)
    cov = np.diag([1.0, var2_x100 / 100, 1.0, 1.0, 1.0])
    grid_w1, grid_var = _grid_two_assets(mean1, mean2, 1, var2_x100)

    candidate = _markowitz_min_variance_candidate(TWO_ASSET_BOUNDS, mu, cov)
    assert candidate is not None
    assert abs(candidate[0] - grid_w1 / 10_000) <= 1e-4, (candidate, grid_w1)
    product_var = float(candidate @ cov @ candidate)
    # Optimalitaetsabstand gegen das Gitter: Produkt nie schlechter als der
    # beste Gitterpunkt (plus Rundung des Gitters auf 1 bp).
    assert product_var - grid_var / (100 * 10_000**2) <= 1e-7

    x0 = _normalize_to_bounds(np.array([0.5, 0.5, 0, 0, 0], dtype=float), TWO_ASSET_BOUNDS)
    outcome = mvc.solve_min_variance_candidate(
        TWO_ASSET_BOUNDS, mu, cov, x0, float(x0 @ mu), _normalize_to_bounds
    )
    assert outcome.status == mvc.MV_STATUS_ACCEPTED
    assert outcome.return_floor == expected_floor
    assert outcome.optimality_gap is not None and outcome.optimality_gap <= outcome.gap_tolerance


def test_codex_equal_means_case_is_79_9599_percent():
    """Codex H301-03 woertlich: 79,9599 % statt 96,5781 %."""
    candidate = _markowitz_min_variance_candidate(
        TWO_ASSET_BOUNDS, np.zeros(5) + 200, np.diag([1, 3.99, 1, 1, 1])
    )
    assert candidate is not None
    assert abs(candidate[0] - 3.99 / 4.99) < 1e-4, candidate


def _three_asset_grid(cov3: np.ndarray, mu3: np.ndarray, bounds3, target: float) -> float:
    best = None
    step = 200  # 0,5 %
    for a in range(0, step + 1):
        for b in range(0, step + 1 - a):
            w = np.array([a, b, step - a - b], dtype=float) / step
            if any(w[i] < lo - 1e-12 or w[i] > hi + 1e-12 for i, (lo, hi) in enumerate(bounds3)):
                continue
            if w @ mu3 < target - 1e-12:
                continue
            value = float(w @ cov3 @ w)
            if best is None or value < best:
                best = value
    assert best is not None
    return best


@pytest.mark.parametrize("seed", range(6))
def test_three_asset_correlated_bands_against_exhaustive_grid(seed):
    rng = np.random.default_rng(seed)
    raw = rng.normal(size=(3, 3))
    corr = raw @ raw.T
    d = np.sqrt(np.diag(corr))
    corr = corr / np.outer(d, d)
    sigma = rng.uniform(200, 1800, 3)  # bps
    cov3 = np.outer(sigma, sigma) * corr
    mu3 = rng.uniform(100, 700, 3)
    bounds3 = [(0.05, 0.7), (0.1, 0.8), (0.0, 0.6)]
    bounds = bounds3 + [(0.0, 0.0), (0.0, 0.0)]
    mu = np.concatenate([mu3, [0.0, 0.0]])
    cov = np.zeros((5, 5))
    cov[:3, :3] = cov3
    mid = _normalize_to_bounds(np.array([(lo + hi) / 2 for lo, hi in bounds]), bounds)
    target = float(mid @ mu)

    candidate = _markowitz_min_variance_candidate(bounds, mu, cov)
    assert candidate is not None
    assert all(lo - 1e-6 <= x <= hi + 1e-6 for x, (lo, hi) in zip(candidate, bounds))
    assert abs(candidate.sum() - 1) <= 1e-6
    assert candidate @ mu >= target - 1e-6 * abs(target)
    grid_best = _three_asset_grid(cov3, mu3, bounds3, target)
    product = float(candidate @ cov @ candidate)
    # Produkt mindestens so gut wie das beste Gitterpunkt-Portfolio.
    assert product <= grid_best * (1 + 1e-9), (product, grid_best)


def test_bps_scaled_inputs_move_away_from_start_and_match_reference():
    """In bps^2-Einheiten blieb SLSQP ohne Skalierung am Mittelpunkt stehen."""
    mu = np.array([650.0, 220.0, 450.0, 300.0, 80.0])
    sigma = np.array([1500.0, 380.0, 820.0, 1200.0, 20.0])
    cov = _covariance_bps_from_scenario_inputs(sigma, np.eye(5))
    bounds = [(0.0, 1.0)] * 5
    target = float(np.full(5, 0.2) @ mu)

    candidate = _markowitz_min_variance_candidate(bounds, mu, cov)
    assert candidate is not None
    assert not np.allclose(candidate, 0.2, atol=1e-3), "Kandidat darf nicht der Startpunkt sein"

    reference = minimize(
        lambda w: w @ cov @ w,
        np.full(5, 0.2),
        jac=lambda w: 2 * cov @ w,
        hess=lambda w: 2 * cov,
        method="trust-constr",
        bounds=bounds,
        constraints=[LinearConstraint(np.ones((1, 5)), 1, 1), LinearConstraint(mu.reshape(1, 5), target, np.inf)],
        options={"gtol": 1e-12, "xtol": 1e-14, "maxiter": 5000},
    )
    ref_var = float(reference.x @ cov @ reference.x)
    product_var = float(candidate @ cov @ candidate)
    assert product_var <= ref_var * (1 + 1e-4), (product_var, ref_var)
    assert np.allclose(candidate, reference.x, atol=1e-3)


def test_unmoved_result_is_rejected_and_logged(monkeypatch, caplog):
    """Guete-Pruefung: ein Ergebnis, das am Startpunkt stehen bleibt, wird verworfen."""
    from scipy.optimize import OptimizeResult

    def _stuck(fun, x0, **kwargs):
        return OptimizeResult(x=np.asarray(x0, dtype=float), success=True, message="stuck")

    monkeypatch.setattr(mvc, "minimize", _stuck)
    mu = np.array([650.0, 220.0, 450.0, 300.0, 80.0])
    cov = np.diag(np.array([1500.0, 380.0, 820.0, 1200.0, 20.0]) ** 2)
    with caplog.at_level(logging.WARNING, logger=mvc.__name__):
        candidate = _markowitz_min_variance_candidate([(0.0, 1.0)] * 5, mu, cov)
    assert candidate is None
    assert "status=rejected_optimality_gap" in caplog.text
    assert "Kandidat verworfen" in caplog.text


@pytest.mark.parametrize(
    "x_factory, success, status",
    [
        (lambda x0: x0, False, mvc.MV_STATUS_SOLVER_FAILED),
        (lambda x0: x0 * 1.5, True, mvc.MV_STATUS_INFEASIBLE),
    ],
)
def test_failed_or_infeasible_result_is_rejected(monkeypatch, caplog, x_factory, success, status):
    from scipy.optimize import OptimizeResult

    def _fake(fun, x0, **kwargs):
        return OptimizeResult(x=x_factory(np.asarray(x0, dtype=float)), success=success, message="fake")

    monkeypatch.setattr(mvc, "minimize", _fake)
    bounds = [(0.0, 1.0)] * 5
    mu = np.array([650.0, 220.0, 450.0, 300.0, 80.0])
    cov = np.diag(np.array([1500.0, 380.0, 820.0, 1200.0, 20.0]) ** 2)
    x0 = np.full(5, 0.2)
    outcome = mvc.solve_min_variance_candidate(bounds, mu, cov, x0, float(x0 @ mu), _normalize_to_bounds)
    assert outcome.candidate is None and outcome.status == status
    with caplog.at_level(logging.WARNING, logger=mvc.__name__):
        mvc.log_min_variance_outcome(outcome)
    assert f"status={status}" in caplog.text


def test_accepted_candidate_logs_allocation_and_decision(caplog):
    with caplog.at_level(logging.INFO, logger=mvc.__name__):
        candidate = _markowitz_min_variance_candidate(
            TWO_ASSET_BOUNDS, np.zeros(5) + 200, np.diag([1, 3.99, 1, 1, 1])
        )
    assert candidate is not None
    assert "status=accepted" in caplog.text
    assert "return_floor=redundant_dropped" in caplog.text
    assert "allocation=[0.799599, 0.200401, 0.0, 0.0, 0.0]" in caplog.text


@pytest.mark.parametrize(
    "bounds, mu",
    [
        ([(0.0, 1.0)] * 3, [5.0, 1.0, 3.0]),
        ([(0.2, 0.5), (0.1, 0.6), (0.0, 0.4)], [5.0, 1.0, 3.0]),
        ([(0.2, 0.5), (0.1, 0.6), (0.0, 0.4)], [2.0, 2.0, 2.0]),
    ],
)
def test_minimum_return_on_polytope_matches_vertex_enumeration(bounds, mu):
    """Greedy-LP gegen Aufzaehlung aller Ecken (je n-1 Koordinaten auf einer Grenze)."""
    mu_arr = np.array(mu)
    best = None
    n = len(bounds)
    for free in range(n):
        others = [i for i in range(n) if i != free]
        for choice in itertools.product(*[(bounds[i][0], bounds[i][1]) for i in others]):
            w = np.zeros(n)
            for i, value in zip(others, choice):
                w[i] = value
            w[free] = 1 - w.sum()
            if bounds[free][0] - 1e-12 <= w[free] <= bounds[free][1] + 1e-12:
                value = float(w @ mu_arr)
                best = value if best is None else min(best, value)
    assert best is not None
    assert abs(mvc.minimum_return_on_polytope(bounds, mu_arr) - best) < 1e-12
