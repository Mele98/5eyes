"""H-226 B4a: Machine Principal, DPoP-Senderbindung, Mandantenbindung, Scopes.

Echte HTTP-Aufrufe gegen ``/api/v1/principal`` (TestClient, Wegwerf-SQLite).
Tokens und DPoP-Nachweise werden mit Testschluesseln erzeugt, so wie der
Autorisierungsserver bzw. der Integrationsclient eines Instituts sie bildet.

Belegt (Bedrohungsmodell TB-04):

* AC-01: Bearer-Token wird nie angenommen; ein abgegriffenes Token mit einem
  fremden DPoP-Schluessel scheitert; Token ohne Bindung scheitert; ein
  Nachweis gilt nur einmal, nur fuer Methode/URL/Token dieser Anfrage;
* AC-02: Mandant nur aus der Registrierung; abweichender Mandanten-Claim
  sperrt; Request-Parameter erweitern die Bindung nie;
* Scopes nur innerhalb der Registrierung, kein Freigabe-Scope;
* Widerruf, Sperre, Schluesselrotation, Laufzeitrichtlinie, Mensch/Maschine
  getrennt, Startpflichten (fail-closed).
"""
from __future__ import annotations

import base64
import hashlib
import json
import time
import uuid
from types import SimpleNamespace

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

import models  # noqa: F401
from config import _machine_access_problem, parse_machine_jwks, settings
from database import Base, get_db
from main import app
from models.machine_auth import MachineClient
from models.tenant import Tenant
from services import machine_auth
from services.auth import create_access_token

NOW = "2026-12-06T09:00:00.000Z"
ISSUER = "https://as.institut.example"
AUDIENCE = "https://ares.institut.example/api/v1"
BASE_URL = "https://ares.institut.example"
URL = f"{BASE_URL}/api/v1/principal"


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def new_ec_key():
    return ec.generate_private_key(ec.SECP256R1())


def public_jwk(key, kid: str | None = None) -> dict:
    jwk = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(key.public_key()))
    jwk.pop("alg", None)
    if kid:
        jwk["kid"] = kid
    return jwk


def thumbprint(key) -> str:
    return machine_auth.jwk_thumbprint(public_jwk(key))


class Keys:
    def __init__(self):
        self.issuer = {"k1": new_ec_key(), "k2": new_ec_key()}
        self.client = new_ec_key()

    def jwks(self, *kids: str) -> str:
        return json.dumps({"keys": [public_jwk(self.issuer[k], k) for k in kids or ("k1",)]})


def access_token(keys: Keys, *, kid="k1", client_id="crm-a", scope="clients:read", dpop_key=None,
                 iat=None, lifetime=300, extra=None, typ="at+jwt", drop=(), cnf=True) -> str:
    now = int(time.time()) if iat is None else iat
    claims = {"iss": ISSUER, "aud": AUDIENCE, "sub": client_id, "client_id": client_id, "scope": scope,
              "iat": now, "exp": now + lifetime, "jti": uuid.uuid4().hex}
    if cnf:
        claims["cnf"] = {"jkt": thumbprint(dpop_key or keys.client)}
    claims.update(extra or {})
    for name in drop:
        claims.pop(name, None)
    return jwt.encode(claims, keys.issuer[kid], algorithm="ES256", headers={"kid": kid, "typ": typ})


def dpop_proof(key, token: str, *, method="GET", url=URL, iat=None, jti=None, typ="dpop+jwt",
               ath=None, jwk_override=None) -> str:
    claims = {"htm": method, "htu": url, "iat": int(time.time()) if iat is None else iat,
              "jti": jti or uuid.uuid4().hex,
              "ath": ath if ath is not None else _b64(hashlib.sha256(token.encode()).digest())}
    header = {"typ": typ, "jwk": jwk_override or public_jwk(key)}
    return jwt.encode(claims, key, algorithm="ES256", headers=header)


def headers(token: str, proof: str | None, scheme="DPoP") -> dict:
    out = {"Authorization": f"{scheme} {token}"}
    if proof is not None:
        out["DPoP"] = proof
    return out


@pytest.fixture()
def keys():
    return Keys()


