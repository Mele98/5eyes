"""H-226 B3a: Unternehmens-Login (OIDC Authorization Code + PKCE).

Echte HTTP-Aufrufe (TestClient, Wegwerf-SQLite). Der Identitaetsdienst ist
eine Attrappe des Token-Endpunkts, die selbst prueft, was ein echter Dienst
prueft (PKCE S256, signierte Client-Assertion mit ``aud`` = Token-Endpunkt,
Redirect-URI) und ein ID-Token mit Testschluessel ausstellt.

Belegt (Bedrohungsmodell TB-02):

* AC-04: Rolle nur aus stabilen Gruppen-IDs; unbekannte Gruppe sperrt,
  mehrdeutige Gruppen sperren, ein Anzeigename verschafft keine Rolle;
* AC-05: Konto nur ueber (Issuer, Subject), nie ueber die E-Mail;
* AC-06: fremder Issuer, fremde Audience/azp, falsches Verfahren, unbekannter
  Schluessel, abgelaufenes Token, falscher Nonce werden abgewiesen;
* AC-08: ohne freigegebenen Authentisierungskontext (acr) keine Anmeldung;
* AC-39: Anlage, Rollenwechsel und Anmeldung stehen mit Issuer/Subject in der
  Auditkette;
* AC-40: Autorisierungscode und ID-Token erscheinen in keiner Ares-URL; der
  einmalige Login-Code steht nur im Fragment; ``state`` und Login-Code gelten
  genau einmal;
* lokale Anmeldewege sind mit Unternehmens-Login gesperrt
  (``HUMAN_LOGIN_IDP_ONLY``), ausser dem Plattform-Notfallkonto bei
  ``super_admin_only``; Startpflichten fail-closed.
"""
from __future__ import annotations

import base64
import hashlib
import json
import time
import uuid
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

import models  # noqa: F401
from config import _oidc_problem, settings
from database import Base, get_db
from main import app
from models.identity import UserIdentity
from models.tenant import Tenant
from models.users import User
from services import oidc_login
from services.auth import hash_password

NOW = "2026-12-07T09:00:00.000Z"
ISSUER = "https://idp.institut.example/realms/bank"
CLIENT_ID = "ares-web"
TOKEN_ENDPOINT = "https://idp.institut.example/realms/bank/token"
AUTH_ENDPOINT = "https://idp.institut.example/realms/bank/auth"
BASE_URL = "https://ares.institut.example"
ACR = "urn:institut:mfa"
GROUPS = {"9b1f-advisors": "advisor", "5c2e-admins": "admin"}


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _jwk(key, kid):
    jwk = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(key.public_key()))
    jwk.pop("alg", None)
    jwk["kid"] = kid
    return jwk


class FakeIdp:
    """Token-Endpunkt-Attrappe mit den Pruefungen eines echten Dienstes."""

    def __init__(self):
        self.signing_key = ec.generate_private_key(ec.SECP256R1())
        self.client_key = ec.generate_private_key(ec.SECP256R1())
        self.pending: dict[str, dict] = {}   # code -> {challenge, nonce, claims}
        self.requests: list[dict] = []
        self.fail = False

    @property
    def jwks(self) -> str:
        return json.dumps({"keys": [_jwk(self.signing_key, "idp-1")]})

    @property
    def client_pem(self) -> str:
        return self.client_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                             serialization.NoEncryption()).decode()

    def id_token(self, nonce, *, sub="emp-1001", groups=("9b1f-advisors",), acr=ACR, extra=None, key=None,
                 kid="idp-1", alg="ES256", lifetime=300):
        now = int(time.time())
        claims = {"iss": ISSUER, "aud": CLIENT_ID, "sub": sub, "nonce": nonce, "iat": now, "exp": now + lifetime,
                  "name": "Erika Beispiel", "email": "erika@institut.example", "groups": list(groups)}
        if acr is not None:
            claims["acr"] = acr
        claims.update(extra or {})
        return jwt.encode(claims, key or self.signing_key, algorithm=alg, headers={"kid": kid})

    def token_endpoint(self, url, form):
        if self.fail:
            raise OSError("down")
        self.requests.append(dict(form))
        assert url == TOKEN_ENDPOINT
        assert form["grant_type"] == "authorization_code"
        assert form["redirect_uri"] == f"{BASE_URL}/auth/oidc/callback"
        assertion = jwt.decode(form["client_assertion"], self.client_key.public_key(), algorithms=["ES256"],
                               audience=TOKEN_ENDPOINT)
        assert assertion["iss"] == assertion["sub"] == CLIENT_ID
        entry = self.pending.pop(form["code"])
        challenge = _b64(hashlib.sha256(form["code_verifier"].encode()).digest())
        assert challenge == entry["challenge"], "PKCE verletzt"
        return {"id_token": entry["make"](entry["nonce"]), "access_token": "idp-access", "token_type": "Bearer"}


