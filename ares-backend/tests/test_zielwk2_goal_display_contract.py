"""zielwk2 (CIO 01.01.2027, Punkte 3, 4, 5, 7, 8): eine Quelle fuer Zielwert,
Ziel-Datum und Statusschwelle in allen Kanaelen.

- Rendite: «4.50 % p.a.» in Bericht, Anlagestrategie, App und Reporting.
- Zahlungsstrom: Ziel-Datum «2033–2042», Zielwert mit «Jahresbetrag».
- Status: EIN Schwellensatz (Zielniveau je Härtegrad aus der Zielkennzahl);
  keine Ampel 70/45 im Frontend; die Legende sagt, was ``goal_status_from_metric``
  tut (Grenzfaelle gegen die Statuskette).
- Frontend: keine Spiegelformel fuer Zielwert und Zeitmarke.
- Bericht S. 12: Zielwert-Zelle hoechstens zwei Zeilen.
"""
from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.goal_metric_contract import TAU_UNREACHABLE_PPM, goal_status_from_metric
from core.customer_terms import goal_date_text, goal_value_display, status_legend_for_rows as _legend
from core.presentation_rounding import goal_value_formatters


def status_legend_for_rows(rows):
    return _legend(list(rows), near_miss_ppm=TAU_UNREACHABLE_PPM)


def _display(row, *, return_bps=None):
    amount, percent = goal_value_formatters("CHF")
    return goal_value_display(row, amount=amount, percent=percent, return_bps=return_bps)

REPO = Path(__file__).resolve().parents[2]
FRONTEND = REPO / "ares-desktop" / "frontend"

# Werte der G5-Kunden (Stichtag 02.01.2027, Teuerung 150 bp)
_G5 = [
    dict(goal_id="a", label="Eigenmittel Ferienhaus 2028", goal_type="Einmalige_Ausgabe", hardness="hart",
         target_date="2028-09-30", target_amount_rappen=60_000_000, target_today_rappen=59_113_300,
         target_due_rappen=60_000_000, tau=0.8),
    dict(goal_id="b", label="Familienvermögen 2035", goal_type="Vermoegensziel", hardness="primär",
         target_date="2035-12-31", target_amount_rappen=971_881_479, target_today_rappen=850_000_000,
         target_due_rappen=971_881_479, tau=0.8),
    dict(goal_id="c", label="Einkommensbrücke Pension", goal_type="Pensionsausgabe", hardness="primär",
         target_date="2042-12-31", target_amount_rappen=19_681_979, target_today_rappen=18_000_000,
         target_due_rappen=19_681_979, payment_span_years=[2033, 2042], tau=0.8),
    dict(goal_id="d", label="Mindestrendite Beratungsvermögen", goal_type="Renditeziel", hardness="opportunistisch",
         target_date="2035-12-31", target_amount_rappen=0, target_return_bps=450, tau=0.5),
    dict(goal_id="e", label="Lebenshaltung Ruhestand", goal_type="Wiederkehrende_Ausgabe", hardness="opportunistisch",
         target_date="2045-12-31", target_amount_rappen=7_200_000, target_today_rappen=6_885_482,
         target_due_rappen=7_200_000, payment_span_years=[2030, 2039], tau=0.5),
]


def _norm(text: str) -> str:
    return text.replace("\u00a0", " ").replace("\u2019", "'")


# ── Punkt 3: Renditeziel in jedem Kanal gleich ─────────────────────────────

def test_return_target_is_one_text_in_every_backend_channel(monkeypatch):
    from services import advisory_report as report
    from services import portfolio_engine_allocation_integrity as integrity
    from services.pdf.documents.advisory_report import _goal_target_cell

    goal = dict(_G5[3])
    # Bericht (services.advisory_report -> PDF-Zelle)
    report._bind_goal_value_display(goal, SimpleNamespace(base_currency="CHF"))
    assert goal["target_value_text"] == "4.50 % p.a."
    assert _norm(_goal_target_cell(goal, "CHF")) == "4.50 % p.a."
    # App: Zeile mit der CHF-Vermoegensschwelle als target_amount_rappen
    monkeypatch.setattr(integrity, "bound_goal_shortfall_snapshot", lambda *_a, **_k: {})
    app_row = dict(goal_id="d", target_amount_rappen=493_400_800, target_return_bps=450)
    out = integrity.apply_goal_shortfall_snapshot(
        [app_row], SimpleNamespace(mandate=SimpleNamespace(base_currency="CHF")), None)
    assert out[0]["target_value_text"] == "4.50 % p.a."
    # Anlagestrategie (routers/pdf_reports): Snapshot-Eintrag ohne Betraege
    strategy = _display({"evaluation_status": "not_evaluated"}, return_bps=450)
    assert strategy["target_value_text"] == "4.50 % p.a."


