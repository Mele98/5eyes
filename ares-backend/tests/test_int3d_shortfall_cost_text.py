"""[INT] 3d (#1159 x #1156): Fehlbetrags-Notiz nennt die Kostenbasis im Klartext.

Befund: ``core.goal_metric_contract.goal_shortfall_note`` druckte dem Kunden
(Advisory-PDF Zieltabelle, App/Reporting ``shortfall_note``) «Kostenbasis:
mandate_cost_basis_v1» bzw. den Vereinbarungs-Hash. Jetzt steht dort das Label
der Prognose-Kostenbasis (core.fee_agreement, beim Lauf eingefroren als
``cost_basis_label``), fuer aeltere Snapshots der Klartext je Status und ohne
Kostenangabe «vor Mandatsgebühren (Lauf vor Einführung der Kostenbasis
berechnet)» (= Altlauf-Label von #1159).

Waechter: keine interne Kennung (``*_v<n>``, snake_case), kein Hash (Hex ab 16
Zeichen) in der Notiz -- in allen Varianten; die Kanaele (Advisory-Report-
Payload, PDF-Zieltabelle) rufen genau diese Funktion.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from core.fee_agreement import (
    FORECAST_COST_GROSS,
    FORECAST_COST_NET,
    forecast_cost_basis,
    legacy_forecast_cost_basis,
)
from core.goal_metric_contract import (
    GOAL_SHORTFALL_COST_TEXT_GROSS,
    GOAL_SHORTFALL_COST_TEXT_LEGACY,
    GOAL_SHORTFALL_COST_TEXT_NET,
    build_goal_shortfall_snapshot,
    goal_shortfall_entries,
    goal_shortfall_note,
)
from services.goal_analysis_snapshot import goal_shortfall_snapshot_json

_FEE_JSON = (
    '{"default_advisory_fee_bps": 100, "custody_fee_bps": 20, "not_applicable": '
    '["management_fee_bps", "platform_fee_bps", "onboarding_fee_bps", "entry_fee_bps"]}'
)
_INTERNAL = re.compile(r"\b\w+_v\d+\b|\b[0-9a-f]{16,}\b|\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b")
_ROW = {"goal_id": "g1", "label": "Haus", "rank": 1, "value_mode": "real",
        "evaluation_status": "evaluated", "pessimistic_shortfall_rappen": 5_000_00}


def _note_for(cost_basis):
    mc = {"model_basis": {"return_measure": "gross_twr_pre_rebalancing_cost"}, "simulations": 10, "seed": 1}
    if cost_basis is not None:
        mc["cost_basis"] = cost_basis
    raw = goal_shortfall_snapshot_json([dict(_ROW)], mc, currency="CHF", as_of="2026-12-25")
    return goal_shortfall_note(goal_shortfall_entries(raw).values())


@pytest.mark.parametrize("vat,origin", [
    ({"liable": True, "rate_bps": 810}, None),
    ({"liable": False}, "agreed_mandate"),
    (None, None),
])
def test_note_uses_the_forecast_label_never_the_identifier(vat, origin):
    basis = forecast_cost_basis(_FEE_JSON, vat, fee_origin=origin)
    assert basis["status"] == FORECAST_COST_NET
    note = _note_for(basis)
    assert f"Kostenbasis: {basis['label'].rstrip('.')}." in note, note
    assert basis["version"] not in note and basis["fee_agreement_sha256"] not in note
    assert not _INTERNAL.findall(note), _INTERNAL.findall(note)


def test_legacy_run_reads_gross_before_cost_basis():
    legacy = legacy_forecast_cost_basis()
    assert legacy["status"] == FORECAST_COST_GROSS
    assert legacy["label"] == GOAL_SHORTFALL_COST_TEXT_LEGACY  # dieselbe Quelle wie die Prognose
    for cost in (legacy, None):
        note = _note_for(cost)
        assert f"Kostenbasis: {GOAL_SHORTFALL_COST_TEXT_LEGACY}." in note, note
        assert not _INTERNAL.findall(note), _INTERNAL.findall(note)


def test_older_snapshot_without_label_uses_plain_status_text():
    for status, text in ((FORECAST_COST_NET, GOAL_SHORTFALL_COST_TEXT_NET),
                         (FORECAST_COST_GROSS, GOAL_SHORTFALL_COST_TEXT_GROSS)):
        snap = build_goal_shortfall_snapshot(
            [dict(_ROW)], currency="CHF", as_of="2026-12-23",
            model_basis={"cost_basis_id": "mandate_cost_basis_v1", "cost_basis": status, "fee_basis": "ab" * 32})
        note = goal_shortfall_note(goal_shortfall_entries(json.dumps(snap)).values())
        assert f"Kostenbasis: {text}." in note, note
        assert not _INTERNAL.findall(note), _INTERNAL.findall(note)
    # Netto-Klartext ohne Etikett = Prognose-Kopf ohne belegte Herkunft (eine
    # Quelle; H-340 C-H340-05: keine Vereinbarung behauptet).
    from core.fee_agreement import forecast_cost_head
    assert GOAL_SHORTFALL_COST_TEXT_NET == forecast_cost_head(None)
    assert "Vereinbarung" not in GOAL_SHORTFALL_COST_TEXT_NET


def test_channels_use_the_single_note_function():
    backend = Path(__file__).resolve().parents[1]
    for rel in ("services/advisory_report.py", "services/pdf/components/ziele_table.py"):
        src = (backend / rel).read_text(encoding="utf-8")
        assert "goal_shortfall_note(" in src, rel
        assert "cost_basis_id" not in src, rel
