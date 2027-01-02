"""PK-27 (H-323 B4 / H-361): Risikobudget «genutzt gegenueber zulaessig» im
Anlagestrategie-PDF, mit Herleitung je Anlageklasse (Baustein-Risikoanteile).

LB-A: «Risikoprofil 80 %, empfohlen 70 %» (OUT S. 3), ohne Herleitung. Ares
zeigt zulaessig (Obergrenze beim Erzeugen), genutzt (gespeicherter
risikobehafteter Anteil), den freien Rest exakt und die Beitraege je
Anlageklasse, die sichtbar auf den genutzten Wert aufgehen.

Orakel (H-323): Sum w * rf = gezeigter Wert +-1 bp, unabhaengig mit Fraction aus
den Subklassenzeilen gerechnet (nicht ueber die Produktfunktion).
"""
from __future__ import annotations

import io
import sys
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace as NS

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import pytest

from core import customer_terms as T

SUBS = [
    # Aktien 45 %: zwei Unterklassen mit verschiedenem Risikoanteil
    {"asset_class": "Aktien", "sub_asset_class": "Aktien Schweiz", "target_weight_bps": 2000,
     "within_bucket_weight_bps": 4444, "risky_fraction_bps": 7900},
    {"asset_class": "Aktien", "sub_asset_class": "Aktien Welt", "target_weight_bps": 2500,
     "within_bucket_weight_bps": 5556, "risky_fraction_bps": 8300},
    {"asset_class": "Obligationen", "sub_asset_class": "Obligationen CHF", "target_weight_bps": 3500,
     "within_bucket_weight_bps": 10000, "risky_fraction_bps": 2450},
    {"asset_class": "Immobilien", "sub_asset_class": "Immobilien Schweiz", "target_weight_bps": 1000,
     "within_bucket_weight_bps": 10000, "risky_fraction_bps": 5000},
    {"asset_class": "Liquidität", "sub_asset_class": "Liquidität CHF", "target_weight_bps": 1000,
     "within_bucket_weight_bps": 10000, "risky_fraction_bps": 0},
]


@pytest.fixture(autouse=True)
def _frozen_valuation_date():
    """Paket-Tests mit eingefrorenem Stichtag 2027-01-02 (H-361)."""
    import datetime

    from services.valuation_clock import bound_valuation_date

    with bound_valuation_date(datetime.date(2027, 1, 2)):
        yield


def _oracle_used(subs) -> Fraction:
    """Sum_b w_b * rf_b mit rf_b = Mischgewicht-Mittel der Unterklassen (exakt)."""
    buckets: dict[str, list] = {}
    for row in subs:
        buckets.setdefault(row["asset_class"], []).append(row)
    total = Fraction(0)
    for rows in buckets.values():
        w = sum(r["target_weight_bps"] for r in rows)
        mix = sum(r["within_bucket_weight_bps"] for r in rows)
        rf = Fraction(sum(r["within_bucket_weight_bps"] * r["risky_fraction_bps"] for r in rows), mix)
        total += Fraction(w) * rf / 10000
    return total


def _engine_used(subs) -> int:
    from services.portfolio_engine_house_matrix import _enrich_sub_allocations_with_risk

    _enriched, _coef, total = _enrich_sub_allocations_with_risk([dict(r) for r in subs], {})
    return total


def _ta(used, allowed):
    return NS(risky_fraction_bps=used, risk_budget_bps_at_generation=allowed)


def test_oracle_matches_the_engine_value_within_one_bp():
    used = _engine_used(SUBS)
    assert abs(Fraction(used) - _oracle_used(SUBS)) <= 1
    # Handrechnung: Aktien 45 % x 8122 bp (gerundet), Obligationen 35 % x 24.5 %,
    # Immobilien 10 % x 50 %, Liquiditaet 0 -> 3654.9 + 857.5 + 500 = 5012.4 bp
    assert used == 5012


def test_disclosure_rows_sum_visibly_to_used_and_states_are_exact():
    from services.portfolio_engine_house_matrix import risk_budget_disclosure

    used = _engine_used(SUBS)
    d = risk_budget_disclosure(_ta(used, 6000), SUBS)
    assert (d["used_bps"], d["allowed_bps"], d["headroom_bps"], d["state"]) == (used, 6000, 6000 - used, "below")
    assert sum(r["contribution_bps"] for r in d["rows"]) == used
    assert [r["bucket"] for r in d["rows"]] == ["equities", "bonds", "real_estate", "liquidity"]
    assert sum(r["weight_bps"] for r in d["rows"]) == 10000
    for row in d["rows"]:
        exact = Fraction(row["weight_bps"] * row["risky_fraction_bps"], 10000)
        assert abs(row["contribution_bps"] - exact) < 1  # groesster Rest: < 1 bp je Zeile
    # Grenze beidseitig: genau gleich -> ausgeschoepft, 1 bp darueber/darunter nicht.
    assert risk_budget_disclosure(_ta(used, used), SUBS)["state"] == "exhausted"
    assert risk_budget_disclosure(_ta(used, used + 1), SUBS)["state"] == "below"
    assert risk_budget_disclosure(_ta(used, used - 1), SUBS)["state"] == "above"


def test_no_derivation_when_stored_value_does_not_reconcile():
    from services.portfolio_engine_house_matrix import risk_budget_disclosure

    used = _engine_used(SUBS)
    assert risk_budget_disclosure(_ta(used + 1, 6000), SUBS)["rows"] is None
    no_rf = [{k: v for k, v in r.items() if k != "risky_fraction_bps"} for r in SUBS]
    assert risk_budget_disclosure(_ta(used, 6000), no_rf)["rows"] is None
    assert risk_budget_disclosure(_ta(used, 6000), None)["rows"] is None


