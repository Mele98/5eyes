"""E-4 (Audit H-284, Lastprobe): erschoepfter Verbindungspool -> 503 statt 500.

Live-Befund auf PostgreSQL: haengt die Datenbank (oder fragen mehr Clients an,
als der Pool Verbindungen hat), wartete die 16. Anfrage 30 s und bekam dann
``500 Interner Serverfehler``; im Log stand der Traceback von
``sqlalchemy.exc.TimeoutError``. Hier mit einem echten ``QueuePool`` der
Groesse 1 nachgestellt: die einzige Verbindung ist belegt, die Anfrage laeuft
in den Pool-Timeout.
"""
from __future__ import annotations

import datetime
import logging
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import QueuePool

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from database import Base, get_db  # noqa: E402
from main import app  # noqa: E402
from models.users import User  # noqa: E402
from services.auth import get_current_user  # noqa: E402


def _now() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat().replace("+00:00", "Z")


@pytest.fixture()
def tiny_pool_engine(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'pool.db'}", connect_args={"check_same_thread": False},
        poolclass=QueuePool, pool_size=1, max_overflow=0, pool_timeout=0.2,
    )
    Base.metadata.create_all(bind=engine)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture()
def api(tiny_pool_engine):
    factory = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=tiny_pool_engine)
    advisor = User(id="user-e4-pool", username="advisor-e4", password_hash="h", full_name="Beraterin Probe",
                   role="advisor", is_active=1, created_at=_now(), updated_at=_now())

    def override_db():
        with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = lambda: advisor
    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            yield client
    finally:
        app.dependency_overrides.clear()


def test_free_pool_answers_normally(api):
    """Gegenprobe: derselbe Aufruf mit freier Verbindung ist kein 503."""
    response = api.get("/clients")
    assert response.status_code == 200, response.text


def test_pool_is_really_exhausted_while_the_connection_is_held(tiny_pool_engine):
    """Gegenprobe: der Aufbau erzeugt wirklich den Pool-Timeout von SQLAlchemy."""
    with tiny_pool_engine.connect():
        with pytest.raises(PoolTimeoutError):
            tiny_pool_engine.connect()


def test_exhausted_pool_is_a_503_with_retry_after_and_german_message(api, tiny_pool_engine, caplog):
    with tiny_pool_engine.connect():  # einzige Verbindung belegt
        with caplog.at_level(logging.WARNING, logger="core.middleware"):
            response = api.get("/clients")
    assert response.status_code == 503, response.text  # vor dem Fix: 500
    assert response.headers["Retry-After"] == "5"
    body = response.json()
    assert body["detail"] == {
        "reason_code": "DB_POOL_EXHAUSTED",
        "message": "Der Server ist vorübergehend ausgelastet. Bitte in einigen Sekunden erneut versuchen.",
    }
    assert body["request_id"] == response.headers["X-Request-ID"]
    # Keine Interna nach aussen (SQLAlchemy nennt Poolgroesse und Ueberlauf im Fehlertext).
    assert "QueuePool" not in response.text and "overflow" not in response.text
    # Genau eine Warnzeile, kein Traceback einer "unbehandelten Ausnahme".
    lines = [r for r in caplog.records if "Verbindungspool" in r.getMessage()]
    assert len(lines) == 1 and lines[0].exc_info is None
    assert not [r for r in caplog.records if "Unhandled exception" in r.getMessage()]


def test_after_release_the_same_request_succeeds_again(api, tiny_pool_engine):
    with tiny_pool_engine.connect():
        assert api.get("/clients").status_code == 503
    assert api.get("/clients").status_code == 200
