"""H-318b (Pruefer B2): Depotcheck -- Erstanlage, Veraltungsgrund, Bandstatus,
Ueberleitung, Klumpenhinweise ohne Depot, gespeicherte Analyse nach
Bestandsaenderung, Darstellung (Summen, Bezeichnungen, Reihenfolge).

Orakel: eigene Rechnung im Test (Rappen, ganze Zahlen), nie aus dem
Produktcode abgeleitet. Handfall des Pruefers: Reserve CHF 54'202.87, gehalten
CHF 54'203.50; Depot CHF 1'000'000 mit Aktien CHF 750'049.99 bei Band 75 %.
"""
from __future__ import annotations

import re
import sys
from io import BytesIO
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from tests.test_h306_dc_rechnung import (  # noqa: E402,F401
    EXT_A,
    HOLD_A,
    _fixed_import_clock,
    _foundation,
    _seed,
    _snapshot_and_analysis,
    session_factory,
)

APP_JS = REPO_ROOT / "ares-desktop" / "frontend" / "ares-main-12.js"
REACT_COST = REPO_ROOT / "ares-desktop" / "frontend" / "reporting" / "src" / "pages" / "Kostenausweis.tsx"


def _pdf_text(flowables) -> str:
    from pypdf import PdfReader
    from reportlab.platypus import SimpleDocTemplate

    from services.pdf.styles import MARGIN_BOTTOM, MARGIN_LEFT, MARGIN_RIGHT, MARGIN_TOP, PAGE_SIZE

    buf = BytesIO()
    SimpleDocTemplate(buf, pagesize=PAGE_SIZE, topMargin=MARGIN_TOP, bottomMargin=MARGIN_BOTTOM,
                      leftMargin=MARGIN_LEFT, rightMargin=MARGIN_RIGHT).build(list(flowables))
    return " ".join((p.extract_text() or "") for p in PdfReader(BytesIO(buf.getvalue())).pages)


def _no_depot(s, m):
    from models.wealth import WealthPosition

    for wp in s.query(WealthPosition).filter(WealthPosition.client_id == m.client_id,
                                             WealthPosition.position_type == "Depot").all():
        wp.current_value_rappen = 0
    s.commit()


# ------------------------------------------------------------------ P0
def test_p0_initial_investment_depot_check_uses_the_cost_disclosure_basis(session_factory):
    """Erstanlage ohne Depot: Depotcheck (API/PDF) und Kostenausweis haben
    EINE Umschlagsbasis und dieselben Kosten (Orakel: Summe der Zielbetraege)."""
    import json

    from models.review import RecommendationPosition
    from services.cost_disclosure import build_cost_disclosure, freeze_cost_disclosure_for_run
    from services.depot_check import _select_latest_run, compute_depot_check, valued_turnover_basis

    with session_factory() as s:
        m, _adv = _foundation(s)
        _no_depot(s, m)
        dc = compute_depot_check(s, m)
        run = _select_latest_run(s, m)
        targets = sum(int(p.target_amount_rappen or 0) for p in
                      s.query(RecommendationPosition).filter(RecommendationPosition.run_id == run.id).all())
        pdf_costs = build_cost_disclosure(s, m, turnover_basis=dc["umschlagsbasis"])  # Depotcheck-PDF
        api_costs = build_cost_disclosure(s, m)  # Kostenausweis (Standardbasis)
        valued = valued_turnover_basis(s, m, run)
        frozen = json.loads(freeze_cost_disclosure_for_run(s, m, run))["payload"]
    assert dc["umschlagsbasis"]["status"] == "erstumsetzung"
    assert valued["status"] == "erstumsetzung" == frozen["transaction_cost_basis"]["status"]
    for payload in (pdf_costs, api_costs, frozen):
        item = next(i for i in payload["cost_items"] if i["key"] == "initial_transaction_costs")
        assert item["basis_rappen"] == targets
        assert item["amount_rappen"] == round(targets * item["rate_bps"] / 10000) > 0
    assert pdf_costs["totals"] == api_costs["totals"] == frozen["totals"]
    assert pdf_costs["totals"]["one_time_rappen"] > 0


