"""H11 (Hygiene-Folgepunkt H9): Rueckfrage beim Mandatswechsel mit ungesicherten Eingaben.

Befund (Pruefrunde H9, Hinweis): Ein Mandatswechsel (``loadClientById``)
verwarf eine ungespeicherte Fragebogen-, Formular- oder ESG-Eingabe ohne
Rueckfrage (``hydrateRiskQuestionnaire`` setzt ``riskAssessmentUiDirty=false``,
die ESG-Karte #sust-card wird neu aufgebaut). Wie beim Logout fragt Ares jetzt
nach; "Abbrechen" behaelt Mandat und Eingabe, "Trotzdem wechseln" wechselt.

Verhaltenstest in echtem Chromium (echte input-/change-Events) mit dem echten
Teil ``unsaved-changes.js`` und der echten Monolith-Funktion
``loadClientById`` (Nachladen per API bleibt haengend, gemessen wird nur, ob
der Wechsel beginnt). Pflichtlauf im CI-Job mit ARES_REQUIRE_PLAYWRIGHT=1; die
Rueckfrage in der echten App belegt zusaetzlich
``test_livetest_e2a_sustainability_flow`` (Entwurf auf A, Wechsel auf B).
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.livetest_monolith_js import extract_function, html
from tests.monolith_source import FRONTEND_DIR, rounding_module_source


def _sync_api():
    if os.environ.get("ARES_REQUIRE_PLAYWRIGHT") == "1":
        import playwright.sync_api as sync_api  # Pflicht: ImportError ist rot

        return sync_api
    return pytest.importorskip("playwright.sync_api", reason="Playwright fehlt; Pflichtlauf im CI-Job 'Frontend Reporting Tests'")


STUBS = r"""
window.calls={confirm:[],get:[],hydrate:0};
window.CONFIRM_ANSWER=false;
window.API={get:function(path){calls.get.push(path);return new Promise(function(){});}};
window.uiConfirm=function(o){calls.confirm.push(o.message);return Promise.resolve(window.CONFIRM_ANSWER);};
window.prepareModalBeforeOpen=function(){return true;};
var riskAssessmentUiDirty=false;
var liveClientLoadToken=0,liveClients=[{id:'c-A'},{id:'c-B'}];
var currentClientId='c-A',currentMandateId='m-A',currentMandateData={},currentGoals=[],_currentGoalsLoadedOnce=true;
var currentCashflows=[],currentCashflowSummary=null,currentWealthSummary=null,currentCashflowProjection=null;
var currentWealthPositions=[],currentPortfolioPositions=[],riskHorizonTouched=false,currentReviewState=null,strategyState=null;
function hydrateRiskQuestionnaire(){calls.hydrate++;riskAssessmentUiDirty=false;}
function renderRiskSummary(){} function resetCurrentProjectionCharts(){} function renderEngineRuntimePanels(){}
function renderPortfolioSections(){} function syncAllocationPendingViews(){}
"""

BODY = """<html><body>
<div class="overlay" id="m-es"><div class="modal"><input id="es-name" value=""></div></div>
<div id="sust-card"><label><input type="radio" id="sust-q1-yes" name="sust-q1" value="yes"> Ja</label></div>
</body></html>"""

SWITCH = ("CONFIRM_ANSWER=%s; loadClientById('c-B'); new Promise(r=>setTimeout(r,50)).then(()=>"
          "({current:currentClientId,confirm:calls.confirm.slice(),get:calls.get.length,hydrate:calls.hydrate,"
          "unsaved:aresUnsavedSources()}))")


@pytest.fixture()
def page():
    sync_api = _sync_api()
    src = html()
    funcs = "\n".join(extract_function(src, n) for n in ("loadClientById", "om", "createFoundationExampleCase", "fmtProbPct"))
    # H-365: die Statuszeile des Foundation-Beispiels formatiert die Erfolgs-Wkt. ueber fmtProbBps/fmtMcProb (eine Regel).
    helpers = (FRONTEND_DIR / "goal-analysis-integrity.js").read_text(encoding="utf-8")
    funcs += "\n" + "\n".join(extract_function(helpers, n) for n in ("fmtProbBps", "fmtMcProb"))
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            pg = browser.new_page()
            pg.route("http://ares.test/**", lambda route: route.fulfill(status=200, content_type="text/html", body=BODY))
            pg.goto("http://ares.test/")
            pg.add_script_tag(content=STUBS)
            pg.add_script_tag(content=(FRONTEND_DIR / "unsaved-changes.js").read_text(encoding="utf-8"))
            pg.add_script_tag(content=rounding_module_source())
            pg.add_script_tag(content=funcs)
            yield pg
        finally:
            browser.close()


def test_switch_with_unsaved_esg_input_asks_and_cancel_keeps_mandate_and_input(page):
    page.check("#sust-q1-yes")
    out = page.evaluate(SWITCH % "false")
    assert out["confirm"] and out["confirm"][0].startswith(
        "Ungespeicherte Änderungen gehen verloren – trotzdem Mandat wechseln?"), out
    assert "Nachhaltigkeit" in out["confirm"][0]
    # Abbrechen: kein Wechsel, nichts nachgeladen, Eingabe bleibt offen.
    assert out["current"] == "c-A" and out["get"] == 0 and out["hydrate"] == 0
    assert out["unsaved"] == ["Nachhaltigkeit"]
    assert page.is_checked("#sust-q1-yes")


def test_switch_with_unsaved_questionnaire_confirmed_switches(page):
    page.evaluate("riskAssessmentUiDirty=true")
    out = page.evaluate(SWITCH % "true")
    assert len(out["confirm"]) == 1 and "Risikoprofil-Fragebogen" in out["confirm"][0]
    assert out["current"] == "c-B" and out["get"] > 0 and out["hydrate"] == 1
    assert out["unsaved"] == []


def test_switch_with_unsaved_customer_form_lists_it(page):
    page.evaluate("om('m-es');document.getElementById('m-es').classList.add('open')")
    page.fill("#es-name", "Muster")
    out = page.evaluate(SWITCH % "false")
    assert "Stammdaten" in out["confirm"][0] and out["current"] == "c-A"


def test_confirmed_switch_clears_esg_marker_for_the_next_mandate(page):
    page.check("#sust-q1-yes")
    out = page.evaluate(SWITCH % "true")
    assert out["current"] == "c-B" and out["unsaved"] == []


def test_switch_without_unsaved_input_does_not_ask(page):
    out = page.evaluate(SWITCH % "false")
    assert out["confirm"] == [] and out["current"] == "c-B" and out["get"] > 0


FOUNDATION_STUBS = """
window.currentUser={role:'admin'};window.allocationPreferencesCache={};window.allocationPreferenceStoragePrefix='p:';
window.fcalls={persist:0,sync:0,refresh:0,go:[]};
window.API.post=function(){return Promise.resolve({client_id:'c-F',mandate_id:'m-F'});};
window.foundationExampleStatus=function(){};window.formatRappen=function(){return '';};
window.loadClients=function(){return Promise.resolve();};
window.buildDefaultAllocationPreferences=function(){return {};};
window.persistAllocationPreferences=function(){fcalls.persist++;};window.syncAllocationPreferences=function(){fcalls.sync++;};
window.refreshStrategyData=function(){fcalls.refresh++;return Promise.resolve();};window.go=function(t){fcalls.go.push(t);};
"""


def test_foundation_example_stops_when_the_switch_is_cancelled(page):
    """N-907-05: "Abbrechen" beim Foundation-Beispiel stoppt die Folgeschritte;
    die Praeferenzen des alten Mandats bleiben unveraendert."""
    page.add_script_tag(content=FOUNDATION_STUBS)
    page.check("#sust-q1-yes")
    out = page.evaluate("CONFIRM_ANSWER=false; createFoundationExampleCase().then(r=>({r:r,current:currentClientId,"
                        "f:fcalls,confirm:calls.confirm.length}))")
    assert out["confirm"] == 1 and out["current"] == "c-A" and out["r"] is False
    assert out["f"] == {"persist": 0, "sync": 0, "refresh": 0, "go": []}


REAL_LOAD_CLIENTS_STUBS = """
window.rebuildSidebar=function(){};window.ensureFoundationExampleButton=function(){};
window.API.get=function(path){calls.get.push(path);
  if(path==='/clients')return Promise.resolve([{id:'c-X'},{id:'c-F'}]);return new Promise(function(){});};
