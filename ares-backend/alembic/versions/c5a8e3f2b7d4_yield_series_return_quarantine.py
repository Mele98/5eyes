"""Zinssatzreihe als Kurs: falsche Jahresrenditen in Quarantaene (H-292 BT-18).

Der Backfill rechnete Zinssatzreihen (z. B. 13-Wochen-T-Bill-Rendite in
Prozent) als Kurs: das Verhaeltnis zweier Zinssaetze (2.2 % -> 3.9 %) ergab
+77 % "Geldmarktrendite". Diese Revision

* legt ``asset_class_annual_return_quarantine`` an und
* verschiebt die betroffenen Zeilen aus ``asset_class_annual_returns`` dorthin
  (Originalzeile vollstaendig als JSON, Grund ``YIELD_SERIES_AS_PRICE``,
  Zeitpunkt). Nichts wird still geloescht; korrekt umgerechnete Zeilen
  (Quelle ``...:yield_accrual``) bleiben.

Regeln eingefroren (keine App-Importe); der SQLite-Startpfad
(``database.quarantine_yield_as_price_returns``) wendet dieselben an
(Paritaetstest). Idempotent. Offline (SQL-Skript): PostgreSQL bricht ab, falls
betroffene Zeilen existieren (die Verschiebung braucht den Online-Lauf).

Integration: bei der Zusammenfuehrung hinter ``a8c4e1f7d2b9`` (#1087) haengen
(Kette dieser Datenschicht: ... -> b7e2c4a9d1f6 -> f1d6b3a8c2e5 -> c5a8e3f2b7d4).

Revision ID: c5a8e3f2b7d4
Revises: f1d6b3a8c2e5
Create Date: 2026-12-21
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import context, op


revision: str = "c5a8e3f2b7d4"
down_revision: Union[str, Sequence[str], None] = "f1d6b3a8c2e5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

QUARANTINE = "asset_class_annual_return_quarantine"
REASON = "YIELD_SERIES_AS_PRICE"
YIELD_SERIES_SYMBOLS: tuple[tuple[str, str], ...] = (
    ("bloomberg", "SF0001M Index"),
    ("bloomberg", "SSARON Index"),
    ("bloomberg", "USGG3M Index"),
    ("yfinance", "^IRX"),
)


def is_yield_as_price_source(source) -> bool:
    text_ = str(source or "")
    if not text_.startswith("backfill:") or text_.endswith(":yield_accrual"):
        return False
    rest = text_[len("backfill:"):].split("+div_estimate_", 1)[0]
    if rest.endswith(":price_return"):
        rest = rest[: -len(":price_return")]
    return any(rest in (f"{provider}:{symbol}", symbol) for provider, symbol in YIELD_SERIES_SYMBOLS)


def _offline_guard_sql() -> str:
    patterns = []
    for provider, symbol in YIELD_SERIES_SYMBOLS:
        for label in (f"backfill:{provider}:{symbol}", f"backfill:{symbol}"):
            quoted = label.replace("'", "''")
            patterns.append(f"(source = '{quoted}' OR source LIKE '{quoted}+%' "
                            f"OR source = '{quoted}:price_return')")
    return " OR ".join(patterns)


def upgrade() -> None:
    op.create_table(
        QUARANTINE,
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("original_id", sa.String(), nullable=False),
        sa.Column("year", sa.Integer(), nullable=False),
        sa.Column("asset_class", sa.String(), nullable=False),
        sa.Column("sub_asset_class", sa.String(), nullable=True),
        sa.Column("return_bps", sa.Integer(), nullable=False),
        sa.Column("source", sa.String(), nullable=True),
        sa.Column("row_json", sa.String(), nullable=False),
        sa.Column("reason_code", sa.String(), nullable=False),
        sa.Column("quarantined_at", sa.String(), nullable=False),
    )
    if context.is_offline_mode():
        if context.get_context().dialect.name == "postgresql":
            op.execute(
                "DO $$ BEGIN IF EXISTS (SELECT 1 FROM asset_class_annual_returns WHERE "
                + _offline_guard_sql()
                + ") THEN RAISE EXCEPTION 'BT-18 c5a8e3f2b7d4: Zinssatz-als-Kurs-Renditen vorhanden -- "
                "Migration online ausfuehren (Quarantaene mit Originalzeile)'; END IF; END $$;"
            )
        return
    bind = op.get_bind()
    rows = bind.execute(sa.text(
        "SELECT * FROM asset_class_annual_returns WHERE source LIKE 'backfill:%' ORDER BY year, id"
    )).mappings().all()
    now = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
    for row in rows:
        if not is_yield_as_price_source(row["source"]):
            continue
        original = dict(row)
        bind.execute(sa.text(
            f"INSERT INTO {QUARANTINE} (id, original_id, year, asset_class, sub_asset_class, return_bps, "
            "source, row_json, reason_code, quarantined_at) VALUES "
            "(:id, :oid, :year, :ac, :sub, :bps, :src, :js, :reason, :now)"
        ), {
            "id": str(uuid.uuid4()), "oid": original["id"], "year": original["year"],
            "ac": original["asset_class"], "sub": original.get("sub_asset_class"),
            "bps": original["return_bps"], "src": original["source"],
            "js": json.dumps(original, sort_keys=True, ensure_ascii=False, default=str),
            "reason": REASON, "now": now,
        })
        bind.execute(sa.text("DELETE FROM asset_class_annual_returns WHERE id = :id"), {"id": original["id"]})


def downgrade() -> None:
    # Bewusst keine Rueckverschiebung: die Zeilen sind fachlich falsch. Vor
    # einem Downgrade die Quarantaene exportieren (sie entfaellt mit der Tabelle).
    op.drop_table(QUARANTINE)
