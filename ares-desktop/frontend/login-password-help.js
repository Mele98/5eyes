/*
 * K-44 / UX-03: "Passwort vergessen?" als eigene Ansicht IN der Anmeldung.
 *
 * Vorher oeffnete der Link den Standarddialog #m-reset (Ebene 500) hinter der
 * Anmeldung (#login-overlay, Ebene 9999): das Feld war sichtbar im DOM, aber
 * nicht anklickbar. Statt alle Dialoge global anzuheben, ersetzt dieses Modul
 * im Anmeldefeld die Anmeldemaske durch die Passwort-Hilfe (gleiche Karte,
 * gleiche Ebene) mit "Zurück zur Anmeldung".
 *
 * Bedienung: Fokus ins Feld; Tab bleibt in der Ansicht; Escape und "Zurück"
 * geben den Fokus an den ausloesenden Link zurueck; leere Eingabe erklaert den
 * Fehler; pro Absenden genau eine Anfrage. Die Antwort bleibt neutral (kein
 * Hinweis, ob ein Konto existiert). Der Ruecksetz-Link aus der E-Mail
 * (?reset=...) laeuft unveraendert ueber #m-reset.
 * Aufbau nur ueber createElement/textContent (keine HTML-Einfuegestelle).
 * ``API`` ist die globale const-Bindung aus ares.html (kein window-Feld).
 */
