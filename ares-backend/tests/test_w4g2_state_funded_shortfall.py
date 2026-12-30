"""w4g2/w4g3: Fehlbetrag «(P25)» im staatlich gedeckten Zweig der Simulation.

Der Zweig ``pension_state_funded_goal`` in ``_monte_carlo_goal_summary`` ist
heute stillgelegt (``PENSION_PILLAR_STATE_FUNDED = ()``), bleibt aber der
Re-Entry-Punkt fuer Phase 1. Er wies als Bezugsgroesse «(Summe)» den
Jahresbetrag aus und setzte die Wahrscheinlichkeit nur auf die Deckung
(H-358 F3). Jetzt rechnet er dieselbe Groesse wie der Ausgabenzweig: Summe der
Faelligkeiten im Horizont, Teuerung je Zahlung, Wahrscheinlichkeit je Zahlung.
Die Saeule deckt jede faellige Zahlung, der Fehlbetrag ist 0.

H-358 F1: der Bewertungsstichtag ist in jedem Test gebunden (2026-12-29,
2027-01-02, 2027-12-31); das Orakel leitet nichts aus der Wanduhr ab.
Tests erzwingen den Zweig (Simulationsquelle) per monkeypatch.
"""
from __future__ import annotations

import datetime as dt
from fractions import Fraction
from types import SimpleNamespace

import pytest

from services import portfolio_engine_reserve as reserve
from services.valuation_clock import bound_valuation_date
from services.portfolio_engine import _monte_carlo_goal_summary
from test_goal_scoring_horizon import _make_policy

_PATHS = [k * 10_000 for k in range(1, 21)]


def _goal(amount, probability_pct=None, value_mode="nominal", start_date="2027-01-01"):
    return SimpleNamespace(
        id="ahv-w4g2", label="AHV-Altersrente", goal_type="Pensionsausgabe", goal_scope="Beratungsvermoegen",
        pension_pillar="AHV", rank=1, hardness="Primaer", weight_bps=0, probability_pct=probability_pct,
        target_amount_rappen=amount, target_wealth_rappen=0, target_return_bps=0, start_date=start_date,
        target_date=None, horizon_years=5, is_ongoing=1, frequency="jaehrlich", value_mode=value_mode,
    )


def _summary(goal, inflation_bps=0):
    return _monte_carlo_goal_summary(
        goal, path_values_by_year=[list(_PATHS) for _ in range(6)], annualized_return_samples_bps=[300, 400, 500],
        inflation_series_bps=[inflation_bps] * 6, advisory_wealth_rappen=100_000_00,
        total_wealth_rappen=100_000_00, start_year=2026, horizon_years=5, policy=_make_policy(),
    )


_START_YEAR, _HORIZON = 2026, 5


@pytest.fixture(params=[dt.date(2026, 12, 29), dt.date(2027, 1, 2), dt.date(2027, 12, 31)], ids=str)
def valuation(request):
    """H-358 F1: Stichtag gebunden, auch ueber den Jahreswechsel hinweg."""
    with bound_valuation_date(request.param):
        yield request.param


@pytest.fixture
def state_funded(monkeypatch, valuation):
    """Erzwingt den Zweig der Simulationsquelle (Phase-1-Re-Entry)."""
    monkeypatch.setattr(reserve, "PENSION_PILLAR_STATE_FUNDED", ("AHV",))


def _oracle_stream_total(amount, probability_pct, inflation_bps):
    """Summe der jaehrlichen Faelligkeiten 2027..2030 (Simulationsjahre
    2026..2030, Beginn 2027), je Zahlung mit der Teuerung ab 2026
    fortgeschrieben (nur real) und mit der Wahrscheinlichkeit gewichtet."""
    factor = Fraction(100 if probability_pct is None else probability_pct, 100)
    total = 0
    for year in range(2027, _START_YEAR + _HORIZON):
        # Wie der gemeinsame Enumerator: je Zahlung erst auf Rappen
        # fortgeschrieben, dann gewichtet und erneut auf Rappen gerundet.
        nominal = round(Fraction(amount) * (1 + Fraction(inflation_bps, 10_000)) ** (year - _START_YEAR))
        total += round(nominal * factor)
    return total


