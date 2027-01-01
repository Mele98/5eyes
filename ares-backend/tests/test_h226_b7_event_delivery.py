"""H-226 B7: Ereignisse an Systeme des Instituts (Outbox, signierte Webhooks).

Belegt ohne Netz (Sender und Resolver als Attrappen):

* Konfiguration fail-closed (Serverprofil, ed25519, Schluessel, Allowlist ohne
  IP-Adressen, Zustell- und Replay-Richtlinie);
* Outbox aus der Fachauditkette: nur freigegebene Paare, nur mit Mandant, nur
  eingeschaltet, gleiche Transaktion; Inhalt ohne Feldwerte (AC-18);
* Signatur Standard-Webhooks v1a: gueltig, manipuliert, veraltet, fremder
  Schluessel (AC-17);
* Ziel: https/443/Allowlist/keine Zugangsdaten; jede aufgeloeste Adresse
  oeffentlich; Verbindung an die gepruefte Adresse mit TLS-Hostnamen (AC-16);
* Zustellung: Erfolg, Wiederholung mit Jitter, Dead-Letter, Weiterleitung
  abgewiesen, Abschaltung nach N Fehlschlaegen, Zustell-Audit je Versuch
  (AC-47, AC-48); Outbox und Zustell-Audit unveraenderlich;
* Betreiber-CLI mit Vier-Augen-Freigabe; Schluessel-Endpunkt.
"""
from __future__ import annotations

import json
import socket
import time

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from pydantic import ValidationError
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from config import Settings, settings
from core.reason_codes import DomainError
from services import event_delivery as ev
from services.postgres_rls import import_tenant_models
from tests.test_h226_dual_control import POLICY, approve_action

NOW = "2026-12-08T08:00:00.000Z"


def _pem(key: Ed25519PrivateKey) -> str:
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption()).decode("ascii")


KEY = Ed25519PrivateKey.generate()
EVENT_VALUES = {
    "events_enabled": True, "events_signature_mode": "ed25519", "events_signing_key": _pem(KEY),
    "events_signing_kid": "k2026", "events_target_allowlist": "crm.bank.example, hooks.bank.example",
    "events_retry_schedule_seconds": "10,60", "events_disable_after_failures": 3,
    "events_delivery_timeout_seconds": 5, "events_replay_tolerance_seconds": 300,
}


@pytest.fixture()
def events_on(monkeypatch):
    for key, value in EVENT_VALUES.items():
        monkeypatch.setattr(settings, key, value, raising=False)
    monkeypatch.setattr(settings, "dual_control_policy", POLICY, raising=False)
    monkeypatch.setattr(ev, "_public", lambda address: address == "8.8.8.8" or address.startswith("8.8."))


def _resolver(*addresses):
    def resolve(host, port, type=None):  # noqa: A002
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port)) for address in addresses]
    return resolve


@pytest.fixture()
def db(tmp_path, events_on):
    import_tenant_models()
    from database import Base
    from tests.test_tenant_database_boundary import _raw_insert

    engine = create_engine(f"sqlite:///{tmp_path / 'b7.db'}")
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        for tid in ("t-a", "t-b"):
            _raw_insert(conn, "tenants", id=tid, display_name=tid, slug=tid)
            _raw_insert(conn, "users", id=f"adv-{tid}", username=f"adv-{tid}", tenant_id=tid, role="advisor")
            _raw_insert(conn, "clients", id=f"k-{tid}", client_number=f"N-{tid}", tenant_id=tid,
                        advisor_id=f"adv-{tid}", first_name="Geheimname")
    with Session(bind=engine) as session:
        from services import machine_auth

        machine_auth.register_machine_client(session, tenant_id="t-a", client_id="crm-a", display_name="CRM",
                                             scopes=["events:manage"], requested_by="ops-1", approved_by="sec-1")
        session.commit()
        yield session
    engine.dispose()


