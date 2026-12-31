"""PK-02 / PK-08 (H-323 M3-M5, H-361; A1188-01): Gesamtvermögen und Verlauf je
Vermögensbasis im Strategiedokument.

Befund (Basis #1182): Die Seiten 13/14 «Vermögensstruktur Gesamtvermögen»
wiederholten die Seiten 5/6 (nur Beratungsvermögen, ``target_allocation_bps``);
Immobilie, Vorsorge und Hypothek fehlten im unterschriebenen Dokument. Einen
Verlauf IST gegen SOLL und Kennzahlen je Basis gab es nicht. Zudem investierte
``total_allocation`` (SOLL Gesamtvermögen) die Liquiditätsreserve ausserhalb der
Strategie wie die Strategie.

Orakel unabhängig vom Produktcode (Fraction / Ganzzahlen). Etiketten gleich wie
im Beratungsbericht (Sektion 4) und wie Seite 5 des Strategiedokuments.
"""
from __future__ import annotations

import re
import sys
from fractions import Fraction
from io import BytesIO
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from services.portfolio_engine import PortfolioSummary  # noqa: E402
from services.portfolio_engine_gesamtvermoegen import _build_total_wealth_allocation  # noqa: E402

_BUCKETS = ("equities", "bonds", "real_estate", "alternatives", "liquidity")


def _summary(pension=0, **amounts):
    full = {b: int(amounts.get(b, 0)) for b in _BUCKETS}
    return PortfolioSummary(amounts_rappen=full, total_rappen=sum(full.values()) + pension,
                            pension_bound_rappen=pension)


# ------------------------------------------------------------ Engine (Reserve im SOLL)
WEIGHTS = {"equities": 7451, "bonds": 1059, "real_estate": 926, "alternatives": 300, "liquidity": 264}


def _oracle_target(financial: int, reserve: int, weights: dict) -> dict:
    """SOLL der Finanzbasis: Reserve bleibt Liquidität, Rest nach SAA (Fraction),
    Summe exakt = Finanzbasis (Rest in die grösste Klasse)."""
    rest = financial - reserve
    exact = {b: Fraction(rest * weights[b], 10_000) for b in _BUCKETS}
    out = {b: int(round(exact[b])) for b in _BUCKETS}
    out["liquidity"] += reserve
    out[max(_BUCKETS, key=lambda b: weights[b])] += financial - sum(out.values())
    return out


@pytest.mark.parametrize("reserve", [0, 1, 64_686_104, 269_999_999, 270_000_000, 300_000_000])
def test_total_soll_keeps_the_reserve_as_liquidity(reserve):
    """Fall MX-FOUNDATION-01: Finanzbasis 2'700'000, Fundament 1'500'000, Vorsorge
    1'970'000. Reserve 0, 1 Rappen, 646'861.04, Basis-1, Basis, über der Basis."""
    s = _summary(pension=197_000_000, equities=139_500_000, bonds=54_000_000, real_estate=240_000_000,
                 alternatives=13_500_000, liquidity=63_000_000)
    out = _build_total_wealth_allocation(s, 90_000_000, 617_000_000, WEIGHTS, direct_property_rappen=240_000_000,
                                         external_reserve_rappen=reserve)
    financial = 617_000_000 - 150_000_000 - 197_000_000
    assert financial == 270_000_000
    kept = min(reserve, financial)
    oracle = _oracle_target(financial, kept, WEIGHTS)
    oracle["real_estate"] += 150_000_000
    rows = {b: r for b, r in zip(_BUCKETS, out["allocation"])}
    assert {b: rows[b]["target_amount_rappen"] for b in _BUCKETS} == oracle
    assert out["reserve_kept_rappen"] == kept
    # IST unverändert, beide Seiten summieren exakt auf das Gesamtvermögen (10'000 bps)
    assert [rows[b]["current_amount_rappen"] for b in _BUCKETS] == [139_500_000, 54_000_000, 150_000_000,
                                                                      13_500_000, 63_000_000]
    for side in ("current", "target"):
        assert sum(r[f"{side}_amount_rappen"] for r in out["allocation"]) == 617_000_000
        assert sum(r[f"{side}_weight_bps"] for r in out["allocation"]) == 10_000
    pension = out["allocation"][-1]
    assert pension["is_pension_bound"] and pension["target_amount_rappen"] == pension["current_amount_rappen"] == 197_000_000


