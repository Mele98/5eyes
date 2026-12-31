"""H-226 B2b: Mandanten-DEK ueber den Schluesselprovider (Generation 3).

* Mit Provider entstehen neue Mandanten-DEKs nur als Umschlag (Generation 3);
  Ver-/Entschluesselung (z. B. TOTP-Geheimnisse) laeuft unveraendert.
* Ein vertauschter Umschlag eines anderen Mandanten oeffnet nie (AAD).
* Generation 2 (Master-KEK) ist im Serverprofil gesperrt, bis
  ``rewrap_tenant_deks_to_provider`` umverpackt; die Daten bleiben lesbar,
  weil der DEK selbst gleich bleibt; Rotation auf neue Provider-Version.
* Der Offline-Rewrap der Master-KEK beruehrt Generation 3 nicht.
* Im Serverprofil mit Provider ist die Master-KEK keine Startpflicht mehr;
  ohne Provider (Desktop) bleibt sie Pflicht.
"""
from __future__ import annotations

import base64
import datetime
import json
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import models  # noqa: F401
from config import KekStoreError, require_tenant_master_kek, settings
from core.kek_provider import KekProviderError, is_wrapped, parse_envelope
from database import Base
from models.tenant import Tenant
from services import tenant_crypto

NOW = datetime.datetime(2026, 12, 6, tzinfo=datetime.UTC).isoformat()
K1 = base64.b64encode(bytes(range(32))).decode()
K2 = base64.b64encode(bytes(range(32, 64))).decode()
MASTER = Fernet.generate_key().decode()


@pytest.fixture()
def tenants(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "tenant_master_kek", MASTER, raising=False)
    monkeypatch.setattr(settings, "kek_provider", "local", raising=False)
    monkeypatch.setattr(settings, "kek_local_keyring", '{"v1": "%s", "v2": "%s"}' % (K1, K2), raising=False)
    monkeypatch.setattr(settings, "kek_current_version", "v1", raising=False)
    monkeypatch.setattr(settings, "server_profile", False, raising=False)
    engine = create_engine(f"sqlite:///{tmp_path / 'b2b.db'}")
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as db:
        for tid in ("t-a", "t-b"):
            db.add(Tenant(id=tid, display_name=tid, slug=tid, hosting_tier="tier2", license_status="active",
                          max_users=5, is_active=1, created_at=NOW, updated_at=NOW))
        db.commit()
    yield factory
    engine.dispose()


def _tenant(db, tid):
    return db.get(Tenant, tid)


def test_new_tenant_dek_is_provider_wrapped_and_works(tenants):
    with tenants() as db:
        token = tenant_crypto.encrypt_for_tenant(db, "t-a", b"totp-geheimnis")
        tenant = _tenant(db, "t-a")
        db.refresh(tenant)
        assert tenant.kek_version == tenant_crypto.PROVIDER_KEK_VERSION
        assert is_wrapped(tenant.encrypted_dek) and parse_envelope(tenant.encrypted_dek)[1] == "v1"
        assert tenant_crypto.decrypt_for_tenant(db, "t-a", token) == b"totp-geheimnis"


def test_swapped_envelope_of_another_tenant_never_opens(tenants):
    with tenants() as db:
        tenant_crypto.get_tenant_dek(db, "t-a")
        tenant_crypto.get_tenant_dek(db, "t-b")
        a, b = _tenant(db, "t-a"), _tenant(db, "t-b")
        db.refresh(a)
        db.refresh(b)
        a.encrypted_dek = b.encrypted_dek
        db.commit()
        with pytest.raises(KekProviderError) as exc:
            tenant_crypto.get_tenant_dek(db, "t-a")
        assert str(exc.value.reason_code) == "KEK_UNWRAP_REJECTED"


