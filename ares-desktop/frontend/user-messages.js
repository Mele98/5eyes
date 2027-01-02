/**
 * P2-10 (H-284): Fehlermeldungen fuer Menschen statt technischer Codes.
 *
 * Die API-Schicht (ares-main-09.js) zeigte bisher «Text [REASON_CODE]», rohe
 * Serverantworten («Internal Server Error», HTML einer Gegenstelle), JSON und
 * englische Pydantic-Meldungen («Field required»). Hier wird jede Fehlerantwort
 * auf einen deutschen Satz abgebildet; der Reason-Code bleibt maschinenlesbar
 * am Fehlerobjekt (err.reasonCode, err.body), nicht im Text.
 */
(function(){
  'use strict';
  var STATUS = {
    400: 'Die Anfrage war unvollständig oder ungültig.',
    401: 'Die Anmeldung ist abgelaufen – bitte neu anmelden.',
    403: 'Für diese Aktion fehlt die Berechtigung.',
    404: 'Der Eintrag wurde nicht gefunden.',
    405: 'Diese Aktion wird hier nicht unterstützt.',
    408: 'Zeitüberschreitung – bitte erneut versuchen.',
    409: 'Die Aktion ist im aktuellen Zustand nicht möglich.',
    413: 'Die Datei oder Eingabe ist zu gross.',
    415: 'Dieses Dateiformat wird nicht unterstützt.',
    422: 'Eingaben unvollständig oder ungültig.',
    423: 'Der Eintrag ist gesperrt.',
    428: 'Der Stand hat sich geändert – bitte neu laden.',
    429: 'Zu viele Anfragen – bitte kurz warten und erneut versuchen.',
    500: 'Interner Fehler auf dem Server. Die Einzelheiten stehen im Server-Protokoll.',
    502: 'Der Server ist nicht erreichbar.',
    503: 'Der Dienst ist derzeit nicht verfügbar.',
    504: 'Zeitüberschreitung beim Server.'
  };
  // Englische Standardtexte von FastAPI/Starlette/Proxies -> Status-Text.
  var ENGLISH_DEFAULTS = /^(not found|method not allowed|not authenticated|unauthorized|forbidden|internal server error|bad request|unprocessable (entity|content)|too many requests|request entity too large|payload too large|service unavailable|bad gateway|gateway timeout|could not validate credentials|invalid token|token expired|conflict)\.?$/i;
  var PYDANTIC = {
    missing: 'Pflichtangabe fehlt', string_too_short: 'Text zu kurz', string_too_long: 'Text zu lang',
    too_short: 'zu wenige Einträge', too_long: 'zu viele Einträge', string_type: 'Text erwartet',
    string_pattern_mismatch: 'Format ungültig', int_parsing: 'keine gültige Zahl', int_type: 'keine gültige Zahl',
    int_from_float: 'ganze Zahl erwartet', float_parsing: 'keine gültige Zahl', float_type: 'keine gültige Zahl',
    decimal_parsing: 'keine gültige Zahl', greater_than: 'Wert zu klein', greater_than_equal: 'Wert zu klein',
    less_than: 'Wert zu gross', less_than_equal: 'Wert zu gross', bool_parsing: 'Ja/Nein erwartet',
    bool_type: 'Ja/Nein erwartet', date_parsing: 'kein gültiges Datum', date_type: 'kein gültiges Datum',
    date_from_datetime_parsing: 'kein gültiges Datum', datetime_parsing: 'kein gültiger Zeitpunkt',
    datetime_type: 'kein gültiger Zeitpunkt', literal_error: 'unzulässiger Wert', enum: 'unzulässiger Wert',
    extra_forbidden: 'unbekannte Angabe', json_invalid: 'Eingabe nicht lesbar', list_type: 'Liste erwartet',
    dict_type: 'Angaben unvollständig', model_type: 'Angaben unvollständig', url_parsing: 'keine gültige Adresse'
  };
  // Reason-Codes, die die Oberflaeche selbst als Grund anzeigt (Banner).
  var REASONS = {
    KYC_REVIEW_POLICY_MISSING: 'keine Wiedervorlage-Frist erfasst',
    KYC_REVIEW_POLICY_JURISDICTION_UNKNOWN: 'Sitzland der Firma fehlt in den rechtlichen Angaben',
    KYC_REVIEW_POLICY_UNAPPROVED: 'erfasste Frist noch nicht von einer zweiten Person freigegeben',
    KYC_REVIEW_POLICY_NOT_YET_EFFECTIVE: 'freigegebene Frist noch nicht wirksam',
    KYC_REVIEW_POLICY_EXPIRED: 'Frist abgelaufen',
    KYC_REVIEW_POLICY_AMBIGUOUS: 'Versionen nicht eindeutig',
    KYC_REVIEW_POLICY_INVALID: 'Frist ungültig (Prüfwert oder Inhalt)'
  };
  var ACTIONS = {CREATE: 'Angelegt', UPDATE: 'Geändert', DELETE: 'Gelöscht', LOGIN: 'Anmeldung',
    PASSWORD_RESET: 'Passwort zurückgesetzt', EXPORT: 'Export'};
  // Code-Marke «[A]» bzw. «[A, B]» (H-291 #1053: auch mehrere Codes, mit/ohne
  // Leerzeichen, vor/nach dem Satzpunkt; Codex H-297b F7: auch «[A; B]»). Eine
  // Marke gilt als Code, wenn jedes Glied ein Code-Wort ist und mindestens eines
  // einen Unterstrich traegt; die Codes selbst bleiben in err.body/err.reasonCode
  // fuer die Programmweichen.
  var CODE = /([.!?:;])?\s*\[\s*([A-Za-z][A-Za-z0-9_]*(?:\s*[,;]\s*[A-Za-z][A-Za-z0-9_]*)*)\s*\](\.)?/g;
  var CODE_WORD = /^(?:[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+|[A-Z][A-Z0-9]*)$/;
  function isCodeMark(inner){
    var parts = inner.split(/[,;]/).map(function(c){ return c.trim(); });
    return parts.every(function(c){ return CODE_WORD.test(c); }) && parts.some(function(c){ return c.indexOf('_') > 0; });
  }
  function stripCodes(text){
    return text.replace(CODE, function(m, before, inner, after){
      if (!isCodeMark(inner)) return m;
      return before || after || '';
    });
  }

  // R2-03 (Codex H-284/H-287): eine Meldung in fremder Sprache (z. B. eine Ausnahme
  // einer Bibliothek) geht nicht an die Oberflaeche; das Original bleibt in err.body.
  // Reine Darstellungsregel -- fachliche Weichen lesen err.reasonCode / err.status.
  var GERMAN_MARK = /[äöüÄÖÜß]|(^|[^A-Za-z])(der|die|das|den|dem|des|ein|eine|einen|einem|kein|keine|keinen|nicht|ist|sind|wird|wurde|werden|kann|bitte|und|oder|mit|ohne|zu|von|bei|nach|vor|noch|bereits|fehlt|fehlen|erforderlich|falsch|gesperrt|gefunden|erneut|zuerst|nur|auf|aus|im|am|als|es|sie|wir|diese|dieser|dieses|diesem)(?![A-Za-z])/;
  var ENGLISH_MARK = /(^|[^A-Za-z])(the|is|are|was|were|not|cannot|must|should|failed|failure|error|invalid|unavailable|required|missing|found|unexpected|exception|denied|allowed|unable|does|already|exists|expired|timeout|while|with|for|of|this|that|please|could|has|have|been)(?![A-Za-z])/i;
  var LOGIN_FACTOR = {TOTP_CODE_REQUIRED: 'required', TOTP_CODE_INVALID: 'retry', TOTP_CODE_REPLAYED: 'retry'};

  function isForeignText(text){
    var t = String(text == null ? '' : text);
    return ENGLISH_MARK.test(t) && !GERMAN_MARK.test(t);
  }

  // Transportfehler (keine HTTP-Antwort): am Fehlerobjekt markiert, wo fetch() scheitert.
  function markNetworkError(e){
    if (e && typeof e === 'object' && e.name !== 'AbortError' && !e.status) {
      try { e.isNetworkError = true; } catch (ignore) { /* eingefrorenes Objekt */ }
    }
    return e;
  }
  function isNetworkError(e){
    if (!e || e.status) return false;
    if (e.isNetworkError === true) return true;
    return typeof navigator !== 'undefined' && navigator.onLine === false;
  }
  // Laufzeit-Ueberlauf (Rekursion): Fehlerklasse statt englischem Laufzeittext.
  function isRuntimeOverflow(e){
    return !!e && !e.status && (e instanceof RangeError || e.name === 'RangeError' || e.name === 'InternalError');
  }
  // Anmeldung: Zustand des zweiten Faktors aus dem Reason-Code der 401-Antwort.
  function loginFactorState(reasonCode){
    return Object.prototype.hasOwnProperty.call(LOGIN_FACTOR, String(reasonCode || '')) ? LOGIN_FACTOR[reasonCode] : 'none';
  }

  function statusText(status){
    var n = Number(status);
    if (STATUS[n]) return STATUS[n];
    return n >= 500 ? STATUS[500] : 'Die Aktion ist fehlgeschlagen.';
  }

  // Freitext des Servers: Reason-Code-Klammern und Pydantic-Praefix entfernen;
  // englische Standardtexte durch den Status-Text ersetzen.
  function cleanText(text, status){
    var t = stripCodes(String(text == null ? '' : text)).replace(/^(Value error|Assertion failed),\s*/i, '').trim();
    if (!t || ENGLISH_DEFAULTS.test(t) || /^\s*</.test(t) || /^[\[{]/.test(t) || isForeignText(t)) return statusText(status);
    return t;
  }

  function validationText(items, status){
    var parts = [];
    items.forEach(function(item){
      var type = item && typeof item === 'object' ? String(item.type || '') : '';
      var text = PYDANTIC[type];
      if (!text && /^(value_error|assertion_error)$/.test(type)) text = cleanText(item.msg || item.message, status);
      if (!text) text = 'ungültige Eingabe';
      if (parts.indexOf(text) < 0) parts.push(text);
    });
    return statusText(422).replace(/\.$/, '') + (parts.length ? ': ' + parts.join('; ') + '.' : '.');
  }

  // Ganze Fehlerantwort (Status + Rohtext) -> deutscher Satz.
  function apiErrorText(status, bodyText){
    var parsed = null;
    try { parsed = JSON.parse(bodyText); } catch (ignore) { parsed = null; }
    var d = parsed && typeof parsed === 'object' ? parsed.detail : undefined;
    if (typeof d === 'string') return cleanText(d, status);
    if (Array.isArray(d)) return validationText(d, status);
    if (d && typeof d === 'object') {
      // mcq4 (O1): Kundentext des Servers (core.customer_terms), z. B. FX-Sperre
      if (typeof d.customer_text === 'string' && d.customer_text) return cleanText(d.customer_text, status);
      // bekannter Code -> eigener Satz; sonst Servertext (deutsch) bzw. neutraler Status-Satz
      if (d.reason_code && REASONS[d.reason_code] && (!d.message || isForeignText(d.message))) return REASONS[d.reason_code];
      if (d.message) return cleanText(d.message, status);
      if (d.reason_code && REASONS[d.reason_code]) return REASONS[d.reason_code];
    }
    return statusText(status);
  }

  function reasonText(code){
    if (!code) return 'unbekannter Grund';
    return REASONS[code] || 'Voraussetzung nicht erfüllt';
  }

  function auditActionLabel(action){
    return ACTIONS[action] || action || '—';
  }

  window.AresUserMessages = {statusText: statusText, cleanText: cleanText, apiErrorText: apiErrorText,
    reasonText: reasonText, auditActionLabel: auditActionLabel, isForeignText: isForeignText,
    markNetworkError: markNetworkError, isNetworkError: isNetworkError, isRuntimeOverflow: isRuntimeOverflow,
    loginFactorState: loginFactorState};
})();
