from __future__ import annotations

import contextvars
import hmac
import inspect
import json
import re
import logging
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import JSONResponse
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response
from starlette.types import ASGIApp, Receive, Scope, Send

from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from config import (
    RESTORE_STAGED_CODE,
    RESTORE_STAGED_MESSAGE,
    RestoreStagedWritesBlocked,
    restore_is_staged,
    settings,
)
from core.db_integrity import check_constraint_label, is_check_constraint_violation
from core.goal_metric_contract import GoalMetricUncertified
from core.reason_codes import DomainError, ReasonCode
from core.customer_terms import DB_LOCK_CONTENTION_NOT_SAVED_TEXT, DB_LOCK_CONTENTION_OUTCOME_OPEN_TEXT
from core.risk_parameter_set import ParameterSetMissing, ReferenceDataPackageMissing


logger = logging.getLogger(__name__)

# H-224 (Sicherheits-Vollaudit, ASVS V7.1.1): Einladungs-Token stehen im Pfad
# (/auth/invite/<token>) und landeten bisher im Klartext in ares-app.log --
# geschwaerzt wurde erst beim Export. Jetzt schon beim Schreiben (gleiches
# Muster wie services.maintenance._INVITE_TOKEN_PATH_PATTERN).
_LOG_INVITE_TOKEN_PATH = re.compile(r'(?i)(/invite/)(?!accept\b)([A-Za-z0-9\-_.~]+)')


def _loggable_path(path: str) -> str:
    return _LOG_INVITE_TOKEN_PATH.sub(r'\1***REDACTED***', str(path or ''))


# Sprint U-7 (2026-06-04): CSP-Defaults fuer Electron+Browser-Setup.
# Roadmap-Befund: Bearer-Token in sessionStorage XSS-empfindlich.
# CSP haertet die Renderer-Surface — verhindert dass injektierte
# Scripts an den Token kommen.
#
# - script-src 'self' — H-226 B3c (AC-37): keine Inline-Skripte und keine
#   Inline-Handler mehr (ausgelagerte Skripte, Ereignis-Verteiler
#   ares-actions.js); 'unsafe-inline' entfaellt fuer Skripte.
# - style-src 'self' 'unsafe-inline' — Tailwind JIT generiert inline-styles
# - connect-src 'self' http://localhost:* — Vite-Dev-Backend
# - img-src 'self' data: — base64-Charts (SVG-Foundation)
# - frame-ancestors 'none' — Clickjacking-Schutz
# - form-action 'self' — POST-Submit auf eigene Origin
# - object-src 'none' — keine Flash/Java-Plugins
DEFAULT_CSP_POLICY = (
    "default-src 'self' app://. null; "
    "script-src 'self' app://. null; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; "
    "connect-src 'self' http://localhost:* http://127.0.0.1:* "
    "ws://localhost:* ws://127.0.0.1:*; "
    "font-src 'self' data:; "
    "frame-ancestors 'none'; "
    "form-action 'self'; "
    "object-src 'none'; "
    "base-uri 'self'"
)

# H-226 B3c (AC-37): Serverprofil (Browser beim Institut) -- ohne die Ausnahmen
# der Desktop-Huelle (app://., null, localhost); Skripte nur aus eigenen Dateien.
SERVER_CSP_POLICY = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "font-src 'self' data:; "
    "frame-ancestors 'none'; "
    "form-action 'self'; "
    "object-src 'none'; "
    "base-uri 'self'"
)


def csp_script_src_is_strict(policy: str) -> bool:
    """script-src (bzw. default-src als Ersatz) ohne 'unsafe-inline'/'unsafe-eval'."""
    directives = {part.strip().split(" ", 1)[0]: part.strip() for part in policy.split(";") if part.strip()}
    script = directives.get("script-src") or directives.get("default-src") or ""
    return bool(script) and "'unsafe-inline'" not in script and "'unsafe-eval'" not in script


# Permissions-Policy: alle Browser-Features default deny.
# Berater-App braucht keines davon -> Defense-in-Depth gegen
# kompromittierte 3rd-Party-Scripts.
DEFAULT_PERMISSIONS_POLICY = (
    "accelerometer=(), camera=(), geolocation=(), gyroscope=(), "
    "magnetometer=(), microphone=(), midi=(), payment=(), "
    "usb=(), interest-cohort=()"
)


class RequestContextMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        request_id = request.headers.get('X-Request-ID') or str(uuid.uuid4())
        request.state.request_id = request_id
        started = time.perf_counter()

        try:
            with request_write_ledger():  # C-H372-04: Schreib-Commits je Anfrage
                response = await call_next(request)
        except Exception:
            duration_ms = round((time.perf_counter() - started) * 1000, 2)
            logger.exception(
                'Unhandled exception | request_id=%s method=%s path=%s duration_ms=%s',
                request_id,
                request.method,
                _loggable_path(request.url.path),
                duration_ms,
            )
            response = JSONResponse(
                status_code=500,
                content={
                    'detail': 'Interner Serverfehler',
                    'request_id': request_id,
                },
            )

        duration_ms = round((time.perf_counter() - started) * 1000, 2)
        response.headers['X-Request-ID'] = request_id
        response.headers['X-Process-Time-Ms'] = str(duration_ms)
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['Cache-Control'] = 'no-store'

        # Sprint U-7 (2026-06-04): CSP + Permissions-Policy.
        if getattr(settings, 'csp_enabled', True):
            default = SERVER_CSP_POLICY if getattr(settings, 'server_profile', False) else DEFAULT_CSP_POLICY
            csp = str(getattr(settings, 'csp_policy', '') or '').strip() or default
            response.headers['Content-Security-Policy'] = csp

        if getattr(settings, 'permissions_policy_enabled', True):
            response.headers['Permissions-Policy'] = DEFAULT_PERMISSIONS_POLICY

        # HSTS nur wenn https erzwungen ist (z.B. via Reverse-Proxy).
        # Default backend laeuft lokal http://, HSTS waere kontraproduktiv.
        if getattr(settings, 'hsts_enabled', False):
            response.headers['Strict-Transport-Security'] = (
                'max-age=63072000; includeSubDomains; preload'
            )

        logger.info(
            'Request completed | request_id=%s method=%s path=%s status=%s duration_ms=%s',
            request_id,
            request.method,
            _loggable_path(request.url.path),
            getattr(response, 'status_code', 'n/a'),
            duration_ms,
        )
        return response


