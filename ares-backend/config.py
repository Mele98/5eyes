from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
import base64
import contextlib
import contextvars
import ctypes
import functools
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import sys
import tempfile
import time
import weakref

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

import core.db_location as _db_location
from core import startup_status as _startup_status
from core.product_evidence import configure_synthetic_evidence
from core.reason_codes import DomainError, ReasonCode

# E-1 (Nachtrag 15.12.2026): Startzeit dieses Prozesses in ganzen Sekunden,
# ABGERUNDET (``iat`` eines JWT ist ganzzahlig und ebenfalls abgerundet). Hier
# festgehalten, weil ``config`` das erste Projektmodul ist, das ``main`` laedt --
# nicht beim ersten (spaeten) Import von ``services.session_revocation``.
PROCESS_STARTED_AT_TS: float = float(int(time.time()))

OwnerDatabaseRefused = _db_location.OwnerDatabaseRefused
# Ein Parser fuer SQLite-URLs inkl. file:-URI (Owner-Schutz und aktive DB, C-T1-02).
sqlite_url_file = _db_location.sqlite_url_file


def owner_db_refusal(path) -> str | None:
    """H11 N1: Owner-DB (~/ares/ares.db und die Alt-Live-DB, siehe core/db_location) unter Test/CI nie,
    sonst nur mit ARES_OWNER_DB_OPT_IN=1 (Regel: core.db_location)."""
    return _db_location.owner_db_refusal(path, os.environ)


def refuse_owner_db_file(path, *, context: str) -> None:
    reason = owner_db_refusal(path)
    if reason:
        raise OwnerDatabaseRefused(f"{context}: {reason}")


def refuse_owner_db_settings(cfg, *, context: str) -> None:
    refuse_owner_db_file(getattr(cfg, "db_path", None), context=context)
    refuse_owner_db_file(_db_location.sqlite_url_file(getattr(cfg, "database_url", None)), context=context)


def guarded_sqlite_connect(target, *, context: str, connector=None, **kwargs):
    """H11 N2 (C-907-01): EINZIGE Stelle fuer rohe sqlite3-/sqlcipher3-Connects
    (Schema-Bootstrap, Backup/Restore, Skripte, DDL-Probe). Dieselbe Owner-Pfad-
    Pruefung wie der Engine-Waechter, VOR dem Oeffnen/Anlegen der Datei.
    ``connector`` ist z. B. ``sqlcipher3.connect``; Default stdlib ``sqlite3``."""
    if connector is None:
        import sqlite3

        connector = sqlite3.connect
    refuse_owner_db_file(str(target), context=context)
    # EXE-P (H-187): die gepackte EXE oeffnet nie eine Klartext-Datei mit dem
    # stdlib-Treiber (nur sqlcipher3; ``:memory:`` bleibt erlaubt).
    import sqlite3 as _stdlib_sqlite3

    if PACKAGED_BUILD and connector is _stdlib_sqlite3.connect and str(target) != ":memory:":
        raise PackagedDatabaseError(
            f"Unverschluesselte Datenbankverbindung in der installierten Version verweigert ({context})."
        )
    if "factory" not in kwargs:
        factory = _guarded_factory_for(sys.modules.get(getattr(connector, "__module__", "") or ""))
        if factory is not None:
            kwargs["factory"] = factory
    else:
        # H12 N-907-21: eine uebergebene ``factory`` wird abgeleitet (Sperre
        # bleibt), statt unveraendert eine ungeschuetzte Klasse zu oeffnen.
        kwargs["factory"] = _guarded_subclass(kwargs["factory"])
    conn = connector(target, **kwargs)
    install_attach_authorizer(conn)
    return conn


_GUARDED_FACTORIES: dict = {}
# H12 N-907-21: Sperrzustand modulintern statt als frei schreibbares Attribut
# (``conn._ares_authorizer_locked = False`` hebt die Sperre nicht mehr auf).
_LOCKED_CONNECTIONS: "weakref.WeakSet" = weakref.WeakSet()


class AuthorizerLocked(RuntimeError):
    """N-907-19: ``set_authorizer`` auf einer geschuetzten Verbindung (der
    ATTACH-Authorizer ist gesetzt und darf nicht ersetzt werden)."""


def _guarded_factory_for(dbapi_module):
    """N-907-19: Verbindungsklasse (Unterklasse von ``<dbapi>.Connection``), deren
    ``set_authorizer`` nach dem Setzen des ATTACH-Authorizers gesperrt ist."""
    base = getattr(dbapi_module, "Connection", None) if dbapi_module is not None else None
    if not isinstance(base, type):
        return None
    return _guarded_subclass(base)


def _guarded_subclass(base):
    """Geschuetzte Unterklasse von ``base`` (eine Verbindungsklasse); bereits
    geschuetzte Klassen bleiben unveraendert. Nicht ableitbar -> ``base``
    unveraendert (dort bleibt nur der AST-Waechter)."""
    if not isinstance(base, type) or getattr(base, "_ares_guarded_class", False):
        return base
    cls = _GUARDED_FACTORIES.get(base)
    if cls is None:
        def set_authorizer(self, *args, **kwargs):
            if self in _LOCKED_CONNECTIONS:
                raise AuthorizerLocked(
                    "set_authorizer ist auf dieser Verbindung gesperrt: der ATTACH-Authorizer "
                    "des Owner-DB-Waechters darf nicht ersetzt werden (H11 N-907-19)."
                )
            return base.set_authorizer(self, *args, **kwargs)

        try:
            cls = type("AresGuardedConnection", (base,), {"set_authorizer": set_authorizer,
                                                          "_ares_guarded_class": True})
        except TypeError:  # Basisklasse nicht ableitbar -> kein Laufzeitschutz moeglich
            return base
        _GUARDED_FACTORIES[base] = cls
    return cls


def _attach_authorizer(action, arg1, arg2, dbname, source):  # noqa: ARG001
    """N-907-12: SQLite-Authorizer -- nur ``SQLITE_ATTACH`` wird bewertet, mit
    derselben Owner-Pfad-Pruefung (Ziel von SQLite selbst, kein Textparsing)."""
    if action != _db_location.SQLITE_ATTACH:
        return _db_location.SQLITE_OK
    return _db_location.attach_decision(arg1, os.environ)


def install_attach_authorizer(dbapi_connection) -> None:
    """Setzt den ATTACH-Authorizer auf einer DBAPI-Verbindung (sqlite3/sqlcipher3)."""
    setter = getattr(dbapi_connection, "set_authorizer", None)
    if callable(setter):
        setter(_attach_authorizer)
        # N-907-19 / H12 N-907-21: danach gesperrt (nur AresGuardedConnection;
        # die reine C-Klasse ist nicht schwach referenzierbar -- dort bleibt
        # der AST-Waechter). Der Zustand liegt modulintern, nicht am Objekt.
        try:
            _LOCKED_CONNECTIONS.add(dbapi_connection)
        except TypeError:
            pass


def _install_owner_db_guard() -> None:
    """Einmalig: VOR jedem SQLite-DBAPI-Connect jeder Engine (bevor SQLite die Datei anlegt)."""
    from sqlalchemy import event
    from sqlalchemy.engine import Engine

    def _guard(dialect, conn_rec, cargs, cparams):  # noqa: ARG001
        if dialect.name == "sqlite":
            refuse_owner_db_file(_db_location.connect_target(cargs, cparams), context="Datenbank")
            if "factory" not in cparams:
                dbapi = getattr(dialect, "loaded_dbapi", None) or getattr(dialect, "dbapi", None)
                factory = _guarded_factory_for(dbapi)
                if factory is not None:
                    cparams["factory"] = factory
            else:  # H12 N-907-21: fremde factory ableiten statt ungeschuetzt durchreichen
                cparams["factory"] = _guarded_subclass(cparams["factory"])

    def _authorize(dbapi_connection, connection_record):  # noqa: ARG001
        # N-907-12: ATTACH legt eine Datei ohne do_connect an -- Authorizer je Verbindung.
        install_attach_authorizer(dbapi_connection)

    if not getattr(Engine, "_ares_owner_db_guard", False):
        event.listen(Engine, "do_connect", _guard)
        event.listen(Engine, "connect", _authorize)
        Engine._ares_owner_db_guard = True


_install_owner_db_guard()


DEFAULT_SECRET_KEY = "CHANGE_ME_IN_PRODUCTION_USE_STRONG_RANDOM_KEY"

# CERT-OPTIMIZER-OBJECTIVE-001 / OPTIMIZER-GOAL-WEIGHTING-EVIDENCE-001
# (docs/audits/2026-10-08-optimizer-objective-evidence-and-goal-weighting-
# certification-spec.md, Sec. 6.1): the goal-weighting mode that drives the
# stochastic optimizer's objective mathematics (up to 50x between a "hart"
# and an "opportunistisch" goal, see services/optimizer/objective.py
# HARDNESS_WEIGHT) used to be read ad-hoc via
# ``os.environ.get("OPTIMIZER_GOAL_WEIGHTING", "equal")`` with ANY
# unrecognized value (typo, empty string, ...) silently collapsing to the
# "equal" default -- no error, no warning, indistinguishable from an unset
# variable. This is the single, centrally validated, fail-closed definition
# of the allowed values; both the typed Settings field below and
# services.optimizer.objective.resolve_goal_weighting_mode() call it so
# there is exactly one place that decides what a legal value is.
GOAL_WEIGHTING_MODES = ("equal", "hardness")
# GOAL-HARDNESS-DEFAULT-001 (CIO-Entscheid 2026-10-18, Engine
# ``saa_resampled_v7``): der Haertegrad wirkt standardmaessig. Vorher war
# "equal" der Default (ADR-011 Entscheid 2, "Mittelung" der Referenzmethodik), womit ein
# als "hart" erfasstes Ziel rechnerisch identisch mit "primaer" war, obwohl
# die Erfassungsmaske die Wahl anbietet. "equal" bleibt als expliziter
# Opt-out erhalten. Begruendung: docs/planning/2026-10-18-maximize-goal-and-
# hardness.md; Gewichte und Wirkung: services/optimizer/objective.py
# (HARDNESS_WEIGHT, GOAL_HARDNESS_POLICY_VERSION).
DEFAULT_GOAL_WEIGHTING_MODE = "hardness"


def validate_goal_weighting_mode(raw: str | None) -> str:
    """Normalize + fail-closed validate OPTIMIZER_GOAL_WEIGHTING.

    - Unset (``None``) resolves to the documented default
      ``DEFAULT_GOAL_WEIGHTING_MODE`` (``"hardness"`` since
      GOAL-HARDNESS-DEFAULT-001; ``"equal"`` before).
    - Any other value is trimmed and lower-cased before comparison, so
      ``" EQUAL "`` / ``"HARDNESS"`` canonicalize to their lowercase form.
    - Anything else -- including an explicit empty/whitespace-only string
      and a typo such as ``"hardnes"`` -- raises ``ValueError`` instead of
      silently falling back to ``"equal"``. A misconfiguration must be loud,
      never indistinguishable from "unset".
    """
    if raw is None:
        return DEFAULT_GOAL_WEIGHTING_MODE
    normalized = raw.strip().lower()
    if normalized not in GOAL_WEIGHTING_MODES:
        raise ValueError(
            "OPTIMIZER_GOAL_WEIGHTING="
            f"{raw!r} is not a recognized goal-weighting mode. Allowed: "
            f"{', '.join(GOAL_WEIGHTING_MODES)} (leave unset for the "
            f"documented default {DEFAULT_GOAL_WEIGHTING_MODE!r})."
        )
    return normalized


# OPTIMIZER-OBJECTIVE-VARIANTS-001: zulaessige Primaerterme der Zielfunktion.
# Gleiches Muster und derselbe Grund wie GOAL_WEIGHTING_MODES eine Ebene
# hoeher -- genau eine Stelle entscheidet, was ein legaler Wert ist, und ein
# Tippfehler ist laut, nicht stillschweigend der Default.
#
# "goal_shortfall" ist der dokumentierte Default und die Methodik, auf die
# die gesamte Zielerreichungs-/Zertifizierungsschicht aufbaut. Die uebrigen
# Varianten ERSETZEN nur den Primaerterm; die Goal-Chance-Penalty bleibt in
# JEDER Variante aktiv (siehe services/optimizer/objective_variants.py), damit
# eine Risikomass-Optimierung nie eine Allokation ohne Ziel-Untergrenze
# liefert.
OBJECTIVE_MODES = (
    "goal_shortfall",
    "cvar_return",
    "max_drawdown",
    "min_volatility",
    "max_return",
)


def validate_objective_mode(raw: str | None) -> str:
    """Normalize + fail-closed validate OPTIMIZER_OBJECTIVE.

    - Unset (``None``) resolves to the documented default ``"goal_shortfall"``.
    - Any other value is trimmed and lower-cased before comparison.
    - Anything else -- including an explicit empty/whitespace-only string and
      a typo such as ``"max_drowdown"`` -- raises ``ValueError`` instead of
      silently falling back. Which mathematics produced an allocation must
      never be indistinguishable from "unset".
    """
    if raw is None:
        return "goal_shortfall"
    normalized = raw.strip().lower()
    if normalized not in OBJECTIVE_MODES:
        raise ValueError(
            "OPTIMIZER_OBJECTIVE="
            f"{raw!r} is not a recognized objective mode. Allowed: "
            f"{', '.join(OBJECTIVE_MODES)} (leave unset for the documented "
            "default 'goal_shortfall')."
        )
    return normalized


# H-318c P1-5: Kundentext zur Zielfunktion (PDF, Reporting, App-Begruendung).
# EINE Quelle fuer Etikett und Rueckfall-Satz; der Solver schreibt den Satz
# woertlich in die Begruendung, der Bericht erkennt den Rueckfall daran.
OBJECTIVE_CUSTOMER_LABELS: dict[str, str] = {
    "goal_shortfall": "Zielerreichung (Standard-Strategie)",
    "cvar_return": "geringe Verluste in schlechten Jahren",
    "max_drawdown": "möglichst geringer Wertrückgang",
    "min_volatility": "möglichst geringe Schwankung",
    "max_return": "höchste erwartete Rendite im Risikobudget",
}
VARIANT_FALLBACK_PREFIX = "Die gewählte Variante ‹"
# Satz vor H-318c (Fachsprache); ein gespeicherter Altlauf wird daran erkannt.
_LEGACY_VARIANT_FALLBACK_PREFIX = "Risikovariante: keine Verbesserung"


def variant_fallback_sentence(mode: str) -> str:
    """Kundensatz, wenn die Risikovariante den Default-Punkt nicht schlaegt."""
    label = OBJECTIVE_CUSTOMER_LABELS.get(mode, mode)
    return (
        f"{VARIANT_FALLBACK_PREFIX}{label}› hat das Risiko gegenüber der "
        "Standard-Strategie nicht verringert; deshalb wird die "
        "Standard-Strategie empfohlen."
    )


def reasoning_reports_variant_fallback(reasoning: object) -> bool:
    """True, wenn eine gespeicherte Begruendung den Rueckfall meldet."""
    if not isinstance(reasoning, list):
        return False
    return any(
        isinstance(line, str)
        and line.startswith((VARIANT_FALLBACK_PREFIX, _LEGACY_VARIANT_FALLBACK_PREFIX))
        for line in reasoning
    )


def objective_customer_text(mode: str | None, *, fallback: bool) -> str | None:
    """Kundentext: welches Optimierungsziel gewaehlt war und -- bei Rueckfall --
    warum die Standard-Strategie empfohlen wird. ``None`` = keine Angabe
    (Hausmatrix ohne Optimierer, Altlauf ohne Nachweis)."""
    if mode not in OBJECTIVE_CUSTOMER_LABELS:
        return None
    label = OBJECTIVE_CUSTOMER_LABELS[mode]
    text = f"Optimierungsziel: {label}."
    if mode == "goal_shortfall":
        return text
    if fallback:
        return f"{text} {variant_fallback_sentence(mode)}"
    return f"{text} Die Ziele bleiben dabei als Untergrenze geschützt."


def parse_trusted_proxies(raw: str | None) -> tuple:
    """K-13: kommagetrennte Adressen/Netze -> ipaddress-Netze. ValueError bei
    Unsinn und bei Netzen ohne Praefix (0.0.0.0/0, ::/0 = "jedem vertrauen")."""
    networks = []
    for part in str(raw or "").split(","):
        entry = part.strip()
        if not entry:
            continue
        network = ipaddress.ip_network(entry, strict=False)
        if network.prefixlen == 0:
            raise ValueError(f"trusted_proxies: {entry!r} would trust every peer")
        networks.append(network)
    return tuple(networks)


def packaged_reads_no_env_file() -> bool:
    """N-935-01 (H-187 Fixrunde 1, CTO-Entscheid): die gepackte EXE
    (``sys.frozen``) liest KEINE ``.env``-Datei -- weder neben ``ares-api.exe``
    noch in ``_MEIPASS`` noch im Arbeitsverzeichnis. Die Installation liegt
    benutzerbeschreibbar; eine abgelegte Datei koennte sonst Sicherheits-
    einstellungen aushebeln. Konfiguration nur aus der Umgebung, die die
    Desktop-Shell setzt, plus DPAPI-Ablagen. Quellbetrieb/Tests unveraendert."""
    return bool(getattr(sys, 'frozen', False))


def resolve_env_file() -> str | None:
    if packaged_reads_no_env_file():
        return None
    env_override = Path.cwd() / '.env'
    candidates = []
    module_dir = Path(__file__).resolve().parent
    candidates.extend([
        env_override,
        module_dir / '.env',
        module_dir.parent / '.env',
    ])
    for candidate in candidates:
        if candidate.exists():
            return str(candidate)
    return '.env'


# SQLCIPHER-DB-KEY-FORMAT-001 (Pruefrunde #864, S-1): erlaubter Zeichensatz fuer
# den SQLCipher-Schluessel. Nur URL-unreservierte ASCII-Zeichen, 32-512 Zeichen
# (empfohlen: 64 Hex-Zeichen). Schliesst Leerzeichen, Anfuehrungszeichen, %, +,
# Nullbyte, Steuerzeichen, Nicht-ASCII und die SQLCipher-Rohschluesselform
# x'...' aus. Fail-closed beim Start; die Meldung nennt den Schluessel nie.
_DB_KEY_RE = re.compile(r'[A-Za-z0-9._~-]{32,512}')
DB_KEY_FORMAT_MESSAGE = (
    'db_key enthaelt unzulaessige Zeichen oder hat eine unzulaessige Laenge '
    '(erlaubt: 32-512 Zeichen aus A-Z a-z 0-9 . _ ~ -; empfohlen: 64 Hex-Zeichen). '
    'Der Schluessel wird nicht ausgegeben.'
)


def db_key_format_ok(key: object) -> bool:
    return isinstance(key, str) and _DB_KEY_RE.fullmatch(key) is not None


