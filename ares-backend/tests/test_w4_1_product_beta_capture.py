"""H-322 P1-3: Aktien-Beta mit Quelle und Stichtag erfassen -- im Formular
der Produkt-Stammdaten (App) und im CSV-Import/-Export, mit Validierung.

* H-332: EIN Parser (core.product_beta) fuer Formular und CSV -- nur dezimal
  (``1.30``/``1,30``; eine ganze Zahl ist eine ganze Zahl: ``1`` = 1.00),
  0 bis 5.00; ``130`` (frueheres Hundertstel-Format) und ``5.01`` abgelehnt.
* Formular: sendet den Text ``equity_beta``; Quelle Pflicht mit Beta;
  Quelle/Stichtag nie ohne Beta; Bearbeiten leert.
* CSV: Spalte ``equity_beta`` am Ende der Vorlage, Stichtag ``30.11.2026`` ->
  ISO; ohne Quelle abgelehnt; der Export schreibt dezimal.
"""
from __future__ import annotations

import csv
import io
import sys
from pathlib import Path

TESTS_ROOT = Path(__file__).resolve().parent
BACKEND_ROOT = TESTS_ROOT.parent
for _path in (BACKEND_ROOT, TESTS_ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from main import app  # noqa: E402
import pytest  # noqa: E402

from core.product_beta import EquityBetaFormatError, format_equity_beta, parse_equity_beta  # noqa: E402
from schemas.review import ProductUpdate, normalize_csv_import_formats  # noqa: E402
from test_audit_2026_11_p1_ui import MODULE_PATH, _collect, _run  # noqa: E402
from test_optimizer_shadow_mode import session_factory  # noqa: E402,F401
from test_products_fund_universe import _client_for, _seed_tenants  # noqa: E402


def test_form_has_the_beta_fields():
    module = MODULE_PATH.read_text(encoding="utf-8")
    for element_id in ("pf-equity-beta", "pf-beta-source", "pf-beta-as-of"):
        assert f'id="{element_id}"' in module, element_id


def test_form_collects_beta_with_source_and_date():
    ok = _collect({"pf-equity-beta": "1,25", "pf-beta-source": "Factsheet", "pf-beta-as-of": "2026-11-30"},
                  editing=False)
    assert ok["err"] is None
    assert ok["payload"]["equity_beta"] == "1,25" and "equity_beta_x100" not in ok["payload"]
    assert ok["payload"]["beta_source"] == "Factsheet" and ok["payload"]["beta_as_of"] == "2026-11-30"
    assert "Quelle" in _collect({"pf-equity-beta": "1.10"}, editing=False)["err"]
    assert "nur zusammen" in _collect({"pf-beta-source": "Factsheet"}, editing=False)["err"]
    created = _collect({}, editing=False)
    assert created["err"] is None and "equity_beta_x100" not in created["payload"]
    edited = _collect({}, editing=True)
    assert edited["payload"]["equity_beta_x100"] is None and edited["payload"]["beta_source"] is None
    assert edited["payload"]["beta_as_of"] is None


def test_form_fills_beta_as_decimal():
    out = _run(
        "var values = {'pf-equity-beta': '', 'pf-beta-source': '', 'pf-beta-as-of': ''};"
        "var els = {}; document.getElementById = function(id){ if (!(id in els)) els[id] = {value: ''}; return els[id]; };"
        "adminFillFundMasterData({equity_beta_x100: 130, beta_source: 'Factsheet', beta_as_of: '2026-11-30'});"
        "process.stdout.write(JSON.stringify({b: els['pf-equity-beta'].value, s: els['pf-beta-source'].value,"
        " d: els['pf-beta-as-of'].value}));"
    )
    assert out == {"b": "1.30", "s": "Factsheet", "d": "2026-11-30"}


BETA_CASES = (("1", 100), ("1.00", 100), ("1,3", 130), ("1.30", 130), ("0", 0), ("0.85", 85),
              ("5", 500), ("5.00", 500), ("", None), (None, None),
              # H-342 P2-1: Leerraum am Rand faellt in Formular, API und CSV gleich weg
              (" 1.30", 130), ("1,30\t", 130), ("\u00a01.30 ", 130), ("   ", None))
BETA_REJECTED = ("130", "5.01", "6", "-1", "1.234", "1e0", "abc", "1.", ".9",
                 "1 30", "1. 30", "1 .30")  # Leerraum im Wert bleibt ein Formatfehler


@pytest.mark.parametrize("raw,expected", BETA_CASES)
def test_one_parser_reads_the_beta_as_decimal(raw, expected):
    assert parse_equity_beta(raw) == expected
    row = {"equity_beta": raw, "beta_as_of": "30.11.2026"}
    assert normalize_csv_import_formats(row) == []
    assert row["equity_beta_x100"] == expected and "equity_beta" not in row
    assert ProductUpdate(equity_beta=raw).equity_beta_x100 == expected  # Formular-Weg


@pytest.mark.parametrize("raw", BETA_REJECTED)
def test_one_parser_rejects_ambiguous_or_out_of_range_beta(raw):
    with pytest.raises(EquityBetaFormatError):
        parse_equity_beta(raw)
    row = {"equity_beta": raw}
    (error,) = normalize_csv_import_formats(row)
    assert error.startswith("equity_beta: Aktien-Beta") and f"«{raw}»" in error
    assert "equity_beta_x100" not in row
    with pytest.raises(ValueError):
        ProductUpdate(equity_beta=raw)
    if raw in ("130", "5.01", "6"):
        assert "ausserhalb von 0 bis 5.00" in error


def test_beta_text_and_integer_field_are_never_both_sent():
    with pytest.raises(ValueError):
        ProductUpdate(equity_beta="1.30", equity_beta_x100=130)
    assert ProductUpdate(equity_beta_x100=130).equity_beta_x100 == 130  # API: ganzzahlig x100


def test_beta_export_is_decimal():
    assert [format_equity_beta(v) for v in (None, 0, 5, 100, 130, 500)] == ["", "0.00", "0.05", "1.00", "1.30", "5.00"]


def test_csv_import_and_export_carry_the_beta(session_factory):
    _seed_tenants(session_factory, ["firm-a"])
    header = ["product_name", "product_type", "asset_class", "suitability_profile_from",
              "suitability_profile_to", "isin", "equity_beta", "beta_source", "beta_as_of"]

    def upload(client, rows):
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(header)
        writer.writerows(rows)
        return client.post("/products/import/csv",
                           files={"file": ("b.csv", buffer.getvalue().encode(), "text/csv")}).json()

    try:
        with _client_for(session_factory, user_id="u-a", tenant_id="firm-a") as client:
            result = upload(client, [
                ["Aktien Schweiz Fonds", "Fonds", "Aktien", "1", "10", "CH0012032048", "1.15", "Factsheet",
                 "30.11.2026"],
                ["Ohne Quelle", "Fonds", "Aktien", "1", "10", "CH0038863350", "1.10", "", ""],
                ["Quelle ohne Beta", "Fonds", "Aktien", "1", "10", "CH0012005267", "", "Factsheet", ""],
                ["Beta Eins", "Fonds", "Aktien", "1", "10", "CH0012221716", "1", "Factsheet", ""],
                ["Hundertstel", "Fonds", "Aktien", "1", "10", "CH0244767585", "130", "Factsheet", ""],
            ])
            products = {p["product_name"]: p for p in client.get("/products").json()}
            exported = client.get("/products/export/csv").text
            template = client.get("/products/import/csv/template").text
    finally:
        app.dependency_overrides.clear()
    assert result["created"] == 2 and result["failed"] == 3, result
    assert "beta_source" in result["items"][1]["error"]
    assert "nur zusammen" in result["items"][2]["error"]
    assert products["Beta Eins"]["equity_beta_x100"] == 100  # 1 = 1.00, nie 0.01
    assert result["items"][4]["row"] and "«130» liegt ausserhalb von 0 bis 5.00" in result["items"][4]["error"]
    assert "Hundertstel" not in products
    fund = products["Aktien Schweiz Fonds"]
    assert (fund["equity_beta_x100"], fund["beta_source"], fund["beta_as_of"]) == (115, "Factsheet", "2026-11-30")
    lines = exported.lstrip("\ufeff").splitlines()
    head = next(csv.reader([lines[0]]))
    assert head[-3:] == ["equity_beta", "beta_source", "beta_as_of"]
    rows = [dict(zip(head, r)) for r in csv.reader(lines[1:])]
    (row,) = [r for r in rows if r["product_name"] == "Aktien Schweiz Fonds"]
    assert (row["equity_beta"], row["beta_source"], row["beta_as_of"]) == ("1.15", "Factsheet", "2026-11-30")
    (one,) = [r for r in rows if r["product_name"] == "Beta Eins"]
    assert one["equity_beta"] == "1.00"
    template_lines = template.lstrip("\ufeff").splitlines()
    assert template_lines[0].endswith("equity_beta,beta_source,beta_as_of")
    assert template_lines[1].endswith(",1.05,Factsheet Anbieter,2026-11-30")


def test_beta_change_is_material_with_four_eyes_release():
    """H-342 P2-5: Beta, Quelle und Stichtag sind wesentliche Produktdaten -- eine
    Aenderung loest die Vier-Augen-Freigabe aus (streng; PR-Text entsprechend)."""
    from services.product_eligibility import PRODUCT_DATA_MATERIAL_FIELDS, PRODUCT_DATA_NON_MATERIAL_FIELDS

    for field in ("equity_beta_x100", "beta_source", "beta_as_of"):
        assert field in PRODUCT_DATA_MATERIAL_FIELDS and field not in PRODUCT_DATA_NON_MATERIAL_FIELDS
