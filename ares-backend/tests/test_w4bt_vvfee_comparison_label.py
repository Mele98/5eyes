"""vvfee (H-315/H-316), Auftrag W4-2 Punkt 5: Prognose-Satz zur Gebühr je Seite.

Der Vergleich IST gegen SOLL trägt den Satz des Servers
(``core.fee_agreement.forecast_comparison``) wörtlich in jedem Kanal:

* Strategie-PDF: ``services/pdf/documents/anlagestrategie.py`` (``forecast_comparison_label``);
* Beratungs-PDF: ``services/pdf/documents/advisory_report.py`` (``monte_carlo_paths.comparison_label``);
* Reporting: ``Goals.tsx`` (``goals-comparison-label``, vitest
  ``goalsComparisonLabel.test.tsx``; hier: dessen Literale = Servertexte).
"""
from __future__ import annotations

import sys
from datetime import date
from io import BytesIO
from pathlib import Path

import pytest
from pypdf import PdfReader
from reportlab.lib.pagesizes import A4
from reportlab.platypus import SimpleDocTemplate

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from core import fee_agreement as fa  # noqa: E402

VITEST = BACKEND.parent / "ares-desktop" / "frontend" / "reporting" / "src" / "pages" / "goalsComparisonLabel.test.tsx"


def _flat(text: str) -> str:
    return " ".join(text.split())


def _pdf_text(pdf: bytes) -> str:
    return _flat(" ".join(p.extract_text() or "" for p in PdfReader(BytesIO(pdf)).pages))


NET_RAW = '{"custody_fee_bps":20,"default_advisory_fee_bps":0,"entry_fee_bps":0,"management_fee_bps":100,' \
          '"onboarding_fee_bps":0,"platform_fee_bps":0}'


def _bases() -> dict[str, dict]:
    """H-324 P2-11: Satz und Kostenhinweis aus DERSELBEN Kostenbasis (kohärent)."""
    return {"net": fa.forecast_cost_basis(NET_RAW, None, fa.FEE_ORIGIN_AGREED_MANDATE),
            "gross": fa.forecast_cost_basis(None)}


def _case(kind: str) -> tuple[str, str, str]:
    """(Kostenhinweis, Status, Vergleichssatz) einer Basis; «changed» = Netto mit F7-Satz."""
    basis = _bases()["gross" if kind == "gross" else "net"]
    label = fa.FEE_AGREEMENT_CHANGED_TEXT if kind == "changed" else fa.forecast_comparison(basis)["label"]
    return basis["note"], basis["status"], label


def _labels() -> list[str]:
    return [_case("net")[2], _case("changed")[2]]


def _strategy_pdf(label: str | None, kind: str = "net") -> str:
    from services.pdf.base import AnlagestrategieData, PDFContext
    from services.pdf.reportlab_renderer import ReportLabRenderer

    ctx = PDFContext(mandate_name="Hans Muster", advisor_name="Anna Berater", advisor_org="Muster Partner AG",
                     report_date=date(2026, 12, 20), audit_hash="abc123def456789012345678", locale="de-CH")
    data = AnlagestrategieData(
        target_allocation_bps={"equities": 6000, "bonds": 3000, "real_estate": 500, "alternatives": 0,
                               "liquidity": 500},
        cma_expected_return_bps=485, cma_expected_vol_bps=1120, horizon_years=10,
        risk_profile_label="Wachstumsorientiert", risk_score_x10=75, mandate_number="M-100001",
        advisory_wealth_rappen=1_000_000_00, median_cagr_bps=650, max_drawdown_bps=1800, var_95_bps=900,
        target_median_end_rappen=250_000_00, target_p90_end_rappen=320_000_00,
        target_p10_end_rappen=190_000_00, current_median_end_rappen=210_000_00,
        current_p90_end_rappen=260_000_00, current_p10_end_rappen=170_000_00,
        current_annualized_return_p50_bps=420, target_volatility_1y_bps=1200, current_volatility_1y_bps=900,
        forecast_comparison_label=label,
        forecast_cost_note=_case(kind)[0], forecast_cost_status=_case(kind)[1],
    )
    return _pdf_text(ReportLabRenderer().render_anlagestrategie(ctx, data))


