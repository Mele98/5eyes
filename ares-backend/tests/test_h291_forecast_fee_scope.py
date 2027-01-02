"""H-291 §4 (Codex): «Eine Prognose ohne Gebühren darf nicht als Nettoergebnis erscheinen.»

Befund (H-290/H-291): Simulation (Endwerte, Median-Rendite, Erfolgs-
wahrscheinlichkeit) und Zielbewertung rechnen mit den Renditen der
Kapitalmarktannahmen -- ohne Mandats-/Beratungsgebuehren und ohne Produkt-
kosten (TER). Die erwartete Rendite p.a. ist vor TER und vor Gebuehren
(R-00c: keine Produktauswahl gebunden, TER nie abgezogen). Der
Kundenkanal schwieg dazu oder behauptete das Gegenteil:

* PDF-Erlaeuterungen: «Median Rendite CAGR … nach Gebühren», «Erwartete
  Rendite … nach Gebühren»;
* App A/B-Vergleich: «Expected Return (netto)»;
* Anlagestrategie-, Beratungsbericht-, Depotcheck-PDF und App-Prognose ohne
  Hinweis auf die Kostenbasis.

Vertrag: jede dieser Stellen weist die Kostenbasis sichtbar aus (echte
Umlaute), nirgends «netto»/«nach Gebühren» fuer eine Prognose. Keine
Rechenaenderung (Engine/Goldens unberuehrt). Erwartete Texte stehen hier als
Literal, damit der Test ohne Fix an der Aussage rot wird, nicht am Import.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from datetime import date
from io import BytesIO
from pathlib import Path

import pytest
from pypdf import PdfReader
from reportlab.lib.pagesizes import A4
from reportlab.platypus import SimpleDocTemplate

REPO_ROOT = Path(__file__).resolve().parents[2]
FRONTEND = REPO_ROOT / "ares-desktop" / "frontend"

FORECAST_NOTE = (
    "Kosten in der Prognose: Mandatsgebühren und Produktkosten (TER) "
    "sind in Simulation, Endwerten und Erfolgswahrscheinlichkeit nicht abgezogen. "
    "Die Werte sind kein Ergebnis nach Abzug aller Kosten."
)
GENERIC_NOTE = (
    "Mandatsgebühren sind nicht abgezogen; die Werte sind kein "
    "Ergebnis nach Abzug aller Kosten."
)


def _flat(text: str) -> str:
    return " ".join(text.split())


def _pdf_text(pdf_bytes: bytes) -> str:
    return _flat(" ".join(page.extract_text() or "" for page in PdfReader(BytesIO(pdf_bytes)).pages))


def _flowables_text(flowables) -> str:
    buffer = BytesIO()
    SimpleDocTemplate(buffer, pagesize=A4).build(list(flowables))
    return _pdf_text(buffer.getvalue())


# ── PDF: Kennzahlen-Erlaeuterungen ────────────────────────────────────────────

def test_metric_explanations_do_not_claim_net_of_fees():
    from services.pdf.components.static_texts import KENNZAHLEN_DEFINITIONS

    definitions = {label: _flat(text) for label, text in KENNZAHLEN_DEFINITIONS}
    for label in ("Median Rendite CAGR", "Erwartete Rendite"):
        assert "nach Gebühren" not in definitions[label], label
    assert "vor Mandatsgebühren und vor Produktkosten (TER" in definitions["Erwartete Rendite"]  # H-327 P2-4: ein Begriff
    # R-00c (H-307 Q2): die Simulation (CAGR) ist nach den Mandatsgebuehren der
    # Vereinbarung; ohne Vereinbarung brutto -- beides steht beim Ergebnis.
    assert (
        "nach Mandatsgebühren (Herkunft nicht dokumentiert; Kostenbasis beim Ergebnis), "
        "vor Produktkosten (TER)"
    ) in definitions["Median Rendite CAGR"]
    assert "vor Produktkosten (TER)" in definitions["Median Rendite CAGR"]
    # R-00c: die TER wird nie abgezogen (keine Produktauswahl gebunden).
    assert "vor Produktkosten (TER, keine Produktauswahl gebunden)" in definitions["Erwartete Rendite"]


# ── PDF: Anlagestrategie ──────────────────────────────────────────────────────

def _strategy_pdf_text() -> str:
    from services.pdf.base import AnlagestrategieData, PDFContext
    from services.pdf.reportlab_renderer import ReportLabRenderer

    ctx = PDFContext(
        mandate_name="Hans Muster", advisor_name="Anna Berater", advisor_org="Muster Partner AG",
        report_date=date(2026, 12, 20), audit_hash="abc123def456789012345678", locale="de-CH",
    )
    data = AnlagestrategieData(
        target_allocation_bps={"equities": 6000, "bonds": 3000, "real_estate": 500,
                               "alternatives": 0, "liquidity": 500},
        cma_expected_return_bps=485, cma_expected_vol_bps=1120, horizon_years=10,
        risk_profile_label="Wachstumsorientiert", risk_score_x10=75,
        mandate_number="M-100001", advisory_wealth_rappen=1_000_000_00,
        median_cagr_bps=650, max_drawdown_bps=1800, var_95_bps=900,
        target_median_end_rappen=250_000_00, target_p90_end_rappen=320_000_00,
        target_p10_end_rappen=190_000_00, current_median_end_rappen=210_000_00,
        current_p90_end_rappen=260_000_00, current_p10_end_rappen=170_000_00,
        current_annualized_return_p50_bps=420, target_volatility_1y_bps=1200,
        current_volatility_1y_bps=900,
    )
    return _pdf_text(ReportLabRenderer().render_anlagestrategie(ctx, data))


def test_strategy_pdf_states_cost_basis_of_forecast():
    text = _strategy_pdf_text()
    assert FORECAST_NOTE in text
    # Kachel «Erwartete Rendite»: vor TER und Gebuehren (R-00c).
    assert "vor TER und Gebühren" in text


# ── PDF: Beratungsbericht ─────────────────────────────────────────────────────

def test_advisory_report_key_metrics_and_goals_state_cost_basis():
    from services.pdf.components.advisory_palette import make_advisory_styles
    from services.pdf.documents.advisory_report import (
        _build_ausgangslage_flowables,
        _build_goals_flowables,
    )

    styles = make_advisory_styles()
    key = _flowables_text(_build_ausgangslage_flowables(
        {"client_info": {"referenzwaehrung": "CHF"}, "wealth_summary": {},
         "key_metrics": {"zielerreichung_bps": 8200, "exp_return_bps": 450}},
        styles,
    ))
    assert FORECAST_NOTE in key

    goals = _flowables_text(_build_goals_flowables(
        {"goals": [{"goal_id": "g-1", "label": "Hauskauf", "goal_type": "Einmalige_Ausgabe",
                    "target_amount_rappen": 500_000_00, "probability_bps": 8200,
                    "status": "erreichbar"}]},
        styles,
    ))
    assert FORECAST_NOTE in goals


# ── PDF: Depotcheck ───────────────────────────────────────────────────────────

def test_depotcheck_risk_kpis_state_cost_basis():
    from services.pdf.base import DepotCheckData, PDFContext
    from services.pdf.reportlab_renderer import ReportLabRenderer

    ctx = PDFContext(
        mandate_name="Muster Mandat", advisor_name="Anna Beratung",
        advisor_org="Beratungshaus", report_date=date(2026, 12, 20), audit_hash="dca-test",
    )
    pdf = ReportLabRenderer().render_depotcheck(ctx, DepotCheckData(
        mandate_number="M-DCA",
        risk_metrics={"expected_return_bps": 450, "expected_vol_bps": 900, "horizon_years": 10},
        cost_disclosure={"data_pending": True, "note": "Daten ausstehend."},
        performance={"data_pending": True, "note": "Daten ausstehend."},
    ))
    assert GENERIC_NOTE in _pdf_text(pdf)


# ── App ───────────────────────────────────────────────────────────────────────

def test_app_ab_comparison_no_longer_labels_expected_return_net():
    source = (FRONTEND / "ares-main-12.js").read_text(encoding="utf-8")
    assert "abMetricBox('Expected Return (netto)'" not in source
    assert "abMetricBox('Erw. Rendite (vor TER)'" in source
    # Keine Prognose-Kachel mehr mit «netto» im Etikett.
    assert not re.search(r"abMetricBox\('[^']*netto", source, re.IGNORECASE)


_HARNESS = r"""
var DOM={};
function mk(id,parent){var n={id:id,attrs:{},style:{},textContent:'',innerHTML:'',parentNode:parent||null,children:[],
  setAttribute:function(k,v){this.attrs[k]=v;},
  insertBefore:function(node,ref){node.parentNode=this;var i=ref?this.children.indexOf(ref):-1;
    if(i<0){this.children.push(node);}else{this.children.splice(i,0,node);} if(node.id)DOM[node.id]=node;}};
  if(parent)parent.children.push(n); if(id)DOM[id]=n; return n;}
