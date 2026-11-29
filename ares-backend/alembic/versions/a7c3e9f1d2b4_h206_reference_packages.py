"""H-206 S1/S2: Referenzpakete der Risikoparameter und Vier-Augen-Freigabe.

Revision ID: a7c3e9f1d2b4
Revises: 4b8e2d6f1a9c
Create Date: 2026-11-28
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "a7c3e9f1d2b4"
down_revision: Union[str, Sequence[str], None] = "4b8e2d6f1a9c"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_STATUS = "status IN ('DRAFT','SUBMITTED','RELEASED','REJECTED','REVOKED','SUPERSEDED')"
_HASH = "length(content_sha256) = 64 AND ltrim(content_sha256, '0123456789abcdef') = ''"
_FOUR_EYES = (
    "status NOT IN ('RELEASED','SUPERSEDED','REVOKED') OR (released_by IS NOT NULL "
    "AND released_at IS NOT NULL AND released_by <> prepared_by)"
)
_REVOCATION = (
    "status <> 'REVOKED' OR (revoked_by IS NOT NULL AND revoked_at IS NOT NULL "
    "AND revocation_reason IS NOT NULL AND length(trim(revocation_reason)) >= 10)"
)
_REJECTION = (
    "status <> 'REJECTED' OR (rejected_by IS NOT NULL AND rejected_at IS NOT NULL "
    "AND rejection_reason IS NOT NULL AND length(trim(rejection_reason)) >= 10)"
)
_DECISIONS = "decision IN ('IMPORT','SUBMIT','APPROVE','REJECT','REVOKE','SUPERSEDE')"
# H-208 (C-H207-03): textgleich mit database.py::REFERENCE_PACKAGE_STATE_CHECK (Test).
_STATE_FIELDS = "(status = 'DRAFT' AND submitted_by IS NULL AND submitted_at IS NULL AND released_by IS NULL AND released_at IS NULL AND materialized_policy_id IS NULL AND rejected_by IS NULL AND rejected_at IS NULL AND rejection_reason IS NULL AND revoked_by IS NULL AND revoked_at IS NULL AND revocation_reason IS NULL AND superseded_at IS NULL AND superseded_by_id IS NULL) OR (status = 'SUBMITTED' AND submitted_by IS NOT NULL AND submitted_at IS NOT NULL AND released_by IS NULL AND released_at IS NULL AND materialized_policy_id IS NULL AND rejected_by IS NULL AND rejected_at IS NULL AND rejection_reason IS NULL AND revoked_by IS NULL AND revoked_at IS NULL AND revocation_reason IS NULL AND superseded_at IS NULL AND superseded_by_id IS NULL) OR (status = 'RELEASED' AND submitted_by IS NOT NULL AND submitted_at IS NOT NULL AND released_by IS NOT NULL AND released_at IS NOT NULL AND materialized_policy_id IS NOT NULL AND rejected_by IS NULL AND rejected_at IS NULL AND rejection_reason IS NULL AND revoked_by IS NULL AND revoked_at IS NULL AND revocation_reason IS NULL AND superseded_at IS NULL AND superseded_by_id IS NULL) OR (status = 'SUPERSEDED' AND submitted_by IS NOT NULL AND submitted_at IS NOT NULL AND released_by IS NOT NULL AND released_at IS NOT NULL AND materialized_policy_id IS NOT NULL AND superseded_at IS NOT NULL AND superseded_by_id IS NOT NULL AND rejected_by IS NULL AND rejected_at IS NULL AND rejection_reason IS NULL AND revoked_by IS NULL AND revoked_at IS NULL AND revocation_reason IS NULL) OR (status = 'REVOKED' AND submitted_by IS NOT NULL AND submitted_at IS NOT NULL AND released_by IS NOT NULL AND released_at IS NOT NULL AND materialized_policy_id IS NOT NULL AND revoked_by IS NOT NULL AND revoked_at IS NOT NULL AND revocation_reason IS NOT NULL AND rejected_by IS NULL AND rejected_at IS NULL AND rejection_reason IS NULL AND (superseded_at IS NULL) = (superseded_by_id IS NULL)) OR (status = 'REJECTED' AND rejected_by IS NOT NULL AND rejected_at IS NOT NULL AND rejection_reason IS NOT NULL AND released_by IS NULL AND released_at IS NULL AND materialized_policy_id IS NULL AND revoked_by IS NULL AND revoked_at IS NULL AND revocation_reason IS NULL AND superseded_at IS NULL AND superseded_by_id IS NULL AND (submitted_by IS NULL) = (submitted_at IS NULL))"

# Textgleich mit database.py::REFERENCE_PACKAGE_SQLITE_TRIGGERS (Test sichert das).
_SQLITE_TRIGGERS: tuple[str, ...] = (
    "CREATE TRIGGER IF NOT EXISTS trg_reference_package_decisions_no_update BEFORE UPDATE ON reference_package_decisions FOR EACH ROW BEGIN SELECT RAISE(ABORT, 'reference_package_decisions is immutable'); END",
    "CREATE TRIGGER IF NOT EXISTS trg_reference_package_decisions_no_delete BEFORE DELETE ON reference_package_decisions FOR EACH ROW BEGIN SELECT RAISE(ABORT, 'reference_package_decisions is immutable'); END",
    "CREATE TRIGGER IF NOT EXISTS trg_reference_packages_content_immutable BEFORE UPDATE OF id, package_id, package_version, format_version, canonical_payload_json, content_sha256, source_filename, prepared_by, prepared_at, created_at ON reference_packages FOR EACH ROW BEGIN SELECT RAISE(ABORT, 'reference_packages: Inhalt ist unveraenderlich'); END",
    "CREATE TRIGGER IF NOT EXISTS trg_reference_packages_status_forward BEFORE UPDATE OF status ON reference_packages FOR EACH ROW WHEN NOT (NEW.status = OLD.status OR (OLD.status = 'DRAFT' AND NEW.status IN ('SUBMITTED','REJECTED')) OR (OLD.status = 'SUBMITTED' AND NEW.status IN ('RELEASED','REJECTED')) OR (OLD.status = 'RELEASED' AND NEW.status IN ('SUPERSEDED','REVOKED')) OR (OLD.status = 'SUPERSEDED' AND NEW.status = 'REVOKED')) BEGIN SELECT RAISE(ABORT, 'reference_packages: unzulaessiger Statusuebergang'); END",
    "CREATE TRIGGER IF NOT EXISTS trg_reference_packages_decision_fields_final BEFORE UPDATE ON reference_packages FOR EACH ROW WHEN (OLD.submitted_at IS NOT NULL AND (NEW.submitted_at IS NOT OLD.submitted_at OR NEW.submitted_by IS NOT OLD.submitted_by)) OR (OLD.released_at IS NOT NULL AND (NEW.released_at IS NOT OLD.released_at OR NEW.released_by IS NOT OLD.released_by OR NEW.materialized_policy_id IS NOT OLD.materialized_policy_id)) OR (OLD.rejected_at IS NOT NULL AND (NEW.rejected_at IS NOT OLD.rejected_at OR NEW.rejected_by IS NOT OLD.rejected_by OR NEW.rejection_reason IS NOT OLD.rejection_reason)) OR (OLD.revoked_at IS NOT NULL AND (NEW.revoked_at IS NOT OLD.revoked_at OR NEW.revoked_by IS NOT OLD.revoked_by OR NEW.revocation_reason IS NOT OLD.revocation_reason)) OR (OLD.superseded_at IS NOT NULL AND (NEW.superseded_at IS NOT OLD.superseded_at OR NEW.superseded_by_id IS NOT OLD.superseded_by_id)) BEGIN SELECT RAISE(ABORT, 'reference_packages: Entscheidungsangaben sind unveraenderlich'); END",
    "CREATE TRIGGER IF NOT EXISTS trg_reference_packages_no_delete BEFORE DELETE ON reference_packages FOR EACH ROW WHEN OLD.status <> 'DRAFT' BEGIN SELECT RAISE(ABORT, 'reference_packages: nur Entwuerfe duerfen entfernt werden'); END",
    "CREATE TRIGGER IF NOT EXISTS trg_reference_packages_decision_transition BEFORE UPDATE ON reference_packages FOR EACH ROW WHEN ((NEW.submitted_by IS NOT OLD.submitted_by OR NEW.submitted_at IS NOT OLD.submitted_at) AND NOT (NEW.status = 'SUBMITTED' AND OLD.status = 'DRAFT')) OR ((NEW.released_by IS NOT OLD.released_by OR NEW.released_at IS NOT OLD.released_at OR NEW.materialized_policy_id IS NOT OLD.materialized_policy_id) AND NOT (NEW.status = 'RELEASED' AND OLD.status = 'SUBMITTED')) OR ((NEW.rejected_by IS NOT OLD.rejected_by OR NEW.rejected_at IS NOT OLD.rejected_at OR NEW.rejection_reason IS NOT OLD.rejection_reason) AND NOT (NEW.status = 'REJECTED' AND OLD.status IN ('DRAFT','SUBMITTED'))) OR ((NEW.revoked_by IS NOT OLD.revoked_by OR NEW.revoked_at IS NOT OLD.revoked_at OR NEW.revocation_reason IS NOT OLD.revocation_reason) AND NOT (NEW.status = 'REVOKED' AND OLD.status IN ('RELEASED','SUPERSEDED'))) OR ((NEW.superseded_at IS NOT OLD.superseded_at OR NEW.superseded_by_id IS NOT OLD.superseded_by_id) AND NOT (NEW.status = 'SUPERSEDED' AND OLD.status = 'RELEASED')) BEGIN SELECT RAISE(ABORT, 'reference_packages: Entscheidungsangaben nur mit passendem Statusuebergang'); END",
    "CREATE TRIGGER IF NOT EXISTS trg_reference_packages_four_eyes_person BEFORE UPDATE ON reference_packages FOR EACH ROW WHEN NEW.status = 'RELEASED' AND OLD.status <> 'RELEASED' AND (NEW.released_by IN (NEW.prepared_by, NEW.submitted_by) OR EXISTS (SELECT 1 FROM users a JOIN users b ON b.id IN (NEW.prepared_by, NEW.submitted_by) WHERE a.id = NEW.released_by AND coalesce(CASE WHEN instr(lower(trim(a.email)),'@') = 0 THEN lower(trim(a.email)) WHEN instr(substr(lower(trim(a.email)),1,instr(lower(trim(a.email)),'@')-1),'+') > 0 THEN substr(lower(trim(a.email)),1,instr(lower(trim(a.email)),'+')-1) || substr(lower(trim(a.email)),instr(lower(trim(a.email)),'@')) ELSE lower(trim(a.email)) END,'') <> '' AND coalesce(CASE WHEN instr(lower(trim(a.email)),'@') = 0 THEN lower(trim(a.email)) WHEN instr(substr(lower(trim(a.email)),1,instr(lower(trim(a.email)),'@')-1),'+') > 0 THEN substr(lower(trim(a.email)),1,instr(lower(trim(a.email)),'+')-1) || substr(lower(trim(a.email)),instr(lower(trim(a.email)),'@')) ELSE lower(trim(a.email)) END,'') = coalesce(CASE WHEN instr(lower(trim(b.email)),'@') = 0 THEN lower(trim(b.email)) WHEN instr(substr(lower(trim(b.email)),1,instr(lower(trim(b.email)),'@')-1),'+') > 0 THEN substr(lower(trim(b.email)),1,instr(lower(trim(b.email)),'+')-1) || substr(lower(trim(b.email)),instr(lower(trim(b.email)),'@')) ELSE lower(trim(b.email)) END,''))) BEGIN SELECT RAISE(ABORT, 'reference_packages: Vier-Augen-Prinzip (dieselbe Person)'); END",
    "CREATE TRIGGER IF NOT EXISTS trg_reference_packages_insert_draft BEFORE INSERT ON reference_packages FOR EACH ROW WHEN NEW.status <> 'DRAFT' BEGIN SELECT RAISE(ABORT, 'reference_packages: neue Pakete nur als Entwurf'); END",
)


def upgrade() -> None:
    # C-H207-02: unveraenderliche Policy-Linie (leer fuer Bestandszeilen; eine
    # leere Linie ist nie IC-freigegeben, ein Kindentwurf erhaelt eine neue).
    op.add_column("optimizer_policies", sa.Column("policy_line_id", sa.String(), nullable=True))
    op.create_table(
        "reference_packages",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("package_id", sa.String(), nullable=False),
        sa.Column("package_version", sa.Integer(), nullable=False),
        sa.Column("format_version", sa.String(), nullable=False),
        sa.Column("canonical_payload_json", sa.String(), nullable=False),
        sa.Column("content_sha256", sa.String(64), nullable=False),
        sa.Column("source_filename", sa.String()),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("prepared_by", sa.String(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("prepared_at", sa.String(), nullable=False),
        sa.Column("submitted_by", sa.String(), sa.ForeignKey("users.id")),
        sa.Column("submitted_at", sa.String()),
        sa.Column("released_by", sa.String(), sa.ForeignKey("users.id")),
        sa.Column("released_at", sa.String()),
        sa.Column("rejected_by", sa.String(), sa.ForeignKey("users.id")),
        sa.Column("rejected_at", sa.String()),
        sa.Column("rejection_reason", sa.String()),
        sa.Column("revoked_by", sa.String(), sa.ForeignKey("users.id")),
        sa.Column("revoked_at", sa.String()),
        sa.Column("revocation_reason", sa.String()),
        sa.Column("superseded_at", sa.String()),
        sa.Column("superseded_by_id", sa.String(), sa.ForeignKey("reference_packages.id")),
        sa.Column("materialized_policy_id", sa.String(), sa.ForeignKey("optimizer_policies.id")),
        sa.Column("created_at", sa.String(), nullable=False),
        sa.Column("updated_at", sa.String(), nullable=False),
        sa.UniqueConstraint("package_id", "package_version", name="uq_reference_packages_id_version"),
        sa.UniqueConstraint("content_sha256", name="uq_reference_packages_content_sha256"),
        sa.CheckConstraint(_STATUS, name="ck_reference_packages_status"),
        sa.CheckConstraint(_HASH, name="ck_reference_packages_hash_hex"),
        sa.CheckConstraint(_FOUR_EYES, name="ck_reference_packages_four_eyes"),
        sa.CheckConstraint(_REVOCATION, name="ck_reference_packages_revocation"),
        sa.CheckConstraint(_REJECTION, name="ck_reference_packages_rejection"),
        sa.CheckConstraint(_STATE_FIELDS, name="ck_reference_packages_state_fields"),
    )
    op.create_index(
        "ux_reference_packages_one_released", "reference_packages", ["package_id"], unique=True,
        sqlite_where=sa.text("status = 'RELEASED'"), postgresql_where=sa.text("status = 'RELEASED'"),
    )
    op.create_table(
        "reference_package_decisions",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("package_row_id", sa.String(), sa.ForeignKey("reference_packages.id"), nullable=False),
        sa.Column("decision", sa.String(), nullable=False),
        sa.Column("actor_id", sa.String(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("actor_role_snapshot", sa.String(), nullable=False),
        sa.Column("decided_at", sa.String(), nullable=False),
        sa.Column("reason", sa.String()),
        sa.Column("package_hash", sa.String(64), nullable=False),
        sa.Column("previous_event_hash", sa.String(64)),
        sa.Column("event_hash", sa.String(64), nullable=False),
        sa.UniqueConstraint("seq", name="uq_reference_package_decisions_seq"),
        sa.UniqueConstraint("event_hash", name="uq_reference_package_decisions_event_hash"),
        sa.CheckConstraint(_DECISIONS, name="ck_reference_package_decisions_kind"),
    )

    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        for statement in _SQLITE_TRIGGERS:
            op.execute(statement)
    elif bind.dialect.name == "postgresql":
        _install_postgres_guards()


def _install_postgres_guards() -> None:
    op.execute("""
    CREATE FUNCTION reference_package_decisions_immutable() RETURNS trigger AS $$
    BEGIN RAISE EXCEPTION 'reference_package_decisions is immutable'; END;
    $$ LANGUAGE plpgsql
    """)
    op.execute(
        "CREATE TRIGGER trg_reference_package_decisions_immutable BEFORE UPDATE OR DELETE "
        "ON reference_package_decisions FOR EACH ROW EXECUTE FUNCTION reference_package_decisions_immutable()"
    )
    op.execute("""
    CREATE FUNCTION reference_packages_email_identity(raw text) RETURNS text AS $$
      SELECT CASE WHEN e IS NULL OR e = '' THEN ''
                  WHEN position('@' in e) = 0 THEN e
                  ELSE split_part(split_part(e, '@', 1), '+', 1) || '@' || substr(e, position('@' in e) + 1) END
      FROM (SELECT lower(btrim(raw)) AS e) AS s
    $$ LANGUAGE sql IMMUTABLE
    """)
    op.execute("""
    CREATE FUNCTION reference_packages_guard() RETURNS trigger AS $$
    BEGIN
      IF TG_OP = 'INSERT' THEN
        IF NEW.status <> 'DRAFT' THEN
          RAISE EXCEPTION 'reference_packages: neue Pakete nur als Entwurf';
        END IF;
        RETURN NEW;
      END IF;
      IF TG_OP = 'DELETE' THEN
        IF OLD.status <> 'DRAFT' THEN
          RAISE EXCEPTION 'reference_packages: nur Entwuerfe duerfen entfernt werden';
        END IF;
        RETURN OLD;
      END IF;
      IF NEW.id IS DISTINCT FROM OLD.id OR NEW.package_id IS DISTINCT FROM OLD.package_id
         OR NEW.package_version IS DISTINCT FROM OLD.package_version
         OR NEW.format_version IS DISTINCT FROM OLD.format_version
         OR NEW.canonical_payload_json IS DISTINCT FROM OLD.canonical_payload_json
         OR NEW.content_sha256 IS DISTINCT FROM OLD.content_sha256
         OR NEW.source_filename IS DISTINCT FROM OLD.source_filename
         OR NEW.prepared_by IS DISTINCT FROM OLD.prepared_by
         OR NEW.prepared_at IS DISTINCT FROM OLD.prepared_at
         OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
        RAISE EXCEPTION 'reference_packages: Inhalt ist unveraenderlich';
      END IF;
      IF NOT (NEW.status = OLD.status
         OR (OLD.status = 'DRAFT' AND NEW.status IN ('SUBMITTED','REJECTED'))
         OR (OLD.status = 'SUBMITTED' AND NEW.status IN ('RELEASED','REJECTED'))
         OR (OLD.status = 'RELEASED' AND NEW.status IN ('SUPERSEDED','REVOKED'))
         OR (OLD.status = 'SUPERSEDED' AND NEW.status = 'REVOKED')) THEN
        RAISE EXCEPTION 'reference_packages: unzulaessiger Statusuebergang';
      END IF;
      IF (OLD.submitted_at IS NOT NULL AND (NEW.submitted_at IS DISTINCT FROM OLD.submitted_at
            OR NEW.submitted_by IS DISTINCT FROM OLD.submitted_by))
         OR (OLD.released_at IS NOT NULL AND (NEW.released_at IS DISTINCT FROM OLD.released_at
            OR NEW.released_by IS DISTINCT FROM OLD.released_by
            OR NEW.materialized_policy_id IS DISTINCT FROM OLD.materialized_policy_id))
         OR (OLD.rejected_at IS NOT NULL AND (NEW.rejected_at IS DISTINCT FROM OLD.rejected_at
            OR NEW.rejected_by IS DISTINCT FROM OLD.rejected_by
            OR NEW.rejection_reason IS DISTINCT FROM OLD.rejection_reason))
         OR (OLD.revoked_at IS NOT NULL AND (NEW.revoked_at IS DISTINCT FROM OLD.revoked_at
            OR NEW.revoked_by IS DISTINCT FROM OLD.revoked_by
            OR NEW.revocation_reason IS DISTINCT FROM OLD.revocation_reason))
         OR (OLD.superseded_at IS NOT NULL AND (NEW.superseded_at IS DISTINCT FROM OLD.superseded_at
            OR NEW.superseded_by_id IS DISTINCT FROM OLD.superseded_by_id)) THEN
        RAISE EXCEPTION 'reference_packages: Entscheidungsangaben sind unveraenderlich';
      END IF;
      IF ((NEW.submitted_by IS DISTINCT FROM OLD.submitted_by OR NEW.submitted_at IS DISTINCT FROM OLD.submitted_at) AND NOT (NEW.status = 'SUBMITTED' AND OLD.status = 'DRAFT'))
         OR ((NEW.released_by IS DISTINCT FROM OLD.released_by OR NEW.released_at IS DISTINCT FROM OLD.released_at OR NEW.materialized_policy_id IS DISTINCT FROM OLD.materialized_policy_id) AND NOT (NEW.status = 'RELEASED' AND OLD.status = 'SUBMITTED'))
         OR ((NEW.rejected_by IS DISTINCT FROM OLD.rejected_by OR NEW.rejected_at IS DISTINCT FROM OLD.rejected_at OR NEW.rejection_reason IS DISTINCT FROM OLD.rejection_reason) AND NOT (NEW.status = 'REJECTED' AND OLD.status IN ('DRAFT','SUBMITTED')))
         OR ((NEW.revoked_by IS DISTINCT FROM OLD.revoked_by OR NEW.revoked_at IS DISTINCT FROM OLD.revoked_at OR NEW.revocation_reason IS DISTINCT FROM OLD.revocation_reason) AND NOT (NEW.status = 'REVOKED' AND OLD.status IN ('RELEASED','SUPERSEDED')))
         OR ((NEW.superseded_at IS DISTINCT FROM OLD.superseded_at OR NEW.superseded_by_id IS DISTINCT FROM OLD.superseded_by_id) AND NOT (NEW.status = 'SUPERSEDED' AND OLD.status = 'RELEASED')) THEN
        RAISE EXCEPTION 'reference_packages: Entscheidungsangaben nur mit passendem Statusuebergang';
      END IF;
      IF NEW.status = 'RELEASED' AND OLD.status <> 'RELEASED'
         AND (NEW.released_by IN (NEW.prepared_by, NEW.submitted_by) OR EXISTS (
           SELECT 1 FROM users a JOIN users b ON b.id IN (NEW.prepared_by, NEW.submitted_by)
           WHERE a.id = NEW.released_by AND reference_packages_email_identity(a.email) <> ''
             AND reference_packages_email_identity(a.email) = reference_packages_email_identity(b.email))) THEN
        RAISE EXCEPTION 'reference_packages: Vier-Augen-Prinzip (dieselbe Person)';
      END IF;
      RETURN NEW;
    END; $$ LANGUAGE plpgsql
    """)
    op.execute(
        "CREATE TRIGGER trg_reference_packages_guard BEFORE INSERT OR UPDATE OR DELETE "
        "ON reference_packages FOR EACH ROW EXECUTE FUNCTION reference_packages_guard()"
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("DROP FUNCTION IF EXISTS reference_package_decisions_immutable() CASCADE")
        op.execute("DROP FUNCTION IF EXISTS reference_packages_guard() CASCADE")
        op.execute("DROP FUNCTION IF EXISTS reference_packages_email_identity(text)")
    op.drop_table("reference_package_decisions")
    op.drop_index("ux_reference_packages_one_released", table_name="reference_packages")
    op.drop_table("reference_packages")
    with op.batch_alter_table("optimizer_policies") as batch:
        batch.drop_column("policy_line_id")
