"""H-226 B5c: Kundenstammdaten ueber /api/v1 schreiben (Feldhoheit, If-Match, Sync-Ledger).

Echte HTTP-Aufrufe als Machine Principal (DPoP). Belegt:

* AC-03: Scopes autorisieren nie Freigaben -- unter /api/v1 gibt es genau die
  freigegebenen Schreibrouten; FIDLEG-Klassifizierung, Opting, Berater und
  andere Ares-Felder sind ``ares_exclusive`` und auch per Feldhoheit nicht
  freigebbar;
* AC-11: ``If-Match`` ist Pflicht (428), ein veralteter Stand sperrt (412),
  ohne Wirkung;
* AC-32: jede Fachwirkung steht unveraenderlich im ``sync_ledger`` (Payload-
  Hash, Key, ETag vorher/nachher, Feldnamen ohne Werte) und mit
  ``machine:<client_id>`` in der Auditkette;
* AC-38: serverseitige Validierung mit denselben Regeln wie die Oberflaeche;
  fremde Mandanten scheitern an der Objektpruefung;
* Feldhoheit nur als Vier-Augen-Entscheid zweier angemeldeter Personen
  (tests/test_h226_dual_control.py); Entzug wirkt sofort.
"""
from __future__ import annotations

import json

import pytest
from sqlalchemy import text

from core.reason_codes import DomainError
from config import settings
from services import integration_kernel
from tests.test_h226_dual_control import POLICY, approve_action
from tests.test_h226_b4a_machine_principal import env, keys  # noqa: F401
from tests.test_h226_b5a_integration_kernel import call, kernel, problem, ref  # noqa: F401


@pytest.fixture(autouse=True)
def _four_eyes_policy(monkeypatch):
    monkeypatch.setattr(settings, "dual_control_policy", POLICY, raising=False)


def grant(env, *fields, client_id="crm-a-write", action="grant", tenant="t-a"):
    """Feldhoheit nur ueber zwei angemeldete Personen (C-H260-01)."""
    for field in fields:
        approve_action(env.factory, "field_authority", {"source_client_id": client_id, "object_type": "client",
                                                        "field": field, "action": action}, tenant=tenant)


def etag_of(env, ares_id="k-a1", **kwargs):
    response = call(env, "GET", f"/api/v1/clients/{ares_id}", **kwargs)
    assert response.status_code == 200, response.text
    return response.headers["ETag"]


def patch(env, body, *, etag=None, key="w-1", ares_id="k-a1", **kwargs):
    headers = {"If-Match": etag} if etag else None
    return call(env, "PATCH", f"/api/v1/clients/{ares_id}", body, key=key, headers=headers, **kwargs)


def ledger_rows(env):
    with env.factory() as db:
        return db.execute(text("SELECT operation, fields FROM sync_ledger ORDER BY created_at")).all()


def test_granted_change_with_current_etag_writes_ledger_and_audit(kernel):
    grant(kernel, "first_name", "last_name")
    before = etag_of(kernel)
    body = {"first_name": "Anna", "last_name": "Muster"}
    response = patch(kernel, body, etag=before)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["first_name"] == "Anna" and payload["last_name"] == "Muster"
    assert response.headers["ETag"] != before
    assert etag_of(kernel) == response.headers["ETag"]

    entry = call(kernel, "GET", f"/api/v1/sync-ledger/{payload['ledger_id']}").json()
    assert entry["operation"] == "update" and entry["fields"] == ["first_name", "last_name"]
    assert entry["etag_before"] == before and entry["etag_after"] == response.headers["ETag"]
    assert entry["payload_sha256"] == integration_kernel.canonical_body_sha256(json.dumps(body).encode())
    assert entry["idempotency_key"] == "w-1" and entry["source"] == "crm-a-write"
    assert "Anna" not in json.dumps(entry)  # keine Feldwerte im Ledger
    with kernel.factory() as db:
        audit = db.execute(text("SELECT user_id, field_name FROM audit_log "
                                "WHERE table_name = 'clients' AND action = 'UPDATE'")).all()
    assert [tuple(row) for row in audit] == [("machine:crm-a-write", "first_name,last_name")]


