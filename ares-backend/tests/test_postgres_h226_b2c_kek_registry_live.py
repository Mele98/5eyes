"""H-226 B2c live auf PostgreSQL: Register der Schluesselversionen (AC-50/AC-51).

Migrator-Schema wie beim Institut; das HSM ist mit dem Software-Schluesselbund
nachgestellt (registrierungspflichtig). Belegt:

* Web/Worker (App-Rolle mit allgemeinen DML-Rechten) koennen keine
  Schluesselversion registrieren, aber lesen; der Schema-Owner registriert;
* Zeilen sind unveraenderlich und werden nicht geloescht;
* der Start von Web/Worker (``verify_server_schema`` mit der App-Rolle) sperrt
  ohne registrierte Version und laeuft nach der Registrierung.

Uebersprungen ohne ``POSTGRES_TEST_DATABASE_URL``; im CI-Job ``postgres-rls``
Pflicht.
"""
from __future__ import annotations

import os

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

POSTGRES_URL = os.getenv("POSTGRES_TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not POSTGRES_URL,
    reason="POSTGRES_TEST_DATABASE_URL nicht gesetzt; ohne echtes Postgres nicht pruefbar",
)

from config import settings  # noqa: E402
from core import kek_provider  # noqa: E402
from core.kek_provider import KekProviderError  # noqa: E402
from tests.test_h226_b2c_kek_identity import _Hsm  # noqa: E402
from tests.test_postgres_h226_b1_server_roles_live import server_db  # noqa: E402,F401


@pytest.fixture()
def hsm_server(server_db, monkeypatch):  # noqa: F811
    from models.tenant import Tenant
    from tests.test_h226_dual_control import NOW, POLICY, ensure_officers

    monkeypatch.setattr(kek_provider, "LocalKeyringProvider", _Hsm)
    monkeypatch.setattr(kek_provider, "_CACHE", {})
    monkeypatch.setattr(settings, "server_profile", True, raising=False)
    monkeypatch.setattr(settings, "dual_control_policy", POLICY, raising=False)
    with Session(bind=server_db["owner"]) as db:
        db.execute(text("SELECT set_config('app.rls_bypass', 'on', false)"))
        db.add(Tenant(id="t-a", display_name="t-a", slug="t-a", hosting_tier="tier1", license_status="active",
                      max_users=5, is_active=1, created_at=NOW, updated_at=NOW))
        db.flush()
        ensure_officers(db)
        db.commit()
    return server_db


def _register(info):
    """Antrag + Freigabe (zwei Personen), Vollzug als Schema-Owner (Migrator)."""
    from models.users import User
    from scripts.kek_versions import register_kek_version
    from services import dual_control

    with Session(bind=info["owner"]) as db:
        db.execute(text("SELECT set_config('app.rls_bypass', 'on', false)"))
        request = dual_control.create_request(db, db.get(User, "officer-a-t-a"), "kek_version_register",
                                              {"version": settings.kek_current_version})
        dual_control.approve_request(db, db.get(User, "officer-b-t-a"), request.id)
        register_kek_version(db, request.id)
        db.commit()


def _insert(conn):
    conn.execute(text(
        "INSERT INTO kek_key_versions (id, provider_identity, version, check_envelope, check_digest, "
        "request_id, requested_by, approved_by, created_at) VALUES ('x', 'pkcs11:TEST-0001', 'v9', "
        "'akw1.local.v9.AAAA', '00', NULL, 'a', 'b', '2026-12-09')"))


def test_only_the_schema_owner_registers_and_rows_are_immutable(hsm_server):
    app = hsm_server["app_engine"]()
    with pytest.raises(DBAPIError) as exc, app.begin() as conn:
        _insert(conn)
    assert "only the schema owner" in str(exc.value)
    _register(hsm_server)
    with app.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM kek_key_versions")).scalar() == 1
    for statement in ("UPDATE kek_key_versions SET approved_by = 'x'", "DELETE FROM kek_key_versions"):
        for engine in (hsm_server["owner"], app):
            with pytest.raises(DBAPIError), engine.begin() as conn:
                conn.execute(text(statement))


def test_four_eyes_is_enforced_by_the_database(hsm_server):
    with pytest.raises(DBAPIError) as exc, hsm_server["owner"].begin() as conn:
        conn.execute(text(
            "INSERT INTO kek_key_versions (id, provider_identity, version, check_envelope, check_digest, "
            "request_id, requested_by, approved_by, created_at) VALUES ('y', 'p', 'v1', 'e', 'd', 'r', 'a', 'a', "
            "'n')"))
    assert "ck_kek_key_versions_four_eyes" in str(exc.value)


def test_web_start_needs_a_registered_and_verified_version(hsm_server):
    from services.server_profile import verify_server_schema

    app = hsm_server["app_engine"]()
    with pytest.raises(KekProviderError) as exc:
        verify_server_schema(app)
    assert str(exc.value.reason_code) == "KEK_VERSION_UNREGISTERED"
    _register(hsm_server)
    monkeypatch_cache = kek_provider._CACHE
    monkeypatch_cache.clear()  # frischer Prozess: nichts vorab geprueft
    verify_server_schema(app)
    assert settings.kek_current_version in kek_provider.current_provider().verified_versions
