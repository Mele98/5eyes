/**
 * Wiederherstellungsschlüssel (K-05) und Wiederherstellung aus einer Sicherung
 * (K-06) -- Administration > Datenbank & Wartung.
 *
 * Eigenes Modul neben dem Monolithen (Monolith-Budget, Toleranz 0); hängt sich
 * beim DOMContentLoaded selbst in den Bereich ``sec-db`` ein und lädt den Stand,
 * sobald der Bereich sichtbar wird. Texte und Status kommen vom Server
 * (GET /admin/system/recovery-key/status, POST /admin/system/recovery-key/export,
 * GET /admin/system/db/restore/status, POST /admin/system/db/restore[/cancel]).
 * Die Wiederherstellung wird nur geprüft und vorbereitet; eingespielt wird sie
 * beim nächsten Start von Ares (der bisherige Stand bleibt als Sicherheitskopie).
 * Solange eine Wiederherstellung vorbereitet ist, nimmt der Server keine Änderungen
 * an (409); das Modul zeigt dann ein dauerhaftes Banner mit Abbrechen-Schaltfläche.
 * Die Oberfläche entsteht nur über createElement/textContent (keine HTML-Senke).
 * Die Passphrase verlässt das Formular nur im Export-Aufruf und wird danach geleert.
 */
