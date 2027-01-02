"""H-316 (Owner-Konzept H-315): Gebuehr je Vergleichsseite.

Zwei neue Spalten (TEXT, NULL):

* ``wealth_positions.provider_fee_json`` -- Vermoegensverwaltungsgebuehr des
  heutigen Anbieters fuer ein Depot im Beratungsvermoegen (Satz, MWST-Status,
  Herkunft, Datum; kanonisch nach ``core.fee_agreement.normalize_side_fee``).
  NULL = nicht erfasst (nie 0 als Ersatz).
* ``mandates.benchmark_fee_json`` -- angenommene Gebuehr eines investierbaren
  Benchmarks. NULL = Index vor Kosten.

Kein Backfill. Die Spalten gehoeren zu bestehenden, mandantengebundenen
Tabellen (keine neue RLS-Policy). Gleiche DDL wie database.py
(SQLite-Laufzeitpatch) und ares_schema.sql.

Revision ID: a9e4c2f7b316
Revises: e3c7a9d2f5b1
Create Date: 2026-12-25
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "a9e4c2f7b316"
down_revision: Union[str, Sequence[str], None] = "e3c7a9d2f5b1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Wie K3 (d3b7e1f9a5c2): direktes ADD/DROP COLUMN, kein Tabellen-Neuaufbau.
def upgrade() -> None:
    op.add_column("wealth_positions", sa.Column("provider_fee_json", sa.Text(), nullable=True))
    op.add_column("mandates", sa.Column("benchmark_fee_json", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("mandates", "benchmark_fee_json")
    op.drop_column("wealth_positions", "provider_fee_json")
