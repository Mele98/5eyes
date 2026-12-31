"""K-11 / Codex H-287 (17.12.): die Sicherung vor der Migration gilt fuer JEDEN
Einstieg -- nicht nur fuer den App-Start.

Befund (C-H283-13-03): ``setup.py`` und der Server-Migrator
(``services.server_profile.run_migrator``) riefen ``init_db`` ohne die
Vorbedingung; ``backup_enabled=false`` machte aus der Pflicht eine Warnung;
PostgreSQL war pauschal ausgenommen.

Vertrag: genau eine Vorbedingung (``backup_before_schema_migration`` ->
``services.backup.ensure_pre_migration_backup``) vor jedem ``init_db``.
SQLite-Datei: gepruefte Sicherung. PostgreSQL mit Bestand und offener
Migration: typisierter externer Sicherungs-/Restore-Nachweis.
"""
from __future__ import annotations

import ast
import json
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from config import settings  # noqa: E402
from services import backup as backup_service  # noqa: E402
from services import server_profile  # noqa: E402

# Einstiege, die init_db ohne Vorbedingung rufen duerfen -- mit Begruendung.
ALLOWED_WITHOUT_BACKUP = {
    # Wegwerf-Datenbank in einem frischen Temp-Verzeichnis (Selbsttest der EXE).
    "packaging_selftest_strategy.py:run_strategy_self_test",
}
NOW = datetime(2026, 12, 18, 9, 0, tzinfo=timezone.utc)


def _make_db(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE clients (id INTEGER PRIMARY KEY, name TEXT)")
    con.execute("INSERT INTO clients (name) VALUES ('Muster')")
    con.commit()
    con.close()
    return path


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
    monkeypatch.setattr(settings, "pre_migration_backup_evidence", "", raising=False)
    return db, backups


# ---------------------------------------------------------------------------
# Jeder Einstieg: kein init_db ohne Vorbedingung davor
# ---------------------------------------------------------------------------

def _functions_calling_init_db() -> dict[str, list[str]]:
    """``datei:funktion`` -> Namen der Aufrufe in Quelltextreihenfolge."""
    found: dict[str, list[str]] = {}
    skip = {"tests", "alembic", "node_modules", "build", "dist", "scripts"}
    skip |= {".venv", "venv", "__pycache__"}
    files = [p for p in BACKEND.rglob("*.py") if not (set(p.relative_to(BACKEND).parts[:-1]) & skip)]
    files += sorted((BACKEND / "scripts").glob("*.py"))
    for path in files:
        source = path.read_text(encoding="utf-8-sig")
        if "init_db" not in source:
            continue
        tree = ast.parse(source)
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) or fn.name == "init_db":
                continue
            calls = sorted(
                (n for n in ast.walk(fn) if isinstance(n, ast.Call)),
                key=lambda n: (n.lineno, n.col_offset),
            )
            names = [
                n.func.id if isinstance(n.func, ast.Name) else getattr(n.func, "attr", "")
                for n in calls
            ]
            if "init_db" in names:
                found[f"{path.relative_to(BACKEND).as_posix()}:{fn.name}"] = names
    return found


