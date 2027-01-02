"""zielwk: ein Zahlungsstrom wird in jedem Kanal an DERSELBEN Stelle gemessen.

Befund (zb31, Nachweis zielwk): die deterministische Zielanalyse
(``_build_goal_analysis``) mass einen wiederkehrenden Strom am Pfad VOR seiner
ersten Faelligkeit (Spalte ``_goal_projection_years`` = Jahrestag bis Beginn)
gegen EINEN Jahresbetrag; Faecher (``_goal_scope_success``) und Solver
(``goal_attribution.goal_shortfall_per_path``) messen den ganzen Strom bis zur
letzten Faelligkeit. Kleinpersona (0 % Rendite, 0 % Vola, ohne Steuer):
1 Mio., Strom 150'000 p. a. ueber 8 Jahre -- deterministisch Score 100
(«erreicht»), Faecher Score 42 (5/6 gedeckt, Erfolg 0 %).

Definition (eine fuer alle Kanaele): erfuellt, wenn JEDE Zahlung bis zur
letzten im Pfad gedeckt ist; Deckung = bei Faelligkeit bezahlte Summe / Summe
aller Zahlungen; Fehlbetrag = Summe der ungedeckten Zahlungen; Messspalte =
letzte Faelligkeit. Zielwert eines Stroms = Jahresbetrag (auch im Bericht).

Orakel mit Fraction, unabhaengig von der Produktfunktion.
"""
from __future__ import annotations

import sys
from datetime import date
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import pytest

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from test_a8_deterministic_projection_parity import PREFS, _cma  # noqa: E402

import services.portfolio_engine as pe  # noqa: E402
from services.portfolio_engine import BUCKET_FIELDS, PortfolioSummary, _run_allocation_monte_carlo  # noqa: E402
from services.portfolio_engine_mc_simulation import _year_index_for_goal, build_deterministic_projection  # noqa: E402
from services.portfolio_engine_payload import (  # noqa: E402
    _annualize_goal_amount,
    _build_goal_analysis,
    _merge_goal_analysis_with_monte_carlo,
)
from services.valuation_clock import bound_valuation_date  # noqa: E402

START = 1_000_000_00
HORIZON = 10
ANNUAL = 150_000_00
# Eingefrorene Stichtage: Jahreswechsel und Jahresende (Lehre H-351/H-355).
STICHTAGE = (date(2026, 10, 18), date(2026, 12, 31), date(2027, 1, 2), date(2027, 12, 31))


def _stream(year0: int, *, amount=ANNUAL, frequency="jährlich", value_mode="nominal", rank=1, goal_id="rente"):
    """Strom vom 1.1. (year0+2) bis 31.12. (year0+9): Spalten 3..10 der Achse."""
    return SimpleNamespace(
        id=goal_id, label=goal_id, goal_type="Wiederkehrende_Ausgabe", goal_family="Cashflow",
        goal_scope="Beratungsvermögen", rank=rank, weight_bps=5000, hardness="Primär", value_mode=value_mode,
        probability_pct=None, target_amount_rappen=amount, target_wealth_rappen=0, target_return_bps=0,
        frequency=frequency, start_date=f"{year0 + 2}-01-01", target_date=f"{year0 + 9}-12-31",
        horizon_years=None, is_ongoing=1, pension_pillar=None,
    )


def _run(goals, year0: int, *, start=START, inflation_bps=0):
    summary = PortfolioSummary(
        amounts_rappen={key: (start if key == "liquidity" else 0) for key in BUCKET_FIELDS}, total_rappen=start,
    )
    inflation = [inflation_bps] * HORIZON
    kwargs = dict(
        advisory_summary=summary, cashflow_projection_series_rappen=[0] * HORIZON,
        targets={key: (10_000 if key == "liquidity" else 0) for key in BUCKET_FIELDS},
        minimums={key: 0 for key in BUCKET_FIELDS}, maximums={key: 10_000 for key in BUCKET_FIELDS},
        cma=_cma(), simulation_prefs=PREFS, start_year=year0, target_total_rappen=start,
        goals=list(goals), goal_inflation_series_bps=inflation,
    )
    _simulation, scopes = build_deterministic_projection(**kwargs)
    original = pe._monte_carlo_simulations
    pe._monte_carlo_simulations = lambda prefs: 20
    try:
        monte_carlo = _run_allocation_monte_carlo(
            **kwargs, advisory_wealth_rappen=start, total_wealth_rappen=start, policy=None, mandate_id="m-zielwk",
        )
    finally:
        pe._monte_carlo_simulations = original
    rows = _build_goal_analysis(
        goals=list(goals), advisory_wealth_rappen=start, total_wealth_rappen=start,
        cashflow_projection_series_rappen=[0] * HORIZON, inflation_series_bps=inflation,
        expected_return_bps=0, reserve_needed_rappen=0, policy=None, scope_projection=scopes,
    )
    summaries = {item["goal_id"]: item for item in monte_carlo["goal_summaries"]}
    return {row["goal_id"]: row for row in rows}, summaries, scopes, monte_carlo


