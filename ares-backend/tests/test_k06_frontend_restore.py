"""K-06: Maske "Wiederherstellung aus Sicherung" in ``backup-recovery.js``.

Belegt: Auswahl aus dem Sicherungsordner oder Pfad, Wiederherstellungsdatei
wird als Text mitgeschickt, ohne Bestaetigung/Passwort kein Aufruf, Meldung des
Servers wird gezeigt, vorbereitete Wiederherstellung laesst sich verwerfen,
Ergebnis des letzten Einspielens wird angezeigt.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2] / "ares-desktop"
MODULE = ROOT / "frontend" / "backup-recovery.js"

_HARNESS = r"""
var calls=[], registry={};
function Element(tag){ this.tag=tag; this.children=[]; this.style={}; this.attrs={}; this.listeners={}; this.value='';
  this._text=''; this.disabled=false; this.checked=false; this.files=[]; }
Element.prototype.appendChild=function(c){ this.children.push(c); c.parent=this; c.parentNode=this; return c; };
Element.prototype.removeChild=function(c){ this.children=this.children.filter(function(x){return x!==c;});
  (function drop(n){ if(n._id) delete registry[n._id]; n.children.forEach(drop); })(c); return c; };
Element.prototype.setAttribute=function(k,v){ this.attrs[k]=v; };
Element.prototype.addEventListener=function(e,f){ this.listeners[e]=f; };
Element.prototype.remove=function(){};
Element.prototype.click=function(){};
Object.defineProperty(Element.prototype,'id',{get:function(){return this._id;},set:function(v){this._id=v;registry[v]=this;}});
Object.defineProperty(Element.prototype,'textContent',{
  get:function(){ return this._text + this.children.map(function(c){return c.textContent;}).join(' '); },
  set:function(v){ this._text=String(v); this.children=[]; }});
var panel=new Element('div'); panel.id='sec-db'; panel.style.display='none';
var document={readyState:'complete',addEventListener:function(){},body:new Element('body'),
  getElementById:function(id){ return registry[id]||null; }, createElement:function(t){ return new Element(t); }};
var fetched=%(fetch)s;
var window={fetch:function(){ return Promise.resolve({status:fetched.status,
  clone:function(){ return {json:async function(){ return fetched.body; }}; }}); }};
var restoreNow=%(restore)s; var restoreAfter=%(after)s;
var API={get:async function(p){ calls.push(['GET',p]);
    if(p==='/admin/system/db/restore/status') return restoreNow;
    if(p==='/admin/system/backups') return {backups:[{backup_file:'C:\\Sicherung\\ares-backup-20261212-030000.db',modified_at:'2026-12-12T02:00:00.000Z'}]};
    return {applicable:true, exported:true, current:true, exported_at:'2026-12-12T10:00:00.000Z', warning:null}; },
  post:async function(p,b){ calls.push(['POST',p,b]);
    if(p.indexOf('/cancel')>=0){ restoreNow=restoreAfter; return {status:'ok',cancelled:true}; }
    if(%(reject)s){ var e=new Error('x'); e.detail=%(detail)s; throw e; }
    restoreNow=restoreAfter; return {status:'staged', message:'Die Sicherung wurde geprüft und vorbereitet.'}; }};
function setTimeout(){}
%(source)s
(async function(){
  await window.loadBackupRecovery();
  var bannerBefore=registry['restore-staged-banner'] ? registry['restore-staged-banner'].textContent : null;
  var before=registry['rs-status'].textContent, options=registry['rs-backup'].children.map(function(o){return [o.attrs.value,o.textContent];});
  %(act)s
  process.stdout.write(JSON.stringify({calls:calls, before:before, options:options, form:registry['rs-form'].style.display,
    after:registry['rs-status'].textContent, msg:registry['rs-msg'].textContent,
    banner:registry['restore-staged-banner'] ? registry['restore-staged-banner'].textContent : null,
    bannerBefore:bannerBefore,
    values:[registry['rs-pass'].value, registry['rs-password'].value, registry['rs-confirm'].checked]}));
})();
"""

_IDLE = {"supported": True, "pending": None, "last": None}
_PENDING = {"supported": True, "last": None, "pending": {
    "backup_file_name": "ares-backup-20261212-030000.db", "staged_at": "2026-12-12T10:00:00.000Z"}}
_FILL = """
  registry['rs-backup'].value=%(select)s; registry['rs-path'].value=%(path)s;
  registry['rs-file'].files=%(files)s; registry['rs-pass'].value=%(pass)s;
  registry['rs-password'].value=%(pw)s; registry['rs-confirm'].checked=%(confirm)s;
  await registry['rs-start'].listeners.click();
