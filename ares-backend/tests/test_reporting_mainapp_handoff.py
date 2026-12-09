"""Uebergabe von der Ares-Hauptapp an die Reporting-/Editor-App.

H-218 C-G1-14 (SG1-F, P1) hat den frueheren Vertrag UMGEDREHT: Vorher verlangte
diese Datei einen Access-Token im URL-Fragment (``#token=``), den Electron an
den Systembrowser weitergab und die Reporting-App in ``sessionStorage`` legte.
Jetzt gilt (statisch geprueft, kein npm noetig):

1. Kein Access-/Refresh-Token in einer URL, einem Startargument oder einem
   Browser-Speicher der Reporting-App; kein Fragment-Handoff mehr.
2. Desktop: abgeschottetes Ares-Fenster, Anfragen nur ueber die gepruefte
   Main-Prozess-Bruecke (ares-desktop/reporting-bridge.js, eigener Node-Test).
3. Browser-Betrieb: Token nur ueber den origin-gebundenen BroadcastChannel, eine
   Antwort je Klick, nur im Speicher (src/api/session.ts, frontend/subapp-handoff.js).
"""
from __future__ import annotations

import re
from pathlib import Path

from tests.brand_digest_support import assert_no_legacy_brand  # noqa: E402
from tests.monolith_source import read_monolith_bundle  # H3/I-04: inkl. ausgelagerter Teile

DESKTOP_ROOT = Path(__file__).resolve().parents[2] / "ares-desktop"
REPORTING_ROOT = DESKTOP_ROOT / "frontend" / "reporting"
REPORTING_SRC = REPORTING_ROOT / "src"
SUBAPP_HANDOFF = DESKTOP_ROOT / "frontend" / "subapp-handoff.js"
OPENERS = ("openReportingApp", "openGoalsEditor", "openCashflowEditor", "openMandateEditor",
           "openCrmEditor", "openCrmEditorForClient", "openWealthInflowEditor")


def _read_reporting(rel: str) -> str:
    path = REPORTING_ROOT / rel
    assert path.exists(), f"Datei fehlt: {rel}"
    return path.read_text(encoding="utf-8")


def _read_mainapp() -> str:
    return read_monolith_bundle()


def _reporting_sources() -> dict[str, str]:
    return {p.relative_to(REPORTING_SRC).as_posix(): p.read_text(encoding="utf-8")
            for p in REPORTING_SRC.rglob("*") if p.suffix in (".ts", ".tsx")
            and ".test." not in p.name and "generated" not in p.parts}


# ---------------------------------------------------------------------------
# 1. Kein Token in URL oder Browser-Speicher (umgedrehter Vertrag)
# ---------------------------------------------------------------------------

def test_no_url_token_builder_anywhere():
    sources = {"ares.html": _read_mainapp(), "subapp-handoff.js": SUBAPP_HANDOFF.read_text(encoding="utf-8")}
    sources.update({f"desktop/{p.name}": p.read_text(encoding="utf-8") for p in DESKTOP_ROOT.glob("*.js")})
    sources.update(_reporting_sources())
    for name, text in sources.items():
        assert "#token=" not in text and "'#token'" not in text, name
        assert "access_token=" not in text, name


def test_reporting_has_no_fragment_handoff_and_no_token_storage():
    assert not (REPORTING_SRC / "api" / "handoff.ts").exists()
    assert not (REPORTING_SRC / "api" / "tokenKey.ts").exists()
    for name, text in _reporting_sources().items():
        assert "ares.token" not in text, name
        assert not re.search(r"location\.hash", text), name
        assert "getAuthToken" not in text, name
    session = _read_reporting("src/api/session.ts")
    assert "sessionStorage" not in session.split("*/", 1)[1] and "localStorage" not in session.split("*/", 1)[1]


def test_main_tsx_installs_desktop_transport_before_render():
    content = _read_reporting("src/main.tsx")
    install = content.index("installDesktopTransport()")
    render = content.index("ReactDOM.createRoot(")
    assert install < render
    assert "consumeHandoffFromUrlFragment" not in content


def test_resolve_reporting_url_carries_no_token_and_openers_use_subapp_helper():
    html = _read_mainapp()
    helper_start = html.find("async function resolveReportingAppUrl(")
    helper = html[helper_start:html.find("\n}\n", helper_start)]
    for forbidden in ("token", "getAuthToken", "sessionStorage"):
        assert forbidden not in helper, forbidden
    assert "window.open(url, '_blank', 'noopener')" not in html
    for opener in OPENERS:
        start = html.find(f"async function {opener}()")
        assert start > 0, opener
        body = html[start:html.find("\n}\n", start)]
        assert "resolveReportingAppUrl" in body and "aresOpenSubApp(url);" in body, opener


