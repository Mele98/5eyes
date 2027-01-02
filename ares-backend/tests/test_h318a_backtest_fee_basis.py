"""H-318a F-1 (Pruefer B1): ohne Empfehlungslauf rechnete der Backtest mit der
HEUTIGEN Firmen-Policy (``is_current``) statt mit der Kostenbasis der Strategie.

Repro B1: Strategie an Policy v1 (Beratung 1.00 % + Depot 0.20 %), heute v2
(1.50 % + 0.20 %), MWST 8.1 %, kein Lauf -> 170 bp x 1.081 = 183.77 bp statt
120 bp x 1.081 = 129.72 bp. Regel jetzt (wie die Prognose, nie die heutige
Policy): gespeicherte ``mandate_cost_basis`` der Soll-Allokation, bei
Altbestand die Policy-Version der Soll-Allokation, sonst brutto mit Grund.
"""
from __future__ import annotations

import json
import uuid
from fractions import Fraction

from models.allocation import OptimizerPolicy, TargetAllocation
from models.mandates import Mandate
from models.review import RecommendationRun
from models.tenant import Tenant
from tests.test_h292_bt01_backtest_fx import DE, _annual, _mandate, _now, _run, sf  # noqa: F401

W = {"equities": 5000, "bonds": 3000, "real_estate": 1000, "alternatives": 500, "liquidity": 500}
R = {2018: (-800, 50, 300, -200, -50), 2019: (2500, 300, 900, 600, -60), 2020: (400, 100, 700, 300, -70),
     2021: (2100, -150, 600, 800, -75), 2022: (-1700, -1100, -1500, -300, -20), 2023: (1500, 700, 400, 200, 120)}


def _fee(advisory):
    return json.dumps({"default_advisory_fee_bps": advisory, "management_fee_bps": 0, "custody_fee_bps": 20,
                       "platform_fee_bps": 0, "onboarding_fee_bps": 0, "entry_fee_bps": 0})


def _seed(SF, *, ta_policy_fee, firm_fee=150, run_fee="none", stored_basis=None):
    mid = _mandate(SF, weights=W)
    for y, vals in R.items():
        _annual(SF, y, dict(zip(DE, vals)), currency="CHF")
    t = _now()
    with SF() as s:
        m = s.get(Mandate, mid)
        ta = s.query(TargetAllocation).filter(TargetAllocation.mandate_id == mid).one()
        old = s.get(OptimizerPolicy, ta.policy_id)
        old.fee_model_json = None if ta_policy_fee is None else _fee(ta_policy_fee)
        old.is_current = 0
        s.add(OptimizerPolicy(id=str(uuid.uuid4()), policy_name="T", version=2, is_current=1, valid_from=t,
                              optimizer_engine="goal_based_v1", max_real_estate_bps=2000,
                              max_alternatives_bps=1000, min_liquidity_bps=0, created_by=ta.set_by,
                              created_at=t, updated_at=t, fee_model_json=_fee(firm_fee)))
        if stored_basis is not None:
            ctx = json.loads(ta.effective_constraints_json or "{}")
            ctx["mandate_cost_basis"] = stored_basis
            ta.effective_constraints_json = json.dumps(ctx)
        if run_fee != "none":
            s.add(RecommendationRun(id=str(uuid.uuid4()), mandate_id=mid, client_id=m.client_id,
                                    target_allocation_id=ta.id, policy_id=old.id, run_type="t",
                                    fee_assumptions_json=_fee(run_fee), result_status="Final",
                                    created_by=ta.set_by, created_at=t, updated_at=t))
        if s.get(Tenant, "main") is None:
            s.add(Tenant(id="main", display_name="T", slug="main", vat_liable=1, vat_rate_bps=810,
                         created_at=t, updated_at=t))
        s.commit()
    return mid


def _oracle_end(c: Fraction) -> Fraction:
    v = Fraction(100_000_00)
    for vals in R.values():
        r = sum(Fraction(W[k] * x, 10_000 * 10_000) for k, x in zip(W, vals))
        v *= (1 + r) * (1 - c)
    return v


def _costs(res):
    return next(n["text"] for n in res["required_notices"] if n["key"] == "costs")


