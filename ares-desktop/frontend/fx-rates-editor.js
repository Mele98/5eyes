/* Ares -- Wechselkurs-Editor (Administration), CCX-P3-FX (N-909-11). Belegt ist
 * ein Kurs nur, wenn ihn jemand erfasst oder bestaetigt; Ersatzkurse sind nur
 * Platzhalter. Gesendet werden geaenderte bzw. als "Kurs geprueft" bestaetigte
 * Zeilen (Quelle "Manual", angezeigt als "manuell", KN-U E2E2-14). */
function fxSourceText(s){s=String(s==null?'':s);return s.toLowerCase()==='manual'?'manuell':s;}
function fxIsSubstituteSource(source){
  return String(source==null?'':source).trim().toLowerCase()==='default'||String(source==null?'':source).trim()==='';
}
// Rein: Zeilen {currency,value,original,confirmed} -> PUT-Payload; nur geaenderte
// oder bestaetigte. S14-01: Kurs exakt als Text
function fxRatesSavePayload(rows){
  var out=[];
  (rows||[]).forEach(function(row){
    var ccy=String(row&&row.currency||'').toUpperCase().trim();
    if(!ccy||ccy==='CHF')return;
    var raw=String(row.value==null?'':row.value).trim();
    if(!raw)return; // Platzhalter ohne Eingabe: nichts
    var rate=Number(raw);
    if(!isFinite(rate)||rate<=0)return;
    var original=String(row.original==null?'':row.original).trim();
    var changed=!original||Number(original)!==rate;
    var confirmed=row.confirmed===true;
    if(!changed&&!confirmed)return;
    var entry={currency:ccy,rate:/^\d+(\.\d+)?$/.test(raw)?raw:rate,source:'Manual'};
    if(confirmed)entry.confirm_current=true;
    out.push(entry);
  });
  return {rates:out};
}
async function loadAdminFxRates(){
  var grid=document.getElementById('admin-fx-rates-grid');
  var status=document.getElementById('admin-fx-rates-status');
  if(!grid)return;
  grid.innerHTML='<div style="grid-column:span 4;font-size:12px;color:var(--n5);text-align:center;padding:8px">Lädt...</div>';
  if(status)status.textContent='';
  try{
    var rates=await API.get('/fx-rates/current');
    if(!Array.isArray(rates)){rates=[];}
    grid.innerHTML='';
    rates.forEach(function(entry){
      var ccy=String(entry.currency||'').toUpperCase();
      if(ccy==='CHF')return; // CHF nicht editierbar (immer 1.0)
      var rate=Number(entry.rate||0);
      var substitute=fxIsSubstituteSource(entry.source);
      var shown=rate>0?String(rate):'';
      var hint=substitute
        ?'<span style="color:var(--neg);font-weight:600">Ersatzkurs – nicht belegt</span>'
        :'<span style="color:var(--n3);font-weight:400">('+escapeHtml(fxSourceText(entry.source))+', '+escapeHtml(String(entry.valid_from||'').slice(0,10))+')</span>';
      var cell=document.createElement('div');
      cell.innerHTML='<label style="font-size:12px;color:var(--n4);display:block;margin-bottom:2px">'+escapeHtml(ccy)+' '+hint+'</label>'+
        '<input class="fi admin-fx-rate-input" data-currency="'+escapeHtml(ccy)+'" data-original="'+(substitute?'':escapeHtml(shown))+'" type="number" step="any" min="0" '+
        (substitute?'placeholder="'+escapeHtml(shown)+'" value=""':'value="'+escapeHtml(shown)+'"')+' style="font-size:12px">'+
        '<label style="font-size:12px;color:var(--n4);display:flex;gap:4px;align-items:center;margin-top:2px">'+
        '<input type="checkbox" class="admin-fx-rate-confirm" data-currency="'+escapeHtml(ccy)+'"> Kurs geprüft (Quelle manuell, Datum heute)</label>';
      grid.appendChild(cell);
    });
    if(status)status.textContent='Geladen: '+rates.length+' Wechselkurse. Ersatzkurse sind nur Platzhalter und werden nie gespeichert.';
  }catch(e){
    grid.innerHTML='<div style="grid-column:span 4;color:var(--neg);font-size:12px">Fehler beim Laden: '+escapeHtml(String(e&&(e.detail||e.message)||'?'))+'</div>';
  }
}
function adminFxRateRows(){
  var inputs=document.querySelectorAll('.admin-fx-rate-input');
  var confirms={};
  document.querySelectorAll('.admin-fx-rate-confirm').forEach(function(box){
    confirms[String(box.getAttribute('data-currency')||'')]=box.checked===true;
  });
  var rows=[];
  for(var i=0;i<inputs.length;i++){
    var el=inputs[i];
    var ccy=el.getAttribute('data-currency');
    rows.push({currency:ccy,value:el.value,original:el.getAttribute('data-original'),confirmed:confirms[ccy]===true});
  }
  return rows;
}
async function saveAdminFxRates(){
  var status=document.getElementById('admin-fx-rates-status');
  var payload=fxRatesSavePayload(adminFxRateRows());
  if(!payload.rates.length){
    if(status){status.textContent='Keine geänderten oder als geprüft bestätigten Kurse.';status.style.color='var(--neg)';}
    return;
  }
  if(status){status.textContent='Speichert...';status.style.color='var(--n5)';}
  try{
    await API.put('/fx-rates',payload);
    if(status){
      status.textContent='Gespeichert: '+payload.rates.length+' Kurse.';
      status.style.color='var(--pos)';
    }
    try{if(window.showAppSuccess)showAppSuccess('Wechselkurse gespeichert',{title:'FX-Rates'});}catch(noticeErr){}
    await loadAdminFxRates();
  }catch(e){
    var msg=parseApiError(e,'FX-Rates konnten nicht gespeichert werden.');
    if(status){status.textContent=msg;status.style.color='var(--neg)';}
    try{if(window.showAppError)showAppError(msg);}catch(noticeErr){}
  }
}

