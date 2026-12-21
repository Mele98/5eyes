import hashlib
import logging
import secrets
import threading
from types import SimpleNamespace as _SimpleNamespace

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session
from datetime import datetime, timezone, timedelta
from config import settings as _cfg
from database import get_db, new_uuid
from models.bootstrap_lock import BootstrapLock
from models.tenant import Tenant
from models.users import User, AdviserRegistration
from schemas.users import (
    password_policy_violation,
    AdviserRegistrationCreate, AdviserRegistrationResponse, BootstrapAdminRequest,
    BootstrapStatusResponse, InviteAccept, InviteCreate, InvitePreview, InviteResponse,
    LoginRequest, RefreshTokenRequest, TokenResponse, UserCompromise, UserCreate, UserPasswordReset,
    UserUpdate, UserResponse,
)
from services.auth import (
    hash_password, verify_password, create_access_token,
    get_current_account, get_current_user, require_admin, COMPLIANCE_REVIEWER_ROLE, CREDENTIALS_SET_BY_SELF,
    find_user_for_authentication, any_active_user_exists, bind_session_to_account, set_operator_bypass,
    find_user_for_password_reset, assert_record_tenant, checked_tenant_for_account,
    USERNAME_TAKEN_MESSAGE, EMAIL_TAKEN_MESSAGE, assert_email_free, assert_username_free,
    assert_client_credentials_self_set, CLIENT_ROLE,
    short_user_agent,
    _effective_strict_tenant_isolation, tenant_access_block_reason, tenant_id_for_new_record,
    extract_client_ip as _extract_client_ip,
)
from services.login_guard import log_reference, login_attempt_guard, run_startup_probe  # noqa: F401 -- run_startup_probe: Re-Export fuer main.py (Lifespan)
from services.audit import log
from services.password_audit import needs_rehash
from services.totp import (
    generate_secret, provisioning_uri, qr_svg_data_uri, match_counter as totp_match_counter,
)
from services.totp_secret_storage import (
    TotpSecretStorageError,
    load_totp_secret,
    store_totp_secret,
)
from services.mailer import mail_configured, send_compromise_notice_email, send_invite_email, send_password_reset_email
from services.quota import assert_within_quota
from services.refresh_tokens import (
    RefreshTokenReuseDetected, issue_refresh_token, revoke_all_for_user, rotate_refresh_token,
)
from services.account_recovery import (
    ensure_account_recovery_columns, generate_recovery_codes, consume_recovery_code,
    remaining_recovery_codes, issue_reset_token, reset_token_valid, clear_reset_token,
)
from sqlalchemy import Integer as _sa_Integer, cast as _sa_cast, or_, update as _sa_update
from sqlalchemy.exc import IntegrityError
from core.db_integrity import is_user_email_unique_violation, raise_if_check_violation
from core.reason_codes import ReasonCode
from pydantic import BaseModel as _BaseModel


class _TwoFAReauthRequest(_BaseModel):
    """H-219 C-G1-20 (SG1-G4): Faktorverwaltung nur mit frischer Wiederanmeldung --
    aktuelles Passwort plus gueltiger Code; ein Access-Token allein genuegt nicht."""
    code: str
    current_password: str


router = APIRouter(prefix="/auth", tags=["Auth"])
users_router = APIRouter(prefix="/users", tags=["Benutzer"])


logger = logging.getLogger(__name__)

# AUDIT-FIX 2026-10-23 (TOTP-Speicher fail-closed): verstaendliche Antworten,
# wenn das TOTP-Secret nicht ver-/entschluesselt werden kann. Nie mit Secret.
_TOTP_SETUP_UNAVAILABLE_DETAIL = (
    "2FA-Einrichtung derzeit nicht möglich – Schlüsselkonfiguration prüfen."
)
_TOTP_VERIFY_UNAVAILABLE_DETAIL = (
    "2FA-Prüfung derzeit nicht möglich – Schlüsselkonfiguration prüfen "
    "(Administrator kontaktieren; Recovery-Codes bleiben beim Login nutzbar)."
)


def _totp_storage_http_error(
    exc: TotpSecretStorageError, *, user, context: str, detail: str,
    request: Request | None = None,
) -> HTTPException:
    """Protokolliert einen TOTP-Speicherfehler (ohne Secret) und liefert die
    passende 503-Antwort. `reason_code` steht im Header X-2FA-Error."""
    logger.error(
        "2FA-Secret-Speicher nicht verfuegbar | context=%s reason=%s user_id=%s "
        "tenant_id=%s request_id=%s",
        context, exc.reason_code, getattr(user, "id", "?"),
        getattr(user, "tenant_id", None),
        getattr(getattr(request, "state", None), "request_id", "n/a"),
    )
    return HTTPException(
        status_code=503, detail=detail, headers={"X-2FA-Error": exc.reason_code},
    )


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"




def _bootstrap_required(db: Session) -> bool:
    return not any_active_user_exists(db)


# AUTH-05 (Mega-Audit 2026-08-04): TOCTOU-Race fuer "genau 1 Bootstrap-Admin".
# _bootstrap_required() (Check) und das anschliessende db.add(admin)+commit()
# (Write) sind zwei getrennte Schritte -- zwei nahezu gleichzeitige POST
# /auth/bootstrap-admin-Requests koennten beide den Check bestehen, bevor
# irgendeiner committet, und wuerden dann zwei "erste" Admins anlegen. Dieser
# Lock serialisiert den Check+Write-Block INNERHALB eines Prozesses (Tier-1:
# Electron spawnt genau einen Backend-Prozess -- deckt den realistischen Fall
# vollstaendig ab). Deckt NICHT mehrere Worker-Prozesse hinter einem
# Load-Balancer ab (Tier-2/3) -- siehe AUTH-TEN-08 (Teil 2) unten fuer den
# zusaetzlichen DB-seitigen Singleton, der genau diese Luecke schliesst.
_bootstrap_admin_lock = threading.Lock()


def _refuse_local_human_login(user: User | None = None) -> None:
    """H-226 B3a (ADR-016 E16, idp.emergency_accounts): mit Unternehmens-Login
    melden sich Menschen nur ueber den Identitaetsdienst an. Lokale Wege
    (Passwort, Einladung, Reset, Erstadmin) sind gesperrt; mit
    ``oidc_local_login=super_admin_only`` bleibt nur das Plattform-Notfallkonto."""
    if not _cfg.oidc_enabled:
        return
    if _cfg.oidc_local_login == "super_admin_only" and user is not None and user.role == "super_admin":
        return
    raise HTTPException(status_code=403, detail={
        "reason_code": "HUMAN_LOGIN_IDP_ONLY",
        "message": "Anmeldung nur über das Unternehmens-Login des Instituts.",
    })


def _issue_token_response(user: User, db: Session | None = None, request: Request | None = None) -> TokenResponse:
    # Sprint T2 (2026-06-08): Token enthaelt jetzt tid-Claim via
    # issue_token_for_user. Backwards-Compat: User ohne tenant_id bekommt
    # tid='main'.
    from services.auth import issue_token_for_user
    # 2026-08-02 (HUD-Polish): Firmen-Default fuer die UI-"Maske" wird bei
    # JEDEM Login mitgeliefert (nicht nur admin/super_admin via GET
    # /tenants/me), siehe schemas/users.py::TokenResponse. Best-effort --
    # fehlt der Tenant (sollte nie passieren), bleibt das Feld None
    # ("wealthmanagement"-Default, unveraendertes Verhalten).
    tenant_mode = None
    refresh_token_raw = None
    session_id = None
    if db is not None:
        from models.tenant import DEFAULT_TENANT_ID, Tenant
        tenant_id = getattr(user, "tenant_id", None) or DEFAULT_TENANT_ID
        tenant = db.query(Tenant).filter(Tenant.id == tenant_id).first()
        if tenant is not None:
            tenant_mode = tenant.default_presentation_mode
        # Roadmap #28 (2026-08-08): neue Refresh-Token-Familie bei jedem
        # Login/Bootstrap/Invite-Accept. Fail-soft: ein Fehler beim Refresh-
        # Token darf den eigentlichen Login nicht verhindern (Access-Token
        # bleibt in jedem Fall gueltig, wie bisher).
        try:
            ip = _extract_client_ip(request) if request is not None else None
            issued = issue_refresh_token(db, user, ip=ip)
            db.commit()
            refresh_token_raw = issued.raw_token
            session_id = issued.row.family_id
        except Exception:  # noqa: BLE001
            db.rollback()
            refresh_token_raw = None
    # C-H225-03: Access-Token an die Sitzung (Refresh-Familie) binden. Ohne
    # Familie (Fehlpfad) gilt es nur die Leerlauffrist ab Ausstellung.
    token = issue_token_for_user(user, session_id=session_id)
    return TokenResponse(
        access_token=token,
        user=UserResponse.model_validate(user),
        tenant_default_presentation_mode=tenant_mode,
        refresh_token=refresh_token_raw,
    )


def _totp_replay_check_and_record(db: Session, user: User, code: str, code_counter: int) -> bool:
    """AUTH-06: Anti-Replay fuer TOTP-Login. services/totp.verify() prueft nur,
    ob der Code zum aktuellen Zeitfenster (+/-1 Zeitschritt) passt — ohne
    Gedaechtnis kann derselbe (mitgelesene) Code beliebig oft wiederverwendet
    werden. Diese Funktion haelt den zuletzt akzeptierten HOTP-Zeitschritt
    (totp_last_counter) UND den sha256-Hash des zuletzt akzeptierten Codes
    (totp_last_code_hash) am User fest und liefert True, wenn der Code als
    Replay gilt — der Aufrufer MUSS den Login dann verweigern. services/totp.py
    bleibt unveraendert.

    SEC-TOTP-REPLAY-WINDOW (2026-09-15): die reine Zeitschritt-Monotonie
    (totp_last_counter IS NULL OR < counter) reicht NICHT aus. Ein bei
    Zeitschritt N verwendeter Code bleibt dank der +/-1-Drift-Toleranz in
    services/totp.py::verify() auch bei Server-Zeitschritt N+1 noch
    kryptografisch gueltig -- und die reine Zaehler-Pruefung last(N) < N+1
    liess das Akzeptieren in genau diesem Fall faelschlich zu (empirisch durch
    intermittierend fehlschlagende Tests bestaetigt, wenn ein Testlauf zufaellig
    ueber eine Fensterrand-Grenze fiel). Fix: zusaetzlich zur Zaehler-Monotonie
    muss sich der sha256-Hash des Codes vom zuletzt gespeicherten Hash
    unterscheiden -- ein woertlich identischer Code wird damit unabhaengig vom
    Fortschritt des Zeitfensters abgelehnt. Hashing analog reset_token_hash/
    invite_token_hash (services/account_recovery.py::_sha256 bzw.
    routers/auth.py::_hash_invite_token) -- der Klartext-Code landet nicht in
    der DB. Die Zaehler-Pruefung bleibt zusaetzlich bestehen (nicht redundant):
    sie faengt z.B. eine Uhr-Manipulation/Zaehler-Regression ab, bei der ein
    aelterer, kryptografisch noch gueltiger Code (anderer Zeitschritt, anderer
    Hash) erneut vorgelegt wird, waehrend bereits ein spaeterer Zeitschritt
    akzeptiert wurde.

    AUTH-TEN-08 (Teil 2, Codex-Audit-Followup 2026-08-25): war bisher ein
    read-then-write-Vergleich auf dem (noch nicht committeten) ORM-Objekt --
    zwei nahezu gleichzeitige Login-Versuche mit demselben (z.B. mitgelesenen)
    Code luden denselben User mit identischem totp_last_counter, bestanden
    BEIDE die counter<=last-Pruefung, bevor irgendeiner committete, und
    haetten den Code damit zweimal akzeptiert. Atomarer CAS (UPDATE ... WHERE
    totp_last_counter IS NULL OR < counter) macht das Akzeptieren selbst zur
    exklusiven DB-Operation, analog zum Reset-/Invite-Token-Claim oben und der
    Refresh-Token-Rotation (services/refresh_tokens.py, AUTH-TEN-02): nur der
    Request, dessen UPDATE tatsaechlich eine Zeile trifft (rowcount==1), gilt
    als Gewinner; der Verlierer sieht rowcount==0 und wird wie ein Replay
    behandelt. CAST auf Integer statt Text-Vergleich, weil totp_last_counter
    als TEXT gespeichert ist -- ein reiner String-Vergleich waere bei
    wachsender Ziffernzahl (acht- vs. neunstelliger Zeitschritt) falsch. Der
    neue Hash-Vergleich ist Teil DERSELBEN Core-UPDATE-WHERE-Klausel -- kein
    separates read-then-write, damit die hier bereits gefixte Race bestehen
    bleibt.

    SEC-TOTP-REPLAY-STEP (2026-10-18): gespeichert und verglichen wird jetzt
    der Zeitschritt, zu dem der CODE passt (`code_counter`, aus
    services/totp.py::match_counter), nicht mehr der Server-Zeitschritt zum
    Pruefzeitpunkt. Vorher ging ein Replay durch: Code X (Schritt s) wird bei
    Server-Schritt s-1 akzeptiert (Client-Uhr vor, w=+1) -> gespeichert s-1/X;
    ein anderer Code Y wird bei Server-Schritt s akzeptiert -> gespeichert
    s/Y; bei Server-Schritt s+1 ist X dank w=-1 noch gueltig, s < s+1 und
    Hash X != Y -> X wurde ein ZWEITES Mal akzeptiert. Mit dem Code-
    Zeitschritt gilt die RFC-6238-Regel (Abschnitt 5.2): nach Akzeptieren
    von Schritt s wird jeder Code mit Schritt <= s abgelehnt. Nebeneffekt:
    ein frischer Code des naechsten Schritts wird nicht mehr faelschlich als
    Replay verworfen, nur weil der Server-Zeitschritt noch derselbe ist."""
    counter = int(code_counter)
    code_hash = hashlib.sha256((code or "").encode("utf-8")).hexdigest()
    result = db.execute(
        _sa_update(User)
        .where(
            User.id == user.id,
            or_(
                User.totp_last_counter.is_(None),
                _sa_cast(User.totp_last_counter, _sa_Integer) < counter,
            ),
            or_(
                User.totp_last_code_hash.is_(None),
                User.totp_last_code_hash != code_hash,
            ),
        )
        .values(totp_last_counter=str(counter), totp_last_code_hash=code_hash)
    )
    if result.rowcount == 0:
        return True
    user.totp_last_counter = str(counter)  # ORM-Objekt synchron halten (Core-Update oben)
    user.totp_last_code_hash = code_hash  # dito
    return False


