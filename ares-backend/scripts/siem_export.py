"""H-226 B9 (AC-54): Betreiber-CLI fuer den SIEM-Export.

    python scripts/siem_export.py status
    python scripts/siem_export.py reconcile --file empfangen.jsonl
    python scripts/siem_export.py restart

``status`` endet mit Exit 2, wenn die Position nicht mehr in der Auditkette steht
(``position_valid: false``, etwa nach einer Wiederherstellung). ``restart`` ist der
Entscheid des Betriebs, die ganze Kette erneut zu senden; er wird auditiert.

``reconcile`` liest je Zeile die Attribute eines im SIEM angekommenen Eintrags
(``ares.audit.*``, ``ares.tenant.id``, ``ares.actor.id``) und vergleicht sie mit der
Auditkette. Exit 0 = deckungsgleich, 2 = Abweichung oder nicht eingerichtet.
Ausgegeben werden nur Nummern und Zaehler.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))


AUDIT_ACTOR = "cli-operator"


def _lines(path: Path) -> list:
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                out.append(json.loads(line))
            except ValueError:
                out.append(None)  # zaehlt als unlesbar, nie stillschweigend weg
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status")
    sub.add_parser("restart")
    sub.add_parser("reconcile").add_argument("--file", type=Path, required=True)
    args = parser.parse_args(argv)

    from config import settings

    if not settings.siem_export_enabled:
        print(json.dumps({"status": "refused", "reason_code": "SIEM_TARGET_UNCONFIGURED"}))
        return 2
    from services.postgres_rls import import_tenant_models

    import_tenant_models()
    from database import system_session
    from services import siem_export

    with system_session() as db:
        if args.command == "status":
            out = siem_export.status(db)
            code = 0 if out["position_valid"] else 2
        elif args.command == "restart":
            out, code = siem_export.restart(db, actor=AUDIT_ACTOR), 0
        else:
            out = siem_export.reconcile(db, _lines(args.file))
            code = 0 if out["status"] == "ok" else 2
    print(json.dumps(out, sort_keys=True))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
