"""K-26 / PG-Paritaet: hoechstens EINE aktuelle CMA-Version je Name und Firma.

Befund (Pruefung #1018): ``ux_cma_one_current`` stand nur im SQLite-Rohschema
(``ares_schema.sql``, ueber alle Firmen); die Alembic-Kette (PostgreSQL,
Bankpfad) hatte keinen Index. Auf PostgreSQL konnten zwei Versionen desselben
Annahmensatzes gleichzeitig aktuell sein.

Entscheid: Geltungsbereich = Mandantenbindung der Tabelle (``tenant_id``):
- ``ux_cma_one_current``        (assumption_set_name)            WHERE ... AND tenant_id IS NULL
- ``ux_cma_one_current_tenant`` (tenant_id, assumption_set_name) WHERE ... AND tenant_id IS NOT NULL

Geprueft hier (SQLite): Alembic-Revision a8c4e1f7d2b9 und SQLite-
Reparaturpfad legen denselben Indexsatz an; Doppelte brechen fail-closed ab
(keine Zeile geht verloren); eine Altdatenbank mit dem frueheren Index ueber
alle Firmen wird umgebaut; der Router meldet 409 nur im eigenen
Geltungsbereich. PostgreSQL: test_postgres_k26_cma_current_index_live.py.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import configure_mappers, sessionmaker

BACKEND_ROOT = Path(__file__).resolve().parents[1]
for _path in (str(BACKEND_ROOT), str(BACKEND_ROOT / "tests")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from models import allocation, clients, mandates, profiling, review, snapshots, tenant, users, wealth  # noqa: F401,E402,E501

configure_mappers()

from database import ensure_current_anchor_unique_indexes  # noqa: E402
from h10_support import alembic_cfg, assert_single_head_contains  # noqa: E402
from services.jurisdiction.resolve import is_current_cma_name_violation  # noqa: E402

REVISION = "a8c4e1f7d2b9"
PREVIOUS = "c25e7a3d9b16"  # Integration: hinter K-25c (MWST-Status der Firma)
TABLE = "capital_market_assumptions"
NOW = "2026-12-20T10:00:00.000Z"
LIVE = "is_current = 1 AND deleted_at IS NULL"
EXPECTED = {
    "ux_cma_one_current": (["assumption_set_name"], f"{LIVE} AND tenant_id IS NULL"),
    "ux_cma_one_current_tenant": (["tenant_id", "assumption_set_name"], f"{LIVE} AND tenant_id IS NOT NULL"),
}


def _norm(value) -> str:
    return " ".join(str(value).lower().replace("(", " ( ").replace(")", " ) ").split())


def _sqlite_indexes(engine) -> dict[str, tuple[list[str], str]]:
    found = {}
    with engine.connect() as conn:
        for name, sql in conn.execute(text(
            "SELECT name, sql FROM sqlite_master WHERE type = 'index' AND tbl_name = :t AND name LIKE 'ux_cma_%'"
        ), {"t": TABLE}):
            columns = [row[2] for row in conn.execute(text(f"PRAGMA index_info('{name}')"))]
            found[name] = (columns, sql.split(" WHERE ", 1)[1] if " WHERE " in sql else "")
    return found


def _assert_expected_indexes(engine) -> None:
    found = _sqlite_indexes(engine)
    assert set(found) == set(EXPECTED), found
    for name, (columns, where) in EXPECTED.items():
        assert found[name][0] == columns, (name, found[name])
        assert _norm(found[name][1]) == _norm(where), (name, found[name])


def _insert(conn, row_id: str, name: str, tenant_id: str | None, *, current: int = 1, deleted: str | None = None):
    conn.execute(text(
        f"INSERT INTO {TABLE} (id, assumption_set_name, version, valid_from, is_current, tenant_id,"
        " created_by, created_at, updated_at, deleted_at)"
        " VALUES (:id, :name, 1, '2026-01-01', :cur, :tenant, 'k26-admin', :now, :now, :deleted)"
    ), {"id": row_id, "name": name, "cur": current, "tenant": tenant_id, "now": NOW, "deleted": deleted})


def _count(engine) -> int:
    with engine.connect() as conn:
        return conn.execute(text(f"SELECT count(*) FROM {TABLE}")).scalar()


def _assert_scope_semantics(engine) -> None:
    """Je Firma eindeutig; globale Zeilen untereinander eindeutig; global und
    Firma sowie zwei Firmen mit gleichem Namen kollidieren nicht."""
    with engine.begin() as conn:
        _insert(conn, "g-1", "Standard", None)
        _insert(conn, "a-1", "Standard", "firm-a")
        _insert(conn, "b-1", "Standard", "firm-b")
        _insert(conn, "a-old", "Standard", "firm-a", current=0)
        _insert(conn, "a-del", "Standard", "firm-a", deleted=NOW)
    for row_id, tenant_id in (("g-2", None), ("a-2", "firm-a")):
        with pytest.raises(IntegrityError) as caught:
            with engine.begin() as conn:
                _insert(conn, row_id, "Standard", tenant_id)
        assert is_current_cma_name_violation(caught.value), str(caught.value.orig)
    assert _count(engine) == 5


def _fk_off_engine(path: Path):
    engine = create_engine(f"sqlite:///{path}")

    @event.listens_for(engine, "connect")
    def _fk_off(dbapi_connection, _record):
        dbapi_connection.execute("PRAGMA foreign_keys=OFF")

    return engine


# -- Alembic / Reparaturpfad: derselbe Indexsatz ----------------------------

def test_alembic_revision_and_sqlite_repair_path_define_the_same_indexes():
    """Ein Indexsatz, zwei Wege: Alembic (PostgreSQL) und Reparaturpfad (SQLite)."""
    import importlib.util

    from database import _SQLITE_CURRENT_ANCHOR_INDEXES

    path = BACKEND_ROOT / "alembic" / "versions" / f"{REVISION}_cma_one_current_per_tenant.py"
    spec = importlib.util.spec_from_file_location("k26_cma_revision", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    migration = {name: (columns, where) for name, columns, where in module.INDEXES}
    repair = {
        name: ([c.strip() for c in columns.split(",")], where)
        for name, table, columns, where in _SQLITE_CURRENT_ANCHOR_INDEXES if table == TABLE
    }
    assert {k: (c, _norm(w)) for k, (c, w) in migration.items()} == {
        k: (c, _norm(w)) for k, (c, w) in EXPECTED.items()}
    assert {k: (c, _norm(w)) for k, (c, w) in repair.items()} == {
        k: (c, _norm(w)) for k, (c, w) in EXPECTED.items()}


def test_raw_schema_no_longer_carries_the_cross_firm_index():
    raw = (BACKEND_ROOT / "ares_schema.sql").read_text(encoding="utf-8")
    assert "CREATE UNIQUE INDEX IF NOT EXISTS ux_cma_one_current" not in raw


def test_revision_is_the_single_head_on_top_of_the_previous_head():
    assert_single_head_contains(REVISION, PREVIOUS)


def test_alembic_upgrade_creates_scoped_indexes_and_round_trips(tmp_path):
    from alembic import command

    db_file = tmp_path / "alembic.db"
    cfg = alembic_cfg(f"sqlite:///{db_file}")
    command.upgrade(cfg, PREVIOUS)
    engine = _fk_off_engine(db_file)
    try:
        assert _sqlite_indexes(engine) == {}  # vorher: kein Index im Alembic-Pfad
        command.upgrade(cfg, REVISION)
        _assert_expected_indexes(engine)
        command.downgrade(cfg, PREVIOUS)
        assert set(_sqlite_indexes(engine)) == {"ux_cma_one_current"}  # C297-02: Altschutz zurueck
        command.upgrade(cfg, "head")
        _assert_expected_indexes(engine)
        _assert_scope_semantics(engine)
    finally:
        engine.dispose()


def test_alembic_upgrade_replaces_a_pre_existing_cross_firm_index(tmp_path):
    """Idempotent: ein vorhandener gleichnamiger Index (fruehere Definition
    ueber alle Firmen) wird ersetzt, nicht stehen gelassen."""
    from alembic import command

    db_file = tmp_path / "alembic_legacy.db"
    cfg = alembic_cfg(f"sqlite:///{db_file}")
    command.upgrade(cfg, PREVIOUS)
    engine = _fk_off_engine(db_file)
    try:
        with engine.begin() as conn:
            conn.execute(text(f"CREATE UNIQUE INDEX ux_cma_one_current ON {TABLE}(assumption_set_name) WHERE {LIVE}"))
        command.upgrade(cfg, REVISION)
        _assert_expected_indexes(engine)
    finally:
        engine.dispose()


@pytest.mark.parametrize("tenant_id, label", [(None, "(global)/Standard/2"), ("firm-a", "firm-a/Standard/2")])
def test_alembic_upgrade_fails_closed_on_duplicate_current_versions(tmp_path, tenant_id, label):
    from alembic import command

    db_file = tmp_path / "alembic_dup.db"
    cfg = alembic_cfg(f"sqlite:///{db_file}")
    command.upgrade(cfg, PREVIOUS)
    engine = _fk_off_engine(db_file)
    try:
        with engine.begin() as conn:
            _insert(conn, "d-1", "Standard", tenant_id)
            _insert(conn, "d-2", "Standard", tenant_id)
            _insert(conn, "other-firm", "Standard", "firm-z")  # andere Firma: kein Duplikat
        with pytest.raises(RuntimeError) as caught:
            command.upgrade(cfg, REVISION)
        message = str(caught.value)
        assert "K-26-CMA-Migration abgebrochen" in message and label in message
        assert "firm-z" not in message
        assert _sqlite_indexes(engine) == {}
        assert _count(engine) == 3  # nichts geloescht, nichts abgeloest
        with engine.connect() as conn:
            assert conn.execute(text(f"SELECT count(*) FROM {TABLE} WHERE is_current = 1")).scalar() == 3
    finally:
        engine.dispose()


# -- Downgrade (Codex H-297 / C297-02): kein ungeschuetzter Rueckweg ----------

LEGACY = {"ux_cma_one_current": (["assumption_set_name"], LIVE)}


def _alembic_version(engine) -> str:
    with engine.connect() as conn:
        return conn.execute(text("SELECT version_num FROM alembic_version")).scalar()


def test_downgrade_restores_the_former_protection(tmp_path):
    """upgrade -> downgrade: die fruehere Definition aus ares_schema.sql
    (eine aktuelle Version je Name, ueber alle Firmen) greift wieder."""
    from alembic import command

    db_file = tmp_path / "alembic_down.db"
    cfg = alembic_cfg(f"sqlite:///{db_file}")
    command.upgrade(cfg, REVISION)
    engine = _fk_off_engine(db_file)
    try:
        with engine.begin() as conn:
            _insert(conn, "a-1", "Standard", "firm-a")
            _insert(conn, "a-old", "Standard", "firm-a", current=0)
            _insert(conn, "o-1", "Andere", None)
        command.downgrade(cfg, PREVIOUS)
        assert _alembic_version(engine) == PREVIOUS
        found = _sqlite_indexes(engine)
        assert {k: (c, _norm(w)) for k, (c, w) in found.items()} == {
            k: (c, _norm(w)) for k, (c, w) in LEGACY.items()}
        for row_id, tenant_id in (("g-2", None), ("a-2", "firm-a"), ("b-1", "firm-b")):
            with pytest.raises(IntegrityError):
                with engine.begin() as conn:
                    _insert(conn, row_id, "Standard", tenant_id)
        with engine.begin() as conn:  # abgeloest/geloescht bleiben ausserhalb
            _insert(conn, "b-old", "Standard", "firm-b", current=0)
            _insert(conn, "b-del", "Standard", "firm-b", deleted=NOW)
        assert _count(engine) == 5
        command.upgrade(cfg, "head")
        _assert_expected_indexes(engine)
    finally:
        engine.dispose()


@pytest.mark.parametrize("scopes", [("firm-a", "firm-b"), (None, "firm-a")])
def test_downgrade_aborts_before_ddl_when_the_former_index_would_reject_data(tmp_path, scopes):
    """Nach der Revision zulaessig (gleicher Name in zwei Geltungsbereichen),
    von der Altdefinition abgelehnt: Abbruch VOR jeder DDL, verstaendlich,
    ohne Datenverlust; die Firmen-Indizes bleiben in Kraft."""
    from alembic import command

    db_file = tmp_path / "alembic_down_conflict.db"
    cfg = alembic_cfg(f"sqlite:///{db_file}")
    command.upgrade(cfg, REVISION)
    engine = _fk_off_engine(db_file)
    try:
        with engine.begin() as conn:
            for i, tenant_id in enumerate(scopes):
                _insert(conn, f"s-{i}", "Standard", tenant_id)
            _insert(conn, "o-1", "Einzeln", "firm-a")
        with pytest.raises(RuntimeError) as caught:
            command.downgrade(cfg, PREVIOUS)
        message = str(caught.value)
        assert "K-26-CMA-Downgrade abgebrochen" in message and "Standard/2" in message
        assert "Einzeln" not in message and "nichts geaendert" in message
        assert _alembic_version(engine) == REVISION
        _assert_expected_indexes(engine)
        assert _count(engine) == 3
        with engine.connect() as conn:
            assert conn.execute(text(f"SELECT count(*) FROM {TABLE} WHERE is_current = 1")).scalar() == 3
    finally:
        engine.dispose()


# -- SQLite-Laufzeitpfad (init_db) -------------------------------------------

@pytest.fixture()
def runtime_engine(tmp_path, monkeypatch):
    import database as db_module
    from config import settings

    db_path = tmp_path / "k26cma.db"
    engine = _fk_off_engine(db_path)
    monkeypatch.setattr(db_module, "engine", engine)
    monkeypatch.setattr(settings, "db_path", str(db_path))
    db_module.init_db()
    try:
        yield engine
    finally:
        engine.dispose()


def test_init_db_builds_the_scoped_indexes_and_enforces_them(runtime_engine):
    _assert_expected_indexes(runtime_engine)
    _assert_scope_semantics(runtime_engine)


def test_legacy_desktop_index_over_all_firms_is_rebuilt(runtime_engine):
    """Altbestand: Index ueber alle Firmen aus dem frueheren Rohschema. Der
    Reparaturpfad ersetzt ihn durch die Firmen-Definition."""
    with runtime_engine.begin() as conn:
        conn.execute(text("DROP INDEX ux_cma_one_current"))
        conn.execute(text("DROP INDEX ux_cma_one_current_tenant"))
        conn.execute(text(f"CREATE UNIQUE INDEX ux_cma_one_current ON {TABLE}(assumption_set_name) WHERE {LIVE}"))
    ensure_current_anchor_unique_indexes(runtime_engine)
    _assert_expected_indexes(runtime_engine)


def test_repair_path_fails_closed_on_duplicates_and_keeps_rows(runtime_engine):
    with runtime_engine.begin() as conn:
        conn.execute(text("DROP INDEX ux_cma_one_current_tenant"))
        _insert(conn, "d-1", "Standard", "firm-a")
        _insert(conn, "d-2", "Standard", "firm-a")
    with pytest.raises(RuntimeError, match="firm-a/Standard/2"):
        ensure_current_anchor_unique_indexes(runtime_engine)
    assert "ux_cma_one_current_tenant" not in _sqlite_indexes(runtime_engine)
    assert _count(runtime_engine) == 2


# -- Router: Konflikt nur im eigenen Geltungsbereich -------------------------

@pytest.fixture()
def api(runtime_engine):
    from fastapi.testclient import TestClient

    from database import get_db
    from main import app
    from models.tenant import Tenant
    from models.users import User
    from services.auth import get_current_user

    factory = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=runtime_engine)
    with factory() as session:
        for tid in ("firm-a", "firm-b"):
            if session.get(Tenant, tid) is None:
                session.add(Tenant(id=tid, display_name=tid, slug=tid, created_at=NOW, updated_at=NOW))
        session.add(User(id="k26-admin", username="k26-admin", password_hash="x", full_name="K26 Admin",
                         role="admin", is_active=1, created_at=NOW, updated_at=NOW))
        session.commit()
        admin = session.get(User, "k26-admin")

    def override_get_db():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = lambda: admin
    try:
        yield TestClient(app, raise_server_exceptions=False)
    finally:
        app.dependency_overrides.clear()


def _put(api, tenant_id: str | None, name: str):
    from datetime import date

    params = {"jurisdiction": "DE"}
    if tenant_id:
        params["tenant_id"] = tenant_id
    return api.put("/capital-market-assumptions", params=params, json={
        "assumption_set_name": name, "valid_from": date.today().isoformat(), "equity_intl_return_bps": 500,
    })


def _current_rows(engine, name: str) -> list[tuple]:
    with engine.connect() as conn:
        return sorted(tuple(row) for row in conn.execute(text(
            f"SELECT COALESCE(tenant_id, '-'), version FROM {TABLE} "
            f"WHERE assumption_set_name = :n AND {LIVE}"
        ), {"n": name}))


def test_same_name_in_another_firm_is_not_a_conflict(api, runtime_engine):
    """Jede Firma hat ihre eigene Komiteefreigabe: derselbe Name in Firma B
    (und global) ist kein Konflikt mit Firma A."""
    for tenant_id in ("firm-a", "firm-b", None):
        response = _put(api, tenant_id, "Haus 2027")
        assert response.status_code == 200, (tenant_id, response.text)
    assert _current_rows(runtime_engine, "Haus 2027") == [("-", 1), ("firm-a", 1), ("firm-b", 1)]
    # Neue Version in Firma A loest nur deren Vorgaengerin ab.
    again = _put(api, "firm-a", "Haus 2027")
    assert again.status_code == 200, again.text
    assert _current_rows(runtime_engine, "Haus 2027") == [("-", 1), ("firm-a", 2), ("firm-b", 1)]


def test_same_name_current_in_the_same_firm_elsewhere_is_a_conflict(api, runtime_engine):
    with runtime_engine.begin() as conn:
        # Gleicher Name, gleiche Firma, andere Jurisdiktion -> Index-Konflikt.
        conn.execute(text(
            f"INSERT INTO {TABLE} (id, assumption_set_name, version, valid_from, is_current, tenant_id,"
            " jurisdiction, created_by, created_at, updated_at)"
            " VALUES ('a-at', 'Haus 2028', 1, '2026-01-01', 1, 'firm-a', 'AT', 'k26-admin', :now, :now)"
        ), {"now": NOW})
    response = _put(api, "firm-a", "Haus 2028")
    assert response.status_code == 409, response.text
    assert "bereits eine andere Version aktuell" in response.json()["detail"]
    other_firm = _put(api, "firm-b", "Haus 2028")
    assert other_firm.status_code == 200, other_firm.text
    assert _current_rows(runtime_engine, "Haus 2028") == [("firm-a", 1), ("firm-b", 1)]


@pytest.mark.parametrize("message, expected", [
    ("UNIQUE constraint failed: capital_market_assumptions.tenant_id, "
     "capital_market_assumptions.assumption_set_name", True),
    ("UNIQUE constraint failed: capital_market_assumptions.assumption_set_name", True),
    ("UNIQUE constraint failed: capital_market_assumptions.tenant_id", False),
])
def test_sqlite_messages_of_both_indexes_count_as_name_conflict(message, expected):
    assert is_current_cma_name_violation(IntegrityError("stmt", {}, Exception(message))) is expected


@pytest.mark.parametrize("constraint, expected", [
    ("ux_cma_one_current", True), ("ux_cma_one_current_tenant", True), ("capital_market_assumptions_pkey", False),
])
def test_postgres_constraint_names_of_both_indexes_count_as_name_conflict(constraint, expected):
    class _Diag:
        constraint_name = constraint

    orig = Exception("duplicate key value violates unique constraint")
    orig.sqlstate, orig.diag = "23505", _Diag()
    assert is_current_cma_name_violation(IntegrityError("stmt", {}, orig)) is expected