@pytest.fixture()
def idp():
    return FakeIdp()


@pytest.fixture()
def env(tmp_path, monkeypatch, idp):
    values = {"oidc_enabled": True, "server_profile": False, "oidc_issuer": ISSUER, "oidc_client_id": CLIENT_ID,
              "oidc_authorization_endpoint": AUTH_ENDPOINT, "oidc_token_endpoint": TOKEN_ENDPOINT,
              "oidc_jwks": idp.jwks, "oidc_client_private_key": idp.client_pem, "oidc_client_key_id": "ares-1",
              "oidc_clock_skew_seconds": 30, "oidc_tenant_id": "t-a", "oidc_group_claim": "groups",
              "oidc_group_role_map": json.dumps(GROUPS), "oidc_accepted_acr": ACR, "oidc_local_login": "disabled",
              "oidc_post_login_path": "/app/", "public_base_url": BASE_URL}
    for key, value in values.items():
        monkeypatch.setattr(settings, key, value, raising=False)
    monkeypatch.setattr(oidc_login, "_post_token_request", idp.token_endpoint)
    engine = create_engine(f"sqlite:///{tmp_path / 'b3a.db'}")
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as db:
        for tid in ("t-a", "t-b"):
            db.add(Tenant(id=tid, display_name=tid, slug=tid, hosting_tier="tier2", license_status="active",
                          max_users=50, is_active=1, created_at=NOW, updated_at=NOW))
        db.add(User(id="local-1", tenant_id="t-a", username="erika.lokal", password_hash=hash_password("Lokal-Pw-12345!"),
                    full_name="Erika Lokal", email="erika@institut.example", role="admin", is_active=1,
                    created_at=NOW, updated_at=NOW))
        db.add(User(id="sa-1", tenant_id=None, username="notfall", password_hash=hash_password("Notfall-Pw-12345!"),
                    full_name="Notfall", role="super_admin", is_active=1, created_at=NOW, updated_at=NOW))
        db.commit()

    def _db():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _db
    yield SimpleNamespace(client=TestClient(app), factory=factory, idp=idp)
    app.dependency_overrides.pop(get_db, None)
    engine.dispose()


def start(env):
    response = env.client.get("/auth/oidc/start")
    assert response.status_code == 200, response.text
    url = response.json()["authorization_url"]
    query = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
    assert url.startswith(AUTH_ENDPOINT + "?") and query["code_challenge_method"] == "S256"
    assert query["redirect_uri"] == f"{BASE_URL}/auth/oidc/callback" and "code_verifier" not in query
    return query


def callback(env, state, code):
    response = env.client.get(f"/auth/oidc/callback?code={code}&state={state}", follow_redirects=False)
    assert response.status_code == 303
    location = response.headers["location"]
    parts = urlsplit(location)
    assert f"{parts.scheme}://{parts.netloc}" == BASE_URL and parts.path == "/app/" and not parts.query
    assert response.headers["Referrer-Policy"] == "no-referrer"
    return dict(item.split("=", 1) for item in parts.fragment.split("&"))


def login(env, **token_kw):
    query = start(env)
    code = uuid.uuid4().hex
    env.idp.pending[code] = {"challenge": query["code_challenge"], "nonce": query["nonce"],
                             "make": lambda nonce: env.idp.id_token(nonce, **token_kw)}
    return query, code, callback(env, query["state"], code)


def exchange(env, login_code):
    return env.client.post("/auth/oidc/exchange", json={"login_code": login_code})


