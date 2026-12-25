"""K-P2 (H-282): falscher 2FA-Code meldet nicht ab; freiwilliger Passwortwechsel.

Im echten Browser gegen ein isoliertes Backend:

* 2FA-Einrichtung mit falschem Code: Fehlermeldung im Dialog, die Anmeldung
  erscheint NICHT, ``currentUser`` bleibt gesetzt, ein zweiter Versuch mit dem
  richtigen Code gelingt (vorher 401 -> Abmeldung "Sitzung abgelaufen").
* Kontomenue "Passwort ändern": falsches aktuelles Passwort -> Meldung, man
  bleibt angemeldet; richtiges -> Erfolgsmeldung, Sitzungen beendet, "Zur
  Anmeldung" fuehrt zur Anmeldung; das alte Passwort gilt nicht mehr, das neue
  meldet an (mit 2FA).

Pflichtlauf im CI-Job «Frontend Reporting Tests».
"""
from __future__ import annotations

import time
from pathlib import Path

import pytest

from services import totp
from tests.test_livetest_k2_kernkette_ui import PWD, USER, _Api, _open, _sync_api
from tests.test_livetest_kern_integration_r2 import _backend

BACKEND = Path(__file__).resolve().parents[1]
NEW_PWD = "Neues-K-P2-Passwort-2026!y"
KEEP_2FA = "document.querySelectorAll('.overlay.open').forEach(function(o){if(o.id!=='m-2fa')o.classList.remove('open');})"
LOGGED_IN = "() => typeof currentUser !== 'undefined' && !!currentUser"
LOGIN_HIDDEN = "() => getComputedStyle(document.getElementById('login-overlay')).display === 'none'"


@pytest.fixture(scope="module")
def server():
    _sync_api()
    with _backend(frozen=False) as srv:
        yield srv


