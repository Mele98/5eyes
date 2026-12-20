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
import time
import uuid
import logging
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import IntegrityError

from core.db_integrity import raise_if_check_violation
from sqlalchemy.orm import Session

from backup_scheduler import (
    mark_schema_migrated,  # noqa: F401 -- Re-Export fuer main.lifespan
    run_pre_migration_backup,
    start_backup_scheduler,
    stop_backup_scheduler,
)
import database
from database import SchemaNotReadyError, database_healthcheck, init_db
from price_updater import start_price_scheduler, stop_price_scheduler
from core.kek_provider import (
    KekProviderError,
    KeyContext,
    require_current_provider,
    unwrap_key,
    verify_check_envelope,
    wrap_key,
)
from core.reason_codes import ReasonCode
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


logger = logging.getLogger(__name__)

PRE_MIGRATION_BACKUP_FAILED = "PRE_MIGRATION_BACKUP_FAILED"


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


def backup_before_schema_migration(target_engine=None):
    """K-11 (Kaeuferpruefung H-282): die eine Vorbedingung JEDER
    Schema-Migration -- App-Start, ``setup.py``, Server-Migrator, Demo-Seed.
    SQLite-Datei: gepruefte Sicherung; PostgreSQL: typisierter externer
    Sicherungsnachweis. Schlaegt sie fehl, wirft der Aufruf
    (``PRE_MIGRATION_BACKUP_FAILED``) und der Aufrufer bricht ab, bevor
    ``init_db`` laeuft. Nach erfolgreicher Migration haelt
    ``mark_schema_migrated`` den Schema-Stand fest, damit der naechste Start
    ohne offene Migration nicht erneut sichert."""
    try:
        return run_pre_migration_backup(target_engine)
    except Exception as exc:
        logger.critical('Start abgebrochen: Sicherung vor der Migration nicht belegt (%s)', exc)
        raise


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
    with Session(bind=target_engine) as db:
        verify_kek_versions(db)
    probe_kek_provider()
    return checked


def verify_kek_versions(db: Session) -> list[str]:
    """H-226 B2c (AC-50): Vor der ersten Verwendung oeffnet der Provider den
    Pruefumschlag jeder registrierten Version seiner Identitaet; die aktuelle
    Version muss registriert sein. Fuer Provider ohne Registrierungspflicht
    (Software-Schluesselbund, in Produktion verweigert) ohne Wirkung."""
    provider = require_current_provider()
    if not getattr(provider, "requires_registration", False):
        return []
    rows = db.execute(text("SELECT version, check_envelope, check_digest FROM kek_key_versions "
                           "WHERE provider_identity = :identity"), {"identity": provider.identity}).all()
    if provider.current_version() not in {row[0] for row in rows}:
        raise KekProviderError(ReasonCode.KEK_VERSION_UNREGISTERED,
                               "Die aktuelle Schluesselversion ist nicht registriert "
                               "(Vier-Augen-Entscheid kek_version_register, dann scripts/kek_versions.py; "
                               "Erstinstallation: bootstrap-request und bootstrap-approve derselben CLI).")
    for version, envelope, digest in rows:
        verify_check_envelope(provider, version, envelope, digest)
    return sorted(row[0] for row in rows)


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
        # K-11: ohne belegte Sicherung keine Migration (typisierter Abbruch).
        evidence = backup_before_schema_migration(target_engine)
        init_db(target_engine)
        mark_schema_migrated(target_engine)
    except PostgresRlsTrustError as exc:  # H-226 B5d: Vertrauensrolle fehlt/nicht gewaehrt
        raise ServerProfileError(exc.reason_code, str(exc)) from exc
    except Exception as exc:
        if getattr(exc, "reason_code", None) != PRE_MIGRATION_BACKUP_FAILED:
            raise
        raise ServerProfileError(PRE_MIGRATION_BACKUP_FAILED, str(exc)) from exc
    with Session(bind=target_engine) as db:
        database_healthcheck(db)
        revision = db.execute(text("SELECT version_num FROM alembic_version")).scalar()
    result = {"status": "migrated", "revision": str(revision)}
    if isinstance(evidence, dict):
        result["pre_migration_backup"] = evidence["backup_reference"]
    return result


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


WORKER_LEASE_POLICY_MISSING = "WORKER_LEASE_POLICY_MISSING"