def test_master_generation_blocks_in_server_profile_until_rewrapped(tenants, monkeypatch):
    monkeypatch.setattr(settings, "kek_provider", "", raising=False)
    with tenants() as db:
        token = tenant_crypto.encrypt_for_tenant(db, "t-a", b"alt")  # Generation 2
        assert _tenant(db, "t-a").kek_version == tenant_crypto.CURRENT_KEK_VERSION
        monkeypatch.setattr(settings, "kek_provider", "local", raising=False)
        monkeypatch.setattr(settings, "server_profile", True, raising=False)
        with pytest.raises(KekProviderError) as exc:
            tenant_crypto.decrypt_for_tenant(db, "t-a", token)
        assert str(exc.value.reason_code) == "TENANT_DEK_NOT_WRAPPED"
        assert tenant_crypto.rewrap_tenant_deks_to_provider(db) == {"wrapped": 1, "rotated": 0, "unchanged": 0}
        db.commit()
        assert tenant_crypto.decrypt_for_tenant(db, "t-a", token) == b"alt"
        monkeypatch.setattr(settings, "kek_current_version", "v2", raising=False)
        assert tenant_crypto.rewrap_tenant_deks_to_provider(db) == {"wrapped": 0, "rotated": 1, "unchanged": 0}
        db.commit()
        assert parse_envelope(_tenant(db, "t-a").encrypted_dek)[1] == "v2"
        assert tenant_crypto.decrypt_for_tenant(db, "t-a", token) == b"alt"


def test_provider_outage_blocks_tenant_dek(tenants, monkeypatch):
    with tenants() as db:
        token = tenant_crypto.encrypt_for_tenant(db, "t-a", b"x")
        monkeypatch.setattr(settings, "kek_provider", "kms", raising=False)
        with pytest.raises(KekProviderError) as exc:
            tenant_crypto.decrypt_for_tenant(db, "t-a", token)
        assert str(exc.value.reason_code) == "KEK_PROVIDER_UNAVAILABLE"


def test_master_rewrap_leaves_provider_generation_untouched(tenants, monkeypatch):
    with tenants() as db:
        tenant_crypto.get_tenant_dek(db, "t-a")  # Generation 3
        before = _tenant(db, "t-a").encrypted_dek
        weak = "kurz"  # schwache Bestands-Passphrase: der Offline-Rewrap ist dafuer gedacht
        result = tenant_crypto.rewrap_tenant_deks_to_master_kek(
            db, source_kek=weak, target_kek=Fernet.generate_key())
        assert result.count == 0  # nur Generation 2 wird umverpackt
        assert _tenant(db, "t-a").encrypted_dek == before


def test_master_kek_is_not_required_in_server_profile_with_provider():
    base = dict(tenant_master_kek="", secret_key="x" * 40)
    require_tenant_master_kek(SimpleNamespace(server_profile=True, kek_provider="local", **base))
    with pytest.raises(KekStoreError):
        require_tenant_master_kek(SimpleNamespace(server_profile=False, kek_provider="", **base))
    with pytest.raises(KekStoreError):
        require_tenant_master_kek(SimpleNamespace(server_profile=True, kek_provider="", **base))
    with pytest.raises(KekStoreError):  # gesetzt, aber ungueltig -> weiterhin abgelehnt
        require_tenant_master_kek(SimpleNamespace(server_profile=True, kek_provider="local",
                                                  tenant_master_kek="changeme", secret_key="x" * 40))


# --- C-H242-01: Altbestand ohne Quell-Master-KEK endet typisiert ---------------

def _gen2_and_gen3(tenants, monkeypatch):
    """t-a unter Master-KEK (Generation 2), t-b ueber den Provider (Generation 3)."""
    monkeypatch.setattr(settings, "kek_provider", "", raising=False)
    with tenants() as db:
        tenant_crypto.get_tenant_dek(db, "t-a")
        db.commit()
    monkeypatch.setattr(settings, "kek_provider", "local", raising=False)
    with tenants() as db:
        tenant_crypto.get_tenant_dek(db, "t-b")
        db.commit()
    with tenants() as db:
        return {tid: (_tenant(db, tid).kek_version, _tenant(db, tid).encrypted_dek) for tid in ("t-a", "t-b")}


