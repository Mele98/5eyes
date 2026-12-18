/*
 * UX-07 (Oberflaechencheck 13.12.2026): Stammdaten auf die Arbeit des Beraters
 * zuschneiden. Reine Darstellung, nachgeladen aus desktop-api.js
 * (Monolith-Budget 0):
 *
 *  1. Oben "Ihre nächsten Aufgaben": fehlende Stammdatenfelder (dieselbe Regel
 *     wie die Fusszeile, computeStammdatenCompleteness) mit direktem Sprung ins
 *     Eingabefeld; offene Punkte der Beratung (Kundeninformation/KYC, Befunde
 *     mit scope "mandate"/"client") als Sprung zur Karte.
 *  2. Getrennt davon "Administration: Firmenangaben fehlen. Abschluss gesperrt."
 *     (Befunde mit scope "tenant"). Nur die Rolle admin bekommt den Weg in die
 *     Administration; die Beratung sieht keine Adminaktion.
 *  3. Karte "Kundeninformation, KYC & Vertretung": Sperrstatus bleibt sichtbar,
 *     die vollstaendigen Gruende stehen genau einmal (aufklappbar); die Liste
 *     der fehlenden Firmenangaben steht nur im Befund, nicht noch einmal im
 *     "Zu tun".
 *  4. Praeferenzkarte: kein zweiter "naechster Schritt" -- weiter fuehrt nur
 *     der untere Knopf.
 *
 * Nur lesend (GET client-onboarding/status, gleiche Quelle wie die Karte); die
 * Sperre entscheidet unveraendert der Server.
 */
