"""H-214: Bereitschaftsanzeige des Produktuniversums im echten Browser.

Frische, isolierte Installation (kein Produktkatalog): Portfolio Management sieht
in der IC-Freigabe, der Firmen-Admin im Fonds-Universum die Firmenkarte
"Nicht eingerichtet"; der Berater sieht auf "Portfolio" die Mandatskarte mit
Grund und Weg. Die Anzeige schreibt nichts (Server-Test
test_h214_universe_readiness.py). Alle Namen sind TESTWERTE.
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
PW = "Testpasswort-H214-1"
PW_FIRST = "Testpasswort-H214-Erst-1"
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
    assert "tests/test_livetest_h214_universe_readiness_ui.py" in job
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

    tmp = Path(tempfile.mkdtemp(prefix="h214_ui_"))
    port = _free_port()
    env = dict(os.environ)
    for key in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA"):
        (tmp / key).mkdir()
        env[key] = str(tmp / key)
    env.update({
        "DB_PATH": str(tmp / "ares_h214_ui.db"), "SECRET_KEY": "h214-ui-" + "x" * 40,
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
        yield base, httpx, tmp / "ares_h214_ui.db"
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


def _seed(base, httpx, db_path) -> tuple[str, str]:
    r = httpx.post(base + "/auth/bootstrap-admin", json={
        "full_name": "Owner Test", "username": "owner", "password": PW, "email": None,
        "company_name": "TEST-H214 Firma (Testwert)", "home_jurisdiction": "CH"}, timeout=30)
    assert r.status_code == 201, r.text
    admin = {"Authorization": "Bearer " + r.json()["access_token"]}
    import sqlite3

    with sqlite3.connect(str(db_path)) as conn:  # TESTWERT wie H-210/H-211
        conn.execute("UPDATE tenants SET max_users = NULL")
    for username, role in (("berater", "advisor"), ("pm", "portfolio_management")):
        r = httpx.post(base + "/users", headers=admin, timeout=30, json={
            "username": username, "password": PW_FIRST, "full_name": f"{role} (Test)", "role": role})
        assert r.status_code in (200, 201), r.text
        tok = httpx.post(base + "/auth/login", json={"username": username, "password": PW_FIRST}, timeout=30).json()
        httpx.post(base + "/auth/change-password", timeout=30,
                   headers={"Authorization": "Bearer " + tok["access_token"]},
                   json={"current_password": PW_FIRST, "new_password": PW})
    adv = {"Authorization": "Bearer " + httpx.post(base + "/auth/login", json={
        "username": "berater", "password": PW}, timeout=30).json()["access_token"]}
    me = httpx.get(base + "/auth/me", headers=adv, timeout=30).json()
    c = httpx.post(base + "/clients", headers=adv, timeout=60, json={
        "client_number": "K-H214-1", "first_name": "Anna", "last_name": "Beispiel (Test)", "advisor_id": me["id"]})
    assert c.status_code in (200, 201), c.text
    m = httpx.post(base + f"/clients/{c.json()['id']}/mandates", headers=adv, timeout=60,
                   json={"mandate_number": "M-H214-1", "mandate_type": "Anlageberatung"})
    assert m.status_code in (200, 201), m.text
    return c.json()["id"], m.json()["id"]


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
    return page.evaluate(f"(function(){{var e=document.querySelector({selector!r});"
                         "return !!(e && e.getClientRects().length > 0);})()")


def _open_admin_section(page, section):
    page.evaluate("openAdminModal()")
    _wait(page, "getComputedStyle(document.getElementById('m-admin')).display !== 'none'")
    page.evaluate(f"adminShowSection('{section}')")


def test_readiness_cards_for_pm_admin_and_advisor(server):
    base, httpx, db_path = server
    client_id, mandate_id = _seed(base, httpx, db_path)
    sync_api = _playwright_sync_api()
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            for user, section in (("pm", "sec-refpkg"), ("owner", "sec-product-universe")):
                page = browser.new_page(viewport={"width": 1440, "height": 900})
                errors = []
                page.on("pageerror", lambda exc: errors.append(str(exc)))
                _login(page, base, user)
                _wait(page, "typeof currentUser !== 'undefined' && !!currentUser && !!window.AresUniverseReadiness")
                page.evaluate(CLOSE)
                _open_admin_section(page, section)
                _wait(page, f"!!document.getElementById('{section}-readiness')", timeout=20)
                card = page.inner_text(f"#{section}-readiness")
                assert "nicht eingerichtet" in card.lower() and "produktuniversum" in card.lower(), card
                assert page.get_attribute(f"#{section}-readiness [data-readiness-state]", "data-readiness-state")                     == "PRODUCT_UNIVERSE_NOT_CONFIGURED"
                assert errors == [], errors
                page.close()
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            _login(page, base, "berater")
            _wait(page, "typeof currentUser !== 'undefined' && currentUser && currentUser.role === 'advisor'")
            page.evaluate(CLOSE)
            page.evaluate(f"loadClientById('{client_id}')")
            _wait(page, f"typeof currentMandateId !== 'undefined' && currentMandateId === '{mandate_id}'", timeout=30)
            page.evaluate(CLOSE)
            page.evaluate("go('po')")
            _wait(page, "document.getElementById('ur-mandate-card')"
                        " && document.getElementById('ur-mandate-card').style.display !== 'none'", timeout=20)
            text = page.inner_text("#ur-mandate-card")
            assert "nicht eingerichtet" in text.lower() and "Administration" in text, text
            page.close()
        finally:
            browser.close()
    # die Anzeige hat keinen Musterkatalog angelegt
    import sqlite3

    with sqlite3.connect(str(db_path)) as conn:
        assert conn.execute("SELECT count(*) FROM products").fetchone()[0] == 0
