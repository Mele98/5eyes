import atexit
import logging
import queue
import re
import sys
import threading
from logging.handlers import QueueHandler, QueueListener, RotatingFileHandler
from pathlib import Path

from config import settings


LOG_FILE_NAME = 'ares-app.log'


def resolve_log_dir() -> Path:
    """Liefert das Log-Verzeichnis fuer das Ares-Backend.

    U-43 (Roadmap-Punkt 43, 2026-06-01): Aufloesungs-Reihenfolge:
      1. settings.log_dir (env LOG_DIR) — explizit gesetzt -> direkt nutzen
      2. Path(settings.db_path).parent / 'logs' — Backwards-Compat
         (vor U-43 die einzige Quelle)

    In packaged Electron sollte log_dir explizit auf
    app.getPath('userData')/logs zeigen, damit DB-Path und Log-Path
    unabhaengig konfigurierbar sind (z.B. DB auf Backup-Volume,
    Logs lokal).
    """
    explicit = str(getattr(settings, 'log_dir', '') or '').strip()
    if explicit:
        log_dir = Path(explicit).expanduser().resolve()
    else:
        base_dir = Path(settings.db_path).expanduser().resolve().parent
        log_dir = base_dir / 'logs'
    log_dir.mkdir(parents=True, exist_ok=True)
    return log_dir


def resolve_log_file() -> Path:
    return resolve_log_dir() / LOG_FILE_NAME


# --- H-226 B9 (AC-25): Redaktion von Geheimnissen und Personendaten ------------
#
# Jede Log-Zeile wird zweifach bereinigt:
# 1. beim Erzeugen (LogRecord-Factory, alle Logger, auch uvicorn): Nachricht und
#    jedes String-Argument -- die Struktur der Argumente bleibt (uvicorn.access
#    formatiert sie selbst);
# 2. beim Formatieren auf allen Handlern (auch Tracebacks und Exception-Texte).
# Muster sind bewusst breit: lieber ein Wort zu viel geschwaerzt als ein Token
# im Log. Synthetische Kanarienwerte belegen jedes Muster
# (tests/test_h226_b9_log_redaction.py).
REDACTED = "[REDACTED]"
_SECRET_KEYS = (
    r"password|passwort|passwd|pwd|secret|client_secret|api_key|apikey|token|access_token|"
    r"refresh_token|id_token|totp|pin|private_key|tenant_master_kek|db_key|secret_key|signing_key"
)
_REDACTIONS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----", re.S),
     "[PRIVATE KEY]"),
    (re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*"), "[JWT]"),
    (re.compile(r"(?i)\b(authorization|proxy-authorization|dpop|cookie|set-cookie|x-api-key)"
                r"(\s*[:=]\s*)[^\r\n,;]+"), r"\1\2" + REDACTED),
    (re.compile(r"(?i)\b(bearer|dpop|basic)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 " + REDACTED),
    (re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)[^/\s:@]+:[^/\s@]+@"), r"\1" + REDACTED + "@"),
    (re.compile(r"(?i)([?&#](?:code|token|access_token|id_token|refresh_token|password|secret|"
                r"login_code|session|key|signature|sig)=)[^&#\s\"']+"), r"\1" + REDACTED),
    # Gequotete Werte (C-H274-01): der ganze Wert bis zum passenden, nicht
    # maskierten Abschlusszeichen -- mit Leerzeichen, Escapes und
    # Zeilenumbruechen; ohne Abschlusszeichen bis zum Textende (abgeschnitten).
    (re.compile(r"(?i)\b(" + _SECRET_KEYS + r")([\"']?\s*[:=]\s*)([\"'])(?:\\.|(?!\3)[^\\])*(?:\3|\Z)"),
     r"\1\2\3" + REDACTED + r"\3"),
    # Ungequotete Werte: bis zum naechsten Leerraum oder Trennzeichen.
    (re.compile(r"(?i)\b(" + _SECRET_KEYS + r")([\"']?\s*[:=]\s*)(?![\"'])[^\s\"',;&)}\]]+"),
     r"\1\2" + REDACTED),
    (re.compile(r"\b756[.\s]?\d{4}[.\s]?\d{4}[.\s]?\d{2}\b"), "[AHV]"),
    (re.compile(r"\b[A-Z]{2}\d{2}(?:\s?[A-Z0-9]{4}){3,7}(?:\s?[A-Z0-9]{1,3})?\b"), "[IBAN]"),
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "[EMAIL]"),
)


# OAuth-``state`` (C-H274-05) nur in Anmelde-URLs (Pfad mit /auth bzw. /oidc,
# Callback oder neben ``code=``); ein gleichnamiger Betriebsparameter wie
# ``/health?state=ready`` bleibt lesbar.
_URL_WITH_STATE = re.compile(r"\S*[?&#]state=[^\s\"']*")
_AUTH_URL = re.compile(r"(?i)(/auth|/oidc|callback|[?&#]code=)")
_STATE_VALUE = re.compile(r"(?i)([?&#]state=)[^&#\s\"']+")


