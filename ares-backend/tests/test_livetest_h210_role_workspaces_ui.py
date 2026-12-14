"""H-210: Arbeitsbereich pro Rolle im echten Browser.

Ablauf gegen ein echtes, isoliertes Backend (Wegwerf-DB, Wegwerf-KEK, eigenes
HOME/APPDATA, freier Port) und die echte ares.html:

1. Portfolio Management (PM/CIO) sieht das Zahnrad, die Administration zeigt
   genau Kapitalmarktannahmen, Jurisdiktionen und IC-Freigabe; der Start ist
   "Annahmen"; ein Sprung auf einen fremden Bereich (Benutzerliste) landet im
   eigenen; die IC-Freigabe laedt ohne Berechtigungsfehler; in den
   Jurisdiktionen gibt es keinen Bearbeiten-Knopf.
2. Lesend sieht kein Zahnrad.
3. Der Firmen-Admin sieht alle Firmen-Bereiche, aber nicht den nur dem
   Plattform-Betreiber erlaubten Schattenvergleich.

In der CI laeuft die Datei im Job "Frontend Reporting Tests" mit
``ARES_REQUIRE_PLAYWRIGHT=1`` (fehlendes Playwright = rot); in den
Backend-Shards ist sie ein sichtbarer Skip. Alle Namen sind TESTWERTE.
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
PW = "Testpasswort-H210-1"
PW_FIRST = "Testpasswort-H210-Erst-1"
PM_SECTIONS = ["asec-jurisdictions", "asec-cma", "asec-cma-rv", "asec-cma-inf", "asec-cma-sub", "asec-refpkg",
               # H285-11: Pflege der Produktdaten (asec-product-evidence haengt das Modul product-evidence.js ein)
               "asec-markt", "asec-override", "asec-product-universe", "asec-product-evidence"]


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
    assert "tests/test_livetest_h210_role_workspaces_ui.py" in job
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

    tmp = Path(tempfile.mkdtemp(prefix="h210_ui_"))
    port = _free_port()
    env = dict(os.environ)
    for key in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA"):
        (tmp / key).mkdir()
        env[key] = str(tmp / key)
    env.update({
        "DB_PATH": str(tmp / "ares_h210_ui.db"), "SECRET_KEY": "h210-ui-" + "x" * 40,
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
        yield base, httpx, tmp / "ares_h210_ui.db"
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


def _seed(base, httpx, db_path) -> dict:
    r = httpx.post(base + "/auth/bootstrap-admin", json={
        "full_name": "Owner Test", "username": "owner", "password": PW, "email": None,
        "company_name": "TEST-H210 Firma (Testwert)", "home_jurisdiction": "CH"}, timeout=30)
    assert r.status_code == 201, r.text
    admin = {"Authorization": "Bearer " + r.json()["access_token"]}
    # OWN-LIC-01 (H-187): der Bootstrap-Admin zaehlt sofort gegen max_users
    # (Ersteinrichtung: 1). Weitere Konten -- TESTWERT direkt in der Wegwerf-DB
    # (wie L2b/KN4-U); die Lizenzpflege ist nicht Gegenstand dieses Tests.
    import sqlite3

    with sqlite3.connect(str(db_path)) as conn:
        conn.execute("UPDATE tenants SET max_users = NULL")
    for username, role in (("pm", "portfolio_management"), ("lesend", "readonly")):
        r = httpx.post(base + "/users", headers=admin, timeout=30, json={
            "username": username, "password": PW_FIRST, "full_name": f"{role} (Test)", "role": role})
        assert r.status_code in (200, 201), r.text
        # Erst-Passwortwechsel (must_change_password) wie ein echter Nutzer.
        r = httpx.post(base + "/auth/login", json={"username": username, "password": PW_FIRST}, timeout=30)
        assert r.status_code == 200, r.text
        r = httpx.post(base + "/auth/change-password", timeout=30,
                       headers={"Authorization": "Bearer " + r.json()["access_token"]},
                       json={"current_password": PW_FIRST, "new_password": PW})
        assert r.status_code == 200, r.text
    return admin


def _login(page, base, user):
    page.goto(base + "/app/ares.html")
    page.evaluate("document.getElementById('intro-screen') && document.getElementById('intro-screen').remove()")
    page.fill("#login-username", user)
    page.fill("#login-password", PW)
    page.evaluate("doLogin()")


def _wait(page, expression: str, timeout: float = 20.0) -> None:
    """Warten ohne Playwright-Polling: die App-CSP verbietet ``eval`` im Seiten-
    kontext (gewollt); ``page.evaluate`` laeuft ueber das Protokoll."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if page.evaluate(f"!!({expression})"):
                return
        except Exception:  # noqa: BLE001 -- Seite laedt noch
            pass
        time.sleep(0.2)
    raise AssertionError(f"Zeitlimit: {expression}")


