"""E4-6 (Audit H-284, Lastprobe E-4): nach einem Pool-Timeout wartete ``get_db``
beim Aufraeumen ein zweites Mal auf eine Verbindung.

Ablauf vor dem Fix (PostgreSQL): die Anfrage wartet ``pool_timeout`` Sekunden
und bekommt ``sqlalchemy.exc.TimeoutError``. Im ``finally`` von ``get_db`` rief
``reset_tenant_context`` dann ``session.execute("RESET ...")`` auf -- die
Session haelt aber keine Verbindung, also holte sie sich eine neue und wartete
erneut ``pool_timeout`` Sekunden. Die 503 aus #1078 kam so erst nach bis zu
2 x 30 s.

Teil 1 stellt das ohne PostgreSQL nach: ein echter ``QueuePool`` der Groesse 1
auf SQLite, ``is_postgres_bind`` meldet PostgreSQL (nur dann laeuft das RESET).
Teil 2 prueft dasselbe und die Mandantentrennung auf echtem PostgreSQL
(``POSTGRES_TEST_DATABASE_URL``, sonst uebersprungen).
"""
from __future__ import annotations

import os
import sys
import time
from contextlib import closing
from pathlib import Path

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import QueuePool

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import database  # noqa: E402
import services.tenant_context as tenant_context  # noqa: E402
from core.middleware import install_exception_handlers  # noqa: E402
from database import get_db  # noqa: E402

POOL_TIMEOUT = 1.0
POSTGRES_URL = os.getenv("POSTGRES_TEST_DATABASE_URL")


class _Probe:
    """Zaehlt Verbindungsanforderungen an den Pool und zeichnet SQL auf."""

    def __init__(self, engine):
        self.engine = engine
        self.connect_attempts = 0
        self.statements: list[str] = []
        original = engine.connect

        def counting_connect(*args, **kwargs):
            self.connect_attempts += 1
            return original(*args, **kwargs)

        engine.connect = counting_connect  # Session holt Verbindungen ueber bind.connect()
        event.listen(engine, "before_cursor_execute", self._record)

    def _record(self, conn, cursor, statement, parameters, context, executemany):
        self.statements.append(statement)


def _wire(monkeypatch, engine) -> _Probe:
    factory = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    monkeypatch.setattr(database, "SessionLocal", factory)
    return _Probe(engine)


@pytest.fixture()
def tiny_pool(tmp_path, monkeypatch):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'pool.db'}", connect_args={"check_same_thread": False},
        poolclass=QueuePool, pool_size=1, max_overflow=0, pool_timeout=POOL_TIMEOUT,
    )
    # Nur auf PostgreSQL setzt reset_tenant_context die GUCs per SQL zurueck.
    monkeypatch.setattr(tenant_context, "is_postgres_bind", lambda bind: True)
    probe = _wire(monkeypatch, engine)
    try:
        yield probe
    finally:
        engine.dispose()


def _close(gen) -> float:
    started = time.perf_counter()
    gen.close()  # laeuft in das finally von get_db
    return time.perf_counter() - started


# --------------------------------------------------------------------------
# Teil 1: ohne PostgreSQL
# --------------------------------------------------------------------------


def test_cleanup_after_pool_timeout_does_not_wait_for_a_connection_again(tiny_pool):
    engine = tiny_pool.engine
    with closing(engine.raw_connection()):  # einzige Verbindung belegt (nicht ueber engine.connect gezaehlt)
        gen = get_db()
        db = next(gen)
        started = time.perf_counter()
        with pytest.raises(PoolTimeoutError):
            db.execute(text("SELECT 1"))
        first_wait = time.perf_counter() - started
        assert first_wait >= POOL_TIMEOUT * 0.9  # der eine, unvermeidbare Pool-Timeout
        assert tiny_pool.connect_attempts == 1
        assert tenant_context.session_holds_connection(db) is False

        cleanup = _close(gen)

    # Vor dem Fix: zweite Anforderung an den Pool und ein zweites Warten von POOL_TIMEOUT.
    assert tiny_pool.connect_attempts == 1
    assert cleanup < POOL_TIMEOUT / 2, f"Aufraeumen wartete {cleanup:.2f}s"


def test_http_503_arrives_after_one_pool_timeout_not_two(tiny_pool):
    app = FastAPI()
    install_exception_handlers(app)

    @app.get("/probe")
    def probe(db: Session = Depends(get_db)):
        db.execute(text("SELECT 1"))
        return {"ok": True}

    with TestClient(app, raise_server_exceptions=False) as client:
        assert client.get("/probe").status_code == 200  # Gegenprobe mit freiem Pool
        before = tiny_pool.connect_attempts
        with closing(tiny_pool.engine.raw_connection()):
            started = time.perf_counter()
            response = client.get("/probe")
            elapsed = time.perf_counter() - started
        assert response.status_code == 503, response.text
        assert response.headers["Retry-After"] == "5"
        assert tiny_pool.connect_attempts - before == 1
        assert POOL_TIMEOUT * 0.9 <= elapsed < POOL_TIMEOUT * 1.9, f"503 nach {elapsed:.2f}s"
        assert client.get("/probe").status_code == 200  # Pool wieder frei


