"""H-316 Kanaele: Backtest (Benchmark-Seitengebuehr, MWST, Gleichwertigkeit,
N1/N5), Routen (IST je Depot, Benchmark je Mandat, Audit, 422) und
Depotcheck-Kostenvergleich IST gegen SOLL (Orakel H-315 §6)."""
from __future__ import annotations

import inspect
import json
import typing
import uuid
from fractions import Fraction
from types import SimpleNamespace

import pytest

from models.mandates import Mandate
from tests.test_h292_bt01_backtest_fx import _annual, _mandate, _run, sf  # noqa: F401
from tests.test_h306_bt_rest import BAL, _DE, _firm_fee, _mandate_run

NOT_EQ = "Vergleich nicht gleichwertig: Ares-Strategie nach Gebühren, Benchmark vor Gebühren."


def _costs(res) -> str:
    return next(n["text"] for n in res["required_notices"] if n["key"] == "costs")


def _two_years(SF):
    _annual(SF, 2023, {de: 500 for de in _DE}, currency="CHF")
    _annual(SF, 2024, {de: 0 for de in _DE}, currency="CHF")


def _bt(SF, mid, **kw):
    return _run(SF, mid, start_year=2023, end_year=2024, production_mode=False,
                benchmark_weights_bps=dict(BAL), **kw)


def _path(view):
    return [v for _y, v in view["rebalanced"]["wealth_path_rappen"]]


def test_benchmark_fee_with_vat_is_deducted_and_named(sf):  # noqa: F811
    _two_years(sf)
    mid = _mandate(sf, weights=BAL)
    side = {"annual_bps": 40, "vat_status": "plus_vat", "vat_rate_bps": 810, "fee_origin": "assumed_user_input"}
    res = _bt(sf, mid, benchmark_side_fee=side)
    ded = res["fee_deduction"]["benchmark"]
    assert ded["annual_bps"] == 40 and ded["vat_status"] == "included" and ded["vat_rate_bps"] == 810
    assert ded["effective_annual_bps"] == pytest.approx(43.24)
    w0 = res["initial_value_rappen"]
    oracle = Fraction(w0) * Fraction(105, 100) * (1 - Fraction("43.24") / 10_000)
    assert abs(Fraction(_path(res["benchmark"])[1]) - oracle) <= Fraction(1, 2)
    assert "Benchmark nach angenommener Gebühr von 0.40 % zzgl. MWST 8.1 % = 0.43 % p.a." in _costs(res)
    assert res["input_evidence"]["kind"] == "ares.backtest.input.v6"  # v6 (H-328)
    plain = _bt(sf, mid, benchmark_fee_bps=40)
    assert plain["input_evidence_hash"] != res["input_evidence_hash"]  # MWST gehoert zum Fingerabdruck


def test_without_benchmark_fee_the_comparison_is_not_equivalent(sf):  # noqa: F811
    _two_years(sf)
    mid = _mandate(sf, weights=BAL)
    _firm_fee(sf, 100, 0)
    _mandate_run(sf, mid, 95, 0)
    res = _bt(sf, mid)
    assert res["comparison_equivalence"]["equivalent"] is False
    assert NOT_EQ in _costs(res)
    with_fee = _bt(sf, mid, benchmark_fee_bps=40)
    assert with_fee["comparison_equivalence"]["equivalent"] is True
    assert "Beide Seiten nach Vermögensverwaltungsgebühr" in _costs(with_fee)
    # Pfade ohne Benchmark-Gebuehr bitgleich wie vor H-316 (nur Fingerabdruck neu).
    assert _path(res["soll"]) == _path(with_fee["soll"])


