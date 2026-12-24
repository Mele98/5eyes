"""Wechselkurse exakt: ``fx_rates.rate_e10`` (Kurs x 10^10 als Ganzzahl).

K-25b (Kaeuferpruefung H-282): Kurse standen nur als ``rate_x10000`` (vier
Dezimalen) in der DB. Fuer JPY (~0.0057 CHF) sind das zwei gueltige Stellen --
erfassbar war nur 0.0056 oder 0.0057, bis 0.9 % neben dem Kurs.

Upgrade: neue Spalte ``rate_e10`` (BIGINT, nullable) und verlustfreier
Backfill ``rate_e10 = rate_x10000 * 10^6`` fuer alle bestehenden Zeilen. Die
Werte bleiben identisch (ein auf vier Dezimalen erfasster Kurs ist derselbe
Kurs), bestehende Basis-Hashes aendern nicht. ``rate_x10000`` bleibt als
gerundeter Altwert bestehen. BIGINT, weil Kurs 1000 x 10^10 = 10^13 nicht in
32 Bit passt.

Downgrade: Spalte entfernen -- NUR, wenn dabei kein Kurs verloren geht
(S14-01, Codex H-287). Steht in irgendeiner Zeile ein Kurs, der sich aus
``rate_x10000`` nicht exakt zurueckrechnen laesst (feiner als vier Dezimalen
erfasst oder widerspruechliche Spalten), bricht das Downgrade vor jeder
Aenderung ab. Ein stilles Zurueckfallen auf den gerundeten Altwert gibt es
nicht; der Weg zurueck ist dann die Sicherung von vor dem Upgrade.

Revision ID: b25f1e10a9c4
Revises: a24e1f7c5b90 (Integration; PR-Basis f4b8d2a6c9e3)
Create Date: 2026-12-13
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "b25f1e10a9c4"
down_revision: Union[str, Sequence[str], None] = "a24e1f7c5b90"  # Integration #1024 x #1027: hinter E-Mail je Firma eindeutig
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("fx_rates", sa.Column("rate_e10", sa.BigInteger(), nullable=True))
    op.execute(sa.text(
        "UPDATE fx_rates SET rate_e10 = CAST(rate_x10000 AS BIGINT) * 1000000 "
        "WHERE rate_e10 IS NULL"
    ))


LOSSY_DOWNGRADE_CODE = "FX_RATE_DOWNGRADE_WOULD_LOSE_PRECISION"


def downgrade() -> None:
    lossy = op.get_bind().execute(sa.text(
        "SELECT COUNT(*) FROM fx_rates WHERE rate_e10 IS NOT NULL "
        "AND rate_e10 <> CAST(rate_x10000 AS BIGINT) * 1000000"
    )).scalar() or 0
    if lossy:
        raise RuntimeError(
            f"{LOSSY_DOWNGRADE_CODE}: {int(lossy)} Wechselkurs-Zeile(n) tragen einen Kurs, "
            "der im Altformat (vier Dezimalen) nicht exakt darstellbar ist. Das Downgrade "
            "wuerde ihn runden und wird deshalb nicht ausgefuehrt. Stellen Sie die "
            "Sicherung von vor dem Upgrade wieder her."
        )
    with op.batch_alter_table("fx_rates") as batch:
        batch.drop_column("rate_e10")
