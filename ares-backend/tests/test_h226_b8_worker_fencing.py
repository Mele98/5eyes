"""H-226 B8: Worker-Fencing (AC-30) und DSG-Loeschjournal im Serverbetrieb (AC-68).

* Lease-Richtlinie Pflicht (Heartbeat <= Lease/2);
* Lease mit Ablauf und monotonem Fencing-Token: ein anderer Halter wird
  gesperrt, nach Ablauf uebernimmt er mit hoeherem Token; der alte Halter kann
  weder verlaengern noch etwas festschreiben (Systemsitzung prueft vor dem
  Commit) und sendet keine Webhooks mehr;
* jede Job-Ausfuehrung hat eine eindeutige ID mit Token und Ergebnis;
* Loeschjournal: im festgelegten Verzeichnis; Schreibfehler laesst die
  Loeschung scheitern; Wiederanwendung nach Restore dialektneutral.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

import database
from config import settings
from services import server_profile as sp
from services.postgres_rls import import_tenant_models


@pytest.fixture()
def engine(tmp_path, monkeypatch):
    import_tenant_models()
    eng = create_engine(f"sqlite:///{tmp_path / 'b8.db'}")
    database.Base.metadata.create_all(eng)
    monkeypatch.setattr(database, "SessionLocal", lambda: Session(bind=eng))
    yield eng
    database.set_worker_fence(None, None)
    eng.dispose()


@pytest.mark.parametrize("lease,heartbeat", [(None, 10), (60, None), (60, 31), (60, 0)])
def test_lease_policy_is_required(lease, heartbeat):
    with pytest.raises(sp.ServerProfileError) as exc:
        sp.worker_lease_policy(SimpleNamespace(worker_lease_seconds=lease, worker_heartbeat_seconds=heartbeat))
    assert exc.value.reason_code == "WORKER_LEASE_POLICY_MISSING"
    assert sp.worker_lease_policy(SimpleNamespace(worker_lease_seconds=60, worker_heartbeat_seconds=30)) == (60, 30)


def test_lease_takeover_raises_the_token_and_fences_the_old_holder(engine):
    assert sp.acquire_worker_fence(engine, "A", 60, now=1000) == 1
    with pytest.raises(sp.ServerProfileError) as exc:
        sp.acquire_worker_fence(engine, "B", 60, now=1030)
    assert exc.value.reason_code == "WORKER_LEASE_HELD"
    assert sp.renew_worker_fence(engine, "A", 1, 60, now=1050)  # verlaengert bis 1110
    assert sp.acquire_worker_fence(engine, "B", 60, now=1111) == 2  # nach Ablauf
    assert not sp.renew_worker_fence(engine, "A", 1, 60, now=1112)
    assert sp.renew_worker_fence(engine, "B", 2, 60, now=1112)


def test_old_holder_cannot_commit_through_a_system_session(engine, monkeypatch):
    import time

    now = int(time.time())
    sp.acquire_worker_fence(engine, "A", 60, now=now - 120)  # laengst abgelaufen
    sp.acquire_worker_fence(engine, "B", 600, now=now)
    database.set_worker_fence(1, "A")
    with pytest.raises(database.FencingLost):
        with database.system_session() as db:
            db.execute(text("UPDATE worker_leases SET heartbeat_at = heartbeat_at"))
            db.commit()
    database.set_worker_fence(2, "B")
    with database.system_session() as db:
        db.execute(text("UPDATE worker_leases SET heartbeat_at = heartbeat_at"))
        db.commit()
    database.set_worker_fence(None, None)
    with database.system_session() as db:  # ohne Lease (Web, Desktop): keine Pruefung
        db.commit()


def test_job_executions_record_token_and_outcome(engine):
    import time

    sp.acquire_worker_fence(engine, "A", 600, now=int(time.time()))
    database.set_worker_fence(1, "A")

    def fenced():
        raise database.FencingLost("x")

    assert sp.run_fenced_job(engine, "ok_job", lambda: None) == "ok"
    assert sp.run_fenced_job(engine, "bad_job", lambda: 1 / 0) == "failed"
    assert sp.run_fenced_job(engine, "fenced_job", fenced) == "fenced"
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT job_name, holder, fencing_token, outcome, finished_at IS NOT NULL, id "
                                 "FROM job_executions ORDER BY started_at")).all()
    assert [tuple(r[:5]) for r in rows] == [("ok_job", "A", 1, "ok", True), ("bad_job", "A", 1, "failed", True),
                                            ("fenced_job", "A", 1, "fenced", True)]
    assert len({r[5] for r in rows}) == 3


def test_event_delivery_never_sends_after_losing_the_lease(engine, monkeypatch):
    from services import event_delivery as ev

    monkeypatch.setattr(ev, "check_worker_fence", lambda db: (_ for _ in ()).throw(database.FencingLost("x")))
    sub = SimpleNamespace(status="active", target_url="https://crm.bank.example/x")
    event = SimpleNamespace(id="e1")
    delivery = SimpleNamespace(subscription_id="s", event_id="e1", attempts=0)
    sent = []

    class FakeDb:
        def get(self, model, key):
            return sub if model is ev.EventSubscription else event

    monkeypatch.setattr(ev, "resolve_target", lambda url, resolver: ev.Target("crm.bank.example", "/x", "8.8.8.8"))
    with pytest.raises(database.FencingLost):
        ev.deliver_one(FakeDb(), delivery, now=1, sender=lambda *a: sent.append(a) or 200)
    assert sent == []


# --- Loeschjournal ----------------------------------------------------------------

@pytest.fixture()
def erasure_db(engine):
    from tests.test_tenant_database_boundary import _raw_insert

    with engine.begin() as conn:
        _raw_insert(conn, "tenants", id="t-a", display_name="t-a", slug="t-a")
        _raw_insert(conn, "users", id="adv", username="adv", tenant_id="t-a", role="advisor")
        for cid in ("k-1", "k-2"):
            _raw_insert(conn, "clients", id=cid, client_number=f"N-{cid}", tenant_id="t-a", advisor_id="adv",
                        first_name="Anna")
    return engine


def test_journal_lives_in_the_configured_directory(erasure_db, tmp_path, monkeypatch):
    from services.client_erasure import ERASURE_LEDGER_FILENAME, erase_client_personal_data

    journal = tmp_path / "journal"
    monkeypatch.setattr(settings, "erasure_journal_dir", str(journal), raising=False)
    with Session(bind=erasure_db) as db:
        erase_client_personal_data(db, "k-1", reason="DSG Art. 32 Begehren der betroffenen Person")
        db.commit()
    entries = [json.loads(line) for line in (journal / ERASURE_LEDGER_FILENAME).read_text().splitlines()]
    assert [e["client_id"] for e in entries] == ["k-1"]


def test_unwritable_journal_makes_the_erasure_fail(erasure_db, tmp_path, monkeypatch):
    from services.client_erasure import erase_client_personal_data

    blocker = tmp_path / "datei"
    blocker.write_text("kein Verzeichnis")
    monkeypatch.setattr(settings, "erasure_journal_dir", str(blocker / "unter"), raising=False)
    with Session(bind=erasure_db) as db:
        with pytest.raises(OSError):
            erase_client_personal_data(db, "k-1", reason="DSG Art. 32 Begehren der betroffenen Person")
        db.rollback()
        assert db.execute(text("SELECT erased_at FROM clients WHERE id = 'k-1'")).scalar() is None


def test_restore_reapplies_journal_erasures_dialect_neutrally(erasure_db, tmp_path, monkeypatch):
    from services.client_erasure import _read_ledger_entries, erase_client_personal_data
    from services.erasure_restore import pending_journal_erasures, reapply_journal_entries

    monkeypatch.setattr(settings, "erasure_journal_dir", str(tmp_path / "j"), raising=False)
    with Session(bind=erasure_db) as db:
        erase_client_personal_data(db, "k-1", reason="DSG Art. 32 Begehren der betroffenen Person")
        db.commit()
        # "Restore": Stand vor der Loeschung (erased_at leer, Name wieder da)
        db.execute(text("UPDATE clients SET erased_at = NULL, first_name = 'Anna' WHERE id = 'k-1'"))
        db.commit()
        entries = _read_ledger_entries(Path(tmp_path / "j" / "erasure_ledger.jsonl"))
        assert pending_journal_erasures(db, entries) == ["k-1"]
        result = reapply_journal_entries(db, entries)
        assert result["reapplied"] == ["k-1"]
        assert pending_journal_erasures(db, entries) == []
        assert db.execute(text("SELECT first_name FROM clients WHERE id = 'k-1'")).scalar() != "Anna"
        assert db.execute(text("SELECT first_name FROM clients WHERE id = 'k-2'")).scalar() == "Anna"
    lines = (tmp_path / "j" / "erasure_ledger.jsonl").read_text().splitlines()
    assert len(lines) == 2  # wie PRIV-005: die Wiederanwendung steht ebenfalls im Journal


def test_renewal_needs_the_own_token_and_an_unexpired_lease(engine):
    assert sp.acquire_worker_fence(engine, "A", 60, now=1000) == 1
    assert not sp.renew_worker_fence(engine, "A", 99, 60, now=1010)  # falsches Token
    assert not sp.renew_worker_fence(engine, "A", 1, 60, now=1061)  # bereits abgelaufen
    assert sp.acquire_worker_fence(engine, "A", 60, now=1062) == 2  # Neuerwerb erhoeht das Token


def test_an_expired_lease_fences_even_its_own_holder(engine):
    import time

    sp.acquire_worker_fence(engine, "A", 60, now=int(time.time()) - 120)
    database.set_worker_fence(1, "A")
    with pytest.raises(database.FencingLost):
        with database.system_session() as db:
            db.execute(text("UPDATE worker_leases SET heartbeat_at = heartbeat_at"))
            db.commit()
