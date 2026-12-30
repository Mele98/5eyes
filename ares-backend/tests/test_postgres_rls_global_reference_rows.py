"""Postgres-RLS: Sichtbarkeit globaler Referenzzeilen (``tenant_id IS NULL``).

Befund (Inventur 2026-10, hier live belegt): das RLS-Praedikat
``tenant_id::text = current_setting('app.tenant_id')`` ist fuer NULL-Zeilen
nie wahr. Jede Tenant-Session auf Postgres sah damit das globale
Produktuniversum, die globale CMA (die ``services/jurisdiction/resolve.py``
ausdruecklich mit ``tenant_id IS NULL`` sucht) und die globalen
Eignungsregelwerke nicht.

Soll (gilt ab dieser Datei als Regression-Gate):
- Referenztabellen (``GLOBAL_REFERENCE_TABLES``): globale Zeilen fuer jede
  Session lesbar; schreiben, aendern, loeschen nur per Operator-Bypass.
  Tenant-Zeilen bleiben strikt getrennt.
- Alle anderen Tabellen mit ``tenant_id``: unveraendert strikt, NULL-Zeilen
  bleiben unsichtbar (Kunden-, Benutzer-, Audit-Daten).

Aufbau: vollstaendige Alembic-Kette auf ein frisches Schema, danach
``ensure_postgres_rls_policies()`` wie ``database.init_db()``. Die App
verbindet sich mit einer eigenen, unprivilegierten Rolle (kein Superuser,
kein BYPASSRLS, nicht Owner), sonst waere RLS wirkungslos und der Test
gruen aus dem falschen Grund. Ohne ``POSTGRES_TEST_DATABASE_URL``
uebersprungen; in CI setzt der ``postgres-rls``-Job sie.
"""
from __future__ import annotations

import itertools
import os
import re
import sys
import uuid
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config as AlembicConfig
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

POSTGRES_URL = os.getenv("POSTGRES_TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not POSTGRES_URL,
    reason="POSTGRES_TEST_DATABASE_URL nicht gesetzt; ohne echtes Postgres nicht pruefbar",
)

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from services.postgres_rls import (  # noqa: E402
    GLOBAL_REFERENCE_TABLES,
    ensure_postgres_rls_policies,
    tenant_scoped_table_names,
)
from services.tenant_context import (  # noqa: E402
    attach_tenant_context_reset,
    operator_bypass,
    set_tenant_context,
)

# Fachliches Soll, bewusst hier ausgeschrieben statt aus dem Modul gelesen:
# eine stille Erweiterung der Referenzliste um eine Kundendaten-Tabelle
# muss diesen Test rot machen.
EXPECTED_REFERENCE_TABLES = frozenset({
    "capital_market_assumptions",
    "product_eligibility_rule_sets",
    "product_eligibility_rules",
    "product_evidence_items",  # C-COMP-02: Plattform-Nachweis (tenant_id NULL)
    "product_sustainability_attributes",  # AUDIT-2026-11 T1
    "products",
})
# Referenztabellen der Migration e2b7c4f9a1d6; product_sustainability_attributes
# kommt erst mit d7f3b1a9c5e2 (AUDIT-2026-11 T1, eigene Policies).
# (C-COMP-02: product_evidence_items ebenso in eigener Migration.)
E2B7_REFERENCE_TABLES = EXPECTED_REFERENCE_TABLES - {"product_sustainability_attributes", "product_evidence_items"}
TENANT_A = "tenant-a"
TENANT_B = "tenant-b"


