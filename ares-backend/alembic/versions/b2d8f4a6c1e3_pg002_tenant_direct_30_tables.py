"""PG-002 / AC-66: eigene tenant_id fuer 30 Tabellen mit Kunden- oder Mandatsbezug (H-226 B5f).

Bisher nur ueber ihre Eltern (Kunde, Mandat, Lauf, Risikoprofil,
Eignungs-Snapshot) getrennt und damit ausserhalb des RLS-Plans.

Upgrade, in dieser Reihenfolge:

1. ``tenant_id`` (nullable) + Index ``ix_<tabelle>_tenant_id`` je Tabelle.
2. Altbestand deterministisch aus dem Eltern-Datensatz gefuellt (Eltern vor
   Kindern), auf PostgreSQL mit RLS-Bypass und um die Rueckfuellung herum
   deaktivierten Benutzer-Triggern (append-only-Sperren), auf SQLite mit
   kurzzeitig entfernten UPDATE-Sperr-Triggern (unveraendert wieder angelegt).
   Zeilen ohne ableitbaren Mandanten bleiben NULL: quarantaeniert, nie geraten.
3. PostgreSQL: Funktion ``pg002_tenant_from_parent`` und je Tabelle ein
   BEFORE INSERT/UPDATE-Trigger (Mandant aus dem Eltern-Datensatz unter der
   RLS des Aufrufers; fremd, fehlend oder abweichend -> 23514). RLS ENABLE +
   FORCE und die strikte Policy folgen ueber ``ensure_postgres_rls_policies``
   (Migrator), da die Tabellen jetzt ``tenant_id`` tragen.

DDL als Literale eingefroren; ``core/mandate_evidence_tenant_boundary.py, PG002_TABLES`` fuehrt dieselben
Werte, ein Test prueft die Gleichheit.

Revision ID: b2d8f4a6c1e3
Revises: b7e3d9f1c5a2
Create Date: 2026-12-07
"""
from __future__ import annotations

import logging
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import context, op


revision: str = "b2d8f4a6c1e3"
down_revision: Union[str, Sequence[str], None] = "b7e3d9f1c5a2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

logger = logging.getLogger("alembic.runtime.migration")

BYPASS_GUC = "app.rls_bypass"
PG_FUNCTION_NAME = "pg002_tenant_from_parent"
TABLES: dict[str, tuple[str, str]] = {
    "advisory_log": ("mandate_id", "mandates"),
    "cashflows": ("client_id", "clients"),
    "client_due_diligence": ("client_id", "clients"),
    "client_knowledge": ("client_id", "clients"),
    "client_logins": ("client_id", "clients"),
    "client_nationalities": ("client_id", "clients"),
    "client_opt_history": ("client_id", "clients"),
    "client_pii_keys": ("client_id", "clients"),
    "client_tax_residencies": ("client_id", "clients"),
    "conflict_of_interest_disclosures": ("mandate_id", "mandates"),
    "contract_documents": ("mandate_id", "mandates"),
    "financial_coverage_attestations": ("mandate_id", "mandates"),
    "goal_lifecycle_transitions": ("mandate_id", "mandates"),
    "goal_revision_decisions": ("mandate_id", "mandates"),
    "goals": ("mandate_id", "mandates"),
    "mandate_baustein_selections": ("mandate_id", "mandates"),
    "mandate_report_notes": ("mandate_id", "mandates"),
    "optimizer_runs": ("mandate_id", "mandates"),
    "planning_assumptions": ("mandate_id", "mandates"),
    "portfolio_handoffs": ("mandate_id", "mandates"),
    "product_eligibility_decisions": ("snapshot_id", "product_eligibility_snapshots"),
    "recommendation_runs": ("mandate_id", "mandates"),
    "recommendation_holdings": ("run_id", "recommendation_runs"),
    "recommendation_positions": ("run_id", "recommendation_runs"),
    "review_triggers": ("mandate_id", "mandates"),
    "risk_assessments": ("mandate_id", "mandates"),
    "risk_assessment_answers": ("assessment_id", "risk_assessments"),
    "strategy_snapshots": ("mandate_id", "mandates"),
    "suitability_checks": ("mandate_id", "mandates"),
    "target_allocations": ("mandate_id", "mandates"),
}

