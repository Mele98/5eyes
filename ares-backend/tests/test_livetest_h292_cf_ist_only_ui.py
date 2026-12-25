"""H-292 Pflicht-Livetest: «Cashflow & Ziele» zeigt nur die IST-Situation.

Owner-Befund (Testerstand 04204f79, 2026-12-21): im Schritt 3 «Cashflows &
Ziele» erschien neben der IST-Kurve eine SOLL-Kurve («Situation mit
SOLL-Strategie» bzw. «Verbesserte Situation (SOLL)») samt Legende und
SOLL-Kennzahlen. Verbindliche Methodik: Stammdaten -> Cashflows & Ziele ->
Risikoprofil -> Asset Allokation -> Portfolio. Die IST-Grafik im Schritt 3 ist
die Ausgangslage ohne Optimierung; die SOLL-Situation wird erst in der Asset
Allokation hergeleitet und dort verglichen.

Echter Ablauf: isolierter Backend-Prozess (Wegwerf-DB/HOME/KEK, freier Port),
echte App in Chromium, echter Login. Mandat mit Risikoprofil, Depot,
Cashflows und per API berechneter Strategie -- also genau der Zustand, in dem
vor dem Fix die SOLL-Kurve erschien (Positivkontrolle: Strategie gueltig und
vom Server bestaetigt). Gegenprobe: die Asset Allokation zeigt ihre
SOLL-Prognose weiterhin.

Pflichtlauf im CI-Job «Frontend Reporting Tests» (``ARES_REQUIRE_PLAYWRIGHT=1``).
Screenshots optional nach ``ARES_K2_SCREENSHOT_DIR``.
"""
from __future__ import annotations

import re
from pathlib import Path

from tests.test_livetest_k2_kernkette_ui import (  # noqa: F401  (server = Fixture)
    CLOSE,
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
SOLL_WORDS = re.compile(r"SOLL|verbessert|Mehrwert|Zielpfad|optimiert", re.I)


def test_ci_runs_this_ui_test_with_playwright_required():
    workflow = (BACKEND.parent / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    job = workflow[workflow.index("\n  vitest:"):]
    assert "tests/test_livetest_h292_cf_ist_only_ui.py" in job
    assert 'ARES_REQUIRE_PLAYWRIGHT: "1"' in job


def test_cashflow_step_shows_only_ist_even_with_valid_strategy(server):
    sync_api = _sync_api()
    api = _Api(server).login()
    cid, mid = _client(api, "H292", [_chf_depot()])
    status, body = api("POST", f"/mandates/{mid}/target-allocation/generate", {})
    assert status == 200, body
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            _open(page, server, sync_api)
            _login(page)
            _load(page, cid, "cf")
            # Positivkontrolle: Strategie geladen, gueltig und vom Server bestaetigt
            # (genau der Zustand, in dem vorher die SOLL-Kurve erschien).
            page.wait_for_function(
                "() => typeof istProjectionStrategyValid==='function' && istProjectionStrategyValid()"
                " && charts && charts.ist && charts.ist.data && charts.ist.data.datasets.length>0"
                " && (charts.ist.data.datasets[0].data||[]).some(function(v){return v!=null;})",
                timeout=30000)
            page.wait_for_timeout(1500)
            page.evaluate(CLOSE)
            _shot(page, "h292_cf_ist_only.png", "#cf-ist-panel")
            state = page.evaluate("""() => ({
              labels: charts.ist.data.datasets.map(function(d){ return d.label; }),
              legend: !!(charts.ist.options.plugins.legend && charts.ist.options.plugins.legend.display),
              text: document.getElementById('cf-ist-panel').innerText,
              aria: document.getElementById('ch-ist').getAttribute('aria-label'),
              valid: istProjectionStrategyValid()
            })""")
            assert state["valid"] is True
            assert len(state["labels"]) == 1 and not SOLL_WORDS.search(state["labels"][0]), state["labels"]
            assert state["legend"] is False
            hits = SOLL_WORDS.findall(state["text"] + " " + state["aria"])
            assert hits == [], (hits, state["text"])
            assert "in der Asset Allokation hergeleitet" in state["text"]
            # Gegenprobe: die Asset Allokation zeigt ihre SOLL-Prognose weiterhin.
            page.evaluate("go('al')")
            page.wait_for_function(
                "() => charts && charts.opt && charts.opt.data && charts.opt.data.datasets.some(function(d){"
                "return (d.data||[]).some(function(v){return v!=null;});})", timeout=30000)
            # Zurueck auf Schritt 3: weiterhin nur IST.
            page.evaluate("go('cf')")
            page.wait_for_timeout(1500)
            assert page.evaluate("charts.ist.data.datasets.length") == 1
            assert errors == [], errors
        finally:
            browser.close()
