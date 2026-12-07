"""H-226 B4a live auf PostgreSQL: Machine Principal unter RLS und Wiederholungsschutz.

Wegwerf-Schema per Migrator (``run_migrator``), Zugriff ueber eine
unprivilegierte App-Rolle (LOGIN NOSUPERUSER NOBYPASSRLS):

* ``machine_clients`` steht unter FORCE RLS; ohne Mandantenkontext sieht die
  App-Rolle keine Registrierung; die Anmeldung findet den Client trotzdem
  (enge Betreiber-Lesung) und bindet die Sitzung an den registrierten Mandanten;
* derselbe DPoP-Nachweis gleichzeitig ueber zwei Verbindungen (zwei
  Replikate): genau eine Anfrage wird angenommen;
* Trigger: Mandant/Client-ID unveraenderlich, Widerruf endgueltig, kein DELETE;
* B4b (AC-28): Rate-Limit gemeinsam ueber Replikate (genau Grenzwert-viele 200).

Uebersprungen ohne ``POSTGRES_TEST_DATABASE_URL``; im CI-Job ``postgres-rls``
Pflicht.
"""
from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

POSTGRES_URL = os.getenv("POSTGRES_TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not POSTGRES_URL,
    reason="POSTGRES_TEST_DATABASE_URL nicht gesetzt; ohne echtes Postgres nicht pruefbar",
)

