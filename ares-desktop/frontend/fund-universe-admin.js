/*
 * Fondsuniversum (Administration): Freigabe der Eignungsregel und
 * Deaktivieren/Aktivieren eines Fonds. Aus ares-main-12.js ausgelagert
 * (Monolith-Budget, Toleranz 0).
 *
 * K-46 (H-282 §8):
 * - Der Freigabe-Dialog #m-fund-approve steht im Dokument VOR dem Overlay der
 *   Administration (#m-admin). Beide haben dieselbe Ebene (.overlay,
 *   z-index 500); bei Gleichstand malt das spaetere Element oben, die Freigabe
 *   oeffnete also verdeckt hinter der Administration. Beim Oeffnen wird der
 *   Dialog deshalb ans Ende von <body> gehaengt (wie der Dialogdienst
 *   m-ui-dialog).
 * - Deaktivieren fragt vorher im Dialogdienst nach (uiConfirm, kein natives
 *   confirm: CSP/Electron). Die Fondssuche laedt deaktivierte Fonds mit
 *   (include_inactive, nur Administration), damit «Aktivieren» erreichbar ist.
 */
function adminOpenFundApproval(productId){
  var draft = adminFundSearchState.drafts[String(productId)];
  if (!draft) return;
  var product = adminFundSearchState.products.find(function(p){ return String(p.id) === String(productId); }) || {};
  adminFundApprovalProductId = String(productId);
  var nameEl = document.getElementById('m-fund-approve-name');
  if (nameEl) nameEl.textContent = product.product_name || '';
  var infoEl = document.getElementById('m-fund-approve-info');
  var attestWrap = document.getElementById('m-fund-approve-attest-wrap');
  var attestBox = document.getElementById('m-fund-approve-attest');
  var reasonEl = document.getElementById('m-fund-approve-reason');
  var errEl = document.getElementById('m-fund-approve-error');
  var submit = document.getElementById('m-fund-approve-submit');
  if (attestBox) attestBox.checked = false;
  if (reasonEl) reasonEl.value = '';
  if (errEl) { errEl.style.display = 'none'; errEl.textContent = ''; }
  var selfAuthored = !!draft.authored_by_current_user;
  var single = selfAuthored && adminFundSearchState.soleApprover;
  if (attestWrap) attestWrap.style.display = single ? 'block' : 'none';
  if (submit) submit.disabled = selfAuthored && !single;
  if (infoEl) {
    infoEl.textContent = !selfAuthored
      ? 'Vier-Augen-Freigabe: Sie geben die von einer anderen Person erfasste Eignungsregel frei. Danach kann der Fonds in Empfehlungen verwendet werden.'
      : (single
        ? 'Sie haben diese Regel selbst erfasst und sind die einzige freigabeberechtigte Person. Eine Einzelfreigabe ist nur mit ausdrücklicher Bestätigung und Begründung möglich; sie wird als Einzelfreigabe gekennzeichnet und protokolliert.'
        : 'Sie haben diese Regel selbst erfasst. Es gibt weitere freigabeberechtigte Personen, deshalb muss eine andere Person freigeben (Vier-Augen-Prinzip).');
  }
  var overlay = document.getElementById('m-fund-approve');
  try { if (overlay && document.body && overlay.parentNode === document.body) document.body.appendChild(overlay); } catch(e) {}
  om('m-fund-approve');
}
async function adminSubmitFundApproval(){
  var productId = adminFundApprovalProductId;
  if (!productId) return;
  var draft = adminFundSearchState.drafts[productId] || {};
  var errEl = document.getElementById('m-fund-approve-error');
  if (errEl) { errEl.style.display = 'none'; errEl.textContent = ''; }
  var body = draft.product_data_version ? { seen_product_data_version: draft.product_data_version } : {};  // H-297
  if (draft.authored_by_current_user) {
    var attestBox = document.getElementById('m-fund-approve-attest');
    var reason = ((document.getElementById('m-fund-approve-reason') || {}).value || '').trim();
    if (!attestBox || !attestBox.checked) {
      if (errEl) { errEl.style.display = 'block'; errEl.textContent = 'Bitte die Einzelfreigabe ausdrücklich bestätigen.'; }
      return;
    }
    if (reason.length < 20) {
      if (errEl) { errEl.style.display = 'block'; errEl.textContent = 'Bitte eine Begründung mit mindestens 20 Zeichen angeben.'; }
      return;
    }
    body.single_approver_attestation = true; body.attestation_reason = reason;
  }
  try {
    await API.post('/products/' + encodeURIComponent(productId) + '/eligibility-rule/approve', body);
    cm('m-fund-approve');
    adminFundApprovalProductId = null;
    adminSearchFunds();
  } catch(e) {
    if (errEl) { errEl.style.display = 'block'; errEl.textContent = parseApiError(e, 'Freigabe fehlgeschlagen.'); }
  }
}
async function adminToggleFundActive(productId, currentlyActive){
  var errBox = document.getElementById('pf-error');
  if (errBox) { errBox.style.display = 'none'; errBox.textContent = ''; }
  if (currentlyActive) {
    var product = adminFundSearchState.products.find(function(p){ return String(p.id) === String(productId); }) || {};
    var ok = await uiConfirm({
      title: 'Fonds deaktivieren',
      message: '«' + (product.product_name || 'Dieser Fonds') + '» wird deaktiviert und für neue Empfehlungen nicht mehr verwendet. '
        + 'Er bleibt hier als «deaktiviert» sichtbar und lässt sich mit «Aktivieren» jederzeit wieder einschalten.',
      okLabel: 'Deaktivieren'
    });
    if (!ok) return;
  }
  try {
    await API.put('/products/' + encodeURIComponent(productId), { is_active: currentlyActive ? 0 : 1 });
    adminSearchFunds();
  } catch(e) {
    if (errBox) { errBox.style.display = 'block'; errBox.textContent = parseApiError(e, 'Status konnte nicht geändert werden.'); }
  }
}
