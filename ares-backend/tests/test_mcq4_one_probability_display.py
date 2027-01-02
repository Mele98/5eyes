"""mcq4 (CIO/CTO-Entscheid 01.01.2027, H-395 N1/N2/N4/N5/N6): EINE Anzeige je Groesse.

* N1/N5/N4: Eine Wahrscheinlichkeit wird genau EINMAL gerundet -- HALF_UP auf die
  Anzeigestelle, direkt aus dem exakten Bruch k/n (keine Zwischenrundung auf bps:
  0.12495 -> «12 %», nicht ueber 1250 bps -> «13 %»). Fuer 0 < p < 1 nie «0 %»
  oder «100 %» («< 1 %» / «> 99 %»). Dieselbe Funktion in Python
  (``core.presentation_rounding.format_probability``), App
  (``AresRounding.formatProbability``) und Reporting (``formatProbability``);
  Ganzzahl- und bps-Felder (``probability_pct``/``probability_bps``) aus
  demselben exakten Wert -- auch der Status-Schwellenwert liest nur p.
* N2: ein Endwert unter null ist nie ein negativer CHF-Betrag -- «aufgebraucht,
  Finanzierungslücke CHF 7'650'000», Wortlaut aus ``core.customer_terms``,
  gleich in App, Reporting und Anlagestrategie.
* N6: Stern/Schaetzung der Faecher-Pille aus derselben Regel wie die Zielliste.

Das Orakel rechnet unabhaengig vom Produkt mit ``fractions.Fraction``.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from fractions import Fraction
from pathlib import Path

import pytest

from core import customer_terms as T
from core.presentation_rounding import format_probability, probability_bps, probability_pct

ROOT = Path(__file__).resolve().parents[2]
FRONTEND = ROOT / "ares-desktop" / "frontend"
REPORTING = FRONTEND / "reporting" / "src"
NB = "\u00a0"
NODE = pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
SIZES = (20_000, 2_000, 12_345, 19_999, 7, 3, 1, 8)


# ------------------------------------------------------------------- Orakel

def _half_up(fr: Fraction) -> int:
    """HALF_UP fuer nichtnegative Brueche: floor(x + 1/2)."""
    return (fr.numerator * 2 + fr.denominator) // (2 * fr.denominator)


def _oracle_units(k: int, n: int, digits: int) -> int:
    fr = Fraction(k, n)
    if k == 0:
        return 0
    if k == n:
        return 10 ** digits
    return min(10 ** digits - 1, max(1, _half_up(fr * 10 ** digits)))


def _oracle_text(k: int, n: int) -> str:
    """Anzeige: «0 %» nur bei k = 0, «100 %» nur bei k = n; Grenzfaelle nach
    H-399 D3 (CIO): «< 1 %» nur, wenn HALF_UP(100 p) = 0 und p > 0, also
    0 < 100 p < 1/2; «> 99 %» nur, wenn HALF_UP(100 p) = 100 und p < 1, also
    199/2 <= 100 p < 100. Tie 100 p = Fraction(1, 2) (n = 2'000, k = 10;
    n = 20'000, k = 100) -> HALF_UP 1 -> «1 %»."""
    fr = Fraction(100 * k, n)
    if k == 0:
        return "0 %"
    if k == n:
        return "100 %"
    if fr < Fraction(1, 2):
        return "< 1 %"
    if fr >= Fraction(199, 2):
        return "> 99 %"
    return f"{_half_up(fr)} %"


def test_every_count_matches_the_fraction_oracle():
    """Alle Zaehler k = 0..n fuer mehrere Pfadzahlen (20'000 = Faecher, 2'000 =
    Optimierer-Validierung, ungerade n ohne exakte Ties, kleine n)."""
    bad = []
    for n in SIZES:
        for k in range(n + 1):
            p = k / n
            got = (probability_pct(p), probability_bps(p), format_probability(p))
            want = (_oracle_units(k, n, 2), _oracle_units(k, n, 4), _oracle_text(k, n))
            if got != want:
                bad.append((n, k, got, want))
    assert bad == [], bad[:5]


def test_boundaries_and_ties_are_exact():
    n = 20_000
    # k = 0, 1, n-1, n
    assert (format_probability(0 / n), format_probability(1 / n)) == ("0 %", "< 1 %")
    assert (format_probability((n - 1) / n), format_probability(n / n)) == ("> 99 %", "100 %")
    assert (probability_pct(1 / n), probability_pct((n - 1) / n)) == (1, 99)
    assert (probability_bps(1 / n), probability_bps((n - 1) / n)) == (1, 9_999)
    # Ties: 2'500/20'000 = 12.5 % -> 13 (Banker's waere 12); 625/20'000 = 312.5 bps -> 313.
    assert (probability_pct(2_500 / n), format_probability(2_500 / n)) == (13, "13 %")
    assert probability_bps(625 / n) == 313
    # Keine Zwischenrundung auf bps: 0.12495 liegt unter 12.5 %.
    assert format_probability(0.12495) == "12 %" and probability_bps(0.12495) == 1_250


def test_no_second_probability_rounding_chain_in_the_backend():
    """Keine Kopie der alten Kette p -> bps -> %: der Umweg ist entfernt."""
    import core.presentation_rounding as R

    assert not hasattr(R, "format_bps_as_probability")
    for rel in ("services/review_engine.py", "services/pdf/documents/advisory_report.py",
                "services/pdf/components/goal_achievability.py", "services/portfolio_engine_payload.py"):
        src = (ROOT / "ares-backend" / rel).read_text(encoding="utf-8")
        assert "format_bps_as_probability" not in src, rel
        assert not re.search(r"int\(round\([^\n]*success[^\n]*\* ?100\)\)", src), rel


# ------------------------------------------------------ App und Reporting

def _node_cases():
    cases = []
    for n in (20_000, 2_000, 7):
        for k in range(n + 1):
            cases.append(["probability", [k / n]])
            cases.append(["probability_units", [k / n]])
    return cases


@NODE
@pytest.mark.parametrize("typography", ["plain", "screen"])
def test_app_and_reporting_equal_python_on_every_count(typography, tmp_path):
    from core.presentation_rounding import run_case
    from tests.test_presentation_rounding_parity import _run_classic, _run_react

    cases = _node_cases()
    py = [run_case(fn, args, typography) for fn, args in cases]
    classic = _run_classic(cases, typography, tmp_path)["out"]
    react = _run_react(cases, typography, tmp_path)["out"]
    assert [(c, a, b) for c, a, b in zip(cases, py, classic) if a != b][:5] == []
    assert [(c, a, b) for c, a, b in zip(cases, py, react) if a != b][:5] == []


# -------------------------------------------- IST-Spalte, Liste, Score (M17/M18)

def _summary(k, n, banker_pct):
    return {"goal_id": "g1", "evaluation_status": "evaluated", "score": 50, "success_paths": k,
            "sample_paths": n, "success_rate_pct": banker_pct}


@pytest.mark.parametrize("k,pct,text", [(2_500, 13, "13 %"), (19_999, 99, "> 99 %"), (1, 1, "< 1 %"),
                                        (0, 0, "0 %"), (20_000, 100, "100 %")])
def test_ist_column_and_list_read_the_exact_count(k, pct, text):
    """M17: IST (``path_success_rate_pct``) und die Simulationsquelle der Liste
    lesen k/n -- nicht die Banker's-gerundete Ganzzahl der Zusammenfassung."""
    from services.portfolio_engine_payload import _merge_goal_analysis_with_monte_carlo

    banker = int(round(k / 20_000 * 100))
    mc = {"goal_summaries": [_summary(k, 20_000, banker)], "start_year": 2027, "horizon_years": 30}
    row = _merge_goal_analysis_with_monte_carlo([{"goal_id": "g1", "label": "Ziel"}], mc)[0]
    assert row["path_success_probability"] == k / 20_000
    assert row["path_success_rate_pct"] == pct
    assert row["success_probability"] == k / 20_000 and row["success_probability_source"] == "simulation"
    assert row["success_probability_pct"] == pct
    assert format_probability(row["path_success_probability"]) == format_probability(row["success_probability"]) == text


def test_simulation_summary_rates_use_the_one_rule():
    from services.portfolio_engine_mc_simulation import _rate_pct

    assert [_rate_pct(k, 20_000) for k in (0, 1, 2_500, 19_999, 20_000)] == [0, 1, 13, 99, 100]
    assert _rate_pct(0, 0) == 0


@pytest.mark.parametrize("pairs,bps,text", [([(0.03125, 1.0)], 313, "3 %"), ([(0.125, 1.0)], 1_250, "13 %"),
                                            ([(0.2, 3.0), (0.05, 1.0)], 1_625, "16 %"),
                                            ([(0.99995, 1.0)], 9_999, "> 99 %")])
def test_weighted_score_is_rounded_once_half_up(pairs, bps, text):
    """M18: der gewichtete Score wird aus dem exakten Mittel gebildet (bps und Text)."""
    from services.goal_success_status import weighted_success_probability, weighted_success_probability_bps

    assert weighted_success_probability_bps(pairs) == bps
    assert format_probability(weighted_success_probability(pairs)) == text


def test_report_score_card_and_table_format_the_exact_value(monkeypatch):
    import services.advisory_report as ar

    rows = [{"goal_id": "g1", "evaluation_scope": "priority_funded", "probability": 0.125, "status": "knapp"}]
    monkeypatch.setattr(ar, "_allocation_projection_hidden", lambda *_a: False)
    monkeypatch.setattr(ar, "_cached_current_ta", lambda *_a: object())
    monkeypatch.setattr(ar, "_report_strategy_monte_carlo", lambda *_a: {})
    monkeypatch.setattr(ar, "_load_goal_achievability_view", lambda *_a: (rows, None))
    monkeypatch.setattr(ar, "_cached_active_goals", lambda *_a: [])
    score = ar._compute_goal_achievement_score(None, None)
    assert score == 0.125 and probability_bps(score) == 1_250 and format_probability(score) == "13 %"


def test_review_text_uses_the_one_display():
    from services.review_engine import _goal_attention_value

    goal = {"label": "Rente", "status": "nicht_erreichbar"}
    assert _goal_attention_value({**goal, "success_probability": 1 / 20_000}) == "Rente: < 1 %"
    assert _goal_attention_value({**goal, "success_probability": 0.125}) == "Rente: 13 %"
    assert _goal_attention_value({**goal, "success_probability": 19_999 / 20_000}) == "Rente: > 99 %"


def _app_script(body: str) -> str:
    from tests.monolith_source import read_monolith_bundle, rounding_module_source
    from tests.test_goal_status_by_success_probability import _function_source

    html = read_monolith_bundle()
    integrity = (FRONTEND / "goal-analysis-integrity.js").read_text(encoding="utf-8").replace("\r\n", "\n")
    fns = "\n".join(_function_source(html, n) for n in ("fmtProb",))
    fns += "\n" + "\n".join(_function_source(integrity, n) for n in ("goalSuccessProbability", "goalSuccessIsEstimate", "goalSuccessPct"))
    return rounding_module_source() + fns + "\n" + body


def _node(script: str) -> dict:
    out = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert out.returncode == 0, out.stderr[-2000:]
    return json.loads(out.stdout)


@NODE
def test_app_list_table_and_panel_agree_at_the_tie():
    """N4: bei k = 2'500 von 20'000 zeigen Zielliste, SOLL/IST-Tabelle und
    Rechenkern-Panel dieselbe Zahl (13 %); die Stern-Regel liest die Quelle."""
    row = {"goal_id": "g1", "path_success_probability": 0.125, "path_success_rate_pct": 13,
           "success_probability": 0.125, "success_probability_pct": 13, "success_probability_source": "simulation"}
    panel = {"success_paths": 2500, "sample_paths": 20000, "success_rate_pct": 12}
    res = _node(_app_script(
        f"var r={json.dumps(row)},pn={json.dumps(panel)};"
        "var ist=goalSuccessProbability({path_success_probability:r.path_success_probability,path_success_rate_pct:r.path_success_rate_pct});"
        "process.stdout.write(JSON.stringify({list:fmtProb(goalSuccessProbability(r)),ist:fmtProb(ist),"
        "panel:fmtProb(pn.sample_paths>0?pn.success_paths/pn.sample_paths:pn.success_rate_pct/100),"
        "pct:goalSuccessPct(r),star:goalSuccessIsEstimate(r),"
        "star2:goalSuccessIsEstimate(Object.assign({},r,{success_probability_source:'reevaluation'}))}));"))
    assert res == {"list": f"13{NB}%", "ist": f"13{NB}%", "panel": f"13{NB}%", "pct": 13, "star": True, "star2": False}


@NODE
def test_app_source_shows_no_probability_from_a_rounded_integer():
    """Kein Anzeigepfad der App formatiert eine gerundete Ganzzahl-Wkt. mehr."""
    for name in ("ares-main-09.js", "ares-main-12.js", "goal-review-runtime.js", "goal-analysis-integrity.js"):
        src = (FRONTEND / name).read_text(encoding="utf-8")
        assert not re.search(r"fmtProbPct\((?:[^()]|\([^()]*\))*success", src), name
        assert "success_rate_pct)+' %'" not in src, name


# -------------------------------------------------------------------- N2

def test_negative_end_value_text_lives_in_customer_terms():
    fmt = lambda r: f"CHF {int(r) // 100:,}".replace(",", "'")  # noqa: E731
    assert T.end_value_text(-765_000_000, fmt) == "aufgebraucht, Finanzierungslücke CHF 7'650'000"
    assert T.FAN_DEPLETED_SHORT_TEXT == "aufgebraucht"
    assert T.FAN_DEPLETED_GAP_TEXT == "aufgebraucht, Finanzierungslücke {amount}"
    assert T.FAN_RANGE_SENTENCE_GAP_TEXT == "{year}: 10-%-Wert Ihres Vermögens {lo}; 90-%-Wert {hi}"


def test_app_and_reporting_bind_the_literals_of_customer_terms():
    app = (FRONTEND / "ares-main-12.js").read_text(encoding="utf-8")
    ts = (REPORTING / "lib" / "fanAnnotations.ts").read_text(encoding="utf-8")
    assert f"'{T.FAN_DEPLETED_GAP_TEXT}'" in app and f"'{T.FAN_DEPLETED_SHORT_TEXT}'" in app
    assert f"'{T.FAN_DEPLETED_GAP_TEXT}'" in ts and f"'{T.FAN_DEPLETED_SHORT_TEXT}'" in ts
    lead = T.FAN_RANGE_SENTENCE_GAP_TEXT.split("{lo}")[0].replace("{year}", "")
    mid = T.FAN_RANGE_SENTENCE_GAP_TEXT.split("{lo}")[1].split("{hi}")[0]
    for src in (app, ts):
        assert lead in src and mid in src


@NODE
def test_app_fan_sentence_end_label_and_table_never_show_a_negative_amount():
    from tests.monolith_source import read_monolith_bundle, rounding_module_source
    from tests.test_goal_status_by_success_probability import _function_source

    html = read_monolith_bundle()
    names = ("fmtLocaleCH", "fmtNumber", "formatCompactCHFAmount", "formatCompactCHF", "formatRappen",
             "_fanFinite", "fanEndValueText", "fanEndLabelText", "fanRangeSentence")
    script = (rounding_module_source() + "var hasVisibleStrategyOutputs=function(){return true;};\n"
              + "\n".join(_function_source(html, n) for n in names)
              + "\nprocess.stdout.write(JSON.stringify({s:fanRangeSentence('Ende 2070',-7650000,7500000),"
              "l:fanEndLabelText(-7650000,'p10'),t:fanEndValueText(-7650000,1),m:fanEndValueText(7500000,1)}));")
    res = _node(script)
    gap = T.FAN_DEPLETED_GAP_TEXT.format(amount="CHF 7.65 Mio.")  # H-399 D10: wie die Endlabels (kompakt)
    assert res["t"] == gap
    assert res["l"] == f"{T.FAN_DEPLETED_SHORT_TEXT} · P10"
    assert res["s"].startswith("Ende 2070: 10-%-Wert Ihres Vermögens " + gap + "; 90-%-Wert ")
    for text in res.values():
        assert not re.search(r"[-−]\s?(CHF\s?)?\d", text), text


def test_strategy_pdf_end_value_table_uses_the_same_text():
    from services.pdf.components.sollist_vergleich import _fmt_chf_pair_row

    row = _fmt_chf_pair_row("Endwert P10", -765_000_000, 100_000_00, "CHF")
    texts = [p.getPlainText() for p in row]
    assert texts[1] == T.FAN_DEPLETED_GAP_TEXT.format(amount="CHF 7'650'000"), texts
    assert not any(re.search(r"[-−]\s?(CHF\s?)?\d", t) for t in texts), texts


# -------------------------------------------------------------------- N6

def test_fan_pill_estimate_reads_the_goal_list_rule():
    """N6: keine eigene «~»-Entscheidung in der Faecher-Pille (App und Reporting)."""
    app = (FRONTEND / "ares-main-12.js").read_text(encoding="utf-8")
    body = app[app.index("function fanGoalProbability("):]
    body = body[: body.index("\n}\n")]
    assert "goalSuccessIsEstimate(row)" in body and "goalSuccessProbability(row)" in body
    ts = (REPORTING / "lib" / "fanAnnotations.ts").read_text(encoding="utf-8")
    tsb = ts[ts.index("export function fanGoalProbability("):]
    tsb = tsb[: tsb.index("\n}\n")]
    assert "goalSuccessIsEstimate(row)" in tsb and "goalSuccessProbability(row)" in tsb


# -------------------------------------------------------------------- N3

def _cert_row(goal_id="g1", probability=0.76):
    return {"goal_id": goal_id, "label": "Einkommensbrücke", "evaluation_scope": "priority_funded",
            "probability": probability, "tau": 0.5, "status": "erreichbar", "lower_confidence_bound": 0.74,
            "effective_sample_size": 2000.0, "shortfall_p25_rappen": 5_000_000}


@pytest.mark.parametrize("summaries", [
    [],                                                        # Simulation ohne Zielmessung
    [{"goal_id": "anderes", "success_paths": 10, "sample_paths": 20}],  # goal_id fehlt
    [{"goal_id": "g1", "evaluation_status": "evaluated"}],     # Zeile ohne Zaehler
])
def test_certified_row_without_a_counted_measurement_is_not_assessable(summaries):
    """N3: mit Simulation, aber ohne gezaehlte Messung dieses Ziels -- nie die
    Optimierer-Zahl, sondern «nicht bewertbar» mit Grund (Kundentext)."""
    from services.goal_success_status import reevaluate_achievability

    out = reevaluate_achievability([_cert_row()], {"goal_summaries": summaries})[0]
    assert out["probability"] is None and out["status"] == "nicht_bewertbar"
    assert out["optimizer_probability"] == 0.76 and out["shortfall_p25_rappen"] is None
    assert out["reevaluation_unavailable_reason"] == "no_goal_measurement"
    assert out["status_reevaluation_note"] == T.GOAL_NOT_MEASURED_NOTE


def test_unmeasured_row_gets_no_substitute_number_in_the_app_payload():
    from services.portfolio_engine_payload import _merge_goal_analysis_with_monte_carlo

    mc = {"goal_summaries": [{"goal_id": "g1", "evaluation_status": "evaluated", "score": 50, "success_rate_pct": 64}],
          "start_year": 2027, "horizon_years": 30}
    row = _merge_goal_analysis_with_monte_carlo([{"goal_id": "g1", "label": "Ziel"}], mc, achievability=[_cert_row()])[0]
    assert row.get("success_probability") is None and row["status"] == "nicht_bewertbar"
    assert row["status_reevaluation_note"] == T.GOAL_NOT_MEASURED_NOTE


# -------------------------------------------------------------------- N7

def _stored_alloc(suggested=True):
    class _A:
        id = "ta"
    evidence = {"status": "not_found_reachable_locally", "revision_suggested": suggested}
    _A.goal_achievability_json = json.dumps([{**_cert_row(), "goal_revision": evidence}])
    return _A()


def test_revision_gate_reads_the_displayed_row(monkeypatch):
    """N7: der gespeicherte Screen schlaegt vor, die ANGEZEIGTE Zeile (Nachbewertung:
    «erreichbar») nicht -- das Gate folgt der Anzeige; ohne Simulation ebenso nicht."""
    import services.goal_revision_decision as grd
    import services.portfolio_engine_allocation_integrity as integrity
    from services.goal_success_status import reevaluate_achievability

    alloc = _stored_alloc()
    monkeypatch.setattr(integrity, "bound_goal_achievability_json", lambda a: a.goal_achievability_json)
    monkeypatch.setattr(integrity, "bound_shadow_optimization_json", lambda a: None)
    stored = json.loads(alloc.goal_achievability_json)
    assert grd.engine_evidence_for_goal(alloc, "g1")["revision_suggested"] is True
    reached = reevaluate_achievability(stored, {"goal_summaries": [
        {"goal_id": "g1", "evaluation_status": "evaluated", "success_paths": 19_000, "sample_paths": 20_000}]})
    assert reached[0]["status"] == "erreichbar"
    assert grd.displayed_engine_evidence_for_goal(alloc, "g1", reached)["revision_suggested"] is False
    locked = reevaluate_achievability(stored, None)
    assert grd.displayed_engine_evidence_for_goal(alloc, "g1", locked)["revision_suggested"] is False
    missed = reevaluate_achievability(stored, {"goal_summaries": [
        {"goal_id": "g1", "evaluation_status": "evaluated", "success_paths": 2_000, "sample_paths": 20_000}]})
    assert grd.displayed_engine_evidence_for_goal(alloc, "g1", missed)["revision_suggested"] is True


def test_revision_router_passes_the_displayed_rows():
    src = (ROOT / "ares-backend" / "routers" / "wealth.py").read_text(encoding="utf-8")
    assert "displayed_rows=displayed_goal_rows(db, mandate)" in src
    gate = (ROOT / "ares-backend" / "services" / "goal_revision_decision.py").read_text(encoding="utf-8")
    assert "evidence = displayed_engine_evidence_for_goal(allocation, str(goal.id), displayed_rows)" in gate


# ---------------------------------------------------------------- N9 / O1

def test_fx_lock_carries_a_customer_text_without_reason_code():
    from services.currency.fx_rates import FxBasisError

    detail = FxBasisError("CCX_FX_BASIS_MISSING", "Fuer USD liegt kein Kurs vor (MISSING)",
                          extra={"currencies": ["USD"]}).as_detail()
    assert detail["reason_code"] == "CCX_FX_BASIS_MISSING" and detail["channel"] == "fx_basis"
    assert detail["customer_text"] == T.fx_basis_blocked_text(["USD"])
    assert "CCX_" not in detail["customer_text"] and "USD" in detail["customer_text"]
    assert T.fx_basis_blocked_text(None).startswith("Die Prognose wird nicht ausgewiesen: Für mindestens eine Währung")


@NODE
def test_app_shows_the_lock_reason_not_not_yet_calculated():
    """O1: die App liest den Servertext der Sperre (user-messages.js) und zeigt ihn
    im Leerzustand statt «Soll-Allokation noch nicht berechnet … neu berechnen»."""
    um = (FRONTEND / "user-messages.js").read_text(encoding="utf-8")
    chart = (FRONTEND / "aa-chart.js").read_text(encoding="utf-8")
    from tests.test_goal_status_by_success_probability import _function_source

    text = T.fx_basis_blocked_text(["USD"])
    body = json.dumps({"detail": {"reason_code": "CCX_FX_BASIS_MISSING", "message": "Fuer USD (MISSING)",
                                  "channel": "fx_basis", "customer_text": text}})
    script = ("var window={};\n" + um + "\nvar aaChartEsc=function(s){return String(s);};\n"
              + _function_source(chart, "aaChartPendingHtml")
              + f"\nvar t=window.AresUserMessages.apiErrorText(409,{json.dumps(body)});"
              "process.stdout.write(JSON.stringify({t:t,h:aaChartPendingHtml({block:t,riskReady:true,baseText:'x'})}));")
    res = _node(script)
    assert res["t"] == text
    assert "Prognose gesperrt" in res["h"] and text in res["h"]
    assert "noch nicht berechnet" not in res["h"] and "neu berechnen" not in res["h"]
    main = (FRONTEND / "ares-main-12.js").read_text(encoding="utf-8")
    assert "strategyState.blockNotice=/^CCX_FX_BASIS/.test(e.reasonCode||'')?e.detail:null;" in main


# -------------------------------------------------------------------- O3

def test_loss_figures_carry_a_minus_in_every_channel_and_match_the_definition():
    from core.presentation_rounding import format_bps_loss_pct
    from services.pdf.components import static_texts

    assert format_bps_loss_pct(1_200) == "-12.0 %" and format_bps_loss_pct(0) == "0.0 %"
    definition = json.dumps(static_texts.__dict__.get("GLOSSARY", None) or "", ensure_ascii=False)
    src = (ROOT / "ares-backend" / "services" / "pdf" / "components" / "static_texts.py").read_text(encoding="utf-8")
    assert "beträgt der VaR -8 %" in src and "beträgt der VaR 8 %" not in src, definition[:0]  # H-399 D7: ASCII
    for rel in ("services/pdf/components/risiko_metriken.py", "services/pdf/documents/advisory_report.py"):
        text = (ROOT / "ares-backend" / rel).read_text(encoding="utf-8")
        assert re.search(r'"VaR 95 ?%", (?:na or )?format_bps_loss_pct\(', text), rel
    ts = (REPORTING / "pages" / "Ausgangslage.tsx").read_text(encoding="utf-8")
    assert "new Set(['VaR 95 %', 'Max Drawdown'])" in ts
    app = (FRONTEND / "ares-main-09.js").read_text(encoding="utf-8")
    assert "formatRiskLossBps(sim.var_95_bps)" in app and "formatRiskLossBps(sim.max_drawdown_bps)" in app


def test_strategy_risk_boxes_show_the_loss_with_a_minus():
    from services.pdf.components.risiko_metriken import make_risiko_metriken_section

    flow = make_risiko_metriken_section(expected_return_bps=400, median_cagr_bps=350, volatility_bps=900,
                                        max_drawdown_bps=2_100, var_95_bps=1_200)
    texts = []

    def walk(obj):
        if hasattr(obj, "getPlainText"):
            texts.append(obj.getPlainText())
        for attr in ("_cellvalues",):
            for row in getattr(obj, attr, []) or []:
                for cell in row:
                    for item in cell if isinstance(cell, (list, tuple)) else [cell]:
                        walk(item)
    for f in flow:
        walk(f)
    joined = " | ".join(texts)
    assert "-12.0 %" in joined and "-21.0 %" in joined, joined


# ------------------------------------------------------------- Mortalitaet

def test_household_share_uses_the_one_half_up_rule(monkeypatch):
    """0.285 * 100.0 ist in IEEE 28.499999999999996 -> frueher 28; die eine Regel
    rundet den exakten Wert 0.285 -> 29."""
    import services.mortality.horizon as hz

    monkeypatch.setattr(hz, "household_survival", lambda persons: [1.0, 0.285, 0.0049, 0.0])
    assert [hz._household_share_longer_pct([(1960, "m")], t) for t in (0, 1, 2, 3)] == [100, 29, 1, 0]
