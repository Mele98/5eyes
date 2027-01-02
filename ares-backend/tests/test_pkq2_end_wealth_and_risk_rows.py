"""pkq2 (Koordinator 31.12., Seite «Unsere Empfehlung», MX-FOUNDATION-01).

P1-1  Vermoegen ist nie negativ: ein Pfadwert unter null (Fehlbestand des
      Rechenkerns) erscheint als Endvermoegen 0 und getrennt als
      «Finanzierungslücke» -- im Strategie-PDF, in der App-Tabelle und an den
      Endwert-Etiketten der Faecher (App und Reporting).
P2-2  zwei Volatilitaeten: je ein Begriff (customer_terms), im Glossar erklaert.
P2-3  VaR/CVaR 95 % nach derselben Regel wie 99 % (exakte Schwelle, Randmittel
      ueber genau den Randanteil); die Regel steht in der Reporting-Basis.
P2-4  Kacheln ohne Fachkuerzel und ohne Versalien: «Rendite p.a. (Median)»,
      «Maximaler Verlust» (Konstante wie pk69c).
P3    «0.00 %» mit Abstand.

Orakel unabhaengig mit Fraction bzw. durch Zaehlen; Stichtag 2027-01-02.
"""
from __future__ import annotations

import json
import math
import random
from fractions import Fraction
from pathlib import Path

import pytest

from core import customer_terms as T
from core import depletion_display as D  # A1216/H-401: eine Quelle der Finanzierungsluecke

BACKEND = Path(__file__).resolve().parents[1]
FRONT = BACKEND.parent / "ares-desktop" / "frontend"


@pytest.fixture(autouse=True)
def _frozen_valuation_date():
    import datetime

    from services.valuation_clock import bound_valuation_date

    with bound_valuation_date(datetime.date(2027, 1, 2)):
        yield


# ------------------------------------------------------------------ P1-1 Helfer

@pytest.mark.parametrize("value", [-767148465, -1, 0, 1, 874679376])
def test_wealth_and_gap_split_oracle(value):
    from core.depletion_display import wealth_and_funding_gap

    v = Fraction(value)
    wealth, gap = wealth_and_funding_gap(value)
    assert Fraction(wealth) == (v + abs(v)) / 2
    assert Fraction(gap) == (abs(v) - v) / 2
    assert wealth >= 0 and gap >= 0 and wealth * gap == 0
    assert wealth - gap == value  # nichts geht verloren, kein Rechenwert aendert sich


def test_wealth_and_gap_none_stays_none():
    from core.depletion_display import wealth_and_funding_gap

    assert wealth_and_funding_gap(None) == (None, None)


def test_funding_gap_term_is_one_word_everywhere():
    from core.depletion_display import FUNDING_GAP_PHRASE

    assert D.FUNDING_GAP_PHRASE == FUNDING_GAP_PHRASE == "Finanzierungslücke"
    assert not hasattr(T, "FUNDING_GAP_LABEL")  # A1216/H-401: keine Dublette in customer_terms
    assert "nie negativ" in D.FUNDING_GAP_DEFINITION_TEXT
    assert "ohne Zins" in D.FUNDING_GAP_DEFINITION_TEXT and "ß" not in D.FUNDING_GAP_DEFINITION_TEXT


# ------------------------------------------------------------------ P1-1 PDF-Tabelle

def _table_rows(**overrides):
    from services.pdf.components.sollist_vergleich import make_sollist_kennzahlen_table

    kw = dict(
        target_median_end_rappen=-523723552, target_p90_end_rappen=874679376, target_p10_end_rappen=-767148465,
        current_median_end_rappen=-610844790, current_p90_end_rappen=468816223, current_p10_end_rappen=-773544913,
        target_cagr_bps=492, current_cagr_bps=416, target_volatility_1y_bps=1188, current_volatility_1y_bps=806,
        risk_free_bps=80, end_year_label="2071",
        target_depletion_note="Vermögen aufgebraucht bis Ende 2051",
        current_depletion_note="Vermögen aufgebraucht bis Ende 2047",
    )
    kw.update(overrides)
    flow = make_sollist_kennzahlen_table(**kw)
    rows = [[cell.getPlainText() for cell in row] for row in flow[0]._cellvalues]
    notes = " ".join(p.getPlainText() for p in flow[1:])
    return rows, notes


def _chf(rappen):
    from services.pdf.components.swiss_numbers import format_chf_rappen

    return format_chf_rappen(rappen, currency="CHF")


def _gap(rappen):
    """Orakel C-H376-03: Endvermoegen 0, Luecke des Szenarios in derselben Zelle."""
    return f"CHF 0 ({D.FUNDING_GAP_PHRASE} {_chf(rappen)})"


