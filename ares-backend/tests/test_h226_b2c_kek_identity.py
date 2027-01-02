"""H-226 B2c (AC-50/AC-51): Identitaet des Schluesselproviders, Register der
Schluesselversionen mit Vier-Augen und Pruefumschlag.

Neue Versionen sind ein Vier-Augen-Entscheid zweier angemeldeter Personen
(``kek_version_register``, services/dual_control); der Migrator vollzieht den
freigegebenen Antrag genau einmal (``scripts/kek_versions.py``).

Ein umgeleiteter oder gefaelschter Provider (andere HSM-Bibliothek, anderes
Token, Token ohne den echten Schluessel) erhaelt im Serverbetrieb nie einen
Klartext-Schluessel: Bibliothek (SHA-256) und Seriennummer sind fest
konfiguriert, und jede Version muss vor der ersten Verwendung ihren
registrierten Pruefumschlag oeffnen. Das Register ist unveraenderlich und
enthaelt kein Schluesselmaterial.

Das HSM wird hier mit dem Software-Schluesselbund nachgestellt
(``requires_registration``); gegen ein echtes Token belegt es
``test_h226_b2b_pkcs11_hsm_live``.
"""
from __future__ import annotations

import base64
import hashlib
import json
import threading
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DatabaseError, IntegrityError
from sqlalchemy.orm import sessionmaker

import models  # noqa: F401  (alle Tabellen registrieren)
from config import Settings, settings
from core import kek_provider
from core.reason_codes import DomainError
from core.kek_provider import (
    KekProviderError,
    KeyContext,
    LocalKeyringProvider,
    Pkcs11Provider,
    token_serial_of,
    unwrap_key,
    wrap_key,
)
from database import Base
from models.integration import KekKeyVersion
from models.tenant import Tenant
from models.users import User
from scripts import kek_versions
from services import dual_control, server_profile
from tests.test_h226_dual_control import NOW, POLICY, add_person, ensure_officers

K1 = base64.b64encode(b"\x01" * 32).decode()
K2 = base64.b64encode(b"\x02" * 32).decode()
FOREIGN = base64.b64encode(b"\x09" * 32).decode()
CTX = KeyContext("client_pii_key", "client-b2c")


class _Hsm(LocalKeyringProvider):
    """Nachgestelltes HSM: registrierungspflichtig, zaehlt jede Verpackung."""

    identity = "pkcs11:TEST-0001"
    requires_registration = True

    def __init__(self, keyring, current):
        super().__init__(keyring, current)
        self.wrap_calls = 0

    def wrap(self, version, dek, aad):
        self.wrap_calls += 1
        return super().wrap(version, dek, aad)


def _code(exc: pytest.ExceptionInfo) -> str:
    return str(exc.value.reason_code)


@pytest.fixture()
def hsm(tmp_path, monkeypatch):
    """Konfigurierter Provider = nachgestelltes HSM; Serverprofil aktiv."""
    monkeypatch.setattr(kek_provider, "LocalKeyringProvider", _Hsm)
    monkeypatch.setattr(kek_provider, "_CACHE", {})
    monkeypatch.setattr(settings, "kek_provider", "local", raising=False)
    monkeypatch.setattr(settings, "kek_local_keyring", json.dumps({"v1": K1, "v2": K2}), raising=False)
    monkeypatch.setattr(settings, "kek_current_version", "v1", raising=False)
    monkeypatch.setattr(settings, "server_profile", True, raising=False)
    monkeypatch.setattr(settings, "dual_control_policy", POLICY, raising=False)
    engine = create_engine(f"sqlite:///{tmp_path / 'b2c.db'}")
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as db:
        db.add(Tenant(id="t-a", display_name="t-a", slug="t-a", hosting_tier="tier1", license_status="active",
                      max_users=5, is_active=1, created_at=NOW, updated_at=NOW))
        db.flush()
        ensure_officers(db)
        add_person(db, "officer-c-t-a")
        db.commit()
    yield factory
    engine.dispose()


def _request(factory, version="v1", a="officer-a-t-a", b="officer-b-t-a"):
    """Antrag (Person A) und Freigabe (Person B), zwei Sitzungen."""
    with factory() as db:
        request = dual_control.create_request(db, db.get(User, a), "kek_version_register", {"version": version})
        db.commit()
        request_id = request.id
    with factory() as db:
        dual_control.approve_request(db, db.get(User, b), request_id)
        db.commit()
    return request_id


def _register(factory, version="v1", a="officer-a-t-a", b="officer-b-t-a"):
    request_id = _request(factory, version, a, b)
    with factory() as db:
        row = kek_versions.register_kek_version(db, request_id)
        db.commit()
        return row


# ---------------------------------------------------------------------------
# Register und Pruefumschlag
# ---------------------------------------------------------------------------

