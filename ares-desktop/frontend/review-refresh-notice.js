// A1205b B6: Die Systempruefung im Review-Tab wurde nicht uebernommen
// (409 SYSTEM_REVIEW_INPUTS_CHANGED, 503 Sperrkonflikt, Netzfehler). Vorher
// schluckte refreshReviewUI() jeden Fehler mit console.warn; der Kunde sah den
// alten Trigger-Stand ohne Hinweis. Jetzt: sichtbarer Hinweis mit dem Satz des
// Servers (core/customer_terms.py, ueber AresUserMessages.apiErrorText) und --
// nur wenn der Server die Aktion anbietet (retry_action_label) -- ein Knopf,
// der die Pruefung erneut startet. Kein eigener Kundentext in diesem Modul.
(function(){
  'use strict';
  var BOX_ID = 'rv-system-refresh-notice';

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
      var d = detailOf(err) || {};
      return {
        message: String((err && (err.detail || err.message)) || ''),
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
      button.textContent = notice.action;
      button.addEventListener('click', function(){ button.disabled = true; onRetry(); });
      el.appendChild(button);
    }
  }

  window.AresReviewRefreshNotice = {run: run, show: show, detailOf: detailOf};
})();
