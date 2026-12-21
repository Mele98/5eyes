"""H-292 BT-15 / Entscheid D6: Stress-Replay «Erholung».

Die Monatszahl war ein fester Katalogwert je Szenario und hing nicht vom
Portfolio ab: 100 % Liquiditaet ohne Verlust zeigte «Erholung 56 Mt.».
Die Zahl wird nicht aus dem Portfoliopfad gerechnet, also heisst die Spalte
«Erholungsdauer des Referenzereignisses (Markt)», und ein Portfolio ohne
Verlust im Szenario zeigt «—».
"""
from __future__ import annotations

from services import backtest_stress as _bs
from services.backtest_stress import compute_stress_for_weights

STRESS_RECOVERY_LABEL = "Erholungsdauer des Referenzereignisses (Markt)"
STRESS_RECOVERY_BASIS = "reference_event_market"

CASH = {"equities": 0, "bonds": 0, "real_estate": 0, "alternatives": 0, "liquidity": 10000}
EQUITY = {"equities": 10000, "bonds": 0, "real_estate": 0, "alternatives": 0, "liquidity": 0}


def _scenario(weights, sid="dotcom_2000_2002"):
    return next(s for s in compute_stress_for_weights(weights) if s["id"] == sid)


def test_label_is_reference_event_market():
    assert getattr(_bs, "STRESS_RECOVERY_LABEL", None) == STRESS_RECOVERY_LABEL
    assert getattr(_bs, "STRESS_RECOVERY_BASIS", None) == STRESS_RECOVERY_BASIS


def test_no_loss_portfolio_has_no_recovery_months():
    cash = _scenario(CASH)
    assert cash["max_drawdown_bps"] == 0
    assert cash["recovery_months"] is None
    assert cash.get("recovery_basis") == STRESS_RECOVERY_BASIS


def test_loss_portfolio_keeps_reference_event_recovery():
    eq = _scenario(EQUITY)
    assert eq["max_drawdown_bps"] > 0
    assert eq["recovery_months"] == 56
    assert eq.get("recovery_basis") == STRESS_RECOVERY_BASIS


def _texts(table) -> list[str]:
    out = []
    for row in table._cellvalues:
        for cell in row:
            out.append(str(getattr(cell, "text", cell)))
    return out


def test_depotcheck_stress_table_header_and_dash():
    from services.pdf.components.stress_table import make_stress_table

    texts = _texts(make_stress_table([_scenario(CASH), _scenario(EQUITY)]))
    blob = "\n".join(texts)
    assert STRESS_RECOVERY_LABEL in blob
    assert "56 Mt." in blob  # Aktien-Portfolio: Marktwert des Referenzereignisses
    # Liquiditaets-Portfolio: «—», keine Katalogzahl
    cash_row = texts[5:10]
    assert any("—" in t for t in cash_row[-1:]), cash_row
    assert not any("Mt." in t for t in cash_row), cash_row


def test_advisory_report_stress_table_header_and_dash():
    from services.pdf.documents import advisory_report as ar

    styles = ar.make_advisory_styles()
    _stress_replay_table = ar._stress_replay_table
    texts = _texts(_stress_replay_table([_scenario(CASH)], styles))
    assert any(STRESS_RECOVERY_LABEL in t for t in texts[:5]), texts[:5]
    assert texts[5 + 3].strip() == "—", texts


def test_app_stress_table_names_reference_event():
    from tests.monolith_source import read_monolith_bundle

    html = read_monolith_bundle()
    start = html.index("function dcRenderStressReplays(")
    body = html[start:html.index("\n}\n", start)]
    assert ">Erholungsdauer des Referenzereignisses (Markt)</th>" in body
    assert ">Recovery</th>" not in body
    # null -> «—» (bestehende Anzeige-Logik)
    assert "(s.recovery_months ? s.recovery_months + ' Mt.' : '—')" in body
