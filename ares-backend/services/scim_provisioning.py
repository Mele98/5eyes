"""H-226 B3b (ADR-016 E4): SCIM 2.0 (RFC 7643/7644), veroeffentlichter Teilumfang.

Der Verzeichnisdienst des Instituts ruft als Machine Principal (Scope
``identities:provision``, DPoP, Mandant aus der Registrierung) auf. Umfang:

* ``Users``: Anlage (``userName``, ``externalId`` = Subject beim
  Identitaetsdienst, ``name``/``displayName``, ``active``), Lesen, Liste mit
  Filter ``userName eq`` / ``externalId eq``, Deaktivieren per PATCH
  ``active=false`` oder DELETE (keine physische Loeschung).
* Keine Rollen, keine Gruppen, kein Passwort: die Rolle kommt ausschliesslich
  aus der freigegebenen Gruppenabbildung bei der Anmeldung (AC-42/AC-43).
  Andere Attribute aendern -> ``mutability``-Fehler, nichts geschrieben.
* Konto ist ueber (Issuer, ``externalId``) verknuepft -- dieselbe Verknuepfung,
  die das Unternehmens-Login nutzt. Ein neues Konto erhaelt bis zur ersten
  Anmeldung keine Rechte (``is_active`` ja, Rolle erst aus der Anmeldung;
  vorher ``readonly`` als Platzhalter ohne Anmeldeweg).
* Deaktivieren sperrt sofort: ``is_active=0``, alle Access-Tokens
  (``token_revoked_before``) und Refresh-Familien widerrufen (AC-07).
* Schutz vor Massen-Deprovisionierung (AC-44): Deaktivierungen je Mandant und
  Stunde sind auf den Institutswert begrenzt, gezaehlt ueber alle Replikate;
  Ueberschreitung -> nichts geaendert, 429.
* Jede Aenderung steht in der Auditkette mit ``machine:<client_id>`` als
  Akteur (AC-45). Nur der eigene Mandant ist sichtbar (AC-46).
"""
from __future__ import annotations

import time
import uuid
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from config import settings
from core.reason_codes import DomainError, ReasonCode
from models.identity import UserIdentity
from models.users import User
from services.audit import log
from services.auth import hash_password
from services.machine_auth import MachinePrincipal, count_window_hit
from services.refresh_tokens import revoke_all_for_user

USER_SCHEMA = "urn:ietf:params:scim:schemas:core:2.0:User"
LIST_SCHEMA = "urn:ietf:params:scim:api:messages:2.0:ListResponse"
PATCH_SCHEMA = "urn:ietf:params:scim:api:messages:2.0:PatchOp"
ERROR_SCHEMA = "urn:ietf:params:scim:api:messages:2.0:Error"
BULK_WINDOW_SECONDS = 3600
PLACEHOLDER_ROLE = "readonly"
_ALLOWED_CREATE = {"schemas", "userName", "externalId", "name", "displayName", "active", "emails"}


class ScimError(DomainError):
    """RFC 7644 §3.12: Status, ``scimType`` und ``detail``; Reason-Code bleibt erhalten."""

    default_http_status = 400

    def __init__(self, code: ReasonCode, detail: str, *, status: int = 400, scim_type: str | None = None):
        super().__init__(code, detail, http_status=status)
        self.scim_type = scim_type

    def body(self) -> dict:
        out = {"schemas": [ERROR_SCHEMA], "status": str(self.http_status), "detail": self.message,
               "reason_code": self.reason_code}
        if self.scim_type:
            out["scimType"] = self.scim_type
        return out


def _now() -> float:
    return time.time()


def _iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _actor(principal: MachinePrincipal) -> dict:
    return {"user_id": principal.audit_actor, "user_name": principal.audit_actor}


def require_scim_tenant(principal: MachinePrincipal) -> None:
    if not settings.scim_enabled:
        raise ScimError(ReasonCode.SCIM_DISABLED, "SCIM ist nicht aktiviert.", status=503)
    if principal.tenant_id != settings.oidc_tenant_id:
        raise ScimError(ReasonCode.SCIM_TENANT_MISMATCH,
                        "Der Verzeichnisdienst ist nicht an den Mandanten des Unternehmens-Logins gebunden.",
                        status=403)


