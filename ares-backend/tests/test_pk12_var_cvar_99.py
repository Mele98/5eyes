"""PK-12 (H-323 F4 / H-361): VaR 99 % und CVaR 99 % zusaetzlich zum 95-%-Niveau.

LB-A weist den VaR 99 % aus (QA S. 26; OUT S. 16), aber keinen CVaR. Ares zeigt
beide Niveaus und je Niveau Schwelle (VaR) und Randmittel (CVaR), in Payload,
App und Anlagestrategie-PDF, mit Glossar.

Fachliche Definition (alle Pfade der Simulation gleich gewichtet):
  * VaR 99 % = max(0, -v), v = groesster Wert, den mindestens 99 % der
    1-Jahres-Renditen erreichen: aufsteigend sortiert Position floor(N/100).
    Exakt, ohne Interpolation (floor-Regel wie H-358 N1 / #1189).
  * CVaR 99 % = max(0, -Mittel ueber genau 1 % des Szenariogewichts):
    die floor(N/100) kleinsten Werte voll, vom naechsten der Bruchteil
    (Acerbi/Tasche). Rundung bei .5 zum groesseren Verlust.

Orakel unabhaengig mit Fraction bzw. analytisch (Lognormal), nie ueber die
Produktfunktion. Stichtag: die Tests haengen nicht vom Datum ab; der Lauf ist an
start_year=2026 gebunden.
"""
from __future__ import annotations

import json

import math
import random
import re
import sys
from fractions import Fraction
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import pytest

from models import tenant  # noqa: F401  (Mapper-Registry vollstaendig)
import tests.test_aa4_year1_var_cashflow_neutral as aa4
import services.portfolio_engine as pe
import services.portfolio_engine_mc_simulation as mcs
from core import customer_terms as T

FRONT = BACKEND_ROOT.parent / "ares-desktop" / "frontend"


@pytest.fixture(autouse=True)
def _frozen_valuation_date():
    """Paket-Tests mit eingefrorenem Stichtag 2027-01-02 (H-361)."""
    import datetime

    from services.valuation_clock import bound_valuation_date

    with bound_valuation_date(datetime.date(2027, 1, 2)):
        yield


# ---------------------------------------------------------------- Orakel

def _oracle_var99(values):
    """Groesster Wert v mit 100 * #(x >= v) >= 99 * N, direkt durch Zaehlen."""
    n = len(values)
    best = None
    for v in sorted(set(values)):
        if 100 * sum(1 for x in values if x >= v) >= 99 * n:
            best = v
    return max(0, -best)


def _oracle_cvar99(values):
    ordered = sorted(Fraction(x) for x in values)
    mass = Fraction(len(ordered), 100)
    acc, left = Fraction(0), mass
    for x in ordered:
        take = min(Fraction(1), left)
        if take <= 0:
            break
        acc += x * take
        left -= take
    mean = acc / mass
    loss = -mean
    # .5 zum groesseren Verlust
    rounded = math.floor(loss + Fraction(1, 2))
    return max(0, rounded)


# ---------------------------------------------------------------- Helfer exakt

@pytest.mark.parametrize("n", [1, 2, 99, 100, 101, 199, 200, 201, 2500])
def test_threshold_is_exact_floor_rule_at_every_size(n):
    rng = random.Random(1200 + n)
    values = [rng.randint(-3000, 3000) for _ in range(n)]
    got = max(0, -mcs._lower_tail_threshold_value(values, 1, 100))
    assert got == _oracle_var99(values)
    # Grenze beidseitig: v erfuellt die 99-%-Bedingung, der naechstgroessere Wert nicht.
    v = mcs._lower_tail_threshold_value(values, 1, 100)
    assert 100 * sum(1 for x in values if x >= v) >= 99 * n
    bigger = [x for x in sorted(set(values)) if x > v]
    if bigger:
        assert 100 * sum(1 for x in values if x >= bigger[0]) < 99 * n


def test_threshold_boundary_exactly_one_percent_below():
    """N = 1000: genau 10 Werte bei -2000, 990 bei +100. 99 % erreichen +100
    -> VaR 0; ein elfter tiefer Wert -> die Schwelle faellt auf -2000."""
    ten = [-2000] * 10 + [100] * 990
    assert max(0, -mcs._lower_tail_threshold_value(ten, 1, 100)) == 0
    eleven = [-2000] * 11 + [100] * 989
    assert max(0, -mcs._lower_tail_threshold_value(eleven, 1, 100)) == 2000
    # Interpolation (alte _percentile-Regel) laege dazwischen -- falsch an der Grenze.
    assert -mcs._percentile(ten, 0.01) not in (0, 2000)


