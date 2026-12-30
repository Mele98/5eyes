"""K-01 (H-282): Erfolgsquote von Ausgabenzielen mit den Entnahmen im Pfad.

Befund der Kaeuferpruefung: 1 Mio., 80'000/Jahr, 25 Raten -- angezeigt 84 %
(IST 80 %), eigene Simulation 38 % (IST 22 %). Die Berichtssimulation zog die
Ziele nie vom Pfad ab und verglich bei wiederkehrenden Zielen das Endvermoegen
OHNE Entnahmen mit der Summe der Raten.

Regel jetzt wie im Solver (``priority_funded``): je Ziel ein Pfad mit den
Abfluessen aller Ziele bis und mit eigenem Rang; erreicht, wenn dieser Pfad an
jeder eigenen Faelligkeit >= 0 ist.
"""
from __future__ import annotations

import math
import random
import sys
from pathlib import Path
from types import SimpleNamespace

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import pytest
from sqlalchemy.orm import configure_mappers
from database import Base  # noqa: F401
from models import (  # noqa: F401
    allocation, clients, mandates, profiling, review, snapshots, users, wealth,
)
configure_mappers()

import services.portfolio_engine as pe
from models.allocation import CapitalMarketAssumption
from services.portfolio_engine import BUCKET_FIELDS, PortfolioSummary, _run_allocation_monte_carlo

START_YEAR = 2026


@pytest.fixture(autouse=True)
def _valuation_date_first_of_january():
    """Auflage Abnahme 15.12.: die Szenarien rechnen ``start_year=2026`` als
    volles Jahr. Ohne gebundenen Stichtag kuerzt K-03/H285-01 (#995/#1069) das
    laufende Jahr nach der Wanduhr (z.B. 0.2778 statt 0.25)."""
    from datetime import date

    from services.valuation_clock import bound_valuation_date

    with bound_valuation_date(date(2026, 1, 1)):
        yield


def _cma(equity_return_bps: int = 0, equity_vol_bps: int = 0) -> CapitalMarketAssumption:
    return CapitalMarketAssumption(
        id="cma-k01", assumption_set_name="K01", version=1, valid_from="2026-01-01", is_current=1,
        bonds_chf_ig_return_bps=0, bonds_chf_ig_vol_bps=0,
        bonds_fx_hedged_return_bps=0, bonds_fx_hedged_vol_bps=0,
        equity_ch_return_bps=equity_return_bps, equity_ch_vol_bps=equity_vol_bps,
        equity_intl_return_bps=equity_return_bps, equity_intl_vol_bps=equity_vol_bps,
        real_estate_ch_return_bps=0, real_estate_ch_vol_bps=0,
        alternatives_gold_return_bps=0, alternatives_gold_vol_bps=0,
        liquidity_return_bps=0, liquidity_vol_bps=0,
        correlation_matrix_json="", sub_asset_class_assumptions_json="",
        created_by="t", created_at="2026-01-01T00:00:00.000Z", updated_at="2026-01-01T00:00:00.000Z",
    )


def _goal(goal_id: str, goal_type: str, amount_rappen: int, *, rank: int = 1, frequency: str = "einmalig",
          start_date: str | None = None, target_date: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        id=goal_id, label=goal_id, goal_type=goal_type, goal_family="Cashflow", goal_scope="Beratungsvermögen",
        rank=rank, weight_bps=5000, hardness="Primär", value_mode="nominal", probability_pct=None,
        target_amount_rappen=amount_rappen, target_wealth_rappen=0, target_return_bps=0,
        frequency=frequency, start_date=start_date, target_date=target_date, horizon_years=None, is_ongoing=0,
    )


