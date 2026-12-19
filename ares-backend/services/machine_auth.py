"""H-226 B4a (ADR-016 E3/E5/E17): Pruefung der Maschinenzugaenge.

Ares ist Resource Server. Der Autorisierungsserver des Instituts stellt
Access-Tokens im JWT-Profil (RFC 9068) per Client Credentials aus (Client-
Authentisierung ``private_key_jwt``, keine Refresh-Tokens); jedes Token ist per
DPoP (RFC 9449) an einen Schluessel des Clients gebunden (``cnf.jkt``).

Eine Anfrage wird nur angenommen, wenn alles zutrifft (sonst typisierter
Fehler, nie ein Ausweichen auf den Menschenpfad):

1. ``Authorization: DPoP <token>``; ``Bearer`` wird abgewiesen (AC-01).
2. Token: ``typ`` ``at+jwt``, asymmetrisches Verfahren passend zum Schluessel
   aus dem konfigurierten JWKS (Rotation: mehrere ``kid``), ``iss``/``aud``,
   ``exp``/``iat`` innerhalb der Institutsrichtlinie, ``jti``, ``client_id``,
   ``scope``, ``cnf.jkt``.
3. DPoP-Nachweis: genau ein ``DPoP``-Header, ``typ`` ``dpop+jwt``, oeffentlicher
   Schluessel, Signatur, ``htm``/``htu`` dieser Anfrage (``htu`` aus
   ``public_base_url``, nie aus Host-Headern), ``iat`` innerhalb der
   Uhrentoleranz, ``ath`` = Hash des Tokens, Fingerabdruck = ``cnf.jkt``.
4. Registrierung: ``client_id`` bekannt und aktiv, Token nicht vor der
   Widerrufsgrenze ausgestellt, optional DPoP-Schluessel angeheftet, alle
   Token-Scopes registriert; der Mandant kommt **nur** aus der Registrierung
   (AC-02), ein abweichender Mandanten-Claim sperrt; der Mandant ist aktiv.
5. Wiederholungsschutz: die ``jti`` des Nachweises wird datenbankweit (alle
   Replikate) einmalig verbraucht.

Danach ist die Sitzung an den Mandanten gebunden (RLS). Scopes beschreiben
Ressourcen und Aktionen; keiner erlaubt Freigaben, Signaturen oder das
Vier-Augen-Prinzip (ADR-016 E3, AC-03).
"""
from __future__ import annotations

import base64
import hashlib
import json
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
from typing import Callable
from urllib.parse import urlsplit

import jwt
from fastapi import Depends, Request
from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from config import MACHINE_TOKEN_ALGORITHMS, machine_jwk_algorithm, parse_machine_jwks, settings
from core.db_integrity import raise_if_check_violation
from core.reason_codes import DomainError, ReasonCode
from database import get_db
from models.machine_auth import MachineClient, MachineDpopProof, MachineRateWindow
from models.tenant import Tenant
from services.tenant_context import operator_bypass, set_tenant_context

# Ressourcen-/Aktions-Scopes (H-226 §5.3). Bewusst kein Scope fuer Freigabe,
# Signatur oder Vier-Augen-Entscheide.
MACHINE_SCOPES: frozenset[str] = frozenset({
    "clients:read",
    "clients:write",
    "holdings:import",
    "advice:read",
    "documents:read",
    "events:manage",
    # H-226 B3b: SCIM-Anlage/-Deaktivierung von Mitarbeitenden (keine Rollenvergabe).
    "identities:provision",
})

_ACCESS_TOKEN_TYPES = frozenset({"at+jwt", "application/at+jwt"})
_DPOP_TYPE = "dpop+jwt"
_TENANT_CLAIMS = ("tid", "tenant_id")
_ALGS = " ".join(MACHINE_TOKEN_ALGORITHMS)


class MachineAuthError(DomainError):
    """401/403 mit ``WWW-Authenticate: DPoP`` (RFC 9449 §7.1); nie Token-Inhalte."""

    default_http_status = 401

    def __init__(self, code: ReasonCode, message: str, *, http_status: int | None = None,
                 error: str = "invalid_token") -> None:
        super().__init__(code, message, http_status=http_status,
                         headers={"WWW-Authenticate": f'DPoP error="{error}", algs="{_ALGS}"'})