def _login_guard_key(request: Request, username: str) -> str:
    """Quell-Schluessel fuer die oeffentlichen Nebenpfade (Refresh, Bootstrap,
    Reset, Einladung): vertrauenswuerdig ermittelte Client-IP (bestehende
    Proxy-Policy in ``_extract_client_ip``), sonst der uebergebene Ersatz. Die
    Aufrufer stellen ein eigenes Praefix voran, damit sich Pfade nicht
    gegenseitig zuruecksetzen."""
    client_ip = _extract_client_ip(request)
    if client_ip:
        return client_ip
    return username


def _login_buckets(request: Request, username: str) -> tuple[str, ...]:
    """H-219 C-G1-18 (SG1-G2): zwei unabhaengige Buckets fuer /login.

    - Identitaet: kanonischer Benutzername (bekannte und unbekannte Konten
      identisch), greift auch bei wechselnder IP;
    - Quelle: vertrauenswuerdige Client-IP (nur ueber die Proxy-Policy).
    Beide muessen erlauben, jeder darf sperren. Eine erfolgreiche Anmeldung
    setzt NUR den eigenen Identitaets-Bucket zurueck -- frueher loeschte der
    Erfolg eines beliebigen (auch eigenen) Kontos den IP-Zaehler und machte
    die Sperre fuer fremde Konten umgehbar. Gespeichert wird nur ein keyed
    Hash (services/login_guard.py).
    """
    buckets = ["login-user:" + (username or "")]
    client_ip = _extract_client_ip(request)
    if client_ip:
        buckets.append("login-ip:" + client_ip)
    return tuple(buckets)


def _guard_check_all(buckets) -> None:
    for bucket in buckets:
        decision = login_attempt_guard.check(bucket)
        if not decision.allowed:
            raise HTTPException(
                status_code=429,
                detail=decision.reason or "Zu viele Fehlversuche. Bitte später erneut versuchen.",
                headers={"Retry-After": str(decision.retry_after_seconds)},
            )


def _guard_failure_all(buckets) -> int:
    """Fehlversuch in jedem Bucket verbuchen; liefert das laengste Retry-After."""
    retry_after = 0
    for bucket in buckets:
        retry_after = max(retry_after, login_attempt_guard.register_failure(bucket).retry_after_seconds)
    return retry_after


_DUMMY_PASSWORD_HASH: list[str] = []


def _burn_password_check(password: str) -> None:
    """Gleicher bcrypt-Aufwand fuer unbekannte Konten (keine Timing-Enthuellung)."""
    if not _DUMMY_PASSWORD_HASH:
        _DUMMY_PASSWORD_HASH.append(hash_password(secrets.token_urlsafe(24)))
    verify_password(password or "", _DUMMY_PASSWORD_HASH[0])

# ── Auth ───────────────────────────────────────────────────────────────────────


@router.get('/bootstrap-status', response_model=BootstrapStatusResponse)
def bootstrap_status(db: Session = Depends(get_db)):
    required = _bootstrap_required(db)
    # H-226 B3a: mit Unternehmens-Login kein lokaler Erstadmin; die Oberflaeche
    # zeigt stattdessen den Knopf fuer das Firmen-Login.
    enterprise = bool(_cfg.oidc_enabled)
    return BootstrapStatusResponse(setup_required=required, can_create_admin=required and not enterprise,
                                   enterprise_login=enterprise)


def _bootstrap_guard_key(request: Request) -> str:
    """AUTH-05: IP-basierter Guard-Key fuer den OEFFENTLICHEN Bootstrap-Endpoint —
    ohne Limit koennte er als Brute-Force/DoS-Vektor gegen die Ersteinrichtung
    missbraucht werden (Anlegen-Race + wiederholte 409-Anfragen)."""
    return "bootstrap-admin:" + _login_guard_key(request, "bootstrap")


def _bootstrap_already_done(guard_key: str) -> HTTPException:
    """Einheitlicher Fehler fuer 'Ersteinrichtung bereits abgeschlossen' --
    verwendet sowohl vom fruehen _bootstrap_required()-Check als auch vom
    AUTH-TEN-08-(Teil-2)-Singleton-Claim unten (siehe dort). Beides bedeutet
    fuer den Aufrufer identisch: kein Bootstrap mehr moeglich."""
    failure = login_attempt_guard.register_failure(guard_key)
    if not failure.allowed:
        return HTTPException(
            status_code=429,
            detail=failure.reason or "Zu viele Versuche. Bitte später erneut versuchen.",
            headers={"Retry-After": str(failure.retry_after_seconds)},
        )
    return HTTPException(status_code=409, detail='Ersteinrichtung bereits abgeschlossen')


def _bootstrap_tenant_id(db: Session) -> str | None:
    """Mandant des Bootstrap-Admins: im Einzelmandanten-Betrieb der Default-
    Mandant, sofern seine Zeile existiert (ensure_default_tenant beim Boot);
    im Mehrmandanten-Betrieb ``None`` (Zuordnung ueber die Tenant-Admin-API).
    Dieselbe Regel wie fuer neue Datensaetze (``tenant_id_for_new_record`` mit
    einem Konto ohne Mandant)."""
    tenant_id = tenant_id_for_new_record(_SimpleNamespace(tenant_id=None))
    if not tenant_id:
        return None
    exists = db.query(Tenant.id).filter(Tenant.id == tenant_id).first()
    return tenant_id if exists is not None else None


@router.post('/bootstrap-admin', response_model=TokenResponse, status_code=201)
def bootstrap_admin(body: BootstrapAdminRequest, request: Request, db: Session = Depends(get_db)):
    _refuse_local_human_login()
    guard_key = _bootstrap_guard_key(request)
    decision = login_attempt_guard.check(guard_key)
    if not decision.allowed:
        raise HTTPException(
            status_code=429,
            detail=decision.reason or "Zu viele Versuche. Bitte später erneut versuchen.",
            headers={"Retry-After": str(decision.retry_after_seconds)},
        )

    # AUTH-05: Check (_bootstrap_required) und Write (add+commit) muessen
    # atomar wirken -- siehe Kommentar bei _bootstrap_admin_lock oben.
    with _bootstrap_admin_lock:
        if not _bootstrap_required(db):
            raise _bootstrap_already_done(guard_key)

        # H-219 (Review R1-3): Ersteinrichtung ist ein Systemvorgang ohne
        # Mandantenkontext; unter PostgreSQL-RLS wuerde der Admin-Insert sonst
        # abgewiesen. Nach dem Commit wird die Session an das neue Konto gebunden.
        set_operator_bypass(db, True)
        now = _now()
        admin = User(
            id=new_uuid(),
            username=body.username.strip(),
            password_hash=hash_password(body.password),
            full_name=body.full_name.strip(),
            email=(body.email or None),
            role='admin',
            is_active=1,
            # OWN-LIC-01 / ROL-07 (CTO-Entscheid H-180): der Bootstrap-Admin
            # bekommt sofort seinen Mandanten (Einzelmandanten-Betrieb: den
            # Default-Mandanten, dieselbe Regel wie der Start-Backfill und
            # tenant_id_for_new_record). Vorher zaehlte er erst nach einem
            # Neustart gegen max_users, und von ihm angelegte Konten wurden
            # gar nicht quota-geprueft. Im Mehrmandanten-Betrieb wird nie geraten.
            tenant_id=_bootstrap_tenant_id(db),
            created_at=now,
            updated_at=now,
        )
        db.add(admin)
        # AUTH-TEN-08 (Teil 2, Codex-Audit-Followup 2026-08-25): der obige
        # threading.Lock deckt nur EINEN Backend-Prozess ab (Tier-1). Fuer
        # mehrere Worker-Prozesse (Tier-2/3) braucht es einen DB-seitigen
        # Singleton -- siehe models/bootstrap_lock.py. Der Insert landet im
        # SELBEN Commit wie der neue Admin: gewinnt ein anderer Prozess das
        # Rennen um die Primary-Key-Zeile 'singleton', wirft der Commit unten
        # eine IntegrityError und rollt BEIDE Inserts (Admin + Lock-Zeile)
        # zurueck -- kein verwaister Admin ohne Lock-Zeile.
        db.add(BootstrapLock(id="singleton", created_at=now))
        # 2026-08-01 (Onboarding, Entscheid Auftraggeber): Firmenidentitaet/
        # -Standort der Default-Tenant-Zeile ('main', von database.py::
        # ensure_default_tenant() bereits beim Boot angelegt) hier mitpflegen,
        # falls angegeben -- sonst bliebe sie dauerhaft "Default Tenant" mit
        # NULL-Jurisdiktion. Bewusst optional/best-effort: die Ersteinrichtung
        # darf nicht am Tenant-Update scheitern, und eine spaetere Korrektur ist
        # jederzeit ueber PUT /tenants/me moeglich.
        if body.company_name or body.home_jurisdiction or body.default_presentation_mode:
            from models.tenant import DEFAULT_TENANT_ID
            tenant = db.query(Tenant).filter(Tenant.id == DEFAULT_TENANT_ID).first()
            if tenant is not None:
                if body.company_name:
                    tenant.display_name = body.company_name.strip()
                if body.home_jurisdiction:
                    tenant.home_jurisdiction = body.home_jurisdiction.strip()
                if body.default_presentation_mode:
                    tenant.default_presentation_mode = body.default_presentation_mode
                tenant.updated_at = now
        try:
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            # RC-CH-1-F1: CHECK-Verstoss -> zentraler Handler (422), kein Konflikt.
            raise_if_check_violation(exc)
            raise _bootstrap_already_done(guard_key)
        db.refresh(admin)
        set_operator_bypass(db, False)
        bind_session_to_account(db, admin)
    # H11: Nach-Bootstrap-Schritte (main.py: CH-Referenzdaten anlegen statt als
    # Seiteneffekt in GET-Pfaden); idempotent, die Ersteinrichtung scheitert nie daran.
    try:
        hooks = request.app.state.post_bootstrap_hooks
    except (AttributeError, KeyError):  # Request ohne App (Direktaufruf, Tests)
        hooks = ()
    for hook in hooks:
        hook(db, admin.id)
    login_attempt_guard.register_success(guard_key)
    logger.info('Bootstrap admin created | username=%s', admin.username)
    return _issue_token_response(admin, db, request)


