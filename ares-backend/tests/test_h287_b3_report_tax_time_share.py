"""B3 (Codex H-285 / H-287, #1058 x #1069): ein Zeitanteil fuer die Steuer des
Stichtagsjahres -- statische Schaetzung, Solver und Bericht.

Befund: H285-01 kuerzt die statische Steuerschaetzung im Stichtagsjahr auf die
Restmonate (undatierter Jahresposten, Stichtagsmonat inklusive). Der
dynamische Ersatz zog aber die VOLLE Jahressteuer ab: ab Dezember wurde 1/12
zurueckgegeben und 12/12 abgezogen. Entscheid Codex: anteilige Steuer als
Projektion (keine Veranlagung), nur mit derselben Zeitbasis in statischer
Schaetzung und dynamischem Ersatz.

Dieser PR (#1058) traegt die Berichtsseite: ``ReportWealthTaxContract``
fuehrt ``first_year_tax_months`` -- denselben Wert, den der Solver liest
(``tax_kwargs["first_year_tax_months"]``, #1069) -- und skaliert Pfadsteuer
und Reservekonto-Steuer im Jahr t = 0. Pfadsimulation und deterministische
Projektion rechnen ueber denselben Vertrag.

Von Hand, ZH 35 bps, 1 Mio., Rendite 0, Stichtag im Dezember (1 Restmonat):
  Jahr 1: 1'000'000 x (1 - 0.0035 x 1/12) = 1'000'000 - 291.67 = 999'708.33
  Jahr 2: 999'708.33 x 0.9965                                  = 996'209.35
Vorher Jahr 1: 996'500.00 (volle Jahressteuer fuer einen Monat).
"""
from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from test_a4_report_tax_parity import RESERVE, START, ZH, _cma, _contract, _iterated, _run  # noqa: E402
from test_a4_report_tax_parity import _valuation_date_first_of_january  # noqa: E402,F401
from test_a8_deterministic_projection_parity import _both  # noqa: E402
from test_a10_scope_reserve_balance_parity import _floor_ledger  # noqa: E402

from services.optimizer.scenario_engine import simulate_wealth_paths  # noqa: E402
from services.wealth_cashflows import report_wealth_tax_contract  # noqa: E402

DECEMBER = [100_000_000, 99_970_833, 99_620_935]


def _months(months, **kwargs):
    return replace(_contract(**kwargs), first_year_tax_months=months)


def _expected(months: int, years: int = 10, *, growth: float = 1.0) -> list[int]:
    out, value = [START], START
    for year in range(years):
        value = int(round(value * growth))
        share = months / 12.0 if year == 0 else 1.0
        value = int(round(value * (1.0 - 35.0 / 10_000.0 * share)))
        out.append(value)
    return out


def test_december_valuation_date_by_hand_in_path_simulation_and_projection():
    contract = _months(1)
    sim, _scopes, mc = _both([], contract=contract)
    for series in (mc["target_p50_series_rappen"], mc["current_p50_series_rappen"],
                   sim["target_mix_series_rappen"], sim["current_mix_series_rappen"]):
        assert series[:3] == DECEMBER, series[:3]
        assert series == _expected(1)
    # Vorher (voller Jahresabzug im Stichtagsjahr):
    assert _run(contract=_contract())["target_p50_series_rappen"][1] == 99_650_000


@pytest.mark.parametrize("months", [0, 1, 6, 10, 11, 12])
def test_report_first_year_tax_equals_the_share_of_the_full_year(months):
    result = _run(contract=_months(months))
    assert result["target_p50_series_rappen"] == _expected(months)
    assert result["current_p50_series_rappen"] == _expected(months)
    first_year_tax = START - result["target_p50_series_rappen"][1]
    assert first_year_tax == pytest.approx(350_000 * months / 12.0, abs=1)
    # Folgejahre: immer der volle Satz.
    year_one, year_two = result["target_p50_series_rappen"][1:3]
    assert year_two == int(round(year_one * 0.9965))


def test_default_and_twelve_months_are_bit_identical_to_the_full_year():
    assert _contract().first_year_tax_months == 12
    full = _run(contract=_contract())
    assert _run(contract=_months(12)) == full
    assert full["target_p50_series_rappen"] == _iterated(START, 35.0, 10)


@pytest.mark.parametrize("months", [1, 7, 12])
@pytest.mark.parametrize("cashflow", [0, -2_000_000])
def test_report_median_matches_the_optimizer_with_the_same_time_share(months, cashflow):
    """Bonds 2 % ohne Volatilitaet, ZH 35 bps: Bericht und
    ``simulate_wealth_paths`` mit demselben ``first_year_tax_months``."""
    report = _run(bucket="bonds", cma=_cma(bonds_return_bps=200), cashflows=[cashflow] * 10,
                  contract=_months(months))["target_p50_series_rappen"]
    paths = np.full((4, 10, 5), 1.0)
    paths[:, :, 1] = 1.02
    optimizer = np.median(simulate_wealth_paths(
        initial_wealth_rappen=START, weights=np.array([0.0, 1.0, 0.0, 0.0, 0.0]),
        return_paths=paths, cashflow_series_rappen=[cashflow] * 10, tax_regime=ZH,
        base_calendar_year=2026, mandate_age_at_start=60, tax_mode="median",
        first_year_tax_months=months,
    ), axis=0)
    for year in range(11):
        assert report[year] == pytest.approx(float(optimizer[year]), abs=10), (year, report, optimizer)
    if months != 12:
        # Gegenprobe: mit vollem Jahresabzug im Bericht laegen beide im
        # ersten Jahr um den nicht geschuldeten Anteil auseinander.
        full = _run(bucket="bonds", cma=_cma(bonds_return_bps=200), cashflows=[cashflow] * 10,
                    contract=_contract())["target_p50_series_rappen"]
        assert float(optimizer[1]) - full[1] == pytest.approx(
            START * 1.02 * 0.0035 * (12 - months) / 12.0, abs=10,
        )


