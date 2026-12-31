"""Mindestscore fuer Vermoegensverwaltungsmandate je Firma: ``tenants.min_risk_score_for_mandate_bps``.

PK-17 (H-323 B3 / H-361): die Firma kann wie LB-A eine Schwelle setzen, unter
der ein Vermoegensverwaltungsmandat typisiert abgelehnt wird (409,
RISK_SCORE_BELOW_FIRM_MINIMUM); eine Anlageberatung bleibt moeglich.

Upgrade: INTEGER NULL, kein Default, kein Backfill. NULL = keine Schwelle =
bisheriges Verhalten (Kapitalschutz-Loesung); bestehende Laeufe bleiben
bitgleich. Gleiche DDL wie database.py (SQLite-Laufzeitpatch). Keine neue
Tabelle, keine neue RLS-Policy.

C-H376-03 (Codex H-376): CHECK ``ck_tenants_min_risk_score_bps`` sichert den
Bereich ganzzahlig 0..10000 (NULL erlaubt) -- gleiche Bedingung wie das Modell
(``models.tenant.MIN_RISK_SCORE_BPS_CHECK``, hier als Literal eingefroren) und
der SQLite-Laufzeitpatch. Die Spalte entsteht erst hier, es gibt keinen
Altbestand; ein ungueltiger Wert (z. B. per Rohschreibung auf einer Datenbank
ohne CHECK) wird beim Lesen typisiert gesperrt, nie aufgehoben
(core/minimum_risk_score.py, RISK_SCORE_FIRM_MINIMUM_INVALID).

Integration: im PR hinter d3b9f6a1c8e7 (Kopf von develop). Im
Integrationszweig gehoert die Revision hinter den dortigen Kopf f2a6c9e4b8d1
(#1180); dort wird nur ``down_revision`` umgehaengt (wie int4d bei
f2a6c9e4b8d1), der Inhalt bleibt.

Downgrade: Spalte entfernen.

Revision ID: f2c6a9d4b871
Revises: d3b9f6a1c8e7
Create Date: 2026-12-30
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "f2c6a9d4b871"
down_revision: Union[str, Sequence[str], None] = "d3b9f6a1c8e7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


MIN_RISK_SCORE_BPS_CHECK = (
    "min_risk_score_for_mandate_bps IS NULL OR (min_risk_score_for_mandate_bps BETWEEN 0 AND 10000 "
    "AND min_risk_score_for_mandate_bps = CAST(min_risk_score_for_mandate_bps AS INTEGER))"
)


def upgrade() -> None:
    op.add_column(
        "tenants",
        sa.Column(
            "min_risk_score_for_mandate_bps", sa.Integer(),
            sa.CheckConstraint(MIN_RISK_SCORE_BPS_CHECK, name="ck_tenants_min_risk_score_bps"),
            nullable=True,
        ),
    )


def downgrade() -> None:
    with op.batch_alter_table("tenants") as batch:
        # C-H376-03: zuerst den benannten CHECK, sonst baut SQLite die Tabelle
        # mit einem CHECK auf die entfernte Spalte neu auf.
        batch.drop_constraint("ck_tenants_min_risk_score_bps", type_="check")
        batch.drop_column("min_risk_score_for_mandate_bps")
