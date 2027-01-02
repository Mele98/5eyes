"""H-283 UX-01: In den Stammdaten ist "keine Antwort" keine Verneinung (echter Browser).

Isoliertes Backend (k2-Fixture: Wegwerf-DB/HOME/APPDATA, Wegwerf-KEK, freier
Port), echte ``/app/ares.html`` in Chromium, nur synthetische Kunden:

1. Ohne erfasste Kundenantwort zeigt Schritt 1 "Noch nicht erhoben" mit dem Weg
   zum Risikoprofil -- nie "Keine ESG-Praeferenz". Die Strategie-Voreinstellungen
   stehen getrennt und sind als solche beschriftet.
2. "Keine Angabe", "Nicht relevant" und "Relevant" werden getrennt angezeigt.
3. Ladezustand ("Wird geladen ...") und Fehler mit "Erneut laden".
4. Rennen: Kunde A (mit Antwort) laedt verspaetet, waehrend schon Kunde B (ohne
   Antwort) offen ist -- B zeigt nie die Antwort von A.
5. Die Anzeige schreibt nichts (keine Schreibanfrage waehrend Schritt 1).
6. Antwort in Schritt 4 ueber die Maske speichern -> Schritt 1 stimmt ueberein,
   auch nach Neuladen der Seite.

Pflichtlauf im CI-Job "Frontend Reporting Tests" (``ARES_REQUIRE_PLAYWRIGHT=1``),
sonst sichtbarer Skip. Screenshots optional nach ``ARES_UX_SCREENSHOT_DIR``.
"""
from __future__ import annotations

import os
from pathlib import Path

from tests.test_livetest_k2_kernkette_ui import (  # noqa: F401  (server = Fixture)
    CLOSE, _Api, _chf_depot, _client, _login, _open, _sync_api, server,
)

BACKEND_ROOT = Path(__file__).resolve().parents[1]
VALUE = "(document.getElementById('sd-esg-answer-value')||{textContent:null}).textContent"
STATE = "(document.getElementById('sd-esg-answer')||{dataset:{}}).dataset.state"


def _shot(page, name):
    target = os.environ.get("ARES_UX_SCREENSHOT_DIR")
    if target:
        Path(target).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(target) / name))


def _answer(api, mid, relevance):
    from core import sustainability_preference as sp

    body = {"questionnaire_version": sp.QUESTIONNAIRE_VERSION, "definition_hash": sp.definition_hash(),
            "response_status": "answered", "esg_relevance": relevance, "esg_characteristic": None,
            "exclusions": [], "information_acknowledged": False, "client_confirmed": True,
            "capture_channel": "in_person"}
    if relevance is None:
        body["response_status"] = "declined"
    if relevance == "yes":
        body.update(esg_characteristic="esg_factors", information_acknowledged=True)
    status, result = api("POST", f"/mandates/{mid}/sustainability-preferences", body)
    assert status == 201, result


def _open_client(page, cid, wait=2500):
    page.evaluate(CLOSE)
    page.evaluate(f"loadClientById('{cid}')")
    page.wait_for_timeout(wait)
    page.evaluate(CLOSE)
    page.evaluate("go('sd')")
    page.wait_for_function(f"() => {STATE} && {STATE} !== 'loading'", timeout=15000)


