"""Betreiber-CLI: PostgreSQL-Rollenmatrix fuer das Serverprofil (H-226 B1b).

Erzeugt idempotentes, pruefbares SQL fuer eine Ares-Installation in einem
Schema. Niemand meldet sich als Tabellen-Owner an:

==================  =====  ====================================================
Rolle               Login  Rechte
==================  =====  ====================================================
``<p>_owner``       nein   besitzt Schema und alle Objekte
``<p>_migrator``    ja     Mitglied von owner; Verbindung mit
                           ``options=-c role=<p>_owner`` (einziger DDL-Pfad)
``<p>_app``         ja     Web: SELECT/INSERT/UPDATE/DELETE, Sequenzen; kein DDL
``<p>_worker``      ja     Worker: wie app (getrennt fuer Audit/Policy)
``<p>_readonly``    ja     SELECT ohne Zugangsgeheimnis-/Schluesseltabellen;
                           Tenant-Tabellen weiter unter FORCE RLS
``<p>_audit_export``ja     SELECT nur auf der Fachauditkette
==================  =====  ====================================================

Alle Rollen: NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION.
``PUBLIC`` verliert jedes Recht am Schema. Passwoerter bzw. Zertifikats-
authentisierung setzt das Institut ausserhalb dieses Skripts (nie in Argumenten).

Zwei Phasen:

* ``roles``  -- vor dem Migrator: Rollen, Schema, Default-Privileges;
* ``grants`` -- nach dem Migrator: Rechte auf bestehende Objekte und die
  Auditkette (idempotent, nach jedem Release erneut ausfuehrbar).

Standard ist Ausgabe des SQL (zur Pruefung durch die DBA). ``--apply`` fuehrt
es ueber die Verbindung aus der Umgebungsvariable ``--admin-env`` aus.

    python scripts/provision_postgres_roles.py --schema ares --prefix ares --phase roles
    python scripts/provision_postgres_roles.py --schema ares --prefix ares --phase grants \\
        --apply --admin-env ARES_DBA_URL
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from dataclasses import dataclass

_IDENT = re.compile(r"[a-z][a-z0-9_]{0,40}")
ROLE_SUFFIXES = ("owner", "migrator", "app", "worker", "readonly", "audit_export")
LOGIN_SUFFIXES = frozenset({"migrator", "app", "worker", "readonly", "audit_export"})
WRITE_SUFFIXES = ("app", "worker")
AUDIT_TABLES = ("audit_log", "audit_chain_verification_status", "audit_log_sequence_counter")
# Zugangsgeheimnisse und Schluesselmaterial: Passwort-/TOTP-/Token-Hashes,
# verpackte Daten-Schluessel. Support (readonly) liest diese Tabellen nie.
READONLY_DENIED_TABLES = (
    "users", "refresh_tokens", "client_pii_keys", "login_attempts", "login_lockouts", "tenants",
)
ROLE_FLAGS = "NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION"


class ProvisioningRefused(ValueError):
    """Ungueltige Eingabe; es wird kein SQL erzeugt."""


@dataclass(frozen=True)
class RoleNames:
    owner: str
    migrator: str
    app: str
    worker: str
    readonly: str
    audit_export: str

    @classmethod
    def from_prefix(cls, prefix: str) -> "RoleNames":
        _require_ident(prefix, "prefix")
        return cls(**{suffix: f"{prefix}_{suffix}" for suffix in ROLE_SUFFIXES})

    def all(self) -> tuple[str, ...]:
        return tuple(getattr(self, suffix) for suffix in ROLE_SUFFIXES)


def _require_ident(value: str, what: str) -> str:
    if not _IDENT.fullmatch(value or ""):
        raise ProvisioningRefused(f"ROLE_PROVISIONING_INVALID_NAME: {what} muss [a-z][a-z0-9_]* sein.")
    return value


def _q(identifier: str) -> str:
    return f'"{identifier}"'


def roles_phase_sql(schema: str, names: RoleNames) -> list[str]:
    """Rollen, Schema-Besitz und Default-Privileges (vor dem Migrator)."""
    _require_ident(schema, "schema")
    sql: list[str] = []
    for suffix in ROLE_SUFFIXES:
        role = getattr(names, suffix)
        login = "LOGIN" if suffix in LOGIN_SUFFIXES else "NOLOGIN"
        sql.append(
            "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = "
            f"'{role}') THEN CREATE ROLE {_q(role)} {login}; END IF; END $$"
        )
        sql.append(f"ALTER ROLE {_q(role)} {login} {ROLE_FLAGS}")
    owner = _q(names.owner)
    sql += [
        f"GRANT {owner} TO {_q(names.migrator)}",
        f"CREATE SCHEMA IF NOT EXISTS {_q(schema)} AUTHORIZATION {owner}",
        f"ALTER SCHEMA {_q(schema)} OWNER TO {owner}",
        f"REVOKE ALL ON SCHEMA {_q(schema)} FROM PUBLIC",
        f"GRANT USAGE ON SCHEMA {_q(schema)} TO "
        + ", ".join(_q(getattr(names, s)) for s in ("app", "worker", "readonly", "audit_export")),
    ]
    writers = ", ".join(_q(getattr(names, s)) for s in WRITE_SUFFIXES)
    defaults = f"ALTER DEFAULT PRIVILEGES FOR ROLE {owner} IN SCHEMA {_q(schema)}"
    sql += [
        f"{defaults} REVOKE ALL ON TABLES FROM PUBLIC",
        f"{defaults} REVOKE ALL ON SEQUENCES FROM PUBLIC",
        f"{defaults} REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC",
        f"{defaults} GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {writers}",
        f"{defaults} GRANT USAGE, SELECT ON SEQUENCES TO {writers}",
        f"{defaults} GRANT EXECUTE ON FUNCTIONS TO {writers}",
        f"{defaults} GRANT SELECT ON TABLES TO {_q(names.readonly)}",
    ]
    return sql


def grants_phase_sql(schema: str, names: RoleNames, existing_tables: set[str]) -> list[str]:
    """Rechte auf bereits angelegte Objekte (nach dem Migrator, idempotent)."""
    _require_ident(schema, "schema")
    s = _q(schema)
    writers = ", ".join(_q(getattr(names, x)) for x in WRITE_SUFFIXES)
    sql = [
        f"REVOKE ALL ON ALL TABLES IN SCHEMA {s} FROM PUBLIC",
        f"REVOKE ALL ON ALL SEQUENCES IN SCHEMA {s} FROM PUBLIC",
        f"REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA {s} FROM PUBLIC",
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {s} TO {writers}",
        f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA {s} TO {writers}",
        f"GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA {s} TO {writers}",
        f"GRANT SELECT ON ALL TABLES IN SCHEMA {s} TO {_q(names.readonly)}",
    ]
    for table in READONLY_DENIED_TABLES:
        if table in existing_tables:
            sql.append(f"REVOKE ALL ON {s}.{_q(table)} FROM {_q(names.readonly)}")
    for table in AUDIT_TABLES:
        if table in existing_tables:
            sql.append(f"GRANT SELECT ON {s}.{_q(table)} TO {_q(names.audit_export)}")
    return sql


def _existing_tables(conn, schema: str) -> set[str]:
    from sqlalchemy import text

    rows = conn.execute(
        text("SELECT tablename FROM pg_tables WHERE schemaname = :s"), {"s": schema}
    ).scalars()
    return set(rows)


def apply(admin_url: str, schema: str, names: RoleNames, phase: str) -> int:
    from sqlalchemy import create_engine, text

    engine = create_engine(admin_url, future=True, hide_parameters=True)
    try:
        with engine.begin() as conn:
            if phase == "roles":
                statements = roles_phase_sql(schema, names)
            else:
                statements = grants_phase_sql(schema, names, _existing_tables(conn, schema))
            for statement in statements:
                conn.execute(text(statement))
        return len(statements)
    finally:
        engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--schema", required=True)
    parser.add_argument("--prefix", required=True)
    parser.add_argument("--phase", choices=("roles", "grants"), required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--admin-env", help="Umgebungsvariable mit der DBA-Verbindung (nur mit --apply)")
    args = parser.parse_args(argv)
    try:
        names = RoleNames.from_prefix(args.prefix)
        _require_ident(args.schema, "schema")
    except ProvisioningRefused as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if not args.apply:
        if args.phase == "roles":
            statements = roles_phase_sql(args.schema, names)
        else:
            statements = grants_phase_sql(args.schema, names, set(AUDIT_TABLES) | set(READONLY_DENIED_TABLES))
        print(";\n".join(statements) + ";")
        return 0
    admin_url = os.environ.get(args.admin_env or "", "")
    if not admin_url:
        print("ROLE_PROVISIONING_ADMIN_ENV_MISSING: --admin-env nennt keine gesetzte Variable.", file=sys.stderr)
        return 2
    count = apply(admin_url, args.schema, names, args.phase)
    print(f"{args.phase}: {count} Anweisungen ausgefuehrt")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