@router.post("/login", response_model=TokenResponse)
def login(body: LoginRequest, request: Request, db: Session = Depends(get_db)):
    buckets = _login_buckets(request, body.username)
    identity_bucket = buckets[0]
    _guard_check_all(buckets)

    user = find_user_for_authentication(
        db, User.username == body.username, User.deleted_at.is_(None),
    )
    if user is None:
        _burn_password_check(body.password)
    if not user or not verify_password(body.password, user.password_hash):
        retry_after = _guard_failure_all(buckets)
        # H-219 C-G1-21: keine Rohkennung, keine IP im Log -- nur gekuerzte keyed
        # Referenzen (korrelierbar, nicht umkehrbar) und die Request-ID.
        logger.warning(
            "Login failed | identity_ref=%s source_ref=%s request_id=%s retry_after=%s",
            log_reference(identity_bucket),
            log_reference(buckets[1]) if len(buckets) > 1 else "-",
            getattr(request.state, 'request_id', 'n/a'),
            retry_after,
        )
        headers = {"Retry-After": str(retry_after)} if retry_after else None
        raise HTTPException(status_code=401, detail="Benutzername oder Passwort falsch", headers=headers)
    # Kontrollrunde 2026-09-21 (Password-Audit-Nachtrag): lazy Rehash-on-
    # Auth (services/password_audit.py existierte bereits seit Sprint U-57,
    # war aber nie in diesen Login-Pfad verdrahtet -- ein mit niedrigeren
    # bcrypt-rounds erstellter Hash (Alt-Import, kuenftig gesenkter Cost-
    # Factor) wurde nie erneuert). Nur an dieser Stelle liegt das Klartext-
    # Passwort ueberhaupt vor (verify_password hat es soeben bestaetigt).
    # Transparent fuer den Nutzer, kein Verhaltensunterschied.
    if needs_rehash(user.password_hash):
        user.password_hash = hash_password(body.password)
    if not user.is_active:
        raise HTTPException(status_code=401, detail="Konto deaktiviert")
    # K-27: ein Kundenportal-Konto mit vom Berater gesetztem Passwort (Altkonto)
    # meldet sich nicht mehr an -- es braucht einen neuen Aktivierungslink.
    assert_client_credentials_self_set(user)
    _refuse_local_human_login(user)
    # 2026-07-25 (Generalaudit, Wave 13): siehe tenant_access_block_reason()
    # in services/auth.py -- ohne diesen Check konnte sich ein User auch
    # nach Tenant-Deaktivierung/Lizenz-Sperre weiterhin frisch einloggen.
    tenant_block_reason = tenant_access_block_reason(db, checked_tenant_for_account(user))
    if tenant_block_reason is not None:
        raise HTTPException(status_code=403, detail=tenant_block_reason)

    # E1 (2026-06-13): 2FA-Gate — fuer externe Logins. Ist 2FA aktiv, muss nach
    # korrektem Passwort ein gueltiger TOTP-Code vorliegen.
    if getattr(user, "totp_enabled", 0):
        code = (body.totp_code or "").strip()
        if not code:
            # R2-03 (Codex H-284/H-287): typisierter Faktorstatus; die Anmeldemaske
            # verzweigt auf reason_code, nie auf den Meldungstext.
            raise HTTPException(
                status_code=401,
                detail={"reason_code": ReasonCode.TOTP_CODE_REQUIRED, "message": "2FA-Code erforderlich"},
                headers={"X-2FA-Required": "1"},
            )
        secret_error: TotpSecretStorageError | None = None
        try:
            code_counter = totp_match_counter(load_totp_secret(db, user), code)
        except TotpSecretStorageError as exc:
            # Fail-closed: kein TOTP-Code kann akzeptiert werden. Nur ein
            # (vom Schluessel unabhaengiger) Recovery-Code bleibt moeglich.
            code_counter = None
            secret_error = exc
        if code_counter is None:
            # #25 Fallback: 2FA-Recovery-Code (Backup, falls Authenticator weg).
            # Single-use — verbrauchter Code wird entfernt + persistiert.
            ensure_account_recovery_columns(db)
            if consume_recovery_code(db, user, code):
                db.commit()
                log(db, user_id=user.id, user_name=user.full_name,
                    table_name="users", record_id=user.id, action="2FA_RECOVERY_USED",
                    ip_address=_extract_client_ip(request))
                db.commit()
            else:
                retry_after = _guard_failure_all(buckets)
                if secret_error is not None:
                    raise _totp_storage_http_error(
                        secret_error, user=user, context="login",
                        detail=_TOTP_VERIFY_UNAVAILABLE_DETAIL, request=request,
                    )
                headers = {"Retry-After": str(retry_after)} if retry_after else None
                raise HTTPException(
                    status_code=401, headers=headers,
                    detail={"reason_code": ReasonCode.TOTP_CODE_INVALID, "message": "2FA-Code falsch"})
        else:
            # AUTH-06: gueltiger TOTP-Code — aber schon in diesem/einem
            # frueheren Zeitschritt verwendet (Replay, z.B. mitgelesener Code)?
            if _totp_replay_check_and_record(db, user, code, code_counter):
                db.commit()  # H-219: App-Transaktion (Replay-Eintrag) vor dem Guard abschliessen -- SQLite haelt sonst die Schreibsperre.
                retry_after = _guard_failure_all(buckets)
                headers = {"Retry-After": str(retry_after)} if retry_after else None
                raise HTTPException(
                    status_code=401, headers=headers,
                    detail={"reason_code": ReasonCode.TOTP_CODE_REPLAYED, "message": "2FA-Code bereits verwendet"})

    # H-219 C-G1-17: nur der eigene Identitaets-Bucket; ein Guard-Fehler wirft
    # LoginGuardUnavailable (503) VOR jeder Tokenausgabe.
    db.commit()  # H-219: App-Transaktion (Replay-Eintrag) vor dem Guard abschliessen -- SQLite haelt sonst die Schreibsperre.
    login_attempt_guard.register_success(identity_bucket)
    user.last_login_at = _now()
    db.commit()
    db.refresh(user)

    log(db, user_id=user.id, user_name=user.full_name,
        table_name="users", record_id=user.id, action="LOGIN",
        ip_address=_extract_client_ip(request))
    db.commit()

    return _issue_token_response(user, db, request)


@router.get("/me", response_model=UserResponse)
def me(current_user: User = Depends(get_current_user)):
    return current_user


@router.post("/logout")
def logout(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_account),
):
    """AUTH-04 (2026-07-22): Logout war bisher ein No-op — ein gestohlenes
    Token blieb bis zum Ablauf gueltig. Setzt token_revoked_before = jetzt;
    get_current_user verweigert danach jedes Token mit iat < diesem Zeitpunkt
    (401), unabhaengig von dessen exp.

    Roadmap #28 (2026-08-08): revoziert zusaetzlich ALLE Refresh-Tokens
    dieses Users (alle Sessions/Geraete) -- konsistent zum bestehenden
    user-weiten (nicht nur session-weiten) token_revoked_before-Verhalten."""
    current_user.token_revoked_before = _now()
    current_user.updated_at = _now()
    revoke_all_for_user(db, current_user.id)
    db.commit()
    return {"message": "Erfolgreich abgemeldet"}


class _RevokeAllSessionsRequest(_BaseModel):
    tenant_id: str | None = None


@router.post("/admin/revoke-all-sessions")
def revoke_all_sessions_endpoint(
    request: Request,
    body: _RevokeAllSessionsRequest | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """AF-6 (2026-10-23): Massenwiderruf je Mandant. Alle Access- und
    Refresh-Tokens aller Benutzer des Mandanten werden ungueltig (inkl. des
    aufrufenden Admins -- bewusst: danach Neuanmeldung).

    Mandantentrennung: ein admin wirkt nur auf den eigenen Mandanten (ein
    fremder tenant_id im Body -> 403). Ein super_admin muss tenant_id
    explizit angeben. Der globale Widerruf ueber alle Mandanten ist bewusst
    NUR als Betreiber-CLI verfuegbar (scripts/revoke_all_sessions.py)."""
    from models.tenant import DEFAULT_TENANT_ID
    from services.session_revocation import revoke_all_sessions
    from services.tenant_context import set_tenant_context

    requested = str((body.tenant_id if body else None) or "").strip() or None
    if current_user.role == "super_admin":
        if requested is None:
            raise HTTPException(
                status_code=422,
                detail="Bitte den Mandanten angeben; ein Widerruf für alle Mandanten ist nur über das Betreiber-Werkzeug möglich.",
            )
        if db.query(Tenant).filter(Tenant.id == requested).first() is None:
            raise HTTPException(status_code=404, detail="Mandant nicht gefunden.")
        set_tenant_context(db, requested)
        target = requested
    else:
        own = str(getattr(current_user, "tenant_id", None) or "").strip() or DEFAULT_TENANT_ID
        if requested is not None and requested != own:
            raise HTTPException(status_code=403, detail="Nur der eigene Mandant ist erlaubt.")
        target = own

    result = revoke_all_sessions(
        db,
        actor_user_id=current_user.id,
        actor_name=current_user.full_name,
        tenant_id=target,
        ip_address=_extract_client_ip(request),
    )
    db.commit()
    return {
        "scope": result.scope,
        "tenant_id": result.tenant_id,
        "revoked_before": result.revoked_before,
        "users": result.users,
        "refresh_tokens": result.refresh_tokens,
    }


@router.post("/refresh", response_model=TokenResponse)
def refresh_access_token(body: RefreshTokenRequest, request: Request, db: Session = Depends(get_db)):
    """Roadmap #28 (Standpunkt 2026-08-07): tauscht einen gueltigen Refresh-
    Token gegen ein neues Access-Token + einen NEUEN (rotierten) Refresh-
    Token. Oeffentlicher Endpoint (kein Bearer-Access-Token noetig -- das
    ist der Zweck: der alte Access-Token darf bereits abgelaufen sein).

    Rate-limited wie /login (derselbe Guard, IP-basiert), da der Endpoint
    ohne vorherige Authentifizierung erreichbar ist.
    """
    # H-219: eigenes Praefix -- vorher teilte der Refresh den nackten IP-Schluessel
    # mit /login, ein gueltiger Refresh setzte so den Login-Zaehler zurueck.
    guard_key = "refresh:" + _login_guard_key(request, "anon")
    decision = login_attempt_guard.check(guard_key)
    if not decision.allowed:
        raise HTTPException(
            status_code=429,
            detail=decision.reason or "Zu viele Anfragen. Bitte später erneut versuchen.",
            headers={"Retry-After": str(decision.retry_after_seconds)},
        )
    try:
        result = rotate_refresh_token(
            db, body.refresh_token, ip=_extract_client_ip(request),
            load_user=find_user_for_authentication,
        )
    except RefreshTokenReuseDetected:
        db.commit()
        login_attempt_guard.register_failure(guard_key)
        logger.warning(
            "Refresh-token reuse detected | request_id=%s",
            getattr(request.state, "request_id", "n/a"),
        )
        raise HTTPException(
            status_code=401,
            detail="Refresh-Token wurde bereits verwendet — bitte erneut anmelden.",
        )
    if result is None:
        login_attempt_guard.register_failure(guard_key)
        raise HTTPException(status_code=401, detail="Refresh-Token ungültig oder abgelaufen.")

    user, issued = result
    db.commit()
    login_attempt_guard.register_success(guard_key)

    tenant_mode = None
    from models.tenant import DEFAULT_TENANT_ID, Tenant
    tenant_id = getattr(user, "tenant_id", None) or DEFAULT_TENANT_ID
    tenant = db.query(Tenant).filter(Tenant.id == tenant_id).first()
    if tenant is not None:
        tenant_mode = tenant.default_presentation_mode

    from services.auth import issue_token_for_user
    return TokenResponse(
        access_token=issue_token_for_user(user, session_id=issued.row.family_id),
        user=UserResponse.model_validate(user),
        tenant_default_presentation_mode=tenant_mode,
        refresh_token=issued.raw_token,
    )


class _ChangePassword(_BaseModel):
    current_password: str
    new_password: str


@router.post("/change-password")
def change_password(
    body: _ChangePassword,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_account),
):
    """AUTH-02 (2026-07-19): Authentifizierter Passwortwechsel des eingeloggten
    Users. Verifiziert das aktuelle Passwort, setzt das neue (>=10 Zeichen,
    verschieden) und loescht must_change_password. Bleibt bei gesetztem
    must_change_password ERREICHBAR (Ausnahme im get_current_user-Gate), damit
    sich niemand aussperrt."""
    # H-224 (Sicherheits-Vollaudit, ASVS V2.2.1): mit einem gestohlenen Token
    # liess sich das aktuelle Passwort hier unbegrenzt durchprobieren. Gleicher
    # user_id-Waechter wie bei den 2FA-Faktoraktionen (sperrt nach Fehlversuchen).
    guard_key = "pw-change:" + str(current_user.id)
    _guard_check(guard_key)
    if not verify_password(body.current_password or "", current_user.password_hash or ""):
        failure = login_attempt_guard.register_failure(guard_key)
        headers = {"Retry-After": str(failure.retry_after_seconds)} if failure.retry_after_seconds else None
        raise HTTPException(status_code=400, detail="Aktuelles Passwort ist falsch.", headers=headers)
    # H-219 C-G1-19: zentrale Passwort-Policy (Mindestlaenge wie beim Anlegen, SEC-006-Bytegrenze).
    violation = password_policy_violation(body.new_password)
    if violation is not None:
        raise HTTPException(status_code=422, detail=violation[1])
    if body.new_password == body.current_password:
        raise HTTPException(status_code=422, detail="Neues Passwort muss sich vom aktuellen unterscheiden.")
    # 2026-07-25 (Generalaudit): analog zu AUTH-04 (Logout) -- ein bereits
    # gestohlenes/kompromittiertes Token blieb bisher bis zu 8h (Access-
    # Token-TTL) gueltig, selbst NACH einem Passwortwechsel. ABER: bei einem
    # ERZWUNGENEN Erst-Passwortwechsel (must_change_password=1, z.B. frisch
    # eingeladener User) ist "sofort abmelden" die falsche UX -- das
    # bestehende Frontend-Modal + test_after_change_flag_cleared_and_
    # access_restored erwarten explizit nahtlosen Weiterzugriff mit
    # demselben Token, sonst waere jeder frisch onboardete User sofort
    # wieder ausgesperrt. Revocation nur fuer den REGULAEREN (nicht
    # erzwungenen) Passwortwechsel -- da ist "Session sofort beenden" das
    # sicherheitskonform erwartete Verhalten.
    was_forced_change = bool(current_user.must_change_password)
    current_user.password_hash = hash_password(body.new_password)
    current_user.must_change_password = 0
    current_user.updated_at = _now()
    # N-897-02: Herkunft der Zugangsdaten (Freigabenachweis).
    current_user.credentials_set_by = CREDENTIALS_SET_BY_SELF
    current_user.credentials_set_at = current_user.updated_at
    if not was_forced_change:
        current_user.token_revoked_before = _now()
        # Roadmap #28 (2026-08-08): dito fuer Refresh-Tokens -- ein regulaerer
        # Passwortwechsel muss auch rotierende Refresh-Token-Ketten beenden,
        # sonst koennte ein altes, noch gueltiges Refresh-Token weiterhin
        # frische Access-Tokens fuer das (kompromittiert vermutete) Konto holen.
        revoke_all_for_user(db, current_user.id)
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="users", record_id=current_user.id, action="PASSWORD_CHANGE",
        ip_address=_extract_client_ip(request))
    db.commit()
    return {"message": "Passwort erfolgreich geändert."}