def _visible_sections(page) -> list[str]:
    return page.evaluate(
        "Array.from(document.querySelectorAll('#m-admin .admin-sec-btn'))"
        ".filter(function(b){ return b.offsetParent !== null; }).map(function(b){ return b.id; })")


def _panel_shown(page, sec_id: str) -> bool:
    return page.evaluate(f"(document.getElementById('{sec_id}')||{{style:{{}}}}).style.display === 'grid'")


def test_portfolio_management_sees_its_reference_data_workspace(server):
    base, httpx, db_path = server
    _seed(base, httpx, db_path)
    sync_api = _playwright_sync_api()
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            page = browser.new_page()
            forbidden = []
            # nur Admin-Endpunkte zaehlen; das Datenuebermittlungs-Banner
            # (/privacy/egress-status) ist bewusst nur Admin/Betreiber/Berater.
            admin_paths = ("/admin/", "/jurisdictions", "/capital-market-assumptions", "/fx-rates", "/users",
                           "/product-universe", "/tenants/me", "/compliance/", "/privacy/owner-fields",
                           "/privacy/processing-register", "/privacy/egress-manifest", "/products/evidence")
            page.on("response", lambda resp: forbidden.append(resp.url)
                    if resp.status == 403 and any(p in resp.url for p in admin_paths) else None)
            _login(page, base, "pm")
            _wait(page,
                "typeof currentUser !== 'undefined' && currentUser && currentUser.role === 'portfolio_management'")
            _wait(page, "window.AresRoleWorkspaces && document.getElementById('btn-admin-open')"
                                   " && document.getElementById('btn-admin-open').offsetParent !== null")
            page.evaluate("openAdminModal()")
            _wait(page, "document.getElementById('m-admin').classList.contains('open')"
                                   " || getComputedStyle(document.getElementById('m-admin')).display !== 'none'")
            _wait(page, "document.getElementById('sec-cma').style.display === 'grid'")
            assert sorted(_visible_sections(page)) == sorted(PM_SECTIONS)
            labels = page.evaluate(
                "Array.from(document.querySelectorAll('#m-admin .admin-nav-label'))"
                ".filter(function(l){ return l.offsetParent !== null; }).map(function(l){ return l.textContent.trim(); })")
            assert "Benutzer & Zugriff" not in labels and "Wartung & Betrieb" not in labels, labels
            # spaeter von Modulen eingehaengte Admin-Bereiche bleiben verborgen
            page.wait_for_timeout(1500)
            assert sorted(_visible_sections(page)) == sorted(PM_SECTIONS)

            # fremder Bereich -> eigener Startbereich, nie die Benutzerliste
            page.evaluate("adminShowSection('sec-users')")
            assert not _panel_shown(page, "sec-users")
            assert _panel_shown(page, "sec-cma")

            # IC-Freigabe laedt fuer PM (Vorlage und Liste), ohne Berechtigungsfehler
            page.evaluate("adminShowSection('sec-refpkg')")
            page.wait_for_selector("#sec-refpkg #rp-template", state="visible")
            page.wait_for_timeout(800)

            # Jurisdiktionen: Liste geladen, kein Bearbeiten-Knopf sichtbar
            page.evaluate("adminShowSection('sec-jurisdictions')")
            _wait(page, "(document.getElementById('jur-list-tbody')||{}).textContent"
                                   " && document.getElementById('jur-list-tbody').textContent.indexOf('Lädt') < 0")
            assert "CH" in page.inner_text("#jur-list-tbody")
            assert page.evaluate(
                "Array.from(document.querySelectorAll('#m-admin [onclick*=\"adminEditJurisdiction\"]'))"
                ".every(function(b){ return b.offsetParent === null; })")
            page.wait_for_timeout(500)
            assert forbidden == [], forbidden
        finally:
            browser.close()


