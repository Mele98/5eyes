"""K-26 / PG-Paritaet gegen ECHTES PostgreSQL: eine aktuelle CMA-Version je
Name und Firma (Revision a8c4e1f7d2b9).

Befund (Pruefung #1018): ``ux_cma_one_current`` gab es nur im SQLite-Rohschema;
auf PostgreSQL (Bankpfad, nur Alembic) konnten zwei Versionen desselben
Annahmensatzes gleichzeitig aktuell sein.

Geprueft:

* vor der Revision: zwei aktuelle Versionen gleichen Namens werden angenommen
  (der Befund), danach nicht mehr;
* doppelte aktuelle Versionen je (Firma, Name) brechen die Revision
  fail-closed mit der Liste ab, es entsteht kein Index, keine Zeile geht
  verloren; Doppelte in verschiedenen Firmen sind kein Abbruchgrund;
* nach dem Upgrade: global (tenant_id IS NULL) und je Firma eindeutig, zwei
  Firmen bzw. global und Firma mit gleichem Namen kollidieren nicht;
  abgeloeste und geloeschte Versionen liegen ausserhalb; der Fehler nennt den
  Indexnamen, den ``is_current_cma_name_violation`` auf 409 abbildet;
* ein vorhandener gleichnamiger Index ueber alle Firmen wird ersetzt;
* Downgrade stellt den frueheren Index (ueber alle Firmen) wieder her und
  bricht vor DDL ab, wenn dieser zulaessige Daten ablehnen wuerde (C297-02);
  erneutes Upgrade ist gruen.

Fremdschluessel (users/tenants) werden fuer die Probezeilen per
``session_replication_role = replica`` ausgesetzt; Unique-Indizes gelten davon
unberuehrt. Eigenes Schema je Test. Ohne ``POSTGRES_TEST_DATABASE_URL``
uebersprungen (CI-Job ``postgres-rls``).
"""
from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config as AlembicConfig
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError

POSTGRES_URL = os.getenv("POSTGRES_TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not POSTGRES_URL,
    reason="POSTGRES_TEST_DATABASE_URL nicht gesetzt; ohne echtes Postgres nicht pruefbar",
)

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from services.jurisdiction.resolve import is_current_cma_name_violation  # noqa: E402

REVISION = "a8c4e1f7d2b9"
PREVIOUS = "c25e7a3d9b16"  # Integration: hinter K-25c (MWST-Status der Firma)
TABLE = "capital_market_assumptions"
GLOBAL_INDEX = "ux_cma_one_current"
TENANT_INDEX = "ux_cma_one_current_tenant"
NOW = "2026-12-20T00:00:00.000Z"