_HOSTNAME_RE = re.compile(r'(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+')


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=resolve_env_file(),
        env_file_encoding='utf-8',
        extra='ignore',
        # S-1 (Pruefrunde #864): ValidationError zeigt sonst input_value, also die
        # gesamte Konfiguration inkl. DB_KEY/SECRET_KEY, in Exception und Log.
        hide_input_in_errors=True,
    )

    @classmethod
    def settings_customise_sources(cls, settings_cls, init_settings, env_settings, dotenv_settings,
                                   file_secret_settings):
        # N-935-01: in der gepackten EXE zur Laufzeit (nicht beim Klassenbau)
        # entschieden -- keine .env-Quelle, auch nicht ueber ``_env_file``.
        if packaged_reads_no_env_file():
            return init_settings, env_settings, file_secret_settings
        return init_settings, env_settings, dotenv_settings, file_secret_settings

    app_name: str = 'Ares API'
    app_version: str = '1.3.0'
    app_env: str = 'development'
    app_host: str = '127.0.0.1'
    app_port: int = 8000
    log_level: str = 'INFO'
    log_max_bytes: int = 2_000_000
    log_backup_count: int = 5

    # Database
    database_url: str | None = Field(default=None, repr=False)
    # Default aus EINER Quelle (core/db_location.py); die Live-DB-Waechter
    # vergleichen gegen dieselbe Funktion.
    db_path: str = Field(default_factory=lambda: str(_db_location.default_db_path()))
    db_echo: bool = False
    # repr=False: der Schluessel erscheint nie in repr/ValidationError (S-1).
    db_key: str | None = Field(default=None, repr=False)
    db_use_sqlcipher: bool = False
    db_bootstrap_schema_on_startup: bool = True

    # U-43 (Roadmap-Punkt 43, 2026-06-01): Log-Verzeichnis explizit
    # konfigurierbar. Vorher: gekoppelt an db_path.parent — sub-optimal
    # in packaged Electron (DB sollte ggf. in Backup-Volume liegen,
    # Logs aber in app.getPath('userData')/logs).
    # Leer = Fallback auf Path(db_path).parent (backwards-compat).
    log_dir: str = ''

    # Auth
    secret_key: str = Field(default=DEFAULT_SECRET_KEY, repr=False)
    algorithm: str = 'HS256'
    access_token_expire_minutes: int = 480
    # Roadmap #28 (Standpunkt 2026-08-07): Refresh-Token-Rotation. Deutlich
    # laenger als access_token_expire_minutes -- der Sinn eines Refresh-Tokens
    # ist gerade, ein KURZES Access-Token (kleines Leck-Zeitfenster) mit einem
    # LANGEN, aber rotierenden (Reuse-Detection) Refresh-Token zu kombinieren,
    # statt ein einzelnes langlebiges Access-Token zu haben.
    refresh_token_expire_days: int = 30
    # H-224 (Sicherheits-Vollaudit, ASVS V3.3.2 L2): absolute Hoechstdauer einer
    # Anmeldung. Die Rotation verlaengerte bisher bei jedem Refresh um 30 Tage
    # (gleitend, ohne Obergrenze) -- eine einmal angemeldete Desktop-App blieb
    # unbegrenzt angemeldet. Jetzt endet jede Token-Familie spaetestens nach
    # dieser Dauer ab Anmeldung; danach ist eine neue Anmeldung noetig.
    refresh_token_absolute_hours: int = 12
    # C-H225-03 (ASVS V3.3.2 L2): serverseitige Leerlaufgrenze einer Sitzung;
    # Aktivitaet wird hoechstens alle session_activity_write_seconds geschrieben.
    session_idle_minutes: int = 30
    session_activity_write_seconds: int = 60
    # AF-6 (2026-10-23): Token-Bindung an diese Installation. Jedes Access-
    # Token traegt iss/aud (Payload) und kid (Header); die Validierung
    # verlangt exakt diese Werte. Bewusste Wirkung beim Einfuehren bzw. beim
    # Aendern eines Werts: alle bisher ausgestellten Access-Tokens werden
    # abgelehnt -> einmalige Neuanmeldung. jwt_key_id benennt die Version
    # von secret_key; beim Schluesselwechsel mitwechseln.
    jwt_issuer: str = 'local-advisory-backend'
    jwt_audience: str = 'advisory-app'
    jwt_key_id: str = 'k1'
    # AF-6: globale Widerrufs-Untergrenze (ISO-8601 UTC, z.B.
    # 2026-10-23T12:00:00.000Z). Jedes Access-Token mit iat davor und jedes
    # Refresh-Token mit created_at davor wird abgelehnt -- fuer alle
    # Benutzer, ohne DB-Schreibzugriff. Leer = aus. Ergaenzt den
    # Widerruf je Benutzer (users.token_revoked_before).
    token_revoked_before: str | None = None
    login_rate_limit_enabled: bool = True
    login_max_attempts: int = 5
    login_window_seconds: int = 60
    login_lockout_seconds: int = 600
    # H-224 (Sicherheits-Vollaudit, ASVS V2.2.1 <= 100 Fehlversuche/Stunde):
    # das 60-s-Fenster allein liess 4 Versuche je Minute dauerhaft zu (~240/h).
    # Zweites, langes Fenster: ab 20 Fehlversuchen je Stunde Sperre fuer 1 Stunde.
    login_long_window_seconds: int = 3600
    login_long_max_attempts: int = 20
    login_long_lockout_seconds: int = 3600
    # K-13 (Kaeuferpruefung H-282): X-Forwarded-For zaehlt NUR, wenn die
    # TCP-Gegenstelle der Anfrage in trusted_proxies steht (kommagetrennte
    # Adressen/Netze, z.B. "10.0.0.5,10.0.1.0/24"). Leer (Werkseinstellung,
    # Desktop und Server ohne Proxy) = Header wird nie ausgewertet, es gilt
    # die Gegenstelle. Hinter eigenen Proxies wird die Kette von rechts
    # gelesen; der erste Eintrag, der kein vertrauenswuerdiger Proxy ist, ist
    # der Client (services.auth.extract_client_ip). uvicorns eigene Header-Auswertung ist
    # abgeschaltet (main.run, Container-Start).
    trusted_proxies: str = ''
    # Abgeloest durch trusted_proxies: das reine Abzaehlen pruefte nie, wer die
    # Anfrage eingeliefert hat. Ein Wert > 0 ohne trusted_proxies bricht den
    # Start ab (sonst saehen hinter einem Proxy alle Nutzer wie eine Quelle
    # aus); mit trusted_proxies ist er wirkungslos.
    trusted_proxy_count: int = 0

    # RESOURCE-003 (Codex-Audit 2026-08-27): die zwei schreibenden
    # Solver-Endpunkte (target-allocation/generate, .../sensitivity) hatten
    # keine Kapazitaetsgrenze -- ein fehlerhafter/boesartiger Advisor-Client
    # konnte beliebig viele teure NumPy-Modelllaeufe gleichzeitig anstossen
    # und damit die CPU/Speicher der Webworker fuer alle anderen Mandanten
    # verdraengen. solver_max_concurrent begrenzt die PROZESSWEITE (nicht
    # per-Tenant-faire) Anzahl gleichzeitig laufender Solver-Aufrufe; darueber
    # hinausgehende Requests werden VOR dem Datenladen mit 429 abgelehnt.
    solver_max_concurrent: int = 4
    # E4-5 (Audit H-284, Lastprobe E-4): recommendations/generate hatte keine
    # Zulassungsschranke -- 16 parallele Laeufe belegten den ganzen
    # Verbindungspool (5 + 10) ueber 60 s, p95 61 s. Eigene prozessweite Grenze
    # (eigener Zaehler, gleicher Mechanismus wie solver_max_concurrent). Default
    # 4: bis 4 parallel blieb die Probe bei p95 rund 15 s, und 4 Empfehlungs-
    # laeufe plus 4 Solver-Laeufe passen mit Reserve in den Standardpool.
    recommendation_max_concurrent: int = 4

    # CORS / Electron
    cors_origins: list[str] = Field(
        default_factory=lambda: [
            'null',
            'http://localhost:3000',
            'http://localhost:5173',
            'http://127.0.0.1:3000',
            'http://127.0.0.1:5173',
            'app://.',
        ]
    )
    # H-224 (Sicherheits-Vollaudit): frueher Standard r'^null$' -- erlaubte den
    # Ursprung "null" still auch im Server-Betrieb, selbst wenn CORS_ORIGINS nur
    # die Firmenadresse nannte. Die Desktop-App nennt "null" ausdruecklich in
    # cors_origins (und braucht in Produktion das Startgeheimnis).
    cors_allow_origin_regex: str | None = None
    # H-224 (Sicherheits-Vollaudit): die Desktop-Oberflaeche laeuft aus file://
    # (Ursprung "null") -- denselben Ursprung hat jedes sandboxed iframe einer
    # beliebigen Webseite. Die gepackte App erzeugt deshalb je Start ein
    # Zufallsgeheimnis, setzt es hier und schickt es mit jeder eigenen Anfrage
    # im Kopf ``X-Ares-Launch`` mit. Gesetzt -> jede Anfrage ohne passendes
    # Geheimnis wird abgelehnt (ausser /health und CORS-Preflight); zudem gilt
    # dann eine Host-Allowlist gegen DNS-Rebinding. Leer = Server-/Dev-Betrieb.
    desktop_launch_token: str | None = None
    # Erlaubte Host-Header (ohne Port). Leer und ohne Launch-Token: keine Pruefung
    # (Server-Betrieb prueft am Reverse-Proxy); mit Launch-Token Standard 127.0.0.1/localhost.
    trusted_hosts: list[str] = Field(default_factory=list)
    # 2026-07-25 (Generalaudit): Passwort-Reset-/Invite-Links wurden bisher aus
    # dem (Client-kontrollierten!) Host/X-Forwarded-Host-Header konstruiert --
    # Host-Header-Injection auf dem OEFFENTLICHEN, unauthentifizierten
    # /auth/password-reset/request-Endpoint erlaubte einen gueltigen Reset-
    # Link auf eine Phishing-Domain fuer die HINTERLEGTE (echte) E-Mail-Adresse
    # des Opfers zu versenden (klassisches "Password-Reset-Poisoning"). Ist
    # public_base_url gesetzt, wird IMMER dieser vertrauenswuerdige Wert
    # genutzt (Header ignoriert). Fuer jede extern erreichbare Installation
    # (Tier 2/3, Browser-Hosting) MUSS dies konfiguriert werden. Bleibt NULL
    # (Tier-1-Desktop-Default, kein externer Zugriff), bleibt das bisherige
    # Header-Fallback-Verhalten unveraendert.
    public_base_url: str | None = None

    # Price refresh
    price_scheduler_enabled: bool = True
    price_scheduler_timezone: str = 'Europe/Zurich'
    price_scheduler_hour: int = 6
    price_scheduler_minute: int = 0
    price_refresh_max_attempts: int = 2
    price_refresh_retry_delay_seconds: float = 1.0
    # Mega-Audit (2026-08-04): der Stooq-Fallback-Batch-Loop
    # (price_updater._fetch_stooq_symbol_points) feuerte bisher eine
    # ungebremste Serie von HTTP-GETs ab -- am staerksten genau dann, wenn
    # der PRIMARY-Provider (yfinance) bereits ausfaellt und ALLE Symbole auf
    # Stooq zurueckfallen. Kleine feste Pause zwischen Requests, Default
    # konservativ (nicht gemessen, siehe PR-Kommentar).
    stooq_batch_throttle_seconds: float = 0.3
    # H285-13: ohne erreichbaren Anbieter blockierte POST /admin/prices/refresh
    # 449 s. Jeder Anbieteraufruf (Primaer, Fallback) bekommt hoechstens
    # price_refresh_provider_timeout_seconds, der ganze Abruf hoechstens
    # price_refresh_deadline_seconds; danach gelten die offenen Kurse als
    # "Zeitlimit" (Teil-/Totalausfall, kein stiller Erfolg).
    price_refresh_provider_timeout_seconds: float = 30.0
    price_refresh_deadline_seconds: float = 60.0

    # Market data provider strategy
    price_refresh_primary_provider: str = 'yfinance'
    price_refresh_fallback_provider: str = 'stooq'
    reference_data_active_provider: str = 'local_catalog'
    id_mapping_active_provider: str = 'product_symbol_or_isin'
    macro_assumptions_active_provider: str = 'manual_cma'
    target_market_price_provider: str = 'twelvedata'
    target_reference_data_provider: str = 'eodhd'
    target_id_mapping_provider: str = 'openfigi'
    target_macro_core_provider: str = 'fred'
    target_macro_euro_provider: str = 'ecb'
    target_macro_swiss_provider: str = 'snb'
    target_enterprise_reference_provider: str = 'six'
    twelvedata_api_key: str | None = Field(default=None, repr=False)
    eodhd_api_key: str | None = Field(default=None, repr=False)
    openfigi_api_key: str | None = Field(default=None, repr=False)
    fred_api_key: str | None = Field(default=None, repr=False)
    six_api_key: str | None = Field(default=None, repr=False)
    alphavantage_api_key: str | None = Field(default=None, repr=False)

    # V3 Sprint 2026-05 (Multi-Source Data Aggregator).
    # Komma-separierte Reihenfolge der Provider; erste = Primary.
    # Gueltige Werte: yfinance, stooq, alphavantage, twelvedata
    # Default: yfinance,stooq,alphavantage (gratis-only, Tier 1)
    market_data_providers: str = 'yfinance,stooq,alphavantage'
    market_data_unhealthy_ttl_seconds: int = 300

    # P15 — Scheduler-Hooks fuer Cache-Purge und Cross-Validation.
    # daily_cache_purge laeuft taeglich 03:00 lokal (purgt expired Cache-Eintraege).
    # weekly_validation laeuft sonntags 04:00 lokal (Median-Vergleich Provider).
    market_data_cache_purge_enabled: bool = True
    market_data_cache_purge_hour: int = 3
    market_data_cache_purge_minute: int = 0
    market_data_validation_enabled: bool = False
    market_data_validation_hour: int = 4
    market_data_validation_minute: int = 0
    market_data_validation_day_of_week: str = 'sun'
    market_data_validation_symbols: str = ''  # kommaseparierte Liste
    market_data_validation_threshold_bps: int = 300
    market_data_daily_refresh_enabled: bool = True
    # Mega-Audit (2026-08-04): lag per Werkseinstellung exakt auf derselben
    # Uhrzeit wie price_scheduler_hour/minute (06:00:00) -- beide Jobs feuerten
    # zeitgleich gegen dieselben unauthentifizierten Provider (yfinance/stooq)
    # und verdoppelten die Last genau im Risiko-Zeitfenster. 20 Min. Versatz
    # entzerrt das, ohne die Jobs inhaltlich zu aendern.
    market_data_daily_refresh_hour: int = 6
    market_data_daily_refresh_minute: int = 20
    market_data_daily_refresh_max_symbols: int = 500
    # w41b3 (A1190-10): Nachlauf Beobachtungsstatus der Franken-Ereignisse
    # (nur mit market_data_daily_refresh_enabled); Tests schalten ihn ab.
    market_data_event_followup_enabled: bool = True

    # P22 — Webhook-Notifier fuer Validation-Alerts. Default leer = no-op.
    market_data_alert_webhook_url: str = Field(default='', repr=False)
    market_data_alert_webhook_timeout_seconds: float = 5.0

    # System / diagnostics
    recent_log_lines_default: int = 120
    recent_log_lines_max: int = 500

    # Sprint U-7 (2026-06-04): Content-Security-Policy + Permissions-Policy.
    csp_enabled: bool = True
    csp_policy: str = ''
    permissions_policy_enabled: bool = True
    hsts_enabled: bool = False

    # RESOURCE-001 (Codex-Audit 2026-08-27, docs/audits/2026-08-27-request-
    # ingestion-and-resource-governance-audit.md): globale Obergrenze fuer
    # eingehende Request-Bodies, durchgesetzt von core.middleware.
    # MaxBodySizeMiddleware BEVOR FastAPI/Starlette JSON oder Multipart
    # parst. Vorher gab es ausser CORS+RequestContext keine Body-Schranke --
    # ein unauthentifizierter Client konnte z.B. gegen den oeffentlichen
    # /auth/password-reset/request-Endpoint einen beliebig grossen Body
    # senden und wurde erst NACH vollstaendigem Puffern/Parsen abgelehnt.
    # Default 10 MiB ist grosszuegig bemessen relativ zum groessten bekannten
    # legitimen Payload (Fondsuniversum-CSV-Import, hart auf 2 MiB begrenzt,
    # siehe routers/review.py::_PRODUCT_IMPORT_MAX_FILE_BYTES) und dem
    # Bulk-JSON-Produktimport (max. 1000 Fonds), laesst aber genug Bounded-
    # Headroom fuer normales Wachstum, ohne unbegrenzt zu sein.
    max_request_body_bytes: int = 10 * 1024 * 1024

    # Sprint U-64 (2026-06-04): Telemetrie-Adapter (opt-in).
    telemetry_enabled: bool = False
    telemetry_dsn: str = Field(default='', repr=False)
    telemetry_environment: str = ''
    telemetry_sample_rate: float = 1.0

    # U-8 — DB-Backup-Strategie (PR #106).
    backup_enabled: bool = True
    # K-11 (Codex H-287): typisierter Nachweis einer externen Sicherung samt
    # Restore-Probe vor der Migration einer PostgreSQL-Datenbank mit Bestand
    # (JSON, Umgebung PRE_MIGRATION_BACKUP_EVIDENCE; Felder: BACKUP.md).
    pre_migration_backup_evidence: str = Field(default='', repr=False)
    backup_dir: str = str(Path.home() / 'ares' / 'backups')
    backup_retain_days: int = 30
    backup_keep_minimum: int = 3
    backup_scheduler_enabled: bool = True
    backup_scheduler_timezone: str = 'Europe/Zurich'
    backup_scheduler_hour: int = 3
    backup_scheduler_minute: int = 0

    # Roadmap #15 (Off-Site-Backup-Replikation, 2026-08-07): das lokale,
    # verschluesselte SQLCipher-Backup (siehe backup_dir oben) schuetzt nicht
    # gegen einen Ausfall des Standorts selbst (Hardware/RZ-Ausfall). Opt-in
    # Kopie via rsync-ueber-SSH an einen zweiten CH-Standort. Default AUS --
    # erfordert einen bereits eingerichteten SSH-Zugang zum Ziel-Host.
    # N-899-13 (H10): Update-Feed-URL der Desktop-Shell. Setzt der
    # Electron-Hauptprozess beim Start des Backends aus der gepackten
    # Build-Konfiguration (leer = Updates aus). Teil des Egress-Fassungs-Hashes.
    desktop_update_feed_url: str = ''
    backup_offsite_enabled: bool = False
    # rsync-Zielangabe, z.B. "ares-offsite@backup-host.example:/srv/ares-offsite/"
    backup_offsite_target: str = ''
    backup_offsite_ssh_key_path: str = ''
    backup_offsite_ssh_port: int = 22
    # Sekunden, nach denen ein haengender rsync-Versuch abgebrochen wird --
    # ein Netzwerk-Hang darf den Backup-Scheduler nie blockieren.
    backup_offsite_timeout_seconds: int = 120

    # BACKUP-FAILURE-SILENT-LOG-ONLY-001 (Kontrollrunde 2026-09-27): ein
    # fehlgeschlagenes taegliches Backup landete bisher nur im Log
    # (logger.exception) -- kein Mechanismus informierte den Betreiber aktiv.
    # Bei einem Tier-1-Self-Hosted-Betrieb (kein zentrales Log-Monitoring)
    # koennten Backups wochenlang ausfallen, ohne dass es jemand bemerkt.
    # Wiederverwendet denselben opt-in Slack-/Discord-/generisch-Webhook-
    # Mechanismus wie services/market_data/notifier.py (P22) -- dediziertes
    # Setting statt Wiederverwendung von market_data_alert_webhook_url, da
    # ein Betreiber Backup- und Marktdaten-Alerts an unterschiedliche Kanaele
    # routen koennte. Default leer = no-op, kein Netzwerkverkehr.
    backup_alert_webhook_url: str = Field(default='', repr=False)
    backup_alert_webhook_timeout_seconds: float = 5.0

    # U-19 — Aggregator-Cache (Roadmap-Punkt 19). compute_advisory_report
    # macht 17 Sektionen mit je mehreren DB-Queries; der Sub-App-User klickt
    # durch Sektionen und triggert pro Sektionsanzeige einen vollen Recompute.
    # In-Memory-TTL+LRU-Cache zwischen HTTP-Endpoint und Aggregator.
    aggregator_cache_enabled: bool = True
    aggregator_cache_ttl_seconds: int = 60
    aggregator_cache_max_size: int = 256

    # Optimizer (siehe docs/planning/2026-05-05-stochastic-optimizer-spec.md
    # und claude-bericht-Advisory-Methodik-assetallocation-optimierung-v3-codeplan.md).
    # Gueltige Werte:
    # - 'house_matrix': expliziter Legacy-/Notbetrieb; Solver wird nicht ausgefuehrt.
    # - 'iterative': reservierter Legacy-/Experimentmodus, faellt auf house_matrix.
    # - 'shadow_stochastic': Solver laeuft parallel; House-Matrix bleibt aktive
    #   Zielallokation. Solver-Ergebnis wird nur als Methodenvergleich geliefert
    #   und NICHT auf der TargetAllocation als optimization_* persistiert.
    # - 'stochastic' (default): finales Produktionsmodell. House Matrix liefert
    #   Initialisierung/Policy-Bounds und bleibt auditierter technischer Fallback.
    optimizer_mode: str = 'stochastic'

    # CERT-OPTIMIZER-OBJECTIVE-001 (2026-10-08): typed, startup-validated
    # counterpart to the env var the optimizer objective reads at run time
    # (services.optimizer.objective.resolve_goal_weighting_mode). Declared
    # here so deployment-config gates can assert the same fail-closed
    # contract ("equal" | "hardness", unset -> DEFAULT_GOAL_WEIGHTING_MODE, everything else
    # rejected) independently of any particular run. The objective module
    # remains the per-run source of truth because a config change must take
    # effect on the next optimizer run without a process restart; this field
    # exists for startup/deployment validation parity, not as the runtime
    # read path.
    optimizer_goal_weighting: str = DEFAULT_GOAL_WEIGHTING_MODE

    # Mean-Shift Importance Sampling fuer Tail-Risk im stochastic Optimizer
    # (Phase 5 der Stochastic-Optimizer-Spec). Default OFF, opt-in via
    # MC_IMPORTANCE_SAMPLING_ENABLED=true. Bringt 5-10x Varianz-Reduktion
    # bei Tail-Statistiken (P(Drawdown > X)) ohne Bias. Siehe
    # services/optimizer/importance_sampling.py.
    mc_importance_sampling_enabled: bool = False
    # Shift-Magnitude in Standard-Deviationen (typisch 0.3-1.0). Hoeher =
    # mehr Tail-Konzentration aber hoeherer Bias-Variance-Tradeoff.
    mc_importance_sampling_strength: float = 0.5
    # P1 (2026-06-06): Auto-Decision — IS wird automatisch aktiviert wenn der
    # Mandate-Context Tail-Schutz erfordert (konservatives Risikoprofil,
    # Decumulation, mindestens ein hart-Ziel). Default TRUE — das ist die
    # Verbesserung gegenueber dem urspruenglichen Phase-5 opt-in-Konzept.
    # Wenn mc_importance_sampling_enabled=True ueberschreibt das die
    # Auto-Decision (legacy force-on). Wenn beide False: nie IS.
    mc_importance_sampling_auto_enable: bool = True
    # Sprint C2-Wiring (2026-06-08): Default Tax-Modus fuer simulate_wealth_paths.
    # 'median' (Default) = Backwards-Compat. HNW-Mandate koennen via Admin auf
    # 'binned' setzen fuer per-Pfad-progressive-Tax-Berechnung. 'per_path' nur
    # fuer Audit-Strict-Modus (langsam).
    mc_default_tax_mode: str = "median"

    # W2-804-01 (2026-10-31): optionaler Pfad (ausserhalb des Repos) zu einem
    # JSON-Erwartungs-Manifest des externen Tax-Plugin-Bestands
    # (Env TAX_PLUGIN_EXPECTED_MANIFEST). Gesetzt: fehlende, doppelte,
    # unerwartete oder SDK-inkompatible Plugins stoppen den Boot hart.
    # Leer: Nullfall erlaubt, wird aber geloggt. Format siehe
    # services/tax/plugin_inventory.py.
    tax_plugin_expected_manifest: str = ''

    # ----- Sprint T1 (2026-06-08): 3-Tier-Hosting-Architektur -----
    # Bestimmt Deployment-Charakteristik des Backends.
    # 'tier1' (Default): Self-Hosted, single-tenant ('main'), kein Tenant-UI
    # 'tier2': Shared-Cloud, multi-tenant via RLS / JWT-claim
    # 'tier3': Dedicated-VPS, single-tenant per Instance, voll-Multi-User
    # Siehe docs/adr/ADR-009-3-tier-hosting-architecture.md
    deployment_tier: str = "tier1"
    # Tenancy-Modus — fuer Tier 1 + 3 = 'single', fuer Tier 2 = 'multi'.
    # Wird typischerweise vom Tier abgeleitet, kann aber manuell ueberschrieben
    # werden (z.B. Tier 1 Multi-User-Test-Setup).
    tenancy_mode: str = "single"
    # Tenant-Admin-UI fuer Super-Admin. Tier 2 = True, sonst False.
    tenant_admin_ui_enabled: bool = False
    # Tier-1-Einzelfirmen-Gate (CH-RC 27.11.2026): eine Ares-Instanz bedient
    # standardmaessig genau EINE Firma ('single_company'). Mehrere Firmen auf
    # einer Instanz nur mit ausdruecklichem 'multi_tenant' (Tier 2, strikte
    # Mandantentrennung). Fail-closed: ohne Angabe gilt 'single_company'; eine
    # zweite Firma wird mit SECOND_TENANT_FORBIDDEN abgelehnt, eine Datenbank
    # mit mehr als einer Firma startet nicht (TENANT_COUNT_INVALID). Der Modus
    # ist nach dem ersten Start unveraenderlich: ein Wechsel verlangt die
    # Bestaetigung deployment_mode_change_confirmation="<alt>-><neu>" und wird
    # im hash-verketteten Audit-Manifest (audit_log,
    # table_name='deployment_manifest', field_name='deployment_mode') festgehalten.
    deployment_mode: Literal["single_company", "multi_tenant"] = "single_company"
    deployment_mode_change_confirmation: str = ""
    # K-10 (Kaeuferpruefung H-282): Benutzerzahl, die die installierte Lizenz
    # im Einzelfirmenbetrieb hoechstens erlaubt. Die Firma startet mit einem
    # Benutzer (Tenant.max_users=1); der Firmen-Admin hebt die Grenze selbst
    # bis zu diesem Wert an (PUT /tenants/me, auditiert). Darueber hinaus nur
    # mit einer groesseren Lizenz (dieser Wert, vom Betreiber/Installer
    # gesetzt). Im Mehrfirmenbetrieb unbenutzt: dort setzt der Betreiber
    # max_users je Firma (PUT /tenants/{id}).
    # Codex H-287 (C-H283-13-02): bewusst KEIN Zahlen-Default. Die
    # Lizenzgrenze ist ein Vertragswert des Betreibers/Owners
    # (LICENSED_MAX_USERS), kein Produktwert. Ohne Wert bleibt die Firma bei
    # ihrem Bestand (Ersteinrichtung: ein Benutzer) und das Anheben ist mit
    # LICENSE_USER_LIMIT_UNCONFIGURED gesperrt (routers/tenants.py).
    licensed_max_users: int | None = Field(default=None, ge=1)
    # H-226 B1 (ADR-016 E2): Serverprofil fuer den Selbstbetrieb durch ein
    # Institut. Aus (Default) = unveraendertes Desktop-/Kleinserververhalten.
    # An = PostgreSQL-only, getrennte Prozessarten (web/worker/migrator) und
    # Pflicht-Betriebswerte aus config/bank_operating_values.json; fehlt einer
    # mit enforcement=startup, startet Ares nicht (typisierter Grund, kein
    # erfundener Default). Organisatorische Werte sperrt die Software nicht.
    server_profile: bool = False
    process_role: Literal["all", "web", "worker", "migrator"] = "all"
    # Je Rollout freigegebene, zusaetzlich kompatible Alembic-Revisionen
    # (kommagetrennt). Readiness vergleicht dagegen und migriert nie selbst.
    schema_compatible_revisions: str = ""
    db_pool_size: int | None = None
    db_max_overflow: int | None = None
    # E4-7 (Audit H-284, Lastprobe E-4): Wartezeit auf eine freie Verbindung
    # des Pools, bevor die Anfrage mit einem Fehler endet. 30 = bisheriger fester Wert;
    # die Betriebsdoku (docs/bank/README.md) empfiehlt fuer PostgreSQL 10.
    db_pool_timeout_seconds: int = 30
    db_connect_timeout_seconds: int | None = None
    db_statement_timeout_ms: int | None = None
    db_lock_timeout_ms: int | None = None
    db_idle_in_transaction_timeout_ms: int | None = None
    # H-226 B5d (AC-65): Vertrauensrolle der RLS-Sitzungsvariablen
    # (``<p>_runtime`` aus scripts/provision_postgres_roles.py). Nur ihre
    # Mitglieder (Web, Worker, Owner/Migrator) wirken mit app.tenant_id /
    # app.rls_bypass; im Serverprofil Pflicht.
    db_rls_trust_role: str | None = None
    # H-226 B2 (ADR-016 E13): Schluesselprovider fuer Daten-Schluessel (DEKs).
    # "" = keiner (Desktop-Standard), "local" = Software-Schluesselbund nur fuer
    # Entwicklung/Test (in Produktion verweigert), pkcs11/kmip/kms = Backends des
    # Instituts (in diesem Release nicht enthalten -> Start verweigert).
    kek_provider: Literal["", "local", "pkcs11", "kmip", "kms"] = ""
    # JSON {"<version>": "<base64 32 Byte>"}; nur fuer kek_provider=local.
    kek_local_keyring: str = Field(default="", repr=False)
    kek_current_version: str = ""
    # H-226 B2b: HSM ueber PKCS#11 (kek_provider=pkcs11). PIN nur aus Umgebung/
    # Secret-Mount, nie in Argumenten oder Logs.
    kek_pkcs11_library: str = ""
    kek_pkcs11_token_label: str = ""
    kek_pkcs11_pin: str = Field(default="", repr=False)
    kek_pkcs11_key_label_prefix: str = ""
    # H-226 B2c (AC-50): feste Identitaet des HSM -- Seriennummer des Tokens und
    # SHA-256 der PKCS#11-Bibliothek (absoluter Pfad), vom Institut freigegeben.
    kek_pkcs11_token_serial: str = ""
    kek_pkcs11_library_sha256: str = ""
    # H-226 B4a (ADR-016 E3/E5): Maschinenzugaenge der Integrationsclients.
    # Ares ist Resource Server: Tokens stellt der Autorisierungsserver des
    # Instituts aus (Client Credentials, private_key_jwt); Ares prueft sie gegen
    # die hier hinterlegten oeffentlichen Schluessel (JWKS, kein Netzabruf).
    # Laufzeit/Uhrentoleranz und Senderbindung sind Institutswerte
    # (machine.token_policy, machine.sender_constraint_profile) -- ohne sie
    # startet Ares mit machine_access=true nicht.
    # H-226 B7 (ADR-016 E7): Ereignisse an Systeme des Instituts (Outbox,
    # signierte Webhooks). Aus = keine Outbox-Zeilen, keine Zustellung. An nur im
    # Serverprofil und nur mit allen Institutswerten (events.*), sonst Startabbruch.
    # H-226 B8 (AC-30): Worker-Koordination (worker.lease_policy). Lease-Dauer
    # und Heartbeat-Intervall in Sekunden; ohne sie startet kein Worker.
    worker_lease_seconds: int | None = None
    # H-226 B8 (AC-68): Verzeichnis des DSG-Loeschjournals im Serverbetrieb,
    # ausserhalb der Datenbank und ihrer Sicherungen (persistentes Volume).
    # Nach jeder Wiederherstellung wendet die Restore-Probe es erneut an.
    erasure_journal_dir: str | None = None
    # C-H272-02: Signatur-Schluessel des Loeschjournals (Base64, >= 32 Byte; nur
    # aus Secret-Mount/Umgebung, getrennt von Datenbank und ihren Sicherungen)
    # und Verzeichnis des Journal-Kopfs (getrennt vom Journal, WORM-geeignet).
    erasure_journal_key: str = Field(default="", repr=False)
    erasure_journal_head_dir: str | None = None
    worker_heartbeat_seconds: int | None = None
    # H-226 B6: Importauftraege aus Fremdsystemen (Staging, Vorschau, Uebernahme).
    # Ohne diese Institutswerte nimmt /api/v1/imports nichts an (fail-closed):
    # import.payload_limits und import.retention_and_deletion.
    import_max_payload_bytes: int | None = None
    import_max_records: int | None = None
    import_staging_retention_hours: int | None = None
    # H-226 B9 (AC-53/AC-54): Export der Auditkette an das SIEM des Instituts
    # (telemetry.siem_target). CA-Datei des Instituts, Client-Zertifikat und
    # -Schluessel als Dateien aus dem Secret-Mount. siem_export_gate entscheidet,
    # ob ein Ausfall das Fachgeschaeft sperrt (telemetry.export_gate).
    siem_export_enabled: bool = False
    siem_otlp_url: str = ""
    siem_ca_file: str = ""
    siem_client_cert_file: str = ""
    siem_client_key_file: str = ""
    siem_export_timeout_seconds: int | None = None
    siem_export_gate: str = ""
    events_enabled: bool = False
    # Nur "ed25519" (asymmetrisch, Standard-Webhooks "v1a"); bilaterales HMAC ist
    # nicht freigegeben (events.signature_mode).
    events_signature_mode: str = ""
    # Ed25519-Privatschluessel (PEM, PKCS#8) nur aus Secret-Mount/Umgebung.
    events_signing_key: str = Field(default="", repr=False)
    events_signing_kid: str = ""
    # Kommagetrennte Hostnamen (events.target_allowlist); nur https, Port 443.
    events_target_allowlist: str = ""
    # events.delivery_policy: Wartezeiten in Sekunden je Wiederholung, danach
    # Dead-Letter; Abschaltung eines Ziels nach N Fehlschlaegen in Folge.
    events_retry_schedule_seconds: str = ""
    events_disable_after_failures: int | None = None
    events_delivery_timeout_seconds: int | None = None
    # events.replay_policy: Toleranzfenster, das Empfaenger fuer webhook-timestamp
    # anwenden (wird mit den oeffentlichen Schluesseln veroeffentlicht).
    events_replay_tolerance_seconds: int | None = None
    machine_access: bool = False
    machine_token_issuer: str = ""
    machine_token_audience: str = ""
    machine_token_jwks: str = ""
    machine_token_max_lifetime_seconds: int | None = None
    machine_clock_skew_seconds: int | None = None
    machine_sender_constraint: Literal["", "dpop", "mtls"] = ""
    # H-226 B4b (AC-28): Grenzwerte je Minute, ueber alle Replikate gezaehlt
    # (Institutswert machine.rate_limits). Je Client und Route sowie je Mandant.
    machine_rate_limit_client_route_per_minute: int | None = None
    machine_rate_limit_tenant_per_minute: int | None = None
    # H-226 B3a (ADR-016 E4): Menschen ueber den Identitaetsdienst des Instituts
    # (OIDC Authorization Code + PKCE, Client-Authentisierung private_key_jwt).
    # Vertrauen (idp.oidc_trust), MFA-Nachweis (idp.mfa_assurance) und lokale
    # Notfallkonten (idp.emergency_accounts) sind Institutswerte; ohne sie
    # startet Ares mit oidc_enabled=true nicht.
    oidc_enabled: bool = False
    oidc_issuer: str = ""
    oidc_client_id: str = ""
    oidc_authorization_endpoint: str = ""
    oidc_token_endpoint: str = ""
    oidc_jwks: str = ""
    oidc_client_private_key: str = Field(default="", repr=False)
    oidc_client_key_id: str = ""
    oidc_clock_skew_seconds: int | None = None
    oidc_tenant_id: str = ""
    oidc_group_claim: str = ""
    # JSON {"<stabile Gruppen-ID>": "<Ares-Rolle>"}; nie Anzeigenamen (AC-04).
    oidc_group_role_map: str = ""
    # Kommagetrennte acr-Werte, die die lokale TOTP-Pflicht ersetzen (AC-08).
    oidc_accepted_acr: str = ""
    oidc_local_login: Literal["", "disabled", "super_admin_only"] = ""
    oidc_post_login_path: str = "/"
    # H-226 B3b: SCIM 2.0 (RFC 7643/7644) fuer Anlage und Deprovisionierung durch
    # den Verzeichnisdienst des Instituts; Aufrufer ist ein Machine Principal mit
    # Scope identities:provision. Schwelle fuer Deaktivierungen je Stunde ist ein
    # Institutswert (idp.scim_bulk_change_policy).
    scim_enabled: bool = False
    scim_max_deactivations_per_hour: int | None = None
    # H-226 B5a: Idempotency-Key (api.idempotency_policy). Ohne Werte sind
    # Schreibbefehle unter /api/v1 gesperrt (IDEMPOTENCY_POLICY_MISSING); Lesen
    # bleibt moeglich.
    api_idempotency_retention_seconds: int | None = None
    api_idempotency_max_key_length: int | None = None
    # C-H260-01: Vier-Augen-Entscheide (governance.dual_control_policy). JSON
    # {"request_ttl_seconds": <int>, "roles": {"<aktion>": ["<rolle>", ...]}};
    # Rollen und Gueltigkeit sind Institutswerte. Fehlt eine Aktion, ist sie
    # gesperrt (fail-closed), z. B. "field_authority".
    dual_control_policy: str = ""
    # E1 (2026-06-14): Strikte Mandanten-Trennung. Default False = BC (Rows mit
    # tenant_id IS NULL gelten als zum eigenen Tenant gehoerig). True (Multi-Firma/
    # Staging) = NUR exakter Tenant-Match, NULL-Rows sind unsichtbar. Voraussetzung:
    # Backfill gelaufen + alle Creates setzen tenant_id (Client/Mandate/User/Baustein).
    strict_tenant_isolation: bool = False
    # E1 (2026-06-14): Pflicht-2FA. True (Staging/extern) = Nutzer ohne aktives
    # 2FA muessen es nach dem Login zwingend einrichten, bevor sie weiterarbeiten.
    require_2fa: bool = False

    # FIDLEG-Hard-Gate fuer die Eignungspruefung (Welle 2.1, 2026-07).
    # ELIG-GATE-001 (2026-10-25): Default TRUE (fail-closed). Die Strategie-/
    # Empfehlungs-Endpunkte blockieren mit HTTP 409, solange
    # audit_mandate_suitability() keine konforme, aktuelle Eignungspruefung
    # meldet (FIDLEG Art. 11-13); siehe suitability_gate_blocks(). Die
    # Produkteignung pro Position pruefen Generate (is_eligible_candidate) und
    # die Finalisierung unabhaengig von
    # diesem Flag. Abschalten nur explizit per Config.
    require_suitability_before_recommendation: bool = True

    # E1 (2026-06-14): SMTP fuer Einladungs-E-Mails (Onboarding). Default AUS —
    # ist es aus/unkonfiguriert, faellt der Invite-Flow auf Link-Copy zurueck
    # (kein harter Fehler). Stdlib-smtplib, keine neue Dependency.
    smtp_enabled: bool = False
    smtp_host: str = ''
    smtp_port: int = 587
    smtp_user: str = ''
    smtp_password: str = Field(default='', repr=False)
    # W4-d: kein erfundener Absender. Ohne SMTP_FROM (<ARES_NO_REPLY_EMAIL>,
    # Owner-Wert) verschickt services/mailer.py nichts (fail-closed, klare
    # Meldung im Log); der Invite-Flow faellt auf Link-Copy zurueck.
    smtp_from: str = ''
    # W4-d: kontrollierte Hauptdomain (<ARES_DOMAIN>, Owner-Wert, kein Default).
    # Wird z.B. als Domain-Teil der ICS-UIDs verwendet; leer = UIDs ohne Domain.
    ares_domain: str = ''
    smtp_use_tls: bool = True        # STARTTLS auf smtp_port
    smtp_timeout_seconds: int = 10

    # Phase-0 safety gate for external access. Staging sets this to False so
    # writes explicitly classified as real client data are rejected.
    allow_real_client_data: bool = True
    # Tenant-DEK envelope encryption. Production/Tier-2 should supply this via
    # env/vault (TENANT_MASTER_KEK); development can pass an explicit KEK in tests.
    tenant_master_kek: str = Field(default='', repr=False)
    # H-389 (A1210b-05): ausgemusterte Master-KEKs (durch Leerraum oder Komma
    # getrennt), nur zum Pruefen alter Siegel (core/install_seal.py) nach einer
    # KEK-Rotation. Neue Siegel entstehen immer mit ``tenant_master_kek``.
    tenant_master_kek_retired: str = Field(default='', repr=False)
    # RB-1: Pfad der DPAPI-geschuetzten KEK-Ablage (Datei im userData-Ordner der
    # Desktop-Shell; Electron setzt ihn beim Spawn). Leer = keine Ablage: die
    # KEK kommt dann ausschliesslich aus TENANT_MASTER_KEK (Server/Staging,
    # Tests). Siehe ``ensure_tenant_master_kek`` am Ende dieses Moduls.
    tenant_master_kek_file: str = ''
    # EXE-P (H-187): Pfad der DPAPI-geschuetzten Ablage des SQLCipher-
    # Datenbankschluessels (Datei im userData-Ordner, Electron setzt ihn beim
    # Spawn). Nur die gepackte EXE nutzt ihn; dort ist er Pflicht (fail-closed,
    # ``ensure_packaged_db_key``). Quellbetrieb/Tests: leer, unveraendert.
    db_key_file: str = ''
    # H-217 C-G1-02: Pfad der DPAPI-geschuetzten Ablage des installations-
    # spezifischen JWT-Signaturschluessels (userData, Electron setzt ihn). Nur
    # die gepackte EXE nutzt ihn; dort ist er Pflicht und die EINZIGE Quelle des
    # Schluessels (``ensure_packaged_secret_key``) -- SECRET_KEY aus Umgebung
    # oder .env wird in der EXE nie verwendet. Quellbetrieb/Tests: leer.
    secret_key_file: str = Field(default='', repr=False)
    # S4b (H-208 / C-H207-06): private Statusdatei der Desktop-Shell fuer einen
    # typisierten Startabbruch und ihre Korrelations-ID (pro Start zufaellig).
    # Leer = kein Kanal (Quellbetrieb/Tests). Siehe ``write_startup_failure_status``.
    startup_status_file: str = ''
    startup_correlation_id: str = Field(default='', repr=False)
    # N-935-01 (H-187 Fixrunde 1): KEIN Settings-Feld fuer ein TEST-
    # Referenzpaket. Der Server nimmt nie ein Testpaket an; der Strategie-
    # Nachweis des Packaging-Smokes laeuft als eigener Prozess
    # ``ares-api.exe --self-test-strategy`` (packaging_selftest_strategy.py).

    # SEC-007 (Codex-Audit 2026-08-26): der bisherige `.sha256`-Sidecar neben
    # jedem Backup ist UNKEYED -- er beweist nur Zufallsintegritaet, nicht
    # Authentizitaet. Ein Angreifer mit Schreibrecht auf das Backup-Verzeichnis
    # kann Backup UND Sidecar gemeinsam ersetzen; der Restore-Pfad wuerde das
    # klaglos akzeptieren. Ist backup_hmac_key gesetzt (separat verwalteter
    # Schluessel, NICHT identisch mit db_key/secret_key/tenant_master_kek),
    # signiert services/backup.py zusaetzlich mit HMAC-SHA256 und der Restore
    # verifiziert/scheitert fail-closed bei fehlendem oder falschem Sidecar.
    # Default leer -> unveraendertes Verhalten (reiner Tier-1-Desktop-Betrieb,
    # kein zusaetzliches Schluesselmaterial zu verwalten).
    backup_hmac_key: str = Field(default='', repr=False)

    # F6 (Codex-Entscheid Runde 3, 2026-11-07): Grenze der SYNCHRONEN
    # Audit-Kettenpruefung beim Start. Darueber laeuft die Vollpruefung
    # chunked im Hintergrund (sichtbarer Status: GET /admin/system/audit-log/
    # verification-status und Compliance-Warnung); das Bestandssiegel wird
    # unabhaengig von der Zeilenzahl vor dem Return gebildet. Die Grenze
    # begrenzt nur die Startzeit, nie den Pruefumfang.
    audit_startup_check_max_rows: int = Field(default=200_000, ge=1)
    # Zeilen je Teilschritt der Hintergrundpruefung (eigene kurze Session je
    # Teilschritt, Fortschritt nach jedem Teilschritt gespeichert).
    audit_verify_chunk_size: int = Field(default=5_000, ge=1)

    # Browser-Hosting (2026-06-10): Haupt-App (ares.html) ueber das Backend
    # ausliefern, damit ein einzelner Host/Tunnel die komplette App im Browser
    # bereitstellt (Remote-Demo/Tier-2). Default AUS — Tier-1/Electron laedt die
    # HTML weiterhin lokal via file://. Nur fuer Browser-/Tunnel-Demos einschalten.
    serve_main_frontend: bool = False

    # Sprint U-P8 Fix M1 (2026-05-20): Block-Diagonal Sub-Asset-Class
    # Korrelation innerhalb eines Buckets. Default 1.0 = perfekt korreliert
    # (Backwards-Compat zur Bucket-Skalar-Vola). Werte < 1.0 aktivieren
    # echte Intra-Bucket-Diversifikation (z.B. CH-Equity ↔ EM-Equity ρ=0.7-0.8).
    # Inter-Bucket-Korrelationen bleiben aus _DEFAULT_CORRELATION_MATRIX
    # (siehe portfolio_engine._DEFAULT_CORRELATION_MATRIX).
    sub_class_intra_correlation: float = 1.0

    # H-294 (Codex-Kundenabnahme Backtesting): historische Simulation,
    # Vergleichsindex und historische Stress-Szenarien gehen erst an Kunden
    # (PDF, Berichtskapitel, Reporting-App, Backtest-API), wenn der Owner sie
    # nach der Nachpruefung ausdruecklich freigibt. Standard: gesperrt.
    # Auswertung nur ueber ``backtest_customer_release()`` (unten).
    backtest_customer_release: bool = False

    @property
    def production_mode(self) -> bool:
        """EXE-P (H-187): Produktionsregeln gelten bei ``app_env=production``
        ODER in der gepackten Desktop-EXE (``sys.frozen``). Eine Linie fuer
        IC-Sperre, Demo-Sperre und das Verbot des Laufzeit-Seedings."""
        return self.app_env == 'production' or bool(getattr(sys, 'frozen', False))

    @property
    def two_factor_required(self) -> bool:
        """H-224 (Sicherheits-Vollaudit, FINMA-Fernzugriff): 2FA ist Pflicht, wenn
        ``require_2fa`` gesetzt ist ODER Ares in Produktion als Server laeuft
        (PostgreSQL, Zugriff ueber das Netz). Der lokale Einzelplatz (SQLCipher)
        bleibt waehlbar; dort schuetzt zusaetzlich die Windows-Anmeldung."""
        server_mode = str(self.database_url or '').lower().startswith('postgresql')
        return bool(self.require_2fa or (self.production_mode and server_mode))

    @property
    def ic_release_required(self) -> bool:
        """CCX P5 / N-925-05 (CTO-Entscheid H-180): ohne IC-Freigabe der
        Risikoparameter keine Berechnung in Produktion -- ``app_env=production``
        ODER gepackte Desktop-EXE (``sys.frozen``), dieselbe Linie wie
        ``foundation_example_available``. Einzige Ausnahme: der Strategie-
        Selbsttest (``--self-test-strategy``, eigener Prozess ohne Server) mit
        seinem TEST-Paket (``strategy_self_test_package``); die Werte bleiben
        als nicht IC-freigegeben gekennzeichnet."""
        return self.production_mode and strategy_self_test_package() is None

    @property
    def runtime_reference_seed_allowed(self) -> bool:
        """EXE-P (H-187): Hausannahmen (Vorlagewerte) zur Laufzeit anlegen nur
        im Quell-/Testbetrieb -- in Produktion und in der gepackten EXE nie,
        ausser im Strategie-Selbsttest (eigener Prozess, nie im Server)."""
        return (not self.production_mode) or strategy_self_test_package() is not None

    @property
    def foundation_example_available(self) -> bool:
        """KN-B / E2E2-10: Der Demo-Systemfall ("Foundation Case laden") nur im
        Entwicklungs-/Demo-/Testbetrieb. Gesperrt in ``app_env=production`` und
        in der gepackten Produktivinstallation (PyInstaller-EXE der Desktop-App,
        ``sys.frozen``) -- bestehende Modus-Merkmale, kein neuer Schalter."""
        return not self.production_mode

    @field_validator('app_env')
    @classmethod
    def validate_app_env(cls, value: str) -> str:
        normalized = value.strip().lower()
        allowed = {'development', 'test', 'staging', 'production'}
        if normalized not in allowed:
            raise ValueError(f"app_env must be one of: {', '.join(sorted(allowed))}")
        return normalized

    @field_validator('jwt_issuer', 'jwt_audience', 'jwt_key_id')
    @classmethod
    def validate_jwt_binding(cls, value: str) -> str:
        cleaned = str(value or '').strip()
        if not cleaned:
            raise ValueError('jwt_issuer, jwt_audience and jwt_key_id must not be empty')
        return cleaned

    @field_validator('token_revoked_before')
    @classmethod
    def validate_token_revoked_before(cls, value: str | None) -> str | None:
        # Fail-closed: ein unlesbarer Wert wuerde sonst still ignoriert und
        # der beabsichtigte Massenwiderruf liefe ins Leere.
        cleaned = str(value or '').strip()
        if not cleaned:
            return None
        raw = cleaned[:-1] + '+00:00' if cleaned.endswith('Z') else cleaned
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError as exc:
            raise ValueError('token_revoked_before must be an ISO-8601 timestamp') from exc
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3] + 'Z'

    @field_validator('log_level')
    @classmethod
    def validate_log_level(cls, value: str) -> str:
        normalized = value.strip().upper()
        allowed = {'CRITICAL', 'ERROR', 'WARNING', 'INFO', 'DEBUG'}
        if normalized not in allowed:
            raise ValueError(f"log_level must be one of: {', '.join(sorted(allowed))}")
        return normalized

    @field_validator('optimizer_mode')
    @classmethod
    def validate_optimizer_mode(cls, value: str) -> str:
        normalized = value.strip().lower()
        allowed = {'house_matrix', 'shadow_stochastic', 'stochastic'}
        if normalized not in allowed:
            raise ValueError(f"optimizer_mode must be one of: {', '.join(sorted(allowed))}")
        return normalized

    @field_validator('optimizer_goal_weighting')
    @classmethod
    def validate_optimizer_goal_weighting(cls, value: str) -> str:
        return validate_goal_weighting_mode(value)

    @field_validator('sub_class_intra_correlation')
    @classmethod
    def validate_sub_class_intra_correlation(cls, value: float) -> float:
        v = float(value)
        if v < 0.0 or v > 1.0:
            raise ValueError(
                f"sub_class_intra_correlation muss in [0.0, 1.0] sein "
                f"(erhalten: {value})"
            )
        return v

    @field_validator(
        'price_refresh_primary_provider',
        'price_refresh_fallback_provider',
        'reference_data_active_provider',
        'id_mapping_active_provider',
        'macro_assumptions_active_provider',
        'target_market_price_provider',
        'target_reference_data_provider',
        'target_id_mapping_provider',
        'target_macro_core_provider',
        'target_macro_euro_provider',
        'target_macro_swiss_provider',
        'target_enterprise_reference_provider',
    )
    @classmethod
    def normalize_provider_name(cls, value: str) -> str:
        return value.strip().lower().replace('-', '_').replace(' ', '_')

    @field_validator(
        'db_pool_timeout_seconds',
        'log_max_bytes',
        'log_backup_count',
        'access_token_expire_minutes',
        'login_max_attempts',
        'login_window_seconds',
        'login_lockout_seconds',
        'recent_log_lines_default',
        'recent_log_lines_max',
        'market_data_daily_refresh_max_symbols',
        'solver_max_concurrent',
        'recommendation_max_concurrent',
        'max_request_body_bytes',
    )
    @classmethod
    def validate_positive_numbers(cls, value: int) -> int:
        if value <= 0:
            raise ValueError('value must be greater than 0')
        return value


    @field_validator('app_port')
    @classmethod
    def validate_app_port(cls, value: int) -> int:
        if not 1 <= value <= 65535:
            raise ValueError('app_port must be between 1 and 65535')
        return value

    @field_validator('trusted_proxy_count')
    @classmethod
    def validate_trusted_proxy_count(cls, value: int) -> int:
        if value < 0:
            raise ValueError('trusted_proxy_count must be >= 0')
        return value

    @field_validator('trusted_proxies')
    @classmethod
    def validate_trusted_proxies(cls, value: str) -> str:
        parse_trusted_proxies(value)  # ValueError bei Unsinn oder "jedem vertrauen"
        return ','.join(part.strip() for part in str(value or '').split(',') if part.strip())

    @model_validator(mode='after')
    def validate_proxy_count_needs_trusted_proxies(self):
        if self.trusted_proxy_count > 0 and not self.trusted_proxies:
            raise ValueError(
                'trusted_proxy_count is superseded: set trusted_proxies to the addresses/networks '
                'of your reverse proxies (X-Forwarded-For is only honoured from those peers)'
            )
        return self

    @field_validator('price_scheduler_hour')
    @classmethod
    def validate_price_scheduler_hour(cls, value: int) -> int:
        if not 0 <= value <= 23:
            raise ValueError('price_scheduler_hour must be between 0 and 23')
        return value

    @field_validator('price_scheduler_minute')
    @classmethod
    def validate_price_scheduler_minute(cls, value: int) -> int:
        if not 0 <= value <= 59:
            raise ValueError('price_scheduler_minute must be between 0 and 59')
        return value

    @field_validator('market_data_daily_refresh_hour')
    @classmethod
    def validate_market_data_daily_refresh_hour(cls, value: int) -> int:
        if not 0 <= value <= 23:
            raise ValueError('market_data_daily_refresh_hour must be between 0 and 23')
        return value

    @field_validator('market_data_daily_refresh_minute')
    @classmethod
    def validate_market_data_daily_refresh_minute(cls, value: int) -> int:
        if not 0 <= value <= 59:
            raise ValueError('market_data_daily_refresh_minute must be between 0 and 59')
        return value

    @model_validator(mode='after')
    def validate_cors_safety(self):
        """Sprint U-58/60 (2026-06-01): CORS-Audit-Safety.

        Regeln:
        - allow_origins darf NIE '*' enthalten — wuerde mit
          allow_credentials=True (in main.py hardcoded) eine Browser-Spec-
          Violation triggern und die Middleware ohne Schutz laufen lassen.
        - In Production: KEINE localhost/127.0.0.1-Origins (Browser-
          Berater-Setups, kein Dev-Loophole).
        """
        if any(str(o).strip() == '*' for o in self.cors_origins):
            raise ValueError(
                'cors_origins darf nicht "*" enthalten — '
                'mit allow_credentials=True ist das Browser-Spec-Verletzung. '
                'Liste konkrete Origins auf (Electron app://., '
                'http://localhost:5173 fuer Dev, etc.).'
            )
        if self.app_env == 'production':
            forbidden = [
                o for o in self.cors_origins
                if 'localhost' in str(o) or '127.0.0.1' in str(o)
            ]
            if forbidden:
                raise ValueError(
                    f'cors_origins in production darf keine localhost-'
                    f'Origins enthalten: {forbidden}'
                )
        return self

    @field_validator('backup_scheduler_hour')
    @classmethod
    def validate_backup_scheduler_hour(cls, value: int) -> int:
        if not 0 <= value <= 23:
            raise ValueError('backup_scheduler_hour must be between 0 and 23')
        return value

    @field_validator('backup_scheduler_minute')
    @classmethod
    def validate_backup_scheduler_minute(cls, value: int) -> int:
        if not 0 <= value <= 59:
            raise ValueError('backup_scheduler_minute must be between 0 and 59')
        return value

    @field_validator('backup_retain_days')
    @classmethod
    def validate_backup_retain_days(cls, value: int) -> int:
        if value < 0:
            raise ValueError('backup_retain_days must be >= 0 (0 = nie aufraeumen)')
        return value

    @field_validator('ares_domain')
    @classmethod
    def validate_ares_domain(cls, value: str) -> str:
        value = (value or '').strip().lower()
        if value and not _HOSTNAME_RE.fullmatch(value):
            raise ValueError('ARES_DOMAIN muss ein reiner Hostname sein (z.B. firma.example), ohne Schema, Pfad oder @')
        return value

    @field_validator('backup_keep_minimum')
    @classmethod
    def validate_backup_keep_minimum(cls, value: int) -> int:
        if value < 1:
            raise ValueError('backup_keep_minimum muss >= 1 sein (Katastrophen-Schutz)')
        return value

    @field_validator('aggregator_cache_ttl_seconds')
    @classmethod
    def validate_aggregator_cache_ttl(cls, value: int) -> int:
        if value < 0:
            raise ValueError('aggregator_cache_ttl_seconds muss >= 0 sein (0 = effektiv aus)')
        return value

    @field_validator('aggregator_cache_max_size')
    @classmethod
    def validate_aggregator_cache_max_size(cls, value: int) -> int:
        if value < 1:
            raise ValueError('aggregator_cache_max_size muss >= 1 sein')
        return value

    @model_validator(mode='after')
    def validate_server_profile(self):
        problem = _server_profile_problem(self)
        if problem:
            raise ValueError(problem)
        return self

    # H-226 B2: nach den Serverprofil-Pflichten (Datenbank, Rolle, Betriebswerte).
    @model_validator(mode='after')
    def validate_kek_provider(self):
        problem = _kek_problem(self)
        if problem:
            raise ValueError(problem)
        return self

    # H-226 B3b: SCIM (nach Maschinenzugang und Unternehmens-Login).
    @model_validator(mode='after')
    def validate_scim(self):
        problem = _scim_problem(self)
        if problem:
            raise ValueError(problem)
        return self

    # H-226 B3a: Unternehmens-Login.
    @model_validator(mode='after')
    def validate_oidc(self):
        problem = _oidc_problem(self)
        if problem:
            raise ValueError(problem)
        return self

    # H-226 B7: Ereigniszustellung (nach Serverprofil).
    @model_validator(mode='after')
    def validate_events(self):
        problem = _events_problem(self)
        if problem:
            raise ValueError(problem)
        return self

    # H-226 B9: SIEM-Export (nach Serverprofil).
    @model_validator(mode='after')
    def validate_siem_export(self):
        problem = _siem_export_problem(self)
        if problem:
            raise ValueError(problem)
        return self

    # H-226 B4a: nach Serverprofil und Schluesselprovider.
    @model_validator(mode='after')
    def validate_machine_access(self):
        problem = _machine_access_problem(self)
        if problem:
            raise ValueError(problem)
        return self

    @model_validator(mode='after')
    def validate_security(self):
        # H-217 C-G1-02: EINE Linie fuer alle Sicherheitsregeln -- ``production_mode``
        # (app_env=production ODER gepackte EXE), dazu staging. In der gepackten EXE
        # kommen JWT- und Datenbankschluessel erst NACH der Konstruktion aus ihren
        # DPAPI-Ablagen (``ensure_packaged_secret_key`` / ``ensure_packaged_db_key``
        # beim Import); dort und im Lifespan (``require_packaged_secret_key`` /
        # ``require_packaged_database``) werden sie fail-closed geprueft.
        production = self.production_mode
        hardened = production or self.app_env == 'staging'
        packaged = bool(getattr(sys, 'frozen', False))
        if production and self.optimizer_mode != 'stochastic':
            raise ValueError(
                'production requires optimizer_mode=stochastic; house_matrix '
                'is reserved for the audited internal solver fallback.'
            )
        if hardened and not packaged and self.secret_key == DEFAULT_SECRET_KEY:
            raise ValueError('secret_key must be overridden outside development/test')
        # SEC-002 (Codex-Audit 2026-08-26): der obige Check lehnte nur den EXAKTEN
        # Default-Platzhalter ab -- ein triviales secret_key='x' wurde klaglos
        # akzeptiert. HS256-JWTs mit einem erratbaren Schlüssel lassen sich mit
        # jeder bekannten aktiven User-ID faelschen (get_current_user() laedt die
        # Rolle zwar aus der DB, uebernimmt aber genau diese Rolle). Mindestens
        # 32 Zeichen (~256 Bit fuer zufaelliges ASCII-Schlüsselmaterial) ist die
        # von der JWT-Spezifikation fuer HS256 empfohlene Mindestlaenge. Volle
        # Entropie-Pruefung, Secret-Manager/HSM-Herkunft, DB-/KEK-/Webhook-Key-
        # Wiederverwendungs-Check und iss/aud/kid/Rotationsvertrag sind ein
        # groesseres, separates Vorhaben (nicht Teil dieses Fixes).
        if hardened and not packaged and len(self.secret_key) < 32:
            raise ValueError(
                'secret_key must be at least 32 characters long in staging/production '
                '(HS256 minimum recommended key size)'
            )
        # SEC-002: algorithm war ein freier String -- ein versehentlich (oder
        # boesartig ueber die Umgebung) gesetztes 'none' oder ein asymmetrischer
        # Algorithmus wuerde von jwt.decode(algorithms=[settings.algorithm])
        # unveraendert als erlaubt uebernommen. Diese App signiert/verifiziert
        # ausschliesslich HS256 (siehe services/auth.py-Migrationskommentar zur
        # jose->PyJWT-Umstellung); das wird jetzt als hartes Literal erzwungen.
        if self.algorithm != 'HS256':
            raise ValueError("algorithm must be 'HS256' (the only algorithm this app signs/verifies)")
        # H-219 C-G1-17: im Produktionsmodus (inkl. gepackter EXE) darf der Login-Schutz
        # nicht abgeschaltet werden; die Grenzwerte prueft der Feldvalidator (positiv).
        if self.production_mode and not self.login_rate_limit_enabled:
            raise ValueError('production requires login_rate_limit_enabled=true')
        uses_postgres = bool(
            self.database_url
            and str(self.database_url).strip().lower().startswith(("postgresql://", "postgresql+"))
        )
        if production and not packaged and not uses_postgres and not (self.db_use_sqlcipher and self.db_key):
            raise ValueError('production requires PostgreSQL or db_use_sqlcipher=true with a non-empty db_key')
        # #299-Security-Follow-up #5: Tenant-Isolation-Backstop erzwingen. Auf
        # Server-Deployments (PostgreSQL = Tier-2/3, mandantenfaehig) MUSS in
        # staging/production der App-Layer-Filter strikt sein — sonst waere eine
        # Row mit vergessenem tenant_id (NULL) tenant-uebergreifend sichtbar
        # (Guertel + Hosentraeger zur DB-seitigen RLS, die nur bei nicht-Superuser-
        # Rolle greift). Tier-1 (SQLite-Desktop, single-tenant) ist nicht betroffen.
        if hardened and uses_postgres and not self.strict_tenant_isolation:
            raise ValueError(
                'strict_tenant_isolation muss in staging/production mit PostgreSQL '
                'aktiv sein (Multi-Tenant-Isolation-Backstop).'
            )
        # AUDIT-FIX Fondsuniversum N-855-3 (2026-11): die Tenant-Admin-UI legt
        # weitere Tenants an. Ohne effektive strikte Mandantentrennung (gleiche
        # Regel wie services/auth.py::_effective_strict_tenant_isolation)
        # griffen dann die Tier-1-Ausnahmen (globaler Fondskatalog, CMA, FX)
        # in einer Installation mit mehreren Firmen. Fail-closed ablehnen.
        effective_strict = (
            bool(self.strict_tenant_isolation)
            or str(self.deployment_tier or '').strip().lower() == 'tier2'
            or str(self.tenancy_mode or '').strip().lower() == 'multi'
        )
        if self.tenant_admin_ui_enabled and not effective_strict:
            raise ValueError(
                'tenant_admin_ui_enabled=true erfordert strikte Mandantentrennung: '
                'strict_tenant_isolation=true oder deployment_tier=tier2 bzw. '
                'tenancy_mode=multi setzen.'
            )
        # Tier-1-Einzelfirmen-Gate: die Tenant-Admin-UI legt weitere Firmen an
        # und ist deshalb nur im ausdruecklichen Modus multi_tenant zulaessig;
        # multi_tenant selbst verlangt strikte Mandantentrennung.
        if self.tenant_admin_ui_enabled and self.deployment_mode != 'multi_tenant':
            raise ValueError(
                'tenant_admin_ui_enabled=true erfordert deployment_mode=multi_tenant '
                '(Tier-1-Einzelfirmen-Gate: single_company erlaubt genau eine Firma).'
            )
        if self.deployment_mode == 'multi_tenant' and not effective_strict:
            raise ValueError(
                'deployment_mode=multi_tenant erfordert strikte Mandantentrennung: '
                'strict_tenant_isolation=true oder deployment_tier=tier2 bzw. '
                'tenancy_mode=multi setzen.'
            )
        if self.db_use_sqlcipher and not self.db_key:
            raise ValueError('db_key must be set when db_use_sqlcipher=true')
        if self.db_use_sqlcipher and not db_key_format_ok(self.db_key):
            raise ValueError(DB_KEY_FORMAT_MESSAGE)
        if self.recent_log_lines_default > self.recent_log_lines_max:
            raise ValueError('recent_log_lines_default must not exceed recent_log_lines_max')
        # Sprint U-59 (2026-06-01): Bearer-Token-TTL hard cap in production.
        # 24h Maximum = ein Arbeitstag, danach Re-Login. Verhindert dass
        # versehentlich JAHRE-Tokens generiert werden (Token-Diebstahl-
        # Window-Mitigation). Dev/test bleiben frei (z.B. fuer Long-running
        # Integration-Tests).
        if production and self.access_token_expire_minutes > 1440:
            raise ValueError(
                f'access_token_expire_minutes={self.access_token_expire_minutes} '
                f'exceeds 1440 (24h) in production. Reduziere TTL um '
                f'Token-Diebstahl-Window zu begrenzen.'
            )
        # RECOV-002 (Codex-Audit 2026-08-27): smtp_use_tls war frei
        # abschaltbar; services/mailer.py sendet bei False Login und
        # Reset-/Invite-Mail (inkl. SMTP-Passwort) unverschluesselt. Der
        # vollstaendige Fixvertrag (expliziter starttls/smtps-Transportmodus,
        # fail-closed bei Zustellfehler statt nur Warnung) ist ein
        # groesseres, separates Vorhaben -- dieser Fix schliesst nur die
        # konkret nachgewiesene Klartext-SMTP-in-Produktion-Luecke.
        if hardened and self.smtp_enabled and not self.smtp_use_tls:
            raise ValueError(
                'smtp_use_tls must be true in staging/production when smtp_enabled=true '
                '(plaintext SMTP would send reset/invite bearer tokens and the SMTP '
                'password unencrypted)'
            )
        # H-224 (Sicherheits-Vollaudit): Ursprung "null" haben auch sandboxed
        # iframes beliebiger Webseiten. In Produktion (inkl. gepackter EXE) nur
        # zusammen mit dem Startgeheimnis der Desktop-App (desktop_launch_token).
        if production:
            null_allowed = 'null' in [str(o).strip() for o in self.cors_origins] or bool(
                self.cors_allow_origin_regex and re.fullmatch(self.cors_allow_origin_regex, 'null')
            )
            if null_allowed and not (self.desktop_launch_token or '').strip():
                raise ValueError(
                    'Ursprung "null" (CORS) ist in production nur mit desktop_launch_token '
                    'erlaubt (Desktop-App setzt es je Start); im Server-Betrieb '
                    'CORS_ALLOW_ORIGIN_REGEX leer setzen und konkrete Origins nennen.'
                )
        # H-224 (DSG-Vollaudit, Art. 8 / DSV Art. 3): im Server-Betrieb laufen
        # Namen, Geburtsdaten, Ausweis- und Steuernummern ueber die Verbindung
        # zur Datenbank. Ausserhalb des eigenen Rechners nur verschluesselt.
        if production:
            db_tls_problem = _postgres_tls_problem(self.database_url)
            if db_tls_problem:
                raise ValueError(db_tls_problem)
        return self