def _not_disclosable_payload():
    return {
        "currency": "CHF", "data_pending": False, "advisory_wealth_rappen": 200_000_000,
        "invested_amount_rappen": 180_000_000,
        "transaction_cost_basis": {"status": "nicht_ausweisbar", "grund": "teilbewertet"},
        "cost_items": [{"key": "default_advisory_fee_bps", "label": "Beratungsgebühr", "frequency": "jährlich",
                        "rate_bps": 80, "amount_rappen": 1_600_000, "basis_rappen": 200_000_000,
                        "basis_label": "Beratungsvermögen"}],
        "totals": {"one_time_rappen": 0, "one_time_bps": 0, "annual_rappen": 1_600_000, "annual_bps": 80,
                   "first_year_rappen": 1_600_000, "first_year_bps": 80},
        "warnings": [],
    }


def test_p0_not_disclosable_transaction_costs_are_never_chf_zero_in_any_pdf():
    from services.pdf.components.depotcheck_soll import make_cost_table
    from services.pdf.components.kostenausweis import build_kostenausweis_flowables
    from services.pdf.documents.advisory_report import make_advisory_styles

    payload = _not_disclosable_payload()
    for text in (_pdf_text([make_cost_table(payload, "CHF")]),
                 _pdf_text(build_kostenausweis_flowables(payload, make_advisory_styles()))):
        # Zeilenumbrueche der Zellen ignorieren (Textextraktion trennt Woerter).
        flat = re.sub(r"\s+", "", text)
        assert "TransaktionskostenUmsetzungeinmalignichtausweisbarnichtausweisbar" in flat, flat
        assert "TotaleinmaligeKostenohneTransaktionskosten(nichtausweisbar)" in flat \
            or "TotaleinmaligohneTransaktionskosten(nichtausweisbar)" in flat, flat
        assert "ohneTransaktionskosten(nichtausweisbar)" in flat.split("Gesamtkosten", 1)[1], flat
        # nie eine stille Null fuer die nicht ausweisbare Kostenart
        assert not re.search(r"TransaktionskostenUmsetzungeinmalig0\.00", flat), flat


def test_p2_7_cost_totals_name_their_reference_amount():
    """B2-P2-7: die Total-Prozente beziehen sich auf das ganze Beratungsvermoegen
    (inkl. Reserve ausserhalb der Strategie) -- die Bezugsgroesse steht bei jedem Total."""
    from services.pdf.components.depotcheck_soll import make_cost_table

    flat = re.sub(r"\s+", "", _pdf_text([make_cost_table(_not_disclosable_payload(), "CHF")]))
    totals = flat.split("Totaleinmalig", 1)[1]
    # Orakel: 200'000'000 Rappen = CHF 2'000'000; je Totalzeile einmal benannt
    assert totals.count("in%desBeratungsvermögensCHF2'000'000") == 3, totals


def test_p0_app_and_reporting_use_the_same_texts_as_the_backend():
    from core.customer_terms import NOT_DISCLOSABLE_TEXT, TOTAL_WITHOUT_TRANSACTION_TEXT, TURNOVER_NOT_VALUED_TEXT

    app = APP_JS.read_text(encoding="utf-8")
    react = REACT_COST.read_text(encoding="utf-8")
    for text in (NOT_DISCLOSABLE_TEXT, TOTAL_WITHOUT_TRANSACTION_TEXT, TURNOVER_NOT_VALUED_TEXT):
        assert text in app and text in react, text
    assert "status==='nicht_ausweisbar'" in app
    assert "status === 'nicht_ausweisbar'" in react


# ------------------------------------------------------------------ P1-1 / P1-2
def test_p1_1_fx_staleness_names_the_currency_in_every_channel(session_factory, monkeypatch):
    import services.allocation_input_staleness as ais
    from core.fx_freshness import StaleAllocationReason
    from services.depot_check import compute_depot_check, stale_inputs_cause_text

    def _fx_reason(*_a, **_k):
        reason = StaleAllocationReason("Wechselkurs USD seit der Berechnung geändert")
        reason.kind, reason.currencies = "fx_rate", ("USD",)
        return reason

    monkeypatch.setattr(ais, "allocation_inputs_stale_reason", _fx_reason)
    with session_factory() as s:
        m, _adv = _foundation(s)
        dc = compute_depot_check(s, m)
    assert dc["target_allocation_stale"] is True
    cause = dc.get("target_allocation_inputs_stale_cause") or {}
    assert cause.get("kind") == "fx_rate" and "Wechselkurs USD" in str(cause.get("text"))
    joined = " ".join(dc["warnings"])
    assert "Wechselkurs USD" in joined, joined
    assert "Vermögen, Cashflows oder Ziele" not in joined, joined
    assert "Wechselkurs USD" in stale_inputs_cause_text(dc)