def test_total_soll_without_reserve_is_unchanged():
    """Ohne Reserve dieselbe SOLL-Aufteilung wie vorher (Default 0)."""
    s = _summary(equities=600, bonds=300, liquidity=100)
    a = _build_total_wealth_allocation(s, 0, 1000, WEIGHTS)
    b = _build_total_wealth_allocation(s, 0, 1000, WEIGHTS, external_reserve_rappen=0)
    assert a == b and a["reserve_kept_rappen"] == 0


# ------------------------------------------------------------ Überleitung
def _ws(**kw):
    base = {"gesamtvermoegen_rappen": 617_000_000, "beratungsvermoegen_rappen": 270_000_000,
            "immobilien_rappen": 240_000_000, "vorsorge_rappen": 197_000_000, "kredite_rappen": 90_000_000,
            "amount_currency": "CHF",
            "ausserhalb_beratung_rappen": {"immobilien": 240_000_000, "vorsorge": 197_000_000, "uebrige": 0}}
    base.update(kw)
    return base


def test_bridge_rows_sum_exactly_and_use_the_report_labels():
    from services.strategy_scope_view import total_wealth_bridge

    b = total_wealth_bridge(_ws(), strategy_base_rappen=205_313_900, reserve_rappen=64_686_100)
    assert b["status"] == "ok"
    rows = [(label, amount, kind) for label, amount, kind in b["rows"]]
    assert rows == [
        ("Beratungsvermögen", 270_000_000, "item"),
        ("davon Anlagestrategie (Strategiebasis)", 205_313_900, "sub"),
        ("davon Liquiditätsreserve (ausserhalb der Anlagestrategie)", 64_686_100, "sub"),
        ("Immobilien", 240_000_000, "item"),
        ("Vorsorge", 197_000_000, "item"),
        ("Vermögenswerte brutto", 707_000_000, "subtotal"),
        ("Kredite", 90_000_000, "minus"),
        ("Gesamtvermögen", 617_000_000, "total"),
    ]
    signed = {"item": 1, "minus": -1}
    assert sum(signed.get(k, 0) * a for _l, a, k in rows) == 617_000_000


def test_bridge_overlap_gets_its_own_label():
    """Liegt Vorsorge auch im Beratungsvermögen, ist der Teil ausserhalb ein
    anderer Wert als «Vorsorge» im Bericht -- also ein anderes Etikett."""
    from services.strategy_scope_view import total_wealth_bridge

    ws = _ws(beratungsvermoegen_rappen=300_000_000, gesamtvermoegen_rappen=617_000_000,
             ausserhalb_beratung_rappen={"immobilien": 240_000_000, "vorsorge": 167_000_000, "uebrige": 0})
    labels = [r[0] for r in total_wealth_bridge(ws, strategy_base_rappen=None, reserve_rappen=0)["rows"]]
    assert "Vorsorge ausserhalb des Beratungsvermögens" in labels and "Vorsorge" not in labels
    assert "Immobilien" in labels
    # dasselbe für Immobilien (z. B. Immobilienfonds im Beratungsvermögen)
    ws = _ws(beratungsvermoegen_rappen=300_000_000, gesamtvermoegen_rappen=617_000_000,
             ausserhalb_beratung_rappen={"immobilien": 210_000_000, "vorsorge": 197_000_000, "uebrige": 0})
    labels = [r[0] for r in total_wealth_bridge(ws, strategy_base_rappen=None, reserve_rappen=0)["rows"]]
    assert "Immobilien ausserhalb des Beratungsvermögens" in labels and "Immobilien" not in labels
    assert "Vorsorge" in labels


@pytest.mark.parametrize("ws,status", [
    ({"gesamtvermoegen_rappen": None}, "blocked"),
    ({"ausserhalb_beratung_rappen": None}, "blocked"),
    ({"gesamtvermoegen_rappen": 617_000_001}, "blocked"),  # geht nicht auf: nie zeigen
    ({"gesamtvermoegen_rappen": 270_000_000, "immobilien_rappen": 0, "vorsorge_rappen": 0, "kredite_rappen": 0,
      "ausserhalb_beratung_rappen": {"immobilien": 0, "vorsorge": 0, "uebrige": 0}}, "advisory_only"),
])
def test_bridge_status(ws, status):
    from services.strategy_scope_view import total_wealth_bridge

    assert total_wealth_bridge(_ws(**ws), strategy_base_rappen=1, reserve_rappen=0)["status"] == status