@pytest.fixture()
def env(tmp_path, monkeypatch, keys):
    values = {"machine_access": True, "machine_token_issuer": ISSUER, "machine_token_audience": AUDIENCE,
              "machine_token_jwks": keys.jwks("k1", "k2"), "machine_token_max_lifetime_seconds": 600,
              "machine_clock_skew_seconds": 30, "machine_sender_constraint": "dpop",
              "public_base_url": BASE_URL, "machine_rate_limit_client_route_per_minute": 1000,
              "machine_rate_limit_tenant_per_minute": 1000}
    for key, value in values.items():
        monkeypatch.setattr(settings, key, value, raising=False)
    engine = create_engine(f"sqlite:///{tmp_path / 'b4a.db'}")
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as db:
        for tid in ("t-a", "t-b"):
            db.add(Tenant(id=tid, display_name=tid, slug=tid, hosting_tier="tier2", license_status="active",
                          max_users=5, is_active=1, created_at=NOW, updated_at=NOW))
        db.flush()
        machine_auth.register_machine_client(db, tenant_id="t-a", client_id="crm-a", display_name="CRM A",
                                             scopes=["clients:read", "holdings:import"],
                                             requested_by="ops-1", approved_by="sec-1")
        machine_auth.register_machine_client(db, tenant_id="t-b", client_id="crm-b", display_name="CRM B",
                                             scopes=["clients:read"], requested_by="ops-1", approved_by="sec-1")
        db.commit()

    def _db():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _db
    client = TestClient(app)
    yield SimpleNamespace(client=client, factory=factory, keys=keys, engine=engine)
    app.dependency_overrides.pop(get_db, None)
    engine.dispose()


def call(env, token, proof, scheme="DPoP", url="/api/v1/principal"):
    return env.client.get(url, headers=headers(token, proof, scheme))


def reason(response) -> str:
    """B5a: /api/v1 antwortet mit RFC-9457-Problem (``reason_code`` auf oberster Ebene)."""
    body = response.json()
    return body["reason_code"] if "reason_code" in body else body["detail"]["reason_code"]


def ok_request(env, **token_kw):
    token = access_token(env.keys, **token_kw)
    return call(env, token, dpop_proof(env.keys.client, token, iat=token_kw.get("iat")))


# --- Erfolgspfad -------------------------------------------------------------

def test_valid_dpop_token_yields_machine_principal_bound_to_registered_tenant(env):
    response = ok_request(env)
    assert response.status_code == 200, response.text
    assert response.json() == {"kind": "machine", "client_id": "crm-a", "tenant_id": "t-a",
                               "scopes": ["clients:read"]}


# --- AC-01 Senderbindung -----------------------------------------------------

def test_bearer_scheme_is_refused_even_for_a_valid_token(env):
    token = access_token(env.keys)
    response = call(env, token, dpop_proof(env.keys.client, token), scheme="Bearer")
    assert response.status_code == 401 and reason(response) == "MACHINE_TOKEN_NOT_SENDER_BOUND"
    assert response.headers["WWW-Authenticate"].startswith("DPoP ")


def test_stolen_token_with_attacker_key_is_refused(env):
    token = access_token(env.keys)  # an den Schluessel des Clients gebunden
    response = call(env, token, dpop_proof(new_ec_key(), token))
    assert response.status_code == 401 and reason(response) == "MACHINE_TOKEN_NOT_SENDER_BOUND"


def test_token_without_binding_is_refused(env):
    token = access_token(env.keys, cnf=False)
    response = call(env, token, dpop_proof(env.keys.client, token))
    assert response.status_code == 401 and reason(response) == "MACHINE_TOKEN_NOT_SENDER_BOUND"


def test_proof_is_single_use(env):
    token = access_token(env.keys)
    proof = dpop_proof(env.keys.client, token)
    assert call(env, token, proof).status_code == 200
    again = call(env, token, proof)
    assert again.status_code == 401 and reason(again) == "MACHINE_DPOP_REPLAY"
    assert call(env, token, dpop_proof(env.keys.client, token)).status_code == 200  # neuer Nachweis


@pytest.mark.parametrize("variant", ["missing", "method", "url", "host", "ath", "old", "future", "typ",
                                     "private_jwk", "garbage"])