def test_ci_runs_this_ui_test_with_playwright_required():
    workflow = (BACKEND_ROOT.parent / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    job = workflow[workflow.index("\n  vitest:"):]
    assert "tests/test_livetest_h283_ux01_esg_answer_ui.py" in job
    assert 'ARES_REQUIRE_PLAYWRIGHT: "1"' in job


def test_ux01_no_answer_is_not_no(server):
    sync_api = _sync_api()
    api = _Api(server).login()
    cid_a, mid_a = _client(api, "Anna", [_chf_depot()])
    cid_b, mid_b = _client(api, "Bruno", [_chf_depot()])
    cid_c, mid_c = _client(api, "Clara", [_chf_depot()])
    cid_d, mid_d = _client(api, "Dario", [_chf_depot()])
    _answer(api, mid_a, "not_relevant")
    _answer(api, mid_c, None)
    _answer(api, mid_d, "yes")
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        errors: list[str] = []
        try:
            page = browser.new_page(viewport={"width": 1366, "height": 768})
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            _open(page, server, sync_api)
            _login(page)

            # 1. Ohne Antwort: "Noch nicht erhoben" + Weg zum Risikoprofil; Voreinstellungen getrennt.
            _open_client(page, cid_b)
            card = page.evaluate("""() => ({value: %s, state: %s,
              box: document.getElementById('sd-esg-answer').innerText,
              presetLabel: (document.getElementById('sd-pref-preset-label')||{}).textContent,
              presets: document.getElementById('sd-pref-summary').innerText,
              meta: document.querySelector('#sd-pref-summary').parentElement.previousElementSibling.innerText,
              copy: document.getElementById('sd-pref-summary').nextElementSibling.textContent})""" % (VALUE, STATE))
            _shot(page, "ux01_sd_ohne_antwort_1366.png")
            assert card["state"] == "unanswered" and card["value"] == "Noch nicht erhoben", card
            assert "Zum Risikoprofil" in card["box"], card
            assert "Keine ESG-Präferenz" not in card["box"] + card["presets"], card
            assert card["presetLabel"].startswith("Strategie-Voreinstellungen"), card
            assert "Schritt 4" in card["copy"] and "Schritt 4" in card["meta"], card
            page.get_by_role("button", name="Zum Risikoprofil").click()
            page.wait_for_timeout(800)
            assert page.evaluate("document.querySelector('.tstep.active').dataset.page") == "rp"

            # 2. Die drei Antworten getrennt.
            seen = {}
            for cid in (cid_a, cid_c, cid_d):
                _open_client(page, cid)
                seen[cid] = (page.evaluate(STATE), page.evaluate(VALUE))
            assert seen[cid_a] == ("no_preference", "Nicht relevant"), seen
            assert seen[cid_c] == ("declined", "Keine Angabe"), seen
            assert seen[cid_d] == ("preference_stated", "Relevant"), seen

            # 3. Fehler mit "Erneut laden", danach geladen; Ladezustand sichtbar.
            fail = {"on": True}

            def _route(route):
                if fail["on"] and route.request.method == "GET":
                    route.fulfill(status=503, body="{}", content_type="application/json")
                else:
                    route.continue_()

            page.route("**/mandates/*/sustainability-preferences", _route)
            _open_client(page, cid_a)
            assert (page.evaluate(STATE), page.evaluate(VALUE)) == ("error", "Nicht verfügbar")
            _shot(page, "ux01_sd_fehler_1366.png")
            fail["on"] = False
            page.evaluate("""() => { var g = API.get; window.__esgGet = g;
              API.get = function (p) { var r = g.apply(this, arguments);
                return /sustainability-preferences$/.test(p) ? new Promise(function (ok, ko) {
                  setTimeout(function () { r.then(ok, ko); }, 1200); }) : r; }; }""")
            page.get_by_role("button", name="Erneut laden").click()
            page.wait_for_timeout(200)
            assert (page.evaluate(STATE), page.evaluate(VALUE)) == ("loading", "Wird geladen …")
            page.wait_for_function(f"() => {STATE} === 'no_preference'", timeout=10000)
            page.evaluate("API.get = window.__esgGet")
            page.unroute("**/mandates/*/sustainability-preferences")

            # 4. Rennen: A verspaetet, B schon offen -> B zeigt nie A.
            page.evaluate("""(midA) => { var g = API.get; window.__esgGet = g;
              API.get = function (p) { var r = g.apply(this, arguments);
                return p.indexOf(midA) >= 0 && /sustainability-preferences$/.test(p) ? new Promise(function (ok, ko) {
                  setTimeout(function () { r.then(ok, ko); }, 3000); }) : r; }; }""", mid_a)
            page.evaluate(CLOSE)
            page.evaluate(f"loadClientById('{cid_a}')")
            page.wait_for_timeout(1200)
            page.evaluate(f"loadClientById('{cid_b}')")
            page.wait_for_function(f"() => getActiveMandateId() === '{mid_b}'", timeout=15000)
            page.evaluate("""() => { window.__esgSeen = [];
              var box = document.getElementById('sd-esg-answer');
              new MutationObserver(function () { window.__esgSeen.push(box.innerText); })
                .observe(box, {subtree: true, childList: true, characterData: true});
              window.__esgSeen.push(box.innerText); }""")
            page.evaluate("go('sd')")
            page.wait_for_timeout(5000)  # A antwortet nach 3 s
            race = page.evaluate("({seen: window.__esgSeen, value: %s, state: %s, mid: getActiveMandateId()})"
                                 % (VALUE, STATE))
            page.evaluate("API.get = window.__esgGet")
            assert race["mid"] == mid_b, race
            assert race["state"] == "unanswered" and race["value"] == "Noch nicht erhoben", race
            assert not any("Nicht relevant" in s for s in race["seen"]), race

            # 5. Die Anzeige schreibt nichts. (Das Laden eines Kunden selbst sendet
            # vorbestehend triggers/system-refresh; gemessen wird nur die Anzeige.)
            writes: list[str] = []
            page.on("request", lambda req: writes.append(req.method + " " + req.url)
                    if req.method not in ("GET", "HEAD", "OPTIONS") else None)
            _open_client(page, cid_b)
            page.wait_for_timeout(1500)
            writes.clear()
            reads = page.evaluate("""async () => { var n = 0, g = API.get; API.get = function (p) {
                if (/sustainability-preferences$/.test(p)) n++; return g.apply(this, arguments); };
              await AresEsgAnswerSummary.reload(); await AresEsgAnswerSummary.reload();
              await new Promise(function (ok) { setTimeout(ok, 1000); }); API.get = g; return n; }""")
            assert writes == [] and reads == 2, (writes, reads)
            # Schrittwechsel: vorbestehend triggers/system-refresh, nie ein Schreiben der Antwort.
            page.evaluate("async () => { await go('vg'); await go('sd'); }")
            page.wait_for_timeout(1500)
            assert not [w for w in writes if "sustainability" in w or not w.endswith("/triggers/system-refresh")], writes
            assert page.evaluate(STATE) == "unanswered"

            # 6. Antwort in Schritt 4 speichern -> Schritt 1 stimmt, auch nach Neuladen.
            page.evaluate("go('rp')")
            page.wait_for_selector("#sust-q1-not_relevant", timeout=15000)
            page.wait_for_timeout(2500)  # Risikoprofil-Ladepfad rendert die Karte ggf. ein zweites Mal
            page.check("#sust-q1-not_relevant")
            page.select_option("#sust-channel", "in_person")
            page.check("#sust-confirm")
            page.click("#btn-sust-save")
            page.wait_for_function("() => document.getElementById('sust-state') && "
                                   "document.getElementById('sust-state').dataset.state === 'no_preference'",
                                   timeout=15000)
            page.evaluate("go('sd')")
            page.wait_for_function(f"() => {STATE} === 'no_preference'", timeout=15000)
            assert page.evaluate(VALUE) == "Nicht relevant"
            _open(page, server, sync_api)  # Neuladen der Seite
            page.wait_for_timeout(2500)
            if page.locator("#login-username").is_visible():
                _login(page)
            page.wait_for_selector("#sbl .client-n", timeout=20000)
            _open_client(page, cid_b)
            assert (page.evaluate(STATE), page.evaluate(VALUE)) == ("no_preference", "Nicht relevant")
            page.evaluate("go('rp')")
            page.wait_for_function("() => document.getElementById('sust-state') && "
                                   "document.getElementById('sust-state').dataset.state === 'no_preference'",
                                   timeout=15000)
            assert errors == [], errors
        finally:
            browser.close()
