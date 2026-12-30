"""H-294 (Codex-Audit) -- Darstellung der Backtest-Kennzahlen.

* C294-03: «null ist nicht 0». Eine nicht messbare Kennzahl (Wert ``None``
  plus Grund) erscheint in App und PDF als «nicht messbar» mit Grund, nie als
  0 %, 0.00 oder «0 Mt.».
* BT-05/08/20: Ein Drawdown auf Jahresendwerten heisst «Jahresend-Drawdown»,
  nicht grösster (zwischenzeitlicher) Verlust -- in App und PDF.
"""
from __future__ import annotations

from services.pdf.components.backtest_metrics import make_backtest_metrics_table

REASON = "Zeitraum zu kurz für Kennzahlen: 3 volle Kalenderjahre, mindestens 5 sind nötig."
FULL = {
    "total_return_bps": 1200, "cagr_bps": 380, "vol_bps": 910, "sharpe_x100": 41,
    "max_drawdown_bps": 1530, "best_year_bps": 900, "best_year_label": "2019",
    "worst_year_bps": -700, "worst_year_label": "2022", "win_rate_x100": 6000,
    "positive_years": 3, "years_count": 5, "start_value_rappen": 10_000_000,
    "end_value_rappen": 11_200_000,
}
GATED = dict(FULL, cagr_bps=None, vol_bps=None, sharpe_x100=None, max_drawdown_bps=None,
             best_year_bps=None, worst_year_bps=None, win_rate_x100=None)


def _rows(table) -> list[list[str]]:
    return [[str(getattr(c, "text", c)) for c in row] for row in table._cellvalues]


def _row(rows, label):
    return next(r for r in rows if label in r[0])


def test_pdf_none_metrics_are_not_measurable_with_reason():
    rows = _rows(make_backtest_metrics_table(GATED, GATED, unmeasurable_reason=REASON))
    # H-306: «Win-Rate» heisst im PDF «Anteil positiver Jahre» (nur Beschriftung).
    for label in ("CAGR", "Volatilität", "Sharpe-Ratio", "Maximaler Verlust (Jahresendwerte)", "Bestes Jahr",
                  "Anteil positiver Jahre"):
        cells = _row(rows, label)[1:]
        assert all("nicht messbar" in c for c in cells), (label, cells)
        assert not any("0.00" in c or "0.0 %" in c for c in cells), (label, cells)
    blob = "\n".join(" ".join(r) for r in rows)
    assert f"«nicht messbar» – {REASON}" in blob  # H-340: kein zweiter Doppelpunkt
    # Gemessene Werte bleiben Werte.
    assert "nicht messbar" not in " ".join(_row(rows, "Gesamtrendite")[1:])


def test_pdf_none_without_reason_uses_default_reason():
    blob = "\n".join(" ".join(r) for r in _rows(make_backtest_metrics_table({"vol_bps": None})))
    assert "«nicht messbar» – Für diese Kennzahl liegen nicht genügend Beobachtungen vor." in blob


def test_pdf_full_metrics_have_no_not_measurable_row():
    rows = _rows(make_backtest_metrics_table(FULL))
    assert not any("nicht messbar" in " ".join(r) for r in rows)


def test_pdf_drawdown_label_is_year_end_for_annual_resolution():
    labels = [r[0] for r in _rows(make_backtest_metrics_table(FULL))]
    assert any("Maximaler Verlust (Jahresendwerte)" in x for x in labels), labels  # pk69c
    assert not any(x.strip() == "Max Drawdown" for x in labels)
    daily = [r[0] for r in _rows(make_backtest_metrics_table(FULL, drawdown_label="Maximaler Verlust (Tageswerte)"))]
    assert any("Maximaler Verlust (Tageswerte)" in x for x in daily)


def test_pdf_document_wires_resolution_and_reason():
    import inspect

    from services.pdf.documents import backtest

    src = inspect.getsource(backtest)
    assert src.count("drawdown_label=drawdown_label(data.resolution_used)") == 2
    assert src.count("unmeasurable_reason=data.metrics_reason") == 2


def test_engine_label_contract():
    from core.customer_terms import drawdown_label

    assert drawdown_label("annual") == "Maximaler Verlust (Jahresendwerte)"  # pk69c
    assert drawdown_label(None) == "Maximaler Verlust (Jahresendwerte)"
    assert drawdown_label("daily") == "Maximaler Verlust (Tageswerte)"


def test_route_maps_metrics_reason_into_pdf_data():
    import inspect

    from routers import pdf_reports

    src = inspect.getsource(pdf_reports)
    assert 'metrics_reason=(result.get("metrics_status") or {}).get("message")' in src


def test_app_metrics_table_never_turns_null_into_zero():
    from tests.monolith_source import read_monolith_bundle

    html = read_monolith_bundle()
    start = html.index("function btRenderMetricsTable(")
    body = html[start:html.index("\n}\n", start)]
    assert "c.metrics[row.k] == null" in body and "'nicht messbar'" in body
    assert "data.metrics_status && data.metrics_status.message" in body
    assert "label:data.drawdown_label||'Jahresend-Drawdown'" in body
    assert "label:'Max Drawdown'" not in body
    for key in ("cagr_bps", "vol_bps", "sharpe_x100", "max_drawdown_bps", "win_rate_x100"):
        assert f"k:'{key}'" in body, key


def test_engine_result_carries_drawdown_label():
    import inspect

    from services import backtest_strategy

    src = inspect.getsource(backtest_strategy)
    assert 'result["drawdown_label"] = drawdown_label(result.get("resolution_used"))' in src
