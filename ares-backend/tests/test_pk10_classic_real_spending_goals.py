"""PK-10 (H-323 §3, H-361 §2): reale Ausgabenziele in der Classic-App (C6).

Befund (am Basiskopf 60efcb53 reproduziert):

- ``saveGoal()`` in ``ares-desktop/frontend/goal-review-runtime.js`` schrieb
  fuer jedes Nicht-Vermoegensziel fest ``value_mode: 'nominal'``; die
  Wertbasis-Zeile war fuer Ausgabenziele ausgeblendet (``GOAL_TYPE_FIELDS``
  ohne ``value-mode``, dazu ein zweiter, doppelter Sichtbarkeitsschalter).
- Folge 1: Ein real erfasstes Ausgabenziel (Reporting, API) wurde beim
  unveraenderten Speichern in der Classic-App still auf nominal umgeschrieben.
  Das Backend rechnet danach ohne Teuerung (``goal_liabilities``), das Ziel
  wirkt leichter erreichbar (Eignungsrisiko).
- Folge 2: Die App zeigte ein reales Ausgabenziel ohne Wertbasis, das PDF
  desselben Mandats zeigt «CHF … real» (``core.customer_terms.entered_amount_text``).

Eine Quelle: Die App rechnet die Teuerung nicht selbst. Sie sendet die Wahl
und zeigt den gespeicherten ``value_mode`` mit demselben Etikett wie das PDF;
die Liability rechnet allein ``services/optimizer/goal_liabilities.py``.

Stichtag: Node-Uhr und Bewertungsuhr sind auf 2027-01-02 eingefroren.

Orakel (Fraction): reales Ziel CHF 60'000 p.a., 25 Zahlungen 2027..2051,
Teuerung 1 % p.a.; Zahlung 2051 = 6'000'000 x 1.01^24 = 7'618'407.89 Rappen,
gerundet 7'618'408 (= CHF 76'184.08). Die Spezifikation H-323 nennt
76'184.18; das ist ein Rechenfehler (Nachtrag im PR).
"""
from __future__ import annotations

import datetime as _dt
import json
import re
import shutil
import subprocess
from fractions import Fraction
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Base, get_db
from main import app
from models.users import User
from models.wealth import Goal
from services.auth import get_current_user
from tests.livetest_monolith_js import extract_function, has_function
from tests.monolith_source import read_monolith_bundle, rounding_module_source
from tests.risk_fixture_helpers import noop_lifespan

STICHTAG = _dt.date(2027, 1, 2)
RUNTIME = Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend" / "goal-review-runtime.js"

RUNTIME_FUNCS = (
    "goalFrequencyKey", "isRecurringGoalType", "isWealthGoalType", "isReturnGoalType",
    "isMaxGoalType", "goalValueMode", "goalTypeVisibilityConfig", "setGoalFieldVisible",
    "applyGoalTypeVisibility", "goalAmountLabel", "syncGoalModalState", "resetGoalModal",
    "openGoalEditor", "saveGoal", "goalAmountSummary", "strategyGoalTargetText",
    "goalTypeDisplayLabel", "goalHardnessTone", "goalBadgeHtml",
    # App-Formatter (dieselbe Rundung wie PDF/Report, presentation-rounding.js)
    "formatRappen", "_ccyArg", "ccyOf", "appCurrency", "mandateCurrency",
    "parseCHF", "normalizeNumberInputCH", "cashflowFrequencyKey", "normalizeFrequencyValue",
)
OPTIONAL_FUNCS = ("goalHasValueMode", "goalRealSuffix")