def test_proof_must_belong_to_exactly_this_request(env, variant):
    token = access_token(env.keys)
    key = env.keys.client
    now = int(time.time())
    proof = {
        "missing": None,
        "method": dpop_proof(key, token, method="POST"),
        "url": dpop_proof(key, token, url=f"{BASE_URL}/api/v1/other"),
        "host": dpop_proof(key, token, url="https://angreifer.example/api/v1/principal"),
        "ath": dpop_proof(key, token, ath=_b64(hashlib.sha256(b"anderes-token").digest())),
        "old": dpop_proof(key, token, iat=now - 120),
        "future": dpop_proof(key, token, iat=now + 120),
        "typ": dpop_proof(key, token, typ="JWT"),
        "private_jwk": dpop_proof(key, token, jwk_override={**public_jwk(key), "d": "AAAA"}),
        "garbage": "kein.jwt.nachweis",
    }[variant]
    response = call(env, token, proof)
    assert response.status_code == 401 and reason(response) == "MACHINE_DPOP_PROOF_INVALID", variant


def test_htu_ignores_spoofed_host_header(env):
    """``htu`` wird gegen public_base_url geprueft, nie gegen Host/X-Forwarded-Host."""
    token = access_token(env.keys)
    spoofed = "https://angreifer.example/api/v1/principal"
    response = env.client.get("/api/v1/principal", headers={
        **headers(token, dpop_proof(env.keys.client, token, url=spoofed)),
        "Host": "angreifer.example", "X-Forwarded-Host": "angreifer.example"})
    assert response.status_code == 401 and reason(response) == "MACHINE_DPOP_PROOF_INVALID"


def test_pinned_dpop_keys_restrict_the_client(env):
    with env.factory() as db:
        db.execute(text("UPDATE machine_clients SET dpop_jkt_pins = :p WHERE client_id = 'crm-a'"),
                   {"p": json.dumps(["anderer-fingerabdruck"])})
        db.commit()
    response = ok_request(env)
    assert response.status_code == 401 and reason(response) == "MACHINE_TOKEN_NOT_SENDER_BOUND"
    with env.factory() as db:
        db.execute(text("UPDATE machine_clients SET dpop_jkt_pins = :p WHERE client_id = 'crm-a'"),
                   {"p": json.dumps([thumbprint(env.keys.client)])})
        db.commit()
    assert ok_request(env).status_code == 200


# --- AC-02 Mandantenbindung --------------------------------------------------

@pytest.mark.parametrize("claim", ["tid", "tenant_id"])
def test_foreign_tenant_claim_is_refused(env, claim):
    response = ok_request(env, extra={claim: "t-b"})
    assert response.status_code == 401 and reason(response) == "MACHINE_TENANT_MISMATCH"
    assert ok_request(env, extra={claim: "t-a"}).status_code == 200


def test_request_parameter_never_widens_the_tenant(env):
    token = access_token(env.keys)
    url = f"{URL}?tenant_id=t-b"
    response = env.client.get("/api/v1/principal?tenant_id=t-b",
                              headers=headers(token, dpop_proof(env.keys.client, token, url=url)))
    assert response.status_code == 200 and response.json()["tenant_id"] == "t-a"


def test_inactive_tenant_blocks_its_clients(env):
    with env.factory() as db:
        db.execute(text("UPDATE tenants SET license_status = 'suspended' WHERE id = 't-a'"))
        db.commit()
    response = ok_request(env)
    assert response.status_code == 403 and reason(response) == "MACHINE_TENANT_BLOCKED"


# --- Scopes ------------------------------------------------------------------

@pytest.mark.parametrize("scope", ["clients:read clients:write", "events:manage", "admin", ""])
def test_scopes_outside_registration_are_refused(env, scope):
    response = ok_request(env, scope=scope)
    assert response.status_code in (401, 403)
    assert reason(response) in ("MACHINE_SCOPE_NOT_ALLOWED", "MACHINE_TOKEN_INVALID")


def test_require_machine_scope_checks_the_token_scope(env):
    principal = machine_auth.MachinePrincipal("crm-a", "t-a", frozenset({"clients:read"}), "j")
    assert machine_auth.require_machine_scope("clients:read")(principal) is principal
    with pytest.raises(machine_auth.MachineAuthError) as exc:
        machine_auth.require_machine_scope("holdings:import")(principal)
    assert exc.value.reason_code == "MACHINE_SCOPE_MISSING" and exc.value.http_status == 403
    with pytest.raises(ValueError):
        machine_auth.require_machine_scope("approvals:grant")


