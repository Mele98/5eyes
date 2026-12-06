"""H-211: ruhige Oberflaeche im echten Browser (Berater-Sicht, Laptop 1366 px).

Gegen ein echtes, isoliertes Backend (Wegwerf-DB, Wegwerf-KEK, eigenes
HOME/APPDATA, freier Port) und die echte ares.html:

1. Kopfzeile: Darstellung, 2FA, Kalender und Abmelden stehen im Kontomenue;
   Menue oeffnet per Klick, schliesst mit Escape und per Klick daneben;
   Abmelden per echtem Klick.
2. Die Schritte 1-7 tragen ihren Namen, wo er passt (breit: sichtbar); wo der
   Platz nicht reicht, bleibt der Kompaktmodus -- in keiner Breite von 1024
   bis 1680 px ein abgeschnittener Schritt (Berater und Admin).
3. Der Hinweis "Datenuebermittlung" ist eine Zeile und klappt per Klick auf.
4. Kleine Register zeigen das Mandat ohne A-Z-Klick, auch nach einer Suche.
5. Doppelte Kopf-Knoepfe (Cashflow-Erfassung, Weiter) sind ausgeblendet.
6. Dokumentenablage eingeklappt, Klick klappt auf.
7. Review ohne Strategie: keine leeren Kennzahl-Kacheln.
8. Die Freigabe-Inbox (role-ui.js haengt sie vor "Abmelden") bleibt in der
   Kopfzeile; der Firmen-Admin behaelt das Zahnrad.
9. "Kundengespraech" blendet Kundenliste (Namen anderer Kunden), interne
   Hinweise und Werkzeuge aus; ein zweiter Klick stellt alles wieder her.

CI: Job "Frontend Reporting Tests" mit ``ARES_REQUIRE_PLAYWRIGHT=1``; in den
Backend-Shards ein sichtbarer Skip. Alle Namen sind TESTWERTE.
"""
from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
PW = "Testpasswort-H211-1"
PW_FIRST = "Testpasswort-H211-Erst-1"
STEPS = ["Stammdaten", "Vermögen", "Cashflows & Ziele", "Risikoprofil", "Asset Allokation", "Portfolio",
         "Review & Abschluss"]
MOVED = ("#btn-logout", "#btn-2fa", "#btn-cal-feed", "#btn-theme-toggle")
FITS = "(function(){var n=document.querySelector('.tnav');return n.scrollWidth <= n.clientWidth + 1;})()"
CLOSE = ("document.querySelectorAll('.overlay.open').forEach(function(o){o.classList.remove('open');"
         "o.style.display='none';})")


def _playwright_sync_api():
    if os.environ.get("ARES_REQUIRE_PLAYWRIGHT") == "1":
        import playwright.sync_api as sync_api  # Pflicht: ImportError ist rot

        return sync_api
    return pytest.importorskip(
        "playwright.sync_api",
        reason="Playwright fehlt; Pflichtlauf im CI-Job 'Frontend Reporting Tests'",
    )


def test_ci_runs_this_ui_test_with_playwright_required():
    workflow = (BACKEND_ROOT.parent / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    job = workflow[workflow.index("\n  vitest:"):]
    assert "tests/test_livetest_h211_hud_calm_ui.py" in job
    assert 'ARES_REQUIRE_PLAYWRIGHT: "1"' in job


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture()
def server():
    _playwright_sync_api()
    import httpx
    from cryptography.fernet import Fernet

    tmp = Path(tempfile.mkdtemp(prefix="h211_ui_"))
    port = _free_port()
    env = dict(os.environ)
    for key in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA"):
        (tmp / key).mkdir()
        env[key] = str(tmp / key)
    env.update({
        "DB_PATH": str(tmp / "ares_h211_ui.db"), "SECRET_KEY": "h211-ui-" + "x" * 40,
        "TENANT_MASTER_KEK": Fernet.generate_key().decode(), "SERVE_MAIN_FRONTEND": "1",
        "PRICE_SCHEDULER_ENABLED": "0", "BACKUP_SCHEDULER_ENABLED": "0", "APP_ENV": "development",
        "PYTHONUNBUFFERED": "1",
    })
    env.pop("DATABASE_URL", None)
    log = open(tmp / "server.log", "wb")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(BACKEND_ROOT), env=env, stdout=log, stderr=subprocess.STDOUT,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(240):
            if proc.poll() is not None:
                break
            try:
                if httpx.get(base + "/auth/bootstrap-status", timeout=2).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.5)
        else:
            raise AssertionError("Backend nicht gestartet")
        assert proc.poll() is None, (tmp / "server.log").read_text(errors="ignore")[-3000:]
        yield base, httpx, tmp / "ares_h211_ui.db"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()
        for _ in range(40):
            shutil.rmtree(tmp, ignore_errors=True)
            if not tmp.exists():
                break
            time.sleep(0.5)


