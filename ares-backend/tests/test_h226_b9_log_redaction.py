"""H-226 B9 (AC-25): keine Geheimnisse und Personendaten in Logs.

Synthetische Kanarienwerte laufen durch denselben Logging-Aufbau wie die App
(``configure_logging`` / ``install_log_redaction``): Nachricht, Argumente,
uvicorn-Zugriffszeile (Argument-Tupel) und Traceback. Keiner der Werte darf in
der Ausgabe erscheinen; harmlose Betriebsangaben bleiben lesbar.
"""
from __future__ import annotations

import io
import logging

import pytest

from core import logging_setup as ls

JWT = "eyJhbGciOiJFUzI1NiJ9.eyJzdWIiOiJjYW5hcnkifQ.Y2FuYXJ5LXNpZ25hdHVyZQ"
PEM = "-----BEGIN PRIVATE KEY-----\nMC4CAQAwBQYDK2VwBCIEIKANARIEKANARIEKANARIEKANARIEKANARIE\n-----END PRIVATE KEY-----"
CANARIES = {
    "jwt": f"token geprueft: {JWT}",
    "auth_header": "Authorization: DPoP kanarien-zugangstoken-0001",
    "bearer": "Header Bearer kanarienbearer0002xyz",
    "pem": f"Schluessel geladen {PEM}",
    "db_url": "Verbindung postgresql+psycopg://ares_app:kanarienpasswort@db.bank.example:5432/ares",
    "query": "GET /auth/oidc/callback?code=kanariencode0003&state=kanarienstate0004 HTTP/1.1",
    "kv": "Konfiguration password=kanarienpw0005 client_secret: kanariensecret0006",
    "kek": "Umgebung TENANT_MASTER_KEK=kanarienkek0010 DB_KEY=kanariendbkey0011",
    "email": "Einladung an anna.kanarie@bank.example gesendet",
    "iban": "Konto CH93 0076 2011 6238 5295 7 erfasst",
    "ahv": "AHV 756.9217.0769.85 erfasst",
}
SECRETS = ("kanarien-zugangstoken-0001", "kanarienbearer0002xyz", "MC4CAQAwBQYDK2Vw", "kanarienpasswort",
           "kanariencode0003", "kanarienstate0004", "kanarienpw0005", "kanariensecret0006",
           "anna.kanarie@bank.example", "CH93 0076", "756.9217", JWT, "kanarienkek0010", "kanariendbkey0011")


@pytest.fixture()
def captured():
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(name)s | %(message)s"))
    logger = logging.getLogger("ares.kanarie")
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    previous = logging.getLogRecordFactory()
    ls.install_log_redaction()
    try:
        yield logger, stream
    finally:
        logger.removeHandler(handler)
        logging.setLogRecordFactory(previous)


@pytest.mark.parametrize("name", sorted(CANARIES))
def test_canaries_never_reach_the_log(captured, name):
    logger, stream = captured
    logger.info(CANARIES[name])
    logger.info("Argument: %s", CANARIES[name])
    output = stream.getvalue()
    assert not [s for s in SECRETS if s in output], output


def test_uvicorn_access_line_keeps_its_argument_structure(captured):
    logger, stream = captured
    access = logging.getLogger("uvicorn.access.kanarie")
    access.addHandler(logger.handlers[-1])
    access.setLevel(logging.INFO)
    access.propagate = False
    access.info('%s - "%s %s HTTP/%s" %d', "10.0.0.1:5000", "GET",
                "/auth/oidc/callback?code=kanariencode0003&state=x", "1.1", 303)
    line = stream.getvalue()
    assert "kanariencode0003" not in line and "303" in line and "/auth/oidc/callback?code=" in line


def test_traceback_text_is_redacted(captured):
    logger, stream = captured
    try:
        raise RuntimeError("Verbindung postgresql://u:kanarienpasswort@db/x fehlgeschlagen")
    except RuntimeError:
        logger.exception("Fehler beim Start")
    assert "kanarienpasswort" not in stream.getvalue() and "RuntimeError" in stream.getvalue()


def test_ordinary_operational_text_stays_readable(captured):
    logger, stream = captured
    logger.info("Ereigniszustellung: %s", {"planned": 2, "delivered": 1})
    logger.info("client k-a1 updated (200), job import_staging_purge ok, revision b2d8f4a6c1e3")
    logger.info("Master-KEK: generated; Schluesselprovider: local")
    out = stream.getvalue()
    assert "planned" in out and "k-a1" in out and "import_staging_purge" in out and "b2d8f4a6c1e3" in out
    assert "Master-KEK: generated" in out


def test_configure_logging_installs_redaction_for_existing_handlers(monkeypatch):
    stream = io.StringIO()
    foreign = logging.getLogger("uvicorn.access.kanarie")
    handler = logging.StreamHandler(stream)
    foreign.addHandler(handler)
    previous = logging.getLogRecordFactory()
    try:
        ls.configure_logging()
        assert isinstance(handler.formatter, ls.RedactingFormatter)
        foreign.warning("Cookie: session=kanariencookie0007")
        assert "kanariencookie0007" not in stream.getvalue()
    finally:
        foreign.removeHandler(handler)
        logging.setLogRecordFactory(previous)


