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

// AUD-BT-11: Waehrungsbasis der Stress-Szenariozahlen (Text vom Server).
// H-317b: der Hinweis ist zeilenweise gegliedert (Ueberschrift, «• »-Stichpunkte).
function btNoteLines(text){
  return escapeHtml(text).replace(/\n/g, '<br>');
}
function btStressCcy(stress){
  return stress && stress.currency_note ? '<br>' + btNoteLines(stress.currency_note) : '';
}

// H-306 Rest 2: verfuegbarer Zeitraum; eine Schnellwahl («Seit 2000») ist nur
// aktiv, wenn die Daten das Jahr abdecken -- sonst deaktiviert, mit Grund.
function btAvailableRange(avail, data){
  var years = (data && data.available_years) || [];
  if(avail) avail.textContent = years.length
    ? 'Verfügbar: ' + years[0] + '–' + years[years.length-1] + ' (' + years.length + ' Jahre)'
    : 'Keine vollständigen Jahre gepflegt';
  btUpdatePresets(years);
}
var BT_PRESET_TITLES = {2000: 'Dotcom-Crash und Folgejahre', 2008: 'Globale Finanzkrise und Erholung'};
function btUpdatePresets(years){
  var buttons = document.querySelectorAll('[data-bt-preset]');
  Array.prototype.forEach.call(buttons, function(b){
    var y = parseInt(b.getAttribute('data-bt-preset'), 10);
    var ok = years.length > 0 && years[0] <= y && y <= years[years.length-1];
    b.disabled = !ok;
    b.title = ok ? (BT_PRESET_TITLES[y] || '')
      : (years.length ? 'Nicht verfügbar: Daten erst ab ' + years[0] + ' (bis ' + years[years.length-1] + ')'
        : 'Nicht verfügbar: keine vollständigen Jahre gepflegt');
  });
}

// H-306 Rest 1: Waehrungshinweis des A/B-Stressvergleichs (Referenzwaehrung,
// nicht umrechenbare Szenarien), Text vom Server.
function abStressNote(data){
  return data && data.stress_currency_note ? '<br>' + btNoteLines(data.stress_currency_note) : '';
}

// H-306 (Rechenkern-Gruende): «nicht messbar» mit dem konkreten Grund je
// Kennzahl (metric_notes), zuerst der Gesamtgrund; nie eine Zahl oder 0.
var BT_METRIC_KEYS = ['total_return_bps','cagr_bps','vol_bps','sharpe_x100','max_drawdown_bps',
  'best_year_bps','worst_year_bps','win_rate_x100','start_value_rappen','end_value_rappen'];
function btNaReasons(cols, overall){
  var out = overall ? [String(overall)] : [];
  (cols || []).forEach(function(c){
    var m = c.metrics || {}, n = m.metric_notes || {};
    BT_METRIC_KEYS.forEach(function(k){
      var t = m[k] == null ? (n[k] || n.all) : null;
      if(t && out.indexOf(String(t)) < 0) out.push(String(t));
    });
  });
  return out.length ? out.join(' ') : 'Für diese Kennzahl liegen nicht genügend Beobachtungen vor.';
}
// A/B-Vergleich: null = «nicht messbar» (nie Sharpe 0), Grund vom Server.
function abSharpeText(v, signed){
  if(v == null) return 'nicht messbar';
  var t = fmtSharpe(v / 100);
  return (signed && v > 0 && t !== '0.00' ? '+' : '') + t;
}
function abSharpeReason(a, b){
  var r = [];
  [a, b].forEach(function(p){
    if(p && p.sharpe_ratio_x100 == null && p.sharpe_missing_reason && r.indexOf(p.sharpe_missing_reason) < 0) r.push(p.sharpe_missing_reason);
  });
  return r.length ? '<div style="font-size:12px;color:var(--n5);margin-top:6px">' + escapeHtml(r.join(' ')) + '</div>' : '';
}

