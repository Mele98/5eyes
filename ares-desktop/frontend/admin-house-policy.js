/**
 * Hauspolitik & Freigaben (H-206 S1/S2/S3) -- Gebuehrenvereinbarung und
 * IC-Freigabe der Risikoparameter ueber Referenzpakete.
 *
 * Eigenes Modul neben dem Monolithen (Monolith-Budget, Toleranz 0). Die
 * Eingabefelder der Gebuehrenvereinbarung stehen in ares.html (sec-fees);
 * dieses Modul ergaenzt je Feld «nicht anwendbar» und die Prozentanzeige,
 * laedt/speichert ueber die bestehenden Policy-Endpunkte und fuellt sec-refpkg.
 *
 * Regeln (vom Server durchgesetzt, hier nur gespiegelt):
 * - Gebuehren in ganzen Basispunkten 0..10000; leer = nicht erfasst; 0 = bewusst
 *   keine Gebuehr; «nicht anwendbar» ausdruecklich. Keine vorbelegten Werte.
 * - Speichern erzeugt/aendert nur einen Entwurf; wirksam erst nach Aktivieren.
 * - Referenzpakete: Datei per Auswahl lesen (kein Pfad), Entwurf -> Einreichen ->
 *   Freigabe durch eine ZWEITE berechtigte Person -> Policy-Version aktivieren.
 */
