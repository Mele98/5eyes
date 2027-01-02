"""H-226 B2b live: Schluesselprovider ueber PKCS#11 gegen ein echtes Token (SoftHSM).

CI-Schritt im Job ``postgres-rls`` (SoftHSM2-Token, Pflicht). Belegt:

* Verpacken/Entpacken laeuft im HSM (AES-256-GCM), frischer Nonce;
* fremder Kontext (AAD) und unbekannte Version werden typisiert abgewiesen;
* der Schluessel ist nicht auslesbar (CKA_VALUE gesperrt) und ein
  exportierbarer Schluessel wird nicht verwendet (``KEK_KEY_EXPORTABLE``);
* falsche PIN sperrt typisiert, ohne die PIN zu nennen;
* Rotation v1 -> v2; PII-Tresor und Mandanten-DEK funktionieren ueber das HSM;
* H-226 B2c: falsche Seriennummer bzw. Bibliotheks-Pruefsumme sperren;
  Pruefumschlag im HSM, Verpacken im Serverprofil erst nach der Pruefung.

Uebersprungen ohne ``ARES_PKCS11_TEST_LIBRARY``; mit
``ARES_PKCS11_TEST_REQUIRED=1`` ist fehlende Umgebung ein Fehler.
"""
from __future__ import annotations

import datetime
import os

import pytest

LIBRARY = os.getenv("ARES_PKCS11_TEST_LIBRARY", "")
TOKEN = os.getenv("ARES_PKCS11_TEST_TOKEN", "")
PIN = os.getenv("ARES_PKCS11_TEST_PIN", "")
REQUIRED = os.getenv("ARES_PKCS11_TEST_REQUIRED") == "1"
PREFIX = "ares-test-"

if REQUIRED and not (LIBRARY and TOKEN and PIN):
    raise RuntimeError("ARES_PKCS11_TEST_REQUIRED=1, aber Bibliothek/Token/PIN fehlen")

pytestmark = pytest.mark.skipif(not (LIBRARY and TOKEN and PIN),
                                reason="ARES_PKCS11_TEST_LIBRARY nicht gesetzt; ohne HSM nicht pruefbar")

from config import settings  # noqa: E402
from core.kek_provider import (  # noqa: E402
    KekProviderError,
    KeyContext,
    Pkcs11Provider,
    parse_envelope,
    rewrap_key,
    unwrap_key,
    wrap_key,
)

CTX = KeyContext("client_pii_key", "client-hsm")


@pytest.fixture(scope="module")
def token_keys():
    import pkcs11

    lib = pkcs11.lib(LIBRARY)
    token = lib.get_token(token_label=TOKEN)
    labels = []
    with token.open(rw=True, user_pin=PIN) as session:
        for version in ("v1", "v2"):
            label = f"{PREFIX}{version}"
            session.generate_key(pkcs11.KeyType.AES, 256, label=label, store=True,
                                 template={pkcs11.Attribute.SENSITIVE: True,
                                           pkcs11.Attribute.EXTRACTABLE: False})
            labels.append(label)
        label = f"{PREFIX}exp"
        session.generate_key(pkcs11.KeyType.AES, 256, label=label, store=True,
                             template={pkcs11.Attribute.SENSITIVE: False,
                                       pkcs11.Attribute.EXTRACTABLE: True})
        labels.append(label)
    _IDENTITY.update(_identity(token))
    yield token
    with token.open(rw=True, user_pin=PIN) as session:
        for label in labels:
            for obj in session.get_objects({pkcs11.Attribute.LABEL: label}):
                obj.destroy()


def _identity(token) -> dict:
    """H-226 B2c: feste Identitaet (Seriennummer des Tokens, SHA-256 der Bibliothek)."""
    import hashlib
    from pathlib import Path

    from core.kek_provider import token_serial_of

    return {"token_serial": token_serial_of(token),
            "library_sha256": hashlib.sha256(Path(LIBRARY).read_bytes()).hexdigest()}


_IDENTITY: dict = {}


def _provider(current="v1", pin=PIN) -> Pkcs11Provider:
    return Pkcs11Provider(LIBRARY, TOKEN, pin, PREFIX, current, **_IDENTITY)


def test_wrap_unwrap_inside_the_hsm(token_keys):
    p = _provider()
    env = wrap_key(p, b"d" * 32, CTX)
    assert parse_envelope(env)[:2] == ("pkcs11", "v1")
    assert unwrap_key(p, env, CTX) == b"d" * 32
    assert wrap_key(p, b"d" * 32, CTX) != env


def test_foreign_context_and_unknown_version_are_rejected(token_keys):
    p = _provider()
    env = wrap_key(p, b"d" * 32, CTX)
    with pytest.raises(KekProviderError) as exc:
        unwrap_key(p, env, KeyContext("client_pii_key", "other-client"))
    assert str(exc.value.reason_code) == "KEK_UNWRAP_REJECTED", str(exc.value)
    head, _, tail = env.rpartition(".")
    with pytest.raises(KekProviderError) as exc:
        unwrap_key(p, head + "." + ("A" if tail[0] != "A" else "B") + tail[1:], CTX)
    assert str(exc.value.reason_code) == "KEK_UNWRAP_REJECTED", str(exc.value)
    with pytest.raises(KekProviderError) as exc:
        wrap_key(_provider("v9"), b"d" * 32, CTX)
    assert str(exc.value.reason_code) == "KEK_VERSION_UNKNOWN"


