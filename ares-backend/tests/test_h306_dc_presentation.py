"""H-306 Audit Depotcheck (Auditor dc), Darstellung: Depot-Check-PDF und App.

Rendert das Depot-Check-PDF direkt aus ``DepotCheckData`` (ohne DB) und prueft
den Kundentext; die Frontend-Proben lesen den echten App-Code. Die
DB-gestuetzten Proben des Auditors liegen in
``docs/audits/reproducers/h306_dc/``.
"""
from __future__ import annotations

from datetime import date
from io import BytesIO

import pytest


def _ctx():
    from services.pdf.base import PDFContext

    return PDFContext(mandate_name="Muster Mandat", advisor_name="Beratung", advisor_org="Beratungshaus",
                      report_date=date(2026, 12, 22), audit_hash="h306")


def _pages(data) -> list[str]:
    from pypdf import PdfReader

    from services.pdf.reportlab_renderer import ReportLabRenderer

    pdf = ReportLabRenderer().render_depotcheck(_ctx(), data)
    return [" ".join((p.extract_text() or "").split()) for p in PdfReader(BytesIO(pdf)).pages]


def _base(**kw):
    from services.pdf.base import DepotCheckData

    values = dict(
        mandate_number="M-H306",
        cost_disclosure={"data_pending": True, "note": "Daten ausstehend."},
        performance={"data_pending": True, "note": "Daten ausstehend."},
    )
    values.update(kw)
    return DepotCheckData(**values)


# AUD-DC-07 -----------------------------------------------------------------
def test_dc07_pdf_prints_holdings_date_and_valuation_date_separately():
    flat = " ".join(_pages(_base(
        snapshot_id="dps-1", snapshot_hash="abcdef0123456789", as_of="2026-12-22",
        holdings_as_of="2019-01-31",
        holdings_age_note="Der Bestand ist per 31.01.2019 erfasst und damit 2059 Bankarbeitstage alt.",
    )))
    assert "Bewertungsstichtag 22.12.2026, Bestandsstichtag 31.01.2019." in flat and "Prüfsumme" not in flat  # pk69c
    assert "Bestandsstichtag 22.12.2026" not in flat
    assert "2059 Bankarbeitstage alt" in flat


def test_dc07_holdings_age_note_follows_the_portfolio_data_policy():
    from services.portfolio_data_release_gate import holdings_age_note, load_policy_state

    policy, error = load_policy_state()
    assert policy is not None, error
    note = holdings_age_note("2019-01-31", "2026-12-22")
    assert note and note.startswith("Der Bestand ist per 31.01.2019 erfasst")
    assert f"höchstens {policy.final_max_business_days} " in note
    assert holdings_age_note("2026-12-22", "2026-12-22") is None  # tagesaktuell: kein Hinweis
    assert holdings_age_note(None, "2026-12-22") is None


# AUD-DC-06 -----------------------------------------------------------------
def test_dc06_pdf_prints_every_warning():
    warnings = [f"Hinweis Nummer {i:02d} zum Depot mit eigenem Wortlaut" for i in range(1, 12)]
    flat = " ".join(_pages(_base(warnings=warnings)))
    missing = [w for w in warnings if w not in flat]
    assert not missing, missing


# AUD-DC-02 -----------------------------------------------------------------
def _depot_b(**kw):
    """Depot B des Audits: 60 % in einer Einzelaktie (Zahlen aus dem gespeicherten Depot-Check)."""
    values = dict(
        snapshot_id="dps-b", snapshot_hash="b" * 64, as_of="2026-12-22", holdings_as_of="2026-12-22",
        depot_value_rappen=200_000_000,
        buckets={
            "equities": {"label": "Aktien", "ist_bps": 7000, "soll_bps": 7468, "drift_bps": -468,
                         "band_min_bps": 6000, "band_max_bps": 7500, "in_band": True, "ist_rappen": 140_000_000},
            "liquidity": {"label": "Liquidität", "ist_bps": 750, "soll_bps": 264, "drift_bps": 486,
                          "band_min_bps": 264, "band_max_bps": 264, "in_band": False, "ist_rappen": 15_000_000},
        },
        concentration_hhi={"country": 6020, "sector": 2215, "currency": 10000, "top_positions": 4038},
        soll_concentration_hhi={"country": 3264, "sector": 1100, "currency": 9418, "top_positions": 2222},
        ist_top_positions=[
            {"product_name": "Familienholding AG Namenaktie", "isin": "CH0000000999", "asset_class": "Aktien",
             "amount_rappen": 120_000_000, "weight_bps": 6000, "ter_bps": 0, "ausserhalb_empfehlung": True},
            {"product_name": "Obligationenfonds CHF", "asset_class": "Obligationen",
             "amount_rappen": 30_000_000, "weight_bps": 1500, "ter_bps": 32},
        ],
        ist_weighted_ter_bps=31, covered_share_bps=4000,
        currency_exposure_bps={"CHF": 10000}, ist_currency_source_bps={"sub_klassen_proxy": 4000},
        depot_warnings=["Liquidität ausserhalb Toleranzband: 7.5% (Band: 2.6%-2.6%)"],
        warnings=["Liquidität ausserhalb Toleranzband: 7.5% (Band: 2.6%-2.6%)",
                  "Transaktionskosten sind eine Ex-ante-Schätzung."],
        ist_stress_note="Historische Simulation: nicht verfügbar (Freigabe ausstehend)",
    )
    values.update(kw)
    return _base(**values)


