/* H-314 W4-5 / W4-6: Kennzahlen des heutigen Depots im Depot-Check.
 *
 * Zeigt die gespeicherten Bloecke des Depot-Checks (GET /depot-check bzw.
 * gespeicherter Depot-Check): Tracking Error ex ante (Modellwert), Bonitaet
 * der Obligationen und (H-314 W4-1) die hypothetischen Szenarien samt den
 * CHF-Ereignissen E1/E2 aus dem Stress-Replay. Keine eigene Rechnung: die Saetze (``texte``), Hinweise und
 * Anteile kommen fertig vom Server -- dieselben wie im PDF
 * (services/pdf/documents/depotcheck.py). Aeltere Depot-Checks (vor Version 3)
 * liefern die Bloecke als «für diesen Depotcheck nicht berechnet».
 * DOM per createElement/textContent (kein innerHTML, H-217).
 */
(function () {
  'use strict';

  var BLOCKS = [
    ['tracking_error_exante', 'Abweichung von der Strategie'],
    ['bond_credit_quality', 'Bonität der Obligationen'],
  ];
  // Wie services/pdf/components/depotcheck_soll.py::CREDIT_GROUP_ROWS.
  var CREDIT_ROWS = [
    ['Investment Grade (AAA bis BBB)', 'investment_grade_bps'],
    ['High Yield (BB bis CCC)', 'high_yield_bps'],
    ['Ohne Rating (NR)', 'nr_bps'],
    ['Kein Rating erfasst', 'nicht_erfasst_bps'],
  ];
  var NOT_COMPUTED = 'für diesen Depotcheck nicht berechnet';

  function el(tag, style, text) {
    var node = document.createElement(tag);
    if (style) node.setAttribute('style', style);
    if (text != null) node.textContent = String(text);
    return node;
  }

  function creditTable(block) {
    var ist = block.ist || {}, soll = block.soll;
    var B = 'padding:4px 6px;border:1px solid var(--b1)';
    var table = el('table', 'width:100%;border-collapse:collapse;font-size:12px;margin:6px 0');
    var head = el('tr', 'background:var(--bg2)');
    [['Bonität', 'left'], ['Heute', 'right'], ['Strategie', 'right']].forEach(function (h) {
      head.appendChild(el('th', B + ';text-align:' + h[1], h[0]));
    });
    var thead = el('thead'); thead.appendChild(head); table.appendChild(thead);
    var tbody = el('tbody');
    // C-H333-07 / H-342: Zeilen fertig vom Server (Summe 100.0 %, ohne Nullkategorien,
    // Zeichen ohne Strategie), dieselben wie im PDF; aeltere Depot-Checks ohne
    // ``anzeige`` wie gespeichert.
    if (Array.isArray(block.anzeige)) {
      block.anzeige.forEach(function (row) {
        var tr = el('tr');
        tr.appendChild(el('td', B, row.label));
        tr.appendChild(el('td', B + ';text-align:right;font-weight:600', row.heute));
        tr.appendChild(el('td', B + ';text-align:right', row.strategie));
        tbody.appendChild(tr);
      });
      table.appendChild(tbody);
      return table;
    }
    CREDIT_ROWS.forEach(function (row) {
      var tr = el('tr');
      tr.appendChild(el('td', B, row[0]));
      tr.appendChild(el('td', B + ';text-align:right;font-weight:600', fmtPct(ist[row[1]] || 0, 1)));
      tr.appendChild(el('td', B + ';text-align:right', soll ? fmtPct(soll[row[1]] || 0, 1) : '—'));
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    return table;
  }

  function blockNode(block, title) {
    var box = el('div', 'margin-bottom:10px');
    box.appendChild(el('div', 'font-size:12px;font-weight:700;color:var(--n8);margin-bottom:6px;'
      + 'text-transform:uppercase;letter-spacing:0.06em', title));
    var lines = (block && block.texte && block.texte.length) ? block.texte : [title + ': ' + NOT_COMPUTED + '.'];
    var computed = !!block && block.status === 'berechnet';
    var muted = 'font-size:12px;color:var(--n6);padding:1px 0';
    if (!computed) {
      box.appendChild(el('div', muted + ';font-style:italic', lines[0]));
      return box;
    }
    var main = lines.slice(0, -1), last = lines[lines.length - 1];
    if (block.ist) { // Bonitaet: Satz, Tabelle, Hinweise, Grenze
      box.appendChild(el('div', 'font-size:12px;padding:1px 0', lines[0]));
      box.appendChild(creditTable(block));
      lines.slice(1, -1).concat(block.hinweise || [], [last]).forEach(function (line) {
        box.appendChild(el('div', muted, line));
      });
      return box;
    }
    main.forEach(function (line) { box.appendChild(el('div', 'font-size:12px;padding:1px 0', line)); });
    box.appendChild(el('div', muted, last));
    if (block.herkunft) box.appendChild(el('div', muted, block.herkunft));
    return box;
  }

  // H-314 W4-1: hypothetische Szenarien (IST/SOLL) und CHF-Ereignisse E1/E2.
  // Zellen und Saetze fertig vom Server (betrag_text, prozent_text, hinweise).
  var HYPO_TITLE = 'Hypothetische Szenarien (sofortiger Schock, Annahmen)';
  var SIDES = [['ist', 'Heutiges Depot'], ['soll', 'Vorschlag']];

  function hypoTable(block) {
    var B = 'padding:4px 6px;border:1px solid var(--b1)';
    var ccy = block.referenzwaehrung; // immer gesetzt (Server)
    var table = el('table', 'width:100%;border-collapse:collapse;font-size:12px;margin:6px 0');
    var head = el('tr', 'background:var(--bg2)');
    head.appendChild(el('th', B + ';text-align:left', 'Szenario'));
    SIDES.forEach(function (side) {
      head.appendChild(el('th', B + ';text-align:right', side[1] + ' (' + ccy + ')'));
      head.appendChild(el('th', B + ';text-align:right', 'in %'));
    });
    var thead = el('thead'); thead.appendChild(head); table.appendChild(thead);
    var tbody = el('tbody');
    (block.zeilen || []).forEach(function (row) {
      var tr = el('tr');
      tr.appendChild(el('td', B + ';font-weight:600', row.label));
      SIDES.forEach(function (side) {
        var cell = row[side[0]] || {}, shown = cell.status === 'berechnet';
        tr.appendChild(el('td', B + ';text-align:right', shown ? cell.betrag_text : '—'));
        tr.appendChild(el('td', B + ';text-align:right;font-weight:600', shown ? cell.prozent_text : '—'));
      });
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    return table;
  }

  function eventTable(events) {
    var B = 'padding:4px 6px;border:1px solid var(--b1)';
    var table = el('table', 'width:100%;border-collapse:collapse;font-size:12px;margin:6px 0');
    var head = el('tr', 'background:var(--bg2)');
    [['Ereignis', 'left'], ['Zeitraum', 'left'], ['Vorschlag: Rendite', 'right'], ['Max. Verlust', 'right']].forEach(function (h) {
      head.appendChild(el('th', B + ';text-align:' + h[1], h[0]));
    });
    var thead = el('thead'); thead.appendChild(head); table.appendChild(thead);
    var tbody = el('tbody');
    (events.scenarios || []).concat(events.unavailable_scenarios || []).forEach(function (s) {
      var tr = el('tr'), shown = s.rendite_text != null;
      tr.appendChild(el('td', B + ';font-weight:600', s.label));
      tr.appendChild(el('td', B, s.period));
      tr.appendChild(el('td', B + ';text-align:right;font-weight:600', shown ? s.rendite_text : '—'));
      tr.appendChild(el('td', B + ';text-align:right', shown ? s.max_verlust_text : '—'));
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    return table;
  }

  function hypoNode(block, stress) {
    var box = el('div', 'margin-bottom:10px');
    box.appendChild(el('div', 'font-size:12px;font-weight:700;color:var(--n8);margin-bottom:6px;'
      + 'text-transform:uppercase;letter-spacing:0.06em', HYPO_TITLE));
    var muted = 'font-size:12px;color:var(--n6);padding:1px 0';
    if (!block || block.status !== 'berechnet') {
      var lines = (block && block.texte && block.texte.length) ? block.texte
        : ((block && block.hinweise && block.hinweise[0]) ? block.hinweise[0].punkte.slice(0, 2) : [HYPO_TITLE + ': ' + NOT_COMPUTED + '.']);
      lines.forEach(function (line) { box.appendChild(el('div', muted + ';font-style:italic', line)); });
    } else {
      box.appendChild(hypoTable(block));
    }
    var events = stress && stress.chf_events;
    if (events && ((events.scenarios || []).length || (events.unavailable_scenarios || []).length)) {
      box.appendChild(el('div', 'font-size:12px;font-weight:700;color:var(--n8);margin:8px 0 2px', events.titel));
      box.appendChild(eventTable(events));
    }
    if (block && block.status === 'berechnet') {
      box.appendChild(el('div', muted, block.einleitung));
      (block.hinweise || []).forEach(function (note) {
        box.appendChild(el('div', muted + ';font-weight:600;margin-top:4px', note.titel));
        note.punkte.forEach(function (line) { box.appendChild(el('div', muted, '• ' + line)); });
      });
    }
    if (events) { // H-332: wie im PDF -- Ueberschrift, dann Einleitung und Saetze als Punkte
      if (events.hinweis_titel) box.appendChild(el('div', muted + ';font-weight:600;margin-top:4px', events.hinweis_titel));
      // H-342 P2-3: Einleitung nur mit mindestens einem ausgewiesenen Ereignis.
      ((events.scenarios || []).length ? [events.einleitung] : []).concat(events.texte || []).forEach(function (line) {
        box.appendChild(el('div', muted, '• ' + line));
      });
      // w41b2: Behebungsweg je nicht ausgewiesenem Ereignis -- nur in der App, nie im PDF.
      if ((events.berater_hinweise || []).length) {
        box.appendChild(el('div', muted + ';font-weight:600;margin-top:4px', events.berater_titel));
        events.berater_hinweise.forEach(function (line) { box.appendChild(el('div', muted, '• ' + line)); });
      }
    }
    if (block && block.freigabe_text) box.appendChild(el('div', muted, block.freigabe_text));
    return box;
  }

  function dcRenderKennzahlen(data, stress) {
    var target = document.getElementById('dc-kennzahlen');
    if (!target) return;
    while (target.firstChild) target.removeChild(target.firstChild);
    BLOCKS.forEach(function (entry) {
      target.appendChild(blockNode((data || {})[entry[0]], entry[1]));
    });
    target.appendChild(hypoNode((data || {}).hypothetical_stress, stress));
  }

  if (typeof window !== 'undefined') window.dcRenderKennzahlen = dcRenderKennzahlen;
  if (typeof globalThis !== 'undefined') globalThis.dcRenderKennzahlen = dcRenderKennzahlen;
})();