def _qi(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


@pytest.fixture()
def pg_schema():
    pytest.importorskip("psycopg")
    assert POSTGRES_URL is not None
    schema = f"k26cma_{uuid.uuid4().hex[:12]}"
    admin = create_engine(POSTGRES_URL, future=True)
    with admin.begin() as conn:
        conn.execute(text(f"CREATE SCHEMA {_qi(schema)}"))
    sep = "&" if "?" in POSTGRES_URL else "?"
    scoped_url = f"{POSTGRES_URL}{sep}options=-csearch_path%3D{schema}"
    cfg = AlembicConfig(str(BACKEND_ROOT / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", scoped_url.replace("%", "%%"))
    cfg.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    engine = create_engine(scoped_url, future=True)
    try:
        yield cfg, engine, schema
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f"DROP SCHEMA {_qi(schema)} CASCADE"))
        admin.dispose()


def _cma(engine, row_id: str, name: str, tenant_id: str | None, *, current: int = 1, deleted: str | None = None):
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL session_replication_role = replica"))
        conn.execute(text(
            f"INSERT INTO {TABLE} (id, assumption_set_name, version, valid_from, is_current, tenant_id,"
            " created_by, created_at, updated_at, deleted_at)"
            " VALUES (:id, :name, 1, '2026-01-01', :cur, :tenant, 'u-1', :now, :now, :deleted)"
        ), {"id": row_id, "name": name, "cur": current, "tenant": tenant_id, "now": NOW, "deleted": deleted})


def _indexes(engine, schema: str) -> dict[str, str]:
    with engine.connect() as conn:
        return dict(conn.execute(
            text("SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = :s AND tablename = :t"
                 " AND indexname LIKE 'ux_cma_%'"),
            {"s": schema, "t": TABLE},
        ).all())


def _count(engine) -> int:
    with engine.connect() as conn:
        return conn.execute(text(f"SELECT count(*) FROM {TABLE}")).scalar()


def test_before_the_revision_postgres_accepts_two_current_versions(pg_schema):
    """Der Befund: ohne Revision haelt PostgreSQL die Invariante nicht."""
    cfg, engine, schema = pg_schema
    command.upgrade(cfg, PREVIOUS)
    assert _indexes(engine, schema) == {}
    _cma(engine, "c-1", "Standard", None)
    _cma(engine, "c-2", "Standard", None)
    assert _count(engine) == 2


@pytest.mark.parametrize("tenant_id, label", [(None, "(global)/Standard/2"), ("firm-a", "firm-a/Standard/2")])
def test_duplicate_current_versions_abort_the_upgrade(pg_schema, tenant_id, label):
    cfg, engine, schema = pg_schema
    command.upgrade(cfg, PREVIOUS)
    _cma(engine, "d-1", "Standard", tenant_id)
    _cma(engine, "d-2", "Standard", tenant_id)
    _cma(engine, "z-1", "Standard", "firm-z")
    with pytest.raises(RuntimeError) as caught:
        command.upgrade(cfg, REVISION)
    message = str(caught.value)
    assert "K-26-CMA-Migration abgebrochen" in message and label in message
    assert "firm-z" not in message
    assert _indexes(engine, schema) == {}
    assert _count(engine) == 3


def test_scoped_indexes_enforce_one_current_per_firm_and_round_trip(pg_schema):
    cfg, engine, schema = pg_schema
    command.upgrade(cfg, PREVIOUS)
    # Zulaessiger Bestand: gleicher Name global, in zwei Firmen, abgeloest, geloescht.
    _cma(engine, "g-1", "Standard", None)
    _cma(engine, "a-1", "Standard", "firm-a")
    _cma(engine, "b-1", "Standard", "firm-b")
    _cma(engine, "a-old", "Standard", "firm-a", current=0)
    _cma(engine, "a-del", "Standard", "firm-a", deleted=NOW)
    command.upgrade(cfg, REVISION)

    found = _indexes(engine, schema)
    assert set(found) == {GLOBAL_INDEX, TENANT_INDEX}
    assert "UNIQUE" in found[GLOBAL_INDEX] and "(assumption_set_name)" in found[GLOBAL_INDEX]
    assert "tenant_id IS NULL" in found[GLOBAL_INDEX]
    assert "UNIQUE" in found[TENANT_INDEX] and "(tenant_id, assumption_set_name)" in found[TENANT_INDEX]
    assert "tenant_id IS NOT NULL" in found[TENANT_INDEX]
    for definition in found.values():
        assert "is_current = 1" in definition and "deleted_at IS NULL" in definition

    for row_id, tenant_id, index_name in (("g-2", None, GLOBAL_INDEX), ("a-2", "firm-a", TENANT_INDEX)):
        with pytest.raises(IntegrityError) as caught:
            _cma(engine, row_id, "Standard", tenant_id)
        assert caught.value.orig.diag.constraint_name == index_name
        assert is_current_cma_name_violation(caught.value)
    _cma(engine, "c-1", "Standard", "firm-c")  # neue Firma, gleicher Name: kein Konflikt
    assert _count(engine) == 6

    # C297-02: die Altdefinition (ein aktueller Name ueber alle Firmen) wuerde
    # diesen zulaessigen Bestand ablehnen -> Abbruch vor DDL, nichts geaendert.
    with pytest.raises(RuntimeError, match="K-26-CMA-Downgrade abgebrochen.*Standard/4"):
        command.downgrade(cfg, PREVIOUS)
    assert set(_indexes(engine, schema)) == {GLOBAL_INDEX, TENANT_INDEX}
    assert _count(engine) == 6
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL session_replication_role = replica"))
        conn.execute(text(f"DELETE FROM {TABLE} WHERE id IN ('a-1', 'b-1', 'c-1')"))
    command.downgrade(cfg, PREVIOUS)
    found = _indexes(engine, schema)
    assert set(found) == {GLOBAL_INDEX}
    assert "(assumption_set_name)" in found[GLOBAL_INDEX] and "tenant_id" not in found[GLOBAL_INDEX]
    with pytest.raises(IntegrityError):  # frueherer Schutz greift wieder
        _cma(engine, "a-9", "Standard", "firm-a")
    command.upgrade(cfg, "head")
    assert set(_indexes(engine, schema)) == {GLOBAL_INDEX, TENANT_INDEX}


def test_pre_existing_cross_firm_index_is_replaced(pg_schema):
    """Idempotent: ein gleichnamiger Index ueber alle Firmen (z.B. von Hand
    angelegt) bleibt nicht stehen."""
    cfg, engine, schema = pg_schema
    command.upgrade(cfg, PREVIOUS)
    with engine.begin() as conn:
        conn.execute(text(
            f"CREATE UNIQUE INDEX {GLOBAL_INDEX} ON {TABLE}(assumption_set_name)"
            " WHERE is_current = 1 AND deleted_at IS NULL"
        ))
    command.upgrade(cfg, REVISION)
    found = _indexes(engine, schema)
    assert "tenant_id IS NULL" in found[GLOBAL_INDEX]
    _cma(engine, "a-1", "Standard", "firm-a")
    _cma(engine, "b-1", "Standard", "firm-b")
    assert _count(engine) == 2
