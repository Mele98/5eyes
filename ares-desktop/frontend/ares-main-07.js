function _getQueryParam(name){
  try{ return new URLSearchParams(window.location.search).get(name); }catch(e){ return null; }
}
async function checkInviteParam(){
  var token=_getQueryParam('invite');
  if(!token) return false;
  try{ om('m-invite'); }catch(e){}
  var body=document.getElementById('m-invite-body');
  try{
    var info=await API.get('/auth/invite/'+encodeURIComponent(token));
    if(body)body.innerHTML=''
     +'<div style="font-size:12px;color:var(--n6);line-height:1.6;margin-bottom:12px">Willkommen, <b>'+escapeHtml(info.full_name||'')+'</b>. Setzen Sie jetzt Ihr Passwort (mindestens 10 Zeichen), um Ihr Konto <b>'+escapeHtml(info.username||'')+'</b> zu aktivieren. Danach richten Sie die Zwei-Faktor-Authentifizierung ein.</div>'
     +'<input id="inv-pw" type="password" placeholder="Passwort" style="width:100%;box-sizing:border-box;padding:9px 12px;border:1px solid var(--b1);border-radius:6px;font-size:13px;margin-bottom:6px">'
     +'<input id="inv-pw2" type="password" placeholder="Bestätigen" style="width:100%;box-sizing:border-box;padding:9px 12px;border:1px solid var(--b1);border-radius:6px;font-size:13px;margin-bottom:6px">'
     +'<div id="inv-msg" style="font-size:12px;color:var(--neg);min-height:14px;margin-bottom:8px"></div>'
     +'<button class="btn-p" style="width:100%" x-click="doInviteAccept()">Konto aktivieren</button>';
  }catch(e){
    var det=String(e.detail||e.message||e);
    if(body)body.innerHTML='<div style="font-size:12px;color:var(--neg);line-height:1.6">Dieser Einladungslink ist ungültig oder abgelaufen.<br><span style="font-size:12px;color:var(--n4)">'+escapeHtml(det.slice(0,140))+'</span></div><button class="btn" style="width:100%;margin-top:10px" x-click="dismissInvite()">Zum Login</button>';
  }
  window.__inviteToken=token;
  return true;
}
function _stripInviteParam(){
  try{ var u=new URL(window.location.href); u.searchParams.delete('invite'); window.history.replaceState({},document.title,u.pathname+u.search+u.hash); }catch(e){}
}
function dismissInvite(){ try{cm('m-invite');}catch(e){} _stripInviteParam(); try{ if(typeof showLogin==='function') showLogin(''); }catch(e){} }
async function doInviteAccept(){
  var p=document.getElementById('inv-pw'), p2=document.getElementById('inv-pw2'), msg=document.getElementById('inv-msg');
  var pw=String((p&&p.value)||''), pw2=String((p2&&p2.value)||'');
  if(pw.length<10){ if(msg){msg.style.color='var(--neg)';msg.textContent='Mindestens 10 Zeichen.';} return; }
  if(pw!==pw2){ if(msg){msg.style.color='var(--neg)';msg.textContent='Passwörter stimmen nicht überein.';} return; }
  try{
    var res=await API.post('/auth/invite/accept',{token:window.__inviteToken,password:pw});
    if(res&&res.access_token){ await API.setToken(res.access_token); await API.setRefreshToken(res.refresh_token||null); }
    if(res&&res.user){ currentUser=res.user; }
    currentTenantDefaultPresentationMode=(res&&res.tenant_default_presentation_mode)||null;
    _stripInviteParam();
    try{cm('m-invite');}catch(e){}
    try{ if(typeof hideLogin==='function') hideLogin(); }catch(e){}
    try{ await initApp(); }catch(e){ console.error('[ares] invite post-init failed:',e); }
    // Frisch aktivierter Account hat kein 2FA -> Hard-Gate erzwingt Enrollment.
    try{ await enforce2faGate(); }catch(e){}
  }catch(e){ if(msg){msg.style.color='var(--neg)';msg.textContent=String(e.detail||e.message||'Aktivierung fehlgeschlagen');} }
}
// #27: Self-Service Passwort-Reset (Frontend). Backend: /auth/password-reset/{request,confirm}.
function _stripResetParam(){
  try{ var u=new URL(window.location.href); u.searchParams.delete('reset'); window.history.replaceState({},document.title,u.pathname+u.search+u.hash); }catch(e){}
}
function dismissReset(){ try{cm('m-reset');}catch(e){} _stripResetParam(); }
function openResetRequest(){
  try{ om('m-reset'); }catch(e){}
  var body=document.getElementById('m-reset-body'); if(!body)return;
  body.innerHTML=''
   +'<div style="font-size:12px;color:var(--n6);line-height:1.6;margin-bottom:12px">Geben Sie Ihren Benutzernamen oder Ihre E-Mail-Adresse ein. Falls ein Konto existiert, senden wir einen Link zum Zurücksetzen (gültig 2 Stunden).</div>'
   +'<input id="rst-ident" type="text" placeholder="Benutzername oder E-Mail" style="width:100%;box-sizing:border-box;padding:9px 12px;border:1px solid var(--b1);border-radius:6px;font-size:13px;margin-bottom:6px">'
   +'<div id="rst-msg" style="font-size:12px;color:var(--n5);min-height:14px;margin-bottom:8px"></div>'
   +'<button class="btn-p" style="width:100%" x-click="doResetRequest()">Link anfordern</button>';
}
async function doResetRequest(){
  var el=document.getElementById('rst-ident'), msg=document.getElementById('rst-msg');
  var ident=String((el&&el.value)||'').trim();
  if(!ident){ if(msg){msg.style.color='var(--neg)';msg.textContent='Bitte Benutzername oder E-Mail eingeben.';} return; }
  var generic='Falls ein Konto existiert, wurde eine Reset-Anleitung an die hinterlegte E-Mail gesendet.';
  try{
    var payload = ident.indexOf('@')>=0 ? {email:ident} : {username:ident};
    var res=await API.post('/auth/password-reset/request', payload);
    if(msg){msg.style.color='var(--pos)';msg.textContent=(res&&res.message)||generic;}
  }catch(e){ if(msg){msg.style.color='var(--pos)';msg.textContent=generic;} }
}
async function checkResetParam(){
  var token=_getQueryParam('reset');
  if(!token) return false;
  window.__resetToken=token;
  try{ om('m-reset'); }catch(e){}
  var body=document.getElementById('m-reset-body'); if(!body)return true;
  body.innerHTML=''
   +'<div style="font-size:12px;color:var(--n6);line-height:1.6;margin-bottom:12px">Setzen Sie jetzt Ihr neues Passwort (mindestens 10 Zeichen).</div>'
   +'<input id="rst-pw" type="password" placeholder="Neues Passwort" style="width:100%;box-sizing:border-box;padding:9px 12px;border:1px solid var(--b1);border-radius:6px;font-size:13px;margin-bottom:6px">'
   +'<input id="rst-pw2" type="password" placeholder="Bestätigen" style="width:100%;box-sizing:border-box;padding:9px 12px;border:1px solid var(--b1);border-radius:6px;font-size:13px;margin-bottom:6px">'
   +'<div id="rst-msg" style="font-size:12px;color:var(--neg);min-height:14px;margin-bottom:8px"></div>'
   +'<button class="btn-p" style="width:100%" x-click="doResetConfirm()">Passwort setzen</button>';
  return true;
}
async function doResetConfirm(){
  var p=document.getElementById('rst-pw'), p2=document.getElementById('rst-pw2'), msg=document.getElementById('rst-msg');
  var pw=String((p&&p.value)||''), pw2=String((p2&&p2.value)||'');
  if(pw.length<10){ if(msg){msg.style.color='var(--neg)';msg.textContent='Mindestens 10 Zeichen.';} return; }
  if(pw!==pw2){ if(msg){msg.style.color='var(--neg)';msg.textContent='Passwörter stimmen nicht überein.';} return; }
  try{
    await API.post('/auth/password-reset/confirm',{token:window.__resetToken,new_password:pw});
    if(msg){msg.style.color='var(--pos)';msg.textContent='Passwort gesetzt. Sie können sich jetzt anmelden.';}
    _stripResetParam();
    setTimeout(function(){ try{cm('m-reset');}catch(e){} try{ if(typeof showLogin==='function') showLogin(''); }catch(e){} },1300);
  }catch(e){ if(msg){msg.style.color='var(--neg)';msg.textContent=String(e.detail||e.message||'Reset fehlgeschlagen');} }
}
