"""Generation je Review-Trigger (R5 sqlock, Codex C-H372-03).

Die Systempruefung rechnet ohne Schreibsperre und schreibt danach in einer
kurzen Transaktion. Damit eine aeltere Pruefung (Entwarnung A) einen
juengeren Alarm B nicht aufloest, merkt sie sich vor der Berechnung die
Generation jedes System-Triggers und die fachliche Eingangsversion; die
Schreibphase vergleicht beides atomar. ``generation`` zaehlt jede ORM-
Aenderung in der Datenbank hoch (``models/review.py::
_bump_review_trigger_generation``). Bestandszeilen beginnen bei 0.

SQLite-Laufzeit: ``database.py::ensure_runtime_columns``
(``('generation', 'INTEGER', 0)``). PostgreSQL: diese Revision. Kein RLS-
Wechsel (Spalte in bestehender Tabelle).

Revision ID: d9e4b7a2c6f1
Revises: f2a6c9e4b8d1
Create Date: 2026-12-31
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d9e4b7a2c6f1"
down_revision: Union[str, Sequence[str], None] = "f2a6c9e4b8d1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "review_triggers",
        sa.Column("generation", sa.Integer(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    op.drop_column("review_triggers", "generation")