def test_depleted_end_values_are_zero_and_gap_rows_carry_the_amount():
    """C-H376-03: die Luecke steht beim Szenario (Zelle), keine Zeile
    «Finanzierungslücke ... (P10)», die wie ein 10-%-Wert der Luecken liest."""
    rows, notes = _table_rows()
    by_label = {row[0]: row[1:] for row in rows}
    # Luecke = Betrag unter null, exakt (Orakel: Vorzeichen gedreht), im Szenario.
    assert by_label["Erwartetes Endvermögen Ende 2070 (Median)"] == [_gap(523723552), _gap(610844790)]
    assert by_label["Endvermögen Ende 2070 pessimistisch (P10)"] == [_gap(767148465), _gap(773544913)]
    assert by_label["Endvermögen Ende 2070 optimistisch (P90)"] == [_chf(874679376), _chf(468816223)]
    assert not any(label.startswith(D.FUNDING_GAP_PHRASE) for label in by_label), by_label
    # Ohne Zaehler (Altlauf) «nicht berechnet», nie aus dem Quantil geschaetzt.
    assert by_label[f"{D.FUNDING_GAP_SIMULATIONS_LABEL} Ende 2070"] == ["nicht berechnet", "nicht berechnet"]
    # Kein negativer Betrag in irgendeiner Zelle.
    assert not any(cell.startswith(("CHF -", "CHF −")) or " -" in cell for row in rows for cell in row), rows
    assert D.FUNDING_GAP_DEFINITION_TEXT in notes and D.FUNDING_GAP_SCENARIO_NOTE in notes
    assert "Werte unter null" not in notes
    assert "aufgebraucht bis Ende 2051" in notes


def test_one_sided_gap_shows_zero_gap_on_the_other_side():
    rows, _ = _table_rows(target_median_end_rappen=150_000_00, target_p10_end_rappen=20_000_00)
    by_label = {row[0]: row[1:] for row in rows}
    assert by_label["Erwartetes Endvermögen Ende 2070 (Median)"] == [_chf(150_000_00), _gap(610844790)]
    assert by_label["Endvermögen Ende 2070 pessimistisch (P10)"] == [_chf(20_000_00), _gap(773544913)]


def test_positive_case_table_is_unchanged():
    """Normale Persona: keine Lueckenzeile, gleiche Zeilen und Hinweise wie vorher."""
    rows, notes = _table_rows(
        target_median_end_rappen=161714066, target_p90_end_rappen=283494031, target_p10_end_rappen=89419262,
        current_median_end_rappen=133992964, current_p90_end_rappen=304993403, current_p10_end_rappen=70387967,
        target_depletion_note=None, current_depletion_note=None,
    )
    assert [r[0] for r in rows] == [
        "Kennzahl", "Erwartetes Endvermögen Ende 2070 (Median)", "Endvermögen Ende 2070 optimistisch (P90)",
        "Endvermögen Ende 2070 pessimistisch (P10)", "Rendite p.a. (Median)", "Volatilität 1 Jahr (simuliert)",
        "Rendite/Risiko (Sharpe, risikofrei 0.80 %)",
    ]
    assert rows[1][1:] == [_chf(161714066), _chf(133992964)]
    assert D.FUNDING_GAP_PHRASE not in notes and "aufgebraucht" not in notes


def test_exact_zero_end_value_is_not_a_gap():
    rows, _ = _table_rows(target_median_end_rappen=1, current_median_end_rappen=1,
                          target_p10_end_rappen=1, current_p10_end_rappen=1)
    assert not any(r[0].startswith(D.FUNDING_GAP_PHRASE) for r in rows)


def test_no_customer_pdf_says_values_below_zero():
    """Waechter: kein Kunden-PDF erklaert negative Werte als Vermoegen."""
    hits = [p.relative_to(BACKEND).as_posix() for p in (BACKEND / "services" / "pdf").rglob("*.py")
            if "Werte unter null zeigen" in p.read_text(encoding="utf-8")]
    assert hits == []


# ------------------------------------------------------------------ P1-1 App / Reporting