_ALEMBIC_REVISION_RE = re.compile(r"[0-9a-f]{12}")
_KEK_VERSION_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")


def parse_local_keyring(raw: str | None) -> dict[str, bytes]:
    """H-226 B2: Software-Schluesselbund ``{"<version>": "<base64 32 Byte>"}``.
    ValueError ohne Schluesselmaterial in der Meldung."""
    try:
        data = json.loads(str(raw or ""))
    except ValueError as exc:
        raise ValueError("kek_local_keyring ist kein JSON-Objekt.") from exc
    if not isinstance(data, dict) or not data:
        raise ValueError("kek_local_keyring braucht mindestens eine Schluesselversion.")
    keyring: dict[str, bytes] = {}
    for version, encoded in data.items():
        if not isinstance(version, str) or not _KEK_VERSION_RE.fullmatch(version):
            raise ValueError("kek_local_keyring: ungueltige Schluesselversion.")
        try:
            key = base64.b64decode(str(encoded), validate=True)
        except (ValueError, TypeError) as exc:
            raise ValueError(f"kek_local_keyring: Version {version} ist kein Base64.") from exc
        if len(key) != 32:
            raise ValueError(f"kek_local_keyring: Version {version} braucht 32 Byte.")
        keyring[version] = key
    return keyring


