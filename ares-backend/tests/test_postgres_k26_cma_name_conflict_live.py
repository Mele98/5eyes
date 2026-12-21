"""K-26 / Codex H-287 (17.12.) gegen ECHTES PostgreSQL: der Namenskonflikt
eines Annahmensatzes endet auch dann als 409, wenn ihn erst der Index meldet.

Befund (C-H283-13-04): Vorpruefung (``current_cma_name_conflict``) und Commit
laufen getrennt. Zwei gleichzeitige Freigaben -- oder eine aktuelle Zeile, die
die Sitzung nicht sieht -- bestehen die Vorpruefung; der Index
``ux_cma_one_current`` loest erst beim Schreiben aus. Ohne gezielte Abbildung
war das ein 500.

Hier ein echtes Rennen, ohne Attrappe: eine zweite Verbindung haelt die
kollidierende aktuelle Zeile in einer OFFENEN Transaktion. Die Anfrage sieht
sie in der Vorpruefung nicht (READ COMMITTED), ihr Schreibzugriff wartet am
Index; nach dem Commit der zweiten Verbindung meldet PostgreSQL 23505.
Gegenprobe: bricht die zweite Verbindung ab, gelingt die Anfrage (200).

Den Index legt seit a8c4e1f7d2b9 die Alembic-Kette an (je Firma; globale
Zeilen mit ``tenant_id IS NULL`` ueber ``ux_cma_one_current``). Der Test
verlangt ihn aus der Migration und prueft die Fehlerabbildung an der echten
psycopg-Meldung; Geltungsbereich und Migration selbst:
test_postgres_k26_cma_current_index_live.py.

Ohne ``POSTGRES_TEST_DATABASE_URL`` uebersprungen; im CI-Job ``postgres-rls``
Pflicht.
"""
from __future__ import annotations

import os
import sys
import threading
import time
import uuid
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

POSTGRES_URL = os.getenv("POSTGRES_TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not POSTGRES_URL,
    reason="POSTGRES_TEST_DATABASE_URL nicht gesetzt; ohne echtes Postgres nicht pruefbar",
)

