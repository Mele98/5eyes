/*
 * UX-06 (Oberflaechencheck 13.12.2026): Portfolio aus EINEM Zustand.
 *
 * Kopf ("Portfolio generieren", "Empfehlung pruefen und finalisieren",
 * Wegweiser), Mehr-Menue ("Empfehlung finalisieren"), Hinweis und Leerzeile
 * folgen derselben Regel (derive):
 *
 *   no_strategy  keine Soll-Allokation      -> "Zur Anlagestrategie"
 *   outdated     Server meldet "veraltet"   -> "Anlagestrategie neu berechnen"
 *   no_products  Universum nicht bereit     -> Ursache + "Administration informieren"
 *   readiness_unknown  Bereitschaft nicht feststellbar (Abfrage fehlgeschlagen,
 *                keine Aussage)             -> Hinweis + "Erneut pruefen" (nur GET)
 *   ready        Strategie, kein Entwurf    -> "Portfolio generieren"
 *   draft        Entwurf zur Strategie      -> "Empfehlung pruefen und finalisieren"
 *   final        freigegebener Vorschlag    -> Hinweis, weiter zum Review
 *
 * Ein Seitenbesuch liest nur (aresPoVisit: gespeicherte Strategie und
 * gespeicherter Vorschlag); ein Lauf startet ausschliesslich auf den Klick
 * "Portfolio generieren". Fehlende Daten sind kein fehlgeschlagener Auftrag.
 * Reine Darstellung: der Server sperrt Lauf und Finalisieren unabhaengig davon.
 * Nachgeladen aus desktop-api.js (Monolith-Budget 0).
 */
