"""K-11 (Kaeuferpruefung H-282): Backup-Nachholen und Sicherung vor Migration.

Befund: das taegliche Backup lief nur, wenn die App um 03:00 offen war, und
wurde nie nachgeholt; vor einer Schema-Migration gab es keine Sicherung.

Belegt wird:

* verpasster Termin -> beim naechsten Takt genau EIN Backup (Sperre gegen
  Doppellaeufe, Faelligkeit innerhalb der Sperre geprueft);
* nicht verpasster Termin -> kein Backup; gescheiterter Nachholversuch wird
  nicht in jedem Takt wiederholt;
* der Scheduler registriert den Nachhol-Takt mit Sofortlauf beim Start;
* Migration: bei bestehender Datenbank mit Daten liegt die Sicherung
  geprueft vor, BEVOR migriert wird; scheitert sie, wird nicht migriert
  (typisierter Startgrund); leere/fehlende Datenbank und unveraenderter
  Schema-Stand sichern nicht.

Alle Datenbanken liegen in ``tmp_path``; die Uhr ist gestellt.
"""
from __future__ import annotations

import sqlite3
import threading
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

import backup_scheduler
from config import settings
from core.startup_status import STARTUP_REASONS, startup_reason_for
from services import backup as backup_service
from services import server_profile

ZURICH = ZoneInfo("Europe/Zurich")
BACKEND = Path(__file__).resolve().parent.parent


def _zurich(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=ZURICH).astimezone(timezone.utc)


def _make_db(path: Path, *, rows: int = 1) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE clients (id INTEGER PRIMARY KEY, name TEXT)")
    for i in range(rows):
        con.execute("INSERT INTO clients (name) VALUES (?)", (f"Kunde {i}",))
    con.commit()
    con.close()
    return path.resolve()


def _user_version(path: Path) -> int:
    con = sqlite3.connect(path)
    try:
        return int(con.execute("PRAGMA user_version").fetchone()[0])
    finally:
        con.close()


def _backups(directory: Path) -> list[Path]:
    return sorted(directory.glob("ares-backup-*.db")) if directory.exists() else []


@pytest.fixture
def env(monkeypatch, tmp_path):
    db = _make_db(tmp_path / "daten" / "ares.db")
    backups = tmp_path / "sicherungen"
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{db.as_posix()}", raising=False)
    monkeypatch.setattr(settings, "db_path", str(db), raising=False)
    monkeypatch.setattr(settings, "db_use_sqlcipher", False, raising=False)
    monkeypatch.setattr(settings, "backup_dir", str(backups), raising=False)
    monkeypatch.setattr(settings, "backup_enabled", True, raising=False)
    monkeypatch.setattr(settings, "backup_offsite_enabled", False, raising=False)
    monkeypatch.setattr(settings, "backup_alert_webhook_url", "", raising=False)
    monkeypatch.setattr(settings, "backup_hmac_key", "", raising=False)
    monkeypatch.setattr(settings, "backup_scheduler_timezone", "Europe/Zurich", raising=False)
    monkeypatch.setattr(settings, "backup_scheduler_hour", 3, raising=False)
    monkeypatch.setattr(settings, "backup_scheduler_minute", 0, raising=False)
    monkeypatch.setattr(backup_scheduler, "_last_failed_attempt_at", None)
    monkeypatch.setattr(backup_scheduler, "_snapshot_anchor", None)
    return db, backups


# ---------------------------------------------------------------------------
# (a) Nachholen
# ---------------------------------------------------------------------------

def test_previous_scheduled_run_is_the_latest_slot_not_after_now(env):
    assert backup_scheduler.previous_scheduled_run(_zurich(12, 8)) == _zurich(12, 3)
    assert backup_scheduler.previous_scheduled_run(_zurich(12, 2, 59)) == _zurich(11, 3)
    assert backup_scheduler.previous_scheduled_run(_zurich(12, 3)) == _zurich(12, 3)


