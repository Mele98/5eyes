"""Abnahmenetz G4: Text der rechtlich relevanten PDF-Dokumente eingefroren.

Laenderpaket-Schritt X0 (nur Tests). Spaetere Schritte (X3 DocumentSet fuer
Rechts- und Pflichttexte, X5 Fragebogen als Daten, X9 Formatting) muessen
einen leeren Text-Diff liefern.

Die Dokumente entstehen ueber die echten PDF-Endpunkte einer frischen
Installation mit festem Berichtsdatum. Je Seite wird der mit ``pypdf``
extrahierte Text normalisiert (UUIDs, Zeitstempel, Datumswerte, Uhrzeiten und
Hex-Hashes maskiert) und ohne Leerraum gehasht; damit ist der Vergleich
unabhaengig von Abstands-Heuristiken der Textextraktion und vom
Zeilenende des Betriebssystems. Schriften sind im Repo eingebettet
(``assets/fonts``), der Umbruch ist deshalb plattformgleich.

Nicht abgedeckt (weggelassen statt flakey): Dokumente, deren Inhalt aus
einem Optimierer-/Monte-Carlo-Lauf stammt (Anlagestrategie, Asset
Allocation, Portfolio, Depotcheck, Backtest, Advisory-Report); deren
Zahlen sind ueber Plattformen nicht bitgleich (siehe Golden-Snapshot-Regel).
"""
from __future__ import annotations

import datetime as _dt
import io
import json
import sys
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from tests.acceptance_net_install import advisory_scenario  # noqa: E402
from tests.acceptance_net_support import (  # noqa: E402
    assert_matches_baseline,
    dump_actual,
    mask_text,
    text_fingerprint,
)
from tests.risk_fixture_helpers import standard_risk_payload  # noqa: E402

FIXED_REPORT_DATE = _dt.date(2026, 1, 15)

DOCUMENTS = {
    "risikoprofil": "/mandates/{mandate}/reports/risikoprofil.pdf",
    "vertrag": "/mandates/{mandate}/reports/vertrag.pdf",
    "protokoll": "/mandates/{mandate}/reports/protokoll.pdf",
}


# PK-33f (A1197e P3-7): Protokoll MIT Kenntnisabschnitt -- zweites Mandat mit
# fester Soll-Allokation (ohne Optimierer, plattformgleich) und Risikoprofil ohne
# dokumentierte Kenntnisse. Anteile: Aktien 73.53 / Immobilien 10.64 /
# Obligationen 10.20 / Alternative (Gold) 3.00 / Liquiditaet 2.63 -> 100.0 %.
KNOWLEDGE_DOCUMENT = ("protokoll_kenntnis", "/mandates/{mandate}/reports/protokoll.pdf")
KNOWLEDGE_SLEEVES = (
    ("Aktien", "Aktien Schweiz", 3676), ("Aktien", "Aktien Welt", 3677),
    ("Immobilien", "Immobilien Schweiz", 1064), ("Obligationen", "Obligationen CHF", 1020),
    ("Alternative", "Gold / Rohstoffe", 300), ("Liquidität", "Geldmarktfonds", 263),
)


def _seed_knowledge_case(client, factory, mandate: str) -> None:
    import json as _json

    from models.allocation import TargetAllocation
    from models.allocation import OptimizerPolicy
    from tests.acceptance_net_install import ADVISOR_ID

    created = client.post(f"/mandates/{mandate}/risk-assessments", json=standard_risk_payload())
    assert created.status_code == 201, created.text
    with factory() as session:
        policy = session.query(OptimizerPolicy).order_by(OptimizerPolicy.id).first()
        buckets = {"Aktien": 0, "Obligationen": 0, "Immobilien": 0, "Alternative": 0, "Liquidität": 0}
        for klass, _sub, bps in KNOWLEDGE_SLEEVES:
            buckets[klass] += bps
        session.add(TargetAllocation(
            id="00000000-0000-4000-8000-00000000a197", mandate_id=mandate, version=1, is_current=1,
            target_equities_bps=buckets["Aktien"], target_bonds_bps=buckets["Obligationen"],
            target_real_estate_bps=buckets["Immobilien"], target_alternatives_bps=buckets["Alternative"],
            target_liquidity_bps=buckets["Liquidität"],
            band_equities_min_bps=6000, band_equities_max_bps=8000, band_bonds_min_bps=500,
            band_bonds_max_bps=2000, band_real_estate_min_bps=500, band_real_estate_max_bps=1500,
            band_alternatives_min_bps=0, band_alternatives_max_bps=1000, band_liquidity_min_bps=0,
            band_liquidity_max_bps=1000,
            sub_allocations_json=_json.dumps([
                {"asset_class": klass, "sub_asset_class": sub, "target_weight_bps": bps}
                for klass, sub, bps in KNOWLEDGE_SLEEVES]),
            based_on_assessment_id=created.json()["id"], policy_id=policy.id, set_by=ADVISOR_ID,
            set_at="2026-01-15T09:00:00Z", created_at="2026-01-15T09:00:00Z",
            updated_at="2026-01-15T09:00:00Z"))
        session.commit()


