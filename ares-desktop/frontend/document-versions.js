/**
 * pk69h (A1182e): Fassungen unterschreibbarer Dokumente in der App (eigenes Modul).
 *
 * - newVersionPath (P3-4): eine unterschriebene Fassung mit geaendertem Inhalt
 *   liefert 409 DOCUMENT_SIGNED_CONTENT_CHANGED; erst nach ausdruecklicher
 *   Rueckfrage («Neue Fassung erstellen») derselbe Abruf mit neue_fassung=1.
 *   Kein GET entwertet still einen Nachweis.
 * - contractNotice (P2-2): Hinweis des Servers (X-Ares-Contract-Notice,
 *   URL-kodiert), z. B. «Angaben seit der Unterzeichnung geändert». Der Text
 *   kommt vom Server (core/customer_terms.py).
 * - decorateContractForms (P3-6): ein Formularvertrag mit dem Vertragsinhalt der
 *   aktuellen Fassung ist kein eigener Entwurf («Vertrag erstellen» entfaellt);
 *   ist die aktuelle Fassung unterschrieben, gibt es fuer ein geaendertes
 *   Formular nur «Neue Fassung erstellen». Der Vergleich ist serverseitig
 *   (GET /mandates/{id}/contract-forms/state).
 */
(function(){
  'use strict';
  // pk69i (A1182f P3): gleich core/customer_terms.py NEW_VERSION_ACTION_LABEL
  // (Gleichheitstest tests/test_pk69i_a1182f.py); die Servertexte nennen ihn.
  var NEW_VERSION_LABEL = 'Neue Fassung erstellen';

  async function newVersionPath(status, body, path){
    if (status !== 409 || /[?&]neue_fassung=1/.test(String(path))) return null;
    var detail = null;
    try { detail = (JSON.parse(body) || {}).detail; } catch(e) { return null; }
    if (!detail || detail.reason_code !== 'DOCUMENT_SIGNED_CONTENT_CHANGED' || typeof uiConfirm !== 'function') return null;
    var ok = await uiConfirm({message: String(detail.message || ''), okLabel: NEW_VERSION_LABEL});
    return ok ? path + (path.indexOf('?') >= 0 ? '&' : '?') + 'neue_fassung=1' : null;
  }

  function contractNotice(res){
    var notice = res && res.headers && res.headers.get('X-Ares-Contract-Notice');
    if (!notice) return '';
    try { return decodeURIComponent(notice); } catch(e) { return String(notice); }
  }

  // pk69i (A1182f P3): ein Hinweis ist kein Fehler -- eigenes Feld (ac-notice),
  // Hinweisfarbe, role=status (vorher im roten Fehlerfeld ac-error).
  // st/ref (optional): bei reiner Parteiaenderung einer unterschriebenen Fassung
  // st.nv = ref (Schaltflaeche «Neue Fassung erstellen», P3-11).
  function showNotice(res, show, st, ref){
    if (st && offersNewVersion(res)) st.nv = ref;
    return notice(show, contractNotice(res));
  }

  // pk69i (A1182f P3): Hinweisfeld ac-notice (role=status) unter ac-error, bei Bedarf angelegt.
  function notice(show, text){
    var err = typeof document !== 'undefined' && document.getElementById && document.getElementById('ac-error');
    if (text && err && !document.getElementById('ac-notice') && err.parentNode) {
      var n = document.createElement('div');
      n.id = 'ac-notice'; n.setAttribute('role', 'status');
      n.style.cssText = 'display:none;white-space:pre-line;font-size:12px;color:var(--warn);margin-top:6px';
      err.parentNode.insertBefore(n, err.nextSibling);
    }
    if (typeof show === 'function') show('ac-notice', text || '', 'var(--warn)');
    return text || '';
  }

  // pk69i (A1182f P3-11): unterschrieben, nur Parteiangaben geaendert -> die App
  // bietet «Neue Fassung erstellen» an (v2 nur auf ausdruecklichen Wunsch).
  function offersNewVersion(res){
    var h = res && res.headers;
    return !!(h && h.get('X-Ares-Contract-Signed') === 'true' && h.get('X-Ares-Contract-Parties-Changed') === 'true');
  }

  // pk69i (A1182f P3): «vereinbart» in der App nur mit dem Server-Nachweis
  // strategy_wording_agreed (dieselbe Regel wie die Kunden-PDFs:
  // contract_and_strategy_wording); sonst neutral wie im PDF.
  function agreedWording(allocation){
    return allocation && allocation.strategy_wording_agreed === true
      ? {head: 'Ihre Strategie entwickelt sich wie vereinbart', band: 'vereinbarten Band',
        out: 'der vereinbarten Bandbreite', advice: 'Unsere Empfehlung entspricht weiterhin der vereinbarten Strategie'}
      : {head: 'Ihre Strategie entwickelt sich im Rahmen der Zielallokation', band: 'Band dieser Strategie',
        out: 'der Bandbreite dieser Strategie', advice: 'Unsere Empfehlung entspricht weiterhin der Zielallokation'};
  }

  // o: {mandateId, docType, api(path) -> Promise, openArchived(docId)}
  async function decorateContractForms(grid, docs, o){
    if (!grid || !o || !o.mandateId) return null;
    if (!(docs || []).some(function(d){ return d && d.document_type === o.docType && !d.has_pdf; })) return null;
    var st;
    try { st = await o.api('/mandates/' + encodeURIComponent(o.mandateId) + '/contract-forms/state'); } catch(e) { return null; }
    if (!st || !st.head_id) return st || null;
    var equal = {};
    (st.equivalent_forms || []).forEach(function(f){ equal[f] = true; });
    Array.prototype.forEach.call(grid.querySelectorAll('.doc-card'), function(card, idx){
      var doc = docs[idx];
      if (!doc || doc.document_type !== o.docType || doc.has_pdf) return;
      var btn = card.querySelector('[data-doc-action="advice-contract-preview"]');
      if (equal[doc.id]) {
        var sub = card.querySelector('.rv-output-sub');
        if (sub) sub.textContent = o.docType + ' / inhaltsgleich zur aktuellen Fassung';
        if (btn) {
          btn.setAttribute('data-doc-action', 'advice-contract-open-archived');
          btn.textContent = 'Archivierten Vertrag öffnen';
          btn.onclick = function(ev){ if (ev) ev.preventDefault(); o.openArchived(st.head_id); };
        }
      } else if (st.signed && btn) {
        btn.textContent = NEW_VERSION_LABEL + ' (PDF)';
      }
    });
    return st;
  }

  // Dokumentliste: wie advice-contract.js um renderDocumentGrid gelegt (ohne den
  // Monolithen zu vergroessern); die Pruefung laeuft erst nach dem Rendern.
  var DOC_TYPE = 'Beratungsvertrag';
  function decorateGrid(documents){
    var grid = document.getElementById('rv-doc-grid');
    var id = (typeof getActiveMandateId === 'function') ? getActiveMandateId() : null;
    if (!grid || !id || (typeof isDemoMandateId === 'function' && isDemoMandateId(id)) || typeof API === 'undefined') return null;
    return decorateContractForms(grid, Array.isArray(documents) ? documents : [], {
      mandateId: id, docType: DOC_TYPE, api: function(path){ return API.get(path); },
      openArchived: function(docId){ return window.adviceContractOpenArchived(docId); }});
  }
  function wrapRenderDocumentGrid(){
    if (typeof window.renderDocumentGrid !== 'function' || window.renderDocumentGrid.__dv) return;
    var original = window.renderDocumentGrid;
    var wrapped = function(documents){
      var result = original.apply(this, arguments);
      try { decorateGrid(documents); } catch(e) { if (window.console) console.warn('Fassungen:', e); }
      return result;
    };
    wrapped.__dv = true;
    wrapped.__ac = original.__ac;
    window.renderDocumentGrid = wrapped;
  }
  wrapRenderDocumentGrid();
  if (typeof document !== 'undefined' && document.readyState === 'loading') document.addEventListener('DOMContentLoaded', wrapRenderDocumentGrid);

  window.AresDocVersions = {newVersionPath: newVersionPath, contractNotice: contractNotice, showNotice: showNotice,
    notice: notice, offersNewVersion: offersNewVersion, agreedWording: agreedWording,
    decorateContractForms: decorateContractForms, NEW_VERSION_LABEL: NEW_VERSION_LABEL};
  window.AresAgreed = agreedWording;  // kurzer Name fuer den Monolithen (Byte-Budget)
})();