def _run(*, bucket: str, start_rappen: int, cashflows: list[int], goals: list, cma: CapitalMarketAssumption) -> dict:
    summary = PortfolioSummary(
        amounts_rappen={k: (start_rappen if k == bucket else 0) for k in BUCKET_FIELDS},
        total_rappen=start_rappen,
    )
    return _run_allocation_monte_carlo(
        advisory_summary=summary,
        cashflow_projection_series_rappen=cashflows,
        goal_inflation_series_bps=[0] * len(cashflows),
        targets={k: (10000 if k == bucket else 0) for k in BUCKET_FIELDS},
        minimums={k: 0 for k in BUCKET_FIELDS},
        maximums={k: 10000 for k in BUCKET_FIELDS},
        cma=cma, goals=goals,
        advisory_wealth_rappen=start_rappen, total_wealth_rappen=start_rappen,
        policy=None, mandate_id="m-k01",
        simulation_prefs={"transactionCostBps": 0, "rebalanceMode": "calendar"},
        start_year=START_YEAR, target_total_rappen=start_rappen,
    )


def _by_id(result: dict, key: str) -> dict:
    return {row["goal_id"]: row for row in result[key]}


def test_late_inflow_does_not_fund_payments_that_were_due_earlier(monkeypatch):
    """500'000 Vermoegen, 100'000/Jahr 2026-2035, 1 Mio. Zufluss erst 2035.
    Alt: Vermoegen OHNE Entnahmen im letzten Zahlungsjahr (1.5 Mio.) >= Raten
    (1 Mio.) -> 100 %. Richtig: ab 2031 ist keine Rate zahlbar -> 0 %."""
    monkeypatch.setattr(pe, "_monte_carlo_simulations", lambda prefs: 20)
    goal = _goal("rente", "Wiederkehrende_Ausgabe", 100_000_00, frequency="jährlich",
                 start_date="2026-01-01", target_date="2035-12-31")
    cashflows = [0] * 9 + [1_000_000_00]
    result = _run(bucket="liquidity", start_rappen=500_000_00, cashflows=cashflows, goals=[goal], cma=_cma())
    for key in ("goal_summaries", "current_goal_summaries"):
        row = _by_id(result, key)["rente"]
        assert row["success_rate_pct"] == 0, (key, row)
        # C-H283-K01-01 (Codex): Deckung = bei Faelligkeit bezahlt / faellig.
        # 2026-2030 aus dem Vermoegen, 2035 aus dem Zufluss desselben Jahres,
        # 2031-2034 verpasst -> 6/10. Vorher 1.5 (Endwert + Raten / Raten).
        assert row["funded_ratio_p50"] == pytest.approx(0.6, abs=1e-3), (key, row)


def test_lower_ranked_goal_is_funded_after_the_higher_ranked_one(monkeypatch):
    """1 Mio., zwei Einmalziele 2028: 900'000 (Rang 1), 200'000 (Rang 2).
    Alt: beide erreicht (je <= 1 Mio.). Richtig: Rang 2 bekommt nur 100'000."""
    monkeypatch.setattr(pe, "_monte_carlo_simulations", lambda prefs: 20)
    first = _goal("haus", "Einmalige_Ausgabe", 900_000_00, rank=1, target_date="2028-06-30")
    second = _goal("boot", "Einmalige_Ausgabe", 200_000_00, rank=2, target_date="2028-06-30")
    result = _run(bucket="liquidity", start_rappen=1_000_000_00, cashflows=[0] * 5,
                  goals=[second, first], cma=_cma())
    rows = _by_id(result, "goal_summaries")
    assert rows["haus"]["success_rate_pct"] == 100
    assert rows["boot"]["success_rate_pct"] == 0
    assert rows["boot"]["funded_ratio_p50"] == pytest.approx(0.5, abs=1e-3)
    assert rows["boot"]["pessimistic_shortfall_rappen"] == pytest.approx(100_000_00, abs=100)
    # Rang 1 voll bezahlt: genau 100 %, kein Fehlbetrag (Auflage Abnahme 15.12.:
    # Deckungsgrad = bezahlt / faellig, vorher 1'000'000 / 900'000 = 1.1111).
    assert rows["haus"]["funded_ratio_p50"] == pytest.approx(1.0)
    assert rows["haus"]["pessimistic_shortfall_rappen"] == 0


