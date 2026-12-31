"""Machine Principals der Integrationsclients (H-226 B4a, ADR-016 E3/E5/E17).

* ``machine_clients``: registrierter Integrationsclient mit festem Mandanten
  (einzige Quelle des Mandanten), Scopes, Status, Widerrufsgrenze und
  optionalen DPoP-Schluessel-Fingerabdruecken. Antrag und Freigabe durch zwei
  Personen (CHECK). Unveraenderlich: ``id``, ``client_id``, ``tenant_id``;
  ``revoked`` ist endgueltig; ``tokens_valid_after`` sinkt nie; kein DELETE.
* ``machine_dpop_proofs``: Hash verbrauchter DPoP-Nachweise (Wiederholungs-
  schutz ueber alle Replikate), ohne Personendaten.

RLS ENABLE + FORCE und die strikte Policy fuer ``machine_clients`` folgen beim
Migrator ueber ``ensure_postgres_rls_policies`` (Tabellen mit tenant_id).
Gleiche Trigger wie ``models/machine_auth.py`` (SQLite create_all).

Revision ID: c4b8e2a6d1f9
Revises: f1e7c3a9b5d4
Create Date: 2026-12-06
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "c4b8e2a6d1f9"
down_revision: Union[str, Sequence[str], None] = "f1e7c3a9b5d4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


SQLITE_TRIGGERS = (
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

PG_FUNCTION = """
CREATE OR REPLACE FUNCTION machine_clients_guard() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'machine_clients: rows are evidence';
    END IF;
    IF NEW.id IS DISTINCT FROM OLD.id OR NEW.client_id IS DISTINCT FROM OLD.client_id
       OR NEW.tenant_id IS DISTINCT FROM OLD.tenant_id
       OR (OLD.status = 'revoked' AND NEW.status IS DISTINCT FROM 'revoked')
       OR NEW.tokens_valid_after < OLD.tokens_valid_after THEN
        RAISE EXCEPTION 'machine_clients: identity immutable, revocation final';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql
"""

PG_TRIGGER = (
    "CREATE TRIGGER trg_machine_clients_guard BEFORE UPDATE OR DELETE ON machine_clients "
    "FOR EACH ROW EXECUTE FUNCTION machine_clients_guard()"
)


def upgrade() -> None:
    op.create_table(
        "machine_clients",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("tenant_id", sa.String(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("client_id", sa.String(), nullable=False, unique=True),
        sa.Column("display_name", sa.String(), nullable=False),
        sa.Column("scopes", sa.Text(), nullable=False),
        sa.Column("status", sa.String(), nullable=False, server_default="active"),
        sa.Column("tokens_valid_after", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("dpop_jkt_pins", sa.Text()),
        sa.Column("requested_by", sa.String(), nullable=False),
        sa.Column("approved_by", sa.String(), nullable=False),
        sa.Column("created_at", sa.String(), nullable=False),
        sa.Column("updated_at", sa.String(), nullable=False),
        sa.CheckConstraint("status IN ('active', 'suspended', 'revoked')", name="ck_machine_clients_status"),
        sa.CheckConstraint("requested_by <> approved_by", name="ck_machine_clients_four_eyes"),
        sa.CheckConstraint("tokens_valid_after >= 0", name="ck_machine_clients_valid_after"),
    )
    op.create_index("ix_machine_clients_tenant", "machine_clients", ["tenant_id"])
    op.create_table(
        "machine_dpop_proofs",
        sa.Column("jti_hash", sa.String(), primary_key=True),
        sa.Column("expires_at", sa.Integer(), nullable=False),
    )
    op.create_index("ix_machine_dpop_proofs_expires", "machine_dpop_proofs", ["expires_at"])
    if op.get_context().dialect.name == "postgresql":
        op.execute(PG_FUNCTION)
        op.execute(PG_TRIGGER)
    else:
        for statement in SQLITE_TRIGGERS:
            op.execute(statement)


def downgrade() -> None:
    if op.get_context().dialect.name == "postgresql":
        op.execute("DROP TRIGGER IF EXISTS trg_machine_clients_guard ON machine_clients")
        op.execute("DROP FUNCTION IF EXISTS machine_clients_guard()")
    op.drop_index("ix_machine_dpop_proofs_expires", table_name="machine_dpop_proofs")
    op.drop_table("machine_dpop_proofs")
    op.drop_index("ix_machine_clients_tenant", table_name="machine_clients")
    op.drop_table("machine_clients")
