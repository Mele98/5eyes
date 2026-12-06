"""H-226 B1b: SQL der Rollenmatrix, ohne PostgreSQL.

Die Wirkung belegt ``test_postgres_h226_b1b_role_matrix_live.py``; hier wird
der erzeugte Vertrag selbst gepinnt: keine privilegierte Rolle, kein Login als
Owner, PUBLIC ohne Rechte, keine Passwoerter im SQL, ungueltige Namen sperren.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import provision_postgres_roles as prov  # noqa: E402

NAMES = prov.RoleNames.from_prefix("ares")


def test_six_roles_with_fixed_suffixes():
    assert NAMES.all() == ("ares_owner", "ares_migrator", "ares_app", "ares_worker",
                           "ares_readonly", "ares_audit_export")


def test_every_role_is_unprivileged_and_owner_cannot_log_in():
    sql = prov.roles_phase_sql("ares", NAMES)
    for role in NAMES.all():
        alter = next(s for s in sql if s.startswith(f'ALTER ROLE "{role}"'))
        assert prov.ROLE_FLAGS in alter
        assert ("NOLOGIN" in alter) == (role == "ares_owner")


def test_schema_owned_by_owner_and_public_stripped():
    sql = prov.roles_phase_sql("ares", NAMES)
    assert 'ALTER SCHEMA "ares" OWNER TO "ares_owner"' in sql
    assert 'REVOKE ALL ON SCHEMA "ares" FROM PUBLIC' in sql
    assert 'GRANT "ares_owner" TO "ares_migrator"' in sql
    assert not any("GRANT CREATE" in s or "ALL PRIVILEGES" in s for s in sql)


def test_grants_never_give_ddl_and_deny_credentials_to_readonly():
    tables = set(prov.AUDIT_TABLES) | set(prov.READONLY_DENIED_TABLES) | {"clients"}
    sql = prov.grants_phase_sql("ares", NAMES, tables)
    joined = "\n".join(sql)
    assert "CREATE" not in joined and "TRUNCATE" not in joined and "ALL PRIVILEGES" not in joined
    for table in prov.READONLY_DENIED_TABLES:
        assert f'REVOKE ALL ON "ares"."{table}" FROM "ares_readonly"' in sql
    for table in prov.AUDIT_TABLES:
        assert f'GRANT SELECT ON "ares"."{table}" TO "ares_audit_export"' in sql
    assert not any("ares_audit_export" in s and "clients" in s for s in sql)


def test_readonly_revokes_follow_the_general_select_grant():
    sql = prov.grants_phase_sql("ares", NAMES, set(prov.READONLY_DENIED_TABLES))
    general = sql.index('GRANT SELECT ON ALL TABLES IN SCHEMA "ares" TO "ares_readonly"')
    assert all(sql.index(f'REVOKE ALL ON "ares"."{t}" FROM "ares_readonly"') > general
               for t in prov.READONLY_DENIED_TABLES)


def test_no_secret_ever_in_generated_sql():
    joined = "\n".join(prov.roles_phase_sql("ares", NAMES)
                       + prov.grants_phase_sql("ares", NAMES, set(prov.AUDIT_TABLES)))
    assert "PASSWORD" not in joined.upper()


@pytest.mark.parametrize("bad", ["", "Ares", "ares;drop", "1ares", "a" * 60, 'ares"x'])
def test_invalid_names_are_refused(bad):
    with pytest.raises(prov.ProvisioningRefused):
        prov.RoleNames.from_prefix(bad)
    with pytest.raises(prov.ProvisioningRefused):
        prov.roles_phase_sql(bad, NAMES)


def test_cli_prints_sql_and_refuses_apply_without_admin_env():
    out = subprocess.run([sys.executable, str(SCRIPTS / "provision_postgres_roles.py"), "--schema", "ares",
                          "--prefix", "ares", "--phase", "roles"], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0 and 'CREATE SCHEMA IF NOT EXISTS "ares"' in out.stdout
    refused = subprocess.run([sys.executable, str(SCRIPTS / "provision_postgres_roles.py"), "--schema", "ares",
                              "--prefix", "ares", "--phase", "grants", "--apply", "--admin-env",
                              "H226_NOT_SET_ANYWHERE"], capture_output=True, text=True, timeout=60)
    assert refused.returncode == 2 and "ROLE_PROVISIONING_ADMIN_ENV_MISSING" in refused.stderr
