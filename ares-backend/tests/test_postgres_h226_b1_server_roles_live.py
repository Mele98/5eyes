"""H-226 B1 live auf PostgreSQL: Migrator, Web ohne DDL, Worker-Sperre, Timeouts.

Wegwerf-Schema, Migrator (``run_migrator``) als Owner, Web/Worker ueber eine
unprivilegierte App-Rolle (LOGIN NOSUPERUSER NOBYPASSRLS, keine Ownership):

* Migrator richtet ein leeres Schema bis zum Alembic-Kopf mit RLS ein;
* Web-Pruefung (zwei Replikate) laeuft ohne ein einziges DDL auf echten Objekten;
* App-Rolle mit Ownership oder Superuser wird typisiert abgewiesen;
* nicht freigegebene Schema-Revision sperrt, freigegebene wird akzeptiert;
* hoechstens ein Worker je Schema (WORKER_LEASE_HELD), Sperre faellt mit Freigabe;
* Statement-/Lock-/Idle-Timeout und Pool kommen aus den Betriebswerten.

Uebersprungen ohne ``POSTGRES_TEST_DATABASE_URL``; im CI-Job ``postgres-rls``
Pflicht.
"""
from __future__ import annotations

import os
import re
import sys
import threading
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import make_url

POSTGRES_URL = os.getenv("POSTGRES_TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not POSTGRES_URL,
    reason="POSTGRES_TEST_DATABASE_URL nicht gesetzt; ohne echtes Postgres nicht pruefbar",
)

