"""H-222 / C-G1-05 (SG1-C): Packaging installiert nur exakt aufgeloeste Artefakte mit Hashes.

- requirements-release.lock enthaelt jede Laufzeit- und Build-Pin aus
  requirements.txt/requirements-build.txt in derselben Version (Gleichstand);
- jeder Eintrag der Lockdatei traegt mindestens einen SHA-256-Hash;
- der Windows-Packaging-Job installiert ausschliesslich mit --require-hashes aus
  der Lockdatei, und Testwerkzeuge kommen erst NACH dem Build in die Umgebung.
"""
from __future__ import annotations

import re
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
LOCK = BACKEND / "requirements-release.lock"
PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?==([^\s;\\]+)")


def _canon(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _pins(path: Path) -> dict[str, str]:
    pins = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        match = PIN.match(line)
        if match:
            pins[_canon(match.group(1))] = match.group(2)
    return pins


def _lock_entries() -> dict[str, tuple[str, int]]:
    entries: dict[str, tuple[str, int]] = {}
    current = None
    for raw in LOCK.read_text(encoding="utf-8").splitlines():
        match = PIN.match(raw)
        if match:
            current = _canon(match.group(1))
            entries[current] = (match.group(2), 0)
        elif current and raw.strip().startswith("--hash=sha256:"):
            version, hashes = entries[current]
            assert re.fullmatch(r"--hash=sha256:[0-9a-f]{64}( \\)?", raw.strip()), raw
            entries[current] = (version, hashes + 1)
    return entries


def test_lock_pins_every_runtime_and_build_requirement_in_the_same_version():
    lock = _lock_entries()
    for source in ("requirements.txt", "requirements-build.txt"):
        for name, version in _pins(BACKEND / source).items():
            assert name in lock, f"{name} aus {source} fehlt in requirements-release.lock"
            assert lock[name][0] == version, f"{name}: {source} {version} != Lock {lock[name][0]} (Lock neu erzeugen)"


def test_every_lock_entry_is_hash_bound():
    lock = _lock_entries()
    assert len(lock) > 40
    unhashed = sorted(name for name, (_v, hashes) in lock.items() if hashes == 0)
    assert unhashed == []


def test_packaging_job_installs_only_hash_bound_and_builds_without_test_tools():
    text = (ROOT / ".github" / "workflows" / "packaging_smoke.yml").read_text(encoding="utf-8")
    assert "pip install --require-hashes -r requirements-release.lock" in text
    assert "pip install -r requirements.txt" not in text
    pack = text.index("run: npm run pack")
    dev = text.index("pip install -r requirements-dev.txt")
    assert dev > pack, "Testwerkzeuge erst nach dem Build installieren"
    assert text.index("python scripts/release_evidence.py") < dev


def test_dependency_audit_scans_the_exact_release_lock():
    text = (ROOT / ".github" / "workflows" / "dependency_audit.yml").read_text(encoding="utf-8")
    assert "pip-audit -r ares-backend/requirements-release.lock --require-hashes --disable-pip" in text

