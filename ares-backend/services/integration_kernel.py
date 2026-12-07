"""H-226 B5a: Integrationskernel fuer ``/api/v1`` (Fremdzuordnung, Idempotenz).

* Fremdzuordnung (``external_references``): Ein Integrationsclient ordnet
  seine Fremd-ID einem Ares-Objekt seines Mandanten zu. Aufgeloest wird nur im
  Mandanten des Clients und nur fuer seine eigene Quelle (AC-14); das
  Ares-Objekt muss im Mandanten existieren (AC-38). Zuordnungen sind
  unveraenderlich; eine abweichende zweite Zuordnung sperrt
  (``SYNC_MAPPING_CONFLICT``).
* Idempotenz: jeder Schreibbefehl verlangt ``Idempotency-Key``. Gebunden an
  Mandant, Client, Methode, Pfad und SHA-256 des Bodys. Gleicher Key + gleicher
  Inhalt -> gespeichertes Ergebnis; gleicher Key + anderer Inhalt -> 422
  ``IDEMPOTENCY_KEY_REUSED`` (AC-10). Ergebnis, Fachwirkung und Audit werden
  in einer Transaktion geschrieben; zwei gleichzeitige identische Befehle
  wirken genau einmal (eindeutiger Schluessel). Aufbewahrung und Key-Laenge sind
  Institutswerte (``api.idempotency_policy``).
* Jede Fachwirkung steht mit ``machine:<client_id>``, Key und Body-Hash in
  der Auditkette (AC-32).
"""
from __future__ import annotations

import json
import re
import time
import uuid
from datetime import datetime, timezone
from typing import Callable

from sqlalchemy import delete
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from config import settings
from core.db_integrity import raise_if_check_violation
from core.evidence import SCHEME_V1, evidence_hash
from core.reason_codes import DomainError, ReasonCode
from models.clients import Client
from models.integration import ApiIdempotencyRecord, ExternalReference
from services.audit import log
from services.machine_auth import MachinePrincipal
from services.privacy_erasure import evidence_types_for_table, restricted_evidence_types
from services.tenant_context import set_tenant_context

OBJECT_TYPES = {"client": Client}
_KEY_RE = re.compile(r"^[A-Za-z0-9._:-]+$")
_EXTERNAL_ID_RE = re.compile(r"^[^\x00-\x1f]{1,200}$")


def _now() -> float:
    return time.time()


def _iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def canonical_body_sha256(body: bytes) -> str:
    """Hash des kanonischen JSON-Bodys (Schluessel sortiert), damit gleiche
    Inhalte in anderer Formatierung als gleich gelten."""
    try:
        parsed = json.loads(body.decode("utf-8") or "null")
    except (UnicodeDecodeError, ValueError) as exc:
        raise DomainError(ReasonCode.API_BODY_INVALID, "Body ist kein JSON.", http_status=400) from exc
    return evidence_hash(parsed, scheme=SCHEME_V1)


def resource_etag(payload: dict) -> str:
    return '"' + evidence_hash(payload, scheme=SCHEME_V1)[:32] + '"'


def _policy() -> tuple[int, int]:
    retention = settings.api_idempotency_retention_seconds
    max_length = settings.api_idempotency_max_key_length
    if retention is None or max_length is None or retention < 1 or max_length < 1:
        raise DomainError(ReasonCode.IDEMPOTENCY_POLICY_MISSING,
                          "Schreibbefehle sind gesperrt, bis das Institut die Idempotenz-Richtlinie festlegt "
                          "(api.idempotency_policy).", http_status=503)
    return int(retention), int(max_length)


