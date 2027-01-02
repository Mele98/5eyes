"""H-314 W4-1: erfasstes Aktien-Beta am Produkt (Titelstress H5).

Drei neue Spalten an ``products`` (alle NULL = nicht erfasst, kein Backfill):

* ``equity_beta_x100`` -- Beta gegenueber dem Aktienmarkt x100 (z.B. 115 = 1.15);
  gilt unveraendert, fuer Einzeltitel mit Boden 1.00
  (``services.depot_check.equity_beta``).
* ``beta_source`` -- Quelle des Betas (Pflicht, sobald ein Beta erfasst ist).
* ``beta_as_of`` -- Stichtag (YYYY-MM-DD).

Muster wie a8d3c5e7f9b1 (P1): direktes ADD/DROP COLUMN, idempotent gegen
den SQLite-Laufzeitpatch (database.py::ensure_runtime_columns).

Revision ID: b4d8e2f6a1c3
Revises: b7d4e2a9c615 (int4b; im PR a9e4c2f7b316)
Create Date: 2026-12-26
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "b4d8e2f6a1c3"
down_revision: Union[str, Sequence[str], None] = "b7d4e2a9c615"  # int4b: hinter W4-4 (#1173), vorher a9e4c2f7b316
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_TABLE = "products"
_COLUMNS = (
    ("equity_beta_x100", sa.Integer()),
    ("beta_source", sa.String()),
    ("beta_as_of", sa.String()),
)


def _existing_columns() -> set[str] | None:
    context = op.get_context()
    if getattr(context, "as_sql", False):
        return None
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(_TABLE)}


def upgrade() -> None:
    existing = _existing_columns()
    for name, column_type in _COLUMNS:
        if existing is not None and name in existing:
            continue
        op.add_column(_TABLE, sa.Column(name, column_type, nullable=True))


def downgrade() -> None:
    existing = _existing_columns()
    for name, _column_type in reversed(_COLUMNS):
        if existing is not None and name not in existing:
            continue
        op.drop_column(_TABLE, name)
