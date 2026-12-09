"""H-226 B1 (ADR-016 E2): Prozessarten im Serverprofil.

Ohne ``server_profile`` bleibt alles wie bisher (ein Prozess migriert,
seedet und startet die Scheduler). Mit ``server_profile`` gilt:

* ``web``: HTTP, kein DDL, keine Seeds, keine Scheduler; prueft beim Start
  nur, dass Schema und Row-Level-Security vom Migrator eingerichtet sind.
* ``worker``: kein HTTP; Scheduler; hoechstens ein aktiver Worker je
  Datenbankschema (PostgreSQL-Advisory-Lock, Fencing folgt in B8).
* ``migrator``: einmaliger Deployment-Job; einziger Prozess mit DDL.

Konfigurationspflichten (PostgreSQL, Prozessrolle, Topologie, Pool,
Timeouts) prueft ``config._server_profile_problem`` schon beim Laden.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import Session

from backup_scheduler import start_backup_scheduler, stop_backup_scheduler
import database
from database import SchemaNotReadyError, database_healthcheck, init_db
from price_updater import start_price_scheduler, stop_price_scheduler
from core.kek_provider import KeyContext, require_current_provider, unwrap_key, wrap_key
from services.postgres_rls import (
    PostgresRlsTrustError,
    preflight_configured_trust_role,
    verify_postgres_rls_without_ddl,
)

SERVER_PROCESS_ROLE_NOT_HTTP = "SERVER_PROCESS_ROLE_NOT_HTTP"
SERVER_PROCESS_ROLE_MISMATCH = "SERVER_PROCESS_ROLE_MISMATCH"
SERVER_SCHEMA_NOT_READY = "SERVER_SCHEMA_NOT_READY"
WORKER_LEASE_HELD = "WORKER_LEASE_HELD"
SERVER_KEK_PROBE_FAILED = "SERVER_KEK_PROBE_FAILED"
SERVER_MIGRATOR_NOT_SCHEMA_OWNER = "SERVER_MIGRATOR_NOT_SCHEMA_OWNER"
SERVER_MIGRATOR_SUPERUSER_LOGIN = "SERVER_MIGRATOR_SUPERUSER_LOGIN"

_MIGRATOR_IDENTITY_SQL = text(
    "SELECT (SELECT rolsuper FROM pg_roles WHERE rolname = session_user), "
    "coalesce((SELECT nspowner = (SELECT oid FROM pg_roles WHERE rolname = current_user) "
    "FROM pg_namespace WHERE nspname = current_schema()), false)"
)

# Schema-gebunden: zwei Installationen in derselben Datenbank (eigene Schemas)
# sperren sich nicht gegenseitig.
_WORKER_LEASE_NAME = {"lease": "/ares-worker"}
_WORKER_LEASE_SQL = text("SELECT pg_try_advisory_lock(hashtext(current_schema() || :lease))")
_WORKER_UNLOCK_SQL = text("SELECT pg_advisory_unlock(hashtext(current_schema() || :lease))")


class ServerProfileError(RuntimeError):
    """Typisierter Startabbruch im Serverprofil."""

    def __init__(self, reason_code: str, detail: str) -> None:
        super().__init__(f"{reason_code}: {detail}")
        self.reason_code = reason_code


@dataclass(frozen=True)
class StartupPlan:
    migrate_schema: bool
    seed_reference_data: bool
    start_schedulers: bool


DESKTOP_PLAN = StartupPlan(migrate_schema=True, seed_reference_data=True, start_schedulers=True)
WEB_PLAN = StartupPlan(migrate_schema=False, seed_reference_data=False, start_schedulers=False)


def http_startup_plan(cfg) -> StartupPlan:
    """Was der HTTP-Prozess beim Start tun darf."""
    if not cfg.server_profile:
        return DESKTOP_PLAN
    if cfg.process_role != "web":
        raise ServerProfileError(
            SERVER_PROCESS_ROLE_NOT_HTTP,
            f"process_role={cfg.process_role} bedient kein HTTP; dafuer process_role=web starten.",
        )
    return WEB_PLAN


def start_background_jobs(plan: StartupPlan, *, snapshot_anchor) -> None:
    """Scheduler des HTTP-Prozesses: im Desktopbetrieb wie bisher, im
    Serverprofil nie (Jobs laufen dort ausschliesslich im Worker)."""
    if not plan.start_schedulers:
        return
    start_price_scheduler()
    # F4: jedes geplante Backup-Manifest traegt Kettenkopf + Bestandssiegel.
    start_backup_scheduler(snapshot_anchor=snapshot_anchor)


def stop_background_jobs() -> None:
    stop_backup_scheduler()
    stop_price_scheduler()


def require_process_role(cfg, role: str) -> None:
    """Worker- und Migrator-Einstieg laufen nur im passenden Serverprofil."""
    if not cfg.server_profile or cfg.process_role != role:
        raise ServerProfileError(
            SERVER_PROCESS_ROLE_MISMATCH,
            f"Dieser Einstieg verlangt server_profile=true und process_role={role}.",
        )


def verify_server_schema(target_engine: Engine | None = None) -> list[str]:
    """Web/Worker: Schema-Revision freigegeben und RLS eingerichtet -- ohne DDL.
    Ohne Argument gilt die aktive App-Engine zur Aufrufzeit."""
    target_engine = target_engine if target_engine is not None else database.engine
    try:
        with Session(bind=target_engine) as db:
            database_healthcheck(db)
    except SchemaNotReadyError as exc:
        raise ServerProfileError(SERVER_SCHEMA_NOT_READY, str(exc)) from exc
    try:
        checked = verify_postgres_rls_without_ddl(target_engine)
    except PostgresRlsTrustError as exc:  # H-226 B5d: typisiert statt Traceback
        raise ServerProfileError(exc.reason_code, str(exc)) from exc
    probe_kek_provider()
    return checked


def probe_kek_provider() -> None:
    """H-226 B2 (E13): Verpack-/Entpackprobe mit Zufallsdaten beim Start von Web
    und Worker. Ein nicht erreichbarer oder falsch konfigurierter Provider sperrt
    den Start typisiert (KekProviderError), statt erst beim ersten Kundenzugriff."""
    provider = require_current_provider()
    sample = os.urandom(32)
    ctx = KeyContext("startup_probe", "server")
    if unwrap_key(provider, wrap_key(provider, sample, ctx), ctx) != sample:
        raise ServerProfileError(SERVER_KEK_PROBE_FAILED, "Schluesselprovider liefert falsche Daten zurueck.")


def check_migrator_identity(target_engine: Engine, *, hardened: bool) -> None:
    """B1b: Der Migrator arbeitet als Schema-Owner (ueber ``-c role=<owner>``),
    meldet sich aber nie als Owner an. In staging/production ist auch eine
    Superuser-Anmeldung verboten (H-226 §7.4)."""
    if target_engine.dialect.name != "postgresql":
        return
    with target_engine.connect() as conn:
        session_super, owns_schema = conn.execute(_MIGRATOR_IDENTITY_SQL).one()
    if hardened and session_super:
        raise ServerProfileError(
            SERVER_MIGRATOR_SUPERUSER_LOGIN,
            "Der Migrator meldet sich mit einer Superuser-Rolle an; eigene Migrator-Rolle verwenden.",
        )
    if not owns_schema:
        raise ServerProfileError(
            SERVER_MIGRATOR_NOT_SCHEMA_OWNER,
            "Die wirksame Rolle besitzt das Schema nicht; Verbindung mit options=-c role=<owner>.",
        )


def run_migrator(target_engine: Engine) -> dict[str, str]:
    """Einziger DDL-Pfad im Serverprofil: Alembic, Backfills, RLS. Referenzdaten
    und Kundenschluessel behandelt der Migrator-Einstieg (scripts/server_migrate.py)."""
    check_migrator_identity(
        target_engine, hardened=database.settings.app_env in {"staging", "production"}
    )
    try:
        preflight_configured_trust_role(target_engine)  # H-226 B5d: vor Alembic, vor jeder Aenderung
        init_db(target_engine)
    except PostgresRlsTrustError as exc:  # H-226 B5d: Vertrauensrolle fehlt/nicht gewaehrt
        raise ServerProfileError(exc.reason_code, str(exc)) from exc
    with Session(bind=target_engine) as db:
        database_healthcheck(db)
        revision = db.execute(text("SELECT version_num FROM alembic_version")).scalar()
    return {"status": "migrated", "revision": str(revision)}


def acquire_worker_lease(target_engine: Engine) -> Connection:
    """Hoechstens ein aktiver Worker je Schema. Die Sperre haengt an der
    zurueckgegebenen Verbindung und faellt bei deren Ende (auch Absturz) weg."""
    conn = target_engine.connect()
    try:
        acquired = bool(conn.execute(_WORKER_LEASE_SQL, _WORKER_LEASE_NAME).scalar())
        conn.commit()
    except Exception:
        conn.close()
        raise
    if not acquired:
        conn.close()
        raise ServerProfileError(WORKER_LEASE_HELD, "Ein anderer Worker ist fuer dieses Schema aktiv.")
    return conn


def release_worker_lease(conn: Connection) -> None:
    try:
        conn.execute(_WORKER_UNLOCK_SQL, _WORKER_LEASE_NAME)
        conn.commit()
    finally:
        conn.close()
