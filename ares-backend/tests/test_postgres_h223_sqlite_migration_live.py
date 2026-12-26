"""H-223: Bestandsdaten SQLite -> PostgreSQL (Umzug in den Server-Betrieb).

Echte SQLite-Installation (``database.init_db``) mit Benutzer, Kunde, Mandat
und hash-verketteten Audit-Eintraegen; Ziel = Wegwerf-Schema, per Alembic und
Boot-RLS-Plan eingerichtet. Belegt: vollstaendige Uebernahme mit intakter
Audit-Kette, Probelauf ohne Wirkung und jede fail-closed-Ablehnung.

Uebersprungen ohne ``POSTGRES_TEST_DATABASE_URL`` (CI-Job ``postgres-rls``).
"""
from __future__ import annotations

import importlib.util
import os
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

POSTGRES_URL = os.getenv("POSTGRES_TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not POSTGRES_URL,
    reason="POSTGRES_TEST_DATABASE_URL nicht gesetzt; ohne echtes Postgres nicht pruefbar",
)

BACKEND_ROOT = Path(__file__).resolve().parents[1]
for _path in (str(BACKEND_ROOT), str(BACKEND_ROOT / "tests")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from tests.test_postgres_mandate_evidence_tenant_boundary_live import _alembic_cfg, _qi, _scoped_url  # noqa: E402

_spec = importlib.util.spec_from_file_location("migrate_sqlite_to_postgres", BACKEND_ROOT / "scripts" / "migrate_sqlite_to_postgres.py")
migrator = importlib.util.module_from_spec(_spec)
sys.modules["migrate_sqlite_to_postgres"] = migrator
_spec.loader.exec_module(migrator)

NOW = "2026-12-04T12:00:00Z"
TARGET_ENV = "ARES_H223_TEST_TARGET_URL"


@pytest.fixture()
def source(tmp_path):
    from database import init_db
    from models.clients import Client
    from models.mandates import Mandate
    from models.users import User
    from services.audit import log, verify_audit_chain
    from services.auth import hash_password

    engine = create_engine(f"sqlite:///{(tmp_path / 'quelle.db').as_posix()}", future=True)
    init_db(engine)
    with sessionmaker(bind=engine)() as s:
        s.add(User(id="u-1", username="berater-h223", password_hash=hash_password("Passwort-H223-1"),
                   full_name="Berater", role="advisor", is_active=1, tenant_id="main", created_at=NOW, updated_at=NOW))
        s.flush()
        s.add(Client(id="c-1", tenant_id="main", client_number="K-H223", first_name="Eva", last_name="Muster",
                     advisor_id="u-1", created_at=NOW, updated_at=NOW))
        s.flush()
        s.add(Mandate(id="m-1", tenant_id="main", client_id="c-1", mandate_number="M-H223",
                      mandate_type="Anlageberatung", opened_at=NOW, created_at=NOW, updated_at=NOW))
        s.commit()
        for i in range(3):
            log(s, user_id="u-1", user_name="Berater", table_name="clients", record_id="c-1", action="UPDATE",
                field_name=f"feld_{i}", new_value=str(i))
            s.commit()
        assert verify_audit_chain(s)["ok"] is True
    # Wie eine beendete Installation: WAL eingespielt, keine offene Verbindung.
    with engine.connect() as conn:
        conn.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)")
    engine.dispose()
    yield engine
    engine.dispose()


@pytest.fixture()
def target():
    import psycopg  # noqa: F401 -- bei gesetzter URL Pflicht
    from alembic import command

    from services.postgres_rls import ensure_postgres_rls_policies

    assert POSTGRES_URL is not None
    schema = f"h223_{uuid.uuid4().hex[:10]}"
    admin = create_engine(POSTGRES_URL, future=True)
    with admin.begin() as conn:
        conn.execute(text(f"CREATE SCHEMA {_qi(schema)}"))
    scoped = _scoped_url(POSTGRES_URL, schema)
    engine = create_engine(scoped, future=True)
    try:
        command.upgrade(_alembic_cfg(scoped), "head")
        ensure_postgres_rls_policies(engine)
        yield engine
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f"DROP SCHEMA IF EXISTS {_qi(schema)} CASCADE"))
        admin.dispose()