def _oracle(start: int, payments: list[int]):
    """Von Hand: Pfad 0 % Rendite, Zahlungen nacheinander; bezahlt ist je Rate
    der noch vorhandene Teil (ein Defizit wird nie rueckwirkend bezahlt)."""
    wealth, paid = Fraction(start), Fraction(0)
    for due in payments:
        part = max(Fraction(0), min(Fraction(due), wealth))
        paid += part
        wealth -= due
    total = Fraction(sum(payments))
    return {"paid": paid, "total": total, "ratio": paid / total, "all_covered": paid == total,
            "shortfall": total - paid}


def _score(success_pct: int, ratio: Fraction) -> int:
    """B5: Score = alpha * Erfolg + (1 - alpha) * Deckung (eigene Rechnung mit Fraction)."""
    from services.portfolio_engine_payload import _GOAL_SCORE_ALPHA

    alpha = Fraction(str(_GOAL_SCORE_ALPHA["primaer"]))
    funded_pct = min(100, round(round(ratio, 4) * 100))
    raw = alpha * success_pct + (1 - alpha) * funded_pct
    return round(raw)  # wie _compute_goal_score: round() (Gleichstand zur geraden Zahl)


@pytest.mark.parametrize("stichtag", STICHTAGE, ids=str)
def test_stream_is_measured_over_every_payment_like_the_fan(stichtag):
    """G1: 1 Mio. fuer 8 x 150'000. Hand: 6 Raten voll, die 7. zu 100'000, die
    8. gar nicht; bezahlt 1'000'000 von 1'200'000 = 5/6, Erfolg 0 %."""
    with bound_valuation_date(stichtag):
        goal = _stream(stichtag.year)
        rows, summaries, scopes, _mc = _run([goal], stichtag.year)
    hand = _oracle(START, [ANNUAL] * 8)
    assert hand["ratio"] == Fraction(5, 6) and hand["shortfall"] == 200_000_00
    row, fan = rows["rente"], summaries["rente"]
    # Faecher und Solver-Definition: dieselben Zahlen
    assert fan["success_rate_pct"] == 0
    assert fan["pessimistic_shortfall_rappen"] == hand["shortfall"]
    assert fan["shortfall_reference_rappen"] == hand["total"]
    # Messspalte = letzte Faelligkeit (Ende year0+9 = Spalte 10)
    column = _year_index_for_goal(goal, stichtag.year, HORIZON)
    assert column == 10 == fan["years"]
    # deterministische Zielanalyse jetzt gleich (vorher Score 100: Pfad vor der
    # ersten Zahlung gegen einen Jahresbetrag)
    assert row["achievement_score"] == fan["score"] == _score(0, hand["ratio"])
    assert row["achievement_score"] < 100
    assert row["projected_value_rappen"] == scopes.value(goal, column) == fan["projected_value_p50_rappen"] == START
    # Zielwert bleibt der Jahresbetrag (Textvertrag), Bezug = Summe
    assert row["target_amount_rappen"] == ANNUAL


