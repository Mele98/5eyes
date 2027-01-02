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


# ------------------------------------------------------------------ Koordinator: Zeilen = Total
def _initial_investment_cost_payload():
    """Erstanlage des Pruefers (b2_initial, Seite «Kosten und Gebühren»): exakte
    Rappen wie berechnet; Beratungsvermoegen CHF 2'700'000, MWST 8.1 %."""
    def item(key, label, freq, rate, amount, basis):
        return {"key": key, "label": label, "frequency": freq, "rate_bps": rate, "amount_rappen": amount,
                "basis_rappen": basis, "basis_label": "Basis", "included_in_total": True,
                "category": "Kosten", "source": "Test", "is_estimate": False}
    return {
        "currency": "CHF", "data_pending": False, "advisory_wealth_rappen": 270_000_000,
        "invested_amount_rappen": 205_411_396,
        "transaction_cost_basis": {"status": "erstumsetzung"},
        "cost_items": [
            item("default_advisory_fee_bps", "Beratungs-/Verwaltungsgebühr", "jährlich", 80, 2_160_000, 270_000_000),
            item("vat_annual", "Mehrwertsteuer 8.1 % auf Dienstleistungskosten", "jährlich", 810, 174_960, 2_160_000),
            item("product_ter", "Produktkosten (gewichtete TER)", "jährlich", 24, 487_154, 205_411_396),
            item("initial_transaction_costs", "Transaktionskosten Erstumsetzung", "einmalig", 15, 308_117, 205_411_396),
        ],
        "totals": {"one_time_rappen": 308_117, "one_time_bps": 11, "annual_rappen": 2_822_114, "annual_bps": 105,
                   "first_year_rappen": 3_130_231, "first_year_bps": 116},
        "warnings": [],
    }


# Orakel (Handrechnung, ganze CHF): laufend exakt 21'600.00 + 1'749.60 + 4'871.54
# = 28'221.14 -> Total CHF 28'221; abgerundet 21'600 + 1'749 + 4'871 = 28'220,
# der fehlende Franken geht an den groessten Rest (MWST, 0.60) -> 1'750.
# Einzelrundung zeigte 4'872 (Summe 28'222 != 28'221). Einmalig 3'081.17 -> 3'081;
# erstes Jahr 31'302.31 -> 31'302 = 3'081 + 28'221.
_ORACLE_ROWS = ["CHF 21'600", "CHF 1'750", "CHF 4'871", "CHF 3'081"]
_ORACLE_TOTALS = ["CHF 3'081", "CHF 28'221", "CHF 31'302"]


def _chf_numbers(text: str) -> list[int]:
    return [int(n.replace("'", "")) for n in re.findall(r"CHF\s?(\d{1,3}(?:'\d{3})*)(?![\d'.])", text)]


def test_cost_rows_add_up_to_the_shown_totals_in_every_channel(monkeypatch):
    from types import SimpleNamespace

    import routers.pdf_reports as reports
    from services.pdf.components.depotcheck_soll import make_cost_table
    from services.pdf.components.kostenausweis import build_kostenausweis_flowables
    from services.pdf.documents.advisory_report import make_advisory_styles

    payload = _initial_investment_cost_payload()
    # Depotcheck-PDF: Zeilen in Reihenfolge, dann die drei Totale
    dc = _chf_numbers(_pdf_text([make_cost_table(payload, "CHF")]))
    rows_and_totals = [n for n in dc if n != 2_700_000]  # Bezugsgroesse der Totale ausblenden
    assert rows_and_totals == [21_600, 1_750, 4_871, 3_081, 3_081, 28_221, 31_302], dc
    # Kostenausweis-PDF: Kacheln und Tabelle
    ka = _pdf_text(build_kostenausweis_flowables(payload, make_advisory_styles()))
    flat = re.sub(r"\s+", " ", ka)
    for text in _ORACLE_ROWS + _ORACLE_TOTALS:
        assert text in flat, (text, flat)
    assert "CHF 4'872" not in flat and "CHF 4'872" not in " ".join(map(str, dc)), flat
    # Kundeninformation (Kostenzeilen + «Total erstes Jahr»)
    monkeypatch.setattr(reports, "build_cost_disclosure", lambda *_a, **_k: payload)
    lines, _note, _retro, _fee = reports._kundeninformation_cost_parts(None, SimpleNamespace(base_currency="CHF"), {})
    ki = [value.split(" · ")[1] for _label, value in lines]
    assert ki == _ORACLE_ROWS + ["CHF 31'302"], ki
    # Darstellung geht auf: Zeilen je Gruppe = Total, einmalig + laufend = erstes Jahr
    assert 21_600 + 1_750 + 4_871 == 28_221 and 3_081 + 28_221 == 31_302
    # API (Quelle fuer App und Reporting) und Schema
    from core.customer_terms import cost_display_amounts
    from schemas.cost_disclosure import CostDisclosureResponse
    from services.cost_disclosure import with_cost_display_amounts

    oracle = [r * 100 for r in (21_600, 1_750, 4_871, 3_081)]
    shown = with_cost_display_amounts(dict(payload))["display_amounts"]
    assert shown == cost_display_amounts(payload)
    assert shown["items"] == oracle
    assert (shown["one_time_rappen"], shown["annual_rappen"], shown["first_year_rappen"]) == (308_100, 2_822_100, 3_130_200)
    assert CostDisclosureResponse(**{**payload, "fidleg_basis": "x", "display_amounts": shown}).display_amounts.items == oracle
    # A318b2 P2-7: Fussnote zur Verteilung in jedem Kanal (eine Textquelle)
    from dataclasses import replace

    from core.customer_terms import cost_display_note
    from services.pdf.documents.depotcheck import build_depotcheck_flowables
    from tests.pdf.test_depotcheck_soll_analysis import _context, _data

    note = cost_display_note("CHF")
    assert shown["hinweis"] == note
    assert note in re.sub(r"\s+", " ", _pdf_text(build_depotcheck_flowables(_context(), replace(_data(), cost_disclosure=payload))))
    assert note in flat
    assert note in _note


