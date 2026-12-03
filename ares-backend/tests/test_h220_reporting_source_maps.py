"""H-220 / C-G1-14: der Reporting-Asset-Mount liefert nie eine Source-Map aus.

Verteidigung in der Tiefe hinter vite.config.ts (sourcemap: false),
release-check.js und build-backend.js: selbst wenn eine ``*.map`` im
eingebetteten dist liegt, antwortet der Mount 404 -- auch fuer Windows-
Schreibweisen, die auf dieselbe Datei aufloesen (Gross-/Kleinschreibung,
abschliessender Punkt, alternativer Datenstrom).
"""
from __future__ import annotations

import sys
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import main  # noqa: E402


def _client(tmp_path: Path) -> TestClient:
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "index-abc.js").write_text("export const a = 1;", encoding="utf-8")
    (assets / "index-abc.js.map").write_text('{"version":3,"sourcesContent":["geheim"]}', encoding="utf-8")
    app = FastAPI()
    app.mount("/reporting/assets", main._NoSourceMapStaticFiles(directory=str(assets)), name="t")
    return TestClient(app)


def test_asset_is_served_but_every_map_spelling_is_404(tmp_path):
    client = _client(tmp_path)
    assert client.get("/reporting/assets/index-abc.js").status_code == 200  # Positivkontrolle
    for probe in ("index-abc.js.map", "INDEX-ABC.JS.MAP", "index-abc.js.map.", "index-abc.js.map%20",
                  "index-abc.js.map::$DATA", "unbekannt.js.map"):
        response = client.get(f"/reporting/assets/{probe}")
        assert response.status_code == 404, probe
        assert "geheim" not in response.text


def test_negative_control_plain_static_files_would_serve_the_map(tmp_path):
    """Gegenprobe: ohne die Sperre lieferte der bisherige Mount die Map aus."""
    from fastapi.staticfiles import StaticFiles

    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "index-abc.js.map").write_text('{"sourcesContent":["geheim"]}', encoding="utf-8")
    app = FastAPI()
    app.mount("/reporting/assets", StaticFiles(directory=str(assets)), name="t")
    assert TestClient(app).get("/reporting/assets/index-abc.js.map").status_code == 200


def test_reporting_mount_uses_the_map_denying_static_files():
    text = (BACKEND_ROOT / "main.py").read_text(encoding="utf-8")
    assert '_NoSourceMapStaticFiles(directory=str(_REPORTING_DIST / "assets"))' in text
    assert text.count('StaticFiles(directory=str(_REPORTING_DIST / "assets"))') == 1  # nur der gesperrte Mount