@pytest.mark.parametrize("stichtag", (date(2027, 1, 2), date(2027, 12, 31)), ids=str)
@pytest.mark.parametrize("delta, covered", ((0, True), (-1, False), (1, True)), ids=("genau", "minus1Rp", "plus1Rp"))
def test_stream_boundary_one_rappen(stichtag, delta, covered):
    """Grenze exakt: Vermoegen = Summe aller Zahlungen -> erfuellt; 1 Rappen
    weniger -> nicht erfuellt, bezahlt Summe - 1 Rp. (Lehre H-343)."""
    start = 8 * ANNUAL + delta
    with bound_valuation_date(stichtag):
        rows, summaries, _scopes, _mc = _run([_stream(stichtag.year)], stichtag.year, start=start)
    hand = _oracle(start, [ANNUAL] * 8)
    assert hand["all_covered"] is covered
    fan = summaries["rente"]
    assert fan["success_rate_pct"] == (100 if covered else 0)
    assert fan["pessimistic_shortfall_rappen"] == hand["shortfall"]
    assert rows["rente"]["achievement_score"] == fan["score"] == _score(100 if covered else 0, hand["ratio"])


@pytest.mark.parametrize("stichtag", (date(2027, 1, 2), date(2027, 12, 31)), ids=str)
def test_monthly_real_stream_matches_the_fan_with_inflation(stichtag):
    """Monatlich, real, 2 % Teuerung: Bezug = Summe der Raten in Nominalwerten,
    dieselbe Deckung wie im Faecher. zielwk2 (CIO 01.01.2027 Punkt 6): jede
    Rate mit ihrer exakten Laufzeit ab Stichtag (ACT/365.25, Fraction-Orakel),
    Jahressumme einmal gerundet (vorher Spalte c: Faktor 1.02^(c-1))."""
    from test_zielwk2_inflation_time import _oracle_factor

    monthly = 12_500_00
    with bound_valuation_date(stichtag):
        goal = _stream(stichtag.year, amount=monthly, frequency="monatlich", value_mode="real")
        rows, summaries, _scopes, _mc = _run([goal], stichtag.year, inflation_bps=200)
    fan = summaries["rente"]
    yearly = [round(sum(monthly * _oracle_factor([200], stichtag, date(stichtag.year + c - 1, m, 1))
                        for m in range(1, 13))) for c in range(3, 11)]
    assert abs(fan["shortfall_reference_rappen"] - sum(yearly)) <= 8  # eine Rundung je Jahr (Rappen)
    hand = _oracle(START, [fan_due for fan_due in yearly])
    assert fan["success_rate_pct"] == 0
    assert rows["rente"]["achievement_score"] == fan["score"]
    assert abs(fan["funded_ratio_p50"] - float(hand["ratio"])) < 1e-4
    # Zielwert: Jahresbetrag in Nominalwerten der ersten Faelligkeit (1.1. year0+2)
    assert rows["rente"]["target_amount_rappen"] == round(
        12 * monthly * _oracle_factor([200], stichtag, date(stichtag.year + 2, 1, 1)))


def test_lower_ranked_stream_sees_higher_ranked_outflow():
    """Zwei Stroeme: Rang 1 ist geschuetzt; Rang 2 (100'000 p. a.) bekommt nur,
    was nach der vollen Reservierung fuer Rang 1 bleibt (S-02, CIO 31.12.).
    Deterministisch = Faecher je Ziel."""
    with bound_valuation_date(date(2027, 1, 2)):
        first = _stream(2027, amount=80_000_00, goal_id="erst", rank=1)
        second = _stream(2027, amount=100_000_00, goal_id="zweit", rank=2)
        rows, summaries, _scopes, _mc = _run([first, second], 2027)
    for goal_id in ("erst", "zweit"):
        assert rows[goal_id]["achievement_score"] == summaries[goal_id]["score"]
    assert summaries["erst"]["success_rate_pct"] == 100
    assert summaries["zweit"]["success_rate_pct"] == 0
    # Hand (0 % Rendite): Rang 1 reserviert 8 x 80'000 = 640'000, frei bleiben
    # 360'000; Rang 2 zahlt damit seine Raten in der Reihenfolge der
    # Faelligkeit. Vorher (S-02 alt): 520'000 «gedeckt», zusammen 1.16 Mio.
    free = Fraction(START) - 8 * 80_000_00
    paid = Fraction(0)
    for _column in range(3, 11):
        part = min(Fraction(100_000_00), free)
        paid, free = paid + part, free - part
    assert paid == 360_000_00
    assert paid + 8 * 80_000_00 <= START  # Invariante: nie mehr als vorhanden
    assert summaries["zweit"]["pessimistic_shortfall_rappen"] == 800_000_00 - paid == 440_000_00
    assert rows["zweit"]["achievement_score"] == _score(0, paid / 800_000_00)
    # Wert an der LETZTEN Faelligkeit (Spalte 10): nach den Abfluessen von Rang 1
    # (und dem eigenen Strom zurueckgerechnet, A-8): 1 Mio. - 640'000
    assert rows["zweit"]["projected_value_rappen"] == START - 8 * 80_000_00
    # Offen-P2-2: «Medianvermoegen» des Faechers = dieselbe Groesse wie A-8
    assert summaries["zweit"]["projected_value_p50_rappen"] == START - 8 * 80_000_00