def _log(db, table="clients", action="UPDATE", record="k-t-a", tenant="t-a"):
    from services.audit import log

    log(db, user_id=f"adv-{tenant}", user_name="Berater", table_name=table, record_id=record, action=action,
        field_name="first_name", new_value="Geheimname", client_id=record, tenant_id=tenant)


def _subscribe(db, types=("client.updated",), url="https://crm.bank.example/ares"):
    """Abonnement nur per Vier-Augen-Entscheid zweier angemeldeter Personen."""
    db.commit()
    result = approve_action(lambda: Session(bind=db.get_bind()), "webhook_subscribe",
                            {"source_client_id": "crm-a", "target_url": url, "event_types": list(types)})
    db.expire_all()
    return db.get(ev.EventSubscription, result["subscription_id"])


# --- Konfiguration --------------------------------------------------------------

BASE = {"server_profile": True, "process_role": "web", "database_url": "postgresql+psycopg://a@127.0.0.1/a",
        "deployment_mode": "single_company", "db_pool_size": 1, "db_max_overflow": 0,
        "db_connect_timeout_seconds": 1, "db_statement_timeout_ms": 1, "db_lock_timeout_ms": 1,
        "db_idle_in_transaction_timeout_ms": 1, "db_rls_trust_role": "ares_runtime", "erasure_journal_dir": "/var/lib/ares/erasure-journal",
        "erasure_journal_key": "a2FuYXJpZW4tam91cm5hbC1zY2hsdWVzc2VsLTAwMDAwMDAx", "erasure_journal_head_dir": "/var/lib/ares/erasure-head",
        "kek_provider": "local",
        "kek_local_keyring": '{"t1": "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8="}', "kek_current_version": "t1"}


@pytest.mark.parametrize("override,code", [
    ({"server_profile": False, "process_role": "all"}, "EVENTS_SERVER_PROFILE_REQUIRED"),
    ({"events_signature_mode": "hmac"}, "WEBHOOK_SIGNATURE_MODE_UNAPPROVED"),
    ({"events_signing_key": ""}, "WEBHOOK_SIGNATURE_MODE_UNAPPROVED"),
    ({"events_target_allowlist": ""}, "WEBHOOK_TARGET_NOT_ALLOWED"),
    ({"events_target_allowlist": "10.0.0.1"}, "WEBHOOK_TARGET_NOT_ALLOWED"),
    ({"events_retry_schedule_seconds": ""}, "WEBHOOK_DELIVERY_POLICY_MISSING"),
    ({"events_retry_schedule_seconds": "10,x"}, "WEBHOOK_DELIVERY_POLICY_MISSING"),
    ({"events_disable_after_failures": None}, "WEBHOOK_DELIVERY_POLICY_MISSING"),
    ({"events_delivery_timeout_seconds": 120}, "WEBHOOK_DELIVERY_POLICY_MISSING"),
    ({"events_replay_tolerance_seconds": None}, "WEBHOOK_REPLAY_POLICY_MISSING"),
])
def test_events_refuse_start_without_institute_values(override, code):
    values = {**BASE, **EVENT_VALUES, **override}
    with pytest.raises(ValidationError) as exc:
        Settings(_env_file=None, **values)
    assert code in str(exc.value)


def test_complete_event_configuration_is_accepted_and_default_is_off():
    assert Settings(_env_file=None, **BASE, **EVENT_VALUES).events_enabled
    assert Settings(_env_file=None).events_enabled is False


# --- Outbox ---------------------------------------------------------------------

def test_outbox_rows_come_from_the_audit_chain_without_values(db):
    _log(db)
    _log(db, table="clients", action="EXPORT")  # nicht freigegeben
    _log(db, table="users", action="UPDATE")  # nicht freigegeben
    db.commit()
    rows = db.execute(text("SELECT event_type, object_type, object_id, tenant_id, audit_hash FROM event_outbox")).all()
    assert [tuple(r[:4]) for r in rows] == [("client.updated", "clients", "k-t-a", "t-a")]
    audit_hash = db.execute(text("SELECT integrity_hash FROM audit_log WHERE action = 'UPDATE' "
                                 "AND table_name = 'clients'")).scalar()
    assert rows[0][4] == audit_hash
    event = db.query(ev.EventOutbox).one()
    body = json.loads(ev.event_body(event))
    assert set(body) == {"id", "type", "timestamp", "data"}
    assert set(body["data"]) == {"object_type", "object_id", "audit_hash"}
    assert "Geheimname" not in ev.event_body(event).decode()


