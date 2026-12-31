// GOAL-ANALYSIS-INTEGRITY-001 / SHADOW-ANALYSIS-INTEGRITY-001: ruhiger
// Berater-Hinweis, wenn die gespeicherte Zielanalyse oder der Shadow-Container
// der aktuellen Strategie ihren Integritaetsnachweis verletzen
// (GET /mandates/{id}/target-allocation/current/analysis-integrity). Reiner
// Hinweis: die Kanaele zeigen die Analyse dann ohnehin nicht; er sagt nur warum.
// Ausgelagert neben den Monolithen (Monolith-Budget, Toleranz 0), zusammen mit
// renderGoalAchievementSollIst (unveraendert verschoben). Klassisches Skript;
// die Monolith-Helfer (API, escapeHtml, getActiveMandateId, isDemoMandateId,
// fmtProbPct, fmtLocaleCH, GOAL_SUCCESS_PROBABILITY_TOOLTIP, goalAmpelLegendHtml)
// werden erst beim Aufruf aufgeloest.
var GOAL_ANALYSIS_INTEGRITY_BOX_ID='aa-goal-integrity';

// H-365: EINE Regel fuer jede sichtbare Wahrscheinlichkeit/jeden Anteil -- aus bps
// (exakt, Halbstelle treu) bzw. aus der Wahrscheinlichkeit 0..1 ueber probabilityBps;
// nie p*100 im Float und nie eine gerundete Ganzzahl als Anzeige.
function fmtProbBps(bps){
  if(bps===null||bps===undefined||bps===''||!isFinite(Number(bps)))return '—';
  return AresRounding.formatBpsAsProbability(Number(bps),{typography:'screen'});
}
function fmtProb(probability){
  if(probability===null||probability===undefined||probability===''||!isFinite(Number(probability)))return '—';
  return fmtProbBps(AresRounding.probabilityBps(probability));
}
// H-365 A2/N-c2: MC-Wahrscheinlichkeit (Verzehr, Downside, Verlust) aus den bps des
// Laufs; Altbestand ohne bps: das ganzzahlige Feld.
function fmtMcProb(mc,key){
  if(!mc)return 'n/a';
  var bps=mc[key+'_bps'],pct=mc[key+'_pct'];
  if(bps!==null&&bps!==undefined&&bps!==''&&isFinite(Number(bps)))return fmtProbBps(bps);
  if(pct===null||pct===undefined||pct===''||!isFinite(Number(pct)))return 'n/a';
  return fmtProbPct(Number(pct));
}
// H-365 A1: sichtbare Erfolgs-Wkt. eines Ziels -- dieselben bps wie die SOLL/IST-Tabelle
// (Optimierer: probabilityBps(success_probability); Simulation: path_success_rate_bps).
// goalSuccessPct bleibt die ganzzahlige Ampel-/Balken-/Sortiergroesse, nie die Anzeige.
function goalSuccessBps(item){
  if(!item||goalSuccessPct(item)===null)return null;
  var p=item.success_probability;
  if(p!==null&&p!==undefined&&p!==''&&isFinite(Number(p)))return AresRounding.probabilityBps(p);
  if(item.path_success_rate_bps!=null&&isFinite(Number(item.path_success_rate_bps)))return Number(item.path_success_rate_bps);
  return goalSuccessPct(item)*100;
}
function fmtGoalSuccess(item){
  var bps=goalSuccessBps(item);
  return bps===null?'\u2014':fmtProbBps(bps);
}
// H-365 N-c1: gewichtete Erfolgs-Wkt. in bps exakt als Bruch (BigInt) -- Spiegel von
// services/goal_success_status.weighted_success_probability_bps ([p 0..1, Gewicht]).
function goalWeightedSuccessBps(pairs){
  var R=AresRounding,Z=BigInt(0),num=Z,den=BigInt(1),tn=Z,td=BigInt(1);
  (pairs||[]).forEach(function(pw){
    var p=R.exactRatio(pw[0]),w=R.exactRatio(pw[1]);
    if(!p||!w)return;
    if(p.num<Z)p.num=Z;
    if(p.num>p.den)p.num=p.den;
    num=num*p.den*w.den+p.num*w.num*den;den=den*p.den*w.den;
    tn=tn*w.den+w.num*td;td=td*w.den;
  });
  return tn>Z?R.ratioProbabilityBps(num*td,den*tn):null;
}

