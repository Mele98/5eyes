"""K-05: Maske ``backup-recovery.js`` (eigenes Modul, Administration > Datenbank).

Belegt Einbindung/Paketierung, die Warnung aus dem Serverstand, die
Eingabepruefungen vor dem Aufruf und den Export (genau ein POST, Datei wird
unveraendert gespeichert, Eingaben danach geleert, Stand neu geladen).
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.monolith_source import read_monolith_bundle

ROOT = Path(__file__).resolve().parents[2] / "ares-desktop"
MODULE = ROOT / "frontend" / "backup-recovery.js"
WARNING = "Es wurde noch kein Wiederherstellungsschlüssel exportiert. Alle Daten wären verloren."


def test_module_is_loaded_packaged_listed_and_free_of_html_sinks():
    html = read_monolith_bundle()
    assert '<script src="./backup-recovery.js"></script>' in html
    assert "frontend/backup-recovery.js" in json.loads((ROOT / "package.json").read_text("utf-8"))["build"]["files"]
    source = MODULE.read_text("utf-8")
    for forbidden in ("alert(", "window.confirm(", "prompt(", "localStorage", "sessionStorage", "innerHTML",
                      "insertAdjacentHTML", "outerHTML", "document.write", "console.log"):
        assert forbidden not in source
    table = (ROOT / "frontend" / "role-workspaces.js").read_text("utf-8")
    for endpoint in ("GET /admin/system/recovery-key/status", "POST /admin/system/recovery-key/export"):
        assert endpoint in table


_HARNESS = r"""
var calls=[], saved=[], registry={};
function Element(tag){ this.tag=tag; this.children=[]; this.style={}; this.attrs={}; this.listeners={}; this.value='';
  this._text=''; this.disabled=false; }
Element.prototype.appendChild=function(c){ this.children.push(c); c.parent=this; return c; };
Element.prototype.setAttribute=function(k,v){ this.attrs[k]=v; };
Element.prototype.addEventListener=function(e,f){ this.listeners[e]=f; };
Element.prototype.remove=function(){};
Element.prototype.click=function(){ if(this.tag==='a') saved.push({name:this.download, href:this.href}); };
Object.defineProperty(Element.prototype,'id',{get:function(){return this._id;},set:function(v){this._id=v;registry[v]=this;}});
Object.defineProperty(Element.prototype,'textContent',{
  get:function(){ return this._text + this.children.map(function(c){return c.textContent;}).join(' '); },
  set:function(v){ this._text=String(v); this.children=[]; }});
var panel=new Element('div'); panel.id='sec-db'; panel.style.display='none';
var document={readyState:'complete',addEventListener:function(){},body:new Element('body'),
  getElementById:function(id){ return registry[id]||null; }, createElement:function(t){ return new Element(t); }};
var blobs=[];
function Blob(parts){ this.parts=parts; }
var URL={createObjectURL:function(b){ blobs.push(b.parts.join('')); return 'blob:'+blobs.length; }, revokeObjectURL:function(){}};
var window={}; var statusNow=%(status)s; var statusAfter=%(after)s;
var API={get:async function(p){ calls.push(['GET',p]); return statusNow; },
  post:async function(p,b){ calls.push(['POST',p,b]); if(%(reject)s){ var e=new Error('x'); e.detail=%(detail)s; throw e; }
    statusNow=statusAfter; return {filename:'ares-wiederherstellung-1.ares-recovery.json', content:'{"format":"ares-recovery-key/1"}\n'}; }};
function setTimeout(){}
%(source)s
(async function(){
  await window.loadBackupRecovery(); await Promise.resolve();
  var before=registry['rk-status'].textContent, formBefore=registry['rk-form'].style.display;
  registry['rk-pass'].value=%(p1)s; registry['rk-pass2'].value=%(p2)s; registry['rk-password'].value=%(pw)s;
  await registry['rk-export'].listeners.click();
  process.stdout.write(JSON.stringify({calls:calls, before:before, formBefore:formBefore,
    after:registry['rk-status'].textContent, msg:registry['rk-msg'].textContent, saved:saved, blobs:blobs,
    values:[registry['rk-pass'].value, registry['rk-pass2'].value, registry['rk-password'].value]}));
})();
"""

_OPEN = {"applicable": True, "exported": False, "current": False, "exported_at": None, "warning": WARNING}
_DONE = {"applicable": True, "exported": True, "current": True, "exported_at": "2026-12-12T10:00:00.000Z",
         "warning": None}
GOOD = "Sieben gelbe Kraniche fliegen"


def _run(tmp_path, *, p1=GOOD, p2=GOOD, pw="geheim", status=None, reject=False, detail="x"):
    if shutil.which("node") is None:
        pytest.fail("node fehlt: der Modulvertrag ist nicht pruefbar")
    script = tmp_path / "h.js"
    script.write_text(_HARNESS % {
        "source": MODULE.read_text("utf-8"), "status": json.dumps(status or _OPEN), "after": json.dumps(_DONE),
        "p1": json.dumps(p1), "p2": json.dumps(p2), "pw": json.dumps(pw),
        "reject": "true" if reject else "false", "detail": json.dumps(detail)}, "utf-8")
    out = subprocess.run(["node", str(script)], capture_output=True, text=True, encoding="utf-8", check=True)
    return json.loads(out.stdout)


def test_warning_is_shown_and_export_saves_the_file_unchanged(tmp_path):
    out = _run(tmp_path)
    assert WARNING in out["before"] and "Handlungsbedarf" in out["before"]
    assert out["formBefore"] == "grid"
    posts = [c for c in out["calls"] if c[0] == "POST"]
    assert posts == [["POST", "/admin/system/recovery-key/export", {"passphrase": GOOD, "current_password": "geheim"}]]
    assert out["saved"] == [{"name": "ares-wiederherstellung-1.ares-recovery.json", "href": "blob:1"}]
    assert out["blobs"] == ['{"format":"ares-recovery-key/1"}\n']
    assert out["values"] == ["", "", ""]
    assert out["calls"][-1] == ["GET", "/admin/system/recovery-key/status"]
    assert WARNING not in out["after"] and "Letzter Export" in out["after"]
    assert "getrennt vom PC aufbewahren" in out["msg"]


@pytest.mark.parametrize("kwargs,expected", [
    ({"p1": "zu kurz", "p2": "zu kurz"}, "mindestens 12 Zeichen"),
    ({"p2": GOOD + "x"}, "stimmen nicht überein"),
    ({"pw": ""}, "aktuelle Anmeldepasswort"),
])
def test_invalid_input_never_reaches_the_server(tmp_path, kwargs, expected):
    out = _run(tmp_path, **kwargs)
    assert [c for c in out["calls"] if c[0] == "POST"] == []
    assert out["saved"] == [] and expected in out["msg"]


def test_server_refusal_is_shown_in_german_and_inputs_are_cleared(tmp_path):
    out = _run(tmp_path, reject=True, detail={"code": "RECOVERY_NOT_DESKTOP", "message": "Nur Desktop-Installation."})
    assert out["saved"] == [] and out["msg"] == "Nur Desktop-Installation."
    assert out["values"] == ["", "", ""]
    out = _run(tmp_path, reject=True, detail="Aktuelles Passwort ist falsch.")
    assert out["msg"] == "Aktuelles Passwort ist falsch."


def test_not_applicable_hides_the_form(tmp_path):
    out = _run(tmp_path, status={"applicable": False, "exported": False, "warning": None}, p1="", p2="", pw="")
    assert out["formBefore"] == "none" and "Betreiber" in out["before"]
