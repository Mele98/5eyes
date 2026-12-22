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
    assert "Bewertungsstichtag 22.12.2026, Bestandsstichtag 31.01.2019, Prüfsumme abcdef01." in flat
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
    ist = flat.index("Ihr heutiges Depot"), flat.index("Befund"), flat.index("Vorschlag: Hauptanlageklassen")
    assert list(ist) == sorted(ist), ist  # heutiges Depot -> Befund -> Vorschlag
    first = next(p for p in pages if "Ihr heutiges Depot Bewertung" in p)
    assert "CHF 2'000'000" in first and "70.0 %" in first and "74.7 %" in first and "-4.7 Pp" in first
    assert "0.31 % (belegt für 40.0 % des Depots)" in first
    klumpen = next(p for p in pages if "Klumpenrisiken im heutigen Depot" in p)
    assert "TOP-POSITIONEN 4038 Erhöhte Konzentration" in klumpen
    assert "Familienholding AG Namenaktie" in klumpen and "60.0 %" in klumpen and "nicht belegt" in klumpen
    assert "Produktdaten für 40.0 % des Depots" in klumpen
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
    assert "Kontokorrent USD Liquidität 22.12.2026 USD 20'000 0.8800 CHF 17'600 bewertet" in flat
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

