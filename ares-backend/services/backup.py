"""Sprint U-8 (2026-05-30, Roadmap-Punkt 8): DB-Backup-Strategie.

Implementiert atomare, WAL-aware SQLite-Backups ueber die offizielle
`sqlite3.Connection.backup()`-API. Der Backend-Server kann beim Backup
weiter Schreibvorgaenge entgegennehmen — SQLite hat dafuer interne
Locking-Garantien.

Features
--------
* Atomares Backup waehrend der Server lauft (WAL-mode)
* SHA256-Sidecar fuer Integritaets-Verifikation (Zufallskorruption, UNKEYED)
* Optionales HMAC-SHA256-Sidecar fuer Authentizitaets-Verifikation, wenn
  `settings.backup_hmac_key` gesetzt ist (SEC-007, Codex-Audit 2026-08-26 --
  der reine SHA256-Sidecar beweist keine Authentizitaet, ein Angreifer mit
  Schreibrecht kann Backup+Sidecar gemeinsam ersetzen)
* Retention-Policy: aeltere Backups werden geloescht
* SQLCipher-aware (verschluesseltes Backup wird 1:1 kopiert, gleicher Key)
* Restore-Pfad mit Hash-Verifikation, fail-closed HMAC-Verifikation wenn
  konfiguriert
* CLI-aufrufbar (siehe scripts/backup_now.py)

Sicherheits-Hinweis
-------------------
* Backups werden im selben Verzeichnis abgelegt wie die DB ist
  empfehlenswert NICHT. Berater muss `backup_dir` auf separate Platte
  / externes Volume zeigen.
* Backups enthalten ALLE Kundendaten — Aufbewahrung muss FINMA/DSG-
  konform geschehen (verschluesselt, Zugriff dokumentiert).
* Bei SQLCipher: Backup ist mit DEMSELBEN Key verschluesselt wie das
  Original. Key-Rotation erfordert separates Re-Encrypt-Verfahren.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable
from urllib.parse import quote

from sqlalchemy import inspect, text

from config import guarded_sqlite_connect, refuse_owner_db_file, settings
from core.reason_codes import ReasonCode
from database import SQLCIPHER_AVAILABLE, _sqlcipher_enabled, apply_sqlcipher_key, sqlcipher3
# C-T1-02: aktive Quelle fuer den Scheduler (dort keine neue Import-Kante).
from database import active_sqlite_file  # noqa: F401
import database as _database

logger = logging.getLogger(__name__)


# Dateinamens-Muster: ares-backup-YYYYMMDD-HHMMSS.db
# Strict Format -> Retention / Listing kann zuverlaessig parsen.
_BACKUP_FILENAME_PATTERN = "ares-backup-{ts}.db"
_BACKUP_FILENAME_GLOB = "ares-backup-*.db"
_TIMESTAMP_FORMAT = "%Y%m%d-%H%M%S"

# AB-1: Temp-Dateien beim atomaren Schreiben. Werden bei Absturz sichtbar
# als Ruinen liegen gelassen, aber NIE als reguläres Backup gelistet/gepruned.
_PARTIAL_SUFFIX = ".partial"
_PARTIAL_GLOB = "*" + _PARTIAL_SUFFIX
# E-2 (H-284): Begleitdateien, die ein frueheres Pruef-Oeffnen der Temp-Datei
# im WAL-Modus neben ihr anlegte und die den Rename ueberlebten.
_PARTIAL_JOURNAL_GLOBS = ("*" + _PARTIAL_SUFFIX + "-wal", "*" + _PARTIAL_SUFFIX + "-shm")

# SEC-007: separates Sidecar-Suffix fuer die HMAC-Signatur (nicht ".sha256",
# damit ein Angreifer, der nur den unkeyed Hash faelscht, nicht versehentlich
# auch als "authentisch" durchgeht -- die beiden Dateien sind unabhaengig).
_HMAC_SIDECAR_SUFFIX = ".hmac256"

# F4: Backup-Manifest ("<backup>.json", gleicher Name wie bisher in
# services/maintenance.py). Signiert per HMAC-SHA256 ueber die kanonischen
# Felder, wenn backup_hmac_key konfiguriert ist.
_MANIFEST_SUFFIX = ".json"
BACKUP_MANIFEST_SCHEME = "ares-backup-manifest-v1"
_MANIFEST_SIG_PREFIX = "hmac-sha256:"


@dataclass(frozen=True)
class BackupResult:
    """Ergebnis eines Backup-Laufs."""

    path: Path
    bytes_written: int
    sha256: str
    timestamp: datetime
    retained_files: int
    pruned_files: int
    # SEC-007: True nur wenn backup_hmac_key konfiguriert war und ein
    # HMAC-Sidecar geschrieben wurde (Authentizitaets-, nicht nur Integritaets-
    # Beweis).
    hmac_signed: bool = False
    # F4 (Codex-Entscheid Runde 3): Manifest neben jedem Backup mit Kettenkopf
    # und Bestandssiegel des Snapshots, HMAC-signiert wenn backup_hmac_key
    # gesetzt ist.
    manifest_path: Path | None = None
    audit_anchor: dict | None = None


@dataclass(frozen=True)
class RestoreResult:
    """Ergebnis eines Restore-Laufs."""

    target_path: Path
    bytes_restored: int
    hash_verified: bool
    # SEC-007: True nur wenn ein HMAC-Sidecar tatsaechlich verifiziert wurde.
    hmac_verified: bool = False


class BackupVerificationError(ValueError):
    """K-06: Pruefabbruch beim Restore mit maschinenlesbarem Grund (``reason``),
    damit die Oberflaeche eine eigene, verstaendliche Meldung zeigen kann.
    Bleibt ein ``ValueError`` (bestehende Aufrufer und Tests unveraendert)."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class OffsiteReplicationResult:
    """Ergebnis eines Off-Site-Replikations-Versuchs (Roadmap #15).

    ok=False bedeutet NICHT, dass das lokale Backup fehlgeschlagen ist --
    die Replikation ist ein zusaetzlicher, best-effort Schritt NACH einem
    bereits erfolgreichen lokalen Backup (siehe replicate_offsite()-Docstring).
    """

    ok: bool
    target: str
    detail: str


