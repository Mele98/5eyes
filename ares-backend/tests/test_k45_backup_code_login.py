"""K-45 / UX-04: Ersatzcode bei der Anmeldung, Feldreihenfolge der 2FA-Einrichtung.

Statische Gegenprobe zum Browser-Test ``test_livetest_k45_backup_code_login_ui.py``.
Vorher nahm ``#login-totp`` (ares.html) nur sechs Zeichen an, die Ersatzcodes
aus ``generate_recovery_codes`` haben elf; das Passwortfeld der Einrichtung
stand zwischen Code-Beschriftung und Codefeld; die otpauth-Adresse stand im
Klartext.
"""
from __future__ import annotations

import re
from pathlib import Path

from services.account_recovery import generate_recovery_codes
from tests.monolith_source import read_monolith_bundle

DESKTOP = Path(__file__).resolve().parents[2] / "ares-desktop"
FRONTEND = DESKTOP / "frontend"
MODULE = FRONTEND / "twofa-login-backup.js"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_backup_field_length_matches_server_format():
    codes, _blob = generate_recovery_codes()
    lengths = {len(c) for c in codes}
    assert lengths == {11}
    assert all(re.fullmatch(r"[0-9a-f]{5}-[0-9a-f]{5}", c) for c in codes)
    src = _read(MODULE)
    assert "var BACKUP_LENGTH = 11;" in src
    assert "f.maxLength = BACKUP_LENGTH;" in src


def test_normal_six_digit_field_unchanged():
    html = read_monolith_bundle()
    assert 'id="login-totp" type="text" inputmode="numeric" autocomplete="one-time-code" maxlength="6"' in html
    src = _read(MODULE)
    assert "f.maxLength = normal.maxLength;" in src  # Rueckweg stellt den Ausgangszustand her


def test_switch_and_label_association():
    src = _read(MODULE)
    assert "'Ersatzcode verwenden'" in src and "'Code aus der App verwenden'" in src
    assert "p.label.setAttribute('for', 'login-totp');" in src
    assert "innerHTML" not in src and "insertAdjacentHTML" not in src


def test_setup_password_and_code_are_units():
    src = _read(FRONTEND / "twofa-reauth.js")
    assert "labelEl.setAttribute('for', input.id);" in src
    assert src.index("parent.insertBefore(pwUnit, anchor);") < src.index("parent.insertBefore(codeUnit, anchor);")
    # alter Fehler: Passwort direkt vor dem Codefeld (hinter dessen Label) eingefuegt
    assert "code.parentNode.insertBefore(input, code);" not in src


def test_setup_uri_not_shown_and_manual_setup_collapsed():
    src = _read(FRONTEND / "ares-main-03.js")
    body = src[src.index("function render2faSetup("):src.index("function render2faEnabled(")]
    assert "otpauth:" not in body and "escapeHtml(uri)" not in body
    assert '<details id="m-2fa-manual"' in body and "Manuell einrichten" in body


def test_module_is_loaded_and_packaged():
    loader = _read(FRONTEND / "desktop-api.js")
    assert loader.count("script.src = './twofa-login-backup.js';") == 1
    assert '"frontend/twofa-login-backup.js"' in _read(DESKTOP / "package.json")