def test_dc02_pdf_examines_todays_depot_before_the_proposal():
    pages = _pages(_depot_b())
    flat = " ".join(pages)
    assert "Prüfung des heutigen Depots und Vorschlag" in pages[0]
    ist = flat.index("Ihr heutiges Depot"), flat.index("Befund"), flat.index("VORSCHLAG Hauptanlageklassen")
    assert list(ist) == sorted(ist), ist  # heutiges Depot -> Befund -> Vorschlag
    first = next(p for p in pages if "Ihr heutiges Depot Bewertung" in p)
    assert "CHF 2'000'000" in first and "70.0 %" in first and "74.7 %" in first and "-4.7 Pp" in first
    assert "0.31 % (belegt für 40.0 % des Depots)" in first
    klumpen = next(p for p in pages if "Klumpenrisiken im heutigen Depot" in p)
    assert "TOP-POSITIONEN 4038 Erhöhte Konzentration" in klumpen
    assert "Familienholding AG Namenaktie" in klumpen and "60.0 %" in klumpen and "nicht belegt" in klumpen
    # H-318b P2-5: die Waehrungen stehen bei der Zusammensetzung des Depots
    # (Teil «Ihr heutiges Depot»), nicht mehr als Rest hinter der Positionstabelle.
    waehrungen = next(p for p in pages if "WÄHRUNGEN IM HEUTIGEN DEPOT" in p)
    assert "Produktdaten für 40.0 % des Depots" in waehrungen
    assert "WÄHRUNGEN IM HEUTIGEN DEPOT" not in klumpen or klumpen == waehrungen
    assert "Historische Simulation: nicht verfügbar (Freigabe ausstehend)" in flat
    befund = next(p for p in pages if "Befund Abweichungen des heutigen Depots" in p)
    assert "Liquidität ausserhalb Toleranzband: 7.5%" in befund
    assert "ANNAHMEN UND DATENQUALITÄT - Transaktionskosten sind eine Ex-ante-Schätzung." in befund


def test_dc02_ist_stress_table_only_with_scenarios():
    scen = [{"label": "Finanzkrise", "period": "2008-2009", "cumulative_return_bps": -1831,
             "max_drawdown_bps": 2400, "recovery_text": "28 Monate"}]
    flat = " ".join(_pages(_depot_b(ist_stress_scenarios=scen, ist_stress_note=None)))
    assert "gewichtet mit den Anteilen des heutigen Depots" in flat and "-18.3" in flat


def test_dc02_derived_ist_is_never_printed_as_todays_depot():
    flat = " ".join(_pages(_depot_b(ist_unavailable=True)))
    assert "IST nicht verfügbar" in flat
    assert "Anteil heute" not in flat and "TOP-POSITIONEN 4038" not in flat


def test_dc02_without_holdings_stays_the_marked_target_analysis():
    flat = " ".join(_pages(_base(without_holdings=True)))
    assert "Analyse des empfohlenen Zielportfolios" in flat and "Ihr heutiges Depot" not in flat


# AUD-DC-13 -----------------------------------------------------------------
def test_dc13_external_table_shows_original_amount_and_rate():
    ext = [{"label": "Kontokorrent USD", "isin": "", "asset_class": "Liquidität", "currency": "USD",
            "valuation_date": "2026-12-22", "amount_rappen": 1_760_000, "weight_bps": 85,
            "status": "ok", "status_text": "bewertet", "original_amount_minor": 2_000_000,
            "fx_rate_x1e8": 88_000_000}]
    flat = " ".join(_pages(_depot_b(external_holdings=ext)))
    assert "Kontokorrent USD - Liquidität 22.12.2026 USD 20'000 0.8800 CHF 17'600 bewertet" in flat
    assert "belegten Kurs per Bewertungsstichtag 22.12.2026 umgerechnet (Kurs = CHF je Einheit)" in flat


