"""H-318a (Pruefer B1, 25.12.2026): Darstellung, Datenbasis und Zeitraum des
Strategie-Backtests.

* F-2: Die Standardreihen sind Kurse boersengehandelter Indexfonds
  (``annual_returns_backfill.DEFAULT_SYMBOL_MAP``); der Kundentext sprach von
  «Indexdaten» und «repräsentativen Marktindizes». Jetzt nennt er je Reihe
  die tatsaechliche Art (Indexfonds nach deren Fondskosten / Marktreihe /
  erfasste Reihe), ohne Fonds-, Index- oder Anbietermarken.
* F-3: Im Tagesmodus zaehlten unvollstaendige Rand-Jahre (Daten ab 09.01.,
  bis 19.12.) still als volles Jahr. Jetzt (seit Codex H-333 C-H333-02 aus dem
  Handelskalender): Basis am letzten Handelstag des Vorjahres, Ende am
  letzten Handelstag des Jahres; Teiljahre als Hinweis mit Daten und Grund,
  Zeitraum mit erstem und letztem Kurstag in API, App und PDF. Eigenes
  numpy-Orakel fuer die CAGR ueber die exakte Laufzeit und die
  Teiljahresrenditen.
* F-5: «Kaufen und Halten» bedeutete in App und PDF zwei verschiedene Pfade.
* F-6: PDF-Layout (Kostenblock nicht allein, Rechtstext nicht als Einzelzeile,
  Achsenbeschriftung ohne Ueberlappung, Legende ueber den Linien, Chart in
  voller Breite, Achse beginnt beim ersten Jahr des Zeitraums).
* F-8: App und PDF runden CAGR und Volatilitaet gleich (eine Quelle).

Jede Probe arbeitet auf einer frischen SQLite-Datei in tmp_path (nie Live-DB).
"""
from __future__ import annotations

import io
import json
import re
import shutil
import subprocess
from datetime import date
from pathlib import Path

import numpy as np
import pytest

from tests.test_h292_bt01_backtest_fx import DE, _mandate, _run, sf  # noqa: F401
from tests.test_h310a_backtest_daily_truth import BALANCED, _bdays, _random_walk, _seed_prices

REPO = Path(__file__).resolve().parents[2]
FRONTEND = REPO / "ares-desktop" / "frontend"
KEYS = ("equities", "bonds", "real_estate", "alternatives", "liquidity")
BRANDS = ("URTH", "AGG", "VNQ", "GLD", "BIL", "iShares", "MSCI", "Vanguard", "SPDR", "Bloomberg",
          "S&P", "SMI", "Stoxx", "Russell")


def _daily(SF, start, end, seed=318, **kw):
    days = _bdays(start, end)
    prices = _random_walk(days, seed)
    _seed_prices(SF, prices)
    mid = _mandate(SF, weights=BALANCED)
    return _run(SF, mid, resolution="daily", **kw), prices, days


def _m(res):
    return res["soll"]["rebalanced"]["metrics"]


# ---------------------------------------------------------------------------
# F-3: Raender des Tagesmodus
# ---------------------------------------------------------------------------
def test_daily_start_after_january_first_is_a_partial_year(sf):
    res, _p, _d = _daily(sf, date(2015, 1, 9), date(2024, 12, 31))
    m = _m(res)
    assert [p["year"] for p in m["partial_periods"]] == [2015]
    assert m["partial_periods"][0]["from_date"] == "2015-01-09"
    assert m["partial_periods"][0]["to_date"] == "2015-12-31"
    assert m["years_count"] == 9
    assert 2015 not in (m["best_year_label"], m["worst_year_label"])
    assert res["period"]["full_calendar_years"] == 9
    assert res["partial_years"] == [{"year": 2015, "from_date": "2015-01-09", "to_date": "2015-12-31",
                                     "expected_from_date": "2014-12-31", "expected_to_date": "2015-12-31",
                                     "reasons": ["start_not_previous_year_end"],
                                     "fx_missing": [], "series_without_calendar": [],
                                     "year_end_conflicts": []}]
    assert res["period_label"] == "2015–2024 (Kurse 09.01.2015–31.12.2024)"
    assert any(w.startswith("Teiljahre: 2015 (ab 09.01.2015; Basistag 31.12.2014 fehlt).")
               for w in res["warnings"])