# ------------------------------------------------------------ Darstellung
def _text(flowables) -> str:
    from reportlab.platypus import SimpleDocTemplate

    from services.pdf.styles import PAGE_SIZE
    from pypdf import PdfReader

    buf = BytesIO()
    SimpleDocTemplate(buf, pagesize=PAGE_SIZE, leftMargin=34, rightMargin=34, topMargin=17,
                      bottomMargin=60).build(list(flowables))
    return "\n".join(p.extract_text() or "" for p in PdfReader(BytesIO(buf.getvalue())).pages)


def _flat(text: str) -> str:
    return " ".join(text.split())


def _alloc_view():
    from services.strategy_scope_view import total_wealth_allocation_rows

    s = _summary(pension=197_000_000, equities=139_500_000, bonds=54_000_000, real_estate=240_000_000,
                 alternatives=13_500_000, liquidity=63_000_000)
    return total_wealth_allocation_rows(_build_total_wealth_allocation(
        s, 90_000_000, 617_000_000, WEIGHTS, direct_property_rappen=240_000_000,
        external_reserve_rappen=64_686_104))


def _pcts(text: str, label: str) -> list[Fraction]:
    m = re.search(re.escape(label) + r" CHF [\d']+ (\d+\.\d) % CHF [\d']+ (\d+\.\d) %", _flat(text))
    return [Fraction(v) for v in m.groups()] if m else []


def test_total_wealth_page_shares_add_up_and_match_the_fraction_oracle():
    from services.pdf.components.gesamtvermoegen_scope import make_total_wealth_section
    from services.strategy_scope_view import total_wealth_bridge

    view = _alloc_view()
    text = _text(make_total_wealth_section(
        total_wealth_bridge(_ws(), strategy_base_rappen=205_313_900, reserve_rappen=64_686_100), view, currency="CHF"))
    assert "ZUSAMMENSETZUNG DES GESAMTVERMÖGENS" in text and "AUFTEILUNG IST UND SOLL" in text
    flat = _flat(text)
    for label in ("Beratungsvermögen CHF 2'700'000", "Immobilien + CHF 2'400'000", "Vorsorge + CHF 1'970'000",
                  "Kredite − CHF 900'000", "Gesamtvermögen = CHF 6'170'000"):
        assert label in flat, label
    labels = {"equities": "Aktien", "bonds": "Obligationen", "real_estate": "Immobilien inkl. Fundament",
              "alternatives": "Alternative", "liquidity": "Liquidität", "pension_bound": "Vorsorge (gebunden)"}
    ist, soll = [], []
    for row in view["rows"]:
        shown = _pcts(text, labels[row["key"]])
        assert len(shown) == 2, (row["key"], shown)
        for got, amount in zip(shown, (row["current_amount_rappen"], row["target_amount_rappen"])):
            exact = Fraction(amount * 100, 617_000_000)
            assert abs(got - exact) <= Fraction(1, 10), (row["key"], got, exact)  # Largest Remainder: < 1 Zehntel
        ist.append(shown[0])
        soll.append(shown[1])
    assert sum(ist) == 100 and sum(soll) == 100  # sichtbar 100.0 %
    assert _pcts(text, "Total Gesamtvermögen") == [100, 100]
    # SOLL-Liquidität = Reserve + 2.64 % der Strategiebasis (Reserve nicht investiert)
    liq = next(r for r in view["rows"] if r["key"] == "liquidity")
    assert liq["target_amount_rappen"] == 64_686_104 + round(Fraction((270_000_000 - 64_686_104) * 264, 10_000))
    assert "Fundament: direkt gehaltene Immobilien abzüglich Hypotheken (CHF 1'500'000)" in flat
    assert "IST (Gesamtvermögen)" in flat and "SOLL (Gesamtvermögen)" in flat


def test_total_wealth_page_without_other_wealth_is_one_sentence():
    from services.pdf.components.gesamtvermoegen_scope import make_total_wealth_section

    bridge = {"status": "advisory_only", "rows": [], "currency": "CHF", "total_rappen": 270_000_000}
    text = _text(make_total_wealth_section(bridge, _alloc_view(), currency="CHF"))
    assert "Gesamtvermögen = Beratungsvermögen (CHF 2'700'000)" in _flat(text)
    assert "AUFTEILUNG IST UND SOLL" not in text and "Anlageklasse" not in text


