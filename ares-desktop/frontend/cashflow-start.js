/*
 * H-299 P2 (Owner-Test 21.12.2026): Startdatum der Cashflow-Erfassung.
 * Reine Darstellung/Eingabehilfe, nachgeladen aus desktop-api.js (Monolith-
 * Budget unveraendert). Entscheid (Begruendung im PR):
 *
 *  - Neuer laufender Cashflow: Start ist mit dem laufenden Monat vorbelegt.
 *  - Ein Start in der Vergangenheit bleibt erlaubt (Dokumentation "Lohn seit
 *    2015", Zahlungsrhythmus z. B. Bonus jeweils im Maerz) und heisst
 *    "läuft bereits". Gerechnet wird ab dem Bewertungsstichtag: Zahlungen vor
 *    heute stecken im heutigen Vermoegen (Engine: K-03, nur Termine ab Stichtag).
 *  - Ein EINMALIGER Betrag mit Datum vor heute ist bereits geflossen: neu nicht
 *    erfassbar (Rueckmeldung in der Maske); bestehende heissen "bereits erfolgt".
 */
(function () {
  'use strict';
  if (typeof document === 'undefined' || typeof window === 'undefined') return;
  if (window.AresCashflowStart) return;

  var auto = { value: '', cleared: false }; // vom Modul gesetzte Vorbelegung (nur neue Erfassung)

  function pad(n) { return (n < 10 ? '0' : '') + n; }
  function today() { var d = new Date(); return d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate()); }
  function monthStart() { return today().slice(0, 8) + '01'; }
  function iso(v) { var s = String(v || '').trim().slice(0, 10); return /^\d{4}-\d{2}-\d{2}$/.test(s) ? s : ''; }
  function swiss(d) { return d ? d.slice(8, 10) + '.' + d.slice(5, 7) + '.' + d.slice(0, 4) : ''; }
  function val(id) { var el = document.getElementById(id); return el ? String(el.value || '') : ''; }
  function oneOff(freq) { return typeof isOneOffCashflow === 'function' ? isOneOffCashflow(freq) : /einmal/i.test(String(freq || '')); }
  function isNew() { return typeof currentCashflowEditId === 'undefined' || !currentCashflowEditId; }
  function setStart(v) { if (typeof setInputValue === 'function') setInputValue('acf-valid-from', v); }

  // Hinweis unter den Datumsfeldern (ein Element, vom Modul verwaltet).
  function note(text, warn) {
    var hint = document.getElementById('acf-date-hint');
    if (!hint || !hint.parentNode) return;
    var el = document.getElementById('acf-start-note');
    if (!el) {
      el = document.createElement('div');
      el.id = 'acf-start-note';
      el.setAttribute('role', 'status');
      hint.parentNode.insertBefore(el, hint.nextSibling);
    }
    el.textContent = text || '';
    el.hidden = !text;
    el.setAttribute('data-start-state', !text ? '' : (warn ? 'past-one-off' : 'running'));
    el.style.cssText = 'font-size:12px;margin-top:4px;padding:6px 8px;border-radius:var(--r);'
      + (warn ? 'background:var(--neg-lt);color:var(--neg)' : 'background:var(--bg);color:var(--n7)');
  }

  function pastOneOffText() {
    return 'Datum liegt in der Vergangenheit: Der Betrag ist bereits geflossen und im heutigen Vermögen enthalten. '
      + 'Bitte nicht als Cashflow erfassen (zählt nicht mehr in der Berechnung).';
  }

  function evaluate() {
    var freq = val('acf-freq');
    var start = iso(val('acf-valid-from'));
    var now = today();
    if (oneOff(freq)) {
      if (auto.value && start === auto.value && isNew()) { setStart(''); start = ''; auto.cleared = true; }
      var precision = val('acf-timing-precision');
      var month = String(val('acf-valid-month') || '').slice(0, 7);
      var past = precision === 'month' ? (month && month < now.slice(0, 7)) : (start && start < now);
      note(past ? pastOneOffText() : '', true);
      return past ? 'past-one-off' : '';
    }
    if (!start && auto.cleared && isNew()) { setStart(auto.value); start = auto.value; }
    auto.cleared = false;
    if (start && start < monthStart()) {
      note('Läuft bereits (seit ' + swiss(start) + ') – Berechnung ab heute. Zahlungen vor heute stecken im heutigen '
        + 'Vermögen und werden nicht nochmals gerechnet; das Startdatum dient der Dokumentation und dem Zahlungsrhythmus.', false);
      return 'running';
    }
    note('', false);
    return '';
  }

  function wrap(name, after) {
    var original = window[name];
    if (typeof original !== 'function' || original.__h299p2) return false;
    var wrapped = function () {
      var out = original.apply(this, arguments);
      return after(out, arguments);
    };
    wrapped.__h299p2 = true;
    window[name] = wrapped;
    return true;
  }

  function install() {
    wrap('resetCashflowModal', function (out) {
      auto.value = monthStart();
      auto.cleared = false;
      setStart(auto.value);
      evaluate();
      return out;
    });
    wrap('syncCashflowModalState', function (out) { evaluate(); return out; });
    var save = window.saveCashflow;
    if (typeof save === 'function' && !save.__h299p2) {
      var guarded = function () {
        if (isNew() && evaluate() === 'past-one-off') {
          var btn = document.getElementById('btn-acf-save');
          if (typeof showModalFeedback === 'function') showModalFeedback('acf-error', btn, 'Nicht gespeichert: einmaliger Betrag mit Datum vor heute.', true);
          return Promise.resolve();
        }
        return save.apply(this, arguments);
      };
      guarded.__h299p2 = true;
      window.saveCashflow = guarded;
    }
    wrap('cashflowTimingLabel', function (out, args) {
      var cf = args[0] || {};
      var start = iso(cf.valid_from), end = iso(cf.valid_until), now = today();
      var text = String(out == null ? '' : out);
      if (oneOff(cf.frequency)) {
        var d = start || end;
        return d && d < now ? text + ' · bereits erfolgt (im heutigen Vermögen enthalten)' : text;
      }
      if (start && start < monthStart()) {
        var from = 'ab ' + swiss(start);
        var repl = 'läuft bereits (seit ' + swiss(start) + ')';
        return text.indexOf(from) >= 0 ? text.replace(from, repl) : text + ' · ' + repl;
      }
      return text;
    });
    // Datumsfelder melden Aenderungen nicht immer ueber syncCashflowModalState.
    var form = document.getElementById('m-acf');
    if (form && !form.__h299p2) {
      form.__h299p2 = true;
      form.addEventListener('change', function () { setTimeout(evaluate, 0); });
    }
  }

  window.AresCashflowStart = { evaluate: evaluate, today: today };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', install); else install();
  // Monolith-Teile laden vor diesem Modul; spaet geladene Teile erneut versuchen.
  setTimeout(install, 1500);
})();