def test_p1_2_policy_not_current_is_stale_in_the_depot_check_and_blocked_in_the_gate():
    from types import SimpleNamespace

    from services.allocation_input_staleness import POLICY_NOT_CURRENT_KIND, policy_not_current

    ta = SimpleNamespace(context_artifacts_required=1)
    assert policy_not_current(ta, None) is True
    assert policy_not_current(ta, SimpleNamespace(is_current=0)) is True
    assert policy_not_current(ta, SimpleNamespace(is_current=1)) is False
    assert policy_not_current(SimpleNamespace(context_artifacts_required=0), None) is False
    assert POLICY_NOT_CURRENT_KIND == "policy_not_current"


# ------------------------------------------------------------------ P1 Bandstatus (ex P2-1)
@pytest.mark.parametrize("current,expected", [
    (75_004_999, False),  # 750'049.99 von 1'000'000.00 = 75.004999 % > 75 %
    (75_000_000, True),   # exakt an der Grenze
    (74_999_999, True),
    (59_999_999, False),  # 59.999999 % < 60 % (unten)
    (59_995_000, False),  # 59.995 % -- gerundet waeren es 60.00 %
    (60_000_000, True),
])
def test_band_status_is_decided_on_the_unrounded_amount(current, expected):
    from core.band_rule import in_band_amount

    total = 100_000_000
    # Orakel: Grenze x Total gegen Betrag x 10'000 (ganze Zahlen, ohne Rundung)
    oracle = 6000 * total <= current * 10_000 <= 7500 * total
    assert oracle is expected
    assert in_band_amount(current, total, 6000, 7500) is expected


def test_band_status_in_the_depot_check_uses_the_unrounded_amount(monkeypatch):
    import services.depot_check as dc_mod

    src = Path(dc_mod.__file__).read_text(encoding="utf-8")
    assert "in_band_amount(" in src and "in_band_measured(" not in src


def test_point_band_hand_case_reserve_in_chf():
    from core.band_rule import in_band_amount

    reserve = 5_420_287  # CHF 54'202.87, Punktband 2.6 % (min == max)
    total = 177_359_750
    # Quote gerundet 3.1 % gegen Band 2.6 % -- entscheidend ist der Betrag (± CHF 1.00)
    assert in_band_amount(5_420_350, total, 264, 264, reserve_rappen=reserve) is True   # +0.63
    assert in_band_amount(5_420_388, total, 264, 264, reserve_rappen=reserve) is False  # +1.01
    assert in_band_amount(5_420_187, total, 264, 264, reserve_rappen=reserve) is True   # -1.00


def test_without_target_allocation_the_band_is_none_not_zero():
    src = (BACKEND_ROOT / "services" / "depot_check.py").read_text(encoding="utf-8")
    assert re.search(r"band_min_bps = None\s+band_max_bps = None", src)


# ------------------------------------------------------------------ P2-2 Summen
def test_ist_table_sums_exactly_to_100_percent_and_the_depot_value():
    from services.depot_check import ist_bucket_display

    # Handfall des Pruefers: 75.4 + 18.2 + 3.4 + 0.0 + 3.1 = 100.1 % einzeln gerundet
    buckets = {
        "equities": {"ist_rappen": 133_680_000, "soll_bps": 7480},
        "bonds": {"ist_rappen": 32_259_400, "soll_bps": 1070},
        "real_estate": {"ist_rappen": 6_000_000, "soll_bps": 890},
        "alternatives": {"ist_rappen": 0, "soll_bps": 300},
        "liquidity": {"ist_rappen": 5_420_350, "soll_bps": 260},
    }
    total = sum(b["ist_rappen"] for b in buckets.values())
    shown = ist_bucket_display(buckets, total)
    rows = shown["zeilen"]
    assert sum(r["anteil_zehntel"] for r in rows.values()) == 1000
    assert sum(r["wert_einheiten"] for r in rows.values()) == shown["total"]["wert_einheiten"]
    # Orakel ganze Franken kaufmaennisch: 1'773'598.? -> Summe der Zeilen = Total
    assert shown["total"]["wert_einheiten"] == (total + 50) // 100
    assert shown["total"]["anteil_text"] == "100.0 %"
    # Abweichung = angezeigter Anteil - Ziel (keine zweite Rundung)
    liq = rows["liquidity"]
    assert liq["abweichung_text"].endswith(" Pp")
    ist_shown = float(liq["anteil_text"].replace(" %", ""))
    assert liq["abweichung_text"] == f"{ist_shown - 2.6:+.1f} Pp"


