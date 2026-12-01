"""H-214 (H-212 §2): nur lesende Bereitschaftsanzeige des Produktuniversums.

Belegt:
- Zustaende NOT_CONFIGURED -> INCOMPLETE (Produkte ohne Nachweis) -> READY
  (alle Pflichtbausteine mit belegtem Produkt), Firmen- und Mandatsebene;
- derselbe Resolver wie der Lauf (Positivliste ohne Vollkatalog-Rueckfall);
- ungueltige Listenverweise werden eingeordnet (fremd/fehlt/inaktiv), ohne
  Produktbezug einer fremden Firma offenzulegen;
- Rollen: Firmenebene nur Admin/PM; Mandatsebene fuer den Berater nur
  Ergebnis, fehlende Bausteine und Weg (keine Detailzeilen/Hash);
- der GET-Pfad schreibt NICHTS (kein Musterkatalog, kein Nachweis, kein Lauf):
  jede INSERT/UPDATE/DELETE-Anweisung waehrend der Abfrage ist ein Fehler.
Alle Namen sind TESTWERTE.
"""
from __future__ import annotations

import sys
from contextlib import contextmanager
from pathlib import Path

import pytest
from sqlalchemy import event

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_ROOT / "tests"))

import test_audit_2026_11_fondsuniversum_fixes as fu  # noqa: E402
from models.mandates import Mandate  # noqa: E402
from models.review import Product, ProductUniverseEntry  # noqa: E402
from models.tenant import Tenant  # noqa: E402
from services.portfolio_engine import ensure_default_products, ensure_hedged_product_variants  # noqa: E402

session_factory = fu.session_factory  # fixture re-export
client = fu.client  # fixture re-export
h = fu.h
TENANT = "tenant-ready"


@contextmanager
def _no_writes(session_factory):
    """Jede schreibende SQL-Anweisung waehrend des Blocks wird gesammelt."""
    with session_factory() as probe:
        engine = probe.get_bind()
    writes: list[str] = []

    def before(conn, cursor, statement, params, context, executemany):
        head = statement.lstrip().split(" ", 1)[0].upper()
        if head in ("INSERT", "UPDATE", "DELETE", "REPLACE"):
            writes.append(statement.split("\n", 1)[0][:120])

    event.listen(engine, "before_cursor_execute", before)
    try:
        yield writes
    finally:
        event.remove(engine, "before_cursor_execute", before)


def _seed(session_factory):
    return h._seed_mandate(session_factory, suffix="ready", tenant_id=TENANT)


def _catalog(session_factory):
    with session_factory() as s:
        ensure_default_products(s, jurisdiction="CH")
        ensure_hedged_product_variants(s)
        s.commit()


def _evidence_for_all(session_factory, mandate_id):
    from product_evidence_test_support import provision_products

    with session_factory() as s:
        mandate = s.get(Mandate, mandate_id)
        provision_products(s, mandate, s.query(Product).filter(Product.deleted_at.is_(None)).all())
        s.commit()


def test_not_configured_and_the_get_writes_nothing(session_factory, client):
    m = _seed(session_factory)
    fu._as("admin-ready", "admin", TENANT)
    with _no_writes(session_factory) as writes:
        firm = client.get("/product-universe/readiness?jurisdiction=CH")
        mandate = client.get(f"/mandates/{m['mandate_id']}/product-universe/readiness")
    assert firm.status_code == 200 and mandate.status_code == 200, (firm.text, mandate.text)
    assert firm.json()["state"] == "PRODUCT_UNIVERSE_NOT_CONFIGURED"
    assert firm.json()["reason_code"] == "PRODUCT_UNIVERSE_NOT_CONFIGURED"
    assert mandate.json()["state"] == "PRODUCT_UNIVERSE_NOT_CONFIGURED"
    assert writes == [], writes
    with session_factory() as s:
        assert s.query(Product).count() == 0  # kein Musterkatalog durch die Anzeige


def test_incomplete_without_evidence_then_ready_with_evidence(session_factory, client):
    m = _seed(session_factory)
    _catalog(session_factory)
    fu._as("admin-ready", "admin", TENANT)
    with _no_writes(session_factory) as writes:
        firm = client.get("/product-universe/readiness?jurisdiction=CH").json()
    assert writes == [], writes
    assert firm["state"] == "PRODUCT_UNIVERSE_INCOMPLETE" and firm["missing_sub_asset_classes"]
    assert firm["pool_products"] > 0 and firm["evidence_complete_products"] == 0
    assert len(firm["catalog_hash"]) == 64 and firm["coverage"]
    _evidence_for_all(session_factory, m["mandate_id"])
    firm_after = client.get("/product-universe/readiness?jurisdiction=CH").json()
    assert firm_after["state"] == "READY", firm_after["missing_sub_asset_classes"]
    assert firm_after["reason_code"] is None and firm_after["missing_sub_asset_classes"] == []
    assert firm_after["catalog_hash"] != firm["catalog_hash"]
    fu._as(m["advisor_id"], "advisor", TENANT)
    summary = client.get(f"/mandates/{m['mandate_id']}/product-universe/readiness").json()
    assert summary["state"] == "READY"
    assert set(summary) == {"jurisdiction", "state", "reason_code", "message", "missing_sub_asset_classes"}