def test_missed_slot_is_caught_up_exactly_once(env):
    db, backups = env
    # Letzte Sicherung: vorgestern 03:00. Die App war gestern und heute um
    # 03:00 geschlossen und wird heute um 08:00 gestartet.
    backup_service.backup_database(
        target_dir=backups, source_db_path=db, timestamp=_zurich(10, 3), retain_days=0,
    )
    assert len(_backups(backups)) == 1
    now = _zurich(12, 8)
    assert backup_scheduler.backup_due(now) is True

    assert backup_scheduler.run_backup_if_due(now) is True
    assert len(_backups(backups)) == 2
    assert backup_service.last_successful_backup_at(backups) == now.replace(microsecond=0)

    # Jeder weitere Takt desselben Tages: nichts mehr faellig.
    for later in (now + timedelta(minutes=15), now + timedelta(hours=6), _zurich(13, 2, 45)):
        assert backup_scheduler.run_backup_if_due(later) is False
    assert len(_backups(backups)) == 2
    # Der naechste verpasste Termin wird wieder nachgeholt.
    assert backup_scheduler.run_backup_if_due(_zurich(13, 9)) is True
    assert len(_backups(backups)) == 3


def test_first_start_without_any_backup_catches_up(env):
    _, backups = env
    assert backup_scheduler.run_backup_if_due(_zurich(12, 8)) is True
    assert len(_backups(backups)) == 1


def test_no_catch_up_when_slot_was_not_missed(env):
    db, backups = env
    backup_service.backup_database(
        target_dir=backups, source_db_path=db, timestamp=_zurich(12, 3), retain_days=0,
    )
    assert backup_scheduler.run_backup_if_due(_zurich(12, 8)) is False
    assert backup_scheduler.run_backup_if_due(_zurich(13, 2, 59)) is False
    assert len(_backups(backups)) == 1


def test_backup_without_checksum_sidecar_is_not_a_successful_backup(env):
    db, backups = env
    result = backup_service.backup_database(
        target_dir=backups, source_db_path=db, timestamp=_zurich(12, 3), retain_days=0,
    )
    (backups / "ares-backup-20261212-070000.db.partial").write_bytes(b"x")
    assert backup_service.last_successful_backup_at(backups) == _zurich(12, 3)
    result.path.with_suffix(".db.sha256").unlink()
    assert backup_service.last_successful_backup_at(backups) is None
    assert backup_scheduler.backup_due(_zurich(12, 8)) is True


def test_concurrent_ticks_run_only_one_backup(env, monkeypatch):
    _, backups = env
    real = backup_service.backup_database
    entered, release, calls = threading.Event(), threading.Event(), []

    def slow_backup(**kwargs):
        calls.append(kwargs)
        entered.set()
        assert release.wait(20)
        return real(**kwargs)

    monkeypatch.setattr(backup_service, "backup_database", slow_backup)
    now = _zurich(12, 8)
    results = []
    worker = threading.Thread(target=lambda: results.append(backup_scheduler.run_backup_if_due(now)))
    worker.start()
    try:
        assert entered.wait(20)
        # Zweiter Takt UND der 03:00-Job waehrend des laufenden Nachholens.
        assert backup_scheduler.run_backup_if_due(now) is False
        backup_scheduler._run_backup_job()
    finally:
        release.set()
        worker.join(20)
    assert results == [True]
    assert len(calls) == 1
    assert len(_backups(backups)) == 1
    # Danach ist nichts mehr faellig.
    assert backup_scheduler.run_backup_if_due(now + timedelta(minutes=15)) is False
    assert len(calls) == 1


