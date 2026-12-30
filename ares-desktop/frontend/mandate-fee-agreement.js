// PK-33 (H-361): Gebuehrenvereinbarung des Mandats -- erfassen, Fassungen, Freigabe.
// Eigenstaendiges Modul (Budget im Test tests/test_pk33_mandate_fee_agreement_frontend.py);
// haengt sich an go('sd') (Stammdaten), ohne den Monolithen zu vergroessern.
// Ares erstellt keinen Vertrag: erfasst werden die vereinbarten Konditionen als
// Rechengrundlage, mit Nachweis. Alle Texte kommen vom Server
// (GET /mandate-fee-agreements/terms, Quelle core.customer_terms); keine Rechnung hier.
(function(){
  'use strict';
  var TERMS=null;
  var BOX_ID='mfa-card';
  function L(key){return TERMS&&TERMS.labels&&TERMS.labels[key]!=null?String(TERMS.labels[key]):'';}
  function pairs(name){return TERMS&&TERMS[name]?TERMS[name]:[];}
  function labelOf(name,key){var p=pairs(name);for(var i=0;i<p.length;i++)if(p[i][0]===key)return p[i][1];return key;}
  // CSP (script-src 'self'), H-217: nur createElement/textContent, keine Inline-Handler.
  function h(tag,p,kids){
    var el=document.createElement(tag);p=p||{};
    if(p.id)el.id=p.id;if(p.cls)el.className=p.cls;if(p.style)el.style.cssText=p.style;
    if(p.text!=null)el.textContent=String(p.text);if(p.type)el.type=p.type;if(p.value!=null)el.value=String(p.value);
    if(p.name)el.setAttribute('data-mfa',p.name);if(p.selected)el.selected=true;if(p.title)el.title=p.title;
    if(p.onclick)el.addEventListener('click',p.onclick);if(p.onchange)el.addEventListener('change',p.onchange);
    (kids||[]).forEach(function(c){if(c==null||c==='')return;el.appendChild(typeof c==='string'?document.createTextNode(c):c);});
    return el;
  }
  function fill(box,kids){box.textContent='';(kids||[]).forEach(function(c){if(c)box.appendChild(c);});}
  function mid(){return typeof getActiveMandateId==='function'?String(getActiveMandateId()||''):'';}
  function demo(id){return typeof isDemoMandateId==='function'&&isDemoMandateId(id);}
  function base(id){return '/mandates/'+encodeURIComponent(id)+'/fee-agreements';}
  function errText(e){return String(e&&(e.detail||e.message)||L('error'));}
  function note(box,text,isError){
    var n=box.querySelector('[data-mfa="note"]');
    if(n){n.textContent=text||'';n.style.color=isError?'var(--red,#b42318)':'var(--n5)';}
  }
  function select(name,list,current){
    return h('select',{name:name,cls:'inp'},list.map(function(p){return h('option',{value:p[0],text:p[1],selected:p[0]===current});}));
  }
  function field(label,input){return h('label',{style:'display:flex;flex-direction:column;gap:3px;font-size:12px'},[h('span',{text:label}),input]);}
  function input(name,type,value){return h('input',{name:name,cls:'inp',type:type||'text',value:value==null?'':value});}

  // --- Anzeige der Fassungen --------------------------------------------------
  function itemCard(box,it,mandateId){
    var kv=function(k,v){return v==null||v===''?null:h('div',{style:'font-size:12px;color:var(--n5)'},[h('b',{text:k+': '}),String(v)]);};
    var actions=[];
    var act=function(action,label,needsReason){
      return h('button',{cls:'btn btn-sm',text:label,name:action,onclick:function(){decide(box,mandateId,it.id,action,needsReason);}});
    };
    if(it.may_approve){actions.push(act('approve',L('approve')));actions.push(act('reject',L('reject'),true));}
    if(it.may_withdraw)actions.push(act('withdraw',L('withdraw')));
    return h('div',{cls:'card',style:'padding:10px;margin-top:8px'},[
      h('div',{style:'display:flex;justify-content:space-between;gap:8px'},[
        h('b',{text:L('version')+' '+it.version}),h('span',{name:'status-'+it.version,text:it.status_label})]),
      kv(L('valid_from'),it.valid_from_text),kv(L('valid_until'),it.valid_until_text),
      h('div',{style:'font-size:12px;margin:4px 0;white-space:pre'},[(it.fees&&it.fees.lines||[]).join('\n')]),
      kv(L('vat'),it.vat_label),kv(L('billing'),it.billing_label),
      kv(L('evidence'),it.evidence_text),
      kv(L('evidence_document_sha256'),it.evidence.document_sha256),
      kv(L('supersedes'),it.supersedes_version),
      kv(L('content_sha256'),it.content_sha256),
      kv(L('created'),it.created_text),
      kv(L('decided'),it.decided_text),
      kv(L('reason'),it.decision_reason),
      actions.length?h('div',{style:'display:flex;gap:6px;margin-top:6px'},actions):null
    ]);
  }
  async function decide(box,mandateId,aid,action,needsReason){
    var body={};
    if(needsReason){
      var r=box.querySelector('[data-mfa="decision-reason"]');
      body.reason=r?r.value:'';
    }
    try{
      await API.post(base(mandateId)+'/'+encodeURIComponent(aid)+'/'+action,needsReason?body:{});
      await render(L(action==='approve'?'approved_done':action==='reject'?'rejected_done':'withdrawn_done'));
    }catch(e){note(box,errText(e),true);}
  }

  // --- Erfassung ----------------------------------------------------------------
  function tierRow(t){
    return h('div',{name:'tier',style:'display:flex;gap:6px;align-items:flex-end'},[
      field(L('tier_up_to'),input('tier-up-to','text',t&&t.up_to_chf)),
      field(L('tier_rate'),input('tier-rate','text',t&&t.rate_percent)),
      h('button',{cls:'btn btn-sm',type:'button',text:L('remove_tier'),onclick:function(ev){ev.target.parentNode.remove();}})
    ]);
  }
  function form(box,data){
    var kinds=pairs('fee_kinds');
    var supers=[['',L('supersedes_none')]].concat((data.items||[]).filter(function(it){return it.status==='approved';})
      .map(function(it){return [String(it.version),L('version')+' '+it.version];}));
    var feeRows=kinds.map(function(k){
      var choices=pairs('choices').filter(function(c){return c[0]!=='schedule'||pairs('schedule_applies_to').indexOf(k[0])>=0;});
      return h('div',{name:'fee-row',style:'display:flex;gap:6px;align-items:flex-end'},[
        h('span',{text:k[1],style:'min-width:180px;font-size:12px'}),
        field(L('fee_choice'),select('fee-choice-'+k[0],choices,'not_applicable')),
        field(L('rate_percent'),input('fee-rate-'+k[0]))]);
    });
    var tiers=h('div',{name:'tiers'},[tierRow(),tierRow()]);
    return h('div',{name:'form',style:'display:flex;flex-direction:column;gap:6px;margin-top:10px'},[
      h('b',{text:L('new')}),
      h('div',{style:'display:flex;gap:8px'},[field(L('valid_from'),input('valid_from','date')),
        field(L('valid_until'),input('valid_until','date')),field(L('supersedes'),select('supersedes',supers,''))]),
      h('b',{text:L('fees')})].concat(feeRows).concat([
      h('b',{text:L('schedule')}),field(L('schedule_mode'),select('schedule_mode',pairs('schedule_modes'),'marginal')),
      tiers,h('button',{cls:'btn btn-sm',type:'button',text:L('add_tier'),onclick:function(){tiers.appendChild(tierRow());}}),
      h('div',{style:'display:flex;gap:8px'},[field(L('minimum_fee'),input('minimum_fee')),field(L('flat_fee'),input('flat_fee'))]),
      h('div',{style:'display:flex;gap:8px'},[field(L('vat'),select('vat',pairs('vat_treatments'),data.vat_default)),
        field(L('billing'),select('billing',pairs('billing_frequencies'),'quarterly'))]),
      h('b',{text:L('evidence')}),
      h('div',{style:'display:flex;gap:8px;flex-wrap:wrap'},[field(L('evidence_kind'),select('evidence_kind',pairs('evidence_kinds'),'signed_agreement')),
        field(L('evidence_date'),input('evidence_date','date')),field(L('evidence_reference'),input('evidence_reference')),
        field(L('evidence_document_sha256'),input('evidence_sha'))]),
      h('div',{},[h('button',{cls:'btn-p',type:'button',name:'submit',text:L('submit'),onclick:function(){submit(box);}})])
    ]));
  }
  function val(box,name){var el=box.querySelector('[data-mfa="'+name+'"]');return el?String(el.value||'').trim():'';}
  function orNull(v){return v===''?null:v;}
  function collect(box){
    var fees={};var usesSchedule=false;
    pairs('fee_kinds').forEach(function(k){
      var c=val(box,'fee-choice-'+k[0]);
      if(c==='rate')fees[k[0]]=val(box,'fee-rate-'+k[0]);else fees[k[0]]=c;
      if(c==='schedule')usesSchedule=true;
    });
    var body={valid_from:val(box,'valid_from'),valid_until:orNull(val(box,'valid_until')),fees:fees,
      vat_treatment:val(box,'vat'),billing_frequency:val(box,'billing'),
      evidence:{kind:val(box,'evidence_kind'),date:val(box,'evidence_date'),reference:val(box,'evidence_reference'),
        document_sha256:orNull(val(box,'evidence_sha'))}};
    var sup=val(box,'supersedes');if(sup)body.supersedes_version=Number(sup);
    if(usesSchedule){
      body.schedule={mode:val(box,'schedule_mode'),minimum_fee_chf:orNull(val(box,'minimum_fee')),flat_fee_chf:orNull(val(box,'flat_fee')),
        tiers:Array.prototype.map.call(box.querySelectorAll('[data-mfa="tier"]'),function(row){
          var up=row.querySelector('[data-mfa="tier-up-to"]').value.trim();
          return {up_to_chf:orNull(up),rate_percent:row.querySelector('[data-mfa="tier-rate"]').value.trim()};
        })};
    }
    return body;
  }
  async function submit(box){
    var id=mid();if(!id)return;
    try{await API.post(base(id),collect(box));await render(L('saved'));}
    catch(e){note(box,errText(e),true);}
  }

  // --- Karte ----------------------------------------------------------------------
  function card(){
    var page=document.getElementById('page-sd');
    var pad=page&&page.querySelector('.pad');
    if(!pad)return null;
    var box=document.getElementById(BOX_ID);
    if(!box){box=h('div',{id:BOX_ID,cls:'card',style:'margin-top:14px'});pad.appendChild(box);}
    return box;
  }
  async function render(message){
    if(typeof document==='undefined'||typeof API==='undefined')return;
    var box=card();if(!box)return;
    var id=mid();
    if(!id||demo(id)){box.style.display='none';return;}
    box.style.display='';
    try{
      if(!TERMS)TERMS=await API.get('/mandate-fee-agreements/terms');
      var data=await API.get(base(id));
      if(id!==mid())return;  // Mandat gewechselt
      var body=h('div',{cls:'cbody'},[
        h('div',{style:'font-size:12px;color:var(--n5);line-height:1.6',text:L('intro')}),
        h('div',{name:'status',style:'font-size:13px;margin-top:8px;font-weight:600',text:data.status_text}),
        h('div',{name:'note',style:'font-size:12px;margin-top:6px'}),
        h('div',{style:'margin-top:10px'},[h('b',{text:L('versions')})]),
        data.items.length?null:h('div',{style:'font-size:12px;color:var(--n4)',text:L('none')})
      ].concat(data.items.map(function(it){return itemCard(box,it,id);})).concat([
        data.items.some(function(it){return it.may_approve;})?field(L('reason'),input('decision-reason')):null,
        data.may_create?form(box,data):null
      ]));
      fill(box,[h('div',{cls:'chd'},[h('span',{cls:'cht',text:L('title')})]),body]);
      if(message)note(box,message,false);
    }catch(e){fill(box,[h('div',{cls:'cbody',name:'note',text:errText(e)})]);}
  }
  window.AresMandateFeeAgreement={render:render};
  if(typeof window.go==='function'&&!window.go.__mfaHooked){
    var original=window.go;
    var wrapped=async function(p,b){var out=await original.apply(this,arguments);if(p==='sd')render();return out;};
    wrapped.__mfaHooked=true;
    window.go=wrapped;
  }
})();
