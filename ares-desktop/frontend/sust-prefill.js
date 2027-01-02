/*
 * H-299 P5 (Owner-Test 21.12.2026): "Nachhaltigkeitspräferenzen speichert nicht".
 *
 * Befund: Der Server speichert (neue Version je Speichern), aber die Karte
 * zeichnete nach dem Speichern und nach jedem Neuladen den Fragebogen LEER --
 * die gespeicherte Antwort stand nur im grauen Ergebnisfeld. Der Berater sah
 * "Ja / Nicht relevant" ohne Auswahl und speicherte erneut (Tester: Version 3).
 *
 * Fix: Nach jedem Zeichnen der Karte (sustRender) traegt dieses Modul die
 * gespeicherten Antworten der aktuellen Version des GLEICHEN Mandats ein
 * (Frage 1, Merkmal, Ausschluesse, Verzicht, Kenntnisnahme, Kanal). Die
 * Bestaetigung der Kundin bzw. des Kunden wird bewusst nicht vorbelegt: eine
 * neue Fassung braucht eine neue Bestaetigung. Programmatisch gesetzt (keine
 * Eingabe-Ereignisse) -> gilt nicht als ungesicherte Aenderung (H9/H11).
 * Nachgeladen aus desktop-api.js; sustainability-preferences.js unveraendert.
 */
(function () {
  'use strict';
  if (typeof document === 'undefined' || typeof window === 'undefined') return;
  if (window.AresSustPrefill) return;

  function byId(id) { return document.getElementById(id); }
  function check(id) { var el = byId(id); if (el) el.checked = true; return !!el; }

  function prefill() {
    if (typeof SUST === 'undefined' || !SUST || !SUST.state) return false;
    var cur = SUST.state.current;
    var mid = typeof sustMandateId === 'function' ? sustMandateId() : null;
    if (!cur || !mid || String(SUST.mandateId || '') !== String(mid) || String(cur.mandate_id || mid) !== String(mid)) return false;
    var q1 = cur.response_status === 'declined' ? 'declined' : cur.esg_relevance;
    if (!q1 || !check('sust-q1-' + q1)) return false;
    if (q1 === 'yes') {
      if (cur.esg_characteristic) check('sust-q2-' + cur.esg_characteristic);
      (cur.exclusions || []).forEach(function (k) { check('sust-excl-' + k); });
      if (cur.preference_waived) check('sust-waiver');
      if (cur.information_acknowledged) check('sust-info');
    }
    var ch = byId('sust-channel');
    if (ch && cur.capture_channel) ch.value = cur.capture_channel;
    if (typeof sustSyncVisibility === 'function') sustSyncVisibility();
    if (typeof sustApplyExclusionOptions === 'function' && typeof sustExclusionOptions === 'function') {
      sustApplyExclusionOptions(sustExclusionOptions());
    }
    var save = byId('btn-sust-save');
    if (save && !byId('sust-saved-note')) {
      var note = document.createElement('div');
      note.id = 'sust-saved-note';
      note.setAttribute('role', 'status');
      note.style.cssText = 'font-size:12px;color:var(--n7);margin-top:8px';
      note.textContent = 'Gespeichert (Version ' + String(cur.sequence_no || '') + '): die Antworten oben sind eingetragen. '
        + 'Für eine neue Fassung Antworten ändern und die Bestätigung der Kundin bzw. des Kunden erneut dokumentieren.';
      var row = save.parentNode;
      if (row && row.parentNode) row.parentNode.insertBefore(note, row.nextSibling);
    }
    var card = byId('sust-card');
    if (card) card.setAttribute('data-sust-prefilled', String(cur.sequence_no || ''));
    return true;
  }

  function install() {
    var original = window.sustRender;
    if (typeof original !== 'function' || original.__h299p5) return false;
    var wrapped = function () {
      var out = original.apply(this, arguments);
      try { prefill(); } catch (e) { /* Anzeige darf das Speichern nie blockieren */ }
      return out;
    };
    wrapped.__h299p5 = true;
    window.sustRender = wrapped;
    // Karte bereits gezeichnet (Modul spaet geladen): jetzt nachtragen.
    try { prefill(); } catch (e) { /* noch nicht geladen */ }
    return true;
  }

  window.AresSustPrefill = { prefill: prefill };
  if (!install()) {
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', install);
    setTimeout(install, 1500);
  }
})();
