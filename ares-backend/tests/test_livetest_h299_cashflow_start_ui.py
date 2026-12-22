"""H-299 P2 (Owner-Test 21.12.2026): Startdatum der Cashflow-Erfassung.

Echter Ablauf gegen ein isoliertes Backend (Temp-DB/HOME, Wegwerf-KEK) mit der
echten App ``/app/ares.html`` in Chromium:

* Neuer laufender Cashflow: Start mit dem laufenden Monat vorbelegt.
* Start in der Vergangenheit bleibt erlaubt und heisst "läuft bereits"
  (Liste und Maske: Berechnung ab heute).
* Einmaliger Betrag mit Datum vor heute: neu nicht erfassbar (kein POST,
  Rueckmeldung in der Maske); bestehende heissen "bereits erfolgt".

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
        reason="Playwright fehlt; Pflichtlauf im CI-Job 'Frontend Reporting Tests' (H-299 P2)",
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

    tmp = Path(tempfile.mkdtemp(prefix="h299_cf_"))
    for sub in ("home", "appdata", "localappdata"):
        (tmp / sub).mkdir()
    port = _free_port()
    env = {
        **os.environ,
        "HOME": str(tmp / "home"), "USERPROFILE": str(tmp / "home"),
        "APPDATA": str(tmp / "appdata"), "LOCALAPPDATA": str(tmp / "localappdata"),
        "DB_PATH": str(tmp / "h299.db"), "SECRET_KEY": "h299_cf-secret-key-0123456789abcdef",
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


_ROWS = """() => Array.from(document.querySelectorAll('#zufluss-rows .cf-row, #zufluss-rows [data-cfid]'))
  .map(r => r.innerText.replace(/\\s+/g, ' ').trim())"""
_NOTE = """() => { const n = document.getElementById('acf-start-note');
  return {start: document.getElementById('acf-valid-from').value,
          state: n && !n.hidden ? n.getAttribute('data-start-state') : '',
          text: n && !n.hidden ? n.textContent : '',
          error: (document.getElementById('acf-error') || {}).textContent || ''}; }"""


def test_cashflow_start_defaults_running_label_and_past_one_off_block(server):
    from datetime import date

    sync_api = _playwright_sync_api()
    shots = os.environ.get("ARES_H299_SCREENSHOT_DIR")
    api = _Api(server)
    cid, _mid = _seed(api)
    for body in (
        {"cashflow_type": "Income", "label": "Rente seit 2015", "amount_rappen": 100000, "currency": "CHF",
         "frequency": "monatlich", "nature": "wiederkehrend", "valid_from": "2015-04-01", "notes": "Sonstiges"},
        {"cashflow_type": "Income", "label": "Erbschaft erhalten", "amount_rappen": 5000000, "currency": "CHF",
         "frequency": "einmalig", "nature": "einmalig", "valid_from": "2020-03-01", "valid_until": "2020-03-01",
         "timing_precision": "day", "notes": "Sonstiges"},
    ):
        status, res = api("POST", f"/clients/{cid}/cashflows", body)
        assert status == 201, res
    before = len(api("GET", f"/clients/{cid}/cashflows")[1])
    today = date.today()
    month_start = today.replace(day=1).isoformat()
    future = date(today.year + 2, 6, 30).isoformat()

    def shot(page, sel, name):
        if shots:
            Path(shots).mkdir(parents=True, exist_ok=True)
            page.locator(sel).first.screenshot(path=str(Path(shots) / name))

    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        errors: list[str] = []
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 1100})
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            _login(page, sync_api, server)
            _open(page, cid, "cf")
            rows = page.evaluate(_ROWS)
            shot(page, "#zufluss-rows", "h299_p2_liste.png")
            page.evaluate("openNewCashflow('Income')")
            page.wait_for_timeout(300)
            new_recurring = page.evaluate(_NOTE)
            shot(page, "#m-acf .modal", "h299_p2_neu_laufender_monat.png")
            page.evaluate("setInputValue('acf-valid-from','2015-04-01');syncCashflowModalState()")
            running = page.evaluate(_NOTE)
            shot(page, "#m-acf .modal", "h299_p2_laeuft_bereits.png")
            page.select_option("#acf-freq", "einmalig")
            page.wait_for_timeout(200)
            page.evaluate("setInputValue('acf-valid-from','');setInputValue('acf-valid-until','');syncCashflowModalState()")
            switched = page.evaluate(_NOTE)
            page.evaluate("setInputValue('acf-valid-from','2020-03-01');syncCashflowModalState()")
            page.fill("#acf-label", "Erbschaft nachtragen")
            page.fill("#acf-amount", "50000")
            past = page.evaluate(_NOTE)
            page.evaluate("saveCashflow()")
            page.wait_for_timeout(1500)
            blocked = page.evaluate(_NOTE)
            shot(page, "#m-acf .modal", "h299_p2_einmalig_vergangen.png")
            page.evaluate(f"setInputValue('acf-valid-from','{future}');syncCashflowModalState()")
            future_state = page.evaluate(_NOTE)
        finally:
            browser.close()

    after = len(api("GET", f"/clients/{cid}/cashflows")[1])
    text = " | ".join(rows)
    assert "läuft bereits (seit 01.04.2015)" in text and "ab 01.04.2015" not in text, rows
    assert "bereits erfolgt (im heutigen Vermögen enthalten)" in text, rows
    assert new_recurring["start"] == month_start and new_recurring["state"] == "", new_recurring
    assert running["state"] == "running" and "Berechnung ab heute" in running["text"], running
    assert switched["start"] == "" and switched["state"] == "", switched
    assert past["state"] == "past-one-off" and "bereits geflossen" in past["text"], past
    assert "Nicht gespeichert" in blocked["error"] and after == before, (blocked, before, after)
    assert future_state["state"] == "", future_state
    assert not errors, errors


def test_ci_runs_this_behaviour_test_with_playwright_required():
    workflow = (BACKEND.parent / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    job = workflow[workflow.index("\n  vitest:"):]
    assert 'ARES_REQUIRE_PLAYWRIGHT: "1"' in job
    assert "tests/test_livetest_h299_cashflow_start_ui.py" in job


def test_module_is_loaded_packaged_and_adds_no_html_sink():
    frontend = BACKEND.parent / "ares-desktop" / "frontend"
    loader = (frontend / "desktop-api.js").read_text(encoding="utf-8")
    assert loader.count("script.src = './cashflow-start.js';") == 1
    package = json.loads((frontend.parent / "package.json").read_text(encoding="utf-8"))
    assert "frontend/cashflow-start.js" in package["build"]["files"]
    source = (frontend / "cashflow-start.js").read_text(encoding="utf-8")
    assert "innerHTML" not in source and "insertAdjacentHTML" not in source
