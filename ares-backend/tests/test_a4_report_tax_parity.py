"""A-4 (H-283-Antwort §3): ein Steuervertrag fuer Bericht und Optimierer.

Befund: Der Optimierer (``scenario_engine.simulate_wealth_paths``) zieht bei
jedem Mandat mit Steuersitz je Jahr nach dem Wachstum und vor dem Cashflow
die Vermoegenssteuer vom positiven Pfadvermoegen ab. Die Berichtssimulation
(``_run_allocation_monte_carlo``: Erfolgsquote, Deckungsgrad, Faecher,
Verzehr, PDF) rechnete ohne diese Steuer (bzw. nur mit einer statischen
Schaetzung auf dem heutigen Vermoegen). Die Allokation war nach Steuern
gewaehlt, der Kunde sah die Zahlen vor Steuern.

Nachrechnung (deterministisch, Rendite 0, CH-ZH pauschal 35 bps, 10 Jahre):
1'000'000 CHF * (1 - 0.0035)^10 = 965'546.14 CHF (96'554'613.6 Rappen,
jahresweise auf Rappen gerundet 96'554'613 Rappen).
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from sqlalchemy.orm import configure_mappers  # noqa: E402

from database import Base  # noqa: E402,F401
from models import allocation, clients, mandates, profiling, review, snapshots, users, wealth  # noqa: E402,F401

configure_mappers()

import services.portfolio_engine_mc_simulation as mc  # noqa: E402
from models.allocation import CapitalMarketAssumption  # noqa: E402
from services.optimizer.scenario_engine import simulate_wealth_paths  # noqa: E402
from services.portfolio_engine import BUCKET_FIELDS, PortfolioSummary, _run_allocation_monte_carlo  # noqa: E402
from services.portfolio_engine_model_basis import _reporting_tax_basis  # noqa: E402
from services.retirement_phase import is_retired_in_year, retirement_status_series  # noqa: E402
from services.tax.regimes.ch import CHTaxRegime  # noqa: E402
from services.tax.regimes.generic import GenericFlatRateRegime  # noqa: E402
from services.wealth_cashflows import ReportWealthTaxContract, report_wealth_tax_contract  # noqa: E402

START = 100_000_000  # 1'000'000 CHF in Rappen
ZH = CHTaxRegime.for_canton("ZH")


@pytest.fixture(autouse=True)
def _valuation_date_first_of_january():
    """Auflage Abnahme 15.12.: die Szenarien rechnen ``start_year=2026`` als
    volles Jahr. Ohne gebundenen Stichtag kuerzt K-03/H285-01 (#995/#1069) das
    laufende Jahr nach der Wanduhr (z.B. 0.2778 statt 0.25)."""
    from datetime import date

    from services.valuation_clock import bound_valuation_date

    with bound_valuation_date(date(2026, 1, 1)):
        yield


def _cma(*, bonds_return_bps: int = 0, vol_bps: int = 0, cma_id: str = "cma-a4") -> CapitalMarketAssumption:
    values = {}
    for key in ("bonds_chf_ig", "bonds_fx_hedged", "equity_ch", "equity_intl",
                "real_estate_ch", "alternatives_gold", "liquidity"):
        is_bond = key.startswith("bonds")
        values[f"{key}_return_bps"] = bonds_return_bps if is_bond else (0 if not vol_bps else 500)
        values[f"{key}_vol_bps"] = vol_bps if (vol_bps and key != "liquidity") else 0
    return CapitalMarketAssumption(
        id=cma_id, assumption_set_name="A4", version=1, valid_from="2026-01-01", is_current=1,
        correlation_matrix_json="", sub_asset_class_assumptions_json="",
        created_by="test", created_at="2026-01-01T00:00:00.000Z", updated_at="2026-01-01T00:00:00.000Z", **values,
    )


def _contract(regime=ZH, horizon=10, *, target_slice=None, current_slice=None, retired=False) -> ReportWealthTaxContract:
    return ReportWealthTaxContract(
        tax_regime=regime, base_calendar_year=2026, mandate_age_at_start=60,
        is_retired_series=(retired,),
        target_replaced_tax_series_rappen=tuple(target_slice or [0] * horizon),
        current_replaced_tax_series_rappen=tuple(current_slice or [0] * horizon),
    )


def _stream(goal_id: str, amount: int, *, end="2035-12-31"):
    return SimpleNamespace(
        id=goal_id, label=goal_id, goal_type="Wiederkehrende_Ausgabe", goal_family="Cashflow",
        goal_scope="Beratungsvermoegen", rank=1, weight_bps=10_000, hardness="Primaer",
        value_mode="nominal", probability_pct=None, target_amount_rappen=amount,
        target_wealth_rappen=0, target_return_bps=0, frequency="jaehrlich",
        start_date="2026-01-01", target_date=end, horizon_years=None, is_ongoing=0,
    )


def _run(*, bucket="liquidity", cashflows=None, goals=(), contract=None, cma=None, sims=20,
         total_summary=None, total_wealth=START, simulation_prefs=None, reserve=0, reserve_releases=None):
    cashflows = list(cashflows if cashflows is not None else [0] * 10)
    summary = PortfolioSummary(
        amounts_rappen={key: (START if key == bucket else 0) for key in BUCKET_FIELDS}, total_rappen=START,
    )
    original = mc._monte_carlo_simulations
    mc._monte_carlo_simulations = lambda prefs: sims
    try:
        kwargs = dict(
            advisory_summary=summary, cashflow_projection_series_rappen=cashflows,
            goal_inflation_series_bps=[0] * len(cashflows),
            targets={key: (10_000 if key == bucket else 0) for key in BUCKET_FIELDS},
            minimums={key: 0 for key in BUCKET_FIELDS}, maximums={key: 10_000 for key in BUCKET_FIELDS},
            cma=cma or _cma(), goals=list(goals), advisory_wealth_rappen=START, total_wealth_rappen=total_wealth,
            policy=None, mandate_id="m-a4",
            simulation_prefs=simulation_prefs or {"transactionCostBps": 0, "rebalanceMode": "calendar"},
            start_year=2026, target_total_rappen=START - reserve, total_summary=total_summary,
        )
        if reserve_releases is not None:
            kwargs["reserve_release_series_rappen"] = list(reserve_releases)
        if contract is not None:
            kwargs["wealth_tax_contract"] = contract
        return _run_allocation_monte_carlo(**kwargs)
    finally:
        mc._monte_carlo_simulations = original


def _iterated(start: int, rate_bps: float, years: int, *, growth: float = 1.0, cashflow: int = 0) -> list[int]:
    out, value = [start], start
    for _ in range(years):
        value = int(round(value * growth))
        value = int(round(value * (1.0 - rate_bps / 10_000.0))) + cashflow
        out.append(value)
    return out


# ---------------------------------------------------------------------------
# Nachrechnung
# ---------------------------------------------------------------------------


def test_zero_return_flat_zh_after_tax_wealth_is_closed_form():
    result = _run(contract=_contract())
    closed_form = START * (1 - 0.0035) ** 10  # 96'554'613.6 Rappen
    for key in ("target_p50_series_rappen", "current_p50_series_rappen",
                "target_p10_series_rappen", "target_p90_series_rappen"):
        assert result[key][10] == pytest.approx(closed_form, abs=2), (key, result[key])
    assert result["target_p50_series_rappen"] == _iterated(START, 35.0, 10)
    assert result["target_p50_series_rappen"][10] == 96_554_613
    # Ohne Steuervertrag (vorher): 1'000'000 CHF unveraendert.
    assert _run()["target_p50_series_rappen"][10] == START


def test_recurring_goal_flips_from_full_success_only_because_of_tax():
    # 10 Raten zu 100'000 CHF aus 1'000'000 CHF bei Rendite 0: ohne Steuer
    # genau gedeckt (Pfad endet bei 0, nie negativ) -> 100 %.
    goal = _stream("rente", 10_000_000)
    before = _run(goals=[goal])["goal_summaries"][0]
    after = _run(goals=[goal], contract=_contract())["goal_summaries"][0]
    assert before["success_rate_pct"] == 100
    assert before["funded_ratio_p50"] == pytest.approx(1.0)
    assert after["success_rate_pct"] == 0
    # Nachrechnung Deckungsgrad nach Steuern: Pfad nach Steuer und Rate je
    # Jahr; die Raten werden voll bezahlt, solange das Vermoegen reicht.
    value, paid = START, 0
    for _ in range(10):
        value = int(round(value * (1 - 0.0035)))
        pay = min(max(0, value), 10_000_000)
        paid += pay
        value -= 10_000_000
    assert after["funded_ratio_p50"] == pytest.approx(paid / 100_000_000, abs=0.001), after
    assert after["funded_ratio_p50"] < 1.0
    current = _run(goals=[goal], contract=_contract())["current_goal_summaries"][0]
    assert current["success_rate_pct"] == 0


def test_depletion_and_downside_follow_after_tax_paths():
    # 1'000'000 CHF, -100'000/Jahr: ohne Steuer genau 0 nach 10 Jahren (kein
    # Verzehr vor dem Horizont), mit Steuer im Jahr 10 negativ -> 100 %.
    before = _run(cashflows=[-10_000_000] * 10)
    after = _run(cashflows=[-10_000_000] * 10, contract=_contract())
    assert before["target_depletion_probability_pct"] == 100  # 0 zaehlt als aufgezehrt
    assert before["target_p50_series_rappen"][10] == 0
    assert after["target_p50_series_rappen"][10] < 0
    assert after["target_depletion_median_year"] <= before["target_depletion_median_year"]


# ---------------------------------------------------------------------------
# Paritaet mit dem Optimierer
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("cashflow", [0, -1_000_000, 2_500_000])
def test_flat_regime_report_median_matches_optimizer_on_zero_vol_cma(cashflow):
    """Gleiche Steuer, gleiche Reihenfolge (Wachstum -> Steuer -> Cashflow):
    Bonds 2 % ohne Volatilitaet, CH-ZH 35 bps, 10 Jahre."""
    report = _run(bucket="bonds", cma=_cma(bonds_return_bps=200), cashflows=[cashflow] * 10,
                  contract=_contract())["target_p50_series_rappen"]
    growth = 1.02
    paths = np.full((4, 10, 5), 1.0)
    paths[:, :, 1] = growth
    optimizer = simulate_wealth_paths(
        initial_wealth_rappen=START, weights=np.array([0.0, 1.0, 0.0, 0.0, 0.0]),
        return_paths=paths, cashflow_series_rappen=[cashflow] * 10, tax_regime=ZH,
        base_calendar_year=2026, mandate_age_at_start=60, tax_mode="median",
    )
    median = np.median(optimizer, axis=0)
    assert report[10] != START
    for year in range(11):
        assert report[year] == pytest.approx(float(median[year]), abs=10), (year, report, median)
    # Gegenprobe: vor A-4 lag der Bericht um die ganze Steuer daneben.
    untaxed = _run(bucket="bonds", cma=_cma(bonds_return_bps=200), cashflows=[cashflow] * 10)
    assert untaxed["target_p50_series_rappen"][10] - float(median[10]) > 3_000_000


def test_tax_context_fields_match_optimizer_contract():
    seen = []

    class Spy(GenericFlatRateRegime):
        def annual_wealth_tax(self, ctx):
            seen.append((ctx.year_index, ctx.calendar_year, ctx.age, ctx.is_retired))
            return super().annual_wealth_tax(ctx)

    regime = Spy(id="SPY", wealth_tax_bps_pa=10.0)
    retired = retirement_status_series(2026, 3, 2027)
    contract = ReportWealthTaxContract(
        tax_regime=regime, base_calendar_year=2026, mandate_age_at_start=64,
        is_retired_series=retired, target_replaced_tax_series_rappen=(0, 0, 0),
        current_replaced_tax_series_rappen=(0, 0, 0),
    )
    for t in range(5):
        contract.tax_context(t, 1.0)
        ctx = contract.tax_context(t, 1.0)
        assert ctx.year_index == t and ctx.calendar_year == 2026 + t and ctx.age == 64 + t
        assert ctx.is_retired == is_retired_in_year(retired, t)
    _run(cashflows=[0] * 3, contract=contract, sims=1)
    # SOLL und IST, je Jahr, Kontext wie im Solver.
    assert sorted(set(seen)) == [(0, 2026, 64, False), (1, 2027, 65, True), (2, 2028, 66, True)]


def test_builder_uses_solver_tax_basis_and_retirement_series(monkeypatch):
    import services.wealth_cashflows as wc

    monkeypatch.setattr(wc, "_mandate_tax_kwargs", lambda mandate: {
        "tax_regime": ZH, "base_calendar_year": 2026, "mandate_age_at_start": 60,
        "retirement_calendar_year": 2030,
    })
    contract = report_wealth_tax_contract(
        object(), target_replaced_tax_series_rappen=[-1] * 8, current_replaced_tax_series_rappen=[-2] * 8,
    )
    assert contract.is_retired_series == retirement_status_series(2026, 8, 2030)
    assert contract.tax_regime is ZH
    assert contract.replaced_tax_rappen(3, current=False) == -1
    assert contract.replaced_tax_rappen(3, current=True) == -2
    assert contract.replaced_tax_rappen(99, current=True) == 0
    # Ohne Steuersitz bzw. ohne effektive Steuer: kein Vertrag.
    monkeypatch.setattr(wc, "_mandate_tax_kwargs", lambda mandate: {"base_calendar_year": 2026})
    assert report_wealth_tax_contract(object(), target_replaced_tax_series_rappen=None,
                                      current_replaced_tax_series_rappen=None) is None
    from services.tax.regimes.de import DETaxRegime

    monkeypatch.setattr(wc, "_mandate_tax_kwargs", lambda mandate: {"tax_regime": DETaxRegime()})
    assert report_wealth_tax_contract(object(), target_replaced_tax_series_rappen=None,
                                      current_replaced_tax_series_rappen=None) is None
    assert report_wealth_tax_contract(None, target_replaced_tax_series_rappen=None,
                                      current_replaced_tax_series_rappen=None) is None


def test_builder_on_real_mandate_without_jurisdiction_returns_none():
    from models.mandates import Mandate

    mandate = Mandate(id="m-none", client_id="c", tax_jurisdiction=None)
    assert report_wealth_tax_contract(mandate, target_replaced_tax_series_rappen=[0],
                                      current_replaced_tax_series_rappen=[0]) is None


def test_dividend_tax_order_matches_optimizer_when_yields_are_given():
    regime = GenericFlatRateRegime(id="DIV", wealth_tax_bps_pa=50.0, dividend_tax_bps=3000.0)
    yields = (("equities", 0.0), ("bonds", 200.0), ("real_estate", 0.0), ("alternatives", 0.0), ("liquidity", 0.0))
    contract = ReportWealthTaxContract(
        tax_regime=regime, base_calendar_year=2026, mandate_age_at_start=None, is_retired_series=(False,),
        target_replaced_tax_series_rappen=(0,) * 5, current_replaced_tax_series_rappen=(0,) * 5,
        dividend_yield_bps_per_bucket=yields,
    )
    report = _run(bucket="bonds", cashflows=[0] * 5, contract=contract)["target_p50_series_rappen"]
    paths = np.full((2, 5, 5), 1.0)
    optimizer = simulate_wealth_paths(
        initial_wealth_rappen=START, weights=np.array([0.0, 1.0, 0.0, 0.0, 0.0]), return_paths=paths,
        cashflow_series_rappen=[0] * 5, tax_regime=regime,
        dividend_yield_bps_per_bucket=np.array([0.0, 200.0, 0.0, 0.0, 0.0]),
    )
    # (1 - 30 % * 2 %) * (1 - 0.5 %) je Jahr
    for year in range(6):
        assert report[year] == pytest.approx(float(optimizer[0, year]), abs=5)
    assert report[5] == pytest.approx(START * ((1 - 0.006) * (1 - 0.005)) ** 5, abs=5)


# ---------------------------------------------------------------------------
# Cashflow-Vertrag: keine Doppelzaehlung, keine fehlende Steuer
# ---------------------------------------------------------------------------


def test_static_slice_is_replaced_not_double_counted():
    # Statische Schaetzung im Cashflow: 3'500 CHF/Jahr (35 bps auf 1 Mio.).
    static = [-350_000] * 10
    with_contract = _run(cashflows=static, contract=_contract(target_slice=static, current_slice=static))
    assert with_contract["target_p50_series_rappen"] == _iterated(START, 35.0, 10)
    assert with_contract["current_p50_series_rappen"] == _iterated(START, 35.0, 10)


def test_tax_on_external_wealth_stays_a_cashflow():
    # Schaetzung auf 2 Mio. Gesamtvermoegen (-7'000 CHF), ersetzt wird nur die
    # Scheibe des simulierten Beratungsvermoegens (-3'500 CHF).
    static_total = [-700_000] * 10
    advisory_slice = [-350_000] * 10
    result = _run(cashflows=static_total, contract=_contract(target_slice=advisory_slice, current_slice=advisory_slice))
    assert result["target_p50_series_rappen"] == _iterated(START, 35.0, 10, cashflow=-350_000)


def test_target_and_current_slices_are_separate():
    # IST simuliert die externe Reserve mit -> eigene (groessere) Scheibe.
    static = [-350_000] * 10
    result = _run(cashflows=static, contract=_contract(target_slice=[-300_000] * 10, current_slice=static))
    assert result["current_p50_series_rappen"] == _iterated(START, 35.0, 10)
    assert result["target_p50_series_rappen"] == _iterated(START, 35.0, 10, cashflow=-50_000)


# ---------------------------------------------------------------------------
# Auflage Abnahme 15.12.: Reservekonto mit derselben Steuerbasis in SOLL und IST
# ---------------------------------------------------------------------------

RESERVE = 20_000_000  # 200'000 CHF externe Reserve, SOLL investiert 800'000


def test_reserve_account_is_taxed_in_target_like_in_current_without_static_slice():
    """Reproducer H3: 1 Mio., davon 200'000 dauerhaftes Reservekonto, ZH
    35 bps, Rendite 0, keine Steuerschaetzung im Cashflow.

    Von Hand, Jahr 1:  IST  1'000'000 x 0.9965                     = 996'500.00
                       SOLL 800'000 x 0.9965 - 200'000 x 0.0035
                            = 797'200 - 700 = 796'500, + Konto 200'000 = 996'500.00
              Jahr 2:  IST  996'500 x 0.9965                       = 993'012.25
                       SOLL 796'500 x 0.9965 - 700 + 200'000       = 993'012.25
    Vorher SOLL 997'200.00 / 994'409.80 (Reservekonto unversteuert)."""
    result = _run(contract=_contract(), reserve=RESERVE)
    assert result["current_p50_series_rappen"][:3] == [100_000_000, 99_650_000, 99_301_225]
    assert result["target_p50_series_rappen"][:3] == [100_000_000, 99_650_000, 99_301_225]
    assert result["target_p50_series_rappen"] == result["current_p50_series_rappen"] == _iterated(START, 35.0, 10)


def test_reserve_account_tax_replaces_the_static_reserve_slice():
    """Steuerschaetzung im Cashflow aktiv: -3'500 auf 1 Mio. Der Solver-Stand
    ersetzt im SOLL nur die Scheibe des investierten Vermoegens (-2'800), die
    -700 auf die Reserve blieben statisch. Jetzt ersetzt der SOLL-Pfad wie der
    IST-Pfad die ganze Scheibe und versteuert den Kontostand dynamisch --
    nicht doppelt."""
    static = [-350_000] * 10
    result = _run(cashflows=static, reserve=RESERVE,
                  contract=_contract(target_slice=[-280_000] * 10, current_slice=static))
    assert result["target_p50_series_rappen"] == result["current_p50_series_rappen"] == _iterated(START, 35.0, 10)


def test_released_reserve_is_taxed_exactly_once():
    """Freigabe der ganzen Reserve im Jahr 2027 (Index 1): bis dahin Steuer
    auf den Kontostand, danach liegt das Geld im Pfad und wird dort versteuert.
    SOLL bleibt in jedem Jahr gleich IST."""
    result = _run(contract=_contract(), reserve=RESERVE, reserve_releases=[0, RESERVE] + [0] * 8)
    assert result["external_reserve_balance_series_rappen"][:3] == [RESERVE, RESERVE, 0]
    assert result["target_p50_series_rappen"] == result["current_p50_series_rappen"] == _iterated(START, 35.0, 10)


def test_reserve_account_tax_helper_by_hand():
    contract = _contract()
    assert contract.reserve_account_tax_rappen(0, RESERVE) == 70_000  # 200'000 x 0.35 % = 700 CHF
    assert contract.reserve_account_tax_rappen(3, 0) == 0
    assert contract.replaced_tax_rappen(0, current=False, reserve_rappen=0) == 0
    # ersetzte Scheibe des ganzen Beratungsvermoegens (negativ) + Steuer auf das Konto
    sliced = _contract(target_slice=[-280_000] * 10, current_slice=[-350_000] * 10)
    assert sliced.replaced_tax_rappen(0, current=False) == -280_000
    assert sliced.replaced_tax_rappen(0, current=False, reserve_rappen=RESERVE) == -350_000 + 70_000
    assert sliced.replaced_tax_rappen(0, current=True, reserve_rappen=RESERVE) == -350_000


def test_total_paths_carry_the_advisory_tax_amount():
    total = PortfolioSummary(
        amounts_rappen={key: (2 * START if key == "liquidity" else 0) for key in BUCKET_FIELDS}, total_rappen=2 * START,
    )
    before = _run(total_summary=total, total_wealth=2 * START)
    after = _run(total_summary=total, total_wealth=2 * START, contract=_contract())
    taxes = START - _iterated(START, 35.0, 10)[10]
    assert before["total_target_p50_series_rappen"][10] == 2 * START
    assert after["total_target_p50_series_rappen"][10] == pytest.approx(2 * START - taxes, abs=10)
    assert after["total_current_p50_series_rappen"][10] == pytest.approx(2 * START - taxes, abs=10)


# ---------------------------------------------------------------------------
# Ohne Steuersitz bitidentisch, keine neuen Zufallszahlen
# ---------------------------------------------------------------------------


def _stochastic_case(**extra):
    total = PortfolioSummary(
        amounts_rappen={"equities": START, "bonds": START // 2, "real_estate": 0, "alternatives": 0,
                        "liquidity": START // 4},
        total_rappen=START + START // 2 + START // 4,
    )
    goals = [_stream("rente", 6_000_000), _stream("kurz", 3_000_000, end="2029-12-31")]
    return _run(bucket="equities", cma=_cma(bonds_return_bps=150, vol_bps=1200, cma_id="cma-a4-stoch"),
                cashflows=[-500_000] * 12, goals=goals, sims=60, total_summary=total,
                total_wealth=total.total_rappen, **extra)


def _digest(result: dict) -> str:
    return hashlib.sha256(json.dumps(result, sort_keys=True, default=str).encode()).hexdigest()


# sha256 des Ergebnisses OHNE A-4 auf der gestapelten Basis (Commit 2ef03591 =
# K-01 + A-3 + A-6 + A-7, gleiche Eingaben). Auf ad4e9bc9 (nur K-01) war es
# 1153897d...0e85b44d; der Fall hat zwei Ausgabenziele, darum aendern A-3
# (Faecher p5..p90 und Verzehr aus dem Plan-Scope; Digest danach e6f9852d...)
# und A-6 (Gesamtvermoegens-Faecher aus dem Plan-Scope) genau diese Schluessel
# -- gewollt und in deren PRs belegt. A-7 aendert hier nichts (keine
# Freigaben). Nachgerechnet per ``git archive <sha>`` je Stufe; der Merge mit
# A-4 liefert ohne Steuervertrag exakt den Wert von 2ef03591.
# Auflage Abnahme 15.12. (A-3, #1034): das Verlustrisiko
# (``target_downside_probability_pct``) liest jetzt den Plan-Scope wie Faecher
# und Verzehrrisiko. Der Fall hat zwei Ausgabenziele, darum aendert sich genau
# dieser eine Schluessel (613390a5...5472033f -> c4edcfdb...a2a45473);
# nachgerechnet: mit der alten Zeile (Endwerte des Pfads ohne Zielabfluesse)
# liefert derselbe Stand wieder 613390a5.... Die K-01-Auflage (#993,
# Einmalziele) und die A-4-Auflage (Reservekonto) aendern hier nichts (keine
# Einmalziele, kein Steuervertrag).
# Integration K-25a (#1023) x A-4 (tester/2026-12-20, H-289): K-25a weist den
# risikofreien Satz der Sharpe-Ratio aus und fuegt dem Ergebnis genau drei
# Schluessel hinzu (``risk_free_bps``, ``risk_free_source``,
# ``risk_free_missing_reason``); sonst ist das Ergebnis identisch (JSON-Vergleich
# PR-Kette #1082@dc1b20bd gegen den Integrationsstand). PR-Kette allein:
# c4edcfdb...a2a45473; derselbe Integrationswert wie im Stand 15.12. (H-286).
# Integration tester/2026-12-22b (H-303) x H301-02 (#1142): jede MC-Zielzeile
# traegt neu ``evaluation_status`` ("evaluated") und ``not_evaluated_reason``
# (None); sonst ist das Ergebnis identisch (JSON-Vergleich 790f1a56 gegen den
# Integrationsstand: nur diese zwei Schluessel je Zielzeile kommen hinzu).
# Vorher 37fc4acf...5c68a6e4c4b79.
# H-370 (mcdet): der Seed der Allokations-MC ist ein Inhalts-Seed
# (MC_SEED_SCHEME v2: CMA-Momente statt cma.id, keine mandate_id); der Fall
# hier zieht damit einmalig einen anderen, jetzt prozess- und DB-stabilen
# Wuerfel. Gleiche Mathematik, nur ein anderer Seed (lokal Windows und CI
# Linux derselbe Wert). Vorher 0a70099bf300...016b6cdc299e2.
# mcq (H-375 F2): Seed-Schema v3 (Common Random Numbers: nur Horizont,
# Pfadzahl, Anlageklassen) -- wieder einmalig ein anderer Wuerfel, gleiche
# Mathematik. Vorher 6b34b5ac5830...b07645d713d4f.
# mcq (H-375 F1/F4): vektorisierter Kern mit antithetischen Ziehungen
# (pcg64-standard-normal-antithetic-v1) und neue Payload-Felder
# (seed_scheme, draw_scheme, mc_model_version, calculation_digest,
# display_precision); die Paritaet zur alten Schleife bei gleichen Ziehungen
# belegt tests/test_h375_mc_kernel_parity.py. Vorher 0ecc194f48c6...c457da6f86.
# Der Rechennachweis bindet die Momente vor ``math.log`` (plattformtreu:
# Windows und Linux CI derselbe Wert).
PRE_A4_DIGEST = "5543e6b8f07db6bd2372881a4d31f697fdf5f4e1da79eaeeaa14f6fc84095953"


def _without_h310c_shortfall_reference(result: dict) -> tuple[dict, list]:
    """H-310c (7.1, PR #1159): jede MC-Zielzeile (SOLL und IST) traegt neu
    ``shortfall_reference_rappen`` (Bezugsgroesse des Fehlbetrags); sonst ist
    das Ergebnis identisch (JSON-Vergleich 05b2874d gegen #1159: nur dieser
    Schluessel kommt hinzu). Der Pin bleibt, der neue Schluessel wird separat
    geprueft."""
    stripped = json.loads(json.dumps(result, sort_keys=True, default=str))
    added = [row.pop("shortfall_reference_rappen")
             for key in ("goal_summaries", "current_goal_summaries")
             for row in stripped.get(key) or []]
    return stripped, added


def test_without_contract_results_are_bit_identical_to_before():
    stripped, added = _without_h310c_shortfall_reference(_stochastic_case())
    # W4-4 (H-314): das Ergebnis traegt neu die kumulierte Verzehrreihe je
    # Spalte (dieselben Pfade, letzte Spalte = target_depletion_probability_pct);
    # sonst identisch. Der Pin bleibt, der neue Schluessel wird hier geprueft.
    cumulative = stripped.pop("target_depletion_cumulative_pct_by_column")
    assert cumulative[-1] == stripped["target_depletion_probability_pct"]
    assert cumulative == sorted(cumulative) and len(cumulative) == len(stripped["year_labels"])
    # C-H333-01: Zaehler und Nenner derselben Reihe (keine neuen Zufallszahlen);
    # die gerundeten Prozente sind genau ihr Anzeigewert.
    counts = stripped.pop("target_depletion_cumulative_paths_by_column")
    assert counts["paths"] == stripped["simulations"] and len(counts["depleted"]) == len(cumulative)
    assert cumulative == [int(round(k / counts["paths"] * 100)) for k in counts["depleted"]]
    # H-321 P1-1/P2-3: Achse als Jahresende und ihre Marken (reine Ableitung der
    # year_labels, core.depletion_display); hier geprueft, dann wie oben entfernt.
    from core.depletion_display import fan_axis_tick_indices, fan_axis_year_labels

    axis = stripped.pop("axis_year_labels")
    assert axis == fan_axis_year_labels(stripped["year_labels"])
    assert stripped.pop("axis_tick_indices") == fan_axis_tick_indices(axis)
    # mcq2 (A1212 A1/A3): Zaehler/Nenner je Zielzeile (SOLL und IST), P25-Rundungsstufe,
    # Kennzahl-Stufen (>= 2 SE) und die Plan-Solvenz derselben Pfade; JSON-Vergleich
    # gegen 934d869d: nur diese Schluessel kommen hinzu (keine neuen Zufallszahlen); hier geprueft, dann entfernt.
    plan = stripped.pop("target_plan_solvency")
    assert plan["sample_paths"] == stripped["simulations"] and 0 <= plan["success_paths"] <= plan["sample_paths"]
    steps = stripped["display_precision"].pop("kpi_steps_bps")
    assert steps and all(isinstance(v, int) and v > 0 for v in steps.values())
    for row in (stripped.get("goal_summaries") or []) + (stripped.get("current_goal_summaries") or []):
        paths = row.pop("sample_paths")
        success = row.pop("success_paths")
        row.pop("shortfall_p25_display_step_rappen")
        assert paths == stripped["simulations"]
        assert row["success_rate_pct"] == int(round(success / paths * 100))
    # mcq5 (H-399 D2): exaktes p = k/n neben jedem geklemmten Ganzzahlfeld (dieselben
    # Zaehler, keine neuen Zufallszahlen); hier geprueft, dann entfernt.
    for exact, pct in (("target_depletion_probability", "target_depletion_probability_pct"),
                       ("current_depletion_probability", "current_depletion_probability_pct"),
                       ("target_loss_probability_1y", "target_loss_probability_1y_pct"),
                       ("current_loss_probability_1y", None),
                       ("target_downside_probability", "target_downside_probability_pct")):
        value = stripped.pop(exact)
        assert 0.0 <= value <= 1.0, exact
        if pct is not None and stripped.get(pct) is not None:
            assert abs(value * 100 - stripped[pct]) <= 1, (exact, value, stripped[pct])
    assert _digest(stripped) == PRE_A4_DIGEST
    # Bezugsgroesse = Zielbetrag/Summe der Zahlungen (vom Bewertungsdatum
    # abhaengig, darum kein fester Wert): SOLL und IST dieselbe, je Ziel > 0.
    assert len(added) == 4 and added[:2] == added[2:]
    assert all(isinstance(value, int) and value > 0 for value in added)


def test_contract_draws_no_new_random_numbers():
    plain = _stochastic_case()
    taxed = _stochastic_case(contract=_contract(horizon=12))
    assert taxed["seed"] == plain["seed"]
    # Marktkennzahlen (vor Cashflow und Steuer) kommen aus demselben Strom.
    for key in ("target_annualized_return_p50_bps", "current_annualized_return_p50_bps",
                "target_var_95_1y_bps", "target_cvar_95_1y_bps", "target_loss_probability_1y_pct",
                "target_max_drawdown_p50_bps", "current_max_drawdown_p50_bps", "target_volatility_1y_bps"):
        assert taxed[key] == plain[key], key
    assert taxed["target_p50_series_rappen"][-1] < plain["target_p50_series_rappen"][-1]
    assert taxed["wealth_tax_basis"] == "per_path_rate_CHTaxRegime"
    assert "wealth_tax_basis" not in plain


# ---------------------------------------------------------------------------
# Offenlegung
# ---------------------------------------------------------------------------


def test_reporting_tax_basis_and_customer_disclosure():
    taxed = _run(contract=_contract())
    assert _reporting_tax_basis(taxed, False) == "per_path_rate_CHTaxRegime"
    assert _reporting_tax_basis(taxed, True) == (
        "per_path_rate_CHTaxRegime_plus_external_estimated_wealth_tax_cashflow"
    )
    plain = _run()
    assert _reporting_tax_basis(plain, False) == "configured_cashflows"
    assert _reporting_tax_basis(plain, True) == "estimated_wealth_tax_cashflow"
    text = taxed["wealth_tax_disclosure"]
    assert "nach der modellierten Vermögenssteuer" in text
    assert "Vermögensfächer" in text and "(CH-ZH, 0.35 % p. a.)" in text
    for ascii_form in ("Vermoegen", "faecher", "Faecher"):
        assert ascii_form not in text


# ---------------------------------------------------------------------------
# Auflage Codex H-284 / H-287 (A-9): progressives Regime nicht als
# solveridentisch ausweisen
# ---------------------------------------------------------------------------


class _ProgressiveRegime:
    """Synthetischer Stufentarif (kein echter Steuersatz): 10 bps bis
    1 Mio., darueber 50 bps auf das ganze Vermoegen."""

    id = "TEST-PROGRESSIV"
    supports_wealth_tax = True

    def annual_wealth_tax(self, ctx):
        bps = 10.0 if float(ctx.wealth_rappen) <= 100_000_000 else 50.0
        return SimpleNamespace(effective_bps=bps, amount_rappen=float(ctx.wealth_rappen) * bps / 10000.0)

    def dividend_tax(self, ctx, income):
        return SimpleNamespace(effective_bps=0.0, amount_rappen=0.0)


def test_flat_regime_is_declared_identical_to_the_optimizer():
    contract = _contract()
    assert contract.rate_is_wealth_independent() is True
    assert contract.basis_id() == "per_path_rate_CHTaxRegime"
    assert "mit derselben Steuerbasis, unter der die Strategie optimiert wurde" in contract.disclosure()


def test_progressive_regime_is_not_declared_identical_to_the_optimizer():
    contract = _contract(regime=_ProgressiveRegime())
    assert contract.rate_is_wealth_independent() is False
    assert contract.basis_id() == "per_path_rate__ProgressiveRegime_rate_differs_from_optimizer"
    text = contract.disclosure()
    assert "derselben Steuerbasis" not in text
    assert "nicht mit jener der Optimierung identisch" in text
    assert "Median und Bandbreiten können abweichen" in text
    assert "nach der modellierten Vermögenssteuer (TEST-PROGRESSIV)" in text
    for ascii_form in ("Vermoegen", "haengt", "koennen"):
        assert ascii_form not in text


def test_progressive_regime_really_differs_between_path_rate_and_median_rate():
    """Nachrechnung, warum die Aussage nicht gilt: drei Pfade 0.5 / 0.9 / 2 Mio.
    Bericht (Satz je Pfad): 500 + 900 + 10'000 = 11'400. Solver (ein Satz am
    Median 0.9 Mio. = 10 bps): 500 + 900 + 2'000 = 3'400."""
    contract = _contract(regime=_ProgressiveRegime())
    wealth = [50_000_000, 90_000_000, 200_000_000]
    per_path = [round(contract.annual_tax_rappen(0, {}, w)) for w in wealth]
    assert per_path == [50_000, 90_000, 1_000_000]
    median_bps = _ProgressiveRegime().annual_wealth_tax(contract.tax_context(0, 90_000_000)).effective_bps
    at_median_rate = [round(w * median_bps / 10000) for w in wealth]
    assert at_median_rate == [50_000, 90_000, 200_000]
    assert sum(per_path) != sum(at_median_rate)


def test_unprobeable_regime_is_not_declared_identical():
    class _Broken(_ProgressiveRegime):
        def annual_wealth_tax(self, ctx):
            raise RuntimeError("keine Parameter")

    contract = _contract(regime=_Broken())
    assert contract.rate_is_wealth_independent() is False
    assert contract.basis_id().endswith("_rate_differs_from_optimizer")


def test_progressive_basis_reaches_the_report_model_basis():
    taxed = _run(contract=_contract(regime=_ProgressiveRegime()))
    assert _reporting_tax_basis(taxed, False) == "per_path_rate__ProgressiveRegime_rate_differs_from_optimizer"
    assert "nicht mit jener der Optimierung identisch" in taxed["wealth_tax_disclosure"]


# ---------------------------------------------------------------------------
# Produktionspfad: Generierung und Reload tragen denselben Steuervertrag
# ---------------------------------------------------------------------------


def _generate_and_reload(session_factory, *, jurisdiction, estimate=0, suffix):
    from models.allocation import OptimizerPolicy, TargetAllocation
    from models.mandates import Mandate
    from models.profiling import RiskAssessment
    import services.portfolio_engine as pe
    from test_optimizer_shadow_mode import _seed_realistic_mandate

    advisor_id, _cid, mandate_id, _aid, _gid = _seed_realistic_mandate(session_factory, suffix=suffix)
    with session_factory() as session:
        mandate = session.query(Mandate).filter(Mandate.id == mandate_id).one()
        mandate.tax_jurisdiction = jurisdiction
        mandate.tax_overrides_json = None
        mandate.tax_estimate_in_cashflow_enabled = estimate
        session.commit()
        generated = pe.generate_target_allocation(session, mandate, advisor_id, None)
        session.commit()
        allocation = session.query(TargetAllocation).filter(
            TargetAllocation.id == generated["target_allocation"].id).one()
        reloaded = pe.build_target_payload_from_allocation(
            session, mandate, allocation,
            session.query(OptimizerPolicy).filter(OptimizerPolicy.id == allocation.policy_id).one(),
            session.query(CapitalMarketAssumption).filter(
                CapitalMarketAssumption.id == allocation.capital_market_assumptions_id).one(),
            session.query(RiskAssessment).filter(RiskAssessment.id == allocation.based_on_assessment_id).one(),
            preferences=None,
        )
    return generated, reloaded


def test_generate_and_reload_report_after_tax_with_same_contract(tmp_path):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    engine = create_engine(f"sqlite:///{tmp_path / 'a4.db'}", connect_args={"check_same_thread": False})
    session_factory = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    try:
        plain, plain_reloaded = _generate_and_reload(session_factory, jurisdiction=None, suffix="a4-none")
        taxed, taxed_reloaded = _generate_and_reload(session_factory, jurisdiction="CH-ZH", suffix="a4-zh")
        estimated, _ = _generate_and_reload(session_factory, jurisdiction="CH-ZH", estimate=1, suffix="a4-zh-est")
    finally:
        Base.metadata.drop_all(bind=engine)
        engine.dispose()

    # Ohne Steuersitz: Basis wie bisher, kein Offenlegungstext.
    assert plain["monte_carlo"]["model_basis"]["tax_basis"] == "configured_cashflows"
    assert "tax_disclosure" not in plain["monte_carlo"]["model_basis"]
    assert "wealth_tax_basis" not in plain["monte_carlo"]
    assert plain_reloaded["monte_carlo"]["model_basis"]["tax_basis"] == "configured_cashflows"
    # Mit Steuersitz: Bericht nach der modellierten Steuer, Generierung und Reload gleich.
    for payload in (taxed, taxed_reloaded):
        basis = payload["monte_carlo"]["model_basis"]
        assert basis["tax_basis"] == "per_path_rate_CHTaxRegime"
        assert "nach der modellierten Vermögenssteuer (CH-ZH, 0.35 % p. a.)" in basis["tax_disclosure"]
    assert taxed["model_basis"]["reporting"]["tax_basis"] == "per_path_rate_CHTaxRegime"
    for key in ("target_p50_series_rappen", "current_p50_series_rappen", "goal_summaries"):
        assert taxed["monte_carlo"][key] == taxed_reloaded["monte_carlo"][key], key
    assert estimated["monte_carlo"]["model_basis"]["tax_basis"] == (
        "per_path_rate_CHTaxRegime_plus_external_estimated_wealth_tax_cashflow"
    )
