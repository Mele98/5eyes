"""H-282 P2-5: Knoepfe, die eine Rolle nicht nutzen darf, sind ausgeblendet.

Befund (Kaeuferpruefung, Belege audit-a-ui/shots/leser_*.png), am
aktuellen Stand nachgestellt: die Rolle "Lesend" (readonly; Server: jede nicht
lesende Route 403 READONLY_SCOPE, test_h180_role_rights_matrix) sah u.a.
"Ziel erfassen", Bearbeiten/Loeschen je Vermoegensposition (Loeschen fuehrte bis
zur Bestaetigung und scheiterte dann mit "[READONLY_SCOPE]"), "Profil
ueberschreiben", "Mandat-Einstellungen", "Live-Preise", "+ Bestand" und
"Empfehlung finalisieren".

Ursachen (role-ui.js): (1) die Sperrregel (0,2,1) verlor gegen spezifischere
Seitenregeln mit !important; (2) Knoepfe mit per JS gebundenem Handler (ohne
x-click) wurden nie erfasst; (3) einige Schreib-Einstiege fehlten in der Liste.

Geprueft im echten Browser mit der Rolle "Lesend" ueber alle sieben Schritte
(Menues "..." aufgeklappt): (a) keiner der bekannten Schreibknoepfe ist
sichtbar; (b) Orakel: jeder sichtbare Knopf wird geklickt, in geoeffneten
Dialogen eine Ebene weiter, Bestaetigungen mit OK -- dabei darf die App keinen
einzigen Schreibaufruf (nicht GET/HEAD, ausser /auth/) an ``API.fetch`` geben.
Gegenprobe Berater: dieselben Knoepfe sind fuer ihn sichtbar (die Selektoren
treffen echte Elemente). Der Server bleibt unveraendert massgeblich.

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
PW = "Testpasswort-P25-1"
PW_FIRST = "Testpasswort-P25-Erst-1"
CLOSE = ("document.querySelectorAll('.overlay.open').forEach(function(o){o.classList.remove('open');"
         "o.style.display='none';})")

# Schritt -> sichtbare Schreibknoepfe, die "Lesend" vor dem Fix angeboten bekam.
WRITE_CONTROLS = {
    "vg": [".wr[data-posid] .btn-ico.e", ".wr[data-posid] .btn-ico.d"],
    "cf": ["[x-click=\"om('m-nz')\"]", ".cf-row[data-cfid] .btn-ico.e", ".cf-row[data-cfid] .btn-ico.d",
           ".cf-row[data-cfid] .inc-switch"],
    "rp": ["[x-click*='openOverrideModal']"],
    "al": ["[x-click*='openMandateSettingsModal']"],
    "po": ["#btn-po-finalize", "#po-finalize-hint", "#btn-po-live-prices", "[x-click*='openPortfolioPositionHelper']"],
}
# Gegenprobe: diese Auswahl muss der Berater sehen.
ADVISOR_SEES = {
    "vg": [".wr[data-posid] .btn-ico.e", ".wr[data-posid] .btn-ico.d"],
    "cf": ["[x-click=\"om('m-nz')\"]", ".cf-row[data-cfid] .btn-ico.e"],
    "rp": ["[x-click*='openOverrideModal']"],
    "al": ["[x-click*='openMandateSettingsModal']"],
    # UX-06 (#1043): "Finalisieren" erscheint nur im Zustand Entwurf (portfolio-state.js);
    # im kombinierten Stand steht der Knopf ohne Entwurf fuer niemanden da. Darum hier
    # die eigene Probe FINALIZE_AS_IN_DRAFT, die in beiden Staenden gilt (Codex H-287).
    "po": ["#btn-po-live-prices"],
}
# portfolio-state.js zeigt den Knopf im Entwurf ueber style.display = ''. Genau das
# stellt die Probe in einem Schritt nach (kein Neuaufbau dazwischen): der Berater
# sieht ihn dann, "Lesend" wegen der Rollenregel (display:none !important) nicht.
FINALIZE_AS_IN_DRAFT = """(() => {
  const b = document.querySelector('main.content .page.active #btn-po-finalize');
  if (!b) return null;
  const before = b.style.display;
  b.style.display = '';
  const shown = b.getClientRects().length > 0 && getComputedStyle(b).visibility !== 'hidden';
  b.style.display = before;
  return shown;
})()"""
# Codex H-287 (#1043 x #1046 x #1047): neu eingefuegte und nachgeladene Knoepfe. Die
# Rollenregel ist eine CSS-Regel und muss darum auch Knoepfe treffen, die erst nach
# dem Rollenwechsel in die Seite kommen (Neuaufbau einer Liste, Aufgabenblock,
# spaeter geladenes Modul). Die Probe haengt solche Knoepfe an die aktive Seite,
# meldet die sichtbaren und raeumt wieder auf. Kein Klick, kein Schreibaufruf.
LATE_BUTTONS = """(() => {
  const host = document.querySelector('main.content .page.active');
  const box = document.createElement('div');
  box.id = 'p25-late-box';
  const add = (label, build) => { const b = build(); b.setAttribute('data-p25-late', label); box.appendChild(b); };
  const btn = (text) => { const b = document.createElement('button'); b.type = 'button'; b.className = 'btn btn-p'; b.textContent = text; return b; };
  add('x-click save', () => { const b = btn('Speichern'); b.setAttribute('x-click', 'saveLateProbe()'); return b; });
  add('x-click om', () => { const b = btn('Erfassen'); b.setAttribute('x-click', "om('m-nz')"); return b; });
  add('zeile bearbeiten', () => { const r = document.createElement('div'); r.className = 'wr'; r.setAttribute('data-posid', 'late');
    const b = btn('B'); b.className = 'btn-ico e'; r.appendChild(b); return r; });
  add('neutral', () => btn('Ansehen'));
  host.appendChild(box);
  const seen = Array.from(box.querySelectorAll('button')).filter((b) => b.getClientRects().length > 0
    && getComputedStyle(b).visibility !== 'hidden').map((b) => (b.closest('[data-p25-late]')).getAttribute('data-p25-late'));
  box.remove();
  return seen;
})()"""
LATE_WRITE = ["x-click save", "x-click om", "zeile bearbeiten"]
STEPS = ["sd", "vg", "cf", "rp", "al", "po", "rv"]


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
    assert "tests/test_livetest_p2_5_readonly_no_write_controls_ui.py" in job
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

    tmp = Path(tempfile.mkdtemp(prefix="p25_ui_"))
    port = _free_port()
    env = dict(os.environ)
    for key in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA"):
        (tmp / key).mkdir()
        env[key] = str(tmp / key)
    env.update({
        "DB_PATH": str(tmp / "ares_p25_ui.db"), "SECRET_KEY": "p25-ui-" + "x" * 40,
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
        yield base, httpx, tmp / "ares_p25_ui.db"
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
        "company_name": "TEST-P25 Firma (Testwert)", "home_jurisdiction": "CH"}, timeout=30)
    assert r.status_code == 201, r.text
    admin = {"Authorization": "Bearer " + r.json()["access_token"]}
    import sqlite3

    with sqlite3.connect(str(db_path)) as conn:  # TESTWERT wie H-210; Lizenzpflege nicht Gegenstand
        conn.execute("UPDATE tenants SET max_users = NULL")
    for username, role in (("berater", "advisor"), ("lesend", "readonly")):
        r = httpx.post(base + "/users", headers=admin, timeout=30, json={
            "username": username, "password": PW_FIRST, "full_name": f"{role} (Test)", "role": role})
        assert r.status_code in (200, 201), r.text
        r = httpx.post(base + "/auth/login", json={"username": username, "password": PW_FIRST}, timeout=30)
        assert r.status_code == 200, r.text
        r = httpx.post(base + "/auth/change-password", timeout=30,
                       headers={"Authorization": "Bearer " + r.json()["access_token"]},
                       json={"current_password": PW_FIRST, "new_password": PW})
        assert r.status_code == 200, r.text
    tok = httpx.post(base + "/auth/login", json={"username": "berater", "password": PW}, timeout=30).json()
    adv = {"Authorization": "Bearer " + tok["access_token"]}
    me = httpx.get(base + "/auth/me", headers=adv, timeout=30).json()
    c = httpx.post(base + "/clients", headers=adv, timeout=30, json={
        "client_number": "K-P25-1", "first_name": "Anna", "last_name": "Beispiel (Test)",
        "advisor_id": me["id"], "household_type": "Einzelperson", "date_of_birth": "1970-05-01"})
    assert c.status_code in (200, 201), c.text
    cid = c.json()["id"]
    m = httpx.post(base + f"/clients/{cid}/mandates", headers=adv, timeout=30,
                   json={"mandate_number": "M-P25-1", "mandate_type": "Anlageberatung"})
    assert m.status_code == 201, m.text
    r = httpx.post(base + f"/mandates/{m.json()['id']}/risk-assessments", headers=adv, timeout=30,
                   json=standard_risk_payload())
    assert r.status_code == 201, r.text
    r = httpx.post(base + f"/clients/{cid}/wealth-positions", headers=adv, timeout=30, json={
        "label": "Depot CHF (fiktiv)", "position_type": "Depot", "assignment": "Beratungsvermögen",
        "current_value_rappen": 50000000, "currency": "CHF", "depot_bank": "Testbank Fiktiv",
        "alloc_equities_bps": 6000, "alloc_bonds_bps": 3000, "alloc_liquidity_bps": 1000})
    assert r.status_code in (200, 201), r.text
    r = httpx.post(base + f"/clients/{cid}/cashflows", headers=adv, timeout=30, json={
        "cashflow_type": "Income", "label": "Erwerb (fiktiv)", "amount_rappen": 13000000, "currency": "CHF",
        "frequency": "jaehrlich", "nature": "wiederkehrend", "valid_from": "2026-12-01",
        "valid_until": "2045-05-31", "is_inflation_linked": False})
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


def _login_and_load(page, base, user, role, cid):
    page.goto(base + "/app/ares.html")
    page.evaluate("document.getElementById('intro-screen') && document.getElementById('intro-screen').remove()")
    page.fill("#login-username", user)
    page.fill("#login-password", PW)
    page.evaluate("doLogin()")
    _wait(page, f"typeof currentUser !== 'undefined' && currentUser && currentUser.role === '{role}'")
    _wait(page, "window.AresRoleUi && typeof loadClientById === 'function'")
    page.wait_for_timeout(1000)
    page.evaluate(CLOSE)
    page.evaluate(f"loadClientById('{cid}')")
    page.wait_for_timeout(2500)
    page.evaluate(CLOSE)


def _go(page, step: str) -> None:
    page.evaluate(f"go('{step}', document.querySelector('.tstep[data-page=\"{step}\"]'))")
    page.wait_for_timeout(1300)
    page.evaluate(CLOSE)
    page.evaluate("document.querySelectorAll('main.content .page.active details').forEach(function(d){d.open=true;})")


def _visible(page, selector: str) -> bool:
    return page.evaluate(
        "(sel) => Array.from(document.querySelectorAll('main.content .page.active ' + sel))"
        ".some((e) => e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden')", selector)


HOOK = """(() => {
  if (window.__p25Hook) return; window.__p25Hook = true; window.__p25Writes = [];
  const original = API.fetch;
  API.fetch = function (path, opt) {
    const m = String((opt && opt.method) || 'GET').toUpperCase();
    if (m !== 'GET' && m !== 'HEAD' && !/^\\/auth\\//.test(String(path))) window.__p25Writes.push(m + ' ' + String(path).split('?')[0]);
    return original.apply(this, arguments);
  };
})()"""
DRAIN = "(() => { const r = window.__p25Writes || []; window.__p25Writes = []; return r; })()"
MARK = """([root, pref]) => Array.from(document.querySelectorAll(root + ' button,' + root + ' [x-click]'))
  .filter((e) => e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden' && !e.disabled)
  .map((e, i) => { e.setAttribute('data-p25', pref + i);
    return [pref + i, (e.innerText || e.title || '').trim().replace(/\\s+/g, ' ').slice(0, 40), e.getAttribute('x-click') || ''];
  })"""
PASSIVE = ("go(", "switchRTab", "cm(")
CANCEL = ("✕", "Abbrechen", "Schliessen")


def _click(page, probe_id: str) -> bool:
    try:
        page.click(f"[data-p25='{probe_id}']", timeout=1500, force=True)
        return True
    except Exception:  # noqa: BLE001 -- Element durch Neuaufbau ersetzt
        return False


def test_readonly_is_offered_no_write_control(server):
    base, httpx, db_path = server
    cid = _seed(base, httpx, db_path)
    sync_api = _playwright_sync_api()
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            # Gegenprobe Berater: die Selektoren treffen echte, sichtbare Knoepfe.
            page = browser.new_page(viewport={"width": 1280, "height": 800})
            _login_and_load(page, base, "berater", "advisor", cid)
            missing = []
            for step, selectors in ADVISOR_SEES.items():
                _go(page, step)
                missing += [f"{step}: {s}" for s in selectors if not _visible(page, s)]
            assert not missing, "Berater sieht erwartete Knoepfe nicht:\n" + "\n".join(missing)
            _go(page, "po")
            assert page.evaluate(FINALIZE_AS_IN_DRAFT) is True, "Berater saehe Finalisieren im Entwurf nicht"
            assert page.evaluate(LATE_BUTTONS) == LATE_WRITE + ["neutral"], "Gegenprobe nachgeladene Knoepfe"
            page.close()

            page = browser.new_page(viewport={"width": 1280, "height": 800})
            page.on("dialog", lambda d: d.dismiss())
            _login_and_load(page, base, "lesend", "readonly", cid)
            page.evaluate(HOOK)
            # (a) bekannte Schreibknoepfe
            shown = []
            for step, selectors in WRITE_CONTROLS.items():
                _go(page, step)
                shown += [f"{step}: {s}" for s in selectors if _visible(page, s)]
            assert not shown, "Lesend sieht Schreibknoepfe:\n" + "\n".join(shown)
            for step in ("po", "vg", "sd"):
                _go(page, step)
                if step == "po":
                    assert page.evaluate(FINALIZE_AS_IN_DRAFT) is False, "Lesend saehe Finalisieren im Entwurf"
                # nachgeladene Schreibknoepfe bleiben verborgen, der neutrale Knopf sichtbar
                assert page.evaluate(LATE_BUTTONS) == ["neutral"], f"Lesend sieht nachgeladene Schreibknoepfe ({step})"
            # (b) Orakel: kein sichtbarer Knopf loest einen Schreibaufruf aus.
            writes = []
            clicked = 0
            for step in STEPS:
                _go(page, step)
                for probe_id, label, action in page.evaluate(MARK, ["main.content .page.active", step + "-"]):
                    if action.startswith(PASSIVE):
                        continue
                    page.evaluate(DRAIN)
                    if not _click(page, probe_id):
                        continue
                    clicked += 1
                    page.wait_for_timeout(700)
                    attempts = page.evaluate(DRAIN)
                    for overlay in page.evaluate(
                            "Array.from(document.querySelectorAll('.overlay.open')).map((o) => o.id)"):
                        for sub_id, sub_label, sub_action in page.evaluate(MARK, ["#" + overlay, overlay + "-"]):
                            if sub_label in CANCEL or sub_action.startswith(PASSIVE):
                                continue
                            if _click(page, sub_id):
                                page.wait_for_timeout(500)
                                if overlay != "m-ui-dialog" and page.evaluate(
                                        "!!document.querySelector('#m-ui-dialog.open #m-ui-dialog-ok')"):
                                    page.click("#m-ui-dialog-ok", timeout=1500)
                                    page.wait_for_timeout(500)
                                attempts += [f"{overlay} > {sub_label}: {w}" for w in page.evaluate(DRAIN)]
                    writes += [f"{step} '{label}' -> {w}" for w in attempts]
                    page.evaluate(CLOSE)
                    if not page.evaluate(f"!!document.querySelector('#page-{step}.active')"):
                        _go(page, step)
            assert clicked >= 15, clicked  # Gegenprobe: das Orakel hat wirklich geklickt
            assert not writes, "Lesend kann Schreibaufrufe ausloesen:\n" + "\n".join(writes)
        finally:
            browser.close()
