#!/usr/bin/env python
"""K-16: Drittkomponenten-Inventar und THIRD_PARTY_NOTICES.md fuer Ares.

Was ausgeliefert wird (Quelle der Wahrheit sind die Lockdateien im Repo):

* Desktop-EXE (PyInstaller): ``ares-backend/requirements-release.lock`` plus
  ``requirements-sqlcipher.txt``;
* Server-Image: ``ares-backend/requirements-server.lock``;
* Desktop-Shell: Produktiv-Abhaengigkeiten aus ``ares-desktop/package-lock.json``
  und das Electron-Paket selbst;
* Reporting-Oberflaeche (im Bundle eingebettet): Produktiv-Abhaengigkeiten aus
  ``ares-desktop/frontend/reporting/package-lock.json``;
* eingecheckte Fremddateien (Chart-Bibliothek, Schriften, Laenderumrisse) und
  die Python-Laufzeit.

Drei Schritte, bewusst getrennt:

``collect``  (Netz, nur bei Abhaengigkeits-Aenderungen) laedt GENAU die in den
             Lockdateien per Hash gebundenen Artefakte (PyPI-Wheels fuer
             Windows x64 und Linux x86_64, npm-Tarballs), prueft den Hash und
             liest Lizenzangabe und Lizenzdateien aus dem Artefakt selbst.
             Nichts wird geraten: ohne ``License-Expression`` zaehlt nur, was
             der Lizenztext belegt (``identify_license_text``). Ergebnis:
             ``scripts/third_party/inventory.json`` + ``license_texts.json``.
``render``   (ohne Netz, deterministisch) erzeugt daraus
             ``ares-backend/THIRD_PARTY_NOTICES.md``.
``check``    (ohne Netz) prueft Vollstaendigkeit gegen die Lockdateien, die
             Lizenz-Positivliste und dass die Hinweisdatei aktuell ist
             (``tests/test_k16_third_party_notices.py`` ruft dieselben Funktionen).

``lgpl-export --dest DIR`` kopiert die LGPL-Pakete der Desktop-EXE aus der
Build-Umgebung als ersetzbare Dateien (siehe ``docs/compliance/
drittlizenzen-und-lgpl.md``); ``ares-desktop/scripts/build-backend.js`` ruft das auf.

Nur Standardbibliothek (``collect`` braucht zusaetzlich ``packaging``).
"""
from __future__ import annotations

import argparse
import ast
import base64
import hashlib
import io
import json
import re
import shutil
import sys
import tarfile
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
BACKEND = REPO / "ares-backend"
DESKTOP = REPO / "ares-desktop"
DATA_DIR = REPO / "scripts" / "third_party"
INVENTORY = DATA_DIR / "inventory.json"
TEXTS = DATA_DIR / "license_texts.json"
PYTHON_LICENSE = DATA_DIR / "python-3.12-LICENSE.txt"  # CPython v3.12.10, Doc/license.rst
GPL3_TEXT = DATA_DIR / "GPL-3.0.txt"  # Bezugstext der LGPL-3.0 (gnu.org/licenses/gpl-3.0.txt)
NOTICES = BACKEND / "THIRD_PARTY_NOTICES.md"
# Liefernachweis nativer Dateien (Codex H-287): jede .pyd/.dll/.exe (Windows) bzw. .so
# (Linux) der per Hash gebundenen Wheels mit Pruefsumme, dazu die gepruefte Zuordnung
# zu Bibliothek, Lizenz und mitgeliefertem Lizenztext.
NATIVE_FILES = DATA_DIR / "native_files.json"
NATIVE_ATTRIBUTION = DATA_DIR / "native_attribution.json"
NATIVE_PATTERNS = {"windows": re.compile(r"(?i)\.(pyd|dll|exe)$"), "linux": re.compile(r"\.so(\.[0-9]+)*$")}
# Lizenzdokument der Python-Laufzeit des Builds (Desktop): wird beim Build unveraendert
# aus der Build-Umgebung neben die EXE kopiert (``runtime-license``).
RUNTIME_LICENSE_NAME = "LICENSE.python.txt"

PYTHON_LOCKS = (
    # (Datei, Lieferumfang)
    ("requirements-release.lock", "desktop"),
    ("requirements-sqlcipher.txt", "desktop"),
    ("requirements-server.lock", "server"),
)
NPM_LOCKS = (
    (DESKTOP / "package-lock.json", "desktop-shell"),
    (DESKTOP / "frontend" / "reporting" / "package-lock.json", "reporting"),
)
# Entwicklungsabhaengigkeit laut package.json, aber Laufzeit der Desktop-App.
NPM_SHIPPED_DEV = {"desktop-shell": ("electron",)}
# Eingecheckte Fremddatei (ares-desktop/frontend/vendor/chart.min.js); der
# Dateikopf nennt Paket und Version, collect vergleicht den Inhalt mit dem Tarball.
VENDORED_NPM = (
    {"name": "chart.js", "version": "4.4.1", "vendored_file": "ares-desktop/frontend/vendor/chart.min.js",
     "tarball_member": "package/dist/chart.umd.js"},
)

SCOPE_LABELS = {
    "desktop": "Desktop-EXE",
    "server": "Server-Image",
    "desktop-shell": "Desktop-Shell",
    "reporting": "Reporting-Oberfläche",
    "vendored": "eingecheckte Datei (Oberfläche)",
}

# --- Lizenz-Positivliste -------------------------------------------------------
# Freizuegige Lizenzen: Weitergabe mit Urheber- und Lizenzhinweis genuegt.
PERMISSIVE = frozenset({
    "MIT", "MIT-0", "MIT-CMU", "BSD-2-Clause", "BSD-3-Clause", "0BSD", "ISC", "Apache-2.0",
    "PSF-2.0", "Python-2.0", "Unlicense", "Zlib", "CC0-1.0", "BlueOak-1.0.0", "OFL-1.1",
    "Beerware", "BSD-3-Clause-Open-MPI",
    # passlib 1.7.4, Abschnitte "DES" und "Wordsets" seiner Lizenzdatei (kein SPDX-Kuerzel):
    # freie Nutzung mit Urheberhinweis bzw. Namensnennung; der Text steht im Anhang.
    "LicenseRef-passlib-UnixCrypt", "LicenseRef-passlib-EFF-Wordsets",
})
# Schwaches Copyleft auf Dateiebene: unveraendert weitergegeben, Quelle genannt.
FILE_COPYLEFT = frozenset({"MPL-2.0"})
# LGPL: nur zulaessig, wenn das Paket als ersetzbare Datei ausgeliefert wird
# (Desktop: Ordner ``lgpl`` neben der EXE; Server: site-packages im Image).
LGPL = frozenset({"LGPL-2.1-only", "LGPL-2.1-or-later", "LGPL-3.0-only", "LGPL-3.0-or-later"})
# Starkes Copyleft nur mit ausdruecklicher Ausnahme und nur fuer das genannte Paket.
ALLOWED_EXCEPTIONS = {
    # Der PyInstaller-Bootloader steckt in jeder EXE; die Bootloader-Ausnahme
    # erlaubt die Weitergabe gebuendelter Programme unter beliebiger Lizenz.
    ("pypi", "pyinstaller"): "GPL-2.0-or-later WITH Bootloader-exception",
    # Hooks (GPL) sind Build-Skripte und gelangen nicht in die EXE; eingebettet
    # werden nur die Laufzeit-Hooks, die laut Lizenzdatei unter Apache-2.0 stehen.
    ("pypi", "pyinstaller-hooks-contrib"): "GPL-2.0-or-later AND Apache-2.0",
}
EXCEPTION_NOTES = {
    ("pypi", "pyinstaller"): "Build-Werkzeug. In der EXE steckt nur der Bootloader; die Bootloader-Ausnahme der "
                             "Lizenz erlaubt dessen Weitergabe ohne Copyleft-Wirkung auf Ares.",
    ("pypi", "pyinstaller-hooks-contrib"): "Build-Werkzeug. Die Hooks (GPL-2.0-or-later) laufen nur beim Bauen und "
                                           "werden nicht ausgeliefert; eingebettet werden höchstens Laufzeit-Hooks, "
                                           "die laut Lizenzdatei unter Apache-2.0 stehen.",
}
# Mitgelieferte Laufzeitbibliotheken in Binaerpaketen (Abschnitte "Name:/Files:/License:"
# der Lizenzdatei). Die GCC-Laufzeitausnahme erlaubt die Weitergabe ohne Copyleft-Wirkung.
BUNDLED_ALLOWED_WITH = frozenset({"GPL-3.0-or-later WITH GCC-exception-3.1"})
# Zusammengesetzte Lizenzdateien (Hauptlizenz plus Texte eingebauter Bestandteile) ohne
# License-Expression: von Hand gelesene Einordnung, an die Version gebunden. Eine neue
# Version braucht eine neue Zeile (collect bricht sonst mit UNKNOWN ab -> Test rot).
REVIEWED_COMPOSITE = {
    ("pypi", "scipy", "1.18.0"): "BSD-3-Clause",
    ("pypi", "passlib", "1.7.4"): "BSD-3-Clause AND Beerware AND ISC AND LicenseRef-passlib-UnixCrypt "
                                  "AND LicenseRef-passlib-EFF-Wordsets",
    ("pypi", "pyinstaller-hooks-contrib", "2026.9"): "GPL-2.0-or-later AND Apache-2.0",
}
# Pakete ohne Lizenzdatei im Artefakt: Lizenz und Urheber stehen nur in package.json.
NO_LICENSE_FILE = {
    ("npm", "lazy-val"): "Das Paket enthält keine Lizenzdatei; Lizenz und Urheber laut package.json.",
    ("npm", "victory-vendor"): "Das Paket enthält für den eigenen Anteil keine Lizenzdatei (Lizenz und Urheber "
                               "laut package.json); die Lizenzdateien der enthaltenen d3-Module sind aufgeführt.",
}
EXCEPTION_TEXT_MARKERS = {
    ("pypi", "pyinstaller"): (r"GNU General Public License", r"Bootloader Exception",
                              r"unlimited permission to link or embed compiled bootloader",
                              r"distribute those combinations without any restriction"),
}
# Lizenztexte, die (L)GPL erwaehnen, obwohl die Paketlizenz freizuegig ist
# (mitgelieferte Laufzeitbibliotheken, Wahl-Lizenzen). Jeder Treffer braucht
# hier eine gepruefte Einordnung; ein neues Paket mit solchem Text faellt im Test.
_PSF_NOTE = "Der Lizenztext (Python-Lizenzgeschichte) erwähnt die GPL nur als Verträglichkeitshinweis."
_OPENBLAS_NOTE = (
    "Binärpaket mit OpenBLAS. Windows: die GCC-Laufzeitbibliothek ist statisch in der OpenBLAS-DLL enthalten "
    "(GPL-3.0-or-later WITH GCC-exception-3.1; die Ausnahme erlaubt die Weitergabe). Linux: libgfortran (gleiche "
    "Ausnahme) und libquadmath (LGPL-2.1-or-later) liegen als eigene, ersetzbare Dateien im Ordner "
    "{libs} des Server-Images.")
