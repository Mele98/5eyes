/*
 * H-210: Arbeitsbereich pro Rolle in der System-Administration.
 *
 * Eine zentrale Tabelle (ROLE_WORKSPACES unten) legt fest, welche Rolle welche
 * Admin-Bereiche sieht und welche Server-Endpunkte ein Bereich nutzt. Die
 * Oberflaeche blendet nur aus -- die Sperre bleibt immer auf dem Server.
 * tests/test_h210_role_workspaces.py prueft gegen die echten Routen: jede hier
 * genannte Rolle besteht die Rollenpruefung jedes Endpunkts ihres Bereichs
 * (nie etwas anbieten, was der Server verbietet), und jeder Admin-Bereich in
 * ares.html steht in der Tabelle.
 *
 *   - admin: alle Firmen-Bereiche wie bisher (ohne "Schattenvergleich", den der
 *     Server nur dem Plattform-Betreiber erlaubt).
 *   - portfolio_management (PM/CIO): Kapitalmarktannahmen, Jurisdiktionen
 *     (lesen, CMA-Kandidat berechnen und freigeben) und IC-Freigabe der
 *     Referenzpakete (vorbereiten, einreichen, als zweite Person freigeben).
 *     H285-11 (Owner-Entscheid): dazu die Pflege der Produktdaten -- Kurse &
 *     Mapping, Override, Fonds-Universum und Produktnachweise (Entwuerfe
 *     erfassen). Freigaben (Eignung, Nachweise) und das Schliessen
 *     freigegebener Nachweise bleiben beim Admin bzw. der Pruefperson
 *     ("admin_only_endpoints": die Oberflaeche bietet sie dem PM nicht an).
 *   - super_admin (Plattform-Betreiber): genau der Schattenvergleich (Server:
 *     nur super_admin). Firmen-Bereiche bleiben beim Firmen-Admin; ob der
 *     Betreiber ueber require_admin weitere Firmen-Pfade braucht, ist eine
 *     eigene Entscheidung (H-210-Vorpruefung P1), hier bewusst nicht geoeffnet.
 *   - K-30, Mehrfirmenbetrieb: Bereiche mit "installation": true (Systemzustand
 *     mit Sicherungen und Speicherorten, Datenbank-Wartung und Logs, Preis- und
 *     Marktdaten-Betrieb) gehoeren der ganzen Installation. Meldet GET /
 *     "installation_functions": "operator", sieht sie ein Firmen-Admin nicht
 *     (der Server antwortet dort ohnehin mit 403). Im Einzelfirmenbetrieb
 *     (Desktop) bleibt fuer den Admin alles wie bisher.
 *   - Berater, Lesend, Pruefperson: keine System-Administration
 *     (Pruefperson: eigene Freigabe-Ansicht aus role-ui.js).
 *
 * Nachgeladen aus desktop-api.js (wie role-ui.js), nicht im Monolithen.
 */
