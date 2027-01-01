"""Vektorisierter Pfadkern der Allokations-Monte-Carlo (mcq, H-375 F1).

Befund H-375 F1: die Allokations-MC rechnete jeden Pfad in einer reinen
Python-Schleife (``random.Random``, Dict je Pfad und Jahr). 2500 Pfade
brauchten im Fundament-Fall 13-17 s; mehr Pfade lagen nicht im Laufzeit-
budget, und der MC-Fehler (SD des P50 nach 20 Jahren CHF 55'527, das
Aufbrauchjahr ein Muenzwurf 2051/2052) war groesser als die Genauigkeit
der Anzeige.

Dieser Kern rechnet alle Pfade eines Jahres gleichzeitig auf ``numpy``. Die
Fachlogik ist Schritt fuer Schritt die der bisherigen Schleife in
``portfolio_engine_mc_simulation._run_allocation_monte_carlo`` (Wachstum je
Bucket, Mandatskosten, Pfadsteuer, Cashflow mit Defizit-Tilgung, Band- bzw.
Kalender-Rebalancing mit groessten Resten und Transaktionskosten, Ziel-
Scopes, Gesamtvermoegens-Pfade, Reservekonto). Jede Rechenoperation ist so
gewaehlt, dass sie in IEEE-754 dieselbe Zahl liefert wie die Python-
Operation der Schleife:

* Ganzzahlen bleiben ``int64`` (Rappen, Betraege weit unter 2**53, Produkte
  der Rundungsregel unter 2**63; sonst Rueckfall auf Python-Ganzzahlen);
  belegt bitgleich bis CHF 500 Mrd. Startvermoegen. Ausserhalb dieses
  Bereichs (Eingaben ab ``MC_KERNEL_MAX_INPUT_RAPPEN`` = CHF 1 Bio. oder ein
  Zwischenwert, der nicht endlich ist oder 2**53 erreicht, z. B. bei
  Extremziehungen) rechnet der Kern NICHT wie Python: er sperrt dann mit
  ``MonteCarloRangeError`` statt still abzuweichen (A1212 A10);
* ``int(round(x))`` ist ``np.rint`` (beide runden halbe Rappen auf gerade);
* ``a / b`` zweier Ganzzahlen ist die korrekt gerundete Division ihrer
  exakten Gleitkommawerte, wie in Python;
* Summen ueber Buckets laufen in derselben Reihenfolge, die Cholesky-Summe
  beginnt wie ``sum()`` bei 0;
* ``math.exp`` statt ``np.exp`` (dieselbe libm wie die Schleife).

Beleg: ``tests/test_h375_mc_kernel_parity.py`` rechnet die eingefrorene
Schleife (``tests/mc_scalar_reference.py``) und diesen Kern mit denselben
Zufallszahlen und vergleicht das ganze Ergebnis bitgleich.

Die Zufallszahlen zieht ``draw_standard_normals`` (PCG64, antithetisch: Pfad
``i`` und ``i + N/2`` haben gespiegelte Ziehungen). Sie haengen nur vom Seed
ab (Schema v3, Common Random Numbers), nie von der Strategie.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from core.bucket_apportionment import largest_remainder
from services.drawdown_refinement import (  # noqa: F401 (Pfad-Statistik des Kerns, Re-Export)
    DRAWDOWN_REFINEMENT_MODEL_VERSION,
    refine_max_drawdowns,
)
from services.return_moments import bounded_cornish_fisher
from services.tax.regimes.generic import GenericFlatRateRegime

# Version der Ziehung (Generator, Form, Antithetik). Teil der Reporting-Basis.
MC_DRAW_SCHEME = "pcg64-standard-normal-antithetic-v1"
# Version des Pfadkerns (Fachlogik wie die Schleife bis 2404bf78).
MC_KERNEL_MODEL_VERSION = "allocation-mc-vector-kernel-v1"

# Reihenfolge, in der ein Abfluss die Buckets leert -- wie
# ``_apply_cashflow_to_bucket_values``.
_WITHDRAWAL_ORDER = ("liquidity", "bonds", "equities", "alternatives", "real_estate")

_INT64_SAFE = 2 ** 62
# A1212 A10: Grenzen des belegten Bereichs (Kern = Schleife bitgleich).
MC_KERNEL_MAX_INPUT_RAPPEN = 10 ** 14  # CHF 1 Bio.; belegt bis CHF 500 Mrd., Abweichung ab CHF 5 Bio.
_FLOAT_EXACT_LIMIT = float(2 ** 53)


class MonteCarloRangeError(ValueError):
    """Typisierte Sperre: Eingabe oder Zwischenwert ausserhalb des Bereichs,
    in dem der Kern bitgleich zur Python-Rechnung ist (A1212 A10)."""

    reason_code = "MC_KERNEL_RANGE"


def draw_standard_normals(seed: int, simulations: int, years: int, n_assets: int) -> np.ndarray:
    """Unabhaengige Standardnormal-Ziehungen ``(Pfade, Jahre, Klassen)``.

    Antithetisch: die erste Haelfte wird gezogen, die zweite ist ihr
    Spiegelbild (``-z``). Bei ungerader Pfadzahl entfaellt der letzte
    Spiegelpfad. Die Ziehung haengt nur von ``seed`` und der Form ab."""
    simulations = int(simulations)
    half = (simulations + 1) // 2
    generator = np.random.Generator(np.random.PCG64(int(seed)))
    base = generator.standard_normal((half, int(years), int(n_assets)))
    return np.concatenate((base, -base), axis=0)[:simulations]


def _exp(values: np.ndarray) -> np.ndarray:
    """``math.exp`` elementweise (bitgleich zur Schleife, plattformunabhaengig
    von der SIMD-Implementierung von ``np.exp``)."""
    flat = np.fromiter(map(math.exp, values.ravel().tolist()), dtype=np.float64, count=values.size)
    return flat.reshape(values.shape)


def _rint(values: np.ndarray) -> np.ndarray:
    # A1212 A10: nie still ueberlaufen (astype(int64) einer Zahl >= 2**63 oder
    # inf ist undefiniert); ab 2**53 ist die Gleitkommazahl keine exakte
    # Rappenzahl mehr -> Sperre statt Abweichung von der Python-Rechnung.
    if values.size and not (np.isfinite(values).all() and float(np.abs(values).max()) < _FLOAT_EXACT_LIMIT):
        raise MonteCarloRangeError("Zwischenwert der Simulation ausserhalb des exakt rechenbaren Bereichs")
    return np.rint(values).astype(np.int64)


def _check_input_range(*groups) -> None:
    """A1212 A10: Startbestaende, Cashflows, Reserve und Fundament unter
    ``MC_KERNEL_MAX_INPUT_RAPPEN`` (Betrag je Wert und Summe der Startwerte)."""
    for group in groups:
        if group is None:
            continue
        values = list(group.values()) if isinstance(group, dict) else list(group)
        flat = [abs(int(v or 0)) for v in values]
        if flat and (max(flat) >= MC_KERNEL_MAX_INPUT_RAPPEN or (isinstance(group, dict) and sum(flat) >= MC_KERNEL_MAX_INPUT_RAPPEN)):
            raise MonteCarloRangeError("Eingabe der Simulation ausserhalb des belegten Bereichs (ab CHF 1 Bio.)")


class PathColumns:
    """Pfadwerte je Spalte (Jahr) als ``int64``-Matrix ``(Spalten, Pfade)``.

    Verhaelt sich fuer die Auswertung wie die bisherige Liste von Spalten:
    ``len()`` ist die Spaltenzahl, ``cols[c]`` liefert die Spalte als Liste von
    Python-Ganzzahlen. Spalten ohne simuliertes Jahr (Horizont ohne Cashflow-
    Reihe) sind leer wie zuvor."""

    __slots__ = ("matrix", "_columns", "_sorted")

    def __init__(self, matrix: np.ndarray, columns: int | None = None):
        self.matrix = matrix
        self._columns = int(matrix.shape[0] if columns is None else columns)
        self._sorted = None

    def sorted_rows(self) -> list[np.ndarray]:
        """Jede Spalte aufsteigend als float64 (einmal sortiert, fuer alle
        Quantile wiederverwendet)."""
        if self._sorted is None:
            ordered = np.sort(self.matrix.astype(np.float64), axis=1)
            self._sorted = [ordered[i] for i in range(ordered.shape[0])] + [
                np.zeros(0, dtype=np.float64) for _ in range(self._columns - ordered.shape[0])
            ]
        return self._sorted

    def __len__(self) -> int:
        return self._columns

    def row(self, index: int) -> np.ndarray:
        if index < 0:
            index += self._columns
        if not 0 <= index < self._columns:
            raise IndexError(index)
        if index >= self.matrix.shape[0]:
            return np.zeros(0, dtype=np.int64)
        return self.matrix[index]

    def __getitem__(self, index):
        if isinstance(index, slice):
            return [self[i] for i in range(*index.indices(self._columns))]
        return self.row(int(index)).tolist()

    def __iter__(self):
        for index in range(self._columns):
            yield self[index]

    def rows(self):
        for index in range(self._columns):
            yield self.row(index)


# ---------------------------------------------------------------------------
# Bucket-Operationen (Zeilen = Pfade, Spalten = BUCKET_FIELDS)
# ---------------------------------------------------------------------------

def _grow(values: np.ndarray, growth: np.ndarray) -> np.ndarray:
    return _rint(np.maximum(values, 0) * growth)


def _deduct_amount(values: np.ndarray, amount) -> np.ndarray:
    """``_deduct_amount_from_bucket_values`` je Pfad; aendert ``values``."""
    n = values.shape[0]
    amount = np.maximum(0, np.broadcast_to(np.asarray(amount, dtype=np.int64), (n,))).astype(np.int64)
    gross = values.sum(axis=1)
    active = (amount > 0) & (gross > 0)
    out = amount.copy()
    if active.any():
        take = np.minimum(amount[active], gross[active])
        factor = 1.0 - take / gross[active]
        reduced = _rint(np.maximum(values[active], 0) * factor[:, None])
        values[active] = reduced
        out[active] = amount[active] - (gross[active] - reduced.sum(axis=1))
    return out


def _fee_amount(start_of_year: np.ndarray, rate: float) -> np.ndarray:
    return _rint(np.maximum(0, start_of_year) * float(rate))


def _flat_wealth_tax_rate_bps(contract, year_index: int) -> float | None:
    """Satz einer Pauschal-Vermoegenssteuer (unabhaengig vom Vermoegen), sonst
    None. Dann rechnet ``_path_tax_amounts`` dieselbe Formel wie
    ``ReportWealthTaxContract.annual_tax_rappen`` fuer alle Pfade zugleich."""
    regime = contract.tax_regime
    cls = type(regime)
    if contract.dividend_yield_bps_per_bucket:
        return None
    if not isinstance(regime, GenericFlatRateRegime):
        return None
    for name in ("annual_wealth_tax", "_make_result", "supports_wealth_tax"):
        if getattr(cls, name) is not getattr(GenericFlatRateRegime, name):
            return None
    if not getattr(regime, "supports_wealth_tax", False):
        return 0.0
    return float(regime.annual_wealth_tax(contract.tax_context(year_index, 1.0)).effective_bps)


def _path_tax_amounts(contract, year_index: int, values: np.ndarray, wealth: np.ndarray,
                      mask: np.ndarray, bucket_fields) -> np.ndarray:
    amounts = np.zeros(values.shape[0], dtype=np.float64)
    if not mask.any():
        return amounts
    rate_bps = _flat_wealth_tax_rate_bps(contract, year_index)
    if rate_bps is not None:
        w = wealth[mask].astype(np.float64)
        remaining = w * (1.0 - rate_bps / 10000.0) if rate_bps > 0 else w
        amounts[mask] = np.where(w <= 0, 0.0, (w - remaining) * contract.first_year_tax_share(year_index))
        return amounts
    for index in np.flatnonzero(mask).tolist():
        row = {key: int(values[index, j]) for j, key in enumerate(bucket_fields)}
        amounts[index] = float(contract.annual_tax_rappen(year_index, row, int(wealth[index])))
    return amounts


def _path_tax(values: np.ndarray, deficit: np.ndarray, contract, year_index: int, bucket_fields) -> np.ndarray:
    """``_deduct_path_wealth_tax`` je Pfad; Rueckgabe: bezahlte Steuer."""
    gross = values.sum(axis=1)
    wealth = gross - np.maximum(0, deficit)
    mask = (gross > 0) & (wealth > 0)
    amounts = _path_tax_amounts(contract, year_index, values, wealth, mask, bucket_fields)
    mask &= amounts > 0
    paid = np.zeros(values.shape[0], dtype=np.int64)
    if mask.any():
        factor = 1.0 - amounts[mask] / gross[mask]
        reduced = _rint(np.maximum(values[mask], 0) * factor[:, None])
        values[mask] = reduced
        paid[mask] = gross[mask] - reduced.sum(axis=1)
    return paid


def _apply_cashflow(values: np.ndarray, cashflow, outstanding: np.ndarray, columns: dict[str, int]) -> np.ndarray:
    """``_apply_cashflow_to_bucket_values`` je Pfad; Rueckgabe wie dort das
    vorzeichenbehaftete Delta fuer den Defizit-Zaehler."""
    n = values.shape[0]
    amount = np.broadcast_to(np.asarray(cashflow, dtype=np.int64), (n,))
    delta = np.zeros(n, dtype=np.int64)
    positive = amount >= 0
    liquidity = columns["liquidity"]
    if positive.any():
        repayment = np.minimum(np.maximum(0, outstanding[positive]), amount[positive])
        values[positive, liquidity] += amount[positive] - repayment
        delta[positive] = -repayment
    negative = ~positive
    if negative.any():
        remaining = -amount[negative]
        sub = values[negative]
        for key in _WITHDRAWAL_ORDER:
            j = columns[key]
            available = np.maximum(0, sub[:, j])
            active = (available > 0) & (remaining > 0)
            used = np.minimum(available, remaining)
            sub[:, j] = np.where(active, available - used, sub[:, j])
            remaining = np.where(active, remaining - used, remaining)
        values[negative] = sub
        delta[negative] = remaining
    return delta


def _band_breached(values: np.ndarray, minimums: np.ndarray, maximums: np.ndarray) -> np.ndarray:
    """Mindestens ein Bucket ausserhalb seines Bandes (``outside_band``,
    Kreuzprodukt auf den Originalbetraegen, Total = Summe der Bestaende >= 0)."""
    clipped = np.maximum(values, 0)
    total = clipped.sum(axis=1)
    empty = total <= 0
    scaled = np.where(empty[:, None], 0, clipped * 10_000)
    total = np.where(empty, 1, total)[:, None]
    return ((scaled < minimums[None, :] * total) | (scaled > maximums[None, :] * total)).any(axis=1)


@dataclass(frozen=True)
class _Apportionment:
    """Groesste Reste (``core.bucket_apportionment.largest_remainder``) fuer
    feste Gewichte: Gleichstand beim Rest -> groesseres Gewicht, dann
    Bucket-Reihenfolge."""

    weights: np.ndarray
    weight_sum: int
    tie_priority: np.ndarray = field(repr=False)

    @classmethod
    def build(cls, weights: list[int]) -> "_Apportionment":
        if any(int(w) < 0 for w in weights):
            raise ValueError(f"Gewicht muss >= 0 sein, erhalten {weights!r}.")
        order = sorted(range(len(weights)), key=lambda i: (-int(weights[i]), i))
        priority = np.empty(len(weights), dtype=np.int64)
        for rank, index in enumerate(order):
            priority[index] = len(weights) - 1 - rank
        return cls(np.asarray(weights, dtype=np.int64), int(sum(int(w) for w in weights)), priority)

    def apportion(self, total: np.ndarray) -> np.ndarray:
        n, k = total.shape[0], self.weights.shape[0]
        if self.weight_sum <= 0:
            return np.zeros((n, k), dtype=np.int64)
        if int(total.max(initial=0)) * int(self.weights.max(initial=0)) >= _INT64_SAFE:
            return self._apportion_exact(total)
        product = total[:, None] * self.weights[None, :]
        quota, remainder = np.divmod(product, self.weight_sum)
        missing = total - quota.sum(axis=1)
        if not missing.any():
            return quota
        score = remainder * k + self.tie_priority[None, :]
        order = np.argsort(-score, axis=1, kind="stable")
        ranks = np.empty_like(order)
        np.put_along_axis(ranks, order, np.broadcast_to(np.arange(k), order.shape).copy(), axis=1)
        return quota + (ranks < missing[:, None]).astype(np.int64)

    def _apportion_exact(self, total: np.ndarray) -> np.ndarray:
        keys = [str(i) for i in range(self.weights.shape[0])]
        weights = {key: int(w) for key, w in zip(keys, self.weights.tolist())}
        out = np.zeros((total.shape[0], len(keys)), dtype=np.int64)
        for row, value in enumerate(total.tolist()):
            result = largest_remainder(int(value), weights, keys)
            out[row] = [result[key] for key in keys]
        return out


@dataclass(frozen=True)
class RebalanceRule:
    mode: str
    apportionment: _Apportionment
    minimums: np.ndarray
    maximums: np.ndarray
    transaction_cost_bps: int


def _rebalance(values: np.ndarray, rule: RebalanceRule) -> np.ndarray:
    """Band-/Kalender-Rebalancing mit Transaktionskosten; gibt die neuen
    Bucketwerte zurueck (Zeilen ohne Ausloeser unveraendert)."""
    if rule.mode not in ("bands", "calendar"):
        return values
    if rule.mode == "calendar":
        mask = np.ones(values.shape[0], dtype=bool)
    else:
        mask = _band_breached(values, rule.minimums, rule.maximums)
    if not mask.any():
        return values
    sub = values[mask]
    total = np.maximum(sub, 0).sum(axis=1)
    target = rule.apportionment.apportion(total)
    turnover = _rint(np.abs(target - sub).sum(axis=1) / 2)
    if rule.transaction_cost_bps > 0:
        charged = turnover > 0
        if charged.any():
            cost = _rint(turnover[charged] * int(rule.transaction_cost_bps) / 10000)
            after = np.maximum(1, target[charged].sum(axis=1))
            target[charged] = np.maximum(0, _rint(target[charged] * (1 - cost / after)[:, None]))
    out = values.copy()
    out[mask] = target
    return out


# ---------------------------------------------------------------------------
# Simulation
# ---------------------------------------------------------------------------

@dataclass
class _PathState:
    values: np.ndarray
    deficit: np.ndarray


def _scope_step(state: _PathState, growth: np.ndarray, cashflow: int, *, rule: RebalanceRule | None,
                tax_contract=None, tax_year: int = 0, carried_tax: np.ndarray | None = None,
                fee_rate: float = 0.0, carried_fee: np.ndarray | None = None,
                fee_base_extra: int = 0, columns: dict[str, int], bucket_fields) -> tuple[np.ndarray, np.ndarray | None]:
    """Ein Jahr eines Scope-Pfads wie ``_scope_year_step`` (Rueckgabe:
    bezahlte Steuer, bezahlte Mandatskosten oder None ohne Satz)."""
    values = state.values
    start_of_year = np.maximum(values, 0).sum(axis=1)
    values[:] = _grow(values, growth)
    fee_paid = None
    if fee_rate:
        fee_paid = _fee_amount(start_of_year + int(fee_base_extra), fee_rate)
        state.deficit += _deduct_amount(values, fee_paid)
    elif carried_fee is not None:
        state.deficit += _deduct_amount(values, carried_fee)
    tax_paid = np.zeros(values.shape[0], dtype=np.int64)
    if tax_contract is not None:
        tax_paid = _path_tax(values, state.deficit, tax_contract, tax_year, bucket_fields)
    elif carried_tax is not None:
        state.deficit += _deduct_amount(values, carried_tax)
    state.deficit += _apply_cashflow(values, cashflow, state.deficit, columns)
    if rule is not None:
        state.values = _rebalance(values, rule)
    return tax_paid, fee_paid


def _strategy_factor(weights: list[int], growth: np.ndarray) -> np.ndarray:
    """``_strategy_growth_factor`` je Pfad (gleiche Summationsreihenfolge)."""
    clipped = [max(0, int(w)) for w in weights]
    total = sum(clipped)
    if total <= 0:
        return np.ones(growth.shape[0], dtype=np.float64)
    acc = 0.0 + clipped[0] * growth[:, 0]
    for j in range(1, len(clipped)):
        acc = acc + clipped[j] * growth[:, j]
    return acc / total


@dataclass
class KernelResult:
    current_by_year: PathColumns
    target_by_year: PathColumns
    total_current_by_year: PathColumns
    total_target_by_year: PathColumns
    target_scope_by_year: list[PathColumns]
    current_scope_by_year: list[PathColumns]
    total_target_scope_by_year: list[PathColumns]
    total_current_scope_by_year: list[PathColumns]
    target_twr_product: np.ndarray
    current_twr_product: np.ndarray
    target_year1_market_value: np.ndarray | None
    current_year1_market_value: np.ndarray | None
    target_year1_factor: np.ndarray
    current_year1_factor: np.ndarray
    target_market_paths: np.ndarray
    current_market_paths: np.ndarray
    # zielwk2 (S-02): Marktfaktor je Spalte und Pfad (Spalte u: u-1 -> u,
    # Zeile 0 = 1) fuer den Bezahlt-Pfad (core.priority_cover).
    target_growth_by_year: np.ndarray | None = None
    current_growth_by_year: np.ndarray | None = None


def simulate_allocation_paths(
    *,
    draws: np.ndarray,
    bucket_fields: tuple[str, ...],
    chol: list[list[float]],
    log_parameters: list[tuple[float, float]],
    use_tail_risk: bool,
    skew_per_bucket: list[float],
    excess_kurt_per_bucket: list[float],
    cashflows: list[int],
    horizon_years: int,
    current_start: dict[str, int],
    target_start: dict[str, int],
    total_current_start: dict[str, int] | None,
    total_target_start: dict[str, int] | None,
    total_current_deficit_start: int,
    targets: dict[str, int],
    minimums: dict[str, int],
    maximums: dict[str, int],
    rebalance_mode: str,
    transaction_cost_bps: int,
    fee_rate: float,
    current_fee_rate: float,
    fee_on_reserve: bool,
    wealth_tax_contract,
    reserve_balance: list[int],
    reserve_releases: list[int],
    goal_scope_outflows: list[list[int]],
    scope_releases: list[list[int]],
    scope_pending_withheld: list[list[int]],
    scope_reserve_balance: list[list[int]],
    foundation_property_series: list[int],
    foundation_pledged_asset_series: list[int],
    foundation_liability_series: list[int],
) -> KernelResult:
    """Alle Pfade auf einmal, Jahr fuer Jahr; Reihenfolge der Schritte wie
    in der bisherigen Schleife (siehe Modul-Docstring)."""
    _check_input_range(current_start, target_start, total_current_start, total_target_start, cashflows,
                       reserve_balance, [total_current_deficit_start], foundation_property_series,
                       foundation_pledged_asset_series, foundation_liability_series, *goal_scope_outflows)
    n = int(draws.shape[0])
    k = len(bucket_fields)
    columns = {key: j for j, key in enumerate(bucket_fields)}
    years = len(cashflows)
    rows = years + 1

    def start_matrix(values: dict[str, int]) -> np.ndarray:
        row = np.asarray([max(0, int(values.get(key, 0))) for key in bucket_fields], dtype=np.int64)
        return np.repeat(row[None, :], n, axis=0)

    zeros = np.zeros(n, dtype=np.int64)
    current = _PathState(start_matrix(current_start), zeros.copy())
    target = _PathState(start_matrix(target_start), zeros.copy())
    has_total = total_current_start is not None
    total_current = _PathState(start_matrix(total_current_start), np.full(n, int(total_current_deficit_start), dtype=np.int64)) if has_total else None
    total_target = _PathState(start_matrix(total_target_start), zeros.copy()) if has_total else None

    scope_count = len(goal_scope_outflows)
    total_scope_count = scope_count if has_total else 0
    target_scopes = [_PathState(target.values.copy(), target.deficit.copy()) for _ in range(scope_count)]
    current_scopes = [_PathState(current.values.copy(), current.deficit.copy()) for _ in range(scope_count)]
    total_target_scopes = [_PathState(total_target.values.copy(), total_target.deficit.copy()) for _ in range(total_scope_count)]
    total_current_scopes = [_PathState(total_current.values.copy(), total_current.deficit.copy()) for _ in range(total_scope_count)]

    def matrix() -> np.ndarray:
        return np.zeros((rows, n), dtype=np.int64)

    current_by_year, target_by_year = matrix(), matrix()
    total_current_by_year = matrix() if has_total else np.zeros((0, n), dtype=np.int64)
    total_target_by_year = matrix() if has_total else np.zeros((0, n), dtype=np.int64)
    target_scope_by_year = [matrix() for _ in range(scope_count)]
    current_scope_by_year = [matrix() for _ in range(scope_count)]
    total_target_scope_by_year = [matrix() for _ in range(total_scope_count)]
    total_current_scope_by_year = [matrix() for _ in range(total_scope_count)]

    if has_total:
        foundation0 = (int(foundation_property_series[0]) + int(foundation_pledged_asset_series[0])
                       - int(foundation_liability_series[0]))
        total_current_by_year[0] = total_current.values.sum(axis=1) - total_current.deficit + foundation0
        total_target_by_year[0] = total_target.values.sum(axis=1) - total_target.deficit + foundation0
    current_by_year[0] = current.values.sum(axis=1) - current.deficit
    target_by_year[0] = target.values.sum(axis=1) - target.deficit + int(reserve_balance[0])
    for s in range(scope_count):
        target_scope_by_year[s][0] = target_by_year[0] - int(scope_pending_withheld[s][0])
        current_scope_by_year[s][0] = current_by_year[0]
    for s in range(total_scope_count):
        total_target_scope_by_year[s][0] = total_target_by_year[0] - int(scope_pending_withheld[s][0])
        total_current_scope_by_year[s][0] = total_current_by_year[0]

    current_start_total = max(1, int(current.values[0].sum())) if n else 1
    target_start_total = max(1, int(target.values[0].sum())) if n else 1
    target_strategy_weights = [max(0, int(targets.get(key, 0))) for key in bucket_fields]
    current_start_row = [int(v) for v in current.values[0].tolist()] if n else [0] * k
    current_strategy_weights = current_start_row if sum(current_start_row) > 0 else list(target_strategy_weights)

    rule = RebalanceRule(
        mode=rebalance_mode,
        apportionment=_Apportionment.build([int(targets.get(key, 0) or 0) for key in bucket_fields]),
        minimums=np.asarray([int(minimums.get(key, 0)) for key in bucket_fields], dtype=np.int64),
        maximums=np.asarray([int(maximums.get(key, 0)) for key in bucket_fields], dtype=np.int64),
        transaction_cost_bps=int(transaction_cost_bps),
    )

    target_twr = np.ones(n, dtype=np.float64)
    current_twr = np.ones(n, dtype=np.float64)
    target_market = np.empty((n, rows), dtype=np.float64)
    current_market = np.empty((n, rows), dtype=np.float64)
    target_market[:, 0] = float(target_start_total)
    current_market[:, 0] = float(current_start_total)
    target_index = target_market[:, 0].copy()
    current_index = current_market[:, 0].copy()
    target_y1_value = current_y1_value = None
    target_y1_factor = np.ones(n, dtype=np.float64)
    current_y1_factor = np.ones(n, dtype=np.float64)
    target_growth = np.ones((rows, n), dtype=np.float64)
    current_growth = np.ones((rows, n), dtype=np.float64)

    locations = [float(loc) for loc, _scale in log_parameters]
    scales = [float(scale) for _loc, scale in log_parameters]

    for year_index, contribution in enumerate(cashflows, start=1):
        contribution = int(contribution or 0)
        target_pre_raw = target.values.sum(axis=1)
        current_pre_raw = current.values.sum(axis=1)
        indep = draws[:, year_index - 1, :]
        exponent = np.empty((n, k), dtype=np.float64)
        for i in range(k):
            corr = 0.0 + chol[i][0] * indep[:, 0]
            for j in range(1, i + 1):
                corr = corr + chol[i][j] * indep[:, j]
            if use_tail_risk:
                corr = np.asarray(bounded_cornish_fisher(corr, skew_per_bucket[i], excess_kurt_per_bucket[i]), dtype=np.float64)
            exponent[:, i] = locations[i] + scales[i] * corr
        growth = _exp(exponent)
        current.values = _grow(current.values, growth)
        target.values = _grow(target.values, growth)
        if has_total:
            total_current.values = _grow(total_current.values, growth)
            total_target.values = _grow(total_target.values, growth)

        target_fee_paid = current_fee_paid = None
        if fee_rate or current_fee_rate:
            target_fee_base = target_pre_raw + (int(reserve_balance[year_index - 1]) if fee_on_reserve else 0)
            if fee_rate:
                target_fee_paid = _fee_amount(target_fee_base, fee_rate)
                target.deficit += _deduct_amount(target.values, target_fee_paid)
            if current_fee_rate:
                current_fee_paid = _fee_amount(current_pre_raw, current_fee_rate)
                current.deficit += _deduct_amount(current.values, current_fee_paid)
            if has_total:
                if current_fee_paid is not None:
                    total_current.deficit += _deduct_amount(total_current.values, current_fee_paid)
                if target_fee_paid is not None:
                    total_target.deficit += _deduct_amount(total_target.values, target_fee_paid)

        target_post = target.values.sum(axis=1)
        current_post = current.values.sum(axis=1)
        target_factor = np.where(
            target_pre_raw > 0, target_post / np.maximum(1, target_pre_raw),
            _strategy_factor(target_strategy_weights, growth),
        )
        current_factor = np.where(
            current_pre_raw > 0, current_post / np.maximum(1, current_pre_raw),
            _strategy_factor(current_strategy_weights, growth),
        )
        target_twr *= target_factor
        current_twr *= current_factor
        target_growth[year_index] = target_factor
        current_growth[year_index] = current_factor
        target_index *= target_factor
        current_index *= current_factor
        target_market[:, year_index] = target_index
        current_market[:, year_index] = current_index
        if year_index == 1:
            target_y1_value = target_post.copy()
            current_y1_value = current_post.copy()
            target_y1_factor = target_factor.copy()
            current_y1_factor = current_factor.copy()

        target_replaced_tax = current_replaced_tax = 0
        target_tax_paid = current_tax_paid = None
        if wealth_tax_contract is not None:
            tax_year = year_index - 1
            target_tax_paid = _path_tax(target.values, target.deficit, wealth_tax_contract, tax_year, bucket_fields)
            current_tax_paid = _path_tax(current.values, current.deficit, wealth_tax_contract, tax_year, bucket_fields)
            if has_total:
                total_current.deficit += _deduct_amount(total_current.values, current_tax_paid)
                total_target.deficit += _deduct_amount(total_target.values, target_tax_paid)
            target_replaced_tax = int(wealth_tax_contract.replaced_tax_rappen(
                tax_year, current=False, reserve_rappen=reserve_balance[tax_year],
            ))
            current_replaced_tax = int(wealth_tax_contract.replaced_tax_rappen(tax_year, current=True))

        current.deficit += _apply_cashflow(current.values, contribution - current_replaced_tax, current.deficit, columns)
        target.deficit += _apply_cashflow(
            target.values, contribution - target_replaced_tax + int(reserve_releases[year_index - 1]),
            target.deficit, columns,
        )
        if has_total:
            total_current.deficit += _apply_cashflow(
                total_current.values, contribution - current_replaced_tax, total_current.deficit, columns,
            )
            total_target.deficit += _apply_cashflow(
                total_target.values, contribution - target_replaced_tax, total_target.deficit, columns,
            )
        if rebalance_mode in ("bands", "calendar"):
            target.values = _rebalance(target.values, rule)
            if has_total:
                total_target.values = _rebalance(total_target.values, rule)

        current_by_year[year_index] = current.values.sum(axis=1) - current.deficit
        target_by_year[year_index] = target.values.sum(axis=1) - target.deficit + int(reserve_balance[year_index])

        scope_tax_year = year_index - 1
        target_scope_tax = [None] * scope_count
        current_scope_tax = [None] * scope_count
        target_scope_fee = [None] * scope_count
        current_scope_fee = [None] * scope_count
        for s, outflows in enumerate(goal_scope_outflows):
            outflow = int(outflows[year_index - 1])
            target_scope_tax[s], target_scope_fee[s] = _scope_step(
                target_scopes[s], growth,
                contribution - target_replaced_tax + int(scope_releases[s][year_index - 1]) - outflow,
                rule=rule, tax_contract=wealth_tax_contract, tax_year=scope_tax_year,
                fee_rate=fee_rate,
                fee_base_extra=int(reserve_balance[year_index - 1]) if fee_on_reserve else 0,
                columns=columns, bucket_fields=bucket_fields,
            )
            target_scope_by_year[s][year_index] = (
                target_scopes[s].values.sum(axis=1) - target_scopes[s].deficit + int(scope_reserve_balance[s][year_index])
            )
            current_scope_tax[s], current_scope_fee[s] = _scope_step(
                current_scopes[s], growth, contribution - current_replaced_tax - outflow,
                rule=None, tax_contract=wealth_tax_contract, tax_year=scope_tax_year,
                fee_rate=current_fee_rate, columns=columns, bucket_fields=bucket_fields,
            )
            current_scope_by_year[s][year_index] = current_scopes[s].values.sum(axis=1) - current_scopes[s].deficit
        if has_total:
            foundation_net = (
                int(foundation_property_series[year_index]) + int(foundation_pledged_asset_series[year_index])
                - int(foundation_liability_series[year_index])
            )
            total_current_by_year[year_index] = total_current.values.sum(axis=1) - total_current.deficit + foundation_net
            total_target_by_year[year_index] = total_target.values.sum(axis=1) - total_target.deficit + foundation_net
            for s, outflows in enumerate(goal_scope_outflows):
                cashflow = contribution - int(outflows[year_index - 1])
                withheld = int(reserve_releases[year_index - 1]) - int(scope_releases[s][year_index - 1])
                _scope_step(
                    total_target_scopes[s], growth, cashflow - target_replaced_tax - withheld,
                    rule=rule, carried_tax=target_scope_tax[s] if wealth_tax_contract is not None else None,
                    carried_fee=target_scope_fee[s], columns=columns, bucket_fields=bucket_fields,
                )
                total_target_scope_by_year[s][year_index] = (
                    total_target_scopes[s].values.sum(axis=1) - total_target_scopes[s].deficit + foundation_net
                    - int(scope_pending_withheld[s][year_index])
                )
                _scope_step(
                    total_current_scopes[s], growth, cashflow - current_replaced_tax,
                    rule=None, carried_tax=current_scope_tax[s] if wealth_tax_contract is not None else None,
                    carried_fee=current_scope_fee[s], columns=columns, bucket_fields=bucket_fields,
                )
                total_current_scope_by_year[s][year_index] = (
                    total_current_scopes[s].values.sum(axis=1) - total_current_scopes[s].deficit + foundation_net
                )

    columns_total = int(horizon_years) + 1
    filled = years + 1

    def cols(m: np.ndarray) -> PathColumns:
        return PathColumns(m[:filled], columns_total)

    return KernelResult(
        current_by_year=cols(current_by_year),
        target_by_year=cols(target_by_year),
        total_current_by_year=cols(total_current_by_year) if has_total else PathColumns(np.zeros((0, n), dtype=np.int64), columns_total),
        total_target_by_year=cols(total_target_by_year) if has_total else PathColumns(np.zeros((0, n), dtype=np.int64), columns_total),
        target_scope_by_year=[cols(m) for m in target_scope_by_year],
        current_scope_by_year=[cols(m) for m in current_scope_by_year],
        total_target_scope_by_year=[cols(m) for m in total_target_scope_by_year],
        total_current_scope_by_year=[cols(m) for m in total_current_scope_by_year],
        target_twr_product=target_twr,
        current_twr_product=current_twr,
        target_year1_market_value=target_y1_value,
        current_year1_market_value=current_y1_value,
        target_year1_factor=target_y1_factor,
        current_year1_factor=current_y1_factor,
        target_market_paths=target_market[:, :filled],
        current_market_paths=current_market[:, :filled],
        target_growth_by_year=target_growth[:filled],
        current_growth_by_year=current_growth[:filled],
    )


# ---------------------------------------------------------------------------
# Auswertung je Pfad (bitgleich zu den Listen-Helfern der Simulation)
# ---------------------------------------------------------------------------

def first_depletion_offsets(columns: PathColumns, has_start: bool) -> list[int | None]:
    """``_first_depletion_offset`` fuer alle Pfade: erste Spalte mit
    Pfad-Total <= 0 (Spalte 0 nur mit Startbestand)."""
    m = columns.matrix
    n = m.shape[1]
    if m.shape[0] == 0:
        return [None] * n
    hit = m <= 0
    if not has_start:
        hit[0] = False
    any_hit = hit.any(axis=0)
    first = hit.argmax(axis=0)
    return [int(f) if a else None for f, a in zip(first.tolist(), any_hit.tolist())]


def _allocate_rank_unpaid(unpaid: np.ndarray, members, own_key) -> np.ndarray:
    """``_allocate_rank_unpaid_rappen(...)[own_key]`` je Pfad."""
    ordered = sorted((key, int(due)) for key, due in members)
    group_due = sum(due for _key, due in ordered)
    n = unpaid.shape[0]
    if group_due <= 0:
        return np.zeros(n, dtype=np.int64)
    capped = np.maximum(0, np.minimum(unpaid, group_due))
    if group_due * group_due >= _INT64_SAFE:
        capped_obj = capped.astype(object)
        dues = [due for _key, due in ordered]
    else:
        capped_obj = capped
        dues = [np.int64(due) for _key, due in ordered]
    shares = [capped_obj * due // group_due for due in dues]
    remainders = [capped_obj * due % group_due for due in dues]
    rest = capped_obj - sum(shares)
    own_index = next(i for i, (key, _due) in enumerate(ordered) if key == own_key)
    own_rem = remainders[own_index]
    # Rang des eigenen Ziels: groesserer Rest zuerst, bei Gleichstand der
    # hoehere Schluessel (wie die zweifache Sortierung der Listenfassung).
    ahead = np.zeros(n, dtype=np.int64)
    for i, (key, _due) in enumerate(ordered):
        if i == own_index:
            continue
        rem = remainders[i]
        if key > own_key:
            ahead += np.asarray(rem >= own_rem, dtype=np.int64)
        else:
            ahead += np.asarray(rem > own_rem, dtype=np.int64)
    own = shares[own_index] + np.asarray(ahead < np.asarray(rest, dtype=np.int64), dtype=np.int64)
    own = np.asarray(own, dtype=np.int64)
    return np.where(capped > 0, own, 0)


def paid_on_time(plan_entry: dict, matrix: np.ndarray, *, charges: dict | None = None) -> np.ndarray:
    """``_paid_on_time_rappen`` fuer alle Pfade (Spalten x Pfade). zielwk2
    (S-02 Bezahlt-Pfad): ``charges`` = unbezahlter Gruppenbetrag je eigener
    Faelligkeit und Pfad (``core.priority_cover.rank_group_charges``); ohne
    nur fuer einen Rang ohne hoeher priorisierte Ziele (Defizitzuwachs)."""
    if charges is None and plan_entry.get("higher_groups"):
        raise ValueError("Rang mit hoeher priorisierten Zielen braucht die Gruppenanlastung (charges)")
    n = matrix.shape[1]
    paid = np.zeros(n, dtype=np.int64)
    own_key = plan_entry.get("member_key")
    members_by_column = plan_entry.get("rank_members_by_column") or {}
    for column, own_due in plan_entry["own_by_column"].items():
        own_due = int(own_due)
        if charges is not None:
            new_unpaid = np.asarray(charges.get(column, np.zeros(n, dtype=np.int64)), dtype=np.int64)
        else:
            deficit_now = np.maximum(0, -matrix[column])
            deficit_before = np.maximum(0, -matrix[column - 1]) if column - 1 >= 0 else np.zeros(n, dtype=np.int64)
            new_unpaid = np.maximum(0, deficit_now - deficit_before)
        unpaid_paths = new_unpaid > 0
        if not unpaid_paths.any():
            paid += own_due
            continue
        members = members_by_column.get(column)
        if members is None:
            rank_due = max(own_due, int(plan_entry["rank_by_column"].get(column) or own_due))
            if rank_due != own_due:
                raise ValueError("rank_members_by_column fehlt fuer eine geteilte Ranggruppe")
            members = ((own_key, own_due),)
        own_unpaid = _allocate_rank_unpaid(new_unpaid, members, own_key)
        paid += own_due - np.where(unpaid_paths, own_unpaid, 0)
    return paid
