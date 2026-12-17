"""E-2 (H-284): die Pruefkopie einer nicht lesbaren Sicherung bleibt nicht liegen.

Befund (Nachweis mit der gepackten EXE, Auditbericht E-1 bis E-3 vom 14.12.2026):
``restore_backup`` prueft die Sicherung an einer Arbeitskopie im Temp-Ordner
(Einzelfirmen-Gate). Laesst sich die Kopie nicht lesen -- Sicherung eines
anderen PCs ohne Wiederherstellungsdatei, beschaedigte Datei, keine Datenbank --,
scheiterte der Verbindungsaufbau der Engine NACH dem Oeffnen der Datei.
SQLAlchemy schliesst die rohe Verbindung dann nicht; unter Windows blieb die
Datei gesperrt, das Aufraeumen des Temp-Ordners brach mit ``PermissionError``
ab (statt der eigentlichen Ursache), und eine vollstaendige Kopie der Sicherung
blieb in ``%TEMP%\\ares-restore-check-*`` zurueck -- je Fehlversuch eine.
"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from services import maintenance  # noqa: E402


@pytest.fixture()
def temp_root(tmp_path: Path, monkeypatch) -> Path:
    root = tmp_path / "temp"
    root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(root))
    return root


def _leftovers(temp_root: Path) -> list[str]:
    return sorted(str(p.relative_to(temp_root)) for p in temp_root.rglob("*"))


def _single_company_db(path: Path) -> None:
    conn = sqlite3.connect(str(path))
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("CREATE TABLE clients (id INTEGER PRIMARY KEY, name TEXT)")
        conn.execute("INSERT INTO clients VALUES (1, 'Kunde (synthetisch)')")
        conn.commit()
    finally:
        conn.close()


@pytest.fixture()
def recorded_connections(monkeypatch) -> list:
    """Jede ueber das stdlib-Modul geoeffnete Verbindung (auch die der Engine)."""
    opened: list = []
    real_connect = sqlite3.connect

    def connect(*args, **kwargs):
        conn = real_connect(*args, **kwargs)
        opened.append(conn)
        return conn

    # SQLAlchemy laedt den Treiber als ``sqlite3.dbapi2``.
    monkeypatch.setattr(sqlite3, "connect", connect)
    monkeypatch.setattr(sqlite3.dbapi2, "connect", connect)
    return opened


def _is_closed(conn) -> bool:
    try:
        conn.execute("SELECT 1")
    except sqlite3.ProgrammingError as exc:
        return "closed" in str(exc).lower()
    except sqlite3.Error:
        return False
    return False


def test_unreadable_backup_is_refused_with_its_cause_and_leaves_no_probe(tmp_path: Path, temp_root: Path):
    backup = tmp_path / "ares-backup-20261213-000000.db"
    backup.write_bytes(os.urandom(8192))  # keine Datenbank / fremder Schluessel

    with pytest.raises(ValueError, match="nicht lesen"):
        maintenance._assert_restorable_single_company(backup, db_key=None)

    assert _leftovers(temp_root) == []
    assert backup.stat().st_size == 8192  # die Sicherung selbst bleibt unberuehrt


def test_restore_backup_refuses_unreadable_backup_before_touching_the_target(tmp_path: Path, temp_root: Path):
    backup = tmp_path / "ares-backup-20261213-000001.db"
    backup.write_bytes(os.urandom(8192))
    target = tmp_path / "live" / "ares.db"
    target.parent.mkdir()
    _single_company_db(target)
    before = target.read_bytes()

    with pytest.raises(ValueError):
        maintenance.restore_backup(backup, target_db_path=target, verify_hash=False, verify_hmac=False)

    assert target.read_bytes() == before
    assert _leftovers(temp_root) == []


def test_single_company_check_closes_every_connection_when_the_file_is_unreadable(
        tmp_path: Path, recorded_connections: list):
    """Plattformunabhaengig: nach dem Fehlschlag ist keine rohe Verbindung mehr offen
    (unter Windows ist die Datei danach loeschbar)."""
    probe = tmp_path / "probe.db"
    probe.write_bytes(os.urandom(8192))

    with pytest.raises(Exception):  # noqa: B017, PT011 -- Fehlerklasse der Engine ist hier nicht der Punkt
        maintenance._check_single_company_file(probe, db_key=None)

    assert recorded_connections, "die Engine hat keine Verbindung geoeffnet (Testannahme)"
    assert all(_is_closed(conn) for conn in recorded_connections)
    probe.unlink()  # unter Windows nur ohne offenes Handle moeglich
    assert not probe.exists()


def test_readable_single_company_backup_passes_and_leaves_no_probe(tmp_path: Path, temp_root: Path):
    backup = tmp_path / "ares-backup-20261213-000002.db"
    _single_company_db(backup)

    maintenance._assert_restorable_single_company(backup, db_key=None)

    assert _leftovers(temp_root) == []


def test_sqlcipher_backup_with_foreign_key_leaves_no_probe(tmp_path: Path, temp_root: Path, monkeypatch):
    """Der Fall «zweiter PC ohne Wiederherstellungsdatei» mit echter Verschluesselung."""
    sqlcipher3 = pytest.importorskip("sqlcipher3")
    import database
    from config import settings

    monkeypatch.setattr(settings, "db_use_sqlcipher", True)
    backup = tmp_path / "ares-backup-20261213-000003.db"
    conn = sqlcipher3.connect(str(backup))
    try:
        database.apply_sqlcipher_key(conn, "a1" * 32)
        conn.execute("CREATE TABLE clients (id INTEGER PRIMARY KEY, name TEXT)")
        conn.execute("INSERT INTO clients VALUES (1, 'Kunde (synthetisch)')")
        conn.commit()
    finally:
        conn.close()

    with pytest.raises(ValueError, match="nicht lesen"):
        maintenance._assert_restorable_single_company(backup, db_key="b2" * 32)
    assert _leftovers(temp_root) == []

    maintenance._assert_restorable_single_company(backup, db_key="a1" * 32)
    assert _leftovers(temp_root) == []


# --- Nachtrag (Abnahme 17.12.2026): Pruefkopie in einem Temp-Ordner mit ``#`` ----------
# Die Pruefkopie wird ueber ``backup._open_connection`` als ``file:<pfad>?mode=ro``
# geoeffnet. Unmaskiert schneidet SQLite die URI am ersten ``#`` ab (samt
# ``mode=ro``): geoeffnet und NEU ANGELEGT wurde eine leere Datei neben dem
# Temp-Ordner, die Lesbarkeitspruefung lief gegen diese leere Datei und war
# immer gruen. Die Maskierung stammt aus E-2 «URI-Maskierung» (services/backup.py,
# einzige Oeffnungsstelle); der Aufrufer uebergibt den Pfad weiterhin roh.


@pytest.fixture()
def hash_temp_root(tmp_path: Path, monkeypatch) -> Path:
    root = tmp_path / "Temp #1"
    root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(root))
    return root


def _stray_files(tmp_path: Path) -> list[str]:
    """Dateien direkt neben dem Temp-Ordner (dort legte SQLite die abgeschnittene Datei an)."""
    return sorted(p.name for p in tmp_path.iterdir() if p.is_file() and not p.name.startswith("ares-backup-"))


def test_unreadable_backup_is_refused_when_the_temp_folder_contains_a_hash(tmp_path: Path, hash_temp_root: Path):
    backup = tmp_path / "ares-backup-20261217-000000.db"
    backup.write_bytes(os.urandom(8192))

    with pytest.raises(ValueError, match="nicht lesen"):
        maintenance._assert_restorable_single_company(backup, db_key=None)

    assert _leftovers(hash_temp_root) == []
    assert _stray_files(tmp_path) == []  # keine neu angelegte Datei «Temp »


def test_probe_check_reads_the_probe_itself_when_the_temp_folder_contains_a_hash(
        tmp_path: Path, hash_temp_root: Path, monkeypatch):
    """Die Lesbarkeitspruefung oeffnet genau die Pruefkopie (nicht eine abgeschnittene Datei)."""
    backup = tmp_path / "ares-backup-20261217-000001.db"
    _single_company_db(backup)
    seen: list[tuple[str, int]] = []
    real_open = maintenance.backup_engine._open_connection

    def spy(path_or_uri, **kwargs):
        conn = real_open(path_or_uri, **kwargs)
        main = next(row[2] for row in conn.execute("PRAGMA database_list").fetchall() if row[1] == "main")
        seen.append((main, conn.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]))
        return conn

    monkeypatch.setattr(maintenance.backup_engine, "_open_connection", spy)

    maintenance._assert_restorable_single_company(backup, db_key=None)

    assert len(seen) == 1
    opened, objects = seen[0]
    assert Path(opened).name == "probe.db" and Path(opened).parent.parent == hash_temp_root, opened
    assert objects == 1  # die Tabelle der Sicherung, keine leere Ersatzdatei
    assert _leftovers(hash_temp_root) == []
    assert _stray_files(tmp_path) == []


def test_single_company_gate_still_judges_the_probe_when_the_temp_folder_contains_a_hash(
        tmp_path: Path, hash_temp_root: Path):
    """Auch die Einzelfirmen-Pruefung (SQLAlchemy-URL) liest die Pruefkopie: zwei Firmen -> abgelehnt."""
    from database import TenantDeploymentError

    backup = tmp_path / "ares-backup-20261217-000002.db"
    conn = sqlite3.connect(str(backup))
    try:
        conn.execute("CREATE TABLE tenants (id TEXT PRIMARY KEY, name TEXT, status TEXT)")
        conn.executemany("INSERT INTO tenants VALUES (?, ?, 'active')", [("a", "Firma A"), ("b", "Firma B")])
        conn.commit()
    finally:
        conn.close()

    with pytest.raises(TenantDeploymentError):
        maintenance._assert_restorable_single_company(backup, db_key=None)

    assert _leftovers(hash_temp_root) == []
    assert _stray_files(tmp_path) == []


def test_probe_is_handed_over_raw_and_masked_at_the_single_opening_site():
    """Beziehung zu E-2 «URI-Maskierung»: maintenance uebergibt ``file:<roher Pfad>?mode=ro``
    an ``backup._open_connection``; maskiert wird dort (doppelt maskiert waere falsch)."""
    import inspect

    from services import backup as backup_mod

    source = inspect.getsource(maintenance._assert_probe_readable)
    assert 'backup_engine._open_connection(' in source
    assert 'f"file:{probe.as_posix()}?mode=ro", uri=True' in source
    assert "_escape_file_uri(path_or_uri)" in inspect.getsource(backup_mod._open_connection)
    raw = "file:C:/Users/x/Temp #1/ares-restore-check-ab/probe.db?mode=ro"
    escaped, expected = backup_mod._escape_file_uri(raw)
    assert escaped == "file:///C:/Users/x/Temp%20%231/ares-restore-check-ab/probe.db?mode=ro"
    assert expected == Path("C:/Users/x/Temp #1/ares-restore-check-ab/probe.db")
