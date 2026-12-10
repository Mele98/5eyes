"""H-226 B9 live auf PostgreSQL: SIEM-Export ueber alle Mandanten unter RLS.

Migrator-Schema, unprivilegierte Laufzeitrolle (Mitglied der Vertrauensrolle):

* der Worker exportiert die globale Auditkette lueckenlos, obwohl jede Firma fuer
  sich nur ihre eigenen Eintraege sieht;
* bleibt die Bestaetigung aus, rueckt die Position nicht vor;
* geht die Worker-Lease waehrend des Versands verloren, wird nichts
  festgeschrieben -- der naechste Worker sendet dieselben Eintraege erneut.

Uebersprungen ohne ``POSTGRES_TEST_DATABASE_URL``; im CI-Job ``postgres-rls``
Pflicht.
"""
from __future__ import annotations

import json
import os
import time

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

pytestmark = pytest.mark.skipif(
    not os.getenv("POSTGRES_TEST_DATABASE_URL"),
    reason="POSTGRES_TEST_DATABASE_URL nicht gesetzt; ohne echtes Postgres nicht pruefbar",
)

from config import settings  # noqa: E402
from tests.test_postgres_h226_b1_server_roles_live import server_db  # noqa: E402,F401
from tests.test_tenant_database_boundary import _raw_insert  # noqa: E402


@pytest.fixture()
def siem_db(server_db, monkeypatch):  # noqa: F811
    import database

    monkeypatch.setattr(settings, "siem_otlp_url", "https://siem.bank.example/v1/logs", raising=False)
    with server_db["owner"].begin() as conn:
        conn.execute(text("SELECT set_config('app.rls_bypass', 'on', true)"))
        for tid in ("t-a", "t-b"):
            _raw_insert(conn, "tenants", id=tid, display_name=tid, slug=tid)
            _raw_insert(conn, "users", id=f"adv-{tid}", username=f"adv-{tid}", tenant_id=tid, role="advisor")
    monkeypatch.setattr(database, "SessionLocal", lambda: Session(bind=server_db["app_engine"]()))
    return server_db


def _emit(info, tenant):
    from services.audit import log
    from services.tenant_context import set_tenant_context

    with Session(bind=info["app_engine"]()) as db:
        set_tenant_context(db, tenant)
        log(db, user_id=f"adv-{tenant}", user_name="B", table_name="clients", record_id="k", action="UPDATE",
            tenant_id=tenant)
        db.commit()


def _sequences(bodies: list[bytes]) -> list[int]:
    out = []
    for body in bodies:
        for record in json.loads(body)["resourceLogs"][0]["scopeLogs"][0]["logRecords"]:
            values = {a["key"]: a["value"] for a in record["attributes"]}
            assert values["ares.audit.chain_ok"] == {"boolValue": True}, values
            out.append(int(values["ares.audit.sequence"]["intValue"]))
    return out


def _position(info) -> int:
    with info["owner"].begin() as conn:
        return conn.execute(text("SELECT coalesce(max(last_sequence), 0) FROM siem_export_state")).scalar()


def test_worker_exports_the_global_chain_across_tenants(siem_db):
    from services import siem_export as siem

    for tenant in ("t-a", "t-b", "t-a"):
        _emit(siem_db, tenant)
    sent: list[bytes] = []

    def refuse(_body):
        raise siem.SiemDeliveryError("http_503")

    with pytest.raises(siem.SiemDeliveryError):
        siem.run_cycle(sender=refuse)
    assert _position(siem_db) == 0
    count = siem.run_cycle(sender=sent.append)
    sequences = _sequences(sent)
    assert count == len(sequences) >= 3 and sequences == list(range(1, count + 1))
    assert _position(siem_db) == count
    assert siem.run_cycle(sender=sent.append) == 0


def test_lost_lease_during_delivery_commits_nothing(siem_db):
    import database
    from services import siem_export as siem

    _emit(siem_db, "t-a")
    now = int(time.time())
    with siem_db["owner"].begin() as conn:
        conn.execute(text("INSERT INTO worker_leases (name, holder, fencing_token, acquired_at, heartbeat_at, "
                          "expires_at) VALUES (:n, 'alt', 1, :t, :t, :e)"),
                     {"n": database.WORKER_LEASE_NAME, "t": now, "e": now + 600})
    sent: list[bytes] = []

    def takeover(body):
        sent.append(body)
        with siem_db["owner"].begin() as conn:
            conn.execute(text("UPDATE worker_leases SET holder = 'neu', fencing_token = 2"))

    database.set_worker_fence(1, "alt")
    try:
        with pytest.raises(database.FencingLost):
            siem.run_cycle(sender=takeover)
    finally:
        database.set_worker_fence(None, None)
    assert _position(siem_db) == 0
    again: list[bytes] = []
    siem.run_cycle(sender=again.append)
    assert again == sent  # byte-gleich: der Empfaenger dedupliziert ueber ares.audit.id