def test_mandate_benchmark_fee_is_the_default_and_zero_overrides(sf):  # noqa: F811
    _two_years(sf)
    mid = _mandate(sf, weights=BAL)
    with sf() as s:
        s.get(Mandate, mid).benchmark_fee_json = json.dumps(
            {"annual_bps": 25, "fee_origin": "assumed_user_input", "v": 1, "vat_status": "no_vat"},
            sort_keys=True, separators=(",", ":"))
        s.commit()
    res = _bt(sf, mid)
    assert res["benchmark_fee_bps"] == 25 and res["fee_origin"]["benchmark"] == "assumed_user_input"
    gross = _bt(sf, mid, benchmark_fee_bps=0)
    assert gross["benchmark_fee_bps"] == 0 and gross["fee_origin"]["benchmark"] == "none"
    with sf() as s:
        s.get(Mandate, mid).benchmark_fee_json = "{kaputt"
        s.commit()
    broken = _bt(sf, mid)
    assert broken["benchmark_fee_bps"] == 0
    assert any("Benchmark-Gebühr am Mandat unlesbar" in w for w in broken["warnings"])


def test_product_costs_are_disclosed_never_deducted(sf):  # noqa: F811
    _two_years(sf)
    mid = _mandate(sf, weights=BAL)
    side = {"annual_bps": 40, "vat_status": "no_vat", "product_costs_bps": 20, "fee_origin": "assumed_user_input"}
    res = _bt(sf, mid, benchmark_side_fee=side)
    plain = _bt(sf, mid, benchmark_fee_bps=40)
    assert _path(res["benchmark"]) == _path(plain["benchmark"])
    assert "Produktkosten (TER) des Benchmarks 0.20 % p.a. offengelegt, nicht abgezogen" in _costs(res)


@pytest.mark.parametrize("raw", [
    {"annual_bps": 600, "vat_status": "no_vat"},
    {"annual_bps": 40, "vat_status": "plus_vat"},
])
def test_invalid_benchmark_fee_is_refused_422_not_clamped(sf, raw):  # noqa: F811
    from core.reason_codes import DomainError

    _two_years(sf)
    mid = _mandate(sf, weights=BAL)
    with pytest.raises(DomainError) as exc:
        _bt(sf, mid, benchmark_side_fee={**raw, "fee_origin": "assumed_user_input"})
    assert exc.value.http_status == 422


@pytest.mark.parametrize("route", ["routers.allocation:get_strategy_backtest", "routers.pdf_reports:get_backtest_pdf"])
def test_fee_query_parameters_are_bounded_0_to_500(route):
    """H-316 N5: heute nahm die Route 600 bp ungeprueft an (nur max(0, …))."""
    import importlib

    module, name = route.split(":")
    fn = getattr(importlib.import_module(module), name)
    hints = typing.get_type_hints(fn, include_extras=True)
    for param in ("strategy_fee_bps", "benchmark_fee_bps", "benchmark_product_costs_bps"):
        assert inspect.signature(fn).parameters[param].default is None
        (meta,) = [m for m in typing.get_args(hints[param])[1:]]
        bounds = {type(x).__name__: x for x in meta.metadata}
        assert bounds["Ge"].ge == 0 and bounds["Le"].le == 500, param


def test_pdf_fee_row_shows_the_deducted_rate_n1():
    """Heute zeigte die Spalte 0.95 % (exkl. MWST), die Netto-Reihe zog 1.03 % ab."""
    from services.pdf.documents.backtest import _deducted_label

    data = SimpleNamespace(strategy_fee_bps=95, benchmark_fee_bps=0, fee_deduction={
        "strategy": {"annual_bps": 95, "vat_rate_bps": 810, "effective_annual_bps": 102.695}})
    assert _deducted_label(data, "strategy") == "0.95 % zzgl. MWST 8.1 % = 1.03 %"
    plain = SimpleNamespace(strategy_fee_bps=30, fee_deduction={"strategy": {"annual_bps": 30}})
    assert _deducted_label(plain, "strategy") == "0.30 %"


# ── Depotcheck-Kostenvergleich (Orakel H-315 §6) ─────────────────────────────

def _cost_disclosure(base=100_000_000, vat=True, net=950_000):
    items = [{"category": "Dienstleistungskosten", "frequency": "jährlich", "amount_rappen": net}]
    out = {"advisory_wealth_rappen": base, "cost_items": items}
    if vat:
        tax = (net * 810 + 5000) // 10000
        out["vat"] = {"liable": True, "rate_bps": 810, "complete": True,
                      "annual": {"net_rappen": net, "vat_rappen": tax, "gross_rappen": net + tax}}
    return out


