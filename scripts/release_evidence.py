#!/usr/bin/env python3
"""H-217 C-G1-08 (Paket SG1-C): Release-Evidenz aus dem GEBAUTEN Artefakt.

Erzeugt im Ausgabeordner:
- ``hash-manifest.json``: SHA-256 und Groesse jeder Datei des ausgelieferten
  Programmordners (win-unpacked), sortiert;
- ``sbom.cdx.json``: Stueckliste im CycloneDX-1.5-Format -- Python-Komponenten
  der Laufzeit-Huelle aus requirements.txt/-sqlcipher.txt (C-G1-13; keine
  Testwerkzeuge), npm-Komponenten aus den
  Lockdateien (Laufzeit ``required``, Build/Dev ``excluded``), Electron als
  Framework, Backend-EXE und app.asar als Dateikomponenten mit Hash;
- ``release-evidence.json``: bindet Commit-SHA, Git-Tree und die Hashes von
  Backend-EXE, app.asar, Manifest und SBOM.
``--verify`` berechnet alles neu und vergleicht (jede Byte-Aenderung ist rot).
Nur Standardbibliothek (plus PyInstaller-Archivleser fuer den Source-Map-Nachweis
der Backend-EXE); kein Netzwerk; deterministisch (Zeitstempel = Commitzeit).

H-220 / C-G1-14: ``release-evidence.json`` dokumentiert die Anzahl eigener
Source-Maps/TypeScript-Quellen je Artefaktteil (win-unpacked, app.asar,
Backend-EXE/reporting_dist); jede Zahl ungleich 0 bricht ab.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_ROOT = REPO_ROOT / "ares-backend"
FORMAT = "ares-release-evidence/1"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sha256_json(data: object) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def git(*args: str) -> str:
    return subprocess.run(["git", "-C", str(REPO_ROOT), *args], check=True, capture_output=True,
                          text=True).stdout.strip()


def hash_manifest(unpacked: Path) -> dict:
    files = []
    for path in sorted(p for p in unpacked.rglob("*") if p.is_file()):
        files.append({"path": path.relative_to(unpacked).as_posix(), "size": path.stat().st_size,
                      "sha256": sha256_file(path)})
    if not files:
        raise SystemExit(f"Kein Inhalt im Programmordner: {unpacked}")
    return {"format": FORMAT + "/manifest", "root": unpacked.name, "files": files}


_REQ_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[([^\]]*)\])?")


def _canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def runtime_requirement_roots(files: tuple[Path, ...]) -> dict[str, set[str]]:
    """Top-Level-Pakete (mit Extras) aus den Laufzeit-Requirements; -r/Optionen ignoriert."""
    roots: dict[str, set[str]] = {}
    for path in files:
        if not path.is_file():
            continue
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.split("#", 1)[0].strip()
            if not line or line.startswith("-"):
                continue
            match = _REQ_NAME.match(line)
            if match:
                extras = {e.strip().lower() for e in (match.group(2) or "").split(",") if e.strip()}
                roots.setdefault(_canonical(match.group(1)), set()).update(extras)
    return roots


def python_components(requirement_files: tuple[Path, ...] | None = None) -> list[dict]:
    """H-217 C-G1-13: nur die Laufzeit-Huelle der Requirements (inkl. transitiver
    Abhaengigkeiten und angeforderter Extras) -- Test-/Build-Werkzeuge der
    Build-Umgebung gehoeren nicht in die Stueckliste des Produkts."""
    from packaging.requirements import Requirement

    files = requirement_files or (BACKEND_ROOT / "requirements.txt", BACKEND_ROOT / "requirements-sqlcipher.txt")
    installed = {}
    for dist in importlib.metadata.distributions():
        name = str(dist.metadata.get("Name") or "").strip()
        if name:
            installed[_canonical(name)] = dist
    extras_of: dict[str, set[str]] = {}
    pending = list(runtime_requirement_roots(files).items())
    while pending:
        name, extras = pending.pop()
        if name not in installed:
            continue
        known = extras_of.get(name)
        if known is not None and extras <= known:
            continue
        known = (known or set()) | extras
        extras_of[name] = known
        for spec in installed[name].requires or []:
            req = Requirement(spec)
            envs = [{"extra": e} for e in sorted(known)] + [{"extra": ""}]
            if req.marker is None or any(req.marker.evaluate(env) for env in envs):
                pending.append((_canonical(req.name), {e.lower() for e in req.extras}))
    out = []
    for name in sorted(extras_of):
        dist = installed[name]
        display = str(dist.metadata.get("Name"))
        out.append({"type": "library", "name": display, "version": dist.version,
                    "purl": f"pkg:pypi/{name}@{dist.version}", "group": "python", "scope": "required"})
    return out


def npm_components(lockfile: Path, group: str) -> list[dict]:
    lock = json.loads(lockfile.read_text(encoding="utf-8"))
    out = []
    for key, meta in sorted((lock.get("packages") or {}).items()):
        if not key.startswith("node_modules/") or not isinstance(meta, dict) or not meta.get("version"):
            continue
        name = key.rsplit("node_modules/", 1)[1]
        component = {"type": "library", "name": name, "version": meta["version"], "group": group,
                     "purl": f"pkg:npm/{name.replace('@', '%40')}@{meta['version']}",
                     "scope": "excluded" if meta.get("dev") else "required"}
        if meta.get("integrity"):
            component["hashes"] = [{"alg": "SHA-512", "content": meta["integrity"]}]
        out.append(component)
    return out


def build_sbom(unpacked: Path, backend_exe: Path, asar: Path, commit_time: str) -> dict:
    desktop = REPO_ROOT / "ares-desktop"
    electron_version = json.loads((desktop / "node_modules" / "electron" / "package.json").read_text(encoding="utf-8"))["version"]
    app_version = json.loads((desktop / "package.json").read_text(encoding="utf-8"))["version"]
    components = [
        {"type": "framework", "name": "electron", "version": electron_version, "group": "runtime",
         "purl": f"pkg:npm/electron@{electron_version}", "scope": "required"},
        {"type": "file", "name": "resources/backend/ares-api.exe", "group": "embedded",
         "hashes": [{"alg": "SHA-256", "content": sha256_file(backend_exe)}]},
        {"type": "file", "name": "resources/app.asar", "group": "embedded",
         "hashes": [{"alg": "SHA-256", "content": sha256_file(asar)}]},
    ]
    components += python_components()
    components += npm_components(desktop / "package-lock.json", "desktop")
    components += npm_components(desktop / "frontend" / "reporting" / "package-lock.json", "reporting")
    return {
        "bomFormat": "CycloneDX", "specVersion": "1.5", "version": 1,
        "metadata": {"timestamp": commit_time,
                     "component": {"type": "application", "name": "Ares", "version": app_version}},
        "components": components,
    }


_SOURCE_SUFFIXES = (".map", ".ts", ".tsx", ".mts", ".cts")


def _own_sources(paths) -> list[str]:
    found = []
    for raw in paths:
        rel = str(raw).replace(chr(92), "/")
        if "/node_modules/" in f"/{rel}":
            continue
        if rel.lower().endswith(_SOURCE_SUFFIXES) or "reporting/src/" in rel:
            found.append(rel)
    return sorted(found)


def _asar_paths(asar: Path) -> list[str]:
    with asar.open("rb") as fh:
        head = fh.read(16)
        header = json.loads(fh.read(int.from_bytes(head[12:16], "little")).decode("utf-8"))
    paths: list[str] = []

    def walk(node: dict, prefix: str) -> None:
        for name, child in (node.get("files") or {}).items():
            if "files" in child:
                walk(child, f"{prefix}{name}/")
            else:
                paths.append(f"{prefix}{name}")

    walk(header, "")
    return paths


def backend_archive_names(backend_exe: Path) -> list[str]:
    try:
        from PyInstaller.archive.readers import CArchiveReader
    except ImportError as exc:  # fail-closed: ohne Leser kein Nachweis
        raise SystemExit(f"PyInstaller-Archivleser fehlt, Source-Map-Nachweis nicht moeglich: {exc}")
    return [str(n) for n in CArchiveReader(str(backend_exe)).toc.keys()]


def source_map_counts(unpacked: Path, asar: Path, backend_exe: Path) -> dict:
    backend_names = backend_archive_names(backend_exe)
    counts = {
        "win_unpacked": len(_own_sources(p.relative_to(unpacked).as_posix()
                                         for p in unpacked.rglob("*") if p.is_file())),
        "app_asar": len(_own_sources(_asar_paths(asar))),
        "backend_reporting_dist": len(_own_sources(n for n in backend_names
                                                   if n.replace(chr(92), "/").startswith("reporting_dist/"))),
    }
    if any(counts.values()):
        raise SystemExit(f"Source-Maps/Quelltext im Artefakt: {counts}")
    return counts


def build(unpacked: Path, backend_exe: Path, out_dir: Path) -> dict:
    asar = unpacked / "resources" / "app.asar"
    for required in (unpacked, backend_exe, asar):
        if not required.exists():
            raise SystemExit(f"Artefakt fehlt: {required}")
    head, tree = git("rev-parse", "HEAD"), git("rev-parse", "HEAD^{tree}")
    commit_time = git("show", "-s", "--format=%cI", "HEAD")
    manifest = hash_manifest(unpacked)
    sbom = build_sbom(unpacked, backend_exe, asar, commit_time)
    evidence = {
        "format": FORMAT, "head_sha": head, "tree_sha": tree, "commit_time": commit_time,
        "backend_exe_sha256": sha256_file(backend_exe), "app_asar_sha256": sha256_file(asar),
        "manifest_sha256": sha256_json(manifest), "sbom_sha256": sha256_json(sbom),
        "file_count": len(manifest["files"]),
        "source_maps": source_map_counts(unpacked, asar, backend_exe),
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, data in (("hash-manifest.json", manifest), ("sbom.cdx.json", sbom), ("release-evidence.json", evidence)):
        (out_dir / name).write_text(json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return evidence


def verify(unpacked: Path, backend_exe: Path, out_dir: Path) -> list[str]:
    stored = json.loads((out_dir / "release-evidence.json").read_text(encoding="utf-8"))
    problems = []
    if stored.get("format") != FORMAT:
        problems.append("Format der Release-Evidenz unbekannt")
    manifest = json.loads((out_dir / "hash-manifest.json").read_text(encoding="utf-8"))
    sbom = json.loads((out_dir / "sbom.cdx.json").read_text(encoding="utf-8"))
    if sha256_json(manifest) != stored.get("manifest_sha256"):
        problems.append("Hash-Manifest passt nicht zur Release-Evidenz")
    if sha256_json(sbom) != stored.get("sbom_sha256"):
        problems.append("SBOM passt nicht zur Release-Evidenz")
    fresh = hash_manifest(unpacked)
    if fresh["files"] != manifest["files"]:
        known = {f["path"]: f for f in manifest["files"]}
        now = {f["path"]: f for f in fresh["files"]}
        changed = sorted(p for p in set(known) | set(now) if known.get(p) != now.get(p))
        problems.append("Artefakt weicht vom Manifest ab: " + ", ".join(changed[:10]))
    if sha256_file(backend_exe) != stored.get("backend_exe_sha256"):
        problems.append("Backend-EXE weicht von der Release-Evidenz ab")
    if git("rev-parse", "HEAD") != stored.get("head_sha") or git("rev-parse", "HEAD^{tree}") != stored.get("tree_sha"):
        problems.append("Commit/Tree weicht von der Release-Evidenz ab")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--unpacked-dir", required=True)
    parser.add_argument("--backend-exe", required=True)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args(argv)
    unpacked, exe, out_dir = Path(args.unpacked_dir), Path(args.backend_exe), Path(args.out_dir)
    if args.verify:
        problems = verify(unpacked, exe, out_dir)
        for problem in problems:
            print(f"::error::{problem}")
        print("OK Release-Evidenz bestaetigt" if not problems else "FEHLER Release-Evidenz")
        return 1 if problems else 0
    evidence = build(unpacked, exe, out_dir)
    print(f"OK Release-Evidenz: {evidence['file_count']} Dateien, HEAD {evidence['head_sha']}, "
          f"SBOM {evidence['sbom_sha256'][:12]}, Manifest {evidence['manifest_sha256'][:12]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
