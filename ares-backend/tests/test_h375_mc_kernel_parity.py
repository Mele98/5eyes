"""H-375 F1 (mcq): der vektorisierte Kern rechnet bitgleich wie die alte Schleife.

Vergleichsmodus (nur Test): ``tests/mc_scalar_reference.py`` ist die
eingefrorene Pfadschleife (Commit 2404bf78). Beide Rechnungen bekommen
dieselben Standardnormal-Ziehungen und dieselbe Pfadzahl; verglichen wird der
GANZE ``monte_carlo``-Payload (jede Zahl, jeder Text) per ``==`` -- Rappen fuer
Rappen, Basispunkt fuer Basispunkt.

Querschnitt ueber die Zweige der Schleife: Fundament-Fall (Ziele mit Rang-
Scopes, Reservekonto, Gesamtvermoegen mit Fundament-Projektion), Pauschal-
und progressive Pfadsteuer (Rueckfall je Pfad), Mandatskosten SOLL/IST mit
Reservekonto, Kalender-/Band-/kein Rebalancing mit Transaktionskosten,
Cornish-Fisher-Raender, Stress, Gesamtpfad ohne Fundament-Projektion
(Verbindlichkeiten als Startschuld, C-H376-02-Rueckfallpfad), ohne
Gesamtpfad, Start ohne Bestand und Horizont ohne Cashflow-Reihe.
"""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import numpy as np
import pytest

import services.portfolio_engine_mc_simulation as sim
from services.portfolio_engine import PortfolioSummary
from services.portfolio_engine_mc_kernel import draw_standard_normals
sys.path.insert(0, str(Path(__file__).resolve().parent))
import mc_scalar_reference as reference  # noqa: E402

PATHS = "250"
F4_FIELDS = {"seed_scheme", "draw_scheme", "mc_model_version", "calculation_digest", "display_precision",
             "target_plan_solvency"}
# mcq2 (A1): Zaehler/Nenner und Rundungsstufe je Ziel kennt die eingefrorene Schleife nicht;
# sie werden gegen deren success_rate_pct geprueft (unabhaengige Zaehlung).
MCQ2_SUMMARY_FIELDS = ("success_paths", "sample_paths", "shortfall_p25_display_step_rappen")
# mcq2 (A1212 A11): Hash-Pin der eingefrorenen Helfer der Referenzschleife.
# mcq4 (N4): neu gepinnt -- einzige Aenderung: die zwei Anzeige-Prozentquoten
# (_depletion_cumulative_pct, _sequence_of_returns_depletion) runden wie das Produkt
# ueber _rate_pct (HALF_UP aus k/n); Kernlogik unveraendert (vorher f58825ec...6e2144ae7).
FROZEN_HELPERS_SHA256 = "5f7c85da1cb0feaa5164a361e9291d0494d83b5cd473f9063b2c3679b717c6bb"  # H-399 D5: eigenes _rate_pct


