"""H-226 B5f (AC-66, PG-002): Vertrag ohne PostgreSQL.

* ORM fuellt eine leere tenant_id aus dem Eltern-Datensatz (SQLite fuehrt den
  Wert damit auch ohne RLS) und ueberschreibt nie einen mitgegebenen Wert;
* der SQLite-Laufzeitpatch ergaenzt Spalte und Index auf Altbestand, fuellt
  aus den Eltern, laesst UPDATE-Sperr-Trigger (append-only) unveraendert
  stehen und meldet Zeilen ohne Eltern als quarantaeniert;
* die Migration fuehrt dieselben eingefrorenen Werte wie der Kern;
* das Inventar fuehrt alle 30 Tabellen als tenant_direct, der Rueckstand ist leer;
* tenant_id ist in keinem Beratungs-Hash (Kind-Hash des Beratungsentscheids).
"""
from __future__ import annotations

import importlib.util
import sqlite3
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from core import mandate_evidence_tenant_boundary as pg002
from services.postgres_rls import import_tenant_models

BACKEND = Path(__file__).resolve().parents[1]
NOW = "2026-12-07T20:00:00.000Z"


@pytest.fixture()
def sqlite_db(tmp_path):
    import_tenant_models()
    from database import Base

    engine = create_engine(f"sqlite:///{tmp_path / 'b5f.db'}")
    Base.metadata.create_all(engine)
    from tests.test_tenant_database_boundary import _raw_insert

    with engine.begin() as conn:
        for tid in ("t-a", "t-b"):
            _raw_insert(conn, "tenants", id=tid, display_name=tid, slug=tid)
            _raw_insert(conn, "users", id=f"adv-{tid}", username=f"adv-{tid}", tenant_id=tid, role="advisor")
            _raw_insert(conn, "clients", id=f"k-{tid}", client_number=f"N-{tid}", tenant_id=tid,
                        advisor_id=f"adv-{tid}")
    yield engine
    engine.dispose()


def test_orm_fills_an_empty_tenant_and_never_overwrites_a_given_one(sqlite_db):
    from models.wealth import Cashflow

    with Session(bind=sqlite_db) as db:
        db.add(Cashflow(id="cf-a", client_id="k-t-a", cashflow_type="Income", label="a", amount_rappen=1,
                        created_at=NOW, updated_at=NOW))
        db.add(Cashflow(id="cf-x", client_id="k-t-a", tenant_id="t-b", cashflow_type="Income", label="x",
                        amount_rappen=1, created_at=NOW, updated_at=NOW))
        db.commit()
        rows = dict(db.execute(text("SELECT id, tenant_id FROM cashflows")).all())
    # Ein mitgegebener Wert bleibt stehen (unter PostgreSQL sperrt ihn der Trigger).
    assert rows == {"cf-a": "t-a", "cf-x": "t-b"}


def test_sqlite_patch_adds_column_backfills_and_keeps_append_only_guards(tmp_path):
    path = tmp_path / "legacy.db"
    with sqlite3.connect(path) as conn:
        conn.executescript("""
            CREATE TABLE clients (id TEXT PRIMARY KEY, tenant_id TEXT);
            CREATE TABLE client_opt_history (id TEXT PRIMARY KEY, client_id TEXT NOT NULL, notes TEXT);
            CREATE TRIGGER trg_client_opt_history_no_update BEFORE UPDATE ON client_opt_history
            BEGIN SELECT RAISE(ABORT, 'append-only'); END;
            INSERT INTO clients VALUES ('k-a', 't-a');
            INSERT INTO client_opt_history VALUES ('o-1', 'k-a', NULL), ('o-2', 'verwaist', NULL);
        """)
    engine = create_engine(f"sqlite:///{path}")
    try:
        quarantined = pg002.ensure_sqlite_pg002_tenant_direct(engine)
        assert quarantined == {"client_opt_history": 1}
        assert pg002.ensure_sqlite_pg002_tenant_direct(engine) == {"client_opt_history": 1}  # idempotent
        with engine.connect() as conn:
            rows = dict(conn.execute(text("SELECT id, tenant_id FROM client_opt_history")).all())
            trigger = conn.execute(text("SELECT sql FROM sqlite_master WHERE name = "
                                        "'trg_client_opt_history_no_update'")).scalar()
            index = conn.execute(text("SELECT 1 FROM sqlite_master WHERE name = "
                                      "'ix_client_opt_history_tenant_id'")).scalar()
        assert rows == {"o-1": "t-a", "o-2": None}
        assert trigger and "RAISE(ABORT, 'append-only')" in trigger and index == 1
        with pytest.raises(Exception, match="append-only"), engine.begin() as conn:
            conn.execute(text("UPDATE client_opt_history SET notes = 'x'"))
    finally:
        engine.dispose()


def test_migration_carries_the_frozen_core_literals():
    path = BACKEND / "alembic" / "versions" / "b2d8f4a6c1e3_pg002_tenant_direct_30_tables.py"
    spec = importlib.util.spec_from_file_location("_pg002_migration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.TABLES == pg002.PG002_TABLES
    assert module.PG_FUNCTION == pg002.PG002_FUNCTION
    assert module.PG_FUNCTION_NAME == pg002.PG002_FUNCTION_NAME
    assert [module._backfill(t) for t in module.TABLES] == [pg002.pg002_backfill_sql(t) for t in pg002.PG002_TABLES]


def test_parents_are_filled_before_their_children():
    order = list(pg002.PG002_TABLES)
    for table, (_column, parent) in pg002.PG002_TABLES.items():
        if parent in pg002.PG002_TABLES:
            assert order.index(parent) < order.index(table), (parent, table)


def test_inventory_lists_all_30_tables_as_tenant_direct_and_backlog_is_empty():
    from services import tenant_scope_inventory as inventory

    classes = inventory.classification()
    assert len(pg002.PG002_TABLES) == 30
    assert {classes[t] for t in pg002.PG002_TABLES} == {inventory.TENANT_DIRECT}
    assert inventory.TENANT_DERIVED_BACKLOG == {}


def test_pg_function_guards_foreign_missing_and_spoofed_tenants():
    sql = pg002.PG002_FUNCTION
    assert "SECURITY INVOKER" in sql and "TG_TABLE_SCHEMA" in sql
    assert sql.count("RAISE EXCEPTION 'PG002_TENANT_MISMATCH' USING ERRCODE = '23514'") == 2
    assert "IS DISTINCT FROM derived" in sql
    for table, (column, _parent) in pg002.PG002_TABLES.items():
        assert f"BEFORE INSERT OR UPDATE OF {column}, tenant_id ON {table}" in pg002.pg002_trigger_sql(table)[1]


def test_tenant_id_is_never_part_of_an_advisory_child_hash():
    from models.allocation import TargetAllocation
    from models.review import RecommendationPosition, RecommendationRun
    from services.advisory_decision_envelope import _columns

    for model in (TargetAllocation, RecommendationRun, RecommendationPosition):
        assert "tenant_id" in model.__table__.c and "tenant_id" not in _columns(model)