def test_total_wealth_table_is_withheld_when_bases_differ():
    from services.pdf.components.gesamtvermoegen_scope import make_total_wealth_section
    from services.strategy_scope_view import total_wealth_bridge

    view = _alloc_view()
    # Zeilen gehen auf ihre eigene Basis auf (CHF 1 mehr), die Basis weicht aber
    # vom erfassten Gesamtvermögen des Berichts ab.
    view["total_base_rappen"] = 617_000_100
    for row in view["rows"]:
        if row["key"] == "liquidity":
            row["current_amount_rappen"] += 100
            row["target_amount_rappen"] += 100
    text = _text(make_total_wealth_section(
        total_wealth_bridge(_ws(), strategy_base_rappen=205_313_900, reserve_rappen=64_686_100), view, currency="CHF"))
    assert "stimmt nicht mit dem erfassten Gesamtvermögen" in _flat(text) and "Total Gesamtvermögen" not in text


# ------------------------------------------------------------ Verlauf je Basis
def _payload():
    n = 4
    mc = {"year_labels": [2027, 2028, 2029, 2030], "reserve_accounting_basis": "ledger"}
    for i, side in enumerate(("target", "current", "total_target", "total_current")):
        for j, q in enumerate(("p10", "p50", "p90")):
            mc[f"{side}_{q}_series_rappen"] = [1_000_000 * (i + 1) + 10_000 * j + t for t in range(n)]
    for q in ("p5", "p25", "p75"):
        mc[f"target_{q}_series_rappen"] = mc["target_p50_series_rappen"]
    mc.update({"target_annualized_return_p50_bps": 490, "current_annualized_return_p50_bps": 430,
               "target_var_95_1y_bps": 1184, "current_var_95_1y_bps": 819,
               "target_volatility_1y_bps": 1144, "current_volatility_1y_bps": 776,
               "target_max_drawdown_p50_bps": 3360, "current_max_drawdown_p50_bps": 3571})
    return {"monte_carlo": mc, "external_reserve_rappen": 0}


def test_scope_projection_reads_each_side_from_its_own_series():
    from services.monte_carlo_paths import report_fan_from_artifact
    from services.strategy_scope_view import scope_projection

    p = _payload()
    view = scope_projection(p)
    fan = report_fan_from_artifact(p)
    mc = p["monte_carlo"]
    assert view["advisory"]["soll"] == {q: fan[q] for q in ("p10", "p50", "p90")}  # = Fächer des Berichts
    for scope, prefix in (("advisory", ""), ("total", "total_")):
        for side, src in (("ist", "current"), ("soll", "target")):
            if scope == "advisory" and side == "soll":
                continue
            assert view[scope][side] == {q: mc[f"{prefix}{src}_{q}_series_rappen"] for q in ("p10", "p50", "p90")}
    assert view["advisory"]["soll_metrics"] == {"return_bps": 490, "var_95_bps": 1184, "volatility_bps": 1144,
                                               "max_drawdown_bps": 3360}
    assert view["advisory"]["ist_metrics"] == {"return_bps": 430, "var_95_bps": 819, "volatility_bps": 776,
                                              "max_drawdown_bps": 3571}
    p["monte_carlo"]["total_target_p50_series_rappen"] = []
    assert scope_projection(p)["total"] is None


def test_scope_metrics_table_shows_values_and_never_copies_advisory_into_total():
    from services.pdf.components.gesamtvermoegen_scope import _metrics_table
    from services.strategy_scope_view import scope_projection

    text = _text(_metrics_table(scope_projection(_payload()), currency="CHF", target_note=None, current_note=None))
    flat = " ".join(text.split())
    assert "Rendite p.a. (Median, simuliert) 4.30 % 4.90 % nicht berechnet nicht berechnet" in flat
    assert "VaR 95 % −8.19 % −11.84 % nicht berechnet nicht berechnet" in flat
    assert "Volatilität 1 Jahr (simuliert) 7.76 % 11.44 % nicht berechnet nicht berechnet" in flat
    assert "Maximaler Verlust −35.71 % −33.60 % nicht berechnet nicht berechnet" in flat
    # Endwerte: IST/SOLL Beratung, IST/SOLL Gesamt (je letzte Spalte der Reihe)
    assert "Erwartetes Endvermögen Ende 2029 (Median) CHF 20'100 CHF 10'100 CHF 40'100 CHF 30'100" in flat
    assert "pessimistisch (P10) CHF 20'000 CHF 10'000 CHF 40'000 CHF 30'000" in flat