def test_failed_catch_up_is_not_retried_every_tick(env, monkeypatch):
    _, backups = env
    attempts, alerts = [], []

    def failing(**kwargs):
        attempts.append(kwargs)
        raise OSError("Datentraeger voll")

    monkeypatch.setattr(backup_service, "backup_database", failing)
    monkeypatch.setattr(backup_scheduler, "_alert_backup_problem", lambda **k: alerts.append(k))
    now = _zurich(12, 8)
    assert backup_scheduler.run_backup_if_due(now) is False
    assert backup_scheduler.run_backup_if_due(now + timedelta(minutes=15)) is False
    assert backup_scheduler.run_backup_if_due(now + timedelta(minutes=45)) is False
    assert len(attempts) == 1 and len(alerts) == 1
    assert _backups(backups) == []


def test_failed_catch_up_retries_after_the_retry_window(env, monkeypatch):
    _, backups = env
    real = backup_service.backup_database
    state = {"fail": True, "attempts": 0}

    def flaky(**kwargs):
        state["attempts"] += 1
        if state["fail"]:
            raise OSError("Datentraeger voll")
        return real(**kwargs)

    monkeypatch.setattr(backup_service, "backup_database", flaky)
    monkeypatch.setattr(backup_scheduler, "_alert_backup_problem", lambda **k: None)
    now = _zurich(12, 8)
    assert backup_scheduler.run_backup_if_due(now) is False
    state["fail"] = False
    assert backup_scheduler.run_backup_if_due(now + timedelta(minutes=30)) is False
    assert state["attempts"] == 1
    assert backup_scheduler.run_backup_if_due(now + backup_scheduler._CATCHUP_RETRY_AFTER) is True
    assert state["attempts"] == 2 and len(_backups(backups)) == 1


def test_scheduler_registers_catch_up_tick_running_immediately(env, monkeypatch):
    jobs = {}

    class FakeScheduler:
        running = False

        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def add_job(self, func, **kwargs):
            jobs[kwargs["id"]] = (func, kwargs)

        def start(self):
            self.running = True

        def shutdown(self, wait=False):
            self.running = False

    monkeypatch.setattr(backup_scheduler, "BackgroundScheduler", FakeScheduler)
    monkeypatch.setattr(backup_scheduler, "_scheduler", None)
    monkeypatch.setattr(settings, "backup_scheduler_enabled", True, raising=False)
    before = datetime.now(timezone.utc)
    backup_scheduler.start_backup_scheduler()
    try:
        assert set(jobs) == {"daily_db_backup", "db_backup_catchup"}
        func, kwargs = jobs["db_backup_catchup"]
        assert func is backup_scheduler.run_backup_if_due
        # Sofortlauf beim Start (nicht erst nach dem ersten Intervall).
        assert before - timedelta(seconds=5) <= kwargs["next_run_time"] <= datetime.now(timezone.utc)
        assert kwargs["trigger"].interval == timedelta(minutes=backup_scheduler._CATCHUP_TICK_MINUTES)
    finally:
        backup_scheduler.stop_backup_scheduler()


# ---------------------------------------------------------------------------
# (b) Sicherung vor Migration
# ---------------------------------------------------------------------------

def _desktop_start(migrate) -> None:
    """Die drei Schritte des Desktop-Starts (main.lifespan, Reihenfolge per
    AST-Test unten gesichert)."""
    server_profile.backup_before_schema_migration()
    migrate()
    server_profile.mark_schema_migrated()


def _migration(db: Path, backups: Path, seen: list):
    def migrate():
        files = _backups(backups)
        seen.append([
            (f.name, backup_service._integrity_check_ok(f), f.with_suffix(".db.sha256").is_file())
            for f in files
        ])
        con = sqlite3.connect(db)
        con.execute("ALTER TABLE clients ADD COLUMN migrated INTEGER DEFAULT 1")
        con.commit()
        con.close()

    return migrate


def _columns(path: Path) -> list[str]:
    con = sqlite3.connect(path)
    try:
        return [row[1] for row in con.execute("PRAGMA table_info(clients)")]
    finally:
        con.close()


