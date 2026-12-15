"""K-44 / UX-03: "Passwort vergessen?" im echten Browser.

Vorher oeffnete der Link den Standarddialog ``#m-reset`` (Ebene 500) HINTER
der Anmeldung (``#login-overlay``, Ebene 9999): das Feld existierte, der
Treffer in seiner Mitte gehoerte aber zur Anmeldung -- nicht anklickbar.

Jetzt ist die Passwort-Hilfe eine eigene Ansicht in der Anmeldung
(``login-password-help.js``). Geprueft wird im isolierten Backend mit der
echten App:

* Klick und Enter auf den Link oeffnen ein tatsaechlich anklickbares Feld
  (``elementFromPoint`` in der Feldmitte ist das Feld selbst), der Fokus
  steht im Feld;
* Tab und Umschalt+Tab bleiben in der sichtbaren Ansicht;
* Escape und "Zurück zur Anmeldung" schliessen die Ansicht und geben den
  Fokus an den ausloesenden Link zurueck;
* eine leere Eingabe erklaert den Fehler und sendet nichts;
* ein gueltiges Testformat erzeugt genau EINE Anfrage. Die Anfrage faengt der
  Test ab (Testdienst, kein echter Versand); angezeigt wird die bestehende
  neutrale Antwort.

Pflichtlauf im CI-Job «Frontend Reporting Tests».
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.test_livetest_k2_kernkette_ui import _Api, _open, _sync_api
from tests.test_livetest_kern_integration_r2 import _backend

BACKEND = Path(__file__).resolve().parents[1]
FIELD = 'input[placeholder="Benutzername oder E-Mail"]'
LINK = 'a:has-text("Passwort vergessen?")'
GENERIC = "Falls ein Konto existiert, wurde eine Reset-Anleitung an die hinterlegte E-Mail gesendet."

HIT_IS_FIELD = """(sel) => {
  const el = Array.from(document.querySelectorAll(sel)).find(e => e.offsetParent !== null);
  if (!el) return 'kein sichtbares Feld';
  const r = el.getBoundingClientRect();
  const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
  return hit === el ? 'ok' : ('Treffer: ' + (hit ? (hit.id || hit.tagName) : 'nichts'));
}"""

ACTIVE_IN_VIEW = """() => {
  const a = document.activeElement;
  const view = document.getElementById('login-help-panel');
  return !!(view && a && view.contains(a) && view.offsetParent !== null);
}"""

ACTIVE_IS_LINK = """() => {
  const a = document.activeElement;
  return !!a && a.tagName === 'A' && a.textContent.trim() === 'Passwort vergessen?';
}"""


@pytest.fixture(scope="module")
def server():
    _sync_api()
    with _backend(frozen=False) as srv:
        yield srv


def test_ci_runs_this_ui_test_with_playwright_required():
    workflow = (BACKEND.parent / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    job = workflow[workflow.index("\n  vitest:"):]
    assert "tests/test_livetest_k44_password_help_ui.py" in job
    assert 'ARES_REQUIRE_PLAYWRIGHT: "1"' in job


def test_password_help_is_reachable_inside_login(server):
    sync_api = _sync_api()
    _Api(server["base"]).login()  # Ersteinrichtung: danach zeigt die App die Anmeldung
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1366, "height": 860})
            errors: list[str] = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            requests: list[dict] = []

            def _fake_reset_service(route):
                requests.append(json.loads(route.request.post_data or "null"))
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps({"message": GENERIC}))

            page.route("**/auth/password-reset/request", _fake_reset_service)
            _open(page, server["base"], sync_api)
            page.wait_for_selector("#login-username", state="visible", timeout=30000)

            # 1. Klick: das Feld ist das oberste Element in seiner Mitte, Fokus im Feld.
            page.click(LINK)
            page.wait_for_timeout(300)
            assert page.evaluate(HIT_IS_FIELD, FIELD) == "ok"
            assert page.evaluate(ACTIVE_IN_VIEW)
            assert page.evaluate("() => document.activeElement.placeholder") == "Benutzername oder E-Mail"
            assert page.evaluate("() => document.getElementById('login-panel').offsetParent === null")

            # 2. Tab und Umschalt+Tab bleiben in der Ansicht.
            for _ in range(6):
                page.keyboard.press("Tab")
                assert page.evaluate(ACTIVE_IN_VIEW)
            page.focus(FIELD)
            for _ in range(4):
                page.keyboard.press("Shift+Tab")
                assert page.evaluate(ACTIVE_IN_VIEW)

            # 3. Leere Eingabe erklaert den Fehler, keine Anfrage.
            page.fill(FIELD, "")
            page.focus(FIELD)
            page.keyboard.press("Enter")
            page.wait_for_timeout(200)
            msg = page.inner_text("#login-help-msg")
            assert "Bitte Benutzername oder E-Mail eingeben" in msg
            assert page.get_attribute(FIELD, "aria-invalid") == "true"
            assert requests == []

            # 4. Escape schliesst und gibt den Fokus an den Link zurueck.
            page.keyboard.press("Escape")
            page.wait_for_timeout(200)
            assert page.evaluate("() => document.getElementById('login-help-panel').offsetParent === null")
            assert page.is_visible("#login-username")
            assert page.evaluate(ACTIVE_IS_LINK)

            # 5. Enter auf dem Link oeffnet ebenfalls das anklickbare Feld.
            page.keyboard.press("Enter")
            page.wait_for_timeout(300)
            assert page.evaluate(HIT_IS_FIELD, FIELD) == "ok"
            assert page.evaluate(ACTIVE_IN_VIEW)
            assert page.get_attribute(FIELD, "aria-invalid") in (None, "false")

            # 6. Gueltiges Testformat: genau eine Anfrage, neutrale Antwort.
            page.fill(FIELD, "test.person@example.test")
            page.keyboard.press("Enter")
            page.wait_for_function("() => (document.getElementById('login-help-msg')||{}).textContent.length > 0")
            page.wait_for_timeout(500)
            assert requests == [{"email": "test.person@example.test"}]
            assert page.inner_text("#login-help-msg").strip() == GENERIC

            # 7. "Zurück zur Anmeldung" fuehrt zum ausloesenden Link zurueck.
            page.click('#login-help-panel button:has-text("Zurück zur Anmeldung")')
            page.wait_for_timeout(200)
            assert page.is_visible("#login-username")
            assert page.evaluate(ACTIVE_IS_LINK)
            assert requests == [{"email": "test.person@example.test"}]
            assert errors == []
        finally:
            browser.close()
