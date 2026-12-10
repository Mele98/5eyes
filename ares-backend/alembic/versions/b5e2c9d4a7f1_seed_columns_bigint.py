"""Seed-Spalten der Optimierung auf PostgreSQL auf BIGINT verbreitern.

H-222 (PostgreSQL-Datenuebernahme der Testumgebung): die Optimierungs-Seeds
sind 64-Bit-Werte (z. B. 1'809'070'102'909'003'391), deklariert waren sie als
``Integer``. Auf SQLite (INTEGER = 64 Bit) unauffaellig, auf PostgreSQL
(``integer`` = 32 Bit) ``NumericValueOutOfRange`` -- jeder gespeicherte
Optimierungslauf mit grossem Seed scheiterte. Gleiches Muster wie
MONEY-COLUMN-WIDTH-001 (f6b1d4a8c2e7).

Upgrade (nur PostgreSQL): ``ALTER COLUMN ... TYPE BIGINT`` (verlustfrei,
wiederholbar). SQLite: No-op. Downgrade (nur PostgreSQL): zurueck auf
``integer``; Werte ueber 2'147'483'647 lassen den Downgrade bewusst scheitern.

Revision ID: b5e2c9d4a7f1
Revises: e5f1a3c7d9b2
Create Date: 2026-12-04
"""
from typing import Sequence, Union

from alembic import op


revision: str = "b5e2c9d4a7f1"
down_revision: Union[str, Sequence[str], None] = "e5f1a3c7d9b2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SEED_COLUMNS: tuple[tuple[str, str], ...] = (
    ("optimizer_runs", "seed"),
    ("optimizer_runs", "validation_seed"),
    ("target_allocations", "optimization_seed"),
)


def _is_postgres() -> bool:
    return op.get_bind().dialect.name.startswith("postgresql")


def upgrade() -> None:
    if not _is_postgres():
        return
    for table, column in SEED_COLUMNS:
        op.execute(f'ALTER TABLE "{table}" ALTER COLUMN "{column}" TYPE BIGINT')


def downgrade() -> None:
    if not _is_postgres():
        return
    for table, column in SEED_COLUMNS:
        op.execute(f'ALTER TABLE "{table}" ALTER COLUMN "{column}" TYPE INTEGER')
