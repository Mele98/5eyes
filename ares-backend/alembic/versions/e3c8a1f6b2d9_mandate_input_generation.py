"""Aenderungszaehler je Mandat und DB-erzwungene Trigger-Generation (A1205c).

N2 (ABA): ``mandates.input_generation`` zaehlt jede Katalogaenderung, die das
Mandat trifft. Nur der Frische-Hook erhoeht ihn
(``models/snapshots.py::_bump_mandate_input_generation``); die Systempruefung
vergleicht ihn zusaetzlich zum Inhalts-Pruefwert. Bestandszeilen beginnen bei 0.

N4: ``review_triggers.generation`` steigt bei JEDEM UPDATE -- ein UPDATE, das
sie nicht selbst erhoeht, erhoeht sie im Trigger (``BEFORE UPDATE``). Damit
braucht die Korrektheit keinen Waechter ueber Schreibformen mehr
(``bulk_update_mappings``, ORM-Bulk nach Primaerschluessel, Roh-SQL).
Garantie: streng steigend, nicht "genau +1" (SQLite-Produktionsschema: der
``updated_at``-Trigger loest den Generations-Trigger ein zweites Mal aus).

SQLite-Laufzeit: ``database.py::ensure_runtime_columns`` (Spalte und
``REVIEW_TRIGGER_GENERATION_SQLITE_TRIGGERS``). PostgreSQL: diese Revision.
Kein RLS-Wechsel (Spalte und Trigger an bestehenden Tabellen).

Revision ID: e3c8a1f6b2d9
Revises: d9e4b7a2c6f1
Create Date: 2027-01-01
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e3c8a1f6b2d9"
down_revision: Union[str, Sequence[str], None] = "d9e4b7a2c6f1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Textgleich mit database.py (REVIEW_TRIGGER_GENERATION_*); eine Migration
# bleibt eingefroren und importiert deshalb keine Laufzeitkonstanten.
_PG_FUNCTION = (
    "CREATE OR REPLACE FUNCTION review_triggers_generation_bump() RETURNS trigger AS $$\n"
    "BEGIN\n"
    "    IF NEW.generation IS NULL OR OLD.generation IS NULL OR NEW.generation <= OLD.generation THEN\n"
    "        NEW.generation := COALESCE(OLD.generation, 0) + 1;\n"
    "    END IF;\n"
    "    RETURN NEW;\n"
    "END;\n"
    "$$ LANGUAGE plpgsql"
)
_PG_TRIGGER = (
    "CREATE TRIGGER trg_review_triggers_generation BEFORE UPDATE ON review_triggers "
    "FOR EACH ROW EXECUTE FUNCTION review_triggers_generation_bump()"
)
_SQLITE_TRIGGER = (
    "CREATE TRIGGER IF NOT EXISTS trg_review_triggers_generation "
    "AFTER UPDATE ON review_triggers FOR EACH ROW "
    "WHEN NEW.generation IS NULL OR OLD.generation IS NULL OR NEW.generation <= OLD.generation "
    "BEGIN UPDATE review_triggers SET generation = COALESCE(OLD.generation, 0) + 1 WHERE id = NEW.id; END"
)


def upgrade() -> None:
    op.add_column(
        "mandates",
        sa.Column("input_generation", sa.Integer(), nullable=False, server_default="0"),
    )
    if op.get_context().dialect.name == "postgresql":
        op.execute(_PG_FUNCTION)
        op.execute("DROP TRIGGER IF EXISTS trg_review_triggers_generation ON review_triggers")
        op.execute(_PG_TRIGGER)
    else:
        op.execute(_SQLITE_TRIGGER)


def downgrade() -> None:
    if op.get_context().dialect.name == "postgresql":
        op.execute("DROP TRIGGER IF EXISTS trg_review_triggers_generation ON review_triggers")
        op.execute("DROP FUNCTION IF EXISTS review_triggers_generation_bump()")
    else:
        op.execute("DROP TRIGGER IF EXISTS trg_review_triggers_generation")
    op.drop_column("mandates", "input_generation")