def backup_database(
    target_dir: str | Path,
    *,
    source_db_path: str | Path,
    retain_days: int = 30,
    keep_minimum: int = 3,
    timestamp: datetime | None = None,
    db_key: str | None = None,
    snapshot_anchor: SnapshotAnchor | None = None,
) -> BackupResult:
    """Erzeugt ein atomares Backup der SQLite-DB.

    Parameter
    ---------
    target_dir
        Verzeichnis fuer die Backup-Dateien. Wird angelegt wenn fehlend.
    source_db_path
        Pfad zur produktiven SQLite-Datei.
    retain_days
        Backups aelter als N Tage werden geloescht. 0 = nie aufraeumen.
    keep_minimum
        Mindestens so viele Backups bleiben erhalten, auch wenn aelter
        als `retain_days`. Schuetzt vor Katastrophe wenn Server lange
        offline war und dann ein Backup laeuft, das "alles" wegputzen
        wuerde.
    timestamp
        Optional zum Testen — sonst now(UTC).
    db_key
        Optional -- SQLCipher-Key fuer Source (und damit auch Ziel-Kopie).
        Default: `settings.db_key` (identisch zum laufenden Server).
        Nur relevant wenn `settings.db_use_sqlcipher=True`.
    snapshot_anchor
        F4: Funktion, die aus der Backup-Kopie den Audit-Anker (Kettenkopf +
        Bestandssiegel) bildet; produktiv services.audit.backup_snapshot_anchor.
        Das Manifest (<backup>.json) entsteht immer; ohne Funktion traegt es
        ``audit_anchor_error: not_requested``.

    Returns
    -------
    BackupResult mit Pfad, Groesse, Hash, Anzahl behaltene/geprunte.
    """
    src = Path(source_db_path).expanduser().resolve()
    if not src.exists():
        raise FileNotFoundError(f"Source-DB nicht gefunden: {src}")

    target_dir_path = Path(target_dir).expanduser().resolve()
    target_dir_path.mkdir(parents=True, exist_ok=True)

    # AB-1: Verwaiste Temp-Dateien frueherer, abgebrochener Laeufe entfernen.
    _remove_orphaned_partials(target_dir_path)

    ts = (timestamp or datetime.now(timezone.utc))
    fname = _BACKUP_FILENAME_PATTERN.format(ts=ts.strftime(_TIMESTAMP_FORMAT))
    target = target_dir_path / fname

    # Wirklich atomares Backup: Temp-Datei -> integrity_check -> os.replace.
    # Die Integritaetspruefung passiert VOR dem sichtbaren Rename (in
    # _perform_atomic_copy); erst ein "ok" macht das Backup sichtbar.
    _perform_atomic_copy(src, target, db_key=db_key)

    # Sidecar ERST nach dem Backup-Rename, ebenfalls via Temp+Replace,
    # damit Backup + Sidecar aus Lesersicht atomar erscheinen.
    sha = _sha256_file(target)
    sidecar = target.with_suffix(target.suffix + ".sha256")
    _write_sidecar_atomically(sidecar, f"{sha}  {target.name}\n")

    # SEC-007: zusaetzliches HMAC-Sidecar, nur wenn ein dedizierter
    # Signaturschluessel konfiguriert ist -- macht das Backup faelschungssicher
    # gegen einen Angreifer, der Schreibzugriff auf das Backup-Verzeichnis hat
    # (der reine SHA256-Sidecar oben liesse sich zusammen mit dem Backup
    # ersetzen).
    hmac_key = (settings.backup_hmac_key or "").strip()
    hmac_signed = False
    if hmac_key:
        hmac_hex = _hmac_sha256_file(target, hmac_key)
        hmac_sidecar = target.with_suffix(target.suffix + _HMAC_SIDECAR_SUFFIX)
        _write_sidecar_atomically(hmac_sidecar, f"{hmac_hex}  {target.name}\n")
        hmac_signed = True

    # F4: Kettenkopf + Bestandssiegel aus dem SNAPSHOT (nicht aus der Live-DB:
    # die laeuft weiter) ins signierte Manifest.
    manifest_path, audit_anchor = _write_backup_manifest(
        target, sha256=sha, size_bytes=target.stat().st_size, hmac_signed=hmac_signed,
        timestamp=ts, db_key=db_key, hmac_key=hmac_key, snapshot_anchor=snapshot_anchor,
    )

    pruned = _prune_old_backups(
        target_dir_path,
        retain_days=retain_days,
        keep_minimum=keep_minimum,
        now=ts,
    )
    retained = _count_backups(target_dir_path)

    bytes_written = target.stat().st_size
    logger.info(
        "DB-Backup ok | source=%s target=%s bytes=%d sha256=%s hmac_signed=%s pruned=%d retained=%d",
        src,
        target,
        bytes_written,
        sha[:16],
        hmac_signed,
        pruned,
        retained,
    )

    return BackupResult(
        path=target,
        bytes_written=bytes_written,
        sha256=sha,
        timestamp=ts,
        retained_files=retained,
        pruned_files=pruned,
        hmac_signed=hmac_signed,
        manifest_path=manifest_path,
        audit_anchor=audit_anchor,
    )


# ---------------------------------------------------------------------------
# K-11 (Kaeuferpruefung H-282): letzte erfolgreiche Sicherung (Nachholen) und
# gepruefte Sicherung vor einer Schema-Migration.
# ---------------------------------------------------------------------------

PRE_MIGRATION_NOT_FILE_BACKED = "not_file_backed"
PRE_MIGRATION_NO_DATABASE = "no_database"
PRE_MIGRATION_NO_DATA = "no_data"
PRE_MIGRATION_CURRENT = "current"
PRE_MIGRATION_PENDING = "pending"


