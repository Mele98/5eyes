"""A-7 Auflage (Codex H-291, #1050): Hinweis zur Bewertungsbasis im Kundenkanal.

Codex: «evaluation_note für Ausgabenziel mit Gesamtvermögensbezug vorhanden.
Abnahmebedingung: Hinweis auch im tatsächlich konsumierten Kundenkanal
ausgeben, nicht nur im Payload.»

Vorher stand EXPENSE_GOAL_ADVISORY_BASIS_NOTE nur an der Zielzeile der
Simulation (goal_analysis[].evaluation_note). Der Beratungsbericht (Sektion 11,
Zieltabelle mit Erfolgswahrscheinlichkeit) liest die Optimizer-Zeilen und
kannte den Hinweis nicht; die App-Tabelle «Erfolgswahrscheinlichkeit je Ziel —
SOLL vs IST» zeigte nur das Label.

Vertrag: dieselbe Regel (expense_goal_advisory_basis_note) speist Simulation,
Bericht und PDF; die App zeigt den Hinweis in der Zeile. Ziele mit
Beratungsbezug und Vermoegensziele tragen ihn nicht. Zahlen unveraendert.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from io import BytesIO
from pathlib import Path

import pytest
from pypdf import PdfReader
from reportlab.lib.pagesizes import A4
from reportlab.platypus import SimpleDocTemplate

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from test_a6_wealth_goal_priority_scope import _goal  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]
MODULE = REPO_ROOT / "ares-desktop" / "frontend" / "goal-analysis-integrity.js"

# Erwarteter Kundentext als Literal (Wortlaut aus #1050, ec8208b8).
NOTE = (
    "Ausgabenziel: bewertet auf dem Beratungsvermögen, nicht auf dem Gesamtvermögen. "
    "Vermögen ausserhalb des Beratungsportfolios deckt diese Ausgabe in der Rechnung nicht."
)


def _total_expense():
    return _goal("haus", "Einmalige_Ausgabe", rank=1, amount=600_000_00,
                 target_date="2028-06-30", scope="Gesamtvermögen")


def _advisory_expense():
    return _goal("auto", "Einmalige_Ausgabe", rank=2, amount=50_000_00, target_date="2027-06-30")


def _total_wealth_goal():
    return _goal("familie", "Vermögensziel", rank=3, wealth=500_000_00,
                 target_date="2035-12-31", scope="Gesamtvermögen")


def _report_goals(monkeypatch) -> list[dict]:
    """Sektion 11 des Beratungsberichts aus Optimizer-Zeilen + Zielstammdaten
    (DB-Zugriffe ersetzt; die Zeilenbildung selbst ist Produktcode)."""
    import services.advisory_report as ar

    metas = [_total_expense(), _advisory_expense(), _total_wealth_goal()]
    rows = [
        {"goal_id": g.id, "label": g.label, "probability": 0.8, "status": "erreichbar",
         "hardness": "primaer", "evaluation_scope": "priority_funded"}
        for g in metas
    ]
    monkeypatch.setattr(ar, "_cached_current_ta", lambda db, mandate: object())
    monkeypatch.setattr(ar, "_load_goal_achievability_view", lambda ta, monte_carlo=None: (rows, None))
    monkeypatch.setattr(ar, "_cached_active_goals", lambda db, mandate: metas)
    monkeypatch.setattr(ar, "_compute_goal_achievement_score", lambda db, mandate: 0.8)  # mcq4: exakter Wert
    monkeypatch.setattr(ar, "_goal_section_staleness", lambda db, mandate: {"target_allocation_stale": False})
    monkeypatch.setattr(ar, "_build_monte_carlo_paths_section", lambda db, mandate: {}, raising=False)
    # mcq2 (A1): Zielzeilen lesen die Strategie-Simulation des Faechers; hier keine.
    monkeypatch.setattr(ar, "_report_strategy_monte_carlo", lambda db, mandate: None)
    return ar._build_goal_based_investing(None, object())["goals"]


def test_report_goal_rows_carry_the_basis_note(monkeypatch):
    goals = {g["goal_id"]: g for g in _report_goals(monkeypatch)}

    assert goals["haus"]["evaluation_note"] == NOTE
    assert goals["auto"]["evaluation_note"] is None
    assert goals["familie"]["evaluation_note"] is None


def test_advisory_report_pdf_prints_the_basis_note(monkeypatch):
    from services.pdf.components.advisory_palette import make_advisory_styles
    from services.pdf.documents.advisory_report import _build_goals_flowables

    goals = _report_goals(monkeypatch)
    buffer = BytesIO()
    SimpleDocTemplate(buffer, pagesize=A4).build(
        _build_goals_flowables({"goals": goals}, make_advisory_styles())
    )
    text = " ".join(
        " ".join(page.extract_text() or "" for page in PdfReader(BytesIO(buffer.getvalue())).pages).split()
    )
    assert f"haus: {NOTE}" in text
    assert text.count("bewertet auf dem Beratungsvermögen") == 1


def test_simulation_row_and_report_use_one_rule():
    from services.portfolio_engine_mc_simulation import (
        EXPENSE_GOAL_ADVISORY_BASIS_NOTE,
        expense_goal_advisory_basis_note,
    )

    assert EXPENSE_GOAL_ADVISORY_BASIS_NOTE == NOTE
    assert expense_goal_advisory_basis_note(_total_expense()) == NOTE
    assert expense_goal_advisory_basis_note(_advisory_expense()) is None
    assert expense_goal_advisory_basis_note(_total_wealth_goal()) is None


_HARNESS = r"""
var DOM={};
function mk(id){return {id:id,innerHTML:'',style:{},dataset:{},attrs:{},textContent:'',
  setAttribute:function(k,v){this.attrs[k]=v;},parentNode:null};}
DOM['aa-goal-sollist']=mk('aa-goal-sollist');
var document={readyState:'complete',getElementById:function(id){return DOM[id]||null;},createElement:function(){return mk('');}};
function escapeHtml(v){return String(v==null?'':v).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');}
function fmtProbPct(v){return String(v)+' %';}
function fmtProb(p){return p==null?'\u2014':String(Math.round(p*100))+' %';}
function formatRappen(v){return String(v);}
function goalStatusView(){return {tone:'var(--n6)'};}
function goalAmpelLegendHtml(){return '';}
var GOAL_SUCCESS_PROBABILITY_TOOLTIP='Erfolgswahrscheinlichkeit';
"""


def test_app_goal_table_shows_the_basis_note():
    if shutil.which("node") is None:
        pytest.skip("node binary not available")
    script = _HARNESS + MODULE.read_text(encoding="utf-8") + "\n" + r"""
renderGoalAchievementSollIst({
  goal_analysis:[
    {goal_id:'haus',label:'Haus',path_success_rate_pct:0,evaluation_note:NOTE},
    {goal_id:'auto',label:'Auto',path_success_rate_pct:90,evaluation_note:null}
  ],
  current_goal_analysis:[{goal_id:'haus',path_success_rate_pct:0},{goal_id:'auto',path_success_rate_pct:80}]
});
console.log(JSON.stringify({html:DOM['aa-goal-sollist'].innerHTML}));
""".replace("NOTE", json.dumps(NOTE))
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as handle:
        handle.write(script)
        path = handle.name
    try:
        done = subprocess.run(["node", path], capture_output=True, text=True, encoding="utf-8", timeout=60)
    finally:
        Path(path).unlink(missing_ok=True)
    assert done.returncode == 0, done.stderr
    html = json.loads(done.stdout.strip().splitlines()[-1])["html"]
    assert NOTE in html
    assert html.count('data-evaluation-note="1"') == 1
