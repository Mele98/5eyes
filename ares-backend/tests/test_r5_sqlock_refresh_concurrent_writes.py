"""R5 sqlock: Systempruefung haelt keine Schreibsperre waehrend der Berechnung.

Befund (PK-33): Beim ersten Besuch legte ``POST /triggers/system-refresh`` den
Jahresreview-Trigger an (INSERT + flush) und rechnete DANACH die Drift-/
Zielanalyse (Monte Carlo, ~50 s) -- die SQLite-Schreibsperre blieb die ganze
Zeit offen. Parallele Schreibzugriffe warteten ``busy_timeout`` (5 s) und
endeten mit 500 «database is locked»; die Eingabe des Beraters war verloren.

Der Test laeuft auf einer Datei-DB mit der Produktionskonfiguration
(``create_app_engine``: WAL, ``busy_timeout``) und simuliert die lange
Berechnung mit einem langsamen Stub (laenger als ``busy_timeout``). Waehrend
der Refresh rechnet, speichert der Berater: einen neuen Kunden und eine
Aenderung an den Kundendaten. Erwartet: kein 500, alle Eingaben gespeichert,
Refresh ebenfalls 200 mit angelegtem Review-Trigger.
Alle Namen sind TESTWERTE.
"""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_ROOT / "tests"))

import test_rec001_cross_tenant_product_visibility as _rec001  # noqa: E402
from database import Base, create_app_engine, get_db  # noqa: E402
from main import app  # noqa: E402
from models.clients import Client  # noqa: E402
from models.review import ReviewTrigger  # noqa: E402
from models.users import User  # noqa: E402
from services.auth import get_current_user  # noqa: E402

TENANT = "tenant-sqlock"


class h:  # noqa: N801 - schmale Huelle um den gemeinsamen Seed
    @staticmethod
    def _seed_mandate(session_factory, *, suffix, tenant_id):
        out = _rec001._seed_mandate(session_factory, suffix=suffix, tenant_id=tenant_id)
        return {**out, "client_id": f"client-{suffix}"}
#: laenger als PRAGMA busy_timeout (5 s): auf der Basis laeuft der Schreiber
#: garantiert in «database is locked».
SLOW_SECONDS = 6.5


@pytest.fixture(autouse=True)
def _frozen_day():
    """Datum eingefroren (2027-01-02); die Uhr laeuft, damit die Wartezeiten echt sind."""
    import time_machine

    with time_machine.travel("2027-01-02 09:00:00+01:00", tick=True):
        yield


@pytest.fixture()
def prod_session_factory(tmp_path):
    engine = create_app_engine(database_url=f"sqlite:///{tmp_path / 'sqlock.db'}", echo=False)
    with engine.connect() as conn:
        assert conn.exec_driver_sql("PRAGMA journal_mode").scalar().lower() == "wal"
        assert int(conn.exec_driver_sql("PRAGMA busy_timeout").scalar()) == 5000
    Base.metadata.create_all(bind=engine)
    SF = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    try:
        yield SF
    finally:
        engine.dispose()


@pytest.fixture()
def prod_client(prod_session_factory):
    def override_db():
        with prod_session_factory() as s:
            yield s
    app.dependency_overrides[get_db] = override_db
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c
    app.dependency_overrides.clear()


def _login_as(user_id: str) -> None:
    u = User(id=user_id, username=user_id, password_hash="h", full_name=user_id,
             role="advisor", is_active=1, tenant_id=TENANT)
    app.dependency_overrides[get_current_user] = lambda: u


def _slow_engine(monkeypatch, started: threading.Event):
    """Stub fuer die lange Berechnung (Netz/Monte Carlo): blockiert SLOW_SECONDS."""
    import services.review_engine as engine

    allocation = SimpleNamespace(id="alloc-sqlock", context_artifacts_required=0)

    def slow_payload(**kwargs):
        started.set()
        time.sleep(SLOW_SECONDS)
        return {"buckets": [], "goal_analysis": []}

    monkeypatch.setattr(engine, "_current_target_allocation_or_none", lambda db, mandate_id: allocation)
    monkeypatch.setattr(engine, "ensure_runtime_reference_data",
                        lambda *a, **k: (SimpleNamespace(id="policy-sqlock"), SimpleNamespace(id="cma-sqlock")))
    monkeypatch.setattr(engine, "build_target_payload_from_allocation", slow_payload)


def test_user_writes_during_first_system_refresh_are_never_lost(prod_session_factory, prod_client, monkeypatch):
    m = h._seed_mandate(prod_session_factory, suffix="sqlock", tenant_id=TENANT)
    with prod_session_factory() as s:  # erster Besuch: noch kein System-Trigger
        assert s.query(ReviewTrigger).filter(ReviewTrigger.mandate_id == m["mandate_id"]).count() == 0
    _login_as(m["advisor_id"])
    started = threading.Event()
    _slow_engine(monkeypatch, started)

    refresh_result: dict = {}

    def run_refresh():
        r = prod_client.post(f"/mandates/{m['mandate_id']}/triggers/system-refresh")
        refresh_result["status"] = r.status_code
        refresh_result["body"] = r.text

    worker = threading.Thread(target=run_refresh)
    worker.start()
    try:
        assert started.wait(30), "Refresh erreichte die Berechnung nicht"
        t0 = time.monotonic()
        created = prod_client.post("/clients", json={
            "client_number": "C-SQLOCK-NEU", "first_name": "Neu", "last_name": "Sqlock", "advisor_id": m["advisor_id"],
        })
        updated = prod_client.put(f"/clients/{m['client_id']}", json={"canton": "ZH"})
        user_elapsed = time.monotonic() - t0
    finally:
        worker.join(60)
    assert not worker.is_alive()

    assert created.status_code == 201, created.text
    assert updated.status_code == 200, updated.text
    # Der Berater wartet nicht auf die Berechnung (Sperre nur fuer die kurzen Schreibschritte).
    assert user_elapsed < SLOW_SECONDS - 1, user_elapsed
    assert refresh_result["status"] == 200, refresh_result
    with prod_session_factory() as s:
        assert s.query(Client).filter(Client.last_name == "Sqlock").count() == 1
        assert s.query(Client).filter(Client.id == m["client_id"]).one().canton == "ZH"
        names = {t.trigger_name for t in s.query(ReviewTrigger).filter(ReviewTrigger.mandate_id == m["mandate_id"])}
    assert any("Review" in (n or "") or "review" in (n or "") for n in names), names


def test_refresh_does_not_overwrite_a_frequency_changed_during_the_calculation(
        prod_session_factory, prod_client, monkeypatch):
    """Kein verlorenes Update: aendert der Berater waehrend der Berechnung das
    Review-Intervall, schreibt der Refresh nicht den alten Stand zurueck."""
    m = h._seed_mandate(prod_session_factory, suffix="sqlockfreq", tenant_id=TENANT)
    _login_as(m["advisor_id"])
    monkeypatch.setattr("services.review_engine.build_target_payload_from_allocation",
                        lambda **k: {"buckets": [], "goal_analysis": []})
    first = prod_client.post(f"/mandates/{m['mandate_id']}/triggers/system-refresh")
    assert first.status_code == 200, first.text
    started = threading.Event()
    _slow_engine(monkeypatch, started)
    refresh_result: dict = {}
    worker = threading.Thread(target=lambda: refresh_result.update(
        status=prod_client.post(f"/mandates/{m['mandate_id']}/triggers/system-refresh").status_code))
    worker.start()
    try:
        assert started.wait(30)
        with prod_session_factory() as s:
            trig = s.query(ReviewTrigger).filter(ReviewTrigger.mandate_id == m["mandate_id"],
                                                 ReviewTrigger.trigger_type == "Zeit",
                                                 ReviewTrigger.is_system == 1).one()
            trig.frequency = "halbjährlich"
            s.commit()
    finally:
        worker.join(60)
    assert refresh_result["status"] == 200
    with prod_session_factory() as s:
        trig = s.query(ReviewTrigger).filter(ReviewTrigger.mandate_id == m["mandate_id"],
                                             ReviewTrigger.trigger_type == "Zeit",
                                             ReviewTrigger.is_system == 1).one()
        assert trig.frequency == "halbjährlich"


def test_lock_contention_is_a_clear_503_never_a_500(prod_session_factory, prod_client):
    """Haelt ein anderer Prozess die Sperre laenger als busy_timeout, antwortet
    das Speichern mit 503 + Retry-After und einem deutschen Satz (kein 500,
    nichts halb gespeichert)."""
    m = h._seed_mandate(prod_session_factory, suffix="sqlock503", tenant_id=TENANT)
    _login_as(m["advisor_id"])
    holder = prod_session_factory()
    try:
        holder.execute(text("UPDATE clients SET canton = 'BE' WHERE id = :id"), {"id": m["client_id"]})
        r = prod_client.put(f"/clients/{m['client_id']}", json={"canton": "ZH"})
    finally:
        holder.rollback()
        holder.close()
    assert r.status_code == 503, r.text
    assert r.headers.get("Retry-After")
    detail = r.json()["detail"]
    # C-H372-04: einziger Schreibschritt zurueckgerollt -> «nicht gespeichert» belegt.
    assert detail["reason_code"] == "DB_LOCK_CONTENTION_NOT_SAVED" and detail["retry_safe"] is True
    assert "erneut" in detail["message"] and "locked" not in detail["message"].lower()
    with prod_session_factory() as s:
        assert s.query(Client).filter(Client.id == m["client_id"]).one().canton != "ZH"


