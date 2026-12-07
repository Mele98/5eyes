"""H-226 B2 live auf PostgreSQL: Kundenschluessel verpacken und umverpacken.

Echte Alembic-Kette (inkl. f1e7c3a9b5d4) in ein Wegwerf-Schema:

* Klartext-Altbestand wird vom Migratorpfad (``rewrap_client_pii_keys``)
  verpackt, eine neue Schluesselversion wird umverpackt;
* die Trigger-Funktion erlaubt genau Verpacken/Umverpacken und weist ab:
  Umschlag -> Klartext, Wiederbeleben nach Vernichtung, Aenderung der key_id,
  DELETE.

Uebersprungen ohne ``POSTGRES_TEST_DATABASE_URL``; im CI-Job ``postgres-rls``
Pflicht.
"""
from __future__ import annotations

import base64
import os
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

POSTGRES_URL = os.getenv("POSTGRES_TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not POSTGRES_URL,
    reason="POSTGRES_TEST_DATABASE_URL nicht gesetzt; ohne echtes Postgres nicht pruefbar",
)

BACKEND_ROOT = Path(__file__).resolve().parents[1]
for _path in (str(BACKEND_ROOT), str(BACKEND_ROOT / "tests")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from config import settings  # noqa: E402
from core.kek_provider import is_wrapped, parse_envelope  # noqa: E402
from services.pii_vault import rewrap_client_pii_keys  # noqa: E402
from tests.test_postgres_mandate_evidence_tenant_boundary_live import _alembic_cfg, _qi, _scoped_url  # noqa: E402

K1 = base64.b64encode(bytes(range(32))).decode()
K2 = base64.b64encode(bytes(range(32, 64))).decode()


@pytest.fixture()
def pg(monkeypatch):
    import psycopg  # noqa: F401
    from alembic import command

    assert POSTGRES_URL is not None
    monkeypatch.setattr(settings, "kek_provider", "local", raising=False)
    monkeypatch.setattr(settings, "kek_local_keyring", '{"v1": "%s", "v2": "%s"}' % (K1, K2), raising=False)
    monkeypatch.setattr(settings, "kek_current_version", "v1", raising=False)
    schema = f"h226k_{uuid.uuid4().hex[:12]}"
    admin = create_engine(POSTGRES_URL, future=True)
    with admin.begin() as conn:
        conn.execute(text(f"CREATE SCHEMA {_qi(schema)}"))
    scoped = _scoped_url(POSTGRES_URL, schema)
    engine = create_engine(scoped, future=True)
    try:
        command.upgrade(_alembic_cfg(scoped), "head")
        yield engine
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f"DROP SCHEMA IF EXISTS {_qi(schema)} CASCADE"))
        admin.dispose()


def _ensure_client(conn, client_id: str) -> None:
    """H-226 B5f (AC-66): ein Kundenschluessel braucht seinen Kunden (der
    Trigger leitet den Mandanten daraus ab; verwaiste Schluessel sperrt er)."""
    from tests.test_tenant_database_boundary import _raw_insert

    if not conn.execute(text("SELECT 1 FROM tenants WHERE id = 't-k'")).scalar():
        _raw_insert(conn, "tenants", id="t-k", display_name="t-k", slug="t-k")
        _raw_insert(conn, "users", id="adv-k", username="adv-k", tenant_id="t-k", role="advisor")
    if not conn.execute(text("SELECT 1 FROM clients WHERE id = :c"), {"c": client_id}).scalar():
        _raw_insert(conn, "clients", id=client_id, client_number=f"N-{client_id}", tenant_id="t-k",
                    advisor_id="adv-k")


def _insert_legacy(engine, client_id: str) -> str:
    key = base64.urlsafe_b64encode(os.urandom(32)).decode()
    with engine.begin() as conn:
        _ensure_client(conn, client_id)
        conn.execute(text("INSERT INTO client_pii_keys (client_id, key_id, key_material, created_at) "
                          "VALUES (:c, :k, :m, '2026-12-06T00:00:00Z')"),
                     {"c": client_id, "k": uuid.uuid4().hex, "m": key})
    return key


def _material(engine, client_id: str) -> str | None:
    with engine.connect() as conn:
        return conn.execute(text("SELECT key_material FROM client_pii_keys WHERE client_id = :c"),
                            {"c": client_id}).scalar()


def _rejected(engine, sql: str, params: dict) -> bool:
    try:
        with engine.begin() as conn:
            conn.execute(text(sql), params)
    except DBAPIError as exc:
        return "shred-only" in str(exc)
    return False


def test_migrator_path_wraps_legacy_and_rotates(pg, monkeypatch):
    _insert_legacy(pg, "c-legacy")
    with Session(bind=pg) as db:
        assert rewrap_client_pii_keys(db) == {"wrapped": 1, "rotated": 0, "unchanged": 0}
        db.commit()
    assert is_wrapped(_material(pg, "c-legacy"))
    monkeypatch.setattr(settings, "kek_current_version", "v2", raising=False)
    with Session(bind=pg) as db:
        assert rewrap_client_pii_keys(db) == {"wrapped": 0, "rotated": 1, "unchanged": 0}
        db.commit()
    assert parse_envelope(_material(pg, "c-legacy"))[1] == "v2"