"""


def _with_real_load_clients(page):
    page.add_script_tag(content=FOUNDATION_STUBS + REAL_LOAD_CLIENTS_STUBS)
    page.add_script_tag(content=extract_function(html(), "loadClients"))


def test_foundation_example_asks_only_once_with_real_load_clients(page):
    """N-907-14: createFoundationExampleCase -> loadClients() rief selbst
    loadClientById(liveClients[0]) auf: bei offenem Entwurf kam die Rueckfrage
    zweimal, und ein Abbruch der ersten wurde nicht ausgewertet."""
    _with_real_load_clients(page)
    page.check("#sust-q1-yes")
    out = page.evaluate("CONFIRM_ANSWER=false; createFoundationExampleCase().then(r=>({r:r,current:currentClientId,"
                        "f:fcalls,confirm:calls.confirm.length}))")
    assert out["confirm"] == 1 and out["r"] is False and out["current"] == "c-A", out
    assert out["f"] == {"persist": 0, "sync": 0, "refresh": 0, "go": []}


def test_foundation_example_confirmed_once_switches_to_the_new_client(page):
    _with_real_load_clients(page)
    page.check("#sust-q1-yes")
    out = page.evaluate("CONFIRM_ANSWER=true; createFoundationExampleCase(); "
                        "new Promise(r=>setTimeout(r,150)).then(()=>({current:currentClientId,confirm:calls.confirm.length}))")
    assert out == {"current": "c-F", "confirm": 1}, out


def test_foundation_example_switches_after_confirmation(page):
    page.add_script_tag(content=FOUNDATION_STUBS)
    page.check("#sust-q1-yes")
    out = page.evaluate("CONFIRM_ANSWER=true; createFoundationExampleCase(); "
                        "new Promise(r=>setTimeout(r,100)).then(()=>({current:currentClientId}))")
    # loadClientById wartet auf das (gestubbte, haengende) Nachladen; der Wechsel hat begonnen.
    assert out["current"] == "c-F"


def test_guard_is_the_first_step_of_load_client_by_id():
    fn = extract_function(html(), "loadClientById")
    assert fn.index("aresClientSwitchAllowed()") < fn.index("++liveClientLoadToken") < fn.index("hydrateRiskQuestionnaire(null)")
    assert fn.index("aresClientSwitchAllowed()") < fn.index("loadPersona(")


def test_ci_runs_this_behaviour_test_with_playwright_required():
    workflow = (Path(__file__).resolve().parents[2] / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    job = workflow[workflow.index("\n  vitest:"):]
    assert "tests/test_h11_client_switch_unsaved_playwright.py" in job