def test_no_outbox_when_disabled_or_without_tenant_and_rollback_removes_it(db, monkeypatch):
    _log(db)
    db.rollback()
    assert db.execute(text("SELECT count(*) FROM event_outbox")).scalar() == 0
    monkeypatch.setattr(settings, "events_enabled", False)
    _log(db)
    db.commit()
    assert db.execute(text("SELECT count(*) FROM event_outbox")).scalar() == 0


# --- Signatur -------------------------------------------------------------------

def test_signature_roundtrip_and_rejections(events_on):
    body = b'{"id":"e1"}'
    ts = int(time.time())
    headers = {"webhook-id": "e1", "webhook-timestamp": str(ts), "webhook-signature": ev.sign("e1", ts, body)}
    public = ev.public_key_text()
    assert headers["webhook-signature"].startswith("v1a,")
    assert ev.verify(public, headers, body, tolerance_seconds=300)
    assert not ev.verify(public, headers, body + b" ", tolerance_seconds=300)
    assert not ev.verify(public, {**headers, "webhook-id": "e2"}, body, tolerance_seconds=300)
    assert not ev.verify(public, headers, body, tolerance_seconds=300, now=ts + 301)
    other = ev.public_key_text(Ed25519PrivateKey.generate())
    assert not ev.verify(other, headers, body, tolerance_seconds=300)
    assert not ev.verify(public, {**headers, "webhook-signature": "v1,abc"}, body, tolerance_seconds=300)
    keys = ev.signing_keys()
    assert keys["keys"] == [{"kid": "k2026", "alg": "Ed25519", "public_key": public}]
    assert keys["tolerance_seconds"] == 300 and keys["signature_scheme"] == "standard-webhooks-v1a"


# --- Ziel -----------------------------------------------------------------------

@pytest.mark.parametrize("url", [
    "http://crm.bank.example/x", "https://crm.bank.example:8443/x", "https://user:pw@crm.bank.example/x",
    "https://evil.example/x", "https://crm.bank.example.evil.example/x", "https://8.8.8.8/x",
    "https://crm.bank.example/x#frag", "ftp://crm.bank.example/x",
])
def test_target_structure_and_allowlist(events_on, url):
    with pytest.raises(DomainError) as exc:
        ev.check_target_url(url)
    assert exc.value.reason_code == "WEBHOOK_TARGET_NOT_ALLOWED"


@pytest.mark.parametrize("addresses", [("10.0.0.5",), ("8.8.8.8", "127.0.0.1"), ("169.254.169.254",), ("::1",), ()])
def test_target_must_resolve_only_to_public_addresses(addresses):
    with pytest.MonkeyPatch.context() as mp:
        for key, value in EVENT_VALUES.items():
            mp.setattr(settings, key, value, raising=False)
        with pytest.raises(DomainError):
            ev.resolve_target("https://crm.bank.example/ares", _resolver(*addresses))


def test_public_target_is_pinned_and_tls_checks_the_hostname(events_on, monkeypatch):
    target = ev.resolve_target("https://crm.bank.example/ares?x=1", _resolver("8.8.8.8"))
    assert (target.host, target.path, target.address) == ("crm.bank.example", "/ares?x=1", "8.8.8.8")
    seen = {}

    class _Sock:
        def close(self):
            pass

    monkeypatch.setattr(socket, "create_connection", lambda address, timeout: seen.setdefault("addr", address) and _Sock())

    class _Ctx:
        def wrap_socket(self, sock, server_hostname):
            seen["sni"] = server_hostname
            raise OSError("stop")

    connection = ev._PinnedHTTPSConnection(target, 1.0)
    connection._context = _Ctx()
    with pytest.raises(OSError):
        connection.connect()
    assert seen == {"addr": ("8.8.8.8", 443), "sni": "crm.bank.example"}