def worker_lease_policy(cfg) -> tuple[int, int]:
    """(lease_seconds, heartbeat_seconds) aus worker.lease_policy; der Heartbeat
    muss mindestens zweimal je Lease-Dauer laufen, sonst Startabbruch."""
    lease, heartbeat = cfg.worker_lease_seconds, cfg.worker_heartbeat_seconds
    if not lease or not heartbeat or heartbeat < 1 or heartbeat * 2 > lease:
        raise ServerProfileError(WORKER_LEASE_POLICY_MISSING,
                                 "worker_lease_seconds und worker_heartbeat_seconds (Heartbeat <= Lease/2) sind "
                                 "Institutswerte (worker.lease_policy).")
    return int(lease), int(heartbeat)


def acquire_worker_fence(target_engine: Engine, holder: str, lease_seconds: int, *, now: int | None = None) -> int:
    """H-226 B8 (AC-30): Lease mit Ablauf uebernehmen und das Fencing-Token
    erhoehen. Eine noch gueltige Lease eines anderen Halters sperrt."""
    current = int(time.time()) if now is None else now
    try:
        with target_engine.begin() as conn:
            query = "SELECT fencing_token, holder, expires_at FROM worker_leases WHERE name = :n"
            if target_engine.dialect.name == "postgresql":
                query += " FOR UPDATE"
            row = conn.execute(text(query), {"n": database.WORKER_LEASE_NAME}).first()
            if row is None:
                token = 1
                conn.execute(text("INSERT INTO worker_leases (name, holder, fencing_token, acquired_at, heartbeat_at, "
                                  "expires_at) VALUES (:n, :h, 1, :now, :now, :exp)"),
                             {"n": database.WORKER_LEASE_NAME, "h": holder, "now": current,
                              "exp": current + lease_seconds})
            elif int(row[2]) > current and row[1] != holder:
                raise ServerProfileError(WORKER_LEASE_HELD, "Ein anderer Worker haelt die Lease noch.")
            else:
                token = int(row[0]) + 1
                conn.execute(text("UPDATE worker_leases SET holder = :h, fencing_token = :t, acquired_at = :now, "
                                  "heartbeat_at = :now, expires_at = :exp WHERE name = :n"),
                             {"n": database.WORKER_LEASE_NAME, "h": holder, "t": token, "now": current,
                              "exp": current + lease_seconds})
    except IntegrityError as exc:  # gleichzeitige Erstanlage: der andere war schneller
        raise_if_check_violation(exc)
        raise ServerProfileError(WORKER_LEASE_HELD, "Ein anderer Worker hat die Lease soeben uebernommen.") from exc
    return token


def renew_worker_fence(target_engine: Engine, holder: str, token: int, lease_seconds: int, *,
                       now: int | None = None) -> bool:
    """Heartbeat: verlaengert nur die eigene, noch gueltige Lease."""
    current = int(time.time()) if now is None else now
    with target_engine.begin() as conn:
        result = conn.execute(text(
            "UPDATE worker_leases SET heartbeat_at = :now, expires_at = :exp WHERE name = :n AND holder = :h "
            "AND fencing_token = :t AND expires_at > :now"),
            {"n": database.WORKER_LEASE_NAME, "h": holder, "t": token, "now": current,
             "exp": current + lease_seconds})
    return int(result.rowcount or 0) == 1


def run_fenced_job(target_engine: Engine, job_name: str, func) -> str:
    """Eine Ausfuehrung mit eindeutiger ID und dem aktuellen Fencing-Token
    protokollieren (``job_executions``). Ergebnis: ok, failed oder fenced."""
    token, holder = database.current_worker_fence()
    execution_id = str(uuid.uuid4())
    started = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    with target_engine.begin() as conn:
        conn.execute(text("INSERT INTO job_executions (id, job_name, holder, fencing_token, started_at) "
                          "VALUES (:id, :job, :h, :t, :s)"),
                     {"id": execution_id, "job": job_name, "h": holder or "-", "t": token or 0, "s": started})
    outcome = "ok"
    try:
        if token is None or database.worker_fence_revoked(token, holder):
            # C-H276-01: ohne gueltige Lease (verloren/geschlossen) startet kein Job.
            raise database.FencingLost("WORKER_FENCED: keine gueltige Worker-Lease.")
        func()
    except database.FencingLost:
        outcome = "fenced"
    except Exception:  # noqa: BLE001 -- der Aufrufer protokolliert; der Takt laeuft weiter
        outcome = "failed"
    finished = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    with target_engine.begin() as conn:
        conn.execute(text("UPDATE job_executions SET finished_at = :f, outcome = :o WHERE id = :id"),
                     {"f": finished, "o": outcome, "id": execution_id})
    return outcome


def release_worker_lease(conn: Connection) -> None:
    try:
        conn.execute(_WORKER_UNLOCK_SQL, _WORKER_LEASE_NAME)
        conn.commit()
    finally:
        conn.close()
