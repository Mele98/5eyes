"""H-213: Abschlusspflichten des Beraters im echten Browser (Seite Portfolio).

Befund aus dem End-to-End-Durchlauf: Kundenbeduerfnisse/Gruende der Empfehlung
(Art. 15 FIDLEG) und die Kundenbestaetigung zum Risikoprofil (W033) waren nur
in der Administration mit von Hand eingegebener Mandats-ID erfassbar -- ein
Berater konnte ohne Admin keine Empfehlung finalisieren.

Ablauf gegen ein echtes, isoliertes Backend (Wegwerf-DB/KEK/HOME, freier Port):
Mandat mit Risikoprofil, Strategie und Empfehlungslauf (synthetische
Produktnachweise ueber den echten Pflegeweg), Owner-Texte der Firma als
TESTWERT (Vier-Augen). Der Berater sieht auf "Portfolio" genau die offenen
Pflichten, erfasst sie dort, danach meldet der Server nichts mehr offen und die
Karte verschwindet. Alle Namen sind TESTWERTE.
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
PW = "Testpasswort-H213-1"
PW_FIRST = "Testpasswort-H213-Erst-1"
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
    assert "tests/test_livetest_h213_advisor_closing_ui.py" in job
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

    tmp = Path(tempfile.mkdtemp(prefix="h213_ui_"))
    port = _free_port()
    env = dict(os.environ)
    for key in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA"):
        (tmp / key).mkdir()
        env[key] = str(tmp / key)
    env.update({
        "DB_PATH": str(tmp / "ares_h213_ui.db"), "SECRET_KEY": "h213-ui-" + "x" * 40,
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
        yield base, httpx, tmp / "ares_h213_ui.db"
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
    from tests.risk_fixture_helpers import standard_risk_payload

    r = httpx.post(base + "/auth/bootstrap-admin", json={
        "full_name": "Owner Test", "username": "owner", "password": PW, "email": None,
        "company_name": "TEST-H213 Firma (Testwert)", "home_jurisdiction": "CH"}, timeout=30)
    assert r.status_code == 201, r.text
    admin = {"Authorization": "Bearer " + r.json()["access_token"]}
    import sqlite3

    with sqlite3.connect(str(db_path)) as conn:  # TESTWERT wie H-210/H-211
        conn.execute("UPDATE tenants SET max_users = NULL")
    r = httpx.post(base + "/users", headers=admin, timeout=30, json={
        "username": "berater", "password": PW_FIRST, "full_name": "Berta Beispiel (Test)", "role": "advisor"})
    assert r.status_code in (200, 201), r.text
    tok = httpx.post(base + "/auth/login", json={"username": "berater", "password": PW_FIRST}, timeout=30).json()
    httpx.post(base + "/auth/change-password", timeout=30, headers={"Authorization": "Bearer " + tok["access_token"]},
               json={"current_password": PW_FIRST, "new_password": PW})
    adv = {"Authorization": "Bearer " + httpx.post(base + "/auth/login", json={
        "username": "berater", "password": PW}, timeout=30).json()["access_token"]}
    me = httpx.get(base + "/auth/me", headers=adv, timeout=30).json()
    c = httpx.post(base + "/clients", headers=adv, timeout=60, json={
        "client_number": "K-H213-1", "first_name": "Anna", "last_name": "Beispiel (Test)", "advisor_id": me["id"],
        "household_type": "Einzelperson", "date_of_birth": "1975-05-01"})
    assert c.status_code in (200, 201), c.text
    c = c.json()
    m = httpx.post(base + f"/clients/{c['id']}/mandates", headers=adv, timeout=60,
                   json={"mandate_number": "M-H213-1", "mandate_type": "Anlageberatung"})
    assert m.status_code in (200, 201), m.text
    m = m.json()
    r = httpx.post(base + f"/mandates/{m['id']}/risk-assessments", headers=adv, timeout=60,
                   json=standard_risk_payload())
    assert r.status_code == 201, r.text
    r = httpx.post(base + f"/clients/{c['id']}/wealth-positions", headers=adv, timeout=60, json={
        "label": "Depot CHF (Test)", "position_type": "Depot", "assignment": "Beratungsvermögen",
        "current_value_rappen": 50_000_000, "currency": "CHF", "depot_bank": "Testbank (Test)",
        "alloc_equities_bps": 6000, "alloc_bonds_bps": 3000, "alloc_liquidity_bps": 1000})
    assert r.status_code in (200, 201), r.text
    r = httpx.post(base + f"/mandates/{m['id']}/target-allocation/generate", headers=adv, timeout=180, json={})
    assert r.status_code in (200, 201), r.text
    path = f"/mandates/{m['id']}/recommendations/generate"
    r = httpx.post(base + path, headers=adv, timeout=180, json={})
    if r.status_code == 409 and "PRODUCT_EVIDENCE_" in r.text:
        from product_evidence_test_support import provision_database

        provision_database(db_path)
        r = httpx.post(base + path, headers=adv, timeout=180, json={})
    assert r.status_code in (200, 201), r.text
    # Owner-Texte der Firma (Vertragsvorlage, Kundenerklaerung) als TESTWERT, Vier-Augen.
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from tests.client_onboarding_fixture import ensure_test_contract_layer_tenant

    owner_id = httpx.get(base + "/auth/me", headers=admin, timeout=30).json()["id"]
    engine = create_engine(f"sqlite:///{db_path}", connect_args={"timeout": 60})
    try:
        with sessionmaker(bind=engine)() as db:
            ensure_test_contract_layer_tenant(db, "main", actor_id=owner_id)
            db.commit()
    finally:
        engine.dispose()
    return c["id"], m["id"]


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


def test_advisor_records_closing_duties_on_the_portfolio_page(server):
    base, httpx, db_path = server
    client_id, mandate_id = _seed(base, httpx, db_path)
    adv = {"Authorization": "Bearer " + httpx.post(base + "/auth/login", json={
        "username": "berater", "password": PW}, timeout=30).json()["access_token"]}
    status = httpx.get(base + f"/mandates/{mandate_id}/contract-layer", headers=adv, timeout=60).json()
    assert status["advice_rationale_missing"] is True
    assert status["w033"]["declaration_confirmed"] is False
    sync_api = _playwright_sync_api()
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            _login(page, base, "berater")
            _wait(page, "typeof currentUser !== 'undefined' && currentUser && currentUser.role === 'advisor'")
            page.evaluate(CLOSE)
            page.evaluate(f"loadClientById('{client_id}')")
            _wait(page, f"typeof currentMandateId !== 'undefined' && currentMandateId === '{mandate_id}'", timeout=30)
            page.evaluate(CLOSE)
            page.evaluate("go('po')")
            _wait(page, "window.AresAdvisorClosing && document.getElementById('ac-closing-card')"
                        " && document.getElementById('ac-closing-card').style.display !== 'none'", timeout=30)
            page.evaluate(CLOSE)
            assert _visible(page, "#ac-needs") and _visible(page, "#btn-ac-w033-declaration")
            # leere Eingabe: Fehlermeldung, nichts gespeichert
            page.click("#btn-ac-rationale")
            page.wait_for_timeout(500)
            assert _visible(page, "#ac-needs")
            page.fill("#ac-needs", "Kapitalerhalt mit moderatem Wachstum (Testwert)")
            page.fill("#ac-reasons", "Ausgewogene Strategie passend zum Risikoprofil (Testwert)")
            page.click("#btn-ac-rationale")
            _wait(page, "!document.getElementById('ac-needs')", timeout=20)
            page.click("#btn-ac-w033-declaration")
            _wait(page, "document.getElementById('ac-closing-card').style.display === 'none'", timeout=20)
            assert errors == [], errors
        finally:
            browser.close()
    status = httpx.get(base + f"/mandates/{mandate_id}/contract-layer", headers=adv, timeout=60).json()
    assert status["advice_rationale_missing"] is False
    assert status["w033"]["declaration_confirmed"] is True
    assert not [f for f in status["findings"] if f["reason_code"] == "W033_DECLARATION_MISSING"]
