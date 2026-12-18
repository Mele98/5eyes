"""Betreiber-CLI: Bestandsdaten einer SQLite-Installation nach PostgreSQL uebernehmen.

H-223 (Umzug Tier 1 -> Server-Betrieb). Bisher gab es keinen Weg, eine
bestehende Einzelplatz-Datenbank in eine PostgreSQL-Installation zu bringen.

Ablauf (fail-closed, eine Transaktion):

1. Ziel ist PostgreSQL, vorher als Owner eingerichtet (``database.init_db`` mit
   der Owner-Verbindung) und auf demselben Alembic-Kopf wie dieser Code.
2. Ziel enthaelt keine Fachdaten (keine Benutzer/Kunden) -- nie ein Mischen mit
   einem Bestand.
3. Jede Quell-Tabelle mit Zeilen existiert im Ziel, jede Quell-Spalte mit Werten
   ebenfalls -- sonst Abbruch (kein stiller Datenverlust).
4. Kopie mit ``app.rls_bypass`` (FORCE RLS gilt auch fuer den Owner); die
   Benutzer-Trigger (Unveraenderlichkeits- und Mandantenwaechter) sind nur
   waehrend der Kopie aus -- versiegelte Datensaetze werden unveraendert
   uebernommen, nicht neu erzeugt. Sequenzen werden nachgefuehrt.
5. Nachweis: Zeilenzahl je Tabelle identisch; die Audit-Kette wird im Ziel
   geprueft (``services.audit.verify_audit_chain``). Abweichung -> Rollback.

Stabiler Quellstand (C-H221-01): genau EINE Quellverbindung haelt vom ersten
Lesen (Planung) bis zur letzten Tabelle eine Schreibsperre (``BEGIN IMMEDIATE``,
kurze Wartefrist). Ein laufender Schreiber laesst den Lauf vor jeder Ziel-
aenderung scheitern; waehrend der Kopie kann niemand schreiben. Vor dem Commit
wird zusaetzlich geprueft, dass sich die Quelle nicht veraendert hat
(``PRAGMA data_version``). ``--source`` und ``--source-url`` schliessen sich aus
und fuehren ueber denselben Pfad zu einer lokalen SQLite-/SQLCipher-Datei; der
SQLCipher-Schluessel kommt wie bei der App aus DB_KEY/DB_KEY_FILE, nie aus argv.

``--dry-run`` fuehrt alles aus und rollt am Ende zurueck (Bericht ohne Wirkung).
Die Kundendaten-Verschluesselung (pii-sealed, DEK pro Mandant) wird byte-genau
kopiert; der Server braucht danach dieselbe Master-KEK wie die Quelle.

Ziel-Zugang (C-H225-01): Das Passwort der Owner-Rolle steht NIE in einem
Prozessargument (Prozessliste, Shell-Historie). Zwei Wege:

* ``--target-env NAME``: Name einer Umgebungsvariable, die die vollstaendige
  Owner-URL enthaelt (z. B. aus einem Secret-Store gesetzt);
* ``--target URL`` ohne Passwort; das Passwort liefert libpq aus einer
  geschuetzten Passwort-/Service-Datei (``PGPASSFILE``, ``PGSERVICEFILE``).

Eine ``--target``-URL mit Passwort wird vor jeder Verbindung typisiert
abgelehnt (``TARGET_SECRET_IN_ARGV``). Meldungen nennen die Ziel-URL nie.

Aufruf (Owner-Rolle, nie die App-Rolle):
    python scripts/migrate_sqlite_to_postgres.py --source C:/pfad/ares.db \\
        --target-env ARES_MIGRATION_TARGET_URL [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from sqlalchemy import MetaData, create_engine, event, inspect, text  # noqa: E402
from sqlalchemy.engine import Engine, make_url  # noqa: E402
from sqlalchemy.exc import ArgumentError, OperationalError  # noqa: E402
from sqlalchemy.pool import NullPool  # noqa: E402

# Stammtabellen zuerst: einige Evidenztabellen haengen bewusst ohne Fremdschluessel
# an Mandaten (Mandanten-Waechter per Trigger) und stehen in sorted_tables frueher.
ROOT_TABLES = ("tenants", "users", "clients", "mandates")
SKIP_TABLES = frozenset({"alembic_version"})
# Altbestand aus der frueheren Schemadatei (ares_schema.sql), von keinem Code und
# keiner Migration verwendet; auf PostgreSQL nie angelegt. Wird benannt
# uebersprungen und im Bericht ausgewiesen (Test: kein Code liest sie).
LEGACY_UNUSED_TABLES = frozenset({
    "asset_class_focus", "investment_preferences", "investment_restrictions", "report_archive", "system_config",
})
BUSINESS_GUARD_TABLES = ("users", "clients")


class MigrationRefused(RuntimeError):
    """Fail-closed: die Uebernahme wurde vor oder nach der Kopie abgelehnt."""


SOURCE_LOCK_WAIT_MS = 2000
SOURCE_IN_USE = "Die Quelle wird gerade beschrieben (laufende Ares-Installation?). Ares zuerst beenden."


def resolve_source_file(source: str | None = None, source_url: str | None = None) -> Path:
    """C-H221-01: ``--source`` und ``--source-url`` fuehren ueber denselben Pfad
    zu GENAU einer lokalen SQLite-/SQLCipher-Datei. Abgelehnt: beide oder keine
    Angabe, Speicher-DB, fremde Hosts/Dialekte, Schluessel in der URL."""
    if bool(source) == bool(source_url):
        raise MigrationRefused("Genau eine Quelle angeben: --source ODER --source-url.")
    if source_url:
        try:
            url = make_url(source_url)
        except ArgumentError as exc:
            raise MigrationRefused("--source-url ist keine lesbare URL.") from exc
        if url.get_backend_name() != "sqlite":
            raise MigrationRefused("--source-url muss eine lokale SQLite-/SQLCipher-Datei sein.")
        if url.password or url.username or url.host or url.port or url.query:
            raise MigrationRefused(
                "--source-url ohne Host, Benutzer, Schluessel oder Parameter angeben "
                "(SQLCipher-Schluessel wie bei Ares ueber DB_KEY/DB_KEY_FILE).")
        database = url.database or ""
    else:
        database = source or ""
    if not database or database == ":memory:" or database.startswith("file:"):
        raise MigrationRefused("Quelle muss eine Datei sein (keine Speicher-Datenbank).")
    path = Path(database).expanduser().resolve()
    if not path.is_file():
        raise MigrationRefused(f"Quelle fehlt: {path}")
    return path


def refuse_source_in_use(path: Path) -> None:
    """Eine beendete Installation hinterlaesst ein leeres oder kein WAL."""
    wal = Path(f"{path}-wal")
    if wal.is_file() and wal.stat().st_size > 0:
        raise MigrationRefused("Die Quelle wird noch verwendet (SQLite-WAL nicht leer). Ares zuerst beenden.")


def source_engine(path: Path) -> Engine:
    """Quell-Engine fuer genau diese Datei: SQLCipher ueber den gemeinsamen
    Schluesselpfad der App (database.apply_sqlcipher_key, Schluessel aus den
    Einstellungen), sonst Klartext-SQLite. Ohne WAL-/Schema-Pragmas (die
    Quelle wird nie veraendert); NullPool, damit nur die gehaltene Verbindung lebt."""
    import database

    url = database.sqlite_file_database_url(path)
    if database._sqlcipher_enabled():
        if not database.SQLCIPHER_AVAILABLE:
            raise MigrationRefused("DB_USE_SQLCIPHER ist gesetzt, aber sqlcipher3 fehlt.")
        engine = create_engine(url, module=database.sqlcipher3, poolclass=NullPool, future=True)
        key = database.settings.db_key or ""

        @event.listens_for(engine, "connect", insert=True)
        def _key(dbapi_connection, _record):
            database.apply_sqlcipher_key(dbapi_connection, key)
    else:
        engine = create_engine(url, poolclass=NullPool, future=True)
    return engine


class _HeldSource:
    """Eine Quellverbindung mit Schreibsperre fuer den ganzen Lauf."""

    def __init__(self, source: Engine):
        if source.dialect.name != "sqlite":
            raise MigrationRefused("Quelle ist keine SQLite-/SQLCipher-Datenbank.")
        self.conn = source.connect().execution_options(isolation_level="AUTOCOMMIT")
        try:
            self.conn.exec_driver_sql(f"PRAGMA busy_timeout = {SOURCE_LOCK_WAIT_MS}")
            self.conn.exec_driver_sql("BEGIN IMMEDIATE")
        except OperationalError as exc:
            self.conn.close()
            raise MigrationRefused(SOURCE_IN_USE) from exc
        self.data_version = self._data_version()

    def _data_version(self) -> int:
        return int(self.conn.exec_driver_sql("PRAGMA data_version").scalar() or 0)

    def assert_unchanged(self) -> None:
        if self._data_version() != self.data_version:
            raise MigrationRefused("Die Quelle hat sich waehrend der Uebernahme veraendert -- Abbruch.")

    def close(self) -> None:
        try:
            self.conn.exec_driver_sql("ROLLBACK")
        except OperationalError:
            pass
        finally:
            self.conn.close()


@dataclass
class MigrationReport:
    dry_run: bool
    tables: dict[str, int] = field(default_factory=dict)
    skipped_empty_or_absent: list[str] = field(default_factory=list)
    legacy_not_migrated: dict[str, int] = field(default_factory=dict)
    audit_chain_ok: bool | None = None
    audit_chain_checked: int = 0

    def as_dict(self) -> dict:
        return {
            "dry_run": self.dry_run, "rows_total": sum(self.tables.values()), "tables": self.tables,
            "skipped_empty_or_absent": self.skipped_empty_or_absent,
            "legacy_not_migrated": self.legacy_not_migrated,
            "audit_chain_ok": self.audit_chain_ok, "audit_chain_checked": self.audit_chain_checked,
        }


def _qi(name: str) -> str:
    if not name.replace("_", "").isalnum():
        raise MigrationRefused(f"Ungueltiger Bezeichner: {name!r}")
    return f'"{name}"'


def _alembic_head() -> str:
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    cfg = Config(str(BACKEND_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    heads = ScriptDirectory.from_config(cfg).get_heads()
    if len(heads) != 1:
        raise MigrationRefused(f"Alembic hat {len(heads)} Koepfe; erwartet genau einen.")
    return heads[0]


def _check_target(target: Engine) -> None:
    if not target.dialect.name.startswith("postgresql"):
        raise MigrationRefused("Ziel ist keine PostgreSQL-Datenbank.")
    with target.connect() as conn:
        tables = set(inspect(conn).get_table_names())
        if "alembic_version" not in tables:
            raise MigrationRefused("Ziel ist nicht eingerichtet (alembic_version fehlt): zuerst database.init_db als Owner.")
        version = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
        if version != _alembic_head():
            raise MigrationRefused(f"Ziel steht auf Alembic {version!r}, dieser Code auf {_alembic_head()!r}.")
        conn.execute(text("SELECT set_config('app.rls_bypass', 'on', false)"))
        for table in BUSINESS_GUARD_TABLES:
            if table in tables and conn.execute(text(f"SELECT count(*) FROM {_qi(table)}")).scalar():
                raise MigrationRefused(f"Ziel enthaelt bereits Fachdaten ({table}); keine Uebernahme in einen Bestand.")


def _plan(conn, meta: MetaData) -> tuple[list, MigrationReport]:
    src_inspect = inspect(conn)
    src_tables = set(src_inspect.get_table_names())
    report = MigrationReport(dry_run=False)
    # gehaltene Quellverbindung (C-H221-01): Planung im selben Stand wie die Kopie
    for name in sorted(src_tables - SKIP_TABLES):
        count = conn.execute(text(f"SELECT count(*) FROM {_qi(name)}")).scalar()
        if name in LEGACY_UNUSED_TABLES and name not in meta.tables:
            report.legacy_not_migrated[name] = int(count or 0)
            continue
        if count and name not in meta.tables:
            raise MigrationRefused(f"Quelltabelle {name} ({count} Zeilen) fehlt im Ziel -- Abbruch statt Datenverlust.")
        if not count:
            continue
        target_cols = {c.name for c in meta.tables[name].columns}
        for col in src_inspect.get_columns(name):
            if col["name"] in target_cols:
                continue
            filled = conn.execute(text(
                f"SELECT count(*) FROM {_qi(name)} WHERE {_qi(col['name'])} IS NOT NULL")).scalar()
            if filled:
                raise MigrationRefused(
                    f"Spalte {name}.{col['name']} ({filled} Werte) fehlt im Ziel -- Abbruch statt Datenverlust.")
    ordered = [meta.tables[n] for n in ROOT_TABLES if n in meta.tables]
    ordered += [t for t in meta.sorted_tables if t.name not in ROOT_TABLES and t.name not in SKIP_TABLES]
    report.skipped_empty_or_absent = sorted(t.name for t in ordered if t.name not in src_tables)
    return ordered, report


def _bool_columns(table) -> set[str]:
    names = set()
    for col in table.columns:
        try:
            if col.type.python_type is bool:
                names.add(col.name)
        except NotImplementedError:
            pass
    return names


def _import_all_models() -> None:
    """Alle ORM-Modelle registrieren (die Audit-Pruefung nutzt Beziehungen
    zwischen Modellen; als eigenstaendiger Prozess sind sonst nicht alle geladen)."""
    import importlib
    import pkgutil

    import models

    for module in pkgutil.iter_modules(models.__path__):
        importlib.import_module(f"models.{module.name}")


def migrate(source: Engine, target: Engine, *, dry_run: bool = False, _between_tables=None) -> MigrationReport:
    """``_between_tables``: nur fuer Tests (Schreibversuch zwischen zwei Tabellen)."""
    _import_all_models()
    _check_target(target)
    meta = MetaData()
    meta.reflect(bind=target)
    held = _HeldSource(source)
    try:
        return _migrate_held(held, target, meta, dry_run=dry_run, between_tables=_between_tables)
    finally:
        held.close()


def _migrate_held(held: _HeldSource, target: Engine, meta: MetaData, *, dry_run: bool, between_tables) -> MigrationReport:
    ordered, report = _plan(held.conn, meta)
    report.dry_run = dry_run
    src_inspect = inspect(held.conn)
    src_tables = set(src_inspect.get_table_names())
    names = [t.name for t in ordered]
    from models.snapshots import bulk_replication_scope

    conn = target.connect()
    trans = conn.begin()
    scope = bulk_replication_scope()
    scope.__enter__()
    try:
        conn.execute(text("SELECT set_config('app.rls_bypass', 'on', true)"))
        for name in names:
            conn.execute(text(f"ALTER TABLE {_qi(name)} DISABLE TRIGGER USER"))
        conn.execute(text("TRUNCATE " + ", ".join(_qi(n) for n in names) + " CASCADE"))
        for table in ordered:
            if table.name not in src_tables:
                continue
            src_cols = {c["name"] for c in src_inspect.get_columns(table.name)}
            cols = [c for c in table.columns if c.name in src_cols]
            rows = held.conn.execute(text(
                f"SELECT {', '.join(_qi(c.name) for c in cols)} FROM {_qi(table.name)}")).all()
            if between_tables is not None and rows:
                between_tables(table.name)
            if rows:
                bools = _bool_columns(table)
                conn.execute(table.insert(), [
                    {c.name: (bool(v) if v is not None and c.name in bools else v) for c, v in zip(cols, row)}
                    for row in rows
                ])
            report.tables[table.name] = len(rows)
        # H-226 B5f (AC-66): Quellen ohne tenant_id-Spalte bzw. ohne
        # Rueckfuellung (zuletzt mit aelterer Version gestartet) -- Mandant aus
        # dem Eltern-Datensatz, Eltern vor Kindern; ohne Eltern bleibt NULL.
        from core.mandate_evidence_tenant_boundary import PG002_TABLES, pg002_backfill_sql
        for name in PG002_TABLES:
            if name in names:
                conn.execute(text(pg002_backfill_sql(name)))
        for name in names:
            conn.execute(text(f"ALTER TABLE {_qi(name)} ENABLE TRIGGER USER"))
        for table in ordered:
            for col in table.columns:
                if not col.primary_key:
                    continue
                seq = conn.execute(text("SELECT pg_get_serial_sequence(:t, :c)"),
                                   {"t": table.name, "c": col.name}).scalar()
                if seq:
                    conn.execute(text(
                        f"SELECT setval(:s, COALESCE((SELECT MAX({_qi(col.name)}) FROM {_qi(table.name)}), 0) + 1, false)"),
                        {"s": seq})
        for table_name, expected in report.tables.items():
            actual = conn.execute(text(f"SELECT count(*) FROM {_qi(table_name)}")).scalar()
            if actual != expected:
                raise MigrationRefused(f"Zeilenzahl {table_name}: Quelle {expected}, Ziel {actual}.")
        _verify_audit_chain(conn, report)
        held.assert_unchanged()
        if dry_run:
            trans.rollback()
        else:
            trans.commit()
    except Exception:
        if trans.is_active:
            trans.rollback()
        raise
    finally:
        scope.__exit__(None, None, None)
        conn.close()
    return report


def _verify_audit_chain(conn, report: MigrationReport) -> None:
    from sqlalchemy.orm import Session

    from services.audit import verify_audit_chain

    with Session(bind=conn) as session:
        result = verify_audit_chain(session)
    report.audit_chain_ok = bool(result.get("ok"))
    report.audit_chain_checked = int(result.get("checked") or 0)
    if not report.audit_chain_ok:
        raise MigrationRefused(f"Audit-Kette im Ziel nicht intakt: {result.get('errors')}")


TARGET_SECRET_IN_ARGV = (
    "TARGET_SECRET_IN_ARGV: --target darf kein Passwort enthalten (Prozessliste/Shell-Historie). "
    "--target-env NAME verwenden oder das Passwort ueber PGPASSFILE/PGSERVICEFILE bereitstellen."
)


def resolve_target_url(target: str | None, target_env: str | None) -> str:
    """Ziel-URL ohne Geheimnis in argv; Fehlermeldungen enthalten die URL nie."""
    import os

    if target_env:
        raw = os.environ.get(target_env, "").strip()
        if not raw:
            raise MigrationRefused(f"TARGET_ENV_MISSING: Umgebungsvariable {target_env} ist leer oder nicht gesetzt.")
    else:
        raw = str(target or "").strip()
    try:
        target_url = make_url(raw)
    except ArgumentError:
        raise MigrationRefused("TARGET_URL_INVALID: Ziel ist keine gueltige Datenbank-URL.") from None
    if not target_env and target_url.password:
        raise MigrationRefused(TARGET_SECRET_IN_ARGV)
    if not target_url.get_backend_name().startswith("postgresql"):
        raise MigrationRefused("TARGET_NOT_POSTGRES: Ziel muss PostgreSQL sein.")
    return raw


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--source", help="SQLite-/SQLCipher-Datei der bisherigen Installation")
    group.add_argument("--source-url", help="statt --source: sqlite:///<Datei> (ohne Schluessel; DB_KEY/DB_KEY_FILE)")
    target_group = parser.add_mutually_exclusive_group(required=True)
    target_group.add_argument("--target-env", help="Name der Umgebungsvariable mit der Owner-URL (empfohlen)")
    target_group.add_argument("--target", help="Owner-URL OHNE Passwort (Passwort via PGPASSFILE/PGSERVICEFILE)")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    try:
        target_url = resolve_target_url(args.target, args.target_env)
        path = resolve_source_file(args.source, args.source_url)
        refuse_source_in_use(path)
    except MigrationRefused as exc:
        print(f"ABGELEHNT: {exc}", file=sys.stderr)
        return 2 if str(exc).startswith("Quelle fehlt") else 1
    source = source_engine(path)
    target = create_engine(target_url, future=True, hide_parameters=True)
    try:
        report = migrate(source, target, dry_run=args.dry_run)
    except MigrationRefused as exc:
        print(f"ABGELEHNT: {exc}", file=sys.stderr)
        return 1
    finally:
        source.dispose()
        target.dispose()
    print(json.dumps(report.as_dict(), indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
