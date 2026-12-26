"""H-314 W4-2: Jahresrenditen, festes Standardfenster, Tracking Error /
Information Ratio, brutto = netto gleich prominent (Backtest-Darstellung).

Orakel (G3) unabhaengig im Test gerechnet (``statistics``/``Fraction``, nicht
ueber die Produktfunktion); Kanalparitaet API = App (echtes backtest-view.js
mit den echten Formatierern) = PDF; Koordinator-Punkte 26.12. (Textwand,
echte Tabelle, keine halbleere Seite, Indexsatz nur bei Benchmark brutto,
Sharpe-Konvention).
"""
from __future__ import annotations

import json
import math
import shutil
import statistics
import subprocess
from datetime import date
from fractions import Fraction
from io import BytesIO
from pathlib import Path

import pytest
from pypdf import PdfReader

from models.mandates import Mandate
from tests.test_h292_bt01_backtest_fx import sf  # noqa: F401
from tests.test_h318a_backtest_fee_basis import W, _seed

REPO = Path(__file__).resolve().parents[2]
FRONTEND = REPO / "ares-desktop" / "frontend"

# Orakel W4-2: aktive Renditen a = (70, -110, 140, -70, 70) bp
BENCH = (500.0, 300.0, 800.0, -200.0, 1000.0)
ACTIVE = (70.0, -110.0, 140.0, -70.0, 70.0)
STRAT = tuple(b + a for b, a in zip(BENCH, ACTIVE))


def _cagr_oracle(returns_bps) -> Fraction:
    growth = Fraction(1)
    for r in returns_bps:
        growth *= 1 + Fraction(r) / 10_000
    return Fraction(float(growth) ** (1 / len(returns_bps)) - 1)


def test_oracle_te_ir_cagr_diff_annual():
    from core.backtest_relative import compute_relative_metrics

    mean = statistics.mean(ACTIVE)                       # 20 bp
    s = statistics.stdev(ACTIVE)                         # Stichprobe n-1: 105.3565 bp
    assert mean == 20 and abs(s - 105.3565) < 1e-4
    assert abs(statistics.pstdev(ACTIVE) - 94.234) < 1e-3  # Populationsform waere falsch
    out = compute_relative_metrics(STRAT, BENCH, 1)
    assert out["periods"] == 5 and out["reason_code"] is None
    assert out["te_bps"] == round(s) == 105
    assert out["ir_x100"] == round(mean / s * 100) == 19   # IR = mean(a)/s(a), nicht aus der CAGR
    diff = (_cagr_oracle(STRAT) - _cagr_oracle(BENCH)) * 10_000
    assert out["cagr_diff_bps"] == round(float(diff))
    assert out["ir_x100"] != round(float(diff) / s * 100)  # IR aus Differenz CAGR waere 0.15


def test_oracle_daily_scales_with_sqrt_252():
    from core.backtest_relative import compute_relative_metrics

    out = compute_relative_metrics(STRAT, BENCH, 252, span_years=5 / 252)
    s = statistics.stdev(ACTIVE)
    assert out["te_bps"] == round(s * math.sqrt(252))
    assert out["ir_x100"] == round(statistics.mean(ACTIVE) * 252 / (s * math.sqrt(252)) * 100)


def test_short_period_and_te_zero_have_reason_codes():
    from core.backtest_relative import compute_relative_metrics
    from core.reason_codes import ReasonCode

    one = compute_relative_metrics([100.0], [50.0], 1)
    assert one["te_bps"] is None and one["ir_x100"] is None
    assert one["reason_code"] == ReasonCode.BACKTEST_RELATIVE_NOT_MEASURABLE.value
    same = compute_relative_metrics(list(BENCH), list(BENCH), 1)
    assert same["te_bps"] == 0 and same["ir_x100"] is None
    assert same["ir_status"]["reason_code"] == ReasonCode.BACKTEST_TE_ZERO.value
    with pytest.raises(ValueError):
        compute_relative_metrics([1.0, 2.0], [1.0], 1)


