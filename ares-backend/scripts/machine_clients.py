"""H-226 B4a: Betreiber-CLI fuer die Integrationsclients.

Laeuft mit der Datenbankverbindung des Migrators (Serverprofil) bzw. der
lokalen Datenbank (Test). Ausgegeben werden nur IDs, Mandant, Scopes und
Status, nie Token- oder Schluesselmaterial.

    python scripts/machine_clients.py status --client-id crm-prod --set suspended|revoked
    python scripts/machine_clients.py list
    python scripts/machine_clients.py authority-list --tenant t-1 --client-id crm-prod

Registrieren, Wieder-Freigeben eines gesperrten Clients und Feldhoheit sind
Vier-Augen-Entscheide (C-H260-01): Antrag und Freigabe stellen zwei
verschiedene, angemeldete Personen ueber ``/admin/dual-control/requests``
(Aktionen ``machine_client_register``, ``machine_client_reactivate``,
``field_authority``). Diese CLI nimmt keine Personenangaben entgegen.

Sperren (``suspended``) und Widerrufen (``revoked``, endgueltig) bleiben
sofort moeglich; jeder Statuswechsel macht alle bisher ausgestellten Tokens
ungueltig.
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
    status = sub.add_parser("status")
    status.add_argument("--client-id", required=True)
    status.add_argument("--set", required=True, choices=("suspended", "revoked"))
    sub.add_parser("list")
    authority_list = sub.add_parser("authority-list")
    authority_list.add_argument("--tenant", required=True)
    authority_list.add_argument("--client-id", required=True)
    authority_list.add_argument("--object-type", default="client")
    args = parser.parse_args(argv)

    from core.reason_codes import DomainError
    from models.machine_auth import MachineClient
    from services import integration_kernel, machine_auth

    db = _session()
    try:
        if args.command == "status":
            client = db.query(MachineClient).filter(MachineClient.client_id == args.client_id).one_or_none()
            if client is None:
                print(json.dumps({"error": "MACHINE_CLIENT_UNKNOWN"}))
                return 2
            machine_auth.set_machine_client_status(db, client, args.set)
            out = _row(client)
        elif args.command == "authority-list":
            out = {"client_id": args.client_id, "tenant_id": args.tenant, "object_type": args.object_type,
                   "granted_fields": sorted(integration_kernel.granted_fields(
                       db, args.tenant, args.client_id, args.object_type))}
        else:
            out = [_row(c) for c in db.query(MachineClient).order_by(MachineClient.client_id)]
        db.commit()
    except DomainError as exc:
        db.rollback()
        print(json.dumps({"error": str(exc.reason_code)}))
        return 2
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
    print(json.dumps(out, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