def test_positive_list_semantics_and_invalid_references(session_factory, client):
    m = _seed(session_factory)
    _catalog(session_factory)
    now = h._now()
    with session_factory() as s:
        s.add(Tenant(id="tenant-fremd-r", display_name="x", slug="x-r", hosting_tier="tier2",
                     license_status="active", is_active=1, created_at=now, updated_at=now))
        s.add(Product(id="privat-fremd-r", product_name="Privatfonds Fremd (Test)", asset_class="Aktien",
                      product_type="Fonds", currency="CHF", ter_bps=30, is_active=1, tenant_id="tenant-fremd-r",
                      created_at=now, updated_at=now))
        for entry_id, product_id in (("ue-fremd-r", "privat-fremd-r"), ("ue-fehlt-r", "gibt-es-nicht")):
            s.add(ProductUniverseEntry(id=entry_id, tenant_id=TENANT, jurisdiction="CH", product_id=product_id,
                                       created_by="system", created_at=now, updated_at=now))
        s.commit()
    fu._as("admin-ready", "admin", TENANT)
    firm = client.get("/product-universe/readiness?jurisdiction=CH").json()
    # Liste gefuehrt, aber ohne verwendbares Produkt -> leer, nie Vollkatalog
    assert firm["state"] == "PRODUCT_UNIVERSE_NOT_CONFIGURED" and firm["pool_products"] == 0
    assert firm["positive_list"] is True and firm["positive_list_active_entries"] == 2
    reasons = {item["entry_id"]: item for item in firm["invalid_references"]}
    assert reasons["ue-fremd-r"] == {"entry_id": "ue-fremd-r", "reason": "fremd", "product_id": None}
    assert reasons["ue-fehlt-r"]["reason"] == "fehlt"
    assert "Privatfonds Fremd" not in str(firm)
    mandate = client.get(f"/mandates/{m['mandate_id']}/product-universe/readiness").json()
    assert mandate["state"] == "PRODUCT_UNIVERSE_NOT_CONFIGURED"  # derselbe Resolver wie der Lauf


@pytest.mark.parametrize("role,expected", [
    ("admin", 200), ("portfolio_management", 200), ("advisor", 403), ("readonly", 403),
])
def test_firm_level_roles(session_factory, client, role, expected):
    _seed(session_factory)
    fu._as(f"{role}-ready", role, TENANT)
    assert client.get("/product-universe/readiness?jurisdiction=CH").status_code == expected


def test_readiness_module_is_loaded_packaged_and_read_only():
    import json
    import re

    frontend = BACKEND_ROOT.parent / "ares-desktop" / "frontend"
    assert (frontend / "desktop-api.js").read_text(encoding="utf-8").count("script.src = './universe-readiness.js';") == 1
    package = json.loads((frontend.parent / "package.json").read_text(encoding="utf-8"))
    assert "frontend/universe-readiness.js" in package["build"]["files"]
    source = (frontend / "universe-readiness.js").read_text(encoding="utf-8")
    assert set(re.findall(r"API\.(get|post|put|delete|fetch)\(", source)) == {"get"}  # nur lesend
    assert "innerHTML" not in source


def test_recommendation_generate_keeps_typed_reference_data_refusal(session_factory, client, monkeypatch):
    """Lauf N der gepackten EXE fand: ohne Referenzpaket lehnte der Empfehlungslauf
    nur mit Freitext ab. Jetzt traegt die 409 den Reason-Code (wie target-allocation)."""
    import routers.review as review
    from core.risk_parameter_set import ReferenceDataPackageMissing

    def refuse(*args, **kwargs):
        raise ReferenceDataPackageMissing("Es fehlen freigegebene Referenzdaten (OptimizerPolicy).")

    monkeypatch.setattr(review, "generate_recommendation_run", refuse)
    m = _seed(session_factory)
    fu._as(m["advisor_id"], "advisor", TENANT)
    r = client.post(f"/mandates/{m['mandate_id']}/recommendations/generate", json={})
    assert r.status_code == 409, r.text
    assert "REFERENCE_DATA_PACKAGE_MISSING" in r.text, r.text
