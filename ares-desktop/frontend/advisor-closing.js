/*
 * H-213 Abschlusspflichten des Beraters im Beratungsfluss.
 *
 * Gefunden im End-to-End-Durchlauf: "Kundenbeduerfnisse und Gruende der
 * Empfehlung" (Art. 15 FIDLEG) und die Bestaetigung des Kunden zum
 * Risikoprofil (W033) liessen sich nur in der Administration (Vertragsschicht)
 * mit von Hand eingegebener Mandats-ID erfassen -- ein Berater ohne
 * Admin-Rechte konnte keine Empfehlung finalisieren.
 *
 * Dieses Modul zeigt auf der Seite "Portfolio" (dort wird finalisiert) fuer das
 * offene Mandat genau die noch offenen Pflichten des Beraters und nutzt
 * dieselben Server-Endpunkte (GET /mandates/{id}/contract-layer, POST
 * .../advice-rationale, POST .../w033-declarations). Der Server entscheidet,
 * was fehlt; die Maske erfindet nichts und gibt nichts frei.
 */
(function () {
  'use strict';
  if (typeof document === 'undefined' || typeof window === 'undefined') return;
  if (window.AresAdvisorClosing) return;

  var ROLES = ['advisor', 'admin'];
  var state = { mandateId: null, status: null, loading: false, lastKey: '' };

  function byId(id) { return document.getElementById(id); }
  function user() {
    /* global currentUser */
    return (typeof currentUser !== 'undefined' && currentUser) || null;
  }
  function mandateId() {
    /* global currentMandateId */
    return (typeof currentMandateId !== 'undefined' && currentMandateId) || null;
  }
  // Der angezeigte (und beim Finalisieren verwendete) Empfehlungslauf. Die Seite
  // Portfolio baut beim Oeffnen einen neuen Entwurfslauf; Gruende der Empfehlung
  // gehoeren zu GENAU diesem Lauf (Art. 15 FIDLEG), nie zu einem frueheren.
  function displayedRunId() {
    /* global strategyState */
    var rec = (typeof strategyState !== 'undefined' && strategyState) ? strategyState.recommendation : null;
    return (rec && rec.run && rec.run.id) ? String(rec.run.id) : null;
  }
  function el(tag, attrs, text) {
    var node = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) {
      if (k === 'style') node.style.cssText = attrs[k];
      else node.setAttribute(k, attrs[k]);
    });
    if (text != null) node.textContent = text;
    return node;
  }
  function notify(level, message) {
    if (level === 'error' && typeof window.showAppError === 'function') return window.showAppError(message);
    if (typeof window.showAppNotice === 'function') return window.showAppNotice({ level: level, message: message });
  }
  function errText(e, fallback) {
    var d = e && (e.detail || (e.body && e.body.detail));
    if (d && typeof d === 'object' && d.message) return String(d.message);
    if (typeof d === 'string') return d;
    return (e && e.message) || fallback;
  }

  function host() {
    var page = byId('page-po');
    if (!page) return null;
    var card = byId('ac-closing-card');
    if (!card) {
      card = el('div', { id: 'ac-closing-card', class: 'card', style: 'margin:0 0 14px 0;display:none' });
      var pad = page.querySelector('.pad') || page;
      pad.insertBefore(card, pad.firstChild);
    }
    return card;
  }

  function open(status) {
    var w = status.w033 || {};
    var items = [];
    if (status.latest_run_id && status.advice_rationale_missing) items.push('rationale');
    if (w.assessment_id && w.declaration_text && !w.declaration_confirmed) items.push('declaration');
    if (w.assessment_id && w.advice_required && w.advice_text && !w.advice_confirmed) items.push('advice');
    return items;
  }

  function render() {
    var card = host();
    if (!card) return;
    var u = user();
    var status = state.status;
    if (!u || ROLES.indexOf(u.role) < 0 || !status || status.mandate_id !== state.mandateId) {
      card.style.display = 'none';
      return;
    }
    var shown = displayedRunId();
    if (!shown || String(status.latest_run_id || '') !== shown) {
      card.style.display = 'none';  // Lauf wird gerade neu aufgebaut: erst danach anzeigen
      return;
    }
    var items = open(status);
    card.textContent = '';
    if (!items.length) { card.style.display = 'none'; return; }
    card.style.display = '';
    var head = el('div', { class: 'chd' });
    head.appendChild(el('span', { class: 'cht' }, 'Vor dem Finalisieren: Pflichten des Beraters'));
    head.appendChild(el('span', { style: 'font-size:12px;color:var(--n5);margin-left:8px' },
      'Art. 15 FIDLEG · Bestätigung des Kunden zum Risikoprofil'));
    card.appendChild(head);
    var body = el('div', { class: 'cbody', style: 'display:flex;flex-direction:column;gap:10px' });
    card.appendChild(body);

    if (items.indexOf('rationale') >= 0) {
      var box = el('div', { id: 'ac-rationale' });
      box.appendChild(el('div', { style: 'font-weight:600;font-size:12px' }, 'Bedürfnisse des Kunden und Gründe der Empfehlung'));
      box.appendChild(el('label', { for: 'ac-needs', style: 'font-size:12px;color:var(--n4);display:block;margin-top:4px' }, 'Bedürfnisse des Kunden'));
      box.appendChild(el('textarea', { class: 'fi', id: 'ac-needs', rows: '2', style: 'width:100%;font-size:12px' }));
      box.appendChild(el('label', { for: 'ac-reasons', style: 'font-size:12px;color:var(--n4);display:block;margin-top:4px' }, 'Gründe der Empfehlung'));
      box.appendChild(el('textarea', { class: 'fi', id: 'ac-reasons', rows: '3', style: 'width:100%;font-size:12px' }));
      var save = el('button', { type: 'button', class: 'btn btn-sm', id: 'btn-ac-rationale', style: 'margin-top:6px' }, 'Gründe speichern');
      save.addEventListener('click', saveRationale);
      box.appendChild(save);
      body.appendChild(box);
    }
    var w = status.w033 || {};
    if (items.indexOf('declaration') >= 0 || items.indexOf('advice') >= 0) {
      var wbox = el('div', { id: 'ac-w033' });
      wbox.appendChild(el('div', { style: 'font-weight:600;font-size:12px' }, 'Bestätigung des Kunden zum Risikoprofil'));
      var channel = el('select', { class: 'fsel', id: 'ac-w033-channel', style: 'font-size:12px;margin:4px 0' });
      [['persoenlich_papier', 'persönlich (Papier)'], ['vor_ort', 'vor Ort'], ['kundenportal', 'Kundenportal']]
        .forEach(function (o) { channel.appendChild(el('option', { value: o[0] }, o[1])); });
      wbox.appendChild(el('label', { for: 'ac-w033-channel', style: 'font-size:12px;color:var(--n4);display:block' }, 'Kanal der Bestätigung'));
      wbox.appendChild(channel);
      [['declaration', 'angaben_wahr_meldepflicht', w.declaration_text],
       ['advice', 'horizont_abraten', w.advice_text]].forEach(function (spec) {
        if (items.indexOf(spec[0]) < 0) return;
        wbox.appendChild(el('div', { style: 'font-size:12px;margin-top:4px' }, spec[2]));
        var b = el('button', { type: 'button', class: 'btn btn-sm', id: 'btn-ac-w033-' + spec[0], style: 'margin-top:4px' },
          'Bestätigung des Kunden erfassen');
        b.addEventListener('click', function () { recordDeclaration(spec[1]); });
        wbox.appendChild(b);
      });
      body.appendChild(wbox);
    }
  }

  async function load(force) {
    var id = mandateId();
    var u = user();
    if (!id || !u || ROLES.indexOf(u.role) < 0 || typeof API === 'undefined') {
      state.mandateId = id; state.status = null; render(); return;
    }
    if (state.loading || (!force && state.mandateId === id && state.status)) return;
    state.loading = true; state.mandateId = id;
    try {
      var status = await API.get('/mandates/' + encodeURIComponent(id) + '/contract-layer');
      if (mandateId() === id) state.status = status;  // spaete Antwort nach Mandatswechsel verwerfen
    } catch (e) {
      state.status = null;
    } finally {
      state.loading = false;
      render();
    }
  }

  async function saveRationale() {
    var status = state.status || {};
    var runId = displayedRunId();
    if (!runId || String(status.latest_run_id || '') !== runId) {
      notify('error', 'Die Empfehlung wurde inzwischen neu aufgebaut. Bitte die Gründe zur angezeigten Empfehlung erneut erfassen.');
      await load(true);
      return;
    }
    var needs = String((byId('ac-needs') || {}).value || '').trim();
    var reasons = String((byId('ac-reasons') || {}).value || '').trim();
    if (!needs || !reasons) { notify('error', 'Bitte Bedürfnisse des Kunden und Gründe der Empfehlung angeben.'); return; }
    try {
      await API.post('/mandates/' + encodeURIComponent(status.mandate_id) + '/recommendations/'
        + encodeURIComponent(runId) + '/advice-rationale',
        { client_needs: needs, recommendation_reasons: reasons });
      notify('success', 'Gründe der Empfehlung gespeichert.');
    } catch (e) { notify('error', errText(e, 'Gründe konnten nicht gespeichert werden.')); }
    await load(true);
  }

  async function recordDeclaration(kind) {
    var status = state.status || {};
    var w = status.w033 || {};
    var hash = kind === 'horizont_abraten' ? w.advice_content_hash : w.declaration_content_hash;
    try {
      await API.post('/mandates/' + encodeURIComponent(status.mandate_id) + '/w033-declarations', {
        declaration_kind: kind,
        capture_channel: String((byId('ac-w033-channel') || {}).value || 'persoenlich_papier'),
        confirmed_at: new Date().toISOString().slice(0, 10),
        content_hash: hash || ''
      });
      notify('success', 'Bestätigung des Kunden erfasst.');
    } catch (e) { notify('error', errText(e, 'Bestätigung konnte nicht erfasst werden.')); }
    await load(true);
  }

  function tick() {
    var page = byId('page-po');
    var finalize = byId('m-ums');
    var key = (mandateId() || '') + '|' + ((user() || {}).id || '') + '|' + (displayedRunId() || '') + '|'
      + (page && page.classList.contains('active') ? 'po' : '')
      + '|' + (finalize && finalize.classList.contains('open') ? 'fin' : '');  // Finalisieren-Dialog: frisch laden
    if (key !== state.lastKey) {
      state.lastKey = key;
      if (page && page.classList.contains('active')) load(true); else render();
    }
  }

  function start() {
    setInterval(tick, 1000);
    tick();
  }

  window.AresAdvisorClosing = { refresh: function () { return load(true); }, openItems: function () { return state.status ? open(state.status) : []; } };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
  else start();
})();