def test_app_table_never_shows_negative_end_wealth():
    src = (FRONT / "ares-main-12.js").read_text(encoding="utf-8")
    # Helfer lokal in renderAaProjectionEndValues (Monolith eigenstaendig, CI-Harness
    # extrahiert nur Monolith-Funktionen); Begriff wie customer_terms.
    assert ("var ew=function(v){return !v?'—':v>0?formatCompactCHF(v/100):formatCompactCHF(0)+' ("
            + D.FUNDING_GAP_PHRASE + " '+formatCompactCHF(-v/100)+')';};") in src
    for cell, var in (("median", "tMed"), ("current-median", "cMed"), ("p90", "tP90"),
                      ("current-p90", "cP90"), ("p10", "tP10"), ("current-p10", "cP10")):
        assert f"setText('aa-proj-{cell}',ew({var}));" in src
    assert "if(tMed<0||cMed<0)deltaEl.textContent='nicht aussagekräftig';" in src
    m08 = (FRONT / "ares-main-08.js").read_text(encoding="utf-8")
    assert "if(box&&sMain!=null&&iMain!=null&&sMain>=0&&iMain>=0){" in m08
    assert "_fmtEndK(sMain==null?null:Math.max(0,sMain)), _iEndFmt=_fmtEndK(iMain==null?null:Math.max(0,iMain))" in m08


def test_fan_end_label_contract_has_negative_cases():
    contract = json.loads((FRONT / "reporting" / "src" / "lib" / "fanAnnotations.contract.json")
                          .read_text(encoding="utf-8"))
    negative = [case for case in contract["end_label_cases"] if isinstance(case[0], (int, float)) and case[0] < 0]
    assert negative and all(case[2].startswith("0 · ") for case in negative)
    ts = (FRONT / "reporting" / "src" / "lib" / "fanAnnotations.ts").read_text(encoding="utf-8")
    assert "fmtChfCompactAmount(Math.max(0, chf))" in ts
    app = (FRONT / "ares-main-12.js").read_text(encoding="utf-8")
    assert "return formatCompactCHFAmount(Math.max(0,chf))+' · '+suffix;" in app


# ------------------------------------------------------------------ P2-4 / P3 Kacheln

def _tiles(**kw):
    from services.pdf.components.risiko_metriken import make_risiko_metriken_section

    base = dict(expected_return_bps=562, median_cagr_bps=492, volatility_bps=1179,
                max_drawdown_bps=3310, var_95_bps=1131, var_99_bps=1837, cvar_95_bps=1556, cvar_99_bps=2128)
    base.update(kw)
    table = make_risiko_metriken_section(**base)[1]
    return [[[inner[0].getPlainText() for inner in cell._cellvalues] for cell in row] for row in table._cellvalues]


def test_tile_labels_customer_terms_without_capitals():
    rows = _tiles()
    assert [c[0] for c in rows[0]] == ["Erwartete Rendite", T.MEDIAN_RETURN_PA_LABEL,
                                       T.MODEL_VOLATILITY_LABEL, T.MAX_DRAWDOWN_LABEL]
    assert T.MEDIAN_RETURN_PA_LABEL == "Rendite p.a. (Median)" and T.MAX_DRAWDOWN_LABEL == "Maximaler Verlust"
    assert T.MAX_LOSS_MODEL_LABEL == "Maximaler Verlust (Modell)"  # wie pk69e
    heads = [c[0] for c in rows[1]]
    assert [h.rsplit(" ", 2)[0] for h in heads] == ["VaR 95 %", "VaR 99 %", "CVaR 95 %", "CVaR 99 %"]
    flat = " ".join(t for row in rows for cell in row for t in cell)
    for jargon in ("CAGR", "DRAWDOWN", "Drawdown", "MEDIAN", "VAR "):
        assert jargon not in flat, jargon


def test_tile_zero_has_space_before_percent():
    rows = _tiles(var_95_bps=0, var_99_bps=0, cvar_95_bps=0, cvar_99_bps=0, median_cagr_bps=0, max_drawdown_bps=0)
    assert rows[0][1][1] == "0.00 %" and rows[0][3][1] == "0.00 %"
    assert all(c[0].endswith("0.00 %") for c in rows[1])
    assert "0.00%" not in " ".join(t for row in rows for cell in row for t in cell)


# ------------------------------------------------------------------ P2-2 Glossar

def test_two_volatilities_named_and_explained_in_glossary():
    from services.pdf.components import static_texts as st

    glossary = dict(st.kennzahlen_definitions(None))
    text = glossary["Standardabweichung"]
    assert T.VOLATILITY_TWO_MEASURES_TEXT in text
    assert f"«{T.MODEL_VOLATILITY_LABEL}»" in text and f"«{T.SIMULATED_VOLATILITY_LABEL}»" in text
    assert T.MEDIAN_RETURN_PA_LABEL in glossary and T.MAX_DRAWDOWN_LABEL in glossary
    assert "Median Rendite CAGR" not in glossary and "Max. Drawdown" not in glossary


# ------------------------------------------------------------------ P2-3 Engine

