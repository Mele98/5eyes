"""H-226 B9 (AC-63, C-H274-04): Build-Kontext des Server-Images und Geheimnis-Scan.

Der Build-Kontext wird wie von Docker aus dem Dateisystem bestimmt (nicht aus
``git ls-files``): jede Datei unter dem Repository, die ``.dockerignore``
zulaesst -- auch unversionierte. ``.dockerignore``-Regeln: ``#`` Kommentar,
``!`` Ausnahme, ``*``/``?`` innerhalb eines Pfadteils, ``**`` ueber Pfadteile,
die letzte passende Regel gilt, eine passende Verzeichnisregel gilt fuer den
ganzen Teilbaum.

Gescannt wird jede Datei byteweise (auch Bilder, Schriften, PDF); ZIP-basierte
Formate (zip, xlsx, docx, jar ...) werden rekursiv und begrenzt entpackt. Eine
unlesbare Datei oder ein zu grosses/zu tief geschachteltes Archiv ist ein
Befund, nie ein stilles Auslassen. Platzhalter sind nur als exakte Werte bzw.
Syntaxformen (``${VAR}``, ``<wert>``) erlaubt, nie per Praefix.

    python scripts/build_context_manifest.py                 # Manifest (Pfad + SHA-256)
    python scripts/build_context_manifest.py --compare DIR   # Manifest == exportierter Kontext?
    python scripts/build_context_manifest.py --scan [DIR]    # Geheimnis-Scan (Kontext oder DIR)

In der CI exportiert ``docker buildx build -o type=local`` den tatsaechlichen
Kontext (``FROM scratch`` + ``COPY . /``); ``--compare`` bindet das Manifest
bytegenau daran, ``--scan`` durchsucht genau diese Dateien.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import sys
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

PATTERNS = {
    "private_key": re.compile(rb"-----BEGIN (?:RSA |EC |OPENSSH |DSA |ENCRYPTED )?PRIVATE KEY-----"),
    "url_credentials": re.compile(
        rb"[a-z][a-z0-9+.-]*://[A-Za-z0-9._%-]+:(?!\{|\$|<|\*|\[)[^/\s@'\"]{6,}@[A-Za-z0-9.-]+"),
    "aws_key": re.compile(rb"\bAKIA[0-9A-Z]{16}\b"),
    "github_token": re.compile(rb"\bgh[pousr]_[A-Za-z0-9]{30,}\b"),
    "jwt": re.compile(rb"\beyJ[A-Za-z0-9_-]{15,}\.eyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{20,}"),
    "assigned_secret": re.compile(
        rb"(?i)\b(?:secret_key|client_secret|api_key|password|db_key|tenant_master_kek)\s*[:=]\s*[\"']"
        rb"([A-Za-z0-9+/=_.-]{16,})[\"']"),
}
# Exakte, bewusst unechte Werte (keine Praefix-Regel).
PLACEHOLDER_VALUES = frozenset({b"test-password-not-real"})
ZIP_SUFFIXES = (".zip", ".xlsx", ".xlsm", ".docx", ".pptx", ".jar", ".whl", ".odt", ".ods")
MAX_ARCHIVE_DEPTH = 3
MAX_ARCHIVE_MEMBER_BYTES = 50 * 1024 * 1024


def _rules(repo: Path) -> list[tuple[bool, re.Pattern[str], str]]:
    rules = []
    for raw in (repo / ".dockerignore").read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        negate = line.startswith("!")
        pattern = line[1:] if negate else line
        pattern = pattern.strip().lstrip("/").rstrip("/")
        regex = ""
        i = 0
        while i < len(pattern):
            if pattern.startswith("**/", i):
                regex += "(?:.*/)?"
                i += 3
            elif pattern.startswith("**", i):
                regex += ".*"
                i += 2
            elif pattern[i] == "*":
                regex += "[^/]*"
                i += 1
            elif pattern[i] == "?":
                regex += "[^/]"
                i += 1
            else:
                regex += re.escape(pattern[i])
                i += 1
        literal = re.split(r"[*?\[]", pattern, maxsplit=1)[0]
        rules.append((negate, re.compile(regex + r"(?:/.*)?"), literal))
    return rules


def _excluded(rel: str, rules) -> bool:
    excluded = False
    for negate, regex, _literal in rules:
        if regex.fullmatch(rel):
            excluded = not negate
    return excluded


def context_files(repo: Path = REPO) -> list[str]:
    """Relative Pfade (POSIX) aller Dateien des Build-Kontexts, sortiert."""
    rules = _rules(repo)
    negations = [literal for negate, _regex, literal in rules if negate]
    out = []
    for dirpath, dirnames, filenames in os.walk(repo):
        rel_dir = Path(dirpath).relative_to(repo).as_posix()
        rel_dir = "" if rel_dir == "." else rel_dir
        kept = []
        for name in sorted(dirnames):
            rel = f"{rel_dir}/{name}" if rel_dir else name
            if rel == ".git":
                continue
            if _excluded(rel, rules) and not any(n.startswith(rel + "/") or n == rel for n in negations):
                continue
            kept.append(name)
        dirnames[:] = kept
        for name in filenames:
            rel = f"{rel_dir}/{name}" if rel_dir else name
            if not _excluded(rel, rules):
                out.append(rel)
    return sorted(out)


def manifest(root: Path, files: list[str]) -> list[str]:
    return [f"{hashlib.sha256((root / rel).read_bytes()).hexdigest()}  {rel}" for rel in files]


def scan_bytes(data: bytes) -> list[str]:
    hits = []
    for name, pattern in PATTERNS.items():
        for match in pattern.finditer(data):
            if name == "assigned_secret" and match.group(1) in PLACEHOLDER_VALUES:
                continue
            hits.append(name)
            break
    return sorted(set(hits))


def scan_text(text: str) -> list[str]:
    return scan_bytes(text.encode("utf-8"))


def scan_file(name: str, data: bytes, depth: int = 0) -> list[str]:
    """Befunde einer Datei (rekursiv in ZIP-Archive); Archivfehler sind Befunde."""
    findings = [f"{name}: {hit}" for hit in scan_bytes(data)]
    if name.lower().endswith(ZIP_SUFFIXES) or data[:4] == b"PK\x03\x04":
        if depth >= MAX_ARCHIVE_DEPTH:
            return findings + [f"{name}: archive_too_deep"]
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                for info in archive.infolist():
                    if info.is_dir():
                        continue
                    if info.file_size > MAX_ARCHIVE_MEMBER_BYTES:
                        findings.append(f"{name}!{info.filename}: archive_member_too_large")
                        continue
                    findings += scan_file(f"{name}!{info.filename}", archive.read(info), depth + 1)
        except (zipfile.BadZipFile, RuntimeError, NotImplementedError) as exc:
            if name.lower().endswith(ZIP_SUFFIXES):
                findings.append(f"{name}: archive_unreadable ({type(exc).__name__})")
    return findings


def scan_tree(root: Path, files: list[str]) -> list[str]:
    findings = []
    for rel in files:
        try:
            data = (root / rel).read_bytes()
        except OSError as exc:
            findings.append(f"{rel}: unreadable ({type(exc).__name__})")
            continue
        findings += scan_file(rel, data)
    return findings


def _files_under(directory: Path) -> list[str]:
    return sorted(p.relative_to(directory).as_posix() for p in directory.rglob("*") if p.is_file())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--compare", type=Path, help="exportierter Build-Kontext (Verzeichnis)")
    parser.add_argument("--scan", nargs="?", const="", default=None, help="Geheimnis-Scan (Kontext oder DIR)")
    args = parser.parse_args(argv)
    files = context_files()
    if args.compare is not None:
        expected, actual = manifest(REPO, files), manifest(args.compare, _files_under(args.compare))
        missing, extra = sorted(set(expected) - set(actual)), sorted(set(actual) - set(expected))
        print(json.dumps({"files": len(expected), "missing_in_export": missing, "unexpected_in_export": extra},
                         indent=1))
        return 0 if not missing and not extra else 1
    if args.scan is not None:
        root = Path(args.scan) if args.scan else REPO
        findings = scan_tree(root, _files_under(root) if args.scan else files)
        print(json.dumps({"files": len(_files_under(root) if args.scan else files), "findings": findings},
                         indent=1))
        return 0 if not findings else 1
    print("\n".join(manifest(REPO, files)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
