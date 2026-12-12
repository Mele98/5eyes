"""H-226 B2 (ADR-016 E13): Schluesselprovider und verpackte Kundenschluessel.

* Umschlag ``akw1.``: AAD bindet Zweck, Kunde, Provider und Version; fremder
  Kunde, umetikettierte Version und Manipulation werden abgewiesen (AC-23).
* Konfiguration: Serverprofil verlangt einen Provider; Software-Schluesselbund
  in Produktion verboten; nicht enthaltene Backends sperren den Start.
* PII-Tresor: neue Schluessel nur verpackt; ein untergeschobener Umschlag eines
  anderen Kunden laesst sich nicht oeffnen; Provider-Ausfall sperrt typisiert
  (HTTP 503) statt Klartext oder "geloescht" (AC-24); Altbestand im Serverprofil
  gesperrt, bis ``rewrap_client_pii_keys`` verpackt; Rotation auf neue Version.
* Trigger: Umschlag -> Klartext und Wiederbeleben bleiben verboten.
"""
from __future__ import annotations

import base64

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DatabaseError
from sqlalchemy.orm import sessionmaker

import models  # noqa: F401  (alle Tabellen registrieren)
from config import Settings, parse_local_keyring, settings
from core.kek_provider import (
    ENVELOPE_PREFIX,
    KekProviderError,
    KeyContext,
    LocalKeyringProvider,
    configured_provider,
    is_wrapped,
    needs_rewrap,
    parse_envelope,
    rewrap_key,
    unwrap_key,
    wrap_key,
)
from core.middleware import install_exception_handlers
from database import Base
from services import pii_vault

K1 = base64.b64encode(bytes(range(32))).decode()
K2 = base64.b64encode(bytes(range(32, 64))).decode()
KEYRING_V1 = '{"v1": "%s"}' % K1
KEYRING_V12 = '{"v1": "%s", "v2": "%s"}' % (K1, K2)
CTX_A = KeyContext("client_pii_key", "client-a")
CTX_B = KeyContext("client_pii_key", "client-b")


def _provider(raw=KEYRING_V1, current="v1") -> LocalKeyringProvider:
    return LocalKeyringProvider(parse_local_keyring(raw), current)


def _code(exc: pytest.ExceptionInfo) -> str:
    return str(exc.value.reason_code)


# ---------------------------------------------------------------------------
# Umschlag
# ---------------------------------------------------------------------------

def test_roundtrip_and_envelope_format():
    p = _provider()
    env = wrap_key(p, b"dek-material-32-bytes-long......", CTX_A)
    provider_id, version, blob = parse_envelope(env)
    assert env.startswith(ENVELOPE_PREFIX) and (provider_id, version) == ("local", "v1") and len(blob) > 12
    assert unwrap_key(p, env, CTX_A) == b"dek-material-32-bytes-long......"
    assert wrap_key(p, b"x" * 32, CTX_A) != wrap_key(p, b"x" * 32, CTX_A)  # frischer Nonce


def test_envelope_of_another_client_is_rejected():
    p = _provider()
    with pytest.raises(KekProviderError) as exc:
        unwrap_key(p, wrap_key(p, b"k" * 32, CTX_B), CTX_A)
    assert _code(exc) == "KEK_UNWRAP_REJECTED"


def test_relabelled_version_and_tampering_are_rejected():
    p = _provider(KEYRING_V12, "v2")
    env = wrap_key(p, b"k" * 32, CTX_A)
    relabelled = env.replace(".v2.", ".v1.", 1)
    with pytest.raises(KekProviderError) as exc:
        unwrap_key(p, relabelled, CTX_A)
    assert _code(exc) == "KEK_UNWRAP_REJECTED"
    head, _, tail = env.rpartition(".")
    flipped = head + "." + ("A" if tail[0] != "A" else "B") + tail[1:]
    with pytest.raises(KekProviderError) as exc:
        unwrap_key(p, flipped, CTX_A)
    assert _code(exc) == "KEK_UNWRAP_REJECTED"


