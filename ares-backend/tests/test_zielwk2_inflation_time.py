"""zielwk2 (CIO 01.01.2027 Punkt 6): EINE Teuerungskonvention fuer alle Zieltypen.

Exakte Laufzeit vom Bewertungsstichtag bis zur Faelligkeit (ACT/365.25), je
Zahlung beim Strom; ganze Jahre aufgezinst, das angebrochene Jahr anteilig.
Orakel mit Fraction, unabhaengig vom Blatt (eigene Tageszaehlung und
Aufzinsung). Stichtage 02.01.2027 und 31.12.2027 (CIO-Gate), Faelligkeiten
wie im G5-Mandat.

Befund vorher (Pruefer A1207): Einmalausgabe und Stromraten je Kalenderjahr-
Bucket (30.09.2028 bei Stichtag 02.01.2027: 1 Jahr statt 1.74; Pension ab
01.01.2033 bei Stichtag 31.12.2027: 6 Jahre statt 5.00), Vermoegensziel je
Bucket ein Jahr mehr als die Ausgabe am selben Datum.
"""
from __future__ import annotations

import datetime
import sys
from fractions import Fraction
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from database import Base  # noqa: F401,E402
from models import allocation as _alloc_models  # noqa: F401,E402
from models import clients as _client_models  # noqa: F401,E402
from models import mandates as _mandate_models  # noqa: F401,E402
from models import profiling as _prof_models  # noqa: F401,E402
from models import review as _review_models  # noqa: F401,E402
from models import snapshots as _snap_models  # noqa: F401,E402
from models import users as _user_models  # noqa: F401,E402
from models import wealth as _wealth_models  # noqa: F401,E402
from sqlalchemy.orm import configure_mappers  # noqa: E402

configure_mappers()

from core.inflation_time import due_inflation_factor, inflation_factor, inflation_years  # noqa: E402
from models.wealth import Goal  # noqa: E402
from services.optimizer.goal_liabilities import goal_to_liability  # noqa: E402
from services.portfolio_engine_payload import _goal_target_wealth_rappen, _goal_value_pair  # noqa: E402
from services.portfolio_engine_reserve import _expense_due_inflation_factor, _real_expense_value_rappen  # noqa: E402
from services.valuation_clock import bound_valuation_date  # noqa: E402

D = datetime.date
F = Fraction
SERIES = [150] * 40  # 1.50 % p.a. wie im G5-Mandat
VALUATIONS = [D(2027, 1, 2), D(2027, 12, 31)]


def _oracle_factor(series, valuation, due) -> Fraction:
    """Fraction: Tage / 365.25, ganze Jahre aufgezinst, Rest anteilig."""
    t = F(max(0, due.toordinal() - valuation.toordinal()) * 4, 1461)
    n = t.numerator // t.denominator
    rate = [F(s, 10_000) for s in series]
    out = F(1)
    for j in range(n):
        out *= 1 + rate[min(j, len(rate) - 1)]
    return out * (1 + rate[min(n, len(rate) - 1)] * (t - n))


def _goal(**fields) -> Goal:
    base = dict(id="g", mandate_id="m", client_id="c", goal_family="Konsum", label="Ziel", rank=1,
                weight_bps=10_000, goal_scope="Beratungsvermoegen", value_mode="real", is_ongoing=0,
                is_active=1, created_at="2026-12-01", updated_at="2026-12-01")
    base.update(fields)
    return Goal(**base)


# --- Blatt gegen das Fraction-Orakel ----------------------------------------

@pytest.mark.parametrize("valuation", VALUATIONS, ids=str)
@pytest.mark.parametrize("due", [D(2027, 12, 31), D(2028, 9, 30), D(2033, 1, 1), D(2035, 12, 31), D(2042, 12, 31)],
                         ids=str)
def test_leaf_factor_equals_the_fraction_oracle(valuation, due):
    series = [100, 250, 175, 150]  # unterschiedliche Jahreswerte, letzter fortgeschrieben
    assert abs(F(due_inflation_factor(series, valuation, due)) - _oracle_factor(series, valuation, due)) < F(1, 10**12)


def test_leaf_day_count_and_edges():
    assert inflation_years(D(2027, 1, 2), D(2031, 1, 2)) == 4.0  # 1461 Tage = genau 4 Jahre
    assert inflation_years(D(2027, 12, 31), D(2027, 6, 30)) == 0.0  # vergangen: nie negativ
    assert inflation_factor([150], 0) == 1.0 and inflation_factor(None, 5) == 1.0
    assert inflation_factor([150, 200], 2) == pytest.approx(1.015 * 1.02)  # ganze Jahre: jaehrlich aufgezinst
    # stetig: ein Tag spaeter bewertet = ein Tag weniger Teuerung, keine Spruenge
    values = [due_inflation_factor(SERIES, D(2027, 1, 1) + datetime.timedelta(days=k), D(2030, 6, 30))
              for k in range(0, 730)]
    # Tagesschritt hoechstens Faktor * Satz / 365.25 (hier <= 1.06 * 1.5 % / 365.25)
    assert all(0 < a - b <= 1.06 * 0.015 / 365.25 for a, b in zip(values, values[1:]))