PRELUDE = r"""
var __RealDate=Date;
Date=class extends __RealDate{constructor(...a){if(a.length)super(...a);else super('2027-01-02T09:00:00Z');}
  static now(){return new __RealDate('2027-01-02T09:00:00Z').getTime();}};
var __els={};
function __mkEl(id){
  var el={id:id,value:'',textContent:'',style:{},dataset:{},disabled:false,required:false,options:null,
    classList:{add:function(){},remove:function(){},toggle:function(){},contains:function(){return false;}},
    closest:function(){return null;},querySelector:function(){return null;},focus:function(){},
    appendChild:function(){},setAttribute:function(){},getAttribute:function(){return null;}};
  if(id==='nz-vm-nominal'||id==='nz-vm-real'){
    var on=false;el.value=id==='nz-vm-real'?'real':'nominal';
    Object.defineProperty(el,'checked',{get:function(){return on;},set:function(v){on=!!v;
      if(on){var other=document.getElementById(id==='nz-vm-real'?'nz-vm-nominal':'nz-vm-real');if(other.checked)other.checked=false;}}});
  }
  return el;
}
var document={
  getElementById:function(id){if(!__els[id])__els[id]=__mkEl(id);return __els[id];},
  createElement:function(){return __mkEl('tmp');},
  querySelector:function(sel){
    if(sel==='input[name="nz-value-mode"]:checked'){
      var r=['nz-vm-nominal','nz-vm-real'].map(function(i){return document.getElementById(i);}).filter(function(e){return e.checked;});
      return r[0]||null;
    }
    var m=/^\[data-goal-field="([^"]+)"\]$/.exec(sel);
    if(m)return document.getElementById(m[1]==='value-mode'?'nz-value-mode-row':'field:'+m[1]);
    return document.getElementById('qs:'+sel);
  },
  querySelectorAll:function(){return [];}
};
document.getElementById('nz-vm-nominal').checked=true; // HTML-Default (ares.html)
var window={};
var currentMandateData={base_currency:'CHF'};
var currentGoals=[];var currentGoalEditId=null;var __calls=[];var goalVmDefaultType=null;
function escapeHtml(s){return String(s==null?'':s);}
function normalizeCashflowDateValue(v){return String(v||'').slice(0,10);}
function formatInputCHF(r){return r==null?'':String(Number(r)/100);}
function formatInputPercent(b){return b==null?'':String(Number(b)/100);}
function formatBpsPercent(b){return String(Number(b)/100)+' %';}
function parsePercentToBps(s){return Math.round(parseFloat(s)*100);}
function goalEditorHorizonYears(){return 25;}
function showModalFeedback(){}function bindGoalEditorTyping(){}function onGoalDateGroupChange(){}
function updateGoalDerivedDiagnostics(){}function cm(){}function updateCfRiskContextSummary(){}
function markStrategyDirty(){}function showAppSuccess(){}function showAppError(){}
async function refreshGoalsUI(){}function upsertSavedGoal(){}
function getActiveMandateId(){return 'm-pk10';}function isDemoMandateId(){return false;}
function getInputValue(id){var el=document.getElementById(id);return el?String(el.value||''):'';}
function setInputValue(id,v){document.getElementById(id).value=v==null?'':String(v);}
function setSelectValue(id,v){if(v!=null)document.getElementById(id).value=v;}
var API={post:async function(url,p){__calls.push({m:'POST',url:url,p:p});return Object.assign({id:'g-new'},p);},
         put:async function(url,p){__calls.push({m:'PUT',url:url,p:p});return p;}};
function __vm(){var r=document.querySelector('input[name="nz-value-mode"]:checked');return r?r.value:null;}
function __rowVisible(){return document.getElementById('nz-value-mode-row').style.display!=='none';}
function __fill(type,fields){
  setSelectValue('nz-type',type);syncGoalModalState();
  Object.keys(fields).forEach(function(k){setInputValue(k,fields[k]);});
}
var SPEND={'nz-label':'Lebenshaltung','nz-amount':"60'000",'nz-start-date':'2027-03-01',
  'nz-target-date':'2051-12-31','nz-frequency':'jaehrlich','nz-ongoing':'false','nz-prio':'2'};
"""


def _goal_type_fields_literal(src: str) -> str:
    match = re.search(r"\nvar GOAL_TYPE_FIELDS=\{.*?\n\};", src, re.S)
    assert match, "GOAL_TYPE_FIELDS fehlt in goal-review-runtime.js"
    return match.group(0)


