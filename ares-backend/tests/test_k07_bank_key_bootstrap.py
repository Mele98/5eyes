"""K-07 (Kaeuferpruefung H-282): Erstinstallation beim Institut mit HSM.

Befund: Der Web-Prozess startet im Serverprofil erst, wenn die aktuelle
Schluesselversion registriert ist (``KEK_VERSION_UNREGISTERED``). Registriert
wurde ausschliesslich ueber den Vier-Augen-Antrag ``kek_version_register``
zweier **angemeldeter** Personen -- den es nur ueber den laufenden Web-Prozess
gibt. Auf einer leeren Datenbank existiert zudem kein einziges Konto. Die
uebrigen Tests legen die beiden Personen direkt in der Datenbank an bzw. nutzen
den Software-Schluesselbund ohne Registrierungspflicht und bemerken das nicht.

Hier laeuft der Weg des Betriebs: leere Datenbank -> Migrator -> HSM
(nachgestellt, registrierungspflichtig) -> Web bereit, ohne ein einziges
vorab angelegtes Konto. Belegt ausserdem:

* die Erstregistrierung verlangt zwei verschiedene Betriebspersonen mit je
  eigenem Code in zwei getrennten Aufrufen (Code nur aus der Umgebung);
* sie sperrt dauerhaft, sobald irgendeine Schluesselversion registriert ist;
* jede weitere Version (Rotation) braucht unveraendert den Vier-Augen-Entscheid
  zweier angemeldeter Personen; die Erstregistrierung ist ueber die Web-Dienste
  weder zu beantragen noch freizugeben, und ``register`` vollzieht sie nicht.

Live gegen PostgreSQL (Schema-Owner, App-Rolle, RLS): ``test_postgres_k07_*``.
"""
from __future__ import annotations

import base64
import hashlib
import json

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

import models  # noqa: F401  (alle Tabellen registrieren)
from config import settings
from core import kek_provider
from core.kek_provider import KekProviderError, KeyContext, unwrap_key, wrap_key
from core.reason_codes import DomainError
from models.review import AuditLog
from models.integration import DualControlRequest, KekKeyVersion
from models.users import User
from scripts import kek_versions
from services import dual_control, server_profile
from tests.test_h226_b2c_kek_identity import _Hsm
from tests.test_h226_dual_control import POLICY, ensure_officers

K1 = base64.b64encode(b"\x01" * 32).decode()
K2 = base64.b64encode(b"\x02" * 32).decode()
CODE_A = "code-a-" + "a" * 40
CODE_B = "code-b-" + "b" * 40
CODE_C = "code-c-" + "c" * 40


