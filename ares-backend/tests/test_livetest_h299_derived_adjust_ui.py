"""H-299 P3 (Owner-Test 21.12.2026): automatisch erzeugte Cashflows anpassen.

Echter Ablauf gegen ein isoliertes Backend (Temp-DB/HOME, Wegwerf-KEK) mit der
echten App ``/app/ares.html`` in Chromium:

* Mietertrag (⚙ AUTO) hat «Anpassen», die Amortisation nicht (bleibt an der
  Quelle).
* «Anpassen» übernimmt den Vorschlag als eigene Zeile und öffnet den
  Cashflow-Editor; Betrag/Ende ändern und speichern.
* Danach: Zeile «⚙ AUTO · angepasst» mit dem automatischen Vorschlag daneben,
  kein zweiter AUTO-Mietertrag, keine Doppelerfassungs-Warnung, Summe zählt
  den angepassten Betrag genau einmal -- auch nach dem Neuladen der Seite.
* «Zurücksetzen» löscht die Anpassung, der Vorschlag gilt wieder.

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
        reason="Playwright fehlt; Pflichtlauf im CI-Job 'Frontend Reporting Tests' (H-299 P3)",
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

    tmp = Path(tempfile.mkdtemp(prefix="h299_p3_"))
    for sub in ("home", "appdata", "localappdata"):
        (tmp / sub).mkdir()
    port = _free_port()
    env = {
        **os.environ,
        "HOME": str(tmp / "home"), "USERPROFILE": str(tmp / "home"),
        "APPDATA": str(tmp / "appdata"), "LOCALAPPDATA": str(tmp / "localappdata"),
        "DB_PATH": str(tmp / "h299.db"), "SECRET_KEY": "h299_p3-secret-key-0123456789abcdef",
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
  const rows = Array.from(document.querySelectorAll('#zufluss-rows .cf-row, #abfluss-rows .cf-row'));
  const txt = r => r.innerText.replace(/\\s+/g, ' ').trim();
  const hint = document.getElementById('cf-dupe-hint');
  return {
    derived: rows.filter(r => r.classList.contains('cf-derived')).map(r => ({text: txt(r),
      adjust: !!r.querySelector('.cf-adjust-btn'), id: r.getAttribute('data-derived-id') || ''})),
    adjusted: rows.filter(r => (r.getAttribute('data-cfid') || '').startsWith('auto.')).map(r => ({text: txt(r),
      id: r.getAttribute('data-cfid'), reset: !!r.querySelector('.cf-reset-btn'),
      deleteVisible: !!(r.querySelector('.btn-ico.d') && !r.querySelector('.btn-ico.d').hidden)})),
    dupeHint: hint && hint.style.display !== 'none' ? hint.innerText : '',
  };
}"""


def _income(api, cid) -> int:
    return api("GET", f"/clients/{cid}/cashflow-summary")[1]["recurring_income_rappen"]