# ---------------------------------------------------------------------------
# RESOURCE-001 (Codex-Audit 2026-08-27, docs/audits/2026-08-27-request-
# ingestion-and-resource-governance-audit.md): globale Body-Groessenschranke.
# ---------------------------------------------------------------------------
# Vorher registrierte main.py ausser RequestContextMiddleware + CORS keinen
# Layer, der eingehende Request-Bodies begrenzt -- FastAPI/Starlette pufferte
# JSON- und Multipart-Bodies vollstaendig, BEVOR Auth-, Rate-Limit- oder
# Domainlogik ueberhaupt greifen konnte. Der Audit reproduzierte das live
# gegen den oeffentlichen, unauthentifizierten /auth/password-reset/request-
# Endpoint: ein 8-MiB-Body wurde komplett geparst und mit HTTP 200
# beantwortet.
#
# MaxBodySizeMiddleware ist bewusst eine REINE ASGI-Middleware (kein
# BaseHTTPMiddleware wie oben) -- BaseHTTPMiddleware.dispatch() liest den
# Body ueber request.stream() erst waehrend/nach dem Aufruf der inneren App;
# fuer eine Vor-Parsing-Schranke ist das zu spaet. Hier wird stattdessen der
# rohe ASGI-`receive`-Callable gewrapped und JEDES tatsaechlich ankommende
# 'http.request'-Chunk gezaehlt.
#
# Zwei Schutzstufen (siehe Fixvertrag RESOURCE-001 Punkt 2/4):
#   1. Fruehe Ablehnung anhand des Content-Length-Headers, falls vorhanden
#      und bereits ueber dem Limit -- die innere App (und damit Auth/DB/Mail)
#      wird gar nicht erst aufgerufen, es wird kein einziges Byte gelesen.
#   2. Stream-Schranke: fehlt Content-Length (chunked Transfer-Encoding)
#      oder luegt der Header (Client-kontrolliert, daher kein verlaesslicher
#      alleiniger Schutz), zaehlt der receive()-Wrapper die tatsaechlich
#      ankommenden Bytes kumulativ und bricht beim ersten Byte ueber dem
#      Limit sofort ab.
#
# Der Stream-Abbruch geschieht durch Werfen einer regulaeren FastAPI/
# Starlette-HTTPException(413) direkt aus dem receive()-Callable heraus.
# Dieser Callable wird von FastAPI/Starlette immer INNERHALB der Router-
# Verarbeitung aufgerufen (z.B. via Request.stream()/.body()/.form() waehrend
# der Dependency-Injection eines Endpoints) -- also innerhalb von Starlettes
# eingebauter ExceptionMiddleware, die HTTPException bereits standardmaessig
# in eine saubere JSON-413-Antwort uebersetzt, BEVOR die Exception je
# RequestContextMiddleware's breiten except-Block (weiter aussen im Stack)
# erreicht. Ein zusaetzlicher try/except in dieser Middleware ist daher nicht
# noetig.
#
# Deckt sowohl JSON- als auch Multipart-Bodies ab, weil beide letztlich ueber
# denselben Request.stream()-Mechanismus gelesen werden (siehe
# routers/review.py::import_products_csv, der CSV-Upload-Pfad) -- ergaenzt,
# ersetzt aber nicht dessen eigene 2-MiB-Grenze.
class DesktopLaunchGuardMiddleware:
    """H-224 (Sicherheits-Vollaudit): Startgeheimnis und Host-Allowlist.

    Siehe ``settings.desktop_launch_token``. Ohne Launch-Token und ohne
    ``trusted_hosts`` wirkungslos (Server-/Dev-Betrieb). Ausgenommen vom
    Geheimnis: ``/health*`` (Startprobe, keine Daten), CORS-Preflight
    (``OPTIONS``, ohne Wirkung) und der Kalender-Feed (eigenes Token, wird von
    externen Kalender-Programmen abgerufen).
    """

    HEADER = 'x-ares-launch'
    EXEMPT_PREFIXES = ('/health',)
    EXEMPT_PATHS = ('/calendar/reviews.ics',)

    def __init__(self, app: ASGIApp, token: str | None = None, trusted_hosts: list[str] | None = None) -> None:
        self.app = app
        raw_token = settings.desktop_launch_token if token is None else token
        self.token = (raw_token or '').strip() or None
        hosts = list(settings.trusted_hosts if trusted_hosts is None else trusted_hosts)
        if not hosts and self.token:
            hosts = ['127.0.0.1', 'localhost']
        self.trusted_hosts = {h.strip().lower().rstrip('.') for h in hosts if h and h.strip()}

    @staticmethod
    def _host_without_port(raw: str) -> str:
        raw = (raw or '').strip().lower()
        if raw.startswith('['):
            return raw[1:raw.find(']')] if ']' in raw else raw
        return raw.rsplit(':', 1)[0].rstrip('.') if ':' in raw else raw.rstrip('.')

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope['type'] != 'http' or (not self.token and not self.trusted_hosts):
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        if self.trusted_hosts and self._host_without_port(headers.get('host', '')) not in self.trusted_hosts:
            await self._reject(send, 400, 'HOST_NOT_ALLOWED', 'Unbekannter Host.')
            return
        path = scope.get('path', '')
        if (
            self.token
            and scope.get('method') != 'OPTIONS'
            and not path.startswith(self.EXEMPT_PREFIXES)
            and path not in self.EXEMPT_PATHS
            and not hmac.compare_digest(headers.get(self.HEADER, ''), self.token)
        ):
            await self._reject(send, 403, 'DESKTOP_LAUNCH_TOKEN_REQUIRED', 'Anfrage nicht von dieser Ares-Oberflaeche.')
            return
        await self.app(scope, receive, send)

    @staticmethod
    async def _reject(send: Send, status: int, code: str, message: str) -> None:
        body = json.dumps({'detail': {'code': code, 'message': message}}).encode('utf-8')
        await send({'type': 'http.response.start', 'status': status,
                    'headers': [(b'content-type', b'application/json'), (b'content-length', str(len(body)).encode())]})
        await send({'type': 'http.response.body', 'body': body})