def test_no_run_uses_the_policy_version_of_the_strategy_never_todays(sf):  # noqa: F811
    res = _run(sf, _seed(sf, ta_policy_fee=100))
    assert res["strategy_fee_bps"] == 120, "heutige Policy (170 bp) statt Strategie (120 bp)"
    assert res["fee_deduction"]["strategy"]["effective_annual_bps"] == 129.72
    end = res["soll"]["rebalanced"]["metrics"]["end_value_rappen"]
    assert abs(end - _oracle_end(Fraction(12972, 1_000_000))) <= 1  # B1: 11'135'797 Rp.
    assert end == 11_135_797
    assert res["fee_source"] == "strategy_cost_basis"
    costs = _costs(res)
    assert "Gebührenvorgabe der Firma bei der Berechnung dieser Strategie" in costs  # fee6
    assert "aktuelle Gebührenvorgabe der Firma" not in costs


def test_no_run_prefers_the_stored_cost_basis_of_the_strategy(sf):  # noqa: F811
    basis = {"status": "net_of_mandate_fees", "components": [
        {"key": "default_advisory_fee_bps", "label": "Beratung", "rate_bps": 80}]}
    res = _run(sf, _seed(sf, ta_policy_fee=100, stored_basis=basis))
    assert res["strategy_fee_bps"] == 80


def test_no_run_stored_gross_basis_stays_gross(sf):  # noqa: F811
    gross = {"status": "gross_before_mandate_fees", "components": []}
    res = _run(sf, _seed(sf, ta_policy_fee=100, stored_basis=gross))
    assert res["fee_basis"] == "gross" and res["strategy_fee_bps"] == 0  # gespeichert brutto, wie die Prognose


def test_no_basis_at_all_is_gross_with_reason_never_todays_policy(sf):  # noqa: F811
    res = _run(sf, _seed(sf, ta_policy_fee=None))
    assert res["fee_basis"] == "gross" and res["strategy_fee_bps"] == 0
    assert any("Kostenbasis der Strategie nicht gespeichert" in w for w in res["warnings"])


def test_run_still_wins(sf):  # noqa: F811
    res = _run(sf, _seed(sf, ta_policy_fee=100, run_fee=90))
    # fee6d: Altlauf ohne festgehaltene Herkunft -- Gebuehren des Laufs, Herkunft unbelegt.
    assert res["strategy_fee_bps"] == 110 and res["fee_source"] == "recommendation_run_origin_undocumented"


# ---------------------------------------------------------------------------
# F-2 (TER-Teil), F-4, F-7: PDF und Hinweise
# ---------------------------------------------------------------------------
# H-349 P2-1: die Kostenbasis folgt der Art je Reihe (viertes Element).
_FUND_SERIES = [["Aktien", "Aktien Welt (Industrieländer)", ["USD"], "index_fund"],
                ["Obligationen", "Anleihen USA (Gesamtmarkt, Investment Grade)", ["USD"], "index_fund"]]


