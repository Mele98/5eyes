"""H-283 UX-02: Ein Risikoprofil ist noch keine Anlagestrategie (echter Browser).

Isoliertes Backend (k2-Fixture: Wegwerf-DB/HOME/APPDATA, Wegwerf-KEK, freier
Port), echte ``/app/ares.html`` in Chromium, nur synthetische Kunden:

1. Ohne berechnete Strategie nennt das Review keine Anlagestrategie: "Anlage-
   strategie noch nicht berechnet" mit Weg zu Schritt 5, getrennt
   "Risikoprofil: <Profil>"; auch in der Gespraechsansicht.
2. Planungshorizont (bis Endalter) und Anlagehorizont aus dem Fragebogen
   stehen getrennt und benannt.
3. Nach der Berechnung: Strategie aus dem Ergebnis mit Version, Status Entwurf.
4. Freigegeben: Publikationsstatus PUBLISHED fuer genau diese Soll-Allokation
   (Serverantwort per Playwright-Route bestimmt, die Freigabe selbst ist nicht
   Gegenstand) -> "Freigegeben".
5. Mandatswechsel zu einem Kunden ohne Strategie: keine alte Strategie.
6. Relevante Aenderung (neues Risikoprofil nach der Berechnung): "Veraltet --
   neu berechnen".

Pflichtlauf im CI-Job "Frontend Reporting Tests" (``ARES_REQUIRE_PLAYWRIGHT=1``),
sonst sichtbarer Skip. Screenshots optional nach ``ARES_UX_SCREENSHOT_DIR``.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from tests.test_livetest_k2_kernkette_ui import (  # noqa: F401  (server = Fixture)
    CLOSE, _Api, _chf_depot, _client, _login, _open, _sync_api, server,
)

BACKEND_ROOT = Path(__file__).resolve().parents[1]
READ = """() => { var t = function (id) { var e = document.getElementById(id); return e ? e.innerText.trim() : null; };
  var n = document.getElementById('sr-strategy-name');
  return {name: t('sr-strategy-name'), state: n ? n.dataset.strategyState : null, status: t('sr-strategy-status'),
    risk: t('sr-strategy-risk'), riskTile: t('sr-risk-profile'), horizon: t('sr-horizon'),
    plan: t('sr-planning-horizon'), hero: (document.getElementById('rv-hero') || {innerText: ''}).innerText}; }"""


def _shot(page, name, selector=None):
    target = os.environ.get("ARES_UX_SCREENSHOT_DIR")
    if not target:
        return
    Path(target).mkdir(parents=True, exist_ok=True)
    if selector:
        page.locator(selector).first.scroll_into_view_if_needed()
    page.screenshot(path=str(Path(target) / name))


def _review(page, cid=None):
    page.evaluate(CLOSE)
    if cid:
        page.evaluate(f"loadClientById('{cid}')")
        page.wait_for_timeout(3000)
        page.evaluate(CLOSE)
    page.evaluate("go('rv')")
    page.wait_for_timeout(2500)
    page.evaluate(CLOSE)
    return page.evaluate(READ)


def test_ci_runs_this_ui_test_with_playwright_required():
    workflow = (BACKEND_ROOT.parent / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    job = workflow[workflow.index("\n  vitest:"):]
    assert "tests/test_livetest_h283_ux02_strategy_statement_ui.py" in job
    assert 'ARES_REQUIRE_PLAYWRIGHT: "1"' in job


def test_ux02_risk_profile_is_not_strategy(server):
    from tests.risk_fixture_helpers import standard_risk_payload

    sync_api = _sync_api()
    api = _Api(server).login()
    # [INT] #1135 (H-299): Planungshorizont nur aus der BFS-Sterbetafel; ohne
    # Anrede/Geschlecht greift keine Tafel (LIFE_EXPECTANCY_SEX_UNKNOWN, Anzeige "—").
    cid_a, _mid_a = _client(api, "Anna", [_chf_depot()], salutation="Frau")
    cid_b, mid_b = _client(api, "Bruno", [_chf_depot()])
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        errors: list[str] = []
        try:
            page = browser.new_page(viewport={"width": 1366, "height": 768})
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            _open(page, server, sync_api)
            _login(page)

            # 1./2. Ohne Strategie: keine Anlageaussage, Profil und Horizonte getrennt.
            none = _review(page, cid_a)
            _shot(page, "ux02_review_ohne_strategie_1366.png", "#sr-strategy-name")
            profile = none["riskTile"]
            assert profile and profile != "Risikoprofil noch nicht erfasst", none
            assert none["name"] == "Anlagestrategie noch nicht berechnet" and none["state"] == "none", none
            assert profile not in none["name"], none
            assert none["status"] == "Zur Asset Allokation (Schritt 5)", none
            assert none["risk"] == "Risikoprofil: " + profile, none
            assert none["horizon"].endswith("Jahre") and "bis" in none["plan"] and "Lebenserwartung BFS-Sterbetafel" in none["plan"], none
            assert none["horizon"] not in none["plan"], none
            labels = page.evaluate("() => [document.getElementById('sr-horizon').previousElementSibling.textContent,"
                                   " document.getElementById('sr-planning-horizon').previousElementSibling.textContent]")
            assert labels == ["Anlagehorizont (Risikoprofil)", "Planungshorizont (bis Endalter)"], labels
            # Gespraechsansicht: dieselbe Aussage.
            page.evaluate("AresHudCalm.setTalk(true)")
            page.wait_for_timeout(500)
            talk = page.evaluate(READ)
            assert page.evaluate("document.body.classList.contains('hc-talk')")
            assert talk["name"] == "Anlagestrategie noch nicht berechnet" and profile not in talk["name"], talk
            _shot(page, "ux02_review_ohne_strategie_gespraech_1366.png", "#sr-strategy-name")
            page.evaluate("AresHudCalm.setTalk(false)")
            # Weg zu Schritt 5.
            page.get_by_role("button", name="Zur Asset Allokation (Schritt 5)").click()
            page.wait_for_timeout(800)
            assert page.evaluate("document.querySelector('.tstep.active').dataset.page") == "al"

            # 3. Berechnung -> Strategie aus dem Ergebnis, Version, Entwurf.
            page.evaluate(CLOSE)
            page.evaluate(f"loadClientById('{cid_b}')")
            page.wait_for_timeout(3000)
            page.evaluate(CLOSE)
            page.evaluate("go('al')")
            page.wait_for_timeout(2500)
            page.evaluate(CLOSE)
            page.evaluate("()=>{calculateInvestmentStrategy();}")
            page.wait_for_function("() => !!(strategyState&&strategyState.allocation&&strategyState.allocation."
                                   "target_allocation&&strategyState.allocation.target_allocation.id&&"
                                   "!strategyState.loading)", timeout=240000)
            page.wait_for_timeout(1500)
            result = page.evaluate("() => ({hm: strategyState.allocation.house_matrix_profile,"
                                   " v: strategyState.allocation.target_allocation.version,"
                                   " ta: strategyState.allocation.target_allocation.id})")
            draft = _review(page)
            _shot(page, "ux02_review_entwurf_1366.png", "#sr-strategy-name")
            assert draft["name"] == f"{result['hm']} · Version {result['v']}", (draft, result)
            assert draft["state"] == "draft" and draft["status"] == "Entwurf", draft

            # 4. Freigegeben (PUBLISHED fuer genau diese Soll-Allokation).
            def _published(route):
                response = route.fetch()
                body = response.json()
                if body.get("target_allocation_id") == result["ta"]:
                    body["publication_status"] = "PUBLISHED"
                route.fulfill(response=response, body=json.dumps(body))

            page.route("**/mandates/*/allocation-publication", _published)
            page.evaluate("async () => { await refreshAllocationPublication(true); }")
            page.wait_for_timeout(800)
            released = page.evaluate(READ)
            assert released["state"] == "released" and released["status"] == "Freigegeben", released
            page.unroute("**/mandates/*/allocation-publication")

            # 5. Mandatswechsel zu A: keine alte Strategie.
            back = _review(page, cid_a)
            assert back["name"] == "Anlagestrategie noch nicht berechnet" and result["hm"] not in back["name"], back
            assert back["state"] == "none", back

            # 6. Relevante Aenderung nach der Berechnung: neues Risikoprofil -> "Neu berechnen".
            status, body = api("POST", f"/mandates/{mid_b}/risk-assessments", standard_risk_payload())
            assert status == 201, body
            stale = _review(page, cid_b)
            _shot(page, "ux02_review_veraltet_1366.png", "#sr-strategy-name")
            assert stale["state"] == "stale", stale
            assert "Veraltet – neu berechnen" in stale["status"] and "Neu berechnen" in stale["status"], stale
            assert errors == [], errors
        finally:
            browser.close()
