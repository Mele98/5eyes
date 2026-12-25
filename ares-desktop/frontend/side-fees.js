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
// CSP (script-src 'self') und H-217: keine Inline-Handler und keine
// HTML-Einfuegestellen -- Elemente per createElement/textContent.
function sideFeeH(tag,p,kids){
  var el=document.createElement(tag);p=p||{};
  // feste Eigenschaften statt dynamischer Attributnamen (K-42-Waechter)
  if(p.id)el.id=p.id;if(p.cls)el.className=p.cls;if(p.style)el.style.cssText=p.style;if(p.text!=null)el.textContent=String(p.text);
  if(p.type)el.type=p.type;if(p.value!=null)el.value=String(p.value);if(p.min!=null)el.min=String(p.min);if(p.max!=null)el.max=String(p.max);
  if(p.step)el.step=p.step;if(p.title)el.title=p.title;if(p.colspan)el.colSpan=p.colspan;if(p.selected)el.selected=true;
  if(p.role)el.setAttribute('role',p.role);if(p.wp!=null)el.setAttribute('data-wp',String(p.wp));if(p.action)el.setAttribute('data-sf-action',p.action);
  if(p.onclick)el.addEventListener('click',p.onclick);
  (kids||[]).forEach(function(c){if(c==null||c==='')return;el.appendChild(typeof c==='string'?document.createTextNode(c):c);});
  return el;
}
function sideFeeFill(box,kids){box.textContent='';(kids||[]).forEach(function(c){if(c)box.appendChild(c);});}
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
  var ccy=sideFeeCcy();
  foot.textContent=String(foot.textContent||'').trim()+' '+sideFeeFanValueBasisNote(ccy);
}

