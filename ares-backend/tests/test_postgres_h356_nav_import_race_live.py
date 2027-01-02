"""Codex H-356 (#1184) gegen ECHTES PostgreSQL: Rennen um NAV-Importfreigaben.

Zwei echte Verbindungen der unprivilegierten App-Rolle (FORCE RLS, Alembic
head), zwei Threads mit Startbarriere, keine Simulation:

(a) Zurueckziehen durch den Einreicher gleichzeitig mit der Freigabe;
(b) zwei gleichzeitige Erstfreigaben (zwei Auftraege, noch keine Reihe);
(c) zwei Freigaben auf eine bestehende Reihe.

Je Fall: einmal Erfolg, einmal 409, genau eine Version und genau ein passender
Audit-Eintrag. Der Gewinner committet erst, wenn PostgreSQL den Verlierer als
wartend zeigt (``pg_stat_activity.wait_event_type = 'Lock'``): Die Ueberlappung
ist damit belegt, nicht angenommen.

Ohne ``POSTGRES_TEST_DATABASE_URL`` uebersprungen (im CI-Job ``postgres-rls``
gesetzt, dort eigener Schritt mit ``-v -rA``, kein Skip). Werte synthetisch,
Stichtag der Pruefung eingefroren (2027-01-02).
"""
from __future__ import annotations

import threading
import time
import uuid
from datetime import date as Date

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

import main as _model_registry  # noqa: F401
from config import settings
from core.reason_codes import DomainError
from models.integration import DualControlRequest
from models.nav_history import FundNavImportBatch, FundNavPoint, FundNavSeries
from models.review import AuditLog, Product
from models.users import User
from services import dual_control
from services import nav_history_import as nav
from tests.test_postgres_mandate_evidence_tenant_boundary_live import (  # noqa: F401
    POSTGRES_URL, _alembic_cfg, _qi, _scoped_url, pytestmark,
)
from tests.test_tenant_database_boundary import _raw_insert

NOW = "2026-12-30T08:00:00.000Z"
TENANT = "t-a"
ISIN = "CH9990001115"
SIX = {"calendar": "XSWX", "reference": "Fondsvertrag § 16 Ziff. 1 (Bewertung an Bankwerktagen)",
       "valid_from": "2020-01-01"}
FIRST = [{"date": "2022-03-07", "nav": "100.00"}, {"date": "2022-03-08", "nav": "100.10"}]
WAIT_TIMEOUT = 20.0


