"""AF-6 (AUDIT-FIX, 2026-10-23): Widerrufs-Untergrenzen und Massenwiderruf.

Zwei Quellen fuer "alles, was vor Zeitpunkt T ausgestellt wurde, ist
ungueltig":

1. je Benutzer: ``users.token_revoked_before`` (bestehend, AUTH-04 --
   Logout, Passwortwechsel, Mandantenwechsel).
2. global: ``settings.token_revoked_before`` (Env ``TOKEN_REVOKED_BEFORE``),
   wirkt ohne DB-Schreibzugriff fuer alle Benutzer.

Die effektive Untergrenze ist das Maximum beider. Sie gilt fuer Access-
Tokens (``iat``) UND Refresh-Tokens (``refresh_tokens.created_at``).

``revoke_all_sessions`` ist der Massenwiderruf (global oder je Mandant):
setzt ``token_revoked_before`` fuer alle betroffenen Benutzer, revoziert
alle aktiven Refresh-Tokens (Zeilen bleiben fuer die Reuse-Detection
erhalten) und schreibt einen Audit-Eintrag. Commit macht der Aufrufer.
"""
from __future__ import annotations

import json
import hmac
import math
import secrets
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

import config as _config
from config import settings
from models.refresh_token import RefreshToken
from models.users import User


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def parse_iso_ts(value) -> Optional[float]:
    """ISO-Zeitstempel (mit/ohne 'Z', mit/ohne Offset) -> Epoch-Sekunden.
    None bei leerem/unlesbarem Wert (der Auth-Pfad darf nicht crashen)."""
    if not value:
        return None
    raw = str(value).strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


# E-1 (2026-12-14): Startzeit dieses Backend-Prozesses (ganze Sekunden, weil
# ``iat`` ganzzahlig ist). Die Desktop-App startet ihr Backend je App-Start neu.
#
# Nachtrag 15.12.2026 (unabhaengige Abnahme): der Wert stammt aus
# ``config.PROCESS_STARTED_AT_TS`` (beim Prozessstart festgehalten, abgerundet)
# und NICHT aus dem Zeitpunkt, zu dem dieses Modul zum ersten Mal geladen wird.
# Vorher wurde das Modul erst beim ersten authentifizierten Request NACH der
# Anmeldung geladen; lag dazwischen eine Sekundengrenze, war das eben
# ausgestellte Token "aelter als der Prozess" und damit widerrufen.
PROCESS_STARTED_TS = float(math.floor(_config.PROCESS_STARTED_AT_TS))
_PROCESS_FLOOR_LOCK = threading.Lock()


def note_token_issued(issued_at) -> None:
    """Ein in DIESEM Prozess ausgestelltes Token liegt nie unter der
    Prozessgrenze: faellt sein (abgerundeter) Ausstellzeitpunkt unter die
    Grenze -- nur moeglich, wenn die Systemuhr nach dem Start zurueckgestellt
    wurde --, wird die Grenze auf diesen Zeitpunkt gesenkt. Sie wird nie
    angehoben. ``issued_at``: ``datetime`` oder Epoch-Sekunden."""
    global PROCESS_STARTED_TS
    try:
        ts = issued_at.timestamp() if isinstance(issued_at, datetime) else float(issued_at)
        floored = float(math.floor(ts))
    except (TypeError, ValueError, OverflowError, OSError):
        return
    with _PROCESS_FLOOR_LOCK:
        if floored < PROCESS_STARTED_TS:
            PROCESS_STARTED_TS = floored


def desktop_launch_floor_ts() -> Optional[float]:
    """E-1: in der Desktop-App (``desktop_launch_token`` gesetzt, je App-Start
    neu) gilt jedes Token eines frueheren App-Laufs als widerrufen -- Access-
    (``iat``) wie Refresh-Token (``created_at``). Nach einem Neustart der App
    ist eine neue Anmeldung noetig; ein Neuladen der Oberflaeche im selben Lauf
    bleibt angemeldet. Server-/Dev-Betrieb (ohne Launch-Token): keine Grenze."""
    if not str(getattr(settings, "desktop_launch_token", None) or "").strip():
        return None
    # Abgerundet: Vergleich ist ``iat < Grenze``; ein Token aus der Startsekunde
    # selbst (gleiche Sekunde) gilt als in diesem Lauf ausgestellt.
    return float(math.floor(PROCESS_STARTED_TS))


# B4 (Codex H-285/H-287, 17.12.2026): die Zeitgrenze oben trennt zwei
# Prozessgenerationen nicht, wenn Ausstellung (alter Lauf) und Neustart in
# DIESELBE Sekunde fallen (``iat`` ganzzahlig, Vergleich ``iat < Grenze``; ein
# ``<=`` wuerde eigene Tokens der Startsekunde treffen). Deshalb zusaetzlich
# eine Bindung an die Startgeneration, ganz ohne Uhr:
#
# * Access-Token: Claim ``dgen`` = Zufallswert dieses Prozesses.
# * Refresh-Token: der Hash jedes in diesem Prozess ausgestellten Tokens steht
#   in einer Menge im Arbeitsspeicher (kein Schema, nichts auf der Platte).
#
# Nur in der Desktop-App (Launch-Token gesetzt). Server-/Dev-Betrieb: kein
# Claim, keine Pruefung -- mehrere Webprozesse teilen keinen Arbeitsspeicher.
PROCESS_GENERATION = secrets.token_urlsafe(16)
_GENERATION_REFRESH_HASHES: set[str] = set()


