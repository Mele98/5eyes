/* Ares -- IST-Vermoegensentwicklung: Verzehr und Nachladen (eigenes Modul).
 *
 * A1216-01 (CIO-Entscheid 02.01.2027, alle Kanaele): nie ein negatives
 * Vermoegen und nie ein still auf 0/Sockel gekappter Wert. Die Rechnung steht
 * in buildBaselineProjectionFromComponentSeries (ares-main-12.js) und folgt der
 * Engine (services/portfolio_engine_mc_simulation.py, DECUM-DEFICIT-001): die
 * ungedeckten Ausgaben werden als Finanzierungsluecke mitgefuehrt
 * (fundingGapCumulativeRappen) und vom Wert abgezogen. Hier nur die
 * Darstellung: «aufgebraucht bis Ende JJJJ» plus Luecke jaehrlich und
 * kumuliert. Texte ausschliesslich aus den Server-Vorlagen
 * (cashflow-projection ``depletion_terms`` = core/depletion_display.py
 * ``ist_depletion_terms``, Kachel = ``DEPLETED_GAP_TEMPLATE`` wie
 * ``depleted_gap_text``); Betraege im Hausformat (formatRappen = Policy
 * ares-rounding/1 wie format_chf_rappen). Ohne Vorlagen fail-closed «—».
 *
 * C-H378-01 / A1216-05: eine laengere Cashflow-Reihe nachladen (Schluessel mit
 * Mandat, nach einem Fehler hoechstens ein weiterer Versuch, keine Schleife),
 * danach die Horizontbeschriftung zur Kurve nachfuehren.
 */
var cfCoverageAsked={},CF_COVERAGE_MAX_TRIES=2;
function requestCashflowProjectionYears(years){
  var cid=currentClientId,n=Number(years),was=currentCashflowProjection;
  var mid=was&&'_mid'in was?was._mid:currentMandateId;
  if(!cid||!was||!Number.isInteger(n)||n<1||n>60)return;
  var key=[cid,mid||'',n,cashflowIndexationOn].join('|');
  var st=cfCoverageAsked[key]||(cfCoverageAsked[key]={tries:0,busy:false,done:false});
  if(st.busy||st.done||st.tries>=CF_COVERAGE_MAX_TRIES)return;
  st.busy=true;st.tries++;
  var q=[activeMandateParam(mid),'horizon_years='+n,cashflowIndexationOn?'':'indexation=false'].filter(Boolean).join('&');
  API.get('/clients/'+cid+'/cashflow-projection?'+q).then(function(p){
    st.busy=false;st.done=true;
    if(cid===currentClientId&&currentCashflowProjection===was&&p&&Array.isArray(p.years)&&p.years.length>=n){
      currentCashflowProjection=clientScopedProjection(p,cid);
      if(typeof updateHorizonEffectiveLabel==='function')updateHorizonEffectiveLabel();
      refreshBaselineChartFromClientData();renderIstProjectionChart();
    }
  }).catch(function(){st.busy=false;});
}

