"""KN4-U-Flake (r5/kn4u-flake): eine spaete Risikoprofil-Antwort ueberschreibt keine Eingabe.

``go('rp')`` laedt das gespeicherte Risikoprofil 90 ms verzoegert nach
(``loadCurrentRiskAssessment(mid, true)``). Kam die Antwort (200 oder 404) erst an,
nachdem der Berater im Fragebogen schon geantwortet hatte, setzte
``hydrateRiskQuestionnaire`` den Fragebogen zurueck: die Eingabe war weg und
"Risikoprofil speichern" meldete "Bitte Angaben pruefen" (im KN4-U-Livetest der
Timeout beim Speichern). Jetzt gilt: wurde der Fragebogen seit dem Abruf geaendert
(``riskAssessmentUiDirty`` von false auf true), bleibt er stehen; der
Strategie-Zustand wird weiterhin aktualisiert.

Fuehrt die ECHTE Funktion aus dem Monolithen in Node aus (API und DOM gefaked).
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess

import pytest
from tests.monolith_source import read_monolith_bundle


def _extract_function(src: str, name: str) -> str:
    match = re.search(r"\n(?:async )?function " + re.escape(name) + r"\(", src)
    assert match, f"Funktion {name} fehlt im Monolithen"
    start = match.start() + 1
    i = src.index("{", start)
    depth, j = 1, i + 1
    while depth:
        ch = src[j]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        j += 1
    return src[start:j]


_HARNESS = r"""
var calls = [], strategyState = {}, riskAssessmentUiDirty = false, active = 'm1', pending = null;
function getActiveMandateId(){ return active; }
function isDemoMandateId(){ return false; }
function riskAssessmentReadyForStrategy(r){ return !!r; }
function riskBelongsToMandate(){ return false; }
function riskAssessmentRequirementMessage(){ return ''; }
function hydrateRiskQuestionnaire(r){ calls.push('hydrate:' + (r ? r.id : 'null')); riskAssessmentUiDirty = false; }
function renderRiskSummary(){ calls.push('summary'); }
function clearRiskSaveFeedback(){}
function showRiskSaveFeedback(){}
function calcRiskScore(){ calls.push('calc'); }
var API = { get: function(){ return new Promise(function(res, rej){ pending = {res: res, rej: rej}; }); } };
async function scenario(kind, typeWhileLoading){
  calls = []; strategyState = {}; riskAssessmentUiDirty = false;
  var p = loadCurrentRiskAssessment('m1', true);
  await Promise.resolve();
  if (typeWhileLoading) riskAssessmentUiDirty = true;   // Berater klickt eine Antwort an
  if (kind === '404') { var e = new Error('nf'); e.status = 404; pending.rej(e); }
  else pending.res({id: 'r1', mandate_id: 'm1'});
  var ret = await p;
  return {calls: calls, dirty: riskAssessmentUiDirty, ret: ret ? ret.id : null,
          currentRisk: strategyState.currentRisk ? strategyState.currentRisk.id : null};
}
(async function(){
  var out = {};
  for (var kind of ['200', '404']) for (var typed of [false, true]) out[kind + (typed ? '_typed' : '_idle')] = await scenario(kind, typed);
  process.stdout.write(JSON.stringify(out));
})();
"""


def _run():
    if shutil.which("node") is None:
        pytest.skip("node not available")
    fn = _extract_function(read_monolith_bundle(), "loadCurrentRiskAssessment")
    proc = subprocess.run(["node", "-"], input=fn + _HARNESS, capture_output=True, text=True,
                          encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_late_answer_hydrates_when_advisor_did_not_type():
    out = _run()
    assert out["200_idle"]["calls"][0] == "hydrate:r1", out["200_idle"]
    assert out["404_idle"]["calls"][0] == "hydrate:null", out["404_idle"]


def test_late_answer_keeps_input_typed_while_loading():
    out = _run()
    for key in ("200_typed", "404_typed"):
        assert not [c for c in out[key]["calls"] if c.startswith("hydrate")], (key, out[key])
        assert out[key]["dirty"] is True, (key, out[key])  # Eingabe bleibt als ungesichert markiert
    # Der Strategie-Zustand folgt trotzdem dem Server.
    assert out["200_typed"]["currentRisk"] == "r1" and out["200_typed"]["ret"] == "r1", out["200_typed"]
