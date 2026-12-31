from datetime import datetime, timedelta, timezone
from typing import Optional
import bcrypt as _bcrypt
import ipaddress
import logging
import re
from functools import lru_cache
# Migration jose -> PyJWT (2026-07-18): python-jose 3.3.0 ist unmaintained und
# CVE-behaftet (Algorithm-Confusion). PyJWT verlangt algorithms= beim decode
# (bereits vorhanden) und schliesst damit alg-Confusion. Nur HS256 (symmetrisch),
# kein JWE -> Wechsel ist verhaltensneutral.
import jwt
from jwt import PyJWTError
from fastapi import Depends, HTTPException, status, Request

from core import person_identity as _person_identity
from core.reason_codes import DomainError, ReasonCode
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy import func, or_
from sqlalchemy.orm import Session
from database import get_db
from models.clients import Client
from models.mandates import Mandate
from models.users import User
import config as _config
from config import settings
# operator_bypass: Re-Export fuer routers.system (N-869-4, Kettenpruefung des
# globalen Audit-Logs im expliziten Operator-Kontext) -- vermeidet eine neue
# Modulkante routers.system -> services.tenant_context.
from services.tenant_context import grant_global_reference_write, is_postgres_bind, operator_bypass, set_operator_bypass, set_tenant_context  # noqa: F401
# E-1 (Nachtrag 15.12.2026): auf Modulebene, damit die Prozessgrenze der
# Desktop-Sitzung beim Start geladen ist und nicht erst beim ersten Request.
from services.session_revocation import access_token_generation_ok, check_and_touch, check_unbound_token, desktop_generation, effective_revoked_before_ts, note_token_issued

bearer_scheme = HTTPBearer()


def hash_password(password: str) -> str:
    return _bcrypt.hashpw(password.encode("utf-8"), _bcrypt.gensalt()).decode("utf-8")


def verify_password(plain: str, hashed: str) -> bool:
    try:
        return _bcrypt.checkpw(plain.encode("utf-8"), hashed.encode("utf-8"))
    except Exception:
        return False


def create_access_token(data: dict, expires_delta: Optional[timedelta] = None) -> str:
    """Erzeugt ein JWT-Access-Token.

    Sprint T2 (2026-06-08): Falls 'tid' (tenant_id) nicht im data-Dict ist,
    wird kein Tenant-Claim hinzugefuegt — der Aufrufer (typischerweise der
    Login-Endpoint) ist verantwortlich tid mitzugeben. Wenn das Token KEIN
    tid hat, faellt get_current_tenant_id auf 'main' zurueck (Backwards-
    Compat fuer existierende Tokens).
    """
    to_encode = data.copy()
    now = datetime.now(timezone.utc)
    expire = now + (
        expires_delta or timedelta(minutes=settings.access_token_expire_minutes)
    )
    to_encode["exp"] = expire
    to_encode["iat"] = now
    note_token_issued(now)  # E-1: eigenes Token liegt nie unter der Prozessgrenze
    # B4 (Codex H-287): Desktop-Token traegt die Startgeneration dieses Prozesses.
    to_encode.pop("dgen", None)
    if desktop_generation() is not None:
        to_encode["dgen"] = desktop_generation()
    # AF-6 (2026-10-23): Bindung an diese Installation (iss/aud) und an die
    # Schluesselversion (kid im Header). Ueberschreibt allfaellige Werte des
    # Aufrufers bewusst.
    to_encode["iss"] = settings.jwt_issuer
    to_encode["aud"] = settings.jwt_audience
    return jwt.encode(
        to_encode,
        settings.secret_key,
        algorithm=settings.algorithm,
        headers={"kid": settings.jwt_key_id},
    )


class UnknownKeyIdError(jwt.InvalidTokenError):
    """AF-6: Token-Header nennt kein (oder ein unbekanntes) kid."""


def accepted_key_ids() -> frozenset[str]:
    """Bekannte Schluesselversionen. Heute genau eine (secret_key <-> jwt_key_id);
    ein unbekanntes kid wird vor der Signaturpruefung abgelehnt."""
    return frozenset({settings.jwt_key_id})


def decode_access_token(token: str) -> dict:
    """AF-6: einziger Decode-Pfad fuer Access-Tokens.

    Prueft kid (Header), Signatur (nur settings.algorithm), iss, aud und
    verlangt iss/aud/iat/exp als Pflicht-Claims. ``exp`` wird -- wie bisher --
    vom Aufrufer gegen die aktuelle Zeit geprueft (verify_exp=False hier),
    damit ein fehlendes/kaputtes exp denselben 401-Pfad nimmt.
    Wirft jwt.PyJWTError (inkl. UnknownKeyIdError) bei jeder Abweichung.
    Folge: Tokens ohne diese Claims (alter Stand) werden einmalig
    abgelehnt -> Neuanmeldung.
    """
    header = jwt.get_unverified_header(token)
    kid = header.get("kid")
    if not isinstance(kid, str) or kid not in accepted_key_ids():
        raise UnknownKeyIdError("unknown or missing kid")
    return jwt.decode(
        token,
        settings.secret_key,
        algorithms=[settings.algorithm],
        audience=settings.jwt_audience,
        issuer=settings.jwt_issuer,
        options={"verify_exp": False, "require": ["exp", "iat", "iss", "aud"]},
    )


def _resolve_tenant_id_for_user(user: User) -> str:
    """Sprint T2 (2026-06-08): Liefert die effektive tenant_id eines Users.

    Reihenfolge:
    1. user.tenant_id wenn gesetzt
    2. DEFAULT_TENANT_ID ('main') als Fallback (Backwards-Compat)

    Diese Funktion wird beim Login + bei Token-Validation aufgerufen.
    """
    from models.tenant import DEFAULT_TENANT_ID
    raw = getattr(user, "tenant_id", None)
    if raw and isinstance(raw, str) and raw.strip():
        return raw.strip()
    return DEFAULT_TENANT_ID


def find_user_for_authentication(db: Session, *criteria) -> Optional[User]:
    """H-219 / C-H219-01: die einzige Benutzer-Lesung VOR der Anmeldung.

    Auf PostgreSQL steht ``users`` unter FORCE RLS; vor dem Login gibt es noch
    keinen Mandantenkontext, die normale App-Rolle (NOBYPASSRLS) saehe also
    keinen einzigen Benutzer -- Login, Token-Pruefung, Refresh, Reset und
    Einladung waeren auf PostgreSQL unmoeglich (live nachgewiesen). Die Lesung
    laeuft deshalb als eng begrenzte, ausdrueckliche Operator-Abfrage ueber
    systemweit eindeutige Merkmale (Benutzername, Benutzer-ID, Token-Hash,
    E-Mail); unmittelbar danach wird die Session an den Mandanten des
    gefundenen Kontos gebunden (super_admin: ohne Mandant). Auf SQLite ohne
    Wirkung ausser der Kontextbindung.
    """
    with operator_bypass(db):
        user = db.query(User).filter(*criteria).first()
    if user is not None:
        bind_session_to_account(db, user)
    return user


def find_user_for_password_reset(db: Session, ident: str) -> Optional[User]:
    """H-222 (Ersatzpruefung, Notiz): Passwort-Reset ueber Benutzername ODER
    E-Mail. Der Benutzername ist systemweit eindeutig; die E-Mail nicht. Vorher
    waehlte ``.first()`` bei mehrfach vergebener E-Mail ein beliebiges Konto
    (unter der Vor-Login-Lesung auch mandantenuebergreifend). Jetzt: zuerst
    Benutzername; per E-Mail nur, wenn genau EIN aktives Konto sie traegt --
    sonst kein Reset (die Antwort bleibt generisch, keine Enumeration)."""
    ident = (ident or "").strip()
    if not ident:
        return None
    user = find_user_for_authentication(db, User.deleted_at.is_(None), User.username == ident)
    if user is not None:
        return user
    with operator_bypass(db):
        matches = (
            db.query(User.id)
            .filter(User.deleted_at.is_(None), User.is_active == 1, User.email == ident)
            .limit(2)
            .all()
        )
    if len(matches) != 1:
        return None
    return find_user_for_authentication(db, User.id == matches[0][0], User.deleted_at.is_(None))


def bind_session_to_account(db: Session, user: User) -> None:
    """Bindet die Session nach einer Vor-Login-Lesung an das gefundene Konto.

    Normale Konten: Mandant des Kontos. Betreiber- und Systemkonten
    (super_admin oder ohne tenant_id) gehoeren keinem Mandanten; ihre eigene
    ``users``-Zeile ist unter RLS nur per Operator-Abfrage erreichbar (Review
    R1-1: sonst 500 beim Schreiben von last_login_at). Fuer sie bleibt die
    Operator-Abfrage bis zum Ende der Anmeldung aktiv; get_current_user setzt
    fuer super_admin danach wie bisher den Kontext ohne Mandant (Bypass aus).
    """
    tenant = str(getattr(user, "tenant_id", None) or "").strip()
    if getattr(user, "role", None) == "super_admin" or not tenant:
        set_operator_bypass(db, True)
    else:
        set_tenant_context(db, tenant)


def any_active_user_exists(db: Session) -> bool:
    """H-219 / C-H219-01: Bootstrap-Pruefung systemweit (nicht nur im
    -- vor dem Login leeren -- Mandantenkontext)."""
    with operator_bypass(db):
        return db.query(User.id).filter(User.deleted_at.is_(None)).limit(1).first() is not None


def _parse_iso_timestamp(value) -> Optional[float]:
    """AUTH-04: parst die ISO-Timestamps dieser Codebase (ms-Praezision, ggf.
    'Z'-Suffix) in Unix-Epoch-Sekunden (float). None bei Unparsbarem statt
    Exception -> ein defektes/leeres Feld darf den Auth-Pfad nicht crashen."""
    if not value:
        return None
    raw = str(value).strip()
    if raw.endswith("Z"):
        raw = raw[:-1]
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(raw, fmt).replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            continue
    return None


def _load_tenant(db: Session, tenant_id: Optional[str]):
    tid = str(tenant_id or "").strip()
    if not tid:
        return None
    from models.tenant import Tenant

    return db.query(Tenant).filter(Tenant.id == tid).first()


def tenant_access_block_reason(db: Session, tenant_id: Optional[str]) -> Optional[str]:
    """2026-07-25 (Generalaudit, Wave 13): routers/tenants.py::update_tenant
    erlaubt einem Super-Admin, einen Tenant zu deaktivieren (is_active=0) oder
    dessen license_status auf 'suspended'/'expired' zu setzen -- das waren
    bisher reine Metadaten OHNE Wirkung: Tenant.is_active/license_status
    wurden im gesamten Auth-Layer nirgends ausgewertet. Die einzige in der
    API exponierte "Tenant abschalten"-Aktion hatte damit keine Wirkung --
    Nutzer eines deaktivierten/gesperrten Tenants konnten sich unverändert
    weiter einloggen und arbeiten. Gibt einen Detail-String zurueck wenn der
    Zugriff blockiert werden muss, sonst None. Fail-open wenn kein
    tenant_id gesetzt ist (Legacy/Pre-T1-User) oder der Tenant nicht
    (mehr) existiert -- konsistent mit services.quota.assert_within_quota.
    """
    tenant = _load_tenant(db, tenant_id)
    if tenant is None:
        return None
    if not tenant.is_active:
        return "Ihre Firma ist deaktiviert. Bitte kontaktieren Sie Ihren Administrator."
    # H-222: nur "suspended" sperrt vollstaendig; "expired" ist Nur-Lesen + Export
    # (tenant_licence_read_only) -- abgelaufene Lizenz darf Kundendaten nie
    # unzugaenglich machen (Aufbewahrungs-/Dokumentationspflicht der Firma).
    if str(getattr(tenant, "license_status", "") or "").strip().lower() == "suspended":
        return "Die Lizenz Ihrer Firma ist gesperrt. Bitte kontaktieren Sie Ihren Administrator."
    return None


