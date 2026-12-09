"""Serverprofil: Worker-Prozess (H-226 B1, ADR-016 E2).

Kein HTTP, kein DDL. Prueft beim Start Schema und Row-Level-Security wie der
Web-Prozess, sichert sich die Worker-Sperre des Schemas (hoechstens ein
aktiver Worker; Fencing und Execution-IDs folgen in B8) und betreibt die
Scheduler bis SIGTERM/SIGINT. Dateibasierte Backups laufen im Serverprofil
nicht: Sicherung und PITR sind Aufgabe der Datenbankplattform (H-226 §7.4).

Aufruf::

    SERVER_PROFILE=true PROCESS_ROLE=worker python scripts/server_worker.py

Exit 0 = sauber beendet, 2 = typisierter Abbruch (z. B. WORKER_LEASE_HELD).
"""
from __future__ import annotations

import json
import logging
import signal
import sys
import threading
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
from database import engine  # noqa: E402
from price_updater import start_price_scheduler, stop_price_scheduler  # noqa: E402
from routers.privacy import install_egress_guard, uninstall_egress_guard  # noqa: E402
from services.server_profile import (  # noqa: E402
    ServerProfileError,
    acquire_worker_lease,
    release_worker_lease,
    require_process_role,
    verify_server_schema,
)

logger = logging.getLogger("ares.worker")


EVENT_DISPATCH_INTERVAL_SECONDS = 15


def _event_dispatcher(stop: threading.Event) -> None:
    """H-226 B7: Ereigniszustellung im Worker (Planung + faellige Zustellungen).
    Ein Fehler eines Durchlaufs beendet den Worker nicht; er wird protokolliert
    (ohne Inhalte) und im naechsten Takt erneut versucht."""
    from services.event_delivery import run_cycle

    while not stop.wait(EVENT_DISPATCH_INTERVAL_SECONDS):
        try:
            counts = run_cycle()
            if any(counts.values()):
                logger.info("Ereigniszustellung: %s", counts)
        except Exception:  # noqa: BLE001
            logger.exception("Ereigniszustellung: Durchlauf fehlgeschlagen")


IMPORT_PURGE_INTERVAL_SECONDS = 3600


def _import_staging_purge(stop: threading.Event) -> None:
    """H-226 B6: gestagte Importinhalte nach der Aufbewahrungsfrist leeren
    (stuendlich, alle Mandanten, Systemsitzung)."""
    from database import system_session
    from services.import_jobs import purge_staging

    while not stop.wait(IMPORT_PURGE_INTERVAL_SECONDS):
        try:
            with system_session() as db:
                purged = purge_staging(db)
                db.commit()
            if purged:
                logger.info("Import-Staging bereinigt: %s Saetze", purged)
        except Exception:  # noqa: BLE001
            logger.exception("Import-Staging: Bereinigung fehlgeschlagen")


def run(stop: threading.Event) -> int:
    try:
        require_process_role(settings, "worker")
        refuse_owner_db_settings(settings, context="Worker")
        ensure_tenant_master_kek(settings)
        require_tenant_master_kek(settings)
        verify_server_schema(engine)
        lease = acquire_worker_lease(engine)
    except ServerProfileError as exc:
        print(json.dumps({"status": "refused", "reason_code": exc.reason_code}), file=sys.stderr)
        return 2
    except KekStoreError as exc:
        print(json.dumps({"status": "refused", "reason_code": "KEK_REQUIRED", "detail": str(exc)}),
              file=sys.stderr)
        return 2
    try:
        install_egress_guard()
        start_price_scheduler()
        threading.Thread(target=_import_staging_purge, args=(stop,), name="ares-import-purge", daemon=True).start()
        if settings.events_enabled:
            threading.Thread(target=_event_dispatcher, args=(stop,), name="ares-events", daemon=True).start()
        logger.info("Worker aktiv (Schema-Sperre gehalten)")
        print(json.dumps({"status": "running"}), flush=True)
        stop.wait()
    finally:
        stop_price_scheduler()
        uninstall_egress_guard()
        release_worker_lease(lease)
        logger.info("Worker beendet")
    return 0


def main(argv: list[str] | None = None) -> int:
    _ = argv
    configure_logging()
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    return run(stop)


if __name__ == "__main__":
    raise SystemExit(main())