def test_strategy_pdf_shows_return_target_instead_of_dash():
    from services.pdf.components.ziele_table import make_goal_shortfall_section
    from test_cio_3112_goal_value_and_marker import _flow_text

    entry = {"goal_id": "d", "evaluation_status": "not_evaluated", "not_evaluated_reason": "no_amount_target"}
    rows = [{"rank": 4, "label": "Mindestrendite", "goal_shortfall": entry,
             **_display(entry, return_bps=450)}]
    text = _norm(_flow_text(make_goal_shortfall_section(rows)))
    assert "4.50 % p.a." in text and "Zielwert" in text


# ── Punkt 4: Zahlungsstrom ─────────────────────────────────────────────────

def test_stream_date_and_annual_label_in_report_table():
    from services.pdf.documents.advisory_report import _goal_target_cell
    goal = dict(_G5[2])
    assert goal_date_text("31.12.2042", goal["payment_span_years"]) == "2033–2042"
    assert _norm(_goal_target_cell(goal, "CHF")) == "Jahresbetrag CHF 180'000 heute · CHF 196'820 fällig"
    assert goal_date_text("30.09.2028", _G5[0].get("payment_span_years")) == "30.09.2028"


# ── Punkt 5: ein Schwellensatz ─────────────────────────────────────────────

def test_status_legend_names_the_threshold_per_hardness():
    legend = status_legend_for_rows(_G5)
    assert legend == (
        "Status: «erreichbar», wenn die statistische Untergrenze der Erfolgswahrscheinlichkeit das "
        "Zielniveau erreicht (80 % für harte und primäre Ziele, 50 % für opportunistische Ziele); "
        "«knapp», wenn sie es verfehlt, die Erfolgswahrscheinlichkeit aber mindestens 50 % beträgt; "
        "sonst «nicht erreichbar»."
    )
    assert "ß" not in legend
    # Zielniveau aus der Zeile (auch ein abweichend erfasstes), nicht aus dem Haertegrad
    assert "90 % für primäre Ziele" in status_legend_for_rows([{"hardness": "primär", "tau_ppm": 900_000}])
    assert status_legend_for_rows([{"hardness": "hart"}]) is None


@pytest.mark.parametrize("tau_ppm", [800_000, 500_000])
def test_legend_matches_the_status_chain_at_the_edges(tau_ppm):
    """Was die Legende sagt, tut die Statuskette: Untergrenze = Zielniveau ->
    erreichbar; knapp genau ab TAU_UNREACHABLE_PPM (Erfolgs-Wkt.); darunter
    nicht erreichbar."""
    ok = dict(ess_x100=100_000, n_paths=2_500, outside_horizon=False)
    assert goal_status_from_metric(probability_ppm=tau_ppm + 50_000, lower_bound_ppm=tau_ppm, tau_ppm=tau_ppm, **ok) \
        == "erreichbar"
    assert goal_status_from_metric(probability_ppm=TAU_UNREACHABLE_PPM, lower_bound_ppm=tau_ppm - 1,
                                   tau_ppm=tau_ppm, **ok) == "knapp"
    assert goal_status_from_metric(probability_ppm=TAU_UNREACHABLE_PPM - 1, lower_bound_ppm=0,
                                   tau_ppm=tau_ppm, **ok) == "nicht_erreichbar"
    assert f"mindestens {TAU_UNREACHABLE_PPM // 10_000} %" in status_legend_for_rows(_G5)


def test_app_payload_rows_carry_the_same_legend():
    from services.portfolio_engine_payload import apply_m3_goal_status, stored_status_legend

    rows = [dict(g, goal_metric_payload_hash="h", evaluation_scope="priority_funded", status="knapp") for g in _G5]
    legend = stored_status_legend(rows)
    assert legend == status_legend_for_rows(_G5)
    out = apply_m3_goal_status([{"goal_id": "c"}], rows)
    assert out[0]["status_legend"] == legend
    # ohne Payload-Hash keine Legende (nicht bewertbar ist keine Schwelle)
    assert stored_status_legend([dict(_G5[0])]) is None


