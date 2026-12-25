"""K-45 / UX-04: Ersatzcode bei der Anmeldung und Feldreihenfolge der 2FA-Einrichtung.

Im echten Browser gegen ein isoliertes Backend:

* Einrichtung: "Aktuelles Passwort" und "Code aus der App" sind je eine Einheit
  (Label per for/id verknuepft, Label direkt ueber seinem Feld), Tab fuehrt vom
  Passwort zum Code. Die technische Einrichtungsadresse (otpauth://...) steht
  nicht im Klartext, der Schluessel erst nach "Manuell einrichten".
* 2FA wird ueber die Oberflaeche aktiviert, die ausgegebenen Ersatzcodes
  werden gelesen; nach dem Abmelden bleibt die normale Eingabe sechsstellig,
  "Ersatzcode verwenden" nimmt einen synthetischen Code in voller Laenge (11
  Zeichen mit Bindestrich) an, und ein echter Ersatzcode wird ungekuerzt
  gesendet und meldet an.

Vorher: Feld mit maxlength=6, kein Wechsel, Passwortfeld zwischen
Code-Beschriftung und Codefeld, otpauth-Adresse im Klartext.
Pflichtlauf im CI-Job «Frontend Reporting Tests».
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from services import totp
from tests.test_livetest_k2_kernkette_ui import PWD, USER, _Api, _open, _sync_api
from tests.test_livetest_kern_integration_r2 import _backend

BACKEND = Path(__file__).resolve().parents[1]

ORDER = """() => {
  const ids = ['m-2fa-pw', 'm-2fa-code'];
  const out = [];
  for (const id of ids) {
    const input = document.getElementById(id);
    const label = document.querySelector('label[for="' + id + '"]');
    if (!input || !label) return 'fehlt: ' + id;
    out.push(label, input);
  }
  for (let i = 0; i + 1 < out.length; i++) {
    if (!(out[i].compareDocumentPosition(out[i + 1]) & Node.DOCUMENT_POSITION_FOLLOWING)) return 'Reihenfolge';
  }
  // Einheit: Label und Feld haben denselben Eltern-Container
  if (out[0].parentNode !== out[1].parentNode || out[2].parentNode !== out[3].parentNode) return 'keine Einheit';
  return 'ok';
}"""


@pytest.fixture(scope="module")
def server():
    _sync_api()
    with _backend(frozen=False) as srv:
        yield srv


def test_ci_runs_this_ui_test_with_playwright_required():
    workflow = (BACKEND.parent / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    job = workflow[workflow.index("\n  vitest:"):]
    assert "tests/test_livetest_k45_backup_code_login_ui.py" in job
    assert 'ARES_REQUIRE_PLAYWRIGHT: "1"' in job


def _login_form(page):
    page.wait_for_selector("#login-username", state="visible", timeout=30000)
    page.fill("#login-username", USER)
    page.fill("#login-password", PWD)
    page.press("#login-password", "Enter")


def test_setup_order_and_backup_code_login(server):
    sync_api = _sync_api()
    _Api(server["base"]).login()
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1366, "height": 900})
            errors: list[str] = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            logins: list[dict] = []
            page.on("request", lambda req: logins.append(json.loads(req.post_data or "{}"))
                    if req.url.endswith("/auth/login") and req.method == "POST" else None)
            _open(page, server["base"], sync_api)
            _login_form(page)
            page.wait_for_function("() => typeof currentUser !== 'undefined' && !!currentUser", timeout=30000)
            page.wait_for_timeout(1000)
            if not page.is_visible("#m-2fa-code"):
                page.evaluate("open2faSetup(false)")
            page.wait_for_selector("#m-2fa-code", state="visible", timeout=15000)
            # andere Erstdialoge (z. B. Firmenfrage) schliessen, nur die 2FA-Einrichtung bleibt
            page.evaluate("document.querySelectorAll('.overlay.open').forEach(function(o){if(o.id!=='m-2fa')o.classList.remove('open');})")

            # 1. Einrichtung: keine Einrichtungsadresse im Klartext, Schluessel eingeklappt.
            body_text = page.inner_text("#m-2fa-body")
            assert "otpauth" not in body_text
            secret = page.evaluate("window.__2faSecret")
            has_qr = page.locator("#m-2fa-body img").count() > 0
            if has_qr:
                assert secret not in body_text
                page.click("#m-2fa-manual summary")
                assert secret in page.inner_text("#m-2fa-body")

            # 2. Reihenfolge und Verknuepfung: Passwort-Einheit, dann Code-Einheit.
            assert page.evaluate(ORDER) == "ok"
            assert page.get_by_label("Aktuelles Passwort (zur Bestätigung)").get_attribute("id") == "m-2fa-pw"
            assert page.get_by_label("Code aus der App").get_attribute("id") == "m-2fa-code"
            page.focus("#m-2fa-pw")
            page.keyboard.press("Tab")
            assert page.evaluate("document.activeElement.id") == "m-2fa-code"

            # 3. Ueber die Oberflaeche aktivieren, Ersatzcodes lesen.
            page.fill("#m-2fa-pw", PWD)
            page.fill("#m-2fa-code", totp.totp_at(secret, time.time()))
            page.click('#m-2fa-body button:has-text("2FA aktivieren")')
            page.wait_for_function("() => !!window.__recoveryCodes", timeout=15000)
            codes = page.evaluate("window.__recoveryCodes").split("\n")
            assert len(codes[0]) == 11 and codes[0][5] == "-"

            # 4. Abmelden, neu anmelden: normale Eingabe bleibt sechsstellig.
            page.evaluate("doLogout()")
            page.wait_for_timeout(1500)
            _open(page, server["base"], sync_api)
            _login_form(page)
            page.wait_for_selector("#login-2fa-row", state="visible", timeout=15000)
            assert page.get_attribute("#login-totp", "maxlength") == "6"
            assert page.get_by_label("2FA-Code (Authenticator)").get_attribute("id") == "login-totp"

            # 5. Wechsel auf Ersatzcode: synthetischer Code in voller Laenge.
            page.click("#login-2fa-mode")
            assert page.evaluate("document.activeElement.id") == "login-totp"
            assert page.get_by_label("Ersatzcode (Backup-Code)").get_attribute("id") == "login-totp"
            page.keyboard.type("abcde-12345x")
            assert page.input_value("#login-totp") == "abcde-12345"
            page.fill("#login-totp", "")

            # 6. Echter Ersatzcode: ungekuerzt gesendet, Anmeldung gelingt.
            logins.clear()
            page.keyboard.type(codes[0])
            assert page.input_value("#login-totp") == codes[0]
            page.press("#login-totp", "Enter")
            page.wait_for_function("() => typeof currentUser !== 'undefined' && !!currentUser", timeout=30000)
            assert logins and logins[-1].get("totp_code") == codes[0]

            # 7. Zurueck zum App-Code: Feld wieder sechsstellig (Gegenprobe des Wechsels).
            page.evaluate("doLogout()")
            page.wait_for_timeout(1500)
            _open(page, server["base"], sync_api)
            _login_form(page)
            page.wait_for_selector("#login-2fa-row", state="visible", timeout=15000)
            page.click("#login-2fa-mode")
            page.click("#login-2fa-mode")
            assert page.get_attribute("#login-totp", "maxlength") == "6"
            page.keyboard.type("1234567")
            assert page.input_value("#login-totp") == "123456"
            assert errors == []
        finally:
            browser.close()
