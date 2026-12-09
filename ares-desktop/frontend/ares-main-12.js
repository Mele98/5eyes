  function showAwFields(val) {
    var sections = ['Depot','Liquiditaet','Immobilien','Vorsorge','Alternative','Hypothek'];
    sections.forEach(function(s) {
      var el = document.getElementById('aw-' + s);
      if (el) el.style.display = (s === val) ? 'block' : 'none';
  });
    // VORSORGE-PROJECTION-001: dieselbe Aufteilungs-Komponente fuer Depot
    // und (optional) Vorsorge -- das DOM-Element wandert in die aktive Maske.
    var split = document.getElementById('aw-alloc-split');
    if (split) {
      var splitHost = val === 'Vorsorge' ? document.getElementById('aw-Vorsorge-split-host')
        : (val === 'Depot' ? document.getElementById('aw-Depot') : null);
      if (splitHost && split.parentNode !== splitHost) splitHost.appendChild(split);
      split.style.display = splitHost ? 'block' : 'none';
    }
    if (val === 'Vorsorge' && typeof syncPensionVehicleFields === 'function') syncPensionVehicleFields();
  // Auto-set Zuordnung type
    var typ = document.getElementById('maw-typ');
    if (!typ) return;
    typ.disabled = false;
    typ.removeAttribute('title');
    if (val === 'Hypothek') {
      typ.value = 'Verbindlichkeit';
      typ.disabled = true;
      updateMortgageLinkedPropertyOptions();
    } else if (val === 'Immobilien') {
      // Direktimmobilien sind ein externer, nicht handelbarer Sockel. Kotierte
      // Immobilienfonds/REITs werden als Depot-Exposure erfasst.
      typ.value = 'Anderes Vermögen';
      typ.disabled = true;
      typ.title = 'Direktimmobilien gehören zum externen Gesamtvermögen.';
    } else if (val === 'Depot' || val === 'Liquiditaet') {
      typ.value = 'Beratungsvermögen';
    } else {
      typ.value = 'Anderes Vermögen';
    }
}

// ─── ADMIN TOOLS ──────────────────────────────────────────────────────
function showAdminResult(msg, isError) {
  const el = document.getElementById('admin-result');
  if (!el) return;
  el.style.display = 'block';
  el.style.color = isError ? 'var(--neg)' : 'var(--n6)';
  el.textContent = msg;
}

function adminMarketStatusBox(message, isError, allowHtml) {
  var el = document.getElementById('admin-market-summary');
  if (!el) return;
  el.style.display = 'block';
  el.style.color = isError ? 'var(--neg)' : 'var(--n6)';
  if (allowHtml && !isError) el.innerHTML = message;
  else el.textContent = message;
}

var adminSystemState = {
  priceStatus: null,
  productStatus: null,
  mappingGaps: null,
  cma: null,
  users: null,
  compliance: null,
  backups: null,
  paths: null,
  update: null,
  audit: null,
  integrity: null,
  lastLoadedAt: null
};

function adminAsNumber(value, fallback) {
  var num = Number(value);
  return Number.isFinite(num) ? num : (fallback == null ? 0 : fallback);
}

function adminFormatCount(value) {
  return String(fmtLocaleCH(adminAsNumber(value, 0)));
}

function adminFormatDateTime(value) {
  if (!value) return 'nicht bekannt';
  return typeof formatIsoLocal === 'function' ? formatIsoLocal(value) : String(value);
}

function adminPill(label, tone) {
  return '<span class="admin-pill ' + escapeHtml(tone || '') + '">' + escapeHtml(label || '') + '</span>';
}

function adminHealthCard(label, value, sub, tone) {
  return '<div class="admin-health-card ' + escapeHtml(tone || '') + '">'
    + '<div class="admin-health-k">' + escapeHtml(label || '') + '</div>'
    + '<div class="admin-health-v">' + escapeHtml(value || 'n/a') + '</div>'
    + '<div class="admin-health-s">' + escapeHtml(sub || '') + '</div>'
    + '</div>';
}

function adminRiskNotice(title, body, tone) {
  return '<div class="admin-risk-note ' + escapeHtml(tone || '') + '"><strong>' + escapeHtml(title || 'Wirkung') + '</strong>' + escapeHtml(body || '') + '</div>';
}

function adminConfirmRisk(title, body) {
  return uiConfirm({title: String(title || 'Aktion bestätigen'), message: String(body || 'Diese Aktion verändert systemweite Daten.')});
}

function adminDaysSince(value) {
  if (!value) return null;
  var date = new Date(value);
  if (isNaN(date.getTime())) return null;
  return Math.floor((Date.now() - date.getTime()) / 86400000);
}

function adminDashboardActionHtml(item) {
  item = item || {};
  var tone = item.tone || '';
  var section = String(item.section || 'sec-health').replace(/[^a-z0-9_-]/gi, '');
  // SECURITY: item.onclick MUSS ein hardcoded JS-String sein (z.B.
  // "adminShowSection('sec-xy')"). NIE User-Input direkt durchschleusen —
  // landet als HTML-Attribute-Inline-Handler, kein Escape moeglich ohne
  // JS-Syntax zu brechen. Validierung: nur Whitelist-Pattern erlaubt.
  var rawOnclick = item.onclick || ("adminShowSection('" + section + "')");
  // Whitelist: alphanumerisch + Funktions-Klammern + Argument-Single-Quotes/-Komma.
  // Falls jemand boeses einbringt, fallback auf section-only handler.
  var onclick = /^[a-zA-Z_][a-zA-Z0-9_]*\((?:'[a-zA-Z0-9_\-]*'(?:\s*,\s*(?:true|false|'[a-zA-Z0-9_\-]*'))*)?\)$/.test(rawOnclick)
    ? rawOnclick
    : ("adminShowSection('" + section + "')");
  var label = item.action || 'Öffnen';
  // tone wird in class-Attribut interpoliert — escapeHtml ist hier korrekt.
  // onclick als-ist (Whitelist-validiert oben), label + Texte escapeHtml.
  return '<div class="admin-action-row ' + escapeHtml(tone) + '">'
    + '<div><div class="admin-action-title">' + escapeHtml(item.title || '') + '</div>'
    + '<div class="admin-action-meta">' + escapeHtml(item.body || '') + '</div></div>'
    + '<button class="admin-link-btn" onclick="' + onclick + '">' + escapeHtml(label) + ' &rsaquo;</button>'
    + '</div>';
}
function adminBuildActionPlan(ctx) {
  var items = [];
  function push(tone, title, body, section, action, onclick) {
    items.push({ tone: tone, title: title, body: body, section: section, action: action, onclick: onclick });
  }
  ctx = ctx || {};
  if ((ctx.complianceWarnings || []).length) {
    push('danger', 'Compliance-Hinweise prüfen', ctx.complianceWarnings[0], 'sec-db', 'Wartung öffnen');
  }
  if (ctx.missingPrices > 0) {
    push('warn', 'Fehlende Kurse nachziehen', ctx.missingPrices + ' Produkte haben keinen aktuellen Preis. Marktwerte und Drift können dadurch unvollständig sein.', 'sec-markt', 'Kurse prüfen');
  }
  if (ctx.mappingGapCount > 0) {
    push('warn', 'Mapping-Lücken schliessen', ctx.mappingGapCount + ' Produkte brauchen ISIN/Symbol/Provider-Kontext für verlässliche Kurs- und Referenzdaten.', 'sec-markt', 'Arbeitskorb');
  }
  if (ctx.freshPct > 0 && ctx.freshPct < 80) {
    push('warn', 'Preisfrische verbessern', 'Nur ' + AresRounding.formatPercent(ctx.freshPct,0,{typography:'screen'}) + ' der Preisbasis ist frisch. Vor Reviews oder Rebalancing zuerst Preise aktualisieren.', 'sec-markt', 'Preise');
  }
  if (!ctx.cma || !ctx.cma.version) {
    push('warn', 'Hausmeinung laden', 'Ohne aktive Kapitalmarktannahmen fehlen nachvollziehbare Grundlagen für Simulationen und Strategievorschläge.', 'sec-cma', 'Annahmen');
  }
  if (ctx.admins < 2) {
    push('warn', 'Zweiten Admin sicherstellen', 'Mindestens zwei aktive Admins reduzieren Aussperr- und Stellvertretungsrisiko.', 'sec-users', 'Benutzer');
  }
  var backupAge = adminDaysSince(ctx.latestBackup && (ctx.latestBackup.modified_at || ctx.latestBackup.created_at));
  if (!ctx.latestBackup) {
    push('warn', 'Backup-Status offen', 'Vor grösseren System- oder Datenqualitätsaktionen sollte ein aktuelles Backup vorhanden sein.', 'sec-db', 'Backup');
  } else if (backupAge != null && backupAge > 7) {
    push('warn', 'Backup auffrischen', 'Das letzte Backup ist etwa ' + backupAge + ' Tage alt. Vor Wartung oder Updates besser neu sichern.', 'sec-db', 'Backup');
  }
  if (ctx.update && ctx.update.downloaded) {
    push('danger', 'Update bereit', 'Ein heruntergeladenes Update wartet auf Installation. Vorher offene Arbeit abschliessen.', 'sec-update', 'Update');
  } else if (ctx.update && ctx.update.available) {
    push('warn', 'Update verfügbar', 'Ein Software-Update ist verfügbar oder wird vorbereitet.', 'sec-update', 'Update');
  }
  if (ctx.integrity && ctx.integrity.status === 'warning') {
    push('warn', 'Integrität nachprüfen', 'Der letzte Datenbankcheck meldet Hinweise. Details in Backups & Wartung ansehen.', 'sec-db', 'DB-Check');
  }
  if (!items.length) {
    push('ok', 'Keine dringende Aktion', 'Die geladenen Admin-Signale zeigen aktuell keinen unmittelbaren Handlungsbedarf.', 'sec-health', 'Aktualisieren', 'adminLoadSystemHealth(true)');
  }
  return items.slice(0, 4);
}

function renderAdminDashboard() {
  var box = document.getElementById('admin-health-dashboard');
  if (!box) return;
  var priceStatus = adminSystemState.priceStatus || {};
  var productStatus = adminSystemState.productStatus || {};
  var quality = productStatus.price_quality || priceStatus.quality || {};
  var mappingGapCount = adminSystemState.mappingGaps && adminSystemState.mappingGaps.count != null
    ? adminSystemState.mappingGaps.count
    : adminAsNumber(quality.mapping_gap_count, 0);
  var missingPrices = adminAsNumber(quality.missing_price_count, 0);
  var freshPct = adminAsNumber(quality.fresh_coverage_pct, 0);
  var coveragePct = adminAsNumber(quality.coverage_pct, 0);
  var priceTone = (missingPrices > 0 || mappingGapCount > 0 || freshPct < 80) ? 'warn' : 'ok';

  var cma = adminSystemState.cma || adminCurrentCapitalMarketAssumptions || {};
  var users = Array.isArray(adminSystemState.users) ? adminSystemState.users : [];
  var admins = users.filter(function(u){ return String(u && u.role || '') === 'admin' && Number(u && u.is_active) === 1; }).length;
  var inactiveUsers = users.filter(function(u){ return Number(u && u.is_active) !== 1; }).length;
  var userTone = admins >= 2 ? 'ok' : (admins === 1 ? 'warn' : 'danger');

  var compliance = adminSystemState.compliance || {};
  var complianceWarnings = Array.isArray(compliance.warnings) ? compliance.warnings : [];
  var backupsPayload = adminSystemState.backups || {};
  var backups = Array.isArray(backupsPayload.backups) ? backupsPayload.backups : [];
  var latestBackup = backups[0] || adminSystemState.lastBackup || null;
  var backupAge = adminDaysSince(latestBackup && (latestBackup.modified_at || latestBackup.created_at));
  var backupLabel = latestBackup ? (backupAge != null ? (backupAge + ' Tage') : 'vorhanden') : 'offen';
  var backupSub = latestBackup
    ? ('Backup: ' + adminFormatDateTime(latestBackup.modified_at || latestBackup.created_at))
    : 'Noch kein Backup-Status geladen.';
  var backupTone = latestBackup ? (backupAge != null && backupAge > 7 ? 'warn' : 'ok') : 'warn';

  var update = adminSystemState.update || {};
  var updateTone = update.error ? 'danger' : (update.available || update.downloaded ? 'warn' : (update.enabled === false ? 'warn' : 'ok'));
  var updateValue = update.currentVersion ? ('v' + update.currentVersion) : 'n/a';
  var updateSub = update.enabled === false
    ? 'Automatische Updates deaktiviert.'
    : (update.downloaded ? 'Update bereit.' : (update.available ? 'Update verfügbar.' : 'Keine Aktion offen.'));

  var audit = adminSystemState.audit || {};
  var integrity = adminSystemState.integrity || {};
  var systemTone = complianceWarnings.length || integrity.status === 'warning' ? 'warn' : (updateTone === 'danger' ? 'danger' : updateTone);
  var systemSub = complianceWarnings[0] || (integrity.status ? ('DB ' + integrity.status) : updateSub);
  var actionItems = adminBuildActionPlan({
    missingPrices: missingPrices,
    mappingGapCount: mappingGapCount,
    freshPct: freshPct,
    cma: cma,
    admins: admins,
    latestBackup: latestBackup,
    update: update,
    integrity: integrity,
    complianceWarnings: complianceWarnings
  });
  var loadedLabel = adminSystemState.lastLoadedAt ? ('Aktualisiert: ' + adminFormatDateTime(adminSystemState.lastLoadedAt)) : 'Status wird geladen';

  box.innerHTML =
    '<div class="admin-health-panel">'
    + '<div style="display:flex;justify-content:space-between;gap:10px;align-items:flex-start;flex-wrap:wrap">'
    + '<div><div class="admin-health-title">Systemzustand</div>'
    + '<div class="admin-health-sub">' + escapeHtml(loadedLabel) + '</div></div>'
    + '<div class="admin-health-actions" style="margin-top:0">'
    + '<button class="btn-p" style="background:var(--bg2);color:var(--n6)" onclick="adminLoadSystemHealth(true)">Aktualisieren</button>'
    + '<button class="btn-p" style="background:var(--bg2);color:var(--n6)" onclick="adminShowSection(\'sec-markt\')">Daten</button>'
    + '<button class="btn-p" style="background:var(--bg2);color:var(--n6)" onclick="adminShowSection(\'sec-db\')">Wartung</button>'
    + '</div></div>'
    + '</div>'
    + '<div style="margin-top:10px"><div class="admin-health-k" style="margin-bottom:6px">Nächste Schritte</div>'
    + '<div class="admin-action-list">' + actionItems.map(adminDashboardActionHtml).join('') + '</div></div>'
    + '<div class="admin-health-grid" style="margin-top:10px">'
    + adminHealthCard('Daten', AresRounding.formatPercent(coveragePct,0,{typography:'screen'}), AresRounding.formatPercent(freshPct,0,{typography:'screen'}) + ' frisch. ' + missingPrices + ' ohne Preis, ' + mappingGapCount + ' Mapping-Lücken.', priceTone)
    + adminHealthCard('Hausmeinung', cma.version ? ('v' + cma.version) : 'n/a', cma.assumption_set_name || 'Keine Annahmen geladen.', cma.version ? 'ok' : 'warn')
    + adminHealthCard('Backup', backupLabel, backupSub, backupTone)
    + adminHealthCard('Benutzer', users.length ? String(users.length) : 'n/a', admins + ' Admins, ' + inactiveUsers + ' inaktiv.', userTone)
    + adminHealthCard('System', updateValue, systemSub, systemTone)
    + adminHealthCard('Audit', audit.total != null ? adminFormatCount(audit.total) : 'n/a', audit.total != null ? 'Einträge geladen.' : 'Wird beim Öffnen geladen.', audit.total != null ? 'ok' : '')
    + '</div>';
  normalizeVisibleMojibake(box);
}
function renderAdminMappingGaps(payload) {
  var box = document.getElementById('admin-mapping-gaps');
  if (!box) return;
  var items = payload && Array.isArray(payload.items) ? payload.items : [];
  if (!items.length) {
    box.innerHTML = '<div class="admin-risk-note">Alle aktiven Produkte haben aktuell ein verwertbares Marktprofil.</div>';
    return;
  }
  box.innerHTML = '<div class="admin-worklist">' + items.slice(0, 8).map(function(item){
    var title = item.product_name || item.product_id || 'Produkt';
    var meta = [item.isin, item.lookup_mode, item.currency, item.pricing_note].filter(Boolean).join(' / ');
    return '<div class="admin-workitem"><div class="admin-workitem-title">' + escapeHtml(title) + '</div>' + escapeHtml(meta || 'Kein Mapping-Kontext vorhanden.') + '</div>';
  }).join('') + (items.length > 8 ? '<div class="admin-health-s">+' + String(items.length - 8) + ' weitere Produkte</div>' : '') + '</div>';
}

async function adminLoadMappingGaps(showLog) {
  try {
    var payload = await API.get('/admin/prices/mapping-gaps');
    adminSystemState.mappingGaps = payload;
    renderAdminMappingGaps(payload);
    renderAdminDashboard();
    if (showLog) showAdminResult('OK: Mapping-Arbeitskorb aktualisiert', false);
    return payload;
  } catch (e) {
    var msg = parseApiError(e, 'Mapping-Lücken konnten nicht geladen werden.');
    var box = document.getElementById('admin-mapping-gaps');
    if (box) box.innerHTML = '<div class="admin-risk-note danger">' + escapeHtml(msg) + '</div>';
    if (showLog) showAdminResult('Warnung: ' + msg, true);
    return null;
  }
}

function renderAdminDbStatus() {
  var box = document.getElementById('admin-db-status');
  if (!box) return;
  var compliance = adminSystemState.compliance || {};
  var warnings = Array.isArray(compliance.warnings) ? compliance.warnings : [];
  var backupsPayload = adminSystemState.backups || {};
  var backups = Array.isArray(backupsPayload.backups) ? backupsPayload.backups : [];
  var latestBackup = backups[0] || adminSystemState.lastBackup || null;
  var backupAge = adminDaysSince(latestBackup && (latestBackup.modified_at || latestBackup.created_at));
  var paths = adminSystemState.paths || {};
  var controls = compliance.controls || {};
  var maintenanceItems = [
    { tone: latestBackup ? (backupAge != null && backupAge > 7 ? 'warn' : 'ok') : 'warn', title: '1. Backup erstellen', body: latestBackup ? ('Letztes Backup: ' + adminFormatDateTime(latestBackup.modified_at || latestBackup.created_at)) : 'Vor Wartung, Updates oder Datenmigration zuerst sichern.', section: 'sec-db', action: 'Backup', onclick: 'adminBackup()' },
    { tone: adminSystemState.integrity && adminSystemState.integrity.status === 'ok' ? 'ok' : 'warn', title: '2. Integrität prüfen', body: adminSystemState.integrity && adminSystemState.integrity.status ? ('Letzter Check: ' + adminSystemState.integrity.status) : 'Nach Sicherung Datenbankintegrität kontrollieren.', section: 'sec-db', action: 'Check', onclick: 'adminIntegrity()' },
    { tone: 'ok', title: '3. Speicher optimieren', body: 'Nach erfolgreichen Checks kann die Datenbank kompaktiert werden.', section: 'sec-db', action: 'Optimieren', onclick: 'adminOptimize()' },
    { tone: 'ok', title: '4. Support-Bundle bei Bedarf', body: 'Nur für Diagnosefälle. Enthalten sind redaktierte Logs und Statusdaten.', section: 'sec-db', action: 'Bundle', onclick: 'adminSupportBundle()' }
  ];
  box.innerHTML =
    '<div class="admin-health-grid">'
    + adminHealthCard('Compliance', warnings.length ? 'Hinweise' : (compliance.status || 'n/a'), warnings[0] || 'Kontrollen ohne offene Warnung.', warnings.length ? 'warn' : (compliance.status ? 'ok' : ''))
    + adminHealthCard('Backups', backupsPayload.count != null ? String(backupsPayload.count) : String(backups.length), latestBackup ? ('Letztes Backup: ' + adminFormatDateTime(latestBackup.modified_at || latestBackup.created_at)) : 'Noch keine Backup-Historie geladen.', latestBackup ? (backupAge != null && backupAge > 7 ? 'warn' : 'ok') : 'warn')
    + adminHealthCard('DB-Schutz', controls.db_encryption_enabled ? 'aktiv' : 'offen', controls.sqlcipher_available ? 'SQLCipher verfügbar' : 'SQLCipher nicht bestätigt', controls.db_encryption_enabled ? 'ok' : 'warn')
    + '</div>'
    + '<div style="margin-top:10px"><div class="admin-health-k" style="margin-bottom:6px">Empfohlene Wartungsfolge</div><div class="admin-action-list">' + maintenanceItems.map(adminDashboardActionHtml).join('') + '</div></div>'
    + '<div class="admin-risk-note" style="margin-top:10px"><strong>Speicherorte</strong>'
    + 'DB: ' + escapeHtml(paths.db_file || 'n/a') + '<br>Backups: ' + escapeHtml(paths.backup_dir || 'n/a') + '<br>Logs: ' + escapeHtml(paths.log_file || 'n/a')
    + '</div>';
  normalizeVisibleMojibake(box);
}
async function adminLoadSystemHealth(showLog) {
  var results = await Promise.allSettled([
    API.get('/admin/system/compliance'),
    API.get('/admin/system/backups'),
    API.get('/admin/system/paths'),
    (window.AresAPI && window.AresAPI.updates ? window.AresAPI.updates.getState() : Promise.resolve({ enabled: false }))
  ]);
  if (results[0].status === 'fulfilled') adminSystemState.compliance = results[0].value;
  if (results[1].status === 'fulfilled') adminSystemState.backups = results[1].value;
  if (results[2].status === 'fulfilled') adminSystemState.paths = results[2].value;
  if (results[3].status === 'fulfilled') adminSystemState.update = results[3].value;
  adminSystemState.lastLoadedAt = new Date().toISOString();
  renderAdminDbStatus();
  renderAdminDashboard();
  if (showLog) showAdminResult('OK: Systemzustand aktualisiert', false);
  return adminSystemState;
}
function readAdminMappingLimit() {
  var raw = parseInt(getInputValue('admin-mapping-limit'), 10);
  if (!isFinite(raw) || raw < 1) return 20;
  return Math.min(100, raw);
}

function readAdminMappingFlags() {
  return {
    limit: readAdminMappingLimit(),
    overwrite_symbol: !!(document.getElementById('admin-overwrite-symbol') || {}).checked,
    overwrite_name: !!(document.getElementById('admin-overwrite-name') || {}).checked,
    overwrite_currency: !!(document.getElementById('admin-overwrite-currency') || {}).checked
  };
}

function setAdminOverrideError(message) {
  var errEl = document.getElementById('admin-override-error');
  if (!errEl) return;
  if (!message) {
    errEl.style.display = 'none';
    errEl.textContent = '';
    return;
  }
  errEl.textContent = message;
  errEl.style.display = 'block';
}

function renderAdminOverrideBadge(payload) {
  var badge = document.getElementById('admin-override-badge');
  if (!badge) return;
  if (!payload) {
    badge.style.display = 'none';
    badge.textContent = '';
    return;
  }
  var mode = String(payload.lookup_mode_override || '').trim();
  var symbol = String(payload.lookup_symbol_override || '').trim();
  var active = !!(mode || symbol);
  badge.style.display = 'inline-block';
  badge.style.background = active ? 'var(--warn-lt)' : 'var(--bg2)';
  badge.style.borderColor = active ? 'rgba(122,82,0,0.2)' : 'var(--b1)';
  badge.style.color = active ? 'var(--warn)' : 'var(--n6)';
  badge.textContent = active
    ? ('Aktiver Override: ' + (mode || 'Standard-Modus') + ' / ' + (symbol || 'Standard-Symbol'))
    : 'Aktiver Override: Standard';
}

function normalizeAdminProductReference(value) {
  return String(value || '').trim().toLowerCase();
}

function findAdminProductByReference(products, productRef) {
  var normalized = normalizeAdminProductReference(productRef);
  if (!normalized || !Array.isArray(products)) return null;
  return products.find(function(item) {
    return normalizeAdminProductReference(item && item.id) === normalized
      || normalizeAdminProductReference(item && item.product_name) === normalized;
  }) || null;
}

async function adminLoadProductOverrideContext() {
  var productRef = getInputValue('admin-override-product').trim();
  if (!productRef) {
    setAdminOverrideError('');
    renderAdminOverrideBadge(null);
    return null;
  }
  try {
    var products = await API.get('/products');
    var match = findAdminProductByReference(products, productRef);
    if (!match) {
      renderAdminOverrideBadge(null);
      setAdminOverrideError('Produkt nicht gefunden: ' + productRef);
      return null;
    }
    setInputValue('admin-override-mode', match.lookup_mode_override || '');
    setInputValue('admin-override-symbol', match.lookup_symbol_override || '');
    renderAdminOverrideBadge(match);
    setAdminOverrideError('');
    return match;
  } catch (e) {
    setAdminOverrideError(parseApiError(e, 'Produkt-Kontext konnte nicht geladen werden.'));
    renderAdminOverrideBadge(null);
    return null;
  }
}

function adminProviderName(meta) {
  if (!meta) return 'n/a';
  var label = String(meta.label || meta.name || 'n/a');
  if (meta.api_key_required && !meta.api_key_present) label += ' (Key fehlt)';
  return label;
}

function formatAdminProductBatch(label, payload) {
  var lines = [
    label,
    'Verarbeitet: ' + String(payload && payload.processed || 0),
    'Angewendet: ' + String(payload && payload.applied || 0),
    'Übersprungen: ' + String(payload && payload.skipped || 0),
    'Fehlgeschlagen: ' + String(payload && payload.failed || 0),
    'Dry Run: ' + ((payload && payload.dry_run) ? 'Ja' : 'Nein')
  ];
  var items = payload && Array.isArray(payload.items) ? payload.items.slice(0, 8) : [];
  if (items.length) {
    lines.push('');
    items.forEach(function(item){
      var candidate = item && item.applied_candidate || null;
      var detail = String(item && item.detail || '').trim();
      var identity = String(item && (item.product_name || item.product_id) || '?');
      var candidateLabel = candidate ? (' -> ' + [candidate.symbol||candidate.ticker, candidate.exchange_code||candidate.exch_code, candidate.currency].filter(Boolean).join(' / ')) : '';
      lines.push('- [' + String(item && item.status || '?') + '] ' + identity + (detail ? ' - ' + detail : '') + candidateLabel);
    });
  }
  return lines.join('\n');
}

function formatAdminPriceRefresh(payload) {
  var setup = payload && payload.setup || {};
  var lines = [
    'Preisrefresh',
    'Provider: ' + String(payload && payload.provider || '?') + (payload && payload.fallback_provider ? ' -> Fallback ' + String(payload.fallback_provider) : ''),
    'Verarbeitet: ' + String(payload && payload.processed || 0),
    'Neu: ' + String(payload && payload.inserted || 0),
    'Aktualisiert: ' + String(payload && payload.updated || 0),
    'Unverändert: ' + String(payload && payload.unchanged || 0),
    'Fehlgeschlagen: ' + String(payload && payload.failed || 0)
  ];
  if (setup && typeof setup === 'object') {
    lines.push('Backend-.env: ' + (setup.env_file_exists ? 'vorhanden' : 'fehlt'));
    if (Array.isArray(setup.current_missing_requirements) && setup.current_missing_requirements.length) {
      lines.push('Aktive Provider blockiert: ' + setup.current_missing_requirements.map(function(item){
        return String(item.provider_label || item.provider || '?') + ' [' + String(item.role_label || item.role || '?') + ']';
      }).join(', '));
    }
    if (Array.isArray(setup.target_missing_requirements) && setup.target_missing_requirements.length) {
      lines.push('Ziel-Keys offen: ' + setup.target_missing_requirements.slice(0, 4).map(function(item){
        return String(item.provider_label || item.provider || '?');
      }).join(', '));
    }
  }
  var failures = payload && Array.isArray(payload.failures) ? payload.failures.slice(0, 8) : [];
  if (failures.length) {
    lines.push('');
    failures.forEach(function(item){
      lines.push('- ' + String(item.product_name || item.product_id || '?') + ': ' + String(item.error || '?'));
    });
  }
  return lines.join('\n');
}

function formatAdminMarketSummary(priceStatus, productStatus) {
  var providerRoles = priceStatus && priceStatus.provider_roles || {};
  var setup = priceStatus && priceStatus.setup || {};
  var priceRole = providerRoles.market_prices || {};
  var refRole = providerRoles.reference_data || {};
  var mapRole = providerRoles.id_mapping || {};
  var quality = productStatus && productStatus.price_quality || priceStatus && priceStatus.quality || {};
  function statusCard(label, value, sub) {
    return '<div class="market-runtime-card">'
      + '<div class="market-runtime-k">' + escapeHtml(label) + '</div>'
      + '<div class="market-runtime-v">' + escapeHtml(value) + '</div>'
      + (sub ? '<div class="market-runtime-s">' + escapeHtml(sub) + '</div>' : '')
      + '</div>';
  }
  var cards = [
    statusCard('Aktive Produkte', String(productStatus && productStatus.active_products || quality.active_products_count || 0), 'Backend-.env: ' + (setup.env_file_exists ? 'vorhanden' : 'fehlt')),
    statusCard('Preisruntime', adminProviderName(priceRole.current && priceRole.current.primary), 'Ziel: ' + adminProviderName(priceRole.target && priceRole.target.primary)),
    statusCard('Referenzdaten', adminProviderName(refRole.current && refRole.current.primary), 'Ziel: ' + adminProviderName(refRole.target && refRole.target.primary)),
    statusCard('Identifier-Mapping', adminProviderName(mapRole.current && mapRole.current.primary), 'Ziel: ' + adminProviderName(mapRole.target && mapRole.target.primary)),
    statusCard('Preisqualität', String(quality.coverage_pct || 0) + '% Abdeckung / ' + String(quality.fresh_coverage_pct || 0) + '% fresh', 'Fehlende Preise: ' + String(quality.missing_price_count || 0) + ' · Marktprofil-Lücken: ' + String(quality.mapping_gap_count || 0)),
    statusCard('Währungs-Abgleich', String(productStatus && productStatus.currency_mismatch_count || 0) + (productStatus && productStatus.currency_mismatch_count ? ' Konflikt(e)' : ' ok'), 'Stammdaten-Währung vs. Börse (SW/VX/DE/L/...) — rein lokaler Abgleich, kein Live-Kurs-Call.'),
    statusCard('OpenFIGI & EODHD', 'Mapping ' + String(productStatus && productStatus.openfigi_mapped_count || 0) + ' / Sync ' + String(productStatus && productStatus.reference_synced_count || 0), 'Offen: OpenFIGI ' + String(productStatus && productStatus.openfigi_pending_count || 0) + ' · EODHD ' + String(productStatus && productStatus.reference_pending_count || 0)),
    statusCard('Lookup-Overrides', String(productStatus && productStatus.lookup_mode_override_count || 0), 'Direkt ' + String(quality.direct_symbol_lookup_products_count || 0) + ' · ISIN ' + String(quality.direct_isin_lookup_products_count || 0) + ' · Proxy ' + String(quality.proxy_lookup_products_count || 0)),
    statusCard('Provider-Strategie', 'Twelve Data · EODHD · OpenFIGI', 'Produktive API-Runtime statt Google-Finance-/Sheets-Scrapes.')
  ];
  var samples = productStatus && productStatus.samples || {};
  var openfigiSamples = Array.isArray(samples.openfigi_pending) ? samples.openfigi_pending.slice(0, 3) : [];
  var referenceSamples = Array.isArray(samples.reference_pending) ? samples.reference_pending.slice(0, 3) : [];
  var sections = [];
  if (openfigiSamples.length) {
    sections.push('<div><div class="market-runtime-k" style="margin-bottom:6px">OpenFIGI offen</div><div style="display:grid;gap:6px">' + openfigiSamples.map(function(item){
      return '<div class="market-runtime-card"><div class="market-runtime-v">' + escapeHtml(String(item.product_name || item.product_id || '?')) + '</div><div class="market-runtime-s">' + escapeHtml(String(item.isin || 'ohne ISIN')) + '</div></div>';
    }).join('') + '</div></div>');
  }
  if (referenceSamples.length) {
    sections.push('<div><div class="market-runtime-k" style="margin-bottom:6px">Referenzdaten offen</div><div style="display:grid;gap:6px">' + referenceSamples.map(function(item){
      return '<div class="market-runtime-card"><div class="market-runtime-v">' + escapeHtml(String(item.product_name || item.product_id || '?')) + '</div><div class="market-runtime-s">' + escapeHtml([item.symbol, item.isin].filter(Boolean).join(' / ')) + '</div></div>';
    }).join('') + '</div></div>');
  }
  var currencyMismatchSamples = Array.isArray(samples.currency_mismatches) ? samples.currency_mismatches.slice(0, 8) : [];
  if (currencyMismatchSamples.length) {
    sections.push('<div><div class="market-runtime-k" style="margin-bottom:6px">⚠ Währungs-Konflikte (Stammdaten vs. Börse)</div><div style="display:grid;gap:6px">' + currencyMismatchSamples.map(function(item){
      return '<div class="market-runtime-card"><div class="market-runtime-v">' + escapeHtml(String(item.product_name || item.product_id || '?')) + '</div><div class="market-runtime-s">' + escapeHtml(String(item.warning || '?')) + '</div></div>';
    }).join('') + '</div></div>');
  }
  var targetMissing = Array.isArray(setup.target_missing_requirements) ? setup.target_missing_requirements.slice(0, 5) : [];
  if (targetMissing.length) {
    sections.push('<div><div class="market-runtime-k" style="margin-bottom:6px">Zielprovider noch offen</div><div style="display:grid;gap:6px">' + targetMissing.map(function(item){
      return '<div class="market-runtime-card"><div class="market-runtime-v">' + escapeHtml(String(item.role_label || item.role || '?')) + '</div><div class="market-runtime-s">' + escapeHtml(String(item.provider_label || item.provider || '?') + ' (' + String(item.issue || 'offen') + ')') + '</div></div>';
    }).join('') + '</div></div>');
  }
  var warnings = Array.isArray(setup.warnings) ? setup.warnings.slice(0, 4) : [];
  if (warnings.length) {
    sections.push('<div><div class="market-runtime-k" style="margin-bottom:6px">Betriebshinweise</div><div style="display:grid;gap:6px">' + warnings.map(function(item){
      return '<div class="market-runtime-card"><div class="market-runtime-s" style="margin-top:0">' + escapeHtml(String(item || '?')) + '</div></div>';
    }).join('') + '</div></div>');
  }
  return '<div style="display:grid;gap:12px">'
    + '<div class="market-runtime-grid">' + cards.join('') + '</div>'
    + (sections.length ? sections.join('') : '')
    + '</div>';
}

function setAdminMarketActionState(buttonId, enabled, enabledLabel, blockedLabel, titleText) {
  var btn = document.getElementById(buttonId);
  if (!btn) return;
  btn.disabled = !enabled;
  btn.textContent = enabled ? enabledLabel : blockedLabel;
  btn.style.opacity = enabled ? '1' : '0.55';
  if (titleText) btn.title = titleText;
  else btn.removeAttribute('title');
}

function applyAdminMarketControls(priceStatus) {
  var providerRoles = priceStatus && priceStatus.provider_roles || {};
  var priceRole = providerRoles.market_prices || {};
  var refRole = providerRoles.reference_data || {};
  var mapRole = providerRoles.id_mapping || {};
  var pricePrimary = priceRole.current && priceRole.current.primary || null;
  var refTarget = refRole.target && refRole.target.primary || null;
  var mapTarget = mapRole.target && mapRole.target.primary || null;
  var priceReady = !pricePrimary || pricePrimary.configured !== false;
  var refReady = !refTarget || refTarget.configured !== false;
  var mapReady = !mapTarget || mapTarget.configured !== false;

  setAdminMarketActionState('btn-admin-price-refresh', priceReady, 'Preise aktualisieren', 'Preise blockiert', priceReady ? 'Aktive Preisruntime ausführen' : 'Aktiver Preisprovider ist nicht konfiguriert.');
  setAdminMarketActionState('btn-admin-openfigi-preview', mapReady, 'OpenFIGI Dry Run', 'OpenFIGI blockiert', mapReady ? 'OpenFIGI-Mapping prüfen' : 'OpenFIGI ist aktuell nicht konfiguriert.');
  setAdminMarketActionState('btn-admin-openfigi-apply', mapReady, 'OpenFIGI anwenden', 'OpenFIGI blockiert', mapReady ? 'OpenFIGI-Mapping übernehmen' : 'OpenFIGI ist aktuell nicht konfiguriert.');
  setAdminMarketActionState('btn-admin-eodhd-preview', refReady, 'EODHD Dry Run', 'EODHD blockiert', refReady ? 'EODHD-Referenzdaten prüfen' : 'EODHD braucht einen konfigurierten API-Key.');
  setAdminMarketActionState('btn-admin-eodhd-apply', refReady, 'EODHD anwenden', 'EODHD blockiert', refReady ? 'EODHD-Referenzdaten übernehmen' : 'EODHD braucht einen konfigurierten API-Key.');
}

async function adminRefreshMarketStatus(showLog) {
  try {
    var results = await Promise.all([
      API.get('/admin/prices/status'),
      API.get('/products/market-data/status')
    ]);
    var priceStatus = results[0];
    var productStatus = results[1];
    adminSystemState.priceStatus = priceStatus;
    adminSystemState.productStatus = productStatus;
    adminSystemState.lastLoadedAt = new Date().toISOString();
    applyAdminMarketControls(priceStatus);
    adminMarketStatusBox(formatAdminMarketSummary(priceStatus, productStatus), false, true);
    renderAdminDashboard();
    adminLoadMappingGaps(false);
    if (showLog) showAdminResult('✓ Marktstatus aktualisiert', false);
    return { priceStatus: priceStatus, productStatus: productStatus };
  } catch(e) {
    var msg = parseApiError(e, 'Marktstatus konnte nicht geladen werden.');
    adminMarketStatusBox('✗ ' + msg, true);
    if (showLog) showAdminResult('✗ ' + msg, true);
    throw e;
  }
}
function adminBpsToPercentValue(value) {
  if (value == null || value === '') return '';
  return (Number(value) / 100).toFixed(2).replace(/\.00$/, '').replace(/(\.\d)0$/, '$1');
}
function adminPercentInputToBps(id) {
  var raw = getInputValue(id).trim();
  if (!raw) return null;
  var num = Number(raw.replace(',', '.'));
  return Number.isFinite(num) ? Math.round(num * 100) : null;
}
var adminCurrentCapitalMarketAssumptions = null;
var ADMIN_CMA_DEFAULTS = {
  assumption_set_name: 'House View Standard',
  bonds_chf_ig_return_bps: 220,
  bonds_chf_ig_vol_bps: 350,
  bonds_fx_hedged_return_bps: 220,
  bonds_fx_hedged_vol_bps: 430,
  bonds_hy_return_bps: 420,
  bonds_hy_vol_bps: 950,
  equity_ch_return_bps: 620,
  equity_ch_vol_bps: 1450,
  equity_intl_return_bps: 700,
  equity_intl_vol_bps: 1600,
  equity_em_return_bps: 760,
  equity_em_vol_bps: 1900,
  real_estate_ch_return_bps: 450,
  real_estate_ch_vol_bps: 820,
  alternatives_gold_return_bps: 120,
  alternatives_gold_vol_bps: 1200,
  liquidity_return_bps: 80,
  liquidity_vol_bps: 15
};
var ADMIN_CMA_DEFAULT_CORRELATION_MATRIX = [
  [1.00, -0.20, 0.35, 0.20, 0.05],
  [-0.20, 1.00, 0.10, -0.05, 0.10],
  [0.35, 0.10, 1.00, 0.15, 0.05],
  [0.20, -0.05, 0.15, 1.00, 0.00],
  [0.05, 0.10, 0.05, 0.00, 1.00]
];
var ADMIN_CMA_SUBASSET_DEFAULTS = [
  { name: 'Aktien Schweiz', asset_class: 'Aktien', expected_return_bps: 620, expected_volatility_bps: 1450 },
  { name: 'Aktien Schweiz Small/Mid', asset_class: 'Aktien', expected_return_bps: 670, expected_volatility_bps: 1650 },
  { name: 'Aktien Global', asset_class: 'Aktien', expected_return_bps: 700, expected_volatility_bps: 1600 },
  { name: 'Aktien Europa', asset_class: 'Aktien', expected_return_bps: 640, expected_volatility_bps: 1550 },
  { name: 'Aktien Schwellenlaender', asset_class: 'Aktien', expected_return_bps: 760, expected_volatility_bps: 1900 },
  { name: 'Obligationen CHF IG', asset_class: 'Obligationen', expected_return_bps: 220, expected_volatility_bps: 350 },
  { name: 'Obligationen Global Hedged', asset_class: 'Obligationen', expected_return_bps: 220, expected_volatility_bps: 430 },
  { name: 'Obligationen High Yield', asset_class: 'Obligationen', expected_return_bps: 420, expected_volatility_bps: 950 },
  { name: 'Obligationen Emerging', asset_class: 'Obligationen', expected_return_bps: 400, expected_volatility_bps: 1100 },
  { name: 'Immobilien Schweiz', asset_class: 'Immobilien', expected_return_bps: 450, expected_volatility_bps: 820 },
  { name: 'Immobilien Global', asset_class: 'Immobilien', expected_return_bps: 410, expected_volatility_bps: 980 },
  { name: 'Gold / Rohstoffe', asset_class: 'Alternative', expected_return_bps: 120, expected_volatility_bps: 1200 },
  { name: 'Liquid Alternatives', asset_class: 'Alternative', expected_return_bps: 320, expected_volatility_bps: 700 },
  { name: 'Hedge Funds', asset_class: 'Alternative', expected_return_bps: 420, expected_volatility_bps: 900 },
  { name: 'Private Equity', asset_class: 'Alternative', expected_return_bps: 650, expected_volatility_bps: 2200 },
  { name: 'Krypto', asset_class: 'Alternative', expected_return_bps: 800, expected_volatility_bps: 4500 },
  { name: 'Geldmarktfonds', asset_class: 'Liquiditaet', expected_return_bps: 80, expected_volatility_bps: 15 },
  { name: 'Festgeld', asset_class: 'Liquiditaet', expected_return_bps: 100, expected_volatility_bps: 10 }
];
function adminPercentLabelFromBps(value) {
  var display = adminBpsToPercentValue(value);
  return display ? display + '%' : 'n/a';
}
function adminSafeJsonParse(raw, allowArray) {
  if (!raw) return allowArray ? [] : {};
  try {
    var parsed = JSON.parse(raw);
    if (allowArray) return Array.isArray(parsed) ? parsed : [];
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return {};
    return parsed;
  } catch (e) {
    return null;
  }
}
function adminCmaBaseYear() {
  var raw = getInputValue('admin-cma-valid-from').trim();
  var year = Number(String(raw || '').slice(0, 4));
  if (!Number.isFinite(year) || year < 2000) year = new Date().getFullYear();
  return year;
}
function adminDefaultInflationPath(baseYear) {
  var year = Number(baseYear) || new Date().getFullYear();
  return {
    [String(year)]: 50,
    [String(year + 1)]: 70,
    [String(year + 2)]: 60,
    [String(year + 3)]: 50,
    [String(year + 4)]: 60
  };
}
function adminDefaultSubAssetPayload() {
  var payload = {};
  ADMIN_CMA_SUBASSET_DEFAULTS.forEach(function(item) {
    payload[item.name] = {
      asset_class: item.asset_class,
      expected_return_bps: item.expected_return_bps,
      expected_volatility_bps: item.expected_volatility_bps
    };
  });
  return payload;
}
function adminNormalizeInflationPath(rawJson) {
  if (rawJson && String(rawJson).trim().charAt(0) === '[') return null;
  var parsed = adminSafeJsonParse(rawJson, false);
  if (parsed === null) return null;
  var normalized = {};
  Object.keys(parsed || {}).forEach(function(rawYear) {
    var year = Number(String(rawYear).trim());
    var value = Number(parsed[rawYear]);
    if (Number.isFinite(year) && Number.isFinite(value)) normalized[String(Math.round(year))] = Math.round(value);
  });
  return normalized;
}
function adminNormalizeSubAssetPayload(rawJson) {
  if (rawJson && String(rawJson).trim().charAt(0) === '[') return null;
  var parsed = adminSafeJsonParse(rawJson, false);
  if (parsed === null) return null;
  var normalized = {};
  Object.keys(parsed || {}).forEach(function(name) {
    var raw = parsed[name];
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return;
    normalized[String(name)] = {
      asset_class: String(raw.asset_class || ''),
      expected_return_bps: Number.isFinite(Number(raw.expected_return_bps)) ? Math.round(Number(raw.expected_return_bps)) : 0,
      expected_volatility_bps: Number.isFinite(Number(raw.expected_volatility_bps)) ? Math.round(Number(raw.expected_volatility_bps)) : 0
    };
  });
  return normalized;
}
function adminCorrelationMatrixPayload() {
  var raw = getInputValue('admin-cma-correlation').trim();
  if (!raw) return null;
  var parsed = adminSafeJsonParse(raw, true);
  if (parsed === null || !Array.isArray(parsed) || parsed.length !== 5 || parsed.some(function(row){ return !Array.isArray(row) || row.length !== 5; })) {
    throw new Error('Korrelationsmatrix muss ein 5x5 JSON-Array sein.');
  }
  return JSON.stringify(parsed.map(function(row){
    return row.map(function(value){
      var num = Number(value);
      return Number.isFinite(num) ? Number(num.toFixed(4)) : 0;
    });
  }), null, 2);
}
function adminRenderCorrelationPreview() {
  var preview = document.getElementById('admin-cma-correlation-preview');
  if (!preview) return;
  try {
    var matrix = JSON.parse(adminCorrelationMatrixPayload() || '[]');
    if (!Array.isArray(matrix) || !matrix.length) {
      preview.innerHTML = '<div style="font-size:12px;color:var(--n5)">Standardmatrix wird verwendet, solange keine 5x5 Matrix hinterlegt ist.</div>';
      return;
    }
    var labels = ['Aktien','Obligationen','Immobilien','Alternative','Liquidität'];
    var rows = matrix.map(function(row, idx){
      var values = row.map(function(v){ return '<td style="padding:4px 6px;text-align:right;font-size:12px;color:var(--n7)">' + escapeHtml(fmtNumber(Number(v),2)) + '</td>'; }).join('');
      return '<tr><td style="padding:4px 6px;font-size:12px;color:var(--n5);white-space:nowrap">' + escapeHtml(labels[idx] || ('Bucket ' + (idx + 1))) + '</td>' + values + '</tr>';
    }).join('');
    preview.innerHTML = '<div style="font-size:12px;color:var(--n4);margin-bottom:6px">5x5 Korrelationsmatrix für Aktien / Obligationen / Immobilien / Alternative / Liquidität</div>'
      + '<div style="overflow-x:auto"><table style="width:100%;border-collapse:collapse"><tbody>' + rows + '</tbody></table></div>';
  } catch (e) {
    preview.innerHTML = '<div style="font-size:12px;color:var(--neg)">Korrelationsmatrix noch nicht lesbar.</div>';
  }
}
// Redesign 2026-06-10: Editierbares 5x5-Korrelations-Grid statt roher JSON-Textarea.
// Das Grid ist die Editor-Schicht ueber der Textarea (Datenquelle bleibt die Textarea,
// Save-Pfad via adminCorrelationMatrixPayload unveraendert). Diagonale gesperrt = 1.0,
// Eingabe spiegelt automatisch, Live-Validierung [-1,1] + Symmetrie + PSD (Cholesky).
var ADMIN_CORR_LABELS = ['Aktien', 'Obli', 'Immo', 'Alt', 'Liq'];
function adminParseCorrelation(rawJson) {
  var m = adminSafeJsonParse(rawJson || '', true);
  if (!Array.isArray(m) || m.length !== 5 || m.some(function(r){ return !Array.isArray(r) || r.length !== 5; })) return null;
  return m.map(function(r){ return r.map(function(v){ var n = Number(v); return Number.isFinite(n) ? n : 0; }); });
}
function renderAdminCorrelationGrid(rawJson) {
  var container = document.getElementById('admin-cma-correlation-grid');
  if (!container) return;
  var m = adminParseCorrelation(rawJson) || adminParseCorrelation(JSON.stringify(ADMIN_CMA_DEFAULT_CORRELATION_MATRIX));
  if (!m) return;
  var html = '<table style="border-collapse:collapse;font-size:12px"><thead><tr><th></th>';
  ADMIN_CORR_LABELS.forEach(function(l){ html += '<th style="padding:2px 4px;color:var(--n4);font-weight:600;text-align:center">' + l + '</th>'; });
  html += '</tr></thead><tbody>';
  for (var i = 0; i < 5; i++) {
    html += '<tr><td style="padding:2px 6px;color:var(--n5);white-space:nowrap;font-weight:600">' + ADMIN_CORR_LABELS[i] + '</td>';
    for (var j = 0; j < 5; j++) {
      var v = (m[i] && m[i][j] != null) ? Number(m[i][j]) : (i === j ? 1 : 0);
      if (i === j) {
        html += '<td style="padding:1px"><input class="fi" id="corr-' + i + '-' + j + '" data-i="' + i + '" data-j="' + j + '" type="number" value="1" readonly tabindex="-1" style="font-size:12px;width:54px;text-align:center;background:var(--bg2);color:var(--n5)"></td>';
      } else {
        html += '<td style="padding:1px"><input class="fi" id="corr-' + i + '-' + j + '" data-i="' + i + '" data-j="' + j + '" type="number" step="0.05" min="-1" max="1" value="' + String(Number(v.toFixed(4))) + '" style="font-size:10px;width:54px;text-align:center"></td>';
      }
    }
    html += '</tr>';
  }
  html += '</tbody></table>';
  container.innerHTML = html;
  adminRenderCorrelationStatus();
}
function adminCollectCorrelationJsonFromGrid() {
  var m = [];
  for (var i = 0; i < 5; i++) {
    var row = [];
    for (var j = 0; j < 5; j++) {
      if (i === j) { row.push(1); continue; }
      var el = document.getElementById('corr-' + i + '-' + j);
      var n = el ? Number(el.value) : 0;
      if (!Number.isFinite(n)) n = 0;
      n = Math.max(-1, Math.min(1, n));
      row.push(Number(n.toFixed(4)));
    }
    m.push(row);
  }
  return JSON.stringify(m);
}
function adminCorrelationGridInput(target) {
  if (!target || target.dataset == null || target.dataset.i == null) return;
  var i = Number(target.dataset.i), j = Number(target.dataset.j);
  if (i === j) { target.value = '1'; return; }
  var n = Number(target.value);
  if (Number.isFinite(n)) {
    n = Math.max(-1, Math.min(1, n));
    var mirror = document.getElementById('corr-' + j + '-' + i);
    if (mirror) mirror.value = String(Number(n.toFixed(4)));
  }
  setInputValue('admin-cma-correlation', adminCollectCorrelationJsonFromGrid());
  adminRenderCorrelationStatus();
  adminRenderCorrelationPreview();
}
// Positiv-Semidefinit-Pruefung via Cholesky (5x5, mit Toleranz).
function adminIsPSD(m) {
  var n = m.length, L = [];
  for (var a = 0; a < n; a++) { L.push(new Array(n).fill(0)); }
  for (var i = 0; i < n; i++) {
    for (var j = 0; j <= i; j++) {
      var sum = m[i][j];
      for (var k = 0; k < j; k++) sum -= L[i][k] * L[j][k];
      if (i === j) {
        if (sum < -1e-9) return false;
        L[i][j] = Math.sqrt(Math.max(sum, 0));
      } else {
        L[i][j] = (L[j][j] > 1e-12) ? sum / L[j][j] : 0;
      }
    }
  }
  return true;
}
function adminRenderCorrelationStatus() {
  var el = document.getElementById('admin-cma-correlation-status');
  if (!el) return;
  var m = adminParseCorrelation(getInputValue('admin-cma-correlation'));
  if (!m) { el.textContent = '⚠ Matrix nicht lesbar (5×5 erwartet).'; el.style.color = 'var(--neg)'; return; }
  var problems = [];
  for (var i = 0; i < 5; i++) {
    for (var j = 0; j < 5; j++) {
      if (Math.abs(m[i][j]) > 1.0001) problems.push(ADMIN_CORR_LABELS[i] + '/' + ADMIN_CORR_LABELS[j] + ' ausserhalb [-1,1]');
      if (Math.abs(m[i][j] - m[j][i]) > 0.001) problems.push('unsymmetrisch ' + ADMIN_CORR_LABELS[i] + '/' + ADMIN_CORR_LABELS[j]);
    }
  }
  var psd = problems.length ? false : adminIsPSD(m);
  if (problems.length) { el.textContent = '⚠ ' + problems.slice(0, 3).join(' · '); el.style.color = 'var(--neg)'; }
  else if (!psd) { el.textContent = '⚠ Nicht positiv semidefinit — bricht im Monte-Carlo (Cholesky-Zerlegung). Bitte Werte anpassen.'; el.style.color = 'var(--neg)'; }
  else { el.textContent = '✓ Valide: symmetrisch, alle Werte in [-1, 1], positiv semidefinit.'; el.style.color = 'var(--pos)'; }
}
function setAdminCmaError(message) {
  var el = document.getElementById('admin-cma-error');
  if (!el) return;
  el.style.display = message ? 'block' : 'none';
  el.textContent = message || '';
}
function renderAdminInflationPlanner(rawJson) {
  var container = document.getElementById('admin-cma-inflation-grid');
  if (!container) return;
  var baseYear = adminCmaBaseYear();
  var parsed = adminNormalizeInflationPath(rawJson);
  if (parsed === null) parsed = {};
  var fallback = adminDefaultInflationPath(baseYear);
  var html = '';
  for (var idx = 0; idx < 5; idx += 1) {
    var year = String(baseYear + idx);
    var value = parsed[year];
    if (value == null) value = fallback[year];
    html += '<div style="display:grid;grid-template-columns:70px 1fr;gap:8px;align-items:center;padding:6px 0;border-bottom:1px solid var(--b1)">'
      + '<div id="admin-cma-infl-year-' + idx + '" style="font-size:12px;color:var(--n5);font-weight:600">' + escapeHtml(year) + '</div>'
      + '<input class="fi" id="admin-cma-infl-value-' + idx + '" type="number" step="0.1" value="' + escapeHtml(adminBpsToPercentValue(value)) + '" style="font-size:11px">'
      + '</div>';
  }
  container.innerHTML = html;
  var preview = document.getElementById('admin-cma-inflation-preview');
  if (preview) {
    var values = [];
    for (var i = 0; i < 5; i += 1) {
      var yearText = String(baseYear + i);
      var val = parsed[yearText];
      if (val == null) val = fallback[yearText];
      values.push('<span style="display:inline-flex;gap:4px;align-items:center;padding:4px 7px;border:1px solid var(--b1);border-radius:999px;background:var(--surface);font-size:12px;color:var(--n6)"><strong style="color:var(--n8)">' + escapeHtml(yearText) + '</strong>' + escapeHtml(adminPercentLabelFromBps(val)) + '</span>');
    }
    preview.innerHTML = values.join('');
  }
}
function adminCollectInflationPathJsonFromPlanner() {
  var payload = {};
  for (var idx = 0; idx < 5; idx += 1) {
    var yearEl = document.getElementById('admin-cma-infl-year-' + idx);
    var year = yearEl ? String(yearEl.textContent || '').trim() : '';
    var value = adminPercentInputToBps('admin-cma-infl-value-' + idx);
    if (year && value != null) payload[year] = value;
  }
  return Object.keys(payload).length ? JSON.stringify(payload, null, 2) : null;
}
function renderAdminSubAssetEditor(rawJson) {
  var container = document.getElementById('admin-cma-subasset-grid');
  if (!container) return;
  var parsed = adminNormalizeSubAssetPayload(rawJson);
  if (parsed === null) {
    container.innerHTML = '<div style="font-size:12px;color:var(--neg);padding:10px;border:1px solid var(--b1);border-radius:var(--r);background:var(--neg-lt)">Sub-Anlageklassen JSON ist nicht lesbar.</div>';
    return;
  }
  var order = [];
  ADMIN_CMA_SUBASSET_DEFAULTS.forEach(function(def){ order.push(def.name); });
  Object.keys(parsed).forEach(function(name){
    if (order.indexOf(name) === -1) order.push(name);
  });
  var cards = order.map(function(name){
    var defaults = ADMIN_CMA_SUBASSET_DEFAULTS.find(function(item){ return item.name === name; }) || {
      asset_class: (parsed[name] && parsed[name].asset_class) || 'Diverses',
      expected_return_bps: (parsed[name] && parsed[name].expected_return_bps) || 0,
      expected_volatility_bps: (parsed[name] && parsed[name].expected_volatility_bps) || 0
    };
    var item = parsed[name] || defaults;
    var assetClass = String(item.asset_class || defaults.asset_class || 'Diverses');
    var expectedReturn = item.expected_return_bps != null ? item.expected_return_bps : defaults.expected_return_bps;
    var expectedVol = item.expected_volatility_bps != null ? item.expected_volatility_bps : defaults.expected_volatility_bps;
    return '<div data-admin-subasset-row="' + escapeHtml(name) + '" data-asset-class="' + escapeHtml(assetClass) + '" style="border:1px solid var(--b1);border-radius:var(--r);padding:8px 10px;background:var(--surface)">'
      + '<div style="display:flex;justify-content:space-between;gap:8px;align-items:flex-start;margin-bottom:6px">'
      + '<div><div style="font-size:12px;font-weight:600;color:var(--n8)">' + escapeHtml(name) + '</div><div style="font-size:12px;color:var(--n4)">' + escapeHtml(assetClass) + '</div></div>'
      + '<span class="tag tn">' + escapeHtml(assetClass) + '</span>'
      + '</div>'
      + '<div style="display:grid;grid-template-columns:1fr 1fr;gap:8px">'
      + '<div><label style="font-size:10px;color:var(--n4);display:block;margin-bottom:2px">Rendite %</label><input class="fi" type="number" step="0.1" data-admin-subasset="' + escapeHtml(name) + '" data-admin-subasset-field="return" value="' + escapeHtml(adminBpsToPercentValue(expectedReturn)) + '" style="font-size:11px"></div>'
      + '<div><label style="font-size:10px;color:var(--n4);display:block;margin-bottom:2px">Volatilität %</label><input class="fi" type="number" step="0.1" data-admin-subasset="' + escapeHtml(name) + '" data-admin-subasset-field="volatility" value="' + escapeHtml(adminBpsToPercentValue(expectedVol)) + '" style="font-size:11px"></div>'
      + '</div>'
      + '</div>';
  }).join('');
  container.innerHTML = '<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:8px">' + cards + '</div>';
  renderAdminSubAssetPreview();
}
function adminCollectSubAssetJsonFromGrid() {
  var rows = document.querySelectorAll('[data-admin-subasset-row]');
  var payload = {};
  rows.forEach(function(row){
    var name = String(row.getAttribute('data-admin-subasset-row') || '').trim();
    if (!name) return;
    var assetClass = String(row.getAttribute('data-asset-class') || '').trim();
    var returnInput = row.querySelector('[data-admin-subasset-field="return"]');
    var volatilityInput = row.querySelector('[data-admin-subasset-field="volatility"]');
    var expectedReturn = returnInput ? Number(String(returnInput.value || '').replace(',', '.')) : NaN;
    var expectedVolatility = volatilityInput ? Number(String(volatilityInput.value || '').replace(',', '.')) : NaN;
    payload[name] = {
      asset_class: assetClass || 'Diverses',
      expected_return_bps: Number.isFinite(expectedReturn) ? Math.round(expectedReturn * 100) : 0,
      expected_volatility_bps: Number.isFinite(expectedVolatility) ? Math.round(expectedVolatility * 100) : 0
    };
  });
  return Object.keys(payload).length ? JSON.stringify(payload, null, 2) : null;
}
function renderAdminSubAssetPreview() {
  var preview = document.getElementById('admin-cma-subasset-preview');
  if (!preview) return;
  var parsed = adminNormalizeSubAssetPayload(getInputValue('admin-cma-subasset-json'));
  if (parsed === null) {
    preview.innerHTML = '<div style="font-size:12px;color:var(--neg)">Sub-Anlageklassen JSON noch nicht lesbar.</div>';
    return;
  }
  var entries = Object.keys(parsed || {});
  if (!entries.length) {
    preview.innerHTML = '<div style="font-size:12px;color:var(--n5)">Keine Sub-Anlageklassen hinterlegt. Die Engine fällt auf Asset-Klassenwerte zurück.</div>';
    return;
  }
  var html = entries.slice(0, 8).map(function(name){
    var item = parsed[name] || {};
    return '<div style="display:flex;justify-content:space-between;gap:8px;padding:5px 0;border-bottom:1px solid var(--b1)">'
      + '<span style="font-size:12px;color:var(--n7)">' + escapeHtml(name) + '</span>'
      + '<span style="font-size:12px;color:var(--n5)">' + escapeHtml(adminPercentLabelFromBps(item.expected_return_bps)) + ' / ' + escapeHtml(adminPercentLabelFromBps(item.expected_volatility_bps)) + ' Vol</span>'
      + '</div>';
  }).join('');
  if (entries.length > 8) {
    html += '<div style="font-size:12px;color:var(--n4);padding-top:6px">+' + escapeHtml(String(entries.length - 8)) + ' weitere Sub-Anlageklassen hinterlegt</div>';
  }
  preview.innerHTML = html;
}
function renderAdminCapitalMarketAssumptionsSummary(cma) {
  var box = document.getElementById('admin-cma-summary');
  if (!box) return;
  if (!cma) {
    box.innerHTML = '<div style="font-size:12px;color:var(--n5)">Noch keine Kapitalmarktannahmen geladen.</div>';
    return;
  }
  var parsedInflation = adminNormalizeInflationPath(cma.inflation_path_json || '');
  var parsedSubAsset = adminNormalizeSubAssetPayload(cma.sub_asset_class_assumptions_json || '');
  var parsedCorrelation = adminSafeJsonParse(cma.correlation_matrix_json || '', true);
  var inflationKeys = parsedInflation ? Object.keys(parsedInflation).sort() : [];
  var subAssetCount = parsedSubAsset ? Object.keys(parsedSubAsset).length : 0;
  var avgInflation = inflationKeys.length ? Math.round(inflationKeys.reduce(function(sum, year){ return sum + Number(parsedInflation[year] || 0); }, 0) / inflationKeys.length) : null;
  var cards = [
    { label: 'Set', value: String(cma.assumption_set_name || 'Standard'), detail: 'Version ' + String(cma.version || 'Vorschau') },
    { label: 'Gültigkeit', value: String(cma.valid_from || 'n/a'), detail: cma.valid_until ? ('bis ' + String(cma.valid_until)) : 'offen' },
    { label: 'Quelle', value: String(cma.source || 'Portfolio Management intern'), detail: cma.notes ? String(cma.notes) : 'Hausmeinung aktiv' },
    { label: 'Inflation', value: avgInflation != null ? adminPercentLabelFromBps(avgInflation) : 'keine Pfade', detail: inflationKeys.length ? (inflationKeys[0] + ' bis ' + inflationKeys[inflationKeys.length - 1]) : '5-Jahres-Planer leer' },
    { label: 'Sub-Anlageklassen', value: String(subAssetCount), detail: subAssetCount ? 'Feintuning hinterlegt' : 'Fallback auf Asset-Klassen' },
    { label: 'Korrelationen', value: Array.isArray(parsedCorrelation) && parsedCorrelation.length === 5 ? '5x5 Matrix' : 'Standard', detail: 'Cholesky-Basis für Monte Carlo' }
  ];
  var outlook = [
    { label: 'Aktien CH', value: adminPercentLabelFromBps(cma.equity_ch_return_bps), detail: adminPercentLabelFromBps(cma.equity_ch_vol_bps) + ' Vol' },
    { label: 'Aktien Global', value: adminPercentLabelFromBps(cma.equity_intl_return_bps), detail: adminPercentLabelFromBps(cma.equity_intl_vol_bps) + ' Vol' },
    { label: 'Obligationen CHF', value: adminPercentLabelFromBps(cma.bonds_chf_ig_return_bps), detail: adminPercentLabelFromBps(cma.bonds_chf_ig_vol_bps) + ' Vol' },
    { label: 'Immobilien CH', value: adminPercentLabelFromBps(cma.real_estate_ch_return_bps), detail: adminPercentLabelFromBps(cma.real_estate_ch_vol_bps) + ' Vol' },
    { label: 'Gold / Alt.', value: adminPercentLabelFromBps(cma.alternatives_gold_return_bps), detail: adminPercentLabelFromBps(cma.alternatives_gold_vol_bps) + ' Vol' },
    { label: 'Liquidität', value: adminPercentLabelFromBps(cma.liquidity_return_bps), detail: adminPercentLabelFromBps(cma.liquidity_vol_bps) + ' Vol' }
  ];
  var inflationChips = inflationKeys.length ? inflationKeys.slice(0, 5).map(function(year){
    return '<span style="display:inline-flex;gap:4px;align-items:center;padding:4px 7px;border-radius:999px;background:var(--surface);border:1px solid var(--b1);font-size:12px;color:var(--n6)"><strong style="color:var(--n8)">' + escapeHtml(year) + '</strong>' + escapeHtml(adminPercentLabelFromBps(parsedInflation[year])) + '</span>';
  }).join('') : '<span style="font-size:12px;color:var(--n5)">Noch kein Inflationspfad hinterlegt.</span>';
  box.innerHTML = '<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(135px,1fr));gap:8px">'
    + cards.map(function(card){
      return '<div style="border:1px solid var(--b1);border-radius:var(--r);padding:9px 10px;background:var(--surface)">'
        + '<div style="font-size:12px;letter-spacing:0.07em;text-transform:uppercase;color:var(--n4);margin-bottom:4px">' + escapeHtml(card.label) + '</div>'
        + '<div style="font-size:13px;font-weight:600;color:var(--n8);margin-bottom:2px">' + escapeHtml(card.value) + '</div>'
        + '<div style="font-size:12px;color:var(--n5);line-height:1.45">' + escapeHtml(card.detail) + '</div>'
        + '</div>';
    }).join('')
    + '</div>'
    + '<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(120px,1fr));gap:8px;margin-top:10px">'
    + outlook.map(function(item){
      return '<div style="border:1px solid var(--b1);border-radius:var(--r);padding:8px 9px;background:var(--bg)">'
        + '<div style="font-size:12px;color:var(--n4);text-transform:uppercase;letter-spacing:0.06em;margin-bottom:3px">' + escapeHtml(item.label) + '</div>'
        + '<div style="font-size:12px;font-weight:600;color:var(--n8)">' + escapeHtml(item.value) + '</div>'
        + '<div style="font-size:12px;color:var(--n5)">' + escapeHtml(item.detail) + '</div>'
        + '</div>';
    }).join('')
    + '</div>'
    + '<div style="margin-top:10px;padding-top:10px;border-top:1px solid var(--b1)">'
    + '<div style="font-size:12px;color:var(--n4);text-transform:uppercase;letter-spacing:0.07em;margin-bottom:6px">Inflationspfad</div>'
    + '<div style="display:flex;gap:6px;flex-wrap:wrap">' + inflationChips + '</div>'
    + '</div>';
}
function applyAdminCapitalMarketAssumptions(cma) {
  adminCurrentCapitalMarketAssumptions = cma || null;
  adminSystemState.cma = cma || null;
  renderAdminDashboard();
  setInputValue('admin-cma-name', cma.assumption_set_name || 'Standard');
  setInputValue('admin-cma-valid-from', String(cma.valid_from || '').slice(0, 10));
  setInputValue('admin-cma-valid-until', cma.valid_until ? String(cma.valid_until).slice(0, 10) : '');
  setInputValue('admin-cma-source', cma.source || 'Portfolio Management intern');
  setInputValue('admin-cma-notes', cma.notes || '');
  // Sprint 6+7: Engine-Modelle aus CMA wiederherstellen
  setInputValue('admin-cma-ns-beta0', adminBpsToPercentValue(cma.bonds_ns_beta0_bps));
  setInputValue('admin-cma-ns-beta1', adminBpsToPercentValue(cma.bonds_ns_beta1_bps));
  setInputValue('admin-cma-ns-beta2', adminBpsToPercentValue(cma.bonds_ns_beta2_bps));
  setInputValue('admin-cma-ns-lambda', adminScaledIntToFloatString(cma.bonds_ns_lambda_x100, 100));
  setInputValue('admin-cma-kgv-current', adminScaledIntToFloatString(cma.equity_kgv_current_x10, 10));
  setInputValue('admin-cma-kgv-fair', adminScaledIntToFloatString(cma.equity_kgv_fair_x10, 10));
  setInputValue('admin-cma-kgv-alpha', adminScaledIntToFloatString(cma.equity_kgv_alpha_x100, 100));
  // Sprint 8: Risikoprämien
  setInputValue('admin-cma-re-premium', adminBpsToPercentValue(cma.real_estate_risk_premium_bps));
  setInputValue('admin-cma-alt-premium', adminBpsToPercentValue(cma.alternatives_risk_premium_bps));
  setInputValue('admin-cma-bond-chf-return', adminBpsToPercentValue(cma.bonds_chf_ig_return_bps));
  setInputValue('admin-cma-bond-chf-vol', adminBpsToPercentValue(cma.bonds_chf_ig_vol_bps));
  setInputValue('admin-cma-bond-hedged-return', adminBpsToPercentValue(cma.bonds_fx_hedged_return_bps));
  setInputValue('admin-cma-bond-hedged-vol', adminBpsToPercentValue(cma.bonds_fx_hedged_vol_bps));
  setInputValue('admin-cma-bond-hy-return', adminBpsToPercentValue(cma.bonds_hy_return_bps));
  setInputValue('admin-cma-bond-hy-vol', adminBpsToPercentValue(cma.bonds_hy_vol_bps));
  setInputValue('admin-cma-equity-ch-return', adminBpsToPercentValue(cma.equity_ch_return_bps));
  setInputValue('admin-cma-equity-ch-vol', adminBpsToPercentValue(cma.equity_ch_vol_bps));
  setInputValue('admin-cma-equity-intl-return', adminBpsToPercentValue(cma.equity_intl_return_bps));
  setInputValue('admin-cma-equity-intl-vol', adminBpsToPercentValue(cma.equity_intl_vol_bps));
  setInputValue('admin-cma-equity-em-return', adminBpsToPercentValue(cma.equity_em_return_bps));
  setInputValue('admin-cma-equity-em-vol', adminBpsToPercentValue(cma.equity_em_vol_bps));
  setInputValue('admin-cma-real-estate-return', adminBpsToPercentValue(cma.real_estate_ch_return_bps));
  setInputValue('admin-cma-real-estate-vol', adminBpsToPercentValue(cma.real_estate_ch_vol_bps));
  setInputValue('admin-cma-gold-return', adminBpsToPercentValue(cma.alternatives_gold_return_bps));
  setInputValue('admin-cma-gold-vol', adminBpsToPercentValue(cma.alternatives_gold_vol_bps));
  setInputValue('admin-cma-liquidity-return', adminBpsToPercentValue(cma.liquidity_return_bps));
  setInputValue('admin-cma-liquidity-vol', adminBpsToPercentValue(cma.liquidity_vol_bps));
  setInputValue('admin-cma-inflation', cma.inflation_path_json || JSON.stringify(adminDefaultInflationPath(adminCmaBaseYear()), null, 2));
  setInputValue('admin-cma-correlation', cma.correlation_matrix_json || JSON.stringify(ADMIN_CMA_DEFAULT_CORRELATION_MATRIX, null, 2));
  setInputValue('admin-cma-subasset-json', cma.sub_asset_class_assumptions_json || JSON.stringify(adminDefaultSubAssetPayload(), null, 2));
  renderAdminInflationPlanner(getInputValue('admin-cma-inflation'));
  renderAdminSubAssetEditor(getInputValue('admin-cma-subasset-json'));
  adminRenderCorrelationPreview();
  renderAdminCorrelationGrid(getInputValue('admin-cma-correlation'));
  renderAdminCapitalMarketAssumptionsSummary(cma);
}
function ensureAdminCapitalMarketBindings() {
  var modal = document.getElementById('m-admin');
  if (!modal || modal.dataset.cmaBound === '1') return;
  modal.dataset.cmaBound = '1';
  [
    'admin-cma-name','admin-cma-valid-from','admin-cma-valid-until','admin-cma-source','admin-cma-notes',
    'admin-cma-bond-chf-return','admin-cma-bond-chf-vol','admin-cma-bond-hedged-return','admin-cma-bond-hedged-vol',
    'admin-cma-bond-hy-return','admin-cma-bond-hy-vol','admin-cma-equity-ch-return','admin-cma-equity-ch-vol',
    'admin-cma-equity-intl-return','admin-cma-equity-intl-vol','admin-cma-equity-em-return','admin-cma-equity-em-vol',
    'admin-cma-real-estate-return','admin-cma-real-estate-vol','admin-cma-gold-return','admin-cma-gold-vol',
    'admin-cma-liquidity-return','admin-cma-liquidity-vol',
    // Sprint 6+7: Engine-Modelle (Nelson-Siegel + KGV-Mean-Reversion)
    'admin-cma-ns-beta0','admin-cma-ns-beta1','admin-cma-ns-beta2','admin-cma-ns-lambda',
    'admin-cma-kgv-current','admin-cma-kgv-fair','admin-cma-kgv-alpha',
    // Sprint 8: Risikoprämien
    'admin-cma-re-premium','admin-cma-alt-premium'
  ].forEach(function(id){
    var el = document.getElementById(id);
    if (!el) return;
    var handler = function(){
      if (id === 'admin-cma-valid-from') {
        var seqJson = adminCollectInflationPathJsonFromPlanner();
        if (seqJson) {
          var parsed = adminNormalizeInflationPath(seqJson) || {};
          var orderedValues = Object.keys(parsed).sort().map(function(year){ return parsed[year]; });
          var remapped = {};
          var baseYear = adminCmaBaseYear();
          var fallback = adminDefaultInflationPath(baseYear);
          for (var i = 0; i < 5; i += 1) remapped[String(baseYear + i)] = orderedValues[i] != null ? orderedValues[i] : fallback[String(baseYear + i)];
          setInputValue('admin-cma-inflation', JSON.stringify(remapped, null, 2));
        }
        renderAdminInflationPlanner(getInputValue('admin-cma-inflation'));
      }
      previewAdminCapitalMarketAssumptions();
    };
    el.addEventListener(id === 'admin-cma-valid-from' ? 'change' : 'input', handler);
  });
  var inflGrid = document.getElementById('admin-cma-inflation-grid');
  if (inflGrid) inflGrid.addEventListener('input', function(){
    setInputValue('admin-cma-inflation', adminCollectInflationPathJsonFromPlanner() || '');
    previewAdminCapitalMarketAssumptions();
  });
  var inflRaw = document.getElementById('admin-cma-inflation');
  if (inflRaw) inflRaw.addEventListener('input', function(){
    var normalized = adminNormalizeInflationPath(getInputValue('admin-cma-inflation'));
    if (normalized !== null) renderAdminInflationPlanner(JSON.stringify(normalized));
    previewAdminCapitalMarketAssumptions();
  });
  var subGrid = document.getElementById('admin-cma-subasset-grid');
  if (subGrid) subGrid.addEventListener('input', function(){
    setInputValue('admin-cma-subasset-json', adminCollectSubAssetJsonFromGrid() || '');
    renderAdminSubAssetPreview();
    previewAdminCapitalMarketAssumptions();
  });
  var subRaw = document.getElementById('admin-cma-subasset-json');
  if (subRaw) subRaw.addEventListener('input', function(){
    var parsed = adminNormalizeSubAssetPayload(getInputValue('admin-cma-subasset-json'));
    if (parsed !== null) renderAdminSubAssetEditor(getInputValue('admin-cma-subasset-json'));
    previewAdminCapitalMarketAssumptions();
  });
  var corrRaw = document.getElementById('admin-cma-correlation');
  if (corrRaw) corrRaw.addEventListener('input', function(){
    renderAdminCorrelationGrid(getInputValue('admin-cma-correlation'));
    adminRenderCorrelationPreview();
    previewAdminCapitalMarketAssumptions();
  });
  var corrGrid = document.getElementById('admin-cma-correlation-grid');
  if (corrGrid) corrGrid.addEventListener('input', function(ev){
    adminCorrelationGridInput(ev.target);
    previewAdminCapitalMarketAssumptions();
  });
}
function loadAdminCapitalMarketAssumptionDefaults(silent) {
  var today = new Date().toISOString().slice(0, 10);
  setInputValue('admin-cma-name', ADMIN_CMA_DEFAULTS.assumption_set_name);
  setInputValue('admin-cma-valid-from', getInputValue('admin-cma-valid-from').trim() || today);
  setInputValue('admin-cma-valid-until', '');
  setInputValue('admin-cma-source', 'Portfolio Management intern');
  setInputValue('admin-cma-notes', 'Standardisierte Hausmeinung für Strategie- und Szenariorechnungen');
  setInputValue('admin-cma-bond-chf-return', adminBpsToPercentValue(ADMIN_CMA_DEFAULTS.bonds_chf_ig_return_bps));
  setInputValue('admin-cma-bond-chf-vol', adminBpsToPercentValue(ADMIN_CMA_DEFAULTS.bonds_chf_ig_vol_bps));
  setInputValue('admin-cma-bond-hedged-return', adminBpsToPercentValue(ADMIN_CMA_DEFAULTS.bonds_fx_hedged_return_bps));
  setInputValue('admin-cma-bond-hedged-vol', adminBpsToPercentValue(ADMIN_CMA_DEFAULTS.bonds_fx_hedged_vol_bps));
  setInputValue('admin-cma-bond-hy-return', adminBpsToPercentValue(ADMIN_CMA_DEFAULTS.bonds_hy_return_bps));
  setInputValue('admin-cma-bond-hy-vol', adminBpsToPercentValue(ADMIN_CMA_DEFAULTS.bonds_hy_vol_bps));
  setInputValue('admin-cma-equity-ch-return', adminBpsToPercentValue(ADMIN_CMA_DEFAULTS.equity_ch_return_bps));
  setInputValue('admin-cma-equity-ch-vol', adminBpsToPercentValue(ADMIN_CMA_DEFAULTS.equity_ch_vol_bps));
  setInputValue('admin-cma-equity-intl-return', adminBpsToPercentValue(ADMIN_CMA_DEFAULTS.equity_intl_return_bps));
  setInputValue('admin-cma-equity-intl-vol', adminBpsToPercentValue(ADMIN_CMA_DEFAULTS.equity_intl_vol_bps));
  setInputValue('admin-cma-equity-em-return', adminBpsToPercentValue(ADMIN_CMA_DEFAULTS.equity_em_return_bps));
  setInputValue('admin-cma-equity-em-vol', adminBpsToPercentValue(ADMIN_CMA_DEFAULTS.equity_em_vol_bps));
  setInputValue('admin-cma-real-estate-return', adminBpsToPercentValue(ADMIN_CMA_DEFAULTS.real_estate_ch_return_bps));
  setInputValue('admin-cma-real-estate-vol', adminBpsToPercentValue(ADMIN_CMA_DEFAULTS.real_estate_ch_vol_bps));
  setInputValue('admin-cma-gold-return', adminBpsToPercentValue(ADMIN_CMA_DEFAULTS.alternatives_gold_return_bps));
  setInputValue('admin-cma-gold-vol', adminBpsToPercentValue(ADMIN_CMA_DEFAULTS.alternatives_gold_vol_bps));
  setInputValue('admin-cma-liquidity-return', adminBpsToPercentValue(ADMIN_CMA_DEFAULTS.liquidity_return_bps));
  setInputValue('admin-cma-liquidity-vol', adminBpsToPercentValue(ADMIN_CMA_DEFAULTS.liquidity_vol_bps));
  setInputValue('admin-cma-correlation', JSON.stringify(ADMIN_CMA_DEFAULT_CORRELATION_MATRIX, null, 2));
  setInputValue('admin-cma-inflation', JSON.stringify(adminDefaultInflationPath(adminCmaBaseYear()), null, 2));
  setInputValue('admin-cma-subasset-json', JSON.stringify(adminDefaultSubAssetPayload(), null, 2));
  renderAdminInflationPlanner(getInputValue('admin-cma-inflation'));
  renderAdminSubAssetEditor(getInputValue('admin-cma-subasset-json'));
  adminRenderCorrelationPreview();
  renderAdminCorrelationGrid(getInputValue('admin-cma-correlation'));
  previewAdminCapitalMarketAssumptions();
  if (!silent) showAdminResult('OK: Standard-Template für Kapitalmarktannahmen geladen', false);
}
function previewAdminCapitalMarketAssumptions() {
  try {
    setAdminCmaError('');
    var preview = collectAdminCapitalMarketAssumptionsPayload();
    renderAdminCapitalMarketAssumptionsSummary({
      version: adminCurrentCapitalMarketAssumptions ? adminCurrentCapitalMarketAssumptions.version : 'Vorschau',
      assumption_set_name: preview.assumption_set_name,
      valid_from: preview.valid_from,
      valid_until: preview.valid_until,
      source: preview.source,
      notes: preview.notes,
      bonds_chf_ig_return_bps: preview.bonds_chf_ig_return_bps,
      bonds_chf_ig_vol_bps: preview.bonds_chf_ig_vol_bps,
      bonds_fx_hedged_return_bps: preview.bonds_fx_hedged_return_bps,
      bonds_fx_hedged_vol_bps: preview.bonds_fx_hedged_vol_bps,
      bonds_hy_return_bps: preview.bonds_hy_return_bps,
      bonds_hy_vol_bps: preview.bonds_hy_vol_bps,
      equity_ch_return_bps: preview.equity_ch_return_bps,
      equity_ch_vol_bps: preview.equity_ch_vol_bps,
      equity_intl_return_bps: preview.equity_intl_return_bps,
      equity_intl_vol_bps: preview.equity_intl_vol_bps,
      equity_em_return_bps: preview.equity_em_return_bps,
      equity_em_vol_bps: preview.equity_em_vol_bps,
      real_estate_ch_return_bps: preview.real_estate_ch_return_bps,
      real_estate_ch_vol_bps: preview.real_estate_ch_vol_bps,
      alternatives_gold_return_bps: preview.alternatives_gold_return_bps,
      alternatives_gold_vol_bps: preview.alternatives_gold_vol_bps,
      liquidity_return_bps: preview.liquidity_return_bps,
      liquidity_vol_bps: preview.liquidity_vol_bps,
      inflation_path_json: preview.inflation_path_json,
      correlation_matrix_json: preview.correlation_matrix_json,
      sub_asset_class_assumptions_json: preview.sub_asset_class_assumptions_json
    });
  } catch (e) {
    setAdminCmaError(String((e && e.message) || e || 'Unbekannter Fehler'));
  }
}
async function loadAdminCapitalMarketAssumptions(showLog) {
  var btn = document.getElementById('btn-admin-cma-refresh');
  setAdminCmaError('');
  if (btn) { btn.disabled = true; btn.textContent = 'Lädt …'; }
  try {
    var payload = await API.get('/capital-market-assumptions/current');
    applyAdminCapitalMarketAssumptions(payload);
    previewAdminCapitalMarketAssumptions();
    if (showLog) showAdminResult('OK: Kapitalmarktannahmen geladen', false);
    return payload;
  } catch (e) {
    var msg = parseApiError(e, 'Kapitalmarktannahmen konnten nicht geladen werden.');
    setAdminCmaError(msg);
    renderAdminCapitalMarketAssumptionsSummary(null);
    if (showLog) showAdminResult('Warnung: ' + msg, true);
    throw e;
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Laden'; }
  }
}
function collectAdminCapitalMarketAssumptionsPayload() {
  var inflationJson = adminCollectInflationPathJsonFromPlanner();
  if (inflationJson) setInputValue('admin-cma-inflation', inflationJson);
  var subAssetJson = adminCollectSubAssetJsonFromGrid();
  if (subAssetJson) setInputValue('admin-cma-subasset-json', subAssetJson);
  var normalizedInflation = adminNormalizeInflationPath(getInputValue('admin-cma-inflation').trim());
  if (normalizedInflation === null) throw new Error('Inflationspfad muss ein JSON-Objekt im Format {"2026": 50} sein.');
  var normalizedSubAssets = adminNormalizeSubAssetPayload(getInputValue('admin-cma-subasset-json').trim());
  if (normalizedSubAssets === null) throw new Error('Sub-Anlageklassen müssen als JSON-Objekt gepflegt werden.');
  var validFrom = getInputValue('admin-cma-valid-from').trim() || new Date().toISOString().slice(0, 10);
  var validUntil = getInputValue('admin-cma-valid-until').trim() || null;
  if (validUntil && validUntil < validFrom) throw new Error('Gültig bis darf nicht vor Gültig ab liegen.');
  return {
    assumption_set_name: getInputValue('admin-cma-name').trim() || 'Standard',
    valid_from: validFrom,
    valid_until: validUntil,
    bonds_chf_ig_return_bps: adminPercentInputToBps('admin-cma-bond-chf-return'),
    bonds_chf_ig_vol_bps: adminPercentInputToBps('admin-cma-bond-chf-vol'),
    bonds_fx_hedged_return_bps: adminPercentInputToBps('admin-cma-bond-hedged-return'),
    bonds_fx_hedged_vol_bps: adminPercentInputToBps('admin-cma-bond-hedged-vol'),
    bonds_hy_return_bps: adminPercentInputToBps('admin-cma-bond-hy-return'),
    bonds_hy_vol_bps: adminPercentInputToBps('admin-cma-bond-hy-vol'),
    equity_ch_return_bps: adminPercentInputToBps('admin-cma-equity-ch-return'),
    equity_ch_vol_bps: adminPercentInputToBps('admin-cma-equity-ch-vol'),
    equity_intl_return_bps: adminPercentInputToBps('admin-cma-equity-intl-return'),
    equity_intl_vol_bps: adminPercentInputToBps('admin-cma-equity-intl-vol'),
    equity_em_return_bps: adminPercentInputToBps('admin-cma-equity-em-return'),
    equity_em_vol_bps: adminPercentInputToBps('admin-cma-equity-em-vol'),
    real_estate_ch_return_bps: adminPercentInputToBps('admin-cma-real-estate-return'),
    real_estate_ch_vol_bps: adminPercentInputToBps('admin-cma-real-estate-vol'),
    alternatives_gold_return_bps: adminPercentInputToBps('admin-cma-gold-return'),
    alternatives_gold_vol_bps: adminPercentInputToBps('admin-cma-gold-vol'),
    liquidity_return_bps: adminPercentInputToBps('admin-cma-liquidity-return'),
    liquidity_vol_bps: adminPercentInputToBps('admin-cma-liquidity-vol'),
    inflation_path_json: Object.keys(normalizedInflation || {}).length ? JSON.stringify(normalizedInflation, null, 2) : null,
    correlation_matrix_json: adminCorrelationMatrixPayload(),
    sub_asset_class_assumptions_json: Object.keys(normalizedSubAssets || {}).length ? JSON.stringify(normalizedSubAssets, null, 2) : null,
    // Sprint 6+7: Engine-Modelle (Nelson-Siegel + KGV-Mean-Reversion)
    // NS: % → bps, lambda → x100
    bonds_ns_beta0_bps: adminPercentInputToBps('admin-cma-ns-beta0'),
    bonds_ns_beta1_bps: adminPercentInputToBps('admin-cma-ns-beta1'),
    bonds_ns_beta2_bps: adminPercentInputToBps('admin-cma-ns-beta2'),
    bonds_ns_lambda_x100: adminFloatInputTimes('admin-cma-ns-lambda', 100),
    // KGV: KGV → x10, alpha → x100
    equity_kgv_current_x10: adminFloatInputTimes('admin-cma-kgv-current', 10),
    equity_kgv_fair_x10: adminFloatInputTimes('admin-cma-kgv-fair', 10),
    equity_kgv_alpha_x100: adminFloatInputTimes('admin-cma-kgv-alpha', 100),
    // Sprint 8: Risikopraemien % → bps
    real_estate_risk_premium_bps: adminPercentInputToBps('admin-cma-re-premium'),
    alternatives_risk_premium_bps: adminPercentInputToBps('admin-cma-alt-premium'),
    source: getInputValue('admin-cma-source').trim() || 'Portfolio Management intern',
    notes: getInputValue('admin-cma-notes').trim() || null
  };
}

// CCX-P3-FX (N-909-11): Wechselkurs-Editor ausgelagert (Monolith-Budget).

// Sprint 6+7 Helper: Float-Input → skaliertes Integer oder null
function adminFloatInputTimes(elementId, multiplier){
  var el = document.getElementById(elementId);
  if (!el) return null;
  var raw = (el.value || '').trim();
  if (raw === '') return null;
  var num = parseFloat(raw);
  if (!isFinite(num)) return null;
  return Math.round(num * multiplier);
}
function adminScaledIntToFloatString(value, divisor){
  if (value === null || value === undefined) return '';
  return String(Number(value) / divisor);
}
async function saveAdminCapitalMarketAssumptions() {
  var btn = document.getElementById('btn-admin-cma-save');
  setAdminCmaError('');
  if (btn) { btn.disabled = true; btn.textContent = 'Speichert...'; }
  try {
    var payload = collectAdminCapitalMarketAssumptionsPayload();
    if (!(await adminConfirmRisk(
      'Kapitalmarktannahmen speichern?',
      'Diese Version beeinflusst künftige Strategien, Simulationen, erwartete Renditen und Risikoauswertungen. Bitte nur speichern, wenn Quelle und Notiz sauber gepflegt sind.'
    ))) return;
    var saved = await API.put('/capital-market-assumptions', payload);
    applyAdminCapitalMarketAssumptions(saved);
    previewAdminCapitalMarketAssumptions();
    markStrategyDirty('Kapitalmarktannahmen geändert: Strategie bitte neu berechnen.');
    showAdminResult('OK: Kapitalmarktannahmen gespeichert\nSet: ' + String(saved.assumption_set_name || 'Standard') + '\nVersion: ' + String(saved.version || 0), false);
  } catch (e) {
    var msg = parseApiError(e, 'Kapitalmarktannahmen konnten nicht gespeichert werden.');
    setAdminCmaError(msg);
    showAdminResult('Warnung: ' + msg, true);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Speichern'; }
  }
}

async function adminRunOpenfigiAutoApply(dryRun) {
  var btnId = dryRun ? 'btn-admin-openfigi-preview' : 'btn-admin-openfigi-apply';
  var btn = document.getElementById(btnId);
  var flags = readAdminMappingFlags();
  if (!dryRun && !(await adminConfirmRisk(
    'OpenFIGI-Mapping anwenden?',
    'Diese Aktion verändert Produkt-Stammdaten und kann künftige Preisabrufe, Bewertungen und Drift-Anzeigen beeinflussen. Dry Run vorher prüfen.'
  ))) return;
  if (btn) { btn.disabled = true; btn.textContent = dryRun ? 'Prüft …' : 'Mapping …'; }
  try {
    var payload = await API.post('/products/openfigi/auto-apply', {
      limit: flags.limit,
      overwrite_symbol: flags.overwrite_symbol,
      dry_run: !!dryRun
    });
    showAdminResult(formatAdminProductBatch(dryRun ? 'OpenFIGI Dry Run' : 'OpenFIGI Apply', payload), false);
    await adminRefreshMarketStatus(false);
  } catch(e) {
    showAdminResult('Warnung: ' + parseApiError(e, 'OpenFIGI-Workflow fehlgeschlagen.'), true);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = dryRun ? 'OpenFIGI Dry Run' : 'OpenFIGI anwenden'; }
  }
}

async function adminRunEodhdAutoApply(dryRun) {
  var btnId = dryRun ? 'btn-admin-eodhd-preview' : 'btn-admin-eodhd-apply';
  var btn = document.getElementById(btnId);
  var flags = readAdminMappingFlags();
  if (!dryRun && !(await adminConfirmRisk(
    'EODHD-Referenzdaten anwenden?',
    'Diese Aktion kann Symbol, Produktname oder Währung aktualisieren. Bei aktivierten Überschreibungen bitte besonders auf betroffene Produkte achten.'
  ))) return;
  if (btn) { btn.disabled = true; btn.textContent = dryRun ? 'Prüft …' : 'Synchronisiert …'; }
  try {
    var payload = await API.post('/products/eodhd/auto-apply', {
      limit: flags.limit,
      overwrite_symbol: flags.overwrite_symbol,
      overwrite_name: flags.overwrite_name,
      overwrite_currency: flags.overwrite_currency,
      dry_run: !!dryRun
    });
    showAdminResult(formatAdminProductBatch(dryRun ? 'EODHD Dry Run' : 'EODHD Apply', payload), false);
    await adminRefreshMarketStatus(false);
  } catch(e) {
    showAdminResult('Warnung: ' + parseApiError(e, 'EODHD-Workflow fehlgeschlagen.'), true);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = dryRun ? 'EODHD Dry Run' : 'EODHD anwenden'; }
  }
}

// Redesign 2026-06-10: Override gezielt entfernen (mode+symbol auf null) —
// Produkt faellt auf automatisches Mapping zurueck. Setzt um, was die Risk-Note
// fordert ("nach Korrektur wieder entfernen").
async function adminClearProductOverride() {
  var productRef = getInputValue('admin-override-product').trim();
  setAdminOverrideError('');
  if (!productRef) {
    setAdminOverrideError('Produkt-ID oder Name ist Pflicht.');
    return;
  }
  if (!(await adminConfirmRisk(
    'Override entfernen?',
    'Das Produkt fällt auf automatisches Mapping (OpenFIGI/EODHD) zurück. Beim nächsten Preisabruf wird das Symbol neu aufgelöst.'
  ))) return;
  var btn = document.getElementById('btn-admin-override-clear');
  if (btn) { btn.disabled = true; btn.textContent = 'Entfernt...'; }
  try {
    var products = await API.get('/products');
    var match = findAdminProductByReference(products, productRef);
    if (!match) {
      setAdminOverrideError('Produkt nicht gefunden: ' + productRef);
      renderAdminOverrideBadge(null);
      return;
    }
    var payload = await API.put('/products/' + match.id + '/market-override', {
      lookup_mode_override: null,
      lookup_symbol_override: null
    });
    setInputValue('admin-override-product', '');
    setInputValue('admin-override-mode', '');
    setInputValue('admin-override-symbol', '');
    renderAdminOverrideBadge(payload);
    showAdminResult('Override entfernt: ' + match.product_name + ' fällt auf automatisches Mapping zurück.', false);
  } catch (e) {
    setAdminOverrideError('Fehler: ' + (e && (e.detail || e.message) || '?'));
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Entfernen'; }
  }
}

async function adminSetProductOverride() {
  var btn = document.getElementById('btn-admin-override-save');
  var productRef = getInputValue('admin-override-product').trim();
  var mode = getInputValue('admin-override-mode') || '';
  var symbol = getInputValue('admin-override-symbol').trim();
  setAdminOverrideError('');
  if (!productRef) {
    setAdminOverrideError('Produkt-ID oder Name ist Pflicht.');
    return;
  }
  if (!(await adminConfirmRisk(
    'Produkt-Override speichern?',
    'Overrides haben Vorrang vor automatischem Mapping und beeinflussen alle künftigen Preisabrufe für dieses Produkt. Bitte Symbol und Modus vorher prüfen.'
  ))) return;
  if (btn) {
    btn.disabled = true;
    btn.textContent = 'Speichert...';
  }
  try {
    var products = await API.get('/products');
    var match = findAdminProductByReference(products, productRef);
    if (!match) {
      setAdminOverrideError('Produkt nicht gefunden: ' + productRef);
      renderAdminOverrideBadge(null);
      return;
    }
    var payload = await API.put('/products/' + match.id + '/market-override', {
      lookup_mode_override: mode || null,
      lookup_symbol_override: symbol || null
    });
    setInputValue('admin-override-mode', payload.lookup_mode_override || '');
    setInputValue('admin-override-symbol', payload.lookup_symbol_override || '');
    renderAdminOverrideBadge(payload);
    showAdminResult(
      'Override gesetzt: ' + match.product_name + '\n'
      + 'Modus: ' + (payload.lookup_mode_override || '- Standard') + '\n'
      + 'Symbol: ' + (payload.lookup_symbol_override || '- Standard') + '\n'
      + 'Effektiv: ' + JSON.stringify(payload.resolved_market_profile, null, 2),
      false
    );
    await adminRefreshMarketStatus(false);
  } catch (e) {
    var msg = parseApiError(e, 'Override fehlgeschlagen.');
    setAdminOverrideError('x ' + msg);
    showAdminResult('x ' + msg, true);
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = 'Speichern';
    }
  }
}

async function adminRefreshPricesNow() {
  var btn = document.getElementById('btn-admin-price-refresh');
  if (btn) { btn.disabled = true; btn.textContent = 'Aktualisiert...'; }
  try {
    var payload = await API.post('/admin/prices/refresh', {});
    showAdminResult(formatAdminPriceRefresh(payload), false);
    await adminRefreshMarketStatus(false);
  } catch(e) {
    showAdminResult('Warnung: ' + parseApiError(e, 'Preisrefresh fehlgeschlagen.'), true);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Preise aktualisieren'; }
  }
}

function adminShowSection(secId) {
  document.querySelectorAll('.admin-sec-panel').forEach(function(p) {
    p.style.display = 'none';
  });
  document.querySelectorAll('.admin-sec-btn').forEach(function(b) {
    b.classList.remove('admin-active');
    b.removeAttribute('aria-current');
  });
  var panel = document.getElementById(secId);
  if (panel) panel.style.display = 'grid';
  var key = secId.replace('sec-', '');
  var btn = document.getElementById('asec-' + key);
  if (btn) {
    btn.classList.add('admin-active');
    btn.setAttribute('aria-current', 'page');
  }
  // Sprint U-P7: Auto-Load der Policies wenn sec-policy aktiviert
  if (secId === 'sec-policy' && typeof adminLoadPolicies === 'function') {
    adminLoadPolicies(false);
  }
  if (secId === 'sec-shadow-comparison-aggregate' && typeof loadShadowAggregate === 'function') {
    loadShadowAggregate(false);
  }
  // 2026-07-29 (Laender-Skalierung): Fonds-Universum-Liste + Produkt-Dropdown
  // beim Betreten der Sektion laden (frisch, kein Cache -- Liste ist klein).
  if (secId === 'sec-product-universe' && typeof loadAdminProductUniverseEntries === 'function') {
    loadAdminProductUniverseEntries();
    if (typeof adminSearchFunds === 'function') adminSearchFunds();
  }
  // WP5 (2026-07-31, Laender-Skalierung Admin-UI): Jurisdiktionen + Home-
  // Bias-Defaults frisch laden; die CMA-Jurisdiktions-Dropdown wird mit-
  // befuellt, sobald die Profile bereits einmal geladen wurden (sonst holt
  // sie sich die Liste beim ersten Betreten von sec-jurisdictions selbst).
  if (secId === 'sec-jurisdictions' && typeof loadAdminJurisdictions === 'function') {
    loadAdminJurisdictions();
  }
  if (secId === 'sec-home-bias-defaults') {
    if (typeof loadAdminJurisdictions === 'function' && !adminJurisdictionState.profiles.length) loadAdminJurisdictions();
    if (typeof loadAdminHomeBiasDefaults === 'function') loadAdminHomeBiasDefaults();
  }
  if (secId === 'sec-cma' && typeof loadAdminJurisdictions === 'function' && !adminJurisdictionState.profiles.length) {
    loadAdminJurisdictions();
  }
}
function adminSwitchTab(tabId) { adminShowSection(tabId.replace('tab-', 'sec-')); }

// ====================================================================
// 2026-07-29 (Laender-Skalierung, Fonds-Kuratierung): Fonds-Universum-
// Admin-Panel (/product-universe). Kuratierte Positivliste pro
// Tenant+Jurisdiktion mit optionalem TER-Override -- siehe
// services/portfolio_engine.py::_filter_products_by_universe +
// services/cost_disclosure.py::build_cost_disclosure.
// ====================================================================
var adminProductUniverseState = { entries: [], products: [] };

// 2026-08-05 (User-Direktive, Fondsuniversum): Suche + eigene Fonds
// erfassen. Nutzt dieselbe adminProductUniverseState.products-Cache wie das
// bestehende Fonds-Universum-Panel, damit ein frisch erfasster Fonds sofort
// im "Produkt"-Dropdown der Positivliste (pu-new-product) verfuegbar ist.
function adminToggleFundCreateForm(){
  var form = document.getElementById('pf-create-form');
  if (!form) return;
  var willShow = form.style.display === 'none';
  form.style.display = willShow ? 'block' : 'none';
  // Der "+ Neuen Fonds erfassen"-Umschalter oeffnet/schliesst IMMER im
  // Neuanlage-Modus (adminEditFund() setzt display='block' direkt, ohne
  // diese Funktion) -- Reset stellt sicher, dass weder ein vorheriger
  // Abbruch mitten im Bearbeiten-Modus noch ein erneutes Oeffnen stale
  // adminFundEditingId/Titel/Button-Beschriftung hinterlaesst.
  adminResetFundForm();
  if (willShow) {
    var nameInput = document.getElementById('pf-name');
    if (nameInput) nameInput.focus();
  }
}
// FUND-EDIT-DELETE-UI-MISSING-001 (Kontrollrunde 2026-09-27): PUT /products/{id}
// existiert im Backend seit U-P10 (schemas/review.py::ProductUpdate, inkl.
// is_active-Deaktivierung), aber die Suchergebnis-Tabelle war rein lesend --
// ein Berater konnte einen Tippfehler in einem erfassten Fonds (falsche ISIN,
// falscher TER) nur ueber einen rohen API-Call oder erneuten CSV-Upload
// korrigieren. adminFundSearchState cached die zuletzt geladenen Fonds, damit
// "Bearbeiten" das Formular ohne einen zusaetzlichen GET befuellen kann.
var adminFundSearchState = { products: [], drafts: {}, soleApprover: false };
var adminFundEditingId = null;
var adminFundApprovalProductId = null;

function adminRenderFundSearchTable(products){
  var tbody = document.getElementById('pf-search-tbody');
  if (!tbody) return;
  if (!products.length) {
    tbody.innerHTML = '<tr><td colspan="6" style="color:var(--n4)">Keine Fonds gefunden.</td></tr>';
    return;
  }
  var html = '';
  products.forEach(function(p){
    var idBits = [p.isin, p.symbol].filter(Boolean).join(' / ') || '—';
    var isListed = !!(p.isin || p.symbol);
    var origin = p.tenant_id
      ? '<span class="tag ta" title="Nur für Ihre Verwaltung sichtbar">Eigener Fonds</span>'
      : '<span class="tag tn">Global</span>';
    // ESG-SEED-PROVENANCE-001: Provenienz der ESG-Angaben sichtbar machen
    // (Seed-Werte ohne Quelle/Stichtag gelten als unbelegt).
    if (p.esg_data_status === 'seed_unverified') {
      origin += ' <span class="tag ta" title="ESG-Angaben (' + escapeHtml((p.esg_data_seed_fields || []).join(', ')) + ') sind Ausgangswerte des Standardkatalogs ohne Quelle/Stichtag. Kundendokumente bestätigen darauf kein ESG-Kriterium.">ESG-Daten unbelegt</span>';
    } else if (p.esg_data_status === 'maintained_no_source') {
      origin += ' <span class="tag tn" title="ESG-Angaben gepflegt; Quelle/Stichtag werden im Katalog nicht erfasst.">ESG ohne Quellenangabe</span>';
    }
    // ELIG-GOVERNANCE-001 (2026-10-22): Eignungsregel noch nicht freigegeben
    // -> Fonds ist fuer Empfehlungen gesperrt, bis jemand freigibt.
    if (typeof adminFundMasterDataBadges === 'function') origin += adminFundMasterDataBadges(p); var draft = adminFundSearchState.drafts[String(p.id || '')];
    if (draft) {
      origin += ' <span class="tag ta" title="Die Eignungsregel dieses Fonds ist noch nicht freigegeben. Bis zur Freigabe wird der Fonds in Empfehlungen nicht verwendet.">Entwurf – Freigabe ausstehend</span>';
    }
    var isActive = p.is_active === undefined || p.is_active === null || !!Number(p.is_active);
    var pid = escapeHtml(String(p.id || ''));
    html += '<tr' + (isActive ? '' : ' style="opacity:.55"') + '>'
      + '<td>' + escapeHtml(p.product_name || '') + (isListed ? '' : ' <span style="font-size:12px;color:var(--n4)">(nicht kotiert)</span>') + (isActive ? '' : ' <span style="font-size:12px;color:var(--neg)">(deaktiviert)</span>') + '</td>'
      + '<td>' + escapeHtml(p.provider || '—') + '</td>'
      + '<td>' + escapeHtml(p.asset_class || '—') + '</td>'
      + '<td style="font-size:12px;color:var(--n5)">' + escapeHtml(idBits) + '</td>'
      + '<td>' + origin + '</td>'
      + '<td style="white-space:nowrap">'
      + '<button class="btn" style="font-size:12px;padding:3px 8px" onclick="adminEditFund(\'' + pid + '\')">Bearbeiten</button> '
      + (draft ? '<button class="btn" style="font-size:12px;padding:3px 8px" onclick="adminOpenFundApproval(\'' + pid + '\')">Freigeben</button> ' : '')
      + '<button class="btn" style="font-size:12px;padding:3px 8px;background:var(--bg2);color:var(--n6)" onclick="adminToggleFundActive(\'' + pid + '\',' + (isActive ? 'true' : 'false') + ')">' + (isActive ? 'Deaktivieren' : 'Aktivieren') + '</button>'
      + '</td>'
      + '</tr>';
  });
  tbody.innerHTML = html;
}
async function adminSearchFunds(){
  var errBox = document.getElementById('pf-error');
  var tbody = document.getElementById('pf-search-tbody');
  if (errBox) { errBox.style.display = 'none'; errBox.textContent = ''; }
  if (tbody) tbody.innerHTML = '<tr><td colspan="6">Suche läuft...</td></tr>';
  var query = (document.getElementById('pf-search-input')||{}).value || '';
  try {
    var path = '/products' + (query.trim() ? ('?q=' + encodeURIComponent(query.trim())) : '');
    var products = await API.get(path);
    products = Array.isArray(products) ? products : [];
    adminFundSearchState.products = products;
    await adminLoadFundDrafts();
    adminRenderFundSearchTable(products);
  } catch(e) {
    if (tbody) tbody.innerHTML = '<tr><td colspan="6">Fehler</td></tr>';
    if (errBox) { errBox.style.display = 'block'; errBox.textContent = parseApiError(e, 'Suche fehlgeschlagen.'); }
  }
}
function adminFillFundForm(p){
  function setVal(id, value){ var el = document.getElementById(id); if (el) el.value = value || ''; }
  setVal('pf-name', p.product_name);
  setVal('pf-provider', p.provider);
  setVal('pf-product-type', p.product_type || 'Fonds');
  setVal('pf-asset-class', p.asset_class || 'Aktien');
  setVal('pf-sub-asset-class', p.sub_asset_class);
  setVal('pf-currency', p.currency || 'CHF');
  setVal('pf-ter', p.ter_bps != null ? String(p.ter_bps) : '');
  setVal('pf-isin', p.isin);
  setVal('pf-symbol', p.symbol);
  // ESG-PREMIUM-CRITERIA-001: Daten der ESG-Policy-Kriterien + Themen-Tags.
  setVal('pf-sfdr', p.sfdr_class);
  setVal('pf-esg-rating', p.esg_rating ? String(p.esg_rating).toUpperCase() : '');
  setVal('pf-esg-score', p.esg_score_x10 != null ? String(p.esg_score_x10 / 10) : '');
  setVal('pf-climate-benchmark', p.climate_benchmark);
  var tags = Array.isArray(p.theme_tags) ? p.theme_tags : [];
  document.querySelectorAll('.pf-theme-tag').forEach(function(box){ box.checked = tags.indexOf(box.value) >= 0; }); if (typeof adminFillFundMasterData === 'function') adminFillFundMasterData(p); // P1 Stammdaten
}
function adminEditFund(productId){
  var product = adminFundSearchState.products.find(function(p){ return String(p.id) === String(productId); });
  if (!product) return;
  adminFundEditingId = productId;
  adminFillFundForm(product);
  var titleEl = document.getElementById('pf-form-title');
  if (titleEl) titleEl.textContent = 'Fonds bearbeiten: ' + (product.product_name || '');
  var btn = document.getElementById('btn-pf-create');
  if (btn) btn.textContent = 'Änderungen speichern';
  var suitWrap = document.getElementById('pf-suit-wrap'); if (suitWrap) suitWrap.style.display = 'none';
  var form = document.getElementById('pf-create-form');
  if (form) form.style.display = 'block';
  var nameInput = document.getElementById('pf-name');
  if (nameInput) nameInput.focus();
}
async function adminLoadFundDrafts(){
  adminFundSearchState.drafts = {};
  adminFundSearchState.soleApprover = false;
  try {
    var res = await API.get('/products/eligibility-drafts');
    (res && Array.isArray(res.drafts) ? res.drafts : []).forEach(function(d){
      adminFundSearchState.drafts[String(d.product_id)] = d;
    });
    adminFundSearchState.soleApprover = !!(res && res.current_user_is_sole_approver);
  } catch(e) {
    // Ohne Entwurfsliste keine Badges/Buttons; das Backend bleibt fail-closed.
  }
}
function adminOpenFundApproval(productId){
  var draft = adminFundSearchState.drafts[String(productId)];
  if (!draft) return;
  var product = adminFundSearchState.products.find(function(p){ return String(p.id) === String(productId); }) || {};
  adminFundApprovalProductId = String(productId);
  var nameEl = document.getElementById('m-fund-approve-name');
  if (nameEl) nameEl.textContent = product.product_name || '';
  var infoEl = document.getElementById('m-fund-approve-info');
  var attestWrap = document.getElementById('m-fund-approve-attest-wrap');
  var attestBox = document.getElementById('m-fund-approve-attest');
  var reasonEl = document.getElementById('m-fund-approve-reason');
  var errEl = document.getElementById('m-fund-approve-error');
  var submit = document.getElementById('m-fund-approve-submit');
  if (attestBox) attestBox.checked = false;
  if (reasonEl) reasonEl.value = '';
  if (errEl) { errEl.style.display = 'none'; errEl.textContent = ''; }
  var selfAuthored = !!draft.authored_by_current_user;
  var single = selfAuthored && adminFundSearchState.soleApprover;
  if (attestWrap) attestWrap.style.display = single ? 'block' : 'none';
  if (submit) submit.disabled = selfAuthored && !single;
  if (infoEl) {
    infoEl.textContent = !selfAuthored
      ? 'Vier-Augen-Freigabe: Sie geben die von einer anderen Person erfasste Eignungsregel frei. Danach kann der Fonds in Empfehlungen verwendet werden.'
      : (single
        ? 'Sie haben diese Regel selbst erfasst und sind die einzige freigabeberechtigte Person. Eine Einzelfreigabe ist nur mit ausdrücklicher Bestätigung und Begründung möglich; sie wird als Einzelfreigabe gekennzeichnet und protokolliert.'
        : 'Sie haben diese Regel selbst erfasst. Es gibt weitere freigabeberechtigte Personen, deshalb muss eine andere Person freigeben (Vier-Augen-Prinzip).');
  }
  om('m-fund-approve');
}
async function adminSubmitFundApproval(){
  var productId = adminFundApprovalProductId;
  if (!productId) return;
  var draft = adminFundSearchState.drafts[productId] || {};
  var errEl = document.getElementById('m-fund-approve-error');
  if (errEl) { errEl.style.display = 'none'; errEl.textContent = ''; }
  var body = {};
  if (draft.authored_by_current_user) {
    var attestBox = document.getElementById('m-fund-approve-attest');
    var reason = ((document.getElementById('m-fund-approve-reason') || {}).value || '').trim();
    if (!attestBox || !attestBox.checked) {
      if (errEl) { errEl.style.display = 'block'; errEl.textContent = 'Bitte die Einzelfreigabe ausdrücklich bestätigen.'; }
      return;
    }
    if (reason.length < 20) {
      if (errEl) { errEl.style.display = 'block'; errEl.textContent = 'Bitte eine Begründung mit mindestens 20 Zeichen angeben.'; }
      return;
    }
    body = { single_approver_attestation: true, attestation_reason: reason };
  }
  try {
    await API.post('/products/' + encodeURIComponent(productId) + '/eligibility-rule/approve', body);
    cm('m-fund-approve');
    adminFundApprovalProductId = null;
    adminSearchFunds();
  } catch(e) {
    if (errEl) { errEl.style.display = 'block'; errEl.textContent = parseApiError(e, 'Freigabe fehlgeschlagen.'); }
  }
}
async function adminToggleFundActive(productId, currentlyActive){
  var errBox = document.getElementById('pf-error');
  if (errBox) { errBox.style.display = 'none'; errBox.textContent = ''; }
  try {
    await API.put('/products/' + encodeURIComponent(productId), { is_active: currentlyActive ? 0 : 1 });
    adminSearchFunds();
  } catch(e) {
    if (errBox) { errBox.style.display = 'block'; errBox.textContent = parseApiError(e, 'Status konnte nicht geändert werden.'); }
  }
}
function adminResetFundForm(){
  adminFundEditingId = null;
  ['pf-name','pf-provider','pf-sub-asset-class','pf-isin','pf-symbol','pf-ter','pf-sfdr','pf-esg-rating','pf-esg-score','pf-climate-benchmark','pf-suit-from','pf-suit-to'].forEach(function(id){
    var el = document.getElementById(id); if (el) el.value = '';
  });
  document.querySelectorAll('.pf-theme-tag').forEach(function(box){ box.checked = false; }); if (typeof adminFillFundMasterData === 'function') adminFillFundMasterData({});
  var currencyEl = document.getElementById('pf-currency'); if (currencyEl) currencyEl.value = 'CHF';
  var titleEl = document.getElementById('pf-form-title');
  if (titleEl) titleEl.textContent = 'Neuen Fonds erfassen';
  var btn = document.getElementById('btn-pf-create');
  if (btn) btn.textContent = 'Fonds erfassen';
  var suitWrap = document.getElementById('pf-suit-wrap'); if (suitWrap) suitWrap.style.display = '';
}
async function adminCreateFund(){
  var errBox = document.getElementById('pf-error');
  if (errBox) { errBox.style.display = 'none'; errBox.textContent = ''; }
  function val(id){ var el = document.getElementById(id); return el ? String(el.value||'').trim() : ''; }
  var name = val('pf-name');
  if (!name) {
    if (errBox) { errBox.style.display = 'block'; errBox.textContent = 'Bitte einen Namen für den Fonds angeben.'; }
    return;
  }
  var payload = {
    product_name: name,
    provider: val('pf-provider') || null,
    product_type: val('pf-product-type') || 'Fonds',
    asset_class: val('pf-asset-class') || 'Aktien',
    sub_asset_class: val('pf-sub-asset-class') || null,
    currency: val('pf-currency') || 'CHF',
    isin: val('pf-isin') || null,
    symbol: val('pf-symbol') || null,
  };
  var terRaw = val('pf-ter');
  if (terRaw !== '') {
    var terVal = parseInt(terRaw, 10);
    if (!isFinite(terVal) || terVal < 0) {
      if (errBox) { errBox.style.display = 'block'; errBox.textContent = 'TER muss eine nicht-negative Zahl (Bps) sein.'; }
      return;
    }
    payload.ter_bps = terVal;
  }
  // ESG-PREMIUM-CRITERIA-001: leere Felder werden nicht gesendet (= nicht
  // gepflegt -> fuer ESG-Policies fail-closed nicht zulaessig); Themen-Tags
  // immer als Liste (leere Liste entfernt bestehende Tags beim Bearbeiten).
  // Beim Bearbeiten entfernt ein geleertes Feld den Nachweis explizit (null),
  // sonst bliebe z.B. ein entfallener PAB-Status fuer net_zero wirksam.
  if (val('pf-sfdr')) payload.sfdr_class = val('pf-sfdr');
  else if (adminFundEditingId) payload.sfdr_class = null;
  if (val('pf-esg-rating')) payload.esg_rating = val('pf-esg-rating');
  else if (adminFundEditingId) payload.esg_rating = null;
  if (val('pf-climate-benchmark')) payload.climate_benchmark = val('pf-climate-benchmark');
  else if (adminFundEditingId) payload.climate_benchmark = null;
  var esgScoreRaw = val('pf-esg-score');
  if (esgScoreRaw === '' && adminFundEditingId) payload.esg_score_x10 = null;
  if (esgScoreRaw !== '') {
    var esgScore = Number(esgScoreRaw);
    if (!isFinite(esgScore) || esgScore < 0 || esgScore > 100) {
      if (errBox) { errBox.style.display = 'block'; errBox.textContent = 'ESG-Score muss zwischen 0 und 100 liegen.'; }
      return;
    }
    payload.esg_score_x10 = Math.round(esgScore * 10);
  }
  var masterErr = (typeof adminCollectFundMasterData === 'function') ? adminCollectFundMasterData(payload, !!adminFundEditingId) : null; if (masterErr) { if (errBox) { errBox.style.display = 'block'; errBox.textContent = masterErr; } return; } payload.theme_tags = Array.prototype.slice.call(document.querySelectorAll('.pf-theme-tag'))
    .filter(function(box){ return box.checked; }).map(function(box){ return box.value; });
  // PRODUCT-CREATE-SUITABILITY-001: POST /products verlangt seit
  // CERT-PRODUCT-ELIGIBILITY-001 eine echte Risikoband-Einstufung (kein
  // Default "passt fuer alle"); ohne sie lehnte das Backend jede Erfassung
  // mit 422 ab. Beim Bearbeiten nicht gesendet (ProductUpdate fuehrt die
  // Eignung nicht; sie wird ueber die Eignungsregeln gepflegt).
  if (!adminFundEditingId) {
    var suitFromRaw = val('pf-suit-from'), suitToRaw = val('pf-suit-to');
    var suitFrom = Number(suitFromRaw), suitTo = Number(suitToRaw);
    if (suitFromRaw === '' || suitToRaw === '' || !Number.isInteger(suitFrom) || !Number.isInteger(suitTo)
        || suitFrom < 1 || suitTo > 10 || suitFrom > suitTo) {
      if (errBox) { errBox.style.display = 'block'; errBox.textContent = 'Bitte die Eignung angeben: Risikoprofil von / bis als ganze Zahlen 1–10 (von ≤ bis).'; }
      return;
    }
    payload.suitability_profile_from = suitFrom;
    payload.suitability_profile_to = suitTo;
  }
  try {
    if (adminFundEditingId) {
      await API.put('/products/' + encodeURIComponent(adminFundEditingId), payload);
    } else {
      var created = await API.post('/products', payload);
      // Cache um den neu erfassten Fonds ergaenzen, damit er sofort im
      // Positivlisten-Dropdown (pu-new-product) waehlbar ist, ohne Reload.
      adminProductUniverseState.products.push(created);
      adminPopulateProductUniverseProductSelect();
    }
    adminToggleFundCreateForm(); // schliesst + resettet (siehe dort)
    adminSearchFunds();
  } catch(e) {
    if (errBox) { errBox.style.display = 'block'; errBox.textContent = parseApiError(e, adminFundEditingId ? 'Fonds konnte nicht gespeichert werden.' : 'Fonds konnte nicht erfasst werden.'); }
  }
}

// 2026-08-05 (User-Direktive, Fondsuniversum-Import): CSV-Bulk-Import fuer
// Asset Manager mit grossen Fondskatalogen. Nutzt bewusst rohes fetch()
// statt API.post() -- API.fetch() setzt IMMER 'Content-Type: application/json'
// (siehe API.fetch oben), das wuerde den multipart/form-data-Boundary der
// Datei-Upload zerstoeren. Mirrort den bereits etablierten Roh-fetch-Pattern
// von downloadServerPdf() (Token aus API.getToken(), Basis-URL aus
// API.baseUrl()).
function adminRenderFundImportResult(result){
  var box = document.getElementById('pf-import-result');
  if (!box) return;
  box.style.display = 'block';
  var summary = '<div style="margin-bottom:6px"><strong>' + result.processed + '</strong> Zeilen verarbeitet — '
    + result.created + ' neu, ' + result.updated + ' aktualisiert'
    + (result.failed ? ', <span style="color:var(--neg)">' + result.failed + ' fehlgeschlagen</span>' : '') + '.</div>';
  var failedItems = (result.items || []).filter(function(i){ return i.status === 'failed'; });
  var html = summary;
  if (failedItems.length) {
    html += '<div style="max-height:160px;overflow-y:auto;border:1px solid var(--b1);border-radius:var(--r2)">'
      + '<table class="admin-tbl"><thead><tr><th>Zeile</th><th>Fonds</th><th>Fehler</th></tr></thead><tbody>';
    failedItems.forEach(function(item){
      html += '<tr><td>' + item.row + '</td><td>' + escapeHtml(item.product_name || '—') + '</td>'
        + '<td style="color:var(--neg)">' + escapeHtml(item.error || '') + '</td></tr>';
    });
    html += '</tbody></table></div>';
  }
  box.innerHTML = html;
}
async function adminImportFundsCsv(){
  var errBox = document.getElementById('pf-import-error');
  var resultBox = document.getElementById('pf-import-result');
  var fileInput = document.getElementById('pf-import-file');
  if (errBox) { errBox.style.display = 'none'; errBox.textContent = ''; }
  if (resultBox) { resultBox.style.display = 'none'; resultBox.innerHTML = ''; }
  var file = fileInput && fileInput.files && fileInput.files[0];
  if (!file) {
    if (errBox) { errBox.style.display = 'block'; errBox.textContent = 'Bitte zuerst eine CSV-Datei auswählen.'; }
    return;
  }
  var btn = document.getElementById('btn-pf-import');
  if (btn) { btn.disabled = true; btn.textContent = 'Importiere...'; }
  try {
    var token = await API.getToken();
    var base = await API.baseUrl();
    var form = new FormData();
    form.append('file', file, file.name);
    var res = await fetch(base + '/products/import/csv', {
      method: 'POST',
      headers: token ? {'Authorization': 'Bearer ' + token} : {},
      body: form,
    });
    var txt = await res.text();
    var parsed = null;
    try { parsed = JSON.parse(txt); } catch(e) {}
    if (!res.ok) {
      var detail = (parsed && parsed.detail) ? (typeof parsed.detail === 'string' ? parsed.detail : JSON.stringify(parsed.detail)) : txt;
      throw new Error(detail || ('HTTP ' + res.status));
    }
    adminRenderFundImportResult(parsed);
    fileInput.value = '';
    if (parsed && (parsed.created || parsed.updated)) {
      adminProductUniverseState.products = [];
      adminSearchFunds();
    }
  } catch(e) {
    if (errBox) { errBox.style.display = 'block'; errBox.textContent = 'Import fehlgeschlagen: ' + (e && e.message ? e.message : String(e)); }
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Importieren'; }
  }
}
async function adminDownloadFundImportTemplate(){
  try {
    var token = await API.getToken();
    var base = await API.baseUrl();
    var res = await fetch(base + '/products/import/csv/template', {
      headers: token ? {'Authorization': 'Bearer ' + token} : {},
    });
    if (!res.ok) throw new Error('HTTP ' + res.status);
    var blob = await res.blob();
    var url = URL.createObjectURL(blob);
    var filename = 'fondsuniversum-import-vorlage.csv';
    try {
      var disp = res.headers.get('Content-Disposition') || '';
      var match = disp.match(/filename="?([^"]+)"?/i);
      if (match && match[1]) filename = match[1];
    } catch(e) {}
    var a = document.createElement('a');
    a.href = url; a.download = filename; document.body.appendChild(a); a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
  } catch(e) {
    if (window.showAppError) showAppError('Vorlage konnte nicht heruntergeladen werden.');
    else uiAlert({level:'error',message:'Vorlage konnte nicht heruntergeladen werden.'});
  }
}

async function loadAdminProductUniverseEntries(){
  var tbody = document.getElementById('pu-list-tbody');
  var errBox = document.getElementById('pu-error');
  if (errBox) { errBox.style.display = 'none'; errBox.textContent = ''; }
  if (tbody) tbody.innerHTML = '<tr><td colspan="5">Lädt...</td></tr>';
  try {
    if (!adminProductUniverseState.products.length) {
      var products = await API.get('/products');
      adminProductUniverseState.products = Array.isArray(products) ? products : [];
      adminPopulateProductUniverseProductSelect();
    }
    var jurisdiction = (document.getElementById('pu-filter-jurisdiction')||{}).value || '';
    var path = '/product-universe' + (jurisdiction ? ('?jurisdiction=' + encodeURIComponent(jurisdiction)) : '');
    var entries = await API.get(path);
    adminProductUniverseState.entries = Array.isArray(entries) ? entries : [];
    adminRenderProductUniverseTable();
  } catch(e) {
    if (tbody) tbody.innerHTML = '<tr><td colspan="5">Fehler</td></tr>';
    if (errBox) { errBox.style.display = 'block'; errBox.textContent = parseApiError(e, 'Fonds-Universum konnte nicht geladen werden.'); }
  }
}

function adminPopulateProductUniverseProductSelect(){
  var sel = document.getElementById('pu-new-product');
  if (!sel) return;
  var products = adminProductUniverseState.products.slice().sort(function(a,b){
    return String(a.product_name||'').localeCompare(String(b.product_name||''));
  });
  var html = '<option value="">— Produkt wählen —</option>';
  products.forEach(function(p){
    html += '<option value="' + escapeHtml(p.id) + '">' + escapeHtml(p.product_name || p.id) + '</option>';
  });
  sel.innerHTML = html;
}

function adminProductUniverseProductLabel(productId){
  var p = adminProductUniverseState.products.find(function(x){ return x.id === productId; });
  return p ? p.product_name : productId;
}

function adminRenderProductUniverseTable(){
  var tbody = document.getElementById('pu-list-tbody');
  if (!tbody) return;
  var entries = adminProductUniverseState.entries;
  if (!entries.length) {
    tbody.innerHTML = '<tr><td colspan="5" style="color:var(--n4)">Keine Einträge — voller Produktkatalog gilt unverändert.</td></tr>';
    return;
  }
  var html = '';
  entries.forEach(function(entry){
    var eid = escapeHtml(entry.id);
    html += '<tr>'
      + '<td>' + escapeHtml(entry.jurisdiction) + '</td>'
      + '<td>' + escapeHtml(adminProductUniverseProductLabel(entry.product_id)) + '</td>'
      + '<td><input class="fi" type="number" min="0" id="pu-ter-' + eid + '" value="' + (entry.override_ter_bps != null ? escapeHtml(entry.override_ter_bps) : '') + '" placeholder="—" style="font-size:12px;width:90px"></td>'
      + '<td style="font-size:12px;color:var(--n5)">' + escapeHtml(adminFormatDateTime ? adminFormatDateTime(entry.created_at) : entry.created_at) + '</td>'
      + '<td style="text-align:right;white-space:nowrap">'
        + '<button class="admin-icon-btn" onclick="adminUpdateProductUniverseEntry(\'' + jsAttrArg(entry.id) + '\')">Speichern</button> '
        + '<button class="admin-icon-btn danger" onclick="adminDeleteProductUniverseEntry(\'' + jsAttrArg(entry.id) + '\')">Löschen</button>'
      + '</td>'
      + '</tr>';
  });
  tbody.innerHTML = html;
}

async function adminCreateProductUniverseEntry(){
  var errBox = document.getElementById('pu-error');
  if (errBox) { errBox.style.display = 'none'; errBox.textContent = ''; }
  var jurisdiction = (document.getElementById('pu-new-jurisdiction')||{}).value || '';
  var productId = (document.getElementById('pu-new-product')||{}).value || '';
  var terRaw = (document.getElementById('pu-new-ter')||{}).value || '';
  if (!productId) {
    if (errBox) { errBox.style.display = 'block'; errBox.textContent = 'Bitte ein Produkt wählen.'; }
    return;
  }
  var payload = { jurisdiction: jurisdiction, product_id: productId };
  if (terRaw !== '') {
    var terVal = parseInt(terRaw, 10);
    if (!isFinite(terVal) || terVal < 0) {
      if (errBox) { errBox.style.display = 'block'; errBox.textContent = 'Eigene TER muss eine nicht-negative Zahl (Bps) sein.'; }
      return;
    }
    payload.override_ter_bps = terVal;
  }
  try {
    await API.post('/product-universe', payload);
    document.getElementById('pu-new-product').value = '';
    document.getElementById('pu-new-ter').value = '';
    loadAdminProductUniverseEntries();
  } catch(e) {
    if (errBox) { errBox.style.display = 'block'; errBox.textContent = parseApiError(e, 'Eintrag konnte nicht angelegt werden.'); }
  }
}

async function adminUpdateProductUniverseEntry(entryId){
  var errBox = document.getElementById('pu-error');
  if (errBox) { errBox.style.display = 'none'; errBox.textContent = ''; }
  var input = document.getElementById('pu-ter-' + entryId);
  var raw = input ? input.value : '';
  var payload = {};
  if (raw === '') {
    payload.override_ter_bps = null;
  } else {
    var terVal = parseInt(raw, 10);
    if (!isFinite(terVal) || terVal < 0) {
      if (errBox) { errBox.style.display = 'block'; errBox.textContent = 'Eigene TER muss eine nicht-negative Zahl (Bps) sein.'; }
      return;
    }
    payload.override_ter_bps = terVal;
  }
  try {
    await API.put('/product-universe/' + encodeURIComponent(entryId), payload);
    loadAdminProductUniverseEntries();
  } catch(e) {
    if (errBox) { errBox.style.display = 'block'; errBox.textContent = parseApiError(e, 'Eintrag konnte nicht gespeichert werden.'); }
  }
}

async function adminDeleteProductUniverseEntry(entryId){
  if (!(await adminConfirmRisk('Eintrag entfernen', 'Dieses Produkt fällt für die betroffene Jurisdiktion auf den vollen Katalog zurück, sobald keine weiteren Einträge mehr existieren.'))) return;
  var errBox = document.getElementById('pu-error');
  if (errBox) { errBox.style.display = 'none'; errBox.textContent = ''; }
  try {
    await API.del('/product-universe/' + encodeURIComponent(entryId));
    loadAdminProductUniverseEntries();
  } catch(e) {
    if (errBox) { errBox.style.display = 'block'; errBox.textContent = parseApiError(e, 'Eintrag konnte nicht gelöscht werden.'); }
  }
}

// ====================================================================
// WP5 (2026-07-31, Laender-Skalierung Admin-UI): Jurisdiktions-Stammdaten
// (sec-jurisdictions) + Home-Bias-Defaults (sec-home-bias-defaults) + CMA-
// Jurisdiktions-Erweiterung (sec-cma). Backend: routers/jurisdiction.py
// (WP3), services/jurisdiction/* (WP1/WP2/WP4). CH bleibt in allen drei
// Bereichen strukturell gesperrt bzw. unveraendert (Default-Pfad).
// ====================================================================
var adminJurisdictionState = { profiles: [], editingCode: null };

var ADMIN_JURISDICTION_STATUS_META = {
  draft:             { label: 'Entwurf',              tone: 'neutral' },
  pending_ic_review: { label: 'IC-Prüfung ausstehend', tone: 'warn' },
  approved:          { label: 'Freigegeben',           tone: 'ok' },
  retired:           { label: 'Zurückgezogen',        tone: 'danger' },
};
function adminJurisdictionStatusBadge(status){
  var m = ADMIN_JURISDICTION_STATUS_META[status] || { label: status || '—', tone: 'neutral' };
  return '<span class="admin-badge ' + m.tone + ' no-dot">' + escapeHtml(m.label) + '</span>';
}

// require_portfolio_management-Endpunkte (CMA-Kandidat berechnen + freigeben)
// sind in der UI nur fuer admin/super_admin/portfolio_management sichtbar --
// analog zum bestehenden currentUser.role-Sichtbarkeits-Muster (siehe
// hideLogin() fuer btn-admin-open/btn-prov/btn-team).
function adminCanManagePortfolioCommittee(){
  return !!(currentUser && ['admin', 'super_admin', 'portfolio_management'].indexOf(currentUser.role) !== -1);
}

async function loadAdminJurisdictions(){
  var tbody = document.getElementById('jur-list-tbody');
  var errBox = document.getElementById('jur-error');
  if (errBox) { errBox.style.display = 'none'; errBox.textContent = ''; }
  if (tbody) tbody.innerHTML = '<tr><td colspan="6">Lädt...</td></tr>';
  try {
    var profiles = await API.get('/jurisdictions');
    adminJurisdictionState.profiles = Array.isArray(profiles) ? profiles : [];
    adminRenderJurisdictionsTable();
    adminPopulateJurisdictionSelects();
  } catch(e) {
    if (tbody) tbody.innerHTML = '<tr><td colspan="6">Fehler</td></tr>';
    if (errBox) { errBox.style.display = 'block'; errBox.textContent = parseApiError(e, 'Jurisdiktionen konnten nicht geladen werden.'); }
  }
}

// Speist die Jurisdiktions-Dropdowns in sec-home-bias-defaults + sec-cma aus
// der geladenen Profil-Liste. CH ist immer die erste Option (Default).
function adminPopulateJurisdictionSelects(){
  var profiles = adminJurisdictionState.profiles.slice().sort(function(a,b){
    if (a.code === 'CH') return -1;
    if (b.code === 'CH') return 1;
    return String(a.code||'').localeCompare(String(b.code||''));
  });
  var optsHtml = profiles.map(function(p){
    return '<option value="' + escapeHtml(p.code) + '">' + escapeHtml(p.display_name) + ' (' + escapeHtml(p.code) + ')</option>';
  }).join('');
  ['hbd-filter-jurisdiction', 'cma-filter-jurisdiction'].forEach(function(id){
    var sel = document.getElementById(id);
    if (!sel) return;
    var current = sel.value;
    sel.innerHTML = optsHtml || '<option value="CH">Schweiz (CH)</option>';
    if (current && profiles.some(function(p){ return p.code === current; })) sel.value = current;
    else sel.value = 'CH';
  });
}

function adminRenderJurisdictionsTable(){
  var tbody = document.getElementById('jur-list-tbody');
  if (!tbody) return;
  var rows = adminJurisdictionState.profiles;
  if (!rows.length) { tbody.innerHTML = '<tr><td colspan="6" style="color:var(--n4)">Keine Jurisdiktionen vorhanden.</td></tr>'; return; }
  var html = '';
  rows.forEach(function(p){
    var isCh = p.code === 'CH';
    var editing = adminJurisdictionState.editingCode === p.code;
    html += '<tr>'
      + '<td><strong>' + escapeHtml(p.code) + '</strong></td>'
      + '<td>' + (editing
          ? '<input class="fi" id="jur-edit-name-' + escapeHtml(p.code) + '" value="' + escapeHtml(p.display_name) + '" style="font-size:12px">'
          : escapeHtml(p.display_name)) + '</td>'
      + '<td>' + escapeHtml(p.home_currency) + '</td>'
      + '<td>' + (editing
          ? ('<select class="fsel" id="jur-edit-status-' + escapeHtml(p.code) + '" style="font-size:12px">'
              + Object.keys(ADMIN_JURISDICTION_STATUS_META).map(function(k){
                  return '<option value="' + k + '"' + (p.status === k ? ' selected' : '') + '>' + ADMIN_JURISDICTION_STATUS_META[k].label + '</option>';
                }).join('')
              + '</select>')
          : (adminJurisdictionStatusBadge(p.status) + (p.is_provisional ? ' <span class="admin-badge warn no-dot">provisorisch</span>' : ''))) + '</td>'
      + '<td>' + (editing
          ? '<input type="checkbox" id="jur-edit-active-' + escapeHtml(p.code) + '" ' + (p.is_active ? 'checked' : '') + '>'
          : (p.is_active ? '<span class="admin-badge ok no-dot">aktiv</span>' : '<span class="admin-badge neutral no-dot">inaktiv</span>')) + '</td>'
      + '<td style="text-align:right;white-space:nowrap">'
        + (isCh
            ? '<span class="admin-icon-btn" style="opacity:.5;cursor:not-allowed" title="Schweiz-Jurisdiktion ist gesperrt">Gesperrt</span>'
            : (editing
                ? ('<button class="admin-icon-btn" onclick="adminSaveJurisdiction(\'' + jsAttrArg(p.code) + '\')">Speichern</button> '
                   + '<button class="admin-icon-btn" onclick="adminCancelEditJurisdiction()">Abbrechen</button>')
                : '<button class="admin-icon-btn" onclick="adminEditJurisdiction(\'' + jsAttrArg(p.code) + '\')">Bearbeiten</button>'))
      + '</td>'
      + '</tr>';
    if (editing) {
      html += '<tr><td colspan="6" style="padding-top:0">'
        + '<label style="font-size:12px;color:var(--n4);display:block;margin:2px 0 2px">Notiz</label>'
        + '<input class="fi" id="jur-edit-notes-' + escapeHtml(p.code) + '" value="' + escapeHtml(p.notes || '') + '" style="font-size:12px;width:100%">'
        + '</td></tr>';
    }
  });
  tbody.innerHTML = html;
}

function adminEditJurisdiction(code){
  adminJurisdictionState.editingCode = code;
  adminRenderJurisdictionsTable();
}
function adminCancelEditJurisdiction(){
  adminJurisdictionState.editingCode = null;
  adminRenderJurisdictionsTable();
}

async function adminSaveJurisdiction(code){
  var errBox = document.getElementById('jur-error');
  if (errBox) { errBox.style.display = 'none'; errBox.textContent = ''; }
  var nameEl = document.getElementById('jur-edit-name-' + code);
  var statusEl = document.getElementById('jur-edit-status-' + code);
  var activeEl = document.getElementById('jur-edit-active-' + code);
  var notesEl = document.getElementById('jur-edit-notes-' + code);
  var payload = {};
  if (nameEl) payload.display_name = nameEl.value.trim();
  if (statusEl) payload.status = statusEl.value;
  if (activeEl) payload.is_active = activeEl.checked ? 1 : 0;
  if (notesEl) payload.notes = notesEl.value.trim() || null;
  try {
    await API.put('/jurisdictions/' + encodeURIComponent(code), payload);
    adminJurisdictionState.editingCode = null;
    await loadAdminJurisdictions();
  } catch(e) {
    if (errBox) { errBox.style.display = 'block'; errBox.textContent = parseApiError(e, 'Jurisdiktion konnte nicht gespeichert werden.'); }
  }
}

// ── Home-Bias-Defaults (sec-home-bias-defaults) ─────────────────────────────
var adminHomeBiasState = { rows: [] };

async function loadAdminHomeBiasDefaults(){
  var sel = document.getElementById('hbd-filter-jurisdiction');
  var code = sel ? sel.value : 'CH';
  var hint = document.getElementById('hbd-ch-hint');
  var content = document.getElementById('hbd-content');
  var errBox = document.getElementById('hbd-error');
  if (errBox) { errBox.style.display = 'none'; errBox.textContent = ''; }
  if (code === 'CH') {
    if (hint) hint.style.display = 'block';
    if (content) content.style.display = 'none';
    return;
  }
  if (hint) hint.style.display = 'none';
  if (content) content.style.display = 'block';
  var tbody = document.getElementById('hbd-list-tbody');
  if (tbody) tbody.innerHTML = '<tr><td colspan="6">Lädt...</td></tr>';
  try {
    var rows = await API.get('/jurisdictions/' + encodeURIComponent(code) + '/home-bias-defaults');
    adminHomeBiasState.rows = Array.isArray(rows) ? rows : [];
    adminRenderHomeBiasDefaultsTable(code);
  } catch(e) {
    if (tbody) tbody.innerHTML = '<tr><td colspan="6">Fehler</td></tr>';
    if (errBox) { errBox.style.display = 'block'; errBox.textContent = parseApiError(e, 'Home-Bias-Defaults konnten nicht geladen werden.'); }
  }
}

function adminRenderHomeBiasDefaultsTable(code){
  var tbody = document.getElementById('hbd-list-tbody');
  if (!tbody) return;
  var rows = adminHomeBiasState.rows;
  if (!rows.length) { tbody.innerHTML = '<tr><td colspan="6" style="color:var(--n4)">Keine Home-Bias-Defaults für ' + escapeHtml(code) + '.</td></tr>'; return; }
  var sorted = rows.slice().sort(function(a,b){
    var ak = String(a.preference_key || '') + '' + String(a.preference_value || '');
    var bk = String(b.preference_key || '') + '' + String(b.preference_value || '');
    return ak.localeCompare(bk);
  });
  var html = '';
  sorted.forEach(function(row){
    var rid = escapeHtml(row.id);
    html += '<tr>'
      + '<td>' + escapeHtml(row.preference_key) + '</td>'
      + '<td>' + escapeHtml(row.preference_value) + '</td>'
      + '<td>' + escapeHtml(row.sub_asset_class) + '</td>'
      + '<td><input class="fi" type="number" min="0" max="10000" id="hbd-split-' + rid + '" value="' + escapeHtml(row.split_bps) + '" style="font-size:12px;width:90px"></td>'
      + '<td>' + (row.is_provisional ? '<span class="admin-badge warn no-dot">provisorisch</span>' : '<span class="admin-badge ok no-dot">final</span>') + '</td>'
      + '<td style="text-align:right;white-space:nowrap">'
        + '<button class="admin-icon-btn" onclick="adminUpdateHomeBiasDefault(\'' + jsAttrArg(code) + '\',\'' + jsAttrArg(row.id) + '\')">Speichern</button> '
        + '<button class="admin-icon-btn danger" onclick="adminDeleteHomeBiasDefault(\'' + jsAttrArg(code) + '\',\'' + jsAttrArg(row.id) + '\')">Löschen</button>'
      + '</td>'
      + '</tr>';
  });
  tbody.innerHTML = html;
}

async function adminCreateHomeBiasDefault(){
  var sel = document.getElementById('hbd-filter-jurisdiction');
  var code = sel ? sel.value : '';
  var errBox = document.getElementById('hbd-error');
  if (errBox) { errBox.style.display = 'none'; errBox.textContent = ''; }
  if (!code || code === 'CH') {
    if (errBox) { errBox.style.display = 'block'; errBox.textContent = 'Bitte zuerst eine Nicht-CH-Jurisdiktion wählen.'; }
    return;
  }
  var key = ((document.getElementById('hbd-new-key')||{}).value || '').trim();
  var value = ((document.getElementById('hbd-new-value')||{}).value || '').trim();
  var subclass = ((document.getElementById('hbd-new-subclass')||{}).value || '').trim();
  var splitRaw = (document.getElementById('hbd-new-split')||{}).value || '';
  var split = parseInt(splitRaw, 10);
  if (!key || !value || !subclass || !isFinite(split) || split < 0 || split > 10000) {
    if (errBox) { errBox.style.display = 'block'; errBox.textContent = 'Bitte alle Felder gültig ausfüllen (Split 0-10000 Bps).'; }
    return;
  }
  try {
    await API.post('/jurisdictions/' + encodeURIComponent(code) + '/home-bias-defaults', {
      preference_key: key,
      preference_value: value,
      sub_asset_class: subclass,
      split_bps: split,
    });
    document.getElementById('hbd-new-key').value = '';
    document.getElementById('hbd-new-value').value = '';
    document.getElementById('hbd-new-subclass').value = '';
    document.getElementById('hbd-new-split').value = '';
    loadAdminHomeBiasDefaults();
  } catch(e) {
    if (errBox) { errBox.style.display = 'block'; errBox.textContent = parseApiError(e, 'Home-Bias-Default konnte nicht angelegt werden.'); }
  }
}

async function adminUpdateHomeBiasDefault(code, rowId){
  var errBox = document.getElementById('hbd-error');
  if (errBox) { errBox.style.display = 'none'; errBox.textContent = ''; }
  var input = document.getElementById('hbd-split-' + rowId);
  var raw = input ? input.value : '';
  var split = parseInt(raw, 10);
  if (!isFinite(split) || split < 0 || split > 10000) {
    if (errBox) { errBox.style.display = 'block'; errBox.textContent = 'Split muss zwischen 0 und 10000 Bps liegen.'; }
    return;
  }
  try {
    await API.put('/jurisdictions/' + encodeURIComponent(code) + '/home-bias-defaults/' + encodeURIComponent(rowId), { split_bps: split });
    loadAdminHomeBiasDefaults();
  } catch(e) {
    if (errBox) { errBox.style.display = 'block'; errBox.textContent = parseApiError(e, 'Home-Bias-Default konnte nicht gespeichert werden.'); }
  }
}

async function adminDeleteHomeBiasDefault(code, rowId){
  if (!(await adminConfirmRisk('Home-Bias-Default entfernen', 'Diese Zeile fällt bei der nächsten Ziel-Allokations-Berechnung für diese Jurisdiktion weg. Nur entfernen, wenn ein Ersatz existiert oder die Präferenz absichtlich nicht mehr unterstützt wird.'))) return;
  var errBox = document.getElementById('hbd-error');
  if (errBox) { errBox.style.display = 'none'; errBox.textContent = ''; }
  try {
    await API.del('/jurisdictions/' + encodeURIComponent(code) + '/home-bias-defaults/' + encodeURIComponent(rowId));
    loadAdminHomeBiasDefaults();
  } catch(e) {
    if (errBox) { errBox.style.display = 'block'; errBox.textContent = parseApiError(e, 'Home-Bias-Default konnte nicht gelöscht werden.'); }
  }
}

// ── CMA-Jurisdiktions-Erweiterung (sec-cma) ─────────────────────────────────
var adminCmaJurisdictionState = { code: 'CH', current: null };

var ADMIN_CMA_STATUS_META = {
  provisional:        { label: 'Provisorisch',      tone: 'warn' },
  data_derived:        { label: 'Daten-abgeleitet',  tone: 'info' },
  committee_approved: { label: 'IC-freigegeben',     tone: 'ok' },
};
function adminCmaStatusBadge(status){
  var m = ADMIN_CMA_STATUS_META[status] || { label: status || '—', tone: 'neutral' };
  return '<span class="admin-badge ' + m.tone + ' no-dot">' + escapeHtml(m.label) + '</span>';
}

function adminCmaJurisdictionChanged(){
  var sel = document.getElementById('cma-filter-jurisdiction');
  var code = sel ? sel.value : 'CH';
  adminCmaJurisdictionState.code = code;
  var chForm = document.getElementById('cma-ch-form');
  var nonChPanel = document.getElementById('cma-nonch-panel');
  if (code === 'CH') {
    if (chForm) chForm.style.display = '';
    if (nonChPanel) nonChPanel.style.display = 'none';
    return;
  }
  if (chForm) chForm.style.display = 'none';
  if (nonChPanel) nonChPanel.style.display = 'block';
  loadAdminCmaForJurisdiction(code);
}

async function loadAdminCmaForJurisdiction(code){
  if (!code || code === 'CH') return;
  var summary = document.getElementById('cma-nonch-summary');
  var errBox = document.getElementById('cma-nonch-error');
  if (errBox) { errBox.style.display = 'none'; errBox.textContent = ''; }
  if (summary) summary.innerHTML = 'Lädt …';
  var computeBtn = document.getElementById('btn-cma-compute-candidate');
  if (computeBtn) computeBtn.style.display = adminCanManagePortfolioCommittee() ? 'inline-block' : 'none';
  try {
    var cma = await API.get('/capital-market-assumptions/current?jurisdiction=' + encodeURIComponent(code));
    adminCmaJurisdictionState.current = cma;
    adminRenderCmaJurisdictionSummary(cma);
  } catch(e) {
    adminCmaJurisdictionState.current = null;
    if (summary) {
      summary.innerHTML = '<div class="admin-empty">'
        + '<div class="admin-empty-title">Noch keine Kapitalmarktannahmen für ' + escapeHtml(code) + '</div>'
        + '<div class="admin-empty-body">Mit &quot;Kandidat aus Marktdaten berechnen&quot; einen ersten Kandidaten erzeugen.</div>'
        + '</div>';
    }
  }
}

function adminRenderCmaJurisdictionSummary(cma){
  var summary = document.getElementById('cma-nonch-summary');
  if (!summary || !cma) return;
  var isApproved = cma.status === 'committee_approved';
  var badge = adminCmaStatusBadge(cma.status);
  var warn = isApproved
    ? ''
    : ('<div class="admin-risk-note warn"><strong>PROVISORISCH</strong> Diese Annahmen sind noch nicht durch das Investment Committee freigegeben (Status: '
        + escapeHtml(cma.status || '-') + ') und dürfen NICHT in finale Kundendokumente einfliessen.</div>');
  var approveBtn = (!isApproved && adminCanManagePortfolioCommittee())
    ? '<button class="btn-p admin-primary-btn" onclick="adminApproveCma(\'' + jsAttrArg(cma.id) + '\')">Freigeben</button>'
    : '';
  summary.innerHTML = warn
    + '<div class="admin-summary-panel">'
      + '<div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">' + badge + '<strong>' + escapeHtml(cma.assumption_set_name || '') + '</strong> v' + escapeHtml(cma.version) + '</div>'
      + '<div style="font-size:12px;color:var(--n5);margin-top:4px">Berechnet: ' + escapeHtml(adminFormatDateTime(cma.computed_at)) + (cma.computed_by ? (' · von ' + escapeHtml(cma.computed_by)) : '') + '</div>'
      + (cma.source_detail ? ('<div style="font-size:12px;color:var(--n5);margin-top:4px">Quelle: ' + escapeHtml(cma.source_detail) + '</div>') : '')
      + '<div style="margin-top:8px">' + approveBtn + '</div>'
    + '</div>';
}

async function adminComputeCmaCandidate(){
  var code = adminCmaJurisdictionState.code;
  var errBox = document.getElementById('cma-nonch-error');
  if (errBox) { errBox.style.display = 'none'; errBox.textContent = ''; }
  if (!code || code === 'CH') return;
  if (!(await adminConfirmRisk(
    'Kandidat aus Marktdaten berechnen?',
    'Erzeugt eine neue, NICHT aktive Kapitalmarktannahme aus echten Marktdaten (Zinskurve + Aktienbewertung). Muss anschliessend vom Investment Committee freigegeben werden, bevor sie in Kundendokumente einfliessen darf.'
  ))) return;
  var btn = document.getElementById('btn-cma-compute-candidate');
  if (btn) { btn.disabled = true; btn.textContent = 'Berechnet...'; }
  try {
    var cma = await API.post('/jurisdictions/' + encodeURIComponent(code) + '/cma/compute-candidate', {});
    adminCmaJurisdictionState.current = cma;
    adminRenderCmaJurisdictionSummary(cma);
    try { if (window.showAppSuccess) showAppSuccess('Kandidat berechnet (Status: ' + cma.status + ')', {title:'Kapitalmarktannahmen'}); } catch(noticeErr){}
  } catch(e) {
    if (errBox) { errBox.style.display = 'block'; errBox.textContent = parseApiError(e, 'Kandidat konnte nicht berechnet werden.'); }
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Kandidat aus Marktdaten berechnen'; }
  }
}

async function adminApproveCma(id){
  var errBox = document.getElementById('cma-nonch-error');
  if (errBox) { errBox.style.display = 'none'; errBox.textContent = ''; }
  if (!(await adminConfirmRisk(
    'Kapitalmarktannahme freigeben?',
    'Setzt den Status auf "IC-freigegeben" und aktiviert diese Version sofort. Erst danach dürfen diese Annahmen in finale Kundendokumente einfliessen.'
  ))) return;
  try {
    var cma = await API.post('/capital-market-assumptions/' + encodeURIComponent(id) + '/approve', {});
    adminCmaJurisdictionState.current = cma;
    adminRenderCmaJurisdictionSummary(cma);
    try { if (window.showAppSuccess) showAppSuccess('Freigegeben.', {title:'Kapitalmarktannahmen'}); } catch(noticeErr){}
  } catch(e) {
    if (errBox) { errBox.style.display = 'block'; errBox.textContent = parseApiError(e, 'Freigabe fehlgeschlagen.'); }
  }
}

// ====================================================================
// Sprint U-P7 (2026-05-20): House-Matrix + OptimizerPolicy Admin-Editor
// ====================================================================
var adminPolicyState = { policies: [], selectedId: null, rows: [] };
var ADMIN_POLICY_BUCKETS = [
  {key:'liq', label:'Liquidität'},
  {key:'bonds', label:'Obligationen'},
  {key:'equity', label:'Aktien'},
  {key:'real_estate', label:'Immobilien'},
  {key:'alt', label:'Alternative'},
];

async function adminLoadPolicies(includeHistoric){
  var url = '/admin/optimizer-policies' + (includeHistoric ? '?include_historic=true' : '');
  try {
    var list = await API.get(url);
    adminPolicyState.policies = Array.isArray(list) ? list : [];
    adminRenderPolicyList();
  } catch(e){
    var el = document.getElementById('admin-policy-list');
    if(el) el.innerHTML = '<div style="color:var(--neg);font-size:12px">Fehler beim Laden: ' + escapeHtml(e && (e.detail||e.message) || '?') + '</div>';
  }
}

function adminRenderPolicyList(){
  var el = document.getElementById('admin-policy-list');
  if(!el) return;
  var rows = adminPolicyState.policies.map(function(p){
    var badge = p.is_current ? '<span style="background:rgba(22,101,52,0.12);color:var(--pos);padding:1px 6px;border-radius:6px;font-size:10px;font-weight:600;margin-left:6px">AKTIV</span>' : '';
    var sel = p.id === adminPolicyState.selectedId ? ';background:var(--bg2);font-weight:600' : '';
    return '<div onclick="adminPolicyOpen(\''+p.id+'\')" style="cursor:pointer;padding:6px 10px;border:1px solid var(--b1);border-radius:6px;margin-bottom:4px'+sel+'">'
      + escapeHtml(p.policy_name) + ' <span style="color:var(--n5);font-size:10px">v'+p.version+'</span>' + badge
      + '</div>';
  }).join('');
  el.innerHTML = '<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px"><div style="font-weight:600">Vorhandene Policies</div>'
    + '<button class="btn" onclick="adminLoadPolicies(true)" style="font-size:12px">Mit historischen anzeigen</button></div>'
    + (rows || '<div style="color:var(--n5);font-size:12px">Keine Policies gefunden.</div>');
}

async function adminPolicyOpen(policyId){
  adminPolicyState.selectedId = policyId;
  adminRenderPolicyList();
  var status = document.getElementById('admin-policy-status');
  if(status) status.textContent = 'Lädt Policy...';
  try {
    var detail = await API.get('/admin/optimizer-policies/' + encodeURIComponent(policyId));
    adminPolicyState.rows = (detail.house_matrix_rows || []).slice().sort(function(a,b){ return a.score_from - b.score_from; });
    document.getElementById('admin-policy-detail').style.display = '';
    document.getElementById('admin-policy-detail-title').textContent = detail.policy_name + ' (v' + detail.version + ')';
    document.getElementById('admin-policy-detail-sub').textContent =
      (detail.is_current ? 'AKTIV — wirkt auf alle Mandate' : 'historic/draft — wird nicht für neue Strategien verwendet')
      + ' · max RE ' + fmtPct(detail.max_real_estate_bps,0) + ' · max Alt ' + fmtPct(detail.max_alternatives_bps,0);
    adminPolicyState.isCurrent = !!detail.is_current;
    adminPolicyState.policy = {
      max_real_estate_bps: detail.max_real_estate_bps,
      max_alternatives_bps: detail.max_alternatives_bps,
      min_liquidity_bps: detail.min_liquidity_bps,
    };
    adminPolicyState.savedPayloadRows = null;
    document.getElementById('btn-policy-save').style.display = '';
    document.getElementById('btn-policy-activate').style.display = detail.is_current ? 'none' : '';
    var polWarn = document.getElementById('admin-policy-active-warning');
    if (polWarn) polWarn.style.display = detail.is_current ? 'block' : 'none';
    adminRenderPolicyGrid();
    // Gespeicherter Stand = Referenz fuer "ungespeicherte Aenderungen".
    adminPolicyState.savedPayloadRows = (adminPolicyState.validation && adminPolicyState.validation.payloadRows) || null;
    adminPolicyRefreshSaveState();
    if(status) status.textContent = '';
  } catch(e){
    if(status){ status.textContent = 'Konnte Policy nicht laden: ' + (e && (e.detail||e.message) || '?'); status.style.color='var(--neg)'; }
  }
}

// ADMIN-HOUSE-MATRIX-PERCENT-001: Eingabe in Prozent, Live-Validierung mit (Details: Git-Historie)
var ADMIN_POLICY_EXTRA_FIELDS = [
  {field:'equity_minimum_bps', label:'Aktien-Mindestquote'},
  {field:'max_risky_fraction_bps', label:'Risikobudget'},
];
var ADMIN_POLICY_SUB_LABELS = {min:'Minimum', target:'Ziel', max:'Maximum'};
// Spiegel von DEFAULT_BUCKET_RISKY_FRACTION (Test prueft Gleichlauf), in bps.
var ADMIN_POLICY_DEFAULT_RISKY_BPS = {liq:0, bonds:2500, equity:8000, real_estate:6000, alt:6000};

function adminPolicyFieldList(){
  var out = [];
  ADMIN_POLICY_BUCKETS.forEach(function(b){
    ['min','target','max'].forEach(function(s){
      out.push({field:b.key+'_'+s+'_bps', label:b.label+' '+ADMIN_POLICY_SUB_LABELS[s]});
    });
  });
  return out.concat(ADMIN_POLICY_EXTRA_FIELDS);
}

function adminPolicyFormatPercentInput(bps){
  var n = Number(bps);
  if(bps === null || bps === undefined || bps === '' || !isFinite(n)) return '';
  n = Math.round(n);
  var neg = n < 0; n = Math.abs(n);
  var whole = Math.floor(n / 100), frac = n % 100;
  var txt = String(whole);
  if(frac) txt += '.' + (frac < 10 ? '0' + frac : String(frac)).replace(/0$/, '');
  return (neg ? '-' : '') + txt;
}

// Gibt {ok:true,bps} oder {ok:false,code,msg} zurueck. Kein Runden (s. oben).
function adminPolicyParsePercentInput(value){
  var s = normalizeNumberInputCH(String(value == null ? '' : value).replace(/%/g, '')).replace(',', '.').trim();
  if(!s) return {ok:false, code:'empty', msg:'Wert fehlt (Prozent 0–100).'};
  var m = /^(\d+)(?:\.(\d*))?$/.exec(s);
  if(!m) return {ok:false, code:'format', msg:'Bitte einen Prozentwert zwischen 0 und 100 eingeben (z. B. 12.5).'};
  var frac = m[2] || '';
  if(frac.length > 2 && !/^0*$/.test(frac.slice(2))){
    return {ok:false, code:'precision', msg:'Höchstens zwei Nachkommastellen (1 bps = 0.01 %).'};
  }
  var bps = Number(m[1]) * 100 + Number((frac + '00').slice(0, 2));
  if(!isFinite(bps) || bps > 10000) return {ok:false, code:'range', msg:'Höchstens 100 %.'};
  return {ok:true, bps:bps};
}

// Reine Funktion (kein DOM). rows: [{score_from, score_to, profile_name,
// values:{feld: Eingabetext}}], policy: {max_real_estate_bps,
// max_alternatives_bps, min_liquidity_bps} (null = nicht gesetzt).
function computeAdminPolicyValidation(rows, policy){
  var fields = adminPolicyFieldList();
  var pol = policy || {};
  var result = {valid:true, schemaValid:true, rows:[], globalErrors:[], payloadRows:null};
  var payload = [];
  (rows || []).forEach(function(row){
    var r = {bps:{}, fieldErrors:{}, errors:[], hints:[], targetSum:null, effMinSum:null, effMaxSum:null, riskyEstimateBps:null, schemaValid:true, valid:true};
    function err(field, msg, schema){
      r.valid = false;
      if(schema !== false) r.schemaValid = false;
      if(field){
        r.fieldErrors[field] = r.fieldErrors[field] ? r.fieldErrors[field] + ' ' + msg : msg;
      }
      var label = '';
      if(field === 'profile_name') label = 'Profilname: ';
      else if(field) label = (fields.filter(function(f){ return f.field === field; })[0] || {label:field}).label + ': ';
      r.errors.push(label + msg);
    }
    var allParsed = true;
    fields.forEach(function(f){
      var parsed = adminPolicyParsePercentInput((row.values || {})[f.field]);
      if(parsed.ok) r.bps[f.field] = parsed.bps;
      else { allParsed = false; err(f.field, parsed.msg); }
    });
    var name = row.profile_name == null ? '' : String(row.profile_name);
    if(name.length < 1 || name.length > 80) err('profile_name', 'muss 1–80 Zeichen lang sein.');
    var sf = Number(row.score_from), st = Number(row.score_to);
    if(!(Number.isInteger(sf) && Number.isInteger(st) && 1 <= sf && sf <= st && st <= 10)){
      err(null, 'Score-Bereich ' + row.score_from + '–' + row.score_to + ' ungültig (1–10, von ≤ bis).');
    }
    if(allParsed){
      var b = r.bps, sum = 0;
      ADMIN_POLICY_BUCKETS.forEach(function(bk){
        var mn = b[bk.key+'_min_bps'], tg = b[bk.key+'_target_bps'], mx = b[bk.key+'_max_bps'];
        sum += tg;
        if(mn > mx){
          err(bk.key+'_min_bps', 'liegt über dem Maximum ' + fmtPct(mx, 2) + '.');
          r.fieldErrors[bk.key+'_max_bps'] = 'Maximum unter dem Minimum.';
        } else if(tg < mn || tg > mx){
          err(bk.key+'_target_bps', 'muss zwischen ' + fmtPct(mn, 2) + ' und ' + fmtPct(mx, 2) + ' liegen.');
        }
      });
      r.targetSum = sum;
      if(Math.abs(sum - 10000) > 5){
        err(null, 'Summe der Ziele ' + fmtPct(sum, 2) + ' – muss 100 % ergeben (Toleranz ±0.05 %).');
        ADMIN_POLICY_BUCKETS.forEach(function(bk){
          if(!r.fieldErrors[bk.key+'_target_bps']) r.fieldErrors[bk.key+'_target_bps'] = 'Summe der Ziele ≠ 100 %.';
        });
      }
      if(b.equity_minimum_bps > b.equity_max_bps){
        err('equity_minimum_bps', 'darf das Aktien-Maximum ' + fmtPct(b.equity_max_bps, 2) + ' nicht überschreiten.');
      }
      if(r.schemaValid){
        // E1: wirksame Bandbreiten wie _baseline_target_bands().
        var reCap = (pol.max_real_estate_bps == null) ? 10000 : Number(pol.max_real_estate_bps);
        var altCap = (pol.max_alternatives_bps == null) ? 10000 : Number(pol.max_alternatives_bps);
        var liqFloor = (pol.min_liquidity_bps == null) ? 0 : Number(pol.min_liquidity_bps);
        var reMax = Math.min(b.real_estate_max_bps, reCap);
        var altMax = Math.min(b.alt_max_bps, altCap);
        var liqMin = Math.max(b.liq_min_bps, liqFloor);
        var effMin = {
          equity: Math.max(b.equity_min_bps, b.equity_minimum_bps),
          bonds: b.bonds_min_bps,
          real_estate: Math.min(b.real_estate_min_bps, reMax),
          alt: Math.min(b.alt_min_bps, altMax),
          liq: liqMin,
        };
        var effMax = {
          equity: b.equity_max_bps, bonds: b.bonds_max_bps,
          real_estate: reMax, alt: altMax, liq: Math.max(b.liq_max_bps, liqMin),
        };
        var minSum = 0, maxSum = 0;
        Object.keys(effMin).forEach(function(k){ minSum += effMin[k]; maxSum += effMax[k]; });
        r.effMinSum = minSum; r.effMaxSum = maxSum;
        if(minSum > 10000){
          err(null, 'Die wirksamen Mindestquoten ergeben ' + fmtPct(minSum, 2) + ' (Aktien-Mindestquote und Policy-Liquiditätsminimum eingerechnet) – mehr als 100 %, die Berechnung kann so keine Allokation bilden.', false);
          if(b.equity_minimum_bps > b.equity_min_bps && !r.fieldErrors.equity_minimum_bps) r.fieldErrors.equity_minimum_bps = 'Hebt die Summe der Minima über 100 %.';
        }
        if(maxSum < 10000){
          err(null, 'Die wirksamen Maxima ergeben nur ' + fmtPct(maxSum, 2) + ' (Policy-Obergrenzen Immobilien/Alternative eingerechnet) – weniger als 100 %, die Berechnung kann so keine Allokation bilden.', false);
        }
        if(b.equity_minimum_bps > b.equity_target_bps){
          r.hints.push('Aktien-Mindestquote ' + fmtPct(b.equity_minimum_bps, 2) + ' liegt über dem Aktien-Ziel ' + fmtPct(b.equity_target_bps, 2) + '; die Berechnung hebt das Aktien-Ziel an.');
        }
        var risky = 0;
        ADMIN_POLICY_BUCKETS.forEach(function(bk){ risky += b[bk.key+'_target_bps'] * ADMIN_POLICY_DEFAULT_RISKY_BPS[bk.key]; });
        risky = risky / 10000;
        r.riskyEstimateBps = risky;
        if(risky > b.max_risky_fraction_bps){
          r.hints.push('Richtwert: Der Zielmix hat mit Standard-Risikoanteilen etwa ' + fmtPct(risky, 1) + ' risikobehaftete Anlagen, das Risikobudget erlaubt ' + fmtPct(b.max_risky_fraction_bps, 1) + '. Die Berechnung weicht dann auf den Risikobudget-Fallback aus.');
        }
      }
    }
    if(!r.schemaValid) result.schemaValid = false;
    if(!r.valid) result.valid = false;
    result.rows.push(r);
    if(r.valid){
      var out = {score_from: row.score_from, score_to: row.score_to, profile_name: name};
      fields.forEach(function(f){ out[f.field] = r.bps[f.field]; });
      payload.push(out);
    }
  });
  // S6: lueckenlose Abdeckung 1..10 (HouseMatrixRowsReplace).
  var sorted = (rows || []).map(function(r){ return {f:Number(r.score_from), t:Number(r.score_to)}; }).sort(function(a, c){ return a.f - c.f; });
  var coverageOk = sorted.length > 0 && sorted[0].f === 1 && sorted[sorted.length-1].t === 10;
  for(var i = 1; coverageOk && i < sorted.length; i++){ if(sorted[i].f !== sorted[i-1].t + 1) coverageOk = false; }
  if(!coverageOk){
    result.valid = false; result.schemaValid = false;
    result.globalErrors.push('Die Zeilen müssen die Scores 1–10 lückenlos und ohne Überschneidung abdecken.');
  }
  result.payloadRows = result.valid ? payload : null;
  return result;
}

function adminRenderPolicyGrid(){
  var el = document.getElementById('admin-policy-grid');
  if(!el) return;
  var cell = 'padding:2px;border:1px solid var(--b1)';
  var inp = 'font-size:12px;width:46px;text-align:right;border:1px solid transparent;border-radius:2px';
  var html = '<table style="width:100%;border-collapse:collapse;font-size:12px"><thead><tr style="background:var(--bg2)">'
    + '<th style="padding:6px;border:1px solid var(--b1);text-align:left">Score</th>'
    + '<th style="padding:6px;border:1px solid var(--b1);text-align:left">Profil</th>';
  ADMIN_POLICY_BUCKETS.forEach(function(b){
    html += '<th colspan="3" style="padding:6px;border:1px solid var(--b1);text-align:center">'+b.label+'<br/><span style="font-size:12px;color:var(--n5);font-weight:normal">Min · Ziel · Max (%)</span></th>';
  });
  html += '<th style="padding:6px;border:1px solid var(--b1);text-align:right">Aktien-Mindestquote<br/><span style="font-size:12px;color:var(--n5);font-weight:normal">% (Eignung)</span></th>';
  html += '<th style="padding:6px;border:1px solid var(--b1);text-align:right">Risikobudget<br/><span style="font-size:12px;color:var(--n5);font-weight:normal">% risikobehaftet</span></th>';
  html += '</tr></thead><tbody>';
  function input(rowIdx, row, field, label, extra){
    var scoreTxt = 'Score ' + row.score_from + '–' + row.score_to;
    var bold = (field.indexOf('_target_bps') > 0 || field === 'max_risky_fraction_bps') ? ';font-weight:600' : '';
    return '<td style="'+cell+(extra||'')+'"><input class="fi pol-pct" data-row="'+rowIdx+'" data-field="'+field+'" type="text" inputmode="decimal" autocomplete="off"'
      + ' value="'+escapeHtml(adminPolicyFormatPercentInput(row[field]))+'"'
      + ' aria-label="'+escapeHtml(scoreTxt+' '+label+' in %')+'" aria-describedby="pol-row-status-'+rowIdx+'"'
      + ' style="'+inp+bold+'" oninput="adminPolicyValidateAll()"></td>';
  }
  adminPolicyState.rows.forEach(function(row, rowIdx){
    html += '<tr>'
      + '<td style="padding:4px;border:1px solid var(--b1);font-weight:600">'+row.score_from+'–'+row.score_to+'</td>'
      + '<td style="padding:4px;border:1px solid var(--b1)"><input class="fi pol-name" id="pol-name-'+rowIdx+'" data-row="'+rowIdx+'" data-field="profile_name" value="'+escapeHtml(row.profile_name)+'" maxlength="80" aria-label="Score '+row.score_from+'–'+row.score_to+' Profilname" aria-describedby="pol-row-status-'+rowIdx+'" style="font-size:12px;width:100%;border:1px solid transparent" oninput="adminPolicyValidateAll()"></td>';
    ADMIN_POLICY_BUCKETS.forEach(function(b){
      html += input(rowIdx, row, b.key+'_min_bps', b.label+' Minimum');
      html += input(rowIdx, row, b.key+'_target_bps', b.label+' Ziel', ';background:var(--bg)');
      html += input(rowIdx, row, b.key+'_max_bps', b.label+' Maximum');
    });
    html += input(rowIdx, row, 'equity_minimum_bps', 'Aktien-Mindestquote');
    html += input(rowIdx, row, 'max_risky_fraction_bps', 'Risikobudget');
    html += '</tr>';
    html += '<tr><td colspan="'+(2+ADMIN_POLICY_BUCKETS.length*3+2)+'" id="pol-row-status-'+rowIdx+'" aria-live="polite" style="padding:2px 6px;font-size:12px;color:var(--n5);border:none"></td></tr>';
  });
  html += '</tbody></table>';
  html += '<div id="admin-policy-grid-errors" style="font-size:12px;color:var(--neg);margin-top:6px"></div>';
  html += '<div style="font-size:12px;color:var(--n5);margin-top:6px">Eingabe in Prozent (z. B. 12.5 oder 12,5), höchstens zwei Nachkommastellen. Je Zeile müssen die Ziele 100 % ergeben und Minimum ≤ Ziel ≤ Maximum gelten.</div>';
  el.innerHTML = html;
  adminPolicyValidateAll();
}

// Liest die Eingaben aus dem Raster (Text, unveraendert) fuer den Validator.
function adminPolicyReadGridRows(){
  var fields = adminPolicyFieldList();
  return (adminPolicyState.rows || []).map(function(row, rowIdx){
    var values = {};
    fields.forEach(function(f){
      var input = document.querySelector('#admin-policy-grid input[data-row="'+rowIdx+'"][data-field="'+f.field+'"]');
      values[f.field] = input ? input.value : adminPolicyFormatPercentInput(row[f.field]);
    });
    var nameEl = document.getElementById('pol-name-'+rowIdx);
    return {score_from: row.score_from, score_to: row.score_to, profile_name: nameEl ? nameEl.value : row.profile_name, values: values};
  });
}

function adminPolicyValidateAll(){
  var result = computeAdminPolicyValidation(adminPolicyReadGridRows(), adminPolicyState.policy);
  adminPolicyState.validation = result;
  result.rows.forEach(function(r, rowIdx){
    var inputs = document.querySelectorAll('#admin-policy-grid input[data-row="'+rowIdx+'"][data-field]');
    Array.prototype.forEach.call(inputs || [], function(input){
      var field = input.getAttribute('data-field');
      var msg = r.fieldErrors[field] || '';
      if(input.classList) input.classList.toggle('is-invalid', !!msg);
      input.setAttribute('aria-invalid', msg ? 'true' : 'false');
      input.title = msg;
    });
    var statusEl = document.getElementById('pol-row-status-'+rowIdx);
    if(statusEl){
      var html = r.errors.map(function(m){ return '<div style="color:var(--neg)">⚠ '+escapeHtml(m)+'</div>'; }).join('')
        + r.hints.map(function(m){ return '<div style="color:var(--n6)">Hinweis: '+escapeHtml(m)+'</div>'; }).join('');
      if(!r.errors.length) html = '<div style="color:var(--pos)">✓ gültig · Summe Ziele '+escapeHtml(fmtPct(r.targetSum, 2))+'</div>' + html;
      statusEl.innerHTML = html;
    }
  });
  var globalEl = document.getElementById('admin-policy-grid-errors');
  if(globalEl) globalEl.innerHTML = result.globalErrors.map(function(m){ return '<div>⚠ '+escapeHtml(m)+'</div>'; }).join('');
  adminPolicyRefreshSaveState();
  return result;
}

// Kompatibilitaet: alte Aufrufer validieren immer das ganze Raster
// (Summen-/Abdeckungsregeln sind zeilenuebergreifend).
function adminPolicyValidateRow(){ return adminPolicyValidateAll(); }

function adminPolicyAllRowsValid(){
  var v = adminPolicyState.validation;
  return !!(v && v.valid);
}

function adminPolicyIsDirty(){
  var v = adminPolicyState.validation;
  if(!v || !v.valid) return true;
  return JSON.stringify(v.payloadRows) !== JSON.stringify(adminPolicyState.savedPayloadRows || null);
}

// Sperrt Speichern (aktive Policy: Versionstreue; sonst bis gueltig) und
// Aktivieren (solange ungueltig oder ungespeicherte Aenderungen bestehen --
// aktiviert wird der GESPEICHERTE Stand).
function adminPolicyRefreshSaveState(){
  var btn = document.getElementById('btn-policy-save');
  var act = document.getElementById('btn-policy-activate');
  var hint = document.getElementById('admin-policy-save-hint');
  var valid = adminPolicyAllRowsValid();
  var dirty = adminPolicyIsDirty();
  if(act){
    act.disabled = !valid || dirty;
    act.title = !valid ? 'Aktivieren gesperrt: Bänder ungültig.' : (dirty ? 'Erst speichern – aktiviert wird der gespeicherte Stand.' : '');
  }
  if(!btn) return;
  if(adminPolicyState.isCurrent){
    btn.disabled = true;
    btn.title = 'Aktive Policy kann nicht direkt überschrieben werden — erst klonen.';
    if(hint) hint.textContent = '';
    return;
  }
  btn.disabled = !valid;
  btn.title = valid ? '' : 'Speichern gesperrt: Bänder noch nicht gültig.';
  if(hint) hint.textContent = valid ? (dirty ? 'Ungespeicherte Änderungen – vor dem Aktivieren speichern.' : '') : '⚠ Speichern gesperrt, bis alle markierten Felder gültig sind.';
}

async function adminPolicySaveRows(){
  // Redesign 2026-06-10: Integritaets-Guards (Defense-in-depth zum disabled-Button).
  if(adminPolicyState.isCurrent){
    try { if(window.showAppError) showAppError('Aktive Policy kann nicht direkt überschrieben werden — bitte zuerst klonen.'); } catch(e){}
    return;
  }
  var validation = adminPolicyValidateAll();
  if(!validation.valid){
    var stInvalid = document.getElementById('admin-policy-status');
    if(stInvalid){ stInvalid.textContent = '⚠ Speichern gesperrt: bitte die markierten Felder korrigieren.'; stInvalid.style.color='var(--neg)'; }
    return;
  }
  var status = document.getElementById('admin-policy-status');
  if(status){ status.textContent = 'Speichert...'; status.style.color='var(--n5)'; }
  // Request in bps (exakt aus der Prozent-Eingabe, s. adminPolicyParsePercentInput).
  var payload = { rows: validation.payloadRows };
  try {
    await API.put('/admin/optimizer-policies/' + encodeURIComponent(adminPolicyState.selectedId) + '/house-matrix', payload);
    if(status){ status.textContent = '✓ Bänder gespeichert.'; status.style.color='var(--pos)'; }
    try { if(window.showAppSuccess) showAppSuccess('House-Matrix gespeichert'); } catch(e){}
    adminPolicyOpen(adminPolicyState.selectedId);
  } catch(e){
    if(status){ status.textContent = '⚠ Speichern fehlgeschlagen: ' + (e && (e.detail||e.message) || '?'); status.style.color='var(--neg)'; }
  }
}

async function adminPolicyActivate(){
  if(!adminPolicyState.selectedId) return;
  if(!(await adminConfirmRisk('Policy als aktiv setzen?', 'Die bisher aktive Policy wird auf historic gesetzt. Mandate behalten ihre TargetAllocation-Snapshots — aber neue Strategien nutzen dann diese Policy.'))) return;
  var status = document.getElementById('admin-policy-status');
  try {
    await API.post('/admin/optimizer-policies/' + encodeURIComponent(adminPolicyState.selectedId) + '/activate', {});
    if(status){ status.textContent = '✓ Aktiviert.'; status.style.color='var(--pos)'; }
    try { if(window.showAppSuccess) showAppSuccess('Policy aktiviert'); } catch(e){}
    await adminLoadPolicies(true);
    adminPolicyOpen(adminPolicyState.selectedId);
  } catch(e){
    if(status){ status.textContent = '⚠ Aktivierung fehlgeschlagen: ' + (e && (e.detail||e.message) || '?'); status.style.color='var(--neg)'; }
  }
}

// ====================================================================
// Sprint U-P14 (2026-05-20): Depot-Check Frontend
// ====================================================================
function dcFmtPct(bps){ return fmtPct(Number(bps||0),1); }
function dcFmtCHF(rappen){ return formatRappen(rappen); }
// AA-UX-COLORS-001: Klassen-Tokens (CSS-Variablen, folgen dem Theme). Die
// generische Reihe (Waehrungen/Regionen) nutzt dieselben Tokens plus Gold-/
// Navy-Toene -- bewusst ohne Gruen (Gruen = "besser als IST") und ohne Rot.
var DC_BUCKET_COLORS = {
  equities: 'var(--ac-eq)', bonds: 'var(--ac-bd)', real_estate: 'var(--ac-re)',
  alternatives: 'var(--ac-alt)', liquidity: 'var(--ac-liq)',
};
var DC_GENERIC_COLORS = ['var(--ac-eq)','var(--ac-bd)','var(--ac-re)','var(--ac-alt)','var(--ac-liq)','var(--ac-oth)','var(--n4)','var(--g5)','var(--n2)','var(--g3)'];

// H-218 C-G1-14 / Bug-#6 (2026-06-07): Reporting-URL OHNE Token (Backend-Mount /reporting). Electron oeffnet sie im abgeschotteten
// Fenster (Token bleibt im Main-Prozess), der Browser holt ihn per Nachricht vom
// Opener (subapp-handoff.js); aresOpenSubApp oeffnet. API ist ein top-level const.
async function resolveReportingAppUrl(path){
  var apiBase = 'http://127.0.0.1:8000';
  try { if (typeof API !== 'undefined' && API && typeof API.baseUrl === 'function') apiBase = await API.baseUrl(); } catch(e) {}
  return String(apiBase).replace(/\/$/, '') + '/reporting' + path;
}

async function openReportingApp(){
  var mid = typeof getActiveMandateId==='function' ? getActiveMandateId() : null;
  if(!mid){
    if(window.showAppError) showAppError('Bitte zuerst ein Mandat öffnen.');
    else uiAlert({level:'error',message:'Bitte zuerst ein Mandat öffnen.'});
    return;
  }
  var path = '/mandates/' + encodeURIComponent(mid) + '/report';
  var url = await resolveReportingAppUrl(path);
  aresOpenSubApp(url);
}

// O-1 (CIO-Entscheid): Der Risikoprofil-Editor (Beta) ist gesperrt. Er wich
// vom Standard-Fragebogen ab (Texte, Fragen 6/7, pauschale Antworten). Erfasst
// wird nur im Standard-Fragebogen dieser Seite; der Server lehnt Fremdprofile ab.
async function openProfilingEditor(){
  uiAlert({level:'error',message:'Der Risikoprofil-Editor (Beta) ist gesperrt. Bitte das Risikoprofil im Standard-Fragebogen erfassen.'});
}

// Track #64 / ADR-008 Track 2: Migration Goal-Wizard.
// Oeffnet den neuen React-Ziele-Editor (Track #64) in einem neuen Browser-Tab
// statt des Inline-HTML-Ziel-Wizards. Ruft exakt dieselben Backend-Endpunkte
// auf wie das Inline-Ziele-Modal (GET/POST/PUT/DELETE /mandates/{id}/goals) --
// keine Fachlogik-Aenderung, nur die Praesentationsschicht wandert.
// Uebergangs-Strategie gemaess ADR-008 Track 2: die Inline-Ziele-Erfassung
// (Modal "m-nz") bleibt vorerst aktiv (Zwei-Stack-Betrieb).
async function openGoalsEditor(){
  var mid = typeof getActiveMandateId==='function' ? getActiveMandateId() : null;
  if(!mid){
    if(window.showAppError) showAppError('Bitte zuerst ein Mandat öffnen.');
    else uiAlert({level:'error',message:'Bitte zuerst ein Mandat öffnen.'});
    return;
  }
  var path = '/mandates/' + encodeURIComponent(mid) + '/goals-editor';
  var url = await resolveReportingAppUrl(path);
  aresOpenSubApp(url);
}

// Roadmap #68 / ADR-008 Track 2: Migration Cashflow-Workflow.
// Oeffnet den neuen React-Cashflow-Editor (haengt am KUNDEN, nicht am Mandat)
// in einem neuen Browser-Tab statt des Inline-HTML-Workflows. Der Editor ruft
// exakt dieselben Backend-Endpunkte auf wie der Inline-Workflow
// (/clients/{id}/cashflows, /clients/{id}/cashflows-derived) --
// keine Fachlogik-Aenderung, nur die Praesentationsschicht wandert.
// Uebergangs-Strategie gemaess ADR-008 Track 2: der Inline-Workflow bleibt
// vorerst aktiv (Zwei-Stack-Betrieb), bis die React-Seite im Alltag erprobt ist.
async function openCashflowEditor(){
  var cid = typeof getActiveClientId==='function' ? getActiveClientId() : null;
  if(!cid){
    if(window.showAppError) showAppError('Bitte zuerst einen Kunden öffnen.');
    else uiAlert({level:'error',message:'Bitte zuerst einen Kunden öffnen.'});
    return;
  }
  var path = '/clients/' + encodeURIComponent(cid) + '/cashflow-editor';
  var url = await resolveReportingAppUrl(path);
  aresOpenSubApp(url);
}

// BAND-EDITOR-SINGLE-001 (UX-Audit Befund 15): es gibt genau EINEN
// Bandbreiten-Editor -- das Modal "Soll-Quoten & Bandbreiten" (Prozent,
// Live-Validierung). Der zweite Einstieg (React-Editor in Basispunkten) ist
// aus der Asset-Allokation entfernt; Altaufrufe landen im selben Editor.
async function openAllocationEditor(){
  return openAllocationEngineModal();
}

// ADR-008 Track 2 / Roadmap #65: Migration Mandate-Edit.
// Oeffnet den neuen React-Mandate-Editor in einem neuen Browser-Tab statt des
// Inline-HTML-Mandate-Settings-Modals. Der Editor ruft exakt dieselben
// Backend-Endpunkte auf wie openMandateSettingsModal()/saveMandateSettings()
// (GET/PUT /mandates/{id}) -- keine Fachlogik-Aenderung, nur die
// Praesentationsschicht wandert. Uebergangs-Strategie gemaess ADR-008 Track 2:
// das Inline-Mandate-Settings-Modal bleibt vorerst aktiv (Zwei-Stack-Betrieb).
async function openMandateEditor(){
  var mid = typeof getActiveMandateId==='function' ? getActiveMandateId() : null;
  if(!mid){
    if(window.showAppError) showAppError('Bitte zuerst ein Mandat öffnen.');
    else uiAlert({level:'error',message:'Bitte zuerst ein Mandat öffnen.'});
    return;
  }
  var path = '/mandates/' + encodeURIComponent(mid) + '/mandate-editor';
  var url = await resolveReportingAppUrl(path);
  aresOpenSubApp(url);
}

// Roadmap #66 / ADR-008 Track 2: Migration Kunden-CRM.
// Oeffnet den neuen React-CRM-Editor (Suche/Filter/Stammdaten-Bearbeitung,
// Track #66) in einem neuen Browser-Tab. Der Editor ruft dieselben
// Backend-Endpunkte auf wie das Stammdaten-Modul (GET/PUT /clients) --
// keine Fachlogik-Aenderung, nur die Praesentationsschicht wandert.
// Uebergangs-Strategie gemaess ADR-008 Track 2: die Sidebar-Kundenliste
// und das Stammdaten-Modal bleiben vorerst aktiv (Zwei-Stack-Betrieb).
async function openCrmEditor(){
  var path = '/crm-editor';
  var url = await resolveReportingAppUrl(path);
  aresOpenSubApp(url);
}

// Per-Client-Variante: oeffnet den React-CRM-Editor direkt mit dem aktuell
// aktiven Kunden vorselektiert (Deep-Link, analog getActiveMandateId() bei
// openGoalsEditor()).
async function openCrmEditorForClient(){
  var cid = typeof getActiveClientId==='function' ? getActiveClientId() : null;
  if(!cid){
    if(window.showAppError) showAppError('Bitte zuerst einen Kunden öffnen.');
    else uiAlert({level:'error',message:'Bitte zuerst einen Kunden öffnen.'});
    return;
  }
  var path = '/clients/' + encodeURIComponent(cid) + '/crm-editor';
  var url = await resolveReportingAppUrl(path);
  aresOpenSubApp(url);
}

// Roadmap #54 / ADR-008 Track 2: Migration Vermoegenszufluesse-Editor.
// Oeffnet den neuen React-Editor (WealthInflowEditor) in einem neuen Browser-
// Tab statt des Inline-CRUD-Modals. Ruft dieselben Backend-Endpunkte auf wie
// das Inline-CRUD (GET/POST /clients/{id}/wealth-inflows, PUT/DELETE
// /wealth-inflows/{id}) -- keine Fachlogik-Aenderung. Adressiert per
// Client-ID (nicht Mandats-ID), weil die Route am Kunden haengt.
async function openWealthInflowEditor(){
  var cid = typeof getActiveClientId==='function' ? getActiveClientId() : null;
  if(!cid){
    if(window.showAppError) showAppError('Bitte zuerst einen Kunden öffnen.');
    else uiAlert({level:'error',message:'Bitte zuerst einen Kunden öffnen.'});
    return;
  }
  var path = '/clients/' + encodeURIComponent(cid) + '/wealth-inflows-editor';
  var url = await resolveReportingAppUrl(path);
  aresOpenSubApp(url);
}

// ============================================================================
// Bug-#13a (2026-06-07): Beratungsprotokoll-Baustein-Bibliothek
// ============================================================================
// Modal-Flow:
// 1. openBausteineModal: laedt Bibliothek + aktuelle Mandate-Selektion
// 2. renderBausteineList: rendert Checkboxen + Edit/Delete-Buttons
// 3. createBausteinFromModal / saveMandateBausteinSelection: CRUD-Aktionen
// ----------------------------------------------------------------------------
var _bausteineCache={library:[], selection:[]};

// ============================================================================
// FIDLEG Art. 8/9 (2026-06-08): Ex-ante Kostenausweis
// ============================================================================
// Modal-Flow:
// 1. openCostDisclosureModal -> GET /mandates/{mid}/cost-disclosure/ex-ante
// 2. renderCostDisclosure: Summary, Warnings, Cost-Items
// 3. downloadCostDisclosurePdf: oeffnet PDF in neuem Tab + auto-flagt
//    cost_disclosure_given=1 im AdvisoryLog (FIDLEG-Audit-Trail).
// ----------------------------------------------------------------------------
var _costDisclosureLastPayload=null;

async function openCostDisclosureModal(){
  var mid=typeof getActiveMandateId==='function'?getActiveMandateId():null;
  if(!mid){
    if(window.showAppError) showAppError('Bitte zuerst ein Mandat öffnen.');
    else uiAlert({level:'error',message:'Bitte zuerst ein Mandat öffnen.'});
    return;
  }
  om('m-cost-disclosure');
  var status=document.getElementById('cd-status');
  var content=document.getElementById('cd-content');
  if(status){ status.textContent='Lade Kostenausweis...'; status.style.color='var(--n5)'; }
  if(content) content.style.display='none';
  try{
    var data=await API.get('/mandates/'+encodeURIComponent(mid)+'/cost-disclosure/ex-ante');
    _costDisclosureLastPayload=data;
    renderCostDisclosure(data);
    if(content) content.style.display='';
    // COST-SNAPSHOT-BINDING-001: ungueltiger eingefrorener Kostennachweis
    // (fremder Lauf, unbekannte Schema-Version, Hash-Bruch) ist ein
    // ausgewiesener Fehler -- nicht "noch keine Empfehlung"; PDF gesperrt.
    var evidenceBlocked=!!(data&&data.evidence_status==='blocked');
    var pdfBtn=document.getElementById('cd-pdf-btn');
    if(pdfBtn) pdfBtn.disabled=evidenceBlocked;
    if(status){
      if(evidenceBlocked){
        status.textContent='Kostennachweis ungültig ('+String(data.evidence_error||'unbekannt')+') — der freigegebene Kostenausweis lässt sich nicht belegen. Strategie neu berechnen und finalisieren.';
        status.style.color='var(--neg)';
      }else if(data&&data.data_pending){
        status.textContent='Noch keine Empfehlung — bitte Portfolio zuerst generieren.';
        status.style.color='var(--warn)';
      }else{
        status.textContent='FIDLEG Art. 8/9 Ex-ante-Kostenausweis für dieses Mandat.';
        status.style.color='var(--n5)';
      }
    }
  }catch(e){
    if(status){
      status.textContent='Fehler: '+(e&&(e.detail||e.message)||'Kostenausweis konnte nicht geladen werden');
      status.style.color='var(--neg)';
    }
  }
}

function renderCostDisclosure(data){
  if(!data) data={data_pending:true, cost_items:[], totals:{}, warnings:[]}; if(typeof renderCostRetrocessions==='function') renderCostRetrocessions(data); // P1 Retro je Produkt
  var totals=data.totals||{};
  // CERT-COST-PUBLICATION-001 (COST-RENDER-SEMANTICS-001): die Mandats-
  // Waehrung kommt IMMER aus dem Backend-Payload (services.cost_disclosure
  // leitet sie aus mandate.base_currency ab) -- niemals hartkodiert, sonst
  // zeigt ein EUR-/USD-Mandat faelschlich "CHF" an.
  var currency=String(data.currency||'').toUpperCase().trim();  // G7 N4: unbekannt -> Betraege "—"
  var summary=document.getElementById('cd-summary');
  if(summary){
    var tiles=[
      ['Anlagebasis', _formatRappenChf(data.advisory_wealth_rappen, currency)],
      ['Einmalig', _formatRappenChf(totals.one_time_rappen, currency)],
      ['Laufend p.a.', _formatRappenChf(totals.annual_rappen, currency)],
      ['Erstes Jahr', _formatRappenChf(totals.first_year_rappen, currency)],
    ];
    summary.innerHTML=tiles.map(function(t){
      return '<div style="background:var(--bg);border:1px solid var(--b1);border-radius:var(--r);padding:10px 12px">'
        +'<div style="font-size:12px;font-weight:600;letter-spacing:0.08em;text-transform:uppercase;color:var(--n5);margin-bottom:5px">'+escapeHtml(t[0])+'</div>'
        +'<div style="font-family:var(--f-d);font-size:16px;color:var(--n8)">'+escapeHtml(t[1])+'</div>'
        +'</div>';
    }).join('');
  }
  var warningsBox=document.getElementById('cd-warnings');
  if(warningsBox){
    var warnings=Array.isArray(data.warnings)?data.warnings.filter(Boolean):[];
    if(warnings.length){
      warningsBox.style.display='';
      warningsBox.innerHTML='<div style="font-weight:600;margin-bottom:4px">Annahmen und Datenqualität</div>'
        +'<ul style="margin:0;padding-left:18px;line-height:1.5">'
        +warnings.map(function(w){return '<li>'+escapeHtml(String(w))+'</li>';}).join('')
        +'</ul>';
    }else{
      warningsBox.style.display='none';
      warningsBox.innerHTML='';
    }
  }
  var items=document.getElementById('cd-items');
  if(items){
    var rows=Array.isArray(data.cost_items)?data.cost_items:[];
    if(data.evidence_status==='blocked'){
      items.innerHTML='<div style="font-size:12px;color:var(--neg);padding:14px;text-align:center;border:1px solid var(--neg);border-radius:var(--r)">Kostennachweis ungültig ('+escapeHtml(String(data.evidence_error||'unbekannt'))+') — keine Zahlen ausweisbar.</div>';
    }else if(!rows.length){
      items.innerHTML='<div style="font-size:12px;color:var(--n4);padding:14px;text-align:center;border:1px dashed var(--b1);border-radius:var(--r)">Noch keine Kostenposten ausweisbar.</div>';
    }else{
      items.innerHTML='<div style="border:1px solid var(--b1);border-radius:var(--r);overflow:hidden">'
        +'<div style="display:grid;grid-template-columns:1.6fr 90px 90px 110px 1fr;gap:8px;padding:8px 10px;background:var(--bg);font-size:12px;font-weight:600;text-transform:uppercase;letter-spacing:0.06em;color:var(--n5);border-bottom:1px solid var(--b1)">'
        +'<div>Kostenart</div><div style="text-align:right">Turnus</div><div style="text-align:right">Satz</div><div style="text-align:right">Betrag</div><div>Basis</div></div>'
        +rows.map(function(item){
          var label=String(item.label||item.category||'Kosten');
          if(item.is_estimate) label+=' *';
          // COST-RENDER-SEMANTICS-001 (2/4): rate_bps=null (z.B. eine
          // absolute, nicht-prozentuale Retrozession) ist KEIN offengelegter
          // 0.00%-Satz -- Number(null||0) wuerde das faelschlich behaupten.
          var rate=(item.rate_bps==null)?'—':fmtPct(Number(item.rate_bps),2);
          var amount=_formatRappenChf(item.amount_rappen, currency);
          // COST-RENDER-SEMANTICS-001 (3/4): Turnus ist ein vom Backend
          // bereits lokalisierter Text (einmalig/jaehrlich/monatlich/
          // quartalsweise/"nicht erfasst") -- nicht blind auf 'p.a.'
          // zusammenfalten, sonst behauptet die UI eine jaehrliche
          // Wiederkehr fuer monatliche/unbekannte Kosten.
          var freq=String(item.frequency||'').trim()||'nicht erfasst';
          return '<div style="display:grid;grid-template-columns:1.6fr 90px 90px 110px 1fr;gap:8px;padding:9px 10px;border-bottom:1px solid var(--b1);font-size:12px;align-items:center">'
            +'<div style="color:var(--n8)">'+escapeHtml(label)+'</div>'
            +'<div style="text-align:right;color:var(--n6)">'+escapeHtml(freq)+'</div>'
            +'<div style="text-align:right;font-family:var(--f-d);color:var(--n8)">'+escapeHtml(rate)+'</div>'
            +'<div style="text-align:right;font-family:var(--f-d);font-weight:600;color:var(--n8)">'+escapeHtml(amount)+'</div>'
            +'<div style="font-size:12px;color:var(--n5)">'+escapeHtml(String(item.basis_label||'—'))+'</div>'
            +'</div>';
        }).join('')
        +'</div>';
    }
  }
}

// CERT-COST-PUBLICATION-001 (COST-DELIVERY-EVIDENCE-001, 2026-10-09): rief (Details: Git-Historie)
async function downloadCostDisclosurePdf(){
  var mid=typeof getActiveMandateId==='function'?getActiveMandateId():null;
  if(!mid)return;
  var btn=document.getElementById('cd-pdf-btn');
  if(btn){ btn.disabled=true; btn.textContent='Wird vorbereitet...'; }
  try{
    // PDF im Backend rendern und lokal speichern/herunterladen -- ABGEWARTET,
    // damit der Audit-Eintrag unten nur bei bestaetigtem Erfolg erzeugt wird.
    var outcome;
    if(typeof downloadServerPdf==='function'){
      outcome=await downloadServerPdf('cost-disclosure');
    }else{
      var apiBase=(window.API&&typeof window.API.baseUrl==='function')?await window.API.baseUrl():'http://127.0.0.1:8000';
      var url=String(apiBase).replace(/\/$/, '')+'/mandates/'+encodeURIComponent(mid)+'/reports/cost-disclosure.pdf';
      window.open(url,'_blank','noopener');
      outcome={status:'saved', byte_sha256:null};
    }
    if(!outcome||outcome.status!=='saved'){
      // Kein bestaetigter Download (abgebrochen/fehlgeschlagen) -> kein
      // Audit-Claim. Erfunden-freie Fehlerbehandlung statt eines
      // ungedeckten "ausgehaendigt"-Eintrags.
      return;
    }
    // Audit-Auto-Flag: cost_disclosure_given=1 im AdvisoryLog (FINMA U-2.1).
    // Pflichtfelder gemaess AdvisoryLogCreate-Schema, kein Crash bei fehlendem
    // Submit (auto-flag ist non-blocking fuer den User-Flow).
    try{
      var nowIso=(new Date()).toISOString();
      await API.post('/mandates/'+encodeURIComponent(mid)+'/advisory-log',{
        entry_type: 'Sonstiges',
        title: 'FIDLEG Ex-ante Kostenausweis lokal gespeichert',
        description: 'Der voraussichtliche Kostenausweis nach FIDLEG Art. 8/9 wurde als PDF lokal gespeichert (bestätigter Download). Dies allein belegt noch KEINE Präsentation oder Zustellung an den Kunden.'+(outcome.byte_sha256?' SHA-256 der gespeicherten PDF-Datei: '+outcome.byte_sha256+'.':''),
        entry_datetime: nowIso,
        duration_minutes: 1,
        communication_channel: 'persoenlich',
        topics: ['Ex-ante Kostenausweis'],
        risk_warnings_given: [],
        cost_disclosure_given: true,
        conflict_disclosure_ids: [],
      });
    }catch(logErr){
      // Audit-Eintrag scheitert nicht den User-Flow, aber wir loggen lokal.
      console.warn('[cost-disclosure] Audit-Auto-Flag fehlgeschlagen:', logErr);
    }
  }finally{
    if(btn){ btn.disabled=false; btn.textContent='Als PDF drucken'; }
  }
}

// CERT-COST-PUBLICATION-001 (COST-RENDER-SEMANTICS-001, 2026-10-09): nahm
// bisher NUR `rappen` entgegen und praefixierte jeden Betrag unabhaengig von
// payload.currency hartkodiert mit "CHF " -- ein EUR-/USD-Mandat zeigte
// damit einen falsch beschrifteten Betrag. `currency` ist jetzt Pflicht-
// Parameter aller Aufrufer in renderCostDisclosure(); ohne Waehrung "—" (G7 N4).
function _formatRappenChf(rappen, currency){
  var c=String(currency||'').toUpperCase().trim();
  return c?AresRounding.formatStoredAmount(Number(rappen||0),c,0,{typography:'screen'}):'—';
}

async function openBausteineModal(){
  var mid=typeof getActiveMandateId==='function'?getActiveMandateId():null;
  if(!mid){
    if(window.showAppError) showAppError('Bitte zuerst ein Mandat öffnen.');
    else uiAlert({level:'error',message:'Bitte zuerst ein Mandat öffnen.'});
    return;
  }
  om('m-bausteine');
  var status=document.getElementById('bausteine-status');
  if(status){ status.textContent='Lade Bausteine...'; status.style.color='var(--n5)'; }
  try{
    var lib=await API.get('/protocol-bausteine');
    var sel=await API.get('/mandates/'+encodeURIComponent(mid)+'/protocol-bausteine');
    _bausteineCache.library=Array.isArray(lib)?lib:[];
    _bausteineCache.selection=Array.isArray(sel)?sel:[];
    renderBausteineList();
    if(status){
      var n=_bausteineCache.library.length;
      var picked=_bausteineCache.selection.length;
      status.textContent=n+' Baustein(e) in Bibliothek, '+picked+' für dieses Mandat ausgewählt.';
      status.style.color='var(--n5)';
    }
  }catch(e){
    if(status){ status.textContent='Fehler: '+(e&&(e.detail||e.message)||'Bausteine konnten nicht geladen werden'); status.style.color='var(--neg)'; }
  }
}

function renderBausteineList(){
  var box=document.getElementById('bausteine-list');
  if(!box)return;
  var selectedIds={};
  _bausteineCache.selection.forEach(function(s){ selectedIds[s.baustein_id]=s; });
  var lib=_bausteineCache.library.slice().sort(function(a,b){
    return (a.category||'zzz').localeCompare(b.category||'zzz') || a.sort_order-b.sort_order || a.title.localeCompare(b.title);
  });
  if(!lib.length){
    box.innerHTML='<div style="font-size:12px;color:var(--n4);padding:10px;text-align:center">Noch keine Bausteine. Erfassen Sie unten Ihren ersten Baustein.</div>';
    return;
  }
  box.innerHTML=lib.map(function(b){
    var isGlobal=!b.advisor_id;
    var isSelected=!!selectedIds[b.id];
    var globalTag=isGlobal?' <span style="font-size:10px;color:var(--n4)">(global)</span>':'';
    var catTag=b.category?' <span class="tag tn" style="font-size:10px">'+escapeHtml(b.category)+'</span>':'';
    return '<div style="display:flex;gap:8px;align-items:flex-start;border:1px solid var(--b1);border-radius:6px;padding:8px 10px;margin-bottom:6px" data-baustein-id="'+escapeHtml(b.id)+'">'
      +'<input type="checkbox" '+(isSelected?'checked':'')+' onchange="toggleBausteinSelection(\''+escapeHtml(b.id)+'\',this.checked)" style="margin-top:3px">'
      +'<div style="flex:1">'
        +'<div style="font-size:11px;font-weight:600;color:var(--n8)">'+escapeHtml(b.title)+catTag+globalTag+'</div>'
        +'<div style="font-size:12px;color:var(--n6);margin-top:3px;white-space:pre-wrap;max-height:60px;overflow:hidden">'+escapeHtml(b.content_md||'')+'</div>'
      +'</div>'
      +(isGlobal?'':'<button class="btn-ico d" title="Löschen" onclick="deleteBausteinFromModal(\''+escapeHtml(b.id)+'\')" style="margin-left:4px">&#x2715;</button>')
      +'</div>';
  }).join('');
}

function toggleBausteinSelection(bausteinId,checked){
  var sel=_bausteineCache.selection.filter(function(s){return s.baustein_id!==bausteinId;});
  if(checked){
    sel.push({baustein_id:bausteinId, sort_order:sel.length, custom_override_md:null});
  }
  _bausteineCache.selection=sel;
}

async function createBausteinFromModal(){
  var titleEl=document.getElementById('baustein-new-title');
  var catEl=document.getElementById('baustein-new-category');
  var contentEl=document.getElementById('baustein-new-content');
  var title=(titleEl&&titleEl.value||'').trim();
  if(!title){
    if(window.showAppError) showAppError('Bitte einen Titel angeben.');
    else uiAlert({level:'error',message:'Bitte einen Titel angeben.'});
    return;
  }
  try{
    var payload={title:title, content_md:(contentEl&&contentEl.value)||'', category:(catEl&&catEl.value||'').trim()||null, sort_order:0};
    var created=await API.post('/protocol-bausteine', payload);
    _bausteineCache.library.push(created);
    if(titleEl)titleEl.value='';
    if(catEl)catEl.value='';
    if(contentEl)contentEl.value='';
    renderBausteineList();
  }catch(e){
    if(window.showAppError) showAppError('Speichern fehlgeschlagen: '+(e&&(e.detail||e.message)||''));
  }
}

async function deleteBausteinFromModal(bausteinId){
  if(!(await uiConfirm('Baustein wirklich löschen?')))return;
  try{
    await API.del('/protocol-bausteine/'+encodeURIComponent(bausteinId));
    _bausteineCache.library=_bausteineCache.library.filter(function(b){return b.id!==bausteinId;});
    _bausteineCache.selection=_bausteineCache.selection.filter(function(s){return s.baustein_id!==bausteinId;});
    renderBausteineList();
  }catch(e){
    if(window.showAppError) showAppError('Löschen fehlgeschlagen: '+(e&&(e.detail||e.message)||''));
  }
}

async function saveMandateBausteinSelection(){
  var mid=typeof getActiveMandateId==='function'?getActiveMandateId():null;
  if(!mid)return;
  var btn=document.getElementById('baustein-save-selection-btn');
  if(btn){ btn.disabled=true; btn.textContent='Speichern...'; }
  try{
    var items=_bausteineCache.selection.map(function(s,i){
      return {baustein_id:s.baustein_id, sort_order:i, custom_override_md:s.custom_override_md||null};
    });
    await API.put('/mandates/'+encodeURIComponent(mid)+'/protocol-bausteine', {selections:items});
    cm('m-bausteine');
  }catch(e){
    if(window.showAppError) showAppError('Speichern der Auswahl fehlgeschlagen: '+(e&&(e.detail||e.message)||''));
  }finally{
    if(btn){ btn.disabled=false; btn.textContent='Auswahl speichern'; }
  }
}

async function openDepotCheck(){
  var mid = typeof getActiveMandateId==='function' ? getActiveMandateId() : null;
  if(!mid){
    if(window.showAppError) showAppError('Bitte zuerst ein Mandat öffnen.');
    else uiAlert({level:'error',message:'Bitte zuerst ein Mandat öffnen.'});
    return;
  }
  om('m-dc');
  var statusEl = document.getElementById('dc-status');
  var contentEl = document.getElementById('dc-content');
  if(statusEl){ statusEl.textContent = 'Lädt Depot-Check...'; statusEl.style.color='var(--n5)'; }
  if(contentEl) contentEl.style.display = 'none';
  try {
    var data = await API.get('/mandates/' + encodeURIComponent(mid) + '/depot-check');
    // Stress-Replays parallel laden (Sprint U-P13)
    var stress = null;
    try { stress = await API.get('/mandates/' + encodeURIComponent(mid) + '/backtest/stress-replays'); }
    catch(e){ /* Endpoint optional */ }
    dcRender(data, stress);
    if(statusEl){
      statusEl.textContent = 'Beratungsvermögen: ' + ((typeof wealthBlockText==='function'&&wealthBlockText(data))||(data.total_advisory_wealth_rappen==null?'Umrechnung offen':dcFmtCHF(data.total_advisory_wealth_rappen))) + (data.warnings && data.warnings.length ? ' · ' + data.warnings.length + ' Hinweis(e)' : ' · alles OK');
      statusEl.style.color = (data.warnings && data.warnings.length) ? 'var(--neg)' : 'var(--pos)';
    }
    if(contentEl) contentEl.style.display = '';
  } catch(e){
    if(statusEl){
      statusEl.textContent = '⚠ ' + (e && (e.detail||e.message) || 'Konnte Depot-Check nicht laden');
      statusEl.style.color = 'var(--neg)';
    }
  }
}

function dcRender(data, stress){
  dcRenderBucketDrift(data.buckets || {}, data);
  dcRenderExposureList('dc-country-list', data.country_exposure_bps || {});
  dcRenderExposureList('dc-sector-list', data.sector_exposure_bps || {});
  dcRenderExposureList('dc-currency-list', data.currency_exposure_bps || {});
  // HHI-Anzeigen
  var hhi = data.concentration_hhi || {};
  document.getElementById('dc-country-hhi').textContent = 'HHI ' + (hhi.country || 0) + (hhi.country > 5000 ? ' ⚠ hoch' : (hhi.country > 2500 ? ' · mittel' : ' · gering'));
  document.getElementById('dc-sector-hhi').textContent = 'HHI ' + (hhi.sector || 0) + (hhi.sector > 2500 ? ' ⚠ hoch' : ' · gering');
  document.getElementById('dc-currency-hhi').textContent = 'HHI ' + (hhi.currency || 0);

  // Fund-Charakteristika
  var fc = data.fund_characteristics || {};
  document.getElementById('dc-fc-ter').textContent = fc.weighted_ter_bps ? fmtPct(fc.weighted_ter_bps,2)  : '—';
  document.getElementById('dc-fc-duration').textContent = fc.weighted_duration_years_x10 ? fmtNumber(fc.weighted_duration_years_x10/10,1) + ' J' : '—';
  document.getElementById('dc-fc-esg').textContent = fc.weighted_esg_score_x10 ? fmtNumber(fc.weighted_esg_score_x10/10,1) + ' / 100' : '—';
  document.getElementById('dc-fc-hhi').textContent = hhi.top_positions || 0;

  dcRenderTopPositions(data.top_positions || []);
  dcRenderLiquidity(data.liquidity_profile || {});
  dcRenderStressReplays(stress);
  dcRenderWarnings(data.warnings || []);
}

function dcRenderBucketDrift(buckets, data){
  // STALE-ALLOCATION-HIDE-TARGETS-001 (CIO-Entscheid): veraltete Soll-Allokation ->
  // keine alten Zielzahlen (SOLL/Drift/Band/Status), nur IST + Hinweis "neu berechnen".
  if(data && data.soll_ausgeblendet){
    var reason = data.target_allocation_inputs_stale
      ? 'Vermögen, Cashflows oder Ziele haben sich seit der Berechnung geändert.'
      : 'Sie basiert auf einem früheren, nicht mehr aktuellen Risikoprofil.';
    var hidden = '<div id="dc-soll-hidden" role="alert" style="border:1px solid var(--neg);padding:8px 10px;margin-bottom:8px;font-size:12px">'
      + '<div style="color:var(--neg);font-weight:600">Soll-Allokation veraltet &ndash; Strategie neu berechnen.</div>'
      + '<div style="color:var(--n6);margin-top:2px">' + escapeHtml(reason) + ' Zielgewichte, Drift und Toleranzbänder werden bis zur Neuberechnung nicht angezeigt.</div></div>'
      + '<table style="width:100%;border-collapse:collapse;font-size:12px"><thead><tr style="background:var(--bg2)"><th style="padding:5px;text-align:left;border:1px solid var(--b1)">Bucket</th><th style="padding:5px;text-align:right;border:1px solid var(--b1)">IST</th></tr></thead><tbody>';
    ['equities','bonds','real_estate','alternatives','liquidity'].forEach(function(key){
      var hb = buckets[key] || {};
      var hcolor = DC_BUCKET_COLORS[key] || 'var(--ac-oth)';
      hidden += '<tr><td style="padding:4px 6px;border:1px solid var(--b1)"><span style="display:inline-block;width:8px;height:8px;background:'+hcolor+';border-radius:50%;margin-right:6px"></span>' + escapeHtml(hb.label || key) + '</td>'
        + '<td style="padding:4px 6px;border:1px solid var(--b1);text-align:right;font-weight:600">' + fmtPct(hb.ist_bps || 0, 1) + '</td></tr>';
    });
    hidden += '</tbody></table>';
    document.getElementById('dc-bucket-drift').innerHTML = hidden;
    return;
  }
  var html = '<table style="width:100%;border-collapse:collapse;font-size:12px">'
    + '<thead><tr style="background:var(--bg2)"><th style="padding:5px;text-align:left;border:1px solid var(--b1)">Bucket</th><th style="padding:5px;text-align:right;border:1px solid var(--b1)">IST</th><th style="padding:5px;text-align:right;border:1px solid var(--b1)">SOLL</th><th style="padding:5px;text-align:right;border:1px solid var(--b1)">Drift</th><th style="padding:5px;text-align:left;border:1px solid var(--b1)">Toleranzband</th><th style="padding:5px;text-align:center;border:1px solid var(--b1)">Status</th></tr></thead><tbody>';
  ['equities','bonds','real_estate','alternatives','liquidity'].forEach(function(key){
    var b = buckets[key] || {};
    var ist = (b.ist_bps || 0)/100;
    var soll = (b.soll_bps || 0)/100;
    var drift = (b.drift_bps || 0)/100;
    var bandText = (b.band_min_bps != null && b.band_max_bps != null) ? fmtPct(b.band_min_bps, 1) + ' – ' + fmtPct(b.band_max_bps, 1) : '—';
    var statusBadge;
    if(b.in_band === true) statusBadge = '<span style="color:var(--pos)">✓ im Band</span>';
    else if(b.in_band === false) statusBadge = '<span style="color:var(--neg);font-weight:600">✗ ausserhalb</span>';
    else statusBadge = '<span style="color:var(--n5)">—</span>';
    var color = DC_BUCKET_COLORS[key] || 'var(--ac-oth)';
    html += '<tr>'
      + '<td style="padding:4px 6px;border:1px solid var(--b1)"><span style="display:inline-block;width:8px;height:8px;background:'+color+';border-radius:50%;margin-right:6px"></span>' + escapeHtml(b.label || key) + '</td>'
      + '<td style="padding:4px 6px;border:1px solid var(--b1);text-align:right;font-weight:600">' + fmtPct(ist*100, 1) + '</td>'
      + '<td style="padding:4px 6px;border:1px solid var(--b1);text-align:right">' + fmtPct(soll*100, 1) + '</td>'
      + '<td style="padding:4px 6px;border:1px solid var(--b1);text-align:right;color:'+(Math.abs(drift)>2 ? 'var(--neg)' : 'var(--n6)')+'">' + fmtSignedPct(drift*100, 1) + '</td>'
      + '<td style="padding:4px 6px;border:1px solid var(--b1);font-size:12px;color:var(--n6)">' + bandText + '</td>'
      + '<td style="padding:4px 6px;border:1px solid var(--b1);text-align:center">' + statusBadge + '</td>'
      + '</tr>';
  });
  html += '</tbody></table>';
  document.getElementById('dc-bucket-drift').innerHTML = html;
}

function dcRenderExposureList(elId, expBps){
  var entries = Object.entries(expBps || {}).filter(function(kv){ return kv[1] > 0; });
  entries.sort(function(a,b){ return b[1] - a[1]; });
  var el = document.getElementById(elId);
  if(!el) return;
  if(!entries.length){
    el.innerHTML = '<div style="color:var(--n5);font-size:12px;font-style:italic">Keine Daten</div>';
    return;
  }
  var html = entries.slice(0, 10).map(function(kv, idx){
    var pct = fmtPct(kv[1], 1), width = Math.max(0, Math.min(100, Number(kv[1]) / 100));
    var color = DC_GENERIC_COLORS[idx % DC_GENERIC_COLORS.length];
    return '<div style="display:flex;justify-content:space-between;align-items:center;padding:2px 0">'
      + '<div style="display:flex;align-items:center;gap:6px"><span style="display:inline-block;width:8px;height:8px;background:'+color+';border-radius:50%"></span>' + escapeHtml(kv[0]) + '</div>'
      + '<div style="font-weight:600">' + pct + '</div>'
      + '</div>'
      + '<div style="height:3px;background:var(--bg2);border-radius:2px;overflow:hidden;margin-bottom:4px"><div style="width:'+width+'%;background:'+color+';height:100%"></div></div>';
  }).join('');
  el.innerHTML = html;
}

function dcRenderTopPositions(positions){
  if(!positions.length){
    document.getElementById('dc-top-positions').innerHTML = '<div style="color:var(--n5);font-size:12px;font-style:italic">Keine Positionen erfasst.</div>';
    return;
  }
  var html = '<table style="width:100%;border-collapse:collapse;font-size:12px">'
    + '<thead><tr style="background:var(--bg2)"><th style="padding:4px;text-align:left;border:1px solid var(--b1)">#</th><th style="padding:4px;text-align:left;border:1px solid var(--b1)">Position</th><th style="padding:4px;text-align:left;border:1px solid var(--b1)">Asset-Klasse</th><th style="padding:4px;text-align:right;border:1px solid var(--b1)">Betrag</th><th style="padding:4px;text-align:right;border:1px solid var(--b1)">%</th><th style="padding:4px;text-align:right;border:1px solid var(--b1)">TER</th></tr></thead><tbody>';
  positions.forEach(function(p, idx){
    html += '<tr>'
      + '<td style="padding:4px;border:1px solid var(--b1)">' + (idx+1) + '</td>'
      + '<td style="padding:4px;border:1px solid var(--b1)"><div style="font-weight:600">'+escapeHtml(p.product_name)+'</div>'+(p.isin?'<div style="font-size:12px;color:var(--n5)">ISIN '+escapeHtml(p.isin)+'</div>':'')+'</td>'
      + '<td style="padding:4px;border:1px solid var(--b1);font-size:12px;color:var(--n6)">'+escapeHtml(p.asset_class)+(p.sub_asset_class?' · '+escapeHtml(p.sub_asset_class):'')+'</td>'
      + '<td style="padding:4px;border:1px solid var(--b1);text-align:right">' + dcFmtCHF(p.amount_rappen) + '</td>'
      + '<td style="padding:4px;border:1px solid var(--b1);text-align:right;font-weight:600">' + dcFmtPct(p.weight_bps) + '</td>'
      + '<td style="padding:4px;border:1px solid var(--b1);text-align:right;color:var(--n6)">' + (p.ter_bps ? fmtPct(p.ter_bps,2) : '—') + '</td>'
      + '</tr>';
  });
  html += '</tbody></table>';
  document.getElementById('dc-top-positions').innerHTML = html;
}

function dcRenderLiquidity(lp){
  var tiers = [
    {key:'daily', label:'Daily', color:'#166534'},
    {key:'weekly', label:'Weekly', color:'#1e4b8f'},
    {key:'monthly', label:'Monthly', color:'#92400e'},
    {key:'illiquid', label:'Illiquid', color:'#7f1d1d'},
    {key:'unknown', label:'Unbekannt', color:'#94a3b8'},
  ];
  var html = '';
  tiers.forEach(function(t){
    var bps = lp[t.key+'_bps'] || 0;
    if(bps <= 0) return;
    var pct = fmtPct(bps, 1);
    html += '<div style="background:'+t.color+';color:#fff;flex:'+bps+' 0 0;display:flex;align-items:center;justify-content:center;font-size:12px;font-weight:600;min-width:30px" title="'+t.label+' '+pct+'">'+pct+'</div>';
  });
  document.getElementById('dc-liquidity').innerHTML = html || '<div style="background:var(--bg2);width:100%;text-align:center;font-size:12px;color:var(--n5);padding:3px">keine Daten</div>';
}

function dcRenderStressReplays(stress){
  var el = document.getElementById('dc-stress-replays');
  if(!stress || !stress.scenarios || !stress.scenarios.length){
    // MC-CONTEXT-001 (#691): Projection-Gate (stale/blocked) liefert den
    // Berater-Hinweis in stress.warning -- diesen zeigen statt der
    // generischen Endpoint-Meldung.
    var stressHint = (stress && stress.warning)
      ? String(stress.warning)
      : 'Stress-Replay-Endpoint nicht verfügbar oder noch keine Bucket-Allokation berechnet.';
    el.innerHTML = '<div style="color:var(--n5);font-size:12px;font-style:italic">' + escapeHtml(stressHint) + '</div>';
    return;
  }
  var html = '<table style="width:100%;border-collapse:collapse;font-size:12px">'
    + '<thead><tr style="background:var(--bg2)"><th style="padding:5px;text-align:left;border:1px solid var(--b1)">Szenario</th><th style="padding:5px;text-align:left;border:1px solid var(--b1)">Zeitraum</th><th style="padding:5px;text-align:right;border:1px solid var(--b1)">Cumul. Return</th><th style="padding:5px;text-align:right;border:1px solid var(--b1)">Max-Drawdown</th><th style="padding:5px;text-align:right;border:1px solid var(--b1)">Recovery</th></tr></thead><tbody>';
  stress.scenarios.forEach(function(s){
    var ret = (s.cumulative_return_bps || 0)/100;
    var dd = (s.max_drawdown_bps || 0)/100;
    html += '<tr>'
      + '<td style="padding:4px;border:1px solid var(--b1);font-weight:600">'+escapeHtml(s.label)+'</td>'
      + '<td style="padding:4px;border:1px solid var(--b1);color:var(--n6);font-size:12px">'+escapeHtml(s.period)+'</td>'
      + '<td style="padding:4px;border:1px solid var(--b1);text-align:right;color:'+(ret<0?'var(--neg)':'var(--pos)')+';font-weight:600">'+fmtSignedPct(ret*100,1)+'</td>'
      + '<td style="padding:4px;border:1px solid var(--b1);text-align:right;color:var(--neg);font-weight:600">'+fmtPct(-Math.abs(dd*100),1)+'</td>'
      + '<td style="padding:4px;border:1px solid var(--b1);text-align:right;color:var(--n6)">'+(s.recovery_months ? s.recovery_months + ' Mt.' : '—')+'</td>'
      + '</tr>';
  });
  html += '</tbody></table>';
  html += '<div style="font-size:12px;color:var(--n5);margin-top:4px">' + escapeHtml((stress && stress.scope_label) || 'Stress-Replay der empfohlenen SOLL-Allokation (nicht des aktuellen Depots)') + ': historische Returns je Asset-Klasse, gewichtet mit der SOLL-Bucket-Gewichtung der Strategie. Bestehende Positionen fliessen nicht ein.</div>';
  el.innerHTML = html;
}

function dcRenderWarnings(warnings){
  var el = document.getElementById('dc-warnings');
  if(!warnings || !warnings.length){
    el.innerHTML = '';
    return;
  }
  var html = '<div style="background:rgba(146,64,14,0.08);border-left:3px solid var(--neg);padding:8px 10px;border-radius:4px;margin-top:8px"><div style="font-size:12px;font-weight:700;color:var(--n8);margin-bottom:4px;text-transform:uppercase;letter-spacing:0.06em">Hinweise &amp; Risiken</div>';
  html += warnings.map(function(w){ return '<div style="font-size:12px;color:var(--n7);padding:2px 0">⚠ ' + escapeHtml(w) + '</div>'; }).join('');
  html += '</div>';
  el.innerHTML = html;
}

// ============================================================================
// Sprint U-P15 (2026-05-21): A/B-HouseMatrix-Backtest
// ============================================================================
var AB_BUCKET_KEYS = ['equities','bonds','real_estate','alternatives','liquidity'];
var AB_BUCKET_LABELS = {
  equities:'Aktien', bonds:'Obligationen', real_estate:'Immobilien',
  alternatives:'Alternative Anlagen', liquidity:'Liquidität',
};

async function openAbBacktest(){
  var mid = typeof getActiveMandateId==='function' ? getActiveMandateId() : null;
  if(!mid){
    if(window.showAppError) showAppError('Bitte zuerst ein Mandat öffnen.');
    else uiAlert({level:'error',message:'Bitte zuerst ein Mandat öffnen.'});
    return;
  }
  om('m-ab');
  var contentEl = document.getElementById('ab-content');
  var statusEl = document.getElementById('ab-status');
  if(contentEl) contentEl.style.display = 'none';
  if(statusEl){ statusEl.style.display='block'; statusEl.textContent = 'Lade Policy-Liste…'; statusEl.style.color='var(--n5)'; }
  try {
    var policies = await API.get('/optimizer-policies?include_historic=true');
    abPopulatePolicySelects(policies || []);
    if(statusEl){ statusEl.style.display='none'; }
  } catch(e){
    if(statusEl){
      statusEl.textContent = '⚠ ' + (e && (e.detail||e.message) || 'Konnte Policy-Liste nicht laden');
      statusEl.style.color = 'var(--neg)';
    }
  }
}

function abPopulatePolicySelects(policies){
  var selA = document.getElementById('ab-policy-a');
  var selB = document.getElementById('ab-policy-b');
  if(!selA || !selB) return;
  if(!policies.length){
    selA.innerHTML = '<option value="">Keine Policies</option>';
    selB.innerHTML = '<option value="">Keine Policies</option>';
    return;
  }
  var html = policies.map(function(p){
    var label = escapeHtml(p.policy_name) + ' v' + p.version + (p.is_current ? ' · aktiv' : '');
    return '<option value="' + escapeHtml(p.id) + '">' + label + '</option>';
  }).join('');
  selA.innerHTML = html;
  selB.innerHTML = html;
  // Default: A = aktive Policy, B = nächste in Liste
  var activeIdx = policies.findIndex(function(p){ return p.is_current; });
  if(activeIdx < 0) activeIdx = 0;
  selA.selectedIndex = activeIdx;
  selB.selectedIndex = (activeIdx + 1) < policies.length ? (activeIdx + 1) : Math.max(0, activeIdx - 1);
}

async function abRunCompare(){
  var mid = typeof getActiveMandateId==='function' ? getActiveMandateId() : null;
  if(!mid) return;
  var selA = document.getElementById('ab-policy-a');
  var selB = document.getElementById('ab-policy-b');
  var statusEl = document.getElementById('ab-status');
  var contentEl = document.getElementById('ab-content');
  var btn = document.getElementById('ab-run-btn');
  if(!selA || !selB) return;
  var pa = selA.value, pb = selB.value;
  if(!pa || !pb){
    if(statusEl){ statusEl.style.display='block'; statusEl.textContent='Bitte zwei Policies wählen.'; statusEl.style.color='var(--neg)'; }
    return;
  }
  if(pa === pb){
    if(statusEl){ statusEl.style.display='block'; statusEl.textContent='Policy A und Policy B müssen unterschiedlich sein.'; statusEl.style.color='var(--neg)'; }
    return;
  }
  if(statusEl){ statusEl.style.display='block'; statusEl.textContent='Rechne A/B-Backtest…'; statusEl.style.color='var(--n5)'; }
  if(contentEl) contentEl.style.display='none';
  if(btn) btn.disabled = true;
  try {
    var path = '/mandates/' + encodeURIComponent(mid) + '/backtest/ab'
             + '?policy_a=' + encodeURIComponent(pa)
             + '&policy_b=' + encodeURIComponent(pb);
    var data = await API.get(path);
    abRender(data);
    if(statusEl){ statusEl.style.display='none'; }
    if(contentEl) contentEl.style.display='';
  } catch(e){
    if(statusEl){
      statusEl.textContent = '⚠ ' + (e && (e.detail||e.message) || 'Backtest fehlgeschlagen');
      statusEl.style.color = 'var(--neg)';
    }
  } finally {
    if(btn) btn.disabled = false;
  }
}

function abRender(data){
  var meta = document.getElementById('ab-meta');
  if(meta){
    var pa = data.policy_a || {}, pb = data.policy_b || {};
    meta.innerHTML = 'Score-Bucket <b>' + (data.score_bucket || '—') + '</b> · CMA v' + (data.cma_version || '—')
      + ' · <b>A:</b> ' + escapeHtml(pa.policy_name||'') + ' v' + (pa.version||'?') + ' (' + escapeHtml(pa.profile_name||'') + ')'
      + ' · <b>B:</b> ' + escapeHtml(pb.policy_name||'') + ' v' + (pb.version||'?') + ' (' + escapeHtml(pb.profile_name||'') + ')';
  }
  abRenderRiskMetrics(data.policy_a || {}, data.policy_b || {}, data.risk_metrics_diff || {});
  abRenderBucketsDiff(data.buckets_diff || {});
  abRenderStressDiff(data.stress_diff || []);
  abRenderWarnings(data.warnings || []);
}

function abMetricBox(label, aValue, bValue, deltaText, deltaColor){
  return '<div style="padding:8px;background:var(--bg);border:1px solid var(--b1);border-radius:6px">'
    + '<div style="font-size:12px;color:var(--n5);text-transform:uppercase;letter-spacing:0.06em">' + escapeHtml(label) + '</div>'
    + '<div style="display:flex;justify-content:space-between;align-items:baseline;margin-top:4px">'
    +   '<div><span style="font-size:12px;color:var(--n5)">A</span> <span style="font-size:13px;font-weight:700">' + aValue + '</span></div>'
    +   '<div><span style="font-size:12px;color:var(--n5)">B</span> <span style="font-size:13px;font-weight:700">' + bValue + '</span></div>'
    + '</div>'
    + '<div style="font-size:12px;color:' + deltaColor + ';text-align:right;margin-top:2px"><b>Δ ' + deltaText + '</b></div>'
    + '</div>';
}

function abRenderRiskMetrics(a, b, diff){
  var el = document.getElementById('ab-risk-metrics');
  if(!el) return;
  var ret_a = fmtPct((a.expected_return_bps||0),1) ;
  var ret_b = fmtPct((b.expected_return_bps||0),1) ;
  var dRet = (diff.delta_expected_return_bps||0);
  var dRetText = fmtSignedPct(dRet, 1);
  var dRetColor = dRet>0 ? 'var(--pos)' : (dRet<0 ? 'var(--neg)' : 'var(--n5)');

  var vol_a = fmtPct((a.expected_volatility_bps||0),1) ;
  var vol_b = fmtPct((b.expected_volatility_bps||0),1) ;
  var dVol = (diff.delta_expected_volatility_bps||0);
  var dVolText = fmtSignedPct(dVol, 1);
  // Niedrigere Vola = positiv
  var dVolColor = dVol<0 ? 'var(--pos)' : (dVol>0 ? 'var(--neg)' : 'var(--n5)');

  var sh_a = fmtSharpe((a.sharpe_ratio_x100||0)/100);
  var sh_b = fmtSharpe((b.sharpe_ratio_x100||0)/100);
  var dSh = (diff.delta_sharpe_ratio_x100||0);
  var dShText = (dSh>0&&fmtSharpe(dSh/100)!=='0.00'?'+':'') + fmtSharpe(dSh/100);
  var dShColor = dSh>0 ? 'var(--pos)' : (dSh<0 ? 'var(--neg)' : 'var(--n5)');

  var ter_a = fmtPct((a.expected_ter_bps||0),2) ;
  var ter_b = fmtPct((b.expected_ter_bps||0),2) ;
  var dTer = (diff.delta_expected_ter_bps||0);
  var dTerText = fmtSignedPct(dTer, 2);
  // Niedrigere TER = positiv
  var dTerColor = dTer<0 ? 'var(--pos)' : (dTer>0 ? 'var(--neg)' : 'var(--n5)');

  el.innerHTML = '<div style="display:grid;grid-template-columns:1fr 1fr 1fr 1fr;gap:8px">'
    + abMetricBox('Expected Return (netto)', ret_a, ret_b, dRetText, dRetColor)
    + abMetricBox('Erwartete Volatilität', vol_a, vol_b, dVolText, dVolColor)
    + abMetricBox('Sharpe-Ratio', sh_a, sh_b, dShText, dShColor)
    + abMetricBox('Gewichtete TER', ter_a, ter_b, dTerText, dTerColor)
    + '</div>';
}

function abRenderBucketsDiff(buckets){
  var el = document.getElementById('ab-buckets-diff');
  if(!el) return;
  var html = '<table style="width:100%;border-collapse:collapse;font-size:12px">'
    + '<thead><tr style="background:var(--bg2)">'
    +   '<th style="padding:5px;text-align:left;border:1px solid var(--b1)">Asset-Klasse</th>'
    +   '<th style="padding:5px;text-align:right;border:1px solid var(--b1)">Policy A</th>'
    +   '<th style="padding:5px;text-align:right;border:1px solid var(--b1)">Policy B</th>'
    +   '<th style="padding:5px;text-align:right;border:1px solid var(--b1)">Δ</th>'
    + '</tr></thead><tbody>';
  AB_BUCKET_KEYS.forEach(function(key){
    var b = buckets[key] || {};
    var a_pct = fmtPct(b.a_bps||0, 1);
    var b_pct = fmtPct(b.b_bps||0, 1);
    var delta = (b.delta_bps||0);
    var dText = fmtSignedPct(delta, 1);
    var dColor = Math.abs(delta) >= 200 ? 'var(--neg)' : 'var(--n6)';
    var color = (DC_BUCKET_COLORS && DC_BUCKET_COLORS[key]) || 'var(--ac-oth)';
    html += '<tr>'
      + '<td style="padding:4px 6px;border:1px solid var(--b1)"><span style="display:inline-block;width:8px;height:8px;background:'+color+';border-radius:50%;margin-right:6px"></span>' + escapeHtml(b.label || AB_BUCKET_LABELS[key] || key) + '</td>'
      + '<td style="padding:4px 6px;border:1px solid var(--b1);text-align:right">' + a_pct + '</td>'
      + '<td style="padding:4px 6px;border:1px solid var(--b1);text-align:right">' + b_pct + '</td>'
      + '<td style="padding:4px 6px;border:1px solid var(--b1);text-align:right;color:'+dColor+';font-weight:600">' + dText + '</td>'
      + '</tr>';
  });
  html += '</tbody></table>';
  el.innerHTML = html;
}

function abRenderStressDiff(scenarios){
  var el = document.getElementById('ab-stress-diff');
  if(!el) return;
  if(!scenarios.length){
    el.innerHTML = '<div style="color:var(--n5);font-size:12px;font-style:italic">Keine Stress-Szenarien verfügbar.</div>';
    return;
  }
  var html = '<table style="width:100%;border-collapse:collapse;font-size:12px">'
    + '<thead><tr style="background:var(--bg2)">'
    +   '<th style="padding:5px;text-align:left;border:1px solid var(--b1)">Szenario</th>'
    +   '<th style="padding:5px;text-align:right;border:1px solid var(--b1)">A: Cumul</th>'
    +   '<th style="padding:5px;text-align:right;border:1px solid var(--b1)">B: Cumul</th>'
    +   '<th style="padding:5px;text-align:right;border:1px solid var(--b1)">Δ Cumul</th>'
    +   '<th style="padding:5px;text-align:right;border:1px solid var(--b1)">A: Max-DD</th>'
    +   '<th style="padding:5px;text-align:right;border:1px solid var(--b1)">B: Max-DD</th>'
    +   '<th style="padding:5px;text-align:right;border:1px solid var(--b1)">Δ DD</th>'
    + '</tr></thead><tbody>';
  scenarios.forEach(function(s){
    var aCum = (s.a_cumulative_return_bps||0);
    var bCum = (s.b_cumulative_return_bps||0);
    var dCum = (s.delta_cumulative_return_bps||0);
    var aDD = (s.a_max_drawdown_bps||0);
    var bDD = (s.b_max_drawdown_bps||0);
    var dDD = (s.delta_max_drawdown_bps||0);
    var aCumColor = aCum>=0 ? 'var(--pos)' : 'var(--neg)';
    var bCumColor = bCum>=0 ? 'var(--pos)' : 'var(--neg)';
    var dCumColor = dCum>0 ? 'var(--pos)' : (dCum<0 ? 'var(--neg)' : 'var(--n5)');
    // Höherer Drawdown ist schlechter, also positiv → negativ
    var dDDColor = dDD<0 ? 'var(--pos)' : (dDD>0 ? 'var(--neg)' : 'var(--n5)');
    html += '<tr>'
      + '<td style="padding:4px 6px;border:1px solid var(--b1)"><div style="font-weight:600">' + escapeHtml(s.label||'') + '</div><div style="font-size:12px;color:var(--n5)">' + escapeHtml(s.period||'') + '</div></td>'
      + '<td style="padding:4px 6px;border:1px solid var(--b1);text-align:right;color:'+aCumColor+'">' + fmtSignedPct(aCum, 1) + '</td>'
      + '<td style="padding:4px 6px;border:1px solid var(--b1);text-align:right;color:'+bCumColor+'">' + fmtSignedPct(bCum, 1) + '</td>'
      + '<td style="padding:4px 6px;border:1px solid var(--b1);text-align:right;font-weight:600;color:'+dCumColor+'">' + fmtSignedPct(dCum, 1) + '</td>'
      + '<td style="padding:4px 6px;border:1px solid var(--b1);text-align:right;color:var(--neg)">' + fmtPct(-Math.abs(aDD), 1) + '</td>'
      + '<td style="padding:4px 6px;border:1px solid var(--b1);text-align:right;color:var(--neg)">' + fmtPct(-Math.abs(bDD), 1) + '</td>'
      + '<td style="padding:4px 6px;border:1px solid var(--b1);text-align:right;font-weight:600;color:'+dDDColor+'">' + (dDD>=0&&fmtNumber(dDD/100,1)!=='0.0'?'+':'') + fmtNumber(dDD/100,1) + 'pp</td>'
      + '</tr>';
  });
  html += '</tbody></table>';
  el.innerHTML = html;
}

function abRenderWarnings(warnings){
  var el = document.getElementById('ab-warnings');
  if(!el) return;
  if(!warnings.length){
    el.innerHTML = '';
    return;
  }
  var html = '<div style="background:rgba(146,64,14,0.08);border-left:3px solid var(--neg);padding:8px 10px;border-radius:4px;margin-top:8px"><div style="font-size:12px;font-weight:700;color:var(--n8);margin-bottom:4px;text-transform:uppercase;letter-spacing:0.06em">Hinweise</div>';
  html += warnings.map(function(w){ return '<div style="font-size:12px;color:var(--n7);padding:2px 0">⚠ ' + escapeHtml(w) + '</div>'; }).join('');
  html += '</div>';
  el.innerHTML = html;
}

// ============================================================================
// Sprint U-P17 (2026-05-21): Strategie-Backtest (Annual MVP)
// ============================================================================

var BT_LAST_RESULT = null;  // letztes Backtest-Resultat (für Re-Render bei Toggle)

function btFormatCHF(rappen){ return formatRappen(rappen); }
function btFormatPctBps(bps, decimals){ return fmtPct(Number(bps||0), decimals==null?1:decimals); }
function btSignedPctBps(bps, decimals){ return fmtSignedPct(Number(bps||0), decimals==null?1:decimals); }

async function openStrategyBacktest(){
  var mid = typeof getActiveMandateId==='function' ? getActiveMandateId() : null;
  if(!mid){
    if(window.showAppError) showAppError('Bitte zuerst ein Mandat öffnen.');
    else uiAlert({level:'error',message:'Bitte zuerst ein Mandat öffnen.'});
    return;
  }
  om('m-bt');
  // Inputs zurücksetzen
  document.getElementById('bt-start-year').value = '';
  document.getElementById('bt-end-year').value = '';
  document.getElementById('bt-show-rebal').checked = true;
  document.getElementById('bt-show-norebal').checked = false;
  document.getElementById('bt-bm-enable').checked = false;
  document.getElementById('bt-bm-controls').style.display = 'none';
  document.getElementById('bt-content').style.display = 'none';
  document.getElementById('bt-available-range').textContent = '';
  var resAnnual = document.getElementById('bt-res-annual');
  if(resAnnual) resAnnual.checked = true;
  var fb = document.getElementById('bt-fallback-badge');
  if(fb) fb.style.display = 'none';
  // Auto-Initial-Backtest ohne Benchmark
  btRunBacktest();
}

function btToggleBenchmark(){
  var on = document.getElementById('bt-bm-enable').checked;
  document.getElementById('bt-bm-controls').style.display = on ? '' : 'none';
  if(on) btUpdateBenchmarkSum();
}

function btSetBenchmarkPreset(name){
  var presets = {
    'aktien100': {eq:100, bd:0, re:0, al:0, lq:0},
    '60_40':     {eq:60,  bd:40, re:0, al:0, lq:0},
    '70_30':     {eq:70,  bd:30, re:0, al:0, lq:0},
    'clear':     {eq:0,   bd:0, re:0, al:0, lq:0},
  };
  var p = presets[name];
  if(!p) return;
  document.getElementById('bt-bm-eq').value = p.eq;
  document.getElementById('bt-bm-bd').value = p.bd;
  document.getElementById('bt-bm-re').value = p.re;
  document.getElementById('bt-bm-al').value = p.al;
  document.getElementById('bt-bm-lq').value = p.lq;
  btUpdateBenchmarkSum();
}

function btReadResolution(){
  var daily = document.getElementById('bt-res-daily');
  return (daily && daily.checked) ? 'daily' : 'annual';
}

function btReadBenchmarkPctInputs(){
  return {
    eq: Number(document.getElementById('bt-bm-eq').value || 0),
    bd: Number(document.getElementById('bt-bm-bd').value || 0),
    re: Number(document.getElementById('bt-bm-re').value || 0),
    al: Number(document.getElementById('bt-bm-al').value || 0),
    lq: Number(document.getElementById('bt-bm-lq').value || 0),
  };
}

function btUpdateBenchmarkSum(){
  var v = btReadBenchmarkPctInputs();
  var sum = v.eq + v.bd + v.re + v.al + v.lq;
  var sumEl = document.getElementById('bt-bm-sum');
  if(sumEl){
    var color = sum === 100 ? 'var(--pos)' : (Math.abs(sum-100) <= 1 ? 'var(--n5)' : 'var(--neg)');
    sumEl.style.color = color;
    sumEl.textContent = 'Summe: ' + sum + '% ' + (sum === 100 ? '✓' : '(wird normalisiert auf 100%)');
  }
}

// Bei Input-Änderung der Benchmark-Inputs Live-Summe aktualisieren
document.addEventListener('input', function(e){
  if(e.target && e.target.classList && e.target.classList.contains('bt-bm-pct')) btUpdateBenchmarkSum();
});

// Phase 4 (2026-06-09): Sub-Asset-Catalog gespiegelt aus Backend
// services/market_data/symbol_catalog.py. Backend bleibt Source-of-Truth;
// dieser Frontend-Mirror wird beim Catalog-Update mitgezogen.
var BT_SUB_ASSET_CATALOG = [
  // Aktien (7)
  { key: 'Aktien_CH_Large',        top: 'Aktien',        label: 'Aktien CH Large Cap (SMI)' },
  { key: 'Aktien_CH_SmallMid',     top: 'Aktien',        label: 'Aktien CH Small/Mid Cap (SPI Extra)' },
  { key: 'Aktien_EU_Large',        top: 'Aktien',        label: 'Aktien EU Large Cap (Stoxx 600)' },
  { key: 'Aktien_US_Large',        top: 'Aktien',        label: 'Aktien US Large Cap (S&P 500)' },
  { key: 'Aktien_US_Small',        top: 'Aktien',        label: 'Aktien US Small Cap (Russell 2000)' },
  { key: 'Aktien_EM',              top: 'Aktien',        label: 'Aktien Emerging Markets' },
  { key: 'Aktien_Welt',            top: 'Aktien',        label: 'Aktien Welt (MSCI World)' },
  // Obligationen (4)
  { key: 'Obligationen_CH_IG',              top: 'Obligationen', label: 'Obligationen CH Investment Grade' },
  { key: 'Obligationen_Welt_IG_HedgedCHF',  top: 'Obligationen', label: 'Obligationen Welt IG (CHF gehedgt)' },
  { key: 'Obligationen_Welt_HY',            top: 'Obligationen', label: 'Obligationen Welt High Yield' },
  { key: 'Obligationen_EM',                 top: 'Obligationen', label: 'Obligationen Emerging Markets' },
  // Immobilien (2)
  { key: 'Immobilien_CH',          top: 'Immobilien',    label: 'Immobilien Schweiz (Fonds + AG)' },
  { key: 'Immobilien_Welt',        top: 'Immobilien',    label: 'Immobilien Welt (Listed REITs)' },
  // Alternative (3)
  { key: 'Alternative_Gold',          top: 'Alternative', label: 'Gold (Spot)' },
  { key: 'Alternative_Krypto',        top: 'Alternative', label: 'Krypto (Bitcoin)' },
  { key: 'Alternative_PrivateEquity', top: 'Alternative', label: 'Private Equity (Listed)' },
  // Liquiditaet (2)
  { key: 'Liquiditaet_CHF',        top: 'Liquiditaet',   label: 'Liquidität CHF (SARON)' },
  { key: 'Liquiditaet_USD',        top: 'Liquiditaet',   label: 'Liquidität USD (T-Bill)' },
];

function btBuildSubAssetGrid(){
  var grid = document.getElementById('bt-bm-sub-grid');
  if(!grid) return;
  // Schon befuellt? -> kein Re-Build noetig (Inputs behalten ihre Werte).
  if(grid.dataset.built === '1') return;
  var groups = {};
  BT_SUB_ASSET_CATALOG.forEach(function(sa){
    if(!groups[sa.top]) groups[sa.top] = [];
    groups[sa.top].push(sa);
  });
  var html = '';
  ['Aktien','Obligationen','Immobilien','Alternative','Liquiditaet'].forEach(function(top){
    var list = groups[top] || [];
    if(!list.length) return;
    html += '<div style="margin-bottom:8px"><div style="font-weight:700;color:var(--n8);text-transform:uppercase;font-size:12px;letter-spacing:0.05em;margin-bottom:4px">'+top+'</div>';
    list.forEach(function(sa){
      var inputId = 'bt-bm-sub-' + sa.key;
      html += '<div style="display:grid;grid-template-columns:1fr 70px 18px;gap:6px;align-items:center;padding:2px 0">'
        + '<span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="'+escapeHtml(sa.label)+'">'+escapeHtml(sa.label)+'</span>'
        + '<input class="fi bt-bm-sub-pct" id="'+inputId+'" data-sa-key="'+sa.key+'" type="number" min="0" max="100" step="0.1" value="0" style="font-size:10.5px;padding:2px 4px;text-align:right" oninput="btUpdateSubAssetSum()">'
        + '<span style="color:var(--n5)">%</span>'
        + '</div>';
    });
    html += '</div>';
  });
  grid.innerHTML = html;
  grid.dataset.built = '1';
}

function btReadSubAssetPctInputs(){
  // Liefert {key: pct, ...} fuer alle Sub-Assets mit Wert > 0
  var inputs = document.querySelectorAll('#bt-bm-sub-grid .bt-bm-sub-pct');
  var out = {};
  for(var i = 0; i < inputs.length; i++){
    var el = inputs[i];
    var pct = parseFloat(el.value);
    if(!isFinite(pct) || pct <= 0) continue;
    out[el.dataset.saKey] = pct;
  }
  return out;
}

function btUpdateSubAssetSum(){
  var pcts = btReadSubAssetPctInputs();
  var total = 0;
  for(var k in pcts) total += pcts[k];
  var el = document.getElementById('bt-bm-sub-sum');
  if(!el) return;
  if(total === 0){
    el.textContent = '';
    el.style.color = 'var(--n5)';
  } else if(Math.abs(total - 100) < 0.01){
    el.textContent = 'Total 100% ✓';
    el.style.color = 'var(--pos)';
  } else {
    el.textContent = 'Total ' + AresRounding.formatPercent(total,1,{typography:'screen'}) + ' — wird auf 100% normalisiert';
    el.style.color = 'var(--warn)';
  }
}

function btToggleBenchmarkMode(){
  var topEl = document.getElementById('bt-bm-top-controls');
  var subEl = document.getElementById('bt-bm-sub-controls');
  var modeSub = document.getElementById('bt-bm-mode-sub');
  if(modeSub && modeSub.checked){
    if(topEl) topEl.style.display = 'none';
    if(subEl) subEl.style.display = '';
    btBuildSubAssetGrid();
    btUpdateSubAssetSum();
  } else {
    if(topEl) topEl.style.display = '';
    if(subEl) subEl.style.display = 'none';
  }
}

function btSetSubAssetPreset(preset){
  // Setzt alle Sub-Asset-Sliders auf 0 und legt Preset darauf.
  btBuildSubAssetGrid();
  var inputs = document.querySelectorAll('#bt-bm-sub-grid .bt-bm-sub-pct');
  for(var i = 0; i < inputs.length; i++) inputs[i].value = '0';
  function set(key, pct){
    var el = document.getElementById('bt-bm-sub-' + key);
    if(el) el.value = String(pct);
  }
  if(preset === 'smi100'){
    set('Aktien_CH_Large', 100);
  } else if(preset === 'world_split'){
    set('Aktien_Welt', 60);
    set('Obligationen_Welt_IG_HedgedCHF', 40);
  } else if(preset === 'ch_classic'){
    set('Aktien_CH_Large', 30);
    set('Aktien_CH_SmallMid', 20);
    set('Obligationen_CH_IG', 30);
    set('Immobilien_CH', 15);
    set('Liquiditaet_CHF', 5);
  }
  // 'clear' = alle 0 (schon gesetzt)
  btUpdateSubAssetSum();
}

function btSetHorizonPreset(preset){
  // Setzt Start-Jahr (Bis bleibt leer = auto/Maximum)
  var sy = document.getElementById('bt-start-year');
  var ey = document.getElementById('bt-end-year');
  if(!sy) return;
  if(preset === '1988') sy.value = '1988';
  else if(preset === '2000') sy.value = '2000';
  else if(preset === '2008') sy.value = '2008';
  else if(preset === 'max'){ sy.value = ''; if(ey) ey.value = ''; }
  if(typeof btRunBacktest === 'function') btRunBacktest();
}

// Bug-#8a UI (2026-06-09): Kosten-Helpers
function btReadFeeBps(){
  // Liest die 3 Strategie-Sliders + Benchmark-Slider, gibt bps zurueck.
  // % -> bps: 1% = 100bps. Inputs sind in % mit Schritt 0.01.
  function pctToBps(id){
    var el = document.getElementById(id);
    if(!el) return 0;
    var n = parseFloat(el.value);
    if(!isFinite(n) || n < 0) return 0;
    return Math.round(n * 100); // 0.50% -> 50bps
  }
  var strategy = pctToBps('bt-fee-ter') + pctToBps('bt-fee-custody') + pctToBps('bt-fee-advisory');
  var benchmark = pctToBps('bt-fee-benchmark');
  return { strategy: strategy, benchmark: benchmark };
}
function btUpdateFeeSum(){
  var fees = btReadFeeBps();
  var el = document.getElementById('bt-fee-strategy-sum');
  if(!el) return;
  el.textContent = fees.strategy > 0
    ? 'Total Strategie ' + fmtPct(fees.strategy,2) + ' p.a.'
    : '';
}
function btResetFees(){
  ['bt-fee-ter','bt-fee-custody','bt-fee-advisory','bt-fee-benchmark'].forEach(function(id){
    var el = document.getElementById(id);
    if(el) el.value = '0';
  });
  btUpdateFeeSum();
}

async function btRunBacktest(){
  var mid = typeof getActiveMandateId==='function' ? getActiveMandateId() : null;
  if(!mid) return;
  var statusEl = document.getElementById('bt-status');
  var contentEl = document.getElementById('bt-content');
  var btn = document.getElementById('bt-run-btn');
  if(statusEl){ statusEl.style.display='block'; statusEl.textContent='Rechne Backtest…'; statusEl.style.color='var(--n5)'; }
  if(contentEl) contentEl.style.display='none';
  if(btn) btn.disabled = true;
  try {
    var qs = [];
    var sy = document.getElementById('bt-start-year').value;
    var ey = document.getElementById('bt-end-year').value;
    if(sy) qs.push('start_year=' + encodeURIComponent(sy));
    if(ey) qs.push('end_year=' + encodeURIComponent(ey));
    if(document.getElementById('bt-bm-enable').checked){
      // Phase 4 (2026-06-09): Modus-Toggle Top-Level vs Sub-Asset
      var modeSub = document.getElementById('bt-bm-mode-sub');
      if(modeSub && modeSub.checked){
        // Sub-Asset-Benchmark: 'Key1:bps,Key2:bps' Format
        var subPcts = btReadSubAssetPctInputs();
        var parts = [];
        for(var k in subPcts){
          // % -> bps: *100, mit Rundung
          parts.push(k + ':' + Math.round(subPcts[k] * 100));
        }
        if(parts.length){
          qs.push('benchmark_sub_assets=' + encodeURIComponent(parts.join(',')));
        }
      } else {
        var v = btReadBenchmarkPctInputs();
        // Inputs sind % (0..100). Backend will bps (0..10000) => *100.
        qs.push('benchmark_equities_bps=' + (v.eq * 100));
        qs.push('benchmark_bonds_bps=' + (v.bd * 100));
        qs.push('benchmark_real_estate_bps=' + (v.re * 100));
        qs.push('benchmark_alternatives_bps=' + (v.al * 100));
        qs.push('benchmark_liquidity_bps=' + (v.lq * 100));
      }
    }
    // Bug-#8a UI: Kosten-Parameter
    var fees = btReadFeeBps();
    if(fees.strategy > 0) qs.push('strategy_fee_bps=' + fees.strategy);
    if(fees.benchmark > 0) qs.push('benchmark_fee_bps=' + fees.benchmark);
    qs.push('resolution=' + encodeURIComponent(btReadResolution()));
    var path = '/mandates/' + encodeURIComponent(mid) + '/backtest/strategy' + (qs.length ? '?' + qs.join('&') : '');
    var data = await API.get(path);
    BT_LAST_RESULT = data;
    btRender(data);
    if(statusEl){ statusEl.style.display='none'; }
    if(contentEl) contentEl.style.display='';
  } catch(e){
    if(statusEl){
      statusEl.textContent = '⚠ ' + (e && (e.detail||e.message) || 'Backtest fehlgeschlagen');
      statusEl.style.color = 'var(--neg)';
    }
  } finally {
    if(btn) btn.disabled = false;
  }
}

// Toggle-Listener für Re-Render ohne neuen API-Call
document.addEventListener('change', function(e){
  if(e.target && (e.target.id === 'bt-show-rebal' || e.target.id === 'bt-show-norebal')){
    if(BT_LAST_RESULT) btRender(BT_LAST_RESULT);
  }
});

function btRender(data){
  var meta = document.getElementById('bt-meta');
  var avail = document.getElementById('bt-available-range');

  // Fallback-Hinweis: Daily angefordert, aber auf Jährlich zurückgefallen
  var fb = document.getElementById('bt-fallback-badge');
  if(fb){
    if(btReadResolution() === 'daily' && data.resolution_used === 'annual'){
      fb.style.display = 'block';
      fb.textContent = '⚠ Keine täglichen Kursdaten gepflegt — Backtest auf jährlicher Auflösung. '
        + 'Admin › Asset-Class-Prices befüllen für tägliche Auflösung.';
    } else {
      fb.style.display = 'none';
    }
  }

  if(data.available_years && data.available_years.length){
    var y0 = data.available_years[0], yN = data.available_years[data.available_years.length-1];
    avail.textContent = 'Verfügbar: ' + y0 + '–' + yN + ' (' + data.available_years.length + ' Jahre)';
  } else {
    avail.textContent = 'Keine vollständigen Jahre gepflegt';
  }

  // Phase 4 (2026-06-09): Wenn Backend benchmark_sub_asset liefert UND Modus
  // sub aktiv ist, behandeln wir den Sub-Asset-Block als 'data.benchmark'
  // fuer den nachfolgenden Render — gleiche rebal/no_rebal/metrics-Struktur.
  var modeSubEl = document.getElementById('bt-bm-mode-sub');
  if(modeSubEl && modeSubEl.checked && data.benchmark_sub_asset){
    data.benchmark = data.benchmark_sub_asset;
    data._benchmark_is_sub_asset = true;
  }

  // MC-CONTEXT-001 (#691): Projection-Gate blendet den Soll-Backtest aus
  // (stale/blocked). Der Gate-Hinweis kommt ueber data.warnings; ein
  // gewaehlter Benchmark ist von der Soll-Allokation unabhaengig und wird
  // weiterhin gerendert, statt frueh auszusteigen.
  var btHasSoll = !!data.soll;
  if(!btHasSoll && !data.benchmark){
    btRenderWarnings(data.warnings || []);
    if(meta) meta.textContent = '';
    document.getElementById('bt-wealth-chart').innerHTML = '';
    document.getElementById('bt-drawdown-chart').innerHTML = '';
    document.getElementById('bt-metrics-table').innerHTML = '';
    return;
  }

  if(meta){
    var soll = btHasSoll ? (data.soll.weights_bps || {}) : {};
    var weightSummary = btHasSoll
      ? ['equities','bonds','real_estate','alternatives','liquidity']
          .map(function(b){ return fmtPct(soll[b], 0); }).join(' / ')
      : 'ausgeblendet';
    // Bug-#8a UI: Netto-Anzeige bei Kosten
    var stratFee = parseInt(data.strategy_fee_bps || 0, 10);
    var bmFee = parseInt(data.benchmark_fee_bps || 0, 10);
    var feeNote = '';
    if(stratFee > 0 || bmFee > 0){
      var parts = [];
      if(stratFee > 0) parts.push('Strategie ' + fmtPct(-stratFee, 2));
      if(bmFee > 0) parts.push('Benchmark ' + fmtPct(-bmFee, 2));
      feeNote = ' · <b>Netto p.a.</b> (' + parts.join(', ') + ')';
    }
    // Phase 4: Meta-Info Sub-Asset-Benchmark
    var bmNote = '';
    if(data.benchmark){
      if(data._benchmark_is_sub_asset && data.benchmark_sub_asset_meta){
        var meta_sa = data.benchmark_sub_asset_meta;
        var nKeys = (meta_sa.sub_asset_keys || []).length;
        bmNote = ' · Benchmark Sub-Asset aktiv (' + nKeys + ' Klassen, '
          + meta_sa.start_year + '–' + meta_sa.end_year + ')';
      } else {
        bmNote = ' · Benchmark aktiv';
      }
    }
    meta.innerHTML = 'Initial: <b>' + btFormatCHF(data.initial_value_rappen)
      + '</b> · Zeitraum: <b>' + data.start_year + '–' + data.end_year + '</b>'
      + ' · SOLL (Aktien/Obl/Imm/Alt/Liq): <b>' + weightSummary + '</b>'
      + bmNote
      + feeNote;
  }

  var showRebal = document.getElementById('bt-show-rebal').checked;
  var showNoRebal = document.getElementById('bt-show-norebal').checked;
  if(!showRebal && !showNoRebal){
    // Mindestens eine Variante muss aktiv sein
    document.getElementById('bt-show-rebal').checked = true;
    showRebal = true;
  }

  // Series für Charts zusammenstellen
  var wealthSeries = [];
  var ddSeries = [];

  if(btHasSoll && showRebal){
    wealthSeries.push({label:'SOLL (Rebal)', color:sollColor(), dash:false,
      data: data.soll.rebalanced.wealth_path_rappen.map(function(p){ return [p[0], p[1]]; })});
    ddSeries.push({label:'SOLL (Rebal)', color:sollColor(), dash:false,
      data: data.soll.rebalanced.drawdown_path_bps.map(function(p){ return [p.year, p.drawdown_bps]; })});
  }
  if(btHasSoll && showNoRebal){
    wealthSeries.push({label:'SOLL (Buy&Hold)', color:sollColor(), dash:true,
      data: data.soll.no_rebalance.wealth_path_rappen.map(function(p){ return [p[0], p[1]]; })});
    ddSeries.push({label:'SOLL (Buy&Hold)', color:sollColor(), dash:true,
      data: data.soll.no_rebalance.drawdown_path_bps.map(function(p){ return [p.year, p.drawdown_bps]; })});
  }
  if(data.benchmark){
    if(showRebal){
      wealthSeries.push({label:'Benchmark (Rebal)', color:btBenchmarkColor(), dash:false,
        data: data.benchmark.rebalanced.wealth_path_rappen.map(function(p){ return [p[0], p[1]]; })});
      ddSeries.push({label:'Benchmark (Rebal)', color:btBenchmarkColor(), dash:false,
        data: data.benchmark.rebalanced.drawdown_path_bps.map(function(p){ return [p.year, p.drawdown_bps]; })});
    }
    if(showNoRebal){
      wealthSeries.push({label:'Benchmark (Buy&Hold)', color:btBenchmarkColor(), dash:true,
        data: data.benchmark.no_rebalance.wealth_path_rappen.map(function(p){ return [p[0], p[1]]; })});
      ddSeries.push({label:'Benchmark (Buy&Hold)', color:btBenchmarkColor(), dash:true,
        data: data.benchmark.no_rebalance.drawdown_path_bps.map(function(p){ return [p.year, p.drawdown_bps]; })});
    }
  }

  btRenderLineChart(document.getElementById('bt-wealth-chart'), wealthSeries, {
    height: 240, yFormat: function(v){ return fmtNumber(Number(v||0)/100,0); },
    yMin: null, yMax: null,
    tipFormat: function(v){ return btFormatCHF(v); },
    tipDeltaFormat: function(diff, base){ var pct = base ? (diff/base*100) : 0; return fmtSignedPct(pct*100, 1); },
  });
  btRenderLineChart(document.getElementById('bt-drawdown-chart'), ddSeries, {
    height: 140, yFormat: function(v){ return fmtPct(v, 0); },
    yMin: null, yMax: 0, fillBelow: true, isDrawdown: true,
    tipFormat: function(v){ return fmtPct(v, 1); },
    tipDeltaFormat: function(diff){ return (diff>0&&Math.abs(diff)>=5?'+':'') + fmtNumber(diff/100, 1) + ' pp'; },
  });

  btRenderMetricsTable(data, showRebal, showNoRebal);
  btRenderWarnings(data.warnings || []);
}

function btRenderMetricsTable(data, showRebal, showNoRebal){
  var cols = [];
  if(data.soll && showRebal) cols.push({key:'soll_rebal', label:'SOLL Rebal', color:sollColor(), metrics: data.soll.rebalanced.metrics});
  if(data.soll && showNoRebal) cols.push({key:'soll_norebal', label:'SOLL Buy&Hold', color:sollColor(), dash:true, metrics: data.soll.no_rebalance.metrics});
  if(data.benchmark){
    if(showRebal) cols.push({key:'bm_rebal', label:'Benchmark Rebal', color:btBenchmarkColor(), metrics: data.benchmark.rebalanced.metrics});
    if(showNoRebal) cols.push({key:'bm_norebal', label:'Benchmark Buy&Hold', color:btBenchmarkColor(), dash:true, metrics: data.benchmark.no_rebalance.metrics});
  }
  var rows = [
    {label:'Total-Return',  fn: function(m){ return btSignedPctBps(m.total_return_bps); }, hi:'pos_neg'},
    {label:'CAGR (annualisiert)', fn: function(m){ return btSignedPctBps(m.cagr_bps, 1); }, hi:'pos_neg'},
    {label:'Volatilität (annualisiert)', fn: function(m){ return btFormatPctBps(m.vol_bps, 1); }},
    {label:'Sharpe-Ratio', fn: function(m){ return fmtSharpe(m.sharpe_x100/100); }},
    {label:'Max Drawdown', fn: function(m){ return fmtPct(-Math.abs(Number(m.max_drawdown_bps||0)), 1); }, neg:true},
    {label:'Bestes Jahr', fn: function(m){ return btSignedPctBps(m.best_year_bps) + (m.best_year_label ? ' (' + m.best_year_label + ')' : ''); }, hi:'pos'},
    {label:'Schlechtestes Jahr', fn: function(m){ return btSignedPctBps(m.worst_year_bps) + (m.worst_year_label ? ' (' + m.worst_year_label + ')' : ''); }, hi:'neg'},
    {label:'Win-Rate', fn: function(m){ return btFormatPctBps(m.win_rate_x100, 0) + ' (' + m.positive_years + '/' + m.years_count + ')'; }},
    {label:'Startwert', fn: function(m){ return btFormatCHF(m.start_value_rappen); }},
    {label:'Endwert', fn: function(m){ return btFormatCHF(m.end_value_rappen); }, hi:'bold'},
  ];

  var html = '<table style="width:100%;border-collapse:collapse;font-size:12px">';
  html += '<thead><tr style="background:var(--bg2)"><th style="padding:5px;text-align:left;border:1px solid var(--b1)">Kennzahl</th>';
  cols.forEach(function(c){
    html += '<th style="padding:5px;text-align:right;border:1px solid var(--b1)">'
      + '<span style="display:inline-block;width:10px;height:10px;background:'+c.color+';border-radius:50%;margin-right:5px;' + (c.dash ? 'border:1.5px dashed #fff;background:transparent;outline:2px solid '+c.color+';outline-offset:-2px;' : '') + '"></span>'
      + escapeHtml(c.label) + '</th>';
  });
  html += '</tr></thead><tbody>';
  rows.forEach(function(row){
    html += '<tr>';
    html += '<td style="padding:4px 6px;border:1px solid var(--b1);font-weight:600">' + escapeHtml(row.label) + '</td>';
    cols.forEach(function(c){
      var v = row.fn(c.metrics);
      var style = 'padding:4px 6px;border:1px solid var(--b1);text-align:right';
      if(row.hi === 'bold') style += ';font-weight:700';
      if(row.neg) style += ';color:var(--neg)';
      html += '<td style="'+style+'">' + escapeHtml(String(v)) + '</td>';
    });
    html += '</tr>';
  });
  html += '</tbody></table>';
  document.getElementById('bt-metrics-table').innerHTML = html;
}

// Sprint U-P17c (2026-05-22): Backtest-PDF mit aktuellem Modal-State
function downloadBacktestPdf(){
  var qs = [];
  var sy = document.getElementById('bt-start-year').value;
  var ey = document.getElementById('bt-end-year').value;
  if(sy) qs.push('start_year=' + encodeURIComponent(sy));
  if(ey) qs.push('end_year=' + encodeURIComponent(ey));
  if(document.getElementById('bt-bm-enable').checked){
    // Phase 4 (2026-06-09): Modus-Toggle Top-Level vs Sub-Asset
    var modeSubPdf = document.getElementById('bt-bm-mode-sub');
    if(modeSubPdf && modeSubPdf.checked){
      var subPctsPdf = btReadSubAssetPctInputs();
      var partsPdf = [];
      for(var k in subPctsPdf){
        partsPdf.push(k + ':' + Math.round(subPctsPdf[k] * 100));
      }
      if(partsPdf.length){
        qs.push('benchmark_sub_assets=' + encodeURIComponent(partsPdf.join(',')));
      }
    } else {
      var v = btReadBenchmarkPctInputs();
      // Inputs sind % (0..100). Backend will bps (0..10000) => *100.
      qs.push('benchmark_equities_bps=' + (v.eq * 100));
      qs.push('benchmark_bonds_bps=' + (v.bd * 100));
      qs.push('benchmark_real_estate_bps=' + (v.re * 100));
      qs.push('benchmark_alternatives_bps=' + (v.al * 100));
      qs.push('benchmark_liquidity_bps=' + (v.lq * 100));
    }
  }
  // Bug-#8a UI: Fees auch im PDF (Backend rendert Brutto/Netto-Block)
  var fees = btReadFeeBps();
  if(fees.strategy > 0) qs.push('strategy_fee_bps=' + fees.strategy);
  if(fees.benchmark > 0) qs.push('benchmark_fee_bps=' + fees.benchmark);
  qs.push('resolution=' + encodeURIComponent(btReadResolution()));
  downloadServerPdf('backtest', qs.length ? qs.join('&') : null);
}

function btRenderWarnings(warnings){
  var el = document.getElementById('bt-warnings');
  if(!el) return;
  if(!warnings || !warnings.length){ el.innerHTML = ''; return; }
  var html = '<div style="background:rgba(146,64,14,0.08);border-left:3px solid var(--neg);padding:8px 10px;border-radius:4px;margin-top:8px"><div style="font-size:12px;font-weight:700;color:var(--n8);margin-bottom:4px;text-transform:uppercase;letter-spacing:0.06em">Hinweise</div>';
  html += warnings.map(function(w){ return '<div style="font-size:12px;color:var(--n7);padding:2px 0">⚠ ' + escapeHtml(w) + '</div>'; }).join('');
  html += '</div>';
  el.innerHTML = html;
}

// ============================================================================
// SVG-Line-Chart (kein external dep). Pflegt eine konsistente x/y-Skala.
// ============================================================================
// AA-UX-COLORS-001: SOLL = Brand-Gold (sollColor), Benchmark = kuehles Schiefer-
// grau -- vorher Navy vs. Braun, jetzt Gold vs. Grau (auch bei Farbschwaeche
// klar getrennt; Gruen bleibt "besser als IST" vorbehalten).
function btBenchmarkColor(){ return _acIsDarkTheme()?'#9AA6B8':'#5A6878'; }
function btRenderLineChart(container, series, opts){
  opts = opts || {};
  container.innerHTML = '';
  container.style.position = 'relative';
  if(!series || !series.length){
    container.innerHTML = '<div style="text-align:center;color:var(--n5);font-size:12px;padding:24px">Keine Daten</div>';
    return;
  }
  var W = container.clientWidth || 1100;
  var H = opts.height || 240;
  var marginLeft = 60, marginRight = 16, marginTop = 16, marginBottom = 36;
  var innerW = W - marginLeft - marginRight;
  var innerH = H - marginTop - marginBottom;

  // x-Domäne: alle Years zusammen
  var allYears = [];
  var allYs = [];
  series.forEach(function(s){ s.data.forEach(function(pt){ allYears.push(pt[0]); allYs.push(pt[1]); }); });
  var xMin = arrMin( allYears);
  var xMax = arrMax( allYears);
  if(xMin === xMax) xMax = xMin + 1;

  // y-Domäne (mit Padding)
  var yMinRaw = (opts.yMin !== undefined && opts.yMin !== null) ? opts.yMin : arrMin( allYs);
  var yMaxRaw = (opts.yMax !== undefined && opts.yMax !== null) ? opts.yMax : arrMax( allYs);
  if(opts.isDrawdown){
    yMinRaw = Math.min(yMinRaw, 0);
    yMaxRaw = Math.max(yMaxRaw, 0);
  }
  var yRange = (yMaxRaw - yMinRaw) || Math.abs(yMaxRaw) || 1;
  var yPadding = yRange * 0.05;
  var yMin = yMinRaw - yPadding;
  var yMax = yMaxRaw + yPadding;
  if(opts.yMax === 0) yMax = Math.max(0, yPadding);

  function xPx(year){ return marginLeft + (year - xMin) / (xMax - xMin) * innerW; }
  function yPx(val){ return marginTop + (1 - (val - yMin) / (yMax - yMin)) * innerH; }

  var svg = '<svg viewBox="0 0 ' + W + ' ' + H + '" width="100%" height="' + H + '" preserveAspectRatio="none" style="display:block">';

  // Gridlines (5 horizontal)
  var nGrid = 5;
  for(var i=0; i<=nGrid; i++){
    var y = marginTop + (innerH * i / nGrid);
    var yVal = yMax - (yMax - yMin) * (i / nGrid);
    svg += '<line x1="' + marginLeft + '" y1="' + y + '" x2="' + (W - marginRight) + '" y2="' + y + '" stroke="#e2e8f0" stroke-width="0.5"/>';
    svg += '<text x="' + (marginLeft - 6) + '" y="' + (y + 3) + '" font-size="9" fill="#64748b" text-anchor="end" font-family="system-ui">' + (opts.yFormat ? opts.yFormat(yVal) : String(Math.round(yVal))) + '</text>';
  }
  // Zero line (für Drawdown)
  if(opts.isDrawdown){
    var y0 = yPx(0);
    svg += '<line x1="' + marginLeft + '" y1="' + y0 + '" x2="' + (W - marginRight) + '" y2="' + y0 + '" stroke="#64748b" stroke-width="1" stroke-dasharray="2 2"/>';
  }

  // X-Axis labels — ganzzahlige Jahre aus der numerischen Domäne ableiten
  // (Annual: ganze Jahre, Daily: float-Jahr-Labels wie 2020.5).
  var yearLo = Math.floor(xMin), yearHi = Math.ceil(xMax);
  var tickYears = [];
  for(var ty = yearLo; ty <= yearHi; ty++) tickYears.push(ty);
  var stride = tickYears.length <= 12 ? 1 : Math.ceil(tickYears.length / 12);
  tickYears.forEach(function(yr, idx){
    if((idx % stride === 0 || idx === tickYears.length-1) && yr >= xMin && yr <= xMax){
      var x = xPx(yr);
      svg += '<text x="' + x + '" y="' + (H - marginBottom + 14) + '" font-size="9" fill="#64748b" text-anchor="middle" font-family="system-ui">' + yr + '</text>';
    }
  });

  // Series als Polylines
  series.forEach(function(s){
    if(opts.fillBelow && opts.isDrawdown){
      // Area fill für Drawdown
      var areaPts = s.data.map(function(pt){ return xPx(pt[0]) + ',' + yPx(pt[1]); }).join(' ');
      var areaFirst = xPx(s.data[0][0]) + ',' + yPx(0);
      var areaLast = xPx(s.data[s.data.length-1][0]) + ',' + yPx(0);
      svg += '<polygon points="' + areaFirst + ' ' + areaPts + ' ' + areaLast + '" fill="' + s.color + '" fill-opacity="0.1" stroke="none"/>';
    }
    var pts = s.data.map(function(pt){ return xPx(pt[0]) + ',' + yPx(pt[1]); }).join(' ');
    svg += '<polyline points="' + pts + '" fill="none" stroke="' + s.color + '" stroke-width="1.8"'
        + (s.dash ? ' stroke-dasharray="5 3"' : '')
        + ' stroke-linejoin="round" stroke-linecap="round"/>';
  });

  // Legende oben rechts
  var legendX = marginLeft + 8;
  var legendY = marginTop + 12;
  series.forEach(function(s, idx){
    var yy = legendY + idx * 14;
    svg += '<line x1="' + legendX + '" y1="' + yy + '" x2="' + (legendX+18) + '" y2="' + yy + '" stroke="' + s.color + '" stroke-width="2"' + (s.dash ? ' stroke-dasharray="5 3"' : '') + '/>';
    svg += '<text x="' + (legendX+24) + '" y="' + (yy+3) + '" font-size="9.5" fill="#334155" font-family="system-ui">' + escapeHtml(s.label) + '</text>';
  });

  // Interaktiver Hover-Layer (Live-Tooltips fuer Kundengespraech):
  // Crosshair-Linie + Punkte pro Serie + transparentes Overlay-Rechteck,
  // das die Maus-Events ueber der Plot-Flaeche faengt.
  svg += '<g class="bt-cross-group" style="display:none;pointer-events:none">';
  svg += '<line class="bt-cross-line" x1="0" y1="' + marginTop + '" x2="0" y2="' + (marginTop + innerH) + '" stroke="#94a3b8" stroke-width="1" stroke-dasharray="3 3"/>';
  series.forEach(function(s){
    svg += '<circle class="bt-cross-dot" r="3.5" fill="#fff" stroke="' + s.color + '" stroke-width="2" cx="-99" cy="-99"/>';
  });
  svg += '</g>';
  svg += '<rect class="bt-cross-overlay" x="' + marginLeft + '" y="' + marginTop + '" width="' + innerW + '" height="' + innerH + '" fill="transparent" style="cursor:crosshair"/>';

  svg += '</svg>';
  container.innerHTML = svg;

  btAttachChartHover(container, {
    series: series, xMin: xMin, xMax: xMax, marginLeft: marginLeft,
    innerW: innerW, W: W, H: H, xPx: xPx, yPx: yPx,
    tipFormat: opts.tipFormat || opts.yFormat || function(v){ return fmtNumber(v,0); },
    tipDeltaFormat: opts.tipDeltaFormat || null,
    isDrawdown: !!opts.isDrawdown
  });
}

// Findet den Index des Datenpunkts mit x am naechsten zu targetX (lineare
// Suche, Serien haben <= ~260 Punkte).
function btNearestIdx(data, x){
  var best = 0, bestd = Infinity;
  for(var i=0; i<data.length; i++){
    var d = Math.abs(data[i][0] - x);
    if(d < bestd){ bestd = d; best = i; }
  }
  return best;
}

function btFormatHoverX(x){
  return Number.isInteger(x) ? String(x) : fmtNumber(x,1);
}

// Verkabelt Crosshair + Tooltip-Karte fuer einen gerenderten Chart.
function btAttachChartHover(container, meta){
  var svg = container.querySelector('svg');
  if(!svg) return;
  var overlay = svg.querySelector('.bt-cross-overlay');
  meta.group = svg.querySelector('.bt-cross-group');
  meta.line  = svg.querySelector('.bt-cross-line');
  meta.dots  = svg.querySelectorAll('.bt-cross-dot');
  if(!overlay || !meta.group || !meta.line) return;

  // Tooltip-Karte (innerHTML hat eine evtl. alte Karte bereits entfernt).
  var tip = document.createElement('div');
  tip.className = 'bt-cross-tip';
  tip.style.cssText = 'position:absolute;pointer-events:none;display:none;z-index:50;'
    + 'background:#fff;border:1px solid #cbd5e1;border-radius:6px;'
    + 'box-shadow:0 4px 14px rgba(0,0,0,0.12);padding:7px 9px;font-size:12px;'
    + 'color:#1e293b;font-family:system-ui;min-width:130px';
  container.appendChild(tip);
  meta.tip = tip;

  function onMove(ev){
    var rect = svg.getBoundingClientRect();
    if(!rect.width) return;
    var sx = (ev.clientX - rect.left) / rect.width * meta.W;
    var yr = meta.xMin + (sx - meta.marginLeft) / meta.innerW * (meta.xMax - meta.xMin);
    if(yr < meta.xMin) yr = meta.xMin;
    if(yr > meta.xMax) yr = meta.xMax;

    // Crosshair an den naechsten Punkt der ersten Serie snappen.
    var base = meta.series[0].data;
    if(!base || !base.length) return;
    var targetX = base[btNearestIdx(base, yr)][0];
    var cx = meta.xPx(targetX);
    meta.line.setAttribute('x1', cx);
    meta.line.setAttribute('x2', cx);
    meta.group.style.display = '';

    var rows = [], firstVal = null;
    meta.series.forEach(function(s, i){
      var idx = btNearestIdx(s.data, targetX);
      var pt = s.data[idx];
      var dot = meta.dots[i];
      if(pt && dot){ dot.setAttribute('cx', meta.xPx(pt[0])); dot.setAttribute('cy', meta.yPx(pt[1])); dot.style.display = ''; }
      else if(dot){ dot.style.display = 'none'; }
      var val = pt ? pt[1] : null;
      if(i === 0) firstVal = val;
      var valStr = (val !== null) ? meta.tipFormat(val) : '–';
      var deltaStr = '';
      if(i > 0 && val !== null && firstVal !== null){
        var diff = val - firstVal;
        deltaStr = meta.tipDeltaFormat ? meta.tipDeltaFormat(diff, firstVal)
                                       : ((diff >= 0 ? '+' : '') + meta.tipFormat(diff));
      }
      rows.push('<div style="display:flex;align-items:center;gap:6px;margin-top:2px">'
        + '<span style="width:8px;height:8px;border-radius:50%;background:' + s.color + ';display:inline-block;flex:none"></span>'
        + '<span style="flex:1">' + escapeHtml(s.label) + '</span>'
        + '<span style="font-weight:600;white-space:nowrap">' + valStr + '</span>'
        + (deltaStr ? '<span style="color:#64748b;min-width:48px;text-align:right;white-space:nowrap">' + deltaStr + '</span>' : '')
        + '</div>');
    });

    tip.innerHTML = '<div style="font-weight:700;margin-bottom:3px;border-bottom:1px solid #e2e8f0;padding-bottom:3px">'
      + btFormatHoverX(targetX) + '</div>' + rows.join('');
    tip.style.display = 'block';

    var crect = container.getBoundingClientRect();
    var px = ev.clientX - crect.left + 14;
    var py = ev.clientY - crect.top + 12;
    var tw = tip.offsetWidth, th = tip.offsetHeight;
    if(px + tw > container.clientWidth) px = ev.clientX - crect.left - tw - 14;
    if(px < 0) px = 4;
    if(py + th > container.clientHeight) py = container.clientHeight - th - 4;
    if(py < 0) py = 4;
    tip.style.left = px + 'px';
    tip.style.top  = py + 'px';
  }
  function onLeave(){ meta.group.style.display = 'none'; tip.style.display = 'none'; }

  overlay.addEventListener('mousemove', onMove);
  overlay.addEventListener('mouseleave', onLeave);
}

// ADMIN-HOUSE-MATRIX-PERCENT-001 (CIO-Entscheid 2): Electron unterstuetzt
// den nativen Eingabedialog nicht -- der Einstieg "Aktive klonen & bearbeiten" war dort
// blockiert. Name jetzt ueber die bestehende Modal-Komponente (om/cm). Das
// Overlay wird am <body> angehaengt, damit es ueber dem Admin-Modal liegt.
function adminPolicyEnsureCloneModal(){
  var existing = document.getElementById('m-policy-clone');
  if(existing) return existing;
  var wrap = document.createElement('div');
  wrap.id = 'm-policy-clone';
  wrap.className = 'overlay';
  wrap.innerHTML = '<div class="modal" role="dialog" aria-modal="true" aria-labelledby="m-policy-clone-title" style="max-width:440px">'
    + '<div class="mhd"><div class="mtitle" id="m-policy-clone-title">Aktive Policy klonen</div><button class="mx" type="button" aria-label="Schliessen" onclick="cm(\'m-policy-clone\')">&#10005;</button></div>'
    + '<div class="mbody">'
    + '<label for="policy-clone-name" style="display:block;font-size:12px;color:var(--n6);margin-bottom:4px">Name der geklonten Variante</label>'
    + '<input class="fi" id="policy-clone-name" maxlength="120" autocomplete="off" style="width:100%" onkeydown="if(event.key===\'Enter\'){event.preventDefault();adminPolicyCloneConfirm();}">'
    + '<div id="policy-clone-error" role="alert" style="font-size:12px;color:var(--neg);margin-top:6px"></div>'
    + '</div>'
    + '<div class="mfooter"><button class="btn" type="button" onclick="cm(\'m-policy-clone\')">Abbrechen</button><button class="btn-p" type="button" id="btn-policy-clone-confirm" onclick="adminPolicyCloneConfirm()">Klonen &amp; bearbeiten</button></div>'
    + '</div>';
  document.body.appendChild(wrap);
  return wrap;
}

function adminPolicyCloneActive(){
  var active = (adminPolicyState.policies || []).find(function(p){ return p.is_current; });
  if(!active){
    try { if(window.showAppError) showAppError('Keine aktive Policy gefunden. Bitte zuerst Policies laden.'); } catch(e){}
    return;
  }
  adminPolicyState.cloneSourceId = active.id;
  adminPolicyEnsureCloneModal();
  var input = document.getElementById('policy-clone-name');
  var err = document.getElementById('policy-clone-error');
  var btn = document.getElementById('btn-policy-clone-confirm');
  if(input) input.value = active.policy_name + ' (Kopie)';
  if(err) err.textContent = '';
  if(btn) btn.disabled = false;
  om('m-policy-clone');
  try { if(input){ input.focus(); input.select(); } } catch(e){}
}

async function adminPolicyCloneConfirm(){
  var input = document.getElementById('policy-clone-name');
  var err = document.getElementById('policy-clone-error');
  var btn = document.getElementById('btn-policy-clone-confirm');
  var name = String((input && input.value) || '').trim();
  if(!name){ if(err) err.textContent = 'Bitte einen Namen eingeben.'; return; }
  if(name.length > 120){ if(err) err.textContent = 'Höchstens 120 Zeichen.'; return; }
  var sourceId = adminPolicyState.cloneSourceId;
  if(!sourceId){ if(err) err.textContent = 'Keine aktive Policy gewählt.'; return; }
  if(btn) btn.disabled = true;
  try {
    var clone = await API.post('/admin/optimizer-policies/' + encodeURIComponent(sourceId) + '/clone?new_name=' + encodeURIComponent(name), {});
    cm('m-policy-clone');
    try { if(window.showAppSuccess) showAppSuccess('Variante geklont: ' + clone.policy_name + ' v' + clone.version); } catch(e){}
    await adminLoadPolicies(true);
    await adminPolicyOpen(clone.id);
  } catch(e){
    if(err) err.textContent = 'Klonen fehlgeschlagen: ' + (e && (e.detail||e.message) || '?');
  } finally {
    if(btn) btn.disabled = false;
  }
}

async function loadAdminAnnualReturns() {
  var gridEl = document.getElementById('admin-ar-grid');
  var errEl  = document.getElementById('admin-ar-error');
  if (!gridEl) return;
  gridEl.innerHTML = '<span style="color:var(--n4);font-size:12px">Wird geladen…</span>';
  if (errEl) errEl.style.display = 'none';
  try {
    var data = await API.get('/admin/system/annual-returns');
    var ACS = ['Aktien','Obligationen','Immobilien','Liquiditaet','Alternative'];
    var years = Object.keys(data).map(Number).sort(function(a,b){return b-a;});
    // Add current year if missing
    var curYear = new Date().getFullYear();
    if (years.indexOf(curYear) === -1) years.unshift(curYear);
    var html = '<table style="border-collapse:collapse;width:100%;">';
    html += '<thead><tr style="background:var(--bg2);">';
    html += '<th style="padding:5px 8px;font-size:12px;text-align:left;color:var(--n4);font-weight:600;border-bottom:1px solid var(--b1);">Jahr</th>';
    ACS.forEach(function(ac) {
      html += '<th style="padding:5px 8px;font-size:12px;text-align:right;color:var(--n4);font-weight:600;border-bottom:1px solid var(--b1);">' + ac + '</th>';
    });
    html += '</tr></thead><tbody>';
    years.forEach(function(y) {
      html += '<tr style="border-bottom:1px solid var(--b1);">';
      html += '<td style="padding:5px 8px;font-size:12px;color:var(--n5);font-weight:600;">' + y + '</td>';
      ACS.forEach(function(ac) {
        var val = (data[String(y)] && data[String(y)][ac] != null) ? data[String(y)][ac].return_bps : '';
        html += '<td style="padding:3px 4px;"><input type="number" step="1" class="fi" data-ar-year="' + y + '" data-ar-ac="' + ac + '" value="' + val + '" placeholder="BPS" style="font-size:11px;text-align:right;width:80px;padding:3px 6px;"></td>';
      });
      html += '</tr>';
    });
    html += '</tbody></table>';
    gridEl.innerHTML = html;
  } catch(e) {
    gridEl.innerHTML = '';
    if (errEl) { errEl.textContent = 'Fehler: ' + (e.message||e); errEl.style.display='block'; }
  }
}

// Sprint U-P11a (2026-05-22): Annual-Returns aus Marktdaten füllen
async function backfillAdminAnnualReturns() {
  var btn = document.getElementById('btn-admin-ar-backfill');
  var errEl = document.getElementById('admin-ar-error');
  var gapsOnly = !!(document.getElementById('admin-ar-gaps-only') || {}).checked;
  if (!(await adminConfirmRisk(
    'Annual-Returns aus Marktdaten laden?',
    'Lädt die letzten 20 Jahre via yfinance/stooq (USD-Total-Return-Approximation). '
      + (gapsOnly ? 'Nur fehlende Werte werden ergänzt — manuell gepflegte Zellen bleiben erhalten.'
                  : 'ACHTUNG: Bestehende Werte (auch manuell gepflegte) werden überschrieben.')
  ))) return;
  if (btn) { btn.disabled = true; btn.textContent = 'Lädt…'; }
  if (errEl) errEl.style.display = 'none';
  try {
    // overwrite ist Query-Param (kein Body-Model) — siehe routers/system.py.
    var res = await API.post('/admin/system/annual-returns/backfill?overwrite=' + (gapsOnly ? 'false' : 'true'), {});
    var s = (res && res.summary) || {rows_written:0, error_count:0};
    var msg = 'Backfill abgeschlossen: ' + (s.rows_written||0) + ' Werte geschrieben';
    if (s.error_count) msg += ', ' + s.error_count + ' Fehler';
    if (res && res.errors && res.errors.length) {
      var sample = res.errors.slice(0,3).map(function(e){
        return (e.year ? e.year+' ' : '') + (e.asset_class||'') + ': ' + (e.reason||'?');
      }).join(' | ');
      msg += '. Beispiele: ' + sample;
    }
    if (window.showAppSuccess) showAppSuccess(msg, {title:'Marktdaten-Backfill'});
    else uiAlert({level:'success',message:msg});
    await loadAdminAnnualReturns();
  } catch(e) {
    var reason = (e && (e.detail||e.message)) || 'unbekannter Fehler';
    if (errEl) { errEl.textContent = 'Backfill fehlgeschlagen: ' + reason; errEl.style.display = 'block'; }
    if (window.showAppError) showAppError('Backfill fehlgeschlagen: ' + reason);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Aus Marktdaten füllen'; }
  }
}

function adminAssetClassPriceKeys() {
  return ['Aktien','Obligationen','Immobilien','Alternative','Liquiditaet'];
}

function adminAssetClassPriceLabel(assetClass) {
  return assetClass === 'Liquiditaet' ? 'Liquidität' : assetClass;
}

function formatAdminAssetClassPriceDate(value) {
  if (!value) return 'n/a';
  var text = String(value);
  var match = text.match(/^(\d{4})-(\d{2})-(\d{2})/);
  if (match) return match[3] + '.' + match[2] + '.' + match[1];
  return text;
}

function setAdminAssetClassPriceError(message) {
  var errEl = document.getElementById('admin-acp-error');
  if (!errEl) return;
  if (message) {
    errEl.textContent = message;
    errEl.style.display = 'block';
  } else {
    errEl.textContent = '';
    errEl.style.display = 'none';
  }
}

function renderAdminAssetClassPriceStatus(payload) {
  var summaryEl = document.getElementById('admin-acp-summary');
  var gridEl = document.getElementById('admin-acp-grid');
  if (!summaryEl && !gridEl) return;
  var coverage = (payload && payload.coverage) || {};
  var keys = adminAssetClassPriceKeys();
  var complete = !!(payload && payload.complete);
  var loaded = 0;
  var totalPoints = 0;
  keys.forEach(function(ac) {
    var row = coverage[ac] || {};
    var points = Number(row.points || 0);
    if (points > 0) loaded++;
    totalPoints += isFinite(points) ? points : 0;
  });
  if (summaryEl) {
    summaryEl.innerHTML = adminPill(complete ? 'vollständig' : 'Lücken', complete ? 'ok' : 'warn')
      + '<span style="margin-left:8px">' + loaded + ' von ' + keys.length + ' Anlageklassen mit Tagesdaten. '
      + fmtLocaleCH(totalPoints) + ' Datenpunkte insgesamt.</span>';
  }
  if (gridEl) {
    gridEl.innerHTML = keys.map(function(ac) {
      var row = coverage[ac] || {};
      var points = Number(row.points || 0);
      var hasData = points > 0;
      var first = formatAdminAssetClassPriceDate(row.first);
      var last = formatAdminAssetClassPriceDate(row.last);
      return '<div class="admin-metric-panel">'
        + '<div class="admin-metric-label">' + escapeHtml(adminAssetClassPriceLabel(ac)) + '</div>'
        + '<div class="admin-metric-value">' + (hasData ? fmtLocaleCH(points) : '0') + '</div>'
        + '<div class="admin-metric-meta">' + escapeHtml(first) + ' bis ' + escapeHtml(last) + '</div>'
        + '</div>';
    }).join('');
  }
}

async function loadAdminAssetClassPriceStatus(showLog) {
  var summaryEl = document.getElementById('admin-acp-summary');
  var gridEl = document.getElementById('admin-acp-grid');
  var btn = document.getElementById('btn-admin-acp-load');
  if (!summaryEl && !gridEl) return null;
  setAdminAssetClassPriceError('');
  if (summaryEl) summaryEl.textContent = 'Status wird geladen...';
  if (gridEl) gridEl.innerHTML = '';
  if (btn) { btn.disabled = true; btn.textContent = 'Lädt...'; }
  try {
    var data = await API.get('/admin/system/asset-class-prices/status');
    renderAdminAssetClassPriceStatus(data);
    if (showLog) showAdminResult('OK: Tageskurs-Abdeckung aktualisiert', false);
    return data;
  } catch(e) {
    var msg = parseApiError(e, 'Tageskurs-Status konnte nicht geladen werden.');
    if (summaryEl) summaryEl.textContent = 'Status nicht verfügbar.';
    setAdminAssetClassPriceError(msg);
    if (showLog) showAdminResult('Warnung: ' + msg, true);
    return null;
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Status laden'; }
  }
}

async function backfillAdminAssetClassPrices() {
  var btn = document.getElementById('btn-admin-acp-backfill');
  var summaryEl = document.getElementById('admin-acp-summary');
  var gapsOnly = !!(document.getElementById('admin-acp-gaps-only') || {}).checked;
  if (!(await adminConfirmRisk(
    'Tageskurse aus Marktdaten füllen?',
    'Lädt bis zu 20 Jahre tägliche Asset-Class-Preise via Marktdaten-Aggregator. Das kann länger dauern. '
      + (gapsOnly ? 'Nur fehlende Tagespunkte werden ergänzt.' : 'Bestehende Tagespunkte werden aktualisiert.')
  ))) return;
  setAdminAssetClassPriceError('');
  if (btn) { btn.disabled = true; btn.textContent = 'Lädt...'; }
  if (summaryEl) summaryEl.textContent = 'Daily-Backfill läuft. Bitte warten...';
  try {
    // overwrite ist Query-Param (kein Body-Model) — siehe routers/system.py.
    var res = await API.fetch('/admin/system/asset-class-prices/backfill?overwrite=' + (gapsOnly ? 'false' : 'true'), {
      method: 'POST',
      body: JSON.stringify({}),
      timeoutMs: 120000
    });
    renderAdminAssetClassPriceStatus(res);
    var s = (res && res.summary) || {rows_written:0, rows_skipped:0, error_count:0};
    var msg = 'Daily-Backfill abgeschlossen: ' + fmtLocaleCH((s.rows_written || 0)) + ' Tagespunkte geschrieben';
    if (s.rows_skipped) msg += ', ' + fmtLocaleCH(Number(s.rows_skipped || 0)) + ' übersprungen';
    if (s.error_count) msg += ', ' + s.error_count + ' Fehler';
    if (res && res.errors && res.errors.length) {
      var sample = res.errors.slice(0,3).map(function(e){
        return (e.asset_class || 'Asset-Klasse') + ': ' + (e.reason || e.error || '?');
      }).join(' | ');
      msg += '. Beispiele: ' + sample;
    }
    if (window.showAppSuccess) showAppSuccess(msg, {title:'Daily-Backfill'});
    else uiAlert({level:'success',message:msg});
    showAdminResult('OK: ' + msg, false);
    await loadAdminAssetClassPriceStatus(false);
  } catch(e) {
    var reason = parseApiError(e, 'Daily-Backfill fehlgeschlagen.');
    setAdminAssetClassPriceError('Backfill fehlgeschlagen: ' + reason);
    if (window.showAppError) showAppError('Daily-Backfill fehlgeschlagen: ' + reason, {title:'Marktdaten'});
    showAdminResult('Warnung: Daily-Backfill fehlgeschlagen: ' + reason, true);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Aus Marktdaten füllen'; }
  }
}

async function saveAdminAnnualReturns() {
  var btn = document.getElementById('btn-admin-ar-save');
  var errEl = document.getElementById('admin-ar-error');
  if (!(await adminConfirmRisk(
    'Historische Jahresrenditen speichern?',
    'Diese Werte verändern die theoretische Drift seit Strategie-Snapshot und können historische Review-Ampeln rückwirkend beeinflussen.'
  ))) return;
  if (btn) { btn.disabled = true; btn.textContent = 'Speichert…'; }
  if (errEl) errEl.style.display = 'none';
  var inputs = document.querySelectorAll('[data-ar-year][data-ar-ac]');
  var errors = [];
  var saved = 0;
  var promises = [];
  inputs.forEach(function(inp) {
    var val = inp.value.trim();
    if (val === '') return;
    var bps = parseInt(val, 10);
    if (isNaN(bps)) { errors.push('Ungültiger Wert für ' + inp.dataset.arAc + ' ' + inp.dataset.arYear); return; }
    var year = inp.dataset.arYear;
    var ac   = inp.dataset.arAc;
    promises.push(
      API.put('/admin/system/annual-returns/' + year + '/' + ac, { return_bps: bps, source: 'admin' })
        .then(function(){ saved++; })
        .catch(function(e){ errors.push(ac + ' ' + year + ': ' + (e.message||e)); })
    );
  });
  await Promise.allSettled(promises);
  if (btn) { btn.disabled = false; btn.textContent = 'Speichern'; }
  if (errors.length) {
    if (errEl) { errEl.textContent = errors.join('\n'); errEl.style.display = 'block'; }
  } else {
    showAdminResult('\u2713 ' + saved + ' Jahresrenditen gespeichert.', false);
  }
}

async function openAdminModal() {
  om('m-admin');
  adminShowSection('sec-health');
  adminUpdateNewUserRoleHint();
  ensureAdminCapitalMarketBindings();
  if (!getInputValue('admin-cma-name').trim()) loadAdminCapitalMarketAssumptionDefaults(true);
  var shadowAggregatePanel = document.getElementById('sec-shadow-comparison-aggregate');
  try {
    await Promise.allSettled([
      adminRefreshMarketStatus(false),
      adminLoadSystemHealth(false),
      adminUpdateStatus(true),
      loadAdminUserList(),
      loadAdminCapitalMarketAssumptions(false),
      loadAdminAnnualReturns(),
      loadAdminAssetClassPriceStatus(false),
      loadAdminAuditLog(0),
      loadMarketDataStatus(false)
    ]);
    renderAdminDashboard();
    startMarketDataPolling();
    if (shadowAggregatePanel && shadowAggregatePanel.style.display !== 'none') {
      loadShadowAggregate(false);
    }
  } catch(e) {}
  normalizeVisibleMojibake(document.getElementById('m-admin')||document.body);
}

var _marketDataPollTimer = null;

function startMarketDataPolling() {
  if (_marketDataPollTimer) return;
  _marketDataPollTimer = setInterval(function() {
    var modal = document.getElementById('m-admin');
    if (!modal || modal.style.display === 'none' || modal.style.display === '') {
      stopMarketDataPolling();
      return;
    }
    loadMarketDataStatus(false);
  }, 60000);
}

function stopMarketDataPolling() {
  if (_marketDataPollTimer) {
    clearInterval(_marketDataPollTimer);
    _marketDataPollTimer = null;
  }
}

async function loadMarketDataStatus(showLog) {
  var btn = document.getElementById('btn-admin-mdata-refresh');
  if (btn) { btn.disabled = true; btn.textContent = 'Lädt...'; }
  try {
    var status = await API.get('/admin/market-data/status');
    renderMarketDataStatus(status);
    if (showLog) showAdminResult('Datenpipeline-Status aktualisiert', false);
  } catch(e) {
    var msg = parseApiError(e, 'Datenpipeline-Status konnte nicht geladen werden.');
    renderMarketDataStatusError(msg);
    if (showLog) showAdminResult(msg, true);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Aktualisieren'; }
  }
}

function renderMarketDataStatusError(msg) {
  var setText = function(id, t) { var el = document.getElementById(id); if (el) el.textContent = t; };
  setText('admin-mdata-providers', msg);
  setText('admin-mdata-cache', '');
  setText('admin-mdata-validation', '');
  setText('admin-mdata-jobs', '');
  setText('admin-mdata-meta', '');
}

function renderMarketDataStatus(status) {
  if (!status) { renderMarketDataStatusError('Keine Daten'); return; }
  var providers = Array.isArray(status.providers_health) ? status.providers_health : [];
  var providersHtml = providers.length === 0
    ? '<div class="admin-metric-meta">Keine Provider konfiguriert</div>'
    : providers.map(function(p) {
        var dot = p.healthy
          ? '<span class="admin-badge ok no-dot">OK</span>'
          : '<span class="admin-badge danger no-dot">Fehler</span>';
        var detail = '';
        if (!p.healthy) {
          var bits = [];
          if (p.reason) bits.push(escapeHtml(String(p.reason)));
          if (Number(p.consecutive_errors) > 0) bits.push(Number(p.consecutive_errors) + ' Fehler in Folge');
          if (p.unhealthy_until) bits.push('gesperrt bis ' + escapeHtml(String(p.unhealthy_until).replace('T', ' ').substring(0, 16)));
          if (bits.length) detail = '<div class="admin-metric-meta" style="margin-top:1px">' + bits.join(' · ') + '</div>';
        }
        return '<div style="padding:3px 0"><div style="display:flex;justify-content:space-between;align-items:center;gap:8px"><span>' + escapeHtml(String(p.name || '?')) + '</span>' + dot + '</div>' + detail + '</div>';
      }).join('');
  var pEl = document.getElementById('admin-mdata-providers');
  if (pEl) pEl.innerHTML = providersHtml;
  var cfgEl = document.getElementById('admin-mdata-providers-config');
  if (cfgEl) cfgEl.textContent = String(status.providers_config || '—');

  var cache = status.cache || {};
  var byKind = cache.by_kind || {};
  var kinds = Object.keys(byKind);
  var cacheHtml = kinds.length === 0
    ? '<div class="admin-metric-meta">Cache leer</div>'
    : kinds.map(function(k) {
        var b = byKind[k] || {};
        var valid = Number(b.valid || 0);
        var expired = Number(b.expired || 0);
        var total = Number(b.total || 0);
        return '<div style="display:flex;justify-content:space-between;padding:2px 0">'
          + '<span>' + escapeHtml(k) + '</span>'
          + '<span class="admin-metric-meta" style="margin-top:0">' + valid + ' / ' + expired + ' / ' + total + '</span>'
          + '</div>';
      }).join('');
  var cEl = document.getElementById('admin-mdata-cache');
  if (cEl) cEl.innerHTML = cacheHtml;

  var logs = Array.isArray(status.recent_validations) ? status.recent_validations : [];
  var alertCount = logs.filter(function(l) { return !!l.is_alert; }).length;
  var validationHtml;
  if (logs.length === 0) {
    validationHtml = '<div class="admin-metric-meta">Keine Validation-Logs</div>';
  } else if (alertCount === 0) {
    validationHtml = '<div><span class="admin-pill ok">OK</span><span style="margin-left:7px">' + logs.length + ' Checks &middot; 0 Alerts</span></div>';
  } else {
    validationHtml = '<div><span class="admin-pill danger">' + alertCount + ' Alerts</span></div>'
      + '<div class="admin-metric-meta">von ' + logs.length + ' letzten Checks</div>';
  }
  var vEl = document.getElementById('admin-mdata-validation');
  if (vEl) vEl.innerHTML = validationHtml;

  var jobs = Array.isArray(status.scheduler_jobs) ? status.scheduler_jobs : [];
  var jobsHtml = jobs.length === 0
    ? '<div class="admin-metric-meta">Scheduler inaktiv</div>'
    : jobs.map(function(j) {
        var next = j.next_run_at ? String(j.next_run_at).replace('T', ' ').substring(0, 19) : '—';
        return '<div style="display:flex;justify-content:space-between;padding:1px 0">'
          + '<span>' + escapeHtml(String(j.id || '?')) + '</span>'
          + '<span class="admin-metric-meta" style="margin-top:0">' + escapeHtml(next) + '</span>'
          + '</div>';
      }).join('');
  var jEl = document.getElementById('admin-mdata-jobs');
  if (jEl) jEl.innerHTML = jobsHtml;

  // Redesign 2026-06-10: recent_validations als Tabelle rendern (Backend lieferte
  // die Daten schon, Frontend hat sie bisher weggeworfen).
  var vtEl = document.getElementById('admin-mdata-validation-table');
  if (vtEl) {
    if (!logs.length) {
      vtEl.innerHTML = '<div class="admin-metric-meta">Keine Cross-Validation-Logs vorhanden.</div>';
    } else {
      var vrows = logs.map(function(l) {
        var d = String(l.on_date || l.checked_at || '').replace('T', ' ').substring(0, 10);
        var nprov = Array.isArray(l.providers) ? l.providers.length : 0;
        var diff = Number(l.diff_bps || 0), thr = Number(l.threshold_bps || 0);
        var badge = l.is_alert ? '<span class="admin-badge danger no-dot">Alert</span>' : '<span class="admin-badge ok no-dot">ok</span>';
        var diffCls = l.is_alert ? 'color:var(--neg);font-weight:600' : '';
        return '<tr><td>' + escapeHtml(String(l.symbol || '?')) + '</td>'
          + '<td>' + escapeHtml(d) + '</td>'
          + '<td class="admin-num">' + nprov + '</td>'
          + '<td class="admin-num">' + (l.median_close != null ? escapeHtml(String(l.median_close)) : '—') + '</td>'
          + '<td class="admin-num" style="' + diffCls + '">' + fmtPct(diff,2) + ' / ' + fmtPct(thr,2) + '</td>'
          + '<td style="text-align:right">' + badge + '</td></tr>';
      }).join('');
      vtEl.innerHTML = '<div class="admin-tbl-wrap" style="max-height:240px"><table class="admin-tbl"><thead><tr>'
        + '<th>Symbol</th><th>Datum</th><th class="admin-num">Provider</th><th class="admin-num">Median</th><th class="admin-num">Δ / Schwelle</th><th style="text-align:right">Status</th>'
        + '</tr></thead><tbody>' + vrows + '</tbody></table></div>';
    }
  }

  var meta = document.getElementById('admin-mdata-meta');
  if (meta) meta.textContent = 'Stand: ' + String(status.generated_at || '').replace('T', ' ').replace('Z', ' UTC');
}

async function loadShadowAggregate(showSpinner=true) {
  var btn = document.getElementById('btn-admin-shadow-aggregate-refresh');
  var meta = document.getElementById('admin-shadow-aggregate-meta');
  if (btn && showSpinner) { btn.disabled = true; btn.textContent = 'Lädt …'; }
  if (meta) meta.textContent = showSpinner ? 'Schattenvergleich wird geladen …' : meta.textContent;
  try {
    var data = await API.get('/admin/system/shadow-comparison-aggregate');
    renderShadowAggregate(data);
    if (showSpinner) showAdminResult('Shadow-Vergleich Aggregat aktualisiert', false);
  } catch(e) {
    var msg = parseApiError(e, 'Shadow-Vergleich Aggregat konnte nicht geladen werden.');
    renderShadowAggregateError(msg);
    if (showSpinner) showAdminResult(msg, true);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Reload'; }
  }
}

function shadowAggregateTone(verdict) {
  var v = String(verdict || '').toLowerCase();
  if (v === 'green') return 'ok';
  if (v === 'yellow') return 'warn';
  if (v === 'red') return 'danger';
  return '';
}

function shadowAggregateLabel(verdict) {
  var v = String(verdict || '').toLowerCase();
  if (v === 'green') return 'GREEN';
  if (v === 'yellow') return 'YELLOW';
  if (v === 'red') return 'RED';
  return 'n/a';
}

function renderShadowAggregateError(error) {
  var msg = String(error || 'Shadow-Vergleich Aggregat konnte nicht geladen werden.');
  var status = document.getElementById('admin-shadow-aggregate-status-pill');
  if (status) {
    status.className = 'admin-pill danger';
    status.textContent = 'Fehler';
  }
  ['green','yellow','red'].forEach(function(key) {
    setText('admin-shadow-' + key + '-count', '-');
    setText('admin-shadow-' + key + '-pct', '-');
    var ex = document.getElementById('admin-shadow-examples-' + key);
    if (ex) ex.innerHTML = '<div class="admin-risk-note danger">' + escapeHtml(msg) + '</div>';
  });
  setText('admin-shadow-default-reason', msg);
  setText('admin-shadow-aggregate-meta', '');
  var badge = document.getElementById('admin-shadow-default-badge');
  if (badge) badge.className = 'admin-pill danger';
  setText('admin-shadow-default-badge', 'Default-Wechsel blockiert');
  var errors = document.getElementById('admin-shadow-aggregate-errors');
  if (errors) {
    errors.style.display = 'block';
    errors.innerHTML = '<strong>Fehler</strong>' + escapeHtml(msg);
  }
}

function renderShadowAggregate(data) {
  data = data || {};
  var counts = data.counts || {};
  var percentages = data.percentages || {};
  var examples = data.examples || {};
  var ready = !!data.default_switch_ready;
  var reason = String(data.default_switch_reason || '');
  var total = Number(counts.total || percentages.total || 0);
  var topVerdict = 'green';
  if (Number(counts.red || 0) > 0) topVerdict = 'red';
  else if (!ready || Number(counts.yellow || 0) > 0) topVerdict = 'yellow';

  var status = document.getElementById('admin-shadow-aggregate-status-pill');
  if (status) {
    status.className = 'admin-pill ' + shadowAggregateTone(topVerdict);
    status.textContent = ready ? 'Default-Wechsel freigegeben' : 'Default-Wechsel blockiert';
  }
  var badge = document.getElementById('admin-shadow-default-badge');
  if (badge) {
    badge.className = 'admin-pill ' + (ready ? 'ok' : 'warn');
    badge.textContent = ready ? 'Default-Wechsel freigegeben' : 'Default-Wechsel blockiert';
  }
  setText('admin-shadow-default-reason', ready ? 'Default-Wechsel freigegeben: ' + reason : 'Default-Wechsel blockiert: ' + reason);
  setText('admin-shadow-aggregate-meta', String(total) + ' Mandat(e) mit Shadow-Vergleich');

  // Redesign 2026-06-10: erklaerender Empty-State statt stiller Nullen bei total=0.
  var shadowEmpty = document.getElementById('admin-shadow-empty');
  var shadowCountsGrid = document.getElementById('admin-shadow-counts-grid');
  var shadowExamplesGrid = document.getElementById('admin-shadow-examples-grid');
  var shadowIsEmpty = total === 0;
  if (shadowEmpty) shadowEmpty.style.display = shadowIsEmpty ? 'flex' : 'none';
  if (shadowCountsGrid) shadowCountsGrid.style.display = shadowIsEmpty ? 'none' : '';
  if (shadowExamplesGrid) shadowExamplesGrid.style.display = shadowIsEmpty ? 'none' : '';

  // Redesign 2026-06-10: GREEN/YELLOW/RED als gestapelter Balken (visuelle Verteilung).
  var shadowBar = document.getElementById('admin-shadow-bar');
  if (shadowBar) {
    if (shadowIsEmpty) {
      shadowBar.innerHTML = '';
    } else {
      var g = Number(counts.green || 0), y = Number(counts.yellow || 0), r = Number(counts.red || 0);
      var tot = (g + y + r) || 1;
      shadowBar.innerHTML = '<div class="admin-stacked-bar">'
        + '<div class="admin-stacked-seg" style="width:' + (g / tot * 100).toFixed(1) + '%;background:var(--pos)" title="GREEN ' + g + '"></div>'
        + '<div class="admin-stacked-seg" style="width:' + (y / tot * 100).toFixed(1) + '%;background:var(--warn)" title="YELLOW ' + y + '"></div>'
        + '<div class="admin-stacked-seg" style="width:' + (r / tot * 100).toFixed(1) + '%;background:var(--neg)" title="RED ' + r + '"></div>'
        + '</div>'
        + '<div style="display:flex;gap:12px;margin-top:5px;font-size:12px;color:var(--n5)">'
        + '<span><span style="display:inline-block;width:8px;height:8px;border-radius:2px;background:var(--pos);margin-right:3px"></span>GREEN ' + g + '</span>'
        + '<span><span style="display:inline-block;width:8px;height:8px;border-radius:2px;background:var(--warn);margin-right:3px"></span>YELLOW ' + y + '</span>'
        + '<span><span style="display:inline-block;width:8px;height:8px;border-radius:2px;background:var(--neg);margin-right:3px"></span>RED ' + r + '</span>'
        + '</div>';
    }
  }

  ['green','yellow','red'].forEach(function(key) {
    setText('admin-shadow-' + key + '-count', String(Number(counts[key] || 0)));
    setText('admin-shadow-' + key + '-pct', AresRounding.formatPercent(Number(percentages[key] || 0),1,{typography:'screen'}));
    var ex = document.getElementById('admin-shadow-examples-' + key);
    if (ex) ex.innerHTML = renderShadowAggregateExamples(examples[key], key);
  });

  var errors = Array.isArray(data.errors) ? data.errors : [];
  var errEl = document.getElementById('admin-shadow-aggregate-errors');
  if (errEl) {
    if (!errors.length) {
      errEl.style.display = 'none';
      errEl.innerHTML = '';
    } else {
      errEl.style.display = 'block';
      errEl.innerHTML = '<strong>Hinweis</strong>' + errors.map(function(row) {
        return '<div>' + escapeHtml(row.mandate_id || 'Mandat') + ': ' + escapeHtml(row.error || '') + '</div>';
      }).join('');
    }
  }
}

function renderShadowAggregateExamples(rows, verdict) {
  rows = Array.isArray(rows) ? rows : [];
  if (!rows.length) {
    return '<div class="admin-metric-meta">Keine Beispiele für ' + escapeHtml(shadowAggregateLabel(verdict)) + '</div>';
  }
  return rows.map(function(row) {
    var notes = Array.isArray(row.verdict_notes) ? row.verdict_notes : [];
    var notesHtml = notes.length
      ? notes.slice(0, 3).map(function(note) { return '<li>' + escapeHtml(note) + '</li>'; }).join('')
      : '<li>Keine Notizen</li>';
    return '<div class="admin-workitem">'
      + '<div class="admin-workitem-title">' + escapeHtml(row.mandate_id || 'Mandat') + '</div>'
      + '<div class="admin-action-meta">'
      + '<span class="admin-pill ' + shadowAggregateTone(row.verdict || verdict) + '">' + escapeHtml(shadowAggregateLabel(row.verdict || verdict)) + '</span>'
      + ' &middot; Limiting-Factor: ' + escapeHtml(row.limiting_factor || '-')
      + ' &middot; Drift: ' + escapeHtml(formatBpsPercent(row.total_drift_bps || 0))
      + '</div>'
      + '<ul style="margin:6px 0 0 15px;padding:0;color:var(--n5);font-size:12px;line-height:1.45">' + notesHtml + '</ul>'
      + '</div>';
  }).join('');
}

async function adminBackup() {
  const btn = document.getElementById('btn-admin-backup');
  if (btn) { btn.disabled = true; btn.textContent = 'Läuft …'; }
  try {
    const r = await API.post('/admin/system/db/backup', {});
    adminSystemState.lastBackup = r;
    await adminLoadSystemHealth(false);
    showAdminResult('OK: Backup erstellt\n' + (r.backup_file||'') + '\nSHA256: ' + (r.sha256||'').slice(0,16) + '...', false);
  } catch(e) {
    showAdminResult('Warnung: ' + (e.message||e), true);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Backup erstellen'; }
  }
}

async function adminIntegrity() {
  const btn = document.getElementById('btn-admin-integrity');
  if (btn) { btn.disabled = true; btn.textContent = 'Prüft …'; }
  try {
    const r = await API.get('/admin/system/db/integrity');
    adminSystemState.integrity = r;
    renderAdminDashboard();
    renderAdminDbStatus();
    const ok = r.status === 'ok';
    showAdminResult((ok ? 'OK: ' : 'Warnung: ') + 'Quick: ' + r.quick_check + '\nIntegrity: ' + (r.integrity_check||[]).join(', '), !ok);
  } catch(e) {
    showAdminResult('Warnung: ' + (e.message||e), true);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Integrity Check'; }
  }
}

async function adminOptimize() {
  const btn = document.getElementById('btn-admin-optimize');
  if (btn) { btn.disabled = true; btn.textContent = 'Optimiert...'; }
  try {
    const r = await API.post('/admin/system/db/optimize', {});
    showAdminResult('OK: Optimiert um ' + (r.optimized_at||''), false);
  } catch(e) {
    showAdminResult('Warnung: ' + (e.message||e), true);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'DB Optimieren'; }
  }
}

async function adminLogs() {
  try {
    const r = await API.get('/admin/system/logs/recent?lines=50');
    const lines = (r.lines||[]).slice(-20).join('\n');
    showAdminResult(lines || '(keine Logs)', false);
  } catch(e) {
    showAdminResult('Warnung: ' + (e.message||e), true);
  }
}

async function adminSupportBundle() {
  const btn = document.getElementById('btn-admin-support');
  if (btn) { btn.disabled = true; btn.textContent = 'Erstellt...'; }
  try {
    const r = await API.post('/admin/system/support-bundle', {});
    showAdminResult('OK: Support-Bundle erstellt\n' + (r.bundle_file||'') + '\nSHA256: ' + (r.sha256||'').slice(0,16) + '...', false);
  } catch(e) {
    showAdminResult('Warnung: ' + (e.message||e), true);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Support-Bundle'; }
  }
}

async function adminUpdateStatus(quiet) {
  try {
    const state = window.AresAPI && window.AresAPI.updates ? await window.AresAPI.updates.getState() : { enabled:false };
    adminSystemState.update = state;
    renderAdminDashboard();
    if (quiet) return;
    const lines = [
      'Auto-Update aktiv: ' + (state.enabled ? 'Ja' : 'Nein'),
      'Prüfung läuft: ' + (state.checking ? 'Ja' : 'Nein'),
      'Aktuelle Version: ' + (state.currentVersion || 'n/a'),
      'Neueste Version: ' + (state.latestVersion || 'n/a'),
      'Update verfügbar: ' + (state.available ? 'Ja' : 'Nein'),
      'Update heruntergeladen: ' + (state.downloaded ? 'Ja' : 'Nein'),
    ];
    if (state.error) lines.push('Fehler: ' + state.error);
    showAdminResult(lines.join('\n'), false);
  } catch(e) {
    showAdminResult('Warnung: ' + (e.message||e), true);
  }
}

// Redesign 2026-06-10: adminCheckForUpdates() + adminInstallDownloadedUpdate()
// entfernt — waren Duplikate von adminCheckUpdates()/adminInstallUpdate()
// (Set A, event-getrieben via applyUpdateState). Diagnose bleibt via
// adminUpdateStatus() ("Details"-Button).
// ─────────────────────────────────────────────────────────────────────



// ════════════════════════════════════════════════════════════
// SECTION: RISK SCORING
// ════════════════════════════════════════════════════════════
// Implementiert die Ares Scoring-Logik aus risk_scoring.py
// ============================================================
var _riskScoreResult = null;
var currentMandateId = null;
var currentMandateData = null;
var currentClientId = null;
var riskQuestionnaireDefaults = null;
var riskHorizonTouched = false;
var riskAssessmentUiDirty = false;

var RISK_HORIZON_OPTIONS = [
  {label:'Bis 2 Jahre',       years:1},
  {label:'2 bis 3 Jahre',     years:2},
  {label:'3 bis 5 Jahre',     years:4},
  {label:'5 bis 7 Jahre',     years:6},
  {label:'8 bis 11 Jahre',    years:9},
  {label:'Mehr als 12 Jahre', years:15}
];
var RISK_HORIZON_CANONICAL_LABELS = {
  'Bis 2 Jahre':'Bis 2 Jahre',
  '2 bis 3 Jahre':'2 bis 3 Jahre',
  '3 bis 5 Jahre':'3 bis 5 Jahre',
  '4 bis 5 Jahre':'3 bis 5 Jahre',
  '5 bis 7 Jahre':'5 bis 7 Jahre',
  '6 bis 7 Jahre':'5 bis 7 Jahre',
  '8 bis 11 Jahre':'8 bis 11 Jahre',
  '12 Jahre und mehr':'Mehr als 12 Jahre',
  'Mehr als 12 Jahre':'Mehr als 12 Jahre',
  '0 bis 4 Jahre':'2 bis 3 Jahre',
  '1 bis 3 Jahre':'2 bis 3 Jahre',
  '10 Jahre und mehr':'8 bis 11 Jahre'
};
var RISK_HORIZON_DISPLAY_LABELS = {
  'Bis 2 Jahre':'Bis 2 Jahre',
  '2 bis 3 Jahre':'2 bis 3 Jahre',
  '3 bis 5 Jahre':'3 bis 5 Jahre',
  '4 bis 5 Jahre':'3 bis 5 Jahre',
  '5 bis 7 Jahre':'5 bis 7 Jahre',
  '6 bis 7 Jahre':'5 bis 7 Jahre',
  '8 bis 11 Jahre':'8 bis 11 Jahre',
  'Mehr als 12 Jahre':'Mehr als 12 Jahre',
  '0 bis 4 Jahre':'2 bis 3 Jahre',
  '12 Jahre und mehr':'Mehr als 12 Jahre',
  '1 bis 3 Jahre':'2 bis 3 Jahre',
  '10 Jahre und mehr':'8 bis 11 Jahre'
};
var RISK_CAPACITY_BANDS = [
  {min:0, max:2, label:'Risikoarm', band:1},
  {min:3, max:5, label:'Sicherheitsorientiert', band:2},
  {min:6, max:9, label:'Ausgewogen', band:3},
  {min:10, max:13, label:'Wachstumsorientiert', band:4},
  {min:14, max:32, label:'Dynamisch', band:5}
];
var RISK_CAPACITY_MATRIX = {
  // SYNC WITH: services/risk_scoring.py:HORIZON_CAPACITY_MATRIX
  '1,1':0,   '1,2':0,   '1,3':0,   '1,4':0,   '1,5':0,
  '2,1':10,  '2,2':10,  '2,3':20,  '2,4':20,  '2,5':20,
  '4,1':10,  '4,2':40,  '4,3':45,  '4,4':50,  '4,5':50,
  '6,1':20,  '6,2':45,  '6,3':55,  '6,4':60,  '6,5':60,
  '9,1':20,  '9,2':50,  '9,3':60,  '9,4':65,  '9,5':70,
  '15,1':30, '15,2':50, '15,3':60, '15,4':75, '15,5':100
};
// F1: Monatliches Bruttoeinkommen - Eignungspruefung Seite 2, Frage 1
// bis 6k=0 | 6-9k=1 | 9-12k=2 | 12-20k=3 | >20k=4
var RISK_INCOME_POINTS = [0, 1, 2, 3, 4];

// F3: Monatliche Verpflichtungen - Eignungspruefung Seite 2, Frage 3 (INVERS: weniger Verpfl. = mehr Punkte)
// bis 3k=4 | 3-5k=3 | 5-8k=2 | 8-12k=1 | >12k=0
var RISK_OBLIGATIONS_POINTS = [4, 3, 2, 1, 0];

// F4: Frei verfügbares Vermögen - Eignungspruefung Seite 2, Frage 4
// <100k=0 | 100-250k=3 | 250k-1M=6 | 1-2M=9 | >2M=12
var RISK_WEALTH_POINTS = [0, 3, 6, 9, 12];

// F5: Sparquote - Eignungspruefung Seite 2, Frage 5 (5 Optionen statt 4)
// 0%=0 | 1-10%=3 | 10-25%=6 | 25-50%=9 | >50%=12
var RISK_SAVINGS_POINTS = [0, 3, 6, 9, 12];

// Legacy - nicht mehr für Scoring verwendet, bleibt für Rückwärtskompatibilität in Tests
var RISK_RESERVE_POINTS = [0, 3, 6, 9];
var RISK_FREE_WEALTH_POINTS = [0, 3, 6, 9];
var RISK_RHYTHM_POINTS = [10, 5, 0];
function riskScoreRounded(scoreX10){
  return Math.floor((Number(scoreX10 || 0) / 10) + 0.5);
}

function formatRiskScoreTen(scoreX10){
  var normalized = Number(scoreX10 || 0) / 10;
  return Math.abs(normalized - Math.round(normalized)) < 0.001 ? String(Math.round(normalized)) : normalized.toFixed(1);
}

function riskScoreToProfile(scoreX10){
  var score = riskScoreRounded(scoreX10);
  if(score >= 10) return 'Aktien';
  if(score >= 9) return 'Dynamisch';
  if(score >= 7) return 'Wachstumsorientiert';
  if(score >= 5) return 'Ausgewogen';
  if(score >= 3) return 'Defensiv';
  return 'Kapitalschutz';
}

function riskWillingnessProfile(scoreX10){
  // SYNC WITH: services/risk_scoring.py:_willingness_profile()
  if(scoreX10 <= 24) return 'Kapitalschutz';
  if(scoreX10 <= 44) return 'Defensiv';
  if(scoreX10 <= 64) return 'Ausgewogen';
  if(scoreX10 <= 84) return 'Wachstumsorientiert';
  if(scoreX10 <= 94) return 'Dynamisch';
  return 'Aktien';
}

function riskScoreDots(scoreX10){
  return Math.max(0, Math.min(5, Math.round((Number(scoreX10 || 0) / 10) / 2)));
}

function makeRiskDots(n) {
  var out = '';
  for (var i=1; i<=5; i++) out += '<div class="rs' + (i <= n ? ' on' : '') + '"></div>';
  return out;
}

function findRiskCapacityBand(total){
  for(var i=0;i<RISK_CAPACITY_BANDS.length;i++){
    var band=RISK_CAPACITY_BANDS[i];
    if(total>=band.min && total<=band.max)return band;
  }
  return RISK_CAPACITY_BANDS[0];
}

function ensureRiskHorizonHint(){
  var section=riskQuestionSection('r-rf',0);
  if(!section)return null;
  var hint=section.querySelector('[data-risk-horizon-hint="1"]');
  if(!hint){
    hint=document.createElement('div');
    hint.dataset.riskHorizonHint='1';
    hint.style.cssText='margin-top:8px;margin-left:24px;padding:8px 10px;background:var(--bg);border:1px solid var(--b1);border-radius:var(--r);font-size:12px;color:var(--n5);line-height:1.5';
    section.appendChild(hint);
  }
  return hint;
}

function parseGoalDateForRisk(value){
  var raw=String(value||'').trim();
  if(!raw)return null;
  if(/^\d{4}-\d{2}$/.test(raw))raw=raw+'-01';
  var parsed=new Date(raw+'T00:00:00');
  return isNaN(parsed.getTime())?null:parsed;
}
function formatRiskDateLabel(value){
  var parsed=parseGoalDateForRisk(value);
  if(!parsed)return '';
  return parsed.toLocaleDateString('de-CH',{day:'2-digit',month:'2-digit',year:'numeric'});
}
function mandateHorizonYearsBetween(startValue,endValue){
  var end=parseGoalDateForRisk(endValue);
  if(!end)return 0;
  var start=parseGoalDateForRisk(startValue);
  var base=start||new Date();
  base=new Date(base.getFullYear(),base.getMonth(),base.getDate());
  var diffYears=(end.getTime()-base.getTime())/(365.25*24*60*60*1000);
  return diffYears>0?Math.ceil(diffYears):0;
}
function isoDateString(value){
  if(!value)return '';
  var parsed=value instanceof Date?value:parseGoalDateForRisk(value);
  if(!parsed)return '';
  var year=parsed.getFullYear();
  var month=String(parsed.getMonth()+1).padStart(2,'0');
  var day=String(parsed.getDate()).padStart(2,'0');
  return year+'-'+month+'-'+day;
}
function todayIsoDateString(){
  return isoDateString(new Date());
}
// LEBENSERWARTUNG-01-Fix (2026-10-07, Rubrik-1-Stammdaten-Audit): diese (Details: Git-Historie)
function horizonLifeExpectancyAge(salutation){
  var normalized=String(salutation||'').trim().toLowerCase();
  return normalized==='herr'?83:85;
}
function deriveSuggestedMandateHorizonFromSource(source){
  var data=source||{};
  var household=normalizeHouseholdValue(data.household_type||data.household||'Einzelperson');
  var people=[];
  function pushPerson(role,salutation,dob){
    var birth=parseGoalDateForRisk(dob);
    if(!birth)return;
    var expectancyAge=horizonLifeExpectancyAge(salutation);
    people.push({
      role:role,
      salutation:String(salutation||'').trim(),
      expectancyAge:expectancyAge,
      birthDate:birth,
      endDate:new Date(birth.getFullYear()+expectancyAge,birth.getMonth(),birth.getDate())
    });
  }
  pushPerson('main',data.salutation,data.date_of_birth);
  if(household==='Paar'||household==='Familie'){
    pushPerson('partner',data.partner_salutation,data.partner_date_of_birth);
  }
  if(!people.length)return null;
  people.sort(function(a,b){return a.endDate.getTime()-b.endDate.getTime();});
  var chosen=people[people.length-1];
  var start=todayIsoDateString();
  var end=isoDateString(chosen.endDate);
  var years=mandateHorizonYearsBetween(start,end);
  var basis=chosen.salutation==='Herr'
    ? 'Mann bis Alter 83'
    : (chosen.salutation==='Frau' ? 'Frau bis Alter 85' : 'Person bis Alter '+String(chosen.expectancyAge));
  return {
    start:start,
    end:end,
    years:years,
    label:formatRiskDateLabel(start)+' bis '+formatRiskDateLabel(end),
    basis:basis
  };
}
function currentMandateHorizonRange(){
  var source=currentPersona||{};
  var suggested=deriveSuggestedMandateHorizonFromSource(source);
  var start=source.investment_horizon_start||source.horizon_start||(suggested&&suggested.start)||null;
  var end=source.investment_horizon_end||source.horizon_end||(suggested&&suggested.end)||null;
  if(!start&&!end)return null;
  var labelParts=[];
  if(start)labelParts.push(formatRiskDateLabel(start));
  if(end)labelParts.push(formatRiskDateLabel(end));
  return {
    start:start,
    end:end,
    years:mandateHorizonYearsBetween(start,end),
    label:labelParts.length===2?labelParts[0]+' bis '+labelParts[1]:(labelParts[0]||''),
    basis:suggested&&suggested.basis?suggested.basis:null
  };
}
function inferMandateRiskHorizon(){
  var range=currentMandateHorizonRange();
  if(!range||!range.years)return null;
  var idx=range.years<=4?0:(range.years<=7?1:(range.years<=11?2:3));
  return {
    index:idx,
    label:RISK_HORIZON_OPTIONS[idx].label,
    sourceLabel:'Mandatshorizont',
    sourceYears:range.years,
    rangeLabel:range.label
  };
}

function yearsUntilGoalDate(value){
  var parsed=parseGoalDateForRisk(value);
  if(!parsed)return 0;
  var today=new Date();
  today.setHours(0,0,0,0);
  var diffYears=(parsed.getTime()-today.getTime())/(365.25*24*60*60*1000);
  return diffYears>0?Math.ceil(diffYears):0;
}

function inferGoalHorizonYears(goal){
  if(!goal)return 0;
  var candidates=[];
  var directYears=parseInt(goal.horizon_years!=null?goal.horizon_years:goal.horizon,10);
  if(isFinite(directYears)&&directYears>0)candidates.push(directYears);
  var targetYears=yearsUntilGoalDate(goal.target_date);
  if(targetYears>0)candidates.push(targetYears);
  var startYears=yearsUntilGoalDate(goal.start_date);
  if(startYears>0)candidates.push(startYears);
  return candidates.length?arrMin(candidates):0;
}

function goalRiskPriority(goal){
  var hardness=String(goal&&goal.hardness||goal&&goal.priority||'').toLowerCase();
  var rank=parseInt(goal&&goal.rank,10);
  if(hardness==='hart'||hardness==='hoch'||rank===1)return 0;
  if(hardness==='primär'||hardness==='primaer'||hardness==='mittel'||rank===2)return 1;
  return 2;
}

function inferGoalBasedRiskHorizon(){
  var rawGoals=(currentGoals&&currentGoals.length)?currentGoals:((currentPersona&&Array.isArray(currentPersona.goals))?currentPersona.goals:[]);
  var modeled=(rawGoals||[]).map(function(goal){
    return {
      goal:goal,
      years:inferGoalHorizonYears(goal),
      priority:goalRiskPriority(goal),
      label:(goal&&goal.label)||'Ziel'
    };
  }).filter(function(item){return item.years>0;});
  if(!modeled.length)return null;
  var prioritized=modeled.filter(function(item){return item.priority<=1;});
  var pool=prioritized.length?prioritized:modeled;
  pool.sort(function(a,b){
    if(a.years!==b.years)return a.years-b.years;
    return a.priority-b.priority;
  });
  var chosen=pool[0];
  var idx=chosen.years<=4?0:(chosen.years<=7?1:(chosen.years<=11?2:3));
  return {
    index:idx,
    label:RISK_HORIZON_OPTIONS[idx].label,
    sourceLabel:chosen.label,
    sourceYears:chosen.years
  };
}

function annualizedCashflowAmountChf(cashflow){
  var amountChf=Math.abs(Number(cashflow&&cashflow.amount_rappen||0))/100;
  if(!amountChf)return 0;
  var freqKey=typeof cashflowFrequencyKey==='function'?cashflowFrequencyKey(cashflow&&cashflow.frequency):'';
  if(String(cashflow&&cashflow.nature||'').toLowerCase()==='einmalig'||freqKey==='einmalig')return 0;
  var factorMap={
    monatlich:12,
    quartalsweise:4,
    vierteljaehrlich:4,
    halbjaehrlich:2,
    jaehrlich:1,
    'bei_ereignis':0
  };
  return amountChf*Number(factorMap[freqKey]!=null?factorMap[freqKey]:1);
}

function prefillRiskCapacityFromCashflows(){
  if(currentPersistedRiskForMandate(getActiveMandateId()))return;
  var incomeRaw=String(getInputValue('rp-income-annual')||'').trim();
  var obligationsRaw=String(getInputValue('rp-obligations-annual')||'').trim();
  var incomeLooksDefault=!incomeRaw||incomeRaw.indexOf('380')>=0;
  var obligationsLooksDefault=!obligationsRaw||obligationsRaw.indexOf('290')>=0;
  if(!incomeLooksDefault&&!obligationsLooksDefault)return;
  var annualIncomeChf=0;
  var annualObligationsChf=0;
  (currentCashflows||[]).forEach(function(item){
    var isOneOff=!!(isOneOffCashflow(item&&item.frequency)||String(item&&item.nature||'').toLowerCase()==='einmalig');
    if(isOneOff)return;
    var annualized=annualizedCashflowAmountChf(item);
    if(!annualized)return;
    var type=String(item&&item.cashflow_type||'');
    if(type==='Income')annualIncomeChf+=annualized;
    else if(type==='Expense')annualObligationsChf+=annualized;
  });
  if(incomeLooksDefault&&annualIncomeChf>0){
    setInputValue('rp-income-annual',fmtCHF(annualIncomeChf,positionsCurrency(currentCashflows)));  // G7 N4: Rohsumme der Cashflows
  }
  if(obligationsLooksDefault&&annualObligationsChf>0){
    setInputValue('rp-obligations-annual',fmtCHF(annualObligationsChf,positionsCurrency(currentCashflows)));
  }
  if((incomeLooksDefault&&annualIncomeChf>0)||(obligationsLooksDefault&&annualObligationsChf>0)){
    if(typeof calcRiskScore==='function')calcRiskScore();
  }
}

function markGoalHorizonBasis(sourceLabel){
  var list=document.getElementById('zl');
  if(!list)return;
  Array.prototype.forEach.call(list.querySelectorAll('.goal-horizon-badge'),function(badge){badge.remove();});
  if(!sourceLabel)return;
  var wanted=normalizeRiskText(sourceLabel);
  var target=Array.prototype.find.call(list.querySelectorAll('.goal .gn, .goal .rn'),function(node){
    return normalizeRiskText(node.textContent)===wanted;
  });
  if(!target)return;
  var badge=document.createElement('span');
  badge.className='goal-horizon-badge';
  badge.style.cssText='font-size:10px;color:var(--g4);border:1px solid var(--g4);border-radius:3px;padding:1px 4px;margin-left:6px;white-space:nowrap';
  badge.textContent='Horizont-Basis';
  target.appendChild(badge);
}

function updateCfRiskContextSummary(){
  var el=document.getElementById('cf-risk-context-summary');
  if(!el)return;
  var derived=inferGoalBasedRiskHorizon();
  var horizonText=derived?(derived.label+' ('+derived.sourceLabel+')'):'Noch nicht ableitbar';
  var cashflowEl=document.getElementById('kpi-cashflow');
  var cashflowCard=cashflowEl&&cashflowEl.closest?cashflowEl.closest('.kpi'):null;
  var cashflowLabelEl=cashflowCard?cashflowCard.querySelector('.kl'):null;
  var vermoegenEl=document.getElementById('kpi-reinvermoegen');
  var cashflowText=cashflowEl?cashflowEl.textContent:'—';
  var cashflowLabelText=cashflowLabelEl?cashflowLabelEl.textContent:'Laufender Cashflow';
  var vermoegenText=vermoegenEl?vermoegenEl.textContent:'—';
  el.innerHTML='Abgeleiteter Horizont: <strong>'+escapeHtml(horizonText)+'</strong>'
    +' &nbsp;·&nbsp; '+escapeHtml(cashflowLabelText)+': <strong>'+escapeHtml(cashflowText)+'</strong>'
    +' &nbsp;·&nbsp; Reinvermögen: <strong>'+escapeHtml(vermoegenText)+'</strong>'
    +'<div style="margin-top:4px;color:var(--n4)">Diese Werte fliessen als Ausgangsbasis ins Risikoprofil.</div>';
}

function applyGoalDerivedRiskHorizon(force){
  var section=riskQuestionSection('r-rf',0);
  var hint=ensureRiskHorizonHint();
  var derivedGoal=inferGoalBasedRiskHorizon();
  var derivedMandate=inferMandateRiskHorizon();
  var derived=derivedGoal||derivedMandate;
  var currentIndex=getSelectedRiskIndex(section);
  markGoalHorizonBasis(derivedGoal&&derivedGoal.sourceLabel?derivedGoal.sourceLabel:null);
  if(hint){
    if(!derivedGoal&&derivedMandate){
      hint.innerHTML='Standard aus Stammdaten: <strong>'+escapeHtml(derivedMandate.label)+'</strong> ('+escapeHtml(derivedMandate.rangeLabel||derivedMandate.sourceLabel)+', ca. '+escapeHtml(String(derivedMandate.sourceYears))+' J.). Manuell überschreibbar.';
      hint.style.borderColor='';
      hint.style.color='';
      hint.style.display='';
    }else if(derived){
      hint.innerHTML='Standard aus Zielen: <strong>'+escapeHtml(derived.label)+'</strong> ('+escapeHtml(derived.sourceLabel)+', ca. '+escapeHtml(String(derived.sourceYears))+' J.). Manuell überschreibbar.';
      hint.style.borderColor='';
      hint.style.color='';
      hint.style.display='';
    }else{
      hint.textContent='';
      hint.style.borderColor='';
      hint.style.color='';
      hint.style.display='none';
    }
  }
  updateCfRiskContextSummary();
  if(!section||!derived){
    prefillRiskCapacityFromCashflows();
    return;
  }
  var hasPersistedRisk=!!currentPersistedRiskForMandate(getActiveMandateId());
  if(hasPersistedRisk&&!force){
    if(hint){
      if(currentIndex!==-1&&currentIndex!==derived.index){
        hint.innerHTML='⚠ Zielhorizont abweichend: Ziele deuten auf <strong>'
          +escapeHtml(derived.label)+'</strong> ('+escapeHtml(derived.sourceLabel)
          +', ca. '+escapeHtml(String(derived.sourceYears))
          +' J.). Gespeichertes Profil bitte überprüfen.';
        hint.style.borderColor='var(--warn)';
        hint.style.color='var(--warn)';
        hint.style.display='';
      }else{
        hint.textContent='';
        hint.style.borderColor='';
        hint.style.color='';
        hint.style.display='none';
      }
    }
    prefillRiskCapacityFromCashflows();
    return;
  }
  if(riskHorizonTouched&&!force){
    prefillRiskCapacityFromCashflows();
    return;
  }
  if(currentIndex!==derived.index){
    setRiskSingleChoiceByIndex(section,derived.index);
    if(typeof calcRiskScore==='function')calcRiskScore();
  }
  prefillRiskCapacityFromCashflows();
}
// SIM-HORIZON-FROM-RISK-PROFILE-001 (CIO-Entscheid 2026-10-18): der Prognose-
// Horizont ist KEINE Berater-Einstellung mehr. Das Backend leitet ihn aus dem
// Anlagehorizont des Risikoprofils, den Zielen und der Lebenserwartung her
// (max, mind. 10 Jahre). Horizont-Select, Banner "Horizont bestaetigen" und
// simulation.horizonYears/horizonExplicit sind entfernt; Alt-Werte aus
// gespeicherten Praeferenzen werden beim Laden verworfen.
var LEGACY_SIMULATION_HORIZON_KEYS=['horizonYears','horizonExplicit'];
function stripLegacySimulationHorizon(prefs){
  var sim=prefs&&typeof prefs==='object'?prefs.simulation:null;
  if(sim&&typeof sim==='object')LEGACY_SIMULATION_HORIZON_KEYS.forEach(function(key){delete sim[key];});
  return prefs;
}
function renderSimulationHorizonInfo(result){
  // Ruhige, nicht editierbare Anzeige des hergeleiteten Horizonts.
  var el=document.getElementById('aa-sim-horizon-info');
  if(!el)return;
  var info=result&&result.projection_horizon&&typeof result.projection_horizon==='object'?result.projection_horizon:null;
  var sim=simulationPayload(result);
  var years=parseInt(String((info&&info.years)||(sim&&sim.horizon_years)||''),10);
  if(!isFinite(years)||years<1){
    el.textContent='Wird aus Risikoprofil, Zielen und Lebenserwartung hergeleitet';
    el.title='';
    return;
  }
  el.textContent='Prognosehorizont: '+years+' Jahre (aus Risikoprofil, Zielen und Lebenserwartung)';
  el.title=(info&&info.sentence)?String(info.sentence):'';
}

function mapSurplusPoints(monthlyIncomeChf, monthlyObligationsChf){
  // SYNC WITH: services/risk_scoring.py:map_surplus_points()
  var income = Math.max(0, Number(monthlyIncomeChf || 0));
  var obligations = Math.max(0, Number(monthlyObligationsChf || 0));
  if(income <= 0) return 0;
  var surplusRatio = (income - obligations) / income;
  if(surplusRatio < 0) return 0;
  if(surplusRatio < 0.10) return 1;
  if(surplusRatio < 0.25) return 2;
  if(surplusRatio < 0.45) return 3;
  return 4;
}

function normalizeRiskPoints(rawPoints, rawMax, scaledMax){
  var normalized = Math.round((Math.max(0, Number(rawPoints || 0)) / Math.max(1, Number(rawMax || 1))) * Math.max(0, Number(scaledMax || 0)));
  return Math.max(0, Math.min(Number(scaledMax || 0), normalized));
}

function clearRiskSaveFeedback(){
  var rpErr=document.getElementById('rp-save-error-banner');
  if(rpErr){
    rpErr.style.display='none';
    rpErr.textContent='';
  }
}

function showRiskSaveFeedback(message,isError){
  var text=String(message||'').trim();
  var btn=document.getElementById('btn-save-riskprofile');
  if(btn&&text){
    var restoreText=btn._restoreText||'Risikoprofil speichern';
    btn.disabled=false;
    btn.textContent=isError?'Bitte Angaben prüfen':'Gespeichert';
    btn.style.color=isError?'var(--neg)':'';
    btn.title=text;
    clearTimeout(btn._restoreTimer);
    btn._restoreTimer=setTimeout(function(){
      if(!btn)return;
      btn.textContent=restoreText;
      btn.style.color='';
      btn.title='';
    },isError?6000:3000);
  }
  var rpPage=document.getElementById('page-rp');
  var rpErr=document.getElementById('rp-save-error-banner');
  if(!rpErr&&rpPage){
    rpErr=document.createElement('div');
    rpErr.id='rp-save-error-banner';
    rpErr.style.cssText='font-size:12px;padding:6px 24px;line-height:1.55;border-bottom:1px solid rgba(220,38,38,0.15)';
    rpPage.insertBefore(rpErr, rpPage.querySelector('.pad') || rpPage.firstChild);
  }
  if(!rpErr)return;
  if(!text){
    rpErr.style.display='none';
    rpErr.textContent='';
    return;
  }
  rpErr.style.display='block';
  rpErr.style.background=isError?'rgba(220,38,38,0.07)':'rgba(22,101,52,0.06)';
  rpErr.style.borderBottomColor=isError?'rgba(220,38,38,0.15)':'rgba(22,101,52,0.14)';
  rpErr.style.color=isError?'var(--neg)':'var(--pos)';
  rpErr.textContent=text;
  if(!isError){
    clearTimeout(rpErr._hideTimer);
    rpErr._hideTimer=setTimeout(clearRiskSaveFeedback,4000);
  }
}

function getSelectedRiskIndex(section){
  if(!section) return -1;
  var sel = section.querySelector('.qopt.sel');
  if (!sel) return -1;
  var opts = Array.from(section.querySelectorAll('.qopt'));
  return opts.indexOf(sel);
}

function normalizeRiskText(value){
  return String(value || '')
    .replace(/\s+/g,' ')
    .replace(/[–—−]/g,'-')
    .replace(/\u00a0/g,' ')
    .trim();
}
function canonicalRiskHorizonLabel(label){
  var normalized=normalizeRiskText(label);
  return RISK_HORIZON_CANONICAL_LABELS[normalized] || normalized;
}
function displayRiskHorizonLabel(label){
  var normalized=normalizeRiskText(label);
  return RISK_HORIZON_DISPLAY_LABELS[normalized] || normalized;
}

function riskQuestionSection(panelId, index){
  var panel = document.getElementById(panelId);
  return panel ? panel.querySelectorAll('.qsec')[index] || null : null;
}

function riskOptionText(option){
  if(!option) return '';
  var qtxt = option.querySelector('.qtxt');
  return normalizeRiskText(qtxt ? qtxt.textContent : option.textContent);
}

function riskCheckboxText(option){
  return normalizeRiskText((option ? option.textContent : '') || '');
}

function captureRiskQuestionnaireState(){
  // Liefert den initialen Default-Zustand des Formulars (alle Felder leer)
  // Wird von ensureRiskQuestionnaireDefaults() einmalig aufgerufen
  var rfSections = document.querySelectorAll('#r-rf .qsec');
  var rbSections = document.querySelectorAll('#r-rb .qsec');
  return {
    incomeIdx:     getSelectedRiskIndex(rfSections[0]),
    obligIdx:      getSelectedRiskIndex(rfSections[2]),
    wealthIdx:     getSelectedRiskIndex(rfSections[3]),
    savingsIdx:    getSelectedRiskIndex(rfSections[4]),
    horizonIdx:    getSelectedRiskIndex(rfSections[5]),
    goalIdx:       getSelectedRiskIndex(rbSections[0]),
    prefIdx:       getSelectedRiskIndex(rbSections[1]),
    behavIdx:      getSelectedRiskIndex(rbSections[2])
  };
}

function ensureRiskQuestionnaireDefaults(){
  if(!riskQuestionnaireDefaults){
    riskQuestionnaireDefaults = captureRiskQuestionnaireState();
  }
  return riskQuestionnaireDefaults;
}

function setRiskSingleChoiceByIndex(section, index){
  if(!section) return;
  var options = Array.from(section.querySelectorAll('.qopt'));
  options.forEach(function(opt){ opt.classList.remove('sel'); });
  if(index == null || index < 0 || index >= options.length) return;
  options[index].classList.add('sel');
}

function setRiskCheckboxSelections(section, labels){
  if(!section) return;
  var wanted = (labels || []).map(normalizeRiskText);
  section.querySelectorAll('.qcb').forEach(function(opt){
    var text = riskCheckboxText(opt);
    opt.classList.toggle('sel', wanted.indexOf(text) >= 0);
  });
}

function parseRiskAnnualInput(label){
  var s = String(label || '');
  // Primary: extract annual amount from "Jährlich <value> ·" format
  // The answer_label is stored as "Jährlich <raw_input> · monatlich ca. CHF <monthly> · ..."
  var mj = s.match(/[Jj]ährlich\s+([^·\n]+?)(?:\s*·|$)/);
  if(mj){
    var raw = mj[1].trim().replace(/^CHF\s*/i, '');
    var rappen = parseCHF(raw);
    if(rappen > 0) return formatRappen(rappen,'CHF');  // FINMA-Fragebogen: Antworttext in CHF erfasst
  }
  // Fallback: first standalone CHF number (strip prefix before parsing)
  var m2 = s.match(/CHF\s*([\d'\u2019.,]+)/);
  if(!m2) return '';
  var rappen2 = parseCHF(m2[1]);
  if(!rappen2) return '';
  return formatRappen(rappen2,'CHF');
}

function parseRiskIncomeOrigins(label){
  var raw = String(label || '');
  var idx = raw.indexOf('Herkunft:');
  if(idx < 0) return [];
  return raw.slice(idx + 'Herkunft:'.length).split(',').map(function(item){
    return normalizeRiskText(item);
  }).filter(Boolean);
}

function findRiskAnswerByQuestion(answers, questionNumber){
  return (answers || []).find(function(item){
    return Number(item && item.question_number) === Number(questionNumber);
  }) || null;
}

function selectRiskOptionByLabel(section, label){
  if(!section || !label) return;
  var wanted = normalizeRiskText(String(label).split('·')[0].split('/ normalisiert')[0]);
  wanted = displayRiskHorizonLabel(wanted);
  var options = Array.from(section.querySelectorAll('.qopt'));
  var match = options.find(function(opt){
    var text = riskOptionText(opt);
    return text === wanted || wanted.indexOf(text) === 0 || text.indexOf(wanted) === 0;
  });
  options.forEach(function(opt){ opt.classList.remove('sel'); });
  if(match) match.classList.add('sel');
}

function collectRiskAssessmentUiState(){
  var rfSections = document.querySelectorAll('#r-rf .qsec');
  var rbSections = document.querySelectorAll('#r-rb .qsec');

  // Tab 2: Risikofähigkeit – Reihenfolge der .qsec in #r-rf:
  // [0]=F1 Einkommen  [1]=F2 Herkunft(Checkboxen)  [2]=F3 Verpflichtungen
  // [3]=F4 Vermögen   [4]=F5 Sparquote              [5]=F6 Horizont
  var incomeIdx  = getSelectedRiskIndex(rfSections[0]);
  var obligIdx   = getSelectedRiskIndex(rfSections[2]);
  var wealthIdx  = getSelectedRiskIndex(rfSections[3]);
  var savingsIdx = getSelectedRiskIndex(rfSections[4]);
  var horizonIdx = getSelectedRiskIndex(rfSections[5]);

  // Tab 3: Risikobereitschaft (unverändert)
  var goalIdx = -1, prefIdx = -1, behavIdx = -1;
  rbSections.forEach(function(sec, si){
    var sel = sec.querySelector('.qopt.sel');
    if (!sel) return;
    var idx = Array.from(sec.querySelectorAll('.qopt')).indexOf(sel);
    if(si===0) goalIdx=idx;
    else if(si===1) prefIdx=idx;
    else if(si===2) behavIdx=idx;
  });

  // Tab 1: Kenntnisse & Erfahrungen – 2-Spalten-Tabellen als JSON-Objekte
  function collectKeTable(cssClass){
    var result={};
    document.querySelectorAll('input.'+cssClass).forEach(function(cb){
      var row=cb.getAttribute('data-row');
      var col=cb.getAttribute('data-col');
      if(!row||!col) return;
      if(!result[row]) result[row]={known:0,informed:0};
      result[row][col]=cb.checked?1:0;
    });
    return result;
  }
  var knowledgeServices    = collectKeTable('ke-svc');
  var knowledgeInstruments = collectKeTable('ke-ins');

  // F2 Herkunft-Checkboxen (rfSections[1])
  var incomeSources=[];
  var herkunftSection=rfSections[1];
  if(herkunftSection){
    herkunftSection.querySelectorAll('.qcb.sel').forEach(function(el){
      var t=(el.textContent||'').trim();
      if(t) incomeSources.push(t);
    });
  }
  return {
    rfSections:rfSections,
    rbSections:rbSections,
    incomeIdx:incomeIdx,
    obligIdx:obligIdx,
    wealthIdx:wealthIdx,
    savingsIdx:savingsIdx,
    horizonIdx:horizonIdx,
    goalIdx:goalIdx,
    prefIdx:prefIdx,
    behavIdx:behavIdx,
    knowledgeServices:knowledgeServices,
    knowledgeInstruments:knowledgeInstruments,
    incomeSources:incomeSources
  };
}

function formatRiskAssessmentIssues(issues){
  var items=Array.isArray(issues)?issues.filter(Boolean):[];
  return items.length
    ? 'Bitte vervollständigen: '+items.join(' · ')
    : 'Bitte alle Fragen korrekt ausfüllen.';
}

function collectRiskAssessmentUiIssues(state){
  var s=state||collectRiskAssessmentUiState();
  var issues=[];
  if(s.incomeIdx<0)  issues.push('Frage 3: Regelmässiges Einkommen');
  if(s.obligIdx<0)   issues.push('Frage 5: Finanzielle Verpflichtungen');
  if(s.wealthIdx<0)  issues.push('Frage 6: Freies Vermögen');
  if(s.savingsIdx<0) issues.push('Frage 7: Sparquote');
  if(s.horizonIdx<0) issues.push('Frage 8: Anlagehorizont');
  if(s.goalIdx<0)    issues.push('Frage 9: Anlageziel');
  if(s.prefIdx<0)    issues.push('Frage 10: Risikopräferenz');
  if(s.behavIdx<0)   issues.push('Frage 11: Verlustverhalten');
  return issues;
}

function resetRiskQuestionnaireToDefaults(){
  riskHorizonTouched=false;
  riskAssessmentUiDirty=false;
  document.querySelectorAll('input.ke-svc,input.ke-ins').forEach(function(cb){ cb.checked=false; });
  var rfSections=document.querySelectorAll('#r-rf .qsec');
  if(rfSections[1]) rfSections[1].querySelectorAll('.qcb').forEach(function(el){ el.classList.remove('sel'); });
  document.querySelectorAll('#r-rf .qopt').forEach(function(el){ el.classList.remove('sel'); });
  document.querySelectorAll('#r-rb .qopt').forEach(function(el){ el.classList.remove('sel'); });
}

function hydrateRiskQuestionnaire(saved){
  resetRiskQuestionnaireToDefaults();
  if(!saved) return;
  var answers=saved.answers||[];
  function findAnswer(num){ return answers.find(function(a){ return a.question_number===num; }); }
  var rfSections=document.querySelectorAll('#r-rf .qsec');
  var rbSections=document.querySelectorAll('#r-rb .qsec');

  if(saved.knowledge_services_json){
    try{
      var svc=JSON.parse(saved.knowledge_services_json);
      Object.keys(svc).forEach(function(row){
        ['known','informed'].forEach(function(col){
          var cb=document.querySelector('input.ke-svc[data-row="'+row+'"][data-col="'+col+'"]');
          if(cb) cb.checked=!!(svc[row]&&svc[row][col]);
        });
      });
    }catch(e){}
  }
  if(saved.knowledge_instruments_json){
    try{
      var ins=JSON.parse(saved.knowledge_instruments_json);
      Object.keys(ins).forEach(function(row){
        ['known','informed'].forEach(function(col){
          var cb=document.querySelector('input.ke-ins[data-row="'+row+'"][data-col="'+col+'"]');
          if(cb) cb.checked=!!(ins[row]&&ins[row][col]);
        });
      });
    }catch(e){}
  }

  var sourcesToRestore=[];
  if(saved.income_sources_json){
    try{ sourcesToRestore=JSON.parse(saved.income_sources_json); }catch(e){}
  } else {
    var q4=findAnswer(4);
    if(q4&&q4.answer_label){
      var idx=q4.answer_label.indexOf('Herkunft:');
      if(idx>=0){
        sourcesToRestore=q4.answer_label.slice(idx+'Herkunft:'.length).split(',')
          .map(function(s){ return normalizeRiskText(s); }).filter(Boolean);
      }
    }
  }
  if(sourcesToRestore.length&&rfSections[1]){
    rfSections[1].querySelectorAll('.qcb').forEach(function(el){
      var t=normalizeRiskText((el.textContent||''));
      if(sourcesToRestore.indexOf(t)>=0) el.classList.add('sel');
    });
  }

  var q3=findAnswer(3);
  var q5=findAnswer(5);
  var q6=findAnswer(6);
  var q7=findAnswer(7);
  var q8=findAnswer(8);
  if(q3) selectRiskOptionByLabel(rfSections[0],q3.answer_label);
  if(q5) selectRiskOptionByLabel(rfSections[2],q5.answer_label);
  if(q6) selectRiskOptionByLabel(rfSections[3],q6.answer_label);
  if(q7) selectRiskOptionByLabel(rfSections[4],q7.answer_label);
  if(q8){
    var hLabel=(q8.answer_label||'').replace(' · Matrix-Faktor','').trim();
    selectRiskOptionByLabel(rfSections[5],hLabel);
    riskHorizonTouched=true;
  }

  var q9=findAnswer(9); var q10=findAnswer(10); var q11=findAnswer(11);
  if(q9)  selectRiskOptionByLabel(rbSections[0],q9.answer_label);
  if(q10) selectRiskOptionByLabel(rbSections[1],q10.answer_label);
  if(q11) selectRiskOptionByLabel(rbSections[2],q11.answer_label);
}

function buildRiskAssessmentPayloadFromUI(){
  var state=collectRiskAssessmentUiState();
  var issues=collectRiskAssessmentUiIssues(state);
  if(issues.length) return null;

  var incomePoints     = RISK_INCOME_POINTS[Math.max(0,Math.min(RISK_INCOME_POINTS.length-1,     state.incomeIdx))];
  var obligationPoints = RISK_OBLIGATIONS_POINTS[Math.max(0,Math.min(RISK_OBLIGATIONS_POINTS.length-1, state.obligIdx))];
  var wealthPoints     = RISK_WEALTH_POINTS[Math.max(0,Math.min(RISK_WEALTH_POINTS.length-1,     state.wealthIdx))];
  var savingsPoints    = RISK_SAVINGS_POINTS[Math.max(0,Math.min(RISK_SAVINGS_POINTS.length-1,   state.savingsIdx))];

  var horizon=RISK_HORIZON_OPTIONS[state.horizonIdx];
  if(!horizon) return null;
  var horizonStorageLabel=canonicalRiskHorizonLabel(horizon.label);
  var capacityTotal=incomePoints+obligationPoints+wealthPoints+savingsPoints;
  var capacityBand=findRiskCapacityBand(capacityTotal);
  var capScore=RISK_CAPACITY_MATRIX[horizon.years+','+capacityBand.band];

  var goalPoints  = Math.max(1,state.goalIdx+1);
  var prefPoints  = Math.max(1,state.prefIdx+1);
  var behavPoints = Math.max(1,state.behavIdx+1);
  var willingnessTotal=goalPoints+prefPoints+behavPoints;
  // SYNC WITH: services/risk_scoring.py:compute_scores() willingness formula
  var rawWillScore=Math.round(((willingnessTotal-3)/9)*90+10);
  var willScore=Math.max(10,Math.min(100,rawWillScore));

  var finalScore=Math.min(capScore,willScore);
  var mandateType=(currentMandateData&&currentMandateData.mandate_type)||null;
  if(mandateType==='FZK') finalScore=Math.min(finalScore,75);
  var finalProfile=riskScoreToProfile(finalScore);

  var rfSecs=state.rfSections, rbSecs=state.rbSections;
  function optLabel(secs,si,idx){
    var sec=secs[si]; if(!sec) return '';
    var opts=sec.querySelectorAll('.qopt');
    var el=opts[idx]; if(!el) return '';
    var t=el.querySelector('.qtxt');
    return t?t.textContent.trim():el.textContent.trim();
  }
  var incomeSrcLabel=state.incomeSources.length?state.incomeSources.join(', '):'Keine Angabe';

  return {
    payload:{
      q_income_points:           incomePoints,
      q_obligations_points:      obligationPoints,
      q_savings_points:          savingsPoints,
      q_wealth_points:           wealthPoints,
      investment_horizon_label:  horizonStorageLabel,
      investment_horizon_years:  horizon.years,
      q_investment_goal_points:  goalPoints,
      q_risk_preference_points:  prefPoints,
      q_risk_behavior_points:    behavPoints,
      knowledge_services_json:   JSON.stringify(state.knowledgeServices),
      knowledge_instruments_json:JSON.stringify(state.knowledgeInstruments),
      income_sources_json:       JSON.stringify(state.incomeSources),
      answers:[
        {question_number:1,question_section:'Kenntnisse & Erfahrungen',answer_label:'Finanzdienstleistungen: '+JSON.stringify(state.knowledgeServices),answer_points:0},
        {question_number:2,question_section:'Kenntnisse & Erfahrungen',answer_label:'Finanzinstrumente: '+JSON.stringify(state.knowledgeInstruments),answer_points:0},
        {question_number:3,question_section:'Risikofähigkeit',answer_label:optLabel(rfSecs,0,state.incomeIdx),answer_points:incomePoints},
        {question_number:4,question_section:'Risikofähigkeit',answer_label:'Herkunft: '+incomeSrcLabel,answer_points:0},
        {question_number:5,question_section:'Risikofähigkeit',answer_label:optLabel(rfSecs,2,state.obligIdx),answer_points:obligationPoints},
        {question_number:6,question_section:'Risikofähigkeit',answer_label:optLabel(rfSecs,3,state.wealthIdx),answer_points:wealthPoints},
        {question_number:7,question_section:'Risikofähigkeit',answer_label:optLabel(rfSecs,4,state.savingsIdx),answer_points:savingsPoints},
        {question_number:8,question_section:'Risikofähigkeit',answer_label:horizon.label+' · Matrix-Faktor',answer_points:0},
        {question_number:9,question_section:'Risikobereitschaft',answer_label:optLabel(rbSecs,0,state.goalIdx),answer_points:goalPoints},
        {question_number:10,question_section:'Risikobereitschaft',answer_label:optLabel(rbSecs,1,state.prefIdx),answer_points:prefPoints},
        {question_number:11,question_section:'Risikobereitschaft',answer_label:optLabel(rbSecs,2,state.behavIdx),answer_points:behavPoints}
      ]
    },
    capScore:capScore,
    capProfile:capacityBand.label,
    willScore:willScore,
    willProfile:riskWillingnessProfile(willScore),
    finalScore:finalScore,
    finalProfile:finalProfile,
    raw:{
      incomeIdx:state.incomeIdx,      obligIdx:state.obligIdx,
      wealthIdx:state.wealthIdx,      savingsIdx:state.savingsIdx,
      horizonIdx:state.horizonIdx,    goalIdx:state.goalIdx,
      prefIdx:state.prefIdx,          behavIdx:state.behavIdx,
      incomePoints:incomePoints,      obligationPoints:obligationPoints,
      wealthPoints:wealthPoints,      savingsPoints:savingsPoints,
      capacityTotal:capacityTotal,    horizonLabel:horizon.label,
      willingnessTotal:willingnessTotal
    }
  };
}

var RISK_PROFILE_DESCRIPTIONS = {
  'Kapitalschutz': 'Kapitalerhalt, minimales Risiko. Aktienquote gemäss House Matrix typischerweise sehr tief.',
  'Defensiv': 'Sicherheitsorientiert, geringe Schwankungen. Stabiler Ertrag steht vor Opportunismus.',
  'Ausgewogen': 'Ausgewogenes Rendite-Risiko-Verhältnis. Wachstum und Stabilität werden kombiniert.',
  'Wachstumsorientiert': 'Erhöhtes Kapitalwachstum innerhalb der Profilgrenzen. Schwankungen werden bewusst akzeptiert.',
  'Dynamisch': 'Hohe Risikotragfähigkeit und Risikobereitschaft. Profilgrenzen dürfen weit ausgeschöpft werden.',
  'Aktien': 'Maximales Wachstum innerhalb des zulässigen Rahmens. Hohe Schwankungen sind explizit akzeptiert.'
};

function normalizeRiskResultForView(result){
  if(!result)return null;
  if(result.capScore!=null || result.willScore!=null){
    return {
      capScore:Number(result.capScore||0),
      capProfile:result.capProfile||'Nicht definiert',
      willScore:Number(result.willScore||0),
      willProfile:result.willProfile||'Nicht definiert',
      finalScore:Number(result.finalScore||0),
      finalProfile:result.finalProfile||'Nicht definiert',
      capacityTotal:result.raw&&result.raw.capacityTotal!=null?Number(result.raw.capacityTotal):null,
      willingnessTotal:result.raw&&result.raw.willingnessTotal!=null?Number(result.raw.willingnessTotal):null,
      horizonLabel:result.raw&&result.raw.horizonLabel?result.raw.horizonLabel:'',
      isOverridden:Number(result.isOverridden||0),
      qIncomePoints:result.payload?Number(result.payload.q_income_points||0):null,
      qObligationsPoints:result.payload?Number(result.payload.q_obligations_points||0):null,
      qSavingsPoints:result.payload?Number(result.payload.q_savings_points||0):null,
      qWealthPoints:result.payload?Number(result.payload.q_wealth_points||0):null,
      qInvestmentGoalPoints:result.payload?Number(result.payload.q_investment_goal_points||0):null,
      qRiskPreferencePoints:result.payload?Number(result.payload.q_risk_preference_points||0):null,
      qRiskBehaviorPoints:result.payload?Number(result.payload.q_risk_behavior_points||0):null,
      payload:result.payload||null,
      raw:result.raw||null,
      answers:result.payload&&Array.isArray(result.payload.answers)?result.payload.answers:[]
    };
  }
  var finalScore = Number(result.override_score_x10!=null?result.override_score_x10:result.final_score_x10||0);
  var finalProfile = result.override_profile || result.final_profile || 'Nicht definiert';
  return {
    capScore:Number(result.risk_capacity_score_x10||0),
    capProfile:result.risk_capacity_profile||'Nicht definiert',
    willScore:Number(result.risk_willingness_score_x10||0),
    willProfile:result.risk_willingness_profile||'Nicht definiert',
    finalScore:finalScore,
    finalProfile:finalProfile,
    capacityTotal:result.risk_capacity_total!=null?Number(result.risk_capacity_total):null,
    willingnessTotal:result.risk_willingness_total!=null?Number(result.risk_willingness_total):null,
    horizonLabel:result.investment_horizon_label||'',
    isOverridden:Number(result.is_overridden||0),
    qIncomePoints:result.q_income_points!=null?Number(result.q_income_points):null,
    qObligationsPoints:result.q_obligations_points!=null?Number(result.q_obligations_points):null,
    qSavingsPoints:result.q_savings_points!=null?Number(result.q_savings_points):null,
    qWealthPoints:result.q_wealth_points!=null?Number(result.q_wealth_points):null,
    qInvestmentGoalPoints:result.q_investment_goal_points!=null?Number(result.q_investment_goal_points):null,
    qRiskPreferencePoints:result.q_risk_preference_points!=null?Number(result.q_risk_preference_points):null,
    qRiskBehaviorPoints:result.q_risk_behavior_points!=null?Number(result.q_risk_behavior_points):null,
    payload:null,
    raw:null,
    answers:Array.isArray(result.answers)?result.answers:[]
  };
}

function renderRiskSummary(result){
  var normalized = normalizeRiskResultForView(result);
  var storage = currentRiskStorageState(result);
  var rdims = document.querySelectorAll('.rdim');
  var rp = document.getElementById('res-pname');
  var rd = document.querySelector('.resbox .res-d');
  var scoreSpan = document.querySelector('.resbox span');
  var badge = document.getElementById('overr-badge');
  if(!normalized){
    if (rdims.length >= 3) {
      rdims[0].querySelector('.rdl').textContent = 'Risikofähigkeit';
      rdims[0].querySelector('.rsc').innerHTML = makeRiskDots(0);
      rdims[0].querySelector('.rval').textContent = 'Noch nicht bewertet';
      rdims[0].querySelector('.rsub').textContent = 'Bitte Fragebogen vollständig ausfüllen und speichern.';
      rdims[1].querySelector('.rdl').textContent = 'Risikobereitschaft';
      rdims[1].querySelector('.rsc').innerHTML = makeRiskDots(0);
      rdims[1].querySelector('.rval').textContent = 'Noch nicht bewertet';
      rdims[1].querySelector('.rsub').textContent = 'Ohne gespeichertes Risikoprofil bleibt die Strategie eingeschränkt.';
      rdims[2].querySelector('.rdl').textContent = 'Finaler Rahmen';
      rdims[2].querySelector('.rsc').innerHTML = makeRiskDots(0);
      rdims[2].querySelector('.rval').textContent = 'Noch offen';
      rdims[2].querySelector('.rsub').textContent = 'Die Strategiegrenzen werden nach dem Speichern aus dem schwächsten Glied abgeleitet.';
    }
    if (rp) rp.textContent = 'Noch kein Risikoprofil';
    if (rd) rd.innerHTML = 'Das Risikoprofil ist für dieses Mandat noch nicht gespeichert. Bitte Fragebogen ausfüllen und Risikoprofil speichern.';
    if (scoreSpan) scoreSpan.innerHTML = 'Berechneter Score: <strong style="color:var(--n6)">–</strong> <em style="font-size:12px;color:var(--n5)">(offen)</em>';
    if (badge) badge.style.display = 'none';
    normalizeVisibleMojibake(document.getElementById('page-rp')||document.body);
    return;
  }

  if (rdims.length >= 3) {
    var capDots = riskScoreDots(normalized.capScore);
    rdims[0].querySelector('.rdl').textContent = 'Risikofähigkeit';
    rdims[0].querySelector('.rsc').innerHTML = makeRiskDots(capDots);
    rdims[0].querySelector('.rval').textContent = normalized.capProfile + ' (' + formatRiskScoreTen(normalized.capScore) + '/10)';
    rdims[0].querySelector('.rsub').textContent = 'Punkte ' + (normalized.capacityTotal!=null?normalized.capacityTotal:'–') + '/32' + (normalized.horizonLabel ? ' · Horizont ' + normalized.horizonLabel : '');

    var willDots = riskScoreDots(normalized.willScore);
    rdims[1].querySelector('.rdl').textContent = 'Risikobereitschaft';
    rdims[1].querySelector('.rsc').innerHTML = makeRiskDots(willDots);
    rdims[1].querySelector('.rval').textContent = normalized.willProfile + ' (' + formatRiskScoreTen(normalized.willScore) + '/10)';
    rdims[1].querySelector('.rsub').textContent = 'Punkte ' + (normalized.willingnessTotal!=null?normalized.willingnessTotal:'–') + '/12 · schwächstes Glied bleibt bindend';

    var finalDots = riskScoreDots(normalized.finalScore);
    var mandateType = (currentMandateData && currentMandateData.mandate_type) || (currentPersona && currentPersona.mandate_type) || '';
    var frameNote = 'MIN aus Fähigkeit und Bereitschaft bestimmt die Leitplanke.';
    if(String(mandateType).toUpperCase() === 'FZK'){
      frameNote += ' FZK-Cap aktiv: max. 7.5/10.';
    }
    rdims[2].querySelector('.rdl').textContent = 'Finaler Rahmen';
    rdims[2].querySelector('.rsc').innerHTML = makeRiskDots(finalDots);
    rdims[2].querySelector('.rval').textContent = normalized.finalProfile + ' (' + formatRiskScoreTen(normalized.finalScore) + '/10)';
    rdims[2].querySelector('.rsub').textContent = frameNote;
  }

  if (rp) rp.textContent = normalized.finalProfile;
  if (rd) rd.innerHTML = (RISK_PROFILE_DESCRIPTIONS[normalized.finalProfile] || '')
    + '<div style="margin-top:6px;font-size:12px;color:var(--n5)">'
    + 'Risikofähigkeit: <strong>' + formatRiskScoreTen(normalized.capScore) + '/10</strong> &nbsp;·&nbsp; '
    + 'Risikobereitschaft: <strong>' + formatRiskScoreTen(normalized.willScore) + '/10</strong> &nbsp;·&nbsp; '
    + 'Finaler Score: <strong>' + formatRiskScoreTen(normalized.finalScore) + '/10</strong></div>'
    + '<div style="margin-top:6px;font-size:12px;color:var(--n4)">'
    + 'Wichtig: Final zählt immer der tiefere Wert aus Risikofähigkeit und Risikobereitschaft. Änderungen auf der stärkeren Seite wirken erst auf den Endscore, wenn die bindende Seite ebenfalls steigt.'
    + '</div>';
  if (scoreSpan) scoreSpan.innerHTML = 'Berechneter Score: <strong style="color:var(--n8)">' + formatRiskScoreTen(normalized.finalScore) + '/10</strong> <em style="font-size:12px;color:var(--n5)">(' + normalized.finalProfile + ')</em>';
  if (badge) {
    badge.style.display = normalized.isOverridden ? 'block' : 'none';
    if (normalized.isOverridden) {
      badge.innerHTML = '⚠ Override aktiv – Score: <span id="overr-val">' + formatRiskScoreTen(normalized.finalScore) + '/10</span> – Protokolliert';
      // RISK-OVERRIDE-LEGACY-REMEDIATION-001
      if (riskOverrideIsLegacy(result)) {
        badge.innerHTML += '<div id="overr-legacy-hint" style="margin-top:6px;font-weight:600">Override aus Altbestand – bitte bestätigen. Ohne Decision-Nachweis ist keine Signatur des Risikoprofils möglich.</div>'
          + '<button type="button" id="btn-overr-legacy-remediate" onclick="openLegacyOverrideRemediation()" style="margin-top:6px;background:var(--chrome-n6);border:none;color:#fff;border-radius:var(--r);font-family:var(--f-s);font-size:12px;font-weight:500;padding:5px 11px;cursor:pointer;">Override bestätigen</button>';
      }
    }
  }
  normalizeVisibleMojibake(document.getElementById('page-rp')||document.body);
}

function toggleCompareSection(){
  var wrap=document.getElementById('aa-compare-wrap');
  var col=document.getElementById('aa-compare-chart-col');
  var grid=document.getElementById('aa-proj-chart-grid');
  var btn=document.getElementById('btn-compare-toggle');
  var chartWrap=document.getElementById('aa-opt-chart-wrap');
  var open=wrap&&wrap.style.display!=='none';
  if(wrap)wrap.style.display=open?'none':'';
  if(col)col.style.display=open?'none':'';
  if(grid)grid.style.gridTemplateColumns=open?'1fr':'repeat(2,minmax(0,1fr))';
  if(chartWrap)chartWrap.style.height='390px';
  if(btn)btn.textContent=open?'Vergleich einblenden \u25be':'Vergleich ausblenden \u25b4';
  setTimeout(function(){
    if(charts&&charts.opt)charts.opt.resize();
    if(charts&&charts.aaCurrent)charts.aaCurrent.resize();
  },80);
}
function toggleAaProjectionDetails(){
  var wrap=document.getElementById('aa-compare-wrap');
  var metrics=document.getElementById('aa-proj-metrics');
  var btn=document.getElementById('btn-aa-metrics-toggle');
  var col=document.getElementById('aa-compare-chart-col');
  var grid=document.getElementById('aa-proj-chart-grid');
  var chartWrap=document.getElementById('aa-opt-chart-wrap');
  var currentChartWrap=document.getElementById('aa-current-chart-wrap');
  var open=!!(wrap&&wrap.style.display!=='none');
  if(wrap)wrap.style.display=open?'none':'';
  if(metrics)metrics.style.display=open?'none':'grid';
  if(col)col.style.display=open?'none':'block';
  if(grid)grid.style.gridTemplateColumns=open?'1fr':'repeat(2,minmax(0,1fr))';
  if(chartWrap)chartWrap.style.height='390px';
  if(currentChartWrap)currentChartWrap.style.height='390px';
  if(btn)btn.textContent=open?'Kennzahlen & IST-Vergleich schliessen':'Kennzahlen & IST-Vergleich anzeigen';
  setTimeout(function(){
    syncAaProjectionAxisScales();
    if(charts&&charts.opt)charts.opt.resize();
    if(charts&&charts.aaCurrent)charts.aaCurrent.resize();
  },80);
}
function calcRiskScore() {
  var result = buildRiskAssessmentPayloadFromUI();
  if(!result){
    _riskScoreResult = null;
    renderRiskSummary(null);
    return;
  }

  _riskScoreResult = result;
  renderRiskSummary(result);
}

async function saveRiskProfile() {
  var result = buildRiskAssessmentPayloadFromUI();
  if (!result) {
    showRiskSaveFeedback(formatRiskAssessmentIssues(collectRiskAssessmentUiIssues()), true);
    return false;
  }
  _riskScoreResult = result;
  var btn = document.getElementById('btn-save-riskprofile');
  if (btn) {
    btn._restoreText = 'Risikoprofil speichern';
    btn.disabled = true;
    btn.textContent = 'Speichern...';
  }

  var mandateId = getActiveMandateId();

  if (mandateId) {
    try {
      var saved = await API.post('/mandates/' + mandateId + '/risk-assessments', result.payload);
      strategyState.currentRisk = saved || null;
      strategyState.risk = riskAssessmentReadyForStrategy(saved || null, mandateId) ? (saved || null) : null;
      riskAssessmentUiDirty = false;
      var savedWithRaw = saved ? Object.assign({}, saved, { raw: result.raw, payload: result.payload }) : result;
      _riskScoreResult = savedWithRaw;
      hydrateRiskQuestionnaire(saved || null);
      renderRiskSummary(savedWithRaw);
      if (btn) {
        btn.disabled = false;
        btn.textContent = 'Gespeichert';
        btn.style.background = 'var(--pos)';
        setTimeout(function() { if(btn){btn.textContent='Risikoprofil speichern';btn.style.background='';} }, 3000);
      }
      clearRiskSaveFeedback();
      markStrategyDirty('Risikoprofil gespeichert: Strategie neu berechnen.', true);
      // ARCHIV-AUTOSAVE-001: Speichern legt jetzt automatisch auch die
      // archivierte PDF-Version an (siehe _silentlyArchiveServerPdf oben) --
      // fire-and-forget, blockiert den bereits erfolgreichen Save nicht.
      _silentlyArchiveServerPdf('risikoprofil');
      return true;
    } catch(e) {
      var errMsg = parseApiError(e, 'Risikoprofil konnte nicht gespeichert werden.');
      showRiskSaveFeedback(errMsg, true);
      console.error('saveRiskProfile API error:', e.status, e.message);
      return false;
    }
  }

  if (btn) {
    btn.disabled = false;
    btn.textContent = result.finalProfile + ' ' + formatRiskScoreTen(result.finalScore) + '/10';
    btn.style.background = 'var(--g4)';
    btn.title = 'Risikofähigkeit: ' + formatRiskScoreTen(result.capScore) + '/10 · Risikobereitschaft: ' + formatRiskScoreTen(result.willScore) + '/10';
    setTimeout(function() {
      if (btn) { btn.textContent = 'Risikoprofil speichern'; btn.style.background = ''; btn.title = ''; }
    }, 5000);
  }
  riskAssessmentUiDirty = false;
  clearRiskSaveFeedback();
  var scoreSpan = document.querySelector('.resbox span');
  if (scoreSpan) {
    scoreSpan.innerHTML = 'Score: <strong style="color:var(--g4)">' + formatRiskScoreTen(result.finalScore) + '/10</strong>'
      + ' <em style="font-size:12px;color:var(--n5)">(' + result.finalProfile + ') — kein Mandat, nicht gespeichert</em>';
  }
  return true;
}

function currentRiskAssessmentUiRequirementMessage(){
  return 'Aktuelles Risikoprofil ist unvollständig dokumentiert. ' + formatRiskAssessmentIssues(collectRiskAssessmentUiIssues());
}

async function ensureStrategyReadyRiskForMandate(mandateId){
  // Bugfix 2026-05-08: Backend ist Source of Truth, nicht der UI-DOM-State. (Details: Git-Historie)
  var requestedMandateId=mandateId!=null?String(mandateId):String(getActiveMandateId()||'');
  if(!requestedMandateId || isDemoMandateId(requestedMandateId)){
    return {risk:null,message:'Bitte zuerst ein aktuelles Risikoprofil speichern.'};
  }
  if(riskAssessmentUiDirty){
    var saved=!!(await saveRiskProfile());
    if(!saved){
      return {risk:null,message:currentRiskAssessmentUiRequirementMessage()};
    }
  }
  // Source-of-Truth: Backend
  var resolution=await resolveStrategyRiskForMandate(requestedMandateId);
  if(resolution && resolution.risk){
    return resolution;
  }
  // Backend hat (noch) kein gueltiges RP. Wenn UI vollstaendig ist, einmal
  // explizit speichern (User hatte vielleicht angefangen aber nicht aktiv
  // dirty gesetzt), sonst Hinweis liefern.
  var uiIssues=collectRiskAssessmentUiIssues();
  if(uiIssues.length){
    return {
      risk:null,
      message:(resolution && resolution.message) || currentRiskAssessmentUiRequirementMessage(),
    };
  }
  var savedFallback=!!(await saveRiskProfile());
  if(!savedFallback){
    return {risk:null,message:currentRiskAssessmentUiRequirementMessage()};
  }
  return await resolveStrategyRiskForMandate(requestedMandateId);
}

async function goFromRiskProfileToAllocation(){
  // CLASS-01-Fix (2026-10-07): siehe ensureRiskProfileBeforeAllocationNavigation() —
  // institutionelle Kunden duerfen immer direkt weiter, der "Weiter"-Button auf dieser
  // Seite ruft sonst ensureStrategyReadyRiskForMandate() VOR go('al') auf und wuerde die
  // zentrale Sperre umgehend wieder einfuehren, wenn er hier nicht ebenfalls bypassed wird.
  if(isInstitutionalClientExempt()){ go('al'); return; }
  var riskState=null;
  try{
    riskState=await ensureStrategyReadyRiskForMandate(getActiveMandateId());
  }catch(e){
    showRiskSaveFeedback('Risikoprofil konnte nicht geladen werden: '+(e&&e.detail?e.detail:(e&&e.message?e.message:'?')), true);
    return;
  }
  if(!riskState.risk){
    showRiskSaveFeedback(riskState.message||'Bitte zuerst ein aktuelles Risikoprofil speichern.', true);
    return;
  }
  go('al');
}

// Neues Mandat anlegen
// ════════════════════════════════════════════════════════════
// SECTION: MANDATE & USER CREATION (createNewMandate, createNewUser)
// ════════════════════════════════════════════════════════════

async function createNewMandate() {
  var firstName = (document.getElementById('nc-firstname')||{value:''}).value.trim();
  var lastName  = (document.getElementById('nc-lastname')||{value:''}).value.trim();
  var dob       = (document.getElementById('nc-dob')||{value:''}).value || null;
  var canton    = (document.getElementById('nc-canton')||{value:''}).value.trim() || null;
  var mType     = (document.getElementById('nc-type')||{value:'Anlageberatung'}).value;
  var household = (document.getElementById('nc-household')||{value:'Einzelperson'}).value;
  var errEl     = document.getElementById('nc-error');
  var btn       = document.getElementById('btn-nc-submit');

  if (!firstName || !lastName) {
    if (errEl) { errEl.textContent = 'Bitte Vor- und Nachname eingeben.'; errEl.style.color = 'var(--neg)'; errEl.style.display = 'block'; }
    return;
  }
  if (errEl) errEl.style.display = 'none';
  if (btn) { btn.disabled = true; btn.textContent = 'Wird angelegt…'; }

  var ts = Date.now().toString().slice(-6);
  var clientNum  = 'C-' + ts;
  var mandateNum = 'M-' + ts;

  // Echter Netzwerkausfall vs. API-Fehler (4xx/5xx)
  function isNetworkDown(e) {
    return !e.status && (
      (e.message||'').includes('Failed to fetch') ||
      (e.message||'').includes('NetworkError') ||
      (e.message||'').includes('Load failed') ||
      !navigator.onLine
    );
  }

  function showErr(msg) {
    if (errEl) { errEl.textContent = msg; errEl.style.color = 'var(--neg)'; errEl.style.display = 'block'; }
    if (btn) { btn.disabled = false; btn.textContent = 'Mandat anlegen'; }
  }

  function addToSidebar(cid, warnLabel) {
    var sbl = document.getElementById('sbl');
    if (!sbl) return;
    sbl.querySelectorAll('.sb-empty').forEach(function(e){ e.remove(); }); // E2E-17
    document.querySelectorAll('.client').forEach(function(c){ c.classList.remove('active'); });
    var div = document.createElement('div');
    div.className = 'client active';
    div.dataset.pid = cid;
    div.dataset.cid = cid;
    div.innerHTML = '<div class="client-n">' + escapeHtml(firstName) + ' ' + escapeHtml(lastName) + '</div>' +
      '<div class="client-m">' + escapeHtml(clientNum) + ' &middot; ' + escapeHtml(mType) +
      (warnLabel ? ' <span style="color:var(--warn);font-size:12px;margin-left:4px">' + escapeHtml(warnLabel) + '</span>' : '') +
      '</div><div class="client-tags"><span class="ctag ct-b">Neu</span></div>';
    div.onclick = isDemoClientId(cid)
      ? function() { selC(div); showNewClientScreen(firstName, lastName, mType); }
      : function() { loadClientById(cid); };
    sbl.insertBefore(div, sbl.firstChild);
  }

  // Schritt 1: Client anlegen
  var clientData;
  try {
    clientData = await API.post('/clients', {
      client_number: clientNum,
      first_name: firstName,
      last_name: lastName,
      date_of_birth: dob || null,
      canton: canton,
      household_type: household,
      language: 'DE',
      advisor_id: currentUser ? currentUser.id : null,
      country_of_residence: 'CH',
      client_classification: 'Privatkunde',
      is_professional_opt_out: false,
      is_qualified_investor: false
    });
    currentClientId = clientData.id;
  } catch(ce) {
    if (isNetworkDown(ce)) {
      // Backend nicht erreichbar — Demo-Eintrag mit sichtbarem Label
      currentClientId = 'demo-' + ts;
      // PREF-LEAK-NEW-CLIENT-001: sonst zeigt der neue Kunde weiter auf das
      // Mandat des zuvor geoeffneten Kunden (Praeferenzen, Strategie-Calls).
      currentMandateId = null;
      addToSidebar(currentClientId, '⚠️ Demo');
      showNewClientScreen(firstName, lastName, mType, {dob:dob, canton:canton, household:household});
      cm('m-nc');
      // Formular leeren
      ['nc-firstname','nc-lastname','nc-canton'].forEach(function(id){ var el=document.getElementById(id);if(el)el.value=''; });
      var dobEl2=document.getElementById('nc-dob');if(dobEl2)dobEl2.value='';
      if (btn) { btn.disabled = false; btn.textContent = 'Mandat anlegen'; }
      // Fehlermeldung bleibt sichtbar (ausserhalb Modal)
      if (errEl) { errEl.textContent = '⚠️ Demo-Modus: Backend nicht erreichbar — Daten werden nicht gespeichert.'; errEl.style.color = 'var(--warn)'; errEl.style.display = 'block'; }
      return;
    }
    // API-Fehler (4xx/5xx): kein lokaler Fallback
    showErr('Client konnte nicht angelegt werden: ' + (ce.detail || ce.message || 'HTTP ' + (ce.status || '?')));
    return;
  }

  // Schritt 2: Mandat anlegen
  // Sprint 4 Phase 3: optionale Mortalitaets-Felder (BFS-Sterbetafel)
  var sexEl=document.getElementById('nc-sex');
  var useMortalityEl=document.getElementById('nc-use-mortality');
  var clientSex=sexEl?(sexEl.value||null):null;
  var useMortality=useMortalityEl?!!useMortalityEl.checked:false;
  var clientBirthYear=null;
  if(dob&&typeof dob==='string'&&dob.length>=4){
    var yr=parseInt(dob.substring(0,4),10);
    if(yr>1900&&yr<2100)clientBirthYear=yr;
  }
  // BASE-CURRENCY-HARDCODED-001 (Kontrollrunde 2026-09-27): war fest auf
  // 'CHF' verdrahtet, obwohl das Backend base_currency frei pro Mandat
  // entgegennimmt (routers/mandates.py) -- jedes ueber die Standard-UI
  // angelegte Fremdwaehrungs-Mandat (z.B. EUR fuer ein DE-Mandat) blieb
  // dadurch fuer immer auf CHF eingefroren, ohne jeden UI-Pfad zur
  // Korrektur. currencyEl-Fallback auf 'CHF' erhaelt das Backwards-Compat-
  // Verhalten, falls das Select-Element je fehlen sollte.
  var currencyEl=document.getElementById('nc-currency');
  var baseCurrency=(currencyEl&&currencyEl.value)?currencyEl.value:'CHF';
  var mandatePayload={
    mandate_number: mandateNum,
    mandate_type: mType,
    base_currency: baseCurrency,
    advisory_language: 'DE'
  };
  if(clientBirthYear)mandatePayload.client_birth_year=clientBirthYear;
  if(clientSex==='M'||clientSex==='F')mandatePayload.client_sex=clientSex;
  if(useMortality)mandatePayload.use_mortality_simulation=true;
  var mandateData;
  try {
    mandateData = await API.post('/clients/' + currentClientId + '/mandates', mandatePayload);
    currentMandateId = mandateData.id;
    currentMandateData = mandateData;
  } catch(me) {
    if (isNetworkDown(me)) {
      // Client wurde angelegt, Mandat nicht — ehrlich kommunizieren
      // PREF-LEAK-NEW-CLIENT-001: kein Mandat heisst KEIN Mandat -- nicht
      // das des zuvor geoeffneten Kunden.
      currentMandateId = null;
      addToSidebar(currentClientId, '⚠️ kein Mandat');
      showNewClientScreen(firstName, lastName, mType, {dob:dob, canton:canton, household:household});
      cm('m-nc');
      try{showAppWarn('Kunde angelegt, aber Mandat-Anlage fehlgeschlagen (Netzwerk).',{title:'Teilweise erfolgreich'});}catch(noticeErr){}
      if (btn) { btn.disabled = false; btn.textContent = 'Mandat anlegen'; }
      return;
    }
    var mandErr='Mandat konnte nicht angelegt werden: ' + (me.detail || me.message || 'HTTP ' + (me.status || '?'));
    showErr(mandErr);
    try{showAppError(mandErr,{title:'Mandat-Anlage fehlgeschlagen'});}catch(noticeErr){}
    return;
  }

  // Schritt 3: Erfolg — liveClients aktualisieren damit der Sidebar-Click loadClientById nutzt
  if(clientData&&!liveClients.find(function(c){return c.id===clientData.id;})){
    liveClients.unshift(clientData);
  }
  addToSidebar(currentClientId, '');
  showNewClientScreen(firstName, lastName, mType, {dob:dob, canton:canton, household:household});
  cm('m-nc');
  try{showAppSuccess('Mandat '+mandateNum+' für '+firstName+' '+lastName+' angelegt',{title:'Neues Mandat'});}catch(noticeErr){}
  ['nc-firstname','nc-lastname','nc-canton'].forEach(function(id){
    var el=document.getElementById(id); if(el)el.value='';
  });
  var dobEl=document.getElementById('nc-dob'); if(dobEl)dobEl.value='';
  if (btn) { btn.disabled = false; btn.textContent = 'Mandat anlegen'; }
}

function showNewClientScreen(firstName, lastName, mType, meta) {
  meta = meta || {};
  currentPersona = {
    name: firstName+' '+lastName,
    first_name: firstName,
    last_name: lastName,
    mandate_type: mType,
    date_of_birth: meta.dob || null,
    canton: meta.canton || null,
    household_type: meta.household || null,
    household: meta.household || null,
    language: 'DE'
  };
  if(window.aresResetMandateView)aresResetMandateView();
  // E2E2-06: vollstaendige Mandatsantwort (Basiswaehrung, Geburtsjahr) behalten.
  if(!(currentMandateData&&currentMandateData.id&&currentMandateData.id===currentMandateId))currentMandateData={id:currentMandateId||null,mandate_type:mType};
  currentGoals = [];
  _currentGoalsLoadedOnce = false;
  currentCashflows = [];
  currentInflows = [];
  currentCashflowSummary = null;
  currentCashflowProjection = null;
  riskHorizonTouched = false;

  var phS = document.querySelector('#page-sd .ph-s');
  if (phS) phS.textContent = firstName + ' ' + lastName + ' \u00b7 ' + mType + ' \u00b7 Neu angelegt';

  strategyState={allocation:null,recommendation:null,activeMandateId:currentMandateId,lastGeneratedAt:0,loading:false,dirty:true,risk:null,buildingBlocks:[],marketRuntime:null};
  if(typeof syncStrategyStaleView==='function')syncStrategyStaleView();
  hydrateRiskQuestionnaire(null);
  renderRiskSummary(null);
  renderEngineRuntimePanels(null);
  renderPortfolioSections([]);
  renderHouseholdGridFromCurrentPersona();
  // PREF-LEAK-NEW-CLIENT-001 (Assetallocation-Audit 2026-10-14):
  // collectAllocationPreferencesFromUI() liest das LIVE-DOM. Ohne Resync
  // standen dort noch ESG-Policy, Ausschluesse, Limits und Mindestreserve
  // des zuvor geoeffneten Kunden -- und die erste Strategieberechnung des
  // neuen Mandats schickte sie mit (live gemessen: esg best_in_class,
  // Tabak exclude, minReserve 250'000 statt none/neutral/leer).
  syncAllocationPreferences();

  document.querySelectorAll('.kpir .kv').forEach(function(el){el.textContent='\u2014';});
  document.querySelectorAll('.kpir .ks').forEach(function(el){el.textContent='\u2014';});

  var av = document.getElementById('asset-view');
  if (av) av.innerHTML = '<div style="color:var(--n4);font-size:12px;padding:20px;text-align:center">Noch keine Verm&ouml;gensangaben erfasst.<br>Bitte Risikoprofil ausf&uuml;llen und Verm&ouml;gen erfassen.</div>';

  var zf = document.getElementById('zufluss-rows');
  if (zf) zf.innerHTML = '<div style="color:var(--n4);font-size:12px;padding:12px 0">Noch keine Einnahmen erfasst.</div>';
  var inflowRows = document.getElementById('inflow-rows');
  if (inflowRows) inflowRows.innerHTML = '<div style="color:var(--n4);font-size:12px;padding:12px 0">Noch keine Vermögenszuflüsse erfasst.</div>';
  var af = document.getElementById('abfluss-rows');
  if (af) af.innerHTML = '<div style="color:var(--n4);font-size:12px;padding:12px 0">Noch keine Ausgaben erfasst.</div>';
  var zl = document.getElementById('zl');
  if (zl) zl.innerHTML = journeyEmptyHint('Noch keine Ziele. Definieren Sie Lebensziele wie Pensionierung, Eigenheim oder Schenkung — sie steuern die zielbasierte Asset Allocation und den Vermögensverzehr.');

  document.title = 'Ares \u00b7 ' + firstName + ' ' + lastName;
  go('sd');
}

// ADMIN USER MANAGEMENT (Redesign 2026-06-10: moderne Tabelle + Rollen-Rechte)
// Zuweisbare Rollen laut Backend-Schema (schemas/users.py): admin/advisor/readonly.
// super_admin (Tenant-Operator) + client (Portal) werden hier NICHT angelegt.
var ADMIN_ROLE_META = {
  admin:    { label: 'Administrator', tone: 'danger',  rights: 'Globale Kundensicht · Benutzer & Systemdaten verwalten · CMA/House-Matrix ändern' },
  advisor:  { label: 'Berater',       tone: 'info',    rights: 'Eigene Kunden & Mandate anlegen/bearbeiten · keine Systemverwaltung' },
  readonly: { label: 'Lesend',        tone: 'neutral', rights: 'Nur Ansicht · keine Schreibrechte' },
  portfolio_management: { label: 'Portfolio Management', tone: 'warn', rights: 'Kapitalmarktannahmen pro Jurisdiktion freigeben (data_derived → committee_approved) · keine sonstige Systemverwaltung' }
};
function adminRoleLabel(role){ return (ADMIN_ROLE_META[role] && ADMIN_ROLE_META[role].label) || role || '—'; }
function adminRoleBadge(role){
  var m = ADMIN_ROLE_META[role] || { label: role, tone: 'neutral' };
  return '<span class="admin-badge ' + m.tone + ' no-dot">' + escapeHtml(m.label) + '</span>';
}
function adminTile(k, v, tone, sub){
  return '<div class="admin-tile ' + (tone||'') + '"><div class="admin-tile-k">' + escapeHtml(k) + '</div>'
    + '<div class="admin-tile-v">' + escapeHtml(v) + '</div>'
    + (sub ? '<div class="admin-tile-s">' + escapeHtml(sub) + '</div>' : '') + '</div>';
}
// Passwort-Staerke 0..5 (Laenge + Zeichenklassen).
function adminPwStrength(pw){
  pw = String(pw||''); var s = 0;
  if (pw.length >= 10) s++;
  if (pw.length >= 14) s++;
  if (/[A-Z]/.test(pw) && /[a-z]/.test(pw)) s++;
  if (/[0-9]/.test(pw)) s++;
  if (/[^A-Za-z0-9]/.test(pw)) s++;
  return s;
}
function adminPwHint(inputId, hintId){
  var pw = (document.getElementById(inputId)||{}).value || '';
  var hint = document.getElementById(hintId);
  if (!hint) return;
  if (!pw) { hint.textContent = ''; return; }
  if (pw.length < 10) {
    hint.textContent = '✗ mindestens 10 Zeichen erforderlich (' + pw.length + '/10)';
    hint.style.color = 'var(--neg)';
    return;
  }
  var labels = ['', 'schwach', 'schwach', 'mittel', 'gut', 'stark'];
  var s = adminPwStrength(pw);
  hint.textContent = '✓ ' + pw.length + ' Zeichen · Stärke: ' + (labels[s] || 'gut');
  hint.style.color = s >= 4 ? 'var(--pos)' : (s >= 3 ? 'var(--warn)' : 'var(--n5)');
}
// Passwort-Feld ein-/ausblenden (Toggle-Button ruft das).
function adminTogglePwVisibility(inputId, btn){
  var el = document.getElementById(inputId);
  if (!el) return;
  var show = el.type === 'password';
  el.type = show ? 'text' : 'password';
  if (btn) btn.textContent = show ? 'Verbergen' : 'Anzeigen';
}

async function loadAdminUserList() {
  var container = document.getElementById('ul-list');
  if (!container) return;
  container.textContent = 'Wird geladen…';
  try {
    var users = await API.get('/users');
    adminSystemState.users = Array.isArray(users) ? users : [];
    renderAdminDashboard();
    renderAdminUserSummary(adminSystemState.users);
    adminRenderUserTable();
  } catch(e) {
    container.textContent = 'Fehler beim Laden: ' + parseApiError(e, 'Benutzerliste konnte nicht geladen werden.');
  }
}

function adminFilterUserList(){ adminRenderUserTable(); }

function adminRenderUserTable() {
  var container = document.getElementById('ul-list');
  if (!container) return;
  var users = Array.isArray(adminSystemState.users) ? adminSystemState.users : [];
  var currentUserId = (currentUser && currentUser.id) || null;
  var q = ((document.getElementById('ul-search')||{}).value || '').trim().toLowerCase();
  var roleFilter = (document.getElementById('ul-role-filter')||{}).value || '';
  var showInactive = ((document.getElementById('ul-show-inactive')||{checked:true}).checked) !== false;
  var rows = users.filter(function(u){
    if (roleFilter && String(u.role||'') !== roleFilter) return false;
    if (!showInactive && Number(u.is_active) !== 1) return false;
    if (q) {
      var hay = (String(u.full_name||'') + ' ' + String(u.username||'') + ' ' + String(u.email||'')).toLowerCase();
      if (hay.indexOf(q) === -1) return false;
    }
    return true;
  });
  if (!rows.length) {
    container.innerHTML = '<div class="admin-empty" style="padding:18px"><div class="admin-empty-icon">&#128100;</div>'
      + '<div class="admin-empty-title">Keine Benutzer</div><div class="admin-empty-body">'
      + (users.length ? 'Kein Treffer für den aktuellen Filter.' : 'Es sind noch keine Benutzer erfasst.') + '</div></div>';
    return;
  }
  var html = '<div class="admin-tbl-wrap"><table class="admin-tbl"><thead><tr>'
    + '<th>Name</th><th>Benutzername</th><th>Rolle</th><th>Status</th><th>Letzter Login</th><th style="text-align:right">Aktion</th>'
    + '</tr></thead><tbody>';
  rows.forEach(function(u){
    var sid = escapeHtml(u.id);
    var isSelf = String(u.id) === String(currentUserId);
    var statusBadge = u.is_active ? '<span class="admin-badge ok no-dot">aktiv</span>' : '<span class="admin-badge neutral no-dot">inaktiv</span>';
    var lastLogin = u.last_login_at ? escapeHtml(adminFormatDateTime(u.last_login_at)) : '<span style="color:var(--n4)">nie</span>';
    html += '<tr>'
      + '<td><strong>' + escapeHtml(u.full_name||'') + '</strong>' + (isSelf ? ' <span style="color:var(--n4);font-size:12px">(Sie)</span>' : '') + (u.email ? '<div style="color:var(--n4);font-size:12px">' + escapeHtml(u.email) + '</div>' : '') + '</td>'
      + '<td><em style="color:var(--n5)">' + escapeHtml(u.username||'') + '</em></td>'
      + '<td>' + adminRoleBadge(u.role) + '</td>'
      + '<td>' + statusBadge + '</td>'
      + '<td style="font-size:12px;color:var(--n5)">' + lastLogin + '</td>'
      + '<td style="text-align:right"><button class="admin-icon-btn" onclick="toggleAdminUserEdit(\'' + sid + '\')">Bearbeiten</button></td>'
      + '</tr>';
    html += '<tr id="ul-edit-' + sid + '" style="display:none"><td colspan="6" style="background:var(--bg2)">'
      + '<div style="display:grid;grid-template-columns:1fr 1fr 1fr auto;gap:8px;align-items:end">'
      + '<div><label style="font-size:12px;color:var(--n4);display:block;margin-bottom:2px">Name</label><input class="fi" id="ul-name-' + sid + '" value="' + escapeHtml(u.full_name||'') + '" style="font-size:12px"></div>'
      + '<div><label style="font-size:12px;color:var(--n4);display:block;margin-bottom:2px">E-Mail</label><input class="fi" id="ul-email-' + sid + '" value="' + escapeHtml(u.email||'') + '" style="font-size:12px"></div>'
      + '<div><label style="font-size:12px;color:var(--n4);display:block;margin-bottom:2px">Rolle</label><select class="fsel" id="ul-role-' + sid + '" style="font-size:12px"' + (isSelf ? ' disabled title="Eigene Rolle kann nicht geändert werden"' : '') + '>'
      + '<option value="advisor"' + (u.role==='advisor'?' selected':'') + '>Berater</option>'
      + '<option value="readonly"' + (u.role==='readonly'?' selected':'') + '>Lesend</option>'
      + '<option value="admin"' + (u.role==='admin'?' selected':'') + '>Administrator</option>'
      + '<option value="portfolio_management"' + (u.role==='portfolio_management'?' selected':'') + '>Portfolio Management</option>'
      + '</select></div>'
      + '<label class="admin-switch" style="padding-bottom:5px"' + (isSelf ? ' title="Eigenes Konto kann nicht deaktiviert werden"' : '') + '><input type="checkbox" id="ul-active-' + sid + '"' + (u.is_active ? ' checked' : '') + (isSelf ? ' disabled' : '') + '><span class="admin-switch-track"></span><span>Aktiv</span></label>'
      + '</div>'
      + '<div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;margin-top:8px">'
      + '<button class="btn-p admin-primary-btn" style="font-size:12px;padding:4px 12px" onclick="saveAdminUser(\'' + sid + '\')">Speichern</button>'
      + '<button class="admin-icon-btn" onclick="toggleAdminPasswordReset(\'' + sid + '\')">Passwort zurücksetzen</button>'
      + '</div>'
      + '<div id="ul-pw-' + sid + '" style="display:none;margin-top:8px">'
      + '<div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">'
      + '<input class="fi" id="ul-newpw-' + sid + '" type="password" placeholder="Neues Passwort (min. 10 Zeichen)" style="font-size:12px;flex:1;min-width:180px" oninput="adminPwHint(\'ul-newpw-' + sid + '\',\'ul-pwhint-' + sid + '\')">'
      + '<button class="admin-icon-btn" type="button" onclick="adminTogglePwVisibility(\'ul-newpw-' + sid + '\',this)">Anzeigen</button>'
      + '<button class="btn-p" style="font-size:12px;padding:4px 12px" onclick="doAdminPasswordReset(\'' + sid + '\')">Setzen</button>'
      + '</div><div id="ul-pwhint-' + sid + '" style="font-size:12px;margin-top:3px;color:var(--n5)"></div>'
      + '</div>'
      + '<div id="ul-error-' + sid + '" style="color:var(--neg);font-size:12px;margin-top:4px;display:none"></div>'
      + '</td></tr>';
  });
  html += '</tbody></table></div>';
  container.innerHTML = html;
}

function toggleAdminUserEdit(userId) {
  var panel = document.getElementById('ul-edit-' + userId);
  if (!panel) return;
  panel.style.display = (panel.style.display === 'none' || !panel.style.display) ? 'table-row' : 'none';
}

function toggleAdminPasswordReset(userId) {
  var panel = document.getElementById('ul-pw-' + userId);
  if (!panel) return;
  panel.style.display = panel.style.display === 'none' ? 'block' : 'none';
}

async function saveAdminUser(userId) {
  var nameEl = document.getElementById('ul-name-' + userId);
  var emailEl = document.getElementById('ul-email-' + userId);
  var roleEl = document.getElementById('ul-role-' + userId);
  var activeEl = document.getElementById('ul-active-' + userId);
  var errEl = document.getElementById('ul-error-' + userId);
  if (errEl) {
    errEl.style.display = 'none';
    errEl.textContent = '';
  }
  var body = {};
  if (nameEl) body.full_name = nameEl.value.trim() || undefined;
  if (emailEl) body.email = emailEl.value.trim() || null;
  if (roleEl && !roleEl.disabled) body.role = roleEl.value;
  if (activeEl && !activeEl.disabled) body.is_active = activeEl.checked;
  if (body.role === 'admin' && !(await adminConfirmRisk('Admin-Rolle vergeben?', 'Administratorinnen und Administratoren sehen alle Kunden und können System- sowie Beratungsannahmen ändern.'))) return;
  if (body.is_active === false && !(await adminConfirmRisk('Benutzer deaktivieren?', 'Deaktivierte Benutzer können sich nicht mehr anmelden. Bestehende Audit-Einträge bleiben erhalten.'))) return;
  try {
    await API.put('/users/' + userId, body);
    showAdminResult('✓ Benutzer gespeichert', false);
    await loadAdminUserList();
  } catch(e) {
    if (errEl) {
      errEl.textContent = parseApiError(e, 'Benutzer konnte nicht gespeichert werden.');
      errEl.style.display = 'block';
    }
  }
}

async function doAdminPasswordReset(userId) {
  var pwEl = document.getElementById('ul-newpw-' + userId);
  var errEl = document.getElementById('ul-error-' + userId);
  if (errEl) {
    errEl.style.display = 'none';
    errEl.textContent = '';
  }
  var newPassword = pwEl ? pwEl.value : '';
  if (newPassword.length < 10) {
    if (errEl) { errEl.textContent = 'Passwort muss mindestens 10 Zeichen lang sein.'; errEl.style.display = 'block'; }
    return;
  }
  try {
    await API.put('/users/' + userId + '/password', { new_password: newPassword });
    if (pwEl) pwEl.value = '';
    var panel = document.getElementById('ul-pw-' + userId);
    if (panel) panel.style.display = 'none';
    showAdminResult('✓ Passwort zurückgesetzt', false);
    await loadAdminUserList();
  } catch(e) {
    if (errEl) {
      errEl.textContent = parseApiError(e, 'Passwort konnte nicht zurückgesetzt werden.');
      errEl.style.display = 'block';
    }
  }
}

function renderAdminUserSummary(users) {
  var box = document.getElementById('admin-user-summary');
  if (!box) return;
  var rows = Array.isArray(users) ? users : [];
  var admins = rows.filter(function(u){ return String(u.role || '') === 'admin' && Number(u.is_active) === 1; }).length;
  var advisors = rows.filter(function(u){ return String(u.role || '') === 'advisor' && Number(u.is_active) === 1; }).length;
  var readonly = rows.filter(function(u){ return String(u.role || '') === 'readonly' && Number(u.is_active) === 1; }).length;
  var inactive = rows.filter(function(u){ return Number(u.is_active) !== 1; }).length;
  box.innerHTML = '<div class="admin-tile-grid">'
    + adminTile('Administratoren', String(admins), admins >= 2 ? 'ok' : 'warn', admins >= 2 ? 'Ausfallsicher (≥2 aktiv)' : 'Zweiten Admin empfohlen')
    + adminTile('Berater', String(advisors), 'info', 'Aktive Schreibnutzer')
    + adminTile('Lesend', String(readonly), 'neutral', 'Nur Ansicht')
    + adminTile('Inaktiv', String(inactive), inactive ? 'warn' : 'ok', 'Gesperrt / ehemalig')
    + '</div>';
}
// ADMIN AUDIT LOG
var _auditLogOffset = 0;
var _auditLogTotal = 0;
var _auditLogLimit = 50;

function adminSetAuditAction(action) {
  var sel = document.getElementById('al-action-filter');
  if (sel) sel.value = action || '';
  loadAdminAuditLog(0);
}

function renderAdminAuditSummary(data) {
  var box = document.getElementById('admin-audit-summary');
  if (!box) return;
  data = data || {};
  var entries = Array.isArray(data.entries) ? data.entries : [];
  var counts = {};
  entries.forEach(function(entry) {
    var action = String(entry.action || 'UNKNOWN');
    counts[action] = (counts[action] || 0) + 1;
  });
  var latest = entries[0] || null;
  box.innerHTML =
    '<div class="admin-health-panel">'
    + '<div style="display:flex;justify-content:space-between;gap:10px;align-items:flex-start;flex-wrap:wrap">'
    + '<div><div class="admin-health-k">Audit</div>'
    + '<div class="admin-health-v">' + escapeHtml(data.total != null ? adminFormatCount(data.total) : 'n/a') + '</div>'
    + '<div class="admin-health-sub">' + escapeHtml(latest ? ('Letzter Eintrag: ' + adminFormatDateTime(latest.created_at)) : 'Noch keine Einträge geladen.') + '</div></div>'
    + '<div class="admin-health-actions" style="margin-top:0">'
    + '<button class="admin-link-btn" onclick="adminSetAuditAction(\'\')">Alle</button>'
    + '<button class="admin-link-btn" onclick="adminSetAuditAction(\'UPDATE\')">Änderungen</button>'
    + '<button class="admin-link-btn" onclick="adminSetAuditAction(\'DELETE\')">Löschungen</button>'
    + '<button class="admin-link-btn" onclick="adminSetAuditAction(\'LOGIN\')">Logins</button>'
    + '</div></div>'
    + '<div class="admin-health-sub">Diese Seite: CREATE ' + String(counts.CREATE || 0) + ', UPDATE ' + String(counts.UPDATE || 0) + ', DELETE ' + String(counts.DELETE || 0) + '.</div>'
    + '</div>';
  normalizeVisibleMojibake(box);
}
// Redesign 2026-06-10: Audit-Filter laedt automatisch (debounced) statt
// separatem Laden-Klick. Select feuert direkt, Suchfeld nach 350ms Ruhe / Enter.
var _auditFilterTimer = null;
function adminAuditFilterChanged() {
  if (_auditFilterTimer) clearTimeout(_auditFilterTimer);
  _auditFilterTimer = setTimeout(function() { loadAdminAuditLog(0); }, 350);
}
async function loadAdminAuditLog(offset) {
  var btn = document.getElementById('btn-al-load');
  var tableEl = document.getElementById('al-table');
  var paginationEl = document.getElementById('al-pagination');
  var errEl = document.getElementById('al-error');
  if (errEl) { errEl.style.display = 'none'; errEl.textContent = ''; }
  if (btn) { btn.disabled = true; btn.textContent = 'Lädt…'; }
  if (tableEl) tableEl.textContent = '';
  if (paginationEl) paginationEl.textContent = '';

  var action = (document.getElementById('al-action-filter') || {}).value || '';
  var q = ((document.getElementById('al-q-filter') || {}).value || '').trim();

  var nextOffset = Number(offset || 0);
  if (!isFinite(nextOffset) || nextOffset < 0) nextOffset = 0;
  var params = 'limit=' + _auditLogLimit + '&offset=' + nextOffset;
  if (action) params += '&action=' + encodeURIComponent(action);
  if (q) params += '&q=' + encodeURIComponent(q);

  try {
    var data = await API.get('/admin/system/audit-log?' + params);
    adminSystemState.audit = data || null;
    renderAdminDashboard();
    _auditLogOffset = data.offset || 0;
    _auditLogTotal = data.total || 0;
    _auditLogLimit = data.limit || 50;
    renderAdminAuditSummary(data);
    renderAuditLogTable(data.entries || [], tableEl);
    renderAuditLogPagination(paginationEl);
  } catch(e) {
    if (errEl) {
      errEl.textContent = parseApiError(e, 'Audit-Log konnte nicht geladen werden.');
      errEl.style.display = 'block';
    }
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Laden'; }
  }
}

// Neuer Benutzer anlegen (Admin)
async function createNewUser() {
  var fullName = (document.getElementById('nu-fullname')||{value:''}).value.trim();
  var username = (document.getElementById('nu-username')||{value:''}).value.trim();
  var password = (document.getElementById('nu-password')||{value:''}).value;
  var role     = (document.getElementById('nu-role')||{value:'advisor'}).value;
  var email    = (document.getElementById('nu-email')||{value:''}).value.trim() || null;
  var errEl    = document.getElementById('nu-error');
  var btn      = document.getElementById('btn-nu-submit');

  if (!fullName || !username || !password) {
    if (errEl) { errEl.textContent = 'Bitte Name, Benutzername und Passwort eingeben.'; errEl.style.display='block'; }
    return;
  }
  if (password.length < 10) {
    if (errEl) { errEl.textContent = 'Passwort muss mindestens 10 Zeichen lang sein.'; errEl.style.display='block'; }
    return;
  }
  if (role === 'admin' && !(await adminConfirmRisk('Neuen Administrator anlegen?', 'Diese Rolle hat globale Kundensicht und darf Systemdaten, Benutzer und Beratungsannahmen verwalten.'))) return;
  if (errEl) errEl.style.display = 'none';
  if (btn) { btn.disabled = true; btn.textContent = 'Wird angelegt...'; }

  try {
    var data = await API.post('/users', {
      username: username,
      password: password,
      full_name: fullName,
      email: email,
      role: role
    });
    showAdminResult('\u2713 Benutzer angelegt:\n  Name: ' + data.full_name + '\n  Login: ' + data.username + '\n  Rolle: ' + data.role, false);
    try{showAppSuccess('Benutzer '+data.username+' angelegt ('+data.role+')',{title:'Neuer Benutzer'});}catch(noticeErr){}
    ['nu-fullname','nu-username','nu-password','nu-email'].forEach(function(id){
      var el=document.getElementById(id); if(el)el.value='';
    });
    var nuHint=document.getElementById('nu-pwhint'); if(nuHint){ nuHint.textContent=''; nuHint.style.color='var(--n5)'; }
    await loadAdminUserList();
    if (btn) { btn.disabled=false; btn.textContent='Benutzer anlegen'; }
  } catch(e) {
    var msg = e.detail || e.message || String(e);
    if (errEl) { errEl.textContent = 'Fehler: ' + msg; errEl.style.display='block'; }
    try{showAppError('Benutzer-Anlage fehlgeschlagen: '+msg,{title:'Fehler beim Anlegen'});}catch(noticeErr){}
    if (btn) { btn.disabled=false; btn.textContent='Benutzer anlegen'; }
  }
}


// ════════════════════════════════════════════════════════════
// SECTION: HELPERS (parseCHF, showModalFeedback, getActive*)
// ════════════════════════════════════════════════════════════
function showModalFeedback(eid,btn,msg,isErr){
  var e=document.getElementById(eid);
  if(e){e.textContent=msg;e.style.color=isErr?'var(--neg)':'var(--pos)';e.style.display='block';
    if(!isErr)setTimeout(function(){e.style.display='none';},3000);}
  if(btn){btn.disabled=false;btn.textContent=isErr?'Fehler – nochmals':(btn._origText||'Speichern');
    if(!isErr){btn.style.background='var(--pos)';setTimeout(function(){if(btn)btn.style.background='';},2500);}}
}

// App-Notice: globales Notice-System (Toast-Stack rechts oben).
// Verwendung: showAppNotice({level:'error', message:'...', title?:'...', durationMs?:4000, action?:{label,onClick}})
// Levels: 'error' | 'warn' | 'success' | 'info'. Default-Dauer: error=8s, warn=6s, success=4s, info=4s. 0 = manuell (nur close-Button).
function showAppNotice(opts){
  opts=opts||{};
  var stack=document.getElementById('app-notice-stack');
  if(!stack){
    if(typeof console!=='undefined'&&console.warn)console.warn('app-notice-stack fehlt, fallback console:',opts.message);
    return null;
  }
  var level=String(opts.level||'info').toLowerCase();
  if(['error','warn','success','info'].indexOf(level)<0)level='info';
  var defaults={error:8000,warn:6000,success:4000,info:4000};
  var duration=opts.durationMs!=null?Number(opts.durationMs):defaults[level];
  var note=document.createElement('div');
  note.className='app-notice an-'+level;
  var body=document.createElement('div');
  body.className='an-body';
  if(opts.title){
    var t=document.createElement('div');
    t.className='an-title';
    t.textContent=String(opts.title);
    body.appendChild(t);
  }
  var msgNode=document.createElement('div');
  msgNode.textContent=String(opts.message||'');
  body.appendChild(msgNode);
  if(opts.action&&opts.action.label&&typeof opts.action.onClick==='function'){
    var actWrap=document.createElement('div');
    actWrap.className='an-action';
    var actBtn=document.createElement('button');
    actBtn.type='button';
    actBtn.textContent=String(opts.action.label);
    actBtn.onclick=function(){try{opts.action.onClick();}catch(e){} dismiss();};
    actWrap.appendChild(actBtn);
    body.appendChild(actWrap);
  }
  note.appendChild(body);
  var close=document.createElement('button');
  close.type='button';
  close.className='an-close';
  close.setAttribute('aria-label','Schliessen');
  close.innerHTML='&times;';
  close.onclick=function(){dismiss();};
  note.appendChild(close);
  stack.appendChild(note);
  var timer=null;
  function dismiss(){
    if(timer){clearTimeout(timer);timer=null;}
    if(!note.parentNode)return;
    note.classList.add('an-leaving');
    setTimeout(function(){if(note.parentNode)note.parentNode.removeChild(note);},220);
  }
  if(duration>0)timer=setTimeout(dismiss,duration);
  return {dismiss:dismiss,element:note};
}

// Convenience-Wrapper für die häufigsten Fälle
function showAppError(message,opts){return showAppNotice(Object.assign({level:'error',message:message},opts||{}));}
function showAppWarn(message,opts){return showAppNotice(Object.assign({level:'warn',message:message},opts||{}));}
function showAppSuccess(message,opts){return showAppNotice(Object.assign({level:'success',message:message},opts||{}));}
function showAppInfo(message,opts){return showAppNotice(Object.assign({level:'info',message:message},opts||{}));}
function parseApiError(e,fallback){
  return String((e&&e.detail)||(e&&e.message)||fallback||'?');
}
function parseCHF(s){
  var c=normalizeNumberInputCH(String(s||0).replace(/^CHF\s*/i,'')).replace(',','.');
  return Math.round((parseFloat(c)||0)*100);
}
function parseUnitsMilli(value){
  var raw=normalizeNumberInputCH(value||'').replace(',','.').trim();
  if(!raw)return null;
  var units=parseFloat(raw);
  if(!isFinite(units)||units<0)return null;
  return Math.round(units*1000);
}
function formatUnitsInput(value){
  if(value==null||value==='')return '';
  var units=Number(value)/1000;
  if(!isFinite(units))return '';
  return fmtLocaleCH(units,{minimumFractionDigits:0,maximumFractionDigits:3});
}
function parsePercentToBps(value){
  var raw=String(value||'').replace('%','').replace(',','.').trim();
  if(!raw)return null;
  var n=parseFloat(raw);
  return isFinite(n)?Math.round(n*100):null;
}
function escapeHtml(value){
  return String(value==null?'':value)
    .replace(/&/g,'&amp;')
    .replace(/</g,'&lt;')
    .replace(/>/g,'&gt;')
    .replace(/"/g,'&quot;')
    .replace(/'/g,'&#39;');
}
// jsAttrArg(value): produziert einen String der sicher als JS-String-Literal-Inhalt
// in einem HTML-Attribute eingebettet werden kann (z.B. onclick="foo('"+jsAttrArg(v)+"')").
// Behebt den XSS-Bug von escapeHtml() in onclick-Konstrukten:
//   - escapeHtml("O'Brien") → "O&#39;Brien"
//   - Im HTML-Attribute wird &#39; vom Browser zu ' un-entitied
//   - Im JS-String wird ' als String-Terminator interpretiert → JS-Bruch + ggf. XSS
// jsAttrArg eskapiert deshalb erst JS-literal (\\', \\\\, \\n), DANN HTML-attribute
// (&amp;, &quot;, &lt;, &gt;), sodass beide Parser-Pässe korrekt durchlaufen.
function jsAttrArg(value){
  var s = String(value == null ? '' : value);
  // Step 1: JS-string-literal escape (innerhalb single-quote-delimited string)
  s = s.replace(/\\/g, '\\\\').replace(/'/g, "\\'").replace(/\r?\n/g, '\\n');
  // Step 2: HTML-attribute escape (innerhalb double-quote-delimited attribute)
  s = s.replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  return s;
}
function bindClickHandlers(root, selector, handler){
  if(!root||!selector||typeof handler!=='function')return;
  Array.prototype.forEach.call(root.querySelectorAll(selector), function(el){
    el.removeAttribute('onclick');
    el.onclick=function(ev){
      if(ev)ev.preventDefault();
      handler(el, ev);
    };
  });
}
function getInputValue(id){
  var el=document.getElementById(id);
  return el?String(el.value||''):'';
}
function getCheckboxValue(id){
  var el=document.getElementById(id);
  return !!(el&&el.checked);
}
function getRadioValue(name,fallback){
  var el=document.querySelector('input[name="'+name+'"]:checked');
  return el?String(el.value||''):(fallback||'');
}
function joinNotes(parts){
  var items=(parts||[]).map(function(part){return String(part||'').trim();}).filter(Boolean);
  return items.length?items.join(' | '):null;
}
  function bpsToPercentText(bps){
    if(bps==null||isNaN(Number(bps)))return '';
    var pct=fmtNumber(Number(bps)/100,2).replace(/\.00$/,'').replace(/(\.\d)0$/,'$1');
    return pct+'\u00a0%';
  }
  function chfFromRappen(rappen){
    return Math.round((Number(rappen)||0)/100);
  }
  var currentWealthPositions=[];
  function getPropertyPositionLabelById(positionId){
    var match=currentWealthPositions.find(function(pos){return pos&&pos.id===positionId;});
    return match?(match.label||'Immobilienposition'):'';
  }
  function updateMortgageLinkedPropertyOptions(selectedId){
    var select=document.getElementById('maw-mortgage-linked-property');
    var hint=document.getElementById('maw-mortgage-linked-property-hint');
    if(!select)return;
    var selected=selectedId==null?String(select.value||''):String(selectedId||'');
    var properties=currentWealthPositions.filter(function(pos){
      return pos&&pos.position_type==='Immobilien'&&(!Object.prototype.hasOwnProperty.call(pos,'is_active')||pos.is_active!==0);
    });
    var options=['<option value="">Keine direkte Verknüpfung</option>'];
    properties.forEach(function(pos){
      options.push('<option value="'+escapeHtml(pos.id||'')+'">'+escapeHtml(pos.label||'Immobilienposition')+'</option>');
    });
    select.innerHTML=options.join('');
    if(selected&&properties.some(function(pos){return pos.id===selected;}))select.value=selected;
    else select.value='';
    if(hint){
      hint.textContent=properties.length
        ? 'Optional: Hypothek einer bereits erfassten Immobilienposition zuordnen.'
        : 'Für eine exakte Verknüpfung zuerst eine Immobilienposition erfassen.';
    }
  }
  var currentWealthEditId=null;
var currentReviewState={triggers:[],logs:[],documents:[],conflicts:[],suitability:[]};
var liveClientLoadToken=0;
  var currentDecisionChoice='option_a';
  function formatDateSwiss(value){
    if(!value)return '—';
    var txt=String(value).slice(0,10);
    if(!/^\d{4}-\d{2}-\d{2}$/.test(txt))return String(value);
    return txt.split('-').reverse().join('.');
  }
  function formatInputPercent(bps){
    if(bps==null||isNaN(Number(bps)))return '';
    return (Number(bps)/100).toFixed(2).replace(/\.00$/,'').replace(/(\.\d)0$/,'$1');
  }
  function formatInputCHF(rappen){
    if(rappen==null||isNaN(Number(rappen)))return '';
    return String(Math.round(Number(rappen)/100));
  }
  function ensureModalError(modalId,errorId){
    var modal=document.getElementById(modalId);
    if(!modal)return null;
    var existing=document.getElementById(errorId);
    if(existing)return existing;
    var footer=modal.querySelector('.mfooter');
    if(!footer||!footer.parentNode)return null;
    var box=document.createElement('div');
    box.id=errorId;
    box.style.cssText='display:none;color:var(--neg);font-size:12px;padding:4px 0;margin-top:4px';
    footer.parentNode.insertBefore(box,footer);
    return box;
  }
  function ensureWealthEditorDeleteButton(){
    var footer=document.querySelector('#m-aw .mfooter');
    var saveBtn=document.getElementById('btn-maw-save');
    if(!footer||!saveBtn)return;
    var del=document.getElementById('btn-maw-delete');
    if(!del){
      del=document.createElement('button');
      del.id='btn-maw-delete';
      del.type='button';
      del.textContent='Position löschen';
      del.style.cssText='display:none;background:var(--neg);color:#fff;border:none;border-radius:var(--r);font-family:var(--f-s);font-size:12px;padding:6px 13px;cursor:pointer;margin-right:auto';
      del.onclick=function(){ deleteCurrentWealthPosition(); };
      footer.insertBefore(del,saveBtn);
    }
  }
  function cleanupModalAfterClose(id){
    if(id==='m-aw')resetWealthEditor();
    if(id==='m-acf')resetCashflowModal();
    if(id==='m-nz')resetGoalModal();
    if(id==='m-ed'){
      var modal=document.getElementById('m-ed');
      if(modal)modal.dataset.triggerId='';
    }
    if(id==='m-ne'){
      var ne=document.getElementById('ne-trigger-id');
      if(ne)ne.value='';
      advisoryLogCloseCheck(); // advisory-log-finma.js: nie unbemerkt verwerfen
    }
  }
  function prepareModalBeforeOpen(id){
    if(id==='m-ev')resetEventCaptureModal();
    if(id==='m-ne'){advisoryLogPrefill=null;resetAdvisoryLogModal();}
    if(id==='m-nt')resetReviewTriggerModal();
    if(id==='m-contract-edit')resetContractDocumentModal();
    if(id==='m-ed')resetDecisionTemplateModal();
    if(id==='m-acf'&&!currentCashflowEditId)resetCashflowModal();
    if(id==='m-nz'&&!currentGoalEditId)resetGoalModal();
    if(id==='m-aw'&&!currentWealthEditId)resetWealthEditor();
    return true;
  }
  function openLegacyWealthModalRedirect(category){
    resetWealthEditor(category);
    var modal=document.getElementById('m-aw');
    if(modal)modal.classList.add('open');
    showModalFeedback('maw-error',document.getElementById('btn-maw-save'),'Legacy-Editor ersetzt: Bitte die Position im echten Gesamtvermögens-Formular pflegen.',false);
  }
  function resetWealthEditor(defaultCategory){
    currentWealthEditId=null;
    if(typeof syncCcy==="function")syncCcy();
    if(typeof setWealthCurrency==='function')setWealthCurrency(newRecordCurrency());
    var cat=defaultCategory||'Depot';
    [
      'maw-depot-label','maw-depot-bank','maw-depot-account','maw-depot-value',
      'maw-liq-label','maw-liq-bank','maw-liq-value','maw-liq-rate','maw-liq-available',
      'maw-immo-label','maw-immo-address','maw-immo-value','maw-immo-valuation-date','maw-immo-rent',
      'maw-pension-label','maw-pension-institution','maw-pension-value','maw-pension-rate','maw-pension-age','maw-pension-available',
      'maw-pension-interest','maw-pension-maturity-value','maw-pension-maturity-date','maw-pension-tax-chf','maw-pension-tax-pct',
      'maw-alt-label','maw-alt-value','maw-alt-valuation-date','maw-alt-return','maw-alt-location',
      'maw-mortgage-label','maw-mortgage-bank','maw-mortgage-value','maw-mortgage-rate','maw-mortgage-maturity','maw-mortgage-amortization',
      'maw-note'
    ].forEach(function(id){ setInputValue(id,''); });
    ['sc-akt','sc-obl','sc-imm','sc-liq','sc-alt'].forEach(function(id){ setInputValue(id,'0'); });
    setCheckboxValue('maw-immo-rent-inflation',false);
    setSelectValue('maw-cat',cat);
    var catSelect=document.getElementById('maw-cat');
    if(catSelect)catSelect.disabled=false;
    setSelectValue('maw-typ',cat==='Hypothek'?'Verbindlichkeit':(cat==='Depot'||cat==='Liquiditaet'?'Beratungsvermögen':'Anderes Vermögen'));
    setSelectValue('maw-liq-instrument','Kontoguthaben');
    setSelectValue('maw-immo-usage','Selbstgenutzt');
    setSelectValue('maw-pension-type','BVG');
    setSelectValue('maw-pension-payout','Rente');
    setSelectValue('maw-pension-wef','Ja');
    setSelectValue('maw-pension-vehicle','');
    setSelectValue('maw-alt-subtype','Private Equity / Beteiligung');
    setSelectValue('maw-alt-liquidity','Liquide (< 30 Tage)');
    setSelectValue('maw-alt-valuation-method','Marktpreis');
    setSelectValue('maw-mortgage-type','Festhypothek');
    setSelectValue('maw-mortgage-amortization-type','Indirekt (Säule 3a)');
    updateMortgageLinkedPropertyOptions('');
    showAwFields(cat);
    calcSCTotal();
    var saveBtn=document.getElementById('btn-maw-save');
    if(saveBtn){saveBtn.textContent='Speichern';saveBtn.disabled=false;}
    var delBtn=document.getElementById('btn-maw-delete');
    if(delBtn)delBtn.style.display='none';
    var err=document.getElementById('maw-error');
    if(err){err.style.display='none';err.textContent='';}
  }
  function openWealthPositionEditor(positionId){
    var pos=currentWealthPositions.find(function(item){return item&&String(item.id||'')===String(positionId||'');});
    if(!pos){openLegacyWealthModalRedirect('Depot');return;}
    currentWealthEditId=pos.id;
    var cat=pos.position_type==='Liquidität'?'Liquiditaet':(pos.position_type==='Custom'?'Alternative':pos.position_type);
    resetWealthEditor(cat);
    if(typeof setWealthCurrency==='function')setWealthCurrency(pos.currency);
    currentWealthEditId=pos.id;
    var catSelect=document.getElementById('maw-cat');
    if(catSelect)catSelect.disabled=true;
    setSelectValue('maw-cat',cat);
    setSelectValue('maw-typ',pos.assignment||'Anderes Vermögen');
    setInputValue('maw-note',pos.notes||'');
    if(pos.position_type==='Depot'){
      setInputValue('maw-depot-label',pos.label||'');
      setInputValue('maw-depot-bank',pos.depot_bank||'');
      setInputValue('maw-depot-account',pos.depot_account_number||'');
      setInputValue('maw-depot-value',formatInputCHF(pos.current_value_rappen));
      setInputValue('sc-akt',Math.round(Number(pos.alloc_equities_bps||0)/100));
      setInputValue('sc-obl',Math.round(Number(pos.alloc_bonds_bps||0)/100));
      setInputValue('sc-imm',Math.round(Number(pos.alloc_real_estate_bps||0)/100));
      setInputValue('sc-liq',Math.round(Number(pos.alloc_liquidity_bps||0)/100));
      setInputValue('sc-alt',Math.round(Number(pos.alloc_alternatives_bps||0)/100));
      calcSCTotal();
    } else if(pos.position_type==='Liquidität'){
      setInputValue('maw-liq-label',pos.label||'');
      setInputValue('maw-liq-value',formatInputCHF(pos.current_value_rappen));
      setSelectValue('maw-liq-instrument',pos.liquidity_instrument||'Kontoguthaben');
      setInputValue('maw-liq-rate',formatInputPercent(pos.liquidity_interest_rate_bps));
      setInputValue('maw-liq-available',pos.liquidity_available_from||'');
    } else if(pos.position_type==='Immobilien'){
      setInputValue('maw-immo-label',pos.label||'');
      setSelectValue('maw-immo-usage',pos.property_usage||'Selbstgenutzt');
      setInputValue('maw-immo-address',pos.property_address||'');
      setInputValue('maw-immo-value',formatInputCHF(pos.current_value_rappen));
      setInputValue('maw-immo-valuation-date',pos.valuation_date||'');
      setInputValue('maw-immo-rent',formatInputCHF(pos.property_rental_income_rappen));
      setCheckboxValue('maw-immo-rent-inflation',!!pos.property_rental_inflation_linked);
    } else if(pos.position_type==='Vorsorge'){
      setInputValue('maw-pension-label',pos.label||'');
      setSelectValue('maw-pension-type',pos.pension_type||'BVG');
      setInputValue('maw-pension-institution',pos.pension_institution||'');
      setInputValue('maw-pension-value',formatInputCHF(pos.current_value_rappen));
      setInputValue('maw-pension-rate',formatInputPercent(pos.pension_technical_rate_bps));
      setInputValue('maw-pension-age',pos.pension_retirement_age==null?'':pos.pension_retirement_age);
      setSelectValue('maw-pension-payout',pos.pension_payout_form||'Rente');
      setSelectValue('maw-pension-wef',Number(pos.pension_wef_possible||0)?'Ja':'Nein');
      // VORSORGE-PROJECTION-001: Fortschreibung, Bezugsdatum, optionale Aufteilung.
      setSelectValue('maw-pension-vehicle',pos.pension_vehicle||'');
      setInputValue('maw-pension-interest',formatInputPercent(pos.pension_interest_rate_bps));
      setInputValue('maw-pension-maturity-value',formatInputCHF(pos.pension_maturity_value_rappen));
      setInputValue('maw-pension-maturity-date',pos.pension_maturity_date||'');
      setInputValue('maw-pension-available',pos.liquidity_available_from||'');
      setInputValue('maw-pension-tax-chf',formatInputCHF(pos.pension_lumpsum_tax_rappen));
      setInputValue('maw-pension-tax-pct',formatInputPercent(pos.pension_lumpsum_tax_bps));
      setInputValue('sc-akt',Math.round(Number(pos.alloc_equities_bps||0)/100));
      setInputValue('sc-obl',Math.round(Number(pos.alloc_bonds_bps||0)/100));
      setInputValue('sc-imm',Math.round(Number(pos.alloc_real_estate_bps||0)/100));
      setInputValue('sc-liq',Math.round(Number(pos.alloc_liquidity_bps||0)/100));
      setInputValue('sc-alt',Math.round(Number(pos.alloc_alternatives_bps||0)/100));
      calcSCTotal();
      syncPensionVehicleFields();
    } else if(pos.position_type==='Alternative'||pos.position_type==='Custom'){
      setInputValue('maw-alt-label',pos.label||'');
      setSelectValue('maw-alt-subtype',pos.asset_subtype||'Private Equity / Beteiligung');
      setInputValue('maw-alt-value',formatInputCHF(pos.current_value_rappen));
      setInputValue('maw-alt-valuation-date',pos.valuation_date||'');
      setInputValue('maw-alt-return',formatInputPercent(pos.asset_expected_return_bps));
      setSelectValue('maw-alt-liquidity',pos.asset_liquidity||'Liquide (< 30 Tage)');
      setSelectValue('maw-alt-valuation-method',pos.asset_valuation_method||'Marktpreis');
      setInputValue('maw-alt-location',pos.asset_location||'');
    } else if(pos.position_type==='Hypothek'){
      setInputValue('maw-mortgage-label',pos.label||'');
      setInputValue('maw-mortgage-bank',pos.mortgage_bank||'');
      setInputValue('maw-mortgage-value',formatInputCHF(pos.current_value_rappen));
      setSelectValue('maw-mortgage-type',pos.mortgage_type||'Festhypothek');
      setInputValue('maw-mortgage-rate',formatInputPercent(pos.mortgage_interest_rate_bps));
      setInputValue('maw-mortgage-maturity',pos.mortgage_maturity_date||'');
      setInputValue('maw-mortgage-amortization',formatInputCHF(pos.mortgage_amortization_rappen));
      setSelectValue('maw-mortgage-amortization-type',pos.mortgage_amortization_type||'Indirekt (Säule 3a)');
      updateMortgageLinkedPropertyOptions(pos.mortgage_linked_property_id||'');
    }
    showAwFields(cat);
    var saveBtn=document.getElementById('btn-maw-save');
    if(saveBtn){saveBtn.textContent='Aktualisieren';saveBtn.disabled=false;}
    var delBtn=document.getElementById('btn-maw-delete');
    if(delBtn)delBtn.style.display='inline-block';
    var err=document.getElementById('maw-error');
    if(err){err.style.display='none';err.textContent='';}
    var modal=document.getElementById('m-aw');
    if(modal){syncCcy(pos.currency,modal);modal.classList.add('open');}
  }
  function deleteWealthPositionById(positionId){
    currentWealthEditId=positionId||null;
    deleteCurrentWealthPosition();
  }
  async function deleteCurrentWealthPosition(){
    var positionId=currentWealthEditId;
    if(!positionId)return;
    var cid=getActiveClientId();
    var isDemo=isDemoClientId(positionId)||isDemoClientId(cid);
    if(!(await uiConfirm(isDemo?'Position entfernen (Demo)?':'Vermögensposition wirklich löschen?')))return;
    if(isDemo){
      currentWealthPositions=currentWealthPositions.filter(function(pos){return String(pos.id||'')!==String(positionId);});
      renderWealthPositions(currentWealthPositions);
      cm('m-aw');
      return;
    }
    try{
      await API.del('/clients/'+cid+'/wealth-positions/'+positionId);
      await refreshWealthUI(cid);
      markStrategyDirty('Vermögensposition gelöscht: Strategie neu berechnen.', true);
      try{showAppSuccess('Vermögensposition gelöscht',{title:'Position entfernt'});}catch(noticeErr){}
      cm('m-aw');
    }catch(e){
      var dwpErr=pensionTransferGuardMessage(e);
      showModalFeedback('maw-error',document.getElementById('btn-maw-save'),dwpErr,true);
      try{showAppError(dwpErr,{title:'Vermögensposition nicht gelöscht'});}catch(noticeErr){}
    }
  }
  function bindEventCaptureModal(){
    var ev=document.getElementById('m-ev');
    if(!ev)return;
    var evFields=ev.querySelectorAll('.mbody select, .mbody input, .mbody textarea');
    if(evFields[0])evFields[0].id='ev-type';
    if(evFields[1])evFields[1].id='ev-date';
    if(evFields[2])evFields[2].id='ev-details';
    if(evFields[3])evFields[3].id='ev-action';
    var evType=document.getElementById('ev-type');
    if(evType && !evType.dataset.runtimeBound){
      [
        'Pensionierung / Ruhestand',
        'Jobwechsel / Kündigung',
        'Erbschaft erhalten',
        'Scheidung / Trennung',
        'Todesfall Haushaltsmitglied',
        'Immobilienkauf / -verkauf',
        'Grosse Einzahlung (>20%)',
        'Grosse Entnahme (>20%)',
        'Externe Depot-Änderung',
        'Zieländerung',
        'Gesundheitliche Veränderung',
        'Anderes Ereignis'
      ].forEach(function(label,idx){
        if(evType.options[idx]){
          evType.options[idx].value=label;
          evType.options[idx].textContent=label;
        }
      });
      evType.dataset.runtimeBound='1';
    }
    var evAction=document.getElementById('ev-action');
    if(evAction && !evAction.dataset.runtimeBound){
      [
        ['review','Review-Termin auslösen'],
        ['risk','Risikoprofil neu prüfen'],
        ['goals','Ziele anpassen'],
        ['document','Nur dokumentieren - kein Handlungsbedarf']
      ].forEach(function(meta,idx){
        if(evAction.options[idx]){
          evAction.options[idx].value=meta[0];
          evAction.options[idx].textContent=meta[1];
        }
      });
      evAction.dataset.runtimeBound='1';
    }
    ensureModalError('m-ev','ev-error');
    if(!document.getElementById('ev-calendar')){
      var row=document.createElement('div');
      row.className='frow';
      row.innerHTML='<div class="fg"><label style="display:flex;align-items:center;gap:8px;font-size:12px;color:var(--n6);cursor:pointer"><input id="ev-calendar" type="checkbox" checked>Kalendereintrag für den Review mitgeben (.ics)</label></div>';
      ev.querySelector('.mbody').appendChild(row);
    }
    var evSave=ev.querySelector('.mfooter .btn-p');
    if(evSave){evSave.id='btn-ev-save';evSave.setAttribute('onclick','runtimeProtokolliereEreignis()');}
  }
  function bindAdvisoryLogModal(){
    var ne=document.getElementById('m-ne');
    if(!ne)return;
    var neFields=ne.querySelectorAll('.mbody input, .mbody select, .mbody textarea');
    if(neFields[0])neFields[0].id='ne-date';
    if(neFields[1])neFields[1].id='ne-decision';
    if(neFields[2])neFields[2].id='ne-title';
    if(neFields[3])neFields[3].id='ne-description';
    if(!document.getElementById('ne-trigger-id')){
      var hidden=document.createElement('input');
      hidden.type='hidden';
      hidden.id='ne-trigger-id';
      ne.querySelector('.mbody').prepend(hidden);
    }
    ensureModalError('m-ne','ne-error');
    var neSave=ne.querySelector('.mfooter .btn-p');
    if(neSave){neSave.id='btn-ne-save';neSave.setAttribute('onclick','saveAdvisoryLogEntry()');}
  }
  function bindReviewTriggerModal(){
    var nt=document.getElementById('m-nt');
    if(!nt)return;
    var ntFields=nt.querySelectorAll('.mbody input, .mbody select');
    if(ntFields[0])ntFields[0].id='nt-type';
    if(ntFields[1])ntFields[1].id='nt-name';
    if(ntFields[2])ntFields[2].id='nt-threshold';
    ensureModalError('m-nt','nt-error');
    var ntSave=nt.querySelector('.mfooter .btn-p');
    if(ntSave){ntSave.id='btn-nt-save';ntSave.setAttribute('onclick','saveReviewTrigger()');}
  }
  function bindContractDraftModal(){
    var ce=document.getElementById('m-contract-edit');
    if(!ce)return;
    var ceFields=ce.querySelectorAll('.mbody input, .mbody textarea');
    if(ceFields[0])ceFields[0].id='contract-title';
    if(ceFields[1])ceFields[1].id='contract-intro';
    if(ceFields[2])ceFields[2].id='contract-disclaimer';
    if(ceFields[3])ceFields[3].id='contract-special';
    if(ceFields[4])ceFields[4].id='contract-place';
    if(ceFields[5])ceFields[5].id='contract-date';
    ensureModalError('m-contract-edit','contract-error');
    var ceSave=ce.querySelector('.mfooter .btn-p');
    if(ceSave){ceSave.id='btn-contract-save';ceSave.setAttribute('onclick','saveContractDocumentDraft()');}
    var cePrint=ce.querySelector('.mfooter .btn-g');
    if(cePrint)cePrint.setAttribute('onclick',"printReport({pages:['rp','ub','al']})");
  }
  function bindDecisionTemplateModal(){
    var ed=document.getElementById('m-ed');
    if(!ed)return;
    ensureModalError('m-ed','ed-error');
    var sections=ed.querySelectorAll('.mbody > div');
    var cards=sections[2]?sections[2].children:[];
    ['option_a','option_b','option_c'].forEach(function(key,idx){
      var card=cards[idx];
      if(!card)return;
      card.dataset.choice=key;
      card.onclick=function(){selectDecisionOption(key);};
    });
    var edSave=ed.querySelector('.mfooter .btn-p');
    if(edSave){edSave.id='btn-ed-save';edSave.setAttribute('onclick','documentDecisionTemplate()');}
  }
  function bindReviewModals(){
    bindEventCaptureModal();
    bindAdvisoryLogModal();
    bindReviewTriggerModal();
    bindContractDraftModal();
    bindDecisionTemplateModal();
  }
function resetEventCaptureModal(){
  setSelectValue('ev-type','Pensionierung / Ruhestand');
  setInputValue('ev-date',new Date().toISOString().slice(0,10));
  setInputValue('ev-details','');
  setSelectValue('ev-action','review');
  var chk=document.getElementById('ev-calendar');
  if(chk)chk.checked=true;
  var err=document.getElementById('ev-error');
  if(err)err.textContent='';
  var btn=document.getElementById('btn-ev-save');
  if(btn){btn.textContent='Protokollieren';btn.disabled=false;}
}
function resetAdvisoryLogModal(){
    setSelectValue('ne-decision','Keine Transaktion');
    setInputValue('ne-title','');
    setInputValue('ne-description','');
    resetAdvisoryLogFinmaFields(); // advisory-log-finma.js
    var err=document.getElementById('ne-error');
    if(err){err.style.display='none';err.textContent='';}
    var btn=document.getElementById('btn-ne-save');
    if(btn){btn.textContent='Speichern';btn.disabled=false;}
  }
  function openAdvisoryLogModal(triggerId,title){
    var hidden=document.getElementById('ne-trigger-id');
    if(hidden)hidden.value=triggerId||'';
    advisoryLogPrefill=null;
    resetAdvisoryLogModal();
    if(!title&&triggerId){
      var trigger=(currentReviewState.triggers||[]).find(function(item){return String(item.id||'')===String(triggerId||'');});
      if(trigger)title=trigger.trigger_name||'Review-Entscheid';
    }
    if(title)setInputValue('ne-title',title);
    var modal=document.getElementById('m-ne');
    if(modal)modal.classList.add('open');
  }
  function resetReviewTriggerModal(){
    setSelectValue('nt-type','Zeitbasiert');
    setInputValue('nt-name','');
    setInputValue('nt-threshold','');
    var err=document.getElementById('nt-error');
    if(err){err.style.display='none';err.textContent='';}
    var btn=document.getElementById('btn-nt-save');
    if(btn){btn.textContent='Aktivieren';btn.disabled=false;}
  }
  function resetContractDocumentModal(){
    var fullName=currentPersona?((currentPersona.first_name||currentPersona.name||'')+' '+(currentPersona.last_name||'')).trim():'';
    setInputValue('contract-title','Persönliche Anlagestrategie – Individuelle Vermögensberatung');
    if(!getInputValue('contract-intro'))setInputValue('contract-intro','Auf Grundlage der gemeinsamen Analyse der persönlichen und finanziellen Situation sowie der Anlageziele wurde folgende individuelle Anlagestrategie vereinbart.');
    if(!getInputValue('contract-disclaimer'))setInputValue('contract-disclaimer','Diese Empfehlung basiert auf den zum Zeitpunkt der Beratung bekannten Informationen und stellt keine Garantie künftiger Wertentwicklungen dar. Die Umsetzung erfolgt eigenverantwortlich durch den Kunden.');
    if(getInputValue('contract-special')==='')setInputValue('contract-special',fullName?'Mandat für '+fullName+'.':'');
    setInputValue('contract-place',getInputValue('contract-place'));
    setInputValue('contract-date',new Date().toISOString().slice(0,10));
    var err=document.getElementById('contract-error');
    if(err){err.style.display='none';err.textContent='';}
    var btn=document.getElementById('btn-contract-save');
    if(btn){btn.textContent='Speichern';btn.disabled=false;}
  }
  function selectDecisionOption(choice){
    currentDecisionChoice=choice||'option_a';
    var ed=document.getElementById('m-ed');
    if(!ed)return;
    ed.querySelectorAll('[data-choice]').forEach(function(card){
      var active=card.dataset.choice===currentDecisionChoice;
      card.style.borderColor=active?'var(--n6)':'var(--b1)';
      card.style.background=active?'var(--n0)':'transparent';
    });
    var err=document.getElementById('ed-error');
    if(err){err.style.display='none';err.textContent='';}
  }
  function resetDecisionTemplateModal(){
    var ed=document.getElementById('m-ed');
    if(ed&&!ed.dataset.triggerId)ed.dataset.triggerId='';
    currentDecisionChoice='option_a';
    selectDecisionOption(currentDecisionChoice);
    var btn=document.getElementById('btn-ed-save');
    if(btn){btn.textContent='Dokumentieren';btn.disabled=false;}
  }
  function renderDecisionTemplateModal(triggerId) {
    var live = liveRebalancingPayload(strategyState.recommendation);
    var trigger = null;
    if (triggerId) {
      trigger = (currentReviewState.triggers || []).find(function(t) {
        return String(t.id || '') === String(triggerId || '');
      }) || null;
    }
    var bucket = null;
    if (live && Array.isArray(live.bucket_drifts)) {
      var breached = live.bucket_drifts.filter(function(b) { return b.breached; });
      if (trigger && trigger.trigger_name) {
        var matched = breached.find(function(b) {
          return b.asset_class && b.asset_class.toLowerCase() === (trigger.trigger_name || '').toLowerCase();
        });
        bucket = matched || breached[0] || null;
      } else {
        bucket = breached[0] || null;
      }
    }
    var driftInfo = document.getElementById('ed-drift-info');
    if (driftInfo) {
      if (bucket) {
        var currentPct = fmtPct(bucket.current_weight_bps, 1);
        var targetPct  = sollPct(bucket.asset_class, bucket.target_weight_bps, live.bucket_drifts);
        var bandMaxPct = fmtPct(bucket.band_max_bps, 1);
        var driftPp    = fmtNumber(Math.abs(bucket.delta_weight_bps) / 100, 1);
        var rebalChf   = bucket.rebalance_amount_rappen ? formatRappen(bucket.rebalance_amount_rappen) : null;
        var tn = trigger ? escapeHtml(trigger.trigger_name || bucket.asset_class) : escapeHtml(bucket.asset_class);
        driftInfo.innerHTML = '<strong>' + tn + '</strong>: Ist ' + currentPct
          + ' vs. Soll ' + targetPct + ' (Band-Max ' + bandMaxPct + '). Drift +'
          + driftPp + ' Prozentpunkte.'
          + (rebalChf ? ' Umschichtungsbedarf: ' + rebalChf + '.' : '');
        driftInfo.style.display = '';
      } else if (trigger) {
        driftInfo.innerHTML = escapeHtml(trigger.trigger_name || 'Markt-Trigger')
          + ' ausgelöst. Keine Live-Kursdaten verfügbar — Strategie-Run erforderlich.';
        driftInfo.style.display = '';
      } else {
        driftInfo.innerHTML = 'Drift-Daten nicht verfügbar. Bitte Strategie neu berechnen.';
        driftInfo.style.display = '';
      }
    }
    var optionsDiv = document.getElementById('ed-options');
    if (optionsDiv) {
      optionsDiv.innerHTML = '';
      ['option_a', 'option_b', 'option_c'].forEach(function(key) {
        var meta = getDecisionChoiceMeta(key, bucket);
        var card = document.createElement('div');
        card.dataset.choice = key;
        card.style.cssText = 'border:1px solid var(--b1);border-radius:var(--r);padding:9px;cursor:pointer';
        card.innerHTML = '<div style="font-size:12px;font-weight:500;margin-bottom:3px">'
          + (key === 'option_a' ? '✓ ' : '') + escapeHtml(meta.title)
          + (key === 'option_a' ? ' (empfohlen)' : '') + '</div>'
          + '<div style="font-size:12px;color:var(--n6);line-height:1.4">'
          + escapeHtml(meta.detail) + '</div>';
        card.onclick = (function(k) { return function() { selectDecisionOption(k); }; })(key);
        optionsDiv.appendChild(card);
      });
    }
    selectDecisionOption(currentDecisionChoice);
  }
  function openDecisionTemplateModal(triggerId){
    var resolvedTriggerId = triggerId || '';
    if (!resolvedTriggerId) {
      var firstMarkt = (currentReviewState.triggers || []).find(function(t) {
        return t.trigger_type === 'Markt' && t.status !== 'Erledigt';
      });
      if (firstMarkt) resolvedTriggerId = String(firstMarkt.id || '');
    }
    var ed = document.getElementById('m-ed');
    if (ed) ed.dataset.triggerId = resolvedTriggerId;
    resetDecisionTemplateModal();
    renderDecisionTemplateModal(resolvedTriggerId);
    if (ed) ed.classList.add('open');
  }  function describeWealthPosition(pos){
  if(!pos)return '';
  var parts=[];
  if(pos.position_type==='Depot'){
    if(pos.depot_bank)parts.push(pos.depot_bank);
    if(pos.depot_account_number)parts.push(pos.depot_account_number);
  } else if(pos.position_type==='Liquidität'){
    if(pos.liquidity_instrument)parts.push(pos.liquidity_instrument);
    if(pos.liquidity_interest_rate_bps!=null)parts.push(bpsToPercentText(pos.liquidity_interest_rate_bps));
    if(pos.liquidity_available_from)parts.push('ab '+pos.liquidity_available_from);
  } else if(pos.position_type==='Immobilien'){
    if(pos.property_usage)parts.push(pos.property_usage);
    if(pos.property_address)parts.push(pos.property_address);
    if(pos.valuation_date)parts.push('bewertet '+pos.valuation_date);
  } else if(pos.position_type==='Vorsorge'){
    if(pos.pension_type)parts.push(pos.pension_type);
    if(pos.pension_institution)parts.push(pos.pension_institution);
    if(pos.pension_retirement_age)parts.push('RA '+pos.pension_retirement_age);
    if(pos.pension_payout_form)parts.push(pos.pension_payout_form);
  } else if(pos.position_type==='Alternative'){
    if(pos.asset_subtype)parts.push(pos.asset_subtype);
    if(pos.asset_liquidity)parts.push(pos.asset_liquidity);
    if(pos.asset_location)parts.push(pos.asset_location);
    } else if(pos.position_type==='Hypothek'){
      if(pos.mortgage_bank)parts.push(pos.mortgage_bank);
      if(pos.mortgage_type)parts.push(pos.mortgage_type);
      if(pos.mortgage_interest_rate_bps!=null)parts.push(bpsToPercentText(pos.mortgage_interest_rate_bps));
      if(pos.mortgage_maturity_date)parts.push('bis '+pos.mortgage_maturity_date);
      var linkedPropertyLabel=getPropertyPositionLabelById(pos.mortgage_linked_property_id);
      if(linkedPropertyLabel)parts.push('Objekt '+linkedPropertyLabel);
    }
  if(pos.notes&&parts.join(' | ').indexOf(pos.notes)<0)parts.push(pos.notes);
  if(!parts.length)parts.push(pos.position_type||'Position');
  return parts.join(' · ');
}
  function wealthSharePercent(part,total){
    var numerator=Math.max(0,Number(part||0));
    var denominator=Math.max(0,Number(total||0));
    if(!denominator)return 0;
    return Math.max(0,Math.min(100,numerator/denominator*100));
  }
  function prependWealthSplitSummary(meta){
    var av=document.getElementById('asset-view');
    if(!av)return;
    var grossChf=Math.max(0,Number(meta&&meta.grossChf||0));
    var advisoryChf=Math.max(0,Number(meta&&meta.advisoryChf||0));
    var otherGrossChf=Math.max(0,Number(meta&&meta.otherGrossChf||0));
    var liabilitiesChf=Math.max(0,Number(meta&&meta.liabilitiesChf||0));
    var netChf=Number(meta&&meta.netChf||0);
    var advisoryPct=wealthSharePercent(advisoryChf,grossChf);
    var otherPct=wealthSharePercent(otherGrossChf,grossChf);
    var netPct=wealthSharePercent(Math.max(0,netChf),grossChf);
    var ccy=ccyOf(meta&&meta.currency);  // G7 N4: Waehrung der Quelle (Positionen bzw. Persona); unbekannt -> "—"
    var buildStatCard=function(label,value,subline,tone){
      var colors=tone==='accent'
        ? {bg:'rgba(22,101,52,0.08)',border:'rgba(22,101,52,0.18)',value:'var(--pos)'}
        : {bg:'var(--bg)',border:'var(--b1)',value:'var(--n8)'};
      var displayValue=typeof value==='string'?value:fmtCHF(value,ccy);
      return '<div style="padding:10px 11px;border-radius:var(--r2);border:1px solid '+colors.border+';background:'+colors.bg+'">'
        + '<div style="font-size:12px;font-weight:700;letter-spacing:0.09em;text-transform:uppercase;color:var(--n4);margin-bottom:5px">'+escapeHtml(label)+'</div>'
        + '<div style="font-family:var(--f-d);font-size:18px;color:'+colors.value+'">'+escapeHtml(displayValue)+'</div>'
        + '<div style="font-size:12px;color:var(--n5);margin-top:3px;line-height:1.45">'+escapeHtml(subline)+'</div>'
        + '</div>';
    };
    var advisoryNote=AresRounding.formatPercent(advisoryPct||0,0,{typography:'screen'})+' des Bruttovermögens · '+String(Number(meta&&meta.advisoryCount||0))+' Position(en)';
    var otherNote=AresRounding.formatPercent(otherPct||0,0,{typography:'screen'})+' ausserhalb Beratung · '+String(Number(meta&&meta.otherCount||0))+' Position(en)';
    var liabilityNote=AresRounding.formatPercent(grossChf?wealthSharePercent(liabilitiesChf,grossChf):0,0,{typography:'screen'})+' Abzug · '+String(Number(meta&&meta.liabilityCount||0))+' Verbindlichkeit(en)';
    var liabilityValue=fmtCHF(liabilitiesChf||0,ccy);if(liabilitiesChf&&liabilityValue!=='—')liabilityValue='−'+liabilityValue; // H11: Vorzeichen nur bei Zahl
    var summaryHtml='<div data-wealth-split="1" style="margin-bottom:14px;padding:12px;border:1px solid var(--b1);border-radius:var(--r2);background:linear-gradient(135deg,#fbfcff 0%,#f4f6fb 100%)">'
      + '<div style="display:grid;grid-template-columns:minmax(0,1.15fr) minmax(0,0.85fr);gap:12px;align-items:stretch">'
        + '<div style="padding:12px 14px;border-radius:var(--r2);background:linear-gradient(135deg,var(--n8) 0%,#273548 100%);color:#fff;display:flex;flex-direction:column;justify-content:space-between">'
          + '<div><div style="font-size:12px;font-weight:700;letter-spacing:0.11em;text-transform:uppercase;color:rgba(255,255,255,0.45);margin-bottom:5px">Reinvermögen Total</div><div style="font-family:var(--f-d);font-size:26px;color:#fff">'+escapeHtml(fmtCHF(netChf,ccy))+'</div></div>'
          + '<div style="font-size:12px;line-height:1.5;color:rgba(255,255,255,0.74);margin-top:10px">Bruttovermögen '+escapeHtml(fmtCHF(grossChf,ccy))+' · Verbindlichkeiten '+escapeHtml(liabilityValue)+' · Nettoquote '+AresRounding.formatPercent(netPct||0,0,{typography:'screen'})+'</div>'
        + '</div>'
        + '<div style="display:grid;grid-template-columns:1fr;gap:8px">'
          + buildStatCard('Beratungsvermögen',advisoryChf,advisoryNote,'accent')
          + buildStatCard('Holistischer Rest',otherGrossChf,otherNote,'default')
          + buildStatCard('Verbindlichkeiten',liabilityValue,liabilityNote,'default')
        + '</div>'
      + '</div>'
      + '<div style="display:grid;grid-template-columns:minmax(0,1fr) minmax(0,0.9fr);gap:12px;margin-top:12px">'
        + '<div style="padding:10px 11px;border-radius:var(--r2);border:1px solid var(--b1);background:#fff">'
          + '<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px"><span style="font-size:12px;font-weight:700;letter-spacing:0.08em;text-transform:uppercase;color:var(--n4)">Split Bruttovermögen</span><span style="font-size:12px;color:var(--n5)">Beratung vs. Rest</span></div>'
          + '<div style="height:12px;border-radius:999px;overflow:hidden;background:var(--bg2);display:flex">'
            + '<div style="width:'+String(advisoryPct)+'%;background:var(--n6)"></div>'
            + '<div style="width:'+String(otherPct)+'%;background:linear-gradient(90deg,#c9a84c 0%,#d6ba67 100%)"></div>'
          + '</div>'
          + '<div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-top:8px">'
            + '<div style="font-size:12px;color:var(--n6)"><span style="display:inline-block;width:8px;height:8px;border-radius:50%;background:#1f6a3b;margin-right:5px"></span>Beratung '+escapeHtml(fmtCHF(advisoryChf,ccy))+'</div>'
            + '<div style="font-size:12px;color:var(--n6)"><span style="display:inline-block;width:8px;height:8px;border-radius:50%;background:#c9a84c;margin-right:5px"></span>Rest '+escapeHtml(fmtCHF(otherGrossChf,ccy))+'</div>'
          + '</div>'
        + '</div>'
        + '<div style="padding:10px 11px;border-radius:var(--r2);border:1px solid var(--b1);background:#fff">'
          + '<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px"><span style="font-size:12px;font-weight:700;letter-spacing:0.08em;text-transform:uppercase;color:var(--n4)">Netto nach Verbindlichkeiten</span><span style="font-size:12px;color:var(--n5)">Holistische Sicht</span></div>'
          + '<div style="height:12px;border-radius:999px;overflow:hidden;background:#f3e8e8;position:relative"><div style="width:'+String(netPct)+'%;height:100%;background:linear-gradient(90deg,var(--n8) 0%,#3c4b62 100%)"></div></div>'
          + '<div style="font-size:12px;color:var(--n6);line-height:1.5;margin-top:8px">Das Beratungsvermögen ist der optimierbare Teil. Gesamtvermögen und Verbindlichkeiten bleiben für Tragfähigkeit, Zielplanung und Konzentrationssicht voll sichtbar.</div>'
        + '</div>'
      + '</div>'
    + '</div>';
    if(meta&&meta.blocked)summaryHtml='<div data-wealth-split="1">'+(meta.notice||'')+'</div>';
    var existing=av.querySelector('[data-wealth-split="1"]');
    if(existing)existing.remove();
    av.insertAdjacentHTML('afterbegin',summaryHtml);
  }
  function renderWealthPositions(positions){
    var items=(Array.isArray(positions)?positions:[]).filter(function(pos){
      return pos&&(!Object.prototype.hasOwnProperty.call(pos,'is_active')||pos.is_active!==0);
    });
    currentWealthPositions=clientScopedItems(items,currentClientId);
    var keepVisibleStrategy=typeof hasVisibleStrategyOutputs==='function'&&hasVisibleStrategyOutputs();
    var advisoryProjection=wealthProjectionInputs('advisory');
    // 2026-08-06: TOTAL/alloc explizit zuruecksetzen (kein Demo-/Fremdmandatsstand; Details: Git-Historie).
    if(advisoryProjection.startRappen>0&&!advisoryProjection.fxOpen&&!keepVisibleStrategy){
      TOTAL=Math.round(advisoryProjection.startRappen/100);
      TOTAL_CCY=positionsCurrency(items.filter(function(pos){return pos.assignment==='Beratungsvermögen';}));
      var _pEq=Math.round(Number(advisoryProjection.bucketWeightsBps.equities||0))/100;
      var _pBo=Math.round(Number(advisoryProjection.bucketWeightsBps.bonds||0))/100;
      var _pRe=Math.round(Number(advisoryProjection.bucketWeightsBps.realEstate||0))/100;
      var _pLi=Math.round(Number(advisoryProjection.bucketWeightsBps.liquidity||0))/100;
      var _pAl=Math.round(Number(advisoryProjection.bucketWeightsBps.alternatives||0))/100;
      alloc=[
        {n:'Aktien (global+CH)',c:assetClassColor('eq'),ist:_pEq,soll:_pEq,chf:Math.round(TOTAL*_pEq/100)},
        {n:'Anleihen / Defensiv',c:assetClassColor('bd'),ist:_pBo,soll:_pBo,chf:Math.round(TOTAL*_pBo/100)},
        {n:'Immobilien (ind.)',c:assetClassColor('re'),ist:_pRe,soll:_pRe,chf:Math.round(TOTAL*_pRe/100)},
        {n:'Liquiditätsreserve',c:assetClassColor('liq'),ist:_pLi,soll:_pLi,chf:Math.round(TOTAL*_pLi/100)},
        {n:'Alternative / Gold',c:assetClassColor('alt'),ist:_pAl,soll:_pAl,chf:Math.round(TOTAL*_pAl/100)},
      ].filter(function(r){return r.ist>0;});
      if(alloc.length===0)alloc=[{n:'Nicht klassifiziert',c:'#9ca3af',ist:100,soll:100,chf:TOTAL}];
      // Soll-Werte aus aktiver Strategie übernehmen (verhindert, dass IST-Reload die SOLL-Werte überschreibt)
      if(strategyState&&strategyState.allocation&&Array.isArray(strategyState.allocation.buckets)){
        var _kMap={'Aktien':'Aktien (global+CH)','Obligationen':'Anleihen / Defensiv','Immobilien':'Immobilien (ind.)','Liquiditaet':'Liquiditätsreserve','Alternative':'Alternative / Gold'};
        var _sBkt={};
        strategyState.allocation.buckets.forEach(function(b){var dn=_kMap[String(b.asset_class||'')];if(dn)_sBkt[dn]=Number(b.target_weight_bps||0)/100;});
        alloc.forEach(function(r){if(_sBkt[r.n]!=null)r.soll=_sBkt[r.n];});
      }
      if(typeof syncAllocationDonutFromStrategyState==='function')syncAllocationDonutFromStrategyState();
      if(typeof buildAT==='function')buildAT();
    } else if(!keepVisibleStrategy){
      TOTAL=0;
      TOTAL_CCY=null;
      alloc=[{n:advisoryProjection.fxOpen?'Umrechnung offen':'Nicht klassifiziert',c:'#9ca3af',ist:100,soll:100,chf:0}];
      if(typeof syncAllocationDonutFromStrategyState==='function')syncAllocationDonutFromStrategyState();
      if(typeof buildAT==='function')buildAT();
    }
    if(!keepVisibleStrategy){
      setTimeout(function(){refreshBaselineChartFromClientDataForced();},0);
    }
    updateMortgageLinkedPropertyOptions();
    var av=document.getElementById('asset-view');
    if(!av)return;
    var advisory=items.filter(function(pos){return pos.assignment==='Beratungsvermögen';});
  var other=items.filter(function(pos){return pos.assignment==='Anderes Vermögen';});
  var liabilities=items.filter(function(pos){return pos.assignment==='Verbindlichkeit';});
  var totalChf=function(list){
    return list.reduce(function(sum,pos){return sum+chfFromRappen(pos.current_value_rappen);},0);
  };
  var renderRows=function(list,tagClass,tagLabel,isLiability){
    if(!list.length)return '<div style="font-size:12px;color:var(--n4);padding:4px 0 8px">Noch keine Positionen erfasst.</div>';
    return list.map(function(pos){
      var amountText=(isLiability?'−':'')+fmtCHF(Math.abs(chfFromRappen(pos.current_value_rappen)),pos.currency);
      return '<div class="wr" data-posid="'+escapeHtml(pos.id||'')+'">'+
        '<div class="wn"><div class="wna">'+escapeHtml(pos.label||'Position')+'</div><div class="wnd">'+escapeHtml(describeWealthPosition(pos))+'</div></div>'+
        '<div class="wa"'+(isLiability?' style="color:var(--neg)"':'')+'>'+amountText+'</div>'+
        '<div class="wt"><span class="tag '+tagClass+'">'+tagLabel+'</span></div>'+
        '<div><button class="btn-ico e" onclick="openWealthPositionEditor(\''+jsAttrArg(pos.id||'')+'\')" title="Bearbeiten">✎</button><button class="btn-ico" onclick="deleteWealthPositionById(\''+jsAttrArg(pos.id||'')+'\')" title="Löschen">✕</button></div></div>';
    }).join('');
  };
  var renderRowsSafe=function(list,tagClass,tagLabel,isLiability){
    if(!list.length)return '<div style="font-size:12px;color:var(--n4);padding:4px 0 8px">Noch keine Positionen erfasst.</div>';
    return list.map(function(pos){
      var amountText=(isLiability?'−':'')+fmtCHF(Math.abs(chfFromRappen(pos.current_value_rappen)),pos.currency);
      return '<div class="wr" data-posid="'+escapeHtml(pos.id||'')+'">'+
        '<div class="wn"><div class="wna">'+escapeHtml(pos.label||'Position')+'</div><div class="wnd">'+escapeHtml(describeWealthPosition(pos))+'</div></div>'+
        '<div class="wa"'+(isLiability?' style="color:var(--neg)"':'')+'>'+amountText+'</div>'+
        '<div class="wt"><span class="tag '+tagClass+'">'+tagLabel+'</span></div>'+
        '<div><button class="btn-ico e" type="button" title="Bearbeiten">✎</button><button class="btn-ico d" type="button" title="Löschen">✕</button></div></div>';
    }).join('');
  };
  // G7 N4 + K2: Summen nur in einer Waehrung, sonst umgerechnete Serversumme (mixFx).
  var wealthCcy=positionsCurrency(items);
  var advisoryTotal=totalChf(advisory);
  var otherTotal=totalChf(other)-totalChf(liabilities);
  var netWorth=advisoryTotal+otherTotal;
  var grossWealth=advisoryTotal+totalChf(other);
  var liabilitiesTotal=totalChf(liabilities);
  var mixFx=!wealthCcy&&items.length&&typeof wealthMixedTotals==='function'?wealthMixedTotals(items):null;
  if(mixFx&&mixFx.currency){wealthCcy=mixFx.currency;advisoryTotal=mixFx.advisory;otherTotal=mixFx.other-mixFx.liabilities;netWorth=mixFx.net;grossWealth=mixFx.gross;liabilitiesTotal=mixFx.liabilities;}
  var fmtT=function(v,list){return mixFx&&mixFx.blocked?aresBlockedTotal(mixFx,list):fmtCHF(v,wealthCcy);}; // N-917-03
  av.innerHTML=
    '<div style="margin-bottom:10px">'+
      '<div style="font-size:12px;font-weight:600;letter-spacing:0.07em;text-transform:uppercase;color:var(--n6);margin-bottom:5px;padding-bottom:3px;border-bottom:1px solid var(--b1)">Beratungsvermögen</div>'+
      renderRowsSafe(advisory,'tb','Beratung',false)+
      '<div style="display:flex;justify-content:space-between;padding:6px 0 0;border-top:1px solid var(--b1);margin-top:2px"><span style="font-size:12px;font-weight:600">Total Beratungsvermögen</span><span style="font-family:var(--f-d);font-size:15px;color:var(--pos)">'+fmtT(advisoryTotal,advisory)+'</span></div>'+
    '</div>'+
    '<div>'+
      '<div style="font-size:12px;font-weight:600;letter-spacing:0.07em;text-transform:uppercase;color:var(--n4);margin-bottom:5px;padding-bottom:3px;border-bottom:1px solid var(--b1)">Anderes Vermögen (holistischer Überblick)</div>'+
      renderRowsSafe(other,'tn','Andere',false)+
      renderRowsSafe(liabilities,'tr2','Verbindl.',true)+
      '<div style="display:flex;justify-content:space-between;padding:6px 0 0;border-top:1px solid var(--b1);margin-top:2px"><span style="font-size:12px;font-weight:600">Total Anderes (netto)</span><span style="font-family:var(--f-d);font-size:15px;color:var(--n8)">'+fmtT(otherTotal,other.concat(liabilities))+'</span></div>'+
    '</div>'+
    '<div style="display:flex;justify-content:space-between;padding:9px 0 0;border-top:2px solid var(--n8);margin-top:7px">'+
      '<span style="font-size:12px;font-weight:600;text-transform:uppercase;letter-spacing:0.04em">Reinvermögen Total</span>'+
      '<span style="font-family:var(--f-d);font-size:20px;color:var(--n8)">'+fmtT(netWorth,items)+'</span></div>';
  prependWealthSplitSummary({
    netChf:netWorth,
    grossChf:grossWealth,
    advisoryChf:advisoryTotal,
    otherGrossChf:mixFx&&mixFx.currency?mixFx.other:totalChf(other),
    liabilitiesChf:liabilitiesTotal,
    blocked:!!(mixFx&&mixFx.blocked),notice:typeof wealthMixedNotice==='function'?wealthMixedNotice(mixFx):'',
    advisoryCount:advisory.length,
    otherCount:other.length,
    liabilityCount:liabilities.length,
    currency:wealthCcy
  });
  // Sprint Bug-#1 (2026-06-08): Edit/Delete per Event-Listener (kein Inline-JS).
  Array.prototype.forEach.call(av.querySelectorAll('.wr[data-posid] .btn-ico'),function(btn){
    var row=btn.closest('.wr[data-posid]');
    if(!row)return;
    var posid=row.getAttribute('data-posid')||'';
    if(btn.classList.contains('e')){
      btn.onclick=function(ev){
        if(ev)ev.preventDefault();
        openWealthPositionEditor(posid);
      };
    }else if(btn.classList.contains('d')){
      btn.onclick=function(ev){
        if(ev)ev.preventDefault();
        deleteWealthPositionById(posid);
      };
    }
  });
}
var allocationPreferencesCache={};
var allocationPreferenceStoragePrefix='ares.allocprefs.';
var allocationBandBaseline={};
var allocationBandStoredOverrides={};
function getAllocationPreferenceKey(){
  var mid=getActiveMandateId();
  if(mid)return 'mandate:'+mid;
  var cid=getActiveClientId();
  if(cid)return (isDemoClientId(cid)?'demo:':'client:')+cid;
  if(currentPersona&&currentPersona.id)return 'persona:'+currentPersona.id;
  return 'default';
}
function buildDefaultAllocationPreferences(){
  var prefs={
    policy:{esg:'none',universe:'funds_only',homeBias:'ch_focus',hedging:'none'},
    tilts:{fossil:'neutral',defense:'neutral',tobacco:'neutral',alcohol:'neutral',gaming:'neutral',nuclear:'neutral'},
    tiltReasons:{},
    product:{noDerivatives:false,noLeverage:false,noStructured:false,listedOnly:false,fundsOnly:true},
    limits:{singlePosition:'',singleIssuer:'',minReserve:'',maxIlliquid:''},
    geo:{chFocus:false,noEm:false,hedgingRequired:false,chfOnly:false,noUsd:false},
    bands:{},
    simulation:{stressMultiplier:'1.0',rebalanceMode:'bands',monteCarloRuns:'750'},
    assetClasses:{
      equitiesGeo:'Schweiz Fokus',
      equitiesLargeCap:true,
      equitiesSmid:false,
      bondsDuration:'Langfristig',
      bondsInvestmentGrade:true,
      bondsHighYield:false,
      bondsEmerging:false,
      realestateMarket:'Schweiz',
      realestateFunds:true,
      realestateDirect:false,
      altsGold:true,
      altsLiquidAlts:false,
      altsHedge:false,
      altsPe:false,
      altsCrypto:false,
      liquidityInstrument:'Geldmarktfonds',
      liquidityReserveTarget:'',
    },
  };
  if(currentPersona&&currentPersona.preferences){
    var personaPrefs=currentPersona.preferences;
    if(String(personaPrefs.esg||'').toLowerCase().includes('neutral'))prefs.policy.esg='none';
    if(String(personaPrefs.homeBias||'').toLowerCase().includes('ch'))prefs.policy.homeBias='ch_focus';
  }
  return prefs;
}
function loadAllocationPreferences(){
  var key=getAllocationPreferenceKey();
  if(allocationPreferencesCache[key])return allocationPreferencesCache[key];
  var prefs=buildDefaultAllocationPreferences();
  try{
    var raw=localStorage.getItem(allocationPreferenceStoragePrefix+key);
    if(raw){
      var stored=JSON.parse(raw);
      if(stored&&typeof stored==='object')prefs=mergeAllocationPreferences(prefs,stored);
    }
  }catch(e){}
  allocationPreferencesCache[key]=prefs;
  return prefs;
}
function hydrateAllocationPreferencesFromServer(result){
  // Sprint 14 Phase 4 F1: Praeferenzen aus persistierter Allocation hydratisieren
  // (vorher nur localStorage). So sind die Tilts nach Geraete-/Browser-Wechsel
  // konsistent mit der gespeicherten SAA, statt UI-Defaults zu zeigen.
  var serverPrefsRaw=result&&result.target_allocation&&result.target_allocation.preferences_json;
  if(!serverPrefsRaw)return false;
  var serverPrefs=(typeof serverPrefsRaw==='string')?JSON.parse(serverPrefsRaw):serverPrefsRaw;
  if(!serverPrefs||typeof serverPrefs!=='object')return false;
  var key=getAllocationPreferenceKey();
  var localPrefs=(function(){
    try{
      var raw=localStorage.getItem(allocationPreferenceStoragePrefix+key);
      return raw?JSON.parse(raw):null;
    }catch(e){return null;}
  })();
  // Wenn lokaler State leer ist oder dirty=false, dann Server-Prefs uebernehmen.
  // Bei "dirty" UI-Edits NICHT ueberschreiben.
  var shouldHydrate=!localPrefs||!strategyState.dirty;
  if(!shouldHydrate)return false;
  // mergeAllocationPreferences klont -- der Snapshot im result bleibt unveraendert.
  // mergeAllocationPreferences verwirft Alt-Horizontwerte (SIM-HORIZON-FROM-RISK-PROFILE-001).
  var hydrated=mergeAllocationPreferences(buildDefaultAllocationPreferences(),serverPrefs);
  allocationPreferencesCache[key]=hydrated;
  try{localStorage.setItem(allocationPreferenceStoragePrefix+key,JSON.stringify(hydrated));}catch(e){}
  if(typeof applyAllocationPreferencesToUI==='function'){
    applyAllocationPreferencesToUI(hydrated);
  }
  return true;
}
function cloneJSON(value){
  try{return JSON.parse(JSON.stringify(value||{}));}catch(e){return value||{};}
}
function mergeAllocationPreferences(base,override){
  var merged=cloneJSON(base);
  var incoming=override&&typeof override==='object'?override:{};
  ['policy','tilts','tiltReasons','product','limits','geo','bands','simulation','assetClasses'].forEach(function(section){
    if(incoming[section]&&typeof incoming[section]==='object'){
      merged[section]=Object.assign({},merged[section]||{},incoming[section]);
    }else if(merged[section]==null){
      merged[section]={};
    }
  });
  // BAND-DEVIATION-REASON-REQUIRED-001: Begruendung der Bandbreiten-Abweichung
  // ist ein Top-Level-Text, kein Abschnitt -- explizit uebernehmen.
  if(typeof incoming.bandDeviationReason==='string'){
    merged.bandDeviationReason=incoming.bandDeviationReason;
  }
  if(typeof incoming.cmaCurrencyMismatchReason==='string'){
    merged.cmaCurrencyMismatchReason=incoming.cmaCurrencyMismatchReason;
  }
  return stripLegacySimulationHorizon(merged);
}
function formatBandPercent(bps){
  var pct=Number(bps||0)/100;
  return (Math.abs(pct-Math.round(pct))<0.05?String(Math.round(pct)):pct.toFixed(1))+'%';
}
function parseBandPercentInput(value){
  if(typeof value==='number'&&isFinite(value))return Math.round(Math.abs(value)>100?value:value*100);
  var raw=normalizeNumberInputCH(String(value||'').replace('%','')).replace(',','.').trim();
  if(!raw)return null;
  var numeric=Number(raw);
  if(!isFinite(numeric))return null;
  return Math.round(Math.abs(numeric)>100?numeric:numeric*100);
}
function normalizeBandOverrideEntry(entry){
  if(!entry||typeof entry!=='object')return null;
  var minimum=parseBandPercentInput(entry.min_bps);
  var target=parseBandPercentInput(entry.target_bps);
  var maximum=parseBandPercentInput(entry.max_bps);
  if(minimum==null&&target==null&&maximum==null)return null;
  return {
    min_bps:minimum==null?null:minimum,
    target_bps:target==null?null:target,
    max_bps:maximum==null?null:maximum,
  };
}
function normalizeBandKey(value){
  var raw=String(value||'').toLowerCase();
  var map={
    aktien:'equities',
    equities:'equities',
    obligationen:'bonds',
    bonds:'bonds',
    immobilien:'real_estate',
    real_estate:'real_estate',
    alternative:'alternatives',
    alternatives:'alternatives',
    liquiditaet:'liquidity',
    liquidity:'liquidity',
  };
  return map[raw]||raw;
}
function collectBandOverridesFromModal(){
  var inputs=document.querySelectorAll('#qt-modal .qtinp[data-bucket][data-field]');
  if(!inputs.length)return null;
  // BAND-OVERRIDE-ROUNDTRIP-001 (Assetallocation-Audit 2026-10-14): frueher
  // galt das ENGINE-ERGEBNIS als "unveraendert"-Basis. Die Engine spiegelt
  // einen angewendeten Override aber zurueck -- beim naechsten Oeffnen war er
  // die Basis, wurde nicht mehr gesendet und ging still verloren. Ausserdem
  // wurde jede Anzeige-Rundung (10.33 % -> "10.3%") als Aenderung gelesen und
  // als harter Min/Ziel/Max-Override gesendet, und ein reines Max-Edit schickte
  // das volle Triplet aus dem Ergebnis (-> 422). Jetzt: gespeicherte Overrides
  // bleiben unberuehrt, gesendet wird nur, was im Editor tatsaechlich
  // geaendert wurde (Vergleich gegen den gerenderten Text, nicht gegen bps).
  var overrides={};
  Object.keys(allocationBandStoredOverrides||{}).forEach(function(bucket){
    overrides[bucket]=Object.assign({},allocationBandStoredOverrides[bucket]);
  });
  inputs.forEach(function(input){
    var bucket=normalizeBandKey(input.getAttribute('data-bucket'));
    var field=String(input.getAttribute('data-field')||'');
    if(!bucket||!field)return;
    var initial=input.getAttribute('data-initial');
    var raw=String(input.value==null?'':input.value);
    if(initial!=null&&raw.trim()===String(initial).trim())return;
    if(!overrides[bucket])overrides[bucket]={};
    if(!raw.trim()){
      delete overrides[bucket][field];
      return;
    }
    var parsed=parseBandPercentUserInput(raw);
    if(parsed==null){
      // Ungueltig (kein Prozentwert 0-100): nie still als bps uebernehmen.
      if(input.style)input.style.borderColor='var(--err, #c0392b)';
      return;
    }
    if(input.style)input.style.borderColor='';
    overrides[bucket][field]=parsed;
  });
  Object.keys(overrides).forEach(function(bucket){
    if(!Object.keys(overrides[bucket]).length)delete overrides[bucket];
  });
  return overrides;
}
function parseBandPercentUserInput(value){
  // Eingabe im Editor ist IMMER Prozent (das Feld zeigt "70%"); 0..100.
  var raw=normalizeNumberInputCH(String(value==null?'':value).replace('%','')).replace(',','.').trim();
  if(!raw)return null;
  var numeric=Number(raw);
  if(!isFinite(numeric)||numeric<0||numeric>100)return null;
  return Math.round(numeric*100);
}
function normalizeStoredBandOverride(entry){
  // Gespeicherte Overrides (prefs.bands, preferences_json) sind bps-Zahlen.
  // Der Prozent-Parser las Zahlen <= 100 als Prozent: 100 bps (1 %) wurden
  // zu 10'000 bps (100 %). Teil-Overrides bleiben Teil-Overrides.
  if(!entry||typeof entry!=='object')return null;
  var out={};
  ['min_bps','target_bps','max_bps'].forEach(function(field){
    var value=entry[field];
    if(value==null||value==='')return;
    var bps=(typeof value==='number')?Math.round(value):parseBandPercentInput(value);
    if(bps!=null&&isFinite(bps))out[field]=bps;
  });
  return Object.keys(out).length?out:null;
}
function hasCanonicalBandBaseline(){
  return ['equities','bonds','real_estate','alternatives','liquidity'].every(function(key){
    return !!allocationBandBaseline[key];
  });
}
function countBandOverrides(bands){
  return Object.keys(bands||{}).filter(function(key){
    return !!normalizeStoredBandOverride(bands[key]);
  }).length;
}
function updateBandOverrideStatus(bands){
  var status=document.getElementById('aa-band-status');
  if(!status)return;
  var activeBands=bands;
  if(activeBands==null){
    var prefs=loadAllocationPreferences();
    activeBands=prefs&&prefs.bands?prefs.bands:{};
  }
  var count=countBandOverrides(activeBands);
  if(!count){
    status.textContent='House-Matrix-Basis aktiv. Individuelle Overrides werden nur gesendet, wenn sie von der aktuellen Engine-Basis abweichen.';
    status.style.color='var(--n4)';
    return;
  }
  status.textContent='Individuelle Bandbreiten aktiv für '+count+' Asset-Klasse(n). Diese Overrides werden in die nächste Engine-Berechnung übernommen.';
  status.style.color='var(--n6)';
}
function ensureAllocationRuntimePanels(){
  ensureAssetAllocationQuickActions();
  var page=document.getElementById('page-al');
  if(!page)return;
  if(!document.getElementById('aa-engine-grid')){
    // STRATEGY-BLOCKS-PANEL-001: Anker ist die Simulations-Karte (wandert wie
    // dieses Panel ins Parameter-Modal), nicht mehr die Praeferenz-Karte.
    var host=document.getElementById('aa-simulation-card');
    if(host&&host.parentNode){
      var wrap=document.createElement('div');
      wrap.id='aa-runtime-wrap';
      wrap.className='g2';
      wrap.style.margin='0 24px 16px';
      wrap.innerHTML=''
        + '<div class="card">'
        + '<div class="chd"><span class="cht">Engine & Markt-Setup</span><span style="font-size:12px;color:var(--n4)">Risikobudget, Hausmatrix, Liquidität und Marktdaten</span></div>'
        + '<div class="cbody">'
        + '<div id="aa-engine-grid" style="display:grid;grid-template-columns:repeat(4,1fr);gap:8px;margin-bottom:10px"></div>'
        + '<div style="padding-top:8px;border-top:1px solid var(--b1)"><div style="font-size:12px;text-transform:uppercase;letter-spacing:0.07em;color:var(--n4);margin-bottom:6px">Herleitung</div><div id="aa-engine-rationale" style="display:flex;flex-direction:column;gap:6px"></div></div>'
        + '<div style="padding-top:8px;border-top:1px solid var(--b1);margin-top:10px"><div style="font-size:12px;text-transform:uppercase;letter-spacing:0.07em;color:var(--n4);margin-bottom:6px">Marktdaten & Kapitalmarktannahmen</div><div id="aa-market-runtime" style="display:flex;flex-direction:column;gap:6px"></div></div>'
        + '<div style="padding-top:8px;border-top:1px solid var(--b1);margin-top:10px"><div style="font-size:12px;text-transform:uppercase;letter-spacing:0.07em;color:var(--n4);margin-bottom:6px">Live-Drift & Rebalancing</div><div id="aa-live-summary" style="display:flex;flex-direction:column;gap:6px"></div><div id="aa-live-assets" style="display:flex;flex-direction:column;gap:5px;margin-top:8px"></div><div id="aa-live-positions" style="display:flex;flex-direction:column;gap:5px;margin-top:8px"></div></div>'
        + '<div style="padding-top:8px;border-top:1px solid var(--b1);margin-top:10px"><div style="font-size:12px;text-transform:uppercase;letter-spacing:0.07em;color:var(--n4);margin-bottom:6px">Simulation & Rebalancing</div><div id="aa-sim-events" style="display:flex;flex-direction:column;gap:6px"></div></div>'
        + '<div style="padding-top:8px;border-top:1px solid var(--b1);margin-top:10px"><div style="font-size:12px;text-transform:uppercase;letter-spacing:0.07em;color:var(--n4);margin-bottom:6px">Monte Carlo (Umsetzungsprojektion)</div><div id="aa-mc-summary" style="display:flex;flex-direction:column;gap:6px"></div><div style="font-size:12px;text-transform:uppercase;letter-spacing:0.07em;color:var(--n4);margin:10px 0 6px">Erfolgswahrscheinlichkeit je Ziel (Umsetzungsprojektion)</div><div id="aa-mc-goals" style="display:flex;flex-direction:column;gap:6px"></div></div>'
        + '</div></div>'
        + '<div class="card">'
        + '<div class="chd"><span class="cht">Bausteine & Risikogewichte</span><span style="font-size:12px;color:var(--n4)">Subanlageklassen, Zielquote und risikobehafteter Anteil</span></div>'
        + '<div class="cbody">'
        + '<div style="font-size:12px;text-transform:uppercase;letter-spacing:0.07em;color:var(--n4);margin-bottom:6px">Asset-Class-Annahmen</div><div id="aa-assumption-table" style="display:flex;flex-direction:column;gap:5px"></div>'
        + '<div style="padding-top:8px;border-top:1px solid var(--b1);margin-top:10px"><div style="font-size:12px;text-transform:uppercase;letter-spacing:0.07em;color:var(--n4);margin-bottom:6px">Aktive Subanlageklassen</div><div id="aa-suballoc-table" style="display:flex;flex-direction:column;gap:5px"></div></div>'
        + '<div style="padding-top:8px;border-top:1px solid var(--b1);margin-top:10px"><div style="font-size:12px;text-transform:uppercase;letter-spacing:0.07em;color:var(--n4);margin-bottom:6px">Hinterlegte Risiko-Gewichte</div><div id="aa-block-reference" style="display:flex;flex-direction:column;gap:5px;max-height:240px;overflow:auto;padding-right:4px"></div></div>'
        + '</div></div>';
      host.insertAdjacentElement('afterend',wrap);
      ensureAllocationControlModalsMounted();
    }
  }
  var modal=document.getElementById('m-eq');
  if(modal){
    var footer=modal.querySelector('.mfooter');
    if(footer&&!footer.getAttribute('data-bandwired')){
      footer.setAttribute('data-bandwired','1');
      var primary=footer.querySelector('.btn-p');
      var secondary=footer.querySelector('.btn');
      if(primary)primary.setAttribute('onclick','applyAllocationBandOverrides()');
      if(secondary&&String(secondary.textContent||'').toLowerCase().indexOf('schliessen')>=0){
        var reset=document.createElement('button');
        reset.className='btn';
        reset.textContent='Zurücksetzen';
        reset.setAttribute('onclick','resetAllocationBandOverrides()');
        footer.insertBefore(reset,secondary);
      }
    }
    var body=modal.querySelector('.mbody');
    if(body&&!document.getElementById('aa-band-status')){
      var statusBox=document.createElement('div');
      statusBox.id='aa-band-status';
      statusBox.style.fontSize='10px';
      statusBox.style.color='var(--n4)';
      statusBox.style.marginTop='10px';
      statusBox.textContent='House-Matrix-Basis aktiv. Individuelle Overrides werden nur gesendet, wenn sie von der aktuellen Engine-Basis abweichen.';
      body.appendChild(statusBox);
    }
  }
}
// LEGACY-Stubs der ensureAssetAllocationQuickActions / ensureAllocationControlModalsMounted /
// openAllocationPreferencesModal entfernt (Sprint 14 Phase 4 F8) — neuere Definitionen
// weiter unten (~Z.11297-11341) sind massgeblich.
function mountAllocationCardIntoSlot(cardId, slotId){
  var card=document.getElementById(cardId);
  var slot=document.getElementById(slotId);
  if(!card||!slot)return;
  if(!card.dataset.modalHomeId&&card.parentNode){
    var placeholder=document.createElement('div');
    placeholder.id=cardId+'-home';
    placeholder.style.display='none';
    card.parentNode.insertBefore(placeholder,card);
    card.dataset.modalHomeId=placeholder.id;
  }
  if(card.parentNode!==slot)slot.appendChild(card);
  card.style.display='';
  card.style.margin='0';
}
function openAllocationParametersModal(){
  ensureAllocationRuntimePanels();
  ensureAllocationControlModalsMounted();
  om('m-aa-params');
}

// Sprint 11 (2026-05-18): Mandate-Settings-Modal — laedt aktuelle Werte
// aus GET /mandates/{id}, speichert via PUT /mandates/{id}.
async function openMandateSettingsModal(){
  var mid = typeof getActiveMandateId==='function' ? getActiveMandateId() : null;
  if(!mid){
    if(window.showAppError) showAppError('Bitte zuerst ein Mandat öffnen.');
    else uiAlert({level:'error',message:'Bitte zuerst ein Mandat öffnen.'});
    return;
  }
  // Felder leeren
  ['ms-birth-year','ms-sex','ms-use-mortality','ms-retirement-year','ms-life-expectancy-year','ms-tax-jurisdiction','ms-tax-estimate-cashflow','ms-jurisdiction'].forEach(function(id){
    var el = document.getElementById(id);
    if(!el) return;
    if(el.type==='checkbox') el.checked = false;
    else el.value = '';
  });
  document.querySelectorAll('#ms-report-sections .ms-section-cb').forEach(function(cb){ cb.checked = false; });
  var status = document.getElementById('ms-status');
  if(status){ status.textContent = 'Lädt …'; status.style.color='var(--n5)'; }
  om('m-mandate-settings');
  try {
    var m = await API.get('/mandates/'+encodeURIComponent(mid));
    if(m){
      if(m.client_birth_year) document.getElementById('ms-birth-year').value = m.client_birth_year;
      if(m.client_sex) document.getElementById('ms-sex').value = m.client_sex;
      if(m.use_mortality_simulation) document.getElementById('ms-use-mortality').checked = true;
      if(m.retirement_year) document.getElementById('ms-retirement-year').value = m.retirement_year;
      if(m.life_expectancy_year) document.getElementById('ms-life-expectancy-year').value = m.life_expectancy_year;
      // Sprint U-P3: Steuersitz
      var taxJ = document.getElementById('ms-tax-jurisdiction');
      if(taxJ && m.tax_jurisdiction != null) taxJ.value = m.tax_jurisdiction;
      // Roadmap #39 (2026-08-07): geschaetzte Vermoegenssteuer in Cashflow-Projektion
      if(m.tax_estimate_in_cashflow_enabled) document.getElementById('ms-tax-estimate-cashflow').checked = true;
      // 2026-07-29 (Laender-Skalierung): Jurisdiktion (NULL = "CH")
      var jur = document.getElementById('ms-jurisdiction');
      if(jur && m.jurisdiction != null) jur.value = m.jurisdiction;
      // 2026-07-29 (HUD-Konfiguration): ausgeblendete Report-Sektionen
      if(m.hidden_report_sections){
        try {
          var hidden = JSON.parse(m.hidden_report_sections) || [];
          document.querySelectorAll('#ms-report-sections .ms-section-cb').forEach(function(cb){
            cb.checked = hidden.indexOf(cb.value) === -1;
          });
        } catch(parseErr){ /* malformed JSON -> alles sichtbar lassen (Default) */ }
      } else {
        document.querySelectorAll('#ms-report-sections .ms-section-cb').forEach(function(cb){ cb.checked = true; });
      }
      if(status){ status.textContent = 'Geladen.'; status.style.color='var(--n5)'; }
    }
  } catch(e) {
    if(status){
      status.textContent = 'Konnte Mandat-Daten nicht laden: ' + (e && (e.detail||e.message) || '?');
      status.style.color = 'var(--neg)';
    }
  }
}
async function saveMandateSettings(){
  var mid = typeof getActiveMandateId==='function' ? getActiveMandateId() : null;
  if(!mid) return;
  var status = document.getElementById('ms-status');
  function parseIntOrNull(elId){
    var el = document.getElementById(elId);
    if(!el || !el.value) return null;
    var n = parseInt(el.value, 10);
    return (isFinite(n) && n > 0) ? n : null;
  }
  var taxJEl = document.getElementById('ms-tax-jurisdiction');
  var jurEl = document.getElementById('ms-jurisdiction');
  var hiddenSections = [];
  document.querySelectorAll('#ms-report-sections .ms-section-cb').forEach(function(cb){
    if(!cb.checked) hiddenSections.push(cb.value);
  });
  var payload = {
    client_birth_year: parseIntOrNull('ms-birth-year'),
    client_sex: (document.getElementById('ms-sex').value || null),
    use_mortality_simulation: !!document.getElementById('ms-use-mortality').checked,
    retirement_year: parseIntOrNull('ms-retirement-year'),
    life_expectancy_year: parseIntOrNull('ms-life-expectancy-year'),
    // Sprint U-P3: Steuersitz fuer tax-aware Allokation
    tax_jurisdiction: (taxJEl && taxJEl.value) || null,
    // Roadmap #39 (2026-08-07): geschaetzte Vermoegenssteuer in Cashflow-Projektion
    tax_estimate_in_cashflow_enabled: !!document.getElementById('ms-tax-estimate-cashflow').checked,
    // 2026-07-29 (Laender-Skalierung): Jurisdiktion (leer = "CH")
    jurisdiction: (jurEl && jurEl.value) || null,
    // 2026-07-29 (HUD-Konfiguration): NULL statt "[]" wenn nichts ausgeblendet
    // ist -- konsistent mit Backend-Default ("alles sichtbar" = NULL).
    hidden_report_sections: hiddenSections.length ? JSON.stringify(hiddenSections) : null,
  };
  if(payload.client_sex && payload.client_sex !== 'M' && payload.client_sex !== 'F'){
    payload.client_sex = null;
  }
  if(status){ status.textContent = 'Speichert...'; status.style.color='var(--n5)'; }
  try {
    await API.put('/mandates/'+encodeURIComponent(mid), payload);
    if(status){ status.textContent = 'Gespeichert.'; status.style.color='var(--pos)'; }
    try { if(window.showAppSuccess) showAppSuccess('Mandat-Einstellungen aktualisiert', {title:'Mandat'}); } catch(noticeErr){}
    setTimeout(function(){ cm('m-mandate-settings'); }, 600);
    // Dirty-Marker damit Berater Strategie neu berechnet falls Mortalitaet umgeschaltet
    if(typeof markStrategyDirty === 'function') markStrategyDirty('Mandat-Einstellungen geändert: Strategie neu berechnen.', false);
  } catch(e) {
    if(status){
      status.textContent = 'Speichern fehlgeschlagen: ' + (e && (e.detail||e.message) || '?');
      status.style.color = 'var(--neg)';
    }
    try { if(window.showAppError) showAppError(status ? status.textContent : 'Speichern fehlgeschlagen'); } catch(noticeErr){}
  }
}
function buildAllocationRestrictionItems(prefs){
  if(!prefs)return [];
  var esgLabels={
    none:'Keine ESG-Präferenz',
    esg_integration:'ESG-Integration (SFDR 8/9)',
    best_in_class:'Best-in-Class (SFDR 8/9 + Rating AAA/AA / Score ≥ 71.4)',
    negative_screening:'Negativ-Screening',
    impact:'Impact Investing (nur SFDR 9)',
    net_zero:'Net Zero (SFDR 8/9 + EU-Klima-Benchmark PAB/CTB Pflicht)'
  };
  var tiltActionLabels={exclude:'Ausschliessen',underweight:'Untergewichten',allow:'Bewusst zulassen',overweight:'Übergewichten'};
  var tiltNames=AA_THEME_NAMES;
  var restrictions=[];
  if(prefs.policy&&prefs.policy.esg&&prefs.policy.esg!=='none')restrictions.push('✓ '+(esgLabels[prefs.policy.esg]||'ESG-Integration'));
  if(prefs.product&&prefs.product.noDerivatives)restrictions.push('✓ Keine Derivate');
  if(prefs.product&&prefs.product.noLeverage)restrictions.push('✓ Keine Hebelprodukte');
  if(prefs.product&&prefs.product.noStructured)restrictions.push('✓ Keine Strukturierten');
  if(prefs.product&&prefs.product.listedOnly)restrictions.push('✓ Nur kotierte Titel');
  if(prefs.product&&prefs.product.fundsOnly)restrictions.push('✓ Nur Fonds/ETFs');
  if(prefs.geo&&prefs.geo.chFocus)restrictions.push('✓ CH-Fokus');
  if(prefs.geo&&prefs.geo.noEm)restrictions.push('✓ Kein EM-Exposure');
  if(prefs.geo&&prefs.geo.hedgingRequired)restrictions.push('✓ FX-Absicherung obligatorisch');
  if(prefs.geo&&prefs.geo.chfOnly)restrictions.push('✓ Nur CHF-Instrumente');
  if(prefs.geo&&prefs.geo.noUsd)restrictions.push('✓ Kein USD');
  Object.keys(prefs.tilts||{}).forEach(function(key){
    var mode=prefs.tilts[key];
    if(mode&&mode!=='neutral'&&tiltNames[key])restrictions.push(tiltActionLabels[mode]+' '+tiltNames[key]);
  });
  if(countBandOverrides(prefs.bands||{}))restrictions.push('Individuelle Bandbreiten aktiv');
  return restrictions;
}
function updateAllocationPreferencesEntryButton(){
  var prefs=loadAllocationPreferences();
  var restrictions=buildAllocationRestrictionItems(prefs);
  var prefBtn=document.getElementById('btn-aa-pref-open');
  if(prefBtn){
    // STRATEGY-BLOCKS-PANEL-001: der Header-Button oeffnet denselben
    // Strategiebausteine-Balken (kein zweiter Dialog, keine zweite Wahrheit).
    prefBtn.textContent='Strategiebausteine';
    prefBtn.title=restrictions.length
      ? ('Strategiebausteine öffnen. '+String(restrictions.length)+' Restriktion(en) oder Tilts sind aktiv.')
      : 'Strategiebausteine öffnen';
  }
  renderStrategyBlocksSummary(prefs);
}
// STRATEGY-BLOCKS-PANEL-001 (UX-Audit Befund 9): alle Strategie-Eingaben
// (Tilts, Praeferenzen, Restriktionen, Reserve) in EINEM einklappbaren Balken
// direkt ueber der Asset Allocation. Eingeklappt: ruhige Chips der aktiven
// Bausteine; aufgeklappt: Detail-Auswahl je Thema mit genau einer Steuerung.
var STRATEGY_BLOCK_CHIP_LIMIT=9;var AA_THEME_NAMES={fossil:'Fossile Energie',defense:'Verteidigung',tobacco:'Tabak',alcohol:'Alkohol',gaming:'Glücksspiel',nuclear:'Kernenergie'};
function sbbParseAmount(value){
  // AA-UX-FORMAT-001: Eingaben mit ' oder ' (U+2019) als Tausendertrennung.
  var n=Number(normalizeNumberInputCH(value).replace(/[^0-9.]/g,''));
  return isFinite(n)&&n>0?n:0;
}
function sbbFormatPctInput(value){
  // Prozent-Eingaben (z.B. "15") ueber den zentralen Helfer fmtPct (bps).
  var n=Number(normalizeNumberInputCH(value).replace(',','.'));
  if(!isFinite(n))return String(value||'').trim()+'\u00a0%';
  return fmtPct(Math.round(n*100),Math.round(n)===n?0:1);
}
function findStrategyBlockConflicts(prefs){
  // Das Backend lehnt diese Kombinationen ab (portfolio_engine_house_matrix:
  // "Anlagepraeferenzen widerspruechlich"). Der Balken zeigt sie VOR der
  // Berechnung an, statt Werte stillschweigend umzustellen.
  var conflicts=[];
  var geo=(prefs&&prefs.geo)||{};
  var ac=(prefs&&prefs.assetClasses)||{};
  if(geo.noEm){
    var eqGeo=String(ac.equitiesGeo||'').toLowerCase();
    if(eqGeo.indexOf('schwellenl')===0)conflicts.push('Aktien-Fokus «Schwellenländer» widerspricht der Restriktion «Kein EM-Exposure».');
    if(ac.bondsEmerging)conflicts.push('Obligationen «Emerging Markets» widerspricht der Restriktion «Kein EM-Exposure».');
  }
  return conflicts;
}
function buildStrategyBlockChips(prefs){
  if(!prefs)return [];
  var policy=prefs.policy||{};
  var ac=prefs.assetClasses||{};
  var product=prefs.product||{};
  var geo=prefs.geo||{};
  var limits=prefs.limits||{};
  var tilts=prefs.tilts||{};
  var chips=[];
  function add(label,tone,ac){
    if(!label)return;
    var chip={label:label,tone:tone||'neutral'};
    if(ac)chip.ac=ac;
    chips.push(chip);
  }
  if(findStrategyBlockConflicts(prefs).length)add('Widerspruch prüfen','warn');
  var eqGeo={'Schweiz Fokus':'Aktien Schweiz-Fokus','Global':'Aktien global','Europa':'Aktien Europa','Schwellenländer':'Aktien Schwellenländer'};
  add((eqGeo[ac.equitiesGeo]||('Aktien '+(ac.equitiesGeo||'Schweiz-Fokus')))+(ac.equitiesSmid?' inkl. Small & Mid':''),null,'eq');
  var homeBias={ch_focus:'Heimmarkt CH bevorzugt',europe_focus:'Heimmarkt Europa',global:'Global neutral'};
  add(homeBias[policy.homeBias]);
  var bondExtras=[];
  if(ac.bondsHighYield)bondExtras.push('High Yield');
  if(ac.bondsEmerging)bondExtras.push('EM');
  add('Obligationen '+String(ac.bondsDuration||'Langfristig').toLowerCase()+(bondExtras.length?' + '+bondExtras.join(' + '):''),null,'bd');
  add('Immobilien '+(ac.realestateMarket&&ac.realestateMarket!=='Schweiz'?String(ac.realestateMarket).toLowerCase():'Schweiz'),null,'re');
  var alts=[];
  if(ac.altsGold)alts.push('Gold');
  if(ac.altsLiquidAlts)alts.push('Liquid Alts');
  if(ac.altsHedge)alts.push('Hedge Funds');
  if(ac.altsPe)alts.push('Private Equity');
  if(ac.altsCrypto)alts.push('Krypto');
  if(alts.length)add('Alternative: '+alts.join(', '),null,'alt');
  var universe={funds_only:'Nur Fonds/ETFs',listed_only:'Nur kotierte Instrumente',extended:'Universum erweitert'};
  add(universe[policy.universe]);
  if(geo.chfOnly||policy.hedging==='chf_only')add('Nur CHF-Instrumente');
  else if(geo.hedgingRequired)add('Währung abgesichert (obligatorisch)');
  else if(policy.hedging==='hedged')add('Währung abgesichert bevorzugt');
  else if(policy.hedging==='risk_budget')add('Absicherung ausserhalb Risiko-Budget');
  if(geo.noUsd)add('Kein USD');
  var esg={esg_integration:'ESG: SFDR 8/9',best_in_class:'ESG: Best-in-Class (SFDR 8/9 + Rating)',impact:'ESG: nur SFDR 9',net_zero:'ESG: SFDR 8/9 + PAB/CTB',negative_screening:'ESG: Negativ-Screening'};
  add(esg[policy.esg]);
  var themeNames=AA_THEME_NAMES;
  [['exclude','Ausschluss'],['underweight','Untergewichtet'],['allow','Bewusst zugelassen'],['overweight','Übergewichtet']].forEach(function(group){
    var names=Object.keys(themeNames).filter(function(key){return tilts[key]===group[0];}).map(function(key){return themeNames[key];});
    if(names.length)add(group[1]+': '+names.join(', '));
  });
  var productRules=[];
  if(product.noDerivatives)productRules.push('Derivate');
  if(product.noLeverage)productRules.push('Hebel');
  if(product.noStructured)productRules.push('Strukturierte');
  if(productRules.length)add('Ohne '+productRules.join(', '));
  if(geo.noEm)add('Kein EM-Exposure');
  if(String(limits.singlePosition||'').trim())add('Einzelposition ≤ '+sbbFormatPctInput(limits.singlePosition));
  if(String(limits.singleIssuer||'').trim())add('Emittent ≤ '+sbbFormatPctInput(limits.singleIssuer));
  if(String(limits.maxIlliquid||'').trim())add('Illiquid ≤ '+sbbFormatPctInput(limits.maxIlliquid));
  // Eine Reserve-Vorgabe: Altbestaende mit liquidityReserveTarget zeigen
  // denselben (groesseren) Betrag, den die Engine per max() ohnehin nutzt.
  var reserve=Math.max(sbbParseAmount(limits.minReserve),sbbParseAmount(ac.liquidityReserveTarget));
  if(reserve>0)add('Mindestreserve '+fmtCHF(reserve),null,'liq');
  if(typeof countBandOverrides==='function'&&countBandOverrides(prefs.bands||{}))add('Individuelle Bandbreiten');
  return chips;
}
function renderStrategyBlocksSummary(prefs){
  var host=document.getElementById('sbb-summary');
  if(!host)return;
  var chips=buildStrategyBlockChips(prefs);
  var visible=chips.slice(0,STRATEGY_BLOCK_CHIP_LIMIT);
  var hidden=chips.length-visible.length;
  host.innerHTML=visible.map(function(chip){
    var mark=chip.ac?'<span class="sbb-ac sbb-ac-'+escapeHtml(chip.ac)+'" aria-hidden="true"></span>':'';
    return '<span class="sbb-chip'+(chip.tone==='warn'?' sbb-chip-warn':'')+'">'+mark+escapeHtml(chip.label)+'</span>';
  }).join('')+(hidden>0?'<span class="sbb-chip sbb-chip-more">+'+String(hidden)+' weitere</span>':'');
  var conflictBox=document.getElementById('sbb-conflict');
  if(conflictBox){
    var conflicts=findStrategyBlockConflicts(prefs);
    conflictBox.hidden=!conflicts.length;
    conflictBox.textContent=conflicts.length?('Bitte auflösen, sonst kann die Strategie nicht berechnet werden: '+conflicts.join(' ')):'';
  }
  var derived=document.getElementById('sbb-universe-derived');
  if(derived){
    var universe=(prefs&&prefs.policy&&prefs.policy.universe)||'funds_only';
    derived.textContent=universe==='funds_only'
      ? 'Abgeleitet: Produktfilter «Nur Fonds/ETFs» aktiv.'
      : (universe==='listed_only'
        ? 'Abgeleitet: Produktfilter «Nur kotierte Titel» aktiv.'
        : 'Abgeleitet: kein Produktfilter auf Fonds oder kotierte Titel.');
  }
}
function setStrategyBlocksPanelOpen(open){
  var panel=document.getElementById('aa-strategy-blocks');
  var toggle=document.getElementById('sbb-toggle');
  var body=document.getElementById('sbb-body');
  if(!panel||!toggle||!body)return false;
  open=!!open;
  body.hidden=!open;
  toggle.setAttribute('aria-expanded',open?'true':'false');
  if(panel.classList)panel.classList[open?'add':'remove']('is-open');
  var label=document.getElementById('sbb-toggle-label');
  if(label)label.textContent=open?'Einklappen':'Bearbeiten';
  return open;
}
function toggleStrategyBlocksPanel(forceOpen){
  var toggle=document.getElementById('sbb-toggle');
  var isOpen=!!(toggle&&toggle.getAttribute('aria-expanded')==='true');
  var next=(forceOpen===true||forceOpen===false)?forceOpen:!isOpen;
  var opened=setStrategyBlocksPanelOpen(next);
  if(!opened&&isOpen&&toggle&&typeof toggle.focus==='function')toggle.focus();
  return opened;
}
function ensureAssetAllocationMoreMenu(header){
  var existing=header&&header.querySelector?header.querySelector('.aa-more'):null;
  if(existing)return existing;
  var more=document.createElement('details');
  more.className='aa-more';
  var summary=document.createElement('summary');
  summary.title='Weitere Optionen';
  summary.setAttribute('aria-label','Weitere Asset-Allocation-Optionen');
  summary.textContent='⋯';
  more.appendChild(summary);
  var menu=document.createElement('div');
  menu.className='aa-more-menu';
  function addMenuButton(id,label,title,handler){
    var btn=document.createElement('button');
    btn.className='btn';
    btn.type='button';
    if(id)btn.id=id;
    if(title)btn.title=title;
    btn.textContent=label;
    btn.onclick=function(){
      handler();
      more.removeAttribute('open');
    };
    menu.appendChild(btn);
  }
  addMenuButton(
    'btn-aa-backtest',
    'Strategie-Backtest',
    'Backtest der SOLL-Strategie auf historischen Jahresrenditen (Wealth-Index, Drawdown, CAGR, Sharpe)',
    function(){ openStrategyBacktest(); }
  );
  addMenuButton('btn-aa-params-open','Parameter','',function(){ openAllocationParametersModal(); });
  addMenuButton(
    '',
    'Mandat-Einstellungen',
    'Mandat-Einstellungen: Mortalität, Rentenalter, Lebenserwartung',
    function(){ openMandateSettingsModal(); }
  );
  addMenuButton('','Soll-Quoten','',function(){ openAllocationEngineModal(); });
  more.appendChild(menu);
  header.appendChild(more);
  return more;
}
function ensureAssetAllocationQuickActions(){
  var header=document.querySelector('#page-al .ph .ph-r');
  if(!header||header.getAttribute('data-aa-quick')==='1')return;
  ensureAssetAllocationMoreMenu(header);
  if(document.getElementById('btn-aa-pref-open')&&document.getElementById('btn-aa-params-open')){
    header.setAttribute('data-aa-quick','1');
    updateAllocationPreferencesEntryButton();
    return;
  }
  header.setAttribute('data-aa-quick','1');
  var calc=document.getElementById('btn-aa-calc');
  var prefBtn=document.createElement('button');
  prefBtn.className='btn';
  prefBtn.type='button';
  prefBtn.id='btn-aa-pref-open';
  prefBtn.onclick=function(){ openAllocationPreferencesModal(); };
  if(calc){
    header.insertBefore(prefBtn,calc);
  }else{
    header.appendChild(prefBtn);
  }
  updateAllocationPreferencesEntryButton();
}
function ensureAllocationControlModalsMounted(){
  // STRATEGY-BLOCKS-PANEL-001: Praeferenzen/Restriktionen liegen fest im
  // Strategiebausteine-Balken; nur Simulation/Engine-Setup wandern ins Parameter-Modal.
  mountAllocationCardIntoSlot('aa-simulation-card','aa-params-modal-slot');
  mountAllocationCardIntoSlot('aa-runtime-wrap','aa-params-modal-slot');
}
function openAllocationPreferencesModal(){
  // STRATEGY-BLOCKS-PANEL-001: kein eigener Dialog mehr -- oeffnet den
  // Strategiebausteine-Balken ueber der Asset Allocation (eine Wahrheit).
  ensureAllocationRuntimePanels();
  updateAllocationPreferencesEntryButton();
  toggleStrategyBlocksPanel(true);
  var panel=document.getElementById('aa-strategy-blocks');
  if(panel&&typeof panel.scrollIntoView==='function'){
    try{panel.scrollIntoView({behavior:'smooth',block:'start'});}catch(e){panel.scrollIntoView();}
  }
  var toggle=document.getElementById('sbb-toggle');
  if(toggle&&typeof toggle.focus==='function'){
    try{toggle.focus({preventScroll:true});}catch(e){toggle.focus();}
  }
}
function setInputValue(id,value){
  // DATE-GROUP-001: die vier Jahr/Monat/Tag-Datumsfelder haben ein eigenes
  // Hidden-Input + drei sichtbare <select>-Elemente -- ein reines .value=
  // wuerde nur das Hidden-Feld setzen, ohne die sichtbaren Dropdowns zu
  // synchronisieren. Bestehende Aufrufer (resetGoalModal/openGoalEditor/
  // resetCashflowModal/openCashflowEditor) bleiben dadurch unveraendert
  // funktionsfaehig.
  if(typeof DATE_GROUP_FIELDS==='object'&&DATE_GROUP_FIELDS&&id in DATE_GROUP_FIELDS){
    setDateGroupValue(id,value);
    return;
  }
  var el=document.getElementById(id);
  if(el)el.value=value==null?'':String(value);
}
function setSelectValue(id,value){
  var el=document.getElementById(id);
  if(el&&value!=null)el.value=value;
}
function setCheckboxValue(id,value){
  var el=document.getElementById(id);
  if(el)el.checked=!!value;
}
function setRadioValue(name,value){
  document.querySelectorAll('input[name="'+name+'"]').forEach(function(el){
    el.checked=String(el.value||'')===String(value||'');
  });
}
function renderPreferenceChips(targetId,items,variant){
  var el=document.getElementById(targetId);
  if(!el)return;
  var palette=variant==='restriction'
    ? 'background:rgba(14,107,65,0.08);border:1px solid rgba(14,107,65,0.3);color:var(--pos);'
    : 'background:rgba(42,74,112,0.08);border:1px solid rgba(42,74,112,0.2);color:var(--n6);';
  var chips=(items||[]).filter(Boolean);
  if(!chips.length)chips=[variant==='restriction'?'Keine aktiven Restriktionen':'Keine Präferenzen gesetzt'];
  el.innerHTML=chips.map(function(item){
    return '<span style="font-size:12px;padding:3px 8px;'+palette+'border-radius:var(--r2)">'+escapeHtml(item)+'</span>';
  }).join('');
}
function renderAllocationPreferenceSummary(prefs){
  if(!prefs)return;
  var esgLabels={
    none:'Keine ESG-Präferenz',
    esg_integration:'ESG-Integration (SFDR 8/9)',
    best_in_class:'Best-in-Class (SFDR 8/9 + Rating AAA/AA / Score ≥ 71.4)',
    negative_screening:'Negativ-Screening',
    impact:'Impact Investing (nur SFDR 9)',
    net_zero:'Net Zero (SFDR 8/9 + EU-Klima-Benchmark PAB/CTB Pflicht)'
  };
  var universeLabels={standard:'Standard',extended:'Erweitert',funds_only:'Nur Fonds/ETFs',listed_only:'Nur kotierte Instrumente'};
  var homeBiasLabels={none:'Kein Heimmarkt-Bias',ch_focus:'CH-Fokus bevorzugt',europe_focus:'Europa-Fokus',global:'Global neutral'};
  var hedgingLabels={none:'Keine FX-Vorgabe',hedged:'FX-gehedgt bevorzugt',chf_only:'Nur CHF-Instrumente',risk_budget:'FX ausserhalb Risiko-Budget'};
  var tiltActionLabels={exclude:'Ausschliessen',underweight:'Untergewichten',allow:'Bewusst zulassen',overweight:'Übergewichten'};
  var tiltNames=AA_THEME_NAMES;
  var altPrefs=['Gold / Rohstoffe','Liquid Alternatives','Hedge Funds','Private Equity','Krypto'].filter(function(label,idx){
    return [prefs.assetClasses.altsGold,prefs.assetClasses.altsLiquidAlts,prefs.assetClasses.altsHedge,prefs.assetClasses.altsPe,prefs.assetClasses.altsCrypto][idx];
  });
  var summary=[
    esgLabels[prefs.policy.esg]||'ESG-Integration',
    'Universum: '+(universeLabels[prefs.policy.universe]||'Standard'),
    'Heimmarkt: '+(homeBiasLabels[prefs.policy.homeBias]||'CH-Fokus bevorzugt'),
    hedgingLabels[prefs.policy.hedging]||'Keine FX-Vorgabe'
  ];
  var focus=[
    'Aktien: '+(prefs.assetClasses.equitiesGeo||'Schweiz Fokus'),
    'Obligationen: '+(prefs.assetClasses.bondsDuration||'Langfristig'),
    'Immobilien: '+(prefs.assetClasses.realestateMarket||'Schweiz'),
    'Alternative: '+(altPrefs.length?altPrefs.join(' + '):'keine Schwerpunkte'),
    'Liquidität: '+(prefs.assetClasses.liquidityInstrument||'Geldmarktfonds'),
    'Simulation: '
      +(prefs.simulation&&prefs.simulation.rebalanceMode==='calendar'?'jährlich':(prefs.simulation&&prefs.simulation.rebalanceMode==='none'?'ohne Rebalancing':'bei Bandbruch'))
      +' / Stress '+String((prefs.simulation&&prefs.simulation.stressMultiplier)||'1.0')+'x'
      +' / '+String((prefs.simulation&&prefs.simulation.monteCarloRuns)||'750')+' simulierte Verläufe'
  ];
  var restrictions=[];
  if(prefs.policy.esg&&prefs.policy.esg!=='none')restrictions.push('✓ '+(esgLabels[prefs.policy.esg]||'ESG-Integration'));
  if(prefs.product.noDerivatives)restrictions.push('✓ Keine Derivate');
  if(prefs.product.noLeverage)restrictions.push('✓ Keine Hebelprodukte');
  if(prefs.product.noStructured)restrictions.push('✓ Keine Strukturierten');
  if(prefs.product.listedOnly)restrictions.push('✓ Nur kotierte Titel');
  if(prefs.product.fundsOnly)restrictions.push('✓ Nur Fonds/ETFs');
  if(prefs.geo.chFocus)restrictions.push('✓ CH-Fokus');
  if(prefs.geo.noEm)restrictions.push('✓ Kein EM-Exposure');
  if(prefs.geo.hedgingRequired)restrictions.push('✓ FX-Absicherung obligatorisch');
  if(prefs.geo.chfOnly)restrictions.push('✓ Nur CHF-Instrumente');
  if(prefs.geo.noUsd)restrictions.push('✓ Kein USD');
  Object.keys(prefs.tilts||{}).forEach(function(key){
    var mode=prefs.tilts[key];
    if(mode&&mode!=='neutral'&&tiltNames[key])restrictions.push(tiltActionLabels[mode]+' '+tiltNames[key]);
  });
  if(countBandOverrides(prefs.bands||{}))restrictions.push('Individuelle Bandbreiten aktiv');
  renderPreferenceChips('sd-pref-summary',summary,'summary');
  renderPreferenceChips('sr-pref-focus-chips',focus,'summary');
  renderPreferenceChips('sr-pref-restriction-chips',restrictions,'restriction');
  updateBandOverrideStatus(prefs.bands||{});
}
function collectAllocationPreferencesFromUI(){
  var stored=loadAllocationPreferences();
  var prefs=mergeAllocationPreferences(buildDefaultAllocationPreferences(),stored);
  // STRATEGY-BLOCKS-PANEL-001: je Thema genau EINE Steuerung. Das Universum-
  // Dropdown ist die einzige Quelle fuer product.fundsOnly/listedOnly, das
  // Absicherungs-Dropdown die einzige Quelle fuer geo.chfOnly/hedgingRequired
  // ("required" ist ein reiner UI-Wert = policy.hedging 'hedged' + Pflicht-
  // Filter). Die Keys bleiben im Payload, sie werden nur nicht mehr separat
  // (und widerspruechlich) erfasst.
  var universeUi=getInputValue('aa-policy-universe')||'funds_only';
  var hedgingUi=getInputValue('aa-policy-hedging')||'none';
  var live={
    policy:{
      // Sprint U-P0 Fix H1-H3: Defaults auf wirkende Werte (waren vorher
      // "esg_integration"/"standard" die nichts taten — irreführend).
      esg:getInputValue('aa-policy-esg')||'none',
      universe:universeUi,
      homeBias:getInputValue('aa-policy-home-bias')||'ch_focus',
      hedging:hedgingUi==='required'?'hedged':hedgingUi,
    },
    tilts:{
      fossil:getInputValue('aa-tilt-fossil')||'neutral',
      defense:getInputValue('aa-tilt-defense')||'neutral',
      tobacco:getInputValue('aa-tilt-tobacco')||'neutral',
      alcohol:getInputValue('aa-tilt-alcohol')||'neutral',
      gaming:getInputValue('aa-tilt-gaming')||'neutral',
      nuclear:getInputValue('aa-tilt-nuclear')||'neutral',
    },
    product:{
      noDerivatives:getCheckboxValue('aa-product-no-derivatives'),
      noLeverage:getCheckboxValue('aa-product-no-leverage'),
      noStructured:getCheckboxValue('aa-product-no-structured'),
      listedOnly:universeUi==='listed_only',
      fundsOnly:universeUi==='funds_only',
    },
    limits:{
      singlePosition:getInputValue('aa-limit-single-position'),
      singleIssuer:getInputValue('aa-limit-single-issuer'),
      minReserve:getInputValue('aa-liquidity-min-reserve'),
      maxIlliquid:getInputValue('aa-liquidity-max-illiquid'),
    },
    geo:{
      chFocus:(getInputValue('aa-policy-home-bias')||'ch_focus')==='ch_focus',
      noEm:getCheckboxValue('aa-geo-no-em'),
      hedgingRequired:hedgingUi==='required',
      chfOnly:hedgingUi==='chf_only',
      noUsd:getCheckboxValue('aa-geo-no-usd'),
    },
    simulation:{
      stressMultiplier:getInputValue('aa-sim-stress')||'1.0',
      rebalanceMode:getInputValue('aa-sim-rebalance')||'bands',
      monteCarloRuns:getInputValue('aa-sim-mc-runs')||'750',
    },
    assetClasses:{
      equitiesGeo:getRadioValue('aa-equities-geo','Schweiz Fokus'),
      equitiesLargeCap:getCheckboxValue('aa-equities-large-cap'),
      equitiesSmid:getCheckboxValue('aa-equities-smid'),
      bondsDuration:getRadioValue('aa-bonds-duration','Langfristig'),
      bondsInvestmentGrade:getCheckboxValue('aa-bonds-investment-grade'),
      bondsHighYield:getCheckboxValue('aa-bonds-high-yield'),
      bondsEmerging:getCheckboxValue('aa-bonds-emerging'),
      realestateMarket:getRadioValue('aa-realestate-market','Schweiz'),
      realestateFunds:getCheckboxValue('aa-realestate-funds'),
      realestateDirect:getCheckboxValue('aa-realestate-direct'),
      altsGold:getCheckboxValue('aa-alts-gold'),
      altsLiquidAlts:getCheckboxValue('aa-alts-liquid-alts'),
      altsHedge:getCheckboxValue('aa-alts-hedge'),
      altsPe:getCheckboxValue('aa-alts-pe'),
      altsCrypto:getCheckboxValue('aa-alts-crypto'),
      liquidityInstrument:getRadioValue('aa-liquidity-instrument','Geldmarktfonds'),
      // Eine Reserve-Eingabe (limits.minReserve). Die Engine nimmt max(minReserve,
      // liquidityReserveTarget) -- der Alt-Key bleibt im Payload, aber leer.
      liquidityReserveTarget:'',
    },
  };
  // CH-Fokus hat nur EINE Quelle: policy.homeBias (Dropdown). geo.chFocus wird
  // daraus abgeleitet (siehe oben) und dient nur noch der Restriktions-Anzeige.
  // Der fruehere zweite Schalter (aa-geo-ch-focus Checkbox) ist entfernt, damit
  // sich Dropdown und Checkbox nicht mehr widersprechen koennen.
  prefs.policy=live.policy;
  prefs.tilts=live.tilts;
  // ESG-PREMIUM-CRITERIA-001: Begründung je Thema nur senden, wenn sie zur
  // Wahl gehört ("Bewusst zulassen" Pflicht, Übergewichten optional) --
  // das Backend validiert die Qualität (FIDLEG Art. 13).
  prefs.tiltReasons=collectTiltReasonsFromUI(live.tilts);
  prefs.product=live.product;
  prefs.limits=live.limits;
  prefs.geo=live.geo;
  // SIM-HORIZON-FROM-RISK-PROFILE-001: kein Prognose-Horizont in den Praeferenzen.
  stripLegacySimulationHorizon(live);
  prefs.simulation=live.simulation;
  prefs.assetClasses=live.assetClasses;
  var modal=document.getElementById('m-eq');
  // BAND-EDITOR-VALIDATION-001: ein ungueltiger Editor-Stand wird nie
  // uebernommen; dann gelten die zuletzt gueltig gespeicherten Bandbreiten.
  var modalBands=(modal&&modal.classList.contains('open')&&hasCanonicalBandBaseline()&&(typeof bandEditorIsValid!=='function'||bandEditorIsValid()))?collectBandOverridesFromModal():null;
  prefs.bands=modalBands==null?(prefs.bands||{}):modalBands;
  var reasonInput=document.getElementById('aa-band-deviation-reason');
  if(reasonInput)prefs.bandDeviationReason=String(reasonInput.value||'').trim();
  if(!prefs.bandDeviationReason)delete prefs.bandDeviationReason;
  var cmaCurrencyInput=document.getElementById('aa-cma-currency-reason');
  if(cmaCurrencyInput)prefs.cmaCurrencyMismatchReason=String(cmaCurrencyInput.value||'').trim();
  if(!prefs.cmaCurrencyMismatchReason)delete prefs.cmaCurrencyMismatchReason;
  return prefs;
}
function collectTiltReasonsFromUI(tilts){
  var reasons={};
  Object.keys(tilts||{}).forEach(function(key){
    var mode=tilts[key];
    if(mode!=='allow'&&mode!=='overweight')return;
    var value=String(getInputValue('aa-tilt-reason-'+key)||'').trim();
    if(value)reasons[key]=value;
  });
  return reasons;
}
function syncTiltReasonVisibility(){
  document.querySelectorAll('.aa-tilt-reason').forEach(function(input){
    var key=input.getAttribute('data-tilt');
    var mode=getInputValue('aa-tilt-'+key);
    input.style.display=(mode==='allow'||mode==='overweight')?'':'none';
    input.required=(mode==='allow');
  });
}
function applyAllocationPreferencesToUI(prefs){
  if(!prefs)return;
  setSelectValue('aa-policy-esg',prefs.policy&&prefs.policy.esg);
  // STRATEGY-BLOCKS-PANEL-001: Altbestaende mit separat gesetzten Checkboxen
  // werden auf die EINE Steuerung abgebildet, ohne die Wirkung zu aendern
  // (Engine: fundsOnly ODER universe==funds_only, chfOnly ODER hedging==chf_only).
  var universeUi=(prefs.policy&&prefs.policy.universe)||'funds_only';
  if((universeUi==='standard'||universeUi==='extended')&&prefs.product){
    if(prefs.product.fundsOnly)universeUi='funds_only';
    else if(prefs.product.listedOnly)universeUi='listed_only';
  }
  setSelectValue('aa-policy-universe',universeUi);
  setSelectValue('aa-policy-home-bias',prefs.policy&&prefs.policy.homeBias);
  var hedgingUi=(prefs.policy&&prefs.policy.hedging)||'none';
  if(prefs.geo&&prefs.geo.chfOnly)hedgingUi='chf_only';
  else if(prefs.geo&&prefs.geo.hedgingRequired&&hedgingUi!=='chf_only')hedgingUi='required';
  setSelectValue('aa-policy-hedging',hedgingUi);
  setSelectValue('aa-tilt-fossil',prefs.tilts&&prefs.tilts.fossil);
  setSelectValue('aa-tilt-defense',prefs.tilts&&prefs.tilts.defense);
  setSelectValue('aa-tilt-tobacco',prefs.tilts&&prefs.tilts.tobacco);
  setSelectValue('aa-tilt-alcohol',prefs.tilts&&prefs.tilts.alcohol);
  setSelectValue('aa-tilt-gaming',prefs.tilts&&prefs.tilts.gaming);
  setSelectValue('aa-tilt-nuclear',prefs.tilts&&prefs.tilts.nuclear);
  ['fossil','defense','tobacco','alcohol','gaming','nuclear'].forEach(function(key){
    var reasonEl=document.getElementById('aa-tilt-reason-'+key);
    if(reasonEl)reasonEl.value=(prefs.tiltReasons&&prefs.tiltReasons[key])||'';
  });
  syncTiltReasonVisibility();
  setCheckboxValue('aa-product-no-derivatives',prefs.product&&prefs.product.noDerivatives);
  setCheckboxValue('aa-product-no-leverage',prefs.product&&prefs.product.noLeverage);
  setCheckboxValue('aa-product-no-structured',prefs.product&&prefs.product.noStructured);
  setSelectValue('aa-limit-single-position',prefs.limits&&prefs.limits.singlePosition);
  setSelectValue('aa-limit-single-issuer',prefs.limits&&prefs.limits.singleIssuer);
  // Eine Reserve-Eingabe: Alt-Wert aus liquidityReserveTarget nur uebernehmen,
  // wenn er groesser ist (gleiche Wirkung wie das max() der Engine).
  var minReserveUi=(prefs.limits&&prefs.limits.minReserve)||'';
  var legacyReserve=(prefs.assetClasses&&prefs.assetClasses.liquidityReserveTarget)||'';
  var reserveDigits=function(v){var d=String(v||'').replace(/[^0-9]/g,'');return d?Number(d):0;};
  if(reserveDigits(legacyReserve)>reserveDigits(minReserveUi))minReserveUi=legacyReserve;
  setSelectValue('aa-liquidity-min-reserve',minReserveUi);
  setSelectValue('aa-liquidity-max-illiquid',prefs.limits&&prefs.limits.maxIlliquid);
  setCheckboxValue('aa-geo-no-em',prefs.geo&&prefs.geo.noEm);
  setCheckboxValue('aa-geo-no-usd',prefs.geo&&prefs.geo.noUsd);
  setSelectValue('aa-sim-stress',prefs.simulation&&prefs.simulation.stressMultiplier);
  setSelectValue('aa-sim-rebalance',prefs.simulation&&prefs.simulation.rebalanceMode);
  setSelectValue('aa-sim-mc-runs',prefs.simulation&&prefs.simulation.monteCarloRuns);
  setRadioValue('aa-equities-geo',prefs.assetClasses&&prefs.assetClasses.equitiesGeo);
  setCheckboxValue('aa-equities-large-cap',prefs.assetClasses&&prefs.assetClasses.equitiesLargeCap);
  setCheckboxValue('aa-equities-smid',prefs.assetClasses&&prefs.assetClasses.equitiesSmid);
  setRadioValue('aa-bonds-duration',prefs.assetClasses&&prefs.assetClasses.bondsDuration);
  setCheckboxValue('aa-bonds-investment-grade',prefs.assetClasses&&prefs.assetClasses.bondsInvestmentGrade);
  setCheckboxValue('aa-bonds-high-yield',prefs.assetClasses&&prefs.assetClasses.bondsHighYield);
  setCheckboxValue('aa-bonds-emerging',prefs.assetClasses&&prefs.assetClasses.bondsEmerging);
  setRadioValue('aa-realestate-market',prefs.assetClasses&&prefs.assetClasses.realestateMarket);
  setCheckboxValue('aa-realestate-funds',prefs.assetClasses&&prefs.assetClasses.realestateFunds);
  setCheckboxValue('aa-realestate-direct',prefs.assetClasses&&prefs.assetClasses.realestateDirect);
  setCheckboxValue('aa-alts-gold',prefs.assetClasses&&prefs.assetClasses.altsGold);
  setCheckboxValue('aa-alts-liquid-alts',prefs.assetClasses&&prefs.assetClasses.altsLiquidAlts);
  setCheckboxValue('aa-alts-hedge',prefs.assetClasses&&prefs.assetClasses.altsHedge);
  setCheckboxValue('aa-alts-pe',prefs.assetClasses&&prefs.assetClasses.altsPe);
  setCheckboxValue('aa-alts-crypto',prefs.assetClasses&&prefs.assetClasses.altsCrypto);
  setRadioValue('aa-liquidity-instrument',prefs.assetClasses&&prefs.assetClasses.liquidityInstrument);
  renderAllocationPreferenceSummary(prefs);
}
function persistAllocationPreferences(prefs){
  prefs=prefs||collectAllocationPreferencesFromUI();
  var key=getAllocationPreferenceKey();
  allocationPreferencesCache[key]=prefs;
  if(currentPersona)currentPersona.allocation_preferences=prefs;
  try{localStorage.setItem(allocationPreferenceStoragePrefix+key,JSON.stringify(prefs));}catch(e){}
  renderAllocationPreferenceSummary(prefs);
  // Sicherheits-Fix (2026-08-03, Berater-Audit "Restriktionen & Tilts"): war
  // durch eine tote Duplikat-Definition dieser Funktion (per Hoisting
  // ueberschrieben) verloren gegangen -- ohne diesen Aufruf zeigte der
  // "Anlagepraeferenzen"-Button-Tooltip nach dem Speichern eine veraltete
  // Anzahl aktiver Restriktionen/Tilts.
  updateAllocationPreferencesEntryButton();
  updateBandOverrideStatus(prefs.bands||{});
  var status=document.getElementById('aa-pref-status');
  if(status)status.textContent='Mandatspräferenzen lokal aktualisiert: '+new Date().toLocaleTimeString('de-CH',{hour:'2-digit',minute:'2-digit'});
}
function syncAllocationPreferences(){
  ensureAllocationRuntimePanels();
  applyAllocationPreferencesToUI(loadAllocationPreferences());
  updateAllocationPreferencesEntryButton();
  buildQT('qt-modal');
}
function strategyBlockDirtyMessage(el){
  // STRATEGY-BLOCKS-PANEL-001: konkrete Meldung -- welcher Baustein geaendert wurde.
  var sec=el&&el.closest?el.closest('.sbb-sec'):null;
  var legend=sec&&sec.querySelector?sec.querySelector('legend'):null;
  var name=legend?String(legend.textContent||'').trim():'';
  return name
    ? ('Strategiebaustein «'+name+'» geändert: Strategie neu berechnen.')
    : 'Strategiebausteine geändert: Strategie neu berechnen.';
}
function bindAllocationPreferenceControls(){
  var selectors=[
    '#aa-policy-esg','#aa-policy-universe','#aa-policy-home-bias','#aa-policy-hedging',
    '#aa-tilt-fossil','#aa-tilt-defense','#aa-tilt-tobacco','#aa-tilt-alcohol','#aa-tilt-gaming','#aa-tilt-nuclear',
    '#aa-tilt-reason-fossil','#aa-tilt-reason-defense','#aa-tilt-reason-tobacco','#aa-tilt-reason-alcohol','#aa-tilt-reason-gaming','#aa-tilt-reason-nuclear',
    '#aa-product-no-derivatives','#aa-product-no-leverage','#aa-product-no-structured',
    '#aa-limit-single-position','#aa-limit-single-issuer','#aa-liquidity-min-reserve','#aa-liquidity-max-illiquid',
    '#aa-geo-no-em','#aa-geo-no-usd',
    '#aa-sim-stress','#aa-sim-rebalance','#aa-sim-mc-runs',
    '#aa-equities-large-cap','#aa-equities-smid','#aa-bonds-investment-grade','#aa-bonds-high-yield','#aa-bonds-emerging',
    '#aa-realestate-funds','#aa-realestate-direct','#aa-alts-gold','#aa-alts-liquid-alts','#aa-alts-hedge','#aa-alts-pe','#aa-alts-crypto'
  ];
  document.querySelectorAll(selectors.join(',')).forEach(function(el){
    el.addEventListener('change',function(){syncTiltReasonVisibility();persistAllocationPreferences();markStrategyDirty(strategyBlockDirtyMessage(el));});
    el.addEventListener('input',function(){persistAllocationPreferences();markStrategyDirty(strategyBlockDirtyMessage(el));});
  });
  [
    'aa-equities-geo','aa-bonds-duration','aa-realestate-market','aa-liquidity-instrument'
  ].forEach(function(name){
    document.querySelectorAll('input[name="'+name+'"]').forEach(function(el){
      el.addEventListener('change',function(){persistAllocationPreferences();markStrategyDirty(strategyBlockDirtyMessage(el));});
    });
  });
}
function activePageKey(){
  var active=document.querySelector('.page.active');
  return active?String(active.id||'').replace('page-',''):'sd';
}
// AKTUALISIEREN-001 (2026-10-07, Nutzer-Feedback): "nur die Maske aktualisieren,
// nicht die ganze Software". go(p) fuehrt bei Navigation bereits pro Seite
// passende Nachlade-Schritte aus (rp/al/po/rv/cf, siehe go() weiter unten) --
// ein erneuter Aufruf auf die bereits aktive Seite re-triggert exakt dieselben
// Schritte, ohne die App neu zu laden. 'sd' hat in go() KEINEN eigenen Nachlade-
// Block (das Dokumenten-Archiv dort haengt an refreshReviewUI(), das sonst nur
// beim Besuch der Review-Seite laeuft) -- deshalb hier gezielt ergaenzt, sowohl
// fuer den Button als auch fuer normale go('sd')-Navigation (siehe dort).
async function refreshCurrentMask(){
  var btn=document.getElementById('btn-mask-refresh');
  if(btn){btn.disabled=true;btn.style.opacity='0.55';}
  try{
    var p=activePageKey();
    await go(p);
    try{if(window.showAppSuccess)showAppSuccess('Ansicht aktualisiert.');}catch(_e){}
  }catch(e){
    console.warn('refreshCurrentMask failed:',e);
    try{if(window.showAppError)showAppError('Aktualisieren fehlgeschlagen: '+String((e&&(e.detail||e.message))||e||'?').slice(0,160));}catch(_e){}
  }finally{
    if(btn){btn.disabled=false;btn.style.opacity='';}
  }
}
function setText(id,text){
  var el=document.getElementById(id);
  if(el)el.textContent=text;
}
// AA-UX-FORMAT-001/G7: Zahlenformat-Regeln in presentation-rounding.js.
function fmtLocaleCH(value,opts){
  var n=Number(value),o=opts||{},mn=o.minimumFractionDigits||0;
  var mx=o.maximumFractionDigits!=null?o.maximumFractionDigits:Math.max(3,mn);
  var s=AresRounding.formatDecimal(isFinite(n)?n:0,mx,{typography:'screen'});
  if(mx>mn)s=s.replace(new RegExp('0{0,'+(mx-mn)+'}$'),'').replace(/\.$/,'');
  return s;
}
// Gegenstueck fuer Eingaben: akzeptiert ' UND ' (U+2019/U+02BC) als
// Tausendertrennung, Leerzeichen und U+2212 als Minus.
function normalizeNumberInputCH(value){
  return String(value==null?'':value).replace(/['\u2019\u02BC\s]/g,'').replace(/\u2212/g,'-');
}
// G7: Rundung via presentation-rounding.js (ares-rounding/1, = PDF/Report).
function fmtNumber(value,d){
  if(value===null||value===undefined||value==='')return '—';
  return AresRounding.formatDecimal(value,(d==null)?0:d,{typography:'screen'});
}
function fmtPct(bps,d){
  if(bps===null||bps===undefined||bps==='')return '—';
  return AresRounding.formatPercentBps(bps,(d==null)?1:d,{typography:'screen'});
}
function fmtSignedPct(bps,d){
  if(bps===null||bps===undefined||bps==='')return '—';
  return AresRounding.formatPercentBps(bps,(d==null)?1:d,{typography:'screen',signed:true});
}
function fmtProbPct(pct){
  if(pct===null||pct===undefined||pct==='')return '—';
  return AresRounding.formatProbabilityPct(pct,{typography:'screen'});
}
function fmtSharpe(x){ return fmtNumber(x,2); }
function formatBpsPercent(bps){
  return fmtPct(Number(bps||0),1);
}
function formatRiskLossBps(bps){
  if(bps===null||bps===undefined||bps==='')return 'n/a';
  var loss=Math.max(0,Math.round(Number(bps||0)));
  return fmtPct(-loss,1);
}
function formatProbabilityPct(value){
  if(value===null||value===undefined||value==='')return 'n/a';
  return fmtProbPct(Math.max(0,Math.round(Number(value||0))));
}
// G7 N-894-02: Soll-Anteil apportioniert.
// G7 Nachtrag 4 (Grundregel): Ein Betrag traegt die Waehrung, in der er vorliegt.
// Geldformatter OHNE Waehrungsargument = Allokations-/Engine-Betrag -> appCurrency()
// (Artefakt base_currency, sonst Mandat: die Engine rechnet in der Mandatswaehrung).
// MIT Waehrungsargument: genau diese (Cashflow, Position, Kundensumme, Projektion).
// null/unbekannt -> "—" statt einer geratenen Einheit. G7 rechnet nichts um.
function sollPct(cls,bps,buckets){var m=AresRounding.bucketPctMap(buckets,{typography:'screen'}),k=String(cls||'');return m[k]||m[AresRounding.assetClassKey(k)]||(Number(bps)>0?'—':fmtPct(0,1));}
function syncCcy(c,root){var r=root||document;if(!r||!r.querySelectorAll)return;c=ccyOf(c)||newRecordCurrency();r.querySelectorAll('.ccy').forEach(function(e){e.textContent=c;});}
function ccyOf(c){c=String(c==null?'':c).toUpperCase().trim();return c||null;}
function sameCcy(a,b){return a&&a===b?a:null;}
function _ccyArg(args,i){return args.length>i?ccyOf(args[i]):appCurrency();}
function appCurrency(){return typeof aaChartCurrency==='function'?aaChartCurrency():mandateCurrency();}
// Waehrung NEUER Datensaetze (Cashflow, Position): Mandat, ohne Mandat der Server-Default
// (schemas/wealth.py currency="CHF"). Formularlabels zeigen genau diese Waehrung.
function newRecordCurrency(){return mandateCurrency()||'CHF';}
function mandateCurrency(){return ccyOf(typeof currentMandateData!=='undefined'&&currentMandateData&&currentMandateData.base_currency);}
function wealthSummaryCurrency(){return ccyOf(typeof currentWealthSummary!=='undefined'&&currentWealthSummary&&currentWealthSummary.amount_currency);}
function cashflowSummaryCurrency(){return ccyOf(typeof currentCashflowSummary!=='undefined'&&currentCashflowSummary&&currentCashflowSummary.amount_currency);}
function cashflowProjectionCurrency(){return ccyOf(typeof currentCashflowProjection!=='undefined'&&currentCashflowProjection&&currentCashflowProjection.amount_currency);}
function positionsCurrency(list){var seen={};(list||[]).forEach(function(p){seen[ccyOf(p&&p.currency)||'?']=1;});var k=Object.keys(seen);return k.length===1&&k[0]!=='?'?k[0]:null;}
function formatRappen(rappen,ccy){
  var c=_ccyArg(arguments,1);
  return c?AresRounding.formatStoredAmount(Number(rappen)||0,c,0,{typography:'screen'}):'—';
}
function formatSignedBpsPercent(bps){
  if(bps===null||bps===undefined||bps==='')return 'n/a';
  return fmtSignedPct(Math.round(Number(bps||0)),1);
}
function formatSignedRappen(rappen,ccy){
  if(rappen===null||rappen===undefined||rappen==='')return 'n/a';
  var c=_ccyArg(arguments,1);
  return c?AresRounding.formatSignedMoneyMinor(Number(rappen||0),c,2,0,{typography:'screen'}):'—';
}
function recurringCashflowLabel(netRappen){
  var net=Number(netRappen||0);
  if(net<0)return 'Laufende Finanzierungslücke';
  if(net>0)return 'Laufender Überschuss';
  return 'Laufender Ausgleich';
}
function recurringCashflowLabelWithPeriod(netRappen){
  return recurringCashflowLabel(netRappen)+' p.a.';
}
function capitalNetDescriptor(capitalNetRappen,ccy){
  var capitalNet=Number(capitalNetRappen||0),c=arguments.length>1?ccy:cashflowSummaryCurrency();  // G7 N4
  if(capitalNet>0)return 'Kapitalereignisse netto '+formatSignedRappen(capitalNet,c);
  if(capitalNet<0)return 'Kapitalereignisse netto '+formatSignedRappen(capitalNet,c);
  return 'Keine Kapitalereignisse im Startjahr';
}
function projectionCashflowNarrative(recurringNetRappen,capitalNetRappen,horizonLabel,ccy){
  var c=ccyOf(ccy);  // G7 N4: Waehrung der Projektionseingaben; unbekannt -> "—"
  var recurringNet=Number(recurringNetRappen||0);
  var capitalNet=Number(capitalNetRappen||0);
  var baseText=recurringNet<0
    ? recurringCashflowLabel(recurringNet)+' '+formatSignedRappen(recurringNet,c)+' p.a.'
    : (recurringNet>0
      ? recurringCashflowLabel(recurringNet)+' '+formatSignedRappen(recurringNet,c)+' p.a.'
      : 'Laufende Einnahmen und Ausgaben aktuell ausgeglichen.');
  var capitalText=capitalNet
    ? ' Im Startjahr sind einmalige Kapitalereignisse von '+formatSignedRappen(capitalNet,c)+' separat in der Prognose berücksichtigt.'
    : ' Einmalige Kapitalereignisse werden in der Prognose separat berücksichtigt.';
  var horizonText=horizonLabel?(' Bis '+String(horizonLabel)+'.'):'';
  return baseText+capitalText+horizonText;
}
function formatUnitsMilli(value){
  if(value===null||value===undefined||value==='')return 'n/a';
  return fmtLocaleCH((Number(value||0)/1000),{minimumFractionDigits:0,maximumFractionDigits:3});
}
// AA-UX-NUMBERS-001: CH-Konvention -- Apostroph = Tausendertrenner, Punkt =
// Dezimalzeichen. Vorher wurde der Dezimalpunkt durch einen Apostroph ersetzt
// ("CHF 2'85 Mio" fuer 2'850'000 -- fuer Schweizer Leser falsch lesbar).
// Gruppierung ueber fmtLocaleCH(): immer gerades Apostroph U+0027.
function formatCompactCHFAmount(chf){
  var n=Number(chf||0);
  return AresRounding.formatCompactAmount(isFinite(n)?n:0,{typography:'screen'});
}
function formatCompactCHF(chf,ccy){
  var c=_ccyArg(arguments,1);
  return c?c+' '+formatCompactCHFAmount(chf):'—';
}
// AA-UX-HONEST-FAN-001 (UX-Audit Signature-Verbesserung 1 "Ehrlicher Faecher"):
// Beschriftung des Vermoegensfaechers -- EIN Vertrag mit dem Report
// (reporting/src/lib/fanAnnotations.ts, Falltabelle fanAnnotations.contract.json,
// Test test_monolith_fan_annotations_contract.py). Eingaben in ganzen CHF.
function _fanFinite(v){return typeof v==='number'&&isFinite(v);}
function fanEndLabelText(chf,key){
  if(!_fanFinite(chf))return '';
  var suffix=key==='p90'?'P90':(key==='p10'?'P10':'Median');
  return formatCompactCHFAmount(chf)+' · '+suffix;
}
function fanGoalPillText(label,probPct,estimate){
  var l=String(label==null?'':label).trim()||'Ziel';
  if(!_fanFinite(probPct))return l;
  return l+' · '+(estimate?'~':'')+fmtProbPct(probPct);
}
// CIO-Entscheid (gilt auch fuer #667): kanonisch ist die priorisierte, vom
// Optimizer publizierte Erfolgswahrscheinlichkeit (goal_achievability,
// priority_funded) -- derselbe Wert wie probability_bps im Report. Nur ohne
// diese Evidenz: Simulationswert als Schaetzung ("~82 %"), sonst nur Label.
// Priorisiert, aber ausserhalb des Horizonts: nur Label (0 ist Konvention).
function fanGoalProbability(canonical,simulationPct){
  if(canonical&&canonical.evaluation_scope==='priority_funded'){
    if(canonical.outside_simulation_horizon)return null;
    if(_fanFinite(canonical.probability))return {pct:Math.round(canonical.probability*10000)/100,estimate:false};
  }
  if(_fanFinite(simulationPct))return {pct:simulationPct,estimate:true};
  return null;
}
function fanAboveScaleText(targetChf){
  if(!_fanFinite(targetChf))return '';
  var c=appCurrency();
  return '▲ '+(c?c+' ':'')+formatCompactCHFAmount(targetChf)+' über Skala';
}
function fanRangeSentence(year,p10Chf,p90Chf){
  var y=String(year==null?'':year).trim();
  if(!appCurrency()||!y||!_fanFinite(p10Chf)||!_fanFinite(p90Chf)||p10Chf>p90Chf)return '';
  var lo=formatCompactCHFAmount(p10Chf), hi=formatCompactCHFAmount(p90Chf), MIO=' Mio.';
  var isMio=function(t){return t.length>=MIO.length&&t.slice(-MIO.length)===MIO;};
  var c=appCurrency(),range=(isMio(lo)&&isMio(hi))?(c+' '+lo.slice(0,-MIO.length)+' und '+hi):(c+' '+lo+' und '+c+' '+hi);
  return 'In 8 von 10 Verläufen liegt Ihr Vermögen '+y+' zwischen '+range+(range.slice(-1)==='.'?'':'.');
}
function fanSpreadLabelYs(ys,gap,top,bottom){
  var order=(ys||[]).map(function(y,i){return {y:Number(y),i:i};}).sort(function(a,b){return (a.y-b.y)||(a.i-b.i);});
  var out=order.map(function(o){return o.y;});
  var k;
  for(k=0;k<out.length;k++){out[k]=(k===0)?Math.max(out[k],top):Math.max(out[k],out[k-1]+gap);}
  for(k=out.length-1;k>=0;k--){out[k]=(k===out.length-1)?Math.min(out[k],bottom):Math.min(out[k],out[k+1]-gap);}
  if(out.length&&out[0]<top){var sh=top-out[0];for(k=0;k<out.length;k++)out[k]+=sh;}
  var res=new Array(order.length);
  order.forEach(function(o,idx){res[o.i]=out[idx];});
  return res;
}
// Donut-Zentrum: gleicher Formatter; ohne Beratungsvermoegen ein neutraler
// Leerzustand statt eines Fantasiewerts.
function donutCenterValueHtml(total){
  var t=Number(total||0);
  if(!isFinite(t)||t<=0||!TOTAL_CCY)return '—';
  return TOTAL_CCY+'<br>'+formatCompactCHFAmount(t);
}
function projectionContributionAt(contributionInput,index){
  if(Array.isArray(contributionInput)){
    if(index<contributionInput.length)return Number(contributionInput[index]||0);
    return contributionInput.length?Number(contributionInput[contributionInput.length-1]||0):0;
  }
  return Number(contributionInput||0);
}
function scaleProjectionContribution(contributionInput,factor){
  if(Array.isArray(contributionInput)){
    return contributionInput.map(function(value){return Math.round(Number(value||0)*factor);});
  }
  return Math.round(Number(contributionInput||0)*factor);
}
function projectionValueRappen(principalRappen,annualContributionRappen,returnBps,years){
  var future=Number(principalRappen||0);
  var rate=(Number(returnBps||0)/10000);
  for(var i=0;i<years;i++)future=future*(1+rate)+projectionContributionAt(annualContributionRappen,i);
  return Math.round(future);
}
function buildProjectionSeriesK(startRappen,annualContributionRappen,returnBps,years){
  var values=[];
  for(var i=0;i<=years;i++){
    var val=i===0?Number(startRappen||0):projectionValueRappen(startRappen,annualContributionRappen,returnBps,i);
    values.push(Math.round(val/100000));
  }
  return values;
}
function projectionSeriesCagrBps(seriesRappen){
  var points=Array.isArray(seriesRappen)?seriesRappen:[];
  var years=Math.max(0,points.length-1);
  var start=Number(points[0]||0);
  var end=Number(points[points.length-1]||0);
  if(years<1||start<=0||end<=0)return 0;
  return Math.round((Math.pow(end/start,1/years)-1)*10000);
}
// Sprint 2026-06-09: Berater-Override fuer Projektions-Horizont (Card
// 'Vermoegensentwicklung' im Cashflow-Page). Per Mandat/Client persistiert.
function istHorizonOverrideKey(){
  var cid = currentClientId || '';
  return 'ist-horizon-override-' + String(cid);
}
function loadIstHorizonOverride(){
  try {
    if (!currentClientId) return null;
    var raw = localStorage.getItem(istHorizonOverrideKey());
    if (raw == null || raw === '') return null;
    var n = parseInt(raw, 10);
    if (!isFinite(n) || n < 3 || n > 60) return null;
    return n;
  } catch(e) { return null; }
}
function saveIstHorizonOverride(years){
  try {
    if (!currentClientId) return;
    var key = istHorizonOverrideKey();
    if (years == null || years === '' || !isFinite(Number(years))) {
      localStorage.removeItem(key);
    } else {
      var n = Math.max(3, Math.min(60, Math.round(Number(years))));
      localStorage.setItem(key, String(n));
    }
  } catch(e) { /* ignore quota / private mode */ }
}
// 2026-06-15: Lebenserwartung nach Kunden-Vorgabe = Geburtsjahr + 83 (Mann) /
// + 85 (Frau). Bestimmt den Projektions-/X-Achsen-Horizont aller Verlaufscharts
// (Verzehr UND SOLL/IST-Vergleich), damit die Achse bis ans Lebensende läuft.
function _lifeExpectancyEndYear(){
  if(typeof currentPersona==='undefined'||!currentPersona)return null;
  function endFor(dob,sal){
    var by=parseInt(String(dob||'').slice(0,4),10);
    if(!isFinite(by)||by<1900)return null;
    // Männer (Anrede "Herr") -> +83, sonst (Frau/unbekannt, konservativ) -> +85.
    var isMale=String(sal||'').toLowerCase().indexOf('herr')>=0;
    return by+(isMale?83:85);
  }
  var ends=[];
  var a=endFor(currentPersona.date_of_birth,currentPersona.salutation); if(a)ends.push(a);
  var b=endFor(currentPersona.partner_date_of_birth,currentPersona.partner_salutation); if(b)ends.push(b);
  // Haushalt: längste Lebenserwartung (Verzehr bis beide Personen weg).
  return ends.length?arrMax(ends):null;
}
function _lifeExpectancyHorizonYears(){
  var ey=_lifeExpectancyEndYear();
  if(!ey)return null;
  var yrs=ey-(new Date()).getFullYear()+1; // inkl. Zieljahr
  if(yrs<3)return null;
  return Math.max(3,Math.min(80,yrs));
}
function effectiveCashflowProjectionHorizon(){
  // Berater-Override hat Vorrang; sonst Lebenserwartung (Geburt + 83/85); erst
  // wenn auch das fehlt -> null (Backend leitet aus Stammdaten ab).
  var ov = loadIstHorizonOverride();
  if(ov && ov > 0) return ov;
  var life = _lifeExpectancyHorizonYears();
  return life && life > 0 ? life : null;
}
// Indexierungs-Schalter (2026-07-19, wie Referenzmethodik): globaler Zustand. Default AN
// (= heutiges CF-Verhalten: inflation-linked Cashflows werden aufgezinst).
var cashflowIndexationOn = true;
function cashflowProjectionQuery(){
  // ?horizon_years=<override> nur wenn der Berater einen Override gesetzt hat;
  // sonst leer -> Backend-Ableitung aus Stammdaten greift.
  // ?indexation=false wird angehaengt, wenn der globale Indexierungs-Schalter
  // AUS ist -> Backend rechnet die Projektion nominal (keine Aufzinsung).
  var ov = effectiveCashflowProjectionHorizon();
  var params = [];
  if (ov && ov > 0) params.push('horizon_years=' + ov);
  if (!cashflowIndexationOn) params.push('indexation=false');
  return params.length ? ('?' + params.join('&')) : '';
}
async function applyCashflowIndexation(on){
  // Globaler Master-Schalter: Projektion im Backend neu berechnen (nicht kosmetisch)
  // und alle Projektions-Charts/Tabellen re-rendern. Gilt fuer Einnahmen UND Ausgaben.
  cashflowIndexationOn = !!on;
  var cb = document.getElementById('cf-indexation-toggle');
  if (cb) cb.checked = cashflowIndexationOn;
  if (!currentClientId) return;
  try {
    var projection = await API.get('/clients/' + currentClientId + '/cashflow-projection' + cashflowProjectionQuery());
    currentCashflowProjection = projection && Array.isArray(projection.years)
      ? clientScopedProjection(projection, currentClientId)
      : null;
    try { renderPensionPayoutRows(currentCashflowProjection); } catch(_pp) {}
  } catch(e) {
    // Refetch-Fehler nicht-blockierend; Ansicht bleibt mit alten Daten.
  }
  try {
    updateProjectionChartsFromSimulation(strategyState && strategyState.allocation);
    upgradeFanChartWithMonteCarlo(strategyState && strategyState.allocation);
    // AA-UX-NUMBERS-001: Tabellen-Endwerte am neuen Anzeige-Horizont lesen.
    if (strategyState && strategyState.allocation) renderAaProjectionEndValues(strategyState.allocation);
  } catch(e) { /* defensive */ }
  try { updateHorizonEffectiveLabel(); } catch(e) {}
  try{ var _ovNow=loadIstHorizonOverride(); if(_ovNow&&_ovNow>0)_truncateProjectionChartsTo(_ovNow); }catch(e){}
}
function syncIstHorizonOverrideInput(){
  var ov = loadIstHorizonOverride();
  var el = document.getElementById('cf-horizon-override');
  if (el) el.value = ov ? String(ov) : '';
  var dEl = document.getElementById('cf-horizon-date');
  if (dEl) {
    if (ov) {
      var endY = (new Date()).getFullYear() + Number(ov) - 1;  // inkl. Zieljahr
      dEl.value = endY + '-12-31';
    } else { dEl.value = ''; }
  }
  updateHorizonEffectiveLabel();
  // Horizont-Balken bei den SOLL/IST-Charts synchron halten (gleiche Override-Quelle).
  try{ syncAaHorizonControl(); }catch(e){}
}
function setHorizonInputMode(mode){
  var yEl = document.getElementById('cf-horizon-override');
  var dEl = document.getElementById('cf-horizon-date');
  if (!yEl || !dEl) return;
  if (mode === 'date') { yEl.style.display = 'none'; dEl.style.display = ''; }
  else { dEl.style.display = 'none'; yEl.style.display = ''; }
}
function applyIstHorizonDate(dateStr){
  // Enddatum -> Jahre ab heute (Zieljahr inklusive), dann normaler Override.
  var y = parseInt(String(dateStr || '').slice(0, 4), 10);
  var cur = (new Date()).getFullYear();
  if (!isFinite(y) || y <= cur) { applyIstHorizonOverride(''); return; }
  applyIstHorizonOverride(String(Math.min(60, y - cur + 1)));
}
function resetIstHorizonOverride(){
  var dEl = document.getElementById('cf-horizon-date'); if (dEl) dEl.value = '';
  applyIstHorizonOverride('');  // leer -> Backend leitet aus Stammdaten ab (auto)
}
function updateHorizonEffectiveLabel(){
  var el = document.getElementById('cf-horizon-eff'); if (!el) return;
  var rows = currentCashflowProjection && Array.isArray(currentCashflowProjection.years)
    ? currentCashflowProjection.years : [];
  if (!rows.length) { el.textContent = ''; return; }
  var endY = Number(rows[rows.length - 1] && rows[rows.length - 1].year || 0);
  var yrs = rows.length;  // Anzahl Projektionsjahre (inkl. Startjahr)
  var isAuto = !loadIstHorizonOverride();
  el.textContent = endY ? ('= bis ' + endY + ' (' + yrs + ' J.)' + (isAuto ? ' · auto' : '')) : '';
}
async function applyIstHorizonOverride(yearsRaw){
  // Speichern (oder loeschen wenn leer/auto) + Cashflow-Projection neu laden +
  // alle 3 Projection-Charts re-rendern.
  var trimmed = (yearsRaw == null ? '' : String(yearsRaw).trim());
  if (trimmed === '' || !isFinite(Number(trimmed))) {
    saveIstHorizonOverride(null);
  } else {
    saveIstHorizonOverride(trimmed);
  }
  syncIstHorizonOverrideInput();
  if (!currentClientId) return;
  // Cashflow-Projection mit neuem Horizont nachladen (Override -> Query,
  // sonst Backend-Ableitung aus Stammdaten).
  try {
    var projection = await API.get('/clients/' + currentClientId + '/cashflow-projection' + cashflowProjectionQuery());
    currentCashflowProjection = projection && Array.isArray(projection.years)
      ? clientScopedProjection(projection, currentClientId)
      : null;
    try { renderPensionPayoutRows(currentCashflowProjection); } catch(_pp) {}
  } catch(e) {
    // Refetch-Fehler nicht-blockierend; Charts bleiben dann mit alter Daten.
  }
  // Re-Render Charts (auch ohne neue Simulation - buildCurrentWealthProjection
  // ist deterministisch und respektiert die neue Horizont-Laenge).
  try {
    updateProjectionChartsFromSimulation(strategyState && strategyState.allocation);
    // SOLL-Fächer (P90/Median/P10) ebenfalls auf den neuen Horizont neu zeichnen,
    // sonst bliebe nur die deterministische Linie auf neuer Länge.
    upgradeFanChartWithMonteCarlo(strategyState && strategyState.allocation);
    // AA-UX-NUMBERS-001: Tabellen-Endwerte am neuen Anzeige-Horizont lesen.
    if (strategyState && strategyState.allocation) renderAaProjectionEndValues(strategyState.allocation);
  } catch(e) { /* defensive */ }
  // Effektiv-Label mit der NEU geladenen Projektion aktualisieren (bis Jahr / Jahre).
  updateHorizonEffectiveLabel();
  // Den Horizont-Balken bei den SOLL/IST-Charts mitziehen (gleiche Override-Quelle).
  try{ syncAaHorizonControl(); }catch(e){}
  // GARANTIE: nach allen Re-Renders die Live-Charts hart auf den Horizont kappen,
  // damit die X-Achse dem Override IMMER folgt (auch falls ein Re-Render scheitert).
  try{ var _ovNow=loadIstHorizonOverride(); if(_ovNow&&_ovNow>0)_truncateProjectionChartsTo(_ovNow); }catch(e){}
}

// 2026-06-17: Benutzerfreundlicher Prognose-Horizont DIREKT bei den SOLL/IST-Charts.
// Setzt denselben client-Override wie die Cashflow-Seite (loadIstHorizonOverride) ->
// aendert NUR die Grafik-Laenge (Projektion neu laden + Charts neu zeichnen), NICHT
// die SAA/Renditen. "bis Alter X" und "bis Jahr" rechnen auf Jahre ab heute um.
function _horizonBirthYear(){
  if(typeof currentPersona==='undefined'||!currentPersona)return null;
  var by=parseInt(String(currentPersona.date_of_birth||'').slice(0,4),10);
  if(isFinite(by)&&by>1900)return by;
  var bp=parseInt(String(currentPersona.partner_date_of_birth||'').slice(0,4),10);
  return (isFinite(bp)&&bp>1900)?bp:null;
}
function applyIstHorizonAge(ageRaw){
  // Zielalter -> Endjahr (Geburtsjahr + Alter) -> Jahre ab heute (Zieljahr inkl.).
  var age=parseInt(String(ageRaw==null?'':ageRaw).trim(),10);
  var by=_horizonBirthYear();
  var cur=(new Date()).getFullYear();
  if(!isFinite(age)||!by){ applyIstHorizonOverride(''); return; }
  var endYear=by+age;
  if(endYear<=cur){ applyIstHorizonOverride(''); return; }
  applyIstHorizonOverride(String(Math.min(60,Math.max(3,endYear-cur+1))));
}
function applyAaHorizonEndYear(yearRaw){
  // Zieljahr (Enddatum) -> Jahre ab heute (Zieljahr inkl.).
  var y=parseInt(String(yearRaw==null?'':yearRaw).trim(),10);
  var cur=(new Date()).getFullYear();
  if(!isFinite(y)||y<=cur){ applyIstHorizonOverride(''); return; }
  applyIstHorizonOverride(String(Math.min(60,y-cur+1)));
}
function setAaHorizonMode(mode){
  var a=document.getElementById('aa-horizon-age');
  var d=document.getElementById('aa-horizon-endyear');
  var y=document.getElementById('aa-horizon-years');
  [a,d,y].forEach(function(el){ if(el)el.style.display='none'; });
  if(mode==='age'){ if(a)a.style.display=''; }
  else if(mode==='date'){ if(d)d.style.display=''; }
  else if(mode==='years'){ if(y)y.style.display=''; }
  else { resetIstHorizonOverride(); } // 'auto' -> zurueck auf Lebensende-Ableitung
}
function syncAaHorizonControl(){
  var ov=loadIstHorizonOverride();
  var cur=(new Date()).getFullYear();
  var by=_horizonBirthYear();
  var endY=ov?(cur+Number(ov)-1):null; // Zieljahr inkl.
  var ageEl=document.getElementById('aa-horizon-age');
  var dEl=document.getElementById('aa-horizon-endyear');
  var yrEl=document.getElementById('aa-horizon-years');
  if(yrEl)yrEl.value=ov?String(ov):'';
  if(dEl)dEl.value=endY?String(endY):'';
  if(ageEl)ageEl.value=(endY&&by)?String(endY-by):'';
  var effEl=document.getElementById('aa-horizon-eff');
  if(effEl){
    if(ov){
      var ageTxt=(endY&&by)?(' · Alter '+(endY-by)):'';
      effEl.textContent='= bis '+endY+ageTxt+' ('+ov+' J.)';
    } else {
      var simEnd=typeof hasVisibleStrategyOutputs==='function'&&hasVisibleStrategyOutputs()&&charts&&charts.opt&&charts.opt.data&&(charts.opt.data.labels||[]).slice(-1)[0];
      var life=_lifeExpectancyEndYear();
      effEl.textContent=simEnd?('= auto bis '+projectionEndOfYearText(simEnd)+' (Simulationshorizont)'):(life?('= auto bis '+life+' (Lebensende)'):'= auto');
    }
  }
}
// 2026-06-17 BULLETPROOF: kappt die Live-Projektions-Charts (SOLL/IST/Total) hart auf
// den Horizont (years+1 Punkte) — unabhaengig von updateProjectionChartsFromSimulation /
// syncAaProjectionAxisScales. Garantiert, dass die X-Achse dem Horizont folgt.
function _truncateProjectionChartsTo(years){
  if(!(years&&years>0)||typeof charts==='undefined'||!charts)return;
  var keep=Math.round(Number(years))+1;
  ['opt','aaCurrent','ist'].forEach(function(k){
    var ch=charts[k];
    if(!(ch&&ch.data))return;
    var changed=false;
    if(Array.isArray(ch.data.labels)&&ch.data.labels.length>keep){ ch.data.labels=ch.data.labels.slice(0,keep); changed=true; }
    ((ch.data.datasets)||[]).forEach(function(d){ if(d&&Array.isArray(d.data)&&d.data.length>keep){ d.data=d.data.slice(0,keep); changed=true; } });
    if(changed){ try{ ch.update(); }catch(_e){} }
  });
  // AA-UX-NUMBERS-001: Kennzahlen-Endwerte (Tabelle) synchron mit der Grafik
  // am neuen Horizont lesen -- sonst endet der Faecher z.B. 2036, die Tabelle
  // zeigt aber den Wert am Simulationsende.
  try{ if(typeof strategyState!=='undefined'&&strategyState&&strategyState.allocation)renderAaProjectionEndValues(strategyState.allocation); }catch(_e){}
}
// Expliziter Speichern/Anwenden-Knopf: wendet den aktuell gewaehlten Modus + Wert an
// (mehrfach beliebig wiederholbar). Persistenz + Re-Render passieren in den
// applyIstHorizon*-Funktionen; hier nur Dispatch + kurzes optisches Feedback.
async function saveAaHorizon(){
  // Wert je Modus SYNCHRON berechnen (years = null bedeutet "auto" / kein Override).
  var modeEl=document.getElementById('aa-horizon-mode');
  var mode=(modeEl&&modeEl.value)||'auto';
  var cur=(new Date()).getFullYear();
  var years=null, why='';
  if(mode==='age'){
    var a=parseInt(((document.getElementById('aa-horizon-age')||{}).value)||'',10);
    var by=_horizonBirthYear();
    if(!by){ why='kein Geburtsdatum'; }
    else if(!isFinite(a)){ why='Alter leer'; }
    else { var ey=by+a; if(ey>cur)years=Math.min(60,Math.max(3,ey-cur+1)); else why='Alter liegt in der Vergangenheit'; }
  } else if(mode==='date'){
    var y=parseInt(((document.getElementById('aa-horizon-endyear')||{}).value)||'',10);
    if(!isFinite(y)){ why='Jahr leer'; } else if(y>cur){ years=Math.min(60,y-cur+1); } else { why='Jahr liegt in der Vergangenheit'; }
  } else if(mode==='years'){
    var n=parseInt(((document.getElementById('aa-horizon-years')||{}).value)||'',10);
    if(isFinite(n)){ years=Math.min(60,Math.max(3,n)); } else { why='Jahre leer'; }
  }
  // 1. Override persistieren (oder loeschen bei auto).
  saveIstHorizonOverride(years==null?null:String(years));
  // 2. SOFORT (synchron) kappen — die X-Achse reagiert UNMITTELBAR, voellig unabhaengig
  //    vom async Backend-Reload. (Vorheriger Bug: wir warteten auf applyIstHorizonOverride;
  //    war der Call langsam/haengend, lief die Kappung nie.)
  var optBefore=(charts&&charts.opt&&charts.opt.data&&charts.opt.data.labels)?charts.opt.data.labels.length:-1;
  if(years!=null)_truncateProjectionChartsTo(years);
  var optAfter=(charts&&charts.opt&&charts.opt.data&&charts.opt.data.labels)?charts.opt.data.labels.length:-1;
  // 3. Async HINTERHER: Cashflow-Projektion neu laden + Re-Render (respektiert den Override)
  //    und danach nochmal kappen (belt-and-suspenders). NICHT erwartet -> blockiert nie.
  try{
    Promise.resolve(applyIstHorizonOverride(years==null?'':String(years))).then(function(){
      if(years!=null){ _truncateProjectionChartsTo(years); }
      else { try{ syncAaHorizonControl(); }catch(_){ } }
    }).catch(function(){});
  }catch(e){}
  // 4. Diagnose im Effektiv-Label.
  var eff=document.getElementById('aa-horizon-eff');
  if(eff){
    if(years==null&&mode!=='auto'){ eff.textContent='⚠ '+(why||'kein Wert')+' — auto'; eff.style.color='#b45309'; }
    else { eff.textContent=(years==null?'auto (Lebensende)':('bis '+(cur+years-1)+' · '+years+' J.'))+'  [x:'+optBefore+'→'+optAfter+']'; eff.style.color='#15803d'; }
  }
}

function projectionHorizonYears(result,preferredYears){
  if(preferredYears!=null&&preferredYears!==''&&isFinite(Number(preferredYears)))return Math.max(1,Number(preferredYears));
  // Berater-Override hat Vorrang vor Simulation (Sprint 2026-06-09).
  var override = loadIstHorizonOverride();
  if (override && override > 0) return override;
  var sim=simulationPayload(result);
  if(sim&&Array.isArray(sim.year_labels)&&sim.year_labels.length>1)return sim.year_labels.length-1;
  // IST-Ansicht: die aus den Stammdaten (bis Lebensende) abgeleitete Cashflow-
  // Projektion bestimmt den Horizont, damit der Vermoegensverzehr nach der
  // Pensionierung sichtbar ist (vorher: currentMandateHorizonRange = Anlage-
  // horizont/Pensionierung -> Chart wurde zu frueh abgeschnitten).
  var cfProj=(typeof activeClientCashflowProjection==='function')?activeClientCashflowProjection():null;
  if(cfProj&&Array.isArray(cfProj.years)&&cfProj.years.length>1)return cfProj.years.length;
  var range=currentMandateHorizonRange();
  if(range&&range.years)return Math.max(1,range.years);
  var contributionSeries=result&&Array.isArray(result.cashflow_projection_series_rappen)?result.cashflow_projection_series_rappen:[];
  if(contributionSeries.length)return contributionSeries.length;
  return 10;
}
function projectionYearLabels(result,years,preferredLabels){
  if(Array.isArray(preferredLabels)&&preferredLabels.length===years+1)return preferredLabels.map(function(label){return String(label);});
  var sim=simulationPayload(result);
  if(sim&&Array.isArray(sim.year_labels)&&sim.year_labels.length===years+1)return sim.year_labels.map(function(label){return String(label);});
  var startYear=(new Date()).getFullYear();
  return Array.from({length:years+1},function(_,idx){return String(startYear+idx);});
}
// Referenz-Paritaet (2026-06-12): Alters-Achse + Ziel-Marker auf der IST-Kurve.
// Mehrzeiliges x-Tick-Label: [Jahr, Alter Hauptperson, Alter Partner/in].
function projectionAgeAxisLabel(yearLabel){
  var year=parseInt(String(yearLabel),10);
  if(!isFinite(year))return String(yearLabel);
  var lines=[String(year)];
  var p=(typeof currentPersona!=='undefined')?currentPersona:null;
  var ageAt=function(dob){
    if(!dob)return null;
    var by=parseInt(String(dob).slice(0,4),10);
    if(!isFinite(by))return null;
    var a=year-by;
    return (a>=0&&a<=120)?a:null;
  };
  if(p){
    var am=ageAt(p.date_of_birth);
    var ap=ageAt(p.partner_date_of_birth);
    if(am!=null)lines.push(am+' J.');
    if(ap!=null)lines.push(ap+' J.');
  }
  return lines.length>1?lines:String(year);
}
function goalTargetYearForTimeline(goal){
  if(!goal)return null;
  var d=goal.target_date||goal.targetDate||goal.start_date;
  if(d){var y=parseInt(String(d).slice(0,4),10);if(isFinite(y)&&y>1900)return y;}
  var yrs=parseInt(goal.horizon_years!=null?goal.horizon_years:goal.horizon,10);
  if(isFinite(yrs))return (new Date()).getFullYear()+yrs;
  return null;
}
function buildGoalTimelineMarkers(labels){
  if(!Array.isArray(labels)||!labels.length)return [];
  var goals=(typeof currentGoals!=='undefined'&&Array.isArray(currentGoals))?currentGoals:[];
  if(!goals.length)return [];
  var firstYear=parseInt(String(labels[0]),10);
  var lastYear=parseInt(String(labels[labels.length-1]),10);
  if(!isFinite(firstYear))return [];
  var markers=[];
  goals.forEach(function(g){
    if(!g)return;
    if(Object.prototype.hasOwnProperty.call(g,'is_active')&&g.is_active===0)return;
    // Renditeziele (Wunsch-Rendite p.a.) sind KEINE datierten Vermoegens-
    // ereignisse -> kein sinnvoller Jahres-Marker auf der Reinvermoegenskurve.
    // Nur datierte Bedarfsziele (Vermoegensziel/Einmalige_Ausgabe/Pension) markieren.
    if(String(g.goal_type||'')==='Renditeziel')return;
    var ty=goalTargetYearForTimeline(g);
    if(ty==null)return;
    if(ty<firstYear||(isFinite(lastYear)&&ty>lastYear))return;
    var idx=labels.indexOf(String(ty));
    if(idx<0)idx=ty-firstYear;
    if(idx<0||idx>=labels.length)return;
    var nm=String(g.label||g.goal_type||'Ziel');
    markers.push({index:idx,year:ty,label:nm,shortLabel:nm.length>16?(nm.slice(0,15)+'…'):nm});
  });
  return markers;
}
function refreshIstGoalMarkers(){
  try{
    if(!charts||!charts.ist||!charts.ist.data)return;
    var labels=charts.ist.data.labels||[];
    // Ziel-Marker (blau) + Vermoegenszufluss-Marker (gruen, Roadmap #54).
    charts.ist.$goalMarkers=buildGoalTimelineMarkers(labels).concat(buildWealthInflowMarkers(labels));
  }catch(e){/* defensiv */}
}
function currentRecurringNetCashflowRappen(result){
  if(result&&result.recurring_net_cashflow_rappen!=null)return Number(result.recurring_net_cashflow_rappen||0);
  return summaryRecurringNetCashflowRappen(activeClientCashflowSummary());
}
function currentCapitalNetCashflowRappen(result){
  if(result&&result.capital_net_cashflow_rappen!=null)return Number(result.capital_net_cashflow_rappen||0);
  return summaryCapitalNetCashflowRappen(activeClientCashflowSummary());
}
function currentAnnualNetCashflowRappen(result){
  if(result&&result.annual_net_cashflow_rappen!=null)return Number(result.annual_net_cashflow_rappen||0);
  if(currentCashflowSummary&&currentCashflowSummary.surplus_rappen!=null)return Number(currentCashflowSummary.surplus_rappen||0);
  return currentRecurringNetCashflowRappen(result)+currentCapitalNetCashflowRappen(result);
}
// G7 N4: Engine-Feld vorhanden -> Artefakt-Waehrung, sonst Cashflow-Summary (deren Waehrung).
function resultCashflowCurrency(result,field){return result&&result[field]!=null?appCurrency():cashflowSummaryCurrency();}
function currentRecurringCashflowDisplayText(result){
  return formatSignedRappen(currentRecurringNetCashflowRappen(result),resultCashflowCurrency(result,'recurring_net_cashflow_rappen'));
}
function currentCapitalCashflowDisplayText(result){
  var capitalNet=currentCapitalNetCashflowRappen(result);
  if(!capitalNet)return 'keine';
  return formatSignedRappen(capitalNet,resultCashflowCurrency(result,'capital_net_cashflow_rappen'));
}
function currentTotalCashflowDisplayText(result){
  return formatSignedRappen(currentAnnualNetCashflowRappen(result),resultCashflowCurrency(result,'annual_net_cashflow_rappen'));
}
function currentRiskStorageState(result){
  var saved=riskBelongsToMandate(result,getActiveMandateId());
  return {
    saved:saved,
    label:saved?'Gespeichert':'Nicht gespeichert',
    message:saved
      ? 'Dieses Mandat hat ein aktuelles gespeichertes Risikoprofil. Die Strategie darf deshalb berechnet werden.'
      : 'Ohne aktuelles gespeichertes Risikoprofil bleibt die Strategie gesperrt.',
    subtext:saved?'Strategie-Gate offen':'Strategie-Gate gesperrt',
    tone:saved?'var(--pos)':'var(--warn)'
  };
}
function currentLinearContributionSeriesRappen(result,years,labels){
  return resultCashflowProjectionSeriesRappen(result,years,labels);
}
function currentMixExpectedReturnBps(result){
  var assumptions=Array.isArray(result&&result.asset_class_assumptions)?result.asset_class_assumptions:[];
  var weighted=0;
  var totalWeight=0;
  assumptions.forEach(function(item){
    var weight=Number(item&&item.current_weight_bps||0);
    var expectedReturn=Number(item&&item.expected_return_bps||0);
    if(!isFinite(weight)||!isFinite(expectedReturn)||weight<=0)return;
    weighted+=weight*expectedReturn;
    totalWeight+=weight;
  });
  if(totalWeight>0)return Math.round(weighted/totalWeight);
  var sim=simulationPayload(result);
  var currentSeries=sim&&Array.isArray(sim.current_mix_series_rappen)?sim.current_mix_series_rappen:[];
  if(currentSeries.length>=2){
    var start=Number(currentSeries[0]||0);
    var next=Number(currentSeries[1]||0);
    var firstCashflow=Array.isArray(result&&result.cashflow_projection_series_rappen)&&result.cashflow_projection_series_rappen.length
      ? Number(result.cashflow_projection_series_rappen[0]||0)
      : currentAnnualNetCashflowRappen(result);
    if(start>0)return Math.round((((next-firstCashflow)-start)/start)*10000);
  }
  return Number(result&&result.expected_return_bps||0);
}
function buildBaselineProjectionFromInputs(startRappen,cashflowSeriesRappen,expectedReturnBps,preferredLabels){
  var flows=(Array.isArray(cashflowSeriesRappen)?cashflowSeriesRappen:[]).map(function(value){return Number(value||0);});
  var years=flows.length;
  var labels=projectionYearLabels(null,years,preferredLabels);
  var invested=Math.max(0,Math.round(Number(startRappen||0)));
  var cashReserve=0;
  var rate=Number(expectedReturnBps||0)/10000;
  var seriesRappen=[invested];
  for(var idx=0;idx<years;idx++){
    invested=Math.round(Math.max(0,invested)*(1+rate));
    var flow=Number(flows[idx]||0);
    if(flow>=0){
      // Positive savings: reinvest mid-year (half-year convention)
      invested=Math.round(invested+flow*(1+rate/2));
    } else {
      cashReserve+=flow;
      if(cashReserve<0){
        invested=Math.max(0,invested+cashReserve);
        cashReserve=0;
      }
    }
    seriesRappen.push(Math.max(0,Math.round(invested)));
  }
  return {
    years:years,
    labels:labels,
    expectedReturnBps:Number(expectedReturnBps||0),
    seriesRappen:seriesRappen,
    seriesK:seriesRappen.map(function(value){return Math.round(value/100000);}),
    projectedRappen:Number(seriesRappen[seriesRappen.length-1]||0),
    cagrBps:projectionSeriesCagrBps(seriesRappen)
  };
}

function buildBaselineProjectionFromComponentSeries(startRappen,componentSeries,expectedReturnBps,preferredLabels,sockelOpts){
  var rows=(Array.isArray(componentSeries)?componentSeries:[]).map(function(item){
    return {
      recurringNetRappen:Number(item&&item.recurringNetRappen||0),
      capitalNetRappen:Number(item&&item.capitalNetRappen||0),
      netCashflowRappen:Number(item&&item.netCashflowRappen||0)
    };
  });
  var years=rows.length;
  var labels=projectionYearLabels(null,years,preferredLabels);
  var total0=Math.max(0,Math.round(Number(startRappen||0)));
  // Sockel-Modell: der Sockel (Immobilien, abzgl. Hypothek) bleibt als Boden und (Details: Git-Historie)
  var hasMortgageSeries=Array.isArray(sockelOpts&&sockelOpts.mortgageLiabilityYearSeriesRappen)
    &&Array.isArray(sockelOpts&&sockelOpts.mortgagePledgedYearSeriesRappen);
  var sockelGross=hasMortgageSeries
    ? Math.max(0,Math.round(Number(sockelOpts.sockelGrossRappen||0)))
    : null;
  var sockel=hasMortgageSeries
    ? Math.max(0,sockelGross
        -Number(sockelOpts.mortgageLiabilityYearSeriesRappen[0]||0)
        +Number(sockelOpts.mortgagePledgedYearSeriesRappen[0]||0))
    : Math.max(0,Math.min(total0,Math.round(Number(sockelOpts&&sockelOpts.sockelRappen||0))));
  var sockelRate=Number(sockelOpts&&sockelOpts.sockelIndexBps||0)/10000;
  // Rendite des verzehrbaren Teils: bevorzugt die finanz-spezifische Rendite,
  // sonst die Gesamt-Rendite (Backwards-Compat ohne Sockel).
  var rate=Number((sockelOpts&&sockelOpts.consumableReturnBps!=null?sockelOpts.consumableReturnBps:expectedReturnBps)||0)/10000;
  var consumable=Math.max(0,total0-sockel);
  var consumableStart0=consumable;
  var depletionIndex=-1;  // Jahr, in dem das verzehrbare Finanzvermoegen erschoepft ist
  var seriesRappen=[Math.max(0,Math.round(consumable+sockel))];
  for(var idx=0;idx<years;idx++){
    var recurringNet=Number(rows[idx]&&rows[idx].recurringNetRappen||0);
    var capitalNet=Number(rows[idx]&&rows[idx].capitalNetRappen||0);
    // verzehrbares Finanzvermoegen: Rendite, dann Netto-Cashflow (Konsum zehrt ab)
    consumable=Math.round(Math.max(0,consumable)*(1+rate));
    consumable=Math.max(0,Math.round(consumable+recurringNet+capitalNet));
    if(hasMortgageSeries){
      // Immobilie waechst brutto (indexiert); Schuld/Pledged folgen der
      // jahresabhaengigen Tilgungsformel, unabhaengig vom Immobilien-Index.
      var yearIndex=idx+1;
      sockelGross=Math.max(0,Math.round(sockelGross*(1+sockelRate)));
      var liabilityThisYear=Number(sockelOpts.mortgageLiabilityYearSeriesRappen[yearIndex]!=null
        ?sockelOpts.mortgageLiabilityYearSeriesRappen[yearIndex]
        :sockelOpts.mortgageLiabilityYearSeriesRappen[sockelOpts.mortgageLiabilityYearSeriesRappen.length-1]||0);
      var pledgedThisYear=Number(sockelOpts.mortgagePledgedYearSeriesRappen[yearIndex]!=null
        ?sockelOpts.mortgagePledgedYearSeriesRappen[yearIndex]
        :sockelOpts.mortgagePledgedYearSeriesRappen[sockelOpts.mortgagePledgedYearSeriesRappen.length-1]||0);
      sockel=Math.max(0,sockelGross-liabilityThisYear+pledgedThisYear);
    }else{
      // Sockel bleibt (optional indexiert) — nicht verzehrt (Backwards-Compat).
      sockel=Math.max(0,Math.round(sockel*(1+sockelRate)));
    }
    // Erschoepfungspunkt: Finanzvermoegen erstmals auf 0 -> Kurve schlaegt auf
    // dem Sockel (Immobilie) bzw. 0 auf; Marker fuer den Berater.
    if(depletionIndex<0&&consumableStart0>0&&consumable<=0){depletionIndex=idx+1;}
    seriesRappen.push(Math.max(0,Math.round(consumable+sockel)));
  }
  return {
    years:years,
    labels:labels,
    expectedReturnBps:Number(expectedReturnBps||0),
    seriesRappen:seriesRappen,
    seriesK:seriesRappen.map(function(value){return Math.round(value/100000);}),
    projectedRappen:Number(seriesRappen[seriesRappen.length-1]||0),
    cagrBps:projectionSeriesCagrBps(seriesRappen),
    sockelRappen:sockel,
    depletionIndex:depletionIndex,
    depletionLabel:depletionIndex>=0&&labels[depletionIndex]!=null?String(labels[depletionIndex]):null,
    depletionAtSockel:depletionIndex>=0&&sockel>0
  };
}
// Setzt einen Verzehr-Marker (roter Punkt) auf den IST-Pfad an dem Jahr, in dem
// das verzehrbare Finanzvermoegen erschoepft ist (Kurve schlaegt auf Sockel/0 auf).
function applyDepletionMarkerToDataset(dataset,projection){
  if(!dataset||!dataset.data)return;
  var n=dataset.data.length;
  var di=projection&&projection.depletionIndex!=null?Number(projection.depletionIndex):-1;
  if(di<0||di>=n){
    dataset.pointRadius=0;dataset.pointHoverRadius=4;
    dataset.__depletionIndex=-1;dataset.__depletionLabel=null;return;
  }
  var radii=[],colors=[];
  for(var i=0;i<n;i++){radii.push(i===di?5:0);colors.push(i===di?'#b91c1c':'rgba(146,64,14,0.9)');}
  dataset.pointRadius=radii;
  dataset.pointBackgroundColor=colors;
  dataset.pointBorderColor='#fff';
  dataset.pointBorderWidth=1.5;
  dataset.pointHoverRadius=7;
  dataset.__depletionIndex=di;
  dataset.__depletionLabel=projection.depletionLabel||null;
  dataset.__depletionAtSockel=!!projection.depletionAtSockel;
}
function buildCurrentBaselineProjection(result,preferredYears,preferredLabels){
  var years=projectionHorizonYears(result,preferredYears);
  var labels=projectionYearLabels(result,years,preferredLabels);
  var componentSeries=resultCashflowProjectionComponentSeries(result,years,labels);
  var expectedReturnBps=currentMixExpectedReturnBps(result);
  var projection=buildBaselineProjectionFromComponentSeries(
    Number(result&&result.advisory_wealth_rappen||0),
    componentSeries,
    expectedReturnBps,
    labels
  );
  projection.recurringNetCashflowRappen=currentRecurringNetCashflowRappen(result);
  projection.capitalNetCashflowRappen=currentCapitalNetCashflowRappen(result);
  projection.annualNetCashflowRappen=currentAnnualNetCashflowRappen(result);
  projection.netCashflowSeriesRappen=componentSeries.map(function(item){return Number(item&&item.netCashflowRappen||0);});
  projection.cashflowComponentSeries=componentSeries.slice();
  projection.expectedReturnBps=expectedReturnBps;
  // G7 N4: Start = Allokations-Beratungsvermoegen (Artefakt-Waehrung); Cashflows aus dem
  // Engine-Ergebnis, sonst aus der Cashflow-Summary (deren Waehrung) -> nur bei Gleichheit eindeutig.
  projection.currency=(result&&result.recurring_net_cashflow_rappen!=null)||!(projection.recurringNetCashflowRappen||projection.capitalNetCashflowRappen)
    ? appCurrency() : sameCcy(appCurrency(),cashflowSummaryCurrency());
  return projection;
}
function buildImprovedTotalProjectionFromStrategy(result,preferredYears,preferredLabels){
  var totalProjection=buildCurrentWealthProjection('total',preferredYears,preferredLabels);
  var advisoryProjection=buildCurrentBaselineProjection(result,preferredYears,preferredLabels);
  var sim=simulationPayload(result);
  var targetSeries=sim&&Array.isArray(sim.target_mix_series_rappen)
    ? sim.target_mix_series_rappen.map(function(value){return Number(value||0);})
    : advisoryProjection.seriesRappen.slice();
  var length=Math.min(
    Array.isArray(totalProjection.seriesRappen)?totalProjection.seriesRappen.length:0,
    Array.isArray(advisoryProjection.seriesRappen)?advisoryProjection.seriesRappen.length:0,
    Array.isArray(targetSeries)?targetSeries.length:0
  );
  if(length<1)return totalProjection;
  var improvedSeries=[];
  for(var idx=0;idx<length;idx++){
    var totalValue=Number(totalProjection.seriesRappen[idx]||0);
    var advisoryCurrent=Number(advisoryProjection.seriesRappen[idx]||0);
    var advisoryTarget=Number(targetSeries[idx]||0);
    improvedSeries.push(Math.max(0,Math.round(totalValue+(advisoryTarget-advisoryCurrent))));
  }
  return {
    years:Math.max(0,length-1),
    labels:(totalProjection.labels||[]).slice(0,length),
    seriesRappen:improvedSeries,
    seriesK:improvedSeries.map(function(value){return Math.round(Number(value||0)/100000);}),
    projectedRappen:Number(improvedSeries[length-1]||0),
    cagrBps:projectionSeriesCagrBps(improvedSeries),
    annualNetCashflowRappen:Number(totalProjection.annualNetCashflowRappen||0),
    expectedReturnBps:Number(totalProjection.expectedReturnBps||0),
    currency:sameCcy(totalProjection.currency,advisoryProjection.currency)  // G7 N4
  };
}
function simulationPayload(result){
  return result&&result.simulation&&Array.isArray(result.simulation.target_mix_series_rappen)?result.simulation:null;
}
function monteCarloPayload(result){
  return result&&result.monte_carlo&&Array.isArray(result.monte_carlo.target_p50_series_rappen)?result.monte_carlo:null;
}
function liveRebalancingPayload(result){
  return result&&result.live_rebalancing&&Array.isArray(result.live_rebalancing.bucket_drifts)?result.live_rebalancing:null;
}
function simulationSeriesK(series){
  return (Array.isArray(series)?series:[]).map(function(value){
    return Math.round(Number(value||0)/100000);
  });
}
function simulationTerminalRappen(result,key,fallbackYears){
  var sim=simulationPayload(result);
  var series=sim&&Array.isArray(sim[key])?sim[key]:null;
  if(series&&series.length)return Number(series[series.length-1]||0);
  return projectionValueRappen(
    result&&result.advisory_wealth_rappen,
    result&&((result.cashflow_projection_series_rappen)||result.annual_net_cashflow_rappen),
    result&&result.expected_return_bps,
    fallbackYears||7
  );
}
function strategyMedianProjectionRappen(result){var mc=monteCarloPayload(result);var series=mc&&Array.isArray(mc.target_p50_series_rappen)?mc.target_p50_series_rappen:null;if(series&&series.length){var last=Number(series[series.length-1]||0);return last?last+Math.round(aaReserveSockelRappen(result,mc)):0;}return simulationTerminalRappen(result,'target_mix_series_rappen',7);} // Live-Test 2026-11 M8: eine Quelle fuer "Prognose" = MC-Median inkl. Reserve-Sockel (wie Faecher und PDF)
function updateAllocationProjectionComparison(config){
  var currentProjectedRappen=Number(config&&config.currentProjectedRappen||0);
  var targetProjectedRappen=Number(config&&config.targetProjectedRappen||0);
  var currentRecurringNetCashflowRappen=Number(config&&config.currentRecurringNetCashflowRappen!=null?config.currentRecurringNetCashflowRappen:config&&config.currentAnnualNetCashflowRappen||0);
  var currentCapitalNetCashflowRappen=Number(config&&config.currentCapitalNetCashflowRappen||0);
  var currentAnnualNetCashflowRappen=Number(config&&config.currentAnnualNetCashflowRappen||0);
  var currentMixReturnBps=Number(config&&config.currentMixReturnBps||0);
  var targetCagrBps=Number(config&&config.targetCagrBps||0);
  var horizonLabel=String(config&&config.horizonLabel||'Horizontende');
  var deltaChf=(targetProjectedRappen-currentProjectedRappen)/100;
  var curCcy=ccyOf(config&&config.currentCurrency),tgtCcy=ccyOf(config&&config.targetCurrency);  // G7 N4
  setText('aa-proj-current-wealth',formatCompactCHF(currentProjectedRappen/100,curCcy));
  setText('aa-proj-target-wealth',formatCompactCHF(targetProjectedRappen/100,tgtCcy));
  setText('aa-proj-current-metric',fmtPct((currentMixReturnBps||0),1));
  setText('aa-proj-target-metric',fmtPct((targetCagrBps||0),1));
  setText('aa-proj-current-sub','Beratungsvermögen heute im aktuellen Mix mit '+fmtPct((currentMixReturnBps||0),1)+' p.a.; Netto-Cashflow '+formatSignedRappen(currentAnnualNetCashflowRappen,curCcy)+' additiv bis '+horizonLabel);
  setText('aa-proj-target-sub','Soll-Allokation für das Beratungsvermögen inkl. Rebalancing und Transaktionskosten bis '+horizonLabel);
  setText('aa-proj-current-sub','Beratungsvermögen heute im aktuellen Mix mit '+fmtPct((currentMixReturnBps||0),1)+' p.a.; '+projectionCashflowNarrative(currentRecurringNetCashflowRappen,currentCapitalNetCashflowRappen,horizonLabel,curCcy));
  var deltaEl=document.getElementById('aa-proj-compare-delta');
  if(deltaEl){
    deltaEl.textContent='Vergleich bis '+horizonLabel+': '+formatSignedRappen(targetProjectedRappen-currentProjectedRappen,sameCcy(curCcy,tgtCcy))+' Mehrwert durch zielbasiertes Investieren nach Rebalancing-Kosten.';
    deltaEl.style.color=deltaChf>=0?'var(--pos)':'var(--warn)';
    deltaEl.style.background=deltaChf>=0?'rgba(22,101,52,0.05)':'rgba(146,64,14,0.07)';
    deltaEl.style.borderColor=deltaChf>=0?'rgba(22,101,52,0.14)':'rgba(146,64,14,0.14)';
  }
}
function projectionChartValues(chart){
  if(!(chart&&chart.data&&Array.isArray(chart.data.datasets)))return [];
  var values=[];
  chart.data.datasets.forEach(function(dataset){
    (Array.isArray(dataset&&dataset.data)?dataset.data:[]).forEach(function(value){
      var num=Number(value);
      if(isFinite(num))values.push(num);
    });
  });
  return values;
}
function projectionAxisDomain(values,edgePaddingShare){
  var finite=(Array.isArray(values)?values:[]).map(Number).filter(function(value){return isFinite(value);});
  if(!finite.length)return null;
  var minValue=arrMin(finite);
  var maxValue=arrMax(finite);
  var spread=maxValue-minValue;
  if(spread<=0){
    spread=Math.max(1,Math.abs(maxValue)*0.10);
    minValue-=spread/2;
    maxValue+=spread/2;
  }
  var share=Math.max(0,Math.min(0.45,Number(edgePaddingShare==null?0.25:edgePaddingShare)));
  var padding=spread*share/Math.max(0.10,1-(2*share));
  var paddedMin=minValue-padding;
  var paddedMax=maxValue+padding;
  if(minValue>=0&&paddedMin<0){
    paddedMin=0;
    paddedMax=Math.max(paddedMax,paddedMin+(spread/Math.max(0.10,1-(2*share))));
  }
  return {
    min:Math.floor(paddedMin/50)*50,
    max:Math.ceil(paddedMax/50)*50
  };
}
function syncIstProjectionAxisScale(){
  if(!(charts&&charts.ist&&charts.ist.options&&charts.ist.options.scales&&charts.ist.options.scales.y))return;
  var yScale=charts.ist.options.scales.y;
  // 2026-06-12: Padding eng an die echten Werte (vorher 0.25 -> ~0.5*Spread je
  // Seite, die Kurve fuellte nur ~50% der Hoehe und sah platt aus). 0.06 ->
  // ~7% Rand, die Vermoegenskurve fuellt die Grafik, der Verzehr wird sichtbar.
  var domain=projectionAxisDomain(projectionChartValues(charts.ist),0.06);
  if(!domain){
    delete yScale.min;
    delete yScale.max;
    return;
  }
  yScale.min=domain.min;
  yScale.max=domain.max;
}
// 2026-06-15: gemeinsame Achsen-Konfiguration für SOLL/IST. Bei sehr steiler
// Kurve (Wachstum >=4x, alle Werte > 0) logarithmisch (flacht ab, IST bleibt
// sichtbar), sonst linear mit Padding. IMMER für beide Panels identisch genutzt.
function _projAxisConfig(minValue, maxValue){
  // 2026-06-15: BEWUSST IMMER LINEAR. Eine logarithmische Y-Achse ist technisch
  // korrekt für steile Kurven, aber für Kunden schwer lesbar (gleiche Pixel-
  // Distanz = unterschiedliche CHF-Beträge). Stattdessen: ehrliche lineare CHF-
  // Achse mit etwas Polster; beide Panels teilen dieselbe Skala (Vergleichbarkeit).
  var mn=Number(minValue), mx=Number(maxValue);
  if(!isFinite(mn)||!isFinite(mx)) return {type:'linear', min:undefined, max:undefined};
  var spread=Math.max(1, mx-mn);
  return {type:'linear', min:Math.max(0, Math.floor((mn-spread*0.08)/50)*50), max:Math.ceil((mx+spread*0.08)/50)*50};
}
function chartUpdateSettled(ch){if(!ch)return;try{if(typeof ch.stop==='function')ch.stop();}catch(e){}ch.update('none');} // Live-Test 2026-11 H5: Chart.js 4.4 bricht bei update('none') eine laufende Animation nicht ab -> Punkte endeten auf der alten Skala
function syncAaProjectionAxisScales(){
  if(!charts||!charts.opt||!charts.aaCurrent)return;
  // 2026-06-14: SOLL (charts.opt) und IST (charts.aaCurrent) MÜSSEN identische
  // X- UND Y-Achsen haben, sonst ist der Vergleich wertlos. Vorher wurden zwar
  // gemeinsame y-min/max gesetzt, die Charts danach aber NICHT neu gerendert ->
  // Achsen blieben unterschiedlich. Jetzt: gemeinsame Skala berechnen, X-Labels
  // angleichen und BEIDE Charts neu zeichnen.
  // (a) gemeinsame X-Achse: das längere Label-Set gewinnt, beide übernehmen es.
  var lblO=(charts.opt.data&&charts.opt.data.labels)||[];
  var lblA=(charts.aaCurrent.data&&charts.aaCurrent.data.labels)||[];
  var sharedLabels=((lblA.length>=lblO.length)?lblA:lblO).slice();
  // 2026-06-17: Berater-Horizont-Override begrenzt die gemeinsame X-Achse HART.
  // Diese Funktion ist die autoritative Stelle fuer die geteilte X-Achse (wird am
  // Ende beider Render-Pfade aufgerufen) — ohne diese Begrenzung wuerde sie die
  // Achse gleich wieder auf die laengste Datenreihe (voller SOLL-Pfad) aufblasen.
  var _hov=(typeof loadIstHorizonOverride==='function')?loadIstHorizonOverride():null;
  var _hcap=(_hov&&_hov>0)?(Number(_hov)+1):null;
  // 2026-06-15 FIX: Labels mind. so lang wie die längste Datenreihe beider Charts
  // (sonst endet die X-Achse vor der Kurve) — aber NIE laenger als der Override.
  var _ml=sharedLabels.length;
  [charts.opt,charts.aaCurrent].forEach(function(ch){
    ((ch.data&&ch.data.datasets)||[]).forEach(function(d){if(Array.isArray(d.data))_ml=Math.max(_ml,d.data.length);});
  });
  if(_hcap)_ml=Math.min(_ml,_hcap);
  if(sharedLabels.length<_ml){
    var _ly=parseInt(String(sharedLabels[sharedLabels.length-1]||'').slice(0,4),10);
    if(!isFinite(_ly)) _ly=(new Date().getFullYear())+sharedLabels.length-1;
    while(sharedLabels.length<_ml){ _ly+=1; sharedLabels.push(String(_ly)); }
  }
  if(_hcap&&sharedLabels.length>_hcap)sharedLabels=sharedLabels.slice(0,_hcap);
  if(sharedLabels&&sharedLabels.length){
    if(charts.opt.data)charts.opt.data.labels=sharedLabels.slice();
    if(charts.aaCurrent.data)charts.aaCurrent.data.labels=sharedLabels.slice();
    // Datenreihen ebenfalls auf die Achsenlaenge kappen, damit der naechste Sync sie
    // nicht wieder als "laengste Datenreihe" verwendet und die Achse aufblaest.
    if(_hcap){
      [charts.opt,charts.aaCurrent].forEach(function(ch){
        ((ch.data&&ch.data.datasets)||[]).forEach(function(d){ if(Array.isArray(d.data)&&d.data.length>_hcap)d.data=d.data.slice(0,_hcap); });
      });
    }
  }
  // (b) gemeinsame Y-Achse aus den Werten BEIDER Charts. Immer LINEAR (kunden-
  // freundlich, siehe _projAxisConfig). Beide Panels bekommen IMMER dieselbe
  // Achse (Typ + Bereich), damit SOLL und IST direkt vergleichbar sind.
  var values=projectionChartValues(charts.opt).concat(projectionChartValues(charts.aaCurrent));
  // AA-UX-HONEST-FAN-001: Zielwerte bis 2x Faecher-Maximum erweitern die Skala
  // (wie GOAL_SCALE_CAP im Report); hoehere Ziele bekommen den Randmarker
  // "▲ Zielwert über Skala" statt den Faecher zur Linie zu stauchen.
  if(values.length&&Array.isArray(charts.opt.$fanGoals)){
    var _fanMax=arrMax(values);
    charts.opt.$fanGoals.forEach(function(g){var v=Number(g&&g.valueK);if(isFinite(v)&&v>0&&v<=_fanMax*2)values.push(v);});
  }
  if(values.length){
    var minValue=arrMin( values);
    var maxValue=arrMax( values);
    var cfg=_projAxisConfig(minValue, maxValue);
    [charts.opt,charts.aaCurrent].forEach(function(ch){
      if(ch.options&&ch.options.scales&&ch.options.scales.y){
        ch.options.scales.y.type=cfg.type;
        ch.options.scales.y.min=cfg.min;
        ch.options.scales.y.max=cfg.max;
      }
    });
  }else{
    // E2E3-10: ohne Werte keine Skala des vorherigen Kunden stehen lassen.
    [charts.opt,charts.aaCurrent].forEach(function(ch){
      if(ch.options&&ch.options.scales&&ch.options.scales.y){ch.options.scales.y.min=undefined;ch.options.scales.y.max=undefined;}
    });
  }
  // (c) beide neu zeichnen, damit die angeglichenen Achsen WIRKLICH sichtbar sind.
  try{ chartUpdateSettled(charts.opt); }catch(e){} try{ chartUpdateSettled(charts.aaCurrent); }catch(e){}
  // AA-UX-HONEST-FAN-001: Klartext-Satz folgt jedem Neuaufbau der Faecher.
  if(typeof renderAaFanRangeSentence==='function')renderAaFanRangeSentence();
}
function updateProjectionChartsFromSimulation(result){
  // Bugfix 2026-05-09: kein early-return mehr ohne simulation. Die Current-
  // Pfade (charts.ist, charts.aaCurrent) sind deterministisch und muessen
  // bei jedem applyAllocationEngineResult-Aufruf neu gesetzt werden, sonst
  // bleiben nach Mandant-Wechsel alte Daten vom vorigen Klienten haengen.
  // Nur charts.opt (target_mix_series) braucht ein gefuelltes simulation-
  // Payload.
  var sim=simulationPayload(result);
  // 2026-06-17: Berater-Override (bis Alter/Jahr) hat Vorrang vor der vollen
  // Engine-Laenge — sonst greift der Horizont-Balken bei den SOLL/IST-Charts nicht
  // (aendert nur die Grafik-Laenge, nicht die Renditen).
  var _hOv=(typeof loadIstHorizonOverride==='function')?loadIstHorizonOverride():null;
  var horizon=(_hOv&&_hOv>0)
    ? _hOv
    : (sim&&Array.isArray(sim.year_labels)&&sim.year_labels.length>1
        ? sim.year_labels.length-1
        : projectionHorizonYears(result,null));
  var labels=projectionYearLabels(result,horizon,(_hOv&&_hOv>0)?null:(sim&&sim.year_labels));
  // 2026-06-17: ALLE Datenreihen auf den (ggf. per Override gekuerzten) Horizont
  // trunkieren. Sonst verlaengert syncAaProjectionAxisScales die X-Achse wieder auf
  // die laengste Datenreihe (voller SOLL-Pfad) -> Achse ignoriert den Override.
  var _hCap=function(s){return (Array.isArray(s)&&s.length>horizon+1)?s.slice(0,horizon+1):s;};
  var targetSeries=_hCap(sim?simulationSeriesK(sim.target_mix_series_rappen):[]);
  var advisoryBaselineProjection=buildCurrentBaselineProjection(result,horizon,labels);
  var advisoryCurrentSeries=_hCap(advisoryBaselineProjection.seriesK);
  if(charts.opt&&charts.opt.data){
    charts.opt.data.labels=labels;
    charts.opt.data.datasets=charts.opt.data.datasets.slice(0,1);
    if(charts.opt.data.datasets[0]){
      if(targetSeries.length){
        charts.opt.data.datasets[0].label='Optimierte Zielallokation';
        charts.opt.data.datasets[0].data=targetSeries;
      }else{
        // Keine Simulation -> Strategie noch nicht berechnet. Placeholder
        // statt Daten vom vorigen Mandant.
        charts.opt.data.datasets[0].label='Strategie ausstehend';
        charts.opt.data.datasets[0].data=labels.map(function(){return null;});
      }
      charts.opt.data.datasets[0].tension=0.28;
      charts.opt.data.datasets[0].stepped=false;
      // Vergleich (2026-06-12): IST-Pfad (heutiger Mix) als gestrichelte Linie
      // ueberlagern -> Hover (mode:'index') zeigt SOLL UND IST gleichzeitig fuer
      // den direkten Vergleich auf einer Grafik.
      if(targetSeries.length&&Array.isArray(advisoryCurrentSeries)&&advisoryCurrentSeries.length){
        charts.opt.data.datasets[1]={
          label:'Heutiger Mix (IST)',
          data:advisoryCurrentSeries,
          borderColor:'rgba(122,130,153,0.9)',
          backgroundColor:'rgba(122,130,153,0.05)',
          borderWidth:1.5,
          borderDash:[5,4],
          pointRadius:0,
          pointHoverRadius:4,
          fill:false,
          tension:0.28,
          stepped:false
        };
        if(charts.opt.options&&charts.opt.options.plugins&&charts.opt.options.plugins.legend){
          charts.opt.options.plugins.legend.display=true;
          if(!charts.opt.options.plugins.legend.labels)charts.opt.options.plugins.legend.labels={};
          charts.opt.options.plugins.legend.labels.boxWidth=18;
          charts.opt.options.plugins.legend.labels.font={size:9};
        }
      }
    }
    charts.opt.update();
  }
  // H9: IST-Linie auf IST-Horizont, verbesserte Linie nur mit gueltiger Strategie (ausgelagerter Teil).
  renderIstProjectionChart(targetSeries,advisoryCurrentSeries,labels);
  if(charts.aaCurrent&&charts.aaCurrent.data&&charts.aaCurrent.data.datasets&&charts.aaCurrent.data.datasets.length>=1){
    charts.aaCurrent.data.labels=labels;
    charts.aaCurrent.data.datasets=charts.aaCurrent.data.datasets.slice(0,1);
    if(charts.aaCurrent.data.datasets[0])charts.aaCurrent.data.datasets[0].label='Heutiger Mix (IST)';
    charts.aaCurrent.data.datasets[0].data=advisoryCurrentSeries;
    charts.aaCurrent.data.datasets[0].aresCurrency=advisoryBaselineProjection.currency;
    charts.aaCurrent.data.datasets[0].tension=0.28;
    charts.aaCurrent.data.datasets[0].stepped=false;
    // Vergleich (2026-06-12): SOLL-Zielpfad als gestrichelte Linie ueberlagern,
    // damit der Hover (mode:'index') auch auf dem IST-Chart SOLL UND IST zeigt.
    if(Array.isArray(targetSeries)&&targetSeries.length){
      charts.aaCurrent.data.datasets[1]={
        label:'Optimierte Zielallokation (SOLL)',
        data:targetSeries,
        borderColor:sollColor(0.85),
        backgroundColor:sollColor(0.05),
        _sollTone:{border:0.85,bg:0.05},
        borderWidth:1.5,
        borderDash:[5,4],
        pointRadius:0,
        pointHoverRadius:4,
        fill:false,
        tension:0.28,
        stepped:false
      };
      if(charts.aaCurrent.options&&charts.aaCurrent.options.plugins&&charts.aaCurrent.options.plugins.legend){
        charts.aaCurrent.options.plugins.legend.display=true;
        if(!charts.aaCurrent.options.plugins.legend.labels)charts.aaCurrent.options.plugins.legend.labels={};
        charts.aaCurrent.options.plugins.legend.labels.boxWidth=18;
        charts.aaCurrent.options.plugins.legend.labels.font={size:9};
      }
    }
    charts.aaCurrent.update();
  }
  normalizeProjectionChartsPresentation();
  syncAaProjectionAxisScales();
  wireProjectionChartHoverSync();
}
// Cross-Chart-Hover-Sync (2026-06-12): Bewegt man die Maus ueber die SOLL-Grafik
// (charts.opt) ODER die IST-Grafik (heutiger Mix, charts.aaCurrent), wird auf der
// JEWEILS ANDEREN Grafik der gleiche Jahres-Index aktiviert (Tooltip + Highlight),
// damit SOLL und IST am selben Jahr zeitgleich vergleichbar sind. Ein
// Re-Entrancy-Guard verhindert eine gegenseitige Hover-Schleife.
var __projHoverSyncing=false;
function __activeElementsAtIndex(chart,idx){
  if(!(chart&&chart.data&&Array.isArray(chart.data.datasets)))return [];
  var out=[];
  chart.data.datasets.forEach(function(ds,di){
    if(ds&&Array.isArray(ds.data)&&idx>=0&&idx<ds.data.length&&ds.data[idx]!=null){
      out.push({datasetIndex:di,index:idx});
    }
  });
  return out;
}
function __syncSiblingHover(source,target,evt){
  if(__projHoverSyncing||!source||!target)return;
  __projHoverSyncing=true;
  try{
    var pts=source.getElementsAtEventForMode(evt,'index',{intersect:false},true);
    if(pts&&pts.length){
      var idx=pts[0].index;
      var active=__activeElementsAtIndex(target,idx);
      target.setActiveElements(active);
      // 2026-06-14: Tooltip am ECHTEN Punkt positionieren (nicht in der Ecke {0,0}),
      // damit er auf der anderen Grafik sichtbar am selben Jahr erscheint — sonst
      // sieht man Punkt+Daten nicht und müsste manuell rüberfahren.
      if(target.tooltip){
        var pos=null;
        if(active.length){
          try{
            var meta=target.getDatasetMeta(active[0].datasetIndex);
            var el=meta&&meta.data&&meta.data[idx];
            if(el&&isFinite(el.x)&&isFinite(el.y))pos={x:el.x,y:el.y};
          }catch(_p){}
        }
        target.tooltip.setActiveElements(active,pos||{x:0,y:0});
      }
    }else{
      target.setActiveElements([]);
      if(target.tooltip)target.tooltip.setActiveElements([],{x:0,y:0});
    }
    target.update('none');
  }catch(e){/* defensiv: Sync darf nie die Grafik brechen */}
  finally{__projHoverSyncing=false;}
}
function __clearSiblingHover(target){
  if(__projHoverSyncing||!target)return;
  __projHoverSyncing=true;
  try{
    target.setActiveElements([]);
    if(target.tooltip)target.tooltip.setActiveElements([],{x:0,y:0});
    target.update('none');
  }catch(e){}
  finally{__projHoverSyncing=false;}
}
function wireProjectionChartHoverSync(){
  try{
    if(!charts||!charts.opt||!charts.aaCurrent)return;
    var a=charts.opt.canvas, b=charts.aaCurrent.canvas;
    if(!a||!b)return;
    // Idempotent: nur einmal pro Canvas-Paar verdrahten.
    if(a.__projHoverWired&&b.__projHoverWired)return;
    a.__projHoverWired=true; b.__projHoverWired=true;
    a.addEventListener('mousemove',function(e){__syncSiblingHover(charts.opt,charts.aaCurrent,e);});
    a.addEventListener('mouseleave',function(){__clearSiblingHover(charts.aaCurrent);});
    b.addEventListener('mousemove',function(e){__syncSiblingHover(charts.aaCurrent,charts.opt,e);});
    b.addEventListener('mouseleave',function(){__clearSiblingHover(charts.opt);});
  }catch(e){/* defensiv */}
}
// AA-UX-NUMBERS-001: einheitliche Szenario-Namen fuer Faecher, Tabelle und
// Aria. P10 ist keine Untergrenze (1 von 10 Verlaeufen liegt darunter).
function aaScenarioLabel(key){
  if(key==='p90')return 'Günstiges Szenario (P90)';
  if(key==='p10')return 'Ungünstiges Szenario (P10)';
  return 'Mittleres Szenario (Median)';
}
function upgradeCurrentAaChartWithMonteCarlo(result){
  if(!charts.aaCurrent||!charts.aaCurrent.data)return;
  var mc=monteCarloPayload(result);
  if(!mc)return;
  var labels=(mc.year_labels||[]).map(function(y){return String(y);});
  var latestCurrentSeries=resultCashflowProjectionSeriesRappen(result,Math.max(0,labels.length-1),labels);
  var strategySeries=Array.isArray(result&&result.cashflow_projection_series_rappen)
    ? result.cashflow_projection_series_rappen.map(function(value){return Number(value||0);}).slice(0,Math.max(0,labels.length-1))
    : [];
  // 2026-06-14: KEIN Early-Return mehr. Die IST-Grafik zeigt IMMER die drei
  // Szenarien (P90/Median/P10) aus der Monte-Carlo-Simulation des heutigen
  // Mix — nur so ist sie achsen- UND inhaltsgleich mit der SOLL-Grafik
  // vergleichbar (User-Anforderung). Die alte Differenz-Heuristik, die hier
  // sonst die Bänder unterdrückte, ist entfernt.
  void latestCurrentSeries; void strategySeries;
  var p90=simulationSeriesK(mc.current_p90_series_rappen);
  var p50=simulationSeriesK(mc.current_p50_series_rappen);
  var p10=simulationSeriesK(mc.current_p10_series_rappen);
  if(!p90.length||!p50.length||!p10.length)return;
  charts.aaCurrent.data.labels=labels;
  charts.aaCurrent.data.datasets=[
    {
      label:aaScenarioLabel('p90'),
      scenarioKey:'p90',
      data:p90,
      borderColor:'rgba(146,64,14,0.28)',
      backgroundColor:'rgba(146,64,14,0.10)',
      borderWidth:1,
      borderDash:[3,3],
      pointRadius:0,
      fill:'+1',
      tension:0.18,
      stepped:false
    },
    {
      label:aaScenarioLabel('p50'),
      scenarioKey:'p50',
      data:p50,
      borderColor:'rgba(146,64,14,0.82)',
      backgroundColor:'rgba(146,64,14,0.10)',
      borderWidth:2,
      pointRadius:0,
      fill:'+1',
      tension:0.22,
      stepped:false
    },
    {
      label:aaScenarioLabel('p10'),
      scenarioKey:'p10',
      data:p10,
      borderColor:'rgba(146,64,14,0.28)',
      backgroundColor:'transparent',
      borderWidth:1,
      borderDash:[3,3],
      pointRadius:0,
      fill:false,
      tension:0.18,
      stepped:false
    }
  ];
  charts.aaCurrent.options.plugins.legend.display=true;
  charts.aaCurrent.options.plugins.legend.labels={font:{size:9},boxWidth:9,padding:7};
  charts.aaCurrent.update();
  syncAaProjectionAxisScales();
}
// AA-UX-HONEST-FAN-001: Gate der App -- solange die Strategie nach einer
// Eingabeaenderung nicht neu berechnet wurde (STALE-RESULT-DISPLAY-001) oder
// keine Strategie sichtbar ist, erscheinen weder Endwerte noch Ziel-Pillen
// noch der Klartext-Satz (Pendant zum Report-Projection-Gate).
function aaFanAnnotationsHidden(){
  if(typeof strategyState==='undefined'||!strategyState)return true;
  if(strategyState.dirty&&strategyState.staleNotice)return true;
  return !hasVisibleStrategyOutputs();
}
// Zielmarker fuer den SOLL-Faecher: Jahr aus target_date, Wert in K (wie die
// Serien), Erfolgswahrscheinlichkeit kanonisch aus goal_achievability
// (fanGoalProbability), Fallback path_success_rate_pct als Schaetzung.
function aaFanGoalMarkers(result,labels){
  var list=Array.isArray(result&&result.goal_analysis)?result.goal_analysis:[];
  var lbl=(labels||[]).map(function(l){return String(l);});
  var achById={};
  (Array.isArray(result&&result.goal_achievability)?result.goal_achievability:[]).forEach(function(row){
    if(row&&row.evaluation_scope!=='joint_plan'&&row.goal_id!=null)achById[String(row.goal_id)]=row;
  });
  var out=[];
  list.forEach(function(g){
    var target=Number(g&&g.target_amount_rappen||0);
    if(!(target>0)||!isFinite(target))return;
    var yr=parseInt(String((g&&g.target_date)||'').slice(0,4),10);
    if(!isFinite(yr))return;
    var idx=lbl.indexOf(String(yr));
    if(idx<0)return;
    var pr=fanGoalProbability(achById[String(g.goal_id)]||null,g.path_success_rate_pct);
    out.push({id:String(g.goal_id||g.label||idx),index:idx,valueK:target/100000,label:g.label||'Ziel',prob:pr?pr.pct:null,estimate:!!(pr&&pr.estimate),color:goalStatusView(g).tone});
  });
  return out;
}
function _aaFanByKey(chart){
  var byKey={};
  ((chart&&chart.data&&chart.data.datasets)||[]).forEach(function(d){if(d&&d.scenarioKey&&Array.isArray(d.data))byKey[d.scenarioKey]=d;});
  return byKey;
}
function renderAaFanRangeSentence(){
  var el=document.getElementById('aa-fan-range-sentence');
  if(!el)return;
  var txt='';
  if(!aaFanAnnotationsHidden()&&typeof charts!=='undefined'&&charts&&charts.opt){
    var byKey=_aaFanByKey(charts.opt);
    if(byKey.p10&&byKey.p90&&byKey.p50){
      var last=Math.min(byKey.p10.data.length,byKey.p90.data.length)-1;
      var labels=(charts.opt.data&&charts.opt.data.labels)||[];
      if(last>=0)txt=fanRangeSentence(projectionEndOfYearText(labels[last]),Number(byKey.p10.data[last])*1000,Number(byKey.p90.data[last])*1000);
      var dep=typeof fanDepletionSentence==='function'?fanDepletionSentence(labels,byKey.p10.data,byKey.p50.data,byKey.p90.data):'';
      if(dep)txt=dep+' '+txt;
    }
  }
  if(typeof syncAaHorizonControl==='function')syncAaHorizonControl();
  el.textContent=txt;
  el.style.display=txt?'':'none';
}
var AA_FAN_LABEL_PAD=112;
function _aaFanRoundRect(ctx,x,y,w,h,r){
  ctx.beginPath();
  ctx.moveTo(x+r,y);ctx.lineTo(x+w-r,y);ctx.arc(x+w-r,y+r,r,-Math.PI/2,0);
  ctx.lineTo(x+w,y+h-r);ctx.arc(x+w-r,y+h-r,r,0,Math.PI/2);
  ctx.lineTo(x+r,y+h);ctx.arc(x+r,y+h-r,r,Math.PI/2,Math.PI);
  ctx.lineTo(x,y+r);ctx.arc(x+r,y+r,r,Math.PI,Math.PI*1.5);
  ctx.closePath();
}
// Zeichnet Endwerte am rechten Rand, Ziel-Pillen und Ziel-ueber-Skala-Marker
// (Chart.js-Plugin aaFanAnnotations, siehe initCharts).
function aaDrawFanAnnotations(chart){
  if(!chart||aaFanAnnotationsHidden())return;
  var area=chart.chartArea, ctx=chart.ctx, xs=chart.scales&&chart.scales.x, ys=chart.scales&&chart.scales.y;
  if(!area||!ctx||!xs||!ys)return;
  var byKey=_aaFanByKey(chart);
  var p50=byKey.p50;
  if(!p50||!p50.data.length)return;
  var last=p50.data.length-1;
  var keys=(byKey.p90&&byKey.p10)?['p90','p50','p10']:['p50'];
  var entries=keys.map(function(k){return {key:k,valueK:Number(byKey[k].data[last])};}).filter(function(e){return isFinite(e.valueK);});
  var dark=(typeof _acIsDarkTheme==='function')&&_acIsDarkTheme();
  var muted=(typeof chartAxisColor==='function')?chartAxisColor():'#5a6577';
  var ink=dark?'#E5E7EB':'#1F2A3A';
  var lys=fanSpreadLabelYs(entries.map(function(e){return ys.getPixelForValue(e.valueK);}),12,area.top,area.bottom);
  ctx.save();
  ctx.textAlign='left';ctx.textBaseline='middle';
  entries.forEach(function(e,i){
    ctx.font=(e.key==='p50'?'600 ':'')+'10px sans-serif';
    ctx.fillStyle=(e.key==='p50'&&typeof p50.borderColor==='string')?p50.borderColor:muted;
    ctx.fillText(fanEndLabelText(e.valueK*1000,e.key),area.right+6,lys[i]);
  });
  var goals=Array.isArray(chart.$fanGoals)?chart.$fanGoals:[];
  var yMax=Number(ys.max);
  goals.forEach(function(g){
    var x=xs.getPixelForValue(g.index);
    if(!isFinite(x))return;
    var above=isFinite(yMax)&&g.valueK>yMax;
    var yT=above?area.top+8:ys.getPixelForValue(g.valueK);
    var tone=g.color||muted;
    ctx.setLineDash([3,3]);ctx.lineWidth=1;ctx.strokeStyle=tone;ctx.globalAlpha=0.6;
    ctx.beginPath();ctx.moveTo(x,area.top);ctx.lineTo(x,area.bottom);ctx.stroke();
    ctx.setLineDash([]);ctx.globalAlpha=1;ctx.fillStyle=tone;ctx.beginPath();
    if(above){ctx.moveTo(x,yT-8);ctx.lineTo(x-6,yT+3);ctx.lineTo(x+6,yT+3);ctx.closePath();}
    else{ctx.arc(x,yT,4,0,Math.PI*2);}
    ctx.fill();
    var txt=fanGoalPillText(g.label,g.prob,g.estimate);
    ctx.font='600 10px sans-serif';
    var w=Math.ceil(ctx.measureText(txt).width)+14, h=16;
    var nearRight=x>area.right-160;
    var px=nearRight?x-8-w:x+8;
    var cy=above?yT+14:Math.max(area.top+h/2,yT-12);
    _aaFanRoundRect(ctx,px,cy-h/2,w,h,h/2);
    ctx.fillStyle=dark?'rgba(17,24,39,0.94)':'rgba(255,255,255,0.94)';ctx.fill();
    ctx.lineWidth=1;ctx.strokeStyle=tone;ctx.stroke();
    ctx.fillStyle=ink;ctx.textAlign='center';ctx.fillText(txt,px+w/2,cy);
    if(above){
      ctx.font='10px sans-serif';ctx.fillStyle=muted;ctx.textAlign=nearRight?'right':'left';
      ctx.fillText(fanAboveScaleText(g.valueK*1000),nearRight?x-8:x+8,cy+h/2+10);
    }
    ctx.textAlign='left';
  });
  ctx.restore();
}
// RESERVE-FUNDING-LEDGER-001: neue Backend-Payloads (reserve_accounting_basis) fuehren die
// externe Reserve als Reservekonto bereits im SOLL-Pfad -- dann kein zweiter Aufschlag.
function aaReserveSockelRappen(result,mc){if(mc&&mc.reserve_accounting_basis)return 0;return Number((result&&result.external_reserve_rappen)||0);}
function upgradeFanChartWithMonteCarlo(result){
  if(!charts.opt||!charts.opt.data)return;
  var mc=monteCarloPayload(result);
  var sim=simulationPayload(result);
  if(!mc)return;
  var labels=(mc.year_labels||[]).map(function(y){return String(y);});
  // 2026-06-17: Prognose-Horizont-Override (bis Alter/Jahr) trunkiert die ANZEIGE
  // des Fächers auf die gewünschte Länge — nur die Grafik, Renditen unverändert.
  var _hOv=(typeof loadIstHorizonOverride==='function')?loadIstHorizonOverride():null;
  var _hCut=(_hOv&&_hOv>0)?Math.min(labels.length,_hOv+1):labels.length;
  if(_hCut<labels.length)labels=labels.slice(0,_hCut);
  // 2026-06-17 (User-Fachentscheid): Die Liquiditätsreserve wird im Backend aus dem
  // SOLL-Startkapital herausgerechnet (investierbarer Teil). Fürs BILD schlagen wir sie
  // als konstanten Sockel/„0-Punkt" wieder drauf → SOLL & IST starten am vollen Vermögen
  // und die SOLL-Kurve zehrt im Verzehr nur bis auf die Reserve herunter (geschützter
  // Boden). Backend-Logik bleibt unangetastet. (external_reserve_rappen = der Carve-out.)
  // WICHTIG: Reserve in RAPPEN auf die Serie addieren und ERST DANN einmal runden
  // (simulationSeriesK), sonst entsteht durch doppeltes Runden ein ±1k-Versatz zur
  // IST-Kurve (investierbar + Reserve = volles Vermögen, exakt deckungsgleich mit IST).
  var _reserveR=aaReserveSockelRappen(result,mc);
  var _withSockel=function(s){return (Array.isArray(s)?s:[]).map(function(v){return Number(v||0)+_reserveR;});};
  var _prep=function(s){var k=simulationSeriesK(_reserveR>0?_withSockel(s):s);return (k.length>_hCut)?k.slice(0,_hCut):k;};
  var p90=_prep(mc.target_p90_series_rappen);
  var p50=_prep(mc.target_p50_series_rappen);
  var p10=_prep(mc.target_p10_series_rappen);
  var deterministic=_prep(sim&&sim.target_mix_series_rappen);
  var componentSeries=resultCashflowProjectionComponentSeries(result,Math.max(0,labels.length-1),labels);
  var eventPointRadius=[0];
  var eventPointBackground=[sollColor()];
  componentSeries.forEach(function(item){
    var capitalNet=Number(item&&item.capitalNetRappen||0);
    eventPointRadius.push(capitalNet!==0?4:0);
    eventPointBackground.push(capitalNet>0?'rgb(22,101,52)':(capitalNet<0?'rgb(139,30,30)':sollColor()));
  });
  if(!p90.length||!p10.length)return;
  // 2026-06-14: IDENTISCHE Struktur wie die IST-Grafik — P90/Median/P10
  // in DIESER Reihenfolge (Haupt in der Mitte) + gleiche Legenden-Labels, damit
  // der Vergleich 1:1 lesbar ist. Fill-Kette: Best→Haupt→Worst (zwei Bänder).
  var mainData=p50.length?p50:(deterministic.length?deterministic:p10);
  charts.opt.data.labels=labels;
  charts.opt.data.datasets=[
    {
      label:aaScenarioLabel('p90'),
      scenarioKey:'p90',
      data:p90,
      borderColor:sollColor(0.30),
      backgroundColor:sollColor(0.10),
      _sollTone:{border:0.30,bg:0.10},
      borderWidth:1,
      borderDash:[3,3],
      pointRadius:0,
      fill:'+1',
      tension:0.18
    },
    {
      label:aaScenarioLabel('p50'),
      scenarioKey:'p50',
      data:mainData,
      borderColor:sollColor(),
      backgroundColor:sollColor(0.10),
      _sollTone:{border:null,bg:0.10},
      borderWidth:3,
      pointRadius:eventPointRadius,
      pointHoverRadius:4,
      pointBackgroundColor:eventPointBackground,
      pointBorderColor:eventPointBackground,
      pointBorderWidth:0,
      fill:'+1',
      tension:0.22,
      stepped:false
    },
    {
      label:aaScenarioLabel('p10'),
      scenarioKey:'p10',
      data:p10,
      borderColor:sollColor(0.30),
      backgroundColor:'transparent',
      _sollTone:{border:0.30,bg:null},
      borderWidth:1,
      borderDash:[3,3],
      pointRadius:0,
      fill:false,
      tension:0.18,
      stepped:false
    }
  ];
  charts.opt.options.plugins.legend.display=true;
  charts.opt.options.plugins.legend.labels={
    font:{size:9},
    boxWidth:9,
    padding:7
    // 2026-06-14: alle drei Szenarien (P90/Median/P10) in der Legende zeigen —
    // konsistent mit der IST-Grafik, für den direkten Vergleich.
  };
  // AA-UX-HONEST-FAN-001: Zielmarker (Pille mit Erfolgswahrscheinlichkeit).
  charts.opt.$fanGoals=(typeof aaFanGoalMarkers==='function')?aaFanGoalMarkers(result,labels):[];
  charts.opt.update();
  syncAaProjectionAxisScales();
}
// AA-UX-NUMBERS-001: Endjahr aus den Daten statt hart codiertem Fallback.
function projectionHorizonYearLabel(source){
  var sim=(source&&Array.isArray(source.year_labels))?source:simulationPayload(source);
  var labels=(sim&&Array.isArray(sim.year_labels))?sim.year_labels:[];
  if(!labels.length)return '';
  var last=labels[labels.length-1];
  return (last==null||last==='')?'':projectionEndOfYearText(last);
}
// Anzahl angezeigter Punkte (Jahr 0..N) -- identisch zur Kappung des Faechers
// in upgradeFanChartWithMonteCarlo (Berater-Override aus dem Grafik-Ausschnitt).
function aaProjectionHorizonCut(length){
  var n=Math.max(0,Math.floor(Number(length)||0));
  var ov=(typeof loadIstHorizonOverride==='function')?loadIstHorizonOverride():null;
  return (ov&&ov>0)?Math.min(n,ov+1):n;
}
function aaSeriesValueAt(series,cut){
  if(!Array.isArray(series)||!series.length)return 0;
  var c=Number(cut);
  var idx=(isFinite(c)&&c>=1)?Math.min(series.length,Math.floor(c))-1:series.length-1;
  return Number(series[idx]||0);
}
// Endwerte (Median/P90/P10), Vermoegenswachstum und Median-Differenz der
// Kennzahlen-Tabelle -- gelesen am ANGEZEIGTEN Horizont (wie der Faecher) und
// mit Jahresangabe. SOLL- und IST-Wachstum aus derselben Quelle (MC-Median-Pfad).
function renderAaProjectionEndValues(result){
  var mc=monteCarloPayload(result);
  var sim=simulationPayload(result);
  var labels=(mc&&Array.isArray(mc.year_labels)&&mc.year_labels.length)?mc.year_labels:((sim&&Array.isArray(sim.year_labels))?sim.year_labels:[]);
  var baseSeries=mc?mc.target_p50_series_rappen:(sim?sim.target_mix_series_rappen:[]);
  var fullLen=labels.length||((baseSeries&&baseSeries.length)||0);
  var cut=aaProjectionHorizonCut(fullLen);
  var year=(cut>=1&&labels.length>=cut&&labels[cut-1]!=null)?String(labels[cut-1]):'';
  var lastYear=labels.length?String(labels[labels.length-1]):'';
  // Liquiditaetsreserve-Sockel konsistent zur SOLL-Kurve auf die SOLL-Werte
  // aufschlagen (Backend rechnet sie aus dem Startkapital heraus).
  var res=Math.round(aaReserveSockelRappen(result,mc));
  var withRes=function(arr){return (Array.isArray(arr)?arr:[]).map(function(v){return Number(v||0)+res;});};
  var upTo=function(arr){return (Array.isArray(arr)?arr:[]).slice(0,Math.max(1,cut));};
  var tMedSeries=mc?withRes(mc.target_p50_series_rappen):(sim?(sim.target_mix_series_rappen||[]).map(Number):[]);
  var cMedSeries=mc&&Array.isArray(mc.current_p50_series_rappen)?mc.current_p50_series_rappen:[];
  var tMed=tMedSeries.length?aaSeriesValueAt(tMedSeries,cut):0;
  var cMed=cMedSeries.length?aaSeriesValueAt(cMedSeries,cut):0;
  var tP90=mc?aaSeriesValueAt(mc.target_p90_series_rappen,cut):0; if(tP90)tP90+=res;
  var tP10=mc?aaSeriesValueAt(mc.target_p10_series_rappen,cut):0; if(tP10)tP10+=res;
  var cP90=mc?aaSeriesValueAt(mc.current_p90_series_rappen,cut):0;
  var cP10=mc?aaSeriesValueAt(mc.current_p10_series_rappen,cut):0;
  var tCagr=tMedSeries.length>1?simulationCagrBps(upTo(tMedSeries)):null;
  var cCagr=cMedSeries.length>1?simulationCagrBps(upTo(cMedSeries)):null;
  var yearText=year?projectionEndOfYearText(year):'', lastYearText=lastYear?projectionEndOfYearText(lastYear):'';
  var pre='Endwert'+(yearText?(' '+yearText):'')+' – ';
  setText('aa-proj-lbl-median',pre+'Mittleres Szenario (Median)');
  setText('aa-proj-lbl-p90',pre+'Günstiges Szenario (P90)');
  setText('aa-proj-lbl-p10',pre+'Ungünstiges Szenario (P10)');
  setText('aa-proj-median',tMed?formatCompactCHF(tMed/100):'—');
  setText('aa-proj-current-median',cMed?formatCompactCHF(cMed/100):'—');
  setText('aa-proj-p90',tP90?formatCompactCHF(tP90/100):'—');
  setText('aa-proj-current-p90',cP90?formatCompactCHF(cP90/100):'—');
  setText('aa-proj-p10',tP10?formatCompactCHF(tP10/100):'—');
  setText('aa-proj-current-p10',cP10?formatCompactCHF(cP10/100):'—');
  setText('aa-proj-cagr',tCagr==null?'—':(fmtPct(tCagr,1)));
  setText('aa-proj-current-cagr',cCagr==null?'—':(fmtPct(cCagr,1)));
  setText('aa-proj-delta-label','Differenz der Median-Endwerte SOLL − IST'+(yearText?(' '+yearText):''));
  var deltaEl=document.getElementById('aa-proj-delta-value');
  if(deltaEl){
    if(tMed&&cMed){
      var d=tMed-cMed;
      deltaEl.textContent=(d>=0?'+':'−')+formatCompactCHF(Math.abs(d)/100);
    }else{
      deltaEl.textContent='—';
    }
    // Neutral: Differenz zweier Mediane ist kein gesicherter Gewinn.
    deltaEl.style.color='var(--n7)';
  }
  setText('aa-horizon-sim-end',(year&&lastYear&&cut<fullLen)?('Ausschnitt bis '+yearText+' – Simulation läuft bis '+lastYearText):'');
  var paint=function(id,sv,iv){
    var el=document.getElementById(id); if(!el)return;
    var a=Number(sv), b=Number(iv);
    if(sv==null||iv==null||!isFinite(a)||!isFinite(b)||(!a&&!b)||a===b){el.style.color='var(--n7)';return;}
    el.style.color=(a>b)?'var(--pos)':'var(--warn)';
  };
  paint('aa-proj-median',tMed,cMed);
  paint('aa-proj-p90',tP90,cP90);
  paint('aa-proj-p10',tP10,cP10);
  paint('aa-proj-cagr',tCagr,cCagr);
  return {cut:cut,year:year,targetMedianRappen:tMed,currentMedianRappen:cMed,targetCagrBps:tCagr,currentCagrBps:cCagr};
}
function simulationCagrBps(series){
  var values=Array.isArray(series)?series:[];
  if(values.length<2)return 0;
  var start=Number(values[0]||0);
  var end=Number(values[values.length-1]||0);
  var years=Math.max(1,values.length-1);
  if(start<=0||end<=0)return 0;
  return Math.round((Math.pow(end/start,1/years)-1)*10000);
}
function projectionRunwayLabel(seriesRappen,yearLabels){
  var series=Array.isArray(seriesRappen)?seriesRappen:[];
  var labels=Array.isArray(yearLabels)?yearLabels:[];
  if(series.length<2)return '-';
  for(var idx=1;idx<series.length;idx++){
    if(Number(series[idx]||0)<=0){
      var yearLabel=labels[idx]!=null?String(labels[idx]):('Jahr '+idx);
      return yearLabel+' / '+idx+' J.';
    }
  }
  var lastLabel=labels.length?projectionEndOfYearText(labels[labels.length-1]):'Horizont';
  return '> '+lastLabel;
}
function assetDisplayName(name){
  var map={Liquiditaet:'Liquidität',Alternative:'Alternative',Immobilien:'Immobilien',Obligationen:'Obligationen',Aktien:'Aktien'};
  return map[name]||name;
}
function renderSubAllocationGroups(items,buckets){
  var rows=Array.isArray(items)?items:[];
  if(!rows.length)return '<div style="font-size:12px;color:var(--n4)">Noch keine Subanlageklassen berechnet.</div>';
  var orderedKeys=[];
  var groups={};
  rows.forEach(function(item){
    var key=String(item.asset_class||'Unbekannt');
    if(!groups[key]){
      groups[key]=[];
      orderedKeys.push(key);
    }
    groups[key].push(item);
  });
  var intro='<div style="font-size:12px;color:var(--n5);line-height:1.6;background:var(--bg);border:1px solid var(--b1);border-radius:var(--r);padding:8px 10px;margin-bottom:8px">Hier zeigen wir bewusst zuerst das strategische Zielbild. Ist-Abweichungen und Umsetzungsdeltas gehören in den Review- und Umsetzungskontext.</div>';
  return intro+orderedKeys.map(function(key){
    var entries=groups[key]||[];
    var isExpanded=Object.prototype.hasOwnProperty.call(allocationSuballocExpanded,key)?Boolean(allocationSuballocExpanded[key]):true;
    var totalWeight=entries.reduce(function(sum,item){return sum+Number(item.target_weight_bps||0);},0);
    var _cb=(buckets||[]).filter(function(b){return String(b.asset_class)===key;})[0],_cp=sollPct(key,totalWeight,buckets);
    var _sp=AresRounding.subPctMap(_cp,entries.map(function(it){return {name:it.sub_asset_class,bps:it.target_weight_bps};}),_cb?_cb.target_weight_bps:totalWeight,{typography:'screen'});
    var body=isExpanded?entries.map(function(item){
      var riskValue=item.risky_fraction_bps==null||item.risky_fraction_bps===undefined?'n/a':formatBpsPercent(item.risky_fraction_bps||0);
      return '<div style="display:grid;grid-template-columns:1.6fr 84px;gap:8px;align-items:center;padding:8px 9px;background:#fff;border:1px solid var(--b1);border-radius:var(--r)"><div><div style="font-size:12px;font-weight:600;color:var(--n8)">'+escapeHtml(aresTerm(item.sub_asset_class||item.asset_class||'Baustein'))+'</div><div style="font-size:12px;color:var(--n5);margin-top:3px;line-height:1.55">'+escapeHtml(item.rationale||'Strategischer Baustein innerhalb der Zielallokation.')+'</div><div style="font-size:12px;color:var(--n4);margin-top:5px">Beraterhinweis / Risikoanteil '+escapeHtml(riskValue)+'</div></div><div style="text-align:right"><div style="font-size:12px;color:var(--n4);text-transform:uppercase;letter-spacing:0.06em">Soll</div><div style="font-size:12px;color:var(--n8);font-weight:600;margin-top:2px">'+(_sp[String(item.sub_asset_class)]||formatBpsPercent(item.target_weight_bps||0))+'</div></div></div>';
    }).join(''):'';
    return '<div style="border:1px solid var(--b1);border-radius:var(--r2);background:var(--bg)"><button type="button" onclick="toggleSubAllocationGroup(decodeURIComponent(\''+encodeURIComponent(key)+'\'))" style="width:100%;display:flex;align-items:center;justify-content:space-between;gap:12px;padding:9px 10px;border:none;background:transparent;cursor:pointer"><div style="display:flex;align-items:center;gap:8px"><span style="font-size:12px;color:var(--n5)">'+(isExpanded?'v':'>')+'</span><div><div style="font-size:12px;font-weight:600;color:var(--n8);text-align:left">'+escapeHtml(assetDisplayName(key))+'</div><div style="font-size:12px;color:var(--n5);margin-top:2px;text-align:left">'+String(entries.length)+' strategische Subanlageklasse(n)</div></div></div><div style="display:flex;align-items:center;gap:10px"><span style="font-size:12px;color:var(--n5)">Zielbild</span><span style="font-size:12px;font-weight:600;color:var(--n8)">'+_cp+'</span></div></button>'+(isExpanded?('<div style="display:flex;flex-direction:column;gap:5px;padding:0 10px 10px">'+body+'</div>'):'')+'</div>';
  }).join('');
}
function toggleSubAllocationGroup(assetClass){
  var key=String(assetClass||'Unbekannt');
  var current=Object.prototype.hasOwnProperty.call(allocationSuballocExpanded,key)?Boolean(allocationSuballocExpanded[key]):true;
  allocationSuballocExpanded[key]=!current;
  renderEngineRuntimePanels(strategyState.allocation||null);
}
function renderLiveRebalancingBuckets(live){
  var rows=live&&Array.isArray(live.bucket_drifts)?live.bucket_drifts:[];
  if(!rows.length)return '<div style="font-size:12px;color:var(--n4)">Noch keine live bewerteten Drift-Daten vorhanden.</div>';
  return rows.map(function(item){
    var breached=Boolean(item.breached);
    var tone=breached?'var(--neg)':(Math.abs(Number(item.delta_weight_bps||0))>=100?'var(--warn)':'var(--pos)');
    var label=breached?'Band verletzt':'Im Band';
    return '<div style="display:grid;grid-template-columns:1fr 62px 62px 78px;gap:8px;align-items:center;padding:8px 9px;background:var(--bg);border:1px solid var(--b1);border-radius:var(--r)"><div><div style="font-size:12px;font-weight:500;color:var(--n8)">'+escapeHtml(assetDisplayName(item.asset_class||'Asset-Klasse'))+'</div><div style="font-size:12px;color:var(--n5);margin-top:3px">Live '+formatRappen(item.current_market_value_rappen||0)+' / Soll '+formatRappen(item.target_market_value_rappen||0)+'</div></div><div style="font-size:12px;color:var(--n7);text-align:right">'+formatBpsPercent(item.current_weight_bps||0)+'</div><div style="font-size:12px;color:'+tone+';text-align:right;font-weight:600">'+formatSignedBpsPercent(item.delta_weight_bps||0)+'</div><div style="text-align:right"><div style="font-size:12px;color:'+tone+';font-weight:600">'+formatSignedRappen(item.rebalance_amount_rappen||0)+'</div><div style="font-size:12px;color:var(--n5);margin-top:3px">'+escapeHtml(label)+'</div></div></div>';
  }).join('');
}
function renderLiveRebalancingPositions(live){
  var rows=live&&Array.isArray(live.position_drifts)?live.position_drifts.slice(0,5):[];
  if(!rows.length)return '<div style="font-size:12px;color:var(--n4)">Titel-Hotspots erscheinen, sobald ein Live-Rezept mit Preisen vorliegt.</div>';
  return rows.map(function(item){
    return '<div style="display:grid;grid-template-columns:1.2fr 62px 78px;gap:8px;align-items:center;padding:8px 9px;background:#fff;border:1px solid var(--b1);border-radius:var(--r)"><div><div style="font-size:12px;font-weight:500;color:var(--n8)">'+escapeHtml(item.product_name||'Titel')+'</div><div style="font-size:12px;color:var(--n5);margin-top:3px">'+escapeHtml(aresTerm(item.sub_asset_class||item.asset_class||''))+' / Ref. '+(item.reference_price_date?escapeHtml(item.reference_price_date):'n/a')+' / Live '+(item.latest_price_date?escapeHtml(item.latest_price_date):'n/a')+'</div></div><div style="font-size:12px;color:var(--n7);text-align:right">'+formatSignedBpsPercent(item.delta_weight_bps||0)+'</div><div style="text-align:right"><div style="font-size:12px;font-weight:600;color:var(--n7)">'+formatSignedRappen(item.rebalance_amount_rappen||0)+'</div><div style="font-size:12px;color:var(--n5);margin-top:3px">'+escapeHtml(item.rebalance_action||'Beobachten')+'</div></div></div>';
  }).join('');
}
function portfolioMarketValueRappen(row){
  if(!row)return 0;
  if(row.current_market_value_rappen!==null&&row.current_market_value_rappen!==undefined)return Number(row.current_market_value_rappen||0);
  if(row.target_amount_rappen!==null&&row.target_amount_rappen!==undefined)return Number(row.target_amount_rappen||0);
  return 0;
}
function portfolioCurrentWeightBps(row,totalRappen){
  if(row&&row.current_weight_bps!==null&&row.current_weight_bps!==undefined)return Number(row.current_weight_bps||0);
  var total=Number(totalRappen||0);
  if(total>0)return Math.round(portfolioMarketValueRappen(row)/total*10000);
  return Number(row&&row.target_weight_bps||0);
}
function portfolioDriftWeightBps(row,totalRappen){
  if(row&&row.delta_weight_bps!==null&&row.delta_weight_bps!==undefined)return Number(row.delta_weight_bps||0);
  return portfolioCurrentWeightBps(row,totalRappen)-Number(row&&row.target_weight_bps||0);
}
function portfolioStatusMeta(row,totalRappen){
  var driftBps=portfolioDriftWeightBps(row,totalRappen);
  var action=String(row&&row.rebalance_action_code||'');
  var hasPrice=!!(row&&(row.latest_price_date||row.reference_price_date||row.reference_price_rappen!==null&&row.reference_price_rappen!==undefined||row.latest_price_rappen!==null&&row.latest_price_rappen!==undefined));
  var staleKnown=!!(row&&row.price_age_days!==null&&row.price_age_days!==undefined&&!row.price_is_fresh);
  if(!hasPrice||staleKnown||action==='CHECK'||action==='REVIEW'){
    return {
      label:'PRÜFEN',
      className:'pstatus-review',
      sub:!hasPrice?'Preisstand ergänzen':(staleKnown?'Preisstand prüfen':'Manuell prüfen'),
      actionLabel:'Prüfen'
    };
  }
  if(action==='BUY'||action==='SELL'||Math.abs(driftBps)>=100){
    return {
      label:'ANPASSEN',
      className:'pstatus-action',
      sub:action==='BUY'?'Aufstocken empfohlen':(action==='SELL'?'Reduktion empfohlen':'Anpassung empfohlen'),
      actionLabel:action==='BUY'?'Aufstocken':(action==='SELL'?'Reduzieren':'Anpassen')
    };
  }
  return {
    label:'IN-SOLL',
    className:'pstatus-ok',
    sub:'Im Band',
    actionLabel:'Behalten'
  };
}
function portfolioPriceQualityMeta(quality){
  var q=quality||{};
  var freshCoverage=Number(q.fresh_coverage_pct||0);
  var missingCount=Number(q.missing_price_count||0);
  var staleCount=Number(q.stale_products_count||0);
  var fallbackCount=Number(q.proxy_lookup_products_count||0)+Number(q.synthetic_lookup_products_count||0);
  var latestDate=q.latest_price_date?String(q.latest_price_date):'';
  if(missingCount>0){
    return {
      label:'Lücken',
      color:'#f6ad55',
      sub:String(missingCount)+' ohne Preis'+(latestDate?' · Stand '+latestDate:'')
    };
  }
  if(staleCount>0){
    return {
      label:'Teilweise veraltet',
      color:'#f6ad55',
      sub:String(staleCount)+' veraltet · '+String(freshCoverage)+'% frisch'+(latestDate?' · Stand '+latestDate:'')
    };
  }
  if(fallbackCount>0){
    return {
      label:'Abgedeckt',
      color:'#d4b06a',
      sub:String(freshCoverage)+'% frisch'+(latestDate?' · Stand '+latestDate:'')+' · '+String(fallbackCount)+' via Fallback'
    };
  }
  return {
    label:freshCoverage>0?'Live':'Ausstehend',
    color:'#d4b06a',
    sub:(freshCoverage>0?String(freshCoverage)+'% frisch':'Preisstände werden geladen')+(latestDate?' · Stand '+latestDate:'')
  };
}
function portfolioEstimatedPnlRappen(row){
  var unitsMilli=Number(row&&row.current_units_milli||0);
  var avgCost=Number(row&&row.holding_avg_cost_price_rappen||0);
  var currentPrice=row&&row.latest_price_rappen!==null&&row.latest_price_rappen!==undefined
    ? Number(row.latest_price_rappen||0)
    : (row&&row.reference_price_rappen!==null&&row.reference_price_rappen!==undefined?Number(row.reference_price_rappen||0):0);
  if(!unitsMilli||!avgCost||!currentPrice)return null;
  return Math.round((unitsMilli/1000)*(currentPrice-avgCost));
}
function togglePortfolioPositionDetail(rowId){
  var key=String(rowId||'');
  if(!key)return;
  portfolioExpandedRows[key]=!portfolioExpandedRows[key];
  renderPortfolioSections(currentPortfolioPositions);
}
function togglePortfolioTechnicalDetail(rowId){
  var key=String(rowId||'');
  if(!key)return;
  portfolioTechnicalExpandedRows[key]=!portfolioTechnicalExpandedRows[key];
  renderPortfolioSections(currentPortfolioPositions);
}
function renderPortfolioRebalancingSummary(_live,_result,_positions){
  // Bug-#5 (2026-06-07): No-op. Portfolio-Tab zeigt nur SOLL-Vorschlag.
  // Drift-/Rebalancing-Empfehlungen gehoeren in den Depot-Check-Tab, nicht
  // in den Beratungsprozess (Anlagephilosophie: Strategietreue, keine
  // automatischen Markt-Trigger; ADR-003 Anti-Market-Timing).
  var box=document.getElementById('po-rebalance-summary');
  if(box){box.style.display='none';box.innerHTML='';}
}
// clearStrategySummaryForDirtyState: Teil mandate-view (KN-U E2E2-01, inkl. Risikoprofil-Kachel).

function invalidateStrategyOutputs(){
  strategyState.allocation=null;
  strategyState.recommendation=null;
  strategyState.pendingAllocation=null;
  strategyState.pendingRecommendation=null;
  strategyState.deferVisualApply=false;
  strategyState.lastGeneratedAt=0;
  allocationSuballocExpanded={};
  currentPortfolioPositions=[];
  portfolioExpandedRows={};
  portfolioTechnicalExpandedRows={};
  refreshBaselineChartFromClientDataForced();
  renderActionCards([]);
  renderEngineRuntimePanels(null);
  renderSimulationHorizonInfo(null);
  buildAT();
  buildQT('qt-modal');
  syncAllocationPendingViews();
  renderPortfolioSections([]);
  renderPortfolioRebalancingSummary(null,null,[]);
  renderRecommendationWarnings([],{},null,[]);
  var _snap=currentAllocationInputSnapshot(),advisoryRappen=Number(_snap.advisoryRappen||0);
  // G7 N4: Positions-Rohsumme -> deren Waehrung (nicht die Allokation, die ist hier verworfen).
  setText('po-advisory-wealth',advisoryRappen?formatRappen(advisoryRappen,_snap.wealthCurrency):'—');
  setText('po-total-footer',advisoryRappen?formatRappen(advisoryRappen,_snap.wealthCurrency):'—');
  setText('po-price-quality','Ausstehend');
  setText('po-price-quality-sub','Strategie neu berechnen');
  setText('po-position-count','0');
  setText('po-average-ter','—');
  clearStrategySummaryForDirtyState();
  syncPortfolioUmsetzenButtonVisibility();
  if(typeof syncStrategyStaleView==='function')syncStrategyStaleView();
}

// STALE-RESULT-DISPLAY-001 (UX-Audit Befund 12): solange die Strategie nach
// einer Eingabeaenderung nicht neu berechnet wurde, duerfen die sichtbaren
// Ergebnisse nicht gueltig aussehen. Ergebnis-Karten werden gedimmt und tragen
// ein Badge "Stand: <Zeitpunkt der Berechnung> – nicht mehr aktuell"; das
// Banner zeigt die konkrete Aenderungsmeldung. Reine Darstellung -- keine
// Zahl wird veraendert oder ausgeblendet (das macht invalidateStrategyOutputs).
var STRATEGY_STALE_DEFAULT_NOTICE='Eingaben haben sich seit der letzten Berechnung geändert — bitte «Anlagestrategie berechnen» klicken.';
function strategyResultStampMs(){
  var a=strategyState&&strategyState.allocation;
  var ta=a&&(a.target_allocation||a);
  var raw=ta&&(ta.set_at||ta.created_at);
  if(raw){
    var iso=String(raw);
    // Server-Zeitstempel sind UTC; ohne Zonenangabe nicht als Lokalzeit lesen.
    if(/T\d{2}:\d{2}/.test(iso)&&!/(Z|[+-]\d{2}:?\d{2})$/.test(iso))iso+='Z';
    var ms=Date.parse(iso);
    if(isFinite(ms))return ms;
  }
  var local=Number(strategyState&&strategyState.lastGeneratedAt||0);
  return local>0?local:null;
}
function strategyStaleBadgeText(){
  var ms=strategyResultStampMs();
  if(ms==null)return 'Stand unbekannt – nicht mehr aktuell';
  var d=new Date(ms);
  var stamp=d.toLocaleDateString('de-CH',{day:'2-digit',month:'2-digit',year:'numeric'})+' '+d.toLocaleTimeString('de-CH',{hour:'2-digit',minute:'2-digit'});
  return 'Stand: '+stamp+' – nicht mehr aktuell';
}
function syncStrategyStaleView(){
  var notice=(strategyState&&strategyState.dirty&&strategyState.staleNotice)?String(strategyState.staleNotice):'';
  var banner=document.getElementById('al-dirty-banner');
  if(banner){
    banner.style.display=notice?'flex':'none';
    var body=document.getElementById('al-dirty-banner-body');
    if(body&&notice)body.textContent=notice;
  }
  // AA-UX-HONEST-FAN-001: Faecher-Beschriftung folgt dem Stale-Status.
  try{
    if(typeof charts!=='undefined'&&charts){
      if(charts.opt)charts.opt.update('none');
      if(charts.aaCurrent)charts.aaCurrent.update('none');
    }
  }catch(e){}
  if(typeof renderAaFanRangeSentence==='function')renderAaFanRangeSentence();
  if(typeof syncIstProjectionStrategyGate==='function')syncIstProjectionStrategyGate(); // H9
  if(typeof hasVisibleStrategyOutputs==='function'&&!hasVisibleStrategyOutputs()&&typeof buildDLegend==='function')buildDLegend(); // H6: Leerzustand nennt den Grund
  var page=document.getElementById('page-al');
  if(!page)return;
  var stale=!!notice&&hasVisibleStrategyOutputs();
  page.classList.toggle('aa-stale',stale);
  var label=stale?strategyStaleBadgeText():'';
  page.querySelectorAll('.alloc-top-grid>.card, .g2>.card:not(#al-planning-card)').forEach(function(card){
    var badge=null;
    for(var i=0;i<card.children.length;i++){
      if(card.children[i].classList.contains('aa-stale-badge')){badge=card.children[i];break;}
    }
    if(!stale){
      if(badge)badge.remove();
      return;
    }
    if(!badge){
      badge=document.createElement('div');
      badge.className='aa-stale-badge';
      badge.innerHTML='<span></span>';
      card.insertBefore(badge,card.firstChild);
    }
    badge.firstChild.textContent=label;
  });
}

function hasVisibleStrategyOutputs(){
  return !!(strategyState&&strategyState.allocation&&Array.isArray(strategyState.allocation.buckets)&&strategyState.allocation.buckets.length);
}

function clearPendingStrategyOutputs(){
  strategyState.pendingAllocation=null;
  strategyState.pendingRecommendation=null;
}

function finalizeStrategyOutputs(allocationResult,recommendationResult,wantsRecommendation,statusMessage){
  clearPendingStrategyOutputs();
  if(allocationResult)applyAllocationEngineResult(allocationResult);
  if(wantsRecommendation&&recommendationResult)applyRecommendationEngineResult(recommendationResult);
  strategyState.lastGeneratedAt=Date.now();
  strategyState.dirty=false;
  strategyState.staleNotice=null;
  syncPortfolioUmsetzenButtonVisibility();
  if(typeof syncStrategyStaleView==='function')syncStrategyStaleView();
  if(statusMessage)updateStrategyStatus(statusMessage,false);
}

function applyBufferedStrategyOutputs(wantsRecommendation,statusMessage){
  var allocationResult=strategyState.pendingAllocation||null;
  var recommendationResult=strategyState.pendingRecommendation||null;
  if(!allocationResult&&!recommendationResult){
    clearPendingStrategyOutputs();
    return false;
  }
  finalizeStrategyOutputs(allocationResult,recommendationResult,wantsRecommendation,statusMessage);
  return true;
}

function markStrategyDirty(message,invalidateOutputs,source){
  strategyState.dirtyOther=!!(strategyState.dirty&&strategyState.dirtyOther)||source!=='manual'; // N-934-03
  strategyState.dirty=true;
  clearPendingStrategyOutputs();
  if(invalidateOutputs&&!hasVisibleStrategyOutputs())invalidateStrategyOutputs();
  syncPortfolioUmsetzenButtonVisibility();
  if(message)updateStrategyStatus(message,false);
  // STALE-RESULT-DISPLAY-001: der Bannertext ist die konkrete Meldung des
  // Aufrufers (Bandbreiten, Praeferenzen, Risikoprofil, ...), nicht ein
  // statischer Sammeltext.
  strategyState.staleNotice=message||(typeof STRATEGY_STALE_DEFAULT_NOTICE==='string'?STRATEGY_STALE_DEFAULT_NOTICE:'Eingaben geändert: Strategie neu berechnen.');
  if(typeof syncStrategyStaleView==='function')syncStrategyStaleView();
  // P5c Fixrunde 1 (CTO): Strategietreue ohne Ausnahme -- Aenderungen rechnen nie
  // automatisch neu; neue Strategie nur per «Anlagestrategie berechnen».
}
function updateStrategyStatus(message,isError){
  // Live-Test 2026-11 M1: Meldung auch sichtbar auf der Portfolio-Seite (#po-status), nicht nur in der AA-Statuszeile
  var po=document.getElementById('po-status');
  if(po){po.textContent=String(message||'');po.style.display=message?'':'none';po.style.background=isError?'var(--neg-lt)':'var(--bg)';po.style.border='1px solid '+(isError?'rgba(139,30,30,0.25)':'var(--b1)');po.style.color=isError?'var(--neg)':'var(--n6)';}
  ['aa-pref-status','recipe-status'].forEach(function(id){var el=document.getElementById(id);if(el){el.textContent=message;el.style.color=isError?'var(--neg)':'var(--n4)';}});
}
var strategyCalcOverlayTimer=null;
var strategyCalcOverlayStep=0;
var STRATEGY_CALC_PRESENTATION_MS=7800;
var STRATEGY_CALC_STEP_MS=1750;
var strategyCalcLastSuccess=false;
var strategyCalcJourney=[
  {
    progress:'Mandat, Vermögensstruktur und bestehende Exposures werden geordnet...',
    copy:'Zuerst strukturieren wir das Beratungs- und Gesamtvermögen. So sieht der Kunde, dass nicht nur einzelne Titel, sondern der ganze Vermögenskontext in die Strategie einfliesst.'
  },
  {
    progress:'Cashflows, Kapitalereignisse und Ziele werden zeitlich abgestimmt...',
    copy:'Jetzt verbinden wir laufende Ein- und Ausgänge mit einmaligen Ereignissen wie 3a-, PK- oder FZK-Zuflüssen. Daraus entsteht ein realistischer Zielpfad statt einer statischen Soll-Quote.'
  },
  {
    progress:'Risikoprofil, House-Matrix und Leitplanken werden auf die Ziele gelegt...',
    copy:'Das Risikoprofil wirkt als disziplinierte Obergrenze. Gemeinsam mit House-Matrix und Bandbreiten bleibt die Strategie tragfähig und nachvollziehbar.'
  },
  {
    progress:'Monte-Carlo-Pfade, Rebalancing und Soll-Allokation werden verdichtet...',
    copy:'Zum Schluss prüfen wir die Strategie über Projektionen, Pfadrisiken und Zielerreichung. So entsteht eine nachvollziehbare individuelle Anlagestrategie statt einer blossen Standardallokation.'
  }
];
function delayMs(ms){
  return new Promise(function(resolve){setTimeout(resolve,ms);});
}
function strategyCalcFactsText(){
  var snapshot=currentAllocationInputSnapshot();
  var facts=[
    'Beratung '+(snapshot.advisoryRappen?formatRappen(snapshot.advisoryRappen,snapshot.wealthCurrency):'offen'),
    'Ziele '+String(snapshot.goalCount||0),
    'Laufend '+(snapshot.recurringNetCashflowRappen==null?'offen':formatSignedRappen(snapshot.recurringNetCashflowRappen,snapshot.cashflowCurrency)),
    'Risiko '+String(snapshot.riskLabel||'nicht gespeichert')+' ('+String(snapshot.riskStorageLabel||'offen')+')'
  ];
  return facts.join(' · ');
}
function setStrategyCalcButtonState(mode){
  var button=document.getElementById('btn-aa-calc');
  if(!button)return;
  button.classList.remove('is-loading','is-success');
  button.style.opacity='';
  button.style.pointerEvents='';
  button.disabled=false;
  if(mode==='loading'){
    button.disabled=true;
    button.style.pointerEvents='none';
    button.classList.add('is-loading');
    button.innerHTML='Strategie wird berechnet...';
    return;
  }
  if(mode==='success'){
    button.classList.add('is-success');
    button.innerHTML='Neu berechnet';
    return;
  }
  button.textContent='Anlagestrategie berechnen';
}
function pulseStrategyRefreshSuccess(){
  ['btn-aa-calc','aa-proj-compare','aa-opt-chart-wrap','at'].forEach(function(id){
    var el=document.getElementById(id);
    if(!el)return;
    el.classList.remove('calc-success-flash');
    void el.offsetWidth;
    el.classList.add('calc-success-flash');
    setTimeout(function(){el.classList.remove('calc-success-flash');},950);
  });
}
function renderStrategyCalcOverlay(step,progressText,copyText,statusText,percent){
  var cards=document.querySelectorAll('#strategy-calc-stages [data-calc-step]');
  var copy=document.getElementById('strategy-calc-copy');
  var progress=document.getElementById('strategy-calc-progress');
  var status=document.getElementById('strategy-calc-status');
  var facts=document.getElementById('strategy-calc-facts');
  var fill=document.getElementById('strategy-calc-fill');
  var safeStep=Math.max(0,Math.min(strategyCalcJourney.length-1,Number(step)||0));
  var safePercent=Math.max(8,Math.min(100,percent!=null?Number(percent||0):Math.round(((safeStep+1)/strategyCalcJourney.length)*100)));
  cards.forEach(function(card,idx){
    card.classList.toggle('active',idx===safeStep);
    card.classList.toggle('done',idx<safeStep);
    card.style.opacity=idx<safeStep?'0.78':'1';
  });
  if(copy){
    copy.textContent=copyText||strategyCalcJourney[safeStep].copy;
  }
  if(progress){
    progress.textContent=progressText||strategyCalcJourney[safeStep].progress;
  }
  if(status){
    status.textContent=statusText||('Schritt '+String(safeStep+1)+' von '+String(strategyCalcJourney.length));
  }
  if(facts){
    facts.textContent=strategyCalcFactsText();
  }
  if(fill){
    fill.style.width=String(safePercent)+'%';
  }
}
function stopStrategyCalcOverlayTimer(){
  if(strategyCalcOverlayTimer){
    clearInterval(strategyCalcOverlayTimer);
    strategyCalcOverlayTimer=null;
  }
}
function syncStrategyCalcProgress(step,progressText,copyText,statusText,percent){
  var overlay=document.getElementById('m-strategy-calc');
  if(!overlay||!overlay.classList.contains('open'))return;
  strategyCalcOverlayStep=Math.max(0,Math.min(strategyCalcJourney.length-1,Number(step)||0));
  renderStrategyCalcOverlay(strategyCalcOverlayStep,progressText,copyText,statusText,percent);
}
function openStrategyCalcOverlay(){
  strategyCalcOverlayStep=0;
  renderStrategyCalcOverlay(0,null,null,'Grundlage wird gelesen',10);
  om('m-strategy-calc');
  stopStrategyCalcOverlayTimer();
}
function closeStrategyCalcOverlay(){
  stopStrategyCalcOverlayTimer();
  var overlay=document.getElementById('m-strategy-calc');
  if(!overlay)return;
  overlay.dataset.locked='0';
  cm('m-strategy-calc');
  overlay.dataset.locked='1';
}
async function calculateInvestmentStrategy(){
  try{Error.stackTraceLimit=150;}catch(_diag){} // [DIAG 2026-06-12 temporaer] vollen Rekursions-Stack erfassen
  var startedAt=Date.now();
  strategyCalcLastSuccess=false;
  if(strategyState.loading){
    updateStrategyStatus('Strategie wird bereits berechnet...',false);
    return false;
  }
  setStrategyCalcButtonState('loading');
  openStrategyCalcOverlay();
  clearPendingStrategyOutputs();
  strategyState.deferVisualApply=true;
  try{
    var ok=await refreshStrategyData(true,false);
    if(ok){
      var remainingMs=Math.max(0,STRATEGY_CALC_PRESENTATION_MS-(Date.now()-startedAt));
      if(remainingMs>0)await delayMs(remainingMs);
    }
    stopStrategyCalcOverlayTimer();
    strategyCalcOverlayStep=strategyCalcJourney.length-1;
    if(ok){
      strategyCalcLastSuccess=true;
      renderStrategyCalcOverlay(strategyCalcOverlayStep,'Anlagestrategie ist aktualisiert. Projektion und Soll-Allokation wurden neu aufgebaut.','Die Strategie steht nun wieder auf dem aktuellen Stand von Vermögen, Cashflows, Zielen und Risikoprofil. Sie können die Wirkung jetzt direkt mit dem Kunden im Allokationsbild besprechen.','Berechnung abgeschlossen',100);
      await delayMs(650);
      closeStrategyCalcOverlay();
      // Backstop (2026-06-12): Der Strategie-Lauf war erfolgreich (Engine fertig,
      // Ergebnis gepuffert). Ein Fehler im VISUELLEN Apply (z.B. Chart-Rekursion)
      // darf den Lauf nicht als "gestoppt" markieren — Allocation/Tabellen sind
      // bereits gesetzt. Diagnose landet in der Konsole.
      try{
        applyBufferedStrategyOutputs(false,'Strategie live berechnet: '+new Date().toLocaleTimeString('de-CH',{hour:'2-digit',minute:'2-digit'}));
      }catch(__applyErr){
        try{
          var __am=String(__applyErr&&__applyErr.message||'');
          var __ast=String(__applyErr&&__applyErr.stack||'');
          var __af=__ast.split('\n').map(function(l){var m=l.match(/at\s+([A-Za-z0-9_$.<>]+)/);return m?m[1]:null;}).filter(Boolean);
          var __afq={};__af.forEach(function(f){__afq[f]=(__afq[f]||0)+1;});
          var __acyc=Object.keys(__afq).sort(function(a,b){return __afq[b]-__afq[a];}).slice(0,8).map(function(f){return f+'×'+__afq[f];}).join('  ·  ');
          console.error('VISUAL_APPLY_FAILED — Zyklus:',__acyc,'\n',__ast);
          updateStrategyStatus('Strategie berechnet — Darstellung unvollständig (Diagnose in Konsole): '+__acyc,false);
        }catch(_e){}
      }
      setStrategyCalcButtonState('success');
      pulseStrategyRefreshSuccess();
      try{showAppSuccess('Anlagestrategie aktualisiert',{title:'Berechnung abgeschlossen'});}catch(e){}
      setTimeout(function(){if(!strategyState.loading)setStrategyCalcButtonState('idle');},1800);
      return true;
    }
    renderStrategyCalcOverlay(strategyCalcOverlayStep,'Die Strategie konnte noch nicht vollständig berechnet werden.','Bitte prüfen Sie Mandat, Risikoprofil und Datenlage. Sobald die Grundlage vollständig ist, kann die Strategie erneut berechnet werden.','Berechnung unvollständig',100);
    await delayMs(1300);
    closeStrategyCalcOverlay();
    return false;
  }catch(e){
    stopStrategyCalcOverlayTimer();
    renderStrategyCalcOverlay(strategyCalcJourney.length-1,'Die Berechnung wurde unterbrochen.','Die Strategie konnte gerade nicht sauber fertiggestellt werden. Bitte prüfen Sie Verbindung und Mandatsdaten und starten Sie den Lauf erneut.','Berechnung gestoppt',100);
    var errDetail=(e&&e.detail?e.detail:(e&&e.message?e.message:'?'));
    // [DIAG 2026-06-12 temporaer] Stack-Overflow-Zyklus sichtbar machen (richtiger
    // Catch! Der Crash surfaced hier via applyBufferedStrategyOutputs). Zeigt die
    // haeufigsten Stack-Frames = den rekursiven Zyklus (oft Chart.js-intern).
    try{
      var __m=String(errDetail||'');
      if(__m.indexOf('call stack')>=0||__m.indexOf('Maximum call')>=0||__m.toLowerCase().indexOf('recursion')>=0){
        var __st=String(e&&e.stack||'');
        var __fr=__st.split('\n').map(function(l){var m=l.match(/at\s+([A-Za-z0-9_$.<>]+)/);return m?m[1]:null;}).filter(Boolean);
        var __fq={};__fr.forEach(function(f){__fq[f]=(__fq[f]||0)+1;});
        var __cyc=Object.keys(__fq).sort(function(a,b){return __fq[b]-__fq[a];}).slice(0,8).map(function(f){return f+'×'+__fq[f];}).join('  ·  ');
        try{console.error('STRATEGY_STACK_OVERFLOW — Zyklus:',__cyc,'\n',__st);}catch(_e){}
        errDetail='Stack-Overflow — Zyklus: '+(__cyc||'unbekannt');
      }
    }catch(_diag){}
    updateStrategyStatus('Strategie konnte nicht berechnet werden: '+errDetail,true);
    try{showAppError('Strategie konnte nicht berechnet werden: '+errDetail,{title:'Berechnung gestoppt'});}catch(noticeErr){}
    await delayMs(1300);
    closeStrategyCalcOverlay();
    return false;
  }finally{
    strategyState.deferVisualApply=false;
    clearPendingStrategyOutputs();
    if(!strategyCalcLastSuccess)setStrategyCalcButtonState('idle');
  }
}
function setCashflowSaveStatus(message,isError){
  var el=document.getElementById('cf-save-status');
  if(!el)return;
  var text=String(message||'').trim();
  if(!text){
    el.style.display='none';
    el.textContent='';
    return;
  }
  el.style.display='';
  el.textContent=text;
  el.style.color=isError?'var(--neg)':'var(--n6)';
  el.style.borderColor=isError?'rgba(185,28,28,0.18)':'var(--b1)';
  el.style.background=isError?'rgba(254,242,242,0.9)':'var(--bg)';
}
function setCashflowSaveButtonState(mode){
  var button=document.getElementById('btn-cf-save-state');
  if(!button)return;
  if(mode==='loading'){
    button.disabled=true;
    button.textContent='Speichert...';
    return;
  }
  button.disabled=false;
  button.textContent='Speichern';
}
async function saveCashflowsAndRefreshCurrentPath(){
  var cid=getActiveClientId();
  var mid=getActiveMandateId();
  if(!cid||!mid||isDemoClientId(cid)||isDemoMandateId(mid)){
    setCashflowSaveStatus('Im Demo-Modus gibt es keinen gespeicherten Live-Stand zum Aktualisieren. Bitte ein echtes Mandat öffnen.',true);
    return false;
  }
  setCashflowSaveButtonState('loading');
  setCashflowSaveStatus('Gespeicherter Stand aus Cashflows und Zielen wird in die Ist-Grafik übernommen...',false);
  try{
    var cashflowModal=document.getElementById('m-acf');
    if(cashflowModal&&cashflowModal.classList.contains('open')){
      await saveCashflow();
      if(cashflowModal.classList.contains('open')){
        setCashflowSaveStatus('Der offene Cashflow konnte noch nicht gespeichert werden. Bitte Angaben prüfen.',true);
        return false;
      }
    }
    var goalModal=document.getElementById('m-nz');
    if(goalModal&&goalModal.classList.contains('open')){
      var goalSaved=await saveGoal({deferRefresh:true});
      if(goalSaved!==true||goalModal.classList.contains('open')){
        setCashflowSaveStatus('Das offene Ziel konnte noch nicht gespeichert werden. Bitte Angaben prüfen.',true);
        return false;
      }
    }
    await Promise.all([
      refreshCashflowsUI(cid),
      refreshGoalsUI(mid),
      refreshInflowsUI(cid)
    ]);
    updateCfRiskContextSummary();
    refreshBaselineChartFromClientDataForced();
    renderCashflowProjection(activeClientCashflowProjection());
    markStrategyDirty('Cashflows & Ziele gespeichert: IST-Pfad aktualisiert. Portfolio und Soll-Allokation bitte bei Bedarf separat aktualisieren.',false);
    setCashflowSaveStatus('Gespeichert. Die Ist-Grafik basiert jetzt auf dem aktuellen Stand.',false);
    return true;
  }catch(e){
    setCashflowSaveStatus('Speichern wurde unterbrochen: '+String((e&&e.detail)||(e&&e.message)||'?'),true);
    return false;
  }finally{
    setCashflowSaveButtonState('idle');
  }
}
function renderPortfolioNeutralState(sub){setText('po-advisory-wealth','—');setText('po-total-footer','—');setText('po-price-quality','—');setText('po-price-quality-sub',sub||'Noch kein Portfolio geladen');setText('po-position-count','—');setText('po-average-ter','—');var note=document.getElementById('po-reserve-note');if(note){note.style.display='none';note.textContent='';}} // Live-Test 2026-11 M1: neutraler Lade-/Fehlerzustand statt Demo-Werte
function setPortfolioRefreshButtonState(mode){
  var button=document.getElementById('btn-po-refresh');
  if(!button)return;
  if(mode==='loading'){
    button.disabled=true;
    button.textContent='Portfolio wird generiert...';
    return;
  }
  button.disabled=false;
  button.textContent='Portfolio generieren';
}
function allocationPreferencesFromStoredAllocation(result){
  var raw=result&&result.target_allocation&&result.target_allocation.preferences_json;
  if(raw){
    try{
      var parsed=typeof raw==='string'?JSON.parse(raw):raw;
      if(parsed&&typeof parsed==='object'){
        return mergeAllocationPreferences(buildDefaultAllocationPreferences(),parsed);
      }
    }catch(e){
      console.warn('stored allocation preferences parse failed',e);
    }
  }
  return collectAllocationPreferencesFromUI();
}
function recommendationPreferencesForStoredAllocation(result){
  // PREF-CONTEXT-001: mit Praeferenz-Snapshot ist er serverseitig die einzige Quelle (null = Snapshot); ein abweichender UI-Stand wuerde mit 409 abgelehnt.
  if(result&&result.target_allocation&&result.target_allocation.preferences_json)return null;
  return allocationPreferencesFromStoredAllocation(result);
}
async function refreshPortfolioFromStoredState(){
  var mid=getActiveMandateId();
  if(!mid||isDemoMandateId(mid)){
    updateStrategyStatus('Im Demo- oder lokalen Modus gibt es kein gespeichertes Portfolio zum Aktualisieren.',true);
    return false;
  }
  if(strategyState.loading)return false;
  var hadPendingChanges=!!strategyState.dirty;
  setPortfolioRefreshButtonState('loading');
  try{
    strategyState.loading=true;
    var riskState=await ensureStrategyReadyRiskForMandate(mid);
    if(!riskState.risk){
      updateStrategyStatus(riskState.message||'Aktuelles Risikoprofil fehlt. Bitte zuerst auf der Seite Risikoprofil speichern.',true);
      return false;
    }
    strategyState.risk=riskState.risk;
    updateStrategyStatus(hadPendingChanges
      ? 'Gespeichertes Portfolio wird generiert. Offene Änderungen bleiben ausstehend.'
      : 'Portfolio wird aus dem gespeicherten Stand generiert.',false);
    var allocation=await loadCurrentAllocationResult(mid);
    if(!allocation){
      if(!hasVisibleStrategyOutputs())invalidateStrategyOutputs();
      updateStrategyStatus('Noch keine gespeicherte Portfolio-Allokation vorhanden. Bitte zuerst «Anlagestrategie berechnen» ausführen.',false);
      return false;
    }
    var recommendation=await loadCurrentRecommendationResult(mid);
    clearPendingStrategyOutputs();
    if(!applyAllocationEngineResult(allocation))return false;
    // Live-Test 2026-11 H4: Entwurf/kein Vorschlag -> echter Neulauf (aktuelles Universum); freigegeben ('Final', hat Vorrang) -> nicht still ueberschreiben, klar melden
    var keptReleased=String(recommendation&&recommendation.run&&recommendation.run.result_status||'')==='Final', regenerated=false;
    if(!keptReleased){
      var allocationId=allocation&&allocation.target_allocation&&allocation.target_allocation.id;
      if(!allocationId){updateStrategyStatus('Soll-Allokation geladen, aber ohne technische ID. Portfolio kann nicht generiert werden.',true);return false;}
      updateStrategyStatus('Portfolio wird mit dem aktuellen Fonds-Universum neu generiert...',false);
      var recommendationPrefs=recommendationPreferencesForStoredAllocation(allocation);
      var recommendationDepotBank=getInputValue('recipe-depot-bank')||null;
      recommendation=await API.post('/mandates/'+mid+'/recommendations/generate',{preferences:recommendationPrefs,target_allocation_id:allocationId,run_type:'Optimizer',depot_bank:recommendationDepotBank});
      if(String(mid)!==String(getActiveMandateId()||'')){
        console.warn('stale portfolio recommendation result ignored', {requested:mid, active:getActiveMandateId()});
        return false;
      }
      regenerated=true;
    }
    if(recommendation){
      applyRecommendationEngineResult(recommendation);
    }else{
      strategyState.recommendation=null;
      renderPortfolioRebalancingSummary(null,null,[]);
      renderRecommendationWarnings(allocation.warnings||[],{},null,[]);
      renderPortfolioSections([]);
      setText('po-price-quality','Ausstehend');
      setText('po-price-quality-sub','Keine gespeicherte Portfolio-Empfehlung');
      setText('po-position-count','0');
      setText('po-average-ter','—');
    }
    strategyState.lastGeneratedAt=Date.now();
    strategyState.dirty=hadPendingChanges;
    var dirtyBanner=document.getElementById('al-dirty-banner');
    if(dirtyBanner)dirtyBanner.style.display=hadPendingChanges?'':'none';
    var _hhmm=new Date().toLocaleTimeString('de-CH',{hour:'2-digit',minute:'2-digit'});
    updateStrategyStatus(keptReleased?'Kein Neulauf: Der freigegebene Portfolio-Vorschlag wird unverändert angezeigt. Für einen Neulauf (z. B. nach Anpassung des Fonds-Universums) bitte «Anlagestrategie berechnen» ausführen.':(hadPendingChanges?('Portfolio neu generiert ('+_hhmm+', aktuelles Fonds-Universum). Neue Eingaben wirken erst nach «Anlagestrategie berechnen».'):('Portfolio neu generiert: '+_hhmm+' (aktuelles Fonds-Universum)')),false);
    return regenerated||keptReleased;
  }catch(e){
    updateStrategyStatus('Portfolio konnte nicht generiert werden: '+String((e&&e.detail)||(e&&e.message)||'?'),true);if(!strategyState.recommendation)renderPortfolioNeutralState('Portfolio konnte nicht generiert werden');
    return false;
  }finally{
    strategyState.loading=false;
    setPortfolioRefreshButtonState('idle');
  }
}

// Sprint U-P11b (2026-05-22): Live-EOD-Preise via Marktdaten-Aggregator
async function refreshLivePricesForMandate(){
  var mid=getActiveMandateId();
  if(!mid){
    if(window.showAppError)showAppError('Bitte zuerst ein Mandat öffnen.');
    else uiAlert({level:'error',message:'Bitte zuerst ein Mandat öffnen.'});
    return false;
  }
  if(typeof isDemoMandateId==='function' && isDemoMandateId(mid)){
    updateStrategyStatus('Im Demo-Modus gibt es keine Live-Preise.',true);
    return false;
  }
  var btn=document.getElementById('btn-po-live-prices');
  if(btn){btn.disabled=true; btn.textContent='Lade Preise…';}
  try{
    var summary=await API.post('/mandates/'+encodeURIComponent(mid)+'/portfolio/refresh-prices',{});
    var processed=Number(summary&&summary.processed||0);
    var updated=Number(summary&&summary.updated||0)+Number(summary&&summary.inserted||0);
    var unchanged=Number(summary&&summary.unchanged||0);
    var failed=Number(summary&&summary.failed||0);
    var msg='Live-Preise: '+processed+' Produkte geprüft, '+updated+' aktualisiert, '+unchanged+' unverändert';
    if(failed) msg+=', '+failed+' Fehler';
    if(summary&&summary.warnings&&summary.warnings.length) msg+=' · '+summary.warnings[0];
    if(window.showAppSuccess) showAppSuccess(msg, {title:'Marktdaten'});
    else updateStrategyStatus(msg, false);
    // Portfolio neu laden, damit die neuen Preise im Bestand sichtbar werden
    await refreshPortfolioFromStoredState();
    return true;
  }catch(e){
    var reason=(e&&(e.detail||e.message))||'unbekannter Fehler';
    updateStrategyStatus('Live-Preise konnten nicht geladen werden: '+reason, true);
    if(window.showAppError) showAppError('Live-Preise: '+reason);
    return false;
  }finally{
    if(btn){btn.disabled=false; btn.textContent='Live-Preise';}
  }
}

// CASHFLOW-GOAL-INCLUDE-TOGGLE-001: Switch neben jeder manuellen Cashflow-
// Zeile ein-/ausschliesst sie aus allen Berechnungen (Summary/Projektion/
// Engine/PDF), ohne sie zu loeschen -- Zeile bleibt sichtbar, nur ausgegraut
// (siehe .is-excluded-CSS). Im Demo-Modus (kein echter Client) nur lokal am
// DOM gespiegelt, da Demo-Zeilen kein Backend-Pendant haben.
function wireCashflowIncludeSwitches(container,cid){
  Array.prototype.forEach.call((container||document.createElement('div')).querySelectorAll('.cf-row[data-cfid] .inc-switch-input'),function(input){
    input.onchange=function(){
      toggleCashflowIncluded(input,cid);
    };
  });
}
function toggleCashflowIncluded(input,cid){
  var row=input&&input.closest?input.closest('.cf-row[data-cfid]'):null;
  var cfId=row?row.getAttribute('data-cfid'):null;
  if(!cfId)return;
  var included=!!input.checked;
  var activeCid=cid||getActiveClientId();
  var isDemo=isDemoClientId(cfId)||isDemoClientId(activeCid);
  if(row)row.classList.toggle('is-excluded',!included);
  if(isDemo)return;
  if(!activeCid){console.error('toggleCashflowIncluded PUT skipped: no active client id');return;}
  // RACE-FIX (2026-10-08, Nutzer-Meldung "kann nicht sauber ein-/ausschalten"):
  // waehrend PUT+Refresh laufen (refreshCashflowsUI macht mehrere sequentielle
  // API-Calls + Chart-Rebuild, kann spuerbar dauern) wird der Switch disabled,
  // damit ein zweiter, ungeduldiger Klick in dieser Zeit NICHT den gerade
  // gesendeten Toggle wieder rueckgaengig macht -- genau dieses Muster (zwei
  // PUTs <1s auseinander, die sich gegenseitig aufheben) wurde live in den
  // Backend-Logs beobachtet. Erfolgsfall: refreshCashflowsUI ersetzt die
  // ganze Zeile inkl. Input durch ein frisches, automatisch enabled Element
  // -- kein explizites Re-Enable noetig. Fehlerfall: dasselbe Input bleibt
  // bestehen, muss explizit wieder enabled werden.
  input.disabled=true;
  API.put('/clients/'+activeCid+'/cashflows/'+cfId,{is_included:included})
    .then(function(){
      currentCashflows=(currentCashflows||[]).map(function(c){
        if(c&&String(c.id||'')===String(cfId))return Object.assign({},c,{is_included:included?1:0});
        return c;
      });
      updateCfRiskContextSummary();
      markStrategyDirty(included?'Cashflow wieder eingeschlossen: Ist-Pfad aktualisiert.':'Cashflow vorübergehend ausgeschlossen: Ist-Pfad aktualisiert.', false);
      refreshCashflowsUI(activeCid);
    })
    .catch(function(e){
      console.error('toggleCashflowIncluded PUT failed:',e.status,e.message);
      if(row)row.classList.toggle('is-excluded',included);
      input.checked=!included;
      input.disabled=false;
    });
}
async function dcf(btn){
  var row=btn&&btn.closest?btn.closest('.cf-row'):null,cfId=row?row.dataset.cfid:null;
  var cid=getActiveClientId();
  var isDemo=isDemoClientId(cfId)||isDemoClientId(cid);
  if(!(await uiConfirm(isDemo?'Eintrag entfernen (Demo)?':'Cashflow wirklich löschen?')))return;
  if(!isDemo){
    if(!cid){console.error('dcf DELETE skipped: no active client id');return;}
    API.del('/clients/'+cid+'/cashflows/'+cfId)
      .then(async function(){
        await refreshCashflowsUI(cid);
        updateCfRiskContextSummary();
        markStrategyDirty('Cashflow gelöscht: Ist-Pfad aktualisiert. Soll-Allokation bei Bedarf separat aktualisieren.', false);
      })
      .catch(function(e){console.error('dcf DELETE failed:',e.status,e.message);});
  }else if(row)row.remove();
}
async function dg(btn){
  var g=btn&&btn.closest?btn.closest('.goal'):null,gId=g?g.dataset.goalid:null;
  var mid=getActiveMandateId();
  var isDemo=isDemoClientId(gId)||isDemoMandateId(mid);
  if(!(await uiConfirm(isDemo?'Ziel entfernen (Demo)?':'Ziel wirklich löschen?')))return;
  if(!isDemo){
    if(!mid){console.error('dg DELETE skipped: no active mandate id');return;}
    API.del('/mandates/'+mid+'/goals/'+gId)
      .then(async function(){
        currentGoals=(currentGoals||[]).filter(function(goal){return String(goal.id||'')!==String(gId||'');});
        await refreshGoalsUI(mid);
        updateCfRiskContextSummary();
        markStrategyDirty('Ziel gelöscht: Ist-Grafik und Zielsicht aktualisiert. Soll-Allokation bei Bedarf separat aktualisieren.', false);
      })
      .catch(function(e){console.error('dg DELETE failed:',e.status,e.message);});
  }else{
    currentGoals=(currentGoals||[]).filter(function(goal){return String(goal.id||'')!==String(gId||'');});
    renderGoalList(currentGoals,true);
  }
}
// CASHFLOW-GOAL-INCLUDE-TOGGLE-001: siehe identischer Kommentar auf
// toggleCashflowIncluded -- gleiche Semantik fuer Ziele.
function toggleGoalIncluded(input){
  var card=input&&input.closest?input.closest('.goal[data-goalid]'):null;
  var gId=card?card.getAttribute('data-goalid'):null;
  if(!gId)return;
  var included=!!input.checked;
  var mid=getActiveMandateId();
  var isDemo=isDemoClientId(gId)||isDemoMandateId(mid);
  if(card)card.classList.toggle('is-excluded',!included);
  if(isDemo){
    currentGoals=(currentGoals||[]).map(function(goal){
      if(goal&&String(goal.id||'')===String(gId))return Object.assign({},goal,{is_included:included?1:0});
      return goal;
    });
    return;
  }
  if(!mid){console.error('toggleGoalIncluded PUT skipped: no active mandate id');return;}
  // RACE-FIX: siehe identischer Kommentar auf toggleCashflowIncluded.
  input.disabled=true;
  API.put('/mandates/'+mid+'/goals/'+gId,{is_included:included})
    .then(async function(){
      currentGoals=(currentGoals||[]).map(function(goal){
        if(goal&&String(goal.id||'')===String(gId))return Object.assign({},goal,{is_included:included?1:0});
        return goal;
      });
      updateCfRiskContextSummary();
      markStrategyDirty(included?'Ziel wieder eingeschlossen: Zielsicht aktualisiert.':'Ziel vorübergehend ausgeschlossen: Zielsicht aktualisiert.', false);
      await refreshGoalsUI(mid);
    })
    .catch(function(e){
      console.error('toggleGoalIncluded PUT failed:',e.status,e.message);
      if(card)card.classList.toggle('is-excluded',included);
      input.checked=!included;
      input.disabled=false;
    });
}
function renderPortfolioSections(positions){
  var wrap=document.getElementById('po-portfolio-sections');
  if(!wrap)return;
  var items=Array.isArray(positions)?positions.slice():[];
  currentPortfolioPositions=items.slice();
  if(typeof renderSampleProductWarning==='function')renderSampleProductWarning(items);
  if(!items.length){
    portfolioExpandedRows={};
    portfolioTechnicalExpandedRows={};
    // Bug-#5 (2026-06-07): Leerzustand-Zelle in 4-Spalten-Grid (ohne Massnahme).
    wrap.innerHTML='<div class="ps"><div class="prow"><div class="prow-main" style="cursor:default"><div><div class="pname">Noch keine Produktempfehlungen</div><div class="pdet">Bitte Strategie berechnen.</div></div><div class="pclass"><span class="tag tn">Leer</span></div><div class="pval">'+escapeHtml(formatRappen(0))+'</div><div class="pval">0%</div></div></div></div>';
    return;
  }
  var totalPortfolio=items.reduce(function(sum,row){return sum+portfolioMarketValueRappen(row);},0);
  var groups={};
  items.forEach(function(item){
    var key=assetDisplayName(item.asset_class||'Portfolio');
    if(!groups[key])groups[key]=[];
    groups[key].push(item);
  });
  // N-894-14: Gruppenanteile gemeinsam apportioniert (wie Soll-Tabellen, Summe 100.0 %).
  var groupPct=AresRounding.bucketPctMap(Object.keys(groups).map(function(g){var st=groups[g].reduce(function(a,r){return a+portfolioMarketValueRappen(r);},0);return {asset_class:g,target_weight_bps:totalPortfolio>0?Math.round(st/totalPortfolio*10000):0};}),{typography:'screen'});
  wrap.innerHTML=Object.keys(groups).map(function(group){
    var rows=groups[group];
    var subtotal=rows.reduce(function(sum,row){return sum+portfolioMarketValueRappen(row);},0);
    var groupWeightBps=totalPortfolio>0?Math.round(subtotal/Math.max(1,totalPortfolio)*10000):0;
    var rowHtml=rows.map(function(row,index){
      var rowKey=String(row.id||row.position_id||row.product_id||row.isin||(group+'-'+index));
      var isExpanded=!!portfolioExpandedRows[rowKey];
      var techExpanded=!!portfolioTechnicalExpandedRows[rowKey];
      var marketValue=portfolioMarketValueRappen(row);
      var targetAmountRappen=Number(row.target_amount_rappen||0);
      var targetWeightBps=Number(row.target_weight_bps||0);
      var metaBits=[];
      if(row.sub_asset_class)metaBits.push(String(row.sub_asset_class));
      if(row.currency)metaBits.push(String(row.currency));
      metaBits.push('TER '+fmtPct((Number(row.ter_bps||0)),2));
      if(typeof isSampleProduct==='function'&&isSampleProduct(row))metaBits.push('Musterprodukt – nicht zur Umsetzung');
      var symbolLabel=row.symbol?String(row.symbol)+(row.exchange_code?(' / '+String(row.exchange_code)):''):'n/a';
      var lookupLabel=row.lookup_mode==='proxy'
        ? 'Proxy '+String(row.lookup_symbol||'')
        : (row.lookup_mode==='synthetic_par'
          ? 'Synthetischer Par-Wert'
          : (row.lookup_mode==='direct'&&row.lookup_symbol?'Direkter Lookup '+String(row.lookup_symbol):'n/a'));
      var livePriceLabel=row.latest_price_rappen!==null&&row.latest_price_rappen!==undefined
        ? formatRappen(row.latest_price_rappen,row.currency)
        : 'n/a';
      var refPriceLabel=row.reference_price_rappen!==null&&row.reference_price_rappen!==undefined
        ? formatRappen(row.reference_price_rappen,row.currency)
        : 'n/a';
      var targetBarPct=targetWeightBps?Math.max(4,Math.round(Math.abs(targetWeightBps)/Math.max(targetWeightBps,100)*100)):0;
      // Bug-#5 (2026-06-07): Portfolio-Tab = SOLL-Vorschlag aus der SAA.
      // Marktwert-/Gewicht-Spalten zeigen den ZIELbetrag bzw. das
      // Soll-Gewicht (target_amount_rappen / target_weight_bps), nicht
      // den Drift gegen die IST-Allokation. Drift/PnL/Massnahmen-Spalte
      // entfaellt — gehoert in den Depot-Check.
      var displayAmountRappen=targetAmountRappen||marketValue;
      return '<div class="prow'+(isExpanded?' open':'')+'">'
        + '<div class="prow-main" onclick="togglePortfolioPositionDetail(decodeURIComponent(\''+encodeURIComponent(rowKey)+'\'))">'
        + '<div><div class="pname">'+escapeHtml(row.product_name||'Produkt')+'</div><div class="pdet">'+escapeHtml(metaBits.join(' · ')||'Preisstand wird vorbereitet')+'</div></div>'
        + '<div class="pclass"><span class="tag tn">'+escapeHtml(assetDisplayName(row.sub_asset_class||row.asset_class||'Titel'))+'</span></div>'
        + '<div class="pval">'+escapeHtml(formatRappen(displayAmountRappen))+'</div>'
        + '<div class="pval">'+escapeHtml(formatBpsPercent(targetWeightBps))+'</div>'
        + '</div>'
        + '<div class="prow-detail"><div class="pdetail-grid">'
        + '<div class="pdetail-item"><strong>Soll-Anteil</strong><div class="pdetail-bars"><div class="pdetail-bar"><span>Soll</span><div class="pdetail-track"><div class="pdetail-fill" style="width:'+String(targetBarPct)+'%;background:var(--g4)"></div></div><span>'+escapeHtml(formatBpsPercent(targetWeightBps))+'</span></div></div></div>'
        + '<div class="pdetail-item"><strong>Zielbetrag</strong>'+escapeHtml(formatRappen(displayAmountRappen))+'</div>'
        + '<div class="pdetail-item"><strong>Kosten</strong>TER p.a.: '+escapeHtml(fmtPct((Number(row.ter_bps||0)),2))+'<br>Kosten auf Zielvolumen: '+escapeHtml(formatRappen(Math.round(displayAmountRappen*Number(row.ter_bps||0)/10000)))+' p.a.</div>'
        + '</div>'
        + '<div style="display:flex;justify-content:flex-end;margin-top:10px"><button class="btn" type="button" onclick="event.stopPropagation();togglePortfolioTechnicalDetail(decodeURIComponent(\''+encodeURIComponent(rowKey)+'\'))">'+(techExpanded?'Technische Details ausblenden':'Technische Details anzeigen')+'</button></div>'
        + (techExpanded
          ? ('<div style="margin-top:10px;border-top:1px solid var(--b1);padding-top:10px"><div class="pdetail-grid">'
            + '<div class="pdetail-item"><strong>Produktdaten</strong>ISIN: '+escapeHtml(row.isin||'n/a')+'<br>Symbol: '+escapeHtml(symbolLabel)+'<br>FIGI: '+escapeHtml(row.figi||'n/a')+'</div>'
            + '<div class="pdetail-item"><strong>Preisstand</strong>Live: '+escapeHtml(livePriceLabel)+(row.latest_price_date?' · '+escapeHtml(String(row.latest_price_date)):'')+'<br>Referenz: '+escapeHtml(refPriceLabel)+(row.reference_price_date?' · '+escapeHtml(String(row.reference_price_date)):'')+'<br>Frische: '+(row.price_age_days!==null&&row.price_age_days!==undefined?escapeHtml((row.price_is_fresh?'Frisch':'Alt')+' · '+String(row.price_age_days)+' Tage'):'n/a')+'</div>'
            + '<div class="pdetail-item"><strong>Quelle</strong>Preisquelle: '+escapeHtml(lookupLabel)+'</div>'
            + '</div></div>')
          : '')
        + '</div></div>';
    }).join('');
    return '<div class="ps"><div class="psh"><span class="psn">'+escapeHtml(group)+'</span><div class="psr"><span class="psp">'+escapeHtml(groupPct[group]||formatBpsPercent(groupWeightBps))+'</span><span class="psc">'+escapeHtml(formatRappen(subtotal))+'</span></div></div>'+rowHtml+'<div class="ptot"><span style="font-size:12px;font-weight:600">Total '+escapeHtml(group)+'</span><span style="font-size:12px;font-weight:600">'+escapeHtml(formatRappen(subtotal))+'</span></div></div>';
  }).join('');
}
function renderRecommendationWarnings(warnings,marketDataQuality,live,positions){
  var box=document.getElementById('po-engine-warnings');
  if(!box)return;
  var items=Array.isArray(warnings)?warnings.filter(Boolean):[];
  var quality=marketDataQuality||{};
  var rebalance=live||null;
  var rows=Array.isArray(positions)?positions:[];
  var referencePendingCount=rows.filter(function(row){
    return row && !String(row.reference_data_provider||'').trim();
  }).length;
  if(rebalance&&Number(rebalance.holding_positions_count||0)>0)items.unshift('Echte Depotbestände aktiv: '+String(rebalance.holding_positions_count)+' Position(en) werden direkt aus hinterlegten Holdings bewertet.');
  if(rebalance&&Number(rebalance.implied_positions_count||0)>0)items.unshift('Bestandsabgleich offen: '+String(rebalance.implied_positions_count)+' Position(en) nutzen für Drift noch die implizite Rezept-Rekonstruktion.');
  if(referencePendingCount>0)items.unshift('Referenzdaten offen: '+String(referencePendingCount)+' Produkt(e) im aktuellen Rezept sind noch nicht über EODHD angereichert.');
  if(Number(quality.proxy_lookup_products_count||0)>0)items.unshift('Proxy-Marktdaten aktiv: '+String(quality.proxy_lookup_products_count)+' Produkt(e) werden über liquide Stellvertreter bewertet.');
  if(Number(quality.synthetic_lookup_products_count||0)>0)items.unshift('Par-Bewertung aktiv: '+String(quality.synthetic_lookup_products_count)+' Cash-/Festgeld-Produkt(e) werden synthetisch zum Nominalwert geführt.');
  if(Number(quality.stale_products_count||0)>0)items.unshift('Marktdaten veraltet: '+String(quality.stale_products_count)+' Produkt(e) älter als '+String(quality.stale_after_days||5)+' Tage.');
  if(Number(quality.missing_price_count||0)>0)items.unshift('Marktdaten unvollständig: '+String(quality.missing_price_count)+' Produkt(e) ohne Preis.');
  if(Number(quality.mapping_gap_count||0)>0)items.unshift('Mapping-Lücke: '+String(quality.mapping_gap_count)+' Produkt(e) ohne Symbol/Lookup.');
  var internalItems=items.slice();
  var clientItems=[];
  if(rebalance&&Number(rebalance.holding_positions_count||0)>0){
    clientItems.push('Bestehende Depotpositionen wurden in der Umsetzung berücksichtigt.');
  }
  if(Number(quality.synthetic_lookup_products_count||0)>0){
    clientItems.push('Cash- und Festgeldpositionen werden in der Umsetzung zum Nominalwert geführt.');
  }
  var hasPortfolioContext=rows.length>0||(rebalance&&(
    Number(rebalance.holding_positions_count||0)>0||Number(rebalance.implied_positions_count||0)>0
  ));
  if(!internalItems.length&&hasPortfolioContext){
    clientItems.push('Produktliste und Zielgewichte sind für die Umsetzung vorbereitet.');
  }
  try{
    box.dataset.internalImplementationNotes=JSON.stringify(internalItems);
  }catch(_err){
    box.dataset.internalImplementationNotes='';
  }
  if(typeof strategyState!=='undefined'&&strategyState)strategyState.internalImplementationNotes=internalItems.slice();
  items=clientItems;
  if(!items.length){
    box.style.display='none';
    box.innerHTML='';
    return;
  }
  box.style.display='block';
  box.style.background='#f0fdf4';
  box.style.border='1px solid rgba(22,101,52,0.18)';
  box.innerHTML='<div style="font-size:12px;font-weight:700;letter-spacing:0.05em;text-transform:uppercase;color:#166534;margin-bottom:6px">Umsetzungshinweise</div>'
    + items.map(function(item){
      return '<div style="font-size:12px;color:#166534;line-height:1.5;margin-top:3px">&bull; '+escapeHtml(item)+'</div>';
    }).join('');
}
function renderStrategySummary(){
  var allocation=strategyState.allocation;
  if(!allocation)return;
  var risk=currentPersistedRiskForMandate(getActiveMandateId());
  var recommendation=strategyState.recommendation||null;
  var advisoryChf=Number(allocation.advisory_wealth_rappen||0)/100;
  var totalChf=Number(allocation.total_wealth_rappen||0)/100;
  var sim=simulationPayload(allocation);
  var projectedRappen=strategyMedianProjectionRappen(allocation);
  renderSimulationHorizonInfo(allocation);
  var goalSuccess=goalSuccessSummary(allocation.goal_analysis||[]);
  if(risk){
    setText('sr-risk-score',fmtNumber(Number(risk.final_score_x10||0)/10,0)+' / 10');
    setText('sr-risk-profile',risk.final_profile||'Nicht definiert');
    var ovr=document.getElementById('sr-ovr-badge');
    if(ovr)ovr.style.display=Number(risk.is_overridden||0)?'block':'none';
  }
  setText('sr-wealth',formatCompactCHF(advisoryChf));
  setText('sr-wealth-share',totalChf?AresRounding.formatPercent(advisoryChf/Math.max(1,totalChf)*100,0,{typography:'screen'})+' des Reinvermögens':'Kein Gesamtvermögen verfügbar');
  setGoalSuccessTile(goalSuccess);
  setText('sr-goal-sub',goalSuccessSubText(goalSuccess));
  setText('kpi-goal-score',goalSuccessTileText(goalSuccess));
  setText('kpi-goal-sub',goalSuccessSubText(goalSuccess));
  setText('sr-proj-wealth',formatCompactCHF(projectedRappen/100));
  setText('sr-proj-sub',sim?('Simulation bis '+projectionHorizonYearLabel(sim)):'Nach Umsetzung Soll');
  var srProjValue=document.getElementById('sr-proj-wealth');
  if(srProjValue&&srProjValue.previousElementSibling){
    srProjValue.previousElementSibling.textContent=(projectionHorizonYearLabel(sim)?('Prognose '+projectionHorizonYearLabel(sim)):'Prognose');
  }
  if(typeof markProjectionDepletion==='function')markProjectionDepletion('sr-proj-wealth',projectedRappen,allocation);
  setText('sr-strategy-name',risk&&risk.final_profile?risk.final_profile:'Nicht definiert');
  setText('sr-horizon',risk&&risk.investment_horizon_years?(risk.investment_horizon_years+' Jahre'):'Langfristig');
  var bars=document.getElementById('sr-allocation-bars');
  if(bars){
    bars.innerHTML=(allocation.buckets||[]).map(function(bucket){
      var pct=Math.max(0,Math.min(100,Math.round(Number(bucket.target_weight_bps||0)/100)));
      return '<div style="display:flex;align-items:center;gap:6px"><span style="font-size:12px;width:90px;color:var(--n6)">'+escapeHtml(assetDisplayName(bucket.asset_class))+'</span><div style="flex:1;height:6px;background:var(--bg2);border-radius:3px"><div style="width:'+pct+'%;height:100%;background:var(--n5);border-radius:3px"></div></div><span style="font-size:12px;font-weight:500;color:var(--n7);width:40px;text-align:right">'+sollPct(bucket.asset_class,bucket.target_weight_bps,allocation.buckets)+'</span></div>';
    }).join('');
  }
  var goals=document.getElementById('sr-goal-priority-list');
  if(goals){
    goals.innerHTML=(allocation.goal_analysis||[]).slice(0,3).map(function(goal){
      var color=goalStatusView(goal).tone;
      return '<div style="display:flex;justify-content:space-between;align-items:flex-start;gap:12px;padding:6px 8px;background:var(--bg);border-radius:var(--r);border:1px solid var(--b1)"><div><div><span style="font-size:12px;font-weight:600;color:var(--n5);margin-right:6px">RANG '+escapeHtml(goal.rank)+'</span><span style="font-size:12px;color:var(--n8)">'+escapeHtml(goal.label||'Ziel')+'</span></div>'+goalEvaluationNoteHtml(goal,true)+'</div><span style="font-size:12px;color:'+color+';font-weight:500">'+formatRappen(goal.target_amount_rappen||0,mandateCurrency())+'</span></div>';
    }).join('');
  }
}
function renderSrImplementationDecision(entry){
  var steps=document.getElementById('sr-implementation-steps');
  if(!steps)return;
  var allocation=strategyState.allocation||null;
  var recommendation=strategyState.recommendation||null;
  var activeEntry=entry
    || (currentReviewState&&Array.isArray(currentReviewState.logs)?currentReviewState.logs.find(function(e){
      return e&&(e.status==='Beschlossen'||e.status==='Empfohlen');
    }):null)
    || ((currentReviewState&&Array.isArray(currentReviewState.logs)&&currentReviewState.logs.length)?currentReviewState.logs[0]:null);
  var driftItems=reviewStrategyComparisonRows(allocation).map(function(item){
    item.meta=reviewBandStateMeta({current_weight_bps:item.currentWeightBps,target_weight_bps:item.targetWeightBps,band_min_bps:item.bandMinBps,band_max_bps:item.bandMaxBps},item.assetKey);
    return item;
  }).filter(function(item){return item.meta.tagClass!=='tg'||Math.abs(Number(item.deltaWeightBps||0))>=200;})
    .sort(function(a,b){return Math.abs(Number(b.deltaWeightBps||0))-Math.abs(Number(a.deltaWeightBps||0))});
  var live=liveRebalancingPayload(allocation)||liveRebalancingPayload(recommendation);
  // 2026-07-24: Handelsliste nur bei Ausfuehrungsbefugnis (Vermoegensverwaltung).
  var isDiscretionary=_reviewIsDiscretionaryMandate();
  var hasTradeList=isDiscretionary&&!!(live&&Array.isArray(live.position_drifts)&&live.position_drifts.some(function(row){return String(row&&row.rebalance_action_code||'')!=='HOLD';}));
  // 2026-08-06 (User-Direktive: "komplett verschiedene HUDS"): WM-Karten sind
  // nummerierte Umsetzungsschritte mit Handelsverb (Reduzieren/Aufstocken/
  // Beobachten fuer illiquide Klassen); Consulting-Karten sind unnummerierte
  // Empfehlungszeilen ohne Handelsverb -- reviewBandStateMeta() liefert dafuer
  // bereits eine mandatstyp-bewusste Beschreibung (.action), z.B. "Empfehlung
  // anpassen" statt "Rebalancing erforderlich".
  var titleEl=document.getElementById('sr-implementation-title');
  var subEl=document.getElementById('sr-implementation-sub');
  if(titleEl)titleEl.textContent=isDiscretionary?'Was wir heute umsetzen':'Unsere Empfehlung im Detail';
  if(subEl)subEl.textContent=isDiscretionary?'Konkrete Massnahmen aus dem heutigen Gespräch':'Empfehlung pro Anlageklasse, zur Besprechung mit dem Kunden';
  var cards=[];
  if(driftItems.length){
    driftItems.slice(0,3).forEach(function(item,idx){
      if(isDiscretionary){
        // Illiquide Anlageklassen (Immobilien) sind nicht "reduzierbar/aufstockbar"
        // per Transaktion -- neutrale Beobachtungs-Sprache statt Handelsverb.
        var verb=_reviewIsIlliquidAssetClass(item.assetKey)?'Beobachten':(Number(item.deltaWeightBps||0)>0?'Reduzieren':'Aufstocken');
        cards.push('<div style="border:1px solid var(--b1);border-radius:var(--r2);padding:10px">'
          +'<div style="display:flex;align-items:center;gap:6px;margin-bottom:6px"><div style="width:20px;height:20px;border-radius:50%;background:'+item.meta.tone+';color:#fff;font-size:12px;font-weight:600;display:flex;align-items:center;justify-content:center">'+String(idx+1)+'</div><span style="font-size:12px;font-weight:500;color:var(--n8)">'+escapeHtml(verb)+'</span></div>'
          +'<div style="font-size:12px;color:var(--n8);font-weight:500;margin-bottom:3px">'+escapeHtml(item.assetClass)+'</div>'
          +'<div style="font-size:12px;color:var(--n6)">'+escapeHtml(AresRounding.istSollText(reviewStrategyComparisonRows(allocation),item.assetKey,{typography:'screen'}))+'</div>'
          +'<div style="margin-top:5px"><span class="tag '+item.meta.tagClass+'">'+escapeHtml(item.meta.label)+'</span></div>'
          +'</div>');
      } else {
        // Consulting: keine nummerierten Umsetzungsschritte (impliziert keine
        // Ausfuehrung), stattdessen eine Empfehlungszeile mit der bereits
        // mandatstyp-bewussten .action-Beschreibung aus reviewBandStateMeta().
        cards.push('<div style="border:1px solid var(--b1);border-radius:var(--r2);padding:10px">'
          +'<div style="display:flex;justify-content:space-between;align-items:flex-start;gap:8px;margin-bottom:6px"><span class="tag '+item.meta.tagClass+'">'+escapeHtml(item.meta.label)+'</span><span style="font-size:10px;font-weight:600;color:'+item.meta.tone+'">'+escapeHtml(formatSignedBpsPercent(item.deltaWeightBps))+'</span></div>'
          +'<div style="font-size:12px;color:var(--n8);font-weight:500;margin-bottom:3px">'+escapeHtml(item.assetClass)+'</div>'
          +'<div style="font-size:12px;color:var(--n6);margin-bottom:4px">Aktuell '+escapeHtml(aresReviewPct(reviewStrategyComparisonRows(allocation),item.assetKey,'ist'))+' · Ziel '+escapeHtml(aresReviewPct(reviewStrategyComparisonRows(allocation),item.assetKey,'soll'))+'</div>'
          +'<div style="font-size:12px;color:var(--n5)">'+escapeHtml(item.meta.action)+'</div>'
          +'</div>');
      }
    });
  }
  if(!cards.length){
    cards.push(isDiscretionary
      ? '<div style="grid-column:1/-1;border:1px solid rgba(14,107,65,0.2);border-radius:var(--r2);padding:12px;background:var(--pos-lt)"><div style="font-size:12px;color:var(--n8);font-weight:500;margin-bottom:4px">Alle Anlageklassen im Band</div><div style="font-size:12px;color:var(--n6)">Heute kein Rebalancing erforderlich. Governance, Eignung und Dokumentation stehen im Vordergrund.</div></div>'
      : '<div style="grid-column:1/-1;border:1px solid rgba(14,107,65,0.2);border-radius:var(--r2);padding:12px;background:var(--pos-lt)"><div style="font-size:12px;color:var(--n8);font-weight:500;margin-bottom:4px">Empfehlung entspricht der Zielallokation</div><div style="font-size:12px;color:var(--n6)">Alle Anlageklassen liegen im empfohlenen Band. Heute stehen Beratungsgespräch und Dokumentation im Vordergrund.</div></div>');
  }
  steps.innerHTML=cards.join('');
  var meta=document.getElementById('sr-decision-meta');
  if(meta){
    var when=activeEntry?formatDateSwiss(activeEntry.entry_date||activeEntry.created_at||''):'—';
    meta.innerHTML=(isDiscretionary?'Beratungsprotokoll vom ':'Empfehlung vom ')+'<strong>'+escapeHtml(when)+'</strong>'+(hasTradeList?' · <button class="btn btn-sm" onclick="openTradeList()" style="vertical-align:middle;margin-left:6px">Handelsliste</button>':'');
  }
}
function renderSrApiSummary(risk,allocation,recommendation,cashflow,triggers){
  var activeAllocation=allocation||strategyState.allocation||null;
  var activeRisk=riskAssessmentReadyForStrategy(risk,getActiveMandateId())?risk:currentPersistedRiskForMandate(getActiveMandateId());
  var activeRecommendation=recommendation||strategyState.recommendation||null;
  if(!activeAllocation){
    renderStrategySummary();
    return;
  }
  var advisoryChf=Number(activeAllocation.advisory_wealth_rappen||0)/100;
  var totalChf=Number(activeAllocation.total_wealth_rappen||0)/100;
  var sim=simulationPayload(activeAllocation);
  var projectedRappen=strategyMedianProjectionRappen(activeAllocation);
  var scoredGoals=Array.isArray(activeAllocation.goal_analysis)?activeAllocation.goal_analysis:[];
  var goalSuccess=goalSuccessSummary(scoredGoals);
  var goalSubParts=[];
if(cashflow&&cashflow.recurring_net_rappen!=null)goalSubParts.push('Laufend '+formatRappen(cashflow.recurring_net_rappen,cashflow.amount_currency)+' p.a.');
  if(goalSuccess.scored)goalSubParts.push(goalSuccessSubText(goalSuccess));
  if(!goalSubParts.length)goalSubParts.push('Noch keine belastbare Zielauswertung');
  if(activeRisk){
    setText('sr-risk-score',fmtNumber(Number(activeRisk.final_score_x10||0)/10,0)+' / 10');
    setText('sr-risk-profile',activeRisk.final_profile||'Nicht definiert');
    var ovr=document.getElementById('sr-ovr-badge');
    if(ovr)ovr.style.display=Number(activeRisk.is_overridden||0)?'block':'none';
  }
  setText('sr-wealth',formatCompactCHF(advisoryChf));
  setText('sr-wealth-share',totalChf?AresRounding.formatPercent(advisoryChf/Math.max(1,totalChf)*100,0,{typography:'screen'})+' des Reinvermögens':'Kein Gesamtvermögen verfügbar');
  setGoalSuccessTile(goalSuccess);
  setText('sr-goal-sub',goalSubParts.join(' · '));
  setText('sr-proj-wealth',formatCompactCHF(projectedRappen/100));
  setText('sr-proj-sub',sim?('Endvermögen (mittlerer Verlauf) '+projectionHorizonYearLabel(sim)):'Aktuelle Soll-Allokation');
  var srProjValue=document.getElementById('sr-proj-wealth');
  if(srProjValue&&srProjValue.previousElementSibling){
    srProjValue.previousElementSibling.textContent=(projectionHorizonYearLabel(sim)?('Prognose '+projectionHorizonYearLabel(sim)):'Prognose');
  }
  if(typeof markProjectionDepletion==='function')markProjectionDepletion('sr-proj-wealth',projectedRappen,activeAllocation);
  setText('sr-strategy-name',activeRisk&&activeRisk.final_profile?activeRisk.final_profile:'Nicht definiert');
  setText('sr-horizon',activeRisk&&activeRisk.investment_horizon_years?(activeRisk.investment_horizon_years+' Jahre'):(sim&&sim.horizon_years?(sim.horizon_years+' Jahre'):'Langfristig'));
  var bars=document.getElementById('sr-allocation-bars');
  if(bars){
    function srAcColor(ac){return assetClassCssVar(ac);}
    bars.innerHTML=(activeAllocation.buckets||[]).map(function(bucket){
      var pct=Math.max(0,Math.min(100,Math.round(Number(bucket.target_weight_bps||0)/100)));
      var targetValue=formatRappen(Number(bucket.target_amount_rappen||0));
      var color=srAcColor(bucket.asset_class);
      return '<div style="display:grid;grid-template-columns:8px 94px 1fr 54px 86px;gap:6px;align-items:center">'
        +'<div style="width:8px;height:8px;border-radius:2px;background:'+color+';flex-shrink:0"></div>'
        +'<span style="font-size:12px;color:var(--n6)">'+escapeHtml(assetDisplayName(bucket.asset_class))+'</span>'
        +'<div style="height:7px;background:var(--bg2);border-radius:3px"><div style="width:'+pct+'%;height:100%;background:'+color+';border-radius:3px;opacity:0.85"></div></div>'
        +'<span style="font-size:12px;font-weight:600;color:var(--n7);text-align:right">'+sollPct(bucket.asset_class,bucket.target_weight_bps,activeAllocation.buckets)+'</span>'
        +'<span style="font-size:12px;color:var(--n5);text-align:right">'+escapeHtml(targetValue)+'</span>'
        +'</div>';
    }).join('');
  }
  var goals=document.getElementById('sr-goal-priority-list');
  if(goals){
    goals.innerHTML=scoredGoals.slice(0,4).map(function(goal){
      var success=goalSuccessPct(goal);
      var ampel=goalStatusView(goal);
      var score=success==null?0:success;
      var tone=ampel.tone;
      var statusLabel=ampel.label;
      var bgColor=ampel.bg;
      return '<div>'
        +'<div style="display:flex;justify-content:space-between;align-items:baseline;margin-bottom:5px">'
        +'<div><span style="font-size:12px;font-weight:600;color:var(--n5);margin-right:5px">RANG '+escapeHtml(String(goal.rank||'—'))+'</span><span style="font-size:12px;font-weight:500;color:var(--n8)">'+escapeHtml(goal.label||'Ziel')+'</span></div>'
        +'<div style="display:flex;align-items:center;gap:7px"><span style="font-size:12px;font-weight:700;color:'+tone+'" title="'+escapeHtml(GOAL_SUCCESS_PROBABILITY_TOOLTIP+(goalSuccessIsEstimate(goal)?(' \u2013 '+GOAL_SUCCESS_ESTIMATE_HINT):''))+'">'+(success==null?'\u2014':fmtProbPct(success))+(goalSuccessIsEstimate(goal)?'*':'')+'</span>'
        +'<span style="font-size:12px;color:'+tone+';background:'+bgColor+';border-radius:999px;padding:2px 7px">'+escapeHtml(statusLabel)+'</span>'
        +'</div></div>'
        +'<div style="position:relative;height:6px;background:var(--bg2);border-radius:999px;margin-bottom:2px">'
        +'<div style="position:absolute;left:0;top:0;height:100%;width:'+score+'%;background:'+tone+';border-radius:999px;transition:width 0.4s"></div>'
        +'</div></div>';
    }).join('');
  }
  var _nextReviewTrigger=(Array.isArray(triggers)?triggers:[]).filter(function(trigger){
    return String(trigger.trigger_type||'')==='Zeit' && String(trigger.status||'')!=='Erledigt';
  }).sort(function(a,b){
    return String(a.next_due_at||'9999-12-31').localeCompare(String(b.next_due_at||'9999-12-31'));
  })[0]||null;
  var nextReviewEl=document.getElementById('sr-next-review');
  if(nextReviewEl){
    nextReviewEl.textContent=_nextReviewTrigger&&_nextReviewTrigger.next_due_at
      ? ('Nächster Review: '+formatDateSwiss(_nextReviewTrigger.next_due_at))
      : 'Nächster Review: noch nicht geplant';
  }
  var nextReviewDateEl=document.getElementById('sr-next-review-date');
  if(nextReviewDateEl){
    nextReviewDateEl.textContent=_nextReviewTrigger&&_nextReviewTrigger.next_due_at
      ? formatDateSwiss(_nextReviewTrigger.next_due_at)
      : 'Noch nicht terminiert';
  }
}
async function loadSrPage(){
  var steps=document.getElementById('sr-implementation-steps');
  var mid=getActiveMandateId();
  var cid=getActiveClientId();
  if(!steps){
    if(strategyState.allocation)renderStrategySummary();
    return;
  }
  if(!mid||!cid||isDemoMandateId(mid)||isDemoClientId(cid)){
    if(strategyState.allocation)renderStrategySummary();
    renderSrImplementationDecision(null);
    return;
  }
  try{
    var results=await Promise.all([
      API.get('/mandates/'+mid+'/risk-assessments/current').catch(function(){return null;}),
      API.get('/mandates/'+mid+'/target-allocation/current/payload').catch(function(){return null;}),
      API.get('/mandates/'+mid+'/recommendations/current/payload').catch(function(){return null;}),
      API.get('/clients/'+cid+'/cashflow-summary'+cashflowSummaryQuery(mid)).catch(function(){return null;}),
      API.get('/mandates/'+mid+'/triggers').catch(function(){return [];})
    ]);
    var risk=results[0];
    var allocation=results[1];
    var recommendation=results[2];
    var cashflow=results[3];
    var triggers=results[4];
    if(String(mid)!==String(getActiveMandateId()||'')){
      console.warn('stale sr payload ignored', {requested:mid, active:getActiveMandateId()});
      renderSrImplementationDecision(null);
      return;
    }
    if(riskAssessmentReadyForStrategy(risk,mid))strategyState.risk=risk;
    else if(riskBelongsToMandate(risk,mid))strategyState.risk=null;
    // Bug-Fix 2026-05-17 (User-Report 'SAA verschwindet'): persistierte
    // Allocation IMMER aus DB hydraten, unabhaengig vom dirty-Flag.
    // dirty bedeutet 'Inputs haben sich seit letzter Berechnung geaendert'
    // (Warnungs-Banner), NICHT 'verstecke die zuletzt persistierte SAA'.
    // Ohne diesen Fix war initial dirty=true → SAA wurde bei jedem Besuch
    // der sr-Seite verworfen.
    if(allocation)strategyState.allocation=allocation;
    if(recommendation)strategyState.recommendation=recommendation;
    else if(allocation)strategyState.recommendation=null;
    if(typeof syncStrategyStaleView==='function')syncStrategyStaleView();
    renderSrApiSummary(risk,allocation,recommendation,cashflow,triggers);
    renderSrImplementationDecision(null);
  }catch(e){
    console.warn('loadSrPage summary:',e);
    if(strategyState.allocation)renderStrategySummary();
    renderSrImplementationDecision(null);
  }
}
function applyAllocationEngineResult(result){
  var payloadMandateId=allocationPayloadMandateId(result);
  var activeMandateId=getActiveMandateId();
  if(payloadMandateId&&activeMandateId&&String(payloadMandateId)!==String(activeMandateId)){
    console.warn('applyAllocationEngineResult ignored stale mandate payload', {payload:payloadMandateId, active:activeMandateId});
    return false;
  }
  strategyState.allocation=result;
  // Hydration aus dem Server-Snapshot (inkl. SIM-HORIZON-LEGACY-MIGRATION-001).
  try {
    hydrateAllocationPreferencesFromServer(result);
  } catch(e) { console.warn('preferences hydration failed', e); }
  TOTAL=Math.round((Number(result.advisory_wealth_rappen||0))/100);
  TOTAL_CCY=appCurrency();
  alloc=(result.buckets||[]).map(function(bucket){
    var key=String(bucket.asset_class||'');
    return {n:assetDisplayName(key),c:assetClassColor(key),ist:Number(bucket.current_weight_bps||0)/100,soll:Number(bucket.target_weight_bps||0)/100,chf:Math.round((Number(bucket.current_amount_rappen||0))/100),chfTarget:Math.round((Number(bucket.target_amount_rappen||0))/100)};
  });
  quoten=deriveQuotenFromAllocation(result);
  buildAT();buildQT('qt-modal');syncAllocationDonutFromStrategyState();
  // Robustheit (2026-06-12): Ein Rendering-Fehler in den Projektionscharts (z.B.
  // ein Chart.js-interner Stack-Overflow bei einer Dataset-/Scale-Kombination)
  // darf NIE den ganzen Strategie-Lauf abbrechen. strategyState.allocation ist zu
  // diesem Zeitpunkt bereits gesetzt — Tabellen/Kennzahlen/Donut werden danach
  // weiterhin sauber aufgebaut. Der konkrete Chart-Zyklus wird via Diagnose im
  // calculateInvestmentStrategy-Catch protokolliert.
  // Jeder Chart-Schritt EINZELN gekapselt: stolpert die IST/SOLL-Overlay-Funktion,
  // soll das Monte-Carlo-Fächerband (best/höchstwahrscheinlich/worst) trotzdem
  // rendern — und die Konsole nennt exakt, welche Funktion rekursiert.
  var __chartStep=function(name,fn){
    try{ fn(); }
    catch(__e){
      try{
        var __s=String(__e&&__e.stack||'');
        var __f=__s.split('\n').map(function(l){var m=l.match(/at\s+([A-Za-z0-9_$.<>]+)/);return m?m[1]:null;}).filter(Boolean);
        var __q={};__f.forEach(function(x){__q[x]=(__q[x]||0)+1;});
        var __c=Object.keys(__q).sort(function(a,b){return __q[b]-__q[a];}).slice(0,8).map(function(x){return x+'×'+__q[x];}).join('  ·  ');
        console.error('CHART_RENDER_FAILED ['+name+'] — '+(__e&&__e.message||'')+'\n  Zyklus: '+__c+'\n'+__s);
      }catch(_e){}
    }
  };
  __chartStep('projection-overlay', function(){ updateProjectionChartsFromSimulation(result); });
  __chartStep('fan-montecarlo', function(){ upgradeFanChartWithMonteCarlo(result); });
  __chartStep('aacurrent-montecarlo', function(){ upgradeCurrentAaChartWithMonteCarlo(result); });
  // Robustheit (2026-06-14): Der gesamte Projektions-/Panel-Schwanz darf den
  // Strategie-Lauf NICHT abbrechen. strategyState.allocation + Tabellen + Donut
  // sind oben bereits gesetzt; sollte hier irgendeine Render-/Projektionsfunktion
  // rekursieren (Maximum call stack), faengt __tailStep das ab, nennt in der
  // Konsole die rekursierende Funktion (CHART_RENDER_FAILED [strategy-tail]) und
  // der Lauf endet trotzdem sauber mit return true.
  __chartStep('strategy-tail', function(){
  var advisoryProjectedRappen=simulationTerminalRappen(result,'target_mix_series_rappen',7);
  var sim=simulationPayload(result);
  var mc=monteCarloPayload(result);
  var advisoryBaselineProjection=buildCurrentBaselineProjection(result,sim&&sim.year_labels?sim.year_labels.length-1:null,sim&&sim.year_labels);
  var advisoryCurrentProjectedRappen=advisoryBaselineProjection.projectedRappen;
  var advisoryCurrentAnnualNetRappen=advisoryBaselineProjection.annualNetCashflowRappen;
  var advisoryCurrentMixReturnBps=advisoryBaselineProjection.expectedReturnBps;
  var advisoryCagrBps=sim?simulationCagrBps(sim.target_mix_series_rappen):Number(result.expected_return_bps||0);
  setText('aa-proj-wealth',formatCompactCHF(advisoryProjectedRappen/100));
  var aaProjValue=document.getElementById('aa-proj-wealth');
  if(aaProjValue&&aaProjValue.previousElementSibling){
    aaProjValue.previousElementSibling.textContent=(projectionHorizonYearLabel(sim)?('Prognose '+projectionHorizonYearLabel(sim)):'Prognose');
  }
  if(typeof markProjectionDepletion==='function')markProjectionDepletion('aa-proj-wealth',advisoryProjectedRappen,result);
  updateAllocationProjectionComparison({
    currentCurrency:advisoryBaselineProjection.currency,
    targetCurrency:appCurrency(),
    currentProjectedRappen:advisoryCurrentProjectedRappen,
    targetProjectedRappen:advisoryProjectedRappen,
    currentRecurringNetCashflowRappen:advisoryBaselineProjection.recurringNetCashflowRappen,
    currentCapitalNetCashflowRappen:advisoryBaselineProjection.capitalNetCashflowRappen,
    currentAnnualNetCashflowRappen:advisoryCurrentAnnualNetRappen,
    currentMixReturnBps:advisoryCurrentMixReturnBps,
    targetCagrBps:advisoryCagrBps,
    horizonLabel:projectionHorizonYearLabel(sim)
  });
  renderIstStrategyOverview(result); // H9: verbesserte Situation nur mit gueltiger Strategie
  setText('aa-proj-p50-return',(fmtPct(Number(mc&&mc.target_annualized_return_p50_bps||0),1)));
  setText('aa-proj-current-p50-return',(fmtPct(Number(mc&&mc.current_annualized_return_p50_bps||0),1)));
  setText('aa-proj-runway-target',projectionRunwayLabel(mc&&mc.target_p50_series_rappen,mc&&mc.year_labels));
  setText('aa-proj-runway-current',projectionRunwayLabel(mc&&mc.current_p50_series_rappen,mc&&mc.year_labels));
  // AA-UX-NUMBERS-001: Endwerte (Median/P90/P10, inkl. Reserve-Sockel),
  // Vermoegenswachstum SOLL/IST aus derselben MC-Median-Quelle und die
  // (neutrale) Median-Differenz -- am angezeigten Horizont, mit Jahresangabe.
  renderAaProjectionEndValues(result);
  // 2026-06-14: Risikometriken zweispaltig SOLL vs IST (gleiche MC-Methodik).
  // Volatilität = MC-1J-Streuung (target/current_volatility_1y_bps) für saubere
  // Vergleichbarkeit; Fallback auf analytische Mix-Vola wenn (alt) nicht vorhanden.
  var _tVol=mc&&mc.target_volatility_1y_bps!=null?mc.target_volatility_1y_bps:result.expected_volatility_bps;
  setText('aa-proj-vol',(fmtPct(Number(_tVol||0),1)));
  setText('aa-proj-current-vol',(fmtPct(Number(mc&&mc.current_volatility_1y_bps||0),1)));
  setText('aa-proj-var95',formatRiskLossBps(mc&&mc.target_var_95_1y_bps));
  setText('aa-proj-current-var95',formatRiskLossBps(mc&&mc.current_var_95_1y_bps));
  setText('aa-proj-cvar95',formatRiskLossBps(mc&&mc.target_cvar_95_1y_bps));
  setText('aa-proj-current-cvar95',formatRiskLossBps(mc&&mc.current_cvar_95_1y_bps));
  setText('aa-proj-drawdown',formatRiskLossBps(mc&&mc.target_max_drawdown_p50_bps));
  setText('aa-proj-current-drawdown',formatRiskLossBps(mc&&mc.current_max_drawdown_p50_bps));
  setText('aa-proj-lossprob',formatProbabilityPct(mc&&mc.target_loss_probability_1y_pct));
  setText('aa-proj-current-lossprob',formatProbabilityPct(mc&&mc.current_loss_probability_1y_pct));
  // #96 Verzehr-/Sequence-of-Returns-Risiko: Depletion-Wkeit (+ mittleres
  // Erschöpfungsjahr). 0% = kein Verzehr (z.B. reine Akkumulation).
  // DECUM-DEPLETION-001: fehlend (null/undefined, z.B. altes Backend ohne die
  // vier depletion-Felder) MUSS sich von einem echten, berechneten 0% Verzehr-
  // Risiko unterscheiden lassen -- sonst liest der Berater ein stilles
  // "kein Risiko" statt "nicht berechnet". Nur ein tatsaechliches 0/0.0 zeigt "0%".
  var _fmtDepletion=function(pct,year){
    if(pct===null||pct===undefined||pct==='')return 'n/a';
    var p=Number(pct);
    if(!isFinite(p))return 'n/a';
    if(p<=0)return fmtProbPct(0);
    return fmtProbPct(p)+(year?(' (ab '+year+')'):'');
  };
  setText('aa-proj-depletion',_fmtDepletion(mc&&mc.target_depletion_probability_pct, mc&&mc.target_depletion_median_year));
  setText('aa-proj-current-depletion',_fmtDepletion(mc&&mc.current_depletion_probability_pct, mc&&mc.current_depletion_median_year));
  // 2026-06-15 (#37): Endwerte P90/P10 SOLL vs IST -> renderAaProjectionEndValues.
  // 2026-06-15 (#35): Sharpe (Rendite/Risiko) = (Median-Rendite − risk-free) / Vola.
  // risk-free = 80 bps (= liquidity_return_bps, Backend-Konvention portfolio_engine).
  var _RF_BPS=80;
  var _sharpe=function(retBps,volBps){var r=Number(retBps),v=Number(volBps);return (isFinite(r)&&isFinite(v)&&v>0)?((r-_RF_BPS)/v):null;};
  var _shT=_sharpe(mc&&mc.target_annualized_return_p50_bps,_tVol);
  var _shC=_sharpe(mc&&mc.current_annualized_return_p50_bps,mc&&mc.current_volatility_1y_bps);
  setText('aa-proj-sharpe', _shT==null?'—':fmtSharpe(_shT));
  setText('aa-proj-current-sharpe', _shC==null?'—':fmtSharpe(_shC));
  // 2026-06-14 (#98): SOLL-Zelle einfärben — grün=besser als IST, warn=schlechter.
  // Ertrag: höher=besser; Risiko: tiefer=besser. Gleichstand/fehlend -> neutral.
  var _colorBetter=function(id,sollVal,istVal,higherBetter){
    var el=document.getElementById(id); if(!el)return;
    var sv=Number(sollVal), iv=Number(istVal);
    if(!isFinite(sv)||!isFinite(iv)||sv===iv){ el.style.color='var(--n7)'; return; }
    el.style.color=(higherBetter?(sv>iv):(sv<iv))?'var(--pos)':'var(--warn)';
  };
  _colorBetter('aa-proj-sharpe', _shT, _shC, true);
  _colorBetter('aa-proj-p50-return', mc&&mc.target_annualized_return_p50_bps, mc&&mc.current_annualized_return_p50_bps, true);
  _colorBetter('aa-proj-vol', _tVol, mc&&mc.current_volatility_1y_bps, false);
  _colorBetter('aa-proj-var95', mc&&mc.target_var_95_1y_bps, mc&&mc.current_var_95_1y_bps, false);
  _colorBetter('aa-proj-cvar95', mc&&mc.target_cvar_95_1y_bps, mc&&mc.current_cvar_95_1y_bps, false);
  _colorBetter('aa-proj-drawdown', mc&&mc.target_max_drawdown_p50_bps, mc&&mc.current_max_drawdown_p50_bps, false);
  _colorBetter('aa-proj-lossprob', mc&&mc.target_loss_probability_1y_pct, mc&&mc.current_loss_probability_1y_pct, false);
  // DECUM-DEPLETION-001: Number(null)===0 wuerde _colorBetter ein fehlendes Feld
  // als "0% Verzehr-Risiko" einfaerben lassen -- nur bei zwei echten Werten faerben.
  if(mc&&mc.target_depletion_probability_pct!=null&&mc.current_depletion_probability_pct!=null){
    _colorBetter('aa-proj-depletion', mc.target_depletion_probability_pct, mc.current_depletion_probability_pct, false);
  }else{
    var _depletionColorEl=document.getElementById('aa-proj-depletion');
    if(_depletionColorEl)_depletionColorEl.style.color='var(--n7)';
  }
  try{ renderGoalAchievementSollIst(result); }catch(_g36){}
  renderAllocationCashflowTimeline(result);
  renderOptimizerPanel(result);
  renderAllocationMethodComparison(result);
  renderActionCards(result.reasoning);
  renderEngineRuntimePanels(result);
  renderStrategySummary();
  renderReviewCockpit({allocation:result,recommendation:strategyState.recommendation});
  normalizeVisibleMojibake(document.getElementById('page-al')||document.body);
  normalizeVisibleMojibake(document.getElementById('page-cf')||document.body);
  syncPortfolioUmsetzenButtonVisibility();
  });
  return true;
}
function renderPortfolioReserveNote(rb,positionsTotalRappen){var note=document.getElementById('po-reserve-note'), footerLabel=document.getElementById('po-total-footer-label'), withReserve=!!(rb&&rb.reserveRappen>0&&rb.advisoryRappen>0);setText('po-advisory-wealth',withReserve?formatRappen(rb.advisoryRappen):(positionsTotalRappen?formatRappen(positionsTotalRappen):'—'));if(note){note.style.display=withReserve?'':'none';note.textContent=withReserve?('davon umgesetzt '+formatRappen(positionsTotalRappen)+' · Liquiditätsreserve ausserhalb der Anlagestrategie '+formatRappen(rb.reserveRappen)):'';}if(footerLabel)footerLabel.textContent=withReserve?'Total Umsetzung (Strategiebasis)':'Total Beratungsvermögen';setText('po-total-footer',positionsTotalRappen?formatRappen(positionsTotalRappen):'—');} // Live-Test 2026-11 H2: Reserve sichtbar statt Umsetzungsvolumen als Beratungsvermoegen
function applyRecommendationEngineResult(result){
  strategyState.recommendation=result;
  var live=liveRebalancingPayload(result);
  var liveTotal=live&&live.live_total_value_rappen!=null?live.live_total_value_rappen:(result.investable_advisory_wealth_rappen!=null?Number(result.investable_advisory_wealth_rappen):(result.advisory_wealth_rappen||0)); // ohne Live-Bewertung: Umsetzungsvolumen = Strategiebasis (Live-Test H2)
  var priceQuality=portfolioPriceQualityMeta(result.market_data_quality||{});
  renderPortfolioReserveNote(allocationReserveBreakdown(strategyState.allocation||result),liveTotal);setText('po-price-quality',priceQuality.label);
  setText('po-price-quality-sub',priceQuality.sub);
  setText('po-position-count',String((result.positions||[]).length));
  setText('po-average-ter',(fmtPct(Number(result.average_ter_bps||0),2)));
  var priceQualityEl=document.getElementById('po-price-quality');
  if(priceQualityEl)priceQualityEl.style.color=priceQuality.color||'#d4b06a';
  renderPortfolioRebalancingSummary(live,result,result.positions||[]);
  var allocationWarnings=strategyState.allocation&&Array.isArray(strategyState.allocation.warnings)?strategyState.allocation.warnings:[];
  renderRecommendationWarnings((result.warnings||[]).concat(allocationWarnings),result.market_data_quality||{},live,result.positions||[]);
  renderPortfolioSections(result.positions||[]);
  // 2026-05-16: Subtitle-Override entfernt — überschrieb den Customer-UX-Text
  // 'Umsetzung Ihrer Asset Allokation in konkrete Produkte (ISIN)' mit einer
  // Spalten-Liste, die ohnehin sichtbar darunter steht. HTML-Static ist
  // Source-of-Truth.
  if(strategyState.allocation){
    renderActionCards(strategyState.allocation.reasoning||[]);
    renderEngineRuntimePanels(strategyState.allocation);
  }
  renderStrategySummary();
  normalizeVisibleMojibake(document.getElementById('page-po')||document.body);
  normalizeVisibleMojibake(document.getElementById('page-rv')||document.body);
}
// 2026-08-08 (User-Direktive): Weiterleitung ans Asset Management. Ares
// haelt keine echten Depots -- die Umsetzung der Handelsliste erfolgt extern
// (Depotbank/internes Asset Management). Dieser Block schafft den
// auditierbaren Nachweis DASS und WANN die Handelsliste tatsaechlich
// weitergeleitet wurde (Rechenschaftsablegung, Art. 400 OR), inkl. Status-
// Verlauf (Vorbereitet -> Ausgefuehrt/Storniert). Nur fuer discretionaere
// Mandate sichtbar (_reviewIsDiscretionaryMandate(), identisches Gate wie
// die Handelsliste selbst) -- reine Anlageberatung hat keine
// Ausfuehrungsbefugnis und darf diese Aktion nicht anbieten.
var _tlHandoffCtx=null;
function renderPortfolioHandoffSection(){
  var host=document.getElementById('m-tl-handoff');
  if(!host)return;
  if(!_tlHandoffCtx||!_tlHandoffCtx.mandateId||!_tlHandoffCtx.runId||!_reviewIsDiscretionaryMandate()){
    host.innerHTML='';
    return;
  }
  host.innerHTML='<hr style="margin:14px 0;border-color:var(--b1)">'
    +'<div style="font-size:12px;font-weight:700;color:var(--n6);margin-bottom:8px">Weiterleitung ans Asset Management</div>'
    +'<div style="display:flex;gap:8px;margin-bottom:8px;flex-wrap:wrap">'
    +'<input id="tl-ho-recipient" placeholder="Empfänger (z.B. Bank XY Trading Desk)" style="flex:1;min-width:200px;padding:6px 8px;font-size:12px">'
    +'<input id="tl-ho-channel" placeholder="Kanal (optional)" style="width:140px;padding:6px 8px;font-size:12px">'
    +'</div>'
    +'<textarea id="tl-ho-note" placeholder="Notiz (optional)" style="width:100%;min-height:36px;padding:6px 8px;font-size:12px;margin-bottom:8px"></textarea>'
    +'<div style="display:flex;align-items:center;gap:10px;margin-bottom:12px">'
    +'<button class="btn-g" id="tl-ho-submit" onclick="submitPortfolioHandoff()">Übermittlung vorbereiten</button>'
    +'<span id="tl-ho-feedback" style="font-size:12px"></span>'
    +'</div>'
    +'<div id="tl-ho-history" style="font-size:12px;color:var(--n5)">Lade Verlauf…</div>';
  loadPortfolioHandoffHistory();
}
async function submitPortfolioHandoff(){
  if(!_tlHandoffCtx||!_tlHandoffCtx.mandateId||!_tlHandoffCtx.runId)return;
  var recipientEl=document.getElementById('tl-ho-recipient');
  var channelEl=document.getElementById('tl-ho-channel');
  var noteEl=document.getElementById('tl-ho-note');
  var fb=document.getElementById('tl-ho-feedback');
  var recipient=(recipientEl&&recipientEl.value||'').trim();
  if(recipient.length<2){
    if(fb){fb.style.color='var(--neg)';fb.textContent='Bitte Empfänger angeben.';}
    return;
  }
  var btn=document.getElementById('tl-ho-submit');
  if(btn){btn.disabled=true;btn.textContent='Wird vorbereitet…';}
  var payload={recipient_name:recipient,confirm_no_existing_holdings:!!(_tlHandoffCtx&&_tlHandoffCtx.confirmNoHoldings)};
  var channel=(channelEl&&channelEl.value||'').trim();
  if(channel)payload.recipient_channel=channel;
  var note=(noteEl&&noteEl.value||'').trim();
  if(note)payload.note=note;
  if(fb){fb.style.color='var(--n5)';fb.textContent='';}
  try{
    await API.post('/mandates/'+_tlHandoffCtx.mandateId+'/recommendations/'+_tlHandoffCtx.runId+'/portfolio-handoffs',payload);
    if(recipientEl)recipientEl.value='';
    if(channelEl)channelEl.value='';
    if(noteEl)noteEl.value='';
    if(fb){fb.style.color='var(--pos)';fb.textContent='✓ Zur manuellen Übermittlung vorbereitet (noch nicht gesendet).';}
    try{showAppSuccess('Handelsliste zur manuellen Übermittlung an das Asset Management vorbereitet',{title:'Weiterleitung'});}catch(noticeErr){}
    await loadPortfolioHandoffHistory();
  }catch(e){
    var msg=releaseGateMessage(e)||('Fehler: '+(e.detail||e.message||'?'));
    if(fb){fb.style.color='var(--neg)';fb.textContent=msg;}
    try{showAppError(msg,{title:'Weiterleitung fehlgeschlagen'});}catch(noticeErr){}
  }finally{
    if(btn){btn.disabled=false;btn.textContent='Übermittlung vorbereiten';}
  }
}
function _handoffStatusColor(status){
  if(status==='Ausgeführt')return 'var(--pos)';
  if(status==='Storniert')return 'var(--neg)';
  return 'var(--warn)';
}
function renderPortfolioHandoffHistory(items){
  var host=document.getElementById('tl-ho-history');
  if(!host)return;
  if(!items||!items.length){host.innerHTML='<div style="color:var(--n5)">Noch keine Weiterleitung.</div>';return;}
  host.innerHTML=items.map(function(h){
    var color=_handoffStatusColor(h.status);
    var when=String(h.created_at||'').slice(0,16).replace('T',' ');
    var actions='';
    if(h.status==='Vorbereitet'||h.status==='Gesendet'){
      actions='<button class="btn" style="padding:2px 8px;font-size:12px;margin-left:6px" onclick="markPortfolioHandoffExecuted(\''+h.id+'\')">Ausführung bestätigen</button>'
        +'<button class="btn" style="padding:2px 8px;font-size:12px;margin-left:4px;color:var(--neg)" onclick="cancelPortfolioHandoffPrompt(\''+h.id+'\')">Stornieren</button>';
    }
    return '<div style="padding:6px 0;border-bottom:1px solid var(--b1)">'
      +'<span style="font-weight:700;color:'+color+'">'+escapeHtml(h.status||'')+'</span>'
      +' &middot; '+escapeHtml(String(h.position_count||0))+' Positionen'
      +' &middot; an '+escapeHtml(h.recipient_name||'')
      +(h.recipient_channel?(' ('+escapeHtml(h.recipient_channel)+')'):'')
      +' &middot; '+escapeHtml(when)+(h.execution_external_reference?(' &middot; manuell bestätigt, Ref. '+escapeHtml(h.execution_external_reference)):'')
      +actions
      +'</div>';
  }).join('');
}
async function loadPortfolioHandoffHistory(){
  var host=document.getElementById('tl-ho-history');
  if(!host||!_tlHandoffCtx||!_tlHandoffCtx.mandateId)return;
  try{
    var list=await API.get('/mandates/'+_tlHandoffCtx.mandateId+'/portfolio-handoffs');
    renderPortfolioHandoffHistory(Array.isArray(list)?list:[]);
  }catch(e){
    host.textContent='Verlauf konnte nicht geladen werden.';
  }
}
async function markPortfolioHandoffExecuted(handoffId){
  if(!_tlHandoffCtx||!_tlHandoffCtx.mandateId)return;
  var ref=await uiPrompt({message:'Auftrags-/Bestätigungsnummer der ausführenden Stelle:',required:true,minLength:3});if(!ref||!ref.trim())return;
  var day=await uiPrompt({message:'Ausführungsdatum (JJJJ-MM-TT):',required:true,defaultValue:new Date().toISOString().slice(0,10)});if(!day||!day.trim())return;
  try{
    await API.post('/mandates/'+_tlHandoffCtx.mandateId+'/portfolio-handoffs/'+handoffId+'/mark-executed',{external_order_reference:ref.trim(),executed_on:day.trim()});
    await loadPortfolioHandoffHistory();
    try{showAppSuccess('Ausführung manuell bestätigt',{title:'Weiterleitung'});}catch(noticeErr){}
  }catch(e){try{showAppError('Fehler: '+(e.detail||e.message||'?'),{title:'Bestätigung fehlgeschlagen'});}catch(noticeErr){}}
}
async function cancelPortfolioHandoffPrompt(handoffId){
  var reason=await uiPrompt({message:'Grund für die Stornierung:',required:true});
  if(!reason||!reason.trim())return;
  if(!_tlHandoffCtx||!_tlHandoffCtx.mandateId)return;
  try{
    await API.post('/mandates/'+_tlHandoffCtx.mandateId+'/portfolio-handoffs/'+handoffId+'/cancel',{cancelled_reason:reason.trim()});
    await loadPortfolioHandoffHistory();
    try{showAppSuccess('Weiterleitung storniert',{title:'Weiterleitung'});}catch(noticeErr){}
  }catch(e){
    try{showAppError('Fehler: '+(e.detail||e.message||'?'),{title:'Stornierung fehlgeschlagen'});}catch(noticeErr){}
  }
}
async function loadCurrentRiskAssessment(mid, renderUi){
  var requestedMandateId=mid!=null?String(mid):null;
  if(!mid || isDemoMandateId(mid)){
    if(!requestedMandateId||String(getActiveMandateId()||'')===requestedMandateId){
      strategyState.currentRisk = null;
      strategyState.risk = null;
    }
    if(renderUi){
      if(requestedMandateId&&String(getActiveMandateId()||'')!==requestedMandateId)return null;
      hydrateRiskQuestionnaire(null);
      renderRiskSummary(null);
      if(typeof calcRiskScore==='function')calcRiskScore();
    }
    return null;
  }
  try{
    var risk = await API.get('/mandates/'+mid+'/risk-assessments/current');
    var readyRisk=riskAssessmentReadyForStrategy(risk || null, requestedMandateId||getActiveMandateId());
    if(!requestedMandateId||String(getActiveMandateId()||'')===requestedMandateId){
      strategyState.currentRisk = risk || null;
      strategyState.risk = readyRisk ? (risk || null) : null;
    }
    if(renderUi){
      if(requestedMandateId&&String(getActiveMandateId()||'')!==requestedMandateId)return risk || null;
      hydrateRiskQuestionnaire(risk || null);
      renderRiskSummary(readyRisk ? (risk || null) : null);
      if(readyRisk){
        clearRiskSaveFeedback();
      }else if(riskBelongsToMandate(risk || null, requestedMandateId||getActiveMandateId())){
        showRiskSaveFeedback(riskAssessmentRequirementMessage(risk || null, requestedMandateId||getActiveMandateId()), true);
      }
    }
    return risk || null;
  }catch(e){
    if(e && e.status === 404){
      if(!requestedMandateId||String(getActiveMandateId()||'')===requestedMandateId){
        strategyState.currentRisk = null;
        strategyState.risk = null;
      }
      if(renderUi){
        if(requestedMandateId&&String(getActiveMandateId()||'')!==requestedMandateId)return null;
        hydrateRiskQuestionnaire(null);
        renderRiskSummary(null);
        if(typeof calcRiskScore==='function')calcRiskScore();
      }
      return null;
    }
    throw e;
  }
}
async function loadCurrentAllocationResult(mid){
  refreshGoalAnalysisIntegrity(mid);  // GOAL-ANALYSIS-INTEGRITY-001: Hinweis auch, wenn das Payload scheitert
  var riskPromise=loadCurrentRiskAssessment(mid,false);
  var metaPromise=Promise.allSettled([
    API.get('/building-blocks/current'),
    API.get('/health/ready')
  ]);
  var results=await Promise.all([
    API.get('/mandates/'+mid+'/target-allocation/current/payload'),
    riskPromise,
    metaPromise
  ]);
  var allocationResult=results[0];
  var activeMandateId=getActiveMandateId();
  var payloadMandateId=allocationPayloadMandateId(allocationResult);
  if((activeMandateId&&String(mid)!==String(activeMandateId))||(payloadMandateId&&String(payloadMandateId)!==String(mid))){
    console.warn('stale allocation payload ignored', {requested:mid, active:activeMandateId, payload:payloadMandateId});
    return null;
  }
  strategyState.risk=riskAssessmentReadyForStrategy(results[1], mid)?results[1]:null;
  strategyState.currentRisk=results[1]||null;
  var metaResults=results[2]||[];
  strategyState.buildingBlocks=metaResults[0]&&metaResults[0].status==='fulfilled'?metaResults[0].value:[];
  strategyState.marketRuntime=metaResults[1]&&metaResults[1].status==='fulfilled'?metaResults[1].value:null;
  strategyState.activeMandateId=mid;
  applyAllocationEngineResult(allocationResult);
  return allocationResult;
}
async function loadCurrentRecommendationResult(mid){
  try{
    return await API.get('/mandates/'+mid+'/recommendations/current/payload');
  }catch(e){
    if(e&&(e.status===404||e.status===409))return null;
    throw e;
  }
}
async function refreshStrategyData(force,includeRecommendation,retriedAfterBandReset){
  var mid=getActiveMandateId();
  var page=activePageKey();
  var wantsRecommendation=includeRecommendation!=null?includeRecommendation:(page==='po'||page==='sr');
  if(!mid||isDemoMandateId(mid)){
    updateStrategyStatus('Demo- oder lokaler Modus: Engine wird nur für Live-Mandate ausgeführt.',false);
    return false;
  }
  if(strategyState.loading)return false;
  syncStrategyCalcProgress(0,'Mandat, Vermögen und bestehende Exposures werden geprüft...','Wir lesen zuerst die aktuelle Datengrundlage, damit die neue Strategie wirklich auf dem heutigen Gesprächsstand basiert.','Grundlage prüfen',14);
  var riskState=await ensureStrategyReadyRiskForMandate(mid);
  var persistedRisk=riskState.risk;
  if(!persistedRisk){
    if(!hasVisibleStrategyOutputs())invalidateStrategyOutputs();
    updateStrategyStatus(riskState.message||'Aktuelles Risikoprofil fehlt. Bitte zuerst auf der Seite Risikoprofil speichern.',true);
    return false;
  }
  strategyState.risk=persistedRisk;
  syncStrategyCalcProgress(1,'Cashflows, Ziele und Liquidität werden auf den Horizont gelegt...','Jetzt verbinden wir laufende Ein- und Ausgänge mit dem Zielpfad. So wird aus der Datengrundlage eine tragfähige Gesprächsbasis.','Ziele verdichten',34);
  var cacheFresh=!force&&!strategyState.dirty&&strategyState.activeMandateId===mid&&(Date.now()-strategyState.lastGeneratedAt<60000);
  if(cacheFresh&&(!wantsRecommendation||strategyState.recommendation)){
    updateProjectionChartsFromSimulation(strategyState.allocation);
    renderEngineRuntimePanels(strategyState.allocation);
    renderStrategySummary();
      if(wantsRecommendation&&strategyState.recommendation)applyRecommendationEngineResult(strategyState.recommendation);
      return true;
  }
  if(!force&&strategyState.dirty){
    var dirtyBanner=document.getElementById('al-dirty-banner');
    if(strategyState.activeMandateId===mid&&hasVisibleStrategyOutputs()){
      updateProjectionChartsFromSimulation(strategyState.allocation);
      renderEngineRuntimePanels(strategyState.allocation);
      renderStrategySummary();
      if(wantsRecommendation&&strategyState.recommendation)applyRecommendationEngineResult(strategyState.recommendation);
      if(dirtyBanner)dirtyBanner.style.display='';
      updateStrategyStatus('Änderungen erkannt: sichtbare Strategie bleibt bis «Anlagestrategie berechnen».',false);
      return true;
    }
    strategyState.loading=true;
    updateStrategyStatus('Gespeicherte Strategie wird geladen. Änderungen bleiben bis «Anlagestrategie berechnen» ausstehend.',false);
    try{
      var storedAllocation=await loadCurrentAllocationResult(mid);
      if(!storedAllocation)return false;
      var storedRecommendation=wantsRecommendation?await loadCurrentRecommendationResult(mid):null;
      clearPendingStrategyOutputs();
      strategyState.activeMandateId=mid;
      strategyState.lastGeneratedAt=Date.now();
      strategyState.recommendation=storedRecommendation||null;
      if(wantsRecommendation&&storedRecommendation){
        applyRecommendationEngineResult(storedRecommendation);
      }
      strategyState.dirty=true;
      if(dirtyBanner)dirtyBanner.style.display='';
      updateStrategyStatus('Gespeicherte Strategie geladen. Neue Eingaben wirken erst nach «Anlagestrategie berechnen».',false);
      return true;
    }catch(e){
      if((String(e&&e.status||'')==='404'||String(e&&e.status||'')==='409')&&!hasVisibleStrategyOutputs()){
        invalidateStrategyOutputs();
        strategyState.dirty=true;
        if(dirtyBanner)dirtyBanner.style.display=strategyState.staleNotice?'':'none'; // E2E3-14: 404 = nie berechnet, nichts "veraltet"
        updateStrategyStatus('Noch keine gespeicherte Strategie vorhanden. Bitte «Anlagestrategie berechnen» ausführen.',false);
        return false;
      }
      throw e;
    }finally{
      strategyState.loading=false;
    }
  }
  if(!force&&!strategyState.dirty){
    strategyState.loading=true;
    updateStrategyStatus('Aktuelle Strategie wird geladen...',false);
    try{
      var currentAllocation=await loadCurrentAllocationResult(mid);
      if(!currentAllocation)return false;
      if(wantsRecommendation){
        var currentRecommendation=await loadCurrentRecommendationResult(mid);
        if(currentRecommendation){
          finalizeStrategyOutputs(currentAllocation,currentRecommendation,true,'Aktuelle Strategie geladen: '+new Date().toLocaleTimeString('de-CH',{hour:'2-digit',minute:'2-digit'}));
          return true;
        }
        var currentPrefs=recommendationPreferencesForStoredAllocation(currentAllocation);
        var currentDepotBank=getInputValue('recipe-depot-bank')||null;
        var hydratedRecommendation;
        try{hydratedRecommendation=await API.post('/mandates/'+mid+'/recommendations/generate',{preferences:currentPrefs,target_allocation_id:currentAllocation.target_allocation.id,run_type:'Optimizer',depot_bank:currentDepotBank});}
        catch(recErr){updateStrategyStatus('Empfehlung konnte nicht erzeugt werden: '+finalizeErrorText(recErr),true);return false;} // N-933-02: Eignung/Produkt, nicht "veraltet"
        finalizeStrategyOutputs(currentAllocation,hydratedRecommendation,true,'Aktuelle Soll-Allokation geladen, Empfehlung aktualisiert: '+new Date().toLocaleTimeString('de-CH',{hour:'2-digit',minute:'2-digit'}));
        return true;
      }
      finalizeStrategyOutputs(currentAllocation,null,false,'Aktuelle Strategie geladen: '+new Date().toLocaleTimeString('de-CH',{hour:'2-digit',minute:'2-digit'}));
      return true;
    }catch(e){
      if(e&&e.status==409){strategyState.dirty=true;return false;}
      if(!(e&&e.status==404)){updateStrategyStatus('Aktuelle Strategie konnte nicht geladen werden.',true);return false;}
    }finally{
      strategyState.loading=false;
    }
  }
  strategyState.loading=true;
  updateStrategyStatus('Strategie wird neu berechnet...',false);
  try{Error.stackTraceLimit=120;}catch(_diag){} // [DIAG 2026-06-12 temporaer] vollen Rekursions-Stack erfassen
  try{
    syncStrategyCalcProgress(2,'Risikoprofil, House-Matrix und Leitplanken werden angewendet...','Das Risikoprofil setzt die Obergrenze. Danach legen wir House-Matrix, Tilts und Bandbreiten sauber über das Beratungsvermögen.','Leitplanken anwenden',56);
    var prefs=collectAllocationPreferencesFromUI();
    syncStrategyCalcProgress(3,'Monte-Carlo, Zielanalyse und Soll-Allokation werden berechnet...','Jetzt läuft der eigentliche Strategielauf. Dabei entstehen Projektion, Zielerreichung und die neue Soll-Allokation sichtbar aus denselben Daten.','Engine rechnet',78);
    if(typeof showStrategyBlocker==='function')showStrategyBlocker(null);
    var allocationPromise=API.post('/mandates/'+mid+'/target-allocation/generate',{preferences:prefs});
    var riskPromise=loadCurrentRiskAssessment(mid,false);
    var metaPromise=Promise.allSettled([
      API.get('/building-blocks/current'),
      API.get('/health/ready')
    ]);
    var results=await Promise.all([allocationPromise,riskPromise,metaPromise]);
    if(String(mid)!==String(getActiveMandateId()||'')){
      console.warn('stale generate result ignored', {requested:mid, active:getActiveMandateId()});
      strategyState.loading=false;
      return false;
    }
    var allocationResult=results[0];
    strategyState.risk=riskAssessmentReadyForStrategy(results[1], mid)?results[1]:null;
    strategyState.currentRisk=results[1]||null;
    var metaResults=results[2]||[];
    strategyState.buildingBlocks=metaResults[0]&&metaResults[0].status==='fulfilled'?metaResults[0].value:[];
    strategyState.marketRuntime=metaResults[1]&&metaResults[1].status==='fulfilled'?metaResults[1].value:null;
    strategyState.activeMandateId=mid;
    syncStrategyCalcProgress(3,'Neue Soll-Allokation ist berechnet und steht zur Übernahme bereit...','Die Engine ist fertig. Donut, Tabellen und Soll-Prognose bleiben noch sichtbar im alten Stand und wechseln erst nach Abschluss des Ladebildschirms gemeinsam auf die neue Strategie.','Ergebnis bereit',92);
    var recommendationResult=null;
    if(wantsRecommendation){
      var depotBank=getInputValue('recipe-depot-bank')||null;
      recommendationResult=await API.post('/mandates/'+mid+'/recommendations/generate',{preferences:prefs,target_allocation_id:allocationResult.target_allocation.id,run_type:'Optimizer',depot_bank:depotBank});
      if(String(mid)!==String(getActiveMandateId()||'')){
        console.warn('stale recommendation result ignored', {requested:mid, active:getActiveMandateId()});
        strategyState.loading=false;
        return false;
      }
    }
    // ARCHIV-AUTOSAVE-001 (2026-10-07): analog saveRiskProfile() -- eine
    // erfolgreich berechnete Strategie landete bisher nur dann im Dokumenten-
    // Archiv, wenn der Berater zusaetzlich den separaten, versteckten "PDF"-
    // Button fuer Anlagestrategie fand und klickte. Fire-and-forget, blockiert
    // die bereits erfolgreiche Berechnung nicht; archive_generated_pdf()s
    // eigener Content-Hash-Vergleich verhindert Doppel-Eintraege, wenn sich
    // die Allokation seit der letzten archivierten Version nicht aendert.
    _silentlyArchiveServerPdf('anlagestrategie');
    if(strategyState.deferVisualApply){
      strategyState.pendingAllocation=allocationResult;
      strategyState.pendingRecommendation=recommendationResult;
      updateStrategyStatus('Neue Strategie ist berechnet und wird nach Abschluss des Ladebildschirms angezeigt.',false);
      return true;
    }
    finalizeStrategyOutputs(allocationResult,recommendationResult,wantsRecommendation,'Strategie live berechnet: '+new Date().toLocaleTimeString('de-CH',{hour:'2-digit',minute:'2-digit'}));
    return true;
  }catch(e){
    var detail=String(e.detail||e.message||'?');
    if(detail.indexOf('call stack')>=0||detail.indexOf('Maximum call')>=0||detail.toLowerCase().indexOf('recursion')>=0){
      var __st=String(e&&e.stack||'');
      var __frames=__st.split('\n').map(function(l){var m=l.match(/at\s+([A-Za-z0-9_$.<>]+)/);return m?m[1]:null;}).filter(Boolean);
      var __freq={};__frames.forEach(function(f){__freq[f]=(__freq[f]||0)+1;});
      var __cyc=Object.keys(__freq).sort(function(a,b){return __freq[b]-__freq[a];}).slice(0,6).map(function(f){return f+'×'+__freq[f];}).join('  ·  ');
      try{console.error('STRATEGY_STACK_OVERFLOW — Zyklus:',__cyc,'\n',__st);}catch(_e){}
      updateStrategyStatus('Diagnose Stack-Overflow — rekursiver Zyklus (häufigste Frames): '+(__cyc||'unbekannt'),true);
      strategyState.loading=false;
      return false;
    }
    var prefs=loadAllocationPreferences();
    if(!retriedAfterBandReset&&detail.indexOf('Bandbreiten')>=0){
      prefs=mergeAllocationPreferences(buildDefaultAllocationPreferences(),prefs);
      prefs.bands={};
      persistAllocationPreferences(prefs);
      strategyState.loading=false;
      updateStrategyStatus('Ungültige lokale Bandbreiten wurden zurückgesetzt. Strategie wird neu berechnet...',false);
      return refreshStrategyData(true,wantsRecommendation,true);
    }
    if((String(e&&e.status||'')==='404'||String(e&&e.status||'')==='409')&&!hasVisibleStrategyOutputs()){
      invalidateStrategyOutputs();
    }
    if(typeof showStrategyBlocker==='function')showStrategyBlocker(e);
    updateStrategyStatus('Strategie konnte nicht berechnet werden: '+(e.detail||e.message||'?'),true);
    return false;
  }finally{
    strategyState.loading=false;
  }
}
async function openAllocationEngineModal(){
  if(!strategyState.allocation&&!strategyState.dirty){
    await refreshStrategyData(false,false);
  }else{
    buildQT('qt-modal');
    renderEngineRuntimePanels(strategyState.allocation||null);
  }
  om('m-eq');
}
async function openImplementationRecipe(){
  if(typeof populateRecipeDepotBanks==='function')populateRecipeDepotBanks();
  if(typeof eligOverrideReset==='function')eligOverrideReset();if(finalizeLocked())return;if(await loadStrategyOnly(true))om('m-ums');
}
// RESERVE-LEDGER-SNAPSHOT-001: strukturierte Finalisierungs-Sperre
// ({reason_code,message}) zeigt nur den Klartext mit Handlungsanweisung,
// nie den technischen reason_code.
function finalizeErrorText(e){
  try{
    var parsed=JSON.parse((e&&e.body)||'');
    var d=parsed&&parsed.detail;
    if(d&&typeof d==='object'&&d.reason_code&&d.message)return String(d.message);
  }catch(_err){}
  return (e&&(e.detail||e.message))||'?';
}
function getActiveClientId(){
  if(currentClientId)return currentClientId;
  if(currentPersona&&currentPersona.id&&String(currentPersona.id).indexOf('HH-')<0)return currentPersona.id;
  var a=document.querySelector('.client.active');
  return a?(a.dataset.cid||a.dataset.pid||null):null;
}
function getActiveMandateId(){
  if(currentMandateId)return currentMandateId;
  if(currentPersona&&currentPersona.mandate_id)return currentPersona.mandate_id;
  return null;
}
// U-25 (Roadmap-Punkt 25, 2026-06-01): visuelles Loading-Feedback waehrend
// PDF-Download. Berater klickt "PDF herunterladen" und sah vorher nichts
// fuer 5-15s (PDF-Render-Zeit) - er klickte oft mehrfach und triggerte
// parallele Requests. Jetzt: Button wird disabled, pulsiert grau, zeigt
// "Wird generiert..." mit a11y aria-busy.
function _pdfBtnLoading(btn, on, label){
  if(!btn || !btn.classList) return;
  if(on){
    if(btn.dataset.pdfLoadingOrig !== undefined) return;
    btn.dataset.pdfLoadingOrig = btn.innerHTML;
    btn.dataset.pdfLoadingOrigDis = btn.disabled ? '1' : '0';
    btn.innerHTML = '<span aria-hidden="true">⟳ </span>' + (label || 'Wird generiert…');
    btn.disabled = true;
    btn.classList.add('is-loading');
    btn.setAttribute('aria-busy', 'true');
  } else {
    if(btn.dataset.pdfLoadingOrig === undefined) return;
    btn.innerHTML = btn.dataset.pdfLoadingOrig;
    btn.disabled = (btn.dataset.pdfLoadingOrigDis === '1');
    btn.classList.remove('is-loading');
    btn.removeAttribute('aria-busy');
    try { delete btn.dataset.pdfLoadingOrig; delete btn.dataset.pdfLoadingOrigDis; } catch(e){}
  }
}

// ARCHIV-AUTOSAVE-001 (2026-10-07, Nutzer-Feedback): "Risikoprofil (Details: Git-Historie)
async function _silentlyArchiveServerPdf(reportType){
  var mid=getActiveMandateId();
  if(!mid||(typeof isDemoMandateId==='function'&&isDemoMandateId(mid)))return;
  try{
    var token=await API.getToken();
    var headers={};
    if(token)headers['Authorization']='Bearer '+token;
    var base=await API.baseUrl();
    var path='/mandates/'+encodeURIComponent(mid)+'/reports/'+reportType+'.pdf';
    await fetch(base+path,{headers:headers});
  }catch(e){
    console.warn('ARCHIV-AUTOSAVE-001: silent post-save archiving failed (non-blocking):',reportType,e);
  }
}

// Sprint 5 Phase 3 (2026-05-17): Server-PDF-Download via PDF-Engine-API.
// reportType: 'anlagestrategie' | 'assetallocation' | 'risikoprofil' | 'portfolio' | 'vertrag' | 'protokoll'
async function downloadServerPdf(reportType, queryString){
  var mid=getActiveMandateId();
  if(!mid){
    if(window.showAppError){showAppError('Bitte zuerst ein Mandat öffnen.');}
    else{uiAlert({level:'error',message:'Bitte zuerst ein Mandat öffnen.'});}
    return;
  }
  if(reportType!=='anlagestrategie'&&reportType!=='assetallocation'&&reportType!=='risikoprofil'&&reportType!=='portfolio'&&reportType!=='vertrag'&&reportType!=='protokoll'&&reportType!=='depotcheck'&&reportType!=='backtest'&&reportType!=='cost-disclosure'){
    console.error('downloadServerPdf: unknown reportType', reportType);return;
  }
  // ALLOC-EDITOR-STALE-001: kennt der Browser einen veralteten Strategie-
  // Stand (Bandbreiten/Eingaben geaendert, manuelle Speicherung ohne Neu-
  // berechnung), wird KEIN frisch beschriftetes Beratungs-PDF aus dem alten
  // persistierten Kontext erzeugt. Nicht an der Soll-Allokation haengen
  // (CIO-Entscheid 2026-10-22): Risikoprofil und Beratungsvertrag.
  var _staleState=(typeof strategyState!=='undefined'&&strategyState)?strategyState:null;
  var _allocationIndependent=(reportType==='risikoprofil'||reportType==='vertrag');
  if(!_allocationIndependent&&_staleState&&_staleState.dirty){
    var _staleMsg='PDF nicht erstellt: die angezeigte Strategie ist nicht aktuell'
      +(_staleState.staleNotice?' ('+String(_staleState.staleNotice)+')':'')
      +'. Bitte zuerst «Anlagestrategie berechnen». [allocation_stale]';
    if(window.showAppError)window.showAppError(_staleMsg);
    return {status:'cancelled', reason:'allocation_stale', message:_staleMsg};
  }
  var path='/mandates/'+encodeURIComponent(mid)+'/reports/'+reportType+'.pdf';
  var _qs=queryString?String(queryString).replace(/^\?/,''):'';
  // Server-seitiger Abgleich: die angezeigte Allokation muss die aktuelle
  // sein (409 [allocation_report_context_stale] sonst).
  if(reportType==='anlagestrategie'||reportType==='assetallocation'){
    var _shownAlloc=_staleState&&_staleState.allocation;
    var _shownTa=_shownAlloc&&_shownAlloc.target_allocation;
    var _sameMandate=!_staleState||!_staleState.activeMandateId||String(_staleState.activeMandateId)===String(mid);
    if(_shownTa&&_shownTa.id&&_sameMandate){
      _qs+=(_qs?'&':'')+'expected_allocation_id='+encodeURIComponent(String(_shownTa.id));
    }
  }
  if(_qs){
    path += '?' + _qs;
  }
  return _fetchAndSavePdf(path, reportType);
}
// Dokumenten-Archiv (2026-08-20): oeffnet die tatsaechlich abgelegten Bytes
// einer konkreten (auch aelteren) Version aus GET /mandates/{id}/documents/
// {docId}/pdf -- getrennt von downloadServerPdf(), das IMMER frisch aus den
// aktuellen Daten rendert. Teilt sich die komplette Fetch-/Speicher-Logik
// (_fetchAndSavePdf) mit downloadServerPdf, nur der Pfad ist anders.
async function downloadArchivedDocumentPdf(docId, filenamePrefix){
  var mid=getActiveMandateId();
  if(!mid||!docId){
    if(window.showAppError){showAppError('Bitte zuerst ein Mandat öffnen.');}
    else{uiAlert({level:'error',message:'Bitte zuerst ein Mandat öffnen.'});}
    return;
  }
  var path='/mandates/'+encodeURIComponent(mid)+'/documents/'+encodeURIComponent(docId)+'/pdf';
  return _fetchAndSavePdf(path, filenamePrefix||'dokument');
}
// CERT-COST-PUBLICATION-001 (COST-DELIVERY-EVIDENCE-001, 2026-10-09):
// liefert jetzt ein TYPISIERTES Ergebnis statt stillschweigend undefined --
// Aufrufer, die eine Zustellungs-Behauptung ("ausgehaendigt"/"gespeichert")
// an einen Download knuepfen wollen (siehe downloadCostDisclosurePdf()),
// muessen das reale Ergebnis kennen (status: 'saved'|'cancelled'|'failed')
// statt blind von einem bloss gestarteten Request auf Erfolg zu schliessen.
// Bestehende Aufrufer, die den Rueckgabewert ignorieren, bleiben unveraendert
// funktionsfaehig (kein Breaking-Change).
async function _fetchAndSavePdf(path, filenamePrefix){
  // U-25: ausloesenden Button erfassen, Double-Click-Guard + Loading-State
  var _trigBtn = null;
  try { _trigBtn = (typeof event !== 'undefined' && event) ? (event.currentTarget || event.target) : null; } catch(e){}
  if(_trigBtn && _trigBtn.classList && _trigBtn.classList.contains('is-loading')) return {status:'cancelled', reason:'already-loading'};
  _pdfBtnLoading(_trigBtn, true, 'PDF wird generiert…');
  try{
    var token=await API.getToken();
    var headers={};
    if(token)headers['Authorization']='Bearer '+token;
    var requestPdf=async function(baseUrl){
      var controller=(typeof AbortController!=='undefined')?new AbortController():null;
      var timeoutId=controller?setTimeout(function(){controller.abort();},60000):null;
      try{
        return await fetch(baseUrl+path,{headers:headers,signal:controller?controller.signal:undefined});
      }finally{
        if(timeoutId)clearTimeout(timeoutId);
      }
    };
    var base=await API.baseUrl();
    var res;
    try{
      res=await requestPdf(base);
    }catch(fetchErr){
      if(API&&typeof API.baseUrl==='function'){
        API._baseUrl=null;
        var freshBase=await API.baseUrl();
        if(freshBase&&freshBase!==base){
          res=await requestPdf(freshBase);
        }else{
          throw fetchErr;
        }
      }else{
        throw fetchErr;
      }
    }
    if(!res.ok){
      var msg='PDF-Generierung fehlgeschlagen (HTTP '+res.status+')';
      try{
        var detailText=await res.text();
        if(detailText){
          try{
            var parsed=JSON.parse(detailText);
            if(parsed&&parsed.detail){
              detailText=typeof parsed.detail==='string'?parsed.detail:(parsed.detail.message||JSON.stringify(parsed.detail));
            }
          }catch(parseErr){}
          msg+=': '+detailText.slice(0,500);
        }
      }catch(readErr){}
      if(window.showAppError){showAppError(msg);}else{uiAlert({level:'error',message:msg});}
      return {status:'failed', reason:msg};
    }
    var blob=await res.blob();
    // CERT-COST-PUBLICATION-001 (COST-ARTIFACT-EVIDENCE-001): Byte-Hash der
    // tatsaechlich heruntergeladenen PDF-Bytes, damit ein Aufrufer (z.B. der
    // Kostenausweis-Download) sich auf eine reale, pruefbare Artefakt-
    // Identitaet beziehen kann statt auf eine blosse Behauptung. Rein additiv
    // und non-blocking -- schlaegt die Hash-Berechnung fehl (z.B. kein
    // window.crypto.subtle in einer sehr alten Umgebung), bleibt der Download
    // selbst unangetastet.
    var byteSha256=null;
    try{
      if(window.crypto&&window.crypto.subtle&&typeof window.crypto.subtle.digest==='function'){
        var digestBuf=await window.crypto.subtle.digest('SHA-256', await blob.arrayBuffer());
        byteSha256=Array.prototype.map.call(new Uint8Array(digestBuf), function(b){
          return ('0'+b.toString(16)).slice(-2);
        }).join('');
      }
    }catch(hashErr){ console.warn('PDF-Byte-Hash konnte nicht berechnet werden (non-blocking):', hashErr); }
    var url=URL.createObjectURL(blob);
    // Bug-Fix 2026-05-18: window.open(url) wird oft als Popup blockiert;
    // Download via versteckten <a>-Klick (H-212: Fehler zeigen nur die Meldung).
    // Plus: Filename aus Content-Disposition-Header extrahieren falls da.
    var filename = filenamePrefix + '_' + (new Date().toISOString().slice(0,10).replace(/-/g,'')) + '.pdf';
    try {
      var disp = res.headers.get('Content-Disposition') || '';
      var match = disp.match(/filename="?([^"]+)"?/i);
      if (match && match[1]) filename = match[1];
    } catch(e) {}
    if(window.desktop&&typeof window.desktop.savePdfFile==='function'){
      var base64=await blobToBase64(blob);
      var saved=await window.desktop.savePdfFile({filename:filename,base64:base64});
      if(saved&&saved.ok){
        try{ if(window.showAppSuccess) showAppSuccess('PDF gespeichert', {title:'Download'}); }catch(saveNoticeErr){}
        return {status:'saved', filename:filename, byte_sha256:byteSha256};
      }else{
        try{ if(window.showAppInfo) showAppInfo('PDF-Speichern abgebrochen', {title:'Download'}); }catch(cancelNoticeErr){}
        return {status:'cancelled', filename:filename, byte_sha256:byteSha256};
      }
    }
    var a = document.createElement('a');
    a.href = url;
    a.download = filename;
    a.target = '_blank';
    a.rel = 'noopener noreferrer';
    a.style.display = 'none';
    document.body.appendChild(a);
    a.click();
    // DOM-Aufraeumen + Blob-URL revoken
    setTimeout(function(){
      try { document.body.removeChild(a); } catch(e) {}
      try { URL.revokeObjectURL(url); } catch(e) {}
    }, 60000);
    try { if(window.showAppSuccess) showAppSuccess('PDF '+filename+' heruntergeladen', {title:'Download'}); } catch(noticeErr){}
    return {status:'saved', filename:filename, byte_sha256:byteSha256};
  }catch(err){
    console.error('downloadServerPdf failed:',err);
    var reason=(err&&err.name==='AbortError')?'Zeitüberschreitung beim PDF-Download.':(err&&err.message||'unbekannter Fehler');
    if(String(reason).match(/Failed to fetch|NetworkError|Verbindung|refused|ECONNREFUSED/i)){
      reason='Backend nicht erreichbar. Bitte App neu starten oder kurz warten und erneut versuchen.';
    }
    var emsg='PDF-Generierung fehlgeschlagen: '+reason;
    if(window.showAppError){showAppError(emsg);}else{uiAlert({level:'error',message:emsg});}
    return {status:'failed', reason:String(reason)};
  } finally {
    // U-25: Loading-State immer zurueck — auch bei early-return oder Exception
    _pdfBtnLoading(_trigBtn, false);
  }
}
function blobToBase64(blob){
  return new Promise(function(resolve,reject){
    var reader=new FileReader();
    reader.onload=function(){
      var result=String(reader.result||'');
      var comma=result.indexOf(',');
      resolve(comma>=0?result.slice(comma+1):result);
    };
    reader.onerror=function(){reject(reader.error||new Error('PDF konnte nicht gelesen werden.'));};
    reader.readAsDataURL(blob);
  });
}
function riskBelongsToMandate(risk, mandateId){
  var activeMandateId=mandateId!=null?mandateId:getActiveMandateId();
  if(!risk||!risk.id||!activeMandateId||risk.mandate_id==null)return false;
  if(risk.final_score_x10==null&&risk.override_score_x10==null)return false;
  return String(risk.mandate_id)===String(activeMandateId);
}
function riskJsonFieldIsType(raw,type){
  if(raw==null)return false;
  try{
    var parsed=JSON.parse(String(raw));
    if(type==='array')return Array.isArray(parsed);
    if(type==='object')return parsed&&typeof parsed==='object'&&!Array.isArray(parsed);
  }catch(e){}
  return false;
}
function riskAssessmentHasCurrentSchemaMarkers(risk){
  return riskJsonFieldIsType(risk&&risk.knowledge_services_json,'object')
    && riskJsonFieldIsType(risk&&risk.knowledge_instruments_json,'object')
    && riskJsonFieldIsType(risk&&risk.income_sources_json,'array');
}
function riskAnswerText(item){
  return decodeMojibakeText(String(item&&item.answer_label||'')).trim().toLowerCase()
    .replace(/ä/g,'ae').replace(/ö/g,'oe').replace(/ü/g,'ue').replace(/ß/g,'ss');
}
function riskAnswerPoints(item){
  var n=Number(item&&item.answer_points);
  return Number.isFinite(n)?Math.round(n):null;
}
function riskAnswerPointsAllowed(questionNumber,points){
  var allowed={
    1:{0:true},2:{0:true},3:{0:true,1:true,2:true,3:true,4:true},4:{0:true},
    5:{0:true,1:true,2:true,3:true,4:true},6:{0:true,3:true,6:true,9:true,12:true},
    7:{0:true,3:true,6:true,9:true,12:true},8:{0:true},
    9:{1:true,2:true,3:true,4:true},10:{1:true,2:true,3:true,4:true},11:{1:true,2:true,3:true,4:true}
  };
  return !!(allowed[questionNumber]&&allowed[questionNumber][points]);
}
function riskAnswerMatchesCurrentQuestionnaire(questionNumber,item){
  var text=riskAnswerText(item);
  var points=riskAnswerPoints(item);
  if(!text||!riskAnswerPointsAllowed(questionNumber,points))return false;
  if(questionNumber===1)return text.indexOf('finanzdienstleistungen:')===0;
  if(questionNumber===2)return text.indexOf('finanzinstrumente:')===0;
  if(questionNumber===3||questionNumber===5||questionNumber===6)return text.indexOf('chf')>=0;
  if(questionNumber===4)return text.indexOf('herkunft:')===0;
  if(questionNumber===7)return text.indexOf('%')>=0;
  if(questionNumber===8){
    return text.indexOf('matrix')>=0 && ['bis 2 jahre','2 bis 3 jahre','3 bis 5 jahre','4 bis 5 jahre','5 bis 7 jahre','6 bis 7 jahre','8 bis 11 jahre','mehr als 12 jahre'].some(function(label){return text.indexOf(label)>=0;});
  }
  if(questionNumber===9)return ['kapital','kaufkraft','vermehren','wachstum'].some(function(marker){return text.indexOf(marker)>=0;});
  if(questionNumber===10)return text.indexOf('risiko')>=0||text.indexOf('wertschwankung')>=0||text.indexOf('rendite')>=0;
  if(questionNumber===11)return text.indexOf('verlust')>=0||text.indexOf('verkaufen')>=0||text.indexOf('schwankung')>=0;
  return false;
}
function riskAssessmentHasRequiredAnswers(risk){
  if(!riskAssessmentHasCurrentSchemaMarkers(risk))return false;
  var required={1:true,2:true,3:true,4:true,5:true,6:true,7:true,8:true,9:true,10:true,11:true};
  var answersByNumber={};
  var answers=Array.isArray(risk&&risk.answers)?risk.answers:[];
  answers.forEach(function(item){
    var questionNumber=Number(item&&item.question_number||0);
    if(required[questionNumber])answersByNumber[questionNumber]=item;
  });
  return Object.keys(required).every(function(key){
    var questionNumber=Number(key);
    return !!answersByNumber[questionNumber]&&riskAnswerMatchesCurrentQuestionnaire(questionNumber,answersByNumber[questionNumber]);
  });
}
function riskOverrideProfileBand(scoreX10){
  var score=Math.max(1,Math.min(10,Math.round(Number(scoreX10||10)/10)));
  if(score<=2)return 0;
  if(score<=4)return 1;
  if(score<=6)return 2;
  if(score<=8)return 3;
  if(score===9)return 4;
  return 5;
}
function riskAssessmentHasDocumentedOverride(risk){
  if(!risk||!Number(risk.is_overridden||0)||risk.override_score_x10==null)return false;
  if(!String(risk.override_reason||'').trim())return false;
  var req=riskOverrideRequirements(Number(risk.override_score_x10||0),risk);
  if(req.confirm&&!Number(risk.override_client_confirmed||0))return false;
  return !req.warn||!!Number(risk.override_warning_delivered||0);
}
function riskAssessmentReadyForStrategy(risk, mandateId){
  return riskBelongsToMandate(risk, mandateId)&&(riskAssessmentHasDocumentedOverride(risk)||riskAssessmentHasRequiredAnswers(risk));
}
function riskAssessmentRequirementMessage(risk, mandateId){
  if(!riskBelongsToMandate(risk, mandateId))return 'Bitte zuerst ein aktuelles Risikoprofil speichern.';
  if(Number(risk.is_overridden||0)&&!riskAssessmentHasDocumentedOverride(risk))return 'Der Override ist nicht vollständig dokumentiert. Bitte Begründung, Warnung und Kundenbestätigung prüfen.';
  if(!riskAssessmentHasRequiredAnswers(risk))return 'Aktuelles Risikoprofil ist unvollständig dokumentiert. Bitte alle bewerteten Fragen anklicken und erneut speichern.';
  return '';
}
function currentPersistedRiskForMandate(mandateId){
  var risk=strategyState&&strategyState.risk?strategyState.risk:null;
  return riskAssessmentReadyForStrategy(risk, mandateId)?risk:null;
}
function currentRiskAssessmentForOverride(mandateId){
  var raw=strategyState&&strategyState.currentRisk?strategyState.currentRisk:null;
  if(riskBelongsToMandate(raw, mandateId))return raw;
  var ready=strategyState&&strategyState.risk?strategyState.risk:null;
  return riskBelongsToMandate(ready, mandateId)?ready:null;
}
async function resolveRiskAssessmentForOverride(mandateId){
  var current=currentRiskAssessmentForOverride(mandateId);
  if(current)return current;
  if(!mandateId||isDemoMandateId(mandateId))return null;
  try{
    var loaded=await loadCurrentRiskAssessment(mandateId,false);
    return riskBelongsToMandate(loaded, mandateId)?loaded:null;
  }catch(e){
    if(e&&String(e.status||'')==='404')return null;
    throw e;
  }
}
async function resolveStrategyRiskForMandate(mandateId){
  var readyRisk=currentPersistedRiskForMandate(mandateId);
  if(readyRisk)return {risk:readyRisk,message:''};
  var loadedRisk=null;
  try{
    loadedRisk=await loadCurrentRiskAssessment(mandateId,false);
  }catch(e){
    if(e&&String(e.status||'')==='404'){
      return {risk:null,message:'Bitte zuerst ein aktuelles Risikoprofil speichern.'};
    }
    throw e;
  }
  return {
    risk:riskAssessmentReadyForStrategy(loadedRisk, mandateId)?loadedRisk:null,
    message:riskAssessmentRequirementMessage(loadedRisk, mandateId)
  };
}
function allocationPayloadMandateId(result){
  return result&&result.target_allocation&&result.target_allocation.mandate_id
    ? String(result.target_allocation.mandate_id)
    : null;
}
function normalizeFrequencyValue(value){
  var raw=String(value||'').trim();
  var norm=raw.toLowerCase()
    .replace(/ä/g,'ae').replace(/ö/g,'oe').replace(/ü/g,'ue')
    .replace(/\?/g,'')
    .replace(/\s+/g,'');
  var map={
    monatlich:'monatlich',
    monthly:'monatlich',
    quartalsweise:'quartalsweise',
    vierteljaehrlich:'quartalsweise',
    quarter:'quartalsweise',
    quarterly:'quartalsweise',
    'quarter-yearly':'quartalsweise',
    halbjaehrlich:'halbjährlich',
    'semi-annually':'halbjährlich',
    semiannual:'halbjährlich',
    semiannually:'halbjährlich',
    jaehrlich:'jährlich',
    annual:'jährlich',
    yearly:'jährlich',
    annually:'jährlich',
    einmalig:'einmalig',
    once:'einmalig',
    oneoff:'einmalig',
    'one-time':'einmalig'
  };
  return map[norm]||raw||'jährlich';
}
// ════════════════════════════════════════════════════════════
// SECTION: SAVE HANDLERS (saveCashflow, saveGoal, saveWealthPosition, saveClientData)
// ════════════════════════════════════════════════════════════

function cashflowFrequencyKey(value){
  return String(normalizeFrequencyValue(value)||'')
    .toLowerCase()
    .replace(/ä/g,'ae').replace(/ö/g,'oe').replace(/ü/g,'ue')
    .replace(/\?/g,'')
    .replace(/-/g,'')
    .replace(/\s+/g,'');
}
function normalizeCashflowDateValue(value){
  var raw=String(value||'').trim().slice(0,10);
  return /^\d{4}-\d{2}-\d{2}$/.test(raw)?raw:'';
}
// DATE-GROUP-001 (Audit-Feedback, 2026-10-08): Jahr/Monat/Tag-Dropdowns statt (Details: Git-Historie)
var DATE_GROUP_MONTHS_DE=['Januar','Februar','März','April','Mai','Juni','Juli','August','September','Oktober','November','Dezember'];
var DATE_GROUP_FIELDS={
  'nz-target-date':{onChange:'onGoalDateGroupChange'},
  'nz-start-date':{onChange:'updateGoalDerivedDiagnostics'},
  'acf-valid-from':{onChange:null},
  'acf-valid-until':{onChange:null}
};
function dateGroupDaysInMonth(year,month){
  return new Date(year,month,0).getDate();
}
function buildDateGroupSelects(fieldId){
  var hidden=document.getElementById(fieldId);
  if(!hidden||hidden.dataset.dateGroupBuilt==='1')return;
  var wrap=hidden.closest('.date-group');
  if(!wrap)return;
  var yearSel=wrap.querySelector('.dg-year');
  var monthSel=wrap.querySelector('.dg-month');
  var daySel=wrap.querySelector('.dg-day');
  if(!yearSel||!monthSel||!daySel)return;
  var nowYear=new Date().getFullYear();
  var yearMin=nowYear-60,yearMax=nowYear+75;
  var yearHtml='<option value="">Jahr</option>';
  for(var y=yearMin;y<=yearMax;y++){yearHtml+='<option value="'+y+'">'+y+'</option>';}
  yearSel.innerHTML=yearHtml;
  var monthHtml='<option value="">Monat</option>';
  DATE_GROUP_MONTHS_DE.forEach(function(name,idx){
    var mm=String(idx+1).padStart(2,'0');
    monthHtml+='<option value="'+mm+'">'+(idx+1)+' – '+name+'</option>';
  });
  monthSel.innerHTML=monthHtml;
  dateGroupRebuildDaySelect(fieldId,null);
  hidden.dataset.dateGroupBuilt='1';
}
function dateGroupRebuildDaySelect(fieldId,keepDay){
  var hidden=document.getElementById(fieldId);
  var wrap=hidden&&hidden.closest('.date-group');
  if(!wrap)return;
  var yearSel=wrap.querySelector('.dg-year');
  var monthSel=wrap.querySelector('.dg-month');
  var daySel=wrap.querySelector('.dg-day');
  var year=parseInt(yearSel.value,10);
  var month=parseInt(monthSel.value,10);
  var maxDay=(isFinite(year)&&isFinite(month))?dateGroupDaysInMonth(year,month):31;
  var prevDay=keepDay!=null?keepDay:parseInt(daySel.value,10);
  var html='<option value="">Tag</option>';
  for(var d=1;d<=maxDay;d++){
    var dd=String(d).padStart(2,'0');
    html+='<option value="'+dd+'">'+d+'</option>';
  }
  daySel.innerHTML=html;
  if(isFinite(prevDay)&&prevDay<=maxDay){
    daySel.value=String(prevDay).padStart(2,'0');
  }
}
function onDateGroupChange(fieldId){
  var hidden=document.getElementById(fieldId);
  var wrap=hidden&&hidden.closest('.date-group');
  if(!wrap)return;
  dateGroupRebuildDaySelect(fieldId);
  var yearSel=wrap.querySelector('.dg-year');
  var monthSel=wrap.querySelector('.dg-month');
  var daySel=wrap.querySelector('.dg-day');
  var y=yearSel.value,m=monthSel.value,d=daySel.value;
  hidden.value=(y&&m&&d)?(y+'-'+m+'-'+d):'';
  var cfg=DATE_GROUP_FIELDS[fieldId];
  if(cfg&&cfg.onChange&&typeof window[cfg.onChange]==='function'){
    window[cfg.onChange]();
  }
}
function setDateGroupValue(fieldId,isoValue){
  var hidden=document.getElementById(fieldId);
  var wrap=hidden&&hidden.closest('.date-group');
  if(!wrap){if(hidden)hidden.value=isoValue||'';return;}
  buildDateGroupSelects(fieldId);
  var yearSel=wrap.querySelector('.dg-year');
  var monthSel=wrap.querySelector('.dg-month');
  var daySel=wrap.querySelector('.dg-day');
  var iso=normalizeCashflowDateValue(isoValue);
  if(!iso){
    yearSel.value='';monthSel.value='';
    dateGroupRebuildDaySelect(fieldId,null);
    daySel.value='';
    hidden.value='';
    return;
  }
  var parts=iso.split('-');
  yearSel.value=parts[0];
  monthSel.value=parts[1];
  dateGroupRebuildDaySelect(fieldId,parseInt(parts[2],10));
  daySel.value=parts[2];
  hidden.value=iso;
}
function onGoalDateGroupChange(){
  // GOAL-HORIZON-REDUNDANCY-001 (Audit-Feedback, 2026-10-08): "Zeithorizont
  // (Jahre)" ist bei gesetztem Zieldatum nur noch eine reine, nicht editierbare
  // Anzeige (aus dem Datum abgeleitet via goalEditorHorizonYears() -- derselben
  // Funktion, die auch saveGoal() seit GOAL-HORIZON-STALE-001 verwendet).
  // Schliesst die Ursache jenes Bugs strukturell: die Maske kann nach diesem
  // Fix gar nicht mehr zwei widersprüchliche Werte gleichzeitig anzeigen.
  var horizonInput=document.getElementById('nz-horizon');
  var targetDate=getInputValue('nz-target-date');
  if(horizonInput){
    if(targetDate){
      var years=goalEditorHorizonYears();
      horizonInput.value=years>0?String(Math.max(1,Math.round(years))):'';
      horizonInput.readOnly=true;
      horizonInput.classList.add('is-computed');
      horizonInput.title='Wird aus dem Zieldatum berechnet.';
    }else{
      horizonInput.readOnly=false;
      horizonInput.classList.remove('is-computed');
      horizonInput.title='';
    }
  }
  updateGoalDerivedDiagnostics();
}
function normalizeCashflowMonthValue(value){
  var raw=String(value||'').trim().slice(0,7);
  return /^\d{4}-\d{2}$/.test(raw)?raw:'';
}
function isOneOffCashflow(value){
  return cashflowFrequencyKey(value)==='einmalig';
}
function cashflowDisplayFrequency(value){
  var map={
    monatlich:'monatlich',
    quartalsweise:'vierteljährlich',
    vierteljaehrlich:'vierteljährlich',
    quarterly:'vierteljährlich',
    quarteryearly:'vierteljährlich',
    halbjaehrlich:'halbjährlich',
    semiannual:'halbjährlich',
    semiannually:'halbjährlich',
    jaehrlich:'jährlich',
    annual:'jährlich',
    yearly:'jährlich',
    einmalig:'einmalig'
  };
  return map[cashflowFrequencyKey(value)]||String(value||'');
}
function isCapitalWithdrawalCategory(value){
  return ['3a Kapitalbezug','PK Kapitalbezug','FZK Kapitalbezug'].indexOf(String(value||'').trim())>=0;
}
function isCapitalWithdrawalCashflow(cashflowType,category,freq){
  return String(cashflowType||'')==='Income' && isOneOffCashflow(freq) && isCapitalWithdrawalCategory(category);
}
function cashflowCapitalMetaLabel(cashflow){
  var parts=[];
  var gross=Number(cashflow&&cashflow.gross_amount_rappen||0);
  var tax=Number(cashflow&&cashflow.tax_amount_rappen||0);
  if(gross>0)parts.push('Brutto '+formatRappen(gross,cashflow&&cashflow.currency));
  if(tax>0)parts.push('Steuer '+formatRappen(tax,cashflow&&cashflow.currency));
  return parts.join(' · ');
}
function cashflowOneOffDateLabel(value,precision){
  var raw=normalizeCashflowDateValue(value);
  if(!raw)return '';
  if(String(precision||'').toLowerCase()==='month')return raw.slice(5,7)+'.'+raw.slice(0,4);
  return formatDateSwiss(raw);
}
function cashflowAmountLabel(freq,cashflowType,category){
  var e=currentCashflowEditId&&currentCashflows.find(function(i){return i&&String(i.id||'')===String(currentCashflowEditId);}),c=' ('+(ccyOf(e&&e.currency)||newRecordCurrency())+') *';
  if(isCapitalWithdrawalCashflow(cashflowType,category,freq))return 'Nettozufluss'+c;
  return (isOneOffCashflow(freq)?'Betrag':'Betrag pro Periode')+c;
}
function cashflowTimingLabel(cashflow){
  var start=normalizeCashflowDateValue(cashflow&&cashflow.valid_from);
  var end=normalizeCashflowDateValue(cashflow&&cashflow.valid_until);
  var precision=String(cashflow&&cashflow.timing_precision||'').trim().toLowerCase();
  var parts=[];
  if(cashflow&&cashflow.notes)parts.push(cashflow.notes);
  if(isOneOffCashflow(cashflow&&cashflow.frequency)){
    parts.push('einmalig');
    // WITHDRAWAL-TIMING-001 (Phase 0, Honesty-Fix): das gespeicherte Datum ist
    // reine Dokumentation. contribution_for_year() prueft fuer einmalige
    // Cashflows nur event_date.year == year -- Tag/Monat wirken sich NICHT auf
    // die Jahresprojektion aus. Darum hier immer als Referenzdatum kennzeichnen,
    // statt eine Tages-/Monatspraezision vorzutaeuschen, die das Modell nicht hat.
    if(start||end)parts.push((precision==='month'?'im ':'am ')+cashflowOneOffDateLabel(start||end,precision)+' (Referenzdatum, ohne Wirkung auf die Jahresprojektion)');
  }else{
    parts.push(cashflowDisplayFrequency(cashflow&&cashflow.frequency||'jaehrlich'));
    if(start&&end)parts.push('ab '+formatDateSwiss(start)+' bis '+formatDateSwiss(end));
    else if(start)parts.push('ab '+formatDateSwiss(start));
    else if(end)parts.push('bis '+formatDateSwiss(end));
    else parts.push(derivedAmortizationEndLabel(cashflow)||'unbefristet');
  }
  var capitalMeta=cashflowCapitalMetaLabel(cashflow);
  if(capitalMeta)parts.push(capitalMeta);
  return parts.join(' · ');
}
function cashflowConversationCategory(item){
  var raw=normalizeRiskText((item&&((item.notes||item.category||item.label)||'')));
  var type=String(item&&item.cashflow_type||item&&item.type||'');
  if(type==='Income'){
    if(raw.indexOf('lohn')>=0||raw.indexOf('erwerb')>=0||raw.indexOf('gehalt')>=0||raw.indexOf('beruf')>=0)return 'Erwerbseinkommen';
    if(raw.indexOf('kapital')>=0||raw.indexOf('dividend')>=0||raw.indexOf('zins')>=0)return 'Kapitalerträge';
    if(raw.indexOf('miet')>=0)return 'Mieteinnahmen';
    if(raw.indexOf('3a')>=0||raw.indexOf('pk')>=0||raw.indexOf('fzk')>=0||raw.indexOf('vorsorge')>=0)return 'Vorsorge-Bezüge';
    return 'Weitere Zuflüsse';
  }
  if(raw.indexOf('lebens')>=0||raw.indexOf('haushalt')>=0||raw.indexOf('fixkosten')>=0||raw.indexOf('variable')>=0)return 'Lebenshaltung';
  if(raw.indexOf('steuer')>=0)return 'Steuern';
  if(raw.indexOf('hypothek')>=0||raw.indexOf('kredit')>=0)return 'Hypothek / Kredit';
  if(raw.indexOf('bvg')>=0||raw.indexOf('vorsorge')>=0||raw.indexOf('versicherung')>=0||raw.indexOf('3a')>=0)return 'BVG / Vorsorge';
  return 'Weitere Abflüsse';
}
function cashflowConversationCategoryRank(label,isIncome){
  var order=isIncome
    ? ['Erwerbseinkommen','Kapitalerträge','Mieteinnahmen','Vorsorge-Bezüge','Weitere Zuflüsse']
    : ['Lebenshaltung','Steuern','Hypothek / Kredit','BVG / Vorsorge','Weitere Abflüsse'];
  var idx=order.indexOf(label);
  return idx>=0?idx:order.length;
}
function cashflowStructureSegment(item,isIncome){
  var oneOff=!!(isOneOffCashflow(item&&item.frequency)||String(item&&item.nature||'').toLowerCase()==='einmalig');
  if(isIncome)return oneOff?'Kapitalzuflüsse':'Laufende Einnahmen';
  return oneOff?'Einmalige Ausgaben':'Laufende Ausgaben';
}
function cashflowStructureSegmentRank(label,isIncome){
  var order=isIncome
    ? ['Laufende Einnahmen','Kapitalzuflüsse']
    : ['Laufende Ausgaben','Einmalige Ausgaben'];
  var idx=order.indexOf(label);
  return idx>=0?idx:order.length;
}
function sortCashflowsForConversation(items,isIncome){
  return (items||[]).slice().sort(function(a,b){
    var segmentA=cashflowStructureSegment(a,isIncome);
    var segmentB=cashflowStructureSegment(b,isIncome);
    var segmentDiff=cashflowStructureSegmentRank(segmentA,isIncome)-cashflowStructureSegmentRank(segmentB,isIncome);
    if(segmentDiff!==0)return segmentDiff;
    var catA=cashflowConversationCategory(a);
    var catB=cashflowConversationCategory(b);
    var rankDiff=cashflowConversationCategoryRank(catA,isIncome)-cashflowConversationCategoryRank(catB,isIncome);
    if(rankDiff!==0)return rankDiff;
    return String(a&&a.label||'').localeCompare(String(b&&b.label||''),'de-CH');
  });
}
function renderGroupedCashflowRows(items,isIncome,renderRow){
  if(!items.length){
    return '<div style="font-size:12px;color:var(--n4);padding:6px 0 8px">'+(isIncome?'Noch keine Zuflüsse erfasst.':'Noch keine Ausgaben erfasst.')+'</div>';
  }
  var sorted=sortCashflowsForConversation(items,isIncome);
  var html='';
  var currentSegment='';
  var currentGroup='';
  sorted.forEach(function(item){
    var segment=cashflowStructureSegment(item,isIncome);
    var group=cashflowConversationCategory(item);
    if(segment!==currentSegment){
      currentSegment=segment;
      currentGroup='';
      html+='<div style="font-size:12px;font-weight:700;letter-spacing:0.06em;text-transform:uppercase;color:var(--n7);margin:10px 0 6px">'+escapeHtml(segment)+'</div>';
    }
    if(group!==currentGroup){
      currentGroup=group;
      html+='<div class="cf-sec">'+escapeHtml(group)+'</div>';
    }
    html+=renderRow(item,isIncome);
  });
  return html;
}
// Validierung 2026-06-11: IST-Summary aus dem occurrence-genauen Backend-Summary
// speisen (Single-Source-of-Truth). Das Backend annualisiert wiederkehrende Flows
// und beruecksichtigt valid_from/until-Fenster + Inflation korrekt — das Frontend
// soll diese Zahlen NICHT falsch nachrechnen (war: Faktor 12/4/2 zu tief).
function cashflowBreakdownFromSummary(summary){
  if(!summary||summary.total_income_rappen==null)return null;
  return {
    recurringIncomeRappen:Number(summary.recurring_income_rappen||0),
    capitalInflowsRappen:Number(summary.capital_inflow_rappen||0),
    recurringExpenseRappen:Number(summary.recurring_expense_rappen||0),
    capitalOutflowsRappen:Number(summary.capital_outflow_rappen||0),
    totalInflowRappen:Number(summary.total_income_rappen||0),
    totalExpenseRappen:Number(summary.total_expense_rappen||0),
    netCashflowRappen:Number(summary.surplus_rappen||0)
  };
}
// Fallback (nur wenn Backend-Summary fehlt): annualisiert wiederkehrende Flows via
// Frequenz-Faktor und filtert das valid_from/until-Fenster auch fuer wiederkehrende.
var CF_FREQ_FACTOR={monatlich:12,quartalsweise:4,vierteljaehrlich:4,halbjaehrlich:2,jaehrlich:1};
function cashflowBreakdownForYear(items,summaryYear){
  var year=Number(summaryYear||new Date().getFullYear());
  var yearStart=year+'-01-01', yearEnd=year+'-12-31';
  var result={
    recurringIncomeRappen:0,
    capitalInflowsRappen:0,
    recurringExpenseRappen:0,
    capitalOutflowsRappen:0,
    totalInflowRappen:0,
    totalExpenseRappen:0,
    netCashflowRappen:0
  };
  (Array.isArray(items)?items:[]).forEach(function(item){
    if(!item)return;
    var amount=Number(item.amount_rappen||0);
    if(!amount)return;
    var isOneOff=!!(isOneOffCashflow(item.frequency)||String(item.nature||'').toLowerCase()==='einmalig');
    var vfrom=normalizeCashflowDateValue(item.valid_from);
    var vuntil=normalizeCashflowDateValue(item.valid_until);
    if(vfrom&&vuntil&&String(vuntil)<String(vfrom))return; // invalides Fenster
    var type=String(item.cashflow_type||'');
    if(isOneOff){
      var start=vfrom||vuntil;
      var flowYear=start?parseInt(String(start).slice(0,4),10):year;
      if(isFinite(flowYear)&&flowYear!==year)return;
      if(type==='Income')result.capitalInflowsRappen+=amount;
      else if(type==='Expense')result.capitalOutflowsRappen+=amount;
    }else{
      if(vuntil&&String(vuntil).slice(0,10)<yearStart)return; // Fenster vor Jahr geendet
      if(vfrom&&String(vfrom).slice(0,10)>yearEnd)return;      // Fenster startet nach Jahr
      var annual=amount*(CF_FREQ_FACTOR[cashflowFrequencyKey(item.frequency)]||1);
      if(type==='Income')result.recurringIncomeRappen+=annual;
      else if(type==='Expense')result.recurringExpenseRappen+=annual;
    }
  });
  result.totalInflowRappen=result.recurringIncomeRappen+result.capitalInflowsRappen;
  result.totalExpenseRappen=result.recurringExpenseRappen+result.capitalOutflowsRappen;
  result.netCashflowRappen=result.totalInflowRappen-result.totalExpenseRappen;
  return result;
}
function normalizeAllocationLayout(){
  var page=document.getElementById('page-al');
  if(!page)return;
  var pad=page.querySelector('.pad');
  if(!pad)return;
  var mainGrid=document.getElementById('aa-main-grid');
  if(!mainGrid){
    mainGrid=document.createElement('div');
    mainGrid.id='aa-main-grid';
    mainGrid.className='aa-main-grid';
    pad.insertBefore(mainGrid,pad.firstChild||null);
  }
  var assetsCol=document.getElementById('aa-assets-col');
  if(!assetsCol){
    assetsCol=document.createElement('div');
    assetsCol.id='aa-assets-col';
    assetsCol.className='aa-assets-col';
    mainGrid.appendChild(assetsCol);
  }
  var projectionCol=document.getElementById('aa-projection-col');
  if(!projectionCol){
    projectionCol=document.createElement('div');
    projectionCol.id='aa-projection-col';
    projectionCol.className='aa-projection-col';
    mainGrid.appendChild(projectionCol);
  }
  var assetsGrid=page.querySelector('.alloc-top-grid');
  if(assetsGrid&&assetsGrid.parentNode!==assetsCol)assetsCol.appendChild(assetsGrid);
  // STRATEGY-BLOCKS-PANEL-001: der Strategiebausteine-Balken steht immer direkt
  // ueber dem Asset-Allocation-Grid (volle Breite), auch nach dem Umbau.
  var blocksPanel=document.getElementById('aa-strategy-blocks');
  if(blocksPanel&&mainGrid.parentNode&&blocksPanel.nextElementSibling!==mainGrid){
    mainGrid.parentNode.insertBefore(blocksPanel,mainGrid);
  }
  // Das Stale-Banner (STALE-RESULT-DISPLAY-001) und das Meldungs-Banner stehen
  // direkt ueber dem Balken: eine Baustein-Aenderung zeigt ihre Meldung dort,
  // wo sie ausgeloest wurde, nicht unterhalb des Grids.
  if(blocksPanel&&blocksPanel.parentNode===mainGrid.parentNode){
    ['al-dirty-banner','al-message-banner'].forEach(function(id){
      var banner=document.getElementById(id);
      if(banner&&banner.parentNode===blocksPanel.parentNode&&banner.nextElementSibling!==blocksPanel
        &&!(id==='al-dirty-banner'&&banner.nextElementSibling&&banner.nextElementSibling.id==='al-message-banner')){
        blocksPanel.parentNode.insertBefore(banner,blocksPanel);
      }
    });
  }
  var legacyGrid=page.querySelector('.g2');
  var projectionCard=document.getElementById('aa-projection-card');
  var whyCard=document.getElementById('aa-why-card');
  if(!projectionCard&&legacyGrid){
    var legacyCards=Array.prototype.slice.call(legacyGrid.children||[]).filter(function(node){
      return node&&node.classList&&node.classList.contains('card');
    });
    projectionCard=legacyCards[0]||null;
    whyCard=whyCard||legacyCards[1]||null;
  }
  if(projectionCard){
    projectionCard.id='aa-projection-card';
    if(projectionCard.parentNode!==projectionCol)projectionCol.appendChild(projectionCard);
  }
  if(projectionCard){
    var body=projectionCard.querySelector('.cbody');
    var chartGrid=document.getElementById('aa-proj-chart-grid');
    var metrics=document.getElementById('aa-proj-metrics');
    var flowShell=document.getElementById('aa-flow-timeline-shell');
    if(body&&!flowShell){
      flowShell=document.createElement('div');
      flowShell.id='aa-flow-timeline-shell';
      flowShell.className='aa-flow-timeline';
      flowShell.innerHTML='<div class="aa-flow-timeline-note">Die Soll-Prognose oben berücksichtigt weiterhin alle Cashflows inklusive 3a-Bezügen, einmaliger Kapitalzuflüsse und Kapitalabflüsse. Der Zeitstrahl darunter ist die Legende dazu: laufende Einnahmen, laufende Ausgaben sowie punktuelle Vermögenszu- und -abflüsse auf derselben Zeitachse.</div><div id="aa-cashflow-timeline"></div>';
      if(chartGrid&&chartGrid.parentNode===body){
        if(metrics&&metrics.parentNode===body)body.insertBefore(flowShell,metrics);
        else chartGrid.insertAdjacentElement('afterend',flowShell);
      }else if(metrics&&metrics.parentNode===body){
        body.insertBefore(flowShell,metrics);
      }else{
        body.appendChild(flowShell);
      }
    }
  }
  if(whyCard){
    whyCard.id='aa-why-card';
    whyCard.style.margin='0 24px 12px';
    var anchor=document.getElementById('aa-simulation-card');
    if(anchor&&whyCard.previousElementSibling!==anchor){
      anchor.parentNode.insertBefore(whyCard,anchor.nextSibling);
    }else if(!anchor&&whyCard.parentNode!==page){
      page.appendChild(whyCard);
    }
  }
  if(legacyGrid){
    if(!legacyGrid.children.length)legacyGrid.remove();
    else legacyGrid.style.display='none';
  }
}
function allocationTimelineRange(result){
  var sim=simulationPayload(result);
  var labels=(sim&&Array.isArray(sim.year_labels)?sim.year_labels:[]).map(function(label){
    var num=parseInt(String(label||''),10);
    return isFinite(num)?num:null;
  }).filter(function(value){return value!=null;});
  if(!labels.length){
    var projection=activeClientCashflowProjection();
    labels=(projection&&Array.isArray(projection.years)?projection.years:[]).map(function(row){
      var num=parseInt(String(row&&row.year||''),10);
      return isFinite(num)?num:null;
    }).filter(function(value){return value!=null;});
  }
  if(!labels.length){
    var startYear=(new Date()).getFullYear();
    labels=Array.from({length:11},function(_,idx){return startYear+idx;});
  }
  labels=Array.from(new Set(labels)).sort(function(a,b){return a-b;});
  var start=labels[0];
  var end=labels[labels.length-1];
  var startDate=new Date(start,0,1,0,0,0,0);
  var endDate=new Date(end,11,31,23,59,59,999);
  return {
    labels:labels,
    // 2026-07-01: ausgeduennte Jahres-Ticks fuer die Zeitachse (max ~12), damit
    // lange Horizonte (Auto bis Lebensende = bis zu ~100 Jahre) nicht als
    // gequetschte 1-Zelle-pro-Jahr-Liste erscheinen. Die Balken sind prozent-
    // positioniert (Datum->%), daher unabhaengig von der Tick-Anzahl; nur die
    // Achsen-Labels + Gitterlinien werden ausgeduennt.
    tickLabels:allocationTimelineThinYears(labels,12),
    startYear:start,
    endYear:end,
    startDate:startDate,
    endDate:endDate,
    spanMs:Math.max(1,endDate.getTime()-startDate.getTime())
  };
}
function allocationTimelineThinYears(labels,maxTicks){
  var list=Array.isArray(labels)?labels:[];
  var L=list.length;
  var max=Math.max(2,Number(maxTicks||12));
  if(L<=max)return list.slice();
  var step=Math.ceil((L-1)/(max-1));
  var out=[];
  for(var i=0;i<L;i+=step)out.push(list[i]);
  if(out[out.length-1]!==list[L-1])out.push(list[L-1]);
  return out;
}
function allocationTimelineIsOneOff(item){
  return !!(isOneOffCashflow(item&&item.frequency)||String(item&&item.nature||'').toLowerCase()==='einmalig');
}
function allocationTimelineSectionLabel(item){
  var isIncome=String(item&&item.cashflow_type||'')==='Income';
  if(allocationTimelineIsOneOff(item))return isIncome?'Kapitalzuflüsse':'Kapitalabflüsse';
  return isIncome?'Laufende Einnahmen':'Laufende Ausgaben';
}
function allocationTimelineSectionRank(label){
  var order=['Laufende Einnahmen','Laufende Ausgaben','Kapitalzuflüsse','Kapitalabflüsse'];
  var idx=order.indexOf(label);
  return idx>=0?idx:order.length;
}
function allocationTimelineDateOrFallback(value,fallback,endOfDay){
  var raw=normalizeCashflowDateValue(value);
  if(!raw)return new Date(fallback.getTime());
  return new Date(raw+'T'+(endOfDay?'23:59:59':'00:00:00'));
}
function allocationTimelineOffsetPct(date,range){
  var time=Math.min(range.endDate.getTime(),Math.max(range.startDate.getTime(),date.getTime()));
  return ((time-range.startDate.getTime())/range.spanMs)*100;
}
function allocationTimelineRangeLabelLegacy(item){
  var start=normalizeCashflowDateValue(item&&item.valid_from);
  var end=normalizeCashflowDateValue(item&&item.valid_until);
  if(allocationTimelineIsOneOff(item)){
    if(start||end)return 'am '+formatDateSwiss(start||end);
    return 'einmalig';
  }
  if(start&&end)return formatDateSwiss(start)+' - '+formatDateSwiss(end);
  if(start)return 'ab '+formatDateSwiss(start);
  if(end)return 'bis '+formatDateSwiss(end);
  return 'laufend';
}
function allocationTimelineSubLabelLegacy(item){
  var amount=formatRappen(Math.abs(Number(item&&item.amount_rappen||0)),item&&item.currency);
  var prefix=String(item&&item.cashflow_type||'')==='Income'?'+':'-';
  return prefix+amount+' · '+cashflowDisplayFrequency(item&&item.frequency||'jaehrlich')+' · '+allocationTimelineRangeLabel(item);
}
function allocationTimelineBarHtmlLegacy(item,range){
  var startDate=allocationTimelineDateOrFallback(item&&item.valid_from,range.startDate,false);
  var endDate=normalizeCashflowDateValue(item&&item.valid_until)
    ? allocationTimelineDateOrFallback(item&&item.valid_until,range.endDate,true)
    : new Date(range.endDate.getTime());
  if(endDate.getTime()<range.startDate.getTime()||startDate.getTime()>range.endDate.getTime())return '';
  if(endDate.getTime()<startDate.getTime())endDate=new Date(startDate.getTime());
  var left=allocationTimelineOffsetPct(startDate,range);
  var right=allocationTimelineOffsetPct(endDate,range);
  var width=Math.max(2,right-left);
  var isIncome=String(item&&item.cashflow_type||'')==='Income';
  var laneTicks=(range&&Array.isArray(range.tickLabels)&&range.tickLabels.length)?range.tickLabels:range.labels;
  var laneGrid='<div class="aa-flow-timeline-lane-grid" style="grid-template-columns:repeat('+laneTicks.length+',minmax(0,1fr))">'+laneTicks.map(function(){return '<span></span>';}).join('')+'</div>';
  return '<div class="aa-flow-timeline-row">'
    +'<div class="aa-flow-timeline-meta">'
    +'<div class="aa-flow-timeline-label">'+escapeHtml(String(item&&item.label||'Cashflow'))+'</div>'
    +'<div class="aa-flow-timeline-sub">'+escapeHtml(allocationTimelineSubLabel(item))+'</div>'
    +'</div>'
    +'<div class="aa-flow-timeline-lane">'
    +laneGrid
    +'<div class="aa-flow-timeline-bar '+(isIncome?'aa-flow-timeline-bar-income':'aa-flow-timeline-bar-expense')+'" style="left:'+left.toFixed(2)+'%;width:'+width.toFixed(2)+'%">'
    +'<span class="aa-flow-timeline-range">'+escapeHtml(allocationTimelineRangeLabel(item))+'</span>'
    +'</div>'
    +'</div>'
    +'</div>';
}
function isAllocationTimelineCashflow(item){
  if(!item)return false;
  if(Object.prototype.hasOwnProperty.call(item,'is_active')&&Number(item.is_active||0)===0)return false;
  var type=String(item.cashflow_type||item.type||'');
  return type==='Income'||type==='Expense';
}
// 2026-05-16: 3 identische Duplikate (allocationTimelineIsOneOff,
// allocationTimelineSectionLabel, allocationTimelineSectionRank) entfernt —
// Original-Definitionen stehen in Z 13270-13278 und sind ausreichend.
function allocationTimelineRangeLabel(item){
  var start=normalizeCashflowDateValue(item&&item.valid_from);
  var end=normalizeCashflowDateValue(item&&item.valid_until);
  if(allocationTimelineIsOneOff(item)){
    if(start||end)return 'am '+formatDateSwiss(start||end);
    return 'einmalig';
  }
  if(start&&end)return formatDateSwiss(start)+' - '+formatDateSwiss(end);
  if(start)return 'ab '+formatDateSwiss(start);
  if(end)return 'bis '+formatDateSwiss(end);
  return 'laufend';
}
function allocationTimelineSubLabel(item){
  var amount=formatRappen(Math.abs(Number(item&&item.amount_rappen||0)),item&&item.currency);
  var prefix=String(item&&item.cashflow_type||'')==='Income'?'+':'-';
  var frequencyLabel=allocationTimelineIsOneOff(item)?'einmalig':cashflowDisplayFrequency(item&&item.frequency||'jaehrlich');
  return prefix+amount+' | '+frequencyLabel+' | '+allocationTimelineRangeLabel(item);
}
function allocationTimelineHoverLabel(item){
  var label=String(item&&item.label||'Cashflow');
  var section=allocationTimelineSectionLabel(item);
  var detail=allocationTimelineSubLabel(item);
  return label+'\n'+section+'\n'+detail;
}
function allocationTimelineBarHtml(item,range){
  var startDate=allocationTimelineDateOrFallback(item&&item.valid_from,range.startDate,false);
  var endDate=normalizeCashflowDateValue(item&&item.valid_until)
    ? allocationTimelineDateOrFallback(item&&item.valid_until,range.endDate,true)
    : new Date(range.endDate.getTime());
  if(endDate.getTime()<range.startDate.getTime()||startDate.getTime()>range.endDate.getTime())return '';
  var isOneOff=allocationTimelineIsOneOff(item);
  if(isOneOff)endDate=new Date(startDate.getTime());
  if(endDate.getTime()<startDate.getTime())endDate=new Date(startDate.getTime());
  var left=allocationTimelineOffsetPct(startDate,range);
  var right=allocationTimelineOffsetPct(endDate,range);
  var width=Math.max(isOneOff?2.2:2,right-left);
  var isIncome=String(item&&item.cashflow_type||'')==='Income';
  var barClass=isOneOff
    ? (isIncome?'aa-flow-timeline-bar aa-flow-timeline-bar-capital-income':'aa-flow-timeline-bar aa-flow-timeline-bar-capital-expense')
    : (isIncome?'aa-flow-timeline-bar aa-flow-timeline-bar-income':'aa-flow-timeline-bar aa-flow-timeline-bar-expense');
  var hoverLabel=escapeHtml(allocationTimelineHoverLabel(item));
  var laneTicks=(range&&Array.isArray(range.tickLabels)&&range.tickLabels.length)?range.tickLabels:range.labels;
  var laneGrid='<div class="aa-flow-timeline-lane-grid" style="grid-template-columns:repeat('+laneTicks.length+',minmax(0,1fr))">'+laneTicks.map(function(){return '<span></span>';}).join('')+'</div>';
  return '<div class="aa-flow-timeline-row">'
    +'<div class="aa-flow-timeline-lane">'
    +laneGrid
    +'<div class="'+barClass+'" data-aa-tooltip="'+hoverLabel+'" aria-label="'+hoverLabel+'" tabindex="0" style="left:'+left.toFixed(2)+'%;width:'+width.toFixed(2)+'%">'
    +'<span class="aa-flow-timeline-range">'+escapeHtml(allocationTimelineRangeLabel(item))+'</span>'
    +'</div>'
    +'</div>'
    +'</div>';
}
function allocationTimelineFallbackFlows(result){
  var rows=activeClientCashflowProjectionRows();
  if(!rows.length)return [];
  var flows=[];
  var pushRecurringSpans=function(cashflowType,label,field){
    var startYear=null;
    var endYear=null;
    var amountRappen=0;
    var flush=function(){
      if(startYear==null||!amountRappen)return;
      flows.push({
        label:label,
        cashflow_type:cashflowType,
        frequency:'jaehrlich',
        nature:'wiederkehrend',
        valid_from:String(startYear)+'-01-01',
        valid_until:String(endYear)+'-12-31',
        amount_rappen:amountRappen,
        currency:cashflowProjectionCurrency()  // G7 N4: Projektion (Server amount_currency)
      });
      startYear=null;
      endYear=null;
      amountRappen=0;
    };
    rows.forEach(function(row){
      var year=Number(row&&row.year||0);
      var value=Number(row&&row[field]||0);
      if(!(year&&value>0)){
        flush();
        return;
      }
      if(startYear==null){
        startYear=year;
        endYear=year;
        amountRappen=value;
        return;
      }
      if(value===amountRappen&&year===endYear+1){
        endYear=year;
        return;
      }
      flush();
      startYear=year;
      endYear=year;
      amountRappen=value;
    });
    flush();
  };
  pushRecurringSpans('Income','Laufende Einnahmen (Prognose)','recurring_income_rappen');
  pushRecurringSpans('Expense','Laufende Ausgaben (Prognose)','recurring_expense_rappen');
  rows.forEach(function(row){
    var year=Number(row&&row.year||0);
    var capitalIn=Number(row&&row.capital_inflow_rappen||0);
    var capitalOut=Number(row&&row.capital_outflow_rappen||0);
    var pensionIn=Number(row&&row.pension_payout_rappen||0);
    if(year&&pensionIn>0){
      flows.push({
        label:'Vorsorgebezug (automatisch, netto)',
        cashflow_type:'Income',
        frequency:'einmalig',
        nature:'einmalig',
        valid_from:String(year)+'-01-01',
        valid_until:String(year)+'-01-01',
        amount_rappen:pensionIn,
        currency:cashflowProjectionCurrency()  // G7 N4: Projektion (Server amount_currency)
      });
    }
    if(year&&capitalIn>0){
      flows.push({
        label:'Kapitalzufluss',
        cashflow_type:'Income',
        frequency:'einmalig',
        nature:'einmalig',
        valid_from:String(year)+'-01-01',
        valid_until:String(year)+'-01-01',
        amount_rappen:capitalIn,
        currency:cashflowProjectionCurrency()  // G7 N4: Projektion (Server amount_currency)
      });
    }
    if(year&&capitalOut>0){
      flows.push({
        label:'Kapitalabfluss',
        cashflow_type:'Expense',
        frequency:'einmalig',
        nature:'einmalig',
        valid_from:String(year)+'-01-01',
        valid_until:String(year)+'-01-01',
        amount_rappen:capitalOut,
        currency:cashflowProjectionCurrency()  // G7 N4: Projektion (Server amount_currency)
      });
    }
  });
  return flows;
}
function renderAllocationCashflowTimeline(result){
  normalizeAllocationLayout();
  var host=document.getElementById('aa-cashflow-timeline');
  if(!host)return;
  var flows=activeClientCashflows().filter(isAllocationTimelineCashflow);
  if(!flows.length)flows=allocationTimelineFallbackFlows(result);
  if(!flows.length){
    host.innerHTML='<div class="aa-flow-timeline-empty">Keine Vermögenszu- oder -abflüsse mit Zeitbezug erfasst. Sobald laufende oder einmalige Ereignisse gepflegt sind, erscheinen sie hier als Zeitstrahl unter der Soll-Prognose.</div>';
    return;
  }
  var range=allocationTimelineRange(result);
  var ticks=(range&&Array.isArray(range.tickLabels)&&range.tickLabels.length)?range.tickLabels:range.labels;
  var scale='<div class="aa-flow-timeline-scale"><div class="aa-flow-timeline-scale-spacer">Laufzeiten</div><div class="aa-flow-timeline-years" style="grid-template-columns:repeat('+ticks.length+',minmax(0,1fr))">'+ticks.map(function(year){return '<div class="aa-flow-timeline-year">'+escapeHtml(String(year))+'</div>';}).join('')+'</div></div>';
  var sorted=flows.slice().sort(function(a,b){
    var sectionDiff=allocationTimelineSectionRank(allocationTimelineSectionLabel(a))-allocationTimelineSectionRank(allocationTimelineSectionLabel(b));
    if(sectionDiff!==0)return sectionDiff;
    var aStart=normalizeCashflowDateValue(a&&a.valid_from)||'0000-00-00';
    var bStart=normalizeCashflowDateValue(b&&b.valid_from)||'0000-00-00';
    if(aStart!==bStart)return aStart.localeCompare(bStart);
    return String(a&&a.label||'').localeCompare(String(b&&b.label||''),'de-CH');
  });
  var sections=['Laufende Einnahmen','Laufende Ausgaben','Kapitalzuflüsse','Kapitalabflüsse'];
  var sectionHtml=sections.map(function(section){
    var rows=sorted.filter(function(item){return allocationTimelineSectionLabel(item)===section;}).map(function(item){return allocationTimelineBarHtml(item,range);}).join('');
    return rows?'<div class="aa-flow-timeline-group">'+section+'</div>'+rows:'';
  }).join('');
  if(!sectionHtml){
    host.innerHTML='<div class="aa-flow-timeline-empty">Für den aktuellen Prognosehorizont liegen keine sichtbaren Vermögenszu- oder -abflüsse. Die Timeline reagiert auf gültig-ab- und gültig-bis-Daten bei laufenden Ereignissen sowie auf punktuelle Kapitalereignisse wie 3a-Bezüge.</div>';
    return;
  }
  host.innerHTML=scale+sectionHtml;
}
function nextGoalDueSummary(){
  var goals=Array.isArray(currentGoals)?currentGoals:[];
  var candidates=goals.map(function(goal){
    var direct=normalizeCashflowDateValue(goal&&goal.target_date)||normalizeCashflowDateValue(goal&&goal.start_date);
    var date=direct?new Date(direct+'T00:00:00'):null;
    var fallbackYears=parseInt(goal&&goal.horizon_years,10);
    if(!date&&isFinite(fallbackYears)&&fallbackYears>0){
      var fallback=new Date();
      fallback.setFullYear(fallback.getFullYear()+fallbackYears);
      date=fallback;
    }
    if(!date||isNaN(date.getTime()))return null;
    return {goal:goal,date:date};
  }).filter(Boolean).sort(function(a,b){return a.date.getTime()-b.date.getTime();});
  if(!candidates.length)return null;
  var chosen=candidates[0];
  return {
    label:String(chosen.goal&&chosen.goal.label||'Ziel'),
    year:String(chosen.date.getFullYear()),
    dateLabel:chosen.date.toLocaleDateString('de-CH',{month:'2-digit',year:'numeric'})
  };
}
function updateCashflowsAndGoalsKpis(summary){
  var net=summaryRecurringNetCashflowRappen(summary);
  var capitalNet=summaryCapitalNetCashflowRappen(summary);
  var income=Number(summary&&summary.recurring_income_rappen!=null?summary.recurring_income_rappen:summary&&summary.total_income_rappen||0);
  var expense=Number(summary&&summary.recurring_expense_rappen!=null?summary.recurring_expense_rappen:summary&&summary.total_expense_rappen||0);
  var savingsRate=income>0?net/income*100:null;
  var cashflowValue=document.getElementById('kpi-cashflow');
  var cashflowCard=cashflowValue&&cashflowValue.closest?cashflowValue.closest('.kpi'):null;
  if(cashflowCard){
    var label=cashflowCard.querySelector('.kl');
    var sub=cashflowCard.querySelector('.ks');
    if(label)label.textContent=recurringCashflowLabelWithPeriod(net);
    if(cashflowValue)cashflowValue.textContent=formatSignedRappen(net,ccyOf(summary&&summary.amount_currency));
    if(sub)sub.innerHTML=savingsRate==null?'<span class="a">Kapital netto '+formatSignedRappen(capitalNet,ccyOf(summary&&summary.amount_currency))+'</span>':'<span class="'+(savingsRate>=0?'g':'a')+'">Sparquote '+AresRounding.formatPercent(Math.max(-999,savingsRate),0,{typography:'screen'})+' | Kapital '+formatSignedRappen(capitalNet,ccyOf(summary&&summary.amount_currency))+'</span>';
  }
  if(cashflowCard){
    var cashflowSubClean=cashflowCard.querySelector('.ks');
    if(cashflowSubClean)cashflowSubClean.innerHTML='<span class="'+(net>=0?'g':'a')+'">Einnahmen '+formatRappen(income,ccyOf(summary&&summary.amount_currency))+' | Ausgaben '+formatRappen(expense,ccyOf(summary&&summary.amount_currency))+'</span>'+(capitalNet?'<span class="a"> | Kapital '+formatSignedRappen(capitalNet,ccyOf(summary&&summary.amount_currency))+'</span>':(savingsRate==null?'':'<span class="'+(savingsRate>=0?'g':'a')+'"> | Sparquote '+AresRounding.formatPercent(Math.max(-999,savingsRate),0,{typography:'screen'})+'</span>'));
  }
  var goalValue=document.getElementById('kpi-goal-progress');
  var goalCard=goalValue&&goalValue.closest?goalValue.closest('.kpi'):null;
  var due=nextGoalDueSummary();
  if(goalCard){
    var goalLabel=goalCard.querySelector('.kl');
    var goalSub=goalCard.querySelector('.ks');
    goalCard.setAttribute('onclick',"go('cf')");
    goalCard.setAttribute('title','Zu Cashflows & Ziele');
    if(goalLabel)goalLabel.textContent='Nächstes Ziel';
    if(goalValue)goalValue.textContent=due?due.year:'—';
    if(goalSub)goalSub.innerHTML=due?('<span class="a">'+escapeHtml(due.label)+' · '+escapeHtml(due.dateLabel)+'</span>'):'<span class="g">Noch kein Ziel erfasst</span>';
  }
}
function syncCashflowModalState(){
  var freq=cashflowFrequencyKey(getInputValue('acf-freq')||'jaehrlich')||'jaehrlich';
  var cftype=getInputValue('acf-cftype')||'Income';
  var category=getInputValue('acf-cat')||'Sonstiges';
  var isCapitalWithdrawal=isCapitalWithdrawalCashflow(cftype,category,freq);
  var timingPrecision=getInputValue('acf-timing-precision')||'day';
  var amountLabel=document.getElementById('acf-amount-label');
  var startLabel=document.getElementById('acf-start-label');
  var startWrap=document.getElementById('acf-start-wrap');
  var endWrap=document.getElementById('acf-end-wrap');
  var hint=document.getElementById('acf-date-hint');
  var capitalBlock=document.getElementById('acf-capital-block');
  var timingWrap=document.getElementById('acf-timing-wrap');
  var monthWrap=document.getElementById('acf-month-wrap');
  var validFrom=normalizeCashflowDateValue(getInputValue('acf-valid-from'));
  var validUntil=normalizeCashflowDateValue(getInputValue('acf-valid-until'));
  var validMonth=normalizeCashflowMonthValue(getInputValue('acf-valid-month'));
  if(amountLabel)amountLabel.textContent=cashflowAmountLabel(freq,cftype,category);
  if(capitalBlock)capitalBlock.style.display=isCapitalWithdrawal?'block':'none';
  if(isOneOffCashflow(freq)){
    if(timingWrap)timingWrap.style.display='grid';
    if(startLabel)startLabel.textContent='Datum *';
    if(endWrap)endWrap.style.display='none';
    if(timingPrecision==='month'){
      if(startWrap)startWrap.style.display='none';
      if(monthWrap)monthWrap.style.display='block';
      if(!validMonth&&validFrom)setInputValue('acf-valid-month',validFrom.slice(0,7));
      if(hint)hint.textContent='Einmalige Cashflows können auf Monat/Jahr geplant werden, wenn der genaue Tag nicht wichtig ist.';
    }else{
      if(startWrap)startWrap.style.display='block';
      if(monthWrap)monthWrap.style.display='none';
      if(!validFrom&&validUntil)validFrom=validUntil;
      if(validFrom)setInputValue('acf-valid-from',validFrom);
      if(hint)hint.textContent='Einmalige Cashflows benötigen ein genaues Datum, zum Beispiel 30.06.2028.';
    }
    setInputValue('acf-valid-until',validFrom||'');
  }else{
    if(timingWrap)timingWrap.style.display='none';
    if(startWrap)startWrap.style.display='block';
    if(monthWrap)monthWrap.style.display='none';
    if(startLabel)startLabel.textContent='Start ab';
    if(endWrap)endWrap.style.display='block';
    if(hint)hint.textContent='Laufende Cashflows können ab einem Startdatum laufen und optional enden, zum Beispiel Lohn bis 2032.';
  }
  if(isCapitalWithdrawal&&hint){
    hint.textContent=timingPrecision==='month'
      ? 'Kapitalzufluss wird als einmaliger Nettozufluss mit Monat/Jahr geplant. Brutto und Kapitalbezugssteuer bleiben als Dokumentation sichtbar.'
      : 'Kapitalzufluss wird als einmaliger Nettozufluss geplant. Brutto und Kapitalbezugssteuer bleiben als Dokumentation sichtbar.';
  }
  // WITHDRAWAL-TIMING-001 (Phase 0, Honesty-Fix): fuer ALLE einmaligen
  // Cashflows (Tag- und Monat-Praezision, inkl. Kapitalbezug) ergaenzend
  // klarstellen, dass das Datum reine Dokumentation ist -- die Jahresprojektion
  // verbucht den vollen Betrag im Kalenderjahr des Datums (per Jahresende,
  // siehe future_value_with_cashflow_series), unabhaengig von Tag/Monat.
  if(isOneOffCashflow(freq)&&hint){
    hint.textContent+=' Hinweis: Das Datum ist reine Dokumentation -- die Jahresprojektion verbucht den vollen Betrag im Kalenderjahr des Datums, unabhängig vom genauen Tag/Monat.';
  }
  var inflationBlock=document.getElementById('acf-inflation-block');
  if(inflationBlock)inflationBlock.style.display=(cftype==='Expense'&&!isOneOffCashflow(freq))?'block':'none';
}
function resetCashflowModal(defaultCashflowType){
  currentCashflowEditId=null;
  setInputValue('acf-label','');
  setSelectValue('acf-cftype',defaultCashflowType==='Expense'?'Expense':'Income');
  setInputValue('acf-amount','');
  setSelectValue('acf-cat','Sonstiges');
  setSelectValue('acf-freq','jaehrlich');
  setSelectValue('acf-timing-precision','day');
  setInputValue('acf-gross-amount','');
  setInputValue('acf-tax-amount','');
  setInputValue('acf-valid-month','');
  setInputValue('acf-valid-from','');
  setInputValue('acf-valid-until','');
  var _infCb=document.getElementById('acf-inflation-linked');if(_infCb)_infCb.checked=false;
  var btn=document.getElementById('btn-acf-save');
  if(btn){btn.textContent='Speichern';btn.disabled=false;}
  var err=document.getElementById('acf-error');
  if(err){err.style.display='none';err.textContent='';}
  syncCashflowModalState();
}
function openNewCashflow(cashflowType){
  resetCashflowModal(cashflowType);
  var modal=document.getElementById('m-acf');
  if(modal)modal.classList.add('open');
}
async function openCashflowRowEditor(cashflowId){
  var cashflow=(currentCashflows||[]).find(function(item){return String(item.id||'')===String(cashflowId||'');});
  var _loadErr=null;
  if(!cashflow){
    var _cid=getActiveClientId();
    if(_cid&&!isDemoClientId(_cid)){
      try{
        var _cfs=await API.get('/clients/'+_cid+'/cashflows');
        if(Array.isArray(_cfs)){currentCashflows=_cfs.slice();}
        cashflow=currentCashflows.find(function(item){return String(item.id||'')===String(cashflowId||'');});
      }catch(_e){
        _loadErr=_e;
        console.warn('openCashflowEditor refresh:',_e);
      }
    }
  }
  if(!cashflow){
    if(_loadErr){
      try{showAppError(parseApiError(_loadErr,'Cashflow konnte nicht geladen werden.'),{title:'Bearbeiten nicht möglich'});}catch(noticeErr){}
    }
    return;
  }
  currentCashflowEditId=cashflow.id;
  setInputValue('acf-label',cashflow.label||'');
  setSelectValue('acf-cftype',cashflow.cashflow_type||'Income');
  setInputValue('acf-amount',formatInputCHF(cashflow.amount_rappen));
  setSelectValue('acf-cat',cashflow.notes||'Sonstiges');
  setSelectValue('acf-freq',cashflowFrequencyKey(cashflow.frequency)||'jaehrlich');
  setSelectValue('acf-timing-precision',cashflow.timing_precision||'day');
  setInputValue('acf-gross-amount',formatInputCHF(cashflow.gross_amount_rappen));
  setInputValue('acf-tax-amount',formatInputCHF(cashflow.tax_amount_rappen));
  setInputValue('acf-valid-month',(cashflow.valid_from||'').slice(0,7));
  setInputValue('acf-valid-from',cashflow.valid_from||'');
  setInputValue('acf-valid-until',cashflow.valid_until||'');
  var _infCb2=document.getElementById('acf-inflation-linked');if(_infCb2)_infCb2.checked=!!(cashflow.is_inflation_linked||cashflow.is_inflation_linked===1);
  var btn=document.getElementById('btn-acf-save');
  if(btn){btn.textContent='Aktualisieren';btn.disabled=false;}
  var err=document.getElementById('acf-error');
  if(err){err.style.display='none';err.textContent='';}
  syncCashflowModalState();
  var modal=document.getElementById('m-acf');
  if(modal)modal.classList.add('open');
}
async function saveCashflow(){
  var label=(document.getElementById('acf-label')||{value:''}).value.trim();
  var cftype=(document.getElementById('acf-cftype')||{value:'Income'}).value;
  var amount=(document.getElementById('acf-amount')||{value:''}).value;
  var cat=(document.getElementById('acf-cat')||{value:'Sonstiges'}).value;
  var freq=normalizeFrequencyValue(getInputValue('acf-freq')||'jaehrlich');
  var freqKey=cashflowFrequencyKey(freq)||'jaehrlich';
  var isCapitalWithdrawal=isCapitalWithdrawalCashflow(cftype,cat,freqKey);
  var grossAmountInput=getInputValue('acf-gross-amount');
  var taxAmountInput=getInputValue('acf-tax-amount');
  var timingPrecision=isOneOffCashflow(freqKey)?(getInputValue('acf-timing-precision')||'day'):'';
  var validMonth=normalizeCashflowMonthValue(getInputValue('acf-valid-month'));
  var validFrom=normalizeCashflowDateValue(getInputValue('acf-valid-from'));
  var validUntil=normalizeCashflowDateValue(getInputValue('acf-valid-until'));
  var btn=document.getElementById('btn-acf-save');
  var isEdit=!!currentCashflowEditId;
  if(!label){showModalFeedback('acf-error',btn,'Bitte Bezeichnung eingeben.',true);return;}
  if(!amount||isNaN(parseFloat(amount))){showModalFeedback('acf-error',btn,'Bitte gültigen Betrag eingeben.',true);return;}
  var netAmountRappen=parseCHF(amount);
  var grossAmountRappen=isCapitalWithdrawal&&grossAmountInput!==''?parseCHF(grossAmountInput):null;
  var taxAmountRappen=isCapitalWithdrawal&&taxAmountInput!==''?parseCHF(taxAmountInput):null;
  if(isCapitalWithdrawal&&grossAmountInput!==''&&grossAmountRappen<netAmountRappen){
    showModalFeedback('acf-error',btn,'Bruttobetrag darf nicht kleiner als der Nettozufluss sein.',true);return;
  }
  if(isCapitalWithdrawal&&grossAmountRappen!=null&&taxAmountRappen!=null&&taxAmountRappen>grossAmountRappen){
    showModalFeedback('acf-error',btn,'Kapitalbezugssteuer darf nicht grösser als der Bruttobetrag sein.',true);return;
  }
  if(isOneOffCashflow(freqKey)){
    if(timingPrecision==='month'){
      if(!validMonth){showModalFeedback('acf-error',btn,'Bitte Monat und Jahr für den einmaligen Cashflow eingeben.',true);return;}
      validFrom=validMonth+'-01';
    }
    if(!validFrom&&!validUntil){showModalFeedback('acf-error',btn,'Bitte Datum für den einmaligen Cashflow eingeben.',true);return;}
    if(!validFrom)validFrom=validUntil;
    validUntil=validFrom;
  }else if(validFrom&&validUntil&&validUntil<validFrom){
    showModalFeedback('acf-error',btn,'Enddatum darf nicht vor dem Startdatum liegen.',true);return;
  }
  var cid=getActiveClientId();
  if(btn){btn._origText=isEdit?'Aktualisieren':'Speichern';btn.disabled=true;btn.textContent=isEdit?'Aktualisieren...':'Speichern...';}
  // CURRENCY-CLOBBER-001 (Audit-Finding, 2026-10-07): war fest auf 'CHF'
  // verdrahtet und ueberschrieb damit bei JEDEM Speichern (auch beim
  // Bearbeiten!) die currency eines bestehenden Cashflows -- identisches
  // Bugmuster wie bei den Vermoegenspositionen (siehe buildWealthPositionPayload),
  // seit BASE-CURRENCY-HARDCODED-001 (2026-09-27) real relevant. Es gibt
  // (noch) kein UI-Feld zur Waehrungswahl in dieser Maske -- Minimalfix:
  // neue Cashflows erhalten die Mandats-Basiswaehrung statt hart CHF,
  // bestehende behalten beim Bearbeiten ihre eigene currency.
  var existingCashflow=currentCashflowEditId
    ?currentCashflows.find(function(item){return item&&String(item.id||'')===String(currentCashflowEditId);})
    :null;
  var cashflowCurrency=(existingCashflow&&existingCashflow.currency)||newRecordCurrency();
  var payload={
    cashflow_type:cftype,
    label:label,
    amount_rappen:netAmountRappen,
    gross_amount_rappen:isCapitalWithdrawal?grossAmountRappen:null,
    tax_amount_rappen:isCapitalWithdrawal?taxAmountRappen:null,
    timing_precision:isOneOffCashflow(freqKey)?timingPrecision:null,
    currency:cashflowCurrency,
    frequency:normalizeFrequencyValue(freqKey),
    nature:isOneOffCashflow(freqKey)?'einmalig':'wiederkehrend',
    valid_from:validFrom||null,
    valid_until:validUntil||null,
    is_inflation_linked:!!(document.getElementById('acf-inflation-linked')&&document.getElementById('acf-inflation-linked').checked),
    notes:cat
  };
  if(cid&&!isDemoClientId(cid)){
    try{
      if(isEdit)await API.put('/clients/'+cid+'/cashflows/'+currentCashflowEditId,payload);
      else await API.post('/clients/'+cid+'/cashflows',payload);
      showModalFeedback('acf-error',btn,isEdit?'OK: Cashflow aktualisiert':'OK: Cashflow gespeichert',false);
      cm('m-acf');
      await refreshCashflowsUI(cid);
      updateCfRiskContextSummary();
      markStrategyDirty(isEdit?'Cashflow aktualisiert: Ist-Pfad aktualisiert. Soll-Allokation bei Bedarf separat aktualisieren.':'Cashflow gespeichert: Ist-Pfad aktualisiert. Soll-Allokation bei Bedarf separat aktualisieren.', false);
      try{showAppSuccess(isEdit?'Cashflow aktualisiert':'Cashflow gespeichert');}catch(noticeErr){}
    }catch(e){
      var cfErr='Fehler: '+(e.detail||e.message||'?');
      showModalFeedback('acf-error',btn,cfErr,true);
      try{showAppError(cfErr,{title:'Cashflow nicht gespeichert'});}catch(noticeErr){}
    }
  }else{
    var isInc=cftype==='Income';
    var rows=document.getElementById(isInc?'zufluss-rows':'abfluss-rows');
    if(rows){
      var row=document.createElement('div');row.className='cf-row';row.dataset.cfid='local-'+Date.now();
      var detailLabel=cashflowTimingLabel({frequency:payload.frequency,valid_from:validFrom,valid_until:validUntil,timing_precision:payload.timing_precision,notes:cat,gross_amount_rappen:payload.gross_amount_rappen,tax_amount_rappen:payload.tax_amount_rappen});
      row.innerHTML='<div class="cfn"><div class="cfna">'+escapeHtml(label)+'</div><div class="cfnd">'+escapeHtml(detailLabel)+' (Demo)</div></div>'+
        '<div class="cfa '+(isInc?'ci':'co')+'">'+(isInc?'+':'−')+fmtCHF(parseFloat(amount),cashflowCurrency)+'</div>'+
        '<div><button class="btn-ico" onclick="dcf(this)">&#10005;</button></div>';
      var tot=rows.querySelector('.cft');if(tot)rows.insertBefore(row,tot);else rows.appendChild(row);
      setupCashflowDragList(isInc?'zufluss-rows':'abfluss-rows',isInc?'Income':'Expense');
    }
    showModalFeedback('acf-error',btn,'OK: Demo-Modus aktualisiert',false);
    setTimeout(function(){cm('m-acf');},1200);
  }
}
// 2026-06-15 (#99): Holistische Gruppierung der Cashflows nach Lebensbereich,
// wie ein Berater denkt (Erwerb → Vorsorge → Wohnen → Kapital → Lebenshaltung).
// Reihenfolge fix; innerhalb einer Gruppe bleibt die manuelle Sortierung erhalten.
var CASHFLOW_LIFE_AREAS=[
  {key:'erwerb',label:'Erwerb',re:/(lohn|gehalt|sal(ä|ae)r|erwerb|bonus|honorar|selbst|gesch(ä|ae)ft|einkommen|nebenerwerb)/i},
  {key:'vorsorge',label:'Vorsorge',re:/(ahv|\biv\b|rente|pension|pensionskasse|\bpk\b|bvg|s(ä|ae)ule|\b3a\b|\b3b\b|leibrente|vorsorge|freiz(ü|ue)g|ergänzungsleist)/i},
  {key:'wohnen',label:'Wohnen',re:/(hypothek|miete|mietzins|wohn|nebenkosten|liegenschaft|immobil|eigenheim|unterhalt liegensch)/i},
  {key:'kapital',label:'Kapital & Vermögen',re:/(zins|dividend|kapital|wertschrift|aussch(ü|ue)ttung|kapitalertrag|verm(ö|oe)gensertrag|coupon)/i},
  {key:'leben',label:'Lebenshaltung',re:/(fixkost|lebenshalt|lebensbedarf|lebensstandard|konsum|variabl|verzehr|versicherung|krankenkasse|steuer|ausgabe|haushalt)/i}
];
function cashflowLifeArea(c){
  // Abgeleitete Posten: Herkunft (Vermögensposition) hat Vorrang vor dem Label.
  var ot=String((c&&c.origin_position_type)||'').toLowerCase();
  if(ot){
    if(ot.indexOf('hypothek')>=0||ot.indexOf('immobil')>=0)return {key:'wohnen',label:'Wohnen'};
    if(ot.indexOf('liquid')>=0)return {key:'kapital',label:'Kapital & Vermögen'};
  }
  var hay=String((c&&c.label)||'')+' '+String((c&&c.notes)||'')+' '+String((c&&c.category)||'');
  for(var i=0;i<CASHFLOW_LIFE_AREAS.length;i++){ if(CASHFLOW_LIFE_AREAS[i].re.test(hay))return {key:CASHFLOW_LIFE_AREAS[i].key,label:CASHFLOW_LIFE_AREAS[i].label}; }
  return {key:'sonstiges',label:'Sonstiges'};
}
function renderCashflowGroups(manualRows, derivedRows, isIncome, renderRow, renderDerivedRow, fmt){
  var order=CASHFLOW_LIFE_AREAS.map(function(a){return a.key;}); order.push('sonstiges');
  var buckets={};
  var bucket=function(c,isDer){
    var a=cashflowLifeArea(c);
    var b=(buckets[a.key]=buckets[a.key]||{label:a.label,manual:[],derived:[]});
    (isDer?b.derived:b.manual).push(c);
  };
  manualRows.forEach(function(c){bucket(c,false);});
  derivedRows.forEach(function(c){bucket(c,true);});
  // Wenn alles in genau einer Gruppe liegt, lohnt sich kein Header (flach rendern).
  var nonEmpty=order.filter(function(k){var b=buckets[k];return b&&(b.manual.length||b.derived.length);});
  var html='';
  nonEmpty.forEach(function(key){
    var b=buckets[key];
    var sub=b.manual.concat(b.derived).reduce(function(s,c){return s+Number(c&&c.amount_rappen||0);},0);
    if(nonEmpty.length>1){
      html+='<div class="cf-grp" style="display:flex;justify-content:space-between;align-items:baseline;font-size:12px;font-weight:700;letter-spacing:0.06em;text-transform:uppercase;color:var(--n5);padding:9px 2px 3px;margin-top:4px;border-bottom:1px solid var(--b1)"><span>'+escapeHtml(b.label)+'</span><span style="color:var(--n6);font-variant-numeric:tabular-nums">'+aresCcySum(fmt,sub,b.manual.concat(b.derived),isIncome?'+':'−')+'</span></div>';
    }
    html+=b.manual.map(function(c){return renderRow(c,isIncome);}).join('');
    html+=b.derived.map(function(c){return renderDerivedRow(c,isIncome);}).join('');
  });
  return html;
}
// 2026-06-15 (#38): Mögliche Doppelerfassung — ein MANUELLER Cashflow, der einen
// bereits AUTOMATISCH aus dem Vermögen abgeleiteten Posten dupliziert (z.B. manuell
// "Hypothekarzins", obwohl die Hypothek-Position das schon ableitet). Kein Hard-Block
// (User-Entscheid "beide zeigen"), nur ein Hinweis — beide fliessen in die Projektion.
function _cashflowDuplicateHints(manualRows, derivedRows){
  var tokensFor=function(d){
    var t=String((d&&d.origin_position_type)||'').toLowerCase();
    if(t.indexOf('hypothek')>=0) return ['hypothek','hypothekarzins'];
    if(t.indexOf('immobil')>=0)  return ['miete','mietzins','mieteinnahm','mietertrag'];
    if(t.indexOf('liquid')>=0)   return ['zinsertrag','kontozins','sparzins'];
    return [];
  };
  var hits=[];
  (derivedRows||[]).forEach(function(d){
    var toks=tokensFor(d); if(!toks.length)return;
    (manualRows||[]).forEach(function(m){
      var lbl=String((m&&m.label)||'').toLowerCase();
      if(toks.some(function(tk){return lbl.indexOf(tk)>=0;})) hits.push({manual:m.label||'', derived:d.label||''});
    });
  });
  return hits;
}
function _renderCashflowDuplicateHint(manualRows, derivedRows){
  var el=document.getElementById('cf-dupe-hint'); if(!el)return;
  var hits=_cashflowDuplicateHints(manualRows, derivedRows);
  if(!hits.length){ el.style.display='none'; el.innerHTML=''; return; }
  var items=hits.slice(0,4).map(function(h){return '«'+escapeHtml(h.manual)+'» ↔ &#9881; «'+escapeHtml(h.derived)+'»';}).join(' · ');
  el.style.display='';
  el.innerHTML='<div style="font-size:12px;color:var(--g4);line-height:1.5;background:rgba(201,168,76,0.10);border:1px solid rgba(201,168,76,0.28);border-radius:8px;padding:8px 10px;margin-bottom:10px">&#9888; Mögliche Doppelerfassung: '+items+'. Diese Posten werden bereits automatisch aus dem Vermögen abgeleitet — prüfen Sie, ob die manuelle Zeile doppelt zählt (beide fliessen in die Projektion).</div>';
}
var _cashflowsUiRefreshEpoch=0;
async function refreshCashflowsUI(cid){
  // STALE-REFRESH-RACE-FIX (2026-10-08, Nutzer-Meldung "Togle lässt sich (Details: Git-Historie)
  var __epoch=++_cashflowsUiRefreshEpoch;
  try{
    var results=await Promise.allSettled([
      API.get('/clients/'+cid+'/cashflows'),
      API.get('/clients/'+cid+'/cashflow-summary'+cashflowSummaryQuery(currentMandateId)),
      API.get('/clients/'+cid+'/cashflow-projection'+(typeof cashflowProjectionQuery==='function'?cashflowProjectionQuery():'')),
      API.get('/clients/'+cid+'/cashflows-derived')
    ]);
    if(String(cid)!==String(currentClientId||''))return;
    if(__epoch!==_cashflowsUiRefreshEpoch)return;
    var items=results[0].status==='fulfilled'?results[0].value:[];
    var summary=results[1].status==='fulfilled'?results[1].value:{};
    var projection=results[2].status==='fulfilled'?results[2].value:null;
    // 2026-06-14: vermögensgetriebene (abgeleitete) Cashflows — schreibgeschützt,
    // klar als 'aus Vermögen' markiert. Bereits in summary/projection enthalten.
    var derived=results[3].status==='fulfilled'&&Array.isArray(results[3].value)?results[3].value:[];
    if(!Array.isArray(items))items=(items&&items.items)||[];
    currentCashflows=clientScopedItems(items,cid);
    currentCashflowSummary=clientScopedSummary(summary||{},cid);
    currentCashflowProjection=projection&&Array.isArray(projection.years)?clientScopedProjection(projection,cid):null;
    // Sprint 2026-06-09: Override-Input nach Client-Switch synchronisieren
    try { syncIstHorizonOverrideInput(); } catch(e) {}
    // G7 N4: Zeile = Waehrung des Cashflows; Summen (Rohsummen) nur bei einheitlicher Waehrung.
    var fmt=function(r,c){return formatRappen(Number(r||0),arguments.length>1?c:cfListCcy);};
    // Mandanten-Trennung: NUR aus dem client-gescopten currentCashflows rendern
    // (nicht aus rohem items), damit selbst bei einem theoretischen Endpoint-Leak
    // keine fremden Cashflows in dieser Klienten-Ansicht erscheinen.
    var _scopedCf=Array.isArray(currentCashflows)?currentCashflows:[];
    var cfListCcy=positionsCurrency(_scopedCf.concat(derived||[]));
    var inc=sortCashflowsByStoredOrder(_scopedCf.filter(function(c){return c.cashflow_type==='Income';}),'Income');
    var exp=sortCashflowsByStoredOrder(_scopedCf.filter(function(c){return c.cashflow_type==='Expense';}),'Expense');
    var summaryYear=Number(summary.summary_year||new Date().getFullYear());
    // Validierung 2026-06-11: bevorzugt das occurrence-genaue Backend-Summary;
    // cashflowBreakdownForYear nur als Fallback wenn Summary fehlt.
    // Mandanten-Trennung auch im Fallback: gescopte _scopedCf statt rohem items
    // (sonst zeigten die Summenkacheln bei fehlendem Backend-Summary Totale über
    // ALLE geladenen Cashflows inkl. eines vorigen Klienten).
    var breakdown=cashflowBreakdownFromSummary(summary)||cashflowBreakdownForYear(_scopedCf,summaryYear);
    // Summary: serverseitig in amount_currency umgerechnet; Fallback: Rohsumme der Cashflows.
    if(breakdown)breakdown.currency=cashflowBreakdownFromSummary(summary)?ccyOf(summary.amount_currency):positionsCurrency(_scopedCf);
    var renderRow=function(c,isIncome){
      var included=c.is_included!==0;
      var incTitle=included?'In Berechnungen eingeschlossen — Klick zum vorübergehenden Ausschliessen':'Von Berechnungen ausgeschlossen — Klick zum Wieder-Einschliessen';
      return '<div class="cf-row'+(included?'':' is-excluded')+'" draggable="true" data-cfid="'+escapeHtml(c.id||'')+'">'+
        '<div class="cfn"><div class="cfna">'+escapeHtml(c.label||'Cashflow')+'</div><div class="cfnd">'+escapeHtml(cashflowTimingLabel(c))+'</div></div>'+
        '<div class="cfa '+(isIncome?'ci':'co')+'">'+(isIncome?'+':'−')+fmt(c.amount_rappen||0,c.currency)+'</div>'+
        '<div style="display:flex;align-items:center;gap:4px">'+
        '<label class="inc-switch" draggable="false" title="'+incTitle+'"><input type="checkbox" class="inc-switch-input"'+(included?' checked':'')+'><span class="inc-switch-track"><span class="inc-switch-thumb"></span></span></label>'+
        '<button class="btn-ico e" type="button" title="Bearbeiten" aria-label="Cashflow bearbeiten">&#9998;</button><button class="btn-ico d" type="button" title="Löschen" aria-label="Cashflow löschen">&#10005;</button></div></div>';
    };
    // 2026-06-14: abgeleitete (vermögensgetriebene) Zeile — schreibgeschützt, kein
    // data-cfid (Drag/Edit/Delete greifen nicht), Badge AUTO, Quelle im Tooltip.
    var derInc=derived.filter(function(d){return d&&d.cashflow_type==='Income';});
    var derExp=derived.filter(function(d){return d&&d.cashflow_type==='Expense';});
    var renderDerivedRow=function(c,isIncome){
      var src=c.origin_position_type?(' ('+escapeHtml(String(c.origin_position_type))+')'):'';
      // Vermögens-Topf der Quellposition. "Anderes Vermögen" taucht NICHT in der
      // Beratungs-/Allokationsansicht auf — daher hier explizit kennzeichnen, sonst
      // wirkt eine Einnahme (z.B. Mietertrag) ohne sichtbare Vermögensquelle.
      var asg=String((c&&c.origin_assignment)||'').trim();
      var isOutsideAdvisory = asg && asg.toLowerCase().indexOf('beratung')===-1;
      var potLabel = asg || 'Vermögen';
      var potTag = asg ? (' <span style="font-size:10px;border-radius:3px;padding:1px 4px;margin-left:4px;letter-spacing:0.04em;vertical-align:middle;'+(isOutsideAdvisory?'background:rgba(176,120,40,0.22);color:#b07828':'background:rgba(120,120,120,0.16);color:var(--g4)')+'" title="Vermögens-Topf der Quelle">'+escapeHtml(potLabel)+'</span>') : '';
      // #53: klickbar wenn Herkunftsposition bekannt -> Sprung zur Vermögensposition.
      var pid=c.origin_position_id?String(c.origin_position_id):'';
      var attrs=pid?('style="opacity:0.9;cursor:pointer" onclick="jumpToWealthPosition(\''+jsAttrArg(pid)+'\')"'):'style="opacity:0.9"';
      var tipTail=pid?' — klicken öffnet die Vermögensposition':' — Betrag im Vermögen bearbeiten, nicht hier.';
      var tipAsg=asg?(' · Topf: '+asg+(isOutsideAdvisory?' (nicht im Beratungsvermögen/keine Allokation)':'')):'';
      return '<div class="cf-row cf-derived" '+attrs+' title="Automatisch aus dem Vermögen abgeleitet'+src+tipAsg+tipTail+'">'+
        '<div class="cfn"><div class="cfna">'+escapeHtml(c.label||'')+' <span style="font-size:10px;background:rgba(201,168,76,0.18);color:var(--g4);border-radius:3px;padding:1px 4px;margin-left:4px;letter-spacing:0.04em;vertical-align:middle">⚙ AUTO</span>'+potTag+'</div><div class="cfnd">'+escapeHtml(cashflowTimingLabel(c))+' · aus '+escapeHtml(potLabel)+'</div></div>'+
        '<div class="cfa '+(isIncome?'ci':'co')+'">'+(isIncome?'+':'−')+fmt(c.amount_rappen||0,c.currency)+'</div>'+
        '<div style="width:46px"></div></div>';
    };
    var derSum=function(arr){return arr.reduce(function(s,d){return s+Number(d&&d.amount_rappen||0);},0);};
    var derNote=function(arr,isIncome){
      if(!arr.length)return '';
      return '<div style="font-size:12px;color:var(--g4);padding:4px 2px 2px;border-top:1px dashed var(--b1);margin-top:4px">davon &#9881; automatisch aus Vermögen: '+aresCcySum(fmt,derSum(arr),arr,isIncome?'+':'−')+' p.a.</div>';
    };
    var zf=document.getElementById('zufluss-rows');
    if(zf){
      var incHtml=renderCashflowGroups(inc,derInc,true,renderRow,renderDerivedRow,fmt);
      zf.innerHTML=(incHtml+derNote(derInc,true))||journeyEmptyHint('Noch keine Einnahmen. Erfassen Sie Lohn, AHV/Rente oder Mieteinnahmen — Basis für Cashflow-Planung und Vermögensverzehr.');
    }
    wireCashflowIncludeSwitches(zf,cid);
    Array.prototype.forEach.call((zf||document.createElement('div')).querySelectorAll('.cf-row[data-cfid] .btn-ico'),function(btn){
      var row=btn.closest('.cf-row[data-cfid]');
      if(!row)return;
      var cashflowId=row.getAttribute('data-cfid')||'';
      btn.removeAttribute('onclick');
      if(btn.classList.contains('e')){
        btn.onclick=function(ev){
          if(ev)ev.preventDefault();
          openCashflowRowEditor(cashflowId);
        };
      }else{
        btn.onclick=function(ev){
          if(ev)ev.preventDefault();
          dcf(btn);
        };
      }
    });
    setupCashflowDragList('zufluss-rows','Income');
    var af=document.getElementById('abfluss-rows');
    if(af){
      var expHtml=renderCashflowGroups(exp,derExp,false,renderRow,renderDerivedRow,fmt);
      af.innerHTML=(expHtml+derNote(derExp,false))||journeyEmptyHint('Noch keine Ausgaben. Erfassen Sie Lebenshaltung, Wohnen, Versicherungen und Steuern — damit der Vermögensverzehr realistisch wird.');
    }
    wireCashflowIncludeSwitches(af,cid);
    Array.prototype.forEach.call((af||document.createElement('div')).querySelectorAll('.cf-row[data-cfid] .btn-ico'),function(btn){
      var row=btn.closest('.cf-row[data-cfid]');
      if(!row)return;
      var cashflowId=row.getAttribute('data-cfid')||'';
      btn.removeAttribute('onclick');
      if(btn.classList.contains('e')){
        btn.onclick=function(ev){
          if(ev)ev.preventDefault();
          openCashflowRowEditor(cashflowId);
        };
      }else{
        btn.onclick=function(ev){
          if(ev)ev.preventDefault();
          dcf(btn);
        };
      }
    });
    setupCashflowDragList('abfluss-rows','Expense');
    // #38: Hinweis auf mögliche Doppelerfassung (manuell vs. abgeleitet).
    try{ _renderCashflowDuplicateHint(inc.concat(exp), derInc.concat(derExp)); }catch(_dup){}
    updateCashflowsAndGoalsKpis(summary);
    normalizeConversationLabels();
    normalizeCashflowTotalsLabels(summaryYear,breakdown);
    refreshBaselineChartFromClientDataForced();
    syncAllocationPendingViews();
    renderAllocationCashflowTimeline(strategyState&&strategyState.allocation?strategyState.allocation:null);
    renderCashflowProjection(activeClientCashflowProjection());
    // CASHFLOW-TAB-PENSION-PAYOUTS-001: Ledger fail-closed (409 PENSION_*) sichtbar machen,
    // statt die Projektion still ohne Vorsorgebezuege zu zeigen.
    var _ppErr=results[2].status==='rejected'?results[2].reason:null;
    var _ppHost=document.getElementById('pension-payout-rows');
    if(_ppHost&&_ppErr&&Number(_ppErr.status)===409&&/PENSION_/.test(String(_ppErr.detail||''))){
      _ppHost.innerHTML='<div style="font-size:12px;color:var(--neg);line-height:1.5;padding:6px 2px">&#9888; Vorsorgebezüge können nicht projiziert werden: '+escapeHtml(String(_ppErr.detail||''))+'</div>';
      _ppHost.style.display='';
    }
    if(strategyState&&strategyState.allocation&&!strategyState.dirty){
      applyAllocationEngineResult(strategyState.allocation);
      if(strategyState.recommendation)applyRecommendationEngineResult(strategyState.recommendation);
      var activePage=activePageKey();
      if(activePage==='rv'||activePage==='sr')renderReviewStrategyComparison(currentReviewState||{});
    }
  }catch(e){
    if(String(cid)!==String(currentClientId||''))return;
    if(__epoch!==_cashflowsUiRefreshEpoch)return;
    console.warn('refreshCashflowsUI:',e);
    currentCashflows=[];
    currentCashflowSummary=null;
    currentCashflowProjection=null;
    var zf2=document.getElementById('zufluss-rows');if(zf2)zf2.innerHTML='';
    var af2=document.getElementById('abfluss-rows');if(af2)af2.innerHTML='';
    syncAllocationPendingViews();
    renderCashflowProjection(null);
  }
}
function refreshBaselineChartFromClientData(){
  if(strategyState&&strategyState.allocation&&simulationPayload(strategyState.allocation))return;
  if(!charts||(!charts.ist&&!charts.aaCurrent))return;
  if(typeof ensureIstProjectionBasis==='function')ensureIstProjectionBasis(); // H9 Nachtrag 2
  var totalProjection=buildCurrentWealthProjection('total',null,null);
  if(totalProjection.unavailable){renderIstProjectionUnavailable();return;}
  var advisoryProjection=buildCurrentWealthProjection('advisory',null,totalProjection.labels);
  var hasTimelineFlows=(Array.isArray(totalProjection.netCashflowSeriesRappen)?totalProjection.netCashflowSeriesRappen:[]).some(function(value){return Number(value||0)!==0;});
  if(!totalProjection.startRappen&&!advisoryProjection.startRappen&&!Number(totalProjection.annualNetCashflowRappen||0)&&!hasTimelineFlows)return;
  var labels=totalProjection.labels;
  if(charts.ist&&charts.ist.data&&charts.ist.data.datasets&&charts.ist.data.datasets[0]){
    charts.ist.data.labels=labels;
    // Ohne Strategie KEINE SOLL-Linie -> evtl. von vorigem Klienten gesetzte
    // datasets[1] (verbesserte Situation) entfernen, sonst Stale-Bleed.
    charts.ist.data.datasets=charts.ist.data.datasets.slice(0,1);
    charts.ist.data.datasets[0].label='Aktueller Gesamtvermögenspfad';
    charts.ist.data.datasets[0].data=totalProjection.seriesK;
    charts.ist.data.datasets[0].aresCurrency=totalProjection.currency;  // G7 N4
    charts.ist.data.datasets[0].tension=0;
    charts.ist.data.datasets[0].stepped=false;
    applyDepletionMarkerToDataset(charts.ist.data.datasets[0],totalProjection);
    syncIstProjectionAxisScale();
    refreshIstGoalMarkers();
    charts.ist.update();
  }
  if(charts.aaCurrent&&charts.aaCurrent.data&&charts.aaCurrent.data.datasets&&charts.aaCurrent.data.datasets[0]){
    charts.aaCurrent.data.labels=labels;
    charts.aaCurrent.data.datasets[0].label='Aktueller Beratungsvermögenspfad';
    charts.aaCurrent.data.datasets[0].data=advisoryProjection.seriesK;
    charts.aaCurrent.data.datasets[0].aresCurrency=advisoryProjection.currency;
    charts.aaCurrent.data.datasets[0].tension=0;
    charts.aaCurrent.update();
  }
  normalizeProjectionChartsPresentation();
  renderCurrentWealthOnlyProjectionSummary(totalProjection);
}
function refreshBaselineChartFromClientDataForced(){
  if(!charts||(!charts.ist&&!charts.aaCurrent))return;
  if(typeof ensureIstProjectionBasis==='function')ensureIstProjectionBasis(); // H9 Nachtrag 2
  var totalProjection=buildCurrentWealthProjection('total',null,null);
  if(totalProjection.unavailable){renderIstProjectionUnavailable();return;}
  var advisoryProjection=buildCurrentWealthProjection('advisory',null,totalProjection.labels);
  var hasTimelineFlows=(Array.isArray(totalProjection.netCashflowSeriesRappen)?totalProjection.netCashflowSeriesRappen:[]).some(function(value){return Number(value||0)!==0;});
  if(!totalProjection.startRappen&&!advisoryProjection.startRappen&&!Number(totalProjection.annualNetCashflowRappen||0)&&!hasTimelineFlows){
    // 2026-08-06 (Cashflow-/Ziele-Audit): Mandant ohne Vermoegen/Cashflows ->
    // Grafik leeren, nie einen Pfad zeigen. (Der fruehere Demo-Platzhalter in
    // initCharts ist seit H9 entfernt; der Clear-Zweig bleibt fuer Wechsel.)
    if(charts.ist&&charts.ist.data){
      charts.ist.data.labels=[];
      charts.ist.data.datasets=[];
      charts.ist.update();
    }
    if(charts.aaCurrent&&charts.aaCurrent.data){
      charts.aaCurrent.data.labels=[];
      charts.aaCurrent.data.datasets=[];
      charts.aaCurrent.update();
    }
    renderCurrentWealthOnlyProjectionSummary({labels:[],projectedRappen:0,expectedReturnBps:0});
    return;
  }
  var labels=totalProjection.labels;
  if(charts.ist&&charts.ist.data){
    charts.ist.data.labels=labels;
    charts.ist.data.datasets=[{
      label:'Aktueller Gesamtvermögenspfad',
      data:totalProjection.seriesK,
      borderColor:'rgba(146,64,14,0.75)',
      backgroundColor:'rgba(146,64,14,0.08)',
      borderWidth:2,
      pointRadius:0,
      fill:false,
      tension:0,
      stepped:false
    }];
    applyDepletionMarkerToDataset(charts.ist.data.datasets[0],totalProjection);
    if(charts.ist.options&&charts.ist.options.plugins&&charts.ist.options.plugins.legend){
      charts.ist.options.plugins.legend.display=false;
    }
    syncIstProjectionAxisScale();
    refreshIstGoalMarkers();
    charts.ist.update();
  }
  if(charts.aaCurrent&&charts.aaCurrent.data){
    charts.aaCurrent.data.labels=labels;
    charts.aaCurrent.data.datasets=[{
      label:'Aktueller Beratungsvermögenspfad',
      data:advisoryProjection.seriesK,
      borderColor:'rgba(146,64,14,0.75)',
      backgroundColor:'rgba(146,64,14,0.08)',
      borderWidth:2,
      pointRadius:0,
      fill:false,
      tension:0
    }];
    if(charts.aaCurrent.options&&charts.aaCurrent.options.plugins&&charts.aaCurrent.options.plugins.legend){
      charts.aaCurrent.options.plugins.legend.display=false;
    }
    charts.aaCurrent.update();
  }
  normalizeProjectionChartsPresentation();
  renderCurrentWealthOnlyProjectionSummary(totalProjection);
}
// CASHFLOW-TAB-PENSION-PAYOUTS-001 (2026-10-21): automatische Vorsorgebezuege
// (Saeule 3a, Freizuegigkeit, Policen) werden in der Engine beim Bezug genau
// einmal freies Vermoegen (PensionTransferLedgerV1). Diese Zeilen kommen 1:1
// aus /cashflow-projection (pension_payout_rappen + pension_transfers) --
// keine eigene Rechnung im Frontend. Verknuepfte Bezuege stehen bereits als
// erfasster Vermoegenszufluss oben und erscheinen hier nicht doppelt.
function renderPensionPayoutRows(data){
  var host=document.getElementById('pension-payout-rows');
  if(!host)return;
  data=clientScopedProjection(data,currentClientId);
  var years=data&&Array.isArray(data.years)?data.years:[];
  var transfers=data&&Array.isArray(data.pension_transfers)?data.pension_transfers:[];
  var rows=years.filter(function(row){return row&&Number(row.pension_payout_rappen||0)>0;});
  if(!rows.length){host.style.display='none';host.innerHTML='';return;}
  // G7 N4: Projektionszeilen in amount_currency der Projektion, Ledger-Zeilen in t.currency.
  var fmtR=function(r,c){return formatRappen(Number(r||0),arguments.length>1?c:ccyOf(data&&data.amount_currency));};
  host.innerHTML=rows.map(function(row){
    var yr=Number(row.year||0);
    var sources=transfers.filter(function(t){return t&&t.origin==='auto'&&Number(t.year)===yr;});
    var names=sources.map(function(t){return String(t.source_label||t.pension_type||'Vorsorge');}).join(', ');
    var tip=sources.map(function(t){
      return String(t.source_label||'Vorsorge')+': brutto '+fmtR(t.gross_withdrawal_rappen,t.currency)
        +' − Kapitalbezugssteuer '+fmtR(t.lumpsum_tax_rappen,t.currency)+' = netto '+fmtR(t.net_advisory_inflow_rappen,t.currency);
    }).join(' · ');
    return '<div class="cf-row cf-derived cf-pension-payout" style="opacity:0.9" title="'+escapeHtml((tip?tip+' — ':'')+'Automatisch aus der Vorsorge-Position abgeleitet, Betrag in der Vorsorge-Position bearbeiten.')+'">'+
      '<div class="cfn"><div class="cfna">Vorsorgebezug (automatisch, netto) <span style="font-size:12px;background:rgba(201,168,76,0.18);color:var(--g4);border-radius:3px;padding:1px 4px;margin-left:4px;letter-spacing:0.04em;vertical-align:middle">⚙ AUTO</span></div>'+
      '<div class="cfnd">'+escapeHtml(String(yr)+(names?' · '+names:''))+'</div></div>'+
      '<div class="cfa ci">+'+fmtR(row.pension_payout_rappen)+'</div>'+
      '<div style="width:46px"></div></div>';
  }).join('');
  host.style.display='';
}
function renderCashflowProjection(data) {
  try { renderPensionPayoutRows(data); } catch(e) { /* defensive */ }
  var el = document.getElementById('cf-projection');
  if (!el) return;
  data = clientScopedProjection(data, currentClientId);
  if (!data || !Array.isArray(data.years) || !data.years.length) {
    el.style.display = 'none';
    return;
  }
  var currentRow = data.years[0];
  var currentParts = cashflowProjectionComponents(currentRow);
  var currentIncome = Math.max(0, Number(currentParts.recurringIncomeRappen || 0));
  var currentExpense = Math.max(0, Number(currentParts.recurringExpenseRappen || 0));
  var currentNet = currentIncome - currentExpense;
  var fmtHud = function(rappen) { return formatRappen(Math.abs(Number(rappen || 0)), data.amount_currency); };  // G7 N4

  var statusLabel = currentNet > 0 ? 'Sparquote' : (currentNet < 0 ? 'Verm\u00f6gensverzehr' : 'Ausgeglichen');
  var statusTone = currentNet > 0 ? 'var(--pos)' : (currentNet < 0 ? 'var(--neg)' : 'var(--n6)');
  var savingsRate = currentIncome > 0 && currentNet > 0 ? currentNet / currentIncome * 100 : null;
  var statusValue = currentNet > 0 && savingsRate !== null ? AresRounding.formatPercent(savingsRate,0,{typography:'screen'}) : fmtHud(currentNet);
  var statusHint = currentNet > 0
    ? fmtHud(currentNet) + ' p.a. bleibt verfügbar.'
    : (currentNet < 0 ? fmtHud(currentNet) + ' p.a. aus Vermögen decken.' : 'Einnahmen und Ausgaben sind ausgeglichen.');
  var hudTile = function(label, value, tone, hint) {
    return '<div class="cf-hud-tile">'
      + '<div class="cf-hud-label">' + escapeHtml(label) + '</div>'
      + '<div class="cf-hud-value" style="color:' + tone + '">' + escapeHtml(value) + '</div>'
      + '<div class="cf-hud-hint">' + escapeHtml(hint || 'laufend p.a.') + '</div>'
      + '</div>';
  };
  el.innerHTML = '<div class="cf-hud">'
    + '<div class="cf-hud-head">'
    + '<div><div class="cf-hud-kicker">Cashflow-HUD</div>'
    + '<div class="cf-hud-copy">Aktuelle laufende Situation ' + escapeHtml(String(currentRow.year || '')) + '</div></div>'
    + '<div class="cf-hud-status" style="color:' + statusTone + '">' + escapeHtml(statusLabel) + '</div>'
    + '</div>'
    + '<div class="cf-hud-grid">'
    + hudTile('Einnahmen', fmtHud(currentIncome), 'var(--pos)', 'laufend p.a.')
    + hudTile('Ausgaben', fmtHud(currentExpense), 'var(--neg)', 'laufend p.a.')
    + hudTile(statusLabel, statusValue, statusTone, statusHint)
    + '</div>'
    + '</div>';
  el.style.display = '';
  normalizeCashflowProjectionLabels();
}
function buildWealthPositionPayload(cat,typ,note){
  var tMap={'Depot':'Depot','Liquiditaet':'Liquidität','Immobilien':'Immobilien','Vorsorge':'Vorsorge','Alternative':'Alternative','Hypothek':'Hypothek'};
  var posType=tMap[cat]||'Custom';
  var assignment=posType==='Hypothek'
    ?'Verbindlichkeit'
    :(posType==='Immobilien'?'Anderes Vermögen':typ);
  var akt=parseFloat(getInputValue('sc-akt'))||0;
  var obl=parseFloat(getInputValue('sc-obl'))||0;
  var imm=parseFloat(getInputValue('sc-imm'))||0;
  var liq=parseFloat(getInputValue('sc-liq'))||0;
  var alt=parseFloat(getInputValue('sc-alt'))||0;
  // VORSORGE-PROJECTION-001: Aufteilung nur fuer Depot und (optional) Vorsorge.
  if(posType!=='Depot'&&posType!=='Vorsorge'){akt=0;obl=0;imm=0;liq=0;alt=0;}
  var tot=akt+obl+imm+liq+alt;
  if(posType==='Depot'&&tot>0&&!aresSplitIs100([akt,obl,imm,liq,alt])){
    throw new Error('Allokation muss 100% ergeben (aktuell: '+AresRounding.formatPercent(tot,0,{typography:'screen'})+'). Bitte die Anlageklassen-Aufschlüsselung auf 100% aufteilen.'); // E2E3-08: keine automatische Annahme (KN3-B lehnt 0 % mit Meldung ab)
  }
  if(posType==='Vorsorge'&&tot>0&&!aresSplitIs100([akt,obl,imm,liq,alt])){
    throw new Error('Vorsorge-Aufteilung muss 100% ergeben (aktuell: '+AresRounding.formatPercent(tot,0,{typography:'screen'})+') oder ganz leer bleiben (dann zählt die Vorsorge nicht ins Anlage-Exposure).');
  }
  // CURRENCY-CLOBBER-001/K2: Maskenfeld, sonst Position, sonst Mandat.
  var existingWealthPos=currentWealthEditId
    ?currentWealthPositions.find(function(item){return item&&String(item.id||'')===String(currentWealthEditId);})
    :null;
  var payloadCurrency=getInputValue('maw-currency')||(existingWealthPos&&existingWealthPos.currency)||newRecordCurrency();
  var payload={
    label:'',
    position_type:posType,
    assignment:assignment,
    current_value_rappen:0,
    currency:payloadCurrency,
    notes:null,
    alloc_equities_bps:Math.round(akt*100),
    alloc_bonds_bps:Math.round(obl*100),
    alloc_real_estate_bps:Math.round(imm*100),
    alloc_liquidity_bps:Math.round(liq*100),
    alloc_alternatives_bps:Math.round(alt*100),
    is_available_for_goal_funding:false
  };
  var noteParts=[note];
  if(posType==='Depot'){
    payload.label=getInputValue('maw-depot-label').trim();
    payload.current_value_rappen=parseCHF(getInputValue('maw-depot-value'));
    payload.depot_bank=getInputValue('maw-depot-bank').trim()||null;
    payload.depot_account_number=getInputValue('maw-depot-account').trim()||null;
  } else if(posType==='Liquidität'){
    payload.label=getInputValue('maw-liq-label').trim();
    payload.current_value_rappen=parseCHF(getInputValue('maw-liq-value'));
    payload.liquidity_instrument=getInputValue('maw-liq-instrument')||null;
    payload.liquidity_interest_rate_bps=parsePercentToBps(getInputValue('maw-liq-rate'));
    payload.liquidity_available_from=getInputValue('maw-liq-available')||null;
    var liqBank=getInputValue('maw-liq-bank').trim();
    if(liqBank)noteParts.push('Institut: '+liqBank);
  } else if(posType==='Immobilien'){
    payload.label=getInputValue('maw-immo-label').trim();
    payload.current_value_rappen=parseCHF(getInputValue('maw-immo-value'));
    payload.valuation_date=getInputValue('maw-immo-valuation-date')||null;
    payload.property_address=getInputValue('maw-immo-address').trim()||null;
    payload.property_usage=getInputValue('maw-immo-usage')||null;
    payload.property_rental_income_rappen=parseCHF(getInputValue('maw-immo-rent'));
    payload.property_rental_inflation_linked=getCheckboxValue('maw-immo-rent-inflation')?1:0;
  } else if(posType==='Vorsorge'){
    payload.label=getInputValue('maw-pension-label').trim();
    payload.current_value_rappen=parseCHF(getInputValue('maw-pension-value'));
    payload.pension_type=getInputValue('maw-pension-type')||null;
    payload.pension_institution=getInputValue('maw-pension-institution').trim()||null;
    payload.pension_technical_rate_bps=parsePercentToBps(getInputValue('maw-pension-rate'));
    var retirementAge=parseInt(getInputValue('maw-pension-age'),10);
    payload.pension_retirement_age=isFinite(retirementAge)?retirementAge:null;
    payload.pension_payout_form=getInputValue('maw-pension-payout')||null;
    payload.pension_wef_possible=getInputValue('maw-pension-wef')==='Ja';
    // VORSORGE-PROJECTION-001: 'Verfügbar ab' ist das Bezugsdatum (vorher nur Notiz).
    payload.liquidity_available_from=getInputValue('maw-pension-available')||null;
    payload.pension_vehicle=getInputValue('maw-pension-vehicle')||null;
    payload.pension_interest_rate_bps=parsePercentToBps(getInputValue('maw-pension-interest'));
    var maturityValueRaw=getInputValue('maw-pension-maturity-value');
    payload.pension_maturity_value_rappen=payload.pension_vehicle==='Police'&&maturityValueRaw!==''?parseCHF(maturityValueRaw):null;
    payload.pension_maturity_date=payload.pension_vehicle==='Police'?(getInputValue('maw-pension-maturity-date')||null):null;
    var taxChfRaw=getInputValue('maw-pension-tax-chf');
    payload.pension_lumpsum_tax_rappen=taxChfRaw!==''?parseCHF(taxChfRaw):null;
    payload.pension_lumpsum_tax_bps=parsePercentToBps(getInputValue('maw-pension-tax-pct'));
    if(getInputValue('maw-pension-wef')==='Bereits bezogen')noteParts.push('WEF bereits bezogen');
  } else if(posType==='Alternative'){
    payload.label=getInputValue('maw-alt-label').trim();
    payload.current_value_rappen=parseCHF(getInputValue('maw-alt-value'));
    payload.valuation_date=getInputValue('maw-alt-valuation-date')||null;
    payload.asset_subtype=getInputValue('maw-alt-subtype')||null;
    payload.asset_expected_return_bps=parsePercentToBps(getInputValue('maw-alt-return'));
    payload.asset_liquidity=getInputValue('maw-alt-liquidity')||null;
    payload.asset_valuation_method=getInputValue('maw-alt-valuation-method')||null;
    payload.asset_location=getInputValue('maw-alt-location').trim()||null;
  } else if(posType==='Hypothek'){
    payload.label=getInputValue('maw-mortgage-label').trim();
    payload.current_value_rappen=parseCHF(getInputValue('maw-mortgage-value'));
    payload.mortgage_bank=getInputValue('maw-mortgage-bank').trim()||null;
    payload.mortgage_type=getInputValue('maw-mortgage-type')||null;
    payload.mortgage_interest_rate_bps=parsePercentToBps(getInputValue('maw-mortgage-rate'));
    payload.mortgage_maturity_date=getInputValue('maw-mortgage-maturity')||null;
    payload.mortgage_amortization_rappen=parseCHF(getInputValue('maw-mortgage-amortization'));
    payload.mortgage_amortization_type=getInputValue('maw-mortgage-amortization-type')||null;
    payload.mortgage_linked_property_id=getInputValue('maw-mortgage-linked-property').trim()||null;
  }
  payload.notes=joinNotes(noteParts);
  if(!payload.label)throw new Error('Bitte Bezeichnung eingeben.');
  if(payload.current_value_rappen<=0)throw new Error('Bitte gültigen Betrag / Wert eingeben.');
  return payload;
}
async function saveWealthPosition(){
  var cat=(document.getElementById('maw-cat')||{value:'Depot'}).value;
  var typ=(document.getElementById('maw-typ')||{value:'Beratungsvermögen'}).value;
  var note=(document.getElementById('maw-note')||{value:''}).value;
  var btn=document.getElementById('btn-maw-save');
  var isEdit=!!currentWealthEditId;
  var cid=getActiveClientId();
  var payload;
  try{
    payload=buildWealthPositionPayload(cat,typ,note);
  }catch(err){
    showModalFeedback('maw-error',btn,err.message||String(err),true);
    return;
  }
  if(btn){btn._origText=isEdit?'Aktualisieren':'Speichern';btn.disabled=true;btn.textContent=isEdit?'Aktualisieren...':'Speichern...';}
  if(cid&&!isDemoClientId(cid)){
    try{
      if(isEdit)await API.put('/clients/'+cid+'/wealth-positions/'+currentWealthEditId,payload);
      else await API.post('/clients/'+cid+'/wealth-positions',payload);
      await refreshWealthUI(cid);
      showModalFeedback('maw-error',btn,isEdit?'OK: Position aktualisiert':'OK: Position gespeichert',false);
      markStrategyDirty(isEdit?'Vermögensposition aktualisiert: Strategie neu berechnen.':'Vermögensposition gespeichert: Strategie neu berechnen.', true);
      try{showAppSuccess(isEdit?'Vermögensposition aktualisiert':'Vermögensposition gespeichert');}catch(noticeErr){}
      setTimeout(function(){cm('m-aw');},600);
    }catch(e){
      var wpErr=pensionTransferGuardMessage(e);
      showModalFeedback('maw-error',btn,wpErr,true);
      try{showAppError(wpErr,{title:'Vermögensposition nicht gespeichert'});}catch(noticeErr){}
    }
  } else {
    if(isEdit){
      currentWealthPositions=currentWealthPositions.map(function(pos){
        if(String(pos.id||'')!==String(currentWealthEditId||''))return pos;
        return Object.assign({},pos,payload,{id:pos.id,position_type:pos.position_type,assignment:payload.assignment});
      });
    } else {
      currentWealthPositions=currentWealthPositions.concat([Object.assign({},payload,{id:'local-'+Date.now(),is_active:1})]);
    }
    renderWealthPositions(currentWealthPositions);
    showModalFeedback('maw-error',btn,isEdit?'OK: Demo-Modus Position aktualisiert':'OK: Demo-Modus aktualisiert',false);
    setTimeout(function(){cm('m-aw');},1200);
  }
}
async function refreshWealthUI(cid){
  try{
    var results=await Promise.allSettled([
      API.get(typeof wealthSummaryUrl==='function'?wealthSummaryUrl(cid):'/clients/'+cid+'/wealth-summary'),
      API.get('/clients/'+cid+'/wealth-positions'),
    ]);
    if(String(cid)!==String(currentClientId||''))return; // N-917R3-01: Kunde gewechselt
    var summaryRes=results[0];
    var positionsRes=results[1];
    if(summaryRes.status==='fulfilled'&&summaryRes.value){
      var d=summaryRes.value;
      currentWealthSummary=clientScopedSummary((d||{}),cid);
      var fmt=function(v){return d.amount_block_reason_code?'Umrechnung offen':(d.amount_currency||!v?fmtCHF(v,d.amount_currency):'Umrechnung offen');};  // G7 N4: Rohsummen der Positionen -> amount_currency des Servers
      var k=document.getElementById('kpi-reinvermoegen');
      if(k){k.textContent=fmt(d.net_worth_chf||0);k.title=typeof wealthBlockText==='function'?wealthBlockText(d):'';}
      var k2=document.getElementById('kpi-beratungsvermoegen');
      if(k2)k2.textContent=fmt(d.advisory_wealth_chf||0);
      var k2Card=k2&&k2.closest?k2.closest('.kpi'):null;
      var k2Sub=k2Card?k2Card.querySelector('.ks'):null;
      if(k2Sub){
        var share=wealthSharePercent(d.advisory_wealth_chf||0,d.gross_wealth_chf||0);
        k2Sub.textContent=AresRounding.formatPercent(share,0,{typography:'screen'})+' des Bruttovermögens';
        if(!d.amount_currency&&(d.gross_wealth_chf||d.amount_block_reason_code))k2Sub.textContent=(typeof wealthBlockText==='function'&&wealthBlockText(d))||'Anteil nach Umrechnung';
      }
    }else if(summaryRes.reason&&summaryRes.reason.status===409){var kr=document.getElementById('kpi-reinvermoegen');if(kr)kr.textContent='Umrechnung offen';}
    if(positionsRes.status==='fulfilled'){
      renderWealthPositions(positionsRes.value);
    }
    // Fix (2026-06-12): Vermoegens-Edit auch im IST-Chart nachziehen, nie die SOLL-Strategie (Details: Git-Historie).
    try{
      if(strategyState&&strategyState.allocation&&typeof updateProjectionChartsFromSimulation==='function'){
        updateProjectionChartsFromSimulation(strategyState.allocation);
      }else if(typeof refreshBaselineChartFromClientDataForced==='function'){
        refreshBaselineChartFromClientDataForced();
      }
    }catch(chartErr){console.warn('IST-Chart-Refresh nach Wealth-Edit:',chartErr);}
    syncAllocationPendingViews();
  }catch(e){
    console.warn('refreshWealthUI:',e);
    try{showAppWarn('Vermögensübersicht konnte nicht aktualisiert werden – angezeigte Werte und Positionen sind möglicherweise veraltet. Bitte Seite neu laden.',{title:'Aktualisierung fehlgeschlagen'});}catch(noticeErr){}
  }
}

function getDecisionChoiceMeta(choice, bucket) {
  var assetClass = bucket ? escapeHtml(bucket.asset_class || 'Anlageklasse') : 'Anlageklasse';
  var rebalAmtChf = bucket && bucket.rebalance_amount_rappen
    ? Math.round(bucket.rebalance_amount_rappen / 100) : null;
  var partialSaleChf = rebalAmtChf ? Math.round(rebalAmtChf * 0.8 / 1000) * 1000 : null;
  var rebalRoundedChf = rebalAmtChf ? Math.round(rebalAmtChf / 5000) * 5000 : null;
  var fmtChf = function(v) {
    if (v == null) return null;
    var c = appCurrency();  // G7 N4: Allokations-Bucket -> Artefakt-Waehrung; unbekannt -> "—"
    if (!c) return '—';
    if (v >= 1000000) return c+' ' + formatCompactCHFAmount(v);
    if (v >= 1000)    return c+' ' + fmtNumber(v/1000,0) + 'k';
    return c+' ' + fmtNumber(v,0);
  };
  var map = {
    option_a: {
      title: 'Option A – Zuflüsse umlenken',
      detail: rebalRoundedChf
        ? fmtChf(rebalRoundedChf) + ' in defensivere Klassen umlenken. Organische Normalisierung 12–18 Monate.'
        : 'Nächste Zuflüsse in defensivere Klassen umlenken. Organische Normalisierung 12–18 Monate.',
      decision: 'Strategie angepasst'
    },
    option_b: {
      title: 'Option B – Teilverkauf ' + assetClass,
      detail: partialSaleChf
        ? 'Teilverkauf ' + assetClass + ' ' + fmtChf(partialSaleChf) + '. Sofortige Normalisierung, Steuerfolgen separat prüfen.'
        : 'Teilverkauf ' + assetClass + '. Sofortige Normalisierung, Steuerfolgen separat prüfen.',
      decision: 'Transaktion empfohlen'
    },
    option_c: {
      title: 'Option C – Drift tolerieren',
      detail: 'Drift für ein weiteres Quartal dokumentiert tolerieren. Kundenkommunikation und schriftliche Bestätigung notwendig.',
      decision: 'Override bestätigt'
    }
  };
  return map[choice] || map.option_a;
}
function inferAdvisoryEntryType(title,decision){
  var text=(String(title||'')+' '+String(decision||'')).toLowerCase();
  if(text.indexOf('jahres')>=0)return 'Jahresreview';
  if(text.indexOf('quartal')>=0)return 'Quartalscheck';
  if(text.indexOf('drift')>=0)return 'Drift-Entscheid';
  if(text.indexOf('strategie')>=0)return 'Strategie-Anpassung';
  if(text.indexOf('override')>=0)return 'Override-Entscheid';
  if(text.indexOf('ereignis')>=0||text.indexOf('event')>=0)return 'Ereignis-Reaktion';
  if(text.indexOf('ziel')>=0)return 'Zieländerung';
  if(text.indexOf('restrik')>=0)return 'Restriktionsänderung';
  if(text.indexOf('eignung')>=0)return 'Eignungsprüfung';
  return 'Sonstiges';
}
function normalizeAdvisoryDecision(value){
  var raw=String(value||'').trim();
  var map={
    'Keine Transaktion':'Keine Transaktion',
    'Kauf':'Transaktion empfohlen',
    'Verkauf':'Transaktion empfohlen',
    'Umschichtung':'Strategie angepasst',
    'Profil anpassen':'Profil angepasst',
    'Override bestätigt':'Override bestätigt',
    'Kein Handlungsbedarf':'Kein Handlungsbedarf',
    'Transaktion empfohlen':'Transaktion empfohlen',
    'Strategie angepasst':'Strategie angepasst',
    'Profil angepasst':'Profil angepasst'
  };
  return map[raw]||raw||'Keine Transaktion';
}
function isCriticalReviewTrigger(trigger){
  if(!trigger)return false;
  var status=String(trigger.status||'');
  if(status==='Erledigt')return false;
  if(trigger.trigger_type==='Markt')return true;
  if(trigger.next_due_at){
    var dueText=String(trigger.next_due_at).slice(0,10);
    var due=new Date(dueText+'T00:00:00');
    var today=new Date();
    today.setHours(0,0,0,0);
    if(!isNaN(due.getTime())&&due<today)return true;
  }
  return false;
}
function renderReviewAlertStrip(triggers){
  var strip=document.getElementById('rv-alert-strip');
  if(!strip)return;
  var critical=(triggers||[]).filter(isCriticalReviewTrigger);
  // Hero handles the primary state — strip only shows for multiple simultaneous violations
  if(critical.length<2){strip.style.display='none';return;}
  strip.style.display='';
  strip.className='strip strip-e';
  strip.style.background='';
  var first=critical[0];
  strip.innerHTML='<div><div class="st">'+escapeHtml(String(critical.length)+' kritische Trigger gleichzeitig offen')+'</div><div class="ss">'+escapeHtml((first.trigger_name||'Trigger')+' und '+String(critical.length-1)+' weitere')+'</div></div><button class="btn-p" type="button">'+escapeHtml(first.trigger_type==='Markt'?'Entscheidungsvorlage':'Review protokollieren')+'</button>';
  var stripButton=strip.querySelector('.btn-p');
  if(stripButton){
    stripButton.removeAttribute('onclick');
    stripButton.onclick=function(ev){
      if(ev)ev.preventDefault();
      if(first.trigger_type==='Markt')openDecisionTemplateModal(first.id||'');
      else openAdvisoryLogModal(first.id||'');
    };
  }
  normalizeVisibleMojibake(strip);
}
function renderReviewDecisionStrip(state){
  var strip=document.getElementById('rv-decision-strip');
  if(!strip)return;
  var logs=(state&&state.logs)||[];
  var documents=(state&&state.documents)||[];
  var allocation=(state&&state.allocation)||strategyState.allocation||null;
  var latestLog=logs.slice().sort(function(a,b){return String(b.entry_date||'').localeCompare(String(a.entry_date||''));})[0]||null;
  var signedDocs=documents.filter(function(doc){return Number(doc.signed_by_advisor||0)===1;}).length;
  var draftDocs=documents.filter(function(doc){return String(doc.status||'Entwurf')!=='Final';}).length;
  strip.innerHTML=
    '<div style="background:var(--surface);border:1px solid var(--b1);border-radius:var(--r2);padding:10px 12px"><div style="font-size:12px;font-weight:600;letter-spacing:0.08em;text-transform:uppercase;color:var(--n4);margin-bottom:4px">1. Prüfen</div><div style="font-size:12px;font-weight:600;color:var(--n8)">'+escapeHtml(allocation?'Strategie bereit':'Strategie offen')+'</div><div style="font-size:12px;color:var(--n5);margin-top:4px">'+escapeHtml(allocation?'Sollbild, IST-Vergleich und Zielbild sind geladen.':'Bitte zuerst die Asset Allokation herleiten.')+'</div></div>'
    + '<div style="background:var(--surface);border:1px solid var(--b1);border-radius:var(--r2);padding:10px 12px"><div style="font-size:12px;font-weight:600;letter-spacing:0.08em;text-transform:uppercase;color:var(--n4);margin-bottom:4px">2. Entscheiden</div><div style="font-size:12px;font-weight:600;color:var(--n8)">'+escapeHtml(latestLog?('Letzter Eintrag '+formatDateSwiss(latestLog.entry_date)):'Noch kein Entscheid protokolliert')+'</div><div style="font-size:12px;color:var(--n5);margin-top:4px">'+escapeHtml(latestLog?(latestLog.title||'Advisory-Eintrag'):'Entscheidungsvorlage oder Review-Protokoll als nächsten Schritt erfassen.')+'</div></div>'
    + '<div style="background:var(--surface);border:1px solid var(--b1);border-radius:var(--r2);padding:10px 12px"><div style="font-size:12px;font-weight:600;letter-spacing:0.08em;text-transform:uppercase;color:var(--n4);margin-bottom:4px">3. Ausgabe</div><div style="font-size:12px;font-weight:600;color:var(--n8)">'+documents.length+' Dokumente im Lauf</div><div style="font-size:12px;color:var(--n5);margin-top:4px">'+signedDocs+' signiert · '+draftDocs+' in Arbeit</div></div>';
}
var REVIEW_ASSET_CLASS_ORDER=['equities','bonds','real_estate','alternatives','liquidity'];
function reviewDateOnly(value){
  if(!value)return null;
  var txt=String(value).slice(0,10);
  var date=new Date(txt+'T00:00:00');
  if(isNaN(date.getTime()))return null;
  date.setHours(0,0,0,0);
  return date;
}
function reviewDaysUntil(value){
  var date=reviewDateOnly(value);
  if(!date)return null;
  var today=new Date();
  today.setHours(0,0,0,0);
  return Math.round((date.getTime()-today.getTime())/86400000);
}
function reviewDaysLabel(value){
  var days=reviewDaysUntil(value);
  if(days===null)return 'Kein Termin offen';
  if(days===0)return 'Heute';
  if(days>0)return 'in '+String(days)+' Tagen';
  return 'seit '+String(Math.abs(days))+' Tagen fällig';
}
function reviewIsRecent(value,maxAgeDays){
  var days=reviewDaysUntil(value);
  return days!==null&&days<=0&&Math.abs(days)<=maxAgeDays;
}
function reviewAssetClassSortKey(assetClass){
  var key=String(assetClass||'').toLowerCase();
  var idx=REVIEW_ASSET_CLASS_ORDER.indexOf(key);
  return idx>=0?idx:99;
}
function ensureReviewUtilityCards(){
  var page=document.getElementById('page-rv');
  var pad=page&&page.querySelector?page.querySelector('.pad'):null;
  if(!pad)return {};
  function ensureAnchors(anchorIds){
    anchorIds.forEach(function(id){
      if(document.getElementById(id))return;
      var el=document.createElement('div');
      el.id=id;
      pad.appendChild(el);
    });
  }
  function ensureCard(cardId,title,sub,anchorIds,bodyStyle){
    ensureAnchors(anchorIds);
    var existing=document.getElementById(cardId);
    if(!existing){
      existing=document.createElement('div');
      existing.className='card';
      existing.id=cardId;
      existing.style.cssText='margin-bottom:14px';
      existing.innerHTML='<div class="chd"><span class="cht">'+title+'</span>'+(sub?'<span style="font-size:12px;color:var(--n4);margin-left:8px">'+sub+'</span>':'')+'</div><div class="cbody"></div>';
      pad.appendChild(existing);
    }
    var body=existing.querySelector('.cbody')||existing;
    if(bodyStyle)body.style.cssText=bodyStyle;
    anchorIds.forEach(function(id){
      var anchor=document.getElementById(id);
      if(anchor&&id==='rv-doc-grid')anchor.style.cssText='display:flex;flex-direction:column;gap:8px';
      if(anchor&&anchor.parentNode!==body)body.appendChild(anchor);
    });
    return existing;
  }
  var actionCard=ensureCard('rv-action-card','Entscheidungsraum','Empfehlung aus Analyse und Gespräch',['rv-action-summary']);
  var suitabilityCard=ensureCard('rv-suitability-card','Eignungsprüfung','FIDLEG Preflight und Dokumentation',['rv-suitability-preflight','rv-suitability-list']);
  var readinessCard=ensureCard('rv-readiness-card','Meeting abschliessen','Status vor Druck, PDF und Signatur',['rv-readiness-check']);
  var conflictCard=ensureCard('rv-conflict-card','Interessenkonflikte','Offenlegung und Mitigation',['rv-conflict-panel']);
  var docsCard=ensureCard('rv-documents-card','Dokumente','Entwürfe, Signatur und Kapitel',['rv-doc-grid']);
  return {
    actionCard:actionCard,
    suitabilityCard:suitabilityCard,
    readinessCard:readinessCard,
    conflictCard:conflictCard,
    docsCard:docsCard
  };
}
function normalizeReviewLayout(){
  var page=document.getElementById('page-rv');
  var pad=page&&page.querySelector?page.querySelector('.pad'):null;
  if(!pad)return;
  var utility=ensureReviewUtilityCards();
  var heroCard=document.getElementById('rv-hero');
  var cockpit=document.getElementById('rv-cockpit');
  var cockpitDetails=document.getElementById('rv-details-accordion');
  var summarySection=document.getElementById('rv-zusammenfassung');
  var summaryKpis=(summarySection?summarySection.querySelector('.rv-final-kpis'):null)||page.querySelector('.rv-final-kpis');
  var riskProfileCard=document.getElementById('sr-riskprofile-card');
  var summaryStory=(summarySection?summarySection.querySelector('.g2'):null)||page.querySelector('#rv-primary-story > .g2');
  var implementationCard=summaryStory?summaryStory.nextElementSibling:null;
  if(implementationCard&&!(implementationCard.classList&&implementationCard.classList.contains('card')))implementationCard=null;
  var strategySpiegel=document.getElementById('rv-spiegel-card');
  var outputCard=document.getElementById('rv-output-section');
  var strategyCard=document.getElementById('rv-strategy-compare');
  strategyCard=strategyCard?strategyCard.closest('.card'):null;
  var logCard=document.getElementById('rv-log-list');
  logCard=logCard?logCard.closest('.card'):null;
  function rvSectionHeader(id,kicker,title,sub){
    var el=document.getElementById(id);
    if(!el){el=document.createElement('div');el.id=id;}
    el.className='rv-review-heading';
    el.removeAttribute('style');
    el.innerHTML='<div><div class="rv-section-kicker">'+escapeHtml(kicker)+'</div>'
      +'<div class="rv-section-title">'+escapeHtml(title)+'</div></div>'
      +'<div class="rv-review-heading-copy">'+escapeHtml(sub)+'</div>';
    return el;
  }
  function rvDisclosure(id,title,copy){
    var disclosure=document.getElementById(id);
    if(!disclosure){
      disclosure=document.createElement('details');
      disclosure.id=id;
      disclosure.className='rv-review-disclosure';
      disclosure.innerHTML='<summary><span><span class="rv-review-disclosure-title"></span><span class="rv-review-disclosure-copy"></span></span><span class="rv-review-disclosure-icon" aria-hidden="true">+</span></summary><div class="rv-review-disclosure-body"></div>';
    }
    var titleEl=disclosure.querySelector('.rv-review-disclosure-title');
    var copyEl=disclosure.querySelector('.rv-review-disclosure-copy');
    if(titleEl)titleEl.textContent=title;
    if(copyEl)copyEl.textContent=copy;
    return disclosure;
  }
  ['rv-sh1','rv-sh3','rv-sh4'].forEach(function(id){
    var old=document.getElementById(id);
    if(old&&old.parentNode)old.parentNode.removeChild(old);
  });
  var overview=document.getElementById('rv-review-overview');
  if(!overview){overview=document.createElement('div');overview.id='rv-review-overview';}
  overview.className='rv-review-overview';
  [heroCard,summaryKpis,riskProfileCard,cockpit].forEach(function(node){if(node)overview.appendChild(node);});
  var primaryStory=document.getElementById('rv-primary-story');
  if(!primaryStory){primaryStory=document.createElement('section');primaryStory.id='rv-primary-story';}
  primaryStory.className='rv-primary-story';
  var storyHeading=rvSectionHeader('rv-story-heading','Beratung','Strategie & Entscheid','Die wesentlichen Aussagen für das Kundengespräch, ohne technische Zwischenschritte.');
  // 2026-08-06 (User-Direktive, HUD-Masken-Neugestaltung): Dokumente/E-Signing
  // (rv-documents-card) waren vorher NUR in der eingeklappten "Vertiefung"-
  // Disclosure erreichbar -- Signieren gehoert aber zu jedem Beratungstermin,
  // nicht zu "bei Bedarf". Jetzt Teil der immer sichtbaren Haupt-Sektion,
  // unabhaengig vom Praesentationsmodus (beide Mandatsformen brauchen
  // signierte Dokumente).
  [storyHeading,summaryStory,implementationCard,utility.docsCard].forEach(function(node){if(node)primaryStory.appendChild(node);});
  // Bug-#10 (2026-06-07): Vertiefung-Sektion zeigt nur SOLL-/Methodik-
  // Details, keine Portfolio-IST/SOLL-Vergleichs-UI mehr. Portfolio-
  // Vergleich (Bug-#9) und Strategie-Spiegel (Bug-#11) sind weg —
  // Heading + Disclosure-Title werden entsprechend entschlackt.
  var secondaryHeading=rvSectionHeader('rv-secondary-heading','Bei Bedarf','Vertiefung & Dokumentation','SOLL-Methodik und interne Abschlusskontrollen bleiben erreichbar, ohne die Kundensicht zu überladen.');
  var analysisDisclosure=rvDisclosure('rv-analysis-disclosure','Soll-Allokation & Rechenweg','Methodik, Rechenschritte der Optimierung und Allokations-Details anzeigen');
  var analysisBody=analysisDisclosure.querySelector('.rv-review-disclosure-body');
  // strategyCard/strategySpiegel sind nach Bug-#9/#11 weg; nur cockpit-
  // Details landen noch in der Vertiefung.
  if(cockpitDetails)analysisBody.appendChild(cockpitDetails);
  if(!analysisDisclosure.dataset.chartResizeBound){
    analysisDisclosure.dataset.chartResizeBound='1';
    analysisDisclosure.addEventListener('toggle',function(){
      if(!analysisDisclosure.open||!_rvSpiegelChart)return;
      setTimeout(function(){try{_rvSpiegelChart.resize();}catch(e){}},0);
    });
  }
  var decisionGrid=document.getElementById('rv-decision-grid');
  if(!decisionGrid){decisionGrid=document.createElement('div');decisionGrid.id='rv-decision-grid';}
  decisionGrid.className='rv-decision-grid';
  [logCard,utility.actionCard].forEach(function(node){
    if(node)decisionGrid.appendChild(node);
  });
  var finalGrid=document.getElementById('rv-final-grid');
  if(!finalGrid){finalGrid=document.createElement('div');finalGrid.id='rv-final-grid';}
  finalGrid.className='rv-final-grid';
  [utility.suitabilityCard,utility.conflictCard,utility.readinessCard].forEach(function(node){
    if(node)finalGrid.appendChild(node);
  });
  var governanceDisclosure=rvDisclosure('rv-governance-disclosure','Dokumente & interne Abschlusskontrolle','Protokoll, Ausgaben, Eignungsprüfung und Governance anzeigen');
  var governanceBody=governanceDisclosure.querySelector('.rv-review-disclosure-body');
  governanceBody.classList.add('rv-secondary-stack');
  [decisionGrid,outputCard,finalGrid].forEach(function(node){if(node)governanceBody.appendChild(node);});
  finalGrid.classList.add('rv-review-governance-grid');
  var cnav=pad.querySelector('.cnav');
  [overview,primaryStory,secondaryHeading,analysisDisclosure,governanceDisclosure,summarySection].forEach(function(node){
    if(node)pad.appendChild(node);
  });
  if(summarySection)summarySection.style.display='none';
  if(cnav)pad.appendChild(cnav);
}
function reviewLiveBucketDrifts(state){
  var allocation=(state&&state.allocation)||strategyState.allocation||null;
  var recommendation=(state&&state.recommendation)||strategyState.recommendation||null;
  var live=liveRebalancingPayload(allocation)||liveRebalancingPayload(recommendation);
  return live&&Array.isArray(live.bucket_drifts)?live.bucket_drifts:[];
}
function reviewFindLiveBucketDrift(state,trigger){
  var name=String(trigger&&trigger.trigger_name||'').toLowerCase();
  if(!name)return null;
  return reviewLiveBucketDrifts(state).find(function(item){
    var raw=String(item&&item.asset_class||'').toLowerCase();
    var label=String(assetDisplayName(item&&item.asset_class||'')).toLowerCase();
    return name.indexOf(raw)>=0||name.indexOf(label)>=0||raw.indexOf(name)>=0||label.indexOf(name)>=0;
  })||null;
}
function renderSuitabilityPreflight(state){
  var root=document.getElementById('rv-suitability-preflight');
  if(!root)return;
  var checks=(state&&state.suitability)||[];
  var recent=checks.some(function(item){return reviewIsRecent(item.checked_at||item.created_at,1);});
  var tone=recent?'var(--pos-lt)':'var(--warn-lt)';
  var border=recent?'rgba(14,107,65,0.2)':'rgba(122,82,0,0.2)';
  var headline=recent?'Eignung für dieses Meeting bereits dokumentiert.':'Heute zu prüfen vor jeder Empfehlung';
  var note=recent?'Die letzte Eignungsprüfung wurde für das heutige Meeting erfasst.':'Wenn sich hier etwas geändert hat, bitte jetzt die Eignungsprüfung dokumentieren.';
  var questions=[{q:'Finanzielle Situation verändert?',hint:'Einkommen, Vermögen, Verbindlichkeiten'},{q:'Zeithorizont verändert?',hint:'Pensionierung, Zieldatum, Liquiditätsbedarf'},{q:'Risikotoleranz verändert?',hint:'Erfahrung, Stressreaktion, Verlustkapazität'},{q:'Profil weiterhin passend?',hint:'Gesamtbild mit aktuellem Risikoprofil abgestimmt'}];
  root.innerHTML='<div style="background:'+tone+';border:1px solid '+border+';border-radius:var(--r2);padding:12px 14px"><div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px"><div style="font-size:10px;font-weight:600;color:var(--n8)">'+escapeHtml(headline)+'</div>'+(recent?'<span class="tag tg">Heute erfasst</span>':'<span class="tag ta">Ausstehend</span>')+'</div><div style="display:grid;grid-template-columns:1fr 1fr;gap:6px 14px;margin-bottom:10px">'+questions.map(function(q){return '<div style="display:flex;gap:6px;align-items:flex-start"><span style="width:14px;height:14px;border-radius:3px;border:1.5px solid '+(recent?'var(--pos)':'var(--b2)')+';background:'+(recent?'var(--pos)':'transparent')+';display:inline-flex;align-items:center;justify-content:center;font-size:10px;color:#fff;flex-shrink:0;margin-top:1px">'+(recent?'✓':'')+'</span><div><div style="font-size:10px;color:var(--n7)">'+escapeHtml(q.q)+'</div><div style="font-size:10px;color:var(--n4)">'+escapeHtml(q.hint)+'</div></div></div>';}).join('')+'</div><div style="display:flex;justify-content:space-between;gap:10px;align-items:center"><div style="font-size:10px;color:var(--n5)">'+escapeHtml(note)+'</div><button class="btn btn-sm" onclick="om(\'m-new-suitability\')">Eignungsprüfung erfassen</button></div></div>';
}
function renderReviewActionSummary(state){
  var root=document.getElementById('rv-action-summary');
  if(!root)return;
  var allocation=(state&&state.allocation)||strategyState.allocation||null;
  var recommendation=(state&&state.recommendation)||strategyState.recommendation||null;
  var rows=reviewStrategyComparisonRows(allocation).map(function(item){
    item.meta=reviewBandStateMeta({
      current_weight_bps:item.currentWeightBps,
      target_weight_bps:item.targetWeightBps,
      band_min_bps:item.bandMinBps,
      band_max_bps:item.bandMaxBps
    },item.assetKey);
    return item;
  });
  var items=rows.filter(function(item){
    return item.meta.tagClass!=='tg'||Math.abs(Number(item.deltaWeightBps||0))>=200;
  }).sort(function(a,b){
    return Math.abs(Number(b.deltaWeightBps||0))-Math.abs(Number(a.deltaWeightBps||0));
  }).slice(0,3);
  var live=liveRebalancingPayload(allocation)||liveRebalancingPayload(recommendation);
  // 2026-07-24: Handelsliste ist eine Ausfuehrungs-Aktion -- nur sinnvoll,
  // wenn die Firma selbst Ausfuehrungsbefugnis hat (Vermoegensverwaltung).
  var hasTradeList=_reviewIsDiscretionaryMandate()&&!!(live&&Array.isArray(live.position_drifts)&&live.position_drifts.some(function(row){
    return String(row&&row.rebalance_action_code||'')!=='HOLD';
  }));
  if(!items.length){
    root.innerHTML='<div style="background:var(--pos-lt);border:1px solid rgba(14,107,65,0.2);border-radius:var(--r2);padding:12px"><div style="font-size:12px;font-weight:600;color:var(--n8);margin-bottom:4px">Empfehlung heute</div><div style="font-size:12px;color:var(--n7);margin-bottom:8px">Alle Hauptanlageklassen liegen im vereinbarten Band. Heute steht vor allem Governance, Eignung und Dokumentation im Fokus.</div><div style="display:flex;gap:8px;flex-wrap:wrap"><button class="btn" onclick="om(\'m-ne\')">Protokoll erfassen</button>'+(hasTradeList?'<button class="btn" onclick="openTradeList()">Handelsliste öffnen</button>':'')+'</div></div>';
    return;
  }
  root.innerHTML='<div style="background:var(--bg);border:1px solid var(--b1);border-radius:var(--r2);padding:12px"><div style="font-size:12px;font-weight:600;color:var(--n8);margin-bottom:8px">Empfehlung heute</div><div style="display:flex;flex-direction:column;gap:6px">'+items.map(function(item){
    return '<div style="display:flex;justify-content:space-between;gap:10px;align-items:flex-start"><div style="font-size:12px;color:var(--n7)">• '+escapeHtml(item.assetClass)+': '+escapeHtml(item.meta.action)+'</div><div style="font-size:12px;font-weight:600;color:'+item.meta.tone+'">'+escapeHtml(formatSignedBpsPercent(item.deltaWeightBps))+'</div></div>';
  }).join('')+'</div><div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:10px"><button class="btn-p btn-sm" onclick="om(\'m-ne\')">Protokoll erfassen</button>'+(hasTradeList?'<button class="btn btn-sm" onclick="openTradeList()">Handelsliste öffnen</button>':'')+'</div></div>';
}
function renderReviewOutputHub(state){
  var root=document.getElementById('rv-output-hub');
  if(!root)return;
  var allocation=(state&&state.allocation)||strategyState.allocation||null;
  var logs=(state&&state.logs)||[];
  var documents=(state&&state.documents)||[];
  var risk=currentPersistedRiskForMandate(getActiveMandateId());
  var hasProtocol=logs.some(function(item){return reviewIsRecent(item.entry_date||item.created_at,1);});
  var signedDocs=documents.filter(function(doc){return Number(doc.signed_by_advisor||0)===1||Number(doc.signed_by_client||0)===1;}).length;
  function statusChip(ok,label){
    return '<span class="tag '+(ok?'tg':'ta')+'">'+escapeHtml(label)+'</span>';
  }
  function outputRow(title,sub,statusHtml,primaryLabel,primaryAction,secondaryHtml){
    return '<div class="rv-output-item">'
      +'<div><div class="rv-output-title">'+escapeHtml(title)+'</div><div class="rv-output-sub">'+escapeHtml(sub)+'</div></div>'
      +'<div class="rv-output-status">'+statusHtml+'</div>'
      +'<div class="rv-output-actions"><button class="btn-p btn-sm" onclick="'+primaryAction+'">'+escapeHtml(primaryLabel)+'</button>'+(secondaryHtml||'')+'</div>'
      +'</div>';
  }
  root.innerHTML='<div class="rv-output-rail">'
    +outputRow('Portfolio-/Umsetzungsplan','SOLL-Allokation, konkrete Produkte und Umsetzung.',statusChip(!!allocation,allocation?'bereit':'Strategie fehlt'),'Portfolio drucken','printPortfolioPlan()','')
    +outputRow('Anlagestrategie / Vertrag','Kundendokument mit Strategie, Eignung und Signatur.',statusChip(!!allocation,allocation?'bereit':'unvollständig')+(signedDocs?statusChip(true,String(signedDocs)+' signiert'):''),'Dokument öffnen','printContractOrStrategy()','')
    +outputRow('Beratungsprotokoll','Review, Entscheidung, Massnahmen und Abschluss.',statusChip(hasProtocol,hasProtocol?'dokumentiert':'Entscheid offen'),'Protokoll drucken','printAdvisoryProtocol()','<button class="btn btn-sm" onclick="om(\'m-ne\')">Eintrag</button>')
    +outputRow('Weitere Dokumente','Risikoprofil, Eignung, Override und Sonstiges.',statusChip(!!risk,risk?'Risikoprofil bereit':'Risikoprofil fehlt'),'Risikoprofil',"downloadServerPdf('risikoprofil')",'<button class="btn btn-sm" onclick="om(\'m-rep\')">Sonstiges</button>')
    +'</div>';
}
// Dokumenten-Archiv Stammdaten (Kundenfeedback 2026-08-20): bewusst KEIN
// Wiederverwenden von renderReviewOutputHub() -- der User will hier
// ausdruecklich KEINE Workflow-Status-Sprache ("bereit"/"Entscheid offen"),
// sondern eine sachliche, FINMA-taugliche Ablage: welche Dokumentversionen
// existieren wirklich (Datum, Ersteller, Version), nicht "ist die Aufgabe
// erledigt". Quelle: dieselben currentReviewState.documents wie im Review-
// Hub (jetzt tatsaechlich befuellt, siehe services/document_archive.py),
// gruppiert nach den 4 Kern-Dokumenttypen.
var SD_ARCHIVE_TYPES=[
  {type:'Anlagerezept',label:'Portfolio-/Umsetzungsplan',generateLabel:'Erzeugen',generateAction:'printPortfolioPlan()'},
  {type:'Anlagestrategie',label:'Anlagestrategie / Vertrag',generateLabel:'Erzeugen',generateAction:'printContractOrStrategy()'},
  {type:'Beratungsprotokoll',label:'Beratungsprotokoll',generateLabel:'Erzeugen',generateAction:'printAdvisoryProtocol()'},
  {type:'Risikoprofilierung',label:'Risikoprofil',generateLabel:'Erzeugen',generateAction:"downloadServerPdf('risikoprofil')"}
];
function formatDocumentDate(iso){
  if(!iso)return '—';
  var d=new Date(iso);
  if(isNaN(d.getTime()))return String(iso).slice(0,10);
  return d.toLocaleDateString('de-CH',{year:'numeric',month:'2-digit',day:'2-digit'})+' '+d.toLocaleTimeString('de-CH',{hour:'2-digit',minute:'2-digit'});
}
// Aufklappbare Register + Filter (2026-08-20, Nutzer-Feedback): jeder
// Dokumenttyp ist ein eigenes <details>-Register (Muster wie
// .rv-review-disclosure im Review), Suchfeld + Typ-Chips filtern client-
// seitig ueber den zwischengespeicherten Dokument-Bestand -- kein erneuter
// Server-Roundtrip pro Tastenanschlag.
var _sdArchiveDocsCache=[];
// DOKUMENTARCHIV-01: haelt fest, ob der letzte /documents-Request fehlgeschlagen ist
// (nicht nur "0 Dokumente"), damit Filter-only-Re-Renders (Suche/Chips, die das Flag
// nicht erneut mitgeben) den Fehlerzustand nicht versehentlich wieder verwerfen.
var _sdArchiveLoadFailed=false;
var sdArchiveFilter={search:'',type:'all'};
function onSdArchiveFilterChange(){
  var input=document.getElementById('sd-archive-search');
  sdArchiveFilter.search=(input?input.value:'').trim().toLowerCase();
  renderStammdatenDocumentArchive(_sdArchiveDocsCache);
}
function setSdArchiveTypeFilter(type){
  sdArchiveFilter.type=type;
  renderStammdatenDocumentArchive(_sdArchiveDocsCache);
}
function resetSdArchiveFilters(){
  var input=document.getElementById('sd-archive-search');
  if(input)input.value='';
  sdArchiveFilter={search:'',type:'all'};
  renderStammdatenDocumentArchive(_sdArchiveDocsCache);
}
function renderSdArchiveTypeFilterChips(counts){
  var bar=document.getElementById('sd-archive-type-filter');
  if(!bar)return;
  var totalCount=SD_ARCHIVE_TYPES.reduce(function(sum,cat){return sum+(counts[cat.type]||0);},0);
  var chips=[{type:'all',label:'Alle',count:totalCount}].concat(
    SD_ARCHIVE_TYPES.map(function(cat){return {type:cat.type,label:cat.label,count:counts[cat.type]||0};})
  );
  bar.innerHTML=chips.map(function(c){
    var active=sdArchiveFilter.type===c.type;
    return '<button type="button" class="sd-archive-chip'+(active?' active':'')+'" onclick="setSdArchiveTypeFilter(\''+c.type+'\')">'
      +escapeHtml(c.label)+' <span style="opacity:.75">('+c.count+')</span></button>';
  }).join('');
}
function renderStammdatenDocumentArchive(documents,options){
  var root=document.getElementById('sd-output-hub');
  if(!root)return;
  if(Array.isArray(documents))_sdArchiveDocsCache=documents;
  if(options&&Object.prototype.hasOwnProperty.call(options,'loadFailed'))_sdArchiveLoadFailed=!!options.loadFailed;
  if(_sdArchiveLoadFailed){
    var retryMid=getActiveMandateId();
    root.innerHTML='<div class="sd-archive-load-error" style="padding:12px;border:1px solid var(--danger,#c0392b);border-radius:var(--r2);background:rgba(192,57,43,.06)">'
      +'<div style="font-weight:600;margin-bottom:6px">Dokumentenarchiv konnte nicht geladen werden.</div>'
      +'<div style="font-size:12px;color:var(--n4);margin-bottom:8px">Bitte erneut versuchen. Die angezeigten Kategorien sind KEINE Aussage darüber, ob Dokumente existieren.</div>'
      +'<button class="btn btn-sm" onclick="refreshReviewUI(\''+escapeHtml(String(retryMid||''))+'\')">Erneut versuchen</button>'
      +'</div>';
    return;
  }
  var docs=_sdArchiveDocsCache;
  var searchTerm=sdArchiveFilter.search;
  var counts={};
  docs.forEach(function(d){if(d&&d.document_type)counts[d.document_type]=(counts[d.document_type]||0)+1;});
  renderSdArchiveTypeFilterChips(counts);

  var visibleGroupCount=0;
  var html=SD_ARCHIVE_TYPES.filter(function(cat){
    return sdArchiveFilter.type==='all'||sdArchiveFilter.type===cat.type;
  }).map(function(cat){
    var allVersions=docs.filter(function(d){return d&&d.document_type===cat.type;})
      .sort(function(a,b){return Number(b.version||0)-Number(a.version||0);});
    var versions=!searchTerm?allVersions:allVersions.filter(function(d){
      var haystack=[cat.label,'v'+String(d.version||1),formatDocumentDate(d.created_at),d.created_by_name||''].join(' ').toLowerCase();
      return haystack.indexOf(searchTerm)>=0;
    });
    // Bei aktiver Suche: Register ohne Treffer ganz ausblenden statt leer anzuzeigen.
    if(searchTerm&&!versions.length)return '';
    visibleGroupCount++;
    var rowsHtml=versions.length
      ? versions.map(function(d){
          var canOpen=!!d.has_pdf;
          return '<div class="sd-archive-row">'
            +'<div class="sd-archive-row-main">'
            +'<span class="sd-archive-version">v'+escapeHtml(String(d.version||1))+'</span>'
            +'<span class="sd-archive-date">'+escapeHtml(formatDocumentDate(d.created_at))+'</span>'
            +'<span class="sd-archive-author">'+escapeHtml(d.created_by_name||'—')+'</span>'
            +'</div>'
            +'<div class="sd-archive-row-actions">'
            +(canOpen?'<button class="btn btn-sm" onclick="downloadArchivedDocumentPdf(\''+jsAttrArg(d.id)+'\',\''+cat.type+'\')">Öffnen</button>':'<span style="font-size:12px;color:var(--n4)">kein PDF hinterlegt</span>')
            +'</div></div>';
        }).join('')
      : '<div class="sd-archive-empty">Noch keine Version erzeugt.</div>';
    var latestLabel=allVersions.length?('zuletzt '+escapeHtml(formatDocumentDate(allVersions[0].created_at))):'';
    // Register bei aktiver Suche automatisch offen, sonst eingeklappt.
    var openAttr=searchTerm?' open':'';
    return '<details class="sd-archive-group"'+openAttr+'>'
      +'<summary>'
      +'<span class="sd-archive-group-head-main"><span class="sd-archive-group-title">'+escapeHtml(cat.label)+'</span>'
      +'<span class="sd-archive-group-count">'+allVersions.length+(allVersions.length===1?' Version':' Versionen')+'</span>'
      +(latestLabel?'<span class="sd-archive-group-latest">'+latestLabel+'</span>':'')+'</span>'
      +'<span class="sd-archive-group-actions"><button class="btn btn-sm" onclick="event.preventDefault();event.stopPropagation();'+cat.generateAction+'">'+escapeHtml(cat.generateLabel)+'</button>'
      +'<span class="sd-archive-group-icon" aria-hidden="true">+</span></span>'
      +'</summary>'
      +rowsHtml
      +'</details>';
  }).join('');
  root.innerHTML=visibleGroupCount?html:'<div class="sd-archive-no-match">Keine Dokumente für diesen Filter. <button class="btn btn-sm" onclick="resetSdArchiveFilters()">Filter zurücksetzen</button></div>';
}
// DECUM-READINESS-001: Anwendbarkeits-Signal fuer den Verzehr-/Reichweite-Check
// im Readiness-Checklist. Es gibt (noch) keinen Backend-Contract, der sagt "dieses
// Mandat ist ein Decumulation-Fall" -- als bestehendes, ueberall verfuegbares
// Signal dient das Vorhandensein eines aktiven Pensionsausgabe-Ziels in
// currentGoals (globale, mandatsaktuelle Zielliste, siehe refreshGoalsUI).
function _reviewHasDecumulationRelevantGoal(){
  // Code-Review-Nachtrag: refreshGoalsUI() und refreshReviewUI() laufen beim
  // initialen Mandatswechsel unawaited nebeneinander (siehe Aufrufer). Ohne
  // dieses Flag koennte ein Render VOR dem ersten erfolgreichen
  // refreshGoalsUI() currentGoals faelschlich als "leer = kein Pensionsausgabe-
  // Ziel" lesen (Array vs. noch-nicht-geladen sind sonst nicht unterscheidbar)
  // und den Reichweiten-Punkt fuer genau den Fall auslassen, den er absichern
  // soll. Fail-closed: unbekannter Ladezustand zaehlt als "koennte zutreffen".
  if(typeof _currentGoalsLoadedOnce!=='undefined'&&!_currentGoalsLoadedOnce)return true;
  var goals=(typeof currentGoals!=='undefined'&&Array.isArray(currentGoals))?currentGoals:[];
  return goals.some(function(g){
    if(!g||g.goal_type!=='Pensionsausgabe')return false;
    if(Object.prototype.hasOwnProperty.call(g,'is_active')&&g.is_active===0)return false;
    return true;
  });
}
function renderReadinessChecklist(state){
  var root=document.getElementById('rv-readiness-check');
  if(!root)return;
  var logs=(state&&state.logs)||[];
  var conflicts=(state&&state.conflicts)||[];
  var suitability=(state&&state.suitability)||[];
  var allocation=(state&&state.allocation)||strategyState.allocation||null;
  var items=[
    {label:'Strategievergleich geprüft',done:!!allocation,detail:allocation?'Sollbild und IST/SOLL-Vergleich verfügbar.':'Strategie fehlt noch.'},
    {label:'Eignungsprüfung erfasst',done:suitability.some(function(item){return reviewIsRecent(item.checked_at||item.created_at,1);}),detail:'Für das heutige Meeting dokumentiert.'},
    {label:'Entscheidung protokolliert',done:logs.some(function(item){return reviewIsRecent(item.entry_date||item.created_at,1);}),detail:'Heute im Advisory-Log festgehalten.'},
    {label:'Interessenkonflikte geprüft',done:conflicts.length>0,detail:conflicts.length?'Offenlegung oder Mitigation dokumentiert.':'Bitte prüfen und bei Bedarf erfassen.'}
  ];
  var dec=allocation&&allocation.decumulation;
  // DECUM-READINESS-001: solange die Reichweiten-/Runway-Pruefung nur bei (Details: Git-Historie)
  if(_reviewHasDecumulationRelevantGoal()){
    if(dec&&dec.decumulation_mode){
      var horizon=Number(dec.longevity_horizon_years||0);
      var runwayYear=Number(dec.runway_p10_year||0);
      var currentYear=new Date().getFullYear();
      items.push({
        label:'Reichweite bestätigt',
        done:!!(runwayYear&&horizon&&runwayYear>=currentYear+horizon),
        detail:runwayYear?'P10 reicht bis '+String(runwayYear)+'.':'P10-Reichweite noch nicht verfügbar.'
      });
    }else{
      items.push({
        label:'Reichweite bestätigt',
        done:false,
        detail:'Reichweite: nicht geprüft (Datenbasis fehlt).'
      });
    }
  }
  var doneCount=items.filter(function(item){return item.done;}).length;
  var totalCount=items.length;
  var pct=Math.round(doneCount/Math.max(1,totalCount)*100);
  root.innerHTML='<div style="display:flex;flex-direction:column;gap:10px"><div>'+items.map(function(item){
    var dot='<span style="display:inline-flex;align-items:center;justify-content:center;width:16px;height:16px;border-radius:50%;background:'+(item.done?'var(--pos)':'var(--bg2)')+';border:1.5px solid '+(item.done?'var(--pos)':'var(--b2)')+';flex-shrink:0;font-size:12px;color:'+(item.done?'#fff':'var(--n4)')+';">'+(item.done?'✓':'')+'</span>';
    return '<div style="display:flex;justify-content:space-between;gap:12px;align-items:flex-start;padding:8px 0;border-bottom:1px solid var(--b1)"><div style="display:flex;gap:8px;align-items:flex-start">'+dot+'<div><div style="font-size:11px;font-weight:500;color:var(--n8)">'+escapeHtml(item.label)+'</div><div style="font-size:10px;color:var(--n5);margin-top:3px">'+escapeHtml(item.detail)+'</div></div></div><span class="tag '+(item.done?'tg':'ta')+'">'+(item.done?'Erledigt':'Offen')+'</span></div>';
  }).join('')+'</div><div style="background:var(--bg);border:1px solid var(--b1);border-radius:var(--r2);padding:10px 12px"><div style="display:flex;justify-content:space-between;gap:12px;align-items:center;margin-bottom:6px"><div style="font-size:12px;font-weight:600;color:var(--n8)">Status</div><div style="font-size:12px;color:var(--n6)">'+String(doneCount)+' / '+String(totalCount)+' erledigt</div></div><div style="height:8px;background:var(--bg2);border-radius:999px;overflow:hidden"><div style="width:'+String(pct)+'%;height:100%;background:'+(doneCount===totalCount?'var(--pos)':'var(--warn)')+'"></div></div><div style="display:flex;justify-content:space-between;gap:8px;align-items:center;margin-top:10px"><div style="font-size:12px;color:var(--n5)">'+escapeHtml(doneCount===totalCount?'Meeting ist bereit für PDF und Signatur.':'Vor Druck bitte die offenen Governance-Punkte prüfen.')+'</div><div style="display:flex;gap:8px;flex-wrap:wrap"><button class="btn btn-sm" onclick="printReport()">Trotzdem drucken</button><button class="'+(doneCount===totalCount?'btn-g':'btn-p')+' btn-sm" onclick="printReport()">'+(doneCount===totalCount?'Alles erledigt → PDF':'PDF vorbereiten')+'</button></div></div></div></div>';
}
function renderReviewSummaryGrid(triggers){
  var grid=document.getElementById('rv-summary-grid');
  if(!grid)return;
  var items=Array.isArray(triggers)?triggers:[];
  var critical=items.filter(isCriticalReviewTrigger).length;
  var active=items.filter(function(item){return String(item.status||'')!=='Erledigt';}).length;
  var done=items.filter(function(item){return String(item.status||'')==='Erledigt';}).length;
  var nextDue=items.filter(function(item){return item&&item.next_due_at&&String(item.status||'')!=='Erledigt';})
    .sort(function(a,b){return String(a.next_due_at||'').localeCompare(String(b.next_due_at||''));})[0];
  // Compact strip — hero above carries the headline, this is supporting context
  grid.style.cssText='display:flex;gap:0;margin-bottom:14px;border:1px solid var(--b1);border-radius:var(--r2);overflow:hidden;background:var(--surface)';
  function chip(label,value,tone){
    return '<div style="flex:1;padding:8px 14px;border-right:1px solid var(--b1)">'
      +'<div style="font-size:12px;font-weight:600;letter-spacing:0.07em;text-transform:uppercase;color:var(--n4);margin-bottom:3px">'+label+'</div>'
      +'<div style="font-size:15px;font-weight:700;color:'+tone+'">'+value+'</div>'
      +'</div>';
  }
  grid.innerHTML=
    chip('Sofort prüfen',String(critical),critical?'var(--neg)':'var(--pos)')
    +chip('Offen',String(active),active?'var(--warn)':'var(--n8)')
    +chip('Dokumentiert',String(done),'var(--pos)')
    +'<div style="flex:2;padding:8px 14px">'
    +'<div style="font-size:12px;font-weight:600;letter-spacing:0.07em;text-transform:uppercase;color:var(--n4);margin-bottom:3px">Nächste Governance</div>'
    +'<div style="font-size:13px;font-weight:600;color:var(--n8)">'+escapeHtml(nextDue?formatDateSwiss(nextDue.next_due_at):'Kein Termin')+'</div>'
    +'<div style="font-size:12px;color:var(--n5);margin-top:1px">'+escapeHtml(nextDue?(nextDue.trigger_name||'Trigger')+' · '+reviewDaysLabel(nextDue.next_due_at):'Trigger definieren')+'</div>'
    +'</div>';
}
function renderTriggerBucket(targetId,triggers,state){
  var root=document.getElementById(targetId);
  if(!root)return;
  var items=Array.isArray(triggers)?triggers:[];
  if(!items.length){
    root.innerHTML='<div style="padding:12px 14px;font-size:12px;color:var(--n4)">Keine Trigger in dieser Kategorie definiert.</div>';
    return;
  }
  root.innerHTML=items.map(function(trigger){
    var critical=isCriticalReviewTrigger(trigger);
    var status=String(trigger.status||'Aktiv');
    var liveDrift=trigger.trigger_type==='Markt'?reviewFindLiveBucketDrift(state,trigger):null;
    var tagClass=status==='Erledigt'?'tg':(critical?'tr2':'ta');
    var tagLabel=status==='Erledigt'
      ? 'Erledigt'
      : liveDrift
        ? (formatSignedBpsPercent(liveDrift.delta_weight_bps||0)+' '+((aresBandStatus(liveDrift.current_weight_bps,liveDrift.band_min_bps,liveDrift.band_max_bps)==='violated'||liveDrift.breached===true)?'VERLETZT':'IM BAND'))
        : (trigger.threshold_bps!=null?fmtPct(trigger.threshold_bps,1):'Aktiv');
    var detail=trigger.trigger_type==='Zeit'
      ? ((trigger.next_due_at?'Nächster Termin '+formatDateSwiss(trigger.next_due_at):'Kein Termin gesetzt')+(trigger.frequency?' / '+trigger.frequency:''))
      : trigger.trigger_type==='Markt'
        ? ((trigger.threshold_bps!=null?'Schwelle +/-'+fmtPct(trigger.threshold_bps,1):'Markt-Trigger')+(trigger.triggered_notes?' / '+trigger.triggered_notes:''))
        : (trigger.next_due_at?'Review bis '+formatDateSwiss(trigger.next_due_at):'Event-basierter Review-Trigger');
    if(trigger.trigger_type==='Markt'&&liveDrift){
      detail=formatBpsPercent(liveDrift.current_weight_bps||0)+' Ist vs. '+sollPct(liveDrift.asset_class,liveDrift.target_weight_bps||0,reviewLiveBucketDrifts(state))+' Soll / Band '+formatBpsPercent(liveDrift.band_min_bps||0)+' bis '+formatBpsPercent(liveDrift.band_max_bps||0);
    }
    var actions=status==='Erledigt'
      ? ''
      : '<div style="display:flex;gap:5px;margin-top:6px"><button onclick="openAdvisoryLogModal(\''+jsAttrArg(trigger.id||'')+'\')" style="font-size:12px;padding:3px 8px;background:'+(critical?'var(--neg)':'none')+';color:'+(critical?'#fff':'var(--n5)')+';border:'+(critical?'none':'1px solid var(--b2)')+';border-radius:var(--r);cursor:pointer;font-family:var(--f-s)">Review protokollieren</button>'+(trigger.trigger_type==='Markt'?'<button onclick="openDecisionTemplateModal(\''+jsAttrArg(trigger.id||'')+'\')" style="font-size:12px;padding:3px 8px;background:none;border:1px solid var(--b2);border-radius:var(--r);cursor:pointer;color:var(--n5);font-family:var(--f-s)">Vorlage öffnen</button>':'')+'</div>';
    if(status!=='Erledigt'){
      actions='<div style="display:flex;gap:5px;margin-top:6px"><button type="button" data-trigger-action="review" style="font-size:12px;padding:3px 8px;background:'+(critical?'var(--neg)':'none')+';color:'+(critical?'#fff':'var(--n5)')+';border:'+(critical?'none':'1px solid var(--b2)')+';border-radius:var(--r);cursor:pointer;font-family:var(--f-s)">Review protokollieren</button>'+(trigger.trigger_type==='Markt'?'<button type="button" data-trigger-action="template" style="font-size:12px;padding:3px 8px;background:none;border:1px solid var(--b2);border-radius:var(--r);cursor:pointer;color:var(--n5);font-family:var(--f-s)">Vorlage öffnen</button>':'')+'</div>';
    }
    return '<div class="trig '+(critical?'al':'')+'" style="padding:10px 14px;border-bottom:1px solid var(--b1)"><div class="trigh"><span class="trign">'+escapeHtml(trigger.trigger_name||'Trigger')+'</span><span class="tag '+tagClass+'">'+escapeHtml(tagLabel)+'</span></div><div class="trigd">'+escapeHtml(detail)+'</div>'+actions+'</div>';
  }).join('');
  Array.prototype.forEach.call(root.querySelectorAll('.trig'),function(card,idx){
    var trigger=items[idx];
    if(!trigger)return;
    Array.prototype.forEach.call(card.querySelectorAll('button'),function(btn){
      var action=btn.getAttribute('data-trigger-action');
      if(action==='template'){
        btn.onclick=function(ev){
          if(ev)ev.preventDefault();
          openDecisionTemplateModal(trigger.id||'');
        };
      }else if(action==='review'){
        btn.onclick=function(ev){
          if(ev)ev.preventDefault();
          openAdvisoryLogModal(trigger.id||'');
        };
      }
    });
  });
}
function renderAdvisoryLogList(logs){
  var root=document.getElementById('rv-log-list');
  if(!root)return;
  var items=Array.isArray(logs)?logs:[];
  if(!items.length){
    root.innerHTML='<div style="font-size:12px;color:var(--n4)">Noch keine Advisory-Einträge dokumentiert.</div>';
    return;
  }
  root.innerHTML=items.map(advisoryLogCardHtml).join(''); // advisory-log-finma.js
  Array.prototype.forEach.call(root.querySelectorAll('.logi'),function(card,idx){
    var entry=items[idx];
    if(!entry)return;
    var nextStatus=entry.status==='Empfohlen'?'Beschlossen':(entry.status==='Beschlossen'?'Umgesetzt':null);
    if(!nextStatus)return;
    var btn=card.querySelector('button.btn');
    if(!btn)return;
    btn.removeAttribute('onclick');
    btn.onclick=function(ev){
      if(ev)ev.preventDefault();
      advanceAdvisoryLogStatus(entry.id||'', nextStatus);
    };
  });
}
async function advanceAdvisoryLogStatus(logId,newStatus){
  if(!logId||!newStatus)return;
  var mid=getActiveMandateId();
  if(!mid||isDemoMandateId(mid)){
    currentReviewState.logs=(currentReviewState.logs||[]).map(function(entry){
      if(String(entry.id||'')!==String(logId))return entry;
      return Object.assign({},entry,{status:newStatus});
    });
    renderReviewState(currentReviewState);
    return;
  }
  try{
    await API.put('/mandates/'+mid+'/advisory-log/'+logId,{status:newStatus});
    await refreshReviewUI(mid);
    renderSrImplementationDecision(null);
  }catch(e){
    console.warn('advanceAdvisoryLogStatus:',e);
  }
}
function renderConflictDisclosurePanel(conflicts){
  var root=document.getElementById('rv-conflict-panel');
  if(!root)return;
  var items=Array.isArray(conflicts)?conflicts:[];
  if(!items.length){
    root.innerHTML='<div style="font-size:12px;color:var(--n4);line-height:1.6">Keine Interessenkonflikte dokumentiert. Falls relevant, bitte Offenlegung vor Druck der finalen Unterlagen erfassen.</div>';
    return;
  }
  root.innerHTML=items.map(function(conflict){
    var provider=conflict.inducement_provider?(' · '+String(conflict.inducement_provider)):'';
    var mitigation=String(conflict.mitigation_action||'Keine Mitigation hinterlegt').trim();
    return '<div style="padding:9px 0;border-bottom:1px solid var(--b1)"><div style="display:flex;justify-content:space-between;gap:8px;align-items:flex-start"><div style="font-size:11px;font-weight:500;color:var(--n8)">'+escapeHtml(conflict.conflict_type||'Interessenkonflikt')+escapeHtml(provider)+'</div><span class="tag '+(Number(conflict.disclosed_to_client||0)?'tg':'ta')+'">'+(Number(conflict.disclosed_to_client||0)?'Offengelegt':'Offen')+'</span></div><div style="font-size:10px;color:var(--n6);line-height:1.55;margin-top:4px">'+escapeHtml(conflict.description||'')+'</div><div style="font-size:10px;color:var(--n4);margin-top:6px">Mitigation: '+escapeHtml(mitigation)+'</div></div>';
  }).join('');
}
async function saveConflictDisclosure(){
  var conflictType=(document.getElementById('nco-type')||{value:''}).value;
  var desc=((document.getElementById('nco-desc')||{value:''}).value||'').trim();
  var provider=((document.getElementById('nco-provider')||{value:''}).value||'').trim()||null;
  var mitigation=((document.getElementById('nco-mitigation')||{value:''}).value||'').trim()||null;
  var btn=document.getElementById('btn-nco-save');
  var errEl=document.getElementById('nco-error');
  if(!desc){
    if(errEl){errEl.textContent='Bitte Sachverhalt beschreiben.';errEl.style.display='block';}
    return;
  }
  if(errEl)errEl.style.display='none';
  var mid=getActiveMandateId();
  if(!mid||isDemoMandateId(mid)){
    currentReviewState.conflicts=[{id:'demo-cfl-'+Date.now(),conflict_type:conflictType,description:desc,inducement_provider:provider,mitigation_action:mitigation,disclosed_to_client:0,client_acknowledged:0}].concat(currentReviewState.conflicts||[]);
    renderConflictDisclosurePanel(currentReviewState.conflicts);
    cm('m-new-conflict');
    return;
  }
  if(btn){btn.disabled=true;btn.textContent='Speichern...';}
  try{
    await API.post('/mandates/'+mid+'/conflicts',{conflict_type:conflictType,description:desc,inducement_provider:provider,mitigation_action:mitigation});
    await refreshReviewUI(mid);
    cm('m-new-conflict');
    ['nco-desc','nco-provider','nco-mitigation'].forEach(function(id){var el=document.getElementById(id);if(el)el.value='';});
  }catch(e){
    if(errEl){errEl.textContent='Fehler: '+(e.detail||e.message||'?');errEl.style.display='block';}
  }finally{
    if(btn){btn.disabled=false;btn.textContent='Erfassen & dokumentieren';}
  }
}
function toggleSuitabilityWarningDate(show){
  var wrap=document.getElementById('sc-warning-date-wrap');
  var procWrap=document.getElementById('sc-proceeding-wrap');
  if(wrap)wrap.style.display=show?'block':'none';
  if(procWrap)procWrap.style.display=show?'block':'none';
  if(!show){
    var procCb=document.getElementById('sc-proceeding');if(procCb)procCb.checked=false;
    var dateEl=document.getElementById('sc-warning-date');if(dateEl)dateEl.value='';
  }
}
function renderSuitabilityChecks(checks){
  var root=document.getElementById('rv-suitability-list');
  if(!root)return;
  var items=Array.isArray(checks)?checks:[];
  if(!items.length){
    root.innerHTML='<div style="font-size:12px;color:var(--n4);line-height:1.6">Noch keine Eignungsprüfung dokumentiert. Bitte vor jeder Empfehlung erfassen.</div>';
    return;
  }
  root.innerHTML=items.map(function(sc){
    var resultColor=sc.result==='Geeignet'||sc.result==='Angemessen'?'tg':(sc.result==='Geeignet mit Einschränkung'?'ta':'tr2');
    var warning=Number(sc.warning_delivered||0)?(' · <span style="color:var(--warn)">Warnung '+formatDateSwiss(sc.warning_delivered_at||'')+'</span>'):'';
    var tags=(Number(sc.client_proceeding_despite||0)?'<span class="tag ta" style="font-size:10px;margin-right:3px">Trotzdem fortgefahren</span>':'')
            +(Number(sc.client_acknowledged||0)?'<span class="tag tg" style="font-size:10px">Klient bestätigt</span>':'');
    return '<div style="padding:9px 0;border-bottom:1px solid var(--b1);display:flex;justify-content:space-between;align-items:flex-start;gap:8px">'
      +'<div><div style="font-size:12px;font-weight:500;color:var(--n8)">'+escapeHtml(sc.duty_type||'Eignungsprüfung')+'</div>'
      +'<div style="font-size:12px;color:var(--n4);margin-top:2px">'+escapeHtml(formatDateSwiss(sc.checked_at||sc.created_at||''))+(sc.result_notes?' · '+escapeHtml(String(sc.result_notes).slice(0,60)+(String(sc.result_notes).length>60?'…':'')):'')+warning+'</div>'
      +(tags?'<div style="margin-top:4px;display:flex;gap:4px;flex-wrap:wrap">'+tags+'</div>':'')+'</div>'
      +'<span class="tag '+resultColor+'">'+escapeHtml(sc.result||'?')+'</span></div>';
  }).join('');
}
async function saveSuitabilityCheck(){
  var dutyType=(document.getElementById('sc-duty-type')||{value:'Eignungsprüfung'}).value;
  var result=(document.getElementById('sc-result')||{value:'Geeignet'}).value;
  var notes=((document.getElementById('sc-notes')||{value:''}).value||'').trim()||null;
  var warningDelivered=!!(document.getElementById('sc-warning')||{}).checked;
  var warningDate=((document.getElementById('sc-warning-date')||{value:''}).value||'').trim()||null;
  var proceeding=!!(document.getElementById('sc-proceeding')||{}).checked;
  var acknowledged=!!(document.getElementById('sc-acknowledged')||{}).checked;
  var btn=document.getElementById('btn-sc-save');
  var errEl=document.getElementById('sc-error');
  if(warningDelivered&&!warningDate){
    if(errEl){errEl.textContent='Bitte Datum der Warnung angeben.';errEl.style.display='block';}
    return;
  }
  if(errEl)errEl.style.display='none';
  var mid=getActiveMandateId();
  var currentRunId=(strategyState&&strategyState.recommendation&&strategyState.recommendation.run?strategyState.recommendation.run.id:null)||null;
  var raId=currentPersistedRiskForMandate(mid)?currentPersistedRiskForMandate(mid).id:null;
  var payload={duty_type:dutyType,result:result,result_notes:notes,warning_delivered:warningDelivered,warning_delivered_at:warningDate,client_proceeding_despite:proceeding,client_acknowledged:acknowledged,recommendation_run_id:currentRunId,risk_assessment_id:raId};
  if(!mid||isDemoMandateId(mid)){
    currentReviewState.suitability=[Object.assign({id:'demo-sc-'+Date.now(),checked_at:new Date().toISOString().slice(0,10)},payload)].concat(currentReviewState.suitability||[]);
    renderSuitabilityChecks(currentReviewState.suitability);
    cm('m-new-suitability');
    return;
  }
  if(btn){btn.disabled=true;btn.textContent='Speichern...';}
  try{
    await API.post('/mandates/'+mid+'/suitability-checks',payload);
    await refreshReviewUI(mid);
    cm('m-new-suitability');
    ['sc-notes','sc-warning-date'].forEach(function(id){var el=document.getElementById(id);if(el)el.value='';});
    var wCb=document.getElementById('sc-warning');if(wCb)wCb.checked=false;
    var pCb=document.getElementById('sc-proceeding');if(pCb)pCb.checked=false;
    var aCb=document.getElementById('sc-acknowledged');if(aCb)aCb.checked=false;
    toggleSuitabilityWarningDate(false);
  }catch(e){
    if(errEl){errEl.textContent='Fehler: '+(e.detail||e.message||'?');errEl.style.display='block';}
  }finally{
    if(btn){btn.disabled=false;btn.textContent='Prüfung dokumentieren';}
  }
}
function renderDocumentGrid(documents){
  var grid=document.getElementById('rv-doc-grid');
  if(!grid)return;
  var docs=Array.isArray(documents)?documents:[];
  var createCard='<div class="rv-output-item" style="border-style:dashed"><div><div class="rv-output-title">Neuer Entwurf</div><div class="rv-output-sub">Anlagestrategie oder Beratungsdokument erfassen</div></div><div class="rv-output-status"><span class="tag tn">Neu</span></div><div class="rv-output-actions"><button class="btn-p btn-sm" onclick="om(\'m-contract-edit\')">Entwurf öffnen</button></div></div>';
  if(!docs.length){
    grid.innerHTML=createCard+'<div style="border:1px dashed var(--b2);border-radius:var(--r2);padding:12px 14px;font-size:12px;color:var(--n5);line-height:1.6">Noch keine Beratungsdokumente gespeichert. Über den Entwurf kann eine Anlagestrategie als Dokument persistiert werden.</div>';
    return;
  }
  grid.innerHTML=createCard+docs.map(function(doc){
    // 2026-08-05 (User-Direktive, E-Signing): beide Unterzeichner (Berater +
    // Kunde) bekommen je eine eigene Signieren-Aktion statt nur Berater --
    // Kunde-Signatur hatte bisher gar keine UI.
    var signedAdvisor=Number(doc.signed_by_advisor||0)===1;
    var signedClient=Number(doc.signed_by_client||0)===1;
    var advisorAction=signedAdvisor
      ? '<span class="tag tg" title="'+escapeHtml(doc.signature_advisor_signer_name||'')+'">Berater ✓</span>'
      : (doc.has_pdf?'<button type="button" data-doc-action="sign-advisor" class="btn btn-sm">Berater signieren</button>':'<span class="tag ta" title="Signiert wird nur ein archiviertes PDF. Bitte das Dokument zuerst erzeugen.">Kein PDF</span>');
    var clientAction=signedClient
      ? '<span class="tag tg" title="'+escapeHtml(doc.signature_client_signer_name||'')+'">Kunde ✓</span>'
      : (doc.has_pdf?'<button type="button" data-doc-action="sign-client" class="btn btn-sm">Kunde signieren</button>':'');
    var statusTag=(signedAdvisor&&signedClient)
      ? '<span class="tag tg">Unterzeichnet</span>'
      : ((signedAdvisor||signedClient)?'<span class="tag ta">Teilweise unterzeichnet</span>':'<span class="tag ta">Entwurf</span>');
    return '<div class="doc-card rv-output-item" data-docid="'+escapeHtml(doc.id||'')+'"><div><div class="rv-output-title">'+escapeHtml(doc.title||doc.document_type||'Dokument')+'</div><div class="rv-output-sub">'+escapeHtml((doc.document_type||'Dokument')+' / '+(doc.status||'Entwurf'))+'</div></div><div class="rv-output-status">'+statusTag+'</div><div class="rv-output-actions"><button type="button" data-doc-action="print" class="btn-p btn-sm">Kapitel drucken</button>'+advisorAction+clientAction+'</div></div>';
  }).join('');
  Array.prototype.forEach.call(grid.querySelectorAll('.doc-card'),function(card,idx){
    var doc=docs[idx];
    if(!doc)return;
    var printBtn=card.querySelector('button[data-doc-action="print"]');
    if(printBtn){
      printBtn.textContent='Kapitel drucken';
      printBtn.onclick=function(ev){
        if(ev)ev.preventDefault();
        printDocumentTypeReport(String(doc.document_type||'Dokument'));
      };
    }
    var signAdvisorBtn=card.querySelector('button[data-doc-action="sign-advisor"]');
    if(signAdvisorBtn){
      signAdvisorBtn.onclick=function(ev){
        if(ev)ev.preventDefault();
        signDocumentAsAdvisor(doc.id||'');
      };
    }
    var signClientBtn=card.querySelector('button[data-doc-action="sign-client"]');
    if(signClientBtn){
      signClientBtn.onclick=function(ev){
        if(ev)ev.preventDefault();
        signDocumentAsClient(doc.id||'');
      };
    }
  });
  normalizeVisibleMojibake(grid);
}
function mainGoalAchievability(result){
  var rows=allocationAchievability(result);
  if(rows.length){
    var rankById={};
    (Array.isArray(currentGoals)?currentGoals:[]).forEach(function(goal,idx){
      rankById[String(goal.id||'')]=Number(goal.rank||idx+1);
    });
    return rows.slice().sort(function(a,b){
      return (rankById[String(a.goal_id||'')]||99)-(rankById[String(b.goal_id||'')]||99);
    })[0];
  }
  var goals=(Array.isArray(currentGoals)?currentGoals:[]).slice().sort(function(a,b){return Number(a.rank||99)-Number(b.rank||99);});
  if(!goals.length)return null;
  return {goal_id:goals[0].id,label:goals[0].label,hardness:goals[0].hardness,probability:null,status:'offen'};
}
function renderReviewMessageBanner(result){
  var banner=document.getElementById('rv-message-banner');
  if(!banner)return;
  var msg=firstVisibleAllocationMessage(allocationMessages(result));
  if(!msg){
    banner.style.display='none';
    banner.querySelectorAll('.rv-message-title,.rv-message-body').forEach(function(el){el.textContent='';}); // N-917R2-03
    return;
  }
  banner.className='rv-message-banner '+(msg.severity==='conflict'?'conflict':'warning');
  banner.style.display='flex';
  var title=banner.querySelector('.rv-message-title');
  var body=banner.querySelector('.rv-message-body');
  if(title)title.textContent=msg.title||'Hinweis zur Strategie';
  if(body)body.textContent=msg.body_client||msg.body_advisor||'Bitte im Beratungsgespr\u00e4ch einordnen.';
}
function renderReviewGoalAchievability(result){
  var list=document.getElementById('rv-goal-achievability-list');
  if(!list)return;
  var rows=allocationAchievability(result);
  if(!rows.length){
    list.innerHTML='<div style="font-size:12px;color:var(--n4)">Noch keine stochastische Zielerreichung vorhanden.</div>';
    return;
  }
  // GOAL-ACHIEVABILITY-ATTRIBUTION-001: Plan-Solvenz genau einmal oben,
  // darunter je Ziel die Zielerreichung nach Prioritaet. Altbewertungen ohne
  // Scope bleiben sichtbar, aber ohne Ampel.
  list.innerHTML=planSolvencyHtml(allocationPlanSolvency(result))+rows.map(function(row){
    var prob=Number(row.probability||0);
    var legacy=goalAchievabilityIsLegacy(row);
    var badge=legacy?{icon:'○',color:'var(--n4)',label:'Altbewertung',tag:'tn'}:goalStatusView(row);
    return '<div class="rv-goal-list-item" data-scope="'+escapeHtml(legacy?'legacy_aggregate_unknown':'priority_funded')+'">'
      +'<div style="color:'+badge.color+';font-size:15px;line-height:1" title="'+escapeHtml(legacy?'Altbewertung ohne Ampel':GOAL_AMPEL_LEGEND_TEXT)+'">'+badge.icon+'</div>'
      +'<div><div class="rv-goal-list-label">'+escapeHtml(goalAchievabilityLabel(row))+'</div><div class="rv-goal-list-meta">'+escapeHtml(hardnessDisplay(row.hardness))+(legacy?'':' \u00b7 '+escapeHtml(PRIORITY_FUNDED_LABEL))+'</div></div>'
      +'<div style="font-family:var(--f-d);font-size:13px;color:var(--n8);text-align:right" title="'+escapeHtml(GOAL_SUCCESS_PROBABILITY_TOOLTIP)+'">'+escapeHtml(fmtProbPct(prob*100))+'</div>'
      +'<span class="tag '+badge.tag+'" title="'+escapeHtml(legacy?'Altbewertung':GOAL_STRATEGY_LEVEL_TOOLTIP)+'">'+escapeHtml(badge.label)+'</span>'
      +'</div>';
  }).join('')+goalAmpelLegendHtml();
}
function renderReviewDetailsAccordion(result){
  var body=document.getElementById('rv-details-body');
  if(!body)return;
  if(!result){
    body.textContent='Noch keine Details geladen.';
    return;
  }
  var ta=result.target_allocation||{};
  var bits=[
    'Limiting-Factor: '+String(allocationMetaValue(result,'limiting_factor')||'-'),
    'Risky-Fraction: '+formatBpsPercent(allocationMetaValue(result,'risky_fraction_bps_at_generation')||0),
    'Risikobudget: '+formatBpsPercent(allocationMetaValue(result,'risk_budget_bps_at_generation')||0),
    'Optimizer-Status: '+String(ta.optimization_status||result.optimization_status||'-')
  ];
  var reasoning=Array.isArray(result.reasoning)?result.reasoning.slice(0,5):[];
  // Produktumsetzungs-Hinweise (2026-08-22, Fund Holger Mueller): waren
  // bisher ausschliesslich in renderRecommendationWarnings() gesammelt und
  // NIRGENDS gerendert (nur strategyState.internalImplementationNotes /
  // ein ungenutztes dataset-Attribut). Fallback-/Suitability-Override-
  // Faelle bei der Produktselektion (z.B. "kein hedgingRequired-konformes
  // Produkt gefunden, Core-Fallback verwendet") blieben dadurch fuer den
  // Berater komplett unsichtbar. Hier im Solver-Trace-Bereich ergaenzt --
  // interner Beratungs-/Audit-Kontext, bewusst NICHT in der Kundenansicht
  // (siehe renderRecommendationWarnings()-Kommentar zur Client/Internal-
  // Trennung).
  var implementationNotes=(typeof strategyState!=='undefined'&&strategyState&&Array.isArray(strategyState.internalImplementationNotes))
    ?strategyState.internalImplementationNotes.filter(Boolean)
    :[];
  body.innerHTML='<div>'+bits.map(function(bit){return '<div>'+escapeHtml(bit)+'</div>';}).join('')+'</div>'
    +(reasoning.length?'<div style="margin-top:8px;border-top:1px solid var(--b1);padding-top:8px">'+reasoning.map(function(line){return '<div>- '+escapeHtml(line)+'</div>';}).join('')+'</div>':'')
    +(implementationNotes.length?'<div style="margin-top:8px;border-top:1px solid var(--b1);padding-top:8px"><div style="font-weight:600;color:var(--n7);margin-bottom:3px">Produktumsetzung — interne Hinweise</div>'+implementationNotes.map(function(line){return '<div style="color:var(--warn,#7a5200)">⚠ '+escapeHtml(line)+'</div>';}).join('')+'</div>':'');
}
function renderReviewCockpit(state){
  var result=(state&&state.allocation)||((strategyState&&strategyState.allocation)||null);
  var risk=currentPersistedRiskForMandate(getActiveMandateId())||(result&&result.risk_assessment)||null;
  var main=mainGoalAchievability(result);
  var labelEl=document.getElementById('rv-main-goal-label');
  var probEl=document.getElementById('rv-main-goal-prob');
  var iconEl=document.getElementById('rv-main-goal-prob-icon');
  var statusEl=document.getElementById('rv-main-goal-status');
  var metaEl=document.getElementById('rv-main-goal-meta');
  if(main){
    var prob=main.probability==null?null:Number(main.probability||0);
    var mainLegacy=prob!=null&&goalAchievabilityIsLegacy(main);
    var badge=prob==null?{icon:'○',color:'var(--n4)',label:'ausstehend',tag:'tn'}:(mainLegacy?{icon:'○',color:'var(--n4)',label:'Altbewertung',tag:'tn'}:goalStatusView(main));
    if(labelEl)labelEl.textContent=goalAchievabilityLabel(main);
    if(probEl){probEl.textContent=prob==null?'—':fmtProbPct(prob*100);probEl.title=GOAL_SUCCESS_PROBABILITY_TOOLTIP;}
    if(iconEl){iconEl.textContent=badge.icon;iconEl.style.color=badge.color;iconEl.title=GOAL_AMPEL_LEGEND_TEXT;}
    if(statusEl){statusEl.className='tag '+badge.tag;statusEl.textContent=badge.label;statusEl.title=GOAL_AMPEL_LEGEND_TEXT;}
    if(metaEl)metaEl.textContent=hardnessDisplay(main.hardness)+' · '+(mainLegacy?'Altbewertung ohne Priorit\u00e4tszuordnung \u2013 Strategie neu berechnen':(PRIORITY_FUNDED_LABEL+(main.tau!=null?(' · Zielniveau '+AresRounding.formatPercent(Number(main.tau||0)*100,0,{typography:'screen'})):'')));
  }else{
    if(labelEl)labelEl.textContent='Noch kein Ziel bewertet';
    if(probEl)probEl.textContent='—';
    if(iconEl){iconEl.textContent='○';iconEl.style.color='var(--n4)';}
    if(statusEl){statusEl.className='tag tn';statusEl.textContent='ausstehend';}
    if(metaEl)metaEl.textContent='Strategie berechnen, um die Zielwahrscheinlichkeit zu sehen.';
  }
  var factor=allocationMetaValue(result,'limiting_factor')||'';
  var factorMeta=limitingFactorMeta(factor);
  var factorEl=document.getElementById('rv-limiting-factor-badge');
  if(factorEl){
    factorEl.textContent=factorMeta.label;
    factorEl.className='rv-limiting-badge '+(factorMeta.tone==='danger'?'danger':factorMeta.tone==='warn'?'warn':factorMeta.tone==='good'?'good':'');
  }
  setText('rv-allocation-story',rvBuildAllocationStory(result,risk));
  renderReviewMessageBanner(result);
  renderReviewGoalAchievability(result);
  renderReviewDetailsAccordion(result);
}

function _rvHeroChipsHtml(chips){
  return chips.length?'<div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:14px">'+chips.map(function(c){return '<span style="font-size:10.5px;font-weight:600;color:var(--n7);background:rgba(15,23,42,0.06);border-radius:999px;padding:5px 13px">'+escapeHtml(c)+'</span>';}).join('')+'</div>':'';
}
function _rvHeroCommonChips(allocation,rows,violated,tight){
  var chips=[];
  if(rows.length)chips.push(String(rows.length-violated.length-tight.length)+'/'+String(rows.length)+' Anlageklassen im Band');
  var retBps=allocation?Number(allocation.expected_return_bps||0):0;
  if(retBps)chips.push('Rendite p.a. '+fmtPct(retBps,1));
  var projRappen=allocation?strategyMedianProjectionRappen(allocation):0, projYear=allocation?projectionHorizonYearLabel(monteCarloPayload(allocation)||allocation):'';
  if(projRappen>0)chips.push('Prognose'+(projYear?(' '+projYear):'')+' (Median) '+formatCompactCHF(projRappen/100));
  return chips;
}
function _rvSuitabilityPreflightSummary(state){
  var checks=(state&&state.suitability)||(currentReviewState&&currentReviewState.suitability)||[];
  var recent=checks.some(function(item){return reviewIsRecent(item.checked_at||item.created_at,1);});
  return {
    recent:recent,
    headline:recent?'Für dieses Meeting bereits dokumentiert':'Heute zu prüfen vor jeder Empfehlung',
    note:recent?'Die letzte Eignungsprüfung wurde für das heutige Meeting erfasst.':'Wenn sich hier etwas geändert hat, bitte jetzt die Eignungsprüfung dokumentieren.'
  };
}
function _rvHeroWealthmanagementHtml(rows,violated,tight,allocation){
  var statusKey,bg,borderColor,dotColor,badge,headline,summary,ctaHtml;
  if(violated.length>0){
    statusKey='red';bg='var(--neg-lt)';borderColor='rgba(139,30,30,0.25)';dotColor='var(--neg)';
    badge='HANDLUNGSBEDARF';
    var top=violated.slice().sort(function(a,b){return Math.abs(Number(b.deltaWeightBps||0))-Math.abs(Number(a.deltaWeightBps||0));})[0];
    headline=violated.length===1?'Bandverletzung bei '+top.assetClass:String(violated.length)+' Bandverletzungen — Rebalancing erforderlich';
    summary=top.assetClass+': IST '+aresReviewPct(rows,top.assetKey,'ist')+' / SOLL '+sollPct(top.assetClass,top.targetWeightBps,allocation&&allocation.buckets)+' — ausserhalb der vereinbarten Bandbreite. '+top.meta.action+'.';
    var live=liveRebalancingPayload(allocation);
    var hasTradeList=!!(live&&Array.isArray(live.position_drifts)&&live.position_drifts.some(function(r){return String(r&&r.rebalance_action_code||'')!=='HOLD';}));
    ctaHtml='<button class="btn-p btn-sm" onclick="openDecisionTemplateModal(\'\')">Entscheidungsvorlage</button>'+(hasTradeList?'<button class="btn btn-sm" onclick="openTradeList()">Handelsliste</button>':'');
  } else if(tight.length>0){
    statusKey='yellow';bg='var(--warn-lt)';borderColor='rgba(122,82,0,0.2)';dotColor='var(--warn)';
    badge='IM BLICK BEHALTEN';
    headline=tight[0].assetClass+' nähert sich der Bandgrenze';
    summary=tight.length+' Anlageklasse'+(tight.length>1?'n nähern sich':' nähert sich')+' der Bandgrenze. Heute empfehlen wir eine Prüfung und Protokollierung.';
    ctaHtml='<button class="btn-p btn-sm" onclick="om(\'m-ne\')">Entscheid protokollieren</button>';
  } else {
    statusKey='green';bg='var(--pos-lt)';borderColor='rgba(14,107,65,0.2)';dotColor='var(--pos)';
    badge='PORTFOLIO IM BAND';
    headline='Ihre Strategie entwickelt sich wie vereinbart';
    summary='Alle '+(rows.length||0)+' Anlageklassen liegen im vereinbarten Band. Heute stehen Umsetzung, Entscheid und Dokumentation im Vordergrund.';
    ctaHtml='<button class="btn-p btn-sm" onclick="om(\'m-ne\')">Entscheid protokollieren</button>';
  }
  var chips=_rvHeroCommonChips(allocation,rows,violated,tight);
  return {bg:bg,borderColor:borderColor,html:
    '<div style="padding:24px 28px">'
    +'<div style="display:flex;align-items:center;gap:8px;margin-bottom:12px">'
    +'<div style="width:9px;height:9px;border-radius:50%;background:'+dotColor+';flex-shrink:0"></div>'
    +'<div style="font-size:10px;font-weight:800;letter-spacing:0.12em;text-transform:uppercase;color:'+dotColor+'">'+escapeHtml(badge)+'</div>'
    +'<div style="font-size:12px;font-weight:700;letter-spacing:0.07em;text-transform:uppercase;color:var(--n5);margin-left:10px;padding:2px 9px;border-radius:999px;background:rgba(15,23,42,0.06)">Portfolio-Führung</div>'
    +'<div style="font-size:12px;color:var(--n4);margin-left:auto">'+new Date().toLocaleDateString('de-CH',{day:'2-digit',month:'long',year:'numeric'})+'</div>'
    +'</div>'
    +'<div style="font-size:23px;font-weight:700;color:var(--n8);margin-bottom:8px;line-height:1.25;max-width:820px">'+escapeHtml(headline)+'</div>'
    +'<div style="font-size:13px;color:var(--n6);line-height:1.65;margin-bottom:14px;max-width:760px">'+escapeHtml(summary)+'</div>'
    +_rvHeroChipsHtml(chips)
    +'<div style="display:flex;gap:8px;flex-wrap:wrap">'+ctaHtml+'</div>'
    +'</div>'
  };
}
function _rvHeroConsultingHtml(rows,violated,tight,allocation,state){
  var infoRows=violated.concat(tight);
  var statusKey,bg,dotColor,badge,headline,summary;
  if(infoRows.length>0){
    // HUD-Fix (2026-08-05/06, User-Direktive): Consulting hat keine aktive
    // anzusehende Rebalancings -- kein Alarm-Rot, keine Dringlichkeit.
    // Gleiche Fakten bleiben sichtbar (nichts verschwiegen), aber informativ
    // statt alarmierend eingeordnet (max. gelb/informativ, nie rot).
    statusKey='info';bg='var(--warn-lt)';dotColor='var(--warn)';
    badge='ANPASSUNG EMPFOHLEN';
    var topInfo=infoRows.slice().sort(function(a,b){return Math.abs(Number(b.deltaWeightBps||0))-Math.abs(Number(a.deltaWeightBps||0));})[0];
    headline=infoRows.length===1?topInfo.assetClass+' weicht von der Zielallokation ab':String(infoRows.length)+' Anlageklassen weichen von der Zielallokation ab';
    summary=topInfo.assetClass+': aktuell '+aresReviewPct(rows,topInfo.assetKey,'ist')+' / Ziel '+aresReviewPct(rows,topInfo.assetKey,'soll')+'. '+topInfo.meta.action+'.';
  } else {
    statusKey='ok';bg='var(--pos-lt)';dotColor='var(--pos)';
    badge='EMPFEHLUNG AKTUELL';
    headline='Unsere Empfehlung entspricht weiterhin der vereinbarten Strategie';
    summary='Alle '+(rows.length||0)+' Anlageklassen liegen im empfohlenen Band. Heute stehen Beratungsgespräch und Dokumentation im Vordergrund.';
  }
  var chips=_rvHeroCommonChips(allocation,rows,violated,tight);
  var suitability=_rvSuitabilityPreflightSummary(state);
  return {bg:'var(--surface)',borderColor:'var(--b1)',html:
    '<div style="display:grid;grid-template-columns:minmax(0,1.5fr) minmax(220px,1fr)">'
    +'<div style="padding:24px 28px;background:'+bg+';border-right:1px solid var(--b1)">'
    +'<div style="display:flex;align-items:center;gap:8px;margin-bottom:12px">'
    +'<div style="width:9px;height:9px;border-radius:50%;background:'+dotColor+';flex-shrink:0"></div>'
    +'<div style="font-size:10px;font-weight:800;letter-spacing:0.12em;text-transform:uppercase;color:'+dotColor+'">'+escapeHtml(badge)+'</div>'
    +'<div style="font-size:12px;font-weight:700;letter-spacing:0.07em;text-transform:uppercase;color:var(--n5);margin-left:10px;padding:2px 9px;border-radius:999px;background:rgba(15,23,42,0.06)">Anlageempfehlung</div>'
    +'<div style="font-size:12px;color:var(--n4);margin-left:auto">'+new Date().toLocaleDateString('de-CH',{day:'2-digit',month:'long',year:'numeric'})+'</div>'
    +'</div>'
    +'<div style="font-size:23px;font-weight:700;color:var(--n8);margin-bottom:8px;line-height:1.25">'+escapeHtml(headline)+'</div>'
    +'<div style="font-size:13px;color:var(--n6);line-height:1.65;margin-bottom:14px">'+escapeHtml(summary)+'</div>'
    +_rvHeroChipsHtml(chips)
    +'<div style="display:flex;gap:8px;flex-wrap:wrap"><button class="btn-p btn-sm" onclick="om(\'m-ne\')">Empfehlung protokollieren</button></div>'
    +'</div>'
    +'<div style="padding:24px 22px;display:flex;flex-direction:column;gap:8px">'
    +'<div style="font-size:12px;font-weight:800;letter-spacing:0.1em;text-transform:uppercase;color:var(--n4)">Eignungsprüfung</div>'
    +'<div style="font-size:13px;font-weight:600;color:var(--n8)">'+escapeHtml(suitability.headline)+'</div>'
    +'<div style="font-size:12px;color:var(--n6);line-height:1.55">'+escapeHtml(suitability.note)+'</div>'
    +'<div style="margin-top:auto"><button class="btn btn-sm" onclick="om(\'m-new-suitability\')">Eignungsprüfung erfassen</button></div>'
    +'</div>'
    +'</div>'
  };
}
function renderReviewHero(state){
  var pad=document.getElementById('page-rv');
  pad=pad?pad.querySelector('.pad'):null;
  if(!pad)return;
  var hero=document.getElementById('rv-hero');
  if(!hero){
    hero=document.createElement('div');
    hero.id='rv-hero';
    var summaryGrid=document.getElementById('rv-summary-grid');
    if(summaryGrid&&summaryGrid.parentNode===pad){pad.insertBefore(hero,summaryGrid);}
    else{pad.insertBefore(hero,pad.firstChild);}
  }
  var allocation=(state&&state.allocation)||strategyState.allocation||null;
  var rows=allocation?reviewStrategyComparisonRows(allocation).map(function(item){
    item.meta=reviewBandStateMeta({current_weight_bps:item.currentWeightBps,target_weight_bps:item.targetWeightBps,band_min_bps:item.bandMinBps,band_max_bps:item.bandMaxBps},item.assetKey);
    return item;
  }):[];
  // 2026-07-24: illiquide Bandverletzungen (Immobilien) sind fuer NIEMANDEN
  // per Handelsliste kurzfristig loesbar -- sie zaehlen als "im Blick
  // behalten", nicht als roter Handlungsbedarf, unabhaengig vom Mandatstyp.
  var violated=rows.filter(function(r){return r.meta.tagClass==='tr2'&&!_reviewIsIlliquidAssetClass(r.assetKey);});
  var tight=rows.filter(function(r){return r.meta.tagClass==='ta'||(r.meta.tagClass==='tr2'&&_reviewIsIlliquidAssetClass(r.assetKey));});
  var isDiscretionary=_reviewIsDiscretionaryMandate();
  hero.dataset.rvMask=isDiscretionary?'wealthmanagement':'consulting';
  if(!allocation){
    hero.dataset.rvMask='none';
    hero.style.cssText='background:var(--surface);border:1px solid var(--b1);border-radius:var(--r2);padding:24px 28px;margin-bottom:14px';
    hero.innerHTML='<div style="display:flex;align-items:center;gap:8px;margin-bottom:12px">'
      +'<div style="width:8px;height:8px;border-radius:50%;background:var(--n4);flex-shrink:0"></div>'
      +'<div style="font-size:12px;font-weight:800;letter-spacing:0.12em;text-transform:uppercase;color:var(--n4)">KEIN STRATEGIEBILD</div>'
      +'</div>'
      +'<div style="font-size:17px;font-weight:700;color:var(--n8);margin-bottom:6px">Noch keine Strategie gespeichert</div>'
      +'<div style="font-size:12px;color:var(--n6);line-height:1.65;margin-bottom:12px">Bitte zuerst eine Asset Allokation generieren, um den Portfolio-Status zu berechnen.</div>'
      +'<div><button class="btn btn-sm" onclick="go(\'al\')">Zur Asset Allokation</button></div>';
    return;
  }
  // 2026-08-06 (User-Direktive: "komplett verschiedene HUDS"): Wealthmanagement
  // (Ausfuehrungsbefugnis) und Consulting (reine Anlageberatung) bekommen ab
  // hier zwei eigenstaendig aufgebaute Karten -- nicht nur unterschiedlicher
  // Text in derselben Struktur, sondern unterschiedliche Layouts (WM:
  // einspaltige Status-Ampel mit Handelsliste-Zugriff; Consulting: zweispaltig
  // mit Eignungspruefung-Status gleichrangig neben der Empfehlung, nie rot/
  // alarmierend, nie Handelsliste/Entscheidungsvorlage mit Ausfuehrungs-
  // Optionen).
  var built=isDiscretionary
    ? _rvHeroWealthmanagementHtml(rows,violated,tight,allocation)
    : _rvHeroConsultingHtml(rows,violated,tight,allocation,state);
  hero.style.cssText='background:'+built.bg+';border:1px solid '+built.borderColor+';border-radius:var(--r2);padding:0;margin-bottom:14px;overflow:hidden';
  hero.innerHTML=built.html;
}
function renderReviewState(state){
  var triggers=(state&&state.triggers)||[];
  var conflicts=(state&&state.conflicts)||[];
  renderReviewCockpit(state||{});
  renderReviewHero(state||{});
  normalizeReviewLayout();
  renderReviewDecisionStrip(state||{});
  renderReviewStrategyComparison(state||{});
  renderSuitabilityPreflight(state||{});
  renderAdvisoryLogList((state&&state.logs)||[]);
  renderReviewActionSummary(state||{});
  renderReviewOutputHub(state||{});
  renderStammdatenDocumentArchive((state&&state.documents)||[],{loadFailed:!!(state&&state.documentsLoadFailed)});
  renderSrImplementationDecision(null);
  renderConflictDisclosurePanel(conflicts);
  renderSuitabilityChecks((state&&state.suitability)||[]);
  renderReadinessChecklist(state||{});
  renderDocumentGrid((state&&state.documents)||[]);
  renderReviewRiskProfileCard();
}
// Risikoprofil-Karte in der Review-Zusammenfassung: Profil + Datum + Version
// + Signatur-Status (analog zur versionierten/datierten Anlagestrategie).
function reviewRiskProfileForCard(){
  var mid=typeof getActiveMandateId==='function'?getActiveMandateId():null;
  var raw=strategyState&&strategyState.currentRisk?strategyState.currentRisk:null;
  if(raw&&riskBelongsToMandate(raw,mid))return raw;
  if(strategyState&&strategyState.risk&&riskBelongsToMandate(strategyState.risk,mid))return strategyState.risk;
  return currentPersistedRiskForMandate(mid);
}
function renderReviewRiskProfileCard(){
  var card=document.getElementById('sr-riskprofile-card');
  if(!card)return;
  var mid=typeof getActiveMandateId==='function'?getActiveMandateId():null;
  var isDemo=mid&&typeof isDemoMandateId==='function'?isDemoMandateId(mid):!mid;
  var risk=reviewRiskProfileForCard();
  var profileEl=document.getElementById('sr-riskprofile-profile');
  var overrideEl=document.getElementById('sr-riskprofile-override');
  var metaEl=document.getElementById('sr-riskprofile-meta');
  var sigEl=document.getElementById('sr-riskprofile-signature');
  var hintEl=document.getElementById('sr-riskprofile-hint');
  var btn=document.getElementById('sr-riskprofile-sign-btn');
  if(!risk){
    if(profileEl)profileEl.textContent='Noch nicht erfasst';
    if(overrideEl)overrideEl.style.display='none';
    if(metaEl)metaEl.innerHTML='&mdash;';
    if(sigEl)sigEl.innerHTML='<span class="tag tn">kein Risikoprofil</span>';
    if(hintEl)hintEl.textContent='Bitte zuerst auf der Seite Risikoprofil einen Fragebogen ausfüllen und speichern.';
    if(btn){btn.disabled=true;btn.title='Zuerst Risikoprofil speichern.';}
    return;
  }
  var profile=risk.override_profile||risk.final_profile||'Nicht definiert';
  var scoreX10=risk.override_score_x10!=null?risk.override_score_x10:risk.final_score_x10;
  var scoreTxt=scoreX10!=null?(' &middot; '+fmtNumber(Number(scoreX10||0)/10,0)+' / 10'):'';
  if(profileEl)profileEl.innerHTML=escapeHtml(profile)+'<span style="font-size:12px;font-weight:500;color:var(--n5)">'+scoreTxt+'</span>';
  if(overrideEl)overrideEl.style.display=Number(risk.is_overridden||0)?'block':'none';
  var assessedRaw=risk.assessed_at||risk.valid_from||risk.created_at||risk.updated_at||null;
  var assessedTxt=assessedRaw?formatDateSwiss(String(assessedRaw).slice(0,10)):'Datum unbekannt';
  var versionTxt=risk.version!=null&&String(risk.version)!==''?('v'+String(risk.version)):'';
  if(metaEl)metaEl.innerHTML=escapeHtml(assessedTxt)+(versionTxt?(' &middot; <span style="color:var(--n5)">'+escapeHtml(versionTxt)+'</span>'):'');
  // RISK-PROFILE-SIGNOFF-001: Zustand kommt aus signoff_state (Backend,
  // RiskProfileSignoffV1). Ein Override nach der Signatur macht sie ungueltig
  // (signature_required); eine Altsignatur ohne Snapshot ist sichtbar, aber
  // ausdruecklich nicht an eine Decision gebunden. 'advisor_recorded' wird nie
  // als Kundensignatur ausgegeben.
  var signedAt=risk.client_signed_at||null;
  var signoffState=riskSignoffState(risk);
  var methodRaw=String(risk.client_signed_method||'').toLowerCase();
  var methodTxt=methodRaw.indexOf('portal')>=0?'vom Kunden im Portal':'vom Berater erfasst';
  var decisionRef=risk.override_decision_id?('Override-Entscheid '+escapeHtml(String(risk.override_decision_id))+' &middot; SHA-256 '+escapeHtml(String(risk.override_decision_hash||'-').slice(0,12))):'kein Override';
  if(sigEl){
    if(signoffState==='signed'){
      sigEl.innerHTML='<span class="tag tg">&#10003; signiert am '+escapeHtml(formatDateSwiss(String(signedAt||'').slice(0,10)))+' ('+escapeHtml(methodTxt)+')</span>'
        +'<div id="sr-riskprofile-signoff-ref" style="font-size:12px;color:var(--n5);margin-top:4px;line-height:1.4">Signoff '+escapeHtml(String(risk.signoff_id||''))+' &middot; SHA-256 '+escapeHtml(String(risk.signoff_hash||'-').slice(0,12))+'<br>'+decisionRef+'</div>';
    }else if(signoffState==='integrity_mismatch'){sigEl.innerHTML='<span class="tag ta" style="color:var(--neg)">&#9888; Signatur-Nachweis passt nicht</span>';
    }else if(signoffState==='signature_required'){sigEl.innerHTML='<span class="tag ta">&#9888; neue Signatur erforderlich</span>';
    }else if(signoffState==='legacy_unbound'){sigEl.innerHTML='<span class="tag ta">Altsignatur, nicht an Decision gebunden</span>';
    }else if(signoffState==='remediation_required'){
      sigEl.innerHTML='<span class="tag ta" style="color:var(--neg)">&#9888; Signatur gesperrt</span>';
    }else{
      sigEl.innerHTML='<span class="tag ta">&#9888; nicht signiert</span>';
    }
  }
  if(hintEl){
    var hints={
      signed:'Die Bestätigung zum aktuellen Risikoprofil ist dokumentiert und an '+(risk.override_decision_id?'den aktuellen Override-Entscheid':'das Fragebogenergebnis (kein Override)')+' gebunden.',
      integrity_mismatch:'Der gespeicherte Signatur-Nachweis passt nicht mehr zum aktuellen Risikoprofil (Inhalt seit der Signatur verändert). Er gilt nicht als gültige Bestätigung -- bitte prüfen und die Signatur neu erfassen.',
      signature_required:'Das wirksame Risikoprofil wurde nach der letzten Signatur übersteuert ('+(risk.override_decision_id?('Override-Entscheid '+String(risk.override_decision_id)):'Override')+'). Die frühere Signatur gilt nicht für das aktuelle Profil -- bitte die Bestätigung neu erfassen.',
      legacy_unbound:'Altsignatur vom '+formatDateSwiss(String(signedAt||'').slice(0,10))+' ('+methodTxt+') ohne Signoff-Nachweis -- nicht an einen Override-Entscheid gebunden. Mit «Signatur erneuern» wird ein gebundener Signoff erfasst.',
      remediation_required:'Override aus Altbestand – bitte bestätigen: Der Override hat keinen verifizierbaren Decision-Nachweis. Auf der Seite Risikoprofil mit «Override bestätigen» einen Entscheid erfassen, danach ist die Signatur möglich.',
      unsigned:'Noch nicht signiert. Mit «Signatur erfassen» dokumentieren Sie die Bestätigung zum aktuellen Risikoprofil.'
    };
    hintEl.textContent=hints[signoffState]||hints.unsigned;
  }
  if(btn){
    if(isDemo){btn.disabled=true;btn.title='Signatur nur für ein gespeichertes Mandat möglich.';}
    else if(signoffState==='remediation_required'){btn.disabled=true;btn.title='Override aus Altbestand zuerst auf der Seite Risikoprofil bestätigen (kein verifizierbarer Decision-Nachweis).';}
    else{btn.disabled=false;btn.title='';}
    btn.textContent=(signoffState==='signed'||signoffState==='legacy_unbound'||signoffState==='integrity_mismatch')?'Signatur erneuern':'Signatur erfassen';
  }
}
function riskSignoffState(risk){
  if(!risk)return 'unsigned';
  if(risk.signoff_state)return String(risk.signoff_state);
  if(risk.signoff_status==='signed'&&risk.signoff_id)return 'signed';
  if(risk.signoff_status==='signature_required')return 'signature_required';
  if(risk.client_signed_at&&!risk.signoff_id)return 'legacy_unbound';
  if(Number(risk.is_overridden||0)===1&&!risk.override_decision_id)return 'remediation_required';
  return 'unsigned';
}
async function signRiskProfile(){
  var mid=typeof getActiveMandateId==='function'?getActiveMandateId():null;
  if(!mid||(typeof isDemoMandateId==='function'&&isDemoMandateId(mid))){
    showAppError('Signatur nur für ein gespeichertes Mandat möglich.');
    return;
  }
  var risk=reviewRiskProfileForCard();
  if(!risk){
    showAppError('Bitte zuerst ein aktuelles Risikoprofil speichern, bevor es signiert wird.');
    return;
  }
  var note='';
  try{
    var raw=await uiPrompt({message:'Notiz zur Signatur (optional):',defaultValue:''});
    if(raw===null)return; // Berater hat abgebrochen
    note=String(raw||'');
  }catch(e){note='';}
  var btn=document.getElementById('sr-riskprofile-sign-btn');
  var restore=btn?btn.textContent:'';
  if(btn){btn.disabled=true;btn.textContent='Signieren…';}
  try{
    // RISK-PROFILE-SIGNOFF-001: Erwartungswerte (Version, Decision- und
    // Signoff-Pointer) -> das Backend antwortet mit 409, wenn sich das Profil
    // inzwischen geaendert hat, statt einen veralteten Stand zu signieren.
    var payload={note:note};
    payload.expected_assessment_version=risk.version!=null?Number(risk.version):null;
    payload.expected_override_decision_id=risk.override_decision_id||null;
    payload.expected_signoff_id=risk.signoff_id||null;
    var res=await API.post('/mandates/'+mid+'/risk-profile/sign',payload);
    if(res){
      [strategyState.currentRisk,strategyState.risk].forEach(function(target){
        if(!target)return;
        ['client_signed_at','client_signed_method','signoff_id','signoff_hash','signoff_status','signoff_state'].forEach(function(key){
          if(res[key]!=null)target[key]=res[key];
        });
      });
    }
    renderReviewRiskProfileCard();
    showAppSuccess('Risikoprofil signiert.');
  }catch(e){
    showAppError(parseApiError(e,'Signatur konnte nicht erfasst werden.'));
  }finally{
    if(btn){btn.disabled=false;btn.textContent=restore||'Signatur erfassen';}
  }
}
function buildDemoReviewState(){
  var baseDate=new Date().toISOString().slice(0,10);
  var personaName=currentPersona?((currentPersona.first_name||currentPersona.name||'Kunde')):'Kunde';
  return {
    triggers:[
      {id:'demo-trigger-review',trigger_type:'Zeit',trigger_name:'Jahres-Review',frequency:'12 Monate',status:'Aktiv',next_due_at:baseDate},
      {id:'demo-trigger-drift',trigger_type:'Markt',trigger_name:'Aktienquote-Drift',threshold_bps:500,status:'Aktiv',triggered_notes:'Demo-Modus – keine Live-Bewertung'},
      {id:'demo-trigger-event',trigger_type:'Ereignis',trigger_name:'Lebensevent / Zieländerung',status:'Aktiv',next_due_at:null}
    ],
    logs:[
      {id:'demo-log-1',title:'Demo-Review für '+personaName,entry_date:baseDate,decision:'Keine Transaktion',description:'Demo-Modus: Review- und Governance-Daten werden nicht persistent gespeichert.',entry_type:'Sonstiges',status:'Empfohlen'}
    ],
    allocation:strategyState.allocation||null,
    recommendation:strategyState.recommendation||null,
    conflicts:[],
    suitability:[],
    documents:[
      {id:'demo-doc-1',document_type:'Anlagestrategie',title:'Anlagestrategie (Demo)',status:'Entwurf',signed_by_advisor:0}
    ]
  };
}
function renderDemoReviewUI(){
  currentReviewState=buildDemoReviewState();
  renderReviewState(currentReviewState);
}
async function refreshReviewUI(mid){
  if(!mid||isDemoMandateId(mid)){
    renderDemoReviewUI();
    normalizeVisibleMojibake(document.getElementById('page-rv')||document.body);
    return;
  }
  try{
    await API.fetch('/mandates/'+mid+'/triggers/system-refresh',{method:'POST'}).catch(function(e){
      console.warn('refreshSystemReviewTriggers:',e);
      return null;
    });
    var results=await Promise.allSettled([
      API.get('/mandates/'+mid+'/triggers'),
      API.get('/mandates/'+mid+'/advisory-log'),
      API.get('/mandates/'+mid+'/documents'),
      API.get('/mandates/'+mid+'/conflict-disclosures').catch(function(){return API.get('/mandates/'+mid+'/conflicts');}),
      API.get('/mandates/'+mid+'/suitability-checks').catch(function(){return [];}),
      API.get('/mandates/'+mid+'/target-allocation/current/payload').catch(function(){return null;}),
      API.get('/mandates/'+mid+'/recommendations/current/payload').catch(function(){return null;}),
      loadCurrentRiskAssessment(mid,false).catch(function(){return null;})
    ]);
    if(String(mid)!==String(getActiveMandateId()||'')){
      console.warn('stale review payload ignored', {requested:mid, active:getActiveMandateId()});
      return;
    }
    if(results[5].status==='fulfilled'&&results[5].value&&!strategyState.dirty)strategyState.allocation=results[5].value;
    if(results[6].status==='fulfilled'&&results[6].value&&!strategyState.dirty)strategyState.recommendation=results[6].value;
    else if(results[5].status==='fulfilled'&&results[5].value&&!strategyState.dirty)strategyState.recommendation=null;
    currentReviewState={
      triggers:results[0].status==='fulfilled'&&Array.isArray(results[0].value)?results[0].value:[],
      logs:results[1].status==='fulfilled'&&Array.isArray(results[1].value)?results[1].value:[],
      documents:results[2].status==='fulfilled'&&Array.isArray(results[2].value)?results[2].value:[],
      // DOKUMENTARCHIV-01: ein fehlgeschlagener /documents-Request darf NICHT wie
      // "Mandat hat 0 Dokumente" aussehen -- das Flag unterscheidet beide Faelle fuer
      // renderStammdatenDocumentArchive().
      documentsLoadFailed:results[2].status!=='fulfilled',
      conflicts:results[3].status==='fulfilled'&&Array.isArray(results[3].value)?results[3].value:[],
      suitability:results[4].status==='fulfilled'&&Array.isArray(results[4].value)?results[4].value:[],
      allocation:results[5].status==='fulfilled'?results[5].value:null,
      recommendation:results[6].status==='fulfilled'?results[6].value:null
    };
    renderReviewState(currentReviewState);
    normalizeVisibleMojibake(document.getElementById('page-rv')||document.body);
  }catch(e){
    console.warn('refreshReviewUI:',e);
  }
}
function buildTriggerPayload(){
  var rawType=getInputValue('nt-type')||'Zeitbasiert';
  var triggerName=getInputValue('nt-name').trim();
  var rawThreshold=getInputValue('nt-threshold').trim();
  var triggerType=rawType==='Zeitbasiert'?'Zeit':(rawType==='Bandbreite / Drift'?'Markt':'Ereignis');
  var payload={trigger_type:triggerType,trigger_name:triggerName,threshold_bps:null,frequency:null,next_due_at:null};
  if(triggerType==='Zeit'){
    var months=12;
    if(/quartal/i.test(triggerName))months=3;
    var match=rawThreshold.match(/(\d+)/);
    if(match)months=Math.max(1,parseInt(match[1],10)||months);
    payload.frequency=months<=1?'monatlich':(months<=3?'quartalsweise':(months<=6?'halbjährlich':'jährlich'));
    var due=new Date();
    due.setMonth(due.getMonth()+months);
    payload.next_due_at=due.toISOString().slice(0,10);
  } else if(triggerType==='Markt'){
    var pct=parseFloat(rawThreshold.replace(',', '.').replace(/[^\d.-]/g,''));
    payload.threshold_bps=isFinite(pct)?Math.round(Math.abs(pct)*100):500;
  } else {
    payload.frequency='bei Ereignis';
  }
  return payload;
}
async function saveReviewTrigger(){
  var btn=document.getElementById('btn-nt-save');
  var mid=getActiveMandateId();
  var payload=buildTriggerPayload();
  if(!payload.trigger_name){showModalFeedback('nt-error',btn,'Bitte Bezeichnung eingeben.',true);return;}
  if(btn){btn.disabled=true;btn.textContent='Aktivieren...';}
  if(mid&&!isDemoMandateId(mid)){
    try{
      await API.post('/mandates/'+mid+'/triggers',payload);
      showModalFeedback('nt-error',btn,'✓ Trigger angelegt',false);
      await refreshReviewUI(mid);
      try{showAppSuccess('Trigger «'+(payload.trigger_name||'Review')+'» aktiv',{title:'Review-Trigger angelegt'});}catch(noticeErr){}
      setTimeout(function(){cm('m-nt');},500);
    }catch(e){
      var trErr='Fehler: '+(e.detail||e.message||'?');
      showModalFeedback('nt-error',btn,trErr,true);
      try{showAppError(trErr,{title:'Trigger nicht angelegt'});}catch(noticeErr){}
    }
  } else {
    currentReviewState.triggers=[Object.assign({id:'demo-trigger-'+Date.now(),status:'Aktiv'},payload)].concat(currentReviewState.triggers||[]);
    renderReviewState(currentReviewState);
    showModalFeedback('nt-error',btn,'✓ Demo-Modus: Trigger ergänzt',false);
    setTimeout(function(){cm('m-nt');},700);
  }
}
// 2026-08-05 (User-Direktive, E-Signing): signDocumentAsAdvisor() setzte
// bisher nur signed_by_advisor=true per API-Call -- keine echte Unterschrift
// wurde je erfasst, jeder authentifizierte Advisor-User konnte das fuer
// JEDES Dokument toggeln. Client-Signierung hatte ueberhaupt keine UI.
// Ersetzt durch eine Canvas-Signatur-Erfassung (m-esign-Modal), die ein
// echtes Signatur-Bild + Namen an das Backend schickt (services/review.py::
// sign_document, ContractDocumentSign verlangt signature_image+signer_name).
var esignState={docId:null,role:null,drawing:false,hasDrawn:false,lastX:0,lastY:0};

function _esignCanvasCtx(){
  var canvas=document.getElementById('esign-canvas');
  return canvas?canvas.getContext('2d'):null;
}
function clearEsignCanvas(){
  var canvas=document.getElementById('esign-canvas');
  var ctx=_esignCanvasCtx();
  if(!canvas||!ctx)return;
  ctx.clearRect(0,0,canvas.width,canvas.height);
  esignState.hasDrawn=false;
}
function _esignCanvasPoint(canvas,ev){
  var rect=canvas.getBoundingClientRect();
  var clientX=(ev.touches&&ev.touches[0])?ev.touches[0].clientX:ev.clientX;
  var clientY=(ev.touches&&ev.touches[0])?ev.touches[0].clientY:ev.clientY;
  return {
    x:(clientX-rect.left)*(canvas.width/rect.width),
    y:(clientY-rect.top)*(canvas.height/rect.height)
  };
}
function initEsignCanvas(){
  var canvas=document.getElementById('esign-canvas');
  var ctx=_esignCanvasCtx();
  if(!canvas||!ctx||canvas.dataset.esignBound==='1')return;
  canvas.dataset.esignBound='1';
  ctx.lineWidth=2;
  ctx.lineCap='round';
  ctx.strokeStyle='#1a1a2e';
  function start(ev){
    ev.preventDefault();
    var p=_esignCanvasPoint(canvas,ev);
    esignState.drawing=true;
    esignState.lastX=p.x;esignState.lastY=p.y;
  }
  function move(ev){
    if(!esignState.drawing)return;
    ev.preventDefault();
    var p=_esignCanvasPoint(canvas,ev);
    ctx.beginPath();
    ctx.moveTo(esignState.lastX,esignState.lastY);
    ctx.lineTo(p.x,p.y);
    ctx.stroke();
    esignState.lastX=p.x;esignState.lastY=p.y;
    esignState.hasDrawn=true;
  }
  function end(ev){
    if(ev)ev.preventDefault();
    esignState.drawing=false;
  }
  canvas.addEventListener('mousedown',start);
  canvas.addEventListener('mousemove',move);
  window.addEventListener('mouseup',end);
  canvas.addEventListener('touchstart',start,{passive:false});
  canvas.addEventListener('touchmove',move,{passive:false});
  canvas.addEventListener('touchend',end,{passive:false});
}
function openSignatureModal(docId,role){
  if(!docId||(role!=='advisor'&&role!=='client'))return;
  esignState.docId=docId;
  esignState.role=role;
  var label=document.getElementById('esign-signer-role-label');
  var nameInput=document.getElementById('esign-signer-name');
  var errEl=document.getElementById('esign-error');
  if(label)label.textContent=role==='advisor'?'Berater':'Kunde';
  if(nameInput){
    if(role==='advisor'){
      nameInput.value=(typeof currentUser!=='undefined'&&currentUser)?(currentUser.full_name||currentUser.username||''):'';
    } else {
      nameInput.value=(typeof currentPersona!=='undefined'&&currentPersona)?((currentPersona.first_name||currentPersona.name||'')+' '+(currentPersona.last_name||'')).trim():'';
    }
  }
  if(errEl){errEl.style.display='none';errEl.textContent='';}
  om('m-esign');
  setTimeout(function(){
    initEsignCanvas();
    clearEsignCanvas();
  },0);
}
async function submitEsignSignature(){
  var errEl=document.getElementById('esign-error');
  var nameInput=document.getElementById('esign-signer-name');
  var canvas=document.getElementById('esign-canvas');
  function showErr(msg){
    if(errEl){errEl.textContent=msg;errEl.style.display='block';}
  }
  var name=(nameInput&&nameInput.value||'').trim();
  if(!name){showErr('Bitte den Namen des Unterzeichners eingeben.');return;}
  if(!esignState.hasDrawn){showErr('Bitte zuerst unterschreiben.');return;}
  if(!esignState.docId){showErr('Kein Dokument ausgewählt.');return;}
  var dataUri=canvas.toDataURL('image/png');
  var mid=getActiveMandateId();
  var payload={signer_name:name,signature_image:dataUri};
  payload[esignState.role==='advisor'?'signed_by_advisor':'signed_by_client']=true;
  var docId=esignState.docId;
  if(mid&&!isDemoMandateId(mid)){
    try{
      await API.post('/mandates/'+mid+'/documents/'+docId+'/sign',payload);
      cm('m-esign');
      await refreshReviewUI(mid);
    }catch(e){
      console.error('submitEsignSignature:',e);
      showErr(releaseGateMessage(e)||'Signatur konnte nicht gespeichert werden. Bitte erneut versuchen.');
    }
  } else {
    var flagField=esignState.role==='advisor'?'signed_by_advisor':'signed_by_client';
    currentReviewState.documents=(currentReviewState.documents||[]).map(function(doc){
      if(String(doc.id||'')!==String(docId||''))return doc;
      var updated={};
      updated[flagField]=1;
      updated['signature_'+esignState.role+'_signer_name']=name;
      var bothSigned=(esignState.role==='advisor'?1:Number(doc.signed_by_client||0))&&(esignState.role==='client'?1:Number(doc.signed_by_advisor||0));
      updated.status=bothSigned?'Unterzeichnet':'Teilweise unterzeichnet';
      return Object.assign({},doc,updated);
    });
    cm('m-esign');
    renderReviewState(currentReviewState);
  }
}
function signDocumentAsAdvisor(docId){openSignatureModal(docId,'advisor');}
function signDocumentAsClient(docId){openSignatureModal(docId,'client');}
async function documentDecisionTemplate(){
  var ed=document.getElementById('m-ed');
  var triggerId=ed?ed.dataset.triggerId||'':'';
  var meta=getDecisionChoiceMeta(currentDecisionChoice);
  // ADVISORY-LOG-FINMA-FIELDS: vorher ging der Vorlagentext direkt als
  // (unvollstaendiger -> 422) Protokolleintrag raus. Gespraechsinhalt,
  // Zeitpunkt, Dauer, Kanal und Kostenangabe sind aus der Vorlage nicht
  // ableitbar -> Protokollformular vorbefuellt oeffnen; der Trigger wird erst
  // NACH erfolgreichem Speichern aufgeloest (saveAdvisoryLogEntry).
  cm('m-ed');
  openAdvisoryLogModalPrefilled(buildDecisionTemplateAdvisoryLogPrefill(meta,triggerId||null));
}

function normalizeHouseholdValue(value){
  if(value==='Single')return 'Einzelperson';
  if(value==='Couple')return 'Paar';
  if(value==='Family')return 'Familie';
  return value||'Einzelperson';
}
function syncStammdatenPartnerSection(){
  var wrap=document.getElementById('es-partner-wrap');
  var household=(document.getElementById('es-household')||{value:'Einzelperson'}).value||'Einzelperson';
  var visible=household==='Paar'||household==='Familie';
  if(wrap)wrap.style.display=visible?'':'none';
  syncStammdatenCivilWarning();
  syncStammdatenSuggestedHorizon(false);
}
function syncStammdatenCivilWarning(){
  var warning=document.getElementById('es-civil-warning');
  if(!warning)return;
  var household=(document.getElementById('es-household')||{value:'Einzelperson'}).value||'Einzelperson';
  var civil=(document.getElementById('es-civil')||{value:''}).value||'';
  warning.style.display=(household==='Paar'&&civil==='Ledig')?'':'none';
}
function ensureStammdatenPartnerFields(){
  if(document.getElementById('es-partner-wrap')){
    syncStammdatenPartnerSection();
    return;
  }
  var householdField=document.getElementById('es-household');
  var professionField=document.getElementById('es-profession');
  if(!householdField||!professionField)return;
  var professionRow=professionField.closest('.frow');
  if(!professionRow||!professionRow.parentNode)return;
  var wrap=document.createElement('div');
  wrap.id='es-partner-wrap';
  wrap.style.display='none';
  wrap.innerHTML=
    '<div style="margin:2px 0 10px;padding:10px 12px;background:var(--bg);border:1px solid var(--b1);border-radius:var(--r2)">'+
      '<div style="font-size:12px;font-weight:600;letter-spacing:0.08em;text-transform:uppercase;color:var(--n5);margin-bottom:8px">Zweitperson / Ehepartner</div>'+
      '<div style="font-size:12px;color:var(--n5);line-height:1.6;margin-bottom:10px">Diese Angaben werden im Haushaltsbild, in den Gesprächsunterlagen und in der gemeinsamen Mandatsbetrachtung mitgeführt.</div>'+
      '<div class="frow"><div class="fg"><label class="fl">Anrede</label><select class="fsel" id="es-partner-salutation"><option value="">—</option><option value="Frau">Frau</option><option value="Herr">Herr</option><option value="Divers">Divers</option></select></div><div class="fg"><label class="fl">Geburtsdatum</label><input class="fi" id="es-partner-dob" type="date"></div></div>'+
      '<div class="frow"><div class="fg"><label class="fl">Vorname</label><input class="fi" id="es-partner-firstname" placeholder="z.B. Sandra"></div><div class="fg"><label class="fl">Nachname</label><input class="fi" id="es-partner-lastname" placeholder="z.B. Weber"></div></div>'+
      '<div class="frow"><div class="fg"><label class="fl">Beruf</label><input class="fi" id="es-partner-profession" placeholder="z.B. Beraterin"></div><div class="fg"><label class="fl">Hinweis</label><div style="font-size:12px;color:var(--n5);padding:9px 0">Wird nur angezeigt, wenn Haushalt = Paar oder Familie.</div></div></div>'+
    '</div>';
  professionRow.insertAdjacentElement('afterend',wrap);
  syncStammdatenPartnerSection();
}
function deriveSuggestedMandateHorizonFromModal(){
  var household=(document.getElementById('es-household')||{value:'Einzelperson'}).value||'Einzelperson';
  return deriveSuggestedMandateHorizonFromSource({
    salutation:(document.getElementById('es-salutation')||{value:''}).value||'',
    date_of_birth:(document.getElementById('es-dob')||{value:''}).value||'',
    household_type:household,
    partner_salutation:(document.getElementById('es-partner-salutation')||{value:''}).value||'',
    partner_date_of_birth:(document.getElementById('es-partner-dob')||{value:''}).value||''
  });
}
function updateStammdatenHorizonHint(suggestion){
  var hint=document.getElementById('es-horizon-hint');
  if(!hint)return;
  if(!suggestion){
    hint.textContent='Der Mandatshorizont dient als gesprächsnaher Leitwert für Risiko- und Strategieableitung und ergänzt die Zielhorizonte.';
    return;
  }
  hint.textContent='Standard aus Stammdaten: heute bis '+suggestion.basis+'. Manuell anpassbar.';
}
function stampStammdatenHorizonAutoState(startField,endField,suggestion){
  if(startField&&suggestion)startField.dataset.autoValue=suggestion.start||'';
  if(endField&&suggestion)endField.dataset.autoValue=suggestion.end||'';
}
function canAutoUpdateStammdatenHorizonField(field){
  if(!field)return false;
  if(!field.value)return true;
  return String(field.value||'')===String(field.dataset.autoValue||'');
}
function syncStammdatenSuggestedHorizon(force){
  var startField=document.getElementById('es-horizon-start');
  var endField=document.getElementById('es-horizon-end');
  var suggestion=deriveSuggestedMandateHorizonFromModal();
  updateStammdatenHorizonHint(suggestion);
  if(!startField||!endField||!suggestion)return;
  if(force||canAutoUpdateStammdatenHorizonField(startField))startField.value=suggestion.start||'';
  if(force||canAutoUpdateStammdatenHorizonField(endField))endField.value=suggestion.end||'';
  stampStammdatenHorizonAutoState(startField,endField,suggestion);
}
function wireStammdatenHorizonAutofill(){
  var triggerIds=['es-salutation','es-dob','es-partner-salutation','es-partner-dob'];
  triggerIds.forEach(function(id){
    var el=document.getElementById(id);
    if(!el||el.dataset.horizonBound==='1')return;
    el.dataset.horizonBound='1';
    el.onchange=syncStammdatenSuggestedHorizon.bind(null,false);
    if(el.tagName==='INPUT')el.oninput=syncStammdatenSuggestedHorizon.bind(null,false);
  });
  ['es-horizon-start','es-horizon-end'].forEach(function(id){
    var el=document.getElementById(id);
    if(!el||el.dataset.horizonManualBound==='1')return;
    el.dataset.horizonManualBound='1';
    var markManual=function(){ el.dataset.autoValue='__manual__'; };
    el.oninput=markManual;
    el.onchange=markManual;
  });
}
function calculateAgeFromBirthdate(value){
  var parsed=parseGoalDateForRisk(value);
  if(!parsed)return null;
  var today=new Date();
  var age=today.getFullYear()-parsed.getFullYear();
  var hasBirthday=(today.getMonth()>parsed.getMonth())||(today.getMonth()===parsed.getMonth()&&today.getDate()>=parsed.getDate());
  return hasBirthday?age:(age-1);
}
// VOLLSTAENDIG-01: "Stammdaten vollständig" war bisher ein statischer Text,
// nie aus dem geladenen Klienten berechnet -- ein Klient mit leerem Geburtsdatum/
// Kanton/Zivilstand/Partnerdaten zeigte trotzdem unconditional "vollständig" an.
// Bewusst NICHT ueberstreng: investment_horizon_start/-end bleiben aussen vor,
// da dafuer an anderer Stelle eine Herleitungs-Fallback existiert (bestaetigt in
// einem frueheren Audit) und ein fehlender Horizont hier keine echte Luecke ist.
function computeStammdatenCompleteness(){
  var p=currentPersona;
  if(!p)return {complete:false,missing:['Klientendaten']};
  var missing=[];
  if(!p.date_of_birth)missing.push('Geburtsdatum');
  if(!(p.canton||p.region))missing.push('Kanton');
  if(!p.civil_status)missing.push('Zivilstand');
  var hh=normalizeHouseholdValue(p.household_type||p.household||'Einzelperson');
  if(!hh)missing.push('Haushaltstyp');
  if(hh==='Paar'||hh==='Familie'){
    if(!p.partner_first_name||!p.partner_last_name)missing.push('Partnername');
  }
  return {complete:missing.length===0,missing:missing};
}
function updateStammdatenCompletenessLabel(){
  var el=document.getElementById('sd-completeness-label');
  if(!el)return;
  var result=computeStammdatenCompleteness();
  if(result.complete){
    el.textContent='Stammdaten vollständig';
  }else{
    var verb=result.missing.length===1?'fehlt':'fehlen';
    el.textContent='Stammdaten unvollständig — '+result.missing.join(', ')+' '+verb;
  }
  // UX-CH-02: Vollstaendigkeit aendert sich beim Laden/Speichern -> Schrittanzeige nachziehen.
  if(typeof renderStepStates==='function')renderStepStates();
}
function renderHouseholdGridFromCurrentPersona(){
  var hg=document.getElementById('hh-grid');
  updateStammdatenCompletenessLabel();
  if(!hg)return;
  var p=currentPersona;
  // Mandanten-Trennung: ohne aktiven Klienten/Persona NICHT das (statische)
  // Demo-HTML stehen lassen, sondern neutral leeren.
  if(!p){hg.innerHTML='<div style="font-size:12px;color:var(--n4);padding:6px 0">Kein Klient geladen.</div>';return;}
  var firstName=p.first_name||(p.name?p.name.split(' ')[0]:'');
  var lastName=p.last_name||(p.name?p.name.split(' ').slice(1).join(' '):'');
  var fullName=((firstName+' '+lastName).trim()||p.name||'—').trim();
  var age=p.age||calculateAgeFromBirthdate(p.date_of_birth);
  var mainPerson=age?(fullName+', '+age+' J.'):fullName;
  var partnerName=((String(p.partner_first_name||'').trim()+' '+String(p.partner_last_name||'').trim()).trim()||'—').trim();
  var partnerAge=calculateAgeFromBirthdate(p.partner_date_of_birth);
  var partnerPerson=partnerName!=='—'?(partnerAge?(partnerName+', '+partnerAge+' J.'):partnerName):'—';
  var residence=p.region||p.canton||p.country_of_residence||'—';
  var household=normalizeHouseholdValue(p.household_type||p.household||'Einzelperson');
  var profession=p.profession||'—';
  var partnerProfession=p.partner_profession||'—';
  var mandateType=(currentMandateData&&currentMandateData.mandate_type)||p.mandate_type||p.personaType||'—';
  var horizonRange=currentMandateHorizonRange();
  var horizonText=horizonRange&&horizonRange.label?(horizonRange.label+(horizonRange.years?(' ('+horizonRange.years+' J.)'):'')):(p.horizon?(String(p.horizon)+' Jahre'):'—');
  var horizonWindow=horizonRange&&horizonRange.basis?horizonRange.basis:((p.investment_horizon_start||p.horizon_start||p.investment_horizon_end||p.horizon_end)?'Manuell definiert':'—');
  var aux1=p.advisoryStyle||p.language||'—';
  var aux2=p.event||'—';
  var civilStatus=p.civil_status||'—';
  var baseEntries=
    '<div><div class="psk">Hauptperson</div><div class="psv">'+escapeHtml(mainPerson)+'</div></div>'+
    '<div><div class="psk">Haushalt</div><div class="psv">'+escapeHtml(household)+'</div></div>';
  var partnerEntries=(household==='Paar'||household==='Familie'||partnerName!=='—')
    ?'<div><div class="psk">Partner/in</div><div class="psv">'+escapeHtml(partnerPerson)+'</div></div>'+
      '<div><div class="psk">Beruf Partner/in</div><div class="psv">'+escapeHtml(partnerProfession)+'</div></div>'
    :'';
  hg.innerHTML=
    baseEntries+
    partnerEntries+
    '<div><div class="psk">Beruf</div><div class="psv">'+escapeHtml(profession)+'</div></div>'+
    '<div><div class="psk">Wohnsitz</div><div class="psv">'+escapeHtml(residence)+'</div></div>'+
    '<div><div class="psk">Zivilstand</div><div class="psv">'+escapeHtml(civilStatus)+'</div></div>'+
    '<div><div class="psk">Anlagehorizont</div><div class="psv">'+escapeHtml(horizonText)+'</div></div>'+
    '<div><div class="psk">Horizont-Basis</div><div class="psv">'+escapeHtml(horizonWindow)+'</div></div>'+
    '<div><div class="psk">Mandat</div><div class="psv">'+escapeHtml(mandateType)+'</div></div>'+
    '<div><div class="psk">Sprache / Stil</div><div class="psv">'+escapeHtml(aux1)+'</div></div>'+
    '<div><div class="psk">Hinweis</div><div class="psv">'+escapeHtml(aux2)+'</div></div>';
}
function updateStammdatenHeader(firstName,lastName,household,canton,isDemo){
  var ph=document.querySelector('#page-sd .ph-s');
  var parts=[firstName+' '+lastName];
  if(household)parts.push(household);
  if(canton)parts.push(canton);
  if(isDemo)parts.push('(Demo)');
  if(ph)ph.textContent=parts.join(' · ');
  document.title='Ares · '+firstName+' '+lastName;
  var activeName=document.querySelector('.client.active .client-n');
  if(activeName)activeName.textContent=firstName+' '+lastName;
}
// F5: Defense-in-depth-Validierung fuer Geburtsdatum/Kanton im Stammdaten-
// Modal (ergaenzt einen parallel laufenden Backend-Validator, ersetzt ihn
// nicht). Liste der 26 offiziellen Schweizer Kantonskuerzel.
var SWISS_CANTON_CODES=['ZH','BE','LU','UR','SZ','OW','NW','GL','ZG','FR','SO','BS','BL','SH','AR','AI','SG','GR','AG','TG','TI','VD','VS','NE','GE','JU'];
async function saveClientData(){
  ensureStammdatenPartnerFields();
  var salutation=(document.getElementById('es-salutation')||{value:''}).value||null;
  var fn=(document.getElementById('es-firstname')||{value:''}).value.trim();
  var ln=(document.getElementById('es-lastname')||{value:''}).value.trim();
  var dob=(document.getElementById('es-dob')||{value:''}).value||null;
  var can=(document.getElementById('es-canton')||{value:''}).value.trim()||null;
  if(can)can=can.toUpperCase();
  var horizonStart=(document.getElementById('es-horizon-start')||{value:''}).value||null;
  var horizonEnd=(document.getElementById('es-horizon-end')||{value:''}).value||null;
  var hh=(document.getElementById('es-household')||{value:'Einzelperson'}).value||'Einzelperson';
  var lang=(document.getElementById('es-lang')||{value:'DE'}).value||'DE';
  var civil=(document.getElementById('es-civil')||{value:''}).value||null;
  var prof=(document.getElementById('es-profession')||{value:''}).value.trim()||null;
  var employer=(document.getElementById('es-employer')||{value:''}).value.trim()||null;
  var partnerVisible=(hh==='Paar'||hh==='Familie');
  var partnerSalutation=partnerVisible?((document.getElementById('es-partner-salutation')||{value:''}).value||null):null;
  var partnerFirstName=partnerVisible?((document.getElementById('es-partner-firstname')||{value:''}).value.trim()||null):null;
  var partnerLastName=partnerVisible?((document.getElementById('es-partner-lastname')||{value:''}).value.trim()||null):null;
  var partnerDob=partnerVisible?((document.getElementById('es-partner-dob')||{value:''}).value||null):null;
  var partnerProfession=partnerVisible?((document.getElementById('es-partner-profession')||{value:''}).value.trim()||null):null;
  var btn=document.getElementById('btn-es-save');
  if(!fn||!ln){showModalFeedback('es-error',btn,'Bitte Vor- und Nachname eingeben.',true);return;}
  if(dob){
    var dobCheck=new Date(dob);
    if(!isNaN(dobCheck.getTime())){
      if(dobCheck.getTime()>Date.now()){
        showModalFeedback('es-error',btn,'Geburtsdatum darf nicht in der Zukunft liegen.',true);
        return;
      }
      var dobAgeYears=(Date.now()-dobCheck.getTime())/(365.2425*24*3600*1000);
      if(dobAgeYears>120){
        showModalFeedback('es-error',btn,'Geburtsdatum ist unplausibel (Alter über 120 Jahre).',true);
        return;
      }
    }
  }
  if(can&&SWISS_CANTON_CODES.indexOf(can)===-1){
    showModalFeedback('es-error',btn,'Kanton "'+can+'" ist kein gültiges Schweizer Kantonskürzel.',true);
    return;
  }
  if(can)setInputValue('es-canton',can);
  // H-167 R2: unberuehrter Horizont-Vorschlag wird nicht gespeichert.
  var cp=currentPersona||{},hs=document.getElementById('es-horizon-start'),he=document.getElementById('es-horizon-end');
  if(hs&&!cp.investment_horizon_start&&horizonStart===(hs.dataset.autoValue||null))horizonStart=null;
  if(he&&!cp.investment_horizon_end&&horizonEnd===(he.dataset.autoValue||null))horizonEnd=null;
  if(horizonStart&&horizonEnd&&horizonEnd<horizonStart){showModalFeedback('es-error',btn,'Enddatum des Anlagehorizonts muss nach dem Start liegen.',true);return;}
  if((hh==='Paar'||hh==='Familie')&&(!partnerFirstName||!partnerLastName)){
    showModalFeedback('es-error',btn,'Bitte Vorname und Nachname der Partnerperson erfassen.',true);
    return;
  }
  if(partnerVisible&&((partnerFirstName&&!partnerLastName)||(!partnerFirstName&&partnerLastName))){
    showModalFeedback('es-error',btn,'Bitte Partner-Vorname und -Nachname gemeinsam erfassen oder beide leer lassen.',true);
    return;
  }
  var cid=getActiveClientId();
  if(btn){btn._origText='Speichern';btn.disabled=true;btn.textContent='Speichern...';}
  var payload={
    salutation:salutation,
    first_name:fn,last_name:ln,date_of_birth:dob,
    investment_horizon_start:horizonStart,investment_horizon_end:horizonEnd,
    canton:can,household_type:hh,language:lang,civil_status:civil,profession:prof,employer:employer,
    partner_salutation:partnerSalutation,
    partner_first_name:partnerFirstName,
    partner_last_name:partnerLastName,
    partner_date_of_birth:partnerDob,
    partner_profession:partnerProfession
  };
  if(cid&&!isDemoClientId(cid)){
    try{
      await API.put('/clients/'+cid,payload);
      showModalFeedback('es-error',btn,'✓ Gespeichert',false);
      updateStammdatenHeader(fn,ln,hh,can,false);
      if(currentPersona){
        currentPersona.salutation=salutation;
        currentPersona.first_name=fn;
        currentPersona.last_name=ln;
        currentPersona.name=fn+' '+ln;
        currentPersona.date_of_birth=dob;
        currentPersona.investment_horizon_start=horizonStart;
        currentPersona.investment_horizon_end=horizonEnd;
        currentPersona.canton=can;
        currentPersona.household_type=hh;
        currentPersona.household=hh;
        currentPersona.language=lang;
        currentPersona.civil_status=civil;
        currentPersona.profession=prof;
        currentPersona.employer=employer;
        currentPersona.partner_salutation=partnerSalutation;
        currentPersona.partner_first_name=partnerFirstName;
        currentPersona.partner_last_name=partnerLastName;
        currentPersona.partner_date_of_birth=partnerDob;
        currentPersona.partner_profession=partnerProfession;
        if(can)currentPersona.region=can;
      }
      var clientEntry=liveClients.find(function(c){return c.id===cid;});
      if(clientEntry){
        clientEntry.salutation=salutation;
        clientEntry.first_name=fn;
        clientEntry.last_name=ln;
        clientEntry.investment_horizon_start=horizonStart;
        clientEntry.investment_horizon_end=horizonEnd;
        clientEntry.canton=can;
        clientEntry.household_type=hh;
        clientEntry.language=lang;
        clientEntry.civil_status=civil;
        clientEntry.profession=prof;
        clientEntry.employer=employer;
        clientEntry.partner_salutation=partnerSalutation;
        clientEntry.partner_first_name=partnerFirstName;
        clientEntry.partner_last_name=partnerLastName;
        clientEntry.partner_date_of_birth=partnerDob;
        clientEntry.partner_profession=partnerProfession;
      }
      renderHouseholdGridFromCurrentPersona();
      applyGoalDerivedRiskHorizon(true);
      // E2E3-05/06: "veraltet" nur nach dem Serverstatus (Payload/freshness.causes), keine lokale
      // Annahme "Anlagehorizont angepasst" -- Beruf/Notizen lassen die Strategie gueltig.
      if(typeof aresRevalidateActiveAllocation==='function')aresRevalidateActiveAllocation();
      else markStrategyDirty('Stammdaten geändert: Strategie neu berechnen.', true);
      var sideEl=document.querySelector('.client.active[data-cid="'+cid+'"]');
      if(sideEl){
        var nEl=sideEl.querySelector('.client-n');if(nEl)nEl.textContent=fn+' '+ln;
      }
      setTimeout(function(){cm('m-es');},1500);
    }catch(e){showModalFeedback('es-error',btn,'Fehler: '+(e.detail||e.message||'?'),true);}
  } else {
    updateStammdatenHeader(fn,ln,hh,can,true);
    if(currentPersona){
      currentPersona.salutation=salutation;
      currentPersona.first_name=fn;
      currentPersona.last_name=ln;
      currentPersona.name=fn+' '+ln;
      currentPersona.date_of_birth=dob;
      currentPersona.investment_horizon_start=horizonStart;
      currentPersona.investment_horizon_end=horizonEnd;
      currentPersona.canton=can;
      currentPersona.household_type=hh;
      currentPersona.household=hh;
      currentPersona.language=lang;
      currentPersona.civil_status=civil;
      currentPersona.profession=prof;
      currentPersona.employer=employer;
      currentPersona.partner_salutation=partnerSalutation;
      currentPersona.partner_first_name=partnerFirstName;
      currentPersona.partner_last_name=partnerLastName;
      currentPersona.partner_date_of_birth=partnerDob;
      currentPersona.partner_profession=partnerProfession;
      if(can)currentPersona.region=can;
    }
    renderHouseholdGridFromCurrentPersona();
    applyGoalDerivedRiskHorizon(true);
    markStrategyDirty('Anlagehorizont angepasst: Strategie neu berechnen.', true);
    showModalFeedback('es-error',btn,'✓ Demo-Modus aktualisiert',false);
    setTimeout(function(){cm('m-es');},1200);
  }
}
function openStammdatenModal(){
  ensureStammdatenPartnerFields();
  var householdField=document.getElementById('es-household');
  if(householdField)householdField.onchange=syncStammdatenPartnerSection;
  var civilField=document.getElementById('es-civil');
  if(civilField)civilField.onchange=syncStammdatenCivilWarning;
  if(currentPersona){
    var p=currentPersona;
    setInputValue('es-salutation',p.salutation||'');
    setInputValue('es-firstname',p.first_name||(p.name?p.name.split(' ')[0]:''));
    setInputValue('es-lastname', p.last_name||(p.name?p.name.split(' ').slice(1).join(' '):''));
    setInputValue('es-dob',      p.date_of_birth||'');
    setInputValue('es-horizon-start',p.investment_horizon_start||p.horizon_start||'');
    setInputValue('es-horizon-end',p.investment_horizon_end||p.horizon_end||'');
    setInputValue('es-canton',   p.canton||'');
    setInputValue('es-household',normalizeHouseholdValue(p.household_type||p.household));
    setInputValue('es-lang',     p.language||'DE');
    setInputValue('es-civil',    p.civil_status||'');
    setInputValue('es-profession',p.profession||'');
    setInputValue('es-employer', p.employer||'');
    setInputValue('es-partner-salutation',p.partner_salutation||'');
    setInputValue('es-partner-firstname',p.partner_first_name||'');
    setInputValue('es-partner-lastname',p.partner_last_name||'');
    setInputValue('es-partner-dob',p.partner_date_of_birth||'');
    setInputValue('es-partner-profession',p.partner_profession||'');
  } else {
    ['es-salutation','es-firstname','es-lastname','es-dob','es-horizon-start','es-horizon-end','es-canton','es-lang','es-civil','es-profession','es-employer','es-partner-salutation','es-partner-firstname','es-partner-lastname','es-partner-dob','es-partner-profession'].forEach(function(id){
      setInputValue(id,'');
    });
    setInputValue('es-household','Einzelperson');
  }
  wireStammdatenHorizonAutofill();
  var suggestion=deriveSuggestedMandateHorizonFromModal();
  var startField=document.getElementById('es-horizon-start');
  var endField=document.getElementById('es-horizon-end');
  if(startField&&endField){
    startField.dataset.autoValue=suggestion&&suggestion.start?suggestion.start:'';
    endField.dataset.autoValue=suggestion&&suggestion.end?suggestion.end:'';
    if(!startField.value&&suggestion&&suggestion.start)startField.value=suggestion.start;
    if(!endField.value&&suggestion&&suggestion.end)endField.value=suggestion.end;
  }
  updateStammdatenHorizonHint(suggestion);
  syncStammdatenPartnerSection();
  var e=document.getElementById('es-error');if(e)e.style.display='none';
  om('m-es');
}