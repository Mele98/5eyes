/*
 * H-224 (Sicherheits- und Rollen-Vollaudit): Sitzungsschutz der Classic-Oberflaeche.
 *
 * Nachgeladen aus desktop-api.js (wie role-ui.js), nicht im Monolithen
 * (Groessenbudget von ares.html). Der Server bleibt massgeblich; hier wird nur
 * verhindert, was ohnehin abgelehnt wuerde, und die Sitzung geschuetzt.
 *
 *   1. Rolle "Lesend" (readonly): Schreibaufrufe werden gar nicht erst gesendet
 *      (vorher ~130 abgewiesene Hintergrund-Schreibversuche je Rundgang, z. B.
 *      automatische Review-Aktualisierung beim Seitenwechsel). Spiegelt
 *      services/auth.py::readonly_may_call (eigene Konto-Pfade bleiben frei).
 *   2. Leerlauf-Sperre (ASVS V3.3.2 L2): nach 30 Minuten ohne Eingabe wird die
 *      Sitzung serverseitig beendet und die Anmeldung gezeigt. Ungesicherte
 *      Eingaben bleiben unter der Sperre erhalten; meldet sich eine ANDERE
 *      Person an, setzt session-boundary.js die Oberflaeche vollstaendig zurueck.
 *   3. Zwischenablage: Geheimnisse (TOTP, Codes, Einladungslinks) nach 60 s leeren.
 */
