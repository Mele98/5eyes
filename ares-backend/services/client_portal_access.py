"""K-27: Kundenportal-Zugang -- der Kunde setzt sein Passwort selbst.

Befund (Kaeuferpruefung H-282): der Berater waehlte das Passwort des
Kundenportals und haette sich damit als Kunde anmelden und signieren koennen.

Regel ab jetzt:
  * Kein Mitarbeitender setzt oder kennt ein Kundenpasswort. Ein Portalzugang
    entsteht OHNE nutzbares Passwort; ausgegeben wird ein einmaliger, kurz
    gueltiger Aktivierungslink (nur der SHA-256 des Tokens liegt in der DB --
    dieselben Spalten und derselbe Annahmeweg wie die Mitarbeiter-Einladung,
    ``POST /auth/invite/accept``).
  * Ist ein Mailkanal eingerichtet und die Mail wirklich versendet, sieht der
    Berater den Link nie (``link_delivery = "nur_email"``).
  * Bis zur Aktivierung -- und fuer Altkonten mit vom Berater gesetztem
    Passwort -- ist das Konto gesperrt (``services.auth.client_credential_block``).
  * Jede Portalsignatur haelt die Herkunft der Zugangsdaten als Nachweis fest
    (``services.auth.client_signer_credential_evidence``).
"""
from __future__ import annotations

import hashlib
import json
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy.orm import Session

from config import settings
from core.reason_codes import DomainError
from models.client_login import ClientLogin
from models.users import User
from services.audit import log
from services.auth import (
    CLIENT_ACTIVATION_AUDIT_ACTION,
    CLIENT_ACTIVATION_AUDIT_FIELD,
    _effective_strict_tenant_isolation,
    hash_password,
)
from services.mailer import mail_configured, send_client_activation_email
from services.refresh_tokens import revoke_all_for_user

# Kurzlebig: der Link gilt 72 Stunden (Mitarbeiter-Einladung: 7 Tage).
CLIENT_ACTIVATION_TTL_HOURS = 72
ACTIVATION_AUDIT_ACTION = CLIENT_ACTIVATION_AUDIT_ACTION
ACTIVATION_AUDIT_FIELD = CLIENT_ACTIVATION_AUDIT_FIELD
DELIVERY_EMAIL_ONLY = "nur_email"
DELIVERY_DISPLAY = "anzeige"

PASSWORD_FIELD_REFUSED_MESSAGE = (
    "Ein Passwort darf hier nicht mitgegeben werden: die Kundin oder der Kunde "
    "setzt das Passwort selbst über den einmaligen Aktivierungslink."
)
# Felder, mit denen ein Mitarbeitender ein Kundenpasswort setzen wollte.
REFUSED_BODY_FIELDS = frozenset({
    "password", "new_password", "initial_password", "password_hash", "passwort",
})


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def hash_activation_token(token: str) -> str:
    """SHA-256-Hex -- identisch zur Mitarbeiter-Einladung (``users.invite_token_hash``)."""
    return hashlib.sha256(str(token).encode("utf-8")).hexdigest()


def refuse_password_fields(body: dict) -> None:
    """422, sobald der Aufrufer ein Passwortfeld mitschickt (auch leer)."""
    if REFUSED_BODY_FIELDS & {str(key).strip().lower() for key in (body or {})}:
        raise DomainError(
            "CLIENT_PASSWORD_NOT_SETTABLE_BY_STAFF", PASSWORD_FIELD_REFUSED_MESSAGE, http_status=422,
        )


def activation_link(request, token: str) -> str | None:
    """Link aus der vertrauenswuerdigen Origin (gleiche Regel wie Einladung und
    Passwort-Reset): ``public_base_url`` hat Vorrang; ist das Backend extern
    erreichbar und keine vertrauenswuerdige Origin gesetzt -> kein Link."""
    trusted = str(getattr(settings, "public_base_url", None) or "").strip().rstrip("/")
    if not trusted:
        if bool(getattr(settings, "serve_main_frontend", False)) or _effective_strict_tenant_isolation(settings):
            return None
        trusted = str(getattr(request, "base_url", "") or "").rstrip("/")
    return f"{trusted}/app/ares.html?invite={token}"


def mask_email(value: Any) -> str | None:
    text = str(value or "").strip()
    if "@" not in text:
        return None
    local, _, domain = text.partition("@")
    return f"{local[:1]}***@{domain}"


def active_portal_account(db: Session, client_id: str) -> tuple[ClientLogin | None, User | None]:
    """Aktive Verknuepfung und aktives Portalkonto des Kunden (sonst ``None``)."""
    link = db.query(ClientLogin).filter(
        ClientLogin.client_id == client_id, ClientLogin.is_active == 1,
    ).first()
    if link is None:
        return None, None
    user = db.query(User).filter(
        User.id == link.user_id, User.deleted_at.is_(None), User.role == "client", User.is_active == 1,
    ).first()
    return link, user


def issue_activation(db: Session, *, user: User, issued_by: User, request, client_id: str,
                     reason: str, existing_account: bool) -> dict[str, Any]:
    """Stellt einen neuen Aktivierungslink aus und entwertet jedes bisherige
    Geheimnis des Kontos (altes Passwort, alter Link; bei einem bestehenden
    Konto auch alle laufenden Sitzungen -- ein neues Konto hat keine).

    Rueckgabe: Token im Klartext NUR, wenn er nicht per Mail zugestellt wurde.
    Der Aufrufer committet."""
    now = _now()
    token = secrets.token_urlsafe(32)
    expires_at = (datetime.now(timezone.utc) + timedelta(hours=CLIENT_ACTIVATION_TTL_HOURS)).strftime(
        "%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    # Kein nutzbares Passwort bis zur Aktivierung: zufaelliger, nie mitgeteilter Hash.
    user.password_hash = hash_password(secrets.token_urlsafe(32))
    user.invite_token_hash = hash_activation_token(token)
    user.invite_expires_at = expires_at
    user.invited_by = issued_by.id
    user.invited_at = now
    user.activated_at = None
    user.credentials_set_by = None
    user.credentials_set_at = None
    user.must_change_password = 0
    user.updated_at = now
    if existing_account:
        user.token_revoked_before = now
    db.flush()
    if existing_account:
        revoke_all_for_user(db, user.id)

    link = activation_link(request, token)
    email_sent = bool(link) and send_client_activation_email(
        user.email, user.full_name, link, CLIENT_ACTIVATION_TTL_HOURS)
    mail_only = bool(mail_configured() and email_sent)
    delivery = DELIVERY_EMAIL_ONLY if mail_only else DELIVERY_DISPLAY
    log(db, user_id=issued_by.id, user_name=issued_by.full_name,
        table_name="users", record_id=user.id, action=ACTIVATION_AUDIT_ACTION,
        field_name=ACTIVATION_AUDIT_FIELD,
        new_value=json.dumps({
            "reason": reason, "link_delivery": delivery, "email_sent": email_sent,
            "recipient": mask_email(user.email), "expires_at": expires_at,
        }, ensure_ascii=False, sort_keys=True),
        client_id=client_id)
    return {
        "activation_token": None if mail_only else token,
        "activation_link": None if mail_only else link,
        "activation_expires_at": expires_at,
        "email_sent": email_sent,
        "link_delivery": delivery,
    }
