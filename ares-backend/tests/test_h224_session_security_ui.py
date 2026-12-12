"""H-224 (Sicherheits- und Rollen-Vollaudit): frontend/session-security.js in Node.

1. Rolle "Lesend": Schreibaufrufe werden nicht gesendet (Knopf-Rundgang: ~130
   abgewiesene Hintergrund-Schreibversuche), Lesen und eigene Konto-Pfade bleiben frei.
2. Leerlauf-Sperre nach 30 Minuten: Server-Abmeldung, Tokens geraeumt, Anmeldung.
3. Zwischenablage: Geheimnisse werden nach 60 s geleert, anderes nicht.
"""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from tests.monolith_source import FRONTEND_DIR

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="Node.js fehlt")

PRELUDE = r"""
var sent = [];
var currentUser = null;
var loginShown = null;
var API = {
  token: 't', refresh: 'r',
  fetch: function (path, options) { sent.push([String((options && options.method) || 'GET'), path]); return Promise.resolve({ok: true}); },
  post: function (path, body) { return this.fetch(path, {method: 'POST', body: JSON.stringify(body)}); },
  setToken: function (t) { this.token = t; return Promise.resolve(); },
  setRefreshToken: function (t) { this.refresh = t; return Promise.resolve(); },
};
function showLogin(message) { loginShown = message; }
var clip = { value: '', written: [], writeText: function (t) { this.value = String(t); this.written.push(t); return Promise.resolve(); },
            readText: function () { return Promise.resolve(this.value); } };
Object.defineProperty(globalThis, "navigator", { value: { clipboard: clip }, configurable: true, writable: true });
var timers = [];
globalThis.setTimeout = function (fn, ms) { timers.push({fn: fn, ms: ms}); return timers.length; };
globalThis.clearTimeout = function (id) { if (timers[id - 1]) timers[id - 1].fn = null; };
"""