@pytest.mark.parametrize("ta", [None, _ta(None, 6000), _ta(5000, None), _ta(12000, 6000)])
def test_missing_values_mean_no_section(ta):
    from services.pdf.components.risikoprofil_box import make_risk_budget_section
    from services.portfolio_engine_house_matrix import risk_budget_disclosure

    assert risk_budget_disclosure(ta, SUBS) is None
    assert make_risk_budget_section(None) == []


def _pdf_text(flowables) -> str:
    from pypdf import PdfReader
    from reportlab.platypus import SimpleDocTemplate

    from services.pdf.styles import PAGE_SIZE

    buf = io.BytesIO()
    SimpleDocTemplate(buf, pagesize=PAGE_SIZE).build(list(flowables))
    return " ".join(" ".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(buf.getvalue())).pages).split())


def test_rendered_section_shows_values_rows_and_total():
    from services.pdf.components.risikoprofil_box import make_risk_budget_section
    from services.portfolio_engine_house_matrix import risk_budget_disclosure

    used = _engine_used(SUBS)
    text = _pdf_text(make_risk_budget_section(risk_budget_disclosure(_ta(used, 6000), SUBS)))
    assert T.RISK_BUDGET_TITLE.upper() in text
    assert "60.00 %" in text and "50.12 %" in text and "9.88 %" in text
    for label in ("Aktien", "Obligationen", "Immobilien", "Liquidität"):
        assert label in text
    assert T.RISK_BUDGET_TOTAL_LABEL in text and T.RISK_BUDGET_STATE_TEXT["below"] in text
    assert "Alternative Anlagen" not in text  # keine Zeile ohne Gewicht


def test_rendered_exhausted_and_legacy_without_derivation():
    from services.pdf.components.risikoprofil_box import make_risk_budget_section
    from services.portfolio_engine_house_matrix import risk_budget_disclosure

    used = _engine_used(SUBS)
    text = _pdf_text(make_risk_budget_section(risk_budget_disclosure(_ta(used, used), None)))
    assert T.RISK_BUDGET_STATE_TEXT["exhausted"] in text
    assert T.RISK_BUDGET_NO_DERIVATION_TEXT in text
    assert "0.00 %" in text  # noch frei: 0


def test_both_anlagestrategie_builders_place_the_section_after_the_profile_box():
    src = (BACKEND / "services" / "pdf" / "documents" / "anlagestrategie.py").read_text(encoding="utf-8")
    assert src.count('flowables.extend(make_risk_budget_section(getattr(data, "risk_budget", None)))') == 2
    router = (BACKEND / "routers" / "pdf_reports.py").read_text(encoding="utf-8")
    assert 'risk_budget=risk_budget_disclosure(ta_obj, engine_payload.get("sub_allocations")),' in router


def test_component_and_derivation_have_no_second_formula():
    """Darstellung ohne Formel; die Herleitung prueft gegen dieselbe
    Engine-Funktion (_risk_budget_from_targets), keine zweite Rundung."""
    box = (BACKEND / "services" / "pdf" / "components" / "risikoprofil_box.py").read_text(encoding="utf-8")
    section = box[box.index("def make_risk_budget_section("):]
    assert "risky_fraction_bps\"] *" not in section and "* row[" not in section and "/ 10000" not in section
    hm = (BACKEND / "services" / "portfolio_engine_house_matrix.py").read_text(encoding="utf-8")
    rows = hm[hm.index("def _risk_budget_derivation_rows("):]
    rows = rows[:rows.index("\ndef ")]
    assert "_risk_budget_from_targets(weights, coefficients) != used" in rows
    assert "round(" not in rows and "/ 10000" not in rows


def test_one_label_per_quantity_in_the_advisory_report():
    """Ein Begriff je Groesse: der genutzte Wert heisst im Beratungsbericht
    ueberall «Risikobehafteter Anteil»; «Risikobudget» bleibt die Obergrenze."""
    src = (BACKEND / "services" / "pdf" / "documents" / "advisory_report.py").read_text(encoding="utf-8")
    assert '_cell("Risikobudget", risky_text)' not in src and '"<b>Risikobudget:</b> "' not in src
    assert src.count("RISK_BUDGET_USED_DISPLAY_LABEL") >= 4  # Import + Box + Hinweis + Kennzahl
    assert T.RISK_BUDGET_USED_DISPLAY_LABEL == "Risikobehafteter Anteil"
    assert T.RISK_BUDGET_ALLOWED_LABEL.startswith("Risikobudget")


def test_profile_box_fits_every_profile_label_without_word_break():
    """G5 auf der Risikoprofil-Seite (dieselbe Seite wie das Risikobudget):
    «Wachstumsorientiert» brach in der 58-mm-Spalte um."""
    from reportlab.lib.units import mm
    from reportlab.pdfbase.pdfmetrics import stringWidth

    from services.pdf.styles import FONT_BOLD
    from services.risk_scoring import SCORE_TO_PROFILE

    src = (BACKEND / "services" / "pdf" / "components" / "risikoprofil_box.py").read_text(encoding="utf-8")
    assert "colWidths=[82 * mm, box_width - 82 * mm]," in src
    for label in SCORE_TO_PROFILE.values():
        assert stringWidth(label, FONT_BOLD, 16) + 20 <= 82 * mm, label
