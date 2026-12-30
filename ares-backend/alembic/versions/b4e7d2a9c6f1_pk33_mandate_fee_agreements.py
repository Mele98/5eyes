"""PK-33 (H-361, 30.12.): Gebuehrenvereinbarung je Mandat.

Neue Tabelle ``mandate_fee_agreements`` (models/mandates.py): die mit dem
Kunden vereinbarten Konditionen als Rechengrundlage (kein Vertrag), je Mandat
versioniert, Vier-Augen-Freigabe, Pruefwert ueber den kanonischen Inhalt.

* Unveraenderlich nach der Freigabe: UPDATE nur solange ``pending_approval``
  und nie an Inhaltsspalten; kein DELETE (Trigger, gleiche Regel wie der
  SQLite-Trigger in models/mandates.py).
* Mandant aus dem Mandat: INSERT-Guard ``mandate_evidence_tenant_from_mandate``
  (aus b8d4f2a6c9e1, wie ``mandate_report_note_versions``).
* PostgreSQL-RLS strikt: ENABLE + FORCE, Policy ``tenant_isolation`` wie
  ``services/postgres_rls.py::rls_policy_sql`` (hier eingefroren).

Integration (int4d): auf #1176 ist ``e8f1c5a9d3b6`` der einzige Kopf. Auf der
Integration gilt die Kette #1190 e7b2 -> #1176 e8f1 -> #1184 f2a6; dort wird
``down_revision`` dieser Revision auf den dann letzten Kopf (f2a6c9e4b8d1)
gesetzt ([INT]-down_revision), damit es genau einen Kopf gibt.

Revision ID: b4e7d2a9c6f1
Revises: e8f1c5a9d3b6
Create Date: 2026-12-30
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import context, op


revision: str = "b4e7d2a9c6f1"
down_revision: Union[str, Sequence[str], None] = "e8f1c5a9d3b6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "mandate_fee_agreements"
PG_GUARD_FUNCTION = "mandate_evidence_tenant_from_mandate"  # aus b8d4f2a6c9e1
IMMUTABLE_ERROR = f"{TABLE} is immutable"
# Eingefroren (= models.mandates.MANDATE_FEE_AGREEMENT_IMMUTABLE_COLUMNS, Test).
IMMUTABLE_COLUMNS = (
    "id", "content_sha256", "tenant_id", "mandate_id", "client_id", "version", "supersedes_id",
    "valid_from", "valid_until", "fee_model_json", "vat_treatment", "billing_frequency",
    "evidence_kind", "evidence_date", "evidence_reference", "evidence_document_sha256",
    "created_by", "created_at",
)
_TENANT = "NULLIF(current_setting('app.tenant_id', true), '')"
_BYPASS = "current_setting('app.rls_bypass', true) = 'on'"
_WRITE = f"(tenant_id::text = {_TENANT} OR {_BYPASS})"


def _dialect() -> str:
    if context.is_offline_mode():
        return context.get_context().dialect.name
    return op.get_bind().dialect.name


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("tenant_id", sa.String(), nullable=False),
        sa.Column("mandate_id", sa.String(), nullable=False),
        sa.Column("client_id", sa.String(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("supersedes_id", sa.String(), nullable=True),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("valid_from", sa.String(), nullable=False),
        sa.Column("valid_until", sa.String(), nullable=True),
        sa.Column("fee_model_json", sa.String(), nullable=False),
        sa.Column("vat_treatment", sa.String(), nullable=False),
        sa.Column("billing_frequency", sa.String(), nullable=False),
        sa.Column("evidence_kind", sa.String(), nullable=False),
        sa.Column("evidence_date", sa.String(), nullable=False),
        sa.Column("evidence_reference", sa.String(), nullable=False),
        sa.Column("evidence_document_sha256", sa.String(), nullable=True),
        sa.Column("content_sha256", sa.String(64), nullable=False),
        sa.Column("created_by", sa.String(), nullable=False),
        sa.Column("created_at", sa.String(), nullable=False),
        sa.Column("decided_by", sa.String(), nullable=True),
        sa.Column("decided_at", sa.String(), nullable=True),
        sa.Column("decision_reason", sa.String(), nullable=True),
        sa.CheckConstraint("version > 0", name="ck_mandate_fee_agreements_version"),
        sa.CheckConstraint("status IN ('pending_approval','approved','rejected','withdrawn')",
                           name="ck_mandate_fee_agreements_status"),
        sa.CheckConstraint("vat_treatment IN ('plus_vat','no_vat')", name="ck_mandate_fee_agreements_vat"),
        sa.CheckConstraint("billing_frequency IN ('monthly','quarterly','semiannual','annual')",
                           name="ck_mandate_fee_agreements_frequency"),
        sa.CheckConstraint("evidence_kind IN ('signed_agreement','meeting_minutes')",
                           name="ck_mandate_fee_agreements_evidence"),
        sa.CheckConstraint("valid_until IS NULL OR valid_until >= valid_from",
                           name="ck_mandate_fee_agreements_validity"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
        sa.ForeignKeyConstraint(["mandate_id"], ["mandates.id"]),
        sa.ForeignKeyConstraint(["client_id"], ["clients.id"]),
        sa.ForeignKeyConstraint(["supersedes_id"], [f"{TABLE}.id"]),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"]),
        sa.ForeignKeyConstraint(["decided_by"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("mandate_id", "version", name="uq_mandate_fee_agreements_version"),
    )
    op.create_index(f"ix_{TABLE}_tenant_id", TABLE, ["tenant_id"])
    op.create_index(f"ix_{TABLE}_mandate_id", TABLE, ["mandate_id"])

    dialect = _dialect()
    changed = " OR ".join(f"NEW.{c} IS DISTINCT FROM OLD.{c}" for c in IMMUTABLE_COLUMNS)
    if dialect == "sqlite":
        changed_sqlite = " OR ".join(f"NEW.{c} IS NOT OLD.{c}" for c in IMMUTABLE_COLUMNS)
        op.execute(
            f"CREATE TRIGGER IF NOT EXISTS trg_{TABLE}_immutable BEFORE UPDATE ON {TABLE} FOR EACH ROW "
            f"WHEN OLD.status <> 'pending_approval' OR {changed_sqlite} "
            f"BEGIN SELECT RAISE(ABORT, '{IMMUTABLE_ERROR}'); END"
        )
        op.execute(
            f"CREATE TRIGGER IF NOT EXISTS trg_{TABLE}_no_delete BEFORE DELETE ON {TABLE} FOR EACH ROW "
            f"BEGIN SELECT RAISE(ABORT, '{IMMUTABLE_ERROR}'); END"
        )
    elif dialect == "postgresql":
        op.execute(
            f"CREATE OR REPLACE FUNCTION {TABLE}_immutable() RETURNS trigger AS $$\n"
            "BEGIN\n"
            "    IF TG_OP = 'DELETE' OR OLD.status <> 'pending_approval' OR " + changed + " THEN\n"
            f"        RAISE EXCEPTION '{IMMUTABLE_ERROR}';\n"
            "    END IF;\n"
            "    RETURN NEW;\n"
            "END;\n"
            "$$ LANGUAGE plpgsql"
        )
        op.execute(
            f"CREATE TRIGGER trg_{TABLE}_immutable BEFORE UPDATE OR DELETE ON {TABLE} "
            f"FOR EACH ROW EXECUTE FUNCTION {TABLE}_immutable()"
        )
        op.execute(
            f"CREATE TRIGGER trg_{TABLE}_tenant_guard BEFORE INSERT ON {TABLE} "
            f"FOR EACH ROW EXECUTE FUNCTION {PG_GUARD_FUNCTION}()"
        )
        op.execute(f'ALTER TABLE "{TABLE}" ENABLE ROW LEVEL SECURITY')
        op.execute(f'ALTER TABLE "{TABLE}" FORCE ROW LEVEL SECURITY')
        op.execute(f'DROP POLICY IF EXISTS tenant_isolation ON "{TABLE}"')
        op.execute(f'CREATE POLICY tenant_isolation ON "{TABLE}" USING ({_WRITE}) WITH CHECK ({_WRITE})')


def downgrade() -> None:
    # Fail-closed wie L2c: erfasste Vereinbarungen sind Nachweise und werden
    # nicht still vernichtet.
    if not context.is_offline_mode():
        count = op.get_bind().execute(sa.text(f"SELECT count(*) FROM {TABLE}")).scalar()
        if count:
            raise RuntimeError(
                f"PK-33 Downgrade abgelehnt (fail-closed): {count} Gebührenvereinbarung(en) erfasst. "
                "Datenbank aus Sicherung wiederherstellen statt zurueckzumigrieren."
            )
    dialect = _dialect()
    if dialect == "postgresql":
        op.execute(f"DROP TRIGGER IF EXISTS trg_{TABLE}_tenant_guard ON {TABLE}")
        op.execute(f"DROP TRIGGER IF EXISTS trg_{TABLE}_immutable ON {TABLE}")
        op.execute(f"DROP FUNCTION IF EXISTS {TABLE}_immutable()")
    elif dialect == "sqlite":
        op.execute(f"DROP TRIGGER IF EXISTS trg_{TABLE}_immutable")
        op.execute(f"DROP TRIGGER IF EXISTS trg_{TABLE}_no_delete")
    op.drop_index(f"ix_{TABLE}_mandate_id", table_name=TABLE)
    op.drop_index(f"ix_{TABLE}_tenant_id", table_name=TABLE)
    op.drop_table(TABLE)
