"""H-226 B2c: Register der Schluesselversionen (AC-50/AC-51) -- Vollzug durch den Migrator.

Eine neue Schluesselversion ist ein Vier-Augen-Entscheid zweier angemeldeter
Personen (``/admin/dual-control/requests``, Aktion ``kek_version_register`` mit
``{"version": "<v>"}``; Rollen: ``governance.dual_control_policy`` bzw.
``kms.dual_control``). Diese CLI nimmt keine Personenangaben entgegen: sie
vollzieht einen freigegebenen Antrag genau einmal und nur bis zu seinem Ablauf.

Laeuft mit der Datenbankverbindung des Migrators (Schema-Owner; unter
PostgreSQL darf nur er registrieren) und der Provider-Konfiguration des
Serverprofils. Der konfigurierte Provider verpackt einen Zufallswert unter der
Version; gespeichert werden nur Umschlag und Hash. Web, Worker und Migrator
verwenden im Serverprofil nur registrierte Versionen, deren Pruefumschlag der
Provider wieder oeffnet.

    python scripts/kek_versions.py register --request-id <antrag>
    python scripts/kek_versions.py list

Ausgegeben werden nie Schluesselmaterial, Umschlag oder PIN.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))


def _row(row) -> dict:
    return {"provider_identity": row.provider_identity, "version": row.version, "request_id": row.request_id,
            "requested_by": row.requested_by, "approved_by": row.approved_by, "created_at": row.created_at}


def register_kek_version(db, request_id: str):
    """Vollzieht den freigegebenen Antrag ``request_id`` (Aktion
    ``kek_version_register``). Committet nicht."""
    from sqlalchemy.exc import IntegrityError

    from core.db_integrity import raise_if_check_violation
    from core.kek_provider import KekProviderError, make_check_envelope, require_current_provider, \
        verify_check_envelope
    from core.reason_codes import DomainError, ReasonCode
    from models.integration import KekKeyVersion
    from services import dual_control

    request = dual_control.approved_request(db, request_id, "kek_version_register")
    if request.expires_at < int(time.time()):
        raise DomainError(ReasonCode.DUAL_CONTROL_EXPIRED, "Der Antrag ist abgelaufen.", http_status=409)
    if db.query(KekKeyVersion).filter(KekKeyVersion.request_id == request.id).first() is not None:
        raise DomainError(ReasonCode.DUAL_CONTROL_NOT_PENDING, "Der Antrag wurde bereits vollzogen.",
                          http_status=409)
    version = json.loads(request.payload)["version"]
    provider = require_current_provider()
    envelope, digest = make_check_envelope(provider, version)
    verify_check_envelope(provider, version, envelope, digest)
    if db.query(KekKeyVersion).filter(KekKeyVersion.provider_identity == provider.identity,
                                      KekKeyVersion.version == version).first() is not None:
        raise KekProviderError(ReasonCode.KEK_VERSION_ALREADY_REGISTERED,
                               f"Schluesselversion {version!r} ist bereits registriert.", http_status=409)
    row = KekKeyVersion(id=str(uuid.uuid4()), provider_identity=provider.identity, version=version,
                        check_envelope=envelope, check_digest=digest, request_id=request.id,
                        requested_by=request.requested_by_user_id, approved_by=request.decided_by_user_id,
                        created_at=datetime.now(timezone.utc).isoformat())
    db.add(row)
    try:
        db.flush()
    except IntegrityError as exc:
        raise_if_check_violation(exc)
        raise
    return row


def _session():
    from services.postgres_rls import import_tenant_models

    import_tenant_models()
    from database import SessionLocal
    from services.tenant_context import set_operator_bypass

    db = SessionLocal()
    set_operator_bypass(db, True)  # Antraege stehen unter RLS; der Migrator liest sie ausdruecklich
    return db


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    reg = sub.add_parser("register")
    reg.add_argument("--request-id", required=True)
    sub.add_parser("list")
    args = parser.parse_args(argv)

    from sqlalchemy.exc import IntegrityError

    from core.reason_codes import DomainError
    from models.integration import KekKeyVersion

    db = _session()
    try:
        if args.command == "register":
            out = _row(register_kek_version(db, args.request_id))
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