@pytest.mark.parametrize("index", [0, 1])
def test_strategy_pdf_prints_the_server_comparison_sentence(index):
    label = _labels()[index]
    assert _flat(label) in _strategy_pdf(label)


def test_strategy_pdf_without_label_has_no_comparison_sentence():
    text = _strategy_pdf(None)
    for label in _labels():
        assert _flat(label)[:60] not in text


def _advisory_goals(label: str | None, kind: str = "net") -> str:
    from services.pdf.components.advisory_palette import make_advisory_styles
    from services.pdf.documents.advisory_report import _build_goals_flowables

    mc = {"data_pending": True, "note": "in Vorbereitung", "cost_disclosure": _case(kind)[0]}
    if label is not None:
        mc["comparison_label"] = label
    flow = _build_goals_flowables(
        {"goals": [{"goal_id": "g-1", "label": "Hauskauf", "goal_type": "Einmalige_Ausgabe",
                    "target_amount_rappen": 500_000_00, "probability_bps": 8200, "status": "erreichbar"}],
         "monte_carlo_paths": mc},
        make_advisory_styles(),
    )
    buf = BytesIO()
    SimpleDocTemplate(buf, pagesize=A4).build(list(flow))
    return _pdf_text(buf.getvalue())


@pytest.mark.parametrize("index", [0, 1])
def test_advisory_pdf_prints_the_server_comparison_sentence(index):
    label = _labels()[index]
    assert _flat(label) in _advisory_goals(label)


def test_advisory_pdf_without_label_has_no_comparison_sentence():
    text = _advisory_goals(None)
    for label in _labels():
        assert _flat(label)[:60] not in text


def test_reporting_vitest_literals_are_the_server_texts():
    source = VITEST.read_text(encoding="utf-8")
    assert fa.FORECAST_SAME_FEE_TEXT in source
    assert fa.NOT_EQUIVALENT_PREFIX in source
    assert fa.EQUIVALENT_PREFIX in source
    assert "Gebührenvereinbarung seit der Strategieberechnung geändert – Strategie neu berechnen." in source
    assert "data-testid" not in source or "goals-comparison-label" in source


# ── H-324 P2-11: Inhalt kohärent (nie Brutto-Hinweis neben Netto-Satz) ──────

# int4c (#1175 x PK-01 H-327/H-335): die Glossar-Definition «Erwartete Rendite»
# sagt wahr «vor Mandatsgebühren und vor Produktkosten» (CMA-Mittel, brutto) --
# kein Brutto-Hinweis der Prognose. Marker ist deshalb die Kostenbasis-Form
# «vor Mandatsgebühren (Grund)» (Etikett und Hinweis der Brutto-Basis).
GROSS_MARKERS = ("vor Mandatsgebühren (", "nicht abgezogen. Die Werte sind kein Ergebnis")


@pytest.mark.parametrize("render", [_strategy_pdf, _advisory_goals], ids=["strategie", "beratung"])
def test_net_sentence_stands_with_the_net_cost_note_only(render):
    note, status, label = _case("net")
    assert status == "net_of_mandate_fees"
    text = render(label, "net")
    assert _flat(label) in text and _flat(note)[:80] in text
    assert "nach Mandatsgebühren gemäss Vereinbarung" in text
    for marker in GROSS_MARKERS:
        assert marker not in text, marker


@pytest.mark.parametrize("render", [_strategy_pdf, _advisory_goals], ids=["strategie", "beratung"])
def test_gross_basis_never_carries_the_same_fee_sentence(render):
    note, status, label = _case("gross")
    assert status == "gross_before_mandate_fees"
    assert fa.FORECAST_SAME_FEE_TEXT not in label  # Satz folgt derselben Basis
    text = render(label, "gross")
    assert _flat(note)[:60] in text
    assert _flat(fa.FORECAST_SAME_FEE_TEXT)[:60] not in text
