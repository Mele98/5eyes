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
 * - der Main-Prozess prueft jede Anfrage (Methode, kanonischer Pfad gegen eine
 *   feste Liste der Reporting-Endpunkte, nur Accept/Content-Type) und schickt
 *   sie ausschliesslich an das selbst gestartete Backend. Keine freie URL,
 *   kein freier Header (kein Confused Deputy). Der Server prueft weiterhin
 *   jede Berechtigung.
 * Reine Logik ohne Electron-Abhaengigkeit (tests/reporting-bridge.test.js).
 */

const REPORTING_PREFIX = '/reporting';
const ALLOWED_METHODS = Object.freeze(['GET', 'POST', 'PUT', 'PATCH', 'DELETE']);
// Endpunkte, die die Reporting-/Editor-App tatsaechlich aufruft (frontend/reporting/src/api).
const API_PATH_RULES = Object.freeze([
  /^\/mandates\/[^/?#]+(?:\/[A-Za-z0-9._~%-]+)*$/,
  /^\/clients(?:\/[A-Za-z0-9._~%-]+)*$/,
  /^\/wealth-inflows\/[^/?#]+$/,
  /^\/me$/,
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

function canonicalPath(rawPath) {
  const text = String(rawPath || '');
  if (!text.startsWith('/') || text.startsWith('//') || /[\\\s#]/.test(text) || text.length > 2048) {
    throw new ReportingBridgeError('REPORTING_PATH_REJECTED', 'Pfad nicht erlaubt.');
  }
  const queryAt = text.indexOf('?');
  const pathname = queryAt === -1 ? text : text.slice(0, queryAt);
  const query = queryAt === -1 ? '' : text.slice(queryAt);
  let decoded;
  try {
    decoded = decodeURIComponent(pathname);
  } catch {
    throw new ReportingBridgeError('REPORTING_PATH_REJECTED', 'Pfad nicht erlaubt.');
  }
  if (decoded.split('/').some((segment) => segment === '..' || segment === '.') || /[\\]/.test(decoded) || decoded.includes('//')) {
    throw new ReportingBridgeError('REPORTING_PATH_REJECTED', 'Pfad nicht erlaubt.');
  }
  if (!API_PATH_RULES.some((rule) => rule.test(pathname))) {
    throw new ReportingBridgeError('REPORTING_PATH_REJECTED', 'Pfad nicht erlaubt.');
  }
  if (urlCarriesSession(query)) {
    throw new ReportingBridgeError('REPORTING_PATH_REJECTED', 'Pfad nicht erlaubt.');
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
  const path = canonicalPath(request.path);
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
  API_PATH_RULES,
  REPORTING_PREFIX,
  ReportingBridgeError,
  canonicalRequest,
  isReportingUrl,
  proxyReportingRequest,
  urlCarriesSession,
};