class StagedRestoreWriteGate:
    """K-06: solange eine Wiederherstellung vorbereitet ist, keine Aenderungen.

    Beim naechsten Start ersetzt die Sicherung die Datenbank; alles, was bis
    dahin geschrieben wuerde, laege nur noch in der Sicherheitskopie (stiller
    Datenverlust). Darum lehnt diese eine Stelle jede zustandsaendernde Anfrage
    (alles ausser GET/HEAD/OPTIONS) mit 409 ab. Ausgenommen ist nur das
    Verwerfen/erneute Vorbereiten der Wiederherstellung; beide schreiben erst,
    nachdem die Marke entfernt ist bzw. bevor sie gesetzt wird. Lesen bleibt
    moeglich.

    Codex H-287: An-/Abmelden und Sitzungserneuerung sind NICHT mehr
    ausgenommen -- sie schreiben Sitzungs-, Sperr- und Audit-Zeilen, die der
    Neustart verwerfen wuerde. Diese Middleware ist nur die fruehe, lesbare
    Ablehnung; die eigentliche Schranke sitzt an der Datenbankgrenze
    (``database._restore_write_fence``) und gilt auch fuer Scheduler, Worker
    und jeden Schreibversuch innerhalb einer lesenden Anfrage
    (``restore_staged_write_handler``).
    """

    SAFE_METHODS = frozenset({'GET', 'HEAD', 'OPTIONS'})
    EXEMPT_PATHS = frozenset({
        '/admin/system/db/restore',
        '/admin/system/db/restore/cancel',
    })

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope['type'] == 'http'
            and scope.get('method', 'GET').upper() not in self.SAFE_METHODS
            and scope.get('path', '').rstrip('/') not in self.EXEMPT_PATHS
            and restore_is_staged(settings)
        ):
            await DesktopLaunchGuardMiddleware._reject(send, 409, RESTORE_STAGED_CODE, RESTORE_STAGED_MESSAGE)
            return
        await self.app(scope, receive, send)