(function(){
  'use strict';

  var MIN_PASSPHRASE = 12;
  var state = {status: null, busy: false, restore: null, backups: []};

  function el(id){ return document.getElementById(id); }
  function node(tag, opts, children){
    var n = document.createElement(tag);
    opts = opts || {};
    if (opts.id) n.id = opts.id;
    if (opts.cls) n.className = opts.cls;
    if (opts.text != null) n.textContent = String(opts.text);
    if (opts.css) n.style.cssText = opts.css;
    if (opts.attrs) Object.keys(opts.attrs).forEach(function(k){ n.setAttribute(k, opts.attrs[k]); });
    (children || []).forEach(function(c){ if (c) n.appendChild(c); });
    return n;
  }
  function errorText(e, fallback){
    var d = e && e.detail;
    if (d && typeof d === 'object' && d.message) return String(d.message);
    if (typeof d === 'string' && d) return d;
    return String((e && e.message) || fallback);
  }
  function formatDate(iso){
    var d = new Date(iso);
    if (!iso || isNaN(d.getTime())) return String(iso || '');
    return new Intl.DateTimeFormat('de-CH', {dateStyle: 'medium', timeStyle: 'short'}).format(d);
  }
  function note(tone, title, text){
    return node('div', {cls: 'admin-risk-note' + (tone ? ' ' + tone : '')},
      [node('strong', {text: title}), node('span', {text: text})]);
  }
  function field(id, label, type){
    return node('label', {css: 'display:grid;gap:3px;font-size:12px;color:var(--n6)'}, [
      node('span', {text: label}),
      node('input', {id: id, cls: 'fi', attrs: {type: type, autocomplete: type === 'password' ? 'new-password' : 'off'}})
    ]);
  }
  function setMessage(id, text, bad){
    var box = el(id);
    if (!box) return;
    box.textContent = text || '';
    box.style.color = bad ? 'var(--neg)' : 'var(--n6)';
    box.style.display = text ? 'block' : 'none';
  }
  function saveTextFile(filename, content){
    var blob = new Blob([content], {type: 'application/json'});
    var a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = filename;
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(function(){ URL.revokeObjectURL(a.href); }, 1000);
  }

  // ── Wiederherstellungsschlüssel (K-05) ─────────────────────────────────
  function renderStatus(){
    var box = el('rk-status');
    if (!box) return;
    box.textContent = '';
    var s = state.status;
    var form = el('rk-form');
    if (!s) { box.appendChild(note('', 'Wiederherstellungsschlüssel', 'Stand wird geladen …')); return; }
    if (s.error) { box.appendChild(note('warn', 'Stand nicht verfügbar', s.error)); return; }
    if (!s.applicable) {
      if (form) form.style.display = 'none';
      box.appendChild(note('', 'Nicht zutreffend',
        'In dieser Betriebsart verwaltet der Betreiber die Schlüssel ausserhalb von Ares.'));
      return;
    }
    if (form) form.style.display = 'grid';
    if (s.warning) box.appendChild(note('danger', 'Handlungsbedarf', s.warning));
    else box.appendChild(note('', 'Exportiert', 'Letzter Export: ' + formatDate(s.exported_at)
      + '. Die Datei öffnet die Sicherungen dieser Installation zusammen mit der Passphrase.'));
  }
  async function loadStatus(){
    if (typeof API === 'undefined' || !el('rk-status')) return;
    try { state.status = await API.get('/admin/system/recovery-key/status'); }
    catch (e) { state.status = {error: errorText(e, 'Stand konnte nicht geladen werden.')}; }
    renderStatus();
  }
  async function exportKey(){
    if (state.busy) return;
    var pass = el('rk-pass'), repeat = el('rk-pass2'), pw = el('rk-password'), btn = el('rk-export');
    var value = pass ? String(pass.value || '') : '';
    if (value.trim().length < MIN_PASSPHRASE) {
      setMessage('rk-msg', 'Die Passphrase muss mindestens ' + MIN_PASSPHRASE + ' Zeichen lang sein.', true); return;
    }
    if (!repeat || value !== String(repeat.value || '')) {
      setMessage('rk-msg', 'Die beiden Passphrasen stimmen nicht überein.', true); return;
    }
    if (!pw || !pw.value) { setMessage('rk-msg', 'Bitte das aktuelle Anmeldepasswort eingeben.', true); return; }
    state.busy = true;
    if (btn) { btn.disabled = true; btn.textContent = 'Wird erstellt …'; }
    try {
      var r = await API.post('/admin/system/recovery-key/export', {passphrase: value, current_password: String(pw.value)});
      saveTextFile(r.filename, r.content);
      setMessage('rk-msg', 'Wiederherstellungsdatei erstellt: ' + r.filename
        + '. Bitte getrennt vom PC aufbewahren (z. B. USB-Stick im Tresor) und die Passphrase nicht zusammen mit der Datei ablegen. '
        + 'Ohne Passphrase lässt sich die Datei nicht öffnen; Ares kann sie nicht zurücksetzen.', false);
    } catch (e) {
      setMessage('rk-msg', errorText(e, 'Der Export ist fehlgeschlagen.'), true);
    } finally {
      [pass, repeat, pw].forEach(function(input){ if (input) input.value = ''; });
      state.busy = false;
      if (btn) { btn.disabled = false; btn.textContent = 'Wiederherstellungsschlüssel exportieren'; }
      await loadStatus();
    }
  }
  function buildRecoveryCard(){
    var button = node('button', {id: 'rk-export', cls: 'btn-p', text: 'Wiederherstellungsschlüssel exportieren',
      css: 'grid-column:1/-1', attrs: {type: 'button'}});
    button.addEventListener('click', exportKey);
    return node('div', {id: 'rk-card', css: 'display:grid;gap:8px;border-top:1px solid var(--b1);padding-top:12px'}, [
      node('div', {}, [
        node('div', {cls: 'admin-section-title', text: 'Wiederherstellungsschlüssel'}),
        node('div', {cls: 'admin-section-sub', text: 'Die Schlüssel dieser Installation sind an dieses Windows-Konto '
          + 'gebunden. Die Wiederherstellungsdatei macht Sicherungen auch auf einem neuen PC lesbar – geschützt durch '
          + 'eine Passphrase, die nur Sie kennen.'})
      ]),
      node('div', {id: 'rk-status', css: 'display:grid;gap:8px'}),
      node('div', {id: 'rk-form', css: 'display:none;grid-template-columns:1fr 1fr;gap:8px'}, [
        field('rk-pass', 'Passphrase (mindestens ' + MIN_PASSPHRASE + ' Zeichen)', 'password'),
        field('rk-pass2', 'Passphrase wiederholen', 'password'),
        node('div', {css: 'grid-column:1/-1'}, [field('rk-password', 'Aktuelles Anmeldepasswort', 'password')]),
        button
      ]),
      node('div', {id: 'rk-msg', css: 'display:none;font-size:12px;line-height:1.5'})
    ]);
  }

  // ── Wiederherstellung aus Sicherung (K-06) ─────────────────────────────
  var RESTORE_REASONS = {
    RESTORE_STAGED_FILE_MISMATCH: 'Die vorbereiteten Dateien waren verändert.',
    RESTORE_MARKER_INVALID: 'Die Vorbereitung war unvollständig oder verändert.',
    RESTORE_KEY_FROM_CONFIGURATION: 'Die Schlüssel dieser Installation stammen aus der Konfiguration.',
    RESTORE_KEY_STORE_NOT_CONFIGURED: 'Der geschützte Schlüsselspeicher ist nicht eingerichtet.',
    RESTORE_TARGET_NOT_A_FILE: 'Der Ort der Datenbank ist keine Datei.',
    RESTORE_APPLY_FAILED: 'Die Dateien liessen sich nicht ersetzen.'
  };
  function fileName(path){ return String(path || '').split(/[\\/]/).pop(); }
  // Solange eine Wiederherstellung vorbereitet ist, lehnt der Server jede Änderung ab
  // (409 RESTORE_STAGED_WRITES_BLOCKED): dauerhaftes Banner mit demselben Text.
  var BLOCK_CODE = 'RESTORE_STAGED_WRITES_BLOCKED';
  var BLOCK_TEXT = 'Eine Wiederherstellung ist vorbereitet. Bitte Ares jetzt neu starten oder die Wiederherstellung abbrechen.';
  function showBanner(text){
    if (el('restore-staged-banner') || !document.body) return;
    var cancel = node('button', {id: 'restore-staged-cancel', cls: 'btn-p', text: 'Wiederherstellung abbrechen',
      css: 'background:var(--bg2);color:var(--n6);flex:none', attrs: {type: 'button'}});
    cancel.addEventListener('click', cancelRestore);
    document.body.appendChild(node('div', {id: 'restore-staged-banner', attrs: {role: 'alert'},
      css: 'position:fixed;left:0;right:0;bottom:0;z-index:9999;display:flex;gap:12px;align-items:center;'
        + 'justify-content:center;padding:10px 16px;font-size:13px;line-height:1.4;background:var(--bg1,#fff);'
        + 'color:var(--neg,#b00020);border-top:2px solid var(--neg,#b00020)'},
      [node('strong', {text: text || BLOCK_TEXT}), cancel,
       node('span', {id: 'restore-staged-msg', css: 'color:var(--n6)'})]));
  }
  function hideBanner(){
    var banner = el('restore-staged-banner');
    if (banner && banner.parentNode) banner.parentNode.removeChild(banner);
  }
  function watchRefusedWrites(){
    if (typeof window.fetch !== 'function' || window.fetch.aresRestoreWatch) return;
    var original = window.fetch;
    var watched = function(){
      var pending = original.apply(this, arguments);
      pending.then(function(res){
        if (!res || res.status !== 409 || typeof res.clone !== 'function') return;
        res.clone().json().then(function(body){
          if (body && body.detail && body.detail.code === BLOCK_CODE) showBanner(body.detail.message);
        }).catch(function(){});
      }).catch(function(){});
      return pending;
    };
    watched.aresRestoreWatch = true;
    window.fetch = watched;
  }
  function renderRestore(){
    var box = el('rs-status'), form = el('rs-form');
    if (!box) return;
    box.textContent = '';
    var r = state.restore;
    if (!r) { box.appendChild(note('', 'Wiederherstellung', 'Stand wird geladen …')); return; }
    if (r.error) { box.appendChild(note('warn', 'Stand nicht verfügbar', r.error)); return; }
    if (!r.supported) {
      if (form) form.style.display = 'none';
      box.appendChild(note('', 'Nicht verfügbar',
        'In dieser Betriebsart stellt der Betreiber Sicherungen ausserhalb von Ares wieder her.'));
      return;
    }
    if (form) form.style.display = 'grid';
    if (r.pending) showBanner(BLOCK_TEXT); else hideBanner();
    if (r.pending) {
      var cancel = node('button', {id: 'rs-cancel', cls: 'btn-p', text: 'Vorbereitung verwerfen',
        css: 'background:var(--bg2);color:var(--n6);justify-self:start', attrs: {type: 'button'}});
      cancel.addEventListener('click', cancelRestore);
      box.appendChild(note('warn', 'Wiederherstellung vorbereitet', 'Die Sicherung ' + r.pending.backup_file_name
        + ' (geprüft am ' + formatDate(r.pending.staged_at) + ') wird beim nächsten Start von Ares eingespielt. '
        + 'Bitte Ares jetzt beenden und neu starten. Der bisherige Stand bleibt als Sicherheitskopie erhalten.'));
      box.appendChild(cancel);
    }
    if (r.last && r.last.status === 'applied') {
      box.appendChild(note('', 'Zuletzt eingespielt', 'Sicherung ' + r.last.backup_file_name + ' am '
        + formatDate(r.last.at) + '. Sicherheitskopie des vorherigen Stands: Ordner ' + r.last.safety_copy
        + ' neben der Datenbank.'));
    } else if (r.last && r.last.status === 'failed') {
      box.appendChild(note('danger', 'Letzte Wiederherstellung nicht eingespielt',
        (RESTORE_REASONS[r.last.reason] || 'Grund: ' + r.last.reason)
        + ' Der bisherige Stand ist unverändert. Bitte die Wiederherstellung erneut vorbereiten.'));
    }
    var select = el('rs-backup');
    if (select) {
      var chosen = select.value;
      select.textContent = '';
      select.appendChild(node('option', {text: 'Andere Datei – Pfad unten angeben', attrs: {value: ''}}));
      state.backups.forEach(function(b){
        select.appendChild(node('option', {text: fileName(b.backup_file) + ' (' + formatDate(b.modified_at) + ')',
          attrs: {value: b.backup_file}}));
      });
      select.value = chosen || '';
    }
  }
  async function loadRestore(){
    if (typeof API === 'undefined' || !el('rs-status')) return;
    try {
      var parts = await Promise.all([API.get('/admin/system/db/restore/status'), API.get('/admin/system/backups')]);
      state.restore = parts[0];
      state.backups = (parts[1] && parts[1].backups) || [];
    } catch (e) { state.restore = {error: errorText(e, 'Stand konnte nicht geladen werden.')}; }
    renderRestore();
  }
  async function startRestore(){
    if (state.busy) return;
    var select = el('rs-backup'), path = el('rs-path'), file = el('rs-file'), pass = el('rs-pass'),
      pw = el('rs-password'), confirmBox = el('rs-confirm'), btn = el('rs-start');
    var backup = String((path && path.value) || '').trim() || String((select && select.value) || '');
    var chosen = file && file.files && file.files[0];
    if (!backup) { setMessage('rs-msg', 'Bitte eine Sicherung wählen oder den Pfad zur Sicherungsdatei angeben.', true); return; }
    if (chosen && !(pass && pass.value)) {
      setMessage('rs-msg', 'Bitte die Passphrase der Wiederherstellungsdatei eingeben.', true); return;
    }
    if (chosen && chosen.size > 65536) { setMessage('rs-msg', 'Das ist keine Wiederherstellungsdatei von Ares.', true); return; }
    if (!pw || !pw.value) { setMessage('rs-msg', 'Bitte das aktuelle Anmeldepasswort eingeben.', true); return; }
    if (!confirmBox || !confirmBox.checked) {
      setMessage('rs-msg', 'Bitte bestätigen, dass die aktuelle Datenbank ersetzt werden soll.', true); return;
    }
    state.busy = true;
    if (btn) { btn.disabled = true; btn.textContent = 'Sicherung wird geprüft …'; }
    try {
      var body = {backup_file: backup, current_password: String(pw.value)};
      if (chosen) { body.recovery_file = await chosen.text(); body.passphrase = String(pass.value); }
      var r = await API.post('/admin/system/db/restore', body);
      setMessage('rs-msg', r.message, false);
    } catch (e) {
      setMessage('rs-msg', errorText(e, 'Die Wiederherstellung konnte nicht vorbereitet werden. Es wurde nichts verändert.'), true);
    } finally {
      [pass, pw, file].forEach(function(input){ if (input) input.value = ''; });
      if (confirmBox) confirmBox.checked = false;
      state.busy = false;
      if (btn) { btn.disabled = false; btn.textContent = 'Sicherung prüfen und Wiederherstellung vorbereiten'; }
      await loadRestore();
      await loadStatus();
    }
  }
  async function cancelRestore(){
    try {
      await API.post('/admin/system/db/restore/cancel', {});
      setMessage('rs-msg', 'Die vorbereitete Wiederherstellung wurde verworfen. Es wurde nichts verändert.', false);
      hideBanner();
    } catch (e) {
      var failed = errorText(e, 'Die Vorbereitung konnte nicht verworfen werden.');
      setMessage('rs-msg', failed, true);
      if (el('restore-staged-msg')) el('restore-staged-msg').textContent = failed;
    }
    await loadRestore();
  }
  function buildRestoreCard(){
    var button = node('button', {id: 'rs-start', cls: 'btn-p', text: 'Sicherung prüfen und Wiederherstellung vorbereiten',
      css: 'grid-column:1/-1', attrs: {type: 'button'}});
    button.addEventListener('click', startRestore);
    var label = function(text, child){
      return node('label', {css: 'display:grid;gap:3px;font-size:12px;color:var(--n6)'}, [node('span', {text: text}), child]);
    };
    return node('div', {id: 'rs-card', css: 'display:grid;gap:8px;border-top:1px solid var(--b1);padding-top:12px'}, [
      node('div', {}, [
        node('div', {cls: 'admin-section-title', text: 'Wiederherstellung aus Sicherung'}),
        node('div', {cls: 'admin-section-sub', text: 'Spielt eine Sicherung zurück – auch auf einem neuen PC. Ares prüft '
          + 'die Sicherung zuerst vollständig und ersetzt die Datenbank erst beim nächsten Start; der bisherige Stand '
          + 'bleibt als Sicherheitskopie erhalten.'})
      ]),
      node('div', {id: 'rs-status', css: 'display:grid;gap:8px'}),
      node('div', {id: 'rs-form', css: 'display:none;grid-template-columns:1fr 1fr;gap:8px'}, [
        label('Sicherung aus dem Sicherungsordner', node('select', {id: 'rs-backup', cls: 'fsel'})),
        label('oder Pfad zur Sicherungsdatei (z. B. USB-Stick)', node('input', {id: 'rs-path', cls: 'fi',
          attrs: {type: 'text', autocomplete: 'off', placeholder: 'E:\\Sicherung\\ares-backup-….db'}})),
        label('Wiederherstellungsdatei (nur bei Sicherung von einem anderen PC oder Windows-Konto)',
          node('input', {id: 'rs-file', attrs: {type: 'file', accept: '.json,application/json'}})),
        field('rs-pass', 'Passphrase der Wiederherstellungsdatei', 'password'),
        node('div', {css: 'grid-column:1/-1'}, [field('rs-password', 'Aktuelles Anmeldepasswort', 'password')]),
        node('label', {css: 'grid-column:1/-1;display:flex;gap:6px;align-items:flex-start;font-size:12px;color:var(--n6)'}, [
          node('input', {id: 'rs-confirm', attrs: {type: 'checkbox'}}),
          node('span', {text: 'Ich bestätige: Die aktuelle Datenbank wird beim nächsten Start durch die Sicherung ersetzt.'})
        ]),
        button
      ]),
      node('div', {id: 'rs-msg', css: 'display:none;font-size:12px;line-height:1.5'})
    ]);
  }

  function refresh(){ return Promise.all([loadStatus(), loadRestore()]); }
  function mount(){
    var panel = el('sec-db');
    if (!panel || el('rk-card')) return;
    panel.appendChild(buildRecoveryCard());
    panel.appendChild(buildRestoreCard());
    renderStatus();
    renderRestore();
    if (typeof MutationObserver === 'function') {
      new MutationObserver(function(){
        if (panel.style.display !== 'none') refresh();
      }).observe(panel, {attributes: true, attributeFilter: ['style']});
    }
  }

  window.loadBackupRecovery = refresh;
  if (typeof window !== 'undefined') watchRefusedWrites();
  if (typeof document !== 'undefined' && document.addEventListener) {
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', mount);
    else mount();
  }
})();
