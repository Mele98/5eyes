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
from tests.stress_fx_helpers import IDENTITY_FX

STRESS_RECOVERY_LABEL = "Erholungsdauer des Referenzereignisses (Markt)"
STRESS_RECOVERY_BASIS = "reference_event_market"
STRESS_RECOVERY_SHORT_LABEL = "Erholung (Mt.)"  # H-317 (G5): PDF-Spaltenkopf

CASH = {"equities": 0, "bonds": 0, "real_estate": 0, "alternatives": 0, "liquidity": 10000}
EQUITY = {"equities": 10000, "bonds": 0, "real_estate": 0, "alternatives": 0, "liquidity": 0}


def _scenario(weights, sid="dotcom_2000_2002"):
    return next(s for s in compute_stress_for_weights(weights, IDENTITY_FX) if s["id"] == sid)


def test_label_is_reference_event_market():
    assert getattr(_bs, "STRESS_RECOVERY_LABEL", None) == STRESS_RECOVERY_LABEL
    assert getattr(_bs, "STRESS_RECOVERY_BASIS", None) == STRESS_RECOVERY_BASIS


def test_no_loss_portfolio_has_no_recovery_months():
    cash = _scenario(CASH)
    assert cash["max_drawdown_bps"] == 0
    assert cash["recovery_months"] is None
    assert cash.get("recovery_basis") == STRESS_RECOVERY_BASIS


def test_loss_portfolio_keeps_reference_event_recovery():
    # D1-8 (H-328 P1-1): Katalogwert nur aus einer Gesamtrendite-Reihe (Covid 2020: 5 Mt.).
    eq = _scenario(EQUITY, "covid_2020")
    assert eq["max_drawdown_bps"] > 0
    assert eq["recovery_months"] == 5
    assert eq.get("recovery_basis") == STRESS_RECOVERY_BASIS
    # Dotcom: nur Kursindex belegt (Tief 9.10.2002 bis 22.11.2006, 49 Mt.) -> nicht berechnet
    dotcom = _scenario(EQUITY)
    assert dotcom["max_drawdown_bps"] > 0 and dotcom["recovery_months"] is None
    assert (dotcom["recovery_status"], dotcom["recovery_text"]) == ("not_computed", "nicht berechnet")


def _texts(table) -> list[str]:
    out = []
    for row in table._cellvalues:
        for cell in row:
            out.append(str(getattr(cell, "text", cell)))
    return out


def test_depotcheck_stress_table_header_and_dash():
    from services.pdf.components.stress_table import make_stress_table

    texts = _texts(make_stress_table([_scenario(CASH), _scenario(EQUITY, "covid_2020")]))
    blob = "\n".join(texts)
    # H-317 (G5): PDF-Kopf kurz, Definition im Hinweis zur Datengrundlage.
    assert STRESS_RECOVERY_SHORT_LABEL in blob
    assert "5 Mt." in blob  # Aktien-Portfolio: Marktwert des Referenzereignisses (Gesamtrendite)
    # Liquiditaets-Portfolio: «nicht anwendbar» (H-294), keine Katalogzahl
    cash_row = texts[5:10]
    assert any("nicht anwendbar" in t for t in cash_row[-1:]), cash_row
    assert not any("Mt." in t for t in cash_row), cash_row


def test_advisory_report_stress_table_header_and_dash():
    from services.pdf.documents import advisory_report as ar

    styles = ar.make_advisory_styles()
    _stress_replay_table = ar._stress_replay_table
    texts = _texts(_stress_replay_table([_scenario(CASH)], styles))
    assert any(STRESS_RECOVERY_SHORT_LABEL in t for t in texts[:5]), texts[:5]  # H-317 (G5)
    assert texts[5 + 3].strip() == "nicht anwendbar", texts  # H-294


