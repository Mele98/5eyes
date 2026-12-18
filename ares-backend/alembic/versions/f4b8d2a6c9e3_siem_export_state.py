"""Position des SIEM-Exports je Ziel (H-226 B9, AC-53/AC-54).

``siem_export_state``: bis zu welcher Nummer der Auditkette das Ziel den Empfang
bestaetigt hat. Systemtabelle ohne Mandantenbezug und ohne Inhalte.

Revision ID: f4b8d2a6c9e3
Revises: 0160355f4282
Create Date: 2026-12-10
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "f4b8d2a6c9e3"
down_revision: Union[str, Sequence[str], None] = "0160355f4282"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "siem_export_state",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("last_sequence", sa.Integer(), nullable=False),
        sa.Column("last_hash", sa.String(), nullable=False),
        sa.Column("consecutive_failures", sa.Integer(), nullable=False),
        sa.Column("last_error", sa.String()),
        sa.Column("last_success_at", sa.String()),
        sa.Column("updated_at", sa.String(), nullable=False),
        sa.CheckConstraint("last_sequence >= 0", name="ck_siem_export_state_sequence"),
    )


def downgrade() -> None:
    op.drop_table("siem_export_state")