LICENCE_READ_ONLY = "LICENCE_READ_ONLY"
_LICENCE_READ_ONLY_MESSAGE = (
    "Die Lizenz Ihrer Firma ist abgelaufen: Lesen und Export bleiben möglich, "
    "Änderungen nicht. Bitte kontaktieren Sie Ihren Administrator."
)


def tenant_licence_read_only(db: Session, tenant_id: Optional[str]) -> bool:
    """H-222 (Owner-Schutzkonzept: "nach Ablauf nur Lesen + Export, nie
    Loeschen"): True, wenn die Lizenz der Firma abgelaufen ist. Dann gilt fuer
    alle Konten der Firma dieselbe Regel wie fuer die Rolle ``readonly``:
    jede Lesemethode (inkl. PDF- und Datenexport), sonst nur die Selbstbedienung
    des eigenen Kontos (Abmelden, Passwort, 2FA). Keine Frist, keine Loeschung."""
    tenant = _load_tenant(db, tenant_id)
    return tenant is not None and str(getattr(tenant, "license_status", "") or "").strip().lower() == "expired"


# Der Datenexport nach DSG laeuft bewusst ueber den Betroffenenanfrage-Fall
# (Schreibschritte: Eingang, Identitaet, Entscheid, Export, Zustellung); eine
# abgelaufene Lizenz darf diese gesetzliche Pflicht nicht blockieren. Loeschung
# selbst laeuft ueber eigene Routen und bleibt gesperrt.
_LICENCE_READ_ONLY_EXPORT_WRITES: tuple[tuple[str, str], ...] = (
    ("POST", r"/privacy/subject-requests"),
    ("POST", r"/privacy/subject-requests/[^/]+/(identity|extension|decision|export|action|delivery|withdraw)"),
)


def licence_read_only_may_call(method: str, path: str, user_id: str | None = None) -> bool:
    if readonly_may_call(method, path, user_id):
        return True
    clean = (path or "").rstrip("/") or "/"
    if clean.startswith("/api/"):
        clean = clean[4:]
    method = str(method or "GET").upper()
    return any(method == m and re.fullmatch(pattern, clean) for m, pattern in _LICENCE_READ_ONLY_EXPORT_WRITES)


def checked_tenant_for_account(user, token_tid: Optional[str] = None) -> Optional[str]:
    """Ersatzpruefung H-222 P2: Firmen-Sperre und Lizenz gelten fuer denselben
    Mandanten, in dem das Konto tatsaechlich arbeitet (Kontextbindung in
    get_current_user: Token-Mandant, sonst eigener, sonst Default). Vorher
    pruefte die Sperre nur das rohe ``user.tenant_id``: ein Konto ohne Mandant
    arbeitete in 'main', ohne dass 'suspended'/'expired' von 'main' griff.
    Betreiberkonten (super_admin) gehoeren keinem Mandanten."""
    if getattr(user, "role", None) == "super_admin":
        return None
    return str(token_tid or "").strip() or _resolve_tenant_id_for_user(user)


def _enforce_licence_read_only(db: Session, user: User, request, tenant_id: Optional[str] = None) -> None:
    if request is None or not tenant_licence_read_only(db, tenant_id):
        return
    path = getattr(getattr(request, "url", None), "path", "") or ""
    if not licence_read_only_may_call(getattr(request, "method", "GET"), path, str(getattr(user, "id", "") or "")):
        raise DomainError(LICENCE_READ_ONLY, _LICENCE_READ_ONLY_MESSAGE, http_status=status.HTTP_403_FORBIDDEN)


def issue_token_for_user(
    user: User, expires_delta: Optional[timedelta] = None, *, session_id: Optional[str] = None
) -> str:
    """Sprint T2 (2026-06-08): Convenience-Wrapper der ein Token mit
    tenant_id-Claim ausstellt. Login-Endpoint nutzt das.

    C-H225-03: ``session_id`` (Refresh-Familie) wird als ``sid`` gebunden;
    get_current_user prueft damit die serverseitige Leerlaufgrenze.
    """
    tid = _resolve_tenant_id_for_user(user)
    claims = {"sub": user.id, "tid": tid}
    if session_id:
        claims["sid"] = str(session_id)
    return create_access_token(claims, expires_delta=expires_delta)


def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme),
    db: Session = Depends(get_db),
    request: Request = None,
) -> User:
    token = credentials.credentials
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Token ungültig oder abgelaufen",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = decode_access_token(token)
        try:
            exp_ts = float(payload.get("exp"))
        except (TypeError, ValueError):
            raise credentials_exception
        if exp_ts <= datetime.now(timezone.utc).timestamp():
            raise credentials_exception
        user_id: str = payload.get("sub")
        if user_id is None:
            raise credentials_exception
    except PyJWTError:
        raise credentials_exception

    user = find_user_for_authentication(db, User.id == user_id, User.deleted_at.is_(None))
    if user is None or not user.is_active:
        raise credentials_exception
    # AUTH-04 (2026-07-22): Token-Revocation. /auth/logout setzt
    # token_revoked_before = now; jedes Token, das VOR diesem Zeitpunkt
    # ausgestellt wurde (iat < revoked_before), ist ab sofort ungueltig —
    # unabhaengig von seiner exp. Pragmatisch ohne jti/Blacklist-Tabelle.
    # AF-6 (2026-10-23): effektive Untergrenze = max(je Benutzer, global
    # settings.token_revoked_before). iat ist seit AF-6 Pflicht-Claim; ein
    # unlesbares iat gilt bei gesetzter Untergrenze als widerrufen.
    # B4 (Codex H-287): Desktop -- Token einer frueheren Startgeneration gilt
    # nicht, auch wenn es in der Startsekunde dieses Prozesses ausgestellt wurde.
    if not access_token_generation_ok(payload.get("dgen")):
        raise credentials_exception
    revoked_before_ts = effective_revoked_before_ts(user)
    if revoked_before_ts is not None:
        try:
            iat_ts = float(payload.get("iat"))
        except (TypeError, ValueError):
            iat_ts = None
        if iat_ts is None or iat_ts < revoked_before_ts:
            raise credentials_exception
    # C-H225-03: serverseitige Leerlaufgrenze (nicht nur im Renderer).
    sid = payload.get("sid")
    idle_reason = check_and_touch(db, user.id, sid) if sid else check_unbound_token(payload.get("iat"))
    if idle_reason is not None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Sitzung beendet ({idle_reason}) -- bitte erneut anmelden.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    # Sprint T2 (2026-06-08): Tenant-Cross-Check.
    # Wenn das Token einen tid-Claim enthaelt und der User in der DB einen
    # festen tenant_id hat: beide MUESSEN matchen, sonst 401 (Sicherheits-
    # Constraint — Token darf nicht 'wandern').
    # Wenn Token kein tid hat (Legacy-Token): erlaubt (Backwards-Compat).
    # Wenn User keine tenant_id in DB hat: ebenfalls erlaubt (Pre-T1-User).
    token_tid = payload.get("tid")
    user_tid = getattr(user, "tenant_id", None)
    if token_tid and user_tid and str(token_tid).strip() != str(user_tid).strip():
        raise credentials_exception
    # 2026-07-25 (Generalaudit, Wave 13): siehe tenant_access_block_reason().
    checked_tid = checked_tenant_for_account(user, token_tid)
    block_reason = tenant_access_block_reason(db, checked_tid)
    if block_reason is not None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=block_reason)
    _enforce_licence_read_only(db, user, request, checked_tid)
    # AUTH-02 (2026-07-19): must_change_password serverseitig erzwingen. Ein User
    # mit gesetztem Flag darf NUR den Passwortwechsel + /me + /logout aufrufen,
    # bis er das Passwort geaendert hat -> sonst 403. 'request' ist optional
    # (direkte get_current_user-Aufrufe in Tests umgehen das Gate; ueber FastAPI
    # wird es injiziert). Verhindert das Aussperren (change-password bleibt offen).
    #
    # A2-Smoke-Test-Fund (2026-07-22): das bestehende Frontend-Modal fuer den
    # erzwungenen Erst-Passwortwechsel ruft NICHT den neuen /auth/change-password-
    # Endpoint, sondern den bereits vorhandenen Self-Service-Pfad
    # PUT /users/{eigene_id}/password (routers/auth.py:reset_user_password,
    # is_self=True -> Flag wird geloescht). Ohne diese Ausnahme waere JEDER
    # frisch angelegte User permanent ausgesperrt (der einzige UI-Weg zum
    # Passwortwechsel selbst wird geblockt). Bewusst NUR fuer PUT auf die EIGENE
    # user_id -> ein gesperrter Admin kann weiterhin NICHT das Passwort anderer
    # User zuruecksetzen, waehrend sein eigenes offen ist.
    if getattr(user, "must_change_password", 0) and request is not None:
        path = (getattr(getattr(request, "url", None), "path", "") or "").rstrip("/")
        method = str(getattr(request, "method", "") or "").upper()
        is_self_password_reset = (
            method == "PUT"
            and path.endswith("/password")
            and path.rsplit("/", 2)[-2:-1] == [str(user.id)]
        )
        if not (
            path.endswith(("/auth/change-password", "/auth/me", "/auth/logout"))
            or is_self_password_reset
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=("Passwort muss geändert werden, bevor weitere Aktionen "
                        "möglich sind (must_change_password)."),
            )
    # AUTH-01 (2026-08-04, Mega-Audit): settings.require_2fa serverseitig
    # erzwingen. Bisher wurde das Flag AUSSCHLIESSLICH fuer die Status-Anzeige
    # gelesen (/auth/2fa/status) -- ein User ohne aktives 2FA konnte sich trotz
    # require_2fa=True normal einloggen und erhielt ein voll funktionsfaehiges
    # Token, keine Enforcement fand statt. Analog AUTH-02 (must_change_password,
    # siehe oben): User mit fehlendem/inaktivem 2FA duerfen NUR die 2FA-Setup/
    # Enable-Endpoints + /me + /logout aufrufen, bis 2FA aktiv ist -> sonst 403.
    # Verhindert Aussperren (Setup bleibt erreichbar) und schliesst die Luecke,
    # dass das Pflicht-Flag ohne jede Wirkung war.
    if (
        getattr(settings, "two_factor_required", getattr(settings, "require_2fa", False))
        and not getattr(user, "totp_enabled", 0)
        and request is not None
    ):
        path = (getattr(getattr(request, "url", None), "path", "") or "").rstrip("/")
        if not path.endswith((
            "/auth/2fa/status", "/auth/2fa/setup", "/auth/2fa/enable",
            "/auth/me", "/auth/logout",
        )):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=("2FA-Einrichtung ist Pflicht (require_2fa), aber noch nicht "
                        "aktiv -- bitte zuerst unter /auth/2fa/setup einrichten."),
            )
    _enforce_compliance_reviewer_scope(user, request)
    _enforce_readonly_scope(user, request)
    _enforce_client_portal_scope(user, request)
    if user.role == "super_admin":
        # Super-admins are unscoped by default: RLS sees no tenant and returns
        # no tenant-owned rows unless an operator path explicitly enables bypass.
        set_tenant_context(db, None)
    else:
        set_tenant_context(db, token_tid or _resolve_tenant_id_for_user(user))
    # CCX-P2: Actor fuer Invalidationsereignisse des zentralen Mutation Hooks
    # (models/snapshots.py::ACTOR_INFO_KEY); ohne Request bleibt er "system".
    db.info["ares_actor_user_id"] = user.id
    return user


