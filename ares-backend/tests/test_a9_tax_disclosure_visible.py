"""A-9 (H-283): Steuerbasis der Pfadsimulation fuer Berater und Kunde sichtbar.

Seit A-4 verstehen sich Erfolgsquoten, Deckungsgrad, Faecher und Verzehr bei
einem Mandat mit Steuersitz nach der modellierten Vermoegenssteuer; der Text
dazu (``reporting.tax_disclosure`` der Modellbasis) stand nur in der
Modellbasis und war nirgends sichtbar. Jetzt steht er beim Faecher und bei
der Zielerreichung -- in der App (``ist-projection-gate.js``), im
Beratungsbericht (Web) und im Beratungs-PDF. Ohne Steuervertrag bleibt alles
wie bisher (kein Schluessel, kein Element, keine Zeile).
"""
from __future__ import annotations

import sys
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from test_report_failure_event_distribution import _texts  # noqa: E402

from services.monte_carlo_paths import report_fan_from_artifact, report_tax_disclosure  # noqa: E402
from tests.monolith_source import FRONTEND_DIR  # noqa: E402

DISCLOSURE = (
    "Erfolgsquoten, Deckungsgrad, Vermögensfächer und Verzehr der Pfadsimulation verstehen sich nach der "
    "modellierten Vermögenssteuer (CH-ZH, 0.35 % p. a.): sie wird jedes Jahr nach der Wertentwicklung auf dem "
    "positiven Vermögen des jeweiligen Pfads abgezogen."
)


def _payload(*, disclosure: str | None) -> dict:
    years = list(range(2026, 2037))
    series = {
        f"target_{q}_series_rappen": [100_000_000 + step * i * 1_000_000 for i in range(len(years))]
        for q, step in (("p5", -2), ("p10", -1), ("p25", 0), ("p50", 1), ("p75", 2), ("p90", 3))
    }
    basis = {"basis_id": "implementation_projection_v2", "tax_basis": "configured_cashflows"}
    if disclosure is not None:
        basis |= {"tax_basis": "per_path_rate_CHTaxRegime", "tax_disclosure": disclosure}
    return {
        "external_reserve_rappen": 0,
        "monte_carlo": {"year_labels": years, "simulations": 500, "seed": 7, "horizon_years": 10,
                        "model_basis": basis, **series},
    }


def test_report_fan_carries_the_tax_disclosure_of_its_model_basis():
    fan = report_fan_from_artifact(_payload(disclosure=DISCLOSURE))
    assert fan["tax_disclosure"] == DISCLOSURE
    assert "tax_disclosure" not in report_fan_from_artifact(_payload(disclosure=None))
    assert report_tax_disclosure({"model_basis": {"tax_disclosure": "  "}}) == {}
    assert report_tax_disclosure({}) == {}
    # Die Offenlegung aendert den Paritaets-Hash des Faechers nicht.
    assert fan["artifact_hash"] == report_fan_from_artifact(_payload(disclosure=None))["artifact_hash"]


def _pdf_text(fan: dict, goals: list | None = None) -> str:
    from services.pdf.documents.advisory_report import _build_goals_flowables, make_advisory_styles

    gbi = {"goal_achievement_score_bps": None, "goals": goals or [], "monte_carlo_paths": fan, "plan_solvency": None}
    return _texts(_build_goals_flowables(gbi, make_advisory_styles()))


def test_advisory_pdf_prints_the_tax_basis_next_to_the_fan():
    fan = report_fan_from_artifact(_payload(disclosure=DISCLOSURE)) | {"amount_currency": "CHF"}
    text = _pdf_text(fan)
    assert "Steuerbasis: " + DISCLOSURE in text
    assert "Vermögenssteuer" in text and "Vermoegenssteuer" not in text


def test_advisory_pdf_without_tax_contract_prints_no_tax_line():
    fan = report_fan_from_artifact(_payload(disclosure=None)) | {"amount_currency": "CHF"}
    assert "Steuerbasis" not in _pdf_text(fan)


def test_advisory_pdf_hides_the_tax_line_without_fan_and_goals():
    """Ausgeblendete Projektion (kein Faecher, keine Ziele): keine lose Steuerzeile."""
    pending = {"data_pending": True, "note": "Strategie neu berechnen", "tax_disclosure": DISCLOSURE}
    assert "Steuerbasis" not in _pdf_text(pending)


# ---------------------------------------------------------------------------
# App: Hinweis beim Faecher und bei der Zielerreichung
# ---------------------------------------------------------------------------

_DOM = r"""
function mkEl(id){return {id:id,children:[],style:{},attrs:{},textContent:'',className:'',parentNode:null,nextSibling:null,
  setAttribute:function(k,v){this.attrs[k]=v;},
  insertBefore:function(el,ref){el.parentNode=this;this.children.push(el);registry[el.id]=el;return el;}};}
var registry={};
var parent=mkEl('parent');
['aa-proj-chart-grid','rv-goal-achievability-list'].forEach(function(id){var e=mkEl(id);e.parentNode=parent;registry[id]=e;});
var document={
  getElementById:function(id){return registry[id]||null;},
  createElement:function(){return mkEl('');},
  querySelectorAll:function(sel){return Object.keys(registry).map(function(k){return registry[k];})
    .filter(function(e){return ('.'+e.className)===sel;});}
};
var charts={ist:null};
"""
# Nach dem Modul (ueberschreiben dessen Funktionen): nur der Hinweis wird geprueft.
_STUBS = r"""
function buildCurrentWealthProjection(){return {};}
function renderCurrentWealthOnlyProjectionSummary(){}
function setIstTileLabels(){}
"""


