/*
 * H-299 P1 (Owner-Test 21.12.2026): Karte "Kundeninformation, KYC & Vertretung"
 * auf den Stammdaten kompakt. Reine Darstellung, nachgeladen aus desktop-api.js
 * (Monolith- und client-compliance.js-Budget unveraendert):
 *
 *  - KYC (GwG-Bestaetigung) steht hinter einer eingeklappten Zeile "KYC" mit
 *    Statusabzeichen "KYC vollständig" / "KYC offen". Viele Firmen fuehren die
 *    Abklaerung im Kernbankensystem; Berater und Kunde sehen das Formular nur
 *    bei Bedarf.
 *  - Vertretung erscheint nur, wenn der Kunde eine hat; sonst nur die kleine
 *    Aktion "Vertretung erfassen", die das Formular aufklappt.
 *
 * Compliance bleibt sichtbar: Sperrstatus und Sperrgruende (Befunde mit
 * data-reason-code, gleiche Quelle wie das Gate vor Finalisierung und
 * Vertragsunterzeichnung) werden nicht eingeklappt. Das Abzeichen liest die
 * KYC-Befunde aus genau dieser Liste; die Sperre entscheidet unveraendert der
 * Server (Art. 8/9 FIDLEG, GwG).
 */
(function () {
  'use strict';
  if (typeof document === 'undefined' || typeof window === 'undefined') return;
  if (window.AresKycCompact) return;

  var KYC_HEAD = 'GwG-Abklärung';
  var REP_HEAD = 'Vertretung und Verfügungsberechtigung';
  // Aufklappzustand je Mandat: bleibt beim Neuzeichnen nach einer Aktion offen.
  var state = { mid: null, kycOpen: false, repOpen: false, repCount: -1 };

  function byId(id) { return document.getElementById(id); }
  function mid() { return (typeof currentMandateId !== 'undefined' && currentMandateId) ? String(currentMandateId) : ''; }
  function el(tag, text, css) {
    var n = document.createElement(tag);
    if (text != null) n.textContent = text;
    if (css) n.style.cssText = css;
    return n;
  }
  function startsWith(node, prefix) { return String(node.textContent || '').trim().indexOf(prefix) === 0; }

  function kycFindings(host) {
    return host.querySelectorAll('li[data-reason-code^="KYC_"]').length;
  }

  function badge(open) {
    var b = el('span', open ? 'KYC offen' : 'KYC vollständig',
      'font-size:12px;font-weight:600;padding:2px 8px;border-radius:10px;'
      + (open ? 'background:var(--warn-lt);color:var(--warn)' : 'background:var(--pos-lt);color:var(--pos)'));
    b.id = 'sd-kyc-badge';
    return b;
  }

  function compactKyc(host, nodes) {
    var open = kycFindings(host);
    var det = el('details');
    det.id = 'sd-kyc-details';
    det.className = 'sd-archive-group';
    det.style.marginTop = '10px';
    det.setAttribute('data-kyc-state', open ? 'open' : 'complete');
    det.open = !!state.kycOpen;
    var sum = el('summary');
    var main = el('span');
    main.className = 'sd-archive-group-head-main';
    var title = el('span', 'KYC');
    title.className = 'sd-archive-group-title';
    main.appendChild(title);
    main.appendChild(badge(open));
    sum.appendChild(main);
    sum.appendChild(el('span', open ? 'Bestätigung erfassen' : 'Details', 'font-size:12px;color:var(--n5)'));
    det.appendChild(sum);
    var body = el('div', null, 'padding:4px 12px 10px');
    host.insertBefore(det, nodes[0]);
    nodes.forEach(function (n) { body.appendChild(n); });
    det.appendChild(body);
    det.addEventListener('toggle', function () { state.kycOpen = det.open; });
  }

  function compactRepresentation(host, head, rest) {
    var grid = null, submit = null, rows = [];
    rest.forEach(function (n) {
      if (!grid && n.querySelector && n.querySelector('#rep-type')) grid = n;
      else if (!submit && n.tagName === 'BUTTON') submit = n;
      else rows.push(n);
    });
    if (!grid || !submit) return;
    var active = rows.filter(function (r) { return !!r.querySelector('button'); });
    // Neue Vertretung gespeichert -> Formular wieder zu.
    if (state.repCount >= 0 && rows.length > state.repCount) state.repOpen = false;
    state.repCount = rows.length;
    var wrap = el('div', null, 'margin-top:10px');
    wrap.id = 'sd-rep';
    wrap.setAttribute('data-rep-count', String(rows.length));
    host.insertBefore(wrap, head);
    var reason = byId('rep-revoke-reason');
    var reasonBox = reason && reason.parentNode && reason.parentNode !== grid ? reason.parentNode : null;
    if (rows.length) {
      head.style.marginTop = '0';
      wrap.appendChild(head);
      rows.forEach(function (r) { wrap.appendChild(r); });
      // Widerrufsgrund gehoert zu den bestehenden Vertretungen, nicht zum Formular.
      if (reasonBox && active.length) wrap.appendChild(reasonBox);
    } else {
      head.hidden = true;
      wrap.appendChild(head);
    }
    if (reasonBox && !active.length) reasonBox.hidden = true;
    var form = el('div', null, 'margin-top:6px');
    form.id = 'sd-rep-form';
    form.appendChild(grid);
    form.appendChild(submit);
    var add = el('button', rows.length ? 'Weitere Vertretung erfassen' : 'Vertretung erfassen');
    add.type = 'button';
    add.id = 'sd-rep-add';
    add.className = 'btn btn-sm';
    add.style.marginTop = rows.length ? '4px' : '0';
    add.setAttribute('aria-controls', 'sd-rep-form');
    function show(open) {
      state.repOpen = open;
      form.hidden = !open;
      add.hidden = open;
      add.setAttribute('aria-expanded', open ? 'true' : 'false');
    }
    add.addEventListener('click', function () {
      show(true);
      var first = byId('rep-type');
      if (first && first.focus) { try { first.focus(); } catch (e) { /* noch nicht sichtbar */ } }
    });
    wrap.appendChild(add);
    wrap.appendChild(form);
    show(!!state.repOpen);
  }

  function compact() {
    var host = byId('sd-client-compliance');
    if (!host || byId('sd-kyc-details')) return false;
    var m = mid();
    if (m !== state.mid) { state.mid = m; state.kycOpen = false; state.repOpen = false; state.repCount = -1; }
    var kids = Array.prototype.slice.call(host.children);
    var k = -1, r = -1;
    kids.forEach(function (n, i) {
      if (k < 0 && startsWith(n, KYC_HEAD)) k = i;
      if (r < 0 && startsWith(n, REP_HEAD)) r = i;
    });
    if (k < 0 || r < 0 || r < k) return false;
    var repHead = kids[r];
    compactRepresentation(host, repHead, kids.slice(r + 1));
    compactKyc(host, kids.slice(k, r));
    return true;
  }

  var observed = null;
  function watch() {
    var host = byId('sd-client-compliance');
    if (host && host !== observed && typeof MutationObserver === 'function') {
      observed = host;
      new MutationObserver(function () { compact(); }).observe(host, { childList: true });
    }
    compact();
  }

  window.AresKycCompact = { compact: compact };
  function start() { watch(); setInterval(function () { try { watch(); } catch (e) { /* Seite laedt */ } }, 1000); }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start); else start();
})();
