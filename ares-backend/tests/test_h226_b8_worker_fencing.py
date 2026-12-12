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
    database._reset_worker_fence_for_tests()
    yield eng
    database._reset_worker_fence_for_tests()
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


def test_lease_loss_does_not_disarm_running_system_sessions(engine):
    """C-H272-01: der Heartbeat erkennt den Verlust; eine bereits offene
    Systemsitzung bleibt an ihre Lease gebunden und committet nicht -- auch
    wenn die Lease in der Datenbank (noch) gueltig aussieht."""
    import time

    sp.acquire_worker_fence(engine, "A", 600, now=int(time.time()))
    database.set_worker_fence(1, "A")
    with database.system_session() as db:
        db.execute(text("UPDATE worker_leases SET heartbeat_at = heartbeat_at"))
        database.mark_worker_fence_lost()
        assert database.current_worker_fence() == (1, "A")  # Referenz bleibt
        with pytest.raises(database.FencingLost):
            db.commit()
    with pytest.raises(database.FencingLost):  # auch neue Sitzungen dieses Prozesses
        with database.system_session() as db:
            db.commit()


def test_session_keeps_the_lease_it_was_opened_with(engine):
    """Eine Sitzung prueft die Lease ihres Oeffnens, nicht eine spaeter
    gesetzte: wechselt der Prozess-Zustand, bleibt die Bindung."""
    import time

    now = int(time.time())
    sp.acquire_worker_fence(engine, "A", 60, now=now - 120)
    sp.acquire_worker_fence(engine, "B", 600, now=now)
    database.set_worker_fence(1, "A")
    with database.system_session() as db:
        database.set_worker_fence(2, "B")  # spaeter, z. B. nach Neustart des Heartbeats
        with pytest.raises(database.FencingLost):
            db.commit()


def test_revoked_lease_never_commits_again_in_this_process(engine):
    """C-H276-01: Ein Reset des Prozess-Fence (geordneter Stopp) oder eine
    spaetere neue Lease macht eine verlorene/geschlossene Lease nicht wieder
    gueltig -- die gebundene Sitzung bleibt WORKER_FENCED, obwohl die Lease in
    der Datenbank formal noch gilt."""
    import time

    sp.acquire_worker_fence(engine, "A", 600, now=int(time.time()))
    for revoke in (database.mark_worker_fence_lost, database.close_worker_fence):
        database._reset_worker_fence_for_tests()
        database.set_worker_fence(1, "A")
        with database.system_session() as db:
            db.execute(text("UPDATE worker_leases SET heartbeat_at = heartbeat_at"))
            revoke()
            database.set_worker_fence(None, None)  # globale Aufraeumlogik
            with pytest.raises(database.FencingLost):
                db.commit()
            database.set_worker_fence(1, "A")  # dieselbe Lease erneut gesetzt: bleibt gesperrt
            with pytest.raises(database.FencingLost):
                db.commit()
        assert sp.run_fenced_job(engine, "after_revoke", lambda: None) == "fenced"


def _fake_worker(monkeypatch, job):
    """run() mit ersetzten Startpruefungen; ``job`` laeuft als Worker-Job."""
    import scripts.server_worker as worker

    events: list[str] = []
    for name in ("require_process_role", "refuse_owner_db_settings", "ensure_tenant_master_kek",
                 "require_tenant_master_kek", "verify_server_schema", "install_egress_guard",
                 "uninstall_egress_guard", "start_price_scheduler"):
        monkeypatch.setattr(worker, name, lambda *a, **k: None)
    monkeypatch.setattr(worker, "stop_price_scheduler", lambda *a: events.append("scheduler-stopped"))
    monkeypatch.setattr(worker, "worker_lease_policy", lambda _s: (600, 300))
    monkeypatch.setattr(worker, "acquire_worker_lease", lambda _e: "lease")
    monkeypatch.setattr(worker, "acquire_worker_fence", lambda _e, holder, _l: (events.append(holder), 1)[1])
    monkeypatch.setattr(worker, "release_worker_lease", lambda _l: events.append("released"))
    monkeypatch.setattr(worker, "_lease_heartbeat", lambda stop, *a: stop.wait())
    monkeypatch.setattr(worker, "_import_staging_purge", job)
    monkeypatch.setattr(settings, "events_enabled", False, raising=False)
    return worker, events


