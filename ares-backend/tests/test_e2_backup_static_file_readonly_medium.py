"""E-2 (H-284): Sicherungen einer WAL-Datenbank ohne Begleitdateien lesen.

Befund (Nachweis mit der gepackten EXE, Auditbericht E-1 bis E-3 vom 14.12.2026):
die produktive Datenbank laeuft im WAL-Modus, die Sicherung traegt diesen
Vermerk im Dateikopf. Jedes Oeffnen der Sicherung nur mit ``mode=ro`` legte
``-shm``/``-wal`` neben ihr an:

* jede Sicherung hinterliess zwei verwaiste ``*.partial-shm``/``*.partial-wal``
  im Sicherungsordner, die weder Aufraeumen noch Aufbewahrungsregel kannten;
* eine Sicherung auf einem schreibgeschuetzten Medium liess sich gar nicht
  oeffnen ("unable to open database file") -- der Restore brach ab;
* auf einem beschreibbaren Medium schrieb der Restore neben die Sicherung.

Die bisherigen Backup-Tests saeen ihre Quelle im Rollback-Modus und sahen das nie.
"""
from __future__ import annotations

import os
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from services import backup as backup_mod  # noqa: E402
from services.backup import backup_database, restore_database  # noqa: E402

ALLOWED_SUFFIXES = (".db", ".db.sha256", ".db.json", ".db.hmac256")


