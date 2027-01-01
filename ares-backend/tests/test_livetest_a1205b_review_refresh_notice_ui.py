"""A1205b B6 (G5): der 409 der Systempruefung ist im Review-Tab sichtbar.

Vorher schluckte ``refreshReviewUI()`` jeden Fehler von
``POST /triggers/system-refresh`` mit ``console.warn``: der Kunde sah nach
einem 409 den alten Trigger-Stand ohne Hinweis, der Satz «Bitte die Pruefung
erneut starten» erschien nie, und es gab keinen Knopf dafuer.

Echtes, isoliertes Backend (Wegwerf-DB/HOME), echte App ``/app/ares.html``,
Foundation-Beispiel ueber den echten Admin-Endpunkt, Kunde in der App geladen. Die Systempruefung
antwortet mit dem 409 des Servers (Vertrag ``SystemReviewInputsChanged
.as_detail()``, derselbe Fehler, den der Endpunkt nach drei veralteten Runden
wirft); jede weitere laeuft gegen das echte Backend. Erwartet: Hinweis mit dem
Satz aus ``core/customer_terms.py`` und Knopf «Pruefung erneut starten»; Klick
startet die Pruefung neu, danach ist der Hinweis weg. Screenshots optional
nach ``ARES_A1205B_SCREENSHOT_DIR``. Pflichtlauf im CI-Job «Frontend Reporting
Tests». Alle Werte sind TESTWERTE.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tests.test_livetest_k2_kernkette_ui import CLOSE, _Api, _login, _open, _sync_api
from tests.test_livetest_kern_integration_r2 import _backend

BACKEND = Path(__file__).resolve().parents[1]

NOTICE = """() => { const el = document.getElementById('rv-system-refresh-notice');
  if (!el) return null; const r = el.getBoundingClientRect(); const b = el.querySelector('button');
  return {text: (el.querySelector('.rv-system-refresh-text') || {}).textContent || '', visible: r.height > 0 && r.width > 0,
          button: b ? b.textContent : null, inPage: !!el.closest('#page-rv.active'), role: el.getAttribute('role')}; }"""


def _shot(page, name):
    target = os.environ.get("ARES_A1205B_SCREENSHOT_DIR")
    if target:
        Path(target).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(target) / name))


def test_ci_runs_this_ui_test_with_playwright_required():
    workflow = (BACKEND.parent / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    job = workflow[workflow.index("\n  vitest:"):]
    assert "tests/test_livetest_a1205b_review_refresh_notice_ui.py" in job
    assert 'ARES_REQUIRE_PLAYWRIGHT: "1"' in job


def test_review_tab_shows_the_409_with_server_text_and_restarts_the_check():
    sync_api = _sync_api()
    from core.customer_terms import SYSTEM_REVIEW_INPUTS_CHANGED_TEXT, SYSTEM_REVIEW_RETRY_ACTION_TEXT
    from services.review_engine import SystemReviewInputsChanged

    body_409 = json.dumps({"detail": SystemReviewInputsChanged().as_detail()})
    # Solange ``fail`` gesetzt ist, antwortet jede Systempruefung mit dem 409
    # (der Review-Tab stoesst sie beim Oeffnen ggf. mehrfach an); danach das
    # echte Backend.
    calls = {"refresh": 0, "fulfilled_409": 0, "fail": True}
    with _backend(frozen=False) as srv:
        base = srv["base"]
        api = _Api(base).login()  # Ersteinrichtung des Testkontos
        status, case = api("POST", "/admin/system/foundation-example", {})  # echter Admin-Weg
        assert status == 200, (status, case)

        def system_refresh(route):
            calls["refresh"] += 1
            if calls["fail"]:
                calls["fulfilled_409"] += 1
                route.fulfill(status=409, content_type="application/json", body=body_409)
            else:
                route.continue_()

        with sync_api.sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            try:
                page = browser.new_page(viewport={"width": 1400, "height": 900})
                errors: list[str] = []
                page.on("pageerror", lambda exc: errors.append(str(exc)))
                _open(page, base, sync_api)
                _login(page)
                page.wait_for_function("() => typeof currentUser !== 'undefined' && !!currentUser", timeout=30000)
                page.evaluate(CLOSE)
                page.evaluate("async (cid) => { await loadClients(false); await loadClientById(cid); }",
                              case["client_id"])
                page.wait_for_function("() => !!currentMandateId", timeout=30000)
                page.evaluate(CLOSE)
                page.route("**/triggers/system-refresh", system_refresh)
                page.evaluate("go('rv')")
                page.wait_for_function("() => !!document.getElementById('rv-system-refresh-notice')", timeout=60000)
                page.wait_for_timeout(1500)  # weitere Aufrufe beim Oeffnen des Tabs abwarten
                page.evaluate(CLOSE)
                notice = page.evaluate(NOTICE)
                _shot(page, "a1205b-01-review-409-hinweis.png")
                assert notice == {"text": SYSTEM_REVIEW_INPUTS_CHANGED_TEXT, "visible": True,
                                  "button": SYSTEM_REVIEW_RETRY_ACTION_TEXT, "inPage": True, "role": "alert"}, notice
                assert calls["fulfilled_409"] >= 1
                before = calls["refresh"]
                calls["fail"] = False
                page.click("#rv-system-refresh-notice button")
                page.wait_for_function("() => !document.getElementById('rv-system-refresh-notice')", timeout=60000)
                assert calls["refresh"] > before  # Knopf startet die Pruefung neu (echtes Backend)
                _shot(page, "a1205b-02-review-nach-neustart.png")
                assert errors == [], errors
            finally:
                browser.close()
