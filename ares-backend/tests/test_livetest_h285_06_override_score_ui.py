"""H285-06: Auswertung des Risikoprofils nach einer Übersteuerung (echter Browser).

Isoliertes Backend (k2-Fixture: Wegwerf-DB/HOME/APPDATA, Wegwerf-KEK, freier
Port), echte ``/app/ares.html`` in Chromium, synthetische Kundin mit den
Antworten des Befunds: berechnet 4/10 «Defensiv» (Risikofähigkeit 4/10,
Risikobereitschaft 10/10), über den echten Dialog übersteuert auf 10/10 «Aktien».

1. Vor der Übersteuerung: «Finaler Rahmen Defensiv (4/10)», «Berechneter Score:
   4/10 (Defensiv)» -- unverändert.
2. Nach der Übersteuerung: gespeichert bleibt ``final_score_x10 = 40``; die
   Maske zeigt «Berechneter Score: 4/10 (Defensiv)» und getrennt «Übersteuert
   auf: 10/10 (Aktien)»; der übersteuerte Wert steht nirgends als berechnet/MIN.
3. Dasselbe nach Seitenwechsel und nach neuem Laden (die Live-Vorschau des
   Fragebogens darf die gespeicherte Übersteuerung nicht verdecken).
4. Der Dialog nennt unter «Aktueller Score (berechnet)» den berechneten Wert.
5. Ungespeicherte Änderung einer Antwort: Vorschau als solche beschriftet, die
   gespeicherte Übersteuerung bleibt sichtbar.

Pflichtlauf im CI-Job "Frontend Reporting Tests" (``ARES_REQUIRE_PLAYWRIGHT=1``),
sonst sichtbarer Skip. Screenshots optional nach ``ARES_UX_SCREENSHOT_DIR``.
"""
from __future__ import annotations

import os
from pathlib import Path

from tests.test_livetest_k2_kernkette_ui import (  # noqa: F401  (server = Fixture)
    CLOSE, _Api, _chf_depot, _client, _load, _login, _open, _sync_api, server,
)

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REASON = ("Der Kunde wünscht ausdrücklich eine höhere Aktienquote, weil er über weiteres, "
          "hier nicht erfasstes Vermögen verfügt und Verluste tragen kann.")
READ = """() => { var t = function (sel) { var e = document.querySelector(sel); return e ? e.innerText.replace(/\\s+/g, ' ').trim() : null; };
  var d = document.querySelectorAll('#page-rp .rdim'); var f = d[2];
  var badge = document.getElementById('overr-badge');
  return {label: f ? f.querySelector('.rdl').textContent : null, value: f ? f.querySelector('.rval').textContent : null,
    note: f ? f.querySelector('.rsub').textContent : null, state: f ? f.getAttribute('data-risk-state') : null,
    dots: f ? f.querySelectorAll('.rsc .rs.on').length : null,
    name: t('#res-pname'), breakdown: t('#risk-score-breakdown'), rule: t('#risk-score-rule'),
    score: t('#page-rp .resbox span'), badge: badge && badge.style.display !== 'none' ? badge.innerText.replace(/\\s+/g, ' ').trim() : null,
    all: t('#page-rp .resbox') + ' ' + [].map.call(d, function (x) { return x.innerText.replace(/\\s+/g, ' '); }).join(' ')}; }"""


def _shot(page, name):
    target = os.environ.get("ARES_UX_SCREENSHOT_DIR")
    if not target:
        return
    Path(target).mkdir(parents=True, exist_ok=True)
    page.locator("#page-rp .resbox").first.scroll_into_view_if_needed()
    page.screenshot(path=str(Path(target) / name))


def _read(page, wait=1800):
    page.wait_for_timeout(wait)  # Vorschau (120 ms) und Nachladen vom Server sind beide durch
    return page.evaluate(READ)


def _assert_overridden(shown):
    # Zuerst der Befund selbst (gegen den alten Stand rot: «Berechneter Score: 10/10 (Aktien)»).
    assert shown["score"] == "Berechneter Score: 4/10 (Defensiv) · Übersteuert auf: 10/10 (Aktien)", shown
    assert shown["label"] == "Finaler Rahmen (übersteuert)", shown
    assert shown["value"] == "Aktien (10/10)" and shown["dots"] == 5, shown
    assert shown["note"] == ("Manuell übersteuert. Berechnet (MIN aus Fähigkeit und Bereitschaft): "
                             "Defensiv (4/10)."), shown
    assert shown["name"] == "Aktien" and shown["state"] == "overridden", shown
    assert "Risikofähigkeit: 4/10" in shown["breakdown"] and "Risikobereitschaft: 10/10" in shown["breakdown"], shown
    assert "Berechneter Score: 4/10" in shown["breakdown"] and "Übersteuert auf: 10/10" in shown["breakdown"], shown
    assert shown["badge"] and "Override aktiv" in shown["badge"] and "10/10" in shown["badge"], shown
    # Befund: der übersteuerte Wert als «berechnet» bzw. als «MIN … bestimmt die Leitplanke».
    assert "Berechneter Score: 10/10" not in shown["all"], shown
    assert "Finaler Score: 10/10" not in shown["all"], shown
    assert "MIN aus Fähigkeit und Bereitschaft bestimmt die Leitplanke" not in shown["all"], shown