# ── 2FA / TOTP (E1, externe Logins) ─────────────────────────────────────────────

@router.get("/2fa/status")
def twofa_status(current_user: User = Depends(get_current_user)):
    from config import settings as _settings
    return {
        "enabled": bool(getattr(current_user, "totp_enabled", 0)),
        "required": bool(getattr(_settings, "two_factor_required", getattr(_settings, "require_2fa", False))),
    }


@router.post("/2fa/setup")
def twofa_setup(db: Session = Depends(get_db), current_user: User = Depends(get_current_account)):
    """Erzeugt ein neues TOTP-Secret (noch NICHT aktiv) + otpauth-URI fuer den QR-Code."""
    if getattr(current_user, "totp_enabled", 0):
        raise HTTPException(status_code=409, detail="2FA ist bereits aktiv. Zuerst deaktivieren.")
    secret = generate_secret()
    # SEC-005 (Codex-Audit 2026-08-26): store_totp_secret() verschluesselt
    # NUR wenn der User einen tenant_id mit echtem Tenant hat -- Tier-1
    # bleibt unveraendert Klartext. `secret` (lokale Variable, Klartext)
    # bleibt fuer otpauth_uri/QR unten unangetastet.
    # Fail-closed: laesst sich das Secret nicht verschluesseln, wird NICHTS
    # gespeichert (kein Klartext-Fallback) und 503 geantwortet.
    try:
        stored_secret = store_totp_secret(db, current_user, secret)
    except TotpSecretStorageError as exc:
        db.rollback()
        raise _totp_storage_http_error(
            exc, user=current_user, context="2fa_setup",
            detail=_TOTP_SETUP_UNAVAILABLE_DETAIL,
        ) from None
    current_user.totp_secret = stored_secret
    current_user.updated_at = _now()
    db.commit()
    uri = provisioning_uri(secret, current_user.username or current_user.id, issuer="Ares")
    return {"secret": secret, "otpauth_uri": uri, "qr_svg": qr_svg_data_uri(uri)}


# K-P2 (H-282, "falscher 2FA-Code meldet ab"): ein falscher Code oder ein
# falsches aktuelles Passwort bei der 2FA-Verwaltung einer GUELTIGEN Sitzung ist
# kein Authentifizierungsfehler der Anfrage (das Token ist gueltig), sondern
# eine abgelehnte Eingabe -- wie bei /auth/change-password (400). Mit 401
# hielt die Oberflaeche die Sitzung fuer abgelaufen: stiller Refresh, zweiter
# Versuch mit demselben falschen Code (zaehlte doppelt auf den Guard), dann
# Abmeldung. Die Fehlversuchszaehler und die 429-Sperre bleiben unveraendert.
_FACTOR_FAILURE_STATUS = 400


def _twofa_mgmt_guard_key(user_id: str) -> str:
    """2026-07-25 (Generalaudit): Guard-Key fuer /2fa/enable + /2fa/disable,
    keyed nach user_id (nicht IP) -- das relevante Angriffsszenario ist ein
    GESTOHLENES Bearer-Token (XSS/Log-Leak), nicht Credential-Stuffing von
    einer IP. Ein Angreifer mit gueltigem Token aber ohne TOTP-Secret soll den
    6-stelligen Code nicht unbegrenzt raten koennen, um 2FA zu deaktivieren."""
    return "2fa-mgmt:" + str(user_id)


def _require_current_password(current_password: str | None, user: User, guard_key: str) -> None:
    """H-219 C-G1-20: frische Wiederanmeldung fuer hochsensible Faktoraktionen.
    Fehlversuche zaehlen auf denselben user_id-Guard wie falsche Codes."""
    if not verify_password(current_password or "", user.password_hash or ""):
        failure = login_attempt_guard.register_failure(guard_key)
        headers = {"Retry-After": str(failure.retry_after_seconds)} if failure.retry_after_seconds else None
        raise HTTPException(status_code=_FACTOR_FAILURE_STATUS, detail="Aktuelles Passwort ist falsch.", headers=headers)


def _guard_check(guard_key: str) -> None:
    decision = login_attempt_guard.check(guard_key)
    if not decision.allowed:
        raise HTTPException(
            status_code=429,
            detail=decision.reason or "Zu viele Fehlversuche. Bitte später erneut versuchen.",
            headers={"Retry-After": str(decision.retry_after_seconds)},
        )


@router.post("/2fa/enable")
def twofa_enable(body: _TwoFAReauthRequest, db: Session = Depends(get_db),
                 current_user: User = Depends(get_current_account), request: Request = None):
    """Aktiviert 2FA nach Bestaetigung eines gueltigen Codes aus dem Authenticator."""
    # H-219 C-G1-20: aktuelles Passwort und gueltiger Code (frische Wiederanmeldung).
    if not current_user.totp_secret:
        raise HTTPException(status_code=400, detail="Keine 2FA-Einrichtung ausstehend. Bitte die Einrichtung zuerst starten.")
    guard_key = _twofa_mgmt_guard_key(current_user.id)
    _guard_check(guard_key)
    _require_current_password(body.current_password, current_user, guard_key)
    try:
        code_counter = totp_match_counter(load_totp_secret(db, current_user), body.code)
    except TotpSecretStorageError as exc:
        raise _totp_storage_http_error(
            exc, user=current_user, context="2fa_enable",
            detail=_TOTP_VERIFY_UNAVAILABLE_DETAIL,
        ) from None
    if code_counter is None:
        failure = login_attempt_guard.register_failure(guard_key)
        headers = {"Retry-After": str(failure.retry_after_seconds)} if failure.retry_after_seconds else None
        raise HTTPException(status_code=_FACTOR_FAILURE_STATUS, detail="2FA-Code falsch", headers=headers)
    # Kontrollrunde 2026-09-21: anders als /auth/login (AUTH-06) rief dieser
    # Endpoint _totp_replay_check_and_record() bisher NICHT auf -- ein
    # mitgelesener/geleakter Code konnte innerhalb des +/-1-Drift-Fensters
    # erneut vorgelegt werden, um Recovery-Codes ein zweites Mal auszuloesen.
    if _totp_replay_check_and_record(db, current_user, body.code, code_counter):
        db.commit()  # H-219: App-Transaktion (Replay-Eintrag) vor dem Guard abschliessen -- SQLite haelt sonst die Schreibsperre.
        failure = login_attempt_guard.register_failure(guard_key)
        headers = {"Retry-After": str(failure.retry_after_seconds)} if failure.retry_after_seconds else None
        raise HTTPException(status_code=_FACTOR_FAILURE_STATUS, detail="2FA-Code bereits verwendet", headers=headers)
    db.commit()  # H-219: App-Transaktion (Replay-Eintrag) vor dem Guard abschliessen -- SQLite haelt sonst die Schreibsperre.
    login_attempt_guard.register_success(guard_key)
    current_user.totp_enabled = 1
    current_user.updated_at = _now()
    # N-897-02: 2FA selbst eingerichtet (nur dieser Self-Service-Pfad setzt sie).
    current_user.totp_set_by = CREDENTIALS_SET_BY_SELF
    current_user.totp_set_at = current_user.updated_at
    # #25: Recovery-Codes erzeugen und EINMALIG zurueckgeben (nur Hashes gespeichert).
    ensure_account_recovery_columns(db)
    codes, blob = generate_recovery_codes()
    current_user.totp_recovery_codes = blob
    # N-897-10: IP und (gekuerzter) User-Agent als Herkunftsindiz.
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="users", record_id=current_user.id, action="2FA_ENABLE",
        field_name="user_agent", new_value=short_user_agent(request),
        ip_address=_extract_client_ip(request) if request is not None else None)
    db.commit()
    return {"enabled": True, "recovery_codes": codes, "recovery_codes_count": len(codes)}


@router.post("/2fa/disable")
def twofa_disable(body: _TwoFAReauthRequest, db: Session = Depends(get_db),
                  current_user: User = Depends(get_current_account)):
    """Deaktiviert 2FA (erfordert einen gueltigen Code) und loescht das Secret."""
    # H-219 C-G1-20: aktuelles Passwort und gueltiger Code (frische Wiederanmeldung).
    if not getattr(current_user, "totp_enabled", 0):
        return {"enabled": False}
    guard_key = _twofa_mgmt_guard_key(current_user.id)
    _guard_check(guard_key)
    _require_current_password(body.current_password, current_user, guard_key)
    try:
        code_counter = totp_match_counter(load_totp_secret(db, current_user), body.code)
    except TotpSecretStorageError as exc:
        raise _totp_storage_http_error(
            exc, user=current_user, context="2fa_disable",
            detail=_TOTP_VERIFY_UNAVAILABLE_DETAIL,
        ) from None
    if code_counter is None:
        failure = login_attempt_guard.register_failure(guard_key)
        headers = {"Retry-After": str(failure.retry_after_seconds)} if failure.retry_after_seconds else None
        raise HTTPException(status_code=_FACTOR_FAILURE_STATUS, detail="2FA-Code falsch", headers=headers)
    # Kontrollrunde 2026-09-21: siehe /2fa/enable -- dieselbe Replay-Luecke.
    if _totp_replay_check_and_record(db, current_user, body.code, code_counter):
        db.commit()  # H-219: App-Transaktion (Replay-Eintrag) vor dem Guard abschliessen -- SQLite haelt sonst die Schreibsperre.
        failure = login_attempt_guard.register_failure(guard_key)
        headers = {"Retry-After": str(failure.retry_after_seconds)} if failure.retry_after_seconds else None
        raise HTTPException(status_code=_FACTOR_FAILURE_STATUS, detail="2FA-Code bereits verwendet", headers=headers)
    db.commit()  # H-219: App-Transaktion (Replay-Eintrag) vor dem Guard abschliessen -- SQLite haelt sonst die Schreibsperre.
    login_attempt_guard.register_success(guard_key)
    current_user.totp_enabled = 0
    current_user.totp_secret = None
    current_user.totp_set_by = None
    current_user.totp_set_at = None
    current_user.totp_recovery_codes = None  # #25: Backup-Codes mit-entwerten
    current_user.updated_at = _now()
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="users", record_id=current_user.id, action="2FA_DISABLE")
    db.commit()
    return {"enabled": False}


# ── 2FA Recovery-Codes (#25) ─────────────────────────────────────────────────

@router.get("/2fa/recovery/status")
def twofa_recovery_status(current_user: User = Depends(get_current_user)):
    return {
        "enabled": bool(getattr(current_user, "totp_enabled", 0)),
        "remaining": remaining_recovery_codes(current_user),
    }