PG_FUNCTION = """CREATE OR REPLACE FUNCTION pg002_tenant_from_parent() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER AS $$
DECLARE
  ref text := to_jsonb(NEW) ->> TG_ARGV[1];
  derived text;
BEGIN
  IF ref IS NOT NULL THEN
    EXECUTE format('SELECT tenant_id::text FROM %I.%I WHERE id::text = $1', TG_TABLE_SCHEMA, TG_ARGV[0])
      INTO derived USING ref;
  END IF;
  IF derived IS NULL THEN
    RAISE EXCEPTION 'PG002_TENANT_MISMATCH' USING ERRCODE = '23514';
  END IF;
  IF NEW.tenant_id IS NOT NULL AND NEW.tenant_id IS DISTINCT FROM derived THEN
    RAISE EXCEPTION 'PG002_TENANT_MISMATCH' USING ERRCODE = '23514';
  END IF;
  NEW.tenant_id := derived;
  RETURN NEW;
END $$"""


def _guard(table: str) -> str:
    return f"trg_{table}_pg002_tenant"


def _backfill(table: str) -> str:
    column, parent = TABLES[table]
    return (
        f"UPDATE {table} SET tenant_id = (SELECT p.tenant_id FROM {parent} p WHERE p.id = {table}.{column}) "
        f"WHERE tenant_id IS NULL"
    )


def _dialect() -> str:
    if context.is_offline_mode():
        return context.get_context().dialect.name
    return op.get_bind().dialect.name


def _sqlite_update_blockers(bind, table: str) -> list[tuple[str, str]]:
    rows = bind.execute(sa.text(
        "SELECT name, sql FROM sqlite_master WHERE type = 'trigger' AND tbl_name = :t AND sql IS NOT NULL"
    ), {"t": table}).all()
    return [(name, sql) for name, sql in rows if "BEFORE UPDATE" in sql.upper()]


def upgrade() -> None:
    dialect = _dialect()
    for table in TABLES:
        op.add_column(table, sa.Column("tenant_id", sa.String(), nullable=True))
        op.create_index(f"ix_{table}_tenant_id", table, ["tenant_id"])

    if dialect == "postgresql":
        op.execute(sa.text(f"SELECT set_config('{BYPASS_GUC}', 'on', true)"))
        for table in TABLES:
            op.execute(sa.text(f"ALTER TABLE {table} DISABLE TRIGGER USER"))
            op.execute(sa.text(_backfill(table)))
            op.execute(sa.text(f"ALTER TABLE {table} ENABLE TRIGGER USER"))
        op.execute(sa.text(PG_FUNCTION))
        for table, (column, parent) in TABLES.items():
            op.execute(sa.text(f"DROP TRIGGER IF EXISTS {_guard(table)} ON {table}"))
            op.execute(sa.text(
                f"CREATE TRIGGER {_guard(table)} BEFORE INSERT OR UPDATE OF {column}, tenant_id ON {table} "
                f"FOR EACH ROW EXECUTE FUNCTION {PG_FUNCTION_NAME}('{parent}', '{column}')"
            ))
    elif not context.is_offline_mode():
        bind = op.get_bind()
        for table in TABLES:
            blockers = _sqlite_update_blockers(bind, table)
            for name, _sql in blockers:
                bind.execute(sa.text(f'DROP TRIGGER IF EXISTS "{name}"'))
            bind.execute(sa.text(_backfill(table)))
            for _name, sql in blockers:
                bind.execute(sa.text(sql))

    if not context.is_offline_mode():
        bind = op.get_bind()
        quarantined = {
            table: int(bind.execute(sa.text(f"SELECT count(*) FROM {table} WHERE tenant_id IS NULL")).scalar() or 0)
            for table in TABLES
        }
        if any(quarantined.values()):
            logger.warning(
                "PG-002: Zeilen ohne ableitbaren Mandanten bleiben quarantaeniert (tenant_id NULL, "
                "unter RLS fuer keinen Mandanten sichtbar): %s",
                {t: n for t, n in quarantined.items() if n},
            )


def downgrade() -> None:
    dialect = _dialect()
    if dialect == "postgresql":
        for table in reversed(list(TABLES)):
            op.execute(sa.text(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY"))
            op.execute(sa.text(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY"))
            op.execute(sa.text(f"DROP POLICY IF EXISTS tenant_isolation ON {table}"))
            op.execute(sa.text(f"DROP TRIGGER IF EXISTS {_guard(table)} ON {table}"))
        op.execute(sa.text(f"DROP FUNCTION IF EXISTS {PG_FUNCTION_NAME}()"))
    for table in reversed(list(TABLES)):
        op.drop_index(f"ix_{table}_tenant_id", table_name=table)
        op.drop_column(table, "tenant_id")
