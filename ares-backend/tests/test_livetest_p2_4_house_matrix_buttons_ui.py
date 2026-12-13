"""H-282 P2-4: Hausmatrix-Knoepfe innerhalb des sichtbaren Bereichs.

Befund (Kaeuferpruefung, Beleg C:/tmp/audit-a-ui/shots/policy.png): nach
"Aktive klonen & bearbeiten" lagen "Baender speichern" und "Als aktiv setzen"
rechts ausserhalb der Administration (bei 1280 px x=1209..1441, Inhaltsbereich
endet bei 1090). Ursache: ``#sec-policy`` ist ein Grid; dessen Spalte waechst
auf die Mindestbreite der Bandbreitentabelle (1033 px), weil das Grid-Element
``#admin-policy-detail`` ``min-width:auto`` hat. Das ``overflow-x:auto`` der
Tabelle greift dadurch nie, die Kopfzeile mit den Knoepfen wird mitgedehnt.

Prueft im echten Browser bei 1280 und 1024 px: beide Knoepfe liegen ganz im
Inhaltsbereich und im Fenster, weder Seite noch Inhaltsbereich scrollen
waagrecht; die breite Tabelle scrollt in ihrem eigenen Kasten.

In der CI laeuft die Datei im Job "Frontend Reporting Tests" mit
``ARES_REQUIRE_PLAYWRIGHT=1``. Alle Namen sind TESTWERTE.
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
PW = "Testpasswort-P24-1"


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
    assert "tests/test_livetest_p2_4_house_matrix_buttons_ui.py" in job
    assert 'ARES_REQUIRE_PLAYWRIGHT: "1"' in job


def test_policy_detail_may_shrink_below_table_width():
    """Statische Gegenprobe ohne Browser: das Grid-Element darf schrumpfen."""
    from tests.monolith_source import read_monolith_bundle

    html = read_monolith_bundle()
    start = html.index('id="admin-policy-detail"')
    tag = html[start:html.index(">", start)]
    assert "min-width:0" in tag
    grid = html[html.index('id="admin-policy-grid"'):]
    assert "overflow-x:auto" in grid[:grid.index(">")]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture()
def server():
    _playwright_sync_api()
    import httpx
    from cryptography.fernet import Fernet

    tmp = Path(tempfile.mkdtemp(prefix="p24_ui_"))
    port = _free_port()
    env = dict(os.environ)
    for key in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA"):
        (tmp / key).mkdir()
        env[key] = str(tmp / key)
    env.update({
        "DB_PATH": str(tmp / "ares_p24_ui.db"), "SECRET_KEY": "p24-ui-" + "x" * 40,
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
        r = httpx.post(base + "/auth/bootstrap-admin", json={
            "full_name": "Owner Test", "username": "owner", "password": PW, "email": None,
            "company_name": "TEST-P24 Firma (Testwert)", "home_jurisdiction": "CH"}, timeout=30)
        assert r.status_code == 201, r.text
        yield base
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


MEASURE = """(() => {
  const c = document.querySelector('#m-admin .admin-content');
  const cr = c.getBoundingClientRect();
  const box = (id) => { const e = document.getElementById(id); const r = e.getBoundingClientRect();
    return {visible: e.getClientRects().length > 0, left: r.left, right: r.right}; };
  const grid = document.getElementById('admin-policy-grid');
  return {content: {left: cr.left, right: cr.right, scroll: c.scrollWidth, client: c.clientWidth},
          page: {scroll: document.documentElement.scrollWidth, width: window.innerWidth},
          grid: {scroll: grid.scrollWidth, client: grid.clientWidth},
          save: box('btn-policy-save'), activate: box('btn-policy-activate')};
})()"""


@pytest.mark.parametrize("width", [1280, 1024])
def test_house_matrix_buttons_are_reachable_without_horizontal_scroll(server, width):
    base = server
    sync_api = _playwright_sync_api()
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": width, "height": 800})
            page.goto(base + "/app/ares.html")
            page.evaluate("document.getElementById('intro-screen') && document.getElementById('intro-screen').remove()")
            page.fill("#login-username", "owner")
            page.fill("#login-password", PW)
            page.evaluate("doLogin()")
            _wait(page, "typeof currentUser !== 'undefined' && currentUser && currentUser.role === 'admin'")
            page.evaluate("document.querySelectorAll('.overlay.open').forEach(function(o){o.classList.remove('open');})")
            page.evaluate("openAdminModal()")
            _wait(page, "document.getElementById('m-admin').classList.contains('open')")
            page.evaluate("adminShowSection('sec-policy')")
            _wait(page, "document.getElementById('sec-policy').style.display === 'grid'")
            _wait(page, "document.querySelector('#admin-policy-list') && "
                        "document.querySelector('#admin-policy-list').textContent.indexOf('Ares') >= 0")
            page.evaluate("adminPolicyCloneActive()")
            _wait(page, "document.getElementById('policy-clone-name')")
            page.fill("#policy-clone-name", f"Testpolicy P2-4 {width} (Testwert)")
            page.evaluate("adminPolicyCloneConfirm()")
            _wait(page, "document.getElementById('btn-policy-save').getClientRects().length > 0"
                        " && document.querySelector('#admin-policy-grid table')")
            page.wait_for_timeout(500)
            m = page.evaluate(MEASURE)
            for key in ("save", "activate"):
                btn = m[key]
                assert btn["visible"], (width, key, m)
                assert btn["left"] >= m["content"]["left"] - 0.5, (width, key, m)
                assert btn["right"] <= m["content"]["right"] + 0.5, (width, key, m)
                assert btn["right"] <= m["page"]["width"], (width, key, m)
            assert m["content"]["scroll"] <= m["content"]["client"], ("Inhaltsbereich scrollt waagrecht", m)
            assert m["page"]["scroll"] <= m["page"]["width"], ("Seite scrollt waagrecht", m)
            # Gegenprobe: die Tabelle ist wirklich breiter und scrollt im eigenen Kasten.
            assert m["grid"]["scroll"] > m["grid"]["client"], m
        finally:
            browser.close()