def run_idempotent(db: Session, principal: MachinePrincipal, *, key: str | None, method: str, path: str,
                   body: bytes, action: Callable[[], tuple[int, dict]]) -> tuple[int, dict, bool]:
    """Fuehrt ``action`` hoechstens einmal je Key aus. Rueckgabe: Status, Body,
    ``replayed``. ``action`` schreibt nur in die Session, committet nicht."""
    retention, max_length = _policy()
    key = (key or "").strip()
    if not key:
        raise DomainError(ReasonCode.IDEMPOTENCY_KEY_REQUIRED, "Header Idempotency-Key fehlt.", http_status=400)
    if len(key) > max_length or not _KEY_RE.match(key):
        raise DomainError(ReasonCode.IDEMPOTENCY_KEY_INVALID, "Idempotency-Key ist ungueltig.", http_status=400)
    body_hash = canonical_body_sha256(body)
    now = int(_now())

    def _existing() -> ApiIdempotencyRecord | None:
        return db.query(ApiIdempotencyRecord).filter(
            ApiIdempotencyRecord.tenant_id == principal.tenant_id,
            ApiIdempotencyRecord.source_client_id == principal.client_id,
            ApiIdempotencyRecord.idempotency_key == key,
        ).one_or_none()

    def _replay(record: ApiIdempotencyRecord) -> tuple[int, dict, bool]:
        if (record.method, record.path, record.body_sha256) != (method, path, body_hash):
            raise DomainError(ReasonCode.IDEMPOTENCY_KEY_REUSED,
                              "Idempotency-Key wurde bereits fuer einen anderen Befehl verwendet.", http_status=422)
        return record.status_code, json.loads(record.response_body), True

    db.execute(delete(ApiIdempotencyRecord).where(ApiIdempotencyRecord.expires_at < now))
    record = _existing()
    if record is not None:
        return _replay(record)
    status, response = action()
    db.add(ApiIdempotencyRecord(
        id=str(uuid.uuid4()), tenant_id=principal.tenant_id, source_client_id=principal.client_id, idempotency_key=key, method=method,
        path=path, body_sha256=body_hash, status_code=status,
        response_body=json.dumps(response, ensure_ascii=False, sort_keys=True), created_at=now,
        expires_at=now + retention))
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()  # paralleler identischer Befehl war schneller: dessen Ergebnis gilt, unsere Wirkung entfaellt
        raise_if_check_violation(exc)
        set_tenant_context(db, principal.tenant_id)
        record = _existing()
        if record is None:
            raise
        return _replay(record)
    return status, response, False


def reference_payload(row: ExternalReference) -> dict:
    return {"object_type": row.object_type, "external_id": row.external_id, "ares_id": row.ares_object_id,
            "source": row.source_client_id, "created_at": row.created_at}


def find_reference(db: Session, principal: MachinePrincipal, object_type: str, external_id: str) -> ExternalReference:
    if object_type not in OBJECT_TYPES:
        raise DomainError(ReasonCode.API_OBJECT_TYPE_UNSUPPORTED, "Objekttyp nicht unterstuetzt.", http_status=404)
    row = db.query(ExternalReference).filter(
        ExternalReference.tenant_id == principal.tenant_id, ExternalReference.source_client_id == principal.client_id,
        ExternalReference.object_type == object_type, ExternalReference.external_id == external_id,
    ).one_or_none()
    if row is None:
        raise DomainError(ReasonCode.SYNC_MAPPING_MISSING, "Keine Zuordnung fuer diese Fremd-ID.", http_status=404)
    return row