def test_readonly_sees_no_system_administration(server):
    base, httpx, db_path = server
    _seed(base, httpx, db_path)
    sync_api = _playwright_sync_api()
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            page = browser.new_page()
            _login(page, base, "lesend")
            _wait(page, "typeof currentUser !== 'undefined' && currentUser && currentUser.role === 'readonly'")
            _wait(page, "window.AresRoleWorkspaces")
            page.wait_for_timeout(1500)  # mindestens ein Takt des Moduls
            assert page.evaluate("document.getElementById('btn-admin-open').offsetParent === null")
            assert page.evaluate("window.AresRoleWorkspaces.sectionsFor('readonly').length") == 0
        finally:
            browser.close()


def test_admin_sees_firm_sections_without_operator_only_shadow_view(server):
    base, httpx, db_path = server
    _seed(base, httpx, db_path)
    sync_api = _playwright_sync_api()
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            page = browser.new_page()
            _login(page, base, "owner")
            _wait(page, "typeof currentUser !== 'undefined' && currentUser && currentUser.role === 'admin'")
            _wait(page, "window.AresRoleWorkspaces && document.getElementById('btn-admin-open')"
                                   " && document.getElementById('btn-admin-open').offsetParent !== null")
            page.evaluate("openAdminModal()")
            _wait(page, "document.getElementById('sec-health').style.display === 'grid'")
            visible = _visible_sections(page)
            assert "asec-shadow-comparison-aggregate" not in visible
            for sec in ("asec-health", "asec-users", "asec-policy", "asec-refpkg", "asec-fees", "asec-cma", "asec-db"):
                assert sec in visible, (sec, visible)
            # von Modulen eingehaengte Bereiche bleiben fuer den Admin sichtbar
            dynamic = ("asec-firm", "asec-legal-profile", "asec-kyc-review-policy", "asec-owner-content",
                       "asec-privacy-gov", "asec-product-evidence")
            _wait(page, " && ".join(f"document.getElementById('{d}')" for d in dynamic))
            visible = _visible_sections(page)
            for sec in dynamic:
                assert sec in visible, (sec, visible)
            page.evaluate("adminShowSection('sec-privacy-gov')")
            assert _panel_shown(page, "sec-privacy-gov")
        finally:
            browser.close()


def test_operator_sees_only_the_operator_shadow_view(server):
    base, httpx, db_path = server
    _seed(base, httpx, db_path)
    # TESTWERT: Betreiberkonto direkt in der Wegwerf-DB (ohne Firma), die
    # Betreiber-Einrichtung ist nicht Gegenstand dieses Tests.
    import sqlite3

    with sqlite3.connect(str(db_path)) as conn:
        conn.execute("UPDATE users SET role = 'super_admin', tenant_id = NULL WHERE username = 'lesend'")
    sync_api = _playwright_sync_api()
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            page = browser.new_page()
            forbidden = []
            page.on("response", lambda resp: forbidden.append(resp.url)
                    if resp.status == 403 and "/admin/" in resp.url else None)
            _login(page, base, "lesend")
            _wait(page, "typeof currentUser !== 'undefined' && currentUser && currentUser.role === 'super_admin'")
            _wait(page, "window.AresRoleWorkspaces && document.getElementById('btn-admin-open')"
                        " && document.getElementById('btn-admin-open').offsetParent !== null")
            page.evaluate("openAdminModal()")
            _wait(page, "document.getElementById('sec-shadow-comparison-aggregate').style.display === 'grid'")
            page.wait_for_timeout(1500)
            assert _visible_sections(page) == ["asec-shadow-comparison-aggregate"]
            assert forbidden == [], forbidden
        finally:
            browser.close()