@pytest.fixture(scope="module")
def foundation_kwargs(tmp_path_factory):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from database import Base
    from models.users import User
    from services.foundation_example import upsert_foundation_example_case
    from services.valuation_clock import bound_valuation_date

    tmp = tmp_path_factory.mktemp("h375kernel")
    captured: list[dict] = []
    original = sim._run_allocation_monte_carlo

    def capture(**kwargs):
        captured.append(dict(kwargs))
        return {"stub": True}

    engine = create_engine(f"sqlite:///{tmp / 'k.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)()
    sim._run_allocation_monte_carlo = capture
    try:
        with bound_valuation_date(date(2027, 1, 2)):
            session.add(User(id="h375-adv", username="h375", password_hash="h", full_name="A", role="advisor",
                             is_active=1, created_at="2027-01-02T00:00:00.000Z", updated_at="2027-01-02T00:00:00.000Z"))
            session.commit()
            try:
                upsert_foundation_example_case(session, session.get(User, "h375-adv"))
            except Exception:  # noqa: BLE001 -- der Stub liefert keinen echten Payload
                pass
    finally:
        sim._run_allocation_monte_carlo = original
        session.close()
        engine.dispose()
    assert captured, "keine Allokations-Simulation aufgerufen"
    kwargs = captured[0]
    kwargs["simulation_prefs"] = {"monteCarloRuns": PATHS}
    return kwargs


def _fraction_rate_pct(k: int, n: int) -> int:
    """H-399 D5: Fraction-Orakel -- HALF_UP(100 k/n) = floor(100 k/n + 1/2),
    0 < k < n auf 1..99 geklemmt (nie Banker's ``round``)."""
    from fractions import Fraction
    from math import floor

    if k <= 0 or k >= n:
        return 0 if k <= 0 else 100
    return min(99, max(1, floor(Fraction(100 * k, n) + Fraction(1, 2))))


def _compare(kwargs: dict, seed: int = 20270102) -> dict:
    years = len(kwargs["cashflow_projection_series_rappen"])
    n = sim._monte_carlo_simulations(kwargs.get("simulation_prefs"))
    draws = draw_standard_normals(seed, n, years, 5)
    original = sim.draw_standard_normals
    sim.draw_standard_normals = lambda *_args: draws
    try:
        vector = sim._run_allocation_monte_carlo(**kwargs)
    finally:
        sim.draw_standard_normals = original
    scalar = reference.run_scalar_reference(draws, **kwargs)
    # Neue Nachweisfelder (F4) kennt die eingefrorene Schleife nicht; alles
    # andere muss Schluessel fuer Schluessel gleich sein.
    assert set(vector) - set(scalar) == F4_FIELDS
    assert vector["calculation_digest"].startswith("sha256:") and len(vector["calculation_digest"]) == 71
    vector = {key: value for key, value in vector.items() if key not in F4_FIELDS}
    for scope in ("goal_summaries", "current_goal_summaries"):
        stripped = []
        for summary in vector[scope]:
            if summary.get("evaluation_status") == "evaluated":
                assert _fraction_rate_pct(summary["success_paths"], summary["sample_paths"]) == summary["success_rate_pct"]
            stripped.append({key: value for key, value in summary.items() if key not in MCQ2_SUMMARY_FIELDS})
        vector[scope] = stripped
    assert vector.keys() == scalar.keys()
    for key in scalar:
        assert vector[key] == scalar[key], key
    assert vector == scalar
    return vector


class _ProgressiveRegime:
    """Vermoegensabhaengiger Satz: zwingt den Rueckfall je Pfad im Kern."""

    id = "TEST-PROG"
    supports_wealth_tax = True

    def annual_wealth_tax(self, ctx):
        from types import SimpleNamespace

        bps = 20.0 if ctx.wealth_rappen < 150_000_000 else 55.0
        return SimpleNamespace(effective_bps=bps)


def _tax_contract(regime, years: int, months: int = 11):
    from services.wealth_cashflows import ReportWealthTaxContract

    return ReportWealthTaxContract(
        tax_regime=regime,
        base_calendar_year=2027,
        mandate_age_at_start=62,
        is_retired_series=tuple([False] * 3 + [True] * (years - 3)),
        target_replaced_tax_series_rappen=tuple(-(90_000 + 1_000 * t) for t in range(years)),
        current_replaced_tax_series_rappen=tuple(-(95_000 + 1_100 * t) for t in range(years)),
        first_year_tax_months=months,
    )


def _fees() -> dict:
    from core.fee_agreement import FORECAST_COST_DEDUCTION_RULE, FORECAST_COST_NET

    return {"version": "mandate_cost_basis_v1", "status": FORECAST_COST_NET, "annual_cost_bps": 117,
            "deduction_rule": FORECAST_COST_DEDUCTION_RULE}


def test_foundation_case_is_bit_identical(foundation_kwargs):
    result = _compare(dict(foundation_kwargs))
    # Querschnitt: Ziele mit Scope, Gesamtpfad, Verzehr.
    assert result["goal_summaries"] and result["total_target_p50_series_rappen"]
    assert result["target_depletion_probability_pct"] > 0


@pytest.mark.parametrize("variant", [
    "flat_tax", "progressive_tax", "fees", "calendar_costs", "no_rebalance", "tail_risk_stress",
])
def test_branches_are_bit_identical(foundation_kwargs, variant):
    from services.tax.regimes.ch import CHTaxRegime

    kwargs = dict(foundation_kwargs)
    years = len(kwargs["cashflow_projection_series_rappen"])
    if variant == "flat_tax":
        kwargs["wealth_tax_contract"] = _tax_contract(CHTaxRegime(wealth_tax_bps_pa=43.0), years)
    elif variant == "progressive_tax":
        kwargs["wealth_tax_contract"] = _tax_contract(_ProgressiveRegime(), years, months=12)
    elif variant == "fees":
        kwargs["cost_basis"] = _fees()
    elif variant == "calendar_costs":
        kwargs["simulation_prefs"] = {"monteCarloRuns": PATHS, "rebalanceMode": "calendar", "transactionCostBps": 25}
    elif variant == "no_rebalance":
        kwargs["simulation_prefs"] = {"monteCarloRuns": PATHS, "rebalanceMode": "none"}
    elif variant == "tail_risk_stress":
        kwargs["simulation_prefs"] = {"monteCarloRuns": PATHS, "stressMultiplier": "1.6", "transactionCostBps": 10}
    cma = kwargs["cma"]
    saved = {name: getattr(cma, name) for name in ("equities_skewness_bps", "equities_excess_kurt_bps", "real_estate_skewness_bps", "real_estate_excess_kurt_bps")
             if hasattr(cma, name)}
    try:
        if variant == "tail_risk_stress":
            for name in saved:
                # ausserhalb der Domaene: der Kern klammert wie die Schleife
                setattr(cma, name, -14000 if "skew" in name else 95000)
        _compare(kwargs)
    finally:
        for name, value in saved.items():
            setattr(cma, name, value)


def test_total_path_without_foundation_projection_is_bit_identical(foundation_kwargs):
    """C-H376-02-Rueckfallpfad: Gesamtpfad ohne Fundament-Projektion,
    Verbindlichkeiten als Startschuld des IST-Gesamtpfads."""
    kwargs = dict(foundation_kwargs)
    kwargs["external_foundation_projection"] = None
    assert kwargs["total_liabilities_rappen"] > 0
    result = _compare(kwargs)
    assert result["total_current_p50_series_rappen"]


def test_without_total_path_and_goals_is_bit_identical(foundation_kwargs):
    kwargs = dict(foundation_kwargs)
    kwargs.update(total_summary=None, external_foundation_projection=None, goals=[], reserve_ledger=None,
                  cost_basis=_fees())
    _compare(kwargs)


def test_start_without_wealth_is_bit_identical(foundation_kwargs):
    kwargs = dict(foundation_kwargs)
    empty = PortfolioSummary(amounts_rappen={k: 0 for k in kwargs["targets"]}, total_rappen=0)
    kwargs.update(advisory_summary=empty, target_total_rappen=0, total_summary=None,
                  external_foundation_projection=None, goals=[], reserve_ledger=None)
    kwargs["cashflow_projection_series_rappen"] = [12_000_000] * 15
    kwargs["goal_inflation_series_bps"] = [150] * 15
    result = _compare(kwargs)
    assert result["target_var_95_1y_bps"] > 0  # Strategiefaktor statt Totalverlust (H-224)


def test_horizon_without_cashflow_series_is_bit_identical(foundation_kwargs):
    kwargs = dict(foundation_kwargs)
    kwargs.update(cashflow_projection_series_rappen=[], goal_inflation_series_bps=[], total_summary=None,
                  external_foundation_projection=None, goals=[], reserve_ledger=None)
    _compare(kwargs)


def test_antithetic_draws_are_mirrored_and_depend_only_on_seed():
    draws = draw_standard_normals(7, 10, 3, 5)
    assert draws.shape == (10, 3, 5)
    assert np.array_equal(draws[5:], -draws[:5])
    assert np.array_equal(draws, draw_standard_normals(7, 10, 3, 5))
    odd = draw_standard_normals(7, 9, 3, 5)
    assert np.array_equal(odd[:5], draws[:5]) and np.array_equal(odd[5:], -draws[:4])
    assert not np.array_equal(draws, draw_standard_normals(8, 10, 3, 5))


def test_display_rate_matches_the_independent_oracle_for_every_count():
    """H-399 D5: die Anzeigequote des Produkts gegen das EIGENE ``_rate_pct``
    der Referenz und das Fraction-Orakel, fuer ALLE k = 0..n -- inkl. Ties
    (20'000: k = 50, 150, ...; 2'000: k = 5, 15, ...) und Raender (1, n - 1),
    die das Paritaets-Fixture nicht trifft."""
    import mc_scalar_reference_helpers as frozen

    assert frozen._rate_pct.__module__ == "mc_scalar_reference_helpers"
    for n in (160, 2_000, 2_500, 20_000):
        bad = [k for k in range(n + 1)
               if not sim._rate_pct(k, n) == frozen._rate_pct(k, n) == _fraction_rate_pct(k, n)]
        assert not bad, (n, bad[:5])


def test_frozen_reference_helpers_pinned():
    """mcq2 (A1212 A11): die Referenz rechnet mit der eingefrorenen Kopie ihrer
    Helfer (nicht mit dem Produktmodul); die Kopie ist per SHA-256 gepinnt und
    jede Referenzfunktion kommt tatsaechlich aus ihr."""
    import hashlib

    import mc_scalar_reference_helpers as frozen

    source = (Path(__file__).resolve().parent / "mc_scalar_reference_helpers.py").read_bytes().replace(b"\r\n", b"\n")
    assert hashlib.sha256(source).hexdigest() == FROZEN_HELPERS_SHA256
    for name in frozen.FROZEN_HELPERS:
        assert getattr(reference, name) is getattr(frozen, name), name
        assert getattr(reference, name).__module__ == "mc_scalar_reference_helpers", name


def _scaled_start(kwargs: dict, total_rappen: int) -> dict:
    kwargs = dict(kwargs)
    keys = list(kwargs["targets"])
    share, rest = divmod(total_rappen, len(keys))
    amounts = {key: share + (rest if i == 0 else 0) for i, key in enumerate(keys)}
    kwargs.update(advisory_summary=PortfolioSummary(amounts_rappen=amounts, total_rappen=total_rappen),
                  target_total_rappen=total_rappen, total_summary=None, external_foundation_projection=None,
                  goals=[], reserve_ledger=None)
    kwargs["cashflow_projection_series_rappen"] = [0] * 10
    kwargs["goal_inflation_series_bps"] = [150] * 10
    return kwargs


def test_large_start_within_range_is_bit_identical(foundation_kwargs):
    """mcq2 (A1212 A10): bis CHF 500 Mrd. rechnet der Kern wie die Referenz."""
    _compare(_scaled_start(foundation_kwargs, 50_000_000_000_000))


@pytest.mark.parametrize("total_rappen", [10 ** 14, 500_000_000_000_000])
def test_start_outside_range_is_a_typed_block(foundation_kwargs, total_rappen):
    """mcq2 (A1212 A10): ab CHF 1 Bio. (Abweichung ab CHF 5 Bio. belegt) sperrt
    der Kern typisiert statt still von der Python-Rechnung abzuweichen."""
    from services.portfolio_engine_mc_kernel import MonteCarloRangeError

    with pytest.raises(MonteCarloRangeError) as exc:
        sim._run_allocation_monte_carlo(**_scaled_start(foundation_kwargs, total_rappen))
    assert exc.value.reason_code == "MC_KERNEL_RANGE"


def test_intermediate_overflow_is_a_typed_block():
    """mcq2 (A1212 A10): ein Zwischenwert >= 2**53 oder nicht endlich (z. B.
    Extremziehung +-8 Sigma auf grossem Bestand) gibt nie eine stille int64-Zahl."""
    from services.portfolio_engine_mc_kernel import MonteCarloRangeError, _rint

    assert _rint(np.asarray([2.0 ** 53 - 2, -1.4])).tolist() == [2 ** 53 - 2, -1]
    for bad in (2.0 ** 53, 2.0 ** 63, float("inf"), float("nan")):
        with pytest.raises(MonteCarloRangeError):
            _rint(np.asarray([1.0, bad]))