def test_app_and_reporting_render_the_display_amounts():
    app = APP_JS.read_text(encoding="utf-8")
    react = REACT_COST.read_text(encoding="utf-8")
    # App: die Totale-Kacheln lesen display_amounts (gleiche Schluessel wie totals), die Zeilen items[i]
    assert "var totals=data.display_amounts||data.totals||{},dz=totals.items," in app
    assert "F(dz?dz[i]:item.amount_rappen)" in app
    for key in ("one_time_rappen", "annual_rappen", "first_year_rappen"):
        assert f"F(totals.{key})" in app, key
        assert f"display?.{key}" in react, key
    assert "display?.items[index]" in react
    assert "formatMoneyRappen(item.amount_rappen" not in react


def test_app_cost_table_honours_decimals_and_shows_the_footnote():
    """A318b2 P2-4/P2-7: die App wertet ``display_amounts.decimals`` aus wie die
    uebrigen Kanaele (Betrag unter CHF 1 -> Rappen, nie «CHF 0») und zeigt die
    Fussnote zur Verteilung. Echte Funktionen aus dem Monolithen in Node."""
    import json

    from core.customer_terms import cost_display_amounts, cost_display_note
    from tests.livetest_monolith_js import run_js

    small = {"currency": "CHF", "cost_items": [
        {"label": "Verwaltung", "frequency": "jährlich", "amount_rappen": 2_160_000, "included_in_total": True},
        {"label": "Rückerstattung", "frequency": "jährlich", "amount_rappen": -40, "included_in_total": True}],
        "totals": {"one_time_rappen": 0, "annual_rappen": 2_159_960, "first_year_rappen": 2_159_960}}
    small["display_amounts"] = cost_display_amounts(small)
    assert small["display_amounts"]["decimals"] == 2
    whole = _initial_investment_cost_payload()
    whole["display_amounts"] = cost_display_amounts(whole)
    out = run_js(["renderCostDisclosure", "_formatRappenChf"], """
      var r = {};
      [['small', %s], ['whole', %s]].forEach(function(c){
        renderCostDisclosure(c[1]);
        r[c[0]] = {items: document.getElementById('cd-items').innerHTML,
                   summary: document.getElementById('cd-summary').innerHTML};
      });
      return r;""" % (json.dumps(small), json.dumps(whole)))
    assert "0.40" in out["small"]["items"] and "21'599.60" in out["small"]["summary"], out["small"]
    assert cost_display_note("CHF") not in out["small"]["items"]  # exakt in Rappen: keine Verteilung
    assert "4'871" in out["whole"]["items"] and "4'872" not in out["whole"]["items"]
    assert "28'221" in out["whole"]["summary"] and "31'302" in out["whole"]["summary"]
    assert cost_display_note("CHF") in out["whole"]["items"]
    assert cost_display_note("CHF") == (
        "Beträge auf ganze Franken so verteilt, dass sie das Total ergeben; Abweichung je Zeile unter CHF 1.")


@pytest.mark.parametrize("seed", range(40))
def test_cost_display_rows_always_sum_to_the_rounded_total(seed):
    """Eigenschaft (Zufallsfaelle, eigenes Orakel): Zeilen je Gruppe = Gruppen-
    total, Gruppen = erstes Jahr = kaufmaennisch gerundetes exaktes Total, jede
    Zeile weniger als eine Einheit vom exakten Betrag."""
    import random

    from core.customer_terms import cost_display_amounts

    rng = random.Random(seed)
    items = [{"frequency": rng.choice(["jährlich", "einmalig"]), "amount_rappen": rng.randint(100, 9_999_999)}
             for _ in range(rng.randint(1, 7))]
    one = sum(i["amount_rappen"] for i in items if i["frequency"] == "einmalig")
    ann = sum(i["amount_rappen"] for i in items if i["frequency"] == "jährlich")
    shown = cost_display_amounts({"cost_items": items, "totals": {
        "one_time_rappen": one, "annual_rappen": ann, "first_year_rappen": one + ann}})
    assert shown["first_year_rappen"] == (one + ann + 50) // 100 * 100
    assert shown["one_time_rappen"] + shown["annual_rappen"] == shown["first_year_rappen"]
    for key, freq in (("one_time_rappen", "einmalig"), ("annual_rappen", "jährlich")):
        idx = [n for n, i in enumerate(items) if i["frequency"] == freq]
        assert sum(shown["items"][n] for n in idx) == shown[key]
    for n, i in enumerate(items):
        assert shown["items"][n] % 100 == 0 and abs(shown["items"][n] - i["amount_rappen"]) < 100
    # kein Widerspruch zur Einzelrundung, wo sie konsistent ist
    if (one + 50) // 100 + (ann + 50) // 100 == (one + ann + 50) // 100:
        assert shown["one_time_rappen"] == (one + 50) // 100 * 100 and shown["annual_rappen"] == (ann + 50) // 100 * 100