def test_if_match_is_required_and_a_stale_state_is_refused(kernel):
    grant(kernel, "first_name")
    problem(patch(kernel, {"first_name": "Anna"}), 428, "API_PRECONDITION_REQUIRED")
    stale = etag_of(kernel)
    assert patch(kernel, {"first_name": "Berta"}, etag=stale, key="w-2").status_code == 200
    problem(patch(kernel, {"first_name": "Carla"}, etag=stale, key="w-3"), 412, "API_PRECONDITION_FAILED")
    with kernel.factory() as db:
        assert db.execute(text("SELECT first_name FROM clients WHERE id = 'k-a1'")).scalar() == "Berta"
    assert len(ledger_rows(kernel)) == 1


def test_a_local_change_in_ares_makes_the_external_etag_stale(kernel):
    grant(kernel, "first_name")
    seen = etag_of(kernel)
    with kernel.factory() as db:
        db.execute(text("UPDATE clients SET first_name = 'Lokal', updated_at = 'x' WHERE id = 'k-a1'"))
        db.commit()
    problem(patch(kernel, {"first_name": "Extern"}, etag=seen), 412, "API_PRECONDITION_FAILED")


@pytest.mark.parametrize("field,value", [
    ("client_classification", "Professioneller Kunde"), ("is_professional_opt_out", 1),
    ("is_qualified_investor", 1), ("advisor_id", "adv-a"), ("notes", "x"), ("data_classification", "real"),
    ("tenant_id", "t-b"), ("erased_at", "2026-12-07"),
])
def test_ares_exclusive_fields_can_neither_be_written_nor_granted(kernel, field, value):
    grant(kernel, "first_name")
    body = problem(patch(kernel, {"first_name": "Anna", field: value}, etag=etag_of(kernel)), 403,
                   "AUTHORITY_ARES_EXCLUSIVE")
    assert body["fields"] == [field]
    with pytest.raises(DomainError) as exc:
        grant(kernel, field)
    assert exc.value.reason_code == "AUTHORITY_ARES_EXCLUSIVE"
    assert ledger_rows(kernel) == []


def test_write_without_or_after_revoked_authority_is_refused(kernel):
    body = problem(patch(kernel, {"first_name": "Anna"}, etag=etag_of(kernel)), 403,
                   "CONNECTOR_AUTHORITY_UNAPPROVED")
    assert body["fields"] == ["first_name"]
    grant(kernel, "first_name")
    grant(kernel, "first_name", client_id="core-a")
    assert patch(kernel, {"first_name": "Anna"}, etag=etag_of(kernel), key="w-2").status_code == 200
    grant(kernel, "first_name", action="revoke")
    problem(patch(kernel, {"first_name": "Berta"}, etag=etag_of(kernel), key="w-3"), 403,
            "CONNECTOR_AUTHORITY_UNAPPROVED")
    # Entzug betrifft nur diesen Client; die Feldhoheit des anderen bleibt
    assert patch(kernel, {"first_name": "Carla"}, etag=etag_of(kernel, client_id="core-a"), key="w-4",
                 client_id="core-a").status_code == 200


def test_authority_needs_a_registered_client_of_the_tenant(kernel):
    """Zwei Personen: tests/test_h226_dual_control.py."""
    with pytest.raises(DomainError) as exc:
        grant(kernel, "first_name", tenant="t-b")
    assert exc.value.reason_code == "MACHINE_CLIENT_UNKNOWN"


def test_foreign_tenant_and_erased_clients_are_not_writable(kernel):
    grant(kernel, "first_name")
    problem(patch(kernel, {"first_name": "Anna"}, etag='"x"', ares_id="k-b1"), 404, "API_OBJECT_NOT_FOUND")
    with kernel.factory() as db:
        db.execute(text("UPDATE clients SET erased_at = 'x' WHERE id = 'k-a2'"))
        db.commit()
    problem(patch(kernel, {"first_name": "Anna"}, etag='"x"', ares_id="k-a2", key="w-2"), 404,
            "API_OBJECT_NOT_FOUND")
    with kernel.factory() as db:
        assert db.execute(text("SELECT first_name FROM clients WHERE id = 'k-b1'")).scalar() == "Test"


@pytest.mark.parametrize("body", [
    {"language": "XX"}, {"date_of_birth": "2999-01-01"}, {"first_name": None}, {"salutation": "Dr."},
])
def test_server_side_validation_is_the_same_as_in_the_ui(kernel, body):
    grant(kernel, *integration_kernel.CLIENT_WRITABLE_FIELDS)
    problem(patch(kernel, body, etag=etag_of(kernel)), 422, "API_BODY_INVALID")
    assert ledger_rows(kernel) == []


