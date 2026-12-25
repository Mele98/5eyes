"""H-299 P4 (Owner-Test 21.12.2026): Zielerfassung kundenfreundlich.

``probability_pct`` ist die Eintrittswahrscheinlichkeit des Ziels (bedingtes
Ziel, Engine plant Betrag x pct/100), nicht die geforderte
Erfolgswahrscheinlichkeit (``success_probability_min_x100``). Die Maske fragt
"Ist das Ziel sicher?" mit fester Zuordnung sicher=100 / wahrscheinlich=75 /
moeglich=50; andere bestehende Werte bleiben als "Individuell" erhalten.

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
        reason="Playwright fehlt; Pflichtlauf im CI-Job 'Frontend Reporting Tests' (H-299 P4)",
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

    tmp = Path(tempfile.mkdtemp(prefix="h299_goal_"))
    for sub in ("home", "appdata", "localappdata"):
        (tmp / sub).mkdir()
    port = _free_port()
    env = {
        **os.environ,
        "HOME": str(tmp / "home"), "USERPROFILE": str(tmp / "home"),
        "APPDATA": str(tmp / "appdata"), "LOCALAPPDATA": str(tmp / "localappdata"),
        "DB_PATH": str(tmp / "h299.db"), "SECRET_KEY": "h299_goal-secret-key-0123456789abcdef",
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


_STATE = """() => {
  const sel = document.getElementById('nz-certainty');
  const pct = document.getElementById('nz-probability');
  const opt = sel && sel.options[sel.selectedIndex];
  return {
    sections: Array.from(document.querySelectorAll('#m-nz .nz-section')).map(e => e.textContent),
    certainty: sel ? sel.value : null,
    certaintyText: opt ? opt.textContent : '',
    pct: pct ? pct.value : null,
    pctVisible: pct ? pct.checkVisibility() : null,
    selectVisible: sel ? sel.checkVisibility() : false,
    advanced: ((document.querySelector('#nz-success-prob-field summary') || {}).textContent || ''),
  };
}"""


def _goals(api, mid):
    st, body = api("GET", f"/mandates/{mid}/goals")
    assert st == 200, body
    return body if isinstance(body, list) else body.get("goals", body.get("items", []))


def test_goal_form_asks_is_the_goal_certain_and_saves_fixed_mapping(server):
    sync_api = _playwright_sync_api()
    shots = os.environ.get("ARES_H299_SCREENSHOT_DIR")
    api = _Api(server)
    cid, mid = _seed(api, "Ziel")
    st, body = api("POST", f"/mandates/{mid}/goals", {
        "goal_family": "Vermögen", "goal_type": "Vermögensziel", "label": "Erbschaft Tante (fiktiv)", "rank": 1,
        "target_wealth_rappen": 10_000_000, "horizon_years": 8, "hardness": "Primär", "value_mode": "nominal",
        "probability_pct": 30})
    assert st == 201, body
    legacy_id = body["id"]

    def shot(page, name):
        if shots:
            Path(shots).mkdir(parents=True, exist_ok=True)
            page.locator("#m-nz .modal").screenshot(path=str(Path(shots) / name))

    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        errors: list[str] = []
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 1300})
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            _login(page, sync_api, server)
            _open(page, cid, "cf")
            page.evaluate("om('m-nz')")
            page.wait_for_selector("#nz-certainty", state="visible", timeout=20000)
            fresh = page.evaluate(_STATE)
            shot(page, "h299_p4_neues_ziel.png")
            page.fill("#nz-label", "Ferienhaus (fiktiv)")
            page.select_option("#nz-type", "Vermögensziel")
            page.fill("#nz-amount", "200000")
            page.select_option("#nz-certainty", "moeglich")
            chosen = page.evaluate(_STATE)
            page.click("#btn-nz-save")
            page.wait_for_function("() => !document.getElementById('m-nz').classList.contains('open')", timeout=20000)
            saved = {g["label"]: g for g in _goals(api, mid)}
            page.evaluate(f"openGoalEditor('{legacy_id}')")
            page.wait_for_function("() => document.getElementById('m-nz').classList.contains('open')", timeout=20000)
            page.wait_for_timeout(300)
            legacy = page.evaluate(_STATE)
            shot(page, "h299_p4_bestehendes_ziel_individuell.png")
            page.click("#btn-nz-save")
            page.wait_for_function("() => !document.getElementById('m-nz').classList.contains('open')", timeout=20000)
            new_id = saved["Ferienhaus (fiktiv)"]["id"]
            page.evaluate(f"openGoalEditor('{new_id}')")
            page.wait_for_function("() => document.getElementById('m-nz').classList.contains('open')", timeout=20000)
            page.wait_for_timeout(300)
            reopened = page.evaluate(_STATE)
        finally:
            browser.close()

    assert fresh["sections"] == ["Ziel", "Art und Priorität", "Betrag und Zeitpunkt", "Sicherheit"], fresh
    assert fresh["certainty"] == "sicher" and fresh["pct"] == "100", fresh
    assert fresh["selectVisible"] is True and fresh["pctVisible"] is False, fresh
    assert fresh["advanced"].startswith("Für Fachleute"), fresh
    assert chosen["pct"] == "50", chosen
    assert saved["Ferienhaus (fiktiv)"]["probability_pct"] == 50, saved
    assert legacy["certainty"] == "custom" and "30 %" in legacy["certaintyText"] and legacy["pct"] == "30", legacy
    after = {g["id"]: g for g in _goals(api, mid)}
    assert after[legacy_id]["probability_pct"] == 30  # nie still umgeschrieben
    assert reopened["certainty"] == "moeglich", reopened
    assert not errors, errors


def test_ci_runs_this_behaviour_test_with_playwright_required():
    workflow = (BACKEND.parent / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    job = workflow[workflow.index("\n  vitest:"):]
    assert 'ARES_REQUIRE_PLAYWRIGHT: "1"' in job
    assert "tests/test_livetest_h299_goal_form_ui.py" in job


def test_module_is_loaded_packaged_and_adds_no_html_sink():
    frontend = BACKEND.parent / "ares-desktop" / "frontend"
    loader = (frontend / "desktop-api.js").read_text(encoding="utf-8")
    assert loader.count("script.src = './goal-form.js';") == 1
    package = json.loads((frontend.parent / "package.json").read_text(encoding="utf-8"))
    assert "frontend/goal-form.js" in package["build"]["files"]
    source = (frontend / "goal-form.js").read_text(encoding="utf-8")
    assert "innerHTML" not in source and "insertAdjacentHTML" not in source
    # dokumentierte feste Zuordnung
    for key, pct in (("sicher", 100), ("wahrscheinlich", 75), ("moeglich", 50)):
        assert f"key: '{key}', pct: {pct}" in source