def test_ties_hundred_identical_values():
    assert mcs._lower_tail_threshold_value([-700] * 100, 1, 100) == -700
    assert mcs._lower_tail_expected_value([-700] * 100, 1, 100) == -700


@pytest.mark.parametrize("n", [1, 7, 99, 100, 150, 250, 2500])
def test_cvar99_matches_fraction_oracle(n):
    rng = random.Random(4200 + n)
    values = [rng.randint(-4000, 3000) for _ in range(n)]
    got = max(0, -mcs._lower_tail_expected_value(values, 1, 100))
    assert got == _oracle_cvar99(values)


def test_cvar99_fractional_mass_and_rounding():
    # N = 150 -> Masse 1.5: der kleinste Wert voll, der zweite halb.
    values = [-3001, -1000] + [500] * 148
    # Mittel = (-3001 + 0.5 * -1000) / 1.5 = -2334.0 -> Verlust 2334
    assert mcs._lower_tail_expected_value(values, 1, 100) == -2334
    # .5-Fall: N = 200 -> Masse 2: (-1001 + -1000) / 2 = -1000.5 -> Verlust 1001 (vorsichtig)
    assert mcs._lower_tail_expected_value([-1001, -1000] + [0] * 198, 1, 100) == -1001


def test_shortfall_threshold_unchanged_by_generalisation():
    """Der Fehlbetrag-P25 (#1189) bleibt bitgleich: Position floor(N/4)."""
    rng = random.Random(7)
    for n in (1, 3, 4, 5, 999, 1000, 1001):
        values = [rng.randint(-10_000, 10_000) for _ in range(n)]
        assert mcs._shortfall_threshold_value(values) == sorted(values)[n // 4]


def test_invalid_tail_rejected():
    with pytest.raises(ValueError):
        mcs._lower_tail_threshold_value([1, 2], 0, 100)
    with pytest.raises(ValueError):
        mcs._lower_tail_expected_value([1, 2], 100, 100)


# ---------------------------------------------------------------- Engine

def _lognormal_kwargs():
    cma = aa4._equity_risk_cma()
    cma.equity_ch_return_bps = 500
    cma.equity_ch_vol_bps = 1000
    cma.equity_intl_return_bps = 500
    cma.equity_intl_vol_bps = 1000
    kw = aa4._kwargs([0, 0, 0])
    kw["cma"] = cma
    return kw


def test_engine_payload_lognormal_oracle_and_exact_recompute(monkeypatch):
    """Lognormal mu = 5 %, sigma = 10 % (arithmetisch): VaR99 = 16.20 %,
    VaR95 = 10.60 % (analytisch). Der simulierte Wert liegt innerhalb +-2 SE,
    und die Payload ist exakt die floor-Regel bzw. das Fraction-Randmittel der
    tatsaechlich simulierten 1-Jahres-Renditen."""
    captured = []
    real = mcs._lower_tail_threshold_value

    def spy(values, num, den):
        captured.append(list(values))
        return real(values, num, den)

    monkeypatch.setattr(mcs, "_lower_tail_threshold_value", spy)
    res = pe._run_allocation_monte_carlo(**_lognormal_kwargs())

    s2 = math.log(1 + (0.10 / 1.05) ** 2)
    s, m = math.sqrt(s2), math.log(1.05) - s2 / 2
    z99, z95 = -2.326347874, -1.644853627
    var99 = -(math.exp(m + z99 * s) - 1)
    var95 = -(math.exp(m + z95 * s) - 1)
    assert round(var99 * 100, 2) == 16.20 and round(var95 * 100, 2) == 10.60

    n = int(res["simulations"])
    density = math.exp(-z99 * z99 / 2) / math.sqrt(2 * math.pi) / ((1 - var99) * s)
    se_bps = math.sqrt(0.01 * 0.99 / n) / density * 10000
    assert abs(res["target_var_99_1y_bps"] - var99 * 10000) <= 2 * se_bps

    target_returns = captured[0]
    assert len(target_returns) == n
    assert res["target_var_99_1y_bps"] == _oracle_var99(target_returns)
    assert res["target_cvar_99_1y_bps"] == _oracle_cvar99(target_returns)
    assert res["current_var_99_1y_bps"] == _oracle_var99(captured[1])
    assert res["current_cvar_99_1y_bps"] == _oracle_cvar99(captured[1])
    # Ordnung der Kennzahlen.
    assert res["target_cvar_99_1y_bps"] >= res["target_var_99_1y_bps"] >= res["target_var_95_1y_bps"] > 0
    assert res["target_cvar_99_1y_bps"] >= res["target_cvar_95_1y_bps"]


@pytest.mark.parametrize("seed", ["pk12-a", "pk12-b", "pk12-c"])
def test_cvar99_not_below_var99_on_every_seed(seed):
    kw = _lognormal_kwargs()
    kw["mandate_id"] = seed
    res = pe._run_allocation_monte_carlo(**kw)
    assert res["target_cvar_99_1y_bps"] >= res["target_var_99_1y_bps"]
    assert res["current_cvar_99_1y_bps"] >= res["current_var_99_1y_bps"]


def test_95_level_follows_the_99_rule():
    """pkq2 (P2-3): das 95-%-Niveau folgt derselben Regel wie 99 % (exakte
    Schwelle, Randmittel ueber genau den Randanteil), vorher interpoliert."""
    res = pe._run_allocation_monte_carlo(**_lognormal_kwargs())
    assert "target_var_95_1y_bps" in res and "target_cvar_95_1y_bps" in res
    src = (BACKEND_ROOT / "services" / "portfolio_engine_mc_simulation.py").read_text(encoding="utf-8")
    assert '"target_var_95_1y_bps": max(0, -_lower_tail_threshold_value(target_year_one_returns, 5, 100)),' in src
    assert '"target_cvar_95_1y_bps": max(0, -_lower_tail_expected_value(target_year_one_returns, 5, 100)),' in src
    assert "_percentile(target_year_one_returns, 0.05)" not in src


def test_response_schema_keeps_the_99_fields():
    from schemas.allocation import MonteCarloResponse

    fields = MonteCarloResponse.model_fields
    for key in ("target_var_99_1y_bps", "target_cvar_99_1y_bps", "current_var_99_1y_bps", "current_cvar_99_1y_bps"):
        assert key in fields and fields[key].default is None, key


# ---------------------------------------------------------------- PDF

def _section_text(**kwargs):
    from services.pdf.components.risiko_metriken import make_risiko_metriken_section

    base = dict(expected_return_bps=420, median_cagr_bps=380, volatility_bps=900,
                max_drawdown_bps=1800, var_95_bps=1060)
    base.update(kwargs)
    flow = make_risiko_metriken_section(**base)
    table = flow[1]
    rows = []
    for row in table._cellvalues:
        cells = []
        for cell in row:
            texts = [inner[0].getPlainText() for inner in cell._cellvalues]
            cells.append(texts)
        rows.append(cells)
    # PK-12: die Risikoreihe ist kompakt («LABEL Wert» / Art); fuer die
    # Pruefung in [Label, Wert, Art] zerlegt (Label ohne Leerzeichen).
    # pkq2 (P3): Etikett «VaR 95 %» mit Abstand -> nach den ersten drei Woertern trennen.
    rows[1] = [[" ".join(head.split(" ")[:3]), " ".join(head.split(" ")[3:]), sub]
               for head, sub in rows[1]]
    return rows


def test_pdf_shows_both_levels_in_own_row():
    rows = _section_text(var_99_bps=1607, cvar_95_bps=1395, cvar_99_bps=1903)
    assert len(rows) == 2
    risk = rows[1]
    assert [c[0] for c in risk] == ["VaR 95 %", "VaR 99 %", "CVaR 95 %", "CVaR 99 %"]  # pkq2: ohne Versalien
    assert [c[1] for c in risk] == ["−10.60 %", "−16.07 %", "−13.95 %", "−19.03 %"]
    assert [c[2] for c in risk] == [T.VAR_SUBTITLE_TEXT, T.VAR_SUBTITLE_TEXT,
                                    T.CVAR_SUBTITLE_TEXT, T.CVAR_SUBTITLE_TEXT]
    # Rendite-Reihe ohne VaR (kein doppeltes Etikett).
    assert not any("VaR" in c[0] for c in rows[0])


def test_pdf_legacy_run_without_99_is_not_computed_never_zero():
    rows = _section_text(cvar_95_bps=1395)
    risk = rows[1]
    assert risk[1][1] == T.RISK_METRIC_NOT_COMPUTED_TEXT and risk[3][1] == T.RISK_METRIC_NOT_COMPUTED_TEXT
    assert risk[1][2] == T.RISK_METRIC_NOT_COMPUTED_SUBTITLE
    assert risk[0][1] == "−10.60 %"


def test_pdf_zero_is_a_value():
    rows = _section_text(var_95_bps=0, var_99_bps=0, cvar_95_bps=0, cvar_99_bps=0)
    assert [c[1] for c in rows[1]] == ["0.00 %"] * 4  # pkq2 (P3)


def test_router_reads_the_99_fields_from_the_run_payload():
    src = (BACKEND_ROOT / "routers" / "pdf_reports.py").read_text(encoding="utf-8")
    assert 'var_99_bps = _optional_mc_bps(mc, "target_var_99_1y_bps")' in src
    assert 'cvar_95_bps = _optional_mc_bps(mc, "target_cvar_95_1y_bps")' in src
    assert 'cvar_99_bps = _optional_mc_bps(mc, "target_cvar_99_1y_bps")' in src
    doc = (BACKEND_ROOT / "services" / "pdf" / "documents" / "anlagestrategie.py").read_text(encoding="utf-8")
    assert doc.count('var_99_bps=getattr(data, "var_99_bps", None)') == 2
    assert doc.count('cvar_99_bps=getattr(data, "cvar_99_bps", None)') == 2


def test_glossary_defines_var_and_cvar_once():
    from services.pdf.components import static_texts as st

    labels = [label for label, _ in st.kennzahlen_definitions(None)]
    assert labels.count("VaR") == 1 and "CVaR" not in labels  # ein Eintrag fuer beide
    glossary = dict(st.kennzahlen_definitions(None))
    assert glossary["VaR"] == st.VAR_GLOSSARY_TEXT
    assert "mindestens 99 % des Szenariogewichts" in glossary["VaR"]
    assert "CVaR (Expected Shortfall)" in glossary["VaR"] and "1 % (CVaR 99 %) des Szenariogewichts" in glossary["VaR"]
    assert "nie kleiner als der VaR zum selben Niveau" in glossary["VaR"]
    for text in (glossary["VaR"], T.VAR_99_TOOLTIP_TEXT, T.CVAR_99_TOOLTIP_TEXT):
        # Schwelle, keine Haeufigkeit.
        assert not re.search(r"\d+ ?% der (simulierten )?(Verläufe|Fälle|Pfade)", text), text
        assert "ß" not in text


# ---------------------------------------------------------------- App

def test_app_table_has_99_rows_with_contract_tooltips():
    """App: eigenes Modul (Monolith-Budget), Tooltips wortgleich zum Textvertrag,
    der falsche Tooltip «max. erwarteter Verlust» ist weg, keine zweite Formel."""
    from tests.monolith_source import read_monolith_bundle

    html = read_monolith_bundle()
    assert html.count('<script src="./risk-metrics-99.js"></script>') == 1
    # nach der Anzeige-Funktion (ares-main-12.js, im Bundle eingesetzt)
    assert html.index('<script src="./risk-metrics-99.js"></script>') > html.index("function applyAllocationEngineResult(")
    assert "max. erwarteter Verlust" not in html and 'id="aa-proj-cvar95"' in html
    js = (FRONT / "risk-metrics-99.js").read_text(encoding="utf-8")
    for text in (T.VAR_95_TOOLTIP_TEXT, T.VAR_99_TOOLTIP_TEXT, T.CVAR_99_TOOLTIP_TEXT):
        assert f"'{text}'" in js, text
    for key in ("'var_99_1y_bps'", "'cvar_99_1y_bps'", "'target_' + row[3]", "'current_' + row[3]",
                "'aa-proj-' + row[0]", "'aa-proj-current-' + row[0]", "'nicht berechnet'"):
        assert key in js, key
    assert "0.99" not in js and "sort(" not in js and ".innerHTML" not in js
    m12 = (FRONT / "ares-main-12.js").read_text(encoding="utf-8")
    m09 = (FRONT / "ares-main-09.js").read_text(encoding="utf-8")
    assert m12.count("if(window.aresRisk99)aresRisk99(mc,formatRiskLossBps);") == 1
    assert m09.count("if(window.aresRisk99)aresRisk99(null);") == 1


def test_app_module_renders_rows_values_and_legacy_in_a_dom():
    """Das Modul in einer echten DOM-Umgebung (node + minimaler DOM): Zeilen als
    Kopie der CVaR-95-Zeile, Werte ueber den Formatter der Hauptansicht,
    Altlauf «nicht berechnet», Zuruecksetzen auf Strich."""
    import shutil
    import subprocess

    node = shutil.which("node")
    if node is None:
        pytest.skip("node nicht verfuegbar")
    script = r"""
const fs = require('fs');
function El(tag){ this.tagName=tag; this.children=[]; this.style={}; this.title=''; this.id=''; this._t=''; this.parentNode=null; }
Object.defineProperty(El.prototype,'textContent',{get(){return this._t;},set(v){this._t=String(v);}});
Object.defineProperty(El.prototype,'nextSibling',{get(){const s=this.parentNode.children;return s[s.indexOf(this)+1]||null;}});
Object.defineProperty(El.prototype,'previousElementSibling',{get(){const s=this.parentNode.children;return s[s.indexOf(this)-1]||null;}});
El.prototype.appendChild=function(c){c.parentNode=this;this.children.push(c);return c;};
El.prototype.insertBefore=function(c,ref){c.parentNode=this;const i=ref?this.children.indexOf(ref):this.children.length;this.children.splice(i,0,c);return c;};
El.prototype.cloneNode=function(){const n=new El(this.tagName);n.title=this.title;n.id=this.id;n._t=this._t;n.style=Object.assign({},this.style);this.children.forEach(c=>n.appendChild(c.cloneNode()));return n;};
const tbody=new El('tbody');
function row(label,id,cur){const tr=new El('tr');const a=new El('td');a._t=label;a.title='alt';const b=new El('td');b.id=id;const c=new El('td');c.id=cur;tr.appendChild(a);tr.appendChild(b);tr.appendChild(c);tbody.appendChild(tr);return tr;}
row('VaR 95% (1J)','aa-proj-var95','aa-proj-current-var95');
row('CVaR 95% (1J)','aa-proj-cvar95','aa-proj-current-cvar95');
row('Max Drawdown (Median)','aa-proj-drawdown','aa-proj-current-drawdown');
function all(n,out){out.push(n);n.children.forEach(c=>all(c,out));return out;}
global.document={readyState:'complete',getElementById(id){return all(tbody,[]).find(n=>n.id===id)||null;},addEventListener(){}};
global.window=global;
eval(fs.readFileSync(process.argv[process.argv.length-1],'utf8'));
const fmt=v=>'-'+(v/100).toFixed(1)+' %';
const out={};
out.labels=tbody.children.map(tr=>tr.children[0].textContent);
out.var95title=tbody.children[0].children[0].title;
aresRisk99({target_var_95_1y_bps:1266,target_var_99_1y_bps:1777,current_var_99_1y_bps:1198,target_cvar_99_1y_bps:2023,current_cvar_99_1y_bps:1356},fmt);
out.full=['aa-proj-var99','aa-proj-current-var99','aa-proj-cvar99','aa-proj-current-cvar99'].map(i=>document.getElementById(i).textContent);
out.color=document.getElementById('aa-proj-var99').style.color;
aresRisk99({target_var_95_1y_bps:1266},fmt);
out.legacy=['aa-proj-var99','aa-proj-current-cvar99'].map(i=>document.getElementById(i).textContent);
aresRisk99(null,fmt);
out.reset=['aa-proj-var99','aa-proj-cvar99'].map(i=>document.getElementById(i).textContent);
aresRisk99(null,fmt);
out.rows=tbody.children.length;
console.log(JSON.stringify(out));
"""
    proc = subprocess.run([node, "-e", script, "--", str(FRONT / "risk-metrics-99.js")],
                          capture_output=True, text=True, encoding="utf-8", check=True)
    out = json.loads(proc.stdout)
    assert out["labels"] == ["VaR 95% (1J)", "CVaR 95% (1J)", "VaR 99% (1J)", "CVaR 99% (1J)", "Max Drawdown (Median)"]
    assert out["var95title"] == T.VAR_95_TOOLTIP_TEXT
    assert out["full"] == ["-17.8 %", "-12.0 %", "-20.2 %", "-13.6 %"]
    assert out["color"] == "var(--warn)"  # SOLL hoeher als IST = schlechter
    assert out["legacy"] == ["nicht berechnet", "nicht berechnet"]
    assert out["reset"] == ["—", "—"]
    assert out["rows"] == 5  # kein zweites Einfuegen

def test_app_module_is_packaged():
    """Packaging-Smoke (app.asar): das Modul steht in der Dateiliste des Builds."""
    package = json.loads((FRONT.parent / "package.json").read_text(encoding="utf-8"))
    assert "frontend/risk-metrics-99.js" in package["build"]["files"]
