"""H-224 Vollaudit (Rollen-Matrix, Datenschutz-Pruefung): Regressionen.

1. GET /clients/{id}/nationalities brach immer mit 500 ab (Filter auf eine
   nicht existierende Spalte ``deleted_at``).
2. DSG Art. 25: die Auskunft fuehrt jede Tabelle des Loeschinventars -- vorher
   fehlten 36 Tabellen still bei ``complete: true``; Geheimnisse bleiben draussen.
3. DSG Art. 32: die Loeschung leert die archivierten PDF-Bytes
   (``contract_documents.pdf_base64``), die denselben Inhalt wie ``content_json`` tragen.
4. Demo-Systemfall: Kunde, Mandat und Vermoegen tragen den Mandanten des Kontos
   (vorher RLS-Abbruch mit 500 auf PostgreSQL).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import configure_mappers, sessionmaker

BACKEND_ROOT = Path(__file__).resolve().parents[1]
for _p in (str(BACKEND_ROOT), str(BACKEND_ROOT / "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from test_client_erasure import (  # noqa: E402,F401
    _erase_via_privacy_executor,
    _scalar,
    _seed_full_client_chain,
    session_factory,
)
from database import Base, get_db  # noqa: E402
from main import app  # noqa: E402
from services.auth import get_current_user  # noqa: E402

configure_mappers()


@pytest.fixture()
def admin_api(session_factory):
    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    admin = SimpleNamespace(id="admin-erasure", full_name="Admin", email="admin@example.test",
                            role="admin", tenant_id=None, is_active=1)
    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = lambda: admin
    with TestClient(app) as client:
        yield client
    app.dependency_overrides.clear()


def test_list_nationalities_returns_rows_primary_first(admin_api, session_factory):
    with session_factory() as s:
        ids = _seed_full_client_chain(s)
        s.execute(text("INSERT INTO client_nationalities (id, client_id, country_code, is_primary, created_at) "
                       "VALUES ('nat-zz', :c, 'DE', 0, '2020-01-01T00:00:00Z')"), {"c": ids["client_id"]})
        s.commit()
    r = admin_api.get(f"/clients/{ids['client_id']}/nationalities")
    assert r.status_code == 200, r.text
    rows = r.json()
    assert [row["country_code"] for row in rows][0] == "CH" and {"CH", "DE"} == {row["country_code"] for row in rows}


def test_export_covers_every_inventory_table_without_secrets(session_factory):
    from services import data_export
    from services import privacy_erasure_inventory as inventory
    from services.privacy_subject_requests import EXPORT_SECTIONS

    with session_factory() as s:
        ids = _seed_full_client_chain(s)
        s.commit()
        export = data_export.export_client_data(s, ids["client_id"])
    tables = {data_export._SECTION_TABLES.get(name, name) for name in export["sections"]}
    missing = set(inventory.PERSONAL_DATA_INVENTORY) - tables - set(data_export.EXPORT_SECRET_TABLES)
    assert not missing, f"Inventartabellen fehlen in der Auskunft: {sorted(missing)}"
    assert set(export["sections"]) == set(EXPORT_SECTIONS)
    assert export["complete"] is True, export["section_errors"]
    # Portalkonto ist enthalten -- ohne Zugangsgeheimnisse.
    users = export["sections"]["users"]
    assert users and users[0]["id"] == "client-user-e1"
    blob = json.dumps(export["sections"], ensure_ascii=False)
    for column in data_export.EXPORT_SECRET_COLUMNS:
        assert f'"{column}"' not in blob, column
    assert "client_pii_keys" not in export["sections"]


def test_erasure_clears_archived_pdf_bytes(session_factory):
    with session_factory() as s:
        ids = _seed_full_client_chain(s)
        s.execute(text("UPDATE contract_documents SET pdf_base64 = 'JVBERi0xLjQKSGFucyBNdXN0ZXI=' WHERE id='doc-e1'"))
        s.commit()
    _erase_via_privacy_executor(session_factory, ids["client_id"], "Loeschung gemaess DSG Art. 32.")
    with session_factory() as s:
        assert _scalar(s, "SELECT pdf_base64 FROM contract_documents WHERE id='doc-e1'") is None
    from services import privacy_erasure_inventory as inventory
    cols = {c for cat in inventory.PERSONAL_DATA_INVENTORY["contract_documents"].categories for c in cat.columns}
    assert "pdf_base64" in cols


def test_foundation_example_records_carry_account_tenant(tmp_path):
    from models.clients import Client
    from models.mandates import Mandate
    from models.tenant import Tenant
    from models.users import User
    from models.wealth import WealthPosition
    from services.foundation_example import upsert_foundation_example_case

    engine = create_engine(f"sqlite:///{tmp_path / 'demo.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    s = sessionmaker(bind=engine, expire_on_commit=False)()
    try:
        now = "2026-12-04T00:00:00.000Z"
        s.add(Tenant(id="firma-x", display_name="Firma X", slug="firma-x", created_at=now, updated_at=now))
        adv = User(id="adv-x", username="adv-x", password_hash="h", full_name="Advisor", role="advisor",
                   is_active=1, tenant_id="firma-x", created_at=now, updated_at=now)
        s.add(adv)
        s.commit()
        upsert_foundation_example_case(s, adv)
        s.commit()
        client = s.query(Client).filter(Client.client_number == "EX-FOUNDATION-01").one()
        assert client.tenant_id == "firma-x"
        assert {m.tenant_id for m in s.query(Mandate).filter(Mandate.client_id == client.id)} == {"firma-x"}
        assert {w.tenant_id for w in s.query(WealthPosition).filter(WealthPosition.client_id == client.id)} == {"firma-x"}
    finally:
        s.close()
        engine.dispose()


def test_super_admin_privacy_case_operator_unchanged_on_sqlite(session_factory):
    from routers.privacy import _require_case_operator

    with session_factory() as s:
        _require_case_operator(s, SimpleNamespace(id="op", role="super_admin", tenant_id=None))
