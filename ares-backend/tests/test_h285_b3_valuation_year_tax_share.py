"""B3 (Codex H-285-Antwort / H-287): ein gemeinsamer Zeitanteil fuer die
ersetzte statische Steuerschaetzung und den dynamischen Steuerabzug.

H285-01 zaehlt die geschaetzte Vermoegenssteuer (undatierter Jahresposten) im
Stichtagsjahr nur fuer die Restmonate. Der Solver entfernt diese Scheibe aus
seinem Cashflow und zieht die Steuer dynamisch ab -- vorher im Jahr t = 0 fuer
das ganze Jahr. Codex-Probe ``tax`` (synthetisch, 100 bps, 120'000 Rp):
Ganzjahr statisch/dynamisch 1'200/1'200 Rp, Dezember 100/1'200 Rp.

Jetzt traegt der dynamische Abzug im Jahr t = 0 denselben Anteil
``Monate / 12`` (Restmonate, Stichtagsmonat inklusive). Wertentwicklung und
Dividendenertrag bleiben ein voller Jahresschritt; gekuerzt wird nur der
Steuerabzug. Planungsannahme der Projektion, keine Steuerrechnung.
"""
from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import numpy as np
import pytest

from services.cashflow_timeline import valuation_year_months, valuation_year_share
from services.optimizer.scenario_engine import (
    N_BUCKETS,
    first_year_tax_share_of,
    simulate_wealth_paths,
)
from services.portfolio_engine_optimizer_integration import _build_tax_solver_kwargs
from services.valuation_clock import bound_valuation_date

WEALTH = 120_000  # Rappen; Codex-Probe (kein echter Steuersatz)
RATE_BPS = 100.0


class _FlatRegime:
    supports_wealth_tax = True

    def __init__(self, dividend_bps: float = 0.0):
        self._dividend_bps = dividend_bps

    def annual_wealth_tax(self, ctx):
        return SimpleNamespace(effective_bps=RATE_BPS)

    def dividend_tax(self, ctx, income):
        return SimpleNamespace(effective_bps=self._dividend_bps)


_DEFAULT = object()


def _paths(*, months=12, horizon=3, growth=1.0, cashflows=None, regime=None, **extra):
    weights = np.zeros(N_BUCKETS)
    weights[0] = 1.0
    returns = np.full((2, horizon, N_BUCKETS), growth)
    kwargs = dict(
        initial_wealth_rappen=WEALTH, weights=weights, return_paths=returns,
        cashflow_series_rappen=cashflows or [0] * horizon,
        tax_regime=regime or _FlatRegime(), base_calendar_year=2026,
    )
    if months is not _DEFAULT:
        kwargs["first_year_tax_months"] = months
    kwargs.update(extra)
    return simulate_wealth_paths(**kwargs)


@pytest.mark.parametrize("months", range(0, 13))
def test_dynamic_tax_of_the_valuation_year_equals_the_static_share(months):
    """Statische Scheibe und dynamischer Abzug im Jahr t = 0: derselbe Betrag
    (Rendite 0; die statische Scheibe rundet kaufmaennisch auf Rappen)."""
    annual_static = int(round(WEALTH * RATE_BPS / 10000))
    assert annual_static == 1_200
    static_share = valuation_year_share(annual_static, months)
    wealth = _paths(months=months)
    dynamic = WEALTH - wealth[0, 1]
    assert dynamic == pytest.approx(annual_static * months / 12, abs=1e-9)
    assert round(dynamic) == static_share  # Dezember: 100 statt vorher 1'200


def test_december_valuation_date_by_hand():
    wealth = _paths(months=1)
    assert wealth[0, 1] == pytest.approx(119_900.0)  # 120'000 - 100 (vorher 118'800)
    # Folgejahre unveraendert ganzjaehrig: 119'900 x 0.99 = 118'701.
    assert wealth[0, 2] == pytest.approx(119_900.0 * 0.99)
    assert wealth[0, 3] == pytest.approx(119_900.0 * 0.99 * 0.99)


def test_full_year_is_bit_identical_to_the_call_without_the_parameter():
    default = _paths(months=_DEFAULT, growth=1.03, cashflows=[5_000, -2_000, 0])
    explicit = _paths(months=12, growth=1.03, cashflows=[5_000, -2_000, 0])
    assert np.array_equal(default, explicit)


def test_growth_is_a_full_annual_step_only_the_tax_is_prorated():
    """Zeitbasis ausdruecklich: Wertentwicklung im Stichtagsjahr = voller
    Jahresschritt; der Steuerabzug auf dem gewachsenen Vermoegen x Monate/12.
    3 % Rendite, 3 Restmonate: 120'000 x 1.03 = 123'600; Steuer 1'236 x 3/12 =
    309; Stand 123'291."""
    wealth = _paths(months=3, growth=1.03)
    assert wealth[0, 1] == pytest.approx(123_600.0 - 309.0)


def test_dividend_tax_carries_the_same_share():
    """Dividendensteuer und Vermoegenssteuer bilden EINEN Abzug mit EINEM
    Anteil. Rendite 0, Dividendenrendite 200 bps, Dividendensteuer 3'500 bps:
    Drag 200 x 0.35 = 70 bps -> 120'000 x 0.993 = 119'160; Vermoegenssteuer
    1 % -> 117'968.40; Abzug ganzjaehrig 2'031.60, bei 6 Monaten 1'015.80."""
    dividend_yield = np.zeros(N_BUCKETS)
    dividend_yield[0] = 200.0
    regime = _FlatRegime(dividend_bps=3_500.0)
    full = _paths(months=12, regime=regime, dividend_yield_bps_per_bucket=dividend_yield)
    half = _paths(months=6, regime=regime, dividend_yield_bps_per_bucket=dividend_yield)
    assert WEALTH - full[0, 1] == pytest.approx(2_031.60)
    assert WEALTH - half[0, 1] == pytest.approx(1_015.80)