def test_dc13_snapshot_and_depot_check_carry_the_original_amount():
    from services.depot_check import _snapshot_external_items
    from services.depot_snapshot import _external_snapshot_position

    item = {"id": "ext-w-1", "label": "Kontokorrent USD", "isin": None, "asset_class": "Liquidität",
            "bucket": "liquidity", "currency": "USD", "valuation_date": "2026-12-22",
            "market_value_rappen": 2_000_000, "amount_base_rappen": 1_760_000}
    position = _external_snapshot_position(item, "CHF")
    assert position["original_amount_minor"] == 2_000_000
    (back,) = _snapshot_external_items({"positions": [position]})
    assert back["market_value_rappen"] == 2_000_000 and back["amount_base_rappen"] == 1_760_000


# AUD-DC-14 -----------------------------------------------------------------
def _ext(label, amount, ccy="CHF"):
    return {"label": label, "isin": "", "asset_class": "Aktien", "currency": ccy, "valuation_date": "2026-12-22",
            "amount_rappen": amount, "weight_bps": 1, "status": "ok" if amount is not None else "missing_value",
            "status_text": "bewertet" if amount is not None else "nicht bewertbar", "original_amount_minor": amount}


def test_dc14_external_titles_ordered_by_value_never_by_text_id():
    ext = [_ext("Titel Eins", 100_00), _ext("Titel Zehn", 900_00), _ext("Titel Zwei", 500_00),
           _ext("Titel ohne Wert", None)]
    flat = " ".join(_pages(_depot_b(external_holdings=ext, ist_top_positions=[])))
    shown = sorted((flat.index(e["label"] + " - Aktien"), e["label"]) for e in ext)
    assert [lbl for _, lbl in shown] == ["Titel Zehn", "Titel Zwei", "Titel Eins", "Titel ohne Wert"]


def test_dc14_one_rappen_is_not_printed_as_zero():
    from services.pdf.components.depotcheck_soll import format_amount_text

    assert format_amount_text(1, "CHF") == "CHF 0.01"
    assert format_amount_text(150_000_00, "CHF") == "CHF 150'000"
    flat = " ".join(_pages(_depot_b(depot_value_rappen=1, external_holdings=[_ext("Rappenposten", 1)])))
    assert "DEPOTWERT CHF 0.01" in flat and "CHF 0.01 bewertet" in flat


def test_dc14_spacing_before_tables_and_right_aligned_headers():
    from reportlab.platypus import Paragraph, Spacer

    from services.pdf.components.depotcheck_soll import make_ist_position_table
    from services.pdf.documents.depotcheck import build_depotcheck_flowables

    flow = build_depotcheck_flowables(_ctx(), _depot_b(external_holdings=[_ext("Titel A", 100_00)]))
    intro = next(i for i, f in enumerate(flow)
                 if isinstance(f, Paragraph) and "Gehaltene Titel, die nicht in der Empfehlung" in f.text)
    assert isinstance(flow[intro + 1], Spacer)
    header = make_ist_position_table([], "CHF")._cellStyles[0]  # noqa: SLF001 - Kopfzeile
    assert [cell.alignment for cell in header[2:]] == ["RIGHT", "RIGHT", "RIGHT"]


# AUD-DC-03 -----------------------------------------------------------------
def test_dc03_pdf_names_the_basis_of_the_target_amounts():
    subs = [{"asset_class": "equities", "sub_asset_class": "Aktien Schweiz", "weight_bps": 3361,
             "amount_rappen": 69_006_000, "products": 1},
            {"asset_class": "bonds", "sub_asset_class": "Obligationen CHF", "weight_bps": 6639,
             "amount_rappen": 136_307_896, "products": 1}]
    pages = _pages(_depot_b(total_advisory_wealth_rappen=270_000_000, sub_allocations=subs))
    sub = next(p for p in pages if "VORSCHLAG Subanlageklassen" in p)
    assert "Basis der Zielbeträge: investierbares Vermögen CHF 2'053'139 (Zielquote × Basis = Zielbetrag)" in sub
    first = next(p for p in pages if "Ihr heutiges Depot Bewertung" in p)
    assert "DEPOTWERT CHF 2'000'000" in first and "Beratungsvermögen CHF 2'700'000" in first


