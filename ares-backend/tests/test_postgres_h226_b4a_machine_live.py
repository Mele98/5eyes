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
    assert rejected.json()["detail"]["reason_code"] == "MACHINE_DPOP_REPLAY"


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
    assert all(r.json()["detail"]["reason_code"] == "MACHINE_RATE_LIMITED" for r in results if r.status_code == 429)