# ------------------------------------------------------------------ P1-3 Ueberleitung
def test_reconciliation_separates_titles_counted_zero_from_valuation(session_factory):
    from services.depot_check import compute_depot_check, wealth_basis_breakdown

    hold = {k: v for k, v in list(HOLD_A.items())[:4]}  # sechs Empfehlungstitel ohne Bestand
    with session_factory() as s:
        m, _adv = _seed(s, hold, EXT_A[:3])
        dc = compute_depot_check(s, m)
        lines = wealth_basis_breakdown(s, m, dc)
    joined = " ".join(lines)
    assert "ohne erfassten Bestand (mit 0 gezählt" in joined, joined
    assert "nicht durch erfasste Titel belegt" in joined, joined
    assert not re.search(r"− Bewertungsdifferenz CHF [\d']+ \(Stück × Kurs × FX heute\)$", joined)


# ------------------------------------------------------------------ P1-4 Klumpen ohne Depot
def test_concentration_warnings_without_depot_name_the_recommendation(session_factory):
    from services.depot_check import compute_depot_check

    with session_factory() as s:
        m, _adv = _foundation(s)
        _no_depot(s, m)
        dc = compute_depot_check(s, m)
    assert dc.get("ist_basiert_auf_soll") is True
    text = " ".join(dc["warnings"])
    assert "des Depots" not in text, text
    figures = [w for w in dc["warnings"] if "Konzentration" in w or "Top-3" in w or "Illiquid" in w]
    assert figures, dc["warnings"]  # Voraussetzung: der Fall loest Kennzahl-Hinweise aus
    for warning in figures:
        assert "Empfehlung" in warning and "kein Depotbestand erfasst" in warning, warning


# ------------------------------------------------------------------ P1-5 gespeicherte Analyse
def test_stored_analysis_after_holdings_change_carries_a_dated_note(session_factory):
    from datetime import date

    from routers.allocation import put_external_holdings  # noqa: F401 - Bestand aendern
    from services.depot_check_snapshot import holdings_changed_note, holdings_changed_since_analysis
    from tests.test_h306_dc_rechnung import _put_external

    with session_factory() as s:
        m, adv = _seed(s, HOLD_A, EXT_A[:3])
        _snap, ana = _snapshot_and_analysis(s, m, adv)
        from services.depot_check_snapshot import load_depot_check_analysis

        analysis = load_depot_check_analysis(s, m, ana["analysis_snapshot_id"])
        today = date.today()
        assert holdings_changed_since_analysis(s, m, analysis, as_of=today) is False
        _put_external(s, m, adv, EXT_A[:4])  # vierter Titel nach dem Speichern
        assert holdings_changed_since_analysis(s, m, analysis, as_of=today) is True
        note = holdings_changed_note(analysis)
    assert re.match(r"Stand der Analyse vom \d\d\.\d\d\.\d{4}; der Bestand hat sich seither geändert", note), note


# ------------------------------------------------------------------ P1-6 / P1-7 App
def test_app_shows_the_point_band_note_and_no_false_empty_positions_text():
    app = APP_JS.read_text(encoding="utf-8")
    assert "data.band_hinweise" in app
    assert "'Nicht beurteilbar: ' + noIst" in app
    assert "dcRenderTopPositions(d.top_positions || [], noIst, (d.ist_anzeige || {}).positionen || {})" in app


# ------------------------------------------------------------------ P2-3 gleiche Grösse, gleicher Wert
def test_position_percent_equals_its_sub_class_percent():
    from services.pdf.components.depotcheck_soll import position_pct_texts

    positions = [
        {"asset_class": "equities", "sub_asset_class": "Aktien Schweiz", "weight_bps": 3365},
        {"asset_class": "equities", "sub_asset_class": "Aktien Global", "weight_bps": 2990},
        {"asset_class": "equities", "sub_asset_class": "Aktien Europa", "weight_bps": 750},
        {"asset_class": "equities", "sub_asset_class": "Aktien Schwellenländer", "weight_bps": 375},
        {"asset_class": "bonds", "sub_asset_class": "Obligationen CHF IG", "weight_bps": 650},
        {"asset_class": "bonds", "sub_asset_class": "Obligationen Global Hedged", "weight_bps": 420},
        {"asset_class": "real_estate", "sub_asset_class": "Immobilien Schweiz", "weight_bps": 710},
        {"asset_class": "real_estate", "sub_asset_class": "Immobilien Global", "weight_bps": 180},
        {"asset_class": "alternatives", "sub_asset_class": "Gold / Rohstoffe", "weight_bps": 300},
        {"asset_class": "liquidity", "sub_asset_class": "Geldmarktfonds", "weight_bps": 260},
    ]
    from core.presentation_rounding import allocation_pct_texts, sub_allocation_pct_texts

    by_class: dict[str, dict[str, int]] = {}
    for p in positions:
        by_class.setdefault(p["asset_class"], {})[p["sub_asset_class"]] = p["weight_bps"]
    cls = allocation_pct_texts({c: sum(v.values()) for c, v in by_class.items()})
    subs = {c: sub_allocation_pct_texts(cls[c], v, sum(v.values())) for c, v in by_class.items()}
    shown = position_pct_texts(positions)
    for p, text in zip(positions, shown):
        assert text == subs[p["asset_class"]][p["sub_asset_class"]], (p, text)