(function () {
  'use strict';
  if (typeof document === 'undefined' || typeof window === 'undefined') return;
  if (window.AresPortfolioState) return;

  var TEXT = {
    loading: { note: 'Portfolio-Stand wird geladen …', row: ['Wird geladen …', ''],
      menu: 'Der Portfolio-Stand wird geladen.' },
    no_strategy: { next: 'Zur Anlagestrategie →', row: ['Noch keine Anlagestrategie',
      'Zuerst in der Asset Allokation die Anlagestrategie berechnen; danach lässt sich das Portfolio generieren.'],
      status: 'Noch keine Anlagestrategie berechnet. Das Portfolio wird aus der Anlagestrategie gebildet.',
      menu: 'Ohne Anlagestrategie gibt es nichts zu finalisieren (Asset Allokation › Anlagestrategie berechnen).' },
    outdated: { next: 'Anlagestrategie neu berechnen →', row: ['Strategie veraltet', ''],
      menu: 'Die Anlagestrategie ist veraltet: zuerst neu berechnen, danach das Portfolio generieren.' },
    no_products: { note: 'Produkte fehlen – Administration informieren', row: ['Noch kein Portfolio',
      'Für die Anlagestrategie fehlen freigegebene Produkte. Die Administration ergänzt das Produktuniversum; Kundenrestriktionen zu lockern hilft nicht.'],
      menu: 'Ohne passende freigegebene Produkte gibt es nichts zu finalisieren.' },
    // R2-02 (Codex H-284/H-287): unbekannt ist nicht bereit. Kein "Portfolio generieren";
    // der Wiederholversuch liest nur (GET), ein gespeicherter Entwurf bleibt bestehen.
    readiness_unknown: { note: 'Produktbereitschaft nicht feststellbar', row: ['Noch kein Portfolio',
      'Ob für die Anlagestrategie freigegebene Produkte bereitstehen, liess sich nicht feststellen. «Erneut prüfen» fragt nur den Stand ab; ein Portfolio wird dabei nicht generiert.'],
      menu: 'Die Produktbereitschaft ist nicht feststellbar: zuerst erneut prüfen.' },
    ready: { row: ['Noch kein Portfolio', 'Die Anlagestrategie ist berechnet. «Portfolio generieren» bildet daraus den Vorschlag.'],
      menu: 'Zuerst «Portfolio generieren»; finalisiert wird der angezeigte Entwurf.' },
    draft: { menu: '' },
    final: { note: 'Empfehlung finalisiert – weiter zum Review', row: ['', ''],
      menu: 'Diese Empfehlung ist bereits finalisiert. Für einen neuen Vorschlag zuerst die Anlagestrategie neu berechnen.' }
  };
  var FINALIZE_TEXT = 'Empfehlung prüfen und finalisieren';
  var visit = { seq: 0, loading: false, mid: '' };

  function byId(id) { return document.getElementById(id); }
  function g(name) { return typeof window[name] === 'function' ? window[name] : null; }
  function ss() {
    /* global strategyState */  // Monolith: let strategyState (nicht auf window)
    return typeof strategyState !== 'undefined' && strategyState ? strategyState : null;
  }
  function activeMid() { var f = g('getActiveMandateId'); return f ? String(f() || '') : ''; }
  function safe(f) { try { return f(); } catch (e) { try { console.warn('portfolio-state', e); } catch (_) { /* ohne Konsole */ } return null; } }

  // ------------------------------------------------------------ eine Regel
  // i: {mid, allocationId, recommendation:{status, allocationId}|null, loading, staleCause,
  //     universe: undefined (noch offen) | {state, message} | null/{state:'UNKNOWN', reason}
  //     (keine Aussage). Nur ein nachgewiesenes READY ergibt "ready".
  function derive(i) {
    i = i || {};
    if (!i.mid) return { key: 'no_strategy' };
    if (i.loading) return { key: 'loading' };
    if (i.staleCause) return { key: 'outdated', cause: String(i.staleCause) };
    if (!i.allocationId) return { key: 'no_strategy' };
    var rec = i.recommendation || null;
    if (rec && rec.allocationId && String(rec.allocationId) !== String(i.allocationId)) rec = null; // anderer Lauf
    if (rec && rec.status === 'Final') return { key: 'final' };
    if (rec && rec.status === 'Draft') return { key: 'draft' };
    if (i.universe === undefined) return { key: 'loading' };
    var state = i.universe && typeof i.universe.state === 'string' ? i.universe.state : '';
    if (!state || state === 'UNKNOWN') {
      return { key: 'readiness_unknown', retry: !(i.universe && i.universe.reason === 'role') };
    }
    if (state !== 'READY') return { key: 'no_products', message: String(i.universe.message || '') };
    return { key: 'ready' };
  }

  function inputs() {
    var s = ss() || {}, mid = activeMid();
    var a = s.allocation || null;
    var am = a && g('allocationPayloadMandateId') ? allocationPayloadMandateId(a) : null;
    if (am && am !== mid) a = null;
    var rec = s.recommendation || null, run = rec && rec.run ? rec.run : null;
    if (run && run.mandate_id && String(run.mandate_id) !== mid) { rec = null; run = null; }
    var u = window.AresUniverseReadiness && typeof window.AresUniverseReadiness.mandate === 'function'
      ? window.AresUniverseReadiness.mandate(mid) : null;
    return {
      mid: mid,
      allocationId: a && a.target_allocation && a.target_allocation.id ? String(a.target_allocation.id) : '',
      recommendation: run ? { status: String(run.result_status || ''), allocationId: run.target_allocation_id || '' } : null,
      loading: !!(visit.loading && visit.mid === mid),
      staleCause: g('aresStaleCause') ? aresStaleCause() : '',
      universe: u
    };
  }

  // ------------------------------------------------------------ Darstellung
  function show(el, on) { if (el && el.style.display !== (on ? '' : 'none')) el.style.display = on ? '' : 'none'; }
  function setText(el, t) { if (el && el.textContent !== t) el.textContent = t; }
  function setClass(el, c) { if (el && el.className !== c) el.className = c; }

  function ensureNote(after) {
    var note = byId('po-state-note');
    if (!note && after && after.parentNode) {
      note = document.createElement('span');
      note.id = 'po-state-note';
      note.setAttribute('role', 'status');
      note.style.cssText = 'display:none;align-self:center;font-size:12px;font-weight:600;color:var(--n6);max-width:280px;line-height:1.35';
      after.parentNode.insertBefore(note, after.nextSibling);
    }
    return note;
  }

  // Lesender Wiederholversuch der Bereitschaftsabfrage (GET); startet nie einen Lauf.
  function retryReadiness() {
    var u = window.AresUniverseReadiness;
    if (u && typeof u.retryMandate === 'function') safe(function () { return u.retryMandate(); });
    safe(render);
  }
  function ensureRetry(after) {
    var b = byId('po-readiness-retry');
    if (!b && after && after.parentNode) {
      b = document.createElement('button');
      b.type = 'button';
      b.id = 'po-readiness-retry';
      b.className = 'btn';
      b.style.display = 'none';
      b.textContent = 'Erneut prüfen';
      b.title = 'Fragt nur die Produktbereitschaft ab; es wird nichts generiert.';
      b.addEventListener('click', retryReadiness);
      after.parentNode.insertBefore(b, after.nextSibling);
    }
    return b;
  }

  function render() {
    var page = byId('page-po');
    var refresh = byId('btn-po-refresh'), fin = byId('btn-po-finalize'), next = byId('po-finalize-hint');
    if (!page || !refresh) return null;
    var st = derive(inputs()), t = TEXT[st.key] || {};
    if (page.getAttribute('data-po-state') !== st.key) page.setAttribute('data-po-state', st.key);

    show(refresh, st.key === 'ready' || st.key === 'draft');
    setClass(refresh, st.key === 'ready' ? 'btn-g' : 'btn');
    if (fin) {
      var canFinalize = st.key === 'draft';
      show(fin, canFinalize);
      fin.disabled = !canFinalize;
      fin.setAttribute('aria-disabled', canFinalize ? 'false' : 'true');
      setText(fin, FINALIZE_TEXT);
    }
    if (next) {
      show(next, !!t.next);
      if (t.next) { setText(next, t.next); setClass(next, 'btn-p'); }
      next.title = st.key === 'outdated' ? 'Strategie veraltet: ' + st.cause : 'Asset Allokation › Anlagestrategie berechnen';
    }
    var note = ensureNote(next || fin || refresh);
    if (note) {
      show(note, !!t.note);
      setText(note, t.note || '');
      note.title = st.key === 'no_products' ? (st.message || '') : '';
    }
    show(ensureRetry(note || next || fin || refresh), st.key === 'readiness_unknown' && st.retry !== false);
    var menu = document.querySelector('#page-po .ph-more-menu button[x-click^="openImplementationRecipe"]');
    if (menu) {
      menu.disabled = st.key !== 'draft';
      menu.setAttribute('aria-disabled', st.key !== 'draft' ? 'true' : 'false');
      menu.title = st.key === 'draft' ? 'Prüft den angezeigten Entwurf und hält ihn fest.' : (t.menu || '');
      setText(menu, FINALIZE_TEXT);
    }
    var hint = byId('po-empty-hint'), title = byId('po-empty-t');
    if (title && t.row && t.row[0]) setText(title, t.row[0]);
    if (hint && t.row) setText(hint, st.key === 'outdated' ? st.cause : (t.row[1] || ''));
    if (st.key === 'no_strategy' || st.key === 'no_products') {
      var sub = byId('po-price-quality-sub');
      if (sub && /konnte nicht generiert/.test(sub.textContent)) sub.textContent = t.row[0];
    }
    return st.key;
  }

  // ------------------------------------------------------------ Seitenbesuch: nur lesen
  function errStatus(e) { return String((e && e.status) || ''); }
  async function visitPortfolio() {
    var mid = activeMid(), s = ss();
    if (!mid || !s || (g('isDemoMandateId') && isDemoMandateId(mid)) || typeof API === 'undefined') { render(); return false; }
    if (s.loading) { render(); return false; }
    if (g('aresStaleCause') && aresStaleCause() && !s.allocation) { render(); return false; } // kn4-ui zeigt die Ursache
    var seq = ++visit.seq;
    visit.loading = true; visit.mid = mid;
    render();
    function current() { return seq === visit.seq && activeMid() === mid; }
    try {
      var allocation = await loadCurrentAllocationResult(mid);
      if (!current() || !allocation) return false;
      var rec = await loadCurrentRecommendationResult(mid);
      if (!current()) return false;
      var st = ss();
      if (rec) {
        applyRecommendationEngineResult(rec);
      } else if (st) {
        st.recommendation = null;
        if (g('renderPortfolioSections')) renderPortfolioSections([]);
        if (g('renderPortfolioNeutralState')) renderPortfolioNeutralState('Noch kein Portfolio generiert');
      }
      return true;
    } catch (e) {
      if (!current()) return false;
      var code = errStatus(e);
      if (code === '404') {
        if (g('hasVisibleStrategyOutputs') && !hasVisibleStrategyOutputs() && g('invalidateStrategyOutputs')) invalidateStrategyOutputs();
        if (g('renderPortfolioSections')) renderPortfolioSections([]);
        if (g('renderPortfolioNeutralState')) renderPortfolioNeutralState(TEXT.no_strategy.row[0]);
        if (g('updateStrategyStatus')) updateStrategyStatus(TEXT.no_strategy.status, false);
      } else if (code !== '409') { // 409: Ursache "veraltet" setzt mandate-view.js
        var detail = (e && (e.detail || e.message)) || '?';
        if (g('updateStrategyStatus')) updateStrategyStatus('Portfolio-Stand konnte nicht geladen werden: ' + detail, true);
      }
      return false;
    } finally {
      if (seq === visit.seq) visit.loading = false;
      render();
    }
  }

  // ------------------------------------------------------------ Einhaengen
  function wrap(name, after) {
    var o = window[name];
    if (typeof o !== 'function' || o.__poStateHooked) return;
    var w = function () {
      var r = o.apply(this, arguments);
      if (r && typeof r.then === 'function') {
        r.then(function () { safe(after); }, function () { safe(after); });
      } else {
        safe(after);
      }
      return r;
    };
    w.__poStateHooked = true;
    window[name] = w;
  }
  function poActive() { var p = byId('page-po'); return !!(p && p.classList.contains('active')); }
  function hookAll() {
    ['applyAllocationEngineResult', 'applyRecommendationEngineResult', 'invalidateStrategyOutputs',
      'markStrategyDirty', 'refreshPortfolioFromStoredState', 'setPortfolioRefreshButtonState',
      'aresApplyStale', 'go'].forEach(function (n) { wrap(n, render); });
    wrap('loadClientById', function () { if (poActive()) visitPortfolio(); else render(); });
  }

  window.aresPoVisit = visitPortfolio;
  window.AresPortfolioState = { derive: derive, render: render, visit: visitPortfolio, TEXT: TEXT };
  function start() { hookAll(); render(); setInterval(function () { safe(hookAll); safe(render); }, 1000); }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start); else start();
})();
