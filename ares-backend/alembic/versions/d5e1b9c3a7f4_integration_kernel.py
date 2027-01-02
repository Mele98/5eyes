"""Integrationskernel: Fremdzuordnung und Idempotenz (H-226 B5a).

* ``external_references``: (Mandant, Quelle, Objekttyp, Fremd-ID) und
  (Mandant, Quelle, Objekttyp, Ares-ID) eindeutig; unveraenderlich, kein
  DELETE (PG-Funktion bzw. SQLite-Trigger, gleich im Modell). RLS ueber den
  Migrator (tenant_id).
* ``api_idempotency_records``: Ergebnis je (Mandant, Client, Key), RLS ueber
  den Migrator.

Revision ID: d5e1b9c3a7f4
Revises: a3f9c1e7b5d2
Create Date: 2026-12-07
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "d5e1b9c3a7f4"
down_revision: Union[str, Sequence[str], None] = "a3f9c1e7b5d2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SQLITE_TRIGGERS = (
    "CREATE TRIGGER IF NOT EXISTS trg_external_references_immutable "
    "BEFORE UPDATE ON external_references FOR EACH ROW "
    "BEGIN SELECT RAISE(ABORT, 'external_references: rows are immutable'); END",
    "CREATE TRIGGER IF NOT EXISTS trg_external_references_no_delete "
    "BEFORE DELETE ON external_references FOR EACH ROW "
    "BEGIN SELECT RAISE(ABORT, 'external_references: rows are evidence'); END",
)

PG_FUNCTION = """
CREATE OR REPLACE FUNCTION external_references_guard() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'external_references: rows are evidence';
    END IF;
    RAISE EXCEPTION 'external_references: rows are immutable';
END;
$$ LANGUAGE plpgsql
"""


def upgrade() -> None:
    op.create_table(
        "external_references",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("tenant_id", sa.String(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("source_client_id", sa.String(), nullable=False),
        sa.Column("object_type", sa.String(), nullable=False),
        sa.Column("external_id", sa.String(), nullable=False),
        sa.Column("ares_object_id", sa.String(), nullable=False),
        sa.Column("created_at", sa.String(), nullable=False),
        sa.Column("created_by", sa.String(), nullable=False),
        sa.UniqueConstraint("tenant_id", "source_client_id", "object_type", "external_id",
                            name="uq_external_references_external"),
        sa.UniqueConstraint("tenant_id", "source_client_id", "object_type", "ares_object_id",
                            name="uq_external_references_ares"),
    )
    op.create_index("ix_external_references_ares", "external_references",
                    ["tenant_id", "object_type", "ares_object_id"])
    op.create_table(
        "api_idempotency_records",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("tenant_id", sa.String(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("source_client_id", sa.String(), nullable=False),
        sa.Column("idempotency_key", sa.String(), nullable=False),
        sa.Column("method", sa.String(), nullable=False),
        sa.Column("path", sa.String(), nullable=False),
        sa.Column("body_sha256", sa.String(), nullable=False),
        sa.Column("status_code", sa.Integer(), nullable=False),
        sa.Column("response_body", sa.Text(), nullable=False),
        sa.Column("created_at", sa.Integer(), nullable=False),
        sa.Column("expires_at", sa.Integer(), nullable=False),
        sa.UniqueConstraint("tenant_id", "source_client_id", "idempotency_key", name="uq_api_idempotency_key"),
    )
    op.create_index("ix_api_idempotency_records_expires", "api_idempotency_records", ["expires_at"])
    if op.get_context().dialect.name == "postgresql":
        op.execute(PG_FUNCTION)
        op.execute("CREATE TRIGGER trg_external_references_guard BEFORE UPDATE OR DELETE ON external_references "
                   "FOR EACH ROW EXECUTE FUNCTION external_references_guard()")
    else:
        for statement in SQLITE_TRIGGERS:
            op.execute(statement)


def downgrade() -> None:
    if op.get_context().dialect.name == "postgresql":
        op.execute("DROP TRIGGER IF EXISTS trg_external_references_guard ON external_references")
        op.execute("DROP FUNCTION IF EXISTS external_references_guard()")
    op.drop_index("ix_api_idempotency_records_expires", table_name="api_idempotency_records")
    op.drop_table("api_idempotency_records")
    op.drop_index("ix_external_references_ares", table_name="external_references")
    op.drop_table("external_references")