# ------------------------------------------------------------------ Koordinator: eine Basis je Zeile (w4dc «mixed»)
# Depot CHF 1'000'000 (Stueck x CHF 100): Aktien 500'000, Obligationen 200'000,
# Immobilien 200'000, Geldmarkt (Liquiditaet) 100'000; davon Aktien 100'000 als
# Fremdtitel -- die Strategie ist groesser.
_MIXED = {"Aktien Global": 4_000_000, "Obligationen CHF IG": 2_000_000,
          "Immobilien Schweiz": 2_000_000, "Geldmarktfonds": 1_000_000}
_MIXED_EXT = [{"label": "Familienholding AG Namenaktie", "asset_class": "Aktien", "currency": "CHF",
               "market_value_rappen": 10_000_000, "valuation_date": None, "isin": "CH0000000999"}]


def _mixed_case(s, valued=True):
    from tests.test_h306_dc_rechnung import TODAY

    return _seed(s, _MIXED, [dict(i, valuation_date=TODAY if valued else None) for i in _MIXED_EXT])


def test_every_column_of_a_row_uses_the_depot_value_as_basis(session_factory):
    """Fall w4dc «mixed» (A318b2): der Depotcheck zeigt Ziel, Band, Status und
    Abweichung auf dem Depotwert D, in eigenen Feldern (``depot_basis``); die
    Strategiequoten in ``soll_bps/band_*/in_band`` bleiben unveraendert.
    Orakel (eigene Bruchrechnung): Reserve R_b / D, uebrige Klassen
    w_b x (D - R) / (D x W); Bandstatus ungerundet a / D gegen Grenze x (D - R) / (D x W)."""
    from fractions import Fraction

    from core.band_rule import in_band_amount
    from core.customer_terms import DEPOT_BASIS_APPLIED
    from models.allocation import TargetAllocation
    from models.review import RecommendationPosition
    from services.depot_check import _select_latest_run, compute_depot_check

    with session_factory() as s:
        m, _adv = _mixed_case(s)
        dc = compute_depot_check(s, m)
        run = _select_latest_run(s, m)
        S = sum(int(p.target_amount_rappen or 0) for p in
                s.query(RecommendationPosition).filter(RecommendationPosition.run_id == run.id).all())
        ta = s.query(TargetAllocation).filter(TargetAllocation.mandate_id == m.id,
                                              TargetAllocation.is_current == 1).one()
        weights = {b: int(getattr(ta, f"target_{b}_bps")) for b in dc["buckets"]}
        bands = {b: (getattr(ta, f"band_{b}_min_bps"), getattr(ta, f"band_{b}_max_bps")) for b in dc["buckets"]}
    D = 100_000_000
    assert dc["total_advisory_wealth_rappen"] == D and S != D
    R = dc["buckets"]["liquidity"]["band_fixed_reserve_rappen"]
    # zielwk3 (#1207, gewollte Methodenaenderung S-02 Bezahlt-Pfad + Teuerung ACT/365.25, CIO 01.01.2027): Foundation-SOLL am 22.12.2026 anders: Liquiditaet 263 statt 264 bps, S = 205_457_267;
    # R = 263 x S / 10'000 = 54035261221/10000 = 5'403'526.1221 -> 5_403_526 (vorher 5_420_287).
    assert R == 5_403_526  # Reserve der Strategie CHF 54'035.26
    W = sum(w for b, w in weights.items() if b != "liquidity")
    exact = {b: (Fraction(R, D) if b == "liquidity" else Fraction(weights[b] * (D - R), D * W)) for b in weights}
    assert sum(exact.values()) == 1
    for b, item in dc["buckets"].items():
        # Strategiequoten unveraendert (Beratungsbericht, Erkenntnisse, Reporting lesen sie)
        assert item["soll_bps"] == weights[b], b
        assert item["in_band"] == in_band_amount(item["ist_rappen"], D, *bands[b],
                                                 reserve_rappen=item["band_fixed_reserve_rappen"]), b
    basis = {b: item["depot_basis"] for b, item in dc["buckets"].items()}
    assert sum(row["soll_bps"] for row in basis.values()) == 10000
    for b, item in dc["buckets"].items():
        assert abs(Fraction(basis[b]["soll_bps"], 10000) - exact[b]) < Fraction(1, 10000), b
        assert basis[b]["drift_bps"] == item["ist_bps"] - basis[b]["soll_bps"], b
        if b != "liquidity":
            low, high = bands[b]
            share = Fraction(item["ist_rappen"], D)
            f = Fraction(D - R, D * W)
            assert basis[b]["in_band"] == (low * f <= share <= high * f), b
    # zielwk3 (#1207, S-02 + ACT/365.25): R / D = 5'403'526 / 1e8 = 540.35 bp -> 540, Abweichung 1'000 - 540 = 460 (vorher 542/458).
    assert basis["liquidity"] == {"soll_bps": 540, "band_min_bps": 540, "band_max_bps": 540,
                                  "in_band": False, "drift_bps": 460}
    assert dc["depot_basis"] == {
        "status": DEPOT_BASIS_APPLIED, "grund": None, "hinweis": dc["band_hinweise"][0],
        "erlaeuterung": dc["band_hinweise"][1], "depot_basis_rappen": D, "strategie_rappen": S, "reserve_rappen": R}
    note, detail = dc["band_hinweise"][:2]
    assert note == ("Ziel, Abweichung und Bandbreite in % des Depotwerts CHF 1'000'000. Annahme: Die fixe "
                    "Liquiditätsreserve der Strategie (CHF 54'035) wird ganz in diesem Depot gehalten.")
    # zielwk3 (#1207, S-02 + ACT/365.25): D - R = 94'596'474 Rp -> CHF 945'965; S = 205'457'267 Rp -> CHF 2'054'573
    # (vorher 945'797 / 2'053'139).
    assert "Rest des Depots (CHF 945'965)" in detail and "CHF 2'054'573" in detail
    shown = dc["ist_anzeige"]["zeilen"]
    assert (shown["liquidity"]["ziel_text"], shown["liquidity"]["abweichung_text"]) == ("5.4 %", "+4.6 Pp")
    assert sum(int(round(float(r["ziel_text"].rstrip(" %")) * 10)) for r in shown.values()) == 1000


