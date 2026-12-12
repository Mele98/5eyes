"""K-28 (H-282): Produktnachweise liessen sich nur einzeln erfassen
(POST /products/{product_id}/evidence). Bei einem Katalog mit vielen
Produkten x 6 Nachweisarten ist das fuer die PM-Arbeit nicht machbar.

POST /products/evidence/import nimmt viele Zeilen, prueft jede mit
denselben Regeln wie der Einzelweg, legt nur Entwuerfe an (Freigabe
bleibt Vier Augen) und meldet Fehler je Zeile, ohne die gueltigen Zeilen
zu verwerfen.
"""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Base, get_db
from main import app
from models.product_eligibility import ProductEvidenceItem
from models.review import Product
from models.users import User
from product_evidence_test_support import synthetic_values
from services.auth import get_current_user, require_admin

TENANT = "tenant-k28"
NOW = "2026-12-01T00:00:00.000Z"


@pytest.fixture()
def session_factory(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'k28.db'}", connect_args={"check_same_thread": False})
    SF = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    yield SF
    engine.dispose()


@pytest.fixture()
def admin_user():
    return User(id="admin-k28", tenant_id=TENANT, username="admin-k28", password_hash="h",
                full_name="Admin K28", role="admin", is_active=1, created_at=NOW, updated_at=NOW)


@pytest.fixture()
def client(session_factory, admin_user):
    def override_get_db():
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[require_admin] = lambda: admin_user
    app.dependency_overrides[get_current_user] = lambda: admin_user
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def _product(SF, pid: str) -> Product:
    with SF() as s:
        p = Product(id=pid, tenant_id=TENANT, product_name=f"Fonds {pid}", product_type="Fonds",
                    asset_class="Aktien", isin=f"CH00000000{pid[-2:]}", ter_bps=20, is_active=1,
                    created_at=NOW, updated_at=NOW)
        s.add(p)
        s.commit()
        return p


def _row(product, kind, **overrides) -> dict:
    values = synthetic_values(product, kind, **overrides)
    values["product_id"] = product.id
    return values


def test_bulk_import_creates_valid_rows_and_reports_each_bad_row(client, session_factory):
    p1, p2 = _product(session_factory, "prod-k28-01"), _product(session_factory, "prod-k28-02")
    items = [
        _row(p1, "costs"),
        _row(p2, "kid"),
        _row(p1, "liquidity", source_document_sha256="kein-hash"),   # Formatfehler
        {**_row(p1, "currency"), "product_id": "gibt-es-nicht"},     # unbekanntes Produkt
    ]
    res = client.post("/products/evidence/import", json={"items": items})
    assert res.status_code == 201, res.text
    body = res.json()
    assert sorted((r["product_id"], r["evidence_kind"]) for r in body["created"]) == [
        ("prod-k28-01", "costs"), ("prod-k28-02", "kid")]
    assert all(r["status"] == "draft" for r in body["created"])
    errors = {e["index"]: e for e in body["errors"]}
    assert sorted(errors) == [2, 3]
    assert "source_document_sha256" in errors[2]["detail"]
    assert errors[3]["product_id"] == "gibt-es-nicht"
    assert "nicht gefunden" in errors[3]["detail"]
    with session_factory() as s:
        stored = s.query(ProductEvidenceItem).all()
        assert len(stored) == 2
        assert {r.tenant_id for r in stored} == {TENANT}


def test_bulk_import_matches_single_entry_for_the_same_row(client, session_factory):
    p = _product(session_factory, "prod-k28-03")
    single = client.post(f"/products/{p.id}/evidence", json=synthetic_values(p, "costs"))
    assert single.status_code == 201, single.text
    bulk = client.post("/products/evidence/import", json={"items": [_row(p, "kid")]})
    assert bulk.status_code == 201, bulk.text
    a, b = single.json(), bulk.json()["created"][0]
    assert a["product_id"] == b["product_id"] and a["stable_instrument_id"] == b["stable_instrument_id"]
    assert a["status"] == b["status"] == "draft"


def test_bulk_import_rejects_empty_and_oversized_requests(client):
    assert client.post("/products/evidence/import", json={"items": []}).status_code == 422
    assert client.post("/products/evidence/import", json={"items": [{}] * 501}).status_code == 422


# --- Maske: Datei-Import (Node-Harness der C-COMP-02-Maske) -----------------

from tests.test_c_comp_02_frontend import _run  # noqa: E402

_ACT = """
API.post = async function(p, b){ calls.push(['POST', p, b]);
  return {created: [{}], errors: [{index: 1, detail: 'source_document_sha256: ungültig'}]}; };
node('pe-import-file').files = [{text: async function(){ return %s; }}];
await nodes['pe-import'].click();
"""


def test_mask_imports_file_and_maps_identity_to_product(tmp_path):
    rows = [{"stable_instrument_id": "ISIN1", "evidence_kind": "kid"},
            {"product_id": "p9", "evidence_kind": "costs"},
            {"stable_instrument_id": "UNBEKANNT", "evidence_kind": "kid"}]
    out = _run(tmp_path, act=_ACT % repr(json.dumps(rows)))
    posts = [c for c in out["calls"] if c[0] == "POST"]
    assert len(posts) == 1 and posts[0][1] == "/products/evidence/import"
    assert [r["product_id"] for r in posts[0][2]["items"]] == ["p1", "p9", None]
    assert not out["errors"]


def test_mask_rejects_non_list_file_without_request(tmp_path):
    out = _run(tmp_path, act=_ACT % repr('{"kein": "Liste"}'))
    assert not [c for c in out["calls"] if c[0] == "POST"]
    assert out["errors"]