def _ist_depot(value=100_000_000):
    return {"wp_id": "d1", "label": "Depot heute", "value_rappen": value, "invalid": False,
            "fee": {"annual_bps": 110, "as_of": "2026-11-30", "fee_origin": "client_statement", "v": 1,
                    "vat_rate_bps": 810, "vat_status": "plus_vat"}}


def test_depot_cost_comparison_oracle():
    from core.fee_agreement import depot_cost_comparison

    out = depot_cost_comparison([_ist_depot()], _cost_disclosure())
    assert out["ist"]["annual_cost_rappen"] == 1_189_100   # CHF 11'891.00
    assert out["soll"]["annual_cost_rappen"] == 1_026_950  # CHF 10'269.50 = Kostenausweis inkl. MWST
    assert out["difference_rappen"] == 162_150             # CHF 1'621.50
    assert out["ist"]["pct_text"] == "1.19 % p.a." and out["soll"]["pct_text"] == "1.03 % p.a."
    assert out["equivalent"] is True


def test_depot_cost_comparison_without_ist_fee_has_no_difference():
    from core.fee_agreement import depot_cost_comparison

    out = depot_cost_comparison([dict(_ist_depot(), fee=None)], _cost_disclosure())
    assert out["equivalent"] is False and out["difference_rappen"] is None
    assert out["ist"]["annual_cost_rappen"] is None
    assert out["label"].startswith("Vergleich nicht gleichwertig: heutiges Depot vor Gebühren, Ares-Strategie nach Gebühren.")


def test_depot_cost_comparison_blends_accounts_at_zero():
    from core.fee_agreement import depot_cost_comparison

    out = depot_cost_comparison([_ist_depot(60_000_000)], _cost_disclosure())
    assert Fraction(out["ist"]["effective_bps"]) == Fraction("71.346")
    assert out["ist"]["annual_cost_rappen"] == 713_460


# ── Routen: IST je Depot, Benchmark je Mandat, Audit, 422 ────────────────────

def _depot(SF, mid, *, ptype="Depot", assignment="Beratungsvermögen"):
    from models.wealth import WealthPosition

    with SF() as s:
        m = s.get(Mandate, mid)
        wp = WealthPosition(id=str(uuid.uuid4()), client_id=m.client_id, position_type=ptype,
                            label="Depot heute", depot_bank="Bank A", assignment=assignment, currency="CHF",
                            current_value_rappen=100_000_000, is_active=1,
                            created_at="2026-01-01T00:00:00Z", updated_at="2026-01-01T00:00:00Z")
        s.add(wp)
        s.commit()
        return wp.id


def _advisor(s, mid):
    from models.clients import Client
    from models.users import User

    return s.get(User, s.get(Client, s.get(Mandate, mid).client_id).advisor_id)


def test_provider_fee_route_writes_audits_and_refuses_out_of_range(sf):  # noqa: F811
    from fastapi import HTTPException
    from models.review import AuditLog
    from routers.allocation import list_provider_fees, put_provider_fee
    from schemas.allocation import ProviderFeeUpdate

    _two_years(sf)
    mid = _mandate(sf, weights=BAL)
    wp = _depot(sf, mid)
    other = _depot(sf, mid, ptype="Konto")
    with sf() as s:
        user = _advisor(s, mid)
        assert list_provider_fees(mid, db=s, current_user=user).status == "not_recorded"
        body = ProviderFeeUpdate(fee={"annual_bps": 110, "vat_status": "plus_vat", "vat_rate_bps": 810,
                                      "fee_origin": "client_statement", "as_of": "2026-11-30"})
        out = put_provider_fee(mid, wp, body, db=s, current_user=user)
        assert out.status == "recorded" and out.depots[0].fee["annual_bps"] == 110
        assert out.depots[0].fee_text.startswith("1.10 % p.a. zzgl. MWST 8.1 % = 1.19 % p.a.")
        logs = s.query(AuditLog).filter(AuditLog.field_name == "provider_fee_json").all()
        assert len(logs) == 1 and logs[0].old_value == "nicht erfasst" and "1.10 %" in logs[0].new_value
        with pytest.raises(HTTPException) as exc:
            put_provider_fee(mid, other, body, db=s, current_user=user)
        assert exc.value.status_code == 422
        with pytest.raises(HTTPException) as exc:
            put_provider_fee(mid, wp, ProviderFeeUpdate(fee={"annual_bps": 110, "vat_status": "plus_vat"}),
                             db=s, current_user=user)
        assert exc.value.detail["reason_code"] == "SIDE_FEE_VAT_RATE_REQUIRED"
        out = put_provider_fee(mid, wp, ProviderFeeUpdate(fee=None), db=s, current_user=user)
        assert out.status == "not_recorded"
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        ProviderFeeUpdate(fee={"annual_bps": 600, "vat_status": "no_vat"})
    with pytest.raises(ValidationError):
        ProviderFeeUpdate(fee={"annual_bps": 10, "vat_status": "no_vat", "unbekannt": 1})


