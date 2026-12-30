"""NULL-sicherer Schluessel der Jahresrenditen (H-292 BT-10/BT-11).

``uq_acr_year_class_sub`` auf ``(year, asset_class, COALESCE(sub_asset_class, ''))``:
hoechstens eine Top-Level-Zeile und eine Zeile je Sub-Asset pro Jahr und Klasse.
PostgreSQL hatte bisher gar keinen Schluessel (der alte SQLite-Index
``uq_acr_year_class`` wurde bewusst nicht uebernommen, siehe e84f9a2d1c70).

Vor dem Anlegen wird der Bestand inventarisiert; bei Duplikaten bricht die
Migration mit der Liste ab (keine stille Gewinnerwahl, nichts geloescht).

Integration: bei der Zusammenfuehrung hinter ``a8c4e1f7d2b9`` (#1087) haengen
(Kette dieser Datenschicht: ... -> b7e2c4a9d1f6 -> f1d6b3a8c2e5).

Revision ID: f1d6b3a8c2e5
Revises: b7e2c4a9d1f6
Create Date: 2026-12-21
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import context, op


revision: str = "f1d6b3a8c2e5"
down_revision: Union[str, Sequence[str], None] = "b7e2c4a9d1f6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

INDEX = "uq_acr_year_class_sub"
TABLE = "asset_class_annual_returns"


def upgrade() -> None:
    if not context.is_offline_mode():
        duplicates = op.get_bind().execute(sa.text(
            f"SELECT year, asset_class, COALESCE(sub_asset_class, '') AS sub_key, COUNT(*) FROM {TABLE} "
            "GROUP BY year, asset_class, COALESCE(sub_asset_class, '') "
            "HAVING COUNT(*) > 1 ORDER BY year, asset_class"
        )).all()
        if duplicates:
            raise RuntimeError(
                f"{TABLE}: doppelte Zeilen unter (year, asset_class, sub_asset_class), "
                f"Schluessel nicht angelegt -- manuell bereinigen: {[tuple(r) for r in duplicates]}"
            )
    op.create_index(
        INDEX,
        TABLE,
        ["year", "asset_class", sa.text("COALESCE(sub_asset_class, '')")],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index(INDEX, table_name=TABLE)
