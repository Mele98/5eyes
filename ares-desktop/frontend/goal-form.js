/*
 * H-299 P4 (Owner-Test 21.12.2026): Zielerfassung kundenfreundlich.
 * Reine Darstellung, nachgeladen aus desktop-api.js (Monolith-Budget
 * unveraendert). Gespeichert wird unveraendert ueber saveGoal()
 * (goal-review-runtime.js) aus dem bestehenden Feld #nz-probability.
 *
 * Eintrittswahrscheinlichkeit (goals.probability_pct): Wahrscheinlichkeit,
 * dass das Ziel ueberhaupt eintritt (bedingtes Ziel). Die Engine plant den
 * Betrag anteilig ein (Liability = Betrag x probability_pct/100, Solver,
 * Reporting und Reserve gleich: services/cashflow_timeline.py,
 * services/optimizer/goal_liabilities.py, services/portfolio_engine_reserve.py).
 * Sie ist NICHT die geforderte Erfolgswahrscheinlichkeit
 * (success_probability_min_x100, eigenes Feld "fuer Fachleute").
 *
 * Statt einer Prozentzahl fragt die Maske "Ist das Ziel sicher?" mit fester
 * Zuordnung (dokumentiert, nicht frei):
 *   sicher         -> 100 %  (Standard, "sicher geplant")
 *   wahrscheinlich ->  75 %
 *   möglich        ->  50 %
 * Ein bestehender anderer Wert (z. B. 30 %) bleibt als "individuell (30 %)"
 * erhalten und wird nie still umgeschrieben.
 */
