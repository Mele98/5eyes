"""Codex H-287 (Pflichtarbeit «K-users-E-Mail», PR #1024): ein Vertrag fuer
die E-Mail-Adresse von Benutzerkonten in allen Schemaquellen.

Befund am Pruefkopf 3e950250: ``services/auth.py`` prueft die Adresse je
Firma, das Auslieferungsschema ``ares_schema.sql`` trug aber einen GLOBALEN
Index (``ux_users_email_active``) -- dieselbe Adresse in einer zweiten Firma
scheiterte an der Datenbank; ORM und PostgreSQL hatten gar keinen Index (zwei
gleichzeitige Anlagen kamen durch).

Vertrag: aktive, normalisierte Adresse je Firma eindeutig
(``ux_users_email_firm_active``); andere Firma erlaubt; geloeschtes Konto gibt
die Adresse frei; firmenlose Konten sind eine eigene Gruppe und werden nie
automatisch zusammengelegt. Alle Adressen sind TESTWERTE.
"""
from __future__ import annotations

import logging
import sqlite3
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError

TESTS_ROOT = Path(__file__).resolve().parent
BACKEND_ROOT = TESTS_ROOT.parent
for entry in (str(TESTS_ROOT), str(BACKEND_ROOT)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import database as db_module  # noqa: E402
from test_c890_01_compliance_reviewer_role import (  # noqa: E402,F401
    NOW, PW, TENANT, _auth, client, session_factory,
)
from test_k_users_duplicate_identity import (  # noqa: E402
    EMAIL_MESSAGE, _create, _foreign_admin, _invite,
)

from models.users import User  # noqa: E402
from core import db_integrity as uniq  # noqa: E402

LEGACY_GLOBAL_INDEX = (
    "CREATE UNIQUE INDEX ux_users_email_active ON users(email) "
    "WHERE email IS NOT NULL AND deleted_at IS NULL"
)


def _index_names(conn) -> set[str]:
    return {r[0] for r in conn.execute(text(
        "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'users'"))}


def _insert(conn, uid, email, tenant, *, deleted=None):
    conn.execute(text(
        "INSERT INTO users (id, username, password_hash, full_name, email, tenant_id, role, is_active, "
        "created_at, updated_at, deleted_at) VALUES (:i, :u, 'x', 'Fixture', :e, :t, 'advisor', 1, :n, :n, :d)"),
        {"i": uid, "u": f"user-{uid}", "e": email, "t": tenant, "n": NOW, "d": deleted})


# ---------------------------------------------------------------------------
# 1. Auslieferungsschema: Codex' In-Memory-Gegenprobe (h283_r4_contracts.py email)
# ---------------------------------------------------------------------------


def test_delivery_schema_users_ddl_has_no_global_email_index():
    ddl = (BACKEND_ROOT / "ares_schema.sql").read_text(encoding="utf-8")
    scope = ddl[ddl.index("CREATE TABLE IF NOT EXISTS users ("):].split("-- Berater-Registrierung")[0]
    assert "ux_users_email_active" not in "\n".join(
        line for line in scope.splitlines() if not line.lstrip().startswith("--"))
    db = sqlite3.connect(":memory:")
    try:
        db.executescript(scope)
        if "tenant_id" not in {r[1] for r in db.execute("pragma table_info(users)")}:
            db.execute("alter table users add column tenant_id text")
        # gleiche Adresse, andere Schreibweise, andere Firma: am Pruefkopf IntegrityError
        for number, email in enumerate(("probe@example.invalid", "other@example.invalid", "PROBE@example.invalid")):
            db.execute(
                "insert into users(id,username,password_hash,full_name,email,tenant_id) values(?,?,?,?,?,?)",
                (str(number), "u" + str(number), "fixture", "Fixture", email, "t" + str(number)))
        assert db.execute("select count(*) from users").fetchone()[0] == 3
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 2. Echter Setup-Pfad (init_db: Rohschema + Wartung) auf SQLite
# ---------------------------------------------------------------------------


@pytest.fixture()
def real_engine(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'h287_email.db'}", connect_args={"check_same_thread": False})
    db_module.attach_sqlite_pragmas(engine)
    monkeypatch.setattr(db_module, "engine", engine)
    monkeypatch.setattr(db_module.settings, "db_bootstrap_schema_on_startup", True)
    try:
        yield engine
    finally:
        engine.dispose()


def _add_tenants(engine, *ids):
    from sqlalchemy.orm import Session

    from models.tenant import Tenant

    with Session(engine) as db:
        for tid in ids:
            db.add(Tenant(id=tid, display_name=tid, slug=tid, created_at=NOW, updated_at=NOW))
        db.commit()


def test_fresh_setup_carries_the_firm_index_and_not_the_global_one(real_engine):
    db_module.init_db(real_engine)
    with real_engine.connect() as conn:
        names = _index_names(conn)
        ddl = conn.execute(text("SELECT sql FROM sqlite_master WHERE name = :n"), {"n": uniq.INDEX_NAME}).scalar()
    assert uniq.INDEX_NAME in names and uniq.LEGACY_GLOBAL_INDEX_NAME not in names
    assert "coalesce(tenant_id, '')" in ddl and "lower(trim(email))" in ddl and "deleted_at IS NULL" in ddl


def test_real_schema_enforces_the_contract(real_engine):
    db_module.init_db(real_engine)
    _add_tenants(real_engine, "t-a", "t-b")
    with real_engine.begin() as conn:
        _insert(conn, "a1", "probe@example.invalid", "t-a")
        # andere Firma: erlaubt, auch in anderer Schreibweise
        _insert(conn, "b1", "PROBE@example.invalid", "t-b")
        # geloeschtes Konto derselben Firma belegt die Adresse nicht
        _insert(conn, "a0", "probe@example.invalid", "t-a", deleted=NOW)
        # ohne Adresse / leere Adresse: beliebig oft
        _insert(conn, "a2", None, "t-a")
        _insert(conn, "a3", None, "t-a")
    for uid, email in (("a4", "probe@example.invalid"), ("a5", "Probe@Example.Invalid"),
                       ("a6", "  probe@example.invalid "), ("a7", "PROBE@EXAMPLE.INVALID")):
        with pytest.raises(IntegrityError) as caught:
            with real_engine.begin() as conn:
                _insert(conn, uid, email, "t-a")
        assert uniq.is_user_email_unique_violation(caught.value)
    with real_engine.begin() as conn:
        # nach dem Loeschen des aktiven Kontos ist die Adresse wieder frei
        conn.execute(text("UPDATE users SET deleted_at = :n WHERE id = 'a1'"), {"n": NOW})
        _insert(conn, "a8", "probe@example.invalid", "t-a")
        assert conn.execute(text("SELECT count(*) FROM users WHERE id LIKE 'a%' OR id = 'b1'")).scalar() == 6


def test_second_start_is_idempotent(real_engine):
    db_module.init_db(real_engine)
    with real_engine.connect() as conn:
        before = conn.execute(text("SELECT sql FROM sqlite_master WHERE name = :n"), {"n": uniq.INDEX_NAME}).scalar()
    db_module.init_db(real_engine)
    assert uniq.ensure_sqlite_users_email_firm_index(real_engine) == []
    with real_engine.connect() as conn:
        assert conn.execute(text("SELECT sql FROM sqlite_master WHERE name = :n"), {"n": uniq.INDEX_NAME}).scalar() == before


# ---------------------------------------------------------------------------
# 3. Migrationspfad: Bestand mit dem alten globalen Index
# ---------------------------------------------------------------------------


def _downgrade_to_legacy(engine):
    """Zustand einer Installation vor diesem Fix: globaler Index, kein Firmen-Index."""
    with engine.begin() as conn:
        conn.execute(text(f"DROP INDEX IF EXISTS {uniq.INDEX_NAME}"))
        conn.execute(text(LEGACY_GLOBAL_INDEX))


def test_existing_installation_is_migrated_and_keeps_its_accounts(real_engine):
    db_module.init_db(real_engine)
    _add_tenants(real_engine, "t-a", "t-b")
    _downgrade_to_legacy(real_engine)
    with real_engine.begin() as conn:
        _insert(conn, "a1", "anna@example.invalid", "t-a")
        _insert(conn, "b1", "bea@example.invalid", "t-b")
        _insert(conn, "n1", "ohne-firma@example.invalid", None)
    # Der Befund am Bestand: zweite Firma, gleiche Adresse -> Datenbankfehler.
    with pytest.raises(IntegrityError):
        with real_engine.begin() as conn:
            _insert(conn, "b2", "ANNA@example.invalid", "t-b")
    db_module.init_db(real_engine)  # naechster Start
    with real_engine.begin() as conn:
        names = _index_names(conn)
        assert uniq.INDEX_NAME in names and uniq.LEGACY_GLOBAL_INDEX_NAME not in names
        rows = dict(conn.execute(text("SELECT id, email FROM users WHERE id IN ('a1','b1','n1')")).all())
        assert rows == {"a1": "anna@example.invalid", "b1": "bea@example.invalid", "n1": "ohne-firma@example.invalid"}
        _insert(conn, "b2", "ANNA@example.invalid", "t-b")  # jetzt erlaubt


def test_firmless_accounts_are_not_merged_into_main_on_conflict(real_engine, caplog):
    """Einzelfirmenbetrieb: der Start zieht firmenlose Konten nach 'main' --
    aber nicht, wenn ihre Adresse dort schon aktiv ist."""
    db_module.init_db(real_engine)
    _downgrade_to_legacy(real_engine)
    with real_engine.begin() as conn:
        conn.execute(text(f"DROP INDEX {uniq.LEGACY_GLOBAL_INDEX_NAME}"))  # Bestand ohne jeden Index (wie PostgreSQL)
        _insert(conn, "m1", "doppelt@example.invalid", "main")
        _insert(conn, "n1", "Doppelt@example.invalid", None)
        _insert(conn, "n2", "frei@example.invalid", None)
        _insert(conn, "n3", None, None)
        _insert(conn, "n4", "doppelt@example.invalid", None, deleted=NOW)
    db_module.init_db(real_engine)
    with real_engine.connect() as conn:
        tenants = dict(conn.execute(text("SELECT id, tenant_id FROM users WHERE id IN ('m1','n1','n2','n3','n4')")).all())
        names = _index_names(conn)
    assert tenants == {"m1": "main", "n1": None, "n2": "main", "n3": "main", "n4": "main"}
    assert uniq.INDEX_NAME in names


def test_duplicates_inside_one_firm_block_the_index_but_not_the_start(real_engine, caplog):
    db_module.init_db(real_engine)
    _add_tenants(real_engine, "t-a")
    _downgrade_to_legacy(real_engine)
    with real_engine.begin() as conn:
        _insert(conn, "a1", "doppelt@example.invalid", "t-a")
        _insert(conn, "a2", " doppelt@example.invalid", "t-a")  # der alte Index kannte kein trim
    with caplog.at_level(logging.ERROR, logger="database"):
        db_module.init_db(real_engine)
    assert "USER_EMAIL_FIRM_DUPLICATES" in caplog.text and "a1" in caplog.text and "a2" in caplog.text
    assert "doppelt@example.invalid" not in caplog.text  # keine Adresse im Log
    with real_engine.connect() as conn:
        names = _index_names(conn)
        assert conn.execute(text("SELECT count(*) FROM users WHERE id IN ('a1','a2') AND deleted_at IS NULL")).scalar() == 2
    # nichts zusammengelegt; der strengere alte Index bleibt, bis eine Person entschieden hat
    assert uniq.INDEX_NAME not in names and uniq.LEGACY_GLOBAL_INDEX_NAME in names
    with real_engine.begin() as conn:
        conn.execute(text("UPDATE users SET email = 'andere@example.invalid' WHERE id = 'a2'"))
    db_module.init_db(real_engine)
    with real_engine.connect() as conn:
        names = _index_names(conn)
    assert uniq.INDEX_NAME in names and uniq.LEGACY_GLOBAL_INDEX_NAME not in names


def test_conflict_report_names_accounts_not_addresses():
    error = uniq.UserEmailConflictError([{"firm_key": "", "n": 2, "first_id": "u1", "last_id": "u2"}])
    assert error.code == "USER_EMAIL_FIRM_DUPLICATES"
    assert "(ohne Firma)" in str(error) and "u1" in str(error) and "nichts automatisch" in str(error)


# ---------------------------------------------------------------------------
# 4. ORM traegt denselben Index; API-Vertrag inkl. Wettlauf
# ---------------------------------------------------------------------------


def test_orm_metadata_carries_the_same_index(session_factory):
    index = next(i for i in User.__table__.indexes if i.name == uniq.INDEX_NAME)
    assert index.unique
    with session_factory() as db:
        ddl = db.execute(text("SELECT sql FROM sqlite_master WHERE name = :n"), {"n": uniq.INDEX_NAME}).scalar()
    assert uniq._canonical(ddl) == uniq._canonical(uniq.CREATE_INDEX_SQL)


def test_same_address_in_another_firm_is_allowed_same_firm_is_refused(client, session_factory):
    admin, foreign = _auth(client, "adm-1"), _foreign_admin(session_factory)
    assert _create(client, admin, "erste", "probe@example.org").status_code == 201
    assert _create(client, foreign, "fremd-erste", "PROBE@example.org").status_code == 201
    for r in (_create(client, admin, "zweite", "Probe@Example.org"), _invite(client, admin, "dritte", " probe@example.org ")):
        assert r.status_code == 409 and r.json()["detail"] == EMAIL_MESSAGE, r.text


def test_concurrent_creates_end_in_a_clear_409_with_the_email_message(client, session_factory, monkeypatch):
    """Beide Anfragen bestehen die Vorpruefung; die zweite trifft den Firmen-Index."""
    import routers.auth as auth_router

    admin = _auth(client, "adm-1")
    assert _create(client, admin, "erste", "rennen@example.org").status_code == 201
    monkeypatch.setattr(auth_router, "assert_email_free", lambda *a, **k: None)
    for r in (_create(client, admin, "zweite", "RENNEN@example.org"), _invite(client, admin, "dritte", "rennen@example.org")):
        assert r.status_code == 409, r.text
        assert r.json()["detail"] == EMAIL_MESSAGE  # nicht "Benutzername bereits vergeben"
    with session_factory() as db:
        assert db.query(User).filter(User.username.in_(["zweite", "dritte"])).count() == 0
    # die Sitzung bleibt benutzbar; der Benutzername-Wettlauf meldet weiter den Namen
    assert _create(client, admin, "vierte", "andere@example.org").status_code == 201


def test_concurrent_email_changes_end_in_a_clear_409(client, session_factory, monkeypatch):
    import routers.auth as auth_router

    admin = _auth(client, "adm-1")
    assert _create(client, admin, "erste", "ziel@example.org").status_code == 201
    second = _create(client, admin, "zweite", "start@example.org").json()
    monkeypatch.setattr(auth_router, "assert_email_free", lambda *a, **k: None)
    r = client.put(f"/users/{second['id']}", headers=admin, json={"email": "Ziel@example.org"})
    assert r.status_code == 409 and r.json()["detail"] == EMAIL_MESSAGE, r.text
    with session_factory() as db:
        assert db.get(User, second["id"]).email == "start@example.org"


def test_firmless_account_cannot_take_an_address_of_the_main_firm(session_factory):
    """Ohne strikte Trennung zieht der Start firmenlose Konten nach 'main';
    die Vorpruefung sieht deshalb fuer ein firmenloses Konto auch 'main'."""
    from services.auth import email_taken

    with session_factory() as db:
        db.add(User(id="m-1", username="m-1", password_hash="x", full_name="M", role="advisor", is_active=1,
                    tenant_id="main", email="haus@example.org", created_at=NOW, updated_at=NOW))
        db.commit()
        assert email_taken(db, "HAUS@example.org", None, strict=False) is True
        assert email_taken(db, "haus@example.org", None, strict=True) is False
        assert email_taken(db, "haus@example.org", "t-fremd", strict=False) is False


@pytest.mark.parametrize("message, expected", [
    ("UNIQUE constraint failed: index 'ux_users_email_firm_active'", True),
    ('duplicate key value violates unique constraint "ux_users_email_firm_active"', True),
    ("UNIQUE constraint failed: users.email", True),
    ("UNIQUE constraint failed: users.username", False),
    ('duplicate key value violates unique constraint "users_username_key"', False),
])
def test_violation_is_recognised_by_index_name(message, expected):
    assert uniq.is_user_email_unique_violation(Exception(message)) is expected