BACKEND_ROOT = Path(__file__).resolve().parents[1]
for _path in (str(BACKEND_ROOT), str(BACKEND_ROOT / "tests")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from config import settings  # noqa: E402
from database import _expected_alembic_head, create_app_engine  # noqa: E402
from services.postgres_rls import PostgresAppRoleOwnsSchema, tenant_scoped_table_names  # noqa: E402
from services.server_profile import (  # noqa: E402
    SERVER_SCHEMA_NOT_READY,
    WORKER_LEASE_HELD,
    ServerProfileError,
    acquire_worker_lease,
    release_worker_lease,
    run_migrator,
    verify_server_schema,
)
from tests.test_postgres_mandate_evidence_tenant_boundary_live import _qi, _scoped_url  # noqa: E402

DDL = re.compile(r"^\s*(CREATE|ALTER|DROP|GRANT|REVOKE|COMMENT|TRUNCATE)\b", re.IGNORECASE)
SERVER_VALUES = {
    "server_profile": True,
    "process_role": "web",
    "db_pool_size": 3,
    "db_max_overflow": 1,
    "db_connect_timeout_seconds": 5,
    "db_statement_timeout_ms": 4321,
    "db_lock_timeout_ms": 1234,
    "db_idle_in_transaction_timeout_ms": 5678,
    "schema_compatible_revisions": "",
    "kek_provider": "local",
    "kek_local_keyring": '{"t1": "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8="}',
    "kek_current_version": "t1",
}


@pytest.fixture()
def server_db(monkeypatch):
    import psycopg  # noqa: F401 -- bei gesetzter URL Pflicht

    assert POSTGRES_URL is not None
    for key, value in SERVER_VALUES.items():
        monkeypatch.setattr(settings, key, value, raising=False)
    token = uuid.uuid4().hex[:12]
    schema, role, password = f"h226_{token}", f"h226_app_{token}", f"pw_{token}"
    trust_role = f"h226_rt_{token}"  # H-226 B5d: Vertrauensrolle (<p>_runtime)
    admin = create_engine(POSTGRES_URL, future=True)
    with admin.begin() as conn:
        conn.execute(text(f"CREATE SCHEMA {_qi(schema)}"))
        conn.execute(text(f"CREATE ROLE {_qi(trust_role)} NOLOGIN NOSUPERUSER NOBYPASSRLS"))
    monkeypatch.setattr(settings, "db_rls_trust_role", trust_role, raising=False)
    scoped = _scoped_url(POSTGRES_URL, schema)
    owner = create_engine(scoped, future=True)
    app_url = make_url(scoped).set(username=role, password=password).render_as_string(hide_password=False)
    engines = []
    try:
        monkeypatch.setattr(settings, "process_role", "migrator")
        result = run_migrator(owner)
        monkeypatch.setattr(settings, "process_role", "web")
        with owner.begin() as conn:
            conn.execute(text(f"CREATE ROLE {_qi(role)} LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD '{password}'"))
            conn.execute(text(f"GRANT {_qi(trust_role)} TO {_qi(role)}"))
            conn.execute(text(f"GRANT USAGE ON SCHEMA {_qi(schema)} TO {_qi(role)}"))
            conn.execute(text(
                f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {_qi(schema)} TO {_qi(role)}"))
            conn.execute(text(f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA {_qi(schema)} TO {_qi(role)}"))

        def app_engine():
            eng = create_app_engine(database_url=app_url)
            engines.append(eng)
            return eng

        yield {"owner": owner, "admin": admin, "app_engine": app_engine, "schema": schema,
               "role": role, "trust_role": trust_role, "password": password, "migrated": result}
    finally:
        for eng in engines:
            eng.dispose()
        owner.dispose()
        with admin.begin() as conn:
            conn.execute(text(f"DROP SCHEMA IF EXISTS {_qi(schema)} CASCADE"))
            conn.execute(text(f"DROP ROLE IF EXISTS {_qi(role)}"))
            conn.execute(text(f"DROP ROLE IF EXISTS {_qi(trust_role)}"))
        admin.dispose()


def _capture_ddl(engine) -> list[str]:
    seen: list[str] = []

    @event.listens_for(engine, "before_cursor_execute")
    def _record(conn, cursor, statement, parameters, context, executemany):
        _ = conn, cursor, parameters, context, executemany
        # Die RLS-Soll-Probe arbeitet auf einer TEMP-Tabelle im eigenen
        # Temp-Schema und wird zurueckgerollt -- kein Objekt der Installation.
        if DDL.match(statement) and "pg_temp." not in statement and "CREATE TEMP TABLE" not in statement:
            seen.append(statement)

    return seen


def test_migrator_builds_empty_schema_to_head_with_forced_rls(server_db):
    assert server_db["migrated"] == {"status": "migrated", "revision": _expected_alembic_head()}
    with server_db["owner"].connect() as conn:
        rows = conn.execute(text(
            "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = :s AND c.relkind = 'r' AND c.relrowsecurity AND c.relforcerowsecurity"
        ), {"s": server_db["schema"]}).scalars().all()
    assert set(tenant_scoped_table_names()) <= set(rows)


def test_two_web_replicas_verify_without_any_ddl(server_db):
    replicas = [server_db["app_engine"]() for _ in range(2)]
    captured = [_capture_ddl(eng) for eng in replicas]
    results: list[object] = [None, None]

    def _run(i):
        try:
            results[i] = verify_server_schema(replicas[i])
        except Exception as exc:  # noqa: BLE001 -- Ergebnis wird unten geprueft
            results[i] = exc

    threads = [threading.Thread(target=_run, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    for result in results:
        assert isinstance(result, list) and set(result) == set(tenant_scoped_table_names()), result
    assert captured == [[], []]
    # Positivkontrolle: derselbe Faenger sieht echtes DDL ueber die App-Rolle.
    control = server_db["app_engine"]()
    seen = _capture_ddl(control)
    with control.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS h226_never_created"))
    assert seen == ["DROP TABLE IF EXISTS h226_never_created"]


def test_role_owning_a_table_is_refused(server_db):
    with server_db["admin"].begin() as conn:
        conn.execute(text(f"ALTER TABLE {_qi(server_db['schema'])}.clients OWNER TO {_qi(server_db['role'])}"))
    with pytest.raises(PostgresAppRoleOwnsSchema, match="SERVER_APP_ROLE_OWNS_SCHEMA"):
        verify_server_schema(server_db["app_engine"]())


def test_superuser_connection_is_refused(server_db):
    with server_db["admin"].connect() as conn:
        is_super = conn.execute(text("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")).scalar()
    if not is_super:
        pytest.skip("Testverbindung ist kein Superuser")
    with pytest.raises(PostgresAppRoleOwnsSchema, match="SERVER_APP_ROLE_PRIVILEGED"):
        verify_server_schema(server_db["owner"])


def test_unreleased_revision_blocks_and_released_one_is_accepted(server_db, monkeypatch):
    head = _expected_alembic_head()
    with server_db["owner"].begin() as conn:
        conn.execute(text("UPDATE alembic_version SET version_num = '0123456789ab'"))
    with pytest.raises(ServerProfileError) as exc:
        verify_server_schema(server_db["app_engine"]())
    assert exc.value.reason_code == SERVER_SCHEMA_NOT_READY
    monkeypatch.setattr(settings, "schema_compatible_revisions", "0123456789ab")
    assert verify_server_schema(server_db["app_engine"]())
    with server_db["owner"].begin() as conn:
        conn.execute(text("UPDATE alembic_version SET version_num = :h"), {"h": head})


def test_only_one_worker_per_schema(server_db):
    eng = server_db["app_engine"]()
    first = acquire_worker_lease(eng)
    try:
        with pytest.raises(ServerProfileError) as exc:
            acquire_worker_lease(server_db["app_engine"]())
        assert exc.value.reason_code == WORKER_LEASE_HELD
    finally:
        release_worker_lease(first)
    release_worker_lease(acquire_worker_lease(eng))


def test_session_timeouts_and_pool_come_from_operating_values(server_db):
    eng = server_db["app_engine"]()
    assert eng.pool.size() == 3
    with eng.connect() as conn:
        shown = {guc: conn.execute(text(f"SHOW {guc}")).scalar()
                 for guc in ("statement_timeout", "lock_timeout", "idle_in_transaction_session_timeout")}
    assert shown == {"statement_timeout": "4321ms", "lock_timeout": "1234ms",
                     "idle_in_transaction_session_timeout": "5678ms"}


def test_worker_entry_runs_and_stops_with_lease(server_db, monkeypatch):
    import scripts.server_worker as worker

    eng = server_db["app_engine"]()
    monkeypatch.setattr(settings, "process_role", "worker")
    # H-226 B8 (AC-30): ohne worker.lease_policy startet kein Worker.
    monkeypatch.setattr(settings, "worker_lease_seconds", 60, raising=False)
    monkeypatch.setattr(settings, "worker_heartbeat_seconds", 15, raising=False)
    monkeypatch.setattr(worker, "engine", eng)
    monkeypatch.setattr(worker, "start_price_scheduler", lambda: None)
    stop = threading.Event()
    stop.set()
    assert worker.run(stop) == 0
    # Sperre nach sauberem Ende wieder frei.
    release_worker_lease(acquire_worker_lease(eng))
    held = acquire_worker_lease(eng)
    try:
        assert worker.run(stop) == 2
    finally:
        release_worker_lease(held)
    import database

    assert database.current_worker_fence() == (None, None)  # kein Token bleibt im Prozess
    monkeypatch.setattr(settings, "worker_lease_seconds", None, raising=False)
    assert worker.run(stop) == 2  # WORKER_LEASE_POLICY_MISSING


def test_expand_probe_old_version_keeps_working_on_expanded_schema(server_db, monkeypatch):
    """B1c Expand/Contract-Probe: der Migrator des naechsten Releases erweitert
    das Schema (neue nullable Spalte, neue Revision). Die laufende Version ist
    ohne Freigabe nicht bereit, mit freigegebener Revision bereit und schreibt
    weiter ueber ihre unveraenderten Modelle."""
    import datetime

    from sqlalchemy.orm import sessionmaker

    from models.tenant import DEFAULT_TENANT_ID, Tenant
    from services.tenant_context import set_tenant_context

    head = _expected_alembic_head()
    with server_db["owner"].begin() as conn:
        conn.execute(text("ALTER TABLE tenants ADD COLUMN h226_next_release_note TEXT"))
        conn.execute(text("UPDATE alembic_version SET version_num = 'fedcba987654'"))
    eng = server_db["app_engine"]()
    try:
        with pytest.raises(ServerProfileError) as exc:
            verify_server_schema(eng)
        assert exc.value.reason_code == SERVER_SCHEMA_NOT_READY
        monkeypatch.setattr(settings, "schema_compatible_revisions", "fedcba987654")
        assert verify_server_schema(eng)
        now = datetime.datetime.now(datetime.UTC).isoformat()
        with sessionmaker(bind=eng)() as session:
            set_tenant_context(session, DEFAULT_TENANT_ID)
            tenant = session.get(Tenant, DEFAULT_TENANT_ID)
            assert tenant is not None
            tenant.updated_at = now
            session.commit()
    finally:
        with server_db["owner"].begin() as conn:
            conn.execute(text("UPDATE alembic_version SET version_num = :h"), {"h": head})


# ---------------------------------------------------------------------------
# K-11 / Codex H-287: Migrator nie ohne belegte Sicherung
# ---------------------------------------------------------------------------

def _k11_evidence(database: str, revision: str) -> str:
    import json
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    return json.dumps({
        "backup_reference": "k11-live-probe",
        "database": database,
        "schema_revision": revision,
        "taken_at": (now - timedelta(minutes=20)).isoformat(),
        "restore_verified_at": (now - timedelta(minutes=2)).isoformat(),
    })


def test_migrator_at_head_needs_no_backup_evidence(server_db, monkeypatch):
    monkeypatch.setattr(settings, "pre_migration_backup_evidence", "", raising=False)
    monkeypatch.setattr(settings, "process_role", "migrator")
    assert run_migrator(server_db["owner"])["status"] == "migrated"


def test_migrator_with_pending_migration_requires_matching_backup_evidence(server_db, monkeypatch):
    from services import backup as backup_service
    from services.server_profile import backup_before_schema_migration

    owner = server_db["owner"]
    database = make_url(POSTGRES_URL).database
    head = _expected_alembic_head()
    monkeypatch.setattr(settings, "process_role", "migrator")
    monkeypatch.setattr(settings, "pre_migration_backup_evidence", "", raising=False)
    with owner.begin() as conn:  # Bestand auf einem aelteren Stand: Migration offen
        conn.execute(text("UPDATE alembic_version SET version_num = 'k11_vorher'"))
    try:
        assert backup_service.postgres_migration_state(owner) == ("pending", "k11_vorher")
        # Ohne Nachweis: typisierter Abbruch, nichts wird migriert.
        with pytest.raises(ServerProfileError) as err:
            run_migrator(owner)
        assert err.value.reason_code == "PRE_MIGRATION_BACKUP_FAILED"
        with owner.connect() as conn:
            assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == "k11_vorher"
        # Nachweis einer anderen Datenbank bzw. eines anderen Stands gilt nicht.
        for wrong in (_k11_evidence("andere_db", "k11_vorher"), _k11_evidence(database, head)):
            monkeypatch.setattr(settings, "pre_migration_backup_evidence", wrong, raising=False)
            with pytest.raises(backup_service.PreMigrationBackupError):
                backup_before_schema_migration(owner)
        # Passender Nachweis: die Vorbedingung ist erfuellt.
        monkeypatch.setattr(settings, "pre_migration_backup_evidence", _k11_evidence(database, "k11_vorher"), raising=False)
        assert backup_before_schema_migration(owner)["backup_reference"] == "k11-live-probe"
    finally:
        with owner.begin() as conn:
            conn.execute(text("UPDATE alembic_version SET version_num = :head"), {"head": head})
