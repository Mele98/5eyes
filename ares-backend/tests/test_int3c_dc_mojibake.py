"""[INT] 3c: doppelt kodierte Umlaute/Guillemets aus #1148 (H-306 AUD-DC-02).

#1148 brachte «Â«Ihr heutiges DepotÂ» und Â«BefundÂ»» in den Kundentext der
qualitativen Einschaetzung des Depot-Check-PDF (pdf_reports.py) sowie zwei
Kommentare/Docstrings. Dieser Test haelt die Depot-Check-Quellen und den
erzeugten Kundentext frei von UTF-8-als-Latin-1-Folgen."""
from __future__ import annotations

from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
# UTF-8-Bytes von «, », ä, ö, ü, Ä, Ö, Ü, é als cp1252 gelesen.
MOJIBAKE = tuple(ch.encode("utf-8").decode("cp1252") for ch in "«»äöüÄÖÜé")
FILES = (
    "routers/pdf_reports.py",
    "services/pdf/base.py",
    "services/pdf/components/depotcheck_soll.py",
    "services/pdf/documents/depotcheck.py",
    "services/depot_check.py",
    "services/depot_check_snapshot.py",
)


@pytest.mark.parametrize("rel", FILES)
def test_depot_check_sources_have_no_mojibake(rel):
    text = (BACKEND / rel).read_text(encoding="utf-8")
    hits = [(no, line.strip()[:80]) for no, line in enumerate(text.splitlines(), 1)
            if any(seq in line for seq in MOJIBAKE)]
    assert hits == [], hits


def test_qualitative_assessment_with_holdings_uses_real_guillemets():
    from routers.pdf_reports import _build_depotcheck_qualitative_assessment
    from types import SimpleNamespace

    # Die Funktion liest nur diese zwei Felder der Strategie.
    strategy = SimpleNamespace(risk_profile_label="Ausgewogen", target_allocation_bps={"equities": 10000})
    text = _build_depotcheck_qualitative_assessment(
        strategy=strategy, positions=[{"target_weight_bps": 10000}], soll_hhi={}, with_holdings=True)
    assert "«Ihr heutiges Depot» und «Befund»" in text
    assert not any(seq in text for seq in MOJIBAKE)
