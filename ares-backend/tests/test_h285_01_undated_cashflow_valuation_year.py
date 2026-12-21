"""H285-01 (H-285 High): Zahlungsstrom ohne Startdatum im Stichtagsjahr.

Befund: Am 14.12. zaehlte derselbe Zahlungsstrom je nach Frequenz verschieden --
60'000 jaehrlich ganz (+60'000), 5'000 monatlich nur einmal (+5'000). Der
abgeleitete Hypothekarzins (jaehrlich, ohne Datum) wurde fuer ein volles Jahr
belastet und erzeugte eine Phantom-Reserve.

Vertrag: Ein wiederkehrender Betrag ohne Startdatum zaehlt im Stichtagsjahr
``Jahresbetrag x Restmonate / 12`` -- fuer jede Frequenz gleich. Restmonate =
Stichtagsmonat (mitgezaehlt) bis Dezember, also dieselbe Zaehlung wie eine am
Stichtag beginnende datierte Monatsrate. Ab dem Folgejahr das volle Jahr.

Alle Erwartungswerte sind von Hand nachgerechnet (Kommentar je Zeile).
"""
from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest

from services.cashflow_timeline import (
    future_value_with_cashflow_series,
    net_cashflow_series,
    recurring_net_cashflow_series,
    recurring_occurrence_series,
    remaining_months_from,
    totals_for_year,
    valuation_year_months,
    valuation_year_share,
)
from services.valuation_clock import bound_valuation_date
from services.wealth_cashflows import (
    _first_year_share,
    derive_wealth_cashflows,
    mortgage_amortization_adjustment_series,
)

STICHTAG = date(2026, 12, 14)

# Derselbe Jahresbetrag in jeder Frequenz: (Frequenz, Zahlungen pro Jahr).
FREQUENCIES = [("jährlich", 1), ("halbjährlich", 2), ("quartalsweise", 4), ("monatlich", 12)]


def _cf(cashflow_type, annual_chf, frequency, per_year, valid_from=None, valid_until=None):
    return SimpleNamespace(
        cashflow_type=cashflow_type,
        amount_rappen=int(annual_chf * 100) // per_year,
        currency="CHF",
        frequency=frequency,
        nature="wiederkehrend",
        valid_from=valid_from,
        valid_until=valid_until,
        is_inflation_linked=0,
        label="t",
    )


def _series(cashflows, years=3, stichtag=STICHTAG):
    with bound_valuation_date(stichtag):
        return net_cashflow_series(cashflows, years, start_year=stichtag.year)


@pytest.mark.parametrize("frequency,per_year", FREQUENCIES)
def test_undated_flow_counts_the_same_remaining_share_for_every_frequency(frequency, per_year):
    # 14.12.: Restmonate = 1 (Dezember) -> 60'000 x 1/12 = 5'000, danach 60'000.
    flows = [_cf("Expense", 60_000, frequency, per_year)]
    assert _series(flows) == [-500_000, -6_000_000, -6_000_000]


@pytest.mark.parametrize("frequency,per_year", FREQUENCIES)
def test_audit_case_salary_and_expenses_without_dates(frequency, per_year):
    # Audit: Lohn 120'000, Ausgaben 60'000 -> netto 60'000/Jahr; am 14.12. 5'000.
    # Vorher: jaehrlich +60'000, monatlich +5'000 (Differenz 55'000).
    flows = [
        _cf("Income", 120_000, frequency, per_year),
        _cf("Expense", 60_000, frequency, per_year),
    ]
    assert _series(flows) == [500_000, 6_000_000, 6_000_000]
    with bound_valuation_date(STICHTAG):
        assert recurring_net_cashflow_series(flows, 2, start_year=2026) == [500_000, 6_000_000]


def test_projected_wealth_after_one_year_does_not_depend_on_frequency():
    # SOLL-Fortschreibung Depot 500'000 bei 4 %: 500'000 x 1.04 + 5'000 = 525'000.
    values = set()
    for frequency, per_year in FREQUENCIES:
        flows = [
            _cf("Income", 120_000, frequency, per_year),
            _cf("Expense", 60_000, frequency, per_year),
        ]
        values.add(future_value_with_cashflow_series(50_000_000, _series(flows, years=1), 400))
    assert values == {52_500_000}


