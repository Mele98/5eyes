"""H-299 P3 (Owner-Test 21.12.2026): automatisch erzeugte Cashflows anpassen.

Der Berater uebernimmt einen abgeleiteten Posten (Hypothekarzins, Mietertrag,
Liquiditaetszins) als eigene Cashflow-Zeile und passt Betrag, Beginn und Ende
an. Pruefungen:

* keine Doppelzaehlung: solange die Zeile besteht, entfaellt der abgeleitete
  Posten in jedem Pfad (Liste, Summe, IST-Tabelle; Engine/Bericht/
  Risikofaehigkeit ueber dieselbe Funktion, AST-Probe unten);
* Herkunft erkennbar: Id ``auto.<art>.<position>.<token>``, Vorschlag mit
  ``include_adjusted=true`` samt ``adjusted_by``;
* Bearbeitung ueberlebt Neuladen/Neuberechnung (echte DB-Zeile);
* Zuruecksetzen = Zeile loeschen -> Vorschlag gilt wieder;
* Quelle weg (Position geloescht) -> Anpassung endet mit.
"""
from __future__ import annotations

import ast
import datetime
import sys
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from database import Base, get_db
from main import app
from models.clients import Client
from models.users import User
from models.wealth import Cashflow, WealthPosition
from services.auth import get_current_user
from services.wealth_cashflows import (
    adjusted_cashflow_id,
    adjusted_derived_ids,
    adjusted_derived_target,
    derive_wealth_cashflows,
    mortgage_interest_adjustment_series,
)


def _now() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat().replace("+00:00", "Z")


@pytest.fixture()
def session_factory(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'h299_p3.db'}", connect_args={"check_same_thread": False})
    factory = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    try:
        yield factory
    finally:
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


@pytest.fixture()
def advisor_user():
    return User(id="adv-h299p3", username="adv", password_hash="h", full_name="Berater Test",
                role="advisor", is_active=1, created_at=_now(), updated_at=_now())


@pytest.fixture()
def api(session_factory, advisor_user):
    def override_db():
        with session_factory() as s:
            yield s
    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = lambda: advisor_user
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def _client(session_factory, advisor_id) -> str:
    cid = str(uuid.uuid4())
    with session_factory() as s:
        s.add(Client(id=cid, client_number=f"P3-{cid[:6]}", first_name="Holger", last_name="Test",
                     advisor_id=advisor_id, created_at=_now(), updated_at=_now()))
        s.commit()
    return cid


def _position(session_factory, cid, **fields) -> str:
    pid = str(uuid.uuid4())
    with session_factory() as s:
        s.add(WealthPosition(
            id=pid, client_id=cid, label=fields.pop("label", "P"),
            position_type=fields.pop("position_type", "Depot"),
            assignment=fields.pop("assignment", "Anderes Vermögen"),
            current_value_rappen=fields.pop("current_value_rappen", 0),
            currency="CHF", is_active=1, created_at=_now(), updated_at=_now(), **fields,
        ))
        s.commit()
    return pid


def _house(session_factory, cid, label="Renditeobjekt", rent=24_000_00) -> str:
    return _position(session_factory, cid, label=label, position_type="Immobilien",
                     current_value_rappen=900_000_00, property_rental_income_rappen=rent)


def _income(api, cid) -> int:
    return api.get(f"/clients/{cid}/cashflow-summary").json()["recurring_income_rappen"]


def _rent_rows(api, cid, **params) -> list[dict]:
    query = "?include_adjusted=true" if params.get("include_adjusted") else ""
    return [r for r in api.get(f"/clients/{cid}/cashflows-derived{query}").json() if r["id"].startswith("derived:rental_income:")]


def test_adopted_rent_counts_once_and_keeps_its_origin(api, session_factory, advisor_user):
    cid = _client(session_factory, advisor_user.id)
    pid = _house(session_factory, cid)
    before = _income(api, cid)
    assert before == 24_000_00
    [row] = _rent_rows(api, cid)
    assert row["adjustable"] is True

    r = api.post(f"/clients/{cid}/cashflows-derived/adjust", json={"derived_id": row["id"]})
    assert r.status_code == 201, r.text
    new_id = r.json()["id"]
    assert new_id.startswith(f"auto.rental_income.{pid}.")
    assert adjusted_derived_target(new_id) == f"derived:rental_income:{pid}"

    # Uebernahme aendert nichts am Betrag: genau einmal gezaehlt.
    assert _income(api, cid) == before
    assert _rent_rows(api, cid) == []
    [own] = [c for c in api.get(f"/clients/{cid}/cashflows").json() if c["id"] == new_id]
    assert own["label"] == "Mieteinnahmen: Renditeobjekt" and own["amount_rappen"] == 24_000_00
    assert own["notes"] == "Mieteinnahmen" and own["frequency"] == "jährlich" and own["is_included"] == 1
    # Vorschlag bleibt sichtbar (Herkunft), markiert als ersetzt.
    [suggestion] = _rent_rows(api, cid, include_adjusted=True)
    assert suggestion["adjusted_by"] == new_id and suggestion["amount_rappen"] == 24_000_00

    # Zweimal uebernehmen geht nicht.
    assert api.post(f"/clients/{cid}/cashflows-derived/adjust", json={"derived_id": row["id"]}).status_code == 409


