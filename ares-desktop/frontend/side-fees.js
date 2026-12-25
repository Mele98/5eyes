// H-316 (Owner-Konzept H-315): Vermoegensverwaltungsgebuehr je Vergleichsseite.
// Eigenstaendiges Modul (Budget im Test tests/test_h316_side_fees_frontend.py),
// haengt sich an bestehende Renderer, ohne den Monolithen zu vergroessern:
// * Depotcheck: Kostenvergleich heute (Anbieter) gegen vorgeschlagen und
//   Eingabe der Gebuehr des heutigen Anbieters je Depot (GET/PUT provider-fees);
// * Backtest: Benchmark-Gebuehr mit MWST und Produktkosten (offengelegt, nicht
//   abgezogen), speicherbar am Mandat (PUT benchmark-fee);
// * Prognose: Differenz SOLL - IST mit dem Vergleichssatz des Servers
//   (monte_carlo.comparison_label), keine Wertung als Vorteil;
// * Prognosefaecher: Hinweis «Werte nominal ... des jeweiligen Jahres» (wie PDF).
// Alle Saetze und Texte kommen vom Server (core.fee_agreement); hier keine Rechnung.
var SIDE_FEE_MAX_PCT=5;
var SIDE_FEE_LAST_COMPARISON='';
function sideFeeEsc(x){return typeof escapeHtml==='function'?escapeHtml(String(x==null?'':x)):String(x==null?'':x);}
function sideFeePctToBps(text,maxPct){
  var raw=String(text==null?'':text).trim().replace(',','.');
  if(!raw)return null;
  if(!/^\d+(\.\d{1,2})?$/.test(raw))return NaN;
  var n=Math.round(parseFloat(raw)*100);
  return n>=0&&n<=(maxPct||SIDE_FEE_MAX_PCT)*100?n:NaN;
}
// MWST-Satz 0.01-30 % (Server: 1-3000 bp).
function sideFeeVatToBps(text){var n=sideFeePctToBps(text,30);return n===0?NaN:n;}
function sideFeeBpsToPct(bps){return bps==null?'':(Number(bps)/100).toFixed(2);}

// --- Prognose: Differenz SOLL - IST ----------------------------------------
function sideFeeDeltaText(horizonLabel,amountText){
  // Ohne Satz vom Server (alter Stand) kein Urteil zur Gleichwertigkeit.
  return ('Differenz SOLL − IST bis '+horizonLabel+': '+amountText+'. '+SIDE_FEE_LAST_COMPARISON).trim();
}
if(typeof monteCarloPayload==='function'){
  var _sideFeeMcPayload=monteCarloPayload;
  monteCarloPayload=function(result){
    var mc=_sideFeeMcPayload(result);
    SIDE_FEE_LAST_COMPARISON=(mc&&typeof mc.comparison_label==='string')?mc.comparison_label:'';
    return mc;
  };
}

// --- Prognosefaecher: nominal (wie services/pdf/components/mc_paths_chart.py) ---
function sideFeeFanValueBasisNote(ccy){
  var unit=ccy?' in '+ccy:'';
  return 'Werte nominal'+unit+' des jeweiligen Jahres (nicht teuerungsbereinigt).';
}
function sideFeeRenderFanNote(){
  if(typeof document==='undefined'||typeof document.querySelector!=='function')return;
  var foot=document.querySelector('.aa-fan-footnote');
  if(!foot||foot.getAttribute('data-nominal'))return;
  foot.setAttribute('data-nominal','1');
  var ccy=typeof appCurrency==='function'?appCurrency():'CHF';
  foot.textContent=String(foot.textContent||'').trim()+' '+sideFeeFanValueBasisNote(ccy);
}

