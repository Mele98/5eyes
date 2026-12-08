"""H-226 B2c: Betreiber-CLI fuer das Register der Schluesselversionen (AC-50/AC-51).

Laeuft mit der Datenbankverbindung des Migrators und der Provider-Konfiguration
des Serverprofils. Der konfigurierte Provider verpackt einen Zufallswert unter
der genannten Version; gespeichert werden nur Umschlag und Hash. Web, Worker
und Migrator verwenden im Serverprofil nur registrierte Versionen, deren
Pruefumschlag der Provider wieder oeffnet.

    python scripts/kek_versions.py register --version v2 \
        --requested-by <person-a> --approved-by <person-b>
    python scripts/kek_versions.py list

Antrag und Freigabe muessen zwei verschiedene Personen sein (Datenbank-CHECK);
Zeilen sind unveraenderlich. Ausgegeben werden nie Schluesselmaterial,
Umschlag oder PIN.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))


def _row(row) -> dict:
    return {"provider_identity": row.provider_identity, "version": row.version,
            "requested_by": row.requested_by, "approved_by": row.approved_by, "created_at": row.created_at}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    reg = sub.add_parser("register")
    reg.add_argument("--version", required=True)
    reg.add_argument("--requested-by", required=True)
    reg.add_argument("--approved-by", required=True)
    sub.add_parser("list")
    args = parser.parse_args(argv)

    from sqlalchemy.exc import IntegrityError

    from core.reason_codes import DomainError
    from database import SessionLocal
    from models.integration import KekKeyVersion
    from services.server_profile import register_kek_version

    db = SessionLocal()
    try:
        if args.command == "register":
            out = _row(register_kek_version(db, version=args.version, requested_by=args.requested_by,
                                            approved_by=args.approved_by))
        else:
            out = [_row(r) for r in db.query(KekKeyVersion).order_by(KekKeyVersion.provider_identity,
                                                                     KekKeyVersion.created_at)]
        db.commit()
    except DomainError as exc:
        db.rollback()
        print(json.dumps({"error": str(exc.reason_code)}))
        return 2
    except IntegrityError:
        db.rollback()
        print(json.dumps({"error": "DB_CHECK_CONSTRAINT_VIOLATION"}))
        return 2
    finally:
        db.close()
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
