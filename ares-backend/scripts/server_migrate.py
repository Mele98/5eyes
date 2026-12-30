"""Serverprofil: einmaliger Migrator-Job (H-226 B1, ADR-016 E2).

Einziger Prozess, der im Serverprofil DDL ausfuehrt: Alembic bis zum Kopf,
Backfills, Row-Level-Security und Referenzdaten; danach verpackt bzw.
umverpackt er die Kundenschluessel ueber den Schluesselprovider (H-226 B2). Laeuft als eigener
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
from sqlalchemy.orm import Session  # noqa: E402

from core.kek_provider import KekProviderError  # noqa: E402
from database import engine  # noqa: E402
from services.client_erasure import (  # noqa: E402
    ERASURE_LEDGER_FILENAME,
    ErasureJournalError,
    initialize_erasure_journal,
    reconcile_erasure_journal,
)
from services.pii_vault import rewrap_client_pii_keys  # noqa: E402
from services.server_profile import (  # noqa: E402
    ServerProfileError,
    require_process_role,
    run_migrator,
    verify_kek_versions,
)
from services.reference_data_seed import seed_reference_data  # noqa: E402
from services.tenant_context import operator_bypass  # noqa: E402
from services.tenant_crypto import TenantCryptoError, rewrap_tenant_deks_to_provider  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    _ = argv
    try:
        require_process_role(settings, "migrator")
        refuse_owner_db_settings(settings, context="Migrator")
        ensure_tenant_master_kek(settings)
        require_tenant_master_kek(settings)
        result = run_migrator(engine)
        with Session(bind=engine) as db:
            # d1chf2 (H-354 P2-C): Steuerparameter und Referenz-Jahresrenditen.
            result["reference_data"] = seed_reference_data(db)
            db.commit()
        # H-226 B2: Kundenschluessel verpacken (Altbestand) bzw. auf die aktuelle
        # Schluesselversion umverpacken; Ergebnis ohne Schluesselmaterial.
        with Session(bind=engine) as db:
            # H-226 B2c: erst die Identitaet des Providers pruefen (Pruefumschlaege
            # der registrierten Versionen), dann Schluessel anvertrauen.
            verify_kek_versions(db)
            # H-226 B5f: client_pii_keys steht unter RLS -- der Migrator liest
            # alle Mandanten ausdruecklich im Operator-Bypass (wie die DEKs).
            with operator_bypass(db):
                result["client_pii_keys"] = rewrap_client_pii_keys(db)
            # H-226 B2b: Mandanten-DEKs (Master-KEK -> Provider, Rotation).
            result["tenant_deks"] = rewrap_tenant_deks_to_provider(db, read_scope=operator_bypass)
            db.commit()
        # C-H272-02: signiertes Loeschjournal samt Kopf bei der Erstinstallation
        # anlegen (nur wenn beide fehlen); danach verlangen Loeschung und
        # Restore-Probe beide.
        journal = Path(str(settings.erasure_journal_dir)).expanduser() / ERASURE_LEDGER_FILENAME
        result["erasure_journal"] = "initialized" if initialize_erasure_journal(journal) else "present"
        # C-H276-03: ungeklaerte Loeschabsichten gegen diese Datenbank entscheiden.
        with Session(bind=engine) as db:
            reconciled = reconcile_erasure_journal(db)
            db.commit()
        result["erasure_journal_reconciled"] = {phase: len(ops) for phase, ops in reconciled.items()}
    except ErasureJournalError as exc:
        print(json.dumps({"status": "refused", "reason_code": exc.reason_code}), file=sys.stderr)
        return 2
    except KekProviderError as exc:
        print(json.dumps({"status": "refused", "reason_code": str(exc.reason_code)}), file=sys.stderr)
        return 2
    except ServerProfileError as exc:
        print(json.dumps({"status": "refused", "reason_code": exc.reason_code}), file=sys.stderr)
        return 2
    except TenantCryptoError:
        # C-H242-01: jeder weitere Fehler des Mandanten-Rewraps endet typisiert
        # (Exit 2, ohne Schluesselmaterial), nie als Traceback.
        print(json.dumps({"status": "refused", "reason_code": "TENANT_DEK_REWRAP_FAILED"}), file=sys.stderr)
        return 2
    except KekStoreError as exc:
        print(json.dumps({"status": "refused", "reason_code": "KEK_REQUIRED", "detail": str(exc)}),
              file=sys.stderr)
        return 2
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