(function (root) {
  'use strict';

  var IDLE_LIMIT_MS = 30 * 60 * 1000;
  var CHECK_EVERY_MS = 30 * 1000;
  // P2-10: Meldung ohne technischen Code; der Code steht maschinenlesbar am Fehlerobjekt.
  var READONLY_MESSAGE = 'Dieses Konto hat nur Lesezugriff und darf keine Daten ändern.';
  var READONLY_REASON = 'READONLY_SCOPE';
  var IDLE_MESSAGE = 'Aus Sicherheitsgründen nach 30 Minuten ohne Aktivität abgemeldet. Bitte erneut anmelden.';

  function user() {
    try {
      /* global currentUser */
      return typeof currentUser !== 'undefined' ? currentUser : null;
    } catch (_err) {
      return null;
    }
  }

  function readonlyMayWrite(path, current) {
    var clean = String(path || '').split('?')[0];
    if (/^\/auth\//.test(clean)) return true;
    return !!(current && current.id && clean === '/users/' + current.id + '/password');
  }

  function blockedForReadonly(path, options) {
    var current = user();
    if (!current || current.role !== 'readonly') return false;
    var method = String((options && options.method) || 'GET').toUpperCase();
    if (method === 'GET' || method === 'HEAD') return false;
    return !readonlyMayWrite(path, current);
  }

  function installReadonlyGuard(api) {
    if (!api || typeof api.fetch !== 'function' || api.__aresReadonlyGuard) return false;
    var original = api.fetch;
    api.fetch = function (path, options) {
      if (blockedForReadonly(path, options || {})) {
        var err = new Error(READONLY_MESSAGE);
        err.status = 403;
        err.detail = READONLY_MESSAGE;
        err.reasonCode = READONLY_REASON;
        err.readonlyScope = true;
        return Promise.reject(err);
      }
      return original.call(api, path, options);
    };
    api.__aresReadonlyGuard = true;
    return true;
  }

  var lastActivity = Date.now();
  var locking = false;
  function noteActivity() { lastActivity = Date.now(); }

  async function lockForIdle(api) {
    if (locking) return false;
    locking = true;
    try {
      try { await api.post('/auth/logout', {}); } catch (_err) { /* Token evtl. schon abgelaufen */ }
      await api.setToken(null);
      await api.setRefreshToken(null);
      try { currentUser = null; } catch (_err) { /* nicht deklariert */ }
      if (typeof showLogin === 'function') showLogin(IDLE_MESSAGE);
      return true;
    } finally {
      locking = false;
      lastActivity = Date.now();
    }
  }

  function idleCheck(api, now) {
    if (!user() || !api) return false;
    if ((now || Date.now()) - lastActivity < IDLE_LIMIT_MS) return false;
    lockForIdle(api);
    return true;
  }

  // 3. Zwischenablage (DSV Art. 3): TOTP-Geheimnis, Wiederherstellungscodes,
  //    Einladungslinks und die Kalender-Adresse (enthaelt ein Token) blieben
  //    dauerhaft in der Zwischenablage (Windows-Verlauf/Cloud-Sync). Nach 60 s
  //    wird sie geleert -- C-H225-02: NUR wenn sie noch exakt das von Ares
  //    kopierte Geheimnis enthaelt (readText-Vergleich). Kann der Inhalt nicht
  //    gelesen werden, wird nichts geloescht (kein fremder Inhalt geht verloren).
  //    Grenze: Kopiert der Nutzer manuell (markieren + Strg+C, Fallback
  //    "manuell markieren"), laeuft das am Wrapper vorbei und wird NICHT
  //    automatisch geleert. Den Windows-Zwischenablageverlauf leert Ares nicht.
  var CLIPBOARD_CLEAR_MS = 60 * 1000;
  var SENSITIVE_GLOBALS = ['__2faSecret', '__recoveryCodes', '__lastInviteLink', '__lastTeamInviteLink', '__calFeedUrl'];
  var pendingClear = null;
  function isSensitiveClipboardText(text) {
    var value = String(text || '');
    if (!value) return false;
    return SENSITIVE_GLOBALS.some(function (name) {
      try { return !!root[name] && String(root[name]) === value; } catch (_err) { return false; }
    });
  }
  function cancelPendingClear() {
    if (pendingClear) { clearTimeout(pendingClear); pendingClear = null; }
  }
  async function clearIfUnchanged(clipboard, write, copied) {
    // Desktop: Vergleich und Leeren im Hauptprozess; der Renderer liest nie.
    var bridge = root.desktop;
    if (bridge && typeof bridge.clearClipboardIfEquals === 'function') {
      try { await bridge.clearClipboardIfEquals(copied); } catch (_err) { /* nichts loeschen */ }
      return true;
    }
    if (typeof clipboard.readText !== 'function') return false;
    var current;
    try { current = await clipboard.readText(); } catch (_err) { return false; }
    if (String(current) !== copied) return false;
    try { await write.call(clipboard, ''); return true; } catch (_err) { return false; }
  }
  function installClipboardGuard(clipboard) {
    if (!clipboard || typeof clipboard.writeText !== 'function' || clipboard.__aresClipboardGuard) return false;
    var original = clipboard.writeText;
    clipboard.writeText = function (text) {
      cancelPendingClear();
      var result = original.call(clipboard, text);
      if (isSensitiveClipboardText(text)) {
        var copied = String(text);
        pendingClear = setTimeout(function () {
          pendingClear = null;
          return clearIfUnchanged(clipboard, original, copied);
        }, CLIPBOARD_CLEAR_MS);
      }
      return result;
    };
    clipboard.__aresClipboardGuard = true;
    return true;
  }

  var exported = {
    IDLE_LIMIT_MS: IDLE_LIMIT_MS,
    blockedForReadonly: blockedForReadonly,
    installReadonlyGuard: installReadonlyGuard,
    idleCheck: idleCheck,
    lockForIdle: lockForIdle,
    noteActivity: noteActivity,
    installClipboardGuard: installClipboardGuard,
    isSensitiveClipboardText: isSensitiveClipboardText,
    clearIfUnchanged: clearIfUnchanged,
    CLIPBOARD_CLEAR_MS: CLIPBOARD_CLEAR_MS,
    _setLastActivityForTest: function (ts) { lastActivity = ts; },
  };
  root.AresSessionSecurity = exported;

  if (typeof document === 'undefined' || typeof document.addEventListener !== 'function') return;
  ['mousedown', 'keydown', 'wheel', 'touchstart', 'mousemove'].forEach(function (name) {
    document.addEventListener(name, noteActivity, { passive: true, capture: true });
  });
  // Eigenes Kopieren (Strg+C) hebt das geplante Leeren auf.
  document.addEventListener('copy', cancelPendingClear, { capture: true });
  try { installClipboardGuard(root.navigator && root.navigator.clipboard); } catch (_err) { /* ohne Clipboard-API */ }
  function apiOrNull() {
    /* global API */
    return typeof API !== 'undefined' ? API : null;
  }
  function start() {
    installReadonlyGuard(apiOrNull());
    setInterval(function () {
      installReadonlyGuard(apiOrNull());
      idleCheck(apiOrNull());
    }, CHECK_EVERY_MS);
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
  else start();
})(typeof window !== 'undefined' ? window : globalThis);