(function(){
  'use strict';

  var FEES = [
    ['default_advisory_fee_bps', 'fee-default-advisory-bps'],
    ['management_fee_bps', 'fee-management-bps'],
    ['custody_fee_bps', 'fee-custody-bps'],
    ['platform_fee_bps', 'fee-platform-bps'],
    ['onboarding_fee_bps', 'fee-onboarding-bps'],
    ['entry_fee_bps', 'fee-entry-bps']
  ];
  var ANNUAL = ['default_advisory_fee_bps', 'management_fee_bps', 'custody_fee_bps', 'platform_fee_bps'];
  var STATUS = {DRAFT: 'Entwurf', SUBMITTED: 'eingereicht – wartet auf zweite Person', RELEASED: 'freigegeben',
    REJECTED: 'abgelehnt', REVOKED: 'widerrufen', SUPERSEDED: 'durch neuere Fassung ersetzt'};
  var REASONS = {
    IC_FOUR_EYES_REQUIRED: 'Die Freigabe braucht eine zweite berechtigte Person (nicht wer vorbereitet oder eingereicht hat).',
    REFERENCE_PACKAGE_HASH_MISMATCH: 'Der Prüfwert passt nicht – bitte neu laden.',
    REFERENCE_PACKAGE_STATE_INVALID: 'In diesem Zustand nicht möglich – bitte neu laden.',
    REFERENCE_PACKAGE_CONFLICT: 'Konflikt mit einer bestehenden Fassung.',
    REFERENCE_DATA_PACKAGE_INVALID: 'Das Paket ist ungültig.',
    IC_RELEASE_REVOKED: 'Die IC-Freigabe wurde widerrufen.',
    IC_RELEASE_SUPERSEDED: 'Die IC-Freigabe ist durch eine neuere Fassung ersetzt.',
    FEE_AGREEMENT_INCOMPLETE: 'Die Gebührenvereinbarung ist unvollständig.',
    FEE_AGREEMENT_INVALID: 'Die Gebührenvereinbarung ist ungültig.',
    RISK_SCORE_FIRM_MINIMUM_INVALID: 'Der gespeicherte Mindestscore ist ungültig – Korrektur erforderlich. '
      + 'Vermögensverwaltungsmandate sind gesperrt, bis ein gültiger Wert gespeichert ist.'
  };
  var state = {policies: [], target: null, packages: [], open: {}};

  function el(id){ return document.getElementById(id); }
  function esc(v){
    if (typeof escapeHtml === 'function') return escapeHtml(String(v == null ? '' : v));
    return String(v == null ? '' : v).replace(/[&<>"']/g, function(c){
      return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];
    });
  }
  function errorText(e, fallback){
    var d = e && e.detail;
    // API.fetch liefert ``detail`` als Text; Reason-Code und Befundliste stehen im Rohtext.
    try {
      var parsed = e && e.body ? JSON.parse(e.body) : null;
      if (parsed && parsed.detail && typeof parsed.detail === 'object') d = parsed.detail;
    } catch (ignore) { /* Rohtext ist kein JSON: Text-Detail verwenden */ }
    if (d && typeof d === 'object') {
      var head = REASONS[d.reason_code] || d.message || fallback;
      var more = Array.isArray(d.problems) ? d.problems : (Array.isArray(d) ? d.map(function(x){ return x && x.msg; }) : []);
      if (d.message && REASONS[d.reason_code] && d.message !== head) more = [d.message].concat(more);
      return head + (more.length ? ' – ' + more.filter(Boolean).slice(0, 8).join(' · ') : '');
    }
    return (typeof parseApiError === 'function') ? parseApiError(e, fallback) : String(fallback);
  }
  function fail(e, fallback, target){
    var text = errorText(e, fallback);
    if (target) { target.textContent = text; target.style.color = 'var(--neg)'; }
    if (typeof showAppError === 'function') showAppError(text);
  }
  function ok(text){ if (typeof showAppSuccess === 'function') showAppSuccess(text); }
  async function confirmRisk(title, body){
    if (typeof adminConfirmRisk === 'function') return adminConfirmRisk(title, body);
    return false;
  }
  function pct(bps){
    if (bps === '' || bps == null || isNaN(Number(bps))) return '';
    // Gemeinsamer Prozent-Formatter des Monolithen (Rundungs-Policy, keine eigene Rundungsstelle).
    return (typeof fmtPct === 'function') ? fmtPct(Number(bps), 2) : String(bps) + ' bps';
  }

  // ---------------------------------------------------------------- Gebuehren
  function decorateFeeInputs(){
    FEES.forEach(function(f){
      var input = el(f[1]);
      if (!input || el(f[1] + '-na')) return;
      var row = document.createElement('div');
      row.style.cssText = 'display:flex;gap:10px;align-items:center;font-size:12px;color:var(--n5);margin-top:4px';
      row.innerHTML = '<span id="' + f[1] + '-pct"></span>'
        + '<label style="display:flex;gap:4px;align-items:center"><input type="checkbox" id="' + f[1] + '-na"> nicht anwendbar</label>';
      input.parentNode.appendChild(row);
      input.addEventListener('input', refreshFeeHints);
      el(f[1] + '-na').addEventListener('change', refreshFeeHints);
    });
    if (el('btn-fee-save')) el('btn-fee-save').addEventListener('click', saveFees);
    if (el('btn-fee-activate')) el('btn-fee-activate').addEventListener('click', activateTarget);
    mountVat();
    // H-324 P1-1 (d): Staffel-Editor (eigenes Modul admin-fee-schedule.js).
    if (window.AresFeeSchedule && el('fee-gaps')) window.AresFeeSchedule.mount(el('fee-vat') || el('fee-gaps'), refreshFeeHints);
  }

  // ------------------------------------------------- Mehrwertsteuer (K-25c)
  // MWST-Status der Firma (PUT /tenants/me, protokolliert). Ausgeschaltet zeigt
  // der Kostenausweis keine MWST; eingeschaltet Netto, MWST und Brutto.
  function node(tag, props, children){
    var n = document.createElement(tag), key;
    for (key in (props || {})) { if (key === 'style') n.style.cssText = props[key]; else if (key === 'text') n.textContent = props[key]; else n.setAttribute(key, props[key]); }
    (children || []).forEach(function(c){ n.appendChild(c); });
    return n;
  }
  function mountVat(){
    var gaps = el('fee-gaps');
    if (!gaps || el('fee-vat')) return;
    var box = node('fieldset', {id: 'fee-vat', style: 'border:1px solid var(--b1);border-radius:var(--r);padding:10px 12px;font-size:12px;line-height:1.6'}, [
      node('legend', {style: 'font-weight:600;padding:0 4px', text: 'Mehrwertsteuer'}),
      node('label', {'for': 'fee-vat-liable', style: 'display:flex;gap:8px;align-items:flex-start;cursor:pointer'}, [
        node('input', {type: 'checkbox', id: 'fee-vat-liable', 'aria-describedby': 'fee-vat-help'}),
        node('span', {style: 'font-weight:600', text: 'Unsere Firma ist mehrwertsteuerpflichtig'})
      ]),
      node('div', {id: 'fee-vat-help', style: 'color:var(--n6);margin:6px 0 0 24px', text:
        'Nur einschalten, wenn Ihre Firma im MWST-Register eingetragen ist. Die Gebührensätze oben gelten dann als Nettosätze; '
        + 'der Kostenausweis zeigt die Dienstleistungskosten netto, die Mehrwertsteuer und den Bruttobetrag getrennt. '
        + 'Ausgeschaltet wird keine Mehrwertsteuer ausgewiesen. Jede Änderung wird im Protokoll festgehalten.'}),
      node('div', {style: 'display:flex;gap:10px;align-items:center;margin:8px 0 0 24px;flex-wrap:wrap'}, [
        node('label', {'for': 'fee-vat-rate', text: 'MWST-Satz in Basispunkten'}),
        node('input', {'class': 'fi', id: 'fee-vat-rate', type: 'number', min: '1', max: '3000', step: '1', inputmode: 'numeric', style: 'width:110px'}),
        node('span', {id: 'fee-vat-pct', style: 'color:var(--n5)'}),
        node('button', {'class': 'btn', type: 'button', id: 'btn-fee-vat-save', text: 'MWST-Status speichern'})
      ]),
      node('div', {id: 'fee-vat-status', role: 'status', style: 'margin:6px 0 0 24px'})
    ]);
    gaps.parentNode.insertBefore(box, gaps);
    el('fee-vat-liable').addEventListener('change', refreshVat);
    el('fee-vat-rate').addEventListener('input', refreshVat);
    el('btn-fee-vat-save').addEventListener('click', saveVat);
  }
  function refreshVat(){
    var on = !!(el('fee-vat-liable') || {}).checked, rate = el('fee-vat-rate'), out = el('fee-vat-pct');
    if (!rate) return;
    rate.disabled = !on;
    if (out) out.textContent = !on ? 'keine Mehrwertsteuer im Kostenausweis' : (rate.value === '' ? 'Bitte den Satz Ihrer Firma erfassen – Ares setzt keinen Satz ein.' : '= ' + pct(rate.value));
  }
  function fillVat(t){
    if (!el('fee-vat-liable')) return;
    el('fee-vat-liable').checked = Number((t || {}).vat_liable || 0) === 1;
    el('fee-vat-rate').value = (t && t.vat_rate_bps != null) ? String(t.vat_rate_bps) : '';
    refreshVat();
  }
  async function loadVat(){
    try { fillVat(await API.get('/tenants/me')); }
    catch (e) { fail(e, 'MWST-Status konnte nicht geladen werden.', el('fee-vat-status')); }
  }
  // S14-02: eingeschaltet wird nur mit ausdruecklich erfasstem Satz gesendet --
  // weder Maske noch Server setzen einen Satz ein. Reine Funktion (Test).
  function vatSaveBody(on, rawRate){
    var raw = String(rawRate == null ? '' : rawRate).trim();
    if (!on) return {body: {vat_liable: false}};
    if (raw === '') return {error: 'MWST-Satz fehlt: Bitte erfassen Sie den Satz Ihrer Firma in Basispunkten. Ares setzt keinen Satz ein.'};
    if (!/^\d+$/.test(raw) || Number(raw) < 1 || Number(raw) > 3000) return {error: 'MWST-Satz: nur ganze Basispunkte von 1 bis 3000.'};
    return {body: {vat_liable: true, vat_rate_bps: Number(raw)}};
  }
  window.adminVatSaveBody = vatSaveBody;
  async function saveVat(){
    var on = el('fee-vat-liable').checked === true, status = el('fee-vat-status');
    var plan = vatSaveBody(on, el('fee-vat-rate').value);
    if (plan.error) { fail({message: plan.error}, 'MWST-Satz ungültig.', status); return; }
    if (!(await confirmRisk(on ? 'Firma als mehrwertsteuerpflichtig erfassen?' : 'Mehrwertsteuer ausschalten?', on
      ? 'Sie bestätigen, dass Ihre Firma mehrwertsteuerpflichtig ist und der Satz ' + pct(plan.body.vat_rate_bps) + ' (' + plan.body.vat_rate_bps + ' Basispunkte) gilt. Neue Kostenausweise zeigen die Dienstleistungskosten netto, die Mehrwertsteuer und den Bruttobetrag. Bereits freigegebene Kostenausweise bleiben unverändert.'
      : 'Neue Kostenausweise zeigen keine Mehrwertsteuer mehr. Bereits freigegebene Kostenausweise bleiben unverändert.'))) { await loadVat(); return; }
    var body = plan.body;
    try {
      fillVat(await API.put('/tenants/me', body));
      if (status) { status.textContent = on ? 'Gespeichert: mehrwertsteuerpflichtig.' : 'Gespeichert: nicht mehrwertsteuerpflichtig.'; status.style.color = 'var(--pos)'; }
    } catch (e) { fail(e, 'MWST-Status konnte nicht gespeichert werden.', status); }
  }
  function scheduleKey(){ return window.AresFeeSchedule ? window.AresFeeSchedule.appliesTo() : null; }
  function readFees(){
    var body = linearFees(), sched = window.AresFeeSchedule ? window.AresFeeSchedule.read() : {schedule: undefined, errors: []};
    var errors = body._errors.concat(sched.errors);
    delete body._errors;
    // H-324 P1-1 (a): die Staffel geht immer mit -- ohne Editor die gespeicherte (bitgleich).
    var schedule = sched.schedule === undefined ? ((state.target && state.target.fee_agreement) || {}).schedule : sched.schedule;
    if (schedule) body.schedule = schedule;
    return {body: body, errors: errors};
  }
  function linearFees(){
    var body = {not_applicable: []}, errors = [], skip = scheduleKey();
    FEES.forEach(function(f){
      if (f[0] === skip) return;  // vom Staffel-Editor ersetzt
      var raw = String((el(f[1]) || {}).value || '').trim();
      var na = !!(el(f[1] + '-na') || {}).checked;
      if (na && raw !== '') errors.push('Ein Satz kann nicht zugleich einen Wert haben und «nicht anwendbar» sein.');
      if (na) { body.not_applicable.push(f[0]); return; }
      if (raw === '') return;
      if (!/^\d+$/.test(raw) || Number(raw) > 10000) { errors.push('Nur ganze Basispunkte von 0 bis 10000.'); return; }
      body[f[0]] = Number(raw);
    });
    body._errors = errors;
    return body;
  }
  window.adminFeeAgreementBody = function(){ var b = linearFees(); delete b._errors; return b; };
  function feeGaps(body){
    var gaps = [];
    var sk = body.schedule ? body.schedule.applies_to : null;
    FEES.forEach(function(f){
      if (f[0] !== sk && body[f[0]] === undefined && body.not_applicable.indexOf(f[0]) < 0) gaps.push(f[0]);
    });
    var annual = !!sk || FEES.some(function(f){ return ANNUAL.indexOf(f[0]) >= 0 && body[f[0]] !== undefined; });
    return {missing: gaps, annual: annual};
  }
  function refreshFeeHints(){
    FEES.forEach(function(f){
      var input = el(f[1]), na = el(f[1] + '-na'), out = el(f[1] + '-pct'), staffel = f[0] === scheduleKey();
      if (!input) return;
      input.disabled = !!(na && na.checked) || staffel;
      if (na) na.disabled = staffel;
      if (out) out.textContent = staffel ? 'nach Staffel (unten)' : (na && na.checked) ? '' : (input.value === '' ? 'nicht erfasst' : '= ' + pct(input.value));
    });
    var read = readFees(), node = el('fee-gaps');
    if (!node) return;
    var bad = read.errors[0] || (window.AresFeeSchedule && window.AresFeeSchedule.invalidMessage ? window.AresFeeSchedule.invalidMessage() : '');
    if (bad) { node.textContent = bad; node.style.color = 'var(--neg)'; return; }
    var gaps = feeGaps(read.body);
    var missingLabels = gaps.missing.length ? gaps.missing.length + ' Satz/Sätze weder erfasst noch «nicht anwendbar»' : '';
    var text = [missingLabels, gaps.annual ? '' : 'mindestens ein jährlicher Satz braucht einen Wert (0 ist zulässig)']
      .filter(Boolean).join(' · ');
    node.textContent = text ? 'Für die Aktivierung in der Produktivinstallation noch offen: ' + text + '.' : 'Vollständig erfasst.';
    node.style.color = text ? 'var(--n6)' : 'var(--pos)';
  }
  function pickTarget(){
    var current = state.policies.filter(function(p){ return p.is_current; })[0] || null;
    var newer = state.policies.filter(function(p){
      return !p.is_current && (!current || String(p.created_at) > String(current.created_at));
    }).sort(function(a, b){ return String(b.created_at).localeCompare(String(a.created_at)); })[0] || null;
    return {current: current, target: newer || current};
  }
  function fillFees(policy){
    var agreement = (policy && policy.fee_agreement) || {rates: {}, not_applicable: []};
    FEES.forEach(function(f){
      var input = el(f[1]), na = el(f[1] + '-na');
      if (input) input.value = agreement.rates && agreement.rates[f[0]] != null ? String(agreement.rates[f[0]]) : '';
      if (na) na.checked = (agreement.not_applicable || []).indexOf(f[0]) >= 0;
    });
    if (window.AresFeeSchedule) window.AresFeeSchedule.fill(agreement.schedule || null);
    refreshFeeHints();
  }
  async function loadFees(){
    var status = el('fee-status');
    loadVat();
    try {
      state.policies = await API.get('/admin/optimizer-policies?include_historic=true') || [];
    } catch (e) { fail(e, 'Policies konnten nicht geladen werden.', status); return; }
    var pick = pickTarget();
    state.target = pick.target;
    var save = el('btn-fee-save'), act = el('btn-fee-activate');
    if (!pick.target) {
      if (status) status.innerHTML = '<strong>Noch keine Hauspolitik</strong> Zuerst unter «IC-Freigabe» ein Referenzpaket importieren '
        + 'und durch eine zweite Person freigeben lassen; danach hier die Gebühren erfassen.';
      if (save) save.disabled = true;
      if (act) act.style.display = 'none';
      fillFees(null);
      return;
    }
    if (save) save.disabled = false;
    var t = pick.target, isDraft = !t.is_current;
    var bound = t.ic_release_ref ? 'IC-freigegebene Risikoparameter' : 'Risikoparameter nicht IC-freigegeben';
    if (status) status.innerHTML = '<strong>' + esc(t.policy_name) + ' v' + esc(t.version) + (isDraft ? ' – Entwurf' : ' – aktiv') + '</strong> '
      + esc(bound) + (t.fee_agreement_error ? ' · Gespeicherte Vereinbarung unlesbar: ' + esc(t.fee_agreement_error) : '')
      + (isDraft ? ' · Noch nicht wirksam: nach Prüfung «Entwurf aktivieren».' : ' · Änderungen werden als neue Entwurfsversion gespeichert.');
    if (act) act.style.display = isDraft ? '' : 'none';
    fillFees(t);
  }
  async function saveFees(){
    if (!state.target) return;
    var read = readFees(), status = el('fee-status');
    if (read.errors.length) { fail({message: read.errors[0]}, read.errors[0], el('fee-gaps')); return; }
    try {
      var saved = await API.put('/admin/optimizer-policies/' + encodeURIComponent(state.target.id), {fee_agreement: read.body});
      ok('Gebührenvereinbarung als Entwurf v' + saved.version + ' gespeichert – noch nicht wirksam.');
    } catch (e) { fail(e, 'Speichern fehlgeschlagen.', status); return; }
    await loadFees();
  }
  async function activatePolicy(policyId, label){
    if (!(await confirmRisk('Policy-Version aktivieren?', 'Die bisher aktive Version wird historisch. Neue Strategien nutzen ab sofort '
      + label + '. Bestehende Allokationen behalten ihren Stand.'))) return false;
    await API.post('/admin/optimizer-policies/' + encodeURIComponent(policyId) + '/activate', {});
    ok('Policy-Version aktiviert.');
    return true;
  }
  async function activateTarget(){
    if (!state.target || state.target.is_current) return;
    try {
      await activatePolicy(state.target.id, 'diese Gebührenvereinbarung');
    } catch (e) { fail(e, 'Aktivierung fehlgeschlagen.', el('fee-status')); }
    await loadFees();
  }

  // ------------------------------------------------------------ Referenzpakete
  function panel(){ return el('sec-refpkg'); }
  function renderPackages(){
    var root = panel();
    if (!root) return;
    var rows = state.packages.map(function(p, i){
      var s = p.summary || {}, pol = s.policy || {};
      var actions = [];
      if (p.status === 'DRAFT') actions.push(['submit', 'Zur Freigabe einreichen'], ['reject', 'Verwerfen']);
      if (p.status === 'SUBMITTED') actions.push(['approve', 'Freigeben (zweite Person)'], ['reject', 'Ablehnen']);
      if (p.status === 'RELEASED' || p.status === 'SUPERSEDED') actions.push(['revoke', 'Freigabe widerrufen']);
      if (p.status === 'RELEASED' && p.materialized_policy_id) actions.push(['activate', 'Policy-Version aktivieren']);
      var evidence = (s.source_evidence || []).map(function(x){ return esc(x.title) + ' (' + esc(x.reference) + ')'; }).join('; ');
      var reason = p.revocation_reason || p.rejection_reason;
      return '<div style="border:1px solid var(--b1);border-radius:6px;padding:10px;display:grid;gap:6px">'
        + '<div style="display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap"><strong>' + esc(p.package_id) + ' v' + esc(p.package_version)
        + '</strong><span class="admin-badge ' + (p.status === 'RELEASED' ? 'ok' : (p.status === 'REVOKED' || p.status === 'REJECTED') ? 'danger' : 'info')
        + ' no-dot">' + esc(STATUS[p.status] || p.status) + '</span></div>'
        + '<div style="font-size:12px;color:var(--n6)">Prüfwert <code>' + esc(String(p.content_sha256).slice(0, 16)) + '…</code> · '
        + esc(pol.policy_name || '') + ' · max. Immobilien ' + pct(pol.max_real_estate_bps) + ' · max. Alternative ' + pct(pol.max_alternatives_bps)
        + ' · ' + esc(s.house_matrix_rows) + ' Profilzeilen · ' + esc(s.building_blocks) + ' Bausteine</div>'
        + '<div style="font-size:12px;color:var(--n5)">Profile: ' + esc((s.profiles || []).join(', ')) + '</div>'
        + '<div style="font-size:12px;color:var(--n5)">Quellen: ' + evidence + '</div>'
        + (reason ? '<div style="font-size:12px;color:var(--neg)">Begründung: ' + esc(reason) + '</div>' : '')
        + '<div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center">'
        + actions.map(function(a){ return '<button class="btn" data-rp-act="' + a[0] + '" data-rp-i="' + i + '">' + esc(a[1]) + '</button>'; }).join('')
        + '</div><div id="rp-extra-' + i + '"></div></div>';
    }).join('');
    root.innerHTML = '<div style="display:flex;justify-content:space-between;align-items:flex-start;gap:8px;flex-wrap:wrap"><div>'
      + '<div class="admin-section-title">IC-Freigabe der Risikoparameter</div>'
      + '<div class="admin-section-sub">Hausmatrix, Obergrenzen und Risikoanteile je Baustein kommen nur aus einem Referenzpaket, '
      + 'das eine zweite berechtigte Person freigibt. Ohne Freigabe rechnet die Produktivinstallation keine Allokation. '
      + 'Die Kapitalmarktannahmen haben ihren eigenen Freigabeweg.</div></div>'
      + '<div style="display:flex;gap:6px"><button class="btn" id="rp-template">Vorlage herunterladen</button>'
      + '<label class="btn-p admin-primary-btn" style="cursor:pointer">Paket importieren<input type="file" id="rp-file" accept=".json,application/json" style="display:none"></label></div></div>'
      + '<div class="admin-risk-note warn"><strong>Hinweis zur Vorlage</strong> Die Vorlage enthält die Vorlagewerte dieser Ares-Version. '
      + 'Sie sind nicht vom Anlagekomitee geprüft. Erst Ihr Anlagekomitee entscheidet, ob es sie übernimmt oder eigene Werte einträgt. '
      + 'Vor dem Einreichen unter «source_evidence» die Quelle des Anlagekomitees eintragen – als Kennung wie «ic-protokoll:IC-2026-11», '
      + '«dokument:&lt;Kennung&gt;» oder eine https-Adresse, nie einen Dateipfad – und «package_version» erhöhen. '
      + 'Mit dem Platzhalter der Vorlage lässt sich ein Paket nicht einreichen.</div>'
      + '<div id="rp-status" style="font-size:12px"></div>'
      + (rows || '<div style="color:var(--n5);font-size:12px">Noch kein Referenzpaket importiert.</div>');
    el('rp-template').addEventListener('click', downloadTemplate);
    el('rp-file').addEventListener('change', importFile);
    Array.prototype.forEach.call(root.querySelectorAll('[data-rp-act]'), function(btn){
      btn.addEventListener('click', function(){ act(btn.getAttribute('data-rp-act'), Number(btn.getAttribute('data-rp-i'))); });
    });
  }
  async function loadPackages(){
    try {
      state.packages = await API.get('/admin/reference-packages') || [];
    } catch (e) { state.packages = []; renderPackages(); fail(e, 'Referenzpakete konnten nicht geladen werden.', el('rp-status')); return; }
    renderPackages();
  }
  async function downloadTemplate(){
    try {
      var payload = await API.get('/admin/reference-packages/template');
      var blob = new Blob([JSON.stringify(payload, null, 2)], {type: 'application/json'});
      var a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = 'ares-referenzpaket-vorlage.json';
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(function(){ URL.revokeObjectURL(a.href); }, 1000);
    } catch (e) { fail(e, 'Vorlage konnte nicht geladen werden.', el('rp-status')); }
  }
  function importFile(ev){
    var file = ev.target.files && ev.target.files[0];
    if (!file) return;
    if (file.size > 1000000) { fail({message: 'Die Datei ist grösser als 1 MB.'}, 'Die Datei ist grösser als 1 MB.', el('rp-status')); return; }
    var reader = new FileReader();
    reader.onload = async function(){
      try {
        var res = await API.post('/admin/reference-packages/import', {filename: file.name, content: String(reader.result || '')});
        ok(res.created ? 'Referenzpaket als Entwurf importiert.' : 'Dieses Paket war bereits importiert.');
      } catch (e) { fail(e, 'Import fehlgeschlagen.', el('rp-status')); }
      await loadPackages();
    };
    reader.readAsText(file, 'utf-8');
  }
  function reasonForm(i, kind){
    var box = el('rp-extra-' + i);
    if (!box) return;
    box.innerHTML = '<div style="display:grid;gap:6px;margin-top:6px"><textarea class="fi" id="rp-reason-' + i + '" rows="2" '
      + 'placeholder="Begründung (mindestens 10 Zeichen)"></textarea><div><button class="btn" id="rp-reason-go-' + i + '">'
      + (kind === 'revoke' ? 'Widerruf bestätigen' : 'Ablehnung bestätigen') + '</button></div></div>';
    el('rp-reason-go-' + i).addEventListener('click', async function(){
      var reason = String(el('rp-reason-' + i).value || '').trim();
      var p = state.packages[i];
      try {
        var res = await API.post('/admin/reference-packages/' + encodeURIComponent(p.id) + '/' + kind, {reason: reason});
        ok(kind === 'revoke' ? 'Freigabe widerrufen. Betroffene Policy-Versionen rechnen nicht mehr.' : 'Paket abgelehnt.');
        if (kind === 'revoke' && res && res.unbound_policy_ids && res.unbound_policy_ids.length) loadFees();
      } catch (e) { fail(e, 'Aktion fehlgeschlagen.', el('rp-status')); }
      await loadPackages();
    });
  }
  async function act(kind, i){
    var p = state.packages[i];
    if (!p) return;
    if (kind === 'reject' || kind === 'revoke') { reasonForm(i, kind); return; }
    try {
      if (kind === 'submit') {
        await API.post('/admin/reference-packages/' + encodeURIComponent(p.id) + '/submit', {});
        ok('Eingereicht. Jetzt muss eine zweite berechtigte Person freigeben.');
      } else if (kind === 'approve') {
        if (!(await confirmRisk('Referenzpaket freigeben?', 'Sie geben als zweite Person genau diesen Inhalt frei (Prüfwert '
          + String(p.content_sha256).slice(0, 16) + '…). Daraus entsteht eine neue, noch nicht aktive Policy-Version.'))) return;
        var res = await API.post('/admin/reference-packages/' + encodeURIComponent(p.id) + '/approve', {seen_sha256: p.content_sha256});
        ok('Freigegeben. Policy-Version v' + res.policy_version + ' angelegt – Gebühren prüfen und dann aktivieren.');
        loadFees();
      } else if (kind === 'activate') {
        if (await activatePolicy(p.materialized_policy_id, 'die freigegebenen Risikoparameter')) loadFees();
      }
    } catch (e) { fail(e, 'Aktion fehlgeschlagen.', el('rp-status')); }
    await loadPackages();
  }

  // ---------------------------------- Planungsstandard Lebensdauer (W4-4)
  // Firmeneinstellung tenants.longevity_planning_quantile_bps (PUT /tenants/me,
  // protokolliert). Nur Auswahl und Anzeige; Jahre, Quantile und
  // Wahrscheinlichkeiten rechnet ausschliesslich der Server.
  var LONGEVITY_OPTIONS = [
    [5000, 'Median – die Hälfte der Personen bzw. Paare lebt länger (bisheriger Standard)'],
    [8000, '80-%-Wert – nur etwa 20 von 100 leben länger'],
    [9000, '90-%-Wert – nur etwa 10 von 100 leben länger']
  ];
  function mountLongevity(){
    var sec = el('sec-policy');
    if (!sec || el('policy-longevity')) return;
    var select = node('select', {'class': 'fi', id: 'policy-longevity-quantile', style: 'max-width:520px'});
    LONGEVITY_OPTIONS.forEach(function(opt){ select.appendChild(node('option', {value: String(opt[0]), text: opt[1]})); });
    var box = node('fieldset', {id: 'policy-longevity', style: 'border:1px solid var(--b1);border-radius:var(--r);padding:10px 12px;font-size:12px;line-height:1.6'}, [
      node('legend', {style: 'font-weight:600;padding:0 4px', text: 'Planungsstandard Lebensdauer'}),
      node('div', {style: 'color:var(--n6);margin-bottom:6px', text:
        'Bis zu welchem Jahr plant Ares den Lebensbedarf? Grundlage ist die Sterbetafel des Bundesamts für Statistik (Periodentafel); '
        + 'bei Paaren zählt die Person, die länger lebt. Bericht und App zeigen immer das Planungsjahr und zum Vergleich ein zweites Jahr (Median bzw. 80-%-Wert). '
        + 'Eine Änderung macht bestehende Empfehlungen veraltet (Planungshorizont neu berechnen) und wird im Protokoll festgehalten.'}),
      node('div', {style: 'display:flex;gap:10px;align-items:center;flex-wrap:wrap'}, [
        node('label', {'for': 'policy-longevity-quantile', text: 'Planungsstandard'}),
        select,
        node('button', {'class': 'btn', type: 'button', id: 'btn-policy-longevity-save', text: 'Planungsstandard speichern'})
      ]),
      node('div', {id: 'policy-longevity-status', role: 'status', style: 'margin-top:6px'})
    ]);
    sec.appendChild(box);
    el('btn-policy-longevity-save').addEventListener('click', saveLongevity);
  }
  function fillLongevity(t){
    var select = el('policy-longevity-quantile');
    if (select && t && t.longevity_planning_quantile_bps != null) select.value = String(t.longevity_planning_quantile_bps);
  }
  async function loadLongevity(){
    mountLongevity();
    try { fillLongevity(await API.get('/tenants/me')); }
    catch (e) { fail(e, 'Planungsstandard konnte nicht geladen werden.', el('policy-longevity-status')); }
  }
  async function saveLongevity(){
    var select = el('policy-longevity-quantile'), status = el('policy-longevity-status');
    var value = Number(select && select.value);
    if (LONGEVITY_OPTIONS.map(function(o){ return o[0]; }).indexOf(value) < 0) { fail({message: 'Planungsstandard ungültig.'}, 'Planungsstandard ungültig.', status); return; }
    if (!(await confirmRisk('Planungsstandard der Lebensdauer ändern?',
      'Neue Berechnungen planen bis zum gewählten Wert. Bestehende Empfehlungen werden als veraltet markiert und müssen neu berechnet werden.'))) { await loadLongevity(); return; }
    try {
      fillLongevity(await API.put('/tenants/me', {longevity_planning_quantile_bps: value}));
      if (status) { status.textContent = 'Gespeichert.'; status.style.color = 'var(--pos)'; }
    } catch (e) { fail(e, 'Planungsstandard konnte nicht gespeichert werden.', status); }
  }

  // ---------------------------------- Mindestscore Vermoegensverwaltung (PK-17)
  // Firmeneinstellung tenants.min_risk_score_for_mandate_bps (PUT /tenants/me,
  // protokolliert). Nur Auswahl und Anzeige; die Pruefung macht der Server
  // (409 RISK_SCORE_BELOW_FIRM_MINIMUM bei Optimierung, manueller
  // Soll-Allokation und Produktempfehlung eines VV-Mandats).
  var MIN_SCORE_OPTIONS = [
    [0, 'Keine Mindestschwelle – tiefe Scores führen zur Kapitalschutz-Strategie (bisheriger Standard)'],
    [1000, 'Mindestscore 10 (Skala 0 bis 100)'],
    [2000, 'Mindestscore 20 (Skala 0 bis 100)'],
    [2600, 'Mindestscore 26 (Skala 0 bis 100)'],
    [3000, 'Mindestscore 30 (Skala 0 bis 100)'],
    [4000, 'Mindestscore 40 (Skala 0 bis 100)']
  ];
  function mountMinRiskScore(){
    var sec = el('sec-policy');
    if (!sec || el('policy-min-risk-score')) return;
    var select = node('select', {'class': 'fi', id: 'policy-min-risk-score-value', style: 'max-width:520px'});
    MIN_SCORE_OPTIONS.forEach(function(opt){ select.appendChild(node('option', {value: String(opt[0]), text: opt[1]})); });
    var box = node('fieldset', {id: 'policy-min-risk-score', style: 'border:1px solid var(--b1);border-radius:var(--r);padding:10px 12px;font-size:12px;line-height:1.6'}, [
      node('legend', {style: 'font-weight:600;padding:0 4px', text: 'Mindestscore für Vermögensverwaltung'}),
      node('div', {style: 'color:var(--n6);margin-bottom:6px', text:
        'Liegt der wirksame Risikoscore eines Vermögensverwaltungsmandats unter dieser Schwelle, berechnet Ares keine Strategie und keine Produktempfehlung. '
        + 'Eine Anlageberatung bleibt möglich. Das Risikoprofil-PDF nennt die Anforderung ohne Punktewerte. Die Änderung wird im Protokoll festgehalten.'}),
      node('div', {style: 'display:flex;gap:10px;align-items:center;flex-wrap:wrap'}, [
        node('label', {'for': 'policy-min-risk-score-value', text: 'Mindestscore'}),
        select,
        node('button', {'class': 'btn', type: 'button', id: 'btn-policy-min-risk-score-save', text: 'Mindestscore speichern'})
      ]),
      node('div', {id: 'policy-min-risk-score-status', role: 'status', style: 'margin-top:6px'})
    ]);
    sec.appendChild(box);
    el('btn-policy-min-risk-score-save').addEventListener('click', saveMinRiskScore);
  }
  // C-H385-02: der Server liest den gespeicherten Wert mit der Regel des
  // Rechengates (Zustand none/set/invalid). «invalid» zeigt die Sperre und
  // verlangt eine Korrektur; nie als «keine Schwelle» vorbelegt.
  function fillMinRiskScore(t){
    var select = el('policy-min-risk-score-value'), status = el('policy-min-risk-score-status');
    if (!select || !t) return;
    var stale = el('policy-min-risk-score-invalid');
    if (stale && stale.parentNode) stale.parentNode.removeChild(stale);
    var state = t.min_risk_score_for_mandate_state, v = state === 'none' ? 0 : t.min_risk_score_for_mandate_bps;
    if (!((state === 'none' && t.min_risk_score_for_mandate_bps == null)
        || (state === 'set' && typeof v === 'number' && Math.floor(v) === v && v >= 1 && v <= 10000))) {
      select.appendChild(node('option', {value: '', id: 'policy-min-risk-score-invalid', text: 'Gespeicherter Wert ungültig – Korrektur erforderlich'}));
      select.value = '';
      if (status) { status.textContent = REASONS.RISK_SCORE_FIRM_MINIMUM_INVALID; status.style.color = 'var(--neg)'; }
      return;
    }
    var known = MIN_SCORE_OPTIONS.map(function(o){ return o[0]; }).indexOf(v) >= 0;
    if (!known) select.appendChild(node('option', {value: String(v), text: 'Mindestscore ' + (v / 100) + ' (Skala 0 bis 100, gespeicherter Wert)'}));
    select.value = String(v);
    if (status) status.textContent = '';
  }
  async function loadMinRiskScore(){
    mountMinRiskScore();
    try { fillMinRiskScore(await API.get('/tenants/me')); }
    catch (e) { fail(e, 'Mindestscore konnte nicht geladen werden.', el('policy-min-risk-score-status')); }
  }
  async function saveMinRiskScore(){
    var select = el('policy-min-risk-score-value'), status = el('policy-min-risk-score-status');
    if (!select || select.value === '') { fail({message: 'Bitte einen gültigen Mindestscore wählen.'}, 'Bitte einen gültigen Mindestscore wählen.', status); return; }
    var value = Number(select.value);
    if (!(value >= 0 && value <= 10000 && Math.floor(value) === value)) { fail({message: 'Mindestscore ungültig.'}, 'Mindestscore ungültig.', status); return; }
    if (!(await confirmRisk('Mindestscore für Vermögensverwaltung ändern?',
      'Neue Berechnungen für Vermögensverwaltungsmandate unter der Schwelle werden abgelehnt. Bestehende Empfehlungen bleiben unverändert.'))) { await loadMinRiskScore(); return; }
    try {
      fillMinRiskScore(await API.put('/tenants/me', {min_risk_score_for_mandate_bps: value}));
      if (status) { status.textContent = 'Gespeichert.'; status.style.color = 'var(--pos)'; }
    } catch (e) { fail(e, 'Mindestscore konnte nicht gespeichert werden.', status); }
  }

  // ------------------------------------------------------------------ Einbau
  function mount(){
    decorateFeeInputs();
    if (typeof window.adminShowSection === 'function' && !window.adminShowSection.__hp) {
      var original = window.adminShowSection;
      var wrapped = function(secId){
        var result = original.apply(this, arguments);
        if (secId === 'sec-fees') loadFees();
        if (secId === 'sec-refpkg') loadPackages();
        if (secId === 'sec-policy') loadLongevity();
        if (secId === 'sec-policy') loadMinRiskScore();
        return result;
      };
      wrapped.__hp = true;
      window.adminShowSection = wrapped;
    }
  }

  window.loadAdminFeeAgreement = loadFees;
  window.loadAdminReferencePackages = loadPackages;
  if (typeof document !== 'undefined' && document.addEventListener) {
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', mount);
    else mount();
  }
})();