var card=mk('card'); var table=mk('', card); var tbody=mk('', table); var tr=mk('', tbody); var td=mk('aa-proj-median', tr);
table.nextSibling=null;
var box=mk('box'); var row=mk('', box); var span=mk('', row); var strong=mk('ub-cagr-ist', span);
var sollist=mk('aa-goal-sollist');
var document={readyState:'complete',getElementById:function(id){return DOM[id]||null;},createElement:function(){return mk('');}};
function escapeHtml(v){return String(v==null?'':v).replace(/&/g,'&amp;').replace(/</g,'&lt;');}
function fmtProbPct(v){return String(v)+' %';}
function fmtProb(p){return p==null?'\u2014':String(Math.round(p*100))+' %';}
function formatRappen(v){return String(v);}
function goalStatusView(){return {tone:'var(--n6)'};}
function goalAmpelLegendHtml(){return '';}
var GOAL_SUCCESS_PROBABILITY_TOOLTIP='Erfolgswahrscheinlichkeit';
"""


def _run_node(script: str) -> dict:
    if shutil.which("node") is None:
        pytest.skip("node binary not available")
    code = (_HARNESS + (FRONTEND / "goal-analysis-integrity.js").read_text(encoding="utf-8")
            + "\n" + script)
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as handle:
        handle.write(code)
        path = handle.name
    try:
        done = subprocess.run(["node", path], capture_output=True, text=True, encoding="utf-8", timeout=60)
    finally:
        Path(path).unlink(missing_ok=True)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_app_forecast_and_goal_tables_state_cost_basis():
    out = _run_node(r"""
