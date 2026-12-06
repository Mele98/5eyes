"""Serverprofil: einmaliger Migrator-Job (H-226 B1, ADR-016 E2).

Einziger Prozess, der im Serverprofil DDL ausfuehrt: Alembic bis zum Kopf,
Backfills, Row-Level-Security und Referenzdaten. Laeuft als eigener
Deployment-Job mit der Owner-/Migrator-Verbindung und beendet sich danach.
Web und Worker verbinden sich mit Rollen ohne Ownership und pruefen nur.

Aufruf (Konfiguration ausschliesslich ueber Umgebung/Secret-Mount)::

    SERVER_PROFILE=true PROCESS_ROLE=migrator python scripts/server_migrate.py

Exit 0 = migriert (eine JSON-Zeile mit Revision), 2 = typisierter Abbruch.
Ausgaben enthalten nie die Datenbank-URL.
"""
from __future__ import annotations

import json
import sys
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
from database import engine  # noqa: E402
from services.server_profile import ServerProfileError, require_process_role, run_migrator  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    _ = argv
    try:
        require_process_role(settings, "migrator")
        refuse_owner_db_settings(settings, context="Migrator")
        ensure_tenant_master_kek(settings)
        require_tenant_master_kek(settings)
        result = run_migrator(engine)
    except ServerProfileError as exc:
        print(json.dumps({"status": "refused", "reason_code": exc.reason_code}), file=sys.stderr)
        return 2
    except KekStoreError as exc:
        print(json.dumps({"status": "refused", "reason_code": "KEK_REQUIRED", "detail": str(exc)}),
              file=sys.stderr)
        return 2
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
