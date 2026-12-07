"""H-226 B4a: Betreiber-CLI fuer die Registrierung der Integrationsclients.

Laeuft mit der Datenbankverbindung des Migrators (Serverprofil) bzw. der
lokalen Datenbank (Test). Ausgegeben werden nur IDs, Mandant, Scopes und
Status, nie Token- oder Schluesselmaterial.

    python scripts/machine_clients.py register --tenant t-1 --client-id crm-prod \
        --name "CRM" --scope clients:read --scope holdings:import \
        --requested-by <person-a> --approved-by <person-b> [--dpop-jkt <fingerabdruck>]
    python scripts/machine_clients.py status --client-id crm-prod --set suspended|active|revoked
    python scripts/machine_clients.py list

Antrag und Freigabe muessen zwei verschiedene Personen sein (Datenbank-CHECK).
Jeder Statuswechsel macht alle bisher ausgestellten Tokens ungueltig;
``revoked`` ist endgueltig.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))


def _session():
    from services.postgres_rls import import_tenant_models

    import_tenant_models()
    from database import SessionLocal
    from services.tenant_context import set_operator_bypass

    db = SessionLocal()
    set_operator_bypass(db, True)
    return db


def _row(client) -> dict:
    return {"client_id": client.client_id, "tenant_id": client.tenant_id, "scopes": json.loads(client.scopes),
            "status": client.status, "tokens_valid_after": client.tokens_valid_after,
            "dpop_jkt_pins": json.loads(client.dpop_jkt_pins) if client.dpop_jkt_pins else None}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    reg = sub.add_parser("register")
    reg.add_argument("--tenant", required=True)
    reg.add_argument("--client-id", required=True)
    reg.add_argument("--name", required=True)
    reg.add_argument("--scope", action="append", required=True)
    reg.add_argument("--requested-by", required=True)
    reg.add_argument("--approved-by", required=True)
    reg.add_argument("--dpop-jkt", action="append")
    status = sub.add_parser("status")
    status.add_argument("--client-id", required=True)
    status.add_argument("--set", required=True, choices=("active", "suspended", "revoked"))
    sub.add_parser("list")
    args = parser.parse_args(argv)

    from models.machine_auth import MachineClient
    from services import machine_auth

    db = _session()
    try:
        if args.command == "register":
            client = machine_auth.register_machine_client(
                db, tenant_id=args.tenant, client_id=args.client_id, display_name=args.name, scopes=args.scope,
                requested_by=args.requested_by, approved_by=args.approved_by, dpop_jkt_pins=args.dpop_jkt)
            out = _row(client)
        elif args.command == "status":
            client = db.query(MachineClient).filter(MachineClient.client_id == args.client_id).one_or_none()
            if client is None:
                print(json.dumps({"error": "MACHINE_CLIENT_UNKNOWN"}))
                return 2
            machine_auth.set_machine_client_status(db, client, args.set)
            out = _row(client)
        else:
            out = [_row(c) for c in db.query(MachineClient).order_by(MachineClient.client_id)]
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
    print(json.dumps(out, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