@pytest.mark.parametrize("bad", ["akw1.local.v1", "akw1..v1.AAAA", "akw1.local.V1.AAAA", "akw1.local.v1.AA",
                                 "plain-fernet-key"])
def test_broken_envelopes_are_typed(bad):
    with pytest.raises(KekProviderError) as exc:
        parse_envelope(bad)
    assert _code(exc) == "KEK_ENVELOPE_INVALID"


def test_unknown_version_is_typed():
    with pytest.raises(KekProviderError) as exc:
        unwrap_key(_provider(), wrap_key(_provider(KEYRING_V12, "v2"), b"k" * 32, CTX_A), CTX_A)
    assert _code(exc) == "KEK_VERSION_UNKNOWN"


def test_rewrap_from_legacy_and_from_old_version():
    old = _provider(KEYRING_V12, "v1")
    new = _provider(KEYRING_V12, "v2")
    legacy = base64.urlsafe_b64encode(b"f" * 32).decode()
    assert needs_rewrap(new, legacy)
    wrapped = rewrap_key(new, legacy, CTX_A, plaintext_key=legacy.encode())
    assert parse_envelope(wrapped)[1] == "v2" and unwrap_key(new, wrapped, CTX_A) == legacy.encode()
    v1 = wrap_key(old, b"k" * 32, CTX_A)
    assert needs_rewrap(new, v1) and not needs_rewrap(new, rewrap_key(new, v1, CTX_A))


# ---------------------------------------------------------------------------
# Konfiguration
# ---------------------------------------------------------------------------

def _settings(**kw) -> Settings:
    return Settings(_env_file=None, **kw)


@pytest.mark.parametrize(("kw", "code"), [
    ({"kek_provider": "kms"}, "KEK_PROVIDER_UNAVAILABLE"),
    ({"kek_provider": "pkcs11"}, "KEK_PKCS11_CONFIG_INVALID"),
    ({"kek_provider": "pkcs11", "kek_pkcs11_library": "/nicht/vorhanden/libhsm.so", "kek_pkcs11_token_label": "t",
      "kek_pkcs11_pin": "1234", "kek_pkcs11_key_label_prefix": "ares-", "kek_current_version": "v1",
      "kek_pkcs11_token_serial": "1234", "kek_pkcs11_library_sha256": "a" * 64},
     "KEK_PROVIDER_UNAVAILABLE"),
    ({"kek_provider": "kmip"}, "KEK_PROVIDER_UNAVAILABLE"),
    ({"kek_provider": "local", "kek_local_keyring": "{}", "kek_current_version": "v1"}, "KEK_LOCAL_KEYRING_INVALID"),
    ({"kek_provider": "local", "kek_local_keyring": '{"v1": "c2hvcnQ="}', "kek_current_version": "v1"},
     "KEK_LOCAL_KEYRING_INVALID"),
    ({"kek_provider": "local", "kek_local_keyring": KEYRING_V1, "kek_current_version": "v9"},
     "KEK_LOCAL_KEYRING_INVALID"),
])
def test_kek_configuration_refusals(kw, code):
    with pytest.raises(ValidationError) as exc:
        _settings(**kw)
    assert code in str(exc.value)


def test_software_keyring_is_refused_in_production():
    """Direkt an der Pruefregel (eine vollstaendige Produktionskonfiguration
    scheitert vorher an anderen Produktionspflichten, etwa CORS)."""
    from types import SimpleNamespace

    from config import _kek_problem

    base = dict(kek_provider="local", kek_local_keyring=KEYRING_V1, kek_current_version="v1", server_profile=True)
    assert _kek_problem(SimpleNamespace(production_mode=False, **base)) is None
    assert _kek_problem(SimpleNamespace(production_mode=True, **base)).startswith("KEK_PROVIDER_NOT_APPROVED")