def test_daily_end_before_december_28_is_a_partial_year(sf):
    res, _p, _d = _daily(sf, date(2014, 12, 31), date(2024, 12, 19))
    m = _m(res)
    assert [p["year"] for p in m["partial_periods"]] == [2024]
    assert m["years_count"] == 9
    assert res["period_label"] == "2015–2024 (Kurse 31.12.2014–19.12.2024)"
    assert m["partial_periods"][0]["from_date"] == "2023-12-29"  # Basis: letzter Kurstag 2023
    assert any(w.startswith("Teiljahre: 2024 (bis 19.12.2024; letzter Handelstag 31.12.2024 fehlt).")
               for w in res["warnings"])


def test_daily_explicit_start_without_prior_day_is_partial(sf):
    res, _p, _d = _daily(sf, date(2015, 1, 8), date(2024, 12, 31), start_year=2015)
    assert [p["year"] for p in res["partial_years"]] == [2015]
    assert res["period_label"] == "2015–2024 (Kurse 08.01.2015–31.12.2024)"


def test_daily_complete_edges_have_no_partial_year(sf):
    res, _p, _d = _daily(sf, date(2014, 12, 31), date(2024, 12, 31))
    m = _m(res)
    assert m["partial_periods"] == [] and res["partial_years"] == []
    assert m["years_count"] == 10
    assert res["period_label"] == "2015–2024 (Kurse 31.12.2014–31.12.2024)"
    assert not any(w.startswith("Teiljahre") for w in res["warnings"])


def test_partial_year_texts():
    from core.customer_terms import partial_years_notice

    text = partial_years_notice([
        {"year": 2015, "from_date": "2015-01-09", "to_date": "2015-12-31",
         "expected_from_date": "2014-12-31", "expected_to_date": "2015-12-31",
         "reasons": ["start_not_previous_year_end"]},
        {"year": 2024, "from_date": "2023-12-29", "to_date": "2024-12-19",
         "expected_from_date": "2023-12-29", "expected_to_date": "2024-12-31",
         "reasons": ["end_not_last_trading_day"]},
        {"year": 2030, "from_date": "2030-03-02", "to_date": "2030-06-30",
         "expected_from_date": None, "expected_to_date": None, "reasons": ["calendar_not_confirmed"]},
    ])
    assert text.startswith("Teiljahre: 2015 (ab 09.01.2015; Basistag 31.12.2014 fehlt), "
                           "2024 (bis 19.12.2024; letzter Handelstag 31.12.2024 fehlt), "
                           "2030 (02.03.2030–30.06.2030; Handelskalender für dieses Jahr noch nicht "
                           "bestätigt).")
    assert "nicht annualisiert" in text and partial_years_notice([]) is None


def test_last_trading_day_rule_and_full_years_count():
    """C-H333-02: Das Jahresende kommt aus dem Kalender des Handelsplatzes. Der
    28.12.2018 ist der letzte Handelstag an der SIX (31.12. geschlossen), an der
    NYSE nicht (31.12.2018 offen)."""
    from services.backtest_year_coverage import daily_year_coverage, full_years

    def cov(dates, venue):
        return daily_year_coverage(dates, {k: venue for k in KEYS})

    # Letzte SIX-Handelstage laut Boersenkalender (unabhaengig von Ares notiert).
    ends = [date(2013, 12, 30), date(2014, 12, 30), date(2015, 12, 30), date(2016, 12, 30),
            date(2017, 12, 29), date(2018, 12, 28)]
    six = sorted(ends + [date(y, 6, 30) for y in range(2014, 2019)])
    assert full_years(cov(six, "XSWX")) == {2014, 2015, 2016, 2017, 2018}
    # NYSE: 2013-2015 und 2018 enden am 31.12.; nur 2017 (Basis 30.12.2016,
    # Ende 29.12.2017) faellt mit der SIX zusammen.
    assert full_years(cov(six, "XNYS")) == {2017}
    short = six[:-1] + [date(2018, 12, 27)]
    assert full_years(cov(short, "XSWX")) == {2014, 2015, 2016, 2017}
    p = cov([date(2014, 1, 3), date(2014, 6, 30), date(2014, 12, 30)], "XSWX")["years"]
    assert p == [{"year": 2014, "full": False, "from_date": "2014-01-03", "to_date": "2014-12-30",
                  "expected_from_date": "2013-12-30", "expected_to_date": "2014-12-30",
                  "reasons": ["start_not_previous_year_end"], "fx_missing": [],
                  "series_without_calendar": [],
                  # H-345 N6: Bewertungstag je Reihe (alle SIX: 30.12.2014).
                  "series_year_end": {k: "2014-12-30" for k in KEYS}, "year_end_conflicts": []}]


