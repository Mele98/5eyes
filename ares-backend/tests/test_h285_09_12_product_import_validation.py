"""H285-09/12: Produkt-Import prueft jede Zeile vollstaendig und meldet deutsch je Zeile/Feld.

Befunde:
- H285-09: eine Zeile mit Waehrung «Franken» brach den ganzen Import mit einer
  allgemeinen 422 ab (0 Produkte, keine Zeile, kein Feld); «chf» wurde klein gespeichert.
- H285-12: freier Baustein-Text angenommen, unbekannte Spalten still verworfen,
  doppelte ISIN ueberschrieb still, Schweizer Datum und Prozentwert abgelehnt,
  Meldungen teils englisch, Vorlage mit Baustein «Global», kein Probelauf.
Alle Namen sind TESTWERTE.
"""
from __future__ import annotations

import csv
import io
import sys
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_ROOT / "tests"))

import test_products_fund_universe as fu  # noqa: E402
from main import app  # noqa: E402
from models.review import Product  # noqa: E402
from schemas.review import ISO_4217_CODES, ProductCreate, ProductUpdate, normalize_csv_import_formats  # noqa: E402

session_factory = fu.session_factory  # fixture re-export
FIRM = "firm-h285"
HEADER = ["product_name", "product_type", "asset_class", "sub_asset_class", "currency", "isin", "symbol", "ter_bps",
          "ter_source", "ter_as_of", "suitability_profile_from", "suitability_profile_to"]
# ISIN mit gueltiger Pruefziffer und nicht vergebenem Praefix ZZ (keinem Wertpapier zugeordnet).
ISINS = ("ZZ000H285018", "ZZ000H285026", "ZZ000H285034")


def _row(n: int, **overrides) -> dict:
    row = dict(product_name=f"Testfonds {n}", product_type="Fonds", asset_class="Aktien",
               sub_asset_class="Aktien Schweiz", currency="CHF", isin=ISINS[n - 1], symbol=f"TF{n}", ter_bps="20",
               ter_source="Factsheet (Test)", ter_as_of="2026-10-31", suitability_profile_from="1",
               suitability_profile_to="10")
    row.update(overrides)
    return row


def _csv(rows: list[dict], header=None, delimiter=";") -> bytes:
    header = header or HEADER
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, header, delimiter=delimiter, lineterminator="\n", extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow(row)
    return buffer.getvalue().encode("utf-8")


def _post(session_factory, content: bytes, query: str = ""):
    fu._seed_tenants(session_factory, [FIRM])
    try:
        with fu._client_for(session_factory, user_id="u-h285", tenant_id=FIRM) as client:
            return client.post("/products/import/csv" + query, files={"file": ("fonds.csv", content, "text/csv")})
    finally:
        app.dependency_overrides.clear()


def _stored(session_factory) -> dict[str, Product]:
    with session_factory() as s:
        rows = s.query(Product).filter(Product.tenant_id == FIRM).all()
        for row in rows:
            s.expunge(row)
        return {row.product_name: row for row in rows}


def _valid_isins():
    from schemas.review import normalize_isin

    for isin in ISINS:
        assert normalize_isin(isin) == isin


# --- H285-09 ------------------------------------------------------------------

def test_invalid_currency_fails_only_its_row_and_names_row_and_field(session_factory):
    _valid_isins()
    resp = _post(session_factory, _csv([_row(1), _row(2, currency="Franken"), _row(3)]))
    assert resp.status_code == 201, resp.text  # vorher: 422 fuer die ganze Datei
    body = resp.json()
    assert (body["processed"], body["created"], body["failed"], body["written"]) == (3, 2, 1, True), body
    failed = [item for item in body["items"] if item["status"] == "failed"]
    assert [item["row"] for item in failed] == [2]
    assert failed[0]["product_name"] == "Testfonds 2"
    assert failed[0]["error"].startswith("currency: «Franken» ist kein gültiger Währungscode"), failed[0]["error"]
    assert "ISO 4217" in failed[0]["error"] and "CHF" in failed[0]["error"]
    assert sorted(_stored(session_factory)) == ["Testfonds 1", "Testfonds 3"]


def test_currency_is_stored_in_upper_case_and_unknown_codes_are_rejected(session_factory):
    resp = _post(session_factory, _csv([_row(1, currency="chf"), _row(2, currency=" eur "), _row(3, currency="XYZ")]))
    body = resp.json()
    assert (body["created"], body["failed"]) == (2, 1), body
    stored = _stored(session_factory)
    assert stored["Testfonds 1"].currency == "CHF" and stored["Testfonds 2"].currency == "EUR"
    assert "«XYZ» ist kein gültiger Währungscode" in body["items"][2]["error"]