def test_exposure_bar_labels_are_never_truncated():
    from services.pdf.components.depotcheck_soll import make_exposure_bars

    label = "Obligationen Staaten und Unternehmen weltweit"
    drawing = make_exposure_bars({label: 3000, "Aktien": 7000})
    texts = [getattr(c, "text", "") for c in drawing.contents]
    assert not any(t.endswith("...") for t in texts), texts
    assert " ".join(t for t in texts if t and "%" not in t).count("Unternehmen") == 1


# ------------------------------------------------------------------ P2-4 Reihenfolge
def test_titles_counted_zero_follow_the_recommendation_order():
    from types import SimpleNamespace as NS

    from services.depot_check import _recommendation_titles_counted_zero

    # Produkt-IDs absichtlich gegenlaeufig zur Empfehlung (frueher: ID-Reihenfolge)
    pairs = [(NS(id="r1", target_amount_rappen=100, current_amount_rappen=0), NS(id="p-a", product_name="Klein")),
             (NS(id="r2", target_amount_rappen=900, current_amount_rappen=0), NS(id="p-z", product_name="Gross")),
             (NS(id="r3", target_amount_rappen=500, current_amount_rappen=0), NS(id="p-m", product_name="Mittel"))]
    expected = ["Gross", "Mittel", "Klein"]  # Zielbetrag absteigend
    assert _recommendation_titles_counted_zero(pairs, {}, snapshot=True) == expected
    assert _recommendation_titles_counted_zero(list(reversed(pairs)), {}, snapshot=False) == expected


# ------------------------------------------------------------------ P2-6 Satz und Betrag
def test_rounded_rate_is_explained_when_it_does_not_match_the_amount():
    from core.customer_terms import cost_rate_rounding_note

    # Handfall: CHF 4'841 auf CHF 2'053'139 = 0.2358 %; 0.24 % ergaebe CHF 4'928.
    item = {"rate_bps": 24, "amount_rappen": 484_100, "basis_rappen": 205_313_900}
    assert round(24 * 205_313_900 / 10000) != 484_100  # Orakel: Satz passt nicht
    assert cost_rate_rounding_note(item) == "Satz gerundet, exakt 0.2358 %"
    assert cost_rate_rounding_note({**item, "amount_rappen": 492_753}) is None


# ------------------------------------------------------------------ P2-8 Bezeichnungen
def test_uniform_terms_in_pdf_and_app():
    from services.pdf.components.depotcheck_soll import dc_bucket_label

    assert dc_bucket_label("alternatives") == "Alternative Anlagen"
    app = APP_JS.read_text(encoding="utf-8")
    seg = app.split("function dcRenderBucketDrift", 1)[1].split("\nfunction ", 1)[0]
    assert "Bucket" not in seg.replace("dcRenderBucketDrift", ""), "Fachjargon «Bucket» in der App"
    from tests.monolith_source import read_monolith_bundle

    assert "Asset-Klassen-Drift (IST vs SOLL)" not in read_monolith_bundle()


# ------------------------------------------------------------------ P2-5 Layout
def _pages(flowables) -> int:
    from pypdf import PdfReader
    from reportlab.platypus import SimpleDocTemplate

    from services.pdf.styles import MARGIN_BOTTOM, MARGIN_LEFT, MARGIN_RIGHT, MARGIN_TOP, PAGE_SIZE

    buf = BytesIO()
    SimpleDocTemplate(buf, pagesize=PAGE_SIZE, topMargin=MARGIN_TOP, bottomMargin=MARGIN_BOTTOM,
                      leftMargin=MARGIN_LEFT, rightMargin=MARGIN_RIGHT).build(list(flowables))
    return len(PdfReader(BytesIO(buf.getvalue())).pages)