def test_adjust_reload_and_reset_derived_rent(server):
    from datetime import date

    sync_api = _playwright_sync_api()
    shots = os.environ.get("ARES_H299_SCREENSHOT_DIR")
    api = _Api(server)
    cid, _mid = _seed(api, "Holger")
    status, house = api("POST", f"/clients/{cid}/wealth-positions", {
        "label": "Renditeobjekt", "position_type": "Immobilien", "assignment": "Anderes Vermögen",
        "current_value_rappen": 90000000, "currency": "CHF", "property_rental_income_rappen": 2400000})
    assert status == 201, house
    status, mortgage = api("POST", f"/clients/{cid}/wealth-positions", {
        "label": "Hypothek Renditeobjekt", "position_type": "Hypothek", "assignment": "Verbindlichkeit",
        "current_value_rappen": 40000000, "currency": "CHF", "mortgage_interest_rate_bps": 150,
        "mortgage_amortization_rappen": 500000, "mortgage_amortization_type": "Direkt"})
    assert status == 201, mortgage
    income_before = _income(api, cid)
    end_year = date.today().year + 3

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
            page.wait_for_selector("#zufluss-rows .cf-adjust-btn", timeout=15000)
            initial = page.evaluate(_STATE)
            shot(page, "#page-cf", "h299_p3_vorher.png")
            page.click("#zufluss-rows .cf-adjust-btn")
            page.wait_for_selector("#m-acf.open", timeout=15000)
            editor = page.evaluate("() => ({label: document.getElementById('acf-label').value,"
                                   " amount: document.getElementById('acf-amount').value})")
            page.fill("#acf-amount", "18000")
            page.evaluate(f"setInputValue('acf-valid-until','{end_year}-12-31');syncCashflowModalState()")
            shot(page, "#m-acf .modal", "h299_p3_editor.png")
            page.evaluate("saveCashflow()")
            page.wait_for_timeout(2500)
            page.wait_for_selector(".cf-row[data-cfid^='auto.'] .cf-adjusted-note", timeout=15000)
            adjusted = page.evaluate(_STATE)
            income_adjusted = _income(api, cid)
            shot(page, "#page-cf", "h299_p3_angepasst.png")
            # Neue Sitzung (Seite neu geladen, neu angemeldet): Anpassung bleibt.
            page.close()
            page = browser.new_page(viewport={"width": 1440, "height": 1100})
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            _login(page, sync_api, server)
            _open(page, cid, "cf")
            page.wait_for_selector(".cf-row[data-cfid^='auto.'] .cf-adjusted-note", timeout=15000)
            reloaded = page.evaluate(_STATE)
            # Zuruecksetzen
            page.click(".cf-row[data-cfid^='auto.'] .cf-reset-btn")
            page.wait_for_timeout(500)
            page.evaluate("uiDialogSubmit()")
            page.wait_for_timeout(2500)
            page.wait_for_selector("#zufluss-rows .cf-adjust-btn", timeout=15000)
            reset = page.evaluate(_STATE)
            shot(page, "#page-cf", "h299_p3_zurueckgesetzt.png")
        finally:
            browser.close()

    rent = [d for d in initial["derived"] if d["text"].startswith("Mieteinnahmen: Renditeobjekt")]
    amort = [d for d in initial["derived"] if d["text"].startswith("Amortisation: Hypothek Renditeobjekt")]
    interest = [d for d in initial["derived"] if d["text"].startswith("Hypothekarzins: Hypothek Renditeobjekt")]
    assert len(rent) == 1 and rent[0]["adjust"] and rent[0]["id"] == f"derived:rental_income:{house['id']}", initial
    assert len(amort) == 1 and not amort[0]["adjust"], initial
    assert len(interest) == 1 and interest[0]["adjust"], initial
    assert editor == {"label": "Mieteinnahmen: Renditeobjekt", "amount": "24000"}, editor

    for state in (adjusted, reloaded):
        assert not [d for d in state["derived"] if d["text"].startswith("Mieteinnahmen")], state
        assert len(state["adjusted"]) == 1, state
        row = state["adjusted"][0]
        assert row["id"].startswith(f"auto.rental_income.{house['id']}."), row
        assert "⚙ AUTO · angepasst" in row["text"] and "18'000" in row["text"], row
        assert "Automatischer Vorschlag: CHF 24'000" in row["text"], row
        assert row["reset"] and not row["deleteVisible"], row
        assert state["dupeHint"] == "", state
    assert income_before == 2400000 and income_adjusted == 1800000, (income_before, income_adjusted)

    assert [d for d in reset["derived"] if d["text"].startswith("Mieteinnahmen") and d["adjust"]], reset
    assert reset["adjusted"] == [], reset
    assert _income(api, cid) == 2400000
    assert not errors, errors


def test_ci_runs_this_behaviour_test_with_playwright_required():
    workflow = (BACKEND.parent / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    job = workflow[workflow.index("\n  vitest:"):]
    assert 'ARES_REQUIRE_PLAYWRIGHT: "1"' in job
    assert "tests/test_livetest_h299_derived_adjust_ui.py" in job


def test_module_is_loaded_packaged_and_adds_no_html_sink():
    frontend = BACKEND.parent / "ares-desktop" / "frontend"
    loader = (frontend / "desktop-api.js").read_text(encoding="utf-8")
    assert loader.count("script.src = './derived-cashflow-adjust.js';") == 1
    package = json.loads((frontend.parent / "package.json").read_text(encoding="utf-8"))
    assert "frontend/derived-cashflow-adjust.js" in package["build"]["files"]
    source = (frontend / "derived-cashflow-adjust.js").read_text(encoding="utf-8")
    assert "innerHTML" not in source and "insertAdjacentHTML" not in source
