"""Direct tenant binding for append-only mandate evidence tables (PG-002).

Red-team review 2026-10-28, finding 6: ``depot_snapshots`` and the three
on-site signature tables (``onsite_signature_events``,
``onsite_signature_challenges``, ``onsite_signature_evidence``) carried only
``mandate_id``; in the tenant inventory they were ``tenant_derived`` and thus
outside the PostgreSQL RLS plan (``services.postgres_rls`` only discovers
tables with a physical ``tenant_id``).

Same pattern as ``services/risk_evidence_tenant_boundary.py``:

* ``tenant_id`` is derived from ``mandates.tenant_id`` of the row's mandate.
  The application writes it explicitly; the database re-derives it and
  rejects a conflicting value. PostgreSQL: under RLS the mandate lookup only
  sees the session's tenant, so a foreign mandate yields no tenant and the
  insert fails; a mandate without tenant is rejected as well.
* ``client_id`` must be the mandate's client.
* Legacy rows are backfilled deterministically from their mandate. Rows whose
  mandate no longer exists (purge keeps evidence rows) stay
  ``tenant_id IS NULL`` -- quarantined: under strict RLS no tenant sees them,
  they are never assigned to a guessed tenant.

All four tables are append-only (UPDATE/DELETE triggers); the backfill lifts
the UPDATE guard only around its own statement and restores it afterwards.
The tenant id is NOT part of any evidence hash (hashes stay unchanged).

Follow-up (PG-002): ``depot_check_analysis_snapshots`` (mandate + client,
like above) and ``product_eligibility_overrides`` (no own mandate column: the
tenant is derived along ``recommendation_run_id`` -> run -> mandate).

The PostgreSQL DDL lives frozen in Alembic ``b8d4f2a6c9e1`` and
``d6a2c8e4f1b7``; this module holds the SQLite runtime side (create_all hook
+ runtime patch for desktop DBs).
"""
from __future__ import annotations

import logging

from sqlalchemy import event, text

logger = logging.getLogger(__name__)

MANDATE_EVIDENCE_TENANT_TABLES: tuple[str, ...] = (
    "depot_snapshots",
    "onsite_signature_events",
    "onsite_signature_challenges",
    "onsite_signature_evidence",
)
# Tables with own mandate_id + client_id (guard: mandate tenant + client).
MANDATE_BOUND_TENANT_TABLES: tuple[str, ...] = MANDATE_EVIDENCE_TENANT_TABLES + (
    "depot_check_analysis_snapshots",
    # E1 Nachhaltigkeitspraeferenzen (Dok. 106): neue Tabelle, PG-Guard in
    # Alembic f3a8c1e5b7d2 (gleiche Funktion mandate_evidence_tenant_from_mandate).
    "investment_preference_decisions",
    # H-179 L2/L3: PG-Guard in Alembic c7e1a9d3f5b2 (gleiche Funktion).
    "advice_rationales",
    "w033_client_declarations",
    # L2c (H-192): Berichtsnotiz-Versionen, PG-Guard in Alembic e2b7c4d9a1f3.
    "mandate_report_note_versions",
    # PK-33 (H-361): Gebuehrenvereinbarung je Mandat, PG-Guard in Alembic b4e7d2a9c6f1.
    "mandate_fee_agreements",
)
# Tables bound to a recommendation run (guard: tenant of the run's mandate).
RUN_BOUND_TENANT_TABLES: tuple[str, ...] = ("product_eligibility_overrides",)
ALL_TENANT_BOUND_TABLES: tuple[str, ...] = MANDATE_BOUND_TENANT_TABLES + RUN_BOUND_TENANT_TABLES
TENANT_ERROR = "MANDATE_EVIDENCE_TENANT_MISMATCH"
POSTGRES_FUNCTION_NAME = "mandate_evidence_tenant_from_mandate"
POSTGRES_RUN_FUNCTION_NAME = "run_evidence_tenant_from_run"
_RUN_TENANT_SUBQUERY = (
    "SELECT m.tenant_id FROM recommendation_runs r JOIN mandates m ON m.id = r.mandate_id "
    "WHERE r.id = {ref}.recommendation_run_id"
)


def guard_trigger_name(table: str) -> str:
    return f"trg_{table}_tenant_guard"


def tenant_index_name(table: str) -> str:
    return f"ix_{table}_tenant_id"


