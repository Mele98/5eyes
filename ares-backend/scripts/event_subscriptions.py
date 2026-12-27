"""H-226 B7: Betreiber-CLI fuer Ereignis-Abonnements (Webhook-Ziele).

Ein Abonnement verbindet einen registrierten Integrationsclient mit einer
Zieladresse und Ereignistypen. Anlegen und Wieder-Aktivieren sind Vier-Augen-
Entscheide zweier angemeldeter Personen (C-H270-01) ueber
``/admin/dual-control/requests`` (Aktionen ``webhook_subscribe`` mit
``source_client_id``, ``target_url``, ``event_types`` bzw.
``webhook_reactivate`` mit ``subscription_id``). Diese CLI nimmt keine
Personenangaben entgegen: sie schaltet ab und listet auf. Ausgegeben werden nie
Schluessel oder Inhalte.

    python scripts/event_subscriptions.py status --id <abo-id> --set disabled
    python scripts/event_subscriptions.py list [--tenant t-1]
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


def _row(sub) -> dict:
    return {"id": sub.id, "tenant_id": sub.tenant_id, "client_id": sub.source_client_id,
            "target_url": sub.target_url, "event_types": json.loads(sub.event_types), "status": sub.status,
            "consecutive_failures": sub.consecutive_failures, "disabled_reason": sub.disabled_reason}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    status = sub.add_parser("status")
    status.add_argument("--id", required=True)
    status.add_argument("--set", required=True, choices=("disabled",))
    listing = sub.add_parser("list")
    listing.add_argument("--tenant")
    args = parser.parse_args(argv)

    from core.reason_codes import DomainError
    from models.integration import EventSubscription
    from services import event_delivery

    db = _session()
    try:
        if args.command == "status":
            row = db.get(EventSubscription, args.id)
            if row is None:
                print(json.dumps({"error": "SUBSCRIPTION_UNKNOWN"}))
                return 2
            event_delivery.set_subscription_status(db, row, "disabled", "operator")
            out = _row(row)
        else:
            query = db.query(EventSubscription)
            if args.tenant:
                query = query.filter(EventSubscription.tenant_id == args.tenant)
            out = [_row(r) for r in query.order_by(EventSubscription.created_at)]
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
