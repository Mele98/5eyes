'use strict';
/*
 * H-218 C-G1-14 (SG1-F): Sicherheitsgrenze der Reporting-/Editor-Ansichten.
 *
 * Frueher reichte die Hauptapp den Access-Token im URL-Fragment weiter und
 * Electron gab die lokale URL an den Systembrowser (shell.openExternal); dort
 * lag der Token im sessionStorage. Jetzt:
 * - die Ansichten oeffnen sich in einem eigenen, abgeschotteten Ares-Fenster
 *   (contextIsolation, sandbox, keine Node-Integration, eigenes Preload);
 * - der Token bleibt im Main-Prozess. Das Fenster erhaelt KEIN Token und keine
 *   Funktion, die eines liefert, sondern nur ``aresReporting.request``;
 * - der Main-Prozess prueft jede Anfrage (exakte Matrix aus Methode und
 *   kanonischem Pfad, nur Accept/Content-Type) und schickt
 *   sie ausschliesslich an das selbst gestartete Backend. Keine freie URL,
 *   kein freier Header (kein Confused Deputy). Der Server prueft weiterhin
 *   jede Berechtigung.
 * Reine Logik ohne Electron-Abhaengigkeit (tests/reporting-bridge.test.js).
 */

const REPORTING_PREFIX = '/reporting';
const ALLOWED_METHODS = Object.freeze(['GET', 'POST', 'PUT', 'PATCH', 'DELETE']);

/*
 * H-219 / C-H220-01: explizite (Methode, Pfad)-Matrix statt Praefix-Regexe.
 * Abgeleitet aus den Funktionen in frontend/reporting/src/api, die die
 * Oberflaeche tatsaechlich importiert (Inventar im Test
 * tests/reporting-bridge.test.js). Standard: verboten. Eine neue Reporting-
 * Funktion braucht bewusst einen neuen Eintrag plus Test. Kundenwirksame
 * Signatur, Vor-Ort-Finalisierung, Uebergabe, Empfehlungserzeugung und
 * Kundenloeschung gehoeren nicht zur Reporting-App und bleiben gesperrt.
 * ``{id}`` = genau ein Pfadsegment; Query nur, wo die App eine sendet.
 */
const ID = '[A-Za-z0-9._~%-]+';
function route(method, template, query = []) {
  const pattern = new RegExp('^' + template.replace(/\{id\}/g, ID) + '$');
  return Object.freeze({ method, template, pattern, query: Object.freeze(query) });
}
const REPORTING_API_MATRIX = Object.freeze([
  route('GET', '/auth/me'),
  route('GET', '/mandates/{id}'),
  route('PUT', '/mandates/{id}'),
  route('GET', '/mandates/{id}/advisory-report'),
  route('POST', '/mandates/{id}/advisory-log'),
  route('POST', '/mandates/{id}/advisory-log/from-report-generation'),
  route('GET', '/mandates/{id}/report-notes'),
  route('PUT', '/mandates/{id}/report-notes'),
  route('GET', '/mandates/{id}/cost-disclosure/ex-ante'),
  route('GET', '/mandates/{id}/risk-capacity-plausibility'),
  route('GET', '/mandates/{id}/target-allocation/current'),
  route('GET', '/mandates/{id}/target-allocation/current/analysis-integrity'),
  route('POST', '/mandates/{id}/target-allocation'),
  route('POST', '/mandates/{id}/target-allocation/generate'),
  route('GET', '/mandates/{id}/goals'),
  route('POST', '/mandates/{id}/goals'),
  route('PUT', '/mandates/{id}/goals/order'),
  route('POST', '/mandates/{id}/goals/calculate-max-pension-spending'),
  route('PUT', '/mandates/{id}/goals/{id}'),
  route('DELETE', '/mandates/{id}/goals/{id}'),
  route('GET', '/clients', ['search', 'advisor_id']),
  route('GET', '/clients/{id}'),
  route('PUT', '/clients/{id}'),
  route('POST', '/clients/{id}/opt-history'),
  route('GET', '/clients/{id}/mandates'),
  route('GET', '/clients/{id}/cashflows'),
  route('POST', '/clients/{id}/cashflows'),
  route('PUT', '/clients/{id}/cashflows/{id}'),
  route('DELETE', '/clients/{id}/cashflows/{id}'),
  route('GET', '/clients/{id}/cashflows-derived'),
  route('GET', '/clients/{id}/wealth-inflows'),
  route('POST', '/clients/{id}/wealth-inflows'),
  route('PUT', '/wealth-inflows/{id}'),
  route('DELETE', '/wealth-inflows/{id}'),
]);
const FORWARDED_REQUEST_HEADERS = Object.freeze(['accept', 'content-type']);
const RETURNED_RESPONSE_HEADERS = Object.freeze(['content-type', 'content-disposition', 'retry-after', 'x-2fa-required']);
const MAX_BODY_BYTES = 5 * 1024 * 1024;
const REQUEST_TIMEOUT_MS = 120000;

class ReportingBridgeError extends Error {
  constructor(code, message) {
    super(message);
    this.code = code;
  }
}

function originOf(baseUrl) {
  try {
    return new URL(baseUrl).origin;
  } catch {
    return null;
  }
}

/** true nur fuer Seiten der Reporting-App unter dem selbst gestarteten Backend. */
function isReportingUrl(url, baseUrl) {
  const origin = originOf(baseUrl);
  if (!origin) return false;
  let parsed;
  try {
    parsed = new URL(url);
  } catch {
    return false;
  }
  if (parsed.origin !== origin || parsed.username || parsed.password) return false;
  return parsed.pathname === REPORTING_PREFIX || parsed.pathname.startsWith(REPORTING_PREFIX + '/');
}

