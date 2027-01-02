"""H-282 P2-6: keine internen Sperrgruende im Kundengespraech.

Befund (Kaeuferpruefung, Beleg audit-a-ui/shots/talk.png), am aktuellen
Stand nachgestellt: im Modus "Gespraech" (hud-calm.js, body.hc-talk) zeigte die
Stammdatenseite dem Kunden "Gesperrt fuer Finalisierung und
Vertragsunterzeichnung" mit "Zu tun: Berater: ..." und "Zu tun: Ein Firmen-Admin
ergaenzt unter Administration > ...", das Portfolio den Einrichtungshinweis des
Produktuniversums ("Bitte die Administration informieren") und die rohe Meldung
"Portfolio konnte nicht generiert werden: Keine Soll-Allokation gefunden";
Meldungen tragen technische Codes wie "[READONLY_SCOPE]"; die KYC-Wiedervorlage
meldete "keine wirksame, freigegebene Policy der Firma - Erfassung gesperrt".

Geprueft im echten Browser (Berater, Wegwerf-Backend): im Gespraech ist auf
keinem der sieben Schritte "Zu tun", "Firmen-Admin", "Administration", "Policy",
"Erfassung gesperrt" oder ein
Reason-Code (GROSS_MIT_UNTERSTRICH) sichtbar; statt der Befunde steht ein ruhiger
Satz; eine waehrend des Gespraechs erscheinende Meldung verliert ihren Code.
Gegenprobe: im Arbeitsmodus bleiben alle Details fuer den Berater sichtbar.

In der CI laeuft die Datei im Job "Frontend Reporting Tests" mit
``ARES_REQUIRE_PLAYWRIGHT=1``. Alle Namen sind TESTWERTE.
"""
from __future__ import annotations

import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
PW = "Testpasswort-P26-1"
PW_FIRST = "Testpasswort-P26-Erst-1"
CLOSE = ("document.querySelectorAll('.overlay.open').forEach(function(o){o.classList.remove('open');"
         "o.style.display='none';})")
STEPS = ["sd", "vg", "cf", "rp", "al", "po", "rv"]
INTERNAL = re.compile(r"Zu tun|Firmen-Admin|Administration|Policy|Erfassung gesperrt|\b[A-Z][A-Z0-9]{2,}_[A-Z0-9_]{2,}\b")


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
    assert "tests/test_livetest_p2_6_talk_mode_calm_reasons_ui.py" in job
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

    tmp = Path(tempfile.mkdtemp(prefix="p26_ui_"))
    port = _free_port()
    env = dict(os.environ)
    for key in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA"):
        (tmp / key).mkdir()
        env[key] = str(tmp / key)
    env.update({
        "DB_PATH": str(tmp / "ares_p26_ui.db"), "SECRET_KEY": "p26-ui-" + "x" * 40,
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
        yield base, httpx, tmp / "ares_p26_ui.db"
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
    from tests.risk_fixture_helpers import standard_risk_payload

    r = httpx.post(base + "/auth/bootstrap-admin", json={
        "full_name": "Owner Test", "username": "owner", "password": PW, "email": None,
        "company_name": "TEST-P26 Firma (Testwert)", "home_jurisdiction": "CH"}, timeout=30)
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
        "client_number": "K-P26-1", "first_name": "Anna", "last_name": "Beispiel (Test)",
        "advisor_id": me["id"], "household_type": "Einzelperson", "date_of_birth": "1970-05-01"})
    assert c.status_code in (200, 201), c.text
    cid = c.json()["id"]
    m = httpx.post(base + f"/clients/{cid}/mandates", headers=adv, timeout=30,
                   json={"mandate_number": "M-P26-1", "mandate_type": "Anlageberatung"})
    assert m.status_code == 201, m.text
    r = httpx.post(base + f"/mandates/{m.json()['id']}/risk-assessments", headers=adv, timeout=30,
                   json=standard_risk_payload())
    assert r.status_code == 201, r.text
    r = httpx.post(base + f"/clients/{cid}/wealth-positions", headers=adv, timeout=30, json={
        "label": "Depot CHF (fiktiv)", "position_type": "Depot", "assignment": "Beratungsvermögen",
        "current_value_rappen": 50000000, "currency": "CHF", "depot_bank": "Testbank Fiktiv",
        "alloc_equities_bps": 6000, "alloc_bonds_bps": 3000, "alloc_liquidity_bps": 1000})
    assert r.status_code in (200, 201), r.text
    return cid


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


