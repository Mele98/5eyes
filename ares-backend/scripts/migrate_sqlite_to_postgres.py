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

``--dry-run`` fuehrt alles aus und rollt am Ende zurueck (Bericht ohne Wirkung).
Die Kundendaten-Verschluesselung (pii-sealed, DEK pro Mandant) wird byte-genau
kopiert; der Server braucht danach dieselbe Master-KEK wie die Quelle.

Aufruf (Owner-URL, nie die App-Rolle):
    python scripts/migrate_sqlite_to_postgres.py --source C:/pfad/ares.db \\
        --target "postgresql+psycopg://owner:...@host/db" [--dry-run]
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

from sqlalchemy import MetaData, create_engine, inspect, text  # noqa: E402
from sqlalchemy.engine import Engine  # noqa: E402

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


def _plan(source: Engine, meta: MetaData) -> tuple[list, MigrationReport]:
    src_inspect = inspect(source)
    src_tables = set(src_inspect.get_table_names())
    report = MigrationReport(dry_run=False)
    with source.connect() as conn:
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


def migrate(source: Engine, target: Engine, *, dry_run: bool = False) -> MigrationReport:
    _import_all_models()
    _check_target(target)
    meta = MetaData()
    meta.reflect(bind=target)
    ordered, report = _plan(source, meta)
    report.dry_run = dry_run
    src_inspect = inspect(source)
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
            with source.connect() as s:
                rows = s.execute(text(
                    f"SELECT {', '.join(_qi(c.name) for c in cols)} FROM {_qi(table.name)}")).all()
            if rows:
                bools = _bool_columns(table)
                conn.execute(table.insert(), [
                    {c.name: (bool(v) if v is not None and c.name in bools else v) for c, v in zip(cols, row)}
                    for row in rows
                ])
            report.tables[table.name] = len(rows)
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source", required=True, help="SQLite-Datei der bisherigen Installation")
    parser.add_argument("--source-url", help="statt --source: SQLAlchemy-URL (z. B. SQLCipher)")
    parser.add_argument("--target", required=True, help="PostgreSQL-URL der Owner-Rolle")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    source_url = args.source_url or f"sqlite:///{Path(args.source).resolve().as_posix()}"
    if not args.source_url and not Path(args.source).is_file():
        print(f"Quelle fehlt: {args.source}", file=sys.stderr)
        return 2
    wal = Path(f"{args.source}-wal")
    if not args.source_url and wal.is_file() and wal.stat().st_size > 0:
        # Eine laufende Ares-Installation schreibt noch in die Quelle; die
        # Uebernahme bekaeme keinen festen Stand. Ares zuerst beenden.
        print("ABGELEHNT: Die Quelle wird noch verwendet (SQLite-WAL nicht leer). Ares zuerst beenden.",
              file=sys.stderr)
        return 1
    source = create_engine(source_url, future=True)
    target = create_engine(args.target, future=True)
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