def test_key_value_cannot_be_read_and_exportable_key_is_refused(token_keys):
    import pkcs11

    with token_keys.open(user_pin=PIN) as session:
        key = session.get_key(label=f"{PREFIX}v1")
        with pytest.raises(pkcs11.exceptions.AttributeSensitive):
            key[pkcs11.Attribute.VALUE]
    with pytest.raises(KekProviderError) as exc:
        wrap_key(_provider("exp"), b"d" * 32, CTX)
    assert str(exc.value.reason_code) == "KEK_KEY_EXPORTABLE"


def test_wrong_pin_blocks_typed_without_revealing_it(token_keys):
    with pytest.raises(KekProviderError) as exc:
        wrap_key(_provider(pin="0000-falsch"), b"d" * 32, CTX)
    assert str(exc.value.reason_code) == "KEK_PROVIDER_UNAVAILABLE"
    assert "0000-falsch" not in str(exc.value) and PIN not in str(exc.value)


def test_rotation_to_new_version(token_keys):
    old, new = _provider("v1"), _provider("v2")
    env = wrap_key(old, b"r" * 32, CTX)
    rotated = rewrap_key(new, env, CTX)
    assert parse_envelope(rotated)[1] == "v2" and unwrap_key(new, rotated, CTX) == b"r" * 32


def test_pii_vault_and_tenant_dek_through_the_hsm(token_keys, tmp_path, monkeypatch):
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import sessionmaker

    import models  # noqa: F401
    from database import Base
    from models.tenant import Tenant
    from services import pii_vault, tenant_crypto

    for key, value in {"kek_provider": "pkcs11", "kek_pkcs11_library": LIBRARY, "kek_pkcs11_token_label": TOKEN,
                       "kek_pkcs11_pin": PIN, "kek_pkcs11_key_label_prefix": PREFIX,
                       "kek_current_version": "v1", "server_profile": False,
                       "kek_pkcs11_token_serial": _IDENTITY["token_serial"],
                       "kek_pkcs11_library_sha256": _IDENTITY["library_sha256"]}.items():
        monkeypatch.setattr(settings, key, value, raising=False)
    engine = create_engine(f"sqlite:///{tmp_path / 'hsm.db'}")
    Base.metadata.create_all(bind=engine)
    now = datetime.datetime(2026, 12, 6, tzinfo=datetime.UTC).isoformat()
    with sessionmaker(bind=engine, expire_on_commit=False)() as db:
        sealed = pii_vault.seal_for_client(db, "client-hsm", "Vertraulich")
        db.add(Tenant(id="t-hsm", display_name="t", slug="t-hsm", hosting_tier="tier2", license_status="active",
                      max_users=1, is_active=1, created_at=now, updated_at=now))
        db.commit()
        material = db.execute(text("SELECT key_material FROM client_pii_keys WHERE client_id='client-hsm'")).scalar()
        assert parse_envelope(material)[0] == "pkcs11"
        assert pii_vault.reveal(db, sealed) == "Vertraulich"
        token = tenant_crypto.encrypt_for_tenant(db, "t-hsm", b"totp")
        assert tenant_crypto.decrypt_for_tenant(db, "t-hsm", token) == b"totp"
        assert parse_envelope(db.get(Tenant, "t-hsm").encrypted_dek)[0] == "pkcs11"
    engine.dispose()


def test_b2c_wrong_serial_or_library_checksum_is_refused(token_keys):
    """AC-50 gegen das echte Token: andere Seriennummer -> Token wird nicht
    geoeffnet; andere Pruefsumme -> Bibliothek wird nicht geladen."""
    wrong_serial = Pkcs11Provider(LIBRARY, TOKEN, PIN, PREFIX, "v1", token_serial="FALSCH-0000",
                                  library_sha256=_IDENTITY["library_sha256"])
    with pytest.raises(KekProviderError) as exc:
        wrap_key(wrong_serial, b"s" * 32, CTX)
    assert str(exc.value.reason_code) == "KEK_PROVIDER_IDENTITY_MISMATCH"
    with pytest.raises(KekProviderError) as exc:
        Pkcs11Provider(LIBRARY, TOKEN, PIN, PREFIX, "v1", token_serial=_IDENTITY["token_serial"],
                       library_sha256="0" * 64)
    assert str(exc.value.reason_code) == "KEK_PROVIDER_IDENTITY_MISMATCH"


def test_b2c_check_envelope_round_trip_in_the_hsm(token_keys, monkeypatch):
    """Registrierung und Pruefung laufen im HSM; im Serverprofil wird erst nach
    der Pruefung verpackt, eine andere Version prueft nicht mit."""
    from core.kek_provider import make_check_envelope, verify_check_envelope

    p = _provider()
    monkeypatch.setattr(settings, "server_profile", True, raising=False)
    with pytest.raises(KekProviderError) as exc:
        wrap_key(p, b"c" * 32, CTX)
    assert str(exc.value.reason_code) == "KEK_VERSION_UNVERIFIED"
    envelope, digest = make_check_envelope(p, "v1")
    with pytest.raises(KekProviderError) as exc:
        verify_check_envelope(p, "v2", envelope, digest)
    assert str(exc.value.reason_code) == "KEK_PROVIDER_IDENTITY_MISMATCH"
    verify_check_envelope(p, "v1", envelope, digest)
    assert unwrap_key(p, wrap_key(p, b"c" * 32, CTX), CTX) == b"c" * 32
