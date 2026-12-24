"""UX-08 (Oberflaechencheck 13.12.2026): Fachbegriffe und doppelte Aktionen reduzieren.

Echter Browser gegen ein isoliertes Backend (Wegwerf-DB/HOME/APPDATA, freier
Port), synthetische Kundin mit einem Depot:

* Vermoegen: genau ein sichtbarer Einstieg "+ Position" (der Seitenkopf), kein
  zweiter im selben Ausschnitt; "Vermögen ausserhalb der Beratung" statt
  "Holistischer Rest"; die Erfassung oeffnet weiterhin.
* 1024 px auf allen sieben Seiten: die Ansichtsbezeichnung im Kopf ist kurz
  und nicht abgeschnitten, der zugaengliche Name nennt die volle Ansicht; der
  Wechsel klappt mit Maus und Tastatur; aktives Mandat und feste
  Zurueck-/Weiterleiste bleiben.
* Gespraechsmodus: keine Kundenliste (fremde Namen), Ansichtswechsel verborgen.

Pflichtlauf im CI-Job "Frontend Reporting Tests" (Playwright Pflicht).
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.test_livetest_k2_kernkette_ui import CLOSE, _Api, _load, _login, _open, _sync_api
from tests.test_livetest_kern_integration_r2 import _backend
from tests.test_livetest_kn3_u_ui import _new_client

BACKEND_ROOT = Path(__file__).resolve().parents[1]
PAGES = ("sd", "vg", "cf", "rp", "al", "po", "rv")

VG = """() => {
  var page=document.getElementById('page-vg');
  var adds=Array.prototype.filter.call(page.querySelectorAll('button'),function(b){
    return b.getClientRects().length>0&&b.textContent.trim()==='+ Position';});
  return {adds:adds.length, inHead:adds.length===1&&!!adds[0].closest('.ph'),
    text:page.textContent};
}"""
MODE = """() => {
  var b=document.getElementById('btn-presentation-mode-toggle');
  var nav=document.querySelector('#page-' + (document.querySelector('.tstep.active')||{dataset:{}}).dataset.page + ' .cnav');
  return {text:b.textContent.trim(), clipped:b.scrollWidth>b.clientWidth+1, visible:b.getClientRects().length>0,
    label:b.getAttribute('aria-label')||'', mode:document.documentElement.dataset.presentationMode||'',
    nav:!!(nav&&nav.getClientRects().length), mandate:typeof currentMandateId!=='undefined'&&!!currentMandateId};
}"""


@pytest.fixture(scope="module")
def server():
    _sync_api()
    with _backend(frozen=False) as srv:
        yield srv


def test_ci_runs_this_ui_test_with_playwright_required():
    workflow = (BACKEND_ROOT.parent / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    job = workflow[workflow.index("\n  vitest:"):]
    assert "tests/test_livetest_ux08_wealth_one_add_entry.py" in job
    assert 'ARES_REQUIRE_PLAYWRIGHT: "1"' in job


def _shot(page, name):
    target = os.environ.get("ARES_UX08_SCREENSHOT_DIR")
    if target:
        Path(target).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(target) / name))


def test_ux08_one_add_entry_plain_terms_and_short_view_label(server):
    sync_api = _sync_api()
    api = _Api(server["base"]).login()
    cid, _mid, _ = _new_client(api, "Vera", "Vermoegensprobe-Fiktiv", "1972-06-01", [
        {"label": "Depot Vera (fiktiv)", "position_type": "Depot", "assignment": "Beratungsvermögen",
         "current_value_rappen": 15_000_000, "currency": "CHF", "depot_bank": "Testbank Fiktiv",
         "alloc_equities_bps": 5000, "alloc_bonds_bps": 4000, "alloc_liquidity_bps": 1000}])
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        errors: list[str] = []
        try:
            page = browser.new_page(viewport={"width": 1366, "height": 768})
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            _open(page, server["base"], sync_api)
            _login(page)
            _load(page, cid, "vg")
            page.wait_for_timeout(2000)
            vg = page.evaluate(VG)
            _shot(page, "ux08_1_vermoegen.png")
            page.click("#page-vg .ph button:has-text('+ Position')")
            page.wait_for_timeout(500)
            add_opens = page.evaluate("document.getElementById('m-aw').classList.contains('open')")
            page.evaluate(CLOSE)

            page.set_viewport_size({"width": 1024, "height": 768})
            page.wait_for_timeout(800)
            modes = {}
            for pg in PAGES:
                page.evaluate(CLOSE)
                page.evaluate(f"go('{pg}')")
                page.wait_for_timeout(1200)
                page.evaluate(CLOSE)
                modes[pg] = page.evaluate(MODE)
            _shot(page, "ux08_2_1024_review.png")
            before = page.evaluate(MODE)
            page.click("#btn-presentation-mode-toggle")
            page.wait_for_timeout(300)
            clicked = page.evaluate(MODE)
            page.focus("#btn-presentation-mode-toggle")
            page.keyboard.press("Enter")
            page.wait_for_timeout(300)
            keyed = page.evaluate(MODE)
            page.evaluate("window.AresHudCalm&&AresHudCalm.setTalk(true)")
            page.wait_for_timeout(300)
            talk = page.evaluate("""() => ({sidebar:(function(){var s=document.querySelector('.layout>.sidebar');return !!(s&&s.getClientRects().length);})(),
              toggle:document.getElementById('btn-presentation-mode-toggle').getClientRects().length>0})""")
            _shot(page, "ux08_3_gespraech.png")
        finally:
            browser.close()

    assert vg["adds"] == 1 and vg["inHead"], vg
    assert "Holistischer Rest" not in vg["text"] and "Vermögen ausserhalb der Beratung" in vg["text"], vg["text"][:600]
    assert add_opens is True
    for pg, m in modes.items():
        assert m["visible"] and not m["clipped"] and "…" not in m["text"], (pg, m)
        assert m["text"] in ("Wealth", "Consulting"), (pg, m)
        assert ("Wealthmanagement" if m["mode"] == "wealthmanagement" else "Consulting") in m["label"], (pg, m)
        assert m["nav"] and m["mandate"], (pg, m)
    assert clicked["mode"] != before["mode"] and keyed["mode"] == before["mode"], (before, clicked, keyed)
    assert not clicked["clipped"] and not keyed["clipped"], (clicked, keyed)
    assert talk == {"sidebar": False, "toggle": False}, talk
    assert errors == [], errors
