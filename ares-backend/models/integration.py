"""H-226 B5a (Integrationskernel): Fremdzuordnung und Idempotenz.

* ``external_references``: Fremd-ID eines Integrationsclients -> Ares-Objekt,
  immer im Mandanten und je Quelle (``source_client_id``). Eine Fremd-ID wird
  nie mandanten- oder quellenuebergreifend aufgeloest (AC-14). Zeilen sind
  unveraenderlich und werden nicht geloescht (Korrekturen folgen mit den
  Importjobs in B6).
* ``api_idempotency_records``: Ergebnis eines Schreibbefehls je (Mandant,
  Client, Idempotency-Key), gebunden an Methode, Pfad und Body-Hash (AC-10);
  wird in derselben Transaktion wie die Fachwirkung geschrieben.
* ``dual_control_requests`` (C-H260-01): Vier-Augen-Entscheide als zwei
  getrennte, angemeldete Handlungen. Antrag (Person A) und Entscheid
  (Person B) tragen Benutzer-ID und stabile Personenreferenz (Issuer+Subject
  des Identitaetsdienstes); eine Freigabe verlangt verschiedene Benutzer UND
  verschiedene Personen (CHECK). Antragsdaten sind unveraenderlich, der
  Status wechselt genau einmal von ``pending`` (DB-Trigger), keine Loeschung.
* ``api_field_authority_events`` (B5c): Feldhoheit je Integrationsclient als
  unveraenderliche Ereignisfolge (grant/revoke, fortlaufende ``sequence`` je
  Feld), jede Zeile gebunden an genau einen freigegebenen Vier-Augen-Antrag
  (``request_id``) und dessen beide Benutzer. Wirksam ist das letzte Ereignis.
* ``sync_ledger`` (B5c, AC-32): unveraenderliches Journal jeder Fachwirkung
  ueber ``/api/v1`` (Quelle, Objekt, Operation, Feldnamen, Payload-Hash,
  Idempotency-Key, ETag vorher/nachher). Keine Feldwerte.
"""
from __future__ import annotations

from sqlalchemy import DDL, CheckConstraint, Column, ForeignKey, Index, Integer, String, Text, UniqueConstraint, event

from database import Base

DUAL_CONTROL_DECISION_CHECK = (
    "(status = 'pending' AND decided_by_user_id IS NULL AND decided_person IS NULL AND decided_at IS NULL) OR "
    "(status <> 'pending' AND decided_by_user_id IS NOT NULL AND decided_person IS NOT NULL "
    "AND decided_at IS NOT NULL)"
)
DUAL_CONTROL_FOUR_EYES_CHECK = (
    "status <> 'approved' OR (decided_by_user_id <> requested_by_user_id AND decided_person <> requested_person)"
)
# Antragsspalten sind nach dem Anlegen fest; der Status wechselt genau einmal.
DUAL_CONTROL_FIXED_COLUMNS = ("id", "tenant_id", "action", "subject_ref", "payload", "payload_sha256",
                              "requested_by_user_id", "requested_person", "requested_at", "expires_at")


class ExternalReference(Base):
    __tablename__ = "external_references"

    id = Column(String, primary_key=True)
    tenant_id = Column(String, ForeignKey("tenants.id"), nullable=False)
    source_client_id = Column(String, nullable=False)
    object_type = Column(String, nullable=False)
    external_id = Column(String, nullable=False)
    ares_object_id = Column(String, nullable=False)
    created_at = Column(String, nullable=False)
    created_by = Column(String, nullable=False)

    __table_args__ = (
        UniqueConstraint("tenant_id", "source_client_id", "object_type", "external_id",
                         name="uq_external_references_external"),
        UniqueConstraint("tenant_id", "source_client_id", "object_type", "ares_object_id",
                         name="uq_external_references_ares"),
        Index("ix_external_references_ares", "tenant_id", "object_type", "ares_object_id"),
    )