def test_one_off_goal_behind_a_deficit_is_zero_funded_and_misses_at_most_its_amount(monkeypatch):
    """Auflage Abnahme 15.12. (Reproducer H6): 1 Mio., Cashflow -600'000 in
    2026-2028, Einmalziel 300'000 in 2028. Von Hand: Ende 2026 400'000, Ende
    2027 -200'000, 2028 nochmals -600'000 und das Ziel -> -1'100'000. Am
    Faelligkeitstag ist nichts da: bezahlt 0 von 300'000.
    Vorher: Deckungsgrad -2.6667, Fehlbetrag 1'100'000 bei einem Ziel von 300'000."""
    monkeypatch.setattr(pe, "_monte_carlo_simulations", lambda prefs: 20)
    goal = _goal("x", "Einmalige_Ausgabe", 300_000_00, target_date="2028-06-30")
    result = _run(bucket="liquidity", start_rappen=1_000_000_00,
                  cashflows=[-600_000_00] * 3 + [0] * 7, goals=[goal], cma=_cma())
    for key in ("goal_summaries", "current_goal_summaries"):
        row = _by_id(result, key)["x"]
        assert row["success_rate_pct"] == 0, (key, row)
        assert row["funded_ratio_p50"] == 0.0, (key, row)
        assert row["median_achievement_pct"] == 0, (key, row)
        assert row["pessimistic_shortfall_rappen"] == 300_000_00, (key, row)


def test_one_off_goal_partially_paid_counts_the_paid_part(monkeypatch):
    """500'000, Einmalziel 800'000 in 2027: bezahlt 500'000 von 800'000 =
    0.625, Fehlbetrag 300'000 (unveraendert gegenueber der bisherigen Rechnung)."""
    monkeypatch.setattr(pe, "_monte_carlo_simulations", lambda prefs: 20)
    goal = _goal("x", "Einmalige_Ausgabe", 800_000_00, target_date="2027-06-30")
    result = _run(bucket="liquidity", start_rappen=500_000_00, cashflows=[0] * 5, goals=[goal], cma=_cma())
    row = _by_id(result, "goal_summaries")["x"]
    assert row["funded_ratio_p50"] == pytest.approx(0.625)
    assert row["pessimistic_shortfall_rappen"] == 300_000_00


def test_equal_rank_one_off_goals_share_a_shortfall_like_streams(monkeypatch):
    """400'000, zwei gleichrangige Einmalziele je 300'000 in 2027: 400'000 von
    600'000 faellig sind da, je Ziel anteilig 200'000 von 300'000 = 0.6667,
    Fehlbetrag je 100'000. Vorher je 100'000 / 300'000 = 0.3333 (jedes Ziel
    rechnete, als waere es als letztes an der Reihe) -- zusammen nur 200'000
    von 400'000 vorhandenen Franken gedeckt."""
    monkeypatch.setattr(pe, "_monte_carlo_simulations", lambda prefs: 20)
    goals = [_goal(g, "Einmalige_Ausgabe", 300_000_00, target_date="2027-06-30") for g in ("a", "b")]
    result = _run(bucket="liquidity", start_rappen=400_000_00, cashflows=[0] * 5, goals=goals, cma=_cma())
    rows = _by_id(result, "goal_summaries")
    for gid in ("a", "b"):
        assert rows[gid]["success_rate_pct"] == 0
        assert rows[gid]["funded_ratio_p50"] == pytest.approx(2 / 3, abs=1e-4), rows[gid]
        assert rows[gid]["pessimistic_shortfall_rappen"] == 100_000_00, rows[gid]


