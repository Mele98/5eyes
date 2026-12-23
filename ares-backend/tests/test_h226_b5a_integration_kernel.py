"""H-226 B5a: Integrationskernel (RFC 9457, Idempotenz, Fremdzuordnung, ETag).

Echte HTTP-Aufrufe als Machine Principal (DPoP). Belegt:

* RFC 9457: jeder Fehler unter /api/v1 ist ``application/problem+json`` mit
  stabiler ``type``-URN und ``reason_code``, ohne Eingabewerte;
* AC-10: gleicher Idempotency-Key + gleicher Inhalt -> gespeichertes
  Ergebnis ohne zweite Wirkung; gleicher Key + anderer Inhalt -> 422; ohne
  Key bzw. ohne Institutsrichtlinie kein Schreiben;
* AC-14: Fremd-ID wird nur im eigenen Mandanten und fuer die eigene Quelle
  aufgeloest; ein Ares-Objekt eines anderen Mandanten ist nicht zuordenbar;
* AC-32: jede Zuordnung steht mit ``machine:<client_id>`` in der Auditkette;
  Zuordnungen sind unveraenderlich (DB);
* ETag/If-None-Match auf lesenden Ressourcen.
"""
from __future__ import annotations

import json

import pytest
from sqlalchemy import text

from config import settings
from models.clients import Client
from models.users import User
from services import machine_auth
from tests.test_h226_b4a_machine_principal import (  # noqa: F401
    BASE_URL,
    access_token,
    dpop_proof,
    env,
    keys,
)

NOW = "2026-12-07T09:00:00.000Z"


@pytest.fixture()
def kernel(env, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "api_idempotency_retention_seconds", 86400, raising=False)
    monkeypatch.setattr(settings, "api_idempotency_max_key_length", 64, raising=False)
    with env.factory() as db:
        machine_auth.register_machine_client(db, tenant_id="t-a", client_id="crm-a-write", display_name="CRM A W",
                                             scopes=["clients:read", "clients:write"], requested_by="o",
                                             approved_by="s")
        machine_auth.register_machine_client(db, tenant_id="t-a", client_id="core-a", display_name="Kern A",
                                             scopes=["clients:read", "clients:write"], requested_by="o",
                                             approved_by="s")
        for uid, tid in (("adv-a", "t-a"), ("adv-b", "t-b")):
            db.add(User(id=uid, tenant_id=tid, username=uid, password_hash="x", full_name=uid, role="advisor",
                        is_active=1, created_at=NOW, updated_at=NOW))
        db.flush()
        for cid, tid in (("k-a1", "t-a"), ("k-a2", "t-a"), ("k-b1", "t-b")):
            db.add(Client(id=cid, tenant_id=tid, client_number=f"N-{cid}", first_name="Test", last_name=cid,
                          advisor_id="adv-a" if tid == "t-a" else "adv-b", created_at=NOW, updated_at=NOW))
        db.commit()
    return env


def call(env, method, path, body=None, *, client_id="crm-a-write", scope="clients:read clients:write", key=None,
         headers=None):
    token = access_token(env.keys, client_id=client_id, scope=scope)
    proof = dpop_proof(env.keys.client, token, method=method, url=f"{BASE_URL}{path}")
    all_headers = {"Authorization": f"DPoP {token}", "DPoP": proof, **(headers or {})}
    if key is not None:
        all_headers["Idempotency-Key"] = key
    content = json.dumps(body) if isinstance(body, dict) else body
    if content is not None:
        all_headers["Content-Type"] = "application/json"
    return env.client.request(method, path, headers=all_headers, content=content)


def ref(external_id="CRM-100", ares_id="k-a1"):
    return {"object_type": "client", "external_id": external_id, "ares_id": ares_id}


def problem(response, status, code):
    assert response.status_code == status, response.text
    assert response.headers["content-type"].startswith("application/problem+json")
    body = response.json()
    assert body["type"] == f"urn:ares:problem:{code}" and body["reason_code"] == code and body["status"] == status
    return body