def test_currency_rule_also_holds_for_single_create_and_update():
    base = dict(product_name="X", product_type="Fonds", asset_class="Aktien", suitability_profile_from=1,
                suitability_profile_to=10)
    assert ProductCreate(**base, currency="usd").currency == "USD"
    assert ProductCreate(**base).currency == "CHF"
    assert ProductUpdate(currency="gbp").currency == "GBP" and ProductUpdate().currency is None
    for model, kwargs in ((ProductCreate, {**base, "currency": "Franken"}), (ProductUpdate, {"currency": "ABC"})):
        with pytest.raises(ValueError, match="kein gültiger Währungscode"):
            model(**kwargs)
    assert {"CHF", "EUR", "USD", "GBP", "JPY", "SEK", "NOK", "DKK", "CAD", "AUD", "SGD", "HKD"} <= ISO_4217_CODES
    assert all(len(code) == 3 and code.isupper() for code in ISO_4217_CODES)


def test_dry_run_validates_everything_and_writes_nothing(session_factory):
    content = _csv([_row(1), _row(2, currency="Franken"), _row(3)])
    resp = _post(session_factory, content, "?dry_run=true")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["dry_run"] is True and body["written"] is False
    assert (body["processed"], body["created"], body["failed"]) == (3, 2, 1), body
    assert all(item["product_id"] is None for item in body["items"])
    assert _stored(session_factory) == {}
    with session_factory() as s:
        from models.product_eligibility import ProductEligibilityRule

        assert s.query(ProductEligibilityRule).count() == 0  # auch keine Eignungsentwuerfe
    # derselbe Inhalt ohne Probelauf importiert genau die gemeldeten Zeilen
    assert _post(session_factory, content).json()["created"] == 2
    assert sorted(_stored(session_factory)) == ["Testfonds 1", "Testfonds 3"]


def test_all_or_nothing_imports_nothing_if_any_row_fails(session_factory):
    content = _csv([_row(1), _row(2, currency="Franken"), _row(3)])
    resp = _post(session_factory, content, "?all_or_nothing=true")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["all_or_nothing"] is True and body["written"] is False and body["failed"] == 1, body
    assert _stored(session_factory) == {}
    clean = _post(session_factory, _csv([_row(1), _row(3)]), "?all_or_nothing=true")
    assert clean.status_code == 201 and clean.json()["written"] is True and clean.json()["created"] == 2
    assert sorted(_stored(session_factory)) == ["Testfonds 1", "Testfonds 3"]


# --- H285-12 ------------------------------------------------------------------

def test_free_text_sub_asset_class_is_rejected_with_the_allowed_values(session_factory):
    resp = _post(session_factory, _csv([_row(1, sub_asset_class="Schweizer Aktien"), _row(2)]))
    body = resp.json()
    assert (body["created"], body["failed"]) == (1, 1), body
    error = body["items"][0]["error"]
    assert error.startswith("sub_asset_class: «Schweizer Aktien» ist kein Anlagebaustein der Anlageklasse Aktien. Erlaubt: ")
    for allowed in ("Aktien Schweiz", "Aktien Global", "Aktien Europa"):
        assert allowed in error
    assert "Obligationen CHF IG" not in error  # nur die Bausteine der genannten Anlageklasse


def test_sub_asset_class_is_stored_in_its_canonical_spelling(session_factory):
    resp = _post(session_factory, _csv([
        _row(1, sub_asset_class="aktien schweiz"),
        _row(2, sub_asset_class="Aktien Schwellenländer"),
        _row(3, asset_class="Liquidität", sub_asset_class="Geldmarktfonds"),
    ]))
    assert resp.json()["created"] == 3, resp.text
    stored = _stored(session_factory)
    assert stored["Testfonds 1"].sub_asset_class == "Aktien Schweiz"
    assert stored["Testfonds 2"].sub_asset_class == "Aktien Schwellenlaender"  # Schluessel der Strategiebausteine
    assert stored["Testfonds 3"].sub_asset_class == "Geldmarktfonds"


def test_unknown_column_rejects_the_file_and_names_the_column(session_factory):
    header = [name if name != "ter_bps" else "TER" for name in HEADER] + ["tenant_id"]
    rows = [dict(_row(1), TER="20", tenant_id="firm-fremd")]
    resp = _post(session_factory, _csv(rows, header=header))
    assert resp.status_code == 422, resp.text
    detail = resp.json()["detail"]
    assert detail.startswith("Die CSV-Datei enthält unbekannte Spalten: «TER» (gemeint ist vermutlich «ter_bps»), «tenant_id»")
    assert "Es wurde nichts importiert." in detail and "product_name, provider" in detail
    assert _stored(session_factory) == {}


