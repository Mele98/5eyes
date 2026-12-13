"""H-226 B1b: SQL der Rollenmatrix, ohne PostgreSQL.

Die Wirkung belegt ``test_postgres_h226_b1b_role_matrix_live.py``; hier wird
der erzeugte Vertrag selbst gepinnt: nur Prozessrollen (keine Datenbankrolle
fuer Personen), keine privilegierte Rolle, kein Login als Owner, PUBLIC ohne
Rechte, keine Passwoerter im SQL, ungueltige Namen sperren.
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


def test_only_process_roles_exist():
    """AC-27/AC-57: keine Datenbankrolle fuer Personen (Support, Pruefung, Export).
    H-226 B5d: dazu die Vertrauensrolle ``ares_runtime`` ohne Login und ohne
    eigene Rechte (nur ihre Mitglieder wirken mit den RLS-Sitzungsvariablen)."""
    assert NAMES.all() == ("ares_owner", "ares_migrator", "ares_app", "ares_worker", "ares_runtime")
    assert prov.LOGIN_SUFFIXES == {"migrator", "app", "worker"}
    joined = "\n".join(prov.roles_phase_sql("ares", NAMES) + prov.grants_phase_sql("ares", NAMES, set()))
    for forbidden in ("readonly", "audit_export", "support"):
        assert forbidden not in joined


def test_every_role_is_unprivileged_and_owner_cannot_log_in():
    sql = prov.roles_phase_sql("ares", NAMES)
    for role in NAMES.all():
        alter = next(s for s in sql if s.startswith(f'ALTER ROLE "{role}"'))
        assert prov.ROLE_FLAGS in alter
        assert ("NOLOGIN" in alter) == (role in ("ares_owner", "ares_runtime"))


def test_schema_owned_by_owner_and_public_stripped():
    sql = prov.roles_phase_sql("ares", NAMES)
    assert 'ALTER SCHEMA "ares" OWNER TO "ares_owner"' in sql
    assert 'REVOKE ALL ON SCHEMA "ares" FROM PUBLIC' in sql
    assert 'GRANT "ares_owner" TO "ares_migrator"' in sql
    assert 'GRANT USAGE ON SCHEMA "ares" TO "ares_app", "ares_worker"' in sql
    assert not any("GRANT CREATE" in s or "ALL PRIVILEGES" in s for s in sql)


def test_grants_never_give_ddl():
    joined = "\n".join(prov.grants_phase_sql("ares", NAMES, {"clients", "audit_log"}))
    assert "CREATE" not in joined and "TRUNCATE" not in joined and "ALL PRIVILEGES" not in joined
    assert 'REVOKE ALL ON ALL TABLES IN SCHEMA "ares" FROM PUBLIC' in joined


def test_no_secret_ever_in_generated_sql():
    joined = "\n".join(prov.roles_phase_sql("ares", NAMES) + prov.grants_phase_sql("ares", NAMES, set()))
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