class _FixedDate(_dt.date):
    @classmethod
    def today(cls):  # noqa: D401 - festes Berichtsdatum
        return cls(FIXED_REPORT_DATE.year, FIXED_REPORT_DATE.month, FIXED_REPORT_DATE.day)


def _page_texts(pdf_bytes: bytes) -> list[str]:
    pypdf = pytest.importorskip("pypdf")
    reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
    return [page.extract_text() or "" for page in reader.pages]


@pytest.fixture(scope="module")
def pdf_texts(tmp_path_factory) -> dict[str, list[str]]:
    import routers.pdf_reports as pdf_reports

    texts: dict[str, list[str]] = {}
    db_file = tmp_path_factory.mktemp("acceptance-pdf") / "fresh.db"
    with advisory_scenario(db_file) as (client, _factory, ids), pytest.MonkeyPatch.context() as mp:
        mp.setattr(pdf_reports, "date", _FixedDate)
        mandate = ids["advisory"]
        created = client.post(f"/mandates/{mandate}/risk-assessments", json=standard_risk_payload())
        assert created.status_code == 201, created.text
        for name, url in DOCUMENTS.items():
            response = client.get(url.format(mandate=mandate))
            assert response.status_code == 200, (name, response.status_code, response.text[:300])
            assert response.content[:5] == b"%PDF-"
            texts[name] = _page_texts(response.content)
        _seed_knowledge_case(client, _factory, ids["aggressive"])
        name, url = KNOWLEDGE_DOCUMENT
        response = client.get(url.format(mandate=ids["aggressive"]))
        assert response.status_code == 200, (name, response.status_code, response.text[:300])
        texts[name] = _page_texts(response.content)
    for name, pages in texts.items():
        dump_actual(f"pdf_text/{name}.txt", "\n\n=== Seite ===\n\n".join(mask_text(p) for p in pages))
    return texts


def test_pdf_protocol_carries_the_knowledge_section(pdf_texts):
    """Der Basiswert deckt den Kenntnisabschnitt (Lehre A1182e): Zeilen nach der
    Hausregel, Summe 100.0 %."""
    import re

    text = " ".join(" ".join(p.split()) for p in pdf_texts[KNOWLEDGE_DOCUMENT[0]])
    shares = re.findall(r"Anlageklasse ([^(]+?) \((\d+\.\d) % der Strategie\)", text)
    assert shares == [("Aktien", "73.5"), ("Immobilien", "10.7"), ("Obligationen", "10.2"),
                      ("Alternative Anlagen – Edelmetalle", "3.0"), ("Liquidität – Geldmarktprodukte", "2.6")], text
    assert "Kenntnis" not in " ".join(" ".join(p.split()) for p in pdf_texts["protokoll"])


def test_pdf_page_texts_match_baseline(pdf_texts):
    assert_matches_baseline("pdf_text_ch.json", {
        name: {"pages": len(pages), "page_text": [text_fingerprint(p) for p in pages]}
        for name, pages in pdf_texts.items()
    })


def test_pdf_text_extraction_is_deterministic(pdf_texts, tmp_path):
    # Zweiter Lauf auf einer zweiten frischen Installation: gleiche Fingerprints.
    import routers.pdf_reports as pdf_reports

    with advisory_scenario(tmp_path / "second.db") as (client, _factory, ids), pytest.MonkeyPatch.context() as mp:
        mp.setattr(pdf_reports, "date", _FixedDate)
        mandate = ids["advisory"]
        assert client.post(f"/mandates/{mandate}/risk-assessments", json=standard_risk_payload()).status_code == 201
        second = {
            name: [text_fingerprint(p) for p in _page_texts(client.get(url.format(mandate=mandate)).content)]
            for name, url in DOCUMENTS.items()
        }
        _seed_knowledge_case(client, _factory, ids["aggressive"])
        name, url = KNOWLEDGE_DOCUMENT
        second[name] = [text_fingerprint(p) for p in
                        _page_texts(client.get(url.format(mandate=ids["aggressive"])).content)]
    first = {name: [text_fingerprint(p) for p in pages] for name, pages in pdf_texts.items()}
    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)