class ApiIdempotencyRecord(Base):
    __tablename__ = "api_idempotency_records"

    id = Column(String, primary_key=True)
    tenant_id = Column(String, ForeignKey("tenants.id"), nullable=False)
    source_client_id = Column(String, nullable=False)
    idempotency_key = Column(String, nullable=False)
    method = Column(String, nullable=False)
    path = Column(String, nullable=False)
    body_sha256 = Column(String, nullable=False)
    status_code = Column(Integer, nullable=False)
    response_body = Column(Text, nullable=False)
    created_at = Column(Integer, nullable=False)
    expires_at = Column(Integer, nullable=False)

    __table_args__ = (
        UniqueConstraint("tenant_id", "source_client_id", "idempotency_key", name="uq_api_idempotency_key"),
        Index("ix_api_idempotency_records_expires", "expires_at"),
    )


class DualControlRequest(Base):
    __tablename__ = "dual_control_requests"

    id = Column(String, primary_key=True)
    tenant_id = Column(String, ForeignKey("tenants.id"), nullable=False)
    action = Column(String, nullable=False)
    subject_ref = Column(String, nullable=False)
    payload = Column(Text, nullable=False)
    payload_sha256 = Column(String, nullable=False)
    status = Column(String, nullable=False)
    requested_by_user_id = Column(String, nullable=False)
    requested_person = Column(String, nullable=False)
    requested_at = Column(String, nullable=False)
    expires_at = Column(Integer, nullable=False)
    decided_by_user_id = Column(String)
    decided_person = Column(String)
    decided_at = Column(String)

    __table_args__ = (
        CheckConstraint("status IN ('pending', 'approved', 'rejected')", name="ck_dual_control_status"),
        CheckConstraint(DUAL_CONTROL_DECISION_CHECK, name="ck_dual_control_decision"),
        CheckConstraint(DUAL_CONTROL_FOUR_EYES_CHECK, name="ck_dual_control_four_eyes"),
        CheckConstraint("length(requested_person) > 0 AND length(requested_by_user_id) > 0",
                        name="ck_dual_control_requester"),
        Index("ix_dual_control_requests_status", "tenant_id", "status"),
    )


class ApiFieldAuthorityEvent(Base):
    __tablename__ = "api_field_authority_events"

    id = Column(String, primary_key=True)
    tenant_id = Column(String, ForeignKey("tenants.id"), nullable=False)
    source_client_id = Column(String, nullable=False)
    object_type = Column(String, nullable=False)
    field = Column(String, nullable=False)
    sequence = Column(Integer, nullable=False)
    action = Column(String, nullable=False)
    request_id = Column(String, ForeignKey("dual_control_requests.id"), nullable=False, unique=True)
    requested_by = Column(String, nullable=False)
    approved_by = Column(String, nullable=False)
    created_at = Column(String, nullable=False)

    __table_args__ = (
        UniqueConstraint("tenant_id", "source_client_id", "object_type", "field", "sequence",
                         name="uq_api_field_authority_sequence"),
        CheckConstraint("action IN ('grant', 'revoke')", name="ck_api_field_authority_action"),
        CheckConstraint("requested_by <> approved_by", name="ck_api_field_authority_four_eyes"),
        CheckConstraint("sequence >= 1", name="ck_api_field_authority_sequence"),
    )


class SyncLedgerEntry(Base):
    __tablename__ = "sync_ledger"

    id = Column(String, primary_key=True)
    tenant_id = Column(String, ForeignKey("tenants.id"), nullable=False)
    source_client_id = Column(String, nullable=False)
    object_type = Column(String, nullable=False)
    ares_object_id = Column(String, nullable=False)
    operation = Column(String, nullable=False)
    fields = Column(Text, nullable=False)
    payload_sha256 = Column(String, nullable=False)
    idempotency_key = Column(String, nullable=False)
    etag_before = Column(String)
    etag_after = Column(String, nullable=False)
    created_at = Column(String, nullable=False)

    __table_args__ = (
        CheckConstraint("operation IN ('reference_create', 'update')", name="ck_sync_ledger_operation"),
        Index("ix_sync_ledger_object", "tenant_id", "object_type", "ares_object_id"),
    )