def _link_for(db: Session, user_id: str) -> UserIdentity | None:
    return db.query(UserIdentity).filter(UserIdentity.user_id == user_id,
                                         UserIdentity.issuer == settings.oidc_issuer).one_or_none()


def to_resource(db: Session, user: User) -> dict:
    link = _link_for(db, user.id)
    return {
        "schemas": [USER_SCHEMA], "id": user.id, "userName": user.username,
        "externalId": link.subject if link else None, "displayName": user.full_name,
        "active": bool(user.is_active),
        "meta": {"resourceType": "User", "created": user.created_at, "lastModified": user.updated_at,
                 "location": f"/scim/v2/Users/{user.id}"},
    }


def _tenant_user(db: Session, principal: MachinePrincipal, user_id: str) -> User:
    user = db.query(User).filter(User.id == user_id, User.tenant_id == principal.tenant_id,
                                 User.deleted_at.is_(None)).one_or_none()
    if user is None or user.role == "super_admin":
        raise ScimError(ReasonCode.SCIM_USER_NOT_FOUND, "Benutzer nicht gefunden.", status=404)
    return user


def get_user(db: Session, principal: MachinePrincipal, user_id: str) -> dict:
    require_scim_tenant(principal)
    return to_resource(db, _tenant_user(db, principal, user_id))


def list_users(db: Session, principal: MachinePrincipal, filter_expr: str | None) -> dict:
    require_scim_tenant(principal)
    query = db.query(User).filter(User.tenant_id == principal.tenant_id, User.deleted_at.is_(None),
                                  User.role != "super_admin")
    if filter_expr:
        attribute, op, value = (filter_expr.strip().split(" ", 2) + ["", ""])[:3]
        value = value.strip().strip('"')
        if op.lower() != "eq" or attribute not in ("userName", "externalId") or not value:
            raise ScimError(ReasonCode.SCIM_FILTER_UNSUPPORTED,
                            "Unterstuetzt: userName eq \"…\" oder externalId eq \"…\".", scim_type="invalidFilter")
        if attribute == "userName":
            query = query.filter(User.username == value)
        else:
            query = query.join(UserIdentity, UserIdentity.user_id == User.id).filter(
                UserIdentity.issuer == settings.oidc_issuer, UserIdentity.subject == value)
    users = query.order_by(User.username).all()
    return {"schemas": [LIST_SCHEMA], "totalResults": len(users), "startIndex": 1, "itemsPerPage": len(users),
            "Resources": [to_resource(db, user) for user in users]}


def create_user(db: Session, principal: MachinePrincipal, body: dict) -> dict:
    require_scim_tenant(principal)
    unknown = sorted(set(body) - _ALLOWED_CREATE)
    if unknown:
        raise ScimError(ReasonCode.SCIM_ATTRIBUTE_NOT_ALLOWED,
                        f"Nicht ueber SCIM setzbar: {', '.join(unknown)} (Rollen kommen aus der Anmeldung).",
                        scim_type="mutability")
    user_name, subject = str(body.get("userName") or "").strip(), str(body.get("externalId") or "").strip()
    if not user_name or not subject:
        raise ScimError(ReasonCode.SCIM_ATTRIBUTE_NOT_ALLOWED, "userName und externalId sind Pflicht.",
                        scim_type="invalidValue")
    existing = db.query(UserIdentity).filter(UserIdentity.issuer == settings.oidc_issuer,
                                             UserIdentity.subject == subject).one_or_none()
    if existing is not None or db.query(User).filter(User.username == user_name).first() is not None:
        raise ScimError(ReasonCode.SCIM_USER_EXISTS, "Benutzer existiert bereits.", status=409,
                        scim_type="uniqueness")
    name = body.get("name") if isinstance(body.get("name"), dict) else {}
    display = str(body.get("displayName") or name.get("formatted") or user_name)[:200]
    now = _iso_now()
    user = User(id=str(uuid.uuid4()), tenant_id=principal.tenant_id, username=user_name,
                password_hash=hash_password(uuid.uuid4().hex + uuid.uuid4().hex), full_name=display, email=None,
                role=PLACEHOLDER_ROLE, is_active=1 if body.get("active", True) is not False else 0,
                created_at=now, updated_at=now, must_change_password=0)
    db.add(user)
    db.flush()
    db.add(UserIdentity(id=str(uuid.uuid4()), user_id=user.id, tenant_id=principal.tenant_id,
                        issuer=settings.oidc_issuer, subject=subject, created_at=now))
    log(db, **_actor(principal), table_name="users", record_id=user.id, action="CREATE",
        field_name="scim", new_value=f"{settings.oidc_issuer}|{subject}", tenant_id=principal.tenant_id)
    db.commit()
    return to_resource(db, user)