def _oracle(prices, days, weights):
    """Produktfreie Rechnung (numpy): Rebalancing am ersten Kurstag eines neuen
    Jahres vor dessen Rendite (wie das Orakel des Pruefers), CAGR ueber die
    exakte Laufzeit (Jahresbruch je Kalenderjahr, ACT/ACT) und ACT/365.25,
    Kalenderjahr-Renditen von Basis- bis letztem Kurstag."""
    w = np.array([weights[k] for k in KEYS], dtype=float)
    w = w / w.sum()
    px = np.array([[prices[de][d.isoformat()] for de in DE] for d in days], dtype=float)
    value = np.empty(len(days))
    hold = w * 1.0
    value[0] = 1.0
    for i in range(1, len(days)):
        if days[i].year != days[i - 1].year:
            hold = w * hold.sum()
        hold = hold * px[i] / px[i - 1]
        value[i] = hold.sum()

    def frac(d):
        start = date(d.year, 1, 1)
        return d.year + (d - start).days / (date(d.year + 1, 1, 1) - start).days

    span_actact = frac(days[-1]) - frac(days[0])
    span_365 = (days[-1] - days[0]).days / 365.25
    total = value[-1] / value[0]
    by_year = {}
    base = value[0]
    for i in range(1, len(days)):
        if i == len(days) - 1 or days[i + 1].year != days[i].year:
            by_year[days[i].year] = (value[i] / base - 1) * 1e4
            base = value[i]
    return {
        "cagr_actact_bps": (total ** (1 / span_actact) - 1) * 1e4,
        "cagr_365_bps": (total ** (1 / span_365) - 1) * 1e4,
        "total_return_bps": (total - 1) * 1e4,
        "year_bps": by_year,
    }


def test_oracle_exact_runtime_cagr_and_partial_year_returns(sf):
    res, prices, days = _daily(sf, date(2015, 1, 9), date(2024, 12, 19), seed=3181)
    ora = _oracle(prices, days, BALANCED)
    m = _m(res)
    assert abs(m["cagr_bps"] - ora["cagr_actact_bps"]) <= 0.5
    assert abs(ora["cagr_actact_bps"] - ora["cagr_365_bps"]) < 2.0  # Konvention aendert < 2 bp
    assert abs(m["total_return_bps"] - ora["total_return_bps"]) <= 0.5
    partial = {p["year"]: p["return_bps"] for p in m["partial_periods"]}
    assert set(partial) == {2015, 2024}
    for yr in (2015, 2024):
        assert abs(partial[yr] - ora["year_bps"][yr]) <= 0.5, yr
    full = {y: r for y, r in ora["year_bps"].items() if y not in (2015, 2024)}
    assert m["years_count"] == len(full) == 8
    best = max(full, key=full.get)
    worst = min(full, key=full.get)
    assert (m["best_year_label"], m["worst_year_label"]) == (best, worst)
    assert abs(m["best_year_bps"] - full[best]) <= 0.5
    assert abs(m["worst_year_bps"] - full[worst]) <= 0.5
    assert m["positive_years"] == sum(1 for r in full.values() if r > 0)