BACKEND_ROOT = Path(__file__).resolve().parents[1]
for _path in (str(BACKEND_ROOT), str(BACKEND_ROOT / "tests")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from fastapi.testclient import TestClient  # noqa: E402

from config import settings  # noqa: E402
from database import get_db  # noqa: E402
from main import app  # noqa: E402
from models.tenant import Tenant  # noqa: E402
from services import machine_auth  # noqa: E402
from tests.test_h226_b4a_machine_principal import (  # noqa: E402
    AUDIENCE,
    BASE_URL,
    ISSUER,
    Keys,
    access_token,
    dpop_proof,
    headers,
)
from tests.test_postgres_h226_b1_server_roles_live import server_db  # noqa: E402,F401

NOW = "2026-12-06T09:00:00.000Z"


@pytest.fixture()
def machine_db(server_db, monkeypatch):  # noqa: F811
    keys = Keys()
    for key, value in {"machine_access": True, "machine_token_issuer": ISSUER, "machine_token_audience": AUDIENCE,
                       "machine_token_jwks": keys.jwks("k1"), "machine_token_max_lifetime_seconds": 600,
                       "machine_clock_skew_seconds": 30, "machine_sender_constraint": "dpop",
                       "public_base_url": BASE_URL, "machine_rate_limit_client_route_per_minute": 1000,
                       "machine_rate_limit_tenant_per_minute": 1000}.items():
        monkeypatch.setattr(settings, key, value, raising=False)
    with Session(bind=server_db["owner"]) as db:
        for tid in ("t-a", "t-b"):
            db.add(Tenant(id=tid, display_name=tid, slug=tid, hosting_tier="tier2", license_status="active",
                          max_users=5, is_active=1, created_at=NOW, updated_at=NOW))
        db.flush()
        machine_auth.register_machine_client(db, tenant_id="t-a", client_id="crm-a", display_name="CRM A",
                                             scopes=["clients:read"], requested_by="ops-1", approved_by="sec-1")
        db.commit()
    app_engine = server_db["app_engine"]()
    factory = sessionmaker(bind=app_engine, expire_on_commit=False)

    def _db():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _db
    try:
        yield {"keys": keys, "app_engine": app_engine, "owner": server_db["owner"], "client": TestClient(app)}
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_registry_is_under_rls_and_principal_binds_the_registered_tenant(machine_db):
    with machine_db["app_engine"].connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM machine_clients")).scalar() == 0
        conn.execute(text("SELECT set_config('app.tenant_id', 't-b', false)"))
        assert conn.execute(text("SELECT count(*) FROM machine_clients")).scalar() == 0
    keys = machine_db["keys"]
    token = access_token(keys)
    response = machine_db["client"].get("/api/v1/principal", headers=headers(token, dpop_proof(keys.client, token)))
    assert response.status_code == 200, response.text
    assert response.json()["tenant_id"] == "t-a"


def test_same_proof_on_two_replicas_is_accepted_exactly_once(machine_db):
    keys = machine_db["keys"]
    token = access_token(keys)
    proof = dpop_proof(keys.client, token)
    barrier, results = threading.Barrier(2), []

    def _run():
        client = TestClient(app)
        barrier.wait()
        results.append(client.get("/api/v1/principal", headers=headers(token, proof)))

    threads = [threading.Thread(target=_run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert sorted(r.status_code for r in results) == [200, 401]
    rejected = next(r for r in results if r.status_code == 401)
    assert rejected.json()["reason_code"] == "MACHINE_DPOP_REPLAY"


@pytest.mark.parametrize("statement", [
    "UPDATE machine_clients SET tenant_id = 't-b'",
    "UPDATE machine_clients SET client_id = 'crm-z'",
    "UPDATE machine_clients SET tokens_valid_after = 0",
    "UPDATE machine_clients SET status = 'active'",
    "DELETE FROM machine_clients",
])
def test_database_guards_the_registry(machine_db, statement):
    with machine_db["owner"].begin() as conn:
        conn.execute(text("UPDATE machine_clients SET status = 'revoked', tokens_valid_after = 10"))
    with pytest.raises(DBAPIError, match="machine_clients"):
        with machine_db["owner"].begin() as conn:
            conn.execute(text(statement))


def test_rate_limit_is_shared_across_replicas(machine_db, monkeypatch):
    """H-226 B4b (AC-28): acht gleichzeitige Anfragen ueber getrennte
    Verbindungen bei Grenzwert 5 je Client+Route -> genau 5x 200, 3x 429."""
    import time

    monkeypatch.setattr(settings, "machine_rate_limit_client_route_per_minute", 5, raising=False)
    fixed = time.time()
    monkeypatch.setattr(machine_auth, "_now", lambda: fixed)  # ein Fenster, deterministisch
    keys = machine_db["keys"]
    barrier, results = threading.Barrier(8), []

    def _run():
        token = access_token(keys)
        proof = dpop_proof(keys.client, token)
        client = TestClient(app)
        barrier.wait()
        results.append(client.get("/api/v1/principal", headers=headers(token, proof)))

    threads = [threading.Thread(target=_run) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert sorted(r.status_code for r in results) == [200] * 5 + [429] * 3
    assert all(r.json()["reason_code"] == "MACHINE_RATE_LIMITED" for r in results if r.status_code == 429)


def _b5c_setup(machine_db, monkeypatch):
    from models.clients import Client
    from models.users import User
    from services import integration_kernel

    monkeypatch.setattr(settings, "api_idempotency_retention_seconds", 86400, raising=False)
    monkeypatch.setattr(settings, "api_idempotency_max_key_length", 64, raising=False)
    with Session(bind=machine_db["owner"]) as db:
        machine_auth.register_machine_client(db, tenant_id="t-a", client_id="crm-w", display_name="CRM W",
                                             scopes=["clients:read", "clients:write"], requested_by="ops-1",
                                             approved_by="sec-1")
        db.add(User(id="adv-a", tenant_id="t-a", username="adv-a", password_hash="x", full_name="A",
                    role="advisor", is_active=1, created_at=NOW, updated_at=NOW))
        db.flush()
        db.add(Client(id="k-a1", tenant_id="t-a", client_number="N-1", first_name="Test", last_name="A",
                      advisor_id="adv-a", created_at=NOW, updated_at=NOW))
        integration_kernel.set_field_authority(db, tenant_id="t-a", source_client_id="crm-w", object_type="client",
                                               field="first_name", action="grant", requested_by="ops-1",
                                               approved_by="sec-1")
        db.commit()


def _b5c_call(machine_db, method, path, *, body=None, extra=None):
    import json

    keys = machine_db["keys"]
    token = access_token(keys, client_id="crm-w", scope="clients:read clients:write")
    all_headers = {**headers(token, dpop_proof(keys.client, token, method=method, url=f"{BASE_URL}{path}")),
                   **(extra or {})}
    content = None
    if body is not None:
        content = json.dumps(body)
        all_headers["Content-Type"] = "application/json"
    return TestClient(app).request(method, path, headers=all_headers, content=content)


def test_b5c_concurrent_writes_with_the_same_etag_take_effect_once(machine_db, monkeypatch):
    """H-226 B5c (AC-11): zwei Systeme schreiben gleichzeitig auf denselben
    Stand (gleiches If-Match, verschiedene Keys) -> genau 1x 200, 1x 412; der
    zweite Befehl sieht den neuen Stand (Zeilensperre), keine verlorene
    Aenderung; genau ein Ledger-Eintrag."""
    import time

    from services import integration_kernel

    _b5c_setup(machine_db, monkeypatch)
    etag = _b5c_call(machine_db, "GET", "/api/v1/clients/k-a1").headers["ETag"]
    original = integration_kernel._is_restricted

    def _slow(db, client):  # Fenster zwischen Lesen und Schreiben erzwingen
        time.sleep(1.0)
        return original(db, client)

    monkeypatch.setattr(integration_kernel, "_is_restricted", _slow)
    barrier, results = threading.Barrier(2), []

    def _run(name):
        barrier.wait()
        results.append(_b5c_call(machine_db, "PATCH", "/api/v1/clients/k-a1", body={"first_name": name},
                                 extra={"If-Match": etag, "Idempotency-Key": f"key-{name}"}))

    threads = [threading.Thread(target=_run, args=(name,)) for name in ("Anna", "Berta")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert sorted(r.status_code for r in results) == [200, 412], [r.text for r in results]
    winner = next(r for r in results if r.status_code == 200).json()["first_name"]
    with machine_db["owner"].connect() as conn:
        assert conn.execute(text("SELECT first_name FROM clients WHERE id = 'k-a1'")).scalar() == winner
        assert conn.execute(text("SELECT count(*) FROM sync_ledger WHERE operation = 'update'")).scalar() == 1


@pytest.mark.parametrize("statement", [
    "UPDATE sync_ledger SET fields = '[]'", "DELETE FROM sync_ledger",
    "UPDATE api_field_authority_events SET action = 'revoke'", "DELETE FROM api_field_authority_events",
])
def test_b5c_ledger_and_authority_are_append_only_and_under_rls(machine_db, monkeypatch, statement):
    _b5c_setup(machine_db, monkeypatch)
    etag = _b5c_call(machine_db, "GET", "/api/v1/clients/k-a1").headers["ETag"]
    assert _b5c_call(machine_db, "PATCH", "/api/v1/clients/k-a1", body={"first_name": "Anna"},
                     extra={"If-Match": etag, "Idempotency-Key": "k-1"}).status_code == 200
    with machine_db["app_engine"].connect() as conn:
        conn.execute(text("SELECT set_config('app.tenant_id', 't-b', false)"))
        assert conn.execute(text("SELECT count(*) FROM sync_ledger")).scalar() == 0
        assert conn.execute(text("SELECT count(*) FROM api_field_authority_events")).scalar() == 0
    table = statement.split()[2] if statement.startswith("DELETE") else statement.split()[1]
    with pytest.raises(DBAPIError, match=table):
        with machine_db["owner"].begin() as conn:
            conn.execute(text(statement))


def test_b6_concurrent_apply_of_one_import_job_takes_effect_once(machine_db, monkeypatch):
    """H-226 B6: zwei gleichzeitige Uebernahmen desselben Auftrags (verschiedene
    Idempotency-Keys) -> genau eine wirkt (Zeilensperre am Auftrag), die andere
    409 IMPORT_ALREADY_APPLIED; genau ein Ledger-Eintrag."""
    import time

    from services import import_jobs

    _b5c_setup(machine_db, monkeypatch)
    for key, value in {"import_max_payload_bytes": 20_000, "import_max_records": 10,
                       "import_staging_retention_hours": 24}.items():
        monkeypatch.setattr(settings, key, value, raising=False)
    created = _b5c_call(machine_db, "POST", "/api/v1/external-references",
                        body={"object_type": "client", "external_id": "CRM-1", "ares_id": "k-a1"},
                        extra={"Idempotency-Key": "ref-1"})
    assert created.status_code == 201, created.text
    staged = _b5c_call(machine_db, "POST", "/api/v1/imports",
                       body={"object_type": "client", "records": [{"external_id": "CRM-1", "operation": "upsert",
                                                                    "source_version": 1,
                                                                    "fields": {"first_name": "Anna"}}]},
                       extra={"Idempotency-Key": "stage-1"})
    assert staged.status_code == 201, staged.text
    job_id = staged.json()["id"]
    original = import_jobs._plan

    def _slow(*args, **kwargs):
        time.sleep(0.5)
        return original(*args, **kwargs)

    monkeypatch.setattr(import_jobs, "_plan", _slow)
    barrier, results = threading.Barrier(2), []

    def _run(key):
        barrier.wait()
        results.append(_b5c_call(machine_db, "POST", f"/api/v1/imports/{job_id}/apply", body={},
                                 extra={"Idempotency-Key": key}))

    threads = [threading.Thread(target=_run, args=(k,)) for k in ("apply-a", "apply-b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert sorted(r.status_code for r in results) == [200, 409], [r.text for r in results]
    with machine_db["owner"].connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM sync_ledger WHERE operation = 'update'")).scalar() == 1
