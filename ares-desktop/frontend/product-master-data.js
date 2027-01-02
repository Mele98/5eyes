/**
 * Produkt-Stammdaten und Retrozessions-Offenlegung (Audit 2026-11, Paket P1;
 * Entscheid PO-6, Luecke L1 -- Art. 26 FIDLEG).
 *
 * Ausgelagert aus ares.html (Monolith-Budget, Toleranz 0). ares.html ruft
 * diese Funktionen nur ueber `typeof ...==='function'`-Hooks auf:
 *   - Fondsuniversum: Stammdatenfelder im Formular (#pf-master-data),
 *     Kennzeichen in der Suchtabelle, Export-Button.
 *   - Kostenausweis: Block #cd-retro (Retrozession je empfohlenem Produkt).
 * Grundsatz: leer = nicht erfasst; eine unbekannte Retrozession gilt nie als
 * "keine Retrozession" und wird beim Bearbeiten nie zu einer erfundenen 0.
 */
(function(){
  var L = '<label style="font-size:12px;color:var(--n4);display:block;margin-bottom:2px">';
  var FLAG = '<option value="">nicht erfasst</option><option value="true">ja</option><option value="false">nein</option>';
  var FIELDS_HTML = ''
    + '<div style="grid-column:1/-1;font-size:12px;font-weight:600;color:var(--n6);margin-top:4px">Produkt-Stammdaten (FIDLEG) – leer lassen = nicht erfasst</div>'
    + '<div>' + L + 'Domizil (ISO-Land, z.B. IE)</label><input class="fi" id="pf-domicile" maxlength="40" placeholder="CH oder Schweiz" style="font-size:12px"></div>'
    + '<div>' + L + 'Valor (optional)</label><input class="fi" id="pf-valor" style="font-size:12px"></div>'
    + '<div>' + L + 'Währungsgesichert</label><select class="fsel" id="pf-is-hedged" style="font-size:12px">' + FLAG + '</select></div>'
    + '<div>' + L + 'Absicherungswährung (nur bei ja)</label><input class="fi" id="pf-hedge-currency" maxlength="3" style="font-size:12px"></div>'
    + '<div>' + L + 'TER-Quelle</label><input class="fi" id="pf-ter-source" placeholder="z.B. Basisinformationsblatt" style="font-size:12px"></div>'
    + '<div>' + L + 'TER-Stichtag</label><input class="fi" type="date" id="pf-ter-as-of" style="font-size:11px"></div>'
    + '<div>' + L + 'Retrozession (Bps p.a.; 0 = keine; leer = unbekannt)</label><input class="fi" type="number" min="0" max="1000" step="1" id="pf-retro" style="font-size:11px"></div>'
    + '<div>' + L + 'Retrozession-Quelle (Pflicht bei Satz)</label><input class="fi" id="pf-retro-source" style="font-size:12px"></div>'
    + '<div>' + L + 'Hausprodukt</label><select class="fsel" id="pf-house-product" style="font-size:12px">' + FLAG + '</select></div>'
    + '<div>' + L + 'Ausschüttungsart</label><select class="fsel" id="pf-distribution" style="font-size:12px"><option value="">nicht erfasst</option><option value="accumulating">thesaurierend</option><option value="distributing">ausschüttend</option></select></div>'
    + '<div>' + L + 'Mindestanlage (in Fondswährung, optional)</label><input class="fi" type="number" min="0" step="any" id="pf-min-investment" style="font-size:11px"></div>'
    // Owner-Anforderung P1: eigene Fonds (kotiert/nicht kotiert), Bewertung, Liquiditaetsrhythmus.
    + '<div>' + L + 'Kotierung</label><select class="fsel" id="pf-listing-status" style="font-size:12px"><option value="">nicht erfasst</option><option value="listed">kotiert (ISIN Pflicht)</option><option value="unlisted">nicht kotiert (ohne ISIN: interne ID Pflicht)</option></select></div>'
    + '<div>' + L + 'Interne Produkt-ID (eindeutig je Verwaltung)</label><input class="fi" id="pf-internal-id" maxlength="64" style="font-size:12px"></div>'
    + '<div>' + L + 'Bewertungsquelle</label><select class="fsel" id="pf-price-source" style="font-size:12px"><option value="">nicht erfasst</option><option value="market">Börsenkurs</option><option value="manual_nav">NAV manuell</option><option value="provider">NAV Anbieter</option></select></div>'
    + '<div>' + L + 'NAV-Rhythmus</label><select class="fsel" id="pf-nav-frequency" style="font-size:12px"><option value="">nicht erfasst</option><option value="daily">täglich</option><option value="weekly">wöchentlich</option><option value="monthly">monatlich</option><option value="quarterly">quartalsweise</option></select></div>'
    + '<div>' + L + 'NAV-Stichtag</label><input class="fi" type="date" id="pf-nav-as-of" style="font-size:11px"></div>'
    + '<div>' + L + 'Rücknahmefrist (Tage)</label><input class="fi" type="number" min="0" step="1" id="pf-redemption-days" style="font-size:11px"></div>'
    + '<div>' + L + 'Kündigungsfrist (Tage)</label><input class="fi" type="number" min="0" step="1" id="pf-notice-days" style="font-size:11px"></div>'
    + '<div>' + L + 'Gating möglich</label><select class="fsel" id="pf-has-gating" style="font-size:12px">' + FLAG + '</select></div>'
    + '<div style="grid-column:1/-1">' + L + 'Gating-Bedingungen (optional)</label><input class="fi" id="pf-gating-terms" style="font-size:12px"></div>'
    // H-322 P1-3: Aktien-Beta mit Quelle und Stichtag (Faktorschock, Franken-Ereignisse).
    + '<div>' + L + 'Aktien-Beta (z.B. 1.20; leer = Branchen-/Fondswert)</label><input class="fi" type="number" min="0" max="5" step="0.01" id="pf-equity-beta" style="font-size:11px"></div>'
    + '<div>' + L + 'Beta-Quelle (Pflicht bei Beta)</label><input class="fi" id="pf-beta-source" placeholder="z.B. Factsheet" style="font-size:12px"></div>'
    + '<div>' + L + 'Beta-Stichtag</label><input class="fi" type="date" id="pf-beta-as-of" style="font-size:11px"></div>';

  function ensureFundMasterDataFields(){
    var host = document.getElementById('pf-master-data');
    if (host && !host.getAttribute('data-ready')) {
      host.innerHTML = FIELDS_HTML;
      host.setAttribute('data-ready', '1');
    }
  }
  window.PRODUCT_MASTER_DATA_FIELDS_HTML = FIELDS_HTML;
  window.ensureFundMasterDataFields = ensureFundMasterDataFields;
  if (typeof document !== 'undefined' && document.addEventListener) {
    document.addEventListener('DOMContentLoaded', ensureFundMasterDataFields);
  }
})();

