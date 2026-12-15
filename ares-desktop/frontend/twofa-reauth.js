/*
 * H-219 C-G1-20 (SG1-G4): Zwei-Faktor-Verwaltung nur mit frischer
 * Wiederanmeldung. Der Server verlangt fuer Aktivieren, Deaktivieren und neue
 * Backup-Codes das aktuelle Passwort plus einen gueltigen Code
 * (routers/auth.py, _TwoFAReauthRequest). Dieses Modul ergaenzt den Dialog
 * "Zwei-Faktor-Authentifizierung" um das Passwortfeld und sendet es mit.
 * Aufbau nur ueber createElement/textContent (keine HTML-Einfuegestelle).
 * ``API`` ist die globale const-Bindung aus ares.html (kein window-Feld).
 */
/* global API */
(function () {
  'use strict';
  if (typeof window === 'undefined' || typeof document === 'undefined') return;

  var PW_ID = 'm-2fa-pw';

  // K-45 / UX-04: Passwort und Code je als Einheit (Label mit for/id direkt
  // ueber seinem Feld). Vorher landete das Passwortfeld zwischen der
  // Code-Beschriftung und dem Codefeld.
  function unit(id, labelEl, input) {
    var box = document.createElement('div');
    box.id = id;
    box.style.cssText = 'margin-bottom:8px';
    labelEl.setAttribute('for', input.id);
    labelEl.style.cssText = 'font-size:12px;color:var(--n4);display:block;margin-bottom:4px';
    box.appendChild(labelEl);
    box.appendChild(input);
    return box;
  }

  function addPasswordField() {
    var code = document.getElementById('m-2fa-code');
    if (!code || document.getElementById(PW_ID)) return;
    var codeLabel = code.previousElementSibling;
    if (!codeLabel || codeLabel.tagName !== 'LABEL') {
      codeLabel = document.createElement('label');
      codeLabel.textContent = 'Code aus der App (6-stellig)';
    }
    var parent = code.parentNode;
    var anchor = document.createElement('span');
    parent.insertBefore(anchor, codeLabel.parentNode === parent ? codeLabel : code);
    var codeUnit = unit('m-2fa-code-unit', codeLabel, code);
    code.style.marginBottom = '0';
    var label = document.createElement('label');
    label.textContent = 'Aktuelles Passwort (zur Bestätigung)';
    var input = document.createElement('input');
    input.id = PW_ID;
    input.type = 'password';
    input.autocomplete = 'current-password';
    input.style.cssText = 'width:100%;box-sizing:border-box;padding:9px 12px;border:1px solid var(--b1);border-radius:6px;font-size:14px';
    var pwUnit = unit('m-2fa-pw-unit', label, input);
    parent.insertBefore(pwUnit, anchor);
    parent.insertBefore(codeUnit, anchor);
    parent.removeChild(anchor);
  }

  function fields() {
    var code = document.getElementById('m-2fa-code');
    var pw = document.getElementById(PW_ID);
    return {
      code: String((code && code.value) || '').trim(),
      current_password: String((pw && pw.value) || ''),
    };
  }

  function showError(e, fallback) {
    var msg = document.getElementById('m-2fa-msg');
    if (!msg) return;
    msg.style.color = 'var(--neg)';
    msg.textContent = String((e && (e.detail || e.message)) || fallback);
  }

  function missing(body) {
    if (body.current_password && body.code) return false;
    showError(null, 'Bitte aktuelles Passwort und den 6-stelligen Code aus der App eingeben.');
    return true;
  }

  async function enable() {
    var body = fields();
    if (missing(body)) return;
    try {
      var res = await API.post('/auth/2fa/enable', body);
      window.__force2fa = false;
      if (typeof window._set2faCloseVisible === 'function') window._set2faCloseVisible(true);
      if (res && res.recovery_codes && res.recovery_codes.length) {
        window.render2faRecoveryCodes(res.recovery_codes, '2FA aktiviert. Bewahren Sie diese Backup-Codes sicher auf — falls Sie Ihren Authenticator verlieren, können Sie sich damit anmelden. Jeder Code ist nur EINMAL gültig.');
      } else {
        window.render2faEnabled();
      }
    } catch (e) { showError(e, 'Code falsch'); }
  }

  async function disable() {
    var body = fields();
    if (missing(body)) return;
    try {
      await API.post('/auth/2fa/disable', body);
      var msg = document.getElementById('m-2fa-msg');
      if (msg) { msg.style.color = 'var(--pos)'; msg.textContent = '2FA deaktiviert.'; }
      setTimeout(function () { try { window.cm('m-2fa'); } catch (e) { /* Dialog bereits zu */ } }, 700);
    } catch (e) { showError(e, 'Code falsch'); }
  }

  async function regenerate() {
    var body = fields();
    if (missing(body)) return;
    try {
      var res = await API.post('/auth/2fa/recovery/regenerate', body);
      if (res && res.recovery_codes) {
        window.render2faRecoveryCodes(res.recovery_codes, 'Neue Backup-Codes erzeugt — die alten sind jetzt ungültig.');
      }
    } catch (e) { showError(e, 'Fehler'); }
  }

  function wrapRender(name) {
    var original = window[name];
    if (typeof original !== 'function' || original.__reauth) return false;
    var wrapped = function () {
      var out = original.apply(this, arguments);
      addPasswordField();
      return out;
    };
    wrapped.__reauth = true;
    window[name] = wrapped;
    return true;
  }

  function install() {
    if (typeof window.render2faSetup !== 'function' || typeof window.render2faEnabled !== 'function') return false;
    wrapRender('render2faSetup');
    wrapRender('render2faEnabled');
    window.do2faEnable = enable;
    window.do2faDisable = disable;
    window.do2faRecoveryRegenerate = regenerate;
    return true;
  }

  window.aresTwofaReauthFields = fields;
  if (!install() && typeof document.addEventListener === 'function') document.addEventListener('DOMContentLoaded', install);
})();