def test_forced_state_funded_branch_is_active(state_funded):
    assert reserve._goal_pension_state_funded(_goal(24_000_00))
    assert _summary(_goal(24_000_00))["success_rate_pct"] == 100  # Zweig greift


@pytest.mark.parametrize("amount, probability_pct, value_mode, inflation_bps", [
    (24_000_00, None, "nominal", 0),
    (24_000_00, 50, "nominal", 0),
    (1_234_567, 37, "nominal", 0),
    (24_000_00, 50, "real", 200),
    (1_234_567, 37, "real", 175),
    # H-358 N4 (Mutant B11): nominales Ziel bei Teuerung != 0 -- keine Fortschreibung.
    (24_000_00, 50, "nominal", 200),
    (1_234_567, None, "nominal", 333),
])
def test_state_funded_reference_is_the_stream_sum_like_the_expense_branch(
    state_funded, monkeypatch, amount, probability_pct, value_mode, inflation_bps,
):
    goal = _goal(amount, probability_pct, value_mode)
    summary = _summary(goal, inflation_bps)
    expected = _oracle_stream_total(amount, probability_pct, inflation_bps if value_mode == "real" else 0)
    assert summary["shortfall_reference_rappen"] == expected, summary
    assert summary["pessimistic_shortfall_rappen"] == 0  # jede Zahlung staatlich gedeckt
    assert summary["success_rate_pct"] == 100 and summary["funded_ratio_p50"] == 1.0
    # Paritaet: der normale Ausgabenzweig rechnet dieselbe Bezugsgroesse.
    monkeypatch.setattr(reserve, "PENSION_PILLAR_STATE_FUNDED", ())
    normal = _summary(goal, inflation_bps)
    assert normal["shortfall_reference_rappen"] == summary["shortfall_reference_rappen"]


def test_old_annual_reference_is_not_the_sum(state_funded):
    """Gegenprobe: der alte Bezug (ein Jahresbetrag) ist nicht die Summe."""
    amount, p, infl = 24_000_00, 50, 200
    one_year = int((Fraction(amount) * Fraction(10_200, 10_000)).__round__())
    summary = _summary(_goal(amount, p, "real"), infl)
    assert summary["shortfall_reference_rappen"] != one_year
    assert summary["shortfall_reference_rappen"] == _oracle_stream_total(amount, p, infl)


@pytest.mark.parametrize("value_mode, inflation_bps", [("nominal", 0), ("real", 200)])
def test_state_funded_without_due_payment_in_horizon_is_not_evaluated(state_funded, monkeypatch,
                                                                       value_mode, inflation_bps):
    """H-358 N4 (Mutant B10): Beginn nach dem Horizont -> «nicht bewertet», wie
    im Ausgabenzweig; kein Ersatzziel von 1 Rappen mit Fehlbetrag 0."""
    goal = _goal(24_000_00, 50, value_mode, start_date="2040-01-01")
    summary = _summary(goal, inflation_bps)
    assert summary.get("evaluation_status") == "not_evaluated", summary
    assert summary.get("pessimistic_shortfall_rappen") is None and summary.get("shortfall_reference_rappen") is None
    monkeypatch.setattr(reserve, "PENSION_PILLAR_STATE_FUNDED", ())
    normal = _summary(goal, inflation_bps)
    assert normal.get("evaluation_status") == "not_evaluated"


def test_state_funded_branch_stays_closed_without_a_benefit_amount_field():
    """H-358 N5: «Deckung = Ziel» ist ohne erfassten AHV-Leistungsbetrag eine
    Annahme (PENSION-AHV-001). Solange das Datenmodell keinen Leistungsbetrag
    kennt, bleibt der Zweig stillgelegt -- wer ihn aktiviert, muss zuerst das
    Feld (und den Abgleich gegen die Faelligkeiten) einfuehren."""
    import re

    from models.wealth import Goal
    from schemas.wealth import GoalCreate

    names = set(Goal.__table__.columns.keys()) | set(GoalCreate.model_fields)
    benefit_fields = sorted(n for n in names if re.search(r"benefit|leistung|rente_rappen|pension_amount", n, re.I))
    if not benefit_fields:
        assert reserve.PENSION_PILLAR_STATE_FUNDED == ()
        assert not reserve._goal_pension_state_funded(_goal(24_000_00))
