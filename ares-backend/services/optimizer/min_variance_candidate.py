"""Minimum-Varianz-Startkandidat mit Guete-Pruefung (Codex H-301, H301-03).

Der Solver startet seine Multi-Start-Suche unter anderem von einem
Minimum-Varianz-Punkt innerhalb der Bucket-Bands (PAR-5, siehe
``solver._markowitz_min_variance_candidate``)::

    minimiere   w' Cov w
    unter       sum(w) == 1,  lo <= w <= hi
                w' mu >= target_return          (Rendite-Untergrenze)

Befund H301-03: Bei gleichen erwarteten Renditen ist ``w' mu == mu_0 *
sum(w)`` - die Rendite-Untergrenze ist dann dieselbe Hyperebene wie die
Budget-Gleichung. SLSQP blieb an dieser entarteten (linear abhaengigen)
Nebenbedingung haengen und lieferte 96,5781 % statt des Optimums 79,9599 %,
ohne dass der Status das verriet.

Regeln dieses Moduls:

1. Eine Rendite-Untergrenze, die auf dem zulaessigen Polytop (Bands +
   Budget) nie binden kann, wird nicht an den Solver uebergeben. Das ist
   exakt pruefbar: das Renditeminimum ueber das Polytop ist ein greedy
   loesbares lineares Programm (Untergrenzen setzen, Rest in aufsteigender
   Rendite fuellen). Der Fall gleicher Renditen ist ein Spezialfall.
2. Vor der Verwendung wird das SLSQP-Ergebnis geprueft: Solverstatus,
   Zulaessigkeit (Budget, Bands, ggf. Renditeuntergrenze) und Zielfunktions-
   guete. Die Guete ist die Frank-Wolfe-Dualitaetsluecke
   ``g'(w - s)`` mit ``g = 2 Cov w`` und ``s = argmin g's`` ueber dem
   zulaessigen Polytop (lineares Programm, HiGHS). Fuer ein konvexes
   Problem ist sie eine obere Schranke fuer ``f(w) - f*`` - unabhaengig
   von SLSQP und ohne das Optimum zu kennen.
3. Verfehlt ein Ergebnis eine Pruefung, wird der Kandidat verworfen
   (Fallback: die uebrigen Multi-Start-Kandidaten) und das mit Status,
   Luecke und Allokation protokolliert - nie stillschweigend.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Callable

import numpy as np
from scipy.optimize import linprog, minimize

logger = logging.getLogger(__name__)

# Zulaessigkeit: dieselbe Groessenordnung wie solver._is_within_bounds.
FEASIBILITY_TOL = 1e-6
# Zielfunktionsguete: zulaessige relative Dualitaetsluecke. 1e-4 der
# Portfolio-Varianz entspricht bei 10 % Volatilitaet hoechstens 0,0005
# Prozentpunkten Volatilitaet (die Luecke ist eine obere Schranke, die
# echte Abweichung ist kleiner) - weit unter jeder Ausweisgenauigkeit; der
# Befund H301-03 lag bei einer relativen Luecke von 1,7.
RELATIVE_GAP_TOL = 1e-4

STATUS_ACCEPTED = "accepted"
STATUS_SOLVER_FAILED = "rejected_solver_status"
STATUS_INFEASIBLE = "rejected_infeasible"
STATUS_SUBOPTIMAL = "rejected_optimality_gap"
STATUS_ERROR = "rejected_error"

RETURN_FLOOR_ACTIVE = "active"
RETURN_FLOOR_INACTIVE = "inactive"
RETURN_FLOOR_REDUNDANT = "redundant_dropped"


@dataclass(frozen=True)
class MinVarianceOutcome:
    """Entscheid ueber den Minimum-Varianz-Startkandidaten (fuer Protokoll/Test).

    ``variance``, ``optimality_gap`` und ``gap_tolerance`` sind in Einheiten
    der groessten Einzelvarianz angegeben (skaliertes Problem).
    """

    candidate: np.ndarray | None
    status: str
    return_floor: str
    solver_success: bool
    solver_message: str
    variance: float | None
    optimality_gap: float | None
    gap_tolerance: float | None


def minimum_return_on_polytope(bounds: list[tuple[float, float]], mu: np.ndarray) -> float | None:
    """Exaktes min ``w' mu`` unter ``lo <= w <= hi``, ``sum(w) == 1`` (greedy).

    None, wenn das Polytop leer ist (Untergrenzen > 1 oder Obergrenzen < 1).
    """
    lo = np.array([b[0] for b in bounds], dtype=np.float64)
    hi = np.array([b[1] for b in bounds], dtype=np.float64)
    if lo.sum() > 1.0 + FEASIBILITY_TOL or hi.sum() < 1.0 - FEASIBILITY_TOL:
        return None
    weights = lo.copy()
    remaining = 1.0 - float(lo.sum())
    for i in sorted(range(len(bounds)), key=lambda k: (float(mu[k]), k)):
        if remaining <= 0.0:
            break
        add = min(float(hi[i] - lo[i]), remaining)
        weights[i] += add
        remaining -= add
    return float(weights @ mu)


def _return_tolerance(target_return: float) -> float:
    return 1e-9 * max(1.0, abs(target_return))


def frank_wolfe_gap(
    w: np.ndarray,
    cov: np.ndarray,
    bounds: list[tuple[float, float]],
    mu: np.ndarray,
    target_return: float | None,
) -> float | None:
    """Obere Schranke fuer ``f(w) - f*`` (f = w'Cov w) ueber dem Polytop.

    ``target_return`` None: ohne Renditeuntergrenze. None als Ergebnis, wenn
    das lineare Programm keine Loesung liefert.
    """
    grad = 2.0 * (cov @ w)
    n = len(bounds)
    a_ub = None
    b_ub = None
    if target_return is not None:
        a_ub = -mu.reshape(1, n)
        b_ub = np.array([-target_return])
    result = linprog(
        grad,
        A_ub=a_ub,
        b_ub=b_ub,
        A_eq=np.ones((1, n)),
        b_eq=np.array([1.0]),
        bounds=bounds,
        method="highs",
    )
    if result.status != 0 or result.x is None:
        return None
    return max(0.0, float(grad @ w - grad @ result.x))


def solve_min_variance_candidate(
    bounds: list[tuple[float, float]],
    mu: np.ndarray,
    cov: np.ndarray,
    x0: np.ndarray,
    target_return: float,
    normalize: Callable[[np.ndarray, list[tuple[float, float]]], np.ndarray],
) -> MinVarianceOutcome:
    """Loest das Minimum-Varianz-QP und prueft das Ergebnis vor der Verwendung.

    Gerechnet wird auf skalierten Groessen (Kovarianz durch die groesste
    Varianz, Renditen durch die groesste absolute Rendite); das Optimum ist
    skaleninvariant. In bps^2-Einheiten (Varianzen ~1e6) brach SLSQP sonst
    ohne einen Schritt am Startpunkt mit Status "erfolgreich" ab.
    """
    cov_scale = float(np.abs(np.diag(cov)).max()) if cov.size else 0.0
    mu_scale = float(np.abs(mu).max()) if mu.size else 0.0
    cov = cov / (cov_scale if cov_scale > 0 else 1.0)
    mu = mu / (mu_scale if mu_scale > 0 else 1.0)
    target_return = target_return / (mu_scale if mu_scale > 0 else 1.0)
    min_return = minimum_return_on_polytope(bounds, mu)
    tol_return = _return_tolerance(target_return)
    floor_redundant = min_return is not None and min_return >= target_return - tol_return

    def _variance(w: np.ndarray) -> float:
        return float(w @ cov @ w)

    def _variance_grad(w: np.ndarray) -> np.ndarray:
        return 2.0 * (cov @ w)

    cons: list[dict] = [
        {
            "type": "eq",
            "fun": lambda w: float(np.sum(w) - 1.0),
            "jac": lambda w: np.ones_like(w),
        },
    ]
    if not floor_redundant:
        cons.append(
            {
                "type": "ineq",
                "fun": lambda w: float(w @ mu - target_return),
                "jac": lambda w: mu,
            }
        )
    result = minimize(
        _variance,
        x0=x0,
        jac=_variance_grad,
        method="SLSQP",
        bounds=bounds,
        constraints=cons,
        options={"maxiter": 200, "ftol": 1e-12, "disp": False},
    )
    success = bool(getattr(result, "success", False))
    message = str(getattr(result, "message", ""))
    raw_x = getattr(result, "x", None)
    floor_state = RETURN_FLOOR_REDUNDANT if floor_redundant else RETURN_FLOOR_INACTIVE

    def _outcome(candidate, status, variance=None, gap=None, gap_tol=None) -> MinVarianceOutcome:
        return MinVarianceOutcome(candidate, status, floor_state, success, message, variance, gap, gap_tol)

    if raw_x is None:
        return _outcome(None, STATUS_SOLVER_FAILED)
    w = np.asarray(raw_x, dtype=np.float64)
    if w.shape != (len(bounds),) or not np.all(np.isfinite(w)):
        return _outcome(None, STATUS_SOLVER_FAILED)
    if not floor_redundant and float(w @ mu) <= target_return + tol_return:
        floor_state = RETURN_FLOOR_ACTIVE
    if not success:
        return _outcome(None, STATUS_SOLVER_FAILED, _variance(w))

    lo = np.array([b[0] for b in bounds], dtype=np.float64)
    hi = np.array([b[1] for b in bounds], dtype=np.float64)
    feasible = (
        abs(float(w.sum()) - 1.0) <= FEASIBILITY_TOL
        and bool(np.all(w >= lo - FEASIBILITY_TOL))
        and bool(np.all(w <= hi + FEASIBILITY_TOL))
        and (floor_redundant or float(w @ mu) >= target_return - max(tol_return, FEASIBILITY_TOL))
    )
    variance = _variance(w)
    if not feasible:
        return _outcome(None, STATUS_INFEASIBLE, variance)

    gap = frank_wolfe_gap(w, cov, bounds, mu, None if floor_redundant else target_return)
    gap_tol = RELATIVE_GAP_TOL * max(variance, 1e-12)
    if gap is None or gap > gap_tol:
        return _outcome(None, STATUS_SUBOPTIMAL, variance, gap, gap_tol)
    candidate = normalize(np.clip(w, 0.0, 1.0), bounds)
    return _outcome(candidate, STATUS_ACCEPTED, variance, gap, gap_tol)


def log_min_variance_outcome(outcome: MinVarianceOutcome) -> None:
    """Protokolliert Entscheid, Renditeuntergrenze und Endallokation des Kandidaten."""
    allocation = None if outcome.candidate is None else [round(float(x), 6) for x in outcome.candidate]
    level = logging.INFO if outcome.status == STATUS_ACCEPTED else logging.WARNING
    logger.log(
        level,
        "Minimum-Varianz-Startkandidat: status=%s return_floor=%s solver_success=%s "
        "solver_message=%r variance=%s optimality_gap=%s gap_tolerance=%s allocation=%s%s",
        outcome.status,
        outcome.return_floor,
        outcome.solver_success,
        outcome.solver_message,
        outcome.variance,
        outcome.optimality_gap,
        outcome.gap_tolerance,
        allocation,
        "" if outcome.status == STATUS_ACCEPTED else " (Kandidat verworfen; die uebrigen Startkandidaten bleiben)",
    )


def log_min_variance_error(exc: BaseException) -> None:
    """Protokolliert einen Abbruch der Kandidatenrechnung (Kandidat entfaellt)."""
    logger.warning(
        "Minimum-Varianz-Startkandidat: status=%s error=%s: %s "
        "(Kandidat verworfen; die uebrigen Startkandidaten bleiben)",
        STATUS_ERROR,
        type(exc).__name__,
        exc,
    )


__all__ = [
    "MinVarianceOutcome",
    "frank_wolfe_gap",
    "log_min_variance_error",
    "log_min_variance_outcome",
    "minimum_return_on_polytope",
    "solve_min_variance_candidate",
]