def test_benchmark_fee_route_round_trip(sf):  # noqa: F811
    from routers.allocation import get_benchmark_fee, put_benchmark_fee
    from schemas.allocation import BenchmarkFeeUpdate

    _two_years(sf)
    mid = _mandate(sf, weights=BAL)
    with sf() as s:
        user = _advisor(s, mid)
        assert get_benchmark_fee(mid, db=s, current_user=user).text == "Index vor Kosten"
        out = put_benchmark_fee(mid, BenchmarkFeeUpdate(fee={"annual_bps": 40}), db=s, current_user=user)
        assert out.fee["annual_bps"] == 40 and out.text.startswith("angenommene Gebühr 0.40 % p.a.")
    res = _bt(sf, mid)
    assert res["benchmark_fee_bps"] == 40


def test_live_depot_check_cost_comparison_from_positions(sf):  # noqa: F811
    from core.fee_agreement import side_fee_json
    from models.wealth import WealthPosition
    from services.depot_check import live_cost_comparison

    _two_years(sf)
    mid = _mandate(sf, weights=BAL)
    wp = _depot(sf, mid)
    with sf() as s:
        s.get(WealthPosition, wp).provider_fee_json = side_fee_json(_ist_depot()["fee"])
        s.commit()
        out = live_cost_comparison(s, s.get(Mandate, mid), cost_disclosure=_cost_disclosure())
    assert out["ist"]["annual_cost_rappen"] == 1_189_100 and out["difference_rappen"] == 162_150



def test_depot_check_pdf_shows_the_same_numbers_to_the_rappen():
    """G4: PDF-Text = API (CHF 11'891.00 / 10'269.50 / Differenz 1'621.50)."""
    import datetime as _dt
    import io

    from pypdf import PdfReader

    from core.fee_agreement import depot_cost_comparison
    from services.pdf.base import DepotCheckData, PDFContext
    from services.pdf.reportlab_renderer import ReportLabRenderer

    ctx = PDFContext(mandate_name="T", advisor_name="A", report_date=_dt.date(2026, 12, 25), base_currency="CHF")
    flat = {}
    for name, depots in (("with", [_ist_depot()]), ("without", [dict(_ist_depot(), fee=None)])):
        data = DepotCheckData(mandate_number="M-1", total_advisory_wealth_rappen=100_000_000,
                              cost_comparison=depot_cost_comparison(depots, _cost_disclosure()),
                              performance={"data_pending": True, "note": "Daten ausstehend."})
        pdf = ReportLabRenderer().render_depotcheck(ctx, data)
        flat[name] = " ".join(" ".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(pdf)).pages).split())
    text = flat["with"]
    assert "LAUFENDE VERMÖGENSVERWALTUNGSKOSTEN HEUTE UND VORGESCHLAGEN" in text.upper()
    for amount in ("11'891.00", "10'269.50", "1'621.50", "1.19 % p.a.", "1.03 % p.a."):
        assert amount in text, amount
    assert "1.10 % p.a. zzgl. MWST 8.1 % = 1.19 % p.a." in text
    # Ohne Gebuehr des heutigen Anbieters: keine Differenz, «nicht gleichwertig».
    assert "Differenz heute" not in flat["without"]
    assert "Vergleich nicht gleichwertig: heutiges Depot vor Gebühren, Ares-Strategie nach Gebühren." in flat["without"]