def test_unregistered_version_is_never_used_in_the_server_profile(hsm):
    provider = kek_provider.current_provider()
    with hsm() as db, pytest.raises(KekProviderError) as exc:
        server_profile.verify_kek_versions(db)
    assert _code(exc) == "KEK_VERSION_UNREGISTERED"
    with pytest.raises(KekProviderError) as exc:
        wrap_key(provider, b"k" * 32, CTX)
    assert _code(exc) == "KEK_VERSION_UNVERIFIED"
    assert provider.wrap_calls == 0  # kein Klartext-Schluessel ging an den Provider


def test_registered_and_verified_version_works_and_stores_no_key_material(hsm):
    row = _register(hsm)
    assert row.provider_identity == "pkcs11:TEST-0001" and row.version == "v1"
    assert row.check_envelope.startswith("akw1.local.v1.") and len(row.check_digest) == 64
    provider = kek_provider.current_provider()
    with hsm() as db:
        assert server_profile.verify_kek_versions(db) == ["v1"]
    env = wrap_key(provider, b"k" * 32, CTX)
    assert unwrap_key(provider, env, CTX) == b"k" * 32
    with hsm() as db:
        stored = " ".join(str(v) for v in db.execute(text("SELECT * FROM kek_key_versions")).one())
    assert K1 not in stored and K2 not in stored


def test_a_foreign_provider_with_the_same_identity_gets_no_plaintext_key(hsm, monkeypatch):
    """Untergeschobenes HSM (gleiche Identitaet, anderer Schluessel): der
    Pruefumschlag oeffnet sich nicht -> Start gesperrt, keine Verpackung."""
    _register(hsm)
    monkeypatch.setattr(kek_provider, "_CACHE", {})
    monkeypatch.setattr(settings, "kek_local_keyring", json.dumps({"v1": FOREIGN}), raising=False)
    impostor = kek_provider.current_provider()
    with hsm() as db, pytest.raises(KekProviderError) as exc:
        server_profile.verify_kek_versions(db)
    assert _code(exc) == "KEK_PROVIDER_IDENTITY_MISMATCH"
    with pytest.raises(KekProviderError) as exc:
        wrap_key(impostor, b"k" * 32, CTX)
    assert _code(exc) == "KEK_VERSION_UNVERIFIED"
    assert impostor.wrap_calls == 0


def test_a_check_envelope_of_another_version_does_not_verify(hsm):
    provider = kek_provider.current_provider()
    envelope, digest = kek_provider.make_check_envelope(provider, "v2")
    with pytest.raises(KekProviderError) as exc:
        kek_provider.verify_check_envelope(provider, "v1", envelope, digest)
    assert _code(exc) == "KEK_PROVIDER_IDENTITY_MISMATCH"
    with pytest.raises(KekProviderError) as exc:
        kek_provider.verify_check_envelope(provider, "v2", envelope, "0" * 64)
    assert _code(exc) == "KEK_PROVIDER_IDENTITY_MISMATCH"
    assert "v1" not in provider.verified_versions and "v2" not in provider.verified_versions


def test_rotation_needs_the_new_version_registered_first(hsm, monkeypatch):
    _register(hsm, "v1")
    monkeypatch.setattr(kek_provider, "_CACHE", {})
    monkeypatch.setattr(settings, "kek_current_version", "v2", raising=False)
    with hsm() as db, pytest.raises(KekProviderError) as exc:
        server_profile.verify_kek_versions(db)
    assert _code(exc) == "KEK_VERSION_UNREGISTERED"
    _register(hsm, "v2", a="officer-c-t-a", b="officer-a-t-a")
    with hsm() as db:
        assert server_profile.verify_kek_versions(db) == ["v1", "v2"]


def test_registration_requires_two_authenticated_people_and_binds_the_request(hsm):
    """C-H260-01 auch fuer Schluesselversionen: Antrag und Freigabe sind zwei
    angemeldete Personen; ohne Freigabe nichts; die Zeile bindet Antrag und
    beide Benutzer; die Datenbank verlangt verschiedene Personen."""
    with hsm() as db:
        request = dual_control.create_request(db, db.get(User, "officer-a-t-a"), "kek_version_register",
                                              {"version": "v1"})
        db.commit()
        with pytest.raises(DomainError) as same:
            dual_control.approve_request(db, db.get(User, "officer-a-t-a"), request.id)
        assert str(same.value.reason_code) == "DUAL_CONTROL_SAME_PERSON"
        db.rollback()
        with pytest.raises(DomainError) as pending:
            kek_versions.register_kek_version(db, request.id)
        assert str(pending.value.reason_code) == "DUAL_CONTROL_NOT_APPROVED"
        db.rollback()
        dual_control.approve_request(db, db.get(User, "officer-b-t-a"), request.id)
        db.commit()
        row = kek_versions.register_kek_version(db, request.id)
        db.commit()
        assert (row.request_id, row.requested_by, row.approved_by) == (request.id, "officer-a-t-a",
                                                                       "officer-b-t-a")
    with hsm() as db, pytest.raises(IntegrityError):
        db.execute(text("INSERT INTO kek_key_versions (id, provider_identity, version, check_envelope, check_digest, "
                        "request_id, requested_by, approved_by, created_at) VALUES ('x', 'p', 'v9', 'e', 'd', 'r', "
                        "'a', 'a', 'n')"))