def _run(scenario: str):
    module = (FRONTEND_DIR / "session-security.js").read_text(encoding="utf-8")
    script = (
        PRELUDE + "\n" + module + "\n"
        + "(async function(){ var S = globalThis.AresSessionSecurity;\n" + scenario
        + "\n})().then(function(r){ process.stdout.write(JSON.stringify(r)); },"
        + " function(e){ process.stdout.write(JSON.stringify({error: String(e && e.message || e)})); });"
    )
    proc = subprocess.run([NODE, "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_readonly_role_sends_no_writes_but_reads_and_own_account():
    out = _run(r"""
      S.installReadonlyGuard(API);
      currentUser = {id: 'u-ro', role: 'readonly'};
      var blocked = 0;
      for (var call of [['POST', '/mandates/m/triggers/system-refresh'], ['PUT', '/mandates/m/advisory-log/x'],
                        ['DELETE', '/clients/c']]) {
        try { await API.fetch(call[1], {method: call[0]}); } catch (e) { if (e.status === 403 && e.readonlyScope) blocked++; }
      }
      await API.fetch('/clients');
      await API.fetch('/auth/logout', {method: 'POST'});
      await API.fetch('/users/u-ro/password', {method: 'PUT'});
      currentUser = {id: 'u-adv', role: 'advisor'};
      await API.fetch('/mandates/m/triggers/system-refresh', {method: 'POST'});
      return {blocked: blocked, sent: sent};
    """)
    assert out["blocked"] == 3
    assert out["sent"] == [["GET", "/clients"], ["POST", "/auth/logout"], ["PUT", "/users/u-ro/password"],
                           ["POST", "/mandates/m/triggers/system-refresh"]]


def test_idle_lock_logs_out_on_server_and_shows_login():
    out = _run(r"""
      currentUser = {id: 'u', role: 'advisor'};
      S._setLastActivityForTest(Date.now());
      var early = S.idleCheck(API, Date.now() + S.IDLE_LIMIT_MS - 1000);
      var locked = await S.lockForIdle(API);
      return {early: early, locked: locked, sent: sent, token: API.token, refresh: API.refresh,
              user: currentUser, login: loginShown};
    """)
    assert out["early"] is False and out["locked"] is True
    assert out["sent"] == [["POST", "/auth/logout"]]
    assert out["token"] is None and out["refresh"] is None and out["user"] is None
    assert "30 Minuten" in out["login"]


def test_idle_check_triggers_after_thirty_minutes():
    out = _run(r"""
      currentUser = {id: 'u', role: 'advisor'};
      S._setLastActivityForTest(0);
      var fired = S.idleCheck(API, S.IDLE_LIMIT_MS + 1);
      await new Promise(function (r) { r(); });
      return {fired: fired};
    """)
    assert out["fired"] is True


def test_clipboard_secret_is_cleared_after_sixty_seconds_other_text_is_not():
    out = _run(r"""
      globalThis.__2faSecret = 'JBSWY3DPEHPK3PXP';
      S.installClipboardGuard(navigator.clipboard);
      await navigator.clipboard.writeText('JBSWY3DPEHPK3PXP');
      var scheduled = timers.filter(function (t) { return t.fn; }).map(function (t) { return t.ms; });
      for (var t of timers) { if (t.fn) await t.fn(); }
      var afterSecret = navigator.clipboard.written.slice();
      timers = [];
      await navigator.clipboard.writeText('Mandat M-1');
      return {scheduled: scheduled, afterSecret: afterSecret, plainScheduled: timers.length};
    """)
    assert out["scheduled"] == [60000]
    assert out["afterSecret"] == ["JBSWY3DPEHPK3PXP", ""]
    assert out["plainScheduled"] == 0


def test_clipboard_is_not_cleared_when_user_copied_something_else_meanwhile():
    """C-H225-02: fremder, zwischenzeitlich kopierter Inhalt bleibt erhalten."""
    out = _run(r"""
      globalThis.__2faSecret = 'JBSWY3DPEHPK3PXP';
      S.installClipboardGuard(navigator.clipboard);
      await navigator.clipboard.writeText('JBSWY3DPEHPK3PXP');
      navigator.clipboard.value = 'Inhalt aus anderer Anwendung';   // nicht ueber den Wrapper
      for (var t of timers) { if (t.fn) await t.fn(); }
      return {value: navigator.clipboard.value, written: navigator.clipboard.written};
    """)
    assert out["value"] == "Inhalt aus anderer Anwendung"
    assert out["written"] == ["JBSWY3DPEHPK3PXP"]


def test_clipboard_unreadable_means_nothing_is_deleted():
    out = _run(r"""
      globalThis.__2faSecret = 'JBSWY3DPEHPK3PXP';
      navigator.clipboard.readText = function () { return Promise.reject(new Error('NotAllowedError')); };
      S.installClipboardGuard(navigator.clipboard);
      await navigator.clipboard.writeText('JBSWY3DPEHPK3PXP');
      for (var t of timers) { if (t.fn) await t.fn(); }
      return {written: navigator.clipboard.written};
    """)
    assert out["written"] == ["JBSWY3DPEHPK3PXP"]


def test_desktop_bridge_compares_in_main_process_renderer_never_reads():
    out = _run(r"""
      var asked = [];
      globalThis.desktop = { clearClipboardIfEquals: function (v) { asked.push(v); return Promise.resolve(); } };
      var reads = 0;
      navigator.clipboard.readText = function () { reads++; return Promise.resolve(''); };
      globalThis.__2faSecret = 'JBSWY3DPEHPK3PXP';
      S.installClipboardGuard(navigator.clipboard);
      await navigator.clipboard.writeText('JBSWY3DPEHPK3PXP');
      for (var t of timers) { if (t.fn) await t.fn(); }
      return {asked: asked, reads: reads, written: navigator.clipboard.written};
    """)
    assert out == {"asked": ["JBSWY3DPEHPK3PXP"], "reads": 0, "written": ["JBSWY3DPEHPK3PXP"]}