def test_merge_keeps_a_median_of_zero():
    """Ein Median von 0 ist ein Messwert -- nie der deterministische Wert eines
    anderen Zeitpunkts (vorher ``or``-Rueckfall)."""
    row = {"goal_id": "g", "label": "g", "projected_value_rappen": 777, "goal_type": "Wiederkehrende_Ausgabe"}
    summary = {"goal_id": "g", "score": 10, "success_rate_pct": 0, "funded_ratio_p50": 0.0,
               "median_achievement_pct": 0, "pessimistic_shortfall_rappen": 5, "projected_value_p10_rappen": 0,
               "projected_value_p50_rappen": 0, "projected_value_p90_rappen": 0, "evaluation_status": "evaluated"}
    merged = _merge_goal_analysis_with_monte_carlo([row], {"goal_summaries": [summary]})
    assert merged[0]["projected_value_rappen"] == 0
    without = _merge_goal_analysis_with_monte_carlo([row], {"goal_summaries": [{**summary, "projected_value_p50_rappen": None}]})
    assert without[0]["projected_value_rappen"] == 777


@pytest.mark.parametrize("frequency, factor", (("monatlich", 12), ("quartalsweise", 4), ("halbjährlich", 2),
                                               ("jährlich", 1), ("monthly", 12)))
def test_report_target_value_of_a_stream_is_the_annual_amount(frequency, factor):
    """Bericht/Reporting: Zielwert eines Stroms = Jahresbetrag wie App und
    Textvertrag (vorher Betrag je Zahlung, monatlich CHF 6'000 statt 72'000)."""
    from services.advisory_report import _goal_target_value_rappen

    goal = _stream(2027, amount=6_000_00, frequency=frequency)
    assert _goal_target_value_rappen(goal) == 6_000_00 * factor == _annualize_goal_amount(goal)
    goal.goal_type = "Pensionsausgabe"
    assert _goal_target_value_rappen(goal) == 6_000_00 * factor
    once = SimpleNamespace(goal_type="Einmalige_Ausgabe", target_amount_rappen=600_000_00, frequency="monatlich",
                           target_wealth_rappen=0)
    assert _goal_target_value_rappen(once) == 600_000_00
    wealth = SimpleNamespace(goal_type="Vermögensziel", target_amount_rappen=None, frequency=None,
                             target_wealth_rappen=8_500_000_00)
    assert _goal_target_value_rappen(wealth) == 8_500_000_00


def test_report_goal_rows_show_the_annual_amount_of_a_monthly_stream(tmp_path):
    """Verdrahtung im Bericht-Aggregat (echte DB-Zeilen, Musterfall mit
    gespeicherter Optimierer-Evidenz): die Pension monatlich 15'000 erfasst ->
    Zielwert 180'000 (vorher 15'000 neben «Fehlbetrag (Summe)»)."""
    from test_w4_4_longevity_planning_quantile import _foundation

    from models.wealth import Goal
    from services.advisory_report import _build_goal_based_investing

    with bound_valuation_date(date(2027, 1, 2)):
        engine, s, _adv, mandate = _foundation(tmp_path)
        try:
            pension = s.query(Goal).filter(Goal.mandate_id == mandate.id, Goal.goal_type == "Pensionsausgabe").one()
            pension.frequency, pension.target_amount_rappen = "monatlich", 15_000_00
            s.commit()
            goals = {g["label"]: g for g in _build_goal_based_investing(s, mandate)["goals"]}
        finally:
            s.close()
            engine.dispose()
    assert goals["Einkommensbrücke Pension"]["target_amount_rappen"] == 180_000_00
    assert goals["Eigenmittel Ferienhaus 2028"]["target_amount_rappen"] == 600_000_00
    assert goals["Familienvermögen 2035"]["target_amount_rappen"] == 8_500_000_00