def test_static_slice_and_dynamic_replacement_carry_the_same_share():
    """Statische Schaetzung im Cashflow, im Stichtagsjahr 1/12 (H285-01):
    -291.67 statt -3'500. Der dynamische Abzug ersetzt sie mit demselben
    Anteil -- das Ergebnis ist das der Handrechnung. Vorher: 1/12
    zurueckgegeben, 12/12 abgezogen."""
    static = [-29_167] + [-350_000] * 9
    result = _run(cashflows=static, contract=_months(1, target_slice=static, current_slice=static))
    assert result["target_p50_series_rappen"] == _expected(1)
    assert result["current_p50_series_rappen"] == _expected(1)
    before = _run(cashflows=static, contract=_contract(target_slice=static, current_slice=static))
    assert before["target_p50_series_rappen"][1] == 99_650_000  # 12/12 abgezogen


def test_reserve_account_tax_carries_the_same_share_in_target_and_current():
    """200'000 dauerhaftes Reservekonto, Dezember: SOLL = IST = Handrechnung
    (Reservekonto-Steuer Jahr 1: 200'000 x 0.0035 / 12 = 58.33)."""
    contract = _months(1)
    assert contract.reserve_account_tax_rappen(0, RESERVE) == 5_833
    assert contract.reserve_account_tax_rappen(1, RESERVE) == 70_000
    assert _contract().reserve_account_tax_rappen(0, RESERVE) == 70_000
    sim, _scopes, mc = _both([], contract=contract, ledger=_floor_ledger(), target_total=START - RESERVE)
    assert mc["current_p50_series_rappen"][:3] == DECEMBER
    for series in (mc["target_p50_series_rappen"], sim["target_mix_series_rappen"],
                   sim["current_mix_series_rappen"]):
        assert series[:3] == pytest.approx(DECEMBER, abs=1), series[:3]
    assert mc["target_p50_series_rappen"] == pytest.approx(mc["current_p50_series_rappen"], abs=1)


def test_builder_reads_the_months_the_solver_reads(monkeypatch):
    import services.wealth_cashflows as wc

    def kwargs(**extra):
        return lambda mandate: {"tax_regime": ZH, "base_calendar_year": 2026, "mandate_age_at_start": 60, **extra}

    monkeypatch.setattr(wc, "_mandate_tax_kwargs", kwargs(first_year_tax_months=1))
    contract = report_wealth_tax_contract(
        object(), target_replaced_tax_series_rappen=[0] * 8, current_replaced_tax_series_rappen=[0] * 8,
    )
    assert contract.first_year_tax_months == 1
    # Bestand ohne die Angabe: volles Jahr.
    monkeypatch.setattr(wc, "_mandate_tax_kwargs", kwargs())
    assert report_wealth_tax_contract(
        object(), target_replaced_tax_series_rappen=[0] * 8, current_replaced_tax_series_rappen=[0] * 8,
    ).first_year_tax_months == 12


def test_report_contract_of_a_real_mandate_follows_the_bound_valuation_date():
    """Dieselbe Quelle fuer Solver und Bericht: ``_build_tax_solver_kwargs``
    setzt die Restmonate des gebundenen Stichtags (14.12. -> 1), der
    Berichtsvertrag des Mandats traegt genau diesen Wert."""
    from datetime import date

    from test_h285_b3_valuation_year_tax_share import _mandate

    from services.cashflow_timeline import valuation_year_months
    from services.portfolio_engine_optimizer_integration import _build_tax_solver_kwargs
    from services.valuation_clock import bound_valuation_date

    for day, months in ((date(2026, 12, 14), 1), (date(2026, 3, 27), 10), (date(2026, 1, 1), 12)):
        with bound_valuation_date(day):
            mandate = _mandate()
            contract = report_wealth_tax_contract(
                mandate, target_replaced_tax_series_rappen=[0] * 5, current_replaced_tax_series_rappen=[0] * 5,
            )
            assert contract is not None
            assert contract.first_year_tax_months == months == valuation_year_months(day.year)
            assert contract.first_year_tax_months == _build_tax_solver_kwargs(mandate)["first_year_tax_months"]


def test_disclosure_states_the_share_as_a_planning_assumption():
    full = _contract().disclosure()
    assert "Monaten" not in full and "Steuerveranlagung" not in full
    text = _months(1).disclosure()
    assert text.startswith(full[: full.index(" Die Steuer auf Vermögen")])
    assert "anteilig für die verbleibenden 1 von 12 Monaten" in text
    assert "Planungsannahme, keine Steuerveranlagung" in text
    assert _run(contract=_months(1))["wealth_tax_disclosure"] == text
    for ascii_form in ("fuer", "Steuerschaetzung", "Vermoegen"):
        assert ascii_form not in text


@pytest.mark.parametrize("bad", [-1, 13, 1.5, "1", True, None])
def test_invalid_months_fail_closed(bad):
    contract = _months(bad)
    with pytest.raises(ValueError, match="first_year_tax_months"):
        contract.annual_tax_rappen(0, {"liquidity": START}, START)
    with pytest.raises(ValueError, match="first_year_tax_months"):
        contract.reserve_account_tax_rappen(0, RESERVE)
