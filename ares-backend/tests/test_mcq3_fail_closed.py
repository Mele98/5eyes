"""mcq3 (A1212 Nachlauf, PR #1212): fail-closed Zieltabelle, eine Rundung, Aufbrauchjahr am Horizont.

* B1/B6: zeigt der Faecher nichts (FX-Sperre, Mortalitaet, MC_KERNEL_RANGE,
  Gate), zeigt die Zieltabelle «—» mit Grund -- Wahrscheinlichkeit, Status,
  Fehlbetrag, Plan-Solvenz und Score in App, Bericht, Strategie und Reporting.
  Vorher standen die gespeicherten Optimierer-Werte (11.5 %, 76.3 %, Plan 6.45 %,
  Score 66.36 %) neben dem gesperrten Faecher.
* B2: «Schaetzung» nur fuer die Simulationsquelle (``=== 'simulation'``).
* B3: limitierender Faktor, ``reachable_at_tau`` und Revisionsvorschlag lesen
  den ANGEZEIGTEN (nachbewerteten) Status; Grenze 50 %.
* B4: am Horizont offener Bereich -> «nach JJJJ» (nur die Untergrenze ist belegt).
* B5: Mutanten M7b (Aufbrauchjahr aus der gerundeten Reihe) und M13 (Karten
  aus gespeicherten ``mc_*`` bei gesperrtem Faecher).
* B8: EINE HALF_UP-Rundung p -> bps -> %: 2'500/20'000 = 13 % ueberall.
* B9: Ziel ohne Betrag: Fehlbetrag SOLL und IST «entfällt».
* Altbestand: kein «FX-Basis <hash>» im Bericht; negatives Endvermoegen nie als
  Minusbetrag.

G1: am Basis-Kopf 5b93cbb7 rot (ausser B5: dort toeten die Tests Mutanten).
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from datetime import date
from io import BytesIO
from pathlib import Path

import pytest

from core.customer_terms import fx_basis_blocked_text
from services.goal_success_status import reevaluate_achievability

VALUATION = date(2027, 1, 2)
FRONTEND = Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend"
JS = FRONTEND / "presentation-rounding.js"
NODE = pytest.mark.skipif(shutil.which("node") is None, reason="node fehlt")


def _row(goal_id="g1", status="erreichbar", probability=0.76, tau=0.5, **extra):
    return {"goal_id": goal_id, "label": f"Ziel {goal_id}", "evaluation_scope": "priority_funded",
            "probability": probability, "tau": tau, "status": status, "lower_confidence_bound": probability - 0.02,
            "effective_sample_size": 2000.0, "shortfall_p25_rappen": 5_000_000, "hardness": "hart", **extra}


def _mc(counts: dict[str, int], n=20_000):
    return {"goal_summaries": [{"goal_id": gid, "evaluation_status": "evaluated", "success_paths": k,
                                "sample_paths": n, "pessimistic_shortfall_rappen": 1_000_000,
                                "shortfall_reference_rappen": 90_000_000, "shortfall_p25_display_step_rappen": 100_000}
                               for gid, k in counts.items()],
            "target_plan_solvency": None}


# --------------------------------------------------------------- B1/B6 Einheiten

def test_rows_without_simulation_are_fail_closed_and_keep_the_optimizer_only_for_audit():
    plan = {"evaluation_scope": "joint_plan", "goal_ids": ["g1"], "probability": 0.0645, "tau": 0.5,
            "status": "nicht_erreichbar"}
    row, plan_row = reevaluate_achievability([_row(), plan], None)
    assert (row["probability"], row["lower_confidence_bound"], row["status"]) == (None, None, "nicht_bewertbar")
    assert row["shortfall_p25_rappen"] is None and row["reevaluation_unavailable"] is True
    assert (row["optimizer_probability"], row["optimizer_shortfall_p25_rappen"]) == (0.76, 5_000_000)
    assert (plan_row["probability"], plan_row["status"]) == (None, "nicht_bewertbar")
    # B6: Simulation da, aber ohne Plan-Solvenz -> Plan-Zeile ebenso fail-closed.
    (plan_only,) = reevaluate_achievability([plan], _mc({"g1": 100}))
    assert plan_only["probability"] is None and plan_only["optimizer_probability"] == 0.0645


def test_plan_payload_never_turns_missing_into_zero():
    from services.advisory_report import _plan_solvency_payload

    assert _plan_solvency_payload({"evaluation_scope": "joint_plan", "probability": None}) is None


def test_score_is_withheld_when_any_goal_has_no_number(monkeypatch):
    """B1: fehlt einer Zielzeile die Zahl, gibt es keinen Score -- ein Mittel ueber
    die uebrigen Ziele waere ein anderer Score (Teilmenge), kein «—»."""
    import services.advisory_report as ar

    rows = [_row("g1", probability=0.8), {**_row("g2"), "probability": None, "status": "nicht_bewertbar"}]
    monkeypatch.setattr(ar, "_allocation_projection_hidden", lambda *_a: False)
    monkeypatch.setattr(ar, "_cached_current_ta", lambda *_a: object())
    monkeypatch.setattr(ar, "_report_strategy_monte_carlo", lambda *_a: {})
    monkeypatch.setattr(ar, "_load_goal_achievability_view", lambda *_a: (rows, None))
    monkeypatch.setattr(ar, "_cached_active_goals", lambda *_a: [])
    assert ar._compute_goal_achievement_score(None, None) is None
    rows[1] = _row("g2", probability=0.6)
    assert ar._compute_goal_achievement_score(None, None) == pytest.approx(0.7)  # mcq4: exakter Wert, bps daraus


# --------------------------------------------------------------- B1 Fundament-Fall, FX-Sperre

_LIMIT_CALLS: list[dict] = []


@pytest.fixture(scope="module")
def case(tmp_path_factory):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from database import Base
    from models.mandates import Mandate
    from models.users import User
    from services.foundation_example import upsert_foundation_example_case
    from services.valuation_clock import bound_valuation_date

    tmp = tmp_path_factory.mktemp("mcq3fx")
    engine = create_engine(f"sqlite:///{tmp / 'r.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)()
    import services.portfolio_engine as engine_module

    limit_calls = _LIMIT_CALLS
    limit_calls.clear()
    original = engine_module.displayed_limiting_factor

    def spy(**kw):  # B3: welche Zielzeilen bestimmen den limitierenden Faktor?
        limit_calls.append(kw)
        return original(**kw)

    with pytest.MonkeyPatch.context() as mp, bound_valuation_date(VALUATION):
        mp.setattr(engine_module, "displayed_limiting_factor", spy)
        session.add(User(id="mcq3-a", username="mcq3", password_hash="h", full_name="A", role="advisor",
                         is_active=1, created_at="2027-01-02T00:00:00.000Z", updated_at="2027-01-02T00:00:00.000Z"))
        session.commit()
        upsert_foundation_example_case(session, session.get(User, "mcq3-a"))
        session.commit()
    mandate = session.query(Mandate).order_by(Mandate.created_at.desc()).first()
    yield session, mandate, session.get(User, "mcq3-a")
    session.close()
    engine.dispose()


def _pdf_text(data: bytes) -> str:
    from pypdf import PdfReader

    return " ".join(" ".join((p.extract_text() or "").split()) for p in PdfReader(BytesIO(data)).pages)


def _fx_locked(monkeypatch, session):
    import services.advisory_report as ar
    from services.currency.fx_rates import FxBasisError

    def locked(*_a, **_k):
        raise FxBasisError("CCX_FX_BASIS_STALE", "Kurs EUR/CHF nicht frisch", extra={"currencies": ["EUR"]})

    monkeypatch.setattr(ar, "_assert_flows_convertible", locked)
    session.info.clear()  # Aggregator-Cache des Berichts


def test_report_and_reporting_show_no_goal_number_when_the_fan_is_locked(case, monkeypatch):
    """B1: Bericht (Sektion 11, Zielkompatibilitaet, Kennzahlkarten, PDF) und
    Reporting (dieselbe Report-Payload) -- keine Zahl, Grund wie im Faecher."""
    import services.advisory_report as ar
    from models.allocation import TargetAllocation
    from services.pdf.components.goal_achievability import make_goal_achievability_table
    from services.valuation_clock import bound_valuation_date

    session, mandate, user = case
    with bound_valuation_date(VALUATION):
        session.info.clear()
        normal = ar._build_goal_based_investing(session, mandate)
        assert any(g["probability_bps"] for g in normal["goals"]), "Fixture ohne Zielzahl"
        _fx_locked(monkeypatch, session)
        ta = session.query(TargetAllocation).filter(TargetAllocation.mandate_id == mandate.id,
                                                    TargetAllocation.is_current == 1).one()
        # M13: gespeicherte Kennzahlen duerfen nie als Ersatz erscheinen.
        for name in ("mc_exp_vol_bps", "mc_exp_return_bps", "mc_max_drawdown_bps", "mc_var_95_bps"):
            setattr(ta, name, 4242)
        report = ar.compute_advisory_report(session, mandate, advisor=user)
        gbi = report["goal_based_investing"]
        # mcq4 (N9): Grund als Kundentext (customer_terms), der Code nur im Feld reason_code.
        fan = gbi.get("monte_carlo_paths") or {}
        assert fan.get("note") == fx_basis_blocked_text(["EUR"]) and fan.get("reason_code") == "CCX_FX_BASIS_STALE"
        assert "CCX_" not in str(fan.get("note"))
        assert gbi["goals"]
        for goal in gbi["goals"]:
            assert goal["probability_bps"] is None, goal
            assert goal["status"] in ("nicht_bewertbar", None), goal
            assert (goal.get("goal_shortfall") or {}).get("shortfall_p25_rappen") is None, goal
        assert (gbi.get("plan_solvency") or {}).get("probability_bps") is None
        assert gbi.get("goal_achievement_score_bps") is None
        km = ar._build_key_metrics(session, mandate)
        assert {k: km.get(k) for k in ("exp_vol_bps", "exp_return_bps", "max_drawdown_bps", "var_95_bps")} == dict.fromkeys(
            ("exp_vol_bps", "exp_return_bps", "max_drawdown_bps", "var_95_bps"))
        assert km.get("goal_achievement_score_bps") is None
        verdict = ar._check_zielkompatibilitaet(session, mandate)
        assert verdict["bewertung"] == "nicht_beurteilbar" and fx_basis_blocked_text(["EUR"]) in json.dumps(verdict, ensure_ascii=False)
        assert "CCX_" not in json.dumps(verdict, ensure_ascii=False)  # mcq4 (N9): kein interner Code im Kundentext
        rows, _plan = ar._load_goal_achievability_view(ta, ar._report_strategy_monte_carlo(session, mandate))
        cells = [str(getattr(c, "text", c)) for r in make_goal_achievability_table(rows)._cellvalues for c in r]
        assert not any(re.search(r"\d+ %", c) for c in cells), cells
        session.rollback()


def test_engine_limiting_factor_reads_the_reevaluated_rows(case):
    """B3 im Generate-Lauf: der limitierende Faktor bekommt die ANGEZEIGTEN
    (nachbewerteten) Zielzeilen, nicht die Optimierer-Zeilen davor."""
    del case  # Fixture fuehrt den Generate-Lauf aus
    calls = _LIMIT_CALLS
    rows = [r for kw in calls for r in kw["achievability"] if r.get("evaluation_scope") == "priority_funded"]
    assert calls and rows, "Generate ohne Zielzeilen"
    assert all(r.get("probability_source") == "reevaluation" and "optimizer_probability" in r for r in rows), rows[:1]


def test_report_pdf_shows_no_internal_fx_basis_hash(case):
    """Altbestand (Bericht S. 4): «Bewertungsstand» ohne «FX-Basis <hash>» --
    ein interner Digest ist keine zitierbare Referenz (customer_terms KN7)."""
    from services.pdf.documents.advisory_report import render_advisory_report_pdf
    from services.valuation_clock import bound_valuation_date

    session, mandate, user = case
    with bound_valuation_date(VALUATION):
        session.info.clear()
        text = _pdf_text(render_advisory_report_pdf(session, mandate, user))
    assert "Bewertungsstand" in text and "FX-Basis" not in text


def test_app_and_strategy_rows_without_simulation_are_fail_closed(case):
    """B1 App/Strategie: beide rechnen die Payload selbst (Faecher gesperrt ->
    Dokument verweigert, 409); der gemeinsame Leser der gespeicherten Zeilen
    ist ohne Simulation dennoch fail-closed (kein Optimierer-Wert als Ersatz)."""
    from models.allocation import TargetAllocation
    from services.portfolio_engine_payload import _stored_goal_achievability

    session, mandate, _user = case
    ta = session.query(TargetAllocation).filter(TargetAllocation.mandate_id == mandate.id,
                                                TargetAllocation.is_current == 1).one()
    rows = [r for r in _stored_goal_achievability(ta) if r.get("evaluation_scope") in ("priority_funded", "joint_plan")]
    assert rows
    assert all(r["probability"] is None and r["status"] == "nicht_bewertbar" for r in rows), rows


# --------------------------------------------------------------- B2

@NODE
def test_only_the_simulation_source_is_marked_as_estimate():
    from tests.test_goal_status_by_success_probability import _run_js

    reeval = _run_js([{"success_probability": 0.8, "success_probability_pct": 80,
                       "success_probability_source": "reevaluation"}])
    sim = _run_js([{"success_probability": 0.8, "success_probability_pct": 80,
                    "success_probability_source": "simulation"}])
    assert (reeval["estimated"], sim["estimated"]) == (0, 1)


# --------------------------------------------------------------- B3

def test_derived_statements_read_the_reevaluated_status_at_the_50_percent_boundary():
    from services.risk_matrix import classify_limiting_factor, displayed_limiting_factor

    revision = {"revision_suggested": True, "evidence": "screen"}
    optimizer = [_row("g1", "knapp", 0.515, tau=0.8, reachable_at_tau=False, goal_revision=revision),
                 _row("g2", "knapp", 0.51, tau=0.8, goal_revision=revision),
                 _row("g3", "erreichbar", 0.90, tau=0.8, reachable_at_tau=True, goal_revision=revision)]
    # 9'800 und 9'700 von 20'000 (49 % / 48.5 %) -> nicht erreichbar; 10'000 (genau 50 %) bleibt knapp.
    shown = reevaluate_achievability(optimizer, _mc({"g1": 9_800, "g2": 9_700, "g3": 10_000}))
    assert [r["status"] for r in shown] == ["nicht_erreichbar", "nicht_erreichbar", "knapp"]
    kw = dict(allocation_bps={"liquidity": 900}, risky_fraction=4000, max_risky_fraction=8000,
              min_liquidity_bps=500, optimization_status="optimal")
    assert classify_limiting_factor(bands={}, achievability=optimizer, **kw) != "zielkonflikt"
    assert displayed_limiting_factor(achievability=shown, **kw) == "zielkonflikt"
    assert shown[2]["reachable_at_tau"] is False  # vorher True aus der Optimierer-Zeile
    assert [r["goal_revision"]["revision_suggested"] for r in shown] == [True, True, True]
    calm = reevaluate_achievability([_row("g1", "knapp", 0.51, tau=0.5, goal_revision=revision)],
                                    _mc({"g1": 19_000}))[0]
    assert calm["status"] == "erreichbar" and calm["goal_revision"]["revision_suggested"] is False
    assert calm["optimizer_goal_revision"] == revision


# --------------------------------------------------------------- B4

def _open_end_entry():
    from core import mc_precision

    # N = 250, letzte Spalte 130 unter null: Wilson [0.458; 0.581] enthaelt 50 %.
    counts, series = [0, 60, 90, 112, 130], {"p50": [5, 4, 3, 2, -1]}
    return counts, series, mc_precision.depletion_columns(series, counts, 250)["p50"]


def test_depletion_range_open_at_the_horizon_reads_after_year():
    from core.depletion_display import depletion_note

    counts, series, entry = _open_end_entry()
    assert entry["open_end"] is True and (entry["first"], entry["last"]) == (3, 4)
    labels = [str(2027 + i) for i in range(len(counts))]
    note = depletion_note(labels, series["p50"], precision={"target_depletion_columns": {"p50": entry}})
    assert note == "Vermögen aufgebraucht nach 2028", note


@NODE
def test_app_names_the_open_range_like_python():
    _counts, series, entry = _open_end_entry()
    mc = {"year_labels": [2027 + i for i in range(5)], "target_p50_series_rappen": series["p50"],
          "display_precision": {"target_fan_steps_rappen": {"p50": [0] * 5},
                                "target_depletion_columns": {"p50": entry}}}
    script = """