def test_advisory_report_keeps_the_strategy_quotes_on_every_page(session_factory):
    """A318b2 P1-1 / Koordinator P2-8: Beratungsbericht Sektion 8, die
    Einordnung (_check_asset_allocation) und das Reporting (dasselbe Payload)
    zeigen die Strategiequoten wie Sektion 5 und 13 desselben Berichts; die
    Abweichung zweier Quoten steht in Prozentpunkten."""
    from pypdf import PdfReader

    from services.advisory_report import _check_asset_allocation, compute_advisory_report
    from services.depot_check import compute_depot_check
    from services.pdf.documents.advisory_report import render_advisory_report_pdf_from_payload

    with session_factory() as s:
        m, adv = _mixed_case(s)
        dc = compute_depot_check(s, m)
        verdict = _check_asset_allocation(dc, m)
        payload = compute_advisory_report(s, m, advisor=adv)
    strategy = {b: item["soll_bps"] for b, item in dc["buckets"].items()}
    items = {i["key"]: i for i in payload["asset_allocation"]["items"]}
    assert {k: i["soll_bps"] for k, i in items.items()} == strategy
    assert items["real_estate"]["in_band"] is True  # 20.0 % in 5-20 % der Strategie
    assert "Immobilien" not in str(verdict)
    pages = [re.sub(r"\s+", " ", p.extract_text() or "")
             for p in PdfReader(BytesIO(render_advisory_report_pdf_from_payload(payload))).pages]
    sec8 = next(p for p in pages if "Sektion 8 Asset Allocation" in p)
    sec13 = next(p for p in pages if "Sektion 13 Building Blocks" in p)
    labels = {"liquidity": "Liquidität", "bonds": "Obligationen", "equities": "Aktien",
              "real_estate": "Immobilien", "alternatives": "Alternative Anlagen"}
    for key, label in labels.items():
        soll = re.search(re.escape(label) + r" IST [\d.]+ % SOLL ([\d.]+ %) ([+-]?[\d.]+ Pp)", sec8)
        assert soll, (label, sec8)
        zielquote = re.search(re.escape(label) + r" ([\d.]+ %) [\d.]+ % – [\d.]+ %", sec13)
        assert zielquote and soll.group(1) == zielquote.group(1), (label, soll.group(1), zielquote)
    assert "SOLL 2.6 %" in sec8 and "+7.4 Pp" in sec8 and "SOLL 5.4 %" not in sec8 and "SOLL 72.4 %" not in sec8
    assert not re.search(r"[+-]\d+\.\d %", sec8.split("EINORDNUNG")[0]), sec8


def test_partial_valuation_has_no_depot_basis_only_a_typed_reason(session_factory):
    """A318b2 P1-2: ist ein Titel nicht bewertet, ist der Depotwert unbekannt --
    keine umgerechneten Ziele, kein Hinweis auf eine Teilsumme, sondern der
    typisierte Grund (API/App: ``depot_basis``, ``band_hinweise``)."""
    from core.customer_terms import DEPOT_BASIS_NOT_ASSESSABLE, DEPOT_BASIS_REASON_INCOMPLETE, DEPOT_BASIS_TEXTS
    from services.depot_check import compute_depot_check

    with session_factory() as s:
        m, _adv = _mixed_case(s, valued=False)
        dc = compute_depot_check(s, m)
    assert dc["ist_bewertung_status"] == "unvollstaendig"
    # zielwk3 (#1207, gewollte Methodenaenderung S-02 Bezahlt-Pfad + Teuerung ACT/365.25, CIO 01.01.2027): Foundation-SOLL am 22.12.2026 anders: 263 statt 264 bps.
    assert dc["buckets"]["liquidity"]["soll_bps"] == 263  # Strategiequote, nicht 6.0 % einer Teilsumme
    text = " ".join(dc["band_hinweise"])
    assert "900'000" not in text and "Depotwerts" not in text, text
    assert dc["depot_basis"]["status"] == DEPOT_BASIS_NOT_ASSESSABLE
    assert dc["depot_basis"]["grund"] == DEPOT_BASIS_REASON_INCOMPLETE
    assert dc["depot_basis"]["depot_basis_rappen"] is None
    assert all(item["depot_basis"] is None for item in dc["buckets"].values())
    assert dc["band_hinweise"][0] == DEPOT_BASIS_TEXTS[DEPOT_BASIS_REASON_INCOMPLETE]


def _basis_ta(**weights):
    from types import SimpleNamespace

    fields = {}
    for b in ("equities", "bonds", "real_estate", "alternatives", "liquidity"):
        w, low, high = weights.get(b, (0, None, None))
        fields.update({f"target_{b}_bps": w, f"band_{b}_min_bps": low, f"band_{b}_max_bps": high})
    return SimpleNamespace(**fields)