@pytest.fixture(scope="module")
def pg():
    pytest.importorskip("psycopg")
    from alembic import command

    from services.postgres_rls import ensure_postgres_rls_policies
    from services.tenant_context import attach_tenant_context_reset

    token = uuid.uuid4().hex[:12]
    schema, role, password = f"h356nav_{token}", f"h356nav_app_{token}", f"pw_{token}"
    admin = create_engine(POSTGRES_URL, future=True)
    with admin.begin() as conn:
        conn.execute(text(f"CREATE SCHEMA {_qi(schema)}"))
    scoped = _scoped_url(POSTGRES_URL, schema)
    owner = create_engine(scoped, future=True)
    app = None
    try:
        command.upgrade(_alembic_cfg(scoped), "head")
        with owner.begin() as conn:
            for tid in ("t-a", "t-b"):
                _raw_insert(conn, "tenants", id=tid, display_name=tid, slug=tid)
            for uid, tid in (("adm-a", "t-a"), ("adm-b", "t-a"), ("adm-c", "t-a"), ("adm-x", "t-b")):
                _raw_insert(conn, "users", id=uid, username=uid, tenant_id=tid, role="admin")
            ensure_postgres_rls_policies(conn)
            conn.execute(text(f"CREATE ROLE {_qi(role)} LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD '{password}'"))
            conn.execute(text(f"GRANT USAGE ON SCHEMA {_qi(schema)} TO {_qi(role)}"))
            conn.execute(text(
                f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {_qi(schema)} TO {_qi(role)}"))
            conn.execute(text(f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA {_qi(schema)} TO {_qi(role)}"))
        app_url = make_url(scoped).set(username=role, password=password).render_as_string(hide_password=False)
        app = create_engine(app_url, future=True, pool_size=6, max_overflow=0)
        attach_tenant_context_reset(app)
        yield {"app": app, "owner": owner, "admin": admin, "role": role}
    finally:
        if app is not None:
            app.dispose()
        owner.dispose()
        with admin.begin() as conn:
            conn.execute(text(f"DROP SCHEMA IF EXISTS {_qi(schema)} CASCADE"))
            conn.execute(text(f"DROP ROLE IF EXISTS {_qi(role)}"))
        admin.dispose()


@pytest.fixture()
def ctx(pg, monkeypatch):
    """Je Test eine eigene Anteilsklasse (eigene Reihe), gleicher Mandant."""
    monkeypatch.setattr(settings, "dual_control_policy", "", raising=False)
    monkeypatch.setattr(nav, "zurich_today", lambda: Date(2027, 1, 2))
    pid = f"p-{uuid.uuid4().hex[:8]}"
    isin = _isin(pid)
    with _session(pg) as db:
        db.add(Product(id=pid, tenant_id=TENANT, isin=isin, product_name=f"Fonds {pid}", product_type="Fonds",
                       asset_class="Obligationen", currency="CHF", nav_frequency="daily", is_active=1,
                       created_at=NOW, updated_at=NOW))
        db.commit()
    return {**pg, "product": pid, "isin": isin}


def _isin(seed: str) -> str:
    """Synthetische CH-ISIN mit gueltiger Pruefziffer (Luhn ueber die Ziffernfolge)."""
    body = "CH" + f"{uuid.uuid5(uuid.NAMESPACE_URL, seed).int % 10**9:09d}"
    digits = "".join(str(int(c, 36)) for c in body)
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch) * (2 if i % 2 == 0 else 1)
        total += n - 9 if n > 9 else n
    return body + str((10 - total % 10) % 10)


def _session(pg):
    from services.tenant_context import set_tenant_context

    session = sessionmaker(bind=pg["app"], expire_on_commit=False, autoflush=False)()
    set_tenant_context(session, TENANT)
    return session


def _payload(ctx, rows, **over):
    out = {"share_class": {"isin": ctx["isin"]}, "currency": "CHF", "nav_frequency": "daily",
           "return_basis": "TR", "source": "Fondsleitung, Monatsreporting", "valuation_calendars": [SIX],
           "rows": rows}
    out.update(over)
    return out


def _stage(ctx, rows, uid="adm-a") -> dict:
    import json

    raw = json.dumps(_payload(ctx, rows)).encode()
    with _session(ctx) as db:
        user = db.get(User, uid)
        status, out, _again = nav.stage_import(db, user, TENANT, nav.parse_batch(nav.loads_json(raw)),
                                               idempotency_key=f"h356-{uuid.uuid4().hex}", raw_request=raw)
        db.commit()
    assert status == 201, out
    return out


def _waiting(ctx) -> int:
    with ctx["admin"].connect() as conn:
        return conn.execute(text(
            "SELECT count(*) FROM pg_stat_activity WHERE usename = :r AND wait_event_type = 'Lock'"),
            {"r": ctx["role"]}).scalar()


def _race(ctx, work_a, work_b) -> dict:
    """Beide Arbeiten starten an einer Barriere auf je einer eigenen Verbindung.
    Wer zuerst fertig ist, haelt seine Transaktion offen, bis PostgreSQL die andere
    als wartend meldet (oder diese fertig ist), und committet dann. Ergebnis je
    Seite: ``ok`` oder der DomainError; dazu, ob das Warten beobachtet wurde."""
    barrier = threading.Barrier(2, timeout=WAIT_TIMEOUT)
    done = {"a": threading.Event(), "b": threading.Event()}
    out: dict = {"observed_wait": False}

    def side(name, other, work):
        db = _session(ctx)
        try:
            db.connection()  # Verbindung (und Mandantenkontext) vor der Barriere
            barrier.wait()
            try:
                work(db)
            except DomainError as exc:
                db.rollback()
                out[name] = exc
                return
            deadline = time.monotonic() + WAIT_TIMEOUT
            while not done[other].is_set() and time.monotonic() < deadline:
                if _waiting(ctx) >= 1:
                    out["observed_wait"] = True
                    break
                time.sleep(0.05)
            db.commit()
            out[name] = "ok"
        except BaseException as exc:  # noqa: BLE001 -- an den Test durchreichen
            db.rollback()
            out[name] = exc
        finally:
            done[name].set()
            db.close()

    threads = [threading.Thread(target=side, args=("a", "b", work_a), daemon=True),
               threading.Thread(target=side, args=("b", "a", work_b), daemon=True)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(WAIT_TIMEOUT * 3)
    assert not any(t.is_alive() for t in threads), "Rennen haengt"
    return out


def _approve(request_id, uid):
    def work(db):
        dual_control.approve_request(db, db.get(User, uid), request_id)
    return work


def _withdraw(request_id, uid):
    def work(db):
        dual_control.reject_request(db, db.get(User, uid), request_id)
    return work


def _one_success_one_409(out, code):
    results = [out["a"], out["b"]]
    assert results.count("ok") == 1, out
    loser = next(r for r in results if r != "ok")
    assert isinstance(loser, DomainError), out
    assert loser.http_status == 409 and str(loser.reason_code) == code, (loser.http_status, loser.reason_code)
    assert out["observed_wait"] is True, "keine echte Ueberlappung beobachtet"
    return "a" if out["a"] == "ok" else "b"


def _state(ctx):
    with _session(ctx) as db:
        series = db.query(FundNavSeries).filter(FundNavSeries.product_id == ctx["product"]).all()
        audits = db.query(AuditLog).filter(AuditLog.table_name == "fund_nav_series").all()
        sid = {s.id for s in series}
        series_audits = [a for a in audits if a.record_id in sid]
        points = (db.query(FundNavPoint).filter(FundNavPoint.series_id.in_(sid)).all() if sid else [])
        return series, series_audits, points


def _request_audits(ctx, request_id, field):
    with _session(ctx) as db:
        return db.query(AuditLog).filter(AuditLog.table_name == "dual_control_requests",
                                         AuditLog.record_id == request_id,
                                         AuditLog.field_name == field).count()


@pytest.mark.parametrize("head_start", ["withdraw", "approve"])
def test_a_withdraw_by_the_submitter_races_the_approval(ctx, head_start):
    staged = _stage(ctx, FIRST)
    rid = staged["dual_control_request_id"]
    withdraw, approve = _withdraw(rid, "adm-a"), _approve(rid, "adm-b")

    def delayed(work):
        def run(db):
            time.sleep(0.3)  # Vorsprung der anderen Seite, beide laufen echt parallel
            work(db)
        return run

    a, b = (withdraw, delayed(approve)) if head_start == "withdraw" else (approve, delayed(withdraw))
    out = _race(ctx, a, b)
    winner = _one_success_one_409(out, "DUAL_CONTROL_NOT_PENDING")
    assert winner == "a"
    series, audits, points = _state(ctx)
    with _session(ctx) as db:
        request = db.get(DualControlRequest, rid)
        batch = db.get(FundNavImportBatch, staged["id"])
    if head_start == "withdraw":
        assert request.status == "rejected" and request.decided_by_user_id == "adm-a"
        assert series == [] and audits == [] and points == [] and batch.status == "staged"
        assert _request_audits(ctx, rid, f"{nav.NAV_IMPORT_ACTION}:reject") == 1
        assert _request_audits(ctx, rid, f"{nav.NAV_IMPORT_ACTION}:approve") == 0
    else:
        assert request.status == "approved" and request.decided_by_user_id == "adm-b"
        assert [s.version for s in series] == [1] and batch.status == "applied" and len(points) == 2
        assert [(a.action, staged["id"] in a.new_value) for a in audits] == [("APPROVE", True)]
        assert _request_audits(ctx, rid, f"{nav.NAV_IMPORT_ACTION}:approve") == 1
        assert _request_audits(ctx, rid, f"{nav.NAV_IMPORT_ACTION}:reject") == 0


def test_b_two_simultaneous_first_approvals_create_exactly_one_series(ctx):
    one = _stage(ctx, FIRST)
    two = _stage(ctx, [{"date": "2022-03-07", "nav": "100.00"}, {"date": "2022-03-08", "nav": "100.20"}])
    assert one["series_state_before"] is None and two["series_state_before"] is None
    out = _race(ctx, _approve(one["dual_control_request_id"], "adm-b"),
                _approve(two["dual_control_request_id"], "adm-c"))
    winner = _one_success_one_409(out, "NAV_BATCH_STATE_CHANGED")
    won, lost = (one, two) if winner == "a" else (two, one)
    series, audits, points = _state(ctx)
    assert [s.version for s in series] == [1]
    assert {p.batch_id for p in points} == {won["id"]} and len(points) == 2
    assert [(a.action, won["id"] in a.new_value) for a in audits] == [("APPROVE", True)]
    with _session(ctx) as db:
        assert db.get(FundNavImportBatch, won["id"]).status == "applied"
        assert db.get(FundNavImportBatch, lost["id"]).status == "staged"
        assert db.get(DualControlRequest, lost["dual_control_request_id"]).status == "pending"
    assert _request_audits(ctx, won["dual_control_request_id"], f"{nav.NAV_IMPORT_ACTION}:approve") == 1
    assert _request_audits(ctx, lost["dual_control_request_id"], f"{nav.NAV_IMPORT_ACTION}:approve") == 0


def test_c_two_approvals_on_an_existing_series_write_exactly_one_new_version(ctx):
    base = _stage(ctx, FIRST)
    with _session(ctx) as db:
        dual_control.approve_request(db, db.get(User, "adm-b"), base["dual_control_request_id"])
        db.commit()
    one = _stage(ctx, [*FIRST, {"date": "2022-03-09", "nav": "100.20"}])
    two = _stage(ctx, [*FIRST, {"date": "2022-03-09", "nav": "100.30"}])
    assert one["series_state_before"] == two["series_state_before"] is not None
    out = _race(ctx, _approve(one["dual_control_request_id"], "adm-b"),
                _approve(two["dual_control_request_id"], "adm-c"))
    winner = _one_success_one_409(out, "NAV_BATCH_STATE_CHANGED")
    won, lost = (one, two) if winner == "a" else (two, one)
    series, audits, points = _state(ctx)
    assert [s.version for s in series] == [2] and series[0].state_sha256 == won["series_state_after"]
    assert sorted(p.nav_date for p in points) == ["2022-03-07", "2022-03-08", "2022-03-09"]
    assert {p.batch_id for p in points if p.nav_date == "2022-03-09"} == {won["id"]}
    matching = [a for a in audits if won["id"] in a.new_value]
    assert [a.action for a in matching] == ["APPROVE"]
    assert not [a for a in audits if lost["id"] in a.new_value]
    assert sorted(a.action for a in audits) == ["APPROVE", "APPROVE"]  # Erstanlage + genau eine Verlaengerung
    with _session(ctx) as db:
        assert db.get(FundNavImportBatch, lost["id"]).status == "staged"
