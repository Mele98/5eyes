"""Mindestscore fuer Vermoegensverwaltungsmandate je Firma: ``tenants.min_risk_score_for_mandate_bps``.

PK-17 (H-323 B3 / H-361): die Firma kann wie LB-A eine Schwelle setzen, unter
der ein Vermoegensverwaltungsmandat typisiert abgelehnt wird (409,
RISK_SCORE_BELOW_FIRM_MINIMUM); eine Anlageberatung bleibt moeglich.

Upgrade: INTEGER NULL, kein Default, kein Backfill. NULL = keine Schwelle =
bisheriges Verhalten (Kapitalschutz-Loesung); bestehende Laeufe bleiben
bitgleich. Gleiche DDL wie database.py (SQLite-Laufzeitpatch). Keine neue
Tabelle, keine neue RLS-Policy.

Downgrade: Spalte entfernen.

Revision ID: f2c6a9d4b871
Revises: d3b9f6a1c8e7
Create Date: 2026-12-30
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "f2c6a9d4b871"
down_revision: Union[str, Sequence[str], None] = "d3b9f6a1c8e7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "tenants",
        sa.Column("min_risk_score_for_mandate_bps", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    with op.batch_alter_table("tenants") as batch:
        batch.drop_column("min_risk_score_for_mandate_bps")