const R = require(process.argv[1]);
const mc = JSON.parse(process.argv[2]);
const v = R.mcDisplayView(mc);
const year = R.mcDepletionYear(mc.year_labels, v.target_p50_series_rappen);
console.log(JSON.stringify({year, when: R.mcDepletionWhen(year)}));
"""
    out = json.loads(subprocess.run(["node", "-e", script, str(JS), json.dumps(mc)], capture_output=True,
                                    text=True, check=True, encoding="utf-8").stdout)
    assert out["when"] == "nach 2028", out


# --------------------------------------------------------------- B5 (M7b)

def test_depletion_column_of_the_engine_block_uses_the_unrounded_quantile():
    """M7b: P50 der Spalte 1 ist -2 Rappen (ungerundet), gerundet auf die
    Anzeigestufe 0 -- das Aufbrauchjahr ist Spalte 1, nicht 2."""
    import numpy as np

    import services.portfolio_engine_mc_simulation as sim

    n = 2000
    rng = np.random.default_rng(1)
    col = np.sort(np.concatenate([rng.uniform(-2_000_000, -1, n // 2), rng.uniform(0, 2_000_000, n // 2)]))
    col[n // 2 - 1], col[n // 2] = -3, 0
    block = sim._display_precision(n, {"target": [np.full(n, 10_000_000.0), col, col - 3_000_000]})
    assert block["target_fan_steps_rappen"]["p50"][1] > 2
    assert block["target_depletion_columns"]["p50"]["column"] == 1


# --------------------------------------------------------------- B8

def test_one_half_up_rounding_for_every_probability_display():
    from core.presentation_rounding import format_probability, probability_bps, probability_pct
    from services.advisory_report import _probability_bps
    from services.goal_success_status import weighted_success_probability_bps
    from services.pdf.components.goal_achievability import _prob_cell

    p = 2_500 / 20_000
    assert (probability_bps(p), probability_pct(p), _probability_bps(p)) == (1250, 13, 1250)
    assert format_probability(p) == _prob_cell(p) == "13 %"
    assert weighted_success_probability_bps([(p, 1.0), (p, 3.0)]) == 1250
    assert (probability_bps(0.99996), probability_bps(4e-05), probability_bps(1.0), probability_bps(0.0)) == (
        9999, 1, 10000, 0)


@NODE
def test_app_and_python_share_the_probability_rounding():
    from core.presentation_rounding import probability_bps, probability_pct

    values = [0.125, 0.845, 0.12495, 0.79785, 0.99996, 4e-05, 0.0, 1.0, 0.5, 0.0645, 15_957 / 20_000]
    script = ("const R=require(process.argv[1]);const v=JSON.parse(process.argv[2]);"
              "console.log(JSON.stringify(v.map(p=>[R.probabilityBps(p),R.probabilityPct(p)])));")
    out = json.loads(subprocess.run(["node", "-e", script, str(JS), json.dumps(values)], capture_output=True,
                                    text=True, check=True, encoding="utf-8").stdout)
    assert out == [[probability_bps(v), probability_pct(v)] for v in values]


# --------------------------------------------------------------- B9

def test_goal_without_amount_shows_no_shortfall_in_either_column():
    from services.portfolio_engine_payload import _shortfall_of_probability_source

    row = {"goal_type": "Renditeziel", "pessimistic_shortfall_rappen": 7_000_000}
    for source, optimizer in (("simulation", None), ("reevaluation", {"shortfall_p25_rappen": 7_000_000})):
        out = _shortfall_of_probability_source(row, {"shortfall_reference_rappen": 1}, source, optimizer)
        assert out["shortfall_p25_rappen"] is None and out["shortfall_not_evaluated_reason"] == "no_amount_target"
        assert out["pessimistic_shortfall_rappen"] is None  # kein CHF-Rohwert (IST zeigte CHF 540'000)


def test_app_response_keeps_the_no_amount_reason():
    """B9 (zielwk2): die App-Antwort verwarf ``shortfall_not_evaluated_reason``
    (pydantic) -- die IST-Spalte zeigte beim Renditeziel einen CHF-Betrag."""
    from schemas.allocation import GoalAnalysisResponse

    row = {"goal_id": "r", "label": "Mindestrendite", "goal_type": "Renditeziel", "goal_scope": "Beratungsvermögen",
           "rank": 1, "weight_bps": 0, "target_amount_rappen": 0, "status": "erreichbar",
           "shortfall_not_evaluated_reason": "no_amount_target", "pessimistic_shortfall_rappen": None}
    dumped = GoalAnalysisResponse(**row).model_dump()
    assert dumped["shortfall_not_evaluated_reason"] == "no_amount_target" and dumped["pessimistic_shortfall_rappen"] is None


@NODE
def test_app_sollist_table_shows_entfaellt_for_ist_too():
    from tests.monolith_source import rounding_module_source

    integrity = (FRONTEND / "goal-analysis-integrity.js").read_text(encoding="utf-8")
    from tests.test_h301_goal_due_after_path_end import _function_source

    goal = {"goal_id": "r1", "label": "Rendite", "goal_type": "Renditeziel", "success_probability": 0.6,
            "success_probability_source": "reevaluation",
            "goal_shortfall": {"evaluation_status": "not_evaluated", "not_evaluated_reason": "no_amount_target"}}
    ist = {"goal_id": "r1", "label": "Rendite", "goal_type": "Renditeziel", "pessimistic_shortfall_rappen": 7_000_000,
           "shortfall_not_evaluated_reason": "no_amount_target"}
    stubs = ("var escapeHtml=function(s){return String(s==null?'':s);};"
             "var formatRappen=function(r,c){return 'CHF '+Math.round(Number(r||0)/100);};"
             "var fmtProbPct=function(v){return Math.round(Number(v))+' %';};"
             "var fmtProb=function(p){return p==null?'—':AresRounding.formatProbability(p,{typography:'screen'});};"
             "var GOAL_SUCCESS_PROBABILITY_TOOLTIP='t';var goalStatusView=function(){return {tone:'x'};};"
             "var goalAmpelLegendHtml=function(){return '';};var renderForecastFeeScopeNotes=function(){};"
             "var FORECAST_FEE_SCOPE_NOTE='';")
    script = (rounding_module_source() + stubs + _function_source(integrity, "forecastFeeScopeNote") + ";"
              + _function_source(integrity, "goalSuccessProbability") + ";"
              + _function_source(integrity, "renderGoalAchievementSollIst") + ";"
              + "var el={style:{}};var document={getElementById:function(){return el;}};"
              + f"renderGoalAchievementSollIst({{goal_analysis:{json.dumps([goal])},current_goal_analysis:{json.dumps([ist])}}});"
              + "console.log(el.innerHTML);")
    proc = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, proc.stderr[-2000:]
    assert "entfällt (kein Betrag) / entfällt (kein Betrag)" in proc.stdout, proc.stdout[-1500:]


# --------------------------------------------------------------- Altbestand: negatives Endvermoegen

def test_negative_end_wealth_is_the_funding_gap_not_a_minus_amount():
    from core.customer_terms import end_value_text  # mcq4 (N2): eine Darstellung, customer_terms

    fmt = lambda r: f"CHF {int(r) // 100:,}".replace(",", "'")  # noqa: E731
    assert end_value_text(-80_333_600, fmt) == "aufgebraucht, Finanzierungslücke CHF 803'336"
    assert end_value_text(80_333_600, fmt) == "CHF 803'336"
    assert end_value_text(None, lambda r: "—") == "—"


# --------------------------------------------------------------- B10: Faecher-Pillen

@NODE
def test_fan_goal_pills_never_overlap():
    """B10 (G5-Bild Fundament): «Eigenmittel Ferienhaus 2028» und «Einkommensbrücke
    Pension» lagen nahe null uebereinander (Pillen ohne Kollisionspruefung). Echte
    Monolith-Funktion aaDrawFanAnnotations mit aufzeichnendem Canvas."""
    from tests.test_monolith_fan_annotations_contract import _app

    goals = ("[{index:2,valueK:100,label:'Eigenmittel Ferienhaus 2028',prob:100,estimate:false},"
             "{index:7,valueK:60,label:'Einkommensbrücke Pension',prob:80,estimate:false},"
             "{index:7,valueK:40,label:'Drittes Ziel',prob:50,estimate:false}]")
    out = _app(f"aaDrawFanAnnotations(mkChart({goals}));process.stdout.write(JSON.stringify(calls));")
    pills = [c for c in out if " · " in c["t"] and not c["t"].endswith(("P90", "Median", "P10"))]
    assert len(pills) == 3, out
    boxes = [(c["x"] - (len(c["t"]) * 5.6 + 14) / 2, c["x"] + (len(c["t"]) * 5.6 + 14) / 2, c["y"]) for c in pills]
    for i, a in enumerate(boxes):
        for b in boxes[i + 1:]:
            x_overlap = a[0] < b[1] and b[0] < a[1]
            assert not x_overlap or abs(a[2] - b[2]) >= 16, (a, b)


# --------------------------------------------------------------- P3: eine Etikettenquelle Zieltyp

def test_goal_type_label_has_one_source_for_report_and_strategy():
    """P3 (zielwk2): Strategie S. 18 zeigte «Cashflow-Ziel/Cashflow-Strom» (aus
    target_kind), der Bericht «Einmalige Ausgabe»/«Pensionsausgabe»."""
    import services.pdf.components.goal_achievability as ga
    from core.customer_terms import goal_type_label

    assert goal_type_label("Einmalige_Ausgabe", "cashflow_in_year") == "Einmalige Ausgabe"
    assert goal_type_label("Pensionsausgabe", "outflow_stream") == "Pensionsausgabe"
    assert goal_type_label(None, "cashflow_in_year") == "Einmalige Ausgabe"
    assert not hasattr(ga, "_GOAL_TYPE_LABELS")
    row = {"goal_id": "p", "label": "Pension", "goal_type": "Pensionsausgabe", "target_kind": "outflow_stream",
           "evaluation_scope": "priority_funded", "probability": 0.8, "status": "knapp", "hardness": "primär"}
    cells = json.dumps([str(getattr(c, "text", c)) for r in ga.make_goal_achievability_table([row])._cellvalues
                        for c in r], ensure_ascii=False)
    assert "Pensionsausgabe" in cells and "Cashflow-Strom" not in cells