def test_scope_catalog_grants_no_approval_signature_or_four_eyes():
    forbidden = ("approv", "sign", "release", "four", "admin", "role")
    assert not [s for s in machine_auth.MACHINE_SCOPES if any(f in s for f in forbidden)]


def test_registration_rejects_unknown_scopes_and_requires_four_eyes(env):
    with env.factory() as db:
        with pytest.raises(machine_auth.DomainError):
            machine_auth.register_machine_client(db, tenant_id="t-a", client_id="x", display_name="x",
                                                 scopes=["approvals:grant"], requested_by="a", approved_by="b")
        with pytest.raises(IntegrityError):
            machine_auth.register_machine_client(db, tenant_id="t-a", client_id="y", display_name="y",
                                                 scopes=["clients:read"], requested_by="a", approved_by="a")


# --- Widerruf, Sperre, Rotation ----------------------------------------------

def test_suspend_reactivate_and_revoke(env):
    old = access_token(env.keys, iat=int(time.time()) - 5)
    assert call(env, old, dpop_proof(env.keys.client, old)).status_code == 200
    with env.factory() as db:
        client = db.query(MachineClient).filter_by(client_id="crm-a").one()
        machine_auth.set_machine_client_status(db, client, "suspended")
        db.commit()
    response = call(env, old, dpop_proof(env.keys.client, old))
    assert response.status_code == 401 and reason(response) == "MACHINE_CLIENT_INACTIVE"
    with env.factory() as db:
        client = db.query(MachineClient).filter_by(client_id="crm-a").one()
        machine_auth.set_machine_client_status(db, client, "active")
        db.commit()
        valid_after = client.tokens_valid_after
    response = call(env, old, dpop_proof(env.keys.client, old))
    assert response.status_code == 401 and reason(response) == "MACHINE_TOKEN_REVOKED"
    fresh = access_token(env.keys, iat=valid_after)
    assert call(env, fresh, dpop_proof(env.keys.client, fresh)).status_code == 200
    with env.factory() as db:
        client = db.query(MachineClient).filter_by(client_id="crm-a").one()
        machine_auth.set_machine_client_status(db, client, "revoked")
        db.commit()
        client.status = "active"
        with pytest.raises(IntegrityError):
            db.commit()


def test_unknown_client_is_refused(env):
    response = ok_request(env, client_id="crm-unbekannt")
    assert response.status_code == 401 and reason(response) == "MACHINE_CLIENT_UNKNOWN"


def test_issuer_key_rotation(env, monkeypatch):
    assert ok_request(env, kid="k1").status_code == 200
    assert ok_request(env, kid="k2").status_code == 200
    monkeypatch.setattr(settings, "machine_token_jwks", env.keys.jwks("k2"), raising=False)
    response = ok_request(env, kid="k1")
    assert response.status_code == 401 and reason(response) == "MACHINE_TOKEN_INVALID"
    assert ok_request(env, kid="k2").status_code == 200


# --- Token-Richtlinie --------------------------------------------------------

@pytest.mark.parametrize("variant", ["lifetime", "expired", "future", "issuer", "audience", "typ", "jti",
                                     "client_id", "unknown_kid", "forged"])
def test_token_policy_is_enforced(env, variant):
    keys = env.keys
    now = int(time.time())
    kwargs = {
        "lifetime": {"lifetime": 601},
        "expired": {"iat": now - 400, "lifetime": 300},
        "future": {"iat": now + 120},
        "issuer": {"extra": {"iss": "https://anderer.example"}},
        "audience": {"extra": {"aud": "https://andere-app.example"}},
        "typ": {"typ": "JWT"},
        "jti": {"drop": ("jti",)},
        "client_id": {"drop": ("client_id",)},
    }.get(variant)
    if variant == "unknown_kid":
        keys.issuer["k9"] = new_ec_key()
        token = access_token(keys, kid="k9")
    elif variant == "forged":
        token = access_token(keys)
        head, body, _sig = token.split(".")
        claims = json.loads(base64.urlsafe_b64decode(body + "=="))
        claims["scope"] = "clients:read holdings:import"
        token = ".".join((head, _b64(json.dumps(claims).encode()), _sig))
    else:
        token = access_token(keys, **kwargs)
    response = call(env, token, dpop_proof(keys.client, token))
    assert response.status_code == 401 and reason(response) == "MACHINE_TOKEN_INVALID", variant