class MaxBodySizeMiddleware:
    """Globale Obergrenze fuer eingehende HTTP-Request-Bodies (RESOURCE-001).

    Konfigurierbar via ``settings.max_request_body_bytes`` (Default 10 MiB,
    siehe config.py). Greift fuer JEDE Methode/JEDEN Content-Type -- es gibt
    bewusst keine Route-Ausnahme; der Default ist grosszuegig genug bemessen,
    um alle bekannten legitimen Payloads (Fondsuniversum-CSV-Import 2 MiB,
    Bulk-JSON-Produktimport, Signatur-Bilddaten <=500 KB) unveraendert
    durchzulassen.
    """

    def __init__(self, app: ASGIApp, max_bytes: int | None = None) -> None:
        self.app = app
        self.max_bytes = int(
            max_bytes if max_bytes is not None else settings.max_request_body_bytes
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope['type'] != 'http':
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        content_length = headers.get('content-length')
        if content_length is not None:
            try:
                declared_length = int(content_length)
            except (TypeError, ValueError):
                declared_length = None
            if declared_length is not None and declared_length > self.max_bytes:
                await self._reject(scope, send, declared_length=declared_length)
                return

        limit = self.max_bytes
        received = 0

        async def limited_receive():
            nonlocal received
            message = await receive()
            if message['type'] == 'http.request':
                body = message.get('body') or b''
                received += len(body)
                if received > limit:
                    # Wird von Starlettes ExceptionMiddleware (innerhalb des
                    # Router-Aufrufs) automatisch in eine 413-JSON-Antwort
                    # uebersetzt -- siehe Modul-Docstring oben.
                    raise HTTPException(
                        status_code=413,
                        detail=(
                            f'Request-Body zu gross (max. {limit} Bytes).'
                        ),
                        headers={'Connection': 'close'},
                    )
            return message

        await self.app(scope, limited_receive, send)

    async def _reject(self, scope: Scope, send: Send, *, declared_length: int) -> None:
        logger.warning(
            'Request-Body abgelehnt (Content-Length ueber Limit) | '
            'method=%s path=%s content_length=%s limit=%s',
            scope.get('method'),
            scope.get('path'),
            declared_length,
            self.max_bytes,
        )
        payload = json.dumps(
            {'detail': f'Request-Body zu gross (max. {self.max_bytes} Bytes).'}
        ).encode('utf-8')
        await send({
            'type': 'http.response.start',
            'status': 413,
            'headers': [
                (b'content-type', b'application/json'),
                (b'content-length', str(len(payload)).encode('ascii')),
                (b'connection', b'close'),
            ],
        })
        await send({'type': 'http.response.body', 'body': payload})


# ---------------------------------------------------------------------------
# Zentraler Exception-Handler fuer fachliche Fehler (K-2, A2 M17)
# ---------------------------------------------------------------------------
# ``DomainError`` (``core/reason_codes.py``) wird hier auf HTTP abgebildet --
# und zwar ueber GENAU den Handler, den die App fuer ``HTTPException``
# verwendet (heute FastAPIs Standard ``http_exception_handler``). Damit ist die
# Antwort per Konstruktion identisch zu dem, was ein Router bisher mit
# ``raise HTTPException(status_code=exc.http_status, detail=exc.as_detail())``
# erzeugt hat: gleicher Status, gleicher JSON-Body (gleiche Serialisierung und
# Schluesselreihenfolge), gleiche Header. Bekommt die App spaeter einen eigenen
# HTTPException-Handler (z. B. RFC-9457-Envelope, U-2), folgen fachliche
# Fehler automatisch. Lebt im App-Setup-Modul (Middleware), das ``main``
# ohnehin importiert; ``core.reason_codes`` ist ein Stdlib-Blattmodul.


def domain_error_as_http_exception(exc: DomainError) -> HTTPException:
    """Die ``HTTPException``, die ein Router bisher selbst gebaut haette."""
    return HTTPException(status_code=exc.http_status, detail=exc.as_detail(), headers=exc.headers)


async def domain_error_handler(request: Request, exc: DomainError) -> Response:
    handler = request.app.exception_handlers.get(StarletteHTTPException, http_exception_handler)
    response = handler(request, domain_error_as_http_exception(exc))
    if inspect.isawaitable(response):
        response = await response
    return response


# ---------------------------------------------------------------------------
# RC-CH-1-F1: CHECK-Verletzungen der Datenbank nie als 500
# ---------------------------------------------------------------------------
# Ein Wert ausserhalb einer CHECK-Werteliste ist ein Eingabefehler, kein
# Serverfehler (Bugklasse Schema-Drift: Hypothek-Amortisationstyp,
# contract_documents-Status, goal_type). Erkannt werden genau CHECK-
# Verletzungen: PostgreSQL ueber SQLSTATE 23514 (check_violation), SQLite/
# SQLCipher ueber die Meldung "CHECK constraint failed". Alle anderen
# Integritaetsfehler (UNIQUE, FK, NOT NULL) laufen unveraendert weiter (die
# Router bilden sie heute gezielt ab; unbehandelt bleiben sie 500). Die
# Antwort nennt weder Werte noch Zeileninhalt -- PostgreSQL liefert im DETAIL
# die komplette Zeile ("Failing row contains ..."), das bleibt auch im Log aus.

CHECK_CONSTRAINT_VIOLATION_MESSAGE = (
    "Ein Wert liegt ausserhalb des zulaessigen Wertebereichs und wurde nicht gespeichert."
)


def check_constraint_violation_error() -> DomainError:
    return DomainError(
        ReasonCode.DB_CHECK_CONSTRAINT_VIOLATION,
        CHECK_CONSTRAINT_VIOLATION_MESSAGE,
        http_status=422,
    )


async def integrity_error_handler(request: Request, exc: IntegrityError) -> Response:
    if not is_check_constraint_violation(exc):
        raise exc
    logger.warning(
        "CHECK-Verletzung als 422 beantwortet | method=%s path=%s constraint=%s",
        request.method, _loggable_path(request.url.path), check_constraint_label(exc),
    )
    return await domain_error_handler(request, check_constraint_violation_error())


# ---------------------------------------------------------------------------
# CCX P5 / N-925-07: fehlender Parametersatz / unzertifizierte Zielkennzahl
# ---------------------------------------------------------------------------
# ``ParameterSetMissing``/``GoalMetricUncertified`` sind ValueError-Unterklassen
# (Engine-Fehlerpfade). Ungefangen waeren sie 500; viele Router bilden
# ValueError zu einem 409 ohne Reason-Code ab (``raise HTTPException(409,
# str(exc)) from exc``). Beide Wege enden hier typisiert: 409 mit
# ``CCX_PARAMETER_SET_MISSING`` bzw. ``CCX_GOAL_METRIC_UNCERTIFIED``.
_TYPED_ENGINE_ERRORS = {
    ReasonCode.CCX_PARAMETER_SET_MISSING.value: ReasonCode.CCX_PARAMETER_SET_MISSING,
    ReasonCode.CCX_GOAL_METRIC_UNCERTIFIED.value: ReasonCode.CCX_GOAL_METRIC_UNCERTIFIED,
    ReasonCode.REFERENCE_DATA_PACKAGE_MISSING.value: ReasonCode.REFERENCE_DATA_PACKAGE_MISSING,
}


def typed_engine_error(exc: BaseException | None) -> DomainError | None:
    """``DomainError`` fuer eine (verkettete) P5-Ablehnung, sonst None."""
    seen = 0
    # N-925R-03: nur ``__cause__`` (``raise ... from exc``) -- ein Fehler, der
    # bloss waehrend der Behandlung einer P5-Ablehnung entstand (``__context__``),
    # wird nie umgedeutet.
    while exc is not None and seen < 8:
        code = _TYPED_ENGINE_ERRORS.get(str(getattr(type(exc), "reason_code", "") or ""))
        if code is not None:
            return DomainError(code, str(exc), http_status=409)
        exc = exc.__cause__
        seen += 1
    return None


async def typed_engine_error_handler(request: Request, exc: Exception) -> Response:
    typed = typed_engine_error(exc)
    if typed is None:
        raise exc
    return await domain_error_handler(request, typed)


async def http_exception_with_typed_cause_handler(request: Request, exc: StarletteHTTPException) -> Response:
    typed = typed_engine_error(exc.__cause__)
    if typed is not None and int(getattr(exc, "status_code", 0) or 0) in (400, 409, 422):
        # N-925R-03: Original protokollieren; ein 500 wird nie umgedeutet.
        logger.warning(
            "P5-Ablehnung typisiert | method=%s path=%s original_status=%s original_detail=%r code=%s",
            request.method, _loggable_path(request.url.path), exc.status_code, exc.detail, typed.reason_code,
        )
        return await http_exception_handler(request, domain_error_as_http_exception(typed))
    return await http_exception_handler(request, exc)


async def restore_staged_write_handler(request: Request, exc: RestoreStagedWritesBlocked) -> Response:
    """K-06 (Codex H-287): Schreibversuch an der Datenbankgrenze abgelehnt --
    dieselbe Antwort wie ``StagedRestoreWriteGate`` (409, typisierter Code)."""
    return JSONResponse(status_code=409, content={'detail': {'code': exc.code, 'message': exc.message}})


# ---------------------------------------------------------------------------
# E-4 (Audit H-284, Lastprobe): erschoepfter Verbindungspool nie als 500
# ---------------------------------------------------------------------------
# Sind alle Verbindungen des Pools belegt (viele gleichzeitige Anfragen, eine
# haengende Datenbank), wartet SQLAlchemy ``pool_timeout`` Sekunden und wirft
# dann ``sqlalchemy.exc.TimeoutError``. Unbehandelt war das ein 500 "Interner
# Serverfehler" samt Traceback im Log -- fuer den Berater nicht von einem
# Programmfehler zu unterscheiden, fuer einen Client ohne Hinweis auf einen
# spaeteren Versuch. Es ist eine voruebergehende Ueberlast: 503 mit
# Retry-After und klarer Meldung. Die Antwort nennt weder Poolgroesse noch
# Verbindungsdaten; das Log haelt genau eine Warnzeile ohne Traceback.
DB_POOL_EXHAUSTED_MESSAGE = (
    "Der Server ist vorübergehend ausgelastet. Bitte in einigen Sekunden erneut versuchen."
)
DB_POOL_EXHAUSTED_RETRY_AFTER_SECONDS = 5


async def db_pool_exhausted_handler(request: Request, exc: PoolTimeoutError) -> Response:
    _ = exc  # der Text der Ausnahme nennt Poolgroesse und Ueberlauf -- nicht nach aussen
    logger.warning(
        "Verbindungspool erschoepft, als 503 beantwortet | request_id=%s method=%s path=%s",
        getattr(request.state, "request_id", None), request.method, _loggable_path(request.url.path),
    )
    return JSONResponse(
        status_code=503,
        content={
            "detail": DB_POOL_EXHAUSTED_MESSAGE,
            "request_id": getattr(request.state, "request_id", None),
        },
        headers={"Retry-After": str(DB_POOL_EXHAUSTED_RETRY_AFTER_SECONDS)},
    )


# ---------------------------------------------------------------------------
# R5 sqlock (PK-33): Sperrkonflikt der Datenbank nie als 500
# ---------------------------------------------------------------------------
# Haelt eine andere Transaktion die Schreibsperre laenger als die begrenzte
# Wartezeit (SQLite ``PRAGMA busy_timeout``, PostgreSQL ``lock_timeout``),
# bricht die Anweisung ab und die laufende Transaktion wird zurueckgerollt.
# Vorher kam das als 500 «Interner Serverfehler» an. Jetzt 503 mit
# Retry-After, maschinenlesbarem Code und einem Satz aus customer_terms.
# Erkannt werden genau Sperr-/Konfliktfaelle: SQLite/SQLCipher ueber die
# Meldung, PostgreSQL ueber SQLSTATE (55P03 lock_not_available, 40P01
# deadlock_detected, 40001 serialization_failure). Andere OperationalError
# (fehlende Tabelle, Verbindungsabbruch, statement_timeout) bleiben 500.
#
# C-H372-04 (Codex H-372): «die Änderung wurde nicht gespeichert» gilt nur,
# wenn die GESAMTE Mutation zurueckgerollt ist. Ein Endpunkt mit mehreren
# Commits kann vor dem Abbruch schon etwas festgeschrieben haben. Deshalb
# zaehlt ``_RequestWriteLedger`` je Anfrage die Commits, die etwas
# geschrieben haben (Engine-Ereignisse, alle Sessions der Anfrage). Nur bei
# null Schreib-Commits: NOT_SAVED (``retry_safe``); sonst OUTCOME_OPEN mit
# neutralem Satz und ohne Speicherversprechen. Ohne Ledger (Aufruf ausserhalb
# einer Anfrage) gilt ebenfalls OUTCOME_OPEN. Eine automatische Wiederholung
# gibt es nicht; der Client wiederholt nur bei ``retry_safe``.

DB_LOCK_CONTENTION_RETRY_AFTER_SECONDS = 3
_SQLITE_LOCK_MESSAGES = ("database is locked", "database table is locked", "database is busy")
_PG_LOCK_SQLSTATES = frozenset({"55P03", "40P01", "40001"})
#: Anweisungen, die sicher nichts schreiben; alles andere zaehlt als Schreiben
#: (konservativ: ein unbekanntes Verb fuehrt nie zu «nicht gespeichert»).
_READ_ONLY_PREFIXES = ("SELECT", "PRAGMA", "SET ", "SHOW", "EXPLAIN", "SAVEPOINT", "RELEASE",
                       "ROLLBACK", "BEGIN")
_PENDING_WRITE_KEY = "ares_request_pending_write"


class _RequestWriteLedger:
    __slots__ = ("write_commits",)

    def __init__(self) -> None:
        self.write_commits = 0


_REQUEST_WRITE_LEDGER: contextvars.ContextVar[_RequestWriteLedger | None] = contextvars.ContextVar(
    "ares_request_write_ledger", default=None,
)


@contextmanager
def request_write_ledger() -> Iterator[_RequestWriteLedger]:
    """Schreib-Commits einer Anfrage zaehlen (auch aus dem Threadpool: der
    kopierte Kontext verweist auf dasselbe Objekt)."""
    ledger = _RequestWriteLedger()
    token = _REQUEST_WRITE_LEDGER.set(ledger)
    try:
        yield ledger
    finally:
        _REQUEST_WRITE_LEDGER.reset(token)


def _ledger_info(conn):
    """``conn.info`` nur fuer eine gueltige Verbindung in einer Anfrage.

    Eine ungueltig gewordene Verbindung (Abbruch, ``invalidate``) darf beim
    Rollback nicht neu verbunden werden -- die Ereignisse fassen sie nie an."""
    if _REQUEST_WRITE_LEDGER.get() is None or conn.invalidated or conn.closed:
        return None
    return conn.info


@event.listens_for(Engine, "after_cursor_execute")
def _note_request_write(conn, _cursor, statement, _parameters, _context, _executemany) -> None:
    ledger = _REQUEST_WRITE_LEDGER.get()
    if ledger is None:
        return
    info = _ledger_info(conn)
    if info is None:
        return
    verb = str(statement).lstrip().upper()
    if not verb.startswith(_READ_ONLY_PREFIXES):
        info[_PENDING_WRITE_KEY] = ledger
    elif verb.startswith("RELEASE") and _sqlite_release_committed(conn):
        # A1205b B3: pysqlite (Legacy-Modus) setzt vor SAVEPOINT kein BEGIN ab;
        # das RELEASE des aeussersten SAVEPOINT schreibt dann fest, ohne dass
        # ein Commit-Ereignis kommt. Gezaehlt wird NACH der Ausfuehrung: das
        # Ereignis ``release_savepoint`` feuert vor dem RELEASE (gemessen:
        # ``in_transaction`` dort noch wahr) und sah den Abschluss nie.
        _count_pending_write(conn)


def _sqlite_release_committed(conn) -> bool:
    if conn.dialect.name != "sqlite":
        return False
    raw = getattr(conn.connection, "dbapi_connection", None)
    return raw is not None and getattr(raw, "in_transaction", True) is False


def _count_pending_write(conn) -> None:
    info = _ledger_info(conn)
    ledger = None if info is None else info.pop(_PENDING_WRITE_KEY, None)
    if ledger is not None and ledger is _REQUEST_WRITE_LEDGER.get():
        ledger.write_commits += 1


@event.listens_for(Engine, "commit")
def _note_request_commit(conn) -> None:
    # Bewusst VOR dem DBAPI-Commit gezaehlt: scheitert der Commit selbst, ist
    # offen, ob er wirkte -- dann gilt OUTCOME_OPEN (nie «nicht gespeichert»).
    _count_pending_write(conn)


@event.listens_for(Engine, "rollback")
def _note_request_rollback(conn) -> None:
    info = _ledger_info(conn)
    if info is not None:
        info.pop(_PENDING_WRITE_KEY, None)


def is_db_lock_contention(exc: BaseException) -> bool:
    orig = getattr(exc, "orig", None) or exc
    sqlstate = str(getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None) or "")
    if sqlstate:
        return sqlstate in _PG_LOCK_SQLSTATES
    message = str(orig).lower()
    return any(text in message for text in _SQLITE_LOCK_MESSAGES)


