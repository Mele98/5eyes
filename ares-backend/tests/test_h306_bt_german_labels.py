"""H-306 (Hinweis AUD-BT): Backtest-Beschriftungen in App und PDF auf Deutsch.

Die App beschriftete Kennzahlen und Reihen englisch bzw. im Jargon
(«Total-Return», «Win-Rate», «SOLL Buy&Hold», «Benchmark Rebal», «Ohne
Rebal»), das PDF «Win-Rate (positive Jahre)», und der Fallback-Hinweis
verwies Kunden auf «Admin > Asset-Class-Prices». Jetzt durchgehend deutsch:
Gesamtrendite, Anteil positiver Jahre, Rebalancing / Kaufen und Halten.
"""
from __future__ import annotations

import io
import re
from pathlib import Path

FRONTEND = Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend"

_JARGON = ("'Total-Return'", "'Win-Rate'", "Buy&Hold", "'SOLL Rebal'", "'Benchmark Rebal'",
           "(Rebal)'", "Asset-Class-Prices", "Wealth-Index")


def test_app_backtest_labels_are_german():
    main = (FRONTEND / "ares-main-12.js").read_text(encoding="utf-8")
    start = main.index("function btRender(")
    block = main[start:main.index("\nfunction ", main.index("function btRenderMetricsTable(") + 1)]
    for word in _JARGON:
        assert word not in block, word
    assert "label:'Gesamtrendite'" in block
    assert "label:'Anteil positiver Jahre'" in block
    # H-318a F-5: Begriffe aus backtest-view.js (btVL, Quelle core.customer_terms).
    assert "btVL('SOLL',1)" in block and "btVL('Benchmark',0)" in block
    assert "Wealth-Index" not in main

    from tests.monolith_source import read_monolith_bundle

    html = read_monolith_bundle()
    assert "> Jährliche Rückführung auf die Strategie</label>" in html
    assert "> Kaufen und Halten (ohne Rückführung)</label>" in html
    assert "Ohne Rebal</label>" not in html
    assert "Wealth-Index" not in html


def test_pdf_metrics_label_is_german():
    from pypdf import PdfReader
    from reportlab.lib.pagesizes import A4
    from reportlab.platypus import SimpleDocTemplate

    from services.pdf.components.backtest_metrics import make_backtest_metrics_table

    table = make_backtest_metrics_table({"win_rate_x100": 7500, "positive_years": 3, "years_count": 4})
    buf = io.BytesIO()
    SimpleDocTemplate(buf, pagesize=A4).build([table])
    text = " ".join("\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(buf.getvalue())).pages).split())
    assert "Anteil positiver Jahre" in text
    assert "Win-Rate" not in text


def test_daily_fallback_warning_names_no_admin_screen():
    src = (Path(__file__).resolve().parents[1] / "services" / "backtest_strategy.py").read_text(encoding="utf-8")
    assert "Asset-Class-Prices" not in src
    assert re.search(r"Tageskurse in der Administration pflegen", src)