def _pkcs11_problem(cfg: "Settings") -> str | None:
    """H-226 B2b: Pflichtangaben des HSM-Providers (ohne Werte in der Meldung)."""
    missing = [name for name in ("kek_pkcs11_library", "kek_pkcs11_token_label", "kek_pkcs11_pin",
                                 "kek_pkcs11_key_label_prefix", "kek_current_version",
                                 "kek_pkcs11_token_serial", "kek_pkcs11_library_sha256")
               if not str(getattr(cfg, name, "") or "").strip()]
    if missing:
        return f"KEK_PKCS11_CONFIG_INVALID: fehlende Angaben {', '.join(missing)}."
    if not _KEK_VERSION_RE.fullmatch(cfg.kek_current_version):
        return "KEK_PKCS11_CONFIG_INVALID: kek_current_version ist ungueltig."
    if not re.fullmatch(r"[0-9a-fA-F]{64}", cfg.kek_pkcs11_library_sha256.strip()):
        return "KEK_PKCS11_CONFIG_INVALID: kek_pkcs11_library_sha256 ist kein SHA-256."
    if not Path(cfg.kek_pkcs11_library).is_file():
        return "KEK_PROVIDER_UNAVAILABLE: Die PKCS#11-Bibliothek ist nicht vorhanden."
    if not Path(cfg.kek_pkcs11_library).is_absolute():
        return "KEK_PKCS11_CONFIG_INVALID: kek_pkcs11_library braucht einen absoluten Pfad."
    return None


def _kek_problem(cfg: "Settings") -> str | None:
    """H-226 B2: Pflichten des Schluesselproviders (Codes aus dem Register bzw. Katalog)."""
    kind = cfg.kek_provider
    if not kind:
        if cfg.server_profile:
            return ("KEK_PROVIDER_UNDECIDED: Das Serverprofil verlangt einen Schluesselprovider "
                    "(kek_provider, Institutsentscheid kms.provider_type).")
        return None
    if kind == "pkcs11":
        return _pkcs11_problem(cfg)
    if kind != "local":
        return (f"KEK_PROVIDER_UNAVAILABLE: Schluesselprovider {kind!r} ist in diesem Release nicht "
                "enthalten; der Start wird verweigert.")
    if cfg.production_mode:
        return ("KEK_PROVIDER_NOT_APPROVED: Der Software-Schluesselbund ist exportierbar und in "
                "Produktion nicht zugelassen.")
    try:
        keyring = parse_local_keyring(cfg.kek_local_keyring)
    except ValueError as exc:
        return f"KEK_LOCAL_KEYRING_INVALID: {exc}"
    if cfg.kek_current_version not in keyring:
        return "KEK_LOCAL_KEYRING_INVALID: kek_current_version fehlt im Schluesselbund."
    return None




_MACHINE_JWK_PRIVATE_MEMBERS = frozenset({"d", "p", "q", "dp", "dq", "qi", "oth", "k"})
# FAPI-2.0-taugliche asymmetrische Verfahren; Schluesseltyp bestimmt das Verfahren.
MACHINE_TOKEN_ALGORITHMS = ("ES256", "PS256", "EdDSA")


def machine_jwk_algorithm(jwk: dict) -> str | None:
    """Einzig zulaessiges Verfahren je oeffentlichem Schluessel (sonst None)."""
    kty, crv = jwk.get("kty"), jwk.get("crv")
    if kty == "EC" and crv == "P-256":
        return "ES256"
    if kty == "RSA":
        return "PS256"
    if kty == "OKP" and crv == "Ed25519":
        return "EdDSA"
    return None


def parse_machine_jwks(raw: str | None) -> dict[str, dict]:
    """H-226 B4a: oeffentliche Signaturschluessel des Autorisierungsservers.

    ``{"keys": [...]}``; je Schluessel eindeutige ``kid``, nur EC P-256, RSA
    (>= 2048 Bit) oder Ed25519, keine privaten Anteile, ``use``/``alg`` falls
    angegeben passend. Wirft ValueError ohne Schluesselinhalt in der Meldung."""
    try:
        data = json.loads(raw or "")
    except ValueError as exc:
        raise ValueError("machine_token_jwks ist kein JSON.") from exc
    keys = data.get("keys") if isinstance(data, dict) else None
    if not isinstance(keys, list) or not keys:
        raise ValueError("machine_token_jwks braucht mindestens einen Schluessel.")
    out: dict[str, dict] = {}
    for jwk in keys:
        if not isinstance(jwk, dict) or not isinstance(jwk.get("kid"), str) or not jwk["kid"].strip():
            raise ValueError("machine_token_jwks: jeder Schluessel braucht eine kid.")
        kid = jwk["kid"]
        if kid in out:
            raise ValueError(f"machine_token_jwks: kid {kid!r} doppelt.")
        if _MACHINE_JWK_PRIVATE_MEMBERS & set(jwk):
            raise ValueError(f"machine_token_jwks: {kid!r} enthaelt private oder symmetrische Anteile.")
        alg = machine_jwk_algorithm(jwk)
        if alg is None:
            raise ValueError(f"machine_token_jwks: {kid!r} hat keinen zugelassenen Schluesseltyp.")
        if jwk.get("use") not in (None, "sig") or jwk.get("alg") not in (None, alg):
            raise ValueError(f"machine_token_jwks: {kid!r} ist nicht fuer {alg}-Signaturen bestimmt.")
        if alg == "PS256":
            try:
                modulus = base64.urlsafe_b64decode(str(jwk.get("n", "")) + "==")
            except ValueError as exc:
                raise ValueError(f"machine_token_jwks: {kid!r} ist kein gueltiger RSA-Schluessel.") from exc
            if int.from_bytes(modulus, "big").bit_length() < 2048:
                raise ValueError(f"machine_token_jwks: {kid!r} ist kuerzer als 2048 Bit.")
        out[kid] = dict(jwk)
    return out


OIDC_ASSIGNABLE_ROLES = frozenset({"admin", "advisor", "readonly", "portfolio_management", "compliance_reviewer"})


def parse_oidc_group_role_map(raw: str | None) -> dict[str, str]:
    """H-226 B3a: Gruppen-ID -> Ares-Rolle; nur Personal-Rollen ohne super_admin."""
    try:
        data = json.loads(raw or "")
    except ValueError as exc:
        raise ValueError("oidc_group_role_map ist kein JSON.") from exc
    if not isinstance(data, dict) or not data:
        raise ValueError("oidc_group_role_map braucht mindestens eine Zuordnung.")
    for group, role in data.items():
        if not isinstance(group, str) or not group.strip() or role not in OIDC_ASSIGNABLE_ROLES:
            raise ValueError("oidc_group_role_map: nur Personal-Rollen (ohne super_admin) zulaessig.")
    return dict(data)


