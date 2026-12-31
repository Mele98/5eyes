"""PK-36b: Befunde des Pruefers A1201 (H-369) zu eigenen Fonds im Backtest und
im Depot-Check.

* P1-1  Depot-Check-PDF brach ab 9 eigenen Fonds mit LayoutError ab
        (``_FitOrFlow`` gab eine zu lange Tabelle ungeteilt an den Rahmen).
* P2-1  «Datenquelle für alle Reihen … ohne Umrechnung» trotz USD-Fonds.
* P2-2  Texte «mit NAV-Reihe» auch ohne verwendetes Fondsjahr.
* P2-3  Fonds-NAV (TER enthalten) gegen Ersatzreihen/Vergleichsgroesse vor Kosten.
* P2-4  ``known_at`` in keinem Produktaufrufer; Textvergleich der Zeitstempel.
* P2-5  Kreuzkurs (Referenzwaehrung != CHF) ohne Test.
* P3    Leser gegen doppelte Verzinsung, Spalte «Basis», Herkunft je Kennzahl,
        Sperrtitel, Mandat ohne Firma (strikt), Mutantenluecken (Kalender-
        Gueltigkeit, Versionszaehler, Monatsreferenzkurse, Zuercher Datum).

Fester Stichtag 02.01.2027 (Daten), Orakel unabhaengig mit ``Fraction``.
"""
from __future__ import annotations

import ast
import datetime
import io
import json
from datetime import date
from fractions import Fraction

import pytest

from tests.test_pk36_nav_im_backtest import (  # noqa: F401 - Fixture und Helfer
    BACKEND, EX_DAY, EX_DIST, EX_NAV, NAV_YE, SOLL, T0, TODAY, YEARS, _batch, _blocked, _classes, _end, _fx,
    _fund_rows, _mandate, _oracle_end_wealth, _oracle_fund_returns, _pdfs, _run, _seed_fund, _seed_fx,
    last_session, sf,
)
from models.mandates import Mandate
from models.nav_history import FundNavSeries
from models.review import Product
from services.fund_nav_series import read_fund_series

LONG = "Hausfonds Obligationen Unternehmensanleihen Schwellenländer Hartwährung abgesichert Tranche {i} USD"


def _pages(pdf: bytes) -> list[str]:
    from pypdf import PdfReader

    return [" ".join((p.extract_text() or "").split()) for p in PdfReader(io.BytesIO(pdf)).pages]


