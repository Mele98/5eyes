"""PostgreSQL row-level-security setup for tenant-owned tables."""
from __future__ import annotations

import importlib
import pkgutil
import re
from collections.abc import Iterable
from typing import NamedTuple

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from database import Base
from services.tenant_context import BYPASS_GUC, TENANT_GUC, register_global_reference_tables


_IDENTIFIER_RE = re.compile(r"^[a-z][a-z0-9_]*$")


def import_tenant_models() -> None:
    """Import every ORM module so Base.metadata knows all tenant-owned tables.

    RLS-CI-guard hardening (2026-08-17): this used to be a hand-maintained
    list of ``import models.X`` statements. A prior security audit flagged it
    as fragile -- a future model file with a ``tenant_id`` column that
    nobody remembered to add to this list would be invisible to
    ``Base.metadata`` and therefore to ``tenant_scoped_table_names()`` /
    ``ensure_postgres_rls_policies()``, silently shipping without an RLS
    policy. The check would still "pass" because it only ever verified the
    tables already on the list, never "every table that should be on it".

    Fix: walk the ``models`` package directory at runtime via ``pkgutil`` and
    import every submodule found there. Any new ``models/*.py`` file is
    picked up automatically on the next run -- there is no list left to
    forget to update. See ``tests/test_rls_dynamic_table_coverage_guard.py``
    for the unit test proving this (and the live-Postgres integration test
    that asserts every discovered table actually has a ``pg_policies`` row).
    """

    import models as _models_pkg

    for module_info in pkgutil.iter_modules(_models_pkg.__path__, prefix=f"{_models_pkg.__name__}."):
        importlib.import_module(module_info.name)


def tenant_scoped_table_names() -> tuple[str, ...]:
    """Return all mapped tables that physically carry a tenant_id column."""

    import_tenant_models()
    names = [
        table.name
        for table in Base.metadata.sorted_tables
        if "tenant_id" in table.c
    ]
    return tuple(sorted(names))


def quote_identifier(identifier: str) -> str:
    if not _IDENTIFIER_RE.match(identifier):
        raise ValueError(f"Ungueltiger SQL-Identifier: {identifier!r}")
    return f'"{identifier}"'


# Globale Referenzdaten (RLS-GLOBAL-REFERENCE-ROWS, 2026-10-24).
#
# In diesen Tabellen bedeutet ``tenant_id IS NULL`` "fuer alle Mandanten
# gueltig" (globales Produktuniversum, freigegebene globale CMA inkl. der
# CH-Zeile, die ``services/jurisdiction/resolve.py`` ausdruecklich mit
# ``tenant_id IS NULL`` sucht, globale Eignungsregelwerke und -regeln). Das
# einheitliche Praedikat ``tenant_id::text = <tenant>`` liess diese Zeilen
# fuer jede Tenant-Session verschwinden (NULL = 'x' ist nie wahr).
#
# Soll: lesen duerfen alle Sessions die globalen Zeilen, schreiben darf sie
# nur der explizite Operator-Bypass. Deshalb hier getrennte Policies je
# Kommando: SELECT laesst zusaetzlich ``tenant_id IS NULL`` zu, INSERT/
# UPDATE/DELETE nur den eigenen Tenant (oder Bypass).
#
# NIE eine Tabelle mit Kunden-, Benutzer- oder Audit-Daten hier eintragen:
# dort sind NULL-Zeilen Altbestand oder System-Eintraege, keine geteilten
# Referenzdaten. ``protocol_bausteine`` bleibt bewusst strikt (der
# Strict-Modus zeigt globale Bausteine auch in der App nicht an).
GLOBAL_REFERENCE_TABLES: frozenset[str] = frozenset({
    "capital_market_assumptions",
    "product_eligibility_rule_sets",
    "product_eligibility_rules",
    # C-COMP-02: tenant_id NULL = freigegebener Nachweis fuer den globalen
    # Muster-/Referenzkatalog; Tenant-Nachweise bleiben schreibisoliert.
    "product_evidence_items",
    # AUDIT-2026-11 T1: Nachhaltigkeitsnachweise -- tenant_id NULL = Plattform-
    # Nachweis eines globalen Katalogfonds (Migration d7f3b1a9c5e2).
    "product_sustainability_attributes",
    "products",
})

