"""E-2 (unabhaengige Abnahme 15.12.2026, Befund B zu #1054): SQLite-URI ohne Maskierung.

``services/backup.py`` baute ``file:<pfad>?mode=ro`` aus dem rohen Pfad. SQLite
schneidet eine URI am ersten ``#`` ab -- samt ``mode=ro``. Bei einem Ordner
«Sicherung #1» wurde deshalb die Datei ``…/Sicherung`` geoeffnet, NEU ANGELEGT
und als leere Datenbank ueber das Restore-Ziel kopiert; gemeldet wurde
``hash_verified=True`` (der SHA256-Vergleich las die richtige Datei, kopiert
wurde die falsche). ``%41`` im Pfad wurde als ``A`` gelesen (Abbruch), ein
UNC-Pfad scheiterte an ``invalid uri authority``.

Reviewer-Reproducer: probe_1054_hash_path.py, probe_1054_wal_and_uri.py (P3),
probe_1054_unc.py.
"""
from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from services import backup as backup_mod  # noqa: E402
from services.backup import backup_database, restore_database  # noqa: E402


def _seed(path: Path, rows: int = 30, *, wal: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    try:
        if wal:
            conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("CREATE TABLE clients (id INTEGER PRIMARY KEY, name TEXT NOT NULL)")
        conn.executemany("INSERT INTO clients VALUES (?, ?)", [(i, "x") for i in range(rows)])
        conn.commit()
    finally:
        conn.close()


def _count(path: Path) -> int:
    conn = sqlite3.connect(str(path))
    try:
        return conn.execute("SELECT count(*) FROM clients").fetchone()[0]
    finally:
        conn.close()


def _files(directory: Path) -> list[str]:
    return sorted(p.name for p in directory.iterdir() if p.is_file())


def test_restore_from_folder_with_hash_restores_the_data_not_an_empty_file(tmp_path: Path):
    """Reviewer-Reproducer probe_1054_hash_path.py. Vorher: ``hash_verified=True``,
    ``bytes_restored=4096``, danach ``no such table: clients`` und eine neue
    0-Byte-Datei ``Sicherung`` neben dem Ordner."""
    src = tmp_path / "live" / "ares.db"
    _seed(src, 30)
    result = backup_database(tmp_path / "Sicherung #1", source_db_path=src)
    assert _count(result.path) == 30

    target = tmp_path / "pc2" / "ares.db"
    _seed(target, 30)
    outcome = restore_database(result.path, target_db_path=target)

    assert outcome.hash_verified is True
    assert _count(target) == 30
    assert _files(tmp_path) == []  # keine Fremddatei «Sicherung» neben dem Ordner


@pytest.mark.parametrize("folder", ["Sich#1", "Sich%41", "Sich%2523", "Sich 1 ä", "Sich&x=1", "a#b%c d"])
def test_backup_and_restore_with_special_characters_in_the_path(tmp_path: Path, folder: str):
    """Reviewer-Reproducer probe_1054_wal_and_uri.py, Teil P3 (Quelle im WAL-Modus)."""
    src = tmp_path / "live" / "ares.db"
    _seed(src, 11, wal=True)
    result = backup_database(tmp_path / folder, source_db_path=src)
    assert result.path.parent.name == folder
    target = tmp_path / ("ziel " + folder) / "ares.db"
    restore_database(result.path, target_db_path=target)
    assert _count(target) == 11
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(["live", folder, "ziel " + folder])


def test_live_database_in_folder_with_hash_is_backed_up(tmp_path: Path):
    """Gegenrichtung: die Quelle der Sicherung liegt in einem Ordner mit ``#``."""
    src = tmp_path / "Daten #2" / "ares.db"
    _seed(src, 17, wal=True)
    result = backup_database(tmp_path / "backups", source_db_path=src)
    assert _count(result.path) == 17
    assert _files(tmp_path) == []


@pytest.mark.skipif(os.name == "nt", reason="'?' ist unter Windows in Dateinamen nicht erlaubt")
def test_question_mark_in_the_path_stays_refused_by_the_owner_guard(tmp_path: Path):
    """Ein ``?`` im Pfad verweigert der Owner-Schutz grundsaetzlich (Geraete-
    Namensraum, fail-closed) -- schon vor jedem Oeffnen. Die Maskierung aendert
    daran nichts; die URI-Form fuer ``?`` prueft ``test_uri_builder_...``."""
    from core.db_location import OwnerDatabaseRefused

    src = tmp_path / "live" / "ares.db"
    _seed(src, 5)
    with pytest.raises(OwnerDatabaseRefused):
        backup_database(tmp_path / "wo?mode=rwc", source_db_path=src)
    assert _count(src) == 5


def test_uri_builder_escapes_and_handles_unc():
    uri = backup_mod.sqlite_file_uri
    assert uri(Path("C:/a/Sicherung #1/x.db")) == "file:///C:/a/Sicherung%20%231/x.db?mode=ro"
    assert uri("C:/a/b%41/x.db") == "file:///C:/a/b%2541/x.db?mode=ro"
    assert uri("/srv/a?b/x.db", query="mode=ro&immutable=1") == "file:///srv/a%3Fb/x.db?mode=ro&immutable=1"
    # UNC: vier Schraegstriche, sonst liest SQLite «server» als URI-Autoritaet.
    assert uri("//server/freigabe/Ordner #1/x.db") == "file:////server/freigabe/Ordner%20%231/x.db?mode=ro"
    assert uri("rel/x.db", query="") == "file:rel/x.db"


def test_raw_uri_is_split_only_at_our_own_query(tmp_path: Path):
    escape = backup_mod._escape_file_uri
    assert escape("file:C:/a/x#1.db?mode=ro") == ("file:///C:/a/x%231.db?mode=ro", Path("C:/a/x#1.db"))
    assert escape("file:C:/a/x.db?mode=ro&immutable=1")[0] == "file:///C:/a/x.db?mode=ro&immutable=1"
    assert escape("file:/srv/wo?mode=rwc/x.db?mode=ro") == ("file:///srv/wo%3Fmode%3Drwc/x.db?mode=ro", Path("/srv/wo?mode=rwc/x.db"))
    with pytest.raises(ValueError):
        escape("C:/a/x.db")
    # Ausgeschriebene lokale Formen bleiben derselbe Pfad (Owner-Schutz sieht ihn).
    assert escape("file:///C:/a/x.db?mode=rwc") == ("file:///C:/a/x.db?mode=rwc", Path("C:/a/x.db"))
    assert escape("file://localhost/C:/a/x.db?mode=ro")[1] == Path("C:/a/x.db")
    assert escape("file:///srv/a/x.db?mode=ro") == ("file:///srv/a/x.db?mode=ro", Path("/srv/a/x.db"))
    assert escape("file://server/freigabe/x.db?mode=ro")[0] == "file:////server/freigabe/x.db?mode=ro"


@pytest.mark.skipif(os.name != "nt", reason="UNC-Pfad nur unter Windows")
def test_unc_uri_is_readable_by_sqlite(tmp_path: Path):
    """Reviewer-Reproducer probe_1054_unc.py, Mechanismus direkt an SQLite: die
    alte Form ``file://localhost/C$/...`` endet in ``invalid uri authority``, die
    neue ``file:////localhost/C$/...`` liest die Datei. Ende-zu-Ende ueber
    ``restore_database`` laesst sich das hier nicht fahren: die Admin-Freigabe
    des eigenen Rechners verweigert der Owner-Schutz absichtlich, und eine
    echte Netzfreigabe gibt es im Test nicht."""
    src = tmp_path / "Ordner #1" / "ares.db"
    _seed(src, 9)
    unc = Path("//localhost/" + str(src).replace(":", "$", 1).replace("\\", "/"))
    if not unc.exists():
        pytest.skip("Admin-Freigabe des eigenen Rechners nicht erreichbar")
    with pytest.raises(sqlite3.OperationalError):
        sqlite3.connect(f"file:{unc.as_posix()}?mode=ro", uri=True).execute("SELECT 1").fetchall()
    conn = sqlite3.connect(backup_mod.sqlite_file_uri(unc), uri=True)
    try:
        assert conn.execute("SELECT count(*) FROM clients").fetchone()[0] == 9
        backup_mod._assert_opened_file(conn, unc)
    finally:
        conn.close()


def test_opening_a_different_file_than_requested_is_refused(tmp_path: Path, monkeypatch):
    """Zweite Sicherung: faellt die Maskierung aus (hier simuliert), oeffnet SQLite
    wieder die Fremddatei -- der Restore bricht ab und laesst das Ziel unberuehrt."""
    src = tmp_path / "live" / "ares.db"
    _seed(src, 30)
    result = backup_database(tmp_path / "Sicherung #1", source_db_path=src)
    target = tmp_path / "pc2" / "ares.db"
    _seed(target, 4)
    before = target.read_bytes()

    def unescaped(raw_uri: str):
        escaped, expected = original(raw_uri)
        return raw_uri, expected

    original = backup_mod._escape_file_uri
    monkeypatch.setattr(backup_mod, "_escape_file_uri", unescaped)
    with pytest.raises(RuntimeError, match="andere Datei geöffnet"):
        restore_database(result.path, target_db_path=target)
    assert target.read_bytes() == before
    assert _count(target) == 4


def test_empty_database_is_never_restored_over_the_target(tmp_path: Path):
    """Eine Datei ohne ein einziges Datenbankobjekt wird nicht eingespielt."""
    empty = tmp_path / "leer" / "ares.db"
    empty.parent.mkdir()
    sqlite3.connect(str(empty)).close()
    assert empty.stat().st_size == 0
    target = tmp_path / "pc2" / "ares.db"
    _seed(target, 4)
    with pytest.raises(ValueError, match="keine Tabellen"):
        restore_database(empty, target_db_path=target, verify_hash=False, verify_hmac=False)
    assert _count(target) == 4
    assert _files(target.parent) == ["ares.db"]
