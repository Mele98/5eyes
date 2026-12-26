"""target_allocations.goal_shortfall_snapshot_json (R-00d, H-307 Q4).

Die App zeigte je Ziel den Fehlbetrag im unguenstigen Szenario (P25) aus der
Simulation des Lesezeitpunkts; Beratungs- und Anlagestrategie-PDF hatten dafuer
keine persistierte Quelle. Generate friert den Fehlbetrag je Ziel samt
Waehrung, Stand, Bezugsgroesse, Bewertungsstatus und Kostenbasis ein; die
Referenz (SHA-256) liegt in effective_constraints_json und damit im
allocation_context_hash.

NULL = kein Snapshot (Bestand vor R-00d, manuelle Allokation, keine Ziele oder
nach einer Zielaenderung invalidiert). Bestand wird nicht nachgerechnet.

Revision ID: e3c7a9d2f5b1
Revises: d7a1c4e9b2f6
Create Date: 2026-12-23
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e3c7a9d2f5b1"
down_revision: Union[str, Sequence[str], None] = "d7a1c4e9b2f6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("target_allocations", sa.Column("goal_shortfall_snapshot_json", sa.String()))


def downgrade() -> None:
    op.drop_column("target_allocations", "goal_shortfall_snapshot_json")
