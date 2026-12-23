/*
 * K-45 / UX-04: Anmeldung mit Ersatzcode (Backup-Code).
 *
 * Das 2FA-Feld der Anmeldung (#login-totp) nimmt sechs Ziffern an. Die
 * Ersatzcodes, die der Server beim Aktivieren ausgibt, haben aber elf Zeichen
 * mit Bindestrich (services/account_recovery.py: 5 Hex-Zeichen, "-", 5
 * Hex-Zeichen), sie liessen sich also nicht eingeben. Dieses Modul ergaenzt
 * die Zeile um den Wechsel "Ersatzcode verwenden". Im Ersatzcode-Modus nimmt
 * dasselbe Feld genau das Serverformat an. Der normale sechsstellige Modus
 * bleibt unveraendert, und das Label ist mit dem Feld verknuepft. Gesendet
 * wird wie bisher totp_code (der Server prueft erst TOTP, dann Ersatzcodes).
 * Aufbau nur ueber createElement/textContent (keine HTML-Einfuegestelle).
 */
(function () {
  'use strict';
  if (typeof window === 'undefined' || typeof document === 'undefined') return;
  if (window.AresTwofaLoginBackup) return;

  var BACKUP_LENGTH = 11;  // "xxxxx-xxxxx", siehe generate_recovery_codes
  var BACKUP_LABEL = 'Ersatzcode (Backup-Code)';
  var normal = null;
  var backup = false;

  function byId(id) { return document.getElementById(id); }

  function parts() {
    var row = byId('login-2fa-row'), field = byId('login-totp');
    if (!row || !field) return null;
    var label = row.querySelector('label');
    return { row: row, field: field, label: label };
  }

  function apply(p) {
    var f = p.field;
    if (backup) {
      f.maxLength = BACKUP_LENGTH;
      f.setAttribute('inputmode', 'text');
      f.setAttribute('autocomplete', 'off');
      f.setAttribute('autocapitalize', 'off');
      f.spellcheck = false;
      f.placeholder = 'xxxxx-xxxxx';
      f.style.letterSpacing = '1px';
      if (p.label) p.label.textContent = BACKUP_LABEL;
    } else {
      f.maxLength = normal.maxLength;
      f.setAttribute('inputmode', normal.inputmode);
      f.setAttribute('autocomplete', normal.autocomplete);
      f.removeAttribute('autocapitalize');
      f.spellcheck = normal.spellcheck;
      f.placeholder = normal.placeholder;
      f.style.letterSpacing = normal.letterSpacing;
      if (p.label) p.label.textContent = normal.label;
    }
    var hint = byId('login-2fa-hint'), btn = byId('login-2fa-mode');
    if (hint) hint.style.display = backup ? 'block' : 'none';
    if (btn) {
      btn.textContent = backup ? 'Code aus der App verwenden' : 'Ersatzcode verwenden';
      btn.setAttribute('aria-pressed', backup ? 'true' : 'false');
    }
  }

  function setMode(toBackup, focus) {
    var p = parts();
    if (!p || !normal) return;
    if (backup !== !!toBackup) p.field.value = '';
    backup = !!toBackup;
    apply(p);
    if (focus) p.field.focus();
  }

  function onInput(ev) {
    if (!backup) return;
    var f = ev.target, v = String(f.value || '');
    var lower = v.toLowerCase();  // Ersatzcodes sind klein geschriebene Hex-Zeichen
    if (lower === v) return;
    var a = f.selectionStart, b = f.selectionEnd;
    f.value = lower;
    try { f.setSelectionRange(a, b); } catch (e) { /* Feld ohne Auswahl */ }
  }

  function install() {
    var p = parts();
    if (!p || byId('login-2fa-mode')) return !!p;
    var f = p.field;
    normal = {
      maxLength: f.maxLength > 0 ? f.maxLength : 6,
      inputmode: f.getAttribute('inputmode') || 'numeric',
      autocomplete: f.getAttribute('autocomplete') || 'one-time-code',
      spellcheck: f.spellcheck,
      placeholder: f.placeholder || '',
      letterSpacing: f.style.letterSpacing || '',
      label: p.label ? p.label.textContent : '2FA-Code (Authenticator)',
    };
    if (p.label) {
      p.label.id = 'login-totp-label';
      p.label.setAttribute('for', 'login-totp');
    }
    var hint = document.createElement('div');
    hint.id = 'login-2fa-hint';
    hint.textContent = 'Ersatzcode genau wie ausgegeben eingeben: 11 Zeichen mit Bindestrich, z. B. 3f9a1-0c7e2. Jeder Ersatzcode gilt nur einmal.';
    hint.style.cssText = 'display:none;font-size:12px;color:var(--text-body);line-height:1.5;margin-top:6px';
    f.setAttribute('aria-describedby', 'login-2fa-hint');
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.id = 'login-2fa-mode';
    btn.style.cssText = 'margin-top:6px;background:none;border:none;padding:0;font-size:12px;color:var(--text-body);text-decoration:underline;cursor:pointer';
    btn.addEventListener('click', function () { setMode(!backup, true); });
    f.addEventListener('input', onInput);
    p.row.appendChild(hint);
    p.row.appendChild(btn);
    apply(p);
    return true;
  }

  // Neue Anmeldung (Abmelden, Sitzungsende) beginnt wieder im normalen Modus.
  function wrapShowLogin() {
    var original = window.showLogin;
    if (typeof original !== 'function' || original.__backupCode) return;
    var wrapped = function () {
      var out = original.apply(this, arguments);
      setMode(false, false);
      return out;
    };
    wrapped.__backupCode = true;
    window.showLogin = wrapped;
  }

  function start() { install(); wrapShowLogin(); }

  window.AresTwofaLoginBackup = { setMode: setMode, BACKUP_LENGTH: BACKUP_LENGTH };
  start();
  if (typeof document.addEventListener === 'function') document.addEventListener('DOMContentLoaded', start);
})();
