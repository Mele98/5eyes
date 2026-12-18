"""H-226 B9 (AC-53, AC-54): Export der Auditkette an das SIEM des Instituts.

Der Transport laeuft gegen einen echten TLS-Server auf diesem Rechner:

* nur die CA des Instituts, passender Hostname und Client-Zertifikat fuehren zu
  einer Zustellung; Weiterleitung, Fehlerstatus und abgewiesene Eintraege gelten
  nie als Empfang (AC-53);
* die Position rueckt erst nach Bestaetigung vor; Luecke und Bruch der Kette sind
  im exportierten Eintrag sichtbar; der Abgleich findet fehlende, veraenderte und
  eingespielte Eintraege (AC-54);
* keine Namen, Werte, IP-Adressen oder freien Kennungen im Export;
* Konfiguration fail-closed.
"""
from __future__ import annotations

import datetime
import http.server
import ipaddress
import json
import ssl
import threading
import uuid

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from pydantic import ValidationError
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from config import Settings, settings
from services import siem_export as siem
from services.postgres_rls import import_tenant_models
from tests.test_h226_b7_event_delivery import BASE

USER, CLIENT = str(uuid.uuid4()), str(uuid.uuid4())


# --- Wegwerf-PKI und SIEM-Attrappe -------------------------------------------------

def _name(text_: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, text_)])


class _Ca:
    def __init__(self, directory, label: str) -> None:
        self.dir, self.label = directory, label
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.cert = self._build(_name(label), self.key.public_key(), _name(label)).add_extension(
            x509.BasicConstraints(ca=True, path_length=None), critical=True).sign(self.key, hashes.SHA256())
        self.file = directory / f"{label}-ca.pem"
        self.file.write_bytes(self.cert.public_bytes(serialization.Encoding.PEM))

    @staticmethod
    def _build(subject, public_key, issuer):
        now = datetime.datetime.now(datetime.timezone.utc)
        return (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer).public_key(public_key)
                .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(hours=1))
                .not_valid_after(now + datetime.timedelta(hours=1)))

    def issue(self, label: str, *, address: str | None = None) -> tuple[str, str]:
        key = ec.generate_private_key(ec.SECP256R1())
        builder = self._build(_name(label), key.public_key(), self.cert.subject)
        usage = ExtendedKeyUsageOID.SERVER_AUTH if address else ExtendedKeyUsageOID.CLIENT_AUTH
        builder = builder.add_extension(x509.ExtendedKeyUsage([usage]), critical=False)
        if address:
            builder = builder.add_extension(x509.SubjectAlternativeName(
                [x509.IPAddress(ipaddress.ip_address(address))]), critical=False)
        cert = builder.sign(self.key, hashes.SHA256())
        cert_file, key_file = self.dir / f"{self.label}-{label}.pem", self.dir / f"{self.label}-{label}-key.pem"
        cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        key_file.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                               serialization.NoEncryption()))
        return str(cert_file), str(key_file)


@pytest.fixture(scope="module")
def pki(tmp_path_factory):
    directory = tmp_path_factory.mktemp("pki")
    bank, foreign = _Ca(directory, "bank"), _Ca(directory, "foreign")
    return {"bank": bank, "foreign": foreign, "client": bank.issue("client"),
            "foreign_client": foreign.issue("client"), "server": bank.issue("server", address="127.0.0.1"),
            "server_wrong_host": bank.issue("server-other", address="127.0.0.9"),
            "server_foreign": foreign.issue("server", address="127.0.0.1")}