def test_symmetric_or_unsigned_tokens_are_refused(env):
    now = int(time.time())
    claims = {"iss": ISSUER, "aud": AUDIENCE, "client_id": "crm-a", "scope": "clients:read", "iat": now,
              "exp": now + 60, "jti": "x", "cnf": {"jkt": thumbprint(env.keys.client)}}
    for token in (jwt.encode(claims, "geheim" * 8, algorithm="HS256", headers={"kid": "k1", "typ": "at+jwt"}),
                  jwt.encode(claims, None, algorithm="none", headers={"kid": "k1", "typ": "at+jwt"})):
        response = call(env, token, dpop_proof(env.keys.client, token))
        assert response.status_code == 401 and reason(response) == "MACHINE_TOKEN_INVALID"


# --- Mensch und Maschine getrennt --------------------------------------------

def test_human_token_never_works_on_the_machine_path(env):
    human = create_access_token({"sub": "u-1", "tid": "t-a"})
    for scheme in ("Bearer", "DPoP"):
        response = call(env, human, dpop_proof(env.keys.client, human), scheme=scheme)
        assert response.status_code == 401
        assert reason(response) in ("MACHINE_TOKEN_NOT_SENDER_BOUND", "MACHINE_TOKEN_INVALID")


def test_machine_token_never_works_on_the_human_path(env):
    token = access_token(env.keys)
    response = env.client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401


def test_machine_access_is_off_by_default(env, monkeypatch):
    monkeypatch.setattr(settings, "machine_access", False, raising=False)
    response = ok_request(env)
    assert response.status_code == 503 and reason(response) == "MACHINE_ACCESS_DISABLED"


# --- Startpflichten (fail-closed) --------------------------------------------

def _cfg(keys, **over):
    base = dict(machine_access=True, server_profile=True, machine_token_max_lifetime_seconds=300,
                machine_clock_skew_seconds=30, machine_sender_constraint="dpop", machine_token_issuer=ISSUER,
                machine_token_audience=AUDIENCE, public_base_url=BASE_URL, machine_token_jwks=keys.jwks("k1"),
                machine_rate_limit_client_route_per_minute=100, machine_rate_limit_tenant_per_minute=500)
    base.update(over)
    return SimpleNamespace(**base)


def test_startup_configuration_matrix(keys):
    assert _machine_access_problem(_cfg(keys)) is None
    assert _machine_access_problem(_cfg(keys, machine_access=False, server_profile=False)) is None
    rsa_small = rsa.generate_private_key(public_exponent=65537, key_size=1024)
    small = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(rsa_small.public_key()))
    private = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(keys.client))
    cases = {
        "MACHINE_ACCESS_REQUIRES_SERVER_PROFILE": {"server_profile": False},
        "MACHINE_TOKEN_POLICY_MISSING": {"machine_token_max_lifetime_seconds": None},
        "RATE_LIMIT_POLICY_MISSING": {"machine_rate_limit_tenant_per_minute": None},
        "SENDER_CONSTRAINT_PROFILE_MISSING": {"machine_sender_constraint": ""},
        "MACHINE_SENDER_PROFILE_NOT_SUPPORTED": {"machine_sender_constraint": "mtls"},
        "MACHINE_ISSUER_CONFIG_INVALID": {"machine_token_audience": ""},
    }
    for code, over in cases.items():
        assert str(_machine_access_problem(_cfg(keys, **over))).startswith(code), code
    assert str(_machine_access_problem(_cfg(keys, public_base_url="http://ares.example"))).startswith(
        "MACHINE_ISSUER_CONFIG_INVALID")
    for jwks in ({"keys": [{**small, "kid": "r"}]}, {"keys": [{**private, "kid": "p"}]},
                 {"keys": [{"kty": "oct", "k": "AAAA", "kid": "s"}]},
                 {"keys": [public_jwk(keys.issuer["k1"], "d"), public_jwk(keys.issuer["k2"], "d")]},
                 {"keys": [{**public_jwk(keys.issuer["k1"], "e"), "use": "enc"}]}, {"keys": []}):
        problem = _machine_access_problem(_cfg(keys, machine_token_jwks=json.dumps(jwks)))
        assert str(problem).startswith("MACHINE_ISSUER_CONFIG_INVALID"), jwks
        assert "AAAA" not in str(problem) and private["d"] not in str(problem)