/* K-40 (H-282): Inflationspfad-Planer der Kapitalmarktannahmen, aus ares-main-12.js hierher verschoben.
 * Er zeigte und speicherte fest 5 Jahre; ein 15-Jahres-Pfad wurde beim Speichern
 * still gekuerzt. Jetzt so viele Zeilen wie gespeicherte Jahre ab Basisjahr (mind. 5);
 * fehlende Jahre uebernehmen den letzten bekannten Wert. */
function adminInflationRowCount(parsed, baseYear) {
  var years = Object.keys(parsed || {}).map(Number).filter(function(y) { return y >= baseYear; });
  return Math.max(5, years.length ? Math.max.apply(null, years) - baseYear + 1 : 0);
}
function adminLastInflationValue(parsed, fallback, year) {
  var known = Object.assign({}, fallback, parsed || {});
  var prior = Object.keys(known).map(Number).filter(function(y) { return y < Number(year); }).sort(function(a, b) { return a - b; });
  return prior.length ? known[String(prior[prior.length - 1])] : null;
}
function adminEl(tag, css, text) {
  var node = document.createElement(tag);
  if (css) node.style.cssText = css;
  if (text != null) node.textContent = String(text);
  return node;
}
// Aufbau per createElement/textContent (keine HTML-Einfuegestelle, H-217).
function renderAdminInflationPlanner(rawJson) {
  var container = document.getElementById('admin-cma-inflation-grid');
  if (!container) return;
  var baseYear = adminCmaBaseYear();
  var parsed = adminNormalizeInflationPath(rawJson);
  if (parsed === null) parsed = {};
  var fallback = adminDefaultInflationPath(baseYear);
  var rows = adminInflationRowCount(parsed, baseYear), cells = [], chips = [];
  container.setAttribute('data-years', String(rows));
  for (var idx = 0; idx < rows; idx += 1) {
    var year = String(baseYear + idx);
    var value = parsed[year];
    if (value == null) value = fallback[year] != null ? fallback[year] : adminLastInflationValue(parsed, fallback, year);
    var row = adminEl('div', 'display:grid;grid-template-columns:70px 1fr;gap:8px;align-items:center;padding:6px 0;border-bottom:1px solid var(--b1)');
    var label = adminEl('div', 'font-size:12px;color:var(--n5);font-weight:600', year);
    label.id = 'admin-cma-infl-year-' + idx;
    var input = adminEl('input', 'font-size:12px');
    input.className = 'fi'; input.id = 'admin-cma-infl-value-' + idx; input.type = 'number'; input.step = '0.1';
    input.value = adminBpsToPercentValue(value);
    row.appendChild(label); row.appendChild(input); cells.push(row);
    var chip = adminEl('span', 'display:inline-flex;gap:4px;align-items:center;padding:4px 7px;border:1px solid var(--b1);border-radius:999px;background:var(--surface);font-size:12px;color:var(--n6)');
    chip.appendChild(adminEl('strong', 'color:var(--n8)', year));
    chip.appendChild(document.createTextNode(adminPercentLabelFromBps(value)));
    chips.push(chip);
  }
  container.replaceChildren.apply(container, cells);
  var preview = document.getElementById('admin-cma-inflation-preview');
  if (preview) preview.replaceChildren.apply(preview, chips);
}
function adminCollectInflationPathJsonFromPlanner() {
  var payload = {}, grid = document.getElementById('admin-cma-inflation-grid'), rows = Number(grid && grid.getAttribute('data-years')) || 5;
  for (var idx = 0; idx < rows; idx += 1) {
    var yearEl = document.getElementById('admin-cma-infl-year-' + idx);
    var year = yearEl ? String(yearEl.textContent || '').trim() : '';
    var value = adminPercentInputToBps('admin-cma-infl-value-' + idx);
    if (year && value != null) payload[year] = value;
  }
  return Object.keys(payload).length ? JSON.stringify(payload, null, 2) : null;
}

