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
