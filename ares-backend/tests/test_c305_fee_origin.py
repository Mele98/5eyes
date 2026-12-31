"""C305-01 (Codex H-305, REJECTED #1115): Herkunft und Abzug der Kosten getrennt.

Befund: Bei frei eingegebener Strategie-/Vergleichsgebuehr (30 bp / 20 bp)
lieferte der Backtest ``fee_basis=user_input`` und zugleich
``cost_basis={strategy: net, benchmark: net}`` -- das oeffentliche Feld
behauptete vertragliches Netto. Zudem: eine vereinbarte 0 hiess «vor
Gebühren», und dieselben Saetze aus der Vereinbarung des Mandats bzw. der
Firma ergaben denselben Eingangs-Fingerabdruck (v3 ohne Herkunft).

Vertrag jetzt (core/customer_terms.py, Abschnitt C305-01):
* ``fee_origin`` je Seite: ``agreed_mandate`` / ``firm_policy_not_mandate_specific``
  / ``assumed_user_input`` / ``none``; die Vergleichsseite nie vereinbart;
* ``fee_deduction`` je Seite: abgezogener Satz, MWST-Status;
* ``cost_basis`` (Alt-Feld): «net» nur mit Vereinbarung (auch Nullsatz),
  «assumed» bei freier Eingabe, «gross» ohne Kosten;
* API, Backtest-PDF, Depotcheck-Performancevergleich, Archiv-Manifest und
  Fingerabdruck (``ares.backtest.input.v4``) sagen fuer beide Seiten dasselbe.
"""
from __future__ import annotations

import datetime as _dt
import io
from types import SimpleNamespace

import pytest

from models.mandates import Mandate
from tests.test_h292_bt01_backtest_fx import _mandate, _run, sf  # noqa: F401
from tests.test_h306_bt_rest import BAL, _firm_fee, _mandate_run, _years

AGREED, FIRM, ASSUMED, NONE = (
    "agreed_mandate", "firm_policy_not_mandate_specific", "assumed_user_input", "none",
)


def _costs(notices) -> str:
    return next(n["text"] for n in notices if n["key"] == "costs")


def _base(SF):
    _years(SF, 2015, 2024)
    return _mandate(SF, weights=BAL)


def _bt(SF, mid, **kw):
    return _run(SF, mid, start_year=2015, end_year=2024, production_mode=False,
                benchmark_weights_bps=dict(BAL), **kw)


# --- Codex-Fall: 30 bp / 20 bp frei eingegeben ------------------------------
def test_free_input_is_an_assumption_on_both_sides_never_net(sf):  # noqa: F811
    res = _bt(sf, _base(sf), strategy_fee_bps=30, benchmark_fee_bps=20)
    assert res["fee_basis"] == "user_input" and res["benchmark_fee_basis"] == "user_input"
    assert res["cost_basis"] == {"strategy": "assumed", "benchmark": "assumed"}
    assert res["fee_origin"] == {"strategy": ASSUMED, "benchmark": ASSUMED}
    assert res["fee_deduction"]["strategy"]["annual_bps"] == 30
    assert res["fee_deduction"]["benchmark"]["annual_bps"] == 20
    # Geldabzug bleibt: netto-Pfad unter dem Bruttopfad.
    assert (res["soll"]["rebalanced"]["metrics"]["end_value_rappen"]
            < res["soll"]["gross"]["rebalanced"]["metrics"]["end_value_rappen"])
    costs = _costs(res["required_notices"])
    assert "nach angenommener Gebühr von 0.30 % p.a. (frei eingegeben" in costs
    assert "Benchmark nach angenommener Gebühr von 0.20 % p.a. (frei eingegeben)." in costs
    assert "gemäss Vereinbarung" not in costs


@pytest.mark.parametrize("setup", ["mandate", "firm", "input", "gross"])
@pytest.mark.parametrize("bm_fee", [0, 20])
def test_benchmark_side_has_no_client_agreement(sf, setup, bm_fee):  # noqa: F811
    mid = _base(sf)
    kw = {"benchmark_fee_bps": bm_fee}
    if setup in ("mandate", "firm"):
        _firm_fee(sf, 100, 20)
    if setup == "mandate":
        _mandate_run(sf, mid, 50, 0)
    if setup == "input":
        kw["strategy_fee_bps"] = 40
    res = _bt(sf, mid, **kw)
    assert res["cost_basis"]["benchmark"] == ("assumed" if bm_fee else "gross")
    assert res["fee_origin"]["benchmark"] == (ASSUMED if bm_fee else NONE)
    assert res["fee_origin"]["strategy"] == {"mandate": AGREED, "firm": FIRM, "input": ASSUMED,
                                             "gross": NONE}[setup]
    assert res["cost_basis"]["strategy"] == {"mandate": "net", "firm": "net", "input": "assumed",
                                             "gross": "gross"}[setup]


