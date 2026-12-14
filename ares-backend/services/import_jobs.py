"""H-226 B6: Importauftraege aus Fremdsystemen (Staging, Vorschau, Uebernahme).

Ein Integrationsclient legt einen Auftrag an (``POST /api/v1/imports``). Er
wirkt zunaechst nicht: jeder Satz wird geprueft und mit seinem geplanten
Ergebnis gespeichert (Vorschau). Erst ``POST /api/v1/imports/{id}/apply``
uebernimmt -- jeder Satz wird dabei unter Zeilensperre erneut geprueft und
ueber denselben Kernel wie ``PATCH /api/v1/clients`` geschrieben (Feldhoheit,
Validierung, Audit, Sync-Ledger, Ereignis).

Regeln (``config/bank_data_authority.json``, conflict_rules):

* Fremd-ID ohne Zuordnung -> Quarantaene ``SYNC_MAPPING_MISSING`` (keine
  Neuanlage durch einen Aenderungsbefehl);
* ``source_version`` nicht neuer als der zuletzt uebernommene Stand -> Ablehnung
  ``SYNC_STALE_SOURCE_VERSION`` (Reihenfolge ueber die Quellversion, nicht die
  Empfangszeit);
* Feld ausserhalb der Obergrenze bzw. ohne Feldhoheit -> Quarantaene
  (``AUTHORITY_ARES_EXCLUSIVE`` / ``CONNECTOR_AUTHORITY_UNAPPROVED``); versiegelte
  und Ares-eigene Staende sind dadurch nie schreibbar (AC-12);
* Stand seit dem letzten Abgleich dieser Quelle anders veraendert (lokale
  Korrektur) -> Quarantaene ``SYNC_CONFLICT_LOCAL_CORRECTION``;
* Loeschung im Quellsystem -> typisierter Fall ``SYNC_TOMBSTONE_CASE_OPENED``,
  nie eine physische Loeschung (AC-13);
* Groessen- und Satzgrenze, nur unkomprimiertes JSON, Werte mit
  Formelzeichen am Anfang abgewiesen (AC-15); ohne Institutswerte nimmt die
  Schnittstelle nichts an.

Gestagte Inhalte werden nach der Uebernahme geleert und spaetestens nach der
Aufbewahrungsfrist des Instituts entfernt (``purge_staging`` im Worker). Antworten
enthalten nie Feldwerte.
"""
from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import update
from sqlalchemy.orm import Session

from config import settings
from core.reason_codes import DomainError, ReasonCode
from models.integration import ConnectorObjectVersion, ImportJob, ImportRecord, SyncCase
from services import integration_kernel as kernel
from services.audit import log
from services.machine_auth import MachinePrincipal

OBJECT_TYPES = ("client",)
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_QUARANTINE_CODES = {
    ReasonCode.AUTHORITY_ARES_EXCLUSIVE.value, ReasonCode.CONNECTOR_AUTHORITY_UNAPPROVED.value,
    ReasonCode.API_PROCESSING_RESTRICTED.value, ReasonCode.API_OBJECT_NOT_FOUND.value,
    ReasonCode.SYNC_MAPPING_MISSING.value,
}


def _iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def limits() -> tuple[int, int, int]:
    """(max_bytes, max_records, retention_hours); ohne Institutswerte gesperrt."""
    max_bytes, max_records = settings.import_max_payload_bytes, settings.import_max_records
    if not max_bytes or not max_records or max_bytes < 1 or max_records < 1:
        raise DomainError(ReasonCode.IMPORT_LIMIT_POLICY_MISSING,
                          "Importe sind gesperrt, bis das Institut Groessen- und Satzgrenzen festlegt "
                          "(import.payload_limits).", http_status=503)
    retention = settings.import_staging_retention_hours
    if not retention or retention < 1:
        raise DomainError(ReasonCode.RETENTION_POLICY_MISSING,
                          "Importe sind gesperrt, bis das Institut die Aufbewahrung der Staging-Daten festlegt "
                          "(import.retention_and_deletion).", http_status=503)
    return int(max_bytes), int(max_records), int(retention)