"""
SELECTED = "C:\\Sicherung\\ares-backup-20261212-030000.db"
RECOVERY_TEXT = '{"format":"ares-recovery-key/1"}'


def _fill(*, select="", path="", with_file=True, passphrase="Sieben gelbe Kraniche", pw="geheim", confirm=True):
    files = ("[{size:%d, text:async function(){return %s;}}]" % (len(RECOVERY_TEXT), json.dumps(RECOVERY_TEXT))
             if with_file else "[]")
    return _FILL % {"select": json.dumps(select), "path": json.dumps(path), "files": files,
                    "pass": json.dumps(passphrase), "pw": json.dumps(pw), "confirm": "true" if confirm else "false"}


BLOCK_TEXT = "Eine Wiederherstellung ist vorbereitet. Bitte Ares jetzt neu starten oder die Wiederherstellung abbrechen."


def _run(tmp_path, *, act, restore=None, after=None, reject=False, detail="x", fetch=None):
    if shutil.which("node") is None:
        pytest.fail("node fehlt: der Modulvertrag ist nicht pruefbar")
    script = tmp_path / "h.js"
    script.write_text(_HARNESS % {
        "source": MODULE.read_text("utf-8"), "restore": json.dumps(restore or _IDLE),
        "after": json.dumps(after or _PENDING), "act": act,
        "fetch": json.dumps(fetch or {"status": 200, "body": {}}),
        "reject": "true" if reject else "false", "detail": json.dumps(detail)}, "utf-8")
    out = subprocess.run(["node", str(script)], capture_output=True, text=True, encoding="utf-8", check=True)
    return json.loads(out.stdout)


def test_restore_from_other_machine_sends_backup_recovery_file_and_passphrase(tmp_path):
    out = _run(tmp_path, act=_fill(path=" E:\\usb\\ares-backup-1.db "))
    assert out["form"] == "grid"
    assert out["options"][0][0] == "" and out["options"][1][0] == SELECTED
    posts = [c for c in out["calls"] if c[0] == "POST"]
    assert posts == [["POST", "/admin/system/db/restore", {
        "backup_file": "E:\\usb\\ares-backup-1.db", "current_password": "geheim",
        "recovery_file": RECOVERY_TEXT, "passphrase": "Sieben gelbe Kraniche"}]]
    assert out["msg"] == "Die Sicherung wurde geprüft und vorbereitet."
    assert "wird beim nächsten Start von Ares eingespielt" in out["after"]
    assert "Bitte Ares jetzt beenden und neu starten" in out["after"]
    assert out["values"] == ["", "", False]


def test_restore_on_same_machine_uses_selected_backup_without_recovery_file(tmp_path):
    out = _run(tmp_path, act=_fill(select=SELECTED, with_file=False, passphrase=""))
    posts = [c for c in out["calls"] if c[0] == "POST"]
    assert posts == [["POST", "/admin/system/db/restore", {"backup_file": SELECTED, "current_password": "geheim"}]]


@pytest.mark.parametrize("kwargs,expected", [
    ({}, "Sicherung wählen"),
    ({"select": SELECTED, "passphrase": ""}, "Passphrase der Wiederherstellungsdatei"),
    ({"select": SELECTED, "pw": ""}, "aktuelle Anmeldepasswort"),
    ({"select": SELECTED, "confirm": False}, "bestätigen"),
])
def test_incomplete_input_never_reaches_the_server(tmp_path, kwargs, expected):
    out = _run(tmp_path, act=_fill(**kwargs))
    assert [c for c in out["calls"] if c[0] == "POST"] == []
    assert expected in out["msg"]


def test_server_refusal_is_shown_and_nothing_is_pending(tmp_path):
    detail = {"code": "RESTORE_CHECKSUM_MISMATCH", "message": "Die Sicherung wurde verändert. Es wurde nichts verändert."}
    out = _run(tmp_path, act=_fill(select=SELECTED), reject=True, detail=detail, after=_IDLE)
    assert out["msg"] == detail["message"]
    assert "eingespielt" not in out["after"]
    assert out["values"] == ["", "", False]


def test_pending_restore_can_be_discarded(tmp_path):
    out = _run(tmp_path, restore=_PENDING, after=_IDLE, act="await registry['rs-cancel'].listeners.click();")
    assert "wird beim nächsten Start von Ares eingespielt" in out["before"]
    assert ["POST", "/admin/system/db/restore/cancel", {}] in out["calls"]
    assert "eingespielt" not in out["after"] and "verworfen" in out["msg"]


def test_persistent_banner_while_staged_and_gone_after_cancel(tmp_path):
    out = _run(tmp_path, restore=_PENDING, after=_IDLE,
               act="await registry['restore-staged-cancel'].listeners.click();")
    assert BLOCK_TEXT in out["bannerBefore"] and "Wiederherstellung abbrechen" in out["bannerBefore"]
    assert ["POST", "/admin/system/db/restore/cancel", {}] in out["calls"]
    assert out["banner"] is None
    # Ohne vorbereitete Wiederherstellung kein Banner; nach dem Vorbereiten erscheint es.
    out = _run(tmp_path, act=_fill(select=SELECTED, with_file=False, passphrase=""))
    assert out["bannerBefore"] is None and BLOCK_TEXT in out["banner"]


def test_refused_write_shows_the_banner_with_the_server_text(tmp_path):
    """Auch ohne Admin-Maske: lehnt der Server eine Aenderung mit dem Sperrcode ab,
    erscheint das Banner; andere 409 loesen es nicht aus."""
    act = "await window.fetch('/clients', {method:'POST'}); await new Promise(function(r){ setImmediate(r); });"
    blocked = {"status": 409, "body": {"detail": {"code": "RESTORE_STAGED_WRITES_BLOCKED", "message": BLOCK_TEXT}}}
    assert BLOCK_TEXT in _run(tmp_path, act=act, fetch=blocked)["banner"]
    other = {"status": 409, "body": {"detail": {"code": "CONFLICT", "message": "x"}}}
    assert _run(tmp_path, act=act, fetch=other)["banner"] is None


def test_banner_text_matches_the_server_message():
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from core.middleware import RESTORE_STAGED_CODE, RESTORE_STAGED_MESSAGE
    assert RESTORE_STAGED_MESSAGE == BLOCK_TEXT and RESTORE_STAGED_CODE == "RESTORE_STAGED_WRITES_BLOCKED"
    source = MODULE.read_text("utf-8")
    assert BLOCK_TEXT in source and RESTORE_STAGED_CODE in source


def test_last_result_and_unsupported_mode_are_shown(tmp_path):
    applied = {"supported": True, "pending": None, "last": {
        "status": "applied", "backup_file_name": "ares-backup-1.db", "at": "2026-12-12T10:05:00Z",
        "safety_copy": "pre-restore-20261212-100500"}}
    out = _run(tmp_path, restore=applied, act="")
    assert "Zuletzt eingespielt" in out["before"] and "pre-restore-20261212-100500" in out["before"]
    failed = {"supported": True, "pending": None, "last": {"status": "failed", "reason": "RESTORE_STAGED_FILE_MISMATCH"}}
    out = _run(tmp_path, restore=failed, act="")
    assert "nicht eingespielt" in out["before"] and "Der bisherige Stand ist unverändert" in out["before"]
    out = _run(tmp_path, restore={"supported": False, "pending": None, "last": None}, act="")
    assert out["form"] == "none" and "Betreiber" in out["before"]


def test_role_table_lists_the_restore_endpoints():
    table = (ROOT / "frontend" / "role-workspaces.js").read_text("utf-8")
    for endpoint in ("GET /admin/system/db/restore/status", "POST /admin/system/db/restore",
                     "POST /admin/system/db/restore/cancel"):
        assert endpoint in table
