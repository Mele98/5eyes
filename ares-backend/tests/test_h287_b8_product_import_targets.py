"""Codex H-287 (17.12.2026), B8 und #1072 x #1073: Produktimport.

B8: verschiedene Kennungen konnten denselben Katalogdatensatz zweimal treffen
(Zeile 1 mit ISIN + Symbol, Zeile 2 nur mit demselben Symbol): die zweite Zeile
ueberschrieb die erste still. Jetzt bestimmt der Import das Ziel jeder Zeile,
bevor er schreibt, lehnt alle kollidierenden Zeilen ab und schreibt jede Zeile
in einem eigenen Savepoint.

#1072 x #1073: eine wesentliche Stammdatenaenderung an einem bestehenden
Produkt bleibt auch im Teilimport nicht ohne nachtraegliche Vier-Augen-Freigabe.
Codex H-291 3.1: und sie wirkt nicht vorher -- die alte Freigabe ist ab der
Aenderung ausgesetzt (tests/test_h291_product_data_reapproval.py: alle Kanaele).
Alle Namen und Kennungen sind TESTWERTE.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from sqlalchemy.exc import IntegrityError

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_ROOT / "tests"))

import test_h285_09_12_product_import_validation as base  # noqa: E402
import test_products_fund_universe as fu  # noqa: E402
from main import app  # noqa: E402
from models.product_eligibility import ProductEligibilityRule  # noqa: E402
from routers import review  # noqa: E402
from services import auth  # noqa: E402

session_factory = fu.session_factory  # fixture re-export
_row, _csv, _post, _stored, ISINS, FIRM = base._row, base._csv, base._post, base._stored, base.ISINS, base.FIRM


def _failed(body):
    return {item["row"]: item["error"] for item in body["items"] if item["status"] == "failed"}


@pytest.mark.parametrize("symbol_only_first", [False, True])
def test_isin_plus_symbol_and_symbol_only_do_not_write_one_product_twice(session_factory, symbol_only_first):
    full = _row(1)  # ISIN + Symbol TF1
    alias = _row(2, isin="", symbol="TF1", product_name="Testfonds Alias", ter_bps="99")
    rows = [alias, full, _row(3)] if symbol_only_first else [full, alias, _row(3)]
    body = _post(session_factory, _csv(rows)).json()
    assert (body["created"], body["updated"], body["failed"], body["written"]) == (1, 0, 2, True), body
    failed = _failed(body)
    assert sorted(failed) == [1, 2]
    for message in failed.values():
        assert message.startswith("Die Zeilen 1, 2 treffen dasselbe Produkt (Symbol: TF1)."), message
        assert "keine dieser Zeilen wurde übernommen" in message
    assert sorted(_stored(session_factory)) == ["Testfonds 3"]


def test_two_identifiers_of_one_existing_record_fail_both_rows(session_factory):
    assert _post(session_factory, _csv([_row(1)])).json()["created"] == 1
    by_isin = _row(1, symbol="", ter_bps="35")
    by_symbol = _row(2, isin="", symbol="TF1", product_name="Testfonds 1", ter_bps="50")
    body = _post(session_factory, _csv([by_isin, by_symbol, _row(3)])).json()
    assert (body["created"], body["updated"], body["failed"]) == (1, 0, 2), body
    for message in _failed(body).values():
        assert message.startswith("Die Zeilen 1, 2 treffen denselben bestehenden Katalogeintrag."), message
    stored = _stored(session_factory)
    assert stored["Testfonds 1"].ter_bps == 20  # weder 35 noch 50
    assert sorted(stored) == ["Testfonds 1", "Testfonds 3"]


def test_shared_symbol_with_distinct_isins_stays_two_products(session_factory):
    body = _post(session_factory, _csv([_row(1, symbol="SAME"), _row(2, symbol="SAME")])).json()
    assert (body["created"], body["failed"]) == (2, 0), body
    assert sorted(_stored(session_factory)) == ["Testfonds 1", "Testfonds 2"]


def test_collision_respects_dry_run_and_all_or_nothing(session_factory):
    content = _csv([_row(1), _row(2, isin="", symbol="TF1"), _row(3)])
    dry = _post(session_factory, content, "?dry_run=true").json()
    assert (dry["failed"], dry["written"]) == (2, False) and sorted(_failed(dry)) == [1, 2]
    strict = _post(session_factory, content, "?all_or_nothing=true").json()
    assert (strict["failed"], strict["written"]) == (2, False)
    assert _stored(session_factory) == {}


def test_collision_rule_is_order_independent_and_names_every_row():
    payloads = {
        1: ({"isin": "ZZ1", "symbol": "S", "product_name": "A"}, None),
        2: ({"isin": None, "symbol": "S", "product_name": "B"}, None),
        3: ({"isin": None, "symbol": None, "internal_product_id": "I-1", "product_name": "C"}, "p-9"),
        4: ({"isin": None, "symbol": None, "internal_product_id": None, "product_name": "C"}, "p-9"),
        5: ({"isin": "ZZ5", "symbol": "T", "product_name": "E"}, None),
        6: ({"isin": "ZZ6", "symbol": "T", "product_name": "F"}, None),
    }
    forward = review._import_target_collisions(payloads)
    backward = review._import_target_collisions(dict(reversed(list(payloads.items()))))
    assert sorted(forward) == sorted(backward) == [1, 2, 3, 4]
    assert "Zeilen 3, 4" in forward[3] and "Zeilen 3, 4" in forward[4]


def test_database_error_fails_only_its_row(session_factory, monkeypatch):
    """Savepoint je Zeile: ein Datenbankfehler in Zeile 2 verwirft deren
    bereits geschriebenes Produkt, Zeile 1 und 3 bleiben."""
    from services import product_eligibility

    real = product_eligibility.author_tenant_product_rule

    def failing(db, *, product, **kwargs):
        if product.product_name == "Testfonds 2":
            raise IntegrityError("INSERT", {}, Exception("UNIQUE constraint failed: products.isin"))
        return real(db, product=product, **kwargs)

    monkeypatch.setattr(product_eligibility, "author_tenant_product_rule", failing)
    resp = _post(session_factory, _csv([_row(1), _row(2), _row(3)]))
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert (body["created"], body["failed"], body["written"]) == (2, 1, True), body
    assert _failed(body) == {2: "Die Zeile widerspricht einem bereits vorhandenen Produkt (Kennung schon vergeben); "
                                "sie wurde nicht übernommen."}
    assert sorted(_stored(session_factory)) == ["Testfonds 1", "Testfonds 3"]
    with session_factory() as s:
        assert s.query(ProductEligibilityRule).count() == 2


def _import_as(session_factory, role, content):
    fu._seed_tenants(session_factory, [FIRM])
    try:
        with fu._client_for(session_factory, user_id=f"u-{role}", tenant_id=FIRM, role=role) as client:
            return client.post("/products/import/csv", files={"file": ("fonds.csv", content, "text/csv")})
    finally:
        app.dependency_overrides.clear()


def _rules(session_factory):
    with session_factory() as s:
        return [(r.id, r.status, r.supersedes_id, r.created_by) for r in s.query(ProductEligibilityRule)
                .order_by(ProductEligibilityRule.created_at, ProductEligibilityRule.id).all()]


def _decisions(session_factory):
    from models.review import Product
    from services.product_eligibility import evaluate_product_eligibility

    with session_factory() as s:
        return {
            product.product_name: evaluate_product_eligibility(
                s, product=product, service_mode="investment_advice", score_bucket=5, aggregated_weight_bps=0,
                source_sub_allocations=[], jurisdiction="CH", tenant_id=FIRM,
            ).reason_codes
            for product in s.query(Product).filter(Product.tenant_id == FIRM).all()
        }


@pytest.mark.parametrize("role", ["admin", "portfolio_management"])
def test_material_change_in_a_partial_import_needs_a_new_four_eyes_approval(session_factory, role):
    if role == "portfolio_management" and not hasattr(auth, "require_product_data_manager"):
        pytest.skip("Portfolio Management importiert erst mit H285-11 (#1073); dort und am Integrationsstand aktiv")
    assert _import_as(session_factory, "admin", _csv([_row(1), _row(2)])).json()["created"] == 2
    with session_factory() as s:  # beide Regeln gelten als freigegeben (Vier-Augen bereits erfolgt)
        for rule in s.query(ProductEligibilityRule).all():
            rule.status = "approved"
            rule.rule_set.status = "approved"  # H-291 3.1: damit die Regel auch wirkt (Kontrolle Zeile 2)
        s.commit()
    approved = {rule_id for rule_id, *_ in _rules(session_factory)}
    # Teilimport: Zeile 1 aendert die Kosten (wesentlich), Zeile 2 nur den Stichtag des Belegs,
    # Zeile 3 ist fehlerhaft und haelt die anderen nicht auf.
    resp = _import_as(session_factory, role, _csv([
        _row(1, ter_bps="35"), _row(2, ter_as_of="2026-11-30"), _row(3, currency="Franken")]))
    body = resp.json()
    assert (body["updated"], body["failed"], body["written"]) == (2, 1, True), body
    note = body["items"][0]["eligibility_note"]
    assert note == ("Wesentliche Produktdaten geändert (ter_bps): Das Produkt ist bis zur erneuten "
                    "Vier-Augen-Freigabe für Empfehlung, Finalisierung, PDF, Signatur und Handoff gesperrt "
                    "(Entwurf offen)."), note
    assert body["items"][1]["eligibility_note"] is None
    rules = _rules(session_factory)
    drafts = [rule for rule in rules if rule[1] == "draft"]
    assert len(drafts) == 1 and drafts[0][2] in approved and drafts[0][3] == f"u-{role}"
    assert sorted(rule[1] for rule in rules) == ["approved", "approved", "draft"]
    # Codex H-291 3.1: die alte Freigabe gilt NICHT fuer die neuen Daten. Zeile 1
    # (wesentlich) ist gesperrt, Zeile 2 (nur Stichtag) unveraendert wirksam.
    assert _decisions(session_factory) == {
        "Testfonds 1": ["NO_GOVERNED_RULE", "PRODUCT_DATA_REAPPROVAL_REQUIRED"], "Testfonds 2": []}
    # derselbe Import noch einmal: der offene Entwurf genuegt, kein zweiter
    again = _import_as(session_factory, role, _csv([_row(1, ter_bps="35")])).json()
    assert again["updated"] == 1 and len(_rules(session_factory)) == 3


def test_material_field_list_is_closed_over_the_master_data():
    from models.review import Product

    product = Product(ter_bps=20, currency="CHF", product_name="A", ter_as_of="2026-10-31", is_hedged=0)
    explicit = {"ter_bps", "currency", "product_name", "ter_as_of", "is_hedged", "asset_class"}
    columns = {"ter_bps": 20, "currency": "EUR", "product_name": "B", "ter_as_of": "2026-11-30", "is_hedged": 1,
               "asset_class": None}
    assert review._import_material_changes(product, columns, explicit) == ["currency", "is_hedged"]
    assert review._import_material_changes(product, columns, explicit - {"currency"}) == ["is_hedged"]