def test_edit_survives_reload_and_projection_uses_the_edited_row(api, session_factory, advisor_user):
    cid = _client(session_factory, advisor_user.id)
    _house(session_factory, cid)
    [row] = _rent_rows(api, cid)
    new_id = api.post(f"/clients/{cid}/cashflows-derived/adjust", json={"derived_id": row["id"]}).json()["id"]
    end_year = datetime.date.today().year + 1
    # Bestehender Doppelerfassungs-Schutz (Label "Miet...") greift fuer die
    # uebernommene Zeile nicht: sie ersetzt den Vorschlag.
    r = api.put(f"/clients/{cid}/cashflows/{new_id}",
                json={"amount_rappen": 18_000_00, "valid_until": f"{end_year}-12-31"})
    assert r.status_code == 200, r.text
    assert _income(api, cid) == 18_000_00
    projection = api.get(f"/clients/{cid}/cashflow-projection?horizon_years=4").json()
    years = projection["years"]
    # [INT] x H300-01 (#1139): das erste Jahr zaehlt die Restmonate ab dem
    # Bewertungsstichtag anteilig (first_year_months/12); 18 000/12 je Monat ist ganzzahlig.
    first_year_months = projection["first_year_months"]
    assert 1 <= first_year_months <= 12, projection
    assert [y["recurring_income_rappen"] for y in years[:2]] == [1_500_00 * first_year_months, 18_000_00]
    assert years[2]["recurring_income_rappen"] == 0 and years[3]["recurring_income_rappen"] == 0
    # Neues Laden: Anpassung unveraendert, Vorschlag unveraendert daneben.
    [own] = [c for c in api.get(f"/clients/{cid}/cashflows").json() if c["id"] == new_id]
    assert own["amount_rappen"] == 18_000_00
    assert _rent_rows(api, cid) == []
    assert _rent_rows(api, cid, include_adjusted=True)[0]["amount_rappen"] == 24_000_00


def test_reset_restores_the_suggestion(api, session_factory, advisor_user):
    cid = _client(session_factory, advisor_user.id)
    _house(session_factory, cid)
    [row] = _rent_rows(api, cid)
    new_id = api.post(f"/clients/{cid}/cashflows-derived/adjust", json={"derived_id": row["id"]}).json()["id"]
    api.put(f"/clients/{cid}/cashflows/{new_id}", json={"amount_rappen": 10_000_00})
    assert api.delete(f"/clients/{cid}/cashflows/{new_id}").status_code == 204
    assert _income(api, cid) == 24_000_00
    assert len(_rent_rows(api, cid)) == 1
    # danach erneut uebernehmbar (neue Id)
    again = api.post(f"/clients/{cid}/cashflows-derived/adjust", json={"derived_id": row["id"]})
    assert again.status_code == 201 and again.json()["id"] != new_id


def test_excluded_adjustment_still_replaces_the_suggestion(api, session_factory, advisor_user):
    cid = _client(session_factory, advisor_user.id)
    _house(session_factory, cid)
    [row] = _rent_rows(api, cid)
    new_id = api.post(f"/clients/{cid}/cashflows-derived/adjust", json={"derived_id": row["id"]}).json()["id"]
    assert api.put(f"/clients/{cid}/cashflows/{new_id}", json={"is_included": False}).status_code == 200
    assert _income(api, cid) == 0
    assert _rent_rows(api, cid) == []


def test_only_adjustable_kinds_and_existing_suggestions(api, session_factory, advisor_user):
    cid = _client(session_factory, advisor_user.id)
    mid = _position(session_factory, cid, label="Hypothek EFH", position_type="Hypothek",
                    assignment="Verbindlichkeit", current_value_rappen=500_000_00,
                    mortgage_interest_rate_bps=150, mortgage_amortization_rappen=10_000_00)
    rows = {r["id"]: r for r in api.get(f"/clients/{cid}/cashflows-derived").json()}
    assert rows[f"derived:mortgage_interest:{mid}"]["adjustable"] is True
    assert rows[f"derived:mortgage_amortization:{mid}"]["adjustable"] is False
    r = api.post(f"/clients/{cid}/cashflows-derived/adjust", json={"derived_id": f"derived:mortgage_amortization:{mid}"})
    assert r.status_code == 422 and "Vermögensposition" in r.json()["detail"]
    r = api.post(f"/clients/{cid}/cashflows-derived/adjust", json={"derived_id": f"derived:rental_income:{mid}"})
    assert r.status_code == 404
    # Hypothekarzins uebernehmen: Ausgabe zaehlt genau einmal.
    expense = api.get(f"/clients/{cid}/cashflow-summary").json()["recurring_expense_rappen"]
    r = api.post(f"/clients/{cid}/cashflows-derived/adjust", json={"derived_id": f"derived:mortgage_interest:{mid}"})
    assert r.status_code == 201
    assert api.get(f"/clients/{cid}/cashflow-summary").json()["recurring_expense_rappen"] == expense