@dataclass(frozen=True)
class MachinePrincipal:
    """Machine Principal: unterscheidbar von jedem Benutzer (kein ``User``)."""

    client_id: str
    tenant_id: str
    scopes: frozenset[str]
    token_id: str
    kind: str = "machine"

    @property
    def audit_actor(self) -> str:
        return f"machine:{self.client_id}"


def _now() -> float:
    return time.time()


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def jwk_thumbprint(jwk: dict) -> str:
    """RFC 7638: SHA-256 ueber die Pflichtfelder in lexikografischer Ordnung."""
    members = {"EC": ("crv", "kty", "x", "y"), "RSA": ("e", "kty", "n"), "OKP": ("crv", "kty", "x")}
    names = members.get(jwk.get("kty"))
    if names is None or any(not isinstance(jwk.get(name), str) for name in names):
        raise ValueError("unsupported jwk")
    # RFC 7638 §3.2: Mitglieder lexikografisch (``names`` ist bereits sortiert),
    # ohne Leerzeichen; Werte als JSON-Strings.
    canonical = "{" + ",".join(f"{json.dumps(name)}:{json.dumps(jwk[name])}" for name in names) + "}"
    return _b64url(hashlib.sha256(canonical.encode("utf-8")).digest())


def _invalid(message: str) -> MachineAuthError:
    return MachineAuthError(ReasonCode.MACHINE_TOKEN_INVALID, message)


def _policy() -> tuple[int, int]:
    lifetime, skew = settings.machine_token_max_lifetime_seconds, settings.machine_clock_skew_seconds
    if lifetime is None or skew is None:
        raise MachineAuthError(ReasonCode.MACHINE_TOKEN_POLICY_MISSING,
                               "Die Token-Richtlinie des Instituts fehlt.", http_status=503)
    return int(lifetime), int(skew)


@lru_cache(maxsize=8)
def _jwks(raw: str) -> dict[str, tuple[str, object]]:
    return {kid: (machine_jwk_algorithm(jwk), jwt.PyJWK(jwk, machine_jwk_algorithm(jwk)).key)
            for kid, jwk in parse_machine_jwks(raw).items()}


def _issuer_keys() -> dict[str, tuple[str, object]]:
    try:
        return _jwks(settings.machine_token_jwks)
    except (ValueError, jwt.PyJWTError) as exc:
        raise MachineAuthError(ReasonCode.MACHINE_ISSUER_CONFIG_INVALID,
                               "Die Schluessel des Autorisierungsservers sind nicht nutzbar.",
                               http_status=503) from exc


def expected_htu(path: str) -> str:
    """``htu`` aus der vertrauenswuerdigen Basis-URL (nie aus Host-Headern)."""
    base = urlsplit(str(settings.public_base_url or "").rstrip("/"))
    port = base.port
    netloc = (base.hostname or "").lower()
    if port and port != 443:
        netloc = f"{netloc}:{port}"
    return f"https://{netloc}{base.path}{path}"


