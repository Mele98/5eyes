/* PK-12 (H-323 F4): VaR 99 % und CVaR 99 % in der Prognose-Tabelle.
 *
 * Nur Anzeige der Werte aus der Simulation (monte_carlo.*_99_1y_bps,
 * services/portfolio_engine_mc_simulation.py), keine eigene Rechnung. Die
 * zwei Zeilen entstehen als Kopie der CVaR-95-Zeile (gleiche Gestaltung)
 * direkt darunter. Ein Lauf vor PK-12 hat kein 99-%-Niveau: «nicht berechnet»,
 * nie 0 und nie der 95-%-Wert. Tooltips wortgleich zu core/customer_terms.py
 * (VAR_95/VAR_99/CVAR_99_TOOLTIP_TEXT, test_pk12_var_cvar_99.py).
 * DOM per createElement/textContent (kein innerHTML, H-217).
 */
(function () {
  'use strict';

  var VAR_95_TITLE = 'Value at Risk 95 %: Verlust im ersten Jahr am 5-%-Wert der simulierten Renditen (eine Schwelle, kein Höchstverlust)';
  var ROWS = [
    ['var99', 'VaR 99% (1J)', 'Value at Risk 99 %: Verlust im ersten Jahr, der mit zusammen mindestens 99 % des Szenariogewichts nicht überschritten wird (alle Verläufe gleich gewichtet; eine Schwelle)', 'var_99_1y_bps'],
    ['cvar99', 'CVaR 99% (1J)', 'Conditional VaR / Expected Shortfall 99 %: durchschnittlicher Verlust der simulierten Renditen im ersten Jahr im ungünstigsten Rand mit 1 % des Szenariogewichts', 'cvar_99_1y_bps'],
  ];
  var NOT_COMPUTED = 'nicht berechnet';

  function ensureRows() {
    var var95 = document.getElementById('aa-proj-var95');
    if (var95 && var95.previousElementSibling) var95.previousElementSibling.title = VAR_95_TITLE;
    var anchorCell = document.getElementById('aa-proj-cvar95');
    if (!anchorCell || document.getElementById('aa-proj-var99')) return;
    var anchor = anchorCell.parentNode;
    ROWS.forEach(function (row) {
      var tr = anchor.cloneNode(true);
      var cells = tr.children;
      cells[0].textContent = row[1];
      cells[0].title = row[2];
      cells[1].id = 'aa-proj-' + row[0];
      cells[2].id = 'aa-proj-current-' + row[0];
      cells[1].textContent = '—';
      cells[2].textContent = '—';
      anchor.parentNode.insertBefore(tr, anchor.nextSibling);
      anchor = tr;
    });
  }

  function setCell(id, text) {
    var node = document.getElementById(id);
    if (node) node.textContent = text;
  }

  // Wie _colorBetter in applyAllocationEngineResult: tiefer = besser.
  function color(id, soll, ist) {
    var node = document.getElementById(id);
    if (!node) return;
    var sv = Number(soll), iv = Number(ist);
    if (soll == null || ist == null || !isFinite(sv) || !isFinite(iv) || sv === iv) { node.style.color = 'var(--n7)'; return; }
    node.style.color = sv < iv ? 'var(--pos)' : 'var(--warn)';
  }

  /* mc = monte_carlo-Payload (oder null: Ansicht zuruecksetzen);
   * formatLoss = formatRiskLossBps der Hauptansicht (eine Rundung). */
  function aresRisk99(mc, formatLoss) {
    ensureRows();
    var legacy = !!(mc && mc.target_var_95_1y_bps != null);
    ROWS.forEach(function (row) {
      var soll = mc ? mc['target_' + row[3]] : null;
      var ist = mc ? mc['current_' + row[3]] : null;
      var show = function (v) {
        if (!mc) return '—';
        if (v === null || v === undefined) return legacy ? NOT_COMPUTED : '—';
        return formatLoss(v);
      };
      setCell('aa-proj-' + row[0], show(soll));
      setCell('aa-proj-current-' + row[0], show(ist));
      color('aa-proj-' + row[0], soll, ist);
    });
  }

  if (typeof window !== 'undefined') window.aresRisk99 = aresRisk99;
  if (typeof globalThis !== 'undefined') globalThis.aresRisk99 = aresRisk99;
  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', ensureRows);
    else ensureRows();
  }
})();