def parse_oidc_accepted_acr(raw: str | None) -> frozenset[str]:
    return frozenset(part.strip() for part in str(raw or "").split(",") if part.strip())


def _oidc_problem(cfg: "Settings") -> str | None:
    """H-226 B3a: Pflichten des Unternehmens-Logins (Codes aus dem Register)."""
    if not cfg.oidc_enabled:
        return None
    if not cfg.server_profile:
        return "OIDC_REQUIRES_SERVER_PROFILE: Das Unternehmens-Login gibt es nur im Serverprofil."
    missing = [name for name in ("oidc_issuer", "oidc_client_id", "oidc_authorization_endpoint",
                                 "oidc_token_endpoint", "oidc_client_private_key", "oidc_client_key_id",
                                 "oidc_tenant_id", "oidc_group_claim", "public_base_url")
               if not str(getattr(cfg, name, "") or "").strip()]
    if missing or cfg.oidc_clock_skew_seconds is None or cfg.oidc_clock_skew_seconds < 0:
        return f"OIDC_TRUST_UNCONFIGURED: fehlende Angaben {', '.join(missing) or 'oidc_clock_skew_seconds'}."
    for name in ("oidc_issuer", "oidc_authorization_endpoint", "oidc_token_endpoint", "public_base_url"):
        if not str(getattr(cfg, name)).lower().startswith("https://"):
            return f"OIDC_TRUST_UNCONFIGURED: {name} muss https:// verwenden."
    try:
        parse_machine_jwks(cfg.oidc_jwks)
        parse_oidc_group_role_map(cfg.oidc_group_role_map)
    except ValueError as exc:
        return f"OIDC_TRUST_UNCONFIGURED: {str(exc).replace('machine_token_jwks', 'oidc_jwks')}"
    if not parse_oidc_accepted_acr(cfg.oidc_accepted_acr):
        return ("EXTERNAL_MFA_ASSURANCE_INSUFFICIENT: oidc_accepted_acr (idp.mfa_assurance) nennt die "
                "Authentisierungskontexte, die die lokale TOTP-Pflicht ersetzen.")
    if not cfg.oidc_local_login:
        return ("EMERGENCY_ACCOUNT_POLICY_MISSING: oidc_local_login (disabled oder super_admin_only) ist ein "
                "Institutswert (idp.emergency_accounts).")
    if not str(cfg.oidc_post_login_path).startswith("/") or str(cfg.oidc_post_login_path).startswith("//"):
        return "OIDC_TRUST_UNCONFIGURED: oidc_post_login_path muss ein Pfad dieser Installation sein."
    # K-29: der Leerlauf der Ares-Sitzung ist mit Unternehmens-Login ein Institutswert
    # (idp.session_policy) -- der Desktop-Standard (30 Minuten) gilt hier nie stillschweigend.
    fields_set = getattr(cfg, "model_fields_set", None)
    if (fields_set is not None and "session_idle_minutes" not in fields_set) or int(cfg.session_idle_minutes or 0) < 1:
        return ("SESSION_POLICY_MISSING: session_idle_minutes (>= 1, Leerlauf der Ares-Sitzung) muss mit "
                "Unternehmens-Login ausdruecklich gesetzt sein (idp.session_policy).")
    return None


def _scim_problem(cfg: "Settings") -> str | None:
    """H-226 B3b: SCIM nur mit Maschinenzugang und Unternehmens-Login."""
    if not cfg.scim_enabled:
        return None
    if not (cfg.machine_access and cfg.oidc_enabled):
        return ("SCIM_REQUIRES_IDENTITY_STACK: SCIM verlangt machine_access (Aufrufer) und oidc_enabled "
                "(Verknuepfung ueber Issuer und Subject).")
    if cfg.scim_max_deactivations_per_hour is None or cfg.scim_max_deactivations_per_hour < 1:
        return ("SCIM_BULK_POLICY_MISSING: scim_max_deactivations_per_hour (>= 1) ist ein Institutswert "
                "(idp.scim_bulk_change_policy).")
    return None


_EVENT_HOST_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")


def parse_event_allowlist(raw: str | None) -> tuple[str, ...]:
    return tuple(sorted({part.strip().lower().rstrip(".") for part in str(raw or "").split(",") if part.strip()}))


def parse_event_retry_schedule(raw: str | None) -> tuple[int, ...]:
    try:
        return tuple(int(part.strip()) for part in str(raw or "").split(",") if part.strip())
    except ValueError:
        return ()


def _events_problem(cfg: "Settings") -> str | None:
    """H-226 B7: Ereigniszustellung nur mit allen Institutswerten (fail-closed)."""
    if not cfg.events_enabled:
        return None
    if not cfg.server_profile:
        return "EVENTS_SERVER_PROFILE_REQUIRED: events_enabled gilt nur im Serverprofil."
    if cfg.events_signature_mode != "ed25519":
        return ("WEBHOOK_SIGNATURE_MODE_UNAPPROVED: events_signature_mode=ed25519 (asymmetrisch); "
                "bilaterales HMAC ist nicht freigegeben (events.signature_mode).")
    if not cfg.events_signing_key.strip() or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", cfg.events_signing_kid or ""):
        return "WEBHOOK_SIGNATURE_MODE_UNAPPROVED: events_signing_key und events_signing_kid sind Pflicht."
    hosts = parse_event_allowlist(cfg.events_target_allowlist)
    if not hosts or any(not _EVENT_HOST_RE.match(host) for host in hosts):
        return ("WEBHOOK_TARGET_NOT_ALLOWED: events_target_allowlist (Hostnamen, keine IP-Adressen) ist Pflicht "
                "(events.target_allowlist).")
    schedule = parse_event_retry_schedule(cfg.events_retry_schedule_seconds)
    if (not schedule or any(s < 1 for s in schedule) or not cfg.events_disable_after_failures
            or cfg.events_disable_after_failures < 1 or not cfg.events_delivery_timeout_seconds
            or not 1 <= cfg.events_delivery_timeout_seconds <= 60):
        return ("WEBHOOK_DELIVERY_POLICY_MISSING: events_retry_schedule_seconds, events_disable_after_failures "
                "und events_delivery_timeout_seconds (1-60) sind Institutswerte (events.delivery_policy).")
    if not cfg.events_replay_tolerance_seconds or cfg.events_replay_tolerance_seconds < 1:
        return "WEBHOOK_REPLAY_POLICY_MISSING: events_replay_tolerance_seconds ist Pflicht (events.replay_policy)."
    return None


def _siem_export_problem(cfg: "Settings") -> str | None:
    """H-226 B9: SIEM-Export nur mit gepruefter Zielidentitaet (fail-closed)."""
    if not cfg.siem_export_enabled:
        return None
    if not cfg.server_profile:
        return "SIEM_EXPORT_REQUIRES_SERVER_PROFILE: siem_export_enabled gilt nur im Serverprofil."
    from urllib.parse import urlsplit

    try:
        target = urlsplit(cfg.siem_otlp_url)
        valid = (target.scheme == "https" and bool(target.hostname) and target.port != 0 and not target.username
                 and not target.password and not target.query and not target.fragment)
    except ValueError:
        valid = False
    files = (cfg.siem_ca_file, cfg.siem_client_cert_file, cfg.siem_client_key_file)
    if not valid or not all(str(f or "").strip() for f in files):
        return ("SIEM_TARGET_UNCONFIGURED: siem_otlp_url (https, ohne Zugangsdaten), siem_ca_file, "
                "siem_client_cert_file und siem_client_key_file sind Pflicht (telemetry.siem_target).")
    if not cfg.siem_export_timeout_seconds or not 1 <= cfg.siem_export_timeout_seconds <= 60:
        return "SIEM_TARGET_UNCONFIGURED: siem_export_timeout_seconds (1-60) ist Pflicht (telemetry.siem_target)."
    if not cfg.siem_export_gate:
        return "TELEMETRY_GATE_UNDECIDED: siem_export_gate ist ein Entscheid des Instituts (telemetry.export_gate)."
    if cfg.siem_export_gate != "continue":
        return ("TELEMETRY_GATE_NOT_SUPPORTED: In diesem Release ist nur siem_export_gate=continue enthalten "
                "(ein Ausfall des Ziels sperrt das Fachgeschaeft nicht).")
    return None


def _machine_access_problem(cfg: "Settings") -> str | None:
    """H-226 B4a: Pflichten der Maschinenzugaenge (Codes aus Register bzw. Katalog)."""
    if not cfg.machine_access:
        return None
    if not cfg.server_profile:
        return ("MACHINE_ACCESS_REQUIRES_SERVER_PROFILE: Maschinenzugaenge gibt es nur im "
                "Serverprofil (ADR-016 E16).")
    if cfg.machine_token_max_lifetime_seconds is None or cfg.machine_clock_skew_seconds is None:
        return ("MACHINE_TOKEN_POLICY_MISSING: machine_token_max_lifetime_seconds und "
                "machine_clock_skew_seconds sind Institutswerte (machine.token_policy).")
    if cfg.machine_token_max_lifetime_seconds < 1 or cfg.machine_clock_skew_seconds < 0:
        return "MACHINE_TOKEN_POLICY_MISSING: Laufzeit >= 1 und Uhrentoleranz >= 0 Sekunden."
    limits = (cfg.machine_rate_limit_client_route_per_minute, cfg.machine_rate_limit_tenant_per_minute)
    if any(value is None for value in limits) or any(value < 1 for value in limits):
        return ("RATE_LIMIT_POLICY_MISSING: machine_rate_limit_client_route_per_minute und "
                "machine_rate_limit_tenant_per_minute (>= 1) sind Institutswerte (machine.rate_limits).")
    if not cfg.machine_sender_constraint:
        return ("SENDER_CONSTRAINT_PROFILE_MISSING: machine_sender_constraint ist ein Institutswert "
                "(machine.sender_constraint_profile).")
    if cfg.machine_sender_constraint != "dpop":
        return ("MACHINE_SENDER_PROFILE_NOT_SUPPORTED: In diesem Release ist nur die Senderbindung "
                "per DPoP (RFC 9449) enthalten.")
    missing = [name for name in ("machine_token_issuer", "machine_token_audience", "public_base_url")
               if not str(getattr(cfg, name, "") or "").strip()]
    if missing:
        return f"MACHINE_ISSUER_CONFIG_INVALID: fehlende Angaben {', '.join(missing)}."
    if not str(cfg.public_base_url).lower().startswith("https://"):
        return "MACHINE_ISSUER_CONFIG_INVALID: public_base_url muss https:// verwenden."
    try:
        parse_machine_jwks(cfg.machine_token_jwks)
    except ValueError as exc:
        return f"MACHINE_ISSUER_CONFIG_INVALID: {exc}"
    return None


def parse_schema_compatible_revisions(raw: str | None) -> frozenset[str]:
    """H-226 B1: freigegebene Zusatz-Revisionen; leere Eintraege zaehlen nicht."""
    return frozenset(part.strip() for part in str(raw or "").split(",") if part.strip())


_DB_ROLE_RE = re.compile(r"[a-z][a-z0-9_]{0,62}")


def _csp_script_src_strict(policy: str) -> bool:
    """H-226 B3c: wie core.middleware.csp_script_src_is_strict (ohne Import-Kante)."""
    directives = {part.strip().split(" ", 1)[0]: part.strip() for part in policy.split(";") if part.strip()}
    script = directives.get("script-src") or directives.get("default-src") or ""
    return bool(script) and "'unsafe-inline'" not in script and "'unsafe-eval'" not in script


def _erasure_journal_problem(cfg: "Settings") -> str | None:
    """C-H272-02: Signatur-Schluessel und getrennter Kopf des Loeschjournals."""
    import binascii

    try:
        key = base64.b64decode(str(cfg.erasure_journal_key or "").strip(), validate=True)
    except (binascii.Error, ValueError):
        key = b""
    if len(key) < 32:
        return ("ERASURE_JOURNAL_KEY_MISSING: erasure_journal_key (Base64, mindestens 32 Byte, getrennt von "
                "Datenbank und Sicherungen) ist im Serverprofil Pflicht.")
    head = str(cfg.erasure_journal_head_dir or "").strip()
    if not head:
        return ("ERASURE_JOURNAL_HEAD_MISSING: erasure_journal_head_dir (Kopf des Loeschjournals, getrennt vom "
                "Journal, WORM-geeignet) ist im Serverprofil Pflicht.")
    if Path(head).expanduser().resolve() == Path(str(cfg.erasure_journal_dir)).expanduser().resolve():
        return "ERASURE_JOURNAL_HEAD_MISSING: Der Journal-Kopf muss getrennt vom Journal liegen."
    return None


def _server_profile_problem(cfg: "Settings") -> str | None:
    """H-226 B1 (ADR-016 E1/E2/E14): Pflichten des Serverprofils.

    Jeder Grund traegt den Sperrcode aus ``config/bank_operating_values.json``
    bzw. ADR-016. Werte werden nie ergaenzt oder geraten."""
    if not cfg.server_profile:
        if cfg.process_role != "all":
            return ("SERVER_PROFILE_REQUIRED: process_role web/worker/migrator gilt nur mit "
                    "server_profile=true.")
        return None
    if not str(cfg.database_url or "").lower().startswith("postgresql"):
        return "SERVER_DATABASE_NOT_POSTGRES: Das Serverprofil verlangt PostgreSQL (database_url)."
    if cfg.process_role == "all":
        return ("SERVER_PROCESS_ROLE_REQUIRED: Im Serverprofil process_role=web, worker oder "
                "migrator setzen; ein Prozess erfuellt nie alle Aufgaben.")
    if "deployment_mode" not in cfg.model_fields_set:
        return ("BANK_TOPOLOGY_UNDECIDED: deployment_mode (single_company oder multi_tenant) "
                "muss im Serverprofil ausdruecklich gesetzt sein.")
    if cfg.db_pool_size is None or cfg.db_max_overflow is None:
        return "DB_POOL_POLICY_MISSING: db_pool_size und db_max_overflow sind Betriebswerte des Instituts."
    if cfg.db_pool_size < 1 or cfg.db_max_overflow < 0:
        return "DB_POOL_POLICY_MISSING: db_pool_size >= 1 und db_max_overflow >= 0."
    timeouts = (cfg.db_connect_timeout_seconds, cfg.db_statement_timeout_ms,
                cfg.db_lock_timeout_ms, cfg.db_idle_in_transaction_timeout_ms)
    if any(value is None for value in timeouts):
        return ("DB_TIMEOUT_POLICY_MISSING: db_connect_timeout_seconds, db_statement_timeout_ms, "
                "db_lock_timeout_ms und db_idle_in_transaction_timeout_ms sind Betriebswerte des Instituts.")
    if any(value < 1 for value in timeouts):
        return "DB_TIMEOUT_POLICY_MISSING: Timeouts muessen >= 1 sein (0 hiesse unbegrenzt)."
    bad = sorted(r for r in parse_schema_compatible_revisions(cfg.schema_compatible_revisions)
                 if not _ALEMBIC_REVISION_RE.fullmatch(r))
    if bad:
        return "SCHEMA_COMPATIBILITY_INVALID: schema_compatible_revisions enthaelt ungueltige Revisionen."
    if not str(cfg.erasure_journal_dir or "").strip():
        return ("ERASURE_JOURNAL_MISSING: erasure_journal_dir (persistentes Verzeichnis ausserhalb der Datenbank "
                "und ihrer Sicherungen) ist im Serverprofil Pflicht (AC-68).")
    journal_problem = _erasure_journal_problem(cfg)
    if journal_problem:
        return journal_problem
    if not cfg.csp_enabled or (str(cfg.csp_policy or "").strip()
                               and not _csp_script_src_strict(str(cfg.csp_policy))):
        return ("SECURITY_HEADERS_WEAKENED: Im Serverprofil ist die Content-Security-Policy Pflicht; script-src "
                "ohne 'unsafe-inline'/'unsafe-eval' (AC-37).")
    if not cfg.db_rls_trust_role or not _DB_ROLE_RE.fullmatch(cfg.db_rls_trust_role):
        return ("RLS_TRUST_ROLE_MISSING: db_rls_trust_role (Vertrauensrolle <p>_runtime der Rollenmatrix, "
                "[a-z][a-z0-9_]*) ist im Serverprofil Pflicht (AC-65).")
    return None


_LOCAL_DB_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", ""})
# C-H225-04: nur verify-full prueft CA UND Hostnamen des Servers. require/verify-ca
# verschluesseln, schliessen aber einen Gegenserver mit fremdem Zertifikat nicht aus.
_TLS_SSLMODES = frozenset({"verify-full"})


def _postgres_tls_problem(database_url: str | None) -> str | None:
    """H-224/C-H225-04: PostgreSQL ausserhalb des eigenen Rechners nur mit TLS
    UND Server-Identitaetspruefung (``sslmode=verify-full``; CA ueber
    ``sslrootcert`` bzw. libpq-Standardablage -- fehlt sie, verweigert libpq die
    Verbindung). ``disable/allow/prefer/require/verify-ca`` -> Start scheitert.
    Lokal/Unix-Socket: keine Pflicht."""
    raw = str(database_url or "")
    if not raw.lower().startswith("postgresql"):
        return None
    from urllib.parse import parse_qs, urlsplit

    try:
        parts = urlsplit(raw)
        host = (parts.hostname or "").lower()
        query = {k.lower(): v for k, v in parse_qs(parts.query).items()}
    except ValueError:
        return "database_url ist nicht lesbar."
    if host in _LOCAL_DB_HOSTS or host.startswith("/") or "host" in query and str(query["host"][0]).startswith("/"):
        return None
    sslmode = str((query.get("sslmode") or [""])[0]).lower()
    if sslmode not in _TLS_SSLMODES:
        return (
            "DB_TLS_IDENTITY_REQUIRED: PostgreSQL ausserhalb dieses Rechners nur verschluesselt "
            "und mit Pruefung der Serveridentitaet: database_url braucht sslmode=verify-full "
            "(vertrauenswuerdige CA ueber sslrootcert)."
        )
    return None


settings = Settings()
# C-COMP-02: synthetische Produktnachweise (Test/Demo) zaehlen nie in der
# Produktivinstallation (app_env=production oder gepackte EXE).
configure_synthetic_evidence(lambda: not settings.production_mode)


# --- H-294: Kundenfreigabe historische Simulation (zentraler Gate) -----------
# Eine Stelle fuer alle Kundenkanaele: Backtest-PDF und -API (409), Depotcheck-
# und Beratungs-PDF, Reporting-App (Berichtsdaten). Geschlossen wird der
# historische Inhalt ausgelassen und durch ``BACKTEST_WITHHELD_NOTE`` ersetzt;
# Monte-Carlo-Prognose und modellbasierte Risikokennzahlen sind nicht betroffen.
BACKTEST_NOT_RELEASED_MESSAGE = (
    "Historische Simulation und Vergleichsindex sind noch nicht für "
    "Kundendokumente freigegeben."
)
BACKTEST_WITHHELD_NOTE = "Historische Simulation: nicht verfügbar (Freigabe ausstehend)"


def backtest_customer_release() -> bool:
    """True nur bei ausdruecklicher Owner-Freigabe (``backtest_customer_release``
    ist genau ``True``); jeder andere Wert gilt als gesperrt."""
    return getattr(settings, "backtest_customer_release", False) is True


def require_backtest_customer_release() -> None:
    """Wirft ``DomainError(BACKTEST_NOT_RELEASED)`` (HTTP 409), solange gesperrt."""
    if not backtest_customer_release():
        raise DomainError(ReasonCode.BACKTEST_NOT_RELEASED, BACKTEST_NOT_RELEASED_MESSAGE)


def backtest_withheld(**empty: Any) -> dict[str, Any]:
    """Platzhalter eines gesperrten Abschnitts: keine Zahl, nur der Hinweis.
    ``empty`` liefert die leeren Schluessel, die das Abschnittsschema verlangt."""
    return {
        "data_pending": True,
        "release_withheld": True,
        "reason_code": ReasonCode.BACKTEST_NOT_RELEASED.value,
        "note": BACKTEST_WITHHELD_NOTE,
        **empty,
    }


# --- RunContext (K-3, Phase 2 Modularisierung) ---------------------------------
# "Ein Lauf kennt seine Mathematik": die Werte, die ein Engine-Lauf bisher
# verstreut und zu beliebigen Zeitpunkten aus ``settings`` bzw. dem Mandat las,
# werden EINMAL zu Beginn des Laufs eingefroren und durch den Lauf gereicht.
# Eine Settings-Aenderung waehrend des Laufs wirkt fuer die migrierten Leser
# nicht mehr. Liegt hier und nicht in einem eigenen Modul: Erzeuger und
# Konsumenten importieren config ohnehin (Architektur-Ratsche fan_out), und
# der Typ selbst importiert nichts Internes -- die aufgeloeste Jurisdiktion
# (``jurisdictions.resolve.resolve_pack``) wird vom Erzeuger uebergeben.
class RunContextMandateMismatch(ValueError):
    """Ein RunContext wurde fuer ein anderes Mandat gebildet als den Lauf."""


@dataclass(frozen=True, slots=True)
class RunContext:
    """Eingefrorener Kontext genau eines Engine-Laufs fuer genau ein Mandat.

    - ``mandate_id``: ``mandate.id`` des Mandats, aus dem der Kontext gebildet
      wurde. Leser, die einen uebergebenen Kontext nutzen, pruefen ihn mit
      ``ensure_bound_to(mandate)`` (Abweichung = ``RunContextMandateMismatch``).
    - ``jurisdiction``: der aufgeloeste Code ``resolve_pack(mandate).code`` --
      exakt der Wert der heutigen Formel ``mandate.jurisdiction or "CH"``
      (ohne Normalisierung), eingefroren zum Laufbeginn.
    - ``jurisdiction_source``: Herkunft laut ``ResolvedPack.source``.
    - ``resolved_pack``: das ``ResolvedPack`` selbst (fuer Pack-Version/-Hash
      in spaeteren Schritten, z.B. Evidence), unveraendert durchgereicht.
    - ``optimizer_mode``: ``settings.optimizer_mode`` zum Laufbeginn.
    - ``bound_mandate``: das Mandatsobjekt, aus dem der Kontext gebildet wurde
      (nur fuer die Bindungspruefung ungespeicherter Mandate ohne ``id``;
      nicht Teil von Vergleich/Repr).

    Grenzen der Identitaetsbindung bei ``mandate_id=None``:

    - N-843-2: Die Bindung haengt an der Objektidentitaet (``is``). Sie
      ueberlebt weder ``pickle``/``copy.deepcopy`` des Kontexts noch ein
      ``db.merge``/Neuladen des Mandats; danach wirft ``ensure_bound_to``
      ``RunContextMandateMismatch`` (fail-closed, nie eine falsche Bindung).
      ``copy.copy`` und ``dataclasses.replace`` behalten das Objekt.
    - N-843-3: Der Kontext haelt das Mandatsobjekt fuer seine ganze
      Lebensdauer fest. Heute ist er lauf- bzw. requestlokal. Wer ihn
      kuenftig cached, serialisiert oder in Evidence schreibt, muss
      ``bound_mandate`` ausschliessen (es ist kein Fachwert des Laufs).
    """

    mandate_id: Any
    jurisdiction: Any
    jurisdiction_source: str
    resolved_pack: Any
    optimizer_mode: str
    bound_mandate: Any = field(default=None, compare=False, repr=False)

    @classmethod
    def capture(
        cls, resolved_pack: Any, source: Any = None, *, mandate_id: Any, mandate: Any = None,
    ) -> "RunContext":
        """Friert ``resolved_pack`` und die Lauf-Settings fuer ``mandate_id`` ein.

        ``source`` ist das Settings-Objekt, aus dem gelesen wird (Default:
        ``config.settings``); der Erzeuger uebergibt das Objekt, das er bisher
        selbst gelesen haette, damit Monkeypatches identisch wirken.
        ``mandate_id`` ist Pflicht (``None`` nur fuer Mandate ohne ``id``).
        ``mandate`` (optional) ist das Mandatsobjekt selbst; nur damit gilt
        ein Kontext mit ``mandate_id=None`` als an genau dieses (ungespeicherte)
        Objekt gebunden (siehe ``ensure_bound_to``).
        """
        cfg = settings if source is None else source
        return cls(
            mandate_id=mandate_id,
            jurisdiction=resolved_pack.code,
            jurisdiction_source=str(resolved_pack.source),
            resolved_pack=resolved_pack,
            optimizer_mode=cfg.optimizer_mode,
            bound_mandate=mandate,
        )

    def ensure_bound_to(self, mandate: Any) -> "RunContext":
        """Wirft ``RunContextMandateMismatch``, wenn ``mandate.id`` nicht die
        Mandats-ID dieses Kontexts ist; sonst ``self``.

        Verglichen wird nur die Mandats-ID, nicht die Jurisdiktion: ein Lauf
        behaelt die beim Laufbeginn eingefrorene Jurisdiktion, auch wenn das
        Mandatsobjekt sich waehrend des Laufs aendert.

        Fail-closed bei fehlender ID: ``None == None`` ist KEINE Bindung --
        sonst waeren zwei verschiedene ungespeicherte Mandate (beide
        ``id=None``) als "dasselbe Mandat" durchgegangen. Fehlt die ID auf
        einer Seite, gilt der Kontext nur dann als gebunden, wenn beide IDs
        ``None`` sind UND ``mandate`` exakt das Objekt ist, aus dem der Kontext
        gebildet wurde (``capture(..., mandate=...)``, ``build_run_context``).
        """
        mandate_id = getattr(mandate, "id", None)
        if mandate_id is None or self.mandate_id is None:
            bound = (
                mandate_id is None
                and self.mandate_id is None
                and self.bound_mandate is not None
                and mandate is self.bound_mandate
            )
        else:
            bound = mandate_id == self.mandate_id
        if not bound:
            raise RunContextMandateMismatch(
                f"RunContext gehoert zu Mandat {self.mandate_id!r}, der Lauf zu Mandat "
                f"{mandate_id!r}; ein RunContext gilt nur fuer das Mandat, aus dem er "
                "gebildet wurde."
            )
        return self


