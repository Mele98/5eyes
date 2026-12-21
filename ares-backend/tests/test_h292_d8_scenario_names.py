"""H-292 Entscheid D8: Namen im Kundenbericht.

* Der «A/B-Backtest» rechnet mit Erwartungswerten der Kapitalmarktannahmen,
  nicht mit Historie. Er darf nicht «Backtest» heissen, sondern
  «Szenariovergleich (Erwartungswerte)» (Inhaltsverzeichnis, PDF-Sektion,
  Hinweis bei fehlenden Daten, App-Knopf und Dialog).
* Die «Performance-Attribution» rechnet ebenfalls mit erwarteten Renditen
  und traegt die Beschriftung «auf Basis erwarteter Renditen».
"""
from __future__ import annotations

NAME = "Szenariovergleich (Erwartungswerte)"


def _texts(flowables) -> str:
    out = []
    for f in flowables:
        txt = getattr(f, "text", None)
        if txt:
            out.append(str(txt))
        for row in getattr(f, "_cellvalues", []) or []:
            for cell in row:
                out.append(str(getattr(cell, "text", cell)))
    return "\n".join(out)


def test_table_of_contents_names_scenario_comparison():
    import inspect

    from services import advisory_report

    src = inspect.getsource(advisory_report)
    assert f'"title": "{NAME}"' in src
    assert '"title": "A/B-Backtest"' not in src


def test_pdf_section_title_and_pending_note_are_not_backtest():
    from services.pdf.documents import advisory_report as ar

    styles = ar.make_advisory_styles()
    pending = _texts(ar._build_ab_backtest_flowables({"data_pending": True}, styles))
    assert NAME in pending
    assert "Backtest" not in pending
    filled = _texts(ar._build_ab_backtest_flowables(
        {"policy_a": {"policy_name": "A"}, "policy_b": {"policy_name": "B"}}, styles,
    ))
    assert NAME in filled
    assert "Backtest" not in filled


def test_performance_attribution_is_labelled_expected_returns():
    from services import advisory_report

    empty = advisory_report._performance_attribution_empty("x")
    assert empty.get("label") == "Performance-Attribution auf Basis erwarteter Renditen"
    assert empty.get("return_basis") == "expected_cma_returns"
    assert getattr(advisory_report, "PERFORMANCE_ATTRIBUTION_LABEL", None) == (
        "Performance-Attribution auf Basis erwarteter Renditen"
    )


def test_app_button_and_dialog_name_scenario_comparison():
    from tests.monolith_source import read_monolith_bundle

    bundle = read_monolith_bundle()
    assert f'x-click="openAbBacktest()" title="Zwei Hausmodelle mit Erwartungswerten vergleichen">{NAME}</button>' in bundle
    assert f'<div class="mtitle" id="ab-title">{NAME}</div>' in bundle
    for old in (">A/B-Backtest</button>", ">A/B-HouseMatrix-Backtest</div>", "Rechne A/B-Backtest"):
        assert old not in bundle, old


# --- H-294 (Codex-Audit, D8): auch Export, Legende, Screenreader, Vorlage ---
BASIS = "erwartete Renditen, keine historische Wertentwicklung"


def test_h294_export_payload_names_expected_return_basis(monkeypatch):
    """Der Report-/Export-Payload traegt Basis und Bezeichnung -- auch pending."""
    from services import advisory_report

    monkeypatch.setattr(advisory_report, "_build_ab_backtest_section",
                        lambda db, mandate, run: {"data_pending": True, "note": "x"})
    payload = advisory_report._build_ab_backtest(None, None)
    assert payload["return_basis"] == "expected_cma_returns"
    assert NAME in payload["label"] and BASIS in payload["label"]


def test_h294_api_result_names_basis():
    import inspect

    from services import backtest_ab

    assert backtest_ab.SCENARIO_COMPARISON_RETURN_BASIS == "expected_cma_returns"
    assert BASIS in backtest_ab.SCENARIO_COMPARISON_LABEL
    src = inspect.getsource(backtest_ab.run_ab_backtest)
    assert '"return_basis": SCENARIO_COMPARISON_RETURN_BASIS' in src
    assert '"label": SCENARIO_COMPARISON_LABEL' in src


def test_h294_report_template_states_basis_even_when_pending():
    from services.pdf.documents import advisory_report as ar

    styles = ar.make_advisory_styles()
    for payload in ({"data_pending": True}, {"data_pending": False, "policy_a": {}, "policy_b": {}}):
        assert BASIS in _texts(ar._build_ab_backtest_flowables(payload, styles))


def test_h294_app_dialog_aria_legend_and_basis():
    from tests.monolith_source import read_monolith_bundle

    html = read_monolith_bundle()
    start = html.index('id="m-ab"')
    dialog = html[start - 60:html.index('id="ab-content"', start)]
    assert 'role="dialog"' in dialog and 'aria-labelledby="ab-title"' in dialog
    assert 'aria-describedby="ab-basis"' in dialog
    assert 'id="ab-basis"' in dialog and "Erwartete Renditen, keine historische Wertentwicklung" in dialog
    assert "Risk-Metriken (Policy A" not in html
    body = html[html.index("function abRender("):]
    body = body[:body.index("\n}\n")]
    assert "data.label" in body
    assert "Expected Return" not in html