def sqlite_guard_trigger(table: str) -> str:
    if table in RUN_BOUND_TENANT_TABLES:
        return (
            f"CREATE TRIGGER IF NOT EXISTS {guard_trigger_name(table)} "
            f"BEFORE INSERT ON {table} FOR EACH ROW "
            f"WHEN NEW.tenant_id IS NOT ({_RUN_TENANT_SUBQUERY.format(ref='NEW')}) "
            f"BEGIN SELECT RAISE(ABORT, '{TENANT_ERROR}'); END"
        )
    return (
        f"CREATE TRIGGER IF NOT EXISTS {guard_trigger_name(table)} "
        f"BEFORE INSERT ON {table} FOR EACH ROW "
        f"WHEN NEW.tenant_id IS NOT (SELECT m.tenant_id FROM mandates m WHERE m.id = NEW.mandate_id) "
        f"OR EXISTS (SELECT 1 FROM mandates m WHERE m.id = NEW.mandate_id "
        f"AND m.client_id IS NOT NEW.client_id) "
        f"BEGIN SELECT RAISE(ABORT, '{TENANT_ERROR}'); END"
    )


def sqlite_no_update_trigger(table: str) -> str:
    """Append-only UPDATE guard, textually identical to the original DDL."""
    return (
        f"CREATE TRIGGER IF NOT EXISTS trg_{table}_no_update "
        f"BEFORE UPDATE ON {table} FOR EACH ROW "
        f"BEGIN SELECT RAISE(ABORT, '{table} is immutable'); END"
    )


def backfill_tenant_sql(table: str) -> str:
    if table in RUN_BOUND_TENANT_TABLES:
        return (
            f"UPDATE {table} SET tenant_id = ({_RUN_TENANT_SUBQUERY.format(ref=table)}) "
            f"WHERE tenant_id IS NULL"
        )
    return (
        f"UPDATE {table} SET tenant_id = (SELECT m.tenant_id FROM mandates m "
        f"WHERE m.id = {table}.mandate_id) WHERE tenant_id IS NULL"
    )


def backfill_source_sql(table: str) -> str:
    """Scalar subquery: the tenant a row of ``table`` derives from."""
    if table in RUN_BOUND_TENANT_TABLES:
        return _RUN_TENANT_SUBQUERY.format(ref=table)
    return f"SELECT m.tenant_id FROM mandates m WHERE m.id = {table}.mandate_id"


def quarantined_count_sql(table: str) -> str:
    return f"SELECT count(*) FROM {table} WHERE tenant_id IS NULL"


def _sqlite_columns(connection, table: str) -> set[str]:
    return {row[1] for row in connection.execute(text(f"PRAGMA table_info({table})")).all()}


def _sqlite_tables(connection) -> set[str]:
    return {
        row[0]
        for row in connection.execute(text("SELECT name FROM sqlite_master WHERE type = 'table'")).all()
    }


def _ready_tables(connection) -> list[str]:
    """Evidence tables that exist and carry ``tenant_id``, provided
    ``mandates.tenant_id`` exists (a trigger naming a missing column would
    break later ``ALTER TABLE`` statements)."""
    tables = _sqlite_tables(connection)
    if "mandates" not in tables or "tenant_id" not in _sqlite_columns(connection, "mandates"):
        return []
    return [
        table for table in ALL_TENANT_BOUND_TABLES
        if table in tables and "tenant_id" in _sqlite_columns(connection, table)
        and (table not in RUN_BOUND_TENANT_TABLES or "recommendation_runs" in tables)
    ]


def create_sqlite_guards_after_metadata_create(_metadata, connection, **_kw) -> None:
    """Metadata-level ``after_create`` hook (SQLite): runs after ALL tables of
    ``create_all`` exist (the evidence tables have no FK to ``mandates``)."""
    if connection.dialect.name != "sqlite":
        return
    for table in _ready_tables(connection):
        connection.execute(text(sqlite_guard_trigger(table)))


def ensure_sqlite_mandate_evidence_tenant_boundary(engine) -> dict[str, int]:
    """SQLite runtime patch (existing desktop DBs): backfill + guard triggers.

    Idempotent. Returns the number of quarantined rows per table (no
    derivable tenant, e.g. purged mandate); they are logged, never guessed.
    """
    quarantined: dict[str, int] = {}
    with engine.begin() as conn:
        for table in _ready_tables(conn):
            pending = conn.execute(text(
                f"SELECT count(*) FROM {table} WHERE tenant_id IS NULL "
                f"AND ({backfill_source_sql(table)}) IS NOT NULL"
            )).scalar()
            if pending:
                conn.execute(text(f"DROP TRIGGER IF EXISTS trg_{table}_no_update"))
                try:
                    conn.execute(text(backfill_tenant_sql(table)))
                finally:
                    conn.execute(text(sqlite_no_update_trigger(table)))
            conn.execute(text(sqlite_guard_trigger(table)))
            quarantined[table] = int(conn.execute(text(quarantined_count_sql(table))).scalar() or 0)
    if any(quarantined.values()):
        logger.warning(
            "PG-002: Mandats-Evidenz ohne ableitbaren Mandanten bleibt quarantaeniert "
            "(tenant_id NULL, unter RLS fuer keinen Mandanten sichtbar): %s",
            quarantined,
        )
    return quarantined


