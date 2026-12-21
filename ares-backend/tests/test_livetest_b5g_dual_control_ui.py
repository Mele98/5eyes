"""H-226 B5g: Vier-Augen-Entscheide im echten Browser (zwei Personen).

Isoliertes Backend (Wegwerf-DB/HOME/KEK, freier Port) mit gesetzter
Vier-Augen-Regel (Testwert: Rolle admin, 1 Stunde), echte App
``/app/ares.html``, echter Login, echte Klicks:

1. Person A (Admin) stellt in Administration > Vier-Augen-Entscheide den
   Antrag "Integrationsclient registrieren". Danach ist nichts registriert; A
   sieht "Zurueckziehen", aber kein "Freigeben"; die API verweigert A die
   Freigabe (DUAL_CONTROL_SAME_PERSON).
2. Person B (zweite Admin) gibt im eigenen Browser frei (zweistufige
   Bestaetigung mit Pruefwert). Erst jetzt ist der Client registriert, mit
   beiden Benutzer-IDs.

Pflichtlauf im CI-Job «Frontend Reporting Tests».
"""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

import pytest

from tests.test_livetest_k2_kernkette_ui import CLOSE, PWD, USER, _Api, _open, _sync_api
from tests.test_livetest_kern_integration_r2 import _backend

BACKEND = Path(__file__).resolve().parents[1]
B_USER, B_PWD, B_PWD2 = "b5g.zweite", "B5g-Zweite-Passwort-2026!x", "B5g-Zweite-Neu-2026!y"
POLICY = json.dumps({"request_ttl_seconds": 3600, "roles": {"machine_client_register": ["admin"]}})


@pytest.fixture(scope="module")
def server():
    _sync_api()
    previous = os.environ.get("DUAL_CONTROL_POLICY")
    os.environ["DUAL_CONTROL_POLICY"] = POLICY  # Testwert, kein Institutswert
    try:
        with _backend(frozen=False) as srv:
            yield srv
    finally:
        if previous is None:
            os.environ.pop("DUAL_CONTROL_POLICY", None)
        else:
            os.environ["DUAL_CONTROL_POLICY"] = previous


def test_ci_runs_this_ui_test_with_playwright_required():
    workflow = (BACKEND.parent / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    job = workflow[workflow.index("\n  vitest:"):]
    assert "tests/test_livetest_b5g_dual_control_ui.py" in job
    assert 'ARES_REQUIRE_PLAYWRIGHT: "1"' in job


def _second_admin(server) -> tuple[_Api, str]:
    api = _Api(server["base"]).login()
    with sqlite3.connect(server["db"]) as conn:
        conn.execute("UPDATE tenants SET max_users = NULL")
    st, body = api("POST", "/users", {"username": B_USER, "password": B_PWD, "full_name": "Zweite Fiktiv",
                                      "role": "admin"})
    assert st == 201, body
    second = _Api(server["base"])
    st, body = second("POST", "/auth/login", {"username": B_USER, "password": B_PWD})
    assert st == 200, body
    second.token = body["access_token"]
    st, body = second("POST", "/auth/change-password", {"current_password": B_PWD, "new_password": B_PWD2})
    assert st == 200, body
    return api, body


def _login(page, base, sync_api, user, pwd):
    _open(page, base, sync_api)
    page.fill("#login-username", user)
    page.fill("#login-password", pwd)
    page.evaluate("document.getElementById('btn-login-submit').click()")
    page.wait_for_function(f"() => typeof currentUser !== 'undefined' && !!currentUser && currentUser.username === '{user}'",
                           timeout=30000)
    page.wait_for_timeout(1500)
    page.evaluate(CLOSE)
    page.evaluate("openAdminModal()")
    page.wait_for_selector("#asec-dual-control", state="attached", timeout=15000)
    page.evaluate("document.getElementById('asec-dual-control').click()")
    page.wait_for_selector("#dc-form", timeout=15000)


def _registered(server) -> list[tuple]:
    with sqlite3.connect(server["db"]) as conn:
        return conn.execute("SELECT client_id, requested_by, approved_by FROM machine_clients "
                            "WHERE client_id = 'crm-b5g'").fetchall()


def test_request_by_one_person_approval_by_another(server):
    sync_api = _sync_api()
    api, _ = _second_admin(server)
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors: list[str] = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            _login(page, server["base"], sync_api, USER, PWD)
            page.select_option("#dc-action", "machine_client_register")
            page.fill("#dc-form [name='client_id']", "crm-b5g")
            page.fill("#dc-form [name='display_name']", "CRM B5g Fiktiv")
            page.fill("#dc-form [name='scopes']", "clients:read")
            page.click("#dc-form button[type='submit']")
            page.wait_for_function("() => /Antrag gestellt/.test(document.getElementById('dc-message').textContent)",
                                   timeout=15000)
            page.wait_for_selector("#dc-list table", timeout=15000)
            row = page.inner_text("#dc-list table")
            assert "Integrationsclient registrieren" in row and "wartet auf zweite Person" in row
            assert "Zurückziehen" in row and "Freigeben" not in row
            assert _registered(server) == []
            st, listing = api("GET", "/admin/dual-control/requests")
            assert st == 200, listing
            request_id = listing["items"][0]["id"]
            st, body = api("POST", f"/admin/dual-control/requests/{request_id}/approve", {})
            assert st == 403 and b"DUAL_CONTROL_SAME_PERSON" in body, body
            assert errors == [], errors

            second = browser.new_context(viewport={"width": 1400, "height": 900}).new_page()
            second.on("pageerror", lambda exc: errors.append(str(exc)))
            _login(second, server["base"], sync_api, B_USER, B_PWD2)
            second.wait_for_selector("#dc-list table", timeout=15000)
            approve = second.locator("#dc-list button", has_text="Freigeben")
            approve.click()
            second.wait_for_function(
                "() => [...document.querySelectorAll('#dc-list button')].some(b => /bestätigen und freigeben/.test(b.textContent))",
                timeout=5000)
            assert _registered(server) == []  # erster Klick bestaetigt nur
            # H-292: festhalten, was die Liste zeigt, sobald die Meldung erscheint
            # (MutationObserver laeuft vor jedem weiteren Netzwerk-Ergebnis). Wer
            # «Freigegeben.» liest, muss die aktualisierte Zeile sehen.
            second.evaluate("""() => {
                window.__dcSeen = [];
                const msg = document.getElementById('dc-message');
                new MutationObserver(() => {
                    if (/Freigegeben/.test(msg.textContent)) {
                        const t = document.querySelector('#dc-list table');
                        window.__dcSeen.push(t ? t.innerText : '');
                    }
                }).observe(msg, {childList: true, characterData: true, subtree: true});
            }""")
            second.locator("#dc-list button", has_text="bestätigen und freigeben").click()
            second.wait_for_function("() => /Freigegeben/.test(document.getElementById('dc-message').textContent)",
                                     timeout=15000)
            second.wait_for_function(
                "() => /freigegeben/.test((document.querySelector('#dc-list table') || {}).innerText || '')",
                timeout=15000)
            assert "freigegeben" in second.inner_text("#dc-list table")
            seen = second.evaluate("() => window.__dcSeen")
            assert seen and all("freigegeben" in t for t in seen), seen
            registered = _registered(server)
            assert len(registered) == 1 and registered[0][1] != registered[0][2]
            assert errors == [], errors
        finally:
            browser.close()
