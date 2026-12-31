"""D1-6 (H-328 P0-2a): NAV-Import eigener Fonds im echten Browser (zwei Personen).

Isoliertes Backend (Wegwerf-DB/HOME/KEK, freier Port), echte App
``/app/ares.html``, echter Login, echte Klicks:

1. Person A (Admin) erfasst eine Anteilsklasse (Obligationen, CHF, taeglich)
   und laedt in Administration > NAV-Historie eigener Fonds eine CSV mit
   Fehlern: der Probelauf zeigt je Zeile den Grund im Klartext (kein Code),
   nichts ist gespeichert.
2. A reicht die echte, oeffentlich publizierte Reihe der Fixture ein (217
   Bewertungstage): Status «wartet auf zweite Person», A sieht kein
   «Freigeben», die Reihe ist noch leer.
3. Person B gibt im eigenen Browser frei (zweistufig): 217 Werte geschrieben,
   eingereicht von A, freigegeben von B.
4. A ersetzt die Reihe mit anderer Herkunft (Modus «ersetzen»), B gibt frei:
   Pruefspur ``REPLACE`` mit beiden Personen.

Bildschirmfotos nach ``ARES_LIVETEST_SHOTS`` (wenn gesetzt).
Pflichtlauf im CI-Job «Frontend Reporting Tests».
"""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

import pytest

from tests.test_livetest_b5g_dual_control_ui import _second_admin
from tests.test_livetest_k2_kernkette_ui import CLOSE, PWD, USER, _open, _sync_api
from tests.test_livetest_kern_integration_r2 import _backend

BACKEND = Path(__file__).resolve().parents[1]
FIXTURE = BACKEND / "tests" / "fixtures" / "nav" / "public_bond_fund_chf_p_2022.json"
B_USER, B_PWD2 = "b5g.zweite", "B5g-Zweite-Neu-2026!y"
ISIN = "CH9990001115"
HEADER = "date;nav;distribution;ex_date;jump_reason\n"


@pytest.fixture(scope="module")
def server():
    _sync_api()
    with _backend(frozen=False) as srv:
        yield srv


def test_ci_runs_this_ui_test_with_playwright_required():
    workflow = (BACKEND.parent / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    job = workflow[workflow.index("\n  vitest:"):]
    assert "tests/test_livetest_d1_6_nav_import_ui.py" in job
    assert 'ARES_REQUIRE_PLAYWRIGHT: "1"' in job


def _csv_real() -> str:
    rows = json.loads(FIXTURE.read_text(encoding="utf-8"))["rows"]
    return HEADER + "".join(f"{r['date']};{r['close']};{r.get('dividend', '')};;\n" for r in rows)


def _shot(page, name):
    target = os.environ.get("ARES_LIVETEST_SHOTS")
    if target:
        Path(target).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(target) / f"{name}.png"), full_page=False)


def _login(page, base, sync_api, user, pwd):
    _open(page, base, sync_api)
    page.fill("#login-username", user)
    page.fill("#login-password", pwd)
    page.evaluate("document.getElementById('btn-login-submit').click()")
    page.wait_for_function(f"() => typeof currentUser !== 'undefined' && !!currentUser && currentUser.username === '{user}'",
                           timeout=30000)
    page.wait_for_timeout(1500)
    page.evaluate(CLOSE)
    page.evaluate("openAdminModal()")
    page.wait_for_selector("#asec-nav-import", state="attached", timeout=15000)
    page.evaluate("document.getElementById('asec-nav-import').click()")
    page.wait_for_selector("#nav-form", timeout=15000)


def _fill(page, csv_text, *, source="Fondsleitung, NAV-Mitteilung", mode="auto"):
    page.fill("#nav-form [name='isin']", ISIN)
    page.fill("#nav-form [name='currency']", "CHF")
    page.select_option("#nav-form [name='nav_frequency']", "daily")
    page.select_option("#nav-form [name='return_basis']", "PR")
    page.select_option("#nav-form [name='distributions_complete']", "true")  # H-352 P2-3
    page.fill("#nav-form [name='source']", source)
    page.select_option("#nav-form [name='calendar']", "XSWX")
    page.fill("#nav-form [name='reference']", "Fondsvertrag § 16 Ziff. 1")
    page.fill("#nav-form [name='valid_from']", "01.01.2020")  # H-352: Text TT.MM.JJJJ
    page.select_option("#nav-form [name='mode']", mode)
    page.set_input_files("#nav-form [name='file']", files=[{"name": "nav.csv", "mimeType": "text/csv",
                                                             "buffer": csv_text.encode("utf-8")}])


def _points(server):
    with sqlite3.connect(server["db"]) as conn:
        return conn.execute("SELECT COUNT(*), MIN(source), MIN(submitted_by), MIN(approved_by) "
                            "FROM fund_nav_points").fetchone()