# ---------------------------------------------------------------------------
# F-2: Datenbasis im Kundentext
# ---------------------------------------------------------------------------
def test_standard_proxies_are_named_index_funds_without_brands(sf):
    from core import customer_terms as ct
    from tests.test_h306_bt_proxy_source import _notice, _usd_proxies

    # D1-8: nur ohne Schweizer Reihen sind alle Reihen Indexfonds -> USD-Mandat
    # (CHF-Mandat: Obligationen/Liquiditaet aus Schweizer Reihen, eigener Test).
    _usd_proxies(sf, chf_set=False)
    res = _run(sf, _mandate(sf, weights=BALANCED, base_currency="USD"), start_year=2015, end_year=2024)
    text = _notice(res)
    assert ct.NOTICE_PROXY_INDEX_FUNDS_ALL in text
    assert "Renditen börsengehandelter Indexfonds" in text and "keine Indexwerte" in text
    assert "Aktien: Ersatzreihe Aktien Welt (Industrieländer) (ETF, nach Fondskosten) (USD)" in text
    assert all(row[3] == ct.PROXY_KIND_INDEX_FUND for row in res["data_source_series"])
    simulated = _notice(res, "simulated")
    assert "Indexdaten" not in simulated and "Indizes" not in simulated
    blob = " ".join(n["text"] for n in res["required_notices"])
    assert "Indexdaten" not in blob and "Marktindizes" not in blob
    for brand in BRANDS:
        assert not re.search(rf"(?<![\w&]){re.escape(brand)}(?![\w&])", blob), brand


def test_market_series_and_old_results_are_not_called_funds():
    from core.customer_terms import (
        NOTICE_PROXY_INDEX_FUNDS_ALL,
        NOTICE_PROXY_MARKET_SERIES,
        data_source_notice,
    )

    sub = data_source_notice([["Aktien CH", "Aktien Schweiz (grosse Unternehmen)", ["CHF"], "market_series"]],
                             "CHF")
    assert NOTICE_PROXY_MARKET_SERIES in sub and "Indexfonds" not in sub
    old = data_source_notice([["Aktien", "Aktien Welt (Industrieländer)", ["USD"]]], "CHF")
    assert NOTICE_PROXY_MARKET_SERIES in old and NOTICE_PROXY_INDEX_FUNDS_ALL not in old
    mixed = data_source_notice([
        ["Aktien", "Aktien Welt (Industrieländer)", ["USD"], "index_fund"],
        ["Aktien CH", "Aktien Schweiz (grosse Unternehmen)", ["CHF"], "market_series"],
    ], "CHF")
    assert "Indexwerte: Aktien." in mixed


def test_proxy_kind_of_sources():
    from services.market_data.return_provenance import proxy_series_kind

    assert proxy_series_kind("backfill:URTH") == "index_fund"
    assert proxy_series_kind("backfill:AGG:price_return") == "index_fund"
    # H-349 P2-1: Art je Reihe aus dem Katalog, nie «hat einen Proxy-Namen».
    assert proxy_series_kind("backfill:BIL:yield_accrual") == "rate"
    assert proxy_series_kind("backfill:stooq:^smi+div_estimate_250bps", series_key="Aktien_CH_Large") == \
        "index_price_return"
    assert proxy_series_kind("backfill:yfinance:EEM", series_key="Aktien_EM") == "index_fund"
    assert proxy_series_kind("backfill:bloomberg:SPXT Index", series_key="Aktien_US_Large") == "index_total_return"
    assert proxy_series_kind("backfill:yfinance:GC=F:price_return", series_key="Alternative_Gold") == "future"
    assert proxy_series_kind("backfill:yfinance:XYZ", series_key="Aktien_EM") is None  # nicht im Katalog
    assert proxy_series_kind("seed") is None and proxy_series_kind("admin") is None


def test_no_customer_text_claims_index_data():
    from core import customer_terms as ct

    texts = [v for v in vars(ct).values() if isinstance(v, str)]
    pdf_src = (REPO / "ares-backend" / "services" / "pdf" / "documents" / "backtest.py").read_text(
        encoding="utf-8")
    texts.append("\n".join(line for line in pdf_src.splitlines() if not line.lstrip().startswith("#")))
    for claim in ("Indexdaten", "repräsentativer Indizes", "Marktindizes"):
        assert not [t for t in texts if claim in t], claim


# ---------------------------------------------------------------------------
# F-5 / F-8: Begriffe und Nachkommastellen aus einer Quelle
# ---------------------------------------------------------------------------
def _js_view() -> str:
    return (FRONTEND / "backtest-view.js").read_text(encoding="utf-8")