# --- eine Regel in Solver, Reserve und Anzeige -------------------------------

GOALS = {
    "Einmalausgabe 30.09.2028": dict(goal_type="Einmalige_Ausgabe", target_amount_rappen=60_000_000,
                                     start_date="2028-09-30", target_date="2028-09-30"),
    "Vermoegensziel 31.12.2035": dict(goal_type="Vermoegensziel", target_wealth_rappen=850_000_000,
                                      start_date="2026-01-01", target_date="2035-12-31"),
    "Pension ab 01.01.2033": dict(goal_type="Pensionsausgabe", target_amount_rappen=18_000_000, frequency="jährlich",
                                  start_date="2033-01-01", target_date="2042-12-31", is_ongoing=1),
}
DUE = {"Einmalausgabe 30.09.2028": D(2028, 9, 30), "Vermoegensziel 31.12.2035": D(2035, 12, 31),
       "Pension ab 01.01.2033": D(2033, 1, 1)}


@pytest.mark.parametrize("valuation", VALUATIONS, ids=str)
@pytest.mark.parametrize("name", list(GOALS))
def test_every_goal_type_uses_the_exact_time_to_its_due_date(valuation, name):
    goal = _goal(**GOALS[name])
    amount = goal.target_wealth_rappen or goal.target_amount_rappen
    expected = round(amount * _oracle_factor(SERIES, valuation, DUE[name]))
    horizon = 2043 - valuation.year
    with bound_valuation_date(valuation):
        liability = goal_to_liability(goal, horizon_years=horizon, inflation_series_bps=SERIES)
        factor = _expense_due_inflation_factor(goal, SERIES)
        assert abs(F(factor) - _oracle_factor(SERIES, valuation, DUE[name])) < F(1, 10**12)
        if name.startswith("Vermoegensziel"):
            assert liability.target_amount_rappen == expected
            assert _goal_target_wealth_rappen(goal, 99, SERIES) == expected  # Jahre ignoriert, Datum zaehlt
            today, due = _goal_value_pair(goal, "Vermoegensziel", expected, 99, SERIES)
        elif name.startswith("Einmalausgabe"):
            assert liability.target_amount_rappen == expected
            assert _real_expense_value_rappen(goal, amount, SERIES) == expected
            today, due = _goal_value_pair(goal, "Einmalige_Ausgabe", expected, 0, SERIES, factor)
        else:
            first = DUE[name].year - valuation.year  # Bucket-Index des ersten Zahlungsjahres (0-based)
            assert liability.liability_path_rappen[first] == expected  # erste Rate je Zahlung exakt
            assert _real_expense_value_rappen(goal, amount, SERIES) == expected
            today, due = _goal_value_pair(goal, "Pensionsausgabe", expected, 0, SERIES, factor)
    assert (today, due) == (amount, expected)


@pytest.mark.parametrize("valuation", VALUATIONS, ids=str)
def test_stream_is_inflated_per_payment_not_per_calendar_year(valuation):
    """Monatsrate 6'000 real, 15.03.2029 .. 15.02.2031: jede Rate mit ihrer
    eigenen Laufzeit; Jahressumme einmal gerundet."""
    goal = _goal(goal_type="Wiederkehrende_Ausgabe", target_amount_rappen=600_000, frequency="monatlich",
                 start_date="2029-03-15", target_date="2031-02-15")
    with bound_valuation_date(valuation):
        path = goal_to_liability(goal, horizon_years=6, inflation_series_bps=SERIES).liability_path_rappen
    payments = [D(2029 + (2 + k) // 12, (2 + k) % 12 + 1, 15) for k in range(24)]
    by_year: dict[int, Fraction] = {}
    for day in payments:
        by_year[day.year] = by_year.get(day.year, F(0)) + 600_000 * _oracle_factor(SERIES, valuation, day)
    expected = [round(by_year.get(valuation.year + i, F(0))) for i in range(6)]
    assert path == expected
    # nicht mehr je Kalenderjahr: die Maerz- und die Dezemberrate 2029 tragen verschiedene Teuerung
    assert _oracle_factor(SERIES, valuation, D(2029, 12, 15)) > _oracle_factor(SERIES, valuation, D(2029, 3, 15))


def test_nominal_goals_are_unchanged_and_today_value_uses_the_same_factor():
    valuation = D(2027, 1, 2)
    goal = _goal(value_mode="nominal", **GOALS["Einmalausgabe 30.09.2028"])
    with bound_valuation_date(valuation):
        liability = goal_to_liability(goal, horizon_years=3, inflation_series_bps=SERIES)
        factor = _expense_due_inflation_factor(goal, SERIES)
        today, due = _goal_value_pair(goal, "Einmalige_Ausgabe", 60_000_000, 0, SERIES, factor)
    assert liability.target_amount_rappen == due == 60_000_000
    assert today == round(60_000_000 / _oracle_factor(SERIES, valuation, D(2028, 9, 30)))  # CHF 584'608.68
    assert today == 58_460_868