// H-291 §4 (Codex): "Eine Prognose ohne Gebuehren darf nicht als Nettoergebnis
// erscheinen." Simulation, Endwerte und Erfolgswahrscheinlichkeit rechnen ohne
// Mandatsgebuehren und ohne Produktkosten (TER); die erwartete
// Rendite p.a. ist vor TER (keine Produktauswahl gebunden) und vor Gebuehren. Reiner Hinweis, keine
// Rechenaenderung. Wortlaut wie core/fee_agreement.py (Test haelt beide gleich).
// Hier statt im Monolithen (Budget Toleranz 0); Hinweise per textContent neben
// bestehende Anker, keine neue HTML-Senke.
var FORECAST_FEE_SCOPE_NOTE='Kosten in der Prognose: Mandatsgebühren und Produktkosten (TER) sind in Simulation, Endwerten und Erfolgswahrscheinlichkeit nicht abgezogen. Die Werte sind kein Ergebnis nach Abzug aller Kosten.';
var FEE_SCOPE_NOTE='Mandatsgebühren sind nicht abgezogen; die Werte sind kein Ergebnis nach Abzug aller Kosten.';
// R-00c: Stress-Szenarien rechnen brutto (Wortlaut wie core/fee_agreement.STRESS_FEE_SCOPE_NOTE).
var STRESS_FEE_SCOPE_NOTE='Stress-Szenarien vor Gebühren: Mandatsgebühren und Produktkosten (TER) sind nicht abgezogen.';
// [Anker-ID, Ebenen bis zum Block, Hinweis-ID, Text]
var FORECAST_FEE_SCOPE_PLACEMENTS=[
  ['aa-proj-median',3,'aa-fee-scope-projection',FORECAST_FEE_SCOPE_NOTE], // td > tr > tbody > table
  ['ub-cagr-ist',2,'ub-fee-scope',FEE_SCOPE_NOTE], // div > Kachel > Kachelraster "Ø Rendite Mix" (Cashflow, IST)
  ['opt-stress-table',0,'opt-stress-fee-scope',STRESS_FEE_SCOPE_NOTE], // Optimizer-Stresstests (historisch)
  ['dc-stress-replays',0,'dc-stress-fee-scope',STRESS_FEE_SCOPE_NOTE] // Stress-Replay der SOLL-Allokation
];

function _feeScopeNoteAfter(anchorId,levelsUp,noteId,text){
  var node=document.getElementById(anchorId);
  for(var i=0;i<levelsUp&&node;i++)node=node.parentNode;
  if(!node||!node.parentNode||typeof document.createElement!=='function')return null;
  var note=document.getElementById(noteId);
  if(!note){
    note=document.createElement('div');
    note.id=noteId;
    note.setAttribute('data-fee-scope','1');
    note.style.margin='6px 0 0';
    note.style.fontSize='12px';
    note.style.color='var(--n5)';
    node.parentNode.insertBefore(note,node.nextSibling||null);
  }
  note.textContent=text;
  return note;
}

// H-317: Datengrundlage der Stress-Szenarien (Server-Text source_note, derselbe wie in
// Backtest, Depotcheck und PDF) unter der Optimierer-Stresstabelle; per textContent.
function aresStressSourceNote(stressEvals){
  var keys=stressEvals&&typeof stressEvals==='object'?Object.keys(stressEvals):[];
  var text='';
  keys.forEach(function(k){var e=stressEvals[k]||{};if(!text&&typeof e.source_note==='string'){text=e.source_note;}});
  var note=_feeScopeNoteAfter('opt-stress-table',0,'opt-stress-source-note',text);
  if(note){note.style.display=text?'':'none';}
  return note;
}

// R-00c (H-307 Q2): Kostenbasis der Simulation vom Server (monte_carlo.cost_basis.note,
// derselbe Text wie Bericht und PDF): netto nach Mandatsgebuehren oder sichtbar
// "vor Mandatsgebuehren (...)". Ohne Basis (Altpayload) der Brutto-Hinweis oben.
function forecastFeeScopeNote(result){
  var basis=result&&result.monte_carlo&&result.monte_carlo.cost_basis;
  return (basis&&typeof basis.note==='string'&&basis.note)?basis.note:FORECAST_FEE_SCOPE_NOTE;
}

// H-318b A2/A4 (H-326): Differenz zweier Quoten in Prozentpunkten aus EINER Quelle
// (AresRounding = PDF/React). Mit `base`: Differenz der ANGEZEIGTEN Werte v - base
// (half-up je Zelle), damit die Zeile aufgeht; ohne `base`: v ist schon die Differenz.
function fmtPp(v,d,base){
  if(v===null||v===undefined||v==='')return '\u2014';
  var o={typography:'screen'},n=(d==null)?1:d;
  return base==null?AresRounding.formatPpBps(v,n,o):AresRounding.formatPpDifferenceBps(v,base,n,o);
}

