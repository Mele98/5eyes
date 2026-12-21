"""H-292 (Owner-Befund/-Entscheid 21.12.): Test-Kennzeichen am Logo statt Streifen.

Der fruehere Streifen ``#phase0-banner`` («SYNTHETIC / TEST DATA ONLY», fest
oben ueber die volle Breite, z-index 99998) lag ueber Kopfzeile und Schritten.
Er ist entfernt; an seine Stelle tritt ein kleines Kennzeichen «TEST» direkt
beim Logo («Ares / Advisory OS»), Tooltip «Testumgebung – nur künstliche
Testdaten». Bedingung unveraendert: ``allow_real_client_data=false``.

Isoliertes Backend mit ``ALLOW_REAL_CLIENT_DATA=false``, echte App
``/app/ares.html`` im echten Browser:

* das Kennzeichen ist sichtbar, liegt im Logo-Feld und ueberschneidet weder
  Schrittleiste noch Kopfzeilen-Knoepfe; der Streifen existiert nicht mehr;
* das Layout ist identisch mit dem Fall ohne Kennzeichen (Kopfzeile top=0,
  Arbeitsflaeche direkt darunter) -- nichts verschoben, nichts ueberdeckt,
  auch nicht bei offenem Modal;
* Gegenprobe (``allow_real_client_data`` true): Kennzeichen verborgen.

``phase0-badge.css`` ist ein eigenstaendiges Modul (STANDALONE_FRONTEND_MODULES).
Pflichtlauf im CI-Job «Frontend Reporting Tests». Screenshots optional nach
``ARES_H292_SCREENSHOT_DIR``.
"""
from __future__ import annotations

import contextlib
import json
import os
import urllib.request
from pathlib import Path

import pytest

from tests.monolith_source import read_monolith_bundle
from tests.test_livetest_k2_kernkette_ui import CLOSE, _Api, _login, _open, _sync_api
from tests.test_livetest_kern_integration_r2 import _backend

BACKEND = Path(__file__).resolve().parents[1]
FRONTEND = BACKEND.parent / "ares-desktop" / "frontend"
HINT = "Testumgebung – nur künstliche Testdaten"

MEASURE = """() => {
  const rect = s => { const el = document.querySelector(s); if (!el) return null;
    const r = el.getBoundingClientRect(); return {top: r.top, bottom: r.bottom, left: r.left, right: r.right,
    w: r.width, h: r.height, display: getComputedStyle(el).display}; };
  const fixedTop = [...document.querySelectorAll('body *')].filter(el => {
    const cs = getComputedStyle(el); const r = el.getBoundingClientRect();
    return cs.position === 'fixed' && cs.display !== 'none' && r.top <= 0 && r.height > 0 && r.width > 0
      && el.id !== 'intro-screen' && !el.classList.contains('topbar') && !el.classList.contains('overlay')
      && el.id !== 'login-overlay';
  }).map(el => el.id || el.className);
  const badge = document.getElementById('phase0-badge');
  return {badge: rect('#phase0-badge'), logo: rect('.topbar .logo'), tnav: rect('.tnav'), tr: rect('.topbar .tr'),
          topbar: rect('.topbar'), layout: rect('.layout'), sidebar: rect('.layout > .sidebar'),
          heading: rect('.page.active .ph-t') || rect('#page-sd .ph-t'), vh: innerHeight,
          stripe: !!document.getElementById('phase0-banner'), fixedTop: fixedTop,
          on: document.documentElement.classList.contains('phase0-test-on'),
          text: badge ? badge.textContent.trim() : null, title: badge ? badge.title : null,
          aria: badge ? badge.getAttribute('aria-label') : null};
}"""


@pytest.fixture(scope="module")
def server():
    _sync_api()
    with contextlib.ExitStack() as stack:
        with pytest.MonkeyPatch.context() as mp:
            mp.setenv("ALLOW_REAL_CLIENT_DATA", "false")
            srv = stack.enter_context(_backend(frozen=False))
        with urllib.request.urlopen(srv["base"] + "/", timeout=60) as resp:
            assert json.loads(resp.read())["allow_real_client_data"] is False
        _Api(srv["base"]).login()  # Ersteinrichtung des Testkontos
        yield srv


def _shot(page, name):
    target = os.environ.get("ARES_H292_SCREENSHOT_DIR")
    if target:
        Path(target).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(target) / name))


def _intersects(a, b):
    return a["left"] < b["right"] - 0.5 and a["right"] > b["left"] + 0.5 and a["top"] < b["bottom"] - 0.5 \
        and a["bottom"] > b["top"] + 0.5


