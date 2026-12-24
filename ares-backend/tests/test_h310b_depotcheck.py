"""H-310b (Pruefer B Depotcheck, 24.12.): eigene Regressionen zu den
Koordinator-Entscheiden. Die Durchstiche mit Depot A/B/C/D stehen in den
Pruefer-Proben (docs/audits/reproducers/h310_dc); hier die Regeln selbst.

A1  Transaktionskosten nur auf bewerteter Umschlagsbasis, sonst keine Zahl.
P   Punktband = fixe Liquiditaetsreserve in CHF (+/- CHF 1), eine Regel.
A2  HHI konservativ mit Abdeckung; keine Gewichtsaussage unter 80 %.
5.2 Fremdtitel mit altem Wert: «Wert veraltet», nicht «bewertet».
4.4 Handelsliste: Saldo und Gegenposten unter der Anzeigeschwelle.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from tests.test_h306_dc_rechnung import (  # noqa: E402,F401
    EXT_A,
    HOLD_A,
    _fixed_import_clock,
    _oracle_turnover,
    _seed,
    _snapshot_and_analysis,
    session_factory,
)


# ------------------------------------------------------------------ Punktband
def test_fixed_reserve_is_checked_in_chf_not_in_rounded_bps():
    from core.band_rule import fixed_reserve_in_band, in_band_measured

    reserve = 5_420_280  # CHF 54'202.80
    assert fixed_reserve_in_band(reserve, reserve) is True
    assert fixed_reserve_in_band(reserve + 100, reserve) is True  # +/- CHF 1
    assert fixed_reserve_in_band(reserve - 101, reserve) is False
    # Die Quote entscheidet nicht: 2.63 % vs Band 2.64 % ist mit Betrag im Band ...
    assert in_band_measured(263, 264, 264, current_rappen=reserve, reserve_rappen=reserve) is True
    # ... und exakt 2.64 % ist mit falschem Betrag ausserhalb.
    assert in_band_measured(264, 264, 264, current_rappen=reserve - 50_000, reserve_rappen=reserve) is False
    # Ohne Betrag gilt die strenge bp-Regel (keine 5-bp-Toleranz mehr).
    assert in_band_measured(260, 264, 264) is False
    assert in_band_measured(264, 264, 264) is True


def test_no_bps_tolerance_left_for_the_point_band():
    from core import band_rule

    assert band_rule.FIXED_BAND_ROUNDING_TOLERANCE_BPS == 0
    assert band_rule.FIXED_RESERVE_TOLERANCE_RAPPEN == 100


def test_fixed_reserve_note_names_amounts_and_rule():
    from services.pdf.components.depotcheck_soll import fixed_reserve_notes

    notes = fixed_reserve_notes({"liquidity": {
        "band_fixed_label": "fixe Liquiditätsreserve 2.64 %", "band_fixed_reserve_rappen": 5_420_280,
        "ist_rappen": 5_420_280, "in_band": True}}, "CHF")
    assert len(notes) == 1
    assert "CHF 54'203" in notes[0] and "im Band" in notes[0] and "± CHF 1" in notes[0]


# ------------------------------------------------------------------ A1
def test_cost_disclosure_reads_the_valued_basis_and_finalize_freezes_it(session_factory):
    from services.cost_disclosure import build_cost_disclosure, freeze_cost_disclosure_for_run
    from services.depot_check import _select_latest_run, compute_depot_check

    with session_factory() as s:
        m, adv = _seed(s, HOLD_A, EXT_A)
        expected = _oracle_turnover(s, m, HOLD_A, EXT_A)
        dc_basis = compute_depot_check(s, m)["umschlagsbasis"]
        payload = build_cost_disclosure(s, m)
        import json
        frozen = json.loads(freeze_cost_disclosure_for_run(s, m, _select_latest_run(s, m)))["payload"]
    item = next(i for i in payload["cost_items"] if i["key"] == "initial_transaction_costs")
    frozen_item = next(i for i in frozen["cost_items"] if i["key"] == "initial_transaction_costs")
    assert dc_basis["gehandeltes_volumen_rappen"] == item["basis_rappen"] == frozen_item["basis_rappen"] == expected
    assert item["amount_rappen"] == frozen_item["amount_rappen"] == 273_342  # CHF 2'733.42
    assert frozen["transaction_cost_basis"]["inputs_hash"] == dc_basis["inputs_hash"]


def test_depot_without_itemized_holdings_has_no_figure_even_with_confirmation(session_factory):
    """Depot im Beratungsvermoegen, aber kein Bestand erfasst: keine Zahl,
    auch nicht mit «kein Bestand» (dieselbe Regel wie die Handelsliste)."""
    import json

    from services.cost_disclosure import freeze_cost_disclosure_for_run, transaction_costs_disclosable
    from services.depot_check import _select_latest_run
    from tests.test_h306_dc_rechnung import _foundation

    with session_factory() as s:
        m, _adv = _foundation(s)
        run = _select_latest_run(s, m)
        blocked = json.loads(freeze_cost_disclosure_for_run(s, m, run))["payload"]
        confirmed = json.loads(freeze_cost_disclosure_for_run(
            s, m, run, confirm_no_existing_holdings=True))["payload"]
    for payload in (blocked, confirmed):
        assert transaction_costs_disclosable(payload) is False
        assert payload["transaction_cost_basis"]["grund"] == "bestand_nicht_erfasst"
        assert not [i for i in payload["cost_items"] if i["key"] == "initial_transaction_costs"]


def test_new_money_without_any_depot_is_the_initial_implementation(session_factory):
    import json

    from models.wealth import WealthPosition
    from services.cost_disclosure import freeze_cost_disclosure_for_run, transaction_costs_disclosable
    from services.depot_check import _select_latest_run
    from tests.test_h306_dc_rechnung import _foundation

    with session_factory() as s:
        m, _adv = _foundation(s)
        for wp in s.query(WealthPosition).filter(WealthPosition.client_id == m.client_id,
                                                 WealthPosition.position_type == "Depot").all():
            wp.current_value_rappen = 0
        s.commit()
        run = _select_latest_run(s, m)
        targets = sum(int(p.target_amount_rappen or 0) for p in run.positions) if hasattr(run, "positions") else None
        payload = json.loads(freeze_cost_disclosure_for_run(s, m, run))["payload"]
    assert transaction_costs_disclosable(payload) is True
    assert payload["transaction_cost_basis"]["status"] == "erstumsetzung"
    item = next(i for i in payload["cost_items"] if i["key"] == "initial_transaction_costs")
    assert item["label"] == "Transaktionskosten Erstumsetzung"
    if targets is not None:
        assert item["basis_rappen"] == targets


# ------------------------------------------------------------------ A2
def test_hhi_is_conservative_with_unassigned_as_one_block(session_factory):
    from services.depot_check import compute_depot_check

    with session_factory() as s:
        m, _adv = _seed(s, HOLD_A, EXT_A)
        dc = compute_depot_check(s, m)
    for dim in ("country", "sector", "currency"):
        hhi = dc["concentration_hhi"][dim]
        assigned = (dc.get("concentration_hhi_zugeordnet") or {}).get(dim)
        coverage = (dc.get("concentration_hhi_abdeckung_bps") or {}).get(dim)
        assert coverage is not None and 0 <= coverage <= 10000
        # Eigenes Orakel: HHI ueber das ganze Depot, «nicht zugeordnet» als EIN Block.
        exposure = dc[f"{dim}_exposure_bps"]
        oracle = round(sum((v / 10000) ** 2 for v in exposure.values()) * 10000) if coverage else 0
        assert abs(hhi - oracle) <= 1, (dim, hhi, oracle)
        if assigned is not None and coverage < 10000:
            assert hhi >= round(assigned * (coverage / 10000) ** 2) - 1
    # Depot A hat Titel ohne Laenderdaten: der Block zaehlt mit.
    assert dc["concentration_hhi_abdeckung_bps"]["country"] < 10000


def test_coverage_below_80_percent_suppresses_weight_statements():
    from services.product_exposures import EXPOSURE_STATEMENT_MIN_COVERAGE_BPS, coverage_too_low_note

    assert EXPOSURE_STATEMENT_MIN_COVERAGE_BPS == 8000
    note = coverage_too_low_note("Branchen", 6250)
    assert note.startswith("Branchen: keine Aussage zu Über- oder Untergewichten")
    assert "62.5 %" in note and "80 %" in note


# ------------------------------------------------------------------ 5.2
def test_external_title_with_old_value_is_marked_stale():
    from services.portfolio_data_release_gate import mark_stale_external_values

    rows, notes = mark_stale_external_values(
        [{"label": "Alt", "valuation_date": "2019-06-30"}, {"label": "Neu", "valuation_date": "2026-12-23"}],
        "2026-12-24")
    assert rows[0]["wert_veraltet"] is True and rows[0]["status_text"] == "Wert veraltet (per 30.06.2019)"
    assert "wert_veraltet" not in rows[1]
    assert len(notes) == 1 and notes[0].startswith("Alt: Wert per 30.06.2019")


# ------------------------------------------------------------------ 4.4b
def test_trade_list_saldo_names_the_rows_below_the_threshold():
    from services.portfolio_handoff import trade_list_saldo

    out = trade_list_saldo(
        [{"rebalance_amount_rappen": 1_000}, {"rebalance_amount_rappen": -3_000}],
        [{"product_name": "Immobilien Schweiz", "rebalance_amount_rappen": 1_500},
         {"product_name": "Immobilien Global", "rebalance_amount_rappen": 500}],
        threshold_rappen=10_000, total_value_rappen=100_000)
    assert out["saldo_rappen"] == -2_000
    assert out["unter_schwelle_rappen"] == 2_000
    assert out["rest_rappen"] == 0
    assert [i["product_name"] for i in out["unter_schwelle"]] == ["Immobilien Schweiz", "Immobilien Global"]