def full_login(env, **token_kw):
    _q, _c, fragment = login(env, **token_kw)
    assert "login_code" in fragment, fragment
    response = exchange(env, fragment["login_code"])
    assert response.status_code == 200, response.text
    return response.json()


def me(env, token):
    return env.client.get("/auth/me", headers={"Authorization": f"Bearer {token}"}).json()


# --- Erfolgspfad und AC-40 ----------------------------------------------------

def test_first_login_creates_account_from_group_and_issues_ares_session(env):
    query, code, fragment = login(env)
    assert set(fragment) == {"login_code"}
    assert code not in fragment["login_code"] and "id_token" not in fragment
    token = exchange(env, fragment["login_code"]).json()["access_token"]
    profile = me(env, token)
    assert profile["role"] == "advisor"
    with env.factory() as db:
        link = db.query(UserIdentity).one()
        assert (link.issuer, link.subject, link.user_id, link.tenant_id) == (ISSUER, "emp-1001", profile["id"], "t-a")
        assert db.get(User, profile["id"]).tenant_id == "t-a"
        audit = db.execute(text("SELECT action, field_name, new_value FROM audit_log WHERE record_id = :u "
                                "ORDER BY rowid"), {"u": profile["id"]}).all()
    assert [a[0] for a in audit] == ["CREATE", "LOGIN"]
    assert all(f"{ISSUER}|emp-1001" in a[2] for a in audit)
    form = env.idp.requests[-1]
    assert form["client_assertion_type"].endswith("jwt-bearer") and form["client_id"] == CLIENT_ID


def test_state_and_login_code_are_single_use(env):
    query, code, fragment = login(env)
    env.idp.pending[code] = {"challenge": query["code_challenge"], "nonce": query["nonce"],
                             "make": env.idp.id_token}
    assert callback(env, query["state"], code) == {"login_error": "OIDC_STATE_INVALID"}
    assert exchange(env, fragment["login_code"]).status_code == 200
    again = exchange(env, fragment["login_code"])
    assert again.status_code == 401 and again.json()["detail"]["reason_code"] == "OIDC_STATE_INVALID"
    assert callback(env, "unbekannt", "x") == {"login_error": "OIDC_STATE_INVALID"}


def test_expired_state_and_expired_login_code(env, monkeypatch):
    query = start(env)
    real = time.time
    monkeypatch.setattr(oidc_login, "_now", lambda: real() + oidc_login.STATE_TTL_SECONDS + 5)
    assert callback(env, query["state"], "c") == {"login_error": "OIDC_STATE_INVALID"}
    monkeypatch.setattr(oidc_login, "_now", real)
    _q, _c, fragment = login(env)
    monkeypatch.setattr(oidc_login, "_now", lambda: real() + oidc_login.LOGIN_CODE_TTL_SECONDS + 5)
    assert exchange(env, fragment["login_code"]).status_code == 401


# --- AC-06 Token-Pruefung -----------------------------------------------------

@pytest.mark.parametrize("variant", ["issuer", "audience", "azp", "azp_single", "multi_aud_no_azp", "nonce", "expired", "unknown_kid", "foreign_key",
                                     "hs256", "no_sub"])
def test_id_token_trust_is_enforced(env, variant):
    other = ec.generate_private_key(ec.SECP256R1())
    kw = {
        "issuer": {"extra": {"iss": "https://fremd.example"}},
        "audience": {"extra": {"aud": "anderer-client"}},
        "azp": {"extra": {"aud": [CLIENT_ID, "x"], "azp": "x"}},
        "azp_single": {"extra": {"azp": "anderer-client"}},
        "multi_aud_no_azp": {"extra": {"aud": [CLIENT_ID, "x"]}},
        "nonce": {"extra": {"nonce": "untergeschoben"}},
        "expired": {"lifetime": -120},
        "unknown_kid": {"kid": "idp-9"},
        "foreign_key": {"key": other},
        "no_sub": {"extra": {"sub": ""}},
    }.get(variant, {})
    if variant == "hs256":
        kw = {"key": "geheim" * 8, "alg": "HS256"}
    _q, _c, fragment = login(env, **kw)
    assert fragment == {"login_error": "OIDC_TOKEN_INVALID"}, variant


# --- AC-08 MFA-Nachweis -------------------------------------------------------

