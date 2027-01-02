"""E-4 (Audit H-284, Lastprobe): zwei gleichzeitige Generates fuer ein Mandat
ohne bisherige Soll-Allokation.

Live-Befund auf PostgreSQL: 6 von 6 Versuchen endeten fuer den Verlierer mit
``500 Interner Serverfehler`` (``UniqueViolation`` auf
``ux_target_alloc_one_current`` beim ``flush()`` im Service). Die Zeilensperre
(``FOR UPDATE`` auf der bisherigen aktuellen Zeile) schuetzt nur, wenn es eine
bisherige Zeile gibt; der ``IntegrityError``-Zweig des Endpunkts umfasste nur
die Schritte NACH dem Service.

Nachstellung ohne Threads, deterministisch: der Verlierer sieht bei seiner
Abfrage "aktuelle Allokation" keine Zeile (Stand seiner Transaktion), waehrend
der Gewinner inzwischen gespeichert hat. Genau das liefert der gepatchte
Lesezugriff; der Unique-Index und der ``flush()`` sind echt.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from sqlalchemy import text

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from tests.test_e2e_thierry_goessi_walkthrough import (  # noqa: E402,F401  (Fixtures)
    _create_client_and_mandate,
    _seed_cashflows,
    _seed_goals,
    _seed_risk_profile,
    _seed_wealth,
    advisor_user,
    session_factory,
)

WINNER_ID_HEADER = "X-Ares-Current-Target-Allocation-Id"
CONFLICT = "Eine andere Soll-Allokation wurde gleichzeitig generiert -- bitte Seite neu laden und erneut versuchen."


@pytest.fixture()
def api(session_factory, advisor_user):
    from fastapi.testclient import TestClient

    from database import get_db
    from main import app
    from services.auth import get_current_user

    def override_db():
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = lambda: advisor_user
    try:
        # raise_server_exceptions=False: ein unbehandelter Fehler ist wie im Betrieb ein 500.
        with TestClient(app, raise_server_exceptions=False) as client:
            yield client
    finally:
        app.dependency_overrides.clear()


def _current_rows(session_factory, mandate_id: str) -> list[tuple]:
    with session_factory() as db:
        return [tuple(r) for r in db.execute(text(
            "SELECT id, version FROM target_allocations WHERE mandate_id = :m AND is_current = 1 AND deleted_at IS NULL"
        ), {"m": mandate_id})]


def test_losing_parallel_first_generate_is_a_409_not_a_500(api, advisor_user, session_factory, monkeypatch):
    client_id, mandate_id = _create_client_and_mandate(api, advisor_user)
    _seed_cashflows(api, client_id)
    _seed_wealth(api, client_id)
    _seed_goals(api, mandate_id)
    _seed_risk_profile(api, mandate_id)

    winner = api.post(f"/mandates/{mandate_id}/target-allocation/generate", json={})
    assert winner.status_code == 200, winner.text
    before = _current_rows(session_factory, mandate_id)
    assert len(before) == 1

    # Der Verlierer: seine Abfrage der aktuellen Zeile (mit FOR UPDATE) fand
    # nichts, weil der Gewinner erst danach gespeichert hat.
    import services.portfolio_engine as engine

    original = engine._current_target_allocation_or_none
    blind_calls = []

    def blind_for_update(db, mandate_id_, *, for_update=False):
        if for_update:
            blind_calls.append(mandate_id_)
            return None
        return original(db, mandate_id_, for_update=for_update)

    monkeypatch.setattr(engine, "_current_target_allocation_or_none", blind_for_update)
    loser = api.post(f"/mandates/{mandate_id}/target-allocation/generate", json={})
    assert blind_calls == [mandate_id]  # Gegenprobe: der nachgestellte Pfad wurde wirklich durchlaufen
    assert loser.status_code == 409, loser.text  # vor dem Fix: 500
    assert loser.json()["detail"] == CONFLICT

    # Der Stand des Gewinners ist unveraendert, es gibt genau eine aktuelle Zeile.
    assert _current_rows(session_factory, mandate_id) == before

    # Codex H-287 (17.12.2026): der 409 nennt die Gewinner-Allokation eindeutig
    # und den Ort, an dem sie in der Form der Generate-Antwort nachzuladen ist.
    winner_id = winner.json()["target_allocation"]["id"]
    assert loser.headers[WINNER_ID_HEADER] == winner_id == before[0][0]
    assert loser.headers["location"] == f"/mandates/{mandate_id}/target-allocation/current/payload"
    reloaded = api.get(loser.headers["location"])
    assert reloaded.status_code == 200, reloaded.text
    assert reloaded.json()["target_allocation"]["id"] == winner_id
    assert set(reloaded.json()) == set(winner.json())  # gleiches Antwortmodell wie Generate

    # Danach laeuft ein normaler Lauf wieder (keine vergiftete Sitzung, kein Rest).
    monkeypatch.setattr(engine, "_current_target_allocation_or_none", original)
    again = api.post(f"/mandates/{mandate_id}/target-allocation/generate", json={})
    assert again.status_code == 200, again.text
    assert len(_current_rows(session_factory, mandate_id)) == 1


# ---------------------------------------------------------------------------
# Auflage der unabhaengigen Abnahme vom 15.12.2026: der Zweig meldete JEDEN
# IntegrityError aus dem Service als "gleichzeitig generiert" (409), ohne
# Logzeile. Reviewer-Reproducer test_rv_g4_1077_mask.py.
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("message", [
    "FOREIGN KEY constraint failed",
    "NOT NULL constraint failed: target_allocations.created_by",
    "UNIQUE constraint failed: audit_log.sequence",
    "UNIQUE constraint failed: target_allocations.id",
    "UNIQUE constraint failed: target_allocations.mandate_id, target_allocations.version",
])
def test_other_integrity_errors_are_not_reported_as_parallel_generate(
        api, advisor_user, session_factory, monkeypatch, caplog, message):
    import logging
    import sqlite3

    from sqlalchemy.exc import IntegrityError

    import routers.allocation as allocation

    client_id, mandate_id = _create_client_and_mandate(api, advisor_user)
    _seed_cashflows(api, client_id)
    _seed_wealth(api, client_id)
    _seed_goals(api, mandate_id)
    _seed_risk_profile(api, mandate_id)

    def broken(**_kwargs):
        raise IntegrityError("INSERT ...", {"geheim": "Zeilenwert-4711"}, sqlite3.IntegrityError(message))

    monkeypatch.setattr(allocation, "generate_target_allocation", broken)
    with caplog.at_level(logging.WARNING, logger="routers.allocation"):
        response = api.post(f"/mandates/{mandate_id}/target-allocation/generate", json={})

    # Wie vor E-4: ein Programm-/Datenfehler ist ein 500, kein Konflikt.
    assert response.status_code == 500, response.text
    assert CONFLICT not in response.text
    causes = [r.getMessage() for r in caplog.records if r.name == "routers.allocation" and message in r.getMessage()]
    assert len(causes) == 1, [r.getMessage() for r in caplog.records]
    assert mandate_id in causes[0]
    assert "Zeilenwert-4711" not in causes[0]  # die neue Logzeile nennt die Ursache ohne Zeilenwerte


def test_only_the_one_current_index_counts_as_parallel_generate():
    import sqlite3

    from sqlalchemy.exc import IntegrityError

    from routers.allocation import _integrity_error_label, _is_one_current_allocation_conflict as is_conflict

    def sqlite_error(message):
        return IntegrityError("INSERT ...", {}, sqlite3.IntegrityError(message))

    assert is_conflict(sqlite_error("UNIQUE constraint failed: target_allocations.mandate_id"))
    assert is_conflict(sqlite_error("UNIQUE constraint failed: index 'ux_target_alloc_one_current'"))
    for other in ("UNIQUE constraint failed: target_allocations.mandate_id, target_allocations.version",
                  "UNIQUE constraint failed: mandates.mandate_id",
                  "UNIQUE constraint failed: index 'ux_goals_rank'",
                  "NOT NULL constraint failed: target_allocations.mandate_id",
                  "FOREIGN KEY constraint failed"):
        assert not is_conflict(sqlite_error(other)), other

    class _Diag:
        def __init__(self, constraint_name, table_name="target_allocations"):
            self.constraint_name, self.table_name, self.column_name = constraint_name, table_name, None

    class _PgError(Exception):
        def __init__(self, sqlstate, constraint_name):
            super().__init__("duplicate key value violates unique constraint\nDETAIL: Key (mandate_id)=(geheim-4711) already exists.")
            self.sqlstate, self.diag = sqlstate, _Diag(constraint_name)

    def pg_error(sqlstate, constraint_name):
        return IntegrityError("INSERT ...", {}, _PgError(sqlstate, constraint_name))

    assert is_conflict(pg_error("23505", "ux_target_alloc_one_current"))
    assert not is_conflict(pg_error("23505", "uq_audit_log_sequence"))
    assert not is_conflict(pg_error("23503", "ux_target_alloc_one_current"))  # FK
    assert not is_conflict(pg_error("23502", None))  # NOT NULL
    label = _integrity_error_label(pg_error("23505", "uq_audit_log_sequence"))
    assert label == "23505 target_allocations.uq_audit_log_sequence"
    assert "geheim-4711" not in label


_INDEX_PROBE_DDL = (
    "CREATE TABLE target_allocations (id text PRIMARY KEY, mandate_id text NOT NULL, is_current integer, deleted_at text)",
    "CREATE UNIQUE INDEX ux_target_alloc_one_current ON target_allocations (mandate_id) "
    "WHERE is_current = 1 AND deleted_at IS NULL",
)


def test_index_probe_matches_the_model_definition():
    """Die Probe-Tabelle unten bildet den echten Index nach (Name, Spalte, Bedingung)."""
    from models.allocation import TargetAllocation

    index = next(i for i in TargetAllocation.__table__.indexes if i.name == "ux_target_alloc_one_current")
    assert index.unique and [c.name for c in index.columns] == ["mandate_id"]
    assert str(index.dialect_options["sqlite"]["where"]) == "is_current = 1 AND deleted_at IS NULL"
    assert str(index.dialect_options["postgresql"]["where"]) == "is_current = 1 AND deleted_at IS NULL"


def test_real_index_violation_is_recognised_on_sqlite():
    """Der echte Treiberfehler des Partial-Unique-Index (nicht nachgestellt);
    ein Verstoss gegen den Primaerschluessel derselben Tabelle zaehlt nicht."""
    from sqlalchemy import create_engine
    from sqlalchemy.exc import IntegrityError

    from routers.allocation import _is_one_current_allocation_conflict

    engine = create_engine("sqlite://")
    try:
        with engine.begin() as conn:
            for ddl in _INDEX_PROBE_DDL:
                conn.execute(text(ddl))
            conn.execute(text("INSERT INTO target_allocations VALUES ('a', 'm', 1, NULL)"))
        with pytest.raises(IntegrityError) as own, engine.begin() as conn:
            conn.execute(text("INSERT INTO target_allocations VALUES ('b', 'm', 1, NULL)"))
        with pytest.raises(IntegrityError) as foreign, engine.begin() as conn:
            conn.execute(text("INSERT INTO target_allocations VALUES ('a', 'm2', 0, NULL)"))
    finally:
        engine.dispose()
    assert _is_one_current_allocation_conflict(own.value), str(own.value.orig)
    assert not _is_one_current_allocation_conflict(foreign.value), str(foreign.value.orig)


@pytest.mark.skipif(not os.getenv("POSTGRES_TEST_DATABASE_URL"), reason="POSTGRES_TEST_DATABASE_URL nicht gesetzt")
def test_real_index_violation_is_recognised_on_postgres():
    """PostgreSQL meldet bei einem Unique-INDEX dessen Namen in
    ``diag.constraint_name`` (SQLSTATE 23505); ein fremder Index zaehlt nicht."""
    import uuid

    from sqlalchemy import create_engine
    from sqlalchemy.exc import IntegrityError

    from routers.allocation import _is_one_current_allocation_conflict

    schema = f"e4c_{uuid.uuid4().hex[:10]}"
    engine = create_engine(os.environ["POSTGRES_TEST_DATABASE_URL"], future=True)
    try:
        with engine.begin() as conn:
            conn.execute(text(f'CREATE SCHEMA "{schema}"'))
            conn.execute(text(f'SET LOCAL search_path TO "{schema}"'))
            for ddl in _INDEX_PROBE_DDL:
                conn.execute(text(ddl))
            conn.execute(text(f'INSERT INTO "{schema}".target_allocations VALUES (\'a\', \'m\', 1, NULL)'))
        with pytest.raises(IntegrityError) as own, engine.begin() as conn:
            conn.execute(text(f'INSERT INTO "{schema}".target_allocations VALUES (\'b\', \'m\', 1, NULL)'))
        with pytest.raises(IntegrityError) as foreign, engine.begin() as conn:
            conn.execute(text(f'INSERT INTO "{schema}".target_allocations VALUES (\'a\', \'m2\', 0, NULL)'))
        assert _is_one_current_allocation_conflict(own.value)
        assert not _is_one_current_allocation_conflict(foreign.value)  # Primaerschluessel
    finally:
        with engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        engine.dispose()


# ---------------------------------------------------------------------------
# Codex H-287 (17.12.2026): der SPAETE Zweig (Trigger, Audit, Evidenz, Commit
# nach dem Service) meldete weiterhin jeden IntegrityError als "gleichzeitig
# generiert". Gegenprobe h285_independent.py first_generate (FK -> != 409).
# ---------------------------------------------------------------------------
def _seeded_mandate(api, advisor_user) -> str:
    client_id, mandate_id = _create_client_and_mandate(api, advisor_user)
    _seed_cashflows(api, client_id)
    _seed_wealth(api, client_id)
    _seed_goals(api, mandate_id)
    _seed_risk_profile(api, mandate_id)
    return mandate_id


def _late_failure(monkeypatch, message: str) -> None:
    import sqlite3

    from sqlalchemy.exc import IntegrityError

    import routers.allocation as allocation

    def broken(*_args, **_kwargs):
        raise IntegrityError("INSERT ...", {"geheim": "Zeilenwert-4711"}, sqlite3.IntegrityError(message))

    monkeypatch.setattr(allocation, "refresh_system_review_triggers", broken)


@pytest.mark.parametrize("message", [
    "FOREIGN KEY constraint failed",
    "NOT NULL constraint failed: audit_log.user_id",
    "UNIQUE constraint failed: audit_log.sequence",
])
def test_late_integrity_errors_are_not_reported_as_parallel_generate(
        api, advisor_user, session_factory, monkeypatch, caplog, message):
    import logging

    mandate_id = _seeded_mandate(api, advisor_user)
    _late_failure(monkeypatch, message)
    with caplog.at_level(logging.WARNING, logger="routers.allocation"):
        response = api.post(f"/mandates/{mandate_id}/target-allocation/generate", json={})

    assert response.status_code == 500, response.text  # vor dem Fix: 409 "gleichzeitig generiert"
    assert CONFLICT not in response.text
    assert WINNER_ID_HEADER not in response.headers
    causes = [r.getMessage() for r in caplog.records if r.name == "routers.allocation" and message in r.getMessage()]
    assert len(causes) == 1, [r.getMessage() for r in caplog.records]
    assert mandate_id in causes[0] and "Zeilenwert-4711" not in causes[0]
    assert _current_rows(session_factory, mandate_id) == []  # nichts halb gespeichert


def test_late_one_current_conflict_stays_409_and_names_the_winner(api, advisor_user, session_factory, monkeypatch):
    mandate_id = _seeded_mandate(api, advisor_user)
    winner = api.post(f"/mandates/{mandate_id}/target-allocation/generate", json={})
    assert winner.status_code == 200, winner.text
    before = _current_rows(session_factory, mandate_id)

    _late_failure(monkeypatch, "UNIQUE constraint failed: target_allocations.mandate_id")
    loser = api.post(f"/mandates/{mandate_id}/target-allocation/generate", json={})

    assert loser.status_code == 409, loser.text
    assert loser.json()["detail"] == CONFLICT
    assert _current_rows(session_factory, mandate_id) == before
    assert loser.headers[WINNER_ID_HEADER] == winner.json()["target_allocation"]["id"]
    assert loser.headers["location"] == f"/mandates/{mandate_id}/target-allocation/current/payload"


def test_conflict_without_a_readable_winner_never_guesses_an_id(api, advisor_user, session_factory, monkeypatch):
    """Keine aktuelle Zeile nach dem Rollback (z. B. Gewinner selbst gescheitert):
    der 409 nennt den Ort, aber keine ID."""
    mandate_id = _seeded_mandate(api, advisor_user)
    _late_failure(monkeypatch, "UNIQUE constraint failed: target_allocations.mandate_id")
    loser = api.post(f"/mandates/{mandate_id}/target-allocation/generate", json={})

    assert loser.status_code == 409, loser.text
    assert WINNER_ID_HEADER not in loser.headers
    assert loser.headers["location"] == f"/mandates/{mandate_id}/target-allocation/current/payload"
    assert api.get(loser.headers["location"]).status_code == 404