def create_reference(db: Session, principal: MachinePrincipal, payload: dict) -> tuple[int, dict]:
    object_type = str(payload.get("object_type") or "")
    external_id = str(payload.get("external_id") or "")
    ares_id = str(payload.get("ares_id") or "")
    if set(payload) - {"object_type", "external_id", "ares_id"} or not _EXTERNAL_ID_RE.match(external_id) \
            or not ares_id:
        raise DomainError(ReasonCode.API_BODY_INVALID, "Erwartet: object_type, external_id, ares_id.",
                          http_status=422)
    model = OBJECT_TYPES.get(object_type)
    if model is None:
        raise DomainError(ReasonCode.API_OBJECT_TYPE_UNSUPPORTED, "Objekttyp nicht unterstuetzt.", http_status=422)
    target = db.query(model).filter(model.id == ares_id, model.tenant_id == principal.tenant_id).one_or_none()
    if target is None or getattr(target, "deleted_at", None):
        raise DomainError(ReasonCode.API_OBJECT_NOT_FOUND, "Ares-Objekt nicht gefunden.", http_status=404)
    existing = db.query(ExternalReference).filter(
        ExternalReference.tenant_id == principal.tenant_id, ExternalReference.source_client_id == principal.client_id,
        ExternalReference.object_type == object_type,
        (ExternalReference.external_id == external_id) | (ExternalReference.ares_object_id == ares_id),
    ).all()
    if existing:
        same = [r for r in existing if r.external_id == external_id and r.ares_object_id == ares_id]
        if same:
            return 200, reference_payload(same[0])
        raise DomainError(ReasonCode.SYNC_MAPPING_CONFLICT,
                          "Fremd-ID oder Ares-Objekt ist bereits anders zugeordnet.", http_status=409)
    row = ExternalReference(id=str(uuid.uuid4()), tenant_id=principal.tenant_id,
                            source_client_id=principal.client_id, object_type=object_type, external_id=external_id,
                            ares_object_id=ares_id, created_at=_iso_now(), created_by=principal.audit_actor)
    db.add(row)
    db.flush()
    log(db, user_id=principal.audit_actor, user_name=principal.audit_actor, table_name="external_references",
        record_id=row.id, action="CREATE", field_name=object_type, new_value=f"{external_id}->{ares_id}",
        client_id=ares_id if object_type == "client" else None, tenant_id=principal.tenant_id)
    return 201, reference_payload(row)


# --- Lesen von Kundenstammdaten (B5b) -------------------------------------------

# Feste Exportauswahl (Datenminimierung): nur Identitaets- und Zuordnungsfelder
# der Feldgruppe client.identity; keine Beratungs-, Vermoegens- oder KYC-Daten.
CLIENT_EXPORT_FIELDS = ("id", "client_number", "first_name", "last_name", "date_of_birth", "language",
                        "country_of_residence", "client_classification", "updated_at")


def export_client(db: Session, principal: MachinePrincipal, ares_id: str) -> dict:
    """Stammdaten eines Kunden des eigenen Mandanten fuer den Integrationsclient.

    Geloeschte Kunden gelten als nicht vorhanden; bei Sperre (Legal Hold bzw.
    eingeschraenkte Bearbeitung) der Kundenstammdaten wird nichts herausgegeben
    (``API_EXPORT_RESTRICTED``). Jeder Abruf steht als EXPORT in der Auditkette."""
    client = db.query(Client).filter(Client.id == ares_id, Client.tenant_id == principal.tenant_id).one_or_none()
    if client is None or client.deleted_at or client.erased_at:
        raise DomainError(ReasonCode.API_OBJECT_NOT_FOUND, "Ares-Objekt nicht gefunden.", http_status=404)
    if evidence_types_for_table("clients") & restricted_evidence_types(db, client_id=client.id):
        raise DomainError(ReasonCode.API_EXPORT_RESTRICTED,
                          "Die Bearbeitung dieser Kundendaten ist eingeschraenkt; kein Export.", http_status=409)
    payload = {field: getattr(client, field) for field in CLIENT_EXPORT_FIELDS}
    refs = db.query(ExternalReference).filter(
        ExternalReference.tenant_id == principal.tenant_id, ExternalReference.source_client_id == principal.client_id,
        ExternalReference.object_type == "client", ExternalReference.ares_object_id == client.id,
    ).all()
    payload["external_ids"] = sorted(ref.external_id for ref in refs)
    log(db, user_id=principal.audit_actor, user_name=principal.audit_actor, table_name="clients",
        record_id=client.id, action="EXPORT", field_name="api_v1", client_id=client.id,
        tenant_id=principal.tenant_id)
    db.commit()
    return payload
