"""Serverprofil: Worker-Prozess (H-226 B1, ADR-016 E2).

Kein HTTP, kein DDL. Prueft beim Start Schema und Row-Level-Security wie der
Web-Prozess, sichert sich die Worker-Sperre des Schemas (hoechstens ein
aktiver Worker; Fencing und Execution-IDs folgen in B8) und betreibt die
Scheduler bis SIGTERM/SIGINT. Dateibasierte Backups laufen im Serverprofil
nicht: Sicherung und PITR sind Aufgabe der Datenbankplattform (H-226 §7.4).

Aufruf::

    SERVER_PROFILE=true PROCESS_ROLE=worker python scripts/server_worker.py

Exit 0 = sauber beendet, 2 = typisierter Abbruch (z. B. WORKER_LEASE_HELD),
3 = Stopp mit noch laufenden Jobs (WORKER_SHUTDOWN_TIMEOUT).
"""
from __future__ import annotations

import json
import logging
import os
import signal
import socket
import sys
import threading
import time
import uuid
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from config import (  # noqa: E402
    KekStoreError,
    ensure_tenant_master_kek,
    refuse_owner_db_settings,
    require_tenant_master_kek,
    settings,
)
from core.logging_setup import configure_logging  # noqa: E402
from database import close_worker_fence, engine, mark_worker_fence_lost, set_worker_fence  # noqa: E402
from price_updater import start_price_scheduler, stop_price_scheduler  # noqa: E402
from routers.privacy import install_egress_guard, uninstall_egress_guard  # noqa: E402
from services.server_profile import (  # noqa: E402
    ServerProfileError,
    acquire_worker_fence,
    acquire_worker_lease,
    release_worker_lease,
    renew_worker_fence,
    run_fenced_job,
    worker_lease_policy,
    require_process_role,
    verify_server_schema,
)

logger = logging.getLogger("ares.worker")


EVENT_DISPATCH_INTERVAL_SECONDS = 15
# C-H276-01: so lange wartet der Stopp hoechstens auf laufende Jobs; danach ist
# der Stopp ein harter Fehler (Exit 3, Lease wird nicht freigegeben).
SHUTDOWN_JOIN_SECONDS = 60


def _event_dispatcher(stop: threading.Event) -> None:
    """H-226 B7: Ereigniszustellung im Worker (Planung + faellige Zustellungen).
    Ein Fehler eines Durchlaufs beendet den Worker nicht; er wird protokolliert
    (ohne Inhalte) und im naechsten Takt erneut versucht."""
    from services.event_delivery import run_cycle

    def _cycle() -> None:
        counts = run_cycle()
        if any(counts.values()):
            logger.info("Ereigniszustellung: %s", counts)

    while not stop.wait(EVENT_DISPATCH_INTERVAL_SECONDS):
        outcome = run_fenced_job(engine, "event_delivery", _cycle)
        if outcome != "ok":
            logger.warning("Ereigniszustellung: Durchlauf %s", outcome)


SIEM_EXPORT_INTERVAL_SECONDS = 15


def _siem_exporter(stop: threading.Event) -> None:
    """H-226 B9 (AC-53/AC-54): Auditkette an das SIEM. Ein Ausfall des Ziels
    beendet den Worker nicht; die Position bleibt stehen und holt spaeter auf."""
    from services.siem_export import SiemDeliveryError, run_cycle

    def _cycle() -> None:
        try:
            run_cycle()
        except SiemDeliveryError as exc:
            logger.error("SIEM-Export nicht bestaetigt: %s", exc)
            raise

    while not stop.wait(SIEM_EXPORT_INTERVAL_SECONDS):
        run_fenced_job(engine, "siem_export", _cycle)


IMPORT_PURGE_INTERVAL_SECONDS = 3600


def _import_staging_purge(stop: threading.Event) -> None:
    """H-226 B6: gestagte Importinhalte nach der Aufbewahrungsfrist leeren
    (stuendlich, alle Mandanten, Systemsitzung)."""
    from database import system_session
    from services.import_jobs import purge_staging

    def _purge() -> None:
        with system_session() as db:
            purged = purge_staging(db)
            db.commit()
        if purged:
            logger.info("Import-Staging bereinigt: %s Saetze", purged)

    while not stop.wait(IMPORT_PURGE_INTERVAL_SECONDS):
        outcome = run_fenced_job(engine, "import_staging_purge", _purge)
        if outcome != "ok":
            logger.warning("Import-Staging: Bereinigung %s", outcome)


