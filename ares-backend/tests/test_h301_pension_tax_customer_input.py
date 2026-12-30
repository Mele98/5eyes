"""H301-01 (Codex H-301, 22.12.2026; Owner-Entscheid 21.12.): Ares ist ein
Rechner, die Kapitalbezugssteuer ist eine Kundeneingabe.

Befund am Pruefstand 8a772b52: 1'000 CHF synthetischer 3a-Bezug ohne
Steuerangabe -> 100 CHF Abzug, Quelle "default" (stiller 10-%-Default).
Jetzt: drei unterscheidbare Zustaende -- fehlend (kein Abzug, Quelle
"nicht_beruecksichtigt", nie "steuerfrei"), explizit 0, expliziter Betrag/Satz.
Derselbe Eingabevertrag fuer Engine (Solver/MC), Reasoning (Bericht/PDF) und
Cashflow-Projektion (IST-Projektion, pension_transfers).
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from services.pension_transfer_ledger import PensionTransferRow
from services.portfolio_engine_pension_positions import (
    build_pension_projection,
    pension_lumpsum_tax_detail,
    pension_payout_view,
)

START = 2026


def _position(**overrides):
    values = dict(
        id="p1", label="3a Konto", position_type="Vorsorge", assignment="Anderes Vermögen",
        current_value_rappen=100_000, currency="CHF", pension_type="Säule 3a", pension_vehicle=None,
        pension_interest_rate_bps=None, pension_maturity_value_rappen=None, pension_maturity_date=None,
        pension_retirement_age=None, pension_payout_form=None, liquidity_available_from=f"{START + 2}-06-30",
        pension_lumpsum_tax_rappen=None, pension_lumpsum_tax_bps=None, is_active=1, deleted_at=None,
    )
    values.update(overrides)
    return SimpleNamespace(**values)


@pytest.mark.parametrize("pension_type", ["Säule 3a", "Freizügigkeit", "BVG", "Säule 3b"])
def test_missing_tax_input_deducts_nothing_and_says_not_considered(pension_type):
    tax, source, text = pension_lumpsum_tax_detail(SimpleNamespace(pension_type=pension_type), 100_000)
    assert (tax, source) == (0, "nicht_beruecksichtigt")
    assert text == "Kapitalbezugssteuer nicht berücksichtigt (keine Angabe)"
    assert "steuerfrei" not in source and "steuerfrei" not in text.lower()


def test_three_states_stay_distinguishable():
    missing = pension_lumpsum_tax_detail(SimpleNamespace(pension_type="Säule 3a"), 100_000)
    zero_amount = pension_lumpsum_tax_detail(
        SimpleNamespace(pension_type="Säule 3a", pension_lumpsum_tax_rappen=0), 100_000)
    zero_rate = pension_lumpsum_tax_detail(
        SimpleNamespace(pension_type="Säule 3a", pension_lumpsum_tax_bps=0), 100_000)
    amount = pension_lumpsum_tax_detail(
        SimpleNamespace(pension_type="Säule 3a", pension_lumpsum_tax_rappen=123), 100_000)
    rate = pension_lumpsum_tax_detail(
        SimpleNamespace(pension_type="Säule 3a", pension_lumpsum_tax_bps=650), 100_000)
    assert missing[:2] == (0, "nicht_beruecksichtigt")
    assert zero_amount[:2] == (0, "erfasst_betrag")
    assert zero_rate[:2] == (0, "erfasst_satz")
    assert amount[:2] == (123, "erfasst_betrag")
    assert rate[:2] == (6_500, "erfasst_satz")
    assert len({missing[1], zero_amount[1], zero_rate[1]}) == 3


def test_engine_ledger_and_reasoning_without_tax_input():
    projection = build_pension_projection(
        [_position()], [], start_year=START, horizon_years=5,
        value_of=lambda p: int(p.current_value_rappen),
    )
    (row,) = projection.ledger.rows
    assert row.gross_withdrawal_rappen == row.net_advisory_inflow_rappen == 100_000
    assert row.lumpsum_tax_rappen == 0
    assert (row.tax_source, row.tax_provenance) == ("nicht_beruecksichtigt", "unavailable")
    assert projection.payout_series_rappen[2] == 100_000
    note = " ".join(projection.notes)
    assert "Kapitalbezugssteuer nicht berücksichtigt (keine Angabe)" in note
    assert "Default 10" not in note and "defensiv" not in note


def test_recorded_tax_still_applies_in_engine():
    projection = build_pension_projection(
        [_position(pension_lumpsum_tax_rappen=7_000)], [], start_year=START, horizon_years=5,
        value_of=lambda p: int(p.current_value_rappen),
    )
    (row,) = projection.ledger.rows
    assert (row.lumpsum_tax_rappen, row.net_advisory_inflow_rappen, row.tax_source) == (7_000, 93_000, "erfasst_betrag")


def test_cashflow_projection_transfers_carry_the_same_source():
    """IST-Projektion/Cashflow-API lesen pension_transfers aus demselben Ledger."""
    view = pension_payout_view([0] * 5, [_position()], [], start_year=START)
    (transfer,) = view.transfers
    assert transfer["tax_source"] == "nicht_beruecksichtigt"
    assert transfer["lumpsum_tax_rappen"] == 0
    assert transfer["net_advisory_inflow_rappen"] == transfer["gross_withdrawal_rappen"] == 100_000
    assert view.pension_payout_series_rappen[2] == 100_000


def test_archived_default_rows_stay_readable():
    """Archive vor H301-01 (Quelle "default", 10 %) werden nicht umgedeutet."""
    row = PensionTransferRow(
        source_position_id="p1", source_label="3a", pension_type="Säule 3a", transfer_mode="full",
        origin="auto", linked_inflow_id=None, payout_year=2028, payout_offset=2, within_horizon=True,
        opening_bound_balance_rappen=100_000, projected_bound_balance_rappen=100_000,
        valuation_adjustment_rappen=0, gross_withdrawal_rappen=100_000, lumpsum_tax_rappen=10_000,
        tax_source="default", tax_provenance="inferred", net_advisory_inflow_rappen=90_000,
        closing_bound_balance_rappen=0, recorded_inflow_amount_rappen=None, currency="CHF", fx_basis="CHF",
    )
    assert (row.tax_source, row.lumpsum_tax_rappen) == ("default", 10_000)
