"""H-283 UX-05: Risikoseite -- die Auswertung ist bei jeder Breite vollstaendig sichtbar.

Isoliertes Backend (k2-Fixture: Wegwerf-DB/HOME/APPDATA, Wegwerf-KEK, freier
Port), echte ``/app/ares.html`` in Chromium, synthetischer Kunde mit
Risikoprofil. Bei 1024 px lag die rechte Haelfte der Auswertung ("Profil
ueberschreiben", "Finaler Rahmen") ausserhalb der Inhaltsflaeche, waehrend die
Dokumentbreite exakt 1024 blieb -- ein Test auf die Gesamtbreite allein war
gruen. Geprueft wird deshalb jedes Element der Auswertung gegen die sichtbare
Inhaltsflaeche (``main.content``):

1. 1024, 1280, 1366 und 1920 px sowie Browser-Zoom (CSS-Breite = Breite/Zoom,
   devicePixelRatio = Zoom) und lange Profilbezeichnungen: kein Element rechts
   abgeschnitten, kein horizontales Scrollen der Inhaltsflaeche.
2. Reicht die Breite nicht fuer beide Karten, steht die Auswertung unter dem
   Fragebogen; der Sprunglink fuehrt per Tastatur dorthin, "Profil
   ueberschreiben" ist per Tab erreichbar und liegt danach vollstaendig und
   unverdeckt in der Inhaltsflaeche.
3. Gegenprobe: ein rechts abgeschnittenes Element laesst die Pruefung
   fehlschlagen, auch wenn die Seite nicht horizontal scrollt.
4. Keine Schriftverkleinerung (Schriftgroessen der Auswertung unveraendert).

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
# (Fensterbreite, Fensterhoehe, Zoom)
CASES = ((1024, 768, 1.0), (1280, 800, 1.0), (1366, 768, 1.0), (1920, 1080, 1.0),
         (1280, 800, 1.25), (1366, 768, 1.5), (1920, 1080, 2.0))
LONG_NAME = "Wachstumsorientiert mit ausgesprochen langer individueller Profilbezeichnung (Testwert)"

EVALUATION = """() => document.getElementById('rp-evaluation-card') || Array.prototype.find.call(
  document.querySelectorAll('#page-rp .card'), function (c) {
    var t = c.querySelector('.chd .cht'); return t && t.textContent.trim() === 'Auswertung'; })"""

# Jedes sichtbare Element der Auswertung muss innerhalb der sichtbaren
# Inhaltsflaeche (main.content ohne Rollbalken) und innerhalb der Karte liegen;
# Elemente mit eigenem Ueberlauf duerfen nicht seitlich scrollen.
CLIPPED = """() => {
  var main = document.querySelector('main.content');
  var mr = main.getBoundingClientRect();
  var visRight = mr.left + main.clientWidth, visLeft = mr.left;
  var card = (%s)();
  if (!card) return {missing: true};
  var cr = card.getBoundingClientRect();
  var out = [];
  [card].concat(Array.prototype.slice.call(card.querySelectorAll('*'))).forEach(function (el) {
    var r = el.getBoundingClientRect(), s = getComputedStyle(el);
    if (!r.width || !r.height || s.visibility === 'hidden' || s.display === 'none') return;
    var label = (el.id ? '#' + el.id : el.tagName.toLowerCase() + '.' + el.className) + ' "' +
      String(el.innerText || el.textContent || '').trim().slice(0, 30) + '"';
    if (r.right > Math.min(visRight, el === card ? visRight : cr.right) + 1 || r.left < visLeft - 1)
      out.push(label + ' right=' + r.right.toFixed(1) + ' vis=' + visRight.toFixed(1));
    else if (el !== card && s.overflowX !== 'visible' && el.scrollWidth > el.clientWidth + 1)
      out.push(label + ' scroll=' + el.scrollWidth + '>' + el.clientWidth);
  });
  return {clipped: out, mainScroll: main.scrollWidth - main.clientWidth,
    docScroll: document.documentElement.scrollWidth - window.innerWidth,
    stacked: card.getBoundingClientRect().top > document.getElementById('rp-questionnaire-card').getBoundingClientRect().top + 1};
}""" % EVALUATION

FONTS = """() => { var card = (%s)(); return Array.prototype.map.call(card.querySelectorAll('.rdl,.rval,.res-p,.res-d,button'),
  function (el) { return el.className + ':' + getComputedStyle(el).fontSize; }); }""" % EVALUATION


def _shot(page, name):
    target = os.environ.get("ARES_UX_SCREENSHOT_DIR")
    if target:
        Path(target).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(target) / name))


def _risk_page(page, server, sync_api, cid):
    _open(page, server, sync_api)
    _login(page)
    page.evaluate(CLOSE)
    page.evaluate(f"loadClientById('{cid}')")
    page.wait_for_timeout(3000)
    page.evaluate(CLOSE)
    page.evaluate("go('rp')")
    page.wait_for_timeout(2500)
    page.evaluate(CLOSE)


def _reach_override_by_keyboard(page):
    """Tastatur: Sprunglink (falls gezeigt) bzw. Auswertung, dann Tab bis "Profil ueberschreiben"."""
    jump_visible = page.locator("#rp-eval-jump").is_visible() if page.locator("#rp-eval-jump").count() else False
    if jump_visible:
        page.focus("#rp-eval-jump")
        page.keyboard.press("Enter")
        page.wait_for_timeout(300)
        assert page.evaluate("document.activeElement === (%s)()" % EVALUATION), "Sprunglink fuehrt nicht zur Auswertung"
    else:
        page.evaluate("() => { var c = (%s)(); c.setAttribute('tabindex', '-1'); c.focus(); }" % EVALUATION)
    for _ in range(40):
        page.keyboard.press("Tab")
        if page.evaluate("document.activeElement && document.activeElement.textContent.trim()") == "Profil überschreiben":
            break
    else:
        raise AssertionError("Profil überschreiben per Tab nicht erreichbar")
    page.wait_for_timeout(300)
    return page.evaluate("""() => { var b = document.activeElement, r = b.getBoundingClientRect();
      var main = document.querySelector('main.content'), m = main.getBoundingClientRect();
      var hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
      return {inside: r.left >= m.left - 1 && r.right <= m.left + main.clientWidth + 1 && r.top >= m.top - 1
                && r.bottom <= m.top + main.clientHeight + 1,
              covered: !(hit === b || b.contains(hit)), rect: [r.left, r.top, r.right, r.bottom]}; }""")


def test_ci_runs_this_ui_test_with_playwright_required():
    workflow = (BACKEND_ROOT.parent / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    job = workflow[workflow.index("\n  vitest:"):]
    assert "tests/test_livetest_h283_ux05_risk_page_width_ui.py" in job
    assert 'ARES_REQUIRE_PLAYWRIGHT: "1"' in job


def test_ux05_risk_evaluation_never_clipped(server):
    sync_api = _sync_api()
    api = _Api(server).login()
    cid, _mid = _client(api, "Rita", [_chf_depot()])
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        errors: list[str] = []
        fonts_ref = None
        try:
            for width, height, zoom in CASES:
                context = browser.new_context(viewport={"width": round(width / zoom), "height": round(height / zoom)},
                                              device_scale_factor=zoom)
                page = context.new_page()
                page.on("pageerror", lambda exc: errors.append(str(exc)))
                _risk_page(page, server, sync_api, cid)
                tag = f"{width}x{height}@{int(zoom * 100)}%"
                state = page.evaluate(CLIPPED)
                _shot(page, f"ux05_rp_{width}_{int(zoom * 100)}.png")
                assert state.get("clipped") == [] and state["mainScroll"] <= 1, (tag, state)
                fonts = page.evaluate(FONTS)
                if fonts_ref is None:
                    fonts_ref = fonts
                assert fonts == fonts_ref, (tag, fonts, fonts_ref)  # keine Schriftverkleinerung
                # Zu schmal fuer zwei Karten von je 500 px -> untereinander, Sprunglink sichtbar.
                content = page.evaluate("document.querySelector('main.content').clientWidth")
                if content < 2 * 500 + 12 + 60:
                    assert state["stacked"] and page.locator("#rp-eval-jump").is_visible(), (tag, state)
                key = _reach_override_by_keyboard(page)
                assert key["inside"] and not key["covered"], (tag, key)
                # Lange Profilbezeichnungen.
                page.evaluate("""(name) => { var c = (%s)();
                  var p = document.getElementById('res-pname'); if (p) p.textContent = name;
                  c.querySelectorAll('.rval').forEach(function (v) { v.textContent = name; }); }""" % EVALUATION,
                              LONG_NAME)
                page.wait_for_timeout(300)
                long_state = page.evaluate(CLIPPED)
                assert long_state["clipped"] == [] and long_state["mainScroll"] <= 1, (tag, "lang", long_state)
                if (width, zoom) == (1024, 1.0):
                    _shot(page, "ux05_rp_1024_lange_bezeichnung.png")
                    # Gegenprobe: abgeschnittenes Element ohne horizontales Scrollen der Seite.
                    page.evaluate("""() => { var c = (%s)(); var w = document.createElement('div');
                      w.id = 'ux05-probe-wrap'; w.style.cssText = 'overflow:hidden;width:100%%';
                      var i = document.createElement('button'); i.textContent = 'Probe';
                      i.style.cssText = 'margin-left:2000px;white-space:nowrap'; w.appendChild(i);
                      c.querySelector('.cbody').appendChild(w); }""" % EVALUATION)
                    probe = page.evaluate(CLIPPED)
                    assert probe["docScroll"] <= 0 and probe["mainScroll"] <= 1, probe
                    assert probe["clipped"], "Gegenprobe: abgeschnittenes Element nicht erkannt"
                    page.evaluate("document.getElementById('ux05-probe-wrap').remove()")
                context.close()
            assert errors == [], errors
        finally:
            browser.close()