renderGoalAchievementSollIst({
  goal_analysis:[{goal_id:'g1',label:'Hauskauf',path_success_rate_pct:82,median_achievement_pct:90,pessimistic_shortfall_rappen:0}],
  current_goal_analysis:[{goal_id:'g1',path_success_rate_pct:60}]
});
var projectionLoaded=(DOM['aa-fee-scope-projection']||{}).textContent||null;
renderGoalAchievementSollIst(null); // idempotent: kein zweiter Hinweis
var notes=card.children.filter(function(n){return n.attrs['data-fee-scope']==='1';});
console.log(JSON.stringify({
  projection:projectionLoaded,
  projectionAfterReset:(DOM['aa-fee-scope-projection']||{}).textContent,
  projectionHiddenAfterReset:(DOM['aa-fee-scope-projection']||{style:{}}).style.display==='none',
  projectionAfterTable:card.children.indexOf(DOM['aa-fee-scope-projection'])===card.children.indexOf(table)+1,
  projectionCount:notes.length,
  expected:(DOM['ub-fee-scope']||{}).textContent||null,
  expectedInBox:box.children.indexOf(DOM['ub-fee-scope'])===box.children.indexOf(row)+1,
  goals:sollist.innerHTML
}));
""")
    assert out["projection"] == FORECAST_NOTE
    # H-331 N10: ohne Lauf (Mandatswechsel, Seitenaufbau) kein Bruttotext.
    assert out["projectionAfterReset"] == ""
    assert out["projectionHiddenAfterReset"] is True
    assert out["projectionAfterTable"] is True
    assert out["projectionCount"] == 1
    assert out["expected"] == GENERIC_NOTE
    assert out["expectedInBox"] is True
    # renderGoalAchievementSollIst(null) leert die Zieltabelle -> den Hinweis
    # pruefen wir am gefuellten Zustand:
    filled = _run_node(r"""