@pytest.mark.parametrize(
    "stichtag,months",
    [
        (date(2026, 1, 1), 12),   # ganzes Jahr steht aus
        (date(2026, 1, 31), 12),  # Januar zaehlt mit (Tag in kurzen Monaten geklemmt)
        (date(2026, 3, 27), 10),  # Maerz .. Dezember
        (date(2026, 7, 1), 6),
        (date(2026, 12, 31), 1),
    ],
)
def test_remaining_share_follows_the_valuation_month(stichtag, months):
    assert remaining_months_from(stichtag) == months
    expected = -6_000_000 * months // 12
    for frequency, per_year in FREQUENCIES:
        assert _series([_cf("Expense", 60_000, frequency, per_year)], 2, stichtag) == [expected, -6_000_000]


def test_share_is_rounded_commercially_to_the_rappen():
    # 8'000 x 1/12 = 666.666.. -> 666.67; 100.01 x 5/12 = 41.6708.. -> 41.67.
    assert valuation_year_share(800_000, 1) == 66_667
    assert valuation_year_share(-800_000, 1) == -66_667
    assert valuation_year_share(10_001, 5) == 4_167
    assert valuation_year_share(600, 1) == 50
    assert valuation_year_share(6, 1) == 1  # 0.5 Rappen -> aufgerundet
    assert valuation_year_share(-6, 1) == -1
    assert _series([_cf("Expense", 8_000, "jährlich", 1)], 2) == [-66_667, -800_000]


@pytest.mark.parametrize("frequency,per_year", FREQUENCIES)
def test_undated_flow_ending_in_the_valuation_year(frequency, per_year):
    # Stichtag 14.03., Ende 30.06.: Monatstermine 14.03./14.04./14.05./14.06.
    # = 4 Restmonate -> 12'000 x 4/12 = 4'000; Folgejahr 0.
    flows = [_cf("Expense", 12_000, frequency, per_year, valid_until="2026-06-30")]
    assert _series(flows, 2, date(2026, 3, 14)) == [-400_000, 0]
    # Ende vor dem Stichtag: nichts mehr faellig.
    past = [_cf("Expense", 12_000, frequency, per_year, valid_until="2026-02-28")]
    assert _series(past, 2, date(2026, 3, 14)) == [0, 0]


def test_dated_flows_stay_occurrence_exact():
    # Datierte Serien: Faelligkeiten ab Stichtag (K-03), keine Anteilsrechnung.
    assert _series([_cf("Expense", 60_000, "jährlich", 1, "2026-06-30")], 2) == [0, -6_000_000]
    assert _series([_cf("Expense", 60_000, "jährlich", 1, "2026-12-20")], 2) == [-6_000_000, -6_000_000]
    assert _series([_cf("Expense", 60_000, "monatlich", 12, "2026-01-15")], 2) == [-500_000, -6_000_000]
    # Am Stichtag beginnende Monatsrate = undatierter Strom gleichen Jahresbetrags.
    assert _series([_cf("Expense", 60_000, "monatlich", 12, "2026-12-14")], 2) == _series(
        [_cf("Expense", 60_000, "jährlich", 1)], 2
    )


def test_other_start_year_and_display_totals_are_unchanged():
    flows = [_cf("Expense", 60_000, "jährlich", 1), _cf("Income", 120_000, "monatlich", 12)]
    with bound_valuation_date(STICHTAG):
        # Serie mit anderem Startjahr: keine Stichtagsgrenze.
        assert net_cashflow_series(flows, 2, start_year=2027) == [6_000_000, 6_000_000]
        # Jahressummen fuer die Anzeige bleiben Kalenderjahr-Summen.
        totals = totals_for_year(flows, 2026)
    assert totals["expense_rappen"] == 6_000_000
    assert totals["income_rappen"] == 12_000_000


