"""H285-08: Firmen-Bereitschaft prueft auch den Liquiditaetsbaustein jeder Soll-Allokation.

Befund: ``GET /product-universe/readiness`` meldete READY, obwohl fuer den Baustein
«Geldmarktfonds» (Standard-Liquiditaet jeder Soll-Allokation) kein belegtes Produkt
bestand; der Empfehlungslauf scheiterte danach mit 409 und nannte nur die interne
Produktkennung. Alle Namen sind TESTWERTE.
"""
from __future__ import annotations

import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_ROOT / "tests"))

import test_h214_universe_readiness as base  # noqa: E402
from models.mandates import Mandate  # noqa: E402
from models.review import Product  # noqa: E402
from services.portfolio_engine_payload import DEFAULT_LIQUIDITY_SUB_ASSET_CLASS, firm_liquidity_slots  # noqa: E402

session_factory = base.session_factory  # fixture re-export
client = base.client  # fixture re-export
fu, TENANT = base.fu, base.TENANT


def _firm(client):
    fu._as("admin-ready", "admin", TENANT)
    return client.get("/product-universe/readiness?jurisdiction=CH").json()


def test_default_liquidity_slot_is_the_one_every_target_allocation_contains(session_factory, client):
    m, readiness = base._ready_mandate_with_strategy(session_factory, client)
    assert DEFAULT_LIQUIDITY_SUB_ASSET_CLASS in [c["sub_asset_class"] for c in readiness["coverage"]], readiness["coverage"]


def test_firm_readiness_requires_the_liquidity_slot(session_factory, client):
    m, _ = base._ready_mandate_with_strategy(session_factory, client)
    firm = _firm(client)
    assert firm["state"] == "READY", firm["missing_sub_asset_classes"]
    slot = next(c for c in firm["coverage"] if c["sub_asset_class"] == "Geldmarktfonds")
    assert slot["required"] is True and slot["verified_products"] >= 1, slot
    optional = {c["sub_asset_class"] for c in firm["coverage"] if c["required"] is False}
    assert optional == {"Kontoguthaben", "Festgeld"}, optional
    with session_factory() as s:
        for product in s.query(Product).filter(Product.asset_class.in_(("Liquidität", "Liquiditaet"))).all():
            product.is_active = 0  # kein Liquiditaetsprodukt mehr, auch kein Fallback der Anlageklasse
        s.commit()
    after = _firm(client)
    assert after["state"] == "PRODUCT_UNIVERSE_INCOMPLETE", after
    assert after["missing_sub_asset_classes"] == ["Geldmarktfonds"], after
    assert "Geldmarktfonds" in after["message"]
    # vom Kunden waehlbare Alternativen sind kein Sperrgrund, werden aber ausgewiesen
    assert sorted(after["optional_missing_sub_asset_classes"]) == ["Festgeld", "Kontoguthaben"]
    mandate = client.get(f"/mandates/{m['mandate_id']}/product-universe/readiness").json()
    assert mandate["state"] == "PRODUCT_UNIVERSE_INCOMPLETE" and "Geldmarktfonds" in mandate["missing_sub_asset_classes"]


def test_firm_and_run_agree_and_the_block_names_the_product(session_factory, client):
    """Unbelegtes Geldmarktprodukt: Firma nicht READY; der Lauf sperrt und nennt Name, ISIN und Nachweisart."""
    from product_evidence_test_support import provision_products

    m = base._seed(session_factory)
    base._catalog(session_factory)
    with session_factory() as s:
        for product in s.query(Product).filter(Product.sub_asset_class.in_(("Kontoguthaben", "Festgeld"))).all():
            product.is_active = 0  # kein Fallback der Anlageklasse
        money_market = s.query(Product).filter(Product.sub_asset_class == "Geldmarktfonds").one()
        money_market.isin = "ZZ0000000069"
        name = money_market.product_name
        s.commit()
        provision_products(s, s.get(Mandate, m["mandate_id"]), s.query(Product).filter(
            Product.deleted_at.is_(None), Product.is_active == 1, Product.sub_asset_class != "Geldmarktfonds").all())
        s.commit()
    firm = _firm(client)
    assert firm["state"] == "PRODUCT_UNIVERSE_INCOMPLETE" and firm["missing_sub_asset_classes"] == ["Geldmarktfonds"], firm
    fu._as(m["advisor_id"], "advisor", TENANT)
    r = client.post(f"/mandates/{m['mandate_id']}/target-allocation/generate", json={"preferences": {}})
    assert r.status_code == 200, r.text
    run = base._generate(client, m["mandate_id"])
    assert run.status_code == 409, run.text[:400]
    detail = run.json()["detail"]
    assert detail["reason_code"].startswith("PRODUCT_EVIDENCE_"), detail
    assert f"«{name}»" in detail["message"] and "ISIN ZZ0000000069" in detail["message"], detail
    assert "Nachweisart:" in detail["message"], detail
    assert detail["product_id"] and set(detail) == {"reason_code", "message", "channel", "product_id", "evidence_kind"}


def test_liquidity_slots_helper():
    from types import SimpleNamespace as B
    blocks = [B(asset_class="Aktien", sub_asset_class="Aktien Schweiz"), B(asset_class="Liquiditaet", sub_asset_class="Festgeld"),
              B(asset_class="Liquiditaet", sub_asset_class="Geldmarktfonds")]
    assert firm_liquidity_slots(blocks) == ([("Geldmarktfonds", "Liquiditaet")], [("Festgeld", "Liquiditaet")])
    assert firm_liquidity_slots(blocks[:1]) == ([("Geldmarktfonds", "Liquiditaet")], [])
    assert firm_liquidity_slots([]) == ([], [])