function istDepletionTerms(){
  var cp=typeof activeClientCashflowProjection==='function'?activeClientCashflowProjection():null;
  var t=cp&&cp.depletion_terms;
  return t&&typeof t==='object'&&t.gap_cumulative?t:null;
}
function istDepletionFill(template,year,amount){
  return String(template||'').split('{year}').join(String(year)).split('{amount}').join(amount==null?'':String(amount));
}
// Spalte c wie die Achse (core/depletion_display.depletion_axis_year):
// Spalte 0 = Stichtag im Startjahr, Spalte c >= 1 = Stand Ende label[c] - 1.
function istDepletionAxisYear(labels,c){
  var y=parseInt(String(labels&&labels[c]!=null?labels[c]:''),10);
  return isFinite(y)?(c?y-1:y):null;
}
function istDepletionView(projection){
  var p=projection||{};
  var cum=Array.isArray(p.fundingGapCumulativeRappen)?p.fundingGapCumulativeRappen:[];
  var first=-1;
  for(var i=0;i<cum.length;i++){if(Number(cum[i])>0){first=i;break;}}
  if(first<0)return null;
  var t=istDepletionTerms(),last=cum.length-1,labels=p.labels||[],series=p.seriesRappen||[];
  var annual=cum.map(function(v,c){return c?Math.max(0,Number(v||0)-Number(cum[c-1]||0)):0;});
  var amount=function(r){return formatRappen(Number(r||0),p.currency);};
  var year=istDepletionAxisYear(labels,first),endYear=istDepletionAxisYear(labels,last);
  // Bleibt ohne Abzug der Luecke ein Wert (Immobilie, Vorsorge), ist nur das Finanzvermoegen aufgebraucht.
  var remaining=Number(series[last]||0)+Number(cum[last]||0);
  var v={index:first,year:year,endYear:endYear,annualRappen:annual,cumulativeRappen:Number(cum[last]||0),terms:t,
    phrase:'',cumulativeText:'',firstYearText:'',noteText:'',tileText:''};
  if(!t)return v;
  v.phrase=Number(p.depletionIndex)>=0
    ? istDepletionFill(remaining>0?t.financial_depleted:t.depleted,year)
    : istDepletionFill(t.gap_from,year);
  v.cumulativeText=istDepletionFill(t.gap_cumulative,endYear,amount(cum[last]));
  v.firstYearText=istDepletionFill(t.gap_year,year,amount(annual[first]));
  v.noteText=v.phrase+'. '+t.gap_note+' '+v.firstYearText+'; '+v.cumulativeText+'.';
  // Kachel: depleted_gap_text(Jahr des Verzehrs, kumulierte Luecke); {gap} ganze Franken ohne Einheit.
  var chf=!p.currency||String(p.currency).toUpperCase()==='CHF';
  v.tileText=Number(p.depletionIndex)>=0
    ? (chf&&t.depleted_gap?istDepletionFill(t.depleted_gap,year).split('{gap}').join(amount(cum[last]).replace(/^CHF\s+/,'')):'')
    : v.phrase+' · '+v.cumulativeText;
  return v;
}
// Tooltip je Jahr mit Luecke (Chart.js afterLabel): Satz am ersten Jahr, Luecke jaehrlich und kumuliert.
function istDepletionTooltipLines(dataset,index){
  var p=dataset&&dataset.__ist,cum=p&&p.fundingGapCumulativeRappen;
  if(!Array.isArray(cum)||!(Number(cum[index])>0))return undefined;
  var v=istDepletionView(p);
  if(!v||!v.terms)return undefined;
  var y=istDepletionAxisYear(p.labels,index);
  var amount=function(r){return formatRappen(Number(r||0),p.currency);};
  var lines=index===v.index?[v.phrase]:[];
  lines.push(istDepletionFill(v.terms.gap_year,y,amount(v.annualRappen[index])));
  lines.push(istDepletionFill(v.terms.gap_cumulative,y,amount(cum[index])));
  return lines;
}
function istDepletionLine(anchor,id){
  if(!anchor||!anchor.parentNode||typeof document==='undefined')return null;
  var el=document.getElementById(id);
  if(el&&el.parentNode)return el;
  if(typeof document.createElement!=='function')return null;
  el=document.createElement('div');
  el.id=id;
  el.style.cssText='font-size:12px;line-height:1.4;color:var(--neg);margin-top:2px';
  anchor.parentNode.insertBefore(el,anchor.nextSibling);
  return el;
}
// Wert nach Abzug der Luecke bleibt stehen, wenn >= 0 (Zeile darunter: Verzehr und Luecke);
// sonst ersetzt der Verzehrtext den Wert (nie ein negatives Vermoegen). Ohne Vorlage «—».
function istDepletionTile(tile,lineId,p,v){
  var line=istDepletionLine(tile,lineId),text=v?v.tileText:'',below=!!text&&!(Number(p.projectedRappen)<0);
  if(line){line.textContent=below?text:'';line.style.display=below?'':'none';}
  if(v&&tile&&(!text||Number(p.projectedRappen)<0))tile.textContent=text||'—';
}
// Kachel «Ist Terminal» und Hinweis der Vermoegensentwicklung (Cashflow-Schritt).
function renderIstDepletionSummary(projection){
  var p=projection||{};
  var v=p.unavailable||p.unavailableReason?null:istDepletionView(p);
  istDepletionTile(document.getElementById('ub-ist-terminal'),'ub-ist-gap',p,v);
  // Eigener Absatz unter dem Hinweis (gegliedert, keine Textwand).
  var line=istDepletionLine(document.getElementById('ub-projection-note'),'ub-projection-depletion'),text=v?v.noteText:'';
  if(line){line.textContent=text;line.style.display=text?'':'none';line.style.margin='-4px 0 10px';}
  return v;
}
// IST-Seite des SOLL/IST-Vergleichs (Asset Allokation): dieselbe Regel.
function renderIstDepletionComparison(projection){
  var p=projection||{},v=istDepletionView(p);
  istDepletionTile(document.getElementById('aa-proj-current-wealth'),'aa-proj-current-gap',p,v);
  return v;
}