@router.post("/2fa/recovery/regenerate")
def twofa_recovery_regenerate(body: _TwoFAReauthRequest, db: Session = Depends(get_db),
                              current_user: User = Depends(get_current_account)):
    """Erzeugt einen NEUEN Satz Recovery-Codes (alte werden ungueltig). 2FA muss aktiv sein."""
    # H-219 C-G1-20: vorher genuegte ein Access-Token -- ein entwendetes Token konnte
    # die legitimen Codes entwerten und neue auslesen. Jetzt: aktuelles Passwort und
    # gueltiger, noch nicht verwendeter TOTP-Code (Replay-Schutz macht parallele
    # Rotationen mit demselben Code unmoeglich: hoechstens eine gewinnt).
    if not getattr(current_user, "totp_enabled", 0):
        raise HTTPException(status_code=400, detail="2FA ist nicht aktiv.")
    guard_key = _twofa_mgmt_guard_key(current_user.id)
    _guard_check(guard_key)
    _require_current_password(body.current_password, current_user, guard_key)
    try:
        code_counter = totp_match_counter(load_totp_secret(db, current_user), body.code)
    except TotpSecretStorageError as exc:
        raise _totp_storage_http_error(
            exc, user=current_user, context="2fa_recovery_regenerate",
            detail=_TOTP_VERIFY_UNAVAILABLE_DETAIL,
        ) from None
    if code_counter is None:
        failure = login_attempt_guard.register_failure(guard_key)
        headers = {"Retry-After": str(failure.retry_after_seconds)} if failure.retry_after_seconds else None
        raise HTTPException(status_code=_FACTOR_FAILURE_STATUS, detail="2FA-Code falsch", headers=headers)
    if _totp_replay_check_and_record(db, current_user, body.code, code_counter):
        db.commit()  # H-219: App-Transaktion (Replay-Eintrag) vor dem Guard abschliessen -- SQLite haelt sonst die Schreibsperre.
        failure = login_attempt_guard.register_failure(guard_key)
        headers = {"Retry-After": str(failure.retry_after_seconds)} if failure.retry_after_seconds else None
        raise HTTPException(status_code=_FACTOR_FAILURE_STATUS, detail="2FA-Code bereits verwendet", headers=headers)
    db.commit()  # H-219: App-Transaktion (Replay-Eintrag) vor dem Guard abschliessen -- SQLite haelt sonst die Schreibsperre.
    login_attempt_guard.register_success(guard_key)
    ensure_account_recovery_columns(db)
    codes, blob = generate_recovery_codes()
    current_user.totp_recovery_codes = blob
    current_user.updated_at = _now()
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="users", record_id=current_user.id, action="2FA_RECOVERY_REGEN")
    db.commit()
    return {"recovery_codes": codes, "recovery_codes_count": len(codes)}


# ── Passwort-Reset (#27, Self-Service) ───────────────────────────────────────

class _PasswordResetRequest(_BaseModel):
    username: str | None = None
    email: str | None = None


class _PasswordResetConfirm(_BaseModel):
    token: str
    new_password: str


def _trusted_public_base_url() -> str | None:
    """2026-07-25 (Generalaudit): ist public_base_url konfiguriert, wird sie
    IMMER bevorzugt und der (Client-kontrollierte!) Host/X-Forwarded-Host-
    Header komplett ignoriert -- schliesst Host-Header-Injection auf den
    versendeten Reset-/Invite-Links. Siehe config.py::public_base_url."""
    from config import settings as _settings
    configured = str(getattr(_settings, "public_base_url", None) or "").strip()
    return configured.rstrip("/") if configured else None


def _link_origin_requires_trusted_base_url() -> bool:
    """RECOV-001 (Codex-Audit 2026-08-27): fuer ein reines Tier-1-Electron-
    Desktop-Deployment (Default) ist request.base_url immer localhost --
    der Host-Header-Fallback ist dort harmlos und bewusste Backwards-
    Kompatibilitaet (siehe bestehender Test
    test_reset_link_falls_back_to_host_header_when_public_base_url_unset).
    Sobald das Backend aber tatsaechlich extern erreichbar ist --
    serve_main_frontend=True (Browser-/Tunnel-Hosting) oder Multi-Tenant/
    Strict-Modus (Tier-2/Shared-Cloud) -- ist der Host-Header Client-
    kontrolliert und ein Angreifer kann sich per gefaelschtem Host einen
    authentisch versendeten Reset-/Invite-Link auf seine eigene Domain
    umleiten lassen (siehe Audit-Reproduktion). In diesem Fall MUSS
    public_base_url gesetzt sein, sonst wird die Mail gar nicht erst
    versendet (fail-closed statt eine vergiftete Origin zu verschicken)."""
    from config import settings as _settings
    if bool(getattr(_settings, "serve_main_frontend", False)):
        return True
    return _effective_strict_tenant_isolation(_settings)


def _reset_link_for(request: Request, token: str) -> str | None:
    """Gibt None zurueck statt eines Links, wenn die Origin nicht
    vertrauenswuerdig ist UND das Deployment das verlangt (siehe
    _link_origin_requires_trusted_base_url) -- der Aufrufer darf die Mail
    dann NICHT versenden."""
    base = _trusted_public_base_url()
    if base is None:
        if _link_origin_requires_trusted_base_url():
            return None
        base = str(request.base_url).rstrip("/") if request else ""
    return f"{base}/app/ares.html?reset={token}"


@router.post("/password-reset/request")
def password_reset_request(body: _PasswordResetRequest, request: Request,
                           db: Session = Depends(get_db)):
    """Startet einen Passwort-Reset. Antwortet IMMER generisch (keine Konto-
    Enumeration). Versendet bei konfiguriertem SMTP eine Mail; sonst kein Leak."""
    # Rate-Limit gegen Reset-Spam (Wiederverwendung des Login-Guards).
    ident = (body.username or body.email or "").strip()
    guard_key = "pwreset:" + _login_guard_key(request, ident or "anon")
    decision = login_attempt_guard.check(guard_key)
    if not decision.allowed:
        raise HTTPException(status_code=429, detail=decision.reason or "Zu viele Anfragen.",
                            headers={"Retry-After": str(decision.retry_after_seconds)})
    login_attempt_guard.register_failure(guard_key)  # jeder Versuch zaehlt zum Limit

    generic = {"message": "Falls ein Konto existiert, wurde eine Reset-Anleitung an die hinterlegte E-Mail gesendet."}
    if not ident:
        return generic
    ensure_account_recovery_columns(db)
    user = find_user_for_password_reset(db, ident)
    if not user or not user.is_active:
        return generic
    # H-219 C-G1-22 (SG1-G5): der Token wird erst gespeichert, wenn der Versand
    # angenommen wurde. Ohne vertrauenswuerdige Link-Basis (RECOV-001) oder bei
    # nicht zustellbarer Mail (kein SMTP, Versandfehler) bleibt der Kontozustand
    # unveraendert -- ein vorher gueltiger, zugestellter Reset wird nicht
    # verdraengt. Die Antwort bleibt in jedem Fall dieselbe (keine Enumeration);
    # der Link wird nie protokolliert.
    token = issue_reset_token(user)  # setzt Hash/Ablauf nur im Speicher
    reset_link = _reset_link_for(request, token)
    if reset_link is None:
        db.rollback()
        logger.warning(
            "password_reset_request: public_base_url nicht konfiguriert, "
            "kein Token, kein Versand (fail-closed, RECOV-001/C-G1-22)."
        )
    elif not send_password_reset_email(user.email, user.full_name, reset_link):
        db.rollback()
        logger.warning("password_reset_request: Mail nicht zustellbar, kein Token gespeichert (C-G1-22).")
    else:
        user.updated_at = _now()
        db.commit()
    log(db, user_id=user.id, user_name=user.full_name,
        table_name="users", record_id=user.id, action="PASSWORD_RESET_REQUEST",
        ip_address=_extract_client_ip(request))
    db.commit()
    return generic


@router.post("/password-reset/confirm")
def password_reset_confirm(body: _PasswordResetConfirm, request: Request, db: Session = Depends(get_db)):
    """Setzt das Passwort per gueltigem, nicht abgelaufenem, einmaligem Token."""
    _refuse_local_human_login()
    violation = password_policy_violation(body.new_password)  # H-219 C-G1-19: zentrale Policy
    if violation is not None:
        raise HTTPException(status_code=400, detail=violation[1])
    ensure_account_recovery_columns(db)
    token_hash = hashlib.sha256((body.token or "").strip().encode("utf-8")).hexdigest()
    user = find_user_for_authentication(
        db, User.reset_token_hash == token_hash, User.deleted_at.is_(None),
    )
    if not user or not reset_token_valid(user, body.token):
        raise HTTPException(status_code=400, detail="Ungültiger oder abgelaufener Link zum Zurücksetzen des Passworts.")
    # AUTH-TEN-08 (Codex-Audit 2026-08-25): Reset-Token war bisher ein
    # read-then-write-Einmalvertrag -- zwei parallele Requests mit demselben
    # Token konnten beide die obige Pruefung bestehen, bevor irgendeiner
    # committet. Atomarer CAS claimt den Token zuerst (WHERE id + exakter
    # Hash, derselbe der oben gerade validiert wurde); rowcount=0 bedeutet
    # ein konkurrierender Request war schneller -- derselbe generische
    # 400-Fehler wie bei jedem anderen ungueltigen/verbrauchten Token
    # (keine Unterscheidung noetig, beides bedeutet "Token nicht mehr gueltig").
    claim = db.execute(
        _sa_update(User)
        .where(User.id == user.id, User.reset_token_hash == token_hash)
        .values(reset_token_hash=None, reset_token_expires_at=None)
    )
    if claim.rowcount == 0:
        raise HTTPException(status_code=400, detail="Ungültiger oder abgelaufener Link zum Zurücksetzen des Passworts.")
    user.password_hash = hash_password(body.new_password)
    clear_reset_token(user)  # ORM-Objekt synchron halten (Core-Update oben)
    user.must_change_password = 0
    user.updated_at = _now()
    user.credentials_set_by = CREDENTIALS_SET_BY_SELF
    user.credentials_set_at = user.updated_at
    # 2026-07-25 (Generalaudit, Wave 12): fehlte hier -- anders als der bereits
    # gefixte change_password-Endpoint (AUTH-02-Folgefund). Passwort-Reset ist
    # der dedizierte Account-Recovery-Pfad fuer vermutete Kompromittierung --
    # ohne Revocation bliebe ein bereits gestohlenes Token trotz Reset bis zu
    # 8h gueltig, genau der Angreifer bliebe drin, den der Reset aussperren soll.
    # Anders als change_password (dort Ausnahme fuer erzwungenen Erst-Wechsel)
    # gibt es hier KEINE Ausnahme -- Reset ist immer ein bewusster, expliziter
    # Vorgang ueber einen separaten E-Mail-Link, nie ein Onboarding-Zwischenschritt.
    user.token_revoked_before = _now()
    # AUTH-TEN-01 (Codex-Audit 2026-08-25): token_revoked_before widerruft nur
    # Access-Tokens. Ein vorher ausgestellter Refresh-Token blieb bislang
    # gueltig und konnte trotz Passwort-Reset weiterhin frische Access-Tokens
    # holen -- genau der Angreifer, den der Reset aussperren soll, waere
    # weiter drin. revoke_all_for_user() ist derselbe Aufruf, den
    # change_password() bereits fuer den regulaeren Passwortwechsel macht.
    revoke_all_for_user(db, user.id)
    log(db, user_id=user.id, user_name=user.full_name,
        table_name="users", record_id=user.id, action="PASSWORD_RESET_CONFIRM",
        ip_address=_extract_client_ip(request))
    db.commit()
    return {"message": "Passwort erfolgreich gesetzt. Sie können sich jetzt anmelden."}


# ── Users ──────────────────────────────────────────────────────────────────────

@users_router.get("", response_model=list[UserResponse])
def list_users(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin)
):
    # E1 (2026-06-14): Mandanten-Trennung — super_admin (Operator) sieht ALLE
    # User; ein Firmen-Admin NUR User des eigenen Tenants. Vorher: alle Tenants
    # sichtbar (Cross-Tenant-Leak). Strict/BC-Logik wie bei Client/Mandate.
    q = db.query(User).filter(User.deleted_at.is_(None))
    if getattr(current_user, "role", None) != "super_admin":
        utid = getattr(current_user, "tenant_id", None)
        if utid and str(utid).strip():
            from sqlalchemy import or_
            from config import settings as _settings
            utid_clean = str(utid).strip()
            if getattr(_settings, "strict_tenant_isolation", False):
                q = q.filter(User.tenant_id == utid_clean)
            else:
                q = q.filter(or_(User.tenant_id == utid_clean, User.tenant_id.is_(None)))
    return q.all()