def _go(page, step: str) -> None:
    page.evaluate(f"go('{step}', document.querySelector('.tstep[data-page=\"{step}\"]'))")
    page.wait_for_timeout(1500)
    page.evaluate(CLOSE)


WRAP_FINDINGS = """(function(){
  var d = document.getElementById('sd-findings-details');
  if (!d) {
    var li = document.querySelector('#sd-client-compliance li[data-reason-code]');
    if (!li) return false;
    var list = li.parentNode;
    d = document.createElement('details');
    d.id = 'sd-findings-details';
    d.setAttribute('data-internal-block', 'findings');
    var s = document.createElement('summary');
    s.textContent = 'Alle Gründe anzeigen (' + list.querySelectorAll('li').length + ')';
    d.appendChild(s);
    list.parentNode.insertBefore(d, list);
    d.appendChild(list);
  }
  d.open = true;
  return true;
})()"""


def _open_findings(page) -> None:
    # UX-07 (#1046) legt die Befundliste in ein aufklappbares <details> ("Alle Gruende
    # anzeigen"). Fehlt stammdaten-tasks.js in diesem Stand, stellt die Probe dieselbe
    # DOM-Lage nach (Codex H-287, #1046 x #1051): das Ausblenden darf nicht an der Lage
    # der Liste haengen, sondern am Attribut data-internal-block.
    assert page.evaluate(WRAP_FINDINGS) is True, "Befundliste der Stammdaten fehlt"
    page.wait_for_timeout(400)  # hud-calm.js zieht den ruhigen Satz nach (MutationObserver)


# Codex H-287 (#1051 x #1052): Vier-Augen-Hinweis in der Statuszeile der Publikation.
# Der Zustand "Entwurf, gesperrt wegen FOUR_EYES_REQUIRED" wird gesetzt, wie ihn
# GET /allocation-publication liefert (TESTWERT, ohne Strategie-Lauf).
CHIP_BLOCKED = """(() => {
  window.__p26TaId = window.__p26TaId || allocationPublicationTaId;
  allocationPublicationTaId = function(){ return 'ta-p26-test'; };
  allocationPublicationState = {publication_status: 'DRAFT', can_publish: false,
    target_allocation_id: 'ta-p26-test', blocker_codes: ['FOUR_EYES_REQUIRED']};
  renderAllocationPublication();
  const chip = document.getElementById('aa-publication-status');
  const btn = document.getElementById('btn-aa-publish');
  return {chip: chip.getClientRects().length ? chip.innerText : '', title: btn ? btn.title : ''};
})()"""
CHIP_NOW = """(() => {
  const chip = document.getElementById('aa-publication-status');
  const btn = document.getElementById('btn-aa-publish');
  return {chip: chip.getClientRects().length ? chip.innerText : '', title: btn ? btn.title : ''};
})()"""
CHIP_RESTORE = "(() => { if (window.__p26TaId) { allocationPublicationTaId = window.__p26TaId; } allocationPublicationState = null; renderAllocationPublication(); })()"
FOUR_EYES = re.compile(r"[Zz]weite Person|Ein-Personen-Firma|Administration|Admin")


def _page_text(page) -> str:
    # innerText liefert nur Gerendertes (display:none / hidden zaehlen nicht).
    return page.evaluate("document.querySelector('main.content .page.active').innerText")


def _set_talk(page, on: bool) -> None:
    page.evaluate(f"window.AresHudCalm.setTalk({'true' if on else 'false'})")
    _wait(page, ("" if on else "!") + "document.body.classList.contains('hc-talk')")
    page.wait_for_timeout(600)


