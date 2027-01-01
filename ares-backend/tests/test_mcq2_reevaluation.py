"""mcq2 (CIO-Entscheid 01.01.2027, A1212): eine Simulation je Kundengroesse.

* A1: Zieltabelle, Ampel, Fehlbetrag und Plan-Solvenz sind die Nachbewertung
  der gewaehlten Strategie mit dem praezisen Kern (20'000 Pfade, CRN) --
  dieselben Zaehler wie der Faecher, in App-Payload, Bericht und
  Anlagestrategie gleich. Genauigkeitssatz je Quelle; Hinweis bei knappem
  Entscheid.
* A2/A8: «Neu berechnet (Rechenstand vX)» aus customer_terms; kein Digest
  und keine Kernkennung im Kundentext.
* A3: VaR, Vol., CVaR, Drawdown mit Stufe >= 2 SE, in allen Kanaelen gleich.
* A4/A5: Aufbrauchjahr aus der ungerundeten Reihe, Wilson-Bereich; ab drei
  Jahren «zwischen JJJJ und JJJJ».
* P25: Rundungsstufe >= 2 SE aus der Ordnungsstatistik; 0 bleibt 0, positiv
  nie 0.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from datetime import date
from pathlib import Path

import pytest

from core import mc_precision
from core.customer_terms import mc_fan_precision_text, mc_goal_precision_text, mc_recalculated_text
from services.goal_success_status import reevaluate_achievability, reevaluated_metric
from services.optimizer.certification import wilson_lower_bound

VALUATION = date(2027, 1, 2)
JS = Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend" / "presentation-rounding.js"


# --------------------------------------------------------------- Einheiten

def _row(goal_id="g1", status="erreichbar", probability=0.76, tau=0.5, **extra):
    return {"goal_id": goal_id, "label": "Einkommensbrücke", "evaluation_scope": "priority_funded",
            "probability": probability, "tau": tau, "status": status, "lower_confidence_bound": 0.74,
            "effective_sample_size": 2000.0, "shortfall_p25_rappen": 5_000_000, **extra}


def _mc(success_paths=16_000, n=20_000, shortfall=1_234_567, step=100_000, plan=None):
    return {"goal_summaries": [{"goal_id": "g1", "evaluation_status": "evaluated", "success_paths": success_paths,
                                "sample_paths": n, "pessimistic_shortfall_rappen": shortfall,
                                "shortfall_reference_rappen": 90_000_000,
                                "shortfall_p25_display_step_rappen": step}],
            "target_plan_solvency": plan}


def test_reevaluated_metric_is_the_simulation_count():
    metric = reevaluated_metric(15_957, 20_000, 0.5)
    assert metric["probability"] == 15_957 / 20_000
    assert metric["lower_confidence_bound"] == wilson_lower_bound(15_957 / 20_000, 20_000)
    assert metric["effective_sample_size"] == 20_000.0


def test_overlay_shows_the_reevaluation_and_keeps_the_optimizer_for_audit():
    (row,) = reevaluate_achievability([_row()], _mc())
    assert row["probability"] == 0.8 and row["probability_source"] == "reevaluation"
    assert row["probability_n_paths"] == 20_000 and row["success_paths"] == 16_000
    assert row["optimizer_probability"] == 0.76 and row["optimizer_status"] == "erreichbar"
    assert row["shortfall_p25_rappen"] == 1_234_567 and row["optimizer_shortfall_p25_rappen"] == 5_000_000
    assert row["shortfall_p25_display_step_rappen"] == 100_000
    assert row["status"] == "erreichbar" and row["status_reevaluation_note"] is None
    # Idempotent: zweimal angewandt = einmal.
    assert reevaluate_achievability([row], _mc(success_paths=1)) == [row]


def test_close_decision_shows_the_reevaluation_with_a_note():
    """A1 Pkt. 3: andere Ampel als die Optimierung -> Hinweis, angezeigt wird
    die Nachbewertung."""
    (row,) = reevaluate_achievability([_row(status="knapp", tau=0.8)], _mc(success_paths=17_000))
    assert row["status"] != "knapp"
    note = row["status_reevaluation_note"]
    assert note and "knapp" in note and row["status_label"] in note and "20'000" in note
    assert "Nachbewertung" in note


def test_uncertified_and_outside_horizon_rows_are_not_reevaluated():
    rows = [_row(status="nicht_bewertbar"), _row(outside_simulation_horizon=True), _row(tau=None)]
    assert reevaluate_achievability(rows, _mc()) == rows
    # mcq3 (B1): ohne Simulation fail-closed -- vorher kam die Optimizer-Zeile unveraendert zurueck.
    blocked = reevaluate_achievability([_row()], None)[0]
    assert (blocked["probability"], blocked["status"], blocked["shortfall_p25_rappen"]) == (None, "nicht_bewertbar", None)


def test_plan_row_needs_the_same_goal_set():
    plan_row = {"evaluation_scope": "joint_plan", "goal_ids": ["g1", "g2"], "probability": 0.0645,
                "tau": 0.5, "status": "nicht_erreichbar"}
    same = reevaluate_achievability([plan_row], _mc(plan={"success_paths": 1580, "sample_paths": 20_000,
                                                          "goal_ids": ["g2", "g1"]}))[0]
    assert same["probability"] == 0.079 and same["optimizer_probability"] == 0.0645
    other = reevaluate_achievability([plan_row], _mc(plan={"success_paths": 1580, "sample_paths": 20_000,
                                                           "goal_ids": ["g1"]}))[0]
    assert other["probability"] is None and other["status"] == "nicht_bewertbar"


def test_precision_sentence_names_its_source_and_paths():
    assert "Nachbewertung" in mc_goal_precision_text("reevaluation", 20_000, "0.7")
    assert "20'000" in mc_goal_precision_text("reevaluation", 20_000, "0.7")
    assert "2'000" in mc_goal_precision_text("optimizer", 2_000, "2.2")
    assert "Optimierung" in mc_goal_precision_text("optimizer", 2_000, "2.2")


def test_customer_texts_carry_no_internal_identifier():
    """A8: kein Digest, keine Kernkennung; Rechenstand als kurze Version."""
    texts = [mc_fan_precision_text(20_000, "0.7"), mc_recalculated_text("allocation-mc-vector-kernel-v1"),
             mc_recalculated_text("something-unknown")]
    for text in texts:
        assert "sha256" not in text and "allocation-mc" not in text and "kernel" not in text.lower()
    assert "Rechenstand v1" in texts[1] and "Rechenstand aktuell" in texts[2]


def test_shortfall_rounding_keeps_zero_and_never_rounds_positive_to_zero():
    assert mc_precision.round_amount_to_step(0, 500_000) == 0
    assert mc_precision.round_amount_to_step(1, 500_000) == 500_000
    assert mc_precision.round_amount_to_step(249_999, 500_000) == 500_000
    assert mc_precision.round_amount_to_step(293_138_413, 500_000) == 293_000_000
    assert mc_precision.round_amount_to_step(None, 500_000) is None


def test_shortfall_step_comes_from_the_order_statistic():
    import numpy as np

    rng = np.random.default_rng(20270102)
    values = sorted(rng.normal(1_000_000_000, 200_000_000, 2_000).tolist())
    se = mc_precision.quantile_standard_error(values, 0.25)
    # Normaltheorie: sqrt(q(1-q)/n)/phi(z_q) * sigma ~ 0.0244 * sigma fuer n=2000
    assert 0.5 * 0.0244 * 200_000_000 < se < 2.0 * 0.0244 * 200_000_000
    step = mc_precision.display_step_rappen(se)
    assert step >= 2 * se


def test_optimizer_rows_stay_unchanged_evidence():
    """Sentinel-Befund (eab6a479): die Optimierer-Zeilen (Shadow-Payload) bleiben
    bit-gleich; die P25-Stufe kommt aus der Nachbewertung (MC-Zusammenfassung)."""
    from services.optimizer import goal_attribution

    assert not hasattr(goal_attribution, "weighted_quantile_standard_error")
    import inspect

    assert "shortfall_p25_display_step_rappen" not in inspect.getsource(goal_attribution._goal_shortfall_fields)


def test_kpi_step_is_at_least_two_standard_errors():
    for se in (0.0, 0.4, 3.0, 7.1, 18.0, 44.0):
        step = mc_precision.scalar_display_step_bps(se)
        assert step >= 2 * se and step in (1, 2, 5, 10, 20, 50, 100, 200, 500)
    mc = {"target_var_95_1y_bps": 1187, "display_precision": {"kpi_steps_bps": {"target_var_95_1y_bps": 50}}}
    assert mc_precision.display_kpi_bps(mc, "target_var_95_1y_bps") == 1200
    # Altlauf ohne Stufe: ungerundet (nie eine erfundene Genauigkeit).
    assert mc_precision.display_kpi_bps({"target_var_95_1y_bps": 1187}, "target_var_95_1y_bps") == 1187


def test_depletion_range_with_250_paths_reads_between():
    """A5: N = 250, Pfade unter null je Spalte 100/118/130/140/155 -> das
    Median-Aufbrauchjahr ist ueber vier Spalten nicht unterscheidbar."""
    counts = [0, 100, 118, 130, 140, 155, 250]
    series = {"p50": [5, 4, 3, -1, -2, -3, -4]}
    entry = mc_precision.depletion_columns(series, counts, 250)["p50"]
    assert entry["column"] == 3 and (entry["first"], entry["last"]) == (2, 5)
    from core.depletion_display import depletion_note, depletion_span_text

    labels = [str(2027 + i) for i in range(len(counts))]
    precision = {"target_depletion_columns": {"p50": entry}}
    note = depletion_note(labels, [5, 4, 3, -1, -2, -3, -4], precision=precision)
    # Achse: Spalte c >= 1 = Stand Ende label[c] - 1 (H-325 N3).
    assert "zwischen 2028 und 2031" in note, note
    assert depletion_span_text(("2050", "2051")) == "um 2050/2051"
    assert depletion_span_text(("2050", "2050")) is None


def test_depletion_column_comes_from_the_unrounded_series():
    """A4: die Spalte folgt der ungerundeten Reihe (-1 Rappen ist aufgebraucht),
    nie der auf die Anzeige gerundeten (die -1 auf 0 rundet)."""
    entry = mc_precision.depletion_columns({"p50": [10_000_000, 400, -1, -5_000_000]}, [0, 0, 20_000, 20_000],
                                           20_000)["p50"]
    assert entry["column"] == 2


@pytest.mark.skipif(shutil.which("node") is None, reason="node fehlt")
def test_app_rounds_kpis_and_names_the_range_like_python():
    """A3/A5 in der App: mcDisplayView rundet die Kennzahlen mit derselben Stufe,
    das Aufbrauchjahr nennt denselben Bereich."""
    entry = {"column": 3, "alt": 2, "first": 2, "last": 5}
    mc = {"year_labels": [2027 + i for i in range(7)], "target_p50_series_rappen": [5, 4, 3, -1, -2, -3, -4],
          "target_var_95_1y_bps": 1187, "target_volatility_1y_bps": 1163, "current_cvar_95_1y_bps": 1775,
          "display_precision": {"target_fan_steps_rappen": {"p50": [0] * 7},
                                "target_depletion_columns": {"p50": entry},
                                "kpi_steps_bps": {"target_var_95_1y_bps": 50, "target_volatility_1y_bps": 20,
                                                  "current_cvar_95_1y_bps": 50}}}
    script = """
