"""Codex H-287 (B6) gegen ECHTES PostgreSQL: Waehrungssperre der Wechselkurse.

Zwei Verbindungen, echtes Warten:

* Ersteintrag: es gibt keine Zeile fuer ``FOR UPDATE``. Solange A die
  Waehrungssperre haelt, wartet B; nach A's Commit liest B den neuen Kurs
  (kein zweiter "Ersteintrag" ohne Massstab).
* Andere Waehrungen blockieren einander nicht.
* Freigabe eines Vier-Augen-Antrags waehrend einer laufenden Kursaenderung:
  die Ausfuehrung wartet auf die Sperre, vergleicht danach den gesperrten
  Vorgaenger mit dem Kurs zum Antragszeitpunkt und schreibt nichts
  (``DUAL_CONTROL_STATE_CHANGED``).

Eigenes Schema je Test. Ohne ``POSTGRES_TEST_DATABASE_URL`` uebersprungen
(CI-Job ``postgres-rls``). Kurse sind synthetische Testvektoren.
"""
from __future__ import annotations

import os
import sys
import threading
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

POSTGRES_URL = os.getenv("POSTGRES_TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not POSTGRES_URL,
    reason="POSTGRES_TEST_DATABASE_URL nicht gesetzt; ohne echtes Postgres nicht pruefbar",
)

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from core.reason_codes import DomainError  # noqa: E402
from models.fx_rate import FXRate  # noqa: E402
from models.tenant import Tenant  # noqa: E402
from models.users import User  # noqa: E402
from services.currency import fx_rate_change  # noqa: E402

NOW = "2026-12-17T08:00:00.000Z"
WAIT = 1.0  # Sekunden, in denen der Wartende nachweislich noch wartet


@pytest.fixture()
def factory():
    pytest.importorskip("psycopg")
    assert POSTGRES_URL is not None
    schema = f"h287b6_{uuid.uuid4().hex[:10]}"
    admin = create_engine(POSTGRES_URL, future=True)
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(POSTGRES_URL, future=True, connect_args={"options": f"-csearch_path={schema}"})
    try:
        FXRate.metadata.create_all(bind=engine, tables=[Tenant.__table__, User.__table__, FXRate.__table__])
        yield sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        admin.dispose()


def _rate(scaled: int, row_id: str = "r1") -> FXRate:
    return FXRate(id=row_id, currency="USD", rate_x10000=scaled, valid_from=NOW, is_current=1, source="Manual",
                  created_at=NOW, updated_at=NOW, created_by="adm-a")


def _in_thread(work):
    box: dict = {}

    def run():
        try:
            box["value"] = work()
        except BaseException as exc:  # noqa: BLE001 -- an den Test durchreichen
            box["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, box


def test_first_entry_waits_for_the_currency_lock_and_then_sees_the_new_rate(factory):
    a, b = factory(), factory()
    try:
        fx_rate_change.lock_currency(a, "USD")

        def second_writer():
            rows = fx_rate_change._current_rows(b, "USD", row_lock=True)
            return [int(row.rate_x10000) for row in rows]

        thread, box = _in_thread(second_writer)
        thread.join(WAIT)
        assert thread.is_alive(), "B hat die Waehrungssperre trotz A erhalten"
        a.add(_rate(8800))
        a.commit()
        thread.join(20)
        assert not thread.is_alive() and "error" not in box, box
        assert box["value"] == [8800]
    finally:
        a.rollback()
        b.rollback()
        a.close()
        b.close()


def test_other_currencies_do_not_block_each_other(factory):
    a, b = factory(), factory()
    try:
        fx_rate_change.lock_currency(a, "USD")
        thread, box = _in_thread(lambda: fx_rate_change.lock_currency(b, "EUR"))
        thread.join(20)
        assert not thread.is_alive() and "error" not in box, box
    finally:
        a.rollback()
        b.rollback()
        a.close()
        b.close()


def test_approval_during_a_running_change_compares_the_locked_predecessor(factory, monkeypatch):
    written: list = []
    monkeypatch.setattr(fx_rate_change, "grant_global_reference_write", lambda db: None)
    monkeypatch.setattr(fx_rate_change, "apply_fx_rate_plan", lambda db, plan, **kw: written.append(plan))
    with factory() as seed:
        seed.add(_rate(8800))
        seed.commit()
    a, b = factory(), factory()
    request = SimpleNamespace(id="req-b6", decided_by_user_id="adm-b", requested_by_user_id="adm-a",
                              decided_at=NOW)
    payload = {"currency": "USD", "rate_x10000": 4400, "source": "Manual", "notes": None,
               "previous_rate_x10000": 8800}
    try:
        # A: laufende direkte Aenderung 0.88 -> 0.90 unter der Waehrungssperre.
        fx_rate_change.lock_currency(a, "USD")
        old = a.query(FXRate).filter(FXRate.currency == "USD", FXRate.is_current == 1).with_for_update().one()
        old.is_current, old.valid_until = 0, NOW
        a.flush()
        a.add(_rate(9000, "r2"))
        a.flush()
        thread, box = _in_thread(lambda: fx_rate_change._execute_fx_rate_change(b, request, payload))
        thread.join(WAIT)
        assert thread.is_alive(), "die Freigabe hat nicht auf die Waehrungssperre gewartet"
        a.commit()
        thread.join(20)
        assert not thread.is_alive()
        assert isinstance(box.get("error"), DomainError), box
        assert str(box["error"].reason_code) == "DUAL_CONTROL_STATE_CHANGED"
        assert written == []
    finally:
        a.rollback()
        b.rollback()
        a.close()
        b.close()
    with factory() as check:
        current = check.query(FXRate).filter(FXRate.currency == "USD", FXRate.is_current == 1).all()
        assert [int(row.rate_x10000) for row in current] == [9000]
