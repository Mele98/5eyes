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


# --- Codex H-287 (17.12.2026), B9 --------------------------------------------------
# (a) "FX bleibt gesperrt" war am Kopf nicht wahr; (b) der Einfirmentest belegte
# die Mehrfirmensicht nicht. Gleiche Matrix fuer eigene und fremde synthetische
# Produkte, je Betriebsart und Leserecht.

OTHER = "firm-h285-11-b"
FOREIGN = {**PRODUCT, "product_name": "Hausfonds Fremdfirma", "isin": "ZZ000H285133"}
FOREIGN_CSV = ("product_name,product_type,asset_class,currency,isin,ter_bps,suitability_profile_from,"
               "suitability_profile_to\nUebernahmeversuch,Fonds,Aktien,CHF,ZZ000H285133,99,1,10\n").encode("utf-8")


@pytest.mark.parametrize("strict", [False, True])
def test_portfolio_management_cannot_change_fx_rates(session_factory, monkeypatch, strict):
    from config import settings
    from models.fx_rate import FXRate

    monkeypatch.setattr(settings, "strict_tenant_isolation", strict)
    _seed_tenants(session_factory, [FIRM])
    body = {"rates": [{"currency": "USD", "rate": 0.91, "source": "Manual", "confirm_current": True}]}
    try:
        with _client_for(session_factory, user_id="u-pm", tenant_id=FIRM, role=PM) as client:
            response = client.put("/fx-rates", json=body)
            assert response.status_code == 403, response.text
            assert "Portfolio Management" in response.json()["detail"]
            assert client.post("/admin/dual-control/requests", json={
                "action": "fx_rate_change", "params": {"currency": "USD", "rate": 0.5}}).status_code in (403, 404, 422)
    finally:
        app.dependency_overrides.clear()
    with session_factory() as db:
        assert db.query(FXRate).count() == 0


def _ids(response):
    assert response.status_code == 200, response.text
    return {row["id"] for row in response.json()}


@pytest.mark.parametrize("strict", [False, True])
def test_two_firms_product_matrix_for_own_foreign_and_global_products(session_factory, monkeypatch, strict):
    from config import settings
    from test_products_fund_universe import _add_product

    monkeypatch.setattr(settings, "strict_tenant_isolation", strict)
    _seed_tenants(session_factory, [FIRM, OTHER])
    global_id = _add_product(session_factory, product_name="Katalogfonds global (Test)", tenant_id=None)
    try:
        with _client_for(session_factory, user_id="u-pm-b", tenant_id=OTHER, role=PM) as client:
            foreign_id = client.post("/products", json=FOREIGN).json()["id"]
        with _client_for(session_factory, user_id="u-pm", tenant_id=FIRM, role=PM) as client:
            own_id = client.post("/products", json=PRODUCT).json()["id"]
            # Sicht: eigene und globale Produkte, nie die der anderen Firma.
            assert _ids(client.get("/products")) == {own_id, global_id}
            overview = client.get("/products/evidence/overview")
            assert overview.status_code == 200 and foreign_id not in overview.text
            # Fremdes Produkt: per Import nie zu uebernehmen. Aendern und Nachweis erfassen
            # lehnt der Mehrfirmenbetrieb mit 404 ab; der Einzelfirmenbetrieb kennt keine
            # zweite Firma (AUTH-TEN-05, unveraendert) und wird hier nicht beschrieben.
            if strict:
                assert client.put(f"/products/{foreign_id}", json={"ter_bps": 99}).status_code == 404
                assert client.post(f"/products/{foreign_id}/evidence",
                                   json=_evidence_body(session_factory, foreign_id)).status_code == 404
            # D1-6 (H-328 P1-6): ISIN je Firma eindeutig. Dieselbe ISIN legt eine
            # eigene, unabhaengige Anteilsklasse der Firma an; das Produkt der
            # anderen Firma bleibt unberuehrt (Pruefung am Ende).
            imported = client.post("/products/import/csv", files={"file": ("f.csv", FOREIGN_CSV, "text/csv")})
            assert imported.status_code in (200, 201), imported.text
            assert (imported.json()["created"], imported.json()["updated"], imported.json()["failed"]) == (1, 0, 0)
            with session_factory() as db:
                imported_id = db.query(Product).filter(Product.isin == "ZZ000H285133",
                                                       Product.tenant_id == FIRM).one().id
            assert imported_id != foreign_id
            mine = {own_id, global_id, imported_id}
            assert _ids(client.get("/products")) == mine
            # Globaler Katalog: im Mehrfirmenbetrieb nur der Plattformbetrieb.
            changed_global = client.put(f"/products/{global_id}", json={"ter_bps": 77})
            assert changed_global.status_code == (403 if strict else 200), changed_global.text
        # Leserechte der eigenen Firma: Beratung und Lesende sehen dieselbe Menge, die andere Firma ihre.
        for role in ("admin", "advisor", "readonly"):
            with _client_for(session_factory, user_id=f"u-{role}", tenant_id=FIRM, role=role) as client:
                assert _ids(client.get("/products")) == mine, role
        with _client_for(session_factory, user_id="u-pm-b", tenant_id=OTHER, role=PM) as client:
            assert _ids(client.get("/products")) == {foreign_id, global_id}
            if strict:
                assert client.put(f"/products/{own_id}", json={"ter_bps": 98}).status_code == 404
    finally:
        app.dependency_overrides.clear()
    with session_factory() as db:
        assert db.get(Product, foreign_id).ter_bps == 25 and db.get(Product, foreign_id).tenant_id == OTHER
        assert db.get(Product, own_id).ter_bps == 25
        assert {(p.tenant_id, p.ter_bps) for p in db.query(Product).filter(Product.isin == "ZZ000H285133")} == {
            (OTHER, 25), (FIRM, 99)}