// R-00c: TER-Zeile des A/B-Vergleichs. Ohne gebundene Produktauswahl liefert der
// Server expected_ter_bps = null (nie 0 als Ersatz): «nicht gebunden» statt Zahl;
// sonst der echte Wert. Rueckgabe [A, B, Delta-Text, Delta-bps]. Gleiche Regel
// wie PDF (pdf/documents/advisory_report._ab_metrics_table) und Reporting-App.
var TER_NOT_BOUND_LABEL='nicht gebunden';
function abTerCells(a,b,diff){
  var na=(a&&a.expected_ter_bps==null)||(b&&b.expected_ter_bps==null)||!a||!b;
  if(na)return [TER_NOT_BOUND_LABEL,TER_NOT_BOUND_LABEL,TER_NOT_BOUND_LABEL,0];
  var d=(diff&&diff.delta_expected_ter_bps)||0;
  return [fmtPct(a.expected_ter_bps,2),fmtPct(b.expected_ter_bps,2),fmtPp(b.expected_ter_bps,2,a.expected_ter_bps),d];
}

// H-331 N10: ohne geladenen Lauf (Seitenaufbau, Mandatswechsel: null) steht kein
// Kostenhinweis zur Prognose -- sonst erschiene kurz der Bruttotext, auch vor einem
// Nettolauf. Mit Lauf: Text der Kostenbasis bzw. Brutto-Rueckfall (Altpayload).
function renderForecastFeeScopeNotes(result){
  var loaded=!!(result&&typeof result==='object');
  FORECAST_FEE_SCOPE_PLACEMENTS.forEach(function(p){
    if(p[3]!==FORECAST_FEE_SCOPE_NOTE){_feeScopeNoteAfter(p[0],p[1],p[2],p[3]);return;}
    var text=loaded?forecastFeeScopeNote(result):'';
    var note=_feeScopeNoteAfter(p[0],p[1],p[2],text);
    if(note){note.style.display=text?'':'none';}
  });
}

if(typeof document!=='undefined'&&document.readyState==='loading'&&typeof document.addEventListener==='function'){
  document.addEventListener('DOMContentLoaded',function(){renderForecastFeeScopeNotes(null);});
}

function _goalAnalysisIntegrityBox(){
  var box=document.getElementById(GOAL_ANALYSIS_INTEGRITY_BOX_ID);
  if(box)return box;
  var anchor=document.getElementById('aa-goal-sollist');
  if(!anchor||!anchor.parentNode||typeof document.createElement!=='function')return null;
  box=document.createElement('div');
  box.id=GOAL_ANALYSIS_INTEGRITY_BOX_ID;
  box.setAttribute('role','status');
  box.style.display='none';
  box.style.margin='0 0 8px';
  box.style.fontSize='11px';
  box.style.color='var(--n5)';
  anchor.parentNode.insertBefore(box,anchor);
  return box;
}

function renderGoalAnalysisIntegrity(report){
  var box=_goalAnalysisIntegrityBox();
  if(!box)return;
  if(!report||report.needs_attention!==true){
    box.style.display='none';
    box.innerHTML='';
    box.dataset.integrity='';
    return;
  }
  box.dataset.integrity=[report.goal_analysis,report.shadow_analysis].join('|');
  box.innerHTML='<span style="display:inline-block;margin-right:6px;padding:0 6px;border:1px solid var(--b1);'
    +'border-radius:var(--r);font-weight:600;text-transform:uppercase;letter-spacing:.04em">'
    +escapeHtml(String(report.label||'Zielanalyse nicht verifizierbar'))+'</span>'
    +(report.text?escapeHtml(report.text):'');
  box.style.display='block';
}

async function refreshGoalAnalysisIntegrity(mid){
  var requested=String(mid||'');
  if(!requested||isDemoMandateId(requested)){
    renderGoalAnalysisIntegrity(null);
    return null;
  }
  try{
    var res=await API.get('/mandates/'+requested+'/target-allocation/current/analysis-integrity');
    if(String(getActiveMandateId()||'')!==requested)return null;
    renderGoalAnalysisIntegrity(res);
    return res;
  }catch(e){
    if(String(getActiveMandateId()||'')===requested)renderGoalAnalysisIntegrity(null);
    return null;
  }
}