// AUDIT-2026-11 P1 (PO-6, L1): Produkt-Stammdaten im Fondsuniversum.
// Kennzeichnung statt Zwang fuer den Altbestand; eine unbekannte
// Retrozession gilt nie als "keine Retrozession".
function adminFundMasterDataBadges(p){
  var out = '';
  if (p.isin_status === 'missing') {
    out += ' <span class="tag ta" title="Keine ISIN erfasst. Ohne ISIN ist kein Basisinformationsblatt zuordenbar.">ISIN fehlt</span>';
  } else if (p.isin_status === 'invalid') {
    out += ' <span class="tag ta" title="Die erfasste ISIN hat keine gültige Prüfziffer (ISO 6166).">ISIN ungültig</span>';
  }
  if (p.retrocession_status === 'unknown') {
    out += ' <span class="tag ta" title="Kein Retrozessionssatz erfasst. Das Produkt gilt NICHT als retrozessionsfrei; im Kostenausweis erscheint eine Pflichtwarnung.">Retrozession unbekannt</span>';
  } else if (p.retrocession_status === 'present') {
    out += ' <span class="tag tn" title="Quelle: ' + escapeHtml(p.retrocession_source || 'nicht angegeben') + '. Wird im Kostenausweis offengelegt.">Retro ' + escapeHtml(String(p.retrocession_bps)) + ' Bps</span>';
  }
  var gaps = Array.isArray(p.master_data_gaps) ? p.master_data_gaps.filter(function(g){ return g !== 'isin' && g !== 'retrocession_bps'; }) : [];
  if (gaps.length) {
    out += ' <span class="tag tn" title="Fehlende Stammdaten: ' + escapeHtml(gaps.join(', ')) + '">Stammdaten unvollständig</span>';
  }
  return out;
}
// N-861-4: Nachkommastellen je Waehrung (ISO 4217 Minor Units) statt fester
// /100. Unbekannte Codes: 2 (Regelfall).
var CURRENCY_MINOR_DIGITS = {
  BIF:0, CLP:0, DJF:0, GNF:0, ISK:0, JPY:0, KMF:0, KRW:0, PYG:0, RWF:0, UGX:0, UYI:0,
  VND:0, VUV:0, XAF:0, XOF:0, XPF:0,
  BHD:3, IQD:3, JOD:3, KWD:3, LYD:3, OMR:3, TND:3,
  CLF:4, UYW:4
};
function currencyMinorDigits(code){
  var c = String(code || '').trim().toUpperCase();
  return Object.prototype.hasOwnProperty.call(CURRENCY_MINOR_DIGITS, c) ? CURRENCY_MINOR_DIGITS[c] : 2;
}
function adminFillFundMasterData(p){
  if (typeof ensureFundMasterDataFields === 'function') ensureFundMasterDataFields();
  function setVal(id, value){ var el = document.getElementById(id); if (el) el.value = (value === null || value === undefined) ? '' : String(value); }
  function setFlag(id, value){ setVal(id, value === true ? 'true' : (value === false ? 'false' : '')); }
  setVal('pf-domicile', p.domicile);
  setVal('pf-valor', p.valor);
  setFlag('pf-is-hedged', p.is_hedged);
  setVal('pf-hedge-currency', p.hedge_currency);
  setVal('pf-ter-source', p.ter_source);
  setVal('pf-ter-as-of', p.ter_as_of);
  setVal('pf-retro', p.retrocession_bps);
  setVal('pf-retro-source', p.retrocession_source);
  setFlag('pf-house-product', p.is_house_product);
  setVal('pf-distribution', p.distribution_policy);
  setVal('pf-min-investment', p.minimum_investment_minor_units != null ? (Number(p.minimum_investment_minor_units) / Math.pow(10, currencyMinorDigits(p.currency))) : '');
  setVal('pf-listing-status', p.listing_status);
  setVal('pf-internal-id', p.internal_product_id);
  setVal('pf-price-source', p.price_source);
  setVal('pf-nav-frequency', p.nav_frequency);
  setVal('pf-nav-as-of', p.nav_as_of);
  setVal('pf-redemption-days', p.redemption_period_days);
  setVal('pf-notice-days', p.notice_period_days);
  setFlag('pf-has-gating', p.has_gating);
  setVal('pf-gating-terms', p.gating_terms);
  setVal('pf-equity-beta', p.equity_beta_x100 != null ? (Number(p.equity_beta_x100) / 100).toFixed(2) : '');
  setVal('pf-beta-source', p.beta_source);
  setVal('pf-beta-as-of', p.beta_as_of);
}
function adminCollectFundMasterData(payload, editing){
  function val(id){ var el = document.getElementById(id); return el ? String(el.value || '').trim() : ''; }
  function put(field, value){ if (value !== '' && value !== null) payload[field] = value; else if (editing) payload[field] = null; }
  function flag(id){ var v = val(id); return v === 'true' ? true : (v === 'false' ? false : null); }
  var domicile = aresCountryCode(val('pf-domicile'));
  if (domicile.error) return 'Domizil: ' + domicile.error;
  put('domicile', domicile.code);
  put('valor', val('pf-valor'));
  put('is_hedged', flag('pf-is-hedged'));
  put('hedge_currency', val('pf-hedge-currency').toUpperCase());
  put('ter_source', val('pf-ter-source'));
  put('ter_as_of', val('pf-ter-as-of'));
  put('retrocession_source', val('pf-retro-source'));
  put('is_house_product', flag('pf-house-product'));
  put('distribution_policy', val('pf-distribution'));
  put('listing_status', val('pf-listing-status'));
  put('internal_product_id', val('pf-internal-id'));
  put('price_source', val('pf-price-source'));
  put('nav_frequency', val('pf-nav-frequency'));
  put('nav_as_of', val('pf-nav-as-of'));
  put('has_gating', flag('pf-has-gating'));
  put('gating_terms', val('pf-gating-terms'));
  var dayFields = [['pf-redemption-days', 'redemption_period_days', 'Rücknahmefrist'], ['pf-notice-days', 'notice_period_days', 'Kündigungsfrist']];
  for (var i = 0; i < dayFields.length; i++) {
    var raw = val(dayFields[i][0]);
    if (raw === '') { if (editing) payload[dayFields[i][1]] = null; continue; }
    var days = Number(raw);
    if (!Number.isInteger(days) || days < 0) return dayFields[i][2] + ' muss eine ganze Zahl von Tagen sein.';
    payload[dayFields[i][1]] = days;
  }
  if (val('pf-listing-status') === 'unlisted' && !val('pf-isin') && !val('pf-internal-id')) return 'Nicht kotierter Fonds ohne ISIN: bitte eine interne Produkt-ID angeben.';
  if (val('pf-listing-status') === 'listed' && !val('pf-isin')) return 'Kotierter Fonds: bitte die ISIN angeben.';
  var retroRaw = val('pf-retro');
  if (retroRaw !== '') {
    var retro = Number(retroRaw);
    if (!Number.isInteger(retro) || retro < 0 || retro > 1000) return 'Retrozession muss eine ganze Zahl 0–1000 (Bps) sein.';
    if (!val('pf-retro-source')) return 'Bitte die Quelle des Retrozessionssatzes angeben.';
    payload.retrocession_bps = retro;
  } else if (editing) {
    payload.retrocession_bps = null;
  }
  // H-332: das Beta geht als Text an den Server und wird dort mit demselben
  // Parser gelesen wie der CSV-Import (core/product_beta.py: 1.30, 1,30; 1 = 1.00).
  var betaRaw = val('pf-equity-beta');
  if (betaRaw !== '') {
    if (!val('pf-beta-source')) return 'Bitte die Quelle des Aktien-Betas angeben.';
    payload.equity_beta = betaRaw;
    put('beta_source', val('pf-beta-source'));
    put('beta_as_of', val('pf-beta-as-of'));
  } else {
    if (val('pf-beta-source') || val('pf-beta-as-of')) return 'Beta-Quelle und Beta-Stichtag nur zusammen mit einem Aktien-Beta erfassen.';
    if (editing) { payload.equity_beta_x100 = null; payload.beta_source = null; payload.beta_as_of = null; }
  }
  var minRaw = val('pf-min-investment');
  if (minRaw !== '') {
    var minVal = Number(minRaw);
    if (!isFinite(minVal) || minVal < 0) return 'Mindestanlage muss eine nicht-negative Zahl sein.';
    var digits = currencyMinorDigits(val('pf-currency'));
    var minor = minVal * Math.pow(10, digits);
    if (Math.abs(minor - Math.round(minor)) > 1e-6) return 'Mindestanlage: höchstens ' + digits + ' Nachkommastellen für ' + (val('pf-currency').toUpperCase() || 'CHF') + '.';
    payload.minimum_investment_minor_units = Math.round(minor);
  } else if (editing) {
    payload.minimum_investment_minor_units = null;
  }
  return null;
}
async function adminExportFundsCsv(){
  try {
    var token = await API.getToken();
    var base = await API.baseUrl();
    var res = await fetch(base + '/products/export/csv', {
      headers: token ? {'Authorization': 'Bearer ' + token} : {},
    });
    if (!res.ok) throw new Error('HTTP ' + res.status);
    var blob = await res.blob();
    var url = URL.createObjectURL(blob);
    var a = document.createElement('a');
    a.href = url; a.download = 'fondsuniversum-export.csv'; document.body.appendChild(a); a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
  } catch(e) {
    if (window.showAppError) showAppError('Export konnte nicht heruntergeladen werden.');
    else uiAlert({level:'error',message:'Export konnte nicht heruntergeladen werden.'});
  }
}

