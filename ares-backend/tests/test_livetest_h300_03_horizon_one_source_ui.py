"""H300-03 (Probelauf 3b, 23.12.2026) Pflicht-Livetest: Stammdaten und
Cashflow-Seite zeigen dasselbe Lebensende-Jahr.

Befund auf der Tester-DB-Kopie: Kundin ohne Anrede, Geschlecht nur im Mandat
(``client_sex``). Cashflow-Seite «= bis 2060 (35 J.) · auto», Stammdaten
«Anlagehorizont —» / «Horizont-Basis —»: die Vorschau
``/clients/life-expectancy-preview`` kannte das Mandat nicht.

Echter Ablauf: isolierter Backend-Prozess (Temp-DB/HOME, Wegwerf-KEK, freier
Port), echte App ``/app/ares.html``, echter Login, echter Kundenwechsel
(``loadClientById``) in Chromium; gelesen werden die angezeigten Texte
(#hh-grid, #cf-horizon-eff).

* Kundin A: keine Anrede, Mandat ``client_sex='F'`` -> beide Ansichten nennen
  dasselbe Jahr (= Server ``life_expectancy_year``).
* Kunde B: weder Anrede noch Mandats-Geschlecht -> beide Ansichten sagen
  «nicht ableitbar – Anrede/Geschlecht fehlt», kein stilles «auto».
* Kundin C (Nachtrag): zwei Mandate, das juengere inaktiv (anderes Geschlecht
  und Geburtsjahr) -> beide Ansichten nennen das Jahr des aktiven Mandats der
  App, nicht das des juengsten Mandats.

Pflichtlauf im CI-Job "Frontend Reporting Tests" (``ARES_REQUIRE_PLAYWRIGHT=1``).
"""
from __future__ import annotations

import re
import time
from datetime import date

from tests.test_livetest_e2a_sustainability_flow import _Api, _playwright_sync_api, server  # noqa: F401

USER, PWD = "h30003.admin", "H300-03-Probe-Passwort-2026!x"
NA = "nicht ableitbar – Anrede/Geschlecht fehlt"


def _seed(api: _Api, advisor_id: str, label: str, client_sex: str | None, *, mandates: int = 1):
    stamp = f"{label}-{int(time.time() * 1000)}"
    year = date.today().year
    status, client = api("POST", "/clients", {
        "client_number": f"H30003-{stamp}", "first_name": label, "last_name": "Probe",
        "advisor_id": advisor_id, "household_type": "Einzelperson", "date_of_birth": f"{year - 62}-04-02"})
    assert status == 201, client
    cid = client["id"]
    body = {"mandate_number": f"M-{stamp}", "mandate_type": "Anlageberatung", "client_birth_year": year - 62}
    if client_sex:
        body["client_sex"] = client_sex
    status, mandate = api("POST", f"/clients/{cid}/mandates", body)
    assert status == 201, mandate
    if mandates == 2:
        # Juengeres, inaktives Mandat mit anderem Geschlecht und Geburtsjahr.
        second = {"mandate_number": f"M2-{stamp}", "mandate_type": "Anlageberatung",
                  "client_birth_year": year - 85, "client_sex": "M"}
        status, newer = api("POST", f"/clients/{cid}/mandates", second)
        assert status == 201, newer
        status, newer = api("PUT", f"/mandates/{newer['id']}", {"status": "Inaktiv"})
        assert status == 200 and newer["status"] == "Inaktiv", newer
        return cid, mandate["id"], newer["id"]
    return cid


def _wait_text(page, js: str, predicate, timeout_s: float = 30) -> str:
    deadline, value = time.time() + timeout_s, ""
    while time.time() < deadline:
        value = page.evaluate(js) or ""
        if predicate(value):
            return value
        page.wait_for_timeout(200)
    raise AssertionError(f"Zustand nicht erreicht: {js} -> {value!r}")


GRID = """() => { const g = document.getElementById('hh-grid'); const out = {};
  if (!g) return out; g.querySelectorAll('.psk').forEach(k => {
    const v = k.parentElement.querySelector('.psv'); out[k.textContent.trim()] = v ? v.textContent.trim() : ''; });
  return out; }"""
CF_LABEL = "() => (document.getElementById('cf-horizon-eff') || {}).textContent || ''"