def test_a_stalled_log_sink_never_blocks_the_application():
    """AC-55: steht die Ausgabe (Rueckstau beim Log-Collector), legen
    Anwendungs-Threads weiter ohne Wartezeit ab; ueberzaehlige Eintraege werden
    verworfen und gezaehlt."""
    import queue
    import threading
    import time
    from logging.handlers import QueueListener

    release = threading.Event()

    class StalledSink(logging.Handler):
        def emit(self, record):
            release.wait(0.05)

    log_queue = queue.Queue(maxsize=5)
    listener = QueueListener(log_queue, StalledSink())
    listener.start()
    logger = logging.getLogger("ares.kanarie.stau")
    handler = ls.BoundedQueueHandler(log_queue)
    logger.addHandler(handler)
    logger.propagate = False
    before = ls.dropped_log_records()
    try:
        started = time.monotonic()
        for i in range(200):
            logger.warning("Eintrag %s", i)
        elapsed = time.monotonic() - started
        assert elapsed < 1.0, elapsed
        assert ls.dropped_log_records() - before >= 190
    finally:
        release.set()
        logger.removeHandler(handler)
        assert ls.stop_listener_safely(listener)



def test_placeholders_survive_redaction_of_the_template(captured):
    """Vorlage mit Geheimnis-Schluessel vor dem Platzhalter: erst zusammensetzen,
    dann bereinigen -- nie ein Formatierungsfehler."""
    logger, stream = captured
    logger.info("token=%s user=%s", "kanarientoken0008", "k-1")
    logger.info("password: %(pw)s", {"pw": "kanarienpw0009"})
    out = stream.getvalue()
    assert "kanarientoken0008" not in out and "kanarienpw0009" not in out and "user=k-1" in out
    assert "not all arguments" not in out



def test_handlers_added_after_setup_also_get_redacted_records(captured):
    """Die Record-Factory schuetzt auch Handler, die erst nach dem Einrichten
    dazukommen (ohne redigierenden Formatter, z. B. Bibliotheken)."""
    logger, _stream = captured
    late = io.StringIO()
    handler = logging.StreamHandler(late)
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)
    try:
        logger.info("spaeter: password=kanarienpw0012")
        logger.info("spaeter: %s", "Bearer kanarienbearer0013xyz")
    finally:
        logger.removeHandler(handler)
    assert "kanarienpw0012" not in late.getvalue() and "kanarienbearer0013xyz" not in late.getvalue()


@pytest.mark.parametrize("line, secret", [
    ("password='alpha beta gamma'", ("alpha", "beta", "gamma")),
    ('{"client_secret": "a b \\"c\\" d", "user": "k-1"}', ("a b", "c\\\" d")),
    ("token=\"zeile1\nzeile2\" secret='x y'", ("zeile1", "zeile2", "x y")),
    ("PASSWORD = 'grün äpfel'", ("grün", "äpfel")),
    ("abgeschnitten: password='alpha beta", ("alpha", "beta")),
    ("api_key=eins secret_key: 'zwei drei' pin=4711", ("eins", "zwei", "drei", "4711")),
])
def test_multi_part_and_quoted_secrets_are_fully_redacted(line, secret):
    """C-H274-01: gequotete Werte bis zum passenden Abschlusszeichen, mehrere
    Schluessel je Zeile; kein Suffix bleibt stehen."""
    out = ls.redact(line)
    assert not [part for part in secret if part in out], out
    assert ls.REDACTED in out


def test_harmless_state_parameter_stays_readable_but_oauth_state_does_not():
    """C-H274-05."""
    assert "state=ready" in ls.redact("GET /health?state=ready HTTP/1.1")
    for line in ("GET /auth/oidc/callback?code=c1&state=kanarienstate HTTP/1.1",
                 "GET /login?code=c1&state=kanarienstate HTTP/1.1", "/oidc/start?state=kanarienstate"):
        assert "kanarienstate" not in ls.redact(line)


def test_late_plain_handler_cannot_leak_a_traceback_secret(captured):
    """C-H274-02: Handler nach dem Einrichten, ohne redigierenden Formatter."""
    logger, _stream = captured
    late = io.StringIO()
    handler = logging.StreamHandler(late)  # Standard-Formatter, kein RedactingFormatter
    logger.addHandler(handler)
    try:
        try:
            raise RuntimeError("client_secret='alpha beta gamma' postgresql://u:kanarienpw@db/x")
        except RuntimeError:
            logger.exception("Startfehler")
        logger.info("Stack", stack_info=True, extra={})
    finally:
        logger.removeHandler(handler)
    out = late.getvalue()
    assert "RuntimeError" in out and "alpha" not in out and "kanarienpw" not in out


def test_preconfigured_root_handlers_move_behind_the_bounded_queue():
    """C-H274-03: ein vorhandener (blockierender) Root-Handler bleibt nicht
    synchron am Root-Logger; Anwendungs-Threads warten nie auf ihn."""
    import threading
    import time

    release = threading.Event()

    class Blocking(logging.Handler):
        def emit(self, record):
            release.wait(5)

    root = logging.getLogger()
    previous_handlers, previous_level = list(root.handlers), root.level
    blocking = Blocking()
    root.handlers[:] = [blocking]
    try:
        ls.configure_logging()
        queue_handlers = [h for h in root.handlers if isinstance(h, ls.BoundedQueueHandler)]
        assert len(queue_handlers) == 1 and blocking not in root.handlers
        assert blocking in ls.effective_handlers(root)
        assert isinstance(blocking.formatter, ls.RedactingFormatter)
        started = time.monotonic()
        for i in range(50):
            logging.getLogger("ares.kanarie.root").warning("Eintrag %s", i)
        assert time.monotonic() - started < 1.0
        late = logging.StreamHandler(io.StringIO())
        root.addHandler(late)
        ls.configure_logging()  # wiederholt: neue Root-Ausgabe wird ebenfalls uebernommen
        assert late not in root.handlers and late in ls.effective_handlers(root)
    finally:
        release.set()
        for handler in root.handlers:
            if isinstance(handler, ls.BoundedQueueHandler):
                handler.close()
        root.handlers[:] = previous_handlers
        root.setLevel(previous_level)