# ============================================================================
# H-226 B5f (AC-66, PG-002): die 30 bisher abgeleiteten Tabellen.
# ============================================================================
#
# H-226 B5f (AC-66, PG-002): eigene ``tenant_id`` fuer die 30 Tabellen mit
# Kunden- oder Mandatsbezug, die bisher nur ueber ihre Eltern getrennt waren.
#
# Je Tabelle gilt ein fester Ableitungsweg ``(Spalte, Elterntabelle)``; der
# Mandant kommt immer aus dem Eltern-Datensatz, nie aus der Anfrage:
#
# * **PostgreSQL:** BEFORE INSERT/UPDATE-Trigger ``pg002_tenant_from_parent``
#   (SECURITY INVOKER) liest ``tenant_id`` des Eltern-Datensatzes im selben
#   Schema unter der RLS des Aufrufers. Ein fremder oder fehlender Eltern-
#   Datensatz, oder eine abweichend mitgegebene ``tenant_id``, sperrt
#   (``PG002_TENANT_MISMATCH``, SQLSTATE 23514). Danach greifen FORCE RLS und
#   die strikte Policy (``ensure_postgres_rls_policies``; die Tabellen tragen
#   jetzt ``tenant_id`` und sind damit Teil des Plans).
# * **ORM (beide Dialekte):** ``before_insert``/``before_update`` fuellt eine
#   leere ``tenant_id`` aus dem Eltern-Datensatz, damit auch SQLite (ohne RLS)
#   den Wert fuehrt. Ein mitgegebener Wert wird nie ueberschrieben.
# * **Altbestand:** Rueckfuellung deterministisch aus den Eltern (Alembic bzw.
#   SQLite-Laufzeitpatch). Zeilen ohne ableitbaren Mandanten bleiben NULL:
#   quarantaeniert, unter RLS fuer niemanden sichtbar, nie geraten.
#
# Die Reihenfolge von ``TABLES`` fuellt Eltern vor Kindern
# (``risk_assessments`` vor den Antworten, ``recommendation_runs`` vor
# Positionen und Bestaenden).





PG002_TENANT_ERROR = "PG002_TENANT_MISMATCH"
PG002_FUNCTION_NAME = "pg002_tenant_from_parent"

