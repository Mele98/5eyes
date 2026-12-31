"""Handelsplatz und Kalenderversion je Jahresrendite (D1-12, H-334).

``asset_class_annual_returns`` erhaelt ``trading_venue`` (MIC) und
``calendar_version`` (services.trading_calendar.TRADING_CALENDAR_VERSION):
der Jahres-Backfill schreibt nur, wenn Basis- und Endkurs genau auf dem
letzten Handelstag von Vorjahr und Jahr dieses Platzes liegen, und haelt fest,
nach welchem Kalender das belegt wurde. Altbestand und manuell erfasste Werte
bleiben NULL; auf SQLite ergaenzt ``database.ensure_runtime_columns`` die
Spalten. Renditewerte bleiben unveraendert.

Integration int4c (H-349 I-1): haengt hinter ``c4d8e2a6f9b1`` (#1177
Tageskurs-Herkunft, hinter W4-1); im PR setzte sie auf ``a9e4c2f7b316`` auf.
Eine DB, die schon auf ``d3b9f6a1c8e7`` (alte Kette) steht, vor dem Upgrade
auf ``a9e4c2f7b316`` zuruecksetzen oder neu erzeugen (H-345 §8).

Revision ID: d3b9f6a1c8e7
Revises: c4d8e2a6f9b1
Create Date: 2026-12-27
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "d3b9f6a1c8e7"
down_revision: Union[str, Sequence[str], None] = "c4d8e2a6f9b1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_COLUMNS = ("trading_venue", "calendar_version")


def upgrade() -> None:
    # Ohne batch_alter_table: der Tabellen-Neuaufbau unter SQLite verloere den
    # Ausdrucksindex uq_acr_year_class_sub (f1d6b3a8c2e5). ADD/DROP COLUMN
    # direkt (SQLite >= 3.35, PostgreSQL).
    for name in _COLUMNS:
        op.add_column("asset_class_annual_returns", sa.Column(name, sa.String(), nullable=True))


def downgrade() -> None:
    for name in reversed(_COLUMNS):
        op.drop_column("asset_class_annual_returns", name)
