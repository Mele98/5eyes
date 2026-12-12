/**
 * Wiederherstellungsschlüssel (K-05) -- Administration > Datenbank & Wartung.
 *
 * Eigenes Modul neben dem Monolithen (Monolith-Budget, Toleranz 0); hängt sich
 * beim DOMContentLoaded selbst in den Bereich ``sec-db`` ein und lädt den Stand,
 * sobald der Bereich sichtbar wird. Texte und Status kommen vom Server
 * (GET /admin/system/recovery-key/status, POST /admin/system/recovery-key/export).
 * Die Oberfläche entsteht nur über createElement/textContent (keine HTML-Senke).
 * Die Passphrase verlässt das Formular nur im Export-Aufruf und wird danach geleert.
 */
(function(){
  'use strict';

  var MIN_PASSPHRASE = 12;
  var state = {status: null, busy: false};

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

  function refresh(){ loadStatus(); }
  function mount(){
    var panel = el('sec-db');
    if (!panel || el('rk-card')) return;
    panel.appendChild(buildRecoveryCard());
    renderStatus();
    if (typeof MutationObserver === 'function') {
      new MutationObserver(function(){
        if (panel.style.display !== 'none') refresh();
      }).observe(panel, {attributes: true, attributeFilter: ['style']});
    }
  }

  window.loadBackupRecovery = refresh;
  if (typeof document !== 'undefined' && document.addEventListener) {
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', mount);
    else mount();
  }
})();
