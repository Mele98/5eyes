/*
 * H-211 Ruhige Oberflaeche (Owner-Auftrag 2026-11-29: "die Software erschlaegt
 * Kunde und Kundenberater"). Reine Darstellungs-Schicht, nachgeladen wie
 * role-workspaces.js (Monolith-Budget 0). Es wird nichts entfernt, nur
 * geordnet:
 *
 *  1. Kontomenue: Darstellung, 2FA, Kalender und Abmelden wandern in EIN Menue
 *     rechts oben (dieselben Knoepfe mit denselben IDs/Handlern, nur
 *     umgehaengt). Die Kopfzeile behaelt Aktualisieren, Ansicht, + Mandat und
 *     die rollenabhaengigen Knoepfe.
 *  2. Schritte 1-7 tragen ihren Namen, sobald er in die Leiste passt (live
 *     gemessen je Rolle/Knopfzahl, im selben Frame, kein Flackern); sonst
 *     bleibt der Kompaktmodus mit Nummern (vorher ab 1440 px immer Nummern).
 *  3. Hinweis "Datenuebermittlung pausiert": eine Zeile, Klick klappt auf.
 *     Der Text bleibt vollstaendig im DOM (role=alert), nichts wird verborgen.
 *  4. Doppelte Knoepfe: "Weiter"-Knoepfe im Seitenkopf, die in der Fusszeile
 *     identisch stehen, und die Cashflow-Erfassungsknoepfe, die in den Karten
 *     identisch stehen, werden im Kopf ausgeblendet.
 *  5. Neue Mandate ohne Strategie: die leeren Kennzahl-Kacheln im Review sind
 *     ausgeblendet, bis eine Strategie existiert (die Hinweiskarte bleibt).
 *  6. Dokumentenablage in den Stammdaten ist eingeklappt (Klick auf den Kopf
 *     klappt auf/zu).
 *  7. Kleine Kundenregister (bis 15 Mandate) zeigen alle Mandate direkt; die
 *     A-Z-Leiste und "Alle anzeigen/Ausblenden" erscheinen erst ab 16 Mandaten.
 *  8. "Kundengespraech": ein Knopf blendet alles aus, was der Kunde neben dem
 *     Berater nicht sehen soll oder nicht braucht -- Kundenliste (Namen anderer
 *     Kunden!), interne Hinweise, Konto/Administration und Werkzeugmenues.
 *     Schritte, Seitenkopf (mit dem eigenen Mandat) und Inhalte bleiben.
 *     Nie gespeichert: jede Sitzung startet im normalen Arbeitsmodus.
 *     H-282 P2-6: interne Sperrgruende (Pruefbefunde mit "Zu tun", Reason-Codes,
 *     Einrichtungshinweise, rohe Fehlermeldungen) werden im Gespraech durch einen
 *     ruhigen Satz ersetzt; im Arbeitsmodus bleiben sie fuer den Berater sichtbar.
 *
 * Fachliche Inhalte (Risikoprofil-Fragen, Kundenmaske, Zahlen) bleiben
 * unveraendert. Der Server sperrt unabhaengig von dieser Darstellung.
 */