def test_undated_recurring_goal_uses_the_same_share():
    # Ziel-Raten (Solver + Reporting-MC) laufen ueber denselben Enumerator.
    with bound_valuation_date(STICHTAG):
        yearly = recurring_occurrence_series(
            amount_per_occurrence_rappen=6_000_000, frequency="jährlich", start_date=None,
            end_date=None, is_ongoing=True, base_year=2026, horizon_years=3,
        )
        monthly = recurring_occurrence_series(
            amount_per_occurrence_rappen=500_000, frequency="monatlich", start_date=None,
            end_date=None, is_ongoing=True, base_year=2026, horizon_years=3,
        )
    assert yearly == monthly == [500_000, 6_000_000, 6_000_000]


def _mortgage(debt_chf, rate_bps=0, amortization_chf=0, amortization_type=None):
    return SimpleNamespace(
        id="m1", client_id="c1", label="Hypothek", position_type="Hypothek",
        assignment="Verbindlichkeit", currency="CHF", is_active=1, deleted_at=None,
        current_value_rappen=int(debt_chf * 100), mortgage_interest_rate_bps=rate_bps,
        mortgage_amortization_rappen=int(amortization_chf * 100),
        mortgage_amortization_type=amortization_type, mortgage_type="Festhypothek",
        mortgage_maturity_date=None,
    )


def test_derived_mortgage_interest_is_charged_pro_rata_in_the_valuation_year():
    # Audit: Hypothek 800'000 zu 1.6 % = 12'800/Jahr. Am 14.12. vorher -12'800,
    # jetzt 12'800 x 1/12 = 1'066.67; Folgejahr 12'800.
    flows = derive_wealth_cashflows([_mortgage(800_000, rate_bps=160)])
    assert _series(flows, 2) == [-106_667, -1_280_000]
    # Mit Lohn 10'000 und Ausgaben 5'000 pro Monat (Audit-Kundin mit Hypothek):
    # 10'000 - 5'000 - 1'066.67 = +3'933.33 statt -7'800 -> keine Deckungsluecke.
    flows += [_cf("Income", 120_000, "monatlich", 12), _cf("Expense", 60_000, "monatlich", 12)]
    assert _series(flows, 2) == [393_333, 4_720_000]


def test_derived_amortization_and_payoff_cap_follow_the_same_share():
    # Direkte Amortisation 50'000/Jahr auf Restschuld 10'000, Stichtag 14.12.:
    # Jahr 0 faellig 50'000/12 = 4'166.67 (<= Restschuld), Rest 5'833.33;
    # Jahr 1 nur noch 5'833.33; danach 0. Summe = 10'000 = Restschuld.
    position = _mortgage(10_000, amortization_chf=50_000, amortization_type="Direkt")
    base = _series(derive_wealth_cashflows([position]), 3)
    assert base == [-416_667, -5_000_000, -5_000_000]
    with bound_valuation_date(STICHTAG):
        adjustment = mortgage_amortization_adjustment_series(
            [position], 3, start_year=2026, first_year_months=valuation_year_months(2026),
        )
        calendar_view = mortgage_amortization_adjustment_series([position], 3, start_year=2026)
    net = [b + a for b, a in zip(base, adjustment)]
    assert net == [-416_667, -583_333, 0]
    assert sum(net) == -1_000_000
    # Kalenderjahr-Ansicht (ohne Schalter) unveraendert: volle Jahre.
    assert calendar_view == [4_000_000, 5_000_000, 5_000_000]


def test_mortgage_correction_uses_the_same_rounding_as_the_cashflow_share():
    # Die Korrekturserien runden lokal; beide Rechnungen muessen deckungsgleich sein.
    for months in range(0, 13):
        for amount in (-5_000_001, -7, -6, 0, 5, 6, 7, 10_001, 1_280_000, 5_000_000):
            assert _first_year_share(amount, months) == valuation_year_share(amount, months)
    with bound_valuation_date(STICHTAG):
        assert valuation_year_months(2026) == 1
        assert valuation_year_months(2027) == 12
        assert valuation_year_months(None) == 12