(function () {
  'use strict';
  if (typeof document === 'undefined') return;

  /* ROLE-WORKSPACES-BEGIN */
  var ROLE_WORKSPACES = {
    "schema": "ares-role-workspaces/1",
    "admin_sections": {
      "sec-health": {"roles": ["admin"], "installation": true, "endpoints": ["GET /admin/system/compliance", "GET /admin/system/backups", "GET /admin/system/paths"]},
      "sec-shadow-comparison-aggregate": {"roles": ["super_admin"], "endpoints": ["GET /admin/system/shadow-comparison-aggregate"]},
      "sec-audit": {"roles": ["admin"], "endpoints": ["GET /admin/system/audit-log"]},
      "sec-markt": {"roles": ["admin", "portfolio_management"], "installation": true, "endpoints": ["GET /admin/prices/status", "GET /admin/prices/mapping-gaps", "POST /admin/prices/refresh", "GET /products/market-data/status"]},
      "sec-market-data": {"roles": ["admin"], "installation": true, "endpoints": ["GET /admin/market-data/status", "GET /admin/stress-model"]},
      "sec-override": {"roles": ["admin", "portfolio_management"], "endpoints": ["GET /products", "PUT /products/{product_id}", "PUT /products/{product_id}/market-override"]},
      "sec-returns": {"roles": ["admin"], "endpoints": ["GET /admin/system/annual-returns", "POST /admin/system/annual-returns/backfill"]},
      "sec-acprices": {"roles": ["admin"], "endpoints": ["GET /admin/system/asset-class-prices/status", "POST /admin/system/asset-class-prices/backfill"]},
      "sec-product-universe": {"roles": ["admin", "portfolio_management"], "endpoints": ["GET /product-universe", "POST /product-universe", "PUT /product-universe/{entry_id}", "DELETE /product-universe/{entry_id}", "GET /products", "POST /products", "PUT /products/{product_id}", "POST /products/import/csv", "GET /products/import/csv/template", "GET /products/export/csv"], "admin_only_endpoints": ["GET /products/eligibility-drafts", "POST /products/{product_id}/eligibility-rule/approve"]},
      "sec-jurisdictions": {"roles": ["admin", "portfolio_management"], "endpoints": ["GET /jurisdictions", "GET /jurisdictions/{code}", "POST /jurisdictions/{code}/cma/compute-candidate"], "admin_only_actions": ["adminEditJurisdiction", "adminSaveJurisdiction", "adminCancelEditJurisdiction"]},
      "sec-home-bias-defaults": {"roles": ["admin"], "endpoints": ["GET /jurisdictions/{code}/home-bias-defaults", "POST /jurisdictions/{code}/home-bias-defaults"]},
      "sec-cma": {"roles": ["admin", "portfolio_management"], "endpoints": ["GET /capital-market-assumptions/current", "PUT /capital-market-assumptions", "POST /capital-market-assumptions/{id}/approve", "GET /jurisdictions"]},
      "sec-cma-rv": {"roles": ["admin", "portfolio_management"], "endpoints": ["GET /capital-market-assumptions/current", "PUT /capital-market-assumptions", "GET /fx-rates/current"], "admin_only_endpoints": ["PUT /fx-rates"], "admin_only_actions": ["saveAdminFxRates"]},
      "sec-cma-inf": {"roles": ["admin", "portfolio_management"], "endpoints": ["GET /capital-market-assumptions/current", "PUT /capital-market-assumptions"]},
      "sec-cma-sub": {"roles": ["admin", "portfolio_management"], "endpoints": ["GET /capital-market-assumptions/current", "PUT /capital-market-assumptions"]},
      "sec-policy": {"roles": ["admin"], "endpoints": ["GET /admin/optimizer-policies", "PUT /admin/optimizer-policies/{policy_id}/house-matrix", "POST /admin/optimizer-policies/{policy_id}/activate"]},
      "sec-refpkg": {"roles": ["admin", "portfolio_management"], "endpoints": ["GET /product-universe/readiness", "GET /admin/reference-packages", "GET /admin/reference-packages/template", "POST /admin/reference-packages/import", "POST /admin/reference-packages/{package_id}/submit", "POST /admin/reference-packages/{package_id}/approve", "POST /admin/reference-packages/{package_id}/reject", "POST /admin/reference-packages/{package_id}/revoke"]},
      "sec-fees": {"roles": ["admin"], "endpoints": ["GET /admin/optimizer-policies", "PUT /admin/optimizer-policies/{policy_id}"]},
      "sec-users": {"roles": ["admin"], "endpoints": ["GET /users", "PUT /users/{user_id}"]},
      "sec-newuser": {"roles": ["admin"], "endpoints": ["POST /users", "POST /users/invite"]},
      "sec-db": {"roles": ["admin"], "installation": true, "endpoints": ["GET /admin/system/db/integrity", "POST /admin/system/db/backup", "POST /admin/system/db/optimize", "POST /admin/system/support-bundle", "GET /admin/system/recovery-key/status", "POST /admin/system/recovery-key/export", "GET /admin/system/db/restore/status", "POST /admin/system/db/restore", "POST /admin/system/db/restore/cancel"]},
      "sec-update": {"roles": ["admin"], "endpoints": [], "desktop_only": true},
      "sec-firm": {"roles": ["admin"], "endpoints": ["GET /tenants/me", "PUT /tenants/me"], "module": "advisor-guidance.js"},
      "sec-legal-profile": {"roles": ["admin"], "endpoints": ["GET /compliance/legal-profile", "PUT /compliance/legal-profile"], "module": "client-compliance.js"},
      "sec-kyc-review-policy": {"roles": ["admin"], "endpoints": ["GET /compliance/kyc-review-policies", "POST /compliance/kyc-review-policies"], "module": "kyc-review-policy.js"},
      "sec-dual-control": {"roles": ["admin"], "endpoints": ["GET /admin/dual-control/requests", "POST /admin/dual-control/requests", "POST /admin/dual-control/requests/{request_id}/approve", "POST /admin/dual-control/requests/{request_id}/reject"], "module": "dual-control.js"},
      "sec-nav-import": {"roles": ["admin"], "endpoints": ["GET /nav-history/v1/template.csv", "POST /nav-history/v1/dry-run/csv", "POST /nav-history/v1/imports/csv", "GET /nav-history/v1/imports", "GET /nav-history/v1/series", "GET /nav-history/v1/series/{series_id}/export.csv", "POST /admin/dual-control/requests/{request_id}/approve", "POST /admin/dual-control/requests/{request_id}/reject"], "module": "nav-import.js"},
      "sec-owner-content": {"roles": ["admin"], "endpoints": ["GET /compliance/owner-content", "POST /compliance/owner-content"], "module": "owner-content.js"},
      "sec-privacy-gov": {"roles": ["admin"], "endpoints": ["GET /privacy/owner-fields", "GET /privacy/processing-register", "GET /privacy/egress-manifest"], "module": "privacy-governance.js"},
      "sec-product-evidence": {"roles": ["admin", "portfolio_management"], "endpoints": ["GET /products/evidence/overview", "POST /products/{product_id}/evidence"], "admin_only_endpoints": ["POST /products/{product_id}/evidence/approve", "POST /products/evidence/{evidence_id}/retire", "POST /products/evidence/{evidence_id}/revoke"], "module": "product-evidence.js"}
    },
    "runtime_access": {
      "GET /products": {"roles": ["advisor", "readonly"], "kind": "runtime_read", "reason": "Produktauswahl, Portfolio und Kundendokumente im Beratungsfluss (wirksamer Katalog, keine Verwaltung)"},
      "GET /jurisdictions": {"roles": ["advisor"], "kind": "runtime_read", "reason": "Jurisdiktion des Mandats und Sprach-/Rechtsrahmen im Beratungsfluss"},
      "GET /jurisdictions/{code}": {"roles": ["advisor"], "kind": "runtime_read", "reason": "Jurisdiktion des Mandats im Beratungsfluss"},
      "GET /jurisdictions/{code}/home-bias-defaults": {"roles": ["advisor"], "kind": "runtime_read", "reason": "Heimmarkt-Vorgabe der Asset Allokation"},
      "GET /capital-market-assumptions/current": {"roles": ["advisor"], "kind": "runtime_read", "reason": "wirksame Kapitalmarktannahmen fuer Strategie und Prognose (Anzeige, keine Pflege)"},
      "GET /fx-rates/current": {"roles": ["advisor", "readonly"], "kind": "runtime_read", "reason": "Umrechnung der Vermoegenspositionen in die Mandatswaehrung"},
      "PUT /fx-rates": {"roles": ["advisor"], "kind": "runtime_write", "reason": "Einzelfirmenbetrieb: bestehender Kurs wird im Beratungsfluss unveraendert als geprueft bestaetigt (K2 E2E-04); aendern nur Admin (H285-10); im Mehrfirmenbetrieb gesperrt"},
      "GET /compliance/legal-profile": {"roles": ["advisor", "readonly"], "kind": "runtime_read", "reason": "Pflichtangaben der Firma fuer die Kundeninformation (Art. 8/9 FIDLEG)"},
      "GET /compliance/kyc-review-policies": {"roles": ["advisor", "readonly", "compliance_reviewer"], "kind": "runtime_read", "reason": "wirksame KYC-Wiedervorlage im Kundenfluss; Pruefperson gibt frei"},
      "GET /compliance/owner-content": {"roles": ["advisor", "readonly", "compliance_reviewer"], "kind": "runtime_read", "reason": "freigegebene Owner-Inhalte der Kundendokumente; Pruefperson gibt frei"}
    },
    "start_sections": {"admin": "sec-health", "portfolio_management": "sec-cma", "super_admin": "sec-shadow-comparison-aggregate"},
    "role_notes": {
      "portfolio_management": "Portfolio Management: Kapitalmarktannahmen, Jurisdiktionen, IC-Freigabe sowie Produkte, Produktnachweise und Kurse finden Sie in der System-Administration (Zahnrad oben rechts). Diese Rolle hat keine Kundensicht."
    }
  };
  /* ROLE-WORKSPACES-END */

  var SECTIONS = ROLE_WORKSPACES.admin_sections;

  function role() {
    try {
      /* global currentUser */
      return (typeof currentUser !== 'undefined' && currentUser && currentUser.role) || '';
    } catch (_err) {
      return '';
    }
  }

  /* K-30: gehoeren die Funktionen der ganzen Installation dem
     Plattformbetreiber (Mehrfirmenbetrieb)? Bis GET / geantwortet hat, gilt
     der Einzelfirmenbetrieb; gesperrt wird immer auf dem Server. */
  var installation = { known: false, operatorOnly: false, loading: false, retryAt: 0 };

  function installationHidden(entry, current) {
    /* K-30 x H285-11: auch das Portfolio Management einer Firma betreibt die
       Preis-Pipeline im Mehrfirmenbetrieb nicht (Server: 403). */
    return !!(entry && entry.installation === true && installation.operatorOnly && (current === 'admin' || current === 'portfolio_management'));
  }

  function loadInstallationScope() {
    /* global API */
    if (installation.known || installation.loading || typeof API === 'undefined') return;
    if (Date.now() < installation.retryAt) return;
    installation.loading = true;
    Promise.resolve().then(function () { return API.get('/'); }).then(function (d) {
      installation.operatorOnly = !!(d && d.installation_functions === 'operator');
      installation.known = true;
    }, function () {
      installation.retryAt = Date.now() + 15000;
    }).then(function () {
      installation.loading = false;
      if (installation.operatorOnly) leaveHiddenSection();
      apply();
    });
  }

  /* Ist gerade ein jetzt verborgener Bereich offen, den ersten erlaubten zeigen. */
  function leaveHiddenSection() {
    var current = role();
    var active = document.querySelector('#m-admin .admin-sec-btn.admin-active');
    if (!active || typeof window.adminShowSection !== 'function') return;
    var secId = 'sec-' + String(active.id || '').replace(/^asec-/, '');
    if (!allowed(secId, current) && startSection(current)) window.adminShowSection(secId);
  }

  function sectionsFor(current) {
    return Object.keys(SECTIONS).filter(function (id) {
      return allowed(id, current);
    });
  }

  function startSection(current) {
    var preferred = ROLE_WORKSPACES.start_sections[current];
    return preferred && allowed(preferred, current) ? preferred : sectionsFor(current)[0];
  }

  /* Unbekannter Bereich (neues Modul, Tabelle noch nicht nachgefuehrt): fuer
     den Admin wie bisher sichtbar, fuer jede andere Rolle verborgen. Der
     Vertragstest macht einen solchen Bereich rot, bis er eingetragen ist. */
  function allowed(secId, current) {
    var entry = SECTIONS[secId];
    if (!entry) return current === 'admin';
    if (installationHidden(entry, current)) return false;
    return entry.roles.indexOf(current) !== -1;
  }

  function adminOnlySelector() {
    var names = [];
    Object.keys(SECTIONS).forEach(function (id) {
      (SECTIONS[id].admin_only_actions || []).forEach(function (n) { names.push(n); });
    });
    return names.map(function (n) {
      return 'body.ares-ws-limited #m-admin [x-click*="' + n + '"]';
    }).join(',\n');
  }

  function ensureStyle() {
    if (document.getElementById('ares-role-workspaces-style')) return;
    var style = document.createElement('style');
    style.id = 'ares-role-workspaces-style';
    style.textContent = adminOnlySelector() + '{display:none !important;}\n'
      + '#m-admin .ares-ws-hidden{display:none !important;}\n';
    (document.head || document.documentElement).appendChild(style);
  }

  /* Seitenleiste: nur erlaubte Bereiche; Ueberschriften ohne sichtbaren Bereich weg. */
  function applyNavigation(current) {
    var buttons = document.querySelectorAll('#m-admin .admin-sec-btn');
    var visibleByCategory = {};
    Array.prototype.forEach.call(buttons, function (btn) {
      var secId = 'sec-' + String(btn.id || '').replace(/^asec-/, '');
      var show = allowed(secId, current);
      btn.classList.toggle('ares-ws-hidden', !show);
      var cat = btn.getAttribute('data-admin-category') || '';
      if (show) visibleByCategory[cat] = true;
    });
    Array.prototype.forEach.call(document.querySelectorAll('#m-admin .admin-nav-label'), function (label) {
      var cat = label.getAttribute('data-admin-category') || '';
      label.classList.toggle('ares-ws-hidden', !visibleByCategory[cat]);
    });
  }

  function applyAdminButton(current) {
    var btn = document.getElementById('btn-admin-open');
    if (!btn) return;
    btn.style.display = sectionsFor(current).length ? 'inline-block' : 'none';
    // H-212: "Team" (GET /users, /tenants/me) ist Firmen-Administration; die
    // Plattformrolle verwaltet Mitarbeitende ueber "Firmen" (Provisioning).
    var team = document.getElementById('btn-team');
    if (team && current === 'super_admin' && team.style.display !== 'none') team.style.display = 'none';
  }

  function applyRoleNote(current) {
    var note = document.getElementById('ares-role-pm-note');
    var text = ROLE_WORKSPACES.role_notes[current];
    if (note && text && note.textContent !== text) note.textContent = text;
  }

  function apply() {
    var current = role();
    ensureStyle();
    applyAdminButton(current);
    applyRoleNote(current);
    document.body.classList.toggle('ares-ws-limited', !!current && current !== 'admin');
    applyNavigation(current);
  }

  /* Module haengen eigene Bereiche erst spaeter ein: sofort neu einordnen. */
  var observed = null;
  function observeSidebar() {
    var sidebar = document.querySelector('#m-admin .admin-sidebar');
    if (!sidebar || sidebar === observed || typeof MutationObserver !== 'function') return;
    observed = sidebar;
    new MutationObserver(function () { applyNavigation(role()); })
      .observe(sidebar, { childList: true, subtree: true });
  }

  /* Bereichswechsel: ein nicht erlaubter Bereich oeffnet den ersten erlaubten. */
  function wrapShowSection() {
    var original = window.adminShowSection;
    if (typeof original !== 'function' || original.__ws) return;
    var wrapped = function (secId) {
      var current = role();
      if (!allowed(secId, current)) {
        var first = startSection(current);
        if (!first) return undefined;
        secId = first;
      }
      return original.call(this, secId);
    };
    wrapped.__ws = true;
    window.adminShowSection = wrapped;
  }

  /* Oeffnen: der Admin wie bisher; andere Rollen laden nur ihre Bereiche
     (keine Aufrufe, die der Server ohnehin mit 403 beantworten wuerde). */
  function wrapOpenModal() {
    var original = window.openAdminModal;
    if (typeof original !== 'function' || original.__ws) return;
    var wrapped = async function () {
      var current = role();
      apply();
      if (current === 'admin') {
        var result = await original.apply(this, arguments);
        applyNavigation(current);
        return result;
      }
      var mine = sectionsFor(current);
      if (!mine.length) return undefined;
      /* global om, ensureAdminCapitalMarketBindings, getInputValue,
         loadAdminCapitalMarketAssumptionDefaults, loadAdminCapitalMarketAssumptions,
         normalizeVisibleMojibake */
      om('m-admin');
      applyNavigation(current);
      window.adminShowSection(startSection(current));
      if (mine.indexOf('sec-cma') !== -1) {
        try {
          ensureAdminCapitalMarketBindings();
          if (!getInputValue('admin-cma-name').trim()) loadAdminCapitalMarketAssumptionDefaults(true);
          await loadAdminCapitalMarketAssumptions(false);
        } catch (_err) {
          // Fehler zeigt die Maske selbst an
        }
      }
      try { normalizeVisibleMojibake(document.getElementById('m-admin') || document.body); } catch (_err) { /* optional */ }
      return undefined;
    };
    wrapped.__ws = true;
    window.openAdminModal = wrapped;
  }

  window.AresRoleWorkspaces = {
    table: ROLE_WORKSPACES, sectionsFor: sectionsFor, startSection: startSection, allowed: allowed, apply: apply,
    installationScope: installation
  };

  function tick() {
    loadInstallationScope();
    wrapShowSection();
    wrapOpenModal();
    observeSidebar();
    apply();
  }
  function start() {
    tick();
    setInterval(tick, 1000);
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
  else start();
})();