def test_trigger_allows_only_wrap_and_rewrap(pg):
    _insert_legacy(pg, "c-t")
    with Session(bind=pg) as db:
        rewrap_client_pii_keys(db)
        db.commit()
    wrapped = _material(pg, "c-t")
    assert _rejected(pg, "UPDATE client_pii_keys SET key_material = 'plain' WHERE client_id = :c", {"c": "c-t"})
    assert _rejected(pg, "UPDATE client_pii_keys SET key_id = 'other' WHERE client_id = :c", {"c": "c-t"})
    assert _rejected(pg, "DELETE FROM client_pii_keys WHERE client_id = :c", {"c": "c-t"})
    assert _material(pg, "c-t") == wrapped
    with pg.begin() as conn:
        conn.execute(text("UPDATE client_pii_keys SET key_material = NULL, shredded_at = '2026-12-06T01:00:00Z' "
                          "WHERE client_id = :c"), {"c": "c-t"})
    assert _rejected(pg, "UPDATE client_pii_keys SET key_material = :m WHERE client_id = :c",
                     {"m": wrapped, "c": "c-t"})


def test_downgrade_up_down_up_contract(pg):
    """C-H238-01 auf PostgreSQL: ohne Umschlag Down/Up moeglich; mit Umschlag
    bricht der Downgrade ab und Revision, Funktion und Zeile bleiben unveraendert."""
    from alembic import command

    cfg = _alembic_cfg(pg.url.render_as_string(hide_password=False))

    def revision():
        with pg.connect() as conn:
            return conn.execute(text("SELECT version_num FROM alembic_version")).scalar()

    def function_body():
        with pg.connect() as conn:
            return conn.execute(text("SELECT prosrc FROM pg_proc WHERE proname = 'client_pii_keys_shred_only' "
                                     "AND pronamespace = (SELECT oid FROM pg_namespace "
                                     "WHERE nspname = current_schema())")).scalar()

    command.downgrade(cfg, "a9c4e2f7b1d3")
    assert "akw1." not in function_body()
    command.upgrade(cfg, "f1e7c3a9b5d4")  # B2-Stand; spaetere Koepfe (B4a) sind hier unbeteiligt
    assert revision() == "f1e7c3a9b5d4" and "akw1." in function_body()
    _insert_legacy(pg, "c-down")
    with Session(bind=pg) as db:
        rewrap_client_pii_keys(db)
        db.commit()
    wrapped = _material(pg, "c-down")
    with pytest.raises(Exception, match="KEK_DOWNGRADE_BLOCKED"):
        command.downgrade(cfg, "a9c4e2f7b1d3")
    assert revision() == "f1e7c3a9b5d4" and "akw1." in function_body()
    assert _material(pg, "c-down") == wrapped
    command.upgrade(cfg, "head")


def test_tenant_dek_rewrap_source_contract(pg, monkeypatch):
    """C-H242-01 auf PostgreSQL: ohne Generation 2 kein Quellschluessel noetig;
    Generation 2 ohne gueltige Quelle -> typisiert, nichts geaendert; mit Quelle
    -> verpackt."""
    from cryptography.fernet import Fernet

    from core.kek_provider import KekProviderError
    from models.tenant import Tenant
    from services import tenant_crypto
    from services.tenant_context import operator_bypass

    master = Fernet.generate_key().decode()
    now = "2026-12-06T00:00:00Z"
    with Session(bind=pg) as db:
        for tid in ("t-2", "t-3"):
            db.add(Tenant(id=tid, display_name=tid, slug=tid, hosting_tier="tier2", license_status="active",
                          max_users=1, is_active=1, created_at=now, updated_at=now))
        db.commit()
        monkeypatch.setattr(settings, "tenant_master_kek", "", raising=False)
        tenant_crypto.get_tenant_dek(db, "t-3")  # Generation 3 (Provider)
        db.commit()
        assert tenant_crypto.rewrap_tenant_deks_to_provider(db, read_scope=operator_bypass)["unchanged"] == 1

    def state():
        with pg.connect() as conn:
            return conn.execute(text("SELECT id, kek_version, encrypted_dek FROM tenants ORDER BY id")).all()

    with Session(bind=pg) as db:
        monkeypatch.setattr(settings, "kek_provider", "", raising=False)
        monkeypatch.setattr(settings, "tenant_master_kek", master, raising=False)
        tenant_crypto.get_tenant_dek(db, "t-2")  # Generation 2 (Master-KEK)
        db.commit()
    monkeypatch.setattr(settings, "kek_provider", "local", raising=False)
    before = state()
    for source in ("", Fernet.generate_key().decode()):
        monkeypatch.setattr(settings, "tenant_master_kek", source, raising=False)
        with Session(bind=pg) as db:
            with pytest.raises(KekProviderError, match="Generation 2") as exc:
                tenant_crypto.rewrap_tenant_deks_to_provider(db, read_scope=operator_bypass)
            assert str(exc.value.reason_code) == "TENANT_DEK_REWRAP_SOURCE_REQUIRED"
            db.rollback()
        assert state() == before
    monkeypatch.setattr(settings, "tenant_master_kek", master, raising=False)
    with Session(bind=pg) as db:
        assert tenant_crypto.rewrap_tenant_deks_to_provider(db, read_scope=operator_bypass)["wrapped"] == 1
        db.commit()
    assert {row.kek_version for row in state()} == {tenant_crypto.PROVIDER_KEK_VERSION}