def _basis_buckets(amounts, depot, in_band_fixed=None):
    return {b: {"ist_rappen": amounts.get(b, 0), "ist_bps": round(amounts.get(b, 0) * 10000 / depot),
                "in_band": (in_band_fixed or {}).get(b)}
            for b in ("equities", "bonds", "real_estate", "alternatives", "liquidity")}


def test_depot_basis_edge_cases():
    """A318b2 P2-3: D <= R -> 100 % Reserve, uebrige Klassen 0 %, Status
    «ausserhalb» bei Bestand (nie None); zwei Reserven bei D < R anteilig R_b / R;
    Zielsumme immer 100 %. Gegenproben: D = S, ohne Reserve, Depot 0, abgeleitet."""
    from core.customer_terms import (DEPOT_BASIS_NOT_ASSESSABLE, DEPOT_BASIS_REASON_BELOW_RESERVE,
                                     DEPOT_BASIS_REASON_DERIVED)
    from services.depot_check import depot_check_basis

    ta = _basis_ta(equities=(7000, 6000, 7500), bonds=(2500, 1000, 3000), liquidity=(500, 500, 500))
    targets = {"equities": 70_000_000, "bonds": 25_000_000, "liquidity": 5_000_000}  # S = 1 Mio., R = 50'000
    for depot in (3_000_000, 5_000_000):  # D < R und D = R
        held = {"equities": depot // 2, "liquidity": depot - depot // 2}
        out = depot_check_basis(ta, targets, _basis_buckets(held, depot, {"liquidity": False}), depot,
                                "vollstaendig", "CHF")
        rows = out["zeilen"]
        assert out["grund"] == DEPOT_BASIS_REASON_BELOW_RESERVE
        assert rows["liquidity"]["soll_bps"] == 10000 and rows["liquidity"]["in_band"] is False
        assert rows["equities"] == {"soll_bps": 0, "band_min_bps": 0, "band_max_bps": 0, "in_band": False,
                                    "drift_bps": 5000}
        assert rows["bonds"]["soll_bps"] == 0 and rows["bonds"]["in_band"] is True  # kein Bestand
        assert sum(r["soll_bps"] for r in rows.values()) == 10000
        assert all(r["in_band"] is not None for r in rows.values())
    two = _basis_ta(equities=(9000, 8000, 9500), alternatives=(300, 300, 300), liquidity=(700, 700, 700))
    two_targets = {"equities": 90_000_000, "alternatives": 1_000_000, "liquidity": 3_000_000}  # R = 40'000
    rows = depot_check_basis(two, two_targets, _basis_buckets({"liquidity": 2_000_000}, 2_000_000), 2_000_000,
                             "vollstaendig", "CHF")["zeilen"]
    assert (rows["liquidity"]["soll_bps"], rows["alternatives"]["soll_bps"]) == (7500, 2500)
    assert sum(r["soll_bps"] for r in rows.values()) == 10000
    # D > S: Reserve kleiner, Rest hochskaliert, Summe 100 %
    big = depot_check_basis(ta, targets, _basis_buckets({"equities": 400_000_000}, 400_000_000), 400_000_000,
                            "vollstaendig", "CHF")["zeilen"]
    assert big["liquidity"]["soll_bps"] == 125 and sum(r["soll_bps"] for r in big.values()) == 10000
    # Gegenproben
    buckets = _basis_buckets({"equities": 100_000_000}, 100_000_000)
    assert depot_check_basis(ta, targets, buckets, 100_000_000, "vollstaendig", "CHF") is None  # D = S
    no_reserve = _basis_ta(equities=(7000, 6000, 7500), bonds=(3000, 2500, 3500))
    assert depot_check_basis(no_reserve, {"equities": 1, "bonds": 1}, buckets, 5, "vollstaendig", "CHF") is None
    assert depot_check_basis(ta, targets, buckets, 0, "vollstaendig", "CHF") is None
    derived = depot_check_basis(ta, targets, buckets, 2_000_000, "abgeleitet", "CHF")
    assert (derived["status"], derived["grund"], derived.get("zeilen")) == (
        DEPOT_BASIS_NOT_ASSESSABLE, DEPOT_BASIS_REASON_DERIVED, None)


def test_depot_basis_band_status_is_decided_on_the_unrounded_amount():
    """H-326 A3 (N3): an der Bandgrenze zeigen IST und Bandgrenze dieselben
    gerundeten bps (8211 / 6158), der Status kippt aber am ungerundeten Betrag:
    a x W gegen Grenze x (D - R). D = 2 Mio., R = 50'000, W = 9500.
    Obergrenze 8000 x 195 Mio. / 9500 = 164'210'526.3 Rp, Untergrenze
    6000 x 195 Mio. / 9500 = 123'157'894.7 Rp."""
    from services.depot_check import depot_check_basis

    ta = _basis_ta(equities=(7500, 6000, 8000), bonds=(2000, 1500, 2500), liquidity=(500, 500, 500))
    targets = {"equities": 75_000_000, "bonds": 20_000_000, "liquidity": 5_000_000}
    depot = 200_000_000
    for amount, shown, expected in ((164_210_526, 8211, True), (164_210_527, 8211, False),
                                    (123_157_895, 6158, True), (123_157_894, 6158, False)):
        buckets = _basis_buckets({"equities": amount, "bonds": depot - amount}, depot, {"liquidity": False})
        assert buckets["equities"]["ist_bps"] == shown
        row = depot_check_basis(ta, targets, buckets, depot, "vollstaendig", "CHF")["zeilen"]["equities"]
        assert (row["band_min_bps"], row["band_max_bps"]) == (6158, 8211)
        assert row["in_band"] is expected, (amount, row)


def test_reserve_only_strategy_above_the_reserve_has_no_below_reserve_text():
    """H-326 N4: besteht die Strategie nur aus der Reserve und ist D > R, gibt es
    keine Klasse fuer den Rest -- keine Umrechnung und nie der Text «Depotwert
    reicht nicht»; bei D <= R bleibt der Fall «unter der Reserve» richtig."""
    from core.customer_terms import DEPOT_BASIS_REASON_BELOW_RESERVE
    from services.depot_check import depot_check_basis

    ta = _basis_ta(liquidity=(10000, 10000, 10000))
    targets = {"liquidity": 5_000_000}  # R = S = CHF 50'000
    above = depot_check_basis(ta, targets, _basis_buckets({"liquidity": 10_000_000}, 10_000_000), 10_000_000,
                              "vollstaendig", "CHF")
    assert above is None
    below = depot_check_basis(ta, targets, _basis_buckets({"liquidity": 3_000_000}, 3_000_000), 3_000_000,
                              "vollstaendig", "CHF")
    assert below["grund"] == DEPOT_BASIS_REASON_BELOW_RESERVE and "reicht nicht" in below["erlaeuterung"]
    assert below["zeilen"]["liquidity"]["soll_bps"] == 10000


def test_advisory_sections_8_to_10_show_the_difference_of_the_displayed_quotes(session_factory):
    """H-326 A4 (N2): in Sektion 8, 9 und 10 geht jede Zeile auf -- Abweichung =
    angezeigtes IST - angezeigtes SOLL (Fall mixed: IT 19.2 % - 13.3 % = +5.9 Pp,
    vorher +6.0 Pp aus ungerundeten bps)."""
    from decimal import Decimal

    from pypdf import PdfReader

    from services.advisory_report import compute_advisory_report
    from services.pdf.documents.advisory_report import render_advisory_report_pdf_from_payload

    with session_factory() as s:
        m, adv = _mixed_case(s)
        payload = compute_advisory_report(s, m, advisor=adv)
    pages = [re.sub(r"\s+", " ", p.extract_text() or "")
             for p in PdfReader(BytesIO(render_advisory_report_pdf_from_payload(payload))).pages]
    rows = 0
    for marker in ("Sektion 8 Asset Allocation", "Sektion 9 ", "Sektion 10 "):
        page = next(p for p in pages if marker in p)
        found = re.findall(r"IST (\d+\.\d) % SOLL (\d+\.\d) %[^+−-]*?([+-]?\d+\.\d) Pp", page)
        assert found, (marker, page)
        for ist, soll, drift in found:
            assert Decimal(drift) == Decimal(ist) - Decimal(soll), (marker, ist, soll, drift)
        rows += len(found)
    assert rows >= 15, rows
    # dieselbe Zahl im Analysetext (Auswahl und Schwelle bleiben ungerundet)
    from services.advisory_report import _default_analyse_branchen

    text = _default_analyse_branchen([{"label": "Informationstechnologie", "ist_bps": 1924, "soll_bps": 1325,
                                       "drift_bps": 599}])
    assert "Übergewicht von 5.9 Prozentpunkten" in text, text


def test_drift_table_reads_the_depot_basis_and_shows_the_displayed_difference():
    """H-326 H2: die (Reserve-)Drift-Tabelle liest die Depotbasis ueber
    ``depot_check_view`` und zeigt die Abweichung der angezeigten Quoten in Pp."""
    from services.pdf.components.drift_table import make_drift_table

    buckets = {"equities": {"label": "Aktien", "ist_bps": 1924, "soll_bps": 1325, "drift_bps": 599, "in_band": True,
                            "depot_basis": None},
               "bonds": {"label": "Obligationen", "ist_bps": 8076, "soll_bps": 8675, "drift_bps": -599,
                         "in_band": True, "depot_basis": {"soll_bps": 8000, "band_min_bps": 7000,
                                                          "band_max_bps": 9000, "in_band": False, "drift_bps": 76}}}
    cells = [" ".join(str(getattr(c, "text", c)) for c in row) for row in make_drift_table(buckets)._cellvalues[1:]]
    aktien = next(c for c in cells if "Aktien" in c)
    obligationen = next(c for c in cells if "Obligationen" in c)
    assert "+5.9 Pp" in aktien and "+6.0" not in aktien
    assert "80.0 %" in obligationen and "ausserhalb" in obligationen and "+0.8 Pp" in obligationen


def test_quote_differences_use_one_pp_unit_in_pdf_and_app():
    """H-326 A2 (N1) + A4: A/B-Deltas (Rendite, Volatilitaet, TER, Anlageklassen,
    Stress-Differenz, Drawdown) sind Differenzen zweier Quoten -> Pp aus EINER
    Quelle (presentation_rounding: Python/Classic/React), gebildet aus den
    angezeigten Werten (4.2 % -> 4.0 % = -0.2 Pp, roh waere -0.3 Pp). PDF und App
    zeigen fuer dieselben Daten denselben Text (Typografie normalisiert)."""
    import json

    from pypdf import PdfReader

    from core.presentation_rounding import format_pp_difference_bps as pp
    from services.pdf.documents.advisory_report import render_advisory_report_pdf_from_payload
    from tests.livetest_monolith_js import extract_function, run_js
    from tests.test_advisory_report_pdf import _make_payload_with_ab_backtest

    payload = _make_payload_with_ab_backtest()
    ab = payload["ab_backtest"]
    a, b = ab["policy_a"], ab["policy_b"]
    text = re.sub(r"\s+", " ", " ".join(p.extract_text() or "" for p in
                                       PdfReader(BytesIO(render_advisory_report_pdf_from_payload(payload))).pages))
    metrics_pdf = text.split("Delta B-A", 1)[1].split("Anlageklasse", 1)[0]
    stress_pdf = text.split("Stress-Szenarien: Differenz", 1)[1]
    # [INT] 4a: #1165 benennt die Zeile «Erwartete Rendite vor Gebühren» (Kostenbasis je Seite).
    assert "Erwartete Rendite vor Gebühren 4.2 % 4.0 % -0.2 Pp" in metrics_pdf, metrics_pdf
    frontend = Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend"
    prelude = (frontend / "goal-analysis-integrity.js").read_text(encoding="utf-8")
    helpers = {"backtest-view.js": ("abStressNote", "abSharpeText", "abSharpeReason")}
    prelude += "\nfunction aaSharpeLabel(){return 'Sharpe';}\n" + "\n".join(
        extract_function((frontend / name).read_text(encoding="utf-8"), fn) for name, fns in helpers.items() for fn in fns)
    html = run_js(["fmtPct", "fmtSignedPct", "fmtNumber", "escapeHtml", "abMetricBox",
                   "abRenderRiskMetrics", "abRenderBucketsDiff", "abRenderStressDiff"],
                  "var AB=" + json.dumps(ab) + ", BD={}; globalThis.AB_BUCKET_LABELS={};"
                  "globalThis.DC_BUCKET_COLORS={}; globalThis.AB_BUCKET_KEYS=AB.buckets_diff.map(function(r){"
                  "return r.key;});"
                  "AB.buckets_diff.forEach(function(r){BD[r.key]=r;});"
                  "abRenderRiskMetrics(AB.policy_a, AB.policy_b, AB.risk_metrics_diff);"
                  "abRenderBucketsDiff(BD);"
                  "abRenderStressDiff(AB.stress_diff, AB);"
                  "return ['ab-risk-metrics','ab-buckets-diff','ab-stress-diff'].map(function(i){"
                  "return document.getElementById(i).innerHTML;});",
                  prelude=prelude, optional=("fmtSharpe",))
    risk, buckets, stress = [h.replace("\u00a0", " ").replace("\u2212", "-") for h in html]
    for key in ("expected_return_bps", "expected_volatility_bps"):
        shown = pp(b[key], a[key])
        assert shown in risk and shown in metrics_pdf, (key, shown)
    assert "-0.2 Pp" in risk and "-0.3 Pp" not in risk  # Zeile geht auf: 4.2 % -> 4.0 %
    assert pp(b["expected_ter_bps"], a["expected_ter_bps"], 2) in risk  # App-TER mit 2 Stellen: -0.04 Pp
    for row in ab["buckets_diff"]:
        shown = pp(row["b_bps"], row["a_bps"])
        assert shown in buckets and shown in text, row
    for sc in ab["stress_diff"]:
        shown = pp(sc["b_cumulative_return_bps"], sc["a_cumulative_return_bps"])
        assert shown in stress and shown in stress_pdf, sc  # «+2.0 Pp»
        assert pp(sc["b_max_drawdown_bps"], sc["a_max_drawdown_bps"]) in stress
    assert not re.search(r"\+2\.0 %", stress_pdf.split("Max. Verlust", 1)[1][:200]), stress_pdf[:300]
    # jede Delta-Zelle in Pp (Quoten selbst bleiben %): Stress 2 x (Cumul, DD), 5 Klassen, Rendite/Vola/TER
    assert (stress.count(" Pp<"), buckets.count(" Pp<"), risk.count(" Pp<")) == (4, 5, 3)
    assert "pp<" not in stress
    js = Path(frontend / "ares-main-12.js").read_text(encoding="utf-8")
    assert "tipDeltaFormat: function(diff){ return fmtPp(diff, 1); }" in js
    assert "AresRounding.formatPpDifferenceBps(" in prelude and "fmtPp(b.expected_ter_bps,2,a.expected_ter_bps),d];" in prelude


def test_app_depot_check_table_uses_the_depot_basis(session_factory):
    """A318b2 P1-1 (App-Kanal): die App zeigt im Depotcheck Ziel, Band und
    Status der Depotbasis (Immobilien 20.0 % > 19.4 % -> ausserhalb), dazu den
    Basis-Hinweis; die Strategiefelder derselben Antwort bleiben unveraendert.
    Echte Funktion aus dem Monolithen in Node, Daten aus dem echten Lauf."""
    import json

    from services.depot_check import compute_depot_check
    from tests.livetest_monolith_js import run_js

    with session_factory() as s:
        m, _adv = _mixed_case(s)
        dc = compute_depot_check(s, m)
    assert dc["buckets"]["real_estate"]["in_band"] is True and dc["buckets"]["real_estate"]["depot_basis"]["in_band"] is False
    html = run_js(["dcRenderBucketDrift"], """
      dcRenderBucketDrift(DC.buckets, DC, '');
      return document.getElementById('dc-bucket-drift').innerHTML;""",
                  prelude="var DC_BUCKET_COLORS={}; var DC=%s;\nfunction fmtSignedPct(v,d){return (v>0?'+':'')+Number(v).toFixed(d)+' %%';}"
                  % json.dumps(dc, default=str))
    rows = {label: row for row in html.split("<tr>")[1:] for label in
            ("Aktien", "Obligationen", "Immobilien", "Alternative Anlagen", "Liquidität") if f">{label}<" in row}
    assert "ausserhalb" in rows["Immobilien"] and "im Band" not in rows["Immobilien"], rows["Immobilien"]
    # zielwk3 (#1207, gewollte Methodenaenderung S-02 Bezahlt-Pfad + Teuerung ACT/365.25, CIO 01.01.2027): Foundation-SOLL am 22.12.2026 anders. Fraction: Immobilien 903 x (D - R) / (D x 9'737) mit R = 5'403'526,
    # D = 1e8 -> 8.7728 % -> «8.8 %», Abweichung 20 - 8.7728 = +11.2 Pp (vorher 9.0 % / +11.0 Pp);
    # Liquiditaet R / D = 5.4035 % -> «5.4 %», +4.6 Pp; Reserve CHF 54'035 (vorher 54'203).
    assert "8.8 %" in rows["Immobilien"] and "+11.2 Pp" in rows["Immobilien"]
    assert "5.4 %" in rows["Liquidität"] and "+4.6 Pp" in rows["Liquidität"]
    assert "Annahme: Die fixe Liquiditätsreserve der Strategie (CHF 54&#x27;035)" in html or \
        "Annahme: Die fixe Liquiditätsreserve der Strategie (CHF 54'035)" in html


def test_depot_check_pdf_keeps_the_basis_note_with_the_table(session_factory):
    """A318b2 P2-2: der Basis-Hinweis steht direkt unter der Tabelle (gleiche Seite)."""
    from pypdf import PdfReader

    from routers.pdf_reports import get_depotcheck_pdf
    from tests.test_h306_dc_rechnung import _request

    with session_factory() as s:
        m, adv = _mixed_case(s)
        resp = get_depotcheck_pdf(m.id, _request(), analysis_snapshot_id=None, db=s, current_user=adv)
    pages = [re.sub(r"\s+", " ", p.extract_text() or "") for p in PdfReader(BytesIO(resp.body)).pages]
    index = next(i for i, p in enumerate(pages) if "ANLAGEKLASSEN HEUTE, ZIEL UND ABWEICHUNG" in p.upper())
    table = pages[index]
    # zielwk3 (#1207, gewollte Methodenaenderung S-02 Bezahlt-Pfad + Teuerung ACT/365.25, CIO 01.01.2027): Foundation-SOLL am 22.12.2026 anders: Reserve 5'403'526 Rp -> CHF 54'035 (vorher 54'203).
    assert "Annahme: Die fixe Liquiditätsreserve der Strategie (CHF 54'035) wird ganz in diesem Depot gehalten." \
        in table, table
    assert table.index("Total") < table.index("Annahme:")
    # Platz reicht: Tabelle samt Hinweis bleibt bei den Kennzahlen (keine halbleere Seite davor)
    assert "BEWERTUNGSSTICHTAG" in table.upper(), index
    assert "5.4 %" in table and "+4.6 Pp" in table
    # Band und Status der Depotbasis (Strategie: 5.0 % - 20.0 %, im Band)
    # zielwk3 (#1207, S-02 + ACT/365.25): Ziel 903 x (D - R) / (D x 9'737) = 8.7728 % -> 8.8 %, +11.2 Pp; Band 500/2'000 x
    # (D - R) / (D x 9'737) = 485.75 / 1'943.0 bp -> 4.9 % - 19.4 % (vorher 9.0 % / +11.0 Pp).
    assert re.search(r"Immobilien CHF 200'000 20\.0 % 8\.8 % \+11\.2 Pp 4\.9 % - 19\.4 % ausserhalb", table), table


def test_cover_reconciliation_never_leaves_a_single_line_on_its_own_page():
    """Erstanlage (b2_initial): die letzte Zeile der Ueberleitung («Depotwert IST:
    nicht ausgewiesen …») stand allein auf Seite 2. Das Deckblatt ist eine
    Einheit: reicht es knapp ueber die Seite, bleibt es ganz auf Seite 1; nur
    ein deutlich zu langes Deckblatt fliesst weiter (dann nie mit 1-2 Zeilen Rest)."""
    from dataclasses import replace

    from pypdf import PdfReader

    from services.pdf.reportlab_renderer import ReportLabRenderer
    from tests.pdf.test_depotcheck_soll_analysis import _context, _data

    spilled = []
    for n in range(1, 40):
        lines = [f"Ueberleitungszeile {k:02d}: CHF {k}'000" for k in range(1, n + 1)]
        pdf = ReportLabRenderer().render_depotcheck(_context(), replace(_data(), wealth_basis_lines=lines))
        pages = [p.extract_text() or "" for p in PdfReader(BytesIO(pdf)).pages]
        rest = [k for k in range(1, n + 1) if f"Ueberleitungszeile {k:02d}" not in pages[0]]
        if rest:
            spilled.append(n)
            assert len(rest) >= 3, (n, rest)  # nie eine einzelne Zeile allein auf der Folgeseite
    assert spilled, "Orakel: ein sehr langes Deckblatt muss weiterfliessen"
