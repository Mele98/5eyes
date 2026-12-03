/*
 * H-218 C-G1-14 (SG1-F): Oeffnen der Reporting-/Editor-Ansichten OHNE Token in
 * der URL.
 *
 * - Desktop (window.desktop vorhanden): window.open der tokenfreien URL; der
 *   Main-Prozess faengt sie ab und oeffnet ein abgeschottetes Ares-Fenster. Der
 *   Token verlaesst den Main-Prozess nie -- diese Seite beantwortet im Desktop
 *   deshalb auch keine Token-Anfragen.
 * - Browser-Betrieb (gleicher Origin wie die Reporting-App): die Ansicht fragt
 *   ihren Opener per postMessage; geantwortet wird nur einem selbst geoeffneten
 *   Fenster mit exakt gleichem Origin, an genau diesen Origin. Der Token steht
 *   nie in URL, Verlauf oder Startargument und wird dort nur im Speicher gehalten.
 */
(function () {
  'use strict';
  if (typeof window === 'undefined') return;

  var REQUEST = 'ares-subapp-token-request';
  var REPLY = 'ares-subapp-token';
  var opened = [];

  function isDesktop() { return !!(window.desktop && typeof window.desktop.getAuthToken === 'function'); }

  function openSubApp(url) {
    if (isDesktop()) { window.open(url, '_blank'); return; }
    var child = window.open(url, '_blank');
    if (child) opened.push(child);
  }

  function onMessage(event) {
    if (isDesktop()) return;
    var data = event && event.data;
    if (!data || data.type !== REQUEST || event.origin !== window.location.origin) return;
    if (opened.indexOf(event.source) === -1) return;
    var token = '';
    try { token = window.sessionStorage.getItem('ares.token') || ''; } catch (e) { token = ''; }
    event.source.postMessage({ type: REPLY, token: token }, window.location.origin);
  }

  window.aresOpenSubApp = openSubApp;
  if (typeof window.addEventListener === 'function') window.addEventListener('message', onMessage);
})();
