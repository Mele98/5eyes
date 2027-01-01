"""pk69h (A1182e P2-1) gegen ECHTES PostgreSQL: eindeutiger Kettenkopf
(Revision e7c4a9b2d6f1, legt auch die Spalte aus #1197/633a0c90 an).

Geprueft:

* Upgrade traegt ``chain_slot`` nur fuer eindeutige Plaetze nach; ein
  Altbestand mit zwei Koepfen bleibt ohne Platz (kein stiller Gewinner, die
  Migration bricht daran nicht ab);
* ``signature_client_document_sha256`` = ``checksum_sha256`` nur fuer vom Kunden
  unterschriebene Dokumente;
* Teilindex ``ux_contract_documents_chain_slot``: ein zweiter Kopf auf demselben
  Platz wird abgelehnt (SQLSTATE 23505, Indexname); geloeschte Zeilen liegen
  ausserhalb;
* echtes Rennen: zwei Verbindungen, die zweite wartet auf die offene
  Transaktion der ersten und scheitert nach deren Commit am Index;
* Downgrade entfernt Index und Spalten, erneutes Upgrade ist gruen (idempotent).

Fremdschluessel werden fuer die Probezeilen per ``session_replication_role =
replica`` ausgesetzt; Unique-Indizes gelten davon unberuehrt. Eigenes Schema je
Test. Ohne ``POSTGRES_TEST_DATABASE_URL`` uebersprungen (CI-Job ``postgres-rls``).
"""
from __future__ import annotations

import os
import sys
import threading
import uuid
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config as AlembicConfig
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError

POSTGRES_URL = os.getenv("POSTGRES_TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not POSTGRES_URL,
    reason="POSTGRES_TEST_DATABASE_URL nicht gesetzt; ohne echtes Postgres nicht pruefbar",
)

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

REVISION = "e7c4a9b2d6f1"
PREVIOUS = "d3b9f6a1c8e7"
TABLE = "contract_documents"
INDEX = "ux_contract_documents_chain_slot"
NOW = "2027-01-02T10:00:00.000Z"


