"""H-226 B7 live auf PostgreSQL: Outbox unter RLS, Zustellung genau einmal.

Migrator-Schema, unprivilegierte App-Rolle (Mitglied der Vertrauensrolle):

* ein Fachereignis im Firmenkontext landet mit Mandant in der Outbox; die
  andere Firma sieht es nicht, ohne Kontext niemand;
* der Worker (Systemsitzung, Operator-Bypass) plant ueber alle Mandanten;
* zwei gleichzeitige Zusteller derselben faelligen Zustellung: genau ein Versand
  (Zeilensperre mit SKIP LOCKED), genau ein Zustell-Audit-Eintrag;
* Outbox und Zustell-Audit sind unveraenderlich (PG-Funktion).

Uebersprungen ohne ``POSTGRES_TEST_DATABASE_URL``; im CI-Job ``postgres-rls``
Pflicht.
"""
from __future__ import annotations

import os
import socket
import threading
import time

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

POSTGRES_URL = os.getenv("POSTGRES_TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not POSTGRES_URL,
    reason="POSTGRES_TEST_DATABASE_URL nicht gesetzt; ohne echtes Postgres nicht pruefbar",
)

from config import settings  # noqa: E402
from tests.test_h226_b7_event_delivery import EVENT_VALUES  # noqa: E402
from tests.test_h226_dual_control import POLICY, approve_action  # noqa: E402
from tests.test_postgres_h226_b1_server_roles_live import server_db  # noqa: E402,F401
from tests.test_tenant_database_boundary import _raw_insert  # noqa: E402


@pytest.fixture()
def events_db(server_db, monkeypatch):  # noqa: F811
    from services import machine_auth

    for key, value in EVENT_VALUES.items():
        monkeypatch.setattr(settings, key, value, raising=False)
    with server_db["owner"].begin() as conn:
        conn.execute(text("SELECT set_config('app.rls_bypass', 'on', true)"))
        for tid in ("t-a", "t-b"):
            _raw_insert(conn, "tenants", id=tid, display_name=tid, slug=tid)
            _raw_insert(conn, "users", id=f"adv-{tid}", username=f"adv-{tid}", tenant_id=tid, role="advisor")
            _raw_insert(conn, "clients", id=f"k-{tid}", client_number=f"N-{tid}", tenant_id=tid,
                        advisor_id=f"adv-{tid}")
    with Session(bind=server_db["owner"]) as db:
        machine_auth.register_machine_client(db, tenant_id="t-a", client_id="crm-a", display_name="CRM",
                                             scopes=["events:manage"], requested_by="ops-1", approved_by="sec-1")
        db.commit()
    return server_db


def _app(info, tenant):
    from services.tenant_context import set_tenant_context

    session = Session(bind=info["app_engine"]())
    if tenant:
        set_tenant_context(session, tenant)
    return session


def _emit(info, tenant):
    from services.audit import log

    with _app(info, tenant) as db:
        log(db, user_id=f"adv-{tenant}", user_name="B", table_name="clients", record_id=f"k-{tenant}",
            action="UPDATE", client_id=f"k-{tenant}", tenant_id=tenant)
        db.commit()


def test_outbox_is_tenant_isolated(events_db):
    _emit(events_db, "t-a")
    _emit(events_db, "t-b")
    for tenant in ("t-a", "t-b"):
        with _app(events_db, tenant) as db:
            rows = db.execute(text("SELECT tenant_id, object_id FROM event_outbox")).all()
        assert [tuple(r) for r in rows] == [(tenant, f"k-{tenant}")]
    with _app(events_db, None) as db:
        assert db.execute(text("SELECT count(*) FROM event_outbox")).scalar() == 0


def test_worker_plans_across_tenants_and_delivers_exactly_once(events_db, monkeypatch):
    import database
    from services import event_delivery as ev

    monkeypatch.setattr(ev, "_public", lambda address: True)
    monkeypatch.setattr(settings, "dual_control_policy", POLICY, raising=False)
    approve_action(lambda: Session(bind=events_db["owner"]), "webhook_subscribe",
                   {"source_client_id": "crm-a", "target_url": "https://crm.bank.example/ares",
                    "event_types": ["client.updated"]})
    time.sleep(0.01)
    _emit(events_db, "t-a")
    factory = lambda: Session(bind=events_db["app_engine"]())  # noqa: E731
    monkeypatch.setattr(database, "SessionLocal", factory)
    with database.system_session() as db:
        assert ev.plan_deliveries(db) == 1
        db.commit()

    sent, barrier = [], threading.Barrier(2)

    def slow_sender(target, headers, body, timeout):
        sent.append(headers["webhook-id"])
        time.sleep(0.5)
        return 200

    def resolver(host, port, type=None):  # noqa: A002
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", port))]

    results = []

    def run():
        with database.system_session() as db:
            barrier.wait()
            results.append(ev.dispatch_due(db, sender=slow_sender, resolver=resolver))

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert len(sent) == 1
    assert sorted(r["delivered"] for r in results) == [0, 1]
    with events_db["owner"].begin() as conn:
        conn.execute(text("SELECT set_config('app.rls_bypass', 'on', true)"))
        assert conn.execute(text("SELECT count(*) FROM event_delivery_attempts")).scalar() == 1
        assert conn.execute(text("SELECT status FROM event_deliveries")).scalar() == "delivered"


@pytest.mark.parametrize("statement", ["UPDATE event_outbox SET event_type = 'x'", "DELETE FROM event_outbox"])
def test_outbox_is_append_only(events_db, statement):
    _emit(events_db, "t-a")
    with pytest.raises(DBAPIError, match="event_outbox"):
        with events_db["owner"].begin() as conn:
            conn.execute(text(statement))