def test_duplicate_isin_within_the_file_fails_every_affected_row(session_factory):
    resp = _post(session_factory, _csv([_row(1), _row(2, isin=ISINS[0]), _row(3)]))
    body = resp.json()
    assert (body["created"], body["failed"]) == (1, 2), body  # vorher: Zeile 2 ueberschrieb Zeile 1 still
    for index in (0, 1):
        assert body["items"][index]["status"] == "failed"
        assert f"ISIN {ISINS[0]} kommt in der Datei mehrfach vor (Zeilen 1, 2)" in body["items"][index]["error"]
    assert sorted(_stored(session_factory)) == ["Testfonds 3"]


def test_existing_isin_is_an_explicit_update_with_count(session_factory):
    assert _post(session_factory, _csv([_row(1), _row(2)])).json()["created"] == 2
    resp = _post(session_factory, _csv([_row(1, ter_bps="35"), _row(3)]))
    body = resp.json()
    assert (body["created"], body["updated"], body["failed"]) == (1, 1, 0), body
    assert [item["status"] for item in body["items"]] == ["updated", "created"]
    assert _stored(session_factory)["Testfonds 1"].ter_bps == 35


def test_swiss_date_and_percent_formats_are_accepted(session_factory):
    resp = _post(session_factory, _csv([
        _row(1, ter_as_of="31.10.2026", ter_bps="0.20%"),
        _row(2, ter_as_of="1.9.2026", ter_bps="0,35 %"),
        _row(3, ter_as_of="2026-10-31", ter_bps="20"),
    ]))
    assert resp.json()["created"] == 3, resp.text
    stored = _stored(session_factory)
    assert (stored["Testfonds 1"].ter_as_of, stored["Testfonds 1"].ter_bps) == ("2026-10-31", 20)
    assert (stored["Testfonds 2"].ter_as_of, stored["Testfonds 2"].ter_bps) == ("2026-09-01", 35)
    assert (stored["Testfonds 3"].ter_as_of, stored["Testfonds 3"].ter_bps) == ("2026-10-31", 20)


def test_unreadable_values_get_german_messages_without_english(session_factory):
    resp = _post(session_factory, _csv([
        _row(1, ter_bps="20,5"),
        _row(2, ter_as_of="31.02.2026"),
        _row(3, suitability_profile_from="abc", asset_class="Aktie"),
    ]))
    body = resp.json()
    assert body["failed"] == 3, body
    errors = [item["error"] for item in body["items"]]
    assert "ter_bps: «20,5» ist nicht lesbar. Erwartet werden ganze Basispunkte (20 = 0.20 %)" in errors[0]
    assert "ter_as_of: «31.02.2026» ist kein gültiges Datum (TT.MM.JJJJ oder JJJJ-MM-TT)" in errors[1]
    assert "suitability_profile_from: muss eine ganze Zahl sein" in errors[2]
    assert "asset_class: ungültiger Wert; erlaubt: 'Aktien', 'Obligationen'" in errors[2]
    for error in errors:
        for english in ("Input should", "Value error", "valid integer", "Field required", "unable to parse"):
            assert english not in error, error


def test_csv_format_helper_leaves_other_fields_alone():
    row = {"ter_as_of": "31.10.2026", "nav_as_of": None, "ter_bps": "0.205%", "retrocession_bps": "0%",
           "suitability_max_position_bps": "25%", "product_name": "31.10.2026", "esg_score_x10": "0.20%"}
    errors = normalize_csv_import_formats(row)
    assert row == {"ter_as_of": "2026-10-31", "nav_as_of": None, "retrocession_bps": 0,
                   "suitability_max_position_bps": 2500, "product_name": "31.10.2026", "esg_score_x10": "0.20%"}
    assert len(errors) == 1 and errors[0].startswith("ter_bps: «0.205%» ist nicht lesbar")


def test_template_uses_canonical_building_blocks_and_imports_cleanly(session_factory):
    fu._seed_tenants(session_factory, [FIRM])
    try:
        with fu._client_for(session_factory, user_id="u-h285", tenant_id=FIRM) as client:
            template = client.get("/products/import/csv/template")
            assert template.status_code == 200
            text = template.text
            dry = client.post("/products/import/csv?dry_run=true",
                              files={"file": ("vorlage.csv", text.encode("utf-8"), "text/csv")})
    finally:
        app.dependency_overrides.clear()
    rows = list(csv.DictReader(io.StringIO(text)))
    assert [row["sub_asset_class"] for row in rows] == ["Aktien Global", "Private Equity"]
    for ascii_form in ("Bestaetigung", "Ruecknahmen"):
        assert ascii_form not in text
    assert "Bestätigung Anbieter" in text and "Rücknahmen je Quartal begrenzbar" in text
    assert dry.status_code == 200, dry.text
    assert (dry.json()["created"], dry.json()["failed"]) == (2, 0), dry.json()
