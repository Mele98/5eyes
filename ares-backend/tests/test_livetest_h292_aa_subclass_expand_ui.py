"""H-292 Pflicht-Livetest: Subanlageklassen in der Asset Allokation klappen auf.

Owner-Befund (Testerstand 04204f79, 2026-12-21): in der Liste «SOLL-Quoten»
der Asset Allokation liessen sich die Subanlageklassen nicht aufklappen.
Ursache (H-226 B3c, #990): die Zeile trug zwei Klickwege -- das neue
``x-click="$stop();toggleAllocationTableGroup(…)"`` und den bestehenden
Listener auf ``#at`` (``data-allocation-group``). Der Verteiler sitzt am
``document``; der ``#at``-Listener schaltete zuerst um (auf), danach der
Verteiler ein zweites Mal (zu) -- sein ``$stop()`` kam zu spaet. Vor B3c
stoppte das Inline-``onclick`` das Bubbling noch an der Zeile selbst.

Echter Ablauf: isolierter Backend-Prozess (Wegwerf-DB/HOME/KEK, freier Port),
echte App in Chromium, echter Login, per API berechnete Strategie mit
Subanlageklassen, echter Mausklick und Tastatur (Enter) auf die Zeile.

Pflichtlauf im CI-Job «Frontend Reporting Tests» (``ARES_REQUIRE_PLAYWRIGHT=1``).
Screenshots optional nach ``ARES_K2_SCREENSHOT_DIR``.
"""
from __future__ import annotations

from pathlib import Path

from tests.test_livetest_k2_kernkette_ui import (  # noqa: F401  (server = Fixture)
    _Api,
    _chf_depot,
    _client,
    _load,
    _login,
    _open,
    _shot,
    _sync_api,
    server,
)

BACKEND = Path(__file__).resolve().parents[1]
ROW = "#at button.aa-q-row[data-allocation-group]"


def test_ci_runs_this_ui_test_with_playwright_required():
    workflow = (BACKEND.parent / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    job = workflow[workflow.index("\n  vitest:"):]
    assert "tests/test_livetest_h292_aa_subclass_expand_ui.py" in job
    assert 'ARES_REQUIRE_PLAYWRIGHT: "1"' in job


def _state(page):
    return page.evaluate("""() => {
      const b = document.querySelector('#at button.aa-q-row[data-allocation-group]');
      return {expanded: b ? b.getAttribute('aria-expanded') : null,
              subs: document.querySelectorAll('#at .aa-q-sub').length};
    }""")


def test_subclasses_expand_and_collapse_on_click_and_keyboard(server):
    sync_api = _sync_api()
    api = _Api(server).login()
    cid, mid = _client(api, "H292AA", [_chf_depot()])
    status, body = api("POST", f"/mandates/{mid}/target-allocation/generate", {})
    assert status == 200, body
    # Positivkontrolle: die Strategie hat Subanlageklassen (sonst gaebe es nichts aufzuklappen).
    assert any(int(s.get("target_weight_bps") or 0) > 0 for s in body.get("sub_allocations") or []), body.keys()
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            _open(page, server, sync_api)
            _login(page)
            _load(page, cid, "al")
            page.wait_for_selector(ROW, timeout=30000)
            row = page.locator(ROW).first
            row.scroll_into_view_if_needed()
            assert _state(page) == {"expanded": "false", "subs": 0}
            _shot(page, "h292_aa_quoten_zu.png", "#at")
            row.click()  # echter Mausklick
            page.wait_for_timeout(500)
            opened = _state(page)
            _shot(page, "h292_aa_quoten_auf.png", "#at")
            assert opened["expanded"] == "true" and opened["subs"] > 0, opened
            page.locator(ROW).first.click()
            page.wait_for_timeout(500)
            assert _state(page) == {"expanded": "false", "subs": 0}
            page.locator(ROW).first.focus()
            page.keyboard.press("Enter")  # Tastatur: Button-Aktivierung
            page.wait_for_timeout(500)
            by_key = _state(page)
            assert by_key["expanded"] == "true" and by_key["subs"] > 0, by_key
            assert errors == [], errors
        finally:
            browser.close()
