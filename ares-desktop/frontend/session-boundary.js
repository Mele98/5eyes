// H9 Nachtrag (N-892-02, Vertragskriterium 7 Mandats-/Tenantreinheit):
// Sitzungsgrenze. Beim Abmelden und bei der Anmeldung eines ANDEREN Benutzers
// darf kein mandatsbezogener Zustand der vorigen Sitzung (Mandant, Strategie-/
// Stale-Status, Grafiken, Kacheln, Banner, Entwuerfe im DOM) sichtbar bleiben.
// Statt jede Ansicht einzeln zurueckzusetzen (fehleranfaellig, die Maske hat
// hunderte mandatsbezogene Felder) wird die Seite neu geladen: das ist
// beweisbar derselbe Zustand wie ein frischer Start. Die Tokens sind vorher
// geraeumt (Logout) bzw. bereits fuer den neuen Benutzer gesetzt (Wechsel) --
// der Start fuehrt dann zur Anmeldung bzw. laedt erst danach die Daten des
// neuen Benutzers. Das Intro laeuft je Sitzung nur einmal (sessionStorage).
// Ausgelagerter Monolith-Teil (Bundle, Budget, Verbots-Guards).
var aresSessionPrincipal=null;
function aresPrincipalKey(user){
  if(!user)return null;
  var id=String(user.id||user.username||'');
  if(!id)return null;
  return id+'|'+String(user.tenant_id==null?'main':user.tenant_id);
}
function markAresSessionPrincipal(user){
  aresSessionPrincipal=aresPrincipalKey(user);
}
function aresSessionPrincipalChanged(user){
  var key=aresPrincipalKey(user);
  return !!(aresSessionPrincipal&&key&&key!==aresSessionPrincipal);
}
var aresSessionHardResetInProgress=false;
function aresHardResetSession(){
  aresSessionPrincipal=null;
  aresSessionHardResetInProgress=true; // beforeunload-Warnung nicht beim gewollten Neustart
  try{window.location.reload();return true;}catch(e){return false;}
}
// H9 Nachtrag 4: Logout aus dem Monolithen hierher verschoben (Sitzungsgrenze an
// einer Stelle: Rueckfrage bei ungesicherten Eingaben, Tokens raeumen, Neustart).
async function doLogout() {
  // H9 N-892-06: ungesicherte Eingaben nicht stillschweigend verwerfen.
  if (typeof aresConfirmDiscardBeforeLogout === 'function' && !(await aresConfirmDiscardBeforeLogout())) return;
  try { await API.post('/auth/logout', {}); } catch(e) { console.error('[ares] logout:', e); }
  await API.setToken(null);
  await API.setRefreshToken(null);
  currentUser = null;
  // H9 N-892-02: kein mandatsbezogener Zustand ueber die Sitzungsgrenze.
  if (typeof aresHardResetSession === 'function' && aresHardResetSession()) return;
  const label = document.getElementById('current-user-label');
  if (label) label.textContent = '';
  const logoutBtn = document.getElementById('btn-logout');
  if (logoutBtn) logoutBtn.style.display = 'none';
  const adminBtn = document.getElementById('btn-admin-open');
  if (adminBtn) adminBtn.style.display = 'none';
  ensureFoundationExampleButton();
  const status = await checkBootstrapStatus();
  if (status && status.setup_required) showBootstrap();
  else showLogin();
}

