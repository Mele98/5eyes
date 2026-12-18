"""Register der Schluesselversionen mit Pruefumschlag (H-226 B2c, AC-50/AC-51).

* ``kek_key_versions``: je Provider-Identitaet und Version ein Pruefumschlag
  (Zufallswert, vom Provider verpackt) und dessen SHA-256; jede Zeile an genau
  einen freigegebenen Vier-Augen-Antrag gebunden (``request_id``), Vier-Augen-CHECK.

Systemtabelle ohne Mandantenbezug; unveraenderlich, kein DELETE (PG-Funktion
bzw. SQLite-Trigger, gleich im Modell). Unter PostgreSQL registriert nur der
Schema-Owner (Migrator); Web und Worker lesen.

Revision ID: 0160355f4282
Revises: c8e2f6a4b9d3
Create Date: 2026-12-09
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0160355f4282"
down_revision: Union[str, Sequence[str], None] = "c8e2f6a4b9d3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "kek_key_versions"

# Registrieren darf nur der Schema-Owner (Migrator bzw. Betreiber-CLI ueber die
# Migrator-Verbindung); Web und Worker lesen nur (ihre allgemeinen DML-Rechte
# reichen dafuer nicht). Zeilen sind unveraenderlich.
_PG_FUNCTION = f"""
CREATE OR REPLACE FUNCTION {TABLE}_guard() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF current_user <> (SELECT pg_catalog.pg_get_userbyid(nspowner) FROM pg_catalog.pg_namespace
                            WHERE nspname = TG_TABLE_SCHEMA) THEN
            RAISE EXCEPTION '{TABLE}: only the schema owner registers key versions';
        END IF;
        RETURN NEW;
    END IF;
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION '{TABLE}: rows are evidence';
    END IF;
    RAISE EXCEPTION '{TABLE}: rows are immutable';
END;
$$ LANGUAGE plpgsql
"""


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("provider_identity", sa.String(), nullable=False),
        sa.Column("version", sa.String(), nullable=False),
        sa.Column("check_envelope", sa.Text(), nullable=False),
        sa.Column("check_digest", sa.String(), nullable=False),
        sa.Column("request_id", sa.String(), sa.ForeignKey("dual_control_requests.id"), nullable=False,
                  unique=True),
        sa.Column("requested_by", sa.String(), nullable=False),
        sa.Column("approved_by", sa.String(), nullable=False),
        sa.Column("created_at", sa.String(), nullable=False),
        sa.UniqueConstraint("provider_identity", "version", name="uq_kek_key_versions_version"),
        sa.CheckConstraint("requested_by <> approved_by", name="ck_kek_key_versions_four_eyes"),
        sa.CheckConstraint("length(requested_by) > 0 AND length(approved_by) > 0",
                           name="ck_kek_key_versions_persons"),
    )
    if op.get_context().dialect.name == "postgresql":
        op.execute(_PG_FUNCTION)
        op.execute(f"CREATE TRIGGER trg_{TABLE}_guard BEFORE INSERT OR UPDATE OR DELETE ON {TABLE} "
                   f"FOR EACH ROW EXECUTE FUNCTION {TABLE}_guard()")
    else:
        op.execute(f"CREATE TRIGGER IF NOT EXISTS trg_{TABLE}_immutable BEFORE UPDATE ON {TABLE} FOR EACH ROW "
                   f"BEGIN SELECT RAISE(ABORT, '{TABLE}: rows are immutable'); END")
        op.execute(f"CREATE TRIGGER IF NOT EXISTS trg_{TABLE}_no_delete BEFORE DELETE ON {TABLE} FOR EACH ROW "
                   f"BEGIN SELECT RAISE(ABORT, '{TABLE}: rows are evidence'); END")


def downgrade() -> None:
    if op.get_context().dialect.name == "postgresql":
        op.execute(f"DROP TRIGGER IF EXISTS trg_{TABLE}_guard ON {TABLE}")
        op.execute(f"DROP FUNCTION IF EXISTS {TABLE}_guard()")
    op.drop_table(TABLE)
