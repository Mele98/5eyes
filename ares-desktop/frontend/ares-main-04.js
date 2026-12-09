async function openProvisioning(){ try{ om('m-prov'); }catch(e){} await provRender(); }
async function provRender(){
  var body=document.getElementById('m-prov-body'); if(!body)return;
  body.innerHTML='<div style="font-size:12px;color:var(--n5)">Lädt…</div>';
  var tenants=[];
  try{ tenants=await API.get('/tenants'); }
  catch(e){ body.innerHTML='<div style="font-size:11px;color:var(--neg);line-height:1.6">Tenant-Verwaltung nicht verfügbar: '+escapeHtml(String(e.detail||e.message||e).slice(0,160))+'<br><br>Benötigt Operator-Rolle <b>super_admin</b> + <b>TENANT_ADMIN_UI_ENABLED=true</b> (Tier-2/Staging).</div>'; return; }
  var opts=(tenants||[]).map(function(t){return '<option value="'+escapeHtml(t.id)+'">'+escapeHtml(t.display_name||t.id)+'</option>';}).join('');
  var rows=(tenants||[]).map(function(t){
    // 2026-08-09 (Live-Playwright-Fund): urspruenglich nur ein statisches
    // Badge -- ein Operator konnte die Freischaltung nach der Erstanlage nur
    // per Rohzugriff auf PUT /tenants/{id} aendern. Jetzt klickbar (super_admin
    // -Kontext, dieselbe Berechtigung wie das Anlegen).
    var vvLicensed=!!t.discretionary_management_licensed;
    var vvBadge='<span style="cursor:pointer;text-decoration:underline dotted;color:'+(vvLicensed?'var(--pos)':'var(--n4)')+'" '
      +'title="'+(vvLicensed?'FINIG-Bewilligung/AO-Anschluss bestätigt — darf Vermögensverwaltungsmandate anlegen. Klicken zum Zurückziehen.':'Keine FINIG-Freischaltung — darf nur Anlageberatung anbieten. Klicken zum Freischalten.')+'" '
      +'onclick="provToggleVvLicense(\''+escapeHtml(t.id)+'\','+(vvLicensed?'true':'false')+')">VV '+(vvLicensed?'✓':'—')+'</span>';
    return '<div style="display:flex;justify-content:space-between;padding:5px 0;border-bottom:1px solid var(--b1);font-size:11px"><span>'+escapeHtml(t.display_name||t.id)+' <span style="color:var(--n4)">('+escapeHtml(t.slug||'')+')</span></span><span style="color:var(--n4)">'+escapeHtml(t.home_jurisdiction||'CH')+' · '+escapeHtml(t.hosting_tier||'')+' · '+escapeHtml(t.license_status||'')+' · '+vvBadge+'</span></div>';
  }).join('')||'<div style="font-size:12px;color:var(--n4)">Noch keine Firmen.</div>';
  var inp='width:100%;box-sizing:border-box;padding:7px 9px;border:1px solid var(--b1);border-radius:6px;font-size:12px;margin-bottom:6px';
  body.innerHTML=''
   +'<div style="font-size:12px;text-transform:uppercase;letter-spacing:0.06em;color:var(--n4);margin-bottom:4px">Firmen ('+(tenants||[]).length+')</div>'
   +'<div style="margin-bottom:12px">'+rows+'</div>'
   +'<div style="border-top:1px solid var(--b1);padding-top:10px;margin-bottom:12px">'
   +'<div style="font-size:12px;text-transform:uppercase;letter-spacing:0.06em;color:var(--n4);margin-bottom:6px">Neue Firma</div>'
   +'<input id="prov-t-name" placeholder="Firmenname" style="'+inp+'">'
   +'<input id="prov-t-slug" placeholder="slug (z.B. firma-a)" style="'+inp+'">'
   +'<select id="prov-t-jurisdiction" style="'+inp+'"><option value="CH">Schweiz (CH)</option><option value="DE">Deutschland (DE)</option></select>'
   +'<div style="display:flex;align-items:flex-start;gap:8px;margin-bottom:10px;padding:8px 9px;border:1px solid var(--b1);border-radius:6px;background:var(--n1)">'
   +'<input type="checkbox" id="prov-t-vv-licensed" style="margin-top:2px">'
   +'<label for="prov-t-vv-licensed" style="font-size:12px;color:var(--n5);line-height:1.5">Firma verfügt über eine <b>FINIG-Bewilligung</b> (Anschluss an eine Aufsichtsorganisation) für diskretionäre Vermögensverwaltung. Nur dann darf sie Mandate mit Typ «Vermögensverwaltung» anlegen — reine Anlageberatung ist immer möglich, unabhängig von dieser Bestätigung.</label>'
   +'</div>'
   +'<button class="btn-p" style="width:100%" onclick="provCreateTenant()">Firma anlegen</button></div>'
   +'<div style="border-top:1px solid var(--b1);padding-top:10px">'
   +'<div style="font-size:12px;text-transform:uppercase;letter-spacing:0.06em;color:var(--n4);margin-bottom:6px">Neuer Mitarbeiter</div>'
   +'<select id="prov-u-tenant" style="'+inp+'"><option value="">— Firma wählen —</option>'+opts+'</select>'
   +'<input id="prov-u-name" placeholder="Voller Name" style="'+inp+'">'
   +'<input id="prov-u-user" placeholder="Benutzername" style="'+inp+'">'
   +'<input id="prov-u-email" type="email" placeholder="E-Mail (optional — für direkten Versand)" style="'+inp+'">'
   +'<input id="prov-u-pw" type="password" placeholder="Initial-Passwort (optional, min. 10 Zeichen)" style="'+inp+'">'
   +'<select id="prov-u-role" style="'+inp+'"><option value="advisor">Berater</option><option value="admin">Firmen-Admin</option></select>'
   +'<div style="display:flex;gap:6px"><button class="btn-p" style="flex:1" onclick="provCreateEmployee()">Mit Initial-Passwort anlegen</button>'
   +'<button class="btn" style="flex:1" onclick="provInviteEmployee()" title="Account ohne Passwort — Mitarbeiter setzt es selbst per Link">Einladungslink erzeugen</button></div></div>'
   +'<div id="prov-invite-box" style="display:none;margin-top:10px;padding:8px 10px;border:1px solid var(--g4);border-radius:6px;background:rgba(201,168,76,0.07)"><div style="font-size:12px;text-transform:uppercase;letter-spacing:0.06em;color:var(--n4);margin-bottom:4px">Einladungslink (einmalig kopieren)</div><div id="prov-invite-link" style="font-family:ui-monospace,Menlo,Consolas,monospace;font-size:12px;word-break:break-all;color:var(--g3);margin-bottom:6px"></div><button class="btn" style="width:100%" onclick="provCopyInvite()">Link kopieren</button></div>'
   +'<div id="prov-msg" style="font-size:12px;min-height:14px;margin-top:8px"></div>';
}
function provMsg(t,ok){var m=document.getElementById('prov-msg');if(m){m.style.color=ok?'var(--pos)':'var(--neg)';m.textContent=t;}}
async function provToggleVvLicense(tenantId,currentlyLicensed){
  var next=!currentlyLicensed;
  var verb=next?'freischalten':'zurückziehen';
  if(!(await uiConfirm('FINIG-Freischaltung für diese Firma '+verb+'? Betrifft alle künftigen Vermögensverwaltungsmandate dieser Firma.')))return;
  try{
    await API.put('/tenants/'+encodeURIComponent(tenantId),{discretionary_management_licensed:next});
    await provRender();
    provMsg(next?'FINIG-Freischaltung erteilt.':'FINIG-Freischaltung zurückgezogen.',true);
  }catch(e){ provMsg('Fehler: '+String(e.detail||e.message||e).slice(0,150),false); }
}
async function provCreateTenant(){
  var n=(document.getElementById('prov-t-name')||{}).value, s=(document.getElementById('prov-t-slug')||{}).value;
  var jur=(document.getElementById('prov-t-jurisdiction')||{}).value||'CH';
  var vvLicensed=!!(document.getElementById('prov-t-vv-licensed')||{}).checked;
  // 2026-08-09 (Live-Playwright-Fund): provRender() baut #m-prov-body und
  // damit #prov-msg komplett neu -- ein provMsg()-Aufruf VOR dem Re-Render
  // wird sofort durch den frischen (leeren) #prov-msg ueberschrieben und war
  // fuer den Operator nie sichtbar. Reihenfolge daher: erst neu rendern, dann
  // die Erfolgsmeldung in den NEUEN DOM schreiben.
  try{ await API.post('/tenants',{display_name:String(n||'').trim(),slug:String(s||'').trim(),home_jurisdiction:jur,discretionary_management_licensed:vvLicensed}); await provRender(); provMsg('Firma angelegt.',true); }
  catch(e){ provMsg('Fehler: '+String(e.detail||e.message||e).slice(0,150),false); }
}
async function provCreateEmployee(){
  var tid=(document.getElementById('prov-u-tenant')||{}).value;
  if(!tid){ provMsg('Bitte Firma wählen.',false); return; }
  var full=(document.getElementById('prov-u-name')||{}).value;
  var user=(document.getElementById('prov-u-user')||{}).value;
  var pw=(document.getElementById('prov-u-pw')||{}).value;
  var role=(document.getElementById('prov-u-role')||{}).value||'advisor';
  try{
    var created=await API.post('/users',{username:String(user||'').trim(),password:String(pw||''),full_name:String(full||'').trim(),role:role,tenant_id:tid});
    await API.fetch('/tenants/'+encodeURIComponent(tid)+'/users/'+encodeURIComponent(created.id)+'/assign',{method:'PUT'});
    // 2026-08-09 (Live-Playwright-Fund): siehe Kommentar in provCreateTenant()
    // -- erst rendern, dann die Meldung in den neuen DOM schreiben, sonst
    // loescht provRender() sie sofort wieder.
    await provRender();
    provMsg('Mitarbeiter angelegt & Firma zugewiesen.',true);
  }catch(e){ provMsg('Fehler: '+String(e.detail||e.message||e).slice(0,150),false); }
}
// E1 (2026-06-14): Onboarding per Einladungslink — Account ohne Passwort,
// Mitarbeiter setzt es selbst. Tenant wie bei provCreateEmployee zugewiesen.
async function provInviteEmployee(){
  var tid=(document.getElementById('prov-u-tenant')||{}).value;
  if(!tid){ provMsg('Bitte Firma wählen.',false); return; }
  var full=(document.getElementById('prov-u-name')||{}).value;
  var user=(document.getElementById('prov-u-user')||{}).value;
  var email=(document.getElementById('prov-u-email')||{}).value;
  var role=(document.getElementById('prov-u-role')||{}).value||'advisor';
  if(!String(user||'').trim()||!String(full||'').trim()){ provMsg('Name und Benutzername nötig.',false); return; }
  try{
    var payload={username:String(user||'').trim(),full_name:String(full||'').trim(),role:role,tenant_id:tid};
    if(String(email||'').trim()) payload.email=String(email||'').trim();
    var inv=await API.post('/users/invite',payload);
    try{ await API.fetch('/tenants/'+encodeURIComponent(tid)+'/users/'+encodeURIComponent(inv.user_id)+'/assign',{method:'PUT'}); }catch(_a){}
    var base=(window.location&&(window.location.protocol==='http:'||window.location.protocol==='https:'))
      ? window.location.origin+'/app/ares.html' : '<HOST>/app/ares.html';
    var link=base+'?invite='+encodeURIComponent(inv.invite_token);
    window.__lastInviteLink=link;
    var box=document.getElementById('prov-invite-box'); var lk=document.getElementById('prov-invite-link');
    if(lk)lk.textContent=link; if(box)box.style.display='';
    provMsg(inv.email_sent ? 'Einladung per E-Mail gesendet (Link unten zur Sicherheit kopierbar, 7 Tage gültig).' : 'Einladung erzeugt — Link an den Mitarbeiter senden (gültig 7 Tage).',true);
  }catch(e){ provMsg('Fehler: '+String(e.detail||e.message||e).slice(0,150),false); }
}
function provCopyInvite(){
  var link=window.__lastInviteLink||''; if(!link)return;
  try{ navigator.clipboard.writeText(link).then(function(){provMsg('Link kopiert.',true);},function(){provMsg('Kopieren nicht möglich — manuell markieren.',false);}); }
  catch(e){ provMsg('Kopieren nicht möglich — manuell markieren.',false); }
}