def test_windows_and_rolling_short():
    from core.backtest_relative import standard_windows

    w = standard_windows(range(2016, 2024))
    assert w["standard"] == (2016, 2023) and w["rolling_5"] == (2019, 2023) and w["rolling_10"] is None
    assert w["status"]["rolling_10"] == {"reason_code": "BACKTEST_ROLLING_WINDOW_SHORT", "full_years": 8,
                                         "required_years": 10}


def test_annual_table_rounding_note_and_active_from_exact():
    from core.backtest_relative import annual_return_table

    # 0.4 - (-0.4) = 0.8 -> 1 bp; gerundete Werte 0 - 0 = 0 -> Fussnote
    t = annual_return_table([2020], [10.4], [10.4], [9.6], [9.6])
    row = t["rows"][0]
    assert row["active_gross_bps"] == 1 and row["strategy_gross_bps"] - row["benchmark_gross_bps"] == 0
    assert t["rounding_note"] is True


# ---------------------------------------------------------------------------
# Ende zu Ende (Jahresmodus): API-Feld, PDF-Text und App-DOM gleich
# ---------------------------------------------------------------------------
def _run(SF, **kw):
    from services.backtest_strategy import run_strategy_backtest

    with SF() as s:
        return run_strategy_backtest(s, s.get(Mandate, kw.pop("mid")), benchmark_weights_bps=dict(W),
                                     resolution="annual", **kw)


def _pdf_pages(SF, mid, **kw) -> list[str]:
    from routers.pdf_reports import _build_backtest_data
    from services.pdf.base import PDFContext
    from services.pdf.reportlab_renderer import ReportLabRenderer

    with SF() as s:
        data = _build_backtest_data(s.get(Mandate, mid), s, start_year=None, end_year=None,
                                    benchmark_weights_bps=dict(W), **kw)
        ctx = PDFContext(mandate_name="T", advisor_name="A", report_date=date(2026, 12, 26), base_currency="CHF")
        pdf = ReportLabRenderer().render_backtest(ctx, data)
    return [" ".join((p.extract_text() or "").split()) for p in PdfReader(BytesIO(pdf)).pages]


def _pct(bps: int) -> str:
    from services.pdf.components.backtest_metrics import _fmt_signed_pct_bps

    return _fmt_signed_pct_bps(int(bps), decimals=2)


def test_api_carries_relative_metrics_annual_table_and_windows(sf):  # noqa: F811
    mid = _seed(sf, ta_policy_fee=100)
    res = _run(sf, mid=mid)
    rel, table, win = res["relative_metrics"], res["annual_table"], res["windows"]
    assert rel["available"] is True
    years = [r["year"] for r in table["rows"]]
    assert (win["standard"]["start_year"], win["standard"]["end_year"]) == (years[0], years[-1])
    # Orakel aus den Tabellenzeilen (gerundet) -- TE stimmt auf 1 bp
    for basis in ("gross", "net"):
        act = [r[f"active_{basis}_bps"] for r in table["rows"]]
        got = rel["standard"][basis]
        if len(act) >= 2 and statistics.stdev(act) > 0:
            assert abs(got["te_bps"] - statistics.stdev(act)) <= 1.0
    # netto = Strategie nach Gebuehr gegen Benchmark wie konfiguriert (hier vor Kosten)
    for r in table["rows"]:
        assert r["benchmark_net_bps"] == r["benchmark_gross_bps"]
        assert r["strategy_net_bps"] < r["strategy_gross_bps"]
    assert "_exact" not in json.dumps(res)  # interne Reihen nie in der Ausgabe