def test_advisory_only_has_no_total_page_and_one_basis():
    """Gesamtvermögen = Beratungsvermögen (Stiftung): keine Seite mit nur einem
    Satz, kein zweiter Gesamtpfad, der dieselben Werte anders zeigt."""
    from types import SimpleNamespace

    from services.pdf.components.gesamtvermoegen_scope import scope_projection_flowables, total_wealth_flowables

    only = _ws(gesamtvermoegen_rappen=270_000_000, immobilien_rappen=0, vorsorge_rappen=0, kredite_rappen=0,
               ausserhalb_beratung_rappen={"immobilien": 0, "vorsorge": 0, "uebrige": 0})
    data = SimpleNamespace(wealth_summary=only, strategy_base_rappen=270_000_000, external_reserve_rappen=0,
                           total_allocation=None, scope_payload=_payload())
    assert total_wealth_flowables(data, currency="CHF") == []
    flat = _flat(_text(scope_projection_flowables(data, currency="CHF")))
    assert "Gesamtvermögen = Beratungsvermögen (CHF 2'700'000)" in flat
    assert "nicht berechnet" not in flat and "Gesamtvermögen: Verlauf" not in flat
    assert "Erwartetes Endvermögen Ende 2029 (Median) CHF 20'100 CHF 10'100" in flat
    assert "CHF 40'100" not in flat and "CHF 30'100" not in flat  # Gesamtpfad nicht gezeigt
    # mit weiterem Vermögen: Seite und beide Basen
    full = SimpleNamespace(**{**vars(data), "wealth_summary": _ws()})
    assert total_wealth_flowables(full, currency="CHF") != []
    assert "CHF 40'100" in _flat(_text(scope_projection_flowables(full, currency="CHF")))


def test_scope_chart_uses_one_axis_for_ist_and_soll():
    from services.pdf.components.gesamtvermoegen_scope import scope_chart
    from reportlab.graphics.shapes import PolyLine

    soll = {"p10": [0, 1], "p50": [0, 2], "p90": [0, 3]}
    ist = {"p10": [0, 1], "p50": [0, 9_000_000_00], "p90": [0, 9_000_000_00]}
    d = scope_chart(soll, ist, {"time_axis": ["2027", "2028"]}, currency="CHF", width_mm=100)
    ys = [pts[-1] for line in d.contents if isinstance(line, PolyLine) for pts in [line.points]]
    # das IST-Maximum liegt innerhalb der Fläche (gemeinsame Skala, nichts abgeschnitten)
    assert max(ys) <= d.height


# ------------------------------------------------------------ Ende-zu-Ende
from tests.test_h306_dc_rechnung import session_factory  # noqa: E402,F401  (Fixture)


def _pages(pdf: bytes) -> list[str]:
    from pypdf import PdfReader

    return [p.extract_text() or "" for p in PdfReader(BytesIO(pdf)).pages]