# --- HTTP-Identitaet gegenueber externen Diensten -------------------------------
# Ein einziger Ort fuer den User-Agent ausgehender Requests (Marktdaten-Provider,
# Referenzdaten, Alert-Webhook), Format ``Ares/<version>``. Liegt hier und nicht in
# einem eigenen Modul: die Aufrufer importieren config ohnehin (Architektur-Ratsche,
# kein zusaetzlicher Import je Client).
HTTP_PRODUCT_TOKEN = "Ares"


def user_agent() -> str:
    """``Ares/<app_version>`` fuer API-Clients und Webhooks."""
    return f"{HTTP_PRODUCT_TOKEN}/{settings.app_version}"


def browser_compatible_user_agent() -> str:
    """User-Agent fuer HTML-Quellen, die einen Browser-Praefix erwarten.

    Der ``Mozilla/5.0``-Praefix bleibt wie bisher erhalten; nur das
    Produkt-Token in Klammern folgt dem ``Ares/<version>``-Format.
    """
    return f"Mozilla/5.0 ({user_agent()})"


# ---------------------------------------------------------------------------
# Demo-/Staging-Passwoerter (nie im Quellcode). Liegt im Konfigurationsmodul,
# weil nur dieses die Umgebung lesen darf (Architektur-Ratsche env_readers).
# Die Seed-Skripte importieren das erst NACH dem Setzen von DB_PATH, denn der
# Import dieses Moduls instanziiert ``settings`` (inkl. db_path).
# ---------------------------------------------------------------------------
MIN_PASSWORD_LENGTH = 12


def demo_password(env_name: str) -> tuple[str, str]:
    """``(passwort, herkunft)``; herkunft = Variablenname oder ``"zufaellig"``.

    Ein Demo-Passwort kommt entweder aus einer Umgebungsvariable (fuer
    reproduzierbare Kollegen-Tests) oder wird pro Lauf zufaellig erzeugt und
    vom aufrufenden Skript einmal ausgegeben.
    """
    value = os.environ.get(env_name, "").strip()
    if value:
        if len(value) < MIN_PASSWORD_LENGTH:
            raise SystemExit(
                f"{env_name} ist kuerzer als {MIN_PASSWORD_LENGTH} Zeichen -- abgebrochen."
            )
        return value, env_name
    return secrets.token_urlsafe(18), "zufaellig"


# ---------------------------------------------------------------------------
# RB-1: Master-KEK beim Erststart erzeugen und per DPAPI (Benutzer-Scope)
# ablegen. Liegt im Konfigurationsmodul, weil die KEK ein Konfigurationswert
# ist (``settings.tenant_master_kek``, die Quelle fuer services.tenant_crypto)
# und weil ein eigenes Modul den Fan-out von ``main`` oder ``config``
# erhoehen wuerde (Architektur-Ratsche).
#
# Vertrag (gilt auch fuer den Migrator, der die Ziel-KEK hier ablegt):
#   Datei  = KEK_STORE_MAGIC + DPAPI-Blob
#   Blob   = CryptProtectData(KEK als ASCII-Fernet-Key, Entropie
#            KEK_STORE_ENTROPY, Flags CRYPTPROTECT_UI_FORBIDDEN) -- Benutzer-
#            Scope (kein CRYPTPROTECT_LOCAL_MACHINE): nur dasselbe Windows-
#            Konto kann die Datei entschluesseln.
# Invarianten: die KEK wird nie geloggt, eine vorhandene Ablage wird nie
# ueberschrieben oder geloescht, und ohne Ablage wird bei vorhandener
# Datenbank keine neue KEK erzeugt (das wuerde Bestandsdaten unlesbar machen).
# ---------------------------------------------------------------------------
KEK_STORE_MAGIC = b"ARES-KEK-DPAPI/1\n"
KEK_STORE_ENTROPY = b"ares.tenant-master-kek.store.v1"
CRYPTPROTECT_UI_FORBIDDEN = 0x01
CRYPTPROTECT_LOCAL_MACHINE = 0x04

# Vorhandene Datenbank ohne KEK (weder TENANT_MASTER_KEK noch Ablage): hier
# wird nie eine KEK erzeugt, und der Start bricht schon an dieser Stelle mit
# :class:`KekStoreError` ab -- mit dem konkreten Hinweis auf Migrator bzw.
# Ablage aus Sicherung/Treuhand, vor init_db (fail-closed, Runbook P-7).
# Mit False kaeme ``legacy-existing-db`` zurueck; der Start braeche dann erst
# an ``require_tenant_master_kek`` ab, mit der allgemeinen Meldung.
KEK_REQUIRED_FOR_EXISTING_DATA = True


class KekStoreError(RuntimeError):
    """Die Master-KEK laesst sich nicht sicher bereitstellen (Start abbrechen)."""

    startup_reason_code = "TENANT_KEK_UNAVAILABLE"  # S4b, core/startup_status.py


# W4-c / AF-4: Pruefung der Master-KEK ohne Rueckfall auf SECRET_KEY oder einen
# Platzhalter. Sie steht hier und nicht in services.tenant_crypto, damit der
# Start (main.lifespan, vor init_db) sie ohne zusaetzliche Modulkante aufrufen
# kann (Architektur-Ratsche); services.tenant_crypto nutzt dieselbe Pruefung.
MISSING_TENANT_MASTER_KEK_MESSAGE = (
    "TENANT_MASTER_KEK fehlt: Ares startet nicht ohne eigene Master-KEK. "
    "Einen Fernet-Key erzeugen (python -c \"from cryptography.fernet import "
    "Fernet; print(Fernet.generate_key().decode())\") und als "
    "TENANT_MASTER_KEK in der Konfiguration setzen. Die Desktop-App liest ihn "
    "sonst aus der DPAPI-Ablage tenant-master-kek.dpapi im userData-Ordner "
    "(beim Erststart angelegt; bei einer Bestandsinstallation legt der "
    "Migrator sie an)."
)


# KEK-Vertrag v2 (W4-c): Ableitung eines Passphrase-KEK. services.tenant_crypto
# nutzt genau diese Funktion und diese Konstanten (dort als _KEK_KDF_SALT /
# _KEK_KDF_ITERATIONS); sie stehen hier, damit die Startpruefung unten nach
# derselben Ableitung vergleichen kann, ohne eine Modulkante zu tenant_crypto.
TENANT_KEK_KDF_SALT = b"ares.tenant.kek.pbkdf2.v2"
TENANT_KEK_KDF_ITERATIONS = 200_000


@functools.lru_cache(maxsize=8)
def effective_tenant_master_kek(
    raw_bytes: bytes,
    *,
    salt: bytes = TENANT_KEK_KDF_SALT,
    iterations: int = TENANT_KEK_KDF_ITERATIONS,
) -> bytes:
    """Der Fernet-Key, mit dem services.tenant_crypto tatsaechlich arbeitet:
    ein gueltiger Fernet-Key unveraendert, sonst PBKDF2-HMAC-SHA256 (Salt und
    Iterationen des KEK-Vertrags v2), url-safe-Base64 kodiert."""
    from cryptography.fernet import Fernet

    try:
        Fernet(raw_bytes)
        return raw_bytes
    except Exception:  # noqa: BLE001 - kein Fernet-Key -> Passphrase ableiten
        derived = hashlib.pbkdf2_hmac("sha256", raw_bytes, salt, iterations)
        return base64.urlsafe_b64encode(derived)


# N-870-2 (2026-11-05): fruehere Ableitungen der Master-KEK aus dem Platzhalter.
# Aeltere Staende fielen ohne TENANT_MASTER_KEK auf SECRET_KEY zurueck (Default:
# DEFAULT_SECRET_KEY) und leiteten daraus ab -- diese Schluessel sind damit
# oeffentlich rekonstruierbar. Gepinnt ist nur der SHA-256 des 32-Byte-
# Schluesselmaterials, nie der Schluessel oder die alten Ableitungsparameter.
_KNOWN_PUBLIC_KEK_MATERIAL_SHA256 = frozenset({
    # KEK-Vertrag v1: PBKDF2-HMAC-SHA256, 200'000 Iterationen, Salt des
    # Vorgaengervertrags (nur dem Einmal-Migrator bekannt).
    "d215bf22085629300db8efb1693c060d2aed385d8a0759bf0ae21c39e42e8e6f",
    # Vor #355: saltloses SHA-256 des Rohwerts.
    "798128683e1c23740a7892efb65234001c401cab49e91affabd465dadc65e16e",
})


# N-870-4 (2026-11-05): Platzhalter aus Deploy-Vorlagen und schwache
# Passphrasen. Die Vorlagenwerte (``*.example``, Deploy-Doku) leitet
# tests/test_kek_placeholder_derived.py aus den Dateien ab und verlangt fuer
# jeden die Ablehnung; die Liste hier ist nur der bekannte Bestand.
KNOWN_TEMPLATE_KEK_PLACEHOLDERS = frozenset({
    DEFAULT_SECRET_KEY,
    "__BITTE_ERSETZEN__",
})
# Offensichtliche Platzhalter-Formen (Gross/Klein egal). N-870-6/N-870-7: sie
# gelten nur fuer den GANZEN (getrimmten) Wert, nie als Teilstring -- eine
# starke Passphrase, die zufaellig "xxx" oder ein Wort wie "Replacement"
# enthaelt, ist kein Platzhalter (vorher: 0,19 % aller token_urlsafe(48)
# abgelehnt, auch beim Start einer Bestandsinstallation). Gelten nur fuer
# Passphrasen, nicht fuer gueltige Fernet-Keys.
_KEK_PLACEHOLDER_PATTERNS = (
    re.compile(
        r"^(?:change[\W_]*me|replace[\W_]*me|bitte[\W_]*ersetzen|example|placeholder|x{3,})$",
        re.IGNORECASE,
    ),
    re.compile(r"^__.*__$", re.DOTALL),
    re.compile(r"^<.*>$", re.DOTALL),
    re.compile(r"^\$\{.*\}$", re.DOTALL),
    re.compile(r"^%.*%$", re.DOTALL),
    # Nicht ausgewertete Shell-Ausdruecke: dotenv fuehrt nichts aus, der Wert
    # waere woertlich "$(...)" bzw. "${...}" (oeffentlicher Text).
    re.compile(r"^\$[({]"),
)
# Der Erzeugungsbefehl aus MISSING_TENANT_MASTER_KEK_MESSAGE, versehentlich
# statt seiner Ausgabe in die Konfiguration kopiert (N-870-8). Verglichen wird
# der ganze Wert ohne umschliessende Anfuehrungszeichen, Leerraum normalisiert.
_KEK_GENERATOR_COMMAND = (
    'python -c "from cryptography.fernet import Fernet; '
    'print(Fernet.generate_key().decode())"'
)
_KEK_GENERATOR_COMMAND_PREFIXES = ("python -c", "python3 -c", "py -c")


def _normalized_ws(value: str) -> str:
    return " ".join(value.split())


def _looks_like_kek_placeholder(value: str) -> bool:
    """Ganzwert-Pruefung auf Platzhalter-Formen und den kopierten
    Erzeugungsbefehl (nur fuer Passphrasen)."""
    stripped = value.strip()
    if any(p.search(stripped) for p in _KEK_PLACEHOLDER_PATTERNS):
        return True
    unquoted = _normalized_ws(stripped.strip("'\"")).lower()
    if unquoted in {
        _normalized_ws(_KEK_GENERATOR_COMMAND).lower(),
        _normalized_ws(_KEK_GENERATOR_COMMAND.split('"', 1)[1].rstrip('"')).lower(),
    }:
        return True
    return unquoted.startswith(_KEK_GENERATOR_COMMAND_PREFIXES)


# Mindestlaenge wie die bestehende SECRET_KEY-Regel fuer staging/production
# (32 Zeichen); dazu eine einfache Vielfaltsschranke gegen "aaaa...".
MIN_KEK_PASSPHRASE_LENGTH = 32
MIN_KEK_PASSPHRASE_DISTINCT_CHARS = 10
# N-870-6: Eine Bestandsinstallation mit schwacher Passphrase-KEK startet nicht
# (fail-closed); die verpackten DEKs bleiben unveraendert. Der Weg heraus ist
# der Offline-Rewrap auf einen Fernet-Key (scripts/rewrap_tenant_master_kek.py).
WEAK_TENANT_MASTER_KEK_MESSAGE = (
    "TENANT_MASTER_KEK ist als Passphrase zu schwach (mindestens "
    f"{MIN_KEK_PASSPHRASE_LENGTH} Zeichen und "
    f"{MIN_KEK_PASSPHRASE_DISTINCT_CHARS} verschiedene Zeichen). "
    "Besser einen Fernet-Key setzen. Bestandsinstallation: die Daten sind "
    "unveraendert; bei gestopptem Server mit scripts/rewrap_tenant_master_kek.py "
    "auf einen neuen Fernet-Key umverpacken (alte Passphrase als Quelle), "
    "danach den neuen Key als TENANT_MASTER_KEK setzen."
)


def _kek_passphrase_too_weak(value: str) -> bool:
    return (
        len(value) < MIN_KEK_PASSPHRASE_LENGTH
        or len(set(value)) < MIN_KEK_PASSPHRASE_DISTINCT_CHARS
    )


def kek_is_weak_passphrase(raw: "str | bytes") -> bool:
    """N-870-13: True nur fuer eine Passphrase (kein gueltiger Fernet-Key), die
    an der Staerkeregel scheitert -- der einzige Fall, fuer den der
    Offline-Rewrap gedacht ist. Ein Fernet-Key oder eine starke Passphrase
    braucht keinen Rewrap."""
    value = (raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw or "")).strip()
    return bool(value) and not _is_fernet_key(value) and _kek_passphrase_too_weak(value)


def _is_fernet_key(value: str) -> bool:
    return effective_tenant_master_kek(value.encode("utf-8")) == value.encode("utf-8")


def _kek_key_material(value: str) -> bytes:
    """32 Byte Schluesselmaterial nach der tenant_crypto-Ableitung. Vergleicht
    das Material statt der Zeichenkette: urlsafe_b64decode ueberliest fremde
    Zeichen, verschiedene Schreibweisen ergeben sonst denselben Schluessel."""
    return base64.urlsafe_b64decode(effective_tenant_master_kek(value.encode("utf-8")))


def tenant_master_kek_problem(
    raw: "str | bytes | None",
    *,
    secret_key: str = "",
    enforce_passphrase_strength: bool = True,
) -> "str | None":
    """Grund, warum ``raw`` keine zulaessige Master-KEK ist; ``None`` wenn zulaessig.

    ``enforce_passphrase_strength=False`` nur fuer die QUELL-KEK des
    Offline-Rewraps (services.tenant_crypto.rewrap_tenant_deks_to_master_kek):
    eine Bestands-Passphrase, die allein an Laenge/Vielfalt scheitert, darf
    dort einmalig zum Entpacken dienen. Platzhalter, Vorlagenwerte und
    oeffentliche Ableitungen bleiben auch dann abgelehnt.

    Die Meldungen nennen nie den Schluessel selbst."""
    value = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw or "")
    if not value.strip():
        return MISSING_TENANT_MASTER_KEK_MESSAGE
    if value == DEFAULT_SECRET_KEY:
        return (
            "TENANT_MASTER_KEK ist der oeffentliche Platzhalter aus dem Quellcode "
            "und damit kein Geheimnis. Einen eigenen Fernet-Key setzen."
        )
    if secret_key and value == secret_key:
        return (
            "TENANT_MASTER_KEK ist identisch mit SECRET_KEY. Der JWT-Schluessel "
            "darf nicht zugleich die Master-KEK sein; einen eigenen Fernet-Key setzen."
        )
    if value.strip() in KNOWN_TEMPLATE_KEK_PLACEHOLDERS:
        return (
            "TENANT_MASTER_KEK ist ein Platzhalter aus einer Deploy-Vorlage und "
            "damit kein Geheimnis. Einen eigenen Fernet-Key setzen."
        )
    if not _is_fernet_key(value):
        if _looks_like_kek_placeholder(value):
            return (
                "TENANT_MASTER_KEK sieht nach einem Platzhalter aus (Vorlagen-Muster) "
                "und wird nicht als Schluessel akzeptiert. Einen eigenen Fernet-Key setzen."
            )
        if enforce_passphrase_strength and _kek_passphrase_too_weak(value):
            return WEAK_TENANT_MASTER_KEK_MESSAGE
    # SEED-FK-HYGIENE / H-129 Teil C (2026-11-05): auch einen aus dem Platzhalter
    # (bzw. aus SECRET_KEY) ABGELEITETEN Wert ablehnen -- etwa den Fernet-Key,
    # den tenant_crypto aus dem Platzhalter erzeugt. Verglichen wird nach
    # derselben Ableitung, die tenant_crypto nutzt.
    material = _kek_key_material(value)
    if hmac.compare_digest(material, _kek_key_material(DEFAULT_SECRET_KEY)):
        return (
            "TENANT_MASTER_KEK ergibt nach der KEK-Ableitung denselben Schluessel "
            "wie der oeffentliche Platzhalter aus dem Quellcode und ist damit kein "
            "Geheimnis. Einen eigenen Fernet-Key setzen."
        )
    if hashlib.sha256(material).hexdigest() in _KNOWN_PUBLIC_KEK_MATERIAL_SHA256:
        return (
            "TENANT_MASTER_KEK entspricht einer frueheren, oeffentlich "
            "rekonstruierbaren Ableitung des Platzhalters aus dem Quellcode und ist "
            "damit kein Geheimnis. Einen eigenen Fernet-Key setzen."
        )
    if secret_key and hmac.compare_digest(material, _kek_key_material(secret_key)):
        return (
            "TENANT_MASTER_KEK ergibt nach der KEK-Ableitung denselben Schluessel "
            "wie SECRET_KEY. Der JWT-Schluessel darf nicht zugleich die Master-KEK "
            "sein; einen eigenen Fernet-Key setzen."
        )
    return None


def require_tenant_master_kek(cfg: "Settings | None" = None) -> None:
    """Startpruefung (Lifespan, vor init_db): ohne gueltige Master-KEK startet Ares nicht.

    H-226 B2b: Im Serverprofil mit Schluesselprovider sind Mandanten-DEKs ueber
    den Provider verpackt; eine Master-KEK aus der Umgebung ist dann nicht mehr
    Pflicht (nur noch Quelle fuer die einmalige Umverpackung des Altbestands).
    Ist sie gesetzt, muss sie weiterhin gueltig sein."""
    cfg = cfg if cfg is not None else settings
    raw = str(getattr(cfg, "tenant_master_kek", "") or "").strip()
    if not raw and getattr(cfg, "server_profile", False) and getattr(cfg, "kek_provider", ""):
        return
    problem = tenant_master_kek_problem(
        str(getattr(cfg, "tenant_master_kek", "") or "").strip(),
        secret_key=str(getattr(cfg, "secret_key", "") or ""),
    )
    if problem:
        raise KekStoreError(problem)


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_char))]


class WindowsDpapi:
    """CryptProtectData/CryptUnprotectData im Benutzer-Scope (nur Windows)."""

    flags = CRYPTPROTECT_UI_FORBIDDEN

    @staticmethod
    def available() -> bool:
        return sys.platform == "win32"

    def _call(self, name: str, data: bytes, entropy: bytes) -> bytes:
        if not self.available():
            raise KekStoreError(
                "Die DPAPI-Ablage der Master-KEK gibt es nur unter Windows; "
                "TENANT_MASTER_KEK direkt setzen."
            )
        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        func = getattr(crypt32, name)
        func.argtypes = [
            ctypes.POINTER(_DataBlob), ctypes.c_void_p, ctypes.POINTER(_DataBlob),
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(_DataBlob),
        ]
        func.restype = ctypes.c_int
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p
        in_buf = ctypes.create_string_buffer(data, len(data))
        ent_buf = ctypes.create_string_buffer(entropy, len(entropy))
        in_blob = _DataBlob(len(data), ctypes.cast(in_buf, ctypes.POINTER(ctypes.c_char)))
        ent_blob = _DataBlob(len(entropy), ctypes.cast(ent_buf, ctypes.POINTER(ctypes.c_char)))
        out_blob = _DataBlob()
        ok = func(ctypes.byref(in_blob), None, ctypes.byref(ent_blob), None, None,
                  self.flags, ctypes.byref(out_blob))
        if not ok:
            raise KekStoreError(f"DPAPI {name} fehlgeschlagen (Windows-Fehler {ctypes.get_last_error()}).")
        try:
            return ctypes.string_at(out_blob.pbData, out_blob.cbData)
        finally:
            kernel32.LocalFree(ctypes.cast(out_blob.pbData, ctypes.c_void_p))

    def protect(self, data: bytes, entropy: bytes) -> bytes:
        return self._call("CryptProtectData", data, entropy)

    def unprotect(self, blob: bytes, entropy: bytes) -> bytes:
        return self._call("CryptUnprotectData", blob, entropy)


def _is_fernet_key(value: str) -> bool:
    try:
        return len(value) == 44 and len(base64.urlsafe_b64decode(value.encode("ascii"))) == 32
    except (ValueError, UnicodeEncodeError):
        return False


def _existing_database(cfg: "Settings") -> str | None:
    """Ort einer schon vorhandenen Datenbank (gleiche Aufloesung wie ``database``)."""
    url = str(getattr(cfg, "database_url", None) or "").strip()
    if url:
        sqlite_file = _db_location.sqlite_url_file(url)
        if sqlite_file is None:
            # Server-Datenbank (oder :memory:): Bestand nicht pruefbar -> wie vorhanden.
            return "DATABASE_URL"
        db_file = sqlite_file
    else:
        db_file = Path(str(cfg.db_path))
    db_file = db_file.expanduser()
    for candidate in (db_file, db_file.with_name(db_file.name + "-wal")):
        if candidate.exists():
            return str(db_file)
    return None


