"""H-299 P1 (Owner-Test 21.12.2026): KYC und Vertretung auf den Stammdaten kompakt.

Echter Ablauf: isolierter Backend-Prozess (Temp-DB/HOME/APPDATA, Wegwerf-KEK,
freier Port), echte App ``/app/ares.html``, echter Login in Chromium.

* KYC steht hinter der eingeklappten Zeile "KYC" mit Abzeichen
  "KYC offen" (KYC-Befund vom Server) bzw. "KYC vollständig" (kein KYC-Befund).
* Compliance geht nicht verloren: Sperrstatus und Sperrgruende (gleiche Quelle
  wie das Gate vor Finalisierung/Vertragsunterzeichnung) bleiben sichtbar,
  der Server sperrt unveraendert (release_ready false, KYC-Befund).
* Vertretung: ohne Vertretung nur die Aktion "Vertretung erfassen"; nach dem
  Erfassen steht die Vertretung sichtbar da, mit Widerrufsgrund.

Pflichtlauf im CI-Job "Frontend Reporting Tests" (``ARES_REQUIRE_PLAYWRIGHT=1``),
sonst sichtbarer Skip. Screenshots optional nach ``ARES_H299_SCREENSHOT_DIR``.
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
        reason="Playwright fehlt; Pflichtlauf im CI-Job 'Frontend Reporting Tests' (H-299 P1)",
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

    tmp = Path(tempfile.mkdtemp(prefix="h299_kyc_"))
    for sub in ("home", "appdata", "localappdata"):
        (tmp / sub).mkdir()
    port = _free_port()
    env = {
        **os.environ,
        "HOME": str(tmp / "home"), "USERPROFILE": str(tmp / "home"),
        "APPDATA": str(tmp / "appdata"), "LOCALAPPDATA": str(tmp / "localappdata"),
        "DB_PATH": str(tmp / "h299.db"), "SECRET_KEY": "h299-kyc-secret-key-0123456789abcdef",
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


_STATE = """() => {
  const q = (s) => document.querySelector(s);
  const vis = (s) => { const e = q(s); return !!e && e.checkVisibility({contentVisibilityAuto: true, visibilityProperty: true}); };
  const det = q('#sd-kyc-details');
  return {
    details: !!det, open: det ? det.open : null,
    kycState: det ? det.getAttribute('data-kyc-state') : null,
    badge: q('#sd-kyc-badge') ? q('#sd-kyc-badge').textContent : null,
    lockVisible: Array.from(document.querySelectorAll('#sd-client-compliance div')).some(d =>
      d.textContent === 'Gesperrt für Finalisierung und Vertragsunterzeichnung' && d.checkVisibility()),
    kycFindingVisible: vis('#sd-client-compliance li[data-reason-code="KYC_CONFIRMATION_MISSING"]'),
    kycFindingAttached: !!q('#sd-client-compliance li[data-reason-code="KYC_CONFIRMATION_MISSING"]'),
    kycFindingInFindingsBlock: !!q('#sd-findings-details li[data-reason-code="KYC_CONFIRMATION_MISSING"]'),
    findingsOpen: q('#sd-findings-details') ? q('#sd-findings-details').open : null,
    kycFormAttached: !!q('#kyc-form'), kycFormVisible: vis('#kyc-form'),
    repAdd: vis('#sd-rep-add') ? q('#sd-rep-add').textContent : null,
    repTypeVisible: vis('#rep-type'), repCount: q('#sd-rep') ? q('#sd-rep').getAttribute('data-rep-count') : null,
    repReasonVisible: vis('#rep-revoke-reason'),
    repText: q('#sd-rep') ? q('#sd-rep').innerText : '',
  };
}"""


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


def _open_sd(page, cid):
    close = "document.querySelectorAll('.overlay.open').forEach(function(o){o.classList.remove('open');})"
    page.evaluate(close)
    page.evaluate(f"loadClientById('{cid}')")
    page.wait_for_timeout(3000)
    page.evaluate(close)
    page.evaluate("go('sd')")
    page.wait_for_selector("#sd-kyc-details", state="attached", timeout=20000)
    page.wait_for_timeout(500)


def test_kyc_collapsed_with_badge_blockers_visible_and_representation_on_demand(server):
    sync_api = _playwright_sync_api()
    shots = os.environ.get("ARES_H299_SCREENSHOT_DIR")
    api = _Api(server)
    api("POST", "/auth/bootstrap-admin", {"username": USER, "password": PWD, "full_name": "H299 Admin",
                                          "company_name": "Probe AG", "home_jurisdiction": "CH"})
    status, login = api("POST", "/auth/login", {"username": USER, "password": PWD})
    assert status == 200, login
    api.token = login["access_token"]
    advisor_id = api("GET", "/auth/me")[1]["id"]
    stamp = str(int(time.time() * 1000))
    status, client = api("POST", "/clients", {
        "client_number": f"H299-{stamp}", "first_name": "Karin", "last_name": "Probe",
        "advisor_id": advisor_id, "household_type": "Einzelperson", "date_of_birth": "1970-03-01"})
    assert status == 201, client
    cid = client["id"]
    status, mandate = api("POST", f"/clients/{cid}/mandates",
                          {"mandate_number": f"M-{stamp}", "mandate_type": "Anlageberatung"})
    assert status == 201, mandate
    mid = mandate["id"]

    # Server-Gate unveraendert: ohne KYC-Bestaetigung kein Abschluss.
    gate = api("GET", f"/mandates/{mid}/client-onboarding/status")[1]
    assert gate["release_ready"] is False
    assert "KYC_CONFIRMATION_MISSING" in [f["reason_code"] for f in gate["findings"]]

    def shot(page, name):
        if shots:
            Path(shots).mkdir(parents=True, exist_ok=True)
            page.locator(".card:has(#sd-client-compliance)").screenshot(path=str(Path(shots) / name))

    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        errors: list[str] = []
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 1100})
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            _login(page, sync_api, server)
            _open_sd(page, cid)
            first = page.evaluate(_STATE)
            shot(page, "h299_p1_kyc_offen_eingeklappt.png")
            # Entscheid Koordinator 23.12. (#1131 x UX-07): der Befund steht im
            # eingeklappten UX-07-Block «Alle Gründe anzeigen» und wird nach dem
            # Aufklappen sichtbar; danach wieder zuklappen (Ruhezustand).
            page.click("#sd-findings-details > summary")
            page.wait_for_timeout(200)
            findings_open = page.evaluate(_STATE)
            page.click("#sd-findings-details > summary")
            page.wait_for_timeout(200)
            page.click("#sd-rep-add")
            page.wait_for_timeout(200)
            rep_open = page.evaluate(_STATE)
            page.click("#sd-kyc-details > summary")
            page.wait_for_timeout(200)
            kyc_open = page.evaluate(_STATE)
            page.select_option("#rep-type", "vollmacht")
            page.fill("#rep-name", "Max Probe")
            page.fill("#rep-scope", "Depot")
            page.fill("#rep-evidence", "Vollmacht vom 1.12.2026")
            page.click("#sd-rep-form button.btn:not(#sd-rep-add)")
            page.wait_for_function("() => document.querySelector('#sd-rep') && "
                                   "document.querySelector('#sd-rep').getAttribute('data-rep-count')==='1'",
                                   timeout=20000)
            page.wait_for_timeout(300)
            after_rep = page.evaluate(_STATE)
            shot(page, "h299_p1_vertretung_erfasst.png")

            # "KYC vollständig": Statusantwort ohne KYC-Befund (Server-Form wie
            # GET client-onboarding/status, nur die Befunde geleert).
            real = api("GET", f"/mandates/{mid}/client-onboarding/status")[1]
            done = dict(real, findings=[], release_ready=True)
            page.route("**/client-onboarding/status", lambda route: route.fulfill(
                status=200, content_type="application/json", body=json.dumps(done)))
            page.evaluate("renderClientCompliancePanel()")
            page.wait_for_function("() => document.querySelector('#sd-kyc-details') && "
                                   "document.querySelector('#sd-kyc-details').getAttribute('data-kyc-state')==='complete'",
                                   timeout=20000)
            complete = page.evaluate(_STATE)
            shot(page, "h299_p1_kyc_vollstaendig.png")
        finally:
            browser.close()

    # Eingeklappt, Abzeichen "offen", Sperre und KYC-Sperrgrund sichtbar.
    assert first["details"] and first["open"] is False, first
    assert first["kycState"] == "open" and first["badge"] == "KYC offen", first
    # #1131 x UX-07 (Entscheid Koordinator 23.12.): sichtbarer KYC-Grund ist das
    # Abzeichen «KYC offen» plus die sichtbare Sperre; die Befundzeile
    # KYC_CONFIRMATION_MISSING liegt im eingeklappten UX-07-Block (im DOM) und
    # ist nach dem Aufklappen sichtbar.
    assert first["lockVisible"], first
    assert first["kycFindingAttached"] and first["kycFindingInFindingsBlock"], first
    assert first["findingsOpen"] is False and not first["kycFindingVisible"], first
    assert findings_open["findingsOpen"] is True and findings_open["kycFindingVisible"], findings_open
    assert first["kycFormAttached"] and not first["kycFormVisible"], first
    # Ohne Vertretung: nur die Aktion.
    assert first["repAdd"] == "Vertretung erfassen" and first["repCount"] == "0", first
    assert not first["repTypeVisible"] and not first["repReasonVisible"], first
    assert "Vertretung und Verfügungsberechtigung" not in first["repText"], first
    assert rep_open["repTypeVisible"] and rep_open["repAdd"] is None, rep_open
    assert kyc_open["open"] and kyc_open["kycFormVisible"], kyc_open
    # Mit Vertretung: sichtbar, Widerrufsgrund dabei, Formular wieder zu.
    assert after_rep["repCount"] == "1" and "Max Probe" in after_rep["repText"], after_rep
    assert "Vertretung und Verfügungsberechtigung" in after_rep["repText"], after_rep
    assert after_rep["repReasonVisible"] and not after_rep["repTypeVisible"], after_rep
    assert after_rep["repAdd"] == "Weitere Vertretung erfassen", after_rep
    assert after_rep["open"] is True  # KYC bleibt nach dem Neuzeichnen offen
    # Ohne KYC-Befund: "KYC vollständig".
    assert complete["kycState"] == "complete" and complete["badge"] == "KYC vollständig", complete
    assert not complete["lockVisible"], complete
    assert not errors, errors


def test_ci_runs_this_behaviour_test_with_playwright_required():
    workflow = (BACKEND.parent / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    job = workflow[workflow.index("\n  vitest:"):]
    assert 'ARES_REQUIRE_PLAYWRIGHT: "1"' in job
    assert "tests/test_livetest_h299_kyc_compact_ui.py" in job


def test_module_is_loaded_packaged_and_adds_no_html_sink():
    frontend = BACKEND.parent / "ares-desktop" / "frontend"
    loader = (frontend / "desktop-api.js").read_text(encoding="utf-8")
    assert loader.count("script.src = './kyc-compact.js';") == 1
    package = json.loads((frontend.parent / "package.json").read_text(encoding="utf-8"))
    assert "frontend/kyc-compact.js" in package["build"]["files"]
    source = (frontend / "kyc-compact.js").read_text(encoding="utf-8")
    assert "innerHTML" not in source and "insertAdjacentHTML" not in source
