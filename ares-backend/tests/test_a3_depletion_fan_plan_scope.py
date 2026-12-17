"""A-3 (H-283-Antwort §3, Releaseblocker): Faecher und Verzehrrisiko aus dem
Plan-Scope (Abfluesse aller Ausgabenziele), wie die Zielerreichung.

Vorher: Codex-Fall (500'000, 100'000/Jahr 2026-2035, Zufluss 1 Mio. 2035)
zeigte 0 % Zielerfolg, aber 0 % Verzehrrisiko und einen Median-Faecher, der
nie unter das Startvermoegen fiel -- der Faecher lief ohne Zielabfluesse.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from test_k01_funded_ratio_paid_on_time import _cma, _stream  # noqa: E402

import services.portfolio_engine as pe  # noqa: E402
from services.portfolio_engine import BUCKET_FIELDS, PortfolioSummary, _run_allocation_monte_carlo  # noqa: E402

@pytest.fixture(autouse=True)
def _valuation_date_start_of_2026():
    """Integration K-03 (#995): die Faelle hier rechnen mit festem Startjahr 2026
    und Raten ab 2026-01-01. Seit K-03 zaehlen im Stichtagsjahr nur Zahlungen ab
    dem Bewertungsstichtag; ohne gebundenen Stichtag fiele die Rate 2026 an jedem
    Tag nach dem 1.1.2026 weg (Wanduhr). Stichtag = Beginn der Projektion."""
    from datetime import date as _date

    from services.valuation_clock import bound_valuation_date

    with bound_valuation_date(_date(2026, 1, 1)):
        yield



@pytest.fixture(autouse=True)
def _valuation_date_first_of_january():
    """Auflage Abnahme 15.12.: die Szenarien rechnen ``start_year=2026`` als
    volles Jahr. Ohne gebundenen Stichtag kuerzt K-03/H285-01 (#995/#1069) das
    laufende Jahr nach der Wanduhr (z.B. 0.2778 statt 0.25)."""
    from datetime import date

    from services.valuation_clock import bound_valuation_date

    with bound_valuation_date(date(2026, 1, 1)):
        yield


def _run(goals, *, start: int, cashflows: list[int]) -> dict:
    summary = PortfolioSummary(
        amounts_rappen={key: (start if key == "liquidity" else 0) for key in BUCKET_FIELDS}, total_rappen=start,
    )
    original = pe._monte_carlo_simulations
    pe._monte_carlo_simulations = lambda prefs: 20
    try:
        return _run_allocation_monte_carlo(
            advisory_summary=summary, cashflow_projection_series_rappen=cashflows,
            goal_inflation_series_bps=[0] * len(cashflows),
            targets={key: (10_000 if key == "liquidity" else 0) for key in BUCKET_FIELDS},
            minimums={key: 0 for key in BUCKET_FIELDS}, maximums={key: 10_000 for key in BUCKET_FIELDS},
            cma=_cma(), goals=goals, advisory_wealth_rappen=start, total_wealth_rappen=start,
            policy=None, mandate_id="m-a3", simulation_prefs={"transactionCostBps": 0, "rebalanceMode": "calendar"},
            start_year=2026, target_total_rappen=start,
        )
    finally:
        pe._monte_carlo_simulations = original


def test_failed_goal_is_never_shown_with_zero_depletion_risk():
    result = _run([_stream("late", 10_000_000)], start=50_000_000, cashflows=[0] * 9 + [100_000_000])
    row = next(r for r in result["goal_summaries"] if r["goal_id"] == "late")
    assert row["success_rate_pct"] == 0
    for side in ("target", "current"):
        assert result[f"{side}_depletion_probability_pct"] == 100, side  # vorher 0
        assert result[f"{side}_depletion_median_year"] == 2031, side  # Spalte 5 (Ende 2030, Beschriftung start_year + 5) leer
    p50 = result["target_p50_series_rappen"]
    assert p50[5] == 0 and p50[6] < 0  # Faecher zeigt den Verzehr (vorher konstant 500'000)
    assert p50[-1] == 50_000_000  # 2035: Zufluss 1 Mio. - Rate - Defizit 400'000


def test_affordable_goal_shows_planned_drawdown_without_depletion():
    result = _run([_stream("rich", 10_000_000)], start=200_000_000, cashflows=[0] * 10)
    assert result["target_depletion_probability_pct"] == 0
    assert result["target_p50_series_rappen"][-1] == 100_000_000  # 2 Mio. - 10 Raten


def test_without_expense_goals_the_fan_is_unchanged():
    result = _run([], start=50_000_000, cashflows=[0] * 9 + [100_000_000])
    assert result["target_p50_series_rappen"][-1] == 150_000_000
    assert result["target_depletion_probability_pct"] == 0


def test_downside_probability_reads_the_same_plan_scope_as_the_fan():
    """Auflage Abnahme 15.12. (Reproducer H1): 1 Mio., drei Raten 400'000 in
    2027-2029, Rendite 0. Von Hand: 1'000 -> 1'000 -> 600 -> 200 -> -200
    (Tausend). Jeder Verlauf endet unter dem Startwert: Verlustrisiko 100 %.
    Vorher 0 % (Pfad ohne Zielabfluesse, endet bei 1 Mio.)."""
    result = _run([_stream("rente", 40_000_000, start="2027-01-01", end="2029-12-31")],
                  start=100_000_000, cashflows=[0] * 10)
    assert result["target_p50_series_rappen"][-1] == -20_000_000
    assert result["target_depletion_probability_pct"] == 100
    assert result["target_downside_probability_pct"] == 100


def test_downside_probability_counts_a_planned_drawdown_as_below_start():
    """2 Mio., zehn Raten 100'000: der Faecher endet bei 1 Mio. -- unter dem
    Startwert (Verlustrisiko 100 %), aber ohne Verzehr (0 %). Beide Kennzahlen
    lesen denselben Pfad und sagen Verschiedenes."""
    result = _run([_stream("rich", 10_000_000)], start=200_000_000, cashflows=[0] * 10)
    assert result["target_downside_probability_pct"] == 100
    assert result["target_depletion_probability_pct"] == 0


def test_downside_probability_without_expense_goals_is_unchanged():
    result = _run([], start=50_000_000, cashflows=[0] * 10)
    assert result["target_downside_probability_pct"] == 0