def test_server_profile_requires_a_provider():
    with pytest.raises(ValidationError) as exc:
        _settings(server_profile=True, process_role="web", database_url="postgresql+psycopg://a@127.0.0.1/a",
                  deployment_mode="single_company", db_pool_size=1, db_max_overflow=0,
                  db_connect_timeout_seconds=1, db_statement_timeout_ms=1, db_lock_timeout_ms=1,
                  db_idle_in_transaction_timeout_ms=1, db_rls_trust_role="ares_runtime",
                  erasure_journal_dir="/var/lib/ares/erasure-journal", erasure_journal_key="a2FuYXJpZW4tam91cm5hbC1zY2hsdWVzc2VsLTAwMDAwMDAx",
                  erasure_journal_head_dir="/var/lib/ares/erasure-head")
    assert "KEK_PROVIDER_UNDECIDED" in str(exc.value)


def test_desktop_default_has_no_provider_and_stays_valid():
    cfg = _settings()
    assert cfg.kek_provider == "" and configured_provider(cfg) is None


def test_keyring_never_appears_in_repr():
    cfg = _settings(kek_provider="local", kek_local_keyring=KEYRING_V1, kek_current_version="v1")
    assert K1 not in repr(cfg) and K1 not in str(cfg)


# ---------------------------------------------------------------------------
# PII-Tresor
# ---------------------------------------------------------------------------

@pytest.fixture()
def vault(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "kek_provider", "local", raising=False)
    monkeypatch.setattr(settings, "kek_local_keyring", KEYRING_V12, raising=False)
    monkeypatch.setattr(settings, "kek_current_version", "v1", raising=False)
    monkeypatch.setattr(settings, "server_profile", False, raising=False)
    engine = create_engine(f"sqlite:///{tmp_path / 'b2.db'}")
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine)
    yield factory
    engine.dispose()


def _material(db, client_id):
    return db.execute(text("SELECT key_material FROM client_pii_keys WHERE client_id = :c"), {"c": client_id}).scalar()


def test_new_client_keys_are_stored_wrapped_and_readable(vault):
    with vault() as db:
        sealed = pii_vault.seal_for_client(db, "client-a", "Vertraulich A")
        db.commit()
        assert is_wrapped(_material(db, "client-a"))
        assert pii_vault.reveal(db, sealed) == "Vertraulich A"


def test_swapped_envelope_of_another_client_never_opens(vault):
    with vault() as db:
        sealed_a = pii_vault.seal_for_client(db, "client-a", "Vertraulich A")
        pii_vault.seal_for_client(db, "client-b", "Vertraulich B")
        db.commit()
        db.execute(text("UPDATE client_pii_keys SET key_material = :m WHERE client_id = 'client-a'"),
                   {"m": _material(db, "client-b")})
        db.commit()
        with pytest.raises(KekProviderError) as exc:
            pii_vault.reveal(db, sealed_a)
        assert _code(exc) == "KEK_UNWRAP_REJECTED"


def test_provider_outage_blocks_typed_instead_of_plaintext_or_erased(vault, monkeypatch):
    with vault() as db:
        sealed = pii_vault.seal_for_client(db, "client-a", "Vertraulich A")
        db.commit()
        monkeypatch.setattr(settings, "kek_provider", "kms", raising=False)
        with pytest.raises(KekProviderError) as exc:
            pii_vault.reveal(db, sealed)
        assert _code(exc) == "KEK_PROVIDER_UNAVAILABLE" and exc.value.status_code == 503
        monkeypatch.setattr(settings, "kek_provider", "", raising=False)
        with pytest.raises(KekProviderError) as exc:
            pii_vault.reveal(db, sealed)
        assert _code(exc) == "KEK_PROVIDER_UNDECIDED"


