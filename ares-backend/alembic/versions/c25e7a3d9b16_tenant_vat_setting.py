"""MWST-Status der Firma: ``tenants.vat_liable`` und ``tenants.vat_rate_bps``.

K-25c (Kaeuferpruefung H-282): die Mehrwertsteuer war weder erfassbar noch im
Kostenausweis ausgewiesen.

Upgrade: ``vat_liable`` (INTEGER NOT NULL, Default 0 = nicht steuerpflichtig)
und ``vat_rate_bps`` (INTEGER, nullable; Satz in Basispunkten, nur bei
``vat_liable = 1``). Bestehende Firmen bleiben nicht steuerpflichtig -- es wird
keine Steuer angenommen, die die Firma nicht erklaert hat.

Downgrade: beide Spalten entfernen.

Revision ID: c25e7a3d9b16
Revises: b25f1e10a9c4 (Integration; PR-Basis f4b8d2a6c9e3)
Create Date: 2026-12-13
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "c25e7a3d9b16"
down_revision: Union[str, Sequence[str], None] = "b25f1e10a9c4"  # Integration #1027 x #1028: hinter K-25b (wie H-286)
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("tenants", sa.Column("vat_liable", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("tenants", sa.Column("vat_rate_bps", sa.Integer(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("tenants") as batch:
        batch.drop_column("vat_rate_bps")
        batch.drop_column("vat_liable")
