"""Verteiltes Rate-Limit der Maschinenzugaenge (H-226 B4b, AC-28).

``machine_rate_windows``: Zaehler je Bucket (Client+Route bzw. Mandant) und
Minutenfenster, atomar per ``INSERT ... ON CONFLICT DO UPDATE`` hochgezaehlt
und damit fuer alle Web-Replikate gemeinsam. Keine Personendaten, kein
Mandantenbezug (system_only).

Revision ID: e6d2a8c4f1b7
Revises: c4b8e2a6d1f9
Create Date: 2026-12-06
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "e6d2a8c4f1b7"
down_revision: Union[str, Sequence[str], None] = "c4b8e2a6d1f9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "machine_rate_windows",
        sa.Column("bucket", sa.String(), primary_key=True),
        sa.Column("window_start", sa.Integer(), primary_key=True),
        sa.Column("hits", sa.Integer(), nullable=False),
        sa.CheckConstraint("hits >= 1", name="ck_machine_rate_windows_hits"),
    )
    op.create_index("ix_machine_rate_windows_window", "machine_rate_windows", ["window_start"])


def downgrade() -> None:
    op.drop_index("ix_machine_rate_windows_window", table_name="machine_rate_windows")
    op.drop_table("machine_rate_windows")