def test_ci_runs_this_ui_test_with_playwright_required():
    workflow = (BACKEND.parent / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    job = workflow[workflow.index("\n  vitest:"):]
    assert "tests/test_livetest_kp2_2fa_and_password_change_ui.py" in job
    assert 'ARES_REQUIRE_PLAYWRIGHT: "1"' in job


def _login_form(page, password):
    page.wait_for_selector("#login-username", state="visible", timeout=30000)
    page.fill("#login-username", USER)
    page.fill("#login-password", password)
    page.press("#login-password", "Enter")


def _wrong(secret: str) -> str:
    return "000000" if totp.totp_at(secret, time.time()) != "000000" else "111111"


def test_wrong_2fa_code_keeps_session_and_password_change_works(server):
    sync_api = _sync_api()
    _Api(server["base"]).login()
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1366, "height": 900})
            errors: list[str] = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            _open(page, server["base"], sync_api)
            _login_form(page, PWD)
            page.wait_for_function(LOGGED_IN, timeout=30000)
            page.wait_for_timeout(1000)
            if not page.is_visible("#m-2fa-code"):
                page.evaluate("open2faSetup(false)")
            page.wait_for_selector("#m-2fa-code", state="visible", timeout=15000)
            page.evaluate(KEEP_2FA)
            secret = page.evaluate("window.__2faSecret")

            # 1. Falscher Code: Meldung, keine Abmeldung.
            page.fill("#m-2fa-pw", PWD)
            page.fill("#m-2fa-code", _wrong(secret))
            page.click('#m-2fa-body button:has-text("2FA aktivieren")')
            page.wait_for_function("() => (document.getElementById('m-2fa-msg')||{}).textContent.length > 0", timeout=10000)
            page.wait_for_timeout(2500)  # vorher: Refresh + zweiter Versuch + showLogin
            assert "2FA-Code falsch" in page.inner_text("#m-2fa-msg")
            assert page.evaluate(LOGIN_HIDDEN), "Anmeldung erschien nach falschem Code"
            assert page.evaluate(LOGGED_IN)

            # 2. Zweiter Versuch mit richtigem Code gelingt.
            enabled_step = int(time.time() // 30)
            page.fill("#m-2fa-code", totp.totp_at(secret, time.time()))
            page.click('#m-2fa-body button:has-text("2FA aktivieren")')
            page.wait_for_function("() => !!window.__recoveryCodes", timeout=15000)
            page.evaluate("cm('m-2fa')")

            # 3. Kontomenue: "Passwort ändern" vorhanden, Dialog mit verknuepften Feldern.
            page.evaluate("document.querySelectorAll('.overlay.open').forEach(function(o){o.classList.remove('open');})")
            if page.locator("#btn-user-menu").count() and page.is_visible("#btn-user-menu"):
                page.click("#btn-user-menu")
            page.click("#btn-change-pw")
            page.wait_for_selector("#m-change-pw.open", timeout=5000)
            assert page.evaluate("document.activeElement.id") == "cpw-current"
            for label, fid in (("Aktuelles Passwort", "cpw-current"), ("Neues Passwort", "cpw-new"),
                               ("Neues Passwort bestätigen", "cpw-confirm")):
                assert page.get_by_label(label, exact=True).get_attribute("id") == fid

            # 4. Falsches aktuelles Passwort: Meldung, man bleibt angemeldet.
            page.fill("#cpw-current", "falsch-falsch-falsch")
            page.fill("#cpw-new", NEW_PWD)
            page.fill("#cpw-confirm", NEW_PWD)
            page.click("#cpw-submit")
            page.wait_for_function("() => (document.getElementById('cpw-msg')||{}).textContent.length > 0", timeout=10000)
            page.wait_for_timeout(1500)
            assert "Aktuelles Passwort ist falsch" in page.inner_text("#cpw-msg")
            assert page.evaluate(LOGIN_HIDDEN) and page.evaluate(LOGGED_IN)

            # 5. Nicht uebereinstimmende Bestaetigung wird vor dem Senden erklaert.
            page.fill("#cpw-current", PWD)
            page.fill("#cpw-confirm", NEW_PWD + "x")
            page.click("#cpw-submit")
            assert "stimmen nicht überein" in page.inner_text("#cpw-msg")

            # 6. Richtig: Erfolg, Sitzungen beendet, zur Anmeldung.
            page.fill("#cpw-confirm", NEW_PWD)
            page.click("#cpw-submit")
            page.wait_for_function("() => document.getElementById('cpw-submit').textContent === 'Zur Anmeldung'", timeout=10000)
            assert "Passwort geändert" in page.inner_text("#cpw-msg")
            page.click("#cpw-submit")
            page.wait_for_timeout(1500)
            _open(page, server["base"], sync_api)

            # 7. Altes Passwort gilt nicht mehr, neues meldet (mit 2FA) an.
            _login_form(page, PWD)
            page.wait_for_function("() => /falsch/.test((document.getElementById('login-error')||{}).textContent||'')", timeout=15000)
            _login_form(page, NEW_PWD)
            page.wait_for_selector("#login-2fa-row", state="visible", timeout=15000)
            while int(time.time() // 30) <= enabled_step:  # der Code aus Schritt 2 gilt als verbraucht
                page.wait_for_timeout(500)
            page.fill("#login-totp", totp.totp_at(secret, time.time()))
            page.press("#login-totp", "Enter")
            page.wait_for_function(LOGGED_IN, timeout=30000)
            assert errors == []
        finally:
            browser.close()


@pytest.fixture()
def fresh_server():
    _sync_api()
    with _backend(frozen=False) as srv:
        yield srv


def test_closing_dialog_after_successful_change_leads_to_login(fresh_server):
    """Auflage unabhaengige Abnahme 15.12.: nach dem erfolgreichen Wechsel sind
    die Tokens geraeumt. Schloss man den Dialog ueber das X statt ueber «Zur
    Anmeldung», blieb die App ohne Token offen: keine Anmeldeaufforderung
    (``API.fetch`` zeigt sie nur bei 401 MIT Token), jeder Aufruf scheiterte.
    Das X fuehrt nach dem Wechsel ebenfalls zur Anmeldung; vor dem Wechsel
    schliesst es wie bisher nur den Dialog."""
    sync_api = _sync_api()
    _Api(fresh_server["base"]).login()
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1366, "height": 900})
            _open(page, fresh_server["base"], sync_api)
            _login_form(page, PWD)
            page.wait_for_function(LOGGED_IN, timeout=30000)
            page.wait_for_timeout(1000)
            close_all = "document.querySelectorAll('.overlay.open').forEach(function(o){o.classList.remove('open');})"
            page.evaluate(close_all)

            # Gegenprobe: vor dem Wechsel schliesst das X nur den Dialog.
            page.evaluate("AresPasswordChange.open()")
            page.wait_for_selector("#m-change-pw.open", timeout=5000)
            page.click("#m-change-pw .mx")
            page.wait_for_timeout(800)
            assert not page.evaluate("document.getElementById('m-change-pw').classList.contains('open')")
            assert page.evaluate(LOGIN_HIDDEN) and page.evaluate(LOGGED_IN)

            # Erfolgreicher Wechsel, dann X statt «Zur Anmeldung».
            page.evaluate("AresPasswordChange.open()")
            page.wait_for_selector("#m-change-pw.open", timeout=5000)
            page.fill("#cpw-current", PWD)
            page.fill("#cpw-new", NEW_PWD)
            page.fill("#cpw-confirm", NEW_PWD)
            page.click("#cpw-submit")
            page.wait_for_function("() => document.getElementById('cpw-submit').textContent === 'Zur Anmeldung'", timeout=10000)
            page.evaluate("window.__kp2SamePage = true")
            page.click("#m-change-pw .mx")
            # Neustart der Seite (harte Sitzungsgrenze) -> Anmeldung sichtbar.
            page.wait_for_function("() => !window.__kp2SamePage", timeout=15000)
            page.wait_for_load_state("domcontentloaded")
            page.evaluate("document.getElementById('intro-screen')&&document.getElementById('intro-screen').remove()")
            page.wait_for_selector("#login-username", state="visible", timeout=30000)
            assert not page.evaluate(LOGIN_HIDDEN), "keine Anmeldeaufforderung nach X"
            assert not page.evaluate(LOGGED_IN)
        finally:
            browser.close()