def _count(engine, table: str) -> int:
    with engine.connect() as conn:
        conn.execute(text("SELECT set_config('app.rls_bypass', 'on', false)"))
        return conn.execute(text(f"SELECT count(*) FROM {_qi(table)}")).scalar()


def test_full_migration_keeps_rows_and_audit_chain(source, target):
    report = migrator.migrate(source, target)
    assert report.audit_chain_ok is True and report.audit_chain_checked >= 3
    assert report.legacy_not_migrated.get("system_config", 0) > 0  # ausgewiesen, nicht still verworfen
    for table in ("users", "clients", "mandates", "audit_log", "tenants"):
        with source.connect() as conn:
            expected = conn.execute(text(f"SELECT count(*) FROM {_qi(table)}")).scalar()
        assert _count(target, table) == expected == report.tables[table], table
    with target.connect() as conn:
        conn.execute(text("SELECT set_config('app.rls_bypass', 'on', false)"))
        row = conn.execute(text("SELECT first_name, tenant_id FROM clients WHERE id = 'c-1'")).one()
        triggers_enabled = conn.execute(text(
            "SELECT count(*) FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = current_schema() AND NOT t.tgisinternal AND t.tgenabled = 'D'"
        )).scalar()
    assert tuple(row) == ("Eva", "main")
    assert triggers_enabled == 0  # Waechter nach der Kopie wieder aktiv


def test_dry_run_reports_but_leaves_target_untouched(source, target):
    report = migrator.migrate(source, target, dry_run=True)
    assert report.dry_run is True and report.tables["clients"] == 1 and report.audit_chain_ok is True
    assert _count(target, "clients") == 0 and _count(target, "users") == 0


def test_refuses_target_with_existing_business_data(source, target):
    migrator.migrate(source, target)
    with pytest.raises(migrator.MigrationRefused, match="bereits Fachdaten"):
        migrator.migrate(source, target)


def test_refuses_source_column_that_target_does_not_have(source, target):
    with source.begin() as conn:
        conn.execute(text("ALTER TABLE clients ADD COLUMN legacy_note TEXT"))
        conn.execute(text("UPDATE clients SET legacy_note = 'alt' WHERE id = 'c-1'"))
    with pytest.raises(migrator.MigrationRefused, match="clients.legacy_note"):
        migrator.migrate(source, target)
    assert _count(target, "clients") == 0


def test_refuses_target_on_other_alembic_revision(source, target):
    with target.begin() as conn:
        conn.execute(text("UPDATE alembic_version SET version_num = 'e5f1a3c7d9b2'"))
    with pytest.raises(migrator.MigrationRefused, match="Alembic"):
        migrator.migrate(source, target)


def test_cli_reports_refusal_with_exit_1(source, target, tmp_path, capsys, monkeypatch):
    monkeypatch.setenv(TARGET_ENV, target.url.render_as_string(hide_password=False))
    missing = tmp_path / "gibt-es-nicht.db"
    assert migrator.main(["--source", str(missing), "--target-env", TARGET_ENV]) == 2
    with target.begin() as conn:
        conn.execute(text("UPDATE alembic_version SET version_num = 'e5f1a3c7d9b2'"))
    src = source.url.database
    assert migrator.main(["--source", src, "--target-env", TARGET_ENV]) == 1
    assert "ABGELEHNT" in capsys.readouterr().err


def test_refuses_unknown_source_table_missing_in_target(source, target):
    with source.begin() as conn:
        conn.execute(text("CREATE TABLE eigene_notizen (id TEXT PRIMARY KEY, text TEXT)"))
        conn.execute(text("INSERT INTO eigene_notizen VALUES ('n1', 'wichtig')"))
    with pytest.raises(migrator.MigrationRefused, match="eigene_notizen"):
        migrator.migrate(source, target)


