"""H-314 W4-3: Kostenwirkung über die Zeit, Gebührenstaffel und Mindestgebühr.

Orakel unabhängig in ``fractions.Fraction`` (G3): die Jahresrekursion und die
Staffel werden hier neu gerechnet, nicht aus dem Code übernommen. Rot ohne Fix
(G1): am Basiskopf fehlen ``core.cost_impact``/``core.fee_schedule``, lehnt
``normalize_fee_agreement`` den Schlüssel ``schedule`` ab und fehlt
``cost_impact_over_time``.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
from fractions import Fraction
from io import BytesIO
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent
FRONTEND = REPO / "ares-desktop" / "frontend"
for _p in (BACKEND, Path(__file__).resolve().parent):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from core import customer_terms as ct  # noqa: E402
from core import fee_agreement as fa  # noqa: E402
from core.cost_impact import cost_impact_table  # noqa: E402
from core.fee_schedule import (  # noqa: E402
    annual_fee_float,
    annual_fee_rappen,
    effective_fee_bps,
)
from core.reason_codes import ReasonCode  # noqa: E402
from services import cost_disclosure as cd  # noqa: E402

SCHEDULE = {
    "mode": "marginal",
    "tiers": [[100_000_000, 100], [500_000_000, 80], [None, 60]],
    "minimum_fee_rappen": 500_000,
    "flat_fee_rappen": 50_000,
    "applies_to": "management_fee_bps",
}
ORACLE1_CELLS = [
    ["1", "1'040'000.00", "1'024'429.12", "15'570.88", "14'972.00", "1.56 %"],
    ["5", "1'216'652.90", "1'128'261.00", "88'391.91", "78'607.97", "1.56 %"],
    ["10", "1'480'244.28", "1'272'972.88", "207'271.41", "167'298.29", "1.56 %"],
    ["20", "2'191'123.14", "1'620'459.95", "570'663.20", "380'264.47", "1.56 %"],
]


def _round_half_up(q: Fraction) -> int:
    return int((q * 2 + 1) // 2) if q >= 0 else -int((-q * 2 + 1) // 2)


# ── Orakel 2: Staffel, Mindest- und Pauschalgebühr ───────────────────────────

def _oracle_fee(basis: int, *, mode: str = "marginal", vat_bps: int = 0) -> Fraction:
    """F(B) in Rappen, exakt (H-314 §2), unabhängig vom Code."""
    tiers = [(Fraction(0), Fraction(100_000_000), 100), (Fraction(100_000_000), Fraction(500_000_000), 80),
             (Fraction(500_000_000), None, 60)]
    b = Fraction(basis)
    if mode == "marginal":
        tier = sum((Fraction(bps, 10_000) * max(Fraction(0), (b if hi is None else min(b, hi)) - lo)
                    for lo, hi, bps in tiers), Fraction(0))
    else:
        tier = next(Fraction(bps, 10_000) * b for lo, hi, bps in tiers if lo < b and (hi is None or b <= hi))
    fee = max(Fraction(500_000), tier) + 50_000
    return fee * (1 + Fraction(vat_bps, 10_000))


@pytest.mark.parametrize("chf, fee, ceff_bp, fee_vat", [
    (300_000, 5_500, Fraction(18333, 100), Fraction(594550, 100)),
    (1_000_000, 10_500, Fraction(105), Fraction(1135050, 100)),
    (3_000_000, 26_500, Fraction(8833, 100), Fraction(2864650, 100)),
    (10_000_000, 72_500, Fraction(7250, 100), Fraction(7837250, 100)),
])
def test_oracle2_schedule_minimum_flat(chf, fee, ceff_bp, fee_vat):
    agreement = {"rates": {}, "schedule": SCHEDULE}
    basis = chf * 100
    assert _oracle_fee(basis) == fee * 100
    assert annual_fee_rappen(agreement, basis) == fee * 100
    assert annual_fee_rappen(agreement, basis, 810) == _round_half_up(_oracle_fee(basis, vat_bps=810))
    assert Fraction(annual_fee_rappen(agreement, basis, 810), 100) == fee_vat
    assert Fraction(str(effective_fee_bps(agreement, basis, decimals=2))) == ceff_bp
    # Gleitkomma-Pfad (Backtest/Kostenwirkung) = exakter Betrag
    assert annual_fee_float(agreement, basis, 810) == pytest.approx(float(_oracle_fee(basis, vat_bps=810)), abs=1e-6)


def test_marginal_is_continuous_and_whole_jumps_at_the_tier_limit():
    marginal = {"rates": {}, "schedule": SCHEDULE}
    whole = {"rates": {}, "schedule": dict(SCHEDULE, mode="whole")}
    limit = 100_000_000
    assert annual_fee_rappen(marginal, limit + 1) - annual_fee_rappen(marginal, limit) in (0, 1)
    assert annual_fee_rappen(whole, limit) == _oracle_fee(limit, mode="whole") == 1_050_000
    assert annual_fee_rappen(whole, limit + 1) == _round_half_up(_oracle_fee(limit + 1, mode="whole"))
    assert annual_fee_rappen(whole, limit + 1) == 850_000  # Sprung bei CHF 1'000'000.01


def test_linear_rates_add_to_the_schedule():
    agreement = {"rates": {"custody_fee_bps": 20}, "schedule": SCHEDULE}
    assert annual_fee_rappen(agreement, 30_000_000) == 550_000 + 60_000


# ── Orakel 1: Kostenwirkung über die Zeit ────────────────────────────────────

def _oracle_impact(v0: int, mu_bps: int, c: Fraction, years: int) -> dict:
    mu = Fraction(mu_bps, 10_000)
    n, paid = Fraction(v0), Fraction(0)
    for _ in range(years):
        cost = c * n
        paid += cost
        n = (n - cost) * (1 + mu)
    gross = Fraction(v0) * (1 + mu) ** years
    return {"gross": gross, "net": n, "paid": paid}


def test_oracle1_cost_impact_table_matches_fraction_oracle():
    agreement = {"rates": {"management_fee_bps": 120}}
    table = cost_impact_table(100_000_000, 0, 400, lambda b: annual_fee_float(agreement, b, 810), 20, None,
                              [1, 5, 10, 20])
    c = Fraction(120, 10_000) * Fraction(10_810, 10_000) + Fraction(20, 10_000)  # 1.4972 %
    assert c == Fraction(14972, 1_000_000)
    for row in table["rows"]:
        exp = _oracle_impact(100_000_000, 400, c, row["years"])
        assert row["gross_rappen"] == _round_half_up(exp["gross"])
        assert row["net_rappen"] == _round_half_up(exp["net"])
        assert abs(row["difference_rappen"] - _round_half_up(exp["gross"] - exp["net"])) <= 1
        assert row["paid_costs_rappen"] == _round_half_up(exp["paid"])
        # geschlossene Form: RIY = c(1+µ) = 155.71 bp (nicht c = 149.72 bp)
        assert row["riy_bps_x100"] == 15571
        assert row["riy_bps_x100"] == _round_half_up(c * Fraction(104, 100) * 1_000_000)
    expected = {1: (104_000_000, 102_442_912, 1_557_088, 1_497_200),
                5: (121_665_290, 112_826_100, 8_839_191, 7_860_797),
                10: (148_024_428, 127_297_288, 20_727_141, 16_729_829),
                20: (219_112_314, 162_045_995, 57_066_320, 38_026_447)}
    got = {r["years"]: (r["gross_rappen"], r["net_rappen"], r["difference_rappen"], r["paid_costs_rappen"])
           for r in table["rows"]}
    assert got == expected


def _disclosure(**overrides):
    kwargs = dict(
        advisory_wealth_rappen=100_000_000,
        positions=[{"amount_rappen": 100_000_000, "weight_bps": 10_000, "ter_bps": 20}],
        fee_model={"management_fee_bps": 120},
        vat={"liable": True, "rate_bps": 810},
        cost_impact={"mu_bps": 400, "horizon_years": 20},
    )
    kwargs.update(overrides)
    return cd.calculate_cost_disclosure(**kwargs)


def test_disclosure_payload_carries_the_table_and_texts():
    payload = _disclosure()
    block = payload["cost_impact_over_time"]
    assert [r["cells"] for r in block["rows"]] == ORACLE1_CELLS
    # Querprobe: bezahlte Kosten Jahr 1 = Total erstes Jahr (gleiche Basis, ohne Rendite)
    assert block["rows"][0]["paid_costs_rappen"] == payload["totals"]["first_year_rappen"]
    assert block["intro"].startswith("Wirkung der Kosten über die Zeit (Annahme: erwartete Rendite 4.00 % p.a.")
    assert any("grösser als der Kostensatz" in n for n in block["notes"])
    # WM-13: laufende Transaktionskosten nicht erfasst -> ehrlich unvollständig
    # H-336 a: die Lücke steht unter «Annahmen und Datenqualität» (Depot nicht bewertet) -> Verweis
    assert ("Die Kosten sind mindestens so hoch: fehlende Transaktionskosten (siehe «Annahmen und "
            "Datenqualität») nicht erfasst.") in block["notes"]
    assert block["is_complete"] is False and block["transaction_costs_recorded"] is False
    assert [r["years"] for r in block["rows"]] == [1, 5, 10, 20]


def test_recorded_turnover_is_its_own_cost_and_completes_the_table():
    payload = _disclosure(fee_model={"management_fee_bps": 120, "transaction_cost_bps": 10},
                          transaction_cost_bps=10)
    block = payload["cost_impact_over_time"]
    assert block["is_complete"] is True and block["transaction_cost_bps"] == 10
    base = _disclosure()["cost_impact_over_time"]["rows"][1]["paid_costs_rappen"]
    assert block["rows"][1]["paid_costs_rappen"] > base


def test_without_return_assumption_only_year_one_paid_costs():
    payload = _disclosure(cost_impact={"mu_bps": None, "horizon_years": 20})
    block = payload["cost_impact_over_time"]
    assert [r["years"] for r in block["rows"]] == [1]
    assert block["rows"][0]["paid_costs_rappen"] == payload["totals"]["first_year_rappen"]
    assert block["rows"][0]["gross_rappen"] is None
    assert [r["reason_code"] for r in block["reasons"]] == [ReasonCode.COST_IMPACT_RETURN_ASSUMPTION_MISSING.value]


def test_incomplete_ter_is_named_as_lower_bound():
    payload = _disclosure(positions=[
        {"amount_rappen": 80_000_000, "weight_bps": 8_000, "ter_bps": 20},
        {"amount_rappen": 20_000_000, "weight_bps": 2_000, "ter_bps": None},
    ])
    block = payload["cost_impact_over_time"]
    assert ReasonCode.COST_IMPACT_TER_INCOMPLETE.value in [r["reason_code"] for r in block["reasons"]]
    # H-329 N3/P2-5: die TER-Lücke steht unter «Annahmen und Datenqualität» (warnings);
    # die Kostenwirkung verweist nur darauf -- jede Lücke genau einmal im Dokument.
    assert ("Die Kosten sind mindestens so hoch: fehlende Produktkosten und Transaktionskosten "
            "(siehe «Annahmen und Datenqualität») nicht erfasst.") in block["notes"]
    every = " ".join(block["notes"] + payload["warnings"])
    assert every.count("TER-Abdeckung ist unvollständig") == 1
    assert "Produktkosten für 20.0 %" not in every


def test_vat_applies_to_the_service_only_never_to_ter():
    payload = _disclosure(fee_model={"management_fee_bps": 0})
    row = payload["cost_impact_over_time"]["rows"][0]
    assert row["paid_costs_rappen"] == 200_000  # nur TER 0.20 %, keine MWST darauf


def test_payload_without_cost_impact_argument_is_unchanged():
    payload = cd.calculate_cost_disclosure(
        advisory_wealth_rappen=100_000_000,
        positions=[{"amount_rappen": 100_000_000, "weight_bps": 10_000, "ter_bps": 20}],
        fee_model={"management_fee_bps": 120},
    )
    assert "cost_impact_over_time" not in payload and "fee_schedule" not in payload


def test_schedule_line_in_the_cost_disclosure_uses_f_of_b():
    payload = _disclosure(advisory_wealth_rappen=30_000_000,
                          positions=[{"amount_rappen": 30_000_000, "weight_bps": 10_000, "ter_bps": 20}],
                          fee_model={"schedule": SCHEDULE})
    line = next(i for i in payload["cost_items"] if i["key"] == "management_fee_bps")
    assert line["amount_rappen"] == 550_000  # Minimum greift (nicht 1.00 % x 300'000 = 3'000)
    assert line["label"] == "Vermögensverwaltungsgebühr (gestaffelt)"
    texts = payload["fee_schedule"]["texts"]
    assert texts[0].startswith("Ihre Verwaltungsgebühr ist gestaffelt: bis CHF 1'000'000 1.00 %")
    assert "Es gilt eine Mindestgebühr von CHF 5'000 pro Jahr." in texts
    assert "Bei Ihrem Vermögen entspricht das 1.83 % p.a." in texts
    assert not cd.fee_agreement_missing(payload)
    year1 = payload["cost_impact_over_time"]["rows"][0]["paid_costs_rappen"]
    assert year1 == payload["totals"]["first_year_rappen"] == 550_000 + 44_550 + 60_000
    notes = payload["cost_impact_over_time"]["notes"]
    assert ct.COST_IMPACT_RIY_SCHEDULE_MINIMUM_TEXT in notes  # H-329 N3: Staffel + Minimum eine Zeile
    assert "fällt das Vermögen, wirkt die Mindestgebühr stärker" in " ".join(notes)


def test_year_one_paid_costs_include_one_time_costs_and_match_first_year_total():
    """P1-3 (H-324): «Bezahlte Kosten» Jahr 1 = «Gesamtkosten im ersten Jahr»
    (einmalig + laufend, eine Quelle); danach laufende Kosten auf N_t.
    Handorakel: CHF 1 Mio., 1.20 % + Onboarding 1.00 %, MWST 8.1 %, TER 0.20 %, µ 4 %."""
    payload = _disclosure(fee_model={"management_fee_bps": 120, "onboarding_fee_bps": 100})
    block = payload["cost_impact_over_time"]
    first_year = payload["totals"]["first_year_rappen"]
    assert first_year == 1_081_000 + 1_497_200  # einmalig 10'810 + laufend 14'972
    assert block["rows"][0]["paid_costs_rappen"] == first_year
    mu, c = Fraction(104, 100), Fraction(14972, 1_000_000)
    n, paid = (Fraction(100_000_000) - first_year) * mu, Fraction(first_year)
    for _ in range(4):
        cost = c * n
        paid += cost
        n = (n - cost) * mu
    row5 = next(r for r in block["rows"] if r["years"] == 5)
    assert row5["paid_costs_rappen"] == _round_half_up(paid)
    assert row5["net_rappen"] == _round_half_up(n)
    assert any("gleich wie «Erstes Jahr» oben" in t for t in block["notes"])


def test_schedule_names_falling_rate_instead_of_rate_above_claim():
    """P2-2 (H-324): «grösser als der Kostensatz» nur bei konstantem Satz."""
    payload = _disclosure(advisory_wealth_rappen=30_000_000,
                          positions=[{"amount_rappen": 30_000_000, "weight_bps": 10_000, "ter_bps": 20}],
                          fee_model={"schedule": SCHEDULE})
    notes = " ".join(payload["cost_impact_over_time"]["notes"])
    assert "grösser als der Kostensatz" not in notes
    assert "sinkt der Satz bei steigendem Vermögen" in notes  # mit Minimum: eine Zeile (H-329 N3)


def test_effective_rate_text_equals_the_cost_line_rate():
    """P2-1 (H-324): 72.5 bp -> Zeile und Text beide «0.73» (ganze bp, kaufmännisch)."""
    payload = _disclosure(advisory_wealth_rappen=1_000_000_000,
                          positions=[{"amount_rappen": 1_000_000_000, "weight_bps": 10_000, "ter_bps": 20}],
                          fee_model={"schedule": SCHEDULE})
    line = next(i for i in payload["cost_items"] if i["key"] == "management_fee_bps")
    assert line["amount_rappen"] == 7_250_000 and line["rate_bps"] == 73
    assert payload["fee_schedule"]["effective_bps"] == 73
    assert "Bei Ihrem Vermögen entspricht das 0.73 % p.a." in payload["fee_schedule"]["texts"]


# ── Validierung der Staffel ──────────────────────────────────────────────────

@pytest.mark.parametrize("bad", [
    dict(SCHEDULE, tiers=[[500_000_000, 100], [100_000_000, 80], [None, 60]]),  # nicht monoton
    dict(SCHEDULE, tiers=[[100_000_000, 100], [500_000_000, 80]]),  # letzte nicht offen
    dict(SCHEDULE, tiers=[[None, 100], [500_000_000, 80], [None, 60]]),  # offene Stufe mitten drin
    dict(SCHEDULE, tiers=[[100_000_000, 10_001], [None, 60]]),  # bp > 10000
    dict(SCHEDULE, tiers=[[100_000_000, 1.5], [None, 60]]),  # bp nicht ganzzahlig
    dict(SCHEDULE, minimum_fee_rappen=-1),
    dict(SCHEDULE, mode="linear"),
    dict(SCHEDULE, applies_to="custody_fee_bps"),
    dict(SCHEDULE, extra=1),
])
def test_invalid_schedule_is_fee_schedule_invalid(bad):
    with pytest.raises(fa.FeeScheduleInvalid) as exc:
        fa.normalize_fee_agreement({"schedule": bad, **_rest()})
    assert exc.value.reason_code == ReasonCode.FEE_SCHEDULE_INVALID.value
    assert isinstance(exc.value, fa.FeeAgreementInvalid)  # nicht aktivierbar wie bisher


def _rest() -> dict:
    return {"custody_fee_bps": 20, "platform_fee_bps": 0, "default_advisory_fee_bps": 0,
            "onboarding_fee_bps": 0, "entry_fee_bps": 0}


def test_schedule_and_linear_rate_for_the_same_fee_is_refused():
    with pytest.raises(fa.FeeScheduleInvalid):
        fa.normalize_fee_agreement({"schedule": SCHEDULE, "management_fee_bps": 100, **_rest()})


def test_valid_schedule_round_trips_and_changes_the_hash():
    agreement = fa.normalize_fee_agreement({"schedule": SCHEDULE, **_rest()})
    assert agreement["schedule"]["tiers"] == SCHEDULE["tiers"]
    raw = fa.fee_model_json_from_agreement(agreement)
    assert json.loads(raw)["schedule"]["minimum_fee_rappen"] == 500_000
    assert fa.parse_fee_model_json(raw) == agreement
    assert not fa.fee_agreement_gaps(agreement)  # gestaffelter Satz gilt als erfasst
    linear = fa.fee_model_json_from_agreement(fa.normalize_fee_agreement({"management_fee_bps": 100, **_rest()}))
    assert raw != linear


def test_forecast_with_schedule_without_wealth_is_gross_with_reason_never_linear():
    raw = fa.fee_model_json_from_agreement(fa.normalize_fee_agreement({"schedule": SCHEDULE, **_rest()}))
    basis = fa.forecast_cost_basis(raw)
    assert basis["reason_code"] == "FORECAST_FEE_SCHEDULE_NOT_MODELLED"
    assert basis["status"] != "net_of_mandate_fees"


def test_backtest_with_schedule_is_fail_closed_not_linear():
    from services import backtest_data as bd

    raw = fa.fee_model_json_from_agreement(fa.normalize_fee_agreement({"schedule": SCHEDULE, **_rest()}))
    assert bd._annual_components(raw) is None  # nie still ohne die Staffel (kein linearer Satz)
    assert bd._schedule_agreement(raw)["schedule"]["tiers"] == SCHEDULE["tiers"]  # H-324 P1-1 (b): Staffel selbst


# ── Snapshot ─────────────────────────────────────────────────────────────────

def test_snapshot_schema_v3_and_old_versions_render_with_the_sentence():
    from types import SimpleNamespace

    assert cd.COST_SNAPSHOT_SCHEMA_VERSION == 3
    assert cd.COST_SNAPSHOT_SUPPORTED_SCHEMA_VERSIONS == frozenset({1, 2, 3})
    payload = {"data_pending": False, "source_run_id": "run-a", "cost_items": [], "totals": {}}
    envelope = {"schema_version": 2, "frozen_at": "2026-10-21T08:00:00Z", "recommendation_run_id": "run-a",
                "mandate_id": "m-a", "target_allocation_id": "ta-a", "payload": payload}
    envelope["content_hash"] = cd._envelope_hash_v2(envelope)
    run = SimpleNamespace(id="run-a", mandate_id="m-a", target_allocation_id="ta-a",
                          cost_disclosure_snapshot_json=json.dumps(envelope))
    frozen, reason = cd.load_frozen_cost_disclosure(run)
    assert reason is None
    assert frozen["cost_impact_note"] == "Kostenwirkung über die Zeit für diesen Ausweis nicht berechnet."
    assert "cost_impact_over_time" not in frozen


# ── Kanäle: PDF, App, Reporting, API ─────────────────────────────────────────

def _flowable_text(flowables) -> str:
    from pypdf import PdfReader
    from reportlab.lib.pagesizes import A4
    from reportlab.platypus import SimpleDocTemplate

    buf = BytesIO()
    SimpleDocTemplate(buf, pagesize=A4).build(list(flowables))
    return " ".join(" ".join((p.extract_text() or "").split()) for p in PdfReader(BytesIO(buf.getvalue())).pages)


def test_pdf_shows_every_cell_of_the_table():
    from services.pdf.components.advisory_palette import make_advisory_styles
    from services.pdf.components.kostenausweis import build_kostenausweis_flowables

    payload = _disclosure(currency="CHF")
    text = _flowable_text(build_kostenausweis_flowables(payload, make_advisory_styles()))
    assert "WIRKUNG DER KOSTEN ÜBER DIE ZEIT" in text
    for cells in ORACLE1_CELLS:
        for cell in cells[1:]:
            assert cell in text, cell
    assert "Renditeminderung: um so viel ist die jährliche Rendite nach Kosten tiefer als vor Kosten." in text


def test_pdf_v2_snapshot_shows_the_sentence_instead_of_the_table():
    from services.pdf.components.advisory_palette import make_advisory_styles
    from services.pdf.components.kostenausweis import build_cost_impact_flowables

    flow = build_cost_impact_flowables({"cost_impact_note": "Kostenwirkung über die Zeit für diesen Ausweis "
                                        "nicht berechnet."}, make_advisory_styles(), currency="CHF")
    assert "für diesen Ausweis nicht berechnet" in _flowable_text(flow)


_DOM = r"""
function El(tag){this.tagName=tag;this.childNodes=[];this.style={};this.attrs={};this.textContent='';this.id='';this.parentNode=null;}
El.prototype.appendChild=function(c){c.parentNode=this;this.childNodes.push(c);return c;};
El.prototype.insertBefore=function(c,ref){c.parentNode=this;var i=this.childNodes.indexOf(ref);if(i<0)this.childNodes.push(c);else this.childNodes.splice(i,0,c);return c;};
El.prototype.setAttribute=function(k,v){this.attrs[k]=String(v);};
Object.defineProperty(El.prototype,'nextSibling',{get:function(){var p=this.parentNode;if(!p)return null;var i=p.childNodes.indexOf(this);return p.childNodes[i+1]||null;}});
Object.defineProperty(El.prototype,'textContent',{get:function(){return this._t!=null&&!this.childNodes.length?this._t:this.childNodes.map(function(c){return c.textContent;}).join('|');},set:function(v){this._t=String(v);this.childNodes=[];}});
var root=new El('div');var anchor=new El('div');anchor.id='cd-retro';root.appendChild(anchor);
var document={createElement:function(t){return new El(t);},getElementById:function(id){
  function f(n){if(n.id===id)return n;for(var i=0;i<n.childNodes.length;i++){var r=f(n.childNodes[i]);if(r)return r;}return null;}return f(root);}};