def test_agreed_zero_rate_is_net_not_gross(sf):  # noqa: F811
    """Nullsatz MIT Vereinbarung: vereinbart 0 ist netto («gemäss Vereinbarung
    (0.00 %)»), nicht «vor Gebühren» wie ohne Vereinbarung."""
    mid = _base(sf)
    _firm_fee(sf, 100, 20)
    _mandate_run(sf, mid, 0, 0)
    res = _bt(sf, mid)
    assert res["fee_basis"] == "fee_agreement" and res["strategy_fee_bps"] == 0
    assert res["fee_origin"]["strategy"] == AGREED
    assert res["cost_basis"]["strategy"] == "net"
    assert res["fee_deduction"]["strategy"]["annual_bps"] == 0
    costs = _costs(res["required_notices"])
    assert "Wertentwicklung nach Gebühren gemäss Vereinbarung (0.00 % p.a.)" in costs
    assert "Gebührenvereinbarung dieses Mandats" in costs
    assert "vor Gebühren (brutto)" not in costs.split("Benchmark")[0]
    from services.pdf.components.backtest_metrics import cost_basis_short

    assert cost_basis_short(0, "fee_agreement", "mandate_recommendation_run") == \
        "nach Gebühren gemäss Vereinbarung"
    assert cost_basis_short(0, "gross") == "vor Gebühren"


def test_origin_change_alone_changes_the_v4_fingerprint(sf):  # noqa: F811
    """#1105 Auflage + C305-01: gleiche Saetze, gleiche fee_basis, nur die
    Herkunft (Firma -> Mandat) wechselt -> anderer Fingerabdruck."""
    mid = _base(sf)
    _firm_fee(sf, 50, 0)
    firm = _bt(sf, mid)
    _mandate_run(sf, mid, 50, 0)
    mandate = _bt(sf, mid)
    assert firm["strategy_fee_bps"] == mandate["strategy_fee_bps"] == 50
    assert firm["fee_basis"] == mandate["fee_basis"] == "fee_agreement"
    assert (firm["fee_origin"]["strategy"], mandate["fee_origin"]["strategy"]) == (FIRM, AGREED)
    assert mandate["input_evidence"]["kind"] == "ares.backtest.input.v6"  # H-316: + Benchmark-Seitengebuehr; v6 (H-328): Werte statt Zeitstempel
    assert firm["input_evidence_hash"] != mandate["input_evidence_hash"]
    assert firm["input_parameters_hash"] != mandate["input_parameters_hash"]