// AUDIT-2026-11 P1 (L1, Art. 26 FIDLEG): Retrozession je empfohlenem
// Produkt -- eigener Block neben der Kostentabelle (Daten:
// payload.product_retrocessions des Kostenausweises).
// N-861-12: Retro-Betraege immer auf Rappen genau (zwei Nachkommastellen),
// damit Schaetzung und Mandatsbetrag bei Teil-Deckung nie gleich aussehen.
function _retroAmount(rappen, currency){
  var unit = String(currency || '').toUpperCase().trim();
  if (!unit) return '—';  // G7 N4: Waehrung unbekannt -> keine geratene Einheit
  // G7 N-894-13: gemeinsamer Formatter (Half-up, Rappen-genau, hoechstens ISO-Stellen).
  return AresRounding.formatStoredAmount(Number(rappen || 0), unit, 2, {typography: 'plain'});
}
// K-25c: Mehrwertsteuer auf Dienstleistungskosten -- Netto, MWST und Brutto je
// Turnus aus payload.vat (keine Rechnung hier). Ohne payload.vat (Firma nicht
// steuerpflichtig) bleibt der Block unsichtbar.
function costVatRows(data){
  var vat=data&&data.vat, rows=[];
  if(!vat||vat.rate_bps==null||data.evidence_status==='blocked') return rows;
  var currency=String(data.currency||'').toUpperCase().trim();
  [['annual','Laufend p.a.'],['one_time','Einmalig']].forEach(function(p){
    var part=vat[p[0]];
    if(!part||!part.net_rappen) return;
    rows.push([p[1], _retroAmount(part.net_rappen, currency), _retroAmount(part.vat_rappen, currency), _retroAmount(part.gross_rappen, currency)]);
  });
  return rows;
}
function renderCostVat(data, anchor){
  var box=document.getElementById('cd-vat');
  if(!box){
    box=document.createElement('div'); box.id='cd-vat'; box.style.cssText='display:none;margin-top:12px;font-size:12px';
    anchor.parentNode.insertBefore(box, anchor);
  }
  var rows=costVatRows(data);
  box.textContent=''; box.style.display=rows.length?'':'none';
  if(!rows.length) return;
  var head=document.createElement('div'); head.style.cssText='font-weight:600;margin-bottom:6px';
  head.textContent='Mehrwertsteuer auf Dienstleistungskosten';
  box.appendChild(head);
  [['Dienstleistungskosten','Netto (exkl. MWST)','MWST '+fmtPct(Number(data.vat.rate_bps),2),'Brutto (inkl. MWST)']].concat(rows).forEach(function(cells, index){
    var row=document.createElement('div');
    row.style.cssText='display:grid;grid-template-columns:1.4fr 1fr 1fr 1fr;gap:8px;padding:7px 10px;border-bottom:1px solid var(--b1);'+(index?'':'font-weight:600;color:var(--n5)');
    cells.forEach(function(text, col){
      var cell=document.createElement('div'); if(col) cell.style.textAlign='right';
      cell.textContent=text; row.appendChild(cell);
    });
    box.appendChild(row);
  });
}

