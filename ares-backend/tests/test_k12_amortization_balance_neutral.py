"""K-12 (H-282 P1): Amortisation verschwindet nicht aus dem Gesamtvermoegen.

Im K1-Modus floss die Amortisation als Ausgabe ab, die Schuld blieb aber
konstant und kein 3a-Gegenwert entstand: 10'000/Jahr ueber 15 Jahre fehlten
am Ende 150'000. Nachrechnung: abfliessende Ausgabe (inkl. Deckel aus
``mortgage_amortization_adjustment_series``) == Schuldabbau + 3a-Zuwachs,
fuer jedes Jahr.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

import services.portfolio_engine as pe
from services.wealth_cashflows import (
    amortization_balance_series,
    derive_wealth_cashflows,
    mortgage_amortization_adjustment_series,
)


def _mortgage(amort_type, debt=60_000_00, annual=10_000_00):
    return SimpleNamespace(
        id="m", client_id="c", label="Hypo", position_type="Hypothek", assignment="Verbindlichkeit",
        current_value_rappen=debt, currency="CHF", is_active=1, deleted_at=None,
        mortgage_interest_rate_bps=150, mortgage_amortization_rappen=annual,
        mortgage_amortization_type=amort_type, mortgage_type="Festhypothek",
        mortgage_maturity_date=None, mortgage_linked_property_id=None,
        is_available_for_goal_funding=0, goal_funding_method=None,
    )


def _cash_out(position, horizon, start_year, retirement_year):
    base = sum(d.amount_rappen for d in derive_wealth_cashflows([position]) if d.label.startswith("Amortisation"))
    # Integration K-12 x H285-01: im Stichtagsjahr fliesst nur der Restjahres-Anteil ab
    # (Posten und Korrekturserie); die Bilanzseite muss genau diesem Abfluss entsprechen.
    from services.cashflow_timeline import valuation_year_months
    from services.wealth_cashflows import _first_year_share

    months = valuation_year_months(start_year)
    adj = mortgage_amortization_adjustment_series(
        [position], horizon, start_year=start_year, retirement_year=retirement_year,
        first_year_months=months,
    )
    return [(_first_year_share(base, months) if i == 0 else base) - a for i, a in enumerate(adj)]


@pytest.mark.parametrize(
    ("amort_type", "debt", "retirement_year"),
    [
        ("Direkt", 60_000_00, 2040),           # 6 volle Raten, dann getilgt
        ("Direkt", 25_000_00, 2040),           # letzte Rate anteilig (5'000)
        ("Indirekt (Säule 3a)", 60_000_00, 2030),  # Einzahlung bis und mit 2030
        ("Indirekt (Säule 3a)", 60_000_00, None),  # ohne Pensionierungsjahr: ganzer Horizont
    ],
)
def test_cash_out_equals_debt_reduction_plus_pledged_growth(amort_type, debt, retirement_year):
    horizon, start = 15, 2026
    position = _mortgage(amort_type, debt=debt)
    mandate = SimpleNamespace(retirement_year=retirement_year)
    foundation = pe._build_external_foundation_projection(
        [position], horizon_years=horizon, start_year=start, mandate=mandate,
    )
    cash_out = _cash_out(position, horizon, start, retirement_year)
    liabilities = foundation["liability_series_rappen"]
    pledged = foundation["pledged_asset_series_rappen"]
    for year in range(1, horizon + 1):
        balance_gain = (liabilities[0] - liabilities[year]) + pledged[year]
        assert balance_gain == sum(cash_out[:year]), year


def test_reproducer_numbers_direct_and_indirect():
    # Reproducer der Pruefung: Schuld 600'000, 10'000/Jahr, 15 Jahre.
    out, pledged = amortization_balance_series("direct", 600_000_00, 10_000_00, horizon=15)
    assert out[15] == 450_000_00 and pledged[15] == 0
    out, pledged = amortization_balance_series(
        "indirect", 600_000_00, 10_000_00, horizon=15, start_year=2026, retirement_year=2040,
    )
    assert out[15] == 600_000_00 and pledged[15] == 150_000_00


def test_no_amortization_keeps_debt_constant():
    out, pledged = amortization_balance_series("none", 600_000_00, 10_000_00, horizon=3)
    assert out == [600_000_00] * 4 and pledged == [0] * 4