def desktop_generation() -> Optional[str]:
    """Startgeneration dieses Prozesses in der Desktop-App, sonst ``None``."""
    if not str(getattr(settings, "desktop_launch_token", None) or "").strip():
        return None
    return PROCESS_GENERATION


def access_token_generation_ok(claim) -> bool:
    """Desktop: nur ein Access-Token DIESER Startgeneration gilt (fehlender
    oder fremder Claim -> abgelehnt). Server-/Dev-Betrieb: immer ``True``."""
    generation = desktop_generation()
    if generation is None:
        return True
    return isinstance(claim, str) and hmac.compare_digest(claim.encode("utf-8"), generation.encode("utf-8"))


def note_refresh_token_issued(token_hash: str) -> None:
    if desktop_generation() is not None and token_hash:
        with _PROCESS_FLOOR_LOCK:
            _GENERATION_REFRESH_HASHES.add(str(token_hash))


def refresh_token_generation_ok(token_hash: str) -> bool:
    """Desktop: nur ein in DIESER Startgeneration ausgestellter Refresh-Token
    gilt. Server-/Dev-Betrieb: immer ``True``."""
    if desktop_generation() is None:
        return True
    with _PROCESS_FLOOR_LOCK:
        return str(token_hash) in _GENERATION_REFRESH_HASHES


def global_revoked_before_ts() -> Optional[float]:
    candidates = [parse_iso_ts(getattr(settings, "token_revoked_before", None)), desktop_launch_floor_ts()]
    present = [c for c in candidates if c is not None]
    return max(present) if present else None


def effective_revoked_before_ts(user: User | None) -> Optional[float]:
    """Maximum aus globaler und benutzerbezogener Untergrenze (None = keine)."""
    candidates = [global_revoked_before_ts()]
    if user is not None:
        candidates.append(parse_iso_ts(getattr(user, "token_revoked_before", None)))
    present = [c for c in candidates if c is not None]
    return max(present) if present else None


@dataclass(frozen=True)
class MassRevocationResult:
    revoked_before: str
    scope: str
    tenant_id: Optional[str]
    users: int
    refresh_tokens: int


def revoke_all_sessions(
    db: Session,
    *,
    actor_user_id: str,
    actor_name: str,
    tenant_id: Optional[str] = None,
    ip_address: Optional[str] = None,
) -> MassRevocationResult:
    """Massenwiderruf. ``tenant_id=None`` = global (alle Mandanten; nur fuer
    Betreiberpfade wie die CLI -- auf PostgreSQL unter explizitem
    Operator-Bypass). Mit ``tenant_id`` nur Benutzer dieses Mandanten;
    Benutzer ohne tenant_id zaehlen zum Default-Mandanten (wie beim Login).
    """
    from models.tenant import DEFAULT_TENANT_ID
    from services.audit import log
    from services.tenant_context import operator_bypass

    now = _now_iso()
    tid = str(tenant_id or "").strip() or None

    def _apply() -> MassRevocationResult:
        user_filter = []
        if tid is not None:
            if tid == DEFAULT_TENANT_ID:
                user_filter.append(or_(User.tenant_id == tid, User.tenant_id.is_(None)))
            else:
                user_filter.append(User.tenant_id == tid)
        user_ids = select(User.id).where(*user_filter)
        users_updated = db.execute(
            update(User)
            .where(*user_filter)
            .values(token_revoked_before=now, updated_at=now)
            .execution_options(synchronize_session=False)
        ).rowcount or 0
        refresh_updated = db.execute(
            update(RefreshToken)
            .where(RefreshToken.revoked_at.is_(None), RefreshToken.user_id.in_(user_ids))
            .values(revoked_at=now)
            .execution_options(synchronize_session=False)
        ).rowcount or 0
        result = MassRevocationResult(
            revoked_before=now,
            scope="tenant" if tid is not None else "global",
            tenant_id=tid,
            users=int(users_updated),
            refresh_tokens=int(refresh_updated),
        )
        # audit_log.action ist ein festes ENUM -> 'UPDATE' auf users, Details
        # als JSON im new_value (keine Schema-Aenderung noetig).
        log(
            db,
            user_id=actor_user_id,
            user_name=actor_name,
            table_name="users",
            record_id=tid or "*",
            action="UPDATE",
            field_name="token_revoked_before",
            new_value=json.dumps({
                "scope": result.scope,
                "tenant_id": tid,
                "revoked_before": now,
                "users": result.users,
                "refresh_tokens": result.refresh_tokens,
            }, sort_keys=True),
            ip_address=ip_address,
            tenant_id=tid,
        )
        return result

    if tid is None:
        with operator_bypass(db):
            outcome = _apply()
    else:
        outcome = _apply()
    # Identity-Map nachziehen (Core-UPDATE aktualisiert geladene Objekte nicht).
    db.expire_all()
    return outcome

