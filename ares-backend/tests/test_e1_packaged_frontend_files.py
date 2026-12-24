"""E-1 (H-284): jedes Frontend-Modul der Classic-Oberflaeche liegt im Desktop-Paket.

Befund (installierte EXE aus dem Gesamtstand, Auditbericht E-1 bis E-3 vom
14.12.2026): ``frontend/desktop-api.js`` laedt ``./session-security.js`` zur
Laufzeit nach (H-224: Leerlauf-Sperre nach 30 Minuten, Lesekonten senden keine
Schreibaufrufe, Zwischenablage mit Geheimnissen nach 60 s leeren). Die Datei
stand nicht in ``build.files`` von ``ares-desktop/package.json`` und fehlte
deshalb in jedem ``app.asar``: die installierte App meldete nur
``net::ERR_FILE_NOT_FOUND`` in der Konsole und lief ohne diesen Schutz. Der
Packaging-Smoke pruefte ausschliesslich die Referenzen in ``ares.html``.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DESKTOP = ROOT / "ares-desktop"
FRONTEND = DESKTOP / "frontend"

spec = importlib.util.spec_from_file_location("packaging_smoke_e1", ROOT / "scripts" / "packaging_smoke.py")
smoke = importlib.util.module_from_spec(spec)
spec.loader.exec_module(smoke)

# Dateien direkt unter frontend/, die bewusst NICHT ausgeliefert werden.
# Leer: jede neue Ausnahme braucht hier einen Eintrag mit Begruendung.
NOT_SHIPPED: dict[str, str] = {}


def _build_files() -> set[str]:
    package = json.loads((DESKTOP / "package.json").read_text(encoding="utf-8"))
    return set(package["build"]["files"])


def test_every_dynamically_loaded_frontend_module_is_packaged():
    refs = smoke.dynamic_frontend_script_refs(FRONTEND)
    # Positivkontrolle: der Fund selbst und ein lange ausgeliefertes Modul werden erkannt.
    assert {"session-security.js", "role-ui.js"} <= refs
    missing = sorted(ref for ref in refs if f"frontend/{ref}" not in _build_files())
    assert missing == [], f"nachgeladen, aber nicht in build.files: {missing}"


def test_every_top_level_frontend_file_is_packaged_or_listed_as_not_shipped():
    listed = _build_files()
    on_disk = sorted(p.name for p in FRONTEND.iterdir() if p.is_file() and p.suffix in (".js", ".css", ".html"))
    assert on_disk, "frontend/ ist leer (Pfad pruefen)"
    missing = [name for name in on_disk if f"frontend/{name}" not in listed and name not in NOT_SHIPPED]
    assert missing == [], f"im Quellbaum, aber nicht im Paket: {missing}"
    assert all((FRONTEND / name).is_file() for name in NOT_SHIPPED)


def _packed_without(monkeypatch, *absent: str) -> None:
    packed = {entry for entry in _build_files() if not entry.endswith(("/**", "/**/*"))}
    html_refs = {f"frontend/{p.relative_to(FRONTEND).as_posix()}" for p in FRONTEND.rglob("*") if p.is_file()}
    monkeypatch.setattr(smoke, "_asar_file_paths", lambda _asar: (packed | html_refs) - set(absent))


def test_smoke_is_green_when_every_module_is_in_the_archive(monkeypatch):
    _packed_without(monkeypatch)
    smoke.check_asar_frontend_resources(Path("app.asar"))


def test_smoke_turns_red_when_a_dynamically_loaded_module_is_missing_from_the_archive(monkeypatch):
    _packed_without(monkeypatch, "frontend/session-security.js")
    with pytest.raises(smoke.SmokeError, match="session-security.js"):
        smoke.check_asar_frontend_resources(Path("app.asar"))