def test_legacy_key_blocks_in_server_profile_until_rewrapped_then_rotates(vault, monkeypatch):
    monkeypatch.setattr(settings, "kek_provider", "", raising=False)
    with vault() as db:
        sealed = pii_vault.seal_for_client(db, "client-a", "Altbestand")  # Klartext-Schluessel
        db.commit()
        assert not is_wrapped(_material(db, "client-a"))
        monkeypatch.setattr(settings, "kek_provider", "local", raising=False)
        monkeypatch.setattr(settings, "server_profile", True, raising=False)
        with pytest.raises(KekProviderError) as exc:
            pii_vault.reveal(db, sealed)
        assert _code(exc) == "PII_KEY_NOT_WRAPPED"
        assert pii_vault.rewrap_client_pii_keys(db) == {"wrapped": 1, "rotated": 0, "unchanged": 0}
        db.commit()
        assert pii_vault.reveal(db, sealed) == "Altbestand"
        monkeypatch.setattr(settings, "kek_current_version", "v2", raising=False)
        assert pii_vault.rewrap_client_pii_keys(db) == {"wrapped": 0, "rotated": 1, "unchanged": 0}
        db.commit()
        assert parse_envelope(_material(db, "client-a"))[1] == "v2"
        assert pii_vault.reveal(db, sealed) == "Altbestand"
        assert pii_vault.rewrap_client_pii_keys(db) == {"wrapped": 0, "rotated": 0, "unchanged": 1}


def test_trigger_forbids_downgrade_to_plaintext_and_revival(vault):
    with vault() as db:
        pii_vault.seal_for_client(db, "client-a", "A")
        db.commit()
        with pytest.raises(DatabaseError):
            db.execute(text("UPDATE client_pii_keys SET key_material = 'plain-key' WHERE client_id = 'client-a'"))
        db.rollback()
        pii_vault.shred_client_keys(db, "client-a")
        db.commit()
        with pytest.raises(DatabaseError):
            db.execute(text("UPDATE client_pii_keys SET key_material = 'akw1.local.v1.AAAAAAAAAAAAAAAAAAAA' "
                            "WHERE client_id = 'client-a'"))
        db.rollback()


def test_kek_errors_map_to_503_with_reason_code():
    app = FastAPI()
    install_exception_handlers(app)

    @app.get("/boom")
    def boom():
        raise KekProviderError("KEK_PROVIDER_UNAVAILABLE", "Schluesselprovider nicht erreichbar.")

    response = TestClient(app).get("/boom")
    assert response.status_code == 503
    assert response.json()["detail"]["reason_code"] == "KEK_PROVIDER_UNAVAILABLE"


def test_legacy_protocol_sealer_never_uses_a_wrapped_key(vault):
    """advisory_log_integrity._LegacySealer (SQLite-Startpfad) kennt keinen
    Provider: an einem verpackten Schluessel versiegelt er nicht und bricht
    nicht ab."""
    from services.advisory_log_integrity import _LegacySealer

    with vault() as db:
        pii_vault.seal_for_client(db, "client-a", "A")
        db.commit()
        sealer = _LegacySealer(db.connection())
        assert sealer.key("client-a") is None
        assert sealer.key("client-new") is not None  # ohne Schluessel: wie bisher neu anlegen


def test_server_start_probes_the_provider(monkeypatch):
    """Web/Worker pruefen den Provider beim Start (verify_server_schema ->
    probe_kek_provider): funktioniert er, laeuft die Probe durch; fehlt oder
    versagt er, sperrt der Start typisiert."""
    from services.server_profile import probe_kek_provider

    monkeypatch.setattr(settings, "kek_provider", "local", raising=False)
    monkeypatch.setattr(settings, "kek_local_keyring", KEYRING_V1, raising=False)
    monkeypatch.setattr(settings, "kek_current_version", "v1", raising=False)
    probe_kek_provider()
    monkeypatch.setattr(settings, "kek_provider", "", raising=False)
    with pytest.raises(KekProviderError) as exc:
        probe_kek_provider()
    assert _code(exc) == "KEK_PROVIDER_UNDECIDED"
    monkeypatch.setattr(settings, "kek_provider", "kms", raising=False)
    with pytest.raises(KekProviderError) as exc:
        probe_kek_provider()
    assert _code(exc) == "KEK_PROVIDER_UNAVAILABLE"


