"""H-226 C-H260-01: Vier-Augen-Entscheide als zwei getrennte, angemeldete Handlungen.

Ein Vier-Augen-Entscheid (z. B. Feldhoheit eines Integrationsclients) entsteht
nie aus zwei behaupteten Namen in einem Aufruf, sondern aus

1. einem **Antrag** einer angemeldeten Person A (``create_request``) und
2. einem **Entscheid** einer anderen angemeldeten Person B
   (``approve_request`` / ``reject_request``) in einer eigenen Anfrage.

Beide Personen werden serverseitig geprueft: Benutzer existiert, ist aktiv,
nicht geloescht und nicht als kompromittiert markiert, gehoert zum Mandanten
des Antrags und hat eine fuer diese Aktion zugelassene Rolle. Die zulaessigen
Rollen und die Gueltigkeitsdauer eines Antrags sind Werte des Instituts
(``governance.dual_control_policy``, ``DUAL_CONTROL_POLICY``); ohne sie ist
jede Aktion gesperrt (fail-closed) -- ausser eine Aktion bringt ausdruecklich
einen eingebauten Standard mit (``ActionSpec.default_roles``; heute nur
``fx_rate_change``: Rolle ``admin``), der gilt, wenn die Regel die Aktion
nicht nennt.

Personenreferenz: im Serverprofil Issuer+Subject des Identitaetsdienstes
(``user_identities``) -- zwei Ares-Konten mit derselben Unternehmensidentitaet
koennen sich so nicht gegenseitig freigeben; ein Konto ohne
Unternehmensidentitaet (z. B. lokales Notfallkonto) ist nicht berechtigt.
Ausserhalb des Serverprofils (Desktop ohne Identitaetsdienst) ist es das
Ares-Konto selbst.

Die Wirkung (``ActionSpec.execute``) laeuft beim Freigeben in derselben
Transaktion wie der Statuswechsel; der Antrag ist dabei gesperrt
(``FOR UPDATE``), ein zweiter Entscheid sieht ``DUAL_CONTROL_NOT_PENDING``.
Wirkungen, die eine andere Datenbankrolle brauchen (z. B. Register der
Schluesselversionen nur durch den Schema-Owner), verbrauchen einen bereits
freigegebenen Antrag ueber ``approved_request`` genau einmal.
"""
from __future__ import annotations

import json
import re
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from config import settings
from core.db_integrity import raise_if_check_violation
from core.evidence import SCHEME_V1, evidence_hash
from core.reason_codes import DomainError, ReasonCode
from models.identity import UserIdentity
from models.integration import DualControlRequest, KekKeyVersion
from models.users import User
from services.audit import log


@dataclass(frozen=True)
class ActionSpec:
    """Eine vier-augen-pflichtige Aktion.

    ``prepare(db, tenant_id, params)`` prueft die Parameter und liefert
    ``(subject_ref, kanonische Parameter)``; ``execute(db, request, payload)``
    bewirkt die Aenderung (ohne Commit) und liefert ein JSON-Ergebnis (ohne
    Geheimnisse). ``execute=None``: die Wirkung verbraucht ein anderer
    Prozess mit ``approved_request``."""

    name: str
    prepare: Callable[[Session, str, dict], tuple[str, dict]]
    execute: Callable[[Session, DualControlRequest, dict], dict] | None
    # Schluesseladministration (kms.dual_control): eigener Sperrcode.
    key_administration: bool = False
    # Eingebauter Standard NUR fuer Aktionen, die ihn ausdruecklich setzen
    # (heute: fx_rate_change): gilt, wenn die Installationsregel die Aktion
    # nicht nennt. Ohne diese Werte bleibt die Aktion ohne Regel gesperrt.
    default_roles: frozenset[str] = frozenset()
    default_ttl_seconds: int | None = None
    # Zusatz zur Sperrmeldung der Selbstfreigabe (Weg zur zweiten Person).
    same_person_hint: str | None = None