def db_lock_contention_error(*, nothing_committed: bool) -> DomainError:
    if nothing_committed:
        code, message = ReasonCode.DB_LOCK_CONTENTION_NOT_SAVED, DB_LOCK_CONTENTION_NOT_SAVED_TEXT
    else:
        code, message = ReasonCode.DB_LOCK_CONTENTION_OUTCOME_OPEN, DB_LOCK_CONTENTION_OUTCOME_OPEN_TEXT
    return DomainError(
        code, message, http_status=503,
        headers={"Retry-After": str(DB_LOCK_CONTENTION_RETRY_AFTER_SECONDS)},
        extra={"retry_safe": bool(nothing_committed)},
    )


async def db_lock_contention_handler(request: Request, exc: OperationalError) -> Response:
    if not is_db_lock_contention(exc):
        raise exc
    ledger = _REQUEST_WRITE_LEDGER.get()
    nothing_committed = ledger is not None and ledger.write_commits == 0
    logger.warning(
        "Datenbank-Sperrkonflikt als 503 beantwortet | request_id=%s method=%s path=%s write_commits=%s",
        getattr(request.state, "request_id", None), request.method, _loggable_path(request.url.path),
        None if ledger is None else ledger.write_commits,
    )
    return await domain_error_handler(request, db_lock_contention_error(nothing_committed=nothing_committed))


def install_exception_handlers(app: FastAPI) -> None:
    app.add_exception_handler(RestoreStagedWritesBlocked, restore_staged_write_handler)
    app.add_exception_handler(DomainError, domain_error_handler)
    app.add_exception_handler(IntegrityError, integrity_error_handler)
    app.add_exception_handler(PoolTimeoutError, db_pool_exhausted_handler)
    app.add_exception_handler(OperationalError, db_lock_contention_handler)
    app.add_exception_handler(ParameterSetMissing, typed_engine_error_handler)
    app.add_exception_handler(GoalMetricUncertified, typed_engine_error_handler)
    app.add_exception_handler(ReferenceDataPackageMissing, typed_engine_error_handler)
    app.add_exception_handler(StarletteHTTPException, http_exception_with_typed_cause_handler)