renderGoalAchievementSollIst({
  goal_analysis:[{goal_id:'g1',label:'Hauskauf',path_success_rate_pct:82}],
  current_goal_analysis:[{goal_id:'g1',path_success_rate_pct:60}]
});
console.log(JSON.stringify({goals:sollist.innerHTML}));
""")
    assert FORECAST_NOTE in filled["goals"]


def test_fee_scope_anchors_exist_in_the_app_page():
    """#1107 x #1091: die Hinweise haengen an statischen Ankern der Seite. Faellt ein
    Anker weg (H-292 entfernte die Zeile optimierte Renditen im Cashflow-Schritt),
    erschiene der Gebuehrenhinweis still nicht mehr."""
    js = (FRONTEND / "goal-analysis-integrity.js").read_text(encoding="utf-8")
    block = js[js.index("var FORECAST_FEE_SCOPE_PLACEMENTS="):]
    block = block[: block.index("];")]
    anchors = re.findall(r"\[\s*'([^']+)'\s*,\s*\d+", block)
    assert anchors, block
    from monolith_source import read_monolith_bundle

    page = read_monolith_bundle()
    for anchor in anchors:
        assert f'id="{anchor}"' in page, anchor


def test_backend_and_app_use_the_same_wording():
    from core.fee_agreement import FEE_SCOPE_NOTE, FORECAST_FEE_SCOPE_NOTE

    assert FORECAST_FEE_SCOPE_NOTE == FORECAST_NOTE
    assert FEE_SCOPE_NOTE == GENERIC_NOTE
    module = (FRONTEND / "goal-analysis-integrity.js").read_text(encoding="utf-8")
    assert f"var FORECAST_FEE_SCOPE_NOTE='{FORECAST_NOTE}';" in module
    assert f"var FEE_SCOPE_NOTE='{GENERIC_NOTE}';" in module


def test_app_shows_no_gross_forecast_note_before_a_run_is_loaded():
    """H-331 N10: beim Seitenaufbau (DOMContentLoaded) ist noch kein Lauf geladen;
    der Prognose-Hinweis bleibt leer, statt kurz den Bruttotext zu zeigen. Der
    Hinweis zur IST-Rendite haengt an keinem Lauf und bleibt."""
    code = _HARNESS.replace("readyState:'complete'", "readyState:'loading',"
                            "addEventListener:function(n,f){if(n==='DOMContentLoaded')window_ready=f;}")
    script = r"""
window_ready();
console.log(JSON.stringify({
  projection:(DOM['aa-fee-scope-projection']||{}).textContent,
  hidden:(DOM['aa-fee-scope-projection']||{style:{}}).style.display==='none',
  generic:(DOM['ub-fee-scope']||{}).textContent||null
}));
"""
    if shutil.which("node") is None:
        pytest.skip("node binary not available")
    source = "var window_ready=null;" + code + (FRONTEND / "goal-analysis-integrity.js").read_text(encoding="utf-8") + "\n" + script
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as handle:
        handle.write(source)
        path = handle.name
    try:
        done = subprocess.run(["node", path], capture_output=True, text=True, encoding="utf-8", timeout=60)
    finally:
        Path(path).unlink(missing_ok=True)
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout.strip().splitlines()[-1])
    assert out["projection"] == ""
    assert out["hidden"] is True
    assert out["generic"] == GENERIC_NOTE