def test_real_classification_of_addresses():
    assert ev._public.__module__  # Attrappe nur in Fixtures
    from services.event_delivery import _public as real
    assert not real("10.1.2.3") and not real("127.0.0.1") and not real("169.254.1.1") and not real("::1")
    assert real("8.8.8.8")


# --- Zustellung -----------------------------------------------------------------

class Sender:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, target, headers, body, timeout):
        self.calls.append((target, headers, body, timeout))
        result = self.responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def _deliveries(db):
    return db.execute(text("SELECT status, attempts, next_attempt_at FROM event_deliveries")).all()


def _attempts(db):
    return [tuple(r) for r in db.execute(text(
        "SELECT attempt_no, target_host, status_code, outcome, error_class FROM event_delivery_attempts "
        "ORDER BY attempt_no"))]


def test_planning_matches_tenant_type_and_subscription_start(db):
    _log(db, tenant="t-a")  # vor dem Abonnement -> nicht nachgeliefert
    db.commit()
    time.sleep(0.01)
    _subscribe(db)
    _log(db, tenant="t-a")
    _log(db, table="mandates", action="CREATE", record="m-1", tenant="t-a")  # anderer Typ
    _log(db, tenant="t-b", record="k-t-b")  # anderer Mandant
    db.commit()
    assert ev.plan_deliveries(db) == 1
    assert ev.plan_deliveries(db) == 0  # idempotent
    db.commit()


def test_successful_delivery_is_signed_and_audited(db):
    _subscribe(db)
    _log(db)
    db.commit()
    ev.plan_deliveries(db)
    db.commit()
    sender = Sender(204)
    assert ev.dispatch_due(db, sender=sender, resolver=_resolver("8.8.8.8")) == {"delivered": 1, "retry": 0, "dead": 0}
    target, headers, body, timeout = sender.calls[0]
    assert target.address == "8.8.8.8" and timeout == 5.0
    assert ev.verify(ev.public_key_text(), headers, body, tolerance_seconds=300)
    assert [r[0] for r in _deliveries(db)] == ["delivered"]
    assert _attempts(db) == [(1, "crm.bank.example", 204, "delivered", None)]


def test_failures_retry_with_jitter_then_dead_letter_and_disable(db):
    sub = _subscribe(db)
    _log(db)
    db.commit()
    now = 1_000_000
    ev.plan_deliveries(db, now=now)
    db.commit()
    sender = Sender(500, socket.timeout(), 302)
    assert ev.dispatch_due(db, now=now, sender=sender, resolver=_resolver("8.8.8.8"))["retry"] == 1
    status, attempts, next_at = _deliveries(db)[0]
    assert (status, attempts) == ("pending", 1) and 8 <= next_at - now <= 12
    assert ev.dispatch_due(db, now=next_at, sender=sender, resolver=_resolver("8.8.8.8"))["retry"] == 1
    status, attempts, next_at2 = _deliveries(db)[0]
    assert 48 <= next_at2 - next_at <= 72
    assert ev.dispatch_due(db, now=next_at2, sender=sender, resolver=_resolver("8.8.8.8"))["dead"] == 1
    assert _attempts(db) == [(1, "crm.bank.example", 500, "retry", "http_500"),
                             (2, "crm.bank.example", None, "retry", "timeout"),
                             (3, "crm.bank.example", 302, "dead", "redirect_refused")]
    db.refresh(sub)
    assert (sub.status, sub.disabled_reason, sub.consecutive_failures) == ("disabled", "failure_threshold", 3)