def test_frontend_has_no_second_threshold_set():
    from tests.monolith_source import read_monolith_bundle

    html = read_monolith_bundle()
    js = "".join((FRONTEND / name).read_text(encoding="utf-8")
                 for name in ("ares-main-09.js", "ares-main-12.js", "goal-analysis-integrity.js", "p5c-ui.js"))
    for text in (html, js):
        assert "70 % gut" not in text and "&ge; 70" not in text and "45&ndash;69" not in text
        assert "GOAL_AMPEL_LEGEND_TEXT" not in text and "GOAL_STRATEGY_LEVEL_TOOLTIP" not in text
    assert 'id="rv-main-goal-legend"' in html
    assert "legendEl.textContent=mainLegacy?'':String(main.status_legend||'')" in js
    goals_tsx = (FRONTEND / "reporting" / "src" / "pages" / "Goals.tsx").read_text(encoding="utf-8")
    assert "data.status_legend" in goals_tsx


# ── Punkt 7: keine Spiegelformel im Frontend ───────────────────────────────

def test_frontends_read_value_text_and_span_marks_from_payload():
    goals_tsx = (FRONTEND / "reporting" / "src" / "pages" / "Goals.tsx").read_text(encoding="utf-8")
    classification = (FRONTEND / "reporting" / "src" / "lib" / "goalClassification.ts").read_text(encoding="utf-8")
    main12 = (FRONTEND / "ares-main-12.js").read_text(encoding="utf-8")
    assert "function goalValueText" not in goals_tsx and "g.target_value_text" in goals_tsx
    assert "formatBpsAsPct(g.target_return_bps" not in goals_tsx
    assert "payment_span_mark" in classification and "time_axis[0]" not in classification
    assert "goal.target_value_text" in main12
    assert "formatRappen(goal.target_amount_rappen||0,mandateCurrency())+'</span></div>'" not in main12


def test_app_strategy_goal_list_shows_the_server_value_text_after_every_writer():
    """CIO 7 (G5-Befund 01.01.): die Strategie-Zielliste hatte drei Schreiber; der mit
    dem Zielwert (renderStrategySummary) wurde vom Wrapper in goal-review-runtime.js
    stets ueberschrieben -- in der App stand nie ein Zielwert. Jetzt EINE Vorlage
    (srGoalPriorityListHtml); der echte Wrapper laeuft hier nach dem Monolithen."""
    import json as _json
    import shutil
    import subprocess

    from tests.livetest_monolith_js import FAKE_DOM, extract_function, html
    from tests.monolith_source import FRONTEND_DIR, rounding_module_source

    if shutil.which("node") is None:
        pytest.skip("node not available")
    src = html()
    runtime = (FRONTEND_DIR / "goal-review-runtime.js").read_text(encoding="utf-8")
    assert src.count("getElementById('sr-goal-priority-list')") == 2  # renderStrategySummary, renderSrApiSummary
    assert "sr-goal-priority-list" not in runtime
    main = "\n".join(extract_function(src, n) for n in ("srGoalPriorityListHtml", "renderStrategySummary", "fmtProb"))  # mcq4: fmtProb
    rows = [{"rank": 1, "label": "Ferienhaus", "target_value_text": "CHF 584'609 heute \u00b7 CHF 600'000 f\u00e4llig"},
            {"rank": 4, "label": "Mindestrendite", "target_value_text": "4.50 % p.a."}]
    script = (
        rounding_module_source() + FAKE_DOM +
        "document.addEventListener=function(){};var cm=function(){};"
        "function goalSuccessPct(){return 60;}function goalStatusView(){return {tone:'t',label:'knapp',bg:'b'};}"
        "function goalSuccessIsEstimate(){return false;}function goalSuccessProbability(){return 0.6;}var GOAL_SUCCESS_PROBABILITY_TOOLTIP='',GOAL_SUCCESS_ESTIMATE_HINT='';"
        "function fmtProbPct(v){return String(v)+' %';}function assetClassCssVar(){return 'var(--x)';}"
        "function goalSuccessSummary(){return {scored:0};}"
        + "".join("function %s(){return null;}" % n for n in (
            "currentPersistedRiskForMandate", "getActiveMandateId", "simulationPayload", "strategyMedianProjectionRappen",
            "renderSimulationHorizonInfo", "aresWealthShareText", "setGoalSuccessTile", "goalSuccessSubText",
            "goalSuccessTileText")) + "\n"
        + main + "\n" + runtime + "\n"
        "var strategyState={allocation:{buckets:[],goal_analysis:" + _json.dumps(rows) + "}};"
        "renderStrategySummary();"
        "process.stdout.write(JSON.stringify(document.getElementById('sr-goal-priority-list').innerHTML));"
    )
    proc = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    out = _json.loads(proc.stdout)
    assert "CHF 584'609 heute \u00b7 CHF 600'000 f\u00e4llig" in out and "4.50 % p.a." in out
    assert out.count('data-goal-value="1"') == 2 and "RANG 4" in out and "knapp" in out