/* H-314 W4-3: Gebuehrenstaffel und «Wirkung der Kosten über die Zeit».
 * Zellen und Texte kommen fertig vom Server (cost_impact_over_time,
 * fee_schedule); hier wird nichts gerechnet. */
function _costEl(tag, css, text){
  var el=document.createElement(tag); if(css) el.style.cssText=css;
  if(text!=null) el.textContent=String(text); return el;
}
function renderCostImpact(data, anchor){
  var box=document.getElementById('cd-impact');
  if(!box){
    box=_costEl('div','display:none;margin-top:12px;font-size:12px'); box.id='cd-impact';
    box.setAttribute('data-testid','cd-impact');
    anchor.parentNode.insertBefore(box, anchor.nextSibling);
  }
  box.textContent='';
  var sched=data.fee_schedule, block=data.cost_impact_over_time;
  var blocked=data.evidence_status==='blocked'||data.data_pending;
  if(!blocked&&sched&&Array.isArray(sched.texts)&&sched.texts.length){
    box.appendChild(_costEl('div','margin-bottom:8px',sched.texts.join(' ')));
  }
  if(!blocked&&block){
    box.appendChild(_costEl('div','font-weight:600;margin-bottom:6px',block.title||''));
    if(block.intro) box.appendChild(_costEl('div','margin-bottom:6px;color:var(--n6)',block.intro));
    var rows=Array.isArray(block.rows)?block.rows:[];
    if(rows.length){
      var table=_costEl('div','border:1px solid var(--b1);border-radius:var(--r);overflow:hidden');
      table.setAttribute('data-testid','cd-impact-table');
      [block.columns||[]].concat(rows.map(function(r){return r.cells||[];})).forEach(function(cells, index){
        var row=_costEl('div','display:grid;grid-template-columns:50px repeat(4,1fr) 110px;gap:8px;padding:7px 10px;border-bottom:1px solid var(--b1);'+(index?'':'font-weight:600;color:var(--n5)'));
        cells.forEach(function(text, col){ var c=_costEl('div', col?'text-align:right':'', text); row.appendChild(c); });
        table.appendChild(row);
      });
      box.appendChild(table);
    }
    var notes=Array.isArray(block.notes)?block.notes.filter(Boolean):[];
    if(notes.length){ var ul=_costEl('ul','margin:6px 0 0 16px;padding:0;color:var(--n5)'); notes.forEach(function(t){ ul.appendChild(_costEl('li','',t)); }); box.appendChild(ul); }
  }else if(!blocked&&data.cost_impact_note){
    box.appendChild(_costEl('div','color:var(--n5)',data.cost_impact_note));
  }
  box.style.display=box.childNodes.length?'':'none';
}