def _approve_in_browser(page, errors, *, keyboard=False):
    page.wait_for_selector("#nav-imports", timeout=15000)
    if keyboard:  # H-352: per Tastatur; der Fokus bleibt in der Maske
        page.locator("#nav-imports button", has_text="Freigeben").focus()
        page.keyboard.press("Enter")
        page.wait_for_function(
            "() => /bestätigen und freigeben/.test((document.activeElement || {}).textContent || '')", timeout=5000)
        page.keyboard.press("Enter")
    else:
        page.locator("#nav-imports button", has_text="Freigeben").click()
        page.wait_for_function(
            "() => [...document.querySelectorAll('#nav-imports button')].some(b => /bestätigen und freigeben/.test(b.textContent))",
            timeout=5000)
        page.locator("#nav-imports button", has_text="bestätigen und freigeben").click()
    page.wait_for_function("() => /Freigegeben/.test(document.getElementById('nav-message').textContent)",
                           timeout=30000)
    if keyboard:
        page.wait_for_function("() => document.activeElement && document.activeElement.id === 'nav-message'",
                               timeout=5000)
    page.wait_for_function("() => /geschrieben/.test((document.querySelector('#nav-imports') || {}).innerText || '')",
                           timeout=15000)
    assert errors == [], errors


def test_dry_run_errors_submit_approve_and_replace(server):
    sync_api = _sync_api()
    api, _ = _second_admin(server)
    st, product = api("POST", "/products", {
        "product_name": "Hausfonds Obligationen CHF (fiktiv)", "product_type": "Fonds",
        "asset_class": "Obligationen", "currency": "CHF", "isin": ISIN, "nav_frequency": "daily",
        "suitability_profile_from": 1, "suitability_profile_to": 10})
    assert st == 201, product
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1400, "height": 1000})
            errors: list[str] = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            _login(page, server["base"], sync_api, USER, PWD)

            # H-352 UI: Raster, deutscher Dateiknopf, Datum als Text TT.MM.JJJJ
            assert page.inner_text("#nav-file-button") == "Datei wählen"
            assert page.inner_text("#nav-file-name") == "Keine Datei gewählt"
            assert page.locator("#nav-form input[type='date']").count() == 0
            assert page.get_attribute("#nav-form [name='valid_from']", "placeholder") == "TT.MM.JJJJ"
            gap = page.evaluate("""() => { const i = document.querySelector("#nav-form [name='isin']");
                const l = document.querySelector('label[for="' + i.id + '"]');
                return i.getBoundingClientRect().left - l.getBoundingClientRect().right; }""")
            assert gap >= 8, gap
            page.wait_for_timeout(800)  # Einblenden der Administration abwarten
            _shot(page, "h352_01_maske")

            # A1184b P2-B: Dropdowns tragen genau die Bezeichnungen aus customer_terms
            from core.customer_terms import NAV_BASIS_LABELS, NAV_COMPLETE_OPTIONS
            options = page.evaluate("""n => [...document.querySelectorAll('#nav-form [name="' + n + '"] option')]
                .map(o => [o.value, o.textContent])""", "return_basis")
            assert options == [["PR", NAV_BASIS_LABELS["PR"]], ["TR", NAV_BASIS_LABELS["TR"]]], options
            complete = page.evaluate("""() => [...document.querySelectorAll('#nav-form [name="distributions_complete"] option')]
                .map(o => [o.value, o.textContent])""")
            assert complete == [list(o) for o in NAV_COMPLETE_OPTIONS], complete

            # A1184b P2-A: PR + «vollstaendig = ja» ohne Ausschuettung wird mit Hinweis abgelehnt
            _fill(page, HEADER + "2022-03-07;71.69;;;\n2022-03-08;71.70;;;\n")
            page.click("#nav-dry-run")
            page.wait_for_selector("#nav-report-issues", timeout=15000)
            hint = page.inner_text("#nav-report")
            assert NAV_BASIS_LABELS["TR"] in hint and "Ausschüttungen erfassen" in hint, hint
            assert "NAV_" not in hint and "Probelauf mit Fehlern" in page.inner_text("#nav-message")
            _shot(page, "a1184b_01_ja_ohne_ausschuettung")
            assert _points(server)[0] == 0
            page.fill("#nav-form [name='valid_from']", "31.02.2020")
            page.click("#nav-dry-run")
            page.wait_for_function("() => /TT.MM.JJJJ/.test(document.getElementById('nav-message').textContent)",
                                   timeout=5000)

            # 1. Probelauf mit Fehlern: Grund je Zeile im Klartext, nichts gespeichert
            bad = HEADER + "2022-03-07;71.69;;;\n2022-03-08;1'000.00;;;\n2022-03-10;71.50;;;\n2022-03-12;71.40;;;\n"
            _fill(page, bad)
            page.click("#nav-dry-run")
            page.wait_for_selector("#nav-report-issues", timeout=15000)
            table = page.inner_text("#nav-report-issues")
            assert "Dezimalformat mit Punkt" in table
            assert "Lücke vor dem 10.03.2022" in table
            assert "12.03.2022 ist laut Bewertungskalender" in table
            assert "NAV_" not in table and "NAV_" not in page.inner_text("#nav-report")
            assert "Probelauf mit Fehlern" in page.inner_text("#nav-message")
            assert page.inner_text("#nav-file-name") == "nav.csv"
            summary = page.inner_text("#nav-report-summary")
            assert "neu " not in summary and "4 Zeilen geprüft" in summary  # H-352: keine Wirkung bei Fehlern
            cells = page.evaluate("""() => [...document.querySelectorAll('#nav-report-issues th, #nav-report-issues td')]
                .map(c => [getComputedStyle(c).textAlign, parseFloat(getComputedStyle(c).paddingLeft)])""")
            assert all(a in ("left", "start") and p >= 8 for a, p in cells), cells
            _shot(page, "d1_6_01_probelauf_fehler")
            assert _points(server)[0] == 0

            # 2. echte Reihe einreichen: wartet auf zweite Person
            _fill(page, _csv_real())
            page.click("#nav-dry-run")
            page.wait_for_function("() => /Probelauf ohne Fehler/.test(document.getElementById('nav-message').textContent)",
                                   timeout=15000)
            assert "217 Zeilen; neu 217" in page.inner_text("#nav-report-summary")
            page.click("#nav-submit")
            page.wait_for_function("() => /wartet auf die Freigabe/.test(document.getElementById('nav-message').textContent)",
                                   timeout=15000)
            row = page.inner_text("#nav-imports")
            assert "wartet auf zweite Person" in row and "Zurückziehen" in row and "Freigeben" not in row
            # H-352: breite Tabellen ragen nicht ueber den Rand der Maske
            wide = page.evaluate("""() => { const p = document.getElementById('sec-nav-import');
                const r = p.getBoundingClientRect().right;
                return [p.scrollWidth, p.clientWidth, [...p.querySelectorAll('*')]
                  .filter(e => e.getBoundingClientRect().right > r + 1)
                  .map(e => e.tagName + '#' + e.id + '.' + e.className + ' ' + Math.round(e.getBoundingClientRect().right - r)).slice(0, 12)]; }""")
            assert wide[0] <= wide[1] + 1, wide
            _shot(page, "d1_6_02_eingereicht")
            assert _points(server)[0] == 0
            assert errors == [], errors

            # 3. zweite Person gibt frei
            second = browser.new_context(viewport={"width": 1400, "height": 1000}).new_page()
            second.on("pageerror", lambda exc: errors.append(str(exc)))
            _login(second, server["base"], sync_api, B_USER, B_PWD2)
            _approve_in_browser(second, errors, keyboard=True)
            count, source, submitted, approved = _points(server)
            assert count == 217 and source == "Fondsleitung, NAV-Mitteilung" and submitted != approved
            second.wait_for_selector("#nav-series", timeout=15000)
            series = second.inner_text("#nav-series")
            # Codex H-356: Basis und Gesamtrendite der Reihenliste aus customer_terms (/terms)
            from core.customer_terms import NAV_BASIS_LABELS, NAV_TOTAL_RETURN_ADMISSIBLE
            assert ISIN in series and "07.03.2022" in series and "12.01.2023" in series
            assert NAV_TOTAL_RETURN_ADMISSIBLE in series and NAV_BASIS_LABELS["PR"] in series
            _shot(second, "d1_6_03_freigegeben")

            # 4. Ersetzen mit anderer Herkunft, Freigabe durch B, Pruefspur REPLACE
            page.evaluate("document.getElementById('asec-nav-import').click()")
            page.wait_for_selector("#nav-form", timeout=15000)
            _fill(page, _csv_real(), source="Depotbank, Tagesbericht", mode="replace")
            page.click("#nav-dry-run")
            page.wait_for_function("() => /Probelauf ohne Fehler/.test(document.getElementById('nav-message').textContent)",
                                   timeout=15000)
            assert "Wirkung: ersetzen" in page.inner_text("#nav-report-summary")
            page.click("#nav-submit")
            page.wait_for_function("() => /wartet auf die Freigabe/.test(document.getElementById('nav-message').textContent)",
                                   timeout=15000)
            second.evaluate("document.getElementById('asec-nav-import').click()")
            second.wait_for_selector("#nav-form", timeout=15000)
            _approve_in_browser(second, errors)
            _shot(second, "d1_6_04_ersetzt")
            assert _points(server)[1] == "Depotbank, Tagesbericht"
            with sqlite3.connect(server["db"]) as conn:
                audit = conn.execute("SELECT action, new_value FROM audit_log WHERE table_name = 'fund_nav_series' "
                                     "ORDER BY sequence").fetchall()
            assert [a for a, _ in audit] == ["APPROVE", "REPLACE"]
            assert "eingereicht von" in audit[1][1] and "freigegeben von" in audit[1][1]
            assert errors == [], errors
        finally:
            browser.close()