@pytest.mark.parametrize("acr", [None, "urn:institut:password"])
def test_login_without_accepted_mfa_context_is_refused(env, acr):
    _q, _c, fragment = login(env, acr=acr)
    assert fragment == {"login_error": "EXTERNAL_MFA_ASSURANCE_INSUFFICIENT"}
    with env.factory() as db:
        assert db.query(UserIdentity).count() == 0


# --- AC-04 Gruppenabbildung ---------------------------------------------------

@pytest.mark.parametrize("groups,code", [
    ((), "OIDC_GROUP_UNMAPPED"),
    (("Ares Administratoren",), "OIDC_GROUP_UNMAPPED"),  # Anzeigename statt stabiler ID
    (("9b1f-advisors", "5c2e-admins"), "OIDC_GROUP_AMBIGUOUS"),
])
def test_role_only_from_stable_unambiguous_group(env, groups, code):
    _q, _c, fragment = login(env, groups=groups)
    assert fragment == {"login_error": code}


def test_role_follows_the_identity_provider_and_is_audited(env):
    first = full_login(env)
    user_id = me(env, first["access_token"])["id"]
    second = full_login(env, groups=("5c2e-admins",))
    assert me(env, second["access_token"])["role"] == "admin"
    with env.factory() as db:
        row = db.execute(text("SELECT old_value, new_value FROM audit_log WHERE record_id = :u AND action = 'UPDATE' "
                              "AND field_name = 'role'"), {"u": user_id}).one()
    assert tuple(row) == ("advisor", "admin")
    assert me(env, first["access_token"])["role"] == "admin"  # Rolle wirkt sofort, auch fuer alte Sitzung


# --- AC-05 Konto nur ueber Issuer+Subject --------------------------------------

def test_account_is_never_linked_by_email(env):
    profile = me(env, full_login(env)["access_token"])
    assert profile["id"] != "local-1"  # gleiche E-Mail wie das lokale Konto, trotzdem neues Konto
    other = me(env, full_login(env, sub="emp-2002")["access_token"])
    assert other["id"] not in (profile["id"], "local-1")
    again = me(env, full_login(env)["access_token"])
    assert again["id"] == profile["id"]


def test_deactivated_account_is_blocked(env):
    profile = me(env, full_login(env)["access_token"])
    with env.factory() as db:
        db.execute(text("UPDATE users SET is_active = 0 WHERE id = :u"), {"u": profile["id"]})
        db.commit()
    _q, _c, fragment = login(env)
    assert fragment == {"login_error": "OIDC_ACCOUNT_BLOCKED"}


def test_compromised_account_is_blocked(env):
    profile = me(env, full_login(env)["access_token"])
    with env.factory() as db:
        db.execute(text("UPDATE users SET compromised_since = :n WHERE id = :u"), {"n": NOW, "u": profile["id"]})
        db.commit()
    _q, _c, fragment = login(env)
    assert fragment == {"login_error": "OIDC_ACCOUNT_BLOCKED"}


def test_identity_link_is_immutable(env):
    full_login(env)
    with env.factory() as db:
        with pytest.raises(Exception, match="immutable"):
            db.execute(text("UPDATE user_identities SET subject = 'emp-9999'"))
        db.rollback()


def test_provider_outage_is_typed(env):
    env.idp.fail = True
    _q, _c, fragment = login(env)
    assert fragment == {"login_error": "OIDC_PROVIDER_UNAVAILABLE"}


# --- Lokale Anmeldewege -------------------------------------------------------

def test_local_human_login_paths_are_closed(env):
    response = env.client.post("/auth/login", json={"username": "erika.lokal", "password": "Lokal-Pw-12345!"})
    assert response.status_code == 403 and response.json()["detail"]["reason_code"] == "HUMAN_LOGIN_IDP_ONLY"
    for path, body in (("/auth/invite/accept", {"token": "x", "password": "Neu-Pw-123456789!"}),
                       ("/auth/password-reset/confirm", {"token": "x", "new_password": "Neu-Pw-123456789!"}),
                       ("/auth/bootstrap-admin", {"username": "a", "password": "Neu-Pw-123456789!",
                                                  "full_name": "A"})):
        response = env.client.post(path, json=body)
        assert response.status_code in (403, 422), (path, response.text)
        if response.status_code == 403:
            assert response.json()["detail"]["reason_code"] == "HUMAN_LOGIN_IDP_ONLY", path
    response = env.client.post("/auth/login", json={"username": "notfall", "password": "Notfall-Pw-12345!"})
    assert response.status_code == 403