def test_talk_mode_shows_calm_text_instead_of_internal_block_reasons(server):
    base, httpx, db_path = server
    cid = _seed(base, httpx, db_path)
    sync_api = _playwright_sync_api()
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 800})
            page.goto(base + "/app/ares.html")
            page.evaluate("document.getElementById('intro-screen') && document.getElementById('intro-screen').remove()")
            page.fill("#login-username", "berater")
            page.fill("#login-password", PW)
            page.evaluate("doLogin()")
            _wait(page, "typeof currentUser !== 'undefined' && currentUser && currentUser.role === 'advisor'")
            _wait(page, "window.AresHudCalm && typeof loadClientById === 'function'")
            page.wait_for_timeout(1000)
            page.evaluate(CLOSE)
            page.evaluate(f"loadClientById('{cid}')")
            page.wait_for_timeout(2500)
            page.evaluate(CLOSE)

            # Arbeitsmodus: der Berater sieht die Details (Gegenprobe, sonst prueft der Test nichts).
            work = {}
            for step in STEPS:
                _go(page, step)
                if step == "sd":
                    _open_findings(page)
                work[step] = _page_text(page)
            assert "Zu tun:" in work["sd"] and "Gesperrt für Finalisierung" in work["sd"], work["sd"][:800]
            assert "Administration" in work["po"], work["po"][:800]

            # Statuszeile der Publikation: im Arbeitsmodus mit Grund (Gegenprobe) ...
            _go(page, "al")
            blocked = page.evaluate(CHIP_BLOCKED)
            assert blocked["chip"].startswith("Entwurf") and FOUR_EYES.search(blocked["chip"]), blocked
            assert FOUR_EYES.search(blocked["title"]), blocked
            # ... beim Umschalten ins Gespraech ohne Grund (Neuzeichnen durch hud-calm.js) ...
            _set_talk(page, True)
            switched = page.evaluate(CHIP_NOW)
            assert switched == {"chip": "Entwurf", "title": "Noch nicht publizierbar"}, switched
            # ... und ebenso, wenn der Zustand waehrend des Gespraechs neu eintrifft.
            arrived = page.evaluate(CHIP_BLOCKED)
            assert arrived == {"chip": "Entwurf", "title": "Noch nicht publizierbar"}, arrived
            page.evaluate(CHIP_RESTORE)
            _set_talk(page, False)

            _set_talk(page, True)
            leaks, talk = [], {}
            _set_talk(page, True)
            leaks, talk = [], {}
            for step in STEPS:
                _go(page, step)
                if step == "sd":
                    _open_findings(page)  # auch aufgeklappt darf im Gespraech nichts Internes stehen
                text = _page_text(page)
                leaks += [f"{step}: {line.strip()[:160]}" for line in text.split("\n") if INTERNAL.search(line)]
                talk[step] = text
            assert not leaks, "Im Gespraech sichtbar:\n" + "\n".join(leaks)
            assert "Vor dem Vertragsabschluss ergänzen wir gemeinsam noch einige Angaben." in talk["sd"], talk["sd"][:800]
            assert "Gesperrt für Finalisierung" not in talk["sd"]
            assert "Alle Gründe anzeigen" not in talk["sd"], talk["sd"][:800]
            assert "Die Produktauswahl für Ihr Portfolio wird noch vorbereitet." in talk["po"], talk["po"][:800]

            # Codex H-287: Kundenwechsel bzw. Neuaufbau waehrend des Gespraechs. Die frisch
            # eingefuegten Befunde tragen das Attribut und bleiben unsichtbar.
            page.evaluate(f"loadClientById('{cid}')")
            page.wait_for_timeout(2500)
            page.evaluate(CLOSE)
            _go(page, "sd")
            _open_findings(page)
            text = _page_text(page)
            again = [line.strip()[:160] for line in text.split("\n") if INTERNAL.search(line)]
            assert not again, "Nach Kundenwechsel im Gespraech sichtbar:\n" + "\n".join(again)
            assert "Gesperrt für Finalisierung" not in text and "Alle Gründe anzeigen" not in text, text[:800]
            assert "Vor dem Vertragsabschluss ergänzen wir gemeinsam noch einige Angaben." in text, text[:800]

            # Meldung waehrend des Gespraechs: Klartext ja, Code nein.
            page.evaluate("showAppNotice({level: 'error', message: 'Speichern abgelehnt (Testwert) [READONLY_SCOPE]'})")
            page.wait_for_timeout(1500)
            notices = page.evaluate("Array.from(document.querySelectorAll('#app-notice-stack .app-notice'))"
                                    ".filter(function(n){return n.getClientRects().length;}).map(function(n){return n.innerText;})")
            assert any("Speichern abgelehnt (Testwert)" in n for n in notices), notices
            assert not any("READONLY_SCOPE" in n for n in notices), notices

            # Zurueck im Arbeitsmodus: Details wieder da, ruhige Saetze weg.
            _set_talk(page, False)
            _go(page, "sd")
            _open_findings(page)
            text = _page_text(page)
            assert "Zu tun:" in text and "Vor dem Vertragsabschluss ergänzen wir" not in text, text[:800]
        finally:
            browser.close()
