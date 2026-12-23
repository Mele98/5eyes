"""Codex H-287 (B9) gegen ECHTES PostgreSQL mit RLS: Produktpflege des
Portfolio Managements bei zwei Firmen.

Der Einfirmentest belegte die Mehrfirmensicht nicht. Hier: vollstaendige
Alembic-Kette, ``ensure_postgres_rls_policies`` wie ``database.init_db()``,
eine unprivilegierte Anwendungsrolle (kein Superuser, kein BYPASSRLS, nicht
Owner) und je Firma ein eigenes, ein fremdes und ein globales synthetisches
Produkt. Geprueft werden die Lese- und Schreibwege der Produktpflege
(``routers.review``) als Portfolio Management jeder Firma:

* Sicht: eigene und globale Produkte, nie die der anderen Firma -- auch ohne
  den Tenant-Filter der Anwendung (RLS als zweite Linie);
* Schreiben: eigenes Produkt ja; fremdes 404 und per SQL 0 Zeilen; globales
  im Mehrfirmenbetrieb 403;
* Rolle: Produktpflege erlaubt, Wechselkurse gesperrt.

Ohne ``POSTGRES_TEST_DATABASE_URL`` uebersprungen (CI-Job ``postgres-rls``).
"""
from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from alembic import command
from alembic.config import Config as AlembicConfig
from fastapi import HTTPException
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

POSTGRES_URL = os.getenv("POSTGRES_TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not POSTGRES_URL,
    reason="POSTGRES_TEST_DATABASE_URL nicht gesetzt; ohne echtes Postgres nicht pruefbar",
)

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from config import settings  # noqa: E402
from models.review import Product  # noqa: E402
from routers import review  # noqa: E402
from services import auth  # noqa: E402
from services.postgres_rls import ensure_postgres_rls_policies  # noqa: E402
from services.tenant_context import attach_tenant_context_reset, set_tenant_context  # noqa: E402

NOW = "2026-12-17T08:00:00.000Z"
FIRM_A, FIRM_B = "h287-firm-a", "h287-firm-b"
PRODUCTS = {"p-a": FIRM_A, "p-b": FIRM_B, "p-g": None}


def _qi(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


@pytest.fixture(scope="module")
def ctx():
    pytest.importorskip("psycopg")
    assert POSTGRES_URL is not None
    token = uuid.uuid4().hex[:12]
    schema, role, password = f"h287b9_{token}", f"h287b9_app_{token}", f"pw_{token}"
    admin_engine = create_engine(POSTGRES_URL, future=True)
    with admin_engine.begin() as conn:
        conn.execute(text(f"CREATE SCHEMA {_qi(schema)}"))
        conn.execute(text(f"CREATE ROLE {_qi(role)} LOGIN PASSWORD '{password}'"))
    separator = "&" if "?" in POSTGRES_URL else "?"
    scoped_url = f"{POSTGRES_URL}{separator}options=-csearch_path%3D{schema}"
    cfg = AlembicConfig(str(BACKEND_ROOT / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", scoped_url.replace("%", "%%"))
    cfg.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    scoped_admin = create_engine(scoped_url, future=True)
    app_engine = create_engine(
        make_url(scoped_url).set(username=role, password=password).render_as_string(hide_password=False),
        future=True, pool_size=1, max_overflow=0)
    attach_tenant_context_reset(app_engine)
    try:
        command.upgrade(cfg, "head")
        with scoped_admin.begin() as conn:
            ensure_postgres_rls_policies(conn)
            # Fremdschluessel (tenants) fuer die drei Probezeilen aussetzen; RLS gilt davon unberuehrt.
            conn.execute(text("SET session_replication_role = replica"))
            for product_id, tenant_id in PRODUCTS.items():
                conn.execute(text(
                    "INSERT INTO products (id, product_name, product_type, asset_class, currency, ter_bps, "
                    "is_active, tenant_id, created_at, updated_at) VALUES (:id, :name, 'Fonds', 'Aktien', 'CHF', "
                    "25, 1, :tenant, :now, :now)"),
                    {"id": product_id, "name": f"Testfonds {product_id}", "tenant": tenant_id, "now": NOW})
            conn.execute(text("SET session_replication_role = origin"))
            conn.execute(text(f"GRANT USAGE ON SCHEMA {_qi(schema)} TO {_qi(role)}"))
            conn.execute(text(
                f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {_qi(schema)} TO {_qi(role)}"))
            flags = conn.execute(text(
                "SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = :r"), {"r": role}).one()
            assert tuple(flags) == (False, False)
        yield {"app": app_engine, "admin": scoped_admin}
    finally:
        app_engine.dispose()
        scoped_admin.dispose()
        with admin_engine.begin() as conn:
            conn.execute(text(f"DROP SCHEMA IF EXISTS {_qi(schema)} CASCADE"))
            conn.execute(text(f"DROP OWNED BY {_qi(role)}"))
            conn.execute(text(f"DROP ROLE IF EXISTS {_qi(role)}"))
        admin_engine.dispose()


def _pm(tenant_id: str) -> SimpleNamespace:
    return SimpleNamespace(id=f"pm-{tenant_id}", role="portfolio_management", tenant_id=tenant_id,
                           full_name="Portfolio Management (Test)", email=None)


@pytest.mark.parametrize("own_firm, own, foreign", [(FIRM_A, "p-a", "p-b"), (FIRM_B, "p-b", "p-a")])
def test_portfolio_management_of_each_firm_reads_and_writes_only_its_own_products(
        ctx, monkeypatch, own_firm, own, foreign):
    monkeypatch.setattr(settings, "strict_tenant_isolation", True)
    pm = _pm(own_firm)
    assert auth.require_product_data_manager(pm) is pm
    with pytest.raises(HTTPException) as fx:
        auth.require_fx_rate_writer_role(pm)
    assert fx.value.status_code == 403
    db = sessionmaker(bind=ctx["app"])()
    try:
        set_tenant_context(db, own_firm)
        assert {p.id for p in review._active_products_query(db, tenant_id=own_firm)} == {own, "p-g"}
        # RLS als zweite Linie: auch ohne den Filter der Anwendung keine fremde Zeile.
        assert {p.id for p in db.query(Product).all()} == {own, "p-g"}
        assert review._get_product_or_404(own, db, pm).id == own
        for lookup in (review._get_product_or_404, review._get_product_for_write_or_404):
            with pytest.raises(HTTPException) as missing:
                lookup(foreign, db, pm)
            assert missing.value.status_code == 404
        with pytest.raises(HTTPException) as global_write:
            review._get_product_for_write_or_404("p-g", db, pm)
        assert global_write.value.status_code == 403
        assert db.execute(text("UPDATE products SET ter_bps = 99 WHERE id = :i"), {"i": foreign}).rowcount == 0
        assert db.execute(text("UPDATE products SET ter_bps = 99 WHERE id = 'p-g'")).rowcount == 0
        review._get_product_for_write_or_404(own, db, pm).ter_bps = 31
        db.commit()
    finally:
        db.rollback()
        db.close()
    with ctx["admin"].connect() as conn:
        stored = dict(conn.execute(text("SELECT id, ter_bps FROM products")).all())
    assert stored[own] == 31 and stored["p-g"] == 25 and stored[foreign] in (25, 31)
    assert 99 not in stored.values()