STRICT_POLICY_NAME = "tenant_isolation"
REFERENCE_POLICY_NAMES: tuple[str, ...] = (
    "tenant_reference_select",
    "tenant_reference_insert",
    "tenant_reference_update",
    "tenant_reference_delete",
)


# H-226 B5d (AC-65): Die Sitzungsvariablen ``app.tenant_id``/``app.rls_bypass``
# kann jede angemeldete Rolle selbst setzen. Wirksam werden sie nur fuer
# Mitglieder der Vertrauensrolle der Ares-Prozesse (``<p>_runtime``,
# scripts/provision_postgres_roles.py): jede Policy verlangt zusaetzlich
# ``ares_rls_session_trusted()``. Eine andere Rolle sieht und schreibt unter
# RLS nichts, egal welche Variablen sie setzt.
#
# * Die Funktion gehoert dem Tabellen-Owner, ist SECURITY INVOKER, prueft
#   ``pg_catalog.pg_has_role(current_user, <rolle>, 'MEMBER')`` und hat einen
#   festen ``search_path`` (eine Sitzung kann ``pg_has_role`` nicht ueber
#   ihren eigenen Suchpfad ersetzen).
# * ``(SELECT ...)`` macht daraus einen InitPlan: einmal je Abfrage, nicht je
#   Zeile. Policies speichern die Funktion als OID; der Name wird nur beim
#   Anlegen durch den Owner aufgeloest.
# * Ungebunden (``SELECT true``) bleibt sie nur ausserhalb des Serverprofils
#   (Desktop/Entwicklung); im Serverprofil bindet der Migrator sie an
#   ``DB_RLS_TRUST_ROLE`` und Web/Worker starten nur mit exakt dieser Bindung.
TRUST_FUNCTION = "ares_rls_session_trusted"
TRUST_ROLE_RE = re.compile(r"^[a-z][a-z0-9_]{0,62}$")
_TRUST_EXPR = f"(SELECT {TRUST_FUNCTION}())"


class PostgresRlsTrustError(RuntimeError):
    """H-226 B5d: Vertrauensrolle der RLS-Sitzungsvariablen fehlt, ist nicht
    gewaehrt oder die Funktion ist nicht exakt gebunden. Fail-closed."""

    def __init__(self, reason_code: str, detail: str) -> None:
        super().__init__(f"{reason_code}: {detail}")
        self.reason_code = reason_code


def trust_function_body(role: str | None) -> str:
    """Funktionskoerper; ``None`` = ungebunden (nur ausserhalb des Serverprofils)."""
    if role is None:
        return " SELECT true "
    if not TRUST_ROLE_RE.match(role):
        raise PostgresRlsTrustError("RLS_TRUST_ROLE_INVALID", "DB_RLS_TRUST_ROLE muss [a-z][a-z0-9_]* sein.")
    return f" SELECT pg_catalog.pg_has_role(current_user, '{role}', 'MEMBER') "


def trust_function_sql(role: str | None) -> str:
    return (
        f"CREATE OR REPLACE FUNCTION {TRUST_FUNCTION}() RETURNS boolean LANGUAGE sql STABLE "
        f"SECURITY INVOKER SET search_path = pg_catalog, pg_temp AS ${TRUST_FUNCTION}${trust_function_body(role)}"
        f"${TRUST_FUNCTION}$"
    )


_TRUST_STATE_SQL = text(
    "SELECT p.prosrc, p.prosecdef, p.provolatile, p.proconfig::text, "
    "p.proowner = n.nspowner AS owner_ok "
    "FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
    "WHERE p.proname = :f AND n.nspname = current_schema() AND p.pronargs = 0"
)


def _trust_state(conn: Connection):
    return conn.execute(_TRUST_STATE_SQL, {"f": TRUST_FUNCTION}).first()


def _configured_trust_role() -> str | None:
    role = getattr(_settings(), "db_rls_trust_role", None)
    return str(role) if role else None


def ensure_trust_function(conn: Connection) -> str | None:
    """Owner-Pfad (Migrator/init_db): legt die Funktion an bzw. bindet sie an
    die konfigurierte Rolle. Prueft vorher, dass die Rolle existiert und die
    wirksame Rolle selbst Mitglied ist (sonst sperrte sich der Migrator fuer
    seine eigenen Bypass-Schritte aus). Ohne Konfiguration bleibt eine
    bestehende Bindung unveraendert; nur eine fehlende Funktion wird
    ungebunden angelegt. Rueckgabe: gebundene Rolle oder ``None``."""
    role = _configured_trust_role()
    if role is None:
        if _trust_state(conn) is None:
            conn.execute(text(trust_function_sql(None)))
        return None
    preflight_trust_role(conn, role)
    conn.execute(text(trust_function_sql(role)))
    return role