// UX-1 (Befund 8) / H-358 F5: Primaerkennzahl, wortgleich core/goal_metric_contract
// GOAL_SUCCESS_PROBABILITY_TEXT (gewichteter Anteil); aus ares-main-09.js hierher.
var GOAL_SUCCESS_PROBABILITY_TOOLTIP='Gewichteter Anteil der simulierten Verl\u00e4ufe, in denen das Ziel vollst\u00e4ndig erreicht wird (jeder Verlauf z\u00e4hlt mit seinem Szenariogewicht)';
// #36/PAR-3 (2026-06-15): Zielerreichung je Ziel SOLL vs IST. Liest result.goal_analysis
// (SOLL) + result.current_goal_analysis (IST, vom Backend deterministisch). Graceful:
// bleibt versteckt, solange das IST-Payload fehlt (kein Regress fuer Alt-Berechnungen).
function renderGoalAchievementSollIst(result){
  // H-358 F6: Fehlbetrag-Definition je Quelle, wortgleich core/goal_metric_contract
  // (goal_shortfall_definition_text), lokal in der Funktion. SOLL kommt aus der
  // Optimierung (gewichtet) oder der Simulation, IST aus der Simulation der heutigen Anlage.
  var GOAL_SHORTFALL_DEFINITION_OPTIMIZER='Der Fehlbetrag ist der kleinste Betrag, den die Fehlbetr\u00e4ge der Szenarien mit zusammen mindestens 75 % des Szenariogewichts nicht \u00fcberschreiten (vor Rundung).';
  var GOAL_SHORTFALL_DEFINITION_SIMULATION='Der Fehlbetrag ist der kleinste Betrag, den die Fehlbetr\u00e4ge der simulierten Verl\u00e4ufe mit zusammen mindestens 75 % des Szenariogewichts nicht \u00fcberschreiten (alle Verl\u00e4ufe gleich gewichtet).';
  var GOAL_SHORTFALL_DEFINITION_MIXED='Der Fehlbetrag ist bei Werten aus der Optimierung der kleinste Betrag, den die Fehlbetr\u00e4ge der Szenarien mit zusammen mindestens 75 % des Szenariogewichts nicht \u00fcberschreiten (vor Rundung), bei Werten aus der Simulation der kleinste Betrag, den die Fehlbetr\u00e4ge der simulierten Verl\u00e4ufe mit zusammen mindestens 75 % des Szenariogewichts nicht \u00fcberschreiten (alle Verl\u00e4ufe gleich gewichtet).';
  function goalShortfallDefinitionText(entries){
    var opt=false,sim=false;
    (entries||[]).forEach(function(e){ if(!e||e.evaluation_status!=='evaluated')return; if(String(e.source||'')==='optimizer')opt=true; else sim=true; });
    return opt&&!sim?GOAL_SHORTFALL_DEFINITION_OPTIMIZER:(sim&&!opt?GOAL_SHORTFALL_DEFINITION_SIMULATION:GOAL_SHORTFALL_DEFINITION_MIXED);
  }
  renderForecastFeeScopeNotes(result);
  var el=document.getElementById('aa-goal-sollist'); if(!el)return;
  var soll=(result&&Array.isArray(result.goal_analysis))?result.goal_analysis:[];
  var ist=(result&&Array.isArray(result.current_goal_analysis))?result.current_goal_analysis:[];
  if(!soll.length||!ist.length){ el.style.display='none'; el.innerHTML=''; return; }
  var istById={}; ist.forEach(function(g){ if(g&&g.goal_id!=null) istById[String(g.goal_id)]=g; });
  var pct=function(v){ var n=Number(v); return v!=null&&isFinite(n)?fmtProbPct(Math.max(0,Math.min(100,n))):'—'; };  // Rundung im Formatter (Half-up); H301-02: null nie 0 %
  // H-358 F6: 0 wie beim SOLL als Betrag (vorher IST «—», SOLL «CHF 0»); fehlend «—».
  var chf=function(r){ var n=Number(r); return r!=null&&isFinite(n)?formatRappen(Math.max(0,n)):'—'; };
  var sollDefinition=goalShortfallDefinitionText(soll.map(function(g){ return g&&g.goal_shortfall; }));
  // R-00d (H-307 Q4): SOLL-Fehlbetrag aus dem gespeicherten Snapshot (goal_shortfall),
  // derselben Quelle wie Reporting und PDF; nicht bewertet nie 0, ohne Snapshot "nicht verfügbar".
  var shortfallSoll=function(g){ var e=g&&g.goal_shortfall; if(!e)return 'nicht verf\u00fcgbar';
    if(e.evaluation_status!=='evaluated'||e.shortfall_p25_rappen==null)return e.not_evaluated_reason==='no_amount_target'?'entf\u00e4llt (kein Betrag)':'nicht bewertet';  // H-318c
    // H-310c (7.1): Zahlungsstrom = Summe aller fehlenden Zahlungen (wie core/goal_metric_contract).
    return formatRappen(Number(e.shortfall_p25_rappen),e.currency)+(e.reference_kind==='payment_stream_total_nominal'?' (Summe)':''); };
  // P5c / N-930-01: Farbe nur aus dem M-3-Status (SOLL); IST hat keinen M-3-Status -> neutral.
  // UX-1 (Befund 8): Primaerkennzahl = Erfolgswahrscheinlichkeit (path_success_rate_pct,
  // nur aus der Simulation; ohne Simulationswert '—', kein deterministischer 0/100-Ersatz).
  // Sekundaer: Erreichungsgrad im mittleren Szenario (median_achievement_pct = Median,
  // NICHT P25) und der Fehlbetrag im unguenstigen Szenario (P25-Pfad).
  // H-358 w4g5: eine Regel fuer jede Wahrscheinlichkeit -- Simulation aus den exakten
  // Anzeige-bps (path_success_rate_bps), Optimierung ueber AresRounding.probabilityBps;
  // derselbe Anteil ergibt in SOLL und IST denselben Text (kaufmaennisch).
  var successOf=function(g){ if(!g)return null; if(g.path_success_rate_bps!=null)return Number(g.path_success_rate_bps)/100;
    return g.path_success_rate_pct!=null?g.path_success_rate_pct:null; };
  // H-310c (7.5): SOLL zeigt die Erfolgs-Wkt. DERSELBEN Auswertung wie Status und
  // Fehlbetrag (Optimierer, nach Prioritaet); nur ohne sie den Simulationswert.
  // H-365 A1: dieselben bps wie die Zielliste (ares-main-09 goalSuccessBps).
  var successSoll=function(g){ return g&&g.success_probability_source==='optimizer'&&g.success_probability!=null?AresRounding.probabilityBps(g.success_probability)/100:successOf(g); };
  // H-358 N1: Erfolg und Fehlbetrag (P25) folgen derselben Schwelle (exakter Anteil >= 3/4
  // <=> Fehlbetrag 0, core/presentation_rounding.format_goal_probability_pct). Fehlbetrag > 0
  // heisst exakt unter 75 %; ergaebe die Rundung 75 %, steht «< 75 %».
  var goalPct=function(v,shortfall){ var t=pct(v); if(v==null||!(Number(shortfall)>0))return t;
    var at=fmtProbPct(75); return t===at?'<'+at.slice(2,at.length-1)+at:t; };
  // SOLL: Fehlbetrag nur aus derselben Auswertung wie die Erfolgs-Wkt. (Optimierung bzw. Simulation).
  var sollShortfall=function(g){ var e=g&&g.goal_shortfall; if(!e||e.evaluation_status!=='evaluated')return null;
    var opt=g.success_probability_source==='optimizer'&&g.success_probability!=null;
    return (String(e.source||'')==='optimizer')===opt?e.shortfall_p25_rappen:null; };
  var successCell=function(v,strong,color,shortfall){ return '<td style="text-align:right;padding:6px 8px;'+(strong?'font-weight:600;':'')+'color:'+(v==null?'var(--n5)':(color||'var(--n6)'))+'">'+(v==null?'—':escapeHtml(goalPct(v,shortfall)))+'</td>'; };
  var rows=soll.map(function(g){
    var i=istById[String(g.goal_id)]||{};
    return '<tr style="border-bottom:1px solid var(--bg2)">'
      // A-7 Auflage (Codex H-291, #1050): Hinweis zur Bewertungsbasis (z. B. Ausgabenziel
      // mit Bezug Gesamtvermoegen) sichtbar in der Zeile, nicht nur im Payload.
      +'<td style="padding:6px 8px;font-family:var(--f);color:var(--n7)">'+escapeHtml(g.label||'Ziel')+(g.evaluation_status==='not_evaluated'?' <span style="color:var(--n5)" title="'+escapeHtml(g.evaluation_note||'')+'">(nicht bewertet)</span>':'')
      +(g.evaluation_note?'<div data-evaluation-note="1" style="font-size:12px;color:var(--n5);margin-top:2px;line-height:1.4">'+escapeHtml(String(g.evaluation_note))+'</div>':'')+'</td>'
      +successCell(successSoll(g),true,goalStatusView(g).tone,sollShortfall(g))
      +successCell(successOf(i),false,null,i.pessimistic_shortfall_rappen)
      +'<td style="text-align:right;padding:6px 8px;color:var(--n6)" title="Erreichungsgrad im mittleren Szenario (Median), SOLL / IST">'+pct(g.median_achievement_pct)+' / '+pct(i.median_achievement_pct)+'</td>'
      +'<td data-shortfall="soll" style="text-align:right;padding:6px 8px;color:var(--n6)">'+escapeHtml(shortfallSoll(g))+'</td>'
      // H-358 N6: Zahlungsstrom auch beim IST als Summe aller fehlenden Zahlungen gekennzeichnet.
      +'<td data-shortfall="ist" style="text-align:right;padding:6px 8px;color:var(--n6)">'+escapeHtml(chf(i.pessimistic_shortfall_rappen)+(i.pessimistic_shortfall_rappen!=null&&g.goal_shortfall&&g.goal_shortfall.reference_kind==='payment_stream_total_nominal'?' (Summe)':''))+'</td>'
      +'</tr>';
  }).join('');
  el.style.display='';
  el.innerHTML='<div style="border:1px solid var(--b1);border-radius:8px;overflow:hidden">'
    +'<div style="font-size:12px;text-transform:uppercase;letter-spacing:0.06em;color:var(--n4);font-weight:600;padding:8px 8px 4px">Erfolgswahrscheinlichkeit je Ziel — SOLL vs IST</div>'
    +'<table style="width:100%;border-collapse:collapse;font-size:12px"><thead>'
    +'<tr style="border-bottom:1px solid var(--b1)"><th style="text-align:left;padding:5px 8px;font-size:12px;text-transform:uppercase;color:var(--n4)">Ziel</th>'
    +'<th style="text-align:right;padding:5px 8px;font-size:12px;color:var(--soll)" title="'+escapeHtml(GOAL_SUCCESS_PROBABILITY_TOOLTIP)+' (SOLL-Strategie)">Erfolgs-Wkt. SOLL</th>'
    +'<th style="text-align:right;padding:5px 8px;font-size:12px;color:var(--n6)" title="'+escapeHtml(GOAL_SUCCESS_PROBABILITY_TOOLTIP)+' (heutige Anlage)">IST</th>'
    +'<th style="text-align:right;padding:5px 8px;font-size:12px;text-transform:uppercase;color:var(--n4)" title="Erreichungsgrad im mittleren Szenario (Median), SOLL / IST">Erreichungsgrad (Median) S/I</th>'
    +'<th style="text-align:right;padding:5px 8px;font-size:12px;text-transform:uppercase;color:var(--n4)" title="Fehlbetrag im ung\u00fcnstigen Szenario (P25), SOLL-Strategie: '+escapeHtml(sollDefinition)+'">Fehlbetrag (P25) SOLL</th>'
    +'<th style="text-align:right;padding:5px 8px;font-size:12px;text-transform:uppercase;color:var(--n4)" title="Fehlbetrag im ung\u00fcnstigen Szenario (P25), heutige Anlage: '+escapeHtml(GOAL_SHORTFALL_DEFINITION_SIMULATION)+'">Fehlbetrag (P25) IST</th></tr>'
    +'</thead><tbody style="font-family:var(--f-d)">'+rows+'</tbody></table>'
    +'<div data-shortfall-definition="1" style="padding:4px 8px 0;font-size:12px;color:var(--n5)">Fehlbetrag (P25) SOLL: '+escapeHtml(sollDefinition)+' Fehlbetrag (P25) IST: '+escapeHtml(GOAL_SHORTFALL_DEFINITION_SIMULATION)+'</div>'
    +'<div style="padding:4px 8px 6px">'+goalAmpelLegendHtml()+'</div>'
    +'<div data-fee-scope="1" style="padding:0 8px 6px;font-size:12px;color:var(--n5)">'+escapeHtml(forecastFeeScopeNote(result))+'</div></div>';
}