/** Kein Token, kein Bearer, keine Sitzung in einer Ziel-URL (Query, Fragment, Pfad). */
function urlCarriesSession(url) {
  return /(?:^|[#?&/])(?:token|access_token|refresh_token|authorization)=/i.test(String(url || ''))
    || /eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\./.test(String(url || ''));
}

function canonicalPath(rawPath, method) {
  const text = String(rawPath || '');
  if (!text.startsWith('/') || text.startsWith('//') || /[\\\s#]/.test(text) || text.length > 2048) {
    throw new ReportingBridgeError('REPORTING_PATH_REJECTED', 'Pfad nicht erlaubt.');
  }
  const queryAt = text.indexOf('?');
  const pathname = queryAt === -1 ? text : text.slice(0, queryAt);
  const query = queryAt === -1 ? '' : text.slice(queryAt);
  // H-219 (Ersatzpruefung R2-1): uvicorn dekodiert %2F/%5C VOR dem Routing --
  // ein kodierter Schraegstrich in einem {id}-Segment haette sonst fremde
  // Endpunkte erreicht (z. B. PUT /mandates/X%2Frecommendations%2FR%2Ffinalize).
  // Kodierte Trenner, Doppelkodierung (%25) und NUL sind deshalb immer verboten.
  if (/%(?:2f|5c|25|00)/i.test(pathname)) {
    throw new ReportingBridgeError('REPORTING_PATH_REJECTED', 'Pfad nicht erlaubt.');
  }
  let decoded;
  try {
    decoded = decodeURIComponent(pathname);
  } catch {
    throw new ReportingBridgeError('REPORTING_PATH_REJECTED', 'Pfad nicht erlaubt.');
  }
  if (decoded.split('/').some((segment) => segment === '..' || segment === '.') || /[\\]/.test(decoded) || decoded.includes('//')) {
    throw new ReportingBridgeError('REPORTING_PATH_REJECTED', 'Pfad nicht erlaubt.');
  }
  const entry = REPORTING_API_MATRIX.find((item) => item.method === method && item.pattern.test(pathname));
  if (!entry) {
    throw new ReportingBridgeError('REPORTING_PATH_REJECTED', 'Pfad nicht erlaubt.');
  }
  if (query) {
    let params;
    try {
      params = new URLSearchParams(query.slice(1));
    } catch {
      throw new ReportingBridgeError('REPORTING_PATH_REJECTED', 'Pfad nicht erlaubt.');
    }
    for (const key of params.keys()) {
      if (!entry.query.includes(key)) {
        throw new ReportingBridgeError('REPORTING_PATH_REJECTED', 'Pfad nicht erlaubt.');
      }
    }
    if (urlCarriesSession(query)) {
      throw new ReportingBridgeError('REPORTING_PATH_REJECTED', 'Pfad nicht erlaubt.');
    }
  }
  return pathname + query;
}

/** Prueft und normalisiert eine Anfrage aus dem Reporting-Fenster. */
function canonicalRequest(input) {
  const request = input && typeof input === 'object' ? input : {};
  const method = String(request.method || 'GET').toUpperCase();
  if (!ALLOWED_METHODS.includes(method)) {
    throw new ReportingBridgeError('REPORTING_METHOD_REJECTED', 'Methode nicht erlaubt.');
  }
  const path = canonicalPath(request.path, method);
  const headers = {};
  const given = request.headers && typeof request.headers === 'object' ? request.headers : {};
  for (const [name, value] of Object.entries(given)) {
    const key = String(name).toLowerCase();
    if (FORWARDED_REQUEST_HEADERS.includes(key) && typeof value === 'string' && value.length <= 200) {
      headers[key] = value;
    }
  }
  let body;
  if (request.body !== undefined && request.body !== null) {
    if (typeof request.body !== 'string') {
      throw new ReportingBridgeError('REPORTING_BODY_REJECTED', 'Nur Text-Anfragen erlaubt.');
    }
    if (Buffer.byteLength(request.body, 'utf8') > MAX_BODY_BYTES) {
      throw new ReportingBridgeError('REPORTING_BODY_REJECTED', 'Anfrage zu gross.');
    }
    if (method === 'GET') {
      throw new ReportingBridgeError('REPORTING_BODY_REJECTED', 'GET ohne Inhalt.');
    }
    body = request.body;
  }
  return { method, path, headers, body };
}

/**
 * Fuehrt die gepruefte Anfrage gegen das Backend aus. Der Token wird hier
 * (Main-Prozess) eingesetzt und nie zurueckgegeben.
 */
async function proxyReportingRequest(input, { baseUrl, token, fetchImpl }) {
  const origin = originOf(baseUrl);
  if (!origin) throw new ReportingBridgeError('REPORTING_BACKEND_UNKNOWN', 'Backend nicht bekannt.');
  const request = canonicalRequest(input);
  const headers = { ...request.headers };
  if (token) headers.authorization = `Bearer ${token}`;
  const response = await fetchImpl(origin + request.path, {
    method: request.method,
    headers,
    body: request.body,
    redirect: 'error',
    signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
  });
  const returned = {};
  for (const name of RETURNED_RESPONSE_HEADERS) {
    const value = response.headers.get(name);
    if (value) returned[name] = value;
  }
  const bytes = Buffer.from(await response.arrayBuffer());
  return { status: response.status, statusText: response.statusText || '', headers: returned, bodyBase64: bytes.toString('base64') };
}

module.exports = {
  ALLOWED_METHODS,
  REPORTING_API_MATRIX,
  REPORTING_PREFIX,
  ReportingBridgeError,
  canonicalRequest,
  isReportingUrl,
  proxyReportingRequest,
  urlCarriesSession,
};