def check_transport(content_type: str | None, content_encoding: str | None) -> None:
    if (content_encoding or "identity").strip().lower() != "identity":
        raise DomainError(ReasonCode.IMPORT_CONTENT_REFUSED, "Komprimierte Inhalte werden nicht angenommen.",
                          http_status=415)
    if (content_type or "").split(";")[0].strip().lower() != "application/json":
        raise DomainError(ReasonCode.IMPORT_CONTENT_REFUSED, "Erwartet: application/json.", http_status=415)


# --- Pruefung eines Satzes --------------------------------------------------------

def _parse(raw: bytes, max_records: int) -> tuple[str, list[dict]]:
    try:
        body = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise DomainError(ReasonCode.API_BODY_INVALID, "Body ist kein JSON.", http_status=400) from exc
    if not isinstance(body, dict) or set(body) != {"object_type", "records"} \
            or body["object_type"] not in OBJECT_TYPES or not isinstance(body["records"], list):
        raise DomainError(ReasonCode.API_BODY_INVALID, "Erwartet: {object_type: client, records: [...]}.",
                          http_status=422)
    records = body["records"]
    if not records:
        raise DomainError(ReasonCode.API_BODY_INVALID, "Mindestens ein Satz.", http_status=422)
    if len(records) > max_records:
        raise DomainError(ReasonCode.IMPORT_TOO_MANY_RECORDS, "Zu viele Saetze im Auftrag.", http_status=413)
    return body["object_type"], records


def _shape(record: object) -> tuple[str, str, int, dict | None] | None:
    if not isinstance(record, dict):
        return None
    operation = record.get("operation")
    keys = {"external_id", "operation", "source_version"} | ({"fields"} if operation == "upsert" else set())
    external_id, version, fields = record.get("external_id"), record.get("source_version"), record.get("fields")
    if (set(record) != keys or operation not in ("upsert", "delete") or not isinstance(external_id, str)
            or not kernel._EXTERNAL_ID_RE.match(external_id) or isinstance(version, bool)
            or not isinstance(version, int) or version < 1
            or (operation == "upsert" and (not isinstance(fields, dict) or not fields))):
        return None
    return external_id, operation, version, fields if operation == "upsert" else None


def _known(db: Session, principal: MachinePrincipal, external_id: str) -> ConnectorObjectVersion | None:
    return db.query(ConnectorObjectVersion).filter(
        ConnectorObjectVersion.tenant_id == principal.tenant_id,
        ConnectorObjectVersion.source_client_id == principal.client_id,
        ConnectorObjectVersion.object_type == "client", ConnectorObjectVersion.external_id == external_id,
    ).one_or_none()


@dataclass(frozen=True)
class Plan:
    """Geplantes Ergebnis eines Satzes."""

    outcome: str
    reason_code: str | None = None
    ares_id: str | None = None
    updates: dict | None = None
    before: str | None = None


def _plan(db: Session, principal: MachinePrincipal, external_id: str, operation: str, version: int,
          fields: dict | None, *, lock: bool) -> Plan:
    try:
        reference = kernel.find_reference(db, principal, "client", external_id)
    except DomainError as exc:
        return Plan("quarantine", reason_code=str(exc.reason_code))
    ares_id = reference.ares_object_id
    if operation == "delete":
        return Plan("case", reason_code=ReasonCode.SYNC_TOMBSTONE_CASE_OPENED.value, ares_id=ares_id)
    if any(isinstance(v, str) and v.startswith(_FORMULA_PREFIXES) for v in fields.values()):
        return Plan("reject", reason_code=ReasonCode.IMPORT_FORMULA_REFUSED.value, ares_id=ares_id)
    known = _known(db, principal, external_id)
    if known is not None and version <= known.source_version:
        return Plan("reject", reason_code=ReasonCode.SYNC_STALE_SOURCE_VERSION.value, ares_id=ares_id)
    try:
        updates = kernel.check_client_fields(db, principal, fields)
        if lock:
            _record, before = kernel.lock_writable_client(db, principal, ares_id)
        else:
            record = kernel._load_client(db, principal, ares_id)
            if kernel._is_restricted(db, record):
                raise DomainError(ReasonCode.API_PROCESSING_RESTRICTED, "eingeschraenkt", http_status=409)
            before = kernel.resource_etag(kernel.client_payload(db, principal, record))
    except DomainError as exc:
        code = str(exc.reason_code)
        return Plan("quarantine" if code in _QUARANTINE_CODES else "reject", reason_code=code, ares_id=ares_id)
    if known is not None and known.last_etag != before:
        return Plan("quarantine", reason_code=ReasonCode.SYNC_CONFLICT_LOCAL_CORRECTION.value, ares_id=ares_id)
    return Plan("apply", ares_id=ares_id, updates=updates, before=before)