// H-318a F-3/F-5/F-8: Zeitraum (Tagesmodus mit Kurstagen, Text vom Server),
// Begriffe der zwei Pfade und Nachkommastellen der Prozent-Kennzahlen wie im
// PDF (Quelle core/customer_terms.py; Test test_h318a_backtest_presentation).
function btPeriod(data){
  return (data && data.period_label) || (data.start_year + '–' + data.end_year);
}
var BT_VARIANT_SHORT = ['jährliche Rückführung', 'Kaufen und Halten, ohne Rückführung'];
function btVL(side, k){ return side + ' (' + BT_VARIANT_SHORT[k] + ')'; }
var BT_PCT_DECIMALS = {total_return_bps: 1, cagr_bps: 2, vol_bps: 2, max_drawdown_bps: 1,
  best_year_bps: 1, worst_year_bps: 1, win_rate_x100: 0};
function btDec(k){ return BT_PCT_DECIMALS[k]; }
function btSP(m, k){ return fmtSignedPct(Number(m[k] || 0), btDec(k)); }
function btUP(m, k){ return fmtPct(Number(m[k] || 0), btDec(k)); }

// Hinweise des Backtests. H-328 A1/P2-6 (Pruefer A1177): Quellen, Ticker und
// Handlungsanweisungen (advisor_notes) nur fuer die Beratung, nie im Kunden-PDF.
function btWarningsHtml(warnings, advisorNotes){
  var box = function(items, title, bg, border, mark, attr){ return (items && items.length) ? '<div' + attr + ' style="background:' + bg + ';border-left:3px solid ' + border + ';padding:8px 10px;border-radius:4px;margin-top:8px"><div style="font-size:12px;font-weight:700;color:var(--n8);margin-bottom:4px;text-transform:uppercase;letter-spacing:0.06em">' + title + '</div>' + items.map(function(w){ return '<div style="font-size:12px;color:var(--n7);padding:2px 0">' + mark + escapeHtml(w) + '</div>'; }).join('') + '</div>' : ''; };
  return box(warnings, 'Hinweise', 'rgba(146,64,14,0.08)', 'var(--neg)', '⚠ ', '')
    + box((Array.isArray(advisorNotes) ? advisorNotes : []).filter(Boolean), 'Für die Beratung (nicht im Kundendokument)', 'var(--surface)', 'var(--n5)', '', ' data-bt-advisor-notes="1"');
}

// H-345 N5: fortgeschriebener Devisenkurs an einer GEMESSENEN Kennzahl
// (Gesamtrendite, Endwert): Zeichen ¹ an der Kennzahl und Fussnote wie im PDF,
// Text vom Server (metric_notes). Nur textContent (H-217).
var BT_MARKED_ROWS = {total_return_bps: 'Gesamtrendite', end_value_rappen: 'Endwert'};
function btMeasuredNotes(cols){
  var out = [];
  (cols || []).forEach(function(c){
    var m = c.metrics || {}, n = m.metric_notes || {};
    Object.keys(BT_MARKED_ROWS).forEach(function(k){
      if(m[k] != null && n[k] && out.indexOf(String(n[k])) < 0) out.push(String(n[k]));
    });
  });
  return out;
}
function btMarkMeasured(cols){
  var box = document.getElementById('bt-metrics-table'), notes = btMeasuredNotes(cols);
  if(!box || !notes.length) return;
  var marked = {};
  (cols || []).forEach(function(c){
    var m = c.metrics || {}, n = m.metric_notes || {};
    Object.keys(BT_MARKED_ROWS).forEach(function(k){ if(m[k] != null && n[k]) marked[BT_MARKED_ROWS[k]] = 1; });
  });
  Array.prototype.forEach.call(box.querySelectorAll('tbody tr'), function(tr){
    var cell = tr.firstElementChild;
    if(cell && marked[cell.textContent]) cell.textContent = cell.textContent + ' ¹';
  });
  var foot = document.createElement('div');
  foot.className = 'bt-fx-carried-note';
  foot.style.cssText = 'font-size:12px;color:var(--n5);margin-top:4px';
  foot.textContent = '¹ ' + notes.join(' ');
  box.appendChild(foot);
}
