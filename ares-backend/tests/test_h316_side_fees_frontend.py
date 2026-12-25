"""H-316: Desktop-Modul ``side-fees.js`` (VV-Gebuehr je Vergleichsseite).

Prueft statisch (Monolith/Teile) und mit ``node`` (Modul allein):
* N4: Gebuehrenfelder in Prozent mit Grenze 0-5 % (nicht ``max="500"``),
  TER nicht mehr Teil der Strategie-Gebuehr;
* N6/§5.6: kein «Mehrwert» mehr in der App (nur «Mehrwertsteuer»), Differenz
  SOLL - IST mit dem Vergleichssatz des Servers;
* Depotcheck: Kostenvergleich und Eingabe (GET/PUT provider-fees);
* Backtest: Benchmark-MWST/Produktkosten als Query (Server validiert);
* Prognosefaecher: Nominalhinweis wortgleich mit dem PDF.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from tests.monolith_source import read_monolith_bundle

REPO_ROOT = Path(__file__).resolve().parents[2]
FRONTEND = REPO_ROOT / "ares-desktop" / "frontend"
MODULE = FRONTEND / "side-fees.js"
PACKAGE_JSON = REPO_ROOT / "ares-desktop" / "package.json"
# Eigenes Budget des Moduls (gemessen, LF): nicht anheben, Logik aufteilen.
MODULE_MAX_LINES = 269
MODULE_MAX_BYTES = 16963


def test_module_is_loaded_after_main_parts_and_packaged():
    html = read_monolith_bundle()  # ares-main-12.js ist eingesetzt: das Modul laedt danach
    assert html.count('<script src="./side-fees.js"></script>') == 1
    assert html.index('src="./side-fees.js"') > html.index("function abRenderRiskMetrics(")
    assert html.index('src="./side-fees.js"') > html.index('src="./backtest-view.js"')
    assert '"frontend/side-fees.js"' in PACKAGE_JSON.read_text(encoding="utf-8")


def test_module_stays_within_its_budget():
    data = MODULE.read_bytes().replace(b"\r\n", b"\n")
    assert len(data.splitlines()) <= MODULE_MAX_LINES
    assert len(data) <= MODULE_MAX_BYTES


def test_n4_fee_inputs_are_percent_with_five_percent_cap():
    html = read_monolith_bundle()
    assert 'max="500"' not in html
    for fee_id in ("bt-fee-custody", "bt-fee-advisory", "bt-fee-benchmark"):
        tag = re.search(r'<input[^>]*id="' + fee_id + r'"[^>]*>', html).group(0)
        assert 'max="5"' in tag and 'min="0"' in tag, tag
    bundle = read_monolith_bundle()
    assert "bt-fee-ter" not in bundle and "bt-fee-ter" not in MODULE.read_text(encoding="utf-8")
    assert "ETF-Kosten der Benchmark (TER)" not in html


def test_no_value_added_wording_in_the_app():
    texts = [read_monolith_bundle(), MODULE.read_text(encoding="utf-8")]
    for text in texts:
        hits = [m.group(0) for m in re.finditer(r"Mehrwert\w*", text) if m.group(0) != "Mehrwertsteuer"]
        assert hits == [], hits
    bundle = texts[0]
    assert "sideFeeDeltaText(horizonLabel," in bundle
    assert "Mehrwert durch zielbasiertes Investieren" not in bundle


def test_fan_note_matches_pdf_wording():
    from services.pdf.components.mc_paths_chart import fan_value_basis_note

    assert fan_value_basis_note("CHF") == "Werte nominal in CHF des jeweiligen Jahres (nicht teuerungsbereinigt)."
    out = _run("console.log(JSON.stringify({note:sideFeeFanValueBasisNote('CHF')}));")
    assert out["note"] == fan_value_basis_note("CHF")


HARNESS = r"""
var calls={get:[],put:[]};
var DOM={};
// Mini-DOM (createElement/textContent; keine HTML-Einfuegestellen, H-217).
function mkEl(tag){return {tagName:String(tag||'div').toUpperCase(),nodeType:1,id:'',style:{},attrs:{},children:[],listeners:{},
  setAttribute:function(k,v){this.attrs[k]=v;if(k==='id'){this.id=v;DOM[v]=this;}},
  getAttribute:function(k){return k in this.attrs?this.attrs[k]:null;},
  appendChild:function(c){this.children.push(c);c.parentNode=this;if(c.id)DOM[c.id]=c;return c;},
  addEventListener:function(t,f){(this.listeners[t]=this.listeners[t]||[]).push(f);},
  querySelector:function(){return null;},
  get lastChild(){return this.children[this.children.length-1]||null;},
  get textContent(){return this.children.map(function(c){return c.nodeType===3?c.nodeValue:c.textContent;}).join('');},
  set textContent(v){this.children=v?[{nodeType:3,nodeValue:String(v)}]:[];}};}
