/**
 * Vier-Augen-Entscheide (C-H260-01, H-226 B5g) -- Administration > Vier-Augen.
 *
 * Eigenes Modul neben dem Monolithen; haengt sich beim DOMContentLoaded selbst
 * in die Administration ein (Button + Panel #sec-dual-control). Antrag und
 * Freigabe sind zwei getrennte Anfragen zweier angemeldeter Personen
 * (POST /admin/dual-control/requests, .../{id}/approve, .../{id}/reject). Die
 * Maske nennt nie einen Akteur: es zaehlt allein das angemeldete Konto; alle
 * Regeln (Rollen, Gueltigkeit, verschiedene Personen, Stand-Bindung)
 * erzwingt der Server, die Maske spiegelt nur seine Antworten.
 *
 * Nur DOM-APIs (textContent, createElement) -- kein innerHTML.
 */
(function(){
  'use strict';

  var ACTIONS = {
    field_authority: {
      label: 'Feldhoheit eines Integrationssystems',
      fields: [
        ['source_client_id', 'Integrationsclient (client_id)', 'text'],
        ['object_type', 'Objekt', 'select', ['client']],
        ['field', 'Feld', 'select', ['salutation', 'first_name', 'last_name', 'date_of_birth', 'language',
          'country_of_residence', 'canton']],
        ['action', 'Wirkung', 'select', ['grant', 'revoke']]
      ]
    },
    machine_client_register: {
      label: 'Integrationsclient registrieren',
      fields: [
        ['client_id', 'client_id', 'text'],
        ['display_name', 'Anzeigename', 'text'],
        ['scopes', 'Scopes (kommagetrennt)', 'list'],
        ['dpop_jkt_pins', 'DPoP-Schlüssel-Fingerabdrücke (optional, kommagetrennt)', 'optlist']
      ]
    },
    machine_client_reactivate: {
      label: 'Gesperrten Integrationsclient wieder freigeben',
      fields: [['client_id', 'client_id', 'text']]
    },
    webhook_subscribe: {
      label: 'Webhook-Abonnement anlegen',
      fields: [
        ['source_client_id', 'Integrationsclient (client_id)', 'text'],
        ['target_url', 'Zieladresse (https)', 'text'],
        ['event_types', 'Ereignistypen (kommagetrennt)', 'list']
      ]
    },
    webhook_reactivate: {
      label: 'Abgeschaltetes Webhook-Abonnement wieder aktivieren',
      fields: [['subscription_id', 'Abonnement-ID', 'text']]
    },
    kek_version_register: {
      label: 'Neue Schlüsselversion (HSM) registrieren',
      fields: [['version', 'Schlüsselversion', 'text']]
    },
    fx_rate_change: {
      label: 'Wechselkurs ändern (mehr als 10 % Abweichung, wirkt firmenweit)',
      fields: [
        ['currency', 'Währung (z. B. USD)', 'text'],
        ['rate', 'Neuer Kurs in der Basiswährung je Einheit (höchstens vier Dezimalen)', 'text'],
        ['source', 'Quelle (z. B. Manual, Bank)', 'text'],
        ['notes', 'Begründung (optional)', 'text']
      ]
    },
    // D1-6: der Antrag entsteht beim Einreichen eines NAV-Imports
    // (Administration > NAV-Historie eigener Fonds), nie von Hand.
    nav_history_import: {
      label: 'NAV-Historie eigener Fonds importieren',
      fields: null
    },
    daily_price_series_discard: {
      label: 'Gespeicherte Tagesreihe verwerfen (danach neu laden, wirkt firmenweit)',
      fields: [
        ['asset_class', 'Anlageklasse', 'select', ['Aktien', 'Obligationen', 'Immobilien', 'Alternative', 'Liquiditaet']],
        ['source', 'Quelle der Reihe (z. B. backfill:URTH)', 'text'],
        ['reason', 'Begründung', 'text']
      ]
    }
  };
  var STATUS = {pending: 'wartet auf zweite Person', approved: 'freigegeben', rejected: 'abgelehnt/zurückgezogen'};
  var POLICY_WHERE = 'Gesetzt wird sie in der Serverkonfiguration als DUAL_CONTROL_POLICY; ändern kann sie nur der '
    + 'Betrieb des Instituts mit Zugriff auf die Serverkonfiguration (wirksam nach einem Neustart), keine Rolle in Ares.';
  var REASONS = {
    // P2-9 (H-284): wo die Regel gesetzt wird und wer sie ändert.
    DUAL_CONTROL_POLICY_MISSING: 'Die Vier-Augen-Regel des Instituts fehlt für diese Aktion (Rollen und Gültigkeit). ' + POLICY_WHERE,
    KEY_DUAL_CONTROL_UNDEFINED: 'Die Vier-Augen-Regel der Schlüsseladministration fehlt. ' + POLICY_WHERE,
    DUAL_CONTROL_SAME_PERSON: 'Antrag und Freigabe müssen von zwei verschiedenen Personen stammen.',
    DUAL_CONTROL_ACTOR_NOT_ELIGIBLE: 'Dieses Konto ist für diese Aktion nicht berechtigt.',
    DUAL_CONTROL_NOT_PENDING: 'Über diesen Antrag wurde bereits entschieden.',
    DUAL_CONTROL_NOT_APPROVED: 'Der Antrag ist (noch) nicht freigegeben.',
    DUAL_CONTROL_EXPIRED: 'Der Antrag ist abgelaufen – bitte neu stellen.',
    DUAL_CONTROL_STATE_CHANGED: 'Der Antrag passt nicht mehr zum aktuellen Stand – bitte neu stellen.',
    DUAL_CONTROL_REQUEST_UNKNOWN: 'Antrag unbekannt.',
    DUAL_CONTROL_ACTION_UNKNOWN: 'Unbekannte Aktion.',
    AUTHORITY_ARES_EXCLUSIVE: 'Dieses Feld führt ausschliesslich Ares.',
    MACHINE_CLIENT_UNKNOWN: 'Integrationsclient im Mandanten unbekannt.',
    MACHINE_CLIENT_EXISTS: 'Diese client_id ist bereits registriert.',
    MACHINE_SCOPE_NOT_ALLOWED: 'Unbekannter oder fehlender Scope.',
    WEBHOOK_TARGET_NOT_ALLOWED: 'Zieladresse ist nicht zugelassen.',
    KEK_VERSION_ALREADY_REGISTERED: 'Diese Schlüsselversion ist bereits registriert.',
    FX_RATE_CHANGE_ADMIN_ONLY: 'Wechselkurse ändert nur ein Firmen-Admin.',
    API_BODY_INVALID: 'Eingaben unvollständig oder ungültig.'
  };

  function el(tag, text, attrs){
    var node = document.createElement(tag);
    if (text != null) node.textContent = String(text);
    Object.keys(attrs || {}).forEach(function(k){ node.setAttribute(k, attrs[k]); });
    return node;
  }

  function reasonOf(e){
    try {
      var parsed = e && e.body ? JSON.parse(e.body) : null;
      var d = parsed && parsed.detail;
      // H285-10: die Sperre der Selbstfreigabe nennt je Aktion den Weg zur zweiten Person (Servertext).
      if (d && d.reason_code === 'DUAL_CONTROL_SAME_PERSON' && d.message) return d.message;
      if (d && typeof d === 'object' && d.reason_code) return REASONS[d.reason_code] || AresUserMessages.cleanText(d.message, e.status);
    } catch (ignore) { /* kein JSON */ }
    return (e && e.detail) || 'Aktion fehlgeschlagen.';  // e.detail: bereits deutsch (API-Schicht)
  }

  function setMessage(box, text, ok){
    box.textContent = text || '';
    box.style.color = ok ? 'var(--ok,#1a7f37)' : 'var(--err,#b42318)';
  }

  function currentUserId(){
    try { return (typeof currentUser !== 'undefined' && currentUser) ? currentUser.id : null; } catch (ignore) { return null; }
  }

  function paramsFrom(form, spec){
    var params = {};
    spec.fields.forEach(function(f){
      var input = form.querySelector('[name="' + f[0] + '"]');
      var raw = input ? String(input.value || '').trim() : '';
      if (f[2] === 'list' || f[2] === 'optlist') {
        var items = raw ? raw.split(',').map(function(s){ return s.trim(); }).filter(Boolean) : [];
        if (f[2] === 'list' || items.length) params[f[0]] = items;
      } else {
        params[f[0]] = raw;
      }
    });
    return params;
  }

  function renderForm(panel, msg, reload){
    var box = el('div', null, {'class': 'card'});
    box.appendChild(el('h3', 'Neuer Antrag'));
    box.appendChild(el('p', 'Der Antrag wirkt erst, wenn eine zweite berechtigte Person ihn freigibt.'));
    var select = el('select', null, {'id': 'dc-action'});
    Object.keys(ACTIONS).forEach(function(key){
      if (ACTIONS[key].fields) select.appendChild(el('option', ACTIONS[key].label, {'value': key}));
    });
    var form = el('form', null, {'id': 'dc-form'});
    var fieldsBox = el('div');
    function drawFields(){
      while (fieldsBox.firstChild) fieldsBox.removeChild(fieldsBox.firstChild);
      ACTIONS[select.value].fields.forEach(function(f){
        var label = el('label', f[1], {'style': 'display:block;margin-top:6px;font-size:12px'});
        var input;
        if (f[2] === 'select') {
          input = el('select');
          f[3].forEach(function(v){ input.appendChild(el('option', v, {'value': v})); });
        } else {
          input = el('input', null, {'type': 'text', 'autocomplete': 'off'});
        }
        input.setAttribute('name', f[0]);
        label.appendChild(input);
        fieldsBox.appendChild(label);
      });
    }
    select.addEventListener('change', drawFields);
    drawFields();
    var submit = el('button', 'Antrag stellen', {'type': 'submit', 'class': 'btn btn-primary'});
    form.appendChild(fieldsBox);
    form.appendChild(submit);
    form.addEventListener('submit', async function(ev){
      ev.preventDefault();
      submit.disabled = true;
      try {
        await API.post('/admin/dual-control/requests', {action: select.value,
          params: paramsFrom(form, ACTIONS[select.value])});
        form.reset();
        // H-292: Meldung erst mit der aktualisierten Liste. C297-03: schlaegt
        // das Neuladen fehl, nicht so tun, als zeige die Liste den Antrag.
        var listed = await reload();
        setMessage(msg, listed
          ? 'Antrag gestellt – wartet auf die Freigabe durch eine zweite Person.'
          : 'Antrag gestellt; Liste nicht aktualisiert.', true);
      } catch (e) {
        setMessage(msg, reasonOf(e), false);
      } finally {
        submit.disabled = false;
      }
    });
    box.appendChild(select);
    box.appendChild(form);
    panel.appendChild(box);
  }

  function renderList(container, items, msg, reload){
    while (container.firstChild) container.removeChild(container.firstChild);
    if (!items.length) { container.appendChild(el('p', 'Keine Anträge.')); return; }
    var table = el('table', null, {'class': 'data-table'});
    var head = el('tr');
    ['Aktion', 'Gegenstand', 'Antrag von', 'Gestellt', 'Status', 'Prüfwert', ''].forEach(function(h){
      head.appendChild(el('th', h));
    });
    table.appendChild(head);
    var me = currentUserId();
    items.forEach(function(item){
      var row = el('tr');
      row.appendChild(el('td', (ACTIONS[item.action] || {}).label || item.action));
      row.appendChild(el('td', item.subject_ref));
      row.appendChild(el('td', item.requested_by));
      row.appendChild(el('td', item.requested_at));
      row.appendChild(el('td', STATUS[item.status] || item.status));
      row.appendChild(el('td', String(item.payload_sha256 || '').slice(0, 12)));
      var cell = el('td');
      if (item.status === 'pending') {
        if (item.requested_by !== me) {
          cell.appendChild(confirmButton('Freigeben', 'Prüfwert ' + String(item.payload_sha256 || '').slice(0, 12) +
            ' bestätigen und freigeben', 'btn btn-primary', function(){ decide(item, 'approve', msg, reload); }));
        }
        var rejectLabel = item.requested_by === me ? 'Zurückziehen' : 'Ablehnen';
        cell.appendChild(confirmButton(rejectLabel, rejectLabel + ' bestätigen', 'btn',
          function(){ decide(item, 'reject', msg, reload); }));
      }
      row.appendChild(cell);
      table.appendChild(row);
    });
    container.appendChild(table);
  }

  // Zweistufig in der Maske (kein Browser-Dialog): erster Klick zeigt die
  // Bestaetigung mit Pruefwert, erst der zweite loest aus.
  function confirmButton(label, confirmLabel, cls, action){
    var button = el('button', label, {'type': 'button', 'class': cls});
    var armed = false;
    button.addEventListener('click', function(){
      if (!armed) { armed = true; button.textContent = confirmLabel; return; }
      button.disabled = true;
      action();
    });
    return button;
  }

  // H-292: Meldung erst nach dem Neuladen -- wer «Freigegeben.» liest, sieht
  // auch die aktualisierte Liste (vorher kurz die alte Zeile mit neuer Meldung).
  // C297-03: reload() meldet den Erfolg des Neuladens ausdruecklich. Ist der
  // Entscheid gespeichert, die Liste aber nicht neu geladen, sagt die Meldung
  // genau das -- kein unqualifiziertes «Freigegeben.», keine Aufforderung,
  // erneut freizugeben.
  async function decide(item, verb, msg, reload){
    var text, ok, saved = false;
    try {
      await API.post('/admin/dual-control/requests/' + encodeURIComponent(item.id) + '/' + verb, {});
      text = verb === 'approve' ? 'Freigegeben.' : 'Abgelehnt.';
      ok = true;
      saved = true;
    } catch (e) {
      text = reasonOf(e);
      ok = false;
    }
    var listed = await reload();
    if (saved && listed !== true) text = 'Entscheid gespeichert; Liste nicht aktualisiert.';
    setMessage(msg, text, ok);
  }

  async function loadDualControl(){
    var panel = document.getElementById('sec-dual-control');
    if (!panel) return;
    while (panel.firstChild) panel.removeChild(panel.firstChild);
    panel.appendChild(el('h2', 'Vier-Augen-Entscheide'));
    var msg = el('p', '', {'id': 'dc-message', 'role': 'status'});
    panel.appendChild(msg);
    var list = el('div', null, {'id': 'dc-list'});
    // C297-03: true nur, wenn die Liste tatsaechlich neu geladen wurde.
    async function reload(){
      try {
        var data = await API.get('/admin/dual-control/requests');
        renderList(list, (data && data.items) || [], msg, reload);
        return true;
      } catch (e) {
        while (list.firstChild) list.removeChild(list.firstChild);
        list.appendChild(el('p', reasonOf(e)));
        return false;
      }
    }
    renderForm(panel, msg, reload);
    panel.appendChild(el('h3', 'Anträge'));
    panel.appendChild(list);
    await reload();
  }

  function mountAdminPanel(){
    var anchorBtn = document.getElementById('asec-audit');
    if (anchorBtn && !document.getElementById('asec-dual-control')) {
      var btn = document.createElement('button');
      btn.id = 'asec-dual-control';
      btn.className = 'admin-sec-btn';
      btn.setAttribute('data-admin-category', 'compliance');
      btn.textContent = 'Vier-Augen-Entscheide';
      btn.addEventListener('click', function(){
        if (typeof adminShowSection === 'function') adminShowSection('sec-dual-control');
        loadDualControl();
      });
      anchorBtn.parentNode.insertBefore(btn, anchorBtn.nextSibling);
    }
    var auditPanel = document.getElementById('sec-audit');
    if (auditPanel && !document.getElementById('sec-dual-control')) {
      var panel = document.createElement('div');
      panel.id = 'sec-dual-control';
      panel.className = 'admin-sec-panel';
      panel.style.display = 'none';
      auditPanel.parentNode.insertBefore(panel, auditPanel);
    }
  }

  window.AresDualControl = {ACTIONS: ACTIONS, REASONS: REASONS, paramsFrom: paramsFrom, load: loadDualControl};
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', mountAdminPanel);
  else mountAdminPanel();
})();
