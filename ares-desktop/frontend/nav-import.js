/**
 * NAV-Historie eigener Fonds (D1-6, H-328 P0-2a) -- Administration > NAV-Import.
 *
 * Eigenes Modul neben dem Monolithen; haengt sich beim DOMContentLoaded selbst
 * in die Administration ein (Button + Panel #sec-nav-import). Ablauf:
 * Probelauf (POST /nav-history/v1/dry-run/csv, schreibt nie) -> Einreichen
 * (POST /nav-history/v1/imports/csv, Staging + Vier-Augen-Antrag) ->
 * Freigabe durch eine zweite Person (POST /admin/dual-control/requests/{id}/
 * approve). Alle Regeln erzwingt der Server; die Maske zeigt seinen
 * Pruefbericht je Zeile im Klartext (keine internen Codes).
 *
 * Nur DOM-APIs (textContent, createElement) -- kein innerHTML.
 */
(function(){
  'use strict';

  var BASE = '/nav-history/v1';
  // Bezeichnungen von Basis, Ausschüttungs-Angabe und Rhythmus liefert der
  // Server (GET /nav-history/v1/terms, core/customer_terms.py): keine eigenen Kundentexte hier.
  var MODES = [['auto', 'neu oder verlängern'], ['replace', 'ersetzen (Vier-Augen, Prüfspur)']];
  var CALENDARS = [['XSWX', 'Bankwerktage SIX Swiss Exchange'], ['XETR', 'Börsentage Xetra'],
    ['XLON', 'Börsentage London Stock Exchange'], ['XNYS', 'Börsentage New York Stock Exchange'],
    ['NAV-CAL:CALENDAR_DAYS', 'jeder Kalendertag']];
  // H-352: Tabellenzellen mit Abstand, alle Spalten linksbuendig.
  var CELL = 'padding:4px 8px;text-align:left;vertical-align:top';
  var STATUS = {staged: 'wartet auf zweite Person', applied: 'geschrieben', rejected: 'abgelehnt/zurückgezogen',
    expired: 'abgelaufen', unchanged: 'nichts zu tun'};

  function el(tag, text, attrs){
    var node = document.createElement(tag);
    if (text != null) node.textContent = String(text);
    Object.keys(attrs || {}).forEach(function(k){ node.setAttribute(k, attrs[k]); });
    return node;
  }

  function clear(node){ while (node.firstChild) node.removeChild(node.firstChild); }

  // ISO-Zeitpunkt (UTC) als Ortszeit TT.MM.JJJJ HH:MM; Unlesbares unveraendert.
  function stamp(iso){
    var d = new Date(iso);
    if (!iso || isNaN(d.getTime())) return iso == null ? '' : String(iso);
    function two(n){ return (n < 10 ? '0' : '') + n; }
    return two(d.getDate()) + '.' + two(d.getMonth() + 1) + '.' + d.getFullYear() + ' ' +
      two(d.getHours()) + ':' + two(d.getMinutes());
  }

  function setMessage(box, text, ok){
    box.textContent = text || '';
    box.style.color = ok ? 'var(--ok,#1a7f37)' : 'var(--err,#b42318)';
  }

  function currentUserId(){
    try { return (typeof currentUser !== 'undefined' && currentUser) ? currentUser.id : null; } catch (ignore) { return null; }
  }

  // Fehlerantwort des Servers: Klartext in «detail.message», bei einem
  // abgelehnten Auftrag zusaetzlich der Pruefbericht in «detail.report».
  function problemOf(e){
    try {
      var parsed = e && e.body ? JSON.parse(e.body) : null;
      var d = parsed && parsed.detail;
      if (d && typeof d === 'object' && d.message) return {text: d.message, report: d.report || null};
      if (d && typeof d === 'string') return {text: AresUserMessages.cleanText(d, e.status), report: null};
    } catch (ignore) { /* kein JSON */ }
    return {text: (e && (e.detail || e.message)) || 'Aktion fehlgeschlagen.', report: null};
  }

  // Multipart-Anfrage mit Sitzungstoken (API.fetch setzt JSON als Inhaltstyp).
  async function postForm(path, form, idempotencyKey){
    var base = await API.baseUrl();
    var token = await API.getToken();
    var headers = token ? {'Authorization': 'Bearer ' + token} : {};
    if (idempotencyKey) headers['Idempotency-Key'] = idempotencyKey;
    var res = await fetch(base + path, {method: 'POST', body: form, headers: headers});
    var txt = await res.text();
    if (!res.ok) {
      var err = new Error('HTTP ' + res.status);
      err.status = res.status;
      err.body = txt;
      throw err;
    }
    return txt ? JSON.parse(txt) : null;
  }

  async function download(path, filename){
    var base = await API.baseUrl();
    var token = await API.getToken();
    var res = await fetch(base + path, {headers: token ? {'Authorization': 'Bearer ' + token} : {}});
    if (!res.ok) { var err = new Error('HTTP ' + res.status); err.status = res.status; err.body = await res.text(); throw err; }
    var blob = await res.blob();
    var link = el('a', null, {'href': URL.createObjectURL(blob), 'download': filename});
    document.body.appendChild(link);
    link.click();
    setTimeout(function(){ URL.revokeObjectURL(link.href); link.parentNode.removeChild(link); }, 0);
  }

  function newKey(){
    var bytes = new Uint8Array(16);
    (window.crypto || window.msCrypto).getRandomValues(bytes);
    return 'ui-' + Array.prototype.map.call(bytes, function(b){ return ('0' + b.toString(16)).slice(-2); }).join('');
  }

  // H-352: Etikett und Feld als Raster (Etikett links, Feld rechts, mit Abstand).
  var fieldCount = 0;
  function field(parent, label, input){
    var id = input.id || ('nav-f-' + (++fieldCount));
    var target = input.querySelector ? (input.querySelector('input,select') || input) : input;
    if (!target.id) target.id = id;
    parent.appendChild(el('label', label, {'for': target.id, 'style': 'font-size:12px;padding-top:4px'}));
    parent.appendChild(input);
    return target;
  }

  // H-352: breite Tabellen scrollen in der Maske, statt ueber den Rand zu ragen.
  function scroller(table){
    // width:0 + min-width:100%: traegt nichts zur Mindestbreite der Maske bei
    // und fuellt doch deren ganze Breite.
    var wrap = el('div', null, {'style': 'width:0;min-width:100%;overflow-x:auto'});
    wrap.appendChild(table);
    return wrap;
  }

  function th(label){ return el('th', label, {'style': CELL}); }
  function td(value){ return el('td', value, {'style': CELL}); }

  // H-352: Datum als Text TT.MM.JJJJ (unabhaengig von der Browsersprache),
  // geprueft und als JJJJ-MM-TT gesendet; leer/ungueltig -> null.
  function isoFromSwiss(value){
    var m = /^(\d{2})\.(\d{2})\.(\d{4})$/.exec(String(value || '').trim());
    if (!m) return null;
    var d = new Date(Date.UTC(+m[3], +m[2] - 1, +m[1]));
    if (d.getUTCFullYear() !== +m[3] || d.getUTCMonth() !== +m[2] - 1 || d.getUTCDate() !== +m[1]) return null;
    return m[3] + '-' + m[2] + '-' + m[1];
  }

  // H-352: eigener deutscher Dateiknopf statt «Choose File / No file chosen».
  function filePicker(){
    var wrap = el('span', null, {'style': 'display:inline-flex;gap:8px;align-items:center'});
    var input = el('input', null, {'type': 'file', 'name': 'file', 'accept': '.csv,text/csv', 'id': 'nav-file',
      'style': 'position:absolute;width:1px;height:1px;opacity:0;pointer-events:none', 'tabindex': '-1',
      'aria-hidden': 'true'});
    var button = el('button', 'Datei wählen', {'type': 'button', 'class': 'btn', 'id': 'nav-file-button'});
    var name = el('span', 'Keine Datei gewählt', {'id': 'nav-file-name', 'aria-live': 'polite'});
    button.addEventListener('click', function(){ input.click(); });
    input.addEventListener('change', function(){
      name.textContent = input.files && input.files[0] ? input.files[0].name : 'Keine Datei gewählt';
    });
    wrap.appendChild(input);
    wrap.appendChild(button);
    wrap.appendChild(name);
    return {wrap: wrap, input: input, button: button};
  }

  function select(name, options, value){
    var node = el('select', null, {'name': name});
    options.forEach(function(o){ node.appendChild(el('option', o[1], {'value': o[0]})); });
    if (value) node.value = value;
    return node;
  }

  function text(name, placeholder){
    return el('input', null, {'type': 'text', 'name': name, 'autocomplete': 'off', 'placeholder': placeholder || ''});
  }

  function metadataOf(form){
    function v(name){ var n = form.querySelector('[name="' + name + '"]'); return n ? String(n.value || '').trim() : ''; }
    var share = {};
    if (v('isin')) share.isin = v('isin');
    if (v('internal_id')) share.internal_id = v('internal_id');
    var out = {
      share_class: share, currency: v('currency').toUpperCase(), nav_frequency: v('nav_frequency'),
      return_basis: v('return_basis'), source: v('source'), mode: v('mode'),
      valuation_calendars: [{calendar: v('calendar'), reference: v('reference'),
        valid_from: isoFromSwiss(v('valid_from')) || v('valid_from')}]
    };
    // H-352 P2-3: Angabe «Ausschuettungen vollstaendig» nur bei Basis PR.
    if (out.return_basis === 'PR' && v('distributions_complete')) out.distributions_complete = v('distributions_complete') === 'true';
    return out;
  }

  function renderReport(box, report, heading){
    clear(box);
    if (!report) return;
    var s = report.summary || {};
    box.appendChild(el('h3', heading));
    var line;
    if (report.ok) {
      line = 'Keine Fehler. ' + (report.mode_label ? 'Wirkung: ' + report.mode_label + '. ' : '') +
        s.rows + ' Zeilen; neu ' + s.added + ', geändert ' + s.changed + ', entfernt ' + s.removed +
        ', unverändert ' + s.unchanged + '.';
    } else {
      // H-352: Wirkung («neu n») nur bei einem fehlerfreien Auftrag.
      line = (report.message || 'Der Auftrag enthält Fehler; nichts wurde gespeichert.') + ' ' + s.rows +
        ' Zeilen geprüft.';
    }
    box.appendChild(el('p', line, {'id': 'nav-report-summary'}));
    if (report.share_class) {
      box.appendChild(el('p', 'Anteilsklasse: ' + report.share_class.product_name + ' (' +
        (report.share_class.isin || report.share_class.internal_id || '') + ', ' + report.share_class.currency + ')'));
    }
    var trText = report.total_return && report.total_return.message;
    if (trText) box.appendChild(el('p', trText));
    // H-352: derselbe Hinweis nicht ein zweites Mal als Zeile «Auftrag».
    var issues = (report.issues || []).filter(function(i){ return !(i.row == null && trText && i.message === trText); });
    if (!issues.length) return;
    var table = el('table', null, {'class': 'data-table', 'id': 'nav-report-issues'});
    var head = el('tr');
    ['Zeile', 'Datum', 'Art', 'Grund'].forEach(function(h){ head.appendChild(th(h)); });
    table.appendChild(head);
    issues.forEach(function(i){
      var row = el('tr');
      row.appendChild(td(i.row == null ? 'Auftrag' : i.row));
      row.appendChild(td(i.date ? i.date.split('-').reverse().join('.') : ''));
      var kind = td(i.severity === 'error' ? 'Fehler' : 'Hinweis');
      kind.style.color = i.severity === 'error' ? 'var(--err,#b42318)' : 'inherit';
      row.appendChild(kind);
      row.appendChild(td(i.message));
      table.appendChild(row);
    });
    box.appendChild(scroller(table));
  }

  function renderForm(panel, msg, reportBox, reload, terms){
    var card = el('div', null, {'class': 'card'});
    card.appendChild(el('h3', 'Werte prüfen und einreichen'));
    card.appendChild(el('p', 'CSV nach Vorlage (Spalten date;nav;distribution;ex_date;jump_reason, Dezimalpunkt, ' +
      'UTF-8). Der Probelauf schreibt nichts; eingereichte Werte wirken erst nach der Freigabe durch eine ' +
      'zweite Person.'));
    var template = el('button', 'Vorlage herunterladen', {'type': 'button', 'class': 'btn', 'id': 'nav-template'});
    template.addEventListener('click', function(){
      download(BASE + '/template.csv', 'nav-vorlage.csv').catch(function(e){ setMessage(msg, problemOf(e).text, false); });
    });
    card.appendChild(template);
    var form = el('form', null, {'id': 'nav-form', 'style':
      'display:grid;grid-template-columns:max-content minmax(240px,420px);gap:8px 14px;align-items:start;margin-top:10px'});
    field(form, 'ISIN der Anteilsklasse', text('isin', 'CH…'));
    field(form, 'oder interne Produkt-ID', text('internal_id'));
    field(form, 'Währung', text('currency', 'ISO-Code, 3 Buchstaben'));
    field(form, 'NAV-Rhythmus', select('nav_frequency', terms.frequencies, 'daily'));
    field(form, 'Basis', select('return_basis', terms.return_bases, 'PR'));
    field(form, terms.distributions_complete_label + ' (nur PR)', select('distributions_complete', terms.distributions_complete, ''));
    field(form, 'Herkunft der Werte', text('source', 'z. B. Fondsleitung, NAV-Mitteilung'));
    field(form, 'Bewertungskalender', select('calendar', CALENDARS, 'XSWX'));
    field(form, 'Fundstelle (Fondsvertrag/Prospekt)', text('reference', 'z. B. Fondsvertrag § 16'));
    var validFrom = field(form, 'Kalender gültig ab', el('input', null, {'type': 'text', 'name': 'valid_from',
      'inputmode': 'numeric', 'autocomplete': 'off', 'placeholder': 'TT.MM.JJJJ', 'maxlength': '10'}));
    field(form, 'Wirkung', select('mode', MODES, 'auto'));
    var picker = filePicker();
    form.appendChild(el('label', 'CSV-Datei', {'for': 'nav-file-button', 'style': 'font-size:12px;padding-top:4px'}));
    form.appendChild(picker.wrap);
    var file = picker.input;
    var dry = el('button', 'Probelauf', {'type': 'button', 'class': 'btn', 'id': 'nav-dry-run'});
    var submit = el('button', 'Einreichen (Vier-Augen)', {'type': 'button', 'class': 'btn btn-primary', 'id': 'nav-submit'});
    var actions = el('div', null, {'style': 'grid-column:2;display:flex;gap:8px'});
    actions.appendChild(dry);
    actions.appendChild(submit);
    form.appendChild(actions);
    card.appendChild(form);
    panel.appendChild(card);

    function payload(){
      var given = String(validFrom.value || '').trim();
      validFrom.removeAttribute('aria-invalid');
      if (given && !isoFromSwiss(given)) {
        validFrom.setAttribute('aria-invalid', 'true');
        throw new Error('«Kalender gültig ab» bitte als TT.MM.JJJJ angeben, z. B. 01.01.2020.');
      }
      if (!file.files || !file.files[0]) throw new Error('Bitte eine CSV-Datei wählen.');
      var data = new FormData();
      data.append('metadata', JSON.stringify(metadataOf(form)));
      data.append('file', file.files[0]);
      return data;
    }

    // Ein Einreichen = ein Schluessel: ein doppelter Klick oder eine
    // Wiederholung nach Netzfehler legt den Auftrag nicht zweimal an.
    var pendingKey = null;
    form.addEventListener('change', function(){ pendingKey = null; });

    dry.addEventListener('click', async function(){
      dry.disabled = true;
      setMessage(msg, '', true);
      try {
        var report = await postForm(BASE + '/dry-run/csv', payload());
        renderReport(reportBox, report, 'Probelauf');
        setMessage(msg, report.ok ? 'Probelauf ohne Fehler.' : 'Probelauf mit Fehlern – siehe Bericht.', report.ok);
      } catch (e) {
        var p = problemOf(e);
        renderReport(reportBox, p.report, 'Probelauf');
        setMessage(msg, e.body ? p.text : e.message, false);
      } finally { dry.disabled = false; }
    });

    submit.addEventListener('click', async function(){
      submit.disabled = true;
      pendingKey = pendingKey || newKey();
      try {
        var item = await postForm(BASE + '/imports/csv', payload(), pendingKey);
        pendingKey = null;
        renderReport(reportBox, item.report, 'Eingereicht');
        var listed = await reload();
        setMessage(msg, item.status === 'unchanged' ? 'Nichts zu tun – alle Werte sind bereits gespeichert.'
          : (listed ? 'Eingereicht – wartet auf die Freigabe durch eine zweite Person.'
            : 'Eingereicht; Liste nicht aktualisiert.'), true);
      } catch (e) {
        var p = problemOf(e);
        if (e.status === 422 || e.status === 409) pendingKey = null;
        renderReport(reportBox, p.report, 'Einreichen abgelehnt');
        setMessage(msg, e.body ? p.text : e.message, false);
      } finally { submit.disabled = false; }
    });
  }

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

  async function decide(item, verb, msg, reload){
    var textOut, ok = false, saved = false;
    try {
      await API.post('/admin/dual-control/requests/' + encodeURIComponent(item.dual_control_request_id) + '/' + verb, {});
      textOut = verb === 'approve' ? 'Freigegeben – Werte geschrieben.' : 'Abgelehnt.';
      ok = saved = true;
    } catch (e) {
      textOut = problemOf(e).text;
    }
    var listed = await reload();
    if (saved && listed !== true) textOut = 'Entscheid gespeichert; Liste nicht aktualisiert.';
    setMessage(msg, textOut, ok);
    // H-352: die Liste wird neu aufgebaut -- der Fokus bleibt in der Maske
    // (Meldung), statt auf das Seitenbanner zu springen.
    msg.focus();
  }

  function renderImports(box, items, msg, reload){
    clear(box);
    if (!items.length) { box.appendChild(el('p', 'Keine Importaufträge.')); return; }
    var table = el('table', null, {'class': 'data-table', 'id': 'nav-imports'});
    var head = el('tr');
    ['Eingereicht', 'Von', 'Wirkung', 'Werte', 'Neu / geändert / entfernt', 'Status', 'Prüfwert', ''].forEach(function(h){
      head.appendChild(th(h));
    });
    table.appendChild(head);
    var me = currentUserId();
    items.forEach(function(item){
      var row = el('tr');
      row.appendChild(td(stamp(item.submitted_at)));
      row.appendChild(td(item.submitted_by_name || item.submitted_by));
      row.appendChild(td(item.mode_label || item.mode));
      row.appendChild(td(item.rows));
      row.appendChild(td(item.added + ' / ' + item.changed + ' / ' + item.removed));
      row.appendChild(td(STATUS[item.status] || item.status));
      row.appendChild(td(String(item.series_state_after || '').slice(0, 12)));
      var cell = td(null);
      if (item.status === 'staged' && item.dual_control_request_id) {
        if (item.submitted_by !== me) {
          cell.appendChild(confirmButton('Freigeben', 'Prüfwert ' + String(item.series_state_after || '').slice(0, 12) +
            ' bestätigen und freigeben', 'btn btn-primary', function(){ decide(item, 'approve', msg, reload); }));
        }
        var rejectLabel = item.submitted_by === me ? 'Zurückziehen' : 'Ablehnen';
        cell.appendChild(confirmButton(rejectLabel, rejectLabel + ' bestätigen', 'btn',
          function(){ decide(item, 'reject', msg, reload); }));
      }
      row.appendChild(cell);
      table.appendChild(row);
    });
    box.appendChild(scroller(table));
  }

  function renderSeries(box, items, msg, terms){
    var basisLabels = (terms && terms.return_basis_labels) || {};
    var trStatus = (terms && terms.total_return_status) || {};
    clear(box);
    if (!items.length) { box.appendChild(el('p', 'Noch keine gespeicherten Reihen.')); return; }
    var table = el('table', null, {'class': 'data-table', 'id': 'nav-series'});
    var head = el('tr');
    ['Anteilsklasse', 'Werte', 'Von', 'Bis', 'Basis', 'Gesamtrendite', 'Version', ''].forEach(function(h){
      head.appendChild(th(h));
    });
    table.appendChild(head);
    items.forEach(function(s){
      var row = el('tr');
      var share = s.metadata.share_class;
      row.appendChild(td(share.isin || share.internal_id || s.product_id));
      row.appendChild(td(s.points));
      row.appendChild(td(s.first_date ? s.first_date.split('-').reverse().join('.') : ''));
      row.appendChild(td(s.last_date ? s.last_date.split('-').reverse().join('.') : ''));
      row.appendChild(td(basisLabels[s.metadata.return_basis] || s.metadata.return_basis));
      row.appendChild(td(trStatus[s.total_return_admissible ? 'true' : 'false'] || ''));
      row.appendChild(td(s.version));
      var cell = td(null);
      var exportBtn = el('button', 'Export CSV', {'type': 'button', 'class': 'btn'});
      exportBtn.addEventListener('click', function(){
        download(BASE + '/series/' + encodeURIComponent(s.id) + '/export.csv', 'nav-' + (share.isin || s.id) + '.csv')
          .catch(function(e){ setMessage(msg, problemOf(e).text, false); });
      });
      cell.appendChild(exportBtn);
      row.appendChild(cell);
      table.appendChild(row);
    });
    box.appendChild(scroller(table));
  }

  async function loadNavImport(){
    var panel = document.getElementById('sec-nav-import');
    if (!panel) return;
    clear(panel);
    panel.appendChild(el('h2', 'NAV-Historie eigener Fonds'));
    var msg = el('p', '', {'id': 'nav-message', 'role': 'status', 'tabindex': '-1'});
    panel.appendChild(msg);
    var reportBox = el('div', null, {'id': 'nav-report'});
    var imports = el('div', null, {'id': 'nav-imports-box'});
    var series = el('div', null, {'id': 'nav-series-box'});
    async function reload(){
      try {
        var data = await API.get(BASE + '/imports');
        renderImports(imports, (data && data.items) || [], msg, reload);
        var stored = await API.get(BASE + '/series');
        renderSeries(series, (stored && stored.items) || [], msg, terms);
        return true;
      } catch (e) {
        clear(imports);
        imports.appendChild(el('p', problemOf(e).text));
        return false;
      }
    }
    var terms = null;
    try { terms = await API.get(BASE + '/terms'); } catch (e) { setMessage(msg, problemOf(e).text, false); }
    if (terms) renderForm(panel, msg, reportBox, reload, terms);
    panel.appendChild(reportBox);
    panel.appendChild(el('h3', 'Importaufträge'));
    panel.appendChild(imports);
    panel.appendChild(el('h3', 'Gespeicherte Reihen'));
    panel.appendChild(series);
    await reload();
  }

  function mountAdminPanel(){
    var anchorBtn = document.getElementById('asec-audit');
    if (anchorBtn && !document.getElementById('asec-nav-import')) {
      var btn = document.createElement('button');
      btn.id = 'asec-nav-import';
      btn.className = 'admin-sec-btn';
      btn.setAttribute('data-admin-category', 'daten');
      btn.textContent = 'NAV-Historie eigener Fonds';
      btn.addEventListener('click', function(){
        if (typeof adminShowSection === 'function') adminShowSection('sec-nav-import');
        loadNavImport();
      });
      anchorBtn.parentNode.insertBefore(btn, anchorBtn.nextSibling);
    }
    var auditPanel = document.getElementById('sec-audit');
    if (auditPanel && !document.getElementById('sec-nav-import')) {
      var panel = document.createElement('div');
      panel.id = 'sec-nav-import';
      panel.className = 'admin-sec-panel';
      panel.style.display = 'none';
      auditPanel.parentNode.insertBefore(panel, auditPanel);
    }
  }

  window.AresNavImport = {metadataOf: metadataOf, renderReport: renderReport, load: loadNavImport};
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', mountAdminPanel);
  else mountAdminPanel();
})();
