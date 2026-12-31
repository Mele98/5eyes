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
// H-314 W4-2: Jahresrenditen, feste Zeitfenster und Tracking Error /
// Information Ratio vor und nach Gebuehren. Werte und Texte vom Server
// (relative_metrics, annual_table, windows), keine eigene Rechnung hier;
// gleiche Formate wie im PDF (services/pdf/components/backtest_metrics.py).
// Nur createElement/textContent (CSP, kein innerHTML).
var BT_NM = 'nicht messbar', BT_NS = 'nicht ausgewiesen';
function btEl(tag, text, style){
  var e = document.createElement(tag);
  if(text != null) e.textContent = String(text);
  if(style) e.setAttribute('style', style);
  return e;
}
function btRelCell(rel, key, reasons, hidden){
  if(!rel) return BT_NM;
  var v = rel[key], ns = rel.not_shown;
  if(v == null && ns && (ns.keys || []).indexOf(key) >= 0){
    if(hidden && ns.text && hidden.indexOf(ns.text + '.') < 0) hidden.push(ns.text + '.');
    return BT_NS;
  }
  if(v == null){
    if(rel.note && reasons.indexOf(String(rel.note)) < 0) reasons.push(String(rel.note));
    return BT_NM;
  }
  if(key === 'te_bps') return fmtPct(v, 2);
  if(key === 'ir_x100') return fmtNumber(v / 100, 2);
  return fmtSignedPct(v, 2);
}
function btGrossOnly(data){ return !(data && data.soll && data.soll.gross); }
function btTable(head, rows, testid){
  var td = 'padding:4px 6px;border:1px solid var(--b1);text-align:right';
  var t = btEl('table', null, 'width:100%;border-collapse:collapse;font-size:12px;margin-bottom:6px');
  if(testid) t.setAttribute('data-testid', testid);
  var thead = btEl('thead'), tr = btEl('tr', null, 'background:var(--bg2)');
  head.forEach(function(h, i){ tr.appendChild(btEl('th', h, td + (i === 0 ? ';text-align:left' : ''))); });
  thead.appendChild(tr); t.appendChild(thead);
  var tb = btEl('tbody');
  rows.forEach(function(r){
    var row = btEl('tr');
    r.forEach(function(c, i){ row.appendChild(btEl('td', c, td + (i === 0 ? ';text-align:left;font-weight:600' : ''))); });
    tb.appendChild(row);
  });
  t.appendChild(tb);
  return t;
}
function btRelativeEls(data){
  var out = [], rel = data.relative_metrics || {}, win = data.windows || {}, cmp = data.comparison || {};
  var gl = cmp.group_labels || {gross: 'vor Gebühren', net: 'nach Gebühren'}, bl = cmp.benchmark_labels || gl;
  var bases = btGrossOnly(data) ? [['gross', gl.gross]] : [['gross', gl.gross], ['net', gl.net]];
  var warn = (!btGrossOnly(data) && cmp.net_equivalent === false && cmp.text) ? cmp.text : '';
  // A1201 P2-3: eigene Fonds nach Fondskosten gegen Vergleichsgroesse vor Kosten (Satz vom Server).
  if(cmp.fund_costs_not_equivalent && cmp.fund_costs_text) warn = [warn, cmp.fund_costs_text].filter(Boolean).join(' ');
  function btWarn(){ if(warn) out.push(btEl('div', warn, 'font-size:12px;color:var(--rd,#7f1d1d)')); }
  if(rel.available){
    var head = ['Fenster', 'Zeitraum'], rows = [], reasons = [], hidden = [];
    bases.forEach(function(b){ head.push('Differenz CAGR ' + b[1], 'Tracking Error ' + b[1], 'Information Ratio ' + b[1]); });
    ['standard', 'rolling_5', 'rolling_10'].forEach(function(k){
      var w = win[k] || {}, r = [w.label || k];
      if(w.start_year == null){ r.push(w.note || BT_NM); bases.forEach(function(){ r.push('', '', ''); }); }
      else {
        r.push(w.span_text || (w.start_year + '–' + w.end_year + ' (' + w.years + ' J.)'));
        bases.forEach(function(b){
          var blk = (rel[k] || {})[b[0]];
          ['cagr_diff_bps', 'te_bps', 'ir_x100'].forEach(function(m){ r.push(btRelCell(blk, m, reasons, hidden)); });
        });
      }
      rows.push(r);
    });
    out.push(btTable(head, rows, 'bt-relative-table'));
    // H-340: ganze Laufzeit mit Lücke benannt (Rollfenster nur lückenlos)
    if((win.standard || {}).start_year != null && win.standard.note) out.push(btEl('div', win.standard.note, 'font-size:12px;color:var(--n5)'));
    // H-340: «nicht messbar» – Gründe als ganze Sätze (wie PDF, core.customer_terms.not_measurable_foot)
    if(reasons.length) out.push(btEl('div', '«' + BT_NM + '» – ' + reasons.map(function(t){ t = String(t).trim(); return t.charAt(0).toUpperCase() + t.slice(1); }).join(' '), 'font-size:12px;color:var(--n5)'));
    // H-329 N5: der Warnsatz sagt schon, was nicht ausgewiesen ist (kein Doppel);
    // ohne verborgenen Wert (alles «nicht messbar») kein Warnsatz.
    if(hidden.length && !warn) out.push(btEl('div', hidden.join(' '), 'font-size:12px;color:var(--n5)'));
    if(hidden.length) btWarn();
    if(rel.daily_note) out.push(btEl('div', rel.daily_note, 'font-size:12px;color:var(--n5)'));
  } else if(rel.note){
    out.push(btEl('div', rel.note, 'font-size:12px;color:var(--n5)'));
  }
  var tab = data.annual_table || {}, ar = tab.rows || [];
  if(ar.length){
    var withBm = ar[0].benchmark_net_bps != null, h = ['Jahr'], anyHidden = false;
    bases.forEach(function(b){ h.push('Strategie ' + b[1]); if(withBm) h.push('Benchmark ' + bl[b[0]], 'Differenz ' + b[1]); });
    var yr = ar.map(function(row){
      var r = [String(row.year)];
      bases.forEach(function(b){
        r.push(fmtSignedPct(row['strategy_' + b[0] + '_bps'], 2));
        var a = row['active_' + b[0] + '_bps'];
        if(withBm && a == null) anyHidden = true;
        if(withBm) r.push(fmtSignedPct(row['benchmark_' + b[0] + '_bps'], 2), a == null ? BT_NS : fmtSignedPct(a, 2));
      });
      return r;
    });
    out.push(btEl('div', 'Jahresrenditen', 'font-size:12px;font-weight:700;color:var(--n8);margin:8px 0 6px;text-transform:uppercase;letter-spacing:0.06em'));
    out.push(btTable(h, yr, 'bt-annual-table'));
    if(withBm && anyHidden) btWarn();
    if(tab.rounding_note_text) out.push(btEl('div', tab.rounding_note_text, 'font-size:12px;color:var(--n5)'));
  }
  return out;
}
// Freies Zeitfenster: in der App erlaubt, aber als explorativ beschriftet;
// das Kunden-PDF rechnet nur im festen Standardfenster (422 sonst).
function btWindowLabel(){
  var sy = document.getElementById('bt-start-year'), ey = document.getElementById('bt-end-year');
  return (sy && sy.value) || (ey && ey.value) ? 'Freier Zeitraum: explorativ, nicht für Kundendokumente.' : '';
}
if(typeof btRender === 'function'){
  var _w42BtRender = btRender;
  btRender = function(data){
    _w42BtRender(data);
    var t = typeof document !== 'undefined' && document.getElementById('bt-metrics-table');
    if(!t || !t.parentNode || !data) return;
    var el = document.getElementById('bt-relative');
    if(!el){ el = document.createElement('div'); el.id = 'bt-relative'; el.style.margin = '6px 0 12px';
      t.parentNode.insertBefore(el, t.nextSibling); }
    while(el.firstChild) el.removeChild(el.firstChild);
    var label = btWindowLabel();
    if(label) el.appendChild(btEl('div', label, 'font-size:12px;font-weight:600;color:var(--warn);margin-bottom:4px'));
    btRelativeEls(data).forEach(function(n){ el.appendChild(n); });
  };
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

// PK-36 (H-361 Paket 7): Herkunft der Renditen je Position mit eigenem Fonds
// und je Kennzahl -- Texte vom Server (core/customer_terms.py, wie im PDF),
// ohne interne Kennungen. Nur createElement/textContent (CSP).
function btFundSeriesEls(data){
  var rows = data && data.fund_series_rows, labels = (data && data.fund_series_labels) || {};
  if(!rows || !rows.length || data.blocked) return [];
  var out = [btEl('div', labels.title || '', 'font-size:12px;font-weight:700;color:var(--n8);margin:8px 0 4px;text-transform:uppercase;letter-spacing:0.06em')];
  // Text links, nur «Anteil» (2. Spalte der Positionstabelle) rechts und ohne Umbruch.
  function align(t, share){
    Array.prototype.forEach.call(t.querySelectorAll('th,td'), function(c){
      var right = share && c.cellIndex === 1;
      c.style.textAlign = right ? 'right' : 'left';
      if(right) c.style.whiteSpace = 'nowrap';
    });
    return t;
  }
  out.push(align(btTable(labels.headers || [], rows, 'bt-fund-series-table'), true));
  if(data.fund_metric_origin_rows && data.fund_metric_origin_rows.length){
    out.push(align(btTable(labels.metric_headers || [], data.fund_metric_origin_rows, 'bt-fund-metric-origin'), false));
  }
  return out;
}
if(typeof btRender === 'function'){
  var _pk36BtRender = btRender;
  btRender = function(data){
    _pk36BtRender(data);
    var t = typeof document !== 'undefined' && document.getElementById('bt-metrics-table');
    var old = typeof document !== 'undefined' && document.getElementById('bt-fund-series');
    if(old && old.parentNode) old.parentNode.removeChild(old);
    if(!t || !t.parentNode || !data) return;
    var els = btFundSeriesEls(data);
    if(!els.length) return;
    var el = document.createElement('div'); el.id = 'bt-fund-series'; el.style.margin = '6px 0 12px';
    var after = document.getElementById('bt-relative') || t;
    after.parentNode.insertBefore(el, after.nextSibling);
    els.forEach(function(n){ el.appendChild(n); });
  };
}