def test_target_resolving_privately_kills_delivery_and_disables_subscription(db):
    sub = _subscribe(db)
    _log(db)
    db.commit()
    ev.plan_deliveries(db)
    db.commit()
    sender = Sender()
    assert ev.dispatch_due(db, sender=sender, resolver=_resolver("10.0.0.7"))["dead"] == 1
    assert sender.calls == []
    db.refresh(sub)
    assert (sub.status, sub.disabled_reason) == ("disabled", "target_refused")
    assert _attempts(db) == [(1, "crm.bank.example", None, "refused", "target_refused")]


def test_success_resets_the_failure_counter(db):
    sub = _subscribe(db)
    _log(db)
    db.commit()
    ev.plan_deliveries(db)
    db.commit()
    sender = Sender(503, 200)
    ev.dispatch_due(db, now=int(time.time()) + 1, sender=sender, resolver=_resolver("8.8.8.8"))
    ev.dispatch_due(db, now=int(time.time()) + 10_000, sender=sender, resolver=_resolver("8.8.8.8"))
    db.refresh(sub)
    assert (sub.consecutive_failures, sub.status) == (0, "active")


@pytest.mark.parametrize("table", ["event_outbox", "event_delivery_attempts"])
def test_outbox_and_delivery_audit_are_immutable(db, table):
    _subscribe(db)
    _log(db)
    db.commit()
    ev.plan_deliveries(db)
    db.commit()
    ev.dispatch_due(db, sender=Sender(200), resolver=_resolver("8.8.8.8"))
    with pytest.raises(Exception, match="immutable|evidence"):
        db.execute(text(f"UPDATE {table} SET created_at = 'x'" if table == "event_outbox"
                        else f"UPDATE {table} SET outcome = 'retry'"))
    db.rollback()
    with pytest.raises(Exception, match="immutable|evidence"):
        db.execute(text(f"DELETE FROM {table}"))
    db.rollback()


# --- Abonnements ----------------------------------------------------------------

def test_subscription_rules(db):
    from models.users import User
    from services import dual_control
    from tests.test_h226_dual_control import ensure_officers

    ensure_officers(db)
    db.commit()
    officer = db.get(User, "officer-a-t-a")
    for params in ({"target_url": "http://crm.bank.example/x"}, {"target_url": "https://other.example/x"},
                   {"event_types": ["client.read"]}, {"source_client_id": "crm-fremd"}):
        full = {"source_client_id": "crm-a", "target_url": "https://crm.bank.example/x",
                "event_types": ["client.updated"], **params}
        with pytest.raises(DomainError):
            dual_control.create_request(db, officer, "webhook_subscribe", full)
        db.rollback()


def test_subscription_needs_two_authenticated_people(db):
    """C-H270-01: ein Antrag (Person A, angemeldet) bewirkt nichts; dieselbe
    Person kann nicht freigeben; erst Person B aktiviert. Die Zeile bindet
    beide Benutzer."""
    from models.users import User
    from services import dual_control
    from tests.test_h226_dual_control import ensure_officers

    ensure_officers(db)
    db.commit()
    request = ev.create_subscription(db, db.get(User, "officer-a-t-a"), source_client_id="crm-a",
                                     target_url="https://crm.bank.example/x", event_types=["client.updated"])
    db.commit()
    assert db.query(ev.EventSubscription).count() == 0
    with pytest.raises(DomainError) as same:
        dual_control.approve_request(db, db.get(User, "officer-a-t-a"), request.id)
    assert same.value.reason_code == "DUAL_CONTROL_SAME_PERSON"
    db.rollback()
    _request, result = dual_control.approve_request(db, db.get(User, "officer-b-t-a"), request.id)
    db.commit()
    row = db.get(ev.EventSubscription, result["subscription_id"])
    assert (row.status, row.requested_by, row.approved_by) == ("active", "officer-a-t-a", "officer-b-t-a")


