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
    assert f'<div class="mtitle">{NAME}</div>' in bundle
    for old in (">A/B-Backtest</button>", ">A/B-HouseMatrix-Backtest</div>", "Rechne A/B-Backtest"):
        assert old not in bundle, old