ACTIONS: dict[str, ActionSpec] = {}


def register_action(spec: ActionSpec) -> None:
    ACTIONS[spec.name] = spec


def _iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _spec(action: str) -> ActionSpec:
    spec = ACTIONS.get(str(action or ""))
    if spec is None:
        raise DomainError(ReasonCode.DUAL_CONTROL_ACTION_UNKNOWN, "Unbekannte Vier-Augen-Aktion.", http_status=422)
    return spec


def policy_for(spec: ActionSpec) -> tuple[int, frozenset[str]]:
    """(Gueltigkeit eines Antrags in Sekunden, zugelassene Rollen) oder Sperre;
    fuer die Schluesseladministration mit ``KEY_DUAL_CONTROL_UNDEFINED``."""
    try:
        return _policy(spec)
    except DomainError:
        if not spec.key_administration:
            raise
        raise DomainError(ReasonCode.KEY_DUAL_CONTROL_UNDEFINED, "Vier-Augen-Regel der Schlüsseladministration "
                          f"fehlt (kms.dual_control, Aktion «{spec.name}»). " + POLICY_LOCATION_HINT,
                          http_status=503) from None


# P2-9 (H-284): Die Sperre nennt, wo die Regel gesetzt wird und wer sie aendern
# darf. Sie ist kein Wert der Oberflaeche, sondern Serverkonfiguration
# (config.Settings.dual_control_policy, Umgebungsvariable DUAL_CONTROL_POLICY,
# beim Start gelesen).
POLICY_LOCATION_HINT = ("Gesetzt wird sie in der Serverkonfiguration als DUAL_CONTROL_POLICY (Rollen je Aktion und "
                        "Gültigkeit eines Antrags); ändern kann sie nur der Betrieb des Instituts mit Zugriff auf "
                        "die Serverkonfiguration, wirksam nach einem Neustart. In Ares selbst kann keine Rolle sie "
                        "ändern.")

# Die Endpunkte sind dem Firmen-Admin vorbehalten (Rollensperre im Router); eine
# Regel mit anderen Rollen waere wirkungslos und gilt deshalb als unvollstaendig.
ELIGIBLE_ROLES = frozenset({"admin"})


def _policy(spec: ActionSpec) -> tuple[int, frozenset[str]]:
    builtin = _builtin_policy(spec)
    if builtin is not None:
        return builtin
    try:
        data = json.loads(settings.dual_control_policy or "")
        ttl = data["request_ttl_seconds"]
        roles = data["roles"][spec.name]
    except (ValueError, TypeError, KeyError) as exc:
        raise DomainError(ReasonCode.DUAL_CONTROL_POLICY_MISSING, "Vier-Augen-Regel des Instituts fehlt für "
                          f"die Aktion «{spec.name}» (governance.dual_control_policy). " + POLICY_LOCATION_HINT,
                          http_status=503) from exc
    if (not isinstance(ttl, int) or isinstance(ttl, bool) or ttl < 1 or not isinstance(roles, list) or not roles
            or not all(isinstance(role, str) and role.strip() in ELIGIBLE_ROLES for role in roles)):
        raise DomainError(ReasonCode.DUAL_CONTROL_POLICY_MISSING, "Vier-Augen-Regel des Instituts ist "
                          f"unvollständig für die Aktion «{spec.name}» (governance.dual_control_policy; nur Rolle "
                          "«admin» und eine Gültigkeit in Sekunden sind zulässig). " + POLICY_LOCATION_HINT,
                          http_status=503)
    return ttl, frozenset(role.strip() for role in roles)