def test_every_entry_point_backs_up_before_init_db():
    found = _functions_calling_init_db()
    # Die drei von Codex benannten Einstiege und der Demo-Seed sind erfasst.
    for expected in ("main.py:lifespan", "services/server_profile.py:run_migrator",
                     "database.py:init_db_with_backup"):
        assert expected in found, f"{expected} nicht gefunden: {sorted(found)}"
    offenders = []
    for where, names in found.items():
        if where in ALLOWED_WITHOUT_BACKUP:
            continue
        first_init = names.index("init_db")
        if not {"backup_before_schema_migration", "ensure_pre_migration_backup"} & set(names[:first_init]):
            offenders.append(where)
        if "mark_schema_migrated" not in names[first_init:]:
            offenders.append(where + " (mark_schema_migrated fehlt)")
    # setup.py und der Demo-Seed migrieren nur noch ueber den gesicherten Weg.
    for relative in ("setup.py", "seed_external_demo.py"):
        tree = ast.parse((BACKEND / relative).read_text(encoding="utf-8-sig"))
        main = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "main")
        called = {n.func.id for n in ast.walk(main) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
        if "init_db_with_backup" not in called:
            offenders.append(f"{relative}:main (init_db_with_backup fehlt)")
    assert not offenders, "Migration ohne Sicherung davor: " + ", ".join(offenders)
    assert ALLOWED_WITHOUT_BACKUP <= set(found), "Ausnahmeliste nennt einen Einstieg, den es nicht mehr gibt"


# ---------------------------------------------------------------------------
# Server-Migrator (run_migrator) -- Verhalten, nicht nur Quelltext
# ---------------------------------------------------------------------------

@pytest.fixture
def migrator(monkeypatch):
    """run_migrator ohne die PostgreSQL-eigenen Vor- und Nachpruefungen; die
    Migration selbst ist ein Spion."""
    calls: list[str] = []
    monkeypatch.setattr(server_profile, "check_migrator_identity", lambda *a, **k: None)
    monkeypatch.setattr(server_profile, "preflight_configured_trust_role", lambda *a, **k: None)
    monkeypatch.setattr(server_profile, "init_db", lambda engine=None: calls.append("init_db"))
    return calls


def test_server_migrator_backs_up_a_sqlite_target_before_migrating(env, migrator, monkeypatch):
    db, backups = env
    engine = create_engine(f"sqlite:///{db.as_posix()}")
    seen: list[int] = []
    monkeypatch.setattr(
        server_profile, "init_db", lambda eng=None: (seen.append(len(_backups(backups))), migrator.append("init_db"))
    )
    with pytest.raises(Exception):  # Nachpruefung (alembic_version) gehoert nicht zu SQLite
        server_profile.run_migrator(engine)
    engine.dispose()
    assert migrator == ["init_db"]
    assert seen == [1], "die Sicherung muss VOR init_db vorliegen"
    assert backup_service._integrity_check_ok(_backups(backups)[0])


def test_server_migrator_does_not_migrate_when_the_backup_fails(env, migrator, monkeypatch):
    db, backups = env

    def failing(**kwargs):
        raise OSError("voll")

    monkeypatch.setattr(backup_service, "backup_database", failing)
    engine = create_engine(f"sqlite:///{db.as_posix()}")
    with pytest.raises(server_profile.ServerProfileError) as err:
        server_profile.run_migrator(engine)
    engine.dispose()
    assert err.value.reason_code == "PRE_MIGRATION_BACKUP_FAILED"
    assert migrator == [] and _backups(backups) == []


def test_server_migrator_backs_up_the_target_engine_not_the_active_database(env, migrator, tmp_path):
    """Der Migrator sichert die Datenbank, die er migriert -- auch wenn die
    aktive URL eine andere ist."""
    _, backups = env
    other = _make_db(tmp_path / "ziel" / "ziel.db")
    con = sqlite3.connect(other)
    con.execute("INSERT INTO clients (name) VALUES ('Zielbestand')")
    con.commit()
    con.close()
    engine = create_engine(f"sqlite:///{other.as_posix()}")
    with pytest.raises(Exception):
        server_profile.run_migrator(engine)
    engine.dispose()
    (copy,) = _backups(backups)
    con = sqlite3.connect(copy)
    try:
        assert [r[0] for r in con.execute("SELECT name FROM clients ORDER BY id")] == ["Muster", "Zielbestand"]
    finally:
        con.close()


# ---------------------------------------------------------------------------
# setup.py -- echter Lauf
# ---------------------------------------------------------------------------

def _run_setup(monkeypatch, order: list[str]):
    import importlib.util

    spec = importlib.util.spec_from_file_location("ares_setup_k11", BACKEND / "setup.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    import database

    monkeypatch.setattr(database, "bootstrap_sqlite_schema", lambda **k: order.append("bootstrap"))
    monkeypatch.setattr(database, "init_db", lambda *a, **k: order.append("init_db"))
    monkeypatch.setattr(sys, "argv", ["setup.py", "--password", "geheim-12345"])
    return module


def test_setup_backs_up_before_touching_the_schema(env, monkeypatch):
    db, backups = env
    order: list[str] = []
    module = _run_setup(monkeypatch, order)
    import database

    monkeypatch.setattr(
        database, "bootstrap_sqlite_schema",
        lambda **k: order.append(f"bootstrap nach {len(_backups(backups))} Sicherung(en)"),
    )

    class _Stop(Exception):
        pass

    def stop(*a, **k):
        order.append("init_db")
        raise _Stop()

    monkeypatch.setattr(database, "init_db", stop)
    with pytest.raises(SystemExit):  # setup faengt den Abbruch und endet mit 1
        module.main()
    assert order == ["bootstrap nach 1 Sicherung(en)", "init_db"]


def test_setup_does_not_migrate_when_the_backup_fails(env, monkeypatch, capsys):
    db, backups = env
    order: list[str] = []
    module = _run_setup(monkeypatch, order)

    def failing(**kwargs):
        raise OSError("voll")

    monkeypatch.setattr(backup_service, "backup_database", failing)
    before = db.read_bytes()
    with pytest.raises(SystemExit) as err:
        module.main()
    assert err.value.code == 1
    assert order == [], "weder Rohschema noch init_db duerfen laufen"
    assert db.read_bytes() == before
    assert "Sicherung vor der Migration nicht belegt" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# PostgreSQL: typisierter externer Nachweis
# ---------------------------------------------------------------------------

def _evidence(**overrides) -> str:
    data = {
        "backup_reference": "pgbackrest/2026-12-18T0830Z",
        "database": "ares_prod",
        "schema_revision": "abc123",
        "taken_at": (NOW - timedelta(minutes=30)).isoformat(),
        "restore_verified_at": (NOW - timedelta(minutes=5)).isoformat(),
    }
    data.update(overrides)
    return json.dumps({k: v for k, v in data.items() if v is not ...})


def _verify(raw):
    return backup_service.verify_external_backup_evidence(
        raw, database="ares_prod", schema_revision="abc123", now=NOW
    )


def test_matching_evidence_is_accepted():
    assert _verify(_evidence())["backup_reference"] == "pgbackrest/2026-12-18T0830Z"


@pytest.mark.parametrize("raw", [
    None,
    "",
    "kein json",
    "[]",
    _evidence(backup_reference="  "),
    _evidence(database="ares_test"),                       # andere Datenbank
    _evidence(schema_revision="alt999"),                   # Nachweis einer frueheren Migration
    _evidence(taken_at="2026-12-18T08:30:00"),             # ohne Zeitzone
    _evidence(taken_at="gestern"),
    _evidence(taken_at=(NOW + timedelta(minutes=1)).isoformat()),
    _evidence(restore_verified_at=(NOW - timedelta(hours=2)).isoformat()),  # Probe vor der Sicherung
    _evidence(restore_verified_at=...),                    # Restore-Probe fehlt
    _evidence(freigabe="ja"),                              # unbekanntes Feld
])
def test_missing_or_non_matching_evidence_is_refused(raw):
    with pytest.raises(backup_service.PreMigrationBackupError) as err:
        _verify(raw)
    assert err.value.reason_code == "PRE_MIGRATION_BACKUP_FAILED"


class _PgEngine:
    """Nur was die Vorbedingung von einer PostgreSQL-Engine liest."""

    class url:  # noqa: N801
        database = "ares_prod"

        @staticmethod
        def render_as_string(hide_password=False):
            return "postgresql+psycopg://migrator@db.intern:5432/ares_prod"


@pytest.mark.parametrize("state, with_evidence, migrates", [
    ("pending", False, False),
    ("pending", True, True),
    ("current", False, True),
    ("no_database", False, True),
])
def test_server_migrator_on_postgres_requires_evidence_only_for_a_pending_migration(
    env, migrator, monkeypatch, state, with_evidence, migrates
):
    monkeypatch.setattr(backup_service, "postgres_migration_state", lambda engine: (state, "abc123"))
    if with_evidence:
        now = datetime.now(timezone.utc)
        monkeypatch.setattr(settings, "pre_migration_backup_evidence", _evidence(
            taken_at=(now - timedelta(minutes=30)).isoformat(),
            restore_verified_at=(now - timedelta(minutes=5)).isoformat(),
        ))
    try:
        server_profile.run_migrator(_PgEngine())
    except server_profile.ServerProfileError as exc:
        assert exc.reason_code == "PRE_MIGRATION_BACKUP_FAILED"
        assert not migrates
    except Exception:  # Nachpruefung braucht eine echte Verbindung
        assert migrates
    assert migrator == (["init_db"] if migrates else [])
