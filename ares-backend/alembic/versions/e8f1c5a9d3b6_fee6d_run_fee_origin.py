"""fee6d (Koordinator 29.12., Befundklasse C-H340-05/C-H351-03): Herkunft der
Gebuehren eines Empfehlungslaufs.

Neue Spalte ``recommendation_runs.fee_origin_json`` (TEXT, NULL): beim
Schreiben des Laufs festgehaltene Quelle von ``fee_assumptions_json``
(core.fee_agreement.run_fee_origin_evidence: Art, Kennung, Fassung,
Pruefwert). Kein Backfill: Altlaeufe bleiben NULL und heissen «Herkunft nicht
dokumentiert». Gleiche DDL wie database.py (SQLite-Laufzeitpatch) und
ares_schema.sql. Bestehende, mandantengebundene Tabelle (keine neue RLS-Policy).

Revision ID: e8f1c5a9d3b6
Revises: e7b2c9d4a6f1 (int4d: linear hinter #1190 w41b; im PR d3b9f6a1c8e7)
Create Date: 2026-12-29
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "e8f1c5a9d3b6"
down_revision: Union[str, Sequence[str], None] = "e7b2c9d4a6f1"  # int4d: hinter #1190 (im PR d3b9f6a1c8e7)
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Wie H-316 (a9e4c2f7b316): direktes ADD/DROP COLUMN, kein Tabellen-Neuaufbau.
def upgrade() -> None:
    op.add_column("recommendation_runs", sa.Column("fee_origin_json", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("recommendation_runs", "fee_origin_json")
