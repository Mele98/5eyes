// H-306 (Backtest-Darstellung): Beschriftung, Einheit, Waehrung und Kostenbasis
// des Strategie-Backtests. Eigenstaendiges Modul (Monolith-Budget); btRender und
// btRenderMetricsTable in ares-main-12.js rufen diese Helfer auf.

// AUD-BT-08: Indexbasis (value_basis "index", Start = 100) ist kein Geldbetrag;
// sonst Betrag in der Referenzwaehrung des Backtests (return_currency), nie fest CHF.
function btIsIndex(data){ return !!(data && data.value_basis === 'index'); }
function btFormatValue(rappen, data){
  if(btIsIndex(data)) return 'Index ' + fmtNumber(Number(rappen || 0) / 100, 1);
  return data && data.return_currency ? formatRappen(rappen, data.return_currency) : formatRappen(rappen);
}
function btStartMeta(data){
  if(btIsIndex(data)) return 'Startwert: <b>Index = 100</b> (kein Beratungsvermögen ermittelbar, ohne Betrag)';
  return 'Startkapital: <b>' + escapeHtml(btFormatValue(data.initial_value_rappen, data)) + '</b>';
}
function btWealthTitle(data){
  var el = document.getElementById('bt-wealth-title');
  if(!el) return;
  el.textContent = btIsIndex(data) ? 'Wertentwicklung (indexiert, Start = 100)'
    : 'Wertentwicklung' + (data && data.return_currency ? ' in ' + data.return_currency : '');
}

// AUD-BT-11: Waehrungsbasis der Stress-Szenariozahlen (Lokalwaehrung der
// Referenzindizes, nicht in die Referenzwaehrung umgerechnet; Text vom Server).
function btStressCcy(stress){
  return stress && stress.currency_note ? '<br>' + escapeHtml(stress.currency_note) : '';
}