def _seed_wal_db(path: Path, rows: int = 40) -> None:
    """Quelle wie die produktive Datenbank: WAL-Modus (database.attach_sqlite_pragmas)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    try:
        assert conn.execute("PRAGMA journal_mode = WAL").fetchone()[0].lower() == "wal"
        conn.execute("CREATE TABLE clients (id INTEGER PRIMARY KEY, name TEXT NOT NULL)")
        conn.executemany("INSERT INTO clients (id, name) VALUES (?, ?)",
                         [(i, f"Kunde {i} (synthetisch)") for i in range(rows)])
        conn.commit()
    finally:
        conn.close()


def _names(directory: Path) -> list[str]:
    return sorted(p.name for p in directory.iterdir())


def _count(path: Path) -> int:
    conn = sqlite3.connect(str(path))
    try:
        return conn.execute("SELECT count(*) FROM clients").fetchone()[0]
    finally:
        conn.close()


def _medium(tmp_path: Path, backup) -> Path:
    """Was ein Betreiber auf den Datentraeger legt: Sicherung und ihre Begleitdateien."""
    medium = tmp_path / "medium"
    medium.mkdir()
    for f in backup.path.parent.iterdir():
        if f.name.startswith(backup.path.name) and f.name.endswith(ALLOWED_SUFFIXES):
            (medium / f.name).write_bytes(f.read_bytes())
    return medium


class _WriteProtected:
    """Verzeichnis wirklich schreibgeschuetzt (keine neuen Dateien)."""

    def __init__(self, directory: Path):
        self.directory = directory
        self.user = os.environ.get("USERNAME", "")

    def __enter__(self):
        if os.name == "nt":
            done = subprocess.run(["icacls", str(self.directory), "/deny", f"{self.user}:(OI)(CI)(WD,AD,DC)"],
                                  capture_output=True, check=False)
            if done.returncode != 0:
                pytest.skip("Schreibschutz per icacls nicht setzbar")
        else:
            if os.geteuid() == 0:
                pytest.skip("root ignoriert den Schreibschutz")
            os.chmod(self.directory, stat.S_IRUSR | stat.S_IXUSR)
        try:
            (self.directory / "probe.tmp").write_bytes(b"x")
        except OSError:
            return self
        self.__exit__(None, None, None)
        pytest.skip("Schreibschutz in dieser Umgebung nicht wirksam")

    def __exit__(self, *_exc):
        if os.name == "nt":
            subprocess.run(["icacls", str(self.directory), "/remove:d", self.user], capture_output=True, check=False)
        else:
            os.chmod(self.directory, stat.S_IRWXU)


def test_backup_of_wal_database_leaves_no_journal_files(tmp_path: Path):
    src = tmp_path / "live" / "ares.db"
    _seed_wal_db(src)
    backups = tmp_path / "backups"

    result = backup_database(backups, source_db_path=src)

    # Der Vermerk im Dateikopf bleibt (Bytes 1:1 zur Quelle): Lese-/Schreibversion 2 = WAL.
    assert result.path.read_bytes()[18:20] == b"\x02\x02"
    stray = [n for n in _names(backups) if not n.endswith(ALLOWED_SUFFIXES)]
    assert stray == [], f"Begleitdateien neben der Sicherung: {stray}"


def test_restore_writes_nothing_next_to_the_backup(tmp_path: Path):
    src = tmp_path / "live" / "ares.db"
    _seed_wal_db(src, rows=17)
    result = backup_database(tmp_path / "backups", source_db_path=src)
    medium = _medium(tmp_path, result)
    before = _names(medium)

    restore_database(medium / result.path.name, target_db_path=tmp_path / "pc2" / "ares.db")

    assert _names(medium) == before
    assert _count(tmp_path / "pc2" / "ares.db") == 17


def test_restore_from_write_protected_medium(tmp_path: Path):
    src = tmp_path / "live" / "ares.db"
    _seed_wal_db(src, rows=23)
    result = backup_database(tmp_path / "backups", source_db_path=src)
    medium = _medium(tmp_path, result)
    target = tmp_path / "pc2" / "ares.db"

    with _WriteProtected(medium):
        outcome = restore_database(medium / result.path.name, target_db_path=target)

    assert outcome.hash_verified is True
    assert _count(target) == 23


def test_integrity_check_of_legacy_backup_with_stale_journal_files(tmp_path: Path):
    """Altbestand: neben der Sicherung liegen ``-shm``/leeres ``-wal`` einer
    frueheren Version. Sie stoeren die Pruefung nicht und werden nicht veraendert."""
    src = tmp_path / "live" / "ares.db"
    _seed_wal_db(src)
    result = backup_database(tmp_path / "backups", source_db_path=src)
    wal = result.path.with_name(result.path.name + "-wal")
    shm = result.path.with_name(result.path.name + "-shm")
    wal.write_bytes(b"")
    shm.write_bytes(b"\x00" * 32768)

    assert backup_mod._integrity_check_ok(result.path) is True
    assert wal.read_bytes() == b"" and shm.read_bytes() == b"\x00" * 32768


def _raw_copy_with_pending_wal(tmp_path: Path, rows: int = 50) -> Path:
    """Rohkopie einer laufenden WAL-Datenbank: Tabelle in der Hauptdatei, alle
    Zeilen noch im ``-wal`` (Reviewer-Reproducer probe_1054_wal_and_uri.py)."""
    live = tmp_path / "live-raw" / "ares.db"
    live.parent.mkdir(parents=True)
    conn = sqlite3.connect(str(live))
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA wal_autocheckpoint = 0")
        conn.execute("CREATE TABLE clients (id INTEGER PRIMARY KEY, name TEXT NOT NULL)")
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.executemany("INSERT INTO clients (id, name) VALUES (?, ?)", [(i, "k") for i in range(rows)])
        conn.commit()
        raw = tmp_path / "raw"
        raw.mkdir()
        (raw / "copy.db").write_bytes(live.read_bytes())
        (raw / "copy.db-wal").write_bytes(Path(str(live) + "-wal").read_bytes())
    finally:
        conn.close()
    assert (raw / "copy.db-wal").stat().st_size > 0
    return raw / "copy.db"


def test_restore_refuses_source_with_non_empty_wal(tmp_path: Path):
    """Auflage der Abnahme vom 15.12.2026: ``immutable=1`` liest ohne WAL. Vorher
    spielte der Restore 0 von 50 Zeilen ein und meldete Erfolg."""
    source = _raw_copy_with_pending_wal(tmp_path)
    target = tmp_path / "pc2" / "ares.db"
    _seed_wal_db(target, rows=7)
    before = target.read_bytes()

    with pytest.raises(ValueError) as excinfo:
        restore_database(source, target_db_path=target, verify_hash=False, verify_hmac=False)

    message = str(excinfo.value)
    assert "copy.db-wal" in message and "Lösung" in message
    assert "mit Ares erstellen" in message and "zusammenführen" in message
    assert target.read_bytes() == before  # Ziel unberuehrt
    assert _names(source.parent) == ["copy.db", "copy.db-wal"]  # nichts neben der Quelle


def test_restore_after_wal_was_merged_restores_all_rows(tmp_path: Path):
    """Der in der Meldung genannte Ausweg funktioniert: WAL zusammenfuehren, dann
    stellt der Restore alle 50 Zeilen wieder her."""
    source = _raw_copy_with_pending_wal(tmp_path)
    conn = sqlite3.connect(str(source))
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        conn.close()
    target = tmp_path / "pc2" / "ares.db"
    restore_database(source, target_db_path=target, verify_hash=False, verify_hmac=False)
    assert _count(target) == 50


def test_static_read_refuses_non_empty_wal_everywhere(tmp_path: Path):
    """Jede Stelle, die eine ruhende Datei mit ``immutable=1`` liest, lehnt ab --
    auch die Integritaetspruefung meldet nicht "ok" fuer den Stand ohne WAL."""
    source = _raw_copy_with_pending_wal(tmp_path)
    with pytest.raises(ValueError, match="Protokolldatei"):
        backup_mod._integrity_check_ok(source)


def test_next_backup_removes_orphaned_partial_journal_files(tmp_path: Path):
    src = tmp_path / "live" / "ares.db"
    _seed_wal_db(src)
    backups = tmp_path / "backups"
    backups.mkdir()
    orphan_shm = backups / "ares-backup-20260101-000000.db.abcd1234.partial-shm"
    orphan_wal = backups / "ares-backup-20260101-000000.db.abcd1234.partial-wal"
    orphan_shm.write_bytes(b"\x00" * 32768)
    orphan_wal.write_bytes(b"")
    kept_wal = backups / "ares-backup-20260101-000001.db.abcd9999.partial-wal"
    kept_wal.write_bytes(b"inhalt")  # ein WAL mit Inhalt wird nie still verworfen

    backup_database(backups, source_db_path=src)

    assert not orphan_shm.exists() and not orphan_wal.exists()
    assert kept_wal.exists()


def test_prune_removes_stale_journal_files_of_the_pruned_backup(tmp_path: Path):
    from datetime import datetime, timedelta, timezone

    src = tmp_path / "live" / "ares.db"
    _seed_wal_db(src)
    backups = tmp_path / "backups"
    old = backup_database(backups, source_db_path=src,
                          timestamp=datetime(2026, 1, 1, 3, 0, 0, tzinfo=timezone.utc), keep_minimum=0)
    stale = [old.path.with_name(old.path.name + suffix) for suffix in ("-wal", "-shm")]
    stale[0].write_bytes(b"")
    stale[1].write_bytes(b"\x00" * 32768)
    past = (datetime.now(timezone.utc) - timedelta(days=90)).timestamp()
    os.utime(old.path, (past, past))

    backup_database(backups, source_db_path=src, retain_days=30, keep_minimum=1)

    assert not old.path.exists()
    assert [p.name for p in stale if p.exists()] == []


def test_sqlcipher_restore_from_write_protected_medium(tmp_path: Path, monkeypatch):
    """Dasselbe mit echter Verschluesselung (Desktop-Installation): Sicherung einer
    SQLCipher-Datenbank im WAL-Modus vom schreibgeschuetzten Medium zurueckspielen."""
    sqlcipher3 = pytest.importorskip("sqlcipher3")
    import database
    from config import settings

    key = "e2" * 32
    monkeypatch.setattr(settings, "db_use_sqlcipher", True)

    def connect(path: Path):
        conn = sqlcipher3.connect(str(path))
        database.apply_sqlcipher_key(conn, key)
        return conn

    src = tmp_path / "live" / "ares.db"
    src.parent.mkdir()
    conn = connect(src)
    try:
        assert conn.execute("PRAGMA journal_mode = WAL").fetchone()[0].lower() == "wal"
        conn.execute("CREATE TABLE clients (id INTEGER PRIMARY KEY, name TEXT NOT NULL)")
        conn.executemany("INSERT INTO clients (id, name) VALUES (?, ?)", [(i, f"Kunde {i}") for i in range(11)])
        conn.commit()
    finally:
        conn.close()
    assert src.read_bytes()[:15] != b"SQLite format 3"

    backups = tmp_path / "backups"
    result = backup_database(backups, source_db_path=src, db_key=key)
    stray = [n for n in _names(backups) if not n.endswith(ALLOWED_SUFFIXES)]
    assert stray == [], f"Begleitdateien neben der Sicherung: {stray}"
    medium = _medium(tmp_path, result)
    target = tmp_path / "pc2" / "ares.db"

    with _WriteProtected(medium):
        restore_database(medium / result.path.name, target_db_path=target, db_key=key)

    restored = connect(target)
    try:
        assert restored.execute("SELECT count(*) FROM clients").fetchone()[0] == 11
    finally:
        restored.close()


# ---------------------------------------------------------------------------
# Codex H-287 (17.12.2026), B1: ``_static_file_uri`` baute die URI ohne
# Pfadmaskierung; unter ``Projekt#1`` las SQLite eine ANDERE (leere) Datei
# (h285_independent.py ``backup``: "no such table: marker"). Die Maskierung
# kommt aus r5/e2-backup-uri-path-escaping (hier als Merge enthalten) und greift
# an der einzigen Oeffnungsstelle ``_open_connection`` -- auch fuer die
# statische Form ``?mode=ro&immutable=1``. Diese Tests binden beide Zusagen
# aneinander: Sonderzeichen im Pfad UND keine Nachbardatei, auch auf dem
# schreibgeschuetzten Medium.
# ---------------------------------------------------------------------------
SPECIAL_FOLDERS = ["Projekt#1", "Stand 100%41", "Kunde & Söhne (alt)", "a#b%23c d"]


def _special_medium(tmp_path: Path, folder: str, rows: int):
    src = tmp_path / "live" / "ares.db"
    _seed_wal_db(src, rows=rows)
    result = backup_database(tmp_path / "backups", source_db_path=src)
    medium = tmp_path / folder
    medium.mkdir()
    for f in result.path.parent.iterdir():
        if f.name.startswith(result.path.name) and f.name.endswith(ALLOWED_SUFFIXES):
            (medium / f.name).write_bytes(f.read_bytes())
    return medium, medium / result.path.name


@pytest.mark.parametrize("folder", SPECIAL_FOLDERS)
def test_static_read_opens_exactly_the_named_file(tmp_path: Path, folder: str):
    """Codex-Probe ``backup`` am echten Oeffnungsweg: exakter Marker, keine neue Datei."""
    medium, backup_file = _special_medium(tmp_path, folder, rows=42)
    before_medium, before_parent = _names(medium), _names(tmp_path)

    conn = backup_mod._open_connection(backup_mod._static_file_uri(backup_file), uri=True, db_key=None)
    try:
        assert conn.execute("SELECT count(*) FROM clients").fetchone() == (42,)
        opened = [row[2] for row in conn.execute("PRAGMA database_list") if row[1] == "main"][0]
        assert os.path.samefile(opened, backup_file)
    finally:
        conn.close()

    assert _names(medium) == before_medium
    assert _names(tmp_path) == before_parent  # keine abgeschnittene Nachbardatei ("Projekt")


@pytest.mark.parametrize("folder", SPECIAL_FOLDERS)
def test_restore_from_write_protected_medium_with_special_characters(tmp_path: Path, folder: str):
    medium, backup_file = _special_medium(tmp_path, folder, rows=31)
    target = tmp_path / "pc2" / "ares.db"
    before_parent = _names(tmp_path)

    with _WriteProtected(medium):
        outcome = restore_database(backup_file, target_db_path=target)

    assert outcome.hash_verified is True
    assert _count(target) == 31
    assert [n for n in _names(tmp_path) if n not in before_parent] == ["pc2"]
