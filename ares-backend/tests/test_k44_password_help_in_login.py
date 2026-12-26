"""K-44 / UX-03: "Passwort vergessen?" oeffnet eine Ansicht IN der Anmeldung.

Vorher oeffnete ``openResetRequest`` den Standarddialog ``#m-reset``
(``.overlay``, Ebene 500) hinter der Anmeldung (``#login-overlay``, Ebene
9999). Statische Gegenprobe zum Browser-Test
``test_livetest_k44_password_help_ui.py``: die Hilfe ist ein eigenes Modul,
haengt sich neben ``#login-panel`` in dieselbe Karte, hebt keine Dialoge an
und behaelt die neutrale Antwort.
"""
from __future__ import annotations

import re
from pathlib import Path

DESKTOP = Path(__file__).resolve().parents[2] / "ares-desktop"
FRONTEND = DESKTOP / "frontend"
MODULE = FRONTEND / "login-password-help.js"
GENERIC = "Falls ein Konto existiert, wurde eine Reset-Anleitung an die hinterlegte E-Mail gesendet."


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _function_body(src: str, name: str) -> str:
    start = src.index("function " + name + "(")
    nxt = re.search(r"\n(?:async\s+)?function\s", src[start + 1:])
    return src[start:start + 1 + nxt.start()] if nxt else src[start:]


def test_link_no_longer_opens_dialog_behind_login():
    body = _function_body(_read(FRONTEND / "ares-main-07.js"), "openResetRequest")
    assert "m-reset" not in body and "om(" not in body
    assert "AresLoginPasswordHelp" in body


def test_dialog_layers_are_not_raised_globally():
    css = _read(FRONTEND / "ares.css")
    assert ".overlay{position:fixed;inset:0;background:rgba(9,17,31,0.55);display:none;align-items:center;justify-content:center;z-index:500;}" in css


def test_module_builds_view_inside_login_card_without_html_sinks():
    src = _read(MODULE)
    assert "innerHTML" not in src and "insertAdjacentHTML" not in src
    assert "login.parentNode.insertBefore(panel, login.nextSibling)" in src
    assert "z-index" not in src  # keine neue Ebene: gleiche Karte wie die Anmeldung
    assert "label.setAttribute('for', FIELD_ID)" in src
    assert "'Zurück zur Anmeldung'" in src


def test_keyboard_focus_and_empty_input_contract():
    src = _read(MODULE)
    assert "ev.key === 'Escape'" in src and "ev.key !== 'Tab'" in src
    assert "if (field) field.focus();" in src  # Fokus ins erste Feld
    assert "target.focus()" in src  # zurueck zum ausloesenden Link
    assert "var EMPTY = 'Bitte Benutzername oder E-Mail eingeben.';" in src
    assert "aria-invalid" in src


def test_request_stays_neutral_and_single():
    src = _read(MODULE)
    assert src.count("API.post('/auth/password-reset/request', payload)") == 1
    assert f"var GENERIC = '{GENERIC}';" in src
    assert "if (busy) return;" in src  # Doppel-Enter erzeugt keine zweite Anfrage


def test_module_is_loaded_and_packaged():
    loader = _read(FRONTEND / "desktop-api.js")
    assert loader.count("script.src = './login-password-help.js';") == 1
    assert '"frontend/login-password-help.js"' in _read(DESKTOP / "package.json")