// --- Depotcheck: Kostenvergleich und Eingabe je Depot -----------------------
// Auf den Rappen wie im PDF: die Differenz geht exakt auf.
function sideFeeAmount(r){
  if(typeof AresRounding!=='undefined'&&AresRounding.formatStoredAmount)
    return AresRounding.formatStoredAmount(Number(r)||0,typeof appCurrency==='function'?appCurrency():'CHF',2,{typography:'screen'});
  return 'CHF '+(Number(r)/100).toFixed(2);
}
function sideFeeCostRows(cmp){
  var row=function(label,side){
    side=side||{};
    var amount=side.annual_cost_rappen==null?'nicht erfasst':sideFeeAmount(side.annual_cost_rappen);
    return '<tr><td>'+sideFeeEsc(label)+'</td><td style="text-align:right">'+sideFeeEsc(side.pct_text||'nicht erfasst')
      +'</td><td style="text-align:right">'+sideFeeEsc(amount)+'</td><td>'+sideFeeEsc(side.text||'')+'</td></tr>';
  };
  var diff=cmp.difference_rappen==null?'':'<tr><td colspan="2"><b>Differenz heute − vorgeschlagen</b></td><td style="text-align:right"><b>'
    +sideFeeEsc(sideFeeAmount(cmp.difference_rappen))+'</b></td><td>nach Vermögensverwaltungsgebühr beider Seiten</td></tr>';
  return row('Heutiges Depot',cmp.ist)+row('Ares-Strategie',cmp.soll)+diff;
}
function sideFeeRenderDepotCheck(data){
  if(typeof document==='undefined')return;
  var host=document.getElementById('dc-content');
  if(!host)return;
  var box=document.getElementById('dc-side-fees');
  if(!box){box=document.createElement('div');box.id='dc-side-fees';box.style.cssText='margin-top:12px;font-size:12px;line-height:1.5';host.appendChild(box);}
  var cmp=data&&data.cost_comparison;
  if(!cmp){box.innerHTML='';return;}
  box.innerHTML='<div style="font-weight:600;margin-bottom:4px">Laufende Vermögensverwaltungskosten heute und vorgeschlagen</div>'
    +'<table style="width:100%;border-collapse:collapse"><thead><tr><th style="text-align:left">Seite</th><th style="text-align:right">Satz p.a.</th><th style="text-align:right">Betrag p.a.</th><th style="text-align:left">Grundlage</th></tr></thead><tbody>'
    +sideFeeCostRows(cmp)+'</tbody></table>'
    +'<div style="color:var(--n6);margin-top:4px">'+sideFeeEsc(cmp.label||'')+' '+sideFeeEsc(cmp.ter_note||'')+'</div>'
    +'<div style="margin-top:4px">'+sideFeeEsc(cmp.status_text||'')+' <button class="btn btn-sm" type="button" onclick="openProviderFeesEditor()">Gebühr des heutigen Anbieters erfassen</button></div>'
    +'<div id="dc-side-fees-editor"></div>';
}
if(typeof dcRender==='function'){
  var _sideFeeDcRender=dcRender;
  dcRender=function(data,stress){_sideFeeDcRender(data,stress);sideFeeRenderDepotCheck(data);};
}
function sideFeeDepotRowHtml(d){
  var f=d.fee||{},inp='padding:3px 4px;font-size:12px;border:1px solid var(--b1);border-radius:4px';
  var opt=function(v,l,cur){return '<option value="'+v+'"'+(cur===v?' selected':'')+'>'+l+'</option>';};
  return '<div class="sf-depot" data-wp="'+sideFeeEsc(d.wp_id)+'" style="margin-top:8px">'
    +'<div style="font-weight:600">'+sideFeeEsc(d.label)+(d.age_note?' <span style="color:var(--warn)">'+sideFeeEsc(d.age_note)+'</span>':'')+'</div>'
    +'<label>Satz % p.a. <input class="sf-rate" type="number" min="0" max="'+SIDE_FEE_MAX_PCT+'" step="0.01" style="'+inp+';width:70px" value="'+sideFeeBpsToPct(f.annual_bps)+'"></label> '
    +'<label>MWST <select class="sf-vat" style="'+inp+'">'+opt('plus_vat','zzgl.',f.vat_status)+opt('incl_vat','inkl.',f.vat_status)+opt('no_vat','keine',f.vat_status)+'</select></label> '
    +'<label>MWST-Satz % <input class="sf-vat-rate" type="number" min="0.01" max="30" step="0.01" style="'+inp+';width:60px" value="'+sideFeeBpsToPct(f.vat_rate_bps)+'"></label> '
    +'<label>Herkunft <select class="sf-origin" style="'+inp+'">'+opt('client_statement','laut Kundenunterlagen',f.fee_origin)+opt('assumed_user_input','angenommen',f.fee_origin)+'</select></label> '
    +'<label>Datum <input class="sf-date" type="date" style="'+inp+'" value="'+sideFeeEsc(f.as_of||'')+'"></label> '
    +'<button class="btn btn-sm" type="button" data-sf-action="save">Speichern</button> '
    +'<button class="btn btn-sm" type="button" data-sf-action="remove">Entfernen</button>'
    +(d.fee_text?'<div style="color:var(--n6)">'+sideFeeEsc(d.fee_text)+'</div>':'')+'</div>';
}
function sideFeeReadDepot(el){
  var get=function(c){var x=el.querySelector('.'+c);return x?String(x.value||'').trim():'';};
  var rate=sideFeePctToBps(get('sf-rate')),vat=get('sf-vat'),vatRate=sideFeeVatToBps(get('sf-vat-rate'));
  if(rate===null||rate!==rate)return {error:'Satz in Prozent von 0 bis 5.00 erfassen (höchstens zwei Nachkommastellen).'};
  if(vat==='plus_vat'&&(vatRate===null||vatRate!==vatRate))return {error:'Bei «zzgl. MWST» den MWST-Satz erfassen.'};
  var fee={annual_bps:rate,vat_status:vat,fee_origin:get('sf-origin'),as_of:get('sf-date')||null};
  if(vat==='plus_vat')fee.vat_rate_bps=vatRate;
  return {fee:fee};
}
async function openProviderFeesEditor(){
  var box=document.getElementById('dc-side-fees-editor');
  var mid=typeof getActiveMandateId==='function'?getActiveMandateId():null;
  if(!box||!mid)return;
  var data;
  try{data=await API.get('/mandates/'+encodeURIComponent(mid)+'/provider-fees');}
  catch(e){box.textContent=String(e&&(e.detail&&e.detail.message||e.detail||e.message)||'Nicht geladen');return;}
  sideFeeRenderEditor(box,mid,data);
}
function sideFeeRenderEditor(box,mid,data,notice){
  var depots=(data&&data.depots)||[];
  box.innerHTML=(notice?'<div role="status">'+sideFeeEsc(notice)+'</div>':'')
    +'<div style="color:var(--n6)">'+sideFeeEsc(data&&data.status_text||'')+' Konten und Liquidität tragen keine Vermögensverwaltungsgebühr.</div>'
    +(depots.length?depots.map(sideFeeDepotRowHtml).join(''):'<div>Kein aktives Wertschriftendepot im Beratungsvermögen erfasst.</div>');
  box.onclick=async function(ev){
    var btn=ev.target&&ev.target.closest?ev.target.closest('[data-sf-action]'):null;
    if(!btn)return;
    var el=btn.closest('.sf-depot'),body={fee:null};
    if(btn.getAttribute('data-sf-action')==='save'){
      var read=sideFeeReadDepot(el);
      if(read.error){uiAlert({level:'warn',message:read.error});return;}
      body.fee=read.fee;
    }
    var out;
    try{out=await API.put('/mandates/'+encodeURIComponent(mid)+'/provider-fees/'+encodeURIComponent(el.getAttribute('data-wp')),body);}
    catch(e){uiAlert({level:'warn',message:String(e&&(e.detail&&e.detail.message||e.detail||e.message)||'Nicht gespeichert')});return;}
    sideFeeRenderEditor(box,mid,out,'Gespeichert. Die Prognose dieses Mandats ist damit veraltet: Strategie neu berechnen; den Depot-Check neu laden.');
  };
}