def test_orderly_stop_fences_a_running_job_and_releases_only_after_it_ended(engine, monkeypatch):
    """C-H276-01: Stopp waehrend ein Job eine Systemsitzung offen haelt -> der
    spaetere Commit des Jobs liefert WORKER_FENCED; die Lease wird erst nach
    dem Ende des Jobs freigegeben."""
    import threading
    import time

    started, outcome = threading.Event(), []

    def job(stop):
        with database.system_session() as db:
            started.set()
            stop.wait()
            time.sleep(0.2)  # Aufraeumen laeuft bereits
            try:
                db.commit()
                outcome.append("committed")
            except database.FencingLost:
                outcome.append("fenced")
        outcome.append("job-ended")

    worker, events = _fake_worker(monkeypatch, job)
    stop = threading.Event()
    threading.Thread(target=lambda: (started.wait(5), stop.set()), daemon=True).start()
    holder_box = []
    monkeypatch.setattr(worker, "acquire_worker_fence",
                        lambda _e, holder, _l: (holder_box.append(holder),
                                                sp.acquire_worker_fence(engine, holder, 600))[1])
    assert worker.run(stop) == 0
    assert outcome == ["fenced", "job-ended"]
    assert events[-1] == "released" and "scheduler-stopped" in events
    assert database.current_worker_fence() == (None, None)


def test_stop_with_a_hanging_job_is_a_hard_failure_and_keeps_the_lease(engine, monkeypatch):
    """C-H276-01: Ein Job, der nicht endet, macht den Stopp zum harten Fehler
    (Exit 3); die Lease wird nicht freigegeben und bleibt im Prozess gesperrt."""
    import threading

    release = threading.Event()
    worker, events = _fake_worker(monkeypatch, lambda stop: release.wait(10))
    monkeypatch.setattr(worker, "SHUTDOWN_JOIN_SECONDS", 0.3)
    stop = threading.Event()
    stop.set()
    try:
        assert worker.run(stop) == 3
        assert "released" not in events
        token, holder = database.current_worker_fence()
        assert token == 1 and database.worker_fence_revoked(token, holder)
    finally:
        release.set()


def test_heartbeat_marks_the_loss_and_stops(monkeypatch):
    import threading

    import scripts.server_worker as worker

    stop, marked = threading.Event(), []
    monkeypatch.setattr(worker, "renew_worker_fence", lambda *a: False)
    monkeypatch.setattr(worker, "mark_worker_fence_lost", lambda: marked.append(True))
    monkeypatch.setattr(worker, "set_worker_fence", lambda *a: marked.append(("cleared", a)))
    worker._lease_heartbeat(stop, "A", 1, 60, 0.01)
    assert stop.is_set() and marked == [True]


def test_webhook_result_is_not_recorded_after_losing_the_lease_during_send(engine, monkeypatch):
    """C-H272-01: Lease geht waehrend des Netzaufrufs verloren -> Pruefung nach
    dem Senden schlaegt an, nichts wird als zugestellt festgeschrieben."""
    from services import event_delivery as ev

    checks = []

    def _fence(db):
        checks.append(len(sent))
        if sent:
            raise database.FencingLost("x")

    monkeypatch.setattr(ev, "check_worker_fence", _fence)
    sub = SimpleNamespace(status="active", target_url="https://crm.bank.example/x", consecutive_failures=0)
    event = SimpleNamespace(id="e1", tenant_id="t", event_type="client.updated", payload="{}", created_at="x")
    delivery = SimpleNamespace(subscription_id="s", event_id="e1", attempts=0, status="pending")
    sent = []

    class FakeDb:
        def get(self, model, key):
            return sub if model is ev.EventSubscription else event

    monkeypatch.setattr(ev, "resolve_target", lambda url, resolver: ev.Target("crm.bank.example", "/x", "8.8.8.8"))
    monkeypatch.setattr(ev.settings, "events_delivery_timeout_seconds", 5, raising=False)
    monkeypatch.setattr(ev.settings, "events_retry_schedule_seconds", "60", raising=False)
    monkeypatch.setattr(ev, "event_body", lambda e: b"{}")
    monkeypatch.setattr(ev, "sign", lambda *a: "v1a,x")
    monkeypatch.setattr(ev, "_record", lambda *a: (_ for _ in ()).throw(AssertionError("nichts festhalten")))
    with pytest.raises(database.FencingLost):
        ev.deliver_one(FakeDb(), delivery, now=1, sender=lambda *a: sent.append(a) or 200)
    assert len(sent) == 1 and checks == [0, 1] and delivery.status == "pending"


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
    # C-H276-03: Absicht, dann Abschluss mit derselben Operation-ID
    assert [(e.get("client_id"), e["phase"]) for e in entries] == [("k-1", "pending"), (None, "committed")]
    assert entries[0]["op_id"] == entries[1]["op_id"]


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
    assert len(lines) == 4  # wie PRIV-005: die Wiederanwendung steht ebenfalls im Journal (je 2 Zeilen)