function renderCostRetrocessions(data){
  var box=document.getElementById('cd-retro');
  if(!box) return;
  renderCostVat(data||{}, box);
  renderCostImpact(data||{}, box);
  var block=data&&data.product_retrocessions;
  var lines=(block&&Array.isArray(block.lines))?block.lines:[];
  if(!lines.length||data.evidence_status==='blocked'){ box.style.display='none'; box.innerHTML=''; return; }
  var currency=String(data.currency||'').toUpperCase().trim();
  var head=block.complete
    ? '<div style="font-weight:600;margin-bottom:6px">Retrozessionen je Produkt</div>'
    : '<div style="font-weight:600;margin-bottom:6px;color:var(--neg)">Retrozessionen je Produkt – Pflichtangaben unvollständig</div>';
  box.style.display='';
  box.innerHTML=head+'<div style="border:1px solid var(--b1);border-radius:var(--r);overflow:hidden;font-size:12px">'
    +lines.map(function(line){
      var rate=line.status==='unknown'?'unbekannt':(line.status==='none'?'keine':fmtPct(Number(line.rate_bps),2));
      var amount=line.status==='present'?'geschätzt '+_retroAmount(line.estimated_annual_rappen, currency):'—';
      if(line.status==='present'&&line.covered_by_mandate_entry&&line.mandate_disclosed_rappen) amount+=' / aufgeklärt '+_retroAmount(line.mandate_disclosed_rappen, currency);
      if(line.status==='present'&&line.mandate_disclosed_other_rappen) amount+=' / offengelegt (einmalig bzw. ohne Frequenz) '+_retroAmount(line.mandate_disclosed_other_rappen, currency)+', deckt die jährliche Retrozession nicht';
      var flagged=line.status==='unknown'||line.requires_resolution;
      return '<div style="display:grid;grid-template-columns:1.4fr 80px 200px 1.4fr;gap:8px;padding:7px 10px;border-bottom:1px solid var(--b1);'+(flagged?'border-left:3px solid var(--neg);':'')+'">'
        +'<div>'+escapeHtml(String(line.product_name||''))+'</div>'
        +'<div style="text-align:right">'+escapeHtml(rate)+'</div>'
        +'<div style="text-align:right">'+escapeHtml(amount)+'</div>'
        +'<div style="font-size:12px;color:var(--n5)">'+escapeHtml(String(line.treatment_label||''))+'</div>'
        +'</div>';
    }).join('')+'</div>';
}