def test_ci_runs_this_ui_test_with_playwright_required():
    workflow = (BACKEND_ROOT.parent / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    job = workflow[workflow.index("\n  vitest:"):]
    assert "tests/test_livetest_h285_06_override_score_ui.py" in job
    assert 'ARES_REQUIRE_PLAYWRIGHT: "1"' in job


def test_h285_06_calculated_and_overridden_score_are_shown_separately(server):
    from tests.risk_fixture_helpers import standard_risk_payload

    sync_api = _sync_api()
    api = _Api(server).login()
    cid, mid = _client(api, "Rita", [_chf_depot(30000000)])
    # Antworten des Befunds: Fähigkeit 5 Punkte (Sicherheitsorientiert) x «3 bis 5 Jahre» = 4/10,
    # Bereitschaft 12/12 = 10/10 -> berechnet MIN = 4/10 «Defensiv».
    status, ra = api("POST", f"/mandates/{mid}/risk-assessments", standard_risk_payload(
        income=2, oblig=4, wealth=0, savings=1, horizon=2, goal=3, pref=3, behav=3))
    assert status == 201, ra
    assert (ra["risk_capacity_score_x10"], ra["risk_willingness_score_x10"]) == (40, 100), ra
    assert (ra["final_score_x10"], ra["final_profile"]) == (40, "Defensiv"), ra

    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        errors: list[str] = []
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            _open(page, server, sync_api)
            _login(page)

            # 1. Vor der Übersteuerung: unverändert.
            _load(page, cid, "rp")
            before = _read(page)
            _shot(page, "h285_06_vor_uebersteuerung.png")
            assert before["label"] == "Finaler Rahmen", before
            assert before["value"] == "Defensiv (4/10)" and before["dots"] == 2, before
            assert before["note"] == "MIN aus Fähigkeit und Bereitschaft bestimmt die Leitplanke.", before
            assert before["score"] == "Berechneter Score: 4/10 (Defensiv)" and before["badge"] is None, before
            assert "Finaler Score: 4/10" in before["all"], before

            # 2. Übersteuerung über den echten Dialog.
            page.get_by_text("Profil überschreiben", exact=True).click()
            page.wait_for_selector("#m-overr.open", timeout=10000)
            assert page.evaluate("document.getElementById('ov-current-display').textContent") == "4/10 – Defensiv"
            page.evaluate("""() => { var e = document.getElementById('ov-sl'); e.value = '10';
                e.dispatchEvent(new Event('input', {bubbles: true})); e.dispatchEvent(new Event('change', {bubbles: true})); }""")
            page.fill("#ov-reason", REASON)
            for box in ("ov-wish-confirm", "ov-warn-confirm"):
                if page.evaluate(f"(function(){{var e=document.getElementById('{box}');return !!(e&&e.offsetParent);}})()"):
                    page.check("#" + box)
            page.get_by_text("Override bestätigen & protokollieren", exact=True).click()
            page.wait_for_timeout(2500)
            assert page.locator("#m-overr.open").count() == 0, page.evaluate("document.getElementById('m-overr').innerText")
            status, stored = api("GET", f"/mandates/{mid}/risk-assessments/current")
            assert status == 200, stored
            assert (stored["final_score_x10"], stored["final_profile"]) == (40, "Defensiv"), stored
            assert (stored["is_overridden"], stored["override_score_x10"], stored["override_profile"]) == (1, 100, "Aktien"), stored
            after = _read(page, wait=300)
            _shot(page, "h285_06_nach_uebersteuerung.png")
            _assert_overridden(after)

            # 3. Seitenwechsel und neues Laden: die Vorschau verdeckt die Übersteuerung nicht.
            page.evaluate("go('sd')")
            page.wait_for_timeout(600)
            page.evaluate("go('rp')")
            _assert_overridden(_read(page))
            page.reload()
            _open(page, server, sync_api)
            if page.locator("#login-username").is_visible():
                _login(page)
            _load(page, cid, "rp")
            _assert_overridden(_read(page))

            # 4. Dialog: «Aktueller Score (berechnet)» nennt den berechneten Wert.
            page.get_by_text("Profil überschreiben", exact=True).click()
            page.wait_for_selector("#m-overr.open", timeout=10000)
            assert page.evaluate("document.getElementById('ov-current-display').textContent") == (
                "4/10 – Defensiv · übersteuert auf 10/10 – Aktien")
            page.evaluate("cm('m-overr')")

            # 5. Ungespeicherte Änderung (Horizont «Mehr als 12 Jahre»): Vorschau, Übersteuerung bleibt sichtbar.
            page.evaluate("""() => { var o = [].filter.call(document.querySelectorAll('#page-rp .qopt'),
                function (e) { return (e.getAttribute('x-click') || '').indexOf("'rf-horizon'") >= 0; }); o[5].click(); }""")
            preview = _read(page, wait=400)
            _shot(page, "h285_06_vorschau_neben_uebersteuerung.png")
            assert preview["state"] == "preview" and preview["label"] == "Berechneter Rahmen (Vorschau)", preview
            assert preview["value"] == "Ausgewogen (5/10)", preview
            assert preview["score"] == ("Berechneter Score (Vorschau): 5/10 (Ausgewogen) · "
                                        "Gespeicherte Übersteuerung: 10/10 (Aktien)"), preview
            assert "Gespeichert und wirksam ist die Übersteuerung auf Aktien (10/10)." in preview["note"], preview
            assert preview["badge"] and "10/10" in preview["badge"], preview
            status, stored = api("GET", f"/mandates/{mid}/risk-assessments/current")
            assert (stored["final_score_x10"], stored["override_score_x10"]) == (40, 100), stored
            assert errors == [], errors
        finally:
            browser.close()