def _seed(base, httpx, db_path) -> str:
    r = httpx.post(base + "/auth/bootstrap-admin", json={
        "full_name": "Owner Test", "username": "owner", "password": PW, "email": None,
        "company_name": "TEST-H211 Firma (Testwert)", "home_jurisdiction": "CH"}, timeout=30)
    assert r.status_code == 201, r.text
    admin = {"Authorization": "Bearer " + r.json()["access_token"]}
    import sqlite3

    with sqlite3.connect(str(db_path)) as conn:  # TESTWERT wie H-210; Lizenzpflege nicht Gegenstand
        conn.execute("UPDATE tenants SET max_users = NULL")
    r = httpx.post(base + "/users", headers=admin, timeout=30, json={
        "username": "berater", "password": PW_FIRST, "full_name": "Berta Beispiel (Test)", "role": "advisor"})
    assert r.status_code in (200, 201), r.text
    r = httpx.post(base + "/auth/login", json={"username": "berater", "password": PW_FIRST}, timeout=30)
    assert r.status_code == 200, r.text
    r = httpx.post(base + "/auth/change-password", timeout=30,
                   headers={"Authorization": "Bearer " + r.json()["access_token"]},
                   json={"current_password": PW_FIRST, "new_password": PW})
    assert r.status_code == 200, r.text
    tok = httpx.post(base + "/auth/login", json={"username": "berater", "password": PW}, timeout=30).json()
    adv = {"Authorization": "Bearer " + tok["access_token"]}
    me = httpx.get(base + "/auth/me", headers=adv, timeout=30).json()
    c = httpx.post(base + "/clients", headers=adv, timeout=30, json={
        "client_number": "K-H211-1", "first_name": "Anna", "last_name": "Beispiel (Test)", "advisor_id": me["id"]})
    assert c.status_code in (200, 201), c.text
    return c.json()["id"]


def _login(page, base, user):
    page.goto(base + "/app/ares.html")
    page.evaluate("document.getElementById('intro-screen') && document.getElementById('intro-screen').remove()")
    page.fill("#login-username", user)
    page.fill("#login-password", PW)
    page.evaluate("doLogin()")