def _run(server, real_data_allowed: bool, shots: str):
    """Login, Stammdaten, Einnahmen/Ausgaben/Ziele, Modal; liefert die Messungen."""
    sync_api = _sync_api()
    base = server["base"]

    def health(route):
        resp = route.fetch()
        body = resp.json()
        body["allow_real_client_data"] = True
        route.fulfill(response=resp, body=json.dumps(body))

    out = {}
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            if real_data_allowed:
                page.route(base + "/", health)
            _open(page, base, sync_api)
            page.locator("#login-username").wait_for(state="visible", timeout=30000)
            if not real_data_allowed:
                page.wait_for_function("() => document.documentElement.classList.contains('phase0-test-on')",
                                       timeout=15000)
            else:
                page.wait_for_timeout(1500)
            out["login"] = page.evaluate(MEASURE)
            _shot(page, f"{shots}-01-anmeldung.png")
            _login(page)
            page.wait_for_function("() => typeof currentUser !== 'undefined' && !!currentUser", timeout=30000)
            page.wait_for_timeout(1500)
            page.evaluate(CLOSE)
            for nr, step in enumerate(("sd", "cf"), start=2):
                page.evaluate(f"go('{step}')")
                page.wait_for_timeout(700)
                page.evaluate(CLOSE)
                out[step] = page.evaluate(MEASURE)
                _shot(page, f"{shots}-0{nr}-{step}.png")
            page.evaluate("om('m-nc')")
            page.wait_for_selector("#m-nc.open", timeout=10000)
            out["modal"] = page.evaluate(MEASURE)
            out["modal_rect"] = page.evaluate("() => { const r = document.querySelector('#m-nc .modal')"
                                              ".getBoundingClientRect(); return [r.top, r.left, r.width]; }")
            _shot(page, f"{shots}-04-modal.png")
            assert errors == [], errors
        finally:
            browser.close()
    return out


@pytest.fixture(scope="module")
def with_badge(server):
    return _run(server, real_data_allowed=False, shots="mit-kennzeichen")


@pytest.fixture(scope="module")
def without_badge(server):
    return _run(server, real_data_allowed=True, shots="ohne-kennzeichen")


def test_ci_runs_this_ui_test_with_playwright_required():
    workflow = (BACKEND.parent / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    job = workflow[workflow.index("\n  vitest:"):]
    assert "tests/test_livetest_h292_phase0_badge_ui.py" in job
    assert 'ARES_REQUIRE_PLAYWRIGHT: "1"' in job


def test_stylesheet_module_is_linked_packaged_and_stripe_removed():
    html = read_monolith_bundle()
    assert '<link rel="stylesheet" href="./phase0-badge.css">' in html
    assert 'id="phase0-banner"' not in html and "SYNTHETIC" not in html
    assert f'<span id="phase0-badge" hidden role="note" title="{HINT}" aria-label="{HINT}">TEST</span>' in html
    assert '"frontend/phase0-badge.css"' in (BACKEND.parent / "ares-desktop" / "package.json").read_text(encoding="utf-8")
    main02 = (FRONTEND / "ares-main-02.js").read_text(encoding="utf-8")
    assert "paddingTop" not in main02 and "phase0-banner" not in main02


def test_badge_visible_at_logo_and_covers_nothing(with_badge):
    for where, m in with_badge.items():
        if where == "modal_rect":
            continue
        assert m["on"] and not m["stripe"], (where, m)
        assert m["fixedTop"] == [], (where, m["fixedTop"])  # kein fester Streifen oben mehr
        b = m["badge"]
        assert b["display"] == "inline-block" and b["w"] > 0 and b["h"] > 0, (where, b)
        assert m["text"] == "TEST" and m["title"] == HINT and m["aria"] == HINT, (where, m)
        logo = m["logo"]
        assert logo["left"] <= b["left"] and b["right"] <= logo["right"], (where, b, logo)
        assert logo["top"] <= b["top"] and b["bottom"] <= logo["bottom"], (where, b, logo)
        assert not _intersects(b, m["tnav"]) and not _intersects(b, m["tr"]), (where, b, m["tnav"], m["tr"])
        assert b["h"] <= 16, (where, b)  # kompakt


def test_badge_moves_nothing(with_badge, without_badge):
    for where in ("login", "sd", "cf", "modal"):
        a, b = with_badge[where], without_badge[where]
        for key in ("topbar", "tnav", "tr", "layout", "sidebar", "heading"):
            assert a[key] == b[key], (where, key, a[key], b[key])
        assert a["topbar"]["top"] == 0, a["topbar"]
    assert with_badge["modal_rect"] == without_badge["modal_rect"]


def test_without_flag_badge_hidden(without_badge):
    for where, m in without_badge.items():
        if where == "modal_rect":
            continue
        assert not m["on"] and not m["stripe"], (where, m)
        assert m["badge"]["display"] == "none" and m["badge"]["w"] == 0, (where, m["badge"])