def test_cleanup_still_resets_on_a_connection_the_session_holds(tiny_pool):
    """Gegenprobe: haelt die Session eine Verbindung, laeuft das RESET wie bisher."""
    gen = get_db()
    db = next(gen)
    db.execute(text("SELECT 1"))
    db.info["tenant_id"] = "firm-A"
    assert tenant_context.session_holds_connection(db) is True
    tiny_pool.statements.clear()

    _close(gen)

    assert tiny_pool.statements[:1] == [f"RESET {tenant_context.TENANT_GUC}"]
    assert tiny_pool.connect_attempts == 1
    assert "tenant_id" not in db.info


def test_cleanup_without_held_connection_clears_session_info_without_checkout(tiny_pool):
    """Nach einem Commit ist die Verbindung zurueck im Pool: kein neues Holen nur fuer ein RESET."""
    gen = get_db()
    db = next(gen)
    db.execute(text("SELECT 1"))
    db.commit()
    db.info["tenant_id"] = "firm-A"
    db.info["rls_bypass"] = True
    assert tenant_context.session_holds_connection(db) is False
    tiny_pool.statements.clear()

    _close(gen)

    assert tiny_pool.connect_attempts == 1
    assert tiny_pool.statements == []
    assert "tenant_id" not in db.info and "rls_bypass" not in db.info


def test_session_holds_connection_follows_the_transaction(tiny_pool):
    factory = database.SessionLocal
    with factory() as db:
        assert tenant_context.session_holds_connection(db) is False
        db.execute(text("SELECT 1"))
        assert tenant_context.session_holds_connection(db) is True
        with db.begin_nested():
            db.execute(text("SELECT 1"))
            assert tenant_context.session_holds_connection(db) is True
        assert tenant_context.session_holds_connection(db) is True
        db.rollback()
        assert tenant_context.session_holds_connection(db) is False
        db.execute(text("SELECT 1"))
        assert tenant_context.session_holds_connection(db) is True
        db.commit()
        assert tenant_context.session_holds_connection(db) is False


def test_default_reset_keeps_its_contract(tiny_pool):
    """Ohne ``acquire_connection=False`` bleibt ``reset_tenant_context`` unveraendert."""
    with database.SessionLocal() as db:
        try:
            tenant_context.reset_tenant_context(db)
        except Exception:
            pass  # SQLite kennt kein RESET; entscheidend ist der Versuch
    assert tiny_pool.connect_attempts == 1
    assert tiny_pool.statements[:1] == [f"RESET {tenant_context.TENANT_GUC}"]


# --------------------------------------------------------------------------
# Teil 2: echtes PostgreSQL
# --------------------------------------------------------------------------

_needs_pg = pytest.mark.skipif(
    not POSTGRES_URL,
    reason="POSTGRES_TEST_DATABASE_URL nicht gesetzt; ohne echtes Postgres nicht pruefbar",
)


@pytest.fixture()
def pg_tiny_pool(monkeypatch):
    pytest.importorskip("psycopg")
    assert POSTGRES_URL is not None
    engine = create_engine(POSTGRES_URL, pool_size=1, max_overflow=0, pool_timeout=POOL_TIMEOUT)
    tenant_context.attach_tenant_context_reset(engine)
    probe = _wire(monkeypatch, engine)
    try:
        yield probe
    finally:
        engine.dispose()


def _tenant_guc(db) -> str:
    return db.execute(text(f"SELECT coalesce(current_setting('{tenant_context.TENANT_GUC}', true), '')")).scalar_one()


@_needs_pg
def test_postgres_cleanup_after_pool_timeout_does_not_wait_again(pg_tiny_pool):
    engine = pg_tiny_pool.engine
    with closing(engine.raw_connection()):
        gen = get_db()
        db = next(gen)
        db.info["tenant_id"] = "firm-A"  # Kontext vorgemerkt, Verbindung nie erhalten
        with pytest.raises(PoolTimeoutError):
            db.execute(text("SELECT 1"))
        cleanup = _close(gen)
    assert pg_tiny_pool.connect_attempts == 1
    assert cleanup < POOL_TIMEOUT / 2, f"Aufraeumen wartete {cleanup:.2f}s"
    assert "tenant_id" not in db.info


@_needs_pg
@pytest.mark.parametrize("commit", [False, True], ids=["offene-transaktion", "nach-commit"])
def test_postgres_no_tenant_context_survives_the_request(pg_tiny_pool, commit):
    """Die eine Poolverbindung wird wiederverwendet: der naechste Request sieht keinen Mandanten."""
    gen = get_db()
    db = next(gen)
    tenant_context.set_tenant_context(db, "firm-A")
    assert _tenant_guc(db) == "firm-A"
    if commit:
        db.commit()
        assert tenant_context.session_holds_connection(db) is False
    _close(gen)

    gen = get_db()
    db = next(gen)
    try:
        assert _tenant_guc(db) == ""
        assert "tenant_id" not in db.info
    finally:
        gen.close()
