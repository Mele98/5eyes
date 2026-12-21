"""H-226 B9 (AC-63, C-H274-04): keine Geheimnisse im Build-Kontext des Server-Images.

Der Kontext wird wie von Docker aus dem Dateisystem und ``.dockerignore``
bestimmt (``scripts/build_context_manifest.py``), also auch mit unversionierten
Dateien; gescannt wird jede Datei byteweise, ZIP-Formate rekursiv. In der CI
(``container_build.yml``) wird derselbe Scan auf den von Docker exportierten
Kontext angewandt und das Manifest bytegenau daran gebunden.

Gegenproben: jedes Muster wird erkannt; Platzhalter nur als exakte Werte bzw.
Syntaxformen; eine unversionierte Kanariendatei im Kontext, ein Geheimnis in
einem Bild bzw. in einem verschachtelten Archiv werden gefunden; Dateien, die
``.dockerignore`` ausschliesst, gehoeren nicht zum Kontext.
"""
from __future__ import annotations

import importlib.util
import io
import zipfile
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent

# Wurzeln, die .dockerignore wieder zulaesst (Positivkontrolle gegen die Datei).
_INCLUDED = ("ares-backend/", "ares-desktop/frontend/")
# Keine eigenen Ausnahmen: was im Kontext liegt, wird gescannt.
_EXCLUDED_SUFFIXES = ()

_spec = importlib.util.spec_from_file_location("build_context_manifest",
                                               BACKEND / "scripts" / "build_context_manifest.py")
manifest = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(manifest)
PATTERNS = manifest.PATTERNS


def scan(text: str) -> list[str]:
    return manifest.scan_text(text)


def test_no_secret_in_the_build_context():
    files = manifest.context_files(REPO)
    assert len(files) > 100  # Positivkontrolle: der Build-Kontext wurde wirklich gelesen
    assert all(rel.startswith(_INCLUDED) for rel in files)
    assert not [rel for rel in files if rel.startswith(("ares-backend/tests/", "ares-backend/container/"))]
    findings = manifest.scan_tree(REPO, files)
    assert not findings, "\n".join(findings)


@pytest.mark.parametrize("sample,name", [
    ("-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----", "private_key"),
    ("DATABASE_URL=postgresql://ares:Sup3rGeheim77@db.bank.example/ares", "url_credentials"),
    ("key = 'AKIAABCDEFGHIJKLMNOP'", "aws_key"),
    ("token ghp_" + "a1B2c3D4" * 5, "github_token"),
    ("eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIiwibmFtZSI6IkEifQ.c2lnbmF0dXJlc2lnbmF0dXJlc2ln",
     "jwt"),
    ("SECRET_KEY = 'q8Zr4mX2pL9vN3kT7wB1yC6'", "assigned_secret"),
    # frueher per Praefix ausgenommen: kein Praefix macht einen Wert harmlos
    ("SECRET_KEY = 'x9Qv7Lm2Np4Rs6Tu8Wy0Za1B'", "assigned_secret"),
    ("password = 'test9Qv7Lm2Np4Rs6Tu8W'", "assigned_secret"),
    ("api_key: 'example-9Qv7Lm2Np4Rs6Tu8W'", "assigned_secret"),
])
def test_scanner_detects_every_pattern(sample, name):
    assert name in scan(sample)


@pytest.mark.parametrize("sample", [
    "postgresql+psycopg://user:${ARES_DB_PASSWORD}@db/ares", "SECRET_KEY = settings.secret_key",
    "password='test-password-not-real'", "DATABASE_URL: postgresql://<rolle>:<passwort>@host/db",
])
def test_scanner_ignores_exact_placeholders_only(sample):
    assert scan(sample) == []


def _context_repo(tmp_path: Path) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / ".dockerignore").write_text((REPO / ".dockerignore").read_text(encoding="utf-8"),
                                            encoding="utf-8")
    for rel in ("ares-backend/main.py", "ares-backend/tests/test_x.py", "ares-backend/container/Dockerfile",
                "ares-backend/.env", "ares-backend/x.db", "other/readme.md", "ares-desktop/frontend/app.js",
                "ares-desktop/frontend/reporting/node_modules/lib.js", "ares-backend/a/__pycache__/m.pyc",
                "ares-backend/ci-out/selection/shard-1.txt", "ares-backend/.pytest_cache/v/x"):
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("harmlos", encoding="utf-8")
    return tmp_path


def test_context_follows_dockerignore_like_docker(tmp_path):
    repo = _context_repo(tmp_path)
    assert manifest.context_files(repo) == ["ares-backend/main.py", "ares-desktop/frontend/app.js"]


def test_untracked_canary_binary_and_nested_archive_are_found(tmp_path):
    """Unversionierte Datei, Geheimnis in einem Bild und in einem Archiv im
    Archiv: alle werden erkannt (kein git ls-files, keine Typ-Ausnahmen)."""
    repo = _context_repo(tmp_path)
    (repo / "ares-backend/kanarie.env.txt").write_text("SECRET_KEY = 'q8Zr4mX2pL9vN3kT7wB1yC6'", encoding="utf-8")
    (repo / "ares-backend/assets").mkdir()
    (repo / "ares-backend/assets/logo.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
                                                       + b"AKIAABCDEFGHIJKLMNOP" + b"\xff" * 8)
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as archive:
        archive.writestr("xl/secret.txt", "-----BEGIN PRIVATE KEY-----")
    outer = io.BytesIO()
    with zipfile.ZipFile(outer, "w") as archive:
        archive.writestr("inner.xlsx", inner.getvalue())
    (repo / "ares-backend/assets/bericht.zip").write_bytes(outer.getvalue())
    (repo / "ares-backend/assets/kaputt.xlsx").write_bytes(b"PK\x03\x04 kein Archiv")
    findings = manifest.scan_tree(repo, manifest.context_files(repo))
    assert "ares-backend/kanarie.env.txt: assigned_secret" in findings
    assert "ares-backend/assets/logo.png: aws_key" in findings
    assert "ares-backend/assets/bericht.zip!inner.xlsx!xl/secret.txt: private_key" in findings
    assert any(f.startswith("ares-backend/assets/kaputt.xlsx: archive_unreadable") for f in findings)


def test_manifest_comparison_detects_any_difference(tmp_path):
    repo = _context_repo(tmp_path / "repo")
    export = tmp_path / "export"
    for rel in manifest.context_files(repo):
        (export / rel).parent.mkdir(parents=True, exist_ok=True)
        (export / rel).write_bytes((repo / rel).read_bytes())
    files = manifest.context_files(repo)
    same = manifest.manifest(export, manifest._files_under(export))
    assert manifest.manifest(repo, files) == same
    (export / "ares-backend/main.py").write_text("veraendert", encoding="utf-8")
    assert manifest.manifest(repo, files) != manifest.manifest(export, manifest._files_under(export))
