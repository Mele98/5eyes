"""R5 sqlock / Codex H-372 gegen ECHTES PostgreSQL (FORCE RLS, Alembic head).

Die Systempruefung schliesst zwischen Rechen- und Schreibphase ab
(Zwischen-Commit). Codex: vor Mehrfirmenbetrieb beide Firmen nacheinander am
selben Pool pruefen, mit Commit bzw. Rollback und leerem Kontext danach.

Pool mit genau EINER Verbindung (``pool_size=1``): beide Firmen laufen auf
derselben physischen Verbindung (gleiche ``pg_backend_pid``).

1. Firma A: Eingangsversion erfassen, Zwischen-Commit, Schreibphase mit
   ``FOR UPDATE`` auf das Mandat unter RLS, Commit. Danach veraltete Pruefung:
   ein neues Ziel nach der Erfassung -> ``SystemReviewInputsChanged``, nichts
   geschrieben.
2. Firma B auf derselben Verbindung: sieht nichts von A, schreibt, Rollback.
3. Session ohne Kontext: leerer ``app.tenant_id``, keine Zeile sichtbar.

Ohne ``POSTGRES_TEST_DATABASE_URL`` uebersprungen (im CI-Job ``postgres-rls``
gesetzt, eigener Schritt mit ``-v -rA``). Werte synthetisch.
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

import main as _model_registry  # noqa: F401
from models.mandates import Mandate
from models.review import ReviewTrigger
from models.wealth import Goal
from services import review_engine as engine
from tests.test_postgres_mandate_evidence_tenant_boundary_live import (  # noqa: F401
    POSTGRES_URL, _alembic_cfg, _qi, _scoped_url, pytestmark,
)
from tests.test_tenant_database_boundary import _raw_insert

NOW = "2027-01-02T08:00:00.000Z"
TODAY = "2027-01-02"


@pytest.fixture(scope="module")
def pg():
    pytest.importorskip("psycopg")
    from alembic import command

    from services.postgres_rls import ensure_postgres_rls_policies
    from services.tenant_context import attach_tenant_context_reset

    token = uuid.uuid4().hex[:12]
    schema, role, password = f"sqlock_{token}", f"sqlock_app_{token}", f"pw_{token}"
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
            for uid, tid in (("adv", "t-a"), ("adv-b", "t-b")):
                _raw_insert(conn, "users", id=uid, username=uid, tenant_id=tid)
            for cid, tid, adv in (("c-a", "t-a", "adv"), ("c-b", "t-b", "adv-b")):
                _raw_insert(conn, "clients", id=cid, client_number=cid, tenant_id=tid, advisor_id=adv)
        with Session(owner) as s:
            for mid, cid, tid in (("m-a", "c-a", "t-a"), ("m-b", "c-b", "t-b")):
                s.add(Mandate(id=mid, client_id=cid, mandate_number=f"M-{mid}", mandate_type="Anlageberatung",
                              opened_at="2026-03-01", tenant_id=tid, created_at=NOW, updated_at=NOW))
            s.commit()
        with owner.begin() as conn:
            ensure_postgres_rls_policies(conn)
            conn.execute(text(f"CREATE ROLE {_qi(role)} LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD '{password}'"))
            conn.execute(text(f"GRANT USAGE ON SCHEMA {_qi(schema)} TO {_qi(role)}"))
            conn.execute(text(
                f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {_qi(schema)} TO {_qi(role)}"))
            conn.execute(text(f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA {_qi(schema)} TO {_qi(role)}"))
        app_url = make_url(scoped).set(username=role, password=password).render_as_string(hide_password=False)
        app = create_engine(app_url, future=True, pool_size=1, max_overflow=0, pool_timeout=10)
        attach_tenant_context_reset(app)
        yield {"app": app, "owner": owner}
    finally:
        if app is not None:
            app.dispose()
        owner.dispose()
        with admin.begin() as conn:
            conn.execute(text(f"DROP SCHEMA IF EXISTS {_qi(schema)} CASCADE"))
            conn.execute(text(f"DROP ROLE IF EXISTS {_qi(role)}"))
        admin.dispose()


def _session(pg, tenant_id):
    from services.tenant_context import set_tenant_context

    session = sessionmaker(bind=pg["app"], expire_on_commit=False, autoflush=False)()
    if tenant_id is not None:
        set_tenant_context(session, tenant_id)
    return session


def _plan(db, mandate):
    """Rechenphase ohne Engine (nur Jahresreview); Eingangsversion wie im Produkt."""
    return engine.SystemReviewRefreshPlan(
        now=NOW, today=TODAY, review_anchor=mandate.opened_at,
        inputs=engine.capture_system_review_inputs(db, mandate),
    )


def test_two_firms_one_pool_connection_commit_rollback_and_empty_context(pg):
    pids = set()
    # 1. Firma A: erfassen -> Zwischen-Commit -> Schreibphase (FOR UPDATE unter RLS) -> Commit
    a = _session(pg, "t-a")
    try:
        pids.add(a.execute(text("SELECT pg_backend_pid()")).scalar())
        mandate = a.get(Mandate, "m-a")
        assert mandate is not None
        plan = _plan(a, mandate)
        a.commit()  # Zwischen-Commit wie im Endpunkt; after_begin setzt den Kontext neu
        assert a.execute(text("SELECT current_setting('app.tenant_id', true)")).scalar() == "t-a"
        engine.apply_system_review_refresh(a, mandate, plan)
        a.commit()
        rows = a.query(ReviewTrigger).filter(ReviewTrigger.mandate_id == "m-a").all()
        assert [(r.trigger_name, r.tenant_id) for r in rows] == [(engine.SYSTEM_TRIGGER_REVIEW, "t-a")]
        # Anlage (INSERT) plus Setzen der Felder (UPDATE im selben Flush-Zyklus) = 1
        generation = rows[0].generation
        assert generation == 1
        a.commit()
        # veraltete Pruefung: neues Ziel nach der Erfassung -> nichts geschrieben
        stale = _plan(a, mandate)
        a.commit()
        a.add(Goal(id="g-a-new", mandate_id="m-a", client_id="c-a", tenant_id="t-a", goal_family="Vermoegen",
                   goal_type="Vermoegensziel", label="Neues Ziel", rank=1, goal_scope="Beratungsvermögen",
                   value_mode="nominal", target_wealth_rappen=100_000_00, target_date="2035-12-31",
                   is_ongoing=0, hardness="Primaer", is_active=1, created_at=NOW, updated_at=NOW))
        a.commit()
        with pytest.raises(engine.SystemReviewInputsChanged):
            engine.apply_system_review_refresh(a, mandate, stale)
        a.rollback()
        assert a.query(ReviewTrigger.generation).filter(ReviewTrigger.mandate_id == "m-a").scalar() == generation
        a.commit()
    finally:
        a.close()

    # 2. Firma B auf derselben Poolverbindung: sieht nichts von A, schreibt, Rollback
    b = _session(pg, "t-b")
    try:
        pids.add(b.execute(text("SELECT pg_backend_pid()")).scalar())
        assert b.query(ReviewTrigger).count() == 0
        assert b.get(Mandate, "m-a") is None
        mandate_b = b.get(Mandate, "m-b")
        plan_b = _plan(b, mandate_b)
        b.commit()
        engine.apply_system_review_refresh(b, mandate_b, plan_b)
        assert b.query(ReviewTrigger).filter(ReviewTrigger.mandate_id == "m-b").count() == 1
        b.rollback()
        assert b.query(ReviewTrigger).count() == 0
        b.commit()
    finally:
        b.close()

    # 3. ohne Kontext: leerer Mandant, keine Zeile sichtbar
    empty = _session(pg, None)
    try:
        pids.add(empty.execute(text("SELECT pg_backend_pid()")).scalar())
        assert (empty.execute(text("SELECT current_setting('app.tenant_id', true)")).scalar() or "") == ""
        assert empty.execute(text("SELECT count(*) FROM review_triggers")).scalar() == 0
        assert empty.execute(text("SELECT count(*) FROM mandates")).scalar() == 0
        empty.rollback()
    finally:
        empty.close()
    assert len(pids) == 1, pids  # dieselbe physische Verbindung fuer alle drei

    with pg["owner"].connect() as conn:
        rows = conn.execute(text(
            "SELECT mandate_id, tenant_id, generation FROM review_triggers ORDER BY mandate_id")).all()
    assert [tuple(r) for r in rows] == [("m-a", "t-a", 1)]