def preflight_trust_role(conn: Connection, role: str) -> None:
    """Rolle existiert und die wirksame Rolle ist Mitglied. Der Migrator ruft
    das vor Alembic auf (``run_migrator``), damit ein fehlender Rollenschritt
    vor jeder Aenderung sperrt."""
    trust_function_body(role)  # Namenspruefung vor jedem SQL
    exists = conn.execute(text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": role}).scalar()
    if not exists:
        raise PostgresRlsTrustError("RLS_TRUST_ROLE_MISSING",
                                    "Die Vertrauensrolle (DB_RLS_TRUST_ROLE) existiert nicht; "
                                    "scripts/provision_postgres_roles.py --phase roles ausfuehren.")
    member = conn.execute(text("SELECT pg_has_role(current_user, :r, 'MEMBER')"), {"r": role}).scalar()
    if not member:
        raise PostgresRlsTrustError("RLS_TRUST_ROLE_NOT_GRANTED",
                                    "Die wirksame Rolle des Migrators ist nicht Mitglied der Vertrauensrolle.")


def preflight_configured_trust_role(engine: Engine) -> None:
    """Migrator-Vorpruefung (nur PostgreSQL mit konfigurierter Rolle)."""
    role = _configured_trust_role()
    if role is None or not _is_postgres(engine):
        return
    with engine.connect() as conn:
        preflight_trust_role(conn, role)


def verify_trust_function(conn: Connection, role: str) -> None:
    """Web/Worker im Serverprofil: Funktion exakt an ``role`` gebunden (Koerper,
    SECURITY INVOKER, STABLE, fester Suchpfad, Owner = Schema-Owner) und die
    eigene Rolle ist Mitglied. Jede Abweichung sperrt den Start."""
    state = _trust_state(conn)
    expected = (trust_function_body(role), False, "s", "{\"search_path=pg_catalog, pg_temp\"}", True)
    if state is None or tuple(state) != expected:
        raise PostgresRlsTrustError("SERVER_RLS_TRUST_UNBOUND",
                                    "Die RLS-Vertrauensfunktion ist nicht an DB_RLS_TRUST_ROLE gebunden; "
                                    "Migrator mit derselben Konfiguration ausfuehren.")
    member = conn.execute(text("SELECT pg_has_role(current_user, :r, 'MEMBER')"), {"r": role}).scalar()
    if not member:
        raise PostgresRlsTrustError("SERVER_RLS_TRUST_NOT_GRANTED",
                                    "Die Datenbankrolle dieses Prozesses ist nicht Mitglied der "
                                    "Vertrauensrolle (GRANT <p>_runtime TO <rolle>).")


def _policy_predicate() -> str:
    tenant_expr = f"NULLIF(current_setting('{TENANT_GUC}', true), '')"
    bypass_expr = f"current_setting('{BYPASS_GUC}', true) = 'on'"
    return f"({_TRUST_EXPR} AND (tenant_id::text = {tenant_expr} OR {bypass_expr}))"


def _reference_read_predicate() -> str:
    tenant_expr = f"NULLIF(current_setting('{TENANT_GUC}', true), '')"
    bypass_expr = f"current_setting('{BYPASS_GUC}', true) = 'on'"
    return f"({_TRUST_EXPR} AND (tenant_id::text = {tenant_expr} OR tenant_id IS NULL OR {bypass_expr}))"


register_global_reference_tables(GLOBAL_REFERENCE_TABLES)


def is_global_reference_table(table_name: str) -> bool:
    return table_name in GLOBAL_REFERENCE_TABLES


def rls_policy_sql(table_name: str) -> tuple[str, ...]:
    """DDL statements for one tenant table, deterministic for tests.

    Idempotent: jede Variante entfernt zuerst saemtliche Policies beider
    Varianten, damit ein Wechsel der Klassifikation (oder ein Downgrade)
    keine veraltete, zu weite Policy stehen laesst.
    """

    q_table = quote_identifier(table_name)
    predicate = _policy_predicate()
    statements: list[str] = [
        f"ALTER TABLE {q_table} ENABLE ROW LEVEL SECURITY",
        f"ALTER TABLE {q_table} FORCE ROW LEVEL SECURITY",
        f"DROP POLICY IF EXISTS {STRICT_POLICY_NAME} ON {q_table}",
    ]
    statements.extend(
        f"DROP POLICY IF EXISTS {name} ON {q_table}" for name in REFERENCE_POLICY_NAMES
    )
    if not is_global_reference_table(table_name):
        statements.append(
            f"CREATE POLICY {STRICT_POLICY_NAME} ON {q_table} "
            f"USING ({predicate}) WITH CHECK ({predicate})"
        )
        return tuple(statements)

    read_predicate = _reference_read_predicate()
    select_name, insert_name, update_name, delete_name = REFERENCE_POLICY_NAMES
    statements.extend((
        f"CREATE POLICY {select_name} ON {q_table} FOR SELECT USING ({read_predicate})",
        f"CREATE POLICY {insert_name} ON {q_table} FOR INSERT WITH CHECK ({predicate})",
        (
            f"CREATE POLICY {update_name} ON {q_table} FOR UPDATE "
            f"USING ({predicate}) WITH CHECK ({predicate})"
        ),
        f"CREATE POLICY {delete_name} ON {q_table} FOR DELETE USING ({predicate})",
    ))
    return tuple(statements)


def tenant_not_null_sql(table_name: str) -> tuple[str, str]:
    q_table = quote_identifier(table_name)
    return (
        f"UPDATE {q_table} SET tenant_id = :tenant_id WHERE tenant_id IS NULL",
        f"ALTER TABLE {q_table} ALTER COLUMN tenant_id SET NOT NULL",
    )


def _is_postgres(connectable: Engine | Connection) -> bool:
    dialect = getattr(connectable, "dialect", None)
    if dialect is None and hasattr(connectable, "engine"):
        dialect = getattr(connectable.engine, "dialect", None)
    return str(getattr(dialect, "name", "")).startswith("postgresql")


def _settings():
    from config import settings

    return settings


def _hardened_mode() -> bool:
    return _settings().app_env in {"staging", "production"}


def _assert_rls_effective_role(conn: Connection) -> None:
    """#299-Security-Follow-up #4: RLS wird von einer Superuser- oder BYPASSRLS-
    Rolle vollstaendig umgangen — auch mit FORCE ROW LEVEL SECURITY. Verbindet die
    App in staging/production mit einer solchen Rolle, ist die gesamte DB-seitige
    Tenant-Isolation wirkungslos. Daher hart abbrechen. Dev/test bleiben frei
    (lokales PostgreSQL laeuft oft als superuser).
    """
    if not _hardened_mode():
        return
    row = conn.execute(
        text("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")
    ).first()
    if row is not None and (bool(row[0]) or bool(row[1])):
        raise RuntimeError(
            "Tenant-RLS wirkungslos: die App-DB-Rolle ist Superuser oder hat "
            "BYPASSRLS. In staging/production eine dedizierte, unprivilegierte Rolle "
            "(NOSUPERUSER, NOBYPASSRLS, nicht Tabellen-Owner) verwenden."
        )


class PostgresSchemaNotProvisioned(RuntimeError):
    """H-222: Die App-Rolle ist (korrekt) nicht Tabellen-Owner und darf kein DDL
    ausfuehren -- ein noetiger Schema-/RLS-Schritt fehlt aber. Fail-closed: die
    Einrichtung laeuft einmal als Owner (database.init_db), danach startet die
    App ohne DDL."""


class PostgresOwnerMembershipRejected(RuntimeError):
    """Codex H-220 C-H220-RLS-01: Die App-Rolle ist Mitglied einer Tabellen-
    Owner-Rolle, ohne selbst der Owner zu sein. Damit erreichte sie den DDL-Pfad
    und haette beim Start Policies umgeschrieben. In staging/production wird das
    vor jedem DDL hart abgelehnt; DDL fuehrt nur der exakte Owner aus."""


class _TableState(NamedTuple):
    exact_owner: bool
    owner_member: bool
    rls_enabled: bool
    rls_forced: bool


_TABLE_STATE_SQL = text(
    "SELECT c.relowner = (SELECT oid FROM pg_roles WHERE rolname = current_user), "
    "pg_has_role(current_user, c.relowner, 'MEMBER'), c.relrowsecurity, c.relforcerowsecurity "
    "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
    "WHERE c.relname = :t AND n.nspname = current_schema()"
)


def _table_state(conn: Connection, table_name: str) -> _TableState | None:
    row = conn.execute(_TABLE_STATE_SQL, {"t": table_name}).first()
    return None if row is None else _TableState(*(bool(v) for v in row))


def _reject_owner_membership(conn: Connection, table_names: Iterable[str]) -> dict[str, _TableState | None]:
    """Alle Tabellen VOR dem ersten DDL pruefen (nie ein halb umgeschriebener
    Stand). In staging/production: Mitgliedschaft in einer Owner-Rolle ohne
    exakte Ownership -> PostgresOwnerMembershipRejected. Ausserhalb davon gilt
    ein solches Mitglied als Nicht-Owner (nur Pruefung, kein DDL)."""
    states = {name: _table_state(conn, name) for name in table_names}
    if _hardened_mode():
        members = sorted(n for n, st in states.items() if st is not None and st.owner_member and not st.exact_owner)
        if members:
            raise PostgresOwnerMembershipRejected(
                "Tenant-RLS: die App-DB-Rolle ist Mitglied der Tabellen-Owner-Rolle "
                f"({', '.join(members[:5])}{' ...' if len(members) > 5 else ''}). In staging/production "
                "eine Rolle ohne Ownership und ohne Mitgliedschaft in der Owner-Rolle verwenden; "
                "die Einrichtung (DDL) fuehrt nur der Owner selbst aus."
            )
    return states


_POLICY_ROWS_SQL = text(
    "SELECT policyname, cmd, permissive, roles::text, coalesce(qual, ''), coalesce(with_check, '') "
    "FROM pg_policies WHERE schemaname = :schema AND tablename = :t ORDER BY policyname"
)


def _expected_policy_rows(conn: Connection, table_name: str, cache: dict | None = None) -> list[tuple]:
    """Erwartete Policies so, wie PostgreSQL selbst sie ausgibt (Ersatzpruefung
    H-222 P2: ein Namens-/GUC-Vergleich liess eine aufgeweichte Policy wie
    ``USING (true OR current_setting('app.tenant_id') ...)`` passieren).
    Dieselbe DDL wird auf einer temporaeren Probe-Tabelle mit identischem
    tenant_id-Typ angelegt (TEMP-Recht, kein Owner-Recht noetig) und deren
    Ausgabe zurueckgelesen."""
    column_type = conn.execute(
        text(
            "SELECT format_type(a.atttypid, a.atttypmod) FROM pg_attribute a "
            "JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE c.relname = :t AND n.nspname = current_schema() AND a.attname = 'tenant_id' AND NOT a.attisdropped"
        ),
        {"t": table_name},
    ).scalar()
    if column_type is None:
        return []
    key = (column_type, is_global_reference_table(table_name))
    if cache is not None and key in cache:
        return cache[key]
    probe = "ares_rls_probe"
    nested = conn.begin_nested()
    try:
        conn.execute(text(f"CREATE TEMP TABLE {probe} (tenant_id {column_type})"))
        for statement in rls_policy_sql(table_name):
            conn.execute(text(statement.replace(quote_identifier(table_name), f"pg_temp.{probe}")))
        temp_schema = conn.execute(text("SELECT nspname FROM pg_namespace WHERE oid = pg_my_temp_schema()")).scalar()
        rows = [tuple(r) for r in conn.execute(_POLICY_ROWS_SQL, {"schema": temp_schema, "t": probe}).all()]
    finally:
        nested.rollback()
    if cache is not None:
        cache[key] = rows
    return rows


def _policies_in_place(conn: Connection, table_name: str, state: _TableState,
                       cache: dict | None = None) -> bool:
    """RLS aktiv + erzwungen und genau die erwarteten Policies: Name, Befehl,
    permissiv/restriktiv, Rollen und der exakte Praedikat-Text."""
    if not (state.rls_enabled and state.rls_forced):
        return False
    schema = conn.execute(text("SELECT current_schema()")).scalar()
    actual = [tuple(r) for r in conn.execute(_POLICY_ROWS_SQL, {"schema": schema, "t": table_name}).all()]
    expected = _expected_policy_rows(conn, table_name, cache)
    return bool(expected) and actual == expected


def _not_provisioned(step: str, table_name: str) -> PostgresSchemaNotProvisioned:
    return PostgresSchemaNotProvisioned(
        f"PostgreSQL-Einrichtung unvollstaendig ({step}, Tabelle {table_name}). Die App-Rolle ist "
        "korrekt nicht Tabellen-Owner und fuehrt kein DDL aus. Einrichtung einmal als Owner "
        "ausfuehren (database.init_db mit der Owner-Verbindung: alembic upgrade head, "
        "tenant_id NOT NULL, Row-Level-Security), danach startet die App ohne DDL."
    )


def _execute_policy_ddl(conn: Connection, table_names: Iterable[str]) -> list[str]:
    """H-222 (PostgreSQL-Ende-zu-Ende-Lauf): DDL nur als Owner. Eine korrekt
    unprivilegierte App-Rolle (_assert_rls_effective_role: nicht Owner) prueft
    stattdessen, dass RLS vollstaendig eingerichtet ist -- vorher brach jeder
    App-Start mit dieser Rolle an ``ALTER TABLE ... ENABLE ROW LEVEL SECURITY`` ab."""
    applied: list[str] = []
    expected_cache: dict = {}
    names = tuple(table_names)
    states = _reject_owner_membership(conn, names)
    if any(state is not None and state.exact_owner for state in states.values()):
        ensure_trust_function(conn)  # vor den Policies, die sie aufrufen
    for table_name in names:
        state = states[table_name]
        if state is None:
            raise _not_provisioned("Tabelle fehlt", table_name)
        if state.exact_owner:
            for statement in rls_policy_sql(table_name):
                conn.execute(text(statement))
        elif not _policies_in_place(conn, table_name, state, expected_cache):
            raise _not_provisioned("Row-Level-Security", table_name)
        applied.append(table_name)
    return applied


def ensure_postgres_rls_policies(
    connectable: Engine | Connection,
    *,
    table_names: Iterable[str] | None = None,
) -> list[str]:
    """Enable and FORCE tenant RLS policies on PostgreSQL tenant tables.

    Returns the applied table names. On SQLite and other dialects it is a no-op.
    """

    if not _is_postgres(connectable):
        return []

    resolved = tuple(table_names or tenant_scoped_table_names())
    if isinstance(connectable, Engine):
        with connectable.begin() as conn:
            _assert_rls_effective_role(conn)
            return _execute_policy_ddl(conn, resolved)
    _assert_rls_effective_role(connectable)
    return _execute_policy_ddl(connectable, resolved)


class PostgresAppRoleOwnsSchema(RuntimeError):
    """H-226 B1: Im Serverprofil besitzt eine Web-/Worker-Rolle eine Tabelle
    (oder ist Mitglied der Owner-Rolle). Sie koennte DDL ausfuehren und RLS
    umschreiben -- Start verweigert, unabhaengig von app_env."""


def verify_postgres_rls_without_ddl(
    connectable: Engine,
    *,
    table_names: Iterable[str] | None = None,
) -> list[str]:
    """H-226 B1 (ADR-016 E2): Web und Worker im Serverprofil fuehren nie DDL aus.

    Prueft ohne Schreibzugriff: Rolle weder Superuser noch BYPASSRLS, weder
    Owner noch Owner-Mitglied einer Tenant-Tabelle, RLS aktiv + erzwungen mit
    exakt den erwarteten Policies. Jede Abweichung sperrt typisiert; die
    Einrichtung macht ausschliesslich der Migrator."""
    if not _is_postgres(connectable):
        return []
    names = tuple(table_names or tenant_scoped_table_names())
    checked: list[str] = []
    cache: dict = {}
    with connectable.begin() as conn:
        row = conn.execute(
            text("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")
        ).first()
        if row is not None and (bool(row[0]) or bool(row[1])):
            raise PostgresAppRoleOwnsSchema(
                "SERVER_APP_ROLE_PRIVILEGED: Die Datenbankrolle ist Superuser oder hat BYPASSRLS."
            )
        if conn.execute(text("SELECT has_schema_privilege(current_schema(), 'CREATE')")).scalar():
            raise PostgresAppRoleOwnsSchema(
                "SERVER_APP_ROLE_CAN_CREATE: Die Datenbankrolle darf im Schema Objekte anlegen; "
                "CREATE auf dem Schema entziehen (Rollenmatrix, scripts/provision_postgres_roles.py)."
            )
        role = _configured_trust_role()
        if role is None:
            raise PostgresRlsTrustError("RLS_TRUST_ROLE_MISSING",
                                        "Web und Worker verlangen DB_RLS_TRUST_ROLE (AC-65).")
        verify_trust_function(conn, role)
        for table_name in names:
            state = _table_state(conn, table_name)
            if state is None:
                raise _not_provisioned("Tabelle fehlt", table_name)
            if state.exact_owner or state.owner_member:
                raise PostgresAppRoleOwnsSchema(
                    f"SERVER_APP_ROLE_OWNS_SCHEMA: Die Datenbankrolle besitzt {table_name} oder ist "
                    "Mitglied der Owner-Rolle. Web und Worker verbinden sich mit einer Rolle ohne Ownership."
                )
            if not _policies_in_place(conn, table_name, state, cache):
                raise _not_provisioned("Row-Level-Security", table_name)
            checked.append(table_name)
    return checked


def tenant_tables_missing_rls_policies(
    connectable: Engine | Connection,
    *,
    table_names: Iterable[str] | None = None,
    schema: str | None = None,
) -> list[str]:
    """CI/ops guard: which dynamically-discovered tenant tables have NO
    ``pg_policies`` row at all right now?

    This is the coverage check the 2026-08-17 audit asked for: instead of
    trusting a fixed list of "tables we already know are covered", it asks
    Postgres's own catalog which of the tables ``tenant_scoped_table_names()``
    discovers *right now* (by introspecting ``Base.metadata`` -- see
    ``import_tenant_models()``) actually have a policy applied. A future
    model with a ``tenant_id`` column that ships without a call to
    ``ensure_postgres_rls_policies()`` for it shows up here, loudly, instead
    of silently passing.

    Returns an empty list on SQLite/non-Postgres dialects (RLS is a Postgres
    concept). ``schema`` optionally restricts the ``pg_policies`` lookup to
    one schema (tests that spin up a throwaway per-test schema should pass
    it; production callers on the default ``public`` schema can leave it
    unset).
    """

    if not _is_postgres(connectable):
        return []

    resolved = tuple(table_names or tenant_scoped_table_names())
    if not resolved:
        return []

    query = "SELECT DISTINCT tablename FROM pg_policies WHERE tablename = ANY(:names)"
    params: dict[str, object] = {"names": list(resolved)}
    if schema is not None:
        query += " AND schemaname = :schema"
        params["schema"] = schema

    if isinstance(connectable, Engine):
        with connectable.connect() as conn:
            rows = conn.execute(text(query), params).all()
    else:
        rows = connectable.execute(text(query), params).all()

    covered = {row[0] for row in rows}
    return sorted(set(resolved) - covered)


def _execute_tenant_not_null(conn: Connection, table_names: Iterable[str], default_tenant_id: str) -> list[str]:
    applied: list[str] = []
    names = tuple(table_names)
    states = _reject_owner_membership(conn, names)
    for table_name in names:
        nullable = conn.execute(
            text(
                "SELECT is_nullable FROM information_schema.columns "
                "WHERE table_schema = current_schema() AND table_name = :t AND column_name = 'tenant_id'"
            ),
            {"t": table_name},
        ).scalar()
        if nullable == "NO":  # H-222: bereits erzwungen -> kein DDL (App-Rolle ist nicht Owner)
            applied.append(table_name)
            continue
        state = states[table_name]
        if state is None or not state.exact_owner:
            raise _not_provisioned("tenant_id NOT NULL", table_name)
        update_sql, alter_sql = tenant_not_null_sql(table_name)
        conn.execute(text(update_sql), {"tenant_id": default_tenant_id})
        conn.execute(text(alter_sql))
        applied.append(table_name)
    return applied


def ensure_postgres_tenant_not_null(
    connectable: Engine | Connection,
    *,
    table_names: Iterable[str] | None = None,
    default_tenant_id: str = "main",
) -> list[str]:
    """Backfill and enforce tenant_id NOT NULL on PostgreSQL tenant tables.

    SQLite remains nullable for backwards compatibility.
    """

    if not _is_postgres(connectable):
        return []

    resolved = tuple(table_names or tenant_scoped_table_names())
    if isinstance(connectable, Engine):
        with connectable.begin() as conn:
            return _execute_tenant_not_null(conn, resolved, default_tenant_id)
    return _execute_tenant_not_null(connectable, resolved, default_tenant_id)
