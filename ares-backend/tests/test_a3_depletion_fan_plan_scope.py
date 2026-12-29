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


# ---------------------------------------------------------------------------
# Auflage Codex H-284 / H-287: Kalenderkonvention des Verzehrjahrs, explizit.
# ---------------------------------------------------------------------------


def test_depletion_year_is_the_first_calendar_year_that_starts_depleted():
    """Codex H-287, Methodik Fall 1 (ohne Reservekonto): 800'000, drei Raten
    400'000 in 2026-2028, Rendite 0. Von Hand: 800 -> 400 -> 0 -> -400
    (Tausend, Stand je Jahresende). Ende 2027 ist das Vermoegen genau
    aufgebraucht (zwei Raten bezahlt): ausgewiesen wird 2028 = das erste Jahr,
    das ohne Vermoegen BEGINNT. Die Rate 2028 ist ungedeckt (Deckung 2/3)."""
    from services.portfolio_engine_mc_simulation import DEPLETION_YEAR_CONVENTION

    assert DEPLETION_YEAR_CONVENTION == "first_calendar_year_starting_depleted"
    result = _run([_stream("rente", 40_000_000, end="2028-12-31")], start=80_000_000, cashflows=[0] * 3)
    assert result["target_p50_series_rappen"] == [80_000_000, 40_000_000, 0, -40_000_000]
    assert result["target_depletion_probability_pct"] == 100
    assert result["target_depletion_median_year"] == 2028  # Spalte 2 = Stand Ende 2027
    assert result["target_downside_probability_pct"] == 100  # Fall 1: vorher 0 %
    row = next(r for r in result["goal_summaries"] if r["goal_id"] == "rente")
    assert row["funded_ratio_p50"] == pytest.approx(2 / 3, abs=0.0001)


def test_depletion_year_when_the_payment_of_the_previous_year_is_only_partly_covered():
    """1 Mio., drei Raten 400'000 in 2026-2028: 1'000 -> 600 -> 200 -> -200.
    Erste Spalte <= 0 ist Spalte 3 (Stand Ende 2028): ausgewiesen 2029. Die
    Rate 2028 ist nur zur Haelfte bezahlt -- 2029 ist NICHT das Jahr des
    letzten bezahlten Abflusses, sondern das erste Jahr ohne Vermoegen."""
    result = _run([_stream("rente", 40_000_000, end="2028-12-31")], start=100_000_000, cashflows=[0] * 3)
    assert result["target_p50_series_rappen"] == [100_000_000, 60_000_000, 20_000_000, -20_000_000]
    assert result["target_depletion_median_year"] == 2029
    row = next(r for r in result["goal_summaries"] if r["goal_id"] == "rente")
    assert row["funded_ratio_p50"] == pytest.approx(10 / 12, abs=0.0001)
    assert row["pessimistic_shortfall_rappen"] == 20_000_000


def test_surface_states_the_calendar_convention_of_the_depletion_year():
    """Die Oberflaeche nennt die Konvention: Zelle "(bis Ende JJJJ)" im Jahr der
    Faecher-Achse (H-325 N3: Anfang JJJJ = bis Ende JJJJ-1, ausser am Stichtag)
    und die Erklaerung an der Zeile «Verzehr-Risiko»."""
    from tests.monolith_source import read_monolith_bundle

    bundle = read_monolith_bundle()
    assert "' (bis Ende '+(year-(year>mc.start_year))+')'" in bundle
    assert "' (ab '+year+')'" not in bundle and "ab Anfang" not in bundle
    assert ("«bis Ende JJJJ»: im Median dieser Pfade ist es bis Ende JJJJ aufgebraucht; "
            "der letzte Abfluss fällt in dieses Jahr") in bundle