def test_negative_wealth_is_not_taxed_in_any_share():
    weights = np.zeros(N_BUCKETS)
    weights[0] = 1.0
    wealth = simulate_wealth_paths(
        initial_wealth_rappen=-5_000, weights=weights, return_paths=np.ones((2, 2, N_BUCKETS)),
        cashflow_series_rappen=[0, 0], tax_regime=_FlatRegime(), first_year_tax_months=3,
    )
    assert np.array_equal(wealth, np.full((2, 3), -5_000.0))


@pytest.mark.parametrize("bad", [None, True, 1.5, "12", -1, 13])
def test_invalid_share_fails_closed(bad):
    with pytest.raises(ValueError):
        first_year_tax_share_of(bad)
    with pytest.raises(ValueError):
        _paths(months=bad)


def test_retained_replay_context_carries_the_share():
    from services.optimizer.retained_simulation_context import retained

    assert retained(_paths(months=4))["first_year_tax_months"] == 4


def _mandate(**kw):
    base = dict(
        tax_jurisdiction="CH-ZH", tax_overrides_json=None, opened_at="2020-01-15",
        client_birth_year=None, retirement_year=None,
    )
    base.update(kw)
    return SimpleNamespace(**base)


@pytest.mark.parametrize(
    "day, months",
    [(date(2026, 1, 1), 12), (date(2026, 3, 27), 10), (date(2026, 12, 14), 1), (date(2026, 12, 31), 1)],
)
def test_solver_kwargs_carry_the_remaining_months_of_the_bound_valuation_date(day, months):
    with bound_valuation_date(day):
        kwargs = _build_tax_solver_kwargs(_mandate())
        assert kwargs["base_calendar_year"] == 2026
        assert kwargs["first_year_tax_months"] == months == valuation_year_months(2026)


def test_without_tax_basis_there_is_no_share():
    with bound_valuation_date(date(2026, 12, 14)):
        assert _build_tax_solver_kwargs(_mandate(tax_jurisdiction=None)) == {}


def test_scope_replay_uses_the_share_of_the_joint_path():
    """Ein abweichender Prioritaets-Scope wird direkt neu simuliert
    (``ScopeReplayInputs.simulate``) -- mit demselben Steueranteil wie der
    gemeinsame Pfad, sonst laese ein Ziel eine andere Steuer als der Plan."""
    from services.optimizer import solver
    from services.optimizer.priority_scope import ScopeReplayInputs

    weights = np.zeros(N_BUCKETS)
    weights[0] = 1.0
    replay = ScopeReplayInputs(
        initial_wealth_rappen=WEALTH, weights=weights, return_paths=np.ones((2, 2, N_BUCKETS)),
        cashflow_series_rappen=(0, 0), tax_regime=_FlatRegime(), first_year_tax_months=1,
    )
    scope = replay.simulate(None)
    assert scope[0, 1] == pytest.approx(119_900.0)
    assert scope[0, 2] == pytest.approx(119_900.0 * 0.99)
    assert solver.OptimizerContext.__dataclass_fields__["first_year_tax_months"].default == 12


def test_optimizer_context_simulates_with_the_share():
    """``build_optimizer_context(first_year_tax_months=...)`` -> gemeinsamer
    Pfad und Scope-Replay des Kontexts rechnen den Anteil (Vergleich mit dem
    Ganzjahreskontext: nur Spalte 1 traegt weniger Steuer)."""
    from mortality.test_optimizer_context import _MockCMA, _MockHouseMatrixRow
    from services.optimizer import solver

    def context(months):
        return solver.build_optimizer_context(
            cma=_MockCMA(), goals=[], house_matrix_row=_MockHouseMatrixRow(), score_x10=50,
            advisory_wealth_rappen=100_000_000, cashflow_series_rappen=[0] * 3, horizon_years=3,
            n_paths=50, seed=7, tax_regime=_FlatRegime(), first_year_tax_months=months,
        )

    december, january = context(1), context(12)
    assert december.first_year_tax_months == 1 and january.first_year_tax_months == 12
    w = solver._weights_bps_to_array({b: (10_000 if b == "liquidity" else 0) for b in solver.BUCKET_ORDER})
    part = solver._simulate_context_wealth(december, w)
    full = solver._simulate_context_wealth(january, w)
    grown = full[:, 1] / 0.99  # Ganzjahr: 1 % Steuer auf dem gewachsenen Vermoegen
    assert np.allclose(part[:, 1], grown * (1 - 0.01 / 12))
    assert np.all(part[:, 1] > full[:, 1])
    replay = solver._context_replay_inputs(december, w) if hasattr(solver, "_context_replay_inputs") else None
    if replay is not None:
        assert replay.first_year_tax_months == 1


@pytest.mark.parametrize("year", [2026, 2028])
def test_solver_months_equal_the_cashflow_convention_on_every_calendar_day(year):
    """Ein Zeitanteil: die Restmonate des Steuerkontexts sind fuer jeden Tag
    dieselben wie die der statischen Steuerscheibe (H285-01), auch im
    Schaltjahr und an Monatsenden."""
    from datetime import timedelta

    from services.mortality.horizon import mandate_reference_year_remaining_months

    day = date(year, 1, 1)
    while day.year == year:
        with bound_valuation_date(day):
            assert mandate_reference_year_remaining_months(None) == valuation_year_months(year), day
        day += timedelta(days=1)