BACKEND_ROOT = Path(__file__).resolve().parents[1]
for _path in (str(BACKEND_ROOT), str(BACKEND_ROOT / "tests")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from tests.test_postgres_mandate_evidence_tenant_boundary_live import _qi, _scoped_url  # noqa: E402

NOW = "2026-12-18T09:00:00.000Z"


def _today() -> str:
    """Heute -- die Freigabe verlangt einen heute wirksamen Annahmensatz."""
    return date.today().isoformat()


ADMIN = "k26-pg-admin"
INSERT_CMA = text(
    "INSERT INTO capital_market_assumptions "
    "(id, assumption_set_name, version, valid_from, is_current, jurisdiction, equity_intl_return_bps, "
    " created_by, created_at, updated_at) "
    "VALUES (:id, :name, 1, :valid_from, :is_current, :jurisdiction, 500, :created_by, :now, :now)"
)


@pytest.fixture()
def pg(monkeypatch):
    pytest.importorskip("psycopg")
    import database as db_module
    from database import get_db, init_db
    from main import app
    from models.users import User
    from services.auth import get_current_user

    assert POSTGRES_URL is not None
    schema = f"k26_{uuid.uuid4().hex[:12]}"
    admin_engine = create_engine(POSTGRES_URL, future=True)
    with admin_engine.begin() as conn:
        conn.execute(text(f"CREATE SCHEMA {_qi(schema)}"))
    engine = create_engine(_scoped_url(POSTGRES_URL, schema), future=True)
    monkeypatch.setattr(db_module, "engine", engine)
    try:
        init_db(engine)
        with engine.connect() as conn:
            assert conn.execute(text(
                "SELECT count(*) FROM pg_indexes WHERE schemaname = :s AND indexname = 'ux_cma_one_current'"
            ), {"s": schema}).scalar() == 1, "ux_cma_one_current fehlt nach alembic upgrade head"
        factory = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
        with factory() as session:
            session.add(User(id=ADMIN, username=ADMIN, password_hash="x", full_name="K26 PG Admin",
                             role="admin", is_active=1, tenant_id="main", created_at=NOW, updated_at=NOW))
            session.commit()
            user = session.get(User, ADMIN)

        def override_get_db():
            db = factory()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[get_db] = override_get_db
        app.dependency_overrides[get_current_user] = lambda: user
        yield {"engine": engine, "client": TestClient(app, raise_server_exceptions=False), "schema": schema}
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
        with admin_engine.begin() as conn:
            conn.execute(text(f"DROP SCHEMA IF EXISTS {_qi(schema)} CASCADE"))
        admin_engine.dispose()


def _current(engine, name: str) -> list[str]:
    with engine.connect() as conn:
        return [row[0] for row in conn.execute(text(
            "SELECT id FROM capital_market_assumptions "
            "WHERE assumption_set_name = :name AND is_current = 1 AND deleted_at IS NULL ORDER BY id"
        ), {"name": name})]


def _race(pg, request, *, name: str, winner_commits: bool):
    """``request`` laeuft, waehrend eine zweite Verbindung die kollidierende
    aktuelle Zeile in einer offenen Transaktion haelt. Erst wenn die Anfrage
    nachweislich am Index wartet, schliesst die zweite Verbindung ab."""
    engine = pg["engine"]
    winner_id = f"k26-gewinner-{uuid.uuid4().hex[:8]}"
    result: dict = {}
    winner = engine.connect()
    try:
        transaction = winner.begin()
        winner.execute(INSERT_CMA, {"id": winner_id, "name": name, "valid_from": _today(), "is_current": 1,
                                    "jurisdiction": "AT", "created_by": ADMIN, "now": NOW})
        worker = threading.Thread(target=lambda: result.update(response=request()), daemon=True)
        worker.start()
        deadline = time.monotonic() + 30
        waiting = 0
        while time.monotonic() < deadline and not waiting and worker.is_alive():
            with engine.connect() as probe:
                waiting = probe.execute(text(
                    "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                    "AND wait_event_type = 'Lock' AND query ILIKE '%capital_market_assumptions%'"
                )).scalar()
            time.sleep(0.05)
        assert waiting, "die Anfrage hat nicht am Index gewartet (kein Rennen nachgestellt)"
        if winner_commits:
            transaction.commit()
        else:
            transaction.rollback()
        worker.join(timeout=30)
        assert not worker.is_alive(), "die Anfrage ist nach dem Ende der zweiten Transaktion nicht zurueckgekehrt"
    finally:
        winner.close()
    return result["response"], winner_id


def test_real_postgres_reports_the_index_by_name(pg):
    """Die Erkennung haengt an SQLSTATE 23505 + Constraint-Name aus psycopg."""
    from services.jurisdiction.resolve import is_current_cma_name_violation

    engine = pg["engine"]
    row = {"name": "K26 Doppelt", "valid_from": _today(), "is_current": 1, "jurisdiction": "AT",
           "created_by": ADMIN, "now": NOW}
    with engine.begin() as conn:
        conn.execute(INSERT_CMA, {"id": "k26-a", **row})
    with pytest.raises(IntegrityError) as caught:
        with engine.begin() as conn:
            conn.execute(INSERT_CMA, {"id": "k26-b", **row})
    assert getattr(caught.value.orig, "sqlstate", None) == "23505"
    assert caught.value.orig.diag.constraint_name == "ux_cma_one_current"
    assert is_current_cma_name_violation(caught.value)
    # Andere Eindeutigkeit (Primaerschluessel) ist KEIN Namenskonflikt.
    with pytest.raises(IntegrityError) as other:
        with engine.begin() as conn:
            conn.execute(INSERT_CMA, {"id": "k26-a", **{**row, "name": "K26 Anders"}})
    assert getattr(other.value.orig, "sqlstate", None) == "23505"
    assert not is_current_cma_name_violation(other.value)


def test_parallel_new_assumption_set_with_the_same_name_is_a_conflict(pg):
    client, name = pg["client"], "K26 Rennen neu"
    response, winner_id = _race(pg, lambda: client.put(
        "/capital-market-assumptions", params={"jurisdiction": "DE"},
        json={"assumption_set_name": name, "valid_from": _today(), "equity_intl_return_bps": 500},
    ), name=name, winner_commits=True)
    assert response.status_code == 409, response.text
    assert "bereits eine andere Version aktuell" in response.json()["detail"]
    assert winner_id not in response.text and "ux_cma_one_current" not in response.text
    assert _current(pg["engine"], name) == [winner_id]


def test_parallel_approval_of_a_candidate_with_the_same_name_is_a_conflict(pg):
    client, name = pg["client"], "K26 Rennen Freigabe"
    with pg["engine"].begin() as conn:
        conn.execute(INSERT_CMA, {"id": "k26-kandidat", "name": name, "valid_from": _today(), "is_current": 0,
                                  "jurisdiction": "DE", "created_by": ADMIN, "now": NOW})
    response, winner_id = _race(
        pg, lambda: client.post("/capital-market-assumptions/k26-kandidat/approve"),
        name=name, winner_commits=True,
    )
    assert response.status_code == 409, response.text
    assert "bereits eine andere Version aktuell" in response.json()["detail"]
    assert _current(pg["engine"], name) == [winner_id]
    with pg["engine"].connect() as conn:  # nichts halb geschrieben
        status = conn.execute(text(
            "SELECT status FROM capital_market_assumptions WHERE id = 'k26-kandidat'")).scalar()
    assert status != "committee_approved"


def test_request_succeeds_when_the_other_transaction_rolls_back(pg):
    """Gegenprobe: kein 409 auf Verdacht -- nur der wirklich ausgeloeste Index."""
    client, name = pg["client"], "K26 Rennen abgebrochen"
    response, winner_id = _race(pg, lambda: client.put(
        "/capital-market-assumptions", params={"jurisdiction": "DE"},
        json={"assumption_set_name": name, "valid_from": _today(), "equity_intl_return_bps": 500},
    ), name=name, winner_commits=False)
    assert response.status_code == 200, response.text
    assert _current(pg["engine"], name) == [response.json()["id"]]