def _redact_oauth_state(match: re.Match) -> str:
    url = match.group(0)
    return _STATE_VALUE.sub(r"\1" + REDACTED, url) if _AUTH_URL.search(url) else url


def redact(text: str) -> str:
    for pattern, replacement in _REDACTIONS:
        text = pattern.sub(replacement, text)
    return _URL_WITH_STATE.sub(_redact_oauth_state, text)


def _redact_value(value):
    return redact(value) if isinstance(value, str) else value


_BASE_RECORD_FACTORY = logging.getLogRecordFactory()
_TRACEBACK_FORMATTER = logging.Formatter()


def _redact_args_only(record: logging.LogRecord) -> None:
    if isinstance(record.args, tuple):
        record.args = tuple(_redact_value(a) for a in record.args)
    elif isinstance(record.args, dict):
        record.args = {k: _redact_value(v) for k, v in record.args.items()}


def _redacting_record_factory(*args, **kwargs):
    record = _BASE_RECORD_FACTORY(*args, **kwargs)
    try:
        if record.name.startswith("uvicorn.access"):
            # uvicorn formatiert die Argumente selbst (Tupel-Struktur bleibt).
            _redact_args_only(record)
        elif record.args:
            # Erst zusammensetzen, dann bereinigen: eine Vorlage wie "token=%s"
            # verloere sonst ihren Platzhalter.
            record.msg = redact(record.getMessage())
            record.args = None
        elif isinstance(record.msg, str):
            record.msg = redact(record.msg)
        # C-H274-02: Traceback und Stack schon beim Erzeugen bereinigt. Jeder
        # Formatter verwendet ein gesetztes ``exc_text`` statt neu zu
        # formatieren -- so schuetzt das auch Handler, die erst nach dem
        # Einrichten dazukommen und keinen redigierenden Formatter haben.
        if record.exc_info and not record.exc_text:
            record.exc_text = redact(_TRACEBACK_FORMATTER.formatException(record.exc_info))
        if record.stack_info:
            record.stack_info = redact(record.stack_info)
    except Exception:  # noqa: BLE001 -- Logging darf nie an der Redaktion scheitern
        try:
            _redact_args_only(record)
        except Exception:  # noqa: BLE001
            pass
    return record


class RedactingFormatter(logging.Formatter):
    """Bereinigt die fertige Zeile (inkl. Traceback) eines bestehenden Formatters."""

    def __init__(self, inner: logging.Formatter | None = None) -> None:
        super().__init__()
        self._inner = inner or logging.Formatter()

    def format(self, record: logging.LogRecord) -> str:
        return redact(self._inner.format(record))


def install_log_redaction() -> None:
    """Idempotent: Record-Factory setzen und alle vorhandenen Handler (auch die
    von uvicorn) mit dem redigierenden Formatter umhuellen."""
    if logging.getLogRecordFactory() is not _redacting_record_factory:
        logging.setLogRecordFactory(_redacting_record_factory)
    loggers = [logging.getLogger()] + [
        logger for logger in logging.root.manager.loggerDict.values() if isinstance(logger, logging.Logger)
    ]
    for logger in loggers:
        for handler in logger.handlers:
            if not isinstance(handler.formatter, RedactingFormatter):
                handler.setFormatter(RedactingFormatter(handler.formatter))


# --- H-226 B9 (AC-55): Log-Ausgabe blockiert nie das Fachgeschaeft --------------
# Anwendungs-Threads legen Log-Eintraege nur in eine begrenzte Warteschlange; ein
# eigener Thread schreibt sie auf Konsole und Datei (von dort holt sie der
# Log-Collector der Plattform). Ist die Warteschlange voll (Rueckstau, stehende
# Ausgabe), wird der Eintrag verworfen und gezaehlt -- nie gewartet.
LOG_QUEUE_SIZE = 10_000
_DROPPED = {"count": 0}
_DROPPED_LOCK = threading.Lock()
_LISTENER: dict = {"listener": None}


class BoundedQueueHandler(QueueHandler):
    """Legt nur ab (nie blockierend); ``listener`` schreibt in die Ausgaben."""

    listener: "QueueListener | None" = None

    def enqueue(self, record: logging.LogRecord) -> None:
        try:
            self.queue.put_nowait(record)
        except queue.Full:
            with _DROPPED_LOCK:
                _DROPPED["count"] += 1

    def flush(self) -> None:
        """Wartet begrenzt (max. 5 s), bis der Schreib-Thread alles ausgegeben hat."""
        import time

        deadline = time.monotonic() + 5
        while getattr(self.queue, "unfinished_tasks", 0) and time.monotonic() < deadline:
            time.sleep(0.005)
        if self.listener is not None:
            for handler in self.listener.handlers:
                handler.flush()

    def close(self) -> None:
        if self.listener is not None:
            stop_listener_safely(self.listener)
            self.listener = None
        super().close()