def test_dc03_app_labels_the_depot_value_not_as_advisory_wealth():
    js = (_front() / "ares-main-12.js").read_text(encoding="utf-8")
    body = js[js.index("async function openDepotCheck("):js.index("function dcRender(")]
    assert "'Depotwert IST: '" in body and "Beratungsvermögen" not in body


def _front():
    from pathlib import Path

    return Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend"


# App (Classic) -- dcRender im Node-Lauf mit dem echten Monolith-Code --------
def _js_function(src: str, name: str) -> str:
    start = src.index("function " + name + "(")
    i = src.index("{", start)
    depth, j = 1, i + 1
    while depth:
        depth += {"{": 1, "}": -1}.get(src[j], 0)
        j += 1
    return src[start:j]


def _render_app(data: dict) -> dict:
    import json
    import re
    import shutil
    import subprocess

    from tests.monolith_source import read_monolith_bundle, rounding_module_source

    if shutil.which("node") is None:
        pytest.skip("node nicht verfuegbar")
    src = read_monolith_bundle()
    names = ["fmtNumber", "fmtPct", "fmtSignedPct", "dcFmtPct", "dcRender", "dcRenderBucketDrift",
             "dcRenderExposureList", "dcRenderTopPositions", "dcRenderLiquidity"]
    if "function dcHhiLevel(" in src:
        names.append("dcHhiLevel")
    consts = re.findall(r"^var DC_NO_IST = .*$", src, flags=re.M)
    script = (
        rounding_module_source()
        + "var els={};var document={getElementById:function(id){return els[id]||(els[id]={innerHTML:'',textContent:''});}};"
        "var DC_BUCKET_COLORS={},DC_GENERIC_COLORS=['#000'];function escapeHtml(s){return String(s);}"
        "function formatRappen(r){return 'CHF '+(r/100);}function dcFmtCHF(r){return formatRappen(r);}"
        "function dcRenderStressReplays(){}function dcRenderWarnings(){}\n"
        + "\n".join(consts) + "\n"
        + "\n".join(_js_function(src, n) for n in names)
        + f"\nvar d={json.dumps(data)};dcRender(d,null);process.stdout.write(JSON.stringify(els));"
    )
    res = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", timeout=20)
    assert res.returncode == 0, res.stderr
    return {k: str(v.get("innerHTML") or "") + str(v.get("textContent") or "") for k, v in json.loads(res.stdout).items()}


def _app_data(**kw):
    data = {
        "buckets": {"equities": {"label": "Aktien", "ist_bps": 7468, "soll_bps": 7468, "drift_bps": 0,
                                 "band_min_bps": 6000, "band_max_bps": 7500, "in_band": True}},
        "country_exposure_bps": {"CH": 5179}, "sector_exposure_bps": {"Financials": 1292},
        "currency_exposure_bps": {"CHF": 9700}, "concentration_hhi": {"country": 3264, "sector": 1100,
                                                                     "currency": 9418, "top_positions": 710},
        "fund_characteristics": {"weighted_ter_bps": 26, "covered_share_bps": 5923},
        "top_positions": [{"product_name": "Fonds", "asset_class": "Aktien", "amount_rappen": 100, "weight_bps": 7468,
                           "ter_bps": 10}],
        "liquidity_profile": {"daily_bps": 10000}, "warnings": [],
    }
    data.update(kw)
    return data


# AUD-DC-08 -----------------------------------------------------------------
def test_dc08_app_never_shows_ist_derived_from_targets():
    out = _render_app(_app_data(ist_basiert_auf_soll=True))
    assert "Kein bzw. unvollständiger Bestand erfasst – IST nicht verfügbar" in out["dc-bucket-drift"]
    assert "74.7" not in out["dc-bucket-drift"].split("</th></tr></thead>")[1].split("</td>")[1]  # IST-Spalte leer
    assert "CH" not in out["dc-country-list"] and out["dc-country-hhi"] == "HHI —"
    assert out["dc-sector-hhi"] == "HHI —" and out["dc-fc-hhi"] == "—"
    assert "Fonds" not in out["dc-top-positions"] and out["dc-fc-ter"] == "—"
    partial = _render_app(_app_data(ist_teilweise_abgeleitet=True))
    assert "IST nicht verfügbar" in partial["dc-bucket-drift"]
    real = _render_app(_app_data())  # Gegenprobe: echter Bestand zeigt IST
    assert "IST nicht verfügbar" not in real["dc-bucket-drift"] and "Fonds" in real["dc-top-positions"]