# ---------------------------------------------------------------------------
# Auflage Abnahme 15.12.: Hypothekenschuld sinkt im Stichtagsjahr nur um den
# bezahlten Anteil (Immobilien-Gate eingeschaltet)
# ---------------------------------------------------------------------------


def _foundation(position, monkeypatch, *, stichtag=STICHTAG, start_year=2026, years=3):
    import core.property_gate as gate
    import services.portfolio_engine as pe

    monkeypatch.setattr(gate, "PROPERTY_ADVANCED_FEATURES_ENABLED", True)
    with bound_valuation_date(stichtag):
        return pe._build_external_foundation_projection([position], horizon_years=years, start_year=start_year)


def test_direct_amortization_lowers_the_debt_by_the_paid_share_in_the_valuation_year(monkeypatch):
    # Hypothek 800'000, direkte Amortisation 12'000/Jahr, Stichtag 14.12.2026:
    # bezahlt wird 2026 nur 12'000 x 1/12 = 1'000 -> Schuld Ende 2026 799'000,
    # danach 12'000 je Jahr. Vorher 788'000: 11'000 Phantomvermoegen.
    position = _mortgage(800_000, amortization_chf=12_000, amortization_type="Direkt")
    foundation = _foundation(position, monkeypatch)
    assert foundation["liability_series_rappen"] == [80_000_000, 79_900_000, 78_700_000, 77_500_000]
    # Cashflow und Schuldabbau sind deckungsgleich: Tilgung ist vermoegensneutral.
    paid = [-value for value in _series(derive_wealth_cashflows([position]), 3)]
    debt = foundation["liability_series_rappen"]
    assert paid == [debt[i] - debt[i + 1] for i in range(3)] == [100_000, 1_200_000, 1_200_000]


def test_direct_amortization_on_the_first_of_january_and_without_start_year_is_a_full_year(monkeypatch):
    position = _mortgage(800_000, amortization_chf=12_000, amortization_type="Direkt")
    full = [80_000_000, 78_800_000, 77_600_000, 76_400_000]
    assert _foundation(position, monkeypatch, stichtag=date(2026, 1, 1))["liability_series_rappen"] == full
    # Projektion ab einem Folgejahr / Kalenderjahr-Ansicht ohne Startjahr: volle Jahre.
    assert _foundation(position, monkeypatch, start_year=2027)["liability_series_rappen"] == full
    assert _foundation(position, monkeypatch, start_year=None)["liability_series_rappen"] == full


def test_indirect_amortization_grows_the_pledged_asset_by_the_paid_share(monkeypatch):
    # Indirekt: die Schuld bleibt, das verpfaendete Vorsorgeguthaben waechst um
    # genau das, was als Cashflow abfliesst (1'000 im Stichtagsjahr, dann 12'000).
    position = _mortgage(800_000, amortization_chf=12_000, amortization_type="Indirekt (Säule 3a)")
    foundation = _foundation(position, monkeypatch)
    assert foundation["liability_series_rappen"] == [80_000_000] * 4
    assert foundation["pledged_asset_series_rappen"] == [0, 100_000, 1_300_000, 2_500_000]


def test_interest_schedule_uses_the_debt_after_the_pro_rata_amortization():
    from services.wealth_cashflows import amortized_principal_rappen, mortgage_interest_schedule

    assert [amortized_principal_rappen(1_200_000, y, 1) for y in range(4)] == [0, 100_000, 1_300_000, 2_500_000]
    assert [amortized_principal_rappen(1_200_000, y) for y in range(3)] == [0, 1_200_000, 2_400_000]
    common = dict(debt_rappen=80_000_000, rate_bps=160, amortization_rappen=1_200_000,
                  amortization_type="Direkt", horizon_years=3, start_year=2026)
    # Schuld zu Jahresbeginn 800'000 / 799'000 / 787'000 -> Zins 12'800 / 12'784 / 12'592.
    assert mortgage_interest_schedule(**common, first_year_months=1) == [1_280_000, 1_278_400, 1_259_200]
    # Kalenderjahr-Ansicht unveraendert: 800'000 / 788'000 / 776'000.
    assert mortgage_interest_schedule(**common) == [1_280_000, 1_260_800, 1_241_600]