def test_strategy_document_shows_total_wealth_like_the_report(session_factory):  # noqa: F811
    """MX-FOUNDATION-01 (Immobilie, Vorsorge, Hypothek): die Überleitung trägt
    dieselben Etiketten und Werte wie Sektion 4 des Berichts; die Kennzahlen
    der Seite «Verlauf je Vermögensbasis» sind dieselben wie auf «Unsere
    Empfehlung» und in der SOLL/IST-Tabelle derselben Datei."""
    from routers.pdf_reports import get_advisory_report_pdf, get_anlagestrategie_pdf
    from services.recommendation_release_gate import mandate_tenant_id
    from tests.client_onboarding_fixture import ensure_test_legal_profile, satisfy_contract_layer
    from tests.test_h306_dc_rechnung import EXT_A, HOLD_A, _request, _seed

    with session_factory() as s:
        m, adv = _seed(s, HOLD_A, EXT_A[:3])
        ensure_test_legal_profile(s, mandate_tenant_id(s, m))
        satisfy_contract_layer(s, m)
        s.commit()
        report = " ".join(" ".join(_pages(get_advisory_report_pdf(m.id, request=_request(), db=s,
                                                                 current_user=adv).body)).split())
        pages = _pages(get_anlagestrategie_pdf(m.id, _request(), db=s, current_user=adv).body)
    flat = [" ".join(p.split()) for p in pages]
    total_pages = [p for p in flat if "ZUSAMMENSETZUNG DES GESAMTVERMÖGENS" in p]
    assert len(total_pages) == 1, "genau eine Gesamtvermögensseite"
    page = total_pages[0]
    for label, amount in (("Gesamtvermögen", "6'170'000"), ("Beratungsvermögen", "2'700'000"),
                          ("Immobilien", "2'400'000"), ("Vorsorge", "1'970'000"), ("Kredite", "900'000")):
        assert f"{label} CHF {amount}" in report, label  # Bericht Sektion 4
        assert re.search(rf"{label} [+−=]? ?CHF {amount}", page), label  # gleiches Etikett, gleicher Wert
    assert "AUFTEILUNG IST UND SOLL AUF DEM GESAMTVERMÖGEN" in page and "Total Gesamtvermögen CHF 6'170'000" in page
    # Die alte Wiederholung der Seiten 5/6 unter «Gesamtvermögen» ist weg
    assert not any("SUBANLAGEKLASSEN - GESAMTVERMÖGEN" in p for p in flat)
    # Reserve der Seite 5 = Zeile der Überleitung
    reserve = re.search(r"Liquiditätsreserve \(ausserhalb der Anlagestrategie\) CHF ([\d']+)", " ".join(flat)).group(1)
    assert f"davon Liquiditätsreserve (ausserhalb der Anlagestrategie) CHF {reserve}" in page
    # SOLL Liquidität (Gesamtvermögen) = Reserve + Liquidität der Strategiebasis (Seite 5)
    strat_liq = re.search(r"● Liquidität \d+\.\d % CHF ([\d']+) Total Anlagestrategie", " ".join(flat)).group(1)
    soll_liq = re.search(r"Liquidität CHF [\d']+ \d+\.\d % CHF ([\d']+) \d+\.\d %", page).group(1)
    chf = lambda text: int(text.replace("'", ""))  # noqa: E731
    assert chf(soll_liq) == chf(reserve) + chf(strat_liq), (soll_liq, reserve, strat_liq)
    verlauf = next(i for i, p in enumerate(flat) if "VERLAUF UND KENNZAHLEN JE VERMÖGENSBASIS" in p)
    table = " ".join(flat[verlauf:verlauf + 2])
    empfehlung = next(p for p in flat if "SOLL/IST-VERGLEICH" in p)
    var_soll = re.search(r"VAR 95 % (−?\d+\.\d\d %)", empfehlung).group(1)
    assert re.search(rf"VaR 95 % −?\d+\.\d\d % {var_soll} nicht berechnet", table), var_soll
    median_soll, median_ist = re.search(
        r"Erwartetes Endvermögen Ende \d{4} \(Median\) (CHF -?[\d']+) (CHF -?[\d']+)", empfehlung).groups()
    assert re.search(rf"\(Median\) {median_ist} {median_soll} CHF", table), (median_ist, median_soll)


def test_generate_keeps_the_reserve_in_the_total_soll(session_factory):  # noqa: F811
    """Auch der generate-Pfad (App) hält die Reserve ausserhalb der Strategie im
    SOLL des Gesamtvermögens als Liquidität (der Rebuild fürs PDF: E2E oben)."""
    from models.users import User
    from services.portfolio_engine import generate_target_allocation
    from tests.test_portfolio_generate_after_saa_recalc import _seed_foundation

    with session_factory() as s:
        mandate = _seed_foundation(s)
        adv = s.query(User).filter(User.id == "advisor-1").one()
        gen = generate_target_allocation(db=s, mandate=mandate, user_id=adv.id, preferences=None)
    total = gen["total_allocation"]
    reserve = int(gen["external_reserve_rappen"])
    assert reserve > 0 and int(total["reserve_kept_rappen"]) == reserve
    liquidity = total["allocation"][_BUCKETS.index("liquidity")]
    assert int(liquidity["target_amount_rappen"]) >= reserve
    assert sum(int(r["target_amount_rappen"]) for r in total["allocation"]) == int(total["total_base_rappen"])