def test_app_variant_terms_match_customer_terms():
    import html as _html

    from core import customer_terms as ct
    from tests.monolith_source import read_monolith_bundle

    view = _js_view()
    m = re.search(r"var BT_VARIANT_SHORT = \[(.*?)\];", view)
    assert m and json.loads("[" + m.group(1).replace("'", '"') + "]") == [
        ct.VARIANT_SHORT_REBALANCED, ct.VARIANT_SHORT_BUY_AND_HOLD]
    page = _html.unescape(read_monolith_bundle())
    assert f'id="bt-show-rebal" checked> {ct.VARIANT_LABEL_REBALANCED}</label>' in page
    assert f'id="bt-show-norebal"> {ct.VARIANT_LABEL_BUY_AND_HOLD}</label>' in page
    main = (FRONTEND / "ares-main-12.js").read_text(encoding="utf-8")
    block = main[main.index("function btRender("):main.index("function btRenderMetricsTable(")]
    assert "(Kaufen und Halten)'" not in block and "(Rebalancing)'" not in block
    assert block.count("btVL('SOLL',1)") == 2 and block.count("btVL('Benchmark',0)") == 2


def test_pdf_method_text_names_the_rebalanced_path():
    from core.customer_terms import METHOD_REBALANCING_TEXT

    src = (REPO / "ares-backend" / "services" / "pdf" / "documents" / "backtest.py").read_text(encoding="utf-8")
    assert "Kaufen und Halten mit jährlicher Rückführung" not in src
    assert "METHOD_REBALANCING_TEXT" in src
    assert "Kaufen und Halten (ohne Rückführung)" in METHOD_REBALANCING_TEXT
    router = (REPO / "ares-backend" / "routers" / "pdf_reports.py").read_text(encoding="utf-8")
    assert 'rebal = (soll.get("rebalanced")' in router  # das PDF zeigt den rueckgefuehrten Pfad
    import datetime as _dt
    from html import unescape

    from services.pdf.base import BacktestData, PDFContext
    from services.pdf.documents.backtest import build_backtest_flowables

    ctx = PDFContext(mandate_name="T", advisor_name="A", report_date=_dt.date(2026, 12, 25),
                     base_currency="CHF")
    data = BacktestData(mandate_number="M-1", initial_value_rappen=100_00,
                        soll_weights_bps={"equities": 10000}, start_year=2016, end_year=2020,
                        soll_wealth_path_rappen=[(2015, 100_00), (2020, 120_00)])
    texts = " ".join(unescape(str(getattr(f, "text", ""))) for f in build_backtest_flowables(ctx, data))
    assert METHOD_REBALANCING_TEXT in texts  # im gerenderten Methodik-Absatz, nicht nur im Quelltext


def test_app_decimals_match_pdf_source():
    from core.customer_terms import BACKTEST_METRIC_PCT_DECIMALS

    m = re.search(r"var BT_PCT_DECIMALS = \{(.*?)\};", _js_view(), re.S)
    pairs = dict((k, int(v)) for k, v in re.findall(r"(\w+): (\d+)", m.group(1)))
    assert pairs == BACKTEST_METRIC_PCT_DECIMALS
    main = (FRONTEND / "ares-main-12.js").read_text(encoding="utf-8")
    table = main[main.index("function btRenderMetricsTable("):]
    table = table[:table.index("\nfunction ")]
    assert "btSP(m,'cagr_bps')" in table and "btUP(m,'vol_bps')" in table
    assert "m.cagr_bps, 1)" not in table and "m.vol_bps, 1)" not in table


