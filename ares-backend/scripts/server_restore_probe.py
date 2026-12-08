"""Betreiber-CLI: Restore-Probe einer wiederhergestellten Datenbank (H-226 B8).

Laeuft gegen die wiederhergestellte Datenbank (Migrator-Verbindung, isolierte
Umgebung), bevor sie produktiv gesetzt wird (AC-31, AC-60). Prueft ohne
Fachwirkung:

* ``schema``: Alembic-Revision freigegeben (wie die Readiness);
* ``rls``: jede Mandantentabelle mit Policy;
* ``audit_chain``: Hashkette der Fachauditkette vollstaendig;
* ``tenants``: Anzahl Kunden und Mandate je Mandant (Abgleich mit dem Stand
  vor der Sicherung durch das Institut);
* ``tenant_keys``: jeder vorhandene Mandantenschluessel ist ueber den
  Schluesselprovider entpackbar (nie wird ein neuer angelegt);
* ``envelopes``: jeder versiegelte Beratungsentscheid besteht die
  Integritaetspruefung (Siegel, Root-Hash, Bindungen, Manifest);
* ``erasures`` (AC-68): Kunden aus dem DSG-Loeschjournal
  (``ERASURE_JOURNAL_DIR``), die in der Sicherung noch nicht geloescht sind.
  Mit ``--apply-erasures`` werden sie erneut geloescht (einzige Wirkung der
  Probe); ohne Option scheitert die Probe, solange welche offen sind.

Ausgabe: eine JSON-Zeile ohne Personendaten (nur IDs und Zaehler).
Exit 0 = alle Pruefungen bestanden, 2 = mindestens eine nicht.

    SERVER_PROFILE=true PROCESS_ROLE=migrator python scripts/server_restore_probe.py [--apply-erasures]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))


def probe(engine, *, apply_erasures: bool = False) -> dict:
    from sqlalchemy import text
    from sqlalchemy.orm import Session

    from database import SchemaNotReadyError, database_healthcheck
    from models.snapshots import AdvisoryDecisionEnvelope
    from models.tenant import Tenant
    from services.advisory_decision_envelope import verify_envelope
    from services.audit import verify_audit_chain
    from services.client_erasure import ErasureJournalError, _ledger_path, _read_ledger_entries
    from services.erasure_restore import pending_journal_erasures, reapply_journal_entries
    from services.postgres_rls import import_tenant_models, tenant_tables_missing_rls_policies
    from services.tenant_context import set_operator_bypass
    from services.tenant_crypto import check_tenant_dek

    import_tenant_models()
    checks: dict[str, dict] = {}
    with Session(bind=engine) as db:
        try:
            database_healthcheck(db)
            revision = db.execute(text("SELECT version_num FROM alembic_version")).scalar()
            checks["schema"] = {"ok": True, "revision": revision}
        except SchemaNotReadyError as exc:
            checks["schema"] = {"ok": False, "detail": str(exc)[:200]}
    missing = tenant_tables_missing_rls_policies(engine) if engine.dialect.name == "postgresql" else []
    checks["rls"] = {"ok": not missing, "missing": sorted(missing)}
    with Session(bind=engine) as db:
        set_operator_bypass(db, True)
        chain = verify_audit_chain(db)
        checks["audit_chain"] = {"ok": bool(chain["ok"]), "checked": int(chain["checked"]),
                                 "errors": len(chain["errors"])}
        counts = {
            str(tid): {"clients": int(c or 0), "mandates": int(m or 0)}
            for tid, c, m in db.execute(text(
                "SELECT t.id, (SELECT count(*) FROM clients c WHERE c.tenant_id = t.id), "
                "(SELECT count(*) FROM mandates m WHERE m.tenant_id = t.id) FROM tenants t ORDER BY t.id")).all()
        }
        checks["tenants"] = {"ok": bool(counts), "counts": counts}
        key_failures = []
        for tenant in db.query(Tenant).filter(Tenant.encrypted_dek.isnot(None)).all():
            try:
                check_tenant_dek(tenant)
            except Exception:  # noqa: BLE001 -- jede Ursache ist ein Befund
                key_failures.append(str(tenant.id))
        checks["tenant_keys"] = {"ok": not key_failures, "failed_tenants": sorted(key_failures)}
        defects = []
        for envelope in db.query(AdvisoryDecisionEnvelope).filter(
                AdvisoryDecisionEnvelope.status.in_(("SEALED", "SUPERSEDED"))).all():
            defect = verify_envelope(db, envelope)
            if defect is not None:
                defects.append({"envelope_id": str(envelope.id), "reason_code": str(defect[0])})
        checks["envelopes"] = {"ok": not defects, "defects": defects}
        journal = _ledger_path(db)
        try:
            entries = _read_ledger_entries(journal)
        except ErasureJournalError as exc:
            # C-H272-02: fehlendes/beschaedigtes Journal sperrt den Restore;
            # nie als "keine Loeschung" werten.
            checks["erasures"] = {"ok": False, "reason_code": exc.reason_code}
        else:
            pending = pending_journal_erasures(db, entries)
            applied: list[str] = []
            if pending and apply_erasures:
                applied = reapply_journal_entries(db, entries)["reapplied"]
                pending = pending_journal_erasures(db, entries)
            checks["erasures"] = {"ok": not pending, "journal_entries": len(entries), "reapplied": applied,
                                  "pending": pending}
    return {"status": "ok" if all(c["ok"] for c in checks.values()) else "refused", "checks": checks}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply-erasures", action="store_true")
    args = parser.parse_args(argv)
    from database import engine

    report = probe(engine, apply_erasures=args.apply_erasures)
    print(json.dumps(report, sort_keys=True))
    return 0 if report["status"] == "ok" else 2


if __name__ == "__main__":
    raise SystemExit(main())