def test_emergency_super_admin_only_when_policy_allows(env, monkeypatch):
    monkeypatch.setattr(settings, "oidc_local_login", "super_admin_only", raising=False)
    response = env.client.post("/auth/login", json={"username": "notfall", "password": "Notfall-Pw-12345!"})
    assert response.status_code == 200, response.text
    response = env.client.post("/auth/login", json={"username": "erika.lokal", "password": "Lokal-Pw-12345!"})
    assert response.status_code == 403


def test_without_oidc_local_login_is_unchanged(env, monkeypatch):
    monkeypatch.setattr(settings, "oidc_enabled", False, raising=False)
    response = env.client.post("/auth/login", json={"username": "erika.lokal", "password": "Lokal-Pw-12345!"})
    assert response.status_code == 200, response.text
    assert env.client.get("/auth/oidc/start").status_code == 503


# --- Startpflichten -----------------------------------------------------------

def test_startup_configuration_matrix(idp):
    base = dict(oidc_enabled=True, server_profile=True, oidc_issuer=ISSUER, oidc_client_id=CLIENT_ID,
                oidc_authorization_endpoint=AUTH_ENDPOINT, oidc_token_endpoint=TOKEN_ENDPOINT, oidc_jwks=idp.jwks,
                oidc_client_private_key="pem", oidc_client_key_id="k", oidc_clock_skew_seconds=30,
                oidc_tenant_id="t-a", oidc_group_claim="groups", oidc_group_role_map=json.dumps(GROUPS),
                oidc_accepted_acr=ACR, oidc_local_login="disabled", oidc_post_login_path="/", public_base_url=BASE_URL,
                session_idle_minutes=15)
    assert _oidc_problem(SimpleNamespace(**base)) is None
    # K-29 (idp.session_policy): der Leerlauf muss ausdruecklich gesetzt sein, nicht der Desktop-Standard.
    assert _oidc_problem(SimpleNamespace(**base, model_fields_set={"oidc_enabled", "session_idle_minutes"})) is None
    assert str(_oidc_problem(SimpleNamespace(**base, model_fields_set={"oidc_enabled"}))).startswith(
        "SESSION_POLICY_MISSING")
    cases = {
        "OIDC_REQUIRES_SERVER_PROFILE": {"server_profile": False},
        "OIDC_TRUST_UNCONFIGURED": {"oidc_issuer": ""},
        "EXTERNAL_MFA_ASSURANCE_INSUFFICIENT": {"oidc_accepted_acr": " , "},
        "EMERGENCY_ACCOUNT_POLICY_MISSING": {"oidc_local_login": ""},
        "SESSION_POLICY_MISSING": {"session_idle_minutes": 0},
    }
    for code, over in cases.items():
        assert str(_oidc_problem(SimpleNamespace(**{**base, **over}))).startswith(code), code
    for over in ({"oidc_token_endpoint": "http://idp.example/token"}, {"oidc_clock_skew_seconds": None},
                 {"oidc_group_role_map": json.dumps({"g": "super_admin"})},
                 {"oidc_group_role_map": json.dumps({"g": "client"})}, {"oidc_group_role_map": "{}"},
                 {"oidc_jwks": json.dumps({"keys": [{"kty": "oct", "k": "AAAA", "kid": "s"}]})},
                 {"oidc_post_login_path": "//angreifer.example/"}):
        assert str(_oidc_problem(SimpleNamespace(**{**base, **over}))).startswith("OIDC_TRUST_UNCONFIGURED"), over


# --- Oberflaeche: Firmen-Login-Knopf und Einloesen des Login-Codes -----------

def test_bootstrap_status_reports_enterprise_login(env, monkeypatch):
    status = env.client.get("/auth/bootstrap-status").json()
    assert status["enterprise_login"] is True and status["can_create_admin"] is False
    monkeypatch.setattr(settings, "oidc_enabled", False, raising=False)
    assert env.client.get("/auth/bootstrap-status").json()["enterprise_login"] is False


