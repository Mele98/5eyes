// H9 (Owner-UX 2026-11-08) / H-292 (Owner 2026-12-21): Vermoegensentwicklung
// "heute" (Cashflow-Schritt, Grafik #ch-ist) zeigt NUR die IST-Situation:
// wie sich das Gesamtvermoegen ohne Optimierung entwickelt (Ausgangslage).
// Methodik (Kundenreise Stammdaten -> Cashflows & Ziele -> Risikoprofil ->
// Asset Allokation -> Portfolio): die SOLL-Situation wird erst in der Asset
// Allokation hergeleitet und dort verglichen -- im Cashflow-Schritt also keine
// SOLL-/verbesserte Kurve, keine SOLL-Legende und keine SOLL-Kennzahl, auch
// nicht mit gueltiger Strategie (H9 zeigte sie dann noch; vom Owner verworfen).
// Die Strategie-Gueltigkeit (H9 N-892-01: Server bestaetigt die Soll-Allokation
// beim Oeffnen der Seite und beim Zurueckkehren ins Fenster) bleibt fuer die
// Projektionen der Asset Allokation erhalten. Ausgelagerter Monolith-Teil
// (Bundle, Budget, Verbots-Guards); nutzt die globalen Helfer des Monolithen,
// die erst beim Aufruf aufgeloest werden.
var istServerCheck={mid:null,pending:false,invalidId:null,seq:0};
function istProjectionActiveMandate(){
  return (typeof getActiveMandateId==='function')?String(getActiveMandateId()||''):'';
}
function istProjectionAllocationIdentity(a){
  var ta=a&&(a.target_allocation||a);
  if(!ta)return '';
  return String(ta.id||ta.target_allocation_id||'')+'|'+String(ta.set_at||ta.created_at||'');
}
function istProjectionStrategyValid(){
  var s=(typeof strategyState!=='undefined')?strategyState:null;
  var a=s&&s.allocation;
  if(!a||!Array.isArray(a.buckets)||!a.buckets.length)return false;
  var sim=a.simulation;
  if(!sim||!Array.isArray(sim.target_mix_series_rappen)||!sim.target_mix_series_rappen.length)return false;
  if(!s.risk)return false;
  if(s.dirty&&s.staleNotice)return false;
  if(istServerCheck.mid&&istServerCheck.mid===istProjectionActiveMandate()){
    if(istServerCheck.pending)return false;
    if(istServerCheck.invalidId!==null&&istServerCheck.invalidId===istProjectionAllocationIdentity(a))return false;
  }
  return true;
}
function istProjectionHasOverlay(){
  var c=(typeof charts!=='undefined'&&charts)?charts.ist:null;
  return !!(c&&c.data&&Array.isArray(c.data.datasets)&&c.data.datasets.length>1);
}
// Projektionslabels markieren den Stand zu Jahresbeginn; der letzte Punkt ist
// der Stand nach dem letzten inklusiven Jahr (valid_until inklusiv). Angezeigt
// wird deshalb "Ende JJJJ" mit dem letzten inklusiven Jahr ("Ende 2060" wie
// "= bis 2060" der Horizont-Anzeige). H9 Nachtrag 2: EINE Hilfsfunktion fuer
// Vermoegensentwicklung UND Asset-Allocation-Seite.
function projectionEndOfYearText(label){
  var year=parseInt(String(label==null?'':label),10);
  return isFinite(year)?'Ende '+String(year-1):String(label==null?'':label);
}
// H9 Nachtrag N-892-04: die IST-Linie folgt immer dem IST-Horizont
// (Lebensende bzw. letzter Cashflow, Berater-Override vorrangig).
// H-292: nur die IST-Linie; eine SOLL-/verbesserte Linie gibt es hier nicht.
function renderIstProjectionChart(){
  var c=(typeof charts!=='undefined'&&charts)?charts.ist:null;
  if(!c||!c.data)return;
  if(typeof ensureIstProjectionBasis==='function')ensureIstProjectionBasis(); // H9 Nachtrag 2
  var total=buildCurrentWealthProjection('total',null,null);
  if(total.unavailable){
    if(typeof renderIstProjectionUnavailable==='function')renderIstProjectionUnavailable();
    return;
  }
  var labels=total.labels||[];
  var totalSeries=total.seriesK||[];
  c.data.labels=labels;
  if(!Array.isArray(c.data.datasets)||!c.data.datasets.length){
    c.data.datasets=[{borderColor:'rgba(146,64,14,0.75)',backgroundColor:'rgba(146,64,14,0.08)',borderWidth:2,pointRadius:0,fill:false}];
  }
  c.data.datasets=c.data.datasets.slice(0,1);
  var ds=c.data.datasets[0];
  ds.label='Ist-Situation (Gesamtvermögen)';
  ds.data=totalSeries;
  ds.aresCurrency=total.currency;  // G7 N4 (RC-CH-1 Teil 2b): Tooltip-Waehrung je Reihe
  ds.tension=0;
  ds.stepped=false;
  if(c.options&&c.options.plugins&&c.options.plugins.legend)c.options.plugins.legend.display=false;
  applyDepletionMarkerToDataset(ds,total);
  syncIstProjectionAxisScale();
  refreshIstGoalMarkers();
  c.update();
}
function renderIstWithoutStrategy(){
  clearProjectionTaxDisclosures(); // A-9: kein Steuerhinweis ohne gueltige Strategie
  var c=(typeof charts!=='undefined'&&charts)?charts.ist:null;
  var labels=(c&&c.data&&Array.isArray(c.data.labels))?c.data.labels:[];
  var projection=buildCurrentWealthProjection('total',labels.length?labels.length-1:null,labels.length?labels:null);
  renderCurrentWealthOnlyProjectionSummary(projection);
}
// Nach jedem Wechsel des Strategie-Status (syncStrategyStaleView, Hydration,
// Server-Pruefung): die Grafik bleibt IST-only (H-292; eine allenfalls noch
// vorhandene zweite Reihe wird entfernt) und die Kennzahlen sind IMMER die der
// IST-Situation (C-892-01/N-892-05: auch ohne bzw. mit neu aufgebauter Grafik).
function syncIstProjectionStrategyGate(){
  var c=(typeof charts!=='undefined'&&charts)?charts.ist:null;
  if(istProjectionHasOverlay()){
    c.data.datasets=c.data.datasets.slice(0,1);
    if(c.options&&c.options.plugins&&c.options.plugins.legend)c.options.plugins.legend.display=false;
    c.update();
  }
  renderIstWithoutStrategy();
}
// H9 Nachtrag N-892-01: Server-Wahrheit statt nur Sitzungs-dirty. Aenderungen
// ueber einen anderen Kanal (zweiter Berater, anderer Tab, API) machen die
// Soll-Allokation serverseitig ungueltig (Payload 409/404) oder ersetzen sie.
// Waehrend der Pruefung fail-closed (nur IST); 404/409 -> Strategie als
// veraltet markieren; andere Strategie am Server -> diese uebernehmen.
async function recheckIstProjectionWithServer(){
  var s=(typeof strategyState!=='undefined')?strategyState:null;
  var mid=istProjectionActiveMandate();
  if(!mid||(typeof isDemoMandateId==='function'&&isDemoMandateId(mid))||!s||!s.allocation)return null;
  var seq=++istServerCheck.seq;
  istServerCheck.mid=mid;
  istServerCheck.pending=true;
  istServerCheck.invalidId=null;
  syncIstProjectionStrategyGate();
  var payload=null,status=0;
  try{payload=await API.get('/mandates/'+mid+'/target-allocation/current/payload');}
  catch(e){status=Number(e&&e.status||0)||-1;}
  if(seq!==istServerCheck.seq||istProjectionActiveMandate()!==mid)return null;
  istServerCheck.pending=false;
  var current=strategyState&&strategyState.allocation;
  if(payload&&istProjectionAllocationIdentity(payload)===istProjectionAllocationIdentity(current)){
    syncIstProjectionStrategyGate();
    return 'ok';
  }
  if(payload){
    istServerCheck.invalidId=istProjectionAllocationIdentity(current);
    syncIstProjectionStrategyGate();
    if(typeof loadCurrentAllocationResult==='function'){
      try{await loadCurrentAllocationResult(mid);}catch(e2){}
      if(seq===istServerCheck.seq&&istProjectionActiveMandate()===mid)syncIstProjectionStrategyGate();
    }
    return 'replaced';
  }
  istServerCheck.invalidId=istProjectionAllocationIdentity(current);
  if((status===404||status===409)&&typeof markStrategyDirty==='function'){
    markStrategyDirty('Eingaben wurden ausserhalb dieser Ansicht geändert — bitte «Anlagestrategie berechnen» klicken.',false);
  }
  syncIstProjectionStrategyGate();
  return 'invalid';
}
function istProjectionRecheckIfVisible(){
  try{
    if(typeof activePageKey==='function'&&activePageKey()==='cf')recheckIstProjectionWithServer();
  }catch(e){}
}
if(typeof window!=='undefined'&&window&&typeof window.addEventListener==='function'){
  window.addEventListener('focus',istProjectionRecheckIfVisible);
}
// H9 Nachtrag 2: Kennzahlen/Hinweis der Vermoegensentwicklung (aus dem Monolithen
// verschoben, damit IST-Darstellung und Beschriftung an einer Stelle liegen).
function renderCurrentWealthOnlyProjectionSummary(projection){
  var safeProjection=projection||buildCurrentWealthProjection('total');
  var horizonLabel=(safeProjection.labels&&safeProjection.labels.length)?projectionEndOfYearText(safeProjection.labels[safeProjection.labels.length-1]):'';
  var unavailableReason=safeProjection.unavailableReason||(safeProjection.unavailable?istProjectionBasisUnavailableReason():'');
  setText('ub-ist-terminal',unavailableReason?'—':formatCompactCHF(Number(safeProjection.projectedRappen||0)/100,safeProjection.currency));
  setText('ub-cagr-ist',unavailableReason?'—':fmtPct((Number(safeProjection.expectedReturnBps||safeProjection.cagrBps||0)),1));
  var note=document.getElementById('ub-projection-note');
  if(note){
    note.style.color='var(--n6)';
    note.style.background='var(--bg)';
    note.style.borderColor='rgba(90,104,120,0.12)';
    note.textContent=unavailableReason?unavailableReason:(horizonLabel?'Bis '+horizonLabel+' zeigt':'Sobald Vermögen oder Cashflows erfasst sind, zeigt')+' diese Seite die Ist-Situation des Gesamtvermögens aus heutigem Mix und künftigen Netto-Cashflows, ohne Optimierung. Die Anlagestrategie wird erst in der Asset Allokation hergeleitet und dort mit dieser Ausgangslage verglichen.';
  }
  // G7 N-894-11: toter Projektions-KPI-Zweig (Uebersichtskachel) entfernt.
}
// A-8: Der SOLL-Hauptpfad des Servers (simulation.target_mix_series_rappen) traegt
// seit A-8 die Abfluesse aller Ausgabenziele (wie der Faecher der Pfadsimulation).
// Die IST-Vergleichslinie zieht deshalb dieselben Zielabfluesse je Kalenderjahr ab
// (simulation.goal_outflow_series_rappen[t] = Jahr start_year+t) -- sonst waere die
// Differenz SOLL - IST um die Ziele verfaelscht. Aus dem Monolithen hierher verlegt.
function istBaselineWithGoalOutflows(result,componentSeries,labels){
  var sim=simulationPayload(result);
  var out=sim&&Array.isArray(sim.goal_outflow_series_rappen)?sim.goal_outflow_series_rappen:[];
  var start=Number(sim&&sim.start_year||0);
  if(!out.length)return componentSeries;
  return componentSeries.map(function(item,idx){
    var year=labels&&labels[idx]!=null?Number(labels[idx]):start+idx;
    var outflow=Number(out[year-start]||0);
    if(!(outflow>0)||!item)return item;
    return {
      recurringNetRappen:Number(item.recurringNetRappen||0),
      capitalNetRappen:Number(item.capitalNetRappen||0)-outflow,
      netCashflowRappen:Number(item.netCashflowRappen||0)-outflow
    };
  });
}
function buildCurrentBaselineProjection(result,preferredYears,preferredLabels){
  var years=projectionHorizonYears(result,preferredYears);
  var labels=projectionYearLabels(result,years,preferredLabels);
  var componentSeries=istBaselineWithGoalOutflows(result,resultCashflowProjectionComponentSeries(result,years,labels),labels);
  var expectedReturnBps=currentMixExpectedReturnBps(result);
  var projection=buildBaselineProjectionFromComponentSeries(
    Number(result&&result.advisory_wealth_rappen||0),
    componentSeries,
    expectedReturnBps,
    labels
  );
  projection.recurringNetCashflowRappen=currentRecurringNetCashflowRappen(result);
  projection.capitalNetCashflowRappen=currentCapitalNetCashflowRappen(result);
  projection.annualNetCashflowRappen=currentAnnualNetCashflowRappen(result);
  projection.netCashflowSeriesRappen=componentSeries.map(function(item){return Number(item&&item.netCashflowRappen||0);});
  projection.cashflowComponentSeries=componentSeries.slice();
  projection.expectedReturnBps=expectedReturnBps;
  // G7 N4: Start = Allokations-Beratungsvermoegen (Artefakt-Waehrung); Cashflows aus dem
  // Engine-Ergebnis, sonst aus der Cashflow-Summary (deren Waehrung) -> nur bei Gleichheit eindeutig.
  projection.currency=(result&&result.recurring_net_cashflow_rappen!=null)||!(projection.recurringNetCashflowRappen||projection.capitalNetCashflowRappen)
    ? appCurrency() : sameCcy(appCurrency(),cashflowSummaryCurrency());
  return projection;
}
// A-9 (H-283): Steuerbasis der Pfadsimulation sichtbar machen. Erfolgsquoten,
// Deckungsgrad, Faecher und Verzehr verstehen sich bei einem Mandat mit Steuersitz
// nach der modellierten Vermoegenssteuer (A-4); der Text kommt unveraendert vom
// Server (monte_carlo.model_basis.tax_disclosure) und steht beim Faecher und bei
// der Zielerreichung. Ohne Steuervertrag bleibt die Anzeige leer und unsichtbar.
function projectionTaxDisclosureText(result){
  var basis=result&&result.monte_carlo&&result.monte_carlo.model_basis;
  return basis&&typeof basis.tax_disclosure==='string'?basis.tax_disclosure.trim():'';
}
function renderProjectionTaxDisclosure(anchorId,result){
  var anchor=document.getElementById(anchorId);
  if(!anchor||!anchor.parentNode)return null;
  var id=anchorId+'-tax-disclosure';
  var el=document.getElementById(id);
  var text=projectionTaxDisclosureText(result);
  if(!el){
    if(!text)return null;
    el=document.createElement('div');
    el.id=id;
    el.className='projection-tax-disclosure';
    el.setAttribute('role','note');
    el.style.cssText='font-size:12px;line-height:1.5;color:var(--n6);margin:6px 0';
    anchor.parentNode.insertBefore(el,anchor.nextSibling);
  }
  el.textContent=text?('Steuerbasis: '+text):'';
  el.style.display=text?'':'none';
  return el;
}
function clearProjectionTaxDisclosures(){
  if(typeof document==='undefined'||!document.querySelectorAll)return;
  document.querySelectorAll('.projection-tax-disclosure').forEach(function(el){
    el.textContent='';
    el.style.display='none';
  });
}