def test_other_client_cannot_adjust(api, session_factory, advisor_user):
    cid = _client(session_factory, "someone-else")
    _house(session_factory, cid)
    r = api.post(f"/clients/{cid}/cashflows-derived/adjust", json={"derived_id": "derived:rental_income:x"})
    assert r.status_code in (403, 404)


def test_deleting_the_source_position_ends_the_adjustment(api, session_factory, advisor_user):
    cid = _client(session_factory, advisor_user.id)
    pid = _house(session_factory, cid)
    [row] = _rent_rows(api, cid)
    new_id = api.post(f"/clients/{cid}/cashflows-derived/adjust", json={"derived_id": row["id"]}).json()["id"]
    assert api.delete(f"/clients/{cid}/wealth-positions/{pid}").status_code == 204
    assert all(c["id"] != new_id for c in api.get(f"/clients/{cid}/cashflows").json())
    assert _income(api, cid) == 0


def test_adjusted_rent_does_not_block_a_second_property(api, session_factory, advisor_user):
    cid = _client(session_factory, advisor_user.id)
    _house(session_factory, cid)
    [row] = _rent_rows(api, cid)
    api.post(f"/clients/{cid}/cashflows-derived/adjust", json={"derived_id": row["id"]})
    r = api.post(f"/clients/{cid}/wealth-positions", json={
        "label": "Ferienwohnung", "position_type": "Immobilien", "assignment": "Anderes Vermögen",
        "current_value_rappen": 500_000_00, "currency": "CHF", "property_rental_income_rappen": 12_000_00,
    })
    assert r.status_code == 201, r.text
    assert _income(api, cid) == 36_000_00


def test_pure_functions_and_interest_correction():
    pid = "p1"
    pos = type("Pos", (), dict(
        id=pid, client_id="c", label="H", position_type="Hypothek", assignment="Verbindlichkeit",
        currency="CHF", current_value_rappen=-500_000_00, mortgage_interest_rate_bps=150,
        mortgage_amortization_rappen=0, mortgage_amortization_type=None, mortgage_type="SARON",
        mortgage_maturity_date=None, is_active=1, deleted_at=None,
    ))()
    did = f"derived:mortgage_interest:{pid}"
    cf_id = adjusted_cashflow_id(did, "abc123")
    assert cf_id == "auto.mortgage_interest.p1.abc123"
    row = type("Row", (), dict(id=cf_id, is_active=1, deleted_at=None, is_included=0))()
    gone = type("Row", (), dict(id=cf_id, is_active=0, deleted_at="x"))()
    assert adjusted_derived_ids([row]) == {did}
    assert adjusted_derived_ids([gone]) == frozenset()
    assert adjusted_derived_target("1234-uuid") is None
    assert adjusted_derived_target("auto.mortgage_amortization.p1.x") is None
    with pytest.raises(ValueError):
        adjusted_cashflow_id(f"derived:mortgage_amortization:{pid}", "x")
    assert [d.id for d in derive_wealth_cashflows([pos])] == [did]
    assert derive_wealth_cashflows([pos], adjusted_ids={did}) == []
    assert [d.id for d in derive_wealth_cashflows([pos], adjusted_ids={did}, include_adjusted=True)] == [did]
    # Projektionskorrektur (Refinanzierung) entfaellt fuer die uebernommene Zinszeile.
    import services.wealth_cashflows as wc
    original = wc.mortgage_projection_enabled
    wc.mortgage_projection_enabled = lambda: True
    try:
        assert any(mortgage_interest_adjustment_series([pos], 8, 2026))
        assert not any(mortgage_interest_adjustment_series([pos], 8, 2026, adjusted_ids={did}))
    finally:
        wc.mortgage_projection_enabled = original


_PRODUCTION = [BACKEND_ROOT / "services", BACKEND_ROOT / "routers"]


def _calls(name: str):
    for root in _PRODUCTION:
        for path in sorted(root.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    fn = node.func
                    called = fn.id if isinstance(fn, ast.Name) else getattr(fn, "attr", None)
                    if called == name:
                        yield path.relative_to(BACKEND_ROOT).as_posix(), node


@pytest.mark.parametrize("name", ["derive_wealth_cashflows", "mortgage_interest_adjustment_series"])
def test_every_production_path_applies_the_adjustments(name):
    """Liste, IST-Tabelle, Engine (Generate + Rebuild), Bericht und
    Risikofaehigkeit leiten unabhaengig ab: jeder Aufruf muss die
    Anpassungen anwenden, sonst zaehlt ein uebernommener Posten doppelt."""
    calls = list(_calls(name))
    assert len(calls) >= 2, calls
    missing = [
        f"{path}:{node.lineno}" for path, node in calls
        if "adjusted_ids" not in {kw.arg for kw in node.keywords}
    ]
    assert not missing, f"{name} ohne adjusted_ids: {missing}"
    where = {path for path, _ in calls}
    if name == "derive_wealth_cashflows":
        assert {"routers/clients.py", "services/portfolio_engine.py", "services/advisory_report.py",
                "services/risk_capacity_plausibility.py"} <= where, where