# --- Paritaet ueber alle Kanaele -------------------------------------------
def _pdf_text(ctx, data) -> str:
    from pypdf import PdfReader

    from services.pdf.reportlab_renderer import ReportLabRenderer

    pdf = ReportLabRenderer().render_backtest(ctx, data)
    return " ".join("\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(pdf)).pages).split())


def _depot_text(ctx, performance) -> str:
    from pypdf import PdfReader

    from services.pdf.base import DepotCheckData
    from services.pdf.reportlab_renderer import ReportLabRenderer

    data = DepotCheckData(mandate_number="M-1", total_advisory_wealth_rappen=1_000_000_00,
                          target_allocation_bps={"equities": 6000, "bonds": 4000},
                          performance=performance)
    pdf = ReportLabRenderer().render_depotcheck(ctx, data)
    return " ".join("\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(pdf)).pages).split())


_OPEN_GATE = SimpleNamespace(is_hidden=False, advisor_message=None, to_payload=lambda: {"is_hidden": False})


@pytest.mark.timeout(300)
@pytest.mark.parametrize("setup", ["mandate", "zero", "firm", "input", "gross"])
def test_api_pdf_depotcheck_manifest_say_the_same(sf, setup):  # noqa: F811
    import json

    from routers.pdf_reports import (
        _backtest_archive_manifest,
        _build_backtest_data,
        _build_depotcheck_performance,
    )
    from services.pdf.base import PDFContext
    from services.pdf.documents.backtest import _apply_fee_basis, _notices
    from services.pdf.documents.depotcheck import _performance_notices

    mid = _base(sf)
    fees = {}
    if setup in ("mandate", "zero", "firm"):
        _firm_fee(sf, 100, 20)
    if setup == "mandate":
        _mandate_run(sf, mid, 80, 20)
    if setup == "zero":
        _mandate_run(sf, mid, 0, 0)
    if setup == "input":
        fees = {"strategy_fee_bps": 30, "benchmark_fee_bps": 20}
    api = _bt(sf, mid, **fees)
    ctx = PDFContext(mandate_name="T", advisor_name="A", report_date=_dt.date(2026, 12, 24),
                     base_currency="CHF")
    with sf() as s:
        m = s.get(Mandate, mid)
        data = _build_backtest_data(m, s, start_year=2015, end_year=2024,
                                    benchmark_weights_bps=dict(BAL), projection_gate=_OPEN_GATE, **fees)
        depot = None
        if not fees:  # der Depotcheck rechnet nur mit der Vereinbarung (keine freie Eingabe)
            depot = _build_depotcheck_performance(
                m, s, _OPEN_GATE, benchmark={"weights_bps": dict(BAL), "status": {"status": "available"}})
    origin = api["fee_origin"]
    manifest = json.loads(_backtest_archive_manifest(data, None))
    assert data.fee_origin == origin, "PDF-Daten weichen von der API ab"
    assert manifest["fee_origin"] == origin, "Archiv-Manifest weicht von der API ab"
    agreed = origin["strategy"] in (AGREED, FIRM)
    assert (api["cost_basis"]["strategy"] == "net") is agreed
    assert api["cost_basis"]["benchmark"] != "net"

    shown = _apply_fee_basis(data)
    pdf_costs = _costs(_notices(ctx, shown))
    flat = _pdf_text(ctx, data)
    if agreed:
        # Vereinbarung: dieselbe Aussage in API, PDF und Depotcheck.
        assert pdf_costs == _costs(api["required_notices"])
        # fee6: «gemäss Vereinbarung» nur beim Mandat, sonst «gemäss Firmenvorgabe».
        short = "gemäss Vereinbarung" if origin["strategy"] == AGREED else "gemäss Firmenvorgabe"
        assert f"SOLL-Strategie (nach Gebühren {short})" in flat
        assert ("gemäss Vereinbarung" in flat) is (origin["strategy"] == AGREED)
        want = "dieses Mandats" if origin["strategy"] == AGREED else "nicht mandatsspezifisch"
        assert want in pdf_costs and want in _costs(api["required_notices"])
    else:
        # Ohne Vereinbarung nirgends «gemäss Vereinbarung»; Kunden-PDF brutto (D2).
        for text in (_costs(api["required_notices"]), pdf_costs, flat):
            assert "gemäss Vereinbarung" not in text
    if depot is not None:
        assert depot["fee_origin"] == origin, "Depotcheck weicht von der API ab"
        dep_costs = _costs(_performance_notices(ctx, depot))
        assert dep_costs == pdf_costs
        dep_flat = _depot_text(ctx, depot)
        assert ("SOLL-Strategie (nach Gebühren gemäss Vereinbarung)" in dep_flat) is (origin["strategy"] == AGREED)
        assert ("SOLL-Strategie (nach Gebühren gemäss Firmenvorgabe)" in dep_flat) is (origin["strategy"] == FIRM)


# --- Koordinator 24.12.: gleiche Begriffe in Prognose, MWST im Abzug --------
def test_origin_and_vat_vocabulary_is_one_in_both_leaves():
    """core.fee_agreement spiegelt die Herkunfts-/MWST-Werte von
    core.customer_terms (beide reine Blaetter, keine Importkante)."""
    import core.customer_terms as ct
    import core.fee_agreement as fa

    assert (fa.FEE_ORIGIN_AGREED_MANDATE, fa.FEE_ORIGIN_FIRM_POLICY, fa.FEE_ORIGIN_NONE) == (
        ct.FEE_ORIGIN_AGREED_MANDATE, ct.FEE_ORIGIN_FIRM_POLICY, ct.FEE_ORIGIN_NONE)
    assert (fa.FORECAST_VAT_INCLUDED, fa.FORECAST_VAT_NOT_LIABLE, fa.FORECAST_VAT_RATE_MISSING,
            fa.FORECAST_VAT_UNKNOWN) == (ct.FEE_VAT_INCLUDED, ct.FEE_VAT_NOT_LIABLE,
                                         ct.FEE_VAT_RATE_MISSING, ct.FEE_VAT_UNKNOWN)


_FEE_JSON = ('{"default_advisory_fee_bps": 100, "custody_fee_bps": 20, "not_applicable": '
             '["management_fee_bps", "platform_fee_bps", "onboarding_fee_bps", "entry_fee_bps"]}')


def test_forecast_cost_basis_names_the_origin():
    from core.fee_agreement import forecast_cost_basis

    firm = forecast_cost_basis(_FEE_JSON, {"liable": True, "rate_bps": 810})
    assert firm["fee_origin"] == FIRM
    # H-340 C-H340-05: Firmenvorgabe ist keine Vereinbarung mit dem Kunden.
    assert firm["label"] == ("nach Mandatsgebühren gemäss Firmenvorgabe "
                             "1.20 % p.a. zzgl. MWST 8.1 % = 1.30 % p.a.")
    mandate = forecast_cost_basis(_FEE_JSON, {"liable": False}, fee_origin=AGREED)
    assert mandate["fee_origin"] == AGREED
    assert mandate["label"] == "nach Mandatsgebühren gemäss Vereinbarung (Mandat) 1.20 % p.a."
    assert forecast_cost_basis(None)["fee_origin"] == NONE


def _tenant_vat(SF, liable, rate):
    from models.tenant import Tenant

    with SF() as s:
        s.add(Tenant(id="main", display_name="main", slug="main", vat_liable=liable, vat_rate_bps=rate,
                     created_at="2026-01-01", updated_at="2026-01-01"))
        s.commit()


@pytest.mark.parametrize("liable,rate,status", [(1, 810, "included"), (1, None, "rate_missing"),
                                                (0, None, "not_liable")])
def test_backtest_deducts_fee_plus_vat_like_forecast_and_disclosure(sf, liable, rate, status):  # noqa: F811
    """Orakel: Renditen 0, Startwert 100'000 CHF, Vereinbarung 1.00 % + 0.20 %.
    Je Jahr: Backtest-Abzug = Prognose-Abzug (forecast_annual_cost_rate) =
    Kostenausweis (Satz exkl. MWST auf Rappen + MWST, vat_amount_rappen), ±1 Rp."""
    from core.fee_agreement import forecast_annual_cost_rate, forecast_cost_basis
    from services.cost_disclosure import vat_amount_rappen

    _years(sf, 2015, 2024, bps=0)
    mid = _mandate(sf, weights=BAL)
    _firm_fee(sf, 100, 20)
    _tenant_vat(sf, liable, rate)
    res = _run(sf, mid, start_year=2015, end_year=2024, production_mode=False)
    side = res["fee_deduction"]["strategy"]
    assert (side["vat_status"], side["vat_rate_bps"], side["vat_included"]) == (status, rate, rate is not None)
    assert res["strategy_fee_bps"] == 120
    vat = {"liable": bool(liable), "rate_bps": rate} if liable else {"liable": False}
    forecast_rate = forecast_annual_cost_rate(forecast_cost_basis(_FEE_JSON, vat))
    path = [v for _y, v in res["soll"]["rebalanced"]["wealth_path_rappen"]]
    assert path[0] == 100_000_00
    for start, end in zip(path, path[1:]):
        backtest_fee = start - end
        forecast_fee = start * forecast_rate
        net = round(start * 120 / 10_000)
        disclosure_fee = net + (vat_amount_rappen(net, rate) if rate else 0)
        assert abs(backtest_fee - forecast_fee) <= 1, (start, backtest_fee, forecast_fee)
        assert abs(backtest_fee - disclosure_fee) <= 1, (start, backtest_fee, disclosure_fee)
    # Erstes Jahr exakt: 100'000 CHF x 1.20 % (x 1.081) = 1'200 CHF (1'297.20 CHF).
    assert path[0] - path[1] == (129_720 if rate else 120_000)
    costs = _costs(res["required_notices"])
    want = {"included": "(1.20 % p.a. zzgl. MWST 8.1 % = 1.30 % p.a.)", "rate_missing": "(1.20 % p.a. ohne MWST)",
            "not_liable": "(1.20 % p.a.)"}[status]
    assert want in costs, costs


def test_vat_status_change_alone_changes_the_v4_fingerprint(sf):  # noqa: F811
    mid = _base(sf)
    _firm_fee(sf, 100, 20)
    before = _bt(sf, mid)
    _tenant_vat(sf, 1, 810)
    after = _bt(sf, mid)
    assert before["strategy_fee_bps"] == after["strategy_fee_bps"] == 120
    assert before["fee_deduction"]["strategy"]["vat_status"] == "not_liable"
    assert after["fee_deduction"]["strategy"]["vat_status"] == "included"
    assert before["input_evidence_hash"] != after["input_evidence_hash"]


def test_free_input_and_benchmark_get_no_vat_surcharge(sf):  # noqa: F811
    mid = _base(sf)
    _tenant_vat(sf, 1, 810)
    res = _bt(sf, mid, strategy_fee_bps=30, benchmark_fee_bps=20)
    for side in ("strategy", "benchmark"):
        d = res["fee_deduction"][side]
        assert d["vat_status"] == "not_applicable" and d["effective_annual_bps"] == d["annual_bps"]