(function () {
  'use strict';
  if (typeof document === 'undefined' || typeof window === 'undefined') return;
  if (window.AresHudCalm) return;

  var MENU_ITEMS = ['btn-theme-toggle', 'btn-2fa', 'btn-cal-feed', 'btn-logout'];
  var SMALL_REGISTER = 15;
  var TALK_ROLES = ['advisor', 'admin'];

  function byId(id) { return document.getElementById(id); }

  function user() {
    /* global currentUser */  // Monolith: let currentUser (nicht auf window)
    return (typeof currentUser !== 'undefined' && currentUser) || null;
  }

  function css() {
    if (byId('hc-css') || !document.head) return;
    var st = document.createElement('style');
    st.id = 'hc-css';
    st.textContent = ''
      // 1. Kontomenue
      + '.topbar .tr{position:relative}'
      + '#hc-user-menu{position:absolute;top:44px;right:10px;min-width:220px;background:var(--surface,#fff);'
      + 'border:1px solid var(--b1,#d8dde6);border-radius:var(--r2,8px);box-shadow:0 10px 30px rgba(0,0,0,.18);'
      + 'padding:6px;z-index:1000;display:flex;flex-direction:column;gap:2px}'
      + '#hc-user-menu[hidden]{display:none}'
      + '#hc-user-menu .hc-who{font-size:12px;color:var(--n5,#667);padding:6px 10px 8px;border-bottom:1px solid var(--b1,#e3e6ec);margin-bottom:4px}'
      + '#hc-user-menu .t-btn{display:block;width:100%;text-align:left;background:transparent!important;'
      + 'color:var(--n8,#1b2433)!important;padding:8px 10px!important;font-weight:500;border-radius:6px}'
      + '#hc-user-menu .t-btn:hover,#hc-user-menu .t-btn:focus-visible{background:var(--n1,#f1f3f7)!important}'
      + '#hc-user-menu #btn-theme-toggle::after{content:"  Hell / Dunkel"}'
      + '#hc-user-menu #btn-2fa::before{content:"Zwei-Faktor-Anmeldung ("}#hc-user-menu #btn-2fa::after{content:")"}'
      + '#hc-user-menu #btn-cal-feed::after{content:" (Outlook-Abo)"}'
      + '#btn-user-menu{min-width:40px}'
      // 2. Schritte mit Namen, wenn sie passen (ueberschreibt den Kompaktmodus)
      + 'body.hc-steps-full .topbar .tnav .tstep:not(.active){font-size:11px;gap:4px;padding:0 7px}'
      + 'body.hc-steps-full .topbar .tnav .tstep:not(.active) .sn{font-size:10px}'
      + 'body.hc-steps-full .topbar .tnav .tstep.active{font-size:11px}'
      // nur Farben animieren: eine animierte Schriftgroesse verfaelscht die Messung
      + '.topbar .tnav .tstep{transition:color .15s,border-color .15s,background-color .15s}'
      // 3. Ein-Zeilen-Hinweis
      + '#pg-egress-banner:not(.hc-open){white-space:nowrap;overflow:hidden;text-overflow:ellipsis;cursor:pointer;max-height:30px}'
      + '#pg-egress-banner.hc-open{white-space:normal}'
      // UX-07: rechts fest reservierter Knopf "Details" (nie mit dem Text abgeschnitten)
      + '#pg-egress-banner{padding-right:104px!important}'
      + '#hc-egress-toggle{position:absolute;top:4px;right:10px;font-size:12px;line-height:1.3;padding:2px 10px;'
      + 'border:1px solid currentColor;border-radius:999px;background:var(--surface,#fff);color:inherit;cursor:pointer;white-space:nowrap}'
      // 5. leere Kennzahlen im Review ohne Strategie
      + '#page-rv:has(#rv-hero[data-rv-mask="none"]) .rv-cockpit-grid,'
      + '#page-rv:has(#rv-hero[data-rv-mask="none"]) .rv-cockpit-tile:has(#rv-goal-achievability-list),'
      + '#page-rv:has(#rv-hero[data-rv-mask="none"]) .rv-final-kpis{display:none!important}'
      + '#page-rv:has(#rv-hero[data-rv-mask="none"]) .rv-review-overview>#sr-riskprofile-card{grid-column:1/-1}'
      // 6. Dokumentenablage einklappbar
      + '.hc-collapsible>.chd{cursor:pointer;user-select:none}'
      + '.hc-collapsible>.chd .hc-chev{margin-left:auto;font-size:12px;color:var(--n5,#667)}'
      + '.hc-collapsible.hc-closed>.cbody{display:none}'
      // 7. A-Z-Leiste erst bei groesseren Registern
      + 'body.hc-small-register #sb-az,body.hc-small-register #pb{display:none}'
      // 8. Kundengespraech
      + 'body.hc-talk .layout>.sidebar,body.hc-talk #pg-egress-banner,body.hc-talk #btn-user-menu,'
      + 'body.hc-talk #hc-user-menu,body.hc-talk #btn-mask-refresh,body.hc-talk #btn-admin-open,'
      + 'body.hc-talk #btn-team,body.hc-talk #btn-prov,body.hc-talk #btn-publication-inbox,'
      + 'body.hc-talk #btn-presentation-mode-toggle,body.hc-talk .topbar .tr>button[x-click="om(\'m-nc\')"],'
      + 'body.hc-talk .ph-more,body.hc-talk #current-user-label{display:none!important}'
      + 'body.hc-talk .layout{margin-top:48px!important;height:calc(100vh - 48px)!important}'
      + '.app-notice[data-hc-talk-hidden]{display:none!important}'
      + '#btn-client-talk.hc-on{background:var(--g4)!important;color:var(--chrome-n8)!important}'
      // 4. doppelte Knoepfe
      + '.hc-dup{display:none!important}'
      // 8b. Kundengespraech ohne interne Sperrgruende (H-282 P2-6)
      // Interne Sperrtexte tragen data-internal-block (client-compliance.js,
      // stammdaten-tasks.js): unabhaengig von Inline-Stil und DOM-Lage (<details>).
      + 'body.hc-talk [data-internal-block],'
      + 'body.hc-talk [data-reason-code],body.hc-talk #ur-mandate-card,'
      + 'body.hc-talk #po-status[style*="neg-lt"]{display:none!important}'
      + '.hc-talk-calm{display:none}'
      + 'body.hc-talk .hc-talk-calm:not([hidden]){display:block;font-size:12px;color:var(--n6);margin:4px 0 8px}';
    document.head.appendChild(st);
  }

  // ---------------------------------------------------------------- 1. Kontomenue
  function initials() {
    var u = user();
    var name = String((u && (u.full_name || u.username)) || '').trim();
    if (!name) return 'Konto';
    var parts = name.replace(/\(.*?\)/g, '').trim().split(/\s+/).filter(Boolean);
    var ini = parts.length > 1 ? parts[0][0] + parts[parts.length - 1][0] : name.slice(0, 2);
    return ini.toUpperCase();
  }

  function closeMenu() {
    var menu = byId('hc-user-menu'), btn = byId('btn-user-menu');
    if (menu) menu.hidden = true;
    if (btn) btn.setAttribute('aria-expanded', 'false');
  }

  function toggleMenu(ev) {
    if (ev) ev.stopPropagation();
    var menu = byId('hc-user-menu'), btn = byId('btn-user-menu');
    if (!menu || !btn) return;
    var open = menu.hidden;
    menu.hidden = !open;
    btn.setAttribute('aria-expanded', open ? 'true' : 'false');
    if (open) {
      var first = Array.prototype.find.call(menu.querySelectorAll('button'), function (b) {
        return b.style.display !== 'none';
      });
      if (first && first.focus) first.focus();
    }
  }

  function ensureMenu() {
    var logout = byId('btn-logout');
    if (!logout || !logout.parentNode) return;
    var bar = logout.closest ? logout.closest('.tr') : null;
    if (!bar && byId('hc-user-menu')) bar = byId('hc-user-menu').parentNode;
    if (!bar) return;
    var btn = byId('btn-user-menu');
    var menu = byId('hc-user-menu');
    if (!btn) {
      btn = document.createElement('button');
      btn.type = 'button';
      btn.id = 'btn-user-menu';
      btn.className = 't-btn';
      btn.setAttribute('aria-haspopup', 'menu');
      btn.setAttribute('aria-expanded', 'false');
      btn.title = 'Konto: Darstellung, Zwei-Faktor-Anmeldung, Kalender, Abmelden';
      btn.style.cssText = 'background:rgba(201,168,76,0.12);color:var(--g4)';
      btn.addEventListener('click', toggleMenu);
      bar.appendChild(btn);
    }
    if (!menu) {
      menu = document.createElement('div');
      menu.id = 'hc-user-menu';
      menu.setAttribute('role', 'menu');
      menu.hidden = true;
      var who = document.createElement('div');
      who.className = 'hc-who';
      who.id = 'hc-user-menu-who';
      menu.appendChild(who);
      menu.addEventListener('click', function (ev) {
        var t = ev.target && ev.target.closest ? ev.target.closest('button') : null;
        if (t) setTimeout(closeMenu, 0);
      });
      bar.appendChild(menu);
    }
    MENU_ITEMS.forEach(function (id) {
      var el = byId(id);
      if (el && el.parentNode !== menu) {
        el.setAttribute('role', 'menuitem');
        menu.appendChild(el);
      }
    });
    // Freigabe-Inbox der Pruefperson (role-ui.js haengt sie vor "Abmelden"):
    // gehoert sichtbar in die Kopfzeile, nicht ins Menue.
    var inbox = byId('btn-publication-inbox');
    if (inbox && inbox.parentNode === menu) bar.insertBefore(inbox, btn);
    var loggedIn = !!user() && logout.style.display !== 'none';
    btn.style.display = loggedIn ? '' : 'none';
    if (!loggedIn) closeMenu();
    var label = initials();
    if (btn.textContent !== label + ' ▾') btn.textContent = label + ' ▾';
    var who = byId('hc-user-menu-who');
    var u = user();
    if (who) who.textContent = u ? ((u.full_name || u.username || '') + (u.role ? ' · ' + roleLabel(u.role) : '')) : '';
  }

  function roleLabel(role) {
    return ({
      advisor: 'Beratung', admin: 'Firmen-Admin', super_admin: 'Plattform-Betrieb',
      portfolio_management: 'Portfolio Management', readonly: 'Lesend', compliance_reviewer: 'Prüfperson'
    })[role] || role;
  }

  // ---------------------------------------------------------------- 2. Schrittnamen
  function fitSteps() {
    var nav = document.querySelector('.topbar .tnav');
    if (!nav || !document.body) return;
    // Messen mit Namen; passt es nicht, sofort zurueck (synchron, vor dem
    // naechsten Zeichnen -- kein sichtbares Umschalten).
    document.body.classList.add('hc-steps-full');
    if (nav.scrollWidth > nav.clientWidth + 1) document.body.classList.remove('hc-steps-full');
  }

  // ---------------------------------------------------------------- 8. Kundengespraech
  // H-212 C-H212-957-02: Eintritt nur ohne offene Fenster (ein vor dem Klick
  // geoeffnetes Fenster koennte Daten eines anderen Kunden zeigen). Fail-closed:
  // nicht schliessen (keine ungespeicherten Eingaben verwerfen), sondern den
  // Eintritt verweigern und den Grund nennen.
  function setTalk(on) {
    var openOverlays = on ? Array.prototype.filter.call(document.querySelectorAll('.overlay.open'), function (o) {
      return o.getClientRects().length > 0;
    }) : [];
    if (on && openOverlays.length) {
      if (typeof window.showAppNotice === 'function') {
        window.showAppNotice({ level: 'warn', message: 'Kundengespräch: Bitte zuerst alle offenen Fenster schliessen.' });
      }
      on = false;
    }
    if (on) {
      // bereits angezeigte Meldungen (toast) koennen einen anderen Kunden nennen:
      // ausblenden; neue Meldungen waehrend des Gespraechs betreffen das aktive Mandat.
      Array.prototype.forEach.call(document.querySelectorAll('#app-notice-stack .app-notice'), function (n) {
        n.setAttribute('data-hc-talk-hidden', '1');
      });
    }
    document.body.classList.toggle('hc-talk', !!on);
    try { fitSteps(); } catch (e) { /* ohne Leiste */ }
    // Statuszeile der Publikation ohne bzw. wieder mit internem Sperrgrund (allocation-publication.js)
    try { if (typeof window.renderAllocationPublication === 'function') window.renderAllocationPublication(); } catch (e) { /* ohne Strategie */ }
    var btn = byId('btn-client-talk');
    if (!btn) return;
    btn.classList.toggle('hc-on', !!on);
    btn.setAttribute('aria-pressed', on ? 'true' : 'false');
    var text = on ? 'Gespräch beenden' : 'Gespräch';
    if (btn.textContent !== text) btn.textContent = text;
    btn.title = on
      ? 'Kundengespräch beenden: zurück zur Arbeitsansicht (Kundenliste, Hinweise, Werkzeuge)'
      : 'Kundengespräch: Ansicht ohne Kundenliste, interne Hinweise und Werkzeuge';
  }

  function ensureTalkButton() {
    var anchor = byId('btn-presentation-mode-toggle');
    var bar = anchor && anchor.parentNode;
    if (!bar) return;
    var btn = byId('btn-client-talk');
    if (!btn) {
      btn = document.createElement('button');
      btn.type = 'button';
      btn.id = 'btn-client-talk';
      btn.className = 't-btn';
      btn.style.cssText = 'background:rgba(201,168,76,0.12);color:var(--g4)';
      btn.addEventListener('click', function () { setTalk(!document.body.classList.contains('hc-talk')); });
      bar.insertBefore(btn, anchor);
      setTalk(false);
    }
    var u = user();
    var allowed = !!u && TALK_ROLES.indexOf(u.role) >= 0;
    btn.style.display = allowed ? '' : 'none';
    if (!allowed && document.body.classList.contains('hc-talk')) setTalk(false);
  }

  // ---------------------------------------------------------------- 3. Hinweis
  // UX-07: eigener Knopf, nach jedem Neuaufbau des Hinweises wieder eingesetzt.
  function syncBannerToggle(b) {
    var t = byId('hc-egress-toggle');
    if (!t || t.parentNode !== b) {
      t = document.createElement('button');
      t.type = 'button';
      t.id = 'hc-egress-toggle';
      t.setAttribute('aria-controls', 'pg-egress-banner');
      t.addEventListener('click', function (ev) {
        ev.stopPropagation();
        var host = byId('pg-egress-banner');
        if (host) { host.classList.toggle('hc-open'); syncBannerToggle(host); }
      });
      b.appendChild(t);
    }
    var open = b.classList.contains('hc-open');
    var text = open ? 'Weniger' : 'Details';
    if (t.textContent !== text) t.textContent = text;
    t.setAttribute('aria-expanded', open ? 'true' : 'false');
  }

  function bindBanner() {
    var b = byId('pg-egress-banner');
    if (b) syncBannerToggle(b);
    if (!b || b.getAttribute('data-hc') === '1') return;
    b.setAttribute('data-hc', '1');
    b.title = 'Klicken für alle Angaben';
    b.addEventListener('click', function (ev) {
      var t = ev.target;
      if (t && t.closest && (t.closest('button') || t.closest('summary'))) return;
      b.classList.toggle('hc-open');
      syncBannerToggle(b);
    });
    // "Details" aufgeklappt (Klick oder DOM): ganzer Hinweis klappt mit auf,
    // damit die technischen Angaben nie abgeschnitten sind.
    b.addEventListener('toggle', function (ev) {
      if (ev.target && ev.target.open) { b.classList.add('hc-open'); syncBannerToggle(b); }
    }, true);
  }

  // ------------------------------------------- 8b. Kundengespraech: keine internen Sperrgruende
  // H-282 P2-6: im Gespraech sah der Kunde Pruefbefunde mit "Zu tun: Berater: ..."
  // und "Ein Firmen-Admin ergaenzt ...", Sperren mit Reason-Code ("Strategie nicht
  // freigegeben [CODE]"), den Einrichtungshinweis zum Produktuniversum und rohe
  // Fehlermeldungen der Portfolio-Erstellung. Im Gespraech stehen dafuer ruhige
  // Saetze; im Arbeitsmodus bleibt alles unveraendert (Detail fuer den Berater).
  // Die Ausblendung selbst ist CSS (siehe css(), kein Aufflackern nach Neuaufbau);
  // hier nur die ruhigen Ersatzsaetze.
  var TALK_CALM = [
    { id: 'hc-calm-compliance', text: 'Vor dem Vertragsabschluss ergänzen wir gemeinsam noch einige Angaben.',
      source: function () {
        // Sperrkopf statt Liste: die Liste kann in <details> liegen (UX-07).
        return document.querySelector('#sd-client-compliance [data-internal-block="lock"]');
      } },
    { id: 'hc-calm-strategy', text: 'Die Anlagestrategie wird vor der Freigabe noch abschliessend geprüft.',
      source: function () { return byId('aa-cma-currency-guard'); } },
    { id: 'hc-calm-calc', text: 'Die Anlagestrategie wird noch berechnet.',
      source: function () { return byId('aa-calc-blocker'); } },
    { id: 'hc-calm-universe', text: 'Die Produktauswahl für Ihr Portfolio wird noch vorbereitet.',
      source: function () { return byId('ur-mandate-card'); } },
    { id: 'hc-calm-portfolio', text: 'Der Portfoliovorschlag wird noch vorbereitet.',
      source: function () {
        var s = byId('po-status');
        return s && /neg-lt/.test(s.getAttribute('style') || '') ? s : null;
      } }
  ];
  var CODE_RE = /\s*\[[A-Z][A-Z0-9_]{2,}\]/g;

  function shownInWorkMode(el) {
    return !!el && el.style.display !== 'none' && !el.hidden && !!String(el.textContent || '').trim();
  }

  function calmTalk() {
    TALK_CALM.forEach(function (c) {
      var src = c.source();
      var note = byId(c.id);
      if (!shownInWorkMode(src)) { if (note) note.hidden = true; return; }
      if (!note) {
        note = document.createElement('div');
        note.id = c.id;
        note.className = 'hc-talk-calm';
        note.setAttribute('role', 'status');
        note.textContent = c.text;
      }
      if (note.previousElementSibling !== src) src.parentNode.insertBefore(note, src.nextSibling);
      note.hidden = false;
    });
    if (!document.body.classList.contains('hc-talk')) return;
    // Meldungen waehrend des Gespraechs: Klartext bleibt, technische Codes entfallen.
    Array.prototype.forEach.call(document.querySelectorAll('#app-notice-stack .app-notice'), function (n) {
      var walker = document.createTreeWalker(n, 4, null);
      for (var t = walker.nextNode(); t; t = walker.nextNode()) {
        if (CODE_RE.test(t.nodeValue)) t.nodeValue = t.nodeValue.replace(CODE_RE, '');
        CODE_RE.lastIndex = 0;
      }
    });
  }

  // ---------------------------------------------------------------- 4. Doppelte Knoepfe
  function markDuplicates() {
    Array.prototype.forEach.call(document.querySelectorAll('.page'), function (page) {
      var head = page.querySelector('.ph .ph-r');
      if (!head) return;
      var footer = page.querySelector('.cnav');
      var footerClicks = {};
      if (footer) {
        Array.prototype.forEach.call(footer.querySelectorAll('button[x-click]'), function (b) {
          footerClicks[b.getAttribute('x-click')] = true;
        });
      }
      Array.prototype.forEach.call(head.children, function (b) {
        if (!b.matches || !b.matches('button[x-click]')) return;
        var oc = b.getAttribute('x-click');
        var dupNext = /^go\(|^goFrom/.test(oc) && footerClicks[oc];
        var dupCapture = page.id === 'page-cf' && (/^openNewCashflow\('(Income|Expense)'\)$/.test(oc) || oc === "om('m-nz')");
        if (dupNext || dupCapture) b.classList.add('hc-dup');
      });
      // UX-08: Vermoegen -- ein Einstieg je Aufgabe; der Kartenknopf, der den Kopf-
      // knopf wiederholt ("+ Position"), entfaellt (der Kopfknopf bleibt).
      if (page.id === 'page-vg') {
        var headClicks = {};
        Array.prototype.forEach.call(head.querySelectorAll('button[x-click]'), function (b) {
          headClicks[b.getAttribute('x-click')] = true;
        });
        Array.prototype.forEach.call(page.querySelectorAll('.pad .card > .chd button[x-click]'), function (b) {
          if (headClicks[b.getAttribute('x-click')]) b.classList.add('hc-dup');
        });
      }
    });
  }

  // ---------------------------------------------------------------- UX-08 Ansichtsbezeichnung
  // Schmaler Kopf (wie mandate-view.js: bis 1180 px): kurze, eindeutige Bezeichnung
  // statt "Wealthmana…"; der zugaengliche Name (aria-label/title) bleibt vollstaendig.
  var MODE_SHORT = { Wealthmanagement: 'Wealth' };
  var MODE_FULL = { Wealth: 'Wealthmanagement' };
  function syncModeLabel() {
    var btn = byId('btn-presentation-mode-toggle');
    if (!btn) return;
    var narrow = !!(window.matchMedia && window.matchMedia('(max-width:1180px)').matches);
    var t = String(btn.textContent || '').trim();
    var want = narrow ? (MODE_SHORT[t] || t) : (MODE_FULL[t] || t);
    if (t !== want) btn.textContent = want;
  }
  function hookModeLabel() {
    var o = window.updatePresentationModeToggleLabel;
    if (typeof o !== 'function' || o.__hcModeHooked) return;
    var w = function () { var r = o.apply(this, arguments); try { syncModeLabel(); } catch (e) { /* ohne Kopf */ } return r; };
    w.__hcModeHooked = true;
    window.updatePresentationModeToggleLabel = w;
  }

  // ---------------------------------------------------------------- 6. Dokumente
  function bindDocuments() {
    var hub = byId('sd-output-hub');
    var card = hub && hub.closest ? hub.closest('.card') : null;
    if (!card) return;
    var chd = card.querySelector(':scope > .chd');
    if (!chd) return;
    if (!card.classList.contains('hc-collapsible')) {
      card.classList.add('hc-collapsible', 'hc-closed');
      var chev = document.createElement('span');
      chev.className = 'hc-chev';
      chev.id = 'hc-docs-toggle';
      chd.appendChild(chev);
      chd.setAttribute('role', 'button');
      chd.setAttribute('tabindex', '0');
      var flip = function () { card.classList.toggle('hc-closed'); updateDocs(card); };
      chd.addEventListener('click', flip);
      chd.addEventListener('keydown', function (ev) {
        if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); flip(); }
      });
    }
    updateDocs(card);
  }

  function updateDocs(card) {
    var chev = byId('hc-docs-toggle');
    var chd = card.querySelector(':scope > .chd');
    if (!chev || !chd) return;
    var closed = card.classList.contains('hc-closed');
    var text = closed ? 'anzeigen ▾' : 'einklappen ▴';
    if (chev.textContent !== text) chev.textContent = text;
    chd.setAttribute('aria-expanded', closed ? 'false' : 'true');
  }

  // ---------------------------------------------------------------- 7. Register
  function syncRegister() {
    var list = byId('sbl');
    if (!list) return;
    var count = list.querySelectorAll('.client').length;
    var small = count > 0 && count <= SMALL_REGISTER;
    document.body.classList.toggle('hc-small-register', small);
    if (!small || typeof window.applyRegisterView !== 'function') return;
    // Kleine Register: ohne A-Z-Leiste und ohne Umschalter muss die Liste bei
    // leerem Suchfeld immer vollstaendig sichtbar sein (auch nach einer Suche,
    // die "Alle anzeigen" im Monolithen zuruecksetzt).
    var search = byId('client-search');
    var query = String((search && search.value) || '').trim();
    if (!query && window.registerShowAll !== true) {
      window.registerShowAll = true;
      window.applyRegisterView();
    }
  }

  // H-212 C-H212-957-01: jeder Wechsel von Person oder Rolle (auch Beratung <->
  // Admin, Abmelden, neues Konto) beendet das Kundengespraech sofort.
  var lastPrincipal = null, lastRole = null;
  function watchPrincipal() {
    var u = user();
    var principal = u ? String(u.id || u.username || '') : null;
    var currentRole = u ? String(u.role || '') : null;
    if ((principal !== lastPrincipal || currentRole !== lastRole) && document.body.classList.contains('hc-talk')) {
      setTalk(false);
    }
    lastPrincipal = principal; lastRole = currentRole;
  }

  function tick() {
    try { watchPrincipal(); } catch (e) { /* ohne Sitzung */ if (document.body.classList.contains('hc-talk')) setTalk(false); }
    try { ensureMenu(); } catch (e) { /* Kopfzeile noch nicht bereit */ }
    try { ensureTalkButton(); } catch (e) { /* Kopfzeile noch nicht bereit */ }
    try { fitSteps(); } catch (e) { /* Kopfzeile noch nicht bereit */ }
    try { bindBanner(); } catch (e) { /* ohne Hinweis */ }
    try { markDuplicates(); } catch (e) { /* Seite laedt */ }
    try { hookModeLabel(); syncModeLabel(); } catch (e) { /* Kopfzeile noch nicht bereit */ }
    try { bindDocuments(); } catch (e) { /* Stammdaten laden */ }
    try { syncRegister(); } catch (e) { /* Register laedt */ }
    try { calmTalk(); } catch (e) { /* Seite laedt */ }
  }

  function start() {
    css();
    tick();
    document.addEventListener('click', function (ev) {
      var menu = byId('hc-user-menu'), btn = byId('btn-user-menu');
      if (!menu || menu.hidden) return;
      if (menu.contains(ev.target) || (btn && btn.contains(ev.target))) return;
      closeMenu();
    });
    document.addEventListener('keydown', function (ev) {
      if (ev.key === 'Escape') {
        var menu = byId('hc-user-menu');
        if (menu && !menu.hidden) { closeMenu(); var b = byId('btn-user-menu'); if (b) b.focus(); }
      }
    });
    if (typeof MutationObserver === 'function' && document.body) {
      var pending = false;
      new MutationObserver(function () {
        if (pending) return;
        pending = true;
        setTimeout(function () { pending = false; tick(); }, 50);
      }).observe(document.body, { childList: true, subtree: true });
    }
    window.addEventListener('resize', function () {
      try { syncModeLabel(); fitSteps(); } catch (e) { /* ohne Leiste */ }
    });
    setInterval(tick, 1000);
  }

  window.AresHudCalm = {
    SMALL_REGISTER: SMALL_REGISTER,
    MENU_ITEMS: MENU_ITEMS.slice(),
    tick: tick,
    openMenu: function () { var m = byId('hc-user-menu'); if (m && m.hidden) toggleMenu(); },
    closeMenu: closeMenu,
    setTalk: setTalk
  };

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
  else start();
})();