def _many_funds(sf, n: int, *, name=LONG):
    """``n`` eigene Obligationenfonds (USD), Fondsjahre gestaffelt (Mischfall)."""
    _classes(sf)
    _seed_fx(sf)
    positions = []
    with sf() as s:
        for i in range(n):
            s.add(Product(id=f"p-m{i}", tenant_id="t-a", isin=None, product_name=name.format(i=i + 1),
                          product_type="Fonds", asset_class="Obligationen", currency="USD", is_active=1,
                          created_at=T0, updated_at=T0))
            positions.append((f"p-m{i}", 3500 // n))
        s.commit()
    for i in range(n):
        _batch(sf, tenant="t-a", product=f"p-m{i}", series_id=f"sm{i}", rows=_fund_rows(range(2018 + (i % 2), 2024)),
               mode="create", decided_at="2026-12-20T09:15:00.000Z")
    return _mandate(sf, positions=(*positions, ("p-other", 4000 - 3500 // n * n), ("p-eq", 5500), ("p-liq", 500)))


# ---------------------------------------------------------------------------
# P1-1: lange Fondstabellen fliessen, Kopf auf jeder Fortsetzungsseite
# A1201b P1-1: nie ein Tabellenkopf allein am Seitenende, nie eine Seite nur
# mit Kopf (Blockanalyse: Textzeilen je Seite nach ihrer Hoehe, ohne Fusszeile).
# ---------------------------------------------------------------------------
_XLONG_BASE = "Hausfonds " + "Obligationen Unternehmensanleihen Schwellenländer Hartwährung " * 6
XLONG = _XLONG_BASE[:300 - len(" Tranche 1 USD")].rstrip() + " Tranche {i} USD"
TABLE_HEADS = ("Position Anteil Herkunft der Renditen Basis", "Kennzahl der SOLL-Strategie Herkunft")
FOOTER_TOP_PT = 50  # Fusszeile (Seitenrand unten) gehoert nicht zum Inhalt


def _page_lines(pdf: bytes) -> list[list[tuple[int, str]]]:
    """Je Seite die Textzeilen ``(Hoehe in pt, Text)`` von oben nach unten;
    Laeufe auf derselben Grundlinie bilden eine Zeile (wie Textbloecke)."""
    from pypdf import PdfReader

    pages = []
    for page in PdfReader(io.BytesIO(pdf)).pages:
        runs: dict[int, list[str]] = {}

        def visit(text, cm, tm, _font, _size, runs=runs):
            if text.strip():
                runs.setdefault(round(tm[5] * cm[3] + cm[5]), []).append(" ".join(text.split()))

        page.extract_text(visitor_text=visit)
        pages.append(sorted(((y, " ".join(parts)) for y, parts in runs.items() if y >= FOOTER_TOP_PT),
                            key=lambda line: -line[0]))
    return pages


def _assert_no_orphan_table_head(pdf: bytes, case) -> None:
    for number, lines in enumerate(_page_lines(pdf), 1):
        texts = [text for _y, text in lines]
        assert texts, (case, number, "leere Seite")
        assert texts[-1] not in TABLE_HEADS, (case, number, "Kopf allein am Seitenende")
        assert not all(text in TABLE_HEADS for text in texts), (case, number, "Seite nur mit Kopf")
        for head, marker in ((TABLE_HEADS[0], "freigegeben am"), (TABLE_HEADS[1], "Fondsdaten: ")):
            rows = [i for i, text in enumerate(texts) if marker in text]
            if rows:  # jede Seite mit Zeilen hat den Kopf darueber
                assert head in texts[:rows[0]], (case, number, head)


@pytest.mark.parametrize("n,name", [(1, LONG), (8, LONG), (9, LONG), (14, LONG), (20, LONG), (40, LONG),
                                    (60, LONG), (100, LONG), (1, XLONG), (14, XLONG)])
def test_depotcheck_and_backtest_pdf_render_any_number_of_funds_with_repeated_header(sf, n, name):
    assert len(XLONG.format(i=1)) == 300
    mid = _many_funds(sf, n, name=name)
    data, perf, _bt, _dc, bt, dc = _pdfs(sf, mid)  # vorher: LayoutError ab 9 Fonds im Depot-Check
    assert len(data.fund_series_rows) == n and len(perf["fund_series_rows"]) == n
    for kind, pdf in (("bt", bt), ("dc", dc)):
        _assert_no_orphan_table_head(pdf, (kind, n, len(name)))
        pages = _pages(pdf)
        with_rows = [i for i, t in enumerate(pages) if "freigegeben am 20.12.2026" in t]
        assert with_rows, "Fondstabelle fehlt"
        text = " ".join(pages)
        for k in range(1, n + 1):
            assert f"Tranche {k} USD" in text
    # Keine Seite endet mit dem Titel allein: der Titel steht mit Kopf und erster Zeile.
    for t in _pages(dc):
        if t.upper().rstrip().endswith("DATENGRUNDLAGE EIGENER FONDS"):
            pytest.fail("Titel allein am Seitenende")


@pytest.mark.parametrize("split_in_row", [0, 1])
def test_orphan_head_check_finds_the_reviewers_case(split_in_row):
    """Positiv-/Negativkontrolle der Blockanalyse: mit ``splitInRow`` (wie
    f5d3d8f0) setzt ReportLab den Kopf ueber einen leeren Zeilenteil ans
    Seitenende -- die Pruefung meldet ihn; ohne ``splitInRow`` nicht."""
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table

    style = getSampleStyleSheet()["Normal"]
    head = [Paragraph(h, style) for h in ("Position", "Anteil", "Herkunft der Renditen", "Basis")]
    row = [Paragraph("Fonds " * 30, style), Paragraph("1 %", style),
           Paragraph("freigegeben am 20.12.2026 " + "Herkunft " * 60, style), Paragraph("TR", style)]
    buf = io.BytesIO()
    SimpleDocTemplate(buf, pagesize=A4).build([
        Paragraph("Einleitung", style), Spacer(1, 650),
        Table([head, row, row], repeatRows=1, splitInRow=split_in_row, colWidths=[100, 50, 200, 100])])
    if split_in_row:
        with pytest.raises(AssertionError, match="Kopf allein"):
            _assert_no_orphan_table_head(buf.getvalue(), "Positivkontrolle")
    else:
        _assert_no_orphan_table_head(buf.getvalue(), "Negativkontrolle")


def test_fit_or_flow_splits_a_first_table_that_does_not_fit_the_rest_of_the_page():
    """Klasse des Fehlers fuer jede Depot-Check-Seite (alle Seiten laufen
    durch ``_FitOrFlow``): eine erste Tabelle, die nicht in den Rest passt,
    wird geteilt statt ungeteilt an den Rahmen gegeben."""
    from reportlab.lib.pagesizes import A4
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table
    from reportlab.lib.styles import getSampleStyleSheet

    from services.pdf.documents.depotcheck import _BodyStart, _fit_page_bodies

    style = getSampleStyleSheet()["Normal"]
    table = Table([["Kopf", "Wert"]] + [[f"Zeile {i}", str(i)] for i in range(60)], repeatRows=1)
    story = _fit_page_bodies([Spacer(1, 500), _BodyStart(), table, Spacer(1, 10), Paragraph("Ende", style)])
    buf = io.BytesIO()
    SimpleDocTemplate(buf, pagesize=A4).build(story)
    pages = _pages(buf.getvalue())
    assert len(pages) >= 2 and all("Kopf" in p for p in pages if "Zeile" in p)


def test_depotcheck_other_long_tables_flow_as_well():
    """Jedes Kunden-PDF mit ``_FitOrFlow`` (nur der Depot-Check) und langen
    Tabellen: 60 Zielpositionen, 40 Laender, 40 Sektoren rendern."""
    from dataclasses import replace

    from services.pdf.reportlab_renderer import ReportLabRenderer
    from tests.pdf.test_depotcheck_soll_analysis import _context, _data

    dense = replace(
        _data(),
        soll_country_exposure_bps={f"Land mit sehr langem Namen {i:02d}": 250 for i in range(40)},
        soll_sector_exposure_bps={f"Sektor mit sehr langem Namen {i:02d}": 250 for i in range(40)},
        top_positions=[{"product_name": LONG.format(i=i), "sub_asset_class": f"Subanlageklasse {i:02d}",
                        "weight_bps": 160, "amount_rappen": 1_600_000} for i in range(60)])
    pages = _pages(ReportLabRenderer().render_depotcheck(_context(), dense))
    assert sum("Tranche" in p for p in pages) >= 2


def test_no_other_pdf_module_shrinks_content_to_fit():
    """Wächter: Einpassen (KeepInFrame) nur im Depot-Check-Baustein, der
    lange Inhalte teilt; kein weiteres Kunden-PDF schrumpft Tabellen."""
    users = []
    for path in (BACKEND / "services" / "pdf").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        if any(isinstance(n, ast.Name) and n.id == "KeepInFrame" for n in ast.walk(tree)):
            users.append(path.relative_to(BACKEND).as_posix())
    assert users == ["services/pdf/documents/depotcheck.py"]


# ---------------------------------------------------------------------------
# P2-1: Datenquelle nennt die Fondsreihe mit ihrer Umrechnung
# ---------------------------------------------------------------------------
def test_data_source_notice_names_the_fund_series_and_its_conversion(sf):
    _classes(sf)
    _seed_fund(sf, years=range(2020, 2024))
    _seed_fx(sf)
    res = _run(sf, _mandate(sf))
    text = {n["key"]: n["text"] for n in res["required_notices"]}["data_source"]
    assert "Datenquelle für alle Reihen" not in text
    assert "Hausfonds Obligationen USD: eigene NAV-Reihe des Fonds (USD), ungesichert in CHF umgerechnet" in text
    assert ["Hausfonds Obligationen USD", None, ["USD"], "fund_nav"] in res["data_source_series"]


def test_without_used_fund_years_the_data_source_and_notices_are_unchanged(sf):
    _classes(sf)
    _seed_fx(sf)
    mid = _mandate(sf)
    base = _run(sf, mid)
    _seed_fund(sf, years=range(2021, 2024))  # 2 Fondsjahre: ganz Ersatzreihe
    short = _run(sf, mid)
    assert short["fund_series"][0]["status"] == "proxy_short" and short["fund_series_used"] is False
    assert short["data_source_series"] == base["data_source_series"]
    assert short["required_notices"] == base["required_notices"]  # P2-2: kein «NAV-Reihe»
    assert short["relative_metrics"] == base["relative_metrics"] and short["annual_table"] == base["annual_table"]
    assert short["series_cost_basis"] == base["series_cost_basis"] and "fund_costs" not in short


# ---------------------------------------------------------------------------
# P2-2: Texte «NAV-Reihe» nur mit verwendeten Fondsjahren (Backtest, Depot-Check, App)
# ---------------------------------------------------------------------------
def test_pdfs_without_used_fund_years_do_not_claim_the_nav_series(sf):
    _classes(sf)
    _seed_fx(sf)
    _seed_fund(sf, years=range(2021, 2024))
    data, perf, bt, dc, _b, _d = _pdfs(sf, _mandate(sf))
    assert data.fund_series_rows and data.fund_series_used is False and perf["fund_series_used"] is False
    for text in (bt, dc):
        assert "dessen NAV-Reihe" not in text and "rechnen mit der freigegebenen NAV-Reihe" not in text
        assert "freigegebener NAV-Reihe" not in text and "eigene Fonds mit Fondskosten im NAV" not in text
        assert "Fondsdaten erst ab 2022, das sind 2 von mindestens 3 vollen Kalenderjahren" in text
    assert "je Anlageklasse mit einer Ersatzreihe, nicht mit den Produkten einer Umsetzung" in bt


def test_app_reads_the_server_notices_and_has_no_own_nav_text():
    """App: Hinweise kommen vom Server (``required_notices``); der Baustein
    fuer eigene Fonds formuliert keinen eigenen Satz zur NAV-Reihe."""
    js = (BACKEND.parent / "ares-desktop" / "frontend" / "backtest-view.js").read_text(encoding="utf-8")
    assert "NAV-Reihe" not in js and "Ersatzreihe" not in js and "TER" not in js.replace("TERM", "")


# ---------------------------------------------------------------------------
# P2-3: brutto/netto -- Fonds-NAV mit TER, Vergleich nicht gleichwertig
# ---------------------------------------------------------------------------
# A1201b P2-3 (Pruefer): Fonds-NAV = Ersatzreihe brutto nach TER 1.5 %. Der
# Abzug TER x (1 + g) schwankt mit g: TE 39 bp, obwohl der Fonds genau den
# Proxy abbildet (TER 0 -> TE 0). Darum auch den TE nicht ausweisen.
TE_G = {2019: 2500, 2020: -3000, 2021: 1800, 2022: -1200, 2023: 3000}


def _proxy_fund_after_ter(sf, ter=Fraction(15, 1000)):
    """Aktienklasse = g je Jahr, eigener Aktienfonds (CHF) = (1 + g)(1 - TER)."""
    from models.snapshots import AssetClassAnnualReturn

    with sf() as s:
        for y, g in TE_G.items():
            for de in ("Aktien", "Obligationen", "Immobilien", "Alternative", "Liquiditaet"):
                s.add(AssetClassAnnualReturn(id=f"cr-{y}-{de}", year=y, asset_class=de, sub_asset_class=None,
                                             return_bps=g if de == "Aktien" else 30, source="test",
                                             return_currency="CHF", return_basis="TR",
                                             calendar_version="ares-trading-calendar/test",
                                             created_at=T0, updated_at=T0))
        s.commit()
    micros, rows = 100 * 10**6, [(last_session("XNYS", 2018), "100.000000", None)]
    for y, g in TE_G.items():
        micros = round(Fraction(micros) * (1 + Fraction(g, 10000)) * (1 - ter))
        rows.append((last_session("XNYS", y), f"{micros // 10**6}.{micros % 10**6:06d}", None))
    _batch(sf, tenant="t-a", product="p-eq", series_id="s-eq", rows=rows, mode="create", ccy="CHF", basis="TR",
           complete=None, decided_at="2026-12-20T09:15:00.000Z")
    weights = {"equities": 10000, "bonds": 0, "real_estate": 0, "alternatives": 0, "liquidity": 0}
    return rows, _mandate(sf, positions=(("p-eq", 10000),), weights=weights), weights


def test_fund_years_after_ter_make_cagr_difference_ir_and_te_not_shown(sf):
    rows, mid, bench = _proxy_fund_after_ter(sf)
    res = _run(sf, mid, benchmark_weights_bps=bench)
    assert res["fund_series_used"] is True and res["fund_costs"]["asymmetric"] is True
    # Orakel unabhaengig: Differenz Fonds - Proxy je Jahr (Fraction), Stichprobenstd.
    navs = [Fraction(r[1]) for r in rows]
    diffs = [(navs[i + 1] / navs[i] - 1) * 10000 - g for i, g in enumerate(TE_G.values())]
    mean = sum(diffs) / len(diffs)
    te = float(sum((d - mean) ** 2 for d in diffs) / (len(diffs) - 1)) ** 0.5
    assert 38.5 < te < 39.5  # ganz aus den Fondskosten: der Fonds bildet den Proxy genau ab
    windows = [k for k in ("standard", "rolling_5") if (res["relative_metrics"][k] or {}).get("gross")]
    assert "standard" in windows
    for key in windows:
        block = res["relative_metrics"][key]["gross"]
        assert block["te_bps"] is None and block["cagr_diff_bps"] is None and block["ir_x100"] is None
        assert block["active_mean_bps"] is None and "te_bps" in block["not_shown"]["keys"]
        assert block["not_shown"]["text"] == ("nicht ausgewiesen: eigene Fonds mit Fondskosten im NAV, "
                                              "Vergleichsgrösse vor Kosten")
    assert all(r["active_gross_bps"] is None for r in res["annual_table"]["rows"])
    assert res["series_cost_basis"]["soll"] == "vor Gebühren, eigene Fonds mit Fondskosten im NAV"
    notices = {n["key"]: n["text"] for n in res["required_notices"]}
    assert notices["fund_costs"].startswith(
        "Fondsdaten eigener Fonds nach deren laufenden Fondskosten (TER); Ersatzreihen und Vergleichsgrösse "
        "vor Kosten. Der Vergleich ist darum nicht gleichwertig: Differenz CAGR, Tracking Error, Information "
        "Ratio und jährliche Differenz werden nicht ausgewiesen")
    assert "Tracking Error bleibt" not in json.dumps(res, ensure_ascii=False)
    assert res["comparison"]["fund_costs_not_equivalent"] is True


def test_fund_costs_block_is_symmetric_with_index_fund_proxies_and_never_double_counts():
    from core.customer_terms import (
        FUND_SERIES_COSTS_ASSUMED_FEE_TEXT, FUND_SERIES_COSTS_FEE_TEXT, FUND_SERIES_COSTS_FUNDS_TEXT,
        fund_costs_block,
    )

    used = [{"fund_years": [2021, 2022, 2023]}]
    etf = [["Aktien", "Aktien Welt", ["USD"], "index_fund"], ["Obligationen", "Obli", ["CHF"], "index_fund"],
           ["Hausfonds", None, ["USD"], "fund_nav"]]
    block = fund_costs_block(used, etf)
    assert block == {"asymmetric": False, "text": FUND_SERIES_COSTS_FUNDS_TEXT}
    index = [["Aktien", "Aktien Welt", ["USD"], "index_tr"], ["Hausfonds", None, ["USD"], "fund_nav"]]
    assert fund_costs_block(used, index)["asymmetric"] is True
    assert fund_costs_block([{"fund_years": []}], index) is None
    # Gebuehren: Vereinbarung ohne TER -> keine Doppelzaehlung; freie Annahme -> Hinweis.
    assert FUND_SERIES_COSTS_FEE_TEXT in fund_costs_block(used, etf, fee_basis="fee_agreement", fee_bps=80)["text"]
    assert FUND_SERIES_COSTS_ASSUMED_FEE_TEXT in fund_costs_block(used, etf, fee_basis="user_input", fee_bps=80)["text"]
    assert fund_costs_block(used, etf, fee_basis="user_input", fee_bps=0)["text"] == FUND_SERIES_COSTS_FUNDS_TEXT


def test_pdf_labels_the_strategy_after_ter_and_hides_the_difference(sf):
    _classes(sf)
    _seed_fund(sf, years=range(2020, 2024))
    _seed_fx(sf)
    data, perf, bt, dc, _b, _d = _pdfs(sf, _mandate(sf))
    assert "Strategie vor Gebühren, eigene Fonds mit Fondskosten im NAV" in bt
    assert "SOLL-Strategie (vor Gebühren, eigene Fonds mit Fondskosten im NAV)" in dc
    assert "nicht ausgewiesen" in bt
    assert "Fondsdaten eigener Fonds nach deren laufenden Fondskosten (TER)" in bt
    assert "Fondsdaten eigener Fonds nach deren laufenden Fondskosten (TER)" in dc


# ---------------------------------------------------------------------------
# P2-4: Wissensstand in jedem Produktaufrufer, Zeitpunkte statt Text
# ---------------------------------------------------------------------------
def _two_versions(sf):
    _seed_fund(sf, years=range(2018, 2023), decided_at="2026-06-01T08:00:00.000Z")
    _batch(sf, tenant="t-a", product="p-fund", series_id="s-p-fund", rows=_fund_rows([2023]), mode="extend",
           decided_at="2026-12-20T09:30:00.000Z")


@pytest.mark.parametrize("known_at,version", [
    ("2026-12-20T09:30:00.000Z", 2),          # genau die Freigabe: eingeschlossen
    ("2026-12-20T09:29:59.999Z", 1),          # 1 ms davor: nicht
    ("2026-12-20T10:30:00+01:00", 2),         # derselbe Zeitpunkt mit Zone
    ("2026-12-20T10:15:00+01:00", 1),         # 09:15Z (Text «10:15» > «09:30» war falsch)
    ("2026-12-20T09:15:00.000Z", 1),
])
def test_known_at_is_compared_as_an_instant(sf, known_at, version):
    _two_versions(sf)
    with sf() as s:
        assert read_fund_series(s, "t-a", ["p-fund"], known_at=known_at)["p-fund"].version == version


def test_known_at_without_time_zone_is_rejected(sf):
    _two_versions(sf)
    with sf() as s, pytest.raises(ValueError):
        read_fund_series(s, "t-a", ["p-fund"], known_at="2026-12-20T09:30:00")


def test_evidence_stores_the_effective_knowledge_state_and_replays_it(sf):
    _classes(sf)
    _seed_fx(sf)
    _two_versions(sf)
    mid = _mandate(sf)
    live = _run(sf, mid)
    item = live["fund_series"][0]
    assert item["known_at"] == "2026-12-20T09:30:00.000Z" and item["known_at_source"] == "latest_approval"
    again = _run(sf, mid, known_at=item["known_at"])
    assert again["soll"]["rebalanced"]["wealth_path_rappen"] == live["soll"]["rebalanced"]["wealth_path_rappen"]
    assert again["fund_series"][0]["returns_exact"] == item["returns_exact"]


def test_depotcheck_performance_uses_the_knowledge_state_of_the_stored_analysis(sf):
    from types import SimpleNamespace

    from routers.pdf_reports import _build_depotcheck_performance
    from services.backtest_strategy import fund_series_binding

    _classes(sf)
    _seed_fx(sf)
    _two_versions(sf)
    mid = _mandate(sf)
    gate = SimpleNamespace(is_hidden=False, advisor_message=None, to_payload=lambda: {"is_hidden": False})
    bench = {"weights_bps": {"equities": 5000, "bonds": 4500, "real_estate": 0, "alternatives": 0,
                             "liquidity": 500}, "status": {"status": "available"}}
    with sf() as s:
        mandate = s.get(Mandate, mid)
        old = _build_depotcheck_performance(mandate, s, gate, benchmark=bench, known_at="2026-07-01T00:00:00.000Z")
        now = _build_depotcheck_performance(mandate, s, gate, benchmark=bench)
        bind_old = fund_series_binding(s, mandate, known_at="2026-07-01T00:00:00.000Z")
        bind_now = fund_series_binding(s, mandate)
    # Damals reichte die Reihe bis 2022: der Nachdruck sperrt (nie der heutige Stand).
    assert old["data_pending"] is True and "reichen bis 30.12.2022" in old["note"]
    assert now["data_pending"] is False and now["fund_series_known_at"] is None
    assert bind_old[0][2] == 1 and bind_now[0][2] == 2 and bind_old != bind_now


def test_stored_depotcheck_reprint_names_changed_fund_data(sf):
    """A1201b P2-2: der Hinweis vergleicht die gespeicherte Bindung mit der
    heutigen und erscheint nur, wenn der Vergleich gezeigt wird."""
    from routers.pdf_reports import _depotcheck_fund_note
    from services.backtest_strategy import fund_series_binding

    _classes(sf)
    _seed_fx(sf)
    _two_versions(sf)
    mid = _mandate(sf)
    shown, pending = {"data_pending": False}, {"data_pending": True}

    def stored(s, mandate, known_at=None):  # wie gespeichert (kanonisches JSON)
        return {"result": {"fund_series_binding": json.loads(json.dumps(
            fund_series_binding(s, mandate, known_at=known_at)))}}

    with sf() as s:
        mandate = s.get(Mandate, mid)
        assert _depotcheck_fund_note(s, mandate, None, None, shown) is None  # ohne Analyse: Live-Stand
        same = stored(s, mandate)
        assert _depotcheck_fund_note(s, mandate, same, "2026-12-20T09:30:00.000Z", shown) is None  # unveraendert
        old = stored(s, mandate, "2026-12-20T08:30:00+01:00")  # vor Fassung 2
        note = _depotcheck_fund_note(s, mandate, old, "2026-12-20T08:30:00+01:00", shown)
        assert _depotcheck_fund_note(s, mandate, old, "2026-12-20T08:30:00+01:00", pending) is None
    assert note == ("Fondsdaten eigener Fonds: Der Performancevergleich zeigt den Stand des gespeicherten "
                    "Depot-Checks vom 20.12.2026; NAV-Reihe oder Wechselkurse wurden seither erfasst, "
                    "nachgeführt oder ersetzt. Für den aktuellen Stand den Depot-Check neu speichern.")


def test_depotcheck_data_passes_the_analysis_knowledge_state():
    """Der Performancevergleich bekommt den Wissensstand der Analyse (Name,
    nie eine Konstante) und der Hinweis haengt am Eingabenhinweis."""
    tree = ast.parse((BACKEND / "routers/pdf_reports.py").read_text(encoding="utf-8"))
    fn = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_build_depotcheck_data")
    calls = [n for n in ast.walk(fn) if isinstance(n, ast.Call) and getattr(n.func, "id", "") in
             ("_build_depotcheck_performance", "_depotcheck_fund_note", "analysis_created_at")]
    names = {c.func.id for c in calls}
    assert names == {"_build_depotcheck_performance", "_depotcheck_fund_note", "analysis_created_at"}
    perf = next(c for c in calls if c.func.id == "_build_depotcheck_performance")
    kw = next(k for k in perf.keywords if k.arg == "known_at")
    assert isinstance(kw.value, ast.Name) and kw.value.id == "fund_known_at"


def test_analysis_created_at_is_the_knowledge_state(sf):
    from models.snapshots import DepotCheckAnalysisSnapshot
    from services.depot_check_snapshot import analysis_created_at

    with sf() as s:
        assert analysis_created_at(s, None) is None
        pending = DepotCheckAnalysisSnapshot(id="dca-1", created_at="2026-12-31T10:00:00.000Z")
        s.add(pending)  # eben angelegt, noch nicht geschrieben
        assert analysis_created_at(s, {"analysis_snapshot_id": "dca-1"}) == "2026-12-31T10:00:00.000Z"
        s.expunge(pending)
        assert analysis_created_at(s, {"analysis_snapshot_id": "dca-unbekannt"}) is None


def _calls(path, name):
    tree = ast.parse((BACKEND / path).read_text(encoding="utf-8"))
    return [n for n in ast.walk(tree) if isinstance(n, ast.Call)
            and getattr(n.func, "id", getattr(n.func, "attr", None)) == name]


@pytest.mark.parametrize("path,name,kwarg", [
    ("routers/allocation.py", "run_strategy_backtest", "strict_tenant"),
    ("routers/pdf_reports.py", "run_strategy_backtest", "strict_tenant"),
    ("routers/pdf_reports.py", "run_strategy_backtest", "known_at"),
    ("routers/pdf_reports.py", "_build_backtest_data", "known_at"),
    ("routers/pdf_reports.py", "_build_depotcheck_performance", "known_at"),
    ("routers/pdf_reports.py", "ensure_current_depot_check_analysis", "fund_series_binding"),
    ("routers/allocation.py", "build_depot_check_analysis", "fund_series_binding"),
    # A1201b P3-6 / P2-2: Bindung wie der Backtest unter strikter Trennung;
    # der Nachdruck rechnet mit der gespeicherten Bindung.
    ("routers/pdf_reports.py", "fund_series_binding", "strict_tenant"),
    ("routers/allocation.py", "fund_series_binding", "strict_tenant"),
    ("routers/pdf_reports.py", "_build_depotcheck_performance", "fund_replay"),
    ("routers/pdf_reports.py", "run_strategy_backtest", "fund_replay"),
])
def test_every_product_caller_passes_the_binding(path, name, kwarg):
    """Lehre A1201: eine Eigenschaft gilt erst, wenn jeder Produktaufrufer sie
    uebergibt (nicht nur die Tests)."""
    calls = _calls(path, name)
    assert calls, (path, name)
    if name == "_build_backtest_data":
        calls = [c for c in calls if any(k.arg == "benchmark_reference" for k in c.keywords)]  # Depot-Check
    assert all(any(k.arg == kwarg for k in c.keywords) for c in calls), (path, name, kwarg)


# ---------------------------------------------------------------------------
# P2-5: Kreuzkurs ueber CHF (Referenzwaehrung EUR), Probe des Pruefers
# ---------------------------------------------------------------------------
USD_NAV = {2018: "100.00", 2019: "104.30", 2020: "109.85", 2021: "106.10", 2022: "95.42", 2023: "99.07"}


def _usd_rate(d):
    return 9000 + (d.year - 2018) * 37 + d.day


def _eur_rate(d):
    return 10800 - (d.year - 2018) * 51 + 2 * d.day


def test_cross_rate_over_chf_for_a_usd_fund_in_an_eur_mandate(sf):
    _classes(sf)
    rows = []
    for y in range(2018, 2024):
        if y == 2021:
            rows.append((EX_DAY, EX_NAV, EX_DIST))
        rows.append((last_session("XNYS", y), USD_NAV[y], None))
    _batch(sf, tenant="t-a", product="p-fund", series_id="s-f", rows=rows, mode="create",
           decided_at="2026-12-20T09:15:00.000Z")
    usd, eur = [], []
    for y in range(2018, 2024):
        d = date(y, 12, 15)
        while d.year == y:
            if d.weekday() < 5 and not (d.month == 12 and d.day == 31):  # kein Fixing am 31.12.
                usd.append((d, _usd_rate(d)))
                eur.append((d, _eur_rate(d)))
            d += datetime.timedelta(days=1)
    _fx(sf, "USD", usd)
    _fx(sf, "EUR", eur)
    res = _run(sf, _mandate(sf, base_currency="EUR"))
    assert not res.get("blocked"), res.get("blocked")
    (item,) = res["fund_series"]

    def fx_day(y):
        d = last_session("XNYS", y)
        while d.weekday() >= 5 or (d.month == 12 and d.day == 31):
            d -= datetime.timedelta(days=1)
        return d

    oracle = {}
    for y in YEARS:
        g = Fraction(USD_NAV[y]) / Fraction(USD_NAV[y - 1])
        if y == 2021:
            g = (Fraction(EX_NAV) + Fraction(EX_DIST)) / Fraction(USD_NAV[2020]) * Fraction(USD_NAV[2021]) / Fraction(EX_NAV)
        a, b = fx_day(y), fx_day(y - 1)
        oracle[y] = g * Fraction(_usd_rate(a), _eur_rate(a)) / Fraction(_usd_rate(b), _eur_rate(b)) - 1
    assert {int(y): Fraction(v) for y, v in item["returns_exact"].items()} == oracle
    used = item["fx_used"][last_session("XNYS", 2023).isoformat()]
    assert used["reference"][1] == _eur_rate(fx_day(2023)) and used["native"][1] == _usd_rate(fx_day(2023))
    row = res["fund_series_rows"][0]
    assert row[3].endswith("in EUR umgerechnet (Fondswährung USD)")


# ---------------------------------------------------------------------------
# P3
# ---------------------------------------------------------------------------
def test_reader_blocks_a_tr_series_that_carries_a_distribution(sf):
    _batch(sf, tenant="t-a", product="p-fund", series_id="s-tr", basis="TR", complete=None, mode="create",
           decided_at="2026-12-20T09:15:00.000Z",
           rows=[(date(2022, 3, 7), "100.00", None), (date(2022, 8, 10), "101.00", "2.00")])
    with sf() as s:
        snap = read_fund_series(s, "t-a", ["p-fund"])["p-fund"]
    assert snap.cause == "state_inconsistent"  # nie 103/100 statt 101/100


def test_basis_column_is_empty_for_a_position_fully_on_the_proxy(sf):
    _classes(sf)
    _seed_fund(sf, years=range(2021, 2024))
    _seed_fx(sf)
    row = _run(sf, _mandate(sf))["fund_series_rows"][0]
    assert row[3] == "–"


def test_metric_origin_groups_funds_without_duplicates_and_names_proxy_years(sf):
    from core.customer_terms import fund_metric_origin_rows

    rows = fund_metric_origin_rows([
        {"label": "A", "fund_years": [2019, 2020, 2021], "proxy_years": []},
        {"label": "B", "fund_years": [2020, 2021, 2022], "proxy_years": [2019]},
        {"label": "C", "fund_years": [2019, 2020, 2021], "proxy_years": []},
        {"label": "D", "fund_years": [], "proxy_years": [2019, 2020]},
    ])
    assert len(rows) == 1
    assert rows[0][1] == ("Fondsdaten: A, C (2019–2021); B (2020–2022, davor Ersatzreihe 2019); übrige "
                          "Positionen: Ersatzreihe Anlageklasse; D: Ersatzreihe Anlageklasse (weniger als 3 "
                          "volle Fondsjahre)")


def test_approval_date_is_the_zurich_calendar_day(sf):
    _classes(sf)
    _seed_fund(sf, decided_at="2026-12-20T23:30:00.000Z")  # Zuerich: 21.12.2026, 00:30
    _seed_fx(sf)
    res = _run(sf, _mandate(sf))
    assert res["fund_series"][0]["approved_on"] == "2026-12-21"
    assert "freigegeben am 21.12.2026" in res["fund_series_rows"][0][2]


def test_price_return_block_page_names_the_reason(sf):
    _classes(sf)
    _seed_fund(sf, complete=None)
    _seed_fx(sf)
    _data, perf, bt, dc, _b, _d = _pdfs(sf, _mandate(sf))
    assert "Backtest nicht gerechnet: Fondsdaten nicht verwendbar".upper() in bt.upper()
    assert "Keine historischen Daten verfügbar".upper() not in bt.upper()
    assert "Vollständigkeit der Ausschüttungen nicht bestätigt" in bt and "Vollständigkeit der Ausschüttungen" in dc


def test_mandate_without_firm_blocks_under_strict_isolation(sf):
    _classes(sf)
    _seed_fx(sf)
    _seed_fund(sf, tenant="main", product="p-fund", series_id="s-main")
    mid = _mandate(sf, tenant=None)
    blocked = _blocked(_run(sf, mid, strict_tenant=True), "tenant_missing")
    assert "keiner Firma zugeordnet" in blocked["message"]
    assert _run(sf, mid)["fund_series"][0]["series_id"] == "s-main"  # Einzelfirma (Tier 1) wie bisher


def test_calendar_valid_only_after_the_last_valuation_day_does_not_count(sf):
    """Mutantenluecke A3: ab 30.12.2023 gilt ein zweiter Kalender (XSWX); am
    31.12. ist er der gueltige, sein letzter Handelstag 2023 (29.12.) liegt
    aber vor seinem Beginn -> nicht belegt, Sperre (nie der Vortageskalender)."""
    from models.nav_history import FundNavCalendarPeriod, FundNavImportBatch

    _classes(sf)
    _seed_fund(sf)
    _seed_fx(sf)
    with sf() as s:
        batch = s.query(FundNavImportBatch).filter(FundNavImportBatch.series_id == "s-p-fund").one()
        s.add(FundNavCalendarPeriod(id="cal-2", tenant_id="t-a", series_id="s-p-fund", calendar="XSWX",
                                    reference="Prospekt Ziff. 5", valid_from="2023-12-30", batch_id=batch.id))
        s.commit()
    blocked = _blocked(_run(sf, _mandate(sf)), "year_end")
    assert "Bewertungskalender nicht belegt" in blocked["message"]


def test_version_counter_that_does_not_match_the_approvals_blocks(sf):
    """Mutantenluecke A13."""
    _classes(sf)
    _seed_fx(sf)
    _seed_fund(sf)
    with sf() as s:
        s.get(FundNavSeries, "s-p-fund").version = 2  # Zustand und Angaben passen, Zaehler nicht
        s.commit()
    _blocked(_run(sf, _mandate(sf)), "state_inconsistent")


def test_monthly_reference_fx_rates_never_count_for_funds(sf):
    """Mutantenluecke A20: nur eine Monatsreferenz am Jahresende -> Sperre."""
    _classes(sf)
    _seed_fund(sf)
    _seed_fx(sf, years=range(2018, 2023))
    _fx(sf, "USD", [(last_session("XNYS", 2023), 8414)], source="reference:snb-monthly")
    assert _blocked(_run(sf, _mandate(sf)), "fx")["ccy"] == "USD"