# Tabelle -> (Ableitungsspalte, Elterntabelle). Eltern vor Kindern.
PG002_TABLES: dict[str, tuple[str, str]] = {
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

# Eingefroren (Alembic b2d8f4a6c1e3 fuehrt dieselben Literale).
PG002_FUNCTION = f"""CREATE OR REPLACE FUNCTION {PG002_FUNCTION_NAME}() RETURNS trigger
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
    RAISE EXCEPTION '{PG002_TENANT_ERROR}' USING ERRCODE = '23514';
  END IF;
  IF NEW.tenant_id IS NOT NULL AND NEW.tenant_id IS DISTINCT FROM derived THEN
    RAISE EXCEPTION '{PG002_TENANT_ERROR}' USING ERRCODE = '23514';
  END IF;
  NEW.tenant_id := derived;
  RETURN NEW;
END $$"""


def pg002_guard_name(table: str) -> str:
    return f"trg_{table}_pg002_tenant"


def pg002_trigger_sql(table: str) -> tuple[str, str]:
    column, parent = PG002_TABLES[table]
    return (
        f"DROP TRIGGER IF EXISTS {pg002_guard_name(table)} ON {table}",
        f"CREATE TRIGGER {pg002_guard_name(table)} BEFORE INSERT OR UPDATE OF {column}, tenant_id ON {table} "
        f"FOR EACH ROW EXECUTE FUNCTION {PG002_FUNCTION_NAME}('{parent}', '{column}')",
    )


def pg002_backfill_sql(table: str) -> str:
    column, parent = PG002_TABLES[table]
    return (
        f"UPDATE {table} SET tenant_id = (SELECT p.tenant_id FROM {parent} p WHERE p.id = {table}.{column}) "
        f"WHERE tenant_id IS NULL"
    )


def pg002_quarantined_sql(table: str) -> str:
    return f"SELECT count(*) FROM {table} WHERE tenant_id IS NULL"


# --- ORM: Mandant aus dem Eltern-Datensatz -------------------------------------

def _pg002_derive(mapper, connection, target) -> None:
    table = mapper.local_table.name
    if table not in PG002_TABLES:
        return
    column, parent = PG002_TABLES[table]
    # Nur fuellen, nie ueberschreiben: eine mitgegebene (auch falsche)
    # tenant_id entscheidet die Datenbank (PostgreSQL-Trigger sperrt), ein
    # Umhaengen an einen Eltern-Datensatz einer anderen Firma ebenso.
    if getattr(target, "tenant_id", None) is not None:
        return
    ref = getattr(target, column, None)
    if ref is None:
        return
    derived = connection.execute(text(f"SELECT tenant_id FROM {parent} WHERE id = :ref"), {"ref": ref}).scalar()
    if derived is not None:
        target.tenant_id = derived


def _pg002_create_pg_guards(metadata, connection, tables=(), **_kw) -> None:
    if connection.dialect.name != "postgresql":
        return
    created = [table.name for table in tables if table.name in PG002_TABLES]
    if not created:
        return
    connection.execute(text(PG002_FUNCTION))
    for name in created:
        for statement in pg002_trigger_sql(name):
            connection.execute(text(statement))


def register_tenant_derivation(base) -> None:
    """ORM-Ableitung fuer alle (auch spaeter gemappten) Modelle der 30
    Tabellen; bei ``create_all`` auf PostgreSQL zusaetzlich Funktion und
    Trigger. Idempotent je Prozess."""
    if getattr(base, "_pg002_registered", False):
        return
    base._pg002_registered = True
    event.listen(base, "before_insert", _pg002_derive, propagate=True)
    event.listen(base, "before_update", _pg002_derive, propagate=True)
    event.listen(base.metadata, "after_create", _pg002_create_pg_guards)


# --- SQLite-Laufzeitpatch fuer bestehende Desktop-Datenbanken -------------------

def _pg002_sqlite_update_blockers(conn, table: str) -> list[tuple[str, str]]:
    rows = conn.execute(text(
        "SELECT name, sql FROM sqlite_master WHERE type = 'trigger' AND tbl_name = :t AND sql IS NOT NULL"
    ), {"t": table}).all()
    return [(name, sql) for name, sql in rows if "BEFORE UPDATE" in sql.upper()]


def ensure_sqlite_pg002_tenant_direct(engine) -> dict[str, int]:
    """Idempotent: Spalte und Index ergaenzen, Altbestand aus den Eltern
    fuellen. Sperr-Trigger gegen UPDATE (append-only) werden nur um die
    Rueckfuellung herum entfernt und unveraendert wieder angelegt.
    Rueckgabe: quarantaenierte Zeilen je Tabelle."""
    quarantined: dict[str, int] = {}
    with engine.begin() as conn:
        existing = {row[0] for row in conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'table'"))}
        for table in PG002_TABLES:
            column, parent = PG002_TABLES[table]
            if table not in existing or parent not in existing:
                continue
            columns = {row[1] for row in conn.execute(text(f"PRAGMA table_info({table})"))}
            if column not in columns:
                continue
            if "tenant_id" not in columns:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN tenant_id TEXT"))
            conn.execute(text(f"CREATE INDEX IF NOT EXISTS ix_{table}_tenant_id ON {table} (tenant_id)"))
            # Sehr alte Datenbank: die Eltern-Tabelle fuehrt selbst noch keine
            # tenant_id (wird spaeter ergaenzt) -> Rueckfuellung im naechsten,
            # idempotenten Aufruf aus init_db.
            parent_columns = {row[1] for row in conn.execute(text(f"PRAGMA table_info({parent})"))}
            if "tenant_id" not in parent_columns:
                continue
            pending = conn.execute(text(
                f"SELECT count(*) FROM {table} WHERE tenant_id IS NULL AND "
                f"(SELECT p.tenant_id FROM {parent} p WHERE p.id = {table}.{column}) IS NOT NULL"
            )).scalar()
            if pending:
                blockers = _pg002_sqlite_update_blockers(conn, table)
                for name, _sql in blockers:
                    conn.execute(text(f'DROP TRIGGER IF EXISTS "{name}"'))
                try:
                    conn.execute(text(pg002_backfill_sql(table)))
                finally:
                    for _name, sql in blockers:
                        conn.execute(text(sql))
            quarantined[table] = int(conn.execute(text(pg002_quarantined_sql(table))).scalar() or 0)
    if any(quarantined.values()):
        logger.warning(
            "PG-002: Zeilen ohne ableitbaren Mandanten bleiben quarantaeniert (tenant_id NULL): %s",
            {t: n for t, n in quarantined.items() if n},
        )
    return quarantined