class PreMigrationBackupError(RuntimeError):
    """Die Sicherung vor der Schema-Migration ist nicht belegt -- der Start
    bricht ab, die Datenbank bleibt unveraendert (fail-closed)."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.reason_code = str(ReasonCode.PRE_MIGRATION_BACKUP_FAILED)
        # Statusdatei fuer die Desktop-Shell (core.startup_status).
        self.startup_reason_code = self.reason_code


def last_successful_backup_at(target_dir: str | Path) -> datetime | None:
    """Zeitpunkt (UTC) der juengsten vollstaendigen Sicherung im Verzeichnis.

    Vollstaendig heisst: sichtbare Backup-Datei (nie ``*.partial``) MIT
    SHA256-Sidecar -- beides entsteht erst nach bestandener Integritaets-
    pruefung. Der Zeitpunkt stammt aus dem Dateinamen (UTC), nicht aus der
    mtime (die aendert sich beim Kopieren/Zurueckspielen)."""
    directory = Path(target_dir).expanduser()
    if not directory.is_dir():
        return None
    newest: datetime | None = None
    for candidate in _list_backup_files(directory):
        if not candidate.with_suffix(candidate.suffix + ".sha256").is_file():
            continue
        try:
            stamp = datetime.strptime(
                candidate.name[len("ares-backup-"):-len(".db")], _TIMESTAMP_FORMAT
            ).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        if newest is None or stamp > newest:
            newest = stamp
    return newest


def schema_fingerprint() -> int:
    """Kennzahl des Schema-/Migrationsstands dieses Programmstands (31 Bit,
    nie 0), abgelegt in ``PRAGMA user_version`` der Datenbank.

    Eingang: Tabellen/Spalten der ORM-Metadaten, das Rohschema
    (``ares_schema.sql``), der Quelltext von ``database.py`` (Quellbetrieb)
    bzw. Groesse und Aenderungszeit der gepackten EXE sowie die
    Programmversion. Jede Programmaktualisierung und jede Schemaaenderung
    ergibt damit eine neue Kennzahl -- und genau eine Sicherung vor dem
    ersten Start mit dem neuen Stand."""
    digest = hashlib.sha256()
    digest.update(str(settings.app_version).encode("utf-8"))
    for table in sorted(_database.Base.metadata.tables.values(), key=lambda t: t.name):
        digest.update(b"\x00T" + table.name.encode("utf-8"))
        for column in sorted(table.columns, key=lambda c: c.name):
            digest.update(b"\x00C" + f"{column.name}:{column.type!r}:{column.nullable}".encode("utf-8"))
    sources = [_database.resolve_schema_path(), Path(_database.__file__)]
    for source in sources:
        try:
            if source is not None and Path(source).is_file():
                # Zeilenenden normalisieren: gleicher Stand unter LF und CRLF.
                digest.update(b"\x00F" + Path(source).read_bytes().replace(b"\r\n", b"\n"))
        except OSError:
            continue
    if getattr(sys, "frozen", False):
        try:
            stat = Path(sys.executable).stat()
            digest.update(f"\x00X{stat.st_size}:{stat.st_mtime_ns}".encode("utf-8"))
        except OSError:
            pass
    return (int(digest.hexdigest()[:8], 16) & 0x7FFFFFFF) or 1


def pre_migration_state(
    db_file: str | Path, *, fingerprint: int | None = None, db_key: str | None = None
) -> str:
    """Braucht diese Datenbank vor der Migration eine Sicherung?

    ``no_database`` (keine/leere Datei), ``no_data`` (keine einzige Zeile in
    irgendeiner Tabelle), ``current`` (Kennzahl entspricht dem Programmstand:
    keine Migration offen) oder ``pending``. Eine nicht lesbare Datenbank
    wirft -- der Aufrufer sperrt dann (fail-closed)."""
    path = Path(db_file)
    if not path.is_file() or path.stat().st_size == 0:
        return PRE_MIGRATION_NO_DATABASE
    expected = schema_fingerprint() if fingerprint is None else fingerprint
    conn = _open_connection(f"file:{path.as_posix()}?mode=ro", uri=True, db_key=db_key)
    try:
        tables = [
            str(row[0])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        ]
        has_data = False
        for name in tables:
            quoted = '"' + name.replace('"', '""') + '"'
            if conn.execute(f"SELECT 1 FROM {quoted} LIMIT 1").fetchone() is not None:
                has_data = True
                break
        if not has_data:
            return PRE_MIGRATION_NO_DATA
        current = int(conn.execute("PRAGMA user_version").fetchone()[0])
    finally:
        conn.close()
    return PRE_MIGRATION_CURRENT if current == expected else PRE_MIGRATION_PENDING


def verify_backup_file(result: BackupResult, *, db_key: str | None = None) -> None:
    """Belegt eine eben geschriebene Sicherung: Datei vorhanden und nicht
    leer, Inhalt entspricht Ergebnis-Hash UND Sidecar, ``integrity_check``
    der Kopie ist ``ok``. Wirft sonst ``PreMigrationBackupError``."""
    path = Path(result.path)
    if not path.is_file() or path.stat().st_size == 0:
        raise PreMigrationBackupError("Sicherungsdatei fehlt oder ist leer.")
    sidecar = path.with_suffix(path.suffix + ".sha256")
    if not sidecar.is_file():
        raise PreMigrationBackupError("Pruefsumme der Sicherung fehlt.")
    recorded = sidecar.read_text(encoding="utf-8").split()
    actual = _sha256_file(path)
    if not recorded or not hmac.compare_digest(recorded[0], actual) or not hmac.compare_digest(result.sha256, actual):
        raise PreMigrationBackupError("Pruefsumme der Sicherung stimmt nicht.")
    if not _integrity_check_ok(path, db_key=db_key):
        raise PreMigrationBackupError("Integritaetspruefung der Sicherung ist fehlgeschlagen.")


PRE_MIGRATION_EVIDENCE_ENV = "PRE_MIGRATION_BACKUP_EVIDENCE"
_EVIDENCE_FIELDS = ("backup_reference", "database", "schema_revision", "taken_at", "restore_verified_at")


def _migration_target(target_engine) -> tuple[str, object]:
    """Welche Datenbank migriert dieser Lauf? ``('sqlite', Path)``,
    ``('memory', None)`` oder ``('postgresql', Engine)``. Jede andere Form
    (fremdes Backend, nicht aufloesbare SQLite-URI) wirft -- fail-closed."""
    if target_engine is None:
        url = _database.active_database_url()
    else:
        url = target_engine.url.render_as_string(hide_password=False)
    if _database.is_postgres_database_url(url):
        return "postgresql", (target_engine if target_engine is not None else _database.engine)
    try:
        db_file = _database.sqlite_file_from_url(url)
    except _database.ActiveDatabaseNotFileBacked as exc:
        raise PreMigrationBackupError(
            f"Zieldatenbank der Migration nicht bestimmbar ({exc})."
        ) from exc
    if db_file is None:
        return "memory", None
    return "sqlite", db_file


def postgres_migration_state(target_engine) -> tuple[str, str]:
    """(Zustand, angewendete Revision) einer PostgreSQL-Datenbank vor der
    Migration: ``no_database`` (keine einzige Tabelle im Schema), ``current``
    (``alembic_version`` entspricht dem Kopf der Migrationskette) oder
    ``pending``. Tabellen ohne ``alembic_version`` gelten als ``pending``
    (Revision ``none``)."""
    with target_engine.connect() as conn:
        tables = set(inspect(conn).get_table_names())
        if not tables:
            return PRE_MIGRATION_NO_DATABASE, "none"
        if "alembic_version" not in tables:
            return PRE_MIGRATION_PENDING, "none"
        applied = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
    applied = str(applied) if applied else "none"
    if applied == _database._expected_alembic_head():
        return PRE_MIGRATION_CURRENT, applied
    return PRE_MIGRATION_PENDING, applied


def _parse_evidence_time(value: object, field: str) -> datetime:
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError as exc:
        raise PreMigrationBackupError(f"Sicherungsnachweis: {field} ist kein ISO-Zeitpunkt.") from exc
    if moment.tzinfo is None:
        raise PreMigrationBackupError(f"Sicherungsnachweis: {field} braucht eine Zeitzone.")
    return moment.astimezone(timezone.utc)


def verify_external_backup_evidence(
    raw: str | None, *, database: str, schema_revision: str, now: datetime | None = None
) -> dict[str, str]:
    """Typisierter Nachweis einer externen Sicherung samt Restore-Probe fuer
    PostgreSQL (dort sichert der Betreiber, nicht Ares).

    Der Nachweis ist ein JSON-Objekt mit genau diesen Feldern:
    ``backup_reference`` (Kennung der Sicherung beim Betreiber), ``database``
    (Name der Zieldatenbank), ``schema_revision`` (``alembic_version`` der
    gesicherten Datenbank), ``taken_at`` und ``restore_verified_at`` (ISO mit
    Zeitzone). Er gilt nur fuer genau diese Datenbank im genau jetzt
    vorliegenden Schema-Stand: nach der Migration passt die Revision nicht
    mehr, ein alter Nachweis laesst sich nicht wiederverwenden. Fehlt etwas
    oder passt etwas nicht, wirft die Funktion ``PreMigrationBackupError``."""
    if not raw or not str(raw).strip():
        raise PreMigrationBackupError(
            f"Sicherungsnachweis fehlt ({PRE_MIGRATION_EVIDENCE_ENV}): vor der Migration einer "
            "PostgreSQL-Datenbank mit Bestand ist eine Sicherung mit Restore-Probe zu belegen."
        )
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise PreMigrationBackupError("Sicherungsnachweis ist kein gueltiges JSON.") from exc
    if not isinstance(data, dict) or set(data) != set(_EVIDENCE_FIELDS):
        raise PreMigrationBackupError(
            "Sicherungsnachweis braucht genau die Felder " + ", ".join(_EVIDENCE_FIELDS) + "."
        )
    reference = data["backup_reference"]
    if not isinstance(reference, str) or not reference.strip():
        raise PreMigrationBackupError("Sicherungsnachweis: backup_reference ist leer.")
    if data["database"] != database:
        raise PreMigrationBackupError("Sicherungsnachweis gilt fuer eine andere Datenbank.")
    if data["schema_revision"] != schema_revision:
        raise PreMigrationBackupError(
            "Sicherungsnachweis gilt fuer einen anderen Schema-Stand als den jetzt vorliegenden."
        )
    moment = now or datetime.now(timezone.utc)
    taken_at = _parse_evidence_time(data["taken_at"], "taken_at")
    restored_at = _parse_evidence_time(data["restore_verified_at"], "restore_verified_at")
    if taken_at > moment or restored_at > moment:
        raise PreMigrationBackupError("Sicherungsnachweis liegt in der Zukunft.")
    if restored_at < taken_at:
        raise PreMigrationBackupError("Sicherungsnachweis: Restore-Probe liegt vor der Sicherung.")
    return {
        "backup_reference": reference.strip(),
        "database": database,
        "schema_revision": schema_revision,
        "taken_at": taken_at.isoformat(),
        "restore_verified_at": restored_at.isoformat(),
    }


def _ensure_external_backup_evidence(target_engine) -> dict[str, str] | None:
    try:
        state, revision = postgres_migration_state(target_engine)
    except Exception as exc:  # noqa: BLE001 -- nicht lesbar heisst: nicht migrieren
        raise PreMigrationBackupError(
            f"Zustand der Datenbank vor der Migration nicht lesbar ({type(exc).__name__})."
        ) from exc
    if state != PRE_MIGRATION_PENDING:
        logger.info("Sicherungsnachweis vor Migration entfaellt: %s", state)
        return None
    evidence = verify_external_backup_evidence(
        getattr(settings, "pre_migration_backup_evidence", None),
        database=str(target_engine.url.database or ""),
        schema_revision=revision,
    )
    # Nachvollziehbarkeit: der angenommene Nachweis steht im Protokoll des
    # Migrationslaufs (und im JSON-Ergebnis des Migrator-Jobs).
    logger.warning(
        "Migration mit externem Sicherungsnachweis | reference=%s database=%s revision=%s "
        "taken_at=%s restore_verified_at=%s",
        evidence["backup_reference"], evidence["database"], evidence["schema_revision"],
        evidence["taken_at"], evidence["restore_verified_at"],
    )
    return evidence


def ensure_pre_migration_backup(
    target_engine=None,
    *,
    timestamp: datetime | None = None,
    fingerprint: int | None = None,
    snapshot_anchor: SnapshotAnchor | None = None,
) -> BackupResult | dict[str, str] | None:
    """K-11: die EINE Vorbedingung jeder Schema-Migration -- App-Start,
    ``setup.py``, Server-Migrator und Demo-Seed rufen sie vor ``init_db``.

    * SQLite-Datei mit Daten, deren Kennzahl nicht dem Programmstand
      entspricht: gepruefte Sicherung (Rueckgabe ``BackupResult``). Das gilt
      auch bei ``backup_enabled=false`` -- der Schalter steuert nur den
      Zeitplan, die Pflicht vor einer Migration laesst sich nicht abschalten.
    * PostgreSQL mit Bestand und offener Migration: typisierter externer
      Sicherungs-/Restore-Nachweis (``verify_external_backup_evidence``).
    * In-Memory, keine/leere Datenbank, keine offene Migration: ``None``.

    Fail-closed: laesst sich das Ziel nicht bestimmen, der Zustand nicht
    lesen, die Sicherung nicht schreiben oder nicht belegen, wirft die
    Funktion ``PreMigrationBackupError`` und der Aufrufer migriert NICHT."""
    kind, target = _migration_target(target_engine)
    if kind == "memory":
        logger.info("Sicherung vor Migration entfaellt: In-Memory-Datenbank")
        return None
    if kind == "postgresql":
        return _ensure_external_backup_evidence(target)
    db_file = target
    try:
        state = pre_migration_state(db_file, fingerprint=fingerprint)
    except Exception as exc:  # noqa: BLE001 -- nicht lesbar heisst: nicht migrieren
        raise PreMigrationBackupError(
            f"Zustand der Datenbank vor der Migration nicht lesbar ({type(exc).__name__})."
        ) from exc
    if state != PRE_MIGRATION_PENDING:
        logger.info("Sicherung vor Migration entfaellt: %s", state)
        return None
    if not settings.backup_enabled:
        logger.warning(
            "backup_enabled=false gilt nur fuer den Zeitplan: die Sicherung vor der "
            "Migration laeuft trotzdem."
        )
    try:
        result = backup_database(
            target_dir=settings.backup_dir,
            source_db_path=db_file,
            retain_days=settings.backup_retain_days,
            keep_minimum=settings.backup_keep_minimum,
            timestamp=timestamp,
            snapshot_anchor=snapshot_anchor,
        )
        verify_backup_file(result)
    except PreMigrationBackupError:
        raise
    except Exception as exc:  # noqa: BLE001 -- jeder Fehler sperrt die Migration
        raise PreMigrationBackupError(
            f"Sicherung vor der Migration fehlgeschlagen ({type(exc).__name__})."
        ) from exc
    logger.info(
        "Sicherung vor Migration ok | path=%s bytes=%d sha256=%s",
        mask_user_path(result.path), result.bytes_written, result.sha256[:16],
    )
    return result


def mark_schema_migrated(target_engine=None, *, fingerprint: int | None = None) -> bool:
    """Nach erfolgreicher Migration: Kennzahl des Programmstands in die
    Datenbank schreiben (``PRAGMA user_version``). Ein Fehler hier ist kein
    Startabbruch -- der naechste Start sichert dann lediglich noch einmal."""
    try:
        kind, db_file = _migration_target(target_engine)
    except PreMigrationBackupError:
        return False
    if kind != "sqlite" or not Path(db_file).is_file():
        return False
    expected = schema_fingerprint() if fingerprint is None else fingerprint
    try:
        conn = _open_connection(str(db_file), uri=False, db_key=None)
        try:
            if int(conn.execute("PRAGMA user_version").fetchone()[0]) != expected:
                conn.execute(f"PRAGMA user_version = {int(expected)}")
                conn.commit()
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001 -- siehe Docstring
        logger.warning("Schema-Kennzahl nicht geschrieben: %s", type(exc).__name__)
        return False
    return True


def mask_user_path(path: str | Path) -> str:
    """N-880-05 (F3/N-867-4): Pfad ohne Benutzerprofil fuer Manifest und
    Audit. Unter dem Benutzerprofil -> ``%USERPROFILE%/...`` (Windows) bzw.
    ``~/...``; sonst nur der Dateiname. Der Restore braucht den Pfad nicht
    (er bekommt die Backup-Datei als Argument, das Manifest liegt daneben)."""
    p = Path(path)
    try:
        rel = p.expanduser().resolve().relative_to(Path.home().resolve())
    except (ValueError, OSError, RuntimeError):
        return p.name
    prefix = "%USERPROFILE%" if os.name == "nt" else "~"
    return prefix + "/" + rel.as_posix()


def _manifest_canonical(manifest: dict) -> bytes:
    body = {k: v for k, v in manifest.items() if k != "manifest_signature"}
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def _manifest_signature(manifest: dict, key: str) -> str:
    return _MANIFEST_SIG_PREFIX + hmac.new(
        key.encode("utf-8"), _manifest_canonical(manifest), hashlib.sha256
    ).hexdigest()


# F4: Signatur der Anker-Funktion -- (fetch(sql) -> Zeilen, Signaturschluessel
# oder None) -> Anker-Dict. Produktiv: services.audit.backup_snapshot_anchor,
# uebergeben von Endpoint, Scheduler und CLI (die Engine importiert keine
# App-Module, Architektur-Ratsche).
SnapshotAnchor = Callable[[Callable[[str], list], "str | None"], dict]
ANCHOR_NOT_REQUESTED = "not_requested"


def _snapshot_audit_anchor(
    backup_path: Path, *, db_key: str | None, hmac_key: str, snapshot_anchor: SnapshotAnchor | None
) -> tuple[dict | None, str | None]:
    """Anker-Stand (Kettenkopf, Bestandssiegel) der Backup-Kopie. Ein Fehler
    (z.B. Alt-Datenbank ohne Kette) laesst das Backup gelten; das Manifest
    nennt dann nur die Fehlerklasse. Ohne Anker-Funktion: Vermerk
    ``not_requested`` (sichtbar, nie still)."""
    if snapshot_anchor is None:
        return None, ANCHOR_NOT_REQUESTED
    try:
        conn = _open_connection(_static_file_uri(backup_path), uri=True, db_key=db_key)
        try:
            anchor = snapshot_anchor(lambda sql: conn.execute(sql).fetchall(), hmac_key or None)
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001 -- Anker ist Zusatz, Backup bleibt gueltig
        logger.warning("Audit-Anker fuer Backup nicht ermittelt: %s", type(exc).__name__)
        return None, type(exc).__name__
    return anchor, None


def _write_backup_manifest(
    target: Path,
    *,
    sha256: str,
    size_bytes: int,
    hmac_signed: bool,
    timestamp: datetime,
    db_key: str | None,
    hmac_key: str,
    snapshot_anchor: SnapshotAnchor | None,
) -> tuple[Path, dict | None]:
    audit_anchor, anchor_error = _snapshot_audit_anchor(
        target, db_key=db_key, hmac_key=hmac_key, snapshot_anchor=snapshot_anchor
    )
    manifest = {
        "scheme": BACKUP_MANIFEST_SCHEME,
        "created_at": timestamp.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z",
        # N-880-05: ohne Benutzerprofil (Manifest kann extern abgelegt werden).
        "db_file": mask_user_path(target),
        "db_file_name": target.name,
        "db_sha256": sha256,
        "db_size_bytes": int(size_bytes),
        # SEC-007: True nur wenn backup_hmac_key konfiguriert war.
        "db_hmac_signed": bool(hmac_signed),
        "sidecars": [],
        "audit_anchor": audit_anchor,
        "audit_anchor_error": anchor_error,
        "manifest_signature": None,
    }
    if hmac_key:
        manifest["manifest_signature"] = _manifest_signature(manifest, hmac_key)
    manifest_path = target.with_suffix(target.suffix + _MANIFEST_SUFFIX)
    _write_sidecar_atomically(manifest_path, json.dumps(manifest, ensure_ascii=False, indent=2))
    return manifest_path, audit_anchor


def verify_backup_manifest(manifest_path: str | Path, *, hmac_key: str | None = None) -> dict:
    """F4: Manifest pruefen -- Signatur und db_sha256 gegen die Backup-Datei.
    Gibt den Audit-Anker des Snapshots zurueck. Fail-closed: mit
    konfiguriertem Schluessel ist ein unsigniertes Manifest nicht ok; ein
    signiertes Manifest ohne Schluessel ist nicht pruefbar und damit nicht ok."""
    path = Path(manifest_path).expanduser().resolve()
    manifest = json.loads(path.read_text(encoding="utf-8"))
    key = (settings.backup_hmac_key if hmac_key is None else hmac_key or "").strip()
    signature = manifest.get("manifest_signature")
    if not signature:
        signature_state = "missing" if key else "none"
    elif not key:
        signature_state = "key_missing"
    else:
        signature_state = (
            "valid" if hmac.compare_digest(str(signature), _manifest_signature(manifest, key)) else "invalid"
        )
    db_file = path.with_suffix("")
    db_sha_ok = db_file.exists() and _sha256_file(db_file) == manifest.get("db_sha256")
    return {
        "ok": signature_state in ("valid", "none") and bool(db_sha_ok),
        "signature": signature_state,
        "db_sha256_ok": bool(db_sha_ok),
        "audit_anchor": manifest.get("audit_anchor"),
        "audit_anchor_error": manifest.get("audit_anchor_error"),
    }


def verify_backup_sidecars(src: Path, *, verify_hash: bool = True, verify_hmac: bool = True,
                           hmac_key: str | None = None, sidecar_of: Path | None = None) -> tuple[bool, bool]:
    """SHA256- und HMAC-Begleitdatei einer Sicherung pruefen, ohne die Datei
    als Datenbank zu oeffnen (``restore_database`` und, VOR jeder Leseprobe,
    ``maintenance.restore_backup``). Returns (hash_verified, hmac_verified);
    Abbruch als ``BackupVerificationError``.

    A1209-07: ``sidecar_of`` = die Sicherung, neben der die Begleitdateien
    liegen, wenn ``src`` deren private, einmal gelesene Kopie ist (Pruefung
    und jedes weitere Lesen an denselben Bytes, kein Tausch dazwischen)."""
    sidecar_base = Path(sidecar_of) if sidecar_of is not None else src
    hash_verified = False
    if verify_hash:
        # AB-1: Strikte Verifikation. Ein fehlendes ODER mismatchtes Sidecar
        # fuehrt zum Abbruch — NIE stilles Ueberschreiben der Live-DB mit
        # einem unverifizierten (moeglicherweise korrupten) Backup.
        sidecar = sidecar_base.with_suffix(sidecar_base.suffix + ".sha256")
        if not sidecar.exists():
            raise BackupVerificationError(
                "sha256_sidecar_missing",
                f"Kein SHA256-Sidecar fuer {sidecar_base.name} — Restore mit "
                f"verify_hash=True abgelehnt (fehlende Integritaetsgarantie)."
            )
        expected = sidecar.read_text(encoding="utf-8").split()[0].strip()
        actual = _sha256_file(src)
        if expected != actual:
            raise BackupVerificationError(
                "sha256_mismatch",
                f"SHA256-Mismatch fuer {sidecar_base.name}: "
                f"expected={expected[:16]}... actual={actual[:16]}..."
            )
        hash_verified = True

    hmac_verified = False
    hmac_key = ((settings.backup_hmac_key if hmac_key is None else hmac_key) or "").strip()
    if verify_hmac and hmac_key:
        hmac_sidecar = sidecar_base.with_suffix(sidecar_base.suffix + _HMAC_SIDECAR_SUFFIX)
        if not hmac_sidecar.exists():
            raise BackupVerificationError(
                "hmac_sidecar_missing",
                f"Kein HMAC-Sidecar fuer {sidecar_base.name} — backup_hmac_key ist "
                f"konfiguriert, Restore mit verify_hmac=True abgelehnt "
                f"(fehlende Authentizitaetsgarantie; ein reiner SHA256-Match "
                f"beweist keine Authentizitaet)."
            )
        expected_hmac = hmac_sidecar.read_text(encoding="utf-8").split()[0].strip()
        actual_hmac = _hmac_sha256_file(src, hmac_key)
        if not hmac.compare_digest(expected_hmac, actual_hmac):
            raise BackupVerificationError(
                "hmac_mismatch",
                f"HMAC-Mismatch fuer {sidecar_base.name}: Backup ist entweder "
                f"korrupt oder wurde manipuliert (Authentizitaet verletzt)."
            )
        hmac_verified = True
    return hash_verified, hmac_verified


def restore_database(
    backup_path: str | Path,
    *,
    target_db_path: str | Path,
    verify_hash: bool = True,
    verify_hmac: bool = True,
    db_key: str | None = None,
    hmac_key: str | None = None,
    sidecar_of: str | Path | None = None,
) -> RestoreResult:
    """Stellt eine DB aus einem Backup wieder her.

    Parameter
    ---------
    backup_path
        Pfad zur Backup-Datei.
    target_db_path
        Wohin restored werden soll. Existierende Datei wird ueberschrieben.
    verify_hash
        Wenn True und ein `.sha256`-Sidecar existiert, wird der Hash
        des Backups vor dem Restore verifiziert.
    verify_hmac
        SEC-007: Wenn True UND `settings.backup_hmac_key` konfiguriert ist,
        MUSS ein gueltiges `.hmac256`-Sidecar vorliegen -- fehlend oder
        mismatched fuehrt zum Abbruch (fail-closed). Ein reiner SHA256-Match
        allein beweist keine Authentizitaet (ein Angreifer mit Schreibrecht
        auf das Backup-Verzeichnis koennte Backup+SHA256-Sidecar gemeinsam
        ersetzen; das HMAC-Sidecar kann er ohne den separat verwalteten
        Schluessel nicht faelschen). Ist kein backup_hmac_key konfiguriert,
        ist dieser Parameter wirkungslos (unveraendertes Verhalten).
    db_key
        Optional -- SQLCipher-Key des Backups. Default: `settings.db_key`.
        Nur relevant wenn `settings.db_use_sqlcipher=True`.
    hmac_key
        K-06: Signaturschluessel des Backups, wenn er nicht der dieser
        Installation ist (Wiederherstellung auf einem neuen Rechner aus der
        Wiederherstellungsdatei). Default: `settings.backup_hmac_key`.
    sidecar_of
        A1209-07: ``backup_path`` ist die private Kopie dieser Sicherung
        (``maintenance.restore_backup``); die Begleitdateien liegen neben
        ``sidecar_of`` und werden gegen die Kopie geprueft.

    Returns
    -------
    RestoreResult.
    """
    src = Path(backup_path).expanduser().resolve()
    if not src.exists():
        raise FileNotFoundError(f"Backup nicht gefunden: {src}")
    # E-2, Auflage der Abnahme vom 15.12.2026: vor jeder weiteren Pruefung.
    _refuse_pending_wal(src)

    hash_verified, hmac_verified = verify_backup_sidecars(
        src, verify_hash=verify_hash, verify_hmac=verify_hmac, hmac_key=hmac_key,
        sidecar_of=None if sidecar_of is None else Path(sidecar_of).expanduser().resolve())

    # H11 N5 (N-907-18): Das Restore-Ziel wird per os.replace ersetzt -- ohne
    # SQLite-Connect, also ohne Engine-/Roh-Waechter. Owner-Pruefung deshalb
    # hier, VOR mkdir/Temp-Datei/os.replace (Rohwert und aufgeloestes Ziel).
    refuse_owner_db_file(str(target_db_path), context="Restore")
    target = Path(target_db_path).expanduser().resolve()
    refuse_owner_db_file(target, context="Restore")
    target.parent.mkdir(parents=True, exist_ok=True)
    # Einspielen in die produktive DB ebenfalls via Temp+os.replace
    # (inkl. integrity_check der Kopie) — abgebrochener Restore hinterlaesst
    # die Live-DB unveraendert.
    _perform_atomic_copy(src, target, db_key=db_key, source_is_static=True)

    bytes_restored = target.stat().st_size
    logger.info(
        "DB-Restore ok | source=%s target=%s bytes=%d hash_verified=%s hmac_verified=%s",
        src,
        target,
        bytes_restored,
        hash_verified,
        hmac_verified,
    )

    return RestoreResult(
        target_path=target,
        bytes_restored=bytes_restored,
        hash_verified=hash_verified,
        hmac_verified=hmac_verified,
    )


def list_backups(target_dir: str | Path) -> list[Path]:
    """Listet alle Backup-Dateien im Verzeichnis, neueste zuerst."""
    p = Path(target_dir).expanduser().resolve()
    if not p.exists():
        return []
    files = sorted(
        _list_backup_files(p),  # *.partial ausgeschlossen
        key=lambda f: f.stat().st_mtime,
        reverse=True,
    )
    return files


# ---------------------------------------------------------------------------
# Internals
# ---------------------------------------------------------------------------

def _fsync_path(path: Path) -> None:
    """fsync einer Datei (best-effort). Fehler werden geloggt, nicht geworfen."""
    try:
        fd = os.open(str(path), os.O_RDONLY)
    except OSError as exc:  # pragma: no cover - plattformabhaengig
        logger.debug("fsync: konnte %s nicht oeffnen (%s)", path, exc)
        return
    try:
        os.fsync(fd)
    except OSError as exc:  # pragma: no cover - plattformabhaengig
        logger.debug("fsync fehlgeschlagen fuer %s (%s)", path, exc)
    finally:
        os.close(fd)


def _fsync_dir(directory: Path) -> None:
    """fsync des Verzeichnisses, damit der Rename durable ist.

    Auf Windows lassen sich Verzeichnisse nicht mit os.open()/os.fsync()
    synchronisieren — dort ist os.replace() bereits atomar und der
    Directory-fsync entfaellt best-effort (kein Fehler).
    """
    if os.name != "posix":
        return
    try:
        fd = os.open(str(directory), os.O_RDONLY)
    except OSError as exc:  # pragma: no cover - plattformabhaengig
        logger.debug("dir-fsync: konnte %s nicht oeffnen (%s)", directory, exc)
        return
    try:
        os.fsync(fd)
    except OSError as exc:  # pragma: no cover - plattformabhaengig
        logger.debug("dir-fsync fehlgeschlagen fuer %s (%s)", directory, exc)
    finally:
        os.close(fd)


def _open_connection(path_or_uri: str, *, uri: bool, db_key: str | None) -> sqlite3.Connection:
    """Oeffnet eine SQLite- oder SQLCipher-Connection, je nach Konfiguration.

    Mega-Audit (2026-08-04): Der Modul-Docstring behauptete SQLCipher-
    Kompatibilitaet ("Bytes 1:1"), tatsaechlich importierte die gesamte
    Datei ausschliesslich das stdlib `sqlite3`-Modul -- ein `sqlite3.connect()`
    gegen eine SQLCipher-verschluesselte DB kann die Datei nicht lesen
    (kein PRAGMA key), jeder Backup-/Restore-Versuch waere mit einer
    verschluesselten Produktions-DB fehlgeschlagen.

    Bei aktivem SQLCipher (`settings.db_use_sqlcipher` + Key) wird
    `sqlcipher3` verwendet und Key + Cipher-Pragmas exakt nach dem in
    `database.py` (create_app_engine/attach_sqlite_pragmas,
    bootstrap_sqlite_schema) etablierten Muster gesetzt. Source UND Ziel
    bekommen denselben Key/dieselben Cipher-Parameter, damit
    `Connection.backup()` verschluesselte Seiten 1:1 kopieren kann.
    Ohne SQLCipher: unveraendertes Verhalten (stdlib sqlite3).
    """
    # E-2 (Abnahme 15.12.2026): der Pfadteil einer ``file:``-URI kommt von den
    # Aufrufern ROH (``Path.as_posix()``) und wird genau hier, an der einzigen
    # Oeffnungsstelle, maskiert; danach wird geprueft, welche Datei SQLite
    # tatsaechlich geoeffnet hat.
    expected_file: Path | None = None
    if uri:
        path_or_uri, expected_file = _escape_file_uri(path_or_uri)
        # Owner-Schutz auf dem Klartextpfad (zusaetzlich zur Pruefung der URI
        # in guarded_sqlite_connect): beide meinen dieselbe Datei.
        refuse_owner_db_file(expected_file, context='Backup')
    key = db_key if db_key is not None else settings.db_key
    if _sqlcipher_enabled(db_key=key):
        if not SQLCIPHER_AVAILABLE:
            raise RuntimeError(
                "DB_USE_SQLCIPHER=true ist gesetzt, aber sqlcipher3 ist nicht "
                "installiert -- Backup/Restore einer verschluesselten Datenbank "
                "ist nicht moeglich. Installiere sqlcipher3-binary oder sqlcipher3."
            )
        conn = guarded_sqlite_connect(path_or_uri, context='Backup', connector=sqlcipher3.connect, uri=uri)
        try:
            apply_sqlcipher_key(conn, key or "")
            _assert_opened_file(conn, expected_file)
        except Exception:
            conn.close()
            raise
        return conn
    conn = guarded_sqlite_connect(path_or_uri, context='Backup', uri=uri)
    try:
        _assert_opened_file(conn, expected_file)
    except Exception:
        conn.close()
        raise
    return conn


# Nur die von diesem Code angehaengten Parameter (``?mode=ro``,
# ``?mode=ro&immutable=1``) gelten als Abfrageteil; alles davor ist Pfad.
_URI_QUERY_TAIL = re.compile(r"\?[a-z_]+=[A-Za-z0-9_]+(?:&[a-z_]+=[A-Za-z0-9_]+)*$")
_WINDOWS_DRIVE = re.compile(r"^[A-Za-z]:")


def sqlite_file_uri(path: str | Path, *, query: str = "mode=ro") -> str:
    """Dateipfad -> ``file:``-URI fuer SQLite (``uri=True``), Pfad maskiert.

    Unmaskiert schneidet SQLite den Pfad am ersten ``#`` (Fragment) bzw. ``?``
    (Abfrage) ab -- samt ``mode=ro``; geoeffnet (und neu angelegt) wurde dann
    eine ANDERE, leere Datei. ``%41`` wurde als ``A`` gelesen. UNC-Pfade
    (``//server/freigabe/...``) brauchen die Form ``file:////server/...``, sonst
    liest SQLite den Servernamen als URI-Autoritaet und bricht ab.
    """
    posix = path.as_posix() if isinstance(path, Path) else str(path).replace("\\", "/")
    quoted = quote(posix, safe="/:")
    if posix.startswith("/"):
        # POSIX absolut: file:///pfad -- UNC: file:////server/freigabe/pfad
        uri = "file://" + quoted
    elif _WINDOWS_DRIVE.match(posix):
        uri = "file:///" + quoted
    else:
        uri = "file:" + quoted
    return f"{uri}?{query}" if query else uri


def _escape_file_uri(raw_uri: str) -> tuple[str, Path]:
    """``file:<roher Pfad>[?parameter]`` -> (maskierte URI, erwartete Datei)."""
    text = str(raw_uri)
    if not text.startswith("file:"):
        raise ValueError("SQLite-URI muss mit 'file:' beginnen.")
    body = text[len("file:"):]
    match = _URI_QUERY_TAIL.search(body)
    path_text = body[:match.start()] if match else body
    query = match.group(0)[1:] if match else ""
    # Auch die ausgeschriebenen Formen ``file:///C:/x``, ``file:///abs/x`` und
    # ``file://localhost/C:/x`` bezeichnen einen lokalen Pfad (leere bzw. lokale
    # Autoritaet). Alles andere mit ``//`` ist ein roher UNC-Pfad.
    lowered = path_text.lower()
    if lowered.startswith("//localhost/") and _WINDOWS_DRIVE.match(path_text[len("//localhost/"):]):
        path_text = path_text[len("//localhost/"):]
    elif path_text.startswith("///"):
        path_text = path_text[2:]
    if path_text.startswith("/") and _WINDOWS_DRIVE.match(path_text[1:]):
        path_text = path_text[1:]
    if not path_text:
        raise ValueError("SQLite-URI ohne Dateipfad.")
    return sqlite_file_uri(path_text, query=query), Path(path_text)


def _assert_opened_file(conn: sqlite3.Connection, expected: Path | None) -> None:
    """Zweite Sicherung nach dem Oeffnen: SQLite muss genau die erwartete Datei
    geoeffnet haben (``PRAGMA database_list``). Sonst wuerde eine fremde (leere)
    Datei gesichert, geprueft oder ueber die produktive Datenbank kopiert."""
    if expected is None:
        return
    opened = ""
    for row in conn.execute("PRAGMA database_list").fetchall():
        if str(row[1]) == "main":
            opened = str(row[2] or "")
            break
    same = False
    if opened:
        try:
            same = os.path.samefile(opened, expected)
        except OSError:
            same = os.path.normcase(os.path.realpath(opened)) == os.path.normcase(os.path.realpath(expected))
    if not same:
        raise RuntimeError(
            f"Datenbankdatei {expected.name} konnte nicht eindeutig geöffnet werden: "
            f"SQLite hat eine andere Datei geöffnet als verlangt. Der Vorgang wurde "
            f"abgebrochen, es wurde nichts überschrieben. Bitte den Ordner der Sicherung "
            f"ohne Sonderzeichen (#, %, ?) umbenennen und erneut versuchen."
        )


def _static_file_uri(db_path: Path) -> str:
    """URI fuer eine FERTIGE, ruhende Datenbankdatei (Sicherung, Temp-Kopie nach
    dem Schliessen) -- nie fuer die laufende Datenbank.

    E-2 (H-284): Sicherungen tragen den WAL-Vermerk der Quelle im Dateikopf. Ein
    Oeffnen nur mit ``mode=ro`` legt deshalb ``-shm``/``-wal`` NEBEN der Datei an:
    auf einem schreibgeschuetzten Medium (Netzlaufwerk nur lesend, gesperrter
    Datentraeger) scheitert es mit "unable to open database file", und auf einem
    beschreibbaren bleiben die Begleitdateien liegen. ``immutable=1`` liest die
    Datei ohne Sperr- und Begleitdateien; zulaessig, weil eine fertige Sicherung
    nie ein WAL mit eigenem Inhalt hat (die Kopie wird vor dem Pruefen
    geschlossen) und waehrenddessen niemand in sie schreibt.

    Auflage der Abnahme vom 15.12.2026: ``immutable=1`` liest die Datei OHNE ihr
    WAL. Liegt doch eines mit Inhalt daneben (Rohkopie einer laufenden
    Datenbank), wird hier abgelehnt -- fuer jede Stelle, die so oeffnet.
    """
    _refuse_pending_wal(db_path)
    return f"file:{db_path.as_posix()}?mode=ro&immutable=1"


def _refuse_pending_wal(db_path: Path) -> None:
    """Lehnt eine "fertige" Datenbankdatei ab, neben der ein ``-wal`` mit Inhalt
    liegt. Eine von Ares erzeugte Sicherung hat nie eines; eine Rohkopie von
    ``ares.db`` + ``ares.db-wal`` einer laufenden Installation schon. Ohne das
    WAL gelesen fehlten deren letzte Transaktionen -- der Restore haette einen
    aelteren (oder leeren) Stand eingespielt und Erfolg gemeldet. Ein leeres
    ``-wal`` (Altbestand) ist unschaedlich."""
    wal = db_path.with_name(db_path.name + "-wal")
    try:
        wal_bytes = wal.stat().st_size
    except OSError:
        return
    if wal_bytes <= 0:
        return
    raise ValueError(
        f"Wiederherstellung abgelehnt: neben {db_path.name} liegt die Protokolldatei "
        f"{wal.name} mit Inhalt ({wal_bytes} Byte). Die Datei ist eine Rohkopie einer "
        f"laufenden Datenbank und ohne dieses Protokoll unvollständig; es würde ein "
        f"älterer Stand eingespielt. Lösung: die Sicherung zuerst mit Ares erstellen "
        f"(Sicherung in der Anwendung oder scripts/backup_now.py) oder das Protokoll "
        f"zusammenführen (Datenbank samt {wal.name} mit SQLite öffnen und "
        f"«PRAGMA wal_checkpoint(TRUNCATE)» ausführen), danach erneut wiederherstellen."
    )


def _integrity_check_ok(db_path: Path, *, db_key: str | None = None) -> bool:
    """Oeffnet die (fertig geschriebene) DB read-only und prueft
    `PRAGMA integrity_check`. True nur bei exakt "ok".
    """
    uri = _static_file_uri(db_path)
    conn = _open_connection(uri, uri=True, db_key=db_key)
    try:
        rows = conn.execute("PRAGMA integrity_check").fetchall()
    finally:
        conn.close()
    return len(rows) == 1 and str(rows[0][0]).lower() == "ok"


def _perform_atomic_copy(source: Path, target: Path, *, db_key: str | None = None,
                         source_is_static: bool = False) -> None:
    """Wirklich atomares Kopieren einer SQLite-DB (AB-1).

    Ablauf:
      1. Online-Backup via sqlite3.Connection.backup() in eine eindeutige
         Temp-Datei im SELBEN Zielverzeichnis (damit os.replace atomar auf
         demselben Dateisystem laeuft).
      2. Temp-Datei read-only wieder oeffnen und `PRAGMA integrity_check`.
      3. Nur bei "ok": fsync(Datei) -> os.replace(temp, final) -> fsync(dir).
      4. Bei JEDEM Fehler: Temp-Datei entfernen und Exception weiterreichen.

    Auch wenn die Source-DB gerade beschrieben wird, liefert die
    Online-Backup-API einen konsistenten Snapshot. WAL-Journal-Inhalte
    werden mitkopiert. Source wird bewusst URI-mode read-only (`?mode=ro`)
    geoeffnet. Funktioniert mit normalem SQLite und SQLCipher (Bytes 1:1,
    ueber `_open_connection` -- siehe dort).
    """
    # H11 N5 (N-907-18): zentral fuer jedes Ziel (Backup und Restore), VOR mkdir.
    refuse_owner_db_file(target, context="Backup/Restore-Ziel")
    target_dir = target.parent
    target_dir.mkdir(parents=True, exist_ok=True)

    # Eindeutige Temp-Datei im Zielverzeichnis (gleiches Dateisystem).
    fd, temp_name = tempfile.mkstemp(
        prefix=target.name + ".", suffix=_PARTIAL_SUFFIX, dir=str(target_dir)
    )
    os.close(fd)
    temp = Path(temp_name)

    try:
        # E-2 (H-284): eine Sicherung als Quelle (Restore) ist eine ruhende Datei
        # und wird ohne Begleitdateien gelesen (schreibgeschuetztes Medium); die
        # laufende Datenbank als Quelle (Backup) bleibt ein normaler Leser.
        source_uri = _static_file_uri(source) if source_is_static else f"file:{source.as_posix()}?mode=ro"
        src_conn = _open_connection(source_uri, uri=True, db_key=db_key)
        try:
            dst_conn = _open_connection(str(temp), uri=False, db_key=db_key)
            try:
                src_conn.backup(dst_conn)
                # E-2 (Abnahme 15.12.2026): eine Kopie ohne ein einziges
                # Datenbankobjekt wird nie eingespielt bzw. als Sicherung abgelegt.
                if dst_conn.execute("SELECT count(*) FROM sqlite_master").fetchone()[0] == 0:
                    raise ValueError(
                        f"Die Quelle {source.name} enthält keine Tabellen (leere Datenbank). "
                        f"Der Vorgang wurde abgebrochen, das Ziel bleibt unverändert."
                    )
            finally:
                dst_conn.close()
        finally:
            src_conn.close()

        # Integritaet der frisch geschriebenen Kopie verifizieren.
        if not _integrity_check_ok(temp, db_key=db_key):
            raise BackupVerificationError(
                "integrity_check_failed",
                f"integrity_check fehlgeschlagen fuer Backup-Temp {temp.name}"
            )

        # Durabilitaet: Dateiinhalt auf Platte, dann atomarer Rename.
        _fsync_path(temp)
        os.replace(str(temp), str(target))
        _fsync_dir(target_dir)
    except BaseException:
        # Abbruch zwischen Temp-Schreiben und Rename -> Temp entfernen,
        # damit KEINE gueltig benannte, aber unvollstaendige Datei bleibt.
        try:
            if temp.exists():
                temp.unlink()
        except OSError as exc:  # pragma: no cover
            logger.warning("Konnte Temp-Backup nicht entfernen: %s (%s)", temp, exc)
        raise


def _remove_orphaned_partials(target_dir: Path) -> int:
    """Entfernt verwaiste *.partial-Dateien (Ruinen abgebrochener Laeufe)."""
    if not target_dir.exists():
        return 0
    removed = 0
    candidates = [f for pattern in (_PARTIAL_GLOB, *_PARTIAL_JOURNAL_GLOBS) for f in target_dir.glob(pattern)]
    for f in candidates:
        try:
            if f.name.endswith("-wal") and f.stat().st_size != 0:
                continue  # ein WAL mit Inhalt wird nie still verworfen
            f.unlink()
            removed += 1
        except OSError as exc:  # pragma: no cover
            logger.warning("Konnte verwaiste Temp-Datei nicht loeschen: %s (%s)", f, exc)
    return removed


def _write_sidecar_atomically(sidecar: Path, content: str) -> None:
    """Schreibt das .sha256-Sidecar via Temp+os.replace, damit Backup und
    Sidecar atomar (aus Sicht des Lesers) erscheinen.
    """
    target_dir = sidecar.parent
    fd, temp_name = tempfile.mkstemp(
        prefix=sidecar.name + ".", suffix=_PARTIAL_SUFFIX, dir=str(target_dir)
    )
    temp = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(str(temp), str(sidecar))
        _fsync_dir(target_dir)
    except BaseException:
        try:
            if temp.exists():
                temp.unlink()
        except OSError:  # pragma: no cover
            pass
        raise


def _sha256_file(path: Path, chunk_size: int = 1 << 16) -> str:
    """SHA256-Hex eines beliebig grossen Files (streaming)."""
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _hmac_sha256_file(path: Path, key: str, chunk_size: int = 1 << 16) -> str:
    """HMAC-SHA256-Hex eines beliebig grossen Files (streaming, SEC-007).

    Anders als _sha256_file() beweist dies Authentizitaet (nur wer den
    Schluessel kennt kann eine gueltige Signatur erzeugen), nicht nur
    Zufallsintegritaet.
    """
    h = hmac.new(key.encode("utf-8"), digestmod=hashlib.sha256)
    with path.open("rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _list_backup_files(target_dir: Path) -> list[Path]:
    """Alle regulaeren Backup-Dateien — *.partial werden ausgeschlossen."""
    return [
        f
        for f in target_dir.glob(_BACKUP_FILENAME_GLOB)
        if f.suffix != _PARTIAL_SUFFIX and not f.name.endswith(_PARTIAL_SUFFIX)
    ]


def _count_backups(target_dir: Path) -> int:
    return len(_list_backup_files(target_dir))


def _prune_old_backups(
    target_dir: Path,
    *,
    retain_days: int,
    keep_minimum: int,
    now: datetime,
) -> int:
    """Loescht Backups, die aelter als `retain_days` sind. Behaelt aber
    mindestens `keep_minimum` der neuesten Files, falls retain_days zu
    aggressiv war.
    """
    if retain_days <= 0:
        return 0

    cutoff = now.timestamp() - retain_days * 86400
    all_backups = sorted(
        _list_backup_files(target_dir),  # *.partial ausgeschlossen
        key=lambda f: f.stat().st_mtime,
        reverse=True,  # neueste zuerst
    )
    # Mindestens `keep_minimum` immer behalten — die Top-N nie pruefen
    candidates = all_backups[keep_minimum:]
    pruned = 0
    for f in candidates:
        if f.stat().st_mtime < cutoff:
            try:
                f.unlink()
                # Sidecars auch wegraeumen
                sidecar = f.with_suffix(f.suffix + ".sha256")
                if sidecar.exists():
                    sidecar.unlink()
                hmac_sidecar = f.with_suffix(f.suffix + _HMAC_SIDECAR_SUFFIX)
                if hmac_sidecar.exists():
                    hmac_sidecar.unlink()
                manifest = f.with_suffix(f.suffix + _MANIFEST_SUFFIX)
                if manifest.exists():
                    manifest.unlink()
                # E-2 (H-284): Begleitdateien, die fruehere Versionen beim Pruefen
                # neben der Sicherung anlegten (leeres WAL, Index) -- mit ihr entfernen.
                for suffix in ("-wal", "-shm"):
                    journal = f.with_name(f.name + suffix)
                    if journal.exists() and (suffix == "-shm" or journal.stat().st_size == 0):
                        journal.unlink()
                pruned += 1
            except OSError as exc:
                logger.warning("Konnte altes Backup nicht loeschen: %s (%s)", f, exc)
    return pruned


def replicate_offsite(
    backup_path: str | Path,
    target: str,
    *,
    ssh_key_path: str | None = None,
    ssh_port: int = 22,
    timeout_seconds: int = 120,
) -> OffsiteReplicationResult:
    """Kopiert ein bereits erstelltes lokales Backup an einen zweiten CH-Standort.

    Roadmap #15 (2026-08-07): das lokale SQLCipher-Backup schuetzt gegen
    Datenverlust durch Anwendungsfehler/versehentliches Loeschen, aber NICHT
    gegen einen Ausfall des Standorts selbst (Hardware/RZ). Diese Funktion
    ergaenzt eine Off-Site-Kopie via `rsync` ueber SSH -- die Datei ist
    (bei aktivem SQLCipher) bereits verschluesselt, bevor sie den Host
    verlaesst; SSH verschluesselt zusaetzlich den Transport.

    Parameter
    ---------
    backup_path
        Pfad zur lokalen Backup-Datei (aus `backup_database().path`). Die
        `.sha256`- und `.hmac256`-Sidecar-Dateien werden automatisch
        mitkopiert, falls vorhanden, damit der Remote-Host Integritaet UND
        (bei konfiguriertem backup_hmac_key) Authentizitaet unabhaengig
        pruefen kann.
    target
        rsync-Ziel, z.B. "ares-offsite@backup-host.example:/srv/ares-offsite/".
        Muss auf ein Verzeichnis zeigen (trailing slash empfohlen).
    ssh_key_path
        Optionaler Pfad zu einem privaten SSH-Key. Leer/None -> rsync nutzt
        die Default-SSH-Konfiguration des Users (~/.ssh/config).
    timeout_seconds
        Hartes Zeitlimit -- ein haengender Netzwerk-Transfer darf den
        (taeglichen) Backup-Scheduler nie blockieren.

    Fail-soft by design
    --------------------
    Wirft NIE eine Exception. Jeder Fehler (rsync fehlt, SSH-Auth
    fehlgeschlagen, Netzwerk-Timeout, falsches Ziel) liefert
    `OffsiteReplicationResult(ok=False, detail=...)` und wird geloggt --
    das bereits erfolgreiche LOKALE Backup darf dadurch nie nachtraeglich als
    Fehlschlag erscheinen. Aufrufer (z.B. backup_scheduler.py) entscheidet,
    ob/wie ein wiederholtes Offsite-Versagen eskaliert wird (z.B. Alerting).
    """
    backup_path = Path(backup_path).expanduser().resolve()
    if not backup_path.exists():
        return OffsiteReplicationResult(
            ok=False, target=target,
            detail=f"Backup-Datei nicht gefunden: {backup_path}",
        )
    if not target or not target.strip():
        return OffsiteReplicationResult(
            ok=False, target=target,
            detail="Kein Offsite-Ziel konfiguriert (backup_offsite_target leer).",
        )
    if shutil.which("rsync") is None:
        return OffsiteReplicationResult(
            ok=False, target=target,
            detail="rsync ist auf diesem Host nicht installiert.",
        )

    sidecar = backup_path.with_suffix(backup_path.suffix + ".sha256")
    # SEC-007: HMAC-Sidecar (falls vorhanden) ebenfalls mitkopieren, sonst
    # kann der Remote-Host die Authentizitaet nicht unabhaengig pruefen.
    hmac_sidecar = backup_path.with_suffix(backup_path.suffix + _HMAC_SIDECAR_SUFFIX)
    sources = (
        [str(backup_path)]
        + ([str(sidecar)] if sidecar.exists() else [])
        + ([str(hmac_sidecar)] if hmac_sidecar.exists() else [])
    )

    ssh_cmd = f"ssh -p {int(ssh_port)}"
    if ssh_key_path and ssh_key_path.strip():
        ssh_cmd += f" -i {ssh_key_path.strip()}"

    cmd = ["rsync", "-az", "--timeout", str(int(timeout_seconds)), "-e", ssh_cmd, *sources, target]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.warning("Offsite-Backup-Replikation fehlgeschlagen (%s): %s", target, exc)
        return OffsiteReplicationResult(ok=False, target=target, detail=str(exc))

    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or f"rsync exit code {proc.returncode}").strip()
        logger.warning("Offsite-Backup-Replikation fehlgeschlagen (%s): %s", target, detail)
        return OffsiteReplicationResult(ok=False, target=target, detail=detail)

    logger.info("Offsite-Backup-Replikation ok | source=%s target=%s", backup_path, target)
    return OffsiteReplicationResult(ok=True, target=target, detail="ok")
