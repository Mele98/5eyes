"""Beobachtungsstatus je Kurs und Wechselkurs (w41b, Codex C-H351-04).

``asset_class_price_history`` und ``asset_class_fx_history`` erhalten
``observation``: ``observed`` (Anbieterbalken genau an diesem Tag) oder
``carried`` (fortgeschrieben/gefuellt). Altbestand bleibt NULL (Herkunft
unbekannt); die CHF-Ereignisse E1/E2 verwenden nur ``observed`` und sperren
sonst. Kurswerte bleiben unveraendert. Auf SQLite ergaenzt
``database.ensure_runtime_columns`` die Spalten.

Revision ID: e7b2c9d4a6f1
Revises: d3b9f6a1c8e7
Create Date: 2026-12-29
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "e7b2c9d4a6f1"
down_revision: Union[str, Sequence[str], None] = "d3b9f6a1c8e7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_TABLES = ("asset_class_price_history", "asset_class_fx_history")


def upgrade() -> None:
    for table in _TABLES:
        op.add_column(table, sa.Column("observation", sa.String(), nullable=True))


def downgrade() -> None:
    for table in reversed(_TABLES):
        op.drop_column(table, "observation")