def _pdf_data(**kw):
    from services.pdf.base import BacktestData

    path = lambda end: [(2020, end // 2), (2021, int(end * 0.75)), (2022, end)]  # noqa: E731
    base = dict(
        mandate_number="M-1", initial_value_rappen=1_000_000_00,
        soll_weights_bps={"equities": 6000, "bonds": 4000, "real_estate": 0, "alternatives": 0, "liquidity": 0},
        start_year=2020, end_year=2022,
        soll_wealth_path_rappen=path(1_080_000_00), soll_gross_wealth_path_rappen=path(1_100_000_00),
        benchmark_weights_bps={"equities": 6000, "bonds": 4000, "real_estate": 0, "alternatives": 0, "liquidity": 0},
        benchmark_wealth_path_rappen=path(1_100_000_00),
        strategy_fee_bps=120, fee_basis="fee_agreement", fee_source="mandate_recommendation_run",
        fee_components=[{"key": "default_advisory_fee_bps", "label": "Beratung", "bps": 100},
                        {"key": "custody_fee_bps", "label": "Depot", "bps": 20}],
        fee_deduction={"strategy": {"annual_bps": 120, "vat_status": "vat_added", "vat_rate_bps": 810,
                                    "effective_annual_bps": 129.72}},
        data_source_series=_FUND_SERIES,
    )
    base.update(kw)
    return BacktestData(**base)


def _blob(data):
    import datetime as _dt

    from services.pdf.base import PDFContext
    from services.pdf.documents.backtest import build_backtest_flowables

    ctx = PDFContext(mandate_name="Test", advisor_name="A", report_date=_dt.date(2026, 6, 8), base_currency="CHF")
    flows = build_backtest_flowables(ctx, data)
    out = []

    def walk(f):
        for attr in ("text", "_text"):
            if getattr(f, attr, None):
                out.append(str(getattr(f, attr)))
                break
        for child in (getattr(f, "_content", None) or []) + [getattr(f, "_title", None), getattr(f, "_chart", None)]:
            if child is not None:
                walk(child)
        for s in getattr(f, "contents", None) or []:
            if getattr(s, "text", None) is not None:
                out.append(str(s.text))
            walk(s)

    for f in flows:
        walk(f)
    return "\n".join(out)


def test_f2_fund_series_name_fund_costs_included_never_ter_not_deducted():
    blob = _blob(_pdf_data())
    assert "Fondskosten sind bereits enthalten" in blob
    assert "Produktkosten (TER) der Anlageinstrumente sind nicht abgezogen" not in blob
    assert "nicht direkt investierbar" not in blob
    assert "Vergleichsindex investierbar über Indexfonds, nach deren Fondskosten" in blob
    # reine Indexreihen (kein Fonds-Proxy): alter, ehrlicher Wortlaut bleibt
    index_blob = _blob(_pdf_data(data_source_series=[["Aktien", None, ["CHF"]], ["Obligationen", None, ["CHF"]]]))
    assert "Produktkosten (TER) der Anlageinstrumente sind nicht abgezogen" in index_blob
    assert "nicht direkt investierbar" in index_blob


def test_f2_notices_and_benchmark_ter_is_an_additional_assumption():
    from core.customer_terms import required_notices
    from core.fee_agreement import with_side_fee_notices

    def costs(series):
        n = required_notices(currency="CHF", resolution_used="annual", fee_label="1.20 %", fee_basis="fee_agreement",
                             return_currency="CHF", converted_currencies=None,
                             fee_components=[("Beratung", "1.00 %")], fee_source="mandate_recommendation_run",
                             benchmark_present=True, benchmark_fee_label=None, data_source_series=series)
        return next(x["text"] for x in n if x["key"] == "costs")

    assert "Fondskosten sind" in costs(_FUND_SERIES) and "TER) der Anlageinstrumente sind nicht" not in costs(_FUND_SERIES)
    assert "nach deren Fondskosten" in costs(_FUND_SERIES)
    assert "Benchmark vor Gebühren (brutto)" in costs([["Aktien", None, ["CHF"]]])
    notices = [{"key": "costs", "text": "x"}]
    out = with_side_fee_notices(notices, {"product_costs_bps": 20}, None, True, "funds")
    text = next(x["text"] for x in out if x["key"] == "costs")
    assert "zusätzliche Annahme" in text and "Indexreihen vor Produktkosten" not in text


def test_f4_cost_column_shows_the_effective_rate_including_vat():
    blob = _blob(_pdf_data())
    assert "1.20 % zzgl. MWST 8.1 % = 1.30 %" in blob


def _legend(data):
    from services.pdf.documents.backtest import build_backtest_flowables  # noqa: F401
    from reportlab.graphics.shapes import String

    import datetime as _dt
    from services.pdf.base import PDFContext

    ctx = PDFContext(mandate_name="Test", advisor_name="A", report_date=_dt.date(2026, 6, 8), base_currency="CHF")
    texts = []

    def walk(node):
        if isinstance(node, String):
            texts.append(node.text)
        for c in getattr(node, "contents", None) or []:
            walk(c)
        for attr in ("drawing", "_content"):
            child = getattr(node, attr, None)
            if isinstance(child, list):
                for c in child:
                    walk(c)
            elif child is not None:
                walk(child)

    for f in build_backtest_flowables(ctx, data):
        walk(f)
    return texts


def test_f7_wealth_chart_legend_names_the_cost_basis_of_each_series():
    texts = _legend(_pdf_data(soll_drawdown_path_bps=({"year": 2020, "drawdown_bps": 0}, {"year": 2021, "drawdown_bps": -500}),
                              benchmark_drawdown_path_bps=({"year": 2020, "drawdown_bps": 0}, {"year": 2021, "drawdown_bps": -400})))
    assert texts.count("SOLL-Strategie (nach Gebühren gemäss Vereinbarung)") == 2  # Vermoegen + Drawdown
    assert texts.count("Benchmark (nach Fondskosten, ohne Vermögensverwaltungsgebühr)") == 2
    assert "Benchmark (nach Fondskosten, ohne Vermögensverwaltungsgebühr)" in texts
    texts = _legend(_pdf_data(data_source_series=[["Aktien", None, ["CHF"]]]))
    assert "Benchmark (vor Gebühren)" in texts


def test_benchmark_ter_sentence_appears_exactly_once(sf):  # noqa: F811
    """Bild-Selbstpruefung H-318a: der TER-Satz des Benchmarks stand doppelt im
    Kostenhinweis (einmal im Gleichwertigkeitssatz, einmal als Offenlegung)."""
    mid = _seed(sf, ta_policy_fee=100, run_fee=95)
    side = {"annual_bps": 40, "vat_status": "no_vat", "fee_origin": "assumed_user_input", "product_costs_bps": 20}
    res = _run(sf, mid, benchmark_weights_bps=dict(W), benchmark_fee_bps=40, benchmark_side_fee=side)
    costs = _costs(res)
    assert costs.count("Produktkosten (TER) des Benchmarks") + costs.count("Produktkosten (TER) 0.20 %") == 1, costs
    assert ".." not in costs


def test_acceptance_same_weights_soll_net_vs_benchmark_gross_is_named_not_equivalent(sf):  # noqa: F811
    """Abnahmefall Koordinator (Probelauf 3d): SOLL-Gewichte = Benchmark-Gewichte,
    SOLL netto gegen Benchmark brutto -- der ganze Unterschied ist die Gebuehr.
    Kennzahlenkopf, Legende, Brutto/Netto-Tabelle und Satz «nicht gleichwertig»
    muessen das benennen; bei erfasster Benchmark-Gebuehr beide netto."""
    from routers.pdf_reports import _build_backtest_data
    from services.pdf.documents.backtest import _apply_fee_basis

    mid = _seed(sf, ta_policy_fee=100)
    res = _run(sf, mid, benchmark_weights_bps=dict(W))
    eq = res["comparison_equivalence"]
    assert not eq["equivalent"]
    assert eq["label"] == ("Vergleich nicht gleichwertig: Ares-Strategie nach Gebühren, Benchmark vor Gebühren. "
                           "Die Differenz ist kein Ergebnis nach Gebühren beider Seiten.")
    assert res["series_cost_basis"] == {"soll": "nach Gebühren gemäss Firmenvorgabe", "benchmark": "vor Gebühren"}  # fee6
    with sf() as s:
        data = _build_backtest_data(s.get(Mandate, mid), s, start_year=None, end_year=None,
                                    benchmark_weights_bps=dict(W))
    shown = _apply_fee_basis(data)
    # gleiche Gewichte: brutto identisch, netto = Orakel mit 129.72 bp
    assert shown.soll_gross_metrics["end_value_rappen"] == shown.benchmark_metrics["end_value_rappen"]
    assert shown.soll_metrics["end_value_rappen"] == 11_135_797
    blob = _blob(data)
    # eigener, hervorgehobener Satz direkt unter den Kennzahlen (nicht nur im Pflichthinweis)
    assert f'size="8.5" color="#7f1d1d">{eq["label"]}</font>' in blob
    assert "1.20 % zzgl. MWST 8.1 % = 1.30 %" in blob
    legend = _legend(data)
    assert "SOLL-Strategie (nach Gebühren gemäss Firmenvorgabe)" in legend and "Benchmark (vor Gebühren)" in legend

    side = {"annual_bps": 120, "vat_status": "plus_vat", "vat_rate_bps": 810, "fee_origin": "assumed_user_input"}
    both = _run(sf, mid, benchmark_weights_bps=dict(W), benchmark_fee_bps=120, benchmark_side_fee=side)
    assert both["comparison_equivalence"]["equivalent"]
    assert both["comparison_equivalence"]["label"].startswith("Beide Seiten nach Vermögensverwaltungsgebühr: ")
    assert both["series_cost_basis"]["benchmark"] == "nach angenommener Gebühr"
    assert (both["soll"]["rebalanced"]["metrics"]["end_value_rappen"]
            == both["benchmark"]["rebalanced"]["metrics"]["end_value_rappen"])