def _qi(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _sql_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


_ENUM_CHECK_RE = re.compile(r"\(?(\w+)\)?::[\w ]+ = ANY \(\(?ARRAY\['([^']*)'")
# H-226 B6: einwertige Listen (``col IN ('x')``) gibt PostgreSQL als
# ``(col)::text = 'x'::text`` aus.
_EQ_CHECK_RE = re.compile(r"^\(*(\w+)\)?::[\w ]+ = '([^']*)'::[\w ]+\)*$")


def _dummy_value(data_type: str, column: str, row_id: str):
    dt = data_type.lower()
    if dt in {"integer", "bigint", "smallint"}:
        return 1
    if dt in {"numeric", "double precision", "real"}:
        return 0
    if dt == "boolean":
        return False
    if dt.startswith("timestamp"):
        return "2026-01-01 00:00:00"
    if dt == "date":
        return "2026-01-01"
    if dt in {"json", "jsonb"}:
        return "{}"
    return f"{column}-{row_id}"


# Tabellen mit Mehrspalten-CHECKs, die ein generischer Platzhalter nicht
# erfuellt: explizit gueltige Werte (Constraints bleiben unveraendert).
# risk_profile_signoffs: ck_risk_profile_signoff_binding_refs verlangt bei
# 'decision' eine Decision-Referenz -> gueltige 'no_override'-Bindung.
_VALID_ROW_VALUES: dict[str, dict[str, object]] = {
    # H-226 B5f: ck_client_pii_keys_shredded -- Schluessel oder Vernichtung.
    "client_pii_keys": {"key_material": "material-probe"},
    # H-226 B5f: ck_goal_revision_new_status erlaubt genau einen Wert.
    "goal_revision_decisions": {"new_status": "nachrangiges_wunschziel"},
    "risk_profile_signoffs": {
        "override_binding": "no_override",
        "override_decision_id": None,
        "override_decision_hash": None,
        "method": "advisor_recorded",
        "evidence_level": "advisor_attested",
        "effective_score_x10": 50,
        "is_overridden": 0,
        "sequence_no": 1,
    },
    # N-869-3: ck_audit_log_chain_fields_required verlangt fuer neue Zeilen
    # sequence/integrity_hash/previous_hash (Single-Writer-Schutz in der DB).
    "audit_log": {
        "sequence": 1,
        "integrity_hash": "0" * 64,
        "previous_hash": "",
    },
    # CCX-P1: Einwert-CHECK schema_version und Hash-Laengen (length(...) = 64).
    "advisory_decision_envelopes": {"schema_version": "ares/advisory-envelope/1", "freshness_status": "UNKNOWN"},
    "advisory_envelope_bindings": {"child_hash": "0" * 64, "ordinal": 0},
    "advisory_effective_input_manifests": {"manifest_hash": "0" * 64},
    # CCX-P2: Einwert-CHECK reason_code, Hash-Laengen, Sequenz >= 1.
    "advisory_dependency_edges": {"dependency_hash": "0" * 64},
    "advisory_invalidation_events": {
        "reason_code": "CCX_INPUT_STALE", "invalidation_sequence": 1, "old_hash": "0" * 64,
        "new_hash": "0" * 64, "created_by": "seed",
    },
    # CCX-P3: Einwert-CHECK schema_version, Hash-Laengen und die Mehrspalten-
    # CHECKs (UNKNOWN ohne Summe mit Blocker; Zeile ohne Wert nur bei Befund).
    "holdings_valuation_snapshots": {
        "schema_version": "ares/holdings-valuation/1", "fx_basis_hash": "0" * 64,
        "snapshot_hash": "0" * 64, "coverage_status": "UNKNOWN", "holdings_basis": "recorded",
        "position_count": 0, "total_base_minor": None, "advisory_base_minor": None,
        "blocker_codes_json": '["CCX_VALUATION_MISSING"]',
    },
    "holdings_valuation_rows": {
        "row_hash": "0" * 64, "source_kind": "wealth_position", "data_quality": "MISSING_FX",
        "included_in_total": 1,
    },
    "position_decision_ledger": {"decision": "KEEP", "source_snapshot_hash": "0" * 64},
    # CCX-P4: Einwert-CHECK schema_version, Hash-Laengen, abgelehnter Versuch
    # (publishable=0 verlangt Blocker, kein Envelope-Hash, keine Freigabe).
    "allocation_publication_decisions": {
        "schema_version": "ares/allocation-publication/1", "publication_sequence": 1,
        "validation_hash": "0" * 64, "publishable": 0, "blocker_codes_json": '["CCX_ENVELOPE_MISSING"]',
        "approval_hash": None, "approval_mode": None, "published_envelope_hash": None,
    },
    "allocation_active_publications": {"optimistic_version": 1},
    # H-179: ck_owner_content_versions_payload verlangt Text oder Wert.
    "owner_content_versions": {"body_text": "seed"},
    # CCX-P5: Einwert-CHECKs schema_version/status, Hash-Laengen; Kanal ohne
    # Render-Pflicht (API), damit der Mehrspalten-CHECK erfuellt ist.
    "advisory_channel_publications": {
        "schema_version": "ares/channel-publication/1", "status": "PUBLISHED", "channel": "API",
        "channel_payload_hash": "0" * 64, "bound_envelope_hash": "0" * 64,
        "parameter_set_hash": "0" * 64, "goal_metric_payload_hash": "0" * 64, "render_hash": None,
    },
    # C-COMP-02: Hash-CHECKs (64 Hexzeichen); Entwurf ohne Freigabefelder.
    "product_evidence_items": {
        "source_document_sha256": "0" * 64, "canonical_payload_hash": "0" * 64, "status": "draft",
    },
    # D1-6 (H-328 P0-2a): ISO-Waehrung (length = 3), NAV > 0, Ausschuettung
    # nur mit Ex-Tag (beides leer).
    "fund_nav_series": {"currency": "EUR"},
    "fund_nav_points": {"nav_micros": 1_000_000, "distribution_micros": None, "distribution_ex_date": None},
    # H10 Nachtrag 1: Einwert-CHECK (result = 'BLOCKED') erkennt der Regex nicht.
    "privacy_egress_events": {"result": "BLOCKED"},
    "risk_override_decisions": {
        "requested_score_x10": 40,
        "sequence_no": 1,
        "client_confirmed": 0,
        "warning_delivered": 0,
        "required_client_confirmation": 0,
        "required_warning": 0,
    },
}


_AUDIT_SEQUENCES = itertools.count(1_000_001)  # weit ueber dem Laufzeit-Zaehler


def _seed_row(conn, schema: str, table: str, row_id: str, tenant_id: str | None) -> None:
    """Minimalzeile mit allen Pflichtspalten. FK-Trigger sind per
    ``session_replication_role = replica`` aus -- es geht hier nur um die
    Sichtbarkeit je ``tenant_id``, nicht um referenzielle Vollstaendigkeit."""
    cols = conn.execute(
        text(
            "SELECT column_name, data_type FROM information_schema.columns"
            " WHERE table_schema = :s AND table_name = :t"
            " AND is_nullable = 'NO' AND column_default IS NULL"
        ),
        {"s": schema, "t": table},
    ).all()
    # Aufzaehlungs-CHECKs (``col = ANY (ARRAY['X', ...])``): ersten erlaubten
    # Wert nehmen, sonst lehnt z.B. audit_log.action den Platzhalter ab.
    allowed: dict[str, str] = {}
    for (definition,) in conn.execute(
        text(
            "SELECT pg_get_constraintdef(c.oid) FROM pg_constraint c"
            " JOIN pg_class r ON r.oid = c.conrelid"
            " JOIN pg_namespace n ON n.oid = r.relnamespace"
            " WHERE c.contype = 'c' AND n.nspname = :s AND r.relname = :t"
        ),
        {"s": schema, "t": table},
    ).all():
        match = _ENUM_CHECK_RE.search(definition)
        if match:
            allowed.setdefault(match.group(1), match.group(2))
            continue
        inner = definition.removeprefix("CHECK ").strip()
        match = _EQ_CHECK_RE.match(inner)
        if match:
            allowed.setdefault(match.group(1), match.group(2))
    values: dict[str, object] = {}
    for name, data_type in cols:
        values[name] = allowed.get(name, _dummy_value(data_type, name, row_id))
    values.update(_VALID_ROW_VALUES.get(table, {}))
    if table == "audit_log":
        # N-873-01: ux_audit_log_sequence (Alembic e2f9a4c7b1d8) -> eindeutige
        # Sequenz je Zeile; eine feste 1 kollidiert ab der zweiten Zeile.
        values["sequence"] = next(_AUDIT_SEQUENCES)
    values[_KEY_COLUMN.get(table, "id")] = row_id
    values["tenant_id"] = tenant_id
    names = list(values)
    conn.execute(
        text(
            f"INSERT INTO {_qi(table)} ({', '.join(_qi(n) for n in names)})"
            f" VALUES ({', '.join(':' + n for n in names)})"
        ),
        values,
    )


@pytest.fixture(scope="module")
def pg_ctx():
    pytest.importorskip("psycopg")
    assert POSTGRES_URL is not None
    token = uuid.uuid4().hex[:12]
    schema = f"rlsg_{token}"
    role = f"rlsg_app_{token}"
    password = f"pw_{token}"

    admin_engine = create_engine(POSTGRES_URL, future=True)
    with admin_engine.begin() as conn:
        conn.execute(text(f"CREATE SCHEMA {_qi(schema)}"))
        conn.execute(text(f"CREATE ROLE {_qi(role)} LOGIN PASSWORD {_sql_literal(password)}"))

    separator = "&" if "?" in POSTGRES_URL else "?"
    scoped_url = f"{POSTGRES_URL}{separator}options=-csearch_path%3D{schema}"
    cfg = AlembicConfig(str(BACKEND_ROOT / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", scoped_url.replace("%", "%%"))
    cfg.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))

    scoped_admin = create_engine(scoped_url, future=True)
    app_url = make_url(scoped_url).set(username=role, password=password)
    app_engine = create_engine(
        app_url.render_as_string(hide_password=False), future=True,
        pool_size=1, max_overflow=0,
    )
    attach_tenant_context_reset(app_engine)
    try:
        command.upgrade(cfg, "head")
        with scoped_admin.begin() as conn:
            landed = conn.execute(
                text(
                    "SELECT 1 FROM information_schema.tables"
                    " WHERE table_schema = :s AND table_name = 'alembic_version'"
                ),
                {"s": schema},
            ).scalar()
            assert landed == 1, "Alembic ist nicht im Test-Schema gelandet"

            live_tenant_tables = {
                row[0]
                for row in conn.execute(
                    text(
                        "SELECT c.table_name FROM information_schema.columns c"
                        " JOIN information_schema.tables t"
                        "   ON t.table_schema = c.table_schema AND t.table_name = c.table_name"
                        " WHERE c.table_schema = :s AND c.column_name = 'tenant_id'"
                        "   AND t.table_type = 'BASE TABLE'"
                    ),
                    {"s": schema},
                ).all()
            }
            # Wie database.init_db(): Policies fuer alle Tenant-Tabellen.
            ensure_postgres_rls_policies(conn)

            conn.execute(text("SET session_replication_role = replica"))
            nullable = {
                row[0]: row[1] == "YES"
                for row in conn.execute(
                    text(
                        "SELECT table_name, is_nullable FROM information_schema.columns"
                        " WHERE table_schema = :s AND column_name = 'tenant_id'"
                    ),
                    {"s": schema},
                ).all()
            }
            seeded_null: set[str] = set()
            for table in sorted(live_tenant_tables):
                _seed_row(conn, schema, table, f"{table}-a", TENANT_A)
                _seed_row(conn, schema, table, f"{table}-b", TENANT_B)
                if nullable.get(table):
                    _seed_row(conn, schema, table, f"{table}-g", None)
                    seeded_null.add(table)
            conn.execute(text("SET session_replication_role = origin"))

            conn.execute(text(f"GRANT USAGE ON SCHEMA {_qi(schema)} TO {_qi(role)}"))
            conn.execute(text(
                f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {_qi(schema)} TO {_qi(role)}"
            ))
            policies = conn.execute(
                text(
                    "SELECT tablename, policyname, cmd FROM pg_policies"
                    " WHERE schemaname = :s ORDER BY tablename, policyname"
                ),
                {"s": schema},
            ).all()

        yield {
            "engine": app_engine,
            "schema": schema,
            "tenant_tables": live_tenant_tables,
            "seeded_null": seeded_null,
            "policies": policies,
        }
    finally:
        app_engine.dispose()
        scoped_admin.dispose()
        with admin_engine.begin() as conn:
            conn.execute(text(f"DROP SCHEMA IF EXISTS {_qi(schema)} CASCADE"))
            conn.execute(text(f"DROP OWNED BY {_qi(role)}"))
            conn.execute(text(f"DROP ROLE IF EXISTS {_qi(role)}"))
        admin_engine.dispose()


def _assert_rls_violation(exc: SQLAlchemyError) -> None:
    """RLS-WITH-CHECK-Verletzung per SQLSTATE 42501 (sprachunabhaengig) --
    nicht irgendein FK-/Unique-Fehler, der den Test aus dem falschen Grund
    gruen machen wuerde."""
    sqlstate = getattr(getattr(exc, "orig", None), "sqlstate", None)
    assert sqlstate == "42501", f"erwartet RLS-Verletzung, erhalten {sqlstate}: {exc}"
    # 42501 umfasst auch "permission denied"; Text EN (CI) bzw. DE (lokal).
    assert "row-level security" in str(exc) or "Zeilenebene" in str(exc), str(exc)


def _session(ctx):
    return sessionmaker(bind=ctx["engine"])()


# Mandantentabellen ohne Spalte ``id``: Primaerschluessel als Zeilenkennung
# (H-226 B5f: client_pii_keys ist seit AC-66 tenant_direct, Schluessel client_id).
_KEY_COLUMN: dict[str, str] = {"client_pii_keys": "client_id"}


def _ids(db, table: str) -> set[str]:
    key = _KEY_COLUMN.get(table, "id")
    return {row[0] for row in db.execute(text(f"SELECT {_qi(key)} FROM {_qi(table)}")).all()}


# --- Inventar --------------------------------------------------------------


def test_inventory_every_live_tenant_table_is_discovered_and_has_a_policy(pg_ctx):
    """Alle Tabellen mit ``tenant_id`` aus der Alembic-Kette == Modell-Inventar,
    und jede hat nach dem Startup-Pfad eine Policy."""
    assert pg_ctx["tenant_tables"] == set(tenant_scoped_table_names())
    covered = {row[0] for row in pg_ctx["policies"]}
    assert pg_ctx["tenant_tables"] <= covered


def test_reference_classification_is_exactly_the_agreed_catalog(pg_ctx):
    assert GLOBAL_REFERENCE_TABLES == EXPECTED_REFERENCE_TABLES
    assert EXPECTED_REFERENCE_TABLES <= pg_ctx["tenant_tables"]
    # Jede Referenztabelle kann ueberhaupt globale Zeilen tragen.
    assert EXPECTED_REFERENCE_TABLES <= pg_ctx["seeded_null"]


def test_policies_are_split_by_command_only_on_reference_tables(pg_ctx):
    by_table: dict[str, set[tuple[str, str]]] = {}
    for table, name, cmd in pg_ctx["policies"]:
        by_table.setdefault(table, set()).add((name, cmd))
    for table in pg_ctx["tenant_tables"]:
        if table in EXPECTED_REFERENCE_TABLES:
            assert by_table[table] == {
                ("tenant_reference_select", "SELECT"),
                ("tenant_reference_insert", "INSERT"),
                ("tenant_reference_update", "UPDATE"),
                ("tenant_reference_delete", "DELETE"),
            }, table
        else:
            assert by_table[table] == {("tenant_isolation", "ALL")}, table


# --- Lesen -----------------------------------------------------------------


@pytest.mark.parametrize("table", sorted(EXPECTED_REFERENCE_TABLES))
def test_tenant_session_sees_global_reference_rows_and_own_but_never_foreign(pg_ctx, table):
    with _session(pg_ctx) as db:
        set_tenant_context(db, TENANT_A)
        assert _ids(db, table) == {f"{table}-a", f"{table}-g"}


@pytest.mark.parametrize("table", sorted(EXPECTED_REFERENCE_TABLES))
def test_unscoped_session_sees_only_global_reference_rows(pg_ctx, table):
    """Super-Admin laeuft ohne Tenant-Kontext (services/auth.py): er sieht die
    globalen Referenzdaten, aber keine Tenant-Zeilen."""
    with _session(pg_ctx) as db:
        assert _ids(db, table) == {f"{table}-g"}


def test_customer_tables_stay_strict_no_null_and_no_foreign_rows(pg_ctx):
    strict = sorted(pg_ctx["tenant_tables"] - EXPECTED_REFERENCE_TABLES)
    assert {"clients", "mandates", "users", "audit_log"} <= set(strict)
    leaks: dict[str, set[str]] = {}
    with _session(pg_ctx) as db:
        set_tenant_context(db, TENANT_A)
        for table in strict:
            seen = _ids(db, table)
            if seen != {f"{table}-a"}:
                leaks[table] = seen
    assert leaks == {}


def test_unscoped_session_sees_no_customer_rows(pg_ctx):
    strict = sorted(pg_ctx["tenant_tables"] - EXPECTED_REFERENCE_TABLES)
    with _session(pg_ctx) as db:
        visible = {table: _ids(db, table) for table in strict}
    assert {t: v for t, v in visible.items() if v} == {}


# --- Schreiben -------------------------------------------------------------


@pytest.mark.parametrize("table", sorted(EXPECTED_REFERENCE_TABLES))
def test_tenant_cannot_update_or_delete_global_rows(pg_ctx, table):
    with _session(pg_ctx) as db:
        set_tenant_context(db, TENANT_A)
        updated = db.execute(
            text(f"UPDATE {_qi(table)} SET tenant_id = :t WHERE id = :id"),
            {"t": TENANT_A, "id": f"{table}-g"},
        ).rowcount
        deleted = db.execute(
            text(f"DELETE FROM {_qi(table)} WHERE id IN (:g, :b)"),
            {"g": f"{table}-g", "b": f"{table}-b"},
        ).rowcount
        db.rollback()
    assert (updated, deleted) == (0, 0)
    with _session(pg_ctx) as db, operator_bypass(db):
        assert {f"{table}-g", f"{table}-b"} <= _ids(db, table)


@pytest.mark.parametrize("table", sorted(EXPECTED_REFERENCE_TABLES))
@pytest.mark.parametrize("target_tenant", [None, TENANT_B])
def test_tenant_cannot_insert_global_or_foreign_rows(pg_ctx, table, target_tenant):
    with _session(pg_ctx) as db:
        set_tenant_context(db, TENANT_A)
        # Kopie der eigenen Zeile, nur mit NULL- bzw. fremdem Tenant.
        with pytest.raises(SQLAlchemyError) as excinfo:
            db.execute(
                text(
                    f"INSERT INTO {_qi(table)} SELECT (x).* FROM ("
                    f"  SELECT jsonb_populate_record(NULL::{_qi(table)},"
                    f"    to_jsonb(r) || jsonb_build_object('id', CAST(:id AS text), 'tenant_id', CAST(:t AS text))) AS x"
                    f"  FROM {_qi(table)} r WHERE r.id = :own"
                    f") s"
                ),
                {"id": f"{table}-evil", "t": target_tenant, "own": f"{table}-a"},
            )
        db.rollback()
    _assert_rls_violation(excinfo.value)


@pytest.mark.parametrize("table", sorted(EXPECTED_REFERENCE_TABLES))
def test_tenant_cannot_turn_own_row_into_global_row(pg_ctx, table):
    with _session(pg_ctx) as db:
        set_tenant_context(db, TENANT_A)
        with pytest.raises(SQLAlchemyError) as excinfo:
            db.execute(
                text(f"UPDATE {_qi(table)} SET tenant_id = NULL WHERE id = :id"),
                {"id": f"{table}-a"},
            )
        db.rollback()
    _assert_rls_violation(excinfo.value)


@pytest.mark.parametrize("table", sorted(EXPECTED_REFERENCE_TABLES))
def test_tenant_can_still_write_own_reference_rows(pg_ctx, table):
    with _session(pg_ctx) as db:
        set_tenant_context(db, TENANT_A)
        updated = db.execute(
            text(f"UPDATE {_qi(table)} SET tenant_id = tenant_id WHERE id = :id"),
            {"id": f"{table}-a"},
        ).rowcount
        db.rollback()
    assert updated == 1


@pytest.mark.parametrize("table", sorted(EXPECTED_REFERENCE_TABLES))
def test_operator_bypass_can_write_global_rows(pg_ctx, table):
    with _session(pg_ctx) as db:
        with operator_bypass(db):
            updated = db.execute(
                text(f"UPDATE {_qi(table)} SET tenant_id = NULL WHERE id = :id"),
                {"id": f"{table}-g"},
            ).rowcount
        db.rollback()
    assert updated == 1


# --- Migration -------------------------------------------------------------

MIGRATION_REVISION = "e2b7c4f9a1d6"
MIGRATION_DOWN_REVISION = "c4d9e2a7f1b6"


@pytest.fixture()
def migration_schema():
    pytest.importorskip("psycopg")
    assert POSTGRES_URL is not None
    schema = f"rlsm_{uuid.uuid4().hex[:12]}"
    admin_engine = create_engine(POSTGRES_URL, future=True)
    with admin_engine.begin() as conn:
        conn.execute(text(f"CREATE SCHEMA {_qi(schema)}"))
    separator = "&" if "?" in POSTGRES_URL else "?"
    scoped_url = f"{POSTGRES_URL}{separator}options=-csearch_path%3D{schema}"
    cfg = AlembicConfig(str(BACKEND_ROOT / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", scoped_url.replace("%", "%%"))
    cfg.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    scoped = create_engine(scoped_url, future=True)
    try:
        yield {"cfg": cfg, "engine": scoped, "schema": schema}
    finally:
        scoped.dispose()
        with admin_engine.begin() as conn:
            conn.execute(text(f"DROP SCHEMA IF EXISTS {_qi(schema)} CASCADE"))
        admin_engine.dispose()


def _reference_policies(engine, schema: str) -> dict[tuple[str, str], tuple[str, str, str]]:
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT tablename, policyname, cmd, coalesce(qual, ''), coalesce(with_check, '')"
                " FROM pg_policies WHERE schemaname = :s AND tablename = ANY(:t)"
            ),
            {"s": schema, "t": sorted(EXPECTED_REFERENCE_TABLES)},
        ).all()
    return {(r[0], r[1]): (r[2], r[3], r[4]) for r in rows}


def _assert_runtime_extends(migrated: dict, runtime: dict) -> None:
    """Gleiche Policies (Tabelle, Name, Befehl); jedes Praedikat der Migration
    steht unveraendert im Laufzeit-Praedikat, das zusaetzlich die
    Vertrauenspruefung ``ares_rls_session_trusted()`` verlangt (H-226 B5d)."""
    assert set(runtime) == set(migrated)
    for key, (cmd, *predicates) in migrated.items():
        runtime_cmd, *runtime_predicates = runtime[key]
        assert runtime_cmd == cmd, key
        for old, new in zip(predicates, runtime_predicates):
            assert bool(old) == bool(new), key
            if old:
                assert old in new and "ares_rls_session_trusted()" in new, (key, old, new)


def test_migration_upgrade_downgrade_is_idempotent_and_matches_runtime(migration_schema):
    cfg, engine, schema = (
        migration_schema["cfg"], migration_schema["engine"], migration_schema["schema"],
    )
    # Kettenbasiert statt "ist Head": spaetere Revisionen duerfen folgen.
    from alembic.script import ScriptDirectory

    script = ScriptDirectory.from_config(cfg)
    heads = script.get_heads()
    assert len(heads) == 1, heads
    chain = {rev.revision for rev in script.walk_revisions("base", heads[0])}
    assert MIGRATION_REVISION in chain
    assert script.get_revision(MIGRATION_REVISION).down_revision == MIGRATION_DOWN_REVISION

    command.upgrade(cfg, MIGRATION_REVISION)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == MIGRATION_REVISION
    after_migration = _reference_policies(engine, schema)
    assert {name for (_t, name) in after_migration} == {
        "tenant_reference_select", "tenant_reference_insert",
        "tenant_reference_update", "tenant_reference_delete",
    }
    assert len(after_migration) == 4 * len(E2B7_REFERENCE_TABLES)

    # Startup-Pfad (init_db) erzeugt dieselben Policies, seit H-226 B5d (AC-65)
    # zusaetzlich mit der Vertrauenspruefung vor dem unveraenderten Praedikat.
    with engine.begin() as conn:
        ensure_postgres_rls_policies(conn, table_names=sorted(E2B7_REFERENCE_TABLES))
    _assert_runtime_extends(after_migration, _reference_policies(engine, schema))

    command.downgrade(cfg, MIGRATION_DOWN_REVISION)
    downgraded = _reference_policies(engine, schema)
    assert set(downgraded) == {(t, "tenant_isolation") for t in E2B7_REFERENCE_TABLES}
    assert all(cmd == "ALL" and "IS NULL" not in qual for cmd, qual, _ in downgraded.values())

    command.upgrade(cfg, MIGRATION_REVISION)
    assert _reference_policies(engine, schema) == after_migration


T1_REVISION = "d7f3b1a9c5e2"
T1_DOWN_REVISION = "d4f7a9c2e1b6"


def test_t1_migration_policies_match_runtime_and_downgrade_cleanly(migration_schema):
    """AUDIT-2026-11 T1: d7f3b1a9c5e2 legt die Referenz-Policies fuer
    product_sustainability_attributes und die strikte Policy fuer
    sustainability_exclusion_standards an -- identisch zum Startup-Pfad."""
    cfg, engine, schema = (
        migration_schema["cfg"], migration_schema["engine"], migration_schema["schema"],
    )

    def policies():
        with engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT tablename, policyname, cmd, coalesce(qual, ''), coalesce(with_check, '')"
                    " FROM pg_policies WHERE schemaname = :s AND tablename = ANY(:t)"
                ),
                {"s": schema, "t": ["product_sustainability_attributes", "sustainability_exclusion_standards"]},
            ).all()
        return {(r[0], r[1]): (r[2], r[3], r[4]) for r in rows}

    command.upgrade(cfg, T1_REVISION)
    after = policies()
    assert {name for (t, name) in after if t == "product_sustainability_attributes"} == {
        "tenant_reference_select", "tenant_reference_insert",
        "tenant_reference_update", "tenant_reference_delete",
    }
    assert set(k for k in after if k[0] == "sustainability_exclusion_standards") == {
        ("sustainability_exclusion_standards", "tenant_isolation"),
    }
    assert "IS NULL" not in after[("sustainability_exclusion_standards", "tenant_isolation")][1]
    with engine.begin() as conn:
        ensure_postgres_rls_policies(
            conn, table_names=["product_sustainability_attributes", "sustainability_exclusion_standards"],
        )
    _assert_runtime_extends(after, policies())
    command.downgrade(cfg, T1_DOWN_REVISION)
    assert policies() == {}
    command.upgrade(cfg, T1_REVISION)
    assert policies() == after


