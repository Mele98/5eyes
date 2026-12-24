/*
 * K-P2 (H-282): freiwilliger Passwortwechsel des angemeldeten Benutzers.
 *
 * Der Server hatte ihn schon (POST /auth/change-password, AUTH-02): aktuelles
 * Passwort Pflicht, zentrale Passwort-Policy, Fehlversuchssperre je Benutzer,
 * und beim regulaeren Wechsel enden alle Sitzungen des Kontos (Access- und
 * Refresh-Token), wie beim Zuruecksetzen per E-Mail-Link. In der Oberflaeche
 * gab es aber nur den erzwungenen Erstwechsel. Dieses Modul ergaenzt das
 * Kontomenue um "Passwort ändern" (Dialog mit drei verknuepften Feldern).
 * Nach dem Erfolg sind die Tokens serverseitig widerrufen: die Seite raeumt
 * sie und fuehrt mit einer klaren Meldung zur Anmeldung, statt beim naechsten
 * Aufruf mit "Sitzung abgelaufen" zu ueberraschen.
 * Aufbau nur ueber createElement/textContent (keine HTML-Einfuegestelle).
 * ``API`` ist die globale const-Bindung aus ares.html (kein window-Feld).
 */
/* global API */
(function () {
  'use strict';
  if (typeof window === 'undefined' || typeof document === 'undefined') return;
  if (window.AresPasswordChange) return;

  var DLG = 'm-change-pw';
  var BTN = 'btn-change-pw';
  var busy = false;
  var done = false;

  function byId(id) { return document.getElementById(id); }

  function field(id, labelText, autocomplete) {
    var box = document.createElement('div');
    box.style.cssText = 'margin-bottom:10px';
    var label = document.createElement('label');
    label.setAttribute('for', id);
    label.textContent = labelText;
    label.style.cssText = 'font-size:12px;color:var(--n4);display:block;margin-bottom:4px';
    var input = document.createElement('input');
    input.id = id;
    input.type = 'password';
    input.autocomplete = autocomplete;
    input.style.cssText = 'width:100%;box-sizing:border-box;padding:9px 12px;border:1px solid var(--b1);border-radius:6px;font-size:13px';
    box.appendChild(label);
    box.appendChild(input);
    return box;
  }

  function buildDialog() {
    var existing = byId(DLG);
    if (existing) return existing;
    var overlay = document.createElement('div');
    overlay.id = DLG;
    overlay.className = 'overlay';
    var modal = document.createElement('div');
    modal.className = 'modal';
    modal.style.maxWidth = '420px';
    modal.setAttribute('role', 'dialog');
    modal.setAttribute('aria-modal', 'true');
    modal.setAttribute('aria-labelledby', 'm-change-pw-title');
    var head = document.createElement('div');
    head.className = 'mhd';
    var title = document.createElement('div');
    title.className = 'mtitle';
    title.id = 'm-change-pw-title';
    title.textContent = 'Passwort ändern';
    var x = document.createElement('button');
    x.type = 'button';
    x.className = 'mx';
    x.setAttribute('aria-label', 'Schliessen');
    x.textContent = '✕';
    x.addEventListener('click', close);
    head.appendChild(title);
    head.appendChild(x);
    var body = document.createElement('div');
    body.className = 'mbody';
    var form = document.createElement('form');
    form.noValidate = true;
    var intro = document.createElement('div');
    intro.textContent = 'Zur Bestätigung brauchen wir Ihr aktuelles Passwort. Nach dem Wechsel werden alle Sitzungen dieses Kontos beendet; Sie melden sich danach mit dem neuen Passwort an.';
    intro.style.cssText = 'font-size:12px;color:var(--n6);line-height:1.6;margin-bottom:12px';
    form.appendChild(intro);
    form.appendChild(field('cpw-current', 'Aktuelles Passwort', 'current-password'));
    form.appendChild(field('cpw-new', 'Neues Passwort', 'new-password'));
    form.appendChild(field('cpw-confirm', 'Neues Passwort bestätigen', 'new-password'));
    var msg = document.createElement('div');
    msg.id = 'cpw-msg';
    msg.setAttribute('role', 'status');
    msg.setAttribute('aria-live', 'polite');
    msg.style.cssText = 'font-size:12px;min-height:16px;line-height:1.5;margin-bottom:10px;color:var(--neg)';
    form.appendChild(msg);
    var submit = document.createElement('button');
    submit.type = 'submit';
    submit.id = 'cpw-submit';
    submit.className = 'btn-p';
    submit.style.width = '100%';
    submit.textContent = 'Passwort ändern';
    form.appendChild(submit);
    form.addEventListener('submit', function (ev) { ev.preventDefault(); if (done) relogin(); else change(); });
    body.appendChild(form);
    modal.appendChild(head);
    modal.appendChild(body);
    overlay.appendChild(modal);
    overlay.addEventListener('keydown', function (ev) { if (ev.key === 'Escape' && !done) { ev.stopPropagation(); close(); } });
    document.body.appendChild(overlay);
    return overlay;
  }

  function setMsg(text, ok) {
    var msg = byId('cpw-msg');
    if (!msg) return;
    msg.textContent = text || '';
    msg.style.color = ok ? 'var(--pos)' : 'var(--neg)';
  }

  function open() {
    var overlay = buildDialog();
    done = false;
    ['cpw-current', 'cpw-new', 'cpw-confirm'].forEach(function (id) { var f = byId(id); if (f) { f.value = ''; f.disabled = false; } });
    var submit = byId('cpw-submit');
    if (submit) { submit.textContent = 'Passwort ändern'; submit.disabled = false; }
    setMsg('', false);
    overlay.classList.add('open');
    var first = byId('cpw-current');
    if (first) first.focus();
  }

  function close() {
    // Nach dem Wechsel sind die Tokens geraeumt: Schliessen (X) darf die App
    // nicht ohne Sitzung offen lassen, es fuehrt wie der Knopf zur Anmeldung.
    if (done) { relogin(); return; }
    var overlay = byId(DLG);
    if (overlay) overlay.classList.remove('open');
    var btn = byId(BTN);
    if (btn && btn.offsetParent !== null) btn.focus();
  }

  function value(id) { var f = byId(id); return String((f && f.value) || ''); }

  async function change() {
    if (busy) return;
    var current = value('cpw-current'), next = value('cpw-new'), confirm = value('cpw-confirm');
    if (!current || !next || !confirm) { setMsg('Bitte alle drei Felder ausfüllen.', false); return; }
    if (next !== confirm) { setMsg('Die neuen Passwörter stimmen nicht überein.', false); return; }
    busy = true;
    var submit = byId('cpw-submit');
    if (submit) submit.disabled = true;
    try {
      await API.post('/auth/change-password', { current_password: current, new_password: next });
      done = true;
      ['cpw-current', 'cpw-new', 'cpw-confirm'].forEach(function (id) { var f = byId(id); if (f) { f.value = ''; f.disabled = true; } });
      setMsg('Passwort geändert. Alle Sitzungen dieses Kontos wurden beendet. Bitte melden Sie sich mit dem neuen Passwort neu an.', true);
      // Der Server hat Access- und Refresh-Token widerrufen: lokal sofort raeumen.
      await API.setToken(null);
      await API.setRefreshToken(null);
      if (submit) { submit.textContent = 'Zur Anmeldung'; submit.disabled = false; submit.focus(); }
    } catch (e) {
      // Falsches aktuelles Passwort (400), Policy (422), Sperre (429): Meldung des Servers.
      setMsg(String((e && (e.detail || e.message)) || 'Passwort konnte nicht geändert werden.'), false);
      if (submit) submit.disabled = false;
    } finally {
      busy = false;
    }
  }

  function relogin() {
    /* global aresHardResetSession, showLogin */
    if (typeof aresHardResetSession === 'function' && aresHardResetSession()) return;
    var overlay = byId(DLG);
    if (overlay) overlay.classList.remove('open');
    if (typeof showLogin === 'function') showLogin('Passwort geändert. Bitte mit dem neuen Passwort anmelden.');
  }

  function ensureButton() {
    if (byId(BTN)) return;
    var twofa = byId('btn-2fa');
    if (!twofa || !twofa.parentNode) return;
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.id = BTN;
    btn.className = twofa.className || 't-btn';
    btn.textContent = 'Passwort ändern';
    btn.style.display = twofa.style.display;
    btn.addEventListener('click', open);
    twofa.parentNode.insertBefore(btn, twofa.nextSibling);
  }

  // Sichtbar genau dann, wenn die 2FA-Verwaltung sichtbar ist (angemeldet), und
  // immer direkt hinter ihr -- auch nachdem hud-calm.js sie ins Kontomenue haengt.
  function sync() {
    ensureButton();
    var btn = byId(BTN), twofa = byId('btn-2fa');
    if (!btn || !twofa || !twofa.parentNode) return;
    if (btn.style.display !== twofa.style.display) btn.style.display = twofa.style.display;
    if (twofa.nextSibling !== btn) twofa.parentNode.insertBefore(btn, twofa.nextSibling);
    if (twofa.getAttribute('role') === 'menuitem') btn.setAttribute('role', 'menuitem');
  }

  window.AresPasswordChange = { open: open, close: close };
  sync();
  if (typeof document.addEventListener === 'function') {
    document.addEventListener('DOMContentLoaded', sync);
    // Kontomenue oeffnen: vorher einordnen (Capture, vor dem Menue-Handler).
    document.addEventListener('click', function (ev) {
      var t = ev.target && ev.target.closest ? ev.target.closest('#btn-user-menu') : null;
      if (t) sync();
    }, true);
  }
  if (typeof MutationObserver === 'function' && document.documentElement) {
    var mo = new MutationObserver(function () { sync(); });
    var start = function () { var t = byId('btn-2fa'); if (t) mo.observe(t, { attributes: true, attributeFilter: ['style'] }); };
    start();
    if (typeof document.addEventListener === 'function') document.addEventListener('DOMContentLoaded', start);
  }
})();