# --- Staging, Vorschau, Uebernahme ----------------------------------------------

def job_payload(db: Session, job: ImportJob) -> dict:
    rows = db.query(ImportRecord).filter(ImportRecord.job_id == job.id).order_by(ImportRecord.seq).all()
    return {"id": job.id, "object_type": job.object_type, "status": job.status, "record_count": job.record_count,
            "created_at": job.created_at, "applied_at": job.applied_at,
            "records": [{"seq": r.seq, "external_id": r.external_id, "operation": r.operation,
                         "source_version": r.source_version, "ares_id": r.ares_object_id,
                         "planned": {"outcome": r.planned_outcome, "reason_code": r.planned_reason},
                         "applied": ({"outcome": r.applied_outcome, "reason_code": r.applied_reason,
                                      "ledger_id": r.ledger_id} if r.applied_outcome else None)}
                        for r in rows]}


def stage(db: Session, principal: MachinePrincipal, raw: bytes, *, payload_sha256: str) -> tuple[int, dict]:
    _max_bytes, max_records, retention = limits()
    object_type, records = _parse(raw, max_records)
    job = ImportJob(id=str(uuid.uuid4()), tenant_id=principal.tenant_id, source_client_id=principal.client_id,
                    object_type=object_type, status="staged", record_count=len(records),
                    payload_sha256=payload_sha256, created_at=_iso_now(),
                    purge_after=int(time.time()) + retention * 3600)
    db.add(job)
    seen: set[str] = set()
    for seq, record in enumerate(records, start=1):
        shaped = _shape(record)
        if shaped is None:
            external_id = str(record.get("external_id", ""))[:200] if isinstance(record, dict) else ""
            db.add(ImportRecord(id=str(uuid.uuid4()), tenant_id=principal.tenant_id, job_id=job.id, seq=seq,
                                external_id=external_id or "-", operation="upsert", source_version=1,
                                planned_outcome="reject", planned_reason=ReasonCode.API_BODY_INVALID.value))
            continue
        external_id, operation, version, fields = shaped
        if external_id in seen:
            outcome, reason, ares_id = "reject", ReasonCode.API_BODY_INVALID.value, None
        else:
            seen.add(external_id)
            plan = _plan(db, principal, external_id, operation, version, fields, lock=False)
            outcome, reason, ares_id = plan.outcome, plan.reason_code, plan.ares_id
        db.add(ImportRecord(id=str(uuid.uuid4()), tenant_id=principal.tenant_id, job_id=job.id, seq=seq,
                            external_id=external_id, operation=operation, source_version=version,
                            fields_json=json.dumps(fields, sort_keys=True) if fields and outcome == "apply" else None,
                            planned_outcome=outcome, planned_reason=reason, ares_object_id=ares_id))
    db.flush()
    log(db, user_id=principal.audit_actor, user_name=principal.audit_actor, table_name="import_jobs",
        record_id=job.id, action="CREATE", field_name=object_type, new_value=f"records={len(records)}",
        tenant_id=principal.tenant_id)
    return 201, job_payload(db, job)


def find_job(db: Session, principal: MachinePrincipal, job_id: str) -> ImportJob:
    job = db.query(ImportJob).filter(ImportJob.id == job_id, ImportJob.tenant_id == principal.tenant_id,
                                     ImportJob.source_client_id == principal.client_id).one_or_none()
    if job is None:
        raise DomainError(ReasonCode.API_OBJECT_NOT_FOUND, "Importauftrag nicht gefunden.", http_status=404)
    return job