def _app_texts(result) -> list[str]:
    if shutil.which("node") is None:
        pytest.skip("node nicht verfuegbar")
    from tests.livetest_monolith_js import extract_function
    from tests.monolith_source import rounding_module_source

    main = (FRONTEND / "ares-main-12.js").read_text(encoding="utf-8")
    fmt = "\n".join(extract_function(main, n) for n in ("fmtNumber", "fmtPct", "fmtSignedPct"))
    dom = ("function _N(t){return {tag:t,children:[],textContent:'',setAttribute:function(){},"
           "appendChild:function(c){this.children.push(c);return c;}};}"
           "var document={createElement:_N,getElementById:function(){return null;}};"
           "function _T(n,o){if(n.textContent)o.push(n.textContent);n.children.forEach(function(c){_T(c,o);});return o;}")
    view = (FRONTEND / "backtest-view.js").read_text(encoding="utf-8")
    script = (rounding_module_source() + "\n" + fmt + "\n" + dom + "\nfunction escapeHtml(s){return String(s);}\n"
              + view + "\nvar D=" + json.dumps(result) + ";var out=[];btRelativeEls(D).forEach(function(n){_T(n,out);});"
              "process.stdout.write(JSON.stringify(out));")
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "w42_app.js"
        path.write_text(script, encoding="utf-8")
        proc = subprocess.run(["node", str(path)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    # Bildschirm-Typografie (G7): echtes Minus und geschuetztes Leerzeichen.
    return [t.replace("\u2212", "-").replace("\u00a0", " ") for t in json.loads(proc.stdout)]


def test_channel_parity_api_app_pdf(sf):  # noqa: F811
    from services.pdf.components.backtest_metrics import format_ir, format_te

    mid = _seed(sf, ta_policy_fee=100)
    res = _run(sf, mid=mid)
    app = _app_texts(res)
    pdf = " ".join(_pdf_pages(sf, mid))
    rel = res["relative_metrics"]
    for basis in ("gross", "net"):
        block = rel["standard"][basis]
        te = format_te(block["te_bps"])
        assert te in app and te in pdf, (basis, te)
        if block["ir_x100"] is not None:
            ir = format_ir(block["ir_x100"])
            assert ir in app and ir in pdf, (basis, ir)
        cd = _pct(block["cagr_diff_bps"])
        assert cd in app and cd in pdf
    for row in res["annual_table"]["rows"]:
        for key in ("strategy_gross_bps", "strategy_net_bps", "benchmark_gross_bps", "active_net_bps"):
            cell = _pct(row[key])
            assert cell in app, (row["year"], key, cell)
            assert cell in pdf, (row["year"], key, cell)


def test_no_second_formula_in_frontend_or_pdf():
    """G4: TE/IR rechnet nur core.backtest_relative; App und PDF lesen."""
    view = (FRONTEND / "backtest-view.js").read_text(encoding="utf-8")
    assert "Math.sqrt" not in view and "stdev" not in view
    pdf_dir = REPO / "ares-backend" / "services" / "pdf"
    for path in pdf_dir.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "compute_relative_metrics" not in text, path
        assert "math.sqrt" not in text or path.name not in ("backtest.py", "backtest_metrics.py"), path


# ---------------------------------------------------------------------------
# Kunden-PDF: Fenstersperre (422)
# ---------------------------------------------------------------------------
def test_client_pdf_rejects_a_free_window_with_422(sf, monkeypatch):  # noqa: F811
    import config
    from core.reason_codes import DomainError
    from routers import pdf_reports
    from services.pdf.base import BacktestData

    monkeypatch.setattr(config.settings, "backtest_customer_release", True)
    data = BacktestData(windows={"standard": {"start_year": 2016, "end_year": 2023}})
    pdf_reports._assert_standard_backtest_window(data, None, None)
    pdf_reports._assert_standard_backtest_window(data, 2016, 2023)
    pdf_reports._assert_standard_backtest_window(data, 2016, None)
    with pytest.raises(DomainError) as exc:
        pdf_reports._assert_standard_backtest_window(data, 2018, None)
    assert exc.value.status_code == 422
    assert exc.value.detail["reason_code"] == "BACKTEST_WINDOW_NOT_ALLOWED_CLIENT_PDF"
    assert "2016–2023" in exc.value.detail["message"]
    with pytest.raises(DomainError):
        pdf_reports._assert_standard_backtest_window(BacktestData(windows=None), None, 2020)


def test_pdf_route_computes_on_the_standard_window_only():
    src = (REPO / "ares-backend" / "routers" / "pdf_reports.py").read_text(encoding="utf-8")
    block = src[src.index("def get_backtest_pdf("):src.index("def _assert_standard_backtest_window(")]
    assert "start_year=None, end_year=None," in block
    assert "_assert_standard_backtest_window(data, start_year, end_year)" in block
    assert block.index("_assert_standard_backtest_window(") < block.index("render_backtest(")


def test_app_labels_a_free_window_exploratory():
    view = (FRONTEND / "backtest-view.js").read_text(encoding="utf-8")
    from core.customer_terms import BACKTEST_EXPLORATORY_WINDOW_TEXT

    assert BACKTEST_EXPLORATORY_WINDOW_TEXT in view
    assert ".innerHTML" not in view[view.index("// H-314 W4-2"):]


# ---------------------------------------------------------------------------
# Koordinator 26.12.: Layout und Texte
# ---------------------------------------------------------------------------
def _acceptance_pages(SF, *, benchmark_fee: bool) -> list[str]:
    from tests.test_int3e_backtest_side_fee_page_fill import _pages

    return [" ".join(p.split()) for p in _pages(SF, benchmark_fee=benchmark_fee)]


@pytest.mark.parametrize("benchmark_fee", [False, True], ids=["benchmark-brutto", "gebuehr-je-seite"])
def test_result_first_and_appendix_without_repetition(sf, benchmark_fee):  # noqa: F811
    pages = _acceptance_pages(sf, benchmark_fee=benchmark_fee)
    main = pages[1]
    # Punkt 1: Kopf kurz, Ergebnis zuerst, Hinweise erst im Anhang
    assert "Datengrundlage:" not in main and "Berechnung:" not in main
    assert "Kosten:" in main and "Auflösung:" in main and "Benchmark:" in main
    flat = " ".join(pages)
    assert flat.count("erfasste Renditereihe (CHF), ohne Umrechnung") == 1
    assert flat.count("Datengrundlage:") == 1
    assert flat.count("Produktkosten (TER) der Anlageinstrumente sind nicht abgezogen") == 1
    assert flat.index("CAGR (annualisiert)") < flat.index("Methodik und Grenzen")
    # Punkt 4: Indexsatz nur bei Benchmark brutto
    assert ("nicht direkt investierbar" in flat) is (not benchmark_fee)
    # Punkt 6: Sharpe-Konvention eindeutig
    assert "arithmetisches Mittel der Überrenditen je Periode, nicht aus der CAGR" in flat
    assert len(pages) == 5


def test_no_statement_of_the_old_pdf_is_lost(sf):  # noqa: F811
    """Punkt 1: jede Aussage der bisherigen Fassung steht noch im Dokument --
    woertlich oder (Wiederholungen) durch die eine verbleibende Aussage."""
    pages = _acceptance_pages(sf, benchmark_fee=True)
    flat = " ".join(pages)
    from core.customer_terms import (
        METHOD_REBALANCING_TEXT,
        NOTICE_FEE_DEDUCTION_CONVENTION,
    )

    statements = [
        "Simulierte, hypothetische Wertentwicklung auf Basis historischer Marktdaten",
        "erfasste Renditereihe (CHF), ohne Umrechnung",
        "Renditebasis: Gesamtrendite (Erträge wieder angelegt) für alle Reihen.",
        "Abgezogen: Beratungsgebühr",
        "Produktkosten (TER) der Anlageinstrumente sind nicht abgezogen.",
        "Benchmark nach angenommener Gebühr von 1.20 %",
        " ".join(NOTICE_FEE_DEDUCTION_CONVENTION.split()),
        " ".join(METHOD_REBALANCING_TEXT.split())[:80],
        "Cashflows, Spar- und Bezugspläne werden nicht",  # Satz kann ueber den Seitenwechsel laufen
        "Transaktions- und Rebalancingkosten sind nicht abgezogen",
        "Frühere Wertentwicklung ist kein verlässlicher Indikator für künftige Ergebnisse.",
        "Prüfnummer der Eingangsdaten:",
        "Rechtliche Hinweise",
        "Beide Seiten nach Vermögensverwaltungsgebühr",
        "Endwert brutto", "Endwert netto", "Kostenwirkung gesamt",
    ]
    for text in statements:
        assert text in flat, text
    # Wiederholung aufgeloest: «Die Reihe netto zieht ...» war derselbe Inhalt
    # wie «Abgezogen: ...» im Kostenhinweis.
    assert "Die Reihe netto zieht" not in flat


def test_fee_comparison_is_a_real_table_with_equal_columns():
    from services.pdf.components.backtest_metrics import make_fee_comparison_table

    t = make_fee_comparison_table([("Strategie (SOLL)", "1.00 % p.a.", "CHF 110", "CHF 100", "CHF 10", "9.1 %")])
    head = [getattr(c, "text", "") for c in t._cellvalues[0]]
    assert any("Endwert brutto" in h for h in head) and any("Endwert netto" in h for h in head)
    assert t._colWidths[2] == t._colWidths[3]  # brutto und netto gleich breit
    assert "·" not in " ".join(getattr(c, "text", "") for c in t._cellvalues[1])


def _acceptance_pdf(SF, *, benchmark_fee: bool) -> bytes:
    from routers.pdf_reports import _build_backtest_data
    from services.pdf.base import PDFContext
    from services.pdf.reportlab_renderer import ReportLabRenderer
    from tests.test_int3e_backtest_side_fee_page_fill import SIDE_FEE

    mid = _seed(SF, ta_policy_fee=100)
    if benchmark_fee:
        with SF() as s:
            s.get(Mandate, mid).benchmark_fee_json = json.dumps(SIDE_FEE, sort_keys=True, separators=(",", ":"))
            s.commit()
    with SF() as s:
        data = _build_backtest_data(s.get(Mandate, mid), s, start_year=None, end_year=None,
                                    benchmark_weights_bps=dict(W))
    ctx = PDFContext(mandate_name="Muster Grüter", advisor_name="Zoë Ärni", report_date=date(2026, 12, 26),
                     base_currency="CHF", mandate_type="Anlageberatung", jurisdiction="CH")
    return ReportLabRenderer().render_backtest(ctx, data)


@pytest.mark.parametrize("benchmark_fee", [False, True], ids=["benchmark-brutto", "gebuehr-je-seite"])
def test_pdf_has_no_half_empty_middle_page(sf, benchmark_fee):  # noqa: F811
    """Punkt 3 (int3e-Befund 4): keine Seite vor der letzten bleibt halb leer
    (vorher Seite 4 zu rund 45 % leer: Rechtliche Hinweise + Pruefnummer als Block)."""
    import io

    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(_acceptance_pdf(sf, benchmark_fee=benchmark_fee)))
    footer = 24 * 72 / 25.4  # MARGIN_BOTTOM + Footer-Reserve (ab Seitenunterkante)
    for number, page in list(enumerate(reader.pages, start=1))[1:-1]:
        height = float(page.mediabox.height)
        baselines: list[float] = []

        def _visit(text, cm, tm, _font, _size, out=baselines):
            y = float(tm[4]) * float(cm[1]) + float(tm[5]) * float(cm[3]) + float(cm[5])  # Grundlinie tm x cm
            if text.strip() and y > footer:
                out.append(y)

        page.extract_text(visitor_text=_visit)
        used = (height - min(baselines)) / (height - footer)
        assert used > 0.75, (number, round(used, 2))


def test_partial_calendar_year_never_enters_the_annual_table():
    """W4-2 §2: nur volle Kalenderjahre; ein Teiljahr (Daten bis 30.06.) steht
    gesondert (partial_periods) und zählt weder in Tabelle noch TE/IR."""
    from services.backtest_strategy import _calendar_year_returns

    end = 364 / 365  # 31.12. als Jahresbruchteil
    path = [(2019 + end, 100.0), (2020 + end, 110.0), (2021 + end, 121.0), (2022.4959, 127.05)]
    yearly, partial = _calendar_year_returns(path)
    assert [y for y, _r in yearly] == [2020, 2021]
    assert [p["year"] for p in partial] == [2022]
    assert partial[0]["return_bps"] == 500