// --- Backtest: Benchmark-Gebuehr mit MWST und Produktkosten -----------------
function sideFeeRenderBacktestFields(){
  if(typeof document==='undefined')return;
  var anchor=document.getElementById('bt-fee-benchmark');
  if(!anchor||document.getElementById('bt-bm-vat'))return;
  var holder=anchor.closest?anchor.closest('div').parentNode:anchor.parentNode;
  var inp='font-size:11px;padding:3px 5px';
  var div=document.createElement('div');
  div.style.cssText='display:flex;gap:6px;flex-wrap:wrap;align-items:center;margin-top:4px;font-size:11px';
  div.innerHTML='<label>MWST <select class="fi" id="bt-bm-vat" style="'+inp+'"><option value="">keine</option><option value="plus_vat">zzgl.</option><option value="incl_vat">inkl.</option></select></label>'
    +'<label>MWST-Satz % <input class="fi" id="bt-bm-vat-rate" type="number" min="0.01" max="30" step="0.01" style="'+inp+';width:60px"></label>'
    +'<label title="Die Renditereihen sind Kurse von Indexfonds; deren Fondskosten sind bereits enthalten. Nur zusätzliche Annahme, wird nicht abgezogen.">Zusätzliche Produktkosten (TER) % <input class="fi" id="bt-bm-ter" type="number" min="0" max="'+SIDE_FEE_MAX_PCT+'" step="0.01" style="'+inp+';width:60px"></label>'
    +'<span style="color:var(--n6)">offengelegt, nicht abgezogen</span>'
    +'<button class="btn btn-sm" type="button" onclick="sideFeeSaveBenchmark()">Für dieses Mandat speichern</button>';
  holder.appendChild(div);
}
function btSideFeeQuery(){
  if(typeof document==='undefined')return [];
  var val=function(id){var el=document.getElementById(id);return el?String(el.value||'').trim():'';};
  var qs=[],vat=val('bt-bm-vat'),rate=sideFeeVatToBps(val('bt-bm-vat-rate')),ter=sideFeePctToBps(val('bt-bm-ter'));
  if(!(sideFeePctToBps(val('bt-fee-benchmark'))>0))vat=''; // ohne Gebuehr keine MWST
  if(vat)qs.push('benchmark_fee_vat_status='+encodeURIComponent(vat));
  if(vat==='plus_vat'&&rate===rate&&rate!==null)qs.push('benchmark_fee_vat_rate_bps='+rate);
  if(ter===ter&&ter!==null)qs.push('benchmark_product_costs_bps='+ter);
  return qs;
}
async function sideFeeSaveBenchmark(){
  var mid=typeof getActiveMandateId==='function'?getActiveMandateId():null;
  if(!mid)return;
  var val=function(id){var el=document.getElementById(id);return el?String(el.value||'').trim():'';};
  var rate=sideFeePctToBps(val('bt-fee-benchmark')),vat=val('bt-bm-vat')||'no_vat',vatRate=sideFeeVatToBps(val('bt-bm-vat-rate')),ter=sideFeePctToBps(val('bt-bm-ter'));
  if(rate===null||rate!==rate){uiAlert({level:'warn',message:'Benchmark-Gebühr in Prozent von 0 bis 5.00 erfassen.'});return;}
  var fee={annual_bps:rate,vat_status:vat};
  if(vat==='plus_vat')fee.vat_rate_bps=vatRate;
  if(ter===ter&&ter!==null)fee.product_costs_bps=ter;
  try{var out=await API.put('/mandates/'+encodeURIComponent(mid)+'/benchmark-fee',{fee:rate>0||ter?fee:null});uiAlert({level:'info',message:'Gespeichert: '+out.text});}
  catch(e){uiAlert({level:'warn',message:String(e&&(e.detail&&e.detail.message||e.detail||e.message)||'Nicht gespeichert')});}
}

