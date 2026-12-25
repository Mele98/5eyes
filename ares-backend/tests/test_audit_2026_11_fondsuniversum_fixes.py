"""Audit 2026-11 / 03 (Fondsuniversum und Eingrenzung): Regressionstests.

Uebernimmt die Reproduzenten R1, R3, R5, R6 und R7 aus Anhang A des
Audit-Berichts als regulaere Tests, mit umgedrehten Erwartungen (der
Reproducer assertete den fehlerhaften Ist-Zustand). R2, R4, R8 und R9 sind
Owner-Entscheide und bewusst nicht Teil dieser Datei.

Isolation: jede Testfunktion hat eine eigene SQLite-Datei unter tmp_path
(session_factory aus test_rec001_cross_tenant_product_visibility); die
TestClient-Lifespan laeuft gegen die per conftest isolierte DB_PATH.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_ROOT))
sys.path.insert(0, str(BACKEND_ROOT / "tests"))

import test_rec001_cross_tenant_product_visibility as h  # noqa: E402
from database import get_db  # noqa: E402
from main import app  # noqa: E402
from models.mandates import Mandate  # noqa: E402
from models.product_eligibility import ProductEligibilityRule  # noqa: E402
from models.review import AuditLog, Product, ProductUniverseEntry  # noqa: E402
from models.tenant import Tenant  # noqa: E402
from models.users import User  # noqa: E402
from services.auth import get_current_user  # noqa: E402
from services.portfolio_engine import ensure_default_products, generate_recommendation_run  # noqa: E402
from core.reason_codes import DomainError  # noqa: E402

session_factory = h.session_factory  # fixture re-export



def _gen(SF, mid, adv):
    with SF() as s:
        mandate = s.query(Mandate).filter(Mandate.id == mid).first()
        res = generate_recommendation_run(s, mandate, adv, preferences=None)
        s.commit()
    return res


@pytest.fixture()
def client(session_factory):
    def override_db():
        with session_factory() as s:
            yield s
    app.dependency_overrides[get_db] = override_db
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def _as(user_id, role, tenant_id):
    u = User(id=user_id, username=user_id, password_hash="h", full_name=user_id,
             role=role, is_active=1, tenant_id=tenant_id)
    app.dependency_overrides[get_current_user] = lambda: u


def _strict(monkeypatch):
    from config import settings
    monkeypatch.setattr(settings, "strict_tenant_isolation", True)


def _two_tenants_and_global_product(session_factory):
    now = h._now()
    with session_factory() as s:
        for tid in ("firm-a", "firm-b"):
            s.add(Tenant(id=tid, display_name=tid, slug=tid, hosting_tier="tier2",
                         license_status="active", is_active=1, created_at=now, updated_at=now))
        s.add(Product(id="g1", product_name="Globaler Fonds", asset_class="Aktien", product_type="ETF",
                      currency="CHF", ter_bps=20, is_active=1, created_at=now, updated_at=now))
        s.add(Product(id="own-a", product_name="Eigener Fonds A", asset_class="Aktien", product_type="Fonds",
                      currency="CHF", ter_bps=30, is_active=1, tenant_id="firm-a",
                      created_at=now, updated_at=now))
        s.commit()


# --- R1: Deaktivierter globaler Katalog wird nicht neu angelegt ------------
def test_r1_deactivated_global_catalog_is_not_reseeded(session_factory):
    m = h._seed_mandate(session_factory, suffix="r1", tenant_id="tenant-r1")
    _gen(session_factory, m["mandate_id"], m["advisor_id"])
    with session_factory() as s:
        global_ids_before = {p.id for p in s.query(Product).filter(Product.tenant_id.is_(None)).all()}
        for p in s.query(Product).filter(Product.tenant_id.is_(None)).all():
            p.is_active = 0
        s.commit()
    assert global_ids_before
    h._add_cheap_private_product(session_factory, product_id="own-r1", tenant_id="tenant-r1")
    try:
        _gen(session_factory, m["mandate_id"], m["advisor_id"])
    except Exception:  # noqa: BLE001 -- ein Abbruch mangels Produkten ist zulaessig, ein Reseed nicht
        pass
    with session_factory() as s:
        ensure_default_products(s, jurisdiction="CH")  # auch der direkte Startpfad seedet nicht
        s.commit()
        global_after = s.query(Product).filter(Product.tenant_id.is_(None)).all()
    assert {p.id for p in global_after} == global_ids_before, "kein Duplikat-Katalog, gleiche IDs"
    assert all(p.is_active == 0 for p in global_after), "deaktivierte Katalogfonds bleiben deaktiviert"


def test_r1_fresh_database_still_seeds_once(session_factory):
    with session_factory() as s:
        ensure_default_products(s, jurisdiction="CH")
        s.commit()
        first = s.query(Product).filter(Product.tenant_id.is_(None)).count()
        ensure_default_products(s, jurisdiction="CH")
        s.commit()
        second = s.query(Product).filter(Product.tenant_id.is_(None)).count()
    assert first > 0 and second == first


# --- R3: Tenant-Admin darf globale Produkte nicht aendern ------------------
def test_r3_tenant_admin_cannot_mutate_global_product(session_factory, client, monkeypatch):
    _strict(monkeypatch)
    _two_tenants_and_global_product(session_factory)
    _as("admin-a", "admin", "firm-a")
    r = client.put("/products/g1", json={"ter_bps": 999, "is_active": 0})
    r_override = client.put("/products/g1/market-override", json={"lookup_symbol_override": "X"})
    _as("adv-b", "advisor", "firm-b")
    seen_b = [p for p in client.get("/products").json() if p["id"] == "g1"]
    with session_factory() as s:
        g = s.get(Product, "g1")
        state = (g.ter_bps, g.is_active, g.lookup_symbol_override)
    assert r.status_code == 403, r.text
    assert "Globale Katalogfonds" in r.json()["detail"]
    assert r_override.status_code == 403, r_override.text
    assert state == (20, 1, None)
    assert seen_b, "firm-b sieht den globalen Fonds weiterhin"


def test_r3_tenant_admin_can_still_edit_own_product(session_factory, client, monkeypatch):
    _strict(monkeypatch)
    _two_tenants_and_global_product(session_factory)
    _as("admin-a", "admin", "firm-a")
    r = client.put("/products/own-a", json={"ter_bps": 25})
    assert r.status_code == 200, r.text
    assert r.json()["ter_bps"] == 25


def test_r3_super_admin_may_edit_global_product(session_factory, client, monkeypatch):
    _strict(monkeypatch)
    _two_tenants_and_global_product(session_factory)
    _as("root", "super_admin", None)
    r = client.put("/products/g1", json={"ter_bps": 22})
    assert r.status_code == 200, r.text
    with session_factory() as s:
        assert s.get(Product, "g1").ter_bps == 22


def test_r3_batch_write_pool_excludes_global_catalog_for_tenant_admin(session_factory, monkeypatch):
    _strict(monkeypatch)
    _two_tenants_and_global_product(session_factory)
    from routers.review import _writable_products_query
    admin_a = User(id="admin-a", username="admin-a", password_hash="h", full_name="a",
                   role="admin", is_active=1, tenant_id="firm-a")
    root = User(id="root", username="root", password_hash="h", full_name="r",
                role="super_admin", is_active=1, tenant_id=None)
    with session_factory() as s:
        assert {p.id for p in _writable_products_query(s, admin_a).all()} == {"own-a"}
        assert "g1" in {p.id for p in _writable_products_query(s, root).all()}


# --- R5: Jurisdiktion normalisiert, ungueltig = 422, geleerte Liste warnt ---
def _universe_product(session_factory, pid="g5"):
    now = h._now()
    with session_factory() as s:
        s.add(Product(id=pid, product_name="Fonds 5", asset_class="Aktien", product_type="ETF",
                      currency="CHF", is_active=1, created_at=now, updated_at=now))
        s.commit()


def test_r5_universe_jurisdiction_is_normalized(session_factory, client):
    _universe_product(session_factory)
    _as("admin-m", "admin", "main")
    r = client.post("/product-universe", json={"jurisdiction": " ch ", "product_id": "g5"})
    assert r.status_code == 201, r.text
    assert r.json()["jurisdiction"] == "CH"
    listed = client.get("/product-universe?jurisdiction=ch").json()
    assert [e["product_id"] for e in listed] == ["g5"]


@pytest.mark.parametrize("bad", ["XX", "Schweiz", "", "C H", "CHE"])
def test_r5_invalid_universe_jurisdiction_rejected(session_factory, client, bad):
    _universe_product(session_factory)
    _as("admin-m", "admin", "main")
    r = client.post("/product-universe", json={"jurisdiction": bad, "product_id": "g5"})
    assert r.status_code == 422, r.text
    with session_factory() as s:
        assert s.query(ProductUniverseEntry).count() == 0


def test_r5_iso_code_list_is_complete():
    """N-855-1: genau die 249 offiziellen Codes, keine verketteten Kunstcodes."""
    from schemas.review import ISO_3166_ALPHA2_CODES
    assert len(ISO_3166_ALPHA2_CODES) == 249
    assert all(len(code) == 2 and code.isascii() and code.isupper() for code in ISO_3166_ALPHA2_CODES)
    assert {"BE", "HU", "ID", "SI", "ME", "VN", "CH", "DE", "AT", "LI"} <= ISO_3166_ALPHA2_CODES


@pytest.mark.parametrize("code", ["be", " HU", "id", "SI", "me ", "vn"])
def test_r5_previously_dropped_iso_codes_accepted(session_factory, client, code):
    _universe_product(session_factory)
    _as("admin-m", "admin", "main")
    r = client.post("/product-universe", json={"jurisdiction": code, "product_id": "g5"})
    assert r.status_code == 201, r.text
    assert r.json()["jurisdiction"] == code.strip().upper()


def test_r5_emptied_universe_blocks_instead_of_full_catalog(session_factory, client):
    """H-212 C-H212-958-01 (ersetzt R5/F5-Warnung): eine geleerte Positivliste
    faellt nicht mehr auf den Vollkatalog zurueck, sondern sperrt typisiert."""
    m = h._seed_mandate(session_factory, suffix="r5", tenant_id="tenant-r5")
    first = _gen(session_factory, m["mandate_id"], m["advisor_id"])  # nie gepflegte Liste: Katalog
    pid = first["positions"][0]["product_id"]
    _as("admin-r5", "admin", "tenant-r5")
    created = client.post("/product-universe", json={"jurisdiction": "CH", "product_id": pid})
    assert created.status_code == 201, created.text
    deleted = client.delete(f"/product-universe/{created.json()['id']}")
    assert deleted.status_code == 204, deleted.text
    with session_factory() as s:
        audit = s.query(AuditLog).filter(
            AuditLog.table_name == "product_universe_entries", AuditLog.field_name == "universe_scope",
        ).all()
    assert audit and "gesperrt" in (audit[0].new_value or "")
    with pytest.raises(DomainError) as excinfo:
        _gen(session_factory, m["mandate_id"], m["advisor_id"])
    assert excinfo.value.reason_code == "PRODUCT_UNIVERSE_NOT_CONFIGURED"


# --- R6: nicht editierbare Felder -> 422 statt still verworfen -------------
def _p6(session_factory):
    now = h._now()
    with session_factory() as s:
        s.add(Product(id="p6", product_name="Fonds 6", asset_class="Aktien", product_type="Fonds",
                      currency="CHF", isin="CH0000000BAD", symbol="BAD", is_active=1,
                      tenant_id="main", created_at=now, updated_at=now))
        s.commit()


def test_r6_changing_immutable_fields_is_rejected(session_factory, client):
    _p6(session_factory)
    _as("admin-m", "admin", "main")
    r = client.put("/products/p6", json={"isin": "CH0000000GUT", "symbol": "GUT", "product_type": "ETF",
                                         "product_name": "Fonds 6 korrigiert"})
    assert r.status_code == 422, r.text
    detail = r.json()["detail"]
    assert "isin" in detail and "symbol" in detail and "product_type" in detail
    with session_factory() as s:
        p = s.get(Product, "p6")
        assert (p.isin, p.symbol, p.product_type, p.product_name) == ("CH0000000BAD", "BAD", "Fonds", "Fonds 6")


def test_r6_unchanged_immutable_fields_are_accepted(session_factory, client):
    """Das Bearbeiten-Formular sendet isin/symbol/product_type immer mit."""
    _p6(session_factory)
    _as("admin-m", "admin", "main")
    r = client.put("/products/p6", json={"isin": "CH0000000BAD", "symbol": " BAD ", "product_type": "Fonds",
                                         "product_name": "Fonds 6 korrigiert"})
    assert r.status_code == 200, r.text
    assert r.json()["product_name"] == "Fonds 6 korrigiert"
    assert r.json()["isin"] == "CH0000000BAD"


# --- R7: Re-Import ueberschreibt nichts mit leer und meldet Eignung ---------
_R7_ROW = {"product_name": "Hausfonds 7", "product_type": "Fonds", "asset_class": "Aktien",
           "isin": "CH0000000R08", "sub_asset_class": "Aktien Schweiz", "ter_bps": 40,
           "suitability_profile_from": 3, "suitability_profile_to": 10}


def _r7_rules(session_factory, pid):
    with session_factory() as s:
        rules = s.query(ProductEligibilityRule).filter(ProductEligibilityRule.product_id == pid).all()
        return sorted((r.profile_from, r.profile_to, r.status) for r in rules), {r.id: r.supersedes_id for r in rules}


def _r7_create_and_maintain(client):
    """Codex H-291 3.1: die Pflege per PUT ist eine wesentliche Aenderung
    (Exposure, Liquiditaet, Rating). Der Erfassungs-Entwurf wird dabei durch
    einen Entwurf derselben Person ersetzt (zurueckgezogen + neu, gleiche
    Eignung 3-10): danach ist genau EIN Entwurf offen."""
    r1 = client.post("/products/import", json={"products": [_R7_ROW]}).json()
    pid = r1["items"][0]["product_id"]
    client.put(f"/products/{pid}", json={"country_exposure_json": '{"CH": 10000}', "liquidity_tier": "daily",
                                         "credit_rating": "AA"})
    return pid


def test_r7_reimport_keeps_maintained_fields_and_reports_new_eligibility(session_factory, client):
    _as("admin-m", "admin", "main")
    pid = _r7_create_and_maintain(client)
    row2 = dict(_R7_ROW, ter_bps=35, suitability_profile_from=7)
    r2 = client.post("/products/import", json={"products": [row2]}).json()
    with session_factory() as s:
        p = s.get(Product, pid)
        state = (p.ter_bps, p.country_exposure_json, p.liquidity_tier, p.credit_rating)
    assert state == (35, '{"CH": 10000}', "daily", "AA")
    item = r2["items"][0]
    assert item["status"] == "updated"
    assert item["eligibility_note"] and "Freigabe" in item["eligibility_note"]
    bands, _ = _r7_rules(session_factory, pid)
    # Der nie freigegebene Erst-Entwurf wird zurueckgezogen, die neue Eignung ist der offene Entwurf.
    # (H-291 3.1: dazu der bei der Pflege ersetzte Erfassungs-Entwurf.)
    assert bands == [(3, 10, "retired"), (3, 10, "retired"), (7, 10, "draft")]


def test_r7_csv_reimport_with_empty_cells_keeps_fields(session_factory, client):
    _as("admin-m", "admin", "main")
    pid = _r7_create_and_maintain(client)
    header = "product_name,product_type,asset_class,isin,ter_bps,liquidity_tier,suitability_profile_from,suitability_profile_to"
    body = header + "\nHausfonds 7,Fonds,Aktien,CH0000000R08,,,3,10\n"
    r = client.post("/products/import/csv", files={"file": ("f.csv", body.encode("utf-8"), "text/csv")})
    assert r.status_code == 201, r.text
    assert r.json()["items"][0]["eligibility_note"] is None
    with session_factory() as s:
        p = s.get(Product, pid)
        assert (p.ter_bps, p.liquidity_tier, p.credit_rating, p.sub_asset_class) == (40, "daily", "AA", "Aktien Schweiz")
    bands, _ = _r7_rules(session_factory, pid)
    # H-291 3.1: der zurueckgezogene ist der bei der Pflege ersetzte Erfassungs-Entwurf.
    assert bands == [(3, 10, "draft"), (3, 10, "retired")], "unveraenderte Eignung erzeugt keinen neuen Entwurf"


def test_r7_changed_eligibility_supersedes_approved_rule_only_after_four_eyes(session_factory, client):
    from services.product_eligibility_governance import approve_rule

    _as("admin-m", "admin", "main")
    pid = _r7_create_and_maintain(client)
    with session_factory() as s:
        (rule,) = s.query(ProductEligibilityRule).filter(ProductEligibilityRule.product_id == pid,
                                                          ProductEligibilityRule.status == "draft").all()
        approve_rule(s, rule_id=rule.id, approver_id="zweite-person", tenant_id="main")
        s.commit()
        first_rule_id = rule.id
    r2 = client.post("/products/import", json={"products": [dict(_R7_ROW, suitability_profile_from=7)]}).json()
    assert r2["items"][0]["eligibility_note"]
    bands, supersedes = _r7_rules(session_factory, pid)
    assert bands == [(3, 10, "approved"), (3, 10, "retired"), (7, 10, "draft")], "alte Regel gilt bis zur Freigabe"
    new_id = next(rid for rid, sup in supersedes.items() if sup == first_rule_id)
    with session_factory() as s:
        approve_rule(s, rule_id=new_id, approver_id="zweite-person", tenant_id="main")
        s.commit()
    bands, _ = _r7_rules(session_factory, pid)
    assert bands == [(3, 10, "retired"), (3, 10, "retired"), (7, 10, "approved")]
    with session_factory() as s:
        from services.product_eligibility import resolve_active_rules_for_product
        active = resolve_active_rules_for_product(s, s.get(Product, pid), jurisdiction="CH", tenant_id="main")
        assert [(r.profile_from, r.profile_to) for r in active] == [(7, 10)]
        assert json.loads(active[0].service_modes_json) == ["investment_advice", "portfolio_management"]


def test_r7_supersession_is_point_in_time_correct(session_factory, client):
    """N-855-2: alte Regel gilt bis zur Freigabe, neue ab der Freigabe (nicht
    ab dem Import); rule_hash der alten Regel bleibt unveraendert."""
    from services.product_eligibility import resolve_active_rules_for_product
    from services.product_eligibility_governance import approve_rule

    _as("admin-m", "admin", "main")
    pid = _r7_create_and_maintain(client)
    with session_factory() as s:
        (rule,) = s.query(ProductEligibilityRule).filter(ProductEligibilityRule.product_id == pid,
                                                          ProductEligibilityRule.status == "draft").all()
        approve_rule(s, rule_id=rule.id, approver_id="zweite-person", tenant_id="main")
        s.commit()
        old_id, old_hash = rule.id, rule.rule_hash
    client.post("/products/import", json={"products": [dict(_R7_ROW, suitability_profile_from=7)]})
    approved_at = "2099-01-01T00:00:00.000Z"
    with session_factory() as s:
        new = s.query(ProductEligibilityRule).filter(ProductEligibilityRule.supersedes_id == old_id).one()
        approve_rule(s, rule_id=new.id, approver_id="zweite-person", tenant_id="main", now=approved_at)
        s.commit()
        old = s.get(ProductEligibilityRule, old_id)
        new = s.get(ProductEligibilityRule, new.id)
        assert old.valid_to == approved_at
        assert new.valid_from == approved_at
        assert old.rule_hash == old_hash
        product = s.get(Product, pid)

        def bands(as_of=None):
            kwargs = {} if as_of is None else {"as_of": as_of}
            return [(r.profile_from, r.profile_to) for r in resolve_active_rules_for_product(
                s, product, jurisdiction="CH", tenant_id="main", **kwargs)]

        # N-855-6: echter Resolver statt Statusfilter-Umgehung. Stichtag
        # zwischen Import und Freigabe -> die damals geltende (heute retired) Regel.
        assert bands("2098-06-01T00:00:00.000Z") == [(3, 10)]
        # Stichtag nach der Freigabe -> nur die neue Regel.
        assert bands("2099-06-01T00:00:00.000Z") == [(7, 10)]
        # Ohne as_of (aktueller Stand, vor dem kuenstlichen Freigabezeitpunkt
        # 2099): nur `approved`-Regeln; die neue gilt erst ab 2099, die alte
        # ist retired -> keine aktuell gueltige Regel. Verhalten ohne as_of
        # unveraendert (Statusfilter `approved`).
        assert bands() == []


def test_n855_6_withdrawn_draft_never_counts_point_in_time(session_factory, client):
    """Ein zurueckgezogener, nie freigegebener Entwurf (retired, approved_at
    NULL) zaehlt auch fuer Stichtage in seinem Fenster nicht."""
    from datetime import datetime, timedelta, timezone
    from services.product_eligibility import resolve_active_rules_for_product

    _as("admin-m", "admin", "main")
    pid = _r7_create_and_maintain(client)
    client.post("/products/import", json={"products": [dict(_R7_ROW, suitability_profile_from=7)]})
    as_of = (datetime.now(timezone.utc) + timedelta(seconds=5)).isoformat()
    with session_factory() as s:
        product = s.get(Product, pid)
        assert resolve_active_rules_for_product(s, product, jurisdiction="CH", tenant_id="main", as_of=as_of) == []


def test_n855_7_every_stored_rule_reproduces_its_rule_hash(session_factory, client):
    """N-855-7: nach Freigabe, Re-Import (zurueckgezogener Entwurf),
    Abloesung (valid_to gesetzt) und neuer Freigabe (valid_from gesetzt)
    rechnet JEDE gespeicherte Regel ihren rule_hash aus der eigenen Zeile nach
    -- Standardkatalog eingeschlossen (bestehende Hashes byte-gleich)."""
    from services.product_eligibility import DEFAULT_CATALOG_BOOTSTRAP_IDENTITY
    from services.product_eligibility_governance import (
        TENANT_PRODUCT_RULE_SOURCE, approve_rule, rule_hash_from_row,
    )

    with session_factory() as s:
        ensure_default_products(s, jurisdiction="CH")
        s.commit()
    _as("admin-m", "admin", "main")
    pid = _r7_create_and_maintain(client)
    client.post("/products/import", json={"products": [dict(_R7_ROW, suitability_profile_from=5)]})
    with session_factory() as s:
        (draft,) = s.query(ProductEligibilityRule).filter(
            ProductEligibilityRule.product_id == pid, ProductEligibilityRule.status == "draft").all()
        approve_rule(s, rule_id=draft.id, approver_id="zweite-person", tenant_id="main")
        s.commit()
    client.post("/products/import", json={"products": [dict(_R7_ROW, suitability_profile_from=7)]})
    _as("admin-2", "admin", "main")
    assert client.post(f"/products/{pid}/eligibility-rule/approve", json={}).status_code == 200
    with session_factory() as s:
        rules = s.query(ProductEligibilityRule).all()
        statuses = sorted(r.status for r in rules if r.product_id == pid)
        assert statuses == ["approved", "retired", "retired", "retired"]  # H-291 3.1: + Pflege-Ersatz
        assert any(r.valid_to for r in rules if r.product_id == pid), "Abloesung mit valid_to vorhanden"
        assert len(rules) > 30, "Standardkatalog-Regeln mitgeprueft"
        for rule in rules:
            source = (DEFAULT_CATALOG_BOOTSTRAP_IDENTITY if rule.created_by == DEFAULT_CATALOG_BOOTSTRAP_IDENTITY
                      else TENANT_PRODUCT_RULE_SOURCE)
            assert rule_hash_from_row(rule, source=source) == rule.rule_hash, (rule.id, rule.status)


# --- N-855-3: Tenant-Admin-UI nur mit strikter Mandantentrennung ------------
def test_n855_3_tenant_admin_ui_without_strict_isolation_rejected():
    from config import Settings
    with pytest.raises(ValueError, match="tenant_admin_ui_enabled=true erfordert strikte Mandantentrennung"):
        Settings(app_env="development", deployment_tier="tier1", tenancy_mode="single",
                 tenant_admin_ui_enabled=True, strict_tenant_isolation=False)


@pytest.mark.parametrize("overrides", [
    {"strict_tenant_isolation": True},
    {"deployment_tier": "tier2"},
    {"tenancy_mode": "multi"},
])
def test_n855_3_tenant_admin_ui_with_effective_strict_isolation_allowed(overrides):
    from config import Settings
    base = {"app_env": "development", "deployment_tier": "tier1", "tenancy_mode": "single",
            "tenant_admin_ui_enabled": True, "strict_tenant_isolation": False,
            "deployment_mode": "multi_tenant"}
    cfg = Settings(**{**base, **overrides})
    assert cfg.tenant_admin_ui_enabled is True


def test_n855_3_tier1_default_without_admin_ui_unchanged():
    from config import Settings
    cfg = Settings(app_env="development", deployment_tier="tier1", tenancy_mode="single",
                   tenant_admin_ui_enabled=False, strict_tenant_isolation=False)
    assert cfg.tenant_admin_ui_enabled is False


# --- N-855-4: Audit-Eintraege fuer Zurueckziehen und Abloesen ---------------
def _rule_audit(session_factory):
    with session_factory() as s:
        return [(a.record_id, a.action, a.field_name, a.old_value, a.new_value)
                for a in s.query(AuditLog).filter(AuditLog.table_name == "product_eligibility_rules").all()]


def test_n855_4_reimport_logs_retired_draft_and_new_draft(session_factory, client):
    _as("admin-m", "admin", "main")
    pid = _r7_create_and_maintain(client)
    with session_factory() as s:  # H-291 3.1: der offene (nach der Pflege ersetzte) Entwurf
        (first_draft_id,) = [r.id for r in s.query(ProductEligibilityRule).filter(
            ProductEligibilityRule.product_id == pid, ProductEligibilityRule.status == "draft")]
    client.post("/products/import", json={"products": [dict(_R7_ROW, suitability_profile_from=7)]})
    audit = _rule_audit(session_factory)
    retired = [a for a in audit if a[0] == first_draft_id and a[2] == "status"]
    assert retired and retired[0][3] == "draft" and retired[0][4].startswith("retired;")
    created = [a for a in audit if a[1] == "CREATE" and "reimport_eligibility_change" in (a[4] or "")]
    assert len(created) == 1 and f"product={pid}" in created[0][4]


def test_n855_4_approval_logs_superseded_rule(session_factory, client):
    from services.product_eligibility_governance import approve_rule

    _as("admin-m", "admin", "main")
    pid = _r7_create_and_maintain(client)
    with session_factory() as s:
        (rule,) = s.query(ProductEligibilityRule).filter(ProductEligibilityRule.product_id == pid,
                                                          ProductEligibilityRule.status == "draft").all()
        approve_rule(s, rule_id=rule.id, approver_id="zweite-person", tenant_id="main")
        s.commit()
        old_id = rule.id
    client.post("/products/import", json={"products": [dict(_R7_ROW, suitability_profile_from=7)]})
    _as("admin-2", "admin", "main")
    r = client.post(f"/products/{pid}/eligibility-rule/approve", json={})
    assert r.status_code == 200, r.text
    audit = _rule_audit(session_factory)
    superseded = [a for a in audit if a[0] == old_id and a[2] == "status"]
    assert superseded and superseded[0][3] == "approved" and "superseded_by=" in superseded[0][4]
    summary = [a for a in audit if a[0] == pid and (a[4] or "").startswith("approved:")]
    assert summary and f"superseded:{old_id}" in summary[-1][4]


# --- C-855-01 / N-855-9: Point-in-Time erst ab Freigabe ----------------------
_T0 = "2030-01-01T00:00:00Z"            # Erstregel verfasst (Entwurf)
_T1 = "2030-01-02T10:00:00Z"            # Erstregel freigegeben
_T2 = "2030-02-01T00:00:00+00:00"       # Re-Import: Folge-Entwurf
_T3 = "2030-03-01T00:00:00.000Z"        # Folgeregel freigegeben


def _pit_product(s, pid="pit-1"):
    now = h._now()
    p = Product(id=pid, product_name=f"PIT {pid}", product_type="Fonds", asset_class="Aktien",
                currency="CHF", is_active=1, tenant_id="main", created_at=now, updated_at=now)
    s.add(p)
    s.flush()
    return p


def _pit_chain(s):
    """Erstregel (T0 verfasst, T1 freigegeben), Folgeregel (T2 verfasst, T3 freigegeben)."""
    from services.product_eligibility import author_tenant_product_rule, reauthor_tenant_product_rule_on_import
    from services.product_eligibility_governance import approve_rule

    product = _pit_product(s)
    first = author_tenant_product_rule(
        s, product=product, created_by_user_id="autor", jurisdiction="CH", profile_from=3, profile_to=10,
        service_modes=["investment_advice", "portfolio_management"], now=_T0)
    s.flush()
    approve_rule(s, rule_id=first.id, approver_id="pruefer", tenant_id="main", now=_T1)
    row = dict(suitability_profile_from=7, suitability_profile_to=10)
    second, _ = reauthor_tenant_product_rule_on_import(
        s, product=product, jurisdiction="CH", created_by_user_id="autor", row=row,
        explicit_fields={"suitability_profile_from", "suitability_profile_to"}, now=_T2)
    s.flush()
    approve_rule(s, rule_id=second.id, approver_id="pruefer", tenant_id="main", now=_T3)
    s.commit()
    return product, first.id, second.id


def _pit_bands(s, product, as_of):
    from services.product_eligibility import resolve_active_rules_for_product
    return [(r.profile_from, r.profile_to) for r in resolve_active_rules_for_product(
        s, product, jurisdiction="CH", tenant_id="main", as_of=as_of)]


@pytest.mark.parametrize("as_of, expected", [
    ("2030-01-01T12:00:00Z", []),                              # (a) verfasst, noch nicht freigegeben
    ("2030-01-02T10:00:00Z", [(3, 10)]),                       # (b) exakt an der Erstfreigabe
    ("2030-02-15T00:00:00+00:00", [(3, 10)]),                  # (d) Altfenster, Folge-Entwurf offen
    ("2030-02-28T23:59:59.999999+00:00", [(3, 10)]),           # (d) letzte Mikrosekunde des Altfensters
    ("2030-03-01T00:00:00+00:00", [(7, 10)]),                  # (b) exakt an der Folgefreigabe
    ("2031-01-01T00:00:00Z", [(7, 10)]),                       # (c) danach
])
def test_c855_01_point_in_time_counts_only_from_approval(session_factory, as_of, expected):
    with session_factory() as s:
        product, _first, _second = _pit_chain(s)
        assert _pit_bands(s, product, as_of) == expected


def test_c855_01_never_approved_draft_never_counts(session_factory):
    """(e) nie freigegebener Entwurf: zu keinem Stichtag wirksam."""
    from services.product_eligibility import author_tenant_product_rule

    with session_factory() as s:
        product = _pit_product(s, pid="pit-draft")
        author_tenant_product_rule(
            s, product=product, created_by_user_id="autor", jurisdiction="CH", profile_from=1, profile_to=10,
            service_modes=["investment_advice"], now=_T0)
        s.commit()
        for as_of in (_T0, "2030-06-01T00:00:00Z", "2099-01-01T00:00:00Z"):
            assert _pit_bands(s, product, as_of) == []


def test_c855_01_mixed_timestamp_formats_in_same_second(session_factory):
    """Freigabe als '...10:00:00Z', Stichtage in '+00:00' bzw. mit Bruchteil in
    derselben Sekunde: Vergleich als datetime, nicht als String (ein
    String-Vergleich werten '10:00:00Z' groesser als '10:00:00.5...')."""
    with session_factory() as s:
        product, _first, _second = _pit_chain(s)
        assert _pit_bands(s, product, "2030-01-02T10:00:00+00:00") == [(3, 10)]
        assert _pit_bands(s, product, "2030-01-02T10:00:00.500000+00:00") == [(3, 10)]
        assert _pit_bands(s, product, "2030-01-02T10:00:00.5Z") == [(3, 10)]
        assert _pit_bands(s, product, "2030-01-02T09:59:59.999999+00:00") == []


def test_c855_01_rule_set_must_be_approved_at_as_of(session_factory):
    """Auch das Regelset zaehlt erst ab seiner Freigabe; Legacy ohne
    Freigabezeitpunkt ist historisch fail-closed."""
    from models.product_eligibility import ProductEligibilityRuleSet

    with session_factory() as s:
        product, first_id, _second = _pit_chain(s)
        rule_set = s.get(ProductEligibilityRuleSet, s.get(ProductEligibilityRule, first_id).rule_set_id)
        rule_set.approved_at = "2030-01-05T00:00:00Z"
        s.commit()
        assert _pit_bands(s, product, "2030-01-03T00:00:00Z") == []
        assert _pit_bands(s, product, "2030-01-05T00:00:00+00:00") == [(3, 10)]
        rule_set.approved_at = None
        s.commit()
        assert _pit_bands(s, product, "2031-01-01T00:00:00Z") == []


def test_c855_01_legacy_rule_without_approved_at_is_fail_closed(session_factory):
    with session_factory() as s:
        product, first_id, second_id = _pit_chain(s)
        s.get(ProductEligibilityRule, second_id).approved_at = None
        s.commit()
        assert _pit_bands(s, product, "2031-01-01T00:00:00Z") == []


# --- N-855-10: Konsistenzguard der Abloesekette -------------------------------
def test_n855_10_supersession_chain_is_consistent(session_factory):
    from services.product_eligibility_governance import parse_utc_timestamp, supersession_chain_violations

    with session_factory() as s:
        _product, first_id, second_id = _pit_chain(s)
        first, second = s.get(ProductEligibilityRule, first_id), s.get(ProductEligibilityRule, second_id)
        assert (parse_utc_timestamp(first.valid_to) == parse_utc_timestamp(second.valid_from)
                == parse_utc_timestamp(second.approved_at))
        assert supersession_chain_violations(s, second) == []
        # Manipulation: Altfenster in die Folgeregel hinein verlaengert.
        first.valid_to = "2030-04-01T00:00:00Z"
        violations = supersession_chain_violations(s, second)
        assert any("ungleich" in v for v in violations)
        assert any("ueberlappen" in v for v in violations)


def test_n855_10_inconsistent_supersession_is_rejected(session_factory):
    """Freigabe der Folgeregel VOR Beginn der Altregel ergaebe valid_to <
    valid_from -> 409 (RuleApprovalConflict), nichts wird abgeloest."""
    from services.product_eligibility import author_tenant_product_rule, reauthor_tenant_product_rule_on_import
    from services.product_eligibility_governance import RuleApprovalConflict, approve_rule

    with session_factory() as s:
        product = _pit_product(s, pid="pit-guard")
        first = author_tenant_product_rule(
            s, product=product, created_by_user_id="autor", jurisdiction="CH", profile_from=3, profile_to=10,
            service_modes=["investment_advice"], now=_T0)
        s.flush()
        approve_rule(s, rule_id=first.id, approver_id="pruefer", tenant_id="main", now=_T1)
        second, _ = reauthor_tenant_product_rule_on_import(
            s, product=product, jurisdiction="CH", created_by_user_id="autor",
            row=dict(suitability_profile_from=7, suitability_profile_to=10),
            explicit_fields={"suitability_profile_from", "suitability_profile_to"}, now=_T2)
        s.commit()
        first_id, second_id = first.id, second.id
        with pytest.raises(RuleApprovalConflict, match="Abloesekette"):
            approve_rule(s, rule_id=second_id, approver_id="pruefer", tenant_id="main",
                         now="2029-12-31T00:00:00Z")
        s.rollback()
        assert s.get(ProductEligibilityRule, first_id).status == "approved"
        assert s.get(ProductEligibilityRule, second_id).status == "draft"


# --- H-212 #958: gemeinsamer Resolver, kein Vollkatalog-Rueckfall, Invalidierung --
def _sealed_envelope(session_factory, *, tenant_id, mandate_id, run_id, actor, suffix):
    from sqlalchemy import text as _text

    now = h._now()
    eid = f"env-{suffix}"
    with session_factory() as s:
        # Entscheide entstehen nur als Entwurf (DB-Regel); die Invalidierung trifft
        # Entwuerfe wie versiegelte Entscheide (status IN SEALED/DRAFT).
        s.execute(_text(
            "INSERT INTO advisory_decision_envelopes (id, tenant_id, mandate_id, schema_version, status, locale, "
            "base_currency, created_at, created_by, optimistic_version, freshness_status) VALUES "
            "(:id, :t, :m, 'ares/advisory-envelope/2', 'DRAFT', 'de-CH', 'CHF', :n, :a, 1, 'UNKNOWN')"),
            {"id": eid, "t": tenant_id, "m": mandate_id, "n": now, "a": actor})
        s.execute(_text(
            "INSERT INTO advisory_dependency_edges (id, tenant_id, envelope_id, dependency_kind, "
            "dependency_object_id, dependency_hash, observed_at, created_by) VALUES "
            "(:id, :t, :e, 'run_holdings', :r, :h, :n, :a)"),
            {"id": f"edge-{suffix}", "t": tenant_id, "e": eid, "r": run_id, "h": "e" * 64, "n": now, "a": actor})
        s.commit()
    return eid


def _freshness(session_factory, envelope_id):
    from sqlalchemy import text as _text

    with session_factory() as s:
        status = s.execute(_text("SELECT freshness_status, stale_reason_code FROM advisory_decision_envelopes "
                                 "WHERE id = :id"), {"id": envelope_id}).first()
        events = s.execute(_text("SELECT source_kind, reason_code FROM advisory_invalidation_events "
                                 "WHERE envelope_id = :id"), {"id": envelope_id}).all()
    return tuple(status), [tuple(e) for e in events]


def _universe_entry(session_factory, *, tenant_id, product_id, entry_id, deleted=False):
    now = h._now()
    with session_factory() as s:
        s.add(ProductUniverseEntry(id=entry_id, tenant_id=tenant_id, jurisdiction="CH", product_id=product_id,
                                   created_by="system", created_at=now, updated_at=now,
                                   deleted_at=now if deleted else None))
        s.commit()


def _expect_universe_block(session_factory, m):
    with pytest.raises(DomainError) as excinfo:
        _gen(session_factory, m["mandate_id"], m["advisor_id"])
    assert excinfo.value.reason_code == "PRODUCT_UNIVERSE_NOT_CONFIGURED"


def test_h212_list_with_only_inactive_products_blocks(session_factory, client):
    m = h._seed_mandate(session_factory, suffix="inakt", tenant_id="tenant-inakt")
    pid = _gen(session_factory, m["mandate_id"], m["advisor_id"])["positions"][0]["product_id"]
    _universe_entry(session_factory, tenant_id="tenant-inakt", product_id=pid, entry_id="ue-inakt")
    with session_factory() as s:
        s.get(Product, pid).is_active = 0
        s.commit()
    _expect_universe_block(session_factory, m)


def test_h212_list_with_only_foreign_private_product_blocks(session_factory, client):
    m = h._seed_mandate(session_factory, suffix="fremd", tenant_id="tenant-fremd")
    now = h._now()
    with session_factory() as s:
        s.add(Tenant(id="tenant-andere", display_name="x", slug="x", hosting_tier="tier2",
                     license_status="active", is_active=1, created_at=now, updated_at=now))
        s.add(Product(id="privat-andere", product_name="Privatfonds Andere (Test)", asset_class="Aktien",
                      product_type="Fonds", currency="CHF", ter_bps=30, is_active=1, tenant_id="tenant-andere",
                      created_at=now, updated_at=now))
        s.commit()
    _universe_entry(session_factory, tenant_id="tenant-fremd", product_id="privat-andere", entry_id="ue-fremd")
    _expect_universe_block(session_factory, m)


def test_h212_guard_leaves_no_run_in_the_session(session_factory, client):
    from models.review import RecommendationRun

    m = h._seed_mandate(session_factory, suffix="flush", tenant_id="tenant-flush")
    _universe_entry(session_factory, tenant_id="tenant-flush", product_id="gibt-es-nicht", entry_id="ue-flush")
    with session_factory() as s:
        mandate = s.query(Mandate).filter(Mandate.id == m["mandate_id"]).first()
        with pytest.raises(DomainError):
            generate_recommendation_run(s, mandate, m["advisor_id"], preferences=None)
        assert not [o for o in s.new if isinstance(o, RecommendationRun)]
        assert s.query(RecommendationRun).filter(RecommendationRun.mandate_id == m["mandate_id"]).count() == 0


def test_h212_manual_position_outside_universe_is_refused_over_http(session_factory, client):
    m = h._seed_mandate(session_factory, suffix="manuell", tenant_id="tenant-manuell")
    first = _gen(session_factory, m["mandate_id"], m["advisor_id"])
    run_id = str(first["run"].id)
    chosen = first["positions"][0]["product_id"]
    other = next(p["product_id"] for p in first["positions"] if p["product_id"] != chosen)
    _universe_entry(session_factory, tenant_id="tenant-manuell", product_id=chosen, entry_id="ue-manuell")
    _as(m["advisor_id"], "advisor", "tenant-manuell")
    body = {"product_id": other, "target_weight_bps": 100, "target_amount_rappen": 100}
    r = client.post(f"/mandates/{m['mandate_id']}/recommendations/{run_id}/positions", json=body)
    assert r.status_code == 409, r.text
    assert r.json()["detail"]["reason_code"] == "PRODUCT_NOT_IN_UNIVERSE"


def test_h212_universe_change_over_http_invalidates_only_this_firms_decisions(session_factory, client):
    m = h._seed_mandate(session_factory, suffix="inv", tenant_id="tenant-inv")
    other = h._seed_mandate(session_factory, suffix="inv2", tenant_id="tenant-inv2")
    first = _gen(session_factory, m["mandate_id"], m["advisor_id"])
    second = _gen(session_factory, other["mandate_id"], other["advisor_id"])
    env = _sealed_envelope(session_factory, tenant_id="tenant-inv", mandate_id=m["mandate_id"],
                           run_id=str(first["run"].id), actor=m["advisor_id"], suffix="a-inv")
    env_other = _sealed_envelope(session_factory, tenant_id="tenant-inv2", mandate_id=other["mandate_id"],
                                 run_id=str(second["run"].id), actor=other["advisor_id"], suffix="b-inv")
    _as("admin-inv", "admin", "tenant-inv")
    created = client.post("/product-universe", json={"jurisdiction": "CH",
                                                     "product_id": first["positions"][0]["product_id"]})
    assert created.status_code == 201, created.text
    status, events = _freshness(session_factory, env)
    assert status == ("STALE", "CCX_INPUT_STALE") and ("product_universe", "CCX_INPUT_STALE") in events
    assert _freshness(session_factory, env_other) == (("UNKNOWN", None), [])  # andere Firma unberuehrt


def test_h212_product_deactivation_over_http_invalidates_decisions_using_it(session_factory, client):
    m = h._seed_mandate(session_factory, suffix="deakt", tenant_id="tenant-deakt")
    first = _gen(session_factory, m["mandate_id"], m["advisor_id"])
    run_id = str(first["run"].id)
    used = first["positions"][0]["product_id"]
    env = _sealed_envelope(session_factory, tenant_id="tenant-deakt", mandate_id=m["mandate_id"],
                           run_id=run_id, actor=m["advisor_id"], suffix="c-deakt")
    with session_factory() as s:  # das Produkt des Laufs der Firma zuordnen (bearbeitbar)
        s.get(Product, used).tenant_id = "tenant-deakt"
        s.commit()
    _as("admin-deakt", "admin", "tenant-deakt")
    r = client.put(f"/products/{used}", json={"is_active": 0})
    assert r.status_code == 200, r.text
    status, events = _freshness(session_factory, env)
    assert status[0] == "STALE" and ("product_universe", "CCX_INPUT_STALE") in events
