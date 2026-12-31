"""H-306 (CIO-Punkt): Herkunft je Renditereihe ausweisen.

Die Standard-Jahresrenditen (annual_returns_backfill.DEFAULT_SYMBOL_MAP) sind
fuer alle Hauptanlageklassen USD-Proxies (Aktien Welt, US-Anleihen,
US-Immobilienaktien, Gold, US-Geldmarkt), die in die Referenzwaehrung
umgerechnet werden. Ohne Hinweis las sich «Obligationen» wie die
CHF-Obligationen des Mandats. Jetzt je Reihe: neutraler Proxy-Name (keine
Marken), Ursprungswaehrung, «ungesichert in CHF umgerechnet», dazu der
Methodikhinweis -- in JSON/App (required_notices), Backtest-PDF und Depotcheck.
Keine Rechenaenderung.
"""
from __future__ import annotations

import datetime as _dt
import io
import re

from tests.test_h292_bt01_backtest_fx import _annual, _chf_proxy_set, _fx, _mandate, _run, sf  # noqa: F401

BALANCED = {"equities": 4500, "bonds": 3500, "real_estate": 1000, "alternatives": 500, "liquidity": 500}
SYMBOLS = {"Aktien": "URTH", "Obligationen": "AGG", "Immobilien": "VNQ", "Alternative": "GLD",
           "Liquiditaet": "BIL"}
# H-349 P2-1: Art der Reihe hinter dem neutralen Namen. D1-8 (H-328 P1-1): ein
# CHF-Mandat rechnet Obligationen/Liquiditaet mit Schweizer Reihen (vorher:
# «Anleihen USA (Gesamtmarkt, Investment Grade) (ETF, nach Fondskosten) (USD),
# ungesichert in CHF umgerechnet»).
# d1chf2 (H-354 P3-4/P2-F): veroeffentlichte Jahreswerte mit Quelle; Immobilien Schweiz in CHF.
LINE_BONDS = ("Obligationen: Ersatzreihe Anleihen Schweiz (Investment Grade) (Index, Gesamtrendite; Quelle: SIX, "
              "veröffentlichte Jahreswerte) (CHF), ohne Umrechnung")
LINE_REAL_ESTATE = ("Immobilien: Ersatzreihe Immobilien Schweiz (Fonds und Gesellschaften) (ETF, nach Fondskosten) "
                    "(CHF), ohne Umrechnung")
# d1chf3 (H-354 B-6): derselbe Begriff wie in der Tabelle «Datengrundlage» des PDF.
LINE_LIQUIDITY = "Liquidität: Ersatzreihe Geldmarkt Schweiz (Zinssatz, modellierter Zinsertrag) (CHF), ohne Umrechnung"
# H-318a F-2: Indexfonds-Kurse sind benannt; die Ersatzreihen bilden das Mandat nicht ab.
# d1chf3 (H-354 B-7): Reihen schon in CHF -> ohne «in CHF» (vorher: «... des Mandats in CHF ab»).
METHOD = ("Renditen börsengehandelter Indexfonds (nach deren laufenden Fondskosten), keine Indexwerte: "
          "Aktien, Immobilien, Alternative. Die Ersatzreihen bilden nicht die Anlageklassen des Mandats ab.")
TABLE_ROWS = ("Aktien Aktien Welt (Industrieländer) ETF (nach Fondskosten) USD ungesichert in CHF umgerechnet Gesamtrendite",
              "Obligationen Anleihen Schweiz (Investment Grade) Index (veröffentlichte Jahreswerte; Quelle: SIX) CHF keine (in CHF) "
              "Gesamtrendite",
              "Immobilien Immobilien Schweiz (Fonds und Gesellschaften) ETF (nach Fondskosten) CHF keine (in CHF) "
              "Gesamtrendite",
              "Liquidität Geldmarkt Schweiz Zinssatz CHF keine (in CHF) modellierter Zinsertrag (SARON)")