# AUD-DC-11 -----------------------------------------------------------------
def test_dc11_app_shows_ter_coverage():
    import re

    out = _render_app(_app_data())  # TER 0.26 % fuer 59.23 % des Depots belegt
    assert re.fullmatch(r"0\.26\s?% \(für 59\.2\s?% des Depots belegt\)", out["dc-fc-ter"]), out["dc-fc-ter"]
    full = _render_app(_app_data(fund_characteristics={"weighted_ter_bps": 26, "covered_share_bps": 10000}))
    assert re.fullmatch(r"0\.26\s?%", full["dc-fc-ter"]), full["dc-fc-ter"]


# AUD-DC-12 -----------------------------------------------------------------
def test_dc12_one_concentration_scale_in_pdf_app_and_warnings():
    import json
    import shutil
    import subprocess

    from services import depot_check
    from services.pdf.components.depotcheck_soll import HHI_ELEVATED_ABOVE, _hhi_level
    from tests.monolith_source import read_monolith_bundle

    if shutil.which("node") is None:
        pytest.skip("node nicht verfuegbar")
    values = [1, 1499, 1500, 2500, 2501, 3264, 5001, 10000]
    src = read_monolith_bundle()
    res = subprocess.run(["node", "-"], input=_js_function(src, "dcHhiLevel")
                         + f"\nprocess.stdout.write(JSON.stringify({json.dumps(values)}.map(dcHhiLevel)));",
                         capture_output=True, text=True, encoding="utf-8", timeout=10)
    assert res.returncode == 0, res.stderr
    app = [v.replace(" · ", "").lower() for v in json.loads(res.stdout)]
    pdf = [_hhi_level(v)[0].lower() for v in values]
    assert app == pdf, list(zip(values, app, pdf))
    # Hinweis genau ab der Stufe «Erhöhte Konzentration».
    assert depot_check._HHI_COUNTRY_WARNING_THRESHOLD == HHI_ELEVATED_ABOVE
    assert depot_check._HHI_SECTOR_WARNING_THRESHOLD == HHI_ELEVATED_ABOVE
    assert _hhi_level(HHI_ELEVATED_ABOVE)[0] == "Mittlere Konzentration"
    assert _hhi_level(HHI_ELEVATED_ABOVE + 1)[0] == "Erhöhte Konzentration"


def test_dc12_customer_texts_without_third_party_mark_and_one_spelling():
    import inspect

    from services import advisory_report, depot_check
    from services.pdf.documents import advisory_report as ar_pdf
    from tests.monolith_source import read_monolith_bundle

    bundle = read_monolith_bundle()  # ares.html samt ausgelagerten Teilen
    assert "GICS" not in bundle
    assert "Sektor-Exposure</" in bundle
    # Kundentexte des Beratungsberichts (Kommentare im Code bleiben).
    assert "nicht-GICS-Anlagen" not in inspect.getsource(ar_pdf._build_branchen_flowables)
    assert "über GICS-Sektoren" not in inspect.getsource(advisory_report)
    src = inspect.getsource(depot_check)
    assert "außerhalb" not in src and "Hohe Länder-Konzentration" not in src
    assert "Erhöhte Länder-Konzentration" in src and "Erhöhte Sektor-Konzentration" in src


# AUD-DC-04 -----------------------------------------------------------------
def test_dc04_every_hhi_in_a_warning_is_the_ist_hhi_printed_in_the_pdf():
    import re

    hint = ("Erhöhte Länder-Konzentration (Herfindahl-Index 6020; über 2500 dominiert ein einzelnes Land)")
    data = _depot_b(depot_warnings=[hint], warnings=[hint])
    pages = _pages(data)
    befund = next(p for p in pages if "Befund Abweichungen des heutigen Depots" in p)
    klumpen = next(p for p in pages if "Klumpenrisiken im heutigen Depot" in p)
    cited = re.findall(r"Herfindahl-Index (\d+)", befund)
    assert cited == ["6020"], cited
    # Steht unter «Im heutigen Depot» und als IST-Wert auf der Klumpenseite.
    assert befund.index("IM HEUTIGEN DEPOT") < befund.index(hint)
    ist_heatmap = klumpen[:klumpen.index("GRÖSSTE POSITIONEN IM DEPOT")]
    assert all(v in ist_heatmap for v in cited) and "Erhöhte Konzentration" in ist_heatmap
    # Der SOLL-HHI (3264) steht nur im Vorschlag, nie als IST.
    assert "3264" not in klumpen
