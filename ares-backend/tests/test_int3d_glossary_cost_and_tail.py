"""[INT] Integration 3d (#1159 x #1162): ein Glossar, zwei Zustaende des Laufs.

#1159 (H-310c) waehlt die CAGR-Definition nach der Kostenbasis des Laufs
(netto nur bei ``net_of_mandate_fees``), #1162 (H-311 WM-01) den Satz zur
Verteilungsform nach dem gerechneten Tail-Zustand. Beide Seiten hatten
``kennzahlen_definitions``/``make_kennzahlen_erlaeuterungen_section`` mit je
EINEM Parameter; zusammengefuehrt muessen beide Zustaende gleichzeitig wirken,
auch im Anlagestrategie-PDF (``forecast_cost_status`` + ``tail_distribution_state``).
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from services.pdf.components import static_texts as st  # noqa: E402
from services.pdf.components.text_sections import make_kennzahlen_erlaeuterungen_section  # noqa: E402

COSTS = [(None, st.CAGR_DEFINITION_GROSS), ("gross_of_mandate_fees", st.CAGR_DEFINITION_GROSS),
         ("net_of_mandate_fees", st.CAGR_DEFINITION_NET)]
TAILS = [(None, st.TAIL_TEXT_UNKNOWN), ("tail", st.TAIL_TEXT_TAIL), ("partial", st.TAIL_TEXT_PARTIAL),
         ("lognormal", st.TAIL_TEXT_LOGNORMAL), ("unknown", st.TAIL_TEXT_UNKNOWN)]


@pytest.mark.parametrize("cost,cagr", COSTS)
@pytest.mark.parametrize("tail,tail_text", TAILS)
def test_definitions_follow_cost_basis_and_tail_state_together(cost, cagr, tail, tail_text):
    defs = st.kennzahlen_definitions(cost, tail_state=tail)
    d = dict(defs)
    assert d["Rendite p.a. (Median, simuliert)"] == cagr
    assert tail_text in d["Standardabweichung"]
    others = [t for t in st._TAIL_TEXTS.values() if t != tail_text]
    assert not any(t in d["Standardabweichung"] for t in others)
    # sonst nichts veraendert: gleiche Labels, gleiche Reihenfolge, uebrige Texte gleich
    assert [label for label, _ in defs] == [label for label, _ in st.KENNZAHLEN_DEFINITIONS]
    for (label, text), (_l, base) in zip(defs, st.KENNZAHLEN_DEFINITIONS):
        if label not in ("Rendite p.a. (Median, simuliert)", "Standardabweichung"):
            assert text == base


def _section_text(cost, tail):
    parts = []
    for flow in make_kennzahlen_erlaeuterungen_section(cost, tail_state=tail):
        for inner in getattr(flow, "_content", [flow]):
            parts.append(getattr(inner, "text", "") or "")
    return " ".join(parts)


def test_pdf_section_carries_both_states():
    text = _section_text("net_of_mandate_fees", "lognormal")
    # H-340 C-H340-05: ohne gespeicherte Herkunft keine behauptete Vereinbarung.
    assert "nach Mandatsgebühren (Herkunft nicht dokumentiert; Kostenbasis" in text
    assert "lognormale Renditen" in text
    text = _section_text(None, "tail")
    assert "vor Mandatsgebühren (Kostenbasis" in text and "schiefen Renditeverteilungen" in text


def test_anlagestrategie_passes_both_fields():
    src = (Path(__file__).resolve().parent.parent / "services" / "pdf" / "documents" / "anlagestrategie.py").read_text(encoding="utf-8")
    calls = src.split("make_kennzahlen_erlaeuterungen_section(")[1:]
    assert len(calls) == 2
    for call in calls:
        head = call[:300]
        assert 'getattr(data, "forecast_cost_status", None)' in head
        assert 'tail_state=getattr(data, "tail_distribution_state", None)' in head