def test_reactivation_after_automatic_shutdown_needs_a_new_decision(db):
    """C-H270-01: Abschalten sofort; Wieder-Aktivieren nur per neuem
    Vier-Augen-Entscheid -- nie direkt, nie durch eine Person allein."""
    sub = _subscribe(db)
    ev.set_subscription_status(db, sub, "disabled", "failure_threshold")
    db.commit()
    with pytest.raises(DomainError) as direct:
        ev.set_subscription_status(db, sub, "active")
    assert direct.value.reason_code == "DUAL_CONTROL_NOT_APPROVED"
    db.rollback()
    approve_action(lambda: Session(bind=db.get_bind()), "webhook_reactivate", {"subscription_id": sub.id})
    db.expire_all()
    assert (sub.status, sub.disabled_reason, sub.consecutive_failures) == ("active", None, 0)


def test_reactivation_is_bound_to_the_state_it_was_requested_for(db):
    """Aendert sich das Abonnement zwischen Antrag und Freigabe (z. B. erneut
    abgeschaltet mit anderem Grund), sperrt die Freigabe (Stand-Bindung)."""
    from models.users import User
    from services import dual_control
    from tests.test_h226_dual_control import ensure_officers

    sub = _subscribe(db)
    ev.set_subscription_status(db, sub, "disabled", "failure_threshold")
    db.commit()
    ensure_officers(db)
    db.commit()
    request = dual_control.create_request(db, db.get(User, "officer-a-t-a"), "webhook_reactivate",
                                          {"subscription_id": sub.id})
    db.commit()
    sub.updated_at = "2099-01-01T00:00:00.000Z"  # z. B. erneut abgeschaltet
    ev.set_subscription_status(db, sub, "disabled", "operator")
    db.commit()
    with pytest.raises(DomainError) as exc:
        dual_control.approve_request(db, db.get(User, "officer-b-t-a"), request.id)
    assert exc.value.reason_code == "DUAL_CONTROL_STATE_CHANGED"
    db.rollback()
    db.expire_all()
    assert sub.status == "disabled"


def test_operator_cli_lists_and_disables_but_never_adds_or_activates(db, monkeypatch, capsys):
    import database
    from scripts import event_subscriptions as cli

    sub = _subscribe(db)
    monkeypatch.setattr(database, "SessionLocal", lambda: Session(bind=db.get_bind()))
    for argv in (["add", "--tenant", "t-a", "--client-id", "crm-a", "--url", "https://hooks.bank.example/e",
                  "--type", "client.updated", "--requested-by", "ops-1", "--approved-by", "sec-1"],
                 ["status", "--id", sub.id, "--set", "active"]):
        with pytest.raises(SystemExit):
            cli.main(argv)
    capsys.readouterr()
    assert cli.main(["status", "--id", sub.id, "--set", "disabled"]) == 0
    assert json.loads(capsys.readouterr().out)["disabled_reason"] == "operator"


def test_egress_channel_takes_the_allowlist(events_on):
    from services import egress_manifest

    manifest = egress_manifest.load_manifest()
    assert egress_manifest.manifest_problems(manifest, check_files=False) == []
    channel = next(c for c in egress_manifest.channels(manifest) if c["id"] == "operator.event_delivery")
    assert egress_manifest.channel_hosts(channel, settings) == ["crm.bank.example", "hooks.bank.example"]


def test_actions_without_tenant_emit_nothing_and_never_fail(db):
    from services.audit import log

    log(db, user_id="system-ohne-konto", user_name="System", table_name="clients", record_id="k-x",
        action="UPDATE")
    db.commit()
    assert db.execute(text("SELECT count(*) FROM audit_log WHERE record_id = 'k-x'")).scalar() == 1
    assert db.execute(text("SELECT count(*) FROM event_outbox")).scalar() == 0


def test_unexpected_sender_error_counts_as_failure_and_keeps_the_cycle_alive(db):
    _subscribe(db)
    _log(db)
    db.commit()
    ev.plan_deliveries(db)
    db.commit()
    assert ev.dispatch_due(db, sender=Sender(ValueError("kaputt")), resolver=_resolver("8.8.8.8"))["retry"] == 1
    assert _attempts(db) == [(1, "crm.bank.example", None, "retry", "unexpected")]