def test_rsa_and_ed25519_issuer_keys_are_accepted():
    from cryptography.hazmat.primitives.asymmetric import ed25519

    rsa_key = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(
        rsa.generate_private_key(public_exponent=65537, key_size=2048).public_key()))
    ed_key = json.loads(jwt.algorithms.OKPAlgorithm.to_jwk(ed25519.Ed25519PrivateKey.generate().public_key()))
    parsed = parse_machine_jwks(json.dumps({"keys": [{**rsa_key, "kid": "r"}, {**ed_key, "kid": "e"}]}))
    assert set(parsed) == {"r", "e"}


# --- Datenbank-Schutz der Registrierung --------------------------------------

@pytest.mark.parametrize("statement", [
    "UPDATE machine_clients SET tenant_id = 't-b' WHERE client_id = 'crm-a'",
    "UPDATE machine_clients SET client_id = 'crm-z' WHERE client_id = 'crm-a'",
    "UPDATE machine_clients SET tokens_valid_after = -1 WHERE client_id = 'crm-a'",
    "DELETE FROM machine_clients WHERE client_id = 'crm-a'",
])
def test_registry_is_guarded_in_the_database(env, statement):
    with env.factory() as db:
        db.execute(text("UPDATE machine_clients SET tokens_valid_after = 10 WHERE client_id = 'crm-a'"))
        db.commit()
        with pytest.raises(Exception, match="machine_clients|CHECK"):
            db.execute(text(statement))
        db.rollback()


def test_rfc7638_thumbprint_reference_vector():
    """RFC 7638 §3.1 (RSA-Beispiel)."""
    jwk = {"kty": "RSA", "e": "AQAB", "alg": "RS256", "kid": "2011-04-29", "n": (
        "0vx7agoebGcQSuuPiLJXZptN9nndrQmbXEps2aiAFbWhM78LhWx4cbbfAAtVT86zwu1RK7aPFFxuhDR1L6tSoc_BJECPebWKRXjB"
        "ZCiFV4n3oknjhMstn64tZ_2W-5JsGY4Hc5n9yBXArwl93lqt7_RN5w6Cf0h4QyQ5v-65YGjQR0_FDW2QvzqY368QQMicAtaSqzs8K"
        "JZgnYb9c7d0zgdAZHzu6qMQvRL5hajrn1n91CbOpbISD08qNLyrdkt-bFTWhAI4vMQFh6WeZu0fM4lFd2NcRwr3XPksINHaQ-G_x"
        "BniIqbw0Ls1jF44-csFCur-kEgU8awapJzKnqDKgw")}
    assert machine_auth.jwk_thumbprint(jwk) == "NzbLsXh8uDCcd-6MNwXF4W_7noWXFZAfHkxZsRGC9Xs"


def test_operator_cli_suspends_and_lists_without_secrets(env, monkeypatch, capsys):
    """Registrieren und Wieder-Freigeben nur als Vier-Augen-Entscheid
    (C-H260-01, tests/test_h226_dual_control.py); die CLI sperrt, widerruft
    und listet -- ohne Personenangaben und ohne Geheimnisse."""
    import database
    from scripts import machine_clients as cli

    monkeypatch.setattr(database, "SessionLocal", env.factory)
    with pytest.raises(SystemExit):
        cli.main(["register", "--tenant", "t-b", "--client-id", "core-b", "--name", "Kern B",
                  "--scope", "holdings:import", "--requested-by", "ops-2", "--approved-by", "sec-2"])
    capsys.readouterr()
    assert cli.main(["status", "--client-id", "crm-b", "--set", "suspended"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "suspended"
    with pytest.raises(SystemExit):
        cli.main(["status", "--client-id", "crm-b", "--set", "active"])
    capsys.readouterr()
    assert cli.main(["status", "--client-id", "fehlt", "--set", "revoked"]) == 2
    capsys.readouterr()
    assert cli.main(["list"]) == 0
    out = capsys.readouterr().out
    listed = {row["client_id"]: row for row in json.loads(out)}
    assert set(listed) == {"crm-a", "crm-b"} and listed["crm-b"]["status"] == "suspended"
    assert "BEGIN" not in out
    assert set(listed["crm-b"]) == {"client_id", "tenant_id", "scopes", "status", "tokens_valid_after",
                                    "dpop_jkt_pins"}
