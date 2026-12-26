"""H-322 P1-3: Aktien-Beta mit Quelle und Stichtag erfassen -- im Formular
der Produkt-Stammdaten (App) und im CSV-Import/-Export, mit Validierung.

* Formular: Beta als Dezimalzahl (0 bis 5.00, zwei Nachkommastellen) -> x100;
  Quelle Pflicht mit Beta; Quelle/Stichtag nie ohne Beta; Bearbeiten leert.
* CSV: Spalten am Ende der Vorlage; ``1.30``/``1,30``/``130`` -> 130,
  Stichtag ``30.11.2026`` -> ISO; ohne Quelle abgelehnt; Export gibt sie aus.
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
from schemas.review import normalize_csv_import_formats  # noqa: E402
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
    assert ok["payload"]["equity_beta_x100"] == 125
    assert ok["payload"]["beta_source"] == "Factsheet" and ok["payload"]["beta_as_of"] == "2026-11-30"
    assert "Quelle" in _collect({"pf-equity-beta": "1.10"}, editing=False)["err"]
    for bad in ("5.01", "-1", "1.234", "abc"):
        assert "Aktien-Beta" in _collect({"pf-equity-beta": bad, "pf-beta-source": "x"}, editing=False)["err"], bad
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


def test_csv_formats_beta_and_date():
    for raw, expected in (("1.30", 130), ("1,3", 130), ("130", "130"), ("0.85", 85)):
        row = {"equity_beta_x100": raw, "beta_as_of": "30.11.2026"}
        assert normalize_csv_import_formats(row) == []
        assert row["equity_beta_x100"] == expected and row["beta_as_of"] == "2026-11-30"
    row = {"equity_beta_x100": "1.234"}
    (error,) = normalize_csv_import_formats(row)
    assert "equity_beta_x100" in error and "equity_beta_x100" not in row


def test_csv_import_and_export_carry_the_beta(session_factory):
    _seed_tenants(session_factory, ["firm-a"])
    header = ["product_name", "product_type", "asset_class", "suitability_profile_from",
              "suitability_profile_to", "isin", "equity_beta_x100", "beta_source", "beta_as_of"]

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
            ])
            products = {p["product_name"]: p for p in client.get("/products").json()}
            exported = client.get("/products/export/csv").text
            template = client.get("/products/import/csv/template").text
    finally:
        app.dependency_overrides.clear()
    assert result["created"] == 1 and result["failed"] == 2, result
    assert "beta_source" in result["items"][1]["error"]
    assert "nur zusammen" in result["items"][2]["error"]
    fund = products["Aktien Schweiz Fonds"]
    assert (fund["equity_beta_x100"], fund["beta_source"], fund["beta_as_of"]) == (115, "Factsheet", "2026-11-30")
    lines = exported.lstrip("\ufeff").splitlines()
    head = next(csv.reader([lines[0]]))
    assert head[-3:] == ["equity_beta_x100", "beta_source", "beta_as_of"]
    rows = [dict(zip(head, r)) for r in csv.reader(lines[1:])]
    (row,) = [r for r in rows if r["product_name"] == "Aktien Schweiz Fonds"]
    assert (row["equity_beta_x100"], row["beta_source"], row["beta_as_of"]) == ("115", "Factsheet", "2026-11-30")
    assert template.lstrip("\ufeff").splitlines()[0].endswith("equity_beta_x100,beta_source,beta_as_of")
