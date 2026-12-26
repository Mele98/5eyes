"""H-299 P5 (Owner-Test 21.12.2026): "Nachhaltigkeitspräferenzen speichert nicht".

Befund: der Server speicherte (Tester: Version 3), die Karte zeichnete den
Fragebogen nach dem Speichern und nach dem Neuladen aber leer. Owner-Ablauf im
echten Browser gegen ein isoliertes Backend: waehlen -> speichern -> neu laden
-> die Wahl ist eingetragen; eine Speicherung = eine Version; das Eintragen
gilt nicht als ungesicherte Aenderung (kein Rueckfrage-Dialog beim Wechsel).

Pflichtlauf im CI-Job "Frontend Reporting Tests" (``ARES_REQUIRE_PLAYWRIGHT=1``).
Screenshots optional nach ``ARES_H299_SCREENSHOT_DIR``.
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
USER, PWD = "h299.admin", "H299-Probe-Passwort-2026!x"


def _playwright_sync_api():
    if os.environ.get("ARES_REQUIRE_PLAYWRIGHT") == "1":
        import playwright.sync_api as sync_api  # Pflicht: ImportError ist rot

        return sync_api
    return pytest.importorskip(
        "playwright.sync_api",
        reason="Playwright fehlt; Pflichtlauf im CI-Job 'Frontend Reporting Tests' (H-299 P5)",
    )


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class _Api:
    def __init__(self, base: str):
        self.base, self.token = base, None

    def __call__(self, method, path, body=None):
        req = urllib.request.Request(self.base + path, method=method,
                                     data=None if body is None else json.dumps(body).encode())
        req.add_header("Content-Type", "application/json")
        if self.token:
            req.add_header("Authorization", "Bearer " + self.token)
        try:
            with urllib.request.urlopen(req, timeout=300) as resp:
                return resp.status, json.loads(resp.read() or b"null")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()[:400]


@pytest.fixture(scope="module")
def server():
    _playwright_sync_api()
    from cryptography.fernet import Fernet

    tmp = Path(tempfile.mkdtemp(prefix="h299_esg_"))
    for sub in ("home", "appdata", "localappdata"):
        (tmp / sub).mkdir()
    port = _free_port()
    env = {
        **os.environ,
        "HOME": str(tmp / "home"), "USERPROFILE": str(tmp / "home"),
        "APPDATA": str(tmp / "appdata"), "LOCALAPPDATA": str(tmp / "localappdata"),
        "DB_PATH": str(tmp / "h299.db"), "SECRET_KEY": "h299_esg-secret-key-0123456789abcdef",
        "SERVE_MAIN_FRONTEND": "1", "PRICE_SCHEDULER_ENABLED": "0", "BACKUP_SCHEDULER_ENABLED": "0",
        "APP_ENV": "development", "TENANT_MASTER_KEK": Fernet.generate_key().decode(),
    }
    env.pop("DATABASE_URL", None)
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(BACKEND), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        deadline = time.time() + 180
        while time.time() < deadline:
            try:
                urllib.request.urlopen(base + "/", timeout=2)
                break
            except OSError:
                time.sleep(1)
        else:
            pytest.fail("Backend nicht gestartet")
        yield base
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=30)
        for _ in range(40):
            shutil.rmtree(tmp, ignore_errors=True)
            if not tmp.exists():
                break
            time.sleep(0.5)


def _login(page, sync_api, base):
    page.goto(base + "/app/ares.html")
    try:
        page.wait_for_selector("#intro-screen .intro-skip:not([disabled])", timeout=20000)
        page.click("#intro-screen .intro-skip")
        page.wait_for_timeout(1000)
    except sync_api.Error:
        pass
    page.evaluate("document.getElementById('intro-screen')&&document.getElementById('intro-screen').remove()")
    page.fill("#login-username", USER)
    page.fill("#login-password", PWD)
    page.evaluate("document.getElementById('btn-login-submit').click()")
    page.wait_for_timeout(3000)


def _open(page, cid, step):
    close = "document.querySelectorAll('.overlay.open').forEach(function(o){o.classList.remove('open');})"
    page.evaluate(close)
    page.evaluate(f"loadClientById('{cid}')")
    page.wait_for_timeout(3000)
    page.evaluate(close)
    page.evaluate(f"go('{step}')")
    page.wait_for_timeout(2500)
    page.evaluate(close)


def _seed(api, label="Karin"):
    api("POST", "/auth/bootstrap-admin", {"username": USER, "password": PWD, "full_name": "H299 Admin",
                                          "company_name": "Probe AG", "home_jurisdiction": "CH"})
    status, login = api("POST", "/auth/login", {"username": USER, "password": PWD})
    assert status == 200, login
    api.token = login["access_token"]
    advisor_id = api("GET", "/auth/me")[1]["id"]
    stamp = str(int(time.time() * 1000))
    status, client = api("POST", "/clients", {
        "client_number": f"H299-{stamp}", "first_name": label, "last_name": "Probe",
        "advisor_id": advisor_id, "household_type": "Einzelperson", "date_of_birth": "1970-03-01"})
    assert status == 201, client
    status, mandate = api("POST", f"/clients/{client['id']}/mandates",
                          {"mandate_number": f"M-{stamp}", "mandate_type": "Anlageberatung"})
    assert status == 201, mandate
    return client["id"], mandate["id"]


_STATE = """() => ({
  checked: Array.from(document.querySelectorAll('#sust-card input:checked')).map(e => e.id),
  channel: (document.getElementById('sust-channel') || {}).value || '',
  state: (document.getElementById('sust-state') || {dataset: {}}).dataset.state || '',
  note: (document.getElementById('sust-saved-note') || {}).textContent || '',
  yesHidden: (document.getElementById('sust-yes-block') || {}).hidden,
  dialog: !!document.querySelector('#m-ui-dialog.open'),
})"""


def test_saved_choice_is_shown_after_save_and_after_reload(server):
    sync_api = _playwright_sync_api()
    shots = os.environ.get("ARES_H299_SCREENSHOT_DIR")
    api = _Api(server)
    from tests.risk_fixture_helpers import standard_risk_payload

    cid, mid = _seed(api, "Dario")
    cid_b, mid_b = _seed(api, "Beat")
    for m in (mid, mid_b):
        assert api("POST", f"/mandates/{m}/risk-assessments", standard_risk_payload())[0] == 201

    def shot(page, name):
        if shots:
            Path(shots).mkdir(parents=True, exist_ok=True)
            page.locator("#sust-card").screenshot(path=str(Path(shots) / name))

    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        errors: list[str] = []
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 1100})
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            _login(page, sync_api, server)
            _open(page, cid, "rp")
            page.wait_for_selector("#sust-q1-yes", timeout=20000)
            empty = page.evaluate(_STATE)
            page.check("#sust-q1-yes")
            page.check("#sust-q2-esg_factors")
            page.check("#sust-info")
            page.select_option("#sust-channel", "phone")
            page.check("#sust-confirm")
            page.click("#btn-sust-save")
            page.wait_for_selector("#sust-saved-note", timeout=20000)
            after_save = page.evaluate(_STATE)
            shot(page, "h299_p5_nach_speichern.png")
            page.close()
            # Neu laden: neue Seite, neue Anmeldung.
            page = browser.new_page(viewport={"width": 1440, "height": 1100})
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            _login(page, sync_api, server)
            _open(page, cid, "rp")
            page.wait_for_selector("#sust-saved-note", timeout=20000)
            reloaded = page.evaluate(_STATE)
            shot(page, "h299_p5_nach_neuladen.png")
            # Wechsel auf B: keine Rueckfrage (Eintrag ist keine Eingabe), B leer.
            page.evaluate(f"void loadClientById('{cid_b}')")
            page.wait_for_timeout(1500)
            switch_dialog = page.evaluate(_STATE)["dialog"]
            page.wait_for_timeout(1500)
            page.evaluate("document.querySelectorAll('.overlay.open').forEach(function(o){o.classList.remove('open');})")
            page.evaluate("go('rp')")
            page.wait_for_selector("#sust-q1-yes", timeout=20000)
            page.wait_for_timeout(500)
            other = page.evaluate(_STATE)
        finally:
            browser.close()

    assert empty["checked"] == [] and empty["state"] == "unanswered", empty
    expected = ["sust-q1-yes", "sust-q2-esg_factors", "sust-info"]
    assert after_save["checked"] == expected and after_save["channel"] == "phone", after_save
    assert "Gespeichert (Version 1)" in after_save["note"], after_save
    assert reloaded["checked"] == expected and reloaded["channel"] == "phone", reloaded
    assert reloaded["state"] == "preference_stated" and reloaded["yesHidden"] is False, reloaded
    assert "sust-confirm" not in reloaded["checked"]  # neue Fassung braucht neue Bestaetigung
    assert switch_dialog is False
    assert other["checked"] == [] and other["state"] == "unanswered" and other["note"] == "", other
    current = api("GET", f"/mandates/{mid}/sustainability-preferences")[1]
    assert current["current"]["esg_characteristic"] == "esg_factors" and len(current["history"]) == 1, current
    assert not errors, errors


def test_ci_runs_this_behaviour_test_with_playwright_required():
    workflow = (BACKEND.parent / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    job = workflow[workflow.index("\n  vitest:"):]
    assert 'ARES_REQUIRE_PLAYWRIGHT: "1"' in job
    assert "tests/test_livetest_h299_esg_reload_ui.py" in job


def test_module_is_loaded_packaged_and_adds_no_html_sink():
    frontend = BACKEND.parent / "ares-desktop" / "frontend"
    loader = (frontend / "desktop-api.js").read_text(encoding="utf-8")
    assert loader.count("script.src = './sust-prefill.js';") == 1
    package = json.loads((frontend.parent / "package.json").read_text(encoding="utf-8"))
    assert "frontend/sust-prefill.js" in package["build"]["files"]
    source = (frontend / "sust-prefill.js").read_text(encoding="utf-8")
    assert "innerHTML" not in source and "insertAdjacentHTML" not in source
