"""H-316 §7.4 Waechter: ohne Gebuehr beider Seiten keine Vergleichsaussage
«netto», «Mehrwert», «Outperformance», «übertrifft» oder «schlägt».

Kombinationen: SOLL vereinbart / angenommen / brutto x IST erfasst / teilweise /
nicht erfasst x Benchmark Index / investierbar -- fuer Prognose (App, PDF,
Bericht: ``forecast_comparison`` / ``forecast_cost_fields``), Backtest
(Pflichthinweis «Kosten», API = App = PDF) und Depotcheck-Kostenvergleich.
Allowlist: «Mehrwertsteuer» (Steuer, keine Vergleichsaussage) und die
Formel der Abzugskonvention («Rendite netto = (1 + Rendite brutto) × (1 − Satz)
− 1», ``NOTICE_FEE_DEDUCTION_CONVENTION``): sie definiert die Reihe EINER Seite,
sie vergleicht nicht zwei Seiten.
"""
from __future__ import annotations

import itertools
import json
import re

import pytest

from core import fee_agreement as fa

FORBIDDEN = re.compile(r"\bnetto\b|Mehrwert(?!steuer)|Outperformance|übertrifft|schlägt", re.IGNORECASE)
W0 = 100_000_000


def _soll_basis(kind: str):
    if kind == "gross":
        return fa.forecast_cost_basis(None)
    model = {"default_advisory_fee_bps": 95, "management_fee_bps": 0, "custody_fee_bps": 0,
             "platform_fee_bps": 0, "onboarding_fee_bps": 0, "entry_fee_bps": 0}
    return fa.forecast_cost_basis(json.dumps(model), {"liable": True, "rate_bps": 810})


def _soll_side(kind: str):
    if kind == "gross":
        return fa.side_fee(fa.SIDE_SOLL, origin=fa.FEE_ORIGIN_NONE)
    origin = fa.FEE_ORIGIN_ASSUMED if kind == "assumed" else fa.FEE_ORIGIN_AGREED_MANDATE
    return fa.side_fee(fa.SIDE_SOLL, origin=origin, annual_bps=95, vat_status=fa.SIDE_VAT_PLUS, vat_rate_bps=810)


def _ist_fee():
    return fa.normalize_side_fee({"annual_bps": 110, "vat_status": "plus_vat", "vat_rate_bps": 810,
                                  "fee_origin": "client_statement", "as_of": "2026-11-30"}, side="ist")


def _blend(kind: str):
    depots = [{"wp_id": "d1", "label": "Depot A", "value_rappen": W0 // 2, "fee": _ist_fee()},
              {"wp_id": "d2", "label": "Depot B", "value_rappen": W0 // 2, "fee": _ist_fee()}]
    if kind == "partial":
        depots[1]["fee"] = None
    if kind == "not_recorded":
        depots = [dict(d, fee=None) for d in depots]
    return fa.blended_ist_fee(depots, W0)


def _benchmark(kind: str):
    if kind == "index":
        return fa.side_fee(fa.SIDE_BENCHMARK, origin=fa.FEE_ORIGIN_NONE)
    return fa.side_fee(fa.SIDE_BENCHMARK, origin=fa.FEE_ORIGIN_ASSUMED, annual_bps=40, vat_status=fa.SIDE_VAT_NONE)


COMBOS = list(itertools.product(("agreed", "assumed", "gross"), ("recorded", "partial", "not_recorded"),
                                ("index", "investable")))


@pytest.mark.parametrize("soll, ist, bench", COMBOS)
def test_no_value_added_claim_without_fee_on_both_sides(soll, ist, bench):
    blend = _blend(ist)
    basis = fa.with_current_side_fee(_soll_basis("gross" if soll == "gross" else "agreed"), blend)
    fields = fa.forecast_cost_fields(basis)
    forecast = fa.forecast_comparison(basis)
    backtest = fa.comparison_equivalence(_soll_side(soll), _benchmark(bench), convention=fa.CONVENTION_YEAR_END)
    depot = fa.comparison_equivalence(fa.blended_ist_side(blend), _soll_side(soll), convention=fa.CONVENTION_YEAR_START)

    forecast_ok = soll != "gross" and ist == "recorded"
    assert forecast["equivalent"] is forecast_ok
    assert fields["comparison_equivalent"] is forecast_ok
    assert backtest["equivalent"] is (soll != "gross" and bench == "investable")
    assert depot["equivalent"] is (soll != "gross" and ist == "recorded")

    for result in (forecast, backtest, depot):
        if not result["equivalent"]:
            assert result["allow_net_claim"] is False and result["allow_value_added_claim"] is False
            assert not FORBIDDEN.search(result["label"]), result["label"]
            assert "nach Gebühren beider Seiten" not in result["label"].replace(fa.NOT_EQUIVALENT_SUFFIX, "")
    for text in (fields["cost_disclosure"], fields["comparison_label"], fields["current_cost_basis_label"]):
        assert not FORBIDDEN.search(text), text


@pytest.mark.parametrize("bench", ("index", "investable"))
def test_backtest_costs_notice_names_equivalence(bench):
    from core.customer_terms import required_notices

    soll = _soll_side("agreed")
    equivalence = fa.comparison_equivalence(soll, _benchmark(bench), convention=fa.CONVENTION_YEAR_END)
    canonical = None if bench == "index" else {"annual_bps": 40, "vat_status": "no_vat",
                                               "fee_origin": "assumed_user_input", "product_costs_bps": 20}
    notices = fa.with_side_fee_notices(required_notices(currency="CHF", resolution_used="annual", fee_label="0.95 %", benchmark_present=True),
                                       canonical, equivalence, True)
    costs = next(n["text"] for n in notices if n["key"] == "costs")
    assert equivalence["label"] in costs
    if bench == "index":
        assert costs.count("Vergleich nicht gleichwertig: Ares-Strategie nach Gebühren, Benchmark vor Gebühren.") == 1
    else:
        assert "Beide Seiten nach Vermögensverwaltungsgebühr" in costs
        assert "Produktkosten (TER) des Benchmarks 0.20 % p.a. offengelegt, nicht abgezogen" in costs
    from core.customer_terms import NOTICE_FEE_DEDUCTION_CONVENTION

    for notice in notices:
        if not equivalence["equivalent"]:
            text = notice["text"].replace(NOTICE_FEE_DEDUCTION_CONVENTION, "")
            assert not FORBIDDEN.search(text), notice


def test_customer_sentences_are_pinned():
    """H-315 §5 wortgleich (Freigabe wie D5; docs/compliance/backtest-hinweise.md)."""
    assert fa.NOT_EQUIVALENT_PREFIX == "Vergleich nicht gleichwertig: "
    assert fa.NOT_EQUIVALENT_SUFFIX == " Die Differenz ist kein Ergebnis nach Gebühren beider Seiten."
    assert fa.EQUIVALENT_PREFIX == "Beide Seiten nach Vermögensverwaltungsgebühr: "
    assert fa.FORECAST_SAME_FEE_TEXT.startswith("IST mit derselben Mandatsgebühr wie SOLL gerechnet;")