def test_goal_without_others_keeps_the_previous_one_off_figures(monkeypatch):
    """Ein einzelnes Einmalziel: Scope-Pfad = Pfad minus Zielbetrag; die Quote
    bleibt wie bisher, die Deckung ist das Vermoegen im Zieljahr / Ziel,
    begrenzt auf 0..100 % (Auflage Abnahme 15.12.)."""
    monkeypatch.setattr(pe, "_monte_carlo_simulations", lambda prefs: 400)
    # H-358 N1: Fehlbetrag aus der Schwelle ohne Interpolation ueber die bei
    # Faelligkeit bezahlten Betraege -- mitgeschnitten und unabhaengig nachgerechnet.
    from services import portfolio_engine_mc_simulation as mcs

    seen: list[list[int]] = []
    real_threshold = mcs._shortfall_threshold_value

    def spy(values):
        seen.append(list(values))
        return real_threshold(values)

    monkeypatch.setattr(mcs, "_shortfall_threshold_value", spy)
    goal = _goal("auto", "Einmalige_Ausgabe", 600_000_00, target_date="2030-12-31")
    result = _run(bucket="equities", start_rappen=500_000_00, cashflows=[0] * 6, goals=[goal],
                  cma=_cma(500, 1500))
    row = _by_id(result, "goal_summaries")["auto"]
    assert 0 < row["success_rate_pct"] < 100
    # Erfolg <=> Vermoegen im Zieljahr >= Ziel: bei P50 >= Ziel mindestens die Haelfte.
    assert (row["success_rate_pct"] >= 50) == (row["projected_value_p50_rappen"] >= 600_000_00)
    assert row["funded_ratio_p50"] == pytest.approx(
        min(1.0, max(0.0, row["projected_value_p50_rappen"] / 600_000_00)), abs=2e-4)
    assert 0.0 <= row["funded_ratio_p50"] <= 1.0
    # Die Werte, deren interpoliertes P25 die Zeile als projected_value_p25 zeigt.
    values = [v for v in seen if mcs._percentile(v, 0.25) == row["projected_value_p25_rappen"]]
    assert values, "Schwelle nicht auf den Werten der Zeile gerechnet"
    n = len(values[-1])
    threshold = sorted(values[-1])[n // 4]  # groesster Wert, den >= 75 % erreichen
    assert sum(v >= threshold for v in values[-1]) * 4 >= 3 * n
    assert row["pessimistic_shortfall_rappen"] == max(0, 600_000_00 - max(0, threshold))


def _independent_success(*, start: float, payment: float, payments_from_column: int, columns: int,
                         mean: float, vol: float, paths: int, seed: int) -> float:
    """Unabhaengige Nachrechnung: lognormale Jahresrendite mit arithmetischem
    Mittel ``mean`` und Volatilitaet ``vol``; Zahlung am Jahresende."""
    sigma2 = math.log(1.0 + (vol / (1.0 + mean)) ** 2)
    mu, sigma = math.log(1.0 + mean) - sigma2 / 2.0, math.sqrt(sigma2)
    rng = random.Random(seed)
    ok = 0
    for _ in range(paths):
        wealth, alive = start, True
        for column in range(1, columns + 1):
            wealth *= math.exp(mu + sigma * rng.gauss(0.0, 1.0))
            if column >= payments_from_column:
                wealth -= payment
                if wealth < 0:
                    alive = False
                    break
        ok += alive
    return 100.0 * ok / paths


def test_k01_pension_stream_matches_an_independent_simulation(monkeypatch):
    """Der Fall aus K-01: 1 Mio. in Aktien (5 %/15 %), 80'000/Jahr 2027-2051.
    Vorher ~85 %; jetzt gleich der unabhaengigen Nachrechnung (+-4 Pp.)."""
    monkeypatch.setattr(pe, "_monte_carlo_simulations", lambda prefs: 2000)
    goal = _goal("pension", "Pensionsausgabe", 80_000_00, frequency="jährlich",
                 start_date="2027-01-01", target_date="2051-12-31")
    result = _run(bucket="equities", start_rappen=1_000_000_00, cashflows=[0] * 26, goals=[goal],
                  cma=_cma(500, 1500))
    expected = _independent_success(start=1_000_000.0, payment=80_000.0, payments_from_column=2, columns=26,
                                    mean=0.05, vol=0.15, paths=40_000, seed=11)
    for key in ("goal_summaries", "current_goal_summaries"):
        row = _by_id(result, key)["pension"]
        assert abs(row["success_rate_pct"] - expected) <= 4.0, (key, row["success_rate_pct"], expected)
    assert expected < 60  # Positivkontrolle: weit unter der frueheren Anzeige