def test_cli_as_separate_process_migrates_with_report(source, target, tmp_path):
    """Eigenstaendiger Prozess (wie beim Betreiber): ohne Testimporte der Modelle."""
    import json
    import os as _os
    import subprocess

    secret_url = target.url.render_as_string(hide_password=False)
    env = dict(_os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8", **{TARGET_ENV: secret_url})
    proc = subprocess.run(
        [sys.executable, str(BACKEND_ROOT / "scripts" / "migrate_sqlite_to_postgres.py"),
         "--source", source.url.database, "--target-env", TARGET_ENV],
        cwd=str(BACKEND_ROOT), env=env, capture_output=True, text=True, encoding="utf-8", timeout=600,
    )
    assert proc.returncode == 0, proc.stderr[-2000:]
    report = json.loads(proc.stdout[proc.stdout.index("{"):])
    assert report["audit_chain_ok"] is True and report["tables"]["clients"] == 1 and report["dry_run"] is False
    assert _count(target, "clients") == 1


def test_cli_refuses_source_still_in_use(source, target, capsys, monkeypatch):
    """Laufende Quelle (offene schreibende Verbindung, WAL mit Seiten) -> Ablehnung."""
    monkeypatch.setenv(TARGET_ENV, target.url.render_as_string(hide_password=False))
    src = source.url.database
    running = source.connect()
    try:
        running.execute(text("UPDATE clients SET last_name = 'Laufend' WHERE id = 'c-1'"))
        running.commit()
        assert Path(f"{src}-wal").stat().st_size > 0
        code = migrator.main(["--source", src, "--target-env", TARGET_ENV])
    finally:
        running.close()
        source.dispose()
    assert code == 1 and "noch verwendet" in capsys.readouterr().err
    assert _count(target, "clients") == 0



# ---------------------------------------------------------------------------
# C-H221-01: stabiler Quellstand (eine gehaltene Quellverbindung mit Sperre)
# ---------------------------------------------------------------------------

def _target_digest(engine) -> str:
    """Zielzustand: Zeilenzahl jeder Tabelle, Trigger-Status und Audit-Kette."""
    import hashlib

    with engine.connect() as conn:
        conn.execute(text("SELECT set_config('app.rls_bypass', 'on', false)"))
        tables = [r[0] for r in conn.execute(text(
            "SELECT tablename FROM pg_tables WHERE schemaname = current_schema() ORDER BY tablename"))]
        counts = [(t, conn.execute(text(f"SELECT count(*) FROM {_qi(t)}")).scalar()) for t in tables]
        triggers = conn.execute(text(
            "SELECT c.relname, t.tgname, t.tgenabled FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = current_schema() "
            "AND NOT t.tgisinternal ORDER BY 1, 2")).all()
        chain = conn.execute(text("SELECT string_agg(integrity_hash, ',' ORDER BY sequence) FROM audit_log")).scalar()
    return hashlib.sha256(repr((counts, [tuple(r) for r in triggers], chain)).encode()).hexdigest()


def test_source_url_and_source_are_mutually_exclusive_and_share_the_wal_refusal(source, target, capsys, monkeypatch):
    monkeypatch.setenv(TARGET_ENV, target.url.render_as_string(hide_password=False))
    src = source.url.database
    with pytest.raises(SystemExit):
        migrator.main(["--source", "dummy.db", "--source-url", f"sqlite:///{src}", "--target-env", TARGET_ENV])
    before = _target_digest(target)
    running = source.connect()
    try:
        running.execute(text("UPDATE clients SET last_name = 'Laufend' WHERE id = 'c-1'"))
        running.commit()
        assert Path(f"{src}-wal").stat().st_size > 0
        code = migrator.main(["--source-url", f"sqlite:///{src}", "--target-env", TARGET_ENV])
    finally:
        running.close()
        source.dispose()
    assert code == 1 and "noch verwendet" in capsys.readouterr().err
    assert _target_digest(target) == before


def test_source_url_rejects_memory_hosts_and_keys():
    for url in ("sqlite://", "sqlite:///:memory:", "postgresql://u@h/db",
                "sqlite+pysqlcipher://:geheim@/x.db", "sqlite:///x.db?cipher=aes"):
        with pytest.raises(migrator.MigrationRefused):
            migrator.resolve_source_file(source_url=url)
    with pytest.raises(migrator.MigrationRefused, match="Genau eine Quelle"):
        migrator.resolve_source_file()


def test_writer_before_start_refuses_before_any_target_change(source, target):
    before = _target_digest(target)
    writer = source.connect().execution_options(isolation_level="AUTOCOMMIT")
    writer.exec_driver_sql("BEGIN IMMEDIATE")
    writer.exec_driver_sql("UPDATE clients SET last_name = 'Offen' WHERE id = 'c-1'")
    try:
        with pytest.raises(migrator.MigrationRefused, match="gerade beschrieben"):
            migrator.migrate(source, target)
    finally:
        writer.exec_driver_sql("ROLLBACK")
        writer.close()
    assert _target_digest(target) == before


def test_writer_between_two_tables_is_blocked_and_copy_stays_one_snapshot(source, target):
    from sqlalchemy.exc import OperationalError

    attempts = []

    def try_write(_table):
        if attempts:
            return
        other = create_engine(source.url, future=True, connect_args={"timeout": 0.2})
        try:
            with other.connect() as conn:
                conn.exec_driver_sql("PRAGMA busy_timeout = 200")
                try:
                    conn.execute(text("UPDATE clients SET last_name = 'Zwischendurch' WHERE id = 'c-1'"))
                    conn.commit()
                    attempts.append("geschrieben")
                except OperationalError:
                    attempts.append("gesperrt")
        finally:
            other.dispose()

    report = migrator.migrate(source, target, _between_tables=try_write)
    assert attempts == ["gesperrt"]  # waehrend der Kopie kann niemand schreiben
    with target.connect() as conn:
        conn.execute(text("SELECT set_config('app.rls_bypass', 'on', false)"))
        assert conn.execute(text("SELECT last_name FROM clients WHERE id = 'c-1'")).scalar() == "Muster"
    assert report.audit_chain_ok is True


def test_changed_source_is_detected_before_commit(source):
    held = migrator._HeldSource(source)
    try:
        held.conn.exec_driver_sql("ROLLBACK")  # Sperre kuenstlich aufgehoben (Gegenprobe)
        with source.begin() as other:
            other.execute(text("UPDATE clients SET last_name = 'Anders' WHERE id = 'c-1'"))
        with pytest.raises(migrator.MigrationRefused, match="veraendert"):
            held.assert_unchanged()
    finally:
        held.conn.close()


def test_sqlcipher_source_migrates_through_the_shared_key_path(tmp_path, target, monkeypatch):
    """Positivkontrolle mit echter SQLCipher-Quelle (Schluessel aus den
    Einstellungen wie bei Ares, nie aus argv). Im PostgreSQL-Pflichtjob ist
    sqlcipher3 installiert (ARES_REQUIRE_SQLCIPHER=1 -> kein Skip)."""
    import database
    from config import settings

    if not database.SQLCIPHER_AVAILABLE:
        if os.getenv("ARES_REQUIRE_SQLCIPHER") == "1":
            pytest.fail("sqlcipher3 fehlt im Pflichtjob")
        pytest.skip("sqlcipher3 nicht installiert (lokal)")
    key = "h223-sqlcipher-schluessel-0123456789abcdef"
    monkeypatch.setattr(settings, "db_use_sqlcipher", True)
    monkeypatch.setattr(settings, "db_key", key)
    path = tmp_path / "verschluesselt.db"
    from database import init_db
    from models.clients import Client
    from models.users import User
    from services.auth import hash_password

    path.touch()
    engine = migrator.source_engine(path)
    init_db(engine)
    with sessionmaker(bind=engine)() as s:
        s.add(User(id="u-c", username="berater-cipher", password_hash=hash_password("Passwort-H223-1"),
                   full_name="Berater", role="advisor", is_active=1, tenant_id="main", created_at=NOW, updated_at=NOW))
        s.flush()
        s.add(Client(id="c-c", tenant_id="main", client_number="K-C", first_name="Ida", last_name="Chiffre",
                     advisor_id="u-c", created_at=NOW, updated_at=NOW))
        s.commit()
    with engine.connect() as conn:
        conn.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)")
    engine.dispose()
    assert b"SQLite format 3" not in path.read_bytes()[:16]  # wirklich verschluesselt
    monkeypatch.setenv(TARGET_ENV, target.url.render_as_string(hide_password=False))
    assert migrator.main(["--source", str(path), "--target-env", TARGET_ENV]) == 0
    assert _count(target, "clients") == 1


