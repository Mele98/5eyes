"""Nachmessung je Kurs-/Wechselkurszeile (h357a, Codex C-H357-02/03).

Neue Tabelle ``market_observation_evidence``: bestaetigende Quelle,
Abrufstand, Regel und Symbol samt dessen Herkunft eines Nachlaufs, getrennt von der
urspruenglichen Herkunft der Kurszeile; abweichende Nachmessungen nur hier
als Vergleich (Datenqualitaetsereignis). H-379: ``symbol_source``
(Anbieterantwort oder Echo der Anfrage, A1209-02) und ``dedupe_key`` mit
Unique-Index (A1209-06), in dieser noch nicht integrierten Revision. A1209b-01:
``price_history`` erhaelt ``symbol`` und ``symbol_source`` (bestaetigtes Symbol
des Produktkurses und dessen Herkunft; NULL = Altbestand).
Auf SQLite legt ``create_all`` Tabelle und Spalten an.

Revision ID: a9d4c7e2f5b8
Revises: f2a6c9e4b8d1
Create Date: 2027-01-01
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "a9d4c7e2f5b8"
down_revision: Union[str, Sequence[str], None] = "f2a6c9e4b8d1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "market_observation_evidence",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("series_kind", sa.String(), nullable=False),
        sa.Column("series_key", sa.String(), nullable=False),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("price_date", sa.String(), nullable=False),
        sa.Column("outcome", sa.String(), nullable=False),
        sa.Column("expected_symbol", sa.String(), nullable=False),
        sa.Column("returned_symbol", sa.String(), nullable=False),
        sa.Column("symbol_source", sa.String(), nullable=False),
        sa.Column("provider", sa.String(), nullable=True),
        sa.Column("return_basis", sa.String(), nullable=True),
        sa.Column("currency", sa.String(), nullable=True),
        sa.Column("value_unit", sa.String(), nullable=False),
        sa.Column("stored_value", sa.BigInteger(), nullable=False),
        sa.Column("fetched_value", sa.BigInteger(), nullable=False),
        sa.Column("stored_raw_value", sa.BigInteger(), nullable=True),
        sa.Column("fetched_raw_value", sa.BigInteger(), nullable=True),
        sa.Column("observation", sa.String(), nullable=True),
        sa.Column("rule", sa.String(), nullable=False),
        sa.Column("alias_version", sa.String(), nullable=False),
        sa.Column("fetched_at", sa.String(), nullable=False),
        sa.Column("created_at", sa.String(), nullable=False),
        sa.Column("dedupe_key", sa.String(), nullable=True),
    )
    op.create_index("ix_moe_series_date", "market_observation_evidence",
                    ["series_kind", "series_key", "source", "price_date"])
    op.create_index("uq_moe_dedupe_key", "market_observation_evidence", ["dedupe_key"], unique=True)
    with op.batch_alter_table("price_history") as batch:
        batch.add_column(sa.Column("symbol", sa.String(), nullable=True))
        batch.add_column(sa.Column("symbol_source", sa.String(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("price_history") as batch:
        batch.drop_column("symbol_source")
        batch.drop_column("symbol")
    op.drop_index("uq_moe_dedupe_key", table_name="market_observation_evidence")
    op.drop_index("ix_moe_series_date", table_name="market_observation_evidence")
    op.drop_table("market_observation_evidence")
