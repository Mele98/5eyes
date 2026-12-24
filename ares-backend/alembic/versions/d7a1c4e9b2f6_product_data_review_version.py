"""Pruefstatus der Produktdaten je wesentlicher Version (Codex H-297 C297-01).

Neue, nullable Spalten auf ``products``:

``product_data_version``           wesentliche Version der Produktdaten
                                   (jede wesentliche Aenderung +1; NULL = 0)
``product_data_approved_version``  zuletzt von einer zweiten Person
                                   freigegebene Version (NULL = 0)
``product_data_changed_at``        Zeitpunkt der letzten wesentlichen Aenderung
``product_data_changed_by``        aendernde Person (Vier Augen)

Weicht die Version von der freigegebenen ab, ist das Produkt in jedem Kanal
gesperrt -- auch bei Zulassung nur ueber eine Selektor-/Gruppenregel. Kein
server_default, kein Backfill: Bestand gilt als freigegeben (Version 0). SQLite
identisch ueber ``database.py::ensure_runtime_columns``.

Revision ID: d7a1c4e9b2f6
Revises: c5a8e3f2b7d4 (Integration; im PR f4b8d2a6c9e3)
Create Date: 2026-12-21
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "d7a1c4e9b2f6"
down_revision: Union[str, Sequence[str], None] = "c5a8e3f2b7d4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_TABLE = "products"
_COLUMNS = (
    ("product_data_version", sa.Integer()),
    ("product_data_approved_version", sa.Integer()),
    ("product_data_changed_at", sa.String()),
    ("product_data_changed_by", sa.String()),
)


def _existing_columns():
    context = op.get_context()
    if getattr(context, "as_sql", False):
        return None
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(_TABLE)}


def upgrade() -> None:
    existing = _existing_columns()
    for name, column_type in _COLUMNS:
        if existing is not None and name in existing:
            continue
        op.add_column(_TABLE, sa.Column(name, column_type, nullable=True))


def downgrade() -> None:
    # Fail-closed statt ungeschuetztem Rueckweg: offene Pruefstatus duerfen
    # beim Downgrade nicht still verschwinden (sonst waere ein wesentlich
    # geaendertes, nicht freigegebenes Produkt danach wieder nutzbar).
    pending = op.get_bind().execute(sa.text(
        "SELECT COUNT(*) FROM products "
        "WHERE COALESCE(product_data_version, 0) <> COALESCE(product_data_approved_version, 0)"
    )).scalar()
    if pending:
        raise RuntimeError(
            f"Downgrade abgebrochen: {pending} Produkt(e) mit nicht freigegebenen Produktdaten. "
            "Zuerst freigeben lassen, dann erneut ausfuehren."
        )
    # Kein batch_alter_table: der Tabellen-Neuaufbau braeche auf SQLite die
    # Trigger, die auf ``products`` verweisen (natives DROP COLUMN genuegt).
    existing = _existing_columns()
    for name, _column_type in reversed(_COLUMNS):
        if existing is not None and name not in existing:
            continue
        op.drop_column(_TABLE, name)