def _builtin_policy(spec: ActionSpec) -> tuple[int, frozenset[str]] | None:
    """Eingebauter Standard einer Aktion (``ActionSpec.default_roles``), wenn
    die Installationsregel leer ist oder die Aktion nicht nennt; sonst None
    (dann gilt allein die Regel, fail-closed). Eine gesetzte Gueltigkeit des
    Instituts gilt auch fuer den Standard; eine unlesbare Regel oder eine
    unbrauchbare Gueltigkeit sperrt."""
    def valid_ttl(value: object) -> bool:
        return isinstance(value, int) and not isinstance(value, bool) and value >= 1

    if not spec.default_roles or not valid_ttl(spec.default_ttl_seconds):
        return None
    raw = str(settings.dual_control_policy or "").strip()
    if not raw:
        return int(spec.default_ttl_seconds), frozenset(spec.default_roles)
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    roles_map = data.get("roles", {}) if isinstance(data, dict) else None
    if not isinstance(roles_map, dict) or spec.name in roles_map:
        return None
    ttl = data.get("request_ttl_seconds", spec.default_ttl_seconds)
    return (ttl, frozenset(spec.default_roles)) if valid_ttl(ttl) else None


def person_reference(db: Session, user: User) -> str | None:
    """Stabile Personenreferenz (siehe Moduldoku) oder None (nicht berechtigt)."""
    identities = db.query(UserIdentity).filter(UserIdentity.user_id == user.id).all()
    if len(identities) == 1:
        identity = identities[0]
        if identity.tenant_id != user.tenant_id:
            return None
        return f"oidc:{identity.issuer}|{identity.subject}"
    if identities or bool(getattr(settings, "server_profile", False)):
        return None
    return f"local:{user.id}"


def _actor(db: Session, user_id: str, tenant_id: str, roles: frozenset[str]) -> tuple[User, str]:
    """Liest den Benutzer frisch aus der Datenbank und prueft die Berechtigung."""
    user = db.query(User).filter(User.id == user_id).one_or_none()
    problem = None
    if user is None or not user.is_active or user.deleted_at or getattr(user, "compromised_since", None):
        problem = "Konto ist nicht aktiv."
    elif user.tenant_id != tenant_id:
        problem = "Konto gehoert nicht zu diesem Mandanten."
    elif user.role not in roles:
        problem = "Rolle ist fuer diese Aktion nicht zugelassen."
    person = None if problem else person_reference(db, user)
    if problem is None and person is None:
        problem = "Konto ist nicht mit einer Unternehmensidentitaet verknuepft."
    if problem is not None:
        raise DomainError(ReasonCode.DUAL_CONTROL_ACTOR_NOT_ELIGIBLE, problem, http_status=403)
    return user, person


def payload_digest(canonical: dict) -> str:
    """Pruefwert der kanonischen Antragsparameter (v1)."""
    return evidence_hash(canonical, scheme=SCHEME_V1)


def _payload(request: DualControlRequest) -> dict:
    return json.loads(request.payload)


def request_out(request: DualControlRequest) -> dict:
    return {"id": request.id, "action": request.action, "subject_ref": request.subject_ref,
            "params": _payload(request), "payload_sha256": request.payload_sha256, "status": request.status,
            "requested_by": request.requested_by_user_id, "requested_at": request.requested_at,
            "expires_at": request.expires_at, "decided_by": request.decided_by_user_id,
            "decided_at": request.decided_at}


_AUDIT_ACTIONS = {"request": "CREATE", "approve": "APPROVE", "reject": "UPDATE"}


def _audit(db: Session, user: User, request: DualControlRequest, what: str) -> None:
    """Auditkette: Antrag (CREATE), Freigabe (APPROVE), Ablehnung (UPDATE)."""
    log(db, user_id=user.id, user_name=user.username, table_name="dual_control_requests", record_id=request.id,
        action=_AUDIT_ACTIONS[what], field_name=f"{request.action}:{what}",
        new_value=f"{request.subject_ref} {request.payload_sha256}", tenant_id=request.tenant_id)


