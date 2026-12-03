/*
 * H-218 C-G1-14 (SG1-F): Oeffnen der Reporting-/Editor-Ansichten OHNE Token in
 * der URL.
 *
 * - Desktop (window.desktop vorhanden): window.open der tokenfreien URL; der
 *   Main-Prozess faengt sie ab und oeffnet ein abgeschottetes Ares-Fenster. Der
 *   Token verlaesst den Main-Prozess nie -- diese Seite beantwortet im Desktop
 *   deshalb auch keine Token-Anfragen.
 * - Browser-Betrieb (gleicher Origin wie die Reporting-App): Oeffnen mit
 *   'noopener' (kein opener-Verweis, keine Kopie des sessionStorage samt
 *   Refresh-Token in den neuen Tab). Jeder Klick erzeugt einen zufaelligen
 *   Einmalwert als Fenstername ('ares-subapp-<hex>', kein Geheimnis mit
 *   Rechten). Die Ansicht fragt mit diesem Wert ueber den origin-gebundenen
 *   BroadcastChannel; beantwortet wird nur ein offener Wert, genau einmal und
 *   nur innerhalb von 30 Sekunden. Der Token steht nie in URL, Verlauf oder
 *   Startargument und wird dort nur im Speicher gehalten.
 */
(function () {
  'use strict';
  if (typeof window === 'undefined') return;

  var CHANNEL = 'ares-subapp-handoff';
  var REQUEST = 'ares-subapp-token-request';
  var REPLY = 'ares-subapp-token';
  var PREFIX = 'ares-subapp-';
  var WINDOW_MS = 30000;
  var pending = [];
  var channel = null;

  function isDesktop() { return !!(window.desktop && typeof window.desktop.getAuthToken === 'function'); }

  function onRequest(event) {
    var data = event && event.data;
    if (isDesktop() || !data || data.type !== REQUEST || typeof data.nonce !== 'string') return;
    var now = Date.now();
    pending = pending.filter(function (p) { return now - p.at < WINDOW_MS; });
    var match = pending.filter(function (p) { return p.nonce === data.nonce; })[0];
    if (!match) return;
    pending = pending.filter(function (p) { return p !== match; });
    var token = '';
    try { token = window.sessionStorage.getItem('ares.token') || ''; } catch (e) { token = ''; }
    channel.postMessage({ type: REPLY, nonce: match.nonce, token: token });
  }

  function nonce() {
    var bytes = new Uint8Array(16);
    window.crypto.getRandomValues(bytes);
    return Array.prototype.map.call(bytes, function (b) { return ('0' + b.toString(16)).slice(-2); }).join('');
  }

  function ensureChannel() {
    if (channel || typeof window.BroadcastChannel !== 'function') return channel;
    channel = new window.BroadcastChannel(CHANNEL);
    channel.onmessage = onRequest;
    return channel;
  }

  function openSubApp(url) {
    if (isDesktop() || !ensureChannel()) { window.open(url, '_blank', 'noopener'); return; }
    var value = nonce();
    pending.push({ nonce: value, at: Date.now() });
    window.open(url, PREFIX + value, 'noopener');
  }

  window.aresOpenSubApp = openSubApp;
})();
