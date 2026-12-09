async function openTeam(){ try{ om('m-team'); }catch(e){} await teamRender(); }
async function teamRender(){
  var body=document.getElementById('m-team-body'); if(!body)return;
  body.innerHTML='<div style="font-size:12px;color:var(--n5)">Lädt…</div>';
  var users=[];
  try{ users=await API.get('/users'); }
  catch(e){ body.innerHTML='<div style="font-size:12px;color:var(--neg);line-height:1.6">Mitarbeiterliste nicht verfügbar: '+escapeHtml(String(e.detail||e.message||e).slice(0,160))+'</div>'; return; }
  // 2026-08-09 (Roadmap #24-Rest): Soft-Limit-Warnung VOR dem harten 409-Block
  // beim Anlegen/Einladen (services/quota.py::assert_within_quota). Best-effort
  // -- schlaegt /tenants/me fehl, zeigt die Mitarbeiterliste trotzdem normal.
  var tenantInfo=null;
  try{ tenantInfo=await API.get('/tenants/me'); }catch(e){}
  var quotaBar='';
  if(tenantInfo&&Number(tenantInfo.max_users||0)>0){
    var qCur=Number(tenantInfo.current_users||0), qLim=Number(tenantInfo.max_users||0);
    var qPct=Math.min(100,Math.round(qCur/qLim*100));
    var qAtLimit=qCur>=qLim, qWarn=!qAtLimit&&(qCur/qLim)>=0.8;
    var qColor=qAtLimit?'var(--neg)':(qWarn?'var(--warn)':'var(--pos)');
    quotaBar='<div style="margin-bottom:10px;padding:8px 10px;border:1px solid var(--b1);border-radius:6px"><div style="display:flex;justify-content:space-between;gap:12px;align-items:center;margin-bottom:4px"><div style="font-size:12px;text-transform:uppercase;letter-spacing:0.06em;color:var(--n4)">Mitarbeiter-Lizenzen</div><div style="font-size:12px;color:'+qColor+'">'+qCur+' / '+qLim+'</div></div><div style="height:8px;background:var(--bg2);border-radius:999px;overflow:hidden"><div style="width:'+qPct+'%;height:100%;background:'+qColor+'"></div></div>'
      +(qAtLimit?'<div style="font-size:12px;color:var(--neg);margin-top:4px">Limit erreicht — weitere Mitarbeiter können erst nach Erhöhung durch den Operator angelegt werden.</div>'
        :(qWarn?'<div style="font-size:12px;color:var(--warn);margin-top:4px">Fast ausgeschöpft — bitte bei Bedarf frühzeitig den Operator kontaktieren.</div>':''))
      +'</div>';
  }
  function roleLabel(r){ return r==='admin'?'Firmen-Admin':(r==='advisor'?'Berater':(r==='readonly'?'Nur-Lesen':escapeHtml(r||'')))}
  var rows=(users||[]).map(function(u){
    var pend = u.invite_pending ? ' <span style="color:var(--g4)">· Einladung offen</span>' : '';
    var twofa = u.totp_enabled ? ' <span style="color:var(--pos)" title="2FA aktiv">&#128274;</span>' : '';
    var actions = u.invite_pending
      ? '<div style="margin-top:2px"><button class="btn" style="font-size:12px;padding:2px 6px;margin-right:4px" onclick="teamResend(\''+escapeHtml(u.id)+'\')">Erneut senden</button><button class="btn" style="font-size:12px;padding:2px 6px" onclick="teamRevoke(\''+escapeHtml(u.id)+'\')">Zurückziehen</button></div>'
      : '';
    return '<div style="padding:5px 0;border-bottom:1px solid var(--b1);font-size:12px"><div style="display:flex;justify-content:space-between"><span>'+escapeHtml(u.full_name||u.username||'')+twofa+' <span style="color:var(--n4)">('+escapeHtml(u.username||'')+')</span>'+pend+'</span><span style="color:var(--n4)">'+roleLabel(u.role)+(u.is_active?'':' · inaktiv')+'</span></div>'+actions+'</div>';
  }).join('')||'<div style="font-size:12px;color:var(--n4)">Noch keine Mitarbeiter.</div>';
  var inp='width:100%;box-sizing:border-box;padding:7px 9px;border:1px solid var(--b1);border-radius:6px;font-size:12px;margin-bottom:6px';
  body.innerHTML=''
   +quotaBar
   +'<div style="font-size:12px;text-transform:uppercase;letter-spacing:0.06em;color:var(--n4);margin-bottom:4px">Mitarbeiter ('+(users||[]).length+')</div>'
   +'<div style="margin-bottom:12px">'+rows+'</div>'
   +'<div style="border-top:1px solid var(--b1);padding-top:10px">'
   +'<div style="font-size:12px;text-transform:uppercase;letter-spacing:0.06em;color:var(--n4);margin-bottom:6px">Neuen Mitarbeiter einladen</div>'
   +'<input id="team-name" placeholder="Voller Name" style="'+inp+'">'
   +'<input id="team-user" placeholder="Benutzername" style="'+inp+'">'
   +'<input id="team-email" type="email" placeholder="E-Mail (optional — für direkten Versand)" style="'+inp+'">'
   +'<select id="team-role" style="'+inp+'"><option value="advisor">Berater</option><option value="admin">Firmen-Admin</option><option value="portfolio_management">Portfolio Management</option><option value="readonly">Nur-Lesen</option></select>'
   +'<button class="btn-p" style="width:100%" onclick="teamInvite()">Einladungslink erzeugen</button></div>'
   +'<div id="team-invite-box" style="display:none;margin-top:10px;padding:8px 10px;border:1px solid var(--g4);border-radius:6px;background:rgba(201,168,76,0.07)"><div style="font-size:10px;text-transform:uppercase;letter-spacing:0.06em;color:var(--n4);margin-bottom:4px">Einladungslink (einmalig kopieren · 7 Tage gültig)</div><div id="team-invite-link" style="font-family:ui-monospace,Menlo,Consolas,monospace;font-size:10px;word-break:break-all;color:var(--g3);margin-bottom:6px"></div><button class="btn" style="width:100%" onclick="teamCopyInvite()">Link kopieren</button></div>'
   +'<div id="team-msg" style="font-size:12px;min-height:14px;margin-top:8px"></div>';
}
function teamMsg(t,ok){var m=document.getElementById('team-msg');if(m){m.style.color=ok?'var(--pos)':'var(--neg)';m.textContent=t;}}
async function teamInvite(){
  var full=(document.getElementById('team-name')||{}).value;
  var user=(document.getElementById('team-user')||{}).value;
  var email=(document.getElementById('team-email')||{}).value;
  var role=(document.getElementById('team-role')||{}).value||'advisor';
  if(!String(user||'').trim()||!String(full||'').trim()){ teamMsg('Name und Benutzername nötig.',false); return; }
  try{
    var payload={username:String(user||'').trim(),full_name:String(full||'').trim(),role:role};
    if(String(email||'').trim()) payload.email=String(email||'').trim();
    var inv=await API.post('/users/invite',payload);
    var link=_teamLinkFromToken(inv.invite_token);
    window.__lastTeamInviteLink=link;
    var box=document.getElementById('team-invite-box'); var lk=document.getElementById('team-invite-link');
    if(lk)lk.textContent=link; if(box)box.style.display='';
    teamMsg(inv.email_sent ? 'Einladung per E-Mail gesendet. (Link zur Sicherheit unten kopierbar.)' : 'Einladung erzeugt — Link an den Mitarbeiter senden.', true);
    await teamRender();
    var lk2=document.getElementById('team-invite-link'), box2=document.getElementById('team-invite-box');
    if(lk2)lk2.textContent=link; if(box2)box2.style.display='';
  }catch(e){ teamMsg('Fehler: '+String(e.detail||e.message||e).slice(0,150),false); }
}
function teamCopyInvite(){
  var link=window.__lastTeamInviteLink||''; if(!link)return;
  try{ navigator.clipboard.writeText(link).then(function(){teamMsg('Link kopiert.',true);},function(){teamMsg('Kopieren nicht möglich — manuell markieren.',false);}); }
  catch(e){ teamMsg('Kopieren nicht möglich — manuell markieren.',false); }
}
function _teamLinkFromToken(tok){
  var base=(window.location&&(window.location.protocol==='http:'||window.location.protocol==='https:'))
    ? window.location.origin+'/app/ares.html' : '<HOST>/app/ares.html';
  return base+'?invite='+encodeURIComponent(tok);
}
async function teamResend(uid){
  try{
    var inv=await API.post('/users/'+encodeURIComponent(uid)+'/invite/resend',{});
    var link=_teamLinkFromToken(inv.invite_token); window.__lastTeamInviteLink=link;
    await teamRender();
    var lk=document.getElementById('team-invite-link'), box=document.getElementById('team-invite-box');
    if(lk)lk.textContent=link; if(box)box.style.display='';
    teamMsg(inv.email_sent ? 'Neue Einladung per E-Mail gesendet (alter Link ist ungültig).' : 'Neue Einladung erzeugt — alten Link verwerfen, neuen senden.',true);
  }catch(e){ teamMsg('Fehler: '+String(e.detail||e.message||e).slice(0,150),false); }
}
async function teamRevoke(uid){
  try{
    await API.fetch('/users/'+encodeURIComponent(uid)+'/invite',{method:'DELETE'});
    teamMsg('Einladung zurückgezogen.',true);
    await teamRender();
  }catch(e){ teamMsg('Fehler: '+String(e.detail||e.message||e).slice(0,150),false); }
}
