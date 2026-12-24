/*
 * H-215 (Funktions-Sweep): "Vertretung erfassen" schickte ein leeres oder
 * unvollstaendiges Formular an den Server; die Antwort war eine englische
 * Pruefmeldung (422). Dieses Modul prueft vorab mit denselben Regeln wie
 * schemas/clients.py ClientRepresentationCreate und nennt die fehlenden
 * Felder auf Deutsch, mit den Beschriftungen des Formulars. Erst ein
 * vollstaendiges Formular geht an createRepresentation() (client-compliance.js).
 */
(function () {
  'use strict';
  if (typeof window === 'undefined' || typeof document === 'undefined') return;

  function val(id) { var el = document.getElementById(id); return el ? String(el.value || '').trim() : ''; }

  function representationProblems() {
    var type = val('rep-type'), missing = [];
    if (!type) missing.push('Art');
    if (val('rep-name').length < 2) missing.push('Person (bevollmächtigt / Beistand / Mitinhaber)');
    if (val('rep-scope').length < 2) missing.push('Umfang');
    if (val('rep-evidence').length < 2) missing.push('Beleg');
    if ((type === 'vorsorgeauftrag' || type === 'beistandschaft') && !val('rep-from')) missing.push('Wirksam ab');
    if (type === 'gemeinschaftsdepot' && !val('rep-disposal')) missing.push('Verfügung');
    if (type && type !== 'gemeinschaftsdepot' && val('rep-disposal')) missing.push('Verfügung leeren (nur beim Gemeinschaftsdepot)');
    return missing;
  }

  function wrap() {
    var original = window.createRepresentation;
    if (typeof original !== 'function' || original.__formChecked) return false;
    var checked = function () {
      var missing = representationProblems();
      if (missing.length) {
        var msg = 'Bitte ergänzen: ' + missing.join(', ') + '.';
        if (typeof showAppError === 'function') showAppError(msg);
        else if (typeof showAppNotice === 'function') showAppNotice({level: 'error', message: msg});
        return undefined;
      }
      return original.apply(this, arguments);
    };
    checked.__formChecked = true;
    window.createRepresentation = checked;
    return true;
  }

  window.aresRepresentationProblems = representationProblems;
  if (!wrap() && typeof document.addEventListener === 'function') document.addEventListener('DOMContentLoaded', wrap);
})();