function mk(id){var e=mkEl('div');e.id=id;return e;}
function findEl(e,pred){if(!e||e.nodeType!==1)return null;if(pred(e))return e;
  for(var i=0;i<e.children.length;i++){var f=findEl(e.children[i],pred);if(f)return f;}return null;}
var document={readyState:'complete',getElementById:function(id){return DOM[id]||null;},
  createElement:function(t){return mkEl(t);},createTextNode:function(t){return {nodeType:3,nodeValue:String(t)};},
  querySelector:function(){return null;},addEventListener:function(){}};
DOM['dc-content']=mk('dc-content');
function escapeHtml(v){return String(v==null?'':v).replace(/&/g,'&amp;').replace(/</g,'&lt;');}
function dcFmtCHF(r){return 'CHF '+(r/100).toFixed(2);}
function getActiveMandateId(){return 'm-1';}
function appCurrency(){return 'CHF';}
var AresRounding={formatStoredAmount:function(r,c,d){return c+' '+(r/100).toFixed(d);}};
function fmtPct(v,d){return (v/100).toFixed(d)+' %';}
function fmtSignedPct(v,d){return (v>=0?'+':'')+(v/100).toFixed(d)+' %';}
function uiAlert(o){calls.alert=o;}
var RENDERED=[];
function dcRender(data,stress){RENDERED.push(data&&data.id);}
var LINE=[];
function btRenderLineChart(c,series,o){LINE.push(series.map(function(x){return x.label;}));}
var TH=[{lastChild:{nodeType:3,nodeValue:'SOLL (Rebalancing)'}},{lastChild:{nodeType:3,nodeValue:'Benchmark (Rebalancing)'}}];
DOM['bt-metrics-table']={id:'bt-metrics-table',querySelectorAll:function(){return TH;},
  parentNode:{insertBefore:function(el){el.id='bt-side-fee-basis';DOM['bt-side-fee-basis']=el;}}};
function btRender(data){btRenderLineChart(null,[{label:'SOLL (Rebalancing)'},{label:'Benchmark (Rebalancing)'}],{});}
function monteCarloPayload(result){return result&&result.mc;}
var API={get:async function(u){calls.get.push(u);return {status_text:'1 von 1 Depots erfasst.',depots:[]};},
  put:async function(u,b){calls.put.push([u,b]);return {status_text:'',depots:[],text:'ok'};}};
