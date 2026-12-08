"""H-226 B9 (AC-63): keine Geheimnisse in Dateien, die ins Server-Image gelangen.

Ergaenzt ``test_h226_b1c_container`` (Allowlist des Build-Kontexts, keine
geheimnisartigen ARG/ENV): jede versionierte Datei, die der Build-Kontext
zulaesst, wird auf private Schluessel, Zugangsdaten in URLs, Cloud-Schluessel,
JWTs und fest eingetragene Geheimniswerte durchsucht. Die Gegenprobe belegt,
dass der Scanner jedes Muster erkennt.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent

# Wie .dockerignore: erlaubt sind ares-backend/ und ares-desktop/frontend/ ohne
# diese Teilbaeume bzw. Endungen.
_INCLUDED = ("ares-backend/", "ares-desktop/frontend/")
_EXCLUDED_PREFIXES = ("ares-backend/tests/", "ares-backend/logs/", "ares-backend/container/",
                      "ares-desktop/frontend/reporting/node_modules/", "ares-desktop/frontend/reporting/dist/")
_EXCLUDED_SUFFIXES = (".pyc", ".db", ".sqlite", ".sqlite3", ".key", ".pem", ".png", ".jpg", ".jpeg", ".gif",
                      ".ico", ".woff", ".woff2", ".ttf", ".pdf", ".xlsx", ".zip")

PATTERNS = {
    "private_key": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |ENCRYPTED )?PRIVATE KEY-----"),
    "url_credentials": re.compile(r"[a-z][a-z0-9+.-]*://[A-Za-z0-9._%-]+:(?!\{|\$|<|\*|\[)[^/\s@'\"]{6,}@[A-Za-z0-9.-]+"),
    "aws_key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "github_token": re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"),
    "jwt": re.compile(r"\beyJ[A-Za-z0-9_-]{15,}\.eyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{20,}"),
    "assigned_secret": re.compile(
        r"(?i)\b(secret_key|client_secret|api_key|password|db_key|tenant_master_kek)\s*[:=]\s*[\"']"
        r"(?![\"'])(?!(?:x|test|dummy|example|changeme|placeholder|\$\{))[A-Za-z0-9+/=_-]{16,}[\"']"),
}


def _image_files() -> list[Path]:
    listed = subprocess.run(["git", "ls-files", *_INCLUDED], cwd=REPO, capture_output=True, text=True,
                            check=True).stdout.splitlines()
    return [REPO / rel for rel in listed
            if not rel.startswith(_EXCLUDED_PREFIXES) and not rel.endswith(_EXCLUDED_SUFFIXES)
            and "__pycache__" not in rel and not Path(rel).name.startswith(".env")]


def scan(text: str) -> list[str]:
    return sorted(name for name, pattern in PATTERNS.items() if pattern.search(text))


def test_no_secret_in_any_file_that_enters_the_image():
    findings = []
    files = _image_files()
    assert len(files) > 100  # Positivkontrolle: der Build-Kontext wurde wirklich gelesen
    for path in files:
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        hits = scan(text)
        if hits:
            findings.append(f"{path.relative_to(REPO)}: {hits}")
    assert not findings, "\n".join(findings)


@pytest.mark.parametrize("sample,name", [
    ("-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----", "private_key"),
    ("DATABASE_URL=postgresql://ares:Sup3rGeheim77@db.bank.example/ares", "url_credentials"),
    ("key = 'AKIAABCDEFGHIJKLMNOP'", "aws_key"),
    ("token ghp_" + "a1B2c3D4" * 5, "github_token"),
    ("eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIiwibmFtZSI6IkEifQ.c2lnbmF0dXJlc2lnbmF0dXJlc2ln",
     "jwt"),
    ("SECRET_KEY = 'q8Zr4mX2pL9vN3kT7wB1yC6'", "assigned_secret"),
])
def test_scanner_detects_every_pattern(sample, name):
    assert name in scan(sample)


@pytest.mark.parametrize("sample", [
    "postgresql+psycopg://user:${ARES_DB_PASSWORD}@db/ares", "SECRET_KEY = settings.secret_key",
    "password='test-password-not-real'", "DATABASE_URL: postgresql://<rolle>:<passwort>@host/db",
])
def test_scanner_ignores_placeholders(sample):
    assert scan(sample) == []
