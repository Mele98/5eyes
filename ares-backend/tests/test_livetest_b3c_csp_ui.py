"""H-226 B3c (AC-37): die App laeuft unter einer CSP ohne Inline-Skripte.

Isoliertes Backend, echte App ``/app/ares.html`` im echten Browser:

* der ausgelieferte CSP-Header und das Meta-Tag erlauben Skripte nur aus
  eigenen Dateien (kein ``'unsafe-inline'``, kein ``'unsafe-eval'``);
* Anmeldung, Kundenanlage, alle Hauptschritte, Administration und einige
  Bedienelemente (Klick, Eingabe, Tastatur, Details-Umschalter) funktionieren
  ueber den Ereignis-Verteiler -- ohne eine einzige CSP-Verletzung und ohne
  Skriptfehler;
* ein injiziertes Inline-Skript bzw. ein Inline-Handler wird vom Browser
  blockiert, ein injiziertes ``x-click`` mit nicht erlaubter Funktion
  bewirkt nichts.

Pflichtlauf im CI-Job «Frontend Reporting Tests».
"""
from __future__ import annotations

import urllib.request
from pathlib import Path

import pytest

from tests.test_livetest_k2_kernkette_ui import CLOSE, PWD, USER, _Api, _open, _sync_api
from tests.test_livetest_kern_integration_r2 import _backend

BACKEND = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def server():
    _sync_api()
    with _backend(frozen=False) as srv:
        yield srv


def test_ci_runs_this_ui_test_with_playwright_required():
    workflow = (BACKEND.parent / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    job = workflow[workflow.index("\n  vitest:"):]
    assert "tests/test_livetest_b3c_csp_ui.py" in job
    assert 'ARES_REQUIRE_PLAYWRIGHT: "1"' in job


def _script_src(policy: str) -> str:
    return next(part for part in policy.split(";") if part.strip().startswith("script-src")).strip()


def test_served_policy_has_no_inline_scripts(server):
    with urllib.request.urlopen(server["base"] + "/app/ares.html", timeout=60) as resp:
        header = resp.headers.get("Content-Security-Policy", "")
        body = resp.read().decode("utf-8")
    assert header, "CSP-Header fehlt"
    script_src = _script_src(header)
    assert "'unsafe-inline'" not in script_src and "'unsafe-eval'" not in script_src, script_src
    meta = body.split('http-equiv="Content-Security-Policy" content="', 1)[1].split('"', 1)[0]
    assert "'unsafe-inline'" not in _script_src(meta)


def test_app_works_without_csp_violations(server):
    sync_api = _sync_api()
    _Api(server["base"]).login()  # Ersteinrichtung bzw. Anmeldung des Testkontos
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            violations, errors = [], []
            # Verletzungen meldet Chromium mit "violates" bzw. "Refused to"; Hinweise zu
            # unbekannten Quellen (app://. der Desktop-Huelle) sind keine.
            page.on("console", lambda msg: violations.append(msg.text) if ("violates" in msg.text or "Refused to" in msg.text) else None)
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            _open(page, server["base"], sync_api)
            page.fill("#login-username", USER)
            page.fill("#login-password", PWD)
            page.press("#login-password", "Enter")  # Tastatur-Handler ueber den Verteiler
            page.wait_for_function("() => typeof currentUser !== 'undefined' && !!currentUser", timeout=30000)
            page.wait_for_timeout(1500)
            page.evaluate(CLOSE)
            for step in ("sd", "vg", "cf", "rp", "al", "rv"):
                page.evaluate(f"go('{step}')")
                page.wait_for_timeout(700)
                page.evaluate(CLOSE)
            page.evaluate("openAdminModal()")
            page.wait_for_selector("#asec-dual-control", state="attached", timeout=15000)
            page.click("#asec-dual-control")
            page.wait_for_selector("#dc-form", timeout=15000)
            # ein statischer Knopf mit x-click (Administration schliessen o. ae.)
            clicked = page.evaluate("""() => {
              const b = document.querySelector('#m-admin [x-click]');
              if (!b) return null;
              b.click();
              return b.getAttribute('x-click');
            }""")
            assert clicked, "kein x-click-Knopf in der Administration gefunden"
            page.wait_for_timeout(500)
            assert violations == [], violations  # die App selbst verletzt die CSP nie
            assert errors == [], errors
            # Injektion: Inline-Skript und Inline-Handler werden blockiert,
            # ein nicht erlaubter Name im Verteiler bewirkt nichts.
            page.evaluate("""() => {
              window.__injected = 0;
              const s = document.createElement('script');
              s.textContent = 'window.__injected = 1;';
              document.body.appendChild(s);
              const b = document.createElement('button');
              b.id = 'inj-inline';
              b.setAttribute('onclick', 'window.__injected = 2;');
              document.body.appendChild(b);
              b.click();
              const c = document.createElement('button');
              c.id = 'inj-data';
              c.setAttribute('x-click', "eval('window.__injected = 3')");
              document.body.appendChild(c);
              c.click();
            }""")
            page.wait_for_timeout(500)
            assert page.evaluate("window.__injected") == 0
            assert violations, "Gegenprobe: der Browser hat die Injektion nicht als CSP-Verletzung gemeldet"
        finally:
            browser.close()
