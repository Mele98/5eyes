"""H-226 B5d (AC-65): Vertrauensrolle der RLS-Sitzungsvariablen -- Vertrag ohne Datenbank.

Die Wirkung auf echtem PostgreSQL belegt ``test_postgres_h226_b5d_rls_trust_live.py``.
Hier: jede erzeugte Policy verlangt die Vertrauenspruefung (als InitPlan), die
Funktion ist gegen Suchpfad-Faelschung gebaut, Rollennamen werden vor jedem
SQL geprueft, die Rollenmatrix legt ``<p>_runtime`` ohne Login und nur fuer
app/worker/owner an, Fehler werden typisiert und Betriebsbeispiele tragen
``DB_RLS_TRUST_ROLE``.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND / "scripts"))

import provision_postgres_roles as prov  # noqa: E402
from services import postgres_rls, server_profile  # noqa: E402
from services.postgres_rls import (  # noqa: E402
    PostgresRlsTrustError,
    rls_policy_sql,
    trust_function_body,
    trust_function_sql,
)

TRUST = "(SELECT ares_rls_session_trusted()) AND"


@pytest.mark.parametrize("table", ["clients", "products"])  # strikt und globale Referenz
def test_every_generated_policy_requires_the_trust_check(table):
    policies = [s for s in rls_policy_sql(table) if s.startswith("CREATE POLICY")]
    assert policies
    for statement in policies:
        for clause in ("USING (", "WITH CHECK ("):
            if clause in statement:
                assert statement.split(clause, 1)[1].startswith(f"({TRUST}"), statement


def test_trust_function_is_hardened_against_search_path_forgery():
    sql = trust_function_sql("ares_runtime")
    assert "SECURITY INVOKER" in sql and "STABLE" in sql
    assert "SET search_path = pg_catalog, pg_temp" in sql
    assert "pg_catalog.pg_has_role(current_user, 'ares_runtime', 'MEMBER')" in sql
    assert "SECURITY DEFINER" not in sql


def test_unbound_function_is_explicit():
    assert trust_function_body(None).strip() == "SELECT true"


@pytest.mark.parametrize("role", ["", "Ares", "1ares", "ares-runtime", "x'; DROP ROLE y; --", "a" * 64])
def test_invalid_role_names_never_reach_sql(role):
    with pytest.raises(PostgresRlsTrustError) as exc:
        trust_function_sql(role)
    assert exc.value.reason_code == "RLS_TRUST_ROLE_INVALID"


def test_role_matrix_creates_the_trust_role_without_login_for_processes_only():
    names = prov.RoleNames.from_prefix("ares")
    sql = prov.roles_phase_sql("ares", names)
    assert names.runtime == "ares_runtime" and names.runtime in names.all()
    assert any("CREATE ROLE \"ares_runtime\" NOLOGIN" in s for s in sql)
    assert 'ALTER ROLE "ares_runtime" NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION' in sql
    grants = [s for s in sql if s.startswith('GRANT "ares_runtime" TO')]
    assert grants == ['GRANT "ares_runtime" TO "ares_app", "ares_worker", "ares_owner"']
    assert not any("ares_runtime" in s for s in prov.grants_phase_sql("ares", names, set()))


def test_trust_errors_become_typed_server_refusals(monkeypatch):
    def _refuse(_engine):
        raise PostgresRlsTrustError("SERVER_RLS_TRUST_UNBOUND", "x")

    monkeypatch.setattr(server_profile, "database_healthcheck", lambda db: None)
    monkeypatch.setattr(server_profile, "verify_postgres_rls_without_ddl", _refuse)
    with pytest.raises(server_profile.ServerProfileError) as exc:
        server_profile.verify_server_schema(object.__new__(type("E", (), {})))
    assert exc.value.reason_code == "SERVER_RLS_TRUST_UNBOUND"


def test_sqlite_stays_untouched():
    from sqlalchemy import create_engine

    engine = create_engine("sqlite://")
    assert postgres_rls.ensure_postgres_rls_policies(engine) == []
    assert postgres_rls.verify_postgres_rls_without_ddl(engine) == []


def test_operating_examples_carry_the_trust_role():
    smoke = (BACKEND / "container" / "ci_smoke.sh").read_text(encoding="utf-8")
    example = (BACKEND.parent / "docs" / "bank" / "deployment-beispiel.yaml").read_text(encoding="utf-8")
    assert "DB_RLS_TRUST_ROLE=ares_runtime" in smoke
    assert 'DB_RLS_TRUST_ROLE: "${ARES_DB_RLS_TRUST_ROLE}"' in example