def test_lock_contention_classifier():
    from core.middleware import is_db_lock_contention

    class _Orig(Exception):
        def __init__(self, msg, sqlstate=None):
            super().__init__(msg)
            self.sqlstate = sqlstate
            self.pgcode = sqlstate

    assert is_db_lock_contention(OperationalError("x", {}, _Orig("database is locked")))
    assert is_db_lock_contention(OperationalError("x", {}, _Orig("database table is locked")))
    assert is_db_lock_contention(OperationalError("x", {}, _Orig("could not obtain lock", "55P03")))
    assert is_db_lock_contention(OperationalError("x", {}, _Orig("deadlock detected", "40P01")))
    assert not is_db_lock_contention(OperationalError("x", {}, _Orig("no such table: clients")))
    assert not is_db_lock_contention(OperationalError("x", {}, _Orig("canceling statement due to statement timeout", "57014")))


class _OpenWriteTracker:
    """Backend-unabhaengiger Beleg: wurde seit dem letzten COMMIT/ROLLBACK
    geschrieben (INSERT/UPDATE/DELETE)? SQLite schliesst ein aeusserstes
    SAVEPOINT beim RELEASE ab (pysqlite) und verdeckt das Muster; unter
    PostgreSQL bleibt die Transaktion offen. Gemessen wird deshalb die
    Transaktionsfuehrung selbst, nicht nur die SQLite-Sperre."""

    def __init__(self, engine):
        from sqlalchemy import event

        self.open_write = False
        self.seen_at_slow_fetch: list[bool] = []
        self._thread = None
        event.listen(engine, "after_cursor_execute", self._after)
        event.listen(engine, "commit", self._end)
        event.listen(engine, "rollback", self._end)

    def _after(self, conn, cursor, statement, params, context, executemany):
        if threading.get_ident() == self._thread and str(statement).lstrip().upper().startswith(
                ("INSERT", "UPDATE", "DELETE")):
            self.open_write = True

    def _end(self, conn):
        if threading.get_ident() == self._thread:
            self.open_write = False


def _slow_second_call_aggregator(started: threading.Event, tracker: "_OpenWriteTracker | None" = None):
    """Anbieter-Stub: erster Abruf sofort, zweiter blockiert SLOW_SECONDS (langsames Netz)."""
    from datetime import date as _date
    from decimal import Decimal

    calls = {"n": 0}

    def get_eod(symbol, on_date):
        calls["n"] += 1
        if tracker is not None and calls["n"] >= 2:
            tracker.seen_at_slow_fetch.append(tracker.open_write)
        if calls["n"] == 2:
            started.set()
            time.sleep(SLOW_SECONDS)
        return SimpleNamespace(symbol=symbol, date=_date(2026, 12, 31), close=Decimal("101.25"),
                               adjusted_close=None, currency="CHF", source="stub", volume=1000)

    def get_history(symbol, start, end):
        calls["n"] += 1
        if tracker is not None and calls["n"] >= 2:
            tracker.seen_at_slow_fetch.append(tracker.open_write)
        if calls["n"] == 2:
            started.set()
            time.sleep(SLOW_SECONDS)
        return []

    return SimpleNamespace(get_eod=get_eod, get_history=get_history, providers=[])


def _write_while(job, prod_session_factory, prod_client, m, started, tracker=None):
    result: dict = {}

    def run():
        if tracker is not None:
            tracker._thread = threading.get_ident()
        result.update(out=job())

    worker = threading.Thread(target=run)
    worker.start()
    try:
        assert started.wait(30), "Job erreichte den langsamen Abruf nicht"
        t0 = time.monotonic()
        updated = prod_client.put(f"/clients/{m['client_id']}", json={"canton": "GR"})
        elapsed = time.monotonic() - t0
    finally:
        worker.join(60)
    assert not worker.is_alive()
    return updated, elapsed, result


def test_daily_market_data_refresh_holds_no_lock_during_provider_calls(
        prod_session_factory, prod_client, monkeypatch):
    """Taeglicher Marktdaten-Abruf: der Netzabruf laeuft nie in einer offenen
    Schreibtransaktion (vorher: SAVEPOINT-Flush des ersten Kurses, dann
    Abruf des naechsten Symbols bei offener Sperre)."""
    import services.market_data_daily_refresh as mdr

    m = h._seed_mandate(prod_session_factory, suffix="sqlockmd", tenant_id=TENANT)
    _login_as(m["advisor_id"])
    started = threading.Event()
    tracker = _OpenWriteTracker(prod_session_factory.kw["bind"])
    monkeypatch.setattr(mdr, "_default_aggregator", lambda: _slow_second_call_aggregator(started, tracker))

    def job():
        with prod_session_factory() as s:
            return mdr.run_daily_market_data_refresh(s)

    updated, elapsed, result = _write_while(job, prod_session_factory, prod_client, m, started, tracker)
    assert updated.status_code == 200, updated.text
    assert elapsed < SLOW_SECONDS - 1, elapsed
    assert result["out"]["prices_added"] >= 2, result["out"]
    # jeder weitere Anbieterabruf (Klassen und FX) ohne offene Schreibtransaktion
    assert tracker.seen_at_slow_fetch and not any(tracker.seen_at_slow_fetch), tracker.seen_at_slow_fetch
    with prod_session_factory() as s:
        assert s.query(Client).filter(Client.id == m["client_id"]).one().canton == "GR"