def _run_gate(scenario: str):
    import json
    import shutil
    import subprocess

    import pytest

    if shutil.which("node") is None:
        pytest.skip("node not available")
    module = (FRONTEND_DIR / "ist-projection-gate.js").read_text(encoding="utf-8")
    script = (_DOM + module + _STUBS + "\nvar TEXT=" + json.dumps(DISCLOSURE) + ";\n"
              + "var out=(function(){" + scenario + "})();process.stdout.write(JSON.stringify(out));")
    proc = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


_TAXED = "{monte_carlo:{model_basis:{tax_disclosure:TEXT}}}"


def test_app_shows_the_tax_basis_next_to_fan_and_goal_results():
    out = _run_gate(
        "var a=renderProjectionTaxDisclosure('aa-proj-chart-grid'," + _TAXED + ");"
        "var b=renderProjectionTaxDisclosure('rv-goal-achievability-list'," + _TAXED + ");"
        "return {a:a.textContent,b:b.textContent,id:a.id,font:a.style.cssText,display:a.style.display,"
        "parent:a.parentNode.id,role:a.attrs.role,n:parent.children.length};"
    )
    assert out["a"] == "Steuerbasis: " + DISCLOSURE == out["b"]
    assert out["id"] == "aa-proj-chart-grid-tax-disclosure" and out["parent"] == "parent"
    assert "font-size:12px" in out["font"] and out["display"] == "" and out["role"] == "note"
    assert out["n"] == 2


def test_app_shows_nothing_without_tax_contract_and_clears_a_stale_hint():
    out = _run_gate(
        "var none=renderProjectionTaxDisclosure('aa-proj-chart-grid',{monte_carlo:{model_basis:{}}});"
        "var el=renderProjectionTaxDisclosure('aa-proj-chart-grid'," + _TAXED + ");"
        "renderProjectionTaxDisclosure('aa-proj-chart-grid',{monte_carlo:{model_basis:{}}});"
        "var afterPlain={text:el.textContent,display:el.style.display};"
        "renderProjectionTaxDisclosure('aa-proj-chart-grid'," + _TAXED + ");"
        "renderIstWithoutStrategy();"
        "return {none:none,afterPlain:afterPlain,afterInvalid:{text:el.textContent,display:el.style.display},"
        "n:parent.children.length,missing:renderProjectionTaxDisclosure('gibt-es-nicht'," + _TAXED + ")};"
    )
    assert out["none"] is None and out["missing"] is None
    assert out["afterPlain"] == {"text": "", "display": "none"}
    assert out["afterInvalid"] == {"text": "", "display": "none"}  # ungueltige Strategie: Hinweis weg
    assert out["n"] == 1  # ein Element je Anker, kein Duplikat


def test_app_renderers_call_the_disclosure_and_use_no_html_sink():
    main = (FRONTEND_DIR / "ares-main-12.js").read_text(encoding="utf-8")
    assert "renderProjectionTaxDisclosure('aa-proj-chart-grid',result)" in main
    assert "renderProjectionTaxDisclosure('rv-goal-achievability-list',result)" in main
    module = (FRONTEND_DIR / "ist-projection-gate.js").read_text(encoding="utf-8")
    body = module[module.index("function projectionTaxDisclosureText"):]
    assert "innerHTML" not in body and "insertAdjacentHTML" not in body
    assert "el.textContent=text?('Steuerbasis: '+text):''" in body


# ---------------------------------------------------------------------------
# Produktionspfad: der Text des Berichts ist der Text der Modellbasis
# ---------------------------------------------------------------------------


def test_generated_and_reloaded_strategy_carry_the_disclosure_into_the_report(tmp_path):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from database import Base
    from test_a4_report_tax_parity import _generate_and_reload

    engine = create_engine(f"sqlite:///{tmp_path / 'a9.db'}", connect_args={"check_same_thread": False})
    session_factory = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    try:
        plain, plain_reloaded = _generate_and_reload(session_factory, jurisdiction=None, suffix="a9-none")
        taxed, taxed_reloaded = _generate_and_reload(session_factory, jurisdiction="CH-ZH", suffix="a9-zh")
    finally:
        Base.metadata.drop_all(bind=engine)
        engine.dispose()

    for payload in (plain, plain_reloaded):
        assert "tax_disclosure" not in report_fan_from_artifact(payload)
    for payload in (taxed, taxed_reloaded):
        text = payload["monte_carlo"]["model_basis"]["tax_disclosure"]
        assert report_fan_from_artifact(payload)["tax_disclosure"] == text
        assert "nach der modellierten Vermögenssteuer" in text and "(CH-ZH, 0.35 % p. a.)" in text
        # A-8: auch die Hauptlinie nennt die Steuerbasis.
        assert payload["simulation"]["projection_basis"].endswith("_after_wealth_tax")
    assert not plain["simulation"]["projection_basis"].endswith("_after_wealth_tax")
