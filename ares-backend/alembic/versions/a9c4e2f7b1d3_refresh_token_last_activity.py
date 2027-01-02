"""refresh_tokens.last_activity_at: serverseitige Leerlaufgrenze (C-H225-03).

Die 30-Minuten-Leerlaufgrenze galt nur in der Oberflaeche. Die Spalte haelt
die letzte Benutzeraktivitaet der Sitzung (Refresh-Familie); geprueft und
fortgeschrieben in services/session_revocation.py. NULL = seit Ausstellung keine
fortgeschriebene Aktivitaet (created_at gilt). Additiv, ohne Backfill.

Revision ID: a9c4e2f7b1d3
Revises: b5e2c9d4a7f1
Create Date: 2026-12-05
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "a9c4e2f7b1d3"
down_revision: Union[str, Sequence[str], None] = "b5e2c9d4a7f1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("refresh_tokens", sa.Column("last_activity_at", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("refresh_tokens", "last_activity_at")