def _usd_proxies(SF, chf_set=True):
    for y in range(2015, 2025):
        for de, sym in SYMBOLS.items():
            _annual(SF, y, {de: 400 + (y - 2015) * 10}, currency="USD", source=f"backfill:{sym}")
    _fx(SF, "USD", [(f"{y}-12-31", 9000 + (y - 2014) * 50) for y in range(2014, 2025)])
    if chf_set:
        # D1-8 (H-328 P1-1): CHF-Mandat -> Obligationen/Liquiditaet aus Schweizer Reihen.
        _chf_proxy_set(SF, range(2015, 2025), bonds_bps=150, liquidity_bps=40, real_estate_bps=260)


def _notice(res, key="data_source"):
    return next(n["text"] for n in res["required_notices"] if n["key"] == key)


def test_json_notice_names_proxy_currency_and_conversion(sf):  # noqa: F811
    _usd_proxies(sf)
    res = _run(sf, _mandate(sf, weights=BALANCED), start_year=2015, end_year=2024)
    text = _notice(res)
    assert LINE_BONDS in text and LINE_LIQUIDITY in text and LINE_REAL_ESTATE in text
    assert ("Aktien: Ersatzreihe Aktien Welt (Industrieländer) (ETF, nach Fondskosten) (USD), ungesichert in CHF "
            "umgerechnet") in text
    assert "Anleihen USA" not in text and "Geldmarkt USA" not in text
    assert METHOD in text
    for brand in ("URTH", "AGG", "VNQ", "GLD", "BIL", "iShares", "MSCI", "Vanguard", "SPDR"):
        assert not re.search(rf"\b{brand}\b", text), brand
    assert res["data_source_series"][1] == ["Obligationen", "Anleihen Schweiz (Investment Grade)", ["CHF"],
                                            "index_published_annual"]


def test_native_series_without_proxy_name_has_no_method_claim(sf):  # noqa: F811
    for y in range(2015, 2025):
        _annual(sf, y, {de: 300 for de in SYMBOLS}, currency="CHF", source="admin")
    res = _run(sf, _mandate(sf, weights=BALANCED), start_year=2015, end_year=2024)
    text = _notice(res)
    # H-314 W4-2 Punkt 1: gleiche Datengrundlage aller Reihen in einem Satz.
    assert text.startswith("Datenquelle für alle Reihen (")
    assert "Obligationen" in text.split("):")[0]
    assert "erfasste Renditereihe (CHF), ohne Umrechnung" in text
    assert "Proxy" not in text and "Ersatzreihe" not in text


def test_pdf_backtest_and_depotcheck_show_the_lines(sf):  # noqa: F811
    from pypdf import PdfReader

    from models.mandates import Mandate
    from routers.pdf_reports import _build_backtest_data
    from services.pdf.base import DepotCheckData, PDFContext
    from services.pdf.reportlab_renderer import ReportLabRenderer
    from tests.test_h306_depotcheck_performance_basis import _presentation

    _usd_proxies(sf)
    mid = _mandate(sf, weights=BALANCED)
    with sf() as s:
        data = _build_backtest_data(s.get(Mandate, mid), s, start_year=2015, end_year=2024,
                                    benchmark_weights_bps=None)
    ctx = PDFContext(mandate_name="T", advisor_name="A", report_date=_dt.date(2026, 12, 22),
                     base_currency="CHF")

    def flat(pdf):
        return " ".join("\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(pdf)).pages).split())

    bt = flat(ReportLabRenderer().render_backtest(ctx, data))
    # D1-8: Backtest-PDF zeigt die Herkunft als Tabelle «Datengrundlage».
    assert all(row in bt for row in TABLE_ROWS), bt
    assert "Die Ersatzreihen bilden nicht die Anlageklassen des Mandats ab." in bt  # d1chf3 (B-7)
    perf = _presentation(data_source_series=[list(x) for x in data.data_source_series])
    dc = flat(ReportLabRenderer().render_depotcheck(ctx, DepotCheckData(
        mandate_number="M-1", total_advisory_wealth_rappen=1_000_000_00,
        target_allocation_bps={"equities": 6000, "bonds": 4000}, performance=perf)))
    assert LINE_BONDS in dc and METHOD in dc


def test_app_renders_required_notices():
    from pathlib import Path

    main = (Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend" / "ares-main-12.js").read_text(
        encoding="utf-8")
    assert "(data.required_notices || []).map(" in main