def get_current_account(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> User:
    """H-224 (Rollen-Vollaudit): Endpunkte, die AUSSCHLIESSLICH das eigene
    Konto aendern (Abmelden, Passwortwechsel, 2FA). Ein Betreiberkonto
    (super_admin) arbeitet auf PostgreSQL ohne Mandantenkontext und sah damit
    seine eigene ``users``-Zeile nicht -- jede Selbstverwaltung brach mit 500
    ab (live: StaleDataError bei /auth/2fa/setup). Fuer diese eng begrenzten
    Pfade wird es -- wie bei der Anmeldung (bind_session_to_account) -- als
    Operator-Abfrage gebunden. Firmendaten bleiben ohne diesen Weg gesperrt."""
    if getattr(user, "role", None) == "super_admin":
        set_operator_bypass(db, True)
    return user


def operator_without_firm_context(db: Session, user: User) -> bool:
    """H-224: Betreiberkonto (super_admin) arbeitet auf PostgreSQL ohne
    Mandantenkontext (siehe get_current_user) -- firmeneigene Faelle kann es
    dort nicht korrekt zuordnen."""
    return getattr(user, "role", None) == "super_admin" and is_postgres_bind(db)


def assert_row_in_own_tenant(row_tenant_id, user: User, not_found_detail: str) -> None:
    """H-224 (Sicherheits-Vollaudit): firmengebundene Zeile einer ANDEREN Firma
    nie per blosser ID bearbeiten (Mehrfirmenbetrieb). 404 statt 403, damit
    fremde Existenz nicht sichtbar wird. Plattformbetreiber ausgenommen."""
    if (
        row_tenant_id
        and getattr(user, "role", None) != "super_admin"
        and _effective_strict_tenant_isolation(_config.settings)
        and str(row_tenant_id) != user_tenant_id(user)
    ):
        raise HTTPException(status_code=404, detail=not_found_detail)


# C-890-01 Nachtrag 1: externe Compliance-Person einer Ein-Personen-Firma.
# Die Rolle darf AUSSCHLIESSLICH Wiedervorlage-Policies lesen und freigeben
# (Vier-Augen-Freigabe ohne volle Admin-Rechte). Jede andere Route wird hier
# zentral gesperrt -- kein Zugriff auf Kunden, Mandate oder Systemdaten, kein
# Erfassen einer Policy. Erlaubt sind nur die eigenen Konto-/Anmeldepfade.
COMPLIANCE_REVIEWER_ROLE = "compliance_reviewer"
COMPLIANCE_REVIEWER_SCOPE = "COMPLIANCE_REVIEWER_SCOPE"
# Wer als zweite Person freigeben darf (Policy-Aktivierung, KYC-Zweitfreigabe);
# gleiche Liste wie services/recommendation_release_gate.py::KYC_APPROVER_ROLES.
COMPLIANCE_APPROVER_ROLES: tuple[str, ...] = ("admin", "super_admin", "compliance_reviewer")
_COMPLIANCE_REVIEWER_ALLOWED: tuple[tuple[str, str], ...] = (
    ("GET", r"/auth/me"),
    ("POST", r"/auth/logout"),
    ("POST", r"/auth/refresh"),
    ("POST", r"/auth/change-password"),
    ("GET", r"/auth/2fa/status"),
    ("POST", r"/auth/2fa/(setup|enable)"),
    ("GET", r"/compliance/kyc-review-policies"),
    ("POST", r"/compliance/kyc-review-policies/[^/]+/activate"),
    # C-890-01 Nachtrag 2: offene KYC-Zweitfreigaben (datenminimiert) und
    # Entscheid (freigeben/ablehnen) -- sonst kein Kunden-/Mandatszugriff.
    ("GET", r"/compliance/kyc-approvals"),
    ("POST", r"/compliance/kyc-approvals/[^/]+/decision"),
    # H-179 N-927-01: Owner-Inhalte der Firma (Vertragsklauseln, DSG-Abschnitt,
    # W033, Depotbank-Angaben; keine Kundendaten) lesen und als zweite Person
    # freigeben -- Erfassen (POST /compliance/owner-content) bleibt gesperrt.
    ("GET", r"/compliance/owner-content"),
    ("POST", r"/compliance/owner-content/[^/]+/approve"),
    # C-COMP-02: Produktnachweise (keine Kundendaten) lesen und als zweite Person
    # freigeben -- Erfassen, Stilllegen und Widerrufen bleiben gesperrt.
    ("GET", r"/products/evidence/overview"),
    ("GET", r"/products/[^/]+/evidence"),
    ("POST", r"/products/[^/]+/evidence/approve"),
    # ROL-05 (CTO-Entscheid H-180): Freigabe-Inbox der Vier-Augen-Publikation --
    # nur die vorgelegten Akten (datenminimiert) und deren Freigabe.
    ("GET", r"/publication-inbox"),
    ("POST", r"/publication-inbox/[^/]+/approve"),
    # ROL-b (CTO-Entscheid H-187 Nachtrag 3): offene Produkt-Eignungsregeln der
    # Firma lesen und als zweite Person freigeben -- Erfassen (POST/PUT
    # /products, Import) und das Fondsuniversum bleiben gesperrt.
    ("GET", r"/products/eligibility-drafts"),
    ("POST", r"/products/[^/]+/eligibility-rule/approve"),
)


# N-897-02 / C-H207-01: eine Normalisierung fuer alle Vier-Augen-Wege
# (Stdlib-Blatt core/person_identity.py); hier unter dem bisherigen Namen.
normalize_email_identity = _person_identity.normalize_email_identity


def same_person(db: Session, first_user_id, second_user_id) -> bool:
    """Vier-Augen: dieselbe Person, soweit technisch erkennbar -- gleiche
    Benutzer-ID oder (zweites Konto) dieselbe, normalisierte E-Mail-Adresse."""
    if not first_user_id or not second_user_id:
        return False
    if str(first_user_id) == str(second_user_id):
        return True
    rows = db.query(User.id, User.email).filter(User.id.in_([str(first_user_id), str(second_user_id)])).all()
    if len(rows) != 2:
        return False
    return _person_identity.same_natural_person(rows[0][0], rows[0][1], rows[1][0], rows[1][1])


CREDENTIALS_SET_BY_SELF = "self"
USER_AGENT_AUDIT_MAX = 80


def short_user_agent(request) -> str:
    """N-897-10: gekuerzter User-Agent fuer das Audit (Geraete-Indiz, keine
    weiteren Personendaten)."""
    headers = getattr(request, "headers", None) or {}
    try:
        value = headers.get("user-agent") or ""
    except Exception:  # pragma: no cover - defensive gegen Test-Stubs
        value = ""
    return str(value)[:USER_AGENT_AUDIT_MAX] or "-"
COMPLIANCE_REVIEWER_2FA_REQUIRED = "COMPLIANCE_REVIEWER_2FA_REQUIRED"
COMPLIANCE_REVIEWER_ACCOUNT_UNVERIFIED = "COMPLIANCE_REVIEWER_ACCOUNT_UNVERIFIED"


def compliance_reviewer_readiness(user: User) -> str | None:
    """N-897-02: eine externe Compliance-Person darf erst freigeben, wenn ihr
    Konto per Einladung aktiviert wurde, sie Passwort UND 2FA selbst gesetzt
    hat. None = bereit; sonst Reason-Code. Andere Rollen: immer None."""
    if getattr(user, "role", None) != COMPLIANCE_REVIEWER_ROLE:
        return None
    if not getattr(user, "invited_at", None) or not getattr(user, "activated_at", None) or (
        getattr(user, "credentials_set_by", None) != CREDENTIALS_SET_BY_SELF
    ):
        return COMPLIANCE_REVIEWER_ACCOUNT_UNVERIFIED
    if not int(getattr(user, "totp_enabled", 0) or 0) or getattr(user, "totp_set_by", None) != CREDENTIALS_SET_BY_SELF:
        return COMPLIANCE_REVIEWER_2FA_REQUIRED
    return None


def assert_compliance_reviewer_ready(user: User) -> None:
    code = compliance_reviewer_readiness(user)
    if code == COMPLIANCE_REVIEWER_2FA_REQUIRED:
        raise DomainError(code, (
            "Vor der ersten Freigabe muss die externe Compliance-Person die "
            "Zwei-Faktor-Anmeldung (2FA) selbst einrichten."), http_status=status.HTTP_403_FORBIDDEN)
    if code is not None:
        raise DomainError(code, (
            "Dieses Freigabekonto ist nicht über eine Einladung mit selbst gesetztem "
            "Passwort aktiviert und darf nicht freigeben."), http_status=status.HTTP_403_FORBIDDEN)


# ROL-04 (CTO-Entscheid H-180): ``readonly`` = firmenweite Lesesicht ohne
# jedes Schreibrecht. Zentral gesperrt wird jede nicht lesende Methode; erlaubt
# bleibt nur die Selbstbedienung des eigenen Kontos (Abmelden, Token, eigenes
# Passwort, eigene 2FA). So kann keine Route -- auch keine kuenftige mit nur
# ``get_current_user`` -- der Rolle ein Schreibrecht geben.
READONLY_ROLE = "readonly"
READONLY_SCOPE = "READONLY_SCOPE"
GLOBAL_CLIENT_READ_ROLES: tuple[str, ...] = ("admin", READONLY_ROLE)
_READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_READONLY_SELF_SERVICE_WRITES: tuple[tuple[str, str], ...] = (
    ("POST", r"/auth/logout"),
    ("POST", r"/auth/refresh"),
    ("POST", r"/auth/change-password"),
    ("POST", r"/auth/2fa/(setup|enable|disable)"),
    ("POST", r"/auth/2fa/recovery/regenerate"),
)


def readonly_may_call(method: str, path: str, user_id: str | None = None) -> bool:
    """True, wenn ``readonly`` diese Route nutzen darf: jede Lesemethode,
    sonst nur die Selbstbedienung des eigenen Kontos."""
    method = str(method or "GET").upper()
    if method in _READ_METHODS:
        return True
    clean = (path or "").rstrip("/") or "/"
    if clean.startswith("/api/"):
        clean = clean[4:]
    if user_id and method == "PUT" and clean == f"/users/{user_id}/password":
        return True
    return any(method == m and re.fullmatch(pattern, clean) for m, pattern in _READONLY_SELF_SERVICE_WRITES)


# ROL-03 (CTO-Entscheid H-180): ein Kundenportal-Token (Rolle ``client``) ist
# auf allen Mitarbeiter-Routen gesperrt (403 statt einer leeren 200-Liste).
# Zentral hier statt je Router, damit auch kuenftige Router mit nur
# ``get_current_user`` erfasst sind -- gleiches Muster wie die Pfad-Allowlist
# der externen Pruefperson. Erlaubt: das Kundenportal und das eigene Konto.
CLIENT_ROLE = "client"
CLIENT_PORTAL_SCOPE = "CLIENT_PORTAL_SCOPE"
_CLIENT_PORTAL_ALLOWED: tuple[tuple[str, str], ...] = (
    ("*", r"/client-portal(/.*)?"),
    ("GET", r"/auth/me"),
    ("POST", r"/auth/logout"),
    ("POST", r"/auth/refresh"),
    ("POST", r"/auth/change-password"),
    ("GET", r"/auth/2fa/(status|recovery/status)"),
    ("POST", r"/auth/2fa/(setup|enable|disable|recovery/regenerate)"),
)


def client_portal_may_call(method: str, path: str, user_id: str | None = None) -> bool:
    """True, wenn ein Kundenportal-Login diese Route nutzen darf."""
    method = str(method or "GET").upper()
    clean = (path or "").rstrip("/") or "/"
    if clean.startswith("/api/"):
        clean = clean[4:]
    if user_id and method == "PUT" and clean == f"/users/{user_id}/password":
        return True
    return any(m in ("*", method) and re.fullmatch(pattern, clean) for m, pattern in _CLIENT_PORTAL_ALLOWED)


# K-27 (Kaeuferpruefung H-282): ein Kundenportal-Konto ist erst nutzbar, wenn
# die Kundin oder der Kunde das Passwort SELBST gesetzt hat (Aktivierungslink
# oder eigener Passwort-Reset). Ein vom Berater gesetztes Passwort (Altkonten:
# ``credentials_set_by`` leer oder eine Mitarbeiter-ID) gilt nie -- auch nicht
# als "aktuelles Passwort" fuer einen Passwortwechsel, denn der Berater kennt
# es. Solche Konten brauchen einen neuen Aktivierungslink.
CLIENT_ACTIVATION_REQUIRED = "CLIENT_ACTIVATION_REQUIRED"
CLIENT_ACTIVATION_REQUIRED_MESSAGE = (
    "Dieser Portalzugang ist noch nicht aktiviert. Das Passwort setzen Sie selbst "
    "über Ihren persönlichen Aktivierungslink – bitte fordern Sie bei Ihrer "
    "Beratungsperson einen neuen Link an."
)
_CLIENT_UNACTIVATED_ALLOWED: tuple[tuple[str, str], ...] = (
    ("GET", "/auth/me"),
    ("POST", "/auth/logout"),
)


def client_credential_block(user) -> str | None:
    """None = Zugangsdaten selbst gesetzt; sonst Reason-Code. Andere Rollen: None."""
    if getattr(user, "role", None) != CLIENT_ROLE:
        return None
    if (
        getattr(user, "credentials_set_by", None) != CREDENTIALS_SET_BY_SELF
        or getattr(user, "invite_token_hash", None)
        or int(getattr(user, "must_change_password", 0) or 0)
    ):
        return CLIENT_ACTIVATION_REQUIRED
    return None


def assert_client_credentials_self_set(user) -> None:
    if client_credential_block(user) is not None:
        raise DomainError(
            CLIENT_ACTIVATION_REQUIRED, CLIENT_ACTIVATION_REQUIRED_MESSAGE,
            http_status=status.HTTP_403_FORBIDDEN,
        )


CLIENT_CREDENTIAL_EVIDENCE_SCHEMA = "ClientCredentialEvidenceV1"
# Bestehende Audit-Aktion (CHECK-Liste von ``audit_log``): die Ausstellung ist
# eine Einladung; das Feld unterscheidet sie von der Mitarbeiter-Einladung.
CLIENT_ACTIVATION_AUDIT_ACTION = "INVITE"
CLIENT_ACTIVATION_AUDIT_FIELD = "client_activation"


def client_signer_credential_evidence(user) -> dict:
    """K-27: Nachweis zur Portalsignatur -- woher die Zugangsdaten des
    Unterzeichners stammen. Fail-closed: ohne selbst gesetztes Passwort 403
    statt eines Nachweises.

    ``advisor_could_know_password`` ist False, weil nur das Konto selbst das
    Passwort gesetzt hat. ``activation_audit`` verweist auf den Audit-Eintrag
    der Link-Ausstellung (wer, wann, Zustellweg ``nur_email`` oder ``anzeige``
    -- bei ``anzeige`` hat ein Mitarbeitender den Aktivierungslink gesehen)."""
    assert_client_credentials_self_set(user)
    return {
        "schema": CLIENT_CREDENTIAL_EVIDENCE_SCHEMA,
        "credentials_set_by": CREDENTIALS_SET_BY_SELF,
        "credentials_set_at": getattr(user, "credentials_set_at", None),
        "advisor_could_know_password": False,
        "activation_issued_by": getattr(user, "invited_by", None),
        "activation_issued_at": getattr(user, "invited_at", None),
        "activated_at": getattr(user, "activated_at", None),
        "activation_audit": {
            "table_name": "users", "record_id": getattr(user, "id", None),
            "action": CLIENT_ACTIVATION_AUDIT_ACTION, "field_name": CLIENT_ACTIVATION_AUDIT_FIELD,
        },
        "second_factor_enabled": bool(int(getattr(user, "totp_enabled", 0) or 0)),
        "second_factor_set_by": getattr(user, "totp_set_by", None),
    }


def _enforce_client_portal_scope(user: User, request) -> None:
    if getattr(user, "role", None) != CLIENT_ROLE or request is None:
        return
    path = getattr(getattr(request, "url", None), "path", "") or ""
    if not client_portal_may_call(getattr(request, "method", "GET"), path, str(getattr(user, "id", "") or "")):
        raise DomainError(
            CLIENT_PORTAL_SCOPE,
            "Nur für Mitarbeitende: ein Kundenportal-Konto hat hier keinen Zugriff.",
            http_status=status.HTTP_403_FORBIDDEN,
        )
    # K-27: ohne selbst gesetztes Passwort bleibt nur Kontostatus und Abmelden.
    clean = path.rstrip("/") or "/"
    if clean.startswith("/api/"):
        clean = clean[4:]
    method = str(getattr(request, "method", "GET") or "GET").upper()
    if (method, clean) not in _CLIENT_UNACTIVATED_ALLOWED:
        assert_client_credentials_self_set(user)


def _enforce_readonly_scope(user: User, request) -> None:
    if getattr(user, "role", None) != READONLY_ROLE or request is None:
        return
    path = getattr(getattr(request, "url", None), "path", "") or ""
    if not readonly_may_call(getattr(request, "method", "GET"), path, str(getattr(user, "id", "") or "")):
        raise DomainError(
            READONLY_SCOPE,
            "Dieses Konto hat nur Lesezugriff und darf keine Daten ändern.",
            http_status=status.HTTP_403_FORBIDDEN,
        )


STAFF_ROLES: tuple[str, ...] = (
    "admin", "advisor", "readonly", "super_admin", "portfolio_management", COMPLIANCE_REVIEWER_ROLE,
)


def require_staff(current_user: User = Depends(get_current_user)) -> User:
    """N-897-09: nur Personal-Rollen -- nie Kunden-Logins (Rolle ``client``)."""
    if current_user.role not in STAFF_ROLES:
        raise HTTPException(status_code=403, detail="Nur für Mitarbeitende.")
    return current_user


def compliance_reviewer_may_call(method: str, path: str) -> bool:
    """True, wenn die Rolle ``compliance_reviewer`` diese Route nutzen darf
    (exakter Pfadvergleich, ``/api``-Praefix toleriert)."""
    clean = (path or "").rstrip("/") or "/"
    if clean.startswith("/api/"):
        clean = clean[4:]
    return any(
        method.upper() == allowed_method and re.fullmatch(pattern, clean)
        for allowed_method, pattern in _COMPLIANCE_REVIEWER_ALLOWED
    )


def _enforce_compliance_reviewer_scope(user: User, request) -> None:
    if getattr(user, "role", None) != COMPLIANCE_REVIEWER_ROLE or request is None:
        return
    path = getattr(getattr(request, "url", None), "path", "") or ""
    if not compliance_reviewer_may_call(getattr(request, "method", "GET"), path):
        raise DomainError(
            COMPLIANCE_REVIEWER_SCOPE,
            "Dieses Konto ist nur für die Freigabe der KYC-Wiedervorlage-Regel berechtigt.",
            http_status=status.HTTP_403_FORBIDDEN,
        )


def require_compliance_approver(current_user: User = Depends(get_current_user)) -> User:
    """Zweite Person fuer Compliance-Freigaben: Firmen-Admin oder die schmale
    Rolle ``compliance_reviewer`` (externe Compliance-Person)."""
    if current_user.role not in COMPLIANCE_APPROVER_ROLES:
        raise HTTPException(status_code=403, detail="Nur für Administratoren oder die Compliance-Freigabe.")
    return current_user


def require_admin(current_user: User = Depends(get_current_user)) -> User:
    """Administration. H-212 C-H212-956-01: im Einzelfirmenbetrieb (Tier 1/3,
    die Desktop-Installation) ausschliesslich der Firmen-Admin -- die
    Plattformrolle ``super_admin`` erbt die Firmen-Admin-API dort NICHT mehr
    (vorher seit Sprint T4 "Erweiterung von Admin"); sie hat ihren eigenen
    Bereich (``require_super_admin``: Provisioning, Schattenvergleich-Aggregat).
    Im Mehrfirmenbetrieb (strict_tenant_isolation) bleibt sie wie bisher
    zugelassen (Plattformbetreiber fuer installationsweite und globale Daten).

    K-30: ``require_admin`` allein reicht im Mehrfirmenbetrieb NICHT fuer
    Funktionen, die die ganze Installation betreffen (Logs, Sicherungen,
    Datenbank-Wartung, Demo-Systemfall, Marktdaten-Betrieb) -- diese Routen
    haengen an ``require_installation_operator``. Ob eine ``/admin``-Route
    firmengebunden oder installationsweit ist, haelt
    ``tests/fixtures/k30_installation_scope.json`` abschliessend fest."""
    if current_user.role == "admin" or _platform_operator_for_global_data(current_user):
        return current_user
    raise HTTPException(status_code=403, detail="Nur für Administratoren")


FIRM_STAFF_ROLES: tuple[str, ...] = tuple(r for r in STAFF_ROLES if r != "super_admin")


CLIENT_FLOW_READER_ROLES: tuple[str, ...] = ("admin", "advisor", "readonly", COMPLIANCE_REVIEWER_ROLE)


def require_client_flow_reader(current_user: User = Depends(get_current_user)) -> User:
    """H-212 C-H212-956-03/-05: wirksame Firmen-Laufzeitdaten des Kundenflusses
    (Produkte, rechtliche Angaben fuer die Kundeninformation, KYC-Wiedervorlage,
    Owner-Inhalte der Kundendokumente) -- Firmen-Admin, Beratung, Lesend und die
    Pruefperson (deren Zugriff zusaetzlich auf ihre Freigabepfade begrenzt ist).
    Nicht: Portfolio Management (keine Kundensicht); die Plattformrolle nur im
    Mehrfirmenbetrieb."""
    if current_user.role not in CLIENT_FLOW_READER_ROLES and not _platform_operator_for_global_data(current_user):
        raise HTTPException(status_code=403, detail="Nur für den Kundenfluss der Firma.")
    return current_user


PRODUCT_DATA_MANAGER_ROLES: tuple[str, ...] = ("admin", "portfolio_management")


def require_product_data_manager(current_user: User = Depends(get_current_user)) -> User:
    """H285-11 (Owner-Entscheid): Produktdaten der Firma pflegen -- Produkte
    erfassen/importieren/aendern, Positivliste, Kennungs-Mapping, Nachweis-
    ENTWUERFE erfassen und Preise aktualisieren. Firmen-Admin und Portfolio
    Management (im Mehrfirmenbetrieb zusaetzlich die Plattformrolle, wie bei
    ``require_admin``).

    Nicht hierueber: jede Freigabe (Eignungsregel, Produktnachweis -- weiter
    ``require_compliance_approver`` mit Vier-Augen-Regel), das Schliessen
    freigegebener Nachweise, Firmeneinstellungen, Benutzer, Schluessel, FX und
    globale Backfills (weiter ``require_admin`` bzw. die bisherigen Waechter).
    Globale Katalogzeilen bleiben im Mehrfirmenbetrieb dem Plattformbetreiber
    vorbehalten (``routers.review._may_write_global_catalog``)."""
    if current_user.role in PRODUCT_DATA_MANAGER_ROLES or _platform_operator_for_global_data(current_user):
        return current_user
    raise HTTPException(status_code=403, detail="Nur für Portfolio Management / Administratoren")


def require_product_catalog_reader(current_user: User = Depends(get_current_user)) -> User:
    """H285-11: Produktkatalog lesen -- der Kundenfluss (``require_client_flow_reader``)
    und neu das Portfolio Management, das den Katalog pflegt (weiter ohne Kundensicht)."""
    if current_user.role == "portfolio_management":
        return current_user
    return require_client_flow_reader(current_user)


def require_firm_staff(current_user: User = Depends(get_current_user)) -> User:
    """H-212 C-H212-956-01/-05: Lesen firmengebundener Laufzeitdaten (wirksame
    FX-Kurse u. a.) -- Personal einer Firma, nie Kunden-Logins; die
    Plattformrolle nur im Mehrfirmenbetrieb."""
    if current_user.role not in FIRM_STAFF_ROLES and not _platform_operator_for_global_data(current_user):
        raise HTTPException(status_code=403, detail="Nur für Mitarbeitende einer Firma.")
    return current_user


def require_super_admin(current_user: User = Depends(get_current_user)) -> User:
    """Sprint T4 (2026-06-08): Schutz fuer Tenant-Admin-Endpoints.

    Nur 'super_admin'-Role darf andere Tenants erstellen/verwalten.
    In Tier 1 + 3 ist dieser Endpoint deaktiviert via
    settings.tenant_admin_ui_enabled — siehe routers/tenants.py.
    """
    if current_user.role != "super_admin":
        raise HTTPException(
            status_code=403,
            detail="Nur für Super-Administratoren des Plattformbetriebs.",
        )
    return current_user


def require_advisor(current_user: User = Depends(get_current_user)) -> User:
    if current_user.role not in ("admin", "advisor"):
        raise HTTPException(status_code=403, detail="Keine Schreibberechtigung")
    return current_user


def _granted_global_writer(db, current_user: User) -> User:
    """H-222: autorisierter Schreiber globaler Referenzdaten -> Session markieren
    (der Bypass oeffnet sich nur fuer Flushes globaler Zeilen, siehe
    services.tenant_context.grant_global_reference_write)."""
    if isinstance(db, Session):
        grant_global_reference_write(db)
    return current_user


def require_portfolio_management(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> User:
    """2026-07-31 (CMA-Freigabe-Gate, Entscheid Auftraggeber): schmale, dedizierte
    Rolle fuer die Freigabe von Kapitalmarktannahmen (CapitalMarketAssumption.status
    "data_derived" -> "committee_approved"). admin/super_admin duerfen das
    weiterhin ebenfalls (Erweiterung, kein Ersatz) -- eine vollstaendige Bank-
    Rollenstruktur (Front/Backoffice/Portfoliomanagement systemweit) ist bewusst
    NICHT Teil dieses Gates, sondern ein separates, spaeteres Vorhaben.

    AUTH-TEN-04 (Codex-Audit 2026-08-25): CapitalMarketAssumption ist heute
    (echtes Per-Tenant-CMA ist ein separates, groesseres Architektur-Vorhaben --
    siehe Fachlogik-Notizen Gesamtvermoegens-Allokation/OPTIMIZER_MODE)
    effektiv ein GLOBALES/geteiltes Datum, keine Tenant-Ressource. Ein
    firmengebundener 'admin' durfte trotzdem via update_cma()/approve()
    JEDE Jurisdiktion/JEDEN tenant_id-Query-Parameter aendern/freigeben --
    in einer echten Multi-Tenant-Installation waere das eine Firma-A-aendert-
    globale-Daten-Luecke. In Tier-1 (kein strict_tenant_isolation) bleibt
    das Verhalten UNVERAENDERT -- der Bootstrap-Admin (role='admin', z.B.
    der reale Einzelplatz-Betreiber) verwaltet CMA dort weiterhin wie
    bisher, sonst waere er aus seiner eigenen Installation ausgesperrt."""
    if current_user.role == "portfolio_management" or _platform_operator_for_global_data(current_user):
        return _granted_global_writer(db, current_user)
    if current_user.role == "admin":
        from config import settings as _settings
        if not _effective_strict_tenant_isolation(_settings):
            return _granted_global_writer(db, current_user)
        raise HTTPException(
            status_code=403,
            detail="Globale Kapitalmarktannahmen erfordern Super-Admin oder Portfolio Management.",
        )
    raise HTTPException(status_code=403, detail="Nur für Portfolio Management / Administratoren")


def require_advisor_or_platform_scope_for_global_reference_data(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> User:
    """AUTH-TEN-06 (Codex-Audit 2026-08-25): FX-Kurse (models/fx_rate.py)
    sind GLOBAL -- sie wirken auf ALLE Tenants, nicht nur den des
    aendernden Users (siehe routers/fx_rates.py-Modul-Docstring/-Kommentar).
    require_advisor liess bisher JEDEN Berater (die niedrigste Schreib-
    Rolle, nicht einmal admin-only) diese globalen Kurse aendern -- in
    einer echten Multi-Tenant-Installation eine Firma-A-Berater-aendert-
    globale-Daten-Luecke.

    In einer echten Multi-Tenant-Installation (strict_tenant_isolation)
    ist das jetzt auf super_admin/portfolio_management beschraenkt (IC-/
    Reference-Writer-Rolle, analog require_portfolio_management fuer CMA).
    Tier-1 (kein strict_tenant_isolation) bleibt komplett unveraendert --
    FX-Pflege bleibt dort explizit eine Berater-Aufgabe (kein taeglicher
    Admin-Login noetig), wie im Modul-Docstring von routers/fx_rates.py
    dokumentiert.

    H285-10: der Berater passiert diese Sperre weiterhin, darf im Handler
    aber nur einen bestehenden Kurs unveraendert bestaetigen; eine
    Kursaenderung ist dem Admin vorbehalten (Portfolio Management: gesperrt,
    ``require_fx_rate_writer_role``)
    (services/currency/fx_rate_change.py)."""
    if current_user.role == "portfolio_management" or _platform_operator_for_global_data(current_user):
        return _granted_global_writer(db, current_user)
    if current_user.role in ("admin", "advisor"):
        from config import settings as _settings
        if not _effective_strict_tenant_isolation(_settings):
            return _granted_global_writer(db, current_user)
        raise HTTPException(
            status_code=403,
            detail="Globale FX-Kurse erfordern Super-Admin oder Portfolio Management.",
        )
    raise HTTPException(status_code=403, detail="Keine Schreibberechtigung")


def require_fx_rate_writer_role(current_user: User = Depends(get_current_user)) -> User:
    """Codex H-287 (B9): Wechselkurse bleiben dem Portfolio Management
    gesperrt -- in jeder Betriebsart. Die Masterliste (H-284 G) verlangt
    "FX gesperrt"; bis zu einem schriftlichen Owner-Entscheid gilt die
    strengere Matrix. Kurse aendert der Firmen-Admin (Mehrfirmenbetrieb: der
    Plattformbetrieb); die Beratung bestaetigt nur. Zusaetzliche Sperre VOR
    ``require_advisor_or_platform_scope_for_global_reference_data``."""
    if current_user.role == "portfolio_management":
        raise HTTPException(
            status_code=403,
            detail=("Wechselkurse ändert die Administration. Das Portfolio Management pflegt Produktdaten "
                    "und Preise, aber keine Wechselkurse."),
        )
    return current_user


def require_admin_or_platform_scope_for_global_reference_data(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> User:
    """AUTH-TEN-06 (Codex-Audit 2026-08-25): fuer Ops-Trigger auf denselben
    globalen FX-Referenzdaten (POST /admin/system/fx-rates/refresh-now),
    die bereits require_admin verlangten -- anders als die PUT-/fx-rates-
    Variante oben (die vorher require_advisor war) wird hier auf Tier-1
    KEINE neue Rolle hinzugefuegt (kein advisor-Zugriff auf einen Admin-Ops-
    Endpoint). Nur in einer echten Multi-Tenant-Installation
    (strict_tenant_isolation) wird firmengebundener 'admin' ausgeschlossen --
    dort braucht es super_admin (Plattformbetreiber).

    H-212 C-H212-956-01/-02: globale Schreib-/Backfill-Trigger nie fuer
    Portfolio Management (firmengebundene Rolle, mandantenuebergreifende
    Wirkung); die Plattformrolle nur im Mehrfirmenbetrieb."""
    if _platform_operator_for_global_data(current_user):  # H-212 C-H212-956-02: nie PM
        return _granted_global_writer(db, current_user)
    if current_user.role == "admin":
        from config import settings as _settings
        if not _effective_strict_tenant_isolation(_settings):
            return _granted_global_writer(db, current_user)
        raise HTTPException(
            status_code=403,
            detail="Globale Referenzdaten erfordern den Plattformbetreiber.",
        )
    raise HTTPException(status_code=403, detail="Nur für Administratoren")


def require_admin_global_reference_writer(
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> User:
    """H-224 (Sicherheits-Vollaudit, ASVS V4.1.3): Hausmatrix, Optimizer-Policy,
    Jurisdiktionsprofile und Home-Bias-Vorgaben sind GLOBAL (keine tenant_id).
    Baut auf ``require_admin`` auf (unveraenderte Rolle in Tier 1/3); im
    Mehrfirmenbetrieb (strict_tenant_isolation) darf nur der Plattformbetreiber
    schreiben -- ein Firmen-Admin aenderte sonst die Allokation ALLER Firmen."""
    if getattr(current_user, "role", None) != "super_admin" and _effective_strict_tenant_isolation(_config.settings):
        raise HTTPException(status_code=403, detail="Globale Referenzdaten erfordern den Plattformbetreiber.")
    return _granted_global_writer(db, current_user)


INSTALLATION_OPERATOR_REQUIRED_DETAIL = (
    "Diese Funktion betrifft die ganze Installation und ist im Mehrfirmenbetrieb "
    "dem Plattformbetreiber vorbehalten."
)


def is_installation_operator(current_user: User) -> bool:
    """K-30: darf dieses Konto Funktionen der ganzen Installation nutzen?

    Einzelfirmenbetrieb (Tier 1/3, Desktop): der Firmen-Admin betreibt die
    ganze Installation -- unveraendert. Mehrfirmenbetrieb
    (strict_tenant_isolation / Tier 2 / tenancy_mode=multi): ausschliesslich
    der Plattformbetreiber (``super_admin``), nie ein Firmen-Admin."""
    role = getattr(current_user, "role", None)
    if _effective_strict_tenant_isolation(_config.settings):
        return role == "super_admin"
    return role == "admin"


def require_installation_operator(current_user: User = Depends(require_admin)) -> User:
    """K-30 (Kaeuferpruefung H-282): EINE zentrale Sperre fuer alles, was nicht
    an eine Firma gebunden ist -- Anwendungs-Logs, Speicherorte, Sicherungen
    (Liste/Erstellen), Datenbank-Pruefung und -Optimierung, Support-Bundle,
    Demo-Systemfall (Anlegen/Loeschen) und der Betrieb der Marktdaten-/Preis-
    Pipeline. Baut auf ``require_admin`` auf (Rolle in Tier 1/3 unveraendert);
    im Mehrfirmenbetrieb 403 fuer den Firmen-Admin: ein Prozess, eine Logdatei,
    eine Datenbankdatei und ein Sicherungsordner gehoeren dort allen Firmen."""
    if not is_installation_operator(current_user):
        raise HTTPException(status_code=403, detail=INSTALLATION_OPERATOR_REQUIRED_DETAIL)
    return current_user


def require_price_pipeline_operator(current_user: User = Depends(require_product_data_manager)) -> User:
    """Integration K-30 x H285-11: Betrieb der Preis-Pipeline (Status,
    Zuordnungsluecken, Aktualisierung). Beide Pruefungen gelten zusammen:

    - H285-11 (Owner-Entscheid): im Einzelfirmenbetrieb pflegen Firmen-Admin
      UND Portfolio Management die Preise selbst.
    - K-30: die Pipeline liest und schreibt ohne Firmenfilter (Produkte aller
      Firmen, ein Scheduler). Im Mehrfirmenbetrieb darum ausschliesslich der
      Plattformbetreiber -- weder Firmen-Admin noch Portfolio Management.

    Zweite zentrale Installations-Sperre neben ``require_installation_operator``
    (dieselbe Meldung, dieselbe Einordnung ``installation`` in
    ``tests/fixtures/k30_installation_scope.json``)."""
    role = getattr(current_user, "role", None)
    if _effective_strict_tenant_isolation(_config.settings):
        allowed = is_installation_operator(current_user)
    else:
        allowed = role in PRODUCT_DATA_MANAGER_ROLES
    if not allowed:
        raise HTTPException(status_code=403, detail=INSTALLATION_OPERATOR_REQUIRED_DETAIL)
    return current_user


def require_audit_chain_verifier(current_user: User = Depends(get_current_user)) -> User:
    """H-865-2 (Pruefrunde #865): Kettenpruefung des Audit-Logs.

    Es gibt EINE globale Kette ueber alle Tenants (Singleton-Zaehler). Der
    Bericht enthaelt zwar keine Inhalte, aber Zaehler, Sequenznummern und
    Zeilen-IDs ueber ALLE Tenants. Darum dieselbe Rollenlogik wie fuer
    globale Referenzdaten (AUTH-TEN-06): super_admin immer; der firmen-
    gebundene 'admin' nur, solange die Installation nicht mandantenfaehig
    ist (Tier 1/3: er ist dort der Betreiber der ganzen Datenbank). In einer
    Multi-Tenant-Installation (strict_tenant_isolation) bleibt die Pruefung
    dem Plattformbetreiber vorbehalten. portfolio_management ist bewusst
    NICHT zugelassen (keine Betriebs-/Revisionsrolle)."""
    if current_user.role == "super_admin":
        return current_user
    if current_user.role == "admin":
        if not _effective_strict_tenant_isolation(_config.settings):
            return current_user
        raise HTTPException(
            status_code=403,
            detail="Die Prüfung der Audit-Kette umfasst alle Mandanten und erfordert Super-Admin.",
        )
    raise HTTPException(status_code=403, detail="Nur für Administratoren")


def require_reference_data_reader(current_user: User = Depends(get_current_user)) -> User:
    """REF-READ-001 (Codex-Audit 2026-09-05): House-Matrix-, Optimizer-Policy-,
    Building-Block- und CMA-Referenzdaten (routers/allocation.py:
    GET /house-matrix/{score}, GET /optimizer-policies/current,
    GET /building-blocks/current, GET /capital-market-assumptions/current)
    enthalten interne Berater-/IC-Notizen und den vollen Produktkatalog/
    Protokollformulierungen. Alle vier Endpoints haengen bisher an plain
    get_current_user OHNE Rollen-Check -- ein role='client'-Login konnte
    diese internen Daten lesen. Jede interne Rolle darf weiterhin lesen
    (kein Verhaltensbruch fuer den legitimen Berater-/Admin-Pfad); nur
    Client-Portal-User werden jetzt abgewiesen."""
    # H-212 C-H212-956-01: Plattformrolle nur im Mehrfirmenbetrieb
    if current_user.role in ("admin", "advisor", "portfolio_management") or _platform_operator_for_global_data(current_user):
        return current_user
    raise HTTPException(status_code=403, detail="Keine Leseberechtigung für Referenzdaten.")


def require_reference_package_reader(current_user: User = Depends(get_current_user)) -> User:
    """H-212: Uebersicht/Status der IC-Referenzpakete (Verwaltungsansicht) --
    Firmen-Admin und Portfolio Management; Berater lesen nur die wirksamen
    Laufzeitdaten (Policy/CMA), nicht die Paketverwaltung."""
    if current_user.role in ("admin", "portfolio_management") or _platform_operator_for_global_data(current_user):
        return current_user
    raise HTTPException(status_code=403, detail="Nur für Portfolio Management oder Administratoren.")


def _platform_operator_for_global_data(current_user: User) -> bool:
    """H-212 C-H212-956-01: die Plattformrolle pflegt globale Referenzdaten nur
    im Mehrfirmenbetrieb (dort gibt es keinen firmengebundenen Betreiber der
    ganzen Datenbank). Im Einzelfirmenbetrieb (Tier 1/3) verwalten Firmen-Admin
    bzw. Portfolio Management; die Plattformrolle bleibt dort aussen vor."""
    if current_user.role != "super_admin":
        return False
    return bool(_effective_strict_tenant_isolation(_config.settings))


def enforce_cma_cross_tenant_read_scope(current_user: User, tenant_id: Optional[str]) -> None:
    """REF-READ-001 (Codex-Audit 2026-09-05): GET /capital-market-assumptions/
    current nahm den caller-gelieferten tenant_id-Query-Parameter bisher
    ungeprueft entgegen -- jeder authentifizierte User konnte per
    tenant_id=<fremde-firma> deren private CMA-Tenant-Override-Zeile lesen
    (siehe services/jurisdiction/resolve.py::resolve_cma_for_jurisdiction()
    Tenant-Override-Suche). Gleiches Scoping-Prinzip wie
    require_portfolio_management (AUTH-TEN-04) und
    require_advisor_or_platform_scope_for_global_reference_data (AUTH-TEN-06):
    Tier-1 (kein strict_tenant_isolation) bleibt unveraendert -- der Bootstrap-
    Admin/Berater der Einzelplatz-Installation liest dort weiterhin
    firmenuebergreifend wie bisher (Backwards-Compat, siehe
    test_cma_jurisdiction_query_param.py::
    test_get_current_cma_de_tenant_override_takes_precedence). Nur in einer
    echten Multi-Tenant-Installation (strict_tenant_isolation) muss ein
    tenant_id-Parameter, der vom eigenen Tenant abweicht, Super-Admin oder
    Portfolio Management erfordern."""
    if not tenant_id:
        return
    if current_user.role in ("super_admin", "portfolio_management"):
        return
    own_tenant_id = _resolve_tenant_id_for_user(current_user)
    if str(tenant_id) == str(own_tenant_id):
        return
    if not _effective_strict_tenant_isolation(settings):
        return
    raise HTTPException(
        status_code=403,
        detail="Kapitalmarktannahmen eines anderen Tenants erfordern Super-Admin oder Portfolio Management.",
    )


def has_global_client_access(current_user: User) -> bool:
    """Sicht auf alle Kunden der eigenen Firma (Mandantenfilter gilt weiter).

    ROL-04 (CTO-Entscheid H-180): ``readonly`` ist die firmenweite Lesesicht --
    wie der Admin, aber ohne jedes Schreibrecht. Das Schreibverbot setzt
    ``_enforce_readonly_scope`` zentral in ``get_current_user`` durch, nicht
    die Sichtbarkeit. ``portfolio_management`` bleibt ohne Kundensicht."""
    return current_user.role in GLOBAL_CLIENT_READ_ROLES


def strict_tenant_isolation_active() -> bool:
    """A1201 P3-6: effektive strikte Mandantentrennung der laufenden
    Konfiguration (fuer Dienste, die selbst keine Konfiguration lesen)."""
    return bool(_effective_strict_tenant_isolation(_config.settings))


def _effective_strict_tenant_isolation(settings_obj) -> bool:
    """rls-1 (2026-07-19): effektive strikte Mandanten-Trennung. True wenn der
    Flag explizit gesetzt ist ODER das Deployment mandantenfaehig ist
    (deployment_tier=='tier2' bzw. tenancy_mode=='multi') — damit ein Multi-
    Tenant-Setup NIE versehentlich ohne Strict-Isolation laeuft (auch ausserhalb
    staging/production, wo der config-Validator es ohnehin erzwingt). Tier1 /
    single-tenant bleibt unveraendert (kein Zwang, BC fuer NULL-tenant-Rows)."""
    if getattr(settings_obj, "strict_tenant_isolation", False):
        return True
    tier = str(getattr(settings_obj, "deployment_tier", "") or "").strip().lower()
    mode = str(getattr(settings_obj, "tenancy_mode", "") or "").strip().lower()
    return tier == "tier2" or mode == "multi"


def tenant_id_for_new_record(user) -> Optional[str]:
    """KN3-B / N-917R2-01: Mandant fuer neu angelegte eigene Datensaetze
    (Kunde, Protokoll-Baustein ...).

    Bisher erbte ein neuer Kunde nur ``user.tenant_id``. Der Bootstrap-Admin
    einer frischen Installation hatte keinen, also entstanden Kunde und
    (abgeleitet) Positionen mit ``tenant_id = NULL``; erst der Start-Backfill
    (``database.ensure_tenant_backfill``) zog sie beim naechsten Start auf
    ``'main'`` -- per Roh-SQL nach der Versiegelung, was jede in der ersten
    Sitzung publizierte Allokation entwertete. Jetzt wird schon beim Anlegen
    derselbe Wert geschrieben, den der Backfill spaeter setzen wuerde: im
    Einzelmandanten-Betrieb (gleicher Guard wie der Backfill) der Default-
    Mandant. Im Mehrmandanten-Betrieb wird nie geraten (``None`` bleibt
    ``None``, wie beim Backfill)."""
    raw = getattr(user, "tenant_id", None)
    if not (raw and isinstance(raw, str) and raw.strip()) and _effective_strict_tenant_isolation(settings):
        return None
    # Eigener Mandant, sonst der Default-Mandant (dieselbe Aufloesung wie Login/Token).
    return _resolve_tenant_id_for_user(user)


def require_tenant_for_new_record(user, what: str) -> str:
    """H-222 (PostgreSQL-Ende-zu-Ende-Lauf): Im Mehrmandanten-Betrieb liefert
    ``tenant_id_for_new_record`` fuer ein Konto ohne Mandant ``None``. Ein
    mandantenpflichtiger Datensatz ohne Mandant war unter SQLite eine fuer alle
    Firmen unsichtbare Waise und brach unter PostgreSQL-RLS mit 500 ab. Jetzt
    typisiert gesperrt: zuerst das Konto einer Firma zuordnen."""
    return assert_record_tenant(tenant_id_for_new_record(user), what)


def assert_record_tenant(tenant_id: Optional[str], what: str) -> Optional[str]:
    """Gemeinsame Sperre (Ersatzpruefung H-222 P2): im Mehrmandanten-Betrieb nie
    ein mandantenpflichtiger Datensatz ohne Mandant. Im Einzelmandanten-Betrieb
    unveraendert (der Wert wird durchgereicht)."""
    if tenant_id is None and _effective_strict_tenant_isolation(settings):
        raise DomainError(
            ReasonCode.RECORD_TENANT_REQUIRED,
            f"{what} braucht einen Mandanten: Dieses Konto ist keiner Firma zugeordnet "
            "(Mehrmandanten-Betrieb). Bitte das Konto zuerst einer Firma zuordnen.",
            http_status=status.HTTP_409_CONFLICT,
        )
    return tenant_id


def _apply_tenant_filter_to_client_query(query, current_user: User, *, is_global_access: bool = False):
    """Sprint T3 (2026-06-08): Erweitert eine Client-Query um tenant_id-Filter.

    Backwards-Compat-Regeln:
    - User OHNE tenant_id (Legacy): KEIN Filter (alte Behavior)
    - User MIT tenant_id: Filter auf gleichen tenant_id ODER Client.tenant_id IS NULL
      (Pre-T1-Daten ohne Tenant gelten als 'main', siehe T2)

    Damit ist Tier 2 (Shared-Cloud) sicher: Berater aus Firma A sieht nie
    Clients von Firma B. Tier 1 (Self-Hosted) wo nur ein Tenant 'main'
    existiert: kein Sicherheits-Verlust.

    is_global_access (TEN-COMP-001, Codex-Audit 2026-08-27): True nur, wenn
    der Aufrufer KEINEN vorgelagerten Client.advisor_id-Ownership-Filter
    angewendet hat (has_global_client_access()==True, z.B. role='admin').
    Fuer einen regulaeren Berater ist advisor_id==current_user.id bereits
    die primaere Sicherheitsgrenze -- eine fehlende tenant_id AUF DIESEM
    Berater leakt dadurch nichts (er sieht ohnehin nur seine EIGENEN
    Clients, unabhaengig vom tenant_id-Wert). Fuer globalen Zugriff (kein
    advisor_id-Filter) ist die tenant_id-Pruefung dagegen die EINZIGE
    Sicherheitsgrenze -- dort muss eine fehlende tenant_id im Strict-Modus
    fail-closed behandelt werden (der urspruengliche Audit-Repro nutzte
    genau diesen globalen Zugriffspfad).
    """
    user_tid = getattr(current_user, "tenant_id", None)
    from sqlalchemy import false, or_
    from config import settings as _settings
    if not user_tid or not str(user_tid).strip():
        # TEN-COMP-001: eine fehlende/leere tenant_id darf im Strict-Modus bei
        # GLOBALEM Zugriff (kein advisor_id-Filter vorgelagert) NIE mehr
        # sehen lassen als eine gesetzte -- bisher wurde hier VOR dem
        # Strict-Check "kein Filter" (= alles sichtbar) zurueckgegeben.
        if is_global_access and _effective_strict_tenant_isolation(_settings):
            return query.filter(false())
        return query  # advisor_id-scoped ODER Non-Strict: kein zusaetzlicher Filter
    user_tid_clean = str(user_tid).strip()
    # E1 (2026-06-14): Strict-Modus -> NUR exakter Tenant-Match (NULL unsichtbar).
    if _effective_strict_tenant_isolation(_settings):
        return query.filter(Client.tenant_id == user_tid_clean)
    # BC: Client.tenant_id == user_tid OR Client.tenant_id IS NULL (Pre-T1 = 'main').
    return query.filter(
        or_(Client.tenant_id == user_tid_clean, Client.tenant_id.is_(None))
    )


def _apply_tenant_filter_to_mandate_query(query, current_user: User, *, is_global_access: bool = False):
    """Sprint T3 (2026-06-08): Erweitert eine Mandate-Query um tenant_id-Filter.

    Mandate-Query MUSS bereits einen JOIN auf Client haben (siehe
    get_mandate_for_user_or_404). Filter wird auf Mandate.tenant_id
    angewendet — Mandate IST die Authoritative-Tenant-Ebene fuer Daten.

    is_global_access: siehe identischer Docstring-Absatz in
    _apply_tenant_filter_to_client_query() (TEN-COMP-001, Codex-Audit
    2026-08-27).
    """
    user_tid = getattr(current_user, "tenant_id", None)
    from sqlalchemy import false, or_
    from config import settings as _settings
    if not user_tid or not str(user_tid).strip():
        # TEN-COMP-001: siehe identischer Kommentar in
        # _apply_tenant_filter_to_client_query() -- fail-closed im Strict-
        # Modus NUR bei globalem Zugriff (kein advisor_id-Filter vorgelagert).
        if is_global_access and _effective_strict_tenant_isolation(_settings):
            return query.filter(false())
        return query
    user_tid_clean = str(user_tid).strip()
    if _effective_strict_tenant_isolation(_settings):
        return query.filter(Mandate.tenant_id == user_tid_clean)
    return query.filter(
        or_(Mandate.tenant_id == user_tid_clean, Mandate.tenant_id.is_(None))
    )


def get_client_for_user_or_404(client_id: str, db: Session, current_user: User) -> Client:
    query = db.query(Client).filter(
        Client.id == client_id,
        Client.deleted_at.is_(None),
    )
    is_global_access = has_global_client_access(current_user)
    if not is_global_access:
        query = query.filter(Client.advisor_id == current_user.id)
    # Sprint T3: Tenant-Scoping (zusaetzlich zum advisor_id-Filter)
    query = _apply_tenant_filter_to_client_query(query, current_user, is_global_access=is_global_access)
    client = query.first()
    if not client:
        raise HTTPException(status_code=404, detail="Kunde nicht gefunden")
    return client


def get_accessible_client_ids(db: Session, current_user: User) -> list[str]:
    query = db.query(Client.id).filter(Client.deleted_at.is_(None))
    is_global_access = has_global_client_access(current_user)
    if not is_global_access:
        query = query.filter(Client.advisor_id == current_user.id)
    # Sprint T3: Tenant-Scoping
    query = _apply_tenant_filter_to_client_query(query, current_user, is_global_access=is_global_access)
    return [row[0] for row in query.all()]


def get_mandate_for_user_or_404(mandate_id: str, db: Session, current_user: User) -> Mandate:
    query = (
        db.query(Mandate)
        .join(Client, Client.id == Mandate.client_id)
        .filter(
            Mandate.id == mandate_id,
            Mandate.deleted_at.is_(None),
            Client.deleted_at.is_(None),
        )
    )
    is_global_access = has_global_client_access(current_user)
    if not is_global_access:
        query = query.filter(Client.advisor_id == current_user.id)
    # Sprint T3: Tenant-Scoping auf Mandate-Ebene (Authoritative)
    query = _apply_tenant_filter_to_mandate_query(query, current_user, is_global_access=is_global_access)
    mandate = query.first()
    if not mandate:
        raise HTTPException(status_code=404, detail="Mandat nicht gefunden")
    return mandate


def get_accessible_mandate_ids(db: Session, current_user: User) -> list[str]:
    query = (
        db.query(Mandate.id)
        .join(Client, Client.id == Mandate.client_id)
        .filter(
            Mandate.deleted_at.is_(None),
            Client.deleted_at.is_(None),
        )
    )
    is_global_access = has_global_client_access(current_user)
    if not is_global_access:
        query = query.filter(Client.advisor_id == current_user.id)
    # Sprint T3: Tenant-Scoping
    query = _apply_tenant_filter_to_mandate_query(query, current_user, is_global_access=is_global_access)
    return [row[0] for row in query.all()]


# ---------------------------------------------------------------------------
# Sprint T2 (2026-06-08): Tenant-Aware Auth-Helpers.
# ---------------------------------------------------------------------------


# Eindeutigkeit von Benutzerkonten -- eine Regel fuer Anlegen, Einladen, Aendern.
#
# Befund (Kaeuferpruefung H-282, Nachtrag): ``POST /users`` pruefte den
# Benutzernamen nur gegen NICHT geloeschte Konten des sichtbaren Mandanten. Die
# Datenbank verlangt ihn aber systemweit eindeutig (``users.username UNIQUE``,
# auch fuer geloeschte Zeilen) -- der Name eines zurueckgezogenen oder fremden
# Kontos lief deshalb als ``IntegrityError`` in einen 500. Die E-Mail-Adresse
# wurde gar nicht geprueft: zwei Konten derselben Firma konnten dieselbe Adresse
# tragen; der Passwort-Reset per E-Mail blieb dann fuer beide stumm und jede
# Vier-Augen-Pruefung hielt sie fuer dieselbe Person.
#
# Geltungsbereich, wie Modell und Datenbank ihn festlegen:
#   * Benutzername: systemweit, einschliesslich geloeschter Konten.
#   * E-Mail: innerhalb der Firma des Kontos (nicht geloeschte Konten, ohne
#     Gross-/Kleinschreibung und Rand-Leerzeichen). Codex H-287: derselbe
#     Vertrag steht als Index ux_users_email_firm_active in allen drei
#     Schemaquellen (core/db_integrity.py); der fruehere globale
#     SQLite-Index widersprach dem.
#     Ueber Firmengrenzen hinweg wird NICHT geprueft -- sonst erfuehre ein
#     Firmen-Admin, welche Adressen eine andere Firma verwendet.
USERNAME_TAKEN_MESSAGE = "Benutzername bereits vergeben"
EMAIL_TAKEN_MESSAGE = (
    "Diese E-Mail-Adresse wird in Ihrer Firma bereits von einem anderen Benutzerkonto verwendet."
)


def normalize_email(value) -> str:
    return str(value or "").strip().lower()


def username_taken(db: Session, username: str) -> bool:
    """Systemweit und einschliesslich geloeschter Konten -- genau der
    Geltungsbereich des UNIQUE-Index. Ausdrueckliche Operator-Abfrage, weil
    die Mandantensicht (PostgreSQL RLS) fremde Zeilen ausblendet."""
    with operator_bypass(db):
        return db.query(User.id).filter(User.username == username).first() is not None


def email_taken(db: Session, email, tenant_id: Optional[str], *, strict: bool,
                exclude_user_id: Optional[str] = None) -> bool:
    """True, wenn ein anderes, nicht geloeschtes Konto derselben Firma die
    Adresse traegt. Ohne strikte Mandantentrennung zaehlen -- wie in der
    Benutzerliste -- auch Konten ohne Firma dazu."""
    wanted = normalize_email(email)
    if not wanted:
        return False
    tenant = str(tenant_id or "").strip()
    without_tenant = or_(User.tenant_id.is_(None), func.trim(User.tenant_id) == "")
    if not tenant and not strict:
        # Ohne strikte Trennung zieht der Start firmenlose Konten nach 'main'
        # (ensure_tenant_backfill) -- die Adresse muss auch dort frei sein.
        # _resolve_tenant_id_for_user(None) = Standardfirma ('main').
        scope = or_(without_tenant, User.tenant_id == _resolve_tenant_id_for_user(None))
    elif not tenant:
        scope = without_tenant
    elif strict:
        scope = User.tenant_id == tenant
    else:
        scope = or_(User.tenant_id == tenant, without_tenant)
    query = db.query(User.id).filter(
        User.deleted_at.is_(None), scope, func.lower(func.trim(User.email)) == wanted,
    )
    if exclude_user_id:
        query = query.filter(User.id != exclude_user_id)
    # Der Mandantenfilter steht ausdruecklich in der Abfrage (auch fuer ein
    # Betreiberkonto, das fuer eine andere Firma anlegt).
    with operator_bypass(db):
        return query.first() is not None


def assert_username_free(db: Session, username: str) -> None:
    if username_taken(db, username):
        raise HTTPException(status_code=409, detail=USERNAME_TAKEN_MESSAGE)


def assert_email_free(db: Session, email, tenant_id: Optional[str], *, strict: bool,
                      exclude_user_id: Optional[str] = None) -> None:
    if email_taken(db, email, tenant_id, strict=strict, exclude_user_id=exclude_user_id):
        raise HTTPException(status_code=409, detail=EMAIL_TAKEN_MESSAGE)


def get_current_tenant_id(
    credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme),
) -> str:
    """Sprint T2 (2026-06-08): Extrahiert tenant_id aus dem JWT-Claim.

    Reihenfolge:
    1. JWT-Claim 'tid' (gesetzt durch issue_token_for_user)
    2. Fallback: 'main' (Backwards-Compat fuer Tokens ohne tid)

    Validiert die JWT-Signatur + Expiration. Bei ungueltigem Token: 401.

    Verwendung in Routern wenn DIREKT die Tenant-ID gebraucht wird ohne
    das volle User-Objekt zu laden — z.B. fuer Cross-Tenant-Leak-Tests
    oder Admin-Endpoints.

    Normalweise reicht `Depends(get_current_user)` und dann auf
    `_resolve_tenant_id_for_user(user)` zugreifen.

    ⚠️ WARNUNG (2026-07-25, Generalaudit, Wave 11 JWT-Fork): diese Funktion
    laedt den User NICHT aus der DB — sie prueft daher WEDER
    `token_revoked_before` (Logout-/Passwortwechsel-Widerruf, AUTH-04) NOCH
    `is_active`/`deleted_at`. NIEMALS als alleinige Auth-Dependency eines
    Endpoints verwenden (`Depends(get_current_tenant_id)` statt
    `Depends(get_current_user)`) — das wuerde die gesamte Revocation-
    Mechanik lautlos umgehen (ein per Logout widerrufenes Token bliebe
    bis zum Ablauf gueltig). Aktuell (Stand Audit) wird diese Funktion in
    KEINEM Router als Dependency genutzt — nur fuer Faelle, wo zusaetzlich
    zu `get_current_user` bereits geprueft wurde.
    """
    from models.tenant import DEFAULT_TENANT_ID

    token = credentials.credentials
    try:
        payload = decode_access_token(token)
        try:
            exp_ts = float(payload.get("exp"))
        except (TypeError, ValueError):
            raise HTTPException(status_code=401, detail="Token ungültig")
        if exp_ts <= datetime.now(timezone.utc).timestamp():
            raise HTTPException(status_code=401, detail="Token abgelaufen")
        tid = payload.get("tid")
        if tid and isinstance(tid, str) and tid.strip():
            return tid.strip()
        return DEFAULT_TENANT_ID
    except PyJWTError:
        raise HTTPException(status_code=401, detail="Token ungültig")


def user_tenant_id(user: User) -> str:
    """Convenience: tenant_id eines Users (mit 'main'-Fallback).

    Identisch zu _resolve_tenant_id_for_user aber als Public-API
    fuer Repository-Layer (Sprint T3).
    """
    return _resolve_tenant_id_for_user(user)


# ---------------------------------------------------------------------------
# Sprint U-36 (2026-06-06): Client-Portal Auth-Layer.
# ---------------------------------------------------------------------------

def require_client(current_user: User = Depends(get_current_user)) -> User:
    """Akzeptiert NUR role='client' (Kunden-Login). Verweigert advisor/admin.

    Genutzt vom /client-portal-Router damit Advisor/Admins nicht
    versehentlich den Read-Only-Kunden-Pfad ausprobieren — die echte
    Berater-Sicht hat ihren eigenen Endpoint-Stack.
    """
    if current_user.role != "client":
        raise HTTPException(
            status_code=403,
            detail="Diese Funktion ist nur für Kunden-Logins erreichbar.",
        )
    return current_user


def get_linked_client_for_user_or_404(user: User, db: Session) -> Client:
    """Fetcht den 1:1-verlinkten Client fuer einen role='client'-User.

    Raises 404 wenn keine Linkage existiert oder der Client geloescht
    wurde — dann sieht der Client-User absichtlich nichts (kein Leak
    durch fehlerhafte Linkage).
    """
    from models.client_login import ClientLogin

    link = (
        db.query(ClientLogin)
        .filter(
            ClientLogin.user_id == user.id,
            ClientLogin.is_active == 1,
        )
        .first()
    )
    if not link:
        raise HTTPException(
            status_code=404,
            detail="Kein Kunden-Datensatz mit diesem Login verknüpft.",
        )
    client = (
        db.query(Client)
        .filter(
            Client.id == link.client_id,
            Client.deleted_at.is_(None),
        )
        .first()
    )
    if not client:
        raise HTTPException(
            status_code=404,
            detail="Kunden-Datensatz nicht mehr verfügbar.",
        )
    # E1 (2026-06-14): Defense-in-depth — die 1:1-Linkage allein darf NICHT
    # genuegen. Wenn die tenant_id des Client-Users und des Clients beide
    # gesetzt sind und sich unterscheiden, ist das eine tenant-uebergreifende
    # (fehlerhafte/boesartige) Verknuepfung -> 404 statt Leak. Im Strict-Modus
    # wird die Trennung zusaetzlich strikt verlangt.
    _utid = getattr(user, "tenant_id", None)
    _ctid = getattr(client, "tenant_id", None)
    _utid_s = str(_utid).strip() if _utid is not None else ""
    _ctid_s = str(_ctid).strip() if _ctid is not None else ""
    if _utid_s and _ctid_s and _utid_s != _ctid_s:
        raise HTTPException(status_code=404, detail="Kunden-Datensatz nicht verfügbar.")
    try:
        from config import settings as _settings
        if _effective_strict_tenant_isolation(_settings):
            # TEN-COMP-001 (Codex-Audit 2026-08-27): der Check oben griff nur,
            # wenn _utid_s WAHR war -- ein Client-Portal-User OHNE tenant_id
            # (NULL/leer) umging damit im Strict-Modus die Trennung komplett,
            # statt strenger behandelt zu werden als ein User MIT tenant_id.
            # Fail-closed: im Strict-Modus verlangt jede Linkage eine
            # uebereinstimmende, nicht-leere tenant_id auf BEIDEN Seiten.
            if not _utid_s or not _ctid_s or _utid_s != _ctid_s:
                raise HTTPException(status_code=404, detail="Kunden-Datensatz nicht verfügbar.")
    except HTTPException:
        raise
    except Exception:
        pass
    return client


# Aus routers/auth.py bzw. routers/clients.py hierher verschoben (Architektur-
# Ratsche: Router importieren keine Router); dort unter dem alten Namen
# weiter importiert.
# K-13 (Kaeuferpruefung H-282): die EINE Stelle, die die Client-IP bestimmt.
# Massgeblich ist die Gegenstelle der TCP-Verbindung. X-Forwarded-For zaehlt
# nur, wenn genau diese Gegenstelle in settings.trusted_proxies steht
# (Werkseinstellung leer: Desktop und Server ohne Proxy vertrauen dem Header
# nie). Vorher galt der Header in zwei Faellen ungeprueft:
# - uvicorn uebernimmt ihn in der Werkseinstellung (proxy_headers an,
#   forwarded_allow_ips=127.0.0.1) von jeder lokalen Gegenstelle direkt in
#   scope["client"] -- auf dem Desktop ist JEDE Gegenstelle lokal;
# - trusted_proxy_count zaehlte nur Eintraege ab, ohne zu pruefen, WER die
#   Anfrage eingeliefert hat.
# Ersatzwert bei nicht belegbarer Gegenstelle: bewusst EIN fester Wert -- alle
# solchen Anfragen teilen sich einen Drossel-Schluessel (schliessend), niemand
# waehlt sich einen eigenen.
UNVERIFIED_PEER = "unverifiziert"
_client_ip_logger = logging.getLogger(__name__)


@lru_cache(maxsize=8)
def _trusted_proxy_networks(raw: str) -> tuple:
    try:
        return _config.parse_trusted_proxies(raw)
    except ValueError:
        # Beim Start validiert; zur Laufzeit untergeschobener Unsinn vertraut niemandem.
        return ()


def _parse_ip(value: str | None):
    text = str(value or "").strip()
    if not text:
        return None
    if text.startswith("["):  # "[2001:db8::1]:443"
        text = text[1:].split("]", 1)[0]
    elif text.count(":") == 1:  # "203.0.113.7:51234"
        text = text.split(":", 1)[0]
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return None
    mapped = getattr(address, "ipv4_mapped", None)
    return mapped if mapped is not None else address


def _is_trusted_proxy(address, networks: tuple) -> bool:
    return any(address.version == network.version and address in network for network in networks)


def extract_client_ip(request: Request) -> str:
    """Vertrauenswuerdige Client-IP fuer Drossel-Schluessel und Auditprotokoll.

    Hinter konfigurierten Proxies wird X-Forwarded-For von rechts gelesen und
    der erste Eintrag genommen, der KEIN vertrauenswuerdiger Proxy ist: alles
    links davon kann der Aufrufer frei erfinden."""
    client = getattr(request, "client", None)
    peer_host = str(getattr(client, "host", "") or "")
    if not peer_host:
        return ""
    if getattr(client, "port", None) == 0:
        # Kein TCP-Verbindungspartner hat Quellport 0. uvicorns
        # ProxyHeadersMiddleware setzt ihn, wenn sie scope["client"] aus
        # X-Forwarded-For ueberschrieben hat (Start ohne --no-proxy-headers):
        # die Adresse stammt dann aus dem Header, die echte Gegenstelle ist
        # verloren. Nie als IP weiterreichen.
        _client_ip_logger.warning(
            "Client-IP nicht belegbar: Proxy-Header wurden vor der Anwendung ausgewertet "
            "(uvicorn ohne --no-proxy-headers gestartet?)."
        )
        return UNVERIFIED_PEER
    networks = _trusted_proxy_networks(str(getattr(_config.settings, "trusted_proxies", "") or ""))
    peer = _parse_ip(peer_host)
    if not networks or peer is None or not _is_trusted_proxy(peer, networks):
        return peer_host
    forwarded_for = str(request.headers.get("x-forwarded-for") or "")
    for hop in reversed([h.strip() for h in forwarded_for.split(",") if h.strip()]):
        address = _parse_ip(hop)
        if address is None:
            # Vom vertrauenswuerdigen Proxy angehaengt waere es eine Adresse;
            # Unlesbares nicht ins Auditprotokoll uebernehmen.
            return peer_host
        if not _is_trusted_proxy(address, networks):
            return str(address)
    return peer_host


def get_client_for_erasure_or_404(client_id: str, db: Session, current_user: User) -> Client:
    """Lookup fuer DSG-Art.-32-Erasure: bewusst OHNE deleted_at-Filter
    (im Unterschied zu get_client_for_user_or_404) -- eine Loeschungs-
    anfrage trifft haeufig gerade einen bereits (soft-)geloeschten
    Kunden, dessen Personendaten trotzdem noch vollstaendig in der DB
    liegen. Tenant-Scoping bleibt bestehen (kein globaler Admin darf
    Kunden eines fremden Tenants anonymisieren).

    Kontrollrunde 2026-09-24: _apply_tenant_filter_to_client_query() wurde
    bisher OHNE is_global_access aufgerufen (impliziter Default False) --
    diese Query hat aber, anders als get_client_for_user_or_404(), NIE
    einen vorgelagerten advisor_id-Filter. Die Funktion interpretiert
    is_global_access=False als "schon durch einen anderen Filter
    eingeschraenkt" und gibt bei fehlender/leerer tenant_id (z.B. der
    Bootstrap-Admin jeder frischen Installation, tenant_id=None) die Query
    UNGEFILTERT zurueck -- der TEN-COMP-001-Fail-Closed-Pfad (Strict-Modus
    + is_global_access=True -> false()) griff dadurch fuer die Erasure NIE.
    Ein role='admin'-User ohne tenant_id konnte so im Strict-Modus (Tier-2)
    Kunden EINES FREMDEN TENANTS unwiderruflich anonymisieren. Jetzt
    identisch zu get_client_for_user_or_404() aufgeloest."""
    query = db.query(Client).filter(Client.id == client_id)
    is_global_access = has_global_client_access(current_user)
    if not is_global_access:
        query = query.filter(Client.advisor_id == current_user.id)
    query = _apply_tenant_filter_to_client_query(query, current_user, is_global_access=is_global_access)
    client = query.first()
    if not client:
        raise HTTPException(status_code=404, detail="Kunde nicht gefunden")
    return client