def effective_handlers(logger: logging.Logger | None = None) -> list[logging.Handler]:
    """Tatsaechliche Ausgaben eines Loggers (hinter der Warteschlange aufgeloest)."""
    out: list[logging.Handler] = []
    for handler in (logger or logging.getLogger()).handlers:
        listener = getattr(handler, "listener", None)
        out.extend(listener.handlers if listener is not None else [handler])
    return out


def dropped_log_records() -> int:
    return _DROPPED["count"]


def stop_listener_safely(listener: QueueListener, *, attempts: int = 200) -> bool:
    """Beendet den Schreib-Thread; ist die Warteschlange voll, kurz nachversuchen
    (er leert sie), nie unbegrenzt. Rueckgabe: sauber beendet."""
    import time

    for _ in range(attempts):
        if getattr(listener, "_thread", None) is None:  # bereits beendet
            return True
        try:
            listener.stop()
            return True
        except queue.Full:
            time.sleep(0.01)
    return False  # Daemon-Thread endet mit dem Prozess


def _stop_listener() -> None:
    listener = _LISTENER["listener"]
    if listener is not None:
        stop_listener_safely(listener)
        _LISTENER["listener"] = None


def _is_test_capture(handler: logging.Handler) -> bool:
    """Erfassung des Testlaufs (pytest) bleibt synchron am Root-Logger; sie ist
    keine Ausgabe der Anwendung."""
    return type(handler).__module__.startswith("_pytest.")


def _absorb_into_listener(root_logger: logging.Logger, listener: QueueListener,
                          handlers: list[logging.Handler]) -> None:
    for handler in handlers:
        root_logger.removeHandler(handler)
    listener.handlers = tuple(listener.handlers) + tuple(handlers)


def configure_logging() -> None:
    """Root-Logger: nur ``BoundedQueueHandler`` (nie blockierend, AC-55).

    C-H274-03: Bereits vorhandene Root-Ausgaben (z. B. aus einer Log-
    Konfiguration des Servers) bleiben nicht synchron am Root-Logger, sondern
    werden Ausgaben hinter der Warteschlange (mit redigierendem Formatter).
    Wiederholter Aufruf: neu hinzugekommene Root-Ausgaben werden ebenso
    uebernommen."""
    install_log_redaction()
    root_logger = logging.getLogger()
    desired_level = getattr(logging, settings.log_level, logging.INFO)
    root_logger.setLevel(desired_level)
    existing = next((h for h in root_logger.handlers if isinstance(h, BoundedQueueHandler)), None)
    foreign = [h for h in root_logger.handlers
               if not isinstance(h, BoundedQueueHandler) and not _is_test_capture(h)]
    if existing is not None:
        if foreign and existing.listener is not None:
            _absorb_into_listener(root_logger, existing.listener, foreign)
        return
    if root_logger.handlers and not foreign:
        return  # nur Testerfassung: unveraendertes Verhalten im Testlauf

    formatter = RedactingFormatter(logging.Formatter('%(asctime)s | %(levelname)s | %(name)s | %(message)s'))

    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(formatter)
    for handler in foreign:
        root_logger.removeHandler(handler)
    # Vorhandene Ausgaben ersetzen die Konsole (keine Doppelzeilen).
    sinks: list[logging.Handler] = list(foreign) if foreign else [stream_handler]

    # Roadmap #89 (Log-Rotation + LOG_DIR-Prod): LOG_DIR/Rotation koennen in
    # echten Produktivumgebungen an Berechtigungs- oder Volume-Problemen
    # scheitern (z.B. LOG_DIR zeigt auf ein read-only oder noch nicht
    # gemountetes Verzeichnis). Ein Schreibfehler hier darf den App-Start
    # NICHT zum Absturz bringen — Fallback ist Konsolen-Logging (bereits
    # oben registriert) + eine Warnung, statt die FastAPI-Lifespan mit einer
    # unbehandelten Exception abzubrechen.
    try:
        file_handler = RotatingFileHandler(
            resolve_log_file(),
            maxBytes=settings.log_max_bytes,
            backupCount=settings.log_backup_count,
            encoding='utf-8',
        )
        file_handler.setFormatter(formatter)
        sinks.append(file_handler)
        file_error = None
    except OSError as exc:
        file_error = exc
    log_queue: queue.Queue = queue.Queue(maxsize=LOG_QUEUE_SIZE)
    listener = QueueListener(log_queue, *sinks, respect_handler_level=True)
    listener.start()
    _LISTENER["listener"] = listener
    if not _LISTENER.get("atexit"):
        atexit.register(_stop_listener)
        _LISTENER["atexit"] = True
    queue_handler = BoundedQueueHandler(log_queue)
    queue_handler.listener = listener
    root_logger.addHandler(queue_handler)
    if file_error is not None:
        # Synchron auf die Konsole: der Rueckfall muss sofort sichtbar sein.
        stream_handler.handle(root_logger.makeRecord(
            root_logger.name, logging.WARNING, __file__, 0,
            'Log-Datei-Handler konnte nicht initialisiert werden (LOG_DIR=%r): %s '
            '- Logging faellt auf Konsole zurueck.',
            (getattr(settings, 'log_dir', '') or settings.db_path, file_error), None,
        ))
