"""w4g2: Fehlbetrag «(P25)» im staatlich gedeckten Zweig der Simulation.

Der Zweig ``pension_state_funded_goal`` in ``_monte_carlo_goal_summary`` ist
heute stillgelegt (``PENSION_PILLAR_STATE_FUNDED = ()``), bleibt aber der
Re-Entry-Punkt fuer Phase 1. Er wies als «Fehlbetrag im ungünstigen Szenario
(P25)» ``Ziel - round(Ziel * round(Deckung / Ziel, 4))`` aus -- Ziel als
Rohbetrag (bei realen Zielen ohne Teuerung), Deckung nominal zur Faelligkeit
(Teuerung eingerechnet): zwei Grössen in einer Spalte. Der Umweg ueber den
gerundeten Median-Deckungsgrad ist bei ganzzahligen Wahrscheinlichkeiten
numerisch gleich (Deckung = round(Ziel * p/100)), wird aber durch die
Schwelle ersetzt, damit die Spalte genau eine Grösse hat. Jetzt: Ziel nominal
zur Faelligkeit wie im uebrigen Ausgabenzweig, Deckung je Pfad (staatlich, auf
jedem Pfad gleich) und deren 25-%-Wert mit derselben Funktion ``_percentile``.
Tests erzwingen den Zweig (Simulationsquelle) per monkeypatch.
"""
from __future__ import annotations

from fractions import Fraction
from types import SimpleNamespace

import pytest

from services import portfolio_engine_reserve as reserve
from services.portfolio_engine import _monte_carlo_goal_summary
from test_goal_scoring_horizon import _make_policy

_PATHS = [k * 10_000 for k in range(1, 21)]


def _goal(amount, probability_pct=None, value_mode="nominal"):
    return SimpleNamespace(
        id="ahv-w4g2", label="AHV-Altersrente", goal_type="Pensionsausgabe", goal_scope="Beratungsvermoegen",
        pension_pillar="AHV", rank=1, hardness="Primaer", weight_bps=0, probability_pct=probability_pct,
        target_amount_rappen=amount, target_wealth_rappen=0, target_return_bps=0, start_date="2027-01-01",
        target_date=None, horizon_years=5, is_ongoing=1, frequency="jaehrlich", value_mode=value_mode,
    )


def _summary(goal, inflation_bps=0):
    return _monte_carlo_goal_summary(
        goal, path_values_by_year=[list(_PATHS) for _ in range(6)], annualized_return_samples_bps=[300, 400, 500],
        inflation_series_bps=[inflation_bps] * 6, advisory_wealth_rappen=100_000_00,
        total_wealth_rappen=100_000_00, start_year=2026, horizon_years=5, policy=_make_policy(),
    )


@pytest.fixture
def state_funded(monkeypatch):
    """Erzwingt den Zweig der Simulationsquelle (Phase-1-Re-Entry)."""
    monkeypatch.setattr(reserve, "PENSION_PILLAR_STATE_FUNDED", ("AHV",))


def _oracle(amount, probability_pct, inflation_bps, years_to_due):
    """Fehlbetrag = Ziel nominal zur Faelligkeit - 25-%-Wert der Deckung je Pfad.

    Die staatliche Deckung ist auf jedem Pfad gleich (Ziel * Wahrscheinlichkeit),
    ihr 25-%-Wert also genau dieser Betrag."""
    nominal = Fraction(amount) * (1 + Fraction(inflation_bps, 10_000)) ** years_to_due
    target = int(nominal.__round__())
    factor = Fraction(100 if probability_pct is None else probability_pct, 100)
    covered = int((target * factor).__round__())
    coverage_per_path = [covered] * len(_PATHS)
    p25 = sorted(coverage_per_path)[len(coverage_per_path) // 4]
    return max(0, target - p25)


def test_forced_state_funded_branch_is_active(state_funded):
    assert reserve._goal_pension_state_funded(_goal(24_000_00))
    assert _summary(_goal(24_000_00))["success_rate_pct"] == 100  # Zweig greift


@pytest.mark.parametrize("amount, probability_pct, value_mode, inflation_bps", [
    (24_000_00, None, "nominal", 0),        # voll gedeckt -> 0
    (24_000_00, 50, "nominal", 0),
    (1_234_567, 37, "nominal", 0),
    (24_000_00, 50, "real", 200),           # reales Ziel: Ziel nominal zur Faelligkeit
    (1_234_567, 37, "real", 175),
])
def test_state_funded_shortfall_is_target_minus_p25_of_coverage(state_funded, amount, probability_pct,
                                                                 value_mode, inflation_bps):
    years = 1 if value_mode == "real" else 0  # Beginn 2027, Bewertung 2026
    expected = _oracle(amount, probability_pct, inflation_bps, years)
    summary = _summary(_goal(amount, probability_pct, value_mode), inflation_bps)
    assert summary["pessimistic_shortfall_rappen"] == expected, summary


def test_old_formula_would_mislabel_the_real_goal(state_funded):
    """Gegenprobe: die alte Formel (Rohziel, gerundeter Median-Deckungsgrad)
    gibt hier einen anderen Betrag als Ziel - P25 der Deckung."""
    amount, p, infl = 24_000_00, 50, 200
    target_raw = amount
    covered = int((Fraction(int((Fraction(amount) * Fraction(10_200, 10_000)).__round__())) * Fraction(p, 100)).__round__())
    old = max(0, target_raw - round(target_raw * round(covered / target_raw, 4)))
    assert old != _oracle(amount, p, infl, 1)
    assert _summary(_goal(amount, p, "real"), infl)["pessimistic_shortfall_rappen"] != old