def test_a_request_is_executed_once_and_not_after_expiry(hsm, monkeypatch):
    request_id = _request(hsm)
    with hsm() as db:
        kek_versions.register_kek_version(db, request_id)
        db.commit()
        with pytest.raises(DomainError) as again:
            kek_versions.register_kek_version(db, request_id)
        assert str(again.value.reason_code) == "DUAL_CONTROL_NOT_PENDING"
    late = _request(hsm, "v2")
    real = kek_versions.time.time
    monkeypatch.setattr(kek_versions.time, "time", lambda: real() + 7200)
    with hsm() as db, pytest.raises(DomainError) as expired:
        kek_versions.register_kek_version(db, late)
    assert str(expired.value.reason_code) == "DUAL_CONTROL_EXPIRED"


def test_a_version_is_registered_once(hsm):
    _register(hsm)
    with hsm() as db, pytest.raises(DomainError) as exc:
        dual_control.create_request(db, db.get(User, "officer-c-t-a"), "kek_version_register", {"version": "v1"})
    assert _code(exc) == "KEK_VERSION_ALREADY_REGISTERED" and exc.value.http_status == 409


def test_registry_rows_are_immutable_and_never_deleted(hsm):
    _register(hsm)
    for statement in ("UPDATE kek_key_versions SET approved_by = 'x'", "DELETE FROM kek_key_versions"):
        with hsm() as db, pytest.raises(DatabaseError):
            db.execute(text(statement))
            db.commit()


def test_without_server_profile_and_for_the_software_keyring_nothing_changes(hsm, monkeypatch):
    provider = kek_provider.current_provider()
    monkeypatch.setattr(settings, "server_profile", False, raising=False)
    assert unwrap_key(provider, wrap_key(provider, b"d" * 32, CTX), CTX) == b"d" * 32
    monkeypatch.setattr(settings, "server_profile", True, raising=False)
    plain = LocalKeyringProvider({"v1": b"\x01" * 32}, "v1")
    assert unwrap_key(plain, wrap_key(plain, b"d" * 32, CTX), CTX) == b"d" * 32
    with hsm() as db:
        monkeypatch.setattr(kek_provider, "LocalKeyringProvider", LocalKeyringProvider)
        monkeypatch.setattr(kek_provider, "_CACHE", {})
        assert server_profile.verify_kek_versions(db) == []


def test_server_start_verifies_before_the_probe(hsm, monkeypatch):
    """verify_server_schema: Pruefumschlaege vor der Verpackprobe -- ohne
    Registrierung erreicht nicht einmal die Probe den Provider."""
    calls = []
    monkeypatch.setattr(server_profile, "database_healthcheck", lambda db: None)
    monkeypatch.setattr(server_profile, "verify_postgres_rls_without_ddl", lambda engine: [])
    monkeypatch.setattr(server_profile, "probe_kek_provider", lambda: calls.append("probe"))
    engine = hsm.kw["bind"]
    with pytest.raises(KekProviderError) as exc:
        server_profile.verify_server_schema(engine)
    assert _code(exc) == "KEK_VERSION_UNREGISTERED" and calls == []
    _register(hsm)
    server_profile.verify_server_schema(engine)
    assert calls == ["probe"]


def test_operator_cli_executes_an_approved_request_and_takes_no_person_claims(hsm, monkeypatch, capsys):
    monkeypatch.setattr(kek_versions, "_session", lambda: hsm())
    with pytest.raises(SystemExit):
        kek_versions.main(["register", "--version", "v1", "--requested-by", "a", "--approved-by", "b"])
    capsys.readouterr()
    assert kek_versions.main(["register", "--request-id", "erfunden"]) == 2
    assert "DUAL_CONTROL_REQUEST_UNKNOWN" in capsys.readouterr().out
    request_id = _request(hsm)
    assert kek_versions.main(["register", "--request-id", request_id]) == 0
    assert kek_versions.main(["list"]) == 0
    out = capsys.readouterr().out
    assert '"version": "v1"' in out and "akw1." not in out and K1 not in out
    assert kek_versions.main(["register", "--request-id", request_id]) == 2
    assert "DUAL_CONTROL_NOT_PENDING" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# PKCS#11: Bibliothek und Token
# ---------------------------------------------------------------------------