// R-00d (CIO 24.12.): Kopfkachel der Strategie zeigt die gewichtete
// Erfolgswahrscheinlichkeit je Ziel UND die Plan-Solvenz gleich gross
// nebeneinander, je mit Definition (Texte wie core/goal_metric_contract);
// keine neue Rechnung -- der Planwert ist die joint_plan-Zeile der Allokation.
var GOAL_WEIGHTED_SUCCESS_NOTE='Nach Zielgewicht gemittelte Erfolgswahrscheinlichkeit der einzelnen Ziele; kein Mass f\u00fcr den Erfolg des ganzen Plans.';
var PLAN_SOLVENCY_NOTE='Gewichteter Anteil der simulierten Verl\u00e4ufe, in denen alle Ziele gemeinsam finanziert sind (jeder Verlauf z\u00e4hlt mit seinem Szenariogewicht).';
function goalHeadlineCell(value,caption,note,kind){
  var cell=document.createElement('div');
  cell.setAttribute('data-kpi',kind);
  cell.title=note;
  var big=document.createElement('div');
  big.textContent=value;
  var small=document.createElement('div');
  small.style.cssText='font-family:var(--f);font-size:12px;color:var(--n5);margin-top:1px';
  small.textContent=caption;
  cell.appendChild(big);cell.appendChild(small);
  return cell;
}
function renderGoalHeadlineTile(summary){
  var el=document.getElementById('sr-goal-score');
  if(!el)return;
  el.style.color='var(--n6)';
  var label=el.previousElementSibling;
  if(!summary){ el.textContent='\u2014'; return; }
  var allocation=(typeof strategyState!=='undefined'&&strategyState)?strategyState.allocation:null;
  var plan=(allocation&&typeof allocationPlanSolvency==='function')?allocationPlanSolvency(allocation):null;
  var p=plan&&plan.probability!=null&&plan.probability!==''?Number(plan.probability):NaN;
  var planText=isFinite(p)?fmtProbPct(AresRounding.probabilityBps(p)/100):'\u2014';  // H-365: eine Regel (bps, nie p*100)
  var row=document.createElement('div');
  row.style.cssText='display:flex;gap:18px';
  row.appendChild(goalHeadlineCell(goalSuccessTileText(summary),'je Ziel (gewichtet)',GOAL_WEIGHTED_SUCCESS_NOTE,'weighted'));
  row.appendChild(goalHeadlineCell(planText,'alle Ziele gemeinsam',PLAN_SOLVENCY_NOTE,'plan'));
  el.textContent='';
  el.appendChild(row);
  if(label){
    label.textContent='Erfolgs-Wkt. \u00b7 Plan-Solvenz';
    label.title='Erfolgswahrscheinlichkeit je Ziel (gewichtet): '+GOAL_WEIGHTED_SUCCESS_NOTE+' Plan-Solvenz (alle Ziele gemeinsam): '+PLAN_SOLVENCY_NOTE;
  }
}