def test_create_and_read_mapping_with_etag(kernel):
    created = call(kernel, "POST", "/api/v1/external-references", ref(), key="k-1")
    assert created.status_code == 201, created.text
    assert created.json()["ares_id"] == "k-a1" and created.json()["source"] == "crm-a-write"
    read = call(kernel, "GET", "/api/v1/external-references/client/CRM-100")
    assert read.status_code == 200 and read.headers["ETag"] == created.headers["ETag"]
    again = call(kernel, "GET", "/api/v1/external-references/client/CRM-100",
                 headers={"If-None-Match": read.headers["ETag"]})
    assert again.status_code == 304
    with kernel.factory() as db:
        audit = db.execute(text("SELECT user_id, action, new_value FROM audit_log "
                                "WHERE table_name = 'external_references'")).all()
    assert [tuple(a) for a in audit] == [("machine:crm-a-write", "CREATE", "CRM-100->k-a1")]


def test_same_key_same_body_replays_without_second_effect(kernel):
    first = call(kernel, "POST", "/api/v1/external-references", ref(), key="k-1")
    # gleicher Inhalt, andere Formatierung/Reihenfolge
    body = '{"ares_id": "k-a1",  "external_id": "CRM-100", "object_type": "client"}'
    second = call(kernel, "POST", "/api/v1/external-references", body, key="k-1")
    assert second.status_code == first.status_code == 201
    assert second.headers["Idempotent-Replayed"] == "true" and second.json() == first.json()
    with kernel.factory() as db:
        assert db.execute(text("SELECT count(*) FROM audit_log WHERE table_name = 'external_references'")).scalar() == 1


def test_same_key_other_body_is_refused(kernel):
    call(kernel, "POST", "/api/v1/external-references", ref(), key="k-1")
    response = call(kernel, "POST", "/api/v1/external-references", ref("CRM-200", "k-a2"), key="k-1")
    problem(response, 422, "IDEMPOTENCY_KEY_REUSED")
    with kernel.factory() as db:
        assert db.execute(text("SELECT count(*) FROM external_references")).scalar() == 1


@pytest.mark.parametrize("key,code", [(None, "IDEMPOTENCY_KEY_REQUIRED"), ("x" * 65, "IDEMPOTENCY_KEY_INVALID"),
                                      ("leer zeichen", "IDEMPOTENCY_KEY_INVALID")])
def test_write_requires_a_valid_key(kernel, key, code):
    problem(call(kernel, "POST", "/api/v1/external-references", ref(), key=key), 400, code)


def test_writes_blocked_without_institute_policy_reads_still_work(kernel, monkeypatch):
    call(kernel, "POST", "/api/v1/external-references", ref(), key="k-1")
    monkeypatch.setattr(settings, "api_idempotency_retention_seconds", None, raising=False)
    problem(call(kernel, "POST", "/api/v1/external-references", ref("CRM-2", "k-a2"), key="k-2"), 503,
            "IDEMPOTENCY_POLICY_MISSING")
    assert call(kernel, "GET", "/api/v1/external-references/client/CRM-100").status_code == 200


def test_foreign_tenant_object_and_foreign_source_never_resolve(kernel):
    problem(call(kernel, "POST", "/api/v1/external-references", ref("CRM-9", "k-b1"), key="k-9"), 404,
            "API_OBJECT_NOT_FOUND")
    call(kernel, "POST", "/api/v1/external-references", ref(), key="k-1")
    other_source = call(kernel, "GET", "/api/v1/external-references/client/CRM-100", client_id="core-a")
    problem(other_source, 404, "SYNC_MAPPING_MISSING")
    other_tenant = call(kernel, "GET", "/api/v1/external-references/client/CRM-100", client_id="crm-b",
                        scope="clients:read")
    problem(other_tenant, 404, "SYNC_MAPPING_MISSING")


def test_conflicting_mapping_is_refused_and_rows_are_immutable(kernel):
    call(kernel, "POST", "/api/v1/external-references", ref(), key="k-1")
    problem(call(kernel, "POST", "/api/v1/external-references", ref("CRM-100", "k-a2"), key="k-2"), 409,
            "SYNC_MAPPING_CONFLICT")
    problem(call(kernel, "POST", "/api/v1/external-references", ref("CRM-777", "k-a1"), key="k-3"), 409,
            "SYNC_MAPPING_CONFLICT")
    same = call(kernel, "POST", "/api/v1/external-references", ref(), key="k-4")
    assert same.status_code == 200  # gleiche Zuordnung erneut: keine zweite Zeile
    with kernel.factory() as db:
        for statement in ("UPDATE external_references SET ares_object_id = 'k-a2'", "DELETE FROM external_references"):
            with pytest.raises(Exception, match="external_references"):
                db.execute(text(statement))
            db.rollback()