SQLITE_EXTERNAL_REFERENCE_TRIGGERS = (
    "CREATE TRIGGER IF NOT EXISTS trg_external_references_immutable "
    "BEFORE UPDATE ON external_references FOR EACH ROW "
    "BEGIN SELECT RAISE(ABORT, 'external_references: rows are immutable'); END",
    "CREATE TRIGGER IF NOT EXISTS trg_external_references_no_delete "
    "BEFORE DELETE ON external_references FOR EACH ROW "
    "BEGIN SELECT RAISE(ABORT, 'external_references: rows are evidence'); END",
)

for _ddl in SQLITE_EXTERNAL_REFERENCE_TRIGGERS:
    event.listen(ExternalReference.__table__, "after_create", DDL(_ddl).execute_if(dialect="sqlite"))


def _append_only_triggers(table: str) -> tuple[str, str]:
    return (
        f"CREATE TRIGGER IF NOT EXISTS trg_{table}_immutable BEFORE UPDATE ON {table} FOR EACH ROW "
        f"BEGIN SELECT RAISE(ABORT, '{table}: rows are immutable'); END",
        f"CREATE TRIGGER IF NOT EXISTS trg_{table}_no_delete BEFORE DELETE ON {table} FOR EACH ROW "
        f"BEGIN SELECT RAISE(ABORT, '{table}: rows are evidence'); END",
    )


for _model in (ApiFieldAuthorityEvent, SyncLedgerEntry):
    for _ddl in _append_only_triggers(_model.__tablename__):
        event.listen(_model.__table__, "after_create", DDL(_ddl).execute_if(dialect="sqlite"))


# --- H-226 B7: Ereignisse an Systeme des Instituts --------------------------------

class EventOutbox(Base):
    """Ereignis aus der Fachauditkette (gleiche Transaktion wie die Wirkung).
    Nur opake Referenzen (Typ, Objekt-ID, Audit-Hash), nie Feldwerte (AC-18).
    Unveraenderlich."""

    __tablename__ = "event_outbox"

    id = Column(String, primary_key=True)
    tenant_id = Column(String, ForeignKey("tenants.id"), nullable=False)
    event_type = Column(String, nullable=False)
    object_type = Column(String, nullable=False)
    object_id = Column(String, nullable=False)
    audit_entry_id = Column(String, nullable=False)
    audit_hash = Column(String, nullable=False)
    created_at = Column(String, nullable=False)

    __table_args__ = (Index("ix_event_outbox_tenant_created", "tenant_id", "created_at"),)


class EventSubscription(Base):
    """Zustellziel eines Integrationsclients (Vier-Augen, nur ueber die
    Betreiber-CLI). Abschaltung nach N Fehlschlaegen in Folge (AC-48)."""

    __tablename__ = "event_subscriptions"

    id = Column(String, primary_key=True)
    tenant_id = Column(String, ForeignKey("tenants.id"), nullable=False)
    source_client_id = Column(String, nullable=False)
    target_url = Column(String, nullable=False)
    event_types = Column(Text, nullable=False)
    status = Column(String, nullable=False)
    consecutive_failures = Column(Integer, nullable=False, default=0)
    disabled_reason = Column(String)
    requested_by = Column(String, nullable=False)
    approved_by = Column(String, nullable=False)
    created_at = Column(String, nullable=False)
    updated_at = Column(String, nullable=False)

    __table_args__ = (
        CheckConstraint("status IN ('active', 'disabled')", name="ck_event_subscriptions_status"),
        CheckConstraint("requested_by <> approved_by", name="ck_event_subscriptions_four_eyes"),
        CheckConstraint("consecutive_failures >= 0", name="ck_event_subscriptions_failures"),
    )


