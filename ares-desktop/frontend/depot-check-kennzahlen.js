/* H-314 W4-5 / W4-6: Kennzahlen des heutigen Depots im Depot-Check.
 *
 * Zeigt die gespeicherten Bloecke des Depot-Checks (GET /depot-check bzw.
 * gespeicherter Depot-Check): Tracking Error ex ante (Modellwert) und Bonitaet
 * der Obligationen. Keine eigene Rechnung: die Saetze (``texte``), Hinweise und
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

  function dcRenderKennzahlen(data) {
    var target = document.getElementById('dc-kennzahlen');
    if (!target) return;
    while (target.firstChild) target.removeChild(target.firstChild);
    BLOCKS.forEach(function (entry) {
      target.appendChild(blockNode((data || {})[entry[0]], entry[1]));
    });
  }

  if (typeof window !== 'undefined') window.dcRenderKennzahlen = dcRenderKennzahlen;
  if (typeof globalThis !== 'undefined') globalThis.dcRenderKennzahlen = dcRenderKennzahlen;
})();