def _oracle_var(values, level_pct):
    """Groesster Wert v mit 100 * #(x >= v) >= level * N (Zaehlen)."""
    n = len(values)
    best = None
    for v in sorted(set(values)):
        if 100 * sum(1 for x in values if x >= v) >= level_pct * n:
            best = v
    return max(0, -best)


def _oracle_cvar(values, tail_pct):
    ordered = sorted(Fraction(x) for x in values)
    mass = Fraction(len(ordered) * tail_pct, 100)
    acc, left = Fraction(0), mass
    for x in ordered:
        take = min(Fraction(1), left)
        if take <= 0:
            break
        acc += x * take
        left -= take
    return max(0, math.floor(-acc / mass + Fraction(1, 2)))


@pytest.mark.parametrize("n", [1, 19, 20, 21, 39, 40, 41, 999, 1000, 1001])
def test_95_threshold_and_tail_mean_oracle_at_boundaries(n):
    from services import portfolio_engine_mc_simulation as mcs

    rng = random.Random(9500 + n)
    values = [rng.randint(-3000, 3000) for _ in range(n)]
    assert max(0, -mcs._lower_tail_threshold_value(values, 5, 100)) == _oracle_var(values, 95)
    assert max(0, -mcs._lower_tail_expected_value(values, 5, 100)) == _oracle_cvar(values, 5)


def test_95_ties_and_boundary():
    from services import portfolio_engine_mc_simulation as mcs

    # 100 gleiche Werte: Schwelle und Randmittel = der Wert.
    assert mcs._lower_tail_threshold_value([-700] * 100, 5, 100) == -700
    assert mcs._lower_tail_expected_value([-700] * 100, 5, 100) == -700
    # Genau 5 von 100 unter null: VaR 95 = 0 (die Schwelle ist der 6. Wert);
    # 6 von 100: der 6. Wert.
    five = [-2000] * 5 + [100] * 95
    six = [-2000] * 6 + [100] * 94
    assert max(0, -mcs._lower_tail_threshold_value(five, 5, 100)) == 0
    assert max(0, -mcs._lower_tail_threshold_value(six, 5, 100)) == 2000


def test_engine_payload_uses_the_same_rule_for_95_and_99(monkeypatch):
    from services import portfolio_engine as pe
    from services import portfolio_engine_mc_simulation as mcs
    from tests.test_pk12_var_cvar_99 import _lognormal_kwargs

    captured = []
    real = mcs._lower_tail_threshold_value

    def spy(values, num, den):
        captured.append((num, den, list(values)))
        return real(values, num, den)

    monkeypatch.setattr(mcs, "_lower_tail_threshold_value", spy)
    res = pe._run_allocation_monte_carlo(**_lognormal_kwargs())
    target = next(v for num, den, v in captured if (num, den) == (5, 100))
    current = [v for num, den, v in captured if (num, den) == (5, 100)][1]
    assert len(target) == int(res["simulations"])
    for side, values in (("target", target), ("current", current)):
        assert res[f"{side}_var_95_1y_bps"] == _oracle_var(values, 95)
        assert res[f"{side}_cvar_95_1y_bps"] == _oracle_cvar(values, 5)
        assert res[f"{side}_var_99_1y_bps"] == _oracle_var(values, 99)
        assert res[f"{side}_cvar_99_1y_bps"] == _oracle_cvar(values, 1)
        assert res[f"{side}_cvar_95_1y_bps"] >= res[f"{side}_var_95_1y_bps"]
        assert res[f"{side}_var_99_1y_bps"] >= res[f"{side}_var_95_1y_bps"]


def test_reporting_basis_names_the_quantile_rule():
    from services.portfolio_engine_model_basis import ONE_YEAR_RISK_QUANTILE_RULE

    src = (BACKEND / "services" / "portfolio_engine_model_basis.py").read_text(encoding="utf-8")
    assert '"one_year_risk_quantile_rule": ONE_YEAR_RISK_QUANTILE_RULE,' in src
    assert ONE_YEAR_RISK_QUANTILE_RULE == "exact_lower_tail_threshold_and_tail_mass_mean_v1"


def test_glossary_states_one_rule_for_both_levels():
    from services.pdf.components import static_texts as st

    text = dict(st.kennzahlen_definitions(None))["VaR"]
    flat = " ".join(text.split())
    assert "mindestens 95 % des Szenariogewichts" in flat and "nach derselben Regel zum Konfidenzniveau 99 %" in flat
    assert "genau 5 %" in text and "1 % (CVaR 99 %)" in text
    assert "unterhalb des 5-%-Werts" not in text