/* global API */
(function () {
  'use strict';
  if (typeof window === 'undefined' || typeof document === 'undefined') return;
  if (window.AresLoginPasswordHelp) return;

  var PANEL_ID = 'login-help-panel';
  var FIELD_ID = 'login-help-ident';
  var MSG_ID = 'login-help-msg';
  var GENERIC = 'Falls ein Konto existiert, wurde eine Reset-Anleitung an die hinterlegte E-Mail gesendet.';
  var EMPTY = 'Bitte Benutzername oder E-Mail eingeben.';
  var trigger = null;
  var busy = false;

  function byId(id) { return document.getElementById(id); }

  function el(tag, props, style) {
    var node = document.createElement(tag);
    // K-42 (A-5): feste Eigenschaften statt node[k] = props[k] -- kein berechneter
    // Schluessel, ueber den ein Handler (onclick usw.) gesetzt werden koennte.
    props = props || {};
    if (props.id != null) node.id = props.id;
    if (props.textContent != null) node.textContent = props.textContent;
    if (props.type != null) node.type = props.type;
    if (props.placeholder != null) node.placeholder = props.placeholder;
    if (props.autocomplete != null) node.autocomplete = props.autocomplete;
    if (props.noValidate != null) node.noValidate = props.noValidate;
    if (style) node.style.cssText = style;
    return node;
  }

  function findTrigger() {
    var links = document.querySelectorAll('#login-panel a');
    for (var i = 0; i < links.length; i++) {
      if (String(links[i].getAttribute('x-click') || '').indexOf('openResetRequest') === 0) return links[i];
    }
    return null;
  }

  function setMsg(text, isError) {
    var msg = byId(MSG_ID), field = byId(FIELD_ID);
    if (msg) {
      msg.textContent = text || '';
      msg.style.color = isError ? 'var(--neg)' : 'var(--pos)';
    }
    if (field) field.setAttribute('aria-invalid', isError ? 'true' : 'false');
  }

  function build() {
    var existing = byId(PANEL_ID);
    if (existing) return existing;
    var login = byId('login-panel');
    if (!login || !login.parentNode) return null;
    var panel = el('div', { id: PANEL_ID }, 'display:none');
    panel.setAttribute('role', 'region');
    panel.setAttribute('aria-labelledby', 'login-help-title');
    var title = el('div', { id: 'login-help-title', textContent: 'Passwort zurücksetzen' },
      'font-size:14px;font-weight:600;color:var(--n8);margin-bottom:8px');
    var intro = el('div', { id: 'login-help-intro', textContent: 'Geben Sie Ihren Benutzernamen oder Ihre E-Mail-Adresse ein. Falls ein Konto existiert, senden wir einen Link zum Zurücksetzen (gültig 2 Stunden).' },
      'font-size:12px;color:var(--text-body);line-height:1.6;margin-bottom:14px');
    var form = el('form', { noValidate: true });
    form.setAttribute('novalidate', '');
    var label = el('label', { textContent: 'Benutzername oder E-Mail' },
      'font-size:12px;color:var(--text-body);display:block;margin-bottom:4px');
    label.setAttribute('for', FIELD_ID);
    var field = el('input', { id: FIELD_ID, type: 'text', placeholder: 'Benutzername oder E-Mail', autocomplete: 'username' },
      'width:100%;box-sizing:border-box;background:var(--bg2);border:1px solid var(--b1);border-radius:6px;padding:9px 12px;color:var(--n8);font-size:13px;margin-bottom:6px');
    field.setAttribute('aria-describedby', 'login-help-intro ' + MSG_ID);
    field.setAttribute('aria-invalid', 'false');
    var msg = el('div', { id: MSG_ID }, 'font-size:12px;min-height:16px;line-height:1.5;margin-bottom:10px');
    msg.setAttribute('role', 'status');
    msg.setAttribute('aria-live', 'polite');
    var submit = el('button', { type: 'submit', textContent: 'Link anfordern' },
      'width:100%;background:var(--chrome-n8);color:#fff;border:none;border-radius:6px;padding:10px;font-size:13px;font-weight:600;cursor:pointer');
    var back = el('button', { type: 'button', textContent: 'Zurück zur Anmeldung' },
      'width:100%;margin-top:10px;background:transparent;color:var(--text-body);border:1px solid var(--b1);border-radius:6px;padding:9px;font-size:12px;cursor:pointer');
    form.appendChild(label);
    form.appendChild(field);
    form.appendChild(msg);
    form.appendChild(submit);
    form.appendChild(back);
    form.addEventListener('submit', function (ev) { ev.preventDefault(); request(); });
    back.addEventListener('click', function () { close(); });
    field.addEventListener('input', function () { if (field.getAttribute('aria-invalid') === 'true') setMsg('', false); });
    panel.addEventListener('keydown', onKeydown);
    panel.appendChild(title);
    panel.appendChild(intro);
    panel.appendChild(form);
    login.parentNode.insertBefore(panel, login.nextSibling);
    return panel;
  }

  function focusables(panel) {
    return Array.prototype.filter.call(panel.querySelectorAll('input,button,a[href],select,textarea'), function (n) {
      return !n.disabled && n.offsetParent !== null;
    });
  }

  function onKeydown(ev) {
    if (ev.key === 'Escape') { ev.preventDefault(); ev.stopPropagation(); close(); return; }
    if (ev.key !== 'Tab') return;
    var list = focusables(ev.currentTarget);
    if (!list.length) return;
    var first = list[0], last = list[list.length - 1], active = document.activeElement;
    if (ev.shiftKey && (active === first || list.indexOf(active) < 0)) { ev.preventDefault(); last.focus(); }
    else if (!ev.shiftKey && (active === last || list.indexOf(active) < 0)) { ev.preventDefault(); first.focus(); }
  }

  function open() {
    var panel = build();
    if (!panel) return;
    var active = document.activeElement;
    trigger = (active && active.tagName === 'A' && byId('login-panel') && byId('login-panel').contains(active)) ? active : findTrigger();
    var login = byId('login-panel');
    if (login) login.style.display = 'none';
    panel.style.display = 'block';
    var field = byId(FIELD_ID);
    var userField = byId('login-username');
    if (field && !field.value && userField && userField.value) field.value = String(userField.value).trim();
    setMsg('', false);
    if (field) field.focus();
  }

  function close() {
    var panel = byId(PANEL_ID);
    if (panel) panel.style.display = 'none';
    var login = byId('login-panel');
    if (login) login.style.display = 'block';
    var target = trigger || findTrigger();
    if (target && typeof target.focus === 'function') target.focus();
  }

  async function request() {
    if (busy) return;
    var field = byId(FIELD_ID);
    var ident = String((field && field.value) || '').trim();
    if (!ident) { setMsg(EMPTY, true); if (field) field.focus(); return; }
    busy = true;
    var submit = field && field.form ? field.form.querySelector('button[type="submit"]') : null;
    if (submit) submit.disabled = true;
    try {
      var payload = ident.indexOf('@') >= 0 ? { email: ident } : { username: ident };
      var res = await API.post('/auth/password-reset/request', payload);
      setMsg((res && res.message) || GENERIC, false);
    } catch (e) {
      setMsg(GENERIC, false);  // neutral: kein Hinweis, ob ein Konto existiert
    } finally {
      busy = false;
      if (submit) submit.disabled = false;
    }
  }

  // Wechselt die Anmeldung in einen anderen Zustand (Anmeldung, Ersteinrichtung),
  // ist die Hilfe-Ansicht zu.
  function wrapOverlayMode() {
    var original = window.setOverlayMode;
    if (typeof original !== 'function' || original.__passwordHelp) return;
    var wrapped = function () {
      var panel = byId(PANEL_ID);
      if (panel) panel.style.display = 'none';
      return original.apply(this, arguments);
    };
    wrapped.__passwordHelp = true;
    window.setOverlayMode = wrapped;
  }

  window.AresLoginPasswordHelp = { open: open, close: close, request: request };
  wrapOverlayMode();
  if (typeof document.addEventListener === 'function') document.addEventListener('DOMContentLoaded', wrapOverlayMode);
})();
