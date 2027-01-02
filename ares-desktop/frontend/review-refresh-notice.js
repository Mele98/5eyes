// A1205b B6: Die Systempruefung im Review-Tab wurde nicht uebernommen
// (409 SYSTEM_REVIEW_INPUTS_CHANGED, 503 Sperrkonflikt, Netzfehler). Vorher
// schluckte refreshReviewUI() jeden Fehler mit console.warn; der Kunde sah den
// alten Trigger-Stand ohne Hinweis. Jetzt: sichtbarer Hinweis mit dem Satz des
// Servers (core/customer_terms.py, ueber AresUserMessages.apiErrorText) und --
// nur wenn der Server die Aktion anbietet (retry_action_label) -- ein Knopf,
// der die Pruefung erneut startet. Kein eigener Kundentext in diesem Modul.
// A1205c N6: Ohne Serverantwort (Netzfehler) gibt es keinen Satz des Servers;
// dann gilt der gepinnte Satz aus core/customer_terms.py (unten, Gleichheitstest
// tests/test_r5_sqlock_a1205c_followup.py), nie der rohe Browsertext.
(function(){
  'use strict';
  var BOX_ID = 'rv-system-refresh-notice';
  // = core/customer_terms.py SYSTEM_REVIEW_UNREACHABLE_TEXT / SYSTEM_REVIEW_RETRY_ACTION_TEXT
  var UNREACHABLE_TEXT = 'Die Systemprüfung konnte nicht ausgeführt werden, weil der Server nicht erreichbar ist. Bitte die Verbindung prüfen und die Prüfung erneut starten.';
  var RETRY_ACTION_TEXT = 'Prüfung erneut starten';

  function detailOf(err){
    try {
      var d = JSON.parse((err && err.body) || '').detail;
      return d && typeof d === 'object' && !Array.isArray(d) ? d : null;
    } catch (ignore) { return null; }
  }

  // Fuehrt die Systempruefung aus: null bei Erfolg, sonst der Hinweis.
  async function run(request){
    try {
      await request();
      return null;
    } catch (err) {
      if (AresUserMessages.isNetworkError(err)) {
        return {message: UNREACHABLE_TEXT, action: RETRY_ACTION_TEXT, code: null, status: null};
      }
      var d = detailOf(err) || {};
      return {
        // Satz des Servers (API.fetch: AresUserMessages.apiErrorText), sonst der
        // Status-Satz; nie die Meldung des Browsers bzw. der Laufzeit.
        message: String((err && err.detail) || AresUserMessages.statusText(err && err.status)),
        action: typeof d.retry_action_label === 'string' ? d.retry_action_label : '',
        code: d.reason_code || (err && err.reasonCode) || null,
        status: (err && err.status) || null
      };
    }
  }

  function box(){
    var existing = document.getElementById(BOX_ID);
    if (existing) return existing;
    var page = document.getElementById('page-rv');
    if (!page) return null;
    var el = document.createElement('div');
    el.id = BOX_ID;
    el.className = 'strip';
    el.setAttribute('role', 'alert');
    var anchor = document.getElementById('rv-decision-strip');
    if (anchor && anchor.parentNode === page) page.insertBefore(el, anchor.nextSibling);
    else page.insertBefore(el, page.firstChild);
    return el;
  }

  // Hinweis zeigen (notice) oder entfernen (null).
  function show(notice, onRetry){
    if (!notice) {
      var old = document.getElementById(BOX_ID);
      if (old && old.parentNode) old.parentNode.removeChild(old);
      return;
    }
    var el = box();
    if (!el) return;
    el.textContent = '';
    var text = document.createElement('span');
    text.className = 'rv-system-refresh-text';
    text.textContent = notice.message;
    el.appendChild(text);
    if (notice.action && typeof onRetry === 'function') {
      var button = document.createElement('button');
      button.type = 'button';
      button.className = 'btn';
      button.style.marginLeft = '12px';
      button.style.whiteSpace = 'nowrap'; // A1205c: Knopftext nie umbrechen (laengerer 409-Satz)
      button.style.flexShrink = '0';
      button.textContent = notice.action;
      button.addEventListener('click', function(){ button.disabled = true; onRetry(); });
      el.appendChild(button);
    }
  }

  window.AresReviewRefreshNotice = {run: run, show: show, detailOf: detailOf};
})();