def test_existing_database_is_backed_up_and_verified_before_migration(env):
    db, backups = env
    seen: list = []
    assert backup_service.pre_migration_state(db) == backup_service.PRE_MIGRATION_PENDING

    _desktop_start(_migration(db, backups, seen))

    # Zum Zeitpunkt der Migration lag genau eine gepruefte Sicherung vor ...
    assert len(seen) == 1 and len(seen[0]) == 1
    name, integrity_ok, has_sidecar = seen[0][0]
    assert integrity_ok is True and has_sidecar is True
    # ... und sie enthaelt den Stand VOR der Migration.
    assert "migrated" not in _columns(backups / name)
    assert "migrated" in _columns(db)
    assert (backups / (name + ".json")).is_file()
    # Der Schema-Stand ist festgehalten: der naechste Start sichert nicht erneut.
    assert _user_version(db) == backup_service.schema_fingerprint()
    assert backup_service.pre_migration_state(db) == backup_service.PRE_MIGRATION_CURRENT
    calls = []
    _desktop_start(lambda: calls.append(len(_backups(backups))))
    assert calls == [1]


def test_changed_schema_fingerprint_triggers_a_new_backup(env, monkeypatch):
    db, backups = env
    _desktop_start(lambda: None)
    assert len(_backups(backups)) == 1
    # Neuer Programm-/Schema-Stand (z. B. nach einem Update).
    current = backup_service.schema_fingerprint()
    monkeypatch.setattr(backup_service, "schema_fingerprint", lambda: current + 1)
    monkeypatch.setattr(
        backup_service, "datetime",
        type("Clock", (), {"now": staticmethod(lambda tz=None: _zurich(13, 9)),
                           "strptime": staticmethod(datetime.strptime)}),
    )
    calls = []
    _desktop_start(lambda: calls.append(len(_backups(backups))))
    assert calls == [2]
    assert _user_version(db) == current + 1


def test_backup_failure_blocks_the_migration(env, monkeypatch):
    db, backups = env
    before = db.read_bytes()

    def failing(**kwargs):
        raise OSError("Sicherungsordner nicht erreichbar")

    monkeypatch.setattr(backup_service, "backup_database", failing)
    migrated = []
    with pytest.raises(backup_service.PreMigrationBackupError) as excinfo:
        _desktop_start(lambda: migrated.append(1))
    assert migrated == []
    assert db.read_bytes() == before and _user_version(db) == 0
    assert _backups(backups) == []
    # Typisierter Startgrund fuer die Desktop-Shell.
    assert startup_reason_for(excinfo.value) == "PRE_MIGRATION_BACKUP_FAILED"
    assert "PRE_MIGRATION_BACKUP_FAILED" in STARTUP_REASONS


@pytest.mark.parametrize("damage", ["wrong_hash", "missing_file", "missing_sidecar", "corrupt_copy"])
def test_unverifiable_backup_blocks_the_migration(env, monkeypatch, damage):
    db, backups = env
    real = backup_service.backup_database

    def tampering(**kwargs):
        result = real(**kwargs)
        if damage == "wrong_hash":
            return replace(result, sha256="0" * 64)
        if damage == "missing_file":
            result.path.unlink()
        elif damage == "missing_sidecar":
            result.path.with_suffix(".db.sha256").unlink()
        else:
            data = bytearray(result.path.read_bytes())
            data[100:2000] = b"\xff" * 1900
            result.path.write_bytes(bytes(data))
        return result

    monkeypatch.setattr(backup_service, "backup_database", tampering)
    migrated = []
    with pytest.raises(backup_service.PreMigrationBackupError):
        _desktop_start(lambda: migrated.append(1))
    assert migrated == [] and _user_version(db) == 0


def test_unreadable_database_blocks_the_migration(env):
    db, backups = env
    db.write_bytes(b"das ist keine Datenbank " * 200)
    migrated = []
    with pytest.raises(backup_service.PreMigrationBackupError):
        _desktop_start(lambda: migrated.append(1))
    assert migrated == [] and _backups(backups) == []