# ---------------------------------------------------------------------------
# C-H225-01: Owner-Passwort nie in Prozessargumenten
# ---------------------------------------------------------------------------

SYNTHETIC_SECRET = "H225-Synthetisch-Geheim-7731"


def test_target_with_password_in_argv_is_refused_before_any_connection(source, target, capsys, monkeypatch):
    """Passwort in --target -> typisierter Abbruch VOR create_engine; Geheimnis nie in Ausgaben."""
    url = target.url.set(password=SYNTHETIC_SECRET).render_as_string(hide_password=False)
    before = _target_digest(target)
    created = []
    monkeypatch.setattr(migrator, "create_engine", lambda *a, **k: created.append(a) or pytest.fail("Verbindung"))
    code = migrator.main(["--source", source.url.database, "--target", url])
    out = capsys.readouterr()
    assert code == 1 and created == []
    assert "TARGET_SECRET_IN_ARGV" in out.err
    assert SYNTHETIC_SECRET not in out.err + out.out
    assert _target_digest(target) == before


def test_target_env_missing_is_typed_refusal(source, capsys, monkeypatch):
    monkeypatch.delenv("ARES_H225_NICHT_GESETZT", raising=False)
    code = migrator.main(["--source", source.url.database, "--target-env", "ARES_H225_NICHT_GESETZT"])
    assert code == 1 and "TARGET_ENV_MISSING" in capsys.readouterr().err


