"""D1-6 (H-328 P0-2a/P1-6): Schema der NAV-Historie und ISIN je Tenant.

* Alembic ``f2a6c9e4b8d1`` ist der einzige Kopf, Auf- und Abbau laufen sauber
  und legen dieselben Spalten an wie das ORM.
* Alle vier Tabellen sind als strikt tenant-gebunden registriert (RLS-Inventar).
* ``products.isin`` ist je Tenant eindeutig, nie global: der alte globale Index
  einer bestehenden Desktop-Datenbank wird beim Start entfernt, zwei Firmen
  fuehren dieselbe ISIN, eine Firma nicht zweimal.
"""
from __future__ import annotations
from tests.alembic_head import ALEMBIC_HEAD

import sqlite3
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from models.nav_history import FundNavCalendarPeriod, FundNavImportBatch, FundNavPoint, FundNavSeries  # noqa: E402

TABLES = {m.__tablename__: m for m in (FundNavSeries, FundNavCalendarPeriod, FundNavPoint, FundNavImportBatch)}


def test_single_head_and_migration_round_trip(tmp_path):
    from alembic import command
    from alembic.script import ScriptDirectory

    from tests.h10_support import alembic_cfg

    script = ScriptDirectory.from_config(alembic_cfg("sqlite://"))
    assert script.get_heads() == [ALEMBIC_HEAD]  # Kopf und Kette: tests/alembic_head.py
    # int4d: linear d3b9 -> e7b2 (#1190) -> e8f1 (#1176) -> f2a6 (#1184).
    assert script.get_revision("f2a6c9e4b8d1").down_revision == "e8f1c5a9d3b6"
    path = tmp_path / "d1_6.db"
    cfg = alembic_cfg(f"sqlite:///{path}")
    command.upgrade(cfg, "head")
    engine = create_engine(f"sqlite:///{path}")
    inspector = inspect(engine)
    for name, model in TABLES.items():
        assert {c["name"] for c in inspector.get_columns(name)} == set(model.__table__.columns.keys()), name
    engine.dispose()
    assert _product_indexes(path) >= {"ux_products_tenant_isin_active"}
    assert "ux_products_isin_active" not in _product_indexes(path)
    command.downgrade(cfg, "e8f1c5a9d3b6")
    engine = create_engine(f"sqlite:///{path}")
    inspector = inspect(engine)
    assert not any(inspector.has_table(name) for name in TABLES)
    engine.dispose()
    assert "ux_products_tenant_isin_active" not in _product_indexes(path)
    command.upgrade(cfg, "head")


def _product_indexes(path) -> set[str]:
    # Ausdrucksindex (COALESCE): SQLAlchemy-Reflexion auf SQLite ueberspringt
    # ihn, deshalb direkt aus sqlite_master.
    with sqlite3.connect(path) as conn:
        return {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='products'")}


def test_tables_are_strictly_tenant_bound():
    from services import tenant_scope_inventory as inventory

    for name, model in TABLES.items():
        assert name in inventory.TENANT_DIRECT_TABLES, name
        assert model.__table__.columns["tenant_id"].nullable is False, name
    source = (BACKEND_ROOT / "alembic" / "versions" / "f2a6c9e4b8d1_fund_nav_history_import.py").read_text("utf-8")
    assert "FORCE ROW LEVEL SECURITY" in source and "CREATE POLICY tenant_isolation" in source


def _boot(tmp_path, monkeypatch, legacy: bool):
    import database as db_module

    path = tmp_path / ("legacy.db" if legacy else "fresh.db")
    db_module.bootstrap_sqlite_schema(db_path=path, schema_path=BACKEND_ROOT / "ares_schema.sql")
    # Frisches Bootstrap-Schema: kein globaler Index mehr. Stand vor D1-6:
    # der globale ISIN-Index aus dem alten Bootstrap-Schema.
    assert "ux_products_isin_active" not in _product_indexes(path)
    if legacy:
        with sqlite3.connect(path) as conn:
            conn.execute("CREATE UNIQUE INDEX ux_products_isin_active ON products(isin) "
                         "WHERE isin IS NOT NULL AND deleted_at IS NULL")
    engine = create_engine(f"sqlite:///{path}")
    monkeypatch.setattr(db_module, "engine", engine)
    db_module.ensure_runtime_columns()
    engine.dispose()
    return path


def _insert(conn, pid, tenant, isin="CH9990001115"):
    conn.execute("INSERT INTO products (id, tenant_id, isin, product_name, product_type, asset_class, currency) "
                 "VALUES (?, ?, ?, ?, 'Fonds', 'Obligationen', 'CHF')", (pid, tenant, isin, f"Fonds {pid}"))


@pytest.mark.parametrize("legacy", [False, True])
def test_isin_unique_per_tenant_not_global(tmp_path, monkeypatch, legacy):
    path = _boot(tmp_path, monkeypatch, legacy)
    names = _product_indexes(path)
    assert "ux_products_tenant_isin_active" in names and "ux_products_isin_active" not in names
    with sqlite3.connect(path) as conn:
        _insert(conn, "p-a", "t-a")
        _insert(conn, "p-b", "t-b")  # andere Firma, gleiche ISIN
        _insert(conn, "p-g", None)  # gemeinsamer Katalog
        with pytest.raises(sqlite3.IntegrityError):
            _insert(conn, "p-a2", "t-a")
        with pytest.raises(sqlite3.IntegrityError):
            _insert(conn, "p-g2", None)
        conn.execute("UPDATE products SET deleted_at = '2026-12-27' WHERE id = 'p-a'")
        _insert(conn, "p-a3", "t-a")  # geloeschte Zeile zaehlt nicht


def test_product_create_reports_a_neutral_conflict_only_in_the_visible_scope():
    source = (BACKEND_ROOT / "routers" / "review.py").read_text("utf-8")
    body = source.split("def _visible_isin_conflict", 1)[1].split("\ndef ", 1)[0]
    assert "Product.tenant_id == tenant_id, Product.tenant_id.is_(None)" in body
    assert source.count("_visible_isin_conflict(db,") == 2
    assert "Product.isin == body.isin, Product.deleted_at.is_(None),\n        ).first()" not in source
