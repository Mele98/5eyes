"""Worker-Koordination: Lease mit Ablauf und Fencing-Token, Job-Ausfuehrungen (H-226 B8, AC-30).

* ``worker_leases``: eine Zeile je Schema; das Token steigt bei jeder Uebernahme.
* ``job_executions``: eindeutige Ausfuehrung je Worker-Job mit dem Token.
* ``erasure_journal_operations``: Operation-ID je Loeschung (C-H276-03), in
  derselben Transaktion wie die Loeschung; Grundlage des Journal-Abgleichs.

Systemtabellen ohne Mandantenbezug.

Revision ID: c8e2f6a4b9d3
Revises: a5c3e9b7d1f8
Create Date: 2026-12-08
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "c8e2f6a4b9d3"
down_revision: Union[str, Sequence[str], None] = "a5c3e9b7d1f8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "worker_leases",
        sa.Column("name", sa.String(), primary_key=True),
        sa.Column("holder", sa.String(), nullable=False),
        sa.Column("fencing_token", sa.Integer(), nullable=False),
        sa.Column("acquired_at", sa.Integer(), nullable=False),
        sa.Column("heartbeat_at", sa.Integer(), nullable=False),
        sa.Column("expires_at", sa.Integer(), nullable=False),
        sa.CheckConstraint("fencing_token >= 1", name="ck_worker_leases_token"),
    )
    op.create_table(
        "job_executions",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("job_name", sa.String(), nullable=False),
        sa.Column("holder", sa.String(), nullable=False),
        sa.Column("fencing_token", sa.Integer(), nullable=False),
        sa.Column("started_at", sa.String(), nullable=False),
        sa.Column("finished_at", sa.String()),
        sa.Column("outcome", sa.String()),
        sa.CheckConstraint("outcome IS NULL OR outcome IN ('ok', 'failed', 'fenced')",
                           name="ck_job_executions_outcome"),
    )
    op.create_index("ix_job_executions_job", "job_executions", ["job_name", "started_at"])
    op.create_table(
        "erasure_journal_operations",
        sa.Column("op_id", sa.String(), primary_key=True),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("created_at", sa.String(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("erasure_journal_operations")
    op.drop_index("ix_job_executions_job", table_name="job_executions")
    op.drop_table("job_executions")
    op.drop_table("worker_leases")
