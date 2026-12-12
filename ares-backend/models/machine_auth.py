"""H-226 B4a (ADR-016 E3/E5): Machine Principals der Integrationsclients.

Ein Integrationsclient (CRM oder Kernsystem eines Instituts) ist nie ein
Benutzer und traegt nie eine H-180-Rolle. Er ist hier registriert:

* ``machine_clients``: ``client_id`` des Autorisierungsservers des Instituts,
  **fester Mandant** (die einzige Quelle des Mandanten, AC-02), erlaubte
  Ressourcen-Scopes, Status und Widerrufsgrenze. Private Schluessel liegen nie
  in Ares; optional sind die Fingerabdruecke (RFC 7638) der zugelassenen
  DPoP-Schluessel festgelegt.
* ``machine_dpop_proofs``: gesehene DPoP-Nachweise (nur Hash der ``jti``) fuer
  den Wiederholungsschutz ueber alle Web-Replikate; keine Personendaten.

Datenbankseitig gesperrt (SQLite-Trigger hier, PostgreSQL in der Migration
``c4b8e2a6d1f9``): ``client_id``/``tenant_id`` sind unveraenderlich, ein
widerrufener Client bleibt widerrufen, die Widerrufsgrenze sinkt nie, und
Zeilen werden nie geloescht (Nachweis).
"""
from __future__ import annotations

from sqlalchemy import DDL, CheckConstraint, Column, ForeignKey, Index, Integer, String, Text, event

from database import Base

MACHINE_CLIENT_STATUSES = ("active", "suspended", "revoked")


class MachineClient(Base):
    __tablename__ = "machine_clients"

    id = Column(String, primary_key=True)
    tenant_id = Column(String, ForeignKey("tenants.id"), nullable=False)
    client_id = Column(String, nullable=False, unique=True)
    display_name = Column(String, nullable=False)
    # JSON-Liste, sortiert, nur Werte aus services.machine_auth.MACHINE_SCOPES.
    scopes = Column(Text, nullable=False)
    status = Column(String, nullable=False, default="active")
    # Tokens mit iat < tokens_valid_after (Unix-Sekunden) gelten als widerrufen.
    tokens_valid_after = Column(Integer, nullable=False, default=0)
    # Optional: JSON-Liste zugelassener DPoP-Schluessel-Fingerabdruecke (RFC 7638).
    dpop_jkt_pins = Column(Text)
    requested_by = Column(String, nullable=False)
    approved_by = Column(String, nullable=False)
    created_at = Column(String, nullable=False)
    updated_at = Column(String, nullable=False)

    __table_args__ = (
        CheckConstraint("status IN ('active', 'suspended', 'revoked')", name="ck_machine_clients_status"),
        CheckConstraint("requested_by <> approved_by", name="ck_machine_clients_four_eyes"),
        CheckConstraint("tokens_valid_after >= 0", name="ck_machine_clients_valid_after"),
        Index("ix_machine_clients_tenant", "tenant_id"),
    )


class MachineDpopProof(Base):
    __tablename__ = "machine_dpop_proofs"

    jti_hash = Column(String, primary_key=True)
    expires_at = Column(Integer, nullable=False)

    __table_args__ = (Index("ix_machine_dpop_proofs_expires", "expires_at"),)


class MachineRateWindow(Base):
    """H-226 B4b (AC-28): Zaehler je Bucket und Minutenfenster, gemeinsam fuer
    alle Web-Replikate (atomares Upsert). Keine Personendaten."""

    __tablename__ = "machine_rate_windows"

    bucket = Column(String, primary_key=True)
    window_start = Column(Integer, primary_key=True)
    hits = Column(Integer, nullable=False)

    __table_args__ = (
        CheckConstraint("hits >= 1", name="ck_machine_rate_windows_hits"),
        Index("ix_machine_rate_windows_window", "window_start"),
    )


SQLITE_MACHINE_CLIENT_TRIGGERS = (
    "CREATE TRIGGER IF NOT EXISTS trg_machine_clients_guard "
    "BEFORE UPDATE ON machine_clients FOR EACH ROW "
    "WHEN NEW.id IS NOT OLD.id OR NEW.client_id IS NOT OLD.client_id "
    "OR NEW.tenant_id IS NOT OLD.tenant_id "
    "OR (OLD.status = 'revoked' AND NEW.status IS NOT 'revoked') "
    "OR NEW.tokens_valid_after < OLD.tokens_valid_after "
    "BEGIN SELECT RAISE(ABORT, 'machine_clients: identity immutable, revocation final'); END",
    "CREATE TRIGGER IF NOT EXISTS trg_machine_clients_no_delete "
    "BEFORE DELETE ON machine_clients FOR EACH ROW "
    "BEGIN SELECT RAISE(ABORT, 'machine_clients: rows are evidence'); END",
)

for _ddl in SQLITE_MACHINE_CLIENT_TRIGGERS:
    event.listen(MachineClient.__table__, "after_create", DDL(_ddl).execute_if(dialect="sqlite"))