JOURNAL_KEY = "a2FuYXJpZW4tam91cm5hbC1zY2hsdWVzc2VsLTAwMDAwMDAx"  # 36 Byte, nur Test


@pytest.fixture()
def signed_journal(erasure_db, tmp_path, monkeypatch):
    """Serverbetrieb: signiertes Journal, Kopf getrennt, vom Migrator angelegt."""
    from services.client_erasure import ERASURE_LEDGER_FILENAME, erase_client_personal_data, initialize_erasure_journal

    monkeypatch.setattr(settings, "erasure_journal_dir", str(tmp_path / "j"), raising=False)
    monkeypatch.setattr(settings, "erasure_journal_head_dir", str(tmp_path / "kopf"), raising=False)
    monkeypatch.setattr(settings, "erasure_journal_key", JOURNAL_KEY, raising=False)
    journal = tmp_path / "j" / ERASURE_LEDGER_FILENAME
    assert initialize_erasure_journal(journal) is True
    assert initialize_erasure_journal(journal) is False  # nie ueberschreiben
    with Session(bind=erasure_db) as db:
        for cid in ("k-1", "k-2"):
            erase_client_personal_data(db, cid, reason="DSG Art. 32 Begehren der betroffenen Person")
            db.commit()
    return journal


def test_signed_journal_is_chained_and_verified(signed_journal):
    from services.client_erasure import _read_ledger_entries

    records = [json.loads(line) for line in signed_journal.read_text().splitlines()]
    assert [r["seq"] for r in records] == [1, 2, 3, 4]
    assert all(records[i]["prev"] == records[i - 1]["mac"] for i in range(1, 4))
    assert [e["client_id"] for e in _read_ledger_entries(signed_journal)] == ["k-1", "k-2"]


@pytest.mark.parametrize("tamper", ["delete", "truncate", "reorder", "edit", "garbage", "head_edit", "head_delete",
                                    "replace_both", "duplicate_last"])
def test_missing_or_tampered_journal_blocks_fail_closed(signed_journal, tmp_path, tamper, monkeypatch):
    """C-H272-02: fehlend, gekuerzt, umsortiert, veraendert, unlesbar, falscher
    oder fehlender Kopf -> typisierter Fehler, nie "keine Loeschung"."""
    from services.client_erasure import ErasureJournalError, _read_ledger_entries, initialize_erasure_journal

    lines = signed_journal.read_text().splitlines()
    head = tmp_path / "kopf" / "erasure_journal_head.json"
    if tamper == "delete":
        signed_journal.unlink()
    elif tamper == "truncate":
        signed_journal.write_text(lines[0] + "\n")
    elif tamper == "reorder":
        signed_journal.write_text(lines[1] + "\n" + lines[0] + "\n")
    elif tamper == "edit":
        signed_journal.write_text(lines[0].replace("k-1", "k-9") + "\n" + lines[1] + "\n")
    elif tamper == "garbage":
        signed_journal.write_text(lines[0] + "\n{kaputt\n" + lines[1] + "\n")
    elif tamper == "duplicate_last":  # echte Zeilen, Kopf passt -- nur die Folge verraet es
        signed_journal.write_text(lines[1] + "\n" + lines[1] + "\n")
    elif tamper == "head_edit":
        data = json.loads(head.read_text())
        data["seq"] = 1
        head.write_text(json.dumps(data))
    elif tamper == "head_delete":
        head.unlink()
    elif tamper == "replace_both":  # Angreifer ersetzt beides ohne Schluessel
        signed_journal.unlink()
        head.unlink()
        monkeypatch.setattr(settings, "erasure_journal_key", "YW5kZXJlci1zY2hsdWVzc2VsLW9obmUtYmVyZWNodGlndW5n",
                            raising=False)
        initialize_erasure_journal(signed_journal)
        monkeypatch.setattr(settings, "erasure_journal_key", JOURNAL_KEY, raising=False)
    with pytest.raises(ErasureJournalError) as exc:
        _read_ledger_entries(signed_journal)
    assert exc.value.reason_code in ("ERASURE_JOURNAL_INVALID", "ERASURE_JOURNAL_MISSING",
                                     "ERASURE_JOURNAL_HEAD_MISSING")