def create_request(db: Session, user: User, action: str, params: object) -> DualControlRequest:
    """Antrag von Person A (angemeldet). Committet nicht."""
    spec = _spec(action)
    ttl, roles = policy_for(spec)
    if not isinstance(params, dict):
        raise DomainError(ReasonCode.API_BODY_INVALID, "params muss ein Objekt sein.", http_status=422)
    actor, person = _actor(db, user.id, user.tenant_id, roles)
    subject_ref, canonical = spec.prepare(db, actor.tenant_id, params)
    request = DualControlRequest(
        id=str(uuid.uuid4()), tenant_id=actor.tenant_id, action=spec.name, subject_ref=subject_ref,
        payload=json.dumps(canonical, ensure_ascii=False, sort_keys=True),
        payload_sha256=payload_digest(canonical), status="pending",
        requested_by_user_id=actor.id, requested_person=person, requested_at=_iso_now(),
        expires_at=int(time.time()) + ttl)
    db.add(request)
    _flush(db)
    _audit(db, actor, request, "request")
    return request


def _flush(db: Session) -> None:
    try:
        db.flush()
    except IntegrityError as exc:
        raise_if_check_violation(exc)
        raise


def _locked_pending(db: Session, user: User, request_id: str) -> DualControlRequest:
    request = (db.query(DualControlRequest)
               .filter(DualControlRequest.id == request_id, DualControlRequest.tenant_id == user.tenant_id)
               .with_for_update().one_or_none())
    if request is None:
        raise DomainError(ReasonCode.DUAL_CONTROL_REQUEST_UNKNOWN, "Antrag unbekannt.", http_status=404)
    if request.status != "pending":
        raise DomainError(ReasonCode.DUAL_CONTROL_NOT_PENDING, "Ueber diesen Antrag wurde bereits entschieden.",
                          http_status=409)
    return request


def approve_request(db: Session, user: User, request_id: str) -> tuple[DualControlRequest, dict | None]:
    """Freigabe durch Person B (angemeldet, andere Person als A). Prueft auch
    A erneut (inzwischen deaktiviert / Rolle entzogen -> Sperre), prueft die
    Parameter neu und bewirkt die Aenderung in derselben Transaktion.
    Committet nicht."""
    request = _locked_pending(db, user, request_id)
    spec = _spec(request.action)
    _ttl, roles = policy_for(spec)
    approver, approver_person = _actor(db, user.id, request.tenant_id, roles)
    _requester, requester_person = _actor(db, request.requested_by_user_id, request.tenant_id, roles)
    if approver.id == request.requested_by_user_id or approver_person == requester_person:
        hint = f" {spec.same_person_hint}" if spec.same_person_hint else ""
        raise DomainError(ReasonCode.DUAL_CONTROL_SAME_PERSON,
                          "Antrag und Freigabe müssen von zwei verschiedenen Personen stammen." + hint,
                          http_status=403)
    if requester_person != request.requested_person:
        raise DomainError(ReasonCode.DUAL_CONTROL_ACTOR_NOT_ELIGIBLE,
                          "Die Unternehmensidentitaet des Antragstellers hat sich geaendert.", http_status=403)
    if request.expires_at < int(time.time()):
        raise DomainError(ReasonCode.DUAL_CONTROL_EXPIRED, "Der Antrag ist abgelaufen.", http_status=409)
    params = _payload(request)
    subject_ref, canonical = spec.prepare(db, request.tenant_id, params)
    if subject_ref != request.subject_ref or payload_digest(canonical) != request.payload_sha256:
        raise DomainError(ReasonCode.DUAL_CONTROL_STATE_CHANGED,
                          "Der Antrag passt nicht mehr zum aktuellen Stand.", http_status=409)
    request.status = "approved"
    request.decided_by_user_id = approver.id
    request.decided_person = approver_person
    request.decided_at = _iso_now()
    _flush(db)
    result = spec.execute(db, request, canonical) if spec.execute is not None else None
    _audit(db, approver, request, "approve")
    return request, result