class _Collector:
    """Empfaenger mit Client-Zertifikatspflicht; merkt sich angekommene Inhalte."""

    def __init__(self, pki, certificate: str) -> None:
        self.bodies: list[dict] = []
        self.status, self.answer, self.headers = 200, b"{}", {}
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                outer.bodies.append(json.loads(self.rfile.read(int(self.headers["content-length"]))))
                self.send_response(outer.status)
                for key, value in {**outer.headers, "content-length": str(len(outer.answer))}.items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(outer.answer)

            def log_message(self, *_):
                pass

        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(*pki[certificate])
        context.load_verify_locations(cafile=str(pki["bank"].file))
        context.verify_mode = ssl.CERT_REQUIRED

        class Server(http.server.ThreadingHTTPServer):
            daemon_threads = True

            def get_request(self):
                sock, address = self.socket.accept()
                sock.settimeout(5)
                return context.wrap_socket(sock, server_side=True, do_handshake_on_connect=False), address

            def handle_error(self, request, client_address):
                pass

        self.server = Server(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def url(self) -> str:
        return f"https://127.0.0.1:{self.server.server_address[1]}/v1/logs"

    def records(self) -> list[dict]:
        out = []
        for body in self.bodies:
            for record in body["resourceLogs"][0]["scopeLogs"][0]["logRecords"]:
                out.append({a["key"]: next(iter(a["value"].values())) for a in record["attributes"]}
                           | {"severity": record["severityText"]})
        return out


@pytest.fixture()
def collector(pki, monkeypatch):
    started = []

    def start(certificate: str = "server", client: str = "client") -> _Collector:
        item = _Collector(pki, certificate)
        started.append(item)
        values = {"siem_export_enabled": True, "siem_otlp_url": item.url, "siem_ca_file": str(pki["bank"].file),
                  "siem_client_cert_file": pki[client][0], "siem_client_key_file": pki[client][1],
                  "siem_export_timeout_seconds": 5, "siem_export_gate": "continue"}
        for key, value in values.items():
            monkeypatch.setattr(settings, key, value, raising=False)
        return item

    yield start
    for item in started:
        item.server.shutdown()
        item.server.server_close()


@pytest.fixture()
def db(tmp_path):
    import_tenant_models()
    from database import Base

    engine = create_engine(f"sqlite:///{tmp_path / 'b9c.db'}")
    Base.metadata.create_all(engine)
    with Session(bind=engine) as session:
        yield session
    engine.dispose()


def _audit(db, count: int = 1, record_id: str = CLIENT, tenant: str = "t-a") -> None:
    from services.audit import log

    for _ in range(count):
        log(db, user_id=USER, user_name="Erika Geheimname", table_name="clients", record_id=record_id,
            action="UPDATE", field_name="first_name", old_value="Altgeheim", new_value="Neugeheim",
            client_id=CLIENT, ip_address="203.0.113.77", tenant_id=tenant)
        db.flush()
    db.commit()


# --- AC-53: Identitaet des Ziels ----------------------------------------------------

def test_events_reach_the_approved_target_with_mutual_tls(db, collector):
    item = collector()
    _audit(db, 3)
    assert siem.export_next(db) == 3
    assert [r["ares.audit.sequence"] for r in item.records()] == ["1", "2", "3"]
    assert siem.export_next(db) == 0 and len(item.bodies) == 1


@pytest.mark.parametrize(("certificate", "client"), [
    ("server_foreign", "client"),      # Empfaenger mit fremder CA
    ("server_wrong_host", "client"),   # richtige CA, falscher Name
    ("server", "foreign_client"),      # Ares ohne anerkanntes Client-Zertifikat
])
def test_wrong_identity_on_either_side_transfers_nothing(db, collector, certificate, client):
    item = collector(certificate, client)
    _audit(db)
    with pytest.raises(siem.SiemDeliveryError, match="tls|connection"):
        siem.export_next(db)
    assert item.bodies == []
    state = db.get(siem.SiemExportState, siem.target_id())
    assert (state.last_sequence, state.consecutive_failures) == (0, 1)


def test_system_trust_store_is_not_used(collector):
    collector()
    context = siem.tls_context()
    assert len(context.get_ca_certs()) == 1
    assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
    assert context.minimum_version >= ssl.TLSVersion.TLSv1_2


# --- AC-54: Vollstaendigkeit und Integritaet ------------------------------------------

@pytest.mark.parametrize(("status", "answer", "error"), [
    (503, b"", "http_503"),
    (302, b"", "redirect_refused"),
    (200, b'{"partialSuccess": {"rejectedLogRecords": "1"}}', "records_rejected"),
    (200, b"<html>", "answer_unreadable"),
])
def test_position_moves_only_after_confirmed_receipt(db, collector, status, answer, error):
    item = collector()
    item.status, item.answer, item.headers = status, answer, {"location": "https://127.0.0.1/"}
    _audit(db, 2)
    for attempt in (1, 2):
        with pytest.raises(siem.SiemDeliveryError, match=error):
            siem.export_next(db)
        assert siem.status(db)["consecutive_failures"] == attempt
    item.status, item.answer, item.bodies = 200, b"", []
    assert siem.export_next(db) == 2  # dieselben Eintraege erneut, nichts uebersprungen
    assert [r["ares.audit.sequence"] for r in item.records()] == ["1", "2"]
    assert siem.status(db) | {"last_success_at": None} == {
        "exported_through": 2, "position_valid": True, "pending": 0, "consecutive_failures": 0, "last_error": None,
        "last_success_at": None}


def test_batches_continue_the_chain(db, collector, monkeypatch):
    monkeypatch.setattr(siem, "BATCH", 2)
    item = collector()
    _audit(db, 5)
    assert [siem.export_next(db) for _ in range(3)] == [2, 2, 1]
    records = item.records()
    assert [r["ares.audit.chain_ok"] for r in records] == [True] * 5
    assert [r["ares.audit.previous_hash"] for r in records[1:]] == [r["ares.audit.hash"] for r in records[:-1]]


@pytest.mark.parametrize("repaired", [False, True])
def test_a_removed_entry_becomes_an_alarm_not_a_silent_gap(db, collector, repaired):
    """``repaired``: der Vorgaenger-Hash wurde passend nachgezogen; die fehlende
    Nummer verraet die Luecke trotzdem."""
    item = collector()
    _audit(db, 4)
    with db.get_bind().begin() as conn:
        for (name,) in conn.execute(text("SELECT name FROM sqlite_master WHERE type='trigger' "
                                         "AND tbl_name='audit_log'")).all():
            conn.execute(text(f'DROP TRIGGER "{name}"'))
        conn.execute(text("DELETE FROM audit_log WHERE sequence = 2"))
        if repaired:
            conn.execute(text("UPDATE audit_log SET previous_hash = (SELECT integrity_hash FROM audit_log "
                              "WHERE sequence = 1) WHERE sequence = 3"))
    assert siem.export_next(db) == 3
    assert [(r["ares.audit.sequence"], r["ares.audit.chain_ok"], r["severity"]) for r in item.records()] == [
        ("1", True, "INFO"), ("3", False, "ERROR"), ("4", True, "INFO")]


def _rewrite_chain(db, *statements: str) -> None:
    """Stellt einen anderen Datenstand her, wie ihn eine Wiederherstellung hinterlaesst."""
    with db.get_bind().begin() as conn:
        for (name,) in conn.execute(text("SELECT name FROM sqlite_master WHERE type='trigger' "
                                         "AND tbl_name='audit_log'")).all():
            conn.execute(text(f'DROP TRIGGER "{name}"'))
        for statement in statements:
            conn.execute(text(statement))
    db.expire_all()


RESTORED = {
    "Kette kuerzer als die Position": ["DELETE FROM audit_log WHERE sequence > 2"],
    "Kette leer": ["DELETE FROM audit_log"],
    "Nummer mit anderem Inhalt": ["UPDATE audit_log SET integrity_hash = 'anders' WHERE sequence = 4"],
    "Nummer fehlt, spaetere vorhanden": ["UPDATE audit_log SET sequence = 5 WHERE sequence = 4"],
    "Nummer doppelt": ["UPDATE audit_log SET sequence = 4 WHERE sequence = 3"],
    "Anfang mit Hash": ["UPDATE siem_export_state SET last_sequence = 0"],
}


@pytest.mark.parametrize("state", sorted(RESTORED))
def test_position_outside_the_chain_blocks_visibly(db, collector, state):
    """C-H280-P2-01: nach einer Wiederherstellung wird nie still uebersprungen."""
    item = collector()
    _audit(db, 4)
    siem.export_next(db)
    assert siem.status(db)["position_valid"] is True
    item.bodies = []
    _rewrite_chain(db, *RESTORED[state])
    for attempt in (1, 2):
        with pytest.raises(siem.SiemDeliveryError, match="cursor_not_in_chain"):
            siem.export_next(db)
        status = siem.status(db)
        rows = db.execute(text("SELECT count(*) FROM audit_log")).scalar()
        assert (status["position_valid"], status["last_error"]) == (False, "cursor_not_in_chain")
        assert (status["consecutive_failures"], status["pending"]) == (attempt, rows)
    assert item.bodies == []


def test_status_reports_a_lost_position_before_the_worker_runs(db, collector):
    collector()
    _audit(db, 3)
    siem.export_next(db)
    _rewrite_chain(db, "DELETE FROM audit_log WHERE sequence = 3")
    assert siem.status(db) | {"last_success_at": None} == {
        "exported_through": 3, "position_valid": False, "pending": 2, "consecutive_failures": 0,
        "last_error": "cursor_not_in_chain", "last_success_at": None}


def test_restart_sends_the_whole_chain_again_and_is_audited(db, collector):
    item = collector()
    _audit(db, 4)
    siem.export_next(db)
    _rewrite_chain(db, "UPDATE audit_log SET integrity_hash = 'anders' WHERE sequence = 4")
    item.bodies = []
    assert siem.restart(db, actor="cli-operator") == {"status": "restarted", "previous_position": 4}
    assert siem.export_next(db) == 5
    last = item.records()[-1]
    assert (last["ares.audit.sequence"], last["ares.audit.object_type"], last["ares.audit.action"]) == (
        "5", "siem_export_state", "UPDATE")
    assert siem.status(db)["position_valid"] and siem.status(db)["pending"] == 0


def test_restart_during_delivery_is_not_overwritten(db, collector):
    """Sonst spraenge die Position ueber den Neubeginn hinweg wieder nach vorn."""
    collector()
    _audit(db, 2)
    siem.export_next(db)
    _audit(db, 1)

    def operator(_body):
        with Session(bind=db.get_bind()) as other:
            siem.restart(other, actor="cli-operator")

    with pytest.raises(siem.SiemDeliveryError, match="cursor_changed"):
        siem.export_next(db, sender=operator)
    assert siem.status(db)["exported_through"] == 0
    assert siem.export_next(db) == 4


def test_command_line_reports_a_lost_position(db, collector, monkeypatch, capsys):
    import contextlib

    import database
    from scripts import siem_export as cli

    collector()
    _audit(db, 2)
    siem.export_next(db)
    monkeypatch.setattr(database, "system_session", lambda: contextlib.nullcontext(db))
    assert cli.main(["status"]) == 0
    _rewrite_chain(db, "DELETE FROM audit_log WHERE sequence = 2")
    assert cli.main(["status"]) == 2
    assert json.loads(capsys.readouterr().out.splitlines()[-1])["position_valid"] is False
    assert cli.main(["restart"]) == 0
    assert cli.main(["status"]) == 0


def test_a_new_target_receives_the_whole_chain(db, collector):
    collector()
    _audit(db, 2)
    siem.export_next(db)
    second = collector()
    assert siem.export_next(db) == 2 and len(second.records()) == 2


def test_switching_back_continues_where_that_target_stopped(db, collector, monkeypatch):
    first = collector()
    _audit(db, 2)
    siem.export_next(db)
    collector()
    _audit(db, 1)
    assert siem.export_next(db) == 3
    monkeypatch.setattr(settings, "siem_otlp_url", first.url, raising=False)
    assert siem.export_next(db) == 1
    assert [r["ares.audit.sequence"] for r in first.records()] == ["1", "2", "3"]


def test_reconciliation_finds_missing_altered_and_injected_entries(db, collector):
    item = collector()
    _audit(db, 4)
    siem.export_next(db)
    received = item.records()
    assert siem.reconcile(db, received)["status"] == "ok"
    altered = [dict(r) for r in received]
    altered[1]["ares.audit.action"] = "READ"
    assert siem.reconcile(db, altered)["altered"] == [2]
    assert siem.reconcile(db, [received[0], received[3]])["missing"] == [2, 3]
    injected = {**received[3], "ares.audit.sequence": "9"}
    assert siem.reconcile(db, received + [injected])["unknown"] == [9]
    # Ein zweiter, abweichender Eintrag unter einer echten Nummer faellt auf.
    twin = {**received[2], "ares.actor.id": str(uuid.uuid4())}
    assert siem.reconcile(db, received + [twin])["altered"] == [3]
    unreadable = siem.reconcile(db, received + [None, {"ares.audit.sequence": True}])
    assert (unreadable["unreadable"], unreadable["status"]) == (2, "mismatch")
    assert siem.reconcile(db, [])["status"] == "mismatch"


# --- AC-25: Inhalt --------------------------------------------------------------------

def test_no_names_values_addresses_or_free_identifiers_leave_ares(db, collector):
    item = collector()
    _audit(db, record_id="C:/Daten/Erika Geheimname/bundle.zip")
    siem.export_next(db)
    raw = json.dumps(item.bodies)
    for canary in ("Geheimname", "Altgeheim", "Neugeheim", "203.0.113.77", "first_name", "bundle"):
        assert canary not in raw, canary
    record = item.records()[0]
    assert record["ares.audit.object_id"] == "" and record["ares.actor.id"] == USER
    assert record["ares.tenant.id"] == "t-a"


# --- Konfiguration --------------------------------------------------------------------

GOOD = {**BASE, "siem_export_enabled": True, "siem_otlp_url": "https://siem.bank.example:4318/v1/logs",
        "siem_ca_file": "/run/siem/ca.pem", "siem_client_cert_file": "/run/siem/tls.crt",
        "siem_client_key_file": "/run/siem/tls.key", "siem_export_timeout_seconds": 10, "siem_export_gate": "continue"}


def test_complete_configuration_is_accepted():
    assert Settings(_env_file=None, **GOOD).siem_export_enabled


@pytest.mark.parametrize(("change", "code"), [
    ({"server_profile": False, "process_role": "all"}, "SIEM_EXPORT_REQUIRES_SERVER_PROFILE"),
    ({"siem_otlp_url": ""}, "SIEM_TARGET_UNCONFIGURED"),
    ({"siem_otlp_url": "http://siem.bank.example/v1/logs"}, "SIEM_TARGET_UNCONFIGURED"),
    ({"siem_otlp_url": "https://user:pw@siem.bank.example/"}, "SIEM_TARGET_UNCONFIGURED"),
    ({"siem_otlp_url": "https://siem.bank.example:99999/"}, "SIEM_TARGET_UNCONFIGURED"),
    ({"siem_ca_file": ""}, "SIEM_TARGET_UNCONFIGURED"),
    ({"siem_client_key_file": " "}, "SIEM_TARGET_UNCONFIGURED"),
    ({"siem_export_timeout_seconds": None}, "SIEM_TARGET_UNCONFIGURED"),
    ({"siem_export_gate": ""}, "TELEMETRY_GATE_UNDECIDED"),
    ({"siem_export_gate": "block"}, "TELEMETRY_GATE_NOT_SUPPORTED"),
])
def test_incomplete_configuration_stops_the_start(change, code):
    with pytest.raises(ValidationError, match=code):
        Settings(_env_file=None, **{**GOOD, **change})


def test_worker_cycle_is_fenced_and_survives_an_outage(monkeypatch):
    """Ein Ausfall des Ziels endet als ``failed`` im Job-Protokoll, nicht als Absturz."""
    from scripts import server_worker

    outcomes = []
    stop = threading.Event()

    def fenced(_engine, name, func):
        try:
            func()
            outcomes.append((name, "ok"))
        except siem.SiemDeliveryError:
            outcomes.append((name, "failed"))
        if len(outcomes) == 2:
            stop.set()

    results = iter([siem.SiemDeliveryError("connection"), None])

    def cycle():
        result = next(results)
        if result:
            raise result
        return 1

    monkeypatch.setattr(siem, "run_cycle", cycle)
    monkeypatch.setattr(server_worker, "run_fenced_job", fenced)
    monkeypatch.setattr(server_worker, "SIEM_EXPORT_INTERVAL_SECONDS", 0.01)
    server_worker._siem_exporter(stop)
    assert outcomes == [("siem_export", "failed"), ("siem_export", "ok")]