// --- Depotcheck: Kostenvergleich und Eingabe je Depot -----------------------
// Auf den Rappen wie im PDF: die Differenz geht exakt auf.
function sideFeeCcy(){return typeof appCurrency==='function'?String(appCurrency()||''):'';}
function sideFeeAmount(r){return AresRounding.formatStoredAmount(Number(r)||0,sideFeeCcy(),2,{typography:'screen'});}
function sideFeeCostRows(cmp){
  var R='text-align:right';
  var row=function(label,side){
    side=side||{};
    var amount=side.annual_cost_rappen==null?'nicht erfasst':sideFeeAmount(side.annual_cost_rappen);
    return sideFeeH('tr',{},[sideFeeH('td',{text:label}),sideFeeH('td',{style:R,text:side.pct_text||'nicht erfasst'}),
      sideFeeH('td',{style:R,text:amount}),sideFeeH('td',{text:side.text||''})]);
  };
  var rows=[row('Heutiges Depot',cmp.ist),row('Ares-Strategie',cmp.soll)];
  if(cmp.difference_rappen!=null)rows.push(sideFeeH('tr',{},[sideFeeH('td',{colspan:2},[sideFeeH('b',{text:'Differenz heute − vorgeschlagen'})]),
    sideFeeH('td',{style:R},[sideFeeH('b',{text:sideFeeAmount(cmp.difference_rappen)})]),sideFeeH('td',{text:'nach Vermögensverwaltungsgebühr beider Seiten'})]));
  return rows;
}
function sideFeeRenderDepotCheck(data){
  if(typeof document==='undefined')return;
  var host=document.getElementById('dc-content');
  if(!host)return;
  var box=document.getElementById('dc-side-fees');
  if(!box){box=sideFeeH('div',{id:'dc-side-fees',style:'margin-top:12px;font-size:12px;line-height:1.5'});host.appendChild(box);}
  var cmp=data&&data.cost_comparison;
  if(!cmp){sideFeeFill(box,[]);return;}
  var th=function(t,a){return sideFeeH('th',{style:'text-align:'+a,text:t});};
  sideFeeFill(box,[
    sideFeeH('div',{style:'font-weight:600;margin-bottom:4px',text:'Laufende Vermögensverwaltungskosten heute und vorgeschlagen'}),
    sideFeeH('table',{style:'width:100%;border-collapse:collapse'},[
      sideFeeH('thead',{},[sideFeeH('tr',{},[th('Seite','left'),th('Satz p.a.','right'),th('Betrag p.a.','right'),th('Grundlage','left')])]),
      sideFeeH('tbody',{},sideFeeCostRows(cmp))]),
    sideFeeH('div',{style:'color:var(--n6);margin-top:4px',text:(cmp.label||'')+' '+(cmp.ter_note||'')}),
    sideFeeH('div',{style:'margin-top:4px'},[(cmp.status_text||'')+' ',
      sideFeeH('button',{cls:'btn btn-sm',type:'button',text:'Gebühr des heutigen Anbieters erfassen',onclick:function(){openProviderFeesEditor();}})]),
    sideFeeH('div',{id:'dc-side-fees-editor'})]);
}
if(typeof dcRender==='function'){
  var _sideFeeDcRender=dcRender;
  dcRender=function(data,stress){_sideFeeDcRender(data,stress);sideFeeRenderDepotCheck(data);};
}
function sideFeeDepotRow(d){
  var f=d.fee||{},inp='padding:3px 4px;font-size:12px;border:1px solid var(--b1);border-radius:4px';
  var sel=function(cls,opts,cur){return sideFeeH('select',{cls:cls,style:inp},opts.map(function(o){return sideFeeH('option',{value:o[0],selected:cur===o[0],text:o[1]});}));};
  var num=function(cls,min,max,w,v){return sideFeeH('input',{cls:cls,type:'number',min:min,max:max,step:'0.01',style:inp+';width:'+w,value:v});};
  var lab=function(t,c){return sideFeeH('label',{},[t+' ',c]);};
  return sideFeeH('div',{cls:'sf-depot',wp:d.wp_id,style:'margin-top:8px'},[
    sideFeeH('div',{style:'font-weight:600'},[String(d.label||''),d.age_note?sideFeeH('span',{style:'color:var(--warn)',text:' '+d.age_note}):null]),
    lab('Satz % p.a.',num('sf-rate','0',SIDE_FEE_MAX_PCT,'70px',sideFeeBpsToPct(f.annual_bps))),' ',
    lab('MWST',sel('sf-vat',[['plus_vat','zzgl.'],['incl_vat','inkl.'],['no_vat','keine']],f.vat_status)),' ',
    lab('MWST-Satz %',num('sf-vat-rate','0.01','30','60px',sideFeeBpsToPct(f.vat_rate_bps))),' ',
    lab('Herkunft',sel('sf-origin',[['client_statement','laut Kundenunterlagen'],['assumed_user_input','angenommen']],f.fee_origin)),' ',
    lab('Datum',sideFeeH('input',{cls:'sf-date',type:'date',style:inp,value:f.as_of||''})),' ',
    sideFeeH('button',{cls:'btn btn-sm',type:'button',action:'save',text:'Speichern'}),' ',
    sideFeeH('button',{cls:'btn btn-sm',type:'button',action:'remove',text:'Entfernen'}),
    d.fee_text?sideFeeH('div',{style:'color:var(--n6)',text:d.fee_text}):null]);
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
  sideFeeFill(box,[notice?sideFeeH('div',{role:'status',text:notice}):null,
    sideFeeH('div',{style:'color:var(--n6)',text:(data&&data.status_text||'')+' Konten und Liquidität tragen keine Vermögensverwaltungsgebühr.'})]
    .concat(depots.length?depots.map(sideFeeDepotRow):[sideFeeH('div',{text:'Kein aktives Wertschriftendepot im Beratungsvermögen erfasst.'})]));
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
  var inp='font-size:12px;padding:3px 5px';
  var num=function(id,min,max){return sideFeeH('input',{cls:'fi',id:id,type:'number',min:min,max:max,step:'0.01',style:inp+';width:60px'});};
  var div=sideFeeH('div',{style:'display:flex;gap:6px;flex-wrap:wrap;align-items:center;margin-top:4px;font-size:12px'},[
    sideFeeH('label',{},['MWST ',sideFeeH('select',{cls:'fi',id:'bt-bm-vat',style:inp},[
      sideFeeH('option',{value:'',text:'keine'}),sideFeeH('option',{value:'plus_vat',text:'zzgl.'}),sideFeeH('option',{value:'incl_vat',text:'inkl.'})])]),
    sideFeeH('label',{},['MWST-Satz % ',num('bt-bm-vat-rate','0.01','30')]),
    sideFeeH('label',{title:'Die Renditereihen sind Kurse von Indexfonds; deren Fondskosten sind bereits enthalten. Nur zusätzliche Annahme, wird nicht abgezogen.'},
      ['Zusätzliche Produktkosten (TER) % ',num('bt-bm-ter','0',SIDE_FEE_MAX_PCT)]),
    sideFeeH('span',{style:'color:var(--n6)',text:'offengelegt, nicht abgezogen'}),
    sideFeeH('button',{cls:'btn btn-sm',type:'button',text:'Für dieses Mandat speichern',onclick:function(){sideFeeSaveBenchmark();}})]);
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
function sideFeeAbNetEl(data){
  var a=(data&&data.policy_a)||{},b=(data&&data.policy_b)||{},eq=(data&&data.fee_equivalence)||{};
  if(a.expected_return_net_bps==null&&b.expected_return_net_bps==null)return null;
  var pct=function(v){return v==null?'nicht berechenbar':fmtPct(v,1);};
  var d=data.expected_return_net_delta_bps;
  var delta=d==null?'nicht gleichwertig':fmtSignedPct(d,1);
  return sideFeeH('div',{id:'ab-net-row',style:'margin-top:8px;font-size:12px;line-height:1.5'},[
    sideFeeH('b',{text:'Erwartete Rendite nach Gebühren'}),': A '+pct(a.expected_return_net_bps)+' · B '+pct(b.expected_return_net_bps)+' · B − A '+delta,
    sideFeeH('div',{style:'color:var(--n6)',text:'A: '+(a.fee_text||'')+' B: '+(b.fee_text||'')+' '+(eq.label||'')})]);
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
    var row=el&&SIDE_FEE_AB_DATA?sideFeeAbNetEl(SIDE_FEE_AB_DATA):null;
    if(row)el.appendChild(row);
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
function sideFeeBtBasisEls(data){
  var b=(data&&data.series_cost_basis)||null,eq=(data&&data.comparison_equivalence)||{};
  if(!b)return [];
  var line='SOLL '+b.soll+(data.benchmark?' · Benchmark '+b.benchmark:'');
  return [sideFeeH('div',{style:'color:var(--n6)',text:line}),
    data.benchmark&&eq.label?sideFeeH('div',{style:'font-weight:600;color:'+(eq.equivalent?'var(--n6)':'var(--warn)'),text:eq.label}):null];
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
    sideFeeFill(el,sideFeeBtBasisEls(data));
    var ths=t.querySelectorAll?t.querySelectorAll('th'):[];
    for(var i=0;i<ths.length;i++){var n=ths[i].lastChild;if(n&&n.nodeType===3)n.nodeValue=sideFeeSeriesLabel(n.nodeValue);}
  };
}

function sideFeeInit(){sideFeeRenderFanNote();sideFeeRenderBacktestFields();}
if(typeof document!=='undefined'&&typeof document.addEventListener==='function'){
  if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',sideFeeInit);else sideFeeInit();
}