def test_stammdaten_and_cashflow_page_show_the_same_horizon(server):  # noqa: F811
    sync_api = _playwright_sync_api()
    api = _Api(server)
    api("POST", "/auth/bootstrap-admin", {"username": USER, "password": PWD, "full_name": "H300-03 Admin",
                                          "company_name": "Probe AG", "home_jurisdiction": "CH"})
    status, login = api("POST", "/auth/login", {"username": USER, "password": PWD})
    assert status == 200, login
    api.token = login["access_token"]
    advisor_id = api("GET", "/auth/me")[1]["id"]
    cid_a = _seed(api, advisor_id, "Anna", "F")
    cid_b = _seed(api, advisor_id, "Beat", None)
    cid_c, active_c, newer_c = _seed(api, advisor_id, "Clara", "F", mandates=2)
    year_c = api("GET", f"/clients/{cid_c}/cashflow-projection?mandate_id={active_c}")[1]["life_expectancy_year"]
    year_c_newer = api("GET", f"/clients/{cid_c}/cashflow-projection?mandate_id={newer_c}")[1]["life_expectancy_year"]
    assert year_c and year_c_newer and year_c != year_c_newer
    server_a = api("GET", f"/clients/{cid_a}/cashflow-projection")[1]
    server_b = api("GET", f"/clients/{cid_b}/cashflow-projection")[1]
    year_a = server_a["life_expectancy_year"]
    assert year_a and year_a > date.today().year, server_a
    assert server_b["life_expectancy_year"] is None
    assert server_b["life_expectancy_reason_code"] == "LIFE_EXPECTANCY_SEX_UNKNOWN"

    close = "document.querySelectorAll('.overlay.open').forEach(function(o){o.classList.remove('open');})"
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        errors: list[str] = []
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 1100})
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            requests: list[str] = []
            page.on("request", lambda req: requests.append(req.url))
            page.goto(server + "/app/ares.html")
            try:
                page.wait_for_selector("#intro-screen .intro-skip:not([disabled])", timeout=20000)
                page.click("#intro-screen .intro-skip")
                page.wait_for_timeout(1000)
            except sync_api.Error:
                pass
            page.evaluate("document.getElementById('intro-screen')&&document.getElementById('intro-screen').remove()")
            page.fill("#login-username", USER)
            page.fill("#login-password", PWD)
            page.evaluate("document.getElementById('btn-login-submit').click()")
            page.wait_for_timeout(3000)

            def views(cid: str, done) -> tuple[dict, str]:
                page.evaluate(close)
                page.evaluate(f"loadClientById('{cid}')")
                page.wait_for_timeout(2000)
                page.evaluate(close)
                page.evaluate("go('sd')")
                _wait_text(page, "() => JSON.stringify((" + GRID + ")())", done)
                grid = page.evaluate(GRID)
                page.evaluate("go('cf')")
                cf = _wait_text(page, CF_LABEL, lambda v: v.startswith("= bis "))
                return grid, cf

            grid_a, cf_a = views(cid_a, lambda v: str(year_a) in v)
            grid_b, cf_b = views(cid_b, lambda v: NA in v)
            seen_before_c = len(requests)
            grid_c, cf_c = views(cid_c, lambda v: f"Ende {year_c}" in v or f"Ende {year_c_newer}" in v)
            requests_c = requests[seen_before_c:]
        finally:
            browser.close()

    # [INT] UX-02 (H-283, in 22a): die Stammdaten-Zeile heisst «Planungshorizont»
    # (test_h283_ux02_strategy_statement verbietet «Anlagehorizont» im Raster);
    # gleicher Wert (horizonText), nur die Beschriftung ist anders.
    # A: ein Jahr fuer beide Ansichten, gleich dem Server.
    assert f"31.12.{year_a}" in grid_a["Planungshorizont"] or f"{year_a}-12-31" in grid_a["Planungshorizont"], grid_a
    assert f"Ende {year_a}" in grid_a["Horizont-Basis"], grid_a
    cf_year = int(re.match(r"= bis (\d{4})", cf_a).group(1))
    assert cf_year == year_a and cf_a.endswith("· auto"), cf_a
    # B: derselbe Grund in beiden Ansichten, kein stilles «auto».
    assert grid_b["Planungshorizont"] == NA, grid_b
    assert grid_b["Horizont-Basis"].startswith("Anrede/Geschlecht fehlt"), grid_b
    assert cf_b.endswith("· Lebensende " + NA) and "auto" not in cf_b, cf_b
    # C: jede Projektions- und Vorschau-Abfrage (auch die erste beim Laden) mit dem aktiven Mandat.
    asked = [u for u in requests_c if f"/clients/{cid_c}/cashflow-projection" in u
             or ("life-expectancy-preview" in u and f"client_id={cid_c}" in u)]
    assert any("cashflow-projection" in u for u in asked) and any("preview" in u for u in asked), asked
    assert all(f"mandate_id={active_c}" in u for u in asked), ("\n".join(asked), active_c, newer_c)
    # C: aktives Mandat der App (nicht das juengste) in beiden Ansichten.
    assert f"Ende {year_c}" in grid_c["Horizont-Basis"], (grid_c, year_c, year_c_newer)
    assert int(re.match(r"= bis (\d{4})", cf_c).group(1)) == year_c, (cf_c, year_c, year_c_newer)
    assert not errors, errors
