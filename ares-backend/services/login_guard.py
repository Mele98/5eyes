"""AUTH-03: Persistenter/geteilter Brute-Force-Login-Guard.

Frueher hielt ``LoginAttemptGuard`` Zaehler + Lockout in In-Memory-Dicts
(``self._failures`` / ``self._locked_until``). Auf einer gehosteten App mit
mehreren Worker-Prozessen war das Limit dadurch effektiv ``N x max`` (jeder
Worker zaehlt separat) und ein Neustart (Deploy/Crash) hat den Lockout
zurueckgesetzt -> Brute-Force/Credential-Stuffing praktikabel.

Diese Fassung persistiert Zaehler + Lockout in der DB (Tabellen
``login_attempts`` / ``login_lockouts``, siehe ``models/login_attempt.py``),
sodass alle Worker denselben Zustand teilen und Lockouts restart-fest sind.

Design / Vertrag:
- Das oeffentliche Interface (``check`` / ``register_failure`` /
  ``register_success`` + ``LoginGuardDecision`` mit ``allowed`` /
  ``retry_after_seconds`` / ``reason``) bleibt 100% stabil — die Aufrufer in
  ``routers/auth.py`` muessen NICHT angepasst werden.
- Jeder Aufruf holt sich eine eigene Connection ueber eine standalone Engine
  (Muster analog ``services/account_recovery.py``), damit Aufrufer keine
  Session uebergeben muessen und laufende Transaktionen nicht gestoert werden.
- Key-Normalisierung (``strip().lower()``) bleibt.
- ``login_rate_limit_enabled = False`` -> kompletter Bypass (Tier-1/Tests).
- Zaehlung/Upsert laufen in EINER Transaktion pro Aufruf -> korrekt unter
  Nebenlaeufigkeit (``register_failure``).
- Lazy-Cleanup abgelaufener Zeilen in ``check``/``register_failure`` (kein
  Scheduler).

Fail-closed (H-219 C-G1-17 / SG1-G1, ersetzt die fruehere Fail-open-Wahl):
- Kann der Guard seinen Zustand nicht lesen oder schreiben (jeder
  ``SQLAlchemyError`` in ``check`` / ``register_failure`` /
  ``register_success``), loest er ``LoginGuardUnavailable`` aus (Reason-Code
  ``AUTHENTICATION_GUARD_UNAVAILABLE``, HTTP 503, ohne DB-Interna). Eine nicht
  belegbare Schutzentscheidung gilt nie als Erlaubnis; der Login stellt in
  diesem Zustand kein Token aus. Die Verfuegbarkeit sichert die Startprobe
  (``self_probe``) und der Produktionsvalidator (Schalter muss aktiv sein).
- Schluessel werden nur als keyed Hash gespeichert (``_digest``): weder
  Benutzername noch IP stehen im Klartext in ``login_attempts`` /
  ``login_lockouts`` (H-219 C-G1-18/21).
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.schema import CreateIndex, CreateTable

from config import settings
from core.reason_codes import DomainError, ReasonCode
from services.tenant_context import is_postgres_bind

logger = logging.getLogger(__name__)

# Standalone-Engine-Cache (pro DB-URL), analog zur App-Engine, aber bewusst
# getrennt, damit die Guard-Transaktionen keine App-Session teilen.
_ENGINE_CACHE: dict[str, object] = {}


def _get_guard_engine():
    """Liefert eine standalone SQLAlchemy-Engine fuer den Guard.

    Nutzt dieselbe DB wie die App (``build_database_url``), aber eine eigene
    (gecachte) Engine. In Tests kann diese Funktion monkeypatch-t werden bzw.
    ``LoginAttemptGuard`` erhaelt eine Engine via Konstruktor-Argument.
    """
    from database import build_database_url, create_app_engine

    url = build_database_url(
        db_path=settings.db_path, db_key=getattr(settings, "db_key", None)
    )
    eng = _ENGINE_CACHE.get(url)
    if eng is None:
        # SEED-FK-HYGIENE (2026-11-05): dieselbe Fabrik wie die App-Engine --
        # vorher ein nacktes create_engine ohne die SQLite-Pragmas
        # (foreign_keys=ON, busy_timeout, journal_mode, SQLCipher-Parameter).
        eng = create_app_engine(
            db_path=settings.db_path, db_key=getattr(settings, "db_key", None), echo=False,
        )
        _ENGINE_CACHE[url] = eng
    return eng


@dataclass
class LoginGuardDecision:
    allowed: bool
    retry_after_seconds: int = 0
    reason: str | None = None


_LOCK_REASON = 'Zu viele Fehlversuche. Bitte später erneut versuchen.'
_UNAVAILABLE_MESSAGE = 'Die Anmeldung ist vorübergehend nicht möglich. Bitte später erneut versuchen.'
_DIGEST_LABEL = b"ares.login-guard.key.v1"


class LoginGuardUnavailable(DomainError):
    """H-219 C-G1-17: Der Login-Schutz kann seine Entscheidung nicht belegen.

    Typisiert und nicht enumerierend; die Ursache steht nur im Server-Log.
    Jeder Aufrufer bricht damit ab, bevor ein Token ausgestellt wird.
    """

    default_http_status = 503
    operation: str = ""


def guard_unavailable(operation: str) -> LoginGuardUnavailable:
    """Baut den typisierten Block; ``operation`` nur fuer Server-Log/Start-Status."""
    exc = LoginGuardUnavailable(ReasonCode.AUTHENTICATION_GUARD_UNAVAILABLE, _UNAVAILABLE_MESSAGE)
    exc.operation = operation
    return exc


def guard_digest(value: str) -> str:
    """Keyed Hash (HMAC-SHA256) eines Guard-Schluessels bzw. einer Kennung.

    Der Schutzschluessel wird aus dem Signaturgeheimnis abgeleitet (eigenes
    Label, also getrennt vom JWT-Gebrauch). Gleiche Eingabe -> gleicher Wert,
    damit Zaehler worker- und neustartfest bleiben; ohne Geheimnis nicht
    umkehrbar oder per Woerterbuch pruefbar.
    """
    secret = (getattr(settings, "secret_key", "") or "").encode("utf-8")
    key = hmac.new(secret, _DIGEST_LABEL, hashlib.sha256).digest()
    return hmac.new(key, (value or "").strip().lower().encode("utf-8"), hashlib.sha256).hexdigest()


def log_reference(value: str) -> str:
    """Gekuerzte, nicht umkehrbare Korrelations-Referenz fuer Logs (C-G1-21)."""
    return guard_digest(value)[:12]


class _GuardResetProxy:
    """Backwards-Compat: bildet das alte ``dict``-Interface auf DB-Reset ab.

    Nur ``.clear()`` wird tatsaechlich gebraucht (Test-Fixtures). Truncatet die
    zugeordnete Guard-Tabelle. Fehlt die Tabelle noch, ist das ein No-Op.
    """

    def __init__(self, guard: "LoginAttemptGuard", table: str) -> None:
        self._guard = guard
        self._table = table

    def clear(self) -> None:
        try:
            with self._guard._bind().begin() as conn:
                conn.execute(text(f"DELETE FROM {self._table}"))
        except SQLAlchemyError:
            pass  # Tabelle (noch) nicht vorhanden -> nichts zu leeren.

    def get(self, *_args, **_kwargs):  # pragma: no cover - defensiver Shim
        return None


class LoginAttemptGuard:
    """Brute-Force-Guard, DB-gestuetzt (persistent + worker-uebergreifend).

    :param engine: Optionale, explizite SQLAlchemy-Engine (fuer Tests). Ist
        keine gesetzt, wird pro Aufruf ``_get_guard_engine()`` genutzt (teilt
        die App-DB, gecachte standalone Engine).
    """

    def __init__(self, engine=None) -> None:
        self._engine = engine
        # Backwards-Compat-Shims: frueher hielt der Guard In-Memory-Dicts
        # ``_failures`` / ``_locked_until``. Bestehende Test-Fixtures rufen
        # ``guard._failures.clear()`` / ``guard._locked_until.clear()`` auf, um
        # den prozessweiten Zustand zwischen Tests zu resetten. Diese Proxies
        # bilden ``.clear()`` auf ein Leeren der DB-Tabellen ab, sodass die
        # Aufrufer (und routers/auth.py) unveraendert bleiben.
        self._failures = _GuardResetProxy(self, "login_attempts")
        self._locked_until = _GuardResetProxy(self, "login_lockouts")

    # ── Helpers ────────────────────────────────────────────────────────────
    @staticmethod
    def _now() -> datetime:
        return datetime.now(timezone.utc)

    @staticmethod
    def _normalize(username: str) -> str:
        # H-219: gespeichert wird nur der keyed Hash des normalisierten Schluessels.
        return "h1:" + guard_digest(username)

    @staticmethod
    def _to_iso(dt: datetime) -> str:
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"

    @staticmethod
    def _from_iso(value: str | None) -> datetime | None:
        if not value:
            return None
        raw = str(value).strip().replace("Z", "")
        for fmt in ("%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S"):
            try:
                return datetime.strptime(raw, fmt).replace(tzinfo=timezone.utc)
            except (ValueError, TypeError):
                continue
        return None

    def _bind(self):
        return self._engine if self._engine is not None else _get_guard_engine()

    def _ensure_tables(self, conn) -> None:
        """Legt die Tabellen an, falls (noch) nicht vorhanden.

        In der laufenden App erledigt das ``create_all``/Alembic beim Boot
        (siehe ``database.py::_create_or_migrate_schema``, dialekt-korrekt
        fuer SQLite UND Postgres); fuer standalone/Test-Engines oder sehr
        fruehe Aufrufe wird hier defensiv idempotent nachgezogen (kein
        Eingriff in database.py).

        AUTH-TEN-07 (Codex-Audit 2026-08-25): vorher rohes SQLite-DDL-Literal
        (``... AUTOINCREMENT ...``) -- das ist keine gueltige PostgreSQL-
        Syntax und wirft dort bei JEDEM Aufruf einen Syntaxfehler, VOR jeder
        "existiert schon"-Pruefung. Da alle drei oeffentlichen Methoden
        SQLAlchemyError abfangen und fail-open zurueckgeben, war der Guard
        auf Postgres dadurch bei JEDEM Login-Versuch stillschweigend
        wirkungslos. Jetzt ueber die echten ORM-Modelle (dieselbe Quelle wie
        die Alembic-Baseline-Migration) -- SQLAlchemy compiliert das DDL pro
        Dialekt korrekt.

        ``CreateTable(..., if_not_exists=True)`` statt ``Table.create(...,
        checkfirst=True)``: Letzteres prueft Existenz separat VOR dem CREATE
        (TOCTOU-Race unter echter Nebenlaeufigkeit -- zwei parallele
        Connections koennen beide "existiert nicht" sehen und beide CREATE
        versuchen, die zweite crasht dann mit "already exists", was den
        Guard fuer diesen Call fail-open macht). ``IF NOT EXISTS`` im DDL
        selbst ist dagegen atomar auf Statement-Ebene (SQLite UND Postgres
        unterstuetzen die Syntax).

        H-219 / C-H219-01 (PostgreSQL-Livetest): PostgreSQL prueft bei
        ``CREATE TABLE IF NOT EXISTS`` zuerst das CREATE-Recht auf dem Schema --
        auch wenn die Tabelle laengst existiert. Die normale App-Rolle hat (zu
        Recht) kein DDL-Recht; fail-closed haette damit JEDEN Login mit 503
        beantwortet (vorher, fail-open, war der Guard dort stillschweigend aus).
        Auf PostgreSQL legt ausschliesslich Alembic das Schema an; fehlt eine
        Tabelle, scheitert die folgende Abfrage und der Guard bleibt fail-closed.
        """
        if conn.dialect.name == "postgresql":
            return
        from models.login_attempt import LoginAttempt, LoginLockout

        for table in (LoginAttempt.__table__, LoginLockout.__table__):
            conn.execute(CreateTable(table, if_not_exists=True))
            for index in table.indexes:
                conn.execute(CreateIndex(index, if_not_exists=True))

    @staticmethod
    def _retention_start(now):
        """H-224: Fehlversuche so lange halten, wie das laengste Fenster zaehlt."""
        return now - timedelta(seconds=max(settings.login_window_seconds, settings.login_long_window_seconds))

    def _cleanup(self, conn, key: str, window_start_iso: str, now_iso: str) -> None:
        """Abgelaufene Fehlversuch-Zeilen + abgelaufene Lockouts entfernen."""
        conn.execute(
            text(
                "DELETE FROM login_attempts WHERE key = :key AND event_at < :ws"
            ),
            {"key": key, "ws": window_start_iso},
        )
        conn.execute(
            text(
                "DELETE FROM login_lockouts WHERE locked_until <= :now"
            ),
            {"now": now_iso},
        )

    # ── Public interface (STABIL — von routers/auth.py aufgerufen) ─────────
    def check(self, username: str) -> LoginGuardDecision:
        if not settings.login_rate_limit_enabled:
            return LoginGuardDecision(allowed=True)

        now = self._now()
        normalized = self._normalize(username)
        now_iso = self._to_iso(now)

        try:
            with self._bind().begin() as conn:
                self._ensure_tables(conn)
                self._cleanup(conn, normalized, self._to_iso(self._retention_start(now)), now_iso)
                row = conn.execute(
                    text(
                        "SELECT locked_until FROM login_lockouts WHERE key = :key"
                    ),
                    {"key": normalized},
                ).fetchone()
        except SQLAlchemyError as exc:  # H-219 C-G1-17: fail-closed
            logger.error("login_guard.check DB-Fehler (fail-closed): %s", type(exc).__name__)
            raise guard_unavailable("check") from exc

        locked_until = self._from_iso(row[0]) if row else None
        if locked_until and locked_until > now:
            retry_after = int((locked_until - now).total_seconds()) + 1
            return LoginGuardDecision(
                allowed=False,
                retry_after_seconds=retry_after,
                reason=_LOCK_REASON,
            )
        return LoginGuardDecision(allowed=True)

    def register_failure(self, username: str) -> LoginGuardDecision:
        if not settings.login_rate_limit_enabled:
            return LoginGuardDecision(allowed=True)

        now = self._now()
        normalized = self._normalize(username)
        window_start = now - timedelta(seconds=settings.login_window_seconds)
        now_iso = self._to_iso(now)
        ws_iso = self._to_iso(window_start)

        try:
            # EINE Transaktion: cleanup -> insert -> count -> (upsert lockout).
            # Kontrollrunde 2026-09-24: der Kommentar "die Transaktion
            # serialisiert die konkurrierenden Insert/Count-Sequenzen" gilt
            # NUR fuer SQLite (Datei-Lock beim Schreiben). Unter PostgreSQLs
            # Standard-Isolation (READ COMMITTED) sieht eine laufende
            # Transaktion die INSERTs anderer, noch nicht committeter
            # Transaktionen nicht -- mehrere gleichzeitige register_failure()-
            # Aufrufe fuer denselben Key (z.B. ein paralleler Credential-
            # Stuffing-Burst) koennen dadurch alle einen Count unterhalb des
            # Limits sehen, obwohl die kumulierte Anzahl das Limit laengst
            # ueberschritten hat -- der Lockout wird effektiv umgangen.
            # pg_advisory_xact_lock() serialisiert konkurrierende Transaktionen
            # mit demselben Key echt (blockiert bis zum Commit/Rollback der
            # haltenden Transaktion, wird am Transaktionsende automatisch
            # freigegeben) -- funktioniert auch OHNE eine bereits existierende
            # Zeile zu sperren (anders als FOR UPDATE, das eine Zeile braucht).
            # hashtext() bildet den beliebig langen Key auf eine int4-Lock-ID
            # ab; SQLite kennt diese Funktion nicht und braucht sie wegen des
            # Datei-Locks auch nicht.
            with self._bind().begin() as conn:
                if is_postgres_bind(conn):
                    conn.execute(
                        text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
                        {"key": normalized},
                    )
                self._ensure_tables(conn)
                self._cleanup(conn, normalized, self._to_iso(self._retention_start(now)), now_iso)
                conn.execute(
                    text(
                        "INSERT INTO login_attempts (key, event_at) "
                        "VALUES (:key, :now)"
                    ),
                    {"key": normalized, "now": now_iso},
                )
                count = conn.execute(
                    text(
                        "SELECT COUNT(*) FROM login_attempts "
                        "WHERE key = :key AND event_at >= :ws"
                    ),
                    {"key": normalized, "ws": ws_iso},
                ).scalar_one()
                # H-224: langes Fenster (Fehlversuche je Stunde).
                long_count = conn.execute(
                    text(
                        "SELECT COUNT(*) FROM login_attempts "
                        "WHERE key = :key AND event_at >= :ws"
                    ),
                    {"key": normalized, "ws": self._to_iso(now - timedelta(seconds=settings.login_long_window_seconds))},
                ).scalar_one()
                long_locked = long_count >= settings.login_long_max_attempts
                lock_seconds = (
                    max(settings.login_lockout_seconds, settings.login_long_lockout_seconds)
                    if long_locked else settings.login_lockout_seconds
                )

                if count >= settings.login_max_attempts or long_locked:
                    locked_until = now + timedelta(
                        seconds=lock_seconds
                    )
                    lu_iso = self._to_iso(locked_until)
                    # Upsert (portabel: DELETE + INSERT, key ist PK).
                    conn.execute(
                        text("DELETE FROM login_lockouts WHERE key = :key"),
                        {"key": normalized},
                    )
                    conn.execute(
                        text(
                            "INSERT INTO login_lockouts (key, locked_until) "
                            "VALUES (:key, :lu)"
                        ),
                        {"key": normalized, "lu": lu_iso},
                    )
        except SQLAlchemyError as exc:  # H-219 C-G1-17: fail-closed
            logger.error("login_guard.register_failure DB-Fehler (fail-closed): %s", type(exc).__name__)
            raise guard_unavailable("register_failure") from exc

        if count >= settings.login_max_attempts or long_locked:
            retry_after = int(lock_seconds) + 1
            return LoginGuardDecision(
                allowed=False,
                retry_after_seconds=retry_after,
                reason=_LOCK_REASON,
            )

        remaining = max(settings.login_max_attempts - count, 0)
        return LoginGuardDecision(
            allowed=True,
            retry_after_seconds=0,
            reason=f'Anmeldung fehlgeschlagen. Verbleibende Versuche: {remaining}.',
        )

    def register_success(self, username: str) -> None:
        if not settings.login_rate_limit_enabled:
            return
        normalized = self._normalize(username)
        try:
            with self._bind().begin() as conn:
                self._ensure_tables(conn)
                conn.execute(
                    text("DELETE FROM login_attempts WHERE key = :key"),
                    {"key": normalized},
                )
                conn.execute(
                    text("DELETE FROM login_lockouts WHERE key = :key"),
                    {"key": normalized},
                )
        except SQLAlchemyError as exc:  # H-219 C-G1-17: kein Token ohne geloeschte Sperre
            logger.error("login_guard.register_success DB-Fehler (fail-closed): %s", type(exc).__name__)
            raise guard_unavailable("register_success") from exc

    def self_probe(self) -> None:
        """H-219 SG1-G1 Punkt 8/9: echte Schreib-/Lese-/Loeschprobe beim Start.

        Gleiche Engine, gleiche App-Rolle, gleicher DB-Pfad wie der Login. Ein
        eigener, neutraler Pruefschluessel wird angelegt, gelesen und wieder
        entfernt; produktive Fehlversuchsdaten bleiben unberuehrt. Jeder Fehler
        -> ``LoginGuardUnavailable``.
        """
        if not settings.login_rate_limit_enabled:
            return
        key = "probe:" + uuid.uuid4().hex
        now_iso = self._to_iso(self._now())
        try:
            with self._bind().begin() as conn:
                self._ensure_tables(conn)
                conn.execute(text("INSERT INTO login_attempts (key, event_at) VALUES (:key, :now)"),
                             {"key": key, "now": now_iso})
                conn.execute(text("INSERT INTO login_lockouts (key, locked_until) VALUES (:key, :now)"),
                             {"key": key, "now": now_iso})
                seen = conn.execute(text("SELECT COUNT(*) FROM login_attempts WHERE key = :key"),
                                    {"key": key}).scalar_one()
                seen += conn.execute(text("SELECT COUNT(*) FROM login_lockouts WHERE key = :key"),
                                     {"key": key}).scalar_one()
                conn.execute(text("DELETE FROM login_attempts WHERE key = :key"), {"key": key})
                conn.execute(text("DELETE FROM login_lockouts WHERE key = :key"), {"key": key})
                left = conn.execute(text("SELECT COUNT(*) FROM login_attempts WHERE key = :key"),
                                    {"key": key}).scalar_one()
                left += conn.execute(text("SELECT COUNT(*) FROM login_lockouts WHERE key = :key"),
                                     {"key": key}).scalar_one()
        except SQLAlchemyError as exc:
            logger.error("login_guard.self_probe DB-Fehler (fail-closed): %s", type(exc).__name__)
            raise guard_unavailable("self_probe") from exc
        if seen != 2 or left != 0:
            logger.error("login_guard.self_probe inkonsistent: gesehen=%s rest=%s", seen, left)
            raise guard_unavailable("self_probe")


login_attempt_guard = LoginAttemptGuard()


def run_startup_probe() -> None:
    """H-219 C-G1-17: Startprobe des Login-Schutzes (Lifespan, nach ``init_db``).

    Im Produktionsmodus (inkl. gepackter EXE) bricht der Start mit
    ``AUTHENTICATION_GUARD_UNAVAILABLE`` ab (Statusdatei fuer die Shell); sonst
    wird nur protokolliert -- jede Anmeldung bleibt dann typisiert gesperrt, bis
    der Speicher erreichbar ist (fail-closed in ``check``).
    """
    try:
        login_attempt_guard.self_probe()
    except LoginGuardUnavailable as exc:
        if settings.production_mode:
            exc.startup_reason_code = "AUTHENTICATION_GUARD_UNAVAILABLE"
            logger.critical("Start abgebrochen: Login-Schutz nicht pruefbar (%s)", exc.operation)
            raise
        logger.error("Login-Schutz-Startprobe fehlgeschlagen: Anmeldungen bleiben gesperrt, "
                     "bis der Speicher erreichbar ist")
