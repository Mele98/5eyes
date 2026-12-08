"""Feldhoheit und Sync-Ledger der Integrations-API (H-226 B5c).

* ``dual_control_requests`` (C-H260-01): Vier-Augen-Antraege als zwei
  getrennte, angemeldete Handlungen; Antragsdaten fest, Status wechselt genau
  einmal von ``pending`` (PG-Funktion bzw. SQLite-Trigger), keine Loeschung.
* ``api_field_authority_events``: Feldhoheit je Integrationsclient als
  Ereignisfolge (grant/revoke), fortlaufende Sequenz je Feld, jede Zeile an
  genau einen freigegebenen Antrag gebunden (``request_id``).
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
FIXED = ("id", "tenant_id", "action", "subject_ref", "payload", "payload_sha256", "requested_by_user_id",
         "requested_person", "requested_at", "expires_at")
DECISION_CHECK = (
    "(status = 'pending' AND decided_by_user_id IS NULL AND decided_person IS NULL AND decided_at IS NULL) OR "
    "(status <> 'pending' AND decided_by_user_id IS NOT NULL AND decided_person IS NOT NULL "
    "AND decided_at IS NOT NULL)"
)
FOUR_EYES_CHECK = (
    "status <> 'approved' OR (decided_by_user_id <> requested_by_user_id AND decided_person <> requested_person)"
)
SQLITE_DUAL_CONTROL = (
    "CREATE TRIGGER IF NOT EXISTS trg_dual_control_requests_final BEFORE UPDATE ON dual_control_requests "
    "FOR EACH ROW WHEN OLD.status <> 'pending' OR "
    + " OR ".join(f"NEW.{column} IS NOT OLD.{column}" for column in FIXED)
    + " BEGIN SELECT RAISE(ABORT, 'dual_control_requests: decisions are final'); END",
    "CREATE TRIGGER IF NOT EXISTS trg_dual_control_requests_no_delete BEFORE DELETE ON dual_control_requests "
    "FOR EACH ROW BEGIN SELECT RAISE(ABORT, 'dual_control_requests: rows are evidence'); END",
)
PG_DUAL_CONTROL = """
CREATE OR REPLACE FUNCTION dual_control_requests_guard() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'dual_control_requests: rows are evidence';
    END IF;
    IF OLD.status <> 'pending' OR """ + " OR ".join(f"NEW.{c} IS DISTINCT FROM OLD.{c}" for c in FIXED) + """ THEN
        RAISE EXCEPTION 'dual_control_requests: decisions are final';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql
"""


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
        "dual_control_requests",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("tenant_id", sa.String(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("subject_ref", sa.String(), nullable=False),
        sa.Column("payload", sa.Text(), nullable=False),
        sa.Column("payload_sha256", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("requested_by_user_id", sa.String(), nullable=False),
        sa.Column("requested_person", sa.String(), nullable=False),
        sa.Column("requested_at", sa.String(), nullable=False),
        sa.Column("expires_at", sa.Integer(), nullable=False),
        sa.Column("decided_by_user_id", sa.String()),
        sa.Column("decided_person", sa.String()),
        sa.Column("decided_at", sa.String()),
        sa.CheckConstraint("status IN ('pending', 'approved', 'rejected')", name="ck_dual_control_status"),
        sa.CheckConstraint(DECISION_CHECK, name="ck_dual_control_decision"),
        sa.CheckConstraint(FOUR_EYES_CHECK, name="ck_dual_control_four_eyes"),
        sa.CheckConstraint("length(requested_person) > 0 AND length(requested_by_user_id) > 0",
                           name="ck_dual_control_requester"),
    )
    op.create_index("ix_dual_control_requests_status", "dual_control_requests", ["tenant_id", "status"])
    op.create_table(
        "api_field_authority_events",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("tenant_id", sa.String(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("source_client_id", sa.String(), nullable=False),
        sa.Column("object_type", sa.String(), nullable=False),
        sa.Column("field", sa.String(), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("request_id", sa.String(), sa.ForeignKey("dual_control_requests.id"), nullable=False,
                  unique=True),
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
    if postgres:
        op.execute(PG_DUAL_CONTROL)
        op.execute("CREATE TRIGGER trg_dual_control_requests_guard BEFORE UPDATE OR DELETE ON "
                   "dual_control_requests FOR EACH ROW EXECUTE FUNCTION dual_control_requests_guard()")
    else:
        for statement in SQLITE_DUAL_CONTROL:
            op.execute(statement)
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
        op.execute("DROP TRIGGER IF EXISTS trg_dual_control_requests_guard ON dual_control_requests")
        op.execute("DROP FUNCTION IF EXISTS dual_control_requests_guard()")
    op.drop_index("ix_sync_ledger_object", table_name="sync_ledger")
    op.drop_table("sync_ledger")
    op.drop_table("api_field_authority_events")
    op.drop_index("ix_dual_control_requests_status", table_name="dual_control_requests")
    op.drop_table("dual_control_requests")