def test_span_marks_are_the_pdf_lanes():
    """Reporting-App und Bericht-PDF: dieselben Spalten und Bahnen."""
    from core.goal_fan_marks import fan_marks, goal_span_marks
    from services.pdf.components.mc_paths_chart import _goal_rows

    axis = [str(2027 + i) for i in range(20)]
    goals = [dict(_G5[2]), dict(_G5[4]), dict(goal_id="x", payment_span_years=[2044, 2046])]
    marks = goal_span_marks(goals, axis)
    # 2033-2042 -> Spalten 7-16; 2030-2039 -> 4-13 (ueberlappt, zweite Bahn); 2044-46 -> 18-19 (Bahn 0)
    assert marks == {"e": {"first": 4, "last": 13, "lane": 0}, "c": {"first": 7, "last": 16, "lane": 1},
                     "x": {"first": 18, "last": 19, "lane": 0}}
    rows = _goal_rows([{"goal_id": g["goal_id"], "t_index": 1} for g in goals],
                      {g["goal_id"]: g for g in goals}, 1e12, "CHF", time_axis=axis)
    assert {r["goal"]["goal_id"]: (r["span"][0], r["span"][1], r["lane"]) for r in rows} == {
        k: (v["first"], v["last"], v["lane"]) for k, v in marks.items()}


def test_fan_column_for_the_app_is_the_pdf_column():
    """fan_t_index (Reporting-App) = t_index von classify_goals (Bericht-PDF)."""
    from core.goal_fan_marks import fan_marks
    from services.pdf.components.goal_classification import classify_goals

    axis = [str(2027 + i) for i in range(12)]
    paths = {"time_axis": axis, "p5": [1.0] * 12, "p50": [2.0] * 12, "p75": [3.0] * 12}
    goals = [dict(goal_id=k, target_date=d, target_amount_rappen=a) for k, d, a in (
        ("in", "2030-09-30", 100), ("first", "2027-01-02", 100), ("last", "2037-12-31", 100),
        ("beyond", "2038-06-30", 100), ("past", "2026-12-31", 100), ("noamount", "2030-01-01", 0),
        ("nodate", "", 100))]
    marks = fan_marks(goals, axis)
    pdf = {c["goal_id"]: c["t_index"] for c in classify_goals(goals, paths)}
    assert {k: v["fan_t_index"] for k, v in marks.items()} == pdf
    assert pdf == {"in": 4, "first": 1, "last": 11, "beyond": None, "past": None, "noamount": None, "nodate": None}


def test_report_payload_carries_fan_marks():
    from services import advisory_report as report

    axis = [str(2027 + i) for i in range(20)]
    goals = [dict(g) for g in _G5]
    report._bind_span_marks(goals, {"time_axis": axis})
    by_id = {g["goal_id"]: g for g in goals}
    assert by_id["a"]["fan_t_index"] == 2 and by_id["a"]["payment_span_mark"] is None
    assert by_id["c"]["payment_span_mark"] == {"first": 7, "last": 16, "lane": 1}
    assert by_id["d"]["fan_t_index"] is None  # Renditeziel ohne Betrag: kein Marker


# ── Punkt 8: Bericht S. 12, hoechstens zwei Zeilen ──────────────────────────

def test_report_goal_value_cells_have_at_most_two_lines():
    from reportlab.platypus import Paragraph

    from services import advisory_report as report
    from services.pdf.components.advisory_palette import make_advisory_styles
    from services.pdf.documents.advisory_report import _goals_table
    from test_h318c_prognose_fixes import _lines

    goals = []
    for goal in _G5:
        row = dict(goal, status="knapp", probability_bps=7_565, goal_shortfall=None)
        report._bind_goal_value_display(row, SimpleNamespace(base_currency="CHF"))
        goals.append(row)
    table = _goals_table(goals, make_advisory_styles())
    pad = table._cellStyles[1][0].leftPadding + table._cellStyles[1][0].rightPadding
    for row in table._cellvalues[1:]:
        cell = row[2]
        assert isinstance(cell, Paragraph)
        lines = _lines(cell, table._colWidths[2] - pad)
        assert len(lines) <= 2, lines
        assert re.sub(r"\s+", " ", _norm(" ".join(lines))) == _norm(cell.getPlainText())