COPYLEFT_TEXT_REVIEW: dict[tuple[str, str], str] = {
    ("pypi", "numpy"): _OPENBLAS_NOTE.format(libs="numpy.libs"),
    ("pypi", "scipy"): _OPENBLAS_NOTE.format(libs="scipy.libs"),
    ("pypi", "pillow"): "Binärpaket mit Bildbibliotheken. FreeType steht wahlweise unter der FreeType-Lizenz (FTL) "
                        "oder GPLv2; Ares nutzt es unter der FTL (Anteile dieser Software: Copyright The FreeType "
                        "Project, www.freetype.org). Der GPL-Text ist nur Teil der wiedergegebenen "
                        "FreeType-Lizenzunterlagen; liblzma selbst ist laut Text gemeinfrei bzw. 0BSD.",
    ("pypi", "pandas"): _PSF_NOTE,
    ("pypi", "typing-extensions"): _PSF_NOTE,
    ("npm", "argparse"): _PSF_NOTE,
}

LGPL_COMPLIANCE_DOC = "docs/compliance/drittlizenzen-und-lgpl.md"


def canon(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def normalize_text(raw: bytes | str) -> str:
    if isinstance(raw, bytes):
        try:
            raw = raw.decode("utf-8")
        except UnicodeDecodeError:
            raw = raw.decode("latin-1")
    lines = [line.rstrip() for line in raw.replace("\r\n", "\n").replace("\r", "\n").lstrip("﻿").split("\n")]
    return "\n".join(lines).strip("\n") + "\n"


def text_id(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# --- Lockdateien ---------------------------------------------------------------
_PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?==([^\s;\\]+)\s*(?:;\s*(.*?))?\s*\\?\s*$")


def parse_python_lock(path: Path) -> dict[str, dict]:
    entries: dict[str, dict] = {}
    current = None
    for raw in path.read_text(encoding="utf-8").splitlines():
        match = _PIN.match(raw)
        if match:
            current = canon(match.group(1))
            entries[current] = {"version": match.group(2), "marker": match.group(3) or "", "hashes": []}
            continue
        hit = re.match(r"^\s+--hash=sha256:([0-9a-f]{64})", raw)
        if hit and current:
            entries[current]["hashes"].append(hit.group(1))
    return entries


def shipped_python() -> dict[str, dict]:
    """Jeder Eintrag der Lockdateien: {name: {version, scopes, marker, hashes}}."""
    out: dict[str, dict] = {}
    for filename, scope in PYTHON_LOCKS:
        for name, entry in parse_python_lock(BACKEND / filename).items():
            known = out.setdefault(name, {"version": entry["version"], "scopes": [], "marker": entry["marker"],
                                          "hashes": []})
            if known["version"] != entry["version"]:
                raise SystemExit(f"{name}: unterschiedliche Versionen in den Lockdateien")
            if scope not in known["scopes"]:
                known["scopes"].append(scope)
            known["hashes"] = sorted(set(known["hashes"]) | set(entry["hashes"]))
    return out


def shipped_npm() -> dict[tuple[str, str], dict]:
    """Produktiv-Pakete der npm-Lockdateien: {(name, version): {scopes, resolved, integrity, license}}."""
    out: dict[tuple[str, str], dict] = {}
    for lockfile, scope in NPM_LOCKS:
        lock = json.loads(lockfile.read_text(encoding="utf-8"))
        for key, meta in sorted((lock.get("packages") or {}).items()):
            if not key.startswith("node_modules/") or not isinstance(meta, dict) or not meta.get("version"):
                continue
            name = key.rsplit("node_modules/", 1)[1]
            dev = meta.get("dev") or meta.get("devOptional")
            if dev and not (name in NPM_SHIPPED_DEV.get(scope, ()) and key == f"node_modules/{name}"):
                continue
            entry = out.setdefault((name, meta["version"]), {
                "scopes": [], "resolved": meta.get("resolved"), "integrity": meta.get("integrity"),
                "license": meta.get("license"),
            })
            if scope not in entry["scopes"]:
                entry["scopes"].append(scope)
    return out


# --- Lizenz bestimmen ----------------------------------------------------------
_TEXT_MARKERS: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...] = (
    # (SPDX, alle diese Muster muessen vorkommen, keines dieser Muster darf vorkommen)
    ("LGPL-3.0-only", (r"GNU LESSER GENERAL PUBLIC LICENSE Version 3, 29 June 2007",), ()),
    ("LGPL-2.1-only", (r"GNU LESSER GENERAL PUBLIC LICENSE Version 2\.1, February 1999",), ()),
    ("GPL-3.0-only", (r"GNU GENERAL PUBLIC LICENSE Version 3, 29 June 2007",), ()),
    ("GPL-2.0-only", (r"GNU GENERAL PUBLIC LICENSE Version 2, June 1991",), ()),
    ("Apache-2.0", (r"Apache License", r"Version 2\.0, January 2004"), ()),
    ("MPL-2.0", (r"Mozilla Public License,? ([Vv]ersion|v\.) 2\.0",), ()),
    ("MIT", (r"Permission is hereby granted, free of charge, to any person obtaining a copy",
             r"THE SOFTWARE IS PROVIDED [\"“]AS IS[\"”]"), ()),
    ("ISC", (r"Permission to use, copy, modify, and(/or)? distribute this software for any purpose "
             r"with or without fee is hereby granted",), ()),
    ("BSD-3-Clause", (r"Redistribution and use in source and binary forms",
                      r"(Neither the name|may not be used to endorse or promote)"), ()),
    ("BSD-2-Clause", (r"Redistribution and use in source and binary forms",),
     (r"Neither the name", r"endorse or promote")),
    ("Unlicense", (r"This is free and unencumbered software released into the public domain",), ()),
    ("PSF-2.0", (r"PYTHON SOFTWARE FOUNDATION LICENSE VERSION 2",), ()),
    ("Zlib", (r"This software is provided '?as-is'?, without any express or implied warranty",
              r"Altered source versions must be plainly marked as such"), ()),
)


def identify_license_texts(text: str) -> list[str]:
    """Alle SPDX-Kennungen, deren Wortlaut der Text enthaelt, in Reihenfolge des Auftretens."""
    flat = re.sub(r"\s+", " ", text)
    found: list[tuple[int, str]] = []
    for spdx, required, forbidden in _TEXT_MARKERS:
        hits = [re.search(p, flat, re.I) for p in required]
        if all(hits) and not any(re.search(p, flat, re.I) for p in forbidden):
            found.append((min(h.start() for h in hits), spdx))
    ids = [spdx for _pos, spdx in sorted(found)]
    if "BSD-3-Clause" in ids and "BSD-2-Clause" in ids:
        ids.remove("BSD-2-Clause")
    return ids


def identify_license_text(text: str) -> str | None:
    """Die eine Lizenz, die der Text belegt; None bei keinem oder mehreren Treffern."""
    ids = identify_license_texts(text)
    return ids[0] if len(ids) == 1 else None


_BUNDLED_BLOCK = re.compile(r"(?m)^Name: (?P<name>.+)\nFiles: (?P<files>.+)\n(?:.+\n){0,3}?License: (?P<license>.+)$")


def bundled_libraries(text: str) -> list[dict]:
    """Abschnitte ``Name:/Files:/License:`` in Lizenzdateien von Binaerpaketen."""
    return [m.groupdict() for m in _BUNDLED_BLOCK.finditer(text)]


_COPYLEFT_MENTION = re.compile(r"GNU (LESSER |LIBRARY )?GENERAL PUBLIC LICENSE|\bA?L?GPL\b", re.I)


def _tokens(expression: str) -> list[str]:
    return re.findall(r"\(|\)|[A-Za-z0-9.+-]+", expression)


def license_ids(expression: str) -> list[str]:
    return [t for t in _tokens(expression) if t not in ("(", ")") and t.upper() not in ("AND", "OR", "WITH")]


def classify(component: dict) -> tuple[str, str]:
    """(Status, Begruendung). Status: permissive | file-copyleft | lgpl | exception | forbidden | unknown."""
    spdx = str(component.get("spdx") or "").strip()
    key = (component["ecosystem"], component["name"])
    if not spdx or spdx == "UNKNOWN":
        return "unknown", "Lizenz nicht bestimmt"
    if ALLOWED_EXCEPTIONS.get(key) == spdx:
        return "exception", "starkes Copyleft mit ausdrücklicher Ausnahme"
    tokens = _tokens(spdx)
    if any(t.upper() == "WITH" for t in tokens):
        return "forbidden", f"Ausnahme-Lizenz nicht freigegeben: {spdx}"
    # ODER-Verknuepfung auf oberster Ebene: eine zulaessige Alternative genuegt.
    alternatives = re.split(r"\s+OR\s+", spdx) if "(" not in spdx else [spdx]
    best: tuple[str, str] | None = None
    order = ("permissive", "file-copyleft", "lgpl")
    for alternative in alternatives:
        ids = license_ids(alternative)
        if not ids:
            continue
        if any(i not in PERMISSIVE | FILE_COPYLEFT | LGPL for i in ids):
            continue
        status = "lgpl" if any(i in LGPL for i in ids) else (
            "file-copyleft" if any(i in FILE_COPYLEFT for i in ids) else "permissive")
        if best is None or order.index(status) < order.index(best[0]):
            best = (status, alternative.strip())
    if best is None:
        bad = sorted({i for i in license_ids(spdx) if i not in PERMISSIVE | FILE_COPYLEFT | LGPL})
        return "forbidden", f"nicht auf der Positivliste: {', '.join(bad)}"
    return best[0], best[1]


def lgpl_python_components(inventory: dict, scope: str = "desktop") -> list[dict]:
    return [c for c in inventory["components"]
            if c["ecosystem"] == "pypi" and scope in c["scopes"] and classify(c)[0] == "lgpl"]


# --- collect (Netz) ------------------------------------------------------------
_LICENSE_FILE = re.compile(r"(?i)^(licen[sc]e|copying|notice|copyright|authors)[^/]*$")
_UA = {"User-Agent": "third-party-notices-generator"}


def _fetch(url: str, cache: Path) -> bytes:
    import urllib.request
    cache.mkdir(parents=True, exist_ok=True)
    target = cache / hashlib.sha256(url.encode()).hexdigest()
    if target.exists():
        return target.read_bytes()
    with urllib.request.urlopen(urllib.request.Request(url, headers=_UA), timeout=120) as response:
        data = response.read()
    target.write_bytes(data)
    return data


def _wheel_rank(filename: str, target: str) -> int | None:
    """Kleiner = besser; None = passt nicht zum Ziel (CPython 3.12)."""
    if not filename.endswith(".whl"):
        return 90 if filename.endswith((".tar.gz", ".zip")) else None
    python, abi, platform = filename[:-4].split("-")[-3:]
    plats = platform.split(".")
    if target == "windows":
        ok_platform = "win_amd64" in plats
    else:
        ok_platform = any(p.endswith("x86_64") and p.startswith(("manylinux", "linux")) for p in plats)
    pythons = python.split(".")
    if platform == "any" and any(p in ("py3", "py2", "py312") for p in pythons):
        return 30
    if not ok_platform:
        return None
    if "cp312" in pythons and abi in ("cp312", "abi3", "none"):
        return 10
    if abi == "abi3" and any(re.fullmatch(r"cp3(\d+)", p) and int(p[3:]) <= 12 for p in pythons):
        return 20
    if abi == "none" and any(p in ("py3", "py2") for p in pythons):
        return 25
    return None


def _marker_applies(marker: str, target: str) -> bool:
    if not marker:
        return True
    from packaging.markers import Marker
    env = {"python_version": "3.12", "python_full_version": "3.12.0", "implementation_name": "cpython",
           "platform_python_implementation": "CPython", "platform_machine": "AMD64" if target == "windows" else "x86_64",
           "sys_platform": "win32" if target == "windows" else "linux",
           "os_name": "nt" if target == "windows" else "posix",
           "platform_system": "Windows" if target == "windows" else "Linux"}
    return Marker(marker).evaluate(environment=env)


def _read_python_artifact(filename: str, data: bytes) -> tuple[dict, list[tuple[str, str]]]:
    """(Metadaten, [(Pfad, Text)]) aus Wheel oder sdist."""
    from email.parser import Parser
    files: dict[str, bytes] = {}
    if filename.endswith((".whl", ".zip")):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for info in archive.infolist():
                if not info.is_dir():
                    files[info.filename] = b""  # Inhalt erst bei Bedarf
            def read(name: str) -> bytes:
                with zipfile.ZipFile(io.BytesIO(data)) as inner:
                    return inner.read(name)
            names = sorted(files)
            if filename.endswith(".whl"):
                meta_name = next(n for n in names if re.fullmatch(r"[^/]+\.dist-info/METADATA", n))
                prefix = meta_name.rsplit("/", 1)[0] + "/"
            else:
                meta_name = min((n for n in names if n.endswith("/PKG-INFO")), key=lambda n: n.count("/"))
                prefix = meta_name.rsplit("/", 1)[0] + "/"
            metadata = Parser().parsestr(read(meta_name).decode("utf-8", "replace"))
            wanted = _license_members(names, prefix, metadata, wheel=filename.endswith(".whl"))
            return _meta_dict(metadata), [(n, normalize_text(read(n))) for n in wanted]
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as archive:
        members = {m.name: m for m in archive.getmembers() if m.isfile()}
        names = sorted(members)
        meta_name = min((n for n in names if n.endswith("/PKG-INFO")), key=lambda n: n.count("/"))
        prefix = meta_name.rsplit("/", 1)[0] + "/"
        metadata = Parser().parsestr(archive.extractfile(members[meta_name]).read().decode("utf-8", "replace"))
        wanted = _license_members(names, prefix, metadata, wheel=False)
        return _meta_dict(metadata), [(n, normalize_text(archive.extractfile(members[n]).read())) for n in wanted]


def _license_members(names: list[str], prefix: str, metadata, wheel: bool) -> list[str]:
    wanted: list[str] = []
    declared = [str(v) for v in metadata.get_all("License-File") or []]
    for name in names:
        if not name.startswith(prefix):
            continue
        rel = name[len(prefix):]
        if wheel:
            if rel.startswith("licenses/") or (("/" not in rel) and _LICENSE_FILE.match(rel)):
                wanted.append(name)
        elif rel in declared or (("/" not in rel) and _LICENSE_FILE.match(rel)):
            wanted.append(name)
    return wanted


def _meta_dict(metadata) -> dict:
    urls = {}
    for raw in metadata.get_all("Project-URL") or []:
        label, _, url = str(raw).partition(",")
        urls[label.strip()] = url.strip()
    license_field = str(metadata.get("License") or "").strip()
    return {
        "name": str(metadata.get("Name")),
        "version": str(metadata.get("Version")),
        "license_expression": str(metadata.get("License-Expression") or "").strip() or None,
        # Manche Pakete legen den ganzen Lizenztext ins Feld License: nur die erste Zeile zeigen.
        "license": (license_field.splitlines()[0][:120] if license_field else None),
        "license_field_text": normalize_text(license_field) if license_field.count("\n") > 5 else None,
        "classifiers": sorted(str(c) for c in metadata.get_all("Classifier") or [] if str(c).startswith("License ::")),
        "home_page": str(metadata.get("Home-page") or "").strip() or None,
        "project_urls": urls,
    }


def _python_spdx(name: str, version: str, meta: dict, texts: list[str]) -> tuple[str, str]:
    if meta["license_expression"]:
        return meta["license_expression"], "Paket-Metadaten (License-Expression)"
    per_text = [identify_license_texts(t) for t in texts]
    if any(len(ids) > 1 for ids in per_text):
        reviewed = REVIEWED_COMPOSITE.get(("pypi", name, version))
        if reviewed:
            return reviewed, "zusammengesetzte Lizenzdatei im Artefakt, von Hand eingeordnet"
        return "UNKNOWN", "zusammengesetzte Lizenzdatei ohne geprüfte Einordnung"
    found = list(dict.fromkeys(i for ids in per_text for i in ids))
    if len(found) == 1:
        return found[0], "Lizenztext im Artefakt"
    if found:
        # Mehrere Lizenzdateien: alle gelten (UND), damit keine Pflicht verloren geht.
        return " AND ".join(found), "Lizenztexte im Artefakt (alle erkannten, mit UND verknüpft)"
    return "UNKNOWN", "weder License-Expression noch erkennbarer Lizenztext"


def _source_url(meta: dict, name: str, version: str) -> str:
    urls = {k.lower(): v for k, v in meta["project_urls"].items()}
    for key in ("source", "source code", "repository", "github", "code", "homepage", "home"):
        if urls.get(key):
            return urls[key]
    return meta["home_page"] or f"https://pypi.org/project/{name}/{version}/"


def collect_python(cache: Path, texts: dict[str, str]) -> list[dict]:
    components = []
    for name, entry in sorted(shipped_python().items()):
        version = entry["version"]
        index = json.loads(_fetch(f"https://pypi.org/pypi/{name}/{version}/json", cache))
        candidates = [u for u in index["urls"] if u["digests"]["sha256"] in entry["hashes"]]
        if not candidates:
            raise SystemExit(f"{name}=={version}: kein Artefakt mit einem Hash aus der Lockdatei gefunden")
        targets = [t for t, scope in (("windows", "desktop"), ("linux", "server"))
                   if scope in entry["scopes"] and _marker_applies(entry["marker"], t)]
        if not targets:  # nur fuer eine nicht ausgelieferte Plattform aufgeloest (z. B. macOS-Build)
            targets = ["windows"]
            shipped = False
        else:
            shipped = True
        chosen: dict[str, dict] = {}
        for target in targets:
            ranked = sorted((r, u["filename"], u) for u in candidates
                            if (r := _wheel_rank(u["filename"], target)) is not None)
            if not ranked:
                ranked = sorted((r, u["filename"], u) for u in candidates
                                if (r := _wheel_rank(u["filename"], "linux" if target == "windows" else "windows")) is not None)
            if not ranked:
                raise SystemExit(f"{name}=={version}: kein passendes Artefakt fuer {target}")
            chosen[target] = ranked[0][2]
        meta = None
        text_refs: dict[tuple[str, str], list[str]] = {}
        artifacts = []
        for target, url in chosen.items():
            data = _fetch(url["url"], cache)
            digest = hashlib.sha256(data).hexdigest()
            if digest != url["digests"]["sha256"] or digest not in entry["hashes"]:
                raise SystemExit(f"{name}=={version}: Hash-Abweichung bei {url['filename']}")
            artifact_meta, files = _read_python_artifact(url["filename"], data)
            if canon(artifact_meta["name"]) != name or artifact_meta["version"] != version:
                raise SystemExit(f"{name}=={version}: Artefakt nennt {artifact_meta['name']} {artifact_meta['version']}")
            if not files and artifact_meta["license_field_text"]:
                files = [("METADATA:License", artifact_meta["license_field_text"])]
            meta = meta or artifact_meta
            artifacts.append({"target": target, "filename": url["filename"], "sha256": digest})
            for path, text in files:
                tid = text_id(text)
                texts[tid] = text
                text_refs.setdefault((path, tid), []).append(target)
        ordered = sorted(text_refs.items(), key=lambda kv: (0 if re.search(r"(?i)/(licen[sc]e|copying)[^/]*$", "/" + kv[0][0]) else 1, kv[0][0].count("/"), kv[0][0]))
        spdx, source = _python_spdx(name, version, meta, [texts[tid] for (_p, tid), _t in ordered])
        if ("pypi", name) in EXCEPTION_TEXT_MARKERS and spdx != ALLOWED_EXCEPTIONS[("pypi", name)]:
            # Kein SPDX-Ausdruck in den Metadaten: die Ausnahme zaehlt nur, wenn der
            # Lizenztext des Artefakts sie woertlich enthaelt.
            flat = " ".join(re.sub(r"\s+", " ", texts[tid]) for (_p, tid), _t in ordered)
            if not all(re.search(pattern, flat, re.I) for pattern in EXCEPTION_TEXT_MARKERS[("pypi", name)]):
                raise SystemExit(f"{name}: Ausnahme-Lizenz im Lizenztext nicht belegt")
            spdx, source = ALLOWED_EXCEPTIONS[("pypi", name)], "Lizenztext im Artefakt (Ausnahme wörtlich enthalten)"
        components.append({
            "ecosystem": "pypi", "name": name, "version": version, "scopes": sorted(entry["scopes"]),
            "shipped": shipped, "marker": entry["marker"],
            "declared": {"license_expression": meta["license_expression"], "license": meta["license"],
                         "classifiers": meta["classifiers"]},
            "spdx": spdx, "spdx_source": source,
            "url": _source_url(meta, name, version),
            "package_url": f"https://pypi.org/project/{name}/{version}/",
            "artifacts": artifacts,
            "texts": [{"path": path, "id": tid, "targets": sorted(t)} for (path, tid), t in ordered],
        })
    return components


def _read_npm_tarball(data: bytes) -> tuple[dict, list[tuple[str, str]], dict[str, bytes]]:
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        members = {m.name: m for m in archive.getmembers() if m.isfile()}
        root = sorted(members)[0].split("/", 1)[0] + "/"
        package = json.loads(archive.extractfile(members[root + "package.json"]).read().decode("utf-8"))
        wanted = [n for n in sorted(members)
                  if n.startswith(root) and "/" not in n[len(root):] and _LICENSE_FILE.match(n[len(root):])]
        if not wanted:  # keine Lizenzdatei an der Wurzel: Lizenzdateien eingebauter Module
            wanted = [n for n in sorted(members) if "/node_modules/" not in n and _LICENSE_FILE.match(n.rsplit("/", 1)[1])]
        files = [(n, normalize_text(archive.extractfile(members[n]).read())) for n in wanted]
        raw = {n: archive.extractfile(members[n]).read() for n in members if n.endswith("dist/chart.umd.js")}
        return package, files, raw


def _npm_repo_url(package: dict, name: str) -> str:
    repo = package.get("repository")
    url = repo.get("url") if isinstance(repo, dict) else repo
    if url:
        url = re.sub(r"^git\+", "", str(url))
        url = re.sub(r"^git://", "https://", url)
        url = re.sub(r"^ssh://git@", "https://", url)
        url = re.sub(r"^git@github\.com:", "https://github.com/", url)
        url = re.sub(r"^github:", "https://github.com/", url)
        if re.fullmatch(r"[\w.-]+/[\w.-]+", url):
            url = "https://github.com/" + url
        return re.sub(r"\.git$", "", url)
    return package.get("homepage") or f"https://www.npmjs.com/package/{name}"


def _npm_author(package: dict) -> str | None:
    author = package.get("author")
    if isinstance(author, dict):
        author = author.get("name")
    return str(author).split("<")[0].strip() if author else None


def collect_npm(cache: Path, texts: dict[str, str]) -> list[dict]:
    components = []
    wanted = {key: dict(value) for key, value in shipped_npm().items()}
    for vendored in VENDORED_NPM:
        index = json.loads(_fetch(f"https://registry.npmjs.org/{vendored['name']}/{vendored['version']}", cache))
        wanted[(vendored["name"], vendored["version"])] = {
            "scopes": ["vendored"], "resolved": index["dist"]["tarball"], "integrity": index["dist"]["integrity"],
            "license": index.get("license"), "vendored": vendored}
    for (name, version), entry in sorted(wanted.items()):
        integrity_source = "Lockdatei"
        if not entry.get("resolved") or not entry.get("integrity"):
            # Einzelne Lock-Eintraege tragen weder Adresse noch Pruefsumme: dann gilt
            # die Angabe des Paketindex fuer genau diese Version.
            index = json.loads(_fetch(f"https://registry.npmjs.org/{name}/{version}", cache))
            entry["resolved"], entry["integrity"] = index["dist"]["tarball"], index["dist"]["integrity"]
            integrity_source = "Paketindex"
        data = _fetch(entry["resolved"], cache)
        algo, _, expected = entry["integrity"].partition("-")
        if base64.b64encode(hashlib.new(algo, data).digest()).decode() != expected:
            raise SystemExit(f"{name}@{version}: Integritaet weicht von der Lockdatei ab")
        package, files, raw = _read_npm_tarball(data)
        if package.get("name") != name or package.get("version") != version:
            raise SystemExit(f"{name}@{version}: Tarball nennt {package.get('name')} {package.get('version')}")
        declared = package.get("license")
        if isinstance(declared, dict):
            declared = declared.get("type")
        if entry["license"] and declared != entry["license"]:
            raise SystemExit(f"{name}@{version}: Lizenz im Tarball ({declared}) != Lockdatei ({entry['license']})")
        vendored = entry.get("vendored")
        if vendored:
            ours = (REPO / vendored["vendored_file"]).read_bytes().replace(b"\r\n", b"\n")
            theirs = raw[vendored["tarball_member"]].replace(b"\r\n", b"\n")
            body = theirs[theirs.index(b"!function"):theirs.rindex(b"//# sourceMappingURL")].strip() if b"//# sourceMappingURL" in theirs else theirs[theirs.index(b"!function"):].strip()
            if body not in ours:
                raise SystemExit(f"{vendored['vendored_file']} stimmt nicht mit {name}@{version} ueberein")
        refs = []
        for path, text in files:
            tid = text_id(text)
            texts[tid] = text
            refs.append({"path": path, "id": tid, "targets": ["npm"]})
        components.append({
            "ecosystem": "npm", "name": name, "version": version, "scopes": sorted(entry["scopes"]),
            "shipped": True, "marker": "",
            "declared": {"license_expression": declared, "license": None, "classifiers": [],
                         "author": _npm_author(package)},
            "spdx": str(declared or "UNKNOWN"), "spdx_source": "package.json im Tarball (gleich Lockdatei)",
            "url": _npm_repo_url(package, name),
            "package_url": f"https://www.npmjs.com/package/{name}/v/{version}",
            "artifacts": [{"target": "npm", "filename": entry["resolved"].rsplit("/", 1)[1],
                           "integrity": entry["integrity"], "integrity_source": integrity_source}],
            "texts": refs,
        })
    return components


def collect(cache: Path) -> None:
    texts: dict[str, str] = {}
    components = collect_python(cache, texts) + collect_npm(cache, texts)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    _write(INVENTORY, json.dumps({"schema": 1, "components": components}, ensure_ascii=False, indent=1, sort_keys=True) + "\n")
    _write(TEXTS, json.dumps(dict(sorted(texts.items())), ensure_ascii=False, indent=0, sort_keys=True) + "\n")
    collect_native(cache)


def collect_native(cache: Path) -> None:
    """Liest aus GENAU den im Inventar per Hash gebundenen Python-Artefakten die nativen
    Dateien samt Pruefsumme (``native_files.json``). Quelltext-Archive enthalten keine."""
    inventory, _texts = load_inventory()
    locked = shipped_python()
    artifacts = []
    for component in inventory["components"]:
        if component["ecosystem"] != "pypi":
            continue
        index = json.loads(_fetch(f"https://pypi.org/pypi/{component['name']}/{component['version']}/json", cache))
        hashes = set(locked[component["name"]]["hashes"])
        # Die Lockdatei bindet je Plattform mehrere Wheels (z. B. manylinux_2_28 und
        # manylinux_2_34); welches pip waehlt, haengt vom Zielsystem ab. Der Nachweis
        # erfasst darum JEDES gebundene Wheel der Plattform, nicht nur das im Inventar.
        for target in sorted({a["target"] for a in component["artifacts"]}):
            for url in sorted(index["urls"], key=lambda u: u["filename"]):
                digest = url["digests"]["sha256"]
                if digest not in hashes or not url["filename"].endswith(".whl") \
                        or _wheel_rank(url["filename"], target) is None:
                    continue
                data = _fetch(url["url"], cache)
                if hashlib.sha256(data).hexdigest() != digest:
                    raise SystemExit(f"{component['name']}: Hash-Abweichung bei {url['filename']}")
                artifacts.append({"name": component["name"], "version": component["version"], "target": target,
                                  "filename": url["filename"], "sha256": digest,
                                  "files": native_members(url["filename"], data, target)})
    artifacts.sort(key=lambda a: (a["name"], a["target"], a["filename"]))
    _write(NATIVE_FILES, json.dumps({"schema": 1, "artifacts": artifacts}, ensure_ascii=False, indent=1, sort_keys=True) + "\n")


def native_members(filename: str, data: bytes, target: str) -> list[dict]:
    if not filename.endswith(".whl"):
        return []
    pattern = NATIVE_PATTERNS[target]
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return [{"path": info.filename, "sha256": hashlib.sha256(archive.read(info.filename)).hexdigest()}
                for info in sorted(archive.infolist(), key=lambda i: i.filename)
                if not info.is_dir() and pattern.search(info.filename)]


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(content)


def load_inventory() -> tuple[dict, dict[str, str]]:
    return (json.loads(INVENTORY.read_text(encoding="utf-8")), json.loads(TEXTS.read_text(encoding="utf-8")))


def load_native() -> tuple[dict, dict]:
    return (json.loads(NATIVE_FILES.read_text(encoding="utf-8")),
            json.loads(NATIVE_ATTRIBUTION.read_text(encoding="utf-8")))


# --- Zusatzkomponenten ohne Paketmanager ---------------------------------------
def static_components() -> list[dict]:
    """Was nicht aus einer Lockdatei kommt. Texte stammen aus Dateien im Repo."""
    fonts = BACKEND / "assets" / "fonts"
    return [
        {"name": "Python (CPython, Laufzeit in EXE und Server-Image)", "version": "3.12",
         "license": "PSF-2.0", "url": "https://www.python.org/",
         "where": "Desktop-EXE (eingebettet), Server-Image (Basis-Image)",
         "note": "Lizenzdokument aus dem CPython-Quelltext (v3.12.10, Doc/license.rst) samt der Lizenzen der "
                 "eingebauten Bestandteile (u. a. OpenSSL, expat, libffi, libmpdec).",
         "text_files": [PYTHON_LICENSE]},
        {"name": "SQLCipher (statisch im Paket sqlcipher3 enthalten)",
         "version": "laut Build-Protokoll (PRAGMA cipher_version)",
         "license": "BSD-3-Clause", "url": "https://github.com/sqlcipher/sqlcipher",
         "where": "Desktop-EXE",
         "note": "Das Binärpaket sqlcipher3 enthält SQLCipher und OpenSSL (Apache-2.0; Text im "
                 "Python-Lizenzdokument, Abschnitt «OpenSSL») statisch, liefert deren Lizenztexte aber nicht mit. "
                 "Der SQLCipher-Text stammt aus dem Quelltext-Repository des Herstellers.",
         "text_files": [DATA_DIR / "sqlcipher-LICENSE.txt"]},
        {"name": "libpq (PostgreSQL-Clientbibliothek, im Paket psycopg-binary enthalten)", "version": "18",
         "license": "PostgreSQL", "url": "https://www.postgresql.org/about/licence/",
         "where": "Desktop (Ordner lgpl neben der EXE), Server-Image",
         "note": "Windows-Paket: libpq und OpenSSL (Apache-2.0) als eigene DLL im Ordner psycopg_binary.libs. "
                 "Linux-Paket: zusätzlich Kerberos-, LDAP-, SASL- und weitere Systembibliotheken als eigene "
                 "Dateien in psycopg_binary.libs. Das Paket liefert die Lizenztexte dieser Bibliotheken nicht mit "
                 f"(offener Punkt, siehe `{LGPL_COMPLIANCE_DOC}`).",
         "text_files": [DATA_DIR / "postgresql-COPYRIGHT.txt"]},
        {"name": "Schriften Cormorant Garamond, Inter, DM Mono", "version": "siehe FONT-LICENSES.txt",
         "license": "OFL-1.1", "url": "https://openfontlicense.org/",
         "where": "Desktop-EXE und Server-Image (ares-backend/assets/fonts), eingebettet in PDF",
         "note": "Unverändert; Urheberangaben je Datei in FONT-LICENSES.txt.",
         "text_files": [fonts / "FONT-LICENSES.txt", fonts / "OFL-DMMono.txt"]},
        {"name": "Natural Earth (Länderumrisse 1:110m, vereinfacht)", "version": "5.1.1",
         "license": "gemeinfrei (Public Domain)", "url": "https://www.naturalearthdata.com/about/terms-of-use/",
         "where": "Oberfläche (frontend/vendor/intro-country-outlines.js)",
         "note": "Keine Lizenzpflichten; Quelle wird genannt.", "text_files": []},
        {"name": "Electron-Laufzeit mit Chromium und Node.js", "version": "siehe Paket electron unten",
         "license": "MIT (Electron) und Lizenzen der enthaltenen Komponenten",
         "url": "https://github.com/electron/electron",
         "where": "Desktop-Installation",
         "note": "Die vollständigen Hinweise der Laufzeit liegen im Installationsordner: LICENSE.electron.txt "
                 "und LICENSES.chromium.html (vom Hersteller der Laufzeit erzeugt, unverändert ausgeliefert).",
         "text_files": []},
        {"name": "Basis-Image des Server-Containers (Debian, Python)", "version": "per Digest im Dockerfile",
         "license": "je Paket (u. a. GPL, LGPL, BSD, MIT)", "url": "https://hub.docker.com/_/python",
         "where": "Server-Image",
         "note": "Betriebssystem-Pakete bleiben unverändert und einzeln ersetzbar; ihre Lizenztexte liegen im "
                 "Image unter /usr/share/doc/<Paket>/copyright und /usr/share/common-licenses.",
         "text_files": []},
    ]


MIT_STANDARD_TEXT = """MIT License

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""


# --- render ---------------------------------------------------------------------
def _scope_text(component: dict) -> str:
    if component["ecosystem"] != "pypi":
        return ", ".join(SCOPE_LABELS[s] for s in component["scopes"])
    if not component.get("shipped", True):
        return "nicht ausgeliefert (nur für den Build auf einer anderen Plattform aufgelöst)"
    # Lieferumfang je Plattform: die Lockdateien gelten plattformuebergreifend,
    # ausgeliefert wird nur, was die Plattform-Bedingung des Eintrags erfuellt.
    targets = {a["target"] for a in component["artifacts"]}
    labels = []
    if "windows" in targets and "desktop" in component["scopes"]:
        external = classify(component)[0] == "lgpl"
        labels.append("Desktop (Ordner lgpl neben der EXE)" if external else SCOPE_LABELS["desktop"])
    if "linux" in targets and "server" in component["scopes"]:
        labels.append(SCOPE_LABELS["server"])
    return ", ".join(labels)


def _anchor(tid: str) -> str:
    return f"T-{tid[:12]}"


def _fence(text: str) -> str:
    fence = "```"
    while fence in text:
        fence += "`"
    return f"{fence}text\n{text}{fence}\n"


def render(inventory: dict, texts: dict[str, str]) -> str:
    components = sorted(inventory["components"], key=lambda c: (c["ecosystem"] != "pypi", c["name"].lower(), c["version"]))
    out: list[str] = []
    add = out.append
    add("# Hinweise zu Drittkomponenten (Third-Party Notices)\n")
    add("Ares enthält die unten aufgeführten Komponenten Dritter. Diese Datei wird mit jeder Auslieferung "
        "mitgegeben (Desktop: `resources/backend/THIRD_PARTY_NOTICES.md` und in der EXE; Server-Image: "
        "`/app/ares-backend/THIRD_PARTY_NOTICES.md`).\n")
    add("Erzeugt von `scripts/generate_third_party_notices.py` aus den Lockdateien des Repositorys und den "
        "Lizenzangaben der per Hash gebundenen Artefakte. Nicht von Hand ändern.\n")
    add("## 1. Laufzeit, Schriften und Daten\n")
    add("| Komponente | Version | Lizenz | Enthalten in | Quelle |")
    add("|---|---|---|---|---|")
    statics = static_components()
    for item in statics:
        add(f"| {item['name']} | {item['version']} | {item['license']} | {item['where']} | {item['url']} |")
    add("")
    for item in statics:
        add(f"- **{item['name']}:** {item['note']}")
    add("")
    lgpl = [c for c in components if classify(c)[0] == "lgpl"]
    add("## 2. LGPL-Komponenten: Austausch durch die Nutzerin oder den Nutzer\n")
    add("Die folgenden Bibliotheken stehen unter der GNU Lesser General Public License. Sie werden unverändert "
        "und getrennt vom übrigen Programm ausgeliefert, damit sie durch eine geänderte, schnittstellengleiche "
        "Fassung ersetzt werden können:\n")
    for c in lgpl:
        add(f"- `{c['name']}` {c['version']} ({c['spdx']}), Quelltext: {c['url']} – enthalten in: {_scope_text(c)}")
    add("")
    add("- **Desktop:** Die Pakete liegen als einzelne Dateien im Ordner `resources/backend/lgpl` neben "
        "`ares-api.exe` (nicht in der EXE). Zum Austausch den jeweiligen Paketordner durch die eigene Fassung "
        "ersetzen (gebaut für CPython 3.12, Windows x64) und Ares neu starten. `LIESMICH.txt` im selben Ordner "
        "beschreibt die Schritte.")
    add("- **Server-Image:** Die Pakete liegen als normale Python-Pakete unter "
        "`/opt/venv/lib/python3.12/site-packages`; ein abgeleitetes Image kann sie ersetzen.")
    add("- Der Quelltext der genannten Fassungen ist unter den angegebenen Adressen und über den Paketindex "
        "(gleiche Versionsnummer) erhältlich. Die Texte von LGPL und GPL stehen im Anhang.")
    add(f"- Einordnung und offene Rechtsfragen: `{LGPL_COMPLIANCE_DOC}`.\n")
    add("## 3. Pakete\n")
    add("| Paket | Version | Lizenz (SPDX) | Enthalten in | Quelle |")
    add("|---|---|---|---|---|")
    for c in components:
        kind = "Python" if c["ecosystem"] == "pypi" else "npm"
        add(f"| `{c['name']}` ({kind}) | {c['version']} | {c['spdx']} | {_scope_text(c)} | {c['url']} |")
    add("")
    add("## 4. Lizenznachweise je Paket\n")
    used: dict[str, None] = {}
    for c in components:
        kind = "Python" if c["ecosystem"] == "pypi" else "npm"
        add(f"### {c['name']} {c['version']} ({kind})\n")
        add(f"- Lizenz: {c['spdx']} (Beleg: {c['spdx_source']})")
        add(f"- Quelle: {c['url']} · Paketseite: {c['package_url']}")
        add(f"- Enthalten in: {_scope_text(c)}")
        key = (c["ecosystem"], c["name"])
        for note in (EXCEPTION_NOTES.get(key), COPYLEFT_TEXT_REVIEW.get(key)):
            if note:
                add(f"- Hinweis: {note}")
        if key in NO_LICENSE_FILE:
            author = c["declared"].get("author") or "nicht angegeben"
            add(f"- {NO_LICENSE_FILE[key]} Urheber: {author}. Für den MIT-Anteil gilt der Standardtext "
                "(Anhang «MIT-Standardtext»).")
        if c["texts"]:
            for ref in c["texts"]:
                used[ref["id"]] = None
                platforms = "" if ref["targets"] in (["npm"], ["linux", "windows"]) or len(c["artifacts"]) == 1 else (
                    " (nur " + ", ".join({"windows": "Windows-Paket", "linux": "Linux-Paket"}[t] for t in ref["targets"]) + ")")
                add(f"- Lizenztext `{ref['path']}`{platforms}: Anhang {_anchor(ref['id'])}")
        add("")
    out.extend(_native_section(inventory, texts))
    add("## 6. Anhang: Lizenztexte\n")
    add("Jeder Text steht einmal; die Kennung ist der Anfang seiner SHA-256-Prüfsumme.\n")
    for item in statics:
        for path in item["text_files"]:
            add(f"### {item['name']}: {path.name}\n")
            add(_fence(normalize_text(path.read_bytes())))
    add("### GNU General Public License, Version 3 (Bezugstext der LGPL-3.0)\n")
    add(_fence(normalize_text(GPL3_TEXT.read_bytes())))
    add("### MIT-Standardtext\n")
    add("Gilt für die oben genannten Pakete ohne eigene Lizenzdatei, jeweils mit dem dort genannten Urheber.\n")
    add(_fence(MIT_STANDARD_TEXT))
    for tid in sorted(used):
        add(f"### {_anchor(tid)}\n")
        add(_fence(texts[tid]))
    return "\n".join(out).rstrip("\n") + "\n"


# --- check ----------------------------------------------------------------------
def check(inventory: dict, texts: dict[str, str]) -> list[str]:
    problems: list[str] = []
    by_key = {(c["ecosystem"], c["name"], c["version"]): c for c in inventory["components"]}
    expected: dict[tuple[str, str, str], list[str]] = {}
    for name, entry in shipped_python().items():
        expected[("pypi", name, entry["version"])] = sorted(entry["scopes"])
    for (name, version), entry in shipped_npm().items():
        expected[("npm", name, version)] = sorted(entry["scopes"])
    for vendored in VENDORED_NPM:
        expected[("npm", vendored["name"], vendored["version"])] = ["vendored"]
    for key, scopes in sorted(expected.items()):
        component = by_key.get(key)
        if component is None:
            problems.append(f"fehlt im Inventar: {key[0]} {key[1]} {key[2]} (collect neu ausführen)")
        elif sorted(component["scopes"]) != scopes:
            problems.append(f"Lieferumfang veraltet: {key[1]} {key[2]}: {component['scopes']} != {scopes}")
    for key in sorted(set(by_key) - set(expected)):
        problems.append(f"nicht mehr ausgeliefert, aber im Inventar: {key[0]} {key[1]} {key[2]}")
    for component in inventory["components"]:
        label = f"{component['ecosystem']} {component['name']} {component['version']}"
        status, detail = classify(component)
        if status in ("unknown", "forbidden"):
            problems.append(f"Lizenz nicht zulässig: {label}: {component.get('spdx')} ({detail})")
        ids = set(license_ids(str(component.get("spdx") or "")))
        key2 = (component["ecosystem"], component["name"])
        needs_text = not ids <= {"0BSD", "CC0-1.0", "Unlicense", "MIT-0"}
        if needs_text and not component["texts"] and not (key2 in NO_LICENSE_FILE and "MIT" in ids):
            problems.append(f"Lizenztext fehlt: {label}")
        if key2 in NO_LICENSE_FILE and not component["declared"].get("author"):
            problems.append(f"Urheberangabe fehlt: {label}")
        for ref in component["texts"]:
            if ref["id"] not in texts or text_id(texts[ref["id"]]) != ref["id"]:
                problems.append(f"Lizenztext beschädigt oder fehlt: {label}: {ref['path']}")
                continue
            if status != "lgpl" and status != "exception" and _COPYLEFT_MENTION.search(texts[ref["id"]]) \
                    and key2 not in COPYLEFT_TEXT_REVIEW:
                problems.append(f"Lizenztext erwähnt (L)GPL ohne geprüfte Einordnung: {label}: {ref['path']}")
            for lib in bundled_libraries(texts[ref["id"]]):
                expression = lib["license"].strip()
                if expression in BUNDLED_ALLOWED_WITH:
                    continue
                lib_ids = set(license_ids(expression))
                if " WITH " in expression or not lib_ids <= PERMISSIVE | LGPL:
                    problems.append(f"mitgelieferte Bibliothek nicht zulässig: {label}: {lib['name']} ({expression})")
                elif lib_ids & LGPL and "windows" in ref["targets"]:
                    # In der Ein-Datei-EXE waere die Bibliothek nicht ersetzbar.
                    problems.append(f"LGPL-Bibliothek im Windows-Paket (in der EXE nicht ersetzbar): {label}: "
                                    f"{lib['name']} ({expression})")
    try:
        current = NOTICES.read_text(encoding="utf-8")
    except FileNotFoundError:
        current = ""
    if current != render(inventory, texts):
        problems.append(f"{NOTICES.relative_to(REPO).as_posix()} ist nicht aktuell (render neu ausführen)")
    problems.extend(check_native(inventory, texts))
    return problems


# --- Native Dateien: Zuordnung zu Bibliothek, Lizenz und Lizenztext ----------------
# Eigenes Erweiterungsmodul eines Pakets (aus dessen Quelltext gebaut): es gilt die
# Lizenz des Pakets. Alles andere (Ordner ``*.libs``, lose DLL/EXE) ist eine fremde
# Bibliothek und braucht eine ausdrueckliche Regel in ``native_attribution.json``.
_OWN_EXTENSION = re.compile(r"(?i)(\.pyd|\.cpython-[0-9a-z_-]+\.so|\.abi3\.so)$")
_VENDORED_DIR = re.compile(r"(^|/)[^/]+\.libs/")
# image: Hinweis im Paket, der Volltext der Lizenz liegt als Datei des Basis-Images im
# Server-Image (Pfad wird am gebauten Image geprueft, scripts/container_release.py).
NATIVE_TEXT_KINDS = ("package", "repo", "python-runtime", "image", "open")
_TARGET_SCOPE = {"windows": "desktop", "linux": "server"}
_TARGET_LABEL = {"windows": "Windows (Desktop)", "linux": "Linux (Server-Image)"}


def _static_text_files() -> dict[str, Path]:
    return {path.name: path for item in static_components() for path in item["text_files"]}


def _missing_markers(markers: list[str], candidates: list[str]) -> list[str]:
    return [m for m in markers if not any(re.search(m, text, re.M) for text in candidates)]


def attribute_native(inventory: dict, texts: dict[str, str], native: dict, attribution: dict) -> tuple[list[dict], list[str]]:
    """(Zeilen, Probleme): je nativer Datei Paket, Version, Herkunft, Lizenz und Lizenztext.

    Fail-closed: eine Datei ohne Zuordnung, eine Regel ohne Datei, eine doppelte
    Zuordnung, ein Verweis auf einen Text, der nicht mitgeliefert wird, oder eine
    offene Beilage ausserhalb des Server-Images ist ein Problem."""
    problems: list[str] = []
    rows: list[dict] = []
    components = {(c["name"], c["version"]): c for c in inventory["components"] if c["ecosystem"] == "pypi"}
    expected = {(c["name"], c["version"], a["target"], a["filename"], a["sha256"])
                for c in components.values() for a in c["artifacts"] if a["filename"].endswith(".whl")}
    actual = {(a["name"], a["version"], a["target"], a["filename"], a["sha256"]) for a in native.get("artifacts", [])}
    for key in sorted(expected - actual):
        problems.append(f"native Dateien nicht erfasst: {key[0]} {key[1]} {key[3]} (collect-native neu ausführen)")
    locked = shipped_python()
    for key in sorted(actual - expected):
        # Weitere Wheels derselben Plattform sind zulaessig, wenn die Lockdatei sie per Hash bindet.
        entry = locked.get(key[0])
        if entry is None or entry["version"] != key[1] or key[4] not in entry["hashes"]:
            problems.append(f"native Dateien eines nicht per Hash gebundenen Artefakts: {key[0]} {key[1]} {key[3]}")
    static_files = _static_text_files()
    rules = attribution.get("rules", [])
    used = [0] * len(rules)
    for index, rule in enumerate(rules):
        kind = (rule.get("text") or {}).get("kind")
        label = f"Regel {rule.get('package')}/{rule.get('target')}/{rule.get('match')}"
        if kind not in NATIVE_TEXT_KINDS or rule.get("target") not in NATIVE_PATTERNS \
                or not all(str(rule.get(k) or "").strip() for k in ("package", "match", "library", "license", "origin")):
            problems.append(f"{label}: unvollständig (Paket, Muster, Bibliothek, Lizenz, Herkunft, Textquelle)")
        if kind == "open" and not str(rule["text"].get("reason") or "").strip():
            problems.append(f"{label}: offene Beilage ohne Begründung")
        if kind == "open" and rule.get("target") != "linux":
            problems.append(f"{label}: offene Lizenzbeilage ist nur im Server-Image als Auflage zulässig")
        if kind == "image" and (rule.get("target") != "linux" or not str(rule["text"].get("path") or "").strip()):
            problems.append(f"{label}: Text aus dem Basis-Image braucht einen Pfad und gilt nur für das Server-Image")
        if kind in ("package", "repo", "python-runtime", "image") and not rule["text"].get("markers"):
            problems.append(f"{label}: Textverweis ohne Merkmal")
        if kind == "python-runtime" and rule.get("target") != "windows":
            problems.append(f"{label}: Lizenzdokument der Build-Laufzeit gilt nur für die Desktop-Auslieferung")
        if kind == "repo":
            path = static_files.get(str(rule["text"].get("file")))
            if path is None or not path.is_file():
                problems.append(f"{label}: Textdatei {rule['text'].get('file')} wird nicht mitgeliefert")
            else:
                for marker in _missing_markers(rule["text"].get("markers") or [], [normalize_text(path.read_bytes())]):
                    problems.append(f"{label}: Merkmal «{marker}» fehlt in {path.name}")
    for artifact in native.get("artifacts", []):
        component = components.get((artifact["name"], artifact["version"]))
        if component is None:
            continue
        target = artifact["target"]
        delivered = bool(component.get("shipped", True)) and _TARGET_SCOPE[target] in component["scopes"]
        own_texts = [texts[ref["id"]] for ref in component["texts"] if target in ref["targets"] and ref["id"] in texts]
        for entry in artifact["files"]:
            label = f"{artifact['name']} {artifact['version']} ({target}): {entry['path']}"
            hits = [i for i, rule in enumerate(rules) if rule.get("package") == artifact["name"]
                    and rule.get("target") == target and re.fullmatch(str(rule.get("match")), entry["path"])]
            row = {"package": artifact["name"], "version": artifact["version"], "target": target,
                   "artifact": artifact["filename"], "path": entry["path"], "sha256": entry["sha256"],
                   "delivered": delivered}
            if len(hits) > 1:
                problems.append(f"native Datei mehrfach zugeordnet: {label}")
                continue
            if not hits:
                if _VENDORED_DIR.search(entry["path"]) or not _OWN_EXTENSION.search(entry["path"]):
                    problems.append(f"native Datei ohne Zuordnung zu Bibliothek und Lizenztext: {label}")
                    continue
                if not own_texts:
                    problems.append(f"native Datei ohne Lizenztext des Pakets: {label}")
                    continue
                rows.append({**row, "kind": "own", "library": f"{artifact['name']} (eigenes Erweiterungsmodul)",
                             "license": component["spdx"], "origin": component["package_url"],
                             "text": "Lizenztexte des Pakets (Abschnitt 4)", "status": "ok"})
                continue
            rule = rules[hits[0]]
            used[hits[0]] += 1
            source = rule.get("text") or {}
            kind = source.get("kind")
            status, text = "ok", ""
            if kind in ("package", "image"):
                for marker in _missing_markers(source.get("markers") or [], own_texts):
                    problems.append(f"Lizenztext nicht im Paket belegt (Merkmal «{marker}»): {label}")
                text = "Lizenztexte des Pakets (Abschnitt 4)"
                if kind == "image":
                    text = f"Hinweis in der Lizenzdatei des Pakets (Abschnitt 4); Volltext im Server-Image: /{source.get('path')}"
            elif kind == "repo":
                text = f"Anhang: {source.get('file')}"
            elif kind == "python-runtime":
                text = f"{RUNTIME_LICENSE_NAME} neben der EXE (Lizenzdokument der Python-Laufzeit des Builds)"
            elif kind == "open":
                status, text = "open", f"fehlt: {source.get('reason')}"
            rows.append({**row, "kind": "bundled", "library": rule.get("library"), "license": rule.get("license"),
                         "origin": rule.get("origin"), "text": text, "status": status,
                         "text_kind": kind, "markers": list(source.get("markers") or []),
                         "image_path": source.get("path") if kind == "image" else None})
    for index, rule in enumerate(rules):
        if not used[index]:
            problems.append(f"Regel ohne Datei (veraltet): {rule.get('package')}/{rule.get('target')}/{rule.get('match')}")
    return rows, problems


def open_native(rows: list[dict]) -> list[dict]:
    return [row for row in rows if row["status"] == "open"]


def verify_delivered_native(files, target: str, rows: list[dict]) -> tuple[list[str], list[str]]:
    """Gleicht TATSAECHLICH ausgelieferte native Dateien ``(Pfad, sha256)`` gegen den
    Liefernachweis ab. (Probleme, offene Beilagen). Unbekannte Datei oder andere
    Pruefsumme = Problem: was nicht aus einem per Hash gebundenen Artefakt stammt, hat
    keinen belegten Lizenztext."""
    fold = (lambda value: value.lower()) if target == "windows" else (lambda value: value)
    known: dict[str, list[dict]] = {}
    for row in rows:
        if row["target"] == target:
            known.setdefault(fold(row["path"]), []).append(row)
    problems, pending = [], []
    for path, digest in sorted(files):
        candidates = known.get(fold(path.replace("\\", "/")))
        if not candidates:
            problems.append(f"native Datei nicht im Liefernachweis: {path}")
            continue
        match = [row for row in candidates if row["sha256"] == digest]
        if not match:
            problems.append(f"native Datei weicht vom per Hash gebundenen Artefakt ab: {path}")
        elif match[0]["status"] == "open":
            pending.append(path)
    return problems, pending


def check_native(inventory: dict, texts: dict[str, str], native: dict | None = None,
                 attribution: dict | None = None) -> list[str]:
    if native is None or attribution is None:
        try:
            loaded = load_native()
        except (OSError, ValueError) as exc:
            return [f"Liefernachweis nativer Dateien fehlt oder ist nicht lesbar: {exc}"]
        native, attribution = native or loaded[0], attribution or loaded[1]
    return attribute_native(inventory, texts, native, attribution)[1]


def _native_section(inventory: dict, texts: dict[str, str]) -> list[str]:
    """Abschnitt der Hinweisdatei: mitgelieferte native Bibliotheken je Plattform."""
    try:
        native, attribution = load_native()
    except (OSError, ValueError):
        return []
    rows, _problems = attribute_native(inventory, texts, native, attribution)
    rows = [row for row in rows if row["delivered"]]
    out: list[str] = []
    add = out.append
    add("## 5. Native Bibliotheken in Binärpaketen\n")
    add("Liefernachweis je nativer Datei (Windows: `.pyd`, `.dll`, `.exe`; Linux: `.so`) der per Hash gebundenen "
        "Python-Pakete: Paket und Version, enthaltene Bibliothek, Lizenz und der mitgelieferte Lizenztext. "
        "Grundlage: `scripts/third_party/native_files.json` (Prüfsumme je Datei) und "
        "`scripts/third_party/native_attribution.json`.\n")
    own_paths: dict[tuple[str, str, str], set[str]] = {}
    for row in rows:
        if row["kind"] == "own":  # je Plattform koennen mehrere gebundene Wheels dieselbe Datei tragen
            own_paths.setdefault((row["package"], row["version"], row["target"]), set()).add(row["path"])
    own = {key: len(paths) for key, paths in own_paths.items()}
    add("### 5.1 Eigene Erweiterungsmodule der Pakete\n")
    add("Aus dem Quelltext des jeweiligen Pakets gebaut; es gelten Lizenz und Lizenztexte des Pakets (Abschnitt 4).\n")
    add("| Paket | Version | Plattform | Dateien |")
    add("|---|---|---|---|")
    for (name, version, target), count in sorted(own.items()):
        add(f"| `{name}` | {version} | {_TARGET_LABEL[target]} | {count} |")
    add("")
    add("### 5.2 Mitgelieferte fremde Bibliotheken\n")
    add("| Paket | Version | Plattform | Datei | Bibliothek | Lizenz | Herkunft | Lizenztext |")
    add("|---|---|---|---|---|---|---|---|")
    bundled = {(r["package"], r["target"], r["path"]): r for r in rows if r["kind"] == "bundled"}
    for _key, row in sorted(bundled.items()):
        text = row["text"] if row["status"] == "ok" else f"**offen** ({row['text']})"
        add(f"| `{row['package']}` | {row['version']} | {_TARGET_LABEL[row['target']]} | `{row['path']}` | "
            f"{row['library']} | {row['license']} | {row['origin']} | {text} |")
    add("")
    pending = open_native(rows)
    add("### 5.3 Offene Lizenzbeilagen\n")
    if pending:
        add(f"Für {len(pending)} Dateien des Server-Images liefert das Binärpaket keinen Lizenztext mit. Ares erfindet "
            "keine Lizenztexte und übernimmt sie nicht ungeprüft aus anderen Quellen. Bis die Texte beiliegen oder "
            "die Bibliotheken aus dem Lieferumfang genommen sind, darf das Server-Image nicht an Dritte "
            f"weitergegeben werden (Auflage R-3 in `{LGPL_COMPLIANCE_DOC}`). Die Desktop-Auslieferung enthält "
            "keine dieser Dateien.\n")
        for row in pending:
            add(f"- `{row['path']}` ({row['library']}, {row['license']})")
    else:
        add("Keine.")
    add("")
    return out


# --- LGPL-Pakete als ersetzbare Dateien (Desktop) --------------------------------
def lgpl_import_names(dist) -> list[str]:
    top = set()
    for file in dist.files or []:
        first = file.parts[0]
        if first.endswith((".dist-info", ".data")) or first in ("..", "__pycache__"):
            continue
        top.add(first[:-3] if first.endswith(".py") else first.split(".")[0] if first.endswith((".pyd", ".so")) else first)
    return sorted(n for n in top if not n.endswith(".libs"))


def _external_imports(root: Path, own: set[str]) -> list[str]:
    """Absolute Importe der ausgelagerten Pakete (Standardbibliothek und Fremdpakete),
    damit PyInstaller sie in die EXE aufnimmt, obwohl es die Pakete selbst nicht analysiert."""
    found: set[str] = set()
    for source in sorted(root.rglob("*.py")):
        try:
            tree = ast.parse(source.read_text(encoding="utf-8", errors="replace"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                found.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                found.add(node.module)
    return sorted(m for m in found if m.split(".")[0] not in own and not m.startswith("_frozen"))


def rthook_top_level() -> tuple[str, ...]:
    """LGPL_TOP_LEVEL aus ares-backend/packaging_lgpl_rthook.py (ohne das Modul auszufuehren)."""
    tree = ast.parse((BACKEND / "packaging_lgpl_rthook.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "LGPL_TOP_LEVEL" for t in node.targets):
            return tuple(ast.literal_eval(node.value))
    raise SystemExit("LGPL_TOP_LEVEL fehlt in packaging_lgpl_rthook.py")


def lgpl_export(dest: Path, hook_dir: Path) -> dict:
    """Kopiert die LGPL-Pakete (Desktop) aus der laufenden Umgebung nach ``dest`` und
    schreibt nach ``hook_dir`` das Hilfsmodul mit ihren Importen. Gibt die Liste der
    Modulnamen zurueck, die PyInstaller NICHT einbetten darf."""
    from importlib import metadata
    inventory, texts = load_inventory()
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    excluded: list[str] = []
    lines = []
    for component in lgpl_python_components(inventory):
        dist = metadata.distribution(component["name"])
        if dist.version != component["version"]:
            raise SystemExit(f"{component['name']}: installiert {dist.version}, Lockdatei {component['version']}")
        for file in dist.files or []:
            if ".." in file.parts or "__pycache__" in file.parts or file.suffix == ".pyc":
                continue
            source = Path(dist.locate_file(file))
            if not source.is_file():
                continue
            target = dest / Path(*file.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
        names = lgpl_import_names(dist)
        excluded.extend(names)
        lines.append(f"  {component['name']} {component['version']} ({component['spdx']})\n"
                     f"    Ordner: {', '.join(names)}\n    Quelltext: {component['url']}\n"
                     f"    Paketindex: {component['package_url']}")
    own = set(excluded)
    hook_names = set(rthook_top_level())
    if own != hook_names:
        raise SystemExit(f"packaging_lgpl_rthook.LGPL_TOP_LEVEL {sorted(hook_names)} != ausgelagerte Pakete {sorted(own)}")
    imports = _external_imports(dest, own)
    hook_dir.mkdir(parents=True, exist_ok=True)
    shim = ["# Erzeugt von scripts/generate_third_party_notices.py lgpl-export. Wird nie ausgefuehrt:",
            "# nur damit PyInstaller die Importe der ausgelagerten LGPL-Pakete einbettet.", "try:"]
    shim += [f"    import {module}" for module in imports] or ["    pass"]
    shim += ["except ImportError:", "    pass", ""]
    _write(hook_dir / "ares_lgpl_dependencies.py", "\n".join(shim))
    for component in lgpl_python_components(inventory):
        for ref in component["texts"]:
            _write(dest / "LIZENZEN" / f"{component['name']}-{Path(ref['path']).name}", texts[ref["id"]])
    _write(dest / "LIZENZEN" / "GPL-3.0.txt", normalize_text(GPL3_TEXT.read_bytes()))
    _write(dest / "LIESMICH.txt", LGPL_README.format(packages="\n".join(lines)))
    return {"excluded_modules": sorted(set(excluded)), "packages": [c["name"] for c in lgpl_python_components(inventory)]}


RUNTIME_LICENSE_MARKER = "Microsoft Distributable Code"


def runtime_license_source() -> Path:
    return Path(sys.base_prefix) / "LICENSE.txt"


def export_runtime_license(dest: Path) -> dict:
    """Kopiert das Lizenzdokument der Python-Laufzeit des Builds unveraendert nach
    ``dest`` (neben die EXE). Es gehoert zur installierten Laufzeit und nennt deren
    eingebaute Bibliotheken; unter Windows auch die Bedingungen fuer die C/C++-Laufzeit
    von Microsoft. Fehlt es, bricht der Build ab (kein erfundener Ersatztext)."""
    source = runtime_license_source()
    if not source.is_file():
        raise SystemExit(f"Lizenzdokument der Python-Laufzeit fehlt: {source}")
    data = source.read_bytes()
    if sys.platform == "win32" and RUNTIME_LICENSE_MARKER.encode() not in data:
        raise SystemExit(f"{source}: Abschnitt «{RUNTIME_LICENSE_MARKER}» fehlt (C/C++-Laufzeit von Microsoft)")
    dest.mkdir(parents=True, exist_ok=True)
    (dest / RUNTIME_LICENSE_NAME).write_bytes(data)
    return {"file": RUNTIME_LICENSE_NAME, "sha256": hashlib.sha256(data).hexdigest(), "source": str(source)}


LGPL_README = """Ares: Bibliotheken unter der GNU Lesser General Public License (LGPL)
=====================================================================

Dieser Ordner enthält die Bibliotheken, die Ares unter der LGPL nutzt. Sie sind
unverändert und bewusst NICHT in ares-api.exe eingebettet, damit Sie sie durch
eine geänderte Fassung ersetzen können:

{packages}

So ersetzen Sie eine Bibliothek
-------------------------------
1. Ares beenden.
2. Die eigene Fassung für CPython 3.12 (Windows x64) bauen oder beziehen. Sie
   muss dieselben Schnittstellen anbieten wie die hier liegende Version.
3. Den Paketordner (und den zugehörigen Ordner *.dist-info) in diesem
   Verzeichnis durch die eigene Fassung ersetzen.
4. Ares starten. Ares lädt die genannten Pakete ausschliesslich aus diesem
   Ordner. Fehlt ein Paket oder passt es nicht, meldet Ares beim Start bzw. bei
   der betroffenen Funktion einen Fehler; die Originaldateien stellen den
   Auslieferungszustand wieder her.

Für geänderte Bibliotheken leistet der Hersteller von Ares keine Gewähr.

Lizenztexte: Ordner LIZENZEN (LGPL, dazu GPL als Bezugstext) sowie
THIRD_PARTY_NOTICES.md im übergeordneten Ordner.
"""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command")
    p_collect = sub.add_parser("collect")
    p_collect.add_argument("--cache", type=Path, required=True, help="Ablage fuer heruntergeladene Artefakte")
    sub.add_parser("render")
    sub.add_parser("check")
    p_native = sub.add_parser("collect-native")
    p_native.add_argument("--cache", type=Path, required=True, help="Ablage fuer heruntergeladene Artefakte")
    p_report = sub.add_parser("native-report")
    p_report.add_argument("--json", action="store_true")
    p_runtime = sub.add_parser("runtime-license")
    p_runtime.add_argument("--dest", type=Path, required=True)
    p_export = sub.add_parser("lgpl-export")
    p_export.add_argument("--dest", type=Path, required=True)
    p_export.add_argument("--hook-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    command = args.command or "render"
    if command == "collect":
        collect(args.cache)
        command = "render"
    if command == "collect-native":
        collect_native(args.cache)
        command = "render"
    if command == "runtime-license":
        print(json.dumps(export_runtime_license(args.dest)))
        return 0
    if command == "native-report":
        inventory, texts = load_inventory()
        rows, problems = attribute_native(inventory, texts, *load_native())
        if args.json:
            print(json.dumps({"rows": rows, "problems": problems}, ensure_ascii=False, indent=1))
        else:
            for row in rows:
                if row["kind"] == "bundled":
                    print(f"{row['target']:8} {row['package']:16} {row['path']:70} {row['library']} | {row['license']} | {row['status']}")
            own = sum(1 for row in rows if row["kind"] == "own")
            print(f"{len(rows)} native Dateien, davon {own} eigene Erweiterungsmodule, "
                  f"{len(open_native(rows))} offene Beilagen, {len(problems)} Problem(e)")
            for problem in problems:
                print(problem)
        return 1 if problems else 0
    if command == "lgpl-export":
        print(json.dumps(lgpl_export(args.dest, args.hook_dir)))
        return 0
    inventory, texts = load_inventory()
    if command == "render":
        _write(NOTICES, render(inventory, texts))
        print(f"{NOTICES.relative_to(REPO).as_posix()} geschrieben ({len(inventory['components'])} Pakete)")
        return 0
    problems = check(inventory, texts)
    for problem in problems:
        print(problem)
    print("OK" if not problems else f"{len(problems)} Problem(e)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
