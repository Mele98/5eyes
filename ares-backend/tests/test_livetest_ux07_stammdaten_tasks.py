"""UX-07 (Oberflaechencheck 13.12.2026): Stammdaten auf die Arbeit des Beraters zuschneiden.

Echter Browser gegen ein isoliertes Backend (Wegwerf-DB/HOME/APPDATA, freier
Port), synthetische Kundin ohne Kanton und Zivilstand, frische Firma ohne
rechtliche Angaben (lange Liste fehlender Firmenangaben) und mit pausierter
Datenuebermittlung (langer Hinweis):

* oben "Ihre nächsten Aufgaben" mit direktem Sprung in die zwei fehlenden
  Felder; die Beratung behebt eigene Luecken direkt;
* getrennt "Administration: Firmenangaben fehlen. Abschluss gesperrt." --
  fuer die Beratung ohne Adminaktion, fuer den Firmen-Admin mit Weg;
* die fehlenden Firmenangaben stehen genau einmal (Gruende aufklappbar),
  Sperrstatus sichtbar;
* nur die Fusszeile beschreibt den naechsten regulaeren Schritt;
* Hinweis Datenuebermittlung: "Details" rechts fest reserviert, nicht
  abgeschnitten;
* Gegenprobe mit vollstaendigen Firmenangaben: kein Admin-Hinweis; die
  tatsaechliche Sperre (Server) ist in beiden Faellen identisch mit der Anzeige.

Pflichtlauf im CI-Job "Frontend Reporting Tests" (Playwright Pflicht).
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.test_livetest_k2_kernkette_ui import CLOSE, PWD, _Api, _load, _open, _sync_api
from tests.test_livetest_kern_integration_r2 import _backend
from tests.test_livetest_kn3_u_ui import _new_client

BACKEND_ROOT = Path(__file__).resolve().parents[1]
ADVISOR, ADVISOR_PW = "ux07.berater", "UX07-Probe-Passwort-2026!b"
FIRM_LIST_LABEL = "Adresse: PLZ"  # ein Eintrag der langen Liste fehlender Firmenangaben

STATE = """() => {
  function rect(e){if(!e)return null;var r=e.getBoundingClientRect();return {l:r.left,r:r.right,t:r.top,b:r.bottom,w:r.width,h:r.height};}
  var card=document.getElementById('sd-next-tasks');
  var pad=document.querySelector('#page-sd .pad');
  var host=document.getElementById('sd-client-compliance');
  var blocker=document.getElementById('sd-admin-blocker');
  var det=document.getElementById('sd-findings-details');
  var banner=document.getElementById('pg-egress-banner');
  var toggle=document.getElementById('hc-egress-toggle');
  var tr=rect(toggle), br=rect(banner), hit=null;
  if(tr&&tr.w>0){var e=document.elementFromPoint(tr.l+tr.w/2,tr.t+tr.h/2);hit=!!(e&&(e===toggle||toggle.contains(e)));}
  var pref=document.querySelector('#page-sd .sd-pref-next button');
  var visibleNext=Array.prototype.filter.call(document.querySelectorAll('#page-sd button'),function(b){
    return b.getClientRects().length>0&&/(Weiter|→|Zur Asset Allokation|nächste)/.test(b.textContent);}).map(function(b){return b.textContent.trim();});
  return {cardFirst:!!(card&&pad&&pad.firstElementChild===card), cardVisible:!!(card&&card.getClientRects().length),
    tasks:card?Array.prototype.map.call(card.querySelectorAll('[data-sd-task]'),function(b){return [b.getAttribute('data-sd-task'),b.tagName,b.textContent.trim()];}):[],
    blocker:blocker?blocker.innerText:'', blockerButtons:blocker?blocker.querySelectorAll('button').length:-1,
    locked:host?/Gesperrt für Finalisierung/.test(host.innerText):false, lockedVisible:host?(function(){var d=host.querySelector(':scope > div');return !!(d&&d.getClientRects().length);})():false,
    detailsOpen:det?det.open:null, labelCount:host?(host.textContent.split('""" + FIRM_LIST_LABEL + """').length-1):-1,
    releaseReady:host?host.getAttribute('data-release-ready'):null,
    pref:pref?pref.textContent.trim():'', visibleNext:visibleNext,
    banner:br, toggle:tr, toggleHit:hit, toggleText:toggle?toggle.textContent:'',
    bannerOpen:banner?banner.classList.contains('hc-open'):null};
}"""


@pytest.fixture(scope="module")
def server():
    _sync_api()
    with _backend(frozen=False) as srv:
        yield srv


def test_ci_runs_this_ui_test_with_playwright_required():
    workflow = (BACKEND_ROOT.parent / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    job = workflow[workflow.index("\n  vitest:"):]
    assert "tests/test_livetest_ux07_stammdaten_tasks.py" in job
    assert 'ARES_REQUIRE_PLAYWRIGHT: "1"' in job


def _shot(page, name):
    target = os.environ.get("ARES_UX07_SCREENSHOT_DIR")
    if target:
        Path(target).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(target) / name))


def _login_as(page, user, pw):
    page.fill("#login-username", user)
    page.fill("#login-password", pw)
    page.evaluate("document.getElementById('btn-login-submit').click()")
    page.wait_for_timeout(3500)
    page.evaluate(CLOSE)


def _advisor(api) -> _Api:
    st, body = api("POST", "/users", {"username": ADVISOR, "password": ADVISOR_PW + "-erst", "full_name": "Berater UX07 (Test)",
                                      "role": "advisor"})
    assert st in (200, 201), body
    adv = _Api(api.base)
    st, body = adv("POST", "/auth/login", {"username": ADVISOR, "password": ADVISOR_PW + "-erst"})
    assert st == 200, body
    adv.token = body["access_token"]
    st, body = adv("POST", "/auth/change-password", {"current_password": ADVISOR_PW + "-erst", "new_password": ADVISOR_PW})
    assert st in (200, 204), body
    st, body = adv("POST", "/auth/login", {"username": ADVISOR, "password": ADVISOR_PW})
    assert st == 200, body
    adv.token = body["access_token"]
    return adv


def _sd(page, cid):
    _load(page, cid, "sd")
    page.wait_for_timeout(2500)
    page.evaluate(CLOSE)
    return page.evaluate(STATE)


def test_ux07_tasks_first_admin_separate_reasons_once(server):
    sync_api = _sync_api()
    admin = _Api(server["base"]).login()
    import sqlite3

    with sqlite3.connect(str(server["db"])) as conn:  # TESTWERT wie H-210/H-214: Lizenz ohne Benutzergrenze
        conn.execute("UPDATE tenants SET max_users = NULL")
    adv = _advisor(admin)
    cid, mid, _ = _new_client(adv, "Erna", "Aufgabenprobe-Fiktiv", "1970-04-01", [])
    st, status_before = adv("GET", f"/mandates/{mid}/client-onboarding/status")
    assert st == 200, status_before

    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        errors: list[str] = []
        try:
            page = browser.new_page(viewport={"width": 1366, "height": 768})
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            _open(page, server["base"], sync_api)
            _login_as(page, ADVISOR, ADVISOR_PW)
            adv_view = _sd(page, cid)
            _shot(page, "ux07_1_berater.png")
            page.click("#sd-next-tasks [data-sd-task='Kanton']")
            page.wait_for_timeout(600)
            focus = page.evaluate("({modal:document.getElementById('m-es').classList.contains('open'),"
                                  "active:(document.activeElement||{}).id||''})")
            page.evaluate("cm('m-es')")
            page.click("#hc-egress-toggle")
            page.wait_for_timeout(300)
            opened = page.evaluate(STATE)
            _shot(page, "ux07_2_hinweis_offen.png")
            page.close()

            page = browser.new_page(viewport={"width": 1366, "height": 768})
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            _open(page, server["base"], sync_api)
            _login_as(page, "k2.admin", PWD)
            admin_view = _sd(page, cid)
            _shot(page, "ux07_3_admin.png")
            st, body = admin("PUT", "/compliance/legal-profile", {
                "legal_name": "TEST-UX07 Firma (Testwert)", "address_street": "Teststrasse 1",
                "address_postal_code": "0000", "address_city": "Testort", "address_country": "CH",
                "business_activity": "Anlageberatung (Testwert)", "supervision_type": "anlageberater_ohne_prudenzielle_aufsicht",
                "license_reference": "Testregister", "ombudsman_name": "Ombudsstelle (Testwert)",
                "ombudsman_address": "Testadresse", "contact_email": "test@example.invalid"})
            assert st == 200, body
            complete_view = _sd(page, cid)
            _shot(page, "ux07_4_firmenangaben_vollstaendig.png")
        finally:
            browser.close()
    st, status_after = adv("GET", f"/mandates/{mid}/client-onboarding/status")
    assert st == 200, status_after

    # Beratung: eigene Aufgaben zuerst, direkte Spruenge in die zwei Felder
    assert adv_view["cardFirst"] and adv_view["cardVisible"], adv_view
    tasks = {t[0]: t for t in adv_view["tasks"]}
    assert tasks["Kanton"][1] == "BUTTON" and tasks["Zivilstand"][1] == "BUTTON", adv_view
    assert focus == {"modal": True, "active": "es-canton"}, focus
    # Administration getrennt, ohne Adminaktion fuer die Beratung
    assert "Administration: Firmenangaben fehlen. Abschluss gesperrt." in adv_view["blocker"], adv_view
    assert adv_view["blockerButtons"] == 0, adv_view
    # Gruende genau einmal, Sperrstatus sichtbar, Sperre wie Server
    assert adv_view["locked"] and adv_view["lockedVisible"], adv_view
    assert adv_view["detailsOpen"] is False and adv_view["labelCount"] == 1, adv_view
    assert adv_view["releaseReady"] == ("1" if status_before["release_ready"] else "0"), (adv_view, status_before)
    # nur die Fusszeile fuehrt weiter
    assert adv_view["pref"] != "Zur Asset Allokation", adv_view
    assert adv_view["visibleNext"] == ["Vermögen →"], adv_view
    # Datenhinweis: Details rechts reserviert, sichtbar und anklickbar
    assert adv_view["banner"] and adv_view["toggle"] and adv_view["toggleHit"] is True, adv_view
    assert adv_view["toggle"]["r"] <= adv_view["banner"]["r"] and adv_view["toggle"]["r"] <= 1366, adv_view
    assert adv_view["toggleText"] == "Details" and opened["bannerOpen"] is True, (adv_view, opened)
    # Firmen-Admin: Weg in die rechtlichen Angaben
    assert admin_view["blockerButtons"] == 1 and "Firmenangaben fehlen" in admin_view["blocker"], admin_view
    # Gegenprobe: Firmenangaben vollstaendig -> kein Admin-Hinweis, Sperre wie Server
    tenant_after = [f["reason_code"] for f in status_after["findings"] if f["scope"] == "tenant"]
    assert "Firmenangaben fehlen" not in complete_view["blocker"] and complete_view["labelCount"] == 0, complete_view
    assert bool(complete_view["blocker"]) == bool(tenant_after), (complete_view, tenant_after)  # Anzeige = Server
    assert complete_view["releaseReady"] == ("1" if status_after["release_ready"] else "0"), (complete_view, status_after)
    assert {"Kanton", "Zivilstand"} <= {t[0] for t in complete_view["tasks"]}, complete_view
    assert errors == [], errors
