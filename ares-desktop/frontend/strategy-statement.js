// H-283 UX-02: Ein Risikoprofil ist noch keine Anlagestrategie.
//
// Review -> "Wie Ihr Geld investiert wird" nannte unter "Strategie" den
// Profilnamen des Risikoprofils, auch ohne berechnete Strategie (oben stand
// gleichzeitig "Noch keine Strategie gespeichert"). Dieses Modul fuehrt die
// Aussage auf das Strategieergebnis zurueck:
//
// * ohne Ergebnis fuer das aktive Mandat: "Anlagestrategie noch nicht
//   berechnet" mit Weg zu Schritt 5 und getrennt "Risikoprofil: <Profil>";
// * mit Ergebnis des aktiven Mandats: Strategie aus dem Ergebnis
//   (house_matrix_profile) mit Version und Status Entwurf / Veraltet (neu
//   berechnen) / Freigegeben (publiziert und frisch);
// * Ergebnis veraltet (Server-Ursache, Strategie als veraltet markiert oder
//   auf einem anderen Risikoprofil berechnet): "Neu berechnen";
// * Planungshorizont bis zum Endalter getrennt vom Anlagehorizont aus dem
//   Fragebogen.
//
// Reine Darstellung: keine API-Aufrufe, keine Berechnung, keine HTML-
// Einfuegestelle; liest nur den bereits geladenen Zustand.
(function () {
  'use strict';
  if (typeof document === 'undefined' || typeof window === 'undefined') return;

  var STATUS_LABELS = {
    draft: 'Entwurf',
    stale: 'Veraltet – neu berechnen',
    released: 'Freigegeben'
  };
  var STATUS_TAGS = { draft: 'tag tn', stale: 'tag ta', released: 'tag tg' };

  function byId(id) { return document.getElementById(id); }
  function g(name) { return typeof window[name] === 'function' ? window[name] : null; }
  function activeMid() {
    try { var f = g('getActiveMandateId'); return f ? (f() || null) : null; } catch (e) { return null; }
  }
  function state() {
    try { return typeof strategyState !== 'undefined' && strategyState ? strategyState : null; } catch (e) { return null; }
  }
  function publication() {
    try { return typeof allocationPublicationState !== 'undefined' ? allocationPublicationState : null; } catch (e) { return null; }
  }
  function riskFor(mid) {
    if (!mid) return null;
    try { var f = g('currentPersistedRiskForMandate'); return f ? (f(mid) || null) : null; } catch (e) { return null; }
  }
  function serverStaleCause() {
    try { var f = g('aresStaleCause'); return f ? (f() || '') : ''; } catch (e) { return ''; }
  }

  // Strategieergebnis nur, wenn es zum aktiven Mandat gehoert.
  function currentResult() {
    var s = state(), mid = activeMid();
    var a = s && s.allocation;
    var ta = a && a.target_allocation;
    if (!mid || !ta || !ta.id || String(ta.mandate_id || '') !== String(mid)) return null;
    return a;
  }

  function resultStatus(a) {
    var s = state(), ta = a.target_allocation, mid = activeMid();
    if ((s && s.dirty) || serverStaleCause()) return 'stale';
    var risk = riskFor(mid);
    if (risk && risk.id && ta.based_on_assessment_id && String(risk.id) !== String(ta.based_on_assessment_id)) return 'stale';
    var p = publication();
    if (p && String(p.target_allocation_id || '') === String(ta.id) && p.publication_status === 'PUBLISHED'
        && !(p.freshness && String(p.freshness.status || '').toUpperCase() === 'STALE')) return 'released';
    return 'draft';
  }

  function errorText(e) {
    if (!e) return '';
    if (typeof e.detail === 'string' && e.detail) return e.detail;
    try {
      var parsed = JSON.parse(e.body || '{}');
      var d = parsed && parsed.detail;
      return typeof d === 'string' ? d : (d && d.message) || '';
    } catch (_) { return String(e.message || ''); }
  }

  // Der Server lehnt eine gespeicherte, aber ueberholte Soll-Allokation mit 409
  // "... bitte Strategie neu berechnen" ab (z. B. neues Risikoprofil nach der
  // Berechnung). Das ist keine fehlende Strategie, sondern eine veraltete:
  // Ursache in den bestehenden Veraltet-Zustand (mandate-view.js) uebernehmen,
  // sofern dort noch keine Ursache steht.
  function markRecalculationNeeded(mid, e) {
    if (!mid || !e || String(e.status) !== '409' || serverStaleCause()) return;
    var text = errorText(e);
    if (!/neu berechnen/i.test(text)) return;
    var cause = String(text.split(/[;.]/)[0] || '').trim();
    if (/aktuellen Risikoprofil/i.test(cause)) cause = 'Risikoprofil seit der Berechnung geändert';
    var apply = g('aresApplyStale');
    if (apply && cause && String(activeMid() || '') === String(mid)) apply(String(mid), cause, '409');
  }

  function make(tag, text, css) {
    var el = document.createElement(tag);
    if (text != null) el.textContent = text;
    if (css) el.style.cssText = css;
    return el;
  }
  function toAllocation() { var f = g('go'); if (f) f('al'); }
  function stepButton(label) {
    var b = make('button', label, 'margin-top:6px');
    b.type = 'button';
    b.className = 'btn btn-sm';
    b.addEventListener('click', toAllocation);
    return b;
  }
  function slot(id, after, css) {
    var el = byId(id);
    if (!el && after && after.parentNode) {
      el = make('div', null, css);
      el.id = id;
      after.parentNode.insertBefore(el, after.nextSibling);
    }
    if (el) while (el.firstChild) el.removeChild(el.firstChild);
    return el;
  }

  function planningHorizonText() {
    try {
      var f = g('currentMandateHorizonRange');
      var r = f ? f() : null;
      if (!r || !r.label) return '—';
      return r.label + (r.years ? ' (' + r.years + ' J.)' : '') + (r.basis ? ' · ' + r.basis : '');
    } catch (e) { return '—'; }
  }

  function renderPlanningHorizon() {
    var horizon = byId('sr-horizon');
    var cell = horizon && horizon.parentNode;
    if (!cell || !cell.parentNode) return;
    var box = byId('sr-planning-horizon-cell');
    if (!box) {
      box = make('div');
      box.id = 'sr-planning-horizon-cell';
      box.appendChild(make('div', 'Planungshorizont (bis Endalter)',
        'font-size:12px;text-transform:uppercase;letter-spacing:0.07em;color:var(--n4);margin-bottom:3px'));
      var value = make('div', '', 'font-size:13px;font-weight:600;color:var(--n8)');
      value.id = 'sr-planning-horizon';
      box.appendChild(value);
      cell.parentNode.insertBefore(box, cell.nextSibling);
    }
    byId('sr-planning-horizon').textContent = planningHorizonText();
    var mid = activeMid(), risk = riskFor(mid);
    horizon.textContent = risk && risk.investment_horizon_years ? risk.investment_horizon_years + ' Jahre' : '—';
    horizon.title = 'Anlagehorizont laut Fragebogen des Risikoprofils; nicht dasselbe wie der Planungshorizont bis zum Endalter.';
  }

  function render() {
    var name = byId('sr-strategy-name');
    if (!name) return;
    var mid = activeMid();
    var a = currentResult();
    var risk = riskFor(mid);
    var status = slot('sr-strategy-status', name, 'margin-top:4px;font-size:12px');
    var riskLine = slot('sr-strategy-risk', status, 'margin-top:4px;font-size:12px;color:var(--n6)');
    var st = 'none';
    if (a) {
      st = resultStatus(a);
      var version = a.target_allocation.version != null ? ' · Version ' + a.target_allocation.version : '';
      name.textContent = (a.house_matrix_profile || 'Anlagestrategie') + version;
      var chip = make('span', STATUS_LABELS[st]);
      chip.className = STATUS_TAGS[st];
      status.appendChild(chip);
      if (st === 'stale') status.appendChild(make('br'));
      if (st === 'stale') status.appendChild(stepButton('Neu berechnen'));
    } else if (mid && serverStaleCause()) {
      st = 'stale';
      name.textContent = 'Anlagestrategie veraltet';
      var staleChip = make('span', STATUS_LABELS.stale);
      staleChip.className = STATUS_TAGS.stale;
      status.appendChild(staleChip);
      status.appendChild(make('span', ' ' + serverStaleCause(), 'color:var(--n6)'));
      status.appendChild(make('br'));
      status.appendChild(stepButton('Neu berechnen'));
    } else {
      name.textContent = 'Anlagestrategie noch nicht berechnet';
      if (mid) status.appendChild(stepButton('Zur Asset Allokation (Schritt 5)'));
    }
    name.dataset.strategyState = st;
    riskLine.textContent = 'Risikoprofil: ' + (risk && risk.final_profile ? risk.final_profile : 'noch nicht erfasst');
    renderPlanningHorizon();
  }

  function safeRender() { try { render(); } catch (e) { try { console.warn('strategy-statement', e); } catch (_) {} } }

  function wrap(name, make) {
    var orig = window[name];
    if (typeof orig !== 'function' || orig.__strategyStatementHooked) return false;
    var w = make(orig);
    w.__strategyStatementHooked = true;
    window[name] = w;
    return true;
  }
  function after(name) {
    wrap(name, function (orig) {
      return function () {
        var r = orig.apply(this, arguments);
        safeRender();
        if (r && typeof r.then === 'function') r.then(safeRender, safeRender);
        return r;
      };
    });
  }

  function install() {
    ['renderStrategySummary', 'renderSrApiSummary', 'aresResetMandateView', 'markStrategyDirty',
      'finalizeStrategyOutputs', 'renderAllocationPublication', 'renderReviewHero',
      'loadClientById', 'renderHouseholdGridFromCurrentPersona'].forEach(after);
    wrap('loadCurrentAllocationResult', function (orig) {
      return function (mid) {
        var r = orig.apply(this, arguments);
        if (!r || typeof r.then !== 'function') { safeRender(); return r; }
        return r.then(function (value) { safeRender(); return value; }, function (e) {
          try { markRecalculationNeeded(mid, e); } catch (_) {}
          safeRender();
          throw e;
        });
      };
    });
    wrap('go', function (orig) {
      return function (page) {
        var r = orig.apply(this, arguments);
        if (page === 'rv') { safeRender(); if (r && typeof r.then === 'function') r.then(safeRender, safeRender); }
        return r;
      };
    });
    safeRender();
  }

  window.AresStrategyStatement = { STATUS_LABELS: STATUS_LABELS, render: safeRender, status: function () {
    var a = currentResult(); return a ? resultStatus(a) : null;
  } };

  // Nach allen DOMContentLoaded-Haken der anderen Module installieren, damit
  // diese Huelle aussen liegt (mandate-view.js setzt die Kacheln vorher).
  function start() { setTimeout(install, 0); }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
  else start();
})();
