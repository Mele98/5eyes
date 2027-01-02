"""K-03 (H-282 P0): Zahlungen vor dem Bewertungsstichtag zaehlen nicht nochmals.

Das Vermoegen ist per Stichtag bewertet. Eine Ausgabe vom 15.01. ist am 10.12.
schon aus dem Depot abgeflossen; zieht die Projektion sie im ersten Jahr
nochmals ab, ist die Prognose um genau diesen Betrag zu tief. Nachrechnung von
Hand: die Erwartung jeder Zeile ist aus Datum und Frequenz abgezaehlt.
"""
from __future__ import annotations

from datetime import date
from types import SimpleNamespace

from services.cashflow_timeline import (
    net_cashflow_series,
    recurring_net_cashflow_series,
    totals_for_year,
)
from services.valuation_clock import bound_valuation_date

STICHTAG = date(2026, 12, 10)


def _cf(cashflow_type, amount_chf, frequency, valid_from=None, valid_until=None):
    return SimpleNamespace(
        cashflow_type=cashflow_type,
        amount_rappen=int(amount_chf * 100),
        currency="CHF",
        frequency=frequency,
        nature="einmalig" if frequency == "einmalig" else "wiederkehrend",
        valid_from=valid_from,
        valid_until=valid_until,
        is_inflation_linked=0,
        label="t",
    )


def _series(cashflows, years=3, start_year=2026):
    with bound_valuation_date(STICHTAG):
        return net_cashflow_series(cashflows, years, start_year=start_year)


def test_one_off_before_valuation_date_is_not_counted_again():
    # Befund: Ausgabe 200'000 vom 15.01. senkte die Prognose am 10.12. um 200'000.
    assert _series([_cf("Expense", 200_000, "einmalig", "2026-01-15")]) == [0, 0, 0]
    assert _series([_cf("Income", 200_000, "einmalig", "2026-01-15")]) == [0, 0, 0]


def test_one_off_on_or_after_valuation_date_still_counts():
    assert _series([_cf("Expense", 50_000, "einmalig", "2026-12-10")]) == [-5_000_000, 0, 0]
    assert _series([_cf("Expense", 50_000, "einmalig", "2026-12-20")]) == [-5_000_000, 0, 0]
    assert _series([_cf("Income", 50_000, "einmalig", "2027-03-01")]) == [0, 5_000_000, 0]


def test_dated_monthly_series_counts_only_remaining_dates():
    # Monatlich ab 01.01.: Faelligkeiten 01.01. .. 01.12. liegen alle vor dem
    # 10.12. -> Jahr 1 leer; danach 12 Raten.
    assert _series([_cf("Income", 1_000, "monatlich", "2026-01-01")]) == [0, 1_200_000, 1_200_000]
    # Monatlich am 15.: nur der 15.12. steht noch aus.
    assert _series([_cf("Income", 1_000, "monatlich", "2026-01-15")]) == [100_000, 1_200_000, 1_200_000]


def test_undated_monthly_and_undated_annual_count_the_remaining_share():
    # Befund: Monatsserien ohne Datum zaehlten im ersten Jahr 12 Raten.
    assert _series([_cf("Income", 10_000, "monatlich")]) == [1_000_000, 12_000_000, 12_000_000]
    # H285-01: Jahresbetrag ohne Datum zaehlt denselben Restjahres-Anteil wie
    # die Monatsrate (10.12. -> 1/12): 8'000 / 12 = 666.67. Vorher blieb er ganz.
    assert _series([_cf("Expense", 8_000, "jährlich")]) == [-66_667, -800_000, -800_000]


def test_recurring_series_uses_the_same_cutoff():
    flows = [
        _cf("Income", 1_000, "monatlich", "2026-01-15"),
        _cf("Expense", 50_000, "einmalig", "2026-01-15"),
    ]
    with bound_valuation_date(STICHTAG):
        recurring = recurring_net_cashflow_series(flows, 2, start_year=2026)
    assert recurring == [100_000, 1_200_000]


def test_series_not_starting_in_valuation_year_and_year_totals_unchanged():
    flows = [_cf("Expense", 200_000, "einmalig", "2026-01-15"), _cf("Income", 1_000, "monatlich", "2026-01-01")]
    # Rueckblick mit anderem Startjahr: keine Stichtagsgrenze.
    assert _series(flows, years=2, start_year=2025) == [0, -20_000_000 + 1_200_000]
    # Jahressummen fuer die Anzeige bleiben Kalenderjahr-Summen.
    with bound_valuation_date(STICHTAG):
        totals = totals_for_year(flows, 2026)
    assert totals["expense_rappen"] == 20_000_000
    assert totals["income_rappen"] == 1_200_000