_UI_PRELUDE = r"""
var calls={replace:[],assign:[],posts:[],showLogin:[],hideLogin:0,initApp:0};
var currentUser=null,currentTenantDefaultPresentationMode=null,bootstrapStatusCache=null;
window.location={hash:HASH,pathname:'/app/',search:'',assign:function(u){calls.assign.push(u);},reload:function(){}};
var history={replaceState:function(a,b,u){calls.replace.push(u);window.location.hash='';}};
var API={token:null,refresh:null,
  get:function(p){if(p==='/auth/bootstrap-status')return Promise.resolve({setup_required:true,can_create_admin:false,enterprise_login:true});
    if(p==='/auth/oidc/start')return Promise.resolve({authorization_url:START_URL});return Promise.reject({status:404});},
  post:function(p,b){calls.posts.push([p,b]);if(EXCHANGE_FAILS)return Promise.reject({status:401});
    return Promise.resolve({access_token:'at',refresh_token:'rt',user:{id:'u-1',tenant_id:'t-a'}});},
  setToken:function(t){this.token=t;return Promise.resolve();},setRefreshToken:function(t){this.refresh=t;return Promise.resolve();}};
function showLogin(m){calls.showLogin.push(m||'');}
function hideLogin(){calls.hideLogin++;}
function initApp(){calls.initApp++;return Promise.resolve();}
"""


def _ui(hash_value, scenario, *, start_url="https://idp.institut.example/auth?x=1", exchange_fails=False):
    from tests.livetest_monolith_js import run_js
    from tests.monolith_source import FRONTEND_DIR

    prelude = (f"var HASH={json.dumps(hash_value)};var START_URL={json.dumps(start_url)};"
               f"var EXCHANGE_FAILS={'true' if exchange_fails else 'false'};" + _UI_PRELUDE
               + (FRONTEND_DIR / "session-boundary.js").read_text(encoding="utf-8"))
    return run_js((), scenario, prelude=prelude)


def test_ui_exchanges_fragment_code_and_clears_the_address_bar():
    out = _ui("#login_code=abc123", "return completeEnterpriseLoginFromFragment().then(function(r){"
              "return {r:r,posts:calls.posts,replace:calls.replace,token:API.token,hide:calls.hideLogin,"
              "init:calls.initApp,user:currentUser};});")
    assert out["r"] is True and out["posts"] == [["/auth/oidc/exchange", {"login_code": "abc123"}]]
    assert out["replace"] == ["/app/"] and out["token"] == "at" and out["hide"] == 1 and out["init"] == 1
    assert out["user"] == {"id": "u-1", "tenant_id": "t-a"}


def test_ui_shows_typed_error_and_ignores_other_fragments():
    out = _ui("#login_error=OIDC_GROUP_UNMAPPED", "return completeEnterpriseLoginFromFragment().then(function(r){"
              "return {r:r,shown:calls.showLogin,posts:calls.posts.length};});")
    assert out["r"] is True and out["posts"] == 0 and "keine Freigabe" in out["shown"][0]
    other = _ui("#sec-portfolio", "return completeEnterpriseLoginFromFragment().then(function(r){return r;});")
    assert other is False
    failed = _ui("#login_code=abgelaufen", "return completeEnterpriseLoginFromFragment().then(function(r){"
                 "return {r:r,shown:calls.showLogin,token:API.token};});", exchange_fails=True)
    assert failed["r"] is True and failed["token"] is None and "abgelaufen" in failed["shown"][0]


def test_ui_button_appears_only_with_enterprise_login_and_only_follows_https():
    out = _ui("", "return checkBootstrapStatus().then(function(){var row=document.getElementById('login-enterprise-row');"
              "return startEnterpriseLogin().then(function(){return {display:row.style.display,"
              "hint:document.getElementById('login-bootstrap-hint').style.display,assign:calls.assign};});});")
    assert out["display"] == "block" and out["hint"] == "none"
    assert out["assign"] == ["https://idp.institut.example/auth?x=1"]
    insecure = _ui("", "return startEnterpriseLogin().then(function(){return calls.assign;});",
                   start_url="http://angreifer.example/")
    assert insecure == []