def test_scope_and_problem_format_for_auth_errors(kernel):
    response = call(kernel, "POST", "/api/v1/external-references", ref(), key="k-1", client_id="crm-a",
                    scope="clients:read")
    body = problem(response, 403, "MACHINE_SCOPE_MISSING")
    assert body["instance"] == "/api/v1/external-references"
    unauth = kernel.client.get("/api/v1/principal")
    problem(unauth, 401, "MACHINE_TOKEN_INVALID")


@pytest.mark.parametrize("body", [{"object_type": "client", "external_id": "x"},
                                  {**ref(), "tenant_id": "t-b"}, {**ref(), "object_type": "mandate"}])
def test_invalid_bodies_are_refused_without_echoing_values(kernel, body):
    response = call(kernel, "POST", "/api/v1/external-references", body, key="k-1")
    assert response.status_code == 422
    assert response.headers["content-type"].startswith("application/problem+json")
    assert "t-b" not in response.text


# --- B5b: Kundenstammdaten lesen ---------------------------------------------

def test_client_export_is_minimal_and_audited(kernel):
    call(kernel, "POST", "/api/v1/external-references", ref(), key="k-1")
    response = call(kernel, "GET", "/api/v1/clients/k-a1")
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {"id", "client_number", "first_name", "last_name", "date_of_birth", "language",
                         "country_of_residence", "client_classification", "updated_at", "external_ids"}
    assert body["external_ids"] == ["CRM-100"] and "advisor_id" not in body
    assert response.headers["ETag"]
    by_ext = call(kernel, "GET", "/api/v1/clients/by-external-id/CRM-100")
    assert by_ext.status_code == 200 and by_ext.json()["id"] == "k-a1"
    other_source = call(kernel, "GET", "/api/v1/clients/k-a1", client_id="core-a")
    assert other_source.json()["external_ids"] == []  # fremde Quelle sieht keine fremden Fremd-IDs
    with kernel.factory() as db:
        exports = db.execute(text("SELECT user_id FROM audit_log WHERE action = 'EXPORT' AND record_id = 'k-a1'")).all()
    assert [e[0] for e in exports] == ["machine:crm-a-write", "machine:crm-a-write", "machine:core-a"]


def test_client_export_never_crosses_tenant_or_shows_erased(kernel):
    problem(call(kernel, "GET", "/api/v1/clients/k-b1"), 404, "API_OBJECT_NOT_FOUND")
    with kernel.factory() as db:
        db.execute(text("UPDATE clients SET erased_at = :n WHERE id = 'k-a2'"), {"n": NOW})
        db.commit()
    problem(call(kernel, "GET", "/api/v1/clients/k-a2"), 404, "API_OBJECT_NOT_FOUND")
    problem(call(kernel, "GET", "/api/v1/clients/by-external-id/unbekannt"), 404, "SYNC_MAPPING_MISSING")


def test_restricted_client_is_not_exported(kernel, monkeypatch):
    from services import integration_kernel

    monkeypatch.setattr(integration_kernel, "restricted_evidence_types",
                        lambda db, client_id: integration_kernel.evidence_types_for_table("clients"))
    problem(call(kernel, "GET", "/api/v1/clients/k-a1"), 409, "API_EXPORT_RESTRICTED")
    with kernel.factory() as db:
        assert db.execute(text("SELECT count(*) FROM audit_log WHERE action = 'EXPORT'")).scalar() == 0


def test_client_read_needs_read_scope(kernel):
    with kernel.factory() as db:
        machine_auth.register_machine_client(db, tenant_id="t-a", client_id="only-hold", display_name="H",
                                             scopes=["holdings:import"], requested_by="o", approved_by="s")
        db.commit()
    response = call(kernel, "GET", "/api/v1/clients/k-a1", client_id="only-hold", scope="holdings:import")
    problem(response, 403, "MACHINE_SCOPE_MISSING")