// H-226 B3a: Anmeldemaske -- Status der Ersteinrichtung und Unternehmens-Login
// (aus dem Monolithen hierher verschoben bzw. neu). Mit Firmen-Login meldet der
// Server enterprise_login=true und can_create_admin=false: dann erscheint der
// Knopf "Mit Firmen-Login anmelden", die Ersteinrichtung nicht.
function updateBootstrapHint(){
  var hint=document.getElementById('login-bootstrap-hint');
  var status=bootstrapStatusCache||{};
  if(hint)hint.style.display=status.setup_required&&status.can_create_admin!==false?'block':'none';
  var row=ensureEnterpriseLoginButton();
  if(row)row.style.display=status.enterprise_login?'block':'none';
}
async function checkBootstrapStatus(){
  try{
    bootstrapStatusCache=await API.get('/auth/bootstrap-status');
  }catch(e){
    bootstrapStatusCache={setup_required:false,can_create_admin:false,backend_unreachable:true};
    var loginErr=document.getElementById('login-error');
    if(loginErr){loginErr.textContent='Backend nicht erreichbar. Bitte App neu starten.';loginErr.style.display='block';}
  }
  updateBootstrapHint();
  return bootstrapStatusCache;
}
function ensureEnterpriseLoginButton(){
  var row=document.getElementById('login-enterprise-row');
  if(row)return row;
  var submit=document.getElementById('btn-login-submit');
  if(!submit||!submit.parentNode)return null;
  row=document.createElement('div');
  row.id='login-enterprise-row';
  row.style.cssText='display:none;margin-top:12px;';
  var btn=document.createElement('button');
  btn.id='btn-login-enterprise';
  btn.type='button';
  btn.textContent='Mit Firmen-Login anmelden';
  btn.style.cssText='width:100%;background:var(--bg2);color:var(--n8);border:1px solid var(--b1);border-radius:6px;padding:10px;font-size:13px;font-weight:600;cursor:pointer;';
  btn.addEventListener('click',function(){startEnterpriseLogin();});
  row.appendChild(btn);
  submit.parentNode.insertBefore(row,submit.nextSibling);
  return row;
}
// Der Server liefert die Adresse des Identitaetsdienstes; nach der Anmeldung
// kommt ein einmaliger Login-Code im URL-Fragment zurueck (nie im Pfad/Query),
// der gegen die Sitzung getauscht und sofort aus der Adresszeile entfernt wird.
async function startEnterpriseLogin(){
  var errEl=document.getElementById('login-error');
  try{
    var data=await API.get('/auth/oidc/start');
    if(data&&typeof data.authorization_url==='string'&&data.authorization_url.indexOf('https://')===0){
      window.location.assign(data.authorization_url);
    }else if(errEl){errEl.textContent='Firmen-Login ist nicht eingerichtet.';}
  }catch(e){
    if(errEl)errEl.textContent='Firmen-Login ist nicht erreichbar.';
  }
}
var ENTERPRISE_LOGIN_ERRORS={
  OIDC_GROUP_UNMAPPED:'Ihr Konto hat keine Freigabe für Ares. Bitte wenden Sie sich an Ihre IT.',
  OIDC_GROUP_AMBIGUOUS:'Ihre Gruppen ergeben keine eindeutige Ares-Rolle. Bitte wenden Sie sich an Ihre IT.',
  EXTERNAL_MFA_ASSURANCE_INSUFFICIENT:'Die Anmeldung braucht einen zweiten Faktor. Bitte erneut mit MFA anmelden.',
  OIDC_ACCOUNT_BLOCKED:'Ihr Konto ist gesperrt.',
  OIDC_PROVIDER_UNAVAILABLE:'Der Firmen-Login ist gerade nicht erreichbar.',
  OIDC_STATE_INVALID:'Die Anmeldung ist abgelaufen. Bitte erneut anmelden.',
  OIDC_TOKEN_INVALID:'Die Anmeldung konnte nicht bestätigt werden. Bitte erneut anmelden.'
};
async function completeEnterpriseLoginFromFragment(){
  var hash=String(window.location.hash||'').replace(/^#/,'');
  if(hash.indexOf('login_code=')!==0&&hash.indexOf('login_error=')!==0)return false;
  var params=new URLSearchParams(hash);
  try{history.replaceState(null,'',window.location.pathname+window.location.search);}catch(_h){}
  var errorCode=params.get('login_error');
  if(errorCode){
    await checkBootstrapStatus();
    showLogin(ENTERPRISE_LOGIN_ERRORS[errorCode]||'Die Anmeldung ist fehlgeschlagen.');
    return true;
  }
  try{
    var data=await API.post('/auth/oidc/exchange',{login_code:params.get('login_code')||''});
    await API.setToken(data.access_token);
    await API.setRefreshToken(data.refresh_token||null);
    if(aresSessionPrincipalChanged(data.user)){
      if(typeof aresRememberDiscardedForNotice==='function')aresRememberDiscardedForNotice();
      if(aresHardResetSession())return true;
    }
    markAresSessionPrincipal(data.user);
    currentUser=data.user;
    currentTenantDefaultPresentationMode=data.tenant_default_presentation_mode||null;
    hideLogin();
    try{await initApp();}catch(initError){
      console.error('[ares] post-login init failed:',initError&&initError.stack?initError.stack:initError);
    }
    return true;
  }catch(e){
    await checkBootstrapStatus();
    showLogin('Die Anmeldung ist abgelaufen. Bitte erneut anmelden.');
    return true;
  }
}