def test_browser_handoff_one_answer_per_click_noopener_never_in_desktop():
    """Browser-Betrieb: 'noopener' (keine sessionStorage-Kopie samt Refresh-Token in den
    neuen Tab), Antwort ueber den origin-gebundenen BroadcastChannel, genau eine Antwort
    je Klick (Einmalwert im Fensternamen) innerhalb von 30 s, nie im Desktop."""
    text = SUBAPP_HANDOFF.read_text(encoding="utf-8")
    assert "window.open(url, PREFIX + value, 'noopener');" in text
    assert "window.crypto.getRandomValues(bytes)" in text
    assert "new window.BroadcastChannel(CHANNEL)" in text
    on_request = text[text.index("function onRequest"):text.index("function nonce")]
    assert on_request.index("isDesktop()") < on_request.index("channel.postMessage")
    assert "p.nonce === data.nonce" in on_request and "if (!match) return;" in on_request
    assert "pending.filter(function (p) { return p !== match; })" in on_request
    assert "var WINDOW_MS = 30000;" in text
    assert "refresh" not in text.lower().split("*/", 1)[1]
    session = _read_reporting("src/api/session.ts")
    assert "data.nonce !== nonce" in session and "window.name = '';" in session
    loader = (DESKTOP_ROOT / "frontend" / "desktop-api.js").read_text(encoding="utf-8")
    assert loader.count("script.src = './subapp-handoff.js';") == 1


# ---------------------------------------------------------------------------
# 3. Hauptapp-Side — Button + Funktion in ares.html
# ---------------------------------------------------------------------------

def test_mainapp_has_advisory_report_button_in_portfolio_header():
    """Neuer Button `btn-po-advisory-report` MUSS in der Portfolio-Header-
    Hauptbuttonreihe (`ph-r`) stehen, NICHT versteckt im ⋯-Menü.

    Sprint U-P22.7 (2026-05-25): Button aus ph-more-menu nach ph-r
    verschoben, damit Berater ihn sofort sehen + 1-Klick öffnen können.
    Statisch verifiziert über Adjazenz zum sichtbaren `btn-po-pdf`-Button.
    """
    html = _read_mainapp()
    assert 'id="btn-po-advisory-report"' in html
    assert 'onclick="openReportingApp()' in html
    # Button muss in der sichtbaren Hauptreihe (`ph-r`) sein, NICHT
    # im versteckten `ph-more-menu`. Test: Adjazenz zum sichtbaren
    # PDF-Button (der ebenfalls direkt in ph-r steht).
    pdf_idx = html.find('id="btn-po-pdf"')
    advisory_idx = html.find('id="btn-po-advisory-report"')
    assert pdf_idx > 0 and advisory_idx > 0
    assert abs(advisory_idx - pdf_idx) < 500, (
        "Advisory-Report-Button MUSS in der sichtbaren Header-Reihe (ph-r) stehen, "
        "nicht im versteckten ph-more-menu"
    )


def test_mainapp_open_reporting_app_function_handles_missing_mandate():
    """openReportingApp() MUSS bei fehlendem Mandat sauber abbrechen
    (kein crash, klare Fehler-Meldung)."""
    html = _read_mainapp()
    func_start = html.find("async function openReportingApp()")
    assert func_start > 0
    func_block = html[func_start:func_start + 2000]
    assert "getActiveMandateId" in func_block
    assert "Bitte zuerst ein Mandat" in func_block


def test_resolve_reporting_app_url_does_not_reference_window_api():
    """Bugfix A3-Pilot (2026-08-17): `API` ist ein top-level `const API = {...}`
    (siehe ares.html, ca. Zeile 5000) — NICHT an `window` gehaengt. Ein
    `window.API`-Check ist daher immer `undefined` und der Zweig greift nie,
    wodurch resolveReportingAppUrl() IMMER auf den hartcodierten
    127.0.0.1:8000-Fallback zurueckfiel, selbst wenn das Backend auf einem
    anderen Host/Port lief. Betroffen: Advisory-Report- und
    Risikoprofil-Editor-Buttons.

    Regressionstest: helper MUSS die bare `API`-Bindung referenzieren (wie
    an den anderen Call-Sites im File, z.B. `await API.baseUrl()` bei
    openProfilingEditor), NICHT `window.API`.
    """
    html = _read_mainapp()
    helper_start = html.find("async function resolveReportingAppUrl(")
    assert helper_start > 0, "resolveReportingAppUrl() fehlt"
    helper_end = html.find("\n}\n", helper_start)
    helper_block = html[helper_start:helper_end]

    assert "window.API" not in helper_block, (
        "window.API ist immer undefined (API ist ein top-level const, nicht "
        "an window gehaengt) -- der Backend-URL-Fallback wuerde sonst "
        "silently IMMER greifen"
    )
    assert "API.baseUrl" in helper_block, (
        "resolveReportingAppUrl() muss die echte Backend-URL ueber die "
        "bare API-Bindung (API.baseUrl()) aufloesen"
    )


# ---------------------------------------------------------------------------
# 4. Branding-Compliance bleibt
# ---------------------------------------------------------------------------

def test_new_handoff_files_no_third_party_brands():
    for rel, content in (("src/api/session.ts", _read_reporting("src/api/session.ts")),
                         ("src/api/desktopTransport.ts", _read_reporting("src/api/desktopTransport.ts")),
                         ("subapp-handoff.js", SUBAPP_HANDOFF.read_text(encoding="utf-8"))):
        lowered = content.lower()
        for name in ("ubs", "pictet", "julius bär", "julius baer", "swiss life", "ppc metrics"):
            assert name not in lowered, rel
        assert_no_legacy_brand(lowered, rel)
