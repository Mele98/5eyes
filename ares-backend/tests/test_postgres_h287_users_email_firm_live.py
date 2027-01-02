"""Codex H-287 («K-users-E-Mail», PR #1024) gegen ECHTES PostgreSQL.

Alembic ``a24e1f7c5b90``: E-Mail-Adresse von Benutzerkonten je Firma
eindeutig. Geprueft werden der Bestandsupgrade (mit und ohne Dubletten,
firmenlose Konten), der Vertrag am Index und zwei wirklich gleichzeitige
Transaktionen. Alle Adressen sind TESTWERTE.

Ohne ``POSTGRES_TEST_DATABASE_URL`` uebersprungen; der CI-Job
``postgres-rls`` setzt sie und fuehrt diese Datei ausdruecklich aus.
"""
from __future__ import annotations

import os
import sys
import threading
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

POSTGRES_URL = os.getenv("POSTGRES_TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not POSTGRES_URL,
    reason="POSTGRES_TEST_DATABASE_URL nicht gesetzt; ohne echtes Postgres nicht pruefbar",
)

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

NOW = "2026-12-18T10:00:00.000Z"
BEFORE = "f4b8d2a6c9e3"
REVISION = "a24e1f7c5b90"
INDEX = "ux_users_email_firm_active"


def _qi(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


@pytest.fixture()
def pg(request):
    """Eigenes Schema, Alembic bis VOR die Revision (Bestand ohne Index)."""
    pytest.importorskip("psycopg")
    from alembic import command
    from alembic.config import Config as AlembicConfig

    assert POSTGRES_URL is not None
    schema = f"h287_{uuid.uuid4().hex[:12]}"
    admin = create_engine(POSTGRES_URL, future=True)
    with admin.begin() as conn:
        conn.execute(text(f"CREATE SCHEMA {_qi(schema)}"))
    sep = "&" if "?" in POSTGRES_URL else "?"
    url = f"{POSTGRES_URL}{sep}options=-csearch_path%3D{schema}"
    cfg = AlembicConfig(str(BACKEND_ROOT / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    cfg.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    engine = create_engine(url, future=True)
    try:
        command.upgrade(cfg, BEFORE)
        # Firmen mit den Spalten DIESER Revision anlegen, nicht ueber das
        # ORM-Modell: das Modell folgt dem Migrationskopf und kennt Spalten,
        # die es bei BEFORE noch nicht gibt (z.B. tenants.vat_liable, K-25c).
        with engine.begin() as conn:
            for tid in ("t-a", "t-b"):
                conn.execute(text(
                    "INSERT INTO tenants (id, display_name, slug, hosting_tier, license_status, "
                    "default_retrocession_reimbursement, discretionary_management_licensed, is_active, "
                    "created_at, updated_at) "
                    "VALUES (:i, :i, :s, 'tier1', 'trial', 0, 1, 1, :n, :n)"),
                    {"i": tid, "s": f"{tid}-{schema}", "n": NOW})
        yield {"engine": engine, "cfg": cfg, "schema": schema, "upgrade": lambda: command.upgrade(cfg, REVISION),
               "downgrade": lambda: command.downgrade(cfg, BEFORE)}
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f"DROP SCHEMA IF EXISTS {_qi(schema)} CASCADE"))
        admin.dispose()


def _insert(conn, schema, uid, email, tenant, *, deleted=None):
    conn.execute(text(
        "INSERT INTO users (id, username, password_hash, full_name, email, tenant_id, role, is_active, "
        "totp_enabled, must_change_password, created_at, updated_at, deleted_at) "
        "VALUES (:i, :u, 'x', 'Fixture', :e, :t, 'advisor', 1, 0, 0, :n, :n, :d)"),
        {"i": uid, "u": f"{uid}-{schema}", "e": email, "t": tenant, "n": NOW, "d": deleted})


def _has_index(pg) -> bool:
    with pg["engine"].connect() as conn:
        return conn.execute(text(
            "SELECT count(*) FROM pg_indexes WHERE schemaname = :s AND indexname = :i"),
            {"s": pg["schema"], "i": INDEX}).scalar() == 1


def test_upgrade_of_existing_accounts_keeps_data_and_enforces_the_contract(pg):
    engine, schema = pg["engine"], pg["schema"]
    with engine.begin() as conn:
        # Bestand, der unter dem neuen Vertrag zulaessig ist
        _insert(conn, schema, "a1", "probe@example.invalid", "t-a")
        _insert(conn, schema, "b1", "PROBE@example.invalid", "t-b")          # andere Firma
        _insert(conn, schema, "a0", "probe@example.invalid", "t-a", deleted=NOW)  # geloescht
        _insert(conn, schema, "n1", "probe@example.invalid", None)           # ohne Firma: eigene Gruppe
        _insert(conn, schema, "a2", None, "t-a")
        _insert(conn, schema, "a3", None, "t-a")
    assert not _has_index(pg)
    pg["upgrade"]()
    assert _has_index(pg)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM users")).scalar() == 6
    from core.db_integrity import is_user_email_unique_violation

    for uid, email, tenant in (("a4", "Probe@Example.Invalid", "t-a"), ("a5", "  probe@example.invalid ", "t-a"),
                               ("b2", "probe@example.invalid", "t-b"), ("n2", "PROBE@example.invalid", None)):
        with pytest.raises(Exception) as caught:
            with engine.begin() as conn:
                _insert(conn, schema, uid, email, tenant)
        assert is_user_email_unique_violation(caught.value), caught.value
    with engine.begin() as conn:
        conn.execute(text("UPDATE users SET deleted_at = :n WHERE id = 'a1'"), {"n": NOW})
        _insert(conn, schema, "a6", "probe@example.invalid", "t-a")  # Adresse wieder frei
    pg["downgrade"]()
    assert not _has_index(pg)


@pytest.mark.parametrize("tenant", ["t-a", None])
def test_upgrade_with_duplicates_stops_and_merges_nothing(pg, tenant):
    """Dubletten in einer Firma bzw. unter firmenlosen Konten: typisierter
    Abbruch mit Konto-IDs, kein Index, kein Datensatz veraendert."""
    engine, schema = pg["engine"], pg["schema"]
    from core.db_integrity import UserEmailConflictError

    with engine.begin() as conn:
        _insert(conn, schema, "d1", "doppelt@example.invalid", tenant)
        _insert(conn, schema, "d2", " Doppelt@example.invalid", tenant)
        _insert(conn, schema, "ok", "einzeln@example.invalid", "t-b")
    with pytest.raises(UserEmailConflictError) as caught:
        pg["upgrade"]()
    message = str(caught.value)
    assert "USER_EMAIL_FIRM_DUPLICATES" in message and "d1" in message and "d2" in message
    assert "doppelt@example.invalid" not in message.lower()
    assert ("(ohne Firma)" in message) is (tenant is None)
    assert not _has_index(pg)
    with engine.connect() as conn:
        rows = conn.execute(text(
            "SELECT id, email, tenant_id, deleted_at FROM users WHERE id IN ('d1','d2') ORDER BY id")).all()
        assert [tuple(r) for r in rows] == [("d1", "doppelt@example.invalid", tenant, None),
                                            ("d2", " Doppelt@example.invalid", tenant, None)]
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == BEFORE
    # Eine Person entscheidet; danach laeuft dieselbe Migration durch.
    with engine.begin() as conn:
        conn.execute(text("UPDATE users SET email = 'andere@example.invalid' WHERE id = 'd2'"))
    pg["upgrade"]()
    assert _has_index(pg)


def test_two_concurrent_inserts_are_deterministic(pg):
    """Zwei Transaktionen legen dieselbe Adresse in derselben Firma an: genau
    eine gewinnt, die andere erhaelt die Index-Verletzung (kein Doppel)."""
    engine, schema = pg["engine"], pg["schema"]
    pg["upgrade"]()
    from core.db_integrity import is_user_email_unique_violation

    first_inserted, results = threading.Event(), {}

    def second():
        first_inserted.wait(timeout=30)
        try:
            with engine.begin() as conn:
                _insert(conn, schema, "r2", "RENNEN@example.invalid", "t-a")
            results["second"] = "ok"
        except Exception as exc:  # noqa: BLE001 - die Verletzung ist der Befund
            results["second"] = exc

    worker = threading.Thread(target=second)
    with engine.begin() as conn:
        _insert(conn, schema, "r1", "rennen@example.invalid", "t-a")
        worker.start()
        first_inserted.set()
        worker.join(timeout=2)  # die zweite wartet auf das Commit der ersten
        assert worker.is_alive(), "zweite Transaktion haette am Index warten muessen"
    worker.join(timeout=30)
    assert not worker.is_alive()
    assert is_user_email_unique_violation(results["second"]), results["second"]
    with engine.connect() as conn:
        assert conn.execute(text(
            "SELECT count(*) FROM users WHERE lower(trim(email)) = 'rennen@example.invalid'")).scalar() == 1
