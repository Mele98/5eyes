"""H285-11: Portfolio Management pflegt die Produktdaten der Firma selbst.

Vorher: 403 auf Produktliste, Erfassung, Import, Nachweis-Entwurf und Preise.
Jetzt (Owner-Entscheid): das Portfolio Management darf diese Daten pflegen; jede
Freigabe und das Schliessen freigegebener Nachweise bleiben, wo sie waren.
Berater und Lesende bleiben unveraendert gesperrt.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
TESTS_ROOT = Path(__file__).resolve().parent
for path in (BACKEND_ROOT, TESTS_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from main import app  # noqa: E402
from models.product_eligibility import ProductEvidenceItem  # noqa: E402
from models.review import Product  # noqa: E402
from product_evidence_test_support import synthetic_values  # noqa: E402
from test_optimizer_shadow_mode import session_factory  # noqa: E402,F401
from test_products_fund_universe import _client_for, _seed_tenants  # noqa: E402

FIRM = "firm-h285-11"
PM = "portfolio_management"
PRODUCT = {"product_name": "Hausfonds PM", "product_type": "Fonds", "asset_class": "Aktien", "currency": "CHF",
           "isin": "ZZ000H285117", "ter_bps": 25, "suitability_profile_from": 1, "suitability_profile_to": 10}
CSV = ("product_name,product_type,asset_class,currency,isin,ter_bps,suitability_profile_from,suitability_profile_to\n"
       "Importfonds PM,Fonds,Aktien,CHF,ZZ000H285125,30,1,10\n").encode("utf-8")


def _evidence_body(session_factory, product_id: str) -> dict:
    with session_factory() as db:
        values = synthetic_values(db.get(Product, product_id), "kid")
    body = {key: value for key, value in values.items() if value is not None}
    body.setdefault("retrieved_at", "2026-12-01T08:00:00Z")
    return body


def test_portfolio_management_maintains_products_evidence_drafts_and_prices(session_factory):
    _seed_tenants(session_factory, [FIRM])
    try:
        with _client_for(session_factory, user_id="u-pm", tenant_id=FIRM, role=PM) as client:
            created = client.post("/products", json=PRODUCT)
            assert created.status_code == 201, created.text
            product_id = created.json()["id"]
            assert created.json()["tenant_id"] == FIRM
            assert [p["id"] for p in client.get("/products").json()] == [product_id]
            changed = client.put(f"/products/{product_id}", json={"ter_bps": 27})
            assert changed.status_code == 200, changed.text
            imported = client.post("/products/import/csv", files={"file": ("f.csv", CSV, "text/csv")})
            assert imported.status_code == 201, imported.text
            assert imported.json()["created"] == 1
            assert client.get("/products/import/csv/template").status_code == 200
            assert client.get("/products/export/csv").status_code == 200
            assert client.get("/product-universe").status_code == 200
            assert client.get("/products/evidence/overview").status_code == 200
            draft = client.post(f"/products/{product_id}/evidence", json=_evidence_body(session_factory, product_id))
            assert draft.status_code == 201, draft.text
            assert draft.json()["status"] == "draft"
            assert client.get("/admin/prices/status").status_code == 200
            assert client.get("/admin/prices/mapping-gaps").status_code == 200
    finally:
        app.dependency_overrides.clear()
    with session_factory() as db:
        row = db.query(ProductEvidenceItem).filter(ProductEvidenceItem.product_id == product_id).one()
        assert (row.status, row.tenant_id, row.created_by) == ("draft", FIRM, "u-pm")


def test_portfolio_management_cannot_approve_or_close_and_keeps_no_admin_rights(session_factory):
    _seed_tenants(session_factory, [FIRM])
    try:
        with _client_for(session_factory, user_id="u-pm", tenant_id=FIRM, role=PM) as client:
            product_id = client.post("/products", json=PRODUCT).json()["id"]
            draft = client.post(f"/products/{product_id}/evidence", json=_evidence_body(session_factory, product_id)).json()
            seen = [{"id": draft["id"], "canonical_payload_hash": draft["canonical_payload_hash"]}]
            for method, path, body in (
                ("post", f"/products/{product_id}/evidence/approve", {"seen": seen}),
                ("post", f"/products/evidence/{draft['id']}/retire", {}),
                ("post", f"/products/evidence/{draft['id']}/revoke", {}),
                ("post", f"/products/{product_id}/eligibility-rule/approve", {}),
                ("get", "/products/eligibility-drafts", None),
                ("get", "/users", None),
            ):
                response = getattr(client, method)(path, **({"json": body} if body is not None else {}))
                assert response.status_code == 403, (path, response.status_code, response.text)
    finally:
        app.dependency_overrides.clear()
    with session_factory() as db:
        assert db.query(ProductEvidenceItem).filter(ProductEvidenceItem.status != "draft").count() == 0


@pytest.mark.parametrize("role", ["advisor", "readonly", "compliance_reviewer", "client"])
def test_other_roles_stay_locked_out_of_product_maintenance(session_factory, role):
    _seed_tenants(session_factory, [FIRM])
    try:
        with _client_for(session_factory, user_id=f"u-{role}", tenant_id=FIRM, role=role) as client:
            for method, path, kwargs in (
                ("post", "/products", {"json": PRODUCT}),
                ("post", "/products/import", {"json": {"products": [PRODUCT]}}),
                ("post", "/products/import/csv", {"files": {"file": ("f.csv", CSV, "text/csv")}}),
                ("post", "/products/p-x/evidence", {"json": {}}),
                ("get", "/products/evidence/overview", {}),
                ("post", "/admin/prices/refresh", {}),
            ):
                response = getattr(client, method)(path, **kwargs)
                assert response.status_code == 403, (role, path, response.status_code)
    finally:
        app.dependency_overrides.clear()
    with session_factory() as db:
        assert db.query(Product).filter(Product.tenant_id == FIRM).count() == 0
