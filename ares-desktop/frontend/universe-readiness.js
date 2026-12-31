/*
 * H-214 (H-212 §2): nur lesende Bereitschaftsanzeige des Produktuniversums.
 *
 * - Firmenebene (Admin, Portfolio Management): Karte oben in "Fonds-Universum"
 *   (Admin) und "IC-Freigabe" (Portfolio Management) mit Zustand, Zahlen,
 *   fehlenden Bausteinen und ungueltigen Listenverweisen.
 * - Mandatsebene (Berater/Admin): Karte oben auf "Portfolio", nur wenn das
 *   Universum NICHT bereit ist -- Ergebnis, fehlende Bausteine, Weg.
 * Der Server entscheidet (gleicher Resolver wie der Empfehlungslauf); die
 * Anzeige schreibt nichts.
 */
(function () {
  'use strict';
  if (typeof document === 'undefined' || typeof window === 'undefined') return;
  if (window.AresUniverseReadiness) return;

  var LABEL = {
    READY: 'Bereit',
    PRODUCT_UNIVERSE_NOT_CONFIGURED: 'Nicht eingerichtet',
    PRODUCT_UNIVERSE_INCOMPLETE: 'Unvollständig'
  };
  var REASON = { fremd: 'Produkt einer anderen Firma', fehlt: 'Produkt existiert nicht', inaktiv: 'Produkt inaktiv', geloescht: 'Produkt gelöscht' };
  // UX-06: mandateFor = Mandat, fuer das die Antwort (oder ihr Fehlen) gilt.
  var state = { firmKey: '', mandateKey: '', firm: null, mandate: null, mandateFor: '' };

  function byId(id) { return document.getElementById(id); }
  function user() {
    /* global currentUser */
    return (typeof currentUser !== 'undefined' && currentUser) || null;
  }
  function mandateId() {
    /* global currentMandateId */
    return (typeof currentMandateId !== 'undefined' && currentMandateId) || null;
  }
  function el(tag, attrs, text) {
    var node = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) {
      if (k === 'style') node.style.cssText = attrs[k]; else node.setAttribute(k, attrs[k]);
    });
    if (text != null) node.textContent = text;
    return node;
  }
  function tone(s) { return s === 'READY' ? 'var(--pos)' : 'var(--neg)'; }

  function firmCard(host, data) {
    var card = byId(host.id + '-readiness');
    if (!card) {
      card = el('div', { id: host.id + '-readiness', class: 'card', style: 'margin:0 0 12px 0' });
      host.insertBefore(card, host.firstChild);
    }
    card.textContent = '';
    var head = el('div', { class: 'chd' });
    head.appendChild(el('span', { class: 'cht' }, 'Bereitschaft Produktuniversum (' + data.jurisdiction + ')'));
    head.appendChild(el('span', { style: 'margin-left:auto;font-size:12px;font-weight:700;color:' + tone(data.state),
      'data-readiness-state': data.state }, LABEL[data.state] || data.state));
    card.appendChild(head);
    var body = el('div', { class: 'cbody', style: 'font-size:12px;display:flex;flex-direction:column;gap:4px' });
    body.appendChild(el('div', {}, data.message));
    body.appendChild(el('div', { style: 'color:var(--n5)' },
      'Sichtbare Produkte: ' + data.visible_products + ' · im Universum: ' + data.pool_products
      + ' · mit vollständigem Nachweis: ' + data.evidence_complete_products
      + (data.positive_list ? ' · Positivliste: ' + data.positive_list_active_entries + ' aktive Einträge' : ' · keine Positivliste')));
    (data.coverage || []).forEach(function (c) {
      if (c.verified_products) return;
      var optional = c.required === false; /* H285-08: nur auf Kundenwunsch benoetigt, kein Sperrgrund */
      body.appendChild(el('div', { style: 'color:' + (optional ? 'var(--n5)' : 'var(--neg)') },
        '• ' + c.sub_asset_class + ': ' + (c.products ? c.products + ' Produkt(e), ohne vollständigen Nachweis' : 'kein Produkt')
        + (optional ? ' (optional – nur nötig, wenn ein Kunde diesen Baustein wählt)' : '')));
    });
    (data.invalid_references || []).forEach(function (r) {
      body.appendChild(el('div', { style: 'color:var(--neg)' }, '• Ungültiger Eintrag der Positivliste: ' + (REASON[r.reason] || r.reason)));
    });
    if (data.last_change_at) {
      body.appendChild(el('div', { style: 'color:var(--n5)' }, 'Letzte Änderung: ' + data.last_change_at
        + ' · Prüfwert ' + String(data.catalog_hash || '').slice(0, 12)));
    }
    card.appendChild(body);
  }

  function mandateCard(data) {
    var page = byId('page-po');
    if (!page) return;
    var card = byId('ur-mandate-card');
    if (!card) {
      card = el('div', { id: 'ur-mandate-card', class: 'card', style: 'margin:0 0 14px 0;display:none' });
      var pad = page.querySelector('.pad') || page;
      pad.insertBefore(card, pad.firstChild);
    }
    if (!data || data.state === 'READY' || data.state === 'UNKNOWN') { card.style.display = 'none'; return; }
    card.textContent = '';
    card.style.display = '';
    var head = el('div', { class: 'chd' });
    head.appendChild(el('span', { class: 'cht' }, 'Produktuniversum: ' + (LABEL[data.state] || data.state)));
    card.appendChild(head);
    var body = el('div', { class: 'cbody', style: 'font-size:12px', 'data-readiness-state': data.state });
    body.textContent = data.message;
    card.appendChild(body);
  }

  async function loadFirm(force) {
    var u = user();
    if (!u || (u.role !== 'admin' && u.role !== 'portfolio_management') || typeof API === 'undefined') return;
    var hosts = ['sec-product-universe', 'sec-refpkg'].map(byId).filter(function (h) {
      return h && h.style.display !== 'none' && h.getClientRects().length;
    });
    var key = (u.id || '') + '|' + hosts.map(function (h) { return h.id; }).join(',');
    if (!hosts.length) { state.firmKey = key; return; }
    if (!force && key === state.firmKey) return;
    state.firmKey = key;
    try {
      state.firm = await API.get('/product-universe/readiness?jurisdiction=CH');
      hosts.forEach(function (h) { firmCard(h, state.firm); });
    } catch (e) { /* Anzeige ohne Bereitschaft: der Lauf sperrt selbst typisiert */ }
  }

  async function loadMandate() {
    var u = user(), page = byId('page-po'), id = mandateId();
    var active = !!(page && page.classList.contains('active'));
    var key = (u && u.id || '') + '|' + (id || '') + '|' + (active ? 'po' : '');
    if (key === state.mandateKey) return;
    state.mandateKey = key;
    if (!u || (u.role !== 'advisor' && u.role !== 'admin') || !id || !active || typeof API === 'undefined') {
      mandateCard(null); return;
    }
    state.mandate = null; state.mandateFor = '';
    try {
      var data = await API.get('/mandates/' + encodeURIComponent(id) + '/product-universe/readiness');
      if (mandateId() === id) { state.mandate = data; state.mandateFor = String(id); mandateCard(data); }
    } catch (e) {
      // R2-02 (Codex H-284/H-287): Ladefehler ist "unbekannt", nicht "bereit".
      if (mandateId() === id) { state.mandate = { state: 'UNKNOWN', reason: 'error' }; state.mandateFor = String(id); }
      mandateCard(null);
    }
    if (window.AresPortfolioState) { try { window.AresPortfolioState.render(); } catch (e) { /* Seite laedt */ } }
  }
  // UX-06: Antwort fuer das Portfolio (portfolio-state.js). undefined = fuer dieses
  // Mandat noch offen. R2-02: "keine Aussage" ist ein eigener Zustand UNKNOWN
  // (reason 'error' = Abfrage fehlgeschlagen, 'role' = Rolle fragt nicht ab) und
  // nie gleichbedeutend mit READY; die Abfrage laesst sich lesend wiederholen.
  function mandateReadiness(id) {
    var u = user();
    if (!u || !id) return { state: 'UNKNOWN', reason: 'role' };
    if (u.role !== 'advisor' && u.role !== 'admin') return { state: 'UNKNOWN', reason: 'role' };
    if (state.mandateFor !== String(id)) return undefined;
    return state.mandate || { state: 'UNKNOWN', reason: 'error' };
  }
  function retryMandate() { state.mandateKey = ''; return loadMandate(); }

  function tick() {
    try { loadFirm(false); } catch (e) { /* Admin noch nicht bereit */ }
    try { loadMandate(); } catch (e) { /* Seite laedt */ }
  }

  window.AresUniverseReadiness = { refresh: function () { state.firmKey = ''; state.mandateKey = ''; tick(); },
    mandate: mandateReadiness, retryMandate: retryMandate };
  setInterval(tick, 1000);
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', tick); else tick();
})();
