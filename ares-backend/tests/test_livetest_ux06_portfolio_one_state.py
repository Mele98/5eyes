"""UX-06 (Oberflaechencheck 13.12.2026): Portfolio aus EINEM Zustand.

Echter Browser gegen ein isoliertes Backend (Wegwerf-DB/HOME/APPDATA, freier
Port), synthetische Kunden. Geprueft wird, dass Kopf, Mehr-Menue, Statuszeile
und Leerzeile dieselbe Regel verwenden und ein Seitenbesuch keinen Lauf
startet:

* Keine Strategie: Hauptaktion "Zur Anlagestrategie", kein roter
  Generierungsfehler, keine Nullposition (CHF 0 / 0 %), kein Lauf.
* Strategie, kein Produktuniversum: Ursache und Zustaendigkeit
  (Administration), kein "Portfolio generieren", kein Lauf.
* Bereit, kein Entwurf: "Portfolio generieren"; genau ein Lauf auf den
  expliziten Klick, keiner bei Navigation.
* Gueltiger Entwurf: "Empfehlung pruefen und finalisieren" (an den
  angezeigten Lauf gebunden), Mehr-Menue gleich.
* Mandatswechsel zurueck zum Kunden ohne Strategie: keine alte Strategie.

Pflichtlauf im CI-Job "Frontend Reporting Tests" (Playwright Pflicht).
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from product_evidence_test_support import provision_database
from tests.test_livetest_k2_kernkette_ui import CLOSE, _Api, _load, _login, _open, _sync_api
from tests.test_livetest_kern_integration_r2 import _backend
from tests.test_livetest_kn3_u_ui import _new_client

BACKEND_ROOT = Path(__file__).resolve().parents[1]

STATE = """() => {
  function vis(id){var e=document.getElementById(id);return !!(e&&e.getClientRects().length>0&&getComputedStyle(e).visibility!=='hidden');}
  function txt(id){var e=document.getElementById(id);return e?e.textContent.trim():'';}
  var menu=document.querySelector('#page-po .ph-more-menu button[x-click^="openImplementationRecipe"]');
  var st=document.getElementById('po-status');
  var head=document.querySelector('#page-po .ph-r');
  var primaries=Array.prototype.filter.call(head.querySelectorAll('.btn-p,.btn-g'),function(b){return b.getClientRects().length>0;})
    .map(function(b){return b.textContent.trim();});
  return {state:(document.getElementById('page-po').getAttribute('data-po-state')||''),
    refresh:vis('btn-po-refresh'), refreshText:txt('btn-po-refresh'),
    finalize:vis('btn-po-finalize'), finalizeText:txt('btn-po-finalize'),
    finalizeDisabled:!!(document.getElementById('btn-po-finalize')||{}).disabled,
    next:vis('po-finalize-hint'), nextText:txt('po-finalize-hint'),
    note:vis('po-state-note')?txt('po-state-note'):'',
    menuDisabled:!!(menu&&menu.disabled), menuTitle:menu?menu.title:'',
    status:(st&&st.style.display!=='none')?st.textContent:'', statusError:!!(st&&/neg/.test(st.style.color||'')),
    rows:document.getElementById('po-portfolio-sections').innerText,
    primaries:primaries};
}"""


@pytest.fixture(scope="module")
def server():
    _sync_api()
    with _backend(frozen=False) as srv:
        yield srv


def test_ci_runs_this_ui_test_with_playwright_required():
    workflow = (BACKEND_ROOT.parent / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    job = workflow[workflow.index("\n  vitest:"):]
    assert "tests/test_livetest_ux06_portfolio_one_state.py" in job
    assert 'ARES_REQUIRE_PLAYWRIGHT: "1"' in job


def _shot(page, name):
    target = os.environ.get("ARES_UX06_SCREENSHOT_DIR")
    if target:
        Path(target).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(target) / name))


def _po(page, settle=3500):
    page.evaluate(CLOSE)
    page.evaluate("go('po')")
    page.wait_for_timeout(settle)
    page.evaluate(CLOSE)
    return page.evaluate(STATE)


def test_ux06_portfolio_one_state_and_no_run_on_navigation(server):
    sync_api = _sync_api()
    api = _Api(server["base"]).login()
    depot = [{"label": "Depot Probe (fiktiv)", "position_type": "Depot", "assignment": "Beratungsvermögen",
              "current_value_rappen": 15_000_000, "currency": "CHF", "depot_bank": "Testbank Fiktiv",
              "alloc_equities_bps": 5000, "alloc_bonds_bps": 4000, "alloc_liquidity_bps": 1000}]
    a_cid, _a_mid, _ = _new_client(api, "Alma", "Ohnestrategie-Fiktiv", "1980-05-01", depot)
    b_cid, b_mid, _ = _new_client(api, "Beat", "Mitstrategie-Fiktiv", "1975-02-01", depot)
    st, body = api("POST", f"/mandates/{b_mid}/target-allocation/generate", {"preferences": {}})
    assert st in (200, 201), body

    runs: list[str] = []
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        errors: list[str] = []
        try:
            page = browser.new_page(viewport={"width": 1366, "height": 768})
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.on("request", lambda req: runs.append(req.url)
                    if req.method == "POST" and "/recommendations/generate" in req.url else None)
            _open(page, server["base"], sync_api)
            _login(page)

            # 1) Keine Strategie
            _load(page, a_cid, "po")
            page.wait_for_timeout(2500)
            none = page.evaluate(STATE)
            _shot(page, "ux06_1_keine_strategie.png")

            # 2) Strategie vorhanden, kein Produktuniversum (frische Installation)
            _load(page, b_cid, "po")
            page.wait_for_timeout(2500)
            no_products = page.evaluate(STATE)
            _shot(page, "ux06_2_keine_produkte.png")

            # 3) Universum bereit, noch kein Entwurf
            provision_database(server["db"])  # synthetischer Katalog + Nachweise
            page.evaluate("go('al')")
            page.wait_for_timeout(1500)
            page.evaluate("window.AresUniverseReadiness&&AresUniverseReadiness.refresh()")
            ready = _po(page)
            _shot(page, "ux06_3_bereit.png")
            runs_before_click = len(runs)
            page.click("#btn-po-refresh")
            page.wait_for_function("() => !!(strategyState&&strategyState.recommendation) && !strategyState.loading",
                                   timeout=240000)
            page.wait_for_timeout(1500)
            page.evaluate(CLOSE)
            draft = page.evaluate(STATE)
            runs_after_click = len(runs)
            _shot(page, "ux06_4_entwurf.png")

            # Navigation weg und zurueck: kein neuer Lauf, Entwurf bleibt
            page.evaluate("go('rv')")
            page.wait_for_timeout(1500)
            draft_again = _po(page)
            runs_after_nav = len(runs)

            # R2-02 (Codex H-284/H-287): gespeicherter Lauf -> Eingabeaenderung -> veraltet ->
            # bewusste Neuberechnung -> genau ein neuer Lauf. Dazwischen schlaegt die
            # Bereitschaftsabfrage fehl und das Mandat wechselt: kein Lauf, kein "bereit".
            failing = {"on": True, "hits": 0}

            def _readiness(route):
                if failing["on"] and "/mandates/" in route.request.url:
                    failing["hits"] += 1
                    route.abort()
                else:
                    route.continue_()

            page.route("**/product-universe/readiness*", _readiness)
            draft_get_failed = _po(page)                       # Entwurf bleibt trotz fehlgeschlagener Abfrage
            st2, body2 = api("POST", f"/clients/{b_cid}/wealth-positions", dict(depot[0], label="Depot Zusatz (fiktiv)",
                                                                              current_value_rappen=5_000_000))
            assert st2 in (200, 201), body2
            _load(page, b_cid, "po")                           # Eingabe geaendert
            page.wait_for_timeout(2500)
            stale = page.evaluate(STATE)
            _load(page, a_cid, "po")                           # Mandatswechsel hin ...
            page.wait_for_timeout(1500)
            _load(page, b_cid, "po")                           # ... und zurueck
            page.wait_for_timeout(2500)
            stale_again = page.evaluate(STATE)
            st2, body2 = api("POST", f"/mandates/{b_mid}/target-allocation/generate", {"preferences": {}})
            assert st2 in (200, 201), body2                    # bewusste Neuberechnung der Strategie
            _load(page, b_cid, "po")
            page.wait_for_timeout(3000)
            unknown = page.evaluate(STATE)
            unknown_retry = page.evaluate("(function(){var b=document.getElementById('po-readiness-retry');"
                                          "return !!(b&&b.getClientRects().length>0);})()")
            _shot(page, "ux06_6_bereitschaft_unbekannt.png")
            hits_before_retry = failing["hits"]
            page.click("#po-readiness-retry")                  # lesender Wiederholversuch, schlaegt wieder fehl
            page.wait_for_timeout(2500)
            unknown_after_retry = page.evaluate(STATE)
            hits_after_retry = failing["hits"]
            runs_while_unknown = len(runs)
            failing["on"] = False
            page.click("#po-readiness-retry")                  # Abfrage gelingt
            page.wait_for_function("() => document.getElementById('page-po').getAttribute('data-po-state') === 'ready'",
                                   timeout=20000)
            ready_again = page.evaluate(STATE)
            ready_retry_visible = page.evaluate("(function(){var b=document.getElementById('po-readiness-retry');"
                                                "return !!(b&&b.getClientRects().length>0);})()")
            runs_before_second_click = len(runs)
            page.click("#btn-po-refresh")
            page.wait_for_function("() => document.getElementById('page-po').getAttribute('data-po-state') === 'draft'"
                                   " && !strategyState.loading", timeout=240000)
            page.wait_for_timeout(1500)
            page.evaluate(CLOSE)
            runs_after_second_click = len(runs)
            page.unroute("**/product-universe/readiness*")

            # 4) Mandatswechsel zurueck zum Kunden ohne Strategie
            _load(page, a_cid, "po")
            page.wait_for_timeout(2500)
            back = page.evaluate(STATE)
            back_rec = page.evaluate("!!(strategyState&&(strategyState.allocation||strategyState.recommendation))")
            _shot(page, "ux06_5_wechsel_ohne_strategie.png")
        finally:
            browser.close()

    # Keine Strategie
    assert none["state"] == "no_strategy", none
    assert none["next"] and none["nextText"].startswith("Zur Anlagestrategie"), none
    assert not none["refresh"] and not none["finalize"], none
    assert none["primaries"] == [none["nextText"]], none
    assert "konnte nicht generiert" not in none["status"] and not none["statusError"], none
    assert "CHF 0" not in none["rows"] and "0%" not in none["rows"], none
    assert none["menuDisabled"] and "Anlagestrategie" in none["menuTitle"], none
    # Strategie, keine Produkte
    assert no_products["state"] == "no_products", no_products
    assert not no_products["refresh"] and not no_products["finalize"], no_products
    assert "Administration" in no_products["note"], no_products
    assert "konnte nicht generiert" not in no_products["status"], no_products
    assert no_products["menuDisabled"], no_products
    # Bereit
    assert ready["state"] == "ready", ready
    assert ready["refresh"] and ready["refreshText"] == "Portfolio generieren", ready
    assert ready["primaries"] == ["Portfolio generieren"], ready
    assert not ready["finalize"] and not ready["next"] and ready["menuDisabled"], ready
    assert runs_before_click == 0, runs  # kein Lauf durch Seitenbesuche
    assert runs_after_click == 1, runs  # genau ein Lauf auf den Klick
    # Entwurf
    assert draft["state"] == "draft", draft
    assert draft["finalize"] and not draft["finalizeDisabled"], draft
    assert draft["finalizeText"] == "Empfehlung prüfen und finalisieren", draft
    assert draft["primaries"] == ["Empfehlung prüfen und finalisieren"], draft
    assert not draft["menuDisabled"] and not draft["next"], draft
    assert draft_again["state"] == "draft" and runs_after_nav == 1, (draft_again, runs)
    # R2-02: unbekannt ist nicht bereit
    assert draft_get_failed["state"] == "draft" and draft_get_failed["finalize"], draft_get_failed
    for seen in (stale, stale_again):
        assert seen["state"] == "outdated" and not seen["refresh"] and not seen["finalize"], seen
    assert unknown["state"] == "readiness_unknown", unknown
    assert not unknown["refresh"] and not unknown["finalize"] and unknown["primaries"] == [], unknown
    assert unknown["note"] == "Produktbereitschaft nicht feststellbar" and unknown_retry, unknown
    assert "nicht feststellen" in unknown["rows"] and unknown["menuDisabled"], unknown
    assert unknown_after_retry["state"] == "readiness_unknown" and hits_after_retry > hits_before_retry >= 1
    assert runs_while_unknown == 1 and runs_before_second_click == 1, runs  # kein Lauf ohne Klick auf "generieren"
    assert ready_again["state"] == "ready" and ready_again["refresh"] and not ready_retry_visible, ready_again
    assert runs_after_second_click == 2, runs  # genau ein neuer Lauf
    # Mandatswechsel
    assert back["state"] == "no_strategy" and back_rec is False, (back, back_rec)
    assert "CHF 0" not in back["rows"], back
    assert errors == [], errors
