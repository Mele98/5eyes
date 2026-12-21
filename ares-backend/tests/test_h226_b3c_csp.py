"""H-226 B3c (AC-37): Content-Security-Policy ohne Inline-Skripte.

Statische Vertraege (der Browser-Nachweis steht in test_livetest_b3c_csp_ui.py):

* ``ares.html`` enthaelt kein Inline-Skript; alle Skripte haben ``src``;
* keine Inline-Handler (``on<ereignis>=``) im Frontend -- weder im HTML noch in
  per JS erzeugtem HTML noch per ``setAttribute('on…')``;
* CSP (Meta-Tag der Desktop-App, Header der Middleware, Serverprofil):
  ``script-src`` ohne ``'unsafe-inline'``/``'unsafe-eval'``; im Serverprofil
  verhindert eine abgeschwaechte CSP den Start;
* Ereignis-Verteiler ohne ``eval``/``Function``; jeder statische
  ``x-<ereignis>``-Text wird vom echten Parser angenommen und nennt nur Namen der
  Positivliste; die Positivliste ist aktuell und jeder Name ist eine im
  Frontend deklarierte Funktion; der Parser weist fremde Ausdruecke ab;
* der Verteiler ist im ``<head>`` vor den App-Skripten eingebunden und
  paketiert.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
FRONT = REPO / "ares-desktop" / "frontend"
# Rohlesen gewollt: geprueft wird die ausgelieferte Datei selbst (kein Inline-Skript).
HTML = (FRONT / "ares.html").read_text(encoding="utf-8")
DISPATCHER = (FRONT / "ares-actions.js").read_text(encoding="utf-8")
ALLOWED = re.findall(r'^    "([^"]+)"', DISPATCHER, re.M)
INLINE_HANDLER = re.compile(r"(?:^|[\s\"'+])on(?:click|dblclick|change|input|keydown|keyup|keypress|submit|blur|focus|"
                            r"toggle|load|error|mouse\w+|pointer\w+|touch\w+|drag\w*|drop|wheel|scroll|contextmenu)"
                            r"\s*=\s*\\?[\"']", re.I)

_NODE_CHECK = r"""
global.window = {console: {error(){}, warn(){}}};
global.document = {addEventListener: function(){}};
require(process.argv[1]);
const parse = window.AresActions.parse;
const codes = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const out = {ok: [], bad: []};
for (const code of codes) {
  try { out.ok.push(parse(code).map((s) => s.name)); } catch (e) { out.bad.push(code); }
}
process.stdout.write(JSON.stringify(out));
"""


def _sources() -> dict[str, str]:
    files = [FRONT / "ares.html"] + sorted(FRONT.glob("*.js"))
    return {p.name: p.read_text(encoding="utf-8") for p in files}


def _script_src(policy: str) -> str:
    return next(part for part in policy.split(";") if part.strip().startswith("script-src")).strip()


def _parse_all(codes: list[str]) -> dict:
    if shutil.which("node") is None:
        pytest.skip("node nicht verfuegbar")
    proc = subprocess.run(["node", "-e", _NODE_CHECK, str(FRONT / "ares-actions.js")], input=json.dumps(codes),
                          capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def _static_codes() -> list[str]:
    codes = []
    for name, text in _sources().items():
        if name == "ares-actions.js":
            continue
        for m in re.finditer(r"x-(?:click|change|input|keydown|keyup|blur|toggle|submit|focus)=(\\?[\"'])([\s\S]*?)\1",
                             text):
            code = m.group(2)
            if re.search(r"'\s*\+|\"\s*\+|\$\{", code):
                continue  # erzeugt (xCall bzw. fester Aufruf-Text aus einer Variablen)
            code = code.replace("\\'", "'").replace('\\"', '"')
            code = code.replace("&quot;", '"').replace("&#39;", "'").replace("&amp;", "&")
            codes.append(code)
    return codes


def test_monolith_has_no_inline_script():
    tags = re.findall(r"<script\b[^>]*>", HTML, re.I)
    assert tags and all(re.search(r"\bsrc=", tag) for tag in tags), [t for t in tags if "src=" not in t]


def test_no_inline_event_handlers_anywhere():
    found = []
    for name, text in _sources().items():
        if name == "ares-actions.js":
            text = text.split("*/", 1)[1]  # Kopfkommentar beschreibt die fruehere Form
        for line_no, line in enumerate(text.splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith(("//", "*", "/*")):
                continue
            if INLINE_HANDLER.search(line) or re.search(r"setAttribute\(\s*['\"]on[a-z]+['\"]", line):
                found.append(f"{name}:{line_no}: {stripped[:120]}")
    assert not found, "\n".join(found)


def test_policies_forbid_inline_and_eval_scripts():
    meta = HTML.split('http-equiv="Content-Security-Policy" content="', 1)[1].split('"', 1)[0]
    sys.path.insert(0, str(REPO / "ares-backend"))
    from core.middleware import DEFAULT_CSP_POLICY, SERVER_CSP_POLICY

    for policy in (meta, DEFAULT_CSP_POLICY, SERVER_CSP_POLICY):
        script_src = _script_src(policy)
        assert "'unsafe-inline'" not in script_src and "'unsafe-eval'" not in script_src, script_src


def test_dispatcher_never_evaluates_code_and_only_calls_allowed_names():
    code = DISPATCHER.split("*/", 1)[1]
    assert "eval(" not in code and "new Function" not in code and "Function(" not in code
    assert "if (!ALLOWED[name]) return null;" in code


def test_every_static_handler_text_parses_and_uses_allowed_names():
    codes = _static_codes()
    assert len(codes) > 500  # Positivkontrolle: wirklich umgestellt
    result = _parse_all(codes)
    assert result["bad"] == []
    used = {n for names in result["ok"] for n in names if not n.startswith("$")}
    assert used <= set(ALLOWED), sorted(used - set(ALLOWED))


_ATTR = re.compile(r"x-(?:click|change|input|keydown|keyup|blur|toggle|submit|focus)=(\\?[\"'])([\s\S]*?)\1")
_LEADING_CALL = re.compile(r"(?:^|;)\s*([A-Za-z_][\w]*(?:\.[A-Za-z_][\w]*)*)\(")


def _names_in_generated_handlers() -> dict[str, str]:
    """Namen, die erzeugte Handler-Texte aufrufen, unabhaengig vom Generator
    gelesen: ``x-click="fn(' + i + ')"`` (fester Name, erzeugte Argumente) und
    ``xCall('fn', …)``."""
    names: dict[str, str] = {}
    for file_name, text in _sources().items():
        if file_name == "ares-actions.js":
            continue
        for m in _ATTR.finditer(text):
            code = m.group(2).replace("\\'", "'").replace('\\"', '"')
            if not re.search(r"'\s*\+|\"\s*\+|\$\{", code):
                continue  # statisch: test_every_static_handler_text_parses_and_uses_allowed_names
            line = text[: m.start()].count("\n") + 1
            for name in _LEADING_CALL.findall(code):
                names.setdefault(name, f"{file_name}:{line}")
        for m in re.finditer(r"xCall\(\s*'([^']+)'", text):
            names.setdefault(m.group(1), f"{file_name}:{text[: m.start()].count(chr(10)) + 1}")
    return names


def test_every_generated_handler_calls_an_allowed_name():
    """K-42 (H-282): ``x-click="savePrivacyOwnerField(' + i + ')"`` und die drei
    Override-Knoepfe fehlten in der Positivliste -- der Verteiler verwarf den
    Klick still. Jeder Name in erzeugten Handler-Texten muss erlaubt sein."""
    names = _names_in_generated_handlers()
    # Positivkontrolle: die vier Faelle aus K-42 werden hier wirklich gelesen.
    assert {"savePrivacyOwnerField", "eligOverrideRequest", "eligOverrideApprove",
            "eligOverrideAttest"} <= set(names)
    missing = {n: where for n, where in names.items() if n not in ALLOWED}
    assert not missing, missing


_NODE_CLICK = r"""
const calls = [];
const listeners = {};
global.window = {console: {error(e){ calls.push(['error', String(e)]); }, warn(){ calls.push(['warn', [...arguments].join(' ')]); }}};
global.document = {addEventListener(type, fn){ listeners[type] = fn; }};
require(process.argv[1]);
const codes = JSON.parse(require('fs').readFileSync(0, 'utf8'));
for (const code of codes) {
  const name = code.slice(0, code.indexOf('('));
  window[name] = function(){ calls.push([name, [...arguments]]); };
  const el = {nodeType: 1, parentElement: null,
              hasAttribute(a){ return a === 'x-click'; }, getAttribute(a){ return a === 'x-click' ? code : null; }};
  listeners.click({type: 'click', target: el, stopPropagation(){}, preventDefault(){}});
}
process.stdout.write(JSON.stringify(calls));
"""


def test_k42_buttons_reach_their_function_through_the_dispatcher():
    """Echter Durchlauf durch den Verteiler: Klick auf die in K-42 toten Knoepfe
    ruft die Funktion mit den eingesetzten Zahlen auf (keine Warnung
    «nicht erlaubt»)."""
    if shutil.which("node") is None:
        pytest.skip("node nicht verfuegbar")
    codes = ["savePrivacyOwnerField(3)", "eligOverrideRequest(0)", "eligOverrideApprove(1,2)",
             "eligOverrideAttest(1,0)"]
    proc = subprocess.run(["node", "-e", _NODE_CLICK, str(FRONT / "ares-actions.js")], input=json.dumps(codes),
                          capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == [["savePrivacyOwnerField", [3]], ["eligOverrideRequest", [0]],
                                       ["eligOverrideApprove", [1, 2]], ["eligOverrideAttest", [1, 0]]]


def test_generated_handler_arguments_keep_their_type():
    """Frueher ungequotet eingesetzte Wahrheitswerte bleiben Wahrheitswerte
    (``'false'`` als Text waere wahr), und kodierte Attributwerte werden nicht
    ungedecodet weitergereicht."""
    every = "\n".join(text for name, text in _sources().items() if name != "ares-actions.js")
    assert not re.search(r"xCall\([^)]*\?\s*'(?:true|false)'", every)
    assert "xCall('provToggleVvLicense',t.id,!!vvLicensed)" in every
    assert "xCall('adminToggleFundActive',pid,!!isActive)" in every
    assert "this.getAttribute(\\'data-allocation-group" not in every


def test_parser_rejects_foreign_expressions():
    result = _parse_all(['eval("x")+1', "fn(alert(1))", "fn('a\\'b')", "fn(window)", "fn();x=1", "fn(this.foo)",
                         "fn(`x`)", "a.b.c", "fn(document.cookie)"])
    assert result["ok"] == [] and len(result["bad"]) == 9


def test_allowlist_is_current_and_names_are_declared_functions():
    check = subprocess.run([sys.executable, str(REPO / "scripts" / "gen_ares_actions_allowlist.py"), "--check"],
                           capture_output=True, text=True)
    assert check.returncode == 0, check.stdout + check.stderr
    every = "\n".join(_sources().values())
    undeclared = [n for n in ALLOWED if "." not in n
                  and not re.search(r"(?:^|[\s;{}()])(?:async\s+)?function\s+" + re.escape(n) + r"\s*\(", every, re.M)]
    assert not undeclared, undeclared
    assert {n for n in ALLOWED if "." in n} <= {"window.print"}


def test_dispatcher_is_loaded_early_and_packaged():
    head = HTML.split("</head>", 1)[0]
    assert '<script src="./ares-actions.js"></script>' in head
    assert HTML.index('<script src="./ares-actions.js"></script>') < HTML.index('<script src="./ares-main-01.js">')
    files = json.loads((REPO / "ares-desktop" / "package.json").read_text(encoding="utf-8"))["build"]["files"]
    assert "frontend/ares-actions.js" in files


def test_server_profile_serves_the_strict_policy_and_refuses_a_weakened_one(monkeypatch):
    """Serverprofil: CSP ohne Desktop-Ausnahmen; abgeschaltete oder
    abgeschwaechte CSP verhindert den Start (SECURITY_HEADERS_WEAKENED)."""
    from fastapi.testclient import TestClient
    from pydantic import ValidationError

    from config import settings
    from core.middleware import SERVER_CSP_POLICY, csp_script_src_is_strict
    from main import app
    from tests.test_h226_b1_server_profile import _settings

    assert csp_script_src_is_strict(SERVER_CSP_POLICY)
    assert "null" not in SERVER_CSP_POLICY and "app://" not in SERVER_CSP_POLICY
    assert not csp_script_src_is_strict("default-src 'self'; script-src 'self' 'unsafe-inline'")
    assert not csp_script_src_is_strict("default-src 'self' 'unsafe-eval'")
    monkeypatch.setattr(settings, "server_profile", True, raising=False)
    monkeypatch.setattr(settings, "csp_policy", "", raising=False)
    response = TestClient(app).get("/health")
    assert response.headers["Content-Security-Policy"] == SERVER_CSP_POLICY
    assert _settings().server_profile
    for overrides in ({"csp_enabled": False}, {"csp_policy": "default-src 'self'; script-src 'self' 'unsafe-inline'"}):
        with pytest.raises(ValidationError) as exc:
            _settings(**overrides)
        assert "SECURITY_HEADERS_WEAKENED" in str(exc.value)
