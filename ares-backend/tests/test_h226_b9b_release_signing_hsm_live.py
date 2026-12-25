"""H-226 B9 live (AC-61): Release-Signatur im HSM ueber PKCS#11 (SoftHSM).

CI-Schritt im Job ``postgres-rls`` (Pflicht, wie ``test_h226_b2b_pkcs11_hsm_live``):

* Signatur entsteht im Token und besteht die Pruefung des Instituts;
* ein exportierbarer Schluessel, ein falsches Token und eine falsche PIN
  liefern nie ein Buendel; die PIN steht in keiner Meldung.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

import pytest

LIBRARY = os.getenv("ARES_PKCS11_TEST_LIBRARY", "")
TOKEN = os.getenv("ARES_PKCS11_TEST_TOKEN", "")
PIN = os.getenv("ARES_PKCS11_TEST_PIN", "")

if os.getenv("ARES_PKCS11_TEST_REQUIRED") == "1" and not (LIBRARY and TOKEN and PIN):
    raise RuntimeError("ARES_PKCS11_TEST_REQUIRED=1, aber Bibliothek/Token/PIN fehlen")

pytestmark = pytest.mark.skipif(not (LIBRARY and TOKEN and PIN),
                                reason="ARES_PKCS11_TEST_LIBRARY nicht gesetzt; ohne HSM nicht pruefbar")

TESTS = Path(__file__).resolve().parent
for _p in (TESTS, TESTS.parents[1] / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import container_release as cr  # noqa: E402
from test_h226_b9b_container_release import DIGEST, _policy, _statements  # noqa: E402


class _Published:
    """Veroeffentlichte Identitaet, wie sie das Institut kennt."""

    def __init__(self, pem: str) -> None:
        self.pem, self.key_id = pem, cr.load_public_key(pem)[1]


@pytest.fixture(scope="module")
def hsm():
    import pkcs11
    from cryptography.hazmat.primitives import serialization
    from pkcs11.util.ec import encode_ec_public_key, encode_named_curve_parameters

    token = pkcs11.lib(LIBRARY).get_token(token_label=TOKEN)
    labels = {"ares-release-ok": False, "ares-release-exp": True}
    published = {}
    with token.open(rw=True, user_pin=PIN) as session:
        for label, exportable in labels.items():
            params = session.create_domain_parameters(
                pkcs11.KeyType.EC, {pkcs11.Attribute.EC_PARAMS: encode_named_curve_parameters("secp256r1")}, local=True)
            public, _private = params.generate_keypair(
                store=True, label=label,
                private_template={pkcs11.Attribute.SENSITIVE: not exportable,
                                  pkcs11.Attribute.EXTRACTABLE: exportable})
            pem = serialization.load_der_public_key(encode_ec_public_key(public)).public_bytes(
                serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()
            published[label] = _Published(pem)
    serial = token.serial
    serial = serial.decode("ascii", "replace") if isinstance(serial, bytes) else str(serial)
    yield {"serial": serial.strip(), "published": published,
           "sha": hashlib.sha256(Path(LIBRARY).read_bytes()).hexdigest()}
    with token.open(rw=True, user_pin=PIN) as session:
        for label in labels:
            for obj in list(session.get_objects({pkcs11.Attribute.LABEL: label})):
                obj.destroy()


def _signer(hsm, label="ares-release-ok", serial=None, pin=PIN):
    return cr.Pkcs11Signer(LIBRARY, hsm["sha"], TOKEN, serial or hsm["serial"], label, pin)


def test_release_signed_in_the_hsm_passes_the_institute_check(hsm):
    published = hsm["published"]["ares-release-ok"]
    bundle = cr.sign_statements(_statements(), _signer(hsm), published.pem)
    result = cr.verify_release(json.dumps(bundle).encode(), json.dumps(_policy(published)).encode(),
                               image_digest=DIGEST, stage="rollout")
    assert result["status"] == "verified"


@pytest.mark.parametrize(("kwargs", "code"), [
    ({"label": "ares-release-exp"}, "RELEASE_SIGNING_KEY_EXPORTABLE"),
    ({"label": "ares-release-missing"}, "RELEASE_SIGNER_UNAVAILABLE"),
    ({"serial": "0000000000000000"}, "RELEASE_SIGNER_IDENTITY_MISMATCH"),
    ({"pin": "falsche-pin-4711"}, "RELEASE_SIGNER_UNAVAILABLE"),
])
def test_unsuitable_hsm_state_never_yields_a_bundle(hsm, kwargs, code):
    with pytest.raises(cr.ReleaseBlocked) as caught:
        cr.sign_statements(_statements(), _signer(hsm, **kwargs), hsm["published"]["ares-release-ok"].pem)
    assert caught.value.code == code
    assert PIN not in str(caught.value) and "falsche-pin-4711" not in str(caught.value)
