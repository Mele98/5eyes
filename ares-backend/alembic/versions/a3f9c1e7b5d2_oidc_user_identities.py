"""Unternehmens-Login: Identitaetsverknuepfung und Anmeldevorgaenge (H-226 B3a).

* ``user_identities``: (issuer, subject) eindeutig; user_id/tenant_id/issuer/
  subject unveraenderlich (PG-Funktion bzw. SQLite-Trigger, gleich im Modell).
  RLS ueber den Migrator (tenant_id).
* ``oidc_login_states``: kurzlebige Anmeldevorgaenge und einmalige Login-Codes
  (nur Hashes), system_only.

Revision ID: a3f9c1e7b5d2
Revises: e6d2a8c4f1b7
Create Date: 2026-12-07
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "a3f9c1e7b5d2"
down_revision: Union[str, Sequence[str], None] = "e6d2a8c4f1b7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SQLITE_TRIGGER = (
    "CREATE TRIGGER IF NOT EXISTS trg_user_identities_immutable "
    "BEFORE UPDATE ON user_identities FOR EACH ROW "
    "WHEN NEW.id IS NOT OLD.id OR NEW.user_id IS NOT OLD.user_id OR NEW.tenant_id IS NOT OLD.tenant_id "
    "OR NEW.issuer IS NOT OLD.issuer OR NEW.subject IS NOT OLD.subject "
    "BEGIN SELECT RAISE(ABORT, 'user_identities: link is immutable'); END"
)

PG_FUNCTION = """
CREATE OR REPLACE FUNCTION user_identities_immutable() RETURNS trigger AS $$
BEGIN
    IF NEW.id IS DISTINCT FROM OLD.id OR NEW.user_id IS DISTINCT FROM OLD.user_id
       OR NEW.tenant_id IS DISTINCT FROM OLD.tenant_id OR NEW.issuer IS DISTINCT FROM OLD.issuer
       OR NEW.subject IS DISTINCT FROM OLD.subject THEN
        RAISE EXCEPTION 'user_identities: link is immutable';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql
"""


def upgrade() -> None:
    op.create_table(
        "user_identities",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("tenant_id", sa.String(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("issuer", sa.String(), nullable=False),
        sa.Column("subject", sa.String(), nullable=False),
        sa.Column("created_at", sa.String(), nullable=False),
        sa.Column("last_login_at", sa.String()),
        sa.UniqueConstraint("issuer", "subject", name="uq_user_identities_issuer_subject"),
    )
    op.create_index("ix_user_identities_user", "user_identities", ["user_id"])
    op.create_table(
        "oidc_login_states",
        sa.Column("state_hash", sa.String(), primary_key=True),
        sa.Column("nonce", sa.String(), nullable=False),
        sa.Column("code_verifier", sa.String(), nullable=False),
        sa.Column("expires_at", sa.Integer(), nullable=False),
        sa.Column("consumed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("login_code_hash", sa.String(), unique=True),
        sa.Column("login_code_expires_at", sa.Integer()),
        sa.Column("user_id", sa.String()),
    )
    op.create_index("ix_oidc_login_states_expires", "oidc_login_states", ["expires_at"])
    if op.get_context().dialect.name == "postgresql":
        op.execute(PG_FUNCTION)
        op.execute("CREATE TRIGGER trg_user_identities_immutable BEFORE UPDATE ON user_identities "
                   "FOR EACH ROW EXECUTE FUNCTION user_identities_immutable()")
    else:
        op.execute(SQLITE_TRIGGER)


def downgrade() -> None:
    if op.get_context().dialect.name == "postgresql":
        op.execute("DROP TRIGGER IF EXISTS trg_user_identities_immutable ON user_identities")
        op.execute("DROP FUNCTION IF EXISTS user_identities_immutable()")
    op.drop_index("ix_oidc_login_states_expires", table_name="oidc_login_states")
    op.drop_table("oidc_login_states")
    op.drop_index("ix_user_identities_user", table_name="user_identities")
    op.drop_table("user_identities")