(function () {
  'use strict';
  if (typeof document === 'undefined' || typeof window === 'undefined') return;
  if (window.AresStammdatenTasks) return;

  // Fusszeilen-Bezeichnung (computeStammdatenCompleteness) -> Eingabefeld im Dialog "Stammdaten bearbeiten".
  var FIELD = { 'Geburtsdatum': 'es-dob', 'Kanton': 'es-canton', 'Zivilstand': 'es-civil',
    'Haushaltstyp': 'es-household', 'Partnername': 'es-partner-firstname' };
  var TENANT_DATA = 'CLIENT_INFORMATION_TENANT_DATA_MISSING';
  var view = { seq: 0, mid: '', status: null, loading: false };

  function byId(id) { return document.getElementById(id); }
  function g(name) { return typeof window[name] === 'function' ? window[name] : null; }
  function user() {
    /* global currentUser */  // Monolith: let currentUser (nicht auf window)
    return (typeof currentUser !== 'undefined' && currentUser) || null;
  }
  function role() { var u = user(); return u ? String(u.role || '') : ''; }
  function activeMid() { var f = g('getActiveMandateId'); return f ? String(f() || '') : ''; }
  function isReal(mid) { return !!mid && !(g('isDemoMandateId') && isDemoMandateId(mid)); }
  function el(tag, text, css) {
    var n = document.createElement(tag);
    if (text != null) n.textContent = text;
    if (css) n.style.cssText = css;
    return n;
  }
  function linkButton(label, onClick) {
    var b = el('button', label);
    b.type = 'button';
    b.className = 'btn btn-sm';
    b.addEventListener('click', onClick);
    return b;
  }

  // ------------------------------------------------------------ Daten
  function missingFields() {
    var f = g('computeStammdatenCompleteness');
    var r = f ? f() : null;
    return r && Array.isArray(r.missing) ? r.missing.filter(function (m) { return m !== 'Klientendaten'; }) : [];
  }
  function findings() { return (view.status && view.mid === activeMid() && view.status.findings) || []; }
  function split(list) {
    var own = [], admin = [];
    list.forEach(function (f) { (String(f.scope || '') === 'tenant' ? admin : own).push(f); });
    return { own: own, admin: admin };
  }

  async function load() {
    var mid = activeMid();
    if (!isReal(mid) || typeof API === 'undefined') { view.mid = mid; view.status = null; render(); return; }
    var seq = ++view.seq;
    view.loading = true;
    try {
      var st = await API.get('/mandates/' + encodeURIComponent(mid) + '/client-onboarding/status');
      if (seq !== view.seq || activeMid() !== mid) return;
      view.mid = mid; view.status = st || null;
    } catch (e) {
      if (seq !== view.seq || activeMid() !== mid) return;
      view.mid = mid; view.status = null;
    } finally {
      if (seq === view.seq) view.loading = false;
      render();
    }
  }

  // ------------------------------------------------------------ Aktionen
  function openField(label) {
    if (!g('openStammdatenModal')) return;
    openStammdatenModal();
    var id = FIELD[label];
    var field = id ? byId(id) : null;
    if (field && typeof field.focus === 'function') {
      try { field.focus(); } catch (e) { /* Dialog noch nicht sichtbar */ }
      if (field.scrollIntoView) { try { field.scrollIntoView({ block: 'center' }); } catch (e) { /* alt */ } }
    }
  }
  function toCompliance() {
    var host = byId('sd-client-compliance');
    var card = host && host.closest ? host.closest('.card') : null;
    if (!card) return;
    var det = byId('sd-findings-details');
    if (det) det.open = true;
    if (card.scrollIntoView) card.scrollIntoView({ block: 'start', behavior: 'smooth' });
    var target = det ? det.querySelector('summary') : null;
    if (target && target.focus) { try { target.focus({ preventScroll: true }); } catch (e) { target.focus(); } }
  }
  function openLegalProfile() {
    if (!g('openAdminModal')) return;
    Promise.resolve(openAdminModal()).then(function () {
      var btn = byId('asec-legal-profile');
      if (btn) btn.click();
    });
  }

  // ------------------------------------------------------------ Darstellung
  function ensureCard() {
    var page = byId('page-sd');
    var pad = page ? page.querySelector('.pad') : null;
    if (!pad) return null;
    var card = byId('sd-next-tasks');
    if (!card) {
      card = el('div', null, 'margin-bottom:14px');
      card.id = 'sd-next-tasks';
      card.className = 'card';
      var head = el('div');
      head.className = 'chd';
      var title = el('span', 'Ihre nächsten Aufgaben');
      title.className = 'cht';
      title.id = 'sd-next-tasks-title';
      head.appendChild(title);
      card.appendChild(head);
      var body = el('div', null, 'display:flex;flex-direction:column;gap:8px;font-size:12px');
      body.className = 'cbody';
      body.id = 'sd-next-tasks-body';
      card.appendChild(body);
      card.setAttribute('role', 'region');
      card.setAttribute('aria-labelledby', 'sd-next-tasks-title');
      pad.insertBefore(card, pad.firstChild);
    }
    return card;
  }

  function render() {
    var card = ensureCard();
    if (!card) return null;
    var body = byId('sd-next-tasks-body');
    var mid = activeMid();
    if (!isReal(mid)) { card.style.display = 'none'; return null; }
    card.style.display = '';
    var canWrite = role() !== 'readonly';
    var fields = missingFields();
    var parts = split(findings());
    while (body.firstChild) body.removeChild(body.firstChild);

    var own = el('div', null, 'display:flex;flex-wrap:wrap;align-items:center;gap:6px 8px');
    own.id = 'sd-own-tasks';
    fields.forEach(function (label) {
      var text = label + ' erfassen';
      var item = canWrite ? linkButton(text, function () { openField(label); }) : el('span', text, 'color:var(--n7)');
      item.setAttribute('data-sd-task', label);
      own.appendChild(item);
    });
    if (parts.own.length) {
      var n = parts.own.length;
      var label = 'Kundeninformation & KYC: ' + n + (n === 1 ? ' offener Punkt' : ' offene Punkte');
      var go = linkButton(label, toCompliance);
      go.setAttribute('data-sd-task', 'compliance');
      own.appendChild(go);
    }
    if (!own.childNodes.length) {
      own.appendChild(el('span', view.loading && !view.status ? 'Offene Punkte werden geladen …' : 'Keine offenen Aufgaben in den Stammdaten.', 'color:var(--n5)'));
    }
    body.appendChild(own);

    if (parts.admin.length) {
      var firm = parts.admin.some(function (f) { return f.reason_code === TENANT_DATA; });
      var box = el('div', null, 'display:flex;flex-wrap:wrap;align-items:center;gap:6px 10px;padding:8px 10px;'
        + 'border:1px solid rgba(139,30,30,0.25);border-radius:var(--r);background:var(--neg-lt,#fdecec);color:var(--neg)');
      box.id = 'sd-admin-blocker';
      box.setAttribute('role', 'status');
      box.appendChild(el('span', firm ? 'Administration: Firmenangaben fehlen. Abschluss gesperrt.'
        : 'Administration: Firmenvorgaben offen. Abschluss gesperrt.', 'font-weight:600'));
      if (role() === 'admin' && firm) box.appendChild(linkButton('Rechtliche Angaben öffnen', openLegalProfile));
      else box.appendChild(el('span', 'Die Beratung kann das nicht selbst beheben; bitte die Firmenadministration informieren.', 'color:var(--n6)'));
      body.appendChild(box);
    }
    card.setAttribute('data-sd-tasks', String(fields.length + parts.own.length));
    return { fields: fields.length, own: parts.own.length, admin: parts.admin.length };
  }

  // Gruende genau einmal: Liste aufklappbar, "Zu tun" ohne die wiederholte Feldliste.
  function compactFindings() {
    var host = byId('sd-client-compliance');
    if (!host) return;
    var list = host.querySelector(':scope > ul');
    if (!list || list.getAttribute('data-sd-compact') === '1') return;
    list.setAttribute('data-sd-compact', '1');
    Array.prototype.forEach.call(list.querySelectorAll('li'), function (li) {
      var todo = li.querySelector('span');
      if (!todo) return;
      var msg = String(li.firstChild && li.firstChild.nodeType === 3 ? li.firstChild.nodeValue : '');
      var t = String(todo.textContent || '');
      // fruehester Doppelpunkt nach "Zu tun:", ab dem der Rest woertlich im Befund steht
      for (var cut = t.indexOf(': ', 7); cut >= 0; cut = t.indexOf(': ', cut + 2)) {
        var tail = t.slice(cut + 2).replace(/\.\s*$/, '').trim();
        if (tail.length > 20 && msg.indexOf(tail) >= 0) { todo.textContent = t.slice(0, cut) + '.'; break; }
      }
    });
    var det = el('details');
    det.id = 'sd-findings-details';
    det.setAttribute('data-internal-block', 'findings'); // im Kundengespraech ausgeblendet (hud-calm.js)
    var sum = el('summary', 'Alle Gründe anzeigen (' + list.querySelectorAll('li').length + ')', 'cursor:pointer;font-size:12px;color:var(--n6);margin:2px 0 4px');
    det.appendChild(sum);
    list.parentNode.insertBefore(det, list);
    det.appendChild(list);
  }

  // Praeferenzkarte: Sprung bleibt, aber nicht als zweiter "naechster Schritt".
  function demotePreferenceJump() {
    var btn = document.querySelector('#page-sd .sd-pref-next button');
    if (!btn) return;
    if (btn.textContent !== 'In der Asset Allokation ansehen') btn.textContent = 'In der Asset Allokation ansehen';
    if (btn.className !== 'btn btn-sm') btn.className = 'btn btn-sm';
  }

  var observed = null, lastMid = null, lastFields = '';
  function watch() {
    var host = byId('sd-client-compliance');
    if (host && host !== observed && typeof MutationObserver === 'function') {
      observed = host;
      var pending = null;
      new MutationObserver(function () {
        compactFindings();
        if (pending) clearTimeout(pending);
        pending = setTimeout(function () { pending = null; load(); }, 200);
      }).observe(host, { childList: true });
    }
    var mid = activeMid();
    if (mid !== lastMid) { lastMid = mid; view.status = null; load(); }
    var fields = missingFields().join('|');
    if (fields !== lastFields) { lastFields = fields; render(); }
    compactFindings();
    demotePreferenceJump();
  }

  window.AresStammdatenTasks = { render: render, load: load, FIELD: FIELD };
  function css() {
    if (byId('sdt-css') || !document.head) return;
    var st = el('style');
    st.id = 'sdt-css';
    // Kundengespraech (hud-calm.js): interne Aufgaben und Admin-Hinweis nicht vor dem Kunden.
    st.textContent = 'body.hc-talk #sd-next-tasks{display:none!important}';
    document.head.appendChild(st);
  }
  function start() { css(); watch(); render(); setInterval(function () { try { watch(); } catch (e) { /* Seite laedt */ } }, 1000); }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start); else start();
})();