@users_router.post("", response_model=UserResponse, status_code=201)
def create_user(
    body: UserCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin)
):
    # Systemweit und inkl. geloeschter Konten (UNIQUE-Index) -- sonst 500 statt 409.
    assert_username_free(db, body.username)
    # N-897-02: Konten externer Compliance-Personen nur per Einladung -- die
    # Person setzt ihr Passwort selbst, ein Admin kennt es nie.
    if body.role == COMPLIANCE_REVIEWER_ROLE:
        raise HTTPException(status_code=403, detail={
            "reason_code": "COMPLIANCE_REVIEWER_INVITE_REQUIRED",
            "message": "Externe Compliance-Freigabe nur per Einladung anlegen.",
        })
    now = _now()
    tenant_id = getattr(current_user, "tenant_id", None)
    # 2026-08-09 (Live-Playwright-Fund, FINIG-Gate-Test): ein super_admin, der
    # einen Mitarbeiter fuer eine ANDERE (neu provisionierte) Firma anlegt,
    # wurde bisher IMMER gegen die eigene Operator-Firma quota-geprueft -- war
    # die (typischerweise winzige, oft max_users=1) Operator-Firma bereits
    # ausgeschoepft, blockte das JEDE Mitarbeiter-Provisionierung fuer JEDE
    # neue Firma, unabhaengig von deren eigener (oft leerer) Quota. Ein
    # super_admin darf `body.tenant_id` explizit angeben, um direkt fuer die
    # Ziel-Firma anzulegen -- Quota greift dann korrekt gegen diese. Regulaere
    # admin-Aufrufer erhalten unveraendert immer ihre eigene tenant_id (kein
    # Privilege-Escalation-Pfad, um fremde Firmen-Quotas zu pruefen/umgehen).
    if current_user.role == "super_admin" and body.tenant_id:
        tenant_id = body.tenant_id
    # Ersatzpruefung H-222 P2: im Mehrmandanten-Betrieb kein Firmenkonto ohne Firma
    # (Betreiberkonten super_admin haben bewusst keinen Mandanten).
    if body.role != "super_admin":
        assert_record_tenant(tenant_id, "Ein Benutzerkonto")
    assert_email_free(db, body.email, tenant_id, strict=_effective_strict_tenant_isolation(_cfg))
    assert_within_quota(db, tenant_id, "users", role=body.role)
    user = User(
        id=new_uuid(),
        username=body.username,
        password_hash=hash_password(body.password),
        full_name=body.full_name,
        email=body.email,
        role=body.role,
        is_active=1,
        # E1 (2026-06-13): Mitarbeiter erbt den Tenant des anlegenden Admins ->
        # NIE NULL-tenant_id, harte Firmen-Trennung. Cross-Tenant-Zuweisung macht
        # der super_admin ueber die Tenant-Admin-API (assign) ODER direkt hier
        # via body.tenant_id (siehe Kommentar oben).
        tenant_id=tenant_id,
        # E1 (2026-06-14): vom Admin angelegter Account -> Initial-Passwort muss
        # beim ersten Login geaendert werden.
        must_change_password=1,
        credentials_set_by=current_user.id,
        credentials_set_at=now,
        created_at=now,
        updated_at=now,
    )
    db.add(user)
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="users", record_id=user.id, action="CREATE",
        field_name="role", new_value=user.role)
    _commit_new_user(db)
    db.refresh(user)
    return user


def _commit_new_user(db: Session) -> None:
    """Zwei gleichzeitige Anlagen mit demselben Benutzernamen bestehen beide die
    Vorpruefung; die zweite scheitert am UNIQUE-Index -> 409 statt 500.
    Codex H-287: dasselbe fuer die E-Mail je Firma -- mit der richtigen Meldung."""
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise_if_check_violation(exc)
        if is_user_email_unique_violation(exc):
            raise HTTPException(status_code=409, detail=EMAIL_TAKEN_MESSAGE) from exc
        raise HTTPException(status_code=409, detail=USERNAME_TAKEN_MESSAGE) from exc


def _commit_user_update(db: Session) -> None:
    """Codex H-287: zwei gleichzeitige Adressaenderungen auf dieselbe Adresse
    bestehen beide die Vorpruefung; die zweite scheitert am Firmen-Index ->
    409 mit der E-Mail-Meldung. Jede andere Verletzung bleibt ein Fehler."""
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise_if_check_violation(exc)
        if is_user_email_unique_violation(exc):
            raise HTTPException(status_code=409, detail=EMAIL_TAKEN_MESSAGE) from exc
        raise