"""


def test_app_renders_the_server_cells_verbatim():
    source = (FRONTEND / "product-master-data.js").read_text(encoding="utf-8")
    start = source.index("function _costEl(")
    end = source.index("function renderCostRetrocessions(")
    payload = _disclosure()
    script = _DOM + source[start:end] + (
        "\nvar data=" + json.dumps(payload, ensure_ascii=False) + ";\nrenderCostImpact(data, anchor);\n"
        "var box=document.getElementById('cd-impact');\n"
        "var table=box.childNodes.filter(function(c){return c.attrs['data-testid']==='cd-impact-table';})[0];\n"
        "console.log(JSON.stringify(table.childNodes.map(function(r){return r.childNodes.map(function(c){return c.textContent;});})));\n"
    )
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
        fh.write(script)
    out = subprocess.run(["node", fh.name], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert out.returncode == 0, out.stderr
    rows = json.loads(out.stdout.strip().splitlines()[-1])
    assert rows[0] == payload["cost_impact_over_time"]["columns"]
    assert rows[1:] == ORACLE1_CELLS


def test_reporting_fixture_cells_equal_the_backend_cells():
    """Das Reporting zeigt ``cells`` (vitest kostenausweisCostImpact.test.tsx);
    dessen Literale sind genau die Zellen des Servers für Orakel 1."""
    test = (FRONTEND / "reporting" / "src" / "pages" / "kostenausweisCostImpact.test.tsx").read_text(encoding="utf-8")
    for cells in ORACLE1_CELLS:
        assert "[" + ", ".join(f'"{c}"' for c in cells) + "]" in test, cells


def test_api_schema_carries_the_block():
    from schemas.cost_disclosure import CostDisclosureResponse

    payload = _disclosure()
    payload.update(evidence_status="preview")
    dumped = CostDisclosureResponse.model_validate(payload).model_dump()
    assert [r["cells"] for r in dumped["cost_impact_over_time"]["rows"]] == ORACLE1_CELLS
    openapi = json.loads((REPO / "api" / "openapi.json").read_text(encoding="utf-8"))
    assert "CostImpactOverTime" in openapi["components"]["schemas"]


def _between(src: str, start: str, end: str) -> str:
    return src[src.index(start):src.index(end)]


def test_no_second_formula_in_frontend_or_pdf():
    """G4: App, Reporting und PDF rechnen die Kostenwirkung nicht nach."""
    pattern = re.compile(r"riy|renditeminderung|paid_costs|\(1\s*\+\s*mu|Math\.pow\(", re.IGNORECASE)
    sources = {
        "product-master-data.js": _between((FRONTEND / "product-master-data.js").read_text(encoding="utf-8"),
                                           "function _costEl(", "function renderCostRetrocessions("),
        "Kostenausweis.tsx": (FRONTEND / "reporting" / "src" / "pages" / "Kostenausweis.tsx").read_text(encoding="utf-8"),
        "kostenausweis.py": (BACKEND / "services" / "pdf" / "components" / "kostenausweis.py").read_text(encoding="utf-8"),
    }
    for name, src in sources.items():
        assert not pattern.search(src), name
    assert "annual_fee" not in sources["kostenausweis.py"]


# ── Quelle von µ und Horizont (eine Quelle, DB) ──────────────────────────────

def test_mu_and_horizon_come_from_the_run_cma_and_the_forecast_horizon(session_factory):
    """µ = CMA des Laufs (``_expected_metrics``), Horizont = Horizont der
    gespeicherten Prognose (``reporting_model_basis``); keine zweite Quelle."""
    from models.allocation import CapitalMarketAssumption, TargetAllocation
    from models.mandates import Mandate
    from models.review import RecommendationRun
    from services import portfolio_engine as engine
    from test_cost_disclosure_frozen_evidence import _certified_mandate

    _advisor, mandate_id, run_id = _certified_mandate(session_factory, suffix="w43")
    with session_factory() as db:
        mandate = db.query(Mandate).filter(Mandate.id == mandate_id).first()
        run = db.query(RecommendationRun).filter(RecommendationRun.id == run_id).first()
        ta = db.query(TargetAllocation).filter(TargetAllocation.id == run.target_allocation_id).first()
        cma = db.query(CapitalMarketAssumption).filter(
            CapitalMarketAssumption.id == (run.capital_market_assumptions_id or ta.capital_market_assumptions_id)).first()
        targets = {k: int(getattr(ta, f"target_{k}_bps") or 0) for k in engine.BUCKET_FIELDS}
        subs = json.loads(ta.sub_allocations_json) if ta.sub_allocations_json else None
        mu = engine._expected_metrics(targets, cma, subs)["expected_return_gross_bps"]
        horizon = json.loads(ta.effective_constraints_json)["reporting_model_basis"]["horizon_years"]
        payload = cd.build_cost_disclosure(db, mandate)
    block = payload["cost_impact_over_time"]
    assert isinstance(horizon, int) and horizon >= 10
    assert block["mu_bps"] == mu
    assert block["horizon_years"] == horizon
    assert horizon in [r["years"] for r in block["rows"]]
    assert payload["snapshot_schema_version"] == 3


from test_optimizer_shadow_mode import session_factory  # noqa: E402,F401


def test_backtest_resolution_carries_the_schedule():
    """H-324 P1-1 (b): mit Staffel liefert die Aufloesung die Vereinbarung
    selbst (pfadabhaengig im Backtest), nie einen linearen Ersatzsatz."""
    from types import SimpleNamespace

    from services import backtest_data as bd

    raw = fa.fee_model_json_from_agreement(fa.normalize_fee_agreement({"schedule": SCHEDULE, **_rest()}))

    class _Q:
        def filter(self, *a, **k):
            return self

        def order_by(self, *a, **k):
            return self

        def first(self):
            return SimpleNamespace(fee_model_json=raw)

    db = SimpleNamespace(query=lambda *_a, **_k: _Q())
    # H-324 P1-1 (b): keine festen Komponenten, die Herkunft bleibt, die Staffel kommt mit.
    assert bd.resolve_fee_agreement(db) == (None, bd.FEE_SOURCE_FIRM_POLICY)
    components, source, schedule = bd.resolve_fee_terms(db)
    assert (components, source) == (None, bd.FEE_SOURCE_FIRM_POLICY)
    assert schedule == fa.parse_fee_model_json(raw)
    from core.customer_terms import BACKTEST_FEE_SCHEDULE_NOT_MODELLED_TEXT

    assert "kein linearer Ersatzsatz" in BACKTEST_FEE_SCHEDULE_NOT_MODELLED_TEXT