def test_app_and_pdf_format_cagr_and_vol_alike():
    if shutil.which("node") is None:
        pytest.skip("node not available")
    from services.pdf.components.backtest_metrics import _fmt_pct_bps, _fmt_signed_pct_bps
    from tests.monolith_source import read_monolith_bundle, rounding_module_source
    from tests.test_aa_view_numbers_and_labels import _extract_function

    src = read_monolith_bundle()
    fns = "\n".join(_extract_function(src, n) for n in ("fmtPct", "fmtSignedPct"))
    script = (rounding_module_source() + fns + "\n" + _js_view()
              + "\nprocess.stdout.write(JSON.stringify([btSP({cagr_bps:248},'cagr_bps'),"
                "btUP({vol_bps:1703},'vol_bps'), btSP({cagr_bps:-5},'cagr_bps')]));")
    proc = subprocess.run(["node", "-"], input=script, capture_output=True, text=True,
                          encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    app = [t.replace("−", "-").replace(" ", " ") for t in json.loads(proc.stdout)]
    pdf = [_fmt_signed_pct_bps(248, decimals=2), _fmt_pct_bps(1703, decimals=2),
           _fmt_signed_pct_bps(-5, decimals=2)]
    assert app == pdf == ["+2.48 %", "17.03 %", "-0.05 %"]


def test_api_carries_label_sources(sf):
    from core.customer_terms import BACKTEST_METRIC_PCT_DECIMALS, VARIANT_LABEL_BUY_AND_HOLD

    res, _p, _d = _daily(sf, date(2014, 12, 31), date(2020, 12, 31))
    assert res["metric_display_decimals"] == BACKTEST_METRIC_PCT_DECIMALS
    assert res["variant_labels"]["no_rebalance"]["label"] == VARIANT_LABEL_BUY_AND_HOLD


# ---------------------------------------------------------------------------
# F-6: Diagramme
# ---------------------------------------------------------------------------
def _strings(drawing):
    from reportlab.graphics.shapes import String
    from reportlab.pdfbase.pdfmetrics import stringWidth

    out = []
    for item in drawing.contents:
        if isinstance(item, String):
            w = stringWidth(item.text, item.fontName, item.fontSize)
            x0 = {"middle": item.x - w / 2, "end": item.x - w}.get(item.textAnchor, item.x)
            out.append((item.text, x0, item.y - 0.25 * item.fontSize, x0 + w, item.y + 0.8 * item.fontSize))
    return out


def _overlaps(boxes):
    hits = []
    for i, a in enumerate(boxes):
        for b in boxes[i + 1:]:
            if a[1] < b[3] and b[1] < a[3] and a[2] < b[4] and b[2] < a[4]:
                hits.append((a[0], b[0]))
    return hits


def _annual_paths():
    soll = [(y, 2_700_000_00 + (y - 2004) * 50_000_00 * (-1) ** y) for y in range(2004, 2025)]
    bm = [(y, 2_700_000_00 + (y - 2004) * 90_000_00) for y in range(2004, 2025)]
    dd = [{"year": y, "drawdown_bps": -((y * 37) % 3900)} for y in range(2004, 2025)]
    return soll, bm, dd


def _daily_paths():
    from services.backtest_strategy import _float_year_label

    days = _bdays(date(2014, 12, 31), date(2024, 12, 31))[::5]
    soll = [(_float_year_label(d), 1_000_000_00 + i * 10_000) for i, d in enumerate(days)]
    dd = [{"year": x, "drawdown_bps": 0 if i % 50 == 0 else -((i * 13) % 3300)} for i, (x, _v) in enumerate(soll)]
    return soll, soll, dd


@pytest.mark.parametrize("paths,resolution", [(_annual_paths, "annual"), (_daily_paths, "daily")])
def test_chart_labels_do_not_overlap_and_legend_sits_above_plot(paths, resolution):
    from services.pdf.components.drawdown_chart import make_drawdown_chart
    from services.pdf.components.wealth_chart import make_wealth_chart

    soll, bm, dd = paths()
    for drawing, top_mm in (
        (make_wealth_chart(soll, bm, height_mm=72.0, resolution=resolution), 8),
        (make_drawdown_chart(dd, dd, height_mm=42.0, resolution=resolution), 7),
    ):
        boxes = _strings(drawing)
        assert _overlaps(boxes) == []
        plot_top = drawing.height - top_mm * 72 / 25.4
        legend = [b for b in boxes if b[0] in ("SOLL-Strategie", "Benchmark")]
        assert len(legend) == 2 and all(b[2] >= plot_top for b in legend)


def test_annual_axis_starts_with_first_year_of_period():
    from services.pdf.styles import year_axis_labels

    labels = [t for _x, t in year_axis_labels(2004.0, 2024.0, "annual")]
    assert labels[0] == "2005" and labels[-1] == "2024" and "2004" not in labels
    daily = [t for _x, t in year_axis_labels(2014.9973, 2024.9973, "daily")]
    assert daily[0] == "2015" and daily[-1] == "2024"
    assert [t for _x, t in year_axis_labels(2004.0, 2024.0)][0] == "2004"  # Altaufrufer unveraendert
    from services.pdf.components.drawdown_chart import make_drawdown_chart
    from services.pdf.components.wealth_chart import make_wealth_chart

    soll, bm, dd = _annual_paths()  # Basis 2004 = Startwert, Zeitraum 2005-2024
    for drawing in (make_wealth_chart(soll, bm, height_mm=72.0, resolution="annual"),
                    make_drawdown_chart(dd, dd, height_mm=42.0, resolution="annual")):
        years = [b[0] for b in _strings(drawing) if re.fullmatch(r"\d{4}", b[0])]
        assert years[0] == "2005" and years[-1] == "2024" and "2004" not in years


def test_fitted_wealth_chart_keeps_full_width():
    from reportlab.lib.units import mm

    from services.pdf.components.wealth_chart import make_wealth_chart
    from services.pdf.documents.backtest import _section_title, _TitledFitChart

    soll, bm, _dd = _annual_paths()
    unit = _TitledFitChart(_section_title("Wertentwicklung in CHF"),
                           lambda h: make_wealth_chart(soll, bm, height_mm=h, resolution="annual"),
                           height=72 * mm, min_height=60 * mm)
    full_w = make_wealth_chart(soll, bm, height_mm=72.0).width
    w, h = unit.wrap(full_w, 66 * mm + 20)
    assert unit.drawing.width == pytest.approx(full_w)
    assert w == pytest.approx(full_w)
    assert 60 * mm <= unit.drawing.height < 72 * mm
    w2, _h2 = unit.wrap(full_w, 200 * mm)
    assert unit.drawing.height == pytest.approx(72 * mm)


# ---------------------------------------------------------------------------
# F-6: Seitenaufteilung des PDF
# ---------------------------------------------------------------------------
def _fee_data(first=2004, **over):
    from services.pdf.base import BacktestData

    years = list(range(first, 2025))
    net = [(y, 2_700_000_00 + (y - 2004) * 30_000_00) for y in years]
    gross = [(y, 2_700_000_00 + (y - 2004) * 85_000_00) for y in years]
    bm = [(y, 2_700_000_00 + (y - 2004) * 110_000_00) for y in years]
    metrics = {"cagr_bps": 115, "vol_bps": 1681, "sharpe_x100": 10, "max_drawdown_bps": 3970,
               "best_year_bps": 3220, "best_year_label": 2019, "worst_year_bps": -2830,
               "worst_year_label": 2008, "win_rate_x100": 6000, "positive_years": 12, "years_count": 20,
               "total_return_bps": 2580, "start_value_rappen": 2_700_000_00,
               "end_value_rappen": net[-1][1], "risk_free_bps": 77,
               "risk_free_basis": "historical_liquidity_same_period"}
    dd = [{"year": y, "drawdown_bps": -((y * 37) % 3900)} for y in years]
    base = dict(
        mandate_number="M-1", initial_value_rappen=2_700_000_00,
        soll_weights_bps={"equities": 7477, "bonds": 1070, "real_estate": 889, "alternatives": 300,
                          "liquidity": 264},
        start_year=first + 1, end_year=2024, soll_wealth_path_rappen=net, soll_drawdown_path_bps=dd,
        soll_metrics=metrics, benchmark_weights_bps={"equities": 6000, "bonds": 4000},
        benchmark_wealth_path_rappen=bm, benchmark_drawdown_path_bps=dd, benchmark_metrics=metrics,
        warnings=("Explorativer Vergleich; verbindliche Referenz bleibt die Hausmatrix-Version 1 "
                  "(Wachstumsorientiert), gültig ab 2026-12-25, CHF.",),
        strategy_fee_bps=120, soll_gross_wealth_path_rappen=gross, soll_gross_metrics=metrics,
        fee_basis="fee_agreement", fee_source="mandate_recommendation_run",
        fee_components=({"key": "advisory", "label": "Beratungsgebühr", "bps": 100},
                        {"key": "custody", "label": "Depot-/Verwahrgebühr", "bps": 20}),
        fee_deduction={"strategy": {"vat_status": "included", "vat_rate_bps": 810,
                                    "effective_annual_bps": 130}},
        return_currency="CHF", converted_currencies=("USD",),
        return_basis_series=[["Aktien", "TR"], ["Obligationen", "TR"]],
        data_source_series=[["Aktien", "Aktien Welt (Industrieländer)", ["USD"], "index_fund"],
                            ["Obligationen", "Anleihen USA (Gesamtmarkt, Investment Grade)", ["USD"],
                             "index_fund"]],
        input_evidence_hash="a40d1773" + "0" * 56,
    )
    base.update(over)
    return BacktestData(**base)


def _pages(data):
    from pypdf import PdfReader

    from services.pdf.base import PDFContext
    from services.pdf.reportlab_renderer import ReportLabRenderer

    ctx = PDFContext(mandate_name="T", advisor_name="A", report_date=date(2026, 12, 25),
                     base_currency="CHF", mandate_type="Anlageberatung", jurisdiction="CH")
    pdf = ReportLabRenderer().render_backtest(ctx, data)
    return [" ".join((p.extract_text() or "").split()) for p in PdfReader(io.BytesIO(pdf)).pages]


@pytest.mark.parametrize("resolution", ["annual", "daily"])
@pytest.mark.parametrize("with_warning", [True, False])
def test_pdf_has_no_lonely_fee_block_or_single_legal_line(resolution, with_warning):
    over = {"resolution_used": resolution}
    if not with_warning:
        over["warnings"] = ()
    if resolution == "daily":
        over["period_dates"] = {"anchor_date": "2014-12-31", "first_return_date": "2015-01-02",
                                "last_date": "2024-12-31"}
    pages = _pages(_fee_data(first=2014 if resolution == "daily" else 2004, **over))
    # H-314 W4-2 (Koordinator Punkte 1-3): der Kostenvergleich steht direkt bei
    # den Kennzahlen (nicht allein), der Anhang «Methodik und Grenzen» folgt.
    fee_page = next(p for p in pages if "Brutto und netto nach Kosten" in p)
    assert "CAGR (annualisiert)" in fee_page
    proof_page = next(p for p in pages if "Prüfnummer der Eingangsdaten" in p)
    assert "Rechtliche Hinweise" in proof_page
    start = next(i for i, p in enumerate(pages) if "Methodik und Grenzen" in p)
    method = " ".join(pages[start:])
    assert "jährliche Rückführung auf die Strategie" in method
    assert "repräsentativer Indizes" not in method
    main = pages[1]
    if resolution == "daily":
        assert "Zeitraum: 2015–2024 (Kurse 31.12.2014–31.12.2024)" in main
    else:
        assert "Zeitraum: 2005–2024 ·" in main.replace(" ", " ")
    kennzahlen = next(p for p in pages if "CAGR (annualisiert)" in p)
    assert "+1.15 %" in kennzahlen and "16.81 %" in kennzahlen


def test_pdf_notices_are_grouped_without_loss():
    from services.pdf.base import PDFContext
    from services.pdf.documents.backtest import _appendix_sections, _notices

    data = _fee_data()
    ctx = PDFContext(mandate_name="T", advisor_name="A", report_date=date(2026, 12, 25),
                     base_currency="CHF")
    notices = _notices(ctx, data)
    # H-314 W4-2 (Koordinator Punkt 1): Gliederung im Anhang «Methodik und Grenzen».
    groups = _appendix_sections(ctx, data)
    assert [h for h, _t in groups] == ["Datengrundlage", "Kosten", "Berechnung", "Kennzahlen", "Grenzen"]
    flat = " ".join(t for _h, texts in groups for t in texts)
    for n in notices:  # ohne Verlust: jeder Pflichthinweis steht im Anhang
        assert n["text"] in flat, n["key"]
    pages = _pages(data)
    start = next(i for i, p in enumerate(pages) if "Methodik und Grenzen" in p)
    appendix = " ".join(pages[start:])
    for heading in ("Datengrundlage:", "Kosten:", "Berechnung:", "Kennzahlen:", "Grenzen:"):
        assert heading in appendix
    assert "Datengrundlage:" not in pages[1], "Hinweise stehen wieder vor dem Ergebnis"