@pytest.mark.parametrize("body", ['[]', '{}', '"x"'])
def test_body_must_be_a_non_empty_object(kernel, body):
    grant(kernel, "first_name")
    problem(patch(kernel, body, etag=etag_of(kernel)), 422, "API_BODY_INVALID")


def test_restricted_processing_blocks_writes(kernel, monkeypatch):
    grant(kernel, "first_name")
    etag = etag_of(kernel)
    monkeypatch.setattr(integration_kernel, "restricted_evidence_types",
                        lambda db, client_id: integration_kernel.evidence_types_for_table("clients"))
    problem(patch(kernel, {"first_name": "Anna"}, etag=etag), 409, "API_PROCESSING_RESTRICTED")
    assert ledger_rows(kernel) == []


def test_same_key_replays_without_second_effect_or_ledger_entry(kernel):
    grant(kernel, "first_name")
    etag = etag_of(kernel)
    first = patch(kernel, {"first_name": "Anna"}, etag=etag)
    second = patch(kernel, {"first_name": "Anna"}, etag=etag)
    assert second.status_code == 200 and second.headers["Idempotent-Replayed"] == "true"
    assert second.json() == first.json()
    assert len(ledger_rows(kernel)) == 1
    problem(patch(kernel, {"first_name": "Berta"}, etag=etag), 422, "IDEMPOTENCY_KEY_REUSED")


def test_write_needs_write_scope(kernel):
    grant(kernel, "first_name")
    etag = etag_of(kernel)
    response = patch(kernel, {"first_name": "Anna"}, etag=etag, scope="clients:read")
    assert response.status_code == 403
    assert ledger_rows(kernel) == []


def test_reference_creation_is_in_the_ledger(kernel):
    created = call(kernel, "POST", "/api/v1/external-references", ref(), key="r-1")
    assert created.status_code == 201
    assert [tuple(row) for row in ledger_rows(kernel)] == [("reference_create", '["external_id"]')]


def test_ledger_entries_are_visible_only_to_their_source(kernel):
    grant(kernel, "first_name")
    ledger_id = patch(kernel, {"first_name": "Anna"}, etag=etag_of(kernel)).json()["ledger_id"]
    problem(call(kernel, "GET", f"/api/v1/sync-ledger/{ledger_id}", client_id="core-a"), 404,
            "API_OBJECT_NOT_FOUND")
    problem(call(kernel, "GET", f"/api/v1/sync-ledger/{ledger_id}", client_id="crm-b", scope="clients:read"),
            404, "API_OBJECT_NOT_FOUND")


@pytest.mark.parametrize("table", ["sync_ledger", "api_field_authority_events"])
@pytest.mark.parametrize("statement", ["UPDATE {t} SET created_at = 'x'", "DELETE FROM {t}"])
def test_ledger_and_authority_rows_are_immutable(kernel, table, statement):
    grant(kernel, "first_name")
    patch(kernel, {"first_name": "Anna"}, etag=etag_of(kernel))
    with kernel.factory() as db:
        with pytest.raises(Exception, match="immutable|evidence"):
            db.execute(text(statement.format(t=table)))
        db.rollback()


# AC-03: jede neue Schreibroute unter /api/v1 muss hier bewusst eingetragen
# werden; Freigaben, Signaturen und Vier-Augen-Entscheide gehoeren nie dazu.
API_V1_WRITE_ROUTES = {("POST", "/api/v1/external-references"), ("PATCH", "/api/v1/clients/{ares_id}"),
                       # H-226 B6: Importauftraege (Staging und Uebernahme ueber denselben Kernel).
                       ("POST", "/api/v1/imports"), ("POST", "/api/v1/imports/{job_id}/apply")}
_APPROVAL_WORDS = ("approv", "sign", "release", "decision", "decide", "confirm", "freigabe", "opt-history", "kyc")


def test_machine_scopes_never_reach_approvals():
    from main import app

    writes = {(method, route.path) for route in app.routes if getattr(route, "path", "").startswith("/api/v1/")
              for method in getattr(route, "methods", set()) if method not in {"GET", "HEAD", "OPTIONS"}}
    assert writes == API_V1_WRITE_ROUTES
    assert not [path for _method, path in writes if any(word in path.lower() for word in _APPROVAL_WORDS)]
    assert not {"client_classification", "is_professional_opt_out", "is_qualified_investor", "advisor_id",
                "tenant_id"} & set(integration_kernel.CLIENT_WRITABLE_FIELDS)


