/**
 * H-226 B3c (AC-37): Ereignis-Verteiler statt Inline-Handlern.
 *
 * Inline-Handler (``onclick="…"``) verlangen in der Content-Security-Policy
 * ``script-src 'unsafe-inline'``. Die Oberflaeche schreibt stattdessen
 * ``x-click="om('m-ne')"`` (bzw. ``x-change``, ``x-input``, ``x-keydown`` …).
 * Fuer den Browser ist das ein gewoehnliches Attribut -- dieser Verteiler liest
 * es und fuehrt die Aufrufe aus, OHNE ``eval``: ein strikter Parser erlaubt nur
 *
 *   Aufrufe   name(arg, …); weitere Aufrufe durch ";" getrennt
 *   Argumente 'text' (ohne Anfuehrung/Backslash), "JSON-String", Zahlen,
 *             true/false/null, this, event, this.value, this.checked,
 *             this.getAttribute('x'), {schluessel:arg, …}, [arg, …]
 *   Steuerung $stop(), $prevent(), $key('Enter'), $self(), $closeDetails(),
 *             $toggleClass('sel')
 *
 * Aufgerufen werden nur Funktionen der Positivliste (unten, erzeugt von
 * scripts/gen_ares_actions_allowlist.py). Wie bei Inline-Handlern laeuft der
 * Text am Element und in aufsteigender Reihenfolge an seinen Vorfahren, bis
 * $stop() greift; nicht-bubblende Ereignisse (blur, focus, toggle) nur am
 * Ziel. Hat Code dem Element einen eigenen Handler zugewiesen (el.onclick=…),
 * gilt -- wie frueher -- nur dieser.
 */
