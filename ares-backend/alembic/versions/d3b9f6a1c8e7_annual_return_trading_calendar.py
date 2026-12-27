"""Handelsplatz und Kalenderversion je Jahresrendite (D1-12, H-334).

``asset_class_annual_returns`` erhaelt ``trading_venue`` (MIC) und
``calendar_version`` (services.trading_calendar.TRADING_CALENDAR_VERSION):
der Jahres-Backfill schreibt nur, wenn Basis- und Endkurs genau auf dem
letzten Handelstag von Vorjahr und Jahr dieses Platzes liegen, und haelt fest,
nach welchem Kalender das belegt wurde. Altbestand und manuell erfasste Werte
bleiben NULL; auf SQLite ergaenzt ``database.ensure_runtime_columns`` die
Spalten. Renditewerte bleiben unveraendert.

Integration: bei der Zusammenfuehrung mit #1177 hinter ``c4d8e2a6f9b1``
(Tageskurs-Herkunft) haengen; beide setzen auf ``a9e4c2f7b316`` auf.

Revision ID: d3b9f6a1c8e7
Revises: a9e4c2f7b316
Create Date: 2026-12-27
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "d3b9f6a1c8e7"
down_revision: Union[str, Sequence[str], None] = "a9e4c2f7b316"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("asset_class_annual_returns") as batch:
        batch.add_column(sa.Column("trading_venue", sa.String(), nullable=True))
        batch.add_column(sa.Column("calendar_version", sa.String(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("asset_class_annual_returns") as batch:
        batch.drop_column("calendar_version")
        batch.drop_column("trading_venue")