def reject_request(db: Session, user: User, request_id: str) -> DualControlRequest:
    """Ablehnung (Person B) oder Rueckzug (Person A). Committet nicht."""
    request = _locked_pending(db, user, request_id)
    _ttl, roles = policy_for(_spec(request.action))
    actor, person = _actor(db, user.id, request.tenant_id, roles)
    request.status = "rejected"
    request.decided_by_user_id = actor.id
    request.decided_person = person
    request.decided_at = _iso_now()
    _flush(db)
    _audit(db, actor, request, "reject")
    return request


def list_requests(db: Session, user: User, status: str | None = None) -> list[DualControlRequest]:
    """Antraege des eigenen Mandanten -- nur fuer aktive Firmen-Admins mit
    Unternehmensidentitaet."""
    # Lesen braucht keine Instituts-Regel (fehlt sie, sind Antrag und Freigabe
    # gesperrt; die Liste zeigt dann nur bestehende Antraege).
    _actor(db, user.id, user.tenant_id, ELIGIBLE_ROLES)
    query = db.query(DualControlRequest).filter(DualControlRequest.tenant_id == user.tenant_id)
    if status:
        query = query.filter(DualControlRequest.status == status)
    return query.order_by(DualControlRequest.requested_at.desc()).limit(200).all()


def approved_request(db: Session, request_id: str, action: str) -> DualControlRequest:
    """Freigegebener Antrag fuer eine Wirkung ausserhalb der Web-Anfrage (z. B.
    Migrator). Einmaligkeit sichert die Zielzeile (eindeutige ``request_id``)."""
    request = db.query(DualControlRequest).filter(DualControlRequest.id == request_id).one_or_none()
    if request is None or request.action != action:
        raise DomainError(ReasonCode.DUAL_CONTROL_REQUEST_UNKNOWN, "Antrag unbekannt.", http_status=404)
    if request.status != "approved":
        raise DomainError(ReasonCode.DUAL_CONTROL_NOT_APPROVED, "Der Antrag ist nicht freigegeben.",
                          http_status=409)
    return request


def latest_approved_at(db: Session, action: str, subject_ref: str) -> str | None:
    """Zeitpunkt der juengsten Freigabe (``decided_at``) fuer Aktion und
    Gegenstand, sonst None."""
    row = (db.query(DualControlRequest.decided_at)
           .filter(DualControlRequest.action == action, DualControlRequest.subject_ref == subject_ref,
                   DualControlRequest.status == "approved")
           .order_by(DualControlRequest.decided_at.desc()).first())
    return row[0] if row else None


# --- Aktion ohne Fachwirkung im Web-Prozess: Schluesselversion (H-226 B2c) ------
# Antrag und Freigabe entstehen hier (zwei angemeldete Personen); die
# Registrierung selbst vollzieht der Migrator als Schema-Owner mit
# ``scripts/kek_versions.py register --request-id`` -- genau einmal je Antrag
# (eindeutige ``kek_key_versions.request_id``) und nur bis zum Ablauf.
_KEK_VERSION = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")


def _prepare_kek_version(db: Session, tenant_id: str, params: dict) -> tuple[str, dict]:
    version = str(params.get("version") or "").strip()
    if set(params) - {"version"} or not _KEK_VERSION.fullmatch(version):
        raise DomainError(ReasonCode.API_BODY_INVALID, "Erwartet: version ([a-z0-9-], hoechstens 32 Zeichen).",
                          http_status=422)
    if db.query(KekKeyVersion).filter(KekKeyVersion.version == version).first() is not None:
        raise DomainError(ReasonCode.KEK_VERSION_ALREADY_REGISTERED,
                          f"Schluesselversion {version!r} ist bereits registriert.", http_status=409)
    return f"kek:{version}", {"version": version}


register_action(ActionSpec(name="kek_version_register", prepare=_prepare_kek_version, execute=None,
                           key_administration=True))