// --- A/B: erwartete Rendite nach eigener Policy-Gebuehr (Server-Satz) ---------
function sideFeeAbNetHtml(data){
  var a=(data&&data.policy_a)||{},b=(data&&data.policy_b)||{},eq=(data&&data.fee_equivalence)||{};
  if(a.expected_return_net_bps==null&&b.expected_return_net_bps==null)return '';
  var pct=function(v){return v==null?'nicht berechenbar':(typeof fmtPct==='function'?fmtPct(v,1):(v/100).toFixed(1)+' %');};
  var d=data.expected_return_net_delta_bps;
  var delta=d==null?'nicht gleichwertig':(typeof fmtSignedPct==='function'?fmtSignedPct(d,1):String(d/100));
  return '<div id="ab-net-row" style="margin-top:8px;font-size:12px;line-height:1.5">'
    +'<b>Erwartete Rendite nach Gebühren</b>: A '+sideFeeEsc(pct(a.expected_return_net_bps))+' · B '+sideFeeEsc(pct(b.expected_return_net_bps))+' · B − A '+sideFeeEsc(delta)
    +'<div style="color:var(--n6)">A: '+sideFeeEsc(a.fee_text||'')+' B: '+sideFeeEsc(b.fee_text||'')+' '+sideFeeEsc(eq.label||'')+'</div></div>';
}
var SIDE_FEE_AB_DATA=null;
if(typeof abRender==='function'){
  var _sideFeeAbOuter=abRender;
  abRender=function(data){SIDE_FEE_AB_DATA=data||null;_sideFeeAbOuter(data);};
}
if(typeof abRenderRiskMetrics==='function'){
  var _sideFeeAbRender=abRenderRiskMetrics;
  abRenderRiskMetrics=function(a,b,diff){
    _sideFeeAbRender(a,b,diff);
    var el=typeof document!=='undefined'&&document.getElementById('ab-risk-metrics');
    if(el&&SIDE_FEE_AB_DATA)el.innerHTML+=sideFeeAbNetHtml(SIDE_FEE_AB_DATA);
  };
}
// H-318a F-7: Legende und Kennzahlen nennen die Kostenbasis je Reihe
// (series_cost_basis der API), dazu der Gleichwertigkeitssatz direkt darüber.
var SIDE_FEE_BT_DATA=null;
function sideFeeSeriesLabel(label){
  var b=(SIDE_FEE_BT_DATA&&SIDE_FEE_BT_DATA.series_cost_basis)||null,t=String(label||''),m=/^(SOLL|Benchmark) \((.*)\)$/.exec(t);
  if(!b||!m)return t;
  var basis=m[1]==='SOLL'?b.soll:b.benchmark;
  return basis?m[1]+' ('+m[2]+', '+basis+')':t;
}
function sideFeeBtBasisHtml(data){
  var b=(data&&data.series_cost_basis)||null,eq=(data&&data.comparison_equivalence)||{};
  if(!b)return '';
  var line='SOLL '+b.soll+(data.benchmark?' · Benchmark '+b.benchmark:'');
  var lab=data.benchmark&&eq.label?'<div style="font-weight:600;color:'+(eq.equivalent?'var(--n6)':'var(--warn)')+'">'+sideFeeEsc(eq.label)+'</div>':'';
  return '<div style="color:var(--n6)">'+sideFeeEsc(line)+'</div>'+lab;
}
if(typeof btRenderLineChart==='function'){
  var _sideFeeBtLine=btRenderLineChart;
  btRenderLineChart=function(container,series,opts){
    var out=(series||[]).map(function(s){var c={};for(var k in s)c[k]=s[k];c.label=sideFeeSeriesLabel(s.label);return c;});
    return _sideFeeBtLine(container,out,opts);
  };
}
if(typeof btRender==='function'){
  var _sideFeeBtRender=btRender;
  btRender=function(data){
    SIDE_FEE_BT_DATA=data||null;
    _sideFeeBtRender(data);
    var t=typeof document!=='undefined'&&document.getElementById('bt-metrics-table');
    if(!t||!t.parentNode)return;
    var el=document.getElementById('bt-side-fee-basis');
    if(!el){el=document.createElement('div');el.id='bt-side-fee-basis';el.style.margin='4px 0';t.parentNode.insertBefore(el,t);}
    el.innerHTML=sideFeeBtBasisHtml(data);
    var ths=t.querySelectorAll?t.querySelectorAll('th'):[];
    for(var i=0;i<ths.length;i++){var n=ths[i].lastChild;if(n&&n.nodeType===3)n.nodeValue=sideFeeSeriesLabel(n.nodeValue);}
  };
}

function sideFeeInit(){sideFeeRenderFanNote();sideFeeRenderBacktestFields();}
if(typeof document!=='undefined'&&typeof document.addEventListener==='function'){
  if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',sideFeeInit);else sideFeeInit();
}
