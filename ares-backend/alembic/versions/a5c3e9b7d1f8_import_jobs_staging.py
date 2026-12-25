"""Importauftraege aus Fremdsystemen: Staging, Versionen, Faelle (H-226 B6).

* ``import_jobs`` / ``import_records``: Staging ohne Fachwirkung, Vorschau je
  Satz, Ergebnis der Uebernahme; gestagte Inhalte werden nach Uebernahme bzw.
  Aufbewahrungsfrist geleert.
* ``connector_object_versions``: letzter uebernommener Stand je (Quelle, Objekt).
* ``sync_cases``: typisierte Faelle statt Fachwirkung (Loeschung im Quellsystem).

RLS ueber den Migrator (tenant_id).

Revision ID: a5c3e9b7d1f8
Revises: e4a7c1f9b3d6
Create Date: 2026-12-08
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "a5c3e9b7d1f8"
down_revision: Union[str, Sequence[str], None] = "e4a7c1f9b3d6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "import_jobs",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("tenant_id", sa.String(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("source_client_id", sa.String(), nullable=False),
        sa.Column("object_type", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("record_count", sa.Integer(), nullable=False),
        sa.Column("payload_sha256", sa.String(), nullable=False),
        sa.Column("created_at", sa.String(), nullable=False),
        sa.Column("applied_at", sa.String()),
        sa.Column("purge_after", sa.Integer(), nullable=False),
        sa.CheckConstraint("status IN ('staged', 'applied')", name="ck_import_jobs_status"),
        sa.CheckConstraint("record_count >= 1", name="ck_import_jobs_records"),
    )
    op.create_index("ix_import_jobs_purge", "import_jobs", ["purge_after"])
    op.create_table(
        "import_records",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("tenant_id", sa.String(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("job_id", sa.String(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("external_id", sa.String(), nullable=False),
        sa.Column("operation", sa.String(), nullable=False),
        sa.Column("source_version", sa.Integer(), nullable=False),
        sa.Column("fields_json", sa.Text()),
        sa.Column("planned_outcome", sa.String(), nullable=False),
        sa.Column("planned_reason", sa.String()),
        sa.Column("applied_outcome", sa.String()),
        sa.Column("applied_reason", sa.String()),
        sa.Column("ares_object_id", sa.String()),
        sa.Column("ledger_id", sa.String()),
        sa.UniqueConstraint("job_id", "seq", name="uq_import_records_job_seq"),
        sa.CheckConstraint("operation IN ('upsert', 'delete')", name="ck_import_records_operation"),
        sa.CheckConstraint("planned_outcome IN ('apply', 'quarantine', 'reject', 'case')",
                           name="ck_import_records_planned"),
        sa.CheckConstraint("applied_outcome IS NULL OR applied_outcome IN ('applied', 'quarantine', 'reject', 'case')",
                           name="ck_import_records_applied"),
    )
    op.create_index("ix_import_records_job", "import_records", ["job_id"])
    op.create_table(
        "connector_object_versions",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("tenant_id", sa.String(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("source_client_id", sa.String(), nullable=False),
        sa.Column("object_type", sa.String(), nullable=False),
        sa.Column("external_id", sa.String(), nullable=False),
        sa.Column("source_version", sa.Integer(), nullable=False),
        sa.Column("last_etag", sa.String(), nullable=False),
        sa.Column("updated_at", sa.String(), nullable=False),
        sa.UniqueConstraint("tenant_id", "source_client_id", "object_type", "external_id",
                            name="uq_connector_object_versions"),
    )
    op.create_table(
        "sync_cases",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("tenant_id", sa.String(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("source_client_id", sa.String(), nullable=False),
        sa.Column("job_id", sa.String(), nullable=False),
        sa.Column("record_id", sa.String(), nullable=False),
        sa.Column("object_type", sa.String(), nullable=False),
        sa.Column("external_id", sa.String(), nullable=False),
        sa.Column("ares_object_id", sa.String()),
        sa.Column("case_type", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("created_at", sa.String(), nullable=False),
        sa.CheckConstraint("case_type IN ('source_deletion')", name="ck_sync_cases_type"),
        sa.CheckConstraint("status IN ('open', 'closed')", name="ck_sync_cases_status"),
    )


def downgrade() -> None:
    op.drop_table("sync_cases")
    op.drop_table("connector_object_versions")
    op.drop_index("ix_import_records_job", table_name="import_records")
    op.drop_table("import_records")
    op.drop_index("ix_import_jobs_purge", table_name="import_jobs")
    op.drop_table("import_jobs")