def test_erasure_refuses_to_append_to_a_damaged_journal(signed_journal, erasure_db):
    from services.client_erasure import ErasureJournalError, erase_client_personal_data

    signed_journal.write_text(signed_journal.read_text().splitlines()[0] + "\n")
    with Session(bind=erasure_db) as db:
        db.execute(text("UPDATE clients SET erased_at = NULL WHERE id = 'k-2'"))
        db.commit()
        with pytest.raises(ErasureJournalError):
            erase_client_personal_data(db, "k-2", reason="DSG Art. 32 Begehren der betroffenen Person")
        db.rollback()


def _journal_rows(path):
    from services.client_erasure import _raw_entries

    return [(e.get("client_id"), e["phase"]) for e in _raw_entries(path)]


@pytest.mark.parametrize("crash", ["before_commit", "after_commit"])
def test_crash_without_marker_is_reconciled_deterministically(signed_journal, erasure_db, monkeypatch, crash):
    """C-H276-03: Absturz nach der Absicht -- vor bzw. nach dem DB-Commit, ohne
    Abschlussmarker. Restore/Probe sperren (ERASURE_RECONCILIATION_REQUIRED),
    der Abgleich gegen die lebende DB entscheidet: aborted bzw. committed."""
    import services.client_erasure as ce

    monkeypatch.setattr(ce, "_write_marker", lambda *a: None)  # Prozess stirbt vor dem Marker
    with Session(bind=erasure_db) as db:
        db.execute(text("UPDATE clients SET erased_at = NULL WHERE id = 'k-2'"))
        db.commit()
        ce.erase_client_personal_data(db, "k-2", reason="DSG Art. 32 Begehren der betroffenen Person")
        if crash == "after_commit":
            db.commit()
        else:
            db.rollback()
    with pytest.raises(ce.ErasureJournalError) as exc:
        ce._read_ledger_entries(signed_journal)
    assert exc.value.reason_code == "ERASURE_RECONCILIATION_REQUIRED"
    monkeypatch.undo()
    monkeypatch.setattr(settings, "erasure_journal_dir", str(signed_journal.parent), raising=False)
    monkeypatch.setattr(settings, "erasure_journal_head_dir", str(signed_journal.parent.parent / "kopf"),
                        raising=False)
    monkeypatch.setattr(settings, "erasure_journal_key", JOURNAL_KEY, raising=False)
    with Session(bind=erasure_db) as db:
        result = ce.reconcile_erasure_journal(db)
        db.commit()
    expected = "committed" if crash == "after_commit" else "aborted"
    assert {phase: len(ops) for phase, ops in result.items()} == {
        "committed": int(expected == "committed"), "aborted": int(expected == "aborted")}
    entries = ce._read_ledger_entries(signed_journal)
    assert [e["client_id"] for e in entries] == (["k-1", "k-2", "k-2"] if crash == "after_commit"
                                                 else ["k-1", "k-2"])
    assert _journal_rows(signed_journal)[-1] == (None, expected)