def _digest(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


BOOTSTRAP_POLICY = json.dumps({"request_ttl_seconds": 900, "operators": {
    "betrieb-a": _digest(CODE_A), "betrieb-b": _digest(CODE_B), "betrieb-c": _digest(CODE_C)}})


def _code(exc: pytest.ExceptionInfo) -> str:
    return str(exc.value.reason_code)


@pytest.fixture()
def first_install(tmp_path, monkeypatch):
    """Leere Datenbank, Serverprofil, nachgestelltes HSM (registrierungspflichtig).
    Der Migrator hat das Schema angelegt -- sonst nichts: kein Konto, keine
    Unternehmensidentitaet, keine Schluesselversion."""
    monkeypatch.setattr(kek_provider, "LocalKeyringProvider", _Hsm)
    monkeypatch.setattr(kek_provider, "_CACHE", {})
    monkeypatch.setattr(settings, "kek_provider", "local", raising=False)
    monkeypatch.setattr(settings, "kek_local_keyring", json.dumps({"v1": K1, "v2": K2}), raising=False)
    monkeypatch.setattr(settings, "kek_current_version", "v1", raising=False)
    monkeypatch.setattr(settings, "server_profile", True, raising=False)
    monkeypatch.setattr(settings, "dual_control_policy", POLICY, raising=False)
    monkeypatch.setenv(kek_versions.BOOTSTRAP_POLICY_ENV, BOOTSTRAP_POLICY)
    monkeypatch.delenv(kek_versions.BOOTSTRAP_CODE_ENV, raising=False)
    # Web-Startpruefung: Schema-Revision und RLS sind PostgreSQL-Sache (live
    # belegt); hier zaehlen Register, Pruefumschlag und Verpackprobe.
    monkeypatch.setattr(server_profile, "database_healthcheck", lambda db: None)
    monkeypatch.setattr(server_profile, "verify_postgres_rls_without_ddl", lambda engine: [])
    engine = create_engine(f"sqlite:///{tmp_path / 'k07.db'}")
    server_profile.init_db(engine)  # der DDL-Pfad des Migrators
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(kek_versions, "_session", lambda: factory())
    yield factory
    engine.dispose()


def _cli(monkeypatch, capsys, code, *argv):
    """Ein Aufruf der Betreiber-CLI; der Code kommt nur aus der Umgebung."""
    if code is None:
        monkeypatch.delenv(kek_versions.BOOTSTRAP_CODE_ENV, raising=False)
    else:
        monkeypatch.setenv(kek_versions.BOOTSTRAP_CODE_ENV, code)
    capsys.readouterr()
    status = kek_versions.main(list(argv))
    out = capsys.readouterr().out
    monkeypatch.delenv(kek_versions.BOOTSTRAP_CODE_ENV, raising=False)
    return status, json.loads(out), out


def _bootstrap(monkeypatch, capsys):
    status, requested, _ = _cli(monkeypatch, capsys, CODE_A, "bootstrap-request", "--operator", "betrieb-a")
    assert status == 0, requested
    status, row, out = _cli(monkeypatch, capsys, CODE_B, "bootstrap-approve", "--request-id",
                            requested["request_id"], "--operator", "betrieb-b")
    assert status == 0, row
    return requested, row, out


def _web_start(factory):
    """Startpruefung von Web und Worker in einem frischen Prozess."""
    kek_provider._CACHE.clear()
    server_profile.verify_server_schema(factory.kw["bind"])


# ---------------------------------------------------------------------------
# Der Befund und der Weg hinaus
# ---------------------------------------------------------------------------

def test_first_install_deadlock_web_cannot_start_and_nobody_can_request(first_install):
    """Reproduktion: Ohne Schluesselversion kein Web; ohne Web (und ohne ein
    einziges Konto) kein Vier-Augen-Antrag; ohne Antrag keine Schluesselversion."""
    with pytest.raises(KekProviderError) as exc:
        _web_start(first_install)
    assert _code(exc) == "KEK_VERSION_UNREGISTERED"
    with first_install() as db:
        assert db.query(User).count() == 0 and db.query(KekKeyVersion).count() == 0
        assert db.query(DualControlRequest).count() == 0
        with pytest.raises(KekProviderError) as exc:  # auch der Migrator sperrt vor den Schluesseln
            server_profile.verify_kek_versions(db)
        assert _code(exc) == "KEK_VERSION_UNREGISTERED"
    assert kek_versions.main(["register", "--request-id", "es-gibt-keinen"]) == 2


def test_empty_database_to_hsm_to_web_ready(first_install, monkeypatch, capsys):
    """Leere Datenbank -> Erstregistrierung durch zwei Betriebspersonen -> Web
    und Migrator laufen; der Provider verpackt erst danach."""
    provider = kek_provider.current_provider()
    with pytest.raises(KekProviderError):
        wrap_key(provider, b"k" * 32, KeyContext("client_pii_key", "c1"))
    requested, row, out = _bootstrap(monkeypatch, capsys)
    assert row["provider_identity"] == "pkcs11:TEST-0001" and row["version"] == "v1"
    assert (row["requested_by"], row["approved_by"]) == ("bootstrap:betrieb-a", "bootstrap:betrieb-b")
    assert row["request_id"] == requested["request_id"]
    for secret in (CODE_A, CODE_B, K1, "akw1."):
        assert secret not in out and secret not in json.dumps(requested)
    _web_start(first_install)  # frischer Prozess: Pruefumschlag oeffnet sich, Probe laeuft
    with first_install() as db:
        assert server_profile.verify_kek_versions(db) == ["v1"]
    provider = kek_provider.current_provider()
    ctx = KeyContext("client_pii_key", "c1")
    assert unwrap_key(provider, wrap_key(provider, b"k" * 32, ctx), ctx) == b"k" * 32


def test_bootstrap_is_evidence_bound_and_audited(first_install, monkeypatch, capsys):
    requested, _row, _out = _bootstrap(monkeypatch, capsys)
    with first_install() as db:
        request = db.get(DualControlRequest, requested["request_id"])
        assert (request.action, request.status, request.subject_ref) == ("kek_version_bootstrap", "approved",
                                                                         "kek:v1")
        assert json.loads(request.payload) == {"provider_identity": "pkcs11:TEST-0001", "version": "v1"}
        assert (request.requested_person, request.decided_person) == ("bootstrap:betrieb-a", "bootstrap:betrieb-b")
        entries = db.query(AuditLog).filter(AuditLog.record_id == request.id).order_by(AuditLog.sequence).all()
        assert [(e.action, e.field_name, e.user_id) for e in entries] == [
            ("CREATE", "kek_version_bootstrap:request", "bootstrap:betrieb-a"),
            ("APPROVE", "kek_version_bootstrap:approve", "bootstrap:betrieb-b")]
        stored = " ".join(str(v) for v in db.execute(text("SELECT * FROM kek_key_versions")).one())
        stored += request.payload + " ".join(str(e.new_value) for e in entries)
    for secret in (CODE_A, CODE_B, _digest(CODE_A), _digest(CODE_B), K1):
        assert secret not in stored


# ---------------------------------------------------------------------------
# Einmaligkeit
# ---------------------------------------------------------------------------

def test_second_bootstrap_is_refused_forever(first_install, monkeypatch, capsys):
    # Ein zweiter, noch offener Antrag aus der Zeit vor der Registrierung:
    status, leftover, _ = _cli(monkeypatch, capsys, CODE_C, "bootstrap-request", "--operator", "betrieb-c")
    assert status == 0
    _bootstrap(monkeypatch, capsys)
    for code, argv in ((CODE_A, ("bootstrap-request", "--operator", "betrieb-a")),
                       (CODE_B, ("bootstrap-approve", "--request-id", leftover["request_id"], "--operator",
                                 "betrieb-b"))):
        status, out, _ = _cli(monkeypatch, capsys, code, *argv)
        assert status == 2 and out == {"error": "KEK_VERSION_ALREADY_REGISTERED"}
    # Auch fuer eine andere Version (Rotation) und ein anderes Token (Identitaet):
    monkeypatch.setattr(kek_provider, "_CACHE", {})
    monkeypatch.setattr(settings, "kek_current_version", "v2", raising=False)
    monkeypatch.setattr(_Hsm, "identity", "pkcs11:ANDERES-TOKEN")
    status, out, _ = _cli(monkeypatch, capsys, CODE_A, "bootstrap-request", "--operator", "betrieb-a")
    assert status == 2 and out == {"error": "KEK_VERSION_ALREADY_REGISTERED"}
    with first_install() as db:
        assert db.query(KekKeyVersion).count() == 1


def test_rotation_still_needs_two_authenticated_people(first_install, monkeypatch, capsys):
    """Nach der Erstregistrierung gilt fuer jede weitere Version allein der
    Vier-Augen-Entscheid zweier angemeldeter Personen."""
    requested, _row, _out = _bootstrap(monkeypatch, capsys)
    monkeypatch.setattr(kek_provider, "_CACHE", {})
    monkeypatch.setattr(settings, "kek_current_version", "v2", raising=False)
    with pytest.raises(KekProviderError) as exc:
        _web_start(first_install)
    assert _code(exc) == "KEK_VERSION_UNREGISTERED"
    # Der freigegebene Erstantrag laesst sich nicht noch einmal vollziehen:
    status, out, _ = _cli(monkeypatch, capsys, None, "register", "--request-id", requested["request_id"])
    assert status == 2 and out == {"error": "DUAL_CONTROL_REQUEST_UNKNOWN"}
    with first_install() as db:
        ensure_officers(db, "main")
        db.commit()
        officer_a, officer_b = db.get(User, "officer-a-main"), db.get(User, "officer-b-main")
        request = dual_control.create_request(db, officer_a, "kek_version_register", {"version": "v2"})
        db.commit()
        with pytest.raises(DomainError) as pending:  # ohne Freigabe nichts
            kek_versions.register_kek_version(db, request.id)
        assert _code(pending) == "DUAL_CONTROL_NOT_APPROVED"
        db.rollback()
        with pytest.raises(DomainError) as same:
            dual_control.approve_request(db, officer_a, request.id)
        assert _code(same) == "DUAL_CONTROL_SAME_PERSON"
        db.rollback()
        dual_control.approve_request(db, officer_b, request.id)
        db.commit()
        row = kek_versions.register_kek_version(db, request.id)
        db.commit()
        assert (row.version, row.requested_by, row.approved_by) == ("v2", "officer-a-main", "officer-b-main")
    _web_start(first_install)


def test_bootstrap_action_does_not_exist_for_the_web_services(first_install, monkeypatch, capsys):
    """Ueber die Vier-Augen-Dienste des Web-Prozesses laesst sich die
    Erstregistrierung weder beantragen noch freigeben oder ablehnen."""
    assert kek_versions.BOOTSTRAP_ACTION not in dual_control.ACTIONS
    status, pending, _ = _cli(monkeypatch, capsys, CODE_A, "bootstrap-request", "--operator", "betrieb-a")
    assert status == 0
    with first_install() as db:
        ensure_officers(db, "main")
        db.commit()
        officer = db.get(User, "officer-b-main")
        for call in (lambda: dual_control.create_request(db, officer, "kek_version_bootstrap", {"version": "v1"}),
                     lambda: dual_control.approve_request(db, officer, pending["request_id"]),
                     lambda: dual_control.reject_request(db, officer, pending["request_id"])):
            with pytest.raises(DomainError) as exc:
                call()
            assert _code(exc) == "DUAL_CONTROL_ACTION_UNKNOWN"
            db.rollback()
        assert db.get(DualControlRequest, pending["request_id"]).status == "pending"
        assert db.query(KekKeyVersion).count() == 0
        # Und umgekehrt: ein Antrag angemeldeter Personen ist kein Erstantrag.
        web = dual_control.create_request(db, db.get(User, "officer-a-main"), "kek_version_register",
                                          {"version": "v1"})
        db.commit()
    status, out, _ = _cli(monkeypatch, capsys, CODE_B, "bootstrap-approve", "--request-id", web.id, "--operator",
                          "betrieb-b")
    assert status == 2 and out == {"error": "DUAL_CONTROL_REQUEST_UNKNOWN"}


# ---------------------------------------------------------------------------
# Zwei Personen, je eigener Code
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(("operator", "code", "expected"), [
    ("betrieb-a", CODE_A, "DUAL_CONTROL_SAME_PERSON"),          # dieselbe Person gibt sich selbst frei
    ("betrieb-b", CODE_A, "DUAL_CONTROL_ACTOR_NOT_ELIGIBLE"),   # fremder Name mit dem eigenen Code
    ("betrieb-b", "falsch-" + "x" * 40, "DUAL_CONTROL_ACTOR_NOT_ELIGIBLE"),
    ("betrieb-b", None, "DUAL_CONTROL_ACTOR_NOT_ELIGIBLE"),     # ohne Code
    ("erfunden", CODE_B, "DUAL_CONTROL_ACTOR_NOT_ELIGIBLE"),
])
def test_approval_needs_another_operator_with_the_own_code(first_install, monkeypatch, capsys, operator, code,
                                                           expected):
    status, requested, _ = _cli(monkeypatch, capsys, CODE_A, "bootstrap-request", "--operator", "betrieb-a")
    assert status == 0
    status, out, _ = _cli(monkeypatch, capsys, code, "bootstrap-approve", "--request-id",
                          requested["request_id"], "--operator", operator)
    assert status == 2 and out == {"error": expected}
    with first_install() as db:
        assert db.query(KekKeyVersion).count() == 0
        assert db.get(DualControlRequest, requested["request_id"]).status == "pending"
    with pytest.raises(KekProviderError):
        _web_start(first_install)


def test_the_cli_takes_no_code_and_no_second_name_as_argument(first_install, monkeypatch, capsys):
    for argv in (["bootstrap-request", "--operator", "betrieb-a", "--code", CODE_A],
                 ["bootstrap-request", "--operator", "betrieb-a", "--approved-by", "betrieb-b"],
                 ["bootstrap-approve", "--operator", "betrieb-b"],
                 ["bootstrap", "--operator-a", "betrieb-a", "--operator-b", "betrieb-b"]):
        with pytest.raises(SystemExit):
            kek_versions.main(argv)
    capsys.readouterr()
    with first_install() as db:
        assert db.query(DualControlRequest).count() == 0


def test_short_codes_are_refused_even_if_the_policy_lists_them(first_install, monkeypatch, capsys):
    weak = json.dumps({"request_ttl_seconds": 900, "operators": {"betrieb-a": _digest("kurz"),
                                                                 "betrieb-b": _digest(CODE_B)}})
    monkeypatch.setenv(kek_versions.BOOTSTRAP_POLICY_ENV, weak)
    status, out, _ = _cli(monkeypatch, capsys, "kurz", "bootstrap-request", "--operator", "betrieb-a")
    assert status == 2 and out == {"error": "DUAL_CONTROL_ACTOR_NOT_ELIGIBLE"}


@pytest.mark.parametrize("policy", [
    None,
    "kein json",
    json.dumps({"operators": {"betrieb-a": _digest(CODE_A), "betrieb-b": _digest(CODE_B)}}),
    json.dumps({"request_ttl_seconds": 0, "operators": {"betrieb-a": _digest(CODE_A),
                                                         "betrieb-b": _digest(CODE_B)}}),
    json.dumps({"request_ttl_seconds": 900, "operators": {"betrieb-a": _digest(CODE_A)}}),
    # zwei Namen, ein Code = eine Person:
    json.dumps({"request_ttl_seconds": 900, "operators": {"betrieb-a": _digest(CODE_A),
                                                           "betrieb-b": _digest(CODE_A)}}),
    json.dumps({"request_ttl_seconds": 900, "operators": {"betrieb-a": CODE_A, "betrieb-b": CODE_B}}),
])
def test_without_a_complete_institute_rule_nothing_is_bootstrapped(first_install, monkeypatch, capsys, policy):
    if policy is None:
        monkeypatch.delenv(kek_versions.BOOTSTRAP_POLICY_ENV)
    else:
        monkeypatch.setenv(kek_versions.BOOTSTRAP_POLICY_ENV, policy)
    status, out, _ = _cli(monkeypatch, capsys, CODE_A, "bootstrap-request", "--operator", "betrieb-a")
    assert status == 2 and out == {"error": "KEY_DUAL_CONTROL_UNDEFINED"}
    with first_install() as db:
        assert db.query(DualControlRequest).count() == 0


def test_expired_changed_or_withdrawn_requests_are_refused(first_install, monkeypatch, capsys):
    status, requested, _ = _cli(monkeypatch, capsys, CODE_A, "bootstrap-request", "--operator", "betrieb-a")
    assert status == 0
    approve = ("bootstrap-approve", "--request-id", requested["request_id"], "--operator", "betrieb-b")
    # Zwischen Antrag und Freigabe wurde die Version umgestellt:
    monkeypatch.setattr(kek_provider, "_CACHE", {})
    monkeypatch.setattr(settings, "kek_current_version", "v2", raising=False)
    status, out, _ = _cli(monkeypatch, capsys, CODE_B, *approve)
    assert status == 2 and out == {"error": "DUAL_CONTROL_STATE_CHANGED"}
    monkeypatch.setattr(kek_provider, "_CACHE", {})
    monkeypatch.setattr(settings, "kek_current_version", "v1", raising=False)
    # ... oder das Token getauscht (andere Identitaet):
    with monkeypatch.context() as swapped:
        swapped.setattr(_Hsm, "identity", "pkcs11:ANDERES-TOKEN")
        swapped.setattr(kek_provider, "_CACHE", {})
        status, out, _ = _cli(swapped, capsys, CODE_B, *approve)
        assert status == 2 and out == {"error": "DUAL_CONTROL_STATE_CHANGED"}
    monkeypatch.setattr(kek_provider, "_CACHE", {})
    # Die antragstellende Person steht nicht mehr in der Regel des Instituts:
    without_a = json.dumps({"request_ttl_seconds": 900, "operators": {"betrieb-b": _digest(CODE_B),
                                                                      "betrieb-c": _digest(CODE_C)}})
    with monkeypatch.context() as removed:
        removed.setenv(kek_versions.BOOTSTRAP_POLICY_ENV, without_a)
        status, out, _ = _cli(removed, capsys, CODE_B, *approve)
        assert status == 2 and out == {"error": "DUAL_CONTROL_ACTOR_NOT_ELIGIBLE"}
    monkeypatch.setenv(kek_versions.BOOTSTRAP_POLICY_ENV, BOOTSTRAP_POLICY)
    real = kek_versions.time.time
    with monkeypatch.context() as later:
        later.setattr(kek_versions.time, "time", lambda: real() + 901)
        status, out, _ = _cli(later, capsys, CODE_B, *approve)
        assert status == 2 and out == {"error": "DUAL_CONTROL_EXPIRED"}
    with first_install() as db:
        assert db.query(KekKeyVersion).count() == 0
    status, out, _ = _cli(monkeypatch, capsys, CODE_B, *approve)  # unveraendert und rechtzeitig: gilt
    assert status == 0 and out["version"] == "v1"
    status, out, _ = _cli(monkeypatch, capsys, CODE_C, "bootstrap-approve", "--request-id",
                          requested["request_id"], "--operator", "betrieb-c")
    assert status == 2 and out == {"error": "KEK_VERSION_ALREADY_REGISTERED"}


def test_a_token_without_the_key_registers_nothing(first_install, monkeypatch, capsys):
    """Die Erstregistrierung verlangt den echten Schluessel im Token: fehlt die
    Version dort, bleibt das Register leer und der Antrag offen."""
    monkeypatch.setattr(kek_provider, "_CACHE", {})
    monkeypatch.setattr(settings, "kek_local_keyring", json.dumps({"v0": K2, "v1": K1}), raising=False)
    status, requested, _ = _cli(monkeypatch, capsys, CODE_A, "bootstrap-request", "--operator", "betrieb-a")
    assert status == 0
    monkeypatch.setattr(_Hsm, "_aead", lambda self, version: (_ for _ in ()).throw(
        KekProviderError("KEK_VERSION_UNKNOWN", "nicht im HSM")))
    status, out, _ = _cli(monkeypatch, capsys, CODE_B, "bootstrap-approve", "--request-id",
                          requested["request_id"], "--operator", "betrieb-b")
    assert status == 2 and out == {"error": "KEK_VERSION_UNKNOWN"}
    with first_install() as db:
        assert db.query(KekKeyVersion).count() == 0
        assert db.get(DualControlRequest, requested["request_id"]).status == "pending"


def test_bootstrap_exists_only_for_the_server_profile_with_a_registering_provider(first_install, monkeypatch,
                                                                                    capsys):
    monkeypatch.setattr(settings, "server_profile", False, raising=False)
    status, out, _ = _cli(monkeypatch, capsys, CODE_A, "bootstrap-request", "--operator", "betrieb-a")
    assert status == 2 and out == {"error": "KEK_PROVIDER_UNAVAILABLE"}
    monkeypatch.setattr(settings, "server_profile", True, raising=False)
    monkeypatch.setattr(kek_provider, "LocalKeyringProvider", _Hsm.__mro__[1])  # Software-Schluesselbund
    monkeypatch.setattr(kek_provider, "_CACHE", {})
    status, out, _ = _cli(monkeypatch, capsys, CODE_A, "bootstrap-request", "--operator", "betrieb-a")
    assert status == 2 and out == {"error": "KEK_PROVIDER_UNAVAILABLE"}
    with first_install() as db:
        assert db.query(DualControlRequest).count() == 0
