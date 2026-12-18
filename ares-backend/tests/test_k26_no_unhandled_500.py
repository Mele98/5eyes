"""K-26 (Kaeuferpruefung H-282): vier Wege endeten als unbehandelter 500.

Jeder Fall laeuft gegen das ECHTE Schema (``init_db()`` wie bei einer
Erstinstallation): die Eindeutigkeitsregeln, an denen die Fehler entstanden
(``UNIQUE(client_id, country_code)``, ``ux_cma_one_current``), gibt es nur dort,
nicht in ``Base.metadata.create_all()``.

- (a) dieselbe Nationalitaet ein zweites Mal            -> 409
- (b) Kundenportal-Zugang mit E-Mail vom falschen Typ   -> 422
- (c) Annahmensatz-Name bereits aktuell                 -> 409
- (d) Demo-Systemfall: bearbeiteter Fall erneut laden   -> 409
      Demo-Systemfall loeschen mit abhaengigen Zeilen   -> 200 bzw. 409
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import configure_mappers, sessionmaker

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from models import allocation, clients, mandates, profiling, review, snapshots, tenant, users, wealth  # noqa: F401,E501

configure_mappers()

from database import get_db
from main import app
from models.allocation import CapitalMarketAssumption
from models.clients import Client, ClientDueDiligence, ClientNationality, ClientTaxResidency
from models.mandates import Mandate
from models.users import User
from models.wealth import WealthPosition
from services.auth import get_current_user
from services.foundation_example import FOUNDATION_CLIENT_NUMBER, FOUNDATION_MANDATE_NUMBER

NOW = "2026-12-12T10:00:00.000Z"
PW = "Sehr-Geheim-2026!x"


@pytest.fixture()
def session_factory(tmp_path, monkeypatch):
    import database as db_module
    from config import settings

    db_path = tmp_path / "k26.db"
    engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def _foreign_keys_on(dbapi_connection, _record):
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    monkeypatch.setattr(db_module, "engine", engine)
    monkeypatch.setattr(settings, "db_path", str(db_path))
    db_module.init_db()
    factory = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    with factory() as session:
        session.add(User(id="k26-admin", username="k26-admin", password_hash="x", full_name="K26 Admin",
                         role="admin", is_active=1, created_at=NOW, updated_at=NOW))
        session.commit()
    try:
        yield factory
    finally:
        engine.dispose()


@pytest.fixture()
def client(session_factory):
    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    with session_factory() as session:
        admin = session.get(User, "k26-admin")
    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = lambda: admin
    # raise_server_exceptions=False: ein unbehandelter Fehler erscheint wie im
    # Betrieb als Status 500 statt als Ausnahme im Test.
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()


def _add_client(session_factory, client_id: str = "k26-client") -> str:
    with session_factory() as session:
        session.add(Client(id=client_id, client_number=f"C-{client_id}", first_name="Vera", last_name="Muster",
                           advisor_id="k26-admin", created_at=NOW, updated_at=NOW))
        session.commit()
    return client_id


def _scalar(session_factory, sql: str, **params):
    with session_factory() as session:
        return session.execute(text(sql), params).scalar()


# -- (a) Nationalitaet --------------------------------------------------------

def test_same_nationality_twice_is_a_conflict_not_a_server_error(client, session_factory):
    client_id = _add_client(session_factory)
    first = client.post(f"/clients/{client_id}/nationalities", json={"country_code": "CH", "is_primary": True})
    assert first.status_code == 201, first.text

    again = client.post(f"/clients/{client_id}/nationalities", json={"country_code": "CH"})
    assert again.status_code == 409, again.text
    assert again.json()["detail"] == "Diese Nationalität ist für den Kunden bereits erfasst."

    # Doppelbuerger bleibt moeglich; der abgelehnte Versuch hat nichts veraendert.
    second = client.post(f"/clients/{client_id}/nationalities", json={"country_code": "IT"})
    assert second.status_code == 201, second.text
    rejected_primary = client.post(f"/clients/{client_id}/nationalities", json={"country_code": "IT", "is_primary": True})
    assert rejected_primary.status_code == 409, rejected_primary.text
    with session_factory() as session:
        rows = {(n.country_code, n.is_primary) for n in session.query(ClientNationality).filter_by(client_id=client_id)}
    assert rows == {("CH", 1), ("IT", 0)}


# -- (b) Kundenportal-Zugang --------------------------------------------------

@pytest.mark.parametrize(
    ("body", "message"),
    [
        ({"username": "z1x", "password": PW, "email": {"a": 1}}, "Das Feld «email» muss ein Text sein."),
        ({"username": "z1x", "password": PW, "email": ["a@b.ch"]}, "Das Feld «email» muss ein Text sein."),
        ({"username": "z1x", "password": PW, "email": "kein-at-zeichen"},
         "Bitte eine gültige E-Mail-Adresse angeben (z. B. name@firma.ch)."),
        ({"username": {"a": 1}, "password": PW}, "Das Feld «username» muss ein Text sein."),
        ({"username": "z1x", "password": PW, "full_name": 7}, "Das Feld «full_name» muss ein Text sein."),
    ],
)
def test_client_login_with_wrongly_typed_field_is_a_validation_error(client, session_factory, body, message):
    client_id = _add_client(session_factory)
    response = client.post(f"/clients/{client_id}/client-login", json=body)
    assert response.status_code == 422, response.text
    assert message in [item["msg"] for item in response.json()["detail"]]
    assert _scalar(session_factory, "SELECT COUNT(*) FROM users WHERE role = 'client'") == 0


def test_client_login_keeps_working_and_reports_duplicate_email_as_conflict(client, session_factory):
    first_id = _add_client(session_factory, "k26-client-1")
    second_id = _add_client(session_factory, "k26-client-2")
    missing = client.post(f"/clients/{first_id}/client-login", json={})
    assert (missing.status_code, missing.json()["detail"]) == (422, "username erforderlich")

    created = client.post(f"/clients/{first_id}/client-login",
                          json={"username": "kunde-1", "password": PW, "email": "Kunde@Firma.ch"})
    assert created.status_code == 201, created.text
    assert _scalar(session_factory, "SELECT email FROM users WHERE username = 'kunde-1'") == "Kunde@firma.ch"

    duplicate = client.post(f"/clients/{second_id}/client-login",
                            json={"username": "kunde-2", "password": PW, "email": "KUNDE@firma.ch"})
    assert duplicate.status_code == 409, duplicate.text
    assert duplicate.json()["detail"] == "E-Mail-Adresse bereits vergeben"

    without_email = client.post(f"/clients/{second_id}/client-login",
                                json={"username": "kunde-2", "password": PW, "email": "  "})
    assert without_email.status_code == 201, without_email.text
    assert _scalar(session_factory, "SELECT email FROM users WHERE username = 'kunde-2'") is None


# -- (c) Annahmensatz-Name ----------------------------------------------------

def _current_cma_ids(session_factory) -> list[str]:
    with session_factory() as session:
        return sorted(row.id for row in session.query(CapitalMarketAssumption).filter(
            CapitalMarketAssumption.is_current == 1, CapitalMarketAssumption.deleted_at.is_(None)))


def _seed_house_assumptions(client, session_factory) -> dict:
    """Hausannahme wie nach dem ersten Strategielauf (Jurisdiktion leer)."""
    from services.portfolio_engine import ensure_runtime_reference_data

    with session_factory() as session:
        ensure_runtime_reference_data(session, "k26-admin")
        session.commit()
    seeded = client.get("/capital-market-assumptions/current")
    assert seeded.status_code == 200, seeded.text
    with session_factory() as session:
        assert session.get(CapitalMarketAssumption, seeded.json()["id"]).jurisdiction is None
    return seeded.json()


def test_approving_a_superseded_assumption_set_version_is_a_conflict(client, session_factory):
    """Der Befund: Hausannahme v1 (Jurisdiktion leer) wird durch PUT von v2
    (Jurisdiktion CH, gleicher Name) abgeloest; die Freigabe der alten v1
    fand im eigenen Geltungsbereich keine Vorgaengerin und setzte sie
    zusaetzlich aktuell -> UNIQUE ux_cma_one_current -> 500."""
    v1 = _seed_house_assumptions(client, session_factory)
    v2 = client.put("/capital-market-assumptions", json={"valid_from": v1["valid_from"]})
    assert v2.status_code == 200, v2.text
    assert v2.json()["assumption_set_name"] == v1["assumption_set_name"]
    assert _current_cma_ids(session_factory) == [v2.json()["id"]]

    response = client.post(f"/capital-market-assumptions/{v1['id']}/approve")
    assert response.status_code == 409, response.text
    assert v1["assumption_set_name"] in response.json()["detail"]
    assert "bereits eine andere Version aktuell" in response.json()["detail"]
    assert _current_cma_ids(session_factory) == [v2.json()["id"]]


def test_new_assumption_set_with_a_name_current_elsewhere_is_a_conflict(client, session_factory):
    seeded = _seed_house_assumptions(client, session_factory)
    before = _current_cma_ids(session_factory)
    response = client.put(
        "/capital-market-assumptions", params={"jurisdiction": "DE"},
        json={"assumption_set_name": seeded["assumption_set_name"], "valid_from": seeded["valid_from"],
              "equity_intl_return_bps": 500},
    )
    assert response.status_code == 409, response.text
    assert "bereits eine andere Version aktuell" in response.json()["detail"]
    assert _current_cma_ids(session_factory) == before

    own_name = client.put(
        "/capital-market-assumptions", params={"jurisdiction": "DE"},
        json={"assumption_set_name": "K26 DE", "valid_from": seeded["valid_from"], "equity_intl_return_bps": 500},
    )
    assert own_name.status_code == 200, own_name.text


# Codex H-287 (17.12.): die Vorpruefung schliesst das Rennen und eine fuer die
# Sitzung unsichtbare Zeile (PostgreSQL-RLS) nicht aus. ``_blind_precheck``
# stellt genau diesen Zustand her: die kollidierende aktuelle Zeile existiert,
# die Vorpruefung sieht sie nicht -- erst der Index meldet den Konflikt.
# Echtes Rennen auf PostgreSQL: test_postgres_k26_cma_name_conflict_live.py.

def _blind_precheck(monkeypatch):
    import routers.allocation as allocation_router
    import routers.jurisdiction as jurisdiction_router

    for module in (allocation_router, jurisdiction_router):
        monkeypatch.setattr(module, "current_cma_name_conflict", lambda *args, **kwargs: None)


def test_name_conflict_found_only_by_the_index_is_a_conflict_on_create(client, session_factory, monkeypatch):
    seeded = _seed_house_assumptions(client, session_factory)
    before = _current_cma_ids(session_factory)
    _blind_precheck(monkeypatch)
    response = client.put(
        "/capital-market-assumptions", params={"jurisdiction": "DE"},
        json={"assumption_set_name": seeded["assumption_set_name"], "valid_from": seeded["valid_from"],
              "equity_intl_return_bps": 500},
    )
    assert response.status_code == 409, response.text
    assert "bereits eine andere Version aktuell" in response.json()["detail"]
    assert "UNIQUE" not in response.text and seeded["id"] not in response.text
    assert _current_cma_ids(session_factory) == before


def test_name_conflict_found_only_by_the_index_is_a_conflict_on_approve(client, session_factory, monkeypatch):
    v1 = _seed_house_assumptions(client, session_factory)
    v2 = client.put("/capital-market-assumptions", json={"valid_from": v1["valid_from"]})
    assert v2.status_code == 200, v2.text
    _blind_precheck(monkeypatch)
    response = client.post(f"/capital-market-assumptions/{v1['id']}/approve")
    assert response.status_code == 409, response.text
    assert "bereits eine andere Version aktuell" in response.json()["detail"]
    assert _current_cma_ids(session_factory) == [v2.json()["id"]]
    # Nichts halb geschrieben: die alte Version ist weder aktuell noch freigegeben.
    with session_factory() as session:
        old = session.get(CapitalMarketAssumption, v1["id"])
        assert old.is_current == 0 and old.status == v1["status"]


@pytest.mark.parametrize("path", ["create", "approve"])
def test_other_integrity_errors_are_not_reported_as_a_name_conflict(client, session_factory, monkeypatch, path):
    """Nur ``ux_cma_one_current`` wird zum 409. Ein anderer Integritaetsfehler
    (hier: Fremdschluessel des Protokolleintrags) bleibt ein Serverfehler und
    wird nicht als Namenskonflikt ausgegeben."""
    from sqlalchemy.exc import IntegrityError

    import routers.allocation as allocation_router
    import routers.jurisdiction as jurisdiction_router

    seeded = _seed_house_assumptions(client, session_factory)

    def broken_log(*args, **kwargs):
        raise IntegrityError("INSERT INTO audit_log", {}, Exception("FOREIGN KEY constraint failed"))

    monkeypatch.setattr(allocation_router, "log", broken_log)
    monkeypatch.setattr(jurisdiction_router, "log", broken_log)
    if path == "create":
        response = client.put("/capital-market-assumptions", json={"valid_from": seeded["valid_from"]})
    else:
        response = client.post(f"/capital-market-assumptions/{seeded['id']}/approve")
    assert response.status_code == 500, response.text
    assert "bereits eine andere Version aktuell" not in response.text


@pytest.mark.parametrize("message, sqlstate, constraint, expected", [
    ("UNIQUE constraint failed: capital_market_assumptions.assumption_set_name", None, None, True),
    ("UNIQUE constraint failed: capital_market_assumptions.id", None, None, False),
    ("UNIQUE constraint failed: capital_market_assumptions.assumption_set_name, "
     "capital_market_assumptions.version", None, None, False),
    ("FOREIGN KEY constraint failed", None, None, False),
    ("NOT NULL constraint failed: capital_market_assumptions.valid_from", None, None, False),
    ("duplicate key value violates unique constraint", "23505", "ux_cma_one_current", True),
    ("duplicate key value violates unique constraint", "23505", "capital_market_assumptions_pkey", False),
    ("violates foreign key constraint", "23503", "ux_cma_one_current", False),
    ("violates check constraint", "23514", None, False),
])
def test_only_the_one_current_index_counts_as_a_name_conflict(message, sqlstate, constraint, expected):
    from sqlalchemy.exc import IntegrityError

    from services.jurisdiction.resolve import is_current_cma_name_violation

    class _Diag:
        constraint_name = constraint

    class _Orig(Exception):
        pass

    orig = _Orig(message)
    if sqlstate is not None:
        orig.sqlstate, orig.diag = sqlstate, _Diag()
    assert is_current_cma_name_violation(IntegrityError("stmt", {}, orig)) is expected


# -- (d) Demo-Systemfall ------------------------------------------------------

def _load_demo_case(client) -> dict:
    response = client.post("/admin/system/foundation-example")
    assert response.status_code == 200, response.text
    return response.json()


def test_reloading_an_edited_demo_case_is_a_conflict_not_a_server_error(client, session_factory):
    demo = _load_demo_case(client)
    assert client.post("/admin/system/foundation-example").status_code == 200  # unveraendert: idempotent

    with session_factory() as session:
        position = session.query(WealthPosition).filter(
            WealthPosition.client_id == demo["client_id"], WealthPosition.deleted_at.is_(None),
        ).order_by(WealthPosition.current_value_rappen.desc()).first()
        position.current_value_rappen = int(position.current_value_rappen) // 4
        session.commit()

    response = client.post("/admin/system/foundation-example")
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail.startswith("Der vorhandene Demo-Systemfall wurde bearbeitet")
    assert "löschen und neu laden" in detail
    # der Fall selbst bleibt unangetastet
    assert _scalar(session_factory, "SELECT COUNT(*) FROM mandates WHERE mandate_number = :n",
                   n=FOUNDATION_MANDATE_NUMBER) == 1


def test_demo_case_with_due_diligence_and_tax_residency_can_be_purged(client, session_factory):
    demo = _load_demo_case(client)
    with session_factory() as session:
        session.add(ClientDueDiligence(id="k26-dd", client_id=demo["client_id"], created_at=NOW, updated_at=NOW))
        session.add(ClientTaxResidency(id="k26-tax", client_id=demo["client_id"], country_code="CH", created_at=NOW))
        session.commit()

    response = client.post("/admin/system/foundation-example/purge")
    assert response.status_code == 200, response.text
    deleted = response.json()["deleted"]
    assert deleted["client_due_diligence"] == 1 and deleted["client_tax_residencies"] == 1
    assert _scalar(session_factory, "SELECT COUNT(*) FROM clients WHERE client_number = :n",
                   n=FOUNDATION_CLIENT_NUMBER) == 0


@pytest.mark.parametrize("path", ["/admin/system/foundation-example/purge", "/admin/system/clients/{client_id}/purge-demo"])
def test_demo_case_purge_with_undeletable_dependents_is_a_conflict_and_changes_nothing(client, session_factory, path):
    """Zeilen ausserhalb des Loeschplans mit Fremdschluessel auf den Fall (im
    Befund u.a. unveraenderliche Publikationsentscheide): vorher FOREIGN KEY
    constraint failed mitten im Loeschen -> 500."""
    demo = _load_demo_case(client)
    with session_factory() as session:
        session.execute(text(
            "CREATE TABLE k26_evidence (id TEXT PRIMARY KEY, mandate_id TEXT NOT NULL REFERENCES mandates(id))"))
        session.execute(text("INSERT INTO k26_evidence VALUES ('e1', :m)"), {"m": demo["mandate_id"]})
        session.commit()
    counts_before = {t: _scalar(session_factory, f"SELECT COUNT(*) FROM {t}")
                     for t in ("clients", "mandates", "wealth_positions", "goals", "target_allocations")}

    response = client.post(path.format(client_id=demo["client_id"]))
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail.startswith("Der Demo-Systemfall kann nicht gelöscht werden")
    assert "k26_evidence: 1" in detail
    assert {t: _scalar(session_factory, f"SELECT COUNT(*) FROM {t}") for t in counts_before} == counts_before
    with session_factory() as session:
        assert session.query(Mandate).filter(Mandate.id == demo["mandate_id"]).count() == 1
