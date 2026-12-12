"""Ereignisse an Systeme des Instituts: Outbox, Abonnements, Zustellung (H-226 B7).

* ``event_outbox``: Ereignis aus der Fachauditkette, nur opake Referenzen;
  unveraenderlich, kein DELETE.
* ``event_subscriptions``: Zustellziel je Integrationsclient (Vier-Augen-CHECK).
* ``event_deliveries``: Zustellstand je (Ereignis, Abonnement), eindeutig.
* ``event_delivery_attempts``: Zustell-Audit je Versuch; unveraenderlich.

RLS ueber den Migrator (tenant_id).

Revision ID: e4a7c1f9b3d6
Revises: b2d8f4a6c1e3
Create Date: 2026-12-08
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "e4a7c1f9b3d6"
down_revision: Union[str, Sequence[str], None] = "b2d8f4a6c1e3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

APPEND_ONLY = ("event_outbox", "event_delivery_attempts")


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
        "event_outbox",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("tenant_id", sa.String(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("event_type", sa.String(), nullable=False),
        sa.Column("object_type", sa.String(), nullable=False),
        sa.Column("object_id", sa.String(), nullable=False),
        sa.Column("audit_entry_id", sa.String(), nullable=False),
        sa.Column("audit_hash", sa.String(), nullable=False),
        sa.Column("created_at", sa.String(), nullable=False),
    )
    op.create_index("ix_event_outbox_tenant_created", "event_outbox", ["tenant_id", "created_at"])
    op.create_table(
        "event_subscriptions",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("tenant_id", sa.String(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("source_client_id", sa.String(), nullable=False),
        sa.Column("target_url", sa.String(), nullable=False),
        sa.Column("event_types", sa.Text(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("consecutive_failures", sa.Integer(), nullable=False),
        sa.Column("disabled_reason", sa.String()),
        sa.Column("requested_by", sa.String(), nullable=False),
        sa.Column("approved_by", sa.String(), nullable=False),
        sa.Column("created_at", sa.String(), nullable=False),
        sa.Column("updated_at", sa.String(), nullable=False),
        sa.CheckConstraint("status IN ('active', 'disabled')", name="ck_event_subscriptions_status"),
        sa.CheckConstraint("requested_by <> approved_by", name="ck_event_subscriptions_four_eyes"),
        sa.CheckConstraint("consecutive_failures >= 0", name="ck_event_subscriptions_failures"),
    )
    op.create_table(
        "event_deliveries",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("tenant_id", sa.String(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("event_id", sa.String(), nullable=False),
        sa.Column("subscription_id", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("next_attempt_at", sa.Integer(), nullable=False),
        sa.Column("delivered_at", sa.String()),
        sa.Column("created_at", sa.String(), nullable=False),
        sa.UniqueConstraint("event_id", "subscription_id", name="uq_event_deliveries_event_subscription"),
        sa.CheckConstraint("status IN ('pending', 'delivered', 'dead')", name="ck_event_deliveries_status"),
        sa.CheckConstraint("attempts >= 0", name="ck_event_deliveries_attempts"),
    )
    op.create_index("ix_event_deliveries_due", "event_deliveries", ["status", "next_attempt_at"])
    op.create_table(
        "event_delivery_attempts",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("tenant_id", sa.String(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("delivery_id", sa.String(), nullable=False),
        sa.Column("event_id", sa.String(), nullable=False),
        sa.Column("attempt_no", sa.Integer(), nullable=False),
        sa.Column("target_host", sa.String(), nullable=False),
        sa.Column("status_code", sa.Integer()),
        sa.Column("outcome", sa.String(), nullable=False),
        sa.Column("error_class", sa.String()),
        sa.Column("attempted_at", sa.String(), nullable=False),
        sa.CheckConstraint("outcome IN ('delivered', 'retry', 'dead', 'refused')", name="ck_event_attempts_outcome"),
    )
    op.create_index("ix_event_delivery_attempts_delivery", "event_delivery_attempts", ["delivery_id"])
    postgres = op.get_context().dialect.name == "postgresql"
    for table in APPEND_ONLY:
        if postgres:
            op.execute(_pg_function(table))
            op.execute(f"CREATE TRIGGER trg_{table}_guard BEFORE UPDATE OR DELETE ON {table} "
                       f"FOR EACH ROW EXECUTE FUNCTION {table}_guard()")
        else:
            for statement in _sqlite_triggers(table):
                op.execute(statement)


def downgrade() -> None:
    if op.get_context().dialect.name == "postgresql":
        for table in APPEND_ONLY:
            op.execute(f"DROP TRIGGER IF EXISTS trg_{table}_guard ON {table}")
            op.execute(f"DROP FUNCTION IF EXISTS {table}_guard()")
    op.drop_index("ix_event_delivery_attempts_delivery", table_name="event_delivery_attempts")
    op.drop_table("event_delivery_attempts")
    op.drop_index("ix_event_deliveries_due", table_name="event_deliveries")
    op.drop_table("event_deliveries")
    op.drop_table("event_subscriptions")
    op.drop_index("ix_event_outbox_tenant_created", table_name="event_outbox")
    op.drop_table("event_outbox")