/* K-48 (H-282): Historische Jahresrenditen (Admin), aus ares-main-12.js hierher.
 * Eingabe in Prozent mit hoechstens 2 Dezimalen (12.5 = 1250 BPS); vorher BPS mit
 * parseInt -> "12.5" wurde still zu 12 BPS. Jedes Jahr vom aeltesten gespeicherten
 * bis zum laufenden Jahr hat eine Zeile, auch ein noch leeres Vorjahr. */
function adminAnnualReturnYears(data, curYear) {
  var years = Object.keys(data || {}).map(Number).filter(function(y) { return Number.isFinite(y); });
  var oldest = years.length ? Math.min.apply(null, years) : curYear - 1;
  var out = [];
  for (var y = curYear; y >= Math.min(oldest, curYear - 1); y -= 1) out.push(y);
  return out;
}
function adminPercentTextToBps(text) {
  var raw = String(text == null ? '' : text).trim().replace(',', '.');
  var m = /^(-?)(\d+)(?:\.(\d{1,2}))?$/.exec(raw);
  if (!m) return null;
  // Exakt aus den Ziffern (keine Gleitkomma-Rundung): 12.5 -> 1250, 0.07 -> 7.
  var bps = Number(m[2]) * 100 + Number(((m[3] || '') + '00').slice(0, 2));
  return m[1] ? -bps : bps;
}
// Aufbau per createElement/textContent (keine HTML-Einfuegestelle, H-217).
async function loadAdminAnnualReturns() {
  var gridEl = document.getElementById('admin-ar-grid');
  var errEl  = document.getElementById('admin-ar-error');
  if (!gridEl) return;
  gridEl.replaceChildren(adminEl('span', 'color:var(--n4);font-size:12px', 'Wird geladen…'));
  if (errEl) errEl.style.display = 'none';
  try {
    var data = await API.get('/admin/system/annual-returns');
    var ACS = ['Aktien','Obligationen','Immobilien','Liquiditaet','Alternative'];
    var years = adminAnnualReturnYears(data, new Date().getFullYear());
    var th = 'padding:5px 8px;font-size:12px;color:var(--n4);font-weight:600;border-bottom:1px solid var(--b1);';
    var table = adminEl('table', 'border-collapse:collapse;width:100%;');
    var head = adminEl('tr', 'background:var(--bg2);');
    head.appendChild(adminEl('th', th + 'text-align:left;', 'Jahr'));
    var LABEL = {Liquiditaet: 'Liquidität'};
    ACS.forEach(function(ac) { head.appendChild(adminEl('th', th + 'text-align:right;', (LABEL[ac] || ac) + ' %')); });
    var thead = adminEl('thead'); thead.appendChild(head); table.appendChild(thead);
    var tbody = adminEl('tbody');
    years.forEach(function(y) {
      var tr = adminEl('tr', 'border-bottom:1px solid var(--b1);');
      tr.appendChild(adminEl('td', 'padding:5px 8px;font-size:12px;color:var(--n5);font-weight:600;', y));
      ACS.forEach(function(ac) {
        var cell = data[String(y)] && data[String(y)][ac];
        var input = adminEl('input', 'font-size:12px;text-align:right;width:80px;padding:3px 6px;');
        input.type = 'text'; input.inputMode = 'decimal'; input.className = 'fi'; input.placeholder = '%';
        input.setAttribute('data-ar-year', String(y)); input.setAttribute('data-ar-ac', ac);
        input.value = (cell && cell.return_bps != null) ? String(Number(cell.return_bps) / 100) : '';
        var td = adminEl('td', 'padding:3px 4px;'); td.appendChild(input); tr.appendChild(td);
      });
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    // H-341 P2-D: automatisch abgerufene Werte ohne Kalendernachweis benennen.
    var unproven = [];
    years.forEach(function(y) { ACS.forEach(function(ac) {
      var c = data[String(y)] && data[String(y)][ac];
      if (c && c.year_end_unproven) unproven.push((LABEL[ac] || ac) + ' ' + y);
    }); });
    if (unproven.length) {
      var note = adminEl('div', 'margin-bottom:8px;font-size:12px;color:var(--warn,#b45309);',
        'Nicht belegt, Backtest gesperrt: ' + unproven.join(', ') + '. Diese Werte wurden automatisch abgerufen, bevor der '
        + 'Jahresendkurs am letzten Handelstag nachgewiesen wurde. Bitte den Backfill mit «überschreiben» neu laden.');
      note.id = 'admin-ar-unproven';
      gridEl.replaceChildren(note, table);
    } else {
      gridEl.replaceChildren(table);
    }
  } catch(e) {
    gridEl.replaceChildren();
    if (errEl) { errEl.textContent = 'Fehler: ' + (e.message||e); errEl.style.display='block'; }
  }
}
async function saveAdminAnnualReturns() {
  var btn = document.getElementById('btn-admin-ar-save');
  var errEl = document.getElementById('admin-ar-error');
  var inputs = document.querySelectorAll('[data-ar-year][data-ar-ac]');
  var errors = [];
  var rows = [];
  inputs.forEach(function(inp) {
    var val = inp.value.trim();
    if (val === '') return;
    var bps = adminPercentTextToBps(val);
    if (bps == null) { errors.push('Ungültiger Wert für ' + inp.dataset.arAc + ' ' + inp.dataset.arYear + ': «' + val + '» (Prozent, höchstens 2 Dezimalen, z.B. 12.5)'); return; }
    rows.push({ year: inp.dataset.arYear, ac: inp.dataset.arAc, bps: bps });
  });
  if (errors.length) {
    if (errEl) { errEl.textContent = errors.join('\n'); errEl.style.display = 'block'; }
    return;
  }
  if (!(await adminConfirmRisk(
    'Historische Jahresrenditen speichern?',
    'Diese Werte verändern die theoretische Drift seit Strategie-Snapshot und können historische Review-Ampeln rückwirkend beeinflussen.'
  ))) return;
  if (btn) { btn.disabled = true; btn.textContent = 'Speichert…'; }
  if (errEl) errEl.style.display = 'none';
  var saved = 0;
  await Promise.allSettled(rows.map(function(row) {
    return API.put('/admin/system/annual-returns/' + row.year + '/' + row.ac, { return_bps: row.bps, source: 'admin' })
      .then(function(){ saved++; })
      .catch(function(e){ errors.push(row.ac + ' ' + row.year + ': ' + (e.message||e)); });
  }));
  if (btn) { btn.disabled = false; btn.textContent = 'Speichern'; }
  if (errors.length) {
    if (errEl) { errEl.textContent = errors.join('\n'); errEl.style.display = 'block'; }
  } else {
    showAdminResult('\u2713 ' + saved + ' Jahresrenditen gespeichert.', false);
  }
}
