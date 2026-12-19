"""K-06, Codex H-287 (C-H283-13-01): die Schreibsperre gilt fuer JEDEN Schreiber.

Die HTTP-Sperre (``StagedRestoreWriteGate``) allein reicht nicht: Scheduler,
Worker und die frueher ausgenommenen Anmeldewege schrieben nach dem
Vorbereiten weiter in die alte Datenbank; beim naechsten Start waeren diese
Aenderungen nur noch in der Sicherheitskopie gelegen. Darum sitzt die Schranke
an der Datenbankgrenze (``database._restore_write_fence``): solange die Marke
liegt, fuehrt keine Engine dieses Prozesses eine schreibende Anweisung aus.

Abnahme nach Codex: Staging aktivieren; je ein HTTP-, Login-/Refresh-, Preis-,
Delivery- und Scheduler-Schreibversuch liefert denselben typisierten Code und
laesst den Datenbestand unveraendert; Abbrechen braucht keinen Schreibzugriff
und hebt die Sperre auf.
"""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

BACKEND_ROOT = Path(__file__).resolve().parents[1]
TESTS_ROOT = Path(__file__).resolve().parent
for path in (BACKEND_ROOT, TESTS_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import config  # noqa: E402
import price_updater  # noqa: E402
from config import settings  # noqa: E402
from database import Base, get_db  # noqa: E402
from main import app  # noqa: E402
from models.clients import Client  # noqa: E402
from models.users import User  # noqa: E402
from services import event_delivery  # noqa: E402
from services.auth import hash_password  # noqa: E402

CODE = "RESTORE_STAGED_WRITES_BLOCKED"
MESSAGE = "Eine Wiederherstellung ist vorbereitet. Bitte Ares jetzt neu starten oder die Wiederherstellung abbrechen."
PASSWORD = "Synthetisch-K06-Fence-1!"
STAMP = "2026-12-18T00:00:00.000Z"


@pytest.fixture()
def installation(tmp_path, monkeypatch):
    """Desktop-Installation mit echter Datenbankdatei; liefert Fabrik, Datei, Marke."""
    data = tmp_path / "data"
    data.mkdir()
    db_file = data / "ares.db"
    monkeypatch.setattr(settings, "database_url", None, raising=False)
    monkeypatch.setattr(settings, "db_path", str(db_file))
    engine = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    factory = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    with factory() as session:
        session.add(User(id="admin-k06-fence", username="admin-k06-fence", password_hash=hash_password(PASSWORD),
                         full_name="K06 Fence Admin", role="admin", is_active=1,
                         created_at=STAMP, updated_at=STAMP))
        session.commit()
    marker = data / config.RESTORE_PENDING_DIR / config.RESTORE_MARKER_FILE
    try:
        yield factory, db_file, marker
    finally:
        engine.dispose()


def _stage(marker: Path) -> None:
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text('{"scheme": "ares-restore-pending/1"}', "utf-8")


def _snapshot(factory) -> str:
    """Inhalt ALLER Tabellen als Digest (jede geschriebene Zeile aendert ihn)."""
    digest = hashlib.sha256()
    with factory() as session:
        tables = [row[0] for row in session.execute(text(
            "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"))]
        for table in tables:
            digest.update(table.encode())
            for row in session.execute(text(f'SELECT * FROM "{table}" ORDER BY 1')):
                digest.update(repr(tuple(row)).encode())
    return digest.hexdigest()


@pytest.fixture()
def http(installation):
    factory, _db_file, _marker = installation

    def override_db():
        with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    with TestClient(app) as client:
        yield client
    app.dependency_overrides.clear()


def _new_client(number: str) -> Client:
    return Client(id="c-" + number, client_number=number, first_name="Phase", last_name="Zero",
                  advisor_id="admin-k06-fence", created_at=STAMP, updated_at=STAMP)


# --- Klassifikation der Anweisungen ------------------------------------------------

@pytest.mark.parametrize("statement", [
    "SELECT 1", "  select * from clients", "PRAGMA table_info(clients)", "BEGIN", "COMMIT", "ROLLBACK",
    "SAVEPOINT sp1", "RELEASE SAVEPOINT sp1", "-- Kommentar\nSELECT 1", "/* c */ (SELECT 1)",
    "WITH x AS (SELECT 1) SELECT * FROM x", "SELECT updated_at, deleted_at FROM clients",
    "EXPLAIN QUERY PLAN SELECT 1",
])
def test_reading_statements_pass(statement):
    assert config.restore_statement_is_read_only(statement) is True


@pytest.mark.parametrize("statement", [
    "INSERT INTO clients (id) VALUES ('x')", "update clients set first_name = 'x'", "DELETE FROM clients",
    "REPLACE INTO clients (id) VALUES ('x')", "CREATE TABLE t (a)", "DROP TABLE clients",
    "ALTER TABLE clients ADD COLUMN x", "VACUUM", "ATTACH DATABASE 'x' AS y", "REINDEX",
    "WITH x AS (SELECT 1) INSERT INTO clients (id) SELECT * FROM x",
    "WITH x AS (SELECT 1) DELETE FROM clients", "-- SELECT\nDELETE FROM clients",
    "/* SELECT */ UPDATE clients SET first_name = 'x'", "EXPLAIN DELETE FROM clients", "", "   ", None, b"SELECT 1",
])
def test_everything_else_counts_as_a_write(statement):
    assert config.restore_statement_is_read_only(statement) is False


@pytest.mark.parametrize("statement, expected", [
    # 25 Zeichen: mit dem alten Muster rund 5 s je Fall (endlich, also als
    # Rotbeleg brauchbar); jedes weitere Zeichen verdoppelt die Zeit.
    ("\n" + " " * 24 + "INSERT INTO clients (id) VALUES ('x')", False),
    ("\n" + " " * 24 + "SELECT 1", True),
    ("(" + " " * 24 + "DELETE FROM clients", False),
    (" \t\n" * 8 + " UPDATE clients SET first_name = 'x'", False),
])
def test_classification_is_linear_for_long_leading_whitespace(statement, expected):
    """Eingerueckte Anweisungen (``text(\"\"\"\n    INSERT ...\"\"\")``) duerfen die
    Klassifikation nicht exponentiell verlangsamen: frueher ``(?:\\s+|...)*``
    -- 24 Leerzeichen vor einem INSERT kosteten 2,7 s, 40 haetten den Prozess
    praktisch angehalten."""
    import time

    started = time.perf_counter()
    assert config.restore_statement_is_read_only(statement) is expected
    assert time.perf_counter() - started < 0.5


# --- Schreiber ausserhalb von HTTP ------------------------------------------------

def test_acceptance_no_writer_changes_the_database_while_staged(installation, monkeypatch):
    """Abnahme ohne neue Symbole (am Pruefkopf 9f0d0893 fachlich rot: Bestand und
    Datei aendern sich): Sitzung, rohe Anweisung, Kursjob und Zustellung
    liefern denselben Code, der Bestand bleibt gleich."""
    factory, db_file, marker = installation
    monkeypatch.setattr(price_updater, "SessionLocal", factory)

    def orm_write():
        with factory() as session:
            session.add(_new_client("K06-A-ORM"))
            session.commit()

    def raw_write():
        with factory() as session:
            session.execute(text("UPDATE users SET full_name = 'Geaendert'"))
            session.commit()

    def price_job():
        def refresh(db):
            db.add(_new_client("K06-A-PREIS"))
            db.commit()
            return {"status": "ok"}

        monkeypatch.setattr(price_updater, "refresh_all_prices", refresh)
        result = price_updater.scheduler_job()
        if result.get("reason_code"):
            raise type("Skipped", (Exception,), {"code": result["reason_code"]})()

    def delivery_cycle():
        class _System:
            def __enter__(self):
                self.db = factory()
                return self.db

            def __exit__(self, *_exc):
                self.db.close()
                return False

        monkeypatch.setattr(event_delivery, "system_session", lambda: _System())
        monkeypatch.setattr(event_delivery, "plan_deliveries",
                            lambda db, **_k: db.add(_new_client("K06-A-EVENT")) or 1)
        monkeypatch.setattr(event_delivery, "dispatch_due", lambda db, **_k: {"delivered": 0, "retry": 0, "dead": 0})
        event_delivery.run_cycle()

    _stage(marker)
    before, file_before = _snapshot(factory), hashlib.sha256(db_file.read_bytes()).hexdigest()
    codes = {}
    for name, attempt in (("orm", orm_write), ("raw", raw_write), ("price", price_job), ("event", delivery_cycle)):
        try:
            attempt()
            codes[name] = "geschrieben"
        except Exception as exc:  # noqa: BLE001 -- der Code wird unten geprueft
            codes[name] = getattr(exc, "code", type(exc).__name__)
    assert codes == {"orm": CODE, "raw": CODE, "price": CODE, "event": CODE}
    assert _snapshot(factory) == before
    assert hashlib.sha256(db_file.read_bytes()).hexdigest() == file_before


def test_session_and_core_writes_are_refused_while_staged_and_work_after_cancel(installation):
    factory, db_file, marker = installation
    with factory() as session:  # Ausgangslage: Schreiben funktioniert.
        session.add(_new_client("K06-F-0"))
        session.commit()
    _stage(marker)
    before, file_before = _snapshot(factory), hashlib.sha256(db_file.read_bytes()).hexdigest()

    with factory() as session:
        session.add(_new_client("K06-F-1"))
        with pytest.raises(config.RestoreStagedWritesBlocked) as orm:
            session.commit()
    assert orm.value.code == CODE and orm.value.message == MESSAGE and orm.value.http_status == 409
    with factory() as session:
        for statement in (
            "UPDATE clients SET first_name = 'Geaendert'",
            "DELETE FROM clients",
            "INSERT INTO clients (id) VALUES ('roh')",
            "CREATE TABLE k06_fremd (a INTEGER)",
        ):
            with pytest.raises(config.RestoreStagedWritesBlocked):
                session.execute(text(statement))
            session.rollback()
    with factory.kw["bind"].connect() as connection:
        with pytest.raises(config.RestoreStagedWritesBlocked):
            connection.execute(text("DELETE FROM clients"))

    # Lesen bleibt moeglich, Bestand und Datei sind unveraendert.
    with factory() as session:
        assert session.query(Client).count() == 1
    assert _snapshot(factory) == before
    assert hashlib.sha256(db_file.read_bytes()).hexdigest() == file_before

    marker.unlink()  # Abbrechen = Marke weg
    with factory() as session:
        session.add(_new_client("K06-F-1"))
        session.commit()
        assert session.query(Client).count() == 2


def test_price_scheduler_job_does_not_run_while_staged(installation, monkeypatch):
    factory, _db_file, marker = installation
    calls = []

    def fake_refresh(db):
        calls.append("refresh")
        db.add(_new_client("K06-PREIS"))
        db.commit()
        return {"status": "ok"}

    monkeypatch.setattr(price_updater, "SessionLocal", factory)
    monkeypatch.setattr(price_updater, "refresh_all_prices", fake_refresh)
    _stage(marker)
    before = _snapshot(factory)
    result = price_updater.scheduler_job()
    assert result == {"status": "skipped", "reason_code": CODE, "message": MESSAGE}
    assert calls == []  # kein Anbieterabruf, kein Schreibversuch
    assert _snapshot(factory) == before

    marker.unlink()
    assert price_updater.scheduler_job() == {"status": "ok"}
    assert calls == ["refresh"]


def test_market_data_jobs_do_not_run_while_staged(installation, monkeypatch):
    _factory, _db_file, marker = installation
    import services.market_data as market_data

    ran = []
    monkeypatch.setattr(market_data, "daily_cache_purge_job", lambda *_a, **_k: ran.append("purge") or 0)
    monkeypatch.setattr(market_data, "weekly_validation_job", lambda *_a, **_k: ran.append("validate") or (0, 0))
    import services.market_data_daily_refresh as daily_refresh

    monkeypatch.setattr(daily_refresh, "run_daily_market_data_refresh",
                        lambda *_a, **_k: ran.append("refresh") or {"status": "ok"})
    monkeypatch.setattr(settings, "market_data_validation_symbols", "AAA,BBB", raising=False)
    _stage(marker)
    assert price_updater._daily_cache_purge_wrapper() == 0
    assert price_updater._weekly_validation_wrapper() == (0, 0)
    skipped = price_updater._daily_market_data_refresh_wrapper()
    assert skipped["status"] == "skipped" and skipped["reason_code"] == CODE
    assert ran == []

    marker.unlink()
    price_updater._daily_cache_purge_wrapper()
    price_updater._weekly_validation_wrapper()
    assert price_updater._daily_market_data_refresh_wrapper() == {"status": "ok"}
    assert ran == ["purge", "validate", "refresh"]


def test_a_job_that_reaches_the_database_anyway_is_stopped_there(installation, monkeypatch):
    """Rueckfallebene: auch ein Job ohne eigene Einstiegspruefung schreibt nichts."""
    factory, _db_file, marker = installation
    monkeypatch.setattr(price_updater, "SessionLocal", factory)
    _stage(marker)
    before = _snapshot(factory)

    def refresh_like_job():
        with price_updater.SessionLocal() as db:
            db.add(_new_client("K06-JOB"))
            db.commit()

    with pytest.raises(config.RestoreStagedWritesBlocked) as blocked:
        refresh_like_job()
    assert blocked.value.code == CODE
    assert _snapshot(factory) == before


def test_event_delivery_cycle_is_refused_while_staged(installation, monkeypatch):
    factory, _db_file, marker = installation
    opened = []

    class _Session:
        def __enter__(self):
            opened.append("session")
            raise AssertionError("Zustellung darf waehrend der Sperre keine Sitzung oeffnen")

        def __exit__(self, *_exc):
            return False

    monkeypatch.setattr(event_delivery, "system_session", lambda: _Session())
    _stage(marker)
    before = _snapshot(factory)
    with pytest.raises(config.RestoreStagedWritesBlocked) as blocked:
        event_delivery.run_cycle()
    assert blocked.value.code == CODE
    assert opened == [] and _snapshot(factory) == before


# --- Anmeldewege ------------------------------------------------------------------

def test_login_refresh_logout_are_refused_and_write_nothing(http, installation):
    factory, db_file, marker = installation
    # Ausgangslage: Anmeldung funktioniert und schreibt (Sitzung/Audit).
    empty = _snapshot(factory)
    ok = http.post("/auth/login", json={"username": "admin-k06-fence", "password": PASSWORD})
    assert ok.status_code == 200, ok.text
    assert _snapshot(factory) != empty, "Kontrolle: die Anmeldung schreibt in die Datenbank"
    tokens = ok.json()

    _stage(marker)
    before, file_before = _snapshot(factory), hashlib.sha256(db_file.read_bytes()).hexdigest()
    attempts = [
        http.post("/auth/login", json={"username": "admin-k06-fence", "password": PASSWORD}),
        http.post("/auth/login", json={"username": "admin-k06-fence", "password": "falsch"}),
        http.post("/auth/refresh", json={"refresh_token": tokens.get("refresh_token") or "x"}),
        http.post("/auth/logout", json={}, headers={"Authorization": "Bearer " + tokens["access_token"]}),
    ]
    for response in attempts:
        assert response.status_code == 409, (str(response.request.url), response.text)
        assert response.json() == {"detail": {"code": CODE, "message": MESSAGE}}
    assert _snapshot(factory) == before
    assert hashlib.sha256(db_file.read_bytes()).hexdigest() == file_before


def test_staged_admin_can_read_status_and_cancel_without_a_write(http, installation):
    """Der angemeldete Admin bricht ab, ohne dass vor dem Entfernen der Marke
    geschrieben wird; das Protokoll entsteht danach (Sperre aufgehoben)."""
    factory, _db_file, marker = installation
    tokens = http.post("/auth/login", json={"username": "admin-k06-fence", "password": PASSWORD}).json()
    headers = {"Authorization": "Bearer " + tokens["access_token"]}
    _stage(marker)
    before = _snapshot(factory)

    status = http.get("/admin/system/db/restore/status", headers=headers)
    assert status.status_code == 200, status.text
    assert http.get("/auth/me", headers=headers).status_code == 200
    assert _snapshot(factory) == before

    cancelled = http.post("/admin/system/db/restore/cancel", headers=headers)
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json() == {"status": "ok", "cancelled": True}
    assert not marker.exists()
    with factory() as session:
        fields = [row[0] for row in session.execute(text(
            "SELECT field_name FROM audit_log WHERE table_name = 'system_restore'"))]
    assert fields == ["restore_cancelled"]
    # Sperre aufgehoben: Anmeldung funktioniert wieder.
    assert http.post("/auth/login", json={"username": "admin-k06-fence", "password": PASSWORD}).status_code == 200


def test_unhandled_write_inside_a_request_maps_to_the_same_typed_409(http, installation):
    """Ein lesender Endpunkt, der nebenbei schreiben will, endet nicht als 500."""
    from fastapi import Depends

    factory, _db_file, marker = installation
    path = "/__k06_fence_probe"

    def probe(db=Depends(get_db)):
        db.add(_new_client("K06-GET"))
        db.commit()
        return {"ok": True}

    app.add_api_route(path, probe, methods=["GET"])
    try:
        _stage(marker)
        before = _snapshot(factory)
        response = http.get(path)
        assert response.status_code == 409, response.text
        assert response.json() == {"detail": {"code": CODE, "message": MESSAGE}}
        assert _snapshot(factory) == before
    finally:
        app.router.routes[:] = [r for r in app.router.routes if getattr(r, "path", None) != path]


def test_failed_apply_never_leaves_the_marker_behind(tmp_path, monkeypatch):
    """Laesst sich eine abgelehnte Vorbereitung nicht beiseite legen, bleibt
    wenigstens die Marke nicht liegen -- sonst waere der alte Stand nach dem
    Start dauerhaft schreibgesperrt."""
    data = tmp_path / "data"
    pending = data / config.RESTORE_PENDING_DIR
    pending.mkdir(parents=True)
    (data / "ares.db").write_bytes(b"alt")
    marker = pending / config.RESTORE_MARKER_FILE
    marker.write_text('{"scheme": "unbekannt"}', "utf-8")
    monkeypatch.setattr(settings, "database_url", None, raising=False)
    monkeypatch.setattr(settings, "db_path", str(data / "ares.db"))
    real_replace = config.os.replace

    def stubborn(src, dst, *args, **kwargs):
        if Path(src) == pending:
            raise OSError("gesperrt")
        return real_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(config.os, "replace", stubborn)
    result = config.apply_pending_restore(settings)
    assert result is not None and result["status"] == "failed"
    assert not marker.exists()
    assert config.restore_is_staged(settings) is False
    assert (data / "ares.db").read_bytes() == b"alt"