def test_missing_or_empty_database_migrates_without_backup(env):
    db, backups = env
    db.unlink()
    assert backup_service.pre_migration_state(db) == backup_service.PRE_MIGRATION_NO_DATABASE
    migrated = []
    # Erststart: die "Migration" legt die Datenbank erst an.
    _desktop_start(lambda: (migrated.append(1), _make_db(db, rows=0)))
    assert migrated == [1] and _backups(backups) == []
    assert backup_service.pre_migration_state(db, fingerprint=12345) == backup_service.PRE_MIGRATION_NO_DATA
    # Der Stand der frisch angelegten Datenbank ist festgehalten.
    assert _user_version(db) == backup_service.schema_fingerprint()


def test_backup_disabled_does_not_switch_off_the_pre_migration_backup(env, monkeypatch):
    """Codex H-287: ``backup_enabled=false`` steuert nur den Zeitplan -- die
    Pflicht vor einer Migration wird nicht still zur Warnung."""
    db, backups = env
    monkeypatch.setattr(settings, "backup_enabled", False, raising=False)
    seen: list = []
    _desktop_start(_migration(db, backups, seen))
    assert len(_backups(backups)) == 1
    assert seen and seen[0] and seen[0][0][1] is True and seen[0][0][2] is True


def test_unreachable_postgres_blocks_the_migration(env, monkeypatch):
    """PostgreSQL ist kein Freipass mehr: laesst sich der Zustand nicht
    lesen, wird nicht migriert."""
    _, backups = env
    monkeypatch.setattr(settings, "database_url", "postgresql://ares@127.0.0.1:1/ares_k11", raising=False)
    monkeypatch.setattr(
        backup_service, "postgres_migration_state",
        lambda engine: (_ for _ in ()).throw(ConnectionError("down")),
    )
    migrated = []
    with pytest.raises(backup_service.PreMigrationBackupError):
        _desktop_start(lambda: migrated.append(1))
    assert migrated == [] and _backups(backups) == []


def test_in_memory_database_skips_the_backup(env, monkeypatch):
    _, backups = env
    monkeypatch.setattr(settings, "database_url", "sqlite:///:memory:", raising=False)
    migrated = []
    _desktop_start(lambda: migrated.append(1))
    assert migrated == [1] and _backups(backups) == []


def test_fingerprint_is_stable_and_never_zero():
    first, second = backup_service.schema_fingerprint(), backup_service.schema_fingerprint()
    assert first == second and 0 < first <= 0x7FFFFFFF


def test_desktop_start_backs_up_before_and_marks_after_init_db():
    import ast

    tree = ast.parse((BACKEND / "main.py").read_text(encoding="utf-8"))
    lifespan = next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "lifespan")
    branch = next(
        n for n in ast.walk(lifespan)
        if isinstance(n, ast.If) and isinstance(n.test, ast.Attribute) and n.test.attr == "migrate_schema"
    )
    steps = [stmt.value.func.id for stmt in branch.body
             if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call)]
    assert steps == ["backup_before_schema_migration", "init_db", "mark_schema_migrated"]
    # Der einzige init_db()-Aufruf des Startpfads steht in diesem Zweig.
    calls = [n.func.id for n in ast.walk(lifespan) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)]
    assert calls.count("init_db") == 1


def test_start_log_names_the_reason_when_the_backup_fails(env, monkeypatch, caplog):
    def failing(**kwargs):
        raise OSError("voll")

    monkeypatch.setattr(backup_service, "backup_database", failing)
    with caplog.at_level("CRITICAL", logger="services.server_profile"):
        with pytest.raises(backup_service.PreMigrationBackupError):
            server_profile.backup_before_schema_migration()
    assert any("Sicherung vor der Migration" in r.getMessage() for r in caplog.records)