def _hash_invite_token(token: str) -> str:
    """sha256-Hex des Einladungs-Tokens — nur der Hash wird gespeichert."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


_INVITE_TTL_DAYS = 7


def _invite_link_for(request: Request, token: str) -> str | None:
    """Baut den Einladungslink aus der OEFFENTLICHEN Origin. Bevorzugt IMMER
    das vertrauenswuerdige config.public_base_url (siehe _trusted_public_base_url).

    Bugfix 2026-08-07 (CEO/CFO/CIO-Audit): der fruehere Fallback las
    X-Forwarded-Host/-Proto UNBEDINGT (kein trusted_proxy_count-Check) --
    exakt dieselbe Schwaeche wie der urspruengliche AUTH-03-Fund (Client-
    kontrollierbare Header ohne konfigurierten Reverse-Proxy). Fallback jetzt
    identisch zu _reset_link_for: reines request.base_url (respektiert KEINE
    Forwarded-Header), damit ein Angreifer den in der Einladungs-E-Mail
    versendeten Link nicht auf eine fremde Domain umleiten kann, solange
    public_base_url nicht konfiguriert ist.

    RECOV-001 (Codex-Audit 2026-08-27): gibt None zurueck statt eines Links,
    wenn die Origin nicht vertrauenswuerdig ist UND das Deployment das
    verlangt (siehe _link_origin_requires_trusted_base_url) -- der Aufrufer
    darf die Mail dann NICHT versenden."""
    trusted = _trusted_public_base_url()
    if trusted is None and _link_origin_requires_trusted_base_url():
        return None
    base = trusted if trusted is not None else str(request.base_url).rstrip("/")
    return f"{base}/app/ares.html?invite={token}"


@users_router.post("/invite", response_model=InviteResponse, status_code=201)
def invite_user(
    body: InviteCreate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """E1 (2026-06-14): Mitarbeiter-Onboarding per Einladungslink.

    Legt einen Account OHNE nutzbares Passwort an (Mitarbeiter setzt es selbst
    via Token). Tenant wird vom anlegenden Admin geerbt -> harte Firmen-Trennung.
    Der Klartext-Token wird NUR EINMAL zurueckgegeben (gespeichert wird nur der Hash).
    Nach Annahme erzwingt das 2FA-Hard-Gate beim ersten Login das Enrollment.
    """
    assert_username_free(db, body.username)
    now = _now()
    tenant_id = getattr(current_user, "tenant_id", None)
    # 2026-08-09: siehe identischer Kommentar in create_user() oben.
    if current_user.role == "super_admin" and body.tenant_id:
        tenant_id = body.tenant_id
    # Ersatzpruefung H-222 P2: im Mehrmandanten-Betrieb kein Firmenkonto ohne Firma
    # (Betreiberkonten super_admin haben bewusst keinen Mandanten).
    if body.role != "super_admin":
        assert_record_tenant(tenant_id, "Ein Benutzerkonto")
    assert_email_free(db, body.email, tenant_id, strict=_effective_strict_tenant_isolation(_cfg))
    assert_within_quota(db, tenant_id, "users", role=body.role)
    token = secrets.token_urlsafe(32)
    expires_at = (datetime.now(timezone.utc) + timedelta(days=_INVITE_TTL_DAYS)).strftime(
        "%Y-%m-%dT%H:%M:%S.%f"
    )[:-3] + "Z"
    user = User(
        id=new_uuid(),
        username=body.username,
        # Kein nutzbares Passwort bis zur Annahme — zufaelliger, nie kommunizierter Hash.
        password_hash=hash_password(secrets.token_urlsafe(32)),
        full_name=body.full_name,
        email=body.email,
        role=body.role,
        is_active=1,
        tenant_id=tenant_id,
        must_change_password=0,            # Mitarbeiter setzt das Passwort selbst
        invite_token_hash=_hash_invite_token(token),
        invite_expires_at=expires_at,
        invited_by=current_user.id,
        invited_at=now,
        reviewer_organisation=body.reviewer_organisation,
        reviewer_reference=body.reviewer_reference,
        created_at=now,
        updated_at=now,
    )
    db.add(user)
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="users", record_id=user.id, action="INVITE",
        field_name="role", new_value=f"{user.role}; ua={short_user_agent(request)}",
        ip_address=_extract_client_ip(request))
    _commit_new_user(db)
    db.refresh(user)
    # E-Mail-Versand (best effort, config-gated) — bei Fehlschlag/aus: Link-Copy.
    # RECOV-001 (Codex-Audit 2026-08-27): _invite_link_for gibt None zurueck,
    # wenn die Origin (Client-kontrollierter Host-Header) im externen/Multi-
    # Tenant-Deployment nicht vertrauenswuerdig genug ist -- dann faellt der
    # Admin bewusst auf denselben "email_sent=False -> Link-Copy"-Pfad
    # zurueck, den es fuer deaktivierten SMTP bereits gibt (invite_token
    # wird ohnehin im Response zurueckgegeben, dieser Endpoint ist
    # admin-authentifiziert, keine Anti-Enumeration-Anforderung).
    invite_link = _invite_link_for(request, token)
    email_sent = send_invite_email(body.email, body.full_name, invite_link) if invite_link else False
    # N-897-10: ist ein Mailkanal konfiguriert, geht der Link einer externen
    # Compliance-Person NUR per Mail an sie -- nie in API-Antwort/Maske.
    # N-897-10: nur wenn die Mail wirklich versendet wurde; sonst Link anzeigen.
    mail_only = user.role == COMPLIANCE_REVIEWER_ROLE and mail_configured() and email_sent
    return InviteResponse(
        user_id=user.id, username=user.username,
        invite_token=None if mail_only else token, invite_expires_at=expires_at, email_sent=email_sent,
        link_delivery="nur_email" if mail_only else (
            "anzeige_mailfehler" if user.role == COMPLIANCE_REVIEWER_ROLE and mail_configured() else "anzeige"),
    )


def _invite_guard_key(request: Request) -> str:
    """IP-basierter Guard-Key fuer die OEFFENTLICHEN Invite-Endpoints — drosselt
    Token-Enumeration / Brute-Force / DoS (Token ist 256-bit, aber Defense-in-depth)."""
    return "invite:" + _login_guard_key(request, "invite")


def _resolve_invite_guarded(db: Session, token: str, request: Request) -> User:
    """Wie _resolve_invite, aber mit IP-Rate-Limit: Lockout nach zu vielen
    ungueltigen/abgelaufenen Token-Versuchen von derselben Quelle (429)."""
    key = _invite_guard_key(request)
    decision = login_attempt_guard.check(key)
    if not decision.allowed:
        raise HTTPException(
            status_code=429,
            detail=decision.reason or "Zu viele Versuche. Bitte später erneut versuchen.",
            headers={"Retry-After": str(decision.retry_after_seconds)},
        )
    try:
        user = _resolve_invite(db, token)
    except HTTPException as exc:
        if exc.status_code in (404, 410):
            login_attempt_guard.register_failure(key)
        raise
    login_attempt_guard.register_success(key)
    return user


@router.get("/invite/{token}", response_model=InvitePreview)
def invite_preview(token: str, request: Request, db: Session = Depends(get_db)):
    """Public: validiert den Token und liefert Anzeige-Infos fuer die Set-Passwort-Maske."""
    user = _resolve_invite_guarded(db, token, request)
    return InvitePreview(username=user.username, full_name=user.full_name)


@router.post("/invite/accept", response_model=TokenResponse)
def invite_accept(body: InviteAccept, request: Request, db: Session = Depends(get_db)):
    """Public: Mitarbeiter setzt sein Passwort per Token. Token wird verbraucht.
    Loggt direkt ein -> beim ersten Login erzwingt das 2FA-Gate das Enrollment."""
    _refuse_local_human_login()
    user = _resolve_invite_guarded(db, body.token, request)
    # AUTH-TEN-08 (Codex-Audit 2026-08-25): derselbe read-then-write-Einmal-
    # vertrag-Race wie beim Passwort-Reset (siehe password_reset_confirm) --
    # zwei parallele Requests mit demselben Invite-Token konnten bisher
    # beide die Gueltigkeitspruefung in _resolve_invite bestehen. Atomarer
    # CAS claimt den Token zuerst; ein konkurrierender Verlierer bekommt
    # denselben 404 wie ein bereits verbrauchter Token (_resolve_invite
    # findet dann ohnehin keine Zeile mehr -- aber DAS ist erst der naechste
    # Request; FUER DIESEN Request muss das rowcount-Ergebnis entscheiden).
    invite_token_hash = _hash_invite_token(str(body.token or "").strip())
    claim = db.execute(
        _sa_update(User)
        .where(User.id == user.id, User.invite_token_hash == invite_token_hash)
        .values(invite_token_hash=None, invite_expires_at=None)
    )
    if claim.rowcount == 0:
        raise HTTPException(status_code=404, detail="Einladungslink ungültig oder bereits verwendet.")
    user.password_hash = hash_password(body.password)
    user.invite_token_hash = None  # ORM-Objekt synchron halten (Core-Update oben)
    user.invite_expires_at = None
    user.must_change_password = 0
    user.updated_at = _now()
    # N-897-02: Passwort selbst gesetzt; Konto damit aktiviert.
    user.credentials_set_by = CREDENTIALS_SET_BY_SELF
    user.credentials_set_at = user.updated_at
    if not user.activated_at:
        user.activated_at = user.updated_at
    log(db, user_id=user.id, user_name=user.full_name,
        table_name="users", record_id=user.id, action="INVITE_ACCEPT",
        field_name="user_agent", new_value=short_user_agent(request),
        ip_address=_extract_client_ip(request))
    db.commit()
    db.refresh(user)
    return _issue_token_response(user, db, request)


def _resolve_invite(db: Session, token: str) -> User:
    """Findet den User zum (gueltigen, nicht abgelaufenen) Invite-Token oder 404/410."""
    if not token or not str(token).strip():
        raise HTTPException(status_code=404, detail="Ungültiger Einladungslink.")
    token_hash = _hash_invite_token(str(token).strip())
    user = find_user_for_authentication(
        db, User.invite_token_hash == token_hash, User.deleted_at.is_(None),
    )
    if not user:
        raise HTTPException(status_code=404, detail="Einladungslink ungültig oder bereits verwendet.")
    exp = getattr(user, "invite_expires_at", None)
    if exp and str(exp).strip() and _now() > str(exp).strip():
        raise HTTPException(status_code=410, detail="Einladungslink abgelaufen. Bitte neue Einladung anfordern.")
    return user


@users_router.put("/{user_id}", response_model=UserResponse)
def update_user(
    user_id: str,
    body: UserUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin)
):
    user = db.query(User).filter(User.id == user_id, User.deleted_at.is_(None)).first()
    if not user:
        raise HTTPException(status_code=404, detail="Benutzer nicht gefunden")
    # E1 (2026-06-14): Mandanten-Trennung — Firmen-Admin darf nur User des eigenen
    # Tenants aendern (spiegelt die List-Sichtbarkeit). super_admin = alle. 404 statt
    # 403, damit die Existenz fremder User nicht geleakt wird.
    if getattr(current_user, "role", None) != "super_admin":
        utid = (getattr(current_user, "tenant_id", None) or "").strip()
        from config import settings as _settings
        strict = getattr(_settings, "strict_tenant_isolation", False)
        if utid:
            ttid = (getattr(user, "tenant_id", None) or "").strip()
            visible = (ttid == utid) or ((not strict) and ttid == "")
            if not visible:
                raise HTTPException(status_code=404, detail="Benutzer nicht gefunden")
        elif _effective_strict_tenant_isolation(_settings):
            # SEC-2 (2026-07-23): siehe _assert_user_visible_to -- selbe Ausnahme
            # fuer den Mutations-Pfad (nicht nur die Sichtbarkeits-Liste).
            ttid = (getattr(user, "tenant_id", None) or "").strip()
            if ttid:
                raise HTTPException(status_code=404, detail="Benutzer nicht gefunden")
    if user_id == current_user.id:
        if body.is_active is not None and not body.is_active:
            raise HTTPException(status_code=400, detail="Eigenes Konto kann nicht deaktiviert werden")
        if body.role is not None:
            raise HTTPException(status_code=400, detail="Eigene Rolle kann nicht geändert werden")
    _ALLOWED_USER_UPDATE_FIELDS = {"full_name", "email", "role", "is_active"}
    updates = {
        f: v for f, v in body.model_dump(exclude_none=True).items()
        if f in _ALLOWED_USER_UPDATE_FIELDS
    }
    # N-897-02: Identitaet, E-Mail und Rolle externer Compliance-Konten aendert
    # kein Admin (nur Deaktivieren); niemand wird per Rollenwechsel zur
    # externen Compliance-Person (nur per Einladung mit selbst gesetztem Passwort).
    reviewer_locked = {f for f, v in updates.items()
                       if f != "is_active" and v != getattr(user, f, None)}
    if (user.role == COMPLIANCE_REVIEWER_ROLE and reviewer_locked) or (
        updates.get("role") == COMPLIANCE_REVIEWER_ROLE and user.role != COMPLIANCE_REVIEWER_ROLE
    ):
        raise HTTPException(status_code=403, detail={
            "reason_code": "COMPLIANCE_REVIEWER_ADMIN_CHANGE_FORBIDDEN",
            "message": ("Externe Compliance-Konten: nur Deaktivieren durch Admins; "
                        "neue Konten per Einladung."),
        })
    # K-27: die E-Mail-Adresse eines Kundenportal-Kontos ist der Zustellweg fuer
    # Aktivierung und Passwort-Reset. Koennte ein Admin sie umstellen, liesse sich
    # das Kundenpasswort ueber einen Reset an eine eigene Adresse uebernehmen.
    if user.role == CLIENT_ROLE and "email" in updates and (updates["email"] or None) != (user.email or None):
        raise HTTPException(status_code=403, detail={
            "reason_code": "CLIENT_PASSWORD_NOT_SETTABLE_BY_STAFF",
            "message": ("Die E-Mail-Adresse eines Kundenportal-Kontos ändert kein Mitarbeitender. "
                        "Bitte den Zugang deaktivieren und in der Kundenakte neu ausstellen."),
        })
    # AUTH-TEN-03 (Codex-Audit 2026-08-25): Deaktivierung und Rollenaenderung
    # sind sicherheitsrelevant genau wie ein Passwortwechsel (AUTH-TEN-01) --
    # ohne Session-Widerruf blieb ein bereits ausgestelltes Access-/Refresh-
    # Token nach beidem weiter gueltig und wechselte stillschweigend in den
    # neuen Berechtigungsumfang, ohne dass sich der User erneut authentisieren
    # musste. Erkennung VOR der Mutation, weil danach der alte Wert weg ist.
    is_being_deactivated = "is_active" in updates and not updates["is_active"] and bool(user.is_active)
    is_role_changing = "role" in updates and updates["role"] != user.role
    needs_session_revocation = is_being_deactivated or is_role_changing
    # IAM-JML-002 (B2B-Trust-Audit Runde 2, 2026-10-05): ein Rollenwechsel WEG
    # von 'client' muss die 1:1-ClientLogin-Linkage deaktivieren -- sonst
    # bleibt ein befoerderter Ex-Kunde dauerhaft als aktiver Kunden-Login
    # verknuepft (get_linked_client_for_user_or_404 und der Duplikat-Guard in
    # create_client_login lesen beide is_active==1). routers/tenants.py
    # verhindert eine Tenant-Neuzuweisung bereits explizit, solange diese
    # Linkage aktiv ist -- dieselbe Invariante galt bisher nicht hier.
    is_leaving_client_role = is_role_changing and user.role == "client"
    # H-179 N-927S-01: E-Mail-Aenderungen mit Feld und (maskiertem) alt/neu
    # protokollieren -- vorher stand nur "UPDATE users" ohne Feld im Audit.
    old_email = user.email
    is_email_changing = "email" in updates and (updates["email"] or None) != (old_email or None)
    if is_email_changing:
        assert_email_free(db, updates["email"], user.tenant_id,
                          strict=_effective_strict_tenant_isolation(_cfg), exclude_user_id=user.id)

    for field, value in updates.items():
        if field == "is_active":
            setattr(user, field, 1 if value else 0)
        else:
            setattr(user, field, value)

    if needs_session_revocation:
        user.token_revoked_before = _now()
        revoke_all_for_user(db, user.id)
    if is_role_changing:
        # N-897-03: alte Kalender-Feed-Tokens gelten nach einem Rollenwechsel nicht weiter.
        user.calendar_feed_token_hash = None
        user.calendar_feed_token_created_at = None

    if is_leaving_client_role:
        from models.client_login import ClientLogin
        db.query(ClientLogin).filter(
            ClientLogin.user_id == user.id,
            ClientLogin.is_active == 1,
        ).update({"is_active": 0})

    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="users", record_id=user_id, action="UPDATE",
        field_name="role" if is_role_changing else None,
        new_value=updates.get("role") if is_role_changing else None)
    if is_email_changing:
        log(db, user_id=current_user.id, user_name=current_user.full_name,
            table_name="users", record_id=user_id, action="UPDATE", field_name="email",
            old_value=_mask_email_for_audit(old_email), new_value=_mask_email_for_audit(updates["email"]))
    _commit_user_update(db)
    db.refresh(user)
    return user


def _mask_email_for_audit(value) -> str | None:
    """Maskierte E-Mail fuers Audit: erstes Zeichen des lokalen Teils, ein
    allfaelliges ``+alias`` als ``+…`` und die Domain (``c***+…@firma.example``).
    Genug, um eine Aenderung der Postfach-Identitaet zu erkennen, ohne die
    Adresse im Klartext ins Protokoll zu schreiben."""
    raw = str(value or "").strip()
    if not raw:
        return None
    if "@" not in raw:
        return raw[:1] + "***"
    local, _, domain = raw.rpartition("@")
    base, plus, _alias = local.partition("+")
    return (base[:1] + "***") + ("+…" if plus else "") + "@" + domain


COMPROMISE_MAX_BACKDATE_DAYS = 30


@users_router.post("/{user_id}/compromise", response_model=UserResponse)
def compromise_user(
    user_id: str,
    body: UserCompromise,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """N-897-13: Konto wegen (Verdacht auf) Kompromittierung widerrufen.
    Begruendung Pflicht, auditiert; das Konto wird deaktiviert, alle Sitzungen
    beendet, und jede Freigabe dieses Kontos ab ``compromised_since`` gilt im
    Gate nicht mehr (KYC-Zweitfreigabe, Policy-Aktivierung). Endgueltig."""
    user = db.query(User).filter(User.id == user_id, User.deleted_at.is_(None)).first()
    if not user:
        raise HTTPException(status_code=404, detail="Benutzer nicht gefunden")
    _assert_user_visible_to(current_user, user)
    if user.id == current_user.id:
        raise HTTPException(status_code=400, detail="Eigenes Konto kann nicht widerrufen werden")
    if user.compromised_since:
        raise HTTPException(status_code=409, detail={
            "reason_code": "USER_ALREADY_COMPROMISED",
            "message": "Das Konto ist bereits wegen Kompromittierung widerrufen.",
        })
    try:
        since = datetime.fromisoformat(str(body.compromised_since).replace("Z", "+00:00"))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Der Zeitpunkt der Kompromittierung muss ein gültiger Zeitpunkt sein (JJJJ-MM-TTThh:mm).") from exc
    if since.tzinfo is None:
        since = since.replace(tzinfo=timezone.utc)
    now = _now()
    since_iso = since.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    if since_iso > now:
        raise HTTPException(status_code=422, detail="Der Zeitpunkt der Kompromittierung darf nicht in der Zukunft liegen.")
    # N-897-16: rueckdatierbar hoechstens 30 Tage und nie vor der Aktivierung
    # (bzw. Anlage) des Kontos -- keine rueckwirkende Entwertung beliebig alter Freigaben.
    earliest = (datetime.now(timezone.utc) - timedelta(days=COMPROMISE_MAX_BACKDATE_DAYS)).strftime(
        "%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    floor = str(user.activated_at or user.created_at or "")
    if since_iso < earliest or (floor and since_iso < floor):
        raise HTTPException(status_code=422, detail={
            "reason_code": "COMPROMISE_BACKDATE_INVALID",
            "message": (f"Der Zeitpunkt der Kompromittierung darf höchstens {COMPROMISE_MAX_BACKDATE_DAYS} Tage "
                        "zurückliegen und nicht vor der Aktivierung des Kontos."),
        })
    backdated_days = (datetime.now(timezone.utc) - since.astimezone(timezone.utc)).days
    user.compromised_since = since_iso
    user.compromised_at = now
    user.compromised_by = current_user.id
    user.compromise_reason = body.reason
    user.is_active = 0
    user.token_revoked_before = now
    user.calendar_feed_token_hash = None
    user.calendar_feed_token_created_at = None
    user.updated_at = now
    revoke_all_for_user(db, user.id)
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="users", record_id=user.id, action="COMPROMISE",
        field_name="compromised_since",
        new_value=f"{since_iso}; rueckwirkend {backdated_days} Tage; Grund: {body.reason}",
        ip_address=_extract_client_ip(request))
    db.commit()
    db.refresh(user)
    # N-897-16: die betroffene Person erfaehrt es (falls ein Mailkanal besteht).
    send_compromise_notice_email(user.email, user.full_name, since_iso, current_user.full_name)
    return user


@users_router.put("/{user_id}/password", response_model=UserResponse)
def reset_user_password(
    user_id: str,
    body: UserPasswordReset,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    # E1 (2026-06-14): Self-Service (eigenes Passwort) ODER Admin-Reset (fremdes).
    is_self = (current_user.id == user_id)
    if not is_self and getattr(current_user, "role", None) not in ("admin", "super_admin"):
        raise HTTPException(status_code=403, detail="Nur das eigene Passwort oder als Admin änderbar.")
    user = db.query(User).filter(User.id == user_id, User.deleted_at.is_(None)).first()
    if not user:
        raise HTTPException(status_code=404, detail="Benutzer nicht gefunden")
    # SEC (2026-07-23, unabhaengiges Audit): Mandanten-Trennung fuer den Admin-
    # Reset-Zweig. Ohne diesen Check konnte ein tenant-gebundener Firmen-Admin
    # (role='admin') das Passwort JEDES Users setzen -- auch von Usern eines
    # fremden Tenants -- weil hier (im Unterschied zu resend_invite/revoke_invite/
    # update_user) nie ein Tenant-Sichtbarkeits-Check stattfand. 404 statt 403,
    # damit die Existenz eines fremden Users nicht geleakt wird (siehe
    # _assert_user_visible_to).
    if not is_self:
        _assert_user_visible_to(current_user, user)
        # K-27: das Passwort eines Kundenportal-Kontos setzt nie ein Mitarbeitender.
        if user.role == CLIENT_ROLE:
            raise HTTPException(status_code=403, detail={
                "reason_code": "CLIENT_PASSWORD_NOT_SETTABLE_BY_STAFF",
                "message": ("Das Passwort eines Kundenportal-Kontos setzt nur die Kundin oder der Kunde "
                            "selbst. Bitte in der Kundenakte einen neuen Aktivierungslink ausstellen."),
            })
        # N-897-02: das Passwort externer Compliance-Konten setzt nie ein Admin.
        if user.role == COMPLIANCE_REVIEWER_ROLE:
            raise HTTPException(status_code=403, detail={
                "reason_code": "COMPLIANCE_REVIEWER_ADMIN_CHANGE_FORBIDDEN",
                "message": "Das Passwort externer Compliance-Konten setzt nur die Person selbst.",
            })
    # 2026-07-25 (Generalaudit): siehe change_password oben -- Self-Zweig
    # braucht dieselbe Ausnahme fuer den erzwungenen Erst-Passwortwechsel
    # (dieser Endpoint wird laut test_self_service_password_endpoint_
    # reachable_when_must_change GENAU DAFUER vom Frontend-Modal genutzt --
    # nahtloser Weiterzugriff erwartet). Der ADMIN-Reset-Zweig (not is_self)
    # bekommt die Ausnahme NICHT -- das ist genau der Account-Takeover-
    # Remediation-Fall, wo ein bereits gestohlenes Token des FREMDEN Users
    # sofort (nicht erst nach bis zu 8h) sterben muss.
    was_forced_change = bool(user.must_change_password)
    user.password_hash = hash_password(body.new_password)
    # Self -> Flag loeschen (erledigt). Admin-Reset -> Flag setzen (Mitarbeiter
    # muss das vom Admin gesetzte Passwort beim naechsten Login aendern).
    user.must_change_password = 0 if is_self else 1
    user.updated_at = _now()
    user.credentials_set_by = CREDENTIALS_SET_BY_SELF if is_self else current_user.id
    user.credentials_set_at = user.updated_at
    if not is_self or not was_forced_change:
        user.token_revoked_before = _now()
        # AUTH-TEN-01 (Codex-Audit 2026-08-25): dieselbe Luecke wie
        # password_reset_confirm oben -- token_revoked_before widerruft nur
        # Access-Tokens, ein bereits ausgestelltes Refresh-Token ueberlebte
        # bisher sowohl den Admin-Reset (fremder User) als auch den
        # regulaeren Self-Reset ueber diesen Legacy-Endpoint.
        revoke_all_for_user(db, user.id)
    log(
        db,
        user_id=current_user.id,
        user_name=current_user.full_name,
        table_name="users",
        record_id=user_id,
        action="PASSWORD_RESET",
    )
    db.commit()
    db.refresh(user)
    return user


def _assert_user_visible_to(current_user: User, user: User) -> None:
    """Mandanten-Trennung: Firmen-Admin darf nur eigene-Tenant-User sehen/ändern.
    super_admin alle. 404 (nicht 403), damit fremde Existenz nicht leakt."""
    if getattr(current_user, "role", None) == "super_admin":
        return
    utid = (getattr(current_user, "tenant_id", None) or "").strip()
    from config import settings as _settings
    strict = getattr(_settings, "strict_tenant_isolation", False)
    if not utid:
        # SEC-2 (2026-07-23): Ein tenant-loser Firmen-Admin sah bisher IMMER
        # alle User (auch fremder Tenants) -- unrestricted statt restricted.
        # Fix nur im effektiv strikten/Multi-Tenant-Kontext (_effective_strict_
        # tenant_isolation, Tier2/Shared-Cloud): dort ist ein tenant-loser Admin
        # ein Konfigurationsfehler und darf NICHT global sichtbar sein. Tier1/
        # Single-Tenant-BC (die ueberwiegende Mehrheit) bleibt unveraendert
        # (kein tenant_id gesetzt = alte Behavior), da dort tenant-lose Admins
        # das gewollte Legacy-Setup sind.
        if _effective_strict_tenant_isolation(_settings):
            ttid = (getattr(user, "tenant_id", None) or "").strip()
            if ttid:
                raise HTTPException(status_code=404, detail="Benutzer nicht gefunden")
        return
    ttid = (getattr(user, "tenant_id", None) or "").strip()
    visible = (ttid == utid) or ((not strict) and ttid == "")
    if not visible:
        raise HTTPException(status_code=404, detail="Benutzer nicht gefunden")


@users_router.post("/{user_id}/invite/resend", response_model=InviteResponse)
def resend_invite(
    user_id: str,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """E1 (2026-06-14): Einladung erneut senden — neuer Token + Ablauf für einen
    noch NICHT aktivierten Account (z.B. Link verloren / abgelaufen)."""
    user = db.query(User).filter(User.id == user_id, User.deleted_at.is_(None)).first()
    if not user:
        raise HTTPException(status_code=404, detail="Benutzer nicht gefunden")
    _assert_user_visible_to(current_user, user)
    # K-27: Kundenportal-Konten haben einen eigenen, kuerzer gueltigen Weg mit
    # Zustellnachweis (POST /clients/{client_id}/client-login/activation).
    if user.role == CLIENT_ROLE:
        raise HTTPException(status_code=409, detail=(
            "Kundenportal-Konto: den Aktivierungslink bitte in der Kundenakte neu ausstellen."))
    if not getattr(user, "invite_token_hash", None):
        raise HTTPException(status_code=409, detail="Konto ist bereits aktiviert — keine offene Einladung.")
    # E1 (2026-06-14, #107): Resend-Anti-Abuse — pro Ziel-User drosseln (wiederverwendeter
    # Guard). Verhindert Mail-Spam / Token-Rotation-Flut bei wiederholtem Klick.
    _resend_key = f"invite-resend:{user_id}"
    _resend_decision = login_attempt_guard.check(_resend_key)
    if not _resend_decision.allowed:
        raise HTTPException(
            status_code=429,
            detail=_resend_decision.reason or "Zu viele Einladungs-Versände. Bitte später erneut.",
            headers={"Retry-After": str(_resend_decision.retry_after_seconds)},
        )
    login_attempt_guard.register_failure(_resend_key)
    token = secrets.token_urlsafe(32)
    expires_at = (datetime.now(timezone.utc) + timedelta(days=_INVITE_TTL_DAYS)).strftime(
        "%Y-%m-%dT%H:%M:%S.%f"
    )[:-3] + "Z"
    user.invite_token_hash = _hash_invite_token(token)
    user.invite_expires_at = expires_at
    user.updated_at = _now()
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="users", record_id=user.id, action="INVITE_RESEND")
    db.commit()
    db.refresh(user)
    # RECOV-001 (Codex-Audit 2026-08-27): siehe identischer Kommentar in
    # invite_user().
    invite_link = _invite_link_for(request, token)
    email_sent = send_invite_email(getattr(user, "email", None), user.full_name, invite_link) if invite_link else False
    # N-897-10: nur wenn die Mail wirklich versendet wurde; sonst Link anzeigen.
    mail_only = user.role == COMPLIANCE_REVIEWER_ROLE and mail_configured() and email_sent
    return InviteResponse(
        user_id=user.id, username=user.username,
        invite_token=None if mail_only else token, invite_expires_at=expires_at, email_sent=email_sent,
        link_delivery="nur_email" if mail_only else (
            "anzeige_mailfehler" if user.role == COMPLIANCE_REVIEWER_ROLE and mail_configured() else "anzeige"),
    )


@users_router.delete("/{user_id}/invite", status_code=200)
def revoke_invite(
    user_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """E1 (2026-06-14): Offene Einladung zurückziehen. Der noch nie aktivierte
    Account wird soft-gelöscht (Link tot, kein verwaister Account)."""
    user = db.query(User).filter(User.id == user_id, User.deleted_at.is_(None)).first()
    if not user:
        raise HTTPException(status_code=404, detail="Benutzer nicht gefunden")
    _assert_user_visible_to(current_user, user)
    if not getattr(user, "invite_token_hash", None):
        raise HTTPException(status_code=409, detail="Konto ist bereits aktiviert — Einladung kann nicht zurückgezogen werden.")
    user.invite_token_hash = None
    user.invite_expires_at = None
    user.is_active = 0
    user.deleted_at = _now()
    user.updated_at = _now()
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="users", record_id=user.id, action="INVITE_REVOKE")
    db.commit()
    return {"revoked": True, "user_id": user_id}


@users_router.get("/{user_id}/adviser-registration", response_model=AdviserRegistrationResponse)
def get_adviser_registration(
    user_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    if current_user.role not in ("admin", "super_admin") and current_user.id != user_id:
        raise HTTPException(status_code=403, detail="Nur eigene Beraterregistrierung einsehbar")
    # SEC (2026-07-23, unabhaengiges Audit): Mandanten-Trennung -- ohne diesen
    # Check konnte ein tenant-gebundener Firmen-Admin die FINMA-Registrierungs-
    # daten (Registernummer, Ombudsstelle) eines Users eines FREMDEN Tenants
    # einsehen, weil hier nie ein Tenant-Sichtbarkeits-Check stattfand.
    if current_user.id != user_id:
        target_user = db.query(User).filter(
            User.id == user_id, User.deleted_at.is_(None),
        ).first()
        if target_user is not None:
            _assert_user_visible_to(current_user, target_user)
    reg = db.query(AdviserRegistration).filter(
        AdviserRegistration.user_id == user_id,
        AdviserRegistration.deleted_at.is_(None)
    ).first()
    if not reg:
        raise HTTPException(status_code=404, detail="Keine Beraterregistrierung gefunden")
    return reg


@users_router.put("/{user_id}/adviser-registration", response_model=AdviserRegistrationResponse)
def upsert_adviser_registration(
    user_id: str,
    body: AdviserRegistrationCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin)
):
    # SEC (2026-07-23, unabhaengiges Audit): Mandanten-Trennung -- ohne diesen
    # Check konnte ein tenant-gebundener Firmen-Admin die FINMA-Registrierungs-
    # daten eines Users eines FREMDEN Tenants anlegen/ueberschreiben, weil hier
    # (require_admin allein) nie ein Tenant-Sichtbarkeits-Check stattfand.
    target_user = db.query(User).filter(
        User.id == user_id, User.deleted_at.is_(None),
    ).first()
    if target_user is not None:
        _assert_user_visible_to(current_user, target_user)
    now = _now()
    reg = db.query(AdviserRegistration).filter(
        AdviserRegistration.user_id == user_id,
        AdviserRegistration.deleted_at.is_(None)
    ).first()
    if reg:
        for field, value in body.model_dump(exclude_none=True).items():
            setattr(reg, field, value)
        reg.updated_at = now
        action = "UPDATE"
    else:
        reg = AdviserRegistration(
            id=new_uuid(), user_id=user_id,
            created_at=now, updated_at=now, **body.model_dump()
        )
        db.add(reg)
        action = "CREATE"
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="adviser_registrations", record_id=reg.id, action=action)
    db.commit()
    db.refresh(reg)
    return reg