# ---------------------------------------------------------------------------
# C-H225-03: serverseitige Leerlaufgrenze einer Anmeldesitzung (ASVS V3.3.2 L2).
#
# Vorher galt die 30-Minuten-Grenze nur in der Oberflaeche (session-security.js);
# ein gestohlenes Token oder ein manipulierter Client umging sie, und ein
# fehlgeschlagener Logout-Aufruf liess die Sitzung serverseitig weiterleben.
#
# Sitzung = Refresh-Token-Familie. Das Access-Token traegt deren ID im Claim
# ``sid``. Massgeblich ist die aktive (nicht widerrufene) Zeile der Familie:
#
# * letzte Aktivitaet = ``last_activity_at`` (sonst ``created_at``);
# * aelter als ``settings.session_idle_minutes`` -> Familie widerrufen, 401;
# * Familie widerrufen/abgelaufen (Logout, Passwortwechsel, 12-h-Obergrenze) -> 401;
# * sonst wird die Aktivitaet hoechstens alle ``session_activity_write_seconds``
#   atomar fortgeschrieben (begrenzte Schreibfrequenz).
#
# Eine Token-Erneuerung (Refresh) zaehlt NICHT als Aktivitaet: der Nachfolger
# uebernimmt den Aktivitaetszeitpunkt seines Vorgaengers (services/refresh_tokens.py).
#
# Access-Tokens ohne ``sid`` (Altbestand, Fehlpfad bei der Familienausstellung)
# koennen nicht verlaengert werden: sie gelten hoechstens die Leerlauffrist ab
# Ausstellung (``iat``).
# ---------------------------------------------------------------------------

SESSION_IDLE_EXPIRED = "SESSION_IDLE_EXPIRED"
SESSION_ENDED = "SESSION_ENDED"


def _iso(moment: datetime) -> str:
    return moment.isoformat().replace("+00:00", "Z")


def _parse(value) -> datetime | None:
    ts = parse_iso_ts(value)
    return datetime.fromtimestamp(ts, tz=timezone.utc) if ts is not None else None


def idle_limit() -> timedelta:
    return timedelta(minutes=max(1, int(settings.session_idle_minutes)))


def last_activity(row: RefreshToken) -> datetime | None:
    return _parse(row.last_activity_at) or _parse(row.created_at)


def is_idle(row: RefreshToken, now: datetime | None = None) -> bool:
    seen = last_activity(row)
    if seen is None:
        return True
    return (now or datetime.now(timezone.utc)) - seen > idle_limit()


def check_unbound_token(iat_ts) -> str | None:
    """Token ohne Sitzungsbindung: hoechstens die Leerlauffrist ab Ausstellung."""
    try:
        issued = datetime.fromtimestamp(float(iat_ts), tz=timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return SESSION_ENDED
    if datetime.now(timezone.utc) - issued > idle_limit():
        return SESSION_IDLE_EXPIRED
    return None


def check_and_touch(db: Session, user_id: str, session_id: str) -> str | None:
    """None = Sitzung aktiv (Aktivitaet ggf. fortgeschrieben), sonst Reason-Code.

    Laeuft nach der Kontobindung der Session (RLS-Kontext des Kontos)."""
    now = datetime.now(timezone.utc)
    row = (
        db.query(RefreshToken)
        .filter(
            RefreshToken.family_id == str(session_id),
            RefreshToken.user_id == str(user_id),
            RefreshToken.revoked_at.is_(None),
        )
        .order_by(RefreshToken.created_at.desc())
        .first()
    )
    if row is None:
        return SESSION_ENDED
    expires = _parse(row.expires_at)
    if expires is not None and expires <= now:
        return SESSION_ENDED
    if is_idle(row, now):
        revoke_session_family(db, row.family_id)
        db.commit()
        return SESSION_IDLE_EXPIRED
    seen = last_activity(row)
    write_every = timedelta(seconds=max(1, int(settings.session_activity_write_seconds)))
    if seen is not None and now - seen >= write_every:
        threshold = _iso(now - write_every)
        db.execute(
            update(RefreshToken)
            .where(
                RefreshToken.id == row.id,
                RefreshToken.revoked_at.is_(None),
                or_(RefreshToken.last_activity_at.is_(None), RefreshToken.last_activity_at < threshold),
            )
            .values(last_activity_at=_iso(now))
            .execution_options(synchronize_session=False)
        )
        db.commit()
    return None

def revoke_session_family(db: Session, family_id: str) -> int:
    """Alle noch aktiven Tokens einer Sitzung (Familie) widerrufen."""
    result = db.execute(
        update(RefreshToken)
        .where(RefreshToken.family_id == str(family_id), RefreshToken.revoked_at.is_(None))
        .values(revoked_at=_iso(datetime.now(timezone.utc)))
        .execution_options(synchronize_session="fetch")
    )
    return int(result.rowcount or 0)