def _state(tenants):
    with tenants() as db:
        return {tid: (_tenant(db, tid).kek_version, _tenant(db, tid).encrypted_dek) for tid in ("t-a", "t-b")}


def test_provider_only_database_needs_no_source_master_kek(tenants, monkeypatch):
    monkeypatch.setattr(settings, "tenant_master_kek", "", raising=False)
    with tenants() as db:
        tenant_crypto.get_tenant_dek(db, "t-a")
        db.commit()
        assert tenant_crypto.rewrap_tenant_deks_to_provider(db) == {"wrapped": 0, "rotated": 0, "unchanged": 1}


@pytest.mark.parametrize("source", ["", Fernet.generate_key().decode()], ids=["fehlt", "passt_nicht"])
def test_generation2_without_valid_source_is_typed_and_changes_nothing(tenants, monkeypatch, source):
    before = _gen2_and_gen3(tenants, monkeypatch)
    assert before["t-a"][0] == tenant_crypto.CURRENT_KEK_VERSION
    assert before["t-b"][0] == tenant_crypto.PROVIDER_KEK_VERSION
    monkeypatch.setattr(settings, "kek_current_version", "v2", raising=False)  # t-b waere zu rotieren
    monkeypatch.setattr(settings, "tenant_master_kek", source, raising=False)
    with tenants() as db:
        with pytest.raises(KekProviderError) as exc:
            tenant_crypto.rewrap_tenant_deks_to_provider(db)
        assert str(exc.value.reason_code) == "TENANT_DEK_REWRAP_SOURCE_REQUIRED"
        db.rollback()
    assert _state(tenants) == before


def test_generation2_with_valid_source_is_wrapped(tenants, monkeypatch):
    _gen2_and_gen3(tenants, monkeypatch)
    with tenants() as db:
        assert tenant_crypto.rewrap_tenant_deks_to_provider(db) == {"wrapped": 1, "rotated": 0, "unchanged": 1}
        db.commit()
    assert {v[0] for v in _state(tenants).values()} == {tenant_crypto.PROVIDER_KEK_VERSION}


def _run_migrator_cli(engine, monkeypatch, capsys):
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "scripts" / "server_migrate.py"
    spec = importlib.util.spec_from_file_location("h242_server_migrate", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for name in ("require_process_role", "refuse_owner_db_settings", "ensure_tenant_master_kek",
                 "require_tenant_master_kek", "seed_reference_data"):  # d1chf2: Steuer- und Referenzdaten-Seed
        monkeypatch.setattr(module, name, lambda *a, **k: None)
    monkeypatch.setattr(module, "run_migrator", lambda *_a, **_k: {"status": "migrated"})
    monkeypatch.setattr(module, "rewrap_client_pii_keys", lambda *_a, **_k: {})
    monkeypatch.setattr(module, "engine", engine)
    code = module.main([])
    out = capsys.readouterr()
    return module, code, out


def test_migrator_cli_refuses_typed_without_traceback(tenants, monkeypatch, capsys):
    before = _gen2_and_gen3(tenants, monkeypatch)
    monkeypatch.setattr(settings, "tenant_master_kek", "", raising=False)
    engine = tenants.kw["bind"]
    module, code, out = _run_migrator_cli(engine, monkeypatch, capsys)
    assert code == 2 and "Traceback" not in out.err
    assert json.loads(out.err) == {"status": "refused", "reason_code": "TENANT_DEK_REWRAP_SOURCE_REQUIRED"}
    assert _state(tenants) == before
    # Jeder andere Fehler des Rewraps endet ebenfalls typisiert.
    def _boom(*_a, **_k):
        raise tenant_crypto.TenantCryptoError("synthetisch")
    monkeypatch.setattr(module, "rewrap_tenant_deks_to_provider", _boom)
    assert module.main([]) == 2
    assert json.loads(capsys.readouterr().err)["reason_code"] == "TENANT_DEK_REWRAP_FAILED"
