function _set2faCloseVisible(visible){
  // ✕ verstecken UND Backdrop-Close sperren (dataset.locked), sonst wäre das
  // Pflicht-Gate per Klick auf den Hintergrund umgehbar.
  try{ var mx=document.querySelector('#m-2fa .mx'); if(mx) mx.style.display = visible ? '' : 'none'; }catch(e){}
  try{ var ov=document.getElementById('m-2fa'); if(ov){ if(visible){ delete ov.dataset.locked; } else { ov.dataset.locked='1'; } } }catch(e){}
}
// E1 (2026-06-14): Pflicht-2FA-Gate — required && !enabled -> erzwungenes Setup
// (✕ versteckt, nur per Aktivierung verlassbar). Sonst (extern, optional) Nudge.
async function enforce2faGate(){
  try{
    var st=await API.get('/auth/2fa/status');
    if(!st || st.enabled) return;
    if(st.required){ open2faSetup(true); }
    else if(window.location && (window.location.protocol==='https:'||window.location.protocol==='http:')){ open2faSetup(false); }
  }catch(e){}
}
// REVIEW-CALENDAR-001 (Kontrollrunde 2026-09-24): Outlook-Kalenderabo fuer
// faellige/bald faellige Review-Trigger. Kein Microsoft-Graph/OAuth noetig --
// Outlook abonniert eine .ics-Feed-URL und aktualisiert sie selbststaendig
// periodisch. Kostenlos, keine externe Kontoregistrierung erforderlich.
async function openCalendarFeedSetup(){
  try{ om('m-cal-feed'); }catch(e){}
  renderCalendarFeedIntro();
}
function renderCalendarFeedIntro(){
  var body=document.getElementById('m-cal-feed-body'); if(!body)return;
  body.innerHTML=''
   +'<div style="font-size:11px;color:var(--n6);line-height:1.6;margin-bottom:12px">Erzeugt eine persönliche Kalender-Adresse mit Ihren fälligen/ausgelösten Review-Terminen (Jahresreview, Bandbreiten-/Ereignis-Trigger). Outlook ruft diese Adresse danach selbstständig alle paar Stunden ab und zeigt neue/verschobene Termine automatisch an — inkl. Erinnerung 14 Tage vor Fälligkeit. Kostenlos, keine Microsoft-Kontoregistrierung nötig.</div>'
   +'<button class="btn-p" style="width:100%" x-click="doGenerateCalendarFeedToken()">Kalender-Adresse erzeugen</button>';
}
async function doGenerateCalendarFeedToken(){
  var body=document.getElementById('m-cal-feed-body'); if(!body)return;
  body.innerHTML='<div style="font-size:12px;color:var(--n5)">Erzeuge…</div>';
  try{
    var res=await API.post('/me/calendar-feed-token',{});
    var base=await API.baseUrl();
    var url=String(base||'').replace(/\/+$/,'')+res.feed_path;
    renderCalendarFeedUrl(url);
  }catch(e){
    body.innerHTML='<div style="font-size:12px;color:var(--neg)">Fehler: '+escapeHtml(String(e.detail||e.message||e).slice(0,140))+'</div>';
  }
}
function renderCalendarFeedUrl(url){
  var body=document.getElementById('m-cal-feed-body'); if(!body)return;
  window.__calFeedUrl=url;
  body.innerHTML=''
   +'<div style="font-size:12px;color:var(--pos);margin-bottom:8px">&#10003; Kalender-Adresse erzeugt.</div>'
   +'<div style="display:flex;gap:6px;align-items:stretch;margin-bottom:4px"><div style="flex:1;font-family:ui-monospace,Menlo,Consolas,monospace;font-size:12px;background:var(--bg);border:1px solid var(--b1);border-radius:6px;padding:8px 10px;word-break:break-all">'+escapeHtml(url)+'</div><button class="btn" type="button" style="font-size:12px;white-space:nowrap" x-click="doCopyCalendarFeedUrl()">Kopieren</button></div>'
   +'<div id="m-cal-feed-copymsg" style="font-size:12px;min-height:12px;margin-bottom:10px;color:var(--n4)"></div>'
   +'<div style="font-size:12px;color:var(--n6);line-height:1.7;background:var(--bg);border:1px solid var(--b1);border-radius:6px;padding:10px 12px;margin-bottom:12px">In Outlook: <b>Kalender</b> &rarr; <b>Kalender hinzufügen</b> &rarr; <b>Aus dem Internet abonnieren</b> &rarr; obige Adresse einfügen. Die Ares-App muss beim Abruf laufen (lokaler Server) — läuft sie nicht, behält Outlook einfach den zuletzt abgerufenen Stand.</div>'
   +'<div style="font-size:12px;color:var(--n4);line-height:1.6;margin-bottom:10px">Die Adresse enthält ein persönliches Geheimnis — nicht weitergeben. Bei Verdacht auf Missbrauch neu erzeugen (invalidiert die alte Adresse sofort).</div>'
   +'<div style="display:flex;gap:6px"><button class="btn" style="flex:1" x-click="doGenerateCalendarFeedToken()">Neu erzeugen</button><button class="btn" style="flex:1;color:var(--neg)" x-click="doRevokeCalendarFeedToken()">Widerrufen</button></div>';
}
function doCopyCalendarFeedUrl(){
  var url=String(window.__calFeedUrl||''); if(!url)return;
  var msg=document.getElementById('m-cal-feed-copymsg');
  try{ navigator.clipboard.writeText(url).then(
    function(){ if(msg){msg.style.color='var(--pos)';msg.textContent='Adresse kopiert.';} },
    function(){ if(msg){msg.style.color='var(--neg)';msg.textContent='Kopieren nicht möglich — manuell markieren.';} }); }
  catch(e){ if(msg){msg.style.color='var(--neg)';msg.textContent='Kopieren nicht möglich — manuell markieren.';} }
}
async function doRevokeCalendarFeedToken(){
  var body=document.getElementById('m-cal-feed-body'); if(!body)return;
  try{
    await API.delete('/me/calendar-feed-token');
    window.__calFeedUrl=null;
    renderCalendarFeedIntro();
  }catch(e){
    body.innerHTML='<div style="font-size:12px;color:var(--neg)">Fehler: '+escapeHtml(String(e.detail||e.message||e).slice(0,140))+'</div>';
  }
}
async function open2faSetup(forced){
  window.__force2fa = !!forced;
  try{ om('m-2fa'); }catch(e){}
  _set2faCloseVisible(!forced);
  var body=document.getElementById('m-2fa-body');
  if(body)body.innerHTML='<div style="font-size:12px;color:var(--n5)">Lädt…</div>';
  try{
    var st=await API.get('/auth/2fa/status');
    if(st&&st.enabled){ window.__force2fa=false; _set2faCloseVisible(true); render2faEnabled(); return; }
    var setup=await API.post('/auth/2fa/setup',{});
    render2faSetup(setup.secret,setup.otpauth_uri,!!forced,setup.qr_svg);
  }catch(e){ if(body)body.innerHTML='<div style="font-size:12px;color:var(--neg)">Fehler: '+escapeHtml(String(e.detail||e.message||e).slice(0,140))+'</div>'; }
}
function do2faCopySecret(){
  var sec=String(window.__2faSecret||''); if(!sec)return;
  var msg=document.getElementById('m-2fa-copymsg');
  try{ navigator.clipboard.writeText(sec).then(
    function(){ if(msg){msg.style.color='var(--pos)';msg.textContent='Secret kopiert.';} },
    function(){ if(msg){msg.style.color='var(--neg)';msg.textContent='Kopieren nicht möglich — manuell markieren.';} }); }
  catch(e){ if(msg){msg.style.color='var(--neg)';msg.textContent='Kopieren nicht möglich — manuell markieren.';} }
}
function render2faSetup(secret,uri,forced,qrSvg){
  var body=document.getElementById('m-2fa-body'); if(!body)return;
  window.__2faSecret=secret;
  var qrBlock = qrSvg
    ? '<div style="text-align:center;margin-bottom:12px"><img src="'+escapeHtml(qrSvg)+'" alt="2FA QR-Code" width="180" height="180" style="background:#fff;border:1px solid var(--b1);border-radius:8px;padding:8px"><div style="font-size:12px;color:var(--n4);margin-top:6px">QR scannen oder Secret manuell eintragen</div></div>'
    : '';
  body.innerHTML=''
   +(forced?'<div style="font-size:12px;color:var(--neg);line-height:1.6;margin-bottom:10px;background:rgba(220,60,60,0.08);border:1px solid var(--neg);border-radius:6px;padding:8px 10px">Für den externen Zugriff ist Zwei-Faktor-Authentifizierung <b>verpflichtend</b>. Bitte jetzt einrichten — dieser Schritt kann nicht übersprungen werden.</div>':'')
   +'<div style="font-size:12px;color:var(--n6);line-height:1.6;margin-bottom:10px">Scannen Sie den QR-Code mit Ihrer Authenticator-App (Google/Microsoft Authenticator) — oder tragen Sie das Secret manuell ein — und bestätigen Sie mit dem 6-stelligen Code.</div>'
   +qrBlock
   +'<div style="font-size:12px;text-transform:uppercase;letter-spacing:0.06em;color:var(--n4);margin-bottom:2px">Secret</div>'
   +'<div style="display:flex;gap:6px;align-items:stretch;margin-bottom:4px"><div style="flex:1;font-family:ui-monospace,Menlo,Consolas,monospace;font-size:14px;letter-spacing:2px;background:var(--bg);border:1px solid var(--b1);border-radius:6px;padding:8px 10px;word-break:break-all">'+escapeHtml(secret)+'</div><button class="btn" type="button" style="font-size:12px;white-space:nowrap" x-click="do2faCopySecret()" title="Secret in die Zwischenablage kopieren">Kopieren</button></div>'
   +'<div id="m-2fa-copymsg" style="font-size:12px;min-height:12px;margin-bottom:8px;color:var(--n4)"></div>'
   +'<div style="font-size:12px;color:var(--n4);margin-bottom:10px;word-break:break-all">otpauth: '+escapeHtml(uri)+'</div>'
   +'<label style="font-size:12px;color:var(--n4);display:block;margin-bottom:4px">Code aus der App</label>'
   +'<input id="m-2fa-code" type="text" inputmode="numeric" maxlength="6" placeholder="6-stellig" style="width:100%;box-sizing:border-box;padding:9px 12px;border:1px solid var(--b1);border-radius:6px;font-size:14px;letter-spacing:4px;margin-bottom:6px">'
   +'<div id="m-2fa-msg" style="font-size:12px;color:var(--neg);min-height:14px;margin-bottom:8px"></div>'
   +'<button class="btn-p" x-click="do2faEnable()" style="width:100%">2FA aktivieren</button>';
}
function render2faEnabled(){
  var body=document.getElementById('m-2fa-body'); if(!body)return;
  body.innerHTML=''
   +'<div style="font-size:12px;color:var(--pos);margin-bottom:10px">&#10003; Zwei-Faktor-Authentifizierung ist aktiv.</div>'
   +'<div style="font-size:12px;color:var(--n6);line-height:1.6;margin-bottom:10px">Authenticator verloren? Erzeuge neue Backup-Codes. Zum Deaktivieren einen aktuellen Code aus der App eingeben.</div>'
   +'<button class="btn" style="width:100%;margin-bottom:12px" x-click="do2faRecoveryRegenerate()">Backup-Codes neu erzeugen</button>'
   +'<input id="m-2fa-code" type="text" inputmode="numeric" maxlength="6" placeholder="6-stellig" style="width:100%;box-sizing:border-box;padding:9px 12px;border:1px solid var(--b1);border-radius:6px;font-size:14px;letter-spacing:4px;margin-bottom:6px">'
   +'<div id="m-2fa-msg" style="font-size:12px;color:var(--neg);min-height:14px;margin-bottom:8px"></div>'
   +'<button class="btn" x-click="do2faDisable()" style="width:100%">2FA deaktivieren</button>';
}
// #25: Backup-/Recovery-Codes EINMALIG anzeigen (Klartext kommt nur jetzt vom Server).
function render2faRecoveryCodes(codes, intro){
  var body=document.getElementById('m-2fa-body'); if(!body)return;
  window.__recoveryCodes=(codes||[]).join('\n');
  var list=(codes||[]).map(function(c){return '<div style="font-family:ui-monospace,Menlo,Consolas,monospace;font-size:13px;letter-spacing:1px;background:var(--bg);border:1px solid var(--b1);border-radius:5px;padding:6px 9px;text-align:center">'+escapeHtml(c)+'</div>';}).join('');
  body.innerHTML=''
   +'<div style="font-size:12px;color:var(--pos);line-height:1.6;margin-bottom:10px">&#10003; '+escapeHtml(intro||'')+'</div>'
   +'<div style="display:grid;grid-template-columns:1fr 1fr;gap:6px;margin-bottom:10px">'+list+'</div>'
   +'<div id="m-2fa-copymsg" style="font-size:12px;min-height:12px;margin-bottom:8px;color:var(--n4)"></div>'
   +'<div style="display:flex;gap:6px"><button class="btn" style="flex:1" x-click="do2faCopyRecovery()">Codes kopieren</button><button class="btn-p" style="flex:1" x-click="cm(\'m-2fa\')">Fertig</button></div>';
}
function do2faCopyRecovery(){
  var t=String(window.__recoveryCodes||''); if(!t)return;
  var msg=document.getElementById('m-2fa-copymsg');
  try{ navigator.clipboard.writeText(t).then(
    function(){ if(msg){msg.style.color='var(--pos)';msg.textContent='Codes kopiert.';} },
    function(){ if(msg){msg.style.color='var(--neg)';msg.textContent='Kopieren nicht möglich — manuell notieren.';} }); }
  catch(e){ if(msg){msg.style.color='var(--neg)';msg.textContent='Kopieren nicht möglich — manuell notieren.';} }
}
async function do2faRecoveryRegenerate(){
  var msg=document.getElementById('m-2fa-msg');
  try{ var res=await API.post('/auth/2fa/recovery/regenerate',{}); if(res&&res.recovery_codes){ render2faRecoveryCodes(res.recovery_codes,'Neue Backup-Codes erzeugt — die alten sind jetzt ungültig.'); } }
  catch(e){ if(msg){msg.style.color='var(--neg)';msg.textContent=String(e.detail||e.message||'Fehler');} }
}
async function do2faEnable(){
  var el=document.getElementById('m-2fa-code'); var msg=document.getElementById('m-2fa-msg');
  try{
    var res=await API.post('/auth/2fa/enable',{code:String((el&&el.value)||'').trim()});
    window.__force2fa=false; _set2faCloseVisible(true);
    if(res&&res.recovery_codes&&res.recovery_codes.length){
      render2faRecoveryCodes(res.recovery_codes,'2FA aktiviert. Bewahren Sie diese Backup-Codes sicher auf — falls Sie Ihren Authenticator verlieren, können Sie sich damit anmelden. Jeder Code ist nur EINMAL gültig.');
    } else { render2faEnabled(); }
  }
  catch(e){ if(msg){msg.style.color='var(--neg)';msg.textContent=String(e.detail||e.message||'Code falsch');} }
}
async function do2faDisable(){
  var el=document.getElementById('m-2fa-code'); var msg=document.getElementById('m-2fa-msg');
  try{ await API.post('/auth/2fa/disable',{code:String((el&&el.value)||'').trim()}); if(msg){msg.style.color='var(--pos)';msg.textContent='2FA deaktiviert.';} setTimeout(function(){try{cm('m-2fa');}catch(e){}},700); }
  catch(e){ if(msg){msg.style.color='var(--neg)';msg.textContent=String(e.detail||e.message||'Code falsch');} }
}
