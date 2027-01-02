// H-283 UX-01: In den Stammdaten ist "keine Antwort" keine Verneinung.
//
// Die Karte "Anlagepraeferenzen" zeigte bisher nur die technischen
// Strategie-Voreinstellungen der Asset Allokation (u. a. "Keine ESG-
// Praeferenz" als Filter-Default), obwohl der Kunde die Nachhaltigkeitsfrage
// noch gar nicht beantwortet hatte. Dieses Modul zeigt die mandatsgebundene
// Kundenantwort (GET /mandates/{id}/sustainability-preferences, dieselbe
// Quelle wie Schritt 4) getrennt davon und beschriftet die Voreinstellungen
// als solche. Zustaende: wird geladen / nicht verfuegbar (erneut laden) /
// noch nicht erhoben (-> Risikoprofil) / Keine Angabe / Nicht relevant /
// Relevant, dazu veraltet bzw. nicht lesbar vom Server.
//
// Nur lesend: keine Schreibaufrufe, keine Erhebung, keine Aenderung am
// Fragebogen. Mandatswechsel: jede Antwort ist an Mandat und Ladezaehler
// gebunden; eine verspaetete Antwort eines anderen Mandats verfaellt.
(function () {
  'use strict';
  if (typeof document === 'undefined' || typeof window === 'undefined') return;

  var ANSWER_LABELS = {
    no_preference: 'Nicht relevant',
    declined: 'Keine Angabe',
    preference_stated: 'Relevant',
    waiver_documented: 'Relevant · Verzicht dokumentiert (Anlageberatung)'
  };
  var PRESET_LABEL = 'Strategie-Voreinstellungen (Asset Allokation, Schritt 5)';
  var view = { seq: 0, mid: null, status: 'idle', state: null };

  function byId(id) { return document.getElementById(id); }
  function activeMid() {
    try { return typeof getActiveMandateId === 'function' ? (getActiveMandateId() || null) : null; } catch (e) { return null; }
  }
  function isReal(mid) {
    return !!mid && !(typeof isDemoMandateId === 'function' && isDemoMandateId(mid));
  }
  function make(tag, text, css) {
    var el = document.createElement(tag);
    if (text != null) el.textContent = text;
    if (css) el.style.cssText = css;
    return el;
  }
  function actionButton(label, onClick) {
    var b = make('button', label);
    b.type = 'button';
    b.className = 'btn btn-sm';
    b.addEventListener('click', onClick);
    return b;
  }

  function ensureSlots() {
    var chips = byId('sd-pref-summary');
    if (!chips || !chips.parentNode) return null;
    var box = byId('sd-esg-answer');
    if (!box) {
      box = make('div', null, 'display:flex;flex-wrap:wrap;align-items:center;gap:6px 8px;margin-bottom:10px;'
        + 'padding-bottom:10px;border-bottom:1px solid var(--b1);font-size:12px;color:var(--n7)');
      box.id = 'sd-esg-answer';
      box.setAttribute('role', 'status');
      box.setAttribute('aria-live', 'polite');
      chips.parentNode.insertBefore(box, chips);
    }
    if (!byId('sd-pref-preset-label')) {
      var label = make('div', PRESET_LABEL, 'font-size:12px;font-weight:600;color:var(--n6);margin-bottom:6px');
      label.id = 'sd-pref-preset-label';
      chips.parentNode.insertBefore(label, chips);
      chips.setAttribute('role', 'group');
      chips.setAttribute('aria-labelledby', 'sd-pref-preset-label');
    }
    return box;
  }

  function toRiskProfile() {
    if (typeof go === 'function') go('rp');
  }

  function render() {
    var box = ensureSlots();
    if (!box) return;
    var mid = activeMid();
    while (box.firstChild) box.removeChild(box.firstChild);
    box.appendChild(make('span', 'Nachhaltigkeit – Kundenantwort (Risikoprofil, Schritt 4):', 'font-weight:600;color:var(--n6)'));
    var value = make('strong', '', 'color:var(--n8)');
    value.id = 'sd-esg-answer-value';
    box.appendChild(value);
    var state = 'none';
    if (!isReal(mid)) {
      value.textContent = '—';
    } else if (view.mid !== String(mid) || view.status === 'loading' || view.status === 'idle') {
      state = 'loading';
      value.textContent = 'Wird geladen …';
    } else if (view.status === 'error') {
      state = 'error';
      value.textContent = 'Nicht verfügbar';
      box.appendChild(actionButton('Erneut laden', function () { load(activeMid()); }));
    } else {
      var st = view.state || {};
      var answer = st.answer_state || (st.current ? '' : 'unanswered');
      if (answer === 'unanswered' || !st.current) {
        state = 'unanswered';
        value.textContent = 'Noch nicht erhoben';
        box.appendChild(actionButton('Zum Risikoprofil', toRiskProfile));
      } else {
        state = answer;
        value.textContent = ANSWER_LABELS[answer] || st.state_label || '—';
        if (st.state === 'stale' || st.state === 'unreadable') {
          state = st.state;
          box.appendChild(make('span', st.state_label || '', 'color:var(--neg)'));
          box.appendChild(actionButton('Zum Risikoprofil', toRiskProfile));
        }
      }
    }
    box.dataset.state = state;
  }

  // Liest die Antwort fuer genau dieses Mandat. Spaete Antworten verfallen,
  // sobald ein neuer Ladevorgang oder ein Mandatswechsel dazwischen lag.
  function load(mid) {
    var seq = ++view.seq;
    view.mid = mid ? String(mid) : null;
    view.state = null;
    view.status = 'loading';
    render();
    if (!isReal(mid) || typeof API === 'undefined' || !API) return Promise.resolve(null);
    return Promise.resolve().then(function () {
      return API.get('/mandates/' + encodeURIComponent(mid) + '/sustainability-preferences');
    }).then(function (state) {
      if (seq !== view.seq || String(activeMid() || '') !== String(mid)) return null;
      view.status = 'ok';
      view.state = state || null;
      render();
      return state;
    }, function () {
      if (seq !== view.seq || String(activeMid() || '') !== String(mid)) return null;
      view.status = 'error';
      view.state = null;
      render();
      return null;
    });
  }

  function reset() {
    view.seq++;
    view.mid = null;
    view.state = null;
    view.status = 'idle';
    render();
  }

  // Nach der Anzeige der Voreinstellungen: Antwort des aktiven Mandats laden,
  // wenn sie noch nicht (oder fuer ein anderes Mandat) geladen ist.
  function syncForActiveMandate() {
    var mid = activeMid();
    if (isReal(mid) && (view.mid !== String(mid) || view.status === 'idle')) load(mid);
    else render();
  }

  function wrap(name, make) {
    var orig = window[name];
    if (typeof orig !== 'function' || orig.__esgAnswerHooked) return false;
    var w = make(orig);
    w.__esgAnswerHooked = true;
    window[name] = w;
    return true;
  }

  function install() {
    wrap('renderAllocationPreferenceSummary', function (orig) {
      return function () {
        var r = orig.apply(this, arguments);
        try { syncForActiveMandate(); } catch (e) {}
        return r;
      };
    });
    wrap('aresResetMandateView', function (orig) {
      return function () {
        var r = orig.apply(this, arguments);
        try { reset(); } catch (e) {}
        return r;
      };
    });
    wrap('loadClientById', function (orig) {
      return function () {
        var r = orig.apply(this, arguments);
        Promise.resolve(r).then(function () { syncForActiveMandate(); }, function () {});
        return r;
      };
    });
    // Schritt 1 erneut geoeffnet: frisch lesen (die Antwort kann in Schritt 4
    // inzwischen gespeichert worden sein).
    wrap('go', function (orig) {
      return function (page) {
        var r = orig.apply(this, arguments);
        if (page === 'sd') { try { var mid = activeMid(); if (isReal(mid)) load(mid); else render(); } catch (e) {} }
        return r;
      };
    });
    wrap('sustSave', function (orig) {
      return function () {
        var mid = activeMid();
        var r = orig.apply(this, arguments);
        Promise.resolve(r).then(function (state) {
          if (state && isReal(mid) && String(activeMid() || '') === String(mid)) load(mid);
        }, function () {});
        return r;
      };
    });
    syncForActiveMandate();
  }

  window.AresEsgAnswerSummary = {
    ANSWER_LABELS: ANSWER_LABELS,
    PRESET_LABEL: PRESET_LABEL,
    reload: function () { return load(activeMid()); },
    viewState: function () { return { mid: view.mid, status: view.status, seq: view.seq }; }
  };

  // Nach allen DOMContentLoaded-Haken der anderen Module installieren, damit
  // diese Huelle aussen liegt (Reihenfolge der nachgeladenen Skripte ist frei).
  function start() { setTimeout(install, 0); }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
  else start();
})();
