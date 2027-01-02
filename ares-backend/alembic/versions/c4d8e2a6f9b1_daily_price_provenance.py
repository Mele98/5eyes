"""Herkunft je Tageskurs (H-328 P0-1a).

``asset_class_price_history`` erhaelt je Zeile die Herkunft ihres Segments:
``provider`` (liefernder Anbieter), ``symbol`` (Ticker beim Anbieter),
``return_basis`` (``TR`` ausschuettungsbereinigt | ``PR`` ohne
Ausschuettungen), ``adjustment_as_of`` (Stand der Bereinigung, auf den die
TR-Skala bezogen ist), ``fetched_at`` (Abrufzeit) und ``raw_close_rappen``
(unbereinigter Schlusskurs x 100, fuer die Sprungpruefung).

Kein Backfill: der Altbestand bleibt NULL («Basis unbekannt»). Aus den
gespeicherten Werten ist nicht belegbar, ob ein Kurs bereinigt war; geraten
wird nichts. Das Neuladen ersetzt den Altbestand je Reihe vollstaendig
(services.market_data.asset_class_price_backfill). Globale Referenzdaten
ohne tenant_id (keine RLS-Policy). Gleiche DDL wie database.py
(SQLite-Laufzeitpatch).

Revision ID: c4d8e2a6f9b1
Revises: b4d8e2f6a1c3 (int4b; im PR a9e4c2f7b316)
Create Date: 2026-12-27
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "c4d8e2a6f9b1"
down_revision: Union[str, Sequence[str], None] = "b4d8e2f6a1c3"  # int4b: hinter W4-1 (#1174), vorher a9e4c2f7b316
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TEXT_COLUMNS = ("provider", "symbol", "return_basis", "adjustment_as_of", "fetched_at")


def upgrade() -> None:
    for name in _TEXT_COLUMNS:
        op.add_column("asset_class_price_history", sa.Column(name, sa.String(), nullable=True))
    op.add_column("asset_class_price_history", sa.Column("raw_close_rappen", sa.BigInteger(), nullable=True))


def downgrade() -> None:
    op.drop_column("asset_class_price_history", "raw_close_rappen")
    for name in reversed(_TEXT_COLUMNS):
        op.drop_column("asset_class_price_history", name)