def test_app_stress_table_names_reference_event():
    from tests.monolith_source import read_monolith_bundle

    html = read_monolith_bundle()
    start = html.index("function dcRenderStressReplays(")
    body = html[start:html.index("\n}\n", start)]
    assert ">Erholungsdauer des Referenzereignisses (Markt)</th>" in body
    assert ">Recovery</th>" not in body
    # H-294: Anzeige aus dem Server-Text (recovery_text), siehe unten.


# --- H-294 (Codex-Audit, D6): nie «0 Monate», Status statt Strich ----------
NOT_APPLICABLE = "nicht anwendbar"
NOT_RECOVERED = "bis Stichtag nicht erholt"


def test_h294_engine_names_status_event_resolution_and_source():
    cash, eq = _scenario(CASH), _scenario(EQUITY, "covid_2020")
    assert (cash.get("recovery_status"), cash.get("recovery_text")) == ("not_applicable", NOT_APPLICABLE)
    assert (eq.get("recovery_status"), eq.get("recovery_text")) == ("recovered", "5 Mt.")  # D1-8: Gesamtrendite
    ref = eq.get("recovery_reference") or {}
    assert ref.get("event") == eq["label"]
    assert ref.get("resolution") == "monthly" and ref.get("source") == "ares_stress_catalog"


def test_h294_unobserved_recovery_is_not_zero_months(monkeypatch):
    import copy

    catalog = copy.deepcopy(_bs._SCENARIOS)
    for s in catalog:
        s["recovery_months"] = None if s["id"] == "dotcom_2000_2002" else 0
        s["recovery_basis"] = "total_return"  # D1-8: sonst «nicht berechnet» (eigener Test)
    monkeypatch.setattr(_bs, "_SCENARIOS", catalog)
    for s in compute_stress_for_weights(EQUITY, IDENTITY_FX):
        assert s["recovery_status"] == "not_recovered", s
        assert s["recovery_text"] == NOT_RECOVERED
        assert s["recovery_months"] is None


def test_h294_pdf_tables_never_show_zero_months_and_name_source():
    from services.pdf.components.stress_table import make_stress_table
    from services.pdf.documents import advisory_report as ar

    rows = [
        {"label": "A", "period": "p", "cumulative_return_bps": 0, "max_drawdown_bps": 0,
         "recovery_months": 0},
        {"label": "B", "period": "p", "cumulative_return_bps": -900, "max_drawdown_bps": 900,
         "recovery_months": None},
        {"label": "C", "period": "p", "cumulative_return_bps": -900, "max_drawdown_bps": 900,
         "recovery_months": 0},
    ]
    for texts in (_texts(make_stress_table(rows)),
                  _texts(ar._stress_replay_table(rows, ar.make_advisory_styles()))):
        blob = "\n".join(texts)
        assert "0 Mt." not in blob
        assert NOT_APPLICABLE in blob and blob.count(NOT_RECOVERED) == 2
        # H-317 (G5): Kopf «Erholung (Mt.)»; Quelle und Einheit stehen in der Definition
        # des Hinweises zur Datengrundlage, den beide PDFs bei der Tabelle zeigen.
        assert STRESS_RECOVERY_SHORT_LABEL in blob
    from core.customer_terms import STRESS_RECOVERY_DEFINITION, stress_source_note
    from core.stress_catalog import STRESS_CATALOG, STRESS_CATALOG_PROXY_NAMES

    note = stress_source_note(STRESS_CATALOG, STRESS_CATALOG_PROXY_NAMES)
    assert STRESS_RECOVERY_DEFINITION in note
    assert "Quelle: Ares-Szenariokatalog" in note and "in Monaten" in note


def test_h294_app_shows_server_recovery_text():
    from tests.monolith_source import read_monolith_bundle

    html = read_monolith_bundle()
    start = html.index("function dcRenderStressReplays(")
    body = html[start:html.index("\n}\n", start)]
    assert "s.recovery_text" in body and "' Mt.'" not in body
    assert "stress.recovery_detail" in body
