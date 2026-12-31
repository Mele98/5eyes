"""H-306 AUD-BT-11: Stress-Szenarien nennen die Waehrungsbasis ihrer Zahlen.

Befund: Ein EUR-Mandat erhielt exakt dieselben Stresszahlen wie ein CHF-Mandat,
ohne Waehrungsangabe -- im Beratungsbericht direkt neben einem in EUR
umgerechneten Backtest. Die Katalogwerte sind Marktrenditen der
Referenzindizes in deren Lokalwaehrung und werden nicht umgerechnet (die
Rechnung bleibt unveraendert, Umrechnung waere ein Rechenkern-Thema). Jetzt:
API (``reference_currency``, ``scenario_return_currency``,
``currency_converted``, ``currency_note``), App, Beratungsbericht (JSON/PDF)
und Depotcheck-PDF sagen das ausdruecklich.

H-306 Rest 1: Die Zahlen werden inzwischen mit den Kursen des Stresszeitraums
in die Referenzwaehrung umgerechnet (Orakel: tests/test_h306_bt_rest.py); der
Hinweis nennt das. Die Kanalproben hier bleiben.
"""
from __future__ import annotations

import inspect

from models.mandates import Mandate
from tests.stress_fx_helpers import CHF_BOND_CUSTOMER_REASONS, seed_flat_stress_fx  # h357b
from tests.test_h292_bt01_backtest_fx import _mandate, sf  # noqa: F401

BAL = {"equities": 4500, "bonds": 3500, "real_estate": 1000, "alternatives": 500, "liquidity": 500}
# d1chf2 (H-354 P2-D): ohne Obligationen (CHF-Obligationen = Anleihen Schweiz)
BAL_FX = {"equities": 8000, "bonds": 0, "real_estate": 1000, "alternatives": 500, "liquidity": 500}
EUR_NOTE = ("Szenariorenditen in EUR: Katalogwerte (Aktien, Obligationen, Immobilien und Alternative "
            "Anlagen in USD, Liquidität in CHF) mit den Wechselkursen des Stresszeitraums (Kurs zu Beginn "
            "und Ende jeder Phase) in EUR umgerechnet, Währungsrisiko ungesichert.")


def _full_note(note: str) -> str:
    # H-317: der Hinweis traegt danach die Datengrundlage (Proxy je Anlageklasse,
    # Sekundaerquellen, Erholungsdefinition) -- eine Quelle fuer alle Kanaele.
    # H-317b: gegliedert («Was gezeigt wird», «Datengrundlage», «Wechselkurse»,
    # «Grenzen»); flache Tageskurse tragen jedes Szenario (Quelle: Tagesreihe).
    from core.customer_terms import STRESS_NOTE_BULLET, stress_note
    from core.stress_catalog import STRESS_CATALOG, STRESS_CATALOG_CURRENCY, STRESS_CATALOG_PROXY_NAMES

    full = stress_note("EUR", STRESS_CATALOG_CURRENCY, STRESS_CATALOG, STRESS_CATALOG_PROXY_NAMES, (),
                       [(sc["label"], "daily") for sc in STRESS_CATALOG])
    assert full.startswith("Was gezeigt wird\n" + STRESS_NOTE_BULLET + note + "\n")
    return full


def test_api_declares_currency_basis_and_numbers_stay_unchanged(sf):  # noqa: F811
    from services.backtest_stress import compute_stress_replays

    from services.backtest_stress import StressFx, compute_stress_bundle

    mid = _mandate(sf, weights=BAL_FX)
    with sf() as s:
        seed_flat_stress_fx(s)
        s.commit()
        mandate = s.get(Mandate, mid)
        chf = compute_stress_replays(s, mandate)
        chf_bonds = compute_stress_bundle(BAL, StressFx(s, "CHF"))
        mandate.base_currency = "EUR"  # gleiche Gewichte, Referenzwaehrung EUR
        eur = compute_stress_replays(s, mandate)
        eur_bonds = compute_stress_bundle(BAL, StressFx(s, "EUR"))
    # Flache Kurse (1 USD = 1 EUR = 1 CHF): keine Waehrungswirkung, gleiche Zahlen.
    assert len(chf["scenarios"]) == 5
    assert [x["cumulative_return_bps"] for x in chf["scenarios"]] == [
        x["cumulative_return_bps"] for x in eur["scenarios"]]
    # d1chf2: mit Obligationen unterscheidet sich CHF nur um die Anleihenzelle 2022:
    # 35 % x (Anleihen Schweiz -12.10 % - Katalog -13.01 %) = +31.85 bp.
    # d1chf3 (H-354 B-1): 2008/09 und Covid mit der Modellreihe Obligationen Schweiz;
    # h357b: ohne Freigabe im Kundenkanal nicht berechnet (Modell nicht freigegeben).
    assert [x["id"] for x in chf_bonds["scenarios"]] == ["bonds_crash_2022"]
    assert {u["id"]: u["reason_code"] for u in chf_bonds["unavailable_scenarios"]} == CHF_BOND_CUSTOMER_REASONS
    c22 = chf_bonds["scenarios"][-1]
    e22 = next(x for x in eur_bonds["scenarios"] if x["id"] == "bonds_crash_2022")
    assert c22["id"] == "bonds_crash_2022" and len(eur_bonds["scenarios"]) == 5
    assert abs(c22["cumulative_return_bps"] - e22["cumulative_return_bps"] - 31.85) <= 1
    assert eur["reference_currency"] == "EUR" and chf["reference_currency"] == "CHF"
    assert eur["scenario_return_currency"] == "reference_currency_unhedged"
    assert eur["currency_converted"] is True
    assert eur["currency_note"] == _full_note(EUR_NOTE)
    assert "Alternative: Gold als Ersatzreihe" in eur["currency_note"]


def test_advisory_report_payload_and_pdf_carry_the_note(sf, monkeypatch):  # noqa: F811
    from services import advisory_report as ar
    from services.pdf.documents import advisory_report as ar_pdf

    monkeypatch.setattr(ar, "backtest_customer_release", lambda: True)
    monkeypatch.setattr(ar, "_cached_projection_gate", lambda db, m: None)
    monkeypatch.setattr(ar, "_allocation_projection_hidden", lambda db, m: False)
    eur_id = _mandate(sf, weights=BAL, base_currency="EUR")
    with sf() as s:
        seed_flat_stress_fx(s)
        s.commit()
        payload = ar._build_stress_replay(s, s.get(Mandate, eur_id))
    assert payload["currency_note"] == _full_note(EUR_NOTE) and payload["reference_currency"] == "EUR"
    flows = ar_pdf._build_stress_replay_flowables(payload, ar_pdf.make_advisory_styles())
    blob = " ".join(str(getattr(f, "text", "")) for f in flows)
    assert "in EUR umgerechnet, Währungsrisiko ungesichert" in blob
    assert "Alternative: Gold als Ersatzreihe" in blob and "Sekundärquelle" in blob  # H-317


def test_depotcheck_pdf_and_app_show_the_note():
    from services.pdf.documents import depotcheck
    from tests.monolith_source import read_monolith_bundle

    assert "data.stress_currency_note or stress_legacy_local_note(ctx.base_currency)" in inspect.getsource(
        depotcheck)
    html = read_monolith_bundle()
    start = html.index("function dcRenderStressReplays(")
    body = html[start:html.index("\n}\n", start)]
    assert "btStressCcy(stress)" in body
    from pathlib import Path

    view = (Path(__file__).resolve().parents[2] / "ares-desktop/frontend/backtest-view.js").read_text(
        encoding="utf-8")
    assert "stress.currency_note" in view