def _frame_height() -> float:
    from services.pdf.styles import MARGIN_BOTTOM, MARGIN_TOP, PAGE_SIZE

    return PAGE_SIZE[1] - MARGIN_TOP - MARGIN_BOTTOM - 12  # Frame-Innenabstand 6 pt oben/unten


def _page(body_height: float, parts: int = 1) -> list:
    from reportlab.platypus import PageBreak, Paragraph, Spacer

    from services.pdf.documents.depotcheck import _BodyStart
    from services.pdf.styles import make_paragraph_styles

    para = Paragraph("Basis der Zielbeträge: investierbares Vermögen CHF 2'053'139.", make_paragraph_styles()["body"])
    return [_BodyStart(), *[Spacer(1, body_height / parts) for _ in range(parts)], para, PageBreak()]


def test_small_overflow_stays_on_the_page_large_content_flows():
    from services.pdf.documents.depotcheck import _fit_page_bodies

    h = _frame_height()
    # Orakel: ohne Einheit steht der Absatz allein auf einer zweiten Seite.
    assert _pages(_page(h - 2)) == 2
    assert _pages(_fit_page_bodies(_page(h - 2))) == 1
    # Viel zu grosser Inhalt wird nicht winzig gedrueckt, er fliesst normal.
    assert _pages(_fit_page_bodies(_page(h * 1.5, parts=3))) == 2


def test_core_ist_table_is_kept_together_with_its_title():
    src = (BACKEND_ROOT / "services" / "pdf" / "documents" / "depotcheck.py").read_text(encoding="utf-8")
    part = src.split("def _append_ist_part", 1)[1].split("\ndef ", 1)[0]
    assert "_FitOrFlow([KeepTogether(core)])" in part
    assert part.index("KeepTogether(core)") < part.index("wealth_basis_breakdown_lines:")


def test_ist_positions_show_the_same_value_as_their_asset_class():
    from services.depot_check import ist_bucket_display, ist_position_display

    # Handfall: Geldmarktfonds allein in Liquiditaet (CHF 54'203.50); Aktien aus zwei Titeln.
    buckets = {"equities": {"ist_rappen": 133_680_000, "soll_bps": 7500},
               "bonds": {"ist_rappen": 32_259_400, "soll_bps": 1500},
               "real_estate": {"ist_rappen": 6_000_000, "soll_bps": 740},
               "liquidity": {"ist_rappen": 5_420_350, "soll_bps": 260}}
    total = sum(b["ist_rappen"] for b in buckets.values())
    shown = ist_bucket_display(buckets, total)
    records = [
        {"position_id": "a1", "amount_rappen": 74_070_000, "b": "equities"},
        {"position_id": "a2", "amount_rappen": 59_610_000, "b": "equities"},
        {"position_id": "o1", "amount_rappen": 32_259_400, "b": "bonds"},
        {"position_id": "i1", "amount_rappen": 6_000_000, "b": "real_estate"},
        {"position_id": "g1", "amount_rappen": 5_420_350, "b": "liquidity"},
    ]
    pos = ist_position_display(shown, records, lambda r: r["b"])
    assert pos["g1"]["anteil_text"] == shown["zeilen"]["liquidity"]["anteil_text"]
    assert pos["g1"]["wert_einheiten"] == shown["zeilen"]["liquidity"]["wert_einheiten"]
    eq = shown["zeilen"]["equities"]
    assert pos["a1"]["wert_einheiten"] + pos["a2"]["wert_einheiten"] == eq["wert_einheiten"]
    tenths = [int(pos[k]["anteil_text"].replace(" %", "").replace(".", "")) for k in ("a1", "a2")]
    assert sum(tenths) == eq["anteil_zehntel"]


def test_unit_block_that_does_not_fit_moves_whole_to_the_next_page():
    from reportlab.platypus import KeepTogether, Paragraph, Spacer

    from services.pdf.documents.depotcheck import _FitOrFlow
    from services.pdf.styles import make_paragraph_styles

    h = _frame_height()
    block = KeepTogether([Paragraph("Anlageklassen heute", make_paragraph_styles()["body"]), Spacer(1, h * 0.5)])
    # Erste Seite zu 70 % belegt: der Block (50 %) passt nicht, auch verkleinert nicht.
    assert _pages([Spacer(1, h * 0.7), _FitOrFlow([block])]) == 2
