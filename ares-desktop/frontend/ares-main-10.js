// Subclass total calculator
// VORSORGE-PROJECTION-001: Ablaufwert/Faelligkeit nur fuer Policen.
function syncPensionVehicleFields(){
  var vehicle=getInputValue('maw-pension-vehicle');
  var type=getInputValue('maw-pension-type');
  var isPolice=vehicle==='Police'||(!vehicle&&(type==='Säule 3b'||type==='Lebensversicherung'));
  var row=document.getElementById('maw-pension-police-row');
  if(row)row.style.display=isPolice?'':'none';
  var taxPct=document.getElementById('maw-pension-tax-pct');
  if(taxPct)taxPct.placeholder='Default '+(pensionLumpsumTaxDefaultBps({pension_type:type})/100)+(pensionLumpsumTaxDefaultBps({pension_type:type})?' (defensiv)':'');
}
function calcSCTotal(){
  var t=0;
  ['sc-akt','sc-obl','sc-imm','sc-liq','sc-alt'].forEach(function(id){
    var el=document.getElementById(id); if(el)t+=parseFloat(el.value||0);
  });
  var d=document.getElementById('sc-tot');
  if(d){d.textContent='Total: '+AresRounding.formatPercent(t,0,{typography:'screen'});d.style.color=Math.abs(t-100)<0.5?'var(--pos)':t>100?'var(--neg)':'var(--n6)';}
}
// Override modal
var _pnames=['','Kapitalschutz','Kapitalschutz','Defensiv','Defensiv','Ausgewogen','Ausgewogen','Wachstumsorientiert','Wachstumsorientiert','Dynamisch','Aktien'];
var _bandOf=[0,0,0,1,1,2,2,3,3,4,5];
// RISK-OVERRIDE-CLIENT-WISH-001: Spiegel von
// services.risk_assessment_semantics.override_documentation_requirements().
function riskOverrideRequirements(overrideScoreX10, risk){
  var finalX10=Number(risk&&risk.final_score_x10||0);
  var ov=Number(overrideScoreX10||0);
  if(!(ov>finalX10))return {confirm:false,warn:false};
  var cap=risk&&risk.risk_capacity_score_x10!=null?Number(risk.risk_capacity_score_x10):null;
  var bands=riskOverrideProfileBand(ov)-riskOverrideProfileBand(finalX10);
  return {confirm:true,warn:cap==null||!isFinite(cap)||ov>cap||bands>=2};
}
function updOv(v){
  var d=document.getElementById('ov-disp');var n=document.getElementById('ov-name');
  if(d)d.textContent=v+'/10'; if(n)n.textContent=_pnames[parseInt(v)]||'';
  var risk=currentRiskAssessmentForOverride(getActiveMandateId());
  var req=riskOverrideRequirements((parseInt(v)||1)*10,risk);
  var ib=document.getElementById('ov-wish-block');
  var ic=document.getElementById('ov-wish-confirm');
  var wb=document.getElementById('ov-warn-block');
  var wc=document.getElementById('ov-warn-confirm');
  if(ib){ib.style.display=req.confirm?'block':'none';}
  if(ic&&!req.confirm){ic.checked=false;}
  if(wb){wb.style.display=req.warn?'block':'none';}
  if(wc&&!req.warn){wc.checked=false;}
  updOvWarnBtn();
}
function updOvWarnBtn(){
  var v=parseInt((document.getElementById('ov-sl')||{value:7}).value)||7;
  var risk=currentRiskAssessmentForOverride(getActiveMandateId());
  var req=riskOverrideRequirements(v*10,risk);
  var ic=document.getElementById('ov-wish-confirm');
  var wc=document.getElementById('ov-warn-confirm');
  var btn=document.querySelector('#m-overr .btn-g');
  if(btn){btn.disabled=(req.confirm&&(!ic||!ic.checked))||(req.warn&&(!wc||!wc.checked));}
}
// RISK-OVERRIDE-LEGACY-REMEDIATION-001: Override aus Altbestand (ohne
// Decision-Nachweis) ueber den NORMALEN Override-Endpunkt bestaetigen.
var _ovLegacyRemediation=false;
function riskOverrideIsLegacy(risk){
  return !!risk&&Number(risk.is_overridden||0)===1&&risk.override_score_x10!=null&&!risk.override_decision_id;
}
function openLegacyOverrideRemediation(){
  return openOverrideModal({legacyRemediation:true});
}
async function openOverrideModal(opts){
  var mid=getActiveMandateId();
  var risk=await resolveRiskAssessmentForOverride(mid);
  _ovLegacyRemediation=!!(opts&&opts.legacyRemediation)&&riskOverrideIsLegacy(risk);
  // Sprint Bug-#2 (2026-06-08): Pre-check fuer Real-Mandate-RA-Existenz.
  // Bei REAL-Mandat ohne RA: User benachrichtigen statt Modal zu oeffnen.
  // Demo-Mandate duerfen weiter (visualisierungs-Zweck).
  if(mid&&!isDemoMandateId(mid)&&!risk){
    try{showAppError(
      'Bitte zuerst das Risikoprofil erfassen, bevor Sie es überschreiben. '+
      'FIDLEG verlangt ein dokumentiertes Original-Profil als Basis für den Override.',
      {title:'Risikoprofil fehlt'}
    );}catch(e){
      uiAlert({level:'warn',modal:true,message:'Bitte zuerst das Risikoprofil erfassen, bevor Sie es überschreiben.'});
    }
    return;
  }
  var score=risk?Math.round(Number(risk.override_score_x10!=null?risk.override_score_x10:risk.final_score_x10||0)/10):7;
  var profile=risk?(risk.override_profile||risk.final_profile||'Nicht definiert'):'Nicht definiert';
  var el=document.getElementById('ov-current-display');
  var btn=document.querySelector('#m-overr .btn-g');
  if(el)el.textContent=score+'/10 – '+profile+(risk&&Number(risk.is_overridden||0)?' (Override aktiv)':'');
  var sl=document.getElementById('ov-sl');if(sl)sl.value=score;
  var re=document.getElementById('ov-reason');if(re)re.value='';
  var er=document.getElementById('ov-error');if(er)er.style.display='none';
  var wb=document.getElementById('ov-warn-block');if(wb)wb.style.display='none';
  var wc=document.getElementById('ov-warn-confirm');if(wc)wc.checked=false;
  var ib=document.getElementById('ov-wish-block');if(ib)ib.style.display='none';
  var ic=document.getElementById('ov-wish-confirm');if(ic)ic.checked=false;
  if(btn){btn.disabled=false;btn.textContent='Override bestätigen & protokollieren';}
  var ttl=document.getElementById('ov-title');
  var intro=document.getElementById('ov-intro');
  var lIntro=document.getElementById('ov-legacy-intro');
  if(ttl)ttl.textContent=_ovLegacyRemediation?'Override aus Altbestand bestätigen':'Risikoprofil überschreiben';
  if(intro)intro.style.display=_ovLegacyRemediation?'none':'';
  if(lIntro)lIntro.style.display=_ovLegacyRemediation?'block':'none';
  if(sl)sl.disabled=_ovLegacyRemediation;
  updOv(score);
  if(_ovLegacyRemediation){
    // Bestehende Override-Daten vorbelegt anzeigen (Score fix; Aenderung =
    // normaler Override). Begruendung editierbar: sie muss die heutige
    // Qualitaetsregel erfuellen.
    if(re)re.value=String(risk.override_reason||'');
    if(ic&&ib&&ib.style.display!=='none')ic.checked=Number(risk.override_client_confirmed||0)===1;
    if(wc&&wb&&wb.style.display!=='none')wc.checked=Number(risk.override_warning_delivered||0)===1;
    var meta=document.getElementById('ov-legacy-meta');
    if(meta)meta.textContent='Bisher erfasst: Score '+score+'/10 ('+profile+')'
      +(risk.override_at?' am '+formatDateSwiss(String(risk.override_at).slice(0,10)):'')
      +' · Kundenwunsch bestätigt: '+(Number(risk.override_client_confirmed||0)===1?'ja':'nein')
      +' · Warnhinweis abgegeben: '+(Number(risk.override_warning_delivered||0)===1?'ja':'nein');
    if(btn)btn.textContent='Altbestand bestätigen & protokollieren';
    updOvWarnBtn();
  }
  om('m-overr');
}
async function applyOv(){
  var v=parseInt((document.getElementById('ov-sl')||{value:7}).value)||7;
  var n=_pnames[v]||'';
  var reason=((document.getElementById('ov-reason')||{value:''}).value||'').trim();
  var errEl=document.getElementById('ov-error');
  if(!reason){
    if(errEl)errEl.style.display='block';
    return;
  }
  if(errEl)errEl.style.display='none';
  var mid=getActiveMandateId();
  var riskForOverride=await resolveRiskAssessmentForOverride(mid);
  var raId=riskForOverride?riskForOverride.id:null;
  var btn=document.querySelector('#m-overr .btn-g');
  // Sprint Bug-#2 (2026-06-08): Silent-Demo-Path-Fix.
  // Pre-Fix: wenn !raId (Mandat ohne RA), wurde nur die UI aktualisiert + Modal geschlossen,
  // OHNE Server-Save. User-Quote: "kann diese Änderung nicht speichern" — er sah die UI-
  // Bestaetigung, aber nichts wurde persistiert.
  // Post-Fix:
  // - Demo-Mandat: bisheriger UI-Only-Pfad bleibt (Demo-Zweck)
  // - REAL-Mandat ohne RA: klare Fehler-Meldung statt Silent-Demo-Pfad
  if(!mid){
    if(errEl){
      errEl.style.display='block';
      errEl.textContent='Kein aktives Mandat ausgewählt. Bitte zuerst Mandat öffnen.';
    }
    return;
  }
  if(isDemoMandateId(mid)){
    // Echter Demo-Pfad (bewusst nur UI-Update, kein Server-Save)
    var b=document.getElementById('overr-badge');var ov=document.getElementById('overr-val');var rp=document.getElementById('res-pname');
    if(b)b.style.display='block';if(ov)ov.textContent=v+'/10 – '+n;if(rp)rp.textContent=n+' – Override '+v+'/10';
    cm('m-overr');return;
  }
  if(!raId){
    if(errEl){
      errEl.style.display='block';
      errEl.textContent='Bitte zuerst das Risikoprofil erfassen, bevor Sie es überschreiben. (Compliance-Pflicht: ein Original-Profil muss existieren)';
    }
    if(btn){btn.disabled=false;btn.textContent='Override bestätigen & protokollieren';}
    return;
  }
  if(btn){btn.disabled=true;btn.textContent='Speichern...';}
  try{
    var risk2=riskForOverride||currentRiskAssessmentForOverride(mid);
    var req2=riskOverrideRequirements(v*10,risk2);
    var ic2=document.getElementById('ov-wish-confirm');
    var wc2=document.getElementById('ov-warn-confirm');
    var ovPayload={
      override_score_x10:v*10,override_profile:n,override_reason:reason,
      override_client_confirmed:req2.confirm?!!(ic2&&ic2.checked):false,
      override_warning_delivered:req2.warn?!!(wc2&&wc2.checked):false
    };
    if(_ovLegacyRemediation&&riskOverrideIsLegacy(risk2)){
      ovPayload.remediation='legacy_remediation';
      ovPayload.expected_override_decision_id=null;
      if(risk2.version!=null)ovPayload.expected_assessment_version=Number(risk2.version);
    }
    var saved=await API.post('/mandates/'+mid+'/risk-assessments/'+raId+'/override',ovPayload);
    _ovLegacyRemediation=false;
    strategyState.currentRisk=saved;
    strategyState.risk=riskAssessmentReadyForStrategy(saved, mid)?saved:null;
    renderRiskSummary(saved);
    markStrategyDirty('Risikoprofil überschrieben: Strategie neu berechnen.', true);
    if(btn){btn.disabled=false;btn.textContent='Override bestätigen & protokollieren';}
    cm('m-overr');
  }catch(e){
    if(btn){btn.disabled=false;btn.textContent='Override bestätigen & protokollieren';}
    if(errEl){
      errEl.style.display='block';
      errEl.textContent=parseApiError(e,'Override konnte nicht gespeichert werden.');
    }
    console.error('applyOv:',e);
  }
}
// Init: hide subclass section
/* sc-wrap: DOM-Element entfernt, Handler gelöscht */