(function () {
  'use strict';
  if (typeof document === 'undefined' || typeof window === 'undefined') return;
  if (window.AresGoalForm) return;

  var CERTAINTY = [
    { key: 'sicher', pct: 100, label: 'Sicher – fest geplant' },
    { key: 'wahrscheinlich', pct: 75, label: 'Wahrscheinlich – zu 75 % eingeplant' },
    { key: 'moeglich', pct: 50, label: 'Möglich – zu 50 % eingeplant' }
  ];
  var SECTIONS = [
    ['nz-label-field', 'Ziel'],
    ['nz-type-field', 'Art und Priorität'],
    ['nz-target-amount-field', 'Betrag und Zeitpunkt'],
    ['nz-probability-row', 'Sicherheit']
  ];

  function byId(id) { return document.getElementById(id); }
  function el(tag, text, css) {
    var n = document.createElement(tag);
    if (text != null) n.textContent = text;
    if (css) n.style.cssText = css;
    return n;
  }
  function pctInput() { return byId('nz-probability'); }
  function currentPct() {
    var raw = parseInt(String((pctInput() || {}).value || ''), 10);
    return isFinite(raw) ? Math.max(0, Math.min(100, raw)) : 100;
  }

  function syncSelectFromInput() {
    var sel = byId('nz-certainty');
    if (!sel) return;
    var pct = currentPct();
    var custom = byId('nz-certainty-custom');
    var match = CERTAINTY.filter(function (c) { return c.pct === pct; })[0];
    if (match) {
      if (custom) custom.hidden = true;
      sel.value = match.key;
    } else {
      if (!custom) {
        custom = el('option');
        custom.id = 'nz-certainty-custom';
        custom.value = 'custom';
        sel.appendChild(custom);
      }
      custom.hidden = false;
      custom.textContent = 'Individuell – zu ' + pct + ' % eingeplant';
      sel.value = 'custom';
    }
    sel.setAttribute('data-pct', String(pct));
  }

  function onSelect() {
    var sel = byId('nz-certainty');
    var c = CERTAINTY.filter(function (x) { return x.key === sel.value; })[0];
    if (c && pctInput()) pctInput().value = String(c.pct);
    syncSelectFromInput();
  }

  function buildCertainty() {
    var row = byId('nz-probability-row');
    var input = pctInput();
    if (!row || !input || byId('nz-certainty')) return;
    var oldField = input.closest ? input.closest('.fg') : input.parentNode;
    if (oldField) oldField.hidden = true;
    var fg = el('div');
    fg.className = 'fg';
    fg.id = 'nz-certainty-field';
    var label = el('label', 'Ist das Ziel sicher?');
    label.className = 'fl';
    label.setAttribute('for', 'nz-certainty');
    var sel = el('select');
    sel.className = 'fsel';
    sel.id = 'nz-certainty';
    CERTAINTY.forEach(function (c) {
      var o = el('option', c.label);
      o.value = c.key;
      sel.appendChild(o);
    });
    sel.addEventListener('change', onSelect);
    var help = el('div', 'Sicher = das Ziel ist fest geplant. Bei einem unsicheren Ziel (z. B. Ferienhaus «vielleicht») '
      + 'plant Ares den Betrag nur anteilig ein.', 'font-size:12px;color:var(--n5);margin-top:2px;line-height:1.45');
    help.id = 'nz-certainty-help';
    sel.setAttribute('aria-describedby', 'nz-certainty-help');
    fg.appendChild(label);
    fg.appendChild(sel);
    fg.appendChild(help);
    row.insertBefore(fg, row.firstChild);
  }

  function buildSections() {
    SECTIONS.forEach(function (s, i) {
      var anchor = byId(s[0]);
      if (!anchor) return;
      var row = anchor.classList && anchor.classList.contains('frow') ? anchor : (anchor.closest ? anchor.closest('.frow') : null);
      if (!row || !row.parentNode || byId('nz-section-' + i)) return;
      var h = el('div', s[1], 'font-size:12px;font-weight:700;letter-spacing:0.06em;text-transform:uppercase;color:var(--n6);'
        + 'margin:' + (i ? '14px' : '0') + ' 0 6px;padding-bottom:4px;border-bottom:1px solid var(--b1)');
      h.id = 'nz-section-' + i;
      h.className = 'nz-section';
      h.setAttribute('role', 'heading');
      h.setAttribute('aria-level', '3');
      row.parentNode.insertBefore(h, row);
    });
  }

  function helper(anchorId, id, text) {
    var field = byId(anchorId);
    if (!field || byId(id)) return;
    var h = el('div', text, 'font-size:12px;color:var(--n5);margin-top:3px;line-height:1.45');
    h.id = id;
    field.appendChild(h);
  }

  function clarify() {
    var prio = byId('nz-priority-rank-field');
    var prioLabel = prio ? prio.querySelector('label.fl') : null;
    if (prioLabel) prioLabel.textContent = 'Priorität';
    helper('nz-scope-field', 'nz-scope-help', 'Aus welchem Vermögen das Ziel finanziert wird.');
    var adv = byId('nz-success-prob-field');
    var sum = adv ? adv.querySelector('summary') : null;
    if (sum) sum.textContent = 'Für Fachleute: geforderte Erfolgswahrscheinlichkeit';
    var min = byId('nz-success-prob-min');
    if (min) min.setAttribute('placeholder', 'leer = Standard (80 %, Renditeziel 50 %)');
    var minHelp = min && min.parentNode ? min.parentNode.querySelector('div') : null;
    if (minHelp) minHelp.textContent = 'Leer lassen = methodischer Standard. Mit welcher Wahrscheinlichkeit das Ziel in der '
      + 'Optimierung mindestens erreicht werden soll – nicht zu verwechseln mit «Ist das Ziel sicher?».';
  }

  function enhance() {
    if (!byId('m-nz')) return false;
    buildSections();
    buildCertainty();
    clarify();
    syncSelectFromInput();
    return true;
  }

  function wrap(name) {
    var original = window[name];
    if (typeof original !== 'function' || original.__h299p4) return;
    var wrapped = function () {
      var out = original.apply(this, arguments);
      if (out && typeof out.then === 'function') {
        return out.then(function (r) { enhance(); return r; });
      }
      enhance();
      return out;
    };
    wrapped.__h299p4 = true;
    window[name] = wrapped;
  }

  function install() {
    enhance();
    wrap('resetGoalModal');
    wrap('openGoalEditor');
  }

  window.AresGoalForm = { enhance: enhance, CERTAINTY: CERTAINTY };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', install); else install();
  setTimeout(install, 1500);
})();
