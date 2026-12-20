"""E-1 (H-284): die Deinstallation laesst keine Installer-Kopie im Benutzerprofil.

Befund (Auditbericht E-1 bis E-3 vom 14.12.2026, Installer aus dem Gesamtstand
still installiert und deinstalliert): der NSIS-Installer von electron-builder
kopiert sich bei jeder Installation nach
``%LOCALAPPDATA%\\ares-desktop-updater\\installer.exe`` (227 MB). Die
Deinstallation entfernte Programm, Verknuepfungen und Registrierung, liess
diesen Ordner aber liegen -- ausserhalb von Installations- und Datenordner und
nirgends dokumentiert.

Die Wirkung selbst ist nur am gebauten Installer pruefbar (im PR belegt); hier
wird der Vertrag der Quellen gehalten, damit er nicht still verloren geht.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DESKTOP = ROOT / "ares-desktop"
PACKAGE = json.loads((DESKTOP / "package.json").read_text(encoding="utf-8"))
BUILD = PACKAGE["build"]


def _include_file() -> Path:
    """electron-builder bindet ``installer.nsh`` aus dem buildResources-Ordner
    automatisch ein, sofern ``nsis.include`` nichts anderes nennt."""
    explicit = BUILD["nsis"].get("include")
    if explicit:
        return DESKTOP / explicit
    return DESKTOP / BUILD["directories"]["buildResources"] / "installer.nsh"


def _macro_body(name: str) -> str:
    text = _include_file().read_text(encoding="utf-8")
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith(";"))
    match = re.search(rf"!macro\s+{name}\b(.*?)!macroend", code, flags=re.S)
    assert match, f"Makro {name} fehlt in {_include_file().name}"
    return match.group(1)


def test_uninstall_removes_the_installer_copy_of_this_package():
    body = _macro_body("customUnInstall")
    assert 'RMDir /r "$LOCALAPPDATA\\${APP_PACKAGE_NAME}-updater"' in body
    # electron-builder nennt den Ordner <package.json name>-updater.
    assert PACKAGE["name"] == "ares-desktop"


def test_installer_copy_survives_an_update():
    """Beim Update ruft der neue Installer den alten Uninstaller auf (``--updated``);
    der Vorrat darf dann nicht verschwinden."""
    body = _macro_body("customUnInstall")
    guard = body.index("${ifNot} ${isUpdated}")
    assert guard < body.index("RMDir /r")
    assert body.rstrip().endswith("${endif}")


def test_uninstall_macro_never_touches_customer_data():
    body = _macro_body("customUnInstall")
    removals = re.findall(r"(?:RMDir|Delete)\b[^\n]*", body)
    assert removals == ['RMDir /r "$LOCALAPPDATA\\${APP_PACKAGE_NAME}-updater"']
    assert "$APPDATA" not in body.replace("$LOCALAPPDATA", "") and "$PROFILE" not in body
    assert BUILD["nsis"]["deleteAppDataOnUninstall"] is False


def test_what_remains_after_uninstall_is_documented():
    text = (DESKTOP / "PACKAGING.md").read_text(encoding="utf-8")
    section = text.split("## Deinstallation", 1)[1].split("\n## ", 1)[0]
    for expected in ("%LOCALAPPDATA%\\ares-desktop-updater", "%USERPROFILE%\\ares", "%APPDATA%\\Ares",
                     "**bleibt**", "Schlüsselablagen"):
        assert expected in section, expected
