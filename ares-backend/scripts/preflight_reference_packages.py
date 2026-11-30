"""Rein lesender Preflight vor dem Upgrade auf e5f1a3c7d9b2 (H-212, Betriebsauflage).

Die Folgerevision ``e5f1a3c7d9b2`` legt die Zustandsregel der Referenzpakete an
(PostgreSQL: CHECK, der auch bestehende Zeilen prueft; SQLite: Trigger fuer neue
Schreibvorgaenge). Inkonsistenter Altbestand blockiert das PostgreSQL-Upgrade
bewusst (fail-closed). Dieser Bericht listet VOR dem Upgrade alle Zeilen, die
die Regel verletzen -- mit Zeilen-ID, Paket, Version und Status.

Er schreibt nie: SQLite wird schreibgeschuetzt geoeffnet (``mode=ro``),
PostgreSQL in einer ``READ ONLY``-Transaktion, die zurueckgerollt wird. Eine
automatische Korrektur gibt es nicht; der manuelle, freizugebende Weg steht in
``docs/REFERENZPAKETE_UPGRADE_PREFLIGHT.md``.

Aufruf (vom Verzeichnis ``ares-backend`` aus):
    python scripts/preflight_reference_packages.py --sqlite PFAD/zur/ares.db
    python scripts/preflight_reference_packages.py --postgres-url URL [--schema NAME]

Exit-Code: 0 = keine Verletzung, 2 = Verletzungen gefunden (Upgrade erst nach
freigegebener Bereinigung), 3 = Tabelle fehlt (nichts zu pruefen).

Die Zustandsregel wird textgleich aus ``database.py`` gelesen (ohne Import, also
ohne Datenbank-/Konfigurationsseiteneffekte).
"""
from __future__ import annotations

import argparse
import ast
import sqlite3
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
COLUMNS = ("id", "package_id", "package_version", "status")


def state_check_sql() -> str:
    tree = ast.parse((BACKEND / "database.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "REFERENCE_PACKAGE_STATE_CHECK" for t in node.targets
        ):
            value = ast.literal_eval(node.value)
            if isinstance(value, str) and value.strip():
                return value
    raise SystemExit("REFERENCE_PACKAGE_STATE_CHECK nicht in database.py gefunden")


def violation_query(table: str = "reference_packages") -> str:
    return (f"SELECT {', '.join(COLUMNS)} FROM {table} "
            f"WHERE NOT ({state_check_sql()}) ORDER BY package_id, package_version, id")


def _sqlite(path: str) -> list[tuple] | None:
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    with sqlite3.connect(uri, uri=True) as conn:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='reference_packages'").fetchone()
        if not exists:
            return None
        return [tuple(row) for row in conn.execute(violation_query())]


def _postgres(url: str, schema: str | None) -> list[tuple] | None:
    from sqlalchemy import create_engine, text

    engine = create_engine(url, future=True)
    try:
        with engine.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            if schema:
                conn.execute(text("SELECT set_config('search_path', :s, true)"), {"s": schema})
            exists = conn.execute(text("SELECT to_regclass('reference_packages')")).scalar()
            if exists is None:
                conn.rollback()
                return None
            rows = [tuple(row) for row in conn.execute(text(violation_query()))]
            conn.rollback()
            return rows
    finally:
        engine.dispose()


def report(rows: list[tuple] | None) -> int:
    if rows is None:
        print("Preflight Referenzpakete: Tabelle reference_packages fehlt -- nichts zu pruefen.")
        return 3
    if not rows:
        print("Preflight Referenzpakete: keine Zeile verletzt die Zustandsregel. Upgrade moeglich.")
        return 0
    print(f"Preflight Referenzpakete: {len(rows)} Zeile(n) verletzen die Zustandsregel.")
    print("Das Upgrade auf e5f1a3c7d9b2 bricht auf PostgreSQL ab, bis diese Zeilen ueber den")
    print("freigegebenen manuellen Weg behandelt sind (docs/REFERENZPAKETE_UPGRADE_PREFLIGHT.md).")
    print("\t".join(COLUMNS))
    for row in rows:
        print("\t".join("" if v is None else str(v) for v in row))
    return 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Rein lesender Preflight der Referenzpakete (e5f1a3c7d9b2).")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--sqlite", help="Pfad zur SQLite-Datenbank (wird schreibgeschuetzt geoeffnet)")
    group.add_argument("--postgres-url", help="SQLAlchemy-URL der PostgreSQL-Datenbank (Eigentuemer-/Migrationsrolle)")
    parser.add_argument("--schema", help="PostgreSQL-Schema (search_path), optional")
    args = parser.parse_args(argv)
    rows = _sqlite(args.sqlite) if args.sqlite else _postgres(args.postgres_url, args.schema)
    return report(rows)


if __name__ == "__main__":
    sys.exit(main())
