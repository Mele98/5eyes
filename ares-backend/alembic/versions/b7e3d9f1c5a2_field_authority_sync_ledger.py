"""Feldhoheit und Sync-Ledger der Integrations-API (H-226 B5c).

* ``api_field_authority_events``: Feldhoheit je Integrationsclient als
  Ereignisfolge (grant/revoke), Vier-Augen-CHECK, fortlaufende Sequenz je Feld.
* ``sync_ledger``: Journal jeder Fachwirkung ueber ``/api/v1`` (AC-32).

Beide Tabellen sind unveraenderlich, kein DELETE (PG-Funktion bzw.
SQLite-Trigger, gleich im Modell). RLS ueber den Migrator (tenant_id).

Revision ID: b7e3d9f1c5a2
Revises: d5e1b9c3a7f4
Create Date: 2026-12-07
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "b7e3d9f1c5a2"
down_revision: Union[str, Sequence[str], None] = "d5e1b9c3a7f4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLES = ("api_field_authority_events", "sync_ledger")


def _sqlite_triggers(table: str) -> tuple[str, str]:
    return (
        f"CREATE TRIGGER IF NOT EXISTS trg_{table}_immutable BEFORE UPDATE ON {table} FOR EACH ROW "
        f"BEGIN SELECT RAISE(ABORT, '{table}: rows are immutable'); END",
        f"CREATE TRIGGER IF NOT EXISTS trg_{table}_no_delete BEFORE DELETE ON {table} FOR EACH ROW "
        f"BEGIN SELECT RAISE(ABORT, '{table}: rows are evidence'); END",
    )


def _pg_function(table: str) -> str:
    return f"""
CREATE OR REPLACE FUNCTION {table}_guard() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION '{table}: rows are evidence';
    END IF;
    RAISE EXCEPTION '{table}: rows are immutable';
END;
$$ LANGUAGE plpgsql
"""


def upgrade() -> None:
    op.create_table(
        "api_field_authority_events",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("tenant_id", sa.String(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("source_client_id", sa.String(), nullable=False),
        sa.Column("object_type", sa.String(), nullable=False),
        sa.Column("field", sa.String(), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("requested_by", sa.String(), nullable=False),
        sa.Column("approved_by", sa.String(), nullable=False),
        sa.Column("created_at", sa.String(), nullable=False),
        sa.UniqueConstraint("tenant_id", "source_client_id", "object_type", "field", "sequence",
                            name="uq_api_field_authority_sequence"),
        sa.CheckConstraint("action IN ('grant', 'revoke')", name="ck_api_field_authority_action"),
        sa.CheckConstraint("requested_by <> approved_by", name="ck_api_field_authority_four_eyes"),
        sa.CheckConstraint("sequence >= 1", name="ck_api_field_authority_sequence"),
    )
    op.create_table(
        "sync_ledger",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("tenant_id", sa.String(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("source_client_id", sa.String(), nullable=False),
        sa.Column("object_type", sa.String(), nullable=False),
        sa.Column("ares_object_id", sa.String(), nullable=False),
        sa.Column("operation", sa.String(), nullable=False),
        sa.Column("fields", sa.Text(), nullable=False),
        sa.Column("payload_sha256", sa.String(), nullable=False),
        sa.Column("idempotency_key", sa.String(), nullable=False),
        sa.Column("etag_before", sa.String()),
        sa.Column("etag_after", sa.String(), nullable=False),
        sa.Column("created_at", sa.String(), nullable=False),
        sa.CheckConstraint("operation IN ('reference_create', 'update')", name="ck_sync_ledger_operation"),
    )
    op.create_index("ix_sync_ledger_object", "sync_ledger", ["tenant_id", "object_type", "ares_object_id"])
    postgres = op.get_context().dialect.name == "postgresql"
    for table in TABLES:
        if postgres:
            op.execute(_pg_function(table))
            op.execute(f"CREATE TRIGGER trg_{table}_guard BEFORE UPDATE OR DELETE ON {table} "
                       f"FOR EACH ROW EXECUTE FUNCTION {table}_guard()")
        else:
            for statement in _sqlite_triggers(table):
                op.execute(statement)


def downgrade() -> None:
    if op.get_context().dialect.name == "postgresql":
        for table in TABLES:
            op.execute(f"DROP TRIGGER IF EXISTS trg_{table}_guard ON {table}")
            op.execute(f"DROP FUNCTION IF EXISTS {table}_guard()")
    op.drop_index("ix_sync_ledger_object", table_name="sync_ledger")
    op.drop_table("sync_ledger")
    op.drop_table("api_field_authority_events")