IMMUTABLE_REVISION = "a3e7c9d1f5b4"


def test_t1_h6_approved_evidence_is_immutable_on_postgres(migration_schema):
    """AUDIT-2026-11 T1 H-6: Trigger trg_psa_immutable auf echtem Postgres."""
    cfg, engine = migration_schema["cfg"], migration_schema["engine"]
    command.upgrade(cfg, IMMUTABLE_REVISION)
    insert = text(
        "INSERT INTO product_sustainability_attributes (id, product_id, category, kind, revenue_threshold_bps, "
        "source_type, source_reference, as_of, valid_until, status, created_by, created_at, approved_by, "
        "approval_mode, updated_at) VALUES (:id, 'p1', 'tobacco', 'exclusion_policy', 500, 'kid', 'KID', "
        ":as_of, '2027-06-30', :status, 'u1', 'x', :approved_by, :mode, 'x')"
    )
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL session_replication_role = replica"))  # nur FKs fuer die Testzeilen aus
        conn.execute(insert, {"id": "d", "as_of": "2026-06-30", "status": "draft", "approved_by": None, "mode": None})
        conn.execute(insert, {"id": "a", "as_of": "2026-05-31", "status": "approved", "approved_by": "u2", "mode": "four_eyes"})
    for stmt in (
        "UPDATE product_sustainability_attributes SET revenue_threshold_bps = 0 WHERE id = 'a'",
        "UPDATE product_sustainability_attributes SET valid_until = '2099-01-01' WHERE id = 'a'",
        "UPDATE product_sustainability_attributes SET status = 'draft' WHERE id = 'a'",
        "DELETE FROM product_sustainability_attributes WHERE id = 'a'",
    ):
        with pytest.raises(SQLAlchemyError, match="unveraenderlich"):
            with engine.begin() as conn:
                conn.execute(text(stmt))
    with engine.begin() as conn:
        conn.execute(text("UPDATE product_sustainability_attributes SET revenue_threshold_bps = 0 WHERE id = 'd'"))
        # retired_by bleibt NULL: die Testzeilen haben keine users-Zeilen (FK aktiv,
        # nur der Trigger ist Gegenstand dieses Tests).
        conn.execute(text("UPDATE product_sustainability_attributes SET status = 'retired', "
                          "retired_at = 'y', updated_at = 'y' WHERE id = 'a'"))
    with pytest.raises(SQLAlchemyError, match="unveraenderlich"):
        with engine.begin() as conn:
            conn.execute(text("UPDATE product_sustainability_attributes SET note = 'x' WHERE id = 'a'"))
    command.downgrade(cfg, "f2d6b8c0e4a3")
    with engine.begin() as conn:
        conn.execute(text("UPDATE product_sustainability_attributes SET note = 'x' WHERE id = 'a'"))


def test_t1_e1_create_all_installs_immutability_trigger_on_postgres(migration_schema):
    """AUDIT-2026-11 T1 E-1: ohne Alembic (create_all) legt das Modell
    Funktion und Trigger ebenfalls an (after_create fuer postgresql)."""
    from database import Base
    from models.product_eligibility import ProductSustainabilityAttribute

    engine, schema = migration_schema["engine"], migration_schema["schema"]
    needed: set = set()

    def _collect(table):
        if table in needed:
            return
        needed.add(table)
        for fk in table.foreign_keys:
            if fk.column.table is not table:
                _collect(fk.column.table)

    _collect(ProductSustainabilityAttribute.__table__)
    Base.metadata.create_all(bind=engine, tables=[t for t in Base.metadata.sorted_tables if t in needed])
    with engine.connect() as conn:
        triggers = {
            row[0] for row in conn.execute(text(
                "SELECT t.tgname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = :s AND c.relname = 'product_sustainability_attributes' AND NOT t.tgisinternal"
            ), {"s": schema})
        }
    assert "trg_psa_immutable" in triggers