def test_event_observation_followup_holds_no_lock_during_provider_calls(
        prod_session_factory, prod_client, monkeypatch):
    """w41b2-Nachlauf (#1190): je Reihe ein Abruf; die Bestaetigung der
    vorherigen Reihe ist abgeschlossen, bevor die naechste Reihe abgerufen wird."""
    import services.market_data_daily_refresh as mdr
    from services.market_data import asset_class_price_backfill as acb

    m = h._seed_mandate(prod_session_factory, suffix="sqlockev", tenant_id=TENANT)
    _login_as(m["advisor_id"])
    started = threading.Event()
    tracker = _OpenWriteTracker(prod_session_factory.kw["bind"])
    monkeypatch.setattr(mdr, "_default_aggregator", lambda: _slow_second_call_aggregator(started, tracker))
    monkeypatch.setattr(mdr, "pending_event_observation",
                        lambda db: {"prices": [("equities_ch", "S1"), ("equities_intl", "S2")], "fx": []})
    monkeypatch.setattr(acb, "pending_event_observation",
                        lambda db: {"prices": [("equities_ch", "S1"), ("equities_intl", "S2")], "fx": []})
    real_confirm = acb._confirm_price_status

    def confirm_and_write(db, aggregator, asset_class, symbol, dates, errors, conflicts):
        out = real_confirm(db, aggregator, asset_class, symbol, dates, errors, conflicts)
        aggregator.get_history(symbol, None, None)  # Abruf der Reihe (Stub zaehlt mit)
        db.execute(text("UPDATE clients SET updated_at = updated_at WHERE id = :id"), {"id": m["client_id"]})
        db.flush()
        return out

    monkeypatch.setattr(acb, "_confirm_price_status", confirm_and_write)
    mdr._followup_state.update(failures=0, last_attempt_at=None)

    def job():
        with prod_session_factory() as s:
            return mdr.run_event_observation_followup(s)

    updated, elapsed, result = _write_while(job, prod_session_factory, prod_client, m, started, tracker)
    assert updated.status_code == 200, updated.text
    assert elapsed < SLOW_SECONDS - 1, elapsed
    assert tracker.seen_at_slow_fetch == [False], tracker.seen_at_slow_fetch
    with prod_session_factory() as s:
        assert s.query(Client).filter(Client.id == m["client_id"]).one().canton == "GR"


def test_prepare_phase_writes_nothing_before_the_calculation(prod_session_factory, monkeypatch):
    """Vertrag der Rechenphase: bis und mit der langen Berechnung kein
    INSERT/UPDATE/DELETE (auch ohne den Zwischenabschluss des Endpunkts)."""
    import services.review_engine as engine
    from models.mandates import Mandate

    m = h._seed_mandate(prod_session_factory, suffix="sqlockprep", tenant_id=TENANT)
    tracker = _OpenWriteTracker(prod_session_factory.kw["bind"])
    tracker._thread = threading.get_ident()
    seen: list[bool] = []
    monkeypatch.setattr(engine, "_current_target_allocation_or_none",
                        lambda db, mandate_id: SimpleNamespace(id="alloc", context_artifacts_required=0))
    monkeypatch.setattr(engine, "ensure_runtime_reference_data",
                        lambda *a, **k: (SimpleNamespace(id="p"), SimpleNamespace(id="c")))
    monkeypatch.setattr(engine, "build_target_payload_from_allocation",
                        lambda **k: seen.append(tracker.open_write) or {"buckets": [], "goal_analysis": []})
    with prod_session_factory() as s:
        mandate = s.get(Mandate, m["mandate_id"])
        plan = engine.prepare_system_review_refresh(s, mandate, m["advisor_id"])
        assert seen == [False] and not tracker.open_write and not s.new and not s.dirty
        assert s.query(ReviewTrigger).filter(ReviewTrigger.mandate_id == m["mandate_id"]).count() == 0
        triggers = engine.apply_system_review_refresh(s, mandate, plan)
        s.commit()
    assert any(t.trigger_type == "Zeit" for t in triggers)
