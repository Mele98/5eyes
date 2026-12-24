(function () {
  async function resolveBaseUrl() {
    if (window.desktop && typeof window.desktop.getBackendBaseUrl === 'function') {
      return window.desktop.getBackendBaseUrl();
    }
    // Browser-Hosting (Tunnel/Server, 2026-06-18): ohne Electron-Bridge wird die
    // App ueber das Backend ausgeliefert -> die API ist SAME-ORIGIN wie das HTML,
    // NICHT 127.0.0.1 (das waere der localhost des Remote-Browsers -> "Backend
    // nicht erreichbar"). Nur der echte file://-Electron-Dev-Fall faellt auf
    // 127.0.0.1:8000 zurueck.
    if (typeof window !== 'undefined' && window.location &&
        (window.location.protocol === 'http:' || window.location.protocol === 'https:')) {
      return window.location.origin;
    }
    return 'http://127.0.0.1:8000';
  }

  async function apiFetch(path, options) {
    const baseUrl = await resolveBaseUrl();
    const response = await fetch(`${baseUrl}${path}`, options);
    if (!response.ok) {
      const text = await response.text();
      throw new Error(`API ${response.status}: ${text}`);
    }
    const contentType = response.headers.get('content-type') || '';
    if (contentType.includes('application/json')) {
      return response.json();
    }
    return response.text();
  }

  async function getBackendRuntime() {
    if (window.desktop && typeof window.desktop.getBackendRuntime === 'function') {
      return window.desktop.getBackendRuntime();
    }
    return { host: '127.0.0.1', port: 8000, baseUrl: await resolveBaseUrl() };
  }

  async function getUpdateState() {
    if (window.desktop && typeof window.desktop.getUpdateState === 'function') {
      return window.desktop.getUpdateState();
    }
    return { enabled: false, checking: false, available: false, downloaded: false };
  }

  async function checkForUpdates() {
    if (window.desktop && typeof window.desktop.checkForUpdates === 'function') {
      return window.desktop.checkForUpdates();
    }
    return { enabled: false, message: 'Desktop auto-update unavailable in browser mode.' };
  }

  async function installDownloadedUpdate() {
    if (window.desktop && typeof window.desktop.installDownloadedUpdate === 'function') {
      return window.desktop.installDownloadedUpdate();
    }
    return { ok: false, message: 'Desktop auto-update unavailable in browser mode.' };
  }

  window.AresAPI = {
    resolveBaseUrl,
    getBackendRuntime,
    apiFetch,
    updates: {
      getState: getUpdateState,
      check: checkForUpdates,
      install: installDownloadedUpdate,
    },
  };
})();

// H-180 (EXE-03): Version/Build-Kennung im Anmeldefenster. Eigenes Modul
// (frontend/build-info.js), nachgeladen statt im Monolithen eingebunden
// (Groessenbudget von ares.html).
(function () {
  if (typeof document === 'undefined' || typeof document.createElement !== 'function') return;
  var script = document.createElement('script');
  script.src = './build-info.js';
  script.defer = true;
  (document.head || document.documentElement).appendChild(script);
})();

// H-180 Paket ROL (ROL-04/-05/-06): Rollenanzeige (Lesend ohne Schreibknoepfe,
// Portfolio Management ohne Kundenmaske, Freigabe-Inbox fuer Admin/Pruefperson).
// Eigenes Modul (frontend/role-ui.js), nachgeladen wie build-info.js.
(function () {
  if (typeof document === 'undefined' || typeof document.createElement !== 'function') return;
  var script = document.createElement('script');
  script.src = './role-ui.js';
  script.defer = true;
  (document.head || document.documentElement).appendChild(script);
})();

// H-224: Sitzungsschutz (Rolle "Lesend" sendet keine Schreibaufrufe; Leerlauf-
// Sperre nach 30 Minuten). Eigenes Modul (frontend/session-security.js).
(function () {
  if (typeof document === 'undefined' || typeof document.createElement !== 'function') return;
  var script = document.createElement('script');
  script.src = './session-security.js';
  script.defer = true;
  (document.head || document.documentElement).appendChild(script);
})();

