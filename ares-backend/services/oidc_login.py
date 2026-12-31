"""H-226 B3a (ADR-016 E4): Unternehmens-Login ueber OIDC (Authorization Code + PKCE).

Ablauf (Ares ist Relying Party des Identitaetsdienstes des Instituts):

1. ``start_login``: zufaelliger ``state`` (nur Hash gespeichert), ``nonce`` und
   PKCE-Verifier (S256); Weiterleitung zum Autorisierungsendpunkt.
2. ``complete_callback``: ``state`` genau einmal verbrauchen (atomar, alle
   Replikate), Code am Token-Endpunkt einloesen (Client-Authentisierung
   ``private_key_jwt``, Ares-Schluessel aus Secret-Mount), ID-Token pruefen:
   Verfahren und ``kid`` aus dem konfigurierten JWKS, ``iss``, ``aud``/``azp``,
   ``exp``/``iat``, ``nonce``, ``acr`` aus der freigegebenen Liste (AC-08).
   Rolle nur aus stabilen Gruppen-IDs (AC-04): keine Gruppe -> gesperrt,
   mehrere Rollen -> gesperrt. Konto nur ueber (Issuer, Subject), nie ueber
   E-Mail (AC-05); erste Anmeldung legt das Konto an (Passwort unbrauchbar).
   Ergebnis ist ein einmaliger Login-Code (nur Hash gespeichert, 60 s).
3. ``exchange_login_code``: der Browser tauscht den Code per POST gegen die
   normale Ares-Sitzung. Weder Autorisierungscode noch ID-Token erscheinen in
   einer Ares-URL, im Referrer oder im Log (AC-40); der Login-Code steht nur
   im URL-Fragment.

Jede Anmeldung steht in der Auditkette mit Issuer und Subject (AC-39).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
import uuid
from datetime import datetime, timezone
from urllib.parse import urlencode
from urllib.request import Request as UrlRequest
from urllib.request import urlopen

import jwt
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from sqlalchemy import update
from sqlalchemy.orm import Session

from config import (
    machine_jwk_algorithm,
    parse_machine_jwks,
    parse_oidc_accepted_acr,
    parse_oidc_group_role_map,
    settings,
)
from core.reason_codes import DomainError, ReasonCode
from models.identity import OidcLoginState, UserIdentity
from models.tenant import Tenant
from models.users import User
from services.audit import log
from services.auth import hash_password
from services.tenant_context import operator_bypass, set_tenant_context

STATE_TTL_SECONDS = 300
LOGIN_CODE_TTL_SECONDS = 60
TOKEN_REQUEST_TIMEOUT_SECONDS = 10
CLIENT_ASSERTION_TTL_SECONDS = 60
_CLIENT_ASSERTION_TYPE = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"


class OidcLoginError(DomainError):
    default_http_status = 401


def _now() -> float:
    return time.time()


def _iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _require_enabled() -> None:
    if not settings.oidc_enabled:
        raise OidcLoginError(ReasonCode.OIDC_TRUST_UNCONFIGURED,
                             "Das Unternehmens-Login ist in dieser Installation nicht eingerichtet.",
                             http_status=503)


def redirect_uri() -> str:
    return str(settings.public_base_url).rstrip("/") + "/auth/oidc/callback"


# --- 1. Start ------------------------------------------------------------------

def start_login(db: Session) -> str:
    _require_enabled()
    state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
    now = int(_now())
    db.add(OidcLoginState(state_hash=_sha256(state), nonce=nonce, code_verifier=verifier,
                          expires_at=now + STATE_TTL_SECONDS, consumed=0))
    db.commit()
    query = urlencode({
        "response_type": "code", "client_id": settings.oidc_client_id, "redirect_uri": redirect_uri(),
        "scope": "openid profile", "state": state, "nonce": nonce,
        "code_challenge": _b64url(hashlib.sha256(verifier.encode("ascii")).digest()),
        "code_challenge_method": "S256",
    })
    return f"{settings.oidc_authorization_endpoint}?{query}"


# --- 2. Rueckkehr vom Identitaetsdienst ---------------------------------------

def _consume_state(db: Session, state: str) -> OidcLoginState:
    now = int(_now())
    state_hash = _sha256(state or "")
    claimed = db.execute(
        update(OidcLoginState)
        .where(OidcLoginState.state_hash == state_hash, OidcLoginState.consumed == 0,
               OidcLoginState.expires_at >= now)
        .values(consumed=1)
    ).rowcount
    db.commit()
    if claimed != 1:
        raise OidcLoginError(ReasonCode.OIDC_STATE_INVALID, "Anmeldevorgang unbekannt, abgelaufen oder verbraucht.")
    return db.get(OidcLoginState, state_hash)


def _client_assertion() -> str:
    try:
        key = load_pem_private_key(settings.oidc_client_private_key.encode("utf-8"), password=None)
    except (ValueError, TypeError) as exc:
        raise OidcLoginError(ReasonCode.OIDC_TRUST_UNCONFIGURED, "Client-Schluessel ist nicht lesbar.",
                             http_status=503) from exc
    if isinstance(key, ec.EllipticCurvePrivateKey) and key.curve.name == "secp256r1":
        alg = "ES256"
    elif isinstance(key, rsa.RSAPrivateKey) and key.key_size >= 2048:
        alg = "PS256"
    else:
        raise OidcLoginError(ReasonCode.OIDC_TRUST_UNCONFIGURED, "Client-Schluessel: nur EC P-256 oder RSA >= 2048.",
                             http_status=503)
    now = int(_now())
    claims = {"iss": settings.oidc_client_id, "sub": settings.oidc_client_id, "aud": settings.oidc_token_endpoint,
              "jti": uuid.uuid4().hex, "iat": now, "exp": now + CLIENT_ASSERTION_TTL_SECONDS}
    return jwt.encode(claims, key, algorithm=alg, headers={"kid": settings.oidc_client_key_id})


def _post_token_request(url: str, form: dict[str, str]) -> dict:
    """Einziger Netzwerkaufruf (Egress-Kanal ``operator.identity_provider``)."""
    request = UrlRequest(url, data=urlencode(form).encode("ascii"), method="POST",
                         headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"})
    with urlopen(request, timeout=TOKEN_REQUEST_TIMEOUT_SECONDS) as response:  # noqa: S310 - https erzwungen
        return json.loads(response.read().decode("utf-8"))


def _redeem_code(code: str, verifier: str) -> str:
    form = {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri(),
            "client_id": settings.oidc_client_id, "code_verifier": verifier,
            "client_assertion_type": _CLIENT_ASSERTION_TYPE, "client_assertion": _client_assertion()}
    try:
        payload = _post_token_request(settings.oidc_token_endpoint, form)
    except (OSError, ValueError) as exc:
        raise OidcLoginError(ReasonCode.OIDC_PROVIDER_UNAVAILABLE, "Identitaetsdienst nicht erreichbar.",
                             http_status=503) from exc
    id_token = payload.get("id_token") if isinstance(payload, dict) else None
    if not isinstance(id_token, str) or not id_token:
        raise OidcLoginError(ReasonCode.OIDC_TOKEN_INVALID, "Antwort des Identitaetsdienstes ohne ID-Token.")
    return id_token


def verify_id_token(id_token: str, nonce: str) -> dict:
    bad = OidcLoginError(ReasonCode.OIDC_TOKEN_INVALID, "ID-Token ist ungueltig.")
    try:
        header = jwt.get_unverified_header(id_token)
    except jwt.PyJWTError as exc:
        raise bad from exc
    keys = parse_machine_jwks(settings.oidc_jwks)
    jwk = keys.get(header.get("kid")) if isinstance(header.get("kid"), str) else None
    alg = machine_jwk_algorithm(jwk) if jwk else None
    if alg is None or header.get("alg") != alg:
        raise bad
    try:
        claims = jwt.decode(id_token, jwt.PyJWK(jwk, alg).key, algorithms=[alg], audience=settings.oidc_client_id,
                            issuer=settings.oidc_issuer, leeway=int(settings.oidc_clock_skew_seconds or 0),
                            options={"require": ["iss", "aud", "exp", "iat", "sub", "nonce"]})
    except jwt.PyJWTError as exc:
        raise bad from exc
    if not hmac.compare_digest(str(claims.get("nonce")), nonce):
        raise bad
    audiences = claims["aud"] if isinstance(claims["aud"], list) else [claims["aud"]]
    if len(audiences) > 1 and claims.get("azp") != settings.oidc_client_id:
        raise bad
    if "azp" in claims and claims["azp"] != settings.oidc_client_id:
        raise bad
    if not isinstance(claims.get("sub"), str) or not claims["sub"]:
        raise bad
    if claims.get("acr") not in parse_oidc_accepted_acr(settings.oidc_accepted_acr):
        raise OidcLoginError(ReasonCode.EXTERNAL_MFA_ASSURANCE_INSUFFICIENT,
                             "Die Anmeldung erfuellt den verlangten Authentisierungskontext (MFA) nicht.",
                             http_status=403)
    return claims


def role_from_groups(claims: dict) -> str:
    groups = claims.get(settings.oidc_group_claim)
    if not isinstance(groups, list) or not all(isinstance(g, str) for g in groups):
        groups = []
    mapping = parse_oidc_group_role_map(settings.oidc_group_role_map)
    roles = {mapping[group] for group in groups if group in mapping}
    if not roles:
        raise OidcLoginError(ReasonCode.OIDC_GROUP_UNMAPPED, "Keine freigegebene Gruppe fuer Ares.", http_status=403)
    if len(roles) > 1:
        raise OidcLoginError(ReasonCode.OIDC_GROUP_AMBIGUOUS,
                             "Mehrere Ares-Rollen aus den Gruppen; die Gruppenabbildung ist nicht eindeutig.",
                             http_status=403)
    return roles.pop()


def _account_for(db: Session, claims: dict, role: str) -> User:
    issuer, subject, tenant_id = settings.oidc_issuer, claims["sub"], settings.oidc_tenant_id
    now = _iso_now()
    with operator_bypass(db):
        link = db.query(UserIdentity).filter(UserIdentity.issuer == issuer,
                                             UserIdentity.subject == subject).one_or_none()
        user = db.get(User, link.user_id) if link is not None else None
        tenant = db.get(Tenant, tenant_id)
    if tenant is None or not tenant.is_active or str(tenant.license_status or "").lower() == "suspended":
        raise OidcLoginError(ReasonCode.OIDC_ACCOUNT_BLOCKED, "Mandant ist nicht aktiv.", http_status=403)
    set_tenant_context(db, tenant_id)
    if link is None:
        user = User(id=str(uuid.uuid4()), tenant_id=tenant_id, username=f"idp-{_sha256(issuer + '|' + subject)[:20]}",
                    password_hash=hash_password(secrets.token_urlsafe(48)),
                    full_name=str(claims.get("name") or subject)[:200], email=None, role=role, is_active=1,
                    created_at=now, updated_at=now, must_change_password=0)
        db.add(user)
        db.flush()
        db.add(UserIdentity(id=str(uuid.uuid4()), user_id=user.id, tenant_id=tenant_id, issuer=issuer,
                            subject=subject, created_at=now, last_login_at=now))
        log(db, user_id=user.id, user_name=user.full_name, table_name="users", record_id=user.id,
            action="CREATE", field_name="identity_provider", new_value=f"{issuer}|{subject}|{role}",
            tenant_id=tenant_id)
        return user
    if user is None or user.deleted_at or not user.is_active or user.tenant_id != tenant_id \
            or getattr(user, "compromised_since", None):
        raise OidcLoginError(ReasonCode.OIDC_ACCOUNT_BLOCKED, "Konto ist gesperrt.", http_status=403)
    if user.role != role:
        log(db, user_id=user.id, user_name=user.full_name, table_name="users", record_id=user.id,
            action="UPDATE", field_name="role", old_value=user.role, new_value=role, tenant_id=tenant_id)
        user.role = role
        user.updated_at = now
    link.last_login_at = now
    return user


def complete_callback(db: Session, *, code: str, state: str) -> str:
    """Prueft alles und gibt einen einmaligen Login-Code zurueck (nur Hash gespeichert)."""
    _require_enabled()
    login = _consume_state(db, state)
    if not code:
        raise OidcLoginError(ReasonCode.OIDC_TOKEN_INVALID, "Kein Autorisierungscode.")
    claims = verify_id_token(_redeem_code(code, login.code_verifier), login.nonce)
    role = role_from_groups(claims)
    user = _account_for(db, claims, role)
    login_code = secrets.token_urlsafe(32)
    login.login_code_hash = _sha256(login_code)
    login.login_code_expires_at = int(_now()) + LOGIN_CODE_TTL_SECONDS
    login.user_id = user.id
    login.code_verifier = "-"  # nicht mehr benoetigt
    db.commit()
    return login_code


# --- 3. Einloesen des Login-Codes ---------------------------------------------

def exchange_login_code(db: Session, login_code: str, *, ip_address: str | None = None) -> User:
    _require_enabled()
    now = int(_now())
    code_hash = _sha256(login_code or "")
    with operator_bypass(db):
        login = db.query(OidcLoginState).filter(OidcLoginState.login_code_hash == code_hash).one_or_none()
        claimed = 0
        if login is not None:
            claimed = db.execute(
                update(OidcLoginState)
                .where(OidcLoginState.state_hash == login.state_hash, OidcLoginState.consumed == 1,
                       OidcLoginState.login_code_expires_at >= now)
                .values(consumed=2)
            ).rowcount
        user = db.get(User, login.user_id) if claimed == 1 else None
    db.commit()
    if user is None or user.deleted_at or not user.is_active:
        raise OidcLoginError(ReasonCode.OIDC_STATE_INVALID, "Login-Code unbekannt, abgelaufen oder verbraucht.")
    set_tenant_context(db, user.tenant_id)
    user.last_login_at = _iso_now()
    with operator_bypass(db):
        link = db.query(UserIdentity).filter(UserIdentity.user_id == user.id).first()
    log(db, user_id=user.id, user_name=user.full_name, table_name="users", record_id=user.id, action="LOGIN",
        field_name="identity_provider", new_value=f"{link.issuer}|{link.subject}" if link else None,
        ip_address=ip_address, tenant_id=user.tenant_id)
    db.commit()
    return user

