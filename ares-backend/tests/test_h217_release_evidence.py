"""H-217 C-G1-08 (SG1-C): Release-Evidenz aus dem gebauten Artefakt.

Abnahme aus H-217: SBOM enthaelt stichprobenweise eine Python-, npm-, Electron-
und eingebettete Komponente; SBOM und Hashmanifest aendern sich bei
Binaermutation; das Release-Bundle bindet exakt SHA, Tree und Artefakthash.
Das Artefakt wird hier als synthetischer Programmordner nachgebildet; den
echten Lauf belegt der Windows-Job "Packaging Smoke".
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("release_evidence", ROOT / "scripts" / "release_evidence.py")
evidence = importlib.util.module_from_spec(spec)
spec.loader.exec_module(evidence)

needs_electron = pytest.mark.skipif(
    not (ROOT / "ares-desktop" / "node_modules" / "electron" / "package.json").is_file(),
    reason="ares-desktop/node_modules nicht installiert (CI-Packaging-Job installiert sie)")


def _asar_bytes(files: list[str]) -> bytes:
    """Minimales asar (Pickle-Kopf + JSON-Header), wie electron-builder es schreibt."""
    tree: dict = {"files": {}}
    for rel in files:
        node = tree
        *dirs, name = rel.split("/")
        for d in dirs:
            node = node["files"].setdefault(d, {"files": {}})
        node["files"][name] = {"size": 0, "offset": "0"}
    header = json.dumps(tree).encode("utf-8")
    return (4).to_bytes(4, "little") + (len(header) + 8).to_bytes(4, "little")         + (len(header) + 4).to_bytes(4, "little") + len(header).to_bytes(4, "little") + header


BACKEND_NAMES = ["reporting_dist/index.html", "reporting_dist/assets/index-abc.js"]


@pytest.fixture(autouse=True)
def _backend_archive(monkeypatch):
    # Der echte PyInstaller-Leser laeuft im Windows-Job "Packaging Smoke".
    monkeypatch.setattr(evidence, "backend_archive_names", lambda _exe: list(BACKEND_NAMES))


def _artifact(tmp_path: Path, asar_files: list[str] | None = None) -> tuple[Path, Path]:
    unpacked = tmp_path / "win-unpacked"
    (unpacked / "resources" / "backend").mkdir(parents=True)
    (unpacked / "Ares.exe").write_bytes(b"MZ-shell-synthetisch")
    (unpacked / "resources" / "app.asar").write_bytes(
        _asar_bytes(asar_files or ["main.js", "frontend/ares.html", "frontend/reporting/dist/assets/index-abc.js",
                                   "node_modules/dritt/lib.js.map"]))
    exe = unpacked / "resources" / "backend" / "ares-api.exe"
    exe.write_bytes(b"MZ-backend-synthetisch")
    return unpacked, exe


@needs_electron
def test_sbom_contains_python_npm_electron_and_embedded_components(tmp_path):
    unpacked, exe = _artifact(tmp_path)
    evidence.build(unpacked, exe, tmp_path / "out")
    sbom = json.loads((tmp_path / "out" / "sbom.cdx.json").read_text(encoding="utf-8"))
    assert sbom["bomFormat"] == "CycloneDX" and sbom["specVersion"] == "1.5"
    by_group = {}
    for component in sbom["components"]:
        by_group.setdefault(component["group"], []).append(component)
    assert any(c["name"].lower() == "sqlalchemy" for c in by_group["python"])
    assert any(c["name"] == "electron-updater" and c["scope"] == "required" for c in by_group["desktop"])
    assert any(c["name"] == "react" and c["scope"] == "required" for c in by_group["reporting"])
    assert any(c["name"] == "vite" and c["scope"] == "excluded" for c in by_group["reporting"])
    assert by_group["runtime"][0]["name"] == "electron" and by_group["runtime"][0]["version"].split(".")[0].isdigit()
    embedded = {c["name"] for c in by_group["embedded"]}
    assert embedded == {"resources/backend/ares-api.exe", "resources/app.asar"}


@needs_electron
def test_bundle_binds_sha_tree_and_artifact_and_verify_detects_binary_mutation(tmp_path):
    unpacked, exe = _artifact(tmp_path)
    out = tmp_path / "out"
    bundle = evidence.build(unpacked, exe, out)
    head = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    tree = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD^{tree}"], capture_output=True, text=True).stdout.strip()
    assert (bundle["head_sha"], bundle["tree_sha"]) == (head, tree)
    assert bundle["backend_exe_sha256"] == evidence.sha256_file(exe)
    assert evidence.verify(unpacked, exe, out) == []
    before = (bundle["manifest_sha256"], bundle["sbom_sha256"])
    exe.write_bytes(b"MZ-backend-manipuliert")
    problems = evidence.verify(unpacked, exe, out)
    assert any("Manifest" in p for p in problems) and any("Backend-EXE" in p for p in problems)
    rebuilt = evidence.build(unpacked, exe, tmp_path / "out2")
    assert rebuilt["manifest_sha256"] != before[0] and rebuilt["sbom_sha256"] != before[1]


@needs_electron
def test_tampered_evidence_files_are_detected(tmp_path):
    unpacked, exe = _artifact(tmp_path)
    out = tmp_path / "out"
    evidence.build(unpacked, exe, out)
    sbom_path = out / "sbom.cdx.json"
    sbom = json.loads(sbom_path.read_text(encoding="utf-8"))
    sbom["components"] = sbom["components"][1:]
    sbom_path.write_text(json.dumps(sbom), encoding="utf-8")
    assert any("SBOM" in p for p in evidence.verify(unpacked, exe, out))


def test_workflow_builds_and_verifies_release_evidence_after_the_smoke():
    text = (ROOT / ".github" / "workflows" / "packaging_smoke.yml").read_text(encoding="utf-8")
    build = text.index("python scripts/release_evidence.py")
    assert text.index("python scripts/packaging_smoke.py") < build
    assert "--verify" in text[build:]
    assert "release-evidence/" in text


def test_c_g1_13_sbom_python_part_is_runtime_closure_without_test_tools():
    """Testwerkzeuge der Build-Umgebung (pytest, httpx, ...) erscheinen nicht in der
    Stueckliste; transitive Laufzeit-Abhaengigkeiten und Extras schon."""
    comps = evidence.python_components()
    names = {c["name"].lower() for c in comps}
    assert {"sqlalchemy", "fastapi", "starlette", "numpy"} <= names
    assert not names & {"pytest", "pytest-xdist", "httpx", "pypdf", "time-machine", "execnet"}
    assert all(c["scope"] == "required" for c in comps)


def test_requirement_roots_parse_extras_and_ignore_includes(tmp_path):
    req = tmp_path / "r.txt"
    req.write_text("-r other.txt\n# Kommentar\nuvicorn[standard]==0.30.6\nPyJWT[crypto]==2.15.1  # x\n", encoding="utf-8")
    assert evidence.runtime_requirement_roots((req,)) == {"uvicorn": {"standard"}, "pyjwt": {"crypto"}}


# ── H-220 / C-G1-14: Source-Map-Anzahl je Artefaktteil, 0 Pflicht ────────────

def test_evidence_documents_zero_source_maps_per_artifact_part(tmp_path):
    unpacked, exe = _artifact(tmp_path)
    counts = evidence.source_map_counts(unpacked, unpacked / "resources" / "app.asar", exe)
    assert counts == {"win_unpacked": 0, "app_asar": 0, "backend_reporting_dist": 0}  # Dritt-Map in node_modules zaehlt nicht


@pytest.mark.parametrize("part", ["asar", "unpacked", "backend", "source"])
def test_any_own_source_map_or_source_file_fails_closed(tmp_path, monkeypatch, part):
    asar_files = None
    if part == "asar":
        asar_files = ["main.js", "frontend/reporting/dist/assets/index-abc.js.map"]
    unpacked, exe = _artifact(tmp_path, asar_files)
    if part == "unpacked":
        (unpacked / "resources" / "index-abc.js.map").write_text("{}", encoding="utf-8")
    if part == "backend":
        monkeypatch.setattr(evidence, "backend_archive_names",
                            lambda _exe: BACKEND_NAMES + ["reporting_dist/assets/index-abc.js.map"])
    if part == "source":
        monkeypatch.setattr(evidence, "backend_archive_names",
                            lambda _exe: BACKEND_NAMES + ["reporting_dist/src/main.tsx"])
    with pytest.raises(SystemExit, match="Source-Maps"):
        evidence.source_map_counts(unpacked, unpacked / "resources" / "app.asar", exe)