def test_pkcs11_pin_never_appears_in_repr():
    cfg = _settings()
    cfg.kek_pkcs11_pin = "geheime-pin-4711"
    assert "geheime-pin-4711" not in repr(cfg)


def test_provider_uses_the_hsm_only_for_encrypt_and_decrypt():
    """AC-52: Ares erzeugt, loescht oder administriert im HSM nichts und meldet sich
    nie als Security Officer an -- Schluesselverwaltung bleibt beim Institut."""
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "core" / "kek_provider.py").read_text(encoding="utf-8")
    body = source[source.index("class Pkcs11Provider"):source.index("def is_wrapped")]
    for forbidden in ("generate_key", "destroy", "so_pin", "rw=True", "set_pin", "init_pin"):
        assert forbidden not in body, forbidden
    assert ".encrypt(" in body and ".decrypt(" in body and "user_pin=self._pin" in body
# ---------------------------------------------------------------------------
# C-H238-01: Downgrade nur ohne verpackte Schluessel
# ---------------------------------------------------------------------------

def _migration():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "alembic" / "versions" / "f1e7c3a9b5d4_client_pii_keys_kek_wrap.py"
    spec = importlib.util.spec_from_file_location("kek_wrap_migration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _SqliteOp:
    def __init__(self, conn) -> None:
        self.conn = conn

    def get_context(self):
        from types import SimpleNamespace

        return SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))

    def execute(self, sql: str) -> None:
        self.conn.execute(sql)


@pytest.fixture()
def sqlite_migration(monkeypatch):
    import sqlite3

    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE client_pii_keys (client_id TEXT PRIMARY KEY, key_id TEXT NOT NULL, "
                 "key_material TEXT, shredded_at TEXT)")
    module = _migration()
    conn.execute(module._SQLITE_SHRED_ONLY_V2)
    monkeypatch.setattr(module, "op", _SqliteOp(conn))
    yield module, conn
    conn.close()


def _trigger_sql(conn) -> str:
    return conn.execute("SELECT sql FROM sqlite_master WHERE type='trigger' "
                        "AND name='trg_client_pii_keys_shred_only'").fetchone()[0]


def test_downgrade_refused_while_wrapped_keys_exist_and_nothing_changes(sqlite_migration):
    import sqlite3

    module, conn = sqlite_migration
    conn.execute("INSERT INTO client_pii_keys VALUES ('c1', 'k1', 'akw1.local.v1.AAAA', NULL)")
    before = _trigger_sql(conn)
    with pytest.raises(sqlite3.IntegrityError, match="kek_downgrade_blocked_wrapped_akw1"):
        module.downgrade()
    assert _trigger_sql(conn) == before
    assert conn.execute("SELECT key_material FROM client_pii_keys").fetchone()[0] == "akw1.local.v1.AAAA"


def test_downgrade_without_wrapped_keys_restores_v1_then_upgrade_v2(sqlite_migration):
    module, conn = sqlite_migration
    conn.execute("INSERT INTO client_pii_keys VALUES ('c1', 'k1', 'plain-fernet-key', NULL)")
    conn.execute("INSERT INTO client_pii_keys VALUES ('c2', 'k2', NULL, '2026-12-06T00:00:00Z')")
    module.downgrade()
    assert "substr(NEW.key_material, 1, 5)" not in _trigger_sql(conn)
    module.upgrade()
    assert "substr(NEW.key_material, 1, 5) = 'akw1.'" in _trigger_sql(conn)