def test_a_swapped_pkcs11_library_is_refused_before_it_is_loaded(tmp_path):
    library = tmp_path / "libhsm.so"
    library.write_bytes(b"echte bibliothek")
    with pytest.raises(KekProviderError) as exc:
        Pkcs11Provider(str(library), "t", "1234", "ares-", "v1", token_serial="S1",
                       library_sha256=hashlib.sha256(b"andere bibliothek").hexdigest())
    assert _code(exc) == "KEK_PROVIDER_IDENTITY_MISMATCH"
    assert str(library) not in str(exc.value)
    for serial, digest in (("", "a" * 64), ("S1", "")):
        with pytest.raises(KekProviderError) as exc:
            Pkcs11Provider(str(library), "t", "1234", "ares-", "v1", token_serial=serial, library_sha256=digest)
        assert _code(exc) == "KEK_PROVIDER_IDENTITY_MISMATCH"


class _Token:
    def __init__(self, serial):
        self.serial = serial
        self.opened = 0

    def open(self, user_pin):
        token = self

        class _Session:
            def __enter__(self):
                token.opened += 1
                return "sitzung"

            def __exit__(self, *exc):
                return False

        return _Session()


def _p11_provider(token) -> Pkcs11Provider:
    provider = Pkcs11Provider.__new__(Pkcs11Provider)
    provider._p11 = SimpleNamespace(exceptions=SimpleNamespace(PKCS11Error=RuntimeError))
    provider._lib = SimpleNamespace(get_token=lambda token_label: token)
    provider._token_label, provider._pin, provider._serial = "t", "1234", "S1"
    provider._lock = threading.Lock()
    return provider


def test_a_token_with_another_serial_is_never_opened():
    foreign = _Token(b"S2              ")
    with pytest.raises(KekProviderError) as exc:
        _p11_provider(foreign)._run(lambda session: session)
    assert _code(exc) == "KEK_PROVIDER_IDENTITY_MISMATCH" and foreign.opened == 0
    genuine = _Token(b"S1              ")
    assert _p11_provider(genuine)._run(lambda session: session) == "sitzung" and genuine.opened == 1


def test_token_serial_is_normalised():
    assert token_serial_of(SimpleNamespace(serial=b"0A1B2C3D        ")) == "0A1B2C3D"
    assert token_serial_of(SimpleNamespace(serial=" X9 ")) == "X9"


def _settings(**kw) -> Settings:
    return Settings(_env_file=None, **kw)


@pytest.mark.parametrize(("extra", "fragment"), [
    ({"kek_pkcs11_token_serial": ""}, "kek_pkcs11_token_serial"),
    ({"kek_pkcs11_library_sha256": ""}, "kek_pkcs11_library_sha256"),
    ({"kek_pkcs11_library_sha256": "xyz"}, "kein SHA-256"),
])
def test_pkcs11_identity_is_mandatory_configuration(tmp_path, extra, fragment):
    library = tmp_path / "libhsm.so"
    library.write_bytes(b"x")
    kw = {"kek_provider": "pkcs11", "kek_pkcs11_library": str(library), "kek_pkcs11_token_label": "t",
          "kek_pkcs11_pin": "1234", "kek_pkcs11_key_label_prefix": "ares-", "kek_current_version": "v1",
          "kek_pkcs11_token_serial": "S1", "kek_pkcs11_library_sha256": "a" * 64, **extra}
    with pytest.raises(ValidationError) as exc:
        _settings(**kw)
    assert "KEK_PKCS11_CONFIG_INVALID" in str(exc.value) and fragment in str(exc.value)


def test_pkcs11_library_path_must_be_absolute(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "libhsm.so").write_bytes(b"x")
    with pytest.raises(ValidationError) as exc:
        _settings(kek_provider="pkcs11", kek_pkcs11_library="libhsm.so", kek_pkcs11_token_label="t",
                  kek_pkcs11_pin="1234", kek_pkcs11_key_label_prefix="ares-", kek_current_version="v1",
                  kek_pkcs11_token_serial="S1", kek_pkcs11_library_sha256="a" * 64)
    assert "absoluten Pfad" in str(exc.value)


def test_without_key_dual_control_policy_no_version_can_be_requested(hsm, monkeypatch):
    """kms.dual_control fehlt -> eigener Sperrcode, kein Antrag."""
    monkeypatch.setattr(settings, "dual_control_policy",
                        json.dumps({"request_ttl_seconds": 3600, "roles": {"field_authority": ["admin"]}}),
                        raising=False)
    with hsm() as db, pytest.raises(DomainError) as exc:
        dual_control.create_request(db, db.get(User, "officer-a-t-a"), "kek_version_register", {"version": "v1"})
    assert _code(exc) == "KEY_DUAL_CONTROL_UNDEFINED" and exc.value.http_status == 503