def test_marker_failure_after_commit_reports_reconciliation_and_next_erasure_resolves(signed_journal, erasure_db,
                                                                                      monkeypatch):
    """C-H276-03: Commit gelungen, Abschluss nicht schreibbar -> nie ein stiller
    Erfolg (ERASURE_RECONCILIATION_REQUIRED); die naechste Loeschung gleicht
    die Altlast unter derselben Sperre ab."""
    import services.client_erasure as ce
    from core.reason_codes import DomainError

    real = ce._append_ledger_entry

    def _fail_markers(path, entry, **kw):
        if entry.get("phase") in ("committed", "aborted"):
            raise OSError("Journal voll")
        return real(path, entry, **kw)

    with Session(bind=erasure_db) as db:
        db.execute(text("UPDATE clients SET erased_at = NULL WHERE id IN ('k-1', 'k-2')"))
        db.commit()
        monkeypatch.setattr(ce, "_append_ledger_entry", _fail_markers)
        ce.erase_client_personal_data(db, "k-1", reason="DSG Art. 32 Begehren der betroffenen Person")
        with pytest.raises(DomainError) as exc:
            db.commit()
        assert exc.value.reason_code == "ERASURE_RECONCILIATION_REQUIRED" and exc.value.status_code == 503
    monkeypatch.setattr(ce, "_append_ledger_entry", real)
    with Session(bind=erasure_db) as db:  # neue Anfrage
        assert db.execute(text("SELECT erased_at FROM clients WHERE id = 'k-1'")).scalar() is not None
        ce.erase_client_personal_data(db, "k-2", reason="DSG Art. 32 Begehren der betroffenen Person")
        db.commit()
    rows = _journal_rows(signed_journal)
    assert rows[-4:] == [("k-1", "pending"), (None, "committed"), ("k-2", "pending"), (None, "committed")]
    assert [e["client_id"] for e in ce._read_ledger_entries(signed_journal)][-2:] == ["k-1", "k-2"]


def test_rolled_back_erasure_is_marked_aborted_and_never_restored(signed_journal, erasure_db):
    import services.client_erasure as ce

    with Session(bind=erasure_db) as db:
        db.execute(text("UPDATE clients SET erased_at = NULL WHERE id = 'k-2'"))
        db.commit()
        ce.erase_client_personal_data(db, "k-2", reason="DSG Art. 32 Begehren der betroffenen Person")
        db.rollback()
        db.execute(text("UPDATE clients SET first_name = first_name WHERE id = 'k-1'"))
        db.commit()  # spaeterer Commit derselben Sitzung macht die Absicht nicht gueltig
    assert _journal_rows(signed_journal)[-2:] == [("k-2", "pending"), (None, "aborted")]
    assert [e["client_id"] for e in ce._read_ledger_entries(signed_journal)] == ["k-1", "k-2"]


def test_concurrent_authors_produce_a_gapless_ordered_journal(signed_journal, tmp_path):
    """C-H276-02: zwei Prozesse und zwei Threads schreiben gleichzeitig -- das
    Journal bleibt lueckenlos, eindeutig geordnet und vollstaendig."""
    import subprocess
    import sys
    import threading

    import services.client_erasure as ce

    base = len(ce._raw_entries(signed_journal))
    script = (
        "import sys; sys.path.insert(0, sys.argv[1]);"
        "from config import settings;"
        "settings.erasure_journal_dir, settings.erasure_journal_head_dir, settings.erasure_journal_key = "
        "sys.argv[2], sys.argv[3], sys.argv[4];"
        "from pathlib import Path; import services.client_erasure as ce;"
        "[ce._append_ledger_entry(Path(sys.argv[2]) / 'erasure_ledger.jsonl', {'kind': 'test', 'author': sys.argv[5], "
        "'n': i}) for i in range(12)]"
    )
    args = [str(Path(ce.__file__).resolve().parents[1]), str(signed_journal.parent), settings.erasure_journal_head_dir,
            JOURNAL_KEY]
    procs = [subprocess.Popen([sys.executable, "-c", script, *args, f"p{i}"]) for i in range(2)]
    threads = [threading.Thread(target=lambda a=f"t{i}": [ce._append_ledger_entry(signed_journal,
                                                                               {"kind": "test", "author": a, "n": n})
                                                       for n in range(12)]) for i in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(120)
    assert [proc.wait(180) for proc in procs] == [0, 0]
    entries = ce._raw_entries(signed_journal)  # prueft Folge, Verkettung, Signaturen und Kopf
    authored = [(e["author"], e["n"]) for e in entries[base:]]
    assert len(authored) == 48 and len(set(authored)) == 48
    for author in ("p0", "p1", "t0", "t1"):
        assert [n for a, n in authored if a == author] == list(range(12))


def test_desktop_journal_never_skips_an_unreadable_line(tmp_path):
    from services.client_erasure import ErasureJournalError, _read_ledger_entries

    journal = tmp_path / "erasure_ledger.jsonl"
    journal.write_text('{"client_id": "k-1"}\n{abgeschnitten\n')
    with pytest.raises(ErasureJournalError):
        _read_ledger_entries(journal)
    assert _read_ledger_entries(tmp_path / "fehlt.jsonl") == []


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