class EventDelivery(Base):
    """Zustellstand je (Ereignis, Abonnement)."""

    __tablename__ = "event_deliveries"

    id = Column(String, primary_key=True)
    tenant_id = Column(String, ForeignKey("tenants.id"), nullable=False)
    event_id = Column(String, nullable=False)
    subscription_id = Column(String, nullable=False)
    status = Column(String, nullable=False)
    attempts = Column(Integer, nullable=False, default=0)
    next_attempt_at = Column(Integer, nullable=False)
    delivered_at = Column(String)
    created_at = Column(String, nullable=False)

    __table_args__ = (
        UniqueConstraint("event_id", "subscription_id", name="uq_event_deliveries_event_subscription"),
        CheckConstraint("status IN ('pending', 'delivered', 'dead')", name="ck_event_deliveries_status"),
        CheckConstraint("attempts >= 0", name="ck_event_deliveries_attempts"),
        Index("ix_event_deliveries_due", "status", "next_attempt_at"),
    )


class EventDeliveryAttempt(Base):
    """Zustell-Audit je Versuch (AC-47): Zeitpunkt, Ziel-Host, Antwortcode,
    Ergebnis. Unveraenderlich, ohne Inhalt."""

    __tablename__ = "event_delivery_attempts"

    id = Column(String, primary_key=True)
    tenant_id = Column(String, ForeignKey("tenants.id"), nullable=False)
    delivery_id = Column(String, nullable=False)
    event_id = Column(String, nullable=False)
    attempt_no = Column(Integer, nullable=False)
    target_host = Column(String, nullable=False)
    status_code = Column(Integer)
    outcome = Column(String, nullable=False)
    error_class = Column(String)
    attempted_at = Column(String, nullable=False)

    __table_args__ = (
        CheckConstraint("outcome IN ('delivered', 'retry', 'dead', 'refused')", name="ck_event_attempts_outcome"),
        Index("ix_event_delivery_attempts_delivery", "delivery_id"),
    )


for _model in (EventOutbox, EventDeliveryAttempt):
    for _ddl in _append_only_triggers(_model.__tablename__):
        event.listen(_model.__table__, "after_create", DDL(_ddl).execute_if(dialect="sqlite"))


# --- H-226 B6: Importauftraege aus Fremdsystemen ---------------------------------

class ImportJob(Base):
    """Importauftrag eines Integrationsclients: Staging ohne Fachwirkung,
    Vorschau, Uebernahme. ``purge_after``: Ende der Staging-Aufbewahrung."""

    __tablename__ = "import_jobs"

    id = Column(String, primary_key=True)
    tenant_id = Column(String, ForeignKey("tenants.id"), nullable=False)
    source_client_id = Column(String, nullable=False)
    object_type = Column(String, nullable=False)
    status = Column(String, nullable=False)
    record_count = Column(Integer, nullable=False)
    payload_sha256 = Column(String, nullable=False)
    created_at = Column(String, nullable=False)
    applied_at = Column(String)
    purge_after = Column(Integer, nullable=False)

    __table_args__ = (
        CheckConstraint("status IN ('staged', 'applied')", name="ck_import_jobs_status"),
        CheckConstraint("record_count >= 1", name="ck_import_jobs_records"),
        Index("ix_import_jobs_purge", "purge_after"),
    )


class ImportRecord(Base):
    """Satz eines Importauftrags. ``fields_json`` ist der gestagte Inhalt; er
    wird nach der Uebernahme bzw. nach Ablauf der Aufbewahrung geleert."""

    __tablename__ = "import_records"

    id = Column(String, primary_key=True)
    tenant_id = Column(String, ForeignKey("tenants.id"), nullable=False)
    job_id = Column(String, nullable=False)
    seq = Column(Integer, nullable=False)
    external_id = Column(String, nullable=False)
    operation = Column(String, nullable=False)
    source_version = Column(Integer, nullable=False)
    fields_json = Column(Text)
    planned_outcome = Column(String, nullable=False)
    planned_reason = Column(String)
    applied_outcome = Column(String)
    applied_reason = Column(String)
    ares_object_id = Column(String)
    ledger_id = Column(String)

    __table_args__ = (
        UniqueConstraint("job_id", "seq", name="uq_import_records_job_seq"),
        CheckConstraint("operation IN ('upsert', 'delete')", name="ck_import_records_operation"),
        CheckConstraint("planned_outcome IN ('apply', 'quarantine', 'reject', 'case')",
                        name="ck_import_records_planned"),
        CheckConstraint("applied_outcome IS NULL OR applied_outcome IN ('applied', 'quarantine', 'reject', 'case')",
                        name="ck_import_records_applied"),
        Index("ix_import_records_job", "job_id"),
    )


