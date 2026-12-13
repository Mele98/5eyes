// ─── ARES API LAYER ─────────────────────────────────────────────────
const API = {
  _token: null,
  _baseUrl: null,
  _handling401: false,
  async baseUrl() {
    if (!this._baseUrl) {
      if (window.AresAPI && typeof window.AresAPI.resolveBaseUrl === 'function') {
        this._baseUrl = await window.AresAPI.resolveBaseUrl();
      } else if (window.desktop && typeof window.desktop.getBackendBaseUrl === 'function') {
        this._baseUrl = await window.desktop.getBackendBaseUrl();
      } else if (typeof window !== 'undefined' && window.location &&
                 (window.location.protocol === 'http:' || window.location.protocol === 'https:')) {
        // Browser-Hosting (2026-06-10): wird die App ueber das Backend/einen
        // Tunnel ausgeliefert, ist die API same-origin wie das HTML — NICHT
        // 127.0.0.1 (das waere der localhost des Remote-Browsers).
        this._baseUrl = window.location.origin;
      } else {
        // file:// (Electron-Dev ohne Bridge): lokales Backend.
        this._baseUrl = 'http://127.0.0.1:8000';
      }
    }
    return this._baseUrl;
  },
  async setToken(t) {
    this._token = t || null;
    if (window.desktop && typeof window.desktop.setAuthToken === 'function' && t) {
      try { await window.desktop.setAuthToken(t); } catch(e){}
    } else if (window.desktop && typeof window.desktop.clearAuthToken === 'function' && !t) {
      try { await window.desktop.clearAuthToken(); } catch(e){}
    } else {
      try { t ? sessionStorage.setItem('ares.token', t) : sessionStorage.removeItem('ares.token'); } catch(e){}
    }
  },
  async getToken() {
    if (this._token) return this._token;
    if (window.desktop && typeof window.desktop.getAuthToken === 'function') {
      try { this._token = await window.desktop.getAuthToken(); } catch(e){}
    }
    if (!this._token) { try { this._token = sessionStorage.getItem('ares.token'); } catch(e){} }
    return this._token;
  },
  // Roadmap #28 (2026-08-09 Frontend-Wiring): Refresh-Token bekommt einen
  // EIGENEN Speicherplatz (Electron: zweite verschluesselte Datei via
  // auth:*-refresh-token-IPC; Browser: eigener sessionStorage-Key) --
  // identisches Muster zu setToken/getToken, absichtlich NICHT derselbe
  // Slot (Access- und Refresh-Token haben unterschiedliche Lebensdauer und
  // werden unabhaengig rotiert).
  async setRefreshToken(t) {
    this._refreshToken = t || null;
    if (window.desktop && typeof window.desktop.setRefreshToken === 'function' && t) {
      try { await window.desktop.setRefreshToken(t); } catch(e){}
    } else if (window.desktop && typeof window.desktop.clearRefreshToken === 'function' && !t) {
      try { await window.desktop.clearRefreshToken(); } catch(e){}
    } else {
      try { t ? sessionStorage.setItem('ares.refresh_token', t) : sessionStorage.removeItem('ares.refresh_token'); } catch(e){}
    }
  },
  async getRefreshToken() {
    if (this._refreshToken) return this._refreshToken;
    if (window.desktop && typeof window.desktop.getRefreshToken === 'function') {
      try { this._refreshToken = await window.desktop.getRefreshToken(); } catch(e){}
    }
    if (!this._refreshToken) { try { this._refreshToken = sessionStorage.getItem('ares.refresh_token'); } catch(e){} }
    return this._refreshToken;
  },
  // Stiller Token-Refresh vor dem harten Logout-Fallback bei 401 (siehe
  // fetch() unten). Dedupliziert parallele 401s auf einen einzigen
  // /auth/refresh-Aufruf (mehrere gleichzeitige Requests mit demselben
  // abgelaufenen Access-Token wuerden sonst mehrere Rotationen ausloesen —
  // jede Rotation invalidiert den vorherigen Refresh-Token, das wuerde die
  // spaeteren parallelen Refresh-Versuche als Reuse werten).
  async _tryRefreshToken() {
    if (this._refreshInFlight) return this._refreshInFlight;
    this._refreshInFlight = (async () => {
      try {
        const rt = await this.getRefreshToken();
        if (!rt) return false;
        const base = await this.baseUrl();
        const res = await fetch(base + '/auth/refresh', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({refresh_token: rt}),
        });
        if (!res.ok) { await this.setRefreshToken(null); return false; }
        const data = await res.json();
        if (data && data.access_token) {
          await this.setToken(data.access_token);
          await this.setRefreshToken(data.refresh_token || null);
          return true;
        }
        return false;
      } catch(e) { return false; }
    })();
    try { return await this._refreshInFlight; }
    finally { this._refreshInFlight = null; }
  },
  async fetch(path, options={}) {
    const base = await this.baseUrl();
    const token = await this.getToken();
    const headers = {'Content-Type':'application/json', ...(token?{'Authorization':'Bearer '+token}:{}), ...(options.headers||{})};
    const timeoutMs = Number(options.timeoutMs || 30000);
    const controller = new AbortController();
    const timeoutId = setTimeout(function(){ controller.abort(); }, timeoutMs);
    let res;
    try {
      res = await fetch(base+path, {...options, headers, signal: controller.signal});
    } catch (err) {
      if (err && err.name === 'AbortError') {
        const timeoutError = new Error('Zeitüberschreitung — bitte versuche es erneut.');
        timeoutError.status = 408;
        timeoutError.detail = 'Zeitüberschreitung — bitte versuche es erneut.';
        throw timeoutError;
      }
      throw err;
    } finally {
      clearTimeout(timeoutId);
    }
    const retryAfter = Number.parseInt(res.headers.get('Retry-After') || '0', 10) || null;
    if (res.status === 401 && token && !path.startsWith('/auth/login') && !path.startsWith('/auth/bootstrap') && !path.startsWith('/auth/refresh')) {
      // Roadmap #28 (2026-08-09 Frontend-Wiring): vor dem harten Logout
      // erst still versuchen, den abgelaufenen Access-Token per Refresh-
      // Token zu erneuern -- bisher starb jede Session exakt bei
      // access_token_expire_minutes (Default 8h), obwohl die Refresh-
      // Rotation serverseitig laengst existierte (Roadmap #28 Backend,
      // 2026-08-07/08). _isRetryAfterRefresh verhindert eine zweite
      // Refresh-Runde fuer denselben Aufruf (falls der NEUE Token aus
      // einem anderen Grund als 401 abgelehnt wird).
      if (!options._isRetryAfterRefresh) {
        const refreshed = await API._tryRefreshToken();
        if (refreshed) {
          return API.fetch(path, {...options, _isRetryAfterRefresh: true});
        }
      }
      if (!API._handling401) {
        API._handling401 = true;
        await API.setToken(null);
        await API.setRefreshToken(null);
        showLogin('Sitzung abgelaufen. Bitte erneut anmelden.');
        setTimeout(function(){ API._handling401 = false; }, 2000);
      }
    }
    if (!res.ok) {
      const txt = await res.text();
      let detail = txt;
      try {
        const parsed = JSON.parse(txt);
        if (parsed && typeof parsed === 'object' && parsed.detail) {
          if (typeof parsed.detail === 'string') detail = parsed.detail;
          else if (parsed.detail.reason_code && parsed.detail.message) {
            // ESG-P0-3/P0-5: strukturierte 409 (reason_code/message/positions).
            detail = parsed.detail.message + ' [' + parsed.detail.reason_code + ']';
          }
          else if (Array.isArray(parsed.detail)) {
            detail = parsed.detail.map(function(item){
              // E2E3-08: Servermeldung ohne Pydantic-Praefix "Value error, " anzeigen.
              if (item && typeof item === 'object') return String(item.msg || item.message || JSON.stringify(item)).replace(/^Value error,\s*/, '');
              return String(item);
            }).join(' | ');
          } else {
            detail = JSON.stringify(parsed.detail);
          }
        }
      } catch(e) {}
      const err = new Error('API '+res.status+': '+detail);
      err.status = res.status;
      err.detail = detail;
      err.retryAfter = retryAfter;
      err.body = txt;
      throw err;
    }
    if (res.status === 204) return null;
    const ct = res.headers.get('content-type')||'';
    return ct.includes('application/json') ? res.json() : res.text();
  },
  get(p){ return this.fetch(p); },
  post(p,b){ return this.fetch(p,{method:'POST',body:JSON.stringify(b)}); },
  put(p,b){ return this.fetch(p,{method:'PUT',body:JSON.stringify(b)}); },
  del(p){ return this.fetch(p,{method:'DELETE'}); },
};

let currentUser = null;
// HUD-Polish (2026-08-02): Firmen-Default fuer die Wealthmanagement/
// Consulting-"Maske", geliefert bei jedem Login (TokenResponse.
// tenant_default_presentation_mode), gelesen von initPresentationModeFromLogin().
let currentTenantDefaultPresentationMode = null;
let liveClients = [];
let bootstrapStatusCache = null;

function setOverlayMode(mode) {
  const loginPanel = document.getElementById('login-panel');
  const bootstrapPanel = document.getElementById('bootstrap-panel');
  if (loginPanel) loginPanel.style.display = mode === 'bootstrap' ? 'none' : 'block';
  if (bootstrapPanel) bootstrapPanel.style.display = mode === 'bootstrap' ? 'block' : 'none';
}


function showLogin(message='') {
  const el = document.getElementById('login-overlay');
  if (el) el.style.display = 'flex';
  setOverlayMode('login');
  updateBootstrapHint();
  const errEl = document.getElementById('login-error');
  if (errEl) errEl.textContent = message || '';
}

function showBootstrap(message='') {
  const el = document.getElementById('login-overlay');
  if (el) el.style.display = 'flex';
  setOverlayMode('bootstrap');
  const errEl = document.getElementById('bootstrap-error');
  if (errEl) errEl.textContent = message || '';
}

function hideLogin() {
  const el = document.getElementById('login-overlay');
  if (el) el.style.display = 'none';
  const label = document.getElementById('current-user-label');
  if (label && currentUser) label.textContent = currentUser.full_name || currentUser.username || '';
  const logoutBtn = document.getElementById('btn-logout');
  if (logoutBtn) logoutBtn.style.display = 'inline-block';
  const twofaBtn = document.getElementById('btn-2fa');
  if (twofaBtn) twofaBtn.style.display = 'inline-block';
  const calFeedBtn = document.getElementById('btn-cal-feed');
  if (calFeedBtn) calFeedBtn.style.display = (currentUser && (currentUser.role === 'advisor' || currentUser.role === 'admin')) ? 'inline-block' : 'none';
  const provBtn = document.getElementById('btn-prov');
  if (provBtn) provBtn.style.display = (currentUser && currentUser.role === 'super_admin') ? 'inline-block' : 'none';
  const adminBtn = document.getElementById('btn-admin-open');
  if (adminBtn) adminBtn.style.display = (currentUser && currentUser.role === 'admin') ? 'inline-block' : 'none';
  // E1 (2026-06-14): Team-Verwaltung (eigene Firma) fuer Firmen-Admin + Operator.
  const teamBtn = document.getElementById('btn-team');
  if (teamBtn) teamBtn.style.display = (currentUser && (currentUser.role === 'admin' || currentUser.role === 'super_admin')) ? 'inline-block' : 'none';
  ensureFoundationExampleButton();
}

function foundationExampleStatus(message,isError){
  var el=document.getElementById('foundation-case-status');
  if(!el)return;
  el.textContent=message||'';
  el.style.color=isError?'rgba(255,193,193,0.92)':'rgba(255,255,255,0.72)';
}

function ensureFoundationExampleButton(){
  var existing=document.getElementById('btn-foundation-example');
  var status=document.getElementById('foundation-case-status');
  var sidebar=document.querySelector('.sidebar');
  var anchor=document.querySelector('.sidebar .sb-add')||document.querySelector('.sidebar .sb-scroll')||sidebar;
  if(!currentUser||currentUser.role!=='admin'||!anchor){
    if(existing)existing.remove();
    if(status)status.remove();
    return;
  }
  if(!existing){
    existing=document.createElement('button');
    existing.id='btn-foundation-example';
    existing.className='sb-add';
    existing.style.marginTop='8px';
    existing.style.background='rgba(255,255,255,0.08)';
    existing.style.border='1px solid rgba(255,255,255,0.14)';
    existing.style.color='rgba(255,255,255,0.86)';
    existing.textContent='Foundation Case laden';
    existing.onclick=createFoundationExampleCase;
    if(anchor===sidebar)sidebar.appendChild(existing);
    else anchor.insertAdjacentElement('afterend',existing);
  }
  if(!status){
    status=document.createElement('div');
    status.id='foundation-case-status';
    status.style.cssText='font-size:12px;line-height:1.5;color:rgba(255,255,255,0.62);padding:6px 12px 0;';
    existing.insertAdjacentElement('afterend',status);
  }
}

async function createFoundationExampleCase(){
  if(!currentUser||currentUser.role!=='admin')return false;
  var btn=document.getElementById('btn-foundation-example');
  if(btn){
    btn.disabled=true;
    btn.textContent='Foundation Case wird aufgebaut...';
  }
  foundationExampleStatus('Systemfall wird erstellt und live vorbereitet...',false);
  try{
    var result=await API.post('/admin/system/foundation-example',{});
    if(result&&result.mandate_id){
      delete allocationPreferencesCache[String(result.mandate_id)];
      try{localStorage.removeItem(allocationPreferenceStoragePrefix+String(result.mandate_id));}catch(e){}
    }
    foundationExampleStatus(
      (result.client_name||'Foundation Case')+' - Risiko '+String(result.risk_score||'?')+'/10 - Advisory '+formatRappen(result.advisory_wealth_rappen||0)
        +' - Erfolgs-Wkt. '+String(result.goal_score_weighted_pct||0)+'%'
        +' - Downside '+String(result.target_downside_probability_pct||0)+'%'
        +' - P50 '+String(result.projection_end_year||'')+' '+formatRappen(result.target_terminal_p50_rappen||0)
        +' - Fresh '+String(result.market_data_fresh_coverage_pct||0)+'%'
        +' - MissingPx '+String(result.market_data_missing_price_count||0),
      false
    );
    await loadClients(false);
    if(result&&result.client_id&&(await loadClientById(result.client_id))==false)return false;
    persistAllocationPreferences(buildDefaultAllocationPreferences());
    syncAllocationPreferences();
    await refreshStrategyData(false,true);
    go('sd');
    return true;
  }catch(e){
    foundationExampleStatus('Foundation Case konnte nicht erstellt werden: '+String(e.detail||e.message||'?'),true);
    return false;
  }finally{
    if(btn){
      btn.disabled=false;
      btn.textContent='Foundation Case laden';
    }
  }
}



async function doLogin() {
  const username = document.getElementById('login-username').value.trim();
  const password = document.getElementById('login-password').value;
  const errEl = document.getElementById('login-error');
  const btn = document.getElementById('btn-login-submit');
  if (errEl) errEl.textContent = '';
  if (!username || !password) { if (errEl) errEl.textContent = 'Bitte Benutzername und Passwort eingeben.'; return; }
  if (btn) { btn.disabled = true; btn.textContent = 'Anmelden…'; }
  try {
    const totpEl = document.getElementById('login-totp');
    const totpCode = ((totpEl && totpEl.value) || '').trim();
    const loginPayload = {username, password};
    if (totpCode) loginPayload.totp_code = totpCode;
    const data = await API.post('/auth/login', loginPayload);
    await API.setToken(data.access_token);
    await API.setRefreshToken(data.refresh_token || null);
    // H9 N-892-02: anderer Benutzer als in dieser Seite zuletzt angemeldet
    // (z. B. nach Sitzungsablauf) -> frischer Start, erst dann seine Daten laden.
    // Kein Dialog beim Benutzerwechsel (Datenschutz), aber Hinweis nach dem Neustart.
    if (typeof aresSessionPrincipalChanged === 'function' && aresSessionPrincipalChanged(data.user)) {
      if (typeof aresRememberDiscardedForNotice === 'function') aresRememberDiscardedForNotice();
      if (aresHardResetSession()) return;
    }
    if (typeof markAresSessionPrincipal === 'function') markAresSessionPrincipal(data.user);
    currentUser = data.user;
    currentTenantDefaultPresentationMode = data.tenant_default_presentation_mode || null;
    hideLogin();
    try {
      await initApp();
    } catch (initError) {
      if (errEl) errEl.textContent = 'Anmeldung erfolgreich, Oberfläche teilweise eingeschränkt.';
      console.error('[ares] post-login init failed:', initError && initError.stack ? initError.stack : initError);
    }
    // E1 (2026-06-14): erzwungener Passwortwechsel beim ersten Login hat Vorrang
    // vor dem 2FA-Nudge.
    if (currentUser && currentUser.must_change_password) {
      try { openForcePasswordChange(); } catch(_ef) {}
    } else {
      // 2FA-Gate: required && !enabled -> erzwungenes Setup (Hard-Gate, ✕ versteckt),
      // sonst bei externem Zugriff weicher Enrollment-Nudge. Lokal/file:// nichts.
      try { await enforce2faGate(); } catch(_e1) {}
    }
  } catch(e) {
    if (e.status === 429) {
      const wait = e.retryAfter || 60;
      if (errEl) errEl.textContent = `Zu viele Fehlversuche. Bitte ${wait} Sekunden warten.`;
      if (btn) {
        let remaining = wait;
        const iv = setInterval(() => {
          remaining -= 1;
          if (remaining <= 0) {
            clearInterval(iv);
            btn.disabled = false;
            btn.textContent = 'Anmelden';
          } else {
            btn.textContent = `Warten… (${remaining}s)`;
          }
        }, 1000);
        return;
      }
    } else if (e.status === 401) {
      var __det = String(e.detail || '');
      var __row = document.getElementById('login-2fa-row');
      var __t = document.getElementById('login-totp');
      if (__det.indexOf('2FA-Code erforderlich') >= 0) {
        if (__row) __row.style.display = '';
        if (errEl) errEl.textContent = 'Bitte 2FA-Code aus Ihrem Authenticator eingeben.';
        if (__t) __t.focus();
      } else if (__det.indexOf('2FA') >= 0) {
        if (__row) __row.style.display = '';
        if (errEl) errEl.textContent = '2FA-Code falsch. Bitte erneut versuchen.';
        if (__t) { __t.value = ''; __t.focus(); }
      } else {
        if (__row) __row.style.display = 'none';
        if (__t) __t.value = '';
        if (errEl) errEl.textContent = 'Benutzername oder Passwort falsch.';
      }
    } else if (e.status === 403) {
      if (errEl) errEl.textContent = 'Konto deaktiviert.';
    } else if ((e.message || '').includes('Failed to fetch')) {
      if (errEl) errEl.textContent = 'Backend nicht erreichbar. Bitte App neu starten.';
    } else {
      if (errEl) errEl.textContent = 'Anmeldung fehlgeschlagen: ' + String(e.detail || e.message || e).slice(0, 120);
    }
  } finally {
    if (btn && !btn.textContent.includes('Warten')) { btn.disabled = false; btn.textContent = 'Anmelden'; }
  }
}

async function doBootstrapAdmin() {
  const fullName = document.getElementById('bootstrap-full-name').value.trim();
  const username = document.getElementById('bootstrap-username').value.trim();
  const email = document.getElementById('bootstrap-email').value.trim();
  const password = document.getElementById('bootstrap-password').value;
  const passwordConfirm = document.getElementById('bootstrap-password-confirm').value;
  const companyName = (document.getElementById('bootstrap-company-name')||{value:''}).value.trim();
  const homeJurisdiction = (document.getElementById('bootstrap-home-jurisdiction')||{value:''}).value;
  const errEl = document.getElementById('bootstrap-error');
  const btn = document.getElementById('btn-bootstrap-submit');
  if (errEl) errEl.textContent = '';
  if (!fullName || !username || !password) {
    if (errEl) errEl.textContent = 'Bitte Name, Benutzername und Passwort ausfüllen.';
    return;
  }
  if (password !== passwordConfirm) {
    if (errEl) errEl.textContent = 'Die Passwörter stimmen nicht überein.';
    return;
  }
  if (btn) { btn.disabled = true; btn.textContent = 'Wird erstellt…'; }
  try {
    const data = await API.post('/auth/bootstrap-admin', {
      full_name: fullName, username, email: email || null, password,
      company_name: companyName || null, home_jurisdiction: homeJurisdiction || null,
    });
    bootstrapStatusCache = { setup_required: false, can_create_admin: false };
    await API.setToken(data.access_token);
    await API.setRefreshToken(data.refresh_token || null);
    currentUser = data.user;
    if (typeof markAresSessionPrincipal === 'function') markAresSessionPrincipal(data.user);
    currentTenantDefaultPresentationMode = data.tenant_default_presentation_mode || null;
    hideLogin();
    if (typeof askSinglePersonFirmAfterBootstrap === 'function') await askSinglePersonFirmAfterBootstrap();
    await initApp();
  } catch(e) {
    if (e.status === 409) {
      bootstrapStatusCache = { setup_required: false, can_create_admin: false };
      showLogin('Ersteinrichtung bereits abgeschlossen. Bitte normal anmelden.');
      return;
    }
    if (errEl) errEl.textContent = 'Ersteinrichtung fehlgeschlagen: ' + String(e.detail || e.message || e).slice(0, 140);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Admin anlegen'; }
  }
}

async function loadClients(selectFirst = true) {
  try {
    liveClients = await API.get('/clients');
    rebuildSidebar(liveClients);
    ensureFoundationExampleButton();
    if (selectFirst && liveClients.length > 0) await loadClientById(liveClients[0].id);
  } catch(e) {
    // isNet: only true for real network failures (no TCP connection).
    // 4xx/5xx API errors have e.status set — those are not network failures.
    var isNet = !e.status && (
      (e.message||'').includes('Failed to fetch') ||
      (e.message||'').includes('NetworkError') ||
      (e.message||'').includes('Load failed') ||
      !navigator.onLine
    );
    if (isNet) {
      console.warn('Demo-Modus:', e.message);
      liveClients = PERSONAS.map(function(p){ return {id:p.id,client_number:p.id,first_name:p.name.split(' ')[0],last_name:p.name.split(' ').slice(1).join(' '),household_type:p.household,_persona:p}; });
      rebuildSidebar(liveClients);
      ensureFoundationExampleButton();
      if (liveClients.length > 0) loadPersona(liveClients[0].id);
      // App-weiter Demo-Banner: sichtbar auf allen Screens
      if (!document.getElementById('demo-mode-banner')) {
        var b = document.createElement('div');
        b.id = 'demo-mode-banner';
        b.style.cssText = 'position:fixed;top:0;left:0;right:0;z-index:9998;background:var(--warn);color:#1a1a1a;text-align:center;font-size:12px;font-weight:600;padding:3px 8px;letter-spacing:0.05em;pointer-events:none;';
        b.textContent = '⚠️ DEMO-MODUS — Backend nicht erreichbar — angezeigte Daten werden nicht gespeichert';
        document.body.appendChild(b);
      }
    } else {
      console.error('Clients-API Fehler (kein Mock-Fallback):', e.status, e.message);
      var sbl=document.getElementById('sbl');
      if(sbl)sbl.innerHTML='<div style="padding:8px 10px;font-size:12px;color:var(--neg)">Clients konnten nicht geladen werden.</div>';
      ensureFoundationExampleButton();
    }
  }
}
// Kunden-Register: alphabetisch (Nachname) gruppiert mit sticky A-Z-Trennern + Suche.
// --- Kunden-Register (skaliert auf 1000+, Privacy-first) -----------------------
// Standard: KEINE Namen sichtbar (Mandatsnamen nicht auf den ersten Blick). Der
// Berater navigiert bewusst per A-Z-Sprungleiste, Suche oder "Alle anzeigen".
// Nicht persistiert -> jede Session startet privat (revDSG Art. 7).
var registerLetter = null;
var registerShowAll = false;
function _clientSortKey(c){
  var byLast = ((c.last_name||'') + ' ' + (c.first_name||'')).trim();
  var byName = ((c.first_name||'') + ' ' + (c.last_name||'')).trim();
  return (byLast || byName || String(c.client_number||c.id||'')).toLowerCase();
}
function _clientLetter(c){
  // Diakritika (ä/é/ç/ñ/à…) auf ASCII-Grundbuchstaben falten, damit Namen unter
  // dem erwarteten Buchstaben der A-Z-Leiste landen und nicht unter '#'.
  var l = (_clientSortKey(c).charAt(0) || '#')
            .normalize('NFD').replace(/[̀-ͯ]/g, '')
            .toUpperCase();
  return /[A-Z]/.test(l) ? l : '#';
}
function rebuildSidebar(clients) {
  const sbl = document.getElementById('sbl');
  if (!sbl) return;
  const list = (clients||[]).slice();
  list.sort((a,b) => _clientSortKey(a).localeCompare(_clientSortKey(b), 'de'));
  // A-Z-Sprungleiste: nur vorhandene Buchstaben sind aktiv/klickbar.
  const present = {};
  list.forEach(c => { present[_clientLetter(c)] = true; });
  const az = document.getElementById('sb-az');
  if (az) {
    az.innerHTML = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ#'.split('').map(L => {
      const on = !!present[L];
      return '<span class="az'+(on?'':' az-off')+'" data-l="'+L+'"'+(on?' x-click="'+xCall('selectRegisterLetter',L)+'"':'')+'>'+L+'</span>';
    }).join('');
  }
  sbl.innerHTML = '';
  if (!list.length) { sbl.innerHTML = '<div class="sb-empty">Keine Mandate erfasst.</div>'; return; }
  let currentLetter = null;
  list.forEach(c => {
    const name = ((c.first_name||'') + ' ' + (c.last_name||'')).trim() || (c.client_number||c.id);
    const number = c.client_number || c.id;
    const letter = _clientLetter(c);
    if (letter !== currentLetter) {
      currentLetter = letter;
      const hd = document.createElement('div');
      hd.className = 'client-letter'; hd.dataset.letter = letter; hd.textContent = letter;
      sbl.appendChild(hd);
    }
    const div = document.createElement('div');
    div.className = 'client';
    div.dataset.pid = c.id; div.dataset.cid = c.id; div.dataset.letter = letter;
    div.dataset.search = (name + ' ' + number).toLowerCase();
    div.onclick = () => loadClientById(c.id);
    div.innerHTML = '<div class="client-n">'+escapeHtml(name)+'</div><div class="client-m">'+escapeHtml(number)+'</div>';
    sbl.appendChild(div);
  });
  const ph = document.createElement('div');
  ph.className = 'sb-prompt'; ph.id = 'sb-prompt';
  ph.textContent = list.length + ' Mandate · Buchstaben wählen oder suchen';
  sbl.appendChild(ph);
  applyRegisterView();
}
function selectRegisterLetter(letter) {
  registerLetter = (registerLetter === letter) ? null : letter;  // erneuter Klick schliesst
  registerShowAll = false;
  const s = document.getElementById('client-search'); if (s) s.value = '';
  applyRegisterView();
  const hd = document.querySelector('#sbl .client-letter[data-letter="'+letter+'"]');
  if (registerLetter && hd && hd.scrollIntoView) hd.scrollIntoView({block:'start'});
}
function filterClientRegister(query) {
  registerLetter = null;  // Suche hat Vorrang vor Buchstaben-Auswahl
  // Wer aktiv sucht, verlässt "Alle anzeigen" -> Leeren des Feldes kehrt in den
  // Privacy-Default (nichts sichtbar) zurück statt alle Namen zu re-exponieren.
  if (String(query||'').trim()) registerShowAll = false;
  applyRegisterView();
}
function toggleP() {
  registerShowAll = !registerShowAll;
  if (registerShowAll) { registerLetter = null; const s = document.getElementById('client-search'); if (s) s.value = ''; }
  applyRegisterView();
}
function applyRegisterView() {
  const sbl = document.getElementById('sbl');
  if (!sbl) return;
  const q = String((document.getElementById('client-search')||{}).value || '').trim().toLowerCase();
  const shownLetters = {};
  let anyShown = false;
  sbl.querySelectorAll('.client').forEach(el => {
    let vis;
    if (q) vis = (el.dataset.search||'').indexOf(q) >= 0;
    else if (registerShowAll) vis = true;
    else if (registerLetter) vis = (el.dataset.letter === registerLetter);
    else vis = false;  // Standard: nichts sichtbar
    el.style.display = vis ? '' : 'none';
    if (vis) { anyShown = true; shownLetters[el.dataset.letter||'#'] = true; }
    el.classList.toggle('active', typeof currentClientId !== 'undefined' && el.dataset.cid === currentClientId);
  });
  sbl.querySelectorAll('.client-letter').forEach(hd => {
    hd.style.display = shownLetters[hd.dataset.letter||'#'] ? '' : 'none';
  });
  const az = document.getElementById('sb-az');
  if (az) az.querySelectorAll('.az').forEach(s => s.classList.toggle('az-active', !q && !registerShowAll && s.dataset.l === registerLetter));
  const ph = document.getElementById('sb-prompt');
  if (ph) ph.style.display = anyShown ? 'none' : '';
  const pb = document.getElementById('pb');
  if (pb) pb.textContent = registerShowAll ? 'Ausblenden' : 'Alle anzeigen';
}
async function loadClientById(clientId) {
  if(typeof aresClientSwitchAllowed==='function'&&!(await aresClientSwitchAllowed()))return false;
  const loadToken = ++liveClientLoadToken;
  if(window.aresResetMandateView)aresResetMandateView(); // E2E2-01
  const clientRef = liveClients.find(c => c.id === clientId);
  if (clientRef && clientRef._persona) {
    loadPersona(clientId); return;
  }
  currentClientId = clientId;
  currentMandateId = null;
  currentMandateData = null;
  currentGoals = [];
  _currentGoalsLoadedOnce = false;
  currentCashflows = [];
  currentCashflowSummary = null;
  currentWealthSummary = null;
  currentCashflowProjection = null;
  currentWealthPositions = [];
  currentPortfolioPositions = [];
  riskHorizonTouched = false;
  // Mandanten-Trennung (2026-06-12): DOM des vorigen Klienten sofort leeren.
  try{
    var _ldPlaceholder='<div style="font-size:12px;color:var(--n4);padding:6px 0">Wird geladen …</div>';
    var _ldZf=document.getElementById('zufluss-rows'); if(_ldZf)_ldZf.innerHTML=_ldPlaceholder;
    var _ldWi=document.getElementById('inflow-rows'); if(_ldWi)_ldWi.innerHTML=_ldPlaceholder;
    var _ldAf=document.getElementById('abfluss-rows'); if(_ldAf)_ldAf.innerHTML=_ldPlaceholder;
    var _ldZl=document.getElementById('zl'); if(_ldZl)_ldZl.innerHTML='';
    var _ldHg=document.getElementById('hh-grid'); if(_ldHg)_ldHg.innerHTML=_ldPlaceholder;
  }catch(_ldErr){}
  currentReviewState = {triggers:[],logs:[],documents:[],conflicts:[],suitability:[],allocation:null,recommendation:null};
  strategyState={allocation:null,recommendation:null,activeMandateId:null,lastGeneratedAt:0,loading:false,dirty:true,risk:null,buildingBlocks:[],marketRuntime:null,pendingAllocation:null,pendingRecommendation:null,deferVisualApply:false};
  if(typeof syncStrategyStaleView==='function')syncStrategyStaleView();
  hydrateRiskQuestionnaire(null);
  renderRiskSummary(null);
  resetCurrentProjectionCharts();
  document.querySelectorAll('.client').forEach(el =>
    el.classList.toggle('active', el.dataset.cid === clientId));
  renderEngineRuntimePanels(null);
  renderPortfolioSections([]);
  syncAllocationPendingViews();
  try {
    const [clientRes, wealthRes, cashflowRes, cashflowProjectionRes, mandatesRes, positionsRes] = await Promise.allSettled([
      API.get('/clients/'+clientId),
      API.get('/clients/'+clientId+'/wealth-summary'),
      API.get('/clients/'+clientId+'/cashflow-summary'+cashflowSummaryQuery(currentMandateId)),
      API.get('/clients/'+clientId+'/cashflow-projection'+(typeof cashflowProjectionQuery==='function'?cashflowProjectionQuery():'')),
      API.get('/clients/'+clientId+'/mandates'),
      API.get('/clients/'+clientId+'/wealth-positions'),
    ]);
    if (clientRes.status === 'fulfilled') {
      if (loadToken !== liveClientLoadToken || currentClientId !== clientId) return;
      const c = clientRes.value;
      currentPersona = c;
      currentClientId = c.id;
      currentMandateId = null;
      currentMandateData = null;
      // CLASS-01-Fix (2026-10-07): Klassifikations-Banner sofort aktualisieren, falls
      // ein Klientenwechsel passiert während die Risikoprofil-Seite schon sichtbar ist.
      // Der "Trotzdem erfassen"-Toggle ist Klient-spezifischer UI-State und wird bei
      // jedem echten Klientenwechsel zurückgesetzt (sonst würde er faelschlich vom
      // vorigen institutionellen Klienten "mitgenommen").
      try{
        _rpKeManuallyExpanded=false;
        var _rpVolToggle=document.getElementById('rp-institutional-voluntary-toggle');
        if(_rpVolToggle)_rpVolToggle.checked=false;
        renderRiskProfileClassificationUI();
      }catch(_rpClsErr){}
      currentGoals = [];
      _currentGoalsLoadedOnce = false;
      riskHorizonTouched = false;
      if (mandatesRes.status === 'fulfilled' && Array.isArray(mandatesRes.value) && mandatesRes.value.length > 0) {
        var activeMandate = mandatesRes.value.find(function(m){ return m && m.status === 'Aktiv'; }) || mandatesRes.value[0];
        currentMandateId = activeMandate ? activeMandate.id : null;
        currentMandateData = activeMandate || null;
      }
      strategyState={allocation:null,recommendation:null,activeMandateId:currentMandateId,lastGeneratedAt:0,loading:false,dirty:true,risk:null,buildingBlocks:[],marketRuntime:null,pendingAllocation:null,pendingRecommendation:null,deferVisualApply:false};
      if(typeof syncStrategyStaleView==='function')syncStrategyStaleView();
      renderEngineRuntimePanels(null);
      renderPortfolioSections([]);
      syncAllocationPendingViews();
      document.querySelectorAll('.client').forEach(el =>
        el.classList.toggle('active', el.dataset.cid === c.id));
      renderHouseholdGridFromCurrentPersona();
      const phS = document.querySelector('#page-sd .ph-s');
      if (phS) phS.textContent = (c.first_name||'') + ' ' + (c.last_name||'') + ' · ' + (c.household_type||'') + ' · ' + (c.canton || c.country_of_residence || '');
      if (wealthRes.status === 'fulfilled' && wealthRes.value) {
        const w = wealthRes.value;
        currentWealthSummary = clientScopedSummary((w||{}), c.id);
        // G7 N4: Kundensummen (Rohsummen der Positionen) in amount_currency des Servers; gemischt -> "—".
        const fmtK = v => (!w.amount_currency&&(w.gross_wealth_chf||w.amount_block_reason_code))?'Umrechnung offen':fmtCHF(Number(v)||0, w.amount_currency);
        const kRV = document.getElementById('kpi-reinvermoegen');
        if (kRV) { kRV.textContent = fmtK(w.net_worth_chf); kRV.title = typeof wealthBlockText==='function'?wealthBlockText(w):''; }
        const kBV = document.getElementById('kpi-beratungsvermoegen');
        if (kBV) kBV.textContent = fmtK(w.advisory_wealth_chf);
      } else {
        // Wealth-Summary fehlt/rejected: currentWealthSummary leeren UND die KPI-
        // Nodes neutralisieren, sonst bleibt beim Klientenwechsel das Reinvermögen
        // des VORIGEN Klienten sichtbar (staler, plausibel wirkender Wert).
        currentWealthSummary = null;
        const kRV0 = document.getElementById('kpi-reinvermoegen');
        if (kRV0) kRV0.textContent = '—';
        const kBV0 = document.getElementById('kpi-beratungsvermoegen');
        if (kBV0) kBV0.textContent = '—';
      }
      currentCashflowSummary = cashflowRes.status === 'fulfilled' && cashflowRes.value
        ? clientScopedSummary((cashflowRes.value||{}), c.id)
        : null;
      currentCashflowProjection = cashflowProjectionRes.status === 'fulfilled' && cashflowProjectionRes.value && Array.isArray(cashflowProjectionRes.value.years)
        ? clientScopedProjection(cashflowProjectionRes.value, c.id)
        : null;
      // Sprint 2026-06-09: Override-Input nach Client-Switch synchronisieren
      try { syncIstHorizonOverrideInput(); } catch(syncErr) { /* defensive */ }
      renderWealthPositions(positionsRes.status === 'fulfilled' ? positionsRes.value : []);
      if (cashflowRes.status === 'fulfilled' && cashflowRes.value) {
        const cf = cashflowRes.value;
        const kCF = document.getElementById('kpi-cashflow');
        if (kCF) kCF.textContent = fmtCHF(cf.surplus_chf, cf.amount_currency);
      }
      // 2026-06-17: Cashflow-Liste SOFORT rendern — unabhaengig von der langsameren
      // Risiko-/Strategie-Hydration darunter (und vor deren stale-guard). Sonst blieb
      // beim App-Start "Wird geladen …" stehen, bis Risiko + Allocation geladen waren.
      // refreshCashflowsUI ist self-contained (eigener fetch + eigener stale-guard).
      refreshCashflowsUI(c.id);
      // Roadmap #54: dedizierte Vermoegenszufluesse parallel laden (self-contained).
      refreshInflowsUI(c.id);
      if(currentMandateId){
        try{
          await loadCurrentRiskAssessment(currentMandateId,true);
        }catch(riskErr){
          console.warn('loadCurrentRiskAssessment:', riskErr);
        }
        // Bug-fix 2026-05-06: nach Mandant-Switch die gespeicherte Allocation
        // aktiv hydraten, sonst bleibt strategyState.allocation=null und
        // go('al') zeigt eine leere Asset-Allocation. loadCurrentAllocationResult
        // hat selbst stale-guards (mid != activeMandate) und ruft
        // applyAllocationEngineResult auf bei success.
        if(!isDemoMandateId(currentMandateId)){
          try{
            var hydratedAllocation = await loadCurrentAllocationResult(currentMandateId);
            // stale-guard: hat sich Client/Mandat während des Awaits geändert?
            if (loadToken !== liveClientLoadToken || currentClientId !== c.id || currentMandateId !== (hydratedAllocation && allocationPayloadMandateId(hydratedAllocation) || currentMandateId)) {
              return;
            }
            if(hydratedAllocation){
              strategyState.dirty = false;
              if(typeof syncIstProjectionStrategyGate==='function')syncIstProjectionStrategyGate(); // H9
              var dirtyBanner = document.getElementById('al-dirty-banner');
              if(dirtyBanner) dirtyBanner.style.display = 'none';
            }
          }catch(allocErr){
            // 404 = keine gespeicherte Strategie, 409 = Inputs unvollständig
            // Beide sind keine Fehler, sondern legitime Zustände. dirty=true
            // bleibt damit der Berater "Strategie berechnen" anstösst.
            var status = String(allocErr && allocErr.status || '');
            if(status === '404'){
              if(typeof updateStrategyStatus === 'function'){
                updateStrategyStatus('Noch keine gespeicherte Strategie für diesen Mandanten. Bitte «Anlagestrategie berechnen» ausführen.', false);
              }
            } else if(status === '409'){
              if(typeof updateStrategyStatus === 'function'){
                updateStrategyStatus('Strategie kann nicht hydratisiert werden — Eingaben unvollständig.', false);
              }
            } else {
              console.warn('loadCurrentAllocationResult:', allocErr);
            }
            // Visuell sauber zurücksetzen
            renderEngineRuntimePanels(null);
            renderStrategySummary();
            try{ syncAllocationDonutFromStrategyState(); }catch(_){}
          }
        }
      } else {
        hydrateRiskQuestionnaire(null);
        if(typeof calcRiskScore==='function')calcRiskScore();
      }
      if (loadToken !== liveClientLoadToken || currentClientId !== c.id) return;
      syncAllocationPendingViews();
      syncAllocationPreferences();
      // refreshCashflowsUI wurde bereits frueh (vor der Hydration) angestossen.
      if(currentMandateId){
        refreshGoalsUI(currentMandateId);
        loadPlanningAssumptions();
        refreshReviewUI(currentMandateId);
      } else {
        loadPlanningAssumptions();
        renderDemoReviewUI();
      }
    }
  } catch(e) {
    if (loadToken !== liveClientLoadToken || currentClientId !== clientId) return;
    var isNet2 = !e.status && (
      (e.message||'').includes('Failed to fetch') ||
      (e.message||'').includes('NetworkError') ||
      !navigator.onLine
    );
    if(isNet2&&clientRef&&clientRef._persona)loadPersona(clientId);
    else console.error('loadClientById error:',e.status,e.message);
  }
}
async function refreshPricesFromBackend() {
  try {
    await API.get('/admin/prices/status');
  } catch(e) { /* silent – might not be admin */ }
}

// ─── UPDATE MANAGEMENT ────────────────────────────────────────────────────────
function applyUpdateState(state) {
  const label = document.getElementById('update-status-label');
  const checkBtn = document.getElementById('btn-check-updates');
  const installBtn = document.getElementById('btn-install-update');
  if (!state || !label) return;
  if (typeof adminSystemState !== 'undefined' && adminSystemState) {
    adminSystemState.update = state;
    renderAdminDashboard();
  }
  // UPDATE-001: Auto-Update ist ohne offenes Build-Gate deaktiviert. In Dev/Browser
  // (kein AresAPI) sind die Buttons No-Ops -> klar kommunizieren + sperren.
  if (!state.enabled) {
    label.textContent = 'Automatische Updates sind deaktiviert (Freigabe ausstehend).';
    if (installBtn) installBtn.style.display = 'none';
    if (checkBtn) checkBtn.disabled = true;
    return;
  }
  if (checkBtn) checkBtn.disabled = !!state.checking;
  if (state.checking) {
    label.textContent = 'Updates werden geprüft…';
  } else if (state.downloaded) {
    label.textContent = 'Update ' + (state.latestVersion||'') + ' bereit zur Installation.';
    if (installBtn) installBtn.style.display = 'inline-block';
  } else if (state.available) {
    label.textContent = 'Update ' + (state.latestVersion||'') + ' wird heruntergeladen…';
  } else if (state.error) {
    label.textContent = 'Update-Fehler: ' + state.error.slice(0,60);
  } else {
    label.textContent = 'Aktuell (v' + (state.currentVersion||'?') + ')';
    if (installBtn) installBtn.style.display = 'none';
  }
}

async function adminCheckUpdates() {
  const btn = document.getElementById('btn-check-updates');
  if (btn) { btn.disabled = true; btn.textContent = 'Wird geprüft…'; }
  try {
    if (window.AresAPI && window.AresAPI.updates) {
      const state = await window.AresAPI.updates.check();
      applyUpdateState(state);
    }
  } catch(e) {
    console.warn('Update check failed:', e);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Auf Updates prüfen'; }
  }
}

async function adminInstallUpdate() {
  if (!(await adminConfirmRisk('Update installieren?', 'Die App kann neu starten oder sich kurz beenden. Erstelle vorher ein Backup, wenn gerade fachliche Daten geändert wurden.'))) return;
  try {
    if (window.AresAPI && window.AresAPI.updates) {
      await window.AresAPI.updates.install();
    }
  } catch(e) {
    console.warn('Update install failed:', e);
  }
}

// Subscribe to update state changes from Electron main process
if (window.desktop && typeof window.desktop.onUpdateStateChanged === 'function') {
  window.desktop.onUpdateStateChanged((state) => applyUpdateState(state));
}
// Also init update state on admin modal open
(async () => {
  if (window.AresAPI && window.AresAPI.updates) {
    try {
      const state = await window.AresAPI.updates.getState();
      applyUpdateState(state);
    } catch(e) {}
  } else {
    applyUpdateState({ enabled: false });
  }
})();
// ─────────────────────────────────────────────────────────────────────────────
async function initApp() {
  var step='Grundlayout';
  // K-47: offener Pflicht-Passwortwechsel -> Server sperrt alles (403); geladen wird erst danach (ares-main-06.js).
  if (currentUser && currentUser.must_change_password) { openForcePasswordChange(); return; }
  try {
    updateThemeToggleIcon(); // Roadmap #74: Icon passend zur (frueh via Inline-Script gesetzten) Theme-Praeferenz
    initPresentationModeFromLogin(); // HUD-Polish: Wealthmanagement/Consulting-Maske, Firmen-Default bzw. Session-Override
    initPrefSummaryText();
    initDomLayout();
    step='Startseite';
    await go('sd');
    step='Mandatsaktionen';
    ensureFoundationExampleButton();
    step='Mandate';
    await loadClients();
    [
      ['Allokationstabelle',bindAllocationTableInteractions],
      ['Diagramme',initCharts],
      ['Allokationspräferenzen',bindAllocationPreferenceControls]
    ].forEach(function(entry){
      try{entry[1]();}catch(optionalError){
        console.error('[ares] optional init failed at '+entry[0]+':',optionalError&&optionalError.stack?optionalError.stack:optionalError);
      }
    });
    setTimeout(refreshPricesFromBackend, 3000);
  } catch (error) {
    console.error('[ares] initApp failed at '+step+':', error && error.stack ? error.stack : error);
    var sbl=document.getElementById('sbl');
    if(sbl)sbl.innerHTML='<div style="padding:8px 10px;font-size:12px;color:var(--neg)">Mandate konnten wegen eines Initialisierungsfehlers nicht geladen werden.</div>';
    throw error;
  }
}

// ─── LIVE PRICES (Yahoo Finance via allorigins proxy) ───
// ─── PRINT / PDF REPORT ───
// NAV
const pages={sd:0,vg:1,cf:2,ub:3,rp:4,al:5,po:6,rv:7};
// CLASS-01-Fix (2026-10-07): Risikoprofil-Maske — FIDLEG Art. 13 Abs. 3 (Details: Git-Historie)
function rpClientClassification(){
  return (typeof currentPersona!=='undefined'&&currentPersona&&currentPersona.client_classification)
    ? String(currentPersona.client_classification)
    : 'Privatkunde';
}
function isInstitutionalClientExempt(){
  return rpClientClassification()==='Institutioneller Kunde';
}
function isProfessionalClientPresumed(){
  if(isInstitutionalClientExempt())return false;
  if(rpClientClassification()==='Professioneller Kunde')return true;
  // is_professional_opt_out: Privatkunde mit Opt-out-Erklaerung gilt rechtlich
  // ebenfalls als professionell (FIDLEG Art. 5 Abs. 5) -> dieselbe Vermutung.
  return !!(typeof currentPersona!=='undefined'&&currentPersona
    &&Number(currentPersona.is_professional_opt_out||0)===1);
}
// Steuert Sichtbarkeit der Banner + ob der Fragebogen (Karte) für institutionelle
// Kunden standardmaessig ausgeblendet bleibt + ob die Kenntnisse&Erfahrungen-
// Tabellen (rein dokumentarisch, siehe models/profiling.py) fuer professionelle
// Kunden kollabiert hinter dem Quick-Confirm stehen. Wird bei jeder Navigation
// zur Risikoprofil-Seite (go('rp')) und sofort nach Laden eines neuen Klienten
// aufgerufen — idempotent, harmlos falls die Risikoprofil-Seite nicht sichtbar ist.
function renderRiskProfileClassificationUI(){
  var institutional=isInstitutionalClientExempt();
  var professional=isProfessionalClientPresumed();

  var instBanner=document.getElementById('rp-institutional-banner');
  if(instBanner)instBanner.style.display=institutional?'':'none';
  var profBanner=document.getElementById('rp-professional-banner');
  if(profBanner)profBanner.style.display=professional?'':'none';

  var voluntaryToggle=document.getElementById('rp-institutional-voluntary-toggle');
  if(!institutional&&voluntaryToggle)voluntaryToggle.checked=false;
  var voluntary=!!(voluntaryToggle&&voluntaryToggle.checked);
  var card=document.getElementById('rp-questionnaire-card');
  if(card)card.style.display=(institutional&&!voluntary)?'none':'';

  var keNotice=document.getElementById('rp-ke-presumed-notice');
  if(keNotice)keNotice.style.display=professional?'':'none';
  var keTablesWrap=document.getElementById('rp-ke-tables-wrap');
  if(keTablesWrap&&!professional)keTablesWrap.style.display='';
  else if(keTablesWrap&&professional&&!_rpKeManuallyExpanded)keTablesWrap.style.display='none';
}
// Trotzdem-erfassen-Toggle (institutioneller Kunde, Art. 13 Abs. 3 ist eine
// Befreiung von der PFLICHT, kein Verbot freiwilliger Datenerfassung — siehe
// Modul-Kommentar oben + CLASS-01-Fix in services/suitability_audit.py).
function toggleInstitutionalVoluntaryQuestionnaire(checked){
  var card=document.getElementById('rp-questionnaire-card');
  if(card)card.style.display=checked?'':'none';
}
// Kollaps-Status der Kenntnisse&Erfahrungen-Detailtabellen (nur UI-State, nicht
// persistiert — die Werte selbst bleiben in den Checkboxen, auch waehrend kollabiert).
var _rpKeManuallyExpanded=false;
function toggleKeManualDetails(){
  _rpKeManuallyExpanded=!_rpKeManuallyExpanded;
  var wrap=document.getElementById('rp-ke-tables-wrap');
  if(wrap)wrap.style.display=_rpKeManuallyExpanded?'':'none';
}
// Quick-Confirm fuer professionelle Kunden: setzt ALLE Kenntnisse&Erfahrungen-
// Checkboxen (Finanzdienstleistungen + Finanzinstrumente) pauschal auf "bekannt"/
// "aufgeklaert" -- siehe models/profiling.py Kommentar fuer das erwartete JSON-
// Format ({"Vermögensverwaltung":{"known":1,"informed":1},...}), das
// collectRiskAssessmentUiState()/buildRiskAssessmentPayloadFromUI() unveraendert
// aus genau diesen Checkbox-Zustaenden baut. Betrifft AUSSCHLIESSLICH die rein
// dokumentarischen knowledge_services_json/knowledge_instruments_json-Felder —
// NIE die Risikokapazitaets-/Risikobereitschafts-Punktefragen (unveraendert fuer
// alle Klassifikationen, siehe Scope-Grenze CLASS-01).
function confirmPresumedKnowledgeExperience(){
  document.querySelectorAll('input.ke-svc,input.ke-ins').forEach(function(cb){ cb.checked=true; });
  riskAssessmentUiDirty=true;
  var hint=document.getElementById('rp-ke-confirmed-hint');
  if(hint)hint.style.display='';
}

async function ensureRiskProfileBeforeAllocationNavigation(targetPage){
  if(targetPage!=='al')return true;
  // CLASS-01-Fix (2026-10-07, FIDLEG Art. 13 Abs. 3): institutionelle Kunden sind von
  // der Eignungspruefungspflicht vollstaendig befreit (siehe services/suitability_audit.py
  // _mandate_requires_suitability -> 'institutional_client_exempt'). Die Navigations-Sperre
  // zur Asset-Allokation darf fuer sie daher nie greifen, unabhaengig davon ob sie den
  // Fragebogen freiwillig ausgefuellt haben oder nicht.
  if(isInstitutionalClientExempt())return true;
  var riskState=null;
  try{
    riskState=await ensureStrategyReadyRiskForMandate(getActiveMandateId());
  }catch(e){
    showRiskSaveFeedback('Risikoprofil konnte nicht geladen werden: '+(e&&e.detail?e.detail:(e&&e.message?e.message:'?')), true);
    return false;
  }
  if(!riskState.risk){
    showRiskSaveFeedback(riskState.message||'Bitte zuerst ein aktuelles Risikoprofil speichern.', true);
    return false;
  }
  return true;
}
// A11Y-GP-001 (B2B-Trust-Audit Runde 3, 2026-10-05): Golden-Path-Stepper
// (.tnav .tstep) hatte keine native Tastatursemantik. handleTstepKeydown
// aktiviert denselben go()-Aufruf wie onclick, wenn der fokussierte Tab
// (role="tab", tabindex="0") per Enter oder Leertaste bedient wird.
function handleTstepKeydown(event,p,el){
  if(event.key==='Enter'||event.key===' '||event.key==='Spacebar'){
    event.preventDefault();
    go(p,el);
  }
}

async function go(p,b){
  if(p==='ub')p='cf';
  if(p==='sr')p='rv';
  if(!(await ensureRiskProfileBeforeAllocationNavigation(p)))return;
  if(typeof syncCcy==="function")syncCcy();
  Object.keys(pages).forEach(k=>{const el=document.getElementById('page-'+k);if(el)el.classList.remove('active');});
  const pg=document.getElementById('page-'+p);if(pg)pg.classList.add('active');
  const idx=pages[p];
  renderStepStates(p);
  setTimeout(initCharts,80);
  // AKTUALISIEREN-001 (2026-10-07): das Stammdaten-Dokumentenarchiv
  // (renderStammdatenDocumentArchive) haengt am State von refreshReviewUI(),
  // das sonst nur beim Besuch der Review-Seite laeuft -- ohne diesen Block
  // zeigte Stammdaten frisch archivierte Dokumente (z.B. nach automatischer
  // Archivierung beim Speichern, siehe ARCHIV-AUTOSAVE-001) erst nach einem
  // Umweg ueber Review, nicht beim direkten Besuch/Aktualisieren von Stammdaten.
  if(p==='sd'&&currentMandateId&&!isDemoMandateId(currentMandateId)){
    var sdMid=currentMandateId;
    setTimeout(function(){
      refreshReviewUI(sdMid).catch(function(e){console.warn('Stammdaten-Dokumentenarchiv-Refresh:',e);});
    },60);
  }
  if(p==='cf')setTimeout(function(){updateCfRiskContextSummary();},60);
  if(p==='cf'&&typeof recheckIstProjectionWithServer==='function')recheckIstProjectionWithServer(); // H9 N-892-01
  if(p==='cf')setTimeout(function(){
    if(strategyState&&strategyState.allocation&&!strategyState.dirty){
      applyAllocationEngineResult(strategyState.allocation);
      if(strategyState.recommendation)applyRecommendationEngineResult(strategyState.recommendation);
    }else{
      refreshBaselineChartFromClientDataForced();
    }
  },140);
  if(p==='rp'){
    renderRiskProfileClassificationUI();
    setTimeout(function(){applyGoalDerivedRiskHorizon(false);},60);
    setTimeout(function(){if(typeof calcRiskScore==='function')calcRiskScore();},120);
    if(currentMandateId&&!isDemoMandateId(currentMandateId)){
      var snapMid=currentMandateId;
      setTimeout(function(){
        loadCurrentRiskAssessment(snapMid,true).catch(function(e){console.warn('Risk profile hydration:',e);});
      },90);
    }
  }
  if(p==='al')setTimeout(function(){
    if(strategyState&&strategyState.dirty){
      if(strategyState.allocation){
        buildAT();
        buildQT('qt-modal');
        syncAllocationDonutFromStrategyState();
        updateProjectionChartsFromSimulation(strategyState.allocation);
        upgradeFanChartWithMonteCarlo(strategyState.allocation);
        renderAllocationCashflowTimeline(strategyState.allocation);
        renderEngineRuntimePanels(strategyState.allocation);
        renderStrategySummary();
        var dirtyBanner=document.getElementById('al-dirty-banner');
        if(dirtyBanner)dirtyBanner.style.display='';
        updateStrategyStatus('Änderungen erkannt: sichtbare Strategie bleibt bis «Anlagestrategie berechnen».',false);
        return;
      }
      // Bug-fix 2026-05-06: dirty + null allocation -> versuchen zu hydraten
      // statt stehen zu bleiben. refreshStrategyData(false,false) liest
      // gespeicherte Allokation aus dem Backend und behandelt 404/409 sauber.
      syncAllocationPendingViews();
      var dirtyBannerNull=document.getElementById('al-dirty-banner');
      if(dirtyBannerNull)dirtyBannerNull.style.display=strategyState.staleNotice?'':'none'; // E2E3-14: ohne Strategie/Ursache kein "veraltet"
      if(currentMandateId && !isDemoMandateId(currentMandateId)){
        refreshStrategyData(false,false);
      }else{
        updateStrategyStatus('Änderungen erkannt: sichtbare Strategie bleibt bis «Anlagestrategie berechnen».',false);
      }
      return;
    }
    refreshStrategyData(false,false);
  },120);
  if(p==='po')setTimeout(function(){refreshPortfolioFromStoredState();},140);
  if(p==='rv')setTimeout(function(){refreshReviewUI(currentMandateId||null);loadReviewSpiegel(currentMandateId||null);loadSrPage();},120);
  setTimeout(function(){normalizeVisibleMojibake(pg||document.body);},30);
}
function selC(el){document.querySelectorAll('.client').forEach(c=>c.classList.remove('active'));el.classList.add('active');}
// 2026-06-15 (#100): Einheitlicher, FÜHRENDER Leer-Zustand — sagt nicht nur «leer»,
// sondern was zu erfassen ist und warum es für die holistische Planung zählt.
function journeyEmptyHint(text){
  return '<div style="font-size:12px;color:var(--n5);line-height:1.55;padding:9px 11px;background:var(--bg);border:1px dashed var(--b1);border-radius:var(--r)">'+text+'</div>';
}
// 2026-06-15 (#53): Klick auf eine abgeleitete (AUTO) Cashflow-Zeile springt zur
// auslösenden Vermögensposition (Seite 2 «Vermögen») und hebt sie kurz hervor.
function jumpToWealthPosition(posId){
  if(!posId)return;
  try{ go('vg'); }catch(e){}
  setTimeout(function(){
    try{
      var row=document.querySelector('#page-vg .wr[data-posid="'+(window.CSS&&CSS.escape?CSS.escape(String(posId)):String(posId))+'"]');
      if(!row)return;
      row.scrollIntoView({behavior:'smooth',block:'center'});
      var prevBg=row.style.backgroundColor, prevTr=row.style.transition;
      row.style.transition='background-color 0.4s ease';
      row.style.backgroundColor='rgba(201,168,76,0.28)';
      setTimeout(function(){ row.style.backgroundColor=prevBg||''; setTimeout(function(){ row.style.transition=prevTr||''; },450); },1100);
    }catch(e){}
  },220);
}
var MOJIBAKE_REPLACEMENTS=[
  ['Ü','Ü'],['Ä','Ä'],['Ö','Ö'],['ü','ü'],['ä','ä'],['ö','ö'],['é','é'],['è','è'],['ê','ê'],
  ['«','«'],['»','»'],['·','·'],['Â',''],
  ['→','→'],['←','←'],['↗','↗'],['−','−'],['–','–'],['—','—'],['≥','≥'],['≤','≤'],
  ['✕','✕'],['✎','✎'],['✓','✓'],['⚠','⚠'],['âš ','⚠'],['•','•'],
  ['💼','💼'],['🏠','🏠'],['📈','📈'],['📋','📋'],['🏡','🏡'],['🏛','🏛'],['👴','👴'],['🏢','🏢'],['💻','💻']
];
function decodeMojibakeText(value){
  var text=String(value||'');
  MOJIBAKE_REPLACEMENTS.forEach(function(entry){
    text=text.split(entry[0]).join(entry[1]);
  });
  return text;
}
function normalizeVisibleMojibake(root){
  var scope=root||document.body;
  if(!scope)return;
  var walker=document.createTreeWalker(scope,NodeFilter.SHOW_TEXT,{
    acceptNode:function(node){
      var parent=node&&node.parentNode&&node.parentNode.nodeName;
      if(parent==='SCRIPT'||parent==='STYLE'||parent==='NOSCRIPT')return NodeFilter.FILTER_REJECT;
      return NodeFilter.FILTER_ACCEPT;
    }
  });
  var current;
  while((current=walker.nextNode())){
    var original=current.nodeValue||'';
    var decoded=decodeMojibakeText(original);
    if(decoded!==original)current.nodeValue=decoded;
  }
  Array.prototype.forEach.call(scope.querySelectorAll('[title],[placeholder]'),function(el){
    if(el.hasAttribute('title'))el.setAttribute('title',decodeMojibakeText(el.getAttribute('title')));
    if(el.hasAttribute('placeholder'))el.setAttribute('placeholder',decodeMojibakeText(el.getAttribute('placeholder')));
  });
}
// Privacy-by-Default (Banking-Standard, revDSG Art. 7): Kundennamen sind beim Start (Details: Git-Historie)
var THEME_STORAGE_KEY='ares.theme';
function getStoredTheme(){
  try{
    var v=localStorage.getItem(THEME_STORAGE_KEY);
    return (v==='dark'||v==='light')?v:null;
  }catch(e){ return null; }
}
function setStoredTheme(theme){
  try{ localStorage.setItem(THEME_STORAGE_KEY,theme); }catch(e){}
}
function getCurrentTheme(){
  return (document.documentElement.dataset.theme==='dark')?'dark':'light';
}
function applyTheme(theme,persist){
  var t=(theme==='dark')?'dark':'light';
  document.documentElement.dataset.theme=t;
  if(persist!==false)setStoredTheme(t);
  updateThemeToggleIcon();
  try{ refreshThemedChartColors(); }catch(e){}
}
function toggleTheme(){
  applyTheme(getCurrentTheme()==='dark'?'light':'dark',true);
}
function updateThemeToggleIcon(){
  var btn=document.getElementById('btn-theme-toggle');
  if(!btn)return;
  var isDark=getCurrentTheme()==='dark';
  // U+2600 SUN (zurueck zu hell) / U+263D FIRST QUARTER MOON (wechsle zu dunkel)
  btn.innerHTML=isDark?'&#9728;':'&#9789;';
  btn.title=isDark?'Zu Light Mode wechseln':'Zu Dark Mode wechseln';
  btn.setAttribute('aria-label',btn.title);
}
// HUD-Polish (2026-08-02): Wealthmanagement/Consulting-"Maske". Identische (Details: Git-Historie)
var PRESENTATION_MODE_STORAGE_KEY='ares.presentation_mode';
function getStoredPresentationMode(){
  try{
    var v=localStorage.getItem(PRESENTATION_MODE_STORAGE_KEY);
    return (v==='consulting'||v==='wealthmanagement')?v:null;
  }catch(e){ return null; }
}
function setStoredPresentationMode(mode){
  try{ localStorage.setItem(PRESENTATION_MODE_STORAGE_KEY,mode); }catch(e){}
}
function getCurrentPresentationMode(){
  return (document.documentElement.dataset.presentationMode==='consulting')?'consulting':'wealthmanagement';
}
function applyPresentationMode(mode,persist){
  var m=(mode==='consulting')?'consulting':'wealthmanagement';
  document.documentElement.dataset.presentationMode=m;
  if(persist!==false)setStoredPresentationMode(m);
  updatePresentationModeToggleLabel();
}
function togglePresentationMode(){
  applyPresentationMode(getCurrentPresentationMode()==='consulting'?'wealthmanagement':'consulting',true);
}
function updatePresentationModeToggleLabel(){
  var btn=document.getElementById('btn-presentation-mode-toggle');
  if(!btn)return;
  var isConsulting=getCurrentPresentationMode()==='consulting';
  btn.textContent=isConsulting?'Consulting':'Wealthmanagement';
  btn.title=isConsulting
    ?'Ansicht: Consulting (Depotüberwachung ausgeblendet) — klicken für Wealthmanagement'
    :'Ansicht: Wealthmanagement (mit Depot-Check & Live-Preisen) — klicken für Consulting';
  btn.setAttribute('aria-label',btn.title);
}
// Initialisiert die Praeferenz nach dem Login: Session-Override
// (localStorage) hat Vorrang; ohne Override greift der von der API beim
// Login mitgelieferte Firmen-Default (TokenResponse.
// tenant_default_presentation_mode, siehe routers/auth.py). Wird von
// initApp() aufgerufen (siehe dort) -- best-effort, darf initApp() nicht
// zum Absturz bringen.
function initPresentationModeFromLogin(){
  try{
    if(getStoredPresentationMode()){
      updatePresentationModeToggleLabel();
      return;
    }
    var tenantDefault=(typeof currentTenantDefaultPresentationMode!=='undefined')?currentTenantDefaultPresentationMode:null;
    applyPresentationMode(tenantDefault==='consulting'?'consulting':'wealthmanagement',false);
  }catch(e){
    updatePresentationModeToggleLabel();
  }
}
// AA-UX-COLORS-001: Anlageklassen- und SOLL-Farben. Quelle der Wahrheit sind
// die CSS-Tokens --ac-* / --soll (:root + [data-theme=dark]); AC_COLORS*
// spiegeln sie fuer Canvas/Chart.js (kennt keine CSS-Variablen) und fuer
// Druck-/PDF-Fenster ohne Stylesheet (dort immer die Hellwerte, Papier ist
// weiss). Gleichlauf CSS <-> JS <-> reporting/src/design/tokens.ts prueft
// tests/test_monolith_asset_class_colors.py.
var AC_COLORS={eq:'#1F3A5F',bd:'#B39455',re:'#7A4A2E',alt:'#5E6B45',liq:'#8E97A8',oth:'#6B4E71'};
var AC_COLORS_DARK={eq:'#3D6DB0',bd:'#CFBC94',re:'#BA7349',alt:'#8EA06C',liq:'#C2C7D0',oth:'#9B79A2'};
// Engine-Keys (Aktien/Obligationen/...), Depot-Check-Keys (equities/bonds/...)
// und Anzeigenamen ("Alternative / Gold", "Liquiditätsreserve") -> eq|bd|re|alt|liq|oth.
// Private Equity VOR "equit" pruefen (sonst landet PE bei Aktien).
function assetClassKey(label){
  var k=String(label||'').toLowerCase();
  if(k==='eq'||k==='bd'||k==='re'||k==='alt'||k==='liq'||k==='oth')return k;
  if(k.indexOf('private equity')>=0||k.indexOf('private_equity')>=0)return 'alt';
  if(k.indexOf('aktie')>=0||k.indexOf('equit')>=0)return 'eq';
  if(k.indexOf('oblig')>=0||k.indexOf('anleihe')>=0||k.indexOf('bond')>=0)return 'bd';
  if(k.indexOf('immob')>=0||k.indexOf('real_estate')>=0||k.indexOf('realestate')>=0)return 're';
  if(k.indexOf('liquid')>=0||k.indexOf('cash')>=0)return 'liq';
  if(k.indexOf('altern')>=0||k.indexOf('gold')>=0||k.indexOf('edelmetall')>=0)return 'alt';
  return 'oth';
}
function _acIsDarkTheme(){
  try{ return document.documentElement.dataset.theme==='dark'; }catch(e){ return false; }
}
// HTML im Hauptfenster: CSS-Variable -> folgt dem Theme ohne Neuaufbau.
function assetClassCssVar(label){ return 'var(--ac-'+assetClassKey(label)+')'; }
// Canvas/Chart.js: aufgeloester Farbwert des aktuellen Themes.
function assetClassColor(label){
  var key=assetClassKey(label);
  return (_acIsDarkTheme()?AC_COLORS_DARK:AC_COLORS)[key];
}
// Druck/PDF (eigenes Fenster, weisses Papier): immer Hellwert.
function assetClassPrintColor(label){ return AC_COLORS[assetClassKey(label)]; }
// Textfarbe AUF einer Klassenflaeche (WCAG AA >= 4.5:1): Weiss auf den dunklen
// Tokens, Navy-Tinte auf Gold/Grau (hell) bzw. tiefste Navy-Tinte (#0A1524) auf
// allen Dark-Tokens ausser Aktien (Terrakotta-dark braucht die dunklere Tinte).
function assetClassTextOn(label,print){
  var key=assetClassKey(label);
  if(!print&&_acIsDarkTheme())return key==='eq'?'#FFFFFF':'#0A1524';
  return (key==='bd'||key==='liq')?'#0F1E34':'#FFFFFF';
}
// SOLL-Strategie = Brand-Akzent Gold (= --soll); optional mit Alpha (Baender/
// Flaechen). Werte bewusst lokal (keine Globals), damit die Funktion auch
// isoliert (Node-Contract-Tests) lauffaehig ist.
function sollColor(alpha,print){
  var hex=(!print&&_acIsDarkTheme())?'#D9B869':'#8A6A1F';
  return alpha==null?hex:hexWithAlpha(hex,alpha);
}
function hexWithAlpha(hex,alpha){
  var h=String(hex||'').replace('#','');
  if(h.length!==6)return hex;
  return 'rgba('+parseInt(h.slice(0,2),16)+','+parseInt(h.slice(2,4),16)+','+parseInt(h.slice(4,6),16)+','+alpha+')';
}
// Chart.js rendert auf <canvas> und kennt daher keine CSS-Variablen -- Farben
// muessen als aufgeloeste Strings uebergeben werden. --chart-axis/--chart-grid
// haben KEINE verschachtelten var()-Referenzen (anders als z.B. --text-muted),
// darum liefert getComputedStyle hier zuverlaessig den fertigen Farbwert.
function chartAxisColor(){
  try{
    var v=getComputedStyle(document.documentElement).getPropertyValue('--chart-axis').trim();
    return v||'#7a8299';
  }catch(e){ return '#7a8299'; }
}
function chartGridColor(){
  try{
    var v=getComputedStyle(document.documentElement).getPropertyValue('--chart-grid').trim();
    return v||'rgba(15,30,52,0.05)';
  }catch(e){ return 'rgba(15,30,52,0.05)'; }
}
// Best-effort Recolor bereits gezeichneter Charts bei Theme-Wechsel (ohne
// Neuaufbau/Neu-Navigation). Grenzen bewusst klein gehalten (kein Over-
// Engineering): Achsen-/Gridfarbe sowie die Token-Farben mit Dark-Variante
// (SOLL-Serien, Anlageklassen-Donut, AA-UX-COLORS-001). Uebrige Serienfarben
// bleiben unveraendert.
function refreshThemedChartColors(){
  if(typeof charts==='undefined'||!charts)return;
  var axisColor=chartAxisColor(), gridColor=chartGridColor();
  ['sollistSoll','sollistIst','ist','aaCurrent','opt'].forEach(function(key){
    var ch=charts[key];
    if(!ch||!ch.options||!ch.options.scales)return;
    ['x','y'].forEach(function(axisKey){
      var scale=ch.options.scales[axisKey];
      if(!scale)return;
      if(scale.ticks)scale.ticks.color=axisColor;
      if(scale.grid&&('color' in scale.grid))scale.grid.color=gridColor;
    });
    // AA-UX-COLORS-001: SOLL-Serien (markiert mit _sollTone) und Anlageklassen-
    // Donut folgen dem Theme -- das sind Bedeutungsfarben mit Dark-Variante.
    (ch.data&&Array.isArray(ch.data.datasets)?ch.data.datasets:[]).forEach(function(ds){
      if(ds&&ds._sollTone){
        ds.borderColor=sollColor(ds._sollTone.border);
        ds.backgroundColor=ds._sollTone.bg==null?'transparent':sollColor(ds._sollTone.bg);
      }
    });
    try{ ch.update(); }catch(e){}
  });
  try{
    if(Array.isArray(alloc))alloc.forEach(function(r){ if(r&&assetClassKey(r.n)!=='oth')r.c=assetClassColor(r.n); });
    if(typeof syncAllocationDonutFromStrategyState==='function')syncAllocationDonutFromStrategyState();
  }catch(e){}
}
function initPrefSummaryText(){
  var prefSummary=document.getElementById('sd-pref-summary');
  if(prefSummary){
    var prefBody=prefSummary.parentElement;
    var prefHeader=prefBody&&prefBody.previousElementSibling;
    var prefHeaderMeta=prefHeader?prefHeader.querySelector('span[style*="font-size:12px"]'):null;
    if(prefHeaderMeta)prefHeaderMeta.textContent='Nächster Fachschritt in Asset Allokation';
    var prefCopy=prefSummary.nextElementSibling;
    if(prefCopy)prefCopy.textContent='ESG, Ausschlüsse, Währung, Tilts und Bandbreiten werden in der Asset Allokation fachlich definiert. Von hier aus gehen Sie direkt zum nächsten Schritt.';
  }
}

function initDomLayout(){
  var content=document.querySelector('main.content');
  var sdPage=document.getElementById('page-sd');
  var vgPage=document.getElementById('page-vg');
  var cfPage=document.getElementById('page-cf');
  var cfTemplate=document.getElementById('cf-combined-template');
  var rpPage=document.getElementById('page-rp');
  if(!content||!sdPage||!vgPage||!cfPage||!cfTemplate||!rpPage)return;

  var wealthCard=sdPage.querySelector('.pad > .card.mb');
  var wealthSlot=vgPage.querySelector('[data-slot="wealth"]');
  if(wealthCard&&wealthSlot&&wealthCard.parentNode!==wealthSlot)wealthSlot.appendChild(wealthCard);

  var templatePad=cfTemplate.querySelector('.pad');
  var templateGrid=templatePad?templatePad.querySelector('div[style*="grid-template-columns:1fr 340px"]'):null;
  var templateLeft=templateGrid?templateGrid.firstElementChild:null;
  var cfPad=cfPage.querySelector('.pad');
  var cfIntro=cfPad?cfPad.firstElementChild:null;
  var cfSlot=cfPage.querySelector('[data-slot="cashflows"]');
  var combinedSlot=document.getElementById('cf-goals-projection')||cfPage.querySelector('[data-slot="goals-projection"]');
  var cashflowHudSlot=document.getElementById('cf-cashflow-hud-slot');
  if(cfPad)cfPad.classList.add('cashflow-client-layout');
  if(cfIntro&&cfIntro.parentNode===cfPad){cfIntro.classList.add('client-summary','cf-client-intro');cfIntro.removeAttribute('style');}
  if(cfSlot){cfSlot.classList.remove('g2');cfSlot.classList.add('cashflow-lists');}
  if(combinedSlot){combinedSlot.classList.add('cashflow-chart-panel');combinedSlot.removeAttribute('style');}
  if(templateLeft&&cfSlot){
    Array.prototype.slice.call(templateLeft.children).forEach(function(card){
      if(card&&card.classList&&card.classList.contains('card')&&card.parentNode!==cfSlot)cfSlot.appendChild(card);
    });
  }
  if(cfSlot){
    var incomeCard=document.getElementById('zufluss-rows');
    incomeCard=incomeCard?incomeCard.closest('.card'):null;
    var expenseCard=document.getElementById('abfluss-rows');
    expenseCard=expenseCard?expenseCard.closest('.card'):null;
    var goalsCard=document.getElementById('zl');
    goalsCard=goalsCard?goalsCard.closest('.card'):null;
    if(incomeCard)incomeCard.classList.add('cf-income-card');
    if(expenseCard)expenseCard.classList.add('cf-expense-card');
    if(goalsCard)goalsCard.classList.add('cf-goals-card');
    var incomeTitle=incomeCard?incomeCard.querySelector('.cht'):null;
    var expenseTitle=expenseCard?expenseCard.querySelector('.cht'):null;
    var goalsTitle=goalsCard?goalsCard.querySelector('.cht'):null;
    if(incomeTitle)incomeTitle.textContent='Einnahmen';
    if(expenseTitle)expenseTitle.textContent='Ausgaben';
    if(goalsTitle)goalsTitle.textContent='Ziele';
    var incomeAdd=incomeCard?incomeCard.querySelector('.chd button'):null;
    var expenseAdd=expenseCard?expenseCard.querySelector('.chd button.btn-p'):null;
    var goalAdd=goalsCard?goalsCard.querySelector('.chd button.btn-p'):null;
    if(incomeAdd)incomeAdd.textContent='+ Einnahme';
    if(expenseAdd)expenseAdd.textContent='+ Ausgabe';
    if(goalAdd){goalAdd.textContent='Ziel erfassen';goalAdd.style.removeProperty('display');}
    function ensureCashflowSectionHeading(id,kicker,title,copy,beforeNode){
      var heading=document.getElementById(id);
      if(!heading){
        heading=document.createElement('div');
        heading.id=id;
        heading.className='cf-section-heading';
        heading.innerHTML='<div><div class="cf-section-kicker">'+kicker+'</div><div class="cf-section-title">'+title+'</div></div><div class="cf-section-copy">'+copy+'</div>';
      }
      if(beforeNode&&heading.parentNode!==cfSlot)cfSlot.insertBefore(heading,beforeNode);
      return heading;
    }
    ensureCashflowSectionHeading('cf-ledger-heading','Cashflow','Einnahmen & Ausgaben','Alle laufenden und einmaligen Zahlungsstr&ouml;me im direkten Vergleich.',incomeCard||cfSlot.firstChild);
    ensureCashflowSectionHeading('cf-goals-heading','Planung','Ziele','Nach Bedeutung ordnen. Die Erreichbarkeit folgt aus Strategie und Risikoprofil.',goalsCard);
  }
  if(templateLeft&&templateLeft.parentNode&&templateLeft.children.length===0)templateLeft.parentNode.removeChild(templateLeft);
  var templateKpis=templatePad?templatePad.querySelector('.kpir'):null;
  var cfRiskSummary=document.getElementById('cf-risk-context-summary');
  if(combinedSlot){
    if(templateGrid){
      templateGrid.classList.add('projection-grid');
      templateGrid.style.gridTemplateColumns='1fr';
    }
    if(templateKpis&&templateKpis.parentNode!==combinedSlot)combinedSlot.appendChild(templateKpis);
    if(templateGrid&&templateGrid.parentNode!==combinedSlot)combinedSlot.appendChild(templateGrid);
    if(cfRiskSummary&&cfRiskSummary.parentNode!==combinedSlot)combinedSlot.appendChild(cfRiskSummary);
  }
  var cashflowHud=document.getElementById('cf-projection');
  if(cashflowHudSlot&&cashflowHud&&cashflowHud.parentNode!==cashflowHudSlot)cashflowHudSlot.appendChild(cashflowHud);
  var cfHeaderTitle=cfPage.querySelector('.ph-t');
  if(cfHeaderTitle)cfHeaderTitle.textContent='Einnahmen, Ausgaben und Ziele';
  var cfHeaderSubtitle=cfPage.querySelector('.ph-s');
  if(cfHeaderSubtitle)cfHeaderSubtitle.textContent='Zahlungsstr\u00f6me ordnen \u00b7 Ziele priorisieren \u00b7 IST-Situation verstehen';
  var cfHeaderNext=cfPage.querySelector('.ph-r .btn-p');
  if(cfHeaderNext){cfHeaderNext.textContent='Weiter zum Risikoprofil \u2192';cfHeaderNext.setAttribute('x-click',"go('rp')");}
  var cfNavNext=cfPage.querySelector('.cnav .btn-p');
  if(cfNavNext){cfNavNext.textContent='Weiter zum Risikoprofil \u2192';cfNavNext.setAttribute('x-click',"go('rp')");}

  var sdHeaderNext=sdPage.querySelector('.ph-r .btn-p');
  if(sdHeaderNext){sdHeaderNext.textContent='Vermögen →';sdHeaderNext.setAttribute('x-click',"go('vg')");}
  var sdNavNext=sdPage.querySelector('.cnav .btn-p');
  if(sdNavNext){sdNavNext.textContent='Vermögen →';sdNavNext.setAttribute('x-click',"go('vg')");}

  var hiddenGoalsStep=document.querySelector('.tnav .tstep[data-page="ub"]');
  if(hiddenGoalsStep){
    hiddenGoalsStep.style.display='none';
    var prevSep=hiddenGoalsStep.previousElementSibling;
    if(prevSep&&prevSep.classList&&prevSep.classList.contains('tsep'))prevSep.style.display='none';
  }
  var cfStep=document.querySelector('.tnav .tstep[data-page="cf"]');
  if(cfStep){
    var cfLabel=cfStep.childNodes[1];
    if(cfLabel&&cfLabel.nodeType===Node.TEXT_NODE)cfLabel.nodeValue='Cashflows & Ziele';
  }

  var rpHeaderNext=rpPage.querySelector('.ph-r .btn-p');
  if(rpHeaderNext){rpHeaderNext.textContent='Weiter zur Asset Allokation →';rpHeaderNext.setAttribute('x-click',"go('al')");}
  var rpNavBack=rpPage.querySelector('.cnav .btn');
  if(rpNavBack)rpNavBack.setAttribute('x-click',"go('cf')");
  var rpNavNext=rpPage.querySelector('.cnav .btn-p');
  if(rpNavNext){rpNavNext.textContent='Weiter zur Asset Allokation →';rpNavNext.setAttribute('x-click',"go('al')");}
  var rpStepHint=rpPage.querySelector('.card .cbody div[style*="margin-bottom:10px"]');
  if(rpStepHint)rpStepHint.innerHTML='Strategische Soll-Quoten und Building Blocks werden in der <strong>Asset Allokation</strong> im nachfolgenden Strategiemodul definiert.';
  var goalProgressValue=document.getElementById('kpi-goal-progress');
  var goalProgressCard=goalProgressValue&&goalProgressValue.closest('.kpi');
  if(goalProgressCard){
    goalProgressCard.setAttribute('x-click',"go('cf')");
    goalProgressCard.setAttribute('title','Zu Cashflows, Zielen und Prognose');
  }
  var projectionHeader=combinedSlot?combinedSlot.querySelector('.card.mb .cht'):null;
  var projectionHeaderMeta=projectionHeader?projectionHeader.nextElementSibling:null;
  if(projectionHeader)projectionHeader.textContent='IST-Situation';
if(projectionHeaderMeta&&projectionHeaderMeta.textContent)projectionHeaderMeta.textContent='Verm\u00f6gensentwicklung mit heutiger Struktur und den erfassten Zahlungsstr\u00f6men';
  if(combinedSlot){
    Array.prototype.forEach.call(combinedSlot.querySelectorAll('.cht'),function(node){
      var text=String(node.textContent||'').trim();
      if(text==='Ziele & Zielerreichung')node.textContent='Ziele & Prioritäten';
      if(text==='Zielerreichung IST'){
        var card=node.closest('.card');
        if(card)card.style.display='none';
      }
    });
  }
  var projectionCanvas=combinedSlot?combinedSlot.querySelector('#ch-ist'):null;
  var projectionBody=projectionCanvas&&projectionCanvas.closest('.cbody');
  var projectionStats=projectionBody&&projectionBody.children&&projectionBody.children[2]?projectionBody.children[2]:null;
  if(projectionStats&&projectionStats.children&&projectionStats.children.length>=5){
    projectionStats.style.gridTemplateColumns='repeat(2,minmax(0,1fr))';
    if(projectionStats.children[0]&&projectionStats.children[0].children&&projectionStats.children[0].children[0])projectionStats.children[0].children[0].textContent='Aktuelle Prognose';
if(projectionStats.children[2]&&projectionStats.children[2].children&&projectionStats.children[2].children[0])projectionStats.children[2].children[0].textContent='Ø Rendite Mix';
    if(projectionStats.children[1])projectionStats.children[1].style.display='none';
    if(projectionStats.children[3])projectionStats.children[3].style.display='none';
    if(projectionStats.children[4])projectionStats.children[4].style.display='none';
  }
  ensureRiskHorizonHint();
  applyGoalDerivedRiskHorizon(false);
  normalizeVisibleMojibake(content);
}

// MODALS
function om(id){
  if(id&&prepareModalBeforeOpen(id)===false)return;
  if(typeof syncCcy==="function")syncCcy();
  if(typeof aresUnsavedModalOpened==='function')aresUnsavedModalOpened(id); // H9 N-892-06
  const el=document.getElementById(id);
  if(el)el.classList.add('open');
}
function cm(id){
  const el=document.getElementById(id);
  if(el)el.classList.remove('open');
  if(id&&typeof cleanupModalAfterClose==='function')cleanupModalAfterClose(id);
}
// UI-DIALOG-SERVICE (AUDIT-FIX no-native-dialogs): Electron unterstuetzt die (Details: Git-Historie)
var uiDialogState={active:null,queue:[]};
function uiDialogNormalizeOpts(opts){
  if(opts==null||typeof opts!=='object')return {message:String(opts==null?'':opts)};
  return opts;
}
function uiDialogValidate(value,opts){
  var o=opts||{};
  var v=String(value==null?'':value).trim();
  var min=Number(o.minLength||0);
  if(o.required&&!v)return String(o.requiredMessage||'Bitte ausfüllen.');
  if(min>0&&v.length<min)return String(o.minLengthMessage||('Bitte mindestens '+min+' Zeichen eingeben.'));
  return '';
}
function uiDialogEnsure(){
  var existing=document.getElementById('m-ui-dialog');
  if(existing)return existing;
  if(!document.createElement||!document.body)return null;
  var wrap=document.createElement('div');
  wrap.id='m-ui-dialog';
  wrap.className='overlay';
  wrap.dataset.locked='1';
  wrap.style.zIndex='9500';
  wrap.setAttribute('x-click','$self();uiDialogCancel()');
  wrap.setAttribute('x-keydown','uiDialogKeydown(event)');
  wrap.innerHTML='<div class="modal" id="m-ui-dialog-box" role="dialog" aria-modal="true" aria-labelledby="m-ui-dialog-title" aria-describedby="m-ui-dialog-msg" style="max-width:460px">'
    + '<div class="mhd"><div class="mtitle" id="m-ui-dialog-title"></div><button class="mx" type="button" id="m-ui-dialog-x" aria-label="Schliessen" x-click="uiDialogCancel()">&#10005;</button></div>'
    + '<div class="mbody">'
    + '<div id="m-ui-dialog-msg" style="font-size:12px;color:var(--n7);white-space:pre-wrap;line-height:1.45"></div>'
    + '<div id="m-ui-dialog-input-wrap" style="display:none;margin-top:10px">'
    + '<input class="fi" id="m-ui-dialog-input" type="text" autocomplete="off" aria-describedby="m-ui-dialog-error" style="width:100%;box-sizing:border-box">'
    + '<div id="m-ui-dialog-error" role="alert" style="display:none;font-size:12px;color:var(--neg);margin-top:6px"></div>'
    + '</div>'
    + '</div>'
    + '<div class="mfooter"><button class="btn" type="button" id="m-ui-dialog-cancel" x-click="uiDialogCancel()">Abbrechen</button><button class="btn-p" type="button" id="m-ui-dialog-ok" x-click="uiDialogSubmit()">OK</button></div>'
    + '</div>';
  document.body.appendChild(wrap);
  return wrap;
}
function uiDialogSetVisible(el,visible){if(el&&el.style)el.style.display=visible?'':'none';}
function uiDialogShow(req){
  uiDialogState.active=req;
  var o=req.opts;
  try{req.returnFocus=document.activeElement||null;}catch(e){req.returnFocus=null;}
  var title=document.getElementById('m-ui-dialog-title');
  var box=document.getElementById('m-ui-dialog-box');
  var msg=document.getElementById('m-ui-dialog-msg');
  var wrap=document.getElementById('m-ui-dialog-input-wrap');
  var input=document.getElementById('m-ui-dialog-input');
  var err=document.getElementById('m-ui-dialog-error');
  var ok=document.getElementById('m-ui-dialog-ok');
  var cancel=document.getElementById('m-ui-dialog-cancel');
  var fallbackTitle=req.kind==='prompt'?'Eingabe':(req.kind==='alert'?'Hinweis':'Bestätigung');
  if(title)title.textContent=String(o.title||fallbackTitle);
  if(box&&box.setAttribute)box.setAttribute('role',req.kind==='prompt'?'dialog':'alertdialog');
  if(msg)msg.textContent=String(o.message||'');
  uiDialogSetVisible(wrap,req.kind==='prompt');
  if(input){
    input.value=o.defaultValue!=null?String(o.defaultValue):'';
    if(input.setAttribute){
      input.setAttribute('aria-label',String(o.inputLabel||o.message||fallbackTitle));
      input.setAttribute('aria-invalid','false');
      if(o.required||Number(o.minLength||0)>0)input.setAttribute('aria-required','true');
      else if(input.removeAttribute)input.removeAttribute('aria-required');
    }
  }
  if(err){err.textContent='';uiDialogSetVisible(err,false);}
  if(ok)ok.textContent=String(o.okLabel||'OK');
  if(cancel){cancel.textContent=String(o.cancelLabel||'Abbrechen');uiDialogSetVisible(cancel,req.kind!=='alert');}
  var overlay=document.getElementById('m-ui-dialog');
  try{if(overlay&&document.body&&overlay.parentNode===document.body)document.body.appendChild(overlay);}catch(e){}
  om('m-ui-dialog');
  try{
    if(req.kind==='prompt'&&input){input.focus();if(input.select)input.select();}
    else if(ok&&ok.focus)ok.focus();
  }catch(e){}
}
function uiDialogClose(result){
  var req=uiDialogState.active;
  if(!req)return;
  uiDialogState.active=null;
  cm('m-ui-dialog');
  try{if(req.returnFocus&&req.returnFocus.focus)req.returnFocus.focus();}catch(e){}
  try{req.resolve(result);}catch(e){}
  var next=uiDialogState.queue.shift();
  if(next)uiDialogShow(next);
}
function uiDialogOpen(kind,opts){
  return new Promise(function(resolve){
    var req={kind:kind,opts:uiDialogNormalizeOpts(opts),resolve:resolve};
    if(!uiDialogEnsure()){
      // Ohne DOM kein Dialog: fail-closed (keine Aktion, keine Eingabe).
      resolve(kind==='confirm'?false:(kind==='prompt'?null:undefined));
      return;
    }
    if(uiDialogState.active){uiDialogState.queue.push(req);return;}
    uiDialogShow(req);
  });
}
function uiDialogSubmit(){
  var req=uiDialogState.active;
  if(!req)return;
  if(req.kind==='prompt'){
    var input=document.getElementById('m-ui-dialog-input');
    var value=String(input&&input.value!=null?input.value:'');
    var issue=uiDialogValidate(value,req.opts);
    if(issue){
      var err=document.getElementById('m-ui-dialog-error');
      if(err){err.textContent=issue;uiDialogSetVisible(err,true);}
      try{if(input){if(input.setAttribute)input.setAttribute('aria-invalid','true');input.focus();}}catch(e){}
      return;
    }
    uiDialogClose(value);
    return;
  }
  uiDialogClose(req.kind==='confirm'?true:undefined);
}
function uiDialogCancel(){
  var req=uiDialogState.active;
  if(!req)return;
  uiDialogClose(req.kind==='confirm'?false:(req.kind==='prompt'?null:undefined));
}
function uiDialogKeydown(event){
  if(!uiDialogState.active||!event)return;
  var target=event.target||null;
  var targetId=target&&target.id?String(target.id):'';
  if(event.key==='Escape'){
    if(event.preventDefault)event.preventDefault();
    if(event.stopPropagation)event.stopPropagation();
    uiDialogCancel();
    return;
  }
  if(event.key==='Enter'){
    // Enter auf Abbrechen/Schliessen loest deren eigenen Klick aus.
    if(targetId==='m-ui-dialog-cancel'||targetId==='m-ui-dialog-x')return;
    if(event.preventDefault)event.preventDefault();
    uiDialogSubmit();
    return;
  }
  if(event.key==='Tab'){
    var ids=['m-ui-dialog-x'];
    if(uiDialogState.active.kind==='prompt')ids.push('m-ui-dialog-input');
    if(uiDialogState.active.kind!=='alert')ids.push('m-ui-dialog-cancel');
    ids.push('m-ui-dialog-ok');
    var idx=ids.indexOf(targetId);
    var nextIdx=event.shiftKey?(idx<=0?ids.length-1:idx-1):(idx<0||idx>=ids.length-1?0:idx+1);
    var nextEl=document.getElementById(ids[nextIdx]);
    if(nextEl&&nextEl.focus){
      if(event.preventDefault)event.preventDefault();
      nextEl.focus();
    }
  }
}
function uiConfirm(opts){return uiDialogOpen('confirm',opts);}
function uiPrompt(opts){return uiDialogOpen('prompt',opts);}
function uiAlert(opts){
  var o=uiDialogNormalizeOpts(opts);
  var level=String(o.level||'info').toLowerCase();
  if(o.modal!==true&&typeof showAppNotice==='function'){
    var notice=null;
    try{notice=showAppNotice({level:level,message:o.message,title:o.title});}catch(e){notice=null;}
    if(notice)return Promise.resolve();
  }
  return uiDialogOpen('alert',o);
}
document.querySelectorAll('.overlay').forEach(o=>o.addEventListener('click',function(e){if(e.target===this&&this.dataset.locked!=='1')this.classList.remove('open');}));

// Q / FP
function sq(el,g){
  el.closest('.qopts').querySelectorAll('.qopt').forEach(o=>o.classList.remove('sel'));
  el.classList.add('sel');
  riskAssessmentUiDirty = true;
  if(g==='q5'||g==='rf-horizon')riskHorizonTouched=true;
  // Live-Berechnung Risikoprofil nach jeder Antwort
  if(typeof calcRiskScore==='function') calcRiskScore();
}
function selFP(el){document.querySelectorAll('.fpv').forEach(v=>v.classList.remove('active'));el.classList.add('active');}

function isDemoClientId(id){
  var v=String(id||'');
  return !id||v.indexOf('local-')===0||v.indexOf('demo-')===0||v.indexOf('HH-')===0;
}
function isDemoMandateId(id){
  var v=String(id||'');
  return !id||v.indexOf('local-')===0||v.indexOf('demo-')===0;
}

// DELETE
// DRAG GOALS
function setupDrag(){
  const list=document.getElementById('zl');if(!list)return;
  let drag=null;
  list.querySelectorAll('.goal').forEach(row=>{
    row.addEventListener('dragstart',function(e){
      // CASHFLOW-GOAL-INCLUDE-TOGGLE-001-DRAG-FIX: siehe identischer Kommentar
      // in setupCashflowDragList() -- ohne diesen Ausschluss hijackt ein Klick
      // auf den Include-Switch (oder die Bearbeiten-/Entfernen-Buttons) der
      // Zeilen-Drag den Klick, sobald sich die Maus dabei minimal bewegt.
      if(e&&e.target&&e.target.closest&&e.target.closest('button,.inc-switch')){
        e.preventDefault();
        return;
      }
      drag=this;this.style.opacity='0.4';
    });
    row.addEventListener('dragend',function(){this.style.opacity='1';});
    row.addEventListener('dragover',e=>e.preventDefault());
    row.addEventListener('drop',function(e){e.preventDefault();if(drag&&drag!==this){list.insertBefore(drag,this);renum();persistGoalOrder();}});
  });
}
// GOAL-RANK-HARDNESS-ROUNDTRIP-001: Drag-Reorder schreibt die ganze Reihenfolge atomar (PUT goals/order, CAS ueber expected_goal_ids); bei Fehler sichtbarer Rollback auf den Serverstand.
async function persistGoalOrder(){var mid=getActiveMandateId();var before=(currentGoals||[]).map(function(g){return String(g.id||'');});var ids=Array.prototype.map.call(document.querySelectorAll('#zl .goal[data-goalid]'),function(r){return r.getAttribute('data-goalid')||'';});var byId={};(currentGoals||[]).forEach(function(g){byId[String(g.id||'')]=g;});if(!mid||isDemoMandateId(mid)){currentGoals=ids.map(function(id,i){return Object.assign({},byId[id],{rank:i+1});});renderGoalList(currentGoals,true);return true;}try{var saved=await API.put('/mandates/'+mid+'/goals/order',{goal_ids:ids,expected_goal_ids:before});if(Array.isArray(saved))currentGoals=saved.slice();renderGoalList(currentGoals,false);syncAllocationPendingViews();markStrategyDirty('Ziel-Reihenfolge geändert. Die angezeigte Soll-Allokation ist noch der alte Stand - bitte Anlagestrategie neu berechnen.',true);return true;}catch(e){try{showAppError('Fehler: '+goalSaveErrorText(e),{title:'Reihenfolge nicht gespeichert'});}catch(noticeErr){}await refreshGoalsUI(mid);return false;}}
function renum(){
  document.querySelectorAll('#zl .goal').forEach((r,i)=>{
    const pd=r.querySelector('.pd');if(pd){pd.textContent=i+1;pd.className='pd '+(i<2?'p1':i<4?'p2':'p3');}
  });
}
function cashflowOrderStorageKey(type){
  return 'ares.cashflow-order.'+String(getActiveClientId()||'demo')+'.'+String(type||'all');
}
function storedCashflowOrder(type){
  try{
    var raw=localStorage.getItem(cashflowOrderStorageKey(type));
    var parsed=raw?JSON.parse(raw):[];
    return Array.isArray(parsed)?parsed.map(String):[];
  }catch(e){
    return [];
  }
}
function sortCashflowsByStoredOrder(items,type){
  var order=storedCashflowOrder(type);
  if(!order.length)return (items||[]).slice();
  var rank={};
  order.forEach(function(id,index){rank[String(id)]=index;});
  return (items||[]).map(function(item,index){return {item:item,index:index};}).sort(function(a,b){
    var aId=String(a.item&&a.item.id||'');
    var bId=String(b.item&&b.item.id||'');
    var aRank=Object.prototype.hasOwnProperty.call(rank,aId)?rank[aId]:Number.MAX_SAFE_INTEGER;
    var bRank=Object.prototype.hasOwnProperty.call(rank,bId)?rank[bId]:Number.MAX_SAFE_INTEGER;
    return aRank===bRank?a.index-b.index:aRank-bRank;
  }).map(function(entry){return entry.item;});
}
function persistCashflowOrder(containerId,type){
  var list=document.getElementById(containerId);
  if(!list)return;
  var ids=Array.prototype.map.call(list.querySelectorAll('.cf-row[data-cfid]'),function(row){
    return String(row.getAttribute('data-cfid')||'');
  }).filter(Boolean);
  try{localStorage.setItem(cashflowOrderStorageKey(type),JSON.stringify(ids));}catch(e){}
}
function setupCashflowDragList(containerId,type){
  var list=document.getElementById(containerId);
  if(!list)return;
  var dragging=null;
  Array.prototype.forEach.call(list.querySelectorAll('.cf-row[data-cfid]'),function(row){
    row.setAttribute('draggable','true');
    row.setAttribute('title','Ziehen, um die Reihenfolge zu \u00e4ndern');
    row.ondragstart=function(ev){
      // CASHFLOW-GOAL-INCLUDE-TOGGLE-001-DRAG-FIX: der Include-Switch ist ein
      // <label>, kein <button> -- ohne diesen Ausschluss startete ein Klick auf
      // den Switch (sobald die Maus sich dabei minimal bewegt, wie bei jedem
      // echten Mausklick ueblich) stattdessen den HTML5-Drag der ganzen Zeile,
      // was den click/change-Event auf der Checkbox unterdrueckt -- der Switch
      // liess sich dadurch nicht zuverlaessig ein-/ausschalten.
      if(ev&&ev.target&&ev.target.closest&&ev.target.closest('button,.inc-switch')){
        ev.preventDefault();
        return;
      }
      dragging=row;
      row.classList.add('is-dragging');
      if(ev&&ev.dataTransfer){
        ev.dataTransfer.effectAllowed='move';
        ev.dataTransfer.setData('text/plain',row.getAttribute('data-cfid')||'');
      }
    };
    row.ondragend=function(){
      row.classList.remove('is-dragging');
      dragging=null;
      persistCashflowOrder(containerId,type);
    };
  });
  list.ondragover=function(ev){
    if(!dragging)return;
    ev.preventDefault();
    var rows=Array.prototype.slice.call(list.querySelectorAll('.cf-row[data-cfid]:not(.is-dragging)'));
    var before=rows.find(function(row){
      var rect=row.getBoundingClientRect();
      return ev.clientY<rect.top+(rect.height/2);
    });
    if(before)list.insertBefore(dragging,before);
    else list.appendChild(dragging);
  };
  list.ondrop=function(ev){
    if(ev)ev.preventDefault();
    persistCashflowOrder(containerId,type);
  };
}

// DATA
let alloc=[
  {n:'Liquiditätsreserve',c:assetClassColor('liq'),ist:5,soll:7,chf:142500},
  {n:'Aktien (global+CH)',c:assetClassColor('eq'),ist:53,soll:45,chf:1510500},
  {n:'Anleihen / Defensiv',c:assetClassColor('bd'),ist:10,soll:15,chf:285000},
  {n:'Immobilien (ind.)',c:assetClassColor('re'),ist:8,soll:8,chf:228000},
  {n:'Alternative / Gold',c:assetClassColor('alt'),ist:6,soll:6,chf:171000},
  {n:'Private Equity',c:assetClassColor('alt'),ist:6,soll:7,chf:171000},
  {n:'Externe Mandate',c:assetClassColor('oth'),ist:2,soll:2,chf:57000},
];
let TOTAL=0; // Live-Test 2026-11 M1: kein Demo-Startwert (frueher 2'848'000)
let TOTAL_CCY=null; // G7 N4: Waehrung von TOTAL (Positions-Rohsumme bzw. Allokation)
let quoten=[
  {n:'Liquiditätsreserve',c:assetClassColor('liq'),ist:5,min:5,ziel:7,max:10},
  {n:'Aktien Schweiz',c:assetClassColor('eq'),ist:18,min:10,ziel:15,max:25},
  {n:'Aktien Global',c:assetClassColor('eq'),ist:35,min:25,ziel:30,max:40},
  {n:'Obligationen CHF',c:assetClassColor('bd'),ist:6,min:8,ziel:10,max:15},
  {n:'Obligationen Global',c:assetClassColor('bd'),ist:4,min:3,ziel:5,max:8},
  {n:'Immobilien (ind.)',c:assetClassColor('re'),ist:8,min:5,ziel:8,max:12},
  {n:'Alternative / Gold',c:assetClassColor('alt'),ist:6,min:3,ziel:6,max:10},
  {n:'Private Equity',c:assetClassColor('alt'),ist:6,min:0,ziel:7,max:15},
  {n:'Externe Mandate',c:assetClassColor('oth'),ist:2,min:0,ziel:2,max:5},
];
const budget=[
  {cat:'Wohnen',items:[{n:'Miete / Nebenkosten',m:0}]},
  {cat:'Familie',items:[{n:'Kinderbetreuung',m:0},{n:'Alimente',m:0}]},
  {cat:'Haushalt & Konsum',items:[{n:'Lebensmittel, Getränke',m:3800},{n:'Haushaltführung',m:500},{n:'Telefon, Handy',m:150},{n:'Internet, TV, Radio',m:120},{n:'Streaming',m:50},{n:'Bekleidung, Schuhe',m:400},{n:'Genussmittel',m:200}]},
  {cat:'Gesundheit',items:[{n:'Krankenkasse inkl. Zusatz',m:900},{n:'Arzt',m:100},{n:'Zahnarzt, Optiker',m:150},{n:'Wellness, Fitness',m:200}]},
  {cat:'Versicherungen',items:[{n:'Hausrat, Gebäude',m:80},{n:'Privathaftpflicht',m:30},{n:'Rechtsschutz',m:40},{n:'Reiseversicherung',m:20}]},
  {cat:'Mobilität',items:[{n:'Leasing Auto',m:800},{n:'MFZ-Versicherung',m:150},{n:'Service, Reparaturen',m:100},{n:'Treibstoff',m:200},{n:'ÖV, Abos',m:100}]},
  {cat:'Erholung & Hobbys',items:[{n:'Ferien, Ausflüge',m:1500},{n:'Restaurant, Kino',m:600},{n:'Sport, Bildung',m:300}]},
  {cat:'Steuern',items:[{n:'Steuern Kanton ZH',m:7917}]},
  {cat:'3. Säule',items:[{n:'Säule 3a',m:605},{n:'Säule 3b',m:0}]},
  {cat:'Verschiedenes',items:[{n:'Spenden, Geschenke',m:200},{n:'Kredite, Darlehen',m:1500}]},
];
let strategyState={allocation:null,recommendation:null,activeMandateId:null,lastGeneratedAt:0,loading:false,dirty:true,risk:null,buildingBlocks:[],marketRuntime:null,pendingAllocation:null,pendingRecommendation:null,deferVisualApply:false};
var allocationSuballocExpanded={};
var currentPortfolioHoldingPositionId=null;

function summaryRecurringNetCashflowRappen(summary){
  if(summary&&summary.recurring_net_rappen!=null)return Number(summary.recurring_net_rappen||0);
  var recurringIncome=Number(summary&&summary.recurring_income_rappen||0);
  var recurringExpense=Number(summary&&summary.recurring_expense_rappen||0);
  if(summary&&(summary.recurring_income_rappen!=null||summary.recurring_expense_rappen!=null))return recurringIncome-recurringExpense;
  if(summary&&summary.surplus_rappen!=null)return Number(summary.surplus_rappen||0);
  return 0;
}
function summaryCapitalNetCashflowRappen(summary){
  if(summary&&summary.capital_net_rappen!=null)return Number(summary.capital_net_rappen||0);
  return Number(summary&&summary.capital_inflow_rappen||0)-Number(summary&&summary.capital_outflow_rappen||0);
}
function summaryTotalNetCashflowRappen(summary){
  if(summary&&summary.surplus_rappen!=null)return Number(summary.surplus_rappen||0);
  return summaryRecurringNetCashflowRappen(summary)+summaryCapitalNetCashflowRappen(summary);
}
function allocationRecurringNetCashflowRappen(result){
  if(result&&result.recurring_net_cashflow_rappen!=null)return Number(result.recurring_net_cashflow_rappen||0);
  return summaryRecurringNetCashflowRappen(activeClientCashflowSummary());
}
function allocationCapitalNetCashflowRappen(result){
  if(result&&result.capital_net_cashflow_rappen!=null)return Number(result.capital_net_cashflow_rappen||0);
  return summaryCapitalNetCashflowRappen(activeClientCashflowSummary());
}
function allocationTotalNetCashflowRappen(result){
  if(result&&result.annual_net_cashflow_rappen!=null)return Number(result.annual_net_cashflow_rappen||0);
  return summaryTotalNetCashflowRappen(activeClientCashflowSummary());
}

function buildBudget(){/* Budget-Seite entfernt; buildAT() ruft diese Funktion ohne Seiteneffekt. */}

function currentAllocationInputSnapshot(){
  var advisoryRappen=0;
  var totalGrossRappen=0;
  var liabilitiesRappen=0;
  activeClientWealthPositions().forEach(function(pos){
    if(!pos)return;
    var value=Number(pos.current_value_rappen||0);
    if(String(pos.assignment||'')==='Verbindlichkeit'){
      liabilitiesRappen+=Math.max(0,value);
      return;
    }
    totalGrossRappen+=Math.max(0,value);
    if(String(pos.assignment||'')==='Beratungsvermögen')advisoryRappen+=Math.max(0,value);
  });
  var _mix=typeof wealthMixedTotals==='function'?wealthMixedTotals(activeClientWealthPositions()):null; // K2/N-915-01: nur Serverumrechnung
  if(_mix){advisoryRappen=_mix.advisoryRappen||0;totalGrossRappen=_mix.grossRappen||0;liabilitiesRappen=_mix.liabilitiesRappen||0;}
  var goalCount=Array.isArray(currentGoals)?currentGoals.length:0;
  var cashflowCount=activeClientCashflows().length;
  var summary=activeClientCashflowSummary();
  var recurringNetCashflowRappen=summary?summaryRecurringNetCashflowRappen(summary):null;
  var capitalNetCashflowRappen=summary?summaryCapitalNetCashflowRappen(summary):null;
  var totalNetCashflowRappen=summary?summaryTotalNetCashflowRappen(summary):null;
  var persistedRisk=currentPersistedRiskForMandate(getActiveMandateId());
  return {
    advisoryRappen:advisoryRappen,
    // G7 N4: Positions-Rohsummen bzw. Cashflow-Summary -> jeweilige Waehrung (unbekannt null).
    wealthCurrency:_mix?(_mix.currency||null):positionsCurrency(activeClientWealthPositions()),fxOpen:!!(_mix&&_mix.blocked),
    cashflowCurrency:summary?ccyOf(summary.amount_currency):null,
    totalGrossRappen:totalGrossRappen,
    liabilitiesRappen:liabilitiesRappen,
    totalNetRappen:Math.max(0,totalGrossRappen-liabilitiesRappen),
    goalCount:goalCount,
    cashflowCount:cashflowCount,
    netCashflowRappen:recurringNetCashflowRappen,
    recurringNetCashflowRappen:recurringNetCashflowRappen,
    capitalNetCashflowRappen:capitalNetCashflowRappen,
    totalNetCashflowRappen:totalNetCashflowRappen,
    riskReady:!!persistedRisk,
    riskLabel:persistedRisk&&persistedRisk.final_profile?String(persistedRisk.final_profile):'Nicht gespeichert',
    riskStorageLabel:persistedRisk?'Gespeichert':'Nicht gespeichert'
  };
}

function wealthScopePositions(scope){
  var items=activeClientWealthPositions().filter(function(pos){
    return pos&&(!Object.prototype.hasOwnProperty.call(pos,'is_active')||pos.is_active!==0);
  });
  if(scope==='advisory'){
    return items.filter(function(pos){return String(pos.assignment||'')==='Beratungsvermögen';});
  }
  return items.filter(function(pos){return String(pos.assignment||'')!=='Verbindlichkeit';});
}

// VORSORGE-PROJECTION-001 (2026-10-18): externe Vorsorge wird nicht verwaltet,
// sondern deterministisch fortgeschrieben (Spiegel von
// services/portfolio_engine_pension_positions.py, Version
// vorsorge-projektion-2026-10-18): Konto 0 %, Wertschriften 3 %, Police 0 %,
// BVG 0 % -- jeweils durch pension_interest_rate_bps ueberschreibbar.
function isExternalPensionPosition(pos){
  return String(pos&&pos.position_type||'')==='Vorsorge'
    &&String(pos&&pos.assignment||'')==='Anderes Vermögen'
    &&!(pos&&pos.is_active===0);
}
function pensionProjectionRateBps(pos){
  var recorded=pos?pos.pension_interest_rate_bps:null;
  if(recorded!=null&&recorded!==''&&isFinite(Number(recorded)))return Number(recorded);
  var vehicle=String(pos&&pos.pension_vehicle||'');
  if(!vehicle){
    var t=String(pos&&pos.pension_type||'');
    if(t==='Säule 3a'||t==='Freizügigkeit')vehicle='Konto';
    else if(t==='Säule 3b'||t==='Lebensversicherung')vehicle='Police';
  }
  if(vehicle==='Wertschriften')return 300;
  return 0;
}
// Kapitalbezugssteuer ohne Erfassung: defensiv 10 % fuer 3a/FZ/BVG, sonst 0
// (Spiegel von PENSION_LUMPSUM_TAX_DEFAULT_BPS, User-Entscheid 2026-10-18).
function pensionLumpsumTaxDefaultBps(pos){
  var t=String(pos&&pos.pension_type||'');
  return (t==='Säule 3a'||t==='Freizügigkeit'||t==='BVG')?1000:0;
}
function inferPositionBucketMixBps(pos){
  var eq=0,bo=0,re=0,li=0,al=0;
  // Externe Vorsorge: eigene Kategorie, nicht auf Anlageklassen verteilt.
  if(isExternalPensionPosition(pos))return {equities:0,bonds:0,realEstate:0,liquidity:0,alternatives:0};
  var bpsSum=Number(pos&&pos.alloc_equities_bps||0)+Number(pos&&pos.alloc_bonds_bps||0)+Number(pos&&pos.alloc_real_estate_bps||0)+Number(pos&&pos.alloc_liquidity_bps||0)+Number(pos&&pos.alloc_alternatives_bps||0);
  if(bpsSum>0){
    eq=Number(pos&&pos.alloc_equities_bps||0);
    bo=Number(pos&&pos.alloc_bonds_bps||0);
    re=Number(pos&&pos.alloc_real_estate_bps||0);
    li=Number(pos&&pos.alloc_liquidity_bps||0);
    al=Number(pos&&pos.alloc_alternatives_bps||0);
  }else{
    switch(String(pos&&pos.position_type||'')){
      case 'Liquidität': eq=0;bo=0;re=0;li=10000;al=0;break;
      case 'Immobilien': eq=0;bo=0;re=10000;li=0;al=0;break;
      case 'Vorsorge': eq=4500;bo=4500;re=0;li=1000;al=0;break;
      case 'Alternative': eq=0;bo=0;re=0;li=0;al=10000;break;
      case 'Custom': eq=5000;bo=2000;re=1000;li=1500;al=500;break;
      case 'Depot': eq=6000;bo=2500;re=0;li=1000;al=500;break;
      default: eq=5000;bo=2000;re=1000;li=1500;al=500;break;
    }
  }
  return {equities:eq,bonds:bo,realEstate:re,liquidity:li,alternatives:al};
}

// PROPERTY-UI-PROJECTION-001 (Audit 2026-09-14): reine, DOM-/State-freie (Details: Git-Historie)
function mortgageLiabilityAndPledgedSeriesRappen(positions,years){
  var n=Math.max(0,Number(years||0))+1;
  var liability=new Array(n).fill(0);
  var pledged=new Array(n).fill(0);
  (Array.isArray(positions)?positions:[]).forEach(function(pos){
    if(!pos)return;
    if(Object.prototype.hasOwnProperty.call(pos,'is_active')&&pos.is_active===0)return;
    if(pos.deleted_at)return;
    if(String(pos.assignment||'')!=='Verbindlichkeit')return;
    var isMortgage=String(pos.position_type||'')==='Hypothek';
    var debt=Math.max(0,Math.round(Number(pos.current_value_rappen||0)));
    // "indirekt" enthaelt den Substring "direkt" -- daher zuerst ausschliessen
    // (dieselbe Reihenfolge wie services/wealth_cashflows._is_direct_amortization()).
    var modeRaw=isMortgage?String(pos.mortgage_amortization_type||'').toLowerCase():'';
    var isIndirect=modeRaw.indexOf('indirekt')>=0||modeRaw.indexOf('indirect')>=0;
    var isDirect=!isIndirect&&(modeRaw.indexOf('direkt')>=0||modeRaw.indexOf('direct')>=0);
    var amortization=(isDirect||isIndirect)
      ? Math.max(0,Math.round(Number(pos.mortgage_amortization_rappen||0)))
      : 0;
    for(var year=0;year<n;year++){
      liability[year]+=isDirect?Math.max(0,debt-amortization*year):debt;
      if(isIndirect)pledged[year]+=amortization*year;
    }
  });
  return {liability:liability,pledged:pledged};
}

function wealthProjectionInputs(scope,years){
  var positions=wealthScopePositions(scope);
  var totalRappen=0;
  var bucketRappen={equities:0,bonds:0,realEstate:0,liquidity:0,alternatives:0};
  var summary=activeClientCashflowSummary();
  var recurringNetCashflowRappen=summaryRecurringNetCashflowRappen(summary);
  var capitalNetCashflowRappen=summaryCapitalNetCashflowRappen(summary);
  var annualNetCashflowRappen=summaryTotalNetCashflowRappen(summary);
  // H9 Nachtrag 2: EINE Quelle -- Renditeannahmen der wirksamen CMA vom Server
  // (ist-projection-basis), unabhaengig vom Strategie-Zustand. Ohne Server-
  // Basis keine Projektion (cmaReady=false), keine Client-Konstanten.
  var _srvBasis=(typeof istProjectionServerBasisFor==='function')?istProjectionServerBasisFor():null;
  var _srvRet=_srvBasis&&_srvBasis.expected_return_bps;
  var returnMap={
    equities:Number(_srvRet&&_srvRet.equities||0),
    bonds:Number(_srvRet&&_srvRet.bonds||0),
    realEstate:Number(_srvRet&&_srvRet.real_estate||0),
    // 2026-06-17 (User-Fachentscheid): Liquidität wertet NICHT auf (Cash = 0%, sofern
    // nicht anders beschrieben). Echte Konto-Zinsen laufen ueber den abgeleiteten
    // Zinsertrag-Cashflow (kein Doppelzählen, kein Phantom-Wachstum) — konsistent zum
    // Engine-Fix (portfolio_engine: returns['liquidity']=0 in der Projektion).
    liquidity:0,
    alternatives:Number(_srvRet&&_srvRet.alternatives||0)
  };
  var weightedReturnRappenBps=0;
  // Sockel-Modell (2026-06-12): Immobilien bleiben als nicht-verzehrbarer Sockel
  // (optional indexiert); der Konsum zieht nur das verzehrbare FINANZvermoegen ab.
  // So zeigt die Reinvermoegens-Kurve den Vermoegensverzehr (Finanzteil zehrt ab,
  // Haus bleibt als Boden) — analog Referenzmethodik "Entwicklung Reinvermoegen".
  var sockelGrossRappen=0,consumableRappen=0,consumableReturnRappenBps=0,sockelIndexRappenBps=0;
  positions.forEach(function(pos){
    var value=Math.max(0,Math.round(Number(pos&&pos.current_value_rappen||0)));
    if(!value)return;
    var mix=inferPositionBucketMixBps(pos);
    totalRappen+=value;
    var posReturnBps=(Number(mix.equities||0)*returnMap.equities+Number(mix.bonds||0)*returnMap.bonds
      +Number(mix.realEstate||0)*returnMap.realEstate+Number(mix.liquidity||0)*returnMap.liquidity
      +Number(mix.alternatives||0)*returnMap.alternatives)/10000;
    // VORSORGE-PROJECTION-001: Vorschau mit dem Fortschreibungssatz statt CMA-Mix.
    var pensionRateBps=isExternalPensionPosition(pos)?pensionProjectionRateBps(pos):null;
    if(pensionRateBps!=null)posReturnBps=pensionRateBps;
    if(String(pos&&pos.position_type||'')==='Immobilien'){
      sockelGrossRappen+=value;  // Immobilie = Sockel (nicht verzehrt)
      // Wertsteigerung p.a.: negative Annahmen bleiben sichtbar; nur <= -100%
      // weist bereits der API-Vertrag als wirtschaftlich unmoeglich ab.
      sockelIndexRappenBps+=value*Number(pos&&pos.asset_expected_return_bps||0);
    }else{
      consumableRappen+=value;   // verzehrbares Finanzvermoegen
      consumableReturnRappenBps+=Math.round(value*posReturnBps);
    }
    bucketRappen.equities+=Math.round(value*Number(mix.equities||0)/10000);
    bucketRappen.bonds+=Math.round(value*Number(mix.bonds||0)/10000);
    bucketRappen.realEstate+=Math.round(value*Number(mix.realEstate||0)/10000);
    bucketRappen.liquidity+=Math.round(value*Number(mix.liquidity||0)/10000);
    bucketRappen.alternatives+=Math.round(value*Number(mix.alternatives||0)/10000);
    weightedReturnRappenBps+=pensionRateBps!=null?Math.round(value*pensionRateBps):Math.round(value*(
      Number(mix.equities||0)*returnMap.equities+
      Number(mix.bonds||0)*returnMap.bonds+
      Number(mix.realEstate||0)*returnMap.realEstate+
      Number(mix.liquidity||0)*returnMap.liquidity+
      Number(mix.alternatives||0)*returnMap.alternatives
    )/10000);
  });
  // Netto-Startwert (Bug-Fix 2026-06-12); Rendite/Gewichte auf Brutto-Assets. Liability-/Pledged-
  // Serie jahresabhaengig wie Backend _build_external_foundation_projection (PROPERTY-UI-
  // PROJECTION-001, Tilgung bilanzneutral), ALLE Schulden (TOTAL-WEALTH-LIABILITY-001).
  var mortgagePositions=scope!=='advisory'?activeClientWealthPositions():[];
  var mortgageSeries=mortgageLiabilityAndPledgedSeriesRappen(mortgagePositions,years);
  var _fxOpen=positions.concat(mortgagePositions).length>0&&!positionsCurrency(positions.concat(mortgagePositions));
  var liabilitiesRappen=Number(mortgageSeries.liability[0]||0);
  var startRappen=Math.max(0,totalRappen-liabilitiesRappen+Number(mortgageSeries.pledged[0]||0));
  // Lokale Vorschau ohne Snapshot: Sockel = Immobilie minus alle Schulden.
  var sockelRappen=Math.max(0,sockelGrossRappen-liabilitiesRappen+Number(mortgageSeries.pledged[0]||0));
  var consumableReturnBps=consumableRappen>0?Math.round(consumableReturnRappenBps/consumableRappen):0;
  var sockelIndexBps=sockelGrossRappen>0?Math.round(sockelIndexRappenBps/sockelGrossRappen):0;
  // TOTAL-WEALTH-LIABILITY-001 (Snapshot-Paritaet): mit Backend-Snapshot gelten dessen FX-normalisierte
  // Netto-Basis und das Fundament NACH der Liability-Kaskade (sonstige Schulden zuerst gegen
  // Finanzvermoegen) -- keine Browser-Nachbildung. Serien (bevorzugt projection_basis) liefern nur
  // Tilgungs-Deltas; der Offset verankert Jahr 0 exakt auf foundation_in_net_wealth_rappen.
  var basisSource='local_preview';
  var _ta=scope!=='advisory'&&_srvBasis?{total_base_rappen:_srvBasis.total_base_rappen,foundation_in_net_wealth_rappen:_srvBasis.foundation_in_net_wealth_rappen,projection_basis:_srvBasis.projection_basis}:null;
  if(_ta&&Number.isFinite(Number(_ta.total_base_rappen))&&Number.isFinite(Number(_ta.foundation_in_net_wealth_rappen))){
    var _pb=_ta.projection_basis||{},_has=function(a){return Array.isArray(a)&&a.length>0;};
    var _L=_has(_pb.liability_series_rappen)?_pb.liability_series_rappen:mortgageSeries.liability;
    var _P=_has(_pb.pledged_asset_series_rappen)?_pb.pledged_asset_series_rappen:mortgageSeries.pledged;
    if(_has(_pb.property_series_rappen))sockelGrossRappen=Math.max(0,Number(_pb.property_series_rappen[0]||0));
    startRappen=Math.max(0,Math.round(Number(_ta.total_base_rappen)));
    sockelRappen=Math.max(0,Math.min(startRappen,Math.round(Number(_ta.foundation_in_net_wealth_rappen))));
    var _off=sockelGrossRappen+Number(_P[0]||0)-sockelRappen-Number(_L[0]||0);
    mortgageSeries={liability:_L.map(function(v){return Number(v||0)+_off;}),pledged:_P.map(Number)};
    basisSource='backend_snapshot';
  }
  // G7 N4 (Grundregel): Waehrung der Projektionseingaben. Startvermoegen = Positions-
  // Rohsumme (bzw. Allokations-Snapshot), Netto-Cashflow = Cashflow-Summary (Server-
  // amount_currency). Nur wenn beide dieselbe Waehrung haben, ist die Projektion
  // eindeutig beschriftbar; sonst null -> "—". G7 rechnet nichts um.
  var _wCcy=basisSource==='backend_snapshot'?appCurrency():positionsCurrency(positions.concat(mortgagePositions));
  var _cCcy=summary?ccyOf(summary.amount_currency):null;
  var projectionCurrency=(recurringNetCashflowRappen||capitalNetCashflowRappen)?sameCcy(_wCcy,_cCcy):_wCcy;
  return {
    scope:scope,basisSource:basisSource,
    currency:projectionCurrency,
    cmaReady:!!_srvRet,cmaReference:_srvBasis&&_srvBasis.cma||null,fxOpen:_fxOpen,
    startRappen:startRappen,
    grossRappen:totalRappen,
    sockelRappen:sockelRappen,
    sockelGrossRappen:sockelGrossRappen,
    mortgageLiabilityYearSeriesRappen:mortgageSeries.liability,
    mortgagePledgedYearSeriesRappen:mortgageSeries.pledged,
    consumableReturnBps:consumableReturnBps,
    sockelIndexBps:sockelIndexBps,
    recurringNetCashflowRappen:recurringNetCashflowRappen,
    capitalNetCashflowRappen:capitalNetCashflowRappen,
    annualNetCashflowRappen:annualNetCashflowRappen,
    expectedReturnBps:totalRappen>0?Math.round(weightedReturnRappenBps/totalRappen):0,
    bucketWeightsBps:{
      equities:totalRappen>0?Math.round(bucketRappen.equities/totalRappen*10000):0,
      bonds:totalRappen>0?Math.round(bucketRappen.bonds/totalRappen*10000):0,
      realEstate:totalRappen>0?Math.round(bucketRappen.realEstate/totalRappen*10000):0,
      liquidity:totalRappen>0?Math.round(bucketRappen.liquidity/totalRappen*10000):0,
      alternatives:totalRappen>0?Math.round(bucketRappen.alternatives/totalRappen*10000):0
    }
  };
}

function cashflowProjectionComponents(row){
  var recurringIncome=row&&row.recurring_income_rappen!=null
    ? Number(row.recurring_income_rappen||0)
    : null;
  var capitalInflow=row&&row.capital_inflow_rappen!=null
    ? Number(row.capital_inflow_rappen||0)
    : 0;
  var recurringExpense=row&&row.recurring_expense_rappen!=null
    ? Number(row.recurring_expense_rappen||0)
    : null;
  var capitalOutflow=row&&row.capital_outflow_rappen!=null
    ? Number(row.capital_outflow_rappen||0)
    : 0;
  // CASHFLOW-TAB-PENSION-PAYOUTS-001: automatischer Vorsorgebezug (netto,
  // Ledger-Quelle der Engine) -- eigene Komponente, nicht in capital_inflow.
  var pensionPayout=Number(row&&row.pension_payout_rappen||0);
  var totalIncome=Number(row&&row.income_rappen||0);
  var totalExpense=Number(row&&row.expense_rappen||0);
  if(recurringIncome==null)recurringIncome=Math.max(0,totalIncome-capitalInflow-pensionPayout);
  if(recurringExpense==null)recurringExpense=Math.max(0,totalExpense-capitalOutflow);
  return {
    recurringIncomeRappen:recurringIncome,
    capitalInflowsRappen:capitalInflow,
    pensionPayoutRappen:pensionPayout,
    totalIncomeRappen:totalIncome,
    recurringExpenseRappen:recurringExpense,
    capitalOutflowsRappen:capitalOutflow,
    totalExpenseRappen:totalExpense,
    netCashflowRappen:recurringIncome+capitalInflow+pensionPayout-recurringExpense-capitalOutflow
  };
}

function normalizeConversationLabels(){
  // 2026-05-16: Funktion neutralisiert. Vorher hat sie zur Laufzeit den
  // page-cf-Subtitle, die Header- und Footer-Buttons sowie den Projection-
  // Card-Header auf alte Domain-Slang-Strings ('Zufluesse · Ausgaben · Ziele
  // · aktueller Vermoegenspfad', 'Risikoprofil ->', 'Aktueller Vermoegenspfad')
  // ueberschrieben — das hat die im HTML hinterlegten Customer-UX-Wording-
  // Aenderungen still rueckgaengig gemacht. Quelle der Wahrheit fuer
  // Labels ist jetzt der HTML-Static. Aufrufer bleiben no-op-safe.
}

function normalizeProjectionChartsPresentation(){
  if(charts&&charts.opt&&charts.opt.data&&charts.opt.data.datasets&&charts.opt.data.datasets[0]){
    charts.opt.data.datasets[0].label='Optimierte Zielallokation';
    charts.opt.data.datasets[0].tension=0.22;
    charts.opt.data.datasets[0].stepped=false;
  }
  if(charts&&charts.ist&&charts.ist.data&&charts.ist.data.datasets&&charts.ist.data.datasets[0]){
    charts.ist.data.datasets[0].label='Aktueller Gesamtvermögenspfad';
    charts.ist.data.datasets[0].tension=0;
    charts.ist.data.datasets[0].stepped=false;
  }
  if(charts&&charts.aaCurrent&&charts.aaCurrent.data&&charts.aaCurrent.data.datasets&&charts.aaCurrent.data.datasets[0]){
    charts.aaCurrent.data.datasets[0].label='Aktueller Beratungsvermögenspfad';
    charts.aaCurrent.data.datasets[0].tension=0;
    charts.aaCurrent.data.datasets[0].stepped=false;
  }
}

function resetCurrentProjectionCharts(){
  if(!charts)return;
  var applyDeterministicSeries=function(chart,label){
    if(!(chart&&chart.data))return;
    chart.data.labels=[];
    chart.data.datasets=[{
      label:label,
      data:[],
      borderColor:'rgba(146,64,14,0.75)',
      backgroundColor:'rgba(146,64,14,0.08)',
      borderWidth:2,
      pointRadius:0,
      fill:false,
      tension:0,
      stepped:false
    }];
    if(chart.options&&chart.options.plugins&&chart.options.plugins.legend){
      chart.options.plugins.legend.display=false;
    }
    if(chart===charts.ist)syncIstProjectionAxisScale();
    chart.update();
  };
  applyDeterministicSeries(charts.ist,'Aktueller Gesamtvermögenspfad');
  applyDeterministicSeries(charts.aaCurrent,'Aktueller Beratungsvermögenspfad');
}

function renderCashflowOverview(summaryYear,breakdown){
  var income=Number(breakdown.totalInflowRappen||0);
  var expense=Number(breakdown.totalExpenseRappen||0);
  var net=Number(breakdown.netCashflowRappen||0);
  var capitalInflows=Number(breakdown.capitalInflowsRappen||0);
  var capitalOutflows=Number(breakdown.capitalOutflowsRappen||0);
  var incomeEl=document.getElementById('cf-summary-income');
  var expenseEl=document.getElementById('cf-summary-expense');
  var netEl=document.getElementById('cf-summary-net');
  var incomeLabel=document.getElementById('cf-summary-income-label');
  var expenseLabel=document.getElementById('cf-summary-expense-label');
  var netLabel=document.getElementById('cf-summary-net-label');
  if(incomeLabel)incomeLabel.textContent='Total Einnahmen '+summaryYear;
  if(expenseLabel)expenseLabel.textContent='Total Ausgaben '+summaryYear;
  if(netLabel)netLabel.textContent='Gesamtsaldo '+summaryYear;
  var ccy=ccyOf(breakdown.currency);  // G7 N4: Waehrung der Quelle (Summary bzw. Cashflows)
  if(incomeEl)incomeEl.textContent=fmtCHF(income/100,ccy);
  if(expenseEl)expenseEl.textContent=fmtCHF(expense/100,ccy);
  if(netEl){
    netEl.textContent=formatSignedRappen(net,ccy);
    netEl.classList.toggle('positive',net>=0);
    netEl.classList.toggle('negative',net<0);
  }
  var incomeMeta=document.getElementById('cf-summary-income-meta');
  var expenseMeta=document.getElementById('cf-summary-expense-meta');
  var netMeta=document.getElementById('cf-summary-net-meta');
  if(incomeMeta)incomeMeta.textContent=capitalInflows?'Laufende und einmalige Einnahmen':'Laufende Einnahmen';
  if(expenseMeta)expenseMeta.textContent=capitalOutflows?'Laufende und einmalige Ausgaben':'Laufende Ausgaben';
  if(netMeta)netMeta.textContent='Einnahmen abzüglich Ausgaben, inklusive Kapitalereignissen';
}

function normalizeCashflowTotalsLabels(summaryYear,breakdown){
  renderCashflowOverview(summaryYear,breakdown);
  Array.prototype.forEach.call(document.querySelectorAll('#zufluss-rows .cft,#abfluss-rows .cft'),function(footer){
    footer.remove();
  });
}

function clientScopedItems(items,clientId){
  var activeId=clientId!=null?clientId:currentClientId;
  return (Array.isArray(items)?items:[]).filter(function(item){
    if(!item)return false;
    if(item.client_id==null||activeId==null)return true;
    return String(item.client_id)===String(activeId);
  });
}

function clientScopedSummary(summary,clientId){
  var activeId=clientId!=null?clientId:currentClientId;
  if(!summary)return null;
  if(summary.client_id!=null&&activeId!=null&&String(summary.client_id)!==String(activeId))return null;
  return summary;
}

function clientScopedProjection(projection,clientId){
  var activeId=clientId!=null?clientId:currentClientId;
  if(!(projection&&Array.isArray(projection.years)))return null;
  if(projection.client_id!=null&&activeId!=null&&String(projection.client_id)!==String(activeId))return null;
  return projection;
}

function activeClientWealthPositions(){
  return clientScopedItems(currentWealthPositions,currentClientId);
}

function activeClientCashflows(){
  return clientScopedItems(currentCashflows,currentClientId);
}

function activeClientCashflowSummary(){
  return clientScopedSummary(currentCashflowSummary,currentClientId);
}

function activeClientWealthSummary(){
  return clientScopedSummary(currentWealthSummary,currentClientId);
}

function activeClientCashflowProjection(){
  return clientScopedProjection(currentCashflowProjection,currentClientId);
}

function activeClientCashflowProjectionRows(){
  var projection=activeClientCashflowProjection();
  return projection&&Array.isArray(projection.years)?projection.years:[];
}

function resultUsesActiveClientProjection(result){
  var payloadMandateId=allocationPayloadMandateId(result);
  var activeMandateId=getActiveMandateId();
  if(!payloadMandateId||!activeMandateId||String(payloadMandateId)!==String(activeMandateId))return false;
  return activeClientCashflowProjectionRows().length>0;
}

function currentCashflowProjectionSeriesRappen(years,labels,fallbackRappen){
  var targetYears=Math.max(0,Number(years||0));
  var projection=activeClientCashflowProjection();
  var rows=projection&&Array.isArray(projection.years)?projection.years:[];
  var byYear={};
  rows.forEach(function(row){
    if(!row||row.year==null)return;
    byYear[String(row.year)]=cashflowProjectionComponents(row).netCashflowRappen;
  });
  var fallback=Number(fallbackRappen||0);
  var startYear=Number(projection&&projection.start_year||0)||(new Date()).getFullYear();
  return Array.from({length:targetYears},function(_,idx){
    var label=labels&&labels[idx]!=null?String(labels[idx]):String(startYear+idx);
    return Object.prototype.hasOwnProperty.call(byYear,label)?Number(byYear[label]||0):fallback;
  });
}

function cashflowProjectionComponentRow(row,fallbackRecurringRappen,fallbackCapitalRappen){
  var parts=row?cashflowProjectionComponents(row):null;
  var fallbackRecurring=Number(fallbackRecurringRappen||0);
  var fallbackCapital=Number(fallbackCapitalRappen||0);
  if(!parts){
    return {
      recurringNetRappen:fallbackRecurring,
      capitalNetRappen:fallbackCapital,
      netCashflowRappen:fallbackRecurring+fallbackCapital
    };
  }
  var recurringNet=Number(parts.recurringIncomeRappen||0)-Number(parts.recurringExpenseRappen||0);
  var capitalNet=Number(parts.capitalInflowsRappen||0)+Number(parts.pensionPayoutRappen||0)-Number(parts.capitalOutflowsRappen||0);
  return {
    recurringNetRappen:recurringNet,
    capitalNetRappen:capitalNet,
    netCashflowRappen:recurringNet+capitalNet
  };
}

function currentCashflowProjectionComponentSeries(years,labels,fallbackRecurringRappen,fallbackCapitalRappen){
  var targetYears=Math.max(0,Number(years||0));
  var projection=activeClientCashflowProjection();
  var rows=projection&&Array.isArray(projection.years)?projection.years:[];
  var byYear={};
  rows.forEach(function(row){
    if(!row||row.year==null)return;
    byYear[String(row.year)]=cashflowProjectionComponentRow(row,fallbackRecurringRappen,fallbackCapitalRappen);
  });
  var startYear=Number(projection&&projection.start_year||0)||(new Date()).getFullYear();
  return Array.from({length:targetYears},function(_,idx){
    var label=labels&&labels[idx]!=null?String(labels[idx]):String(startYear+idx);
    return Object.prototype.hasOwnProperty.call(byYear,label)
      ? byYear[label]
      : cashflowProjectionComponentRow(null,fallbackRecurringRappen,fallbackCapitalRappen);
  });
}

function resultCashflowProjectionSeriesRappen(result,years,labels){
  var targetYears=Math.max(0,Number(years||0));
  var fallback=currentAnnualNetCashflowRappen(result);
  if(resultUsesActiveClientProjection(result)){
    return currentCashflowProjectionSeriesRappen(targetYears,labels,fallback);
  }
  var rawSeries=result&&Array.isArray(result.cashflow_projection_series_rappen)
    ? result.cashflow_projection_series_rappen.map(function(value){return Number(value||0);})
    : [];
  if(rawSeries.length>targetYears)rawSeries=rawSeries.slice(0,targetYears);
  while(rawSeries.length<targetYears)rawSeries.push(fallback);
  return rawSeries;
}

function resultCashflowProjectionComponentSeries(result,years,labels){
  var targetYears=Math.max(0,Number(years||0));
  var fallbackRecurring=currentRecurringNetCashflowRappen(result);
  var fallbackCapital=currentCapitalNetCashflowRappen(result);
  if(resultUsesActiveClientProjection(result)){
    return currentCashflowProjectionComponentSeries(targetYears,labels,fallbackRecurring,fallbackCapital);
  }
  return resultCashflowProjectionSeriesRappen(result,targetYears,labels).map(function(value){
    return cashflowProjectionComponentRow(null,Number(value||0),0);
  });
}

function projectionSeriesDiffer(a,b){
  var left=Array.isArray(a)?a:[];
  var right=Array.isArray(b)?b:[];
  if(left.length!==right.length)return true;
  for(var idx=0;idx<left.length;idx++){
    if(Number(left[idx]||0)!==Number(right[idx]||0))return true;
  }
  return false;
}

function buildCurrentWealthProjection(scope,preferredYears,preferredLabels){
  var years=projectionHorizonYears(null,preferredYears);
  var labels=projectionYearLabels(null,years,preferredLabels);
  var inputs=wealthProjectionInputs(scope,years);
  var componentSeries=currentCashflowProjectionComponentSeries(years,labels,inputs.recurringNetCashflowRappen,inputs.capitalNetCashflowRappen);
  var projection=buildBaselineProjectionFromComponentSeries(inputs.startRappen,componentSeries,inputs.expectedReturnBps,labels,{
    sockelRappen:inputs.sockelRappen,
    sockelGrossRappen:inputs.sockelGrossRappen,
    mortgageLiabilityYearSeriesRappen:inputs.mortgageLiabilityYearSeriesRappen,
    mortgagePledgedYearSeriesRappen:inputs.mortgagePledgedYearSeriesRappen,
    sockelIndexBps:inputs.sockelIndexBps,
    consumableReturnBps:inputs.consumableReturnBps
  });
  projection.scope=scope;
  projection.sockelRappen=Number(inputs.sockelRappen||0);
  projection.recurringNetCashflowRappen=Number(inputs.recurringNetCashflowRappen||0);
  projection.capitalNetCashflowRappen=Number(inputs.capitalNetCashflowRappen||0);
  projection.annualNetCashflowRappen=Number(inputs.annualNetCashflowRappen||0);
  projection.netCashflowSeriesRappen=componentSeries.map(function(item){return Number(item&&item.netCashflowRappen||0);});
  projection.cashflowComponentSeries=componentSeries.slice();
  projection.expectedReturnBps=Number(inputs.expectedReturnBps||0);
  projection.startRappen=Number(inputs.startRappen||0);
  projection.currency=inputs.currency;  // G7 N4
  projection.cmaReference=inputs.cmaReference||null;
  if(!inputs.cmaReady||inputs.fxOpen){
    // H9 N2 / K2: fail-closed ohne CMA oder bei gemischten Waehrungen.
    projection.unavailable=true;
    projection.seriesK=[];projection.seriesRappen=[];
    projection.projectedRappen=0;projection.cagrBps=0;projection.expectedReturnBps=0;
  }
  return projection;
}

function buildAllocationPendingSummaryHtml(mode){
  var snapshot=currentAllocationInputSnapshot();
  var strategyReady=!!(strategyState&&strategyState.allocation);
  var needsRisk=!snapshot.riskReady&&!strategyReady;
  var title=needsRisk
    ? 'Risikoprofil fehlt – Soll-Allokation noch nicht berechnet'
    : 'Soll-Allokation erscheint nach der nächsten Berechnung';
  var detail=needsRisk
    ? 'Vermögen, Cashflows und Ziele können erst in eine Soll-Strategie verdichtet werden, wenn für dieses Mandat ein aktuelles Risikoprofil gespeichert ist.'
    : 'Die Soll-Allokation des Beratungsvermögens erscheint nach der Strategieberechnung. Gesamtvermögen, Cashflows und Ziele fliessen holistisch in die Strategie ein, der Kuchen zeigt danach aber nur den optimierbaren Beratungsteil.';
  var action=needsRisk
    ? 'Bitte zuerst im Risikoprofil speichern und danach «Anlagestrategie berechnen» ausführen.'
    : 'Bitte «Anlagestrategie berechnen» ausführen, damit Ziele, Cashflows und Hausmeinung in die Soll-Allokation einfliessen.';
  var metric=function(label,value,tone){
    return '<div style="padding:8px 10px;border:1px solid var(--b1);border-radius:var(--r);background:#fff">'
      +'<div style="font-size:12px;font-weight:600;letter-spacing:0.07em;text-transform:uppercase;color:var(--n4);margin-bottom:3px">'+escapeHtml(label)+'</div>'
      +'<div style="font-size:12px;color:'+(tone||'var(--n8)')+';line-height:1.4">'+escapeHtml(value)+'</div>'
      +'</div>';
  };
  var metrics=[
    metric('Risikoprofil',snapshot.riskReady?(snapshot.riskLabel+' ('+snapshot.riskStorageLabel+')'):'Fehlt',snapshot.riskReady?'var(--n8)':'var(--warn)'),
    metric('Beratungsvermögen (Strategiebasis)',aresSnapshotAmount(snapshot,'advisory')), // E2E2-07/N-917-03
    metric('Laufender Netto-Cashflow p.a.',snapshot.recurringNetCashflowRappen==null?'Noch nicht geladen':formatSignedRappen(snapshot.recurringNetCashflowRappen,snapshot.cashflowCurrency),snapshot.recurringNetCashflowRappen!=null&&snapshot.recurringNetCashflowRappen<0?'var(--neg)':'var(--n8)'),
    metric('Ziele',String(snapshot.goalCount)+' aktiv'),
    metric('Cashflows',String(snapshot.cashflowCount)+' aktiv'),
    metric('Reinvermögen total',aresSnapshotAmount(snapshot,'net'))
  ];
  if(mode==='modal'){
    return '<div style="font-size:12px;color:var(--n6);line-height:1.7;background:var(--bg);border:1px solid var(--b1);border-radius:var(--r2);padding:12px">'
      +'<strong style="display:block;color:var(--n8);margin-bottom:6px">'+escapeHtml(title)+'</strong>'
      +escapeHtml(detail)+'<div style="margin-top:8px;color:var(--n5)">'+escapeHtml(action)+'</div></div>';
  }
  return '<div style="border:1px solid var(--b1);border-radius:var(--r2);background:var(--bg);padding:12px 13px">'
    +'<div style="font-size:12px;font-weight:600;color:var(--n8);margin-bottom:5px">'+escapeHtml(title)+'</div>'
    +'<div style="font-size:12px;color:var(--n5);line-height:1.6;margin-bottom:10px">'+escapeHtml(detail)+'</div>'
    +'<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:8px">'+metrics.join('')+'</div>'
    +'<div style="font-size:12px;color:var(--n5);line-height:1.6;margin-top:10px;padding-top:10px;border-top:1px solid var(--b1)">'+escapeHtml(action)+'</div>'
    +'</div>';
}

function syncAllocationPendingViews(){
  normalizeAllocationLayout();
  if(strategyState&&strategyState.allocation)return;
  var table=document.getElementById('at');
  if(table)table.innerHTML=buildAllocationPendingSummaryHtml('table');
  var qt=document.getElementById('qt-modal');
  if(qt)qt.innerHTML=buildAllocationPendingSummaryHtml('modal');
  setText('aa-proj-wealth','—');
  setText('aa-proj-cagr','—');
  setText('aa-proj-median','—');
  setText('aa-proj-p50-return','—');
  setText('aa-proj-current-p50-return','—');
  setText('aa-proj-vol','—');
  setText('aa-proj-var95','—');
  setText('aa-proj-cvar95','—');
  setText('aa-proj-drawdown','—');
  setText('aa-proj-lossprob','—');
  setText('aa-proj-runway-target','—');
  setText('aa-proj-runway-current','—');
  setText('aa-proj-runway-target','-');
  setText('aa-proj-runway-current','-');
  var snapshot=currentAllocationInputSnapshot();
  var benchmarkNote=document.getElementById('aa-proj-benchmark-note');
  if(benchmarkNote){
    benchmarkNote.textContent=snapshot.riskReady
      ? 'Berater-Sicht: IST-Vergleich und Kennzahlen erscheinen nach der nächsten echten Strategie-Berechnung.'
      : 'Berater-Sicht: IST-Vergleich und Kennzahlen erscheinen, sobald für dieses Mandat ein aktuelles Risikoprofil gespeichert ist.';
    benchmarkNote.style.color='var(--n6)';
    benchmarkNote.style.background='var(--bg)';
    benchmarkNote.style.borderColor='rgba(90,104,120,0.12)';
  }
  var aaProjValue=document.getElementById('aa-proj-wealth');
  if(aaProjValue&&aaProjValue.previousElementSibling){
    aaProjValue.previousElementSibling.textContent='Prognose';
  }
  if(charts&&charts.opt&&charts.opt.data){
    var labels=(charts.aaCurrent&&charts.aaCurrent.data&&charts.aaCurrent.data.labels&&charts.aaCurrent.data.labels.length)
      ? charts.aaCurrent.data.labels.slice()
      : Array.from({length:11},function(_,idx){return String((new Date()).getFullYear()+idx);});
    charts.opt.data.labels=labels;
    charts.opt.data.datasets=[{
      label:'Strategie ausstehend',
      data:Array.from({length:labels.length},function(){return null;}),
      borderColor:'rgba(122,130,153,0.45)',
      backgroundColor:'rgba(122,130,153,0.05)',
      borderWidth:2,
      pointRadius:0,
      fill:false,
      tension:0.4
    }];
    if(charts.opt.options&&charts.opt.options.plugins&&charts.opt.options.plugins.legend){
      charts.opt.options.plugins.legend.display=false;
    }
    // E2E3-10: leere Soll-Prognose ohne die Y-Skala des vorherigen Kunden.
    if(charts.opt.options&&charts.opt.options.scales&&charts.opt.options.scales.y){charts.opt.options.scales.y.min=undefined;charts.opt.options.scales.y.max=undefined;}
    charts.opt.update();
  }
  if(typeof syncAllocationDonutFromStrategyState==='function')syncAllocationDonutFromStrategyState();
  renderAllocationCashflowTimeline(null);
}

function deriveQuotenFromAllocation(allocation){
  return ((allocation&&allocation.buckets)||[]).map(function(bucket){
    var key=String(bucket.asset_class||'');
    return {key:normalizeBandKey(key),n:assetDisplayName(key),c:assetClassCssVar(key),ist:Number(bucket.current_weight_bps||0)/100,min:Number(bucket.band_min_bps||0)/100,ziel:Number(bucket.target_weight_bps||0)/100,max:Number(bucket.band_max_bps||0)/100};
  });
}
function buildQT(id){
  ensureAllocationRuntimePanels();
  const t=document.getElementById(id);if(!t)return;
  if(!(strategyState&&strategyState.allocation&&Array.isArray(strategyState.allocation.buckets)&&strategyState.allocation.buckets.length)){
    t.innerHTML=buildAllocationPendingSummaryHtml('modal');
    allocationBandBaseline={};
    return;
  }
  // Sicherheits-Fix (2026-08-03, Berater-Audit "Restriktionen & Tilts"): quoten
  // wurde bisher NUR von applyAllocationEngineResult() aktuell gehalten. Zwei
  // andere Pfade (loadSrPage, refreshReviewUI) setzen strategyState.allocation
  // direkt, ohne quoten nachzuziehen -- buildQT() zeigte dann veraltete
  // Min/Ziel/Max-Werte einer FRUEHEREN Allokation an. Fix: quoten wird bei
  // jedem Aufruf frisch aus strategyState.allocation.buckets abgeleitet, statt
  // sich auf die separat gepflegte Modul-Variable zu verlassen.
  quoten=deriveQuotenFromAllocation(strategyState.allocation);
  const prefs=loadAllocationPreferences();
  const activeBands=prefs&&prefs.bands?prefs.bands:{};
  allocationBandBaseline={};
  // BAND-OVERRIDE-ROUNDTRIP-001: gespeicherte Overrides sind die Wahrheit
  // fuer unberuehrte Felder -- nie aus dem (bereits override-haltigen)
  // Engine-Ergebnis zurueckgerechnet.
  allocationBandStoredOverrides={};
  t.innerHTML=`<div style="font-size:12px;color:var(--n6);line-height:1.6;background:var(--bg);border:1px solid var(--b1);border-radius:var(--r);padding:8px 10px;margin-bottom:8px">Manuelle Soll-Quoten sind eine Simulation über der aktuellen House-Matrix. Gesendet werden bestehende Overrides plus die Felder, die Sie hier ändern; ein geleertes Feld hebt seinen Override auf, Zurücksetzen hebt alle auf.</div><div class="qtr qth" aria-hidden="true"><div></div><div class="qth-l">Asset-Klasse</div><div>Ist</div><div>Min</div><div>Ziel</div><div>Max</div></div>`+quoten.map(function(r,idx){
    var bucket=normalizeBandKey(r.key||r.n||('bucket_'+idx));
    var baseline={min_bps:Math.round(Number(r.min||0)*100),target_bps:Math.round(Number(r.ziel||0)*100),max_bps:Math.round(Number(r.max||0)*100)};
    allocationBandBaseline[bucket]=baseline;
    var override=normalizeStoredBandOverride(activeBands[bucket])||{};
    if(Object.keys(override).length)allocationBandStoredOverrides[bucket]=override;
    var minimum=override.min_bps!=null?override.min_bps:baseline.min_bps;
    var target=override.target_bps!=null?override.target_bps:baseline.target_bps;
    var maximum=override.max_bps!=null?override.max_bps:baseline.max_bps;
    // BAND-EDITOR-VALIDATION-001: Eingabe in Prozent (Wert traegt das "%"),
    // beschriftet je Feld; Fehler/Hinweise erscheinen direkt unter der Zeile.
    var errId='qt-msg-'+bucket;
    return `<div class="qtr"><div class="qtd" style="background:${r.c}"></div><div class="qtn">${r.n}</div><div class="qti">${fmtPct(Number(r.ist||0)*100,1)}</div><input class="qtinp" data-bucket="${bucket}" data-field="min_bps" data-initial="${formatBandPercent(minimum)}" value="${formatBandPercent(minimum)}" aria-label="${r.n} Minimum in %" aria-describedby="${errId}" inputmode="decimal" autocomplete="off"><input class="qtinp" data-bucket="${bucket}" data-field="target_bps" data-initial="${formatBandPercent(target)}" value="${formatBandPercent(target)}" aria-label="${r.n} Ziel in %" aria-describedby="${errId}" inputmode="decimal" autocomplete="off" style="border-color:var(--n6)"><input class="qtinp" data-bucket="${bucket}" data-field="max_bps" data-initial="${formatBandPercent(maximum)}" value="${formatBandPercent(maximum)}" aria-label="${r.n} Maximum in %" aria-describedby="${errId}" inputmode="decimal" autocomplete="off"></div><div class="qtmsg" id="${errId}" data-band-msg="${bucket}" aria-live="polite" hidden></div>`;
  }).join('')+'<div id="qt-band-summary" class="qtsum" aria-live="polite"></div>';
  t.querySelectorAll('.qtinp').forEach(function(input){
    input.addEventListener('input',function(){
      // BAND-EDITOR-VALIDATION-001: Live-Pruefung; ungueltige Eingaben werden
      // weder uebernommen noch als Strategie-Aenderung gemeldet.
      var check=typeof validateBandEditorModal==='function'?validateBandEditorModal():{valid:true};
      if(!check.valid)return;
      updateBandOverrideStatus(collectBandOverridesFromModal()||{});
      markStrategyDirty('Bandbreiten aktualisiert: Strategie neu berechnen.',0,'manual');
    });
    input.addEventListener('change',function(){
      var check=typeof validateBandEditorModal==='function'?validateBandEditorModal():{valid:true};
      if(!check.valid)return;
      persistAllocationPreferences();
    });
  });
  // BAND-DEVIATION-REASON-REQUIRED-001: Begruendungsfeld unter den Bandbreiten.
  t.insertAdjacentHTML('beforeend',buildBandDeviationReasonBoxHtml(prefs));
  t.querySelectorAll('.qtinp').forEach(function(input){
    input.addEventListener('input',updateBandDeviationReasonBox);
  });
  // MANUAL-TARGET-SAVE-IN-BAND-EDITOR-001: getrennte Sekundaer-Aktion.
  if(typeof buildManualTargetSaveBoxHtml==='function'){
    t.insertAdjacentHTML('beforeend',buildManualTargetSaveBoxHtml());
    var manualReason=document.getElementById('aa-manual-save-reason');
    if(manualReason&&manualReason.addEventListener){
      manualReason.addEventListener('input',function(){
        renderManualTargetSaveState(computeManualTargetSaveValidation());
      });
    }
  }
  var reasonInput=document.getElementById('aa-band-deviation-reason');
  if(reasonInput){
    reasonInput.addEventListener('input',function(){
      markStrategyDirty('Begründung der Bandbreiten-Abweichung geändert: Strategie neu berechnen.');
    });
    reasonInput.addEventListener('change',function(){
      persistAllocationPreferences();
    });
  }
  updateBandOverrideStatus(activeBands);
  updateBandDeviationReasonBox();
  if(typeof validateBandEditorModal==='function')validateBandEditorModal();
}
// BAND-EDITOR-VALIDATION-001 (UX-Audit Befund 15): Live-Validierung des (Details: Git-Historie)
var BAND_EDITOR_BUCKETS=['equities','bonds','real_estate','alternatives','liquidity'];
var BAND_EDITOR_FIELD_LABELS={min_bps:'Minimum',target_bps:'Ziel',max_bps:'Maximum'};
function computeBandEditorValidation(){
  var result={valid:true,inputs:[],fieldErrors:{},rowErrors:{},rowHints:{},globalErrors:[],targetSum:null,minSum:0,allTargetsExplicit:false,active:false};
  var inputs=document.querySelectorAll('#qt-modal .qtinp[data-bucket][data-field]');
  if(!inputs||!inputs.length)return result;
  result.active=true;
  var house=(typeof currentHouseMatrixBands==='function'?currentHouseMatrixBands():null)||{};
  var overrides=collectBandOverridesFromModal()||{};
  var rows={};
  var formatOk=true;
  function fieldError(bucket,field,msg){
    result.valid=false;
    if(!result.fieldErrors[bucket])result.fieldErrors[bucket]={};
    result.fieldErrors[bucket][field]=true;
    if(msg){
      if(!result.rowErrors[bucket])result.rowErrors[bucket]=[];
      if(result.rowErrors[bucket].indexOf(msg)<0)result.rowErrors[bucket].push(msg);
    }
  }
  inputs.forEach(function(input){
    var bucket=normalizeBandKey(input.getAttribute('data-bucket'));
    var field=String(input.getAttribute('data-field')||'');
    if(!bucket||!field)return;
    result.inputs.push(input);
    if(!rows[bucket])rows[bucket]={shown:{}};
    var raw=String(input.value==null?'':input.value).trim();
    var initial=input.getAttribute('data-initial');
    var unchanged=initial!=null&&raw===String(initial).trim();
    var parsed=raw?parseBandPercentUserInput(raw):null;
    if(raw&&parsed==null&&!unchanged){
      formatOk=false;
      fieldError(bucket,field,(BAND_EDITOR_FIELD_LABELS[field]||field)+': bitte einen Prozentwert zwischen 0 und 100 eingeben (z. B. 12.5 %).');
    }
    rows[bucket].shown[field]=parsed;
  });
  var targetSum=0, targetSumKnown=true, explicitTargets=0;
  Object.keys(rows).forEach(function(bucket){
    var ov=overrides[bucket]||{};
    var hb=house[bucket]||{};
    var base=(allocationBandBaseline&&allocationBandBaseline[bucket])||{};
    var minFromAdvisor=ov.min_bps!=null, maxFromAdvisor=ov.max_bps!=null;
    var mn=minFromAdvisor?Number(ov.min_bps):(hb.min_bps!=null?Number(hb.min_bps):Number(base.min_bps||0));
    var mx=maxFromAdvisor?Number(ov.max_bps):(hb.max_bps!=null?Number(hb.max_bps):Number(base.max_bps||0));
    rows[bucket].effMin=mn;
    rows[bucket].minFromAdvisor=minFromAdvisor;
    result.minSum+=mn;
    var shownTarget=rows[bucket].shown.target_bps;
    if(shownTarget==null)targetSumKnown=false;else targetSum+=shownTarget;
    if(ov.target_bps!=null)explicitTargets+=1;
    if(!formatOk)return;
    if(mn>mx){
      var mnTxt=fmtPct(mn,1)+(minFromAdvisor?'':' (Hausmatrix)');
      var mxTxt=fmtPct(mx,1)+(maxFromAdvisor?'':' (Hausmatrix)');
      var msg='Minimum '+mnTxt+' liegt über dem Maximum '+mxTxt+'.';
      if(minFromAdvisor)fieldError(bucket,'min_bps',msg);
      if(maxFromAdvisor)fieldError(bucket,'max_bps',msg);
      if(!minFromAdvisor&&!maxFromAdvisor)fieldError(bucket,'min_bps',msg);
      return;
    }
    if(ov.target_bps!=null){
      var tg=Number(ov.target_bps);
      if(tg<mn||tg>mx)fieldError(bucket,'target_bps','Ziel '+fmtPct(tg,1)+' muss zwischen Minimum '+fmtPct(mn,1)+' und Maximum '+fmtPct(mx,1)+' liegen.');
    }else if(shownTarget!=null&&(shownTarget<mn||shownTarget>mx)&&(minFromAdvisor||maxFromAdvisor)){
      if(!result.rowHints[bucket])result.rowHints[bucket]=[];
      result.rowHints[bucket].push('Das bisherige Ziel '+fmtPct(shownTarget,1)+' liegt ausserhalb der neuen Bandbreite; die Berechnung legt es innerhalb '+fmtPct(mn,1)+'–'+fmtPct(mx,1)+' fest.');
    }
  });
  result.targetSum=targetSumKnown?targetSum:null;
  result.allTargetsExplicit=explicitTargets===BAND_EDITOR_BUCKETS.length;
  if(formatOk&&result.minSum>10000){
    result.valid=false;
    result.globalErrors.push('Die Mindestquoten ergeben zusammen '+fmtPct(result.minSum,1)+' und damit mehr als 100 %. Bitte Minima senken.');
    Object.keys(rows).forEach(function(bucket){
      if(rows[bucket].minFromAdvisor&&rows[bucket].effMin>0)fieldError(bucket,'min_bps',null);
    });
  }
  if(formatOk&&result.allTargetsExplicit){
    var explicitSum=0;
    Object.keys(overrides).forEach(function(bucket){if(overrides[bucket].target_bps!=null)explicitSum+=Number(overrides[bucket].target_bps);});
    if(explicitSum!==10000){
      result.valid=false;
      result.globalErrors.push('Alle Ziele sind vorgegeben und müssen zusammen genau 100 % ergeben (aktuell '+fmtPct(explicitSum,1)+').');
      Object.keys(rows).forEach(function(bucket){fieldError(bucket,'target_bps',null);});
    }
  }
  return result;
}
function renderBandEditorValidation(result){
  var modal=document.getElementById('m-eq');
  var primary=modal&&modal.querySelector('.mfooter .btn-p');
  if(!result||!result.active){
    if(primary){primary.disabled=false;primary.title='';}
    return;
  }
  result.inputs.forEach(function(input){
    var bucket=normalizeBandKey(input.getAttribute('data-bucket'));
    var field=String(input.getAttribute('data-field')||'');
    var bad=!!(result.fieldErrors[bucket]&&result.fieldErrors[bucket][field]);
    if(input.classList)input.classList.toggle('is-invalid',bad);
    if(input.setAttribute)input.setAttribute('aria-invalid',bad?'true':'false');
  });
  BAND_EDITOR_BUCKETS.forEach(function(bucket){
    var box=document.getElementById('qt-msg-'+bucket);
    if(!box)return;
    var errs=result.rowErrors[bucket]||[];
    var hints=result.rowHints[bucket]||[];
    box.innerHTML=errs.map(function(m){return '<span class="qtmsg-e">'+escapeHtml(m)+'</span>';}).join('')
      +hints.map(function(m){return '<span class="qtmsg-h">'+escapeHtml(m)+'</span>';}).join('');
    box.hidden=!(errs.length||hints.length);
  });
  var sum=document.getElementById('qt-band-summary');
  if(sum){
    var parts=[];
    if(result.targetSum==null){
      parts.push('Summe Ziel: —');
    }else if(result.targetSum===10000){
      parts.push('Summe Ziel: <span class="ok">'+escapeHtml(fmtPct(result.targetSum,1))+' ✓</span>');
    }else if(result.allTargetsExplicit){
      parts.push('Summe Ziel: <span class="bad">'+escapeHtml(fmtPct(result.targetSum,1))+' – muss 100 % ergeben</span>');
    }else{
      parts.push('Summe der angezeigten Ziele: '+escapeHtml(fmtPct(result.targetSum,1))+'. Nicht vorgegebene Ziele gleicht die Berechnung auf 100 % aus.');
    }
    parts.push('Summe Minima: '+(result.minSum>10000?'<span class="bad">'+escapeHtml(fmtPct(result.minSum,1))+'</span>':escapeHtml(fmtPct(result.minSum,1)))+' (höchstens 100 %)');
    var html='<div>'+parts.join(' · ')+'</div>';
    result.globalErrors.forEach(function(m){html+='<div class="bad">'+escapeHtml(m)+'</div>';});
    if(!result.valid)html+='<div class="bad">Bitte die markierten Felder korrigieren – ungültige Werte werden nicht übernommen.</div>';
    sum.innerHTML=html;
  }
  if(primary){
    primary.disabled=!result.valid;
    primary.title=result.valid?'':'Bandbreiten ungültig – bitte zuerst die markierten Felder korrigieren.';
  }
}
function validateBandEditorModal(){
  var result=computeBandEditorValidation();
  renderBandEditorValidation(result);
  if(typeof renderManualTargetSaveState==='function')renderManualTargetSaveState(computeManualTargetSaveValidation(result));
  return result;
}
function bandEditorIsValid(){
  return computeBandEditorValidation().valid;
}
// MANUAL-TARGET-SAVE-IN-BAND-EDITOR-001 (CIO-Review #656): die manuelle
// SOLL-Speicherung (POST /mandates/{id}/target-allocation, MANUAL-SAVE-
// DEADEND-001 / MANUAL-SAVE-BASIS-001) ist eine klar getrennte Sekundaer-
// Aktion im EINEN Bandbreiten-Editor. Gleiche Prozent-Eingabe, gleicher
// Validator (computeBandEditorValidation) plus die Regeln des Endpunkts
// (schemas/allocation.py TargetAllocationCreate.validate_alloc: Summe der Ziele
// = 10000 bps, je Klasse Min <= Ziel <= Max, alle 15 Felder 0..10000) und die
// Begruendungspflicht (services/override_reason_quality.py: mind. 20 Zeichen,
// Qualitaet prueft der Server). Primaer-Aktion bleibt "Neu berechnen".
var MANUAL_TARGET_REASON_MIN_LENGTH=20;
function buildManualTargetSaveBoxHtml(){
  return '<div id="aa-manual-save-box" class="qtmanual">'
    +'<div class="qtmanual-title">Manuelle Soll-Allokation (ohne Optimierung)</div>'
    +'<div class="qtmanual-copy">Speichert die oben stehenden Ziele und Bandbreiten unverändert als neue Soll-Allokation – ohne Optimierer-Lauf. Die Ziele müssen zusammen genau 100 % ergeben und je innerhalb von Minimum und Maximum liegen.</div>'
    +'<label for="aa-manual-save-reason" class="qtmanual-label">Begründung der manuellen Soll-Allokation (Pflicht, mind. '+MANUAL_TARGET_REASON_MIN_LENGTH+' Zeichen)</label>'
    +'<textarea id="aa-manual-save-reason" rows="2" maxlength="2000" class="qtmanual-reason" placeholder="Warum wird die Soll-Allokation manuell festgelegt? (z. B. Kundenwunsch nach Gespräch vom …)"></textarea>'
    +'<div id="aa-manual-save-status" class="qtmanual-status" aria-live="polite"></div>'
    +'<button type="button" class="btn" id="btn-aa-manual-save" x-click="saveManualTargetAllocationFromModal()">Als manuelle Soll-Allokation speichern (ohne Optimierung)</button>'
    +'</div>';
}
function currentManualSaveContext(){
  var a=strategyState&&strategyState.allocation;
  var ta=a&&(a.target_allocation||a);
  return ta&&ta.policy_id?ta:null;
}
// ALLOC-EDITOR-STALE-001: Vorgaenger-Token (ID/Version der bearbeiteten
// Allokation) fuer den Lost-Update-Schutz des Servers. Nach einer manuellen
// Speicherung ist der gespeicherte Datensatz der neue Vorgaenger -- aber nur,
// solange die angezeigte Basis-Allokation dieselbe ist (nach Neu-Berechnung
// gilt wieder die frisch geladene).
function currentManualSavePredecessor(ta){
  if(!ta||!ta.id)return {id:null,version:null};
  var ref=strategyState&&strategyState.manualSaveRef;
  if(ref&&ref.baseId===String(ta.id)&&ref.id)return {id:ref.id,version:ref.version};
  var v=Number(ta.version);
  return {id:String(ta.id),version:Number.isFinite(v)?v:null};
}
function computeManualTargetSaveValidation(baseResult){
  var base=baseResult||computeBandEditorValidation();
  var result={valid:false,errors:[],values:null,base:base};
  if(!base.active){
    result.errors.push('Bitte zuerst eine Strategie berechnen.');
    return result;
  }
  if(!base.valid)result.errors.push('Bitte zuerst die markierten Felder korrigieren.');
  var values={};
  var complete=true;
  var inputs=document.querySelectorAll('#qt-modal .qtinp[data-bucket][data-field]');
  inputs.forEach(function(input){
    var bucket=normalizeBandKey(input.getAttribute('data-bucket'));
    var field=String(input.getAttribute('data-field')||'');
    if(!values[bucket])values[bucket]={};
    var parsed=parseBandPercentUserInput(input.value);
    if(parsed==null)complete=false;
    values[bucket][field]=parsed;
  });
  BAND_EDITOR_BUCKETS.forEach(function(bucket){if(!values[bucket])complete=false;});
  if(!complete){
    result.errors.push('Für die manuelle Speicherung müssen Minimum, Ziel und Maximum aller fünf Anlageklassen ausgefüllt sein.');
  }else{
    var total=0;
    BAND_EDITOR_BUCKETS.forEach(function(bucket){
      var v=values[bucket];
      total+=v.target_bps;
      var label=({equities:'Aktien',bonds:'Obligationen',real_estate:'Immobilien',alternatives:'Alternative',liquidity:'Liquidität'})[bucket];
      if(v.min_bps>v.max_bps)result.errors.push(label+': Minimum '+fmtPct(v.min_bps,1)+' liegt über dem Maximum '+fmtPct(v.max_bps,1)+'.');
      else if(v.target_bps<v.min_bps||v.target_bps>v.max_bps)result.errors.push(label+': Ziel '+fmtPct(v.target_bps,1)+' muss zwischen Minimum '+fmtPct(v.min_bps,1)+' und Maximum '+fmtPct(v.max_bps,1)+' liegen.');
    });
    if(total!==10000)result.errors.push('Die Ziele müssen für die manuelle Speicherung zusammen genau 100 % ergeben (aktuell '+fmtPct(total,1)+').');
  }
  var reasonEl=document.getElementById('aa-manual-save-reason');
  var reason=String(reasonEl&&reasonEl.value||'').trim();
  if(reason.length<MANUAL_TARGET_REASON_MIN_LENGTH){
    result.errors.push('Begründung fehlt oder ist zu kurz (mind. '+MANUAL_TARGET_REASON_MIN_LENGTH+' Zeichen, aktuell '+reason.length+').');
  }
  if(!currentManualSaveContext())result.errors.push('Keine aktuelle Strategie-Basis (Policy) vorhanden – bitte zuerst «Neu berechnen».');
  result.reason=reason;
  result.values=complete?values:null;
  result.valid=!result.errors.length;
  return result;
}
// Request-Body identisch zum bisherigen Editor (reporting/src/lib/
// allocationForm.ts buildTargetAllocationPayload): 15 bps-Felder +
// risky_fraction_bps + based_on_assessment_id + policy_id + override_reason.
function buildManualTargetAllocationPayload(values,ta,reason){
  var body={};
  BAND_EDITOR_BUCKETS.forEach(function(bucket){body['target_'+bucket+'_bps']=values[bucket].target_bps;});
  BAND_EDITOR_BUCKETS.forEach(function(bucket){
    body['band_'+bucket+'_min_bps']=values[bucket].min_bps;
    body['band_'+bucket+'_max_bps']=values[bucket].max_bps;
  });
  body.risky_fraction_bps=ta.risky_fraction_bps!=null?ta.risky_fraction_bps:null;
  body.based_on_assessment_id=ta.based_on_assessment_id!=null?ta.based_on_assessment_id:null;
  body.policy_id=ta.policy_id;
  body.override_reason=reason;
  var pred=currentManualSavePredecessor(ta);
  body.expected_current_allocation_id=pred.id;
  body.expected_current_allocation_version=pred.version;
  return body;
}
function renderManualTargetSaveState(result,message,isError){
  var btn=document.getElementById('btn-aa-manual-save');
  var status=document.getElementById('aa-manual-save-status');
  if(btn){
    btn.disabled=!(result&&result.valid);
    btn.title=btn.disabled?'Manuelle Speicherung gesperrt – siehe Hinweise oberhalb.':'';
  }
  if(!status)return;
  if(message){
    status.innerHTML='<div class="'+(isError?'bad':'ok')+'">'+escapeHtml(message)+'</div>';
    return;
  }
  var errs=(result&&result.errors)||[];
  status.innerHTML=errs.map(function(m){return '<div>'+escapeHtml(m)+'</div>';}).join('');
}
function manualTargetSaveErrorText(e){
  var status=Number(e&&e.status||0);
  var detail=String(e&&e.detail||e&&e.message||'Unbekannter Fehler');
  if(status===404)return 'Die Hausmatrix-Policy dieser Strategie ist nicht mehr aktuell – bitte zuerst «Neu berechnen». ('+detail+')';
  if(status===409)return 'Speichern nicht möglich: '+detail;
  if(status===422)return 'Eingabe abgelehnt: '+detail;
  if(status===403)return 'Keine Berechtigung: '+detail;
  return 'Speichern fehlgeschlagen: '+detail;
}
async function saveManualTargetAllocationFromModal(){
  var check=computeManualTargetSaveValidation();
  renderManualTargetSaveState(check);
  if(!check.valid)return false;
  var mid=typeof getActiveMandateId==='function'?getActiveMandateId():null;
  if(!mid||(typeof isDemoMandateId==='function'&&isDemoMandateId(mid))){
    renderManualTargetSaveState(check,'Manuelle Speicherung ist nur für ein echtes Mandat möglich.',true);
    return false;
  }
  var payload=buildManualTargetAllocationPayload(check.values,currentManualSaveContext(),check.reason);
  var btn=document.getElementById('btn-aa-manual-save');
  if(btn)btn.disabled=true;
  try{
    var saveBase=currentManualSaveContext();
    var saved=await API.post('/mandates/'+encodeURIComponent(mid)+'/target-allocation',payload);
    if(saved&&saved.id&&saveBase&&saveBase.id){
      strategyState.manualSaveRef={baseId:String(saveBase.id),id:String(saved.id),version:(saved.version!=null?Number(saved.version):null)};
    }
    var warnings=(saved&&Array.isArray(saved.manual_override_warnings))?saved.manual_override_warnings:[];
    var msg='Manuelle Soll-Allokation gespeichert'+(saved&&saved.version!=null?' (Version '+saved.version+')':'')+'.'+(warnings.length?' Hinweise: '+warnings.join(' · '):'');
    var reasonEl=document.getElementById('aa-manual-save-reason');
    if(reasonEl)reasonEl.value='';
    renderManualTargetSaveState(computeManualTargetSaveValidation(),msg,false);
    afterManualTargetSave(); // N-933R-02 / N-934-03
    return true;
  }catch(e){
    renderManualTargetSaveState(computeManualTargetSaveValidation(),manualTargetSaveErrorText(e),true);
    return false;
  }
}
// BAND-DEVIATION-REASON-REQUIRED-001 (Produktentscheid 2026-10-14): verlaesst
// eine Mandatsbandbreite die Hausmatrix-Bandbreite des Risikoprofils, ist eine
// dokumentierte Begruendung Pflicht (prefs.bandDeviationReason). Ohne sie
// blockiert das Freigabe-Gate im Backend. Vergleichsbasis ist
// house_matrix_bands aus dem Engine-Payload -- die Bucket-Bandbreite ist nach
// einem Override bereits die Mandatsbandbreite.
function currentHouseMatrixBands(){
  var alloc=strategyState&&strategyState.allocation;
  var bands=alloc&&alloc.house_matrix_bands;
  return bands&&typeof bands==='object'?bands:null;
}
function bandHouseDeviationsFromModal(){
  var house=currentHouseMatrixBands();
  if(!house)return [];
  var inputs=document.querySelectorAll('#qt-modal .qtinp[data-bucket][data-field]');
  var values={};
  inputs.forEach(function(input){
    var bucket=normalizeBandKey(input.getAttribute('data-bucket'));
    var field=String(input.getAttribute('data-field')||'');
    if(!values[bucket])values[bucket]={};
    values[bucket][field]=parseBandPercentInput(input.value);
  });
  var deviations=[];
  Object.keys(values).forEach(function(bucket){
    var hb=house[bucket];
    if(!hb)return;
    var mn=values[bucket].min_bps, mx=values[bucket].max_bps;
    var hmin=Number(hb.min_bps), hmax=Number(hb.max_bps);
    if((mn!=null&&mn<hmin)||(mx!=null&&mx>hmax)){
      deviations.push({bucket:bucket,label:({equities:'Aktien',bonds:'Obligationen',real_estate:'Immobilien',alternatives:'Alternative',liquidity:'Liquidität'})[bucket]||bucket,min:mn==null?hmin:mn,max:mx==null?hmax:mx,houseMin:hmin,houseMax:hmax});
    }
  });
  return deviations;
}
function buildBandDeviationReasonBoxHtml(prefs){
  var reason=prefs&&typeof prefs.bandDeviationReason==='string'?prefs.bandDeviationReason:'';
  return '<div id="aa-band-deviation-box" style="display:none;margin-top:10px;padding:8px 10px;border:1px solid #c9a227;border-left:3px solid #8a6718;border-radius:var(--r);background:#fbf4df">'
    +'<div style="font-size:12px;font-weight:600;color:#5c4510;margin-bottom:4px">Abweichung vom Eignungsrahmen des Risikoprofils</div>'
    +'<div id="aa-band-deviation-list" style="font-size:12px;color:var(--n6);line-height:1.5;margin-bottom:6px"></div>'
    +'<label for="aa-band-deviation-reason" style="font-size:12px;text-transform:uppercase;letter-spacing:0.05em;color:var(--n4)">Begründung (Pflicht, wird im Kundendokument ausgewiesen)</label>'
    +'<textarea id="aa-band-deviation-reason" rows="3" maxlength="2000" style="width:100%;box-sizing:border-box;font-size:12px;margin-top:3px" placeholder="Warum verlässt die Mandatsbandbreite den Rahmen des Risikoprofils? (mind. 20 Zeichen, keine Floskeln)">'+escapeHtml(reason)+'</textarea>'
    +'<div style="font-size:12px;color:#8a6718;margin-top:3px">Ohne dokumentierte Begründung ist die Freigabe der Empfehlung blockiert.</div>'
    +'</div>';
}
// CMA-CURRENCY-GUARD-001: Basiswaehrung != Waehrungsbasis der Kapital-
// marktannahmen -> Strategie berechnet, aber "nicht freigegeben". Freigabe
// und Kundendokumente sind im Backend blockiert (409 CMA_CURRENCY_MISMATCH),
// bis eine dokumentierte Beraterbestaetigung (prefs.cmaCurrencyMismatchReason)
// im Snapshot der neu berechneten Strategie steht.
function buildCmaCurrencyGuardHtml(guard){
  if(!guard||!guard.reason_code)return '';
  var acknowledged=guard.status==='acknowledged';
  var prefs=loadAllocationPreferences();
  var reason=prefs&&typeof prefs.cmaCurrencyMismatchReason==='string'?prefs.cmaCurrencyMismatchReason:'';
  return '<div id="aa-cma-currency-guard" data-reason-code="'+escapeHtml(guard.reason_code||'')+'" style="margin-bottom:8px;padding:8px 10px;border:1px solid #9E4747;border-left:3px solid #9E4747;border-radius:var(--r);background:#F0D9D9">'
    +'<div style="font-size:12px;font-weight:600;color:#9E4747;margin-bottom:4px">'+(acknowledged?'Währungsbasis bewusst bestätigt':'Strategie nicht freigegeben')+' ['+escapeHtml(guard.reason_code||'')+']</div>'
    +'<div style="font-size:12px;color:var(--n6);line-height:1.5;margin-bottom:6px">'+escapeHtml(guard.message||'')+'</div>'
    +'<label for="aa-cma-currency-reason" style="font-size:12px;text-transform:uppercase;letter-spacing:0.05em;color:var(--n4)">Bewusste Bestätigung (Begründung, wird im Kundendokument ausgewiesen)</label>'
    +'<textarea id="aa-cma-currency-reason" rows="2" maxlength="2000" x-change="onCmaCurrencyReasonChange()" style="width:100%;box-sizing:border-box;font-size:12px;margin-top:3px" placeholder="Warum soll die Strategie trotz abweichender Währungsbasis freigegeben werden? (mind. 20 Zeichen, keine Floskeln)">'+escapeHtml(reason)+'</textarea>'
    +(guard.acknowledgement_error?'<div style="font-size:12px;color:#9E4747;margin-top:3px">'+escapeHtml(guard.acknowledgement_error)+'</div>':'')
    +'<div style="font-size:12px;color:#9E4747;margin-top:3px">'+(acknowledged?'Freigabe möglich; der Hinweis erscheint im Kundendokument.':'Finalisierung und Kundendokumente sind blockiert. Begründung erfassen und Strategie neu berechnen.')+'</div>'
    +'</div>';
}
function onCmaCurrencyReasonChange(){
  persistAllocationPreferences();
  if(typeof markStrategyDirty==='function')markStrategyDirty('Begründung zur Währungsbasis erfasst: Strategie neu berechnen.');
}
function updateBandDeviationReasonBox(){
  var box=document.getElementById('aa-band-deviation-box');
  if(!box)return;
  var deviations=bandHouseDeviationsFromModal();
  box.style.display=deviations.length?'block':'none';
  var list=document.getElementById('aa-band-deviation-list');
  if(list){
    list.innerHTML=deviations.map(function(d){
      return escapeHtml(d.label)+': Mandatsband '+fmtPct(d.min,1)+'–'+fmtPct(d.max,1)+' ausserhalb Hausmatrix '+fmtPct(d.houseMin,1)+'–'+fmtPct(d.houseMax,1);
    }).join('<br>');
  }
}
function applyAllocationBandOverrides(){
  // BAND-EDITOR-VALIDATION-001: Uebernahme gesperrt, bis alle Felder gueltig sind.
  var check=typeof validateBandEditorModal==='function'?validateBandEditorModal():{valid:true};
  if(!check.valid){
    var firstBad=document.querySelector('#qt-modal .qtinp.is-invalid');
    if(firstBad&&firstBad.focus)firstBad.focus();
    return false;
  }
  persistAllocationPreferences();
  buildQT('qt-modal');
  updateBandOverrideStatus(collectBandOverridesFromModal()||{});
  markStrategyDirty('Bandbreiten angepasst: Strategie neu berechnen.',0,'manual');
  return true;
}
function resetAllocationBandOverrides(){
  var prefs=mergeAllocationPreferences(buildDefaultAllocationPreferences(),loadAllocationPreferences());
  prefs.bands={};
  delete prefs.bandDeviationReason;
  persistAllocationPreferences(prefs);
  buildQT('qt-modal');
  updateBandOverrideStatus({});
  markStrategyDirty('Individuelle Bandbreiten zurückgesetzt: Strategie neu berechnen.',0,'manual');
}
function formatIsoLocal(value){
  if(!value)return 'Nicht verfügbar';
  try{
    return new Date(value).toLocaleString('de-CH',{year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'});
  }catch(e){
    return String(value);
  }
}
function engineRuntimeInfoBox(text){
  return '<div style="font-size:12px;color:var(--n4)">'+escapeHtml(text||'Keine Daten vorhanden.')+'</div>';
}
function renderEngineRuntimeCardList(cards){
  return cards.map(function(card){
    return '<div style="background:var(--surface);border:1px solid var(--b1);border-radius:var(--r2);padding:10px 12px"><div style="font-size:12px;font-weight:600;letter-spacing:0.08em;text-transform:uppercase;color:var(--n4);margin-bottom:4px">'+escapeHtml(card.label)+'</div><div style="font-family:var(--f-d);font-size:18px;color:var(--n8)">'+escapeHtml(card.value)+'</div><div style="font-size:12px;color:var(--n5);margin-top:3px">'+escapeHtml(card.sub)+'</div></div>';
  }).join('');
}
function renderEngineRuntimeDetailList(items){
  return (items||[]).map(function(item){
    return '<div style="font-size:12px;color:var(--n6);line-height:1.6;padding:7px 9px;background:var(--bg);border:1px solid var(--b1);border-radius:var(--r)">'+escapeHtml(item)+'</div>';
  }).join('');
}
function summarizeMarketProviderRole(role){
  if(!role||typeof role!=='object')return null;
  var current=role.current||{};
  var target=role.target||{};
  function entryLabel(entry){
    if(!entry||typeof entry!=='object')return '';
    var label=String(entry.label||entry.name||'').trim();
    if(!label)return '';
    if(entry.api_key_required&&!entry.api_key_present)return label+' (API-Key offen)';
    if(entry.contract_required&&!entry.configured)return label+' (Vertrag/API-Key offen)';
    return label;
  }
  var currentBits=[];
  var targetBits=[];
  var currentPrimary=entryLabel(current.primary);
  var currentFallback=entryLabel(current.fallback);
  var targetPrimary=entryLabel(target.primary);
  var targetFallback=entryLabel(target.fallback);
  if(currentPrimary)currentBits.push(currentPrimary);
  if(currentFallback)currentBits.push('Fallback '+currentFallback);
  if(targetPrimary)targetBits.push(targetPrimary);
  if(targetFallback)targetBits.push('Fallback '+targetFallback);
  if(!currentBits.length&&!targetBits.length)return null;
  return {
    label:String(role.label||'Provider'),
    value:currentBits.length?currentBits.join(' / '):'Noch nicht aktiv',
    sub:targetBits.length?('Ziel: '+targetBits.join(' / ')+(target.wired===false?' (noch nicht verdrahtet)':'')):'Kein Zielprovider hinterlegt'
  };
}
function engineMarketRuntimeCard(label,value,sub){
  return '<div class="market-runtime-card">'
    +'<div class="market-runtime-k">'+escapeHtml(label||'Info')+'</div>'
    +'<div class="market-runtime-v">'+escapeHtml(value||'n/a')+'</div>'
    +(sub?('<div class="market-runtime-s">'+escapeHtml(sub)+'</div>'):'')
    +'</div>';
}
// UX-1 (Befund 14): Prognosehorizont aus dem Payload (projection_horizon, #645)
// statt hart codiert '7J'; Fallback Simulationshorizont, sonst neutral.
function engineProjectionHorizonSub(result,sim){
  var info=result&&result.projection_horizon&&typeof result.projection_horizon==='object'?result.projection_horizon:null;
  var years=parseInt(String((info&&info.years)||(sim&&sim.horizon_years)||''),10);
  if(isFinite(years)&&years>0)return 'Erwartung p.a. · Prognosehorizont '+years+' Jahre · Basis Beratungsvermögen';
  return 'Erwartung p.a. · Basis Beratungsvermögen';
}
function engineRebalanceModeLabel(mode){
  var key=String(mode||'bands');
  var map={bands:'Bandbreiten',calendar:'Jährlich',none:'Kein Rebalancing'};
  return map[key]||key;
}
function buildEngineSummaryCards(result, sim, mc){
  var advisoryChf=Number(result.advisory_wealth_rappen||0)/100;
  var totalChf=Number(result.total_wealth_rappen||0)/100;
  var rebalanceCount=sim&&Array.isArray(sim.rebalancing_events)?sim.rebalancing_events.length:0;
  return [
    {label:'House Matrix',value:(result.house_matrix_profile||'n/a')+' / Score '+String(result.score_bucket||'-'),sub:'Risikoprofil setzt das Maximalbudget'},
    {label:'Risikobudget',value:formatBpsPercent(result.risk_budget_bps||0),sub:'Erlaubter Anteil risikobehafteter Anlagen'},
    {label:'Risikobehafteter Anteil',value:formatBpsPercent(result.risky_fraction_total_bps||0),sub:'Spielraum bis Risikobudget '+formatBpsPercent(result.risky_fraction_headroom_bps||0)},
    {label:'Liquiditätsbedarf',value:formatRappen(result.reserve_needed_rappen||0),sub:'Laufend '+formatRappen(result.recurring_net_cashflow_rappen!=null?result.recurring_net_cashflow_rappen:result.annual_net_cashflow_rappen||0)+' · Kapital '+formatRappen(result.capital_net_cashflow_rappen||0)},
    {label:'Beratungsvermögen',value:formatCompactCHF(advisoryChf),sub:totalChf?AresRounding.formatPercent(advisoryChf/Math.max(1,totalChf)*100,0,{typography:'screen'})+' des Gesamtvermögens':'Kein Gesamtvermögen'},
    {label:'Rendite / Volatilität',value:(fmtPct(Number(result.expected_return_bps||0),1))+' / '+(fmtPct(Number(result.expected_volatility_bps||0),1)),sub:engineProjectionHorizonSub(result,sim)},
    {label:'Aktiengewicht',value:formatBpsPercent((result.asset_class_risky_weights_bps||{}).equities||0),sub:'Risikobehafteter Anteil aus Aktien'},
    {label:'Rebalancing',value:rebalanceCount?String(rebalanceCount)+(rebalanceCount===1?' Anpassung':' Anpassungen'):'Innerhalb Bandbreiten',sub:sim?('Modus: '+engineRebalanceModeLabel(sim.rebalance_mode)):'Noch keine Simulation'},
    {label:'Simulation',value:mc?(String(mc.simulations||0)+' Verläufe'):'n/a',sub:mc?('Median-Rendite '+(fmtPct(Number(mc.target_annualized_return_p50_bps||0),1))+' p.a.'):'Noch keine Simulation'},
    {label:'Verlustrisiko',value:mc?fmtProbPct(mc.target_downside_probability_pct||0):'n/a',sub:'Anteil der Verläufe unter Startwert'}
  ];
}
function buildMarketRuntimeHtml(result){
  var runtime=strategyState.marketRuntime&&strategyState.marketRuntime.prices?strategyState.marketRuntime.prices:null;
  var refresh=runtime&&runtime.last_refresh_summary?runtime.last_refresh_summary:null;
  var quality=runtime&&runtime.quality?runtime.quality:null;
  var providerRoles=runtime&&runtime.provider_roles?runtime.provider_roles:null;
  var providerRoleCards=providerRoles?[
    summarizeMarketProviderRole(providerRoles.market_prices),
    summarizeMarketProviderRole(providerRoles.reference_data),
    summarizeMarketProviderRole(providerRoles.id_mapping),
    summarizeMarketProviderRole(providerRoles.macro_core),
    summarizeMarketProviderRole(providerRoles.macro_switzerland),
    summarizeMarketProviderRole(providerRoles.enterprise_reference)
  ].filter(Boolean):[];
  var marketCards=[
    engineMarketRuntimeCard(
      'Preisruntime',
      runtime?(((runtime.scheduler_enabled&&runtime.scheduler_running)?'Aktiv':'Inaktiv')+' / '+String(runtime.provider||'n/a')):'Nicht verfügbar',
      refresh?('Letzter Refresh '+formatIsoLocal(refresh.finished_at||refresh.started_at)+' / '+String(refresh.processed||0)+' verarbeitet / '+String(refresh.failed||0)+' Fehler'):'Noch kein Preis-Refresh protokolliert'
    ),
    engineMarketRuntimeCard(
      'Kapitalmarktannahmen',
      (result.capital_market_assumption_set||'n/a')+' / '+(result.capital_market_source||'unbekannt'),
      'Live-Preise werden für Bewertung, Drift und Rebalancing genutzt; strategische Rendite- und Volatilitätsannahmen bleiben bewusst separat versioniert.'
    )
  ];
  providerRoleCards.forEach(function(card){
    marketCards.push(engineMarketRuntimeCard(card.label,card.value,card.sub));
  });
  if(quality){
    marketCards.push(
      engineMarketRuntimeCard(
        'Preisqualität',
        String(quality.fresh_coverage_pct||0)+'% fresh',
        'Aktiv '+String(quality.active_products_count||0)+' / stale '+String(quality.stale_products_count||0)+' / ohne Preis '+String(quality.missing_price_count||0)
      ),
      engineMarketRuntimeCard(
        'Lookup & Mapping',
        'Direkt '+String(quality.direct_symbol_lookup_products_count||0)+' / Proxy '+String(quality.proxy_lookup_products_count||0),
        'Nur ISIN '+String(quality.direct_isin_lookup_products_count||0)+' / synthetisch '+String(quality.synthetic_lookup_products_count||0)+' / Lücken '+String(quality.mapping_gap_count||0)+(quality.latest_price_date?(' / letztes Preisdatum '+String(quality.latest_price_date)):'')
      )
    );
  }
  return '<div class="market-runtime-grid">'+marketCards.join('')+'</div>';
}
function buildLiveSummaryHtml(live){
  if(!live){
    return engineRuntimeInfoBox('Noch kein live bewertetes Rezept verfügbar. Die Drift-Logik aktiviert sich mit einer Produkt-Empfehlung und Preisen.');
  }
  return renderEngineRuntimeDetailList([
    'Stand: '+String(live.as_of_date||'n/a')+' / Referenzanker '+String(live.reference_anchor_date||'n/a'),
    'Live-Marktwert '+formatRappen(live.live_total_value_rappen||0)+' / Turnover für Rückführung '+formatRappen(live.turnover_required_rappen||0),
    'Bandbrüche: '+((live.breached_asset_classes||[]).length?(live.breached_asset_classes||[]).map(assetDisplayName).join(', '):'keine'),
    'Methodik: '+String(live.methodology||'')
  ]);
}
function buildAssetClassAssumptionHtml(items){
  return (items||[]).map(function(item){
    return '<div style="display:grid;grid-template-columns:1fr 56px 56px 56px 72px 72px;gap:8px;align-items:center;padding:7px 9px;background:var(--bg);border:1px solid var(--b1);border-radius:var(--r)"><div><div style="font-size:12px;font-weight:500;color:var(--n8)">'+escapeHtml(item.asset_class||'Asset-Klasse')+'</div><div style="font-size:12px;color:var(--n5);margin-top:3px">'+escapeHtml(item.liquidity_profile||'')+'</div></div><div style="font-size:12px;color:var(--n7);text-align:right">'+formatBpsPercent(item.current_weight_bps||0)+'</div><div style="font-size:12px;color:var(--n7);text-align:right">'+formatBpsPercent(item.target_weight_bps||0)+'</div><div style="font-size:12px;color:var(--n7);text-align:right">'+formatBpsPercent(item.risky_fraction_bps||0)+'</div><div style="font-size:12px;color:var(--n7);text-align:right">'+(fmtPct(Number(item.expected_return_bps||0),1))+'</div><div style="font-size:12px;color:var(--n7);text-align:right">'+(fmtPct(Number(item.expected_volatility_bps||0),1))+'</div></div>';
  }).join('')||engineRuntimeInfoBox('Noch keine Asset-Class-Annahmen berechnet.');
}
// LIQUIDITY-INSTRUMENT-MODEL-001: Herkunft der Sub-Kennzahl lesbar, nie roher Code.
var SUB_ASSET_SOURCE_LABELS={'CMA Sub-Asset-Class':'Kapitalmarktannahme (Sub-Anlageklasse)','Asset-Class fallback':'Kapitalmarktannahme (Anlageklasse)','unapproved_code_default':'Modellannahme (nicht IC-freigegeben)','legacy_missing_unavailable':'Historisch nicht verfügbar'};
function subAssetSourceLabel(source){var key=String(source==null?'':source);return Object.prototype.hasOwnProperty.call(SUB_ASSET_SOURCE_LABELS,key)?SUB_ASSET_SOURCE_LABELS[key]:'Andere Quelle';}
function buildSubAssetClassAssumptionHtml(items){
  var rows=Array.isArray(items)?items:[];
  if(!rows.length)return '';
  return '<div style="margin-top:10px"><div style="font-size:12px;font-weight:600;letter-spacing:0.06em;text-transform:uppercase;color:var(--n4);margin-bottom:6px">Sub-Anlageklassen</div><div style="display:flex;flex-direction:column;gap:5px">'+rows.map(function(item){
    return '<div style="display:grid;grid-template-columns:1.2fr 72px 72px 88px;gap:8px;align-items:center;padding:6px 9px;background:#fff;border:1px solid var(--b1);border-radius:var(--r)"><div><div style="font-size:12px;font-weight:600;color:var(--n8)">'+escapeHtml(aresTerm(item.sub_asset_class||'Subanlageklasse'))+'</div><div style="font-size:12px;color:var(--n5);margin-top:2px">'+escapeHtml(item.asset_class||'Anlageklasse')+' / '+escapeHtml(subAssetSourceLabel(item.source))+'</div></div><div style="font-size:12px;color:var(--n7);text-align:right">'+(fmtPct(Number(item.expected_return_bps||0),1))+'</div><div style="font-size:12px;color:var(--n7);text-align:right">'+(fmtPct(Number(item.expected_volatility_bps||0),1))+'</div><div style="font-size:12px;color:var(--n5);text-align:right">Sub-CMA</div></div>';
  }).join('')+'</div></div>';
}
function buildSimulationEventsHtml(sim){
  if(sim&&Array.isArray(sim.rebalancing_events)&&sim.rebalancing_events.length){
    return sim.rebalancing_events.slice(0,4).map(function(item){
      var buckets=(item.breached_buckets||[]).length?(item.breached_buckets||[]).join(', '):'Kalender-Reset';
      return '<div style="font-size:12px;color:var(--n6);line-height:1.6;padding:7px 9px;background:var(--bg);border:1px solid var(--b1);border-radius:var(--r)"><strong>'+escapeHtml(item.year||'')+'</strong> / '+escapeHtml(buckets)+' / Turnover '+formatRappen(item.turnover_rappen||0)+'<div style="font-size:12px;color:var(--n5);margin-top:3px">'+escapeHtml(item.notes||'')+'</div></div>';
    }).join('');
  }
  return '<div style="font-size:12px;color:var(--n6);line-height:1.6;padding:7px 9px;background:var(--bg);border:1px solid var(--b1);border-radius:var(--r)">'+escapeHtml(sim?'Simulation bleibt über den gewählten Horizont innerhalb der Bandbreiten.':'Simulation wird nach der ersten Berechnung angezeigt.')+'</div>';
}
function buildMonteCarloSummaryHtml(mc){
  if(!mc)return engineRuntimeInfoBox('Monte-Carlo-Bandbreiten werden nach der ersten Berechnung angezeigt.');
  var modelBasis=mc.model_basis||{};
  var dynamics=String(modelBasis.portfolio_dynamics||'bands');
  var tail=String(modelBasis.tail_model||'lognormal');
  var mcTargetP10=Array.isArray(mc.target_p10_series_rappen)&&mc.target_p10_series_rappen.length?mc.target_p10_series_rappen[mc.target_p10_series_rappen.length-1]:0;
  var mcTargetP50=Array.isArray(mc.target_p50_series_rappen)&&mc.target_p50_series_rappen.length?mc.target_p50_series_rappen[mc.target_p50_series_rappen.length-1]:0;
  var mcTargetP90=Array.isArray(mc.target_p90_series_rappen)&&mc.target_p90_series_rappen.length?mc.target_p90_series_rappen[mc.target_p90_series_rappen.length-1]:0;
  return renderEngineRuntimeDetailList([
    'Pfade: '+String(mc.simulations||0)+' / Seed '+String(mc.seed||'n/a')+' / Horizont '+String(mc.horizon_years||0)+' Jahre',
    'Terminalband Soll: P10 '+formatRappen(mcTargetP10)+' / P50 '+formatRappen(mcTargetP50)+' / P90 '+formatRappen(mcTargetP90),
    'P50-Rendite: '+(fmtPct(Number(mc.target_annualized_return_p50_bps||0),1))+' p.a. / Downside '+fmtProbPct(mc.target_downside_probability_pct||0),
    '1J Risiko: VaR 95 '+formatRiskLossBps(mc.target_var_95_1y_bps)+' / CVaR 95 '+formatRiskLossBps(mc.target_cvar_95_1y_bps)+' / Verlust-Wkeit '+formatProbabilityPct(mc.target_loss_probability_1y_pct),
    'Max Drawdown: P50 '+formatRiskLossBps(mc.target_max_drawdown_p50_bps)+' / Stress P95 '+formatRiskLossBps(mc.target_max_drawdown_p95_bps),
    'Methodik: Umsetzungsprojektion ('+dynamics+', '+tail+'); getrennt von der Allokationsentscheidung.'
  ]);
}
function buildMonteCarloGoalsHtml(mc){
  if(!(mc&&Array.isArray(mc.goal_summaries)&&mc.goal_summaries.length)){
    return engineRuntimeInfoBox('Keine Zielpfade berechnet.');
  }
  // UX-1 (Befund 8): EINE Primaerkennzahl -- Erfolgswahrscheinlichkeit
  // (success_rate_pct) traegt die Ampel; Erreichungsgrad (Median) sekundaer.
  // Reine Anzeige, die Werte kommen unveraendert aus dem Payload.
  return mc.goal_summaries.slice(0,4).map(function(item){
    var success=Number(item.success_rate_pct||0);
    var tone='var(--n7)';
    return '<div style="display:flex;justify-content:space-between;align-items:flex-start;gap:12px;padding:7px 9px;background:var(--bg);border:1px solid var(--b1);border-radius:var(--r)"><div><div style="font-size:12px;font-weight:500;color:var(--n8)">'+escapeHtml(item.label||'Ziel')+'</div><div style="font-size:12px;color:var(--n5);margin-top:3px">Medianverm\u00f6gen '+escapeHtml(formatRappen(item.projected_value_p50_rappen||0))+'</div></div><div style="text-align:right"><div style="font-size:12px;color:'+tone+';font-weight:600" title="'+escapeHtml(GOAL_SUCCESS_PROBABILITY_TOOLTIP)+'">Erfolgs-Wkt. '+escapeHtml(fmtProbPct(success))+'</div><div style="font-size:12px;color:var(--n5);margin-top:3px" title="Erreichter Anteil des Ziels im mittleren Szenario (Median), auf 100 % begrenzt">Erreichungsgrad (Median) '+escapeHtml(fmtProbPct(Math.min(100,Number(item.funded_ratio_p50||0)*100)))+'</div></div></div>';
  }).join('');
}
// UX-1 (Befund 8): einheitliche Begriffe und sichtbare Ampel-Legende fuer
// alle Anzeigen, die nach den Schwellen 70/45 eingefaerbt werden.
var GOAL_SUCCESS_PROBABILITY_TOOLTIP='Anteil der simulierten Verl\u00e4ufe, in denen das Ziel vollst\u00e4ndig erreicht wird';
var GOAL_AMPEL_LEGEND_TEXT='Status: Einstufung der Zielkennzahl (Untergrenze gegen\u00fcber Zielniveau)';
// GOAL-STATUS-BY-SUCCESS-001 (CIO-Entscheid #667): EINE Quelle. Kanonisch
// ist die priorisierte, vom Optimizer publizierte Erfolgswahrscheinlichkeit
// (goal_analysis[].success_probability*, source 'optimizer') -- dieselbe wie
// im Bericht. Nur ohne Optimizer-Evidenz: Simulation (source 'simulation')
// mit Hinweis "Schaetzung aus Simulation". Ampel 70/45, nie Mischwert.
var GOAL_SUCCESS_ESTIMATE_HINT='Sch\u00e4tzung aus Simulation';
function goalSuccessPct(item){
  if(!item)return null;
  var v=item.success_probability_pct;
  if(v===null||v===undefined||v==='')v=item.path_success_rate_pct;
  if(v===null||v===undefined||v==='')return null;
  var n=Number(v);
  return isFinite(n)?Math.max(0,Math.min(100,Math.round(n))):null;
}
function goalSuccessIsEstimate(item){
  if(!item||goalSuccessPct(item)===null)return false;
  return item.success_probability_source!=='optimizer';
}
// Spiegel von services/goal_success_status.weighted_success_probability_bps
// (Bericht AR-2): Gewicht Goal.weight_bps roh (success_weight_bps), <= 0 -> 1.
function goalSuccessSummary(goals){
  var list=Array.isArray(goals)?goals:[];
  var weightedSum=0,weightTotal=0,scored=0,good=0,tight=0,critical=0,estimated=0;
  list.forEach(function(item){
    var pct=goalSuccessPct(item);
    if(pct===null)return;
    var raw=item.success_probability;
    var p=(raw!==null&&raw!==undefined&&raw!==''&&isFinite(Number(raw)))?Number(raw):pct/100;
    var w=Number(item.success_weight_bps||0);
    if(!(w>0))w=1;
    weightedSum+=p*w;weightTotal+=w;scored+=1;
    if(goalSuccessIsEstimate(item))estimated+=1;
    var k=goalStatusView(item).key;if(k==='erreichbar')good+=1;else if(k==='knapp')tight+=1;else if(k==='nicht_erreichbar')critical+=1;
  });
  var weightedBps=weightTotal>0?Math.round(weightedSum/weightTotal*10000):null;
  var weighted=weightedBps===null?null:Math.round(weightedBps/100);
  return {weighted:weighted,weightedBps:weightedBps,scored:scored,good:good,tight:tight,critical:critical,estimated:estimated};
}
function goalSuccessSubText(summary){
  if(!summary||!summary.scored)return 'Noch keine Simulation';
  var text;
  if(summary.critical)text=summary.critical+' Ziel(e) nicht erreichbar'+(summary.tight?(' \u00b7 '+summary.tight+' knapp'):'');
  else if(summary.tight)text=summary.tight+' Ziel(e) knapp';
  else text=summary.good===summary.scored?'Alle Ziele erreichbar':(summary.scored-summary.good)+' Ziel(e) nicht bewertbar';
  return summary.estimated?(text+' \u00b7 '+GOAL_SUCCESS_ESTIMATE_HINT):text;
}
function goalSuccessTileText(summary){
  return summary&&summary.weightedBps!=null?(fmtNumber(summary.weightedBps/100,0)+'\u00a0%'):'\u2014';
}
function setGoalSuccessTile(summary){
  setText('sr-goal-score',goalSuccessTileText(summary));
  var el=document.getElementById('sr-goal-score');
  if(el)el.style.color='var(--n6)';
}
// Ziele-Tab: Erfolgs-Wkt. aus der aktuellen (nicht veralteten) Allokation.
function goalSuccessFromCurrentAllocation(goalId){
  var allocation=(typeof strategyState!=='undefined'&&strategyState&&!strategyState.dirty)?strategyState.allocation:null;
  var rows=allocation&&Array.isArray(allocation.goal_analysis)?allocation.goal_analysis:[];
  for(var i=0;i<rows.length;i++){
    if(rows[i]&&String(rows[i].goal_id||'')===String(goalId||''))return rows[i];
  }
  return null;
}
function goalAmpelLegendHtml(){
  return '<div class="goal-ampel-legend" style="font-size:12px;color:var(--n5);padding:2px 2px 0">'+escapeHtml(GOAL_AMPEL_LEGEND_TEXT)+'</div>';
}
function allocationMessages(result){
  return result&&Array.isArray(result.messages)?result.messages:[];
}
function firstVisibleAllocationMessage(messages){
  var rows=Array.isArray(messages)?messages:[];
  return rows.filter(function(msg){return msg&&msg.severity==='conflict';})[0]
    || rows.filter(function(msg){return msg&&msg.severity==='warning';})[0]
    || null;
}
function messageActionLabel(code){
  var map={
    adjust_goal:'Ziel anpassen',
    extend_horizon:'Horizont pr\u00fcfen',
    increase_savings:'Sparrate pr\u00fcfen',
    review_riskprofile_with_assessment:'Eignungspr\u00fcfung',
    prioritize_goals:'Ziele priorisieren',
    review_constraints:'Leitplanken pr\u00fcfen'
  };
  return map[code]||String(code||'');
}
function renderAllocationMessageBanner(result){
  var banner=document.getElementById('al-message-banner');
  if(!banner)return;
  var msg=firstVisibleAllocationMessage(allocationMessages(result));
  if(!msg){
    banner.style.display='none';
    banner.querySelectorAll('.al-banner-title,.al-banner-body,.al-banner-actions').forEach(function(el){el.textContent='';}); // N-917R2-03: kein Text des vorigen Mandats im DOM
    return;
  }
  banner.className=msg.severity==='conflict'?'al-banner-conflict':'al-banner-warning';
  banner.style.display='flex';
  var title=banner.querySelector('.al-banner-title');
  var body=banner.querySelector('.al-banner-body');
  var actions=banner.querySelector('.al-banner-actions');
  if(title)title.textContent=msg.title||'Hinweis zur Strategie';
  if(body)body.textContent=msg.body_client||msg.body_advisor||'Bitte die Strategie im Review einordnen.';
  if(actions){
    var actionRows=Array.isArray(msg.actions)?msg.actions:[];
    actions.innerHTML=actionRows.slice(0,4).map(function(action){
      return '<span>'+escapeHtml(messageActionLabel(action))+'</span>';
    }).join('');
  }
}
// GOAL-ACHIEVABILITY-ATTRIBUTION-001 (2026-10-14): die Optimizer-Liste
// enthaelt priorisierte Zielzeilen (evaluation_scope=priority_funded) und
// GENAU EINE Plan-Solvenz-Zeile (evaluation_scope=joint_plan). Der gemeinsame
// Planwert ist kein Ziel und wird nie als Zielwahrscheinlichkeit gezeigt.
function allocationAchievabilityRaw(result){
  return result&&Array.isArray(result.goal_achievability)?result.goal_achievability:[];
}
function allocationAchievability(result){
  return allocationAchievabilityRaw(result).filter(function(row){
    return row&&row.evaluation_scope!=='joint_plan';
  });
}
function allocationPlanSolvency(result){
  return allocationAchievabilityRaw(result).filter(function(row){
    return row&&row.evaluation_scope==='joint_plan';
  })[0]||null;
}
// Zeile ohne Scope = Altbewertung: ein gemeinsamer Planwert je Zeile, der
// keine individuelle Ampel tragen darf (Publikationsquarantaene).
function goalAchievabilityIsLegacy(row){
  return !!row&&row.evaluation_scope!=='priority_funded';
}
var PLAN_SOLVENCY_LABEL='Plan-Solvenz (alle Ziele gemeinsam)';
var PRIORITY_FUNDED_LABEL='Erfolgswahrscheinlichkeit nach Priorit\u00e4t';
function planSolvencyHtml(plan){
  if(!plan)return '';
  var pct=Number(plan.probability||0)*100;
  return '<div class="goal-plan-solvency" data-scope="joint_plan" style="display:flex;justify-content:space-between;gap:8px;font-size:12px;color:var(--n6);padding:6px 8px;background:var(--bg);border:1px solid var(--b1);border-radius:var(--r)">'
    +'<span title="Anteil der simulierten Pfade, auf denen alle Ziele gemeinsam finanziert sind.">'+escapeHtml(PLAN_SOLVENCY_LABEL)+'</span>'
    +'<strong style="color:var(--n8)">'+escapeHtml(fmtProbPct(pct))+'</strong>'
    +'</div>';
}
function goalById(goalId){
  return (Array.isArray(currentGoals)?currentGoals:[]).filter(function(goal){
    return String(goal&&goal.id||'')===String(goalId||'');
  })[0]||null;
}
function goalAchievabilityLabel(row){
  var goal=goalById(row&&row.goal_id);
  return String((row&&(row.label||row.goal_label))||(goal&&goal.label)||row&&row.goal_id||'Ziel');
}
function hardnessDisplay(value){
  var key=String(value||'').toLowerCase();
  if(key.indexOf('hart')===0)return 'Hart';
  if(key.indexOf('opportun')===0)return 'Opportunistisch';
  return 'Prim\u00e4r';
}
// P5c / N-930-01: Zielstatus nur aus M-3 (goalStatusView).
var GOAL_STRATEGY_LEVEL_TOOLTIP='Zielniveau der Strategie: Einstufung des Optimierers gegen\u00fcber dem f\u00fcr dieses Ziel verlangten Sicherheitsniveau \u2013 nicht die Ampel';
function limitingFactorMeta(factor){
  var map={
    risikoprofil:{label:'Risikoprofil limitiert',tone:'danger'},
    liquiditaetsreserve:{label:'Liquidit\u00e4tsreserve bindend',tone:'warn'},
    bandbreite:{label:'Innerhalb der Bandbreiten',tone:'good'},
    zielkonflikt:{label:'Zielkonflikt erkannt',tone:'danger'},
    gemeinsamer_engpass:{label:'Gemeinsamer Engpass',tone:'danger'},
    solver_konvergenz:{label:'Bandbreiten-Mittelwert',tone:'warn'}
  };
  return map[factor]||{label:'Noch offen',tone:'neutral'};
}
function allocationMetaValue(result,name){
  var ta=result&&result.target_allocation?result.target_allocation:{};
  if(ta&&ta[name]!=null)return ta[name];
  if(result&&result[name]!=null)return result[name];
  if(name==='risky_fraction_bps_at_generation'&&result&&result.risky_fraction_total_bps!=null)return result.risky_fraction_total_bps;
  if(name==='risk_budget_bps_at_generation'&&result&&result.risk_budget_bps!=null)return result.risk_budget_bps;
  return null;
}
function rvBuildAllocationStory(result,riskAssessment){
  if(!result)return 'Die Allokations-Story erscheint nach der Strategie-Berechnung.';
  var factor=allocationMetaValue(result,'limiting_factor')||result.limiting_factor||'';
  var profile=(riskAssessment&&riskAssessment.final_profile)||result.house_matrix_profile||'dokumentiertes Profil';
  var maxRisky=Number(allocationMetaValue(result,'risk_budget_bps_at_generation')||0);
  var realRisky=Number(allocationMetaValue(result,'risky_fraction_bps_at_generation')||0);
  var maxTxt=maxRisky?fmtPct(maxRisky,0):'n/a';
  var realTxt=realRisky?fmtPct(realRisky,0):'n/a';
  if(factor==='risikoprofil')return 'Die Allokation sch\u00f6pft das Risikobudget des Profils "'+profile+'" (max. '+maxTxt+') bewusst aus. Effektiv risikobehaftet: '+realTxt+'.';
  if(factor==='liquiditaetsreserve')return 'Die Liquidit\u00e4tsreserve wirkt als Untergrenze. Der Optimierer h\u00e4lt den Mindestanteil sicherer Anlagen ein; effektiv risikobehaftet: '+realTxt+'.';
  if(factor==='bandbreite')return 'Die Allokation liegt innerhalb der Profilbandbreiten. Risikoprofil "'+profile+'" ist nicht bindend; effektiv risikobehaftet: '+realTxt+'.';
  if(factor==='zielkonflikt')return 'Mindestens zwei Ziele konkurrieren miteinander. Die Allokation ist ein dokumentierter Kompromiss; der Hinweis unten ordnet ihn ein.';
  if(factor==='gemeinsamer_engpass')return 'Mehrere Ziele scheitern am selben Engpass. Das ist ein Konflikt, nicht mehrere: wird der Engpass behoben, verbessern sich alle betroffenen Ziele gemeinsam.';
  if(factor==='solver_konvergenz')return 'Der Optimierer konnte nicht stabil konvergieren. Die Strategie nutzt den Bandbreiten-Mittelwert des Profils "'+profile+'".';
  return 'Strategie auf Risikoprofil "'+profile+'" ausgerichtet. Effektiv risikobehaftet: '+realTxt+'.';
}
function renderOptimizerAchievability(result){
  var block=document.getElementById('opt-achievability-block');
  var tbody=document.querySelector('#opt-achievability-table tbody');
  if(!block||!tbody)return;
  var rows=allocationAchievability(result);
  var planEl=document.getElementById('opt-plan-solvency');
  if(!rows.length){
    block.style.display='none';
    tbody.innerHTML='';
    if(planEl)planEl.innerHTML='';
    return;
  }
  block.style.display='';
  // GOAL-ACHIEVABILITY-ATTRIBUTION-001: Plan-Solvenz einmal, darunter je
  // Ziel die Zielerreichung nach Prioritaet.
  if(planEl)planEl.innerHTML=planSolvencyHtml(allocationPlanSolvency(result));
  tbody.innerHTML=rows.map(function(row){
    var prob=Number(row.probability||0);
    var legacy=goalAchievabilityIsLegacy(row);
    return '<tr data-scope="'+escapeHtml(legacy?'legacy_aggregate_unknown':'priority_funded')+'">'
      +'<td>'+escapeHtml(goalAchievabilityLabel(row))+'</td>'
      +'<td>'+escapeHtml(hardnessDisplay(row.hardness))+'</td>'
      +'<td class="num">'+escapeHtml(fmtProbPct(prob*100))+'</td>'
      +'<td>'+escapeHtml(legacy?'Altbewertung':goalStatusView(row).label)+goalRevisionCellHtml(row)+'</td>'
      +'</tr>';
  }).join('');
}
// GOAL-REVISION-DECISION-001 (Engine v11): die Engine stuft ein Ziel nie
// selbst herab. Findet die lokale Suche keine zulaessige Allokation mit
// ausreichender Sicherheit, erscheint beim Ziel nur ein VORSCHLAG; wirksam
// wird die Einstufung als nachrangiges Wunschziel erst mit einer begruendeten
// Berater-Entscheidung (POST .../revision-decisions). Keine Garantie- oder
// Unmoeglichkeitsaussage.
var goalRevisionEvidenceByGoal={};
var goalRevisionDialogState=null;
function goalRevisionCellHtml(row){
  var rev=row&&row.goal_revision;
  if(!rev||!row.goal_id)return '';
  goalRevisionEvidenceByGoal[String(row.goal_id)]=rev;
  if(rev.demoted_by_decision){
    return '<div class="goal-revision-note" style="font-size:12px;color:var(--n5);margin-top:3px">Nachrangiges Wunschziel (Beraterentscheid)</div>';
  }
  if(!rev.revision_suggested)return '';
  return '<div class="goal-revision-note" style="font-size:12px;color:var(--n5);margin-top:3px;line-height:1.4">'
    +'Mit den gepr\u00fcften Allokationen nicht mit ausreichender Sicherheit erreicht.'
    +'<br><button type="button" class="btn-link goal-revision-btn" data-goal-id="'+escapeHtml(String(row.goal_id))+'" x-click="openGoalRevisionDialog(this.getAttribute(\'data-goal-id\'))" style="font-size:12px;padding:0;margin-top:2px;background:none;border:0;color:var(--brand,#8a6d1f);cursor:pointer;text-decoration:underline">Als nachrangiges Wunschziel einstufen\u2026</button>'
    +'</div>';
}
// Gleiche Regeln wie services/override_reason_quality.py (Backend prueft
// erneut und bleibt massgeblich): >= 20 Zeichen, keine Floskel, >= 3 Woerter
// mit >= 4 Buchstaben und >= 2 verschiedenen Zeichen.
var GOAL_REVISION_REASON_MIN_LENGTH=20;
var GOAL_REVISION_GENERIC_PHRASES=['ok','o.k.','okay','ja','passt','fine','good','geht','n/a','na','keine','kein grund','test','tbd','todo','siehe oben','wie besprochen','siehe protokoll','kunde will','kundenwunsch','siehe akten','weiss nicht'];
function goalRevisionReasonIssue(text){
  var t=String(text||'').trim();
  if(!t)return 'Bitte eine Begr\u00fcndung erfassen.';
  if(t.length<GOAL_REVISION_REASON_MIN_LENGTH)return 'Mindestens '+GOAL_REVISION_REASON_MIN_LENGTH+' Zeichen (aktuell '+t.length+').';
  var norm=t.toLowerCase().replace(/\s+/g,' ').replace(/[.!?,;:]+$/,'');
  var generic=GOAL_REVISION_GENERIC_PHRASES.some(function(phrase){
    var esc=phrase.replace(/[.*+?^${}()|[\]\\]/g,'\\$&');
    return new RegExp('^(?:'+esc+')(?:\\s+'+esc+')*$').test(norm);
  });
  if(generic)return 'Bitte konkret begr\u00fcnden (keine Floskel).';
  var words=(t.match(/\p{L}+/gu)||[]).filter(function(w){
    return w.length>=4&&new Set(w.toLowerCase().split('')).size>=2;
  });
  if(words.length<3)return 'Bitte mit mindestens 3 aussagekr\u00e4ftigen W\u00f6rtern begr\u00fcnden.';
  return '';
}
function goalRevisionErrorText(e){
  var detail=e&&e.detail;
  if(detail&&typeof detail==='object'&&detail.message){
    return String(detail.message)+(detail.reason_code?' ['+detail.reason_code+']':'');
  }
  return parseApiError(e,'Die Einstufung konnte nicht erfasst werden.');
}
function openGoalRevisionDialog(goalId){
  var mid=typeof getActiveMandateId==='function'?getActiveMandateId():null;
  if(!mid||(typeof isDemoMandateId==='function'&&isDemoMandateId(mid))){
    showAppError('Die Einstufung ist nur f\u00fcr ein gespeichertes Mandat m\u00f6glich.');
    return;
  }
  var goal=goalById(goalId);
  var label=goal&&goal.label?String(goal.label):'Ziel';
  var rev=goalRevisionEvidenceByGoal[String(goalId)]||{};
  goalRevisionDialogState={goalId:String(goalId),mandateId:String(mid),label:label};
  var nameEl=document.getElementById('grv-goal');
  if(nameEl)nameEl.textContent=label;
  var evEl=document.getElementById('grv-evidence');
  if(evEl){
    var best=rev.best_probability!=null?fmtProbPct(Number(rev.best_probability)*100):'n/a';
    var tau=rev.tau!=null?fmtProbPct(Number(rev.tau)*100):'n/a';
    evEl.textContent='Beste gefundene Allokation: '+best+' (gefordert '+tau+'), Engine '+(rev.engine_version||'n/a');
  }
  var reason=document.getElementById('grv-reason');
  if(reason)reason.value='';
  updGoalRevisionBtn(false);
  om('m-goalrev');
}
function updGoalRevisionBtn(showError){
  var reason=document.getElementById('grv-reason');
  var err=document.getElementById('grv-error');
  var btn=document.getElementById('grv-submit');
  var issue=goalRevisionReasonIssue(reason?reason.value:'');
  if(btn)btn.disabled=!!issue;
  if(err){
    var visible=!!issue&&showError!==false&&!!(reason&&reason.value);
    err.textContent=visible?issue:'';
    err.style.display=visible?'block':'none';
  }
  return issue;
}
async function submitGoalRevision(){
  var state=goalRevisionDialogState;
  if(!state)return;
  var reasonEl=document.getElementById('grv-reason');
  var reason=String(reasonEl?reasonEl.value:'').trim();
  if(updGoalRevisionBtn(true))return;
  var btn=document.getElementById('grv-submit');
  if(btn)btn.disabled=true;
  try{
    await API.post('/mandates/'+state.mandateId+'/goals/'+encodeURIComponent(state.goalId)+'/revision-decisions',{reason:reason});
    cm('m-goalrev');
    goalRevisionDialogState=null;
    showAppSuccess('Ziel "'+state.label+'" als nachrangiges Wunschziel eingestuft.');
    if(typeof markStrategyDirty==='function'){
      markStrategyDirty('Ziel "'+state.label+'" als nachrangiges Wunschziel eingestuft: Strategie neu berechnen.');
    }
  }catch(e){
    var err=document.getElementById('grv-error');
    var msg=goalRevisionErrorText(e);
    if(err){err.textContent=msg;err.style.display='block';}
    showAppError(msg);
    if(btn)btn.disabled=false;
  }
}
function buildBuildingBlockReferenceHtml(items){
  return items.length?items.map(function(item){
    return '<div style="display:grid;grid-template-columns:1fr 66px;gap:8px;align-items:center;padding:6px 8px;background:var(--bg);border:1px solid var(--b1);border-radius:var(--r)"><div><div style="font-size:12px;font-weight:500;color:var(--n8)">'+escapeHtml(item.asset_class||'')+' / '+escapeHtml(aresTerm(item.sub_asset_class||''))+'</div><div style="font-size:12px;color:var(--n5);margin-top:2px">'+escapeHtml(item.universe||'Standard')+'</div></div><div style="font-size:12px;color:var(--n7);text-align:right">'+formatBpsPercent(item.risky_fraction_bps||0)+'</div></div>';
  }).join(''):engineRuntimeInfoBox('Building-Block-Referenz noch nicht geladen.');
}
function renderEngineRuntimePanels(result){
  ensureAllocationRuntimePanels();
  renderAllocationMessageBanner(result);
  var engine=document.getElementById('aa-engine-grid');
  var rationale=document.getElementById('aa-engine-rationale');
  var market=document.getElementById('aa-market-runtime');
  var liveSummary=document.getElementById('aa-live-summary');
  var liveAssets=document.getElementById('aa-live-assets');
  var livePositions=document.getElementById('aa-live-positions');
  var simEvents=document.getElementById('aa-sim-events');
  var mcSummary=document.getElementById('aa-mc-summary');
  var mcGoals=document.getElementById('aa-mc-goals');
  var assumptions=document.getElementById('aa-assumption-table');
  var suballoc=document.getElementById('aa-suballoc-table');
  var blocks=document.getElementById('aa-block-reference');
  if(!engine||!rationale||!market||!liveSummary||!liveAssets||!livePositions||!simEvents||!mcSummary||!mcGoals||!assumptions||!suballoc||!blocks)return;
  if(!result){
    engine.innerHTML='';
    rationale.innerHTML=engineRuntimeInfoBox('Noch keine Engine-Berechnung vorhanden.');
    market.innerHTML=engineRuntimeInfoBox('Marktdaten- und CMA-Status werden nach der ersten Berechnung angezeigt.');
    liveSummary.innerHTML=engineRuntimeInfoBox('Preisgetriebene Drift- und Rebalancing-Hinweise erscheinen mit dem ersten Live-Rezept.');
    liveAssets.innerHTML='';
    livePositions.innerHTML='';
    simEvents.innerHTML=engineRuntimeInfoBox('Simulation und Rebalancing-Ereignisse erscheinen nach der ersten Berechnung.');
    mcSummary.innerHTML=engineRuntimeInfoBox('Monte-Carlo-Bandbreiten werden nach der ersten Berechnung angezeigt.');
    mcGoals.innerHTML=engineRuntimeInfoBox('Ziel-Pfadanalyse erscheint nach der ersten Berechnung.');
    assumptions.innerHTML=engineRuntimeInfoBox('Noch keine Asset-Class-Annahmen berechnet.');
    suballoc.innerHTML=engineRuntimeInfoBox('Noch keine Subanlageklassen berechnet.');
    blocks.innerHTML=engineRuntimeInfoBox('Noch keine Building-Block-Referenz geladen.');
    return;
  }
  var sim=simulationPayload(result);
  var mc=monteCarloPayload(result);
  var live=liveRebalancingPayload(result)||(strategyState.recommendation?liveRebalancingPayload(strategyState.recommendation):null);
  engine.innerHTML=renderEngineRuntimeCardList(buildEngineSummaryCards(result, sim, mc));
  rationale.innerHTML=buildCmaCurrencyGuardHtml(result.cma_currency_guard)+((result.reasoning||[]).slice(0,7).map(function(item){
    return '<div style="font-size:12px;color:var(--n6);line-height:1.6;padding:7px 9px;background:var(--bg);border:1px solid var(--b1);border-radius:var(--r)">- '+escapeHtml(item)+'</div>';
  }).join('')||engineRuntimeInfoBox('Keine Reasoning-Punkte vorhanden.'));
  market.innerHTML=buildMarketRuntimeHtml(result);
  liveSummary.innerHTML=buildLiveSummaryHtml(live);
  liveAssets.innerHTML=renderLiveRebalancingBuckets(live);
  livePositions.innerHTML=renderLiveRebalancingPositions(live);
  assumptions.innerHTML=buildAssetClassAssumptionHtml(result.asset_class_assumptions||[])+buildSubAssetClassAssumptionHtml(result.sub_asset_class_assumptions_reference||[]);
  simEvents.innerHTML=buildSimulationEventsHtml(sim);
  mcSummary.innerHTML=buildMonteCarloSummaryHtml(mc);
  mcGoals.innerHTML=buildMonteCarloGoalsHtml(mc);
  suballoc.innerHTML=renderSubAllocationGroups(result.sub_allocations||[],result.buckets||[]);
  blocks.innerHTML=buildBuildingBlockReferenceHtml(Array.isArray(strategyState.buildingBlocks)?strategyState.buildingBlocks:[]);
}

function allocationBucketKey(label){
  var raw=String(label||'');
  if(raw.indexOf('Liquid')>=0)return 'Liquiditaet';
  if(raw.indexOf('Aktien')>=0)return 'Aktien';
  if(raw.indexOf('Anleihen')>=0||raw.indexOf('Obligation')>=0)return 'Obligationen';
  if(raw.indexOf('Immobilien')>=0)return 'Immobilien';
  if(raw.indexOf('Alternative')>=0||raw.indexOf('Gold')>=0||raw.indexOf('Private Equity')>=0)return 'Alternative';
  return raw;
}
function allocationTableGroupKey(label){
  return 'table:'+allocationBucketKey(label);
}
function allocationSubAllocationsForBucket(label){
  var bucketKey=allocationBucketKey(label);
  var allocation=strategyState&&strategyState.allocation?strategyState.allocation:null;
  var items=allocation&&Array.isArray(allocation.sub_allocations)?allocation.sub_allocations:[];
  return items.filter(function(item){
    return allocationBucketKey(item&&item.asset_class)===bucketKey;
  });
}
function toggleAllocationTableGroup(groupKey){
  var key=String(groupKey||'');
  var current=Object.prototype.hasOwnProperty.call(allocationSuballocExpanded,key)?Boolean(allocationSuballocExpanded[key]):false;
  allocationSuballocExpanded[key]=!current;
  buildAT();
}
function bindAllocationTableInteractions(){
  var table=document.getElementById('at');
  if(!table||table.dataset.bound==='1')return;
  table.dataset.bound='1';
  table.addEventListener('click',function(event){
    var target=event&&event.target&&event.target.closest?event.target.closest('[data-allocation-group]'):null;
    if(!target||!table.contains(target))return;
    event.preventDefault();
    var encoded=target.getAttribute('data-allocation-group')||'';
    if(!encoded)return;
    toggleAllocationTableGroup(decodeURIComponent(encoded));
  });
}
function buildAT(){
  const t=document.getElementById('at');if(!t)return;
  if(!(strategyState&&strategyState.allocation&&Array.isArray(strategyState.allocation.buckets)&&strategyState.allocation.buckets.length)){
    t.innerHTML=buildAllocationPendingSummaryHtml('table');
    return;
  }
  t.innerHTML=aaChartQuotaHtml(aaChartAllocItems());
}
function buildDLegend(){
  const el=document.getElementById('dnleg');if(!el)return;
  el.className='alloc-legend';
  var hasStrategy=!!(strategyState&&strategyState.allocation&&Array.isArray(strategyState.allocation.buckets)&&strategyState.allocation.buckets.length);
  if(!hasStrategy){
    var snapshot=currentAllocationInputSnapshot();
    el.innerHTML=aaChartPendingHtml({notice:strategyState&&strategyState.dirty&&strategyState.staleNotice?String(strategyState.staleNotice):'',riskReady:!!snapshot.riskReady,
      baseText:snapshot.advisoryRappen?formatRappen(snapshot.advisoryRappen,snapshot.wealthCurrency):'Beratungsvermögen noch offen'});
  }else{
    el.innerHTML=aaChartLegendHtml(aaChartAllocItems(),allocationReserveBreakdown(strategyState.allocation));
  }
  var dcv=document.querySelector('.dcv');
  if(dcv)dcv.innerHTML=donutCenterValueHtml(TOTAL);
}

function syncAllocationDonutFromStrategyState(){
  if(!(charts&&charts.dn&&charts.dn.data&&charts.dn.data.datasets&&charts.dn.data.datasets[0])){
    buildDLegend();
    return;
  }
  var hasStrategy=!!(strategyState&&strategyState.allocation&&Array.isArray(strategyState.allocation.buckets)&&strategyState.allocation.buckets.length);
  if(typeof aaChartApplyDonut==='function')aaChartApplyDonut(charts.dn,hasStrategy);
  // Referenzmethodik-treu: Torte = umschichtbares Beratungsvermögen; Reinvermögen (inkl.
  // Eigenheim-Fundament) als Kontext daneben ausweisen (Etappe 2, total_allocation).
  var _rc=document.getElementById('alloc-rein-context');
  if(_rc){
    var _a=strategyState&&strategyState.allocation;
    if(hasStrategy&&_a){
      var _ta=_a.total_allocation||{};
      var _rein=Math.max(0,Number(_a.total_wealth_rappen||_ta.total_base_rappen||0));
      // TOTAL-WEALTH-LIABILITY-001: nur der im Netto-Reinvermoegen verbleibende
      // Fundament-Teil (Immobilie netto Hypothek, abzueglich ggf. darauf
      // kaskadierter uebriger Schulden) -- nie mehr als das Reinvermoegen.
      var _found=Math.min(_rein,Math.max(0,Number(_ta.foundation_in_net_wealth_rappen||0)));
      var _nonPos=_ta.net_wealth_non_positive===true;
      var _uncovered=Math.max(0,Number(_ta.uncovered_liabilities_rappen||0));
      var _ber=Number(_a.advisory_wealth_rappen||0), _rbx=allocationReserveBreakdown(_a);
      var _f=aaChartMoney;
      _rc.innerHTML=aaChartContextHtml({rein:_rein,found:_found,nonPos:_nonPos,uncovered:_uncovered,ber:_ber,base:_rbx.strategyBaseRappen,reserve:_rbx.reserveRappen},_f);
      _rc.style.display='';
    }else{
      _rc.style.display='none';
    }
  }
  charts.dn.update();
  buildDLegend();
  // Roadmap #105: aria-label + sr-only Tabellen-Fallback dynamisch mit den
  // gleichen Zahlen wie die Legende fuellen (Screenreader-Nutzer lesen sonst
  // nur "SOLL-Allokation" ohne die tatsaechlichen Anteile/Betraege).
  try{
    var _dnCanvas=document.getElementById('ch-dn');
    var _dnTableBody=document.querySelector('#ch-dn-table tbody');
    if(hasStrategy){
      // G7: Zahlen wie Legende/PDF.
      var _rows=aaChartPrepare(aaChartAllocItems());
      if(_dnCanvas)_dnCanvas.setAttribute('aria-label','SOLL-Allokation: '+_rows.map(function(r){return r.name+' '+r.pct;}).join(', '));
      if(_dnTableBody)_dnTableBody.innerHTML=_rows.map(function(r){
        return '<tr><td>'+escapeHtml(r.name)+'</td><td>'+escapeHtml(aaChartPctNumber(r.pct))+'</td><td>'+escapeHtml(fmtNumber(r.amountChf,0))+'</td></tr>';
      }).join('');
    }else{
      if(_dnCanvas)_dnCanvas.setAttribute('aria-label','SOLL-Allokation: noch keine Strategie berechnet');
      if(_dnTableBody)_dnTableBody.innerHTML='<tr><td colspan="3">Strategie ausstehend — noch keine Allokation berechnet.</td></tr>';
    }
  }catch(_dnA){}
}

let charts={};
function initCharts(){
  if (typeof Chart === 'undefined') { console.warn('Chart.js not loaded; charts remain disabled until vendor_assets.py is executed.'); return; }
  var startYear=(new Date()).getFullYear();
  const yr=Array.from({length:11},function(_,idx){return startYear+idx;});
  const ist=yr.map(function(){return null;}); // H9 Nachtrag: leer bis Mandatsdaten geladen sind, kein Demo-Pfad
  const opt=yr.map(function(){return null;}); // H9: ohne Strategie keine erfundene SOLL-Kurve
  const wealthLineOptions=function(showLegend){
    return {
      responsive:true,
      maintainAspectRatio:false,
      interaction:{mode:'index',intersect:false},
      plugins:{
        legend:{display:!!showLegend,position:'top',labels:{font:{size:9},boxWidth:9,padding:7}},
        tooltip:{
          mode:'index',
          intersect:false,
          backgroundColor:'rgba(15,23,42,0.94)',
          titleFont:{size:11,weight:'600'},
          bodyFont:{size:11},
          padding:10,
          callbacks:{
            label:function(ctx){
              var label=ctx&&ctx.dataset&&ctx.dataset.label?ctx.dataset.label+': ':'';
              // G7 N4: Reihe traegt ihre Waehrung (aresCurrency); sonst Allokations-Reihe.
              var ds=ctx&&ctx.dataset;
              return label+(ds&&ds.aresCurrency!==undefined?formatRappen(Math.round(Number(ctx&&ctx.raw||0)*100000),ds.aresCurrency):formatRappen(Math.round(Number(ctx&&ctx.raw||0)*100000)));
            },
            afterLabel:function(ctx){
              var ds=ctx&&ctx.dataset;
              if(ds&&ds.__depletionIndex!=null&&ds.__depletionIndex>=0&&ctx.dataIndex===ds.__depletionIndex){
                return ds.__depletionAtSockel
                  ? '⚠ Finanzvermögen aufgebraucht — nur noch Immobilien-Sockel'
                  : '⚠ Vermögen aufgebraucht';
              }
              return undefined;
            }
          }
        }
      },
      elements:{point:{radius:0,hoverRadius:4,hitRadius:18}},
      scales:{
        // 2026-07-01: autoSkip + maxTicksLimit -> bei langen Horizonten (bis ~100
        // Jahre) nur ~12 horizontale Jahres-Ticks statt ~100 rotierte/gequetschte.
        x:{grid:{display:false},ticks:{font:{size:9},color:chartAxisColor(),autoSkip:true,maxRotation:0,maxTicksLimit:12}},
        y:{grid:{color:chartGridColor()},ticks:{font:{size:9},color:chartAxisColor(),callback:function(v){var n=Number(v)||0;if(n===0)return '0';var a=Math.abs(n),sg=n<0?'\u2212':'';if(a>=1000){var m=a/1000;return sg+(m===Math.round(m)?String(Math.round(m)):m.toFixed(1))+' Mio.';}return sg+Math.round(a)+'k';}}}
      }
    };
  };
  if(!charts.ist){
    const el=document.getElementById('ch-ist');
    // Referenz-Paritaet (2026-06-12): Ziel-Marker auf der Reinvermoegens-Zeitachse.
    // Lokales Inline-Plugin (kein globales chartjs-plugin-annotation noetig).
    const goalMarkerPlugin={
      id:'goalMarkers',
      afterDatasetsDraw:function(chart){
        var markers=chart&&chart.$goalMarkers;
        if(!markers||!markers.length)return;
        var xScale=chart.scales&&chart.scales.x, area=chart.chartArea, ctx=chart.ctx;
        if(!xScale||!area||!ctx)return;
        markers.forEach(function(m){
          if(m==null||m.index==null||m.index<0)return;
          var x=xScale.getPixelForValue(m.index);
          if(!isFinite(x))return;
          // Roadmap #54: Vermoegenszufluesse gruen, Ziele blau (klar unterscheidbar).
          var isInflow=m&&m.type==='inflow';
          var lineCol=isInflow?'rgba(21,128,61,0.40)':'rgba(30,75,143,0.40)';
          var solidCol=isInflow?'#15803d':'#1e4b8f';
          var boxCol=isInflow?'rgba(21,128,61,0.92)':'rgba(30,75,143,0.92)';
          ctx.save();
          ctx.beginPath();ctx.setLineDash([3,3]);ctx.lineWidth=1;ctx.strokeStyle=lineCol;
          ctx.moveTo(x,area.top+14);ctx.lineTo(x,area.bottom);ctx.stroke();ctx.setLineDash([]);
          ctx.fillStyle=solidCol;
          ctx.beginPath();ctx.moveTo(x,area.bottom-7);ctx.lineTo(x-4,area.bottom);ctx.lineTo(x+4,area.bottom);ctx.closePath();ctx.fill();
          ctx.font='600 9px sans-serif';ctx.textAlign='center';ctx.textBaseline='top';
          var lbl=String(m.shortLabel||m.label||(isInflow?'Zufluss':'Ziel'));
          var tw=ctx.measureText(lbl).width+6;
          var bx=Math.max(area.left+tw/2,Math.min(area.right-tw/2,x));
          ctx.fillStyle=boxCol;
          ctx.fillRect(bx-tw/2,area.top+1,tw,12);
          ctx.fillStyle='#fff';ctx.fillText(lbl,bx,area.top+2);
          ctx.restore();
        });
      }
    };
    if(el)charts.ist=new Chart(el.getContext('2d'),{
      type:'line',
      data:{
        labels:yr,
        datasets:[
          {label:'Aktueller Gesamtvermögenspfad',data:ist,borderColor:'rgba(146,64,14,0.75)',backgroundColor:'rgba(146,64,14,0.08)',borderWidth:2,pointRadius:0,fill:false,tension:0.4}
        ]
      },
      options:wealthLineOptions(false),
      plugins:[goalMarkerPlugin]
    });
    // Referenz-Paritaet: Alters-Achse (Haupt-/Partnerperson) unter den Jahren — nur
    // auf der IST-Reinvermoegenskurve, nicht auf den AA-Vergleichscharts.
    if(charts.ist&&charts.ist.options&&charts.ist.options.scales&&charts.ist.options.scales.x){
      if(!charts.ist.options.scales.x.ticks)charts.ist.options.scales.x.ticks={};
      charts.ist.options.scales.x.ticks.maxRotation=0;
      charts.ist.options.scales.x.ticks.autoSkip=true;
      charts.ist.options.scales.x.ticks.callback=function(value,index){
        var labels=(charts.ist&&charts.ist.data&&charts.ist.data.labels)||[];
        var lbl=(this&&this.getLabelForValue)?this.getLabelForValue(value):(labels[index]!=null?labels[index]:value);
        return projectionAgeAxisLabel(lbl);
      };
    }
  }
  // AA-UX-HONEST-FAN-001: Endwerte am rechten Rand + Ziel-Pillen fuer SOLL/IST-
  // Faecher (gleicher Rand in beiden Panels, damit die x-Achsen deckungsgleich bleiben).
  const aaFanAnnotationPlugin={
    id:'aaFanAnnotations',
    afterDatasetsDraw:function(chart){
      try{ if(typeof aaDrawFanAnnotations==='function')aaDrawFanAnnotations(chart); }catch(e){/* rein darstellend */}
    }
  };
  const aaFanChartOptions=function(o){
    o.layout={padding:{right:(typeof AA_FAN_LABEL_PAD==='number')?AA_FAN_LABEL_PAD:112}};
    return o;
  };
  if(!charts.aaCurrent){
    const el=document.getElementById('ch-aa-current');
    if(el)charts.aaCurrent=new Chart(el.getContext('2d'),{
      type:'line',
      data:{
        labels:yr,
        datasets:[
          {label:'Aktueller Beratungsvermögenspfad',data:ist,borderColor:'rgba(146,64,14,0.75)',backgroundColor:'rgba(146,64,14,0.08)',borderWidth:2,pointRadius:0,fill:false,tension:0.4}
        ]
      },
      options:aaFanChartOptions(wealthLineOptions(false)),
      plugins:[aaFanAnnotationPlugin]
    });
  }
  if(!charts.opt){
    const el=document.getElementById('ch-opt');
    if(el)charts.opt=new Chart(el.getContext('2d'),{
      type:'line',
      data:{
        labels:yr,
        datasets:[
          {label:'Optimierte Strategie',data:opt,borderColor:sollColor(),backgroundColor:sollColor(0.07),_sollTone:{border:null,bg:0.07},borderWidth:2,pointRadius:0,fill:true,tension:0.22,stepped:false}
        ]
      },
      options:aaFanChartOptions(wealthLineOptions(true)),
      plugins:[aaFanAnnotationPlugin]
    });
  }
  // ch-fp removed (page-fp removed)
  if(!charts.dn){
    const el=document.getElementById('ch-dn');
    if(el){charts.dn=new Chart(el.getContext('2d'),aaChartDonutConfig());syncAllocationDonutFromStrategyState();}
  }
  ensureAllocationRuntimePanels();
  normalizeAllocationLayout();
  normalizeConversationLabels();
  normalizeProjectionChartsPresentation();
  syncIstProjectionAxisScale();
  if(charts.ist)chartUpdateSettled(charts.ist);
  renderAllocationCashflowTimeline(strategyState&&strategyState.allocation?strategyState.allocation:null);
  buildAT();buildQT('qt-modal');renderEngineRuntimePanels(null);syncAllocationPendingViews();buildBudget();setupDrag();
}

const PERSONAS = [{"id": "HH-001", "name": "Lukas Meier", "household": "Single", "age": 32, "profession": "Ingenieur", "region": "ZH", "currency": "CHF", "personaType": "Young Accumulator", "income": 125000, "fixedCosts": 32000, "varCosts": 26000, "surplus": 67000, "liquidity": 35000, "securities": 90000, "pension": 28000, "realEstate": 0, "businessValue": 0, "debts": 0, "netWorth": 153000, "horizon": 30, "riskProfile": "Moderat", "knowledge": "Mittel", "mainGoal": "Kapitalaufbau / Eigenheim", "event": "Kein Ereignis", "advisoryStyle": "Wachstum", "notes": "Hohe Cashquote, diszipliniert", "assets": [{"label": "Cash / Liquidität", "amount": 35000, "currency": "CHF", "category": "Liquidität", "notes": "Kurzfristige Reserve"}, {"label": "Börsenportfolio", "amount": 90000, "currency": "CHF", "category": "Wertschriften", "notes": "Heute frei investierbar"}, {"label": "Vorsorge (PK/3a/FZ)", "amount": 28000, "currency": "CHF", "category": "Vorsorge", "notes": "Gebunden bzw. teilgebunden"}], "liabilities": [], "cashflows": [{"type": "Income", "label": "Berufseinkommen", "amount": 125000, "currency": "CHF", "frequency": "jährlich", "nature": "wiederkehrend"}, {"type": "Expense", "label": "Fixkosten", "amount": 32000, "currency": "CHF", "frequency": "jährlich", "nature": "wiederkehrend"}, {"type": "Expense", "label": "Variable Ausgaben", "amount": 26000, "currency": "CHF", "frequency": "jährlich", "nature": "wiederkehrend"}, {"type": "Surplus", "label": "Verfügbarer Überschuss", "amount": 67000, "currency": "CHF", "frequency": "jährlich", "nature": "abgeleitet"}], "goals": [{"label": "Eigenheim / Eigenkapital", "target": 250000, "currency": "CHF", "horizon": 8, "priority": "hoch", "type": "einmalig"}, {"label": "Optionale Lifestyle-/Freiheitsziele", "target": 100000, "currency": "CHF", "horizon": 12, "priority": "mittel", "type": "einmalig"}], "preferences": {"riskProfile": "Moderat", "knowledge": "Mittel", "homeBias": "CH-Home-Bias", "esg": "ESG neutral", "themes": "Nur begrenzt", "event": "Kein Ereignis"}}, {"id": "HH-002", "name": "Sarah Keller", "household": "Single", "age": 38, "profession": "Juristin", "region": "BS", "currency": "CHF", "personaType": "Single High Earner", "income": 165000, "fixedCosts": 42000, "varCosts": 36000, "surplus": 87000, "liquidity": 80000, "securities": 250000, "pension": 70000, "realEstate": 0, "businessValue": 0, "debts": 0, "netWorth": 400000, "horizon": 25, "riskProfile": "Moderat", "knowledge": "Tief-Mittel", "mainGoal": "Vermögensaufbau", "event": "Kein Ereignis", "advisoryStyle": "Wachstum", "notes": "Wenig Erfahrung, hohe Sparrate", "assets": [{"label": "Cash / Liquidität", "amount": 80000, "currency": "CHF", "category": "Liquidität", "notes": "Kurzfristige Reserve"}, {"label": "Börsenportfolio", "amount": 250000, "currency": "CHF", "category": "Wertschriften", "notes": "Heute frei investierbar"}, {"label": "Vorsorge (PK/3a/FZ)", "amount": 70000, "currency": "CHF", "category": "Vorsorge", "notes": "Gebunden bzw. teilgebunden"}], "liabilities": [], "cashflows": [{"type": "Income", "label": "Berufseinkommen", "amount": 165000, "currency": "CHF", "frequency": "jährlich", "nature": "wiederkehrend"}, {"type": "Expense", "label": "Fixkosten", "amount": 42000, "currency": "CHF", "frequency": "jährlich", "nature": "wiederkehrend"}, {"type": "Expense", "label": "Variable Ausgaben", "amount": 36000, "currency": "CHF", "frequency": "jährlich", "nature": "wiederkehrend"}, {"type": "Surplus", "label": "Verfügbarer Überschuss", "amount": 87000, "currency": "CHF", "frequency": "jährlich", "nature": "abgeleitet"}], "goals": [{"label": "Langfristiges Vermögensziel", "target": 1500000, "currency": "CHF", "horizon": 25, "priority": "hoch", "type": "Bestand"}, {"label": "Optionale Lifestyle-/Freiheitsziele", "target": 100000, "currency": "CHF", "horizon": 12, "priority": "mittel", "type": "einmalig"}], "preferences": {"riskProfile": "Moderat", "knowledge": "Tief-Mittel", "homeBias": "CH-Home-Bias", "esg": "ESG neutral", "themes": "Nur begrenzt", "event": "Kein Ereignis"}}, {"id": "HH-003", "name": "Daniel & Laura Baumann", "household": "Family", "age": 41, "profession": "Arzt / Lehrerin", "region": "AG", "currency": "CHF", "personaType": "Family with Mortgage", "income": 210000, "fixedCosts": 72000, "varCosts": 48000, "surplus": 90000, "liquidity": 80000, "securities": 320000, "pension": 450000, "realEstate": 1200000, "businessValue": 0, "debts": 780000, "netWorth": 1270000, "horizon": 20, "riskProfile": "Moderat", "knowledge": "Mittel", "mainGoal": "Ausbildung Kinder", "event": "Kinder mit 8 und 10", "advisoryStyle": "Sicherheit + Wachstum", "notes": "Immobilienlastig", "assets": [{"label": "Cash / Liquidität", "amount": 80000, "currency": "CHF", "category": "Liquidität", "notes": "Kurzfristige Reserve"}, {"label": "Börsenportfolio", "amount": 320000, "currency": "CHF", "category": "Wertschriften", "notes": "Heute frei investierbar"}, {"label": "Vorsorge (PK/3a/FZ)", "amount": 450000, "currency": "CHF", "category": "Vorsorge", "notes": "Gebunden bzw. teilgebunden"}, {"label": "Immobilien", "amount": 1200000, "currency": "CHF", "category": "Immobilien", "notes": "Selbstgenutzt und/oder Anlageobjekt"}], "liabilities": [{"label": "Hypothek/Kredite", "amount": 780000, "currency": "CHF", "category": "Finanzierung"}], "cashflows": [{"type": "Income", "label": "Berufseinkommen", "amount": 210000, "currency": "CHF", "frequency": "jährlich", "nature": "wiederkehrend"}, {"type": "Expense", "label": "Fixkosten", "amount": 72000, "currency": "CHF", "frequency": "jährlich", "nature": "wiederkehrend"}, {"type": "Expense", "label": "Variable Ausgaben", "amount": 48000, "currency": "CHF", "frequency": "jährlich", "nature": "wiederkehrend"}, {"type": "Surplus", "label": "Verfügbarer Überschuss", "amount": 90000, "currency": "CHF", "frequency": "jährlich", "nature": "abgeleitet"}], "goals": [{"label": "Langfristiges Vermögensziel", "target": 2290000, "currency": "CHF", "horizon": 20, "priority": "hoch", "type": "Bestand"}, {"label": "Bildung / Familie / Flexibilitätsreserve", "target": 150000, "currency": "CHF", "horizon": 15, "priority": "mittel", "type": "einmalig"}], "preferences": {"riskProfile": "Moderat", "knowledge": "Mittel", "homeBias": "CH-Home-Bias", "esg": "ESG neutral", "themes": "Nur begrenzt", "event": "Kinder mit 8 und 10"}}];
let currentPersona = null;
var currentCashflows = [];
var currentCashflowSummary = null;
var currentWealthSummary = null;
var currentCashflowProjection = null;
var currentGoals = [];
// DECUM-READINESS-001 (Code-Review-Nachtrag): currentGoals ist immer ein Array,
// nie null/undefined -- "noch nicht geladen" und "wirklich leer" sind daher am
// Wert allein nicht unterscheidbar. Dieses Flag macht den Ladezustand explizit,
// damit _reviewHasDecumulationRelevantGoal() bei einem Render VOR dem ersten
// erfolgreichen refreshGoalsUI() nicht faelschlich "nicht anwendbar" annimmt.
var _currentGoalsLoadedOnce = false;
var currentPortfolioPositions = [];
var portfolioExpandedRows = {};
var portfolioTechnicalExpandedRows = {};
var currentCashflowEditId = null;
var currentGoalEditId = null;

function fmtCHF(n,ccy){if(n===null||n===undefined)return '–';var c=_ccyArg(arguments,1);return c?c+' '+AresRounding.formatDecimal(n,0,{typography:'screen'}):'—';}

  function loadPersona(pid){
    const p=PERSONAS.find(x=>x.id===pid);
    if(!p)return;
    currentPersona=p;if(window.aresResetMandateView)aresResetMandateView();
    currentClientId=null;
    currentMandateId=p.mandate_id||null;
    currentMandateData=(p.mandate_id||p.mandate_type)?{id:p.mandate_id||null, mandate_type:p.mandate_type||null}:null;
    currentGoals=[];
    _currentGoalsLoadedOnce=false;
    currentCashflows=[];
    riskHorizonTouched=false;
    strategyState={allocation:null,recommendation:null,activeMandateId:currentMandateId,lastGeneratedAt:0,loading:false,dirty:true,risk:null,buildingBlocks:[],marketRuntime:null};
    if(typeof syncStrategyStaleView==='function')syncStrategyStaleView();
    renderEngineRuntimePanels(null);
    renderPortfolioSections([]);
    currentWealthPositions=[];
    updateMortgageLinkedPropertyOptions('');
    syncAllocationPendingViews();
    document.querySelectorAll('.client').forEach(el=>el.classList.toggle('active',el.dataset.pid===pid));
  const phS=document.querySelector('#page-sd .ph-s');
  if(phS){
    phS.textContent=[p.name,p.personaType,p.region]
      .filter(function(v){return v!=null&&String(v).trim();})
      .map(function(v){return String(v).trim();})
      .join(' \u00b7 ');
  }
  renderHouseholdGridFromCurrentPersona();

  const isAdvisoryAsset=function(asset){
    var cat=decodeMojibakeText(String(asset&&asset.category||'')).toLowerCase();
    return cat.indexOf('wertschriften')>=0||cat.indexOf('liquid')>=0;
  };
  const ber=(p.assets||[]).filter(isAdvisoryAsset);
  const otherAssets=(p.assets||[]).filter(function(asset){return !isAdvisoryAsset(asset);});
  const tBer=ber.reduce(function(sum,a){return sum+Number(a&&a.amount||0);},0);
  const otherGross=otherAssets.reduce(function(sum,a){return sum+Number(a&&a.amount||0);},0);
  const liabilityTotal=(p.liabilities||[]).reduce(function(sum,l){return sum+Number(l&&l.amount||0);},0);
  const av=document.getElementById('asset-view');
  if(av){
    const wealthRowHtml=function(label,detail,amountText,tagClass,tagLabel,amountClass){
      return '<div class="wr"><div class="wn"><div class="wna">'+escapeHtml(label||'Position')+'</div>'
        + '<div class="wnd">'+escapeHtml(detail||'')+'</div></div>'
        + '<div class="wa '+escapeHtml(amountClass||'')+'">'+escapeHtml(amountText||'')+'</div>'
        + '<div class="wt"><span class="tag '+escapeHtml(tagClass||'tn')+'">'+escapeHtml(tagLabel||'')+'</span></div></div>';
    };
    av.innerHTML=
      '<div class="cf-sec">Beratungsverm\u00f6gen</div>'
      + ber.map(function(a){return wealthRowHtml(a.label,a.notes||a.category,fmtCHF(a.amount,p.currency),'tb','Beratung','');}).join('')
      + '<div class="cft"><span>Total Beratungsverm\u00f6gen</span><span class="ci">'+escapeHtml(fmtCHF(tBer,p.currency))+'</span></div>'
      + '<div class="cf-sec">Anderes Verm\u00f6gen</div>'
      + otherAssets.map(function(a){return wealthRowHtml(a.label,a.category,fmtCHF(a.amount,p.currency),'tn','Andere','');}).join('')
      + (p.liabilities||[]).map(function(l){return wealthRowHtml(l.label,l.category,'\u2212 '+fmtCHF(l.amount,p.currency),'tr2','Verbindl.','co');}).join('')
      + '<div class="cft"><span>Reinverm\u00f6gen Total</span><span>'+escapeHtml(fmtCHF(p.netWorth,p.currency))+'</span></div>';
  }
  bindClickHandlers(av,'.wr[data-posid] .btn-ico.e',function(btn){
    var row=btn.closest('.wr[data-posid]');
    if(row)openWealthPositionEditor(row.getAttribute('data-posid')||'');
  });
  bindClickHandlers(av,'.wr[data-posid] .btn-ico.d',function(btn){
    var row=btn.closest('.wr[data-posid]');
    if(row)deleteWealthPositionById(row.getAttribute('data-posid')||'');
  });
  prependWealthSplitSummary({
    netChf:p.netWorth||0,
    grossChf:tBer+otherGross,
    advisoryChf:tBer,
    otherGrossChf:otherGross,
    liabilitiesChf:liabilityTotal,
    advisoryCount:ber.length,
    otherCount:otherAssets.length,
    liabilityCount:(p.liabilities||[]).length,
    currency:p.currency
  });
  const kpis=document.querySelectorAll('.kpir .kpi');
  if(kpis.length>=5){
    kpis[0].querySelector('.kv').innerHTML='<span style="font-family:var(--f-d)">'+escapeHtml(fmtCHF(p.netWorth,p.currency))+'</span>';
    kpis[0].querySelector('.ks').textContent='Reinverm\u00f6gen gesamt';
    kpis[1].querySelector('.kv').innerHTML='<span style="font-family:var(--f-d)">'+escapeHtml(fmtCHF((p.securities||0)+(p.liquidity||0),p.currency))+'</span>';
    kpis[1].querySelector('.ks').textContent='Beratungsverm\u00f6gen';
    kpis[2].querySelector('.ks').textContent=p.mainGoal||'\u2013';
    kpis[3].querySelector('.kv').innerHTML='<span style="font-family:var(--f-d)">+'+escapeHtml(fmtCHF(p.surplus,p.currency))+'</span>';
    kpis[4].querySelector('.ks').textContent='Horizont '+p.horizon+' J.';
  }
  const zf=document.getElementById('zufluss-rows');
  if(zf){
    const inc=(p.cashflows||[]).filter(function(c){return c.type==='Income';});
    const totalIn=inc.reduce(function(sum,c){return sum+Number(c&&c.amount||0);},0);
    zf.innerHTML='<div class="cf-sec">Laufende Zufl\u00fcsse</div>'
      + inc.map(function(c){
        return '<div class="cf-row"><div class="cfi" style="background:var(--pos-lt)">IN</div>'
          + '<div class="cfn"><div class="cfna">'+escapeHtml(c.label||'Cashflow')+'</div>'
          + '<div class="cfnd">'+escapeHtml(c.frequency||'')+'</div></div>'
          + '<div class="cfa ci">+'+escapeHtml(fmtCHF(c.amount,p.currency))+'</div>'
          + '<div><button class="btn-ico e" x-click="om(\'m-acf\')">\u270e</button><button class="btn-ico" x-click="dcf(this)">\u2715</button></div></div>';
      }).join('')
      + '<div class="cft"><span>Total Zufl\u00fcsse p.a.</span><span class="ci">+'+escapeHtml(fmtCHF(totalIn,p.currency))+'</span></div>';
  }
  const af=document.getElementById('abfluss-rows');
  if(af){
    const exp=(p.cashflows||[]).filter(function(c){return c.type==='Expense';});
    af.innerHTML='<div class="cf-sec">Laufende Ausgaben</div>'
      + exp.map(function(c){
        return '<div class="cf-row"><div class="cfi" style="background:var(--neg-lt)">OUT</div>'
          + '<div class="cfn"><div class="cfna">'+escapeHtml(c.label||'Cashflow')+'</div>'
          + '<div class="cfnd">'+escapeHtml(c.frequency||'')+' \u00b7 '+escapeHtml(c.nature||'')+'</div></div>'
          + '<div class="cfa co">\u2212'+escapeHtml(fmtCHF(c.amount,p.currency))+'</div>'
          + '<div><button class="btn-ico e" x-click="om(\'m-acf\')">\u270e</button><button class="btn-ico" x-click="dcf(this)">\u2715</button></div></div>';
      }).join('')
      + '<div class="cft"><span>Laufender Netto-Cashflow p.a.</span><span class="'+(Number(p.surplus||0)>=0?'ci':'co')+'">'+(Number(p.surplus||0)>=0?'+':'\u2212')+escapeHtml(fmtCHF(Math.abs(Number(p.surplus||0)),p.currency))+'</span></div>';
  }
  const zl=document.getElementById('zl');
  if(zl){
    const pc={'hoch':'p1','mittel':'p2','tief':'p3','niedrig':'p3'};
    zl.innerHTML=(p.goals||[]).map(function(g,i){
      const pct=Math.min(90,Math.round((p.netWorth/Math.max(1,g.target||1))*35+15));
      const gcl='fa',tcl='tn',lbl='nicht bewertbar';
      return '<div class="goal" draggable="true"><div class="pd '+(pc[g.priority]||'p2')+'">'+(i+1)+'</div>'
        + '<div class="gi"><div class="gn">'+escapeHtml(g.label||'Ziel')+'</div>'
        + '<div class="gd">'+escapeHtml(fmtCHF(g.target,p.currency))+' \u00b7 '+escapeHtml(String(g.horizon||''))+' J. \u00b7 '+escapeHtml(g.type||'')+'</div></div>'
        + '<span class="tag '+tcl+'" title="Zielerreichungs-Score (deterministischer Punkt-Schätzer, nicht MC-Wahrscheinlichkeit)">'+lbl+'</span><div class="gbw"><div class="gp" title="Zielerreichungs-Score in %">'+pct+' %</div>'
        + '<div class="gb"><div class="gf '+gcl+'" style="width:'+pct+'%"></div></div></div>'
        + '<div><button class="btn-ico e" x-click="om(\'m-nz\')">\u270e</button><button class="btn-ico" x-click="dg(this)">\u2715</button></div></div>';
    }).join('');
    setupDrag();
  }
  currentGoals=(p.goals||[]).map(function(g,i){
    var isWealthGoal=String(g.type||'').toLowerCase()==='bestand';
    return {
      id:'demo-goal-'+pid+'-'+i,
      label:g.label,
      goal_type:isWealthGoal?'Verm\u00f6gensziel':'Einmalige_Ausgabe',
      target_amount_rappen:isWealthGoal?null:Math.round(Number(g.target||0)*100),
      target_wealth_rappen:isWealthGoal?Math.round(Number(g.target||0)*100):null,
      horizon_years:g.horizon||null,
      rank:i+1,
      hardness:g.priority==='hoch'?'Hart':(g.priority==='mittel'?'Prim\u00e4r':'Opportunistisch')
    };
  });
  currentCashflowSummary={
    summary_year:(new Date()).getFullYear(),
    total_income_rappen:Math.round((p.cashflows||[]).filter(function(c){return c.type==='Income';}).reduce(function(sum,c){return sum+Number(c.amount||0);},0)*100),
    total_expense_rappen:Math.round((p.cashflows||[]).filter(function(c){return c.type==='Expense';}).reduce(function(sum,c){return sum+Number(c.amount||0);},0)*100),
    surplus_rappen:Math.round(Number(p.surplus||0)*100)
  };
  renderGoalList(currentGoals,true);
  if(charts.ist||charts.aaCurrent){
    const base=(p.securities||0)+(p.liquidity||0);
    const ann=p.surplus||0;
    const baselineRate=p.riskProfile==='Wachstum'?0.041:p.riskProfile==='Konservativ'?0.018:0.032;
    const labels=Array.from({length:11},function(_,idx){return String((new Date()).getFullYear()+idx);});
    const baselineProjection=buildBaselineProjectionFromInputs(
      Math.round(base*100),
      Array.from({length:10},function(){return Math.round(ann*100);}),
      Math.round(baselineRate*10000),
      labels
    );
    const currentSeries=baselineProjection.seriesK;
    if(charts.ist&&charts.ist.data&&charts.ist.data.datasets[0]){
      charts.ist.data.labels=labels;
      charts.ist.data.datasets[0].data=currentSeries;
      charts.ist.data.datasets[0].aresCurrency=p.currency;  // G7 N4: Persona-Demo
      charts.ist.data.datasets[0].stepped=false;
      syncIstProjectionAxisScale();
      chartUpdateSettled(charts.ist);
    }
    if(charts.aaCurrent&&charts.aaCurrent.data&&charts.aaCurrent.data.datasets[0]){
      charts.aaCurrent.data.labels=labels;
      charts.aaCurrent.data.datasets[0].data=currentSeries;
      charts.aaCurrent.data.datasets[0].aresCurrency=p.currency;
      charts.aaCurrent.update('none');
    }
    // H9: Demo-Persona hat keine Strategie -> keine erfundene verbesserte Situation.
    renderCurrentWealthOnlyProjectionSummary({labels:labels,currency:p.currency,projectedRappen:baselineProjection.projectedRappen,expectedReturnBps:Math.round(baselineRate*10000)});  // G7 N4: Waehrung der Quelle
  }
  const rpM={'Konservativ':['Income – Kapitalerhalt','Kapitalerhalt, min. Risiko. Max. Aktienquote 25 %.'],'Moderat':['Balanced – Ausgewogen','Ausgewogen. Max. Aktienquote 40 %.'],'Wachstum':['Growth – Wachstum','Wachstumsorientiert. Max. Aktienquote 60 %.']};
  const rpR=rpM[p.riskProfile]||rpM['Moderat'];
  const rp_p=document.querySelector('.resbox .res-p');
  const rp_d=document.querySelector('.resbox .res-d');
  if(rp_p)rp_p.textContent=rpR[0];
  if(rp_d)rp_d.textContent=rpR[1];
  syncAllocationPreferences();
  applyGoalDerivedRiskHorizon(false);
  calcRiskScore();
  renderDemoReviewUI();
  normalizeVisibleMojibake(document.getElementById('app')||document.body);
  document.title='Ares \u00b7 '+p.name;
}

async function fetchPrice(ticker){
  // Direkte Preisabfragen wurden durch den Backend-Preisdienst ersetzt.
  // Preise werden serverseitig über POST /admin/prices/refresh aktualisiert.
  // loadLivePrices() ruft diese Funktion — beide sind aktuell inaktiv.
  return null;
}

async function loadLivePrices(){
  // Live-Preisabfragen sind im Frontend deaktiviert (fetchPrice() gibt null zurück).
  // Wird nicht aufgerufen — Backend-Aggregator (Multi-Source-Pipeline) übernimmt Preise.
}

function currentActivePageKey(){
  var active=document.querySelector('.page.active');
  return active&&active.id?String(active.id).replace(/^page-/,''):'sd';
}
function reportClientLabel(){
  var p=currentPersona||{};
  return p.name||[p.first_name||'',p.last_name||''].join(' ').trim()||'Mandant';
}
function normalizeReportPages(rawPages){
  var seen={};
  return (rawPages||[]).map(function(item){return String(item||'').trim();}).filter(function(key){
    return pages.hasOwnProperty(key)&&!seen[key]&&(seen[key]=true);
  });
}
function reportPagesForDocumentType(documentType){
  var raw=String(documentType||'').toLowerCase();
  if(raw.indexOf('vertrag')>=0)return ['rp','al','rv'];
  if(raw.indexOf('strategie')>=0)return ['rp','ub','al'];
  if(raw.indexOf('rezept')>=0)return ['al','po','rv'];
  if(raw.indexOf('protokoll')>=0)return ['rv'];
  if(raw.indexOf('risikoprofil')>=0)return ['rp'];
  return ['rv'];
}
function printDocumentTypeReport(documentType){
  printReport({pages:reportPagesForDocumentType(documentType)});
}
function collectReportPagesFromModal(){
  var checks=document.querySelectorAll('#m-rep input[type=checkbox]');
  if(!checks.length)return [currentActivePageKey()];
  var mapping=[
    ['sd'],
    ['rp'],
    ['ub'],
    ['ub','al'],
    ['po']
  ];
  var selected=[];
  Array.prototype.forEach.call(checks,function(check,idx){
    if(check&&check.checked&&mapping[idx])selected=selected.concat(mapping[idx]);
  });
  return normalizeReportPages(selected.length?selected:[currentActivePageKey()]);
}
function serializePrintablePage(pageKey){
  var page=document.getElementById('page-'+pageKey);
  if(!page)return '';
  var clone=page.cloneNode(true);
  clone.classList.remove('active');
  Array.prototype.forEach.call(clone.querySelectorAll('button,.cnav,.overlay,.mx,.topbar,.sb,.tsteps'),function(node){ node.remove(); });
  Array.prototype.forEach.call(clone.querySelectorAll('[x-click]'),function(node){ node.removeAttribute('x-click'); });
  Array.prototype.forEach.call(clone.querySelectorAll('canvas'),function(canvas){
    try{
      var img=document.createElement('img');
      img.src=canvas.toDataURL('image/png');
      img.style.maxWidth='100%';
      img.style.height='auto';
      canvas.parentNode.replaceChild(img,canvas);
    }catch(e){
      var ph=document.createElement('div');
      ph.style.cssText='border:1px dashed var(--b2);padding:12px;border-radius:var(--r);font-size:12px;color:var(--n5)';
      ph.textContent='Diagramm wird in der Print-Ansicht nicht direkt gerendert.';
      canvas.parentNode.replaceChild(ph,canvas);
    }
  });
  return clone.innerHTML;
}
function openPrintableReportWindow(pageKeys,title){
  var sections=normalizeReportPages(pageKeys).map(function(pageKey){
    var html=serializePrintablePage(pageKey);
    if(!html)return '';
    return '<section class="print-section">'+html+'</section>';
  }).filter(Boolean);
  if(!sections.length){
    window.print();
    return;
  }
  var styles=Array.prototype.map.call(document.querySelectorAll('style'),function(node){ return node.outerHTML; }).join('\n');
  var win=window.open('','_blank','noopener,noreferrer,width=1180,height=900');
  if(!win){
    window.print();
    return;
  }
  win.document.open();
  win.document.write('<!doctype html><html><head><meta charset=\"utf-8\"><title>'+escapeHtml(title)+'</title>'+styles+'<style>body{background:#fff;margin:0;padding:28px;font-family:var(--f-s,Arial,sans-serif);color:#111} .page{display:block!important;margin:0 auto 24px!important;max-width:1100px!important;box-shadow:none!important;background:#fff!important;border:none!important} .print-section{page-break-after:always} .print-section:last-child{page-break-after:auto} button,.cnav,.overlay,.mx,.topbar,.sb,.tsteps{display:none!important} .ph-r{display:none!important} .page *{box-shadow:none!important} @page{size:A4;margin:12mm}</style></head><body>'+sections.join('')+'</body></html>');
  win.document.close();
  setTimeout(function(){ try{ win.focus(); win.print(); }catch(e){} },350);
}
function printReport(options){
  var cfg=options||{};
  var pageKeys=normalizeReportPages(cfg.pages||((cfg.source==='modal'||(document.getElementById('m-rep')&&document.getElementById('m-rep').classList.contains('open')))?collectReportPagesFromModal():[currentActivePageKey()]));
  var title='Ares Report - '+reportClientLabel()+' - '+new Date().toLocaleDateString('de-CH');
  openPrintableReportWindow(pageKeys,title);
}
function printPortfolioPlan(){
  var mid=typeof getActiveMandateId==='function'?getActiveMandateId():null;
  if(mid && !(typeof isDemoMandateId==='function' && isDemoMandateId(mid)) && typeof downloadServerPdf==='function'){
    downloadServerPdf('portfolio');
    return;
  }
  printReport({pages:['po']});
}
function printContractOrStrategy(){
  printAnlagestrategie();
}
function printAdvisoryProtocol(){
  var mid=typeof getActiveMandateId==='function'?getActiveMandateId():null;
  if(mid && !(typeof isDemoMandateId==='function' && isDemoMandateId(mid)) && typeof downloadServerPdf==='function'){
    downloadServerPdf('protokoll');
    return;
  }
  printReport({pages:['rv']});
}
function printSummaryPage(){
  printAdvisoryProtocol();
}

function buildAnlagestrategieDocHtml(allocation,risk,persona,mandateData,recommendation){
  // FINMA-konforme Version (Eignungspruefung Seite 1 Kenntnisse-Tabelle inkludiert).
  // Die fruehere, nie aufgerufene V2-Draft-Variante wurde entfernt
  // (GOAL-STATUS-BY-SUCCESS-001): sie verlor die Eignungspruefung-Compliance.
  var today=new Date().toLocaleDateString('de-CH',{year:'numeric',month:'long',day:'numeric'});
  var reportSubject='Kundendossier';
  var advisoryChf=allocation?Number(allocation.advisory_wealth_rappen||0)/100:0;
  var buckets=allocation&&Array.isArray(allocation.buckets)?allocation.buckets:[];
  var scoredGoals=allocation&&Array.isArray(allocation.goal_analysis)?allocation.goal_analysis:[];
  var riskScore=risk?Math.round(Number(risk.final_score_x10||0)/10):null;
  var riskProfile=risk?(risk.final_profile||'Nicht definiert'):'Nicht definiert';
  var horizonYears=risk&&risk.investment_horizon_years?risk.investment_horizon_years:null;
  var sim=allocation?simulationPayload(allocation):null;
  var expectedReturnBps=Number(allocation&&allocation.expected_return_bps||0);
  var expectedVolBps=Number(allocation&&allocation.expected_volatility_bps||0);
  var mandateLabel=mandateData&&mandateData.mandate_number?('Mandat '+mandateData.mandate_number):(mandateData&&mandateData.mandate_type?mandateData.mandate_type:'Anlageberatung');
  var portfolioPositions=recommendation&&Array.isArray(recommendation.positions)
    ? recommendation.positions
    : (Array.isArray(currentPortfolioPositions)?currentPortfolioPositions:[]);
  // Bucket color
  function bucketColor(ac){ return assetClassPrintColor(ac); }
  // Section 1: Header
  var headerHtml='<div style="background:#0f172a;padding:28px 36px 22px;margin:-36px -36px 0">'
    +'<div style="display:flex;justify-content:space-between;align-items:flex-start">'
    +'<div><div style="font-size:12px;font-weight:600;letter-spacing:0.15em;text-transform:uppercase;color:rgba(255,255,255,0.45);margin-bottom:4px">Ares</div>'
    +'<div style="font-size:22px;font-weight:700;color:#fff;letter-spacing:-0.02em">Anlagestrategie</div>'
    +'<div style="font-size:12px;color:rgba(255,255,255,0.55);margin-top:4px">Vertraulich · Erstellt am '+escapeHtml(today)+'</div></div>'
    +'<div style="text-align:right"><div style="font-size:12px;color:rgba(255,255,255,0.7);font-weight:500">'+escapeHtml(reportSubject)+'</div>'
    +'<div style="font-size:12px;color:rgba(255,255,255,0.4);margin-top:3px">'+escapeHtml(mandateLabel)+'</div>'
    +(advisoryChf?'<div style="font-size:12px;color:rgba(255,255,255,0.55);margin-top:6px">Beratungsvermögen<br><span style="font-size:15px;font-weight:700;color:#fff">'+formatRappen(allocation.advisory_wealth_rappen)+'</span></div>':'')
    +'</div></div></div>';
  // Section 1b: Kenntnisse & Erfahrungen (Eignungspruefung Seite 1)
  var keHtml='';
  if(risk&&(risk.knowledge_services_json||risk.knowledge_instruments_json)){
    function _buildKeTable(title,jsonStr){
      var data={}; try{data=JSON.parse(jsonStr||'{}');}catch(e){}
      var keys=Object.keys(data);
      if(!keys.length) return '';
      var rows=keys.map(function(row){
        return '<tr>'
          +'<td style="padding:5px 10px;font-size:12px;color:#334155;border-bottom:1px solid #f1f5f9">'+escapeHtml(row)+'</td>'
          +'<td style="padding:5px 10px;text-align:center;border-bottom:1px solid #f1f5f9;border-left:1px solid #e2e8f0;font-size:12px">'+(data[row]&&data[row].known?'☑':'☐')+'</td>'
          +'<td style="padding:5px 10px;text-align:center;border-bottom:1px solid #f1f5f9;border-left:1px solid #e2e8f0;font-size:12px">'+(data[row]&&data[row].informed?'☑':'☐')+'</td>'
          +'</tr>';
      }).join('');
      return '<div style="margin-bottom:10px">'
        +'<table style="width:100%;border-collapse:collapse;border:1px solid #e2e8f0;border-radius:6px;overflow:hidden">'
        +'<thead><tr style="background:#f8fafc">'
        +'<th style="padding:6px 10px;text-align:left;font-size:12px;font-weight:600;letter-spacing:0.06em;text-transform:uppercase;color:#64748b">'+escapeHtml(title)+'</th>'
        +'<th style="padding:6px 10px;text-align:center;font-size:12px;font-weight:600;letter-spacing:0.06em;text-transform:uppercase;color:#64748b;border-left:1px solid #e2e8f0">Kenntnisse vorhanden</th>'
        +'<th style="padding:6px 10px;text-align:center;font-size:12px;font-weight:600;letter-spacing:0.06em;text-transform:uppercase;color:#64748b;border-left:1px solid #e2e8f0">Aufklärung erhalten</th>'
        +'</tr></thead>'
        +'<tbody>'+rows+'</tbody>'
        +'</table></div>';
    }
    keHtml='<div style="margin-bottom:24px">'
      +'<div style="font-size:12px;font-weight:700;letter-spacing:0.13em;text-transform:uppercase;color:#64748b;border-bottom:2px solid #e2e8f0;padding-bottom:6px;margin-bottom:12px">Kenntnisse &amp; Erfahrungen (Eignungsprüfung)</div>'
      +_buildKeTable('Finanzdienstleistungen',risk.knowledge_services_json||'{}')
      +_buildKeTable('Finanzinstrumente',risk.knowledge_instruments_json||'{}')
      +'</div>';
  }
  // Section 2: Risikoprofil
  var riskHtml='<div style="margin-top:28px;margin-bottom:22px">'
    +'<div style="font-size:12px;font-weight:700;letter-spacing:0.13em;text-transform:uppercase;color:#64748b;border-bottom:2px solid #e2e8f0;padding-bottom:6px;margin-bottom:14px">Risikoprofil</div>'
    +'<div style="display:grid;grid-template-columns:auto 1fr 1fr 1fr;gap:16px;align-items:start">'
    +'<div style="background:#0f172a;border-radius:8px;padding:14px 20px;text-align:center">'
    +(riskScore!==null?'<div style="font-family:Georgia,serif;font-size:32px;font-weight:400;color:#34d399">'+riskScore+'</div><div style="font-size:12px;color:rgba(255,255,255,0.45);letter-spacing:0.1em">VON 10</div>':'<div style="font-size:20px;color:#64748b">—</div>')
    +'</div>'
    +'<div><div style="font-size:12px;text-transform:uppercase;color:#94a3b8;margin-bottom:3px">Risikoprofil</div><div style="font-size:15px;font-weight:600;color:#0f172a">'+escapeHtml(riskProfile)+'</div></div>'
    +'<div><div style="font-size:12px;text-transform:uppercase;color:#94a3b8;margin-bottom:3px">Anlagehorizont</div><div style="font-size:15px;font-weight:600;color:#0f172a">'+(horizonYears?(horizonYears+' Jahre'):(sim&&sim.horizon_years?(sim.horizon_years+' Jahre'):'Langfristig'))+'</div></div>'
    +'<div><div style="font-size:12px;text-transform:uppercase;color:#94a3b8;margin-bottom:3px">Mandat</div><div style="font-size:13px;font-weight:500;color:#334155">'+escapeHtml(mandateLabel)+'</div></div>'
    +'</div></div>';
  // Section 3: Soll-Allokation
  var totalTargetBps=buckets.reduce(function(s,b){return s+Math.max(0,Number(b.target_weight_bps||0));},0)||10000;
  // G7: Anteile und Betraege wie Legende/PDF (bucketPctMap, presentationAmounts).
  var _pm=AresRounding.bucketPctMap(buckets,{typography:'screen'}),_pos=buckets.filter(function(b){return Number(b.target_weight_bps)>0;});
  var _rb=allocation?allocationReserveBreakdown(allocation):null,_pa=_rb&&AresRounding.presentationAmounts(_rb.advisoryRappen,_rb.strategyBaseRappen,_pos.map(function(b){return b.target_weight_bps;}),_pos.map(function(b){return b.asset_class;}),2);
  var allocTableRows=buckets.map(function(bucket){
    var pct=_pm[String(bucket.asset_class)]||fmtPct(0,1),_k=_pos.indexOf(bucket);
    var bandMin=fmtPct(Number(bucket.band_min_bps||0),1);
    var bandMax=fmtPct(Number(bucket.band_max_bps||0),1);
    var amtChf=_pa&&_k>=0?_pa.buckets[_k]:0;
    var color=bucketColor(bucket.asset_class);
    var barPct=(Number(bucket.target_weight_bps||0)/totalTargetBps*100).toFixed(1);
    return '<tr>'
      +'<td style="padding:8px 12px;font-size:12px;color:#334155;display:flex;align-items:center;gap:7px"><div style="width:10px;height:10px;border-radius:2px;background:'+color+';flex-shrink:0"></div>'+escapeHtml(assetDisplayName(bucket.asset_class))+'</td>'
      +'<td style="padding:8px 12px;font-size:12px;font-weight:600;color:#0f172a;text-align:right">'+pct+'</td>'
      +'<td style="padding:8px 12px;"><div style="height:8px;background:#e2e8f0;border-radius:4px;width:100%"><div style="height:100%;width:'+barPct+'%;background:'+color+';border-radius:4px"></div></div></td>'
      +'<td style="padding:8px 12px;font-size:12px;color:#64748b;text-align:center">'+bandMin+' – '+bandMax+'</td>'
      +(amtChf?'<td style="padding:8px 12px;font-size:12px;color:#334155;text-align:right">'+formatRappen(amtChf*100)+'</td>':'<td style="padding:8px 12px;font-size:12px;color:#94a3b8;text-align:right">—</td>')
      +'</tr>';
  }).join('');
  var totalAmtChf=advisoryChf;
  var allocHtml=buckets.length?'<div style="margin-bottom:22px">'
    +'<div style="font-size:12px;font-weight:700;letter-spacing:0.13em;text-transform:uppercase;color:#64748b;border-bottom:2px solid #e2e8f0;padding-bottom:6px;margin-bottom:14px">Soll-Allokation & Toleranzbänder</div>'
    +'<table style="width:100%;border-collapse:collapse">'
    +'<thead><tr style="border-bottom:1px solid #e2e8f0">'
    +'<th style="padding:6px 12px;font-size:12px;font-weight:600;letter-spacing:0.08em;text-transform:uppercase;color:#94a3b8;text-align:left">Anlageklasse</th>'
    +'<th style="padding:6px 12px;font-size:12px;font-weight:600;letter-spacing:0.08em;text-transform:uppercase;color:#94a3b8;text-align:right">Soll</th>'
    +'<th style="padding:6px 12px;font-size:12px;font-weight:600;letter-spacing:0.08em;text-transform:uppercase;color:#94a3b8">Visualisierung</th>'
    +'<th style="padding:6px 12px;font-size:12px;font-weight:600;letter-spacing:0.08em;text-transform:uppercase;color:#94a3b8;text-align:center">Band Min–Max</th>'
    +'<th style="padding:6px 12px;font-size:12px;font-weight:600;letter-spacing:0.08em;text-transform:uppercase;color:#94a3b8;text-align:right">Betrag</th>'
    +'</tr></thead>'
    +'<tbody>'+allocTableRows+'</tbody>'
    +(totalAmtChf?'<tfoot><tr style="border-top:2px solid #e2e8f0"><td colspan="4" style="padding:8px 12px;font-size:12px;font-weight:600;color:#334155">Total Beratungsvermögen</td><td style="padding:8px 12px;font-size:12px;font-weight:700;color:#0f172a;text-align:right">'+formatRappen(_pa?_pa.advisory*100:totalAmtChf*100)+'</td></tr></tfoot>':'')
    +'</table></div>':'';
  // Section 4: Portfolio implementation
  function reportPositionAmountRappen(row){
    if(!row)return 0;
    var target=Number(row.target_amount_rappen||0);
    if(target>0)return Math.round(target);
    try{
      if(typeof portfolioMarketValueRappen==='function')return Math.round(portfolioMarketValueRappen(row)||0);
    }catch(e){}
    return Math.round(Number(row.market_value_rappen||row.current_market_value_rappen||0));
  }
  function reportPositionWeightBps(row,totalRappen){
    var bps=Number(row&&row.target_weight_bps||0);
    if(bps)return bps;
    var amount=reportPositionAmountRappen(row);
    return totalRappen>0?Math.round(amount/totalRappen*10000):0;
  }
  var portfolioHtml='';
  if(portfolioPositions.length){
    var totalPortfolioRappen=portfolioPositions.reduce(function(sum,row){return sum+reportPositionAmountRappen(row);},0);
    var weightedTerBps=totalPortfolioRappen>0
      ? portfolioPositions.reduce(function(sum,row){
          return sum+reportPositionAmountRappen(row)*Number(row&&row.ter_bps||0);
        },0)/totalPortfolioRappen
      : 0;
    var currencyMap={};
    portfolioPositions.forEach(function(row){
      var c=String(row&&row.currency||'').trim()||'—';  // G7 N4: Produktwaehrung unbekannt -> "—"
      currencyMap[c]=true;
    });
    var grouped={};
    portfolioPositions.forEach(function(row){
      var key=assetDisplayName(row&&row.asset_class||'Portfolio');
      if(!grouped[key])grouped[key]=[];
      grouped[key].push(row);
    });
    var groupHtml=Object.keys(grouped).map(function(groupName){
      var rows=grouped[groupName];
      var subtotal=rows.reduce(function(sum,row){return sum+reportPositionAmountRappen(row);},0);
      var rowHtml=rows.map(function(row){
        var amount=reportPositionAmountRappen(row);
        var weightBps=reportPositionWeightBps(row,totalPortfolioRappen);
        var product=row&&row.product_name?String(row.product_name):'Produkt';
        var isin=row&&row.isin?String(row.isin):'n/a';
        var sub=row&&(row.sub_asset_class||row.asset_class)?assetDisplayName(row.sub_asset_class||row.asset_class):'';
        var currency=String(row&&row.currency||'—');
        var ter=Number(row&&row.ter_bps||0);
        var provider=row&&(row.provider||row.issuer||row.reference_data_provider)?String(row.provider||row.issuer||row.reference_data_provider):'';
        return '<tr style="border-bottom:1px solid #f1f5f9">'
          +'<td style="padding:7px 10px;font-size:12px;color:#334155"><div style="font-weight:600;color:#0f172a;margin-bottom:2px">'+escapeHtml(product)+'</div><div style="font-size:12px;color:#94a3b8;letter-spacing:0.04em">'+escapeHtml(isin)+(provider?' / '+escapeHtml(provider):'')+'</div></td>'
          +'<td style="padding:7px 10px;font-size:12px;color:#64748b">'+escapeHtml(sub)+'</td>'
          +'<td style="padding:7px 10px;font-size:12px;color:#334155;text-align:right">'+escapeHtml(formatBpsPercent(weightBps))+'</td>'
          +'<td style="padding:7px 10px;font-size:12px;color:#334155;text-align:right">'+escapeHtml(formatRappen(amount))+'</td>'
          +'<td style="padding:7px 10px;font-size:12px;color:#334155;text-align:center">'+escapeHtml(currency)+'</td>'
          +'<td style="padding:7px 10px;font-size:12px;color:#334155;text-align:right">'+fmtPct(ter,2)+'</td>'
          +'</tr>';
      }).join('');
      return '<div style="page-break-inside:avoid;margin-top:12px">'
        +'<div style="display:flex;justify-content:space-between;align-items:flex-end;border-bottom:1px solid #e2e8f0;padding-bottom:5px;margin-bottom:4px">'
        +'<div style="font-size:12px;font-weight:700;color:#0f172a">'+escapeHtml(groupName)+'</div>'
        +'<div style="font-size:12px;color:#64748b">'+escapeHtml(formatRappen(subtotal))+' / '+escapeHtml(formatBpsPercent(totalPortfolioRappen>0?Math.round(subtotal/totalPortfolioRappen*10000):0))+'</div>'
        +'</div>'
        +'<table style="width:100%;border-collapse:collapse">'
        +'<thead><tr>'
        +'<th style="padding:5px 10px;font-size:12px;font-weight:700;letter-spacing:0.08em;text-transform:uppercase;color:#94a3b8;text-align:left">Produkt</th>'
        +'<th style="padding:5px 10px;font-size:12px;font-weight:700;letter-spacing:0.08em;text-transform:uppercase;color:#94a3b8;text-align:left">Subklasse</th>'
        +'<th style="padding:5px 10px;font-size:12px;font-weight:700;letter-spacing:0.08em;text-transform:uppercase;color:#94a3b8;text-align:right">Soll</th>'
        +'<th style="padding:5px 10px;font-size:12px;font-weight:700;letter-spacing:0.08em;text-transform:uppercase;color:#94a3b8;text-align:right">Zielwert</th>'
        +'<th style="padding:5px 10px;font-size:12px;font-weight:700;letter-spacing:0.08em;text-transform:uppercase;color:#94a3b8;text-align:center">Währung</th>'
        +'<th style="padding:5px 10px;font-size:12px;font-weight:700;letter-spacing:0.08em;text-transform:uppercase;color:#94a3b8;text-align:right">TER</th>'
        +'</tr></thead><tbody>'+rowHtml+'</tbody></table></div>';
    }).join('');
    portfolioHtml='<div style="margin-bottom:24px;page-break-inside:avoid">'
      +'<div style="font-size:12px;font-weight:700;letter-spacing:0.13em;text-transform:uppercase;color:#64748b;border-bottom:2px solid #e2e8f0;padding-bottom:6px;margin-bottom:14px">Umsetzung in Produkte (ISIN)</div>'
      +'<div style="display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin-bottom:12px">'
      +'<div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;padding:11px 12px"><div style="font-size:12px;text-transform:uppercase;color:#94a3b8;margin-bottom:4px">Produkte</div><div style="font-size:18px;font-weight:700;color:#0f172a">'+String(portfolioPositions.length)+'</div></div>'
      +'<div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;padding:11px 12px"><div style="font-size:12px;text-transform:uppercase;color:#94a3b8;margin-bottom:4px">Zielvolumen</div><div style="font-size:16px;font-weight:700;color:#0f172a">'+escapeHtml(formatRappen(totalPortfolioRappen))+'</div></div>'
      +'<div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;padding:11px 12px"><div style="font-size:12px;text-transform:uppercase;color:#94a3b8;margin-bottom:4px">Gewichtete TER</div><div style="font-size:18px;font-weight:700;color:#0f172a">'+fmtPct(weightedTerBps,2)+'</div></div>'
      +'<div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;padding:11px 12px"><div style="font-size:12px;text-transform:uppercase;color:#94a3b8;margin-bottom:4px">Währungen</div><div style="font-size:16px;font-weight:700;color:#0f172a">'+escapeHtml(Object.keys(currencyMap).join(', ')||appCurrency())+'</div></div>'
      +'</div>'
      +'<div style="font-size:12px;color:#64748b;line-height:1.55;margin-bottom:8px">Das Portfolio ist die konkrete Umsetzung der Soll-Allokation in Produktbausteine. Detailbestände und spätere Live-Drift werden im Review nachgeführt.</div>'
      +groupHtml
      +'</div>';
  }else{
    portfolioHtml='<div style="margin-bottom:24px;page-break-inside:avoid">'
      +'<div style="font-size:12px;font-weight:700;letter-spacing:0.13em;text-transform:uppercase;color:#64748b;border-bottom:2px solid #e2e8f0;padding-bottom:6px;margin-bottom:14px">Umsetzung in Produkte (ISIN)</div>'
      +'<div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;padding:12px 14px;font-size:12px;color:#64748b;line-height:1.6">Noch kein Produktrezept im aktuellen App-Zustand geladen. Sobald das Portfolio generiert wurde, erscheint hier die Produktliste mit ISIN, Zielgewicht, Zielwert, Währung und TER.</div>'
      +'</div>';
  }
  // Section 4: MC Risk indicators
  var mcHtml='';
  if(expectedReturnBps||expectedVolBps){
    var retPct=fmtPct(expectedReturnBps,1);
    var volPct=fmtPct(expectedVolBps,1);
    var maxDDPct=sim&&sim.max_drawdown_bps!=null?fmtPct(sim.max_drawdown_bps||0,1):null;
    var varPct=sim&&sim.var_95_bps!=null?fmtPct(sim.var_95_bps||0,1):null;
    var cagrBps=sim?simulationCagrBps(sim.target_mix_series_rappen):null;
    mcHtml='<div style="margin-bottom:22px">'
      +'<div style="font-size:12px;font-weight:700;letter-spacing:0.13em;text-transform:uppercase;color:#64748b;border-bottom:2px solid #e2e8f0;padding-bottom:6px;margin-bottom:14px">Risikoindikatoren & Prognose (Monte Carlo)</div>'
      +'<div style="display:grid;grid-template-columns:repeat(4,1fr);gap:10px">'
      +'<div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;padding:12px 14px"><div style="font-size:12px;text-transform:uppercase;color:#94a3b8;margin-bottom:4px">Erwartete Rendite</div><div style="font-size:18px;font-weight:700;color:#0f172a">'+retPct+'</div><div style="font-size:12px;color:#64748b">p.a. (langfristig)</div></div>'
      +(cagrBps!==null?'<div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;padding:12px 14px"><div style="font-size:12px;text-transform:uppercase;color:#94a3b8;margin-bottom:4px">Median CAGR</div><div style="font-size:18px;font-weight:700;color:#0f172a">'+fmtPct(cagrBps,1)+'</div><div style="font-size:12px;color:#64748b">geometrisch</div></div>':'')
      +'<div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;padding:12px 14px"><div style="font-size:12px;text-transform:uppercase;color:#94a3b8;margin-bottom:4px">Volatilität</div><div style="font-size:18px;font-weight:700;color:#0f172a">'+volPct+'</div><div style="font-size:12px;color:#64748b">p.a. annualisiert</div></div>'
      +(maxDDPct?'<div style="background:#fef9f0;border:1px solid #fde68a;border-radius:8px;padding:12px 14px"><div style="font-size:12px;text-transform:uppercase;color:#94a3b8;margin-bottom:4px">Max. Drawdown</div><div style="font-size:18px;font-weight:700;color:#92400e">'+maxDDPct+'</div><div style="font-size:12px;color:#64748b">historisch</div></div>':'')
      +(varPct?'<div style="background:#fff5f5;border:1px solid #fecaca;border-radius:8px;padding:12px 14px"><div style="font-size:12px;text-transform:uppercase;color:#94a3b8;margin-bottom:4px">VaR 95%</div><div style="font-size:18px;font-weight:700;color:#991b1b">'+varPct+'</div><div style="font-size:12px;color:#64748b">1-Jahres-Risiko</div></div>':'')
      +'</div></div>';
  }
  // Section 5: Ziele
  var goalsHtml='';
  if(scoredGoals.length){
    var goalRows=scoredGoals.map(function(goal){
      // GOAL-STATUS-BY-SUCCESS-001: Erfolgs-Wkt. statt Mischwert, ohne Simulation '—'.
      var success=goalSuccessPct(goal);
      var color=goalStatusView(goal).tone;
      var barPct=success==null?0:Math.min(100,success);
      return '<tr style="border-bottom:1px solid #f1f5f9">'
        +'<td style="padding:8px 12px;font-size:12px;color:#64748b;font-weight:600">RANG '+escapeHtml(String(goal.rank||'—'))+'</td>'
        +'<td style="padding:8px 12px;font-size:12px;color:#334155;font-weight:500">'+escapeHtml(goal.label||'Ziel')+'</td>'
        +'<td style="padding:8px 14px"><div style="height:6px;background:#e2e8f0;border-radius:3px"><div style="height:100%;width:'+barPct+'%;background:'+color+';border-radius:3px"></div></div></td>'
        +'<td style="padding:8px 12px;font-size:12px;font-weight:700;color:'+color+';text-align:right">'+(success==null?'\u2014':fmtProbPct(success))+(goalSuccessIsEstimate(goal)?('<div style="font-size:12px;font-weight:400;color:#64748b">'+escapeHtml(GOAL_SUCCESS_ESTIMATE_HINT)+'</div>'):'')+'</td>'
        +'<td style="padding:8px 12px;font-size:12px;color:#64748b">'+escapeHtml(strategyGoalTargetText(goal))+'</td>'
        +'</tr>';
    }).join('');
    goalsHtml='<div style="margin-bottom:22px">'
      +'<div style="font-size:12px;font-weight:700;letter-spacing:0.13em;text-transform:uppercase;color:#64748b;border-bottom:2px solid #e2e8f0;padding-bottom:6px;margin-bottom:14px">Anlageziele & Zielerreichung</div>'
      +'<table style="width:100%;border-collapse:collapse">'
      +'<thead><tr style="border-bottom:1px solid #e2e8f0">'
      +'<th style="padding:6px 12px;font-size:12px;font-weight:600;letter-spacing:0.08em;text-transform:uppercase;color:#94a3b8;text-align:left">Rang</th>'
      +'<th style="padding:6px 12px;font-size:12px;font-weight:600;letter-spacing:0.08em;text-transform:uppercase;color:#94a3b8;text-align:left">Ziel</th>'
      +'<th style="padding:6px 12px;font-size:12px;font-weight:600;letter-spacing:0.08em;text-transform:uppercase;color:#94a3b8">Zielerreichung</th>'
      +'<th style="padding:6px 12px;font-size:12px;font-weight:600;letter-spacing:0.08em;text-transform:uppercase;color:#94a3b8;text-align:right">Erfolgs-Wkt.</th>'
      +'<th style="padding:6px 12px;font-size:12px;font-weight:600;letter-spacing:0.08em;text-transform:uppercase;color:#94a3b8">Zielgrösse</th>'
      +'</tr></thead>'
      +'<tbody>'+goalRows+'</tbody>'
      +'</table>'
      +'<div style="font-size:12px;color:#64748b;margin-top:6px">Erfolgs-Wkt.: '+escapeHtml(GOAL_SUCCESS_PROBABILITY_TOOLTIP)+'. '+escapeHtml(GOAL_AMPEL_LEGEND_TEXT)+'</div>'
      +'</div>';
  }
  // Signature block
  var sigHtml='<div style="margin-top:48px;page-break-inside:avoid">'
    +'<div style="font-size:12px;font-weight:700;letter-spacing:0.13em;text-transform:uppercase;color:#64748b;border-bottom:2px solid #e2e8f0;padding-bottom:6px;margin-bottom:24px">Bestätigung & Unterschrift</div>'
    +'<div style="display:grid;grid-template-columns:1fr 1fr;gap:60px">'
    +'<div>'
    +'<div style="font-size:12px;color:#334155;margin-bottom:4px">Ich bestätige, die vorliegende Anlagestrategie besprochen und verstanden zu haben.</div>'
    +'<div style="border-bottom:1px solid #334155;margin-top:32px;margin-bottom:6px"></div>'
    +'<div style="display:grid;grid-template-columns:1fr 1fr;gap:10px">'
    +'<div><div style="font-size:12px;color:#64748b">Ort, Datum</div></div>'
    +'<div><div style="font-size:12px;color:#64748b">Klient/in</div></div>'
    +'</div></div>'
    +'<div>'
    +'<div style="font-size:12px;color:#334155;margin-bottom:4px">Der Anlageberater bestätigt, die Strategie besprochen und dokumentiert zu haben.</div>'
    +'<div style="border-bottom:1px solid #334155;margin-top:32px;margin-bottom:6px"></div>'
    +'<div style="display:grid;grid-template-columns:1fr 1fr;gap:10px">'
    +'<div><div style="font-size:12px;color:#64748b">Ort, Datum</div></div>'
    +'<div><div style="font-size:12px;color:#64748b">Anlageberater</div></div>'
    +'</div></div>'
    +'</div></div>';
  // Footer / disclaimer
  var footerHtml='<div style="margin-top:36px;padding-top:12px;border-top:1px solid #e2e8f0">'
    +'<div style="font-size:12px;color:#94a3b8;line-height:1.6">Dieses Dokument wurde in Übereinstimmung mit dem Bundesgesetz über die Finanzdienstleistungen (FIDLEG) erstellt. Es dient der Dokumentation der Anlageberatung und stellt keine Garantie für Anlageergebnisse dar. Vergangenheitswerte sind kein verlässlicher Indikator für zukünftige Ergebnisse. Erstellt am '+escapeHtml(today)+'.</div>'
    +'</div>';
  return headerHtml+'\n<div style="padding:28px 36px 36px">'+keHtml+riskHtml+allocHtml+portfolioHtml+goalsHtml+mcHtml+sigHtml+footerHtml+'</div>';
}

// 2026-05-17: Diese V2-Variante wurde versehentlich aktiviert (uncommitted WIP
// aus früherer Codex-Session). Sie verzichtet auf die Eignungspruefung-Seite-1-
// Kenntnisse-Tabelle die Legacy hatte — Compliance-Issue laut Memory
// "Risikoprofil ist FINMA-konform, nicht UX-refactorn". Daher inaktiv.
// Re-Migration der Eignungspruefung-Tabelle in eine zukünftige Spec mit FINMA-Sign-Off.
function printCurrentRubricPdf(){
  var pageKey=typeof currentActivePageKey==='function'?currentActivePageKey():String(document.body&&document.body.dataset.page||'');
  var mid=typeof getActiveMandateId==='function'?getActiveMandateId():null;
  var hasServer=mid && !(typeof isDemoMandateId==='function' && isDemoMandateId(mid)) && typeof downloadServerPdf==='function';
  if(pageKey==='rv'){
    printAnlagestrategie();
    return;
  }
  if(pageKey==='po'){
    if(hasServer){downloadServerPdf('portfolio');return;}
    printReport({pages:['po']});
    return;
  }
  if(hasServer){downloadServerPdf('assetallocation');return;}
  printReport({pages:['al']});
}

function printAnlagestrategie(){
  // Sprint 11 Phase 7 (2026-05-18): zuerst Server-PDF probieren (konsistent
  // mit anderen "PDF"-Buttons), Fallback auf Browser-Print wenn keine
  // Mandate-Id oder fetch fehlschlaegt.
  var mid=typeof getActiveMandateId==='function'?getActiveMandateId():null;
  if(mid && !(typeof isDemoMandateId==='function' && isDemoMandateId(mid))){
    if(typeof downloadServerPdf==='function'){
      // Server-PDF wird das Layout konsistent rendern. Fehler in
      // downloadServerPdf werden intern via Toast angezeigt \u2014 kein
      // Fallback auf Browser-Print, weil das auf User-Verwirrung
      // hinauslaeuft (zwei verschiedene Layouts).
      try{downloadServerPdf('anlagestrategie');return;}catch(e){console.warn('server-pdf failed, falling back', e);}
    }
  }
  // Legacy-Fallback: Browser-Print (fuer Demo-Mandate ohne Backend)
  var allocation=strategyState&&strategyState.allocation;
  var risk=currentPersistedRiskForMandate(getActiveMandateId());
  var clientName=reportClientLabel();
  var today=new Date().toLocaleDateString('de-CH');
  var docTitle='Anlagestrategie \u2013 '+clientName+' \u2013 '+today;
  var bodyHtml=buildAnlagestrategieDocHtml(allocation,risk,currentPersona,currentMandateData,strategyState&&strategyState.recommendation);
  var win=window.open('','_blank','noopener,noreferrer,width=1280,height=900');
  if(!win){window.print();return;}
  win.document.open();
  win.document.write('<!doctype html><html><head><meta charset="utf-8"><title>'+escapeHtml(docTitle)+'</title><style>'
    +'*{box-sizing:border-box;margin:0;padding:0}'
    +'body{font-family:Arial,Helvetica,sans-serif;background:#eef2f6;color:#111827;padding:18px}'
    +'.doc-wrap{max-width:1188px;margin:0 auto}'
    +'.sl-report-page{width:297mm;min-height:210mm;margin:0 auto 18px;background:#fff;box-shadow:0 8px 30px rgba(15,23,42,0.14);position:relative;padding:17mm 19mm 14mm;display:flex;flex-direction:column;page-break-after:always;overflow:hidden}'
    +'.sl-page-head{display:flex;justify-content:space-between;align-items:center;font-size:12px;letter-spacing:.08em;text-transform:uppercase;color:#7a8697;border-bottom:1px solid #d8dee7;padding-bottom:7px;margin-bottom:14px}'
    +'.sl-page-foot{position:absolute;left:19mm;right:19mm;bottom:8mm;display:flex;justify-content:space-between;font-size:12px;color:#8b96a7;border-top:1px solid #e5e9f0;padding-top:5px}'
    +'.sl-page-main{flex:1;min-height:0}.sl-page-main h1{font-size:24px;font-weight:650;color:#0f172a;margin:0 0 14px;letter-spacing:0}.sl-page-main h2{font-size:13px;font-weight:650;color:#111827;margin:0 0 8px;letter-spacing:0}'
    +'.sl-overline{font-size:12px;font-weight:700;letter-spacing:.12em;text-transform:uppercase;color:#607083;margin-bottom:10px}.sl-copy{font-size:12px;line-height:1.62;color:#334155;margin:0 0 10px;max-width:930px}'
    +'.sl-cover{background:linear-gradient(180deg,#ffffff 0%,#f8fafc 100%)}.sl-cover-grid{display:grid;grid-template-columns:1.15fr .85fr;gap:34px;align-items:center;height:148mm}.sl-cover-grid h1{font-size:38px;line-height:1.04;margin-bottom:18px}.sl-cover-grid p{font-size:13px;line-height:1.6;color:#475569;max-width:540px}.sl-contact{border-left:3px solid #0f172a;padding-left:22px}.sl-contact h2{font-size:12px;text-transform:uppercase;letter-spacing:.1em;color:#64748b;margin:18px 0 8px}.sl-contact p{font-size:12px;line-height:1.55;color:#1f2937;margin-bottom:10px}'
    +'.sl-section-title{font-size:12px;font-weight:700;letter-spacing:.11em;text-transform:uppercase;color:#475569;border-bottom:2px solid #d8dee7;padding-bottom:5px;margin:14px 0 8px}'
    +'.sl-table{width:100%;border-collapse:collapse;margin-bottom:12px}.sl-table th{font-size:10px;text-transform:uppercase;letter-spacing:.06em;color:#6b7280;text-align:left;border-bottom:1px solid #cfd7e3;padding:5px 7px}.sl-table td{font-size:10px;line-height:1.35;color:#263241;border-bottom:1px solid #eef1f5;padding:5px 7px;vertical-align:top}.sl-table td:last-child,.sl-table th:last-child{text-align:right}.sl-table td:first-child,.sl-table th:first-child{text-align:left}.sl-total-row td{font-weight:700;color:#111827;border-top:1px solid #cfd7e3}.sl-compact td{padding-top:4px;padding-bottom:4px;font-size:10px}.sl-products td{font-size:10px}'
    +'.sl-two{display:grid;grid-template-columns:1fr 1fr;gap:18px;align-items:start}.sl-donut{width:82px;height:82px;border-radius:50%;margin:0 auto 10px;display:grid;place-items:center}.sl-donut>div{width:45px;height:45px;border-radius:50%;background:#fff}.sl-donut-empty{height:82px;display:grid;place-items:center;font-size:12px;color:#94a3b8}'
    +'.sl-pref-grid{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin-bottom:16px}.sl-pref-grid>div{border:1px solid #d8dee7;background:#f8fafc;padding:12px}.sl-pref-grid p{font-size:12px;line-height:1.7;color:#334155}'
    +'.sl-risk-box{display:grid;grid-template-columns:1fr .9fr;gap:22px;align-items:start;background:#f8fafc;border:1px solid #d8dee7;padding:18px}.sl-risk-box h2{font-size:26px}.sl-metric{border:1px solid #d8dee7;background:#fff;padding:11px 12px;margin-bottom:10px}.sl-metric div{font-size:12px;text-transform:uppercase;letter-spacing:.08em;color:#7a8697}.sl-metric strong{display:block;font-size:22px;color:#0f172a;margin:4px 0}.sl-metric span{font-size:12px;color:#64748b}'
    +'.sl-sign{display:grid;grid-template-columns:1fr 1fr 1fr;gap:24px;margin-top:28px;font-size:12px;color:#334155}.sl-divider{display:grid;place-items:center}.sl-divider-title{font-size:34px;font-weight:650;color:#0f172a}.sl-bars{display:inline-flex;gap:2px;vertical-align:middle}.sl-bars span{width:10px;height:8px;background:#e2e8f0;display:inline-block}.sl-bars span.on{background:#166534}.sl-scale{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-top:10px;font-size:12px;color:#334155}'
    +'@page{size:A4 landscape;margin:0}'
    +'@media print{body{background:#fff;padding:0}.doc-wrap{max-width:none;margin:0}.sl-report-page{width:297mm;height:210mm;min-height:210mm;margin:0;box-shadow:none;page-break-after:always}.sl-report-page:last-child{page-break-after:auto}}'
    +'</style></head><body><div class="doc-wrap">'+bodyHtml+'</div></body></html>');
  win.document.close();
  setTimeout(function(){try{win.focus();win.print();}catch(e){}},380);
}

function openPortfolioPositionHelper(){
  var recommendation=strategyState&&strategyState.recommendation;
  var positions=recommendation&&Array.isArray(recommendation.positions)?recommendation.positions:[];
  var empty=document.getElementById('ap-empty-state');
  var form=document.getElementById('ap-form-wrap');
  var save=document.getElementById('btn-ap-save');
  var del=document.getElementById('btn-ap-delete');
  var title=document.querySelector('#m-ap .mtitle');
  if(title)title.textContent='Bestand zu Empfehlungstitel';
  if(!positions.length||!(recommendation&&recommendation.run&&recommendation.run.id)){
    if(empty)empty.style.display='block';
    if(form)form.style.display='none';
    if(save)save.style.display='none';
    if(del)del.style.display='none';
    om('m-ap');
    return;
  }
  if(empty)empty.style.display='none';
  if(form)form.style.display='block';
  if(save)save.style.display='';
  openPortfolioHoldingModal(currentPortfolioHoldingPositionId||positions[0].id);
}

function portfolioRecommendationPositions(){
  return strategyState&&strategyState.recommendation&&Array.isArray(strategyState.recommendation.positions)
    ? strategyState.recommendation.positions
    : [];
}

function currentRecommendationRunId(){
  return strategyState&&strategyState.recommendation&&strategyState.recommendation.run
    ? String(strategyState.recommendation.run.id||'')
    : '';
}

function findRecommendationPosition(positionId){
  var positions=portfolioRecommendationPositions();
  return positions.find(function(item){return item&&String(item.id||'')===String(positionId||'');})||null;
}

function setPortfolioHoldingError(message){
  var box=document.getElementById('ap-error');
  if(!box)return;
  if(message){
    box.textContent=message;
    box.style.display='block';
  }else{
    box.textContent='';
    box.style.display='none';
  }
}

function syncPortfolioHoldingSelection(){
  var positionId=getInputValue('ap-position-id');
  var position=findRecommendationPosition(positionId);
  currentPortfolioHoldingPositionId=positionId||null;
  var basis=document.getElementById('ap-basis-note');
  var meta=document.getElementById('ap-product-meta');
  var del=document.getElementById('btn-ap-delete');
  if(!position){
    if(meta)meta.textContent='Keine Position gewählt.';
    if(basis)basis.textContent='Noch kein Bestand hinterlegt.';
    if(del)del.style.display='none';
    setInputValue('ap-depot-bank','');
    setInputValue('ap-custody-account','');
    setInputValue('ap-units','');
    setInputValue('ap-market-value','');
    setInputValue('ap-cost-price','');
    setInputValue('ap-as-of',new Date().toISOString().slice(0,10));
    setSelectValue('ap-source','manual');
    setInputValue('ap-notes','');
    return;
  }
  if(meta){
    meta.textContent=[
      position.product_name||'Produkt',
      position.sub_asset_class||position.asset_class||'',
      position.lookup_symbol?('Lookup '+position.lookup_symbol):''
    ].filter(Boolean).join(' / ');
  }
  if(basis){
    basis.textContent=position.holding_present
      ? ('Aktiv: '+String(position.valuation_basis||'actual_holding_units')
          +(position.holding_as_of_date?(' / Stand '+position.holding_as_of_date):'')
          +(position.holding_source?(' / '+position.holding_source):''))
      : 'Noch kein Bestand hinterlegt. Ohne Holding wird Drift weiter aus dem Rezept rekonstruiert.';
  }
  if(del)del.style.display=position.holding_present?'':'none';
  setInputValue('ap-depot-bank',position.holding_depot_bank||getInputValue('recipe-depot-bank')||'');
  setInputValue('ap-custody-account',position.holding_custody_account_number||'');
  setInputValue('ap-units',formatUnitsInput(position.holding_units_milli));
  setInputValue('ap-market-value',formatInputCHF(position.holding_market_value_rappen));
  setInputValue('ap-cost-price',formatInputCHF(position.holding_avg_cost_price_rappen));
  setInputValue('ap-as-of',position.holding_as_of_date||new Date().toISOString().slice(0,10));
  setSelectValue('ap-source',position.holding_source||'manual');
  setInputValue('ap-notes',position.holding_notes||'');
  setPortfolioHoldingError('');
}

function openPortfolioHoldingModal(positionId){
  var positions=portfolioRecommendationPositions();
  var empty=document.getElementById('ap-empty-state');
  var form=document.getElementById('ap-form-wrap');
  var save=document.getElementById('btn-ap-save');
  if(!positions.length){
    if(empty)empty.style.display='block';
    if(form)form.style.display='none';
    if(save)save.style.display='none';
    om('m-ap');
    return;
  }
  if(empty)empty.style.display='none';
  if(form)form.style.display='block';
  if(save)save.style.display='';
  var select=document.getElementById('ap-position-id');
  if(select){
    select.innerHTML=positions.map(function(item){
      var label=[item.product_name||'Produkt',item.sub_asset_class||item.asset_class||''].filter(Boolean).join(' · ');
      return '<option value="'+String(item.id||'')+'">'+escapeHtml(label)+'</option>';
    }).join('');
    select.value=String(positionId||positions[0].id||'');
  }
  syncPortfolioHoldingSelection();
  om('m-ap');
}

async function savePortfolioHolding(){
  var mid=currentMandateId;
  var runId=currentRecommendationRunId();
  var positionId=getInputValue('ap-position-id');
  if(!mid||!runId||!positionId){
    setPortfolioHoldingError('Bitte zuerst ein aktuelles Rezept laden.');
    return;
  }
  var unitsMilli=parseUnitsMilli(getInputValue('ap-units'));
  var marketValueRappen=parseCHF(getInputValue('ap-market-value'));
  if(!(unitsMilli>0)&&!(marketValueRappen>0)){
    setPortfolioHoldingError('Bitte Bestand in Stück oder einen Bestandsmarktwert erfassen.');
    return;
  }
  var btn=document.getElementById('btn-ap-save');
  if(btn){btn.disabled=true;btn._origText=btn.textContent;btn.textContent='Speichert…';}
  setPortfolioHoldingError('');
  try{
    await API.put('/mandates/'+mid+'/recommendations/'+runId+'/positions/'+positionId+'/holding',{
      depot_bank:getInputValue('ap-depot-bank').trim()||null,
      custody_account_number:getInputValue('ap-custody-account').trim()||null,
      as_of_date:getInputValue('ap-as-of')||null,
      units_milli:unitsMilli>0?unitsMilli:null,
      market_value_rappen:marketValueRappen>0?marketValueRappen:null,
      avg_cost_price_rappen:parseCHF(getInputValue('ap-cost-price'))>0?parseCHF(getInputValue('ap-cost-price')):null,
      source:getInputValue('ap-source')||'manual',
      notes:getInputValue('ap-notes').trim()||null
    });
    cm('m-ap');
    if(await loadStrategyOnly(true))updateStrategyStatus('Bestand gespeichert und Live-Drift neu bewertet.',false);
  }catch(e){
    setPortfolioHoldingError(parseApiError(e,'Bestand konnte nicht gespeichert werden.'));
  }finally{
    if(btn){btn.disabled=false;btn.textContent=btn._origText||'Speichern';}
  }
}

async function deletePortfolioHolding(){
  var mid=currentMandateId;
  var runId=currentRecommendationRunId();
  var positionId=getInputValue('ap-position-id');
  if(!mid||!runId||!positionId){
    setPortfolioHoldingError('Kein Bestand zum Löschen ausgewählt.');
    return;
  }
  var btn=document.getElementById('btn-ap-delete');
  if(btn){btn.disabled=true;btn._origText=btn.textContent;btn.textContent='Löscht…';}
  setPortfolioHoldingError('');
  try{
    await API.del('/mandates/'+mid+'/recommendations/'+runId+'/positions/'+positionId+'/holding');
    cm('m-ap');
    if(await loadStrategyOnly(true))updateStrategyStatus('Bestand entfernt. Live-Drift nutzt wieder die Rezept-Rekonstruktion.',false);
  }catch(e){
    setPortfolioHoldingError(parseApiError(e,'Bestand konnte nicht gelöscht werden.'));
  }finally{
    if(btn){btn.disabled=false;btn.textContent=btn._origText||'Bestand löschen';}
  }
}

function bindHonestUiActions(){
  var portfolioBtn=document.getElementById('btn-po-add-position');
  if(portfolioBtn)portfolioBtn.setAttribute('x-click',"openPortfolioPositionHelper();$closeDetails()");
  var reportBtn=document.querySelector('#m-rep .mfooter .btn-p');
  if(reportBtn){
    reportBtn.textContent='Drucken / PDF öffnen';
    reportBtn.setAttribute('x-click',"cm('m-rep');printReport({source:'modal'})");
  }
  var reportBody=document.querySelector('#m-rep .mbody');
  if(reportBody && !document.getElementById('report-honesty-note')){
    reportBody.insertAdjacentHTML('afterbegin','<div id="report-honesty-note" style="background:var(--warn-lt);border:1px solid rgba(150,98,0,0.16);border-radius:var(--r);padding:8px 10px;margin-bottom:10px;font-size:12px;line-height:1.6;color:var(--n7)">Aktuell wird die laufende App-Ansicht gedruckt bzw. als PDF über den System-Dialog gespeichert. Inhalts- und Formatwahl sind noch keine separate Report-Engine.</div>');
  }
  var riskPdfBtn=document.querySelector('#m-rp-print .mfooter .btn-p');
  if(riskPdfBtn){
    riskPdfBtn.textContent='PDF erstellen';
    riskPdfBtn.setAttribute('x-click',"cm('m-rp-print');downloadServerPdf('risikoprofil')");
  }
  var riskPdfBody=document.querySelector('#m-rp-print .mbody');
  if(riskPdfBody){
    riskPdfBody.innerHTML='<div style="font-size:12px;color:var(--n6);line-height:1.7">Das Risikoprofil-Dokument wird als serverseitiges PDF mit stabilem FINMA-Layout generiert.</div>';
  }
  var rvHeaderPrint=document.querySelector('#page-rv .ph-r .btn-g');
  if(rvHeaderPrint)rvHeaderPrint.setAttribute('x-click',"printContractOrStrategy()");
  var rvFooterPrint=document.querySelector('#page-rv .cnav .btn-g');
  if(rvFooterPrint)rvFooterPrint.setAttribute('x-click',"printAdvisoryProtocol()");
  var summaryRecipePrint=document.getElementById('sr-recipe-print');
  if(summaryRecipePrint)summaryRecipePrint.setAttribute('x-click',"printAdvisoryProtocol()");
  var docCards=document.querySelectorAll('#rv-doc-grid > div');
  if(docCards[0]){
    var contractBtn=docCards[0].querySelector('button');
    if(contractBtn)contractBtn.setAttribute('x-click',"printContractOrStrategy()");
  }
  if(docCards[1]){
    var strategyBtn=docCards[1].querySelector('button');
    if(strategyBtn)strategyBtn.setAttribute('x-click',"printReport({pages:['rp','ub','al']})");
  }
  if(docCards[2]){
    var recipeDocBtn=docCards[2].querySelector('button');
    if(recipeDocBtn)recipeDocBtn.setAttribute('x-click',"printPortfolioPlan()");
  }
  if(docCards[3]){
    var logBtn=docCards[3].querySelector('button');
    if(logBtn)logBtn.setAttribute('x-click',"printAdvisoryProtocol()");
  }
  var recipeBtn=document.querySelector('#m-ums .mfooter .btn-p');
  if(recipeBtn)recipeBtn.textContent='Finalisieren & drucken';
  ensureWealthEditorDeleteButton();
}

document.addEventListener('DOMContentLoaded', async () => {
  bindHonestUiActions();
  bindReviewModals();
  normalizeVisibleMojibake(document.body);
  // E1 (2026-06-14): Einladungslink hat Vorrang — Mitarbeiter aktiviert sein Konto.
  try { if (await checkInviteParam()) return; } catch(_inv) {}
  // #27: Passwort-Reset-Link (?reset=token) hat ebenfalls Vorrang vor dem Login.
  try { if (await checkResetParam()) return; } catch(_rst) {}
  try { if (await completeEnterpriseLoginFromFragment()) return; } catch(_ent) {} // H-226 B3a
  const existingToken = await API.getToken();
  if (existingToken) {
    var me=null;
    try {
      me = await API.get('/auth/me');
    } catch(e) {
      // Falls /auth/me trotz vorhandenem Token scheitert, hat API.fetch()
      // bereits intern einen stillen Refresh-Versuch unternommen (siehe
      // API.fetch()-401-Handling oben) -- landet der Fehler HIER, ist auch
      // der Refresh-Token ungueltig/abgelaufen, beide Tokens raeumen.
      await API.setToken(null);
      await API.setRefreshToken(null);
    }
    if(me){
      currentUser = me;
      if (typeof markAresSessionPrincipal === 'function') markAresSessionPrincipal(me);
      bootstrapStatusCache = { setup_required: false, can_create_admin: false };
      hideLogin();
      try {
        await initApp();
      } catch (initError) {
        console.error('[ares] stored-session init failed:', initError && initError.stack ? initError.stack : initError);
      }
      if (typeof aresShowDiscardNoticeIfAny === 'function') aresShowDiscardNoticeIfAny(); // H9 N-892-06
      // E1 (2026-06-14): Gates auch nach Reload (gespeicherte Session) erzwingen —
      // sonst entkäme man dem Pflicht-Passwortwechsel / Pflicht-2FA durch F5.
      if (currentUser && currentUser.must_change_password) {
        try { openForcePasswordChange(); } catch(_efr) {}
      } else {
        try { await enforce2faGate(); } catch(_e2r) {}
      }
      return;
    }
  }

  const status = await checkBootstrapStatus();
  if (status && status.setup_required && status.can_create_admin !== false) showBootstrap();
  else showLogin(status && status.backend_unreachable ? 'Backend nicht erreichbar. Bitte App neu starten.' : '');
});

// RISK TABS
function switchRTab(btn, panelId) {
  setTimeout(function(){if(typeof calcRiskScore==='function')calcRiskScore();},50);
  document.querySelectorAll('.rtab').forEach(t => t.classList.remove('active'));
  document.querySelectorAll('.rpanel').forEach(p => p.classList.remove('active'));
  btn.classList.add('active');
  const p = document.getElementById(panelId);
  if (p) p.classList.add('active');
}

// INDEXIERUNG ABFLÜSSE (2026-07-19): Die frühere rein kosmetische Indexierungs-
// Logik (toggleIndexierung/recalcIdx/baseAmounts mit hartkodierten Demo-IDs
// a-lhk/a-st/... + .idx-col-Spalten) wurde entfernt. Sie war nicht mit der
// echten Engine/Endpoint-Inflation verbunden und operierte auf DOM-Elementen,
// die es nicht mehr gab. Ersetzt durch den GLOBALEN Master-Schalter
// #cf-indexation-toggle -> applyCashflowIndexation() -> Backend-Refetch mit
// ?indexation=true|false (siehe cashflowProjectionQuery / applyCashflowIndexation).
function downloadEventCalendarFile(eventType,eventDate,details){
  var iso=String(eventDate||new Date().toISOString().slice(0,10));
  var stamp=iso.replace(/-/g,'');
  var text=String(details||'').trim()||'Ereignis-Trigger ausgelöst. Bitte Review-Gespräch planen.';
  var ics='BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Ares//Advisory Calendar//DE\r\nBEGIN:VEVENT\r\nUID:'+stamp+'-ares\r\nDTSTAMP:'+stamp+'T080000Z\r\nDTSTART:'+stamp+'T090000Z\r\nDTEND:'+stamp+'T100000Z\r\nSUMMARY:Ares Review: '+eventType+'\r\nDESCRIPTION:'+text.replace(/\n/g,' ')+'\r\nCATEGORIES:Ares,Review,Compliance\r\nPRIORITY:1\r\nEND:VEVENT\r\nEND:VCALENDAR';
  var blob=new Blob([ics],{type:'text/calendar;charset=utf-8'});
  var a=document.createElement('a');
  a.href=URL.createObjectURL(blob);
  a.download='ares_trigger_'+stamp+'.ics';
  a.click();
  setTimeout(function(){URL.revokeObjectURL(a.href);},250);
}
async function runtimeProtokolliereEreignis(){
  var btn=document.getElementById('btn-ev-save');
  var mid=getActiveMandateId();
  var typVal=getInputValue('ev-type')||'Anderes Ereignis';
  var eventDate=getInputValue('ev-date')||new Date().toISOString().slice(0,10);
  var details=getInputValue('ev-details').trim();
  var action=getInputValue('ev-action')||'review';
  var wantsCalendar=!!(document.getElementById('ev-calendar')&&document.getElementById('ev-calendar').checked);
  var createTrigger=action!=='document';
  var triggerId=null;
  var actionLabel=action==='risk'?'Risikoprofil neu prüfen':(action==='goals'?'Ziele anpassen':(action==='document'?'Nur dokumentieren - kein Handlungsbedarf':'Review-Termin auslösen'));
  var triggerPayload={
    trigger_type:'Ereignis',
    trigger_name:typVal,
    frequency:'bei Ereignis',
    next_due_at:eventDate
  };
  if(!typVal){showModalFeedback('ev-error',btn,'Bitte Ereignis auswählen.',true);return;}
  // ADVISORY-LOG-FINMA-FIELDS: der Protokolleintrag wird NICHT mehr direkt
  // (unvollstaendig -> 422) gesendet. Dauer, Kanal, Kostenangabe und
  // Gespraechszeitpunkt sind aus dem Ereignis nicht ableitbar -> das
  // Protokollformular oeffnet vorbefuellt, der Berater ergaenzt und speichert.
  if(btn){btn.disabled=true;btn.textContent='Erfasse...';}
  if(mid&&!isDemoMandateId(mid)){
    if(createTrigger){
      try{
        var triggerResult=await API.post('/mandates/'+mid+'/triggers',triggerPayload);
        triggerId=triggerResult&&triggerResult.id?triggerResult.id:null;
      }catch(e){
        showModalFeedback('ev-error',btn,'Fehler: Review-Trigger nicht angelegt ('+parseApiError(e)+'). Es wurde nichts erfasst.',true);
        return;
      }
    }
    if(triggerId){try{await refreshReviewUI(mid);}catch(refreshErr){console.warn('refreshReviewUI:',refreshErr);}}
  } else if(createTrigger){
    triggerId='demo-event-trigger-'+Date.now();
    currentReviewState.triggers=[{
      id:triggerId,
      trigger_type:'Ereignis',
      trigger_name:typVal,
      frequency:'bei Ereignis',
      status:'Aktiv',
      next_due_at:eventDate,
      triggered_notes:joinNotes([details,'Massnahme: '+actionLabel])
    }].concat(currentReviewState.triggers||[]);
    renderReviewState(currentReviewState);
  }
  if(wantsCalendar&&action==='review')downloadEventCalendarFile(typVal,eventDate,details);
  if(btn){btn.disabled=false;btn.textContent='Protokollieren';}
  cm('m-ev');
  openAdvisoryLogModalPrefilled(buildEventAdvisoryLogPrefill({
    type:typVal,eventDate:eventDate,details:details,action:action,actionLabel:actionLabel,triggerId:triggerId
  }));
}
protokolliereEreignis=runtimeProtokolliereEreignis;