def _kek_store_exists(path: Path) -> bool:
    """N-867-2: ``exists()`` selbst kann scheitern (z. B. verweigerter Zugriff
    auf den Ordner); auch das endet in :class:`KekStoreError`, ohne Pfad."""
    try:
        return path.exists()
    except OSError as exc:
        raise KekStoreError(
            f"Die KEK-Ablage laesst sich nicht pruefen ({type(exc).__name__}: "
            "fehlende Berechtigung oder E/A-Fehler). Ares startet nicht und "
            "erzeugt KEINE neue KEK. Zugriffsrechte im userData-Ordner pruefen."
        ) from exc


def _read_kek_store(path: Path, protector) -> str:
    """Liest und entschluesselt die KEK-Ablage; jeder Fehler endet in :class:`KekStoreError`.

    C-100-01: auch das Lesen selbst (Verzeichnis statt Datei, verweigerter
    Zugriff, E/A-Fehler) wird in :class:`KekStoreError` umgewandelt, damit der
    Lifespan die vorgesehene CRITICAL-Diagnose ausgibt und vor ``init_db``
    abbricht. Die Ursache bleibt per Exception-Chaining erhalten; die Meldung
    selbst nennt weder Pfad noch Schluesselmaterial, nur die Fehlerklasse.
    """
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise KekStoreError(
            f"Die KEK-Ablage laesst sich nicht lesen ({type(exc).__name__}: "
            "Verzeichnis statt Datei, fehlende Berechtigung oder E/A-Fehler). "
            "Sie wird weder ueberschrieben noch ersetzt; Ares startet nicht und "
            "erzeugt KEINE neue KEK. Datei und Zugriffsrechte im userData-Ordner "
            "pruefen."
        ) from exc
    if not raw.startswith(KEK_STORE_MAGIC):
        raise KekStoreError(
            "Die KEK-Ablage hat ein unbekanntes Format. Sie wird weder "
            "ueberschrieben noch ersetzt; Ares startet nicht."
        )
    try:
        value = protector.unprotect(raw[len(KEK_STORE_MAGIC):], KEK_STORE_ENTROPY).decode("ascii")
    except Exception as exc:  # noqa: BLE001 -- C-100-01: jeder Entschluesselungsfehler ist KekStoreError
        raise KekStoreError(
            "Die KEK-Ablage laesst sich nicht entschluesseln (anderes "
            "Windows-Konto, fremdes Profil oder beschaedigte Datei). Ares startet "
            "nicht und erzeugt KEINE neue KEK, weil vorhandene Daten sonst "
            "unlesbar wuerden. Datei nicht loeschen; aus Sicherung/Treuhand "
            "wiederherstellen."
        ) from exc
    if not _is_fernet_key(value):
        raise KekStoreError("Die KEK-Ablage enthaelt keinen gueltigen Schluessel.")
    return value


def _write_kek_store_exclusive(path: Path, payload: bytes) -> bool:
    """Schreibt die Ablage atomar; ``False``, wenn sie schon existiert (nie ueberschreiben)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.chmod(tmp_name, 0o600)
        except OSError:
            pass
        try:
            os.link(tmp_name, path)  # scheitert, wenn das Ziel existiert
        except FileExistsError:
            return False
        except OSError:
            # Dateisystem ohne Hardlinks: exklusives Anlegen als Rueckfall.
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
            try:
                out = os.open(str(path), flags, 0o600)
            except FileExistsError:
                return False
            with os.fdopen(out, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
        return True
    finally:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass


def ensure_tenant_master_kek(
    cfg: "Settings | None" = None,
    *,
    protector=None,
    require_for_existing_data: bool | None = None,
) -> str:
    """Stellt ``cfg.tenant_master_kek`` vor ``init_db`` bereit; liefert das Ergebnis.

    Ergebnisse (nie mit KEK-Wert): ``disabled`` (keine Ablage konfiguriert),
    ``configured`` (TENANT_MASTER_KEK gesetzt), ``loaded`` (aus der Ablage),
    ``generated`` (Erststart: neu erzeugt, abgelegt und zurueckgelesen).
    Eine Bestandsdatenbank ohne KEK wirft :class:`KekStoreError`, ohne eine
    KEK zu erzeugen (``KEK_REQUIRED_FOR_EXISTING_DATA``); nur mit
    ``require_for_existing_data=False`` kaeme ``legacy-existing-db`` zurueck.
    Jeder unsichere Zustand wirft :class:`KekStoreError`.
    """
    cfg = cfg if cfg is not None else settings
    store_setting = str(getattr(cfg, "tenant_master_kek_file", "") or "").strip()
    if not store_setting:
        return "disabled"
    protector = protector if protector is not None else WindowsDpapi()
    required = KEK_REQUIRED_FOR_EXISTING_DATA if require_for_existing_data is None else require_for_existing_data
    store = Path(store_setting).expanduser()
    explicit = str(getattr(cfg, "tenant_master_kek", "") or "").strip()

    if explicit:
        if _kek_store_exists(store):
            stored = _read_kek_store(store, protector)
            if not hmac.compare_digest(stored.encode("ascii"), explicit.encode("utf-8")):
                raise KekStoreError(
                    f"TENANT_MASTER_KEK widerspricht der KEK-Ablage {store}. Ares "
                    "startet nicht, weil eine falsche KEK Mandantendaten unlesbar "
                    "macht. Eine der beiden Quellen entfernen."
                )
        return "configured"

    if _kek_store_exists(store):
        cfg.tenant_master_kek = _read_kek_store(store, protector)
        return "loaded"

    existing = _existing_database(cfg)
    if existing is not None:
        if required:
            raise KekStoreError(
                f"Die Datenbank {existing} existiert, aber es gibt keine Master-KEK "
                f"(weder TENANT_MASTER_KEK noch Ablage {store}). Ares erzeugt in "
                "diesem Fall keine neue KEK, weil die vorhandenen Daten sonst "
                "unlesbar wuerden. Bestandsdaten mit dem Migrator uebernehmen oder "
                "die KEK-Ablage aus Sicherung/Treuhand zurueckspielen."
            )
        return "legacy-existing-db"

    if not protector.available():
        raise KekStoreError(
            f"Erststart ohne Master-KEK, aber keine DPAPI verfuegbar ({store}). "
            "TENANT_MASTER_KEK direkt setzen."
        )
    new_kek = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii")
    payload = KEK_STORE_MAGIC + protector.protect(new_kek.encode("ascii"), KEK_STORE_ENTROPY)
    if not _write_kek_store_exclusive(store, payload):
        # Paralleler Start war schneller: dessen KEK gilt, unsere wird verworfen.
        cfg.tenant_master_kek = _read_kek_store(store, protector)
        return "loaded"
    try:
        round_trip = _read_kek_store(store, protector)
    except KekStoreError:
        round_trip = ""
    if not hmac.compare_digest(round_trip.encode("ascii"), new_kek.encode("ascii")):
        # Eben in diesem Lauf angelegt, noch keine Datenbank: gefahrlos entfernbar.
        try:
            store.unlink()
        except OSError:
            pass
        raise KekStoreError(f"Die neu angelegte KEK-Ablage {store} liess sich nicht zuruecklesen.")
    cfg.tenant_master_kek = new_kek
    return "generated"


# ---------------------------------------------------------------------------
# H-180 (EXE-03): Build-Kennung des ausgelieferten Artefakts.
# ares-desktop/scripts/build-backend.js legt ``ares_build_info.json``
# (Produktname, Version aus ares-desktop/package.json, Git-SHA des Builds) in
# die PyInstaller-EXE. Im Quellbetrieb gibt es die Datei nicht; dann bleibt es
# bei ``settings.app_version`` und ``build_sha()`` ist ``None``. Hier statt in
# einem eigenen Modul, damit main/health keine neue Import-Kante brauchen
# (Architektur-Ratsche fan_out).
# ---------------------------------------------------------------------------
BUILD_INFO_FILE = "ares_build_info.json"


def _build_info_candidates() -> list[Path]:
    paths: list[Path] = []
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        paths.append(Path(bundle) / BUILD_INFO_FILE)
    return paths


@functools.lru_cache(maxsize=1)
def build_info() -> dict | None:
    """``{"product", "version", "git_sha"}`` des gepackten Builds oder ``None``."""
    for path in _build_info_candidates():
        try:
            import json as _json

            data = _json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("version"):
            return {"product": str(data.get("product") or ""), "version": str(data["version"]),
                    "git_sha": str(data.get("git_sha") or "unknown")}
    return None


def effective_version(default: str) -> str:
    info = build_info()
    return info["version"] if info else default


def build_sha() -> str | None:
    info = build_info()
    return info["git_sha"] if info else None


# ---------------------------------------------------------------------------
# EXE-P (H-187): Produktionsmodus der gepackten EXE -- SQLCipher-Pflicht.
# Die gepackte EXE (``sys.frozen``) oeffnet nie eine Klartext-Datenbank: der
# SQLCipher-Schluessel liegt DPAPI-geschuetzt (Benutzer-Scope) im userData-
# Ordner, im selben Ablageformat wie die Master-KEK (RB-1), mit eigener
# Kennung und Entropie. Erststart ohne Datenbank: Schluessel erzeugen, ablegen,
# zuruecklesen. Vorhandene Datenbank ohne Ablage: nie einen neuen Schluessel
# erzeugen (Bestandsdaten waeren unlesbar bzw. Klartext) -> Startfehler.
#
# Die Datenbank-Engine entsteht beim Import von ``database`` aus ``settings``;
# der Schluessel muss also VOR diesem Import gesetzt sein. Deshalb wendet das
# Modulende von ``config`` die Regel in der gepackten EXE einmal an und merkt
# sich ein Problem (``PACKAGED_DB_STATE``), statt beim Import zu werfen; der
# Lifespan bricht dann vor ``init_db`` mit der deutschen Meldung ab
# (``require_packaged_database``), und ``database`` verweigert jede
# Klartext-Verbindung in der gepackten EXE.
# ---------------------------------------------------------------------------
DB_KEY_STORE_MAGIC = b"ARES-DBKEY-DPAPI/1\n"
DB_KEY_STORE_ENTROPY = b"ares.sqlcipher-db-key.store.v1"
DB_KEY_STORE_NAME = "db-key.dpapi"
PACKAGED_BUILD = bool(getattr(sys, "frozen", False))


class PackagedDatabaseError(RuntimeError):
    """Die gepackte EXE kann die verschluesselte Datenbank nicht sicher oeffnen.

    ``startup_reason_code`` (S4b, core/startup_status.py) nennt der Desktop-
    Shell den Grund typisiert -- nie mit Pfad oder Schluessel."""

    def __init__(self, message: str, reason_code: str = "PACKAGED_DB_UNENCRYPTED_REFUSED") -> None:
        super().__init__(message)
        self.startup_reason_code = reason_code


def _sqlcipher_importable() -> bool:
    try:
        import sqlcipher3  # noqa: F401
    except Exception:  # noqa: BLE001 - jede Ausnahme heisst: nicht verfuegbar
        return False
    return True


def _read_db_key_store(path: Path, protector) -> str:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise PackagedDatabaseError(
            f"Die Ablage des Datenbankschluessels laesst sich nicht lesen ({type(exc).__name__}). "
            "Ares startet nicht und erzeugt keinen neuen Schluessel.", "PACKAGED_DB_KEY_STORE_UNREADABLE"
        ) from exc
    if not raw.startswith(DB_KEY_STORE_MAGIC):
        raise PackagedDatabaseError(
            "Die Ablage des Datenbankschluessels hat ein unbekanntes Format. Ares startet nicht.", "PACKAGED_DB_KEY_STORE_UNREADABLE"
        )
    try:
        value = protector.unprotect(raw[len(DB_KEY_STORE_MAGIC):], DB_KEY_STORE_ENTROPY).decode("ascii")
    except Exception as exc:  # noqa: BLE001 - jeder Entschluesselungsfehler ist ein Startfehler
        raise PackagedDatabaseError(
            "Die Ablage des Datenbankschluessels laesst sich nicht entschluesseln (anderes "
            "Windows-Konto, fremdes Profil oder beschaedigte Datei). Ares startet nicht und "
            "erzeugt keinen neuen Schluessel. Datei nicht loeschen; aus Sicherung wiederherstellen.",
            "PACKAGED_DB_KEY_STORE_UNREADABLE"
        ) from exc
    if not db_key_format_ok(value):
        raise PackagedDatabaseError(
            "Die Ablage des Datenbankschluessels enthaelt keinen gueltigen Schluessel.", "PACKAGED_DB_KEY_STORE_UNREADABLE"
        )
    return value


def _store_exists(path: Path) -> bool:
    try:
        return path.exists()
    except OSError as exc:
        raise PackagedDatabaseError(
            f"Die Ablage des Datenbankschluessels laesst sich nicht pruefen ({type(exc).__name__}). "
            "Ares startet nicht und erzeugt keinen neuen Schluessel.", "PACKAGED_DB_KEY_STORE_UNREADABLE"
        ) from exc


def ensure_packaged_db_key(
    cfg: "Settings | None" = None,
    *,
    packaged: bool | None = None,
    protector=None,
    sqlcipher_available: bool | None = None,
) -> str:
    """Stellt in der gepackten EXE den SQLCipher-Schluessel bereit.

    Ergebnisse (nie mit Schluessel): ``not-packaged`` (Quellbetrieb/Tests,
    nichts geaendert), ``server-database`` (DATABASE_URL auf PostgreSQL),
    ``configured`` (DB_KEY ausdruecklich gesetzt), ``loaded`` (aus der
    Ablage), ``generated`` (Erststart). Jeder unsichere Zustand wirft
    :class:`PackagedDatabaseError`; danach gilt immer ``db_use_sqlcipher``.
    """
    cfg = cfg if cfg is not None else settings
    packaged = PACKAGED_BUILD if packaged is None else packaged
    if not packaged:
        return "not-packaged"
    url = str(getattr(cfg, "database_url", None) or "").strip().lower()
    if url.startswith(("postgresql://", "postgresql+")):
        return "server-database"
    available = _sqlcipher_importable() if sqlcipher_available is None else sqlcipher_available
    if not available:
        raise PackagedDatabaseError(
            "Diese Ares-Installation enthaelt keine Datenbank-Verschluesselung (SQLCipher). "
            "Die installierte Version oeffnet nie eine unverschluesselte Datenbank und startet "
            "deshalb nicht. Bitte eine mit SQLCipher gebaute Version installieren.",
            "PACKAGED_DB_ENCRYPTION_UNAVAILABLE",
        )
    protector = protector if protector is not None else WindowsDpapi()
    explicit = str(getattr(cfg, "db_key", None) or "").strip()
    store_setting = str(getattr(cfg, "db_key_file", "") or "").strip()
    store = Path(store_setting).expanduser() if store_setting else None
    if explicit:
        if not db_key_format_ok(explicit):
            raise PackagedDatabaseError(DB_KEY_FORMAT_MESSAGE, "PACKAGED_DB_KEY_INVALID")
        if store is not None and _store_exists(store):
            stored = _read_db_key_store(store, protector)
            if not hmac.compare_digest(stored.encode("ascii"), explicit.encode("utf-8")):
                raise PackagedDatabaseError(
                    "DB_KEY widerspricht der Ablage des Datenbankschluessels. Ares startet nicht; "
                    "eine der beiden Quellen entfernen.",
                    "PACKAGED_DB_KEY_CONFLICT",
                )
        cfg.db_use_sqlcipher = True
        return "configured"
    if store is None:
        raise PackagedDatabaseError(
            "Kein Ablageort fuer den Datenbankschluessel (DB_KEY_FILE) gesetzt. Die installierte "
            "Version startet nur ueber die Ares-Desktop-App, die den Ablageort setzt.",
            "PACKAGED_DB_KEY_LOCATION_MISSING",
        )
    if _store_exists(store):
        cfg.db_key = _read_db_key_store(store, protector)
        cfg.db_use_sqlcipher = True
        return "loaded"
    existing = _existing_database(cfg)
    if existing is not None:
        raise PackagedDatabaseError(
            f"Die Datenbank {existing} existiert, aber es gibt keine Ablage des "
            "Datenbankschluessels. Ares erzeugt keinen neuen Schluessel und oeffnet keine "
            "unverschluesselte Datenbank. Ablage aus der Sicherung zurueckspielen bzw. "
            "Bestandsdaten mit dem Migrator uebernehmen.",
            "PACKAGED_DB_KEY_STORE_MISSING_FOR_EXISTING_DB",
        )
    if not protector.available():
        raise PackagedDatabaseError(
            "Erststart ohne Datenbankschluessel, aber keine DPAPI verfuegbar.", "PACKAGED_DB_KEY_STORE_CREATE_FAILED"
        )
    new_key = secrets.token_hex(32)
    payload = DB_KEY_STORE_MAGIC + protector.protect(new_key.encode("ascii"), DB_KEY_STORE_ENTROPY)
    if not _write_kek_store_exclusive(store, payload):
        # Paralleler Start war schneller: dessen Schluessel gilt.
        cfg.db_key = _read_db_key_store(store, protector)
        cfg.db_use_sqlcipher = True
        return "loaded"
    try:
        round_trip = _read_db_key_store(store, protector)
    except PackagedDatabaseError:
        round_trip = ""
    if not hmac.compare_digest(round_trip.encode("ascii"), new_key.encode("ascii")):
        try:
            store.unlink()
        except OSError:
            pass
        raise PackagedDatabaseError(
            "Die neu angelegte Ablage des Datenbankschluessels liess sich nicht zuruecklesen.",
            "PACKAGED_DB_KEY_STORE_CREATE_FAILED",
        )
    cfg.db_key = new_key
    cfg.db_use_sqlcipher = True
    return "generated"


# Ergebnis der Anwendung beim Import: {"outcome": str | None, "problem": str | None}.
PACKAGED_DB_STATE: dict[str, str | None] = {"outcome": None, "problem": None, "reason_code": None}


def _apply_packaged_db_key_at_import() -> None:
    if not PACKAGED_BUILD:
        PACKAGED_DB_STATE["outcome"] = "not-packaged"
        return
    try:
        PACKAGED_DB_STATE["outcome"] = ensure_packaged_db_key(settings)
    except PackagedDatabaseError as exc:
        PACKAGED_DB_STATE["problem"] = str(exc)
        PACKAGED_DB_STATE["reason_code"] = exc.startup_reason_code
        # Nie Klartext: ohne Schluessel bleibt die Engine ohne SQLCipher; die
        # Verbindungssperre in ``database`` und der Lifespan verhindern jeden Zugriff.
        settings.db_use_sqlcipher = False


def require_packaged_database(cfg: "Settings | None" = None, *, packaged: bool | None = None,
                              state: dict | None = None) -> str:
    """Lifespan, vor ``init_db``: in der gepackten EXE nur mit SQLCipher und Schluessel."""
    cfg = cfg if cfg is not None else settings
    packaged = PACKAGED_BUILD if packaged is None else packaged
    state = PACKAGED_DB_STATE if state is None else state
    if not packaged:
        return "not-packaged"
    if state.get("problem"):
        raise PackagedDatabaseError(
            str(state["problem"]), str(state.get("reason_code") or "PACKAGED_DB_UNENCRYPTED_REFUSED")
        )
    url = str(getattr(cfg, "database_url", None) or "").strip().lower()
    if url.startswith(("postgresql://", "postgresql+")):
        return "server-database"
    if not (getattr(cfg, "db_use_sqlcipher", False) and db_key_format_ok(getattr(cfg, "db_key", None))):
        raise PackagedDatabaseError(
            "Die installierte Version startet nur mit verschluesselter Datenbank (SQLCipher und "
            "Schluessel). Ares startet nicht."
        )
    return str(state.get("outcome") or "configured")


def packaged_plaintext_connection_refused(*, packaged: bool | None = None, cfg: "Settings | None" = None) -> bool:
    """``database``: in der gepackten EXE jede SQLite-Verbindung ohne SQLCipher verweigern."""
    cfg = cfg if cfg is not None else settings
    packaged = PACKAGED_BUILD if packaged is None else packaged
    if not packaged:
        return False
    return not (getattr(cfg, "db_use_sqlcipher", False) and db_key_format_ok(getattr(cfg, "db_key", None)))


# ---------------------------------------------------------------------------
# EXE-P (H-187, N-926-01) / N-935-01 (Fixrunde 1): TEST-Referenzpaket NUR fuer
# den Strategie-Selbsttest ``ares-api.exe --self-test-strategy``.
# Die gepackte EXE legt nie Hausannahmen zur Laufzeit an und rechnet ohne
# IC-Freigabe nicht (N-925-05). Damit der Packaging-Smoke trotzdem belegen
# kann, dass der Optimizer im Artefakt rechnet, laedt der Selbsttest (eigener
# Prozess, temporaere DB, kein HTTP-Server, kein Kundendokument, kein Archiv)
# ein ausdruecklich als TEST markiertes Paket -- nur in seinem Prozess, nur
# innerhalb von ``strategy_self_test_reference_package``. Der Server kennt
# keinen Ladepfad dafuer (kein Settings-Feld, keine Umgebungsvariable, keine
# .env). Das Paket behauptet nie eine IC-Freigabe ("Vorlagewerte -- nicht
# IC-freigegeben"), enthaelt keine eigenen Zahlen (nur den Pruefwert der
# Vorlagewerte im Code) und kein Gebuehrenmodell.
# ---------------------------------------------------------------------------
TEST_REFERENCE_PACKAGE_FORMAT = "ares-test-reference-package/1"
TEST_REFERENCE_PACKAGE_MARKER = "TESTPAKET - nur Packaging-Smoke, nie fuer Kunden"

_STRATEGY_SELF_TEST_PACKAGE: "contextvars.ContextVar[dict | None]" = contextvars.ContextVar(
    "ares_strategy_self_test_package", default=None)


def load_test_reference_package(path: str) -> dict | None:
    """Liest und prueft ein TEST-Referenzpaket (``None`` = fehlt/ungueltig).
    Aktiviert nichts; nur ``strategy_self_test_reference_package`` tut das."""
    import json as _json

    try:
        data = _json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if data.get("format") != TEST_REFERENCE_PACKAGE_FORMAT or data.get("test_only") is not True:
        return None
    if data.get("marker") != TEST_REFERENCE_PACKAGE_MARKER:
        return None
    ref = data.get("reference_data")
    if not isinstance(ref, dict) or not isinstance(ref.get("sha256"), str) or len(ref["sha256"]) != 64:
        return None
    return data


def strategy_self_test_package() -> dict | None:
    """Das im Strategie-Selbsttest aktive TEST-Paket oder ``None`` (im Server immer)."""
    return _STRATEGY_SELF_TEST_PACKAGE.get()


@contextlib.contextmanager
def strategy_self_test_reference_package(package: dict):
    """Aktiviert das TEST-Paket fuer den laufenden Kontext des Selbsttests.
    Einziger Aufrufer: ``packaging_selftest_strategy`` (Waechtertest)."""
    if not (isinstance(package, dict) and package.get("test_only") is True
            and package.get("marker") == TEST_REFERENCE_PACKAGE_MARKER):
        raise ValueError("Kein gueltiges TEST-Referenzpaket.")
    token = _STRATEGY_SELF_TEST_PACKAGE.set(package)
    try:
        yield package
    finally:
        _STRATEGY_SELF_TEST_PACKAGE.reset(token)


# ---------------------------------------------------------------------------
# H-217 C-G1-02: installationsspezifischer JWT-Signaturschluessel der gepackten
# EXE. Wie der SQLCipher-Schluessel: Erststart erzeugt 256 Bit Zufall, DPAPI-
# geschuetzt (Benutzer-Scope) im userData-Ordner; jeder spaetere Start laedt nur.
# Einzige Quelle in der EXE -- SECRET_KEY aus Umgebung/.env wird ueberschrieben,
# der bekannte Entwicklungs-Platzhalter ist damit in der EXE unerreichbar. Der
# Schluessel erscheint nie in Log, Fehlertext, Prozessargumenten oder Statusdatei.
# Ein neuer Schluessel macht nur bestehende Anmeldungen ungueltig (keine Daten).
# ---------------------------------------------------------------------------
SECRET_KEY_STORE_MAGIC = b"ARES-JWTKEY-DPAPI/1\n"
SECRET_KEY_STORE_ENTROPY = b"ares.jwt-signing-key.store.v1"
SECRET_KEY_STORE_NAME = "jwt-key.dpapi"
_SECRET_KEY_HEX_LENGTH = 64


class PackagedSecretKeyError(RuntimeError):
    """Die gepackte EXE hat keinen sicheren JWT-Signaturschluessel. ``startup_reason_code``
    nennt der Desktop-Shell den Grund typisiert -- nie mit Pfad oder Schluessel."""

    def __init__(self, message: str, reason_code: str = "PACKAGED_SECRET_KEY_UNAVAILABLE") -> None:
        super().__init__(message)
        self.startup_reason_code = reason_code


def _secret_key_format_ok(value) -> bool:
    text = str(value or "")
    return len(text) == _SECRET_KEY_HEX_LENGTH and all(c in "0123456789abcdef" for c in text)


def _read_secret_key_store(path: Path, protector) -> str:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise PackagedSecretKeyError(
            f"Die Ablage des Anmeldeschluessels laesst sich nicht lesen ({type(exc).__name__}). Ares startet nicht."
        ) from exc
    if not raw.startswith(SECRET_KEY_STORE_MAGIC):
        raise PackagedSecretKeyError("Die Ablage des Anmeldeschluessels hat ein unbekanntes Format. Ares startet nicht.")
    try:
        value = protector.unprotect(raw[len(SECRET_KEY_STORE_MAGIC):], SECRET_KEY_STORE_ENTROPY).decode("ascii")
    except Exception as exc:  # noqa: BLE001 - jeder Entschluesselungsfehler ist ein Startfehler
        raise PackagedSecretKeyError(
            "Die Ablage des Anmeldeschluessels laesst sich nicht entschluesseln (anderes Windows-Konto, "
            "fremdes Profil oder beschaedigte Datei). Ares startet nicht."
        ) from exc
    if not _secret_key_format_ok(value):
        raise PackagedSecretKeyError("Die Ablage des Anmeldeschluessels enthaelt keinen gueltigen Schluessel.")
    return value


def ensure_packaged_secret_key(cfg: "Settings | None" = None, *, packaged: bool | None = None, protector=None) -> str:
    """Stellt in der gepackten EXE den JWT-Signaturschluessel bereit.

    Ergebnisse (nie mit Schluessel): ``not-packaged`` (Quellbetrieb/Tests, nichts
    geaendert), ``loaded`` (aus der Ablage), ``generated`` (Erststart). Jeder
    unsichere Zustand wirft :class:`PackagedSecretKeyError`."""
    cfg = cfg if cfg is not None else settings
    packaged = PACKAGED_BUILD if packaged is None else packaged
    if not packaged:
        return "not-packaged"
    protector = protector if protector is not None else WindowsDpapi()
    store_setting = str(getattr(cfg, "secret_key_file", "") or "").strip()
    if not store_setting:
        raise PackagedSecretKeyError(
            "Kein Ablageort fuer den Anmeldeschluessel (SECRET_KEY_FILE) gesetzt. Die installierte Version "
            "startet nur ueber die Ares-Desktop-App, die den Ablageort setzt."
        )
    store = Path(store_setting).expanduser()
    try:
        exists = store.exists()
    except OSError as exc:
        raise PackagedSecretKeyError(
            f"Die Ablage des Anmeldeschluessels laesst sich nicht pruefen ({type(exc).__name__}). Ares startet nicht."
        ) from exc
    if exists:
        cfg.secret_key = _read_secret_key_store(store, protector)
        return "loaded"
    if not protector.available():
        raise PackagedSecretKeyError(
            "Erststart ohne Anmeldeschluessel, aber kein geschuetzter Windows-Speicher (DPAPI) verfuegbar.",
            "PACKAGED_SECRET_KEY_STORE_CREATE_FAILED",
        )
    new_key = secrets.token_hex(32)
    payload = SECRET_KEY_STORE_MAGIC + protector.protect(new_key.encode("ascii"), SECRET_KEY_STORE_ENTROPY)
    if not _write_kek_store_exclusive(store, payload):
        cfg.secret_key = _read_secret_key_store(store, protector)  # paralleler Start war schneller
        return "loaded"
    try:
        round_trip = _read_secret_key_store(store, protector)
    except PackagedSecretKeyError:
        round_trip = ""
    if not hmac.compare_digest(round_trip.encode("ascii"), new_key.encode("ascii")):
        try:
            store.unlink()
        except OSError:
            pass
        raise PackagedSecretKeyError(
            "Die neu angelegte Ablage des Anmeldeschluessels liess sich nicht zuruecklesen.",
            "PACKAGED_SECRET_KEY_STORE_CREATE_FAILED",
        )
    cfg.secret_key = new_key
    return "generated"


PACKAGED_SECRET_STATE: dict[str, str | None] = {"outcome": None, "problem": None, "reason_code": None}


def _apply_packaged_secret_key_at_import() -> None:
    if not PACKAGED_BUILD:
        PACKAGED_SECRET_STATE["outcome"] = "not-packaged"
        return
    try:
        PACKAGED_SECRET_STATE["outcome"] = ensure_packaged_secret_key(settings)
    except PackagedSecretKeyError as exc:
        PACKAGED_SECRET_STATE["problem"] = str(exc)
        PACKAGED_SECRET_STATE["reason_code"] = exc.startup_reason_code
        # Nie mit einem bekannten Schluessel weiterlaufen: zufaelliger Wegwerfwert,
        # mit dem keine gueltige Anmeldung entsteht; der Lifespan bricht ohnehin ab.
        settings.secret_key = secrets.token_hex(32)


def require_packaged_secret_key(cfg: "Settings | None" = None, *, packaged: bool | None = None,
                                state: dict | None = None) -> str:
    """Lifespan: die gepackte EXE startet nur mit installationsspezifischem Schluessel."""
    cfg = cfg if cfg is not None else settings
    packaged = PACKAGED_BUILD if packaged is None else packaged
    state = PACKAGED_SECRET_STATE if state is None else state
    if not packaged:
        return "not-packaged"
    if state.get("problem"):
        raise PackagedSecretKeyError(str(state["problem"]),
                                     str(state.get("reason_code") or "PACKAGED_SECRET_KEY_UNAVAILABLE"))
    if state.get("outcome") not in ("loaded", "generated") or not _secret_key_format_ok(getattr(cfg, "secret_key", "")):
        raise PackagedSecretKeyError("Die installierte Version startet nur mit einem eigenen Anmeldeschluessel.")
    return str(state["outcome"])



# ---------------------------------------------------------------------------
# K-06 (Kaeuferpruefung H-282): vorbereitete Wiederherstellung beim Start
# einspielen. Die laufende Anwendung kann ihre eigene Datenbank nicht ersetzen
# (offene Verbindungen; unter Windows schlaegt das Ersetzen fehl) und liest den
# Datenbankschluessel schon beim Import von ``config``. Der Endpunkt
# ``POST /admin/system/db/restore`` prueft deshalb alles (Pruefsumme, Signatur,
# Integritaet, Schluessel) und legt das Ergebnis in ``restore-pending`` neben
# der Datenbank ab -- Datenbank als gepruefte Kopie, Schluessel nur als neue,
# DPAPI-geschuetzte Ablagen. Hier, VOR dem Laden der Schluesselablagen und vor
# jeder Verbindung, werden nur noch Dateien getauscht:
#   1. Marke ``restore.json`` lesen, jede vorbereitete Datei gegen ihren
#      SHA-256 pruefen; jede Abweichung -> nichts anfassen (fail-closed).
#   2. Aktuelle Datenbank (+ -wal/-shm) und aktuelle Schluesselablagen nach
#      ``pre-restore-<Zeit>`` sichern (Sicherheitskopie, wird nie geloescht).
#   3. Vorbereitete Dateien einsetzen; bei einem Fehler alles zuruecksetzen.
# Das Ergebnis steht in ``restore-last.json`` (ohne Schluessel); die Funktion
# wirft nie -- ein Fehler laesst den bisherigen Stand unveraendert starten.
# Steht hier und nicht in einem eigenen Modul, weil ``config`` keine weitere
# Importkante bekommen darf (Architektur-Ratsche) und der Tausch vor
# ``_apply_packaged_db_key_at_import`` laufen muss.
# ---------------------------------------------------------------------------
RESTORE_PENDING_DIR = "restore-pending"
RESTORE_MARKER_FILE = "restore.json"
RESTORE_MARKER_SCHEME = "ares-restore-pending/1"
RESTORE_RESULT_FILE = "restore-last.json"
RESTORE_RESULT_SCHEME = "ares-restore-result/1"
RESTORE_STAGED_DB = "database.db"
RESTORE_SAFETY_PREFIX = "pre-restore-"
RESTORE_RECOVERY_STATUS_FILE = "recovery-key-status.json"
# Ziel je vorbereiteter Datei -> Settings-Feld mit dem Ablagepfad (None = Datenbank
# bzw. Datei neben der Master-KEK-Ablage).
RESTORE_STORE_TARGETS = {"kek_store": "tenant_master_kek_file", "db_key_store": "db_key_file"}


def restore_db_file(cfg: "Settings") -> Path | None:
    """Datenbankdatei dieser Installation (gleiche Aufloesung wie ``_existing_database``)."""
    url = str(getattr(cfg, "database_url", None) or "").strip()
    if url:
        sqlite_file = _db_location.sqlite_url_file(url)
        if sqlite_file is None:
            return None
        return Path(sqlite_file).expanduser()
    return Path(str(cfg.db_path)).expanduser()


def restore_is_staged(cfg: "Settings") -> bool:
    """K-06: liegt eine vorbereitete Wiederherstellung vor (Marke vorhanden)?

    Genau diese Marke loest beim naechsten Start ``apply_pending_restore`` aus;
    bis dahin sperrt ``core.middleware.StagedRestoreWriteGate`` jede Aenderung,
    weil sie sonst nur in der Sicherheitskopie landen wuerde."""
    try:
        db_file = restore_db_file(cfg)
        return db_file is not None and (db_file.parent / RESTORE_PENDING_DIR / RESTORE_MARKER_FILE).is_file()
    except (OSError, ValueError):
        return False


RESTORE_STAGED_CODE = "RESTORE_STAGED_WRITES_BLOCKED"
RESTORE_STAGED_MESSAGE = (
    "Eine Wiederherstellung ist vorbereitet. Bitte Ares jetzt neu starten oder die Wiederherstellung abbrechen."
)


class RestoreStagedWritesBlocked(RuntimeError):
    """K-06 (Codex H-287): ein Schreibversuch waehrend einer vorbereiteten
    Wiederherstellung. Derselbe typisierte Code fuer HTTP, Anmeldung,
    Hintergrundjobs und Worker; HTTP bildet ihn zentral auf 409 ab."""

    code = RESTORE_STAGED_CODE
    http_status = 409

    def __init__(self, origin: str = "") -> None:
        super().__init__(f"{RESTORE_STAGED_CODE}: {RESTORE_STAGED_MESSAGE}")
        self.origin = origin
        self.message = RESTORE_STAGED_MESSAGE


# Anweisungen, die den Datenbestand nicht aendern. Alles andere (INSERT, UPDATE,
# DELETE, REPLACE, DDL, VACUUM, ATTACH, Unbekanntes) gilt als Schreiben
# (fail-closed). ``WITH`` zaehlt nur ohne schreibendes Schluesselwort als Lesen.
# Praefix je Zeichen (``\s``, nicht ``\s+``): eine Wiederholung von ``\s+`` in
# ``(...)*`` backtrackt exponentiell, sobald nach langem Leerraum kein lesendes
# Schluesselwort folgt -- jede eingerueckte ``text("""\n    INSERT ...""")``-Anweisung
# haette den Prozess angehalten (CI Security Gate, 19.12.).
_RESTORE_READ_STATEMENT = re.compile(
    r"^(?:\s|--[^\n]*(?:\n|$)|/\*.*?\*/|\()*"
    r"(SELECT|WITH|VALUES|EXPLAIN|PRAGMA|BEGIN|COMMIT|END|ROLLBACK|SAVEPOINT|RELEASE)\b",
    re.IGNORECASE | re.DOTALL,
)
_RESTORE_WRITE_KEYWORD = re.compile(r"\b(INSERT|UPDATE|DELETE|REPLACE)\b", re.IGNORECASE)


def restore_statement_is_read_only(statement: object) -> bool:
    """K-06: aendert diese SQL-Anweisung den Datenbestand sicher nicht?"""
    if not isinstance(statement, str):
        return False
    match = _RESTORE_READ_STATEMENT.match(statement)
    if match is None:
        return False
    if match.group(1).upper() in ("WITH", "EXPLAIN"):
        return _RESTORE_WRITE_KEYWORD.search(statement) is None
    return True


def assert_restore_writes_allowed(origin: str = "", cfg: "Settings | None" = None) -> None:
    """K-06 (Codex H-287): die eine Schranke fuer jeden Schreiber.

    ``database`` haengt sie vor jede schreibende SQL-Anweisung (HTTP,
    Anmeldung, Scheduler, Worker, Skripte im selben Prozess); Job-Einstiege
    rufen sie zusaetzlich vor der ersten Aussenwirkung. Nichts wird
    geschrieben, solange die Marke liegt; Abbrechen entfernt die Marke und
    hebt die Sperre damit auf."""
    if restore_is_staged(cfg if cfg is not None else settings):
        raise RestoreStagedWritesBlocked(origin)


def _sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _install_file(source: Path, target: Path) -> None:
    """``source`` atomar nach ``target`` (auch ueber Laufwerksgrenzen: erst in
    eine Temp-Datei im Zielordner kopieren, dann ersetzen)."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=target.name + ".", suffix=".restore-tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "wb") as out, source.open("rb") as src:
            for chunk in iter(lambda: src.read(1 << 20), b""):
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp_name, target)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _write_restore_result(db_dir: Path, result: dict) -> None:
    try:
        payload = json.dumps({"scheme": RESTORE_RESULT_SCHEME, **result}, ensure_ascii=True, indent=2, sort_keys=True)
        fd, tmp_name = tempfile.mkstemp(prefix=RESTORE_RESULT_FILE + ".", suffix=".tmp", dir=str(db_dir))
        with os.fdopen(fd, "w", encoding="ascii") as handle:
            handle.write(payload + "\n")
        os.replace(tmp_name, db_dir / RESTORE_RESULT_FILE)
    except OSError:
        pass


