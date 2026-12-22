from types import SimpleNamespace

from services.portfolio_engine import (
    _monte_carlo_goal_summary,
    _recurring_outflow_total_rappen,
)


def _make_goal(**overrides):
    base = {
        "id": "goal-1",
        "label": "Pension",
        "goal_type": "Pensionsausgabe",
        "goal_scope": "Beratungsvermoegen",
        "rank": 1,
        "target_amount_rappen": 300_000,
        "target_wealth_rappen": 0,
        "target_return_bps": 0,
        "start_date": "2028-01-01",
        "target_date": "2048-12-31",
        "horizon_years": None,
        "is_ongoing": 0,
        "frequency": "monatlich",
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def _make_policy():
    return SimpleNamespace(allow_other_assets_for_goals=0)


def test_recurring_outflow_total_clips_dated_stream_to_simulation_horizon():
    """Der In-Horizon-Betrag eines datierten Stroms, occurrence-exakt.

    ADR-2c (2026-10-11): ``_goal_duration_years`` ist fuer wiederkehrende
    Ziele entfernt -- "Dauer in Jahren" ist unter Occurrence-Semantik keine
    brauchbare Groesse, weil ein Teiljahr ein Bucket ist, aber nicht ein
    Jahresbetrag. An ihre Stelle tritt der Betrag.

    Das Ziel laeuft 2028-01-01 bis 2048-12-31 (CHF 3'000/Monat) bei einem
    Horizont von 10 Kalenderjahren ab 2026. Faellig im Horizont sind die
    Jahre 2028..2035, also ACHT volle Jahre a 12 Raten = 96 Raten. Die
    abgeloeste Rechnung sagte 9 Jahre: sie setzte den ersten Outflow auf
    Bucket 1 (= 2026, zwei Jahre vor Rentenbeginn) und zaehlte von dort.
    """
    goal = _make_goal()

    total = _recurring_outflow_total_rappen(goal, start_year=2026, horizon_years=10)

    assert total == 96 * 300_000


def test_monte_carlo_goal_summary_marks_partial_recurring_evaluation():
    goal = _make_goal()
    summary = _monte_carlo_goal_summary(
        goal,
        path_values_by_year=[[40_000_000] for _ in range(11)],
        annualized_return_samples_bps=[450],
        inflation_series_bps=[0] * 11,
        advisory_wealth_rappen=40_000_000,
        total_wealth_rappen=40_000_000,
        start_year=2026,
        horizon_years=10,
        policy=_make_policy(),
    )

    assert summary["success_rate_pct"] == 100
    # ADR-2: 8 bewertete Jahre (2028..2035) statt 9, und der zu finanzierende
    # Betrag ist die Summe der Faelligkeiten statt Jahresbetrag x Jahreszahl.
    # 40'000'000 / (96 x 300'000) = 1.3889.
    assert summary["funded_ratio_p50"] == 1.3889
    assert summary["score"] == 100
    # Die Offenlegung weist einen Betrags-ANTEIL aus, keine Jahreszahl:
    # 8 von 21 Kalenderjahren des Stroms = 38 %.
    assert summary["evaluation_note"] == (
        "Bewertet werden 38 % des Zahlungsstroms "
        "(Simulationshorizont: 10 Jahre)."
    )


def test_monte_carlo_goal_summary_marks_recurring_goal_outside_horizon():
    goal = _make_goal(start_date="2040-01-01", target_date="2060-12-31")
    summary = _monte_carlo_goal_summary(
        goal,
        path_values_by_year=[[40_000_000] for _ in range(11)],
        annualized_return_samples_bps=[450],
        inflation_series_bps=[0] * 11,
        advisory_wealth_rappen=40_000_000,
        total_wealth_rappen=40_000_000,
        start_year=2026,
        horizon_years=10,
        policy=_make_policy(),
    )

    # H301-02 (Codex H-301): keine Faelligkeit im Pfad -> nicht bewertet,
    # nie 0 % als Ersatz (vorher success 0 / Score 0 mit Hinweis).
    assert summary["evaluation_status"] == "not_evaluated"
    assert summary["not_evaluated_reason"] == "due_after_path_end"
    assert summary["success_rate_pct"] is None
    assert summary["funded_ratio_p50"] is None
    assert summary["score"] is None
    assert summary["pessimistic_shortfall_rappen"] is None
    assert summary["evaluation_note"] == "Nicht bewertet: Fälligkeit liegt nach dem Ende der Simulation (2035)."


def test_monte_carlo_return_goal_funded_ratio_uses_median_return_not_wealth_multiple():
    goal = _make_goal(
        goal_type="Renditeziel",
        target_amount_rappen=None,
        target_wealth_rappen=None,
        target_return_bps=450,
        start_date=None,
        target_date=None,
        horizon_years=10,
        hardness="Opportunistisch",
    )

    summary = _monte_carlo_goal_summary(
        goal,
        path_values_by_year=[[40_000_000] for _ in range(11)],
        annualized_return_samples_bps=[300, 450, 600],
        inflation_series_bps=[0] * 11,
        advisory_wealth_rappen=40_000_000,
        total_wealth_rappen=40_000_000,
        start_year=2026,
        horizon_years=10,
        policy=_make_policy(),
    )

    assert summary["success_rate_pct"] == 67
    assert summary["funded_ratio_p50"] == 1.0