def _qi(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


@pytest.fixture()
def pg_schema():
    pytest.importorskip("psycopg")
    assert POSTGRES_URL is not None
    schema = f"pk69h_{uuid.uuid4().hex[:12]}"
    admin = create_engine(POSTGRES_URL, future=True)
    with admin.begin() as conn:
        conn.execute(text(f"CREATE SCHEMA {_qi(schema)}"))
    sep = "&" if "?" in POSTGRES_URL else "?"
    scoped_url = f"{POSTGRES_URL}{sep}options=-csearch_path%3D{schema}"
    cfg = AlembicConfig(str(BACKEND_ROOT / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", scoped_url.replace("%", "%%"))
    cfg.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    engine = create_engine(scoped_url, future=True)
    try:
        yield cfg, engine, schema
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f"DROP SCHEMA {_qi(schema)} CASCADE"))
        admin.dispose()


def _doc(conn, doc_id, *, doc_type="Beratungsvertrag", supersedes=None, slot=None, pdf=True,
         client_signed=False, deleted=None, with_new_columns=True):
    cols = ("id, tenant_id, mandate_id, document_type, title, status, version, supersedes_id, pdf_base64,"
            " checksum_sha256, signed_by_advisor, signed_by_client, signature_client_signed_at, signed_at,"
            " deleted_at, created_by, created_at, updated_at")
    vals = (":id, 'main', 'm-1', :t, 'Dok', :st, 1, :sup, :pdf, :ck, :sc, :sc, :sat, :sat, :del, 'u-1', :now, :now")
    params = {"id": doc_id, "t": doc_type, "st": "Unterzeichnet" if client_signed else "Archiviert",
              "sup": supersedes, "pdf": "JVBERi0=" if pdf else None, "ck": f"ck-{doc_id}" if pdf else None,
              "sc": 1 if client_signed else 0, "sat": NOW if client_signed else None, "del": deleted, "now": NOW}
    if with_new_columns:
        cols += ", chain_slot"
        vals += ", :slot"
        params["slot"] = slot
    conn.execute(text("SET LOCAL session_replication_role = replica"))
    conn.execute(text(f"INSERT INTO {TABLE} ({cols}) VALUES ({vals})"), params)


def _columns(engine, schema):
    with engine.connect() as conn:
        return {r[0] for r in conn.execute(text(
            "SELECT column_name FROM information_schema.columns WHERE table_schema = :s AND table_name = :t"),
            {"s": schema, "t": TABLE})}


def _index_def(engine, schema):
    with engine.connect() as conn:
        return conn.execute(text("SELECT indexdef FROM pg_indexes WHERE schemaname = :s AND indexname = :i"),
                            {"s": schema, "i": INDEX}).scalar()


def test_upgrade_backfills_unique_slots_and_signed_bytes_only(pg_schema):
    cfg, engine, schema = pg_schema
    command.upgrade(cfg, PREVIOUS)
    assert "chain_slot" not in _columns(engine, schema)
    with engine.begin() as conn:
        _doc(conn, "v1", client_signed=True, with_new_columns=False)
        _doc(conn, "v2", supersedes="v1", with_new_columns=False)
        _doc(conn, "twin-a", doc_type="Protokoll", with_new_columns=False)  # Altbestand: zwei Koepfe
        _doc(conn, "twin-b", doc_type="Protokoll", with_new_columns=False)
        _doc(conn, "form", pdf=False, with_new_columns=False)  # Formular: kein Kettenglied
    # Die Testzeilen tragen Platzhalter-Fremdschluessel (m-1/u-1); die Nachtraege
    # (UPDATE) pruefen sie auf PG erneut. Darum laeuft dieser Schritt wie die
    # Inserts mit session_replication_role=replica -- die Migration selbst bleibt
    # unveraendert.
    replica = AlembicConfig(str(BACKEND_ROOT / "alembic.ini"))
    url = cfg.get_main_option("sqlalchemy.url").replace(
        "options=-csearch_path", "options=-csession_replication_role%3Dreplica%20-csearch_path")
    assert "session_replication_role" in url
    replica.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    replica.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    command.upgrade(replica, REVISION)
    with engine.connect() as conn:
        rows = dict(conn.execute(text(f"SELECT id, chain_slot FROM {TABLE}")).all())
        sha = dict(conn.execute(text(f"SELECT id, signature_client_document_sha256 FROM {TABLE}")).all())
    assert rows == {"v1": "root", "v2": "v1", "twin-a": None, "twin-b": None, "form": None}
    assert sha == {"v1": "ck-v1", "v2": None, "twin-a": None, "twin-b": None, "form": None}
    definition = _index_def(engine, schema)
    assert "UNIQUE" in definition and "(mandate_id, document_type, chain_slot)" in definition
    assert "chain_slot IS NOT NULL" in definition and "deleted_at IS NULL" in definition


def test_index_rejects_a_second_head_and_ignores_deleted_rows(pg_schema):
    cfg, engine, schema = pg_schema
    command.upgrade(cfg, "head")
    with engine.begin() as conn:
        _doc(conn, "a", slot="root")
        _doc(conn, "gone", slot="root", deleted=NOW)  # geloescht: ausserhalb des Index
    with pytest.raises(IntegrityError) as caught:
        with engine.begin() as conn:
            _doc(conn, "b", slot="root")
    assert caught.value.orig.sqlstate == "23505"
    assert caught.value.orig.diag.constraint_name == INDEX
    with engine.begin() as conn:
        _doc(conn, "other-type", doc_type="Protokoll", slot="root")  # anderer Typ: eigener Platz


def test_real_race_second_connection_fails_after_the_first_commits(pg_schema):
    cfg, engine, schema = pg_schema
    command.upgrade(cfg, "head")
    first = engine.connect()
    tx = first.begin()
    _doc(first, "race-1", slot="root")  # offen, noch nicht committet
    outcome: dict = {}
    started = threading.Event()

    def second():
        try:
            with engine.begin() as conn:
                started.set()
                _doc(conn, "race-2", slot="root")  # wartet auf die Sperre der ersten
            outcome["ok"] = True
        except IntegrityError as exc:
            outcome["error"] = exc

    t = threading.Thread(target=second)
    t.start()
    started.wait(10)
    t.join(1.5)
    assert t.is_alive(), "die zweite Verbindung muss auf die erste warten"
    tx.commit()
    first.close()
    t.join(30)
    assert "ok" not in outcome and outcome["error"].orig.diag.constraint_name == INDEX
    with engine.connect() as conn:
        assert conn.execute(text(f"SELECT id FROM {TABLE}")).scalars().all() == ["race-1"]


def test_downgrade_removes_index_and_columns_and_upgrade_is_idempotent(pg_schema):
    cfg, engine, schema = pg_schema
    command.upgrade(cfg, REVISION)
    command.downgrade(cfg, PREVIOUS)
    cols = _columns(engine, schema)
    assert "chain_slot" not in cols and "signature_client_document_sha256" not in cols
    assert _index_def(engine, schema) is None
    with engine.begin() as conn:  # Spalten schon vorhanden (z. B. von Hand): Upgrade bleibt gruen
        conn.execute(text(f"ALTER TABLE {TABLE} ADD COLUMN chain_slot VARCHAR"))
    command.upgrade(cfg, "head")
    assert {"chain_slot", "signature_client_document_sha256"} <= _columns(engine, schema)
    assert _index_def(engine, schema) is not None