def _restore_targets(cfg: "Settings", db_file: Path, marker: dict, explicit: dict) -> tuple[list, str | None]:
    """(Liste (vorbereitete Datei, Ziel, Art), Ablehnungsgrund)."""
    pending = db_file.parent / RESTORE_PENDING_DIR
    files = marker.get("files")
    if marker.get("scheme") != RESTORE_MARKER_SCHEME or not isinstance(files, dict) or RESTORE_STAGED_DB not in files:
        return [], "RESTORE_MARKER_INVALID"
    plan = []
    seen: set[str] = set()
    kek_store = str(getattr(cfg, "tenant_master_kek_file", "") or "").strip()
    for name, entry in sorted(files.items()):
        if not isinstance(entry, dict) or Path(name).name != name or name == RESTORE_MARKER_FILE:
            return [], "RESTORE_MARKER_INVALID"
        kind = entry.get("target")
        # Jede Art hoechstens einmal; Datenbank und Exportstand nur unter ihrem festen Namen.
        if kind in seen or (kind == "database") != (name == RESTORE_STAGED_DB) \
                or (kind == "recovery_status") != (name == RESTORE_RECOVERY_STATUS_FILE):
            return [], "RESTORE_MARKER_INVALID"
        seen.add(kind)
        if kind == "database":
            target = db_file
        elif kind in RESTORE_STORE_TARGETS:
            raw = str(getattr(cfg, RESTORE_STORE_TARGETS[kind], "") or "").strip()
            key_name = "tenant_master_kek" if kind == "kek_store" else "db_key"
            if not raw:
                return [], "RESTORE_KEY_STORE_NOT_CONFIGURED"
            if explicit.get(key_name):
                # Ein ausdruecklich konfigurierter Schluessel widerspraeche der neuen
                # Ablage; der Start braeche danach ab. Lieber nichts tauschen.
                return [], "RESTORE_KEY_FROM_CONFIGURATION"
            target = Path(raw).expanduser()
        elif kind == "recovery_status" and kek_store:
            target = Path(kek_store).expanduser().parent / name
        else:
            return [], "RESTORE_MARKER_INVALID"
        staged = pending / name
        try:
            if not staged.is_file() or _sha256_of(staged) != str(entry.get("sha256") or ""):
                return [], "RESTORE_STAGED_FILE_MISMATCH"
        except OSError:
            return [], "RESTORE_STAGED_FILE_MISMATCH"
        plan.append((staged, target, kind))
    return plan, None


def _set_aside_rejected_restore(pending: Path, target: Path) -> None:
    """Abgelehnte Vorbereitung beiseite legen. Gelingt das nicht, wenigstens
    die Marke entfernen (Codex H-287): mit liegender Marke bliebe der alte
    Stand nach dem Start dauerhaft schreibgesperrt und jeder Start versuchte
    dieselbe abgelehnte Wiederherstellung erneut."""
    try:
        os.replace(pending, target)
    except OSError:
        try:
            (pending / RESTORE_MARKER_FILE).unlink()
        except OSError:
            pass


def apply_pending_restore(cfg: "Settings | None" = None, *, explicit: dict | None = None,
                          now: datetime | None = None) -> dict | None:
    """Spielt eine vorbereitete Wiederherstellung ein (siehe Kommentar oben).

    ``None``: nichts vorbereitet. Sonst das Ergebnis (``status`` = ``applied``
    oder ``failed`` mit ``reason``), wie es in ``restore-last.json`` steht."""
    cfg = cfg if cfg is not None else settings
    explicit = explicit if explicit is not None else {}
    try:
        db_file = restore_db_file(cfg)
        if db_file is None:
            return None
        pending = db_file.parent / RESTORE_PENDING_DIR
        marker_file = pending / RESTORE_MARKER_FILE
        if not marker_file.is_file():
            return None
    except OSError:
        return None
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%d-%H%M%S")
    base = {"at": (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ"), "audit_pending": True}
    try:
        marker = json.loads(marker_file.read_text(encoding="utf-8"))
        if not isinstance(marker, dict):
            raise ValueError("marker")
    except (OSError, ValueError):
        marker = {}
    for key in ("backup_file_name", "backup_sha256", "requested_by", "requested_by_name", "staged_at",
                "used_recovery_file", "keys_replaced"):
        if key in marker:
            base[key] = marker[key]
    plan, refusal = _restore_targets(cfg, db_file, marker, explicit)
    if refusal is None and db_file.exists() and not db_file.is_file():
        refusal = "RESTORE_TARGET_NOT_A_FILE"
    if refusal is not None:
        # Abgelehnte Vorbereitung beiseite legen (nie loeschen, nie erneut versuchen).
        _set_aside_rejected_restore(pending, db_file.parent / f"restore-rejected-{stamp}")
        result = {**base, "status": "failed", "reason": refusal}
        _write_restore_result(db_file.parent, result)
        return result

    safety = db_file.parent / f"{RESTORE_SAFETY_PREFIX}{stamp}"
    moved: list[tuple[Path, Path]] = []      # (Sicherheitskopie, urspruenglicher Ort) -- verschoben
    replaced: list[tuple[Path, Path | None]] = []  # (Ziel, Sicherheitskopie oder None) -- ersetzt
    try:
        safety.mkdir(parents=True, exist_ok=False)
        # Ablagen und Exportstand zuerst (klein, atomar ersetzt), Datenbank zuletzt.
        for staged, target, kind in plan:
            if kind == "database":
                continue
            backup_copy = None
            if target.exists():
                backup_copy = safety / target.name
                _install_file(target, backup_copy)
            _install_file(staged, target)
            replaced.append((target, backup_copy))
        # Alte Datenbank samt WAL/SHM vollstaendig in die Sicherheitskopie (ein
        # altes WAL neben der neuen Datei wuerde sie beschaedigen).
        for suffix in ("", "-wal", "-shm"):
            current = db_file.with_name(db_file.name + suffix)
            if current.exists():
                os.replace(current, safety / current.name)
                moved.append((safety / current.name, current))
        os.replace(pending / RESTORE_STAGED_DB, db_file)
    except Exception as exc:  # noqa: BLE001 -- jeder Fehler: zuruecksetzen, alter Stand startet
        for target, backup_copy in reversed(replaced):
            try:
                if backup_copy is not None:
                    _install_file(backup_copy, target)
                else:
                    target.unlink()
            except OSError:
                pass
        for safe_copy, original in reversed(moved):
            try:
                os.replace(safe_copy, original)
            except OSError:
                pass
        # Wie jede abgelehnte Vorbereitung: beiseite legen, kein stiller zweiter
        # Versuch bei einem spaeteren Start (der Admin stoesst sie bewusst neu an).
        _set_aside_rejected_restore(pending, db_file.parent / f"restore-rejected-{stamp}")
        result = {**base, "status": "failed", "reason": "RESTORE_APPLY_FAILED", "error_class": type(exc).__name__}
        _write_restore_result(db_file.parent, result)
        return result
    # Eingespielt: Rest der Vorbereitung entfernen (enthaelt nur noch Kopien).
    try:
        for leftover in pending.iterdir():
            leftover.unlink()
        pending.rmdir()
    except OSError:
        pass
    result = {**base, "status": "applied", "safety_copy": safety.name}
    _write_restore_result(db_file.parent, result)
    return result


# Ausdruecklich konfigurierte Schluessel (Umgebung/.env), festgehalten BEVOR die
# Ablagen geladen werden: nur dann ist "leer" gleichbedeutend mit "kommt aus der Ablage".
EXPLICIT_KEYS_AT_IMPORT = {
    "tenant_master_kek": bool(str(getattr(settings, "tenant_master_kek", "") or "").strip()),
    "db_key": bool(str(getattr(settings, "db_key", None) or "").strip()),
}
PENDING_RESTORE_RESULT = apply_pending_restore(settings, explicit=EXPLICIT_KEYS_AT_IMPORT)


_apply_packaged_db_key_at_import()
_apply_packaged_secret_key_at_import()


# ---------------------------------------------------------------------------
# S4b (H-208 / C-H207-06): typisierter Startabbruch fuer die Desktop-Shell.
# Die Shell legt pro Start einen privaten, zufaelligen Dateinamen und eine
# Korrelations-ID fest; das Backend schreibt nur bei einem Abbruch vor der
# Betriebsbereitschaft genau ein begrenztes JSON (core/startup_status.py)
# atomar dorthin -- ohne Pfade, Schluessel, Benutzernamen oder Tracebacks. Nie
# eine bestehende Datei ueberschreiben, nie einem fremden Ziel folgen.
# ---------------------------------------------------------------------------
def write_startup_failure_status(cfg: "Settings | None", exc: BaseException) -> bool:
    cfg = cfg if cfg is not None else settings
    raw_path = str(getattr(cfg, "startup_status_file", "") or "").strip()
    status = _startup_status.build_startup_status(
        str(getattr(cfg, "startup_correlation_id", "") or ""), _startup_status.startup_reason_for(exc),
    )
    if not raw_path or status is None:
        return False
    target = Path(raw_path)
    try:
        if not target.is_absolute() or target.is_symlink() or target.exists() or not target.parent.is_dir():
            return False
        data = _startup_status.encode_startup_status(status)
        fd, tmp_name = tempfile.mkstemp(prefix=".ares-startup-", suffix=".tmp", dir=str(target.parent))
    except (OSError, ValueError):
        return False
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, target)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        return False
    return True