// W4-4 (H-314) + Integrationsbefund 3 (#1169): Prognosehorizont mit DEMSELBEN
// Satz wie der Beratungsbericht (Backend: projection_horizon.sentence,
// «Prognosehorizont bis Ende JJJJ (N Kalenderjahre JJJJ–JJJJ), hergeleitet
// aus …»), darunter Planungs- und Vergleichsjahr der Lebensdauer samt
// Verzehrwahrscheinlichkeit (projection_horizon.longevity.lines). Reine
// Anzeige: keine Jahres-, Quantil- oder Wahrscheinlichkeitsrechnung im Browser.
// Hier statt im Monolithen (Budget Toleranz 0); simulationPayload aus
// goal-review-runtime.js wird erst beim Aufruf aufgeloest.
function renderSimulationHorizonInfo(result){
  var el=document.getElementById('aa-sim-horizon-info');
  if(!el)return;
  var info=result&&result.projection_horizon&&typeof result.projection_horizon==='object'?result.projection_horizon:null;
  var sim=simulationPayload(result);
  var sentence=info&&typeof info.sentence==='string'?info.sentence.trim():'';
  var years=parseInt(String((info&&info.years)||(sim&&sim.horizon_years)||''),10);
  renderLongevityPlanningLines(el,info&&info.longevity);
  el.title='';
  if(sentence){el.textContent=sentence;return;}
  if(isFinite(years)&&years>0){el.textContent='Prognosehorizont: '+years+' Kalenderjahre (aus Risikoprofil, Zielen und Lebenserwartung)';return;}
  el.textContent='Wird aus Risikoprofil, Zielen und Lebenserwartung hergeleitet';
}
function renderLongevityPlanningLines(anchor,longevity){
  var doc=typeof document!=='undefined'?document:null;
  var box=doc&&doc.getElementById?doc.getElementById('aa-longevity-info'):null;
  // H-325 N7: advisor_lines (Herkunft des Planungsstandards) nur hier in der
  // Beratersicht, nie im Kundendokument.
  var lines=longevity?[].concat(longevity.lines||[],longevity.advisor_lines||[]).filter(function(line){return typeof line==='string'&&line;}):[];
  if(!box&&lines.length&&anchor&&anchor.parentNode&&doc.createElement){
    // Unter dem Raster, ueber die ganze Kartenbreite (die Horizont-Zelle ist eine von vier Spalten).
    var grid=anchor.parentNode.parentNode,host=grid&&grid.parentNode?grid.parentNode:anchor.parentNode,after=grid&&grid.parentNode?grid:anchor;
    box=doc.createElement('div');
    box.id='aa-longevity-info';
    box.style.cssText='font-size:12px;line-height:1.5;color:var(--n6);border-top:1px solid var(--b1);margin-top:12px;padding-top:8px';
    host.insertBefore(box,after.nextSibling);
  }
  if(!box)return;
  box.textContent='';
  lines.forEach(function(line){
    var row=doc.createElement('div');
    row.textContent=line;
    box.appendChild(row);
  });
  box.style.display=lines.length?'':'none';
}
// H-321 P1-1/P2-3: Jahresachse der Projektionsgrafiken (Faecher SOLL/IST und
// IST-Kurve) wie PDF und Reporting. Die Datenlabels bleiben year_labels
// (Jahresanfang, fuer Ziel- und Cashflow-Zuordnung); beschriftet wird das
// Server-Feld monte_carlo.axis_year_labels (Spalte 0 = Stichtag, Spalte c = Stand
// Ende Jahr, core/depletion_display.fan_axis_year_labels) mit den Marken
// axis_tick_indices. Kuerzt der Berater-Override die Achse oder fehlt das Feld,
// gilt dieselbe Regel (Paritaetstest gegen Python), nie year_labels selbst.
var FAN_AXIS_MAX_TICKS=8, FAN_AXIS_TICK_STEPS=[1,2,5,10,20];
// H-325 N4: die erste Marke ist der Stichtag (Spalte 0), beschriftet «heute» wie
// PDF und Reporting (core/depletion_display.FAN_AXIS_TODAY_LABEL).
var FAN_AXIS_TODAY_LABEL='heute';
function projectionAxisTickText(axis,index){
  return index===0&&axis.length>1?FAN_AXIS_TODAY_LABEL:String(axis[index]);
}
function _axisYearOf(label){
  var runs=String(label==null?'':label).match(/\d+/g)||[];
  for(var k=0;k<runs.length;k++){var v=Number(runs[k]);if(runs[k].length===4&&v>=1900&&v<=2999)return runs[k];}
  return null;
}
function projectionAxisYearLabels(labels){
  return (Array.isArray(labels)?labels:[]).map(function(label,i){
    var y=_axisYearOf(label);
    return y==null?String(label==null?'':label):(i===0?y:String(Number(y)-1));
  });
}
function projectionAxisTickIndices(axis){
  var n=axis.length,out=[0],seen={},step=FAN_AXIS_TICK_STEPS[FAN_AXIS_TICK_STEPS.length-1];
  if(n<=1)return axis.map(function(_,i){return i;});
  var years=axis.map(_axisYearOf);
  if(years.some(function(y){return y==null;}))return [0,n-1];
  var first=Number(years[0]),last=Number(years[n-1]),span=last-first;
  if(last===first)return [n-1];
  for(var k=0;k<FAN_AXIS_TICK_STEPS.length;k++){if(Math.floor(span/FAN_AXIS_TICK_STEPS[k])+1<=FAN_AXIS_MAX_TICKS){step=FAN_AXIS_TICK_STEPS[k];break;}}
  seen[first]=true;
  for(var i=1;i<n-1;i++){
    var y=Number(years[i]);
    if(seen[y]||y%step)continue;
    if(5*(y-first)>=2*step&&5*(last-y)>=2*step){out.push(i);seen[y]=true;}
  }
  out.push(n-1);
  return out;
}
function _serverAxisSource(){
  var s=(typeof strategyState!=='undefined')?strategyState:null;
  var mc=s&&s.allocation&&s.allocation.monte_carlo;
  return mc&&Array.isArray(mc.year_labels)&&Array.isArray(mc.axis_year_labels)?mc:null;
}
function projectionChartAxis(chart){
  var labels=((chart&&chart.data&&chart.data.labels)||[]).map(String);
  var mc=_serverAxisSource(),n=labels.length;
  var same=!!mc&&mc.year_labels.length>=n&&labels.every(function(l,i){return String(mc.year_labels[i])===l;});
  var axis=same?mc.axis_year_labels.slice(0,n).map(String):projectionAxisYearLabels(labels);
  var full=same&&mc.year_labels.length===n&&Array.isArray(mc.axis_tick_indices);
  return {labels:axis,ticks:full?mc.axis_tick_indices.slice():projectionAxisTickIndices(axis)};
}
function applyProjectionYearAxis(chart,opts){
  var o=chart&&chart.options,x=o&&o.scales&&o.scales.x;
  if(!x)return;
  if(!x.ticks)x.ticks={};
  x.ticks.autoSkip=false;x.ticks.maxRotation=0;
  delete x.ticks.maxTicksLimit;
  x.ticks.callback=function(value,index){
    var ax=projectionChartAxis(chart);
    if(ax.ticks.indexOf(index)<0)return null;
    var lbl=ax.labels[index],text=projectionAxisTickText(ax.labels,index);
    var out=(opts&&opts.ages&&typeof projectionAgeAxisLabel==='function')?projectionAgeAxisLabel(lbl):lbl;
    if(Array.isArray(out)){out=out.slice();out[0]=text;return out;}
    return text;
  };
  var tip=o.plugins&&o.plugins.tooltip;
  if(tip){
    if(!tip.callbacks)tip.callbacks={};
    tip.callbacks.title=function(items){
      var i=items&&items[0]?items[0].dataIndex:null,lbl=i==null?null:projectionChartAxis(chart).labels[i];
      return lbl==null?'':(i===0?FAN_AXIS_TODAY_LABEL+' ('+lbl+')':'Ende '+lbl);
    };
  }
}