/* H-282 §8 P2: Laenderfelder nahmen nur 2 Zeichen an; "Schweiz" wurde zu "SC"
 * (Seychellen) gekuerzt und still gespeichert. aresCountryCode nimmt den
 * ISO-Code (2 Buchstaben) oder einen gaengigen Laendernamen (de/en/fr/it) und
 * liefert {code} oder {error}; nie eine geratene Kuerzung. */
var ARES_COUNTRY_NAMES = {
  schweiz: 'CH', suisse: 'CH', svizzera: 'CH', switzerland: 'CH', liechtenstein: 'LI',
  deutschland: 'DE', germany: 'DE', allemagne: 'DE', germania: 'DE',
  oesterreich: 'AT', austria: 'AT', autriche: 'AT', frankreich: 'FR', france: 'FR', francia: 'FR',
  italien: 'IT', italy: 'IT', italie: 'IT', italia: 'IT', irland: 'IE', ireland: 'IE', irlande: 'IE',
  luxemburg: 'LU', luxembourg: 'LU', lussemburgo: 'LU', niederlande: 'NL', netherlands: 'NL', holland: 'NL',
  belgien: 'BE', belgium: 'BE', spanien: 'ES', spain: 'ES', portugal: 'PT', grossbritannien: 'GB',
  vereinigteskoenigreich: 'GB', unitedkingdom: 'GB', england: 'GB', usa: 'US', vereinigtestaaten: 'US',
  unitedstates: 'US', kanada: 'CA', canada: 'CA', japan: 'JP', china: 'CN', schweden: 'SE', sweden: 'SE',
  norwegen: 'NO', norway: 'NO', daenemark: 'DK', denmark: 'DK', finnland: 'FI', finland: 'FI',
  polen: 'PL', poland: 'PL', jersey: 'JE', guernsey: 'GG', caymaninseln: 'KY', caymanislands: 'KY',
  singapur: 'SG', singapore: 'SG', hongkong: 'HK', australien: 'AU', australia: 'AU', monaco: 'MC'
};
function aresCountryCode(text) {
  var raw = String(text == null ? '' : text).trim();
  if (!raw) return { code: '' };
  if (/^[A-Za-z]{2}$/.test(raw)) return { code: raw.toUpperCase() };
  var key = raw.toLowerCase().replace(/ä/g, 'ae').replace(/ö/g, 'oe').replace(/ü/g, 'ue').replace(/[^a-z]/g, '');
  if (ARES_COUNTRY_NAMES[key]) return { code: ARES_COUNTRY_NAMES[key] };
  return { error: '«' + raw + '» ist kein bekanntes Land. Bitte den ISO-Code mit 2 Buchstaben angeben (z.B. CH, IE, LU).' };
}
