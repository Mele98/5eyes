"""H285-14: kein Muster-Fondskatalog neben einem eigenen Produktuniversum.

Befund: der erste Empfehlungslauf legte (Entwicklungs-/Demobetrieb) 33 globale
«Musterprodukt ...»-Zeilen plus die abgesicherten Varianten an -- auch in einer
Firma mit eigenem Universum. Dort standen sie danach als «Nachweis fehlt» in der
Liste, und ihre Kuerzel gingen in die Preisabfrage. Alle Namen sind TESTWERTE.

«Eigenes Universum» heisst: mindestens ein eigenes Produkt mit FREIGEGEBENEM
Nachweis (oder eine Positivliste). Ein bloss erfasstes Produkt ohne Nachweis
aendert den Einmal-Seed nicht.
"""
from __future__ import annotations

import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_ROOT / "tests"))

import test_h214_universe_readiness as base  # noqa: E402
from core.reason_codes import DomainError, ReasonCode  # noqa: E402
from models.mandates import Mandate  # noqa: E402
from models.review import Product, ProductUniverseEntry  # noqa: E402
from product_evidence_test_support import provision_products  # noqa: E402
from services.product_eligibility import firm_has_own_product_universe  # noqa: E402

session_factory = base.session_factory  # fixture re-export
client = base.client  # fixture re-export
fu, TENANT = base.fu, base.TENANT


def _own_product(session_factory, *, tenant_id=TENANT, product_id="eigen-1", deleted=False, evidenced_for=None):
    """``evidenced_for``: Mandats-ID -- dann traegt das Produkt freigegebene Nachweise (echter Pflegeweg)."""
    now = base.h._now()
    with session_factory() as s:
        product = Product(id=product_id, product_name=f"Eigener Testfonds {product_id}", asset_class="Aktien",
                          sub_asset_class="Aktien Schweiz", product_type="Fonds", currency="CHF", ter_bps=30,
                          is_active=1, tenant_id=tenant_id, created_at=now, updated_at=now,
                          deleted_at=now if deleted else None)
        s.add(product)
        s.flush()
        if evidenced_for:
            provision_products(s, s.get(Mandate, evidenced_for), [product])
        s.commit()


def _global_products(session_factory) -> list[str]:
    with session_factory() as s:
        return [name for (name,) in s.query(Product.product_name).filter(Product.tenant_id.is_(None)).all()]


def _run(client, m):
    fu._as(m["advisor_id"], "advisor", TENANT)
    strategy = client.post(f"/mandates/{m['mandate_id']}/target-allocation/generate", json={"preferences": {}})
    assert strategy.status_code == 200, strategy.text
    return base._generate(client, m["mandate_id"])


def test_first_run_seeds_no_sample_products_into_a_firm_with_its_own_universe(session_factory, client):
    m = base._seed(session_factory)
    _own_product(session_factory, evidenced_for=m["mandate_id"])
    run = _run(client, m)
    assert run.status_code < 500, run.text[:300]
    assert _global_products(session_factory) == [], "Musterprodukte neben dem eigenen Universum angelegt"
    with session_factory() as s:
        assert [p.id for p in s.query(Product).all()] == ["eigen-1"]


def test_firm_without_own_universe_still_gets_the_sample_catalog(session_factory, client):
    """Demo-/Entwicklungsbetrieb ohne eigene Produkte: unveraendert (Einmal-Seed)."""
    m = base._seed(session_factory)
    _run(client, m)
    names = _global_products(session_factory)
    assert len(names) >= 33 and all(name.startswith(("Musterprodukt", "Kontoguthaben", "Festgeld")) for name in names), names[:5]


def test_a_product_without_approved_evidence_does_not_change_the_one_time_seed(session_factory, client):
    """Bestandsverhalten: ein bloss erfasstes Produkt (noch kein freigegebener
    Nachweis) kann keinen Lauf tragen -- der Einmal-Seed bleibt wie bisher."""
    m = base._seed(session_factory)
    _own_product(session_factory)
    with session_factory() as s:
        assert firm_has_own_product_universe(s, s.get(Mandate, m["mandate_id"])) is False
    _run(client, m)
    assert len(_global_products(session_factory)) >= 33


def test_own_universe_is_decided_per_firm(session_factory):
    m = base._seed(session_factory)
    now = base.h._now()
    with session_factory() as s:
        mandate = s.get(Mandate, m["mandate_id"])
        assert firm_has_own_product_universe(s, mandate) is False
    _own_product(session_factory, tenant_id="tenant-andere", product_id="fremd-1")
    _own_product(session_factory, product_id="geloescht-1", deleted=True)
    with session_factory() as s:
        mandate = s.get(Mandate, m["mandate_id"])
        assert firm_has_own_product_universe(s, mandate) is False  # fremde Firma, geloeschtes Produkt
        s.add(ProductUniverseEntry(id="ue-eigen", tenant_id=TENANT, jurisdiction="CH", product_id="fremd-1",
                                   created_by="system", created_at=now, updated_at=now))
        s.flush()
        assert firm_has_own_product_universe(s, mandate) is True  # Positivliste gefuehrt
        s.rollback()
    _own_product(session_factory, product_id="eigen-2", evidenced_for=m["mandate_id"])
    with session_factory() as s:
        assert firm_has_own_product_universe(s, s.get(Mandate, m["mandate_id"])) is True


def test_evidence_block_keeps_no_sample_catalog_for_a_firm_with_its_own_universe(session_factory):
    import routers.review as review

    m = base._seed(session_factory)
    exc = DomainError(ReasonCode.PRODUCT_EVIDENCE_MISSING, "Test", http_status=409)
    _own_product(session_factory, evidenced_for=m["mandate_id"])
    with session_factory() as s:
        review._keep_default_catalog_after_evidence_block(s, s.get(Mandate, m["mandate_id"]), exc)
    assert _global_products(session_factory) == []
    with session_factory() as s:
        s.query(Product).filter(Product.id == "eigen-1").update({"deleted_at": base.h._now()})
        s.commit()
        review._keep_default_catalog_after_evidence_block(s, s.get(Mandate, m["mandate_id"]), exc)
    assert len(_global_products(session_factory)) >= 24  # ohne eigenes Universum wie bisher
