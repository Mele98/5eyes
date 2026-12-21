"""K-09 (Kaeuferpruefung H-282, Teil Version): EINE Produktversion.

Befund: das Backend meldete 1.3.0 (``config.py``, OpenAPI), die Desktop-App,
die EXE-Dateieigenschaften und der Installer 0.4.0 (``package.json``) -- je
nach Startart zeigte dasselbe Produkt zwei Versionen.

Quelle der Wahrheit ist ``ares-desktop/package.json`` (``version``): daraus
entstehen Installer-Name, Electron-``app.getVersion()``, die in die EXE
eingebettete Build-Kennung (``ares_build_info.json``) und die Windows-
Dateieigenschaften. Jede weitere Angabe ist eine Kopie und muss gleich lauten
-- dieser Test nennt bei Abweichung jede Stelle mit ihrem Wert.

Nicht Teil dieses Tests: Code-Signierung und Release-Weg (K-09 Rest).
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parent
DESKTOP = REPO_ROOT / "ares-desktop"
REPORTING = DESKTOP / "frontend" / "reporting"
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(-[a-z0-9.]+)?$")
SOURCE_OF_TRUTH = "ares-desktop/package.json"


def _json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def version_declarations() -> dict[str, str]:
    """Jede Stelle im Repository, die die Produktversion nennt."""
    from config import Settings

    config_source = (BACKEND_ROOT / "config.py").read_text(encoding="utf-8")
    # Dasselbe Muster liest scripts/release-tag.ps1.
    literal = re.findall(r"app_version:\s*str\s*=\s*'([^']+)'", config_source)
    assert len(literal) == 1, "config.py muss app_version genau einmal als Literal fuehren"
    desktop_lock = _json(DESKTOP / "package-lock.json")
    reporting_lock = _json(REPORTING / "package-lock.json")
    return {
        SOURCE_OF_TRUTH: _json(DESKTOP / "package.json")["version"],
        "ares-desktop/package-lock.json": desktop_lock["version"],
        "ares-desktop/package-lock.json packages['']": desktop_lock["packages"][""]["version"],
        "ares-desktop/frontend/reporting/package.json": _json(REPORTING / "package.json")["version"],
        "ares-desktop/frontend/reporting/package-lock.json": reporting_lock["version"],
        "ares-desktop/frontend/reporting/package-lock.json packages['']": reporting_lock["packages"][""]["version"],
        "ares-backend/config.py app_version (Literal)": literal[0],
        "ares-backend/config.py Settings.app_version (Default)": Settings.model_fields["app_version"].default,
        "api/openapi.json info.version": _json(REPO_ROOT / "api" / "openapi.json")["info"]["version"],
    }


def test_all_version_declarations_agree():
    declared = version_declarations()
    source = declared[SOURCE_OF_TRUTH]
    assert SEMVER_RE.match(source), f"{SOURCE_OF_TRUTH}: '{source}' ist kein gueltiges Semver"
    deviating = {place: value for place, value in declared.items() if value != source}
    assert not deviating, (
        f"Produktversion laut {SOURCE_OF_TRUTH}: {source}. Abweichende Angaben "
        f"(auf {source} setzen): {deviating}"
    )


def test_exe_metadata_and_build_info_derive_from_the_source_of_truth():
    """EXE-Dateieigenschaften und eingebettete Build-Kennung haben keine
    eigene Versionsangabe -- sie lesen package.json beim Build."""
    script = (DESKTOP / "scripts" / "build-backend.js").read_text(encoding="utf-8")
    assert "path.join(projectRoot, 'ares-desktop', 'package.json')" in script
    assert "version: desktopPackage.version," in script
    for prop in ("FileVersion", "ProductVersion"):
        assert f"StringStruct('{prop}', '${{buildInfo.version}}')" in script
    # Kein fest eingetragenes Semver im Build-Skript.
    code = "\n".join(line.split("//", 1)[0] for line in script.splitlines())
    assert not re.findall(r"['\"]\d+\.\d+\.\d+['\"]", code)


def test_installer_name_uses_the_package_version():
    build = _json(DESKTOP / "package.json")["build"]
    names = [value for value in _walk_strings(build) if "artifactName" in value[0]]
    assert names, "artifactName fehlt in der Installer-Konfiguration"
    for _, name in names:
        assert "${version}" in name
        assert not re.search(r"\d+\.\d+\.\d+", name)


def _walk_strings(node, trail: str = ""):
    if isinstance(node, dict):
        for key, value in node.items():
            yield from _walk_strings(value, f"{trail}.{key}")
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from _walk_strings(value, f"{trail}[{index}]")
    elif isinstance(node, str):
        yield trail, node


def test_backend_reports_the_same_version_with_and_without_build_info(tmp_path, monkeypatch):
    """Quellbetrieb (ohne Build-Kennung) und gepackte EXE (mit Build-Kennung
    aus package.json) melden dieselbe Version."""
    import config

    declared = version_declarations()
    source = declared[SOURCE_OF_TRUTH]
    default = config.Settings.model_fields["app_version"].default
    monkeypatch.setattr(config, "build_info", lambda: None)
    assert config.effective_version(default) == source
    monkeypatch.setattr(config, "build_info", lambda: {"product": "Ares", "version": source, "git_sha": "a" * 40})
    assert config.effective_version(default) == source


def test_release_doc_names_one_source_of_truth():
    text = (REPO_ROOT / "docs" / "RELEASE_TAGS.md").read_text(encoding="utf-8")
    assert "Quelle der Wahrheit" in text and "`ares-desktop/package.json`" in text
    assert "test_k09_single_version_source.py" in text
    # Die frueher dokumentierte Drift ist kein Soll-Zustand mehr.
    assert "Source-of-Truth Backend" not in text