const R = require(process.argv[1]);
const mc = JSON.parse(process.argv[2]);
const v = R.mcDisplayView(mc);
const year = R.mcDepletionYear(mc.year_labels, v.target_p50_series_rappen);
console.log(JSON.stringify({var: v.target_var_95_1y_bps, vol: v.target_volatility_1y_bps,
  cvar: v.current_cvar_95_1y_bps, year, when: R.mcDepletionWhen(year), raw: mc.target_var_95_1y_bps}));
"""
    out = json.loads(subprocess.run(["node", "-e", script, str(JS), json.dumps(mc)], capture_output=True,
                                    text=True, check=True, encoding="utf-8").stdout)
    for js_key, key in (("var", "target_var_95_1y_bps"), ("vol", "target_volatility_1y_bps"),
                        ("cvar", "current_cvar_95_1y_bps")):
        assert out[js_key] == mc_precision.display_kpi_bps(mc, key)
    assert out["raw"] == 1187 and out["var"] == 1200
    assert out["year"] == "2028..2031" and out["when"] == "zwischen 2028 und 2031"


def test_plan_solvency_reads_each_expense_goal_on_the_plan_path():
    """A1: Plan-Solvenz wie die Optimizer-Zeile -- jedes Ausgabenziel mit
    DERSELBEN Zielmessung (_goal_scope_success) auf dem Plan-Pfad mit den
    Abfluessen aller Ziele, nicht das blosse UND der Zielmasken: Ziel 2 (Rang 2)
    ist frueher faellig und fehlt Ziel 1 in einem Pfad."""
    from types import SimpleNamespace

    import numpy as np

    import services.portfolio_engine_mc_simulation as sim
    from services.portfolio_engine_mc_kernel import PathColumns

    own = np.array([[1000] * 4, [900] * 4, [800] * 4, [100, 80, 30, 70]], dtype=np.int64)  # Scope Rang 1
    plan = own - np.array([[0], [60], [60], [60]], dtype=np.int64)  # Plan: dazu Ziel 2 in Spalte 1
    scopes = [PathColumns(own), PathColumns(plan)]
    entries = {"g1": {"scope": 0, "due_columns": (3,), "own_total_rappen": 100, "own_by_column": {3: 100},
                      "rank_by_column": {3: 100}, "member_key": "g1"},
               "g2": {"scope": 1, "due_columns": (1,), "own_total_rappen": 60, "own_by_column": {1: 60},
                      "rank_by_column": {1: 60}, "member_key": "g2"}}
    from test_goal_scoring_horizon import _make_policy

    def _goal(goal_id, amount, year):
        return SimpleNamespace(
            id=goal_id, label=goal_id, goal_type="Einmalige_Ausgabe", goal_scope="Beratungsvermoegen", rank=1,
            target_amount_rappen=amount, target_wealth_rappen=0, target_return_bps=0, start_date="2027-01-01",
            target_date=f"{year}-12-31", horizon_years=None, is_ongoing=0, frequency="einmalig",
            goal_value_mode="nominal")

    goals = [_goal("g1", 100, 2029), _goal("g2", 60, 2027)]
    summaries = [{"evaluation_status": "evaluated"}, {"evaluation_status": "evaluated"}]
    masks = {gid: sim._goal_scope_success(entries[gid], scopes)["success_mask"] for gid in ("g1", "g2")}
    assert int(np.logical_and(masks["g1"], masks["g2"]).sum()) == 4
    # zielwk2 (B7): der Plan-Pfad laeuft durch goal_path_measures (eine Zielmessung)
    measure = {"path_values_by_year": plan.T.tolist(), "total_path_values_by_year": None,
               "annualized_return_samples_bps": [0] * 4, "inflation_series_bps": [0] * 4,
               "advisory_wealth_rappen": 1000, "total_wealth_rappen": 1000, "start_year": 2027,
               "horizon_years": 3, "policy": _make_policy()}
    plan_row = sim._plan_solvency_from_masks(goals, summaries, masks, entries, scopes, None, 1, None, measure=measure)
    assert plan_row == {"success_paths": 3, "sample_paths": 4, "goal_ids": ["g1", "g2"]}
    # ohne Messeingaben kein stiller Ersatz durch die Einzelmasken
    assert sim._plan_solvency_from_masks(goals, summaries, masks, entries, scopes, None, 1, None) is None


# --------------------------------------------------------------- Fundament-Fall

@pytest.fixture(scope="module")
def case(tmp_path_factory):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from database import Base
    from models.mandates import Mandate
    from models.users import User
    from services.foundation_example import upsert_foundation_example_case
    from services.valuation_clock import bound_valuation_date

    tmp = tmp_path_factory.mktemp("mcq2reeval")
    engine = create_engine(f"sqlite:///{tmp / 'r.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)()
    with bound_valuation_date(VALUATION):
        session.add(User(id="mcq2-a", username="mcq2", password_hash="h", full_name="A", role="advisor",
                         is_active=1, created_at="2027-01-02T00:00:00.000Z", updated_at="2027-01-02T00:00:00.000Z"))
        session.commit()
        upsert_foundation_example_case(session, session.get(User, "mcq2-a"))
        session.commit()
    mandate = session.query(Mandate).order_by(Mandate.created_at.desc()).first()
    yield session, mandate
    session.close()
    engine.dispose()


def _payload(session, mandate):
    from services.advisory_report import _strategy_payload_for_report
    from services.monte_carlo_paths import resolve_allocation_cma
    from services.portfolio_engine import build_target_payload_from_allocation
    from services.valuation_clock import bound_valuation_date

    with bound_valuation_date(VALUATION):
        return _strategy_payload_for_report(
            session, mandate, build=build_target_payload_from_allocation, resolve_cma=resolve_allocation_cma,
        )


def _find(tree, predicate):
    if isinstance(tree, dict):
        if predicate(tree):
            return tree
        tree = list(tree.values())
    if isinstance(tree, list):
        for item in tree:
            found = _find(item, predicate)
            if found is not None:
                return found
    return None


def test_goal_table_equals_the_fan_simulation_in_every_channel(case):
    """A1: App-Payload, Bericht (Sektion 11) und Anlagestrategie zeigen je Ziel
    die Zaehler der Faecher-Simulation -- auch die Einkommensbruecke (vorher
    76 % Optimierer neben 80 % Faecher)."""
    from routers.pdf_reports import _build_anlagestrategie_data
    from services.advisory_report import compute_advisory_report
    from services.valuation_clock import bound_valuation_date

    session, mandate = case
    payload = _payload(session, mandate)
    mc = payload["monte_carlo"]
    assert mc["simulations"] == 20_000
    counts = {str(s["goal_id"]): (s["success_paths"], s["sample_paths"]) for s in mc["goal_summaries"]
              if s.get("evaluation_status") == "evaluated"}
    rows = payload["goal_analysis"]
    assert len(rows) == 4 and {row["success_probability_source"] for row in rows} == {"reevaluation"}
    labels = {row["label"] for row in rows}
    assert "Einkommensbrücke Pension" in labels
    for row in rows:
        k, n = counts[str(row["goal_id"])]
        assert row["success_probability_pct"] == round(100 * k / n), row["label"]
        assert row["success_probability_n_paths"] == 20_000
        assert "Nachbewertung" in row["success_precision_note"] and "20'000" in row["success_precision_note"]
    achievability = {str(r.get("goal_id")): r for r in payload["goal_achievability"]
                     if r.get("evaluation_scope") == "priority_funded"}
    for goal_id, (k, n) in counts.items():
        if goal_id in achievability:
            assert achievability[goal_id]["probability"] == k / n
    plan = mc["target_plan_solvency"]
    (plan_row,) = [r for r in payload["goal_achievability"] if r.get("evaluation_scope") == "joint_plan"]
    assert plan_row["probability"] == plan["success_paths"] / plan["sample_paths"]
    assert plan["success_paths"] <= min(k for k, _n in counts.values())
    # Neuer MC-Pin (mcq2, Stichtag 2027-01-02, Seed-Schema v3): Plan-Solvenz auf dem
    # Plan-Pfad wie die Optimizer-Zeile (Ausgabenziele mit den Abfluessen ALLER Ziele,
    # Vermoegensziel inkl. Reservekonto): 1'580 von 20'000 = 7.9 % (Optimierer mit
    # 2'000 Szenarien 6.45 %); das blosse UND der Zielmasken gaebe 2'289 (11.4 %).
    # zielwk2 (S-02 Bezahlt-Pfad in goal_path_measures, CIO 01.01.2027): auch die
    # Plan-Zeile misst mit core.priority_cover (Marktfaktor des Pfads) statt
    # «>= 0 an jeder Faelligkeit»; ein Pfad mehr (1'581 statt 1'580),
    # einmalige Methodenumstellung (result_mismatch, im PR ausgewiesen).
    assert plan["success_paths"] == 1_581

    with bound_valuation_date(VALUATION):
        report = compute_advisory_report(session, mandate)
        strategy = _build_anlagestrategie_data(mandate, session)
    section = _find(report, lambda d: "monte_carlo_paths" in d and "goals" in d)
    for goal in section["goals"]:
        k, n = counts[str(goal["goal_id"])]
        assert abs(goal["probability_bps"] - 10_000 * k / n) <= 0.5, goal["label"]
    assert abs(section["plan_solvency"]["probability_bps"] - 10_000 * plan["success_paths"] / plan["sample_paths"]) <= 0.5
    assert "Nachbewertung" in section["monte_carlo_paths"]["goal_precision_note"]
    for row in strategy.goal_achievability:
        if row.get("evaluation_scope") == "priority_funded":
            k, n = counts[str(row["goal_id"])]
            assert row["probability"] == k / n
    assert strategy.mc_notes["goal_precision_note"] == section["monte_carlo_paths"]["goal_precision_note"]
    # A3: dieselben gerundeten Kennzahlen in Bericht und Anlagestrategie.
    metrics = _find(report, lambda d: "var_95_bps" in d and "exp_vol_bps" in d)
    assert metrics["var_95_bps"] == strategy.var_95_bps == mc_precision.display_kpi_bps(mc, "target_var_95_1y_bps")
    assert metrics["max_drawdown_bps"] == strategy.max_drawdown_bps
    assert strategy.target_volatility_1y_bps == mc_precision.display_kpi_bps(mc, "target_volatility_1y_bps")
    steps = mc["display_precision"]["kpi_steps_bps"]
    assert set(steps) == set(mc_precision.KPI_KEYS)
    session.rollback()


def test_shortfall_is_the_simulation_rounded_to_its_precision(case):
    session, mandate = case
    payload = _payload(session, mandate)
    summaries = {str(s["goal_id"]): s for s in payload["monte_carlo"]["goal_summaries"]}
    for row in payload["goal_analysis"]:
        raw = row.get("shortfall_p25_rappen")
        if raw is None:
            continue
        summary = summaries[str(row["goal_id"])]
        assert raw == max(0, int(summary["pessimistic_shortfall_rappen"] or 0))
        shown = row["shortfall_p25_display_rappen"]
        assert (shown == 0) == (raw == 0)
        if raw:
            step = summary["shortfall_p25_display_step_rappen"]
            assert step and shown % step == 0 and abs(shown - raw) <= step


def test_response_models_keep_the_reevaluation_fields():
    """G5-Befund (App ohne Genauigkeitssatz, IST-Fehlbetrag roh): die Antwortmodelle
    verwarfen die neuen Felder lautlos. Jetzt deklariert, die App liest sie."""
    from schemas.allocation import GoalAnalysisResponse, GoalShortfallResponse, MonteCarloGoalSummaryResponse

    goal = GoalAnalysisResponse(
        goal_id="g", label="Ziel", goal_type="Vermögensziel", goal_scope="advisory", rank=1, weight_bps=10000,
        target_amount_rappen=1, status="knapp", success_probability_n_paths=20_000, success_precision_note="Satz",
        status_reevaluation_note="Hinweis", shortfall_p25_display_rappen=295_000_000,
    ).model_dump()
    assert (goal["success_probability_n_paths"], goal["success_precision_note"], goal["status_reevaluation_note"],
            goal["shortfall_p25_display_rappen"]) == (20_000, "Satz", "Hinweis", 295_000_000)
    assert "shortfall_p25_display_rappen" in GoalShortfallResponse.model_fields
    summary = MonteCarloGoalSummaryResponse(goal_id="g", label="Ziel", years=3, success_paths=2_669, sample_paths=20_000,
                                            shortfall_p25_display_step_rappen=5_000_000).model_dump()
    assert (summary["success_paths"], summary["sample_paths"], summary["shortfall_p25_display_step_rappen"]) == (
        2_669, 20_000, 5_000_000)


def test_one_goal_measure_function_feeds_every_goal_number():
    """#1207-Schnittstelle (Koordinator 01.01.2027): alle Zielgroessen kommen aus
    ``goal_path_measures``; die Einzelzeile wird nur dort gerufen, SOLL und IST
    laufen durch dieselbe Funktion."""
    import inspect

    import services.portfolio_engine_mc_simulation as sim

    source = inspect.getsource(sim)
    assert source.count("_monte_carlo_goal_summary(") == 2  # Definition + Aufruf in goal_path_measures
    assert "_monte_carlo_goal_summary(" in inspect.getsource(sim.goal_path_measures)
    assert inspect.getsource(sim._run_allocation_monte_carlo).count("goal_path_measures(") == 2
    params = list(inspect.signature(sim.goal_path_measures).parameters)
    assert params[:2] == ["goals", "path_values_by_year"]
    # zielwk2 (B7, Pruefer A1212b): auch der Plan-Pfad misst mit goal_path_measures;
    # sonst ruft niemand die Zielmessung, und keine eigene Plan-Formel bleibt.
    callers = {name for name, fn in vars(sim).items()
               if inspect.isfunction(fn) and fn.__module__ == sim.__name__ and name != "goal_path_measures"
               and "goal_path_measures(" in inspect.getsource(fn)}
    assert callers == {"_run_allocation_monte_carlo", "_plan_solvency_from_masks"}
    assert inspect.getsource(sim._plan_solvency_from_masks).count("goal_path_measures(") == 1
    plan_source = inspect.getsource(sim._plan_solvency_from_masks)
    assert "_goal_scope_success(" not in plan_source and ">= int(summary" not in plan_source
    import pathlib
    backend = pathlib.Path(sim.__file__).resolve().parents[1]
    outside = [str(path.relative_to(backend)) for path in (backend / "services").rglob("*.py")
               if path.name != "portfolio_engine_mc_simulation.py"
               and "goal_path_measures(" in path.read_text(encoding="utf-8")]
    assert outside == []
