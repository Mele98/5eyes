"""K-47 (H-282 §8): nach dem ersten (erzwungenen) Passwortwechsel luden die
Kunden erst nach einem Neuladen der Seite.

Ursache (Init-Reihenfolge): Anmeldung und gespeicherte Sitzung riefen
``initApp()`` VOR dem Pflicht-Passwortwechsel auf. Der Server sperrt bei
gesetztem ``must_change_password`` jeden Aufruf ausser Passwortwechsel,
``/auth/me`` und ``/auth/logout`` (services/auth.py, AUTH-02) -- ``GET
/clients`` endete mit 403, die Seitenleiste zeigte "Clients konnten nicht
geladen werden.". ``doForcePasswordChange()`` schloss danach nur den Dialog;
niemand lud die Kunden (und die an ``initApp`` gehaengten Schritte wie die
Firmenfrage) nach, auch das 2FA-Gate lief nicht.

Fix: ``initApp`` startet bei offenem Pflicht-Passwortwechsel nicht (nur der
Dialog), und nach erfolgreichem Wechsel laufen ``initApp()`` und das 2FA-Gate
-- dieselbe Reihenfolge wie nach der Einladungsannahme (ares-main-07.js).
Die Module laufen hier in Node gegen ein Minimal-DOM.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

FRONTEND = Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend"

HARNESS = r"""
var calls=[];
var DOM={};
function mk(id,v){DOM[id]={id:id,value:v||'',textContent:'',style:{},focus:function(){}};}
mk('fpw-new','NeuesPasswort-Test-1');mk('fpw-confirm','NeuesPasswort-Test-1');mk('fpw-msg');
var document={getElementById:function(id){return DOM[id]||null;},querySelector:function(){return null;}};
var currentUser={id:'u-1',must_change_password:1};
var PUT_FAILS=false;
var API={fetch:async function(url,opts){calls.push('PUT '+url+' must='+currentUser.must_change_password);
  if(PUT_FAILS){var e=new Error('x');e.detail='Passwort zu kurz';throw e;} return {};}};
function om(id){calls.push('om '+id);}
function cm(id){calls.push('cm '+id);}
function showAppSuccess(){calls.push('success');}
async function enforce2faGate(){calls.push('2fa');}
"""

INIT_STUBS = r"""
function updateThemeToggleIcon(){}
function initPresentationModeFromLogin(){}
function initPrefSummaryText(){}
function initDomLayout(){calls.push('layout');}
async function go(p){calls.push('go '+p);}
function ensureFoundationExampleButton(){}
async function loadClients(){calls.push('loadClients must='+currentUser.must_change_password);}
function bindAllocationTableInteractions(){}
function initCharts(){calls.push('charts');}
function bindAllocationPreferenceControls(){}
function setTimeout(){}
function refreshPricesFromBackend(){}
function openForcePasswordChange(){calls.push('force-pw');}
"""


def _init_app_source() -> str:
    source = (FRONTEND / "ares-main-09.js").read_text(encoding="utf-8")
    start = source.index("async function initApp() {")
    end = source.index("\n}\n", start) + 3
    return source[start:end]


def _run(prefix: str, script: str) -> list[str]:
    if shutil.which("node") is None:
        pytest.skip("node binary not available")
    code = HARNESS + prefix + "\n(async function(){\n" + script + (
        "\nconsole.log(JSON.stringify(calls));})()"
        ".catch(function(e){console.error(e&&e.stack||e);process.exit(1);});"
    )
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as handle:
        handle.write(code)
        path = handle.name
    out = subprocess.run(["node", path], capture_output=True, text=True, encoding="utf-8", timeout=60)
    Path(path).unlink(missing_ok=True)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1])


def _force_pw_module() -> str:
    return (FRONTEND / "ares-main-06.js").read_text(encoding="utf-8")


def test_successful_first_password_change_loads_the_app_without_reload():
    calls = _run(INIT_STUBS + _init_app_source() + "\n" + _force_pw_module(), "await doForcePasswordChange();")
    assert calls[0] == "PUT /users/u-1/password must=1"
    assert "cm m-force-pw" in calls
    # Kunden werden geladen, und zwar erst nach dem Wechsel (Flag geloescht)
    assert "loadClients must=0" in calls
    # 2FA-Gate wie nach der Einladungsannahme, nach dem Laden
    assert calls.index("loadClients must=0") < calls.index("2fa")


def test_failed_password_change_loads_nothing():
    calls = _run(INIT_STUBS + _init_app_source() + "\n" + _force_pw_module(),
                 "PUT_FAILS=true;await doForcePasswordChange();calls.push('msg '+DOM['fpw-msg'].textContent);")
    assert calls == ["PUT /users/u-1/password must=1", "msg Passwort zu kurz"]


def test_init_app_does_not_load_clients_while_password_change_is_pending():
    calls = _run(INIT_STUBS + _init_app_source(), "await initApp();")
    assert not any(c.startswith("loadClients") for c in calls)
    assert "force-pw" in calls


def test_init_app_loads_clients_normally_without_pending_change():
    calls = _run(INIT_STUBS + _init_app_source(), "currentUser.must_change_password=0;await initApp();")
    assert "loadClients must=0" in calls and "charts" in calls
    assert "force-pw" not in calls


def test_short_password_is_rejected_before_any_request():
    calls = _run(INIT_STUBS + _init_app_source() + "\n" + _force_pw_module(),
                 "DOM['fpw-new'].value='kurz';DOM['fpw-confirm'].value='kurz';await doForcePasswordChange();"
                 "calls.push('msg '+DOM['fpw-msg'].textContent);")
    assert calls == ["msg Mindestens 10 Zeichen."]


def test_login_paths_still_open_the_dialog_after_init():
    source = (FRONTEND / "ares-main-09.js").read_text(encoding="utf-8")
    assert len(re.findall(r"must_change_password\) \{\s*try \{ openForcePasswordChange\(\);", source)) == 2