def _normalized_htu(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme.lower() != "https" or not parts.hostname:
        return None
    netloc = parts.hostname.lower()
    if port and port != 443:
        netloc = f"{netloc}:{port}"
    return f"https://{netloc}{parts.path}"


def _split_authorization(request: Request) -> str:
    values = request.headers.getlist("authorization")
    if len(values) != 1:
        raise _invalid("Genau ein Authorization-Header mit DPoP-Token erforderlich.")
    scheme, _, token = values[0].strip().partition(" ")
    if scheme.lower() == "bearer":
        raise MachineAuthError(ReasonCode.MACHINE_TOKEN_NOT_SENDER_BOUND,
                               "Maschinenzugang nur mit sendergebundenem Token (DPoP), nie als Bearer.")
    if scheme.lower() != "dpop" or not token.strip():
        raise _invalid("Authorization-Schema DPoP erwartet.")
    return token.strip()


def _verify_access_token(token: str, lifetime: int, skew: int) -> dict:
    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError as exc:
        raise _invalid("Token ist nicht lesbar.") from exc
    if str(header.get("typ", "")).lower() not in _ACCESS_TOKEN_TYPES:
        raise _invalid("Token ist kein Access-Token (typ at+jwt).")
    keys = _issuer_keys()
    entry = keys.get(header.get("kid")) if isinstance(header.get("kid"), str) else None
    if entry is None or header.get("alg") != entry[0]:
        raise _invalid("Token-Schluessel oder -Verfahren ist nicht zugelassen.")
    try:
        claims = jwt.decode(
            token, entry[1], algorithms=[entry[0]],
            audience=settings.machine_token_audience, issuer=settings.machine_token_issuer,
            leeway=skew,
            options={"require": ["iss", "aud", "exp", "iat", "jti", "client_id", "scope"]},
        )
    except jwt.PyJWTError as exc:
        raise _invalid("Token ist ungueltig oder abgelaufen.") from exc
    exp, iat = claims.get("exp"), claims.get("iat")
    if not isinstance(exp, int) or not isinstance(iat, int) or exp - iat > lifetime or exp <= iat:
        raise _invalid("Token-Laufzeit verletzt die Richtlinie des Instituts.")
    if not isinstance(claims.get("client_id"), str) or not isinstance(claims.get("scope"), str):
        raise _invalid("client_id und scope sind Pflicht.")
    cnf = claims.get("cnf")
    if not isinstance(cnf, dict) or not isinstance(cnf.get("jkt"), str) or not cnf["jkt"]:
        raise MachineAuthError(ReasonCode.MACHINE_TOKEN_NOT_SENDER_BOUND,
                               "Token ist nicht an einen DPoP-Schluessel gebunden (cnf.jkt).")
    return claims


def _verify_dpop_proof(request: Request, token: str, jkt: str, skew: int) -> tuple[str, int]:
    values = request.headers.getlist("dpop")
    if len(values) != 1:
        raise MachineAuthError(ReasonCode.MACHINE_DPOP_PROOF_INVALID, "Genau ein DPoP-Nachweis erforderlich.")
    proof = values[0].strip()
    bad = MachineAuthError(ReasonCode.MACHINE_DPOP_PROOF_INVALID, "DPoP-Nachweis ist ungueltig.")
    try:
        header = jwt.get_unverified_header(proof)
    except jwt.PyJWTError as exc:
        raise bad from exc
    jwk = header.get("jwk")
    if str(header.get("typ", "")).lower() != _DPOP_TYPE or not isinstance(jwk, dict):
        raise bad
    alg = machine_jwk_algorithm(jwk)
    if alg is None or header.get("alg") != alg or {"d", "p", "q", "dp", "dq", "qi", "k"} & set(jwk):
        raise bad
    try:
        key = jwt.PyJWK(jwk, alg).key
        claims = jwt.decode(proof, key, algorithms=[alg],
                            options={"require": ["iat", "jti", "htm", "htu", "ath"], "verify_aud": False,
                                     "verify_iat": False})
        thumbprint = jwk_thumbprint(jwk)
    except (jwt.PyJWTError, ValueError, TypeError) as exc:
        raise bad from exc
    iat, jti = claims.get("iat"), claims.get("jti")
    if not isinstance(iat, int) or abs(_now() - iat) > skew or not isinstance(jti, str) or not jti:
        raise bad
    if claims.get("htm") != request.method or _normalized_htu(claims.get("htu")) != expected_htu(request.url.path):
        raise bad
    if claims.get("ath") != _b64url(hashlib.sha256(token.encode("ascii")).digest()):
        raise bad
    if thumbprint != jkt:
        raise MachineAuthError(ReasonCode.MACHINE_TOKEN_NOT_SENDER_BOUND,
                               "DPoP-Schluessel passt nicht zur Bindung des Tokens.")
    return hashlib.sha256(f"{thumbprint}|{jti}".encode("utf-8")).hexdigest(), iat


def _registered_client(db: Session, claims: dict, jkt: str) -> MachineClient:
    with operator_bypass(db):
        registration = db.query(MachineClient).filter(MachineClient.client_id == claims["client_id"]).one_or_none()
        tenant = db.get(Tenant, registration.tenant_id) if registration is not None else None
    if registration is None:
        raise MachineAuthError(ReasonCode.MACHINE_CLIENT_UNKNOWN, "Client ist nicht registriert.")
    if registration.status != "active":
        raise MachineAuthError(ReasonCode.MACHINE_CLIENT_INACTIVE, "Client ist gesperrt oder widerrufen.")
    if claims["iat"] < int(registration.tokens_valid_after or 0):
        raise MachineAuthError(ReasonCode.MACHINE_TOKEN_REVOKED, "Token wurde vor dem Widerruf ausgestellt.")
    pins = json.loads(registration.dpop_jkt_pins) if registration.dpop_jkt_pins else None
    if pins is not None and jkt not in pins:
        raise MachineAuthError(ReasonCode.MACHINE_TOKEN_NOT_SENDER_BOUND,
                               "DPoP-Schluessel ist fuer diesen Client nicht zugelassen.")
    for claim in _TENANT_CLAIMS:
        if claim in claims and claims[claim] != registration.tenant_id:
            raise MachineAuthError(ReasonCode.MACHINE_TENANT_MISMATCH,
                                   "Mandanten-Claim weicht von der Registrierung ab.")
    if tenant is None or not tenant.is_active or str(tenant.license_status or "").lower() == "suspended":
        raise MachineAuthError(ReasonCode.MACHINE_TENANT_BLOCKED, "Mandant ist nicht aktiv.", http_status=403)
    return registration


RATE_WINDOW_SECONDS = 60
# Laengstes Zaehlfenster in machine_rate_windows (SCIM-Deaktivierungen je Stunde).
MAX_COUNTER_WINDOW_SECONDS = 3600


def _rate_limits() -> tuple[int, int]:
    per_route = settings.machine_rate_limit_client_route_per_minute
    per_tenant = settings.machine_rate_limit_tenant_per_minute
    if per_route is None or per_tenant is None:
        raise MachineAuthError(ReasonCode.RATE_LIMIT_POLICY_MISSING,
                               "Die Grenzwerte des Instituts fehlen (machine.rate_limits).", http_status=503)
    return int(per_route), int(per_tenant)


def count_window_hit(db: Session, bucket: str, window: int) -> int:
    """Atomares Hochzaehlen (Upsert) -- gemeinsam fuer alle Replikate."""
    insert = pg_insert if _is_postgres(db) else sqlite_insert
    statement = insert(MachineRateWindow).values(bucket=bucket, window_start=window, hits=1)
    statement = statement.on_conflict_do_update(
        index_elements=["bucket", "window_start"], set_={"hits": MachineRateWindow.hits + 1},
    ).returning(MachineRateWindow.hits)
    return int(db.execute(statement).scalar_one())


def _is_postgres(db: Session) -> bool:
    return str(db.get_bind().dialect.name).startswith("postgresql")


def _consume_proof_and_count(db: Session, proof_hash: str, iat: int, skew: int, *, registration: MachineClient,
                             route: str) -> None:
    """Einmalverbrauch des Nachweises (Primaerschluessel) und Rate-Limit je
    Client+Route und je Mandant (AC-28) in einer Transaktion ueber alle
    Replikate; Abgelaufenes wird entfernt. Ueberschreitung -> 429 mit
    Retry-After bis zum naechsten Fenster."""
    per_route, per_tenant = _rate_limits()
    now = int(_now())
    window = now - now % RATE_WINDOW_SECONDS
    try:
        db.execute(delete(MachineDpopProof).where(MachineDpopProof.expires_at < now))
        # Aufraeumen nur jenseits des laengsten Fensters (auch Stundenzaehler, z. B. SCIM).
        db.execute(delete(MachineRateWindow).where(MachineRateWindow.window_start < now - 2 * MAX_COUNTER_WINDOW_SECONDS))
        db.add(MachineDpopProof(jti_hash=proof_hash, expires_at=iat + skew + 1))
        db.flush()
        route_hits = count_window_hit(db, f"c:{registration.client_id}:{route}", window)
        tenant_hits = count_window_hit(db, f"t:{registration.tenant_id}", window)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise_if_check_violation(exc)
        raise MachineAuthError(ReasonCode.MACHINE_DPOP_REPLAY, "DPoP-Nachweis wurde bereits verwendet.") from exc
    if route_hits > per_route or tenant_hits > per_tenant:
        error = MachineAuthError(ReasonCode.MACHINE_RATE_LIMITED, "Grenzwert ueberschritten; spaeter erneut versuchen.",
                                 http_status=429)
        error.headers["Retry-After"] = str(window + RATE_WINDOW_SECONDS - now)
        raise error


def authenticate_machine(request: Request, db: Session) -> MachinePrincipal:
    if not settings.machine_access:
        raise MachineAuthError(ReasonCode.MACHINE_ACCESS_DISABLED,
                               "Maschinenzugaenge sind in dieser Installation nicht aktiviert.", http_status=503)
    lifetime, skew = _policy()
    token = _split_authorization(request)
    claims = _verify_access_token(token, lifetime, skew)
    jkt = claims["cnf"]["jkt"]
    proof_hash, proof_iat = _verify_dpop_proof(request, token, jkt, skew)
    registration = _registered_client(db, claims, jkt)
    scopes = frozenset(claims["scope"].split())
    allowed = frozenset(json.loads(registration.scopes)) & MACHINE_SCOPES
    if not scopes or not scopes <= allowed:
        raise MachineAuthError(ReasonCode.MACHINE_SCOPE_NOT_ALLOWED,
                               "Token enthaelt Scopes ausserhalb der Registrierung.", http_status=403,
                               error="insufficient_scope")
    route = str(getattr(request.scope.get("route"), "path", "") or request.url.path)
    _consume_proof_and_count(db, proof_hash, proof_iat, skew, registration=registration, route=route)
    set_tenant_context(db, registration.tenant_id)
    return MachinePrincipal(client_id=registration.client_id, tenant_id=registration.tenant_id,
                            scopes=scopes, token_id=str(claims["jti"]))


def machine_principal(request: Request, db: Session = Depends(get_db)) -> MachinePrincipal:
    """FastAPI-Abhaengigkeit fuer ``/api/v1``: nur Machine Principals."""
    return authenticate_machine(request, db)


def require_machine_scope(scope: str) -> Callable[..., MachinePrincipal]:
    if scope not in MACHINE_SCOPES:
        raise ValueError(f"unbekannter Scope {scope!r}")

    def _dependency(principal: MachinePrincipal = Depends(machine_principal)) -> MachinePrincipal:
        if scope not in principal.scopes:
            raise MachineAuthError(ReasonCode.MACHINE_SCOPE_MISSING, f"Scope {scope} fehlt.",
                                   http_status=403, error="insufficient_scope")
        return principal

    return _dependency


# --- Registrierung (Betrieb, ausserhalb der HTTP-API) -------------------------

def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def machine_scopes(scopes) -> list[str]:
    """Bereinigte, sortierte Scopes oder ``MACHINE_SCOPE_NOT_ALLOWED``."""
    return _clean_scopes(scopes)


def _clean_scopes(scopes) -> list[str]:
    cleaned = sorted({str(scope).strip() for scope in scopes if str(scope).strip()})
    unknown = [scope for scope in cleaned if scope not in MACHINE_SCOPES]
    if not cleaned or unknown:
        raise DomainError(ReasonCode.MACHINE_SCOPE_NOT_ALLOWED,
                          f"Unbekannte oder fehlende Scopes: {', '.join(unknown) or '-'}", http_status=422)
    return cleaned


def register_machine_client(db: Session, *, tenant_id: str, client_id: str, display_name: str, scopes,
                            requested_by: str, approved_by: str, dpop_jkt_pins=None) -> MachineClient:
    """Neuer Integrationsclient. Aufruf nur als Wirkung eines freigegebenen
    Vier-Augen-Antrags (``machine_client_register``, services/dual_control):
    ``requested_by``/``approved_by`` sind die Benutzer-IDs der beiden
    angemeldeten Personen."""
    if not str(client_id or "").strip() or not str(display_name or "").strip():
        raise DomainError(ReasonCode.MACHINE_CLIENT_UNKNOWN, "client_id und Anzeigename sind Pflicht.",
                          http_status=422)
    pins = None if dpop_jkt_pins is None else sorted({str(pin) for pin in dpop_jkt_pins if str(pin)})
    now = _utc_now()
    registration = MachineClient(
        id=str(uuid.uuid4()), tenant_id=tenant_id, client_id=client_id.strip(), display_name=display_name.strip(),
        scopes=json.dumps(_clean_scopes(scopes)), status="active", tokens_valid_after=0,
        dpop_jkt_pins=json.dumps(pins) if pins is not None else None,
        requested_by=requested_by, approved_by=approved_by, created_at=now, updated_at=now,
    )
    db.add(registration)
    db.flush()
    return registration


def set_machine_client_status(db: Session, registration: MachineClient, status: str) -> None:
    """Sperren/Widerrufen; jeder Statuswechsel macht bisherige Tokens ungueltig."""
    if status not in ("active", "suspended", "revoked"):
        raise ValueError(status)
    registration.status = status
    registration.tokens_valid_after = max(int(registration.tokens_valid_after or 0), int(_now()) + 1)
    registration.updated_at = _utc_now()
    db.flush()
