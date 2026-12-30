/**
 * Gebuehrenstaffel-Editor (H-324 P1-1 d, H-314 §2) in der Maske
 * «Gebührenvereinbarung» (sec-fees). Eigenes Modul neben dem Monolithen.
 *
 * - Stufen (bis Betrag + Satz in Basispunkten, letzte Stufe offen), Modus
 *   (je Stufe durchgerechnet / Satz der Stufe auf das ganze Vermoegen),
 *   Mindestgebuehr und Pauschale (bis auf Rappen genau), alle Betraege in der
 *   Waehrung der Staffel (H-329 N1: sie gilt nur fuer Mandate mit derselben
 *   Referenzwaehrung; der Server lehnt sonst ab, ohne Umrechnung).
 * - Pruefung und Rechnung nur auf dem Server (POST /admin/fee-schedule/preview:
 *   dieselbe Regel wie beim Speichern, FEE_SCHEDULE_INVALID; Satz aus
 *   core.fee_schedule). Hier nur Zahlformat und Umrechnung CHF <-> Rappen
 *   ohne Gleitkomma, damit Speichern ohne Aenderung die Staffel bitgleich
 *   zurueckschreibt.
 * - Keine HTML-Senke (nur textContent), keine dynamischen Attributnamen.
 */
(function(){
  'use strict';

  var APPLIES = [['management_fee_bps', 'Vermögensverwaltungsgebühr'], ['default_advisory_fee_bps', 'Beratungsgebühr']];
  var MODES = [['marginal', 'je Stufe durchgerechnet'], ['whole', 'Satz der Stufe auf das ganze Vermögen']];
  var CURRENCIES = ['CHF', 'EUR', 'USD', 'GBP'];
  // invalid: Ablehnungsgrund des Servers zur aktuellen Eingabe (eine Regelquelle).
  var ui = null, timer = null, onChange = function(){}, invalid = '';

  function make(tag, cls, text){
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }
  function input(id, width, mode){
    var n = make('input', 'fi');
    n.id = id; n.type = 'text'; n.inputMode = mode || 'decimal'; n.autocomplete = 'off';
    n.style.width = width || '130px';
    n.addEventListener('input', changed);
    return n;
  }
  function labelled(text, control){
    var w = make('label');
    w.style.cssText = 'display:flex;flex-direction:column;gap:3px;font-size:12px;color:var(--n6)';
    w.appendChild(make('span', null, text));
    w.appendChild(control);
    return w;
  }
  // Betragstext <-> Rappen (Hundertstel), exakt (keine Gleitkommazahl).
  function chfToRappen(raw){
    var s = String(raw == null ? '' : raw).replace(/['\s]/g, '');
    if (s === '') return {empty: true};
    var m = /^(\d{1,11})(?:\.(\d{1,2}))?$/.exec(s);
    if (!m) return {error: 'Beträge als ganze Zahl oder mit höchstens zwei Nachkommastellen.'};
    var cents = m[2] ? (m[2].length === 1 ? m[2] + '0' : m[2]) : '00';
    return {value: Number(m[1]) * 100 + Number(cents)};
  }
  function rappenToChf(r){
    if (r == null) return '';
    var whole = Math.floor(r / 100), rest = r % 100;
    // H-329 N5: mit Tausender-Apostroph wie bei der Eingabe.
    return String(whole).replace(/\B(?=(\d{3})+(?!\d))/g, "'") + (rest ? '.' + (rest < 10 ? '0' : '') + rest : '');
  }
  function bpsOf(raw){
    var s = String(raw == null ? '' : raw).trim();
    if (!/^\d+$/.test(s) || Number(s) > 10000) return {error: 'Sätze in ganzen Basispunkten von 0 bis 10000.'};
    return {value: Number(s)};
  }

  function tierRow(upper, bps){
    var row = make('div');
    row.className = 'fee-sched-tier';
    row.style.cssText = 'display:flex;gap:8px;align-items:flex-end;flex-wrap:wrap';
    var up = input('', '150px'), rate = input('', '90px', 'numeric'), del = make('button', 'btn', 'Stufe entfernen');
    up.setAttribute('aria-label', 'Stufe bis (Betrag)');
    rate.setAttribute('aria-label', 'Satz in Basispunkten');
    up.value = upper == null ? '' : rappenToChf(upper);
    rate.value = bps == null ? '' : String(bps);
    del.type = 'button';
    del.addEventListener('click', function(){ row.parentNode.removeChild(row); relabel(); changed(); });
    row.appendChild(labelled('bis ' + ccy(), up));
    row.appendChild(labelled('Satz (bps)', rate));
    row.appendChild(del);
    row._up = up; row._rate = rate; row._del = del;
    return row;
  }
  function ccy(){ return ui && ui.currency.value ? ui.currency.value : CURRENCIES[0]; }
  function rows(){ return ui ? Array.prototype.slice.call(ui.tiers.querySelectorAll('.fee-sched-tier')) : []; }
  function relabel(){
    var all = rows();
    all.forEach(function(r, i){
      var last = i === all.length - 1;
      r._up.disabled = last;
      if (last) r._up.value = '';
      r._up.parentNode.firstChild.textContent = last ? (all.length > 1 ? 'darüber (offen)' : 'ganzes Vermögen (offen)') : 'bis ' + ccy();
      r._del.disabled = all.length <= 1;
    });
    if (ui) {
      ui.minimumLabel.textContent = 'Mindestgebühr ' + ccy() + ' pro Jahr (leer = keine)';
      ui.flatLabel.textContent = 'Pauschale ' + ccy() + ' pro Jahr (leer = keine)';
      ui.sampleLabel.textContent = 'Vorschau für Vermögen ' + ccy();
    }
  }

  function mount(anchor, changeHook){
    if (!anchor || document.getElementById('fee-schedule')) return;
    onChange = typeof changeHook === 'function' ? changeHook : onChange;
    var box = make('fieldset');
    box.id = 'fee-schedule';
    box.style.cssText = 'border:1px solid var(--b1);border-radius:var(--r);padding:10px 12px;display:grid;gap:8px;font-size:12px';
    box.appendChild(make('legend', null, 'Gebührenstaffel (optional)'));
    var onWrap = make('label'), on = make('input');
    on.type = 'checkbox'; on.id = 'fee-schedule-on';
    onWrap.style.cssText = 'display:flex;gap:8px;align-items:center;cursor:pointer';
    onWrap.appendChild(on);
    onWrap.appendChild(make('span', null, 'Staffel statt eines festen Satzes vereinbaren (mit Mindest- und Pauschalgebühr)'));
    box.appendChild(onWrap);
    var body = make('div');
    body.id = 'fee-schedule-body';
    body.style.cssText = 'display:grid;gap:8px';
    var applies = make('select', 'fi'), mode = make('select', 'fi'), currency = make('select', 'fi');
    applies.id = 'fee-schedule-applies'; mode.id = 'fee-schedule-mode'; currency.id = 'fee-schedule-currency';
    APPLIES.forEach(function(a){ var o = make('option', null, a[1]); o.value = a[0]; applies.appendChild(o); });
    MODES.forEach(function(a){ var o = make('option', null, a[1]); o.value = a[0]; mode.appendChild(o); });
    CURRENCIES.forEach(function(c){ var o = make('option', null, c); o.value = c; currency.appendChild(o); });
    applies.addEventListener('change', changed); mode.addEventListener('change', changed);
    currency.addEventListener('change', function(){ relabel(); changed(); });
    var head = make('div');
    head.style.cssText = 'display:flex;gap:10px;flex-wrap:wrap';
    head.appendChild(labelled('Gilt für', applies));
    head.appendChild(labelled('Modus', mode));
    head.appendChild(labelled('Währung der Beträge (gilt nur für Mandate in dieser Referenzwährung)', currency));
    body.appendChild(head);
    // H-336 e: Grenze sichtbar (Hauspolitik = eine Staffel fuer alle Mandate).
    var scope = make('div', null, 'Mandate in einer anderen Referenzwährung erhalten mit dieser Staffel keinen Kostenausweis; Backtest und Prognose rechnen dort vor Gebühren. Beträge werden nie umgerechnet.');
    scope.id = 'fee-schedule-currency-scope';
    scope.style.cssText = 'font-size:12px;color:var(--n6)';
    body.appendChild(scope);
    var tiers = make('div');
    tiers.id = 'fee-schedule-tiers';
    tiers.style.cssText = 'display:grid;gap:6px';
    body.appendChild(tiers);
    var add = make('button', 'btn', 'Stufe hinzufügen');
    add.type = 'button'; add.id = 'btn-fee-schedule-add';
    add.addEventListener('click', function(){
      var all = rows(), last = all[all.length - 1];
      var row = tierRow(null, last ? Number(last._rate.value) || null : null);
      tiers.insertBefore(row, last || null);
      relabel(); changed();
    });
    var extra = make('div');
    extra.style.cssText = 'display:flex;gap:10px;flex-wrap:wrap;align-items:flex-end';
    var minimum = input('fee-schedule-minimum'), flat = input('fee-schedule-flat'), sample = input('fee-schedule-sample');
    extra.appendChild(add);
    var minimumBox = labelled('', minimum), flatBox = labelled('', flat), sampleBox = labelled('', sample);
    extra.appendChild(minimumBox);
    extra.appendChild(flatBox);
    extra.appendChild(sampleBox);
    body.appendChild(extra);
    var preview = make('div');
    preview.id = 'fee-schedule-preview'; preview.setAttribute('role', 'status');
    body.appendChild(preview);
    box.appendChild(body);
    anchor.parentNode.insertBefore(box, anchor);
    on.addEventListener('change', function(){
      if (on.checked && !rows().length) { tiers.appendChild(tierRow(null, null)); relabel(); }
      changed();
    });
    ui = {box: box, on: on, body: body, applies: applies, mode: mode, currency: currency, tiers: tiers,
      minimum: minimum, flat: flat, sample: sample, preview: preview, original: null,
      minimumLabel: minimumBox.firstChild, flatLabel: flatBox.firstChild, sampleLabel: sampleBox.firstChild};
    sample.value = rappenToChf(100000000);
    fill(null);
  }

  function fill(schedule){
    if (!ui) return;
    invalid = '';
    ui.original = schedule || null;
    while (ui.tiers.firstChild) ui.tiers.removeChild(ui.tiers.firstChild);
    ui.on.checked = !!schedule;
    if (schedule) {
      ui.applies.value = schedule.applies_to;
      ui.mode.value = schedule.mode;
      setCurrency(schedule.currency || CURRENCIES[0]);
      (schedule.tiers || []).forEach(function(t){ ui.tiers.appendChild(tierRow(t[0], t[1])); });
      ui.minimum.value = rappenToChf(schedule.minimum_fee_rappen);
      ui.flat.value = rappenToChf(schedule.flat_fee_rappen);
    } else {
      ui.applies.value = APPLIES[0][0]; ui.mode.value = MODES[0][0]; ui.minimum.value = ''; ui.flat.value = '';
      setCurrency(CURRENCIES[0]);
    }
    relabel();
    refresh(false);
  }

  // Gespeicherte Waehrung immer waehlbar (auch ausserhalb der Kurzliste).
  function setCurrency(code){
    var known = Array.prototype.some.call(ui.currency.options, function(o){ return o.value === code; });
    if (!known) { var o = make('option', null, code); o.value = code; ui.currency.appendChild(o); }
    ui.currency.value = code;
  }
  // {schedule: Objekt | null, errors: [...]} -- null = keine Staffel.
  function read(){
    if (!ui) return {schedule: undefined, errors: []};
    if (!ui.on.checked) return {schedule: null, errors: []};
    var errors = [], tiers = [];
    rows().forEach(function(r, i, all){
      var last = i === all.length - 1, up = last ? {value: null} : chfToRappen(r._up.value), rate = bpsOf(r._rate.value);
      var tag = 'Stufe ' + (i + 1) + ': ';  // H-329 N5: die Meldung nennt die Stufe
      if (up.empty) errors.push(tag + 'jede Stufe ausser der letzten braucht eine Obergrenze.');
      if (up.error) errors.push(tag + up.error);
      if (rate.error) errors.push(tag + rate.error);
      tiers.push([up.value == null ? null : up.value, rate.value]);
    });
    var out = {applies_to: ui.applies.value, currency: ccy(), mode: ui.mode.value, tiers: tiers};
    [['minimum_fee_rappen', ui.minimum, 'Mindestgebühr: '], ['flat_fee_rappen', ui.flat, 'Pauschale: ']].forEach(function(p){
      var v = chfToRappen(p[1].value);
      if (v.error) errors.push(p[2] + v.error);
      out[p[0]] = v.empty ? null : v.value;
    });
    return {schedule: out, errors: errors.filter(function(e, i, a){ return a.indexOf(e) === i; })};
  }
  function appliesTo(){ return ui && ui.on.checked ? ui.applies.value : null; }

  function changed(){ invalid = ''; refresh(true); onChange(); }
  function refresh(debounce){
    if (!ui) return;
    ui.body.style.display = ui.on.checked ? 'grid' : 'none';
    clearTimeout(timer);
    if (!ui.on.checked) { ui.preview.textContent = ''; return; }
    timer = setTimeout(runPreview, debounce ? 250 : 0);
  }
  function show(lines, bad){
    ui.preview.textContent = '';
    lines.forEach(function(t){ var d = make('div', null, t); ui.preview.appendChild(d); });
    ui.preview.style.color = bad ? 'var(--neg)' : 'var(--n6)';
  }
  async function runPreview(){
    var r = read(), sample = chfToRappen(ui.sample.value);
    if (r.errors.length) { show([r.errors[0]], true); return; }
    if (sample.error || sample.empty || !sample.value) { show(['Vorschau: bitte ein Vermögen in ' + ccy() + ' erfassen.'], false); return; }
    var body = typeof window.adminFeeAgreementBody === 'function' ? window.adminFeeAgreementBody() : {};
    body.schedule = r.schedule;
    try {
      var res = await API.post('/admin/fee-schedule/preview', {fee_agreement: body, amount_rappen: sample.value});
      if (!res.valid) {
        invalid = res.message || 'Die Gebührenstaffel ist ungültig.';
        show([invalid], true); onChange(); return;
      }
      show([res.text, res.tiers_text ? 'Staffel: ' + res.tiers_text : ''].concat(res.warnings || []).filter(Boolean), false);
    } catch (e) {
      show([(typeof parseApiError === 'function') ? parseApiError(e, 'Vorschau nicht möglich.') : 'Vorschau nicht möglich.'], true);
    }
  }

  window.AresFeeSchedule = {mount: mount, fill: fill, read: read, appliesTo: appliesTo,
    chfToRappen: chfToRappen, rappenToChf: rappenToChf,
    invalidMessage: function(){ return ui && ui.on.checked ? invalid : ''; }};
})();