(function(){
  'use strict';

  /* ALLOWLIST-BEGIN (erzeugt, nicht von Hand aendern) */
  var ALLOWED_NAMES = [
    "abRunCompare",
    "activateKycReviewPolicy",
    "adminApproveCma",
    "adminAuditFilterChanged",
    "adminBackup",
    "adminCancelEditJurisdiction",
    "adminCheckUpdates",
    "adminClearProductOverride",
    "adminCmaJurisdictionChanged",
    "adminComputeCmaCandidate",
    "adminCreateFund",
    "adminCreateHomeBiasDefault",
    "adminCreateProductUniverseEntry",
    "adminDeleteHomeBiasDefault",
    "adminDeleteProductUniverseEntry",
    "adminDownloadFundImportTemplate",
    "adminEditFund",
    "adminEditJurisdiction",
    "adminExportFundsCsv",
    "adminFilterUserList",
    "adminImportFundsCsv",
    "adminInstallUpdate",
    "adminIntegrity",
    "adminLoadPolicies",
    "adminLoadProductOverrideContext",
    "adminLoadSystemHealth",
    "adminLogs",
    "adminOpenFundApproval",
    "adminOptimize",
    "adminPolicyActivate",
    "adminPolicyCloneActive",
    "adminPolicyCloneConfirm",
    "adminPolicyOpen",
    "adminPolicySaveRows",
    "adminPolicyValidateAll",
    "adminPwHint",
    "adminRefreshMarketStatus",
    "adminRefreshPricesNow",
    "adminRunEodhdAutoApply",
    "adminRunOpenfigiAutoApply",
    "adminSaveJurisdiction",
    "adminSearchFunds",
    "adminSetAuditAction",
    "adminSetProductOverride",
    "adminShowSection",
    "adminSubmitFundApproval",
    "adminSupportBundle",
    "adminToggleFundActive",
    "adminToggleFundCreateForm",
    "adminTogglePwVisibility",
    "adminUpdateHomeBiasDefault",
    "adminUpdateNewUserRoleHint",
    "adminUpdateProductUniverseEntry",
    "adminUpdateStatus",
    "applyAaHorizonEndYear",
    "applyAllocationBandOverrides",
    "applyCashflowIndexation",
    "applyIstHorizonAge",
    "applyIstHorizonDate",
    "applyIstHorizonOverride",
    "applyOv",
    "approveKycConfirmation",
    "approveOwnerContent",
    "approvePrivacyArtifact",
    "aresFocusById",
    "aresLoadAdminCmaForCurrentJurisdiction",
    "aresLoadAdminFxRatesOnce",
    "aresMarkRiskAssessmentDirty",
    "assessSecurityIncident",
    "backfillAdminAnnualReturns",
    "backfillAdminAssetClassPrices",
    "btResetFees",
    "btRunBacktest",
    "btSetBenchmarkPreset",
    "btSetHorizonPreset",
    "btSetSubAssetPreset",
    "btToggleBenchmark",
    "btToggleBenchmarkMode",
    "btUpdateFeeSum",
    "btUpdateSubAssetSum",
    "calcSCTotal",
    "calculateInvestmentStrategy",
    "cancelPortfolioHandoffPrompt",
    "clearEsignCanvas",
    "closeSecurityIncident",
    "closeSollIstCompare",
    "cm",
    "confirmImplementationRecipe",
    "confirmNoExistingHoldingsForTradeList",
    "confirmPresumedKnowledgeExperience",
    "createBausteinFromModal",
    "createDepotBankInducement",
    "createKycConfirmation",
    "createKycReviewPolicy",
    "createNewMandate",
    "createNewUser",
    "createOwnerContent",
    "createRepresentation",
    "dcf",
    "decideKycApproval",
    "decideSecurityIncident",
    "decideSecurityIncidentSubjects",
    "decideSubjectRequest",
    "deleteBausteinFromModal",
    "deletePortfolioHolding",
    "deleteWealthPositionById",
    "deliverSubjectRequest",
    "dg",
    "dismissInvite",
    "dismissReset",
    "do2faCopyRecovery",
    "do2faCopySecret",
    "do2faDisable",
    "do2faEnable",
    "do2faRecoveryRegenerate",
    "doAdminPasswordReset",
    "doBootstrapAdmin",
    "doCopyCalendarFeedUrl",
    "doForcePasswordChange",
    "doGenerateCalendarFeedToken",
    "doInviteAccept",
    "doLogin",
    "doLogout",
    "doResetConfirm",
    "doResetRequest",
    "doRevokeCalendarFeedToken",
    "documentDecisionTemplate",
    "downloadArchivedDocumentPdf",
    "downloadBacktestPdf",
    "downloadClientInformationPdf",
    "downloadCostDisclosurePdf",
    "downloadServerPdf",
    "eligOverrideApprove",
    "eligOverrideAttest",
    "eligOverrideRequest",
    "exportProcessingRegister",
    "exportSollIstComparePng",
    "exportSubjectRequest",
    "filterClientRegister",
    "go",
    "goFromRiskProfileToAllocation",
    "handleTstepKeydown",
    "inviteKycReviewer",
    "jumpToWealthPosition",
    "kycReviewerLogout",
    "loadAdminAnnualReturns",
    "loadAdminAssetClassPriceStatus",
    "loadAdminAuditLog",
    "loadAdminCapitalMarketAssumptionDefaults",
    "loadAdminCapitalMarketAssumptions",
    "loadAdminFxRates",
    "loadAdminHomeBiasDefaults",
    "loadAdminJurisdictions",
    "loadAdminProductUniverseEntries",
    "loadAdminUserList",
    "loadContractLayerStatus",
    "loadMarketDataStatus",
    "loadPrivacyGovernance",
    "loadShadowAggregate",
    "markPortfolioHandoffExecuted",
    "om",
    "onCmaCurrencyReasonChange",
    "onDateGroupChange",
    "onSdArchiveFilterChange",
    "open2faSetup",
    "openAbBacktest",
    "openAdminModal",
    "openAdvisoryLogModal",
    "openAllocationEngineModal",
    "openAllocationParametersModal",
    "openAllocationPreferencesModal",
    "openBausteineModal",
    "openCalendarFeedSetup",
    "openCashflowEditor",
    "openCostDisclosureModal",
    "openCrmEditor",
    "openCrmEditorForClient",
    "openDecisionTemplateModal",
    "openDepotCheck",
    "openExternalHoldingsEditor",
    "openFxQuickEditor",
    "openGoalRevisionDialog",
    "openGoalsEditor",
    "openImplementationRecipe",
    "openLegacyOverrideRemediation",
    "openMandateEditor",
    "openMandateSettingsModal",
    "openNewCashflow",
    "openNewInflow",
    "openOverrideModal",
    "openPortfolioPositionHelper",
    "openPortfolioUmsetzenModal",
    "openPrivacyApproval",
    "openProfilingEditor",
    "openProvisioning",
    "openReportingApp",
    "openResetRequest",
    "openSollIstCompare",
    "openStammdatenModal",
    "openStrategyBacktest",
    "openSubjectRequest",
    "openTeam",
    "openTradeList",
    "openWealthInflowEditor",
    "openWealthPositionEditor",
    "ownerContentKeyHint",
    "previewAdminCapitalMarketAssumptions",
    "previewAdviceContract",
    "printAdvisoryProtocol",
    "printAnlagestrategie",
    "printContractOrStrategy",
    "printPortfolioPlan",
    "printReport",
    "protokolliereEreignis",
    "provCopyInvite",
    "provCreateEmployee",
    "provCreateTenant",
    "provInviteEmployee",
    "provToggleVvLicense",
    "publishAllocation",
    "recordClientInformationDelivery",
    "recordSecurityIncident",
    "recordSecurityIncidentNotification",
    "recordSecurityIncidentRemediation",
    "recordSecurityIncidentSubjects",
    "recordSubjectRequestAction",
    "recordW033Declaration",
    "refreshCurrentMask",
    "refreshLivePricesForMandate",
    "refreshPortfolioFromStoredState",
    "refreshReviewUI",
    "refreshStrategyData",
    "resetAllocationBandOverrides",
    "resetIstHorizonOverride",
    "resetSdArchiveFilters",
    "revokeRepresentation",
    "runtimeProtokolliereEreignis",
    "saveAaHorizon",
    "saveAdminAnnualReturns",
    "saveAdminCapitalMarketAssumptions",
    "saveAdminFirm",
    "saveAdminFxRates",
    "saveAdminLegalProfile",
    "saveAdminUser",
    "saveAdviceContract",
    "saveAdviceRationale",
    "saveAdvisoryLogEntry",
    "saveCashflow",
    "saveCashflowsAndRefreshCurrentPath",
    "saveClientData",
    "saveConflictDisclosure",
    "saveContractDocumentDraft",
    "saveFxQuickEditor",
    "saveGoal",
    "saveInflow",
    "saveMandateBausteinSelection",
    "saveMandateSettings",
    "saveManualTargetAllocationFromModal",
    "saveOwnAccountAnswer",
    "savePlanningAssumptions",
    "savePortfolioHolding",
    "savePortfolioUmsetzen",
    "savePrivacyOwnerField",
    "saveRetirementYear",
    "saveReviewTrigger",
    "saveRiskProfile",
    "saveSuitabilityCheck",
    "saveWealthPosition",
    "selectRegisterLetter",
    "setAaHorizonMode",
    "setHorizonInputMode",
    "setSdArchiveTypeFilter",
    "showAwFields",
    "showBootstrap",
    "showLogin",
    "signRiskProfile",
    "sq",
    "submitEsignSignature",
    "submitGoalRevision",
    "submitPortfolioHandoff",
    "switchRTab",
    "syncCashflowModalState",
    "syncGoalModalState",
    "syncInflowModalState",
    "syncPensionVehicleFields",
    "syncPortfolioHoldingSelection",
    "syncWealthCurrency",
    "teamCopyInvite",
    "teamInvite",
    "teamResend",
    "teamRevoke",
    "toggleAaProjectionDetails",
    "toggleAdminPasswordReset",
    "toggleAdminUserEdit",
    "toggleAllocationTableGroup",
    "toggleBausteinSelection",
    "toggleInstitutionalVoluntaryQuestionnaire",
    "toggleKeManualDetails",
    "toggleP",
    "togglePortfolioPositionDetail",
    "togglePortfolioTechnicalDetail",
    "togglePresentationMode",
    "toggleStrategyBlocksPanel",
    "toggleSubAllocationGroup",
    "toggleSuitabilityWarningDate",
    "toggleTheme",
    "uiDialogCancel",
    "uiDialogKeydown",
    "uiDialogSubmit",
    "updGoalRevisionBtn",
    "updOv",
    "updOvWarnBtn",
    "updateGoalDerivedDiagnostics",
    "verifySubjectRequestIdentity",
    "window.print"
  ];
  /* ALLOWLIST-END */
  var ALLOWED = {};
  ALLOWED_NAMES.forEach(function(n){ ALLOWED[n] = true; });

  var BUBBLING = ['click', 'change', 'input', 'keydown', 'keyup', 'submit'];
  var TARGET_ONLY = ['blur', 'focus', 'toggle'];
  var cache = {};

  // ---- strikter Parser ------------------------------------------------------
  function parse(code){
    var i = 0, s = String(code);
    function fail(){ throw new Error('ares-actions: ungültig: ' + s.slice(0, 80)); }
    function ws(){ while (i < s.length && /\s/.test(s[i])) i++; }
    function ident(){
      var m = /^[$A-Za-z_][\w$]*(?:\.[A-Za-z_$][\w$]*)*/.exec(s.slice(i));
      if (!m) fail();
      i += m[0].length;
      return m[0];
    }
    function value(){
      ws();
      var c = s[i], m;
      if (c === "'") {
        var end = s.indexOf("'", i + 1);
        if (end < 0) fail();
        var text = s.slice(i + 1, end);
        if (/[\\"]/.test(text)) fail();
        i = end + 1;
        return {lit: text};
      }
      if (c === '"') {
        var j = i + 1;
        while (j < s.length && s[j] !== '"') j += s[j] === '\\' ? 2 : 1;
        if (j >= s.length) fail();
        var raw = s.slice(i, j + 1);
        i = j + 1;
        return {lit: JSON.parse(raw)};
      }
      if (c === '{') {
        i++;
        var obj = {};
        ws();
        if (s[i] === '}') { i++; return {obj: obj}; }
        for (;;) {
          ws();
          var key = (s[i] === "'" || s[i] === '"') ? value().lit : ident();
          ws();
          if (s[i] !== ':') fail();
          i++;
          obj[key] = value();
          ws();
          if (s[i] === ',') { i++; continue; }
          if (s[i] === '}') { i++; return {obj: obj}; }
          fail();
        }
      }
      if (c === '[') {
        i++;
        var arr = [];
        ws();
        if (s[i] === ']') { i++; return {arr: arr}; }
        for (;;) {
          arr.push(value());
          ws();
          if (s[i] === ',') { i++; continue; }
          if (s[i] === ']') { i++; return {arr: arr}; }
          fail();
        }
      }
      if ((m = /^-?\d+(?:\.\d+)?/.exec(s.slice(i)))) { i += m[0].length; return {lit: Number(m[0])}; }
      if ((m = /^this\.getAttribute\('([\w-]+)'\)/.exec(s.slice(i)))) { i += m[0].length; return {attr: m[1]}; }
      var word = ident();
      if (word === 'true') return {lit: true};
      if (word === 'false') return {lit: false};
      if (word === 'null') return {lit: null};
      if (word === 'this' || word === 'event' || word === 'this.value' || word === 'this.checked') return {ref: word};
      fail();
    }
    var steps = [];
    for (;;) {
      ws();
      if (i >= s.length) break;
      var name = ident();
      ws();
      if (s[i] !== '(') fail();
      i++;
      var args = [];
      ws();
      if (s[i] !== ')') {
        for (;;) {
          args.push(value());
          ws();
          if (s[i] === ',') { i++; continue; }
          if (s[i] === ')') break;
          fail();
        }
      }
      i++;
      steps.push({name: name, args: args});
      ws();
      if (i < s.length) { if (s[i] !== ';') fail(); i++; }
    }
    return steps;
  }

  function evaluate(arg, el, ev){
    if ('lit' in arg) return arg.lit;
    if (arg.ref === 'this') return el;
    if (arg.ref === 'event') return ev;
    if (arg.ref === 'this.value') return el.value;
    if (arg.ref === 'this.checked') return el.checked;
    if ('attr' in arg) return el.getAttribute(arg.attr);
    if (arg.arr) return arg.arr.map(function(a){ return evaluate(a, el, ev); });
    var out = {};
    Object.keys(arg.obj).forEach(function(k){ out[k] = evaluate(arg.obj[k], el, ev); });
    return out;
  }

  function resolve(name){
    if (!ALLOWED[name]) return null;
    var parts = name.split('.'), ctx = window, fn = window;
    for (var i = 0; i < parts.length; i++) { ctx = fn; fn = fn == null ? undefined : fn[parts[i]]; }
    return typeof fn === 'function' ? {fn: fn, ctx: parts.length > 1 ? ctx : window} : null;
  }

  // Rueckgabe: true = Vorfahren nicht mehr ausfuehren ($stop).
  function run(el, type, ev){
    if (typeof el['on' + type] === 'function') return false;
    var code = el.getAttribute('x-' + type);
    var steps = cache[code];
    if (!steps) {
      try { steps = cache[code] = parse(code); } catch (err) { if (window.console) console.error(err); return false; }
    }
    var stopped = false;
    for (var k = 0; k < steps.length; k++) {
      var step = steps[k], name = step.name;
      var args = step.args.map(function(a){ return evaluate(a, el, ev); });
      if (name === '$stop') { ev.stopPropagation(); stopped = true; continue; }
      if (name === '$prevent') { ev.preventDefault(); continue; }
      if (name === '$key') { if (ev.key !== args[0]) return stopped; continue; }
      if (name === '$self') { if (ev.target !== el) return stopped; continue; }
      if (name === '$closeDetails') { var d = el.closest('details'); if (d) d.removeAttribute('open'); continue; }
      if (name === '$toggleClass') { el.classList.toggle(String(args[0])); continue; }
      var target = resolve(name);
      if (!target) { if (window.console) console.warn('[ares-actions] nicht erlaubt:', name); return stopped; }
      try {
        var result = target.fn.apply(target.ctx, args);
        if (result && typeof result.catch === 'function') {
          result.catch(function(err){ if (window.console) console.error(err); });
        }
      } catch (err) {
        if (window.console) console.error(err);
        return stopped;
      }
    }
    return stopped;
  }

  function onBubbling(ev){
    for (var el = ev.target; el && el.nodeType === 1; el = el.parentElement) {
      if (el.hasAttribute('x-' + ev.type) && run(el, ev.type, ev)) break;
    }
  }

  function onTargetOnly(ev){
    var el = ev.target;
    if (el && el.nodeType === 1 && el.hasAttribute('x-' + ev.type)) run(el, ev.type, ev);
  }

  BUBBLING.forEach(function(type){ document.addEventListener(type, onBubbling, false); });
  TARGET_ONLY.forEach(function(type){ document.addEventListener(type, onTargetOnly, true); });

  // Fuer erzeugtes HTML: sicherer Aufruf-Text (Argumente als JSON, HTML-escaped)
  // fuer ein x-<ereignis>-Attribut, z. B. '<button x-click="'+xCall('teamResend',u.id)+'">'.
  function htmlEscape(text){
    return text.replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/'/g, '&#39;')
      .replace(/</g, '&lt;').replace(/>/g, '&gt;');
  }
  var REFS = {'this': 1, 'event': 1, 'this.value': 1, 'this.checked': 1};
  function Ref(name){ this.name = name; }
  window.xCall = function(name){
    var args = [];
    for (var i = 1; i < arguments.length; i++) {
      var a = arguments[i];
      if (a instanceof Ref) args.push(a.name);
      else args.push(a === undefined ? 'null' : JSON.stringify(a));
    }
    return htmlEscape(name + '(' + args.join(',') + ')');
  };
  // Element-Bezug im erzeugten Aufruf, z. B. xCall('fn', id, xCall.ref('this.checked')).
  window.xCall.ref = function(name){
    if (!REFS[name]) throw new Error('ares-actions: unbekannter Bezug ' + name);
    return new Ref(name);
  };
  window.AresActions = {parse: parse, allowed: function(name){ return !!ALLOWED[name]; }};
})();

// Kleine benannte Helfer fuer fruehere mehrteilige Inline-Handler (Globals
// werden erst beim Aufruf gelesen).
function aresFocusById(id){
  var el = document.getElementById(id);
  if (el) el.focus();
}

function aresLoadAdminCmaForCurrentJurisdiction(){
  loadAdminCmaForJurisdiction(adminCmaJurisdictionState.code);
}

function aresLoadAdminFxRatesOnce(details){
  if (details.open && !details._loaded) {
    details._loaded = true;
    loadAdminFxRates();
  }
}

function aresMarkRiskAssessmentDirty(){
  riskAssessmentUiDirty = true;
}
