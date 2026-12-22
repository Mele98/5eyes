"""H-306 AUD-BT-11: Stress-Szenarien nennen die Waehrungsbasis ihrer Zahlen.

Befund: Ein EUR-Mandat erhielt exakt dieselben Stresszahlen wie ein CHF-Mandat,
ohne Waehrungsangabe -- im Beratungsbericht direkt neben einem in EUR
umgerechneten Backtest. Die Katalogwerte sind Marktrenditen der
Referenzindizes in deren Lokalwaehrung und werden nicht umgerechnet (die
Rechnung bleibt unveraendert, Umrechnung waere ein Rechenkern-Thema). Jetzt:
API (``reference_currency``, ``scenario_return_currency``,
``currency_converted``, ``currency_note``), App, Beratungsbericht (JSON/PDF)
und Depotcheck-PDF sagen das ausdruecklich.
"""
from __future__ import annotations

import inspect

from models.mandates import Mandate
from tests.test_h292_bt01_backtest_fx import _mandate, sf  # noqa: F401

BAL = {"equities": 4500, "bonds": 3500, "real_estate": 1000, "alternatives": 500, "liquidity": 500}
EUR_NOTE = ("Szenariorenditen in Lokalwährung der Referenzindizes des Ares-Szenariokatalogs, "
            "nicht in EUR umgerechnet; Währungseffekte gegenüber EUR sind nicht enthalten.")


def test_api_declares_currency_basis_and_numbers_stay_unchanged(sf):  # noqa: F811
    from services.backtest_stress import compute_stress_replays

    mid = _mandate(sf, weights=BAL)
    with sf() as s:
        mandate = s.get(Mandate, mid)
        chf = compute_stress_replays(s, mandate)
        mandate.base_currency = "EUR"  # gleiche Gewichte, Referenzwaehrung EUR
        eur = compute_stress_replays(s, mandate)
    assert [x["cumulative_return_bps"] for x in chf["scenarios"]] == [
        x["cumulative_return_bps"] for x in eur["scenarios"]]
    assert eur["reference_currency"] == "EUR" and chf["reference_currency"] == "CHF"
    assert eur["scenario_return_currency"] == "local_index_currency"
    assert eur["currency_converted"] is False
    assert eur["currency_note"] == EUR_NOTE


def test_advisory_report_payload_and_pdf_carry_the_note(sf, monkeypatch):  # noqa: F811
    from services import advisory_report as ar
    from services.pdf.documents import advisory_report as ar_pdf

    monkeypatch.setattr(ar, "backtest_customer_release", lambda: True)
    monkeypatch.setattr(ar, "_cached_projection_gate", lambda db, m: None)
    monkeypatch.setattr(ar, "_allocation_projection_hidden", lambda db, m: False)
    eur_id = _mandate(sf, weights=BAL, base_currency="EUR")
    with sf() as s:
        payload = ar._build_stress_replay(s, s.get(Mandate, eur_id))
    assert payload["currency_note"] == EUR_NOTE and payload["reference_currency"] == "EUR"
    flows = ar_pdf._build_stress_replay_flowables(payload, ar_pdf.make_advisory_styles())
    blob = " ".join(str(getattr(f, "text", "")) for f in flows)
    assert "nicht in EUR umgerechnet" in blob


def test_depotcheck_pdf_and_app_show_the_note():
    from services.pdf.documents import depotcheck
    from tests.monolith_source import read_monolith_bundle

    assert "stress_currency_note(ctx.base_currency)" in inspect.getsource(depotcheck)
    html = read_monolith_bundle()
    start = html.index("function dcRenderStressReplays(")
    body = html[start:html.index("\n}\n", start)]
    assert "btStressCcy(stress)" in body
    from pathlib import Path

    view = (Path(__file__).resolve().parents[2] / "ares-desktop/frontend/backtest-view.js").read_text(
        encoding="utf-8")
    assert "stress.currency_note" in view