class ConnectorObjectVersion(Base):
    """Letzter uebernommener Stand je (Quelle, Objekt): ``source_version`` fuer
    die Reihenfolge, ``last_etag`` erkennt lokale Korrekturen seither."""

    __tablename__ = "connector_object_versions"

    id = Column(String, primary_key=True)
    tenant_id = Column(String, ForeignKey("tenants.id"), nullable=False)
    source_client_id = Column(String, nullable=False)
    object_type = Column(String, nullable=False)
    external_id = Column(String, nullable=False)
    source_version = Column(Integer, nullable=False)
    last_etag = Column(String, nullable=False)
    updated_at = Column(String, nullable=False)

    __table_args__ = (
        UniqueConstraint("tenant_id", "source_client_id", "object_type", "external_id",
                         name="uq_connector_object_versions"),
    )


class SyncCase(Base):
    """Typisierter Fall statt Fachwirkung (AC-13): z. B. Loeschung im
    Quellsystem. Aufbewahrung, Legal Hold und Betroffenenprozess entscheiden."""

    __tablename__ = "sync_cases"

    id = Column(String, primary_key=True)
    tenant_id = Column(String, ForeignKey("tenants.id"), nullable=False)
    source_client_id = Column(String, nullable=False)
    job_id = Column(String, nullable=False)
    record_id = Column(String, nullable=False)
    object_type = Column(String, nullable=False)
    external_id = Column(String, nullable=False)
    ares_object_id = Column(String)
    case_type = Column(String, nullable=False)
    status = Column(String, nullable=False)
    created_at = Column(String, nullable=False)

    __table_args__ = (
        CheckConstraint("case_type IN ('source_deletion')", name="ck_sync_cases_type"),
        CheckConstraint("status IN ('open', 'closed')", name="ck_sync_cases_status"),
    )


# --- H-226 B8: Worker-Koordination (AC-30) ----------------------------------------

class WorkerLease(Base):
    """Lease je Schema mit Ablauf und monotonem Fencing-Token. Ein Worker, der
    seine Lease verloren hat, darf nichts mehr festschreiben."""

    __tablename__ = "worker_leases"

    name = Column(String, primary_key=True)
    holder = Column(String, nullable=False)
    fencing_token = Column(Integer, nullable=False)
    acquired_at = Column(Integer, nullable=False)
    heartbeat_at = Column(Integer, nullable=False)
    expires_at = Column(Integer, nullable=False)

    __table_args__ = (CheckConstraint("fencing_token >= 1", name="ck_worker_leases_token"),)


class JobExecution(Base):
    """Eindeutige Ausfuehrung eines Worker-Jobs mit dem Fencing-Token, unter
    dem sie lief (Nachweis gegen Doppelausfuehrung)."""

    __tablename__ = "job_executions"

    id = Column(String, primary_key=True)
    job_name = Column(String, nullable=False)
    holder = Column(String, nullable=False)
    fencing_token = Column(Integer, nullable=False)
    started_at = Column(String, nullable=False)
    finished_at = Column(String)
    outcome = Column(String)

    __table_args__ = (
        CheckConstraint("outcome IS NULL OR outcome IN ('ok', 'failed', 'fenced')", name="ck_job_executions_outcome"),
        Index("ix_job_executions_job", "job_name", "started_at"),
    )


# --- H-226 B2c: Register der Schluesselversionen (AC-50/AC-51) --------------------

