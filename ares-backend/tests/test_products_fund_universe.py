"""Fondsuniversum (2026-08-05, User-Direktive): "Beim Fondsuniversum wirklich
alle Fonds anzeigen die wir ziehen und eine Suchfunktion haben und auch eine
Funktion selber unsere Fonds einzugeben ... damit jedes Assetmanagement seine
eigene Fonds der Software fuettern kann."

Verifiziert:
- create_product stampt tenant_id serverseitig aus current_user (nie aus dem
  Client-Payload -- ProductCreate hat gar kein tenant_id-Feld, ein
  Spoofing-Versuch im JSON-Body wird von Pydantic stillschweigend ignoriert).
- list_products zeigt den globalen Katalog (tenant_id IS NULL) PLUS die
  eigenen privaten Fonds -- NIE die eines anderen Tenants.
- Freitext-Suche (q) ueber Produktname/Anbieter/ISIN/Symbol.
- Ein nicht-kotierter Fonds (kein ISIN/Symbol) ist ein voll gueltiges Produkt.
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient

BACKEND_ROOT = Path(__file__).resolve().parents[1]
TESTS_ROOT = Path(__file__).resolve().parent
for path in (BACKEND_ROOT, TESTS_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from database import get_db
from main import app
from models.review import Product
from models.tenant import Tenant
from services.auth import get_current_user
from test_optimizer_shadow_mode import session_factory  # noqa: F401


def _now() -> str:
    return "2026-08-05T10:00:00.000Z"


def _seed_tenants(session_factory, tenant_ids: list[str]) -> None:
    with session_factory() as s:
        for tid in tenant_ids:
            if s.get(Tenant, tid) is None:
                s.add(Tenant(
                    id=tid, display_name=tid, slug=tid.lower(),
                    hosting_tier="tier2", license_status="active",
                    is_active=1, created_at=_now(), updated_at=_now(),
                ))
        s.commit()


def _add_product(session_factory, *, product_name: str, tenant_id: str | None = None, **overrides) -> str:
    pid = str(uuid4())
    fields = dict(
        id=pid, product_name=product_name, asset_class="Aktien",
        product_type="Fonds", currency="CHF", is_active=1,
        tenant_id=tenant_id, created_at=_now(), updated_at=_now(),
    )
    fields.update(overrides)
    with session_factory() as s:
        s.add(Product(**fields))
        s.commit()
    return pid


def _client_for(session_factory, *, user_id: str, tenant_id: str | None, role: str = "admin") -> TestClient:
    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()
    current = SimpleNamespace(
        id=user_id, full_name=f"Tester {user_id}",
        email=f"{user_id}@test.local", role=role, tenant_id=tenant_id,
    )
    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = lambda: current
    return TestClient(app)


def test_create_product_stamps_tenant_id_from_current_user(session_factory):
    _seed_tenants(session_factory, ["firm-a"])
    try:
        with _client_for(session_factory, user_id="u-a", tenant_id="firm-a") as client:
            resp = client.post("/products", json={
                "product_name": "Firma A Hausfonds",
                "product_type": "Fonds",
                "asset_class": "Aktien",
                "currency": "CHF",
                "suitability_profile_from": 1,
                "suitability_profile_to": 10,
            })
            assert resp.status_code == 201, resp.text
            assert resp.json()["tenant_id"] == "firm-a"
    finally:
        app.dependency_overrides.clear()


def test_create_product_ignores_client_supplied_tenant_id_spoofing_attempt(session_factory):
    """ProductCreate hat kein tenant_id-Feld -- ein Spoofing-Versuch im
    JSON-Body wird von Pydantic stillschweigend verworfen, tenant_id kommt
    IMMER vom authentifizierten current_user."""
    _seed_tenants(session_factory, ["firm-a", "firm-b"])
    try:
        with _client_for(session_factory, user_id="u-a", tenant_id="firm-a") as client:
            resp = client.post("/products", json={
                "product_name": "Spoofed Fonds",
                "product_type": "Fonds",
                "asset_class": "Aktien",
                "currency": "CHF",
                "tenant_id": "firm-b",
                "suitability_profile_from": 1,
                "suitability_profile_to": 10,
            })
            assert resp.status_code == 201, resp.text
            assert resp.json()["tenant_id"] == "firm-a"
    finally:
        app.dependency_overrides.clear()


def test_list_products_shows_global_and_own_tenant_but_not_other_tenant(session_factory):
    _seed_tenants(session_factory, ["firm-a", "firm-b"])
    _add_product(session_factory, product_name="Globaler ETF", tenant_id=None)
    _add_product(session_factory, product_name="Firma A Fonds", tenant_id="firm-a")
    _add_product(session_factory, product_name="Firma B Fonds", tenant_id="firm-b")
    try:
        with _client_for(session_factory, user_id="u-a", tenant_id="firm-a") as client:
            resp = client.get("/products")
            assert resp.status_code == 200
            names = {p["product_name"] for p in resp.json()}
    finally:
        app.dependency_overrides.clear()
    assert names == {"Globaler ETF", "Firma A Fonds"}
    assert "Firma B Fonds" not in names


def test_list_products_other_tenant_sees_own_not_first_tenants(session_factory):
    _seed_tenants(session_factory, ["firm-a", "firm-b"])
    _add_product(session_factory, product_name="Globaler ETF", tenant_id=None)
    _add_product(session_factory, product_name="Firma A Fonds", tenant_id="firm-a")
    _add_product(session_factory, product_name="Firma B Fonds", tenant_id="firm-b")
    try:
        with _client_for(session_factory, user_id="u-b", tenant_id="firm-b") as client:
            resp = client.get("/products")
            names = {p["product_name"] for p in resp.json()}
    finally:
        app.dependency_overrides.clear()
    assert names == {"Globaler ETF", "Firma B Fonds"}
    assert "Firma A Fonds" not in names


def test_search_matches_product_name_provider_isin_symbol(session_factory):
    _add_product(session_factory, product_name="UBS Alpha Fund", provider="UBS")
    _add_product(session_factory, product_name="Anderer Fonds", provider="Sonstige", isin="CH0001234563")
    _add_product(session_factory, product_name="Dritter Fonds", provider="Sonstige", symbol="XYZ")
    _add_product(session_factory, product_name="Unbeteiligt", provider="Nichts")
    try:
        with _client_for(session_factory, user_id="u-search", tenant_id=None) as client:
            by_name = {p["product_name"] for p in client.get("/products?q=Alpha").json()}
            by_provider = {p["product_name"] for p in client.get("/products?q=UBS").json()}
            by_isin = {p["product_name"] for p in client.get("/products?q=CH0001234563").json()}
            by_symbol = {p["product_name"] for p in client.get("/products?q=XYZ").json()}
    finally:
        app.dependency_overrides.clear()
    assert by_name == {"UBS Alpha Fund"}
    assert by_provider == {"UBS Alpha Fund"}
    assert by_isin == {"Anderer Fonds"}
    assert by_symbol == {"Dritter Fonds"}


def test_bulk_import_json_creates_multiple_products(session_factory):
    _seed_tenants(session_factory, ["firm-a"])
    try:
        with _client_for(session_factory, user_id="u-a", tenant_id="firm-a") as client:
            resp = client.post("/products/import", json={"products": [
                {"product_name": "Fonds Eins", "product_type": "Fonds", "asset_class": "Aktien", "currency": "CHF",
                 "suitability_profile_from": 1, "suitability_profile_to": 10},
                {"product_name": "Fonds Zwei", "product_type": "Fonds", "asset_class": "Obligationen", "currency": "CHF",
                 "suitability_profile_from": 1, "suitability_profile_to": 10},
            ]})
            assert resp.status_code == 201, resp.text
            body = resp.json()
            listed = client.get("/products").json()
    finally:
        app.dependency_overrides.clear()
    assert body["processed"] == 2
    assert body["created"] == 2
    assert body["updated"] == 0
    assert body["failed"] == 0
    assert all(item["status"] == "created" for item in body["items"])
    by_name = {p["product_name"]: p for p in listed}
    assert {"Fonds Eins", "Fonds Zwei"} <= set(by_name)
    assert by_name["Fonds Eins"]["tenant_id"] == "firm-a"


def test_bulk_import_upserts_on_matching_isin_same_tenant(session_factory):
    """Re-Upload desselben Fondskatalogs (z.B. monatlich) darf keine
    Duplikate erzeugen -- ein Match auf (tenant_id, isin) aktualisiert
    das bestehende Produkt statt ein zweites anzulegen."""
    _seed_tenants(session_factory, ["firm-a"])
    try:
        with _client_for(session_factory, user_id="u-a", tenant_id="firm-a") as client:
            first = client.post("/products/import", json={"products": [
                {"product_name": "UBS Fund V1", "product_type": "Fonds", "asset_class": "Aktien",
                 "currency": "CHF", "isin": "CH0001111118", "ter_bps": 20,
                 "suitability_profile_from": 1, "suitability_profile_to": 10},
            ]})
            assert first.status_code == 201, first.text
            product_id = first.json()["items"][0]["product_id"]

            second = client.post("/products/import", json={"products": [
                {"product_name": "UBS Fund V2 (umbenannt)", "product_type": "Fonds", "asset_class": "Aktien",
                 "currency": "CHF", "isin": "CH0001111118", "ter_bps": 25,
                 "suitability_profile_from": 1, "suitability_profile_to": 10},
            ]})
            assert second.status_code == 201, second.text
            body = second.json()
            listed = client.get("/products?q=CH0001111118").json()
    finally:
        app.dependency_overrides.clear()
    assert body["created"] == 0
    assert body["updated"] == 1
    assert body["items"][0]["status"] == "updated"
    assert body["items"][0]["product_id"] == product_id
    assert len(listed) == 1
    assert listed[0]["product_name"] == "UBS Fund V2 (umbenannt)"
    assert listed[0]["ter_bps"] == 25


def test_bulk_import_upsert_never_crosses_tenant_boundary(session_factory):
    """Ein Re-Upload von Firma A mit derselben ISIN darf NIE ein Produkt
    von Firma B aktualisieren -- der Match ist strikt tenant-gescoped.
    D1-6 (H-328 P1-6): products.isin ist je Tenant eindeutig, nicht global;
    Firma A legt ihre eigene Anteilsklasse an, Firma B bleibt unberuehrt
    (vorher: Konflikt, der die ISIN der anderen Firma verriet)."""
    _seed_tenants(session_factory, ["firm-a", "firm-b"])
    other_id = _add_product(
        session_factory, product_name="Firma B Original",
        tenant_id="firm-b", isin="CH0009999993",
    )
    try:
        with _client_for(session_factory, user_id="u-a", tenant_id="firm-a") as client:
            resp = client.post("/products/import", json={"products": [
                {"product_name": "Firma A Version", "product_type": "Fonds", "asset_class": "Aktien",
                 "currency": "CHF", "isin": "CH0009999993",
                 "suitability_profile_from": 1, "suitability_profile_to": 10},
            ]})
            assert resp.status_code == 201, resp.text
            body = resp.json()
    finally:
        app.dependency_overrides.clear()
    assert body["created"] == 1
    assert body["updated"] == 0
    assert body["failed"] == 0
    with session_factory() as s:
        untouched = s.get(Product, other_id)
        assert untouched.product_name == "Firma B Original"
        assert untouched.tenant_id == "firm-b"
        own = s.query(Product).filter(Product.tenant_id == "firm-a", Product.isin == "CH0009999993").one()
        assert own.product_name == "Firma A Version"


def test_bulk_import_upserts_unlisted_fund_on_matching_name_same_tenant(session_factory):
    """Live-Smoketest-Fund (2026-08-05): ein nicht-kotierter Fonds hat weder
    ISIN noch Symbol -- ohne Namens-Fallback wuerde jeder Re-Upload eines
    Private-Markets-Katalogs (genau die Fondsklasse, fuer die dieser Import
    gebaut wurde) Duplikate erzeugen statt zu aktualisieren."""
    _seed_tenants(session_factory, ["firm-a"])
    try:
        with _client_for(session_factory, user_id="u-a", tenant_id="firm-a") as client:
            first = client.post("/products/import", json={"products": [
                {"product_name": "Privatmarktfonds X", "product_type": "Fonds",
                 "asset_class": "Alternative", "currency": "CHF", "ter_bps": 150,
                 "suitability_profile_from": 7, "suitability_profile_to": 10},
            ]})
            assert first.status_code == 201, first.text
            product_id = first.json()["items"][0]["product_id"]

            second = client.post("/products/import", json={"products": [
                {"product_name": "Privatmarktfonds X", "product_type": "Fonds",
                 "asset_class": "Alternative", "currency": "CHF", "ter_bps": 180,
                 "suitability_profile_from": 7, "suitability_profile_to": 10},
            ]})
            assert second.status_code == 201, second.text
            body = second.json()
            listed = client.get("/products?q=Privatmarktfonds+X").json()
    finally:
        app.dependency_overrides.clear()
    assert body["created"] == 0
    assert body["updated"] == 1
    assert body["items"][0]["product_id"] == product_id
    assert len(listed) == 1
    assert listed[0]["ter_bps"] == 180


def test_bulk_import_unlisted_name_match_never_overwrites_already_listed_fund(session_factory):
    """Ein gleichnamiger, aber bereits KOTIERTER Fonds darf durch einen
    Re-Upload ohne ISIN/Symbol nie versehentlich ueberschrieben werden --
    der Namens-Fallback matcht nur gegen andere ebenfalls-nicht-kotierte
    Zeilen."""
    _seed_tenants(session_factory, ["firm-a"])
    listed_id = _add_product(
        session_factory, product_name="Doppelgaenger Fonds",
        tenant_id="firm-a", isin="CH0LISTED009",
    )
    try:
        with _client_for(session_factory, user_id="u-a", tenant_id="firm-a") as client:
            resp = client.post("/products/import", json={"products": [
                {"product_name": "Doppelgaenger Fonds", "product_type": "Fonds",
                 "asset_class": "Aktien", "currency": "CHF",
                 "suitability_profile_from": 1, "suitability_profile_to": 10},
            ]})
            assert resp.status_code == 201, resp.text
            body = resp.json()
    finally:
        app.dependency_overrides.clear()
    assert body["created"] == 1
    assert body["updated"] == 0
    with session_factory() as s:
        listed = s.get(Product, listed_id)
        assert listed.isin == "CH0LISTED009"


def test_create_product_duplicate_isin_same_tenant_returns_409_not_500(session_factory):
    """Live-Smoketest-Fund (2026-08-05): products.isin hat einen globalen
    Unique-Index -- ohne Vorab-Check crasht ein zweiter Fonds mit derselben
    ISIN mit einem rohen 500 (IntegrityError) statt einer verstaendlichen
    Fehlermeldung. Reproduziert live beim manuellen Erfassen im Fonds-
    universum-Panel."""
    _seed_tenants(session_factory, ["firm-a"])
    _add_product(session_factory, product_name="Erster Fonds", tenant_id="firm-a", isin="CH0DUP000017")
    try:
        with _client_for(session_factory, user_id="u-a", tenant_id="firm-a") as client:
            resp = client.post("/products", json={
                "product_name": "Zweiter Fonds, gleiche ISIN",
                "product_type": "Fonds", "asset_class": "Aktien",
                "currency": "CHF", "isin": "CH0DUP000017",
                "suitability_profile_from": 1, "suitability_profile_to": 10,
            })
    finally:
        app.dependency_overrides.clear()
    assert resp.status_code == 409, resp.text
    assert "CH0DUP000017" in resp.json()["detail"]


def test_create_product_same_isin_in_another_tenant_is_independent(session_factory):
    """D1-6 (H-328 P1-6): dieselbe ISIN in einer VOELLIG ANDEREN Firma ist
    keine Kollision -- Firma B kann Firma As privaten Fonds nicht sehen, und
    die Antwort darf dessen Existenz nicht verraten (vorher 409). Beide
    Firmen fuehren die Anteilsklasse unabhaengig (je Tenant eindeutig)."""
    _seed_tenants(session_factory, ["firm-a", "firm-b"])
    _add_product(session_factory, product_name="Firma A Fonds", tenant_id="firm-a", isin="CH0DUP000025")
    try:
        with _client_for(session_factory, user_id="u-b", tenant_id="firm-b") as client:
            resp = client.post("/products", json={
                "product_name": "Firma B Fonds, gleiche ISIN",
                "product_type": "Fonds", "asset_class": "Aktien",
                "currency": "CHF", "isin": "CH0DUP000025",
                "suitability_profile_from": 1, "suitability_profile_to": 10,
            })
            again = client.post("/products", json={
                "product_name": "Firma B Fonds, zweites Mal",
                "product_type": "Fonds", "asset_class": "Aktien",
                "currency": "CHF", "isin": "CH0DUP000025",
                "suitability_profile_from": 1, "suitability_profile_to": 10,
            })
    finally:
        app.dependency_overrides.clear()
    assert resp.status_code == 201, resp.text
    assert resp.json()["tenant_id"] == "firm-b"
    # innerhalb derselben Firma bleibt die ISIN eindeutig (neutrale Meldung)
    assert again.status_code == 409, again.text
    assert "firm-a" not in again.text and "Firma A" not in again.text


def test_bulk_import_isin_conflict_with_other_tenant_fails_row_not_whole_batch(session_factory):
    """Ein ISIN-Konflikt im sichtbaren Bereich (hier: gemeinsamer Katalog)
    darf nur DIESE Zeile als 'failed' melden -- die restlichen Zeilen
    desselben Imports muessen trotzdem durchlaufen (partial success bleibt
    erhalten, kein roher 500 fuer den gesamten Batch). D1-6 (H-328 P1-6):
    der private Fonds einer anderen Firma ist kein Konflikt mehr (je Tenant
    eindeutig); geprueft wird eigener Bereich plus gemeinsamer Katalog."""
    _seed_tenants(session_factory, ["firm-a", "firm-b"])
    _add_product(session_factory, product_name="Katalogfonds", tenant_id=None, isin="CH0DUP000033")
    _add_product(session_factory, product_name="Firma A Fonds", tenant_id="firm-a", isin="CH0DUP000041")
    try:
        with _client_for(session_factory, user_id="u-b", tenant_id="firm-b") as client:
            resp = client.post("/products/import", json={"products": [
                {"product_name": "Kollisions-Fonds", "product_type": "Fonds",
                 "asset_class": "Aktien", "currency": "CHF", "isin": "CH0DUP000033",
                 "suitability_profile_from": 1, "suitability_profile_to": 10},
                {"product_name": "Unbeteiligter Fonds", "product_type": "Fonds",
                 "asset_class": "Obligationen", "currency": "CHF",
                 "suitability_profile_from": 1, "suitability_profile_to": 10},
                {"product_name": "Gleiche ISIN wie Firma A", "product_type": "Fonds",
                 "asset_class": "Aktien", "currency": "CHF", "isin": "CH0DUP000041",
                 "suitability_profile_from": 1, "suitability_profile_to": 10},
            ]})
            assert resp.status_code == 201, resp.text
            body = resp.json()
    finally:
        app.dependency_overrides.clear()
    assert body["processed"] == 3
    assert body["created"] == 2
    assert body["failed"] == 1
    failed_item = next(i for i in body["items"] if i["status"] == "failed")
    assert failed_item["product_name"] == "Kollisions-Fonds"
    assert "CH0DUP000033" in failed_item["error"]
    created = {i["product_name"] for i in body["items"] if i["status"] == "created"}
    assert created == {"Unbeteiligter Fonds", "Gleiche ISIN wie Firma A"}


def test_bulk_import_duplicate_isin_within_same_batch_is_an_error_for_both_rows(session_factory):
    """Zwei Zeilen IM SELBEN Import, selber Tenant, dieselbe (neue) ISIN.

    H285-12: frueher aktualisierte die zweite Zeile still die von der ersten
    soeben angelegte -- welche der beiden Angaben stimmt, kann der Import nicht
    wissen. Jetzt sind beide Zeilen Fehler und es wird nichts angelegt."""
    _seed_tenants(session_factory, ["firm-a"])
    try:
        with _client_for(session_factory, user_id="u-a", tenant_id="firm-a") as client:
            resp = client.post("/products/import", json={"products": [
                {"product_name": "Fonds A", "product_type": "Fonds",
                 "asset_class": "Aktien", "currency": "CHF", "isin": "CH0DUP000041", "ter_bps": 10,
                 "suitability_profile_from": 1, "suitability_profile_to": 10},
                {"product_name": "Fonds A (korrigiert)", "product_type": "Fonds",
                 "asset_class": "Aktien", "currency": "CHF", "isin": "CH0DUP000041", "ter_bps": 20,
                 "suitability_profile_from": 1, "suitability_profile_to": 10},
            ]})
            assert resp.status_code == 201, resp.text
            body = resp.json()
            listed = client.get("/products").json()
    finally:
        app.dependency_overrides.clear()
    assert (body["created"], body["updated"], body["failed"]) == (0, 0, 2)
    for item in body["items"]:
        assert item["status"] == "failed"
        assert "ISIN CH0DUP000041 kommt in der Datei mehrfach vor (Zeilen 1, 2)" in item["error"]
    assert not [p for p in listed if p["isin"] == "CH0DUP000041"]


def test_bulk_import_json_rejects_invalid_row_at_request_level(session_factory):
    """JSON-API validiert strikt beim Request-Parsing (ProductCreate hat
    ein Literal fuer asset_class) -- anders als beim CSV-Import (siehe
    dort) gibt es hier kein Teilerfolg-Verhalten, das ist beabsichtigt:
    ein programmatischer API-Aufrufer soll sofort und eindeutig scheitern."""
    _seed_tenants(session_factory, ["firm-a"])
    try:
        with _client_for(session_factory, user_id="u-a", tenant_id="firm-a") as client:
            resp = client.post("/products/import", json={"products": [
                {"product_name": "Schlecht", "product_type": "Fonds", "asset_class": "Bitcoin", "currency": "CHF"},
            ]})
    finally:
        app.dependency_overrides.clear()
    assert resp.status_code == 422


def test_bulk_import_json_rejects_empty_products_list(session_factory):
    _seed_tenants(session_factory, ["firm-a"])
    try:
        with _client_for(session_factory, user_id="u-a", tenant_id="firm-a") as client:
            resp = client.post("/products/import", json={"products": []})
    finally:
        app.dependency_overrides.clear()
    assert resp.status_code == 422


def test_import_endpoints_require_admin_role(session_factory):
    _seed_tenants(session_factory, ["firm-a"])
    try:
        with _client_for(session_factory, user_id="u-a", tenant_id="firm-a", role="advisor") as client:
            resp = client.post("/products/import", json={"products": [
                {"product_name": "X", "product_type": "Fonds", "asset_class": "Aktien", "currency": "CHF"},
            ]})
    finally:
        app.dependency_overrides.clear()
    assert resp.status_code == 403


def test_csv_import_creates_listed_and_unlisted_funds(session_factory):
    _seed_tenants(session_factory, ["firm-a"])
    csv_bytes = (
        "product_name,provider,product_type,asset_class,sub_asset_class,currency,"
        "isin,symbol,ter_bps,sfdr_class,esg_rating,liquidity_tier,"
        "suitability_profile_from,suitability_profile_to\n"
        "Global Equity ETF,Beispiel AM,Fonds,Aktien,Aktien Global,CHF,IE00BTEST000,GEQC,25,8,AA,daily,1,10\n"
        "Privatmarktfonds,Beispiel AM,Fonds,Alternative,Private Equity,CHF,,,150,,,illiquid,7,10\n"
    ).encode("utf-8")
    try:
        with _client_for(session_factory, user_id="u-a", tenant_id="firm-a") as client:
            resp = client.post(
                "/products/import/csv",
                files={"file": ("funds.csv", csv_bytes, "text/csv")},
            )
            assert resp.status_code == 201, resp.text
            body = resp.json()
            listed = client.get("/products").json()
    finally:
        app.dependency_overrides.clear()
    assert body["processed"] == 2
    assert body["created"] == 2
    assert body["failed"] == 0
    by_name = {p["product_name"]: p for p in listed}
    assert by_name["Global Equity ETF"]["isin"] == "IE00BTEST000"
    assert by_name["Privatmarktfonds"]["isin"] is None
    assert by_name["Privatmarktfonds"]["symbol"] is None
    assert all(p["tenant_id"] == "firm-a" for p in by_name.values())


def test_csv_import_detects_semicolon_delimiter(session_factory):
    """Schweizer/deutsches Excel exportiert CSV standardmaessig mit
    Semikolon als Trennzeichen -- muss automatisch erkannt werden."""
    _seed_tenants(session_factory, ["firm-a"])
    csv_bytes = (
        "product_name;provider;product_type;asset_class;sub_asset_class;currency;"
        "isin;symbol;ter_bps;sfdr_class;esg_rating;liquidity_tier;"
        "suitability_profile_from;suitability_profile_to\n"
        "Schweizer Obligationenfonds;Beispiel AM;Fonds;Obligationen;Obligationen CHF IG;CHF;;;45;;;daily;1;10\n"
    ).encode("utf-8")
    try:
        with _client_for(session_factory, user_id="u-a", tenant_id="firm-a") as client:
            resp = client.post(
                "/products/import/csv",
                files={"file": ("funds.csv", csv_bytes, "text/csv")},
            )
    finally:
        app.dependency_overrides.clear()
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["created"] == 1
    assert body["items"][0]["product_name"] == "Schweizer Obligationenfonds"


def test_csv_import_partial_failure_reports_row_and_continues(session_factory):
    """Eine fehlerhafte Zeile (ungueltige asset_class) darf den restlichen
    Import NICHT abbrechen -- partial success, Fehler landet im Report."""
    _seed_tenants(session_factory, ["firm-a"])
    csv_bytes = (
        "product_name,product_type,asset_class,currency,suitability_profile_from,suitability_profile_to\n"
        "Guter Fonds,Fonds,Aktien,CHF,1,10\n"
        "Schlechter Fonds,Fonds,Bitcoin,CHF,1,10\n"
    ).encode("utf-8")
    try:
        with _client_for(session_factory, user_id="u-a", tenant_id="firm-a") as client:
            resp = client.post(
                "/products/import/csv",
                files={"file": ("funds.csv", csv_bytes, "text/csv")},
            )
    finally:
        app.dependency_overrides.clear()
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["processed"] == 2
    assert body["created"] == 1
    assert body["failed"] == 1
    failed_item = next(i for i in body["items"] if i["status"] == "failed")
    assert failed_item["row"] == 2
    assert failed_item["product_name"] == "Schlechter Fonds"
    assert "asset_class" in failed_item["error"]


def test_csv_import_rejects_tenant_id_column_spoofing_attempt(session_factory):
    """H285-12: eine unbekannte Spalte wird nicht mehr still verworfen, sondern
    die Datei wird abgelehnt -- auch ``tenant_id`` (nie uebernommen)."""
    _seed_tenants(session_factory, ["firm-a", "firm-b"])
    csv_bytes = (
        "product_name,product_type,asset_class,currency,tenant_id,suitability_profile_from,suitability_profile_to\n"
        "Gespoofter Fonds,Fonds,Aktien,CHF,firm-b,1,10\n"
    ).encode("utf-8")
    try:
        with _client_for(session_factory, user_id="u-a", tenant_id="firm-a") as client:
            resp = client.post(
                "/products/import/csv",
                files={"file": ("funds.csv", csv_bytes, "text/csv")},
            )
            listed = client.get("/products").json()
    finally:
        app.dependency_overrides.clear()
    assert resp.status_code == 422, resp.text
    assert "unbekannte Spalten: «tenant_id»" in resp.json()["detail"]
    assert not [p for p in listed if p["product_name"] == "Gespoofter Fonds"]
    with session_factory() as s:
        assert s.query(Product).filter(Product.tenant_id == "firm-b").count() == 0


def test_csv_import_rejects_too_many_rows(session_factory):
    _seed_tenants(session_factory, ["firm-a"])
    header = "product_name,product_type,asset_class,currency\n"
    rows = "".join(f"Fonds {i},Fonds,Aktien,CHF\n" for i in range(1001))
    csv_bytes = (header + rows).encode("utf-8")
    try:
        with _client_for(session_factory, user_id="u-a", tenant_id="firm-a") as client:
            resp = client.post(
                "/products/import/csv",
                files={"file": ("funds.csv", csv_bytes, "text/csv")},
            )
    finally:
        app.dependency_overrides.clear()
    assert resp.status_code == 422


def test_csv_import_rejects_oversized_file(session_factory):
    _seed_tenants(session_factory, ["firm-a"])
    oversized = b"product_name,product_type,asset_class,currency\n" + b"x" * (2 * 1024 * 1024 + 1)
    try:
        with _client_for(session_factory, user_id="u-a", tenant_id="firm-a") as client:
            resp = client.post(
                "/products/import/csv",
                files={"file": ("funds.csv", oversized, "text/csv")},
            )
    finally:
        app.dependency_overrides.clear()
    assert resp.status_code == 413


def test_csv_import_never_materializes_more_than_one_chunk_over_the_limit(session_factory):
    """RESOURCE-001 (Codex-Audit 2026-08-27): frueher wurde der komplette
    Upload per file.file.read() (ohne Groessenargument) materialisiert,
    BEVOR die Groessenpruefung ueberhaupt lief. Dieser White-Box-Test ruft
    den Router direkt auf mit einem file-like Objekt, das jeden read()-Aufruf
    protokolliert -- beweist, dass (a) nie ohne Groessenargument gelesen wird
    und (b) bei Ueberschreitung sofort abgebrochen wird, ohne den Rest eines
    absichtlich SEHR grossen Streams zu lesen."""
    import routers.review as review_router
    from fastapi import HTTPException, UploadFile
    from io import BytesIO
    import pytest as _pytest

    class _TrackingStream:
        def __init__(self, total_size: int):
            self._remaining = total_size
            self.read_sizes: list[int | None] = []
            self.calls = 0

        def read(self, size: int | None = None):
            self.calls += 1
            self.read_sizes.append(size)
            if size is None:
                # Der alte (fehlerhafte) Aufrufstil -- muss durch den Fix
                # nie mehr vorkommen.
                raise AssertionError("read() ohne Groessenargument aufgerufen")
            chunk_size = min(size, self._remaining)
            self._remaining -= chunk_size
            return b"x" * chunk_size

    # 100 MiB "virtueller" Stream -- weit ueber dem 2-MiB-Limit. Wenn der Fix
    # korrekt frueh abbricht, werden davon nur wenige Chunks tatsaechlich
    # gelesen, nicht der komplette Stream.
    huge_size = 100 * 1024 * 1024
    tracking_stream = _TrackingStream(huge_size)
    fake_upload = SimpleNamespace(file=tracking_stream, filename="huge.csv")

    _seed_tenants(session_factory, ["firm-a"])
    with session_factory() as db:
        from models.users import User
        current_user = db.query(User).filter_by(id="u-a").first()
        if current_user is None:
            current_user = SimpleNamespace(id="u-a", tenant_id="firm-a", role="admin")
        with _pytest.raises(HTTPException) as exc:
            review_router.import_products_csv(file=fake_upload, db=db, current_user=current_user)
        assert exc.value.status_code == 413

    bytes_actually_read = sum(s for s in tracking_stream.read_sizes if s)
    # Es duerfen hoechstens ein paar Chunks ueber dem Limit gelesen worden
    # sein (Limit + 1 Chunk Toleranz), NICHT der gesamte 100-MiB-Stream.
    assert bytes_actually_read < (2 * 1024 * 1024) + (64 * 1024) * 2
    assert all(size is not None for size in tracking_stream.read_sizes)


def test_csv_template_download_has_expected_headers(session_factory):
    _seed_tenants(session_factory, ["firm-a"])
    try:
        with _client_for(session_factory, user_id="u-a", tenant_id="firm-a") as client:
            resp = client.get("/products/import/csv/template")
    finally:
        app.dependency_overrides.clear()
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/csv")
    first_line = resp.text.splitlines()[0]
    assert first_line == (
        "product_name,provider,product_type,asset_class,sub_asset_class,currency,"
        "isin,symbol,ter_bps,sfdr_class,esg_rating,liquidity_tier,"
        "suitability_profile_from,suitability_profile_to,suitability_service_modes,"
        "suitability_prohibited,suitability_requires_appropriateness,"
        "suitability_requires_override,suitability_max_position_bps,"
        # ESG-PREMIUM-CRITERIA-001: ESG-Kriterien-Daten am Ende angehaengt.
        "esg_score_x10,climate_benchmark,theme_tags,"
        # AUDIT-2026-11 P1 (PO-6, L1): Produkt-Stammdaten am Ende angehaengt.
        "domicile,is_hedged,hedge_currency,ter_source,ter_as_of,"
        "retrocession_bps,retrocession_source,is_house_product,"
        "distribution_policy,valor,minimum_investment_minor_units,"
        # Owner-Anforderung P1: eigene Fonds, Bewertung, Liquiditaetsrhythmus.
        "listing_status,internal_product_id,price_source,nav_frequency,nav_as_of,"
        "redemption_period_days,notice_period_days,has_gating,gating_terms,"
        # H-322 P1-3: Aktien-Beta mit Quelle und Stichtag am Ende angehaengt.
        "equity_beta,beta_source,beta_as_of"
    )


def test_unlisted_fund_without_isin_or_symbol_is_valid(session_factory):
    """Nicht-kotierte Fonds (kein ISIN/Symbol, keine Live-Bepreisung) sind
    ein voll gueltiges Produkt -- isin/symbol sind bereits optional."""
    _seed_tenants(session_factory, ["firm-a"])
    try:
        with _client_for(session_factory, user_id="u-a", tenant_id="firm-a") as client:
            resp = client.post("/products", json={
                "product_name": "Proprietaerer Privatmarktfonds",
                "product_type": "Fonds",
                "asset_class": "Alternative",
                "currency": "CHF",
                "suitability_profile_from": 7,
                "suitability_profile_to": 10,
            })
            assert resp.status_code == 201, resp.text
            body = resp.json()
            assert body["isin"] is None
            assert body["symbol"] is None
            assert body["tenant_id"] == "firm-a"
    finally:
        app.dependency_overrides.clear()