"""


def _run(script: str) -> dict:
    if shutil.which("node") is None:
        pytest.skip("node binary not available")
    code = HARNESS + MODULE.read_text(encoding="utf-8") + "\n(async function(){\n" + script + "\n})()" \
        ".catch(function(e){console.error(e&&e.stack||e);process.exit(1);});"
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as handle:
        handle.write(code)
        path = handle.name
    out = subprocess.run(["node", path], capture_output=True, text=True, encoding="utf-8", timeout=60)
    Path(path).unlink(missing_ok=True)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_percent_parser_rejects_out_of_range_and_floats_noise():
    out = _run("console.log(JSON.stringify({a:sideFeePctToBps('0.95'),b:sideFeePctToBps('1,10'),"
               "c:String(sideFeePctToBps('5.01')),d:String(sideFeePctToBps('500')),e:sideFeePctToBps(''),"
               "f:String(sideFeePctToBps('0.955')),g:String(sideFeePctToBps('-1')),h:sideFeePctToBps('5')}));")
    assert out == {"a": 95, "b": 110, "c": "NaN", "d": "NaN", "e": None, "f": "NaN", "g": "NaN", "h": 500}


def test_delta_text_uses_server_comparison_label_never_value_added():
    out = _run(
        "monteCarloPayload({mc:{comparison_label:'Vergleich nicht gleichwertig: IST vor Gebühren.'}});"
        "var a=sideFeeDeltaText('2045','+CHF 10');"
        "monteCarloPayload({mc:{}});var b=sideFeeDeltaText('2045','+CHF 10');"
        "console.log(JSON.stringify({a:a,b:b}));")
    assert out["a"] == "Differenz SOLL − IST bis 2045: +CHF 10. Vergleich nicht gleichwertig: IST vor Gebühren."
    # Ohne Satz vom Server kein Urteil zur Gleichwertigkeit.
    assert out["b"] == "Differenz SOLL − IST bis 2045: +CHF 10."


def test_depot_check_renders_cost_comparison_and_keeps_original_render():
    out = _run(
        "dcRender({id:'d1',cost_comparison:{label:'Beide Seiten nach Vermögensverwaltungsgebühr: x',"
        "ter_note:'Produktkosten (TER) separat.',status_text:'1 von 1 Depots erfasst.',difference_rappen:162150,"
        "ist:{pct_text:'1.19 %',annual_cost_rappen:1189100,text:'laut Kundenunterlagen'},"
        "soll:{pct_text:'1.03 %',annual_cost_rappen:1026950,text:'Ares'}}});"
        "var btn=findEl(DOM['dc-side-fees'],function(e){return e.tagName==='BUTTON';});"
        "console.log(JSON.stringify({r:RENDERED,html:DOM['dc-side-fees'].textContent,clicks:(btn.listeners.click||[]).length,"
        "inline:Object.keys(btn.attrs).filter(function(k){return /^on/.test(k);}),editor:!!DOM['dc-side-fees-editor']}));")
    assert out["r"] == ["d1"]
    html = out["html"]
    assert "Laufende Vermögensverwaltungskosten heute und vorgeschlagen" in html
    assert "CHF 11891.00" in html and "CHF 10269.50" in html and "CHF 1621.50" in html
    assert "Beide Seiten nach Vermögensverwaltungsgebühr" in html and "Gebühr des heutigen Anbieters erfassen" in html
    # CSP: Klick per addEventListener, kein Inline-Handler
    assert out["clicks"] == 1 and out["inline"] == [] and out["editor"] is True


def test_provider_fee_editor_validates_before_put():
    out = _run(
        "var el={querySelector:function(c){var v={'.sf-rate':'6','.sf-vat':'plus_vat','.sf-vat-rate':'8.1',"
        "'.sf-origin':'client_statement','.sf-date':'2026-11-30'};return {value:v[c]};}};"
        "var bad=sideFeeReadDepot(el);"
        "var el2={querySelector:function(c){var v={'.sf-rate':'1.10','.sf-vat':'plus_vat','.sf-vat-rate':'8.1',"
        "'.sf-origin':'client_statement','.sf-date':'2026-11-30'};return {value:v[c]};}};"
        "var ok=sideFeeReadDepot(el2);"
        "var el3={querySelector:function(c){var v={'.sf-rate':'1.10','.sf-vat':'plus_vat','.sf-vat-rate':'',"
        "'.sf-origin':'client_statement','.sf-date':''};return {value:v[c]};}};"
        "console.log(JSON.stringify({bad:bad,ok:ok,novat:sideFeeReadDepot(el3)}));")
    assert "error" in out["bad"]
    assert out["ok"] == {"fee": {"annual_bps": 110, "vat_status": "plus_vat", "fee_origin": "client_statement",
                                 "as_of": "2026-11-30", "vat_rate_bps": 810}}
    assert "MWST-Satz" in out["novat"]["error"]


def test_backtest_query_carries_benchmark_vat_and_product_costs():
    out = _run(
        "DOM['bt-fee-benchmark']={value:'0.40'};DOM['bt-bm-vat']={value:'plus_vat'};DOM['bt-bm-vat-rate']={value:'8.1'};DOM['bt-bm-ter']={value:'0.20'};"
        "var a=btSideFeeQuery();DOM['bt-bm-vat']={value:''};DOM['bt-bm-ter']={value:'9'};"
        "var b=btSideFeeQuery();DOM['bt-fee-benchmark']={value:'0'};DOM['bt-bm-vat']={value:'plus_vat'};"
        "console.log(JSON.stringify({a:a,b:b,c:btSideFeeQuery()}));")
    assert out["a"] == ["benchmark_fee_vat_status=plus_vat", "benchmark_fee_vat_rate_bps=810",
                        "benchmark_product_costs_bps=20"]
    assert out["b"] == []  # ausserhalb 0-5 % nicht gesendet (Server lehnt ohnehin mit 422 ab)
    assert out["c"] == []  # «Brutto» (Gebuehr 0): keine MWST-Angabe


def test_backtest_query_hook_is_wired_into_run():
    bundle = read_monolith_bundle()
    assert "qs.push.apply(qs,btSideFeeQuery());" in bundle


def test_ab_net_row_only_with_equivalence_delta():
    out = _run(
        "var eq={policy_a:{expected_return_net_bps:370,fee_text:'1.20 % zzgl. MWST'},"
        "policy_b:{expected_return_net_bps:397,fee_text:'0.95 % zzgl. MWST'},expected_return_net_delta_bps:27,"
        "fee_equivalence:{label:'Beide Seiten nach Vermögensverwaltungsgebühr: x'}};"
        "var ne={policy_a:{expected_return_net_bps:370},policy_b:{expected_return_net_bps:null},"
        "expected_return_net_delta_bps:null,fee_equivalence:{label:'Vergleich nicht gleichwertig: B vor Gebühren.'}};"
        "var t=function(x){var e=sideFeeAbNetEl(x);return e?e.textContent:'';};"
        "console.log(JSON.stringify({eq:t(eq),ne:t(ne),old:t({policy_a:{},policy_b:{}})}));")
    assert "Erwartete Rendite nach Gebühren" in out["eq"] and "B − A +0.3 %" in out["eq"]
    assert "B − A nicht gleichwertig" in out["ne"] and "nicht berechenbar" in out["ne"]
    assert "Vergleich nicht gleichwertig" in out["ne"]
    assert out["old"] == ""  # Altantwort ohne Netto-Felder: keine Zeile


def test_h318a_backtest_legend_and_metrics_name_the_cost_basis_of_each_series():
    """H-318a F-7 / Abnahmefall Koordinator (SOLL = Benchmark-Gewichte, SOLL
    netto gegen Benchmark brutto): Legende und Spaltenkopf nennen die
    Kostenbasis, der Satz «nicht gleichwertig» steht direkt ueber den Kennzahlen."""
    out = _run(
        "btRender({benchmark:{},series_cost_basis:{soll:'nach Gebühren gemäss Vereinbarung',benchmark:'vor Gebühren'},"
        "comparison_equivalence:{equivalent:false,label:'Vergleich nicht gleichwertig: Ares-Strategie nach Gebühren, "
        "Benchmark vor Gebühren.'}});"
        "console.log(JSON.stringify({line:LINE[0],th:TH.map(function(t){return t.lastChild.nodeValue;}),"
        "box:DOM['bt-side-fee-basis'].textContent}));")
    want = ["SOLL (Rebalancing, nach Gebühren gemäss Vereinbarung)", "Benchmark (Rebalancing, vor Gebühren)"]
    assert out["line"] == want and out["th"] == want
    assert "Vergleich nicht gleichwertig: Ares-Strategie nach Gebühren, Benchmark vor Gebühren." in out["box"]


def test_module_has_no_html_sinks_and_no_inline_handlers():
    """H-217 (Ratsche Einfuegestellen, neue Datei = 0) und CSP script-src 'self'."""
    from tests.test_h217_dom_sink_ratchet import SINK

    text = MODULE.read_text(encoding="utf-8")
    assert SINK.findall(text) == []
    assert re.findall(r"\son[a-z]+=", text) == []