def _deactivate(db: Session, principal: MachinePrincipal, user: User) -> None:
    if not user.is_active:
        return
    limit = int(settings.scim_max_deactivations_per_hour or 0)
    if limit < 1:
        raise ScimError(ReasonCode.SCIM_BULK_POLICY_MISSING, "Schwelle fuer Deaktivierungen fehlt.", status=503)
    now = int(_now())
    window = now - now % BULK_WINDOW_SECONDS
    if count_window_hit(db, f"scim-deactivate:{principal.tenant_id}", window) > limit:
        db.rollback()  # weder gezaehlt noch geaendert
        raise ScimError(ReasonCode.SCIM_BULK_LIMIT_REACHED,
                        "Schwelle fuer Deaktivierungen je Stunde erreicht; Freigabe durch das Institut noetig.",
                        status=429)
    stamp = _iso_now()
    user.is_active = 0
    user.token_revoked_before = stamp
    user.updated_at = stamp
    revoke_all_for_user(db, user.id)
    log(db, **_actor(principal), table_name="users", record_id=user.id, action="UPDATE", field_name="is_active",
        old_value="1", new_value="0", tenant_id=principal.tenant_id)


def patch_user(db: Session, principal: MachinePrincipal, user_id: str, body: dict) -> dict:
    require_scim_tenant(principal)
    user = _tenant_user(db, principal, user_id)
    operations = body.get("Operations") if isinstance(body, dict) else None
    if PATCH_SCHEMA not in (body.get("schemas") or []) or not isinstance(operations, list) or not operations:
        raise ScimError(ReasonCode.SCIM_ATTRIBUTE_NOT_ALLOWED, "PatchOp erwartet.", scim_type="invalidSyntax")
    target_active = None
    for operation in operations:
        op = str(operation.get("op", "")).lower()
        path, value = operation.get("path"), operation.get("value")
        if op == "replace" and path is None and isinstance(value, dict) and set(value) == {"active"}:
            path, value = "active", value["active"]
        if op != "replace" or path != "active" or not isinstance(value, bool):
            raise ScimError(ReasonCode.SCIM_ATTRIBUTE_NOT_ALLOWED,
                            "Nur 'active' ist ueber SCIM aenderbar.", scim_type="mutability")
        target_active = value
    if target_active is False:
        _deactivate(db, principal, user)
    elif target_active is True and not user.is_active:
        user.is_active = 1
        user.updated_at = _iso_now()
        log(db, **_actor(principal), table_name="users", record_id=user.id, action="UPDATE",
            field_name="is_active", old_value="0", new_value="1", tenant_id=principal.tenant_id)
    db.commit()
    return to_resource(db, user)


def delete_user(db: Session, principal: MachinePrincipal, user_id: str) -> None:
    """DELETE deaktiviert nur (Aufbewahrung/Auditkette); keine physische Loeschung."""
    require_scim_tenant(principal)
    _deactivate(db, principal, _tenant_user(db, principal, user_id))
    db.commit()


def service_provider_config() -> dict:
    return {
        "schemas": ["urn:ietf:params:scim:schemas:core:2.0:ServiceProviderConfig"],
        "patch": {"supported": True}, "bulk": {"supported": False, "maxOperations": 0, "maxPayloadSize": 0},
        "filter": {"supported": True, "maxResults": 1000}, "changePassword": {"supported": False},
        "sort": {"supported": False}, "etag": {"supported": False},
        "authenticationSchemes": [{"type": "oauth2", "name": "OAuth 2.0 mit DPoP",
                                   "description": "Machine Principal mit Scope identities:provision"}],
        "x-ares-supported": {"resources": ["User"], "attributes": sorted(_ALLOWED_CREATE),
                             "mutable": ["active"], "filters": ["userName eq", "externalId eq"]},
    }