class KekKeyVersion(Base):
    """Freigegebene Schluesselversion eines Schluesselproviders mit Pruefumschlag.

    Bei der Registrierung verpackt der Provider einen Zufallswert;
    gespeichert werden nur der Umschlag und der SHA-256 des Werts. Vor jeder
    Verwendung im Serverbetrieb muss der Provider den Umschlag wieder oeffnen --
    ein untergeschobenes HSM ohne den echten Schluessel kann das nicht und
    erhaelt nie einen Klartext-Schluessel. Zeilen sind unveraenderlich und werden
    nicht geloescht (Nachweis der Schluesseladministration). Jede Zeile ist an
    genau einen freigegebenen Vier-Augen-Antrag (``kek_version_register``)
    gebunden; ``requested_by``/``approved_by`` sind dessen Benutzer-IDs."""

    __tablename__ = "kek_key_versions"

    id = Column(String, primary_key=True)
    provider_identity = Column(String, nullable=False)
    version = Column(String, nullable=False)
    check_envelope = Column(Text, nullable=False)
    check_digest = Column(String, nullable=False)
    request_id = Column(String, ForeignKey("dual_control_requests.id"), nullable=False, unique=True)
    requested_by = Column(String, nullable=False)
    approved_by = Column(String, nullable=False)
    created_at = Column(String, nullable=False)

    __table_args__ = (
        UniqueConstraint("provider_identity", "version", name="uq_kek_key_versions_version"),
        CheckConstraint("requested_by <> approved_by", name="ck_kek_key_versions_four_eyes"),
        CheckConstraint("length(requested_by) > 0 AND length(approved_by) > 0", name="ck_kek_key_versions_persons"),
    )


for _ddl in _append_only_triggers(KekKeyVersion.__tablename__):
    event.listen(KekKeyVersion.__table__, "after_create", DDL(_ddl).execute_if(dialect="sqlite"))

# --- H-226 B9: SIEM-Export (AC-53/AC-54) -------------------------------------------

class SiemExportState(Base):
    """Position des Exports je Ziel (``id`` = SHA-256 der Zieladresse): letzte
    Nummer der Auditkette, deren Empfang das Ziel bestaetigt hat. Keine Inhalte."""

    __tablename__ = "siem_export_state"

    id = Column(String, primary_key=True)
    last_sequence = Column(Integer, nullable=False)
    last_hash = Column(String, nullable=False)
    consecutive_failures = Column(Integer, nullable=False)
    last_error = Column(String)
    last_success_at = Column(String)
    updated_at = Column(String, nullable=False)

    __table_args__ = (CheckConstraint("last_sequence >= 0", name="ck_siem_export_state_sequence"),)


class ErasureJournalOperation(Base):
    """C-H276-03: Operation-ID einer Loeschung, in derselben Transaktion wie die
    Loeschung geschrieben. Der Abgleich des Loeschjournals entscheidet daran,
    ob eine Absicht festgeschrieben wurde. Keine Personendaten."""

    __tablename__ = "erasure_journal_operations"

    op_id = Column(String, primary_key=True)
    kind = Column(String, nullable=False)
    created_at = Column(String, nullable=False)


SQLITE_DUAL_CONTROL_TRIGGERS = (
    "CREATE TRIGGER IF NOT EXISTS trg_dual_control_requests_final BEFORE UPDATE ON dual_control_requests "
    "FOR EACH ROW WHEN OLD.status <> 'pending' OR "
    + " OR ".join(f"NEW.{column} IS NOT OLD.{column}" for column in DUAL_CONTROL_FIXED_COLUMNS)
    + " BEGIN SELECT RAISE(ABORT, 'dual_control_requests: decisions are final'); END",
    "CREATE TRIGGER IF NOT EXISTS trg_dual_control_requests_no_delete BEFORE DELETE ON dual_control_requests "
    "FOR EACH ROW BEGIN SELECT RAISE(ABORT, 'dual_control_requests: rows are evidence'); END",
)

for _ddl in SQLITE_DUAL_CONTROL_TRIGGERS:
    event.listen(DualControlRequest.__table__, "after_create", DDL(_ddl).execute_if(dialect="sqlite"))