def _wait(page, expression: str, timeout: float = 20.0) -> None:
    """Warten ohne Playwright-Polling (die App-CSP verbietet ``eval``)."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if page.evaluate(f"!!({expression})"):
                return
        except Exception:  # noqa: BLE001 -- Seite laedt noch
            pass
        time.sleep(0.2)
    raise AssertionError(f"Zeitlimit: {expression}")


def _visible(page, selector: str) -> bool:
    # getClientRects statt offsetParent: fest positionierte Elemente (Hinweis,
    # Kopfzeile) haben nie einen offsetParent, waeren sonst immer "unsichtbar".
    return page.evaluate(f"(function(){{var e=document.querySelector({selector!r});"
                         "return !!(e && e.getClientRects().length > 0"
                         " && getComputedStyle(e).visibility !== 'hidden');})()")


def _go(page, step: str) -> None:
    page.evaluate(f"go('{step}', document.querySelector('.tstep[data-page=\"{step}\"]'))")
    page.wait_for_timeout(1200)
    page.evaluate(CLOSE)


def _client_visible(client_id: str) -> str:
    return (f"(function(){{var e=document.querySelector('#sbl .client[data-cid=\"{client_id}\"]');"
            "return !!(e && e.offsetParent!==null);})()")


def test_advisor_sees_a_calm_workspace(server):
    base, httpx, db_path = server
    client_id = _seed(base, httpx, db_path)
    sync_api = _playwright_sync_api()
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 1366, "height": 768})
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            _login(page, base, "berater")
            _wait(page, "typeof currentUser !== 'undefined' && currentUser && currentUser.role === 'advisor'")
            _wait(page, "window.AresHudCalm && document.getElementById('btn-user-menu')"
                        " && document.getElementById('btn-user-menu').offsetParent !== null")
            page.evaluate(CLOSE)

            # 1. Kopfzeile: verschobene Knoepfe nur im Kontomenue
            for moved in MOVED:
                assert page.evaluate(f"document.querySelector('{moved}').parentNode.id") == "hc-user-menu", moved
                assert not _visible(page, moved), moved
            assert _visible(page, "#btn-presentation-mode-toggle") and _visible(page, "#btn-mask-refresh")
            assert page.inner_text("#btn-user-menu").startswith("BB")
            page.click("#btn-user-menu")
            for moved in MOVED:
                assert _visible(page, moved), moved
            assert "Beratung" in page.inner_text("#hc-user-menu-who")
            assert page.get_attribute("#btn-user-menu", "aria-expanded") == "true"
            page.keyboard.press("Escape")
            assert not _visible(page, "#btn-logout")
            page.click("#btn-user-menu")
            page.mouse.click(700, 420)  # Klick daneben schliesst
            assert not _visible(page, "#btn-logout")
            page.evaluate(CLOSE)

            # 2. Schrittnamen nach gemessenem Platz (schriftabhaengig: Windows/Linux
            #    unterscheiden sich, deshalb keine feste Breite fuer "Namen sichtbar").
            labels_js = ("Array.from(document.querySelectorAll('.tnav .tstep')).map(function(s){"
                         "return [getComputedStyle(s).fontSize, s.innerText.replace(/^[\\s\\d]+/, '').trim()];})")
            page.set_viewport_size({"width": 1680, "height": 900})
            page.wait_for_timeout(400)
            labels = page.evaluate(labels_js)
            assert [lbl for _, lbl in labels] == STEPS, labels
            assert all(size != "0px" for size, _ in labels), labels  # breit genug: Namen sichtbar
            assert page.evaluate("document.body.classList.contains('hc-steps-full')")
            # in jeder Breite: nie ein abgeschnittener Schritt (Namen oder Kompaktmodus)
            for width in (1024, 1180, 1280, 1366, 1440, 1680, 1920):
                page.set_viewport_size({"width": width, "height": 768})
                page.wait_for_timeout(400)
                assert page.evaluate(FITS), f"Schritte laufen bei {width} px ueber"
            page.set_viewport_size({"width": 1024, "height": 768})
            page.wait_for_timeout(400)
            assert not page.evaluate("document.body.classList.contains('hc-steps-full')")  # Kompaktmodus
            page.set_viewport_size({"width": 1366, "height": 768})
            page.wait_for_timeout(400)

            # 3. Hinweis Datenuebermittlung: eine Zeile, Klick klappt auf und zu
            _wait(page, "document.getElementById('pg-egress-banner')"
                        " && document.getElementById('pg-egress-banner').getAttribute('data-hc') === '1'")
            height = "document.getElementById('pg-egress-banner').getBoundingClientRect().height"
            closed_h = page.evaluate(height)
            assert closed_h <= 32, closed_h
            assert "Administrator" in page.evaluate("document.getElementById('pg-egress-banner').textContent")
            page.click("#pg-egress-banner b")
            assert page.evaluate("document.getElementById('pg-egress-banner').classList.contains('hc-open')")
            assert page.evaluate(height) > closed_h
            page.click("#pg-egress-banner b")
            assert not page.evaluate("document.getElementById('pg-egress-banner').classList.contains('hc-open')")
            # "Details" aufklappen klappt den ganzen Hinweis mit auf (nie abgeschnitten)
            if page.evaluate("!!document.querySelector('#pg-egress-banner details')"):
                page.evaluate("document.querySelector('#pg-egress-banner details').open = true")
                _wait(page, "document.getElementById('pg-egress-banner').classList.contains('hc-open')", timeout=3)
                page.evaluate("document.querySelector('#pg-egress-banner details').open = false")
                page.click("#pg-egress-banner b")

            # 4. Kleines Register: Mandat ohne A-Z-Klick sichtbar, keine A-Z-Leiste
            _wait(page, _client_visible(client_id))
            assert not _visible(page, "#sb-az") and not _visible(page, "#pb")
            page.fill("#client-search", "gibtsnicht")
            page.evaluate("filterClientRegister('gibtsnicht')")
            page.wait_for_timeout(300)
            assert not page.evaluate(_client_visible(client_id))
            page.fill("#client-search", "")
            page.evaluate("filterClientRegister('')")
            _wait(page, _client_visible(client_id), timeout=5)
            page.click(f"#sbl .client[data-cid='{client_id}']")
            _wait(page, f"typeof currentClientId !== 'undefined' && currentClientId === '{client_id}'")
            page.wait_for_timeout(1500)
            page.evaluate(CLOSE)

            # 6. Dokumentenablage eingeklappt, Klick klappt auf und zu
            _go(page, "sd")
            assert not _visible(page, "#sd-output-hub")
            page.click("#hc-docs-toggle")
            assert _visible(page, "#sd-output-hub")
            page.click("#hc-docs-toggle")
            assert not _visible(page, "#sd-output-hub")

            # 5. Doppelte Kopf-Knoepfe ausgeblendet, Fusszeile bleibt
            _go(page, "cf")
            hidden = page.evaluate(
                "Array.from(document.querySelectorAll('#page-cf .ph-r > button')).filter(function(b){"
                "return b.offsetParent===null;}).map(function(b){return b.getAttribute('onclick');})")
            for oc in ("openNewCashflow('Income')", "openNewCashflow('Expense')", "om('m-nz')", "go('rp')"):
                assert oc in hidden, (oc, hidden)
            assert page.evaluate("Array.from(document.querySelectorAll('#page-cf .cnav button')).some(function(b){"
                                 "return b.getAttribute('onclick')===\"go('rp')\" && b.offsetParent!==null;})")

            # 7. Review ohne Strategie: Hinweis sichtbar, keine leeren Kennzahlen
            _go(page, "rv")
            _wait(page, "(document.getElementById('rv-hero')||{dataset:{}}).dataset.rvMask === 'none'")
            assert _visible(page, "#rv-hero")
            assert not _visible(page, "#page-rv .rv-final-kpis")
            assert not _visible(page, "#page-rv .rv-cockpit-grid")

            # 9. Kundengespraech: keine Kundenliste, keine internen Hinweise/Werkzeuge
            _go(page, "sd")
            assert _visible(page, "#btn-client-talk")
            page.click("#btn-client-talk")
            assert page.get_attribute("#btn-client-talk", "aria-pressed") == "true"
            for gone in (".layout > .sidebar", "#pg-egress-banner", "#btn-user-menu", "#btn-mask-refresh",
                         "#btn-presentation-mode-toggle", "#page-sd .ph-more"):
                assert not _visible(page, gone), gone
            assert not page.evaluate(_client_visible(client_id))  # kein Kundenname in der Liste
            assert _visible(page, ".tnav") and _visible(page, "#page-sd .cnav .btn-p")
            assert "Beispiel" in page.inner_text("#page-sd .ph")  # das eigene Mandat bleibt (Untertitel)
            page.click("#btn-client-talk")
            assert page.get_attribute("#btn-client-talk", "aria-pressed") == "false"
            assert _visible(page, ".layout > .sidebar") and _visible(page, "#btn-user-menu")
            assert _visible(page, "#pg-egress-banner")

            # 9b. H-212 C-H212-957-02: offenes Fenster -> Eintritt verweigert (fail-closed);
            #     bereits angezeigte Meldungen werden beim Eintritt ausgeblendet
            page.evaluate("om('m-nc')")
            _wait(page, "document.getElementById('m-nc').classList.contains('open')", timeout=5)
            # Maus erreicht den Knopf hinter dem Fenster nicht; Tastatur schon (Fokus + Enter)
            page.evaluate("document.getElementById('btn-client-talk').click()")
            assert page.get_attribute("#btn-client-talk", "aria-pressed") == "false"
            assert not page.evaluate("document.body.classList.contains('hc-talk')")
            assert "offenen Fenster" in page.evaluate("document.getElementById('app-notice-stack').innerText")
            page.evaluate("cm('m-nc')")
            page.evaluate("showAppNotice({level:'info', message:'Meldung zu Fremdkunde Zeta (Test)'})")
            page.click("#btn-client-talk")
            assert page.get_attribute("#btn-client-talk", "aria-pressed") == "true"
            visible_text = page.evaluate("document.body.innerText")
            assert "Fremdkunde Zeta" not in visible_text
            # 9c. H-212 C-H212-957-01: jeder Rollen-/Personenwechsel beendet den Modus
            page.evaluate("currentUser = Object.assign({}, currentUser, {role: 'admin'})")
            _wait(page, "!document.body.classList.contains('hc-talk')", timeout=3)
            page.evaluate("currentUser = Object.assign({}, currentUser, {role: 'advisor'})")
            page.wait_for_timeout(1200)
            page.click("#btn-client-talk")
            assert page.get_attribute("#btn-client-talk", "aria-pressed") == "true"
            page.evaluate("currentUser = Object.assign({}, currentUser, {id: 'anderes-konto-test'})")
            _wait(page, "!document.body.classList.contains('hc-talk')", timeout=3)
            # 9d. jede umgehaengte/erzeugte ID genau einmal
            for node_id in ("btn-user-menu", "hc-user-menu", "btn-client-talk", "btn-logout", "btn-2fa",
                            "btn-cal-feed", "btn-theme-toggle"):
                assert page.evaluate(f"document.querySelectorAll('#{node_id}').length") == 1, node_id

            # 8. Freigabe-Inbox bleibt in der Kopfzeile (so haengt role-ui.js sie ein)
            page.evaluate("(function(){var a=document.getElementById('btn-logout');"
                          "var b=document.createElement('button');b.id='btn-publication-inbox';"
                          "b.className='t-btn';b.textContent='Freigaben';a.parentNode.insertBefore(b,a);})()")
            _wait(page, "document.getElementById('btn-publication-inbox').parentNode.id !== 'hc-user-menu'",
                  timeout=5)
            assert _visible(page, "#btn-publication-inbox")
            page.evaluate("document.getElementById('btn-publication-inbox').remove()")

            # 1b. Abmelden mit echten Klicks
            page.click("#btn-user-menu")
            page.click("#btn-logout")
            page.wait_for_selector("#login-username", state="visible", timeout=15000)

            # Firmen-Admin: Zahnrad bleibt in der Kopfzeile, Kontomenue vorhanden
            _login(page, base, "owner")
            _wait(page, "typeof currentUser !== 'undefined' && currentUser && currentUser.role === 'admin'")
            _wait(page, "document.getElementById('btn-user-menu').offsetParent !== null"
                        " && document.getElementById('btn-admin-open').offsetParent !== null")
            assert _visible(page, "#btn-client-talk")
            page.wait_for_timeout(1200)  # ein Takt: Leiste neu vermessen
            for width in (1024, 1180, 1280, 1366, 1440, 1680, 1920):  # H-212 Pflichtnachtest
                page.set_viewport_size({"width": width, "height": 800})
                page.wait_for_timeout(400)
                assert page.evaluate(FITS), f"Admin: Schritte laufen bei {width} px ueber"
            for node_id in ("btn-user-menu", "hc-user-menu", "btn-client-talk", "btn-logout"):
                assert page.evaluate(f"document.querySelectorAll('#{node_id}').length") == 1, node_id
            assert errors == [], errors
        finally:
            browser.close()
