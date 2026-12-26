"""Planungsstandard der Lebensdauer je Firma: ``tenants.longevity_planning_quantile_bps``.

W4-4 (H-314): das Planungsquantil der Lebensdauer (Median, 80-%- oder
90-%-Wert, in Basispunkten 5000/8000/9000) ist eine Firmeneinstellung und
nicht mehr an die Mortalitaets-Simulation gekoppelt.

Upgrade: INTEGER NOT NULL, Default 5000 = bisheriger Standard (Median; Paar
als letzte ueberlebende Person). Bestehende Firmen erhalten den Wert sichtbar
im Datensatz; die Laeufe bleiben bitgleich. Der 80-%-Wert ist waehlbar
(Owner/IC-Entscheid E-13 offen). Gleiche DDL wie database.py (SQLite-
Laufzeitpatch). Keine neue Tabelle, keine neue RLS-Policy.

Downgrade: Spalte entfernen.

Revision ID: b7d4e2a9c615
Revises: a9e4c2f7b316
Create Date: 2026-12-26
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "b7d4e2a9c615"
down_revision: Union[str, Sequence[str], None] = "a9e4c2f7b316"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "tenants",
        sa.Column("longevity_planning_quantile_bps", sa.Integer(), nullable=False, server_default="5000"),
    )


def downgrade() -> None:
    with op.batch_alter_table("tenants") as batch:
        batch.drop_column("longevity_planning_quantile_bps")
