"""H-226 B5a (Integrationskernel): Fremdzuordnung und Idempotenz.

* ``external_references``: Fremd-ID eines Integrationsclients -> Ares-Objekt,
  immer im Mandanten und je Quelle (``source_client_id``). Eine Fremd-ID wird
  nie mandanten- oder quellenuebergreifend aufgeloest (AC-14). Zeilen sind
  unveraenderlich und werden nicht geloescht (Korrekturen folgen mit den
  Importjobs in B6).
* ``api_idempotency_records``: Ergebnis eines Schreibbefehls je (Mandant,
  Client, Idempotency-Key), gebunden an Methode, Pfad und Body-Hash (AC-10);
  wird in derselben Transaktion wie die Fachwirkung geschrieben.
"""
from __future__ import annotations

from sqlalchemy import DDL, Column, ForeignKey, Index, Integer, String, Text, UniqueConstraint, event

from database import Base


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