def test_target_and_target_env_are_mutually_exclusive(source):
    with pytest.raises(SystemExit):
        migrator.main(["--source", source.url.database, "--target", "postgresql+psycopg://o@h/db",
                       "--target-env", TARGET_ENV])
    with pytest.raises(SystemExit):
        migrator.main(["--source", source.url.database])


def test_passwordless_target_uses_protected_passfile(source, target, tmp_path, monkeypatch, capsys):
    """Passwortlose URL in argv + Passwort aus geschuetzter libpq-Passwortdatei -> Migration erfolgreich."""
    url = target.url
    if not url.password:
        pytest.skip("Test-Datenbank ohne Passwort: PGPASSFILE-Pfad nicht pruefbar")
    passfile = tmp_path / "pgpass.conf"
    passfile.write_text(
        f"{url.host or 'localhost'}:{url.port or 5432}:{url.database}:{url.username}:{url.password}\n",
        encoding="utf-8")
    passfile.chmod(0o600)
    monkeypatch.setenv("PGPASSFILE", str(passfile))
    from sqlalchemy.engine import URL, make_url

    # URL.set(password=None) laesst das Passwort stehen (None = unveraendert).
    bare = URL.create(url.drivername, username=url.username, host=url.host, port=url.port,
                      database=url.database, query=url.query).render_as_string(hide_password=False)

    assert make_url(bare).password is None
    assert migrator.main(["--source", source.url.database, "--target", bare]) == 0
    assert f":{url.password}@" not in capsys.readouterr().err
    assert _count(target, "clients") == 1


def test_source_without_tenant_column_arrives_with_derived_tenant(source, target):
    """H-226 B5f (AC-66): eine zuletzt mit aelterer Version gestartete Quelle
    hat die tenant_id der 30 abgeleiteten Tabellen noch nicht. Der Umzug fuellt
    sie im Ziel aus dem Eltern-Datensatz; ohne Eltern bliebe sie NULL."""
    with source.begin() as conn:
        conn.execute(text(
            "INSERT INTO cashflows (id, client_id, cashflow_type, label, amount_rappen, currency, frequency, "
            "nature, is_inflation_linked, is_active, is_included, created_at, updated_at) VALUES "
            "('cf-alt', 'c-1', 'Income', 'Lohn', 1, 'CHF', 'jährlich', 'wiederkehrend', 0, 1, 1, :n, :n)"),
            {"n": NOW})
        conn.execute(text("DROP INDEX IF EXISTS ix_cashflows_tenant_id"))
        conn.execute(text("ALTER TABLE cashflows DROP COLUMN tenant_id"))
    with source.connect() as conn:
        conn.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)")
    source.dispose()
    migrator.migrate(source, target)
    with target.connect() as conn:
        conn.execute(text("SELECT set_config('app.rls_bypass', 'on', false)"))
        assert conn.execute(text("SELECT tenant_id FROM cashflows WHERE id = 'cf-alt'")).scalar() == "main"