def test_app_table_runs_with_depleted_and_normal_payload():
    """Echte Monolith-Funktion (Node): unter null -> «CHF 0 (Finanzierungslücke …)»,
    positive Werte unveraendert, Differenz «nicht aussagekräftig»."""
    from tests.test_monolith_fan_annotations_contract import _run_js

    body = (
        "var OUT={};var NODES={};\n"
        "function setText(id,t){OUT[id]=t;}\n"
        "function _ccyArg(){return 'CHF';}\n"
        "function fmtPct(b){return String(b);}\n"
        "function simulationCagrBps(){return 100;}\n"
        "function renderProjectionTaxDisclosure(){}\n"
        "function projectionEndOfYearText(y){return 'Ende '+(Number(y)-1);}\n"
        "var document={getElementById:function(id){if(id!=='aa-proj-delta-value')return null;"
        "NODES[id]=NODES[id]||{style:{},textContent:''};return NODES[id];}};\n"
        "function run(mc){OUT={};NODES={};renderAaProjectionEndValues({monte_carlo:mc});"
        "OUT.delta=NODES['aa-proj-delta-value'].textContent;return OUT;}\n"
        "var dep={year_labels:[2027,2071],reserve_accounting_basis:'v1',"
        "target_p50_series_rappen:[270000000,-523723552],target_p90_series_rappen:[270000000,874679376],"
        "target_p10_series_rappen:[270000000,-767148465],current_p50_series_rappen:[270000000,-610844790],"
        "current_p90_series_rappen:[270000000,468816223],current_p10_series_rappen:[270000000,-773544913]};\n"
        "var ok={year_labels:[2027,2057],reserve_accounting_basis:'v1',"
        "target_p50_series_rappen:[50000000,161714066],target_p90_series_rappen:[50000000,283494031],"
        "target_p10_series_rappen:[50000000,89419262],current_p50_series_rappen:[50000000,133992964],"
        "current_p90_series_rappen:[50000000,304993403],current_p10_series_rappen:[50000000,70387967]};\n"
        "process.stdout.write(JSON.stringify({dep:run(dep),ok:run(ok),"
        "fmt:[formatCompactCHF(0),formatCompactCHF(5237235.52),formatCompactCHF(8746793.76),"
        "formatCompactCHF(1617140.66),formatCompactCHF(1339929.64)]}));\n"
    )
    fns = ("fmtLocaleCH", "fmtNumber", "formatCompactCHFAmount", "formatCompactCHF", "monteCarloPayload",
           "simulationPayload", "aaProjectionHorizonCut", "aaSeriesValueAt", "aaReserveSockelRappen",
           "renderAaProjectionEndValues")
    out = _run_js(fns, body)
    zero, gap_med, p90, ok_med, ok_cur = out["fmt"]
    dep, ok = out["dep"], out["ok"]
    assert dep["aa-proj-median"] == f"{zero} ({D.FUNDING_GAP_PHRASE} {gap_med})"
    assert dep["aa-proj-p90"] == p90
    assert all(dep[k].startswith(zero + " (" + D.FUNDING_GAP_PHRASE) for k in
               ("aa-proj-p10", "aa-proj-current-median", "aa-proj-current-p10"))
    cells = [dep[f"aa-proj-{k}"] for k in ("median", "current-median", "p90", "current-p90", "p10", "current-p10")]
    assert not any("-" in v or "−" in v for v in cells), cells
    assert dep["delta"] == "nicht aussagekräftig"
    assert ok["aa-proj-median"] == ok_med and ok["aa-proj-current-median"] == ok_cur
    assert D.FUNDING_GAP_PHRASE not in json.dumps(ok, ensure_ascii=False)
    assert ok["delta"].startswith("+")


def test_report_tiles_use_the_same_terms_as_strategy():
    """pkq2 (P2-2/P2-4): Bericht-Kacheln nennen dieselben Groessen wie die
    Strategie -- mc_exp_vol_bps ist die simulierte Jahr-1-Volatilitaet."""
    import inspect

    from core import customer_terms as T
    from services.pdf.documents import advisory_report as ar

    source = inspect.getsource(ar)
    assert "(SIMULATED_VOLATILITY_LABEL, format_bps_as_pct(metrics.get(\"exp_vol_bps\")))" in source
    assert "(MEDIAN_RETURN_PA_LABEL, na or format_bps_as_pct(exp_return))" in source
    assert '("Erw. Volatilität"' not in source and '("Median-Rendite (simuliert)"' not in source
    assert T.SIMULATED_VOLATILITY_LABEL == "Volatilität 1 Jahr (simuliert)"
