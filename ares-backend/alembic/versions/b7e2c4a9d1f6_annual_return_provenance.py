"""Waehrung und Renditebasis je Jahresrendite (H-292 BT-12, Grundlage BT-01).

``asset_class_annual_returns`` erhaelt ``return_currency`` (ISO-3) und
``return_basis`` (TR | PR | TR_EST). Altbestand bleibt NULL; die aus der
Quellenangabe eindeutig ableitbaren Werte liefert
``services.market_data.return_provenance.resolve_row_provenance`` beim Lesen
(identisch auf SQLite, dort ergaenzt ``database.ensure_runtime_columns`` die
Spalten). Renditewerte bleiben unveraendert.

Integration: bei der Zusammenfuehrung hinter ``a8c4e1f7d2b9`` (#1087) haengen.

Revision ID: b7e2c4a9d1f6
Revises: a8c4e1f7d2b9
Create Date: 2026-12-21
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "b7e2c4a9d1f6"
down_revision: Union[str, Sequence[str], None] = "a8c4e1f7d2b9"  # Integration: hinter K-26 (#1087)
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("asset_class_annual_returns") as batch:
        batch.add_column(sa.Column("return_currency", sa.String(), nullable=True))
        batch.add_column(sa.Column("return_basis", sa.String(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("asset_class_annual_returns") as batch:
        batch.drop_column("return_basis")
        batch.drop_column("return_currency")