def _run(scenario: str):
    if shutil.which("node") is None:
        pytest.skip("node not available")
    src = read_monolith_bundle()
    parts = [extract_function(src, name) for name in RUNTIME_FUNCS]
    parts += [extract_function(src, name) for name in OPTIONAL_FUNCS if has_function(name, src)]
    script = (
        rounding_module_source() + PRELUDE + _goal_type_fields_literal(src) + "\n" + "\n".join(parts)
        + "\nvar __out=(async function(){" + scenario + "})();\n"
        + "__out.then(function(v){process.stdout.write(JSON.stringify(v));})"
        + ".catch(function(e){console.error(e&&e.stack||e);process.exit(3);});"
    )
    proc = subprocess.run(["node", "-"], input=script, capture_output=True, text=True,
                          encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


@pytest.fixture(autouse=True)
def _frozen_valuation_clock(monkeypatch):
    import services.valuation_clock as clock

    class _FixedDate(_dt.date):
        @classmethod
        def today(cls):
            return cls(STICHTAG.year, STICHTAG.month, STICHTAG.day)

    monkeypatch.setattr(clock, "date", _FixedDate)
    yield


# ---------------------------------------------------------------------------
# A. Classic-Maske: Wahl sichtbar, Standard real, Payload traegt die Wahl
# ---------------------------------------------------------------------------

SPENDING_TYPES = ("Einmalige_Ausgabe", "Wiederkehrende_Ausgabe", "Pensionsausgabe")


@pytest.mark.parametrize("goal_type", SPENDING_TYPES)
def test_new_spending_goal_shows_value_mode_and_defaults_to_real(goal_type):
    out = _run(
        "resetGoalModal();setSelectValue('nz-type'," + json.dumps(goal_type) + ");syncGoalModalState();"
        "return {visible:__rowVisible(),vm:__vm()};"
    )
    assert out == {"visible": True, "vm": "real"}


# Gleiche Tabelle wie reporting/src/lib/goalForm.pk10DefaultValueMode.test.ts
# (defaultValueModeFor): Classic und Reporting verhalten sich gleich.
DEFAULT_VALUE_MODE = {
    "Einmalige_Ausgabe": "real", "Wiederkehrende_Ausgabe": "real", "Pensionsausgabe": "real",
    "Kapitalerhalt": "nominal", "Vermögensziel": "nominal", "Renditeziel": "nominal", "Maximierung": "nominal",
}


def test_classic_default_value_mode_table_matches_reporting():
    out = _run(
        "var r={};" + json.dumps(list(DEFAULT_VALUE_MODE)) + ".forEach(function(t){"
        "resetGoalModal();setSelectValue('nz-type',t);syncGoalModalState();"
        "r[t]=__rowVisible()?__vm():'nominal';});return r;"
    )
    assert out == DEFAULT_VALUE_MODE
    ts = (RUNTIME.parent / "reporting" / "src" / "lib" / "goalForm.pk10DefaultValueMode.test.ts").read_text(encoding="utf-8")
    for goal_type, mode in DEFAULT_VALUE_MODE.items():
        assert re.search(r"'?" + re.escape(goal_type) + r"'?: '" + mode + "'", ts), goal_type


def test_new_recurring_spending_goal_payload_carries_real():
    out = _run(
        "resetGoalModal();__fill('Wiederkehrende_Ausgabe',SPEND);"
        "var ok=await saveGoal();return {ok:ok,calls:__calls};"
    )
    assert out["ok"] is True
    (call,) = out["calls"]
    assert call["m"] == "POST"
    assert call["p"]["value_mode"] == "real"
    assert call["p"]["target_amount_rappen"] == 6_000_000
    assert call["p"]["goal_type"] == "Wiederkehrende_Ausgabe"


def test_explicit_nominal_choice_for_spending_goal_is_respected():
    out = _run(
        "resetGoalModal();__fill('Einmalige_Ausgabe',{'nz-label':'Auto','nz-amount':'40000',"
        "'nz-target-date':'2030-06-30','nz-prio':'2'});"
        "document.getElementById('nz-vm-nominal').checked=true;"
        "syncGoalModalState();"  # z. B. Prioritaetswechsel: Wahl bleibt
        "var ok=await saveGoal();return {ok:ok,vm:__calls[0].p.value_mode};"
    )
    assert out == {"ok": True, "vm": "nominal"}


def test_next_new_goal_starts_again_from_default_not_from_previous_choice():
    out = _run(
        "resetGoalModal();__fill('Einmalige_Ausgabe',{'nz-label':'Auto','nz-amount':'40000',"
        "'nz-target-date':'2030-06-30','nz-prio':'2'});"
        "document.getElementById('nz-vm-nominal').checked=true;await saveGoal();"
        "resetGoalModal();return {first:__calls[0].p.value_mode,second_default:__vm()};"
    )
    assert out == {"first": "nominal", "second_default": "real"}


@pytest.mark.parametrize("stored", ["real", "nominal"])
def test_edit_roundtrip_keeps_stored_value_mode_of_spending_goal(stored):
    goal = {
        "id": "g1", "goal_type": "Wiederkehrende_Ausgabe", "label": "Lebenshaltung", "rank": 1,
        "hardness": "Primär", "goal_scope": "Beratungsvermögen", "value_mode": stored,
        "target_amount_rappen": 6_000_000, "start_date": "2027-03-01", "target_date": "2051-12-31",
        "frequency": "jaehrlich", "is_ongoing": 0, "probability_pct": 100, "horizon_years": 25,
    }
    out = _run(
        "currentGoals=[" + json.dumps(goal) + "];openGoalEditor('g1');"
        "var shown=__vm();var ok=await saveGoal();"
        "return {shown:shown,visible:__rowVisible(),ok:ok,m:__calls[0].m,vm:__calls[0].p.value_mode};"
    )
    assert out == {"shown": stored, "visible": True, "ok": True, "m": "PUT", "vm": stored}


def test_wealth_goal_default_stays_nominal_and_real_choice_is_sent():
    out = _run(
        "resetGoalModal();__fill('Verm\\u00f6gensziel',{'nz-label':'Reserve','nz-amount':'500000',"
        "'nz-target-date':'2040-12-31','nz-prio':'2'});var dflt=__vm();"
        "document.getElementById('nz-vm-real').checked=true;"
        "var ok=await saveGoal();return {dflt:dflt,ok:ok,vm:__calls[0].p.value_mode};"
    )
    assert out == {"dflt": "nominal", "ok": True, "vm": "real"}


@pytest.mark.parametrize("goal_type,fields", [
    ("Renditeziel", {"nz-label": "Rendite", "nz-target-return-bps": "4", "nz-prio": "2"}),
    ("Maximierung", {"nz-label": "Max", "nz-prio": "3"}),
])
def test_goals_without_amount_hide_value_mode_and_send_nominal(goal_type, fields):
    out = _run(
        "resetGoalModal();__fill(" + json.dumps(goal_type) + "," + json.dumps(fields) + ");"
        "var vis=__rowVisible();var ok=await saveGoal();"
        "return {vis:vis,ok:ok,vm:__calls[0].p.value_mode};"
    )
    assert out == {"vis": False, "ok": True, "vm": "nominal"}


# ---------------------------------------------------------------------------
# B. Gleicher Wert unter gleichem Etikett: App-Text = PDF-Text
# ---------------------------------------------------------------------------

def _pdf_target_text(goal_payload: dict) -> str:
    from core.customer_terms import entered_amount_text  # zielwk2: eine Quelle
    from core.presentation_rounding import goal_value_formatters

    return entered_amount_text(goal_payload["target_amount_rappen"], goal_payload["target_value_mode"],
                               amount=goal_value_formatters("CHF")[0])


@pytest.mark.parametrize("goal_type,field", [
    ("Wiederkehrende_Ausgabe", "target_amount_rappen"),
    ("Einmalige_Ausgabe", "target_amount_rappen"),
    ("Pensionsausgabe", "target_amount_rappen"),
    ("Vermögensziel", "target_wealth_rappen"),
])
@pytest.mark.parametrize("mode", ["real", "nominal"])
def test_app_goal_target_text_equals_pdf_text(goal_type, field, mode):
    goal = {"id": "g1", "goal_type": goal_type, "value_mode": mode, field: 6_000_000, "hardness": "Primär"}
    out = _run(
        "var g=" + json.dumps(goal) + ";"
        "return {summary:goalAmountSummary(g),strategy:strategyGoalTargetText(g),"
        "badge:goalBadgeHtml(g).indexOf('>REAL<')>=0};"
    )
    # PDF-Zeile wie services/advisory_report.py: target_amount_rappen traegt
    # bei Vermoegenszielen den Zielwert, target_value_mode die Wertbasis.
    pdf = _pdf_target_text({"target_amount_rappen": 6_000_000, "target_value_mode": mode})
    norm = lambda s: s.replace("\u2019", "'").replace("\u00a0", " ")  # noqa: E731 Typografie screen/print
    assert norm(out["summary"]) == norm(pdf)
    assert norm(out["strategy"]) == norm(pdf)
    assert out["badge"] is (mode == "real")
    assert norm(pdf) == ("CHF 60'000 real" if mode == "real" else "CHF 60'000")


# ---------------------------------------------------------------------------
# C. Kette App-Payload -> API -> Liability (eine Quelle der Wahrheit)
# ---------------------------------------------------------------------------

def _now() -> str:
    return _dt.datetime.now(_dt.UTC).isoformat().replace("+00:00", "Z")


@pytest.fixture()
def session_factory(tmp_path: Path):
    engine = create_engine(f"sqlite:///{tmp_path / 'pk10.db'}", connect_args={"check_same_thread": False})
    factory = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    try:
        yield factory
    finally:
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


@pytest.fixture()
def auth_client(session_factory, monkeypatch):
    advisor = User(id="pk10-advisor", username="pk10-advisor", password_hash="h", full_name="PK10",
                   role="advisor", is_active=1, created_at=_now(), updated_at=_now())

    def override_db():
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = lambda: advisor
    monkeypatch.setattr(app.router, "lifespan_context", noop_lifespan)
    with TestClient(app, raise_server_exceptions=False) as client:
        client.advisor_id = advisor.id
        yield client
    app.dependency_overrides.clear()


def _mandate(client: TestClient) -> str:
    c = client.post("/clients", json={"client_number": "PK10-1", "first_name": "Real", "last_name": "Ziel",
                                       "advisor_id": client.advisor_id, "household_type": "Einzelperson"})
    assert c.status_code == 201, c.text
    m = client.post(f"/clients/{c.json()['id']}/mandates",
                    json={"mandate_number": "PK10-M1", "mandate_type": "Anlageberatung"})
    assert m.status_code == 201, m.text
    return m.json()["id"]


def _classic_payload(choose_nominal: bool) -> dict:
    pick = "document.getElementById('nz-vm-nominal').checked=true;" if choose_nominal else ""
    out = _run("resetGoalModal();__fill('Wiederkehrende_Ausgabe',SPEND);" + pick
               + "await saveGoal();return __calls[0].p;")
    return out


def _oracle_path(per_payment: int, years: int, infl_bps: int, real: bool) -> list[int]:
    """Jaehrliche Rate am 1. Maerz ab 2027 (SPEND). zielwk2 (CIO 01.01.2027
    Punkt 6): jede Rate mit ihrer exakten Laufzeit ab STICHTAG (ACT/365.25,
    Fraction-Orakel) -- vorher 1.01^k je Kalenderjahr."""
    from test_zielwk2_inflation_time import _oracle_factor

    path = []
    for k in range(years):
        factor = _oracle_factor([infl_bps], STICHTAG, _dt.date(2027 + k, 3, 1)) if real else Fraction(1)
        exact = per_payment * factor
        path.append(int(exact.__round__()))
    return path


@pytest.mark.parametrize("choose_nominal", [False, True])
def test_classic_payload_through_api_gives_backend_liability_with_inflation(
        auth_client, session_factory, choose_nominal):
    from services.optimizer.goal_liabilities import goal_to_liability

    payload = _classic_payload(choose_nominal)
    mid = _mandate(auth_client)
    resp = auth_client.post(f"/mandates/{mid}/goals", json=payload)
    assert resp.status_code == 201, resp.text
    assert resp.json()["value_mode"] == ("nominal" if choose_nominal else "real")
    with session_factory() as s:
        goal = s.get(Goal, resp.json()["id"])
        liab = goal_to_liability(goal, horizon_years=25, inflation_series_bps=[100] * 25, as_of=STICHTAG)
    expected = _oracle_path(6_000_000, 25, 100, real=not choose_nominal)
    assert liab.liability_path_rappen == expected
    if not choose_nominal:
        # 02.01.2027 -> 01.03.2027: 58 Tage; -> 01.03.2051: 8'824 Tage = 24.159 Jahre
        assert expected[0] == round(6_000_000 * (1 + Fraction(1, 100) * Fraction(58 * 4, 1461))) == 6_009_528
        assert expected[24] == 7_630_506  # CHF 76'305.06 = 60'000 x 1.01^24 x (1 + 1 % x 0.159); vorher 76'184.08
    else:
        assert set(expected) == {6_000_000}


# ---------------------------------------------------------------------------
# D. Waechter: keine zweite Teuerungsformel und kein fester Nominal-Zweig
# ---------------------------------------------------------------------------

def test_runtime_has_no_hardcoded_nominal_for_spending_goals_and_no_own_inflation():
    src = RUNTIME.read_text(encoding="utf-8")
    save = src[src.index("async function saveGoal(options){"):]
    save = save[: save.index("\nvar _goalsUiRefreshEpoch")]
    line = next(ln for ln in save.splitlines() if ln.strip().startswith("value_mode:"))
    assert "isWealthGoalType" not in line, line
    bundle = read_monolith_bundle()
    for name in ("saveGoal", "goalAmountSummary", "strategyGoalTargetText", "goalBadgeHtml",
                 "syncGoalModalState", "openGoalEditor"):
        body = extract_function(bundle, name)
        assert not re.search(r"Math\.pow\(|\*\*|inflation", body, re.I), (
            f"{name}: die Classic-App rechnet keine Teuerung selbst (eine Quelle: goal_liabilities)."
        )


def test_value_mode_hint_matches_pdf_definition():
    html = read_monolith_bundle()
    from services.pdf.documents.advisory_report import GOAL_VALUE_MODE_NOTE

    assert "Zielkapital wird mit der Inflationsannahme" not in html
    assert "heutiger Kaufkraft" in GOAL_VALUE_MODE_NOTE
    assert "Real: Betrag in heutiger Kaufkraft, bis zur F&auml;lligkeit mit der Teuerung fortgeschrieben." in html
