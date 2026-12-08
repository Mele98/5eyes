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