// H-210: Arbeitsbereich pro Rolle in der System-Administration (PM/CIO sieht
// Kapitalmarktannahmen, Jurisdiktionen und IC-Freigabe). Eigenes Modul
// (frontend/role-workspaces.js); der Server sperrt unabhaengig davon.
(function () {
  if (typeof document === 'undefined' || typeof document.createElement !== 'function') return;
  var script = document.createElement('script');
  script.src = './role-workspaces.js';
  script.defer = true;
  (document.head || document.documentElement).appendChild(script);
})();

// H-211: ruhige Oberflaeche (Kontomenue, Schrittnamen, Ein-Zeilen-Hinweis,
// keine doppelten Knoepfe, eingeklappte Ablage). Eigenes Modul
// (frontend/hud-calm.js); reine Darstellung, keine Fachlogik.
(function () {
  if (typeof document === 'undefined' || typeof document.createElement !== 'function') return;
  var script = document.createElement('script');
  script.src = './hud-calm.js';
  script.defer = true;
  (document.head || document.documentElement).appendChild(script);
})();

// H285-06: Auswertung des Risikoprofils zeigt berechneten und uebersteuerten
// (wirksamen) Wert getrennt (frontend/risk-score-display.js), reine Darstellung.
(function () {
  if (typeof document === 'undefined' || typeof document.createElement !== 'function') return;
  var script = document.createElement('script');
  script.src = './risk-score-display.js';
  script.defer = true;
  (document.head || document.documentElement).appendChild(script);
})();

// H-213: Abschlusspflichten des Beraters (Art. 15 FIDLEG, Kundenbestaetigung W033)
// direkt auf der Seite Portfolio statt nur in der Administration.
(function () {
  if (typeof document === 'undefined' || typeof document.createElement !== 'function') return;
  var script = document.createElement('script');
  script.src = './advisor-closing.js';
  script.defer = true;
  (document.head || document.documentElement).appendChild(script);
})();

// H-214: nur lesende Bereitschaftsanzeige des Produktuniversums (Firma: Admin/PM;
// Mandat: Karte auf "Portfolio", wenn nicht bereit).
(function () {
  if (typeof document === 'undefined' || typeof document.createElement !== 'function') return;
  var script = document.createElement('script');
  script.src = './universe-readiness.js';
  script.defer = true;
  (document.head || document.documentElement).appendChild(script);
})();

// UX-06: Portfolio aus einem Zustand (Kopf, Mehr-Menue, Hinweis); ein Seitenbesuch
// liest nur, ein Lauf startet nur auf den Klick "Portfolio generieren".
(function () {
  if (typeof document === 'undefined' || typeof document.createElement !== 'function') return;
  var script = document.createElement('script');
  script.src = './portfolio-state.js';
  script.defer = true;
  (document.head || document.documentElement).appendChild(script);
})();

// H-299 P2: Cashflow-Startdatum (Vorbelegung laufender Monat, "läuft bereits", einmalig nicht in der Vergangenheit).
(function () {
  if (typeof document === 'undefined' || typeof document.createElement !== 'function') return;
  var script = document.createElement('script');
  script.src = './cashflow-start.js';
  script.defer = true;
  (document.head || document.documentElement).appendChild(script);
})();

// H-215: Vorabpruefung "Vertretung erfassen" (deutsche Meldung statt 422).
(function () {
  if (typeof document === 'undefined' || typeof document.createElement !== 'function') return;
  var script = document.createElement('script');
  script.src = './representation-form-check.js';
  script.defer = true;
  (document.head || document.documentElement).appendChild(script);
})();

// UX-07: Stammdaten -- eigene Aufgaben zuerst, Administration getrennt, Gruende
// genau einmal (frontend/stammdaten-tasks.js); nur lesend.
(function () {
  if (typeof document === 'undefined' || typeof document.createElement !== 'function') return;
  var script = document.createElement('script');
  script.src = './stammdaten-tasks.js';
  script.defer = true;
  (document.head || document.documentElement).appendChild(script);
})();

// H-299 P1: KYC und Vertretung auf den Stammdaten kompakt (Sperrgruende bleiben sichtbar).
(function () {
  if (typeof document === 'undefined' || typeof document.createElement !== 'function') return;
  var script = document.createElement('script');
  script.src = './kyc-compact.js';
  script.defer = true;
  (document.head || document.documentElement).appendChild(script);
})();

