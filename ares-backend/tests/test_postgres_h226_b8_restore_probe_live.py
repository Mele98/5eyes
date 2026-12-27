"""H-226 B8 live auf PostgreSQL: Restore-Probe (AC-31, AC-60, AC-68) und Lease-Fencing (AC-30).

Migrator-Schema wie beim Institut. Belegt:

* ein sauber wiederhergestellter Stand besteht alle Pruefungen (Schema, RLS,
  Auditkette, Mandantenzaehlung, Schluesselzugriff, Beratungsentscheide,
  Loeschjournal);
* eine manipulierte Auditkette, ein nicht entpackbarer Mandantenschluessel
  und eine im Journal stehende, in der Sicherung aber noch nicht vollzogene
  Loeschung lassen die Probe scheitern; ``--apply-erasures`` wendet die
  Loeschung erneut an, danach besteht sie;
* zwei Worker: der zweite bekommt die Lease erst nach Ablauf, mit hoeherem
  Token; der erste kann danach nichts mehr festschreiben.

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

POSTGRES_URL = os.getenv("POSTGRES_TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not POSTGRES_URL,
    reason="POSTGRES_TEST_DATABASE_URL nicht gesetzt; ohne echtes Postgres nicht pruefbar",
)

import database  # noqa: E402
from config import settings  # noqa: E402
from tests.test_postgres_h226_b1_server_roles_live import server_db  # noqa: E402,F401
from tests.test_tenant_database_boundary import _raw_insert  # noqa: E402


@pytest.fixture()
def restored(server_db, tmp_path, monkeypatch):  # noqa: F811
    from services.audit import log
    from services.tenant_context import set_operator_bypass
    from services.tenant_crypto import get_tenant_dek

    from services.client_erasure import ERASURE_LEDGER_FILENAME, initialize_erasure_journal

    monkeypatch.setattr(settings, "erasure_journal_dir", str(tmp_path / "journal"), raising=False)
    monkeypatch.setattr(settings, "erasure_journal_head_dir", str(tmp_path / "kopf"), raising=False)
    monkeypatch.setattr(settings, "erasure_journal_key", "a2FuYXJpZW4tam91cm5hbC1zY2hsdWVzc2VsLTAwMDAwMDAx", raising=False)
    initialize_erasure_journal(tmp_path / "journal" / ERASURE_LEDGER_FILENAME)
    with server_db["owner"].begin() as conn:
        conn.execute(text("SELECT set_config('app.rls_bypass', 'on', true)"))
        _raw_insert(conn, "tenants", id="t-a", display_name="t-a", slug="t-a")
        _raw_insert(conn, "users", id="adv", username="adv", tenant_id="t-a", role="advisor")
        for cid in ("k-1", "k-2"):
            _raw_insert(conn, "clients", id=cid, client_number=f"N-{cid}", tenant_id="t-a", advisor_id="adv",
                        first_name="Anna")
    with Session(bind=server_db["owner"]) as db:
        set_operator_bypass(db, True)
        get_tenant_dek(db, "t-a")
        for i in range(3):
            log(db, user_id="adv", user_name="B", table_name="clients", record_id="k-1", action="UPDATE",
                field_name=f"f{i}", tenant_id="t-a")
            db.commit()
    return server_db


def _probe(info, **kwargs):
    from scripts.server_restore_probe import probe

    return probe(info["owner"], **kwargs)


def test_clean_restore_passes_every_check(restored):
    report = _probe(restored)
    assert report["status"] == "ok", json.dumps(report)
    checks = report["checks"]
    assert set(checks) == {"schema", "rls", "audit_chain", "tenants", "tenant_keys", "envelopes", "erasures"}
    assert checks["tenants"]["counts"]["t-a"] == {"clients": 2, "mandates": 0}
    assert checks["audit_chain"]["checked"] >= 3 and "Anna" not in json.dumps(report)


def test_tampered_audit_chain_and_broken_tenant_key_fail_the_probe(restored):
    with restored["owner"].begin() as conn:
        conn.execute(text("SET LOCAL session_replication_role = replica"))
        conn.execute(text("UPDATE audit_log SET new_value = 'manipuliert' WHERE field_name = 'f1'"))
        conn.execute(text("UPDATE tenants SET encrypted_dek = 'akw1.kaputt' WHERE id = 't-a'"))
    report = _probe(restored)
    assert report["status"] == "refused"
    assert report["checks"]["audit_chain"]["ok"] is False
    assert report["checks"]["tenant_keys"] == {"ok": False, "failed_tenants": ["t-a"]}


def test_journal_erasure_missing_in_backup_blocks_until_reapplied(restored):
    from services.client_erasure import erase_client_personal_data
    from services.tenant_context import set_operator_bypass

    with Session(bind=restored["owner"]) as db:
        set_operator_bypass(db, True)
        erase_client_personal_data(db, "k-1", reason="DSG Art. 32 Begehren der betroffenen Person")
        db.commit()
    with restored["owner"].begin() as conn:  # Sicherung von vor der Loeschung eingespielt
        conn.execute(text("SELECT set_config('app.rls_bypass', 'on', true)"))
        conn.execute(text("UPDATE clients SET erased_at = NULL, deleted_at = NULL, first_name = 'Anna' "
                          "WHERE id = 'k-1'"))
    report = _probe(restored)
    assert report["status"] == "refused" and report["checks"]["erasures"]["pending"] == ["k-1"]
    report = _probe(restored, apply_erasures=True)
    assert report["status"] == "ok", json.dumps(report)
    assert report["checks"]["erasures"]["reapplied"] == ["k-1"]
    with restored["owner"].begin() as conn:
        conn.execute(text("SELECT set_config('app.rls_bypass', 'on', true)"))
        assert conn.execute(text("SELECT first_name FROM clients WHERE id = 'k-1'")).scalar() != "Anna"


def test_concurrent_erasures_serialize_on_the_journal(restored):
    """C-H276-02: zwei Sitzungen loeschen gleichzeitig -- der Advisory-Lock
    ordnet die Fortschreibungen; das signierte Journal bleibt lueckenlos."""
    import threading

    from services.client_erasure import _ledger_path, _raw_entries, erase_client_personal_data
    from services.tenant_context import set_operator_bypass

    barrier, errors = threading.Barrier(2), []

    def _erase(cid):
        try:
            with Session(bind=restored["owner"]) as db:
                set_operator_bypass(db, True)
                barrier.wait(10)
                erase_client_personal_data(db, cid, reason="DSG Art. 32 Begehren der betroffenen Person")
                db.commit()
        except Exception as exc:  # noqa: BLE001
            errors.append(repr(exc))

    threads = [threading.Thread(target=_erase, args=(cid,)) for cid in ("k-1", "k-2")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert errors == []
    with Session(bind=restored["owner"]) as db:
        entries = _raw_entries(_ledger_path(db))  # prueft Folge, Verkettung, Signaturen, Kopf
    pending = {e["op_id"]: e["client_id"] for e in entries if e["phase"] == "pending"}
    assert sorted(pending.values()) == ["k-1", "k-2"]
    # Jeder Vorgang ist festgeschrieben; hat der zweite Autor den ersten unter der
    # Sperre bereits abgeglichen, steht dessen Abschluss doppelt (idempotent).
    markers = [(e["op_id"], e["phase"]) for e in entries if e["phase"] != "pending"]
    assert {op for op, _ in markers} == set(pending) and {phase for _, phase in markers} == {"committed"}
    assert _probe(restored)["status"] == "ok"


def test_unresolved_erasure_blocks_the_probe_until_reconciled(restored, monkeypatch):
    """C-H276-03: Absturz nach dem Commit ohne Abschlussmarker -> die Probe
    sperrt mit ERASURE_RECONCILIATION_REQUIRED; der Abgleich gegen die
    lebende Datenbank traegt ``committed`` nach, danach besteht sie."""
    import services.client_erasure as ce
    from services.tenant_context import set_operator_bypass

    monkeypatch.setattr(ce, "_write_marker", lambda *a: None)
    with Session(bind=restored["owner"]) as db:
        set_operator_bypass(db, True)
        ce.erase_client_personal_data(db, "k-1", reason="DSG Art. 32 Begehren der betroffenen Person")
        db.commit()
    report = _probe(restored)
    assert report["checks"]["erasures"] == {"ok": False, "reason_code": "ERASURE_RECONCILIATION_REQUIRED"}
    with Session(bind=restored["owner"]) as db:
        result = ce.reconcile_erasure_journal(db)
        db.commit()
    assert len(result["committed"]) == 1 and result["aborted"] == []
    assert _probe(restored)["status"] == "ok"


@pytest.mark.parametrize("damage", ["delete_journal", "truncate_journal", "delete_head"])
def test_missing_or_damaged_journal_blocks_the_restore(restored, tmp_path, damage):
    """C-H272-02: ein fehlendes oder gekuerztes Journal bzw. ein fehlender Kopf
    ist nie "keine Loeschung" -- die Probe sperrt typisiert, auch mit
    --apply-erasures, und die geloeschte Person kommt nicht zurueck."""
    from services.client_erasure import erase_client_personal_data
    from services.tenant_context import set_operator_bypass

    with Session(bind=restored["owner"]) as db:
        set_operator_bypass(db, True)
        erase_client_personal_data(db, "k-1", reason="DSG Art. 32 Begehren der betroffenen Person")
        db.commit()
    journal = tmp_path / "journal" / "erasure_ledger.jsonl"
    if damage == "delete_journal":
        journal.unlink()
    elif damage == "truncate_journal":
        journal.write_text("", encoding="utf-8")
    else:
        (tmp_path / "kopf" / "erasure_journal_head.json").unlink()
    for apply in (False, True):
        report = _probe(restored, apply_erasures=apply)
        assert report["status"] == "refused", json.dumps(report)
        assert report["checks"]["erasures"]["ok"] is False
        assert report["checks"]["erasures"]["reason_code"].startswith("ERASURE_JOURNAL_")


def test_second_worker_takes_over_only_after_expiry_and_fences_the_first(restored, monkeypatch):
    from services import server_profile as sp

    engine = restored["owner"]
    now = int(time.time())
    assert sp.acquire_worker_fence(engine, "A", 30, now=now - 60) == 1  # inzwischen abgelaufen
    assert sp.acquire_worker_fence(engine, "B", 600, now=now) == 2
    with pytest.raises(sp.ServerProfileError):
        sp.acquire_worker_fence(engine, "C", 600, now=now + 1)
    monkeypatch.setattr(database, "SessionLocal", lambda: Session(bind=engine))
    database.set_worker_fence(1, "A")
    try:
        with pytest.raises(database.FencingLost):
            with database.system_session() as db:
                db.execute(text("SELECT 1"))
                db.commit()
    finally:
        database.set_worker_fence(None, None)
