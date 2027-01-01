"""H-389 (CTO-Entscheid zu A1210b-02/05/16): EIN Siegel der Installation.

``core/install_seal.py`` (Stdlib-Blatt) siegelt mit einem aus der Master-KEK
abgeleiteten Schluessel; jedes Siegel traegt die Schluessel-ID, der
Schluesselring fuehrt aktuelle und ausgemusterte Schluessel. Orakel: eigene
HMAC-Rechnung mit der Standardbibliothek, nicht ueber die Produktfunktion.
"""
from __future__ import annotations

import hashlib
import hmac

import pytest

from core import install_seal as seal

KEK_A = b"A" * 32
KEK_B = b"B" * 32
DOMAIN = seal.STRESS_MODEL_RELEASE_DOMAIN


def _oracle(kek: bytes, domain: str, text: str) -> tuple[str, str]:
    key = hmac.new(kek, b"Ares\x00ares/install-seal/key/1\x00", hashlib.sha256).digest()
    key_id = hmac.new(key, b"Ares\x00ares/install-seal/key-id/1\x00", hashlib.sha256).hexdigest()[:16]
    mac = hmac.new(key, b"Ares\x00" + domain.encode() + b"\x00" + text.encode("utf-8"), hashlib.sha256).hexdigest()
    return key_id, mac


def test_seal_equals_the_independent_hmac():
    ring = seal.keyring(KEK_A)
    assert seal.seal(ring, DOMAIN, '{"a":1,"ä":"ü"}') == _oracle(KEK_A, DOMAIN, '{"a":1,"ä":"ü"}')


def test_verify_accepts_the_seal_and_rejects_any_change():
    ring = seal.keyring(KEK_A)
    key_id, mac = seal.seal(ring, DOMAIN, '{"status":"released"}')
    seal.verify(ring, DOMAIN, '{"status":"released"}', key_id, mac)
    with pytest.raises(seal.SealInvalid):
        seal.verify(ring, DOMAIN, '{"status":"revoked"}', key_id, mac)
    with pytest.raises(seal.SealInvalid):
        seal.verify(ring, DOMAIN, '{"status":"released"}', key_id, mac[:-1] + ("0" if mac[-1] != "0" else "1"))
    with pytest.raises(seal.SealInvalid):
        seal.verify(ring, DOMAIN, '{"status":"released"}', key_id, None)


def test_domains_are_separated_and_closed():
    ring = seal.keyring(KEK_A)
    key_id, mac = seal.seal(ring, seal.STRESS_MODEL_RELEASE_DOMAIN, "{}")
    with pytest.raises(seal.SealInvalid):
        seal.verify(ring, seal.FUND_SERIES_RECORD_DOMAIN, "{}", key_id, mac)
    with pytest.raises(ValueError):
        seal.seal(ring, "ares/unbekannt/1", "{}")


def test_rotation_keeps_old_seals_verifiable_while_the_key_is_in_the_ring():
    old = seal.keyring(KEK_A)
    key_id, mac = seal.seal(old, DOMAIN, "{}")
    rotated = seal.keyring(KEK_B, [KEK_A])
    seal.verify(rotated, DOMAIN, "{}", key_id, mac)  # alte ID im Ring: pruefbar
    new_id, new_mac = seal.seal(rotated, DOMAIN, "{}")
    assert new_id != key_id and (new_id, new_mac) == _oracle(KEK_B, DOMAIN, "{}")
    only_new = seal.keyring(KEK_B)
    with pytest.raises(seal.SealKeyUnavailable):
        seal.verify(only_new, DOMAIN, "{}", key_id, mac)  # nie still gueltig


def test_no_current_key_seals_nothing():
    ring = seal.keyring(None, [KEK_A])
    with pytest.raises(seal.SealKeyUnavailable):
        seal.seal(ring, DOMAIN, "{}")


def test_install_keyring_reads_current_and_retired_keks(monkeypatch):
    from cryptography.fernet import Fernet

    from services import install_seal_keys
    from services.tenant_crypto import _resolve_master_kek, settings

    current, retired = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    monkeypatch.setattr(settings, "tenant_master_kek", current)
    monkeypatch.setattr(settings, "tenant_master_kek_retired", f" {retired} ,")
    ring = install_seal_keys.install_keyring()
    expected = seal.keyring(_resolve_master_kek(current), [_resolve_master_kek(retired)])
    assert ring == expected and len(ring.keys) == 2
    monkeypatch.setattr(settings, "tenant_master_kek_retired", "zu-kurz")
    with pytest.raises(seal.SealKeyUnavailable):
        install_seal_keys.install_keyring()  # ungueltiger Eintrag: fail-closed
    monkeypatch.setattr(settings, "tenant_master_kek", "")
    with pytest.raises(seal.SealKeyUnavailable):
        install_seal_keys.install_keyring()