// H-219 C-G1-20: 2FA-Verwaltung nur mit aktuellem Passwort (frische Wiederanmeldung).
(function () {
  if (typeof document === 'undefined' || typeof document.createElement !== 'function') return;
  var script = document.createElement('script');
  script.src = './twofa-reauth.js';
  script.defer = true;
  (document.head || document.documentElement).appendChild(script);
})();

// K-44 / UX-03: "Passwort vergessen?" als Ansicht in der Anmeldung (nicht dahinter).
(function () {
  if (typeof document === 'undefined' || typeof document.createElement !== 'function') return;
  var script = document.createElement('script');
  script.src = './login-password-help.js';
  script.defer = true;
  (document.head || document.documentElement).appendChild(script);
})();

// K-45 / UX-04: Anmeldung mit Ersatzcode (Backup-Code, 11 Zeichen).
(function () {
  if (typeof document === 'undefined' || typeof document.createElement !== 'function') return;
  var script = document.createElement('script');
  script.src = './twofa-login-backup.js';
  script.defer = true;
  (document.head || document.documentElement).appendChild(script);
})();

// K-P2 (H-282): freiwilliger Passwortwechsel im Kontomenue (POST /auth/change-password).
(function () {
  if (typeof document === 'undefined' || typeof document.createElement !== 'function') return;
  var script = document.createElement('script');
  script.src = './password-change.js';
  script.defer = true;
  (document.head || document.documentElement).appendChild(script);
})();

// H-299 P5: gespeicherte Nachhaltigkeitspraeferenz im Fragebogen eintragen (nach Speichern/Neuladen).
(function () {
  if (typeof document === 'undefined' || typeof document.createElement !== 'function') return;
  var script = document.createElement('script');
  script.src = './sust-prefill.js';
  script.defer = true;
  (document.head || document.documentElement).appendChild(script);
})();

// H-299 P4: Zielerfassung gruppiert, "Ist das Ziel sicher?" statt Prozentfeld.
(function () {
  if (typeof document === 'undefined' || typeof document.createElement !== 'function') return;
  var script = document.createElement('script');
  script.src = './goal-form.js';
  script.defer = true;
  (document.head || document.documentElement).appendChild(script);
})();

// H-299 P3: automatisch erzeugte Cashflows anpassen (uebernehmen, zuruecksetzen).
(function () {
  if (typeof document === 'undefined' || typeof document.createElement !== 'function') return;
  var script = document.createElement('script');
  script.src = './derived-cashflow-adjust.js';
  script.defer = true;
  (document.head || document.documentElement).appendChild(script);
})();

// H-218 C-G1-14: Reporting-/Editor-Ansichten ohne Token in der URL oeffnen.
(function () {
  if (typeof document === 'undefined' || typeof document.createElement !== 'function') return;
  var script = document.createElement('script');
  script.src = './subapp-handoff.js';
  script.defer = true;
  (document.head || document.documentElement).appendChild(script);
})();

// H-283 UX-01: Stammdaten zeigen die Nachhaltigkeits-Kundenantwort getrennt von
// den Strategie-Voreinstellungen (frontend/esg-answer-summary.js), nur lesend.
(function () {
  if (typeof document === 'undefined' || typeof document.createElement !== 'function') return;
  var script = document.createElement('script');
  script.src = './esg-answer-summary.js';
  script.defer = true;
  (document.head || document.documentElement).appendChild(script);
})();

// H-283 UX-02: Review nennt eine Anlagestrategie nur mit passendem Strategie-
// ergebnis (Status Entwurf/veraltet/freigegeben); Risikoprofil und Planungs-
// horizont getrennt (frontend/strategy-statement.js), reine Darstellung.
(function () {
  if (typeof document === 'undefined' || typeof document.createElement !== 'function') return;
  var script = document.createElement('script');
  script.src = './strategy-statement.js';
  script.defer = true;
  (document.head || document.documentElement).appendChild(script);
})();

// H-283 UX-05: Risikoseite -- Auswertung unter den Fragebogen, sobald die
// Inhaltsbreite nicht fuer beide Karten reicht (frontend/risk-page-layout.js).
(function () {
  if (typeof document === 'undefined' || typeof document.createElement !== 'function') return;
  var script = document.createElement('script');
  script.src = './risk-page-layout.js';
  script.defer = true;
  (document.head || document.documentElement).appendChild(script);
})();