def apply(db: Session, principal: MachinePrincipal, job_id: str, *, idempotency_key: str) -> tuple[int, dict]:
    job = db.query(ImportJob).filter(ImportJob.id == job_id, ImportJob.tenant_id == principal.tenant_id,
                                     ImportJob.source_client_id == principal.client_id
                                     ).with_for_update().one_or_none()
    if job is None:
        raise DomainError(ReasonCode.API_OBJECT_NOT_FOUND, "Importauftrag nicht gefunden.", http_status=404)
    if job.status != "staged":
        raise DomainError(ReasonCode.IMPORT_ALREADY_APPLIED, "Der Auftrag wurde bereits uebernommen.",
                          http_status=409)
    if job.purge_after < int(time.time()):
        raise DomainError(ReasonCode.IMPORT_ALREADY_APPLIED,
                          "Die Aufbewahrungsfrist des Auftrags ist abgelaufen; bitte neu einreichen.",
                          http_status=409)
    rows = db.query(ImportRecord).filter(ImportRecord.job_id == job.id).order_by(ImportRecord.seq).all()
    for row in rows:
        if row.planned_outcome == "reject":
            row.applied_outcome, row.applied_reason = "reject", row.planned_reason
            continue
        fields = json.loads(row.fields_json) if row.fields_json else None
        if row.planned_outcome == "quarantine":
            row.applied_outcome, row.applied_reason = "quarantine", row.planned_reason
            continue
        plan = _plan(db, principal, row.external_id, row.operation, row.source_version, fields, lock=True)
        outcome, reason, ares_id, updates, before = plan.outcome, plan.reason_code, plan.ares_id, plan.updates, plan.before
        row.ares_object_id = ares_id
        if outcome == "case":
            case = SyncCase(id=str(uuid.uuid4()), tenant_id=principal.tenant_id,
                            source_client_id=principal.client_id, job_id=job.id, record_id=row.id,
                            object_type="client", external_id=row.external_id, ares_object_id=ares_id,
                            case_type="source_deletion", status="open", created_at=_iso_now())
            db.add(case)
            db.flush()
            log(db, user_id=principal.audit_actor, user_name=principal.audit_actor, table_name="sync_cases",
                record_id=case.id, action="CREATE", field_name="source_deletion", client_id=ares_id,
                tenant_id=principal.tenant_id)
            row.applied_outcome, row.applied_reason = "case", reason
            continue
        if outcome != "apply":
            row.applied_outcome, row.applied_reason = outcome, reason
            continue
        record, _etag = kernel.lock_writable_client(db, principal, ares_id)
        payload, entry = kernel.apply_client_fields(
            db, principal, record, updates, before=before,
            payload_sha256=kernel.canonical_body_sha256(json.dumps(fields).encode("utf-8")),
            idempotency_key=idempotency_key,
            source=f"import:{job.id}")
        known = _known(db, principal, row.external_id)
        after = kernel.resource_etag(payload)
        if known is None:
            db.add(ConnectorObjectVersion(id=str(uuid.uuid4()), tenant_id=principal.tenant_id,
                                          source_client_id=principal.client_id, object_type="client",
                                          external_id=row.external_id, source_version=row.source_version,
                                          last_etag=after, updated_at=_iso_now()))
        else:
            known.source_version, known.last_etag, known.updated_at = row.source_version, after, _iso_now()
        db.flush()
        row.applied_outcome, row.applied_reason, row.ledger_id = "applied", None, entry.id
    for row in rows:
        row.fields_json = None  # Datenminimierung: gestagter Inhalt nach der Uebernahme leer
    job.status, job.applied_at = "applied", _iso_now()
    db.flush()
    log(db, user_id=principal.audit_actor, user_name=principal.audit_actor, table_name="import_jobs",
        record_id=job.id, action="UPDATE", field_name="status", new_value="applied", tenant_id=principal.tenant_id)
    return 200, job_payload(db, job)


def purge_staging(db: Session, *, now: int | None = None) -> int:
    """Gestagte Inhalte nach Ablauf der Aufbewahrung leeren (Worker, alle Mandanten)."""
    current = int(time.time()) if now is None else now
    expired = db.query(ImportJob.id).filter(ImportJob.purge_after < current)
    result = db.execute(update(ImportRecord).where(ImportRecord.job_id.in_(expired),
                                                   ImportRecord.fields_json.isnot(None)).values(fields_json=None))
    return int(result.rowcount or 0)