def _lease_heartbeat(stop: threading.Event, holder: str, token: int, lease: int, heartbeat: int) -> None:
    """H-226 B8 (AC-30): Lease verlaengern; geht sie verloren, beendet sich der
    Worker. C-H272-01: der Verlust wird markiert, die an laufende Sitzungen
    gebundene Lease bleibt -- deren Commit scheitert."""
    while not stop.wait(heartbeat):
        try:
            alive = renew_worker_fence(engine, holder, token, lease)
        except Exception:  # noqa: BLE001
            alive = False
        if not alive:
            logger.critical("Worker-Lease verloren (Token %s); Worker beendet sich.", token)
            mark_worker_fence_lost()
            stop.set()


def run(stop: threading.Event) -> int:
    try:
        require_process_role(settings, "worker")
        refuse_owner_db_settings(settings, context="Worker")
        ensure_tenant_master_kek(settings)
        require_tenant_master_kek(settings)
        verify_server_schema(engine)
        lease_seconds, heartbeat_seconds = worker_lease_policy(settings)
        lease = acquire_worker_lease(engine)
        holder = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
        try:
            token = acquire_worker_fence(engine, holder, lease_seconds)
        except ServerProfileError:
            release_worker_lease(lease)
            raise
        set_worker_fence(token, holder)
    except ServerProfileError as exc:
        print(json.dumps({"status": "refused", "reason_code": exc.reason_code}), file=sys.stderr)
        return 2
    except KekStoreError as exc:
        print(json.dumps({"status": "refused", "reason_code": "KEK_REQUIRED", "detail": str(exc)}),
              file=sys.stderr)
        return 2
    threads: list[threading.Thread] = []

    def _start(target, name: str, *args) -> None:
        thread = threading.Thread(target=target, args=args, name=name, daemon=True)
        threads.append(thread)
        thread.start()

    clean = False
    try:
        install_egress_guard()
        _start(_lease_heartbeat, "ares-lease", stop, holder, token, lease_seconds, heartbeat_seconds)
        start_price_scheduler()
        _start(_import_staging_purge, "ares-import-purge", stop)
        if settings.events_enabled:
            _start(_event_dispatcher, "ares-events", stop)
        if settings.siem_export_enabled:
            _start(_siem_exporter, "ares-siem", stop)
        logger.info("Worker aktiv (Schema-Sperre gehalten)")
        print(json.dumps({"status": "running"}), flush=True)
        stop.wait()
    finally:
        # C-H276-01: zuerst die Lease unwiderruflich sperren (laufende Jobs
        # schreiben ab jetzt nichts mehr fest), dann alle Jobs begrenzt beenden
        # und erst danach den Prozess-Fence loesen und die Lease freigeben.
        close_worker_fence()
        stop.set()
        _start(stop_price_scheduler, "ares-scheduler-stop", True)
        deadline = time.monotonic() + SHUTDOWN_JOIN_SECONDS
        for thread in threads:
            thread.join(max(0.0, deadline - time.monotonic()))
        running = [thread.name for thread in threads if thread.is_alive()]
        uninstall_egress_guard()
        if running:
            logger.critical("WORKER_SHUTDOWN_TIMEOUT: Jobs laufen noch (%s); Lease bleibt gesperrt.",
                            ", ".join(running))
            print(json.dumps({"status": "failed", "reason_code": "WORKER_SHUTDOWN_TIMEOUT",
                              "running": running}), file=sys.stderr)
        else:
            set_worker_fence(None, None)
            release_worker_lease(lease)
            clean = True
            logger.info("Worker beendet")
    return 0 if clean else 3


def main(argv: list[str] | None = None) -> int:
    _ = argv
    configure_logging()
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    return run(stop)


if __name__ == "__main__":
    raise SystemExit(main())