def test_operator_cli_only_lists_authority(kernel, monkeypatch, capsys):
    """Die CLI nimmt keine Personenangaben: Erteilen/Entziehen nur als
    Vier-Augen-Entscheid (C-H260-01); Lesen bleibt."""
    import database
    from scripts import machine_clients as cli

    monkeypatch.setattr(database, "SessionLocal", kernel.factory)
    grant(kernel, "first_name")
    with pytest.raises(SystemExit):
        cli.main(["authority", "--tenant", "t-a", "--client-id", "crm-a-write", "--field", "language",
                  "--set", "grant", "--requested-by", "ops-1", "--approved-by", "sec-1"])
    capsys.readouterr()
    assert cli.main(["authority-list", "--tenant", "t-a", "--client-id", "crm-a-write"]) == 0
    assert json.loads(capsys.readouterr().out)["granted_fields"] == ["first_name"]


def test_idempotency_fingerprint_includes_if_match(kernel):
    """C-H260-03: gleicher Key und Body, aber andere Vorbedingung ist ein
    anderer Befehl (422); gleicher Key, Body und If-Match replayt."""
    grant(kernel, "first_name")
    first_etag = etag_of(kernel)
    assert patch(kernel, {"first_name": "Anna"}, etag=first_etag, key="cond").status_code == 200
    replay = patch(kernel, {"first_name": "Anna"}, etag=first_etag, key="cond")
    assert replay.status_code == 200 and replay.headers["Idempotent-Replayed"] == "true"
    with kernel.factory() as db:
        db.execute(text("UPDATE clients SET first_name = 'Zwischenstand', updated_at = 'later' WHERE id = 'k-a1'"))
        db.commit()
    second_etag = etag_of(kernel)
    assert second_etag != first_etag
    problem(patch(kernel, {"first_name": "Anna"}, etag=second_etag, key="cond"), 422, "IDEMPOTENCY_KEY_REUSED")
    # Reihenfolge und Leerzeichen der Tags sind dieselbe Vorbedingung
    assert integration_kernel.normalized_precondition(' "b" , "a",,') == integration_kernel.normalized_precondition(
        '"a","b"')


def test_identical_command_committed_while_waiting_is_replayed(monkeypatch):
    """C-H260-02 (Dienstebene): wartet ein Befehl in der Fachwirkung auf die
    Zeilensperre und committet derweil der identische Befehl, gilt dessen
    Ergebnis -- nicht der Folgefehler 412."""
    from types import SimpleNamespace

    from core.reason_codes import ReasonCode

    monkeypatch.setattr(integration_kernel.settings, "api_idempotency_retention_seconds", 3600)
    monkeypatch.setattr(integration_kernel.settings, "api_idempotency_max_key_length", 64)
    body = b'{"first_name":"Anna"}'
    winner = SimpleNamespace(method="PATCH", path="/api/v1/clients/k", status_code=200,
                             body_sha256=integration_kernel.command_sha256(
                                 integration_kernel.canonical_body_sha256(body), '"e1"'),
                             response_body=json.dumps({"id": "k"}))
    state = {"visible": False}

    class _Db:
        def execute(self, *_args, **_kwargs):
            return None

        def query(self, _model):
            return self

        def filter(self, *_args):
            return self

        def one_or_none(self):
            return winner if state["visible"] else None

        def add(self, _row):
            raise AssertionError("der Verlierer legt keinen zweiten Datensatz an")

    def action():
        state["visible"] = True
        raise DomainError(ReasonCode.API_PRECONDITION_FAILED, "veraltet", http_status=412)

    principal = SimpleNamespace(tenant_id="t-a", client_id="c")
    assert integration_kernel.run_idempotent(_Db(), principal, key="same", method="PATCH",
                                             path="/api/v1/clients/k", body=body, action=action,
                                             precondition='"e1"') == (200, {"id": "k"}, True)
    state["visible"] = False
    with pytest.raises(DomainError) as exc:
        integration_kernel.run_idempotent(_Db(), principal, key="same", method="PATCH", path="/api/v1/clients/k",
                                          body=body, action=lambda: (_ for _ in ()).throw(
                                              DomainError(ReasonCode.API_PRECONDITION_FAILED, "x", http_status=412)),
                                          precondition='"e1"')
    assert exc.value.reason_code == "API_PRECONDITION_FAILED"
