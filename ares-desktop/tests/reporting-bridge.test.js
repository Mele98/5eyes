'use strict';
// H-218 C-G1-14 (SG1-F): Abnahme der Reporting-Grenze im Main-Prozess.
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const {
  REPORTING_API_MATRIX, canonicalRequest, isReportingUrl, proxyReportingRequest, urlCarriesSession,
} = require('../reporting-bridge');

const BASE = 'http://127.0.0.1:8123';
const JWT = 'eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJiZXJhdGVyIn0.c2lnbmF0dXJlLXRlc3Q';

function fakeFetch(calls, { status = 200, body = '{"ok":true}', headers = { 'content-type': 'application/json' } } = {}) {
  return async (url, init) => {
    calls.push({ url, init });
    return {
      status,
      statusText: 'OK',
      headers: { get: (name) => headers[name.toLowerCase()] || null },
      arrayBuffer: async () => Buffer.from(body),
    };
  };
}

test('nur Reporting-Seiten des eigenen Backends gelten als Reporting-Ziel', () => {
  assert.ok(isReportingUrl(`${BASE}/reporting/mandates/m1/report`, BASE));
  assert.ok(!isReportingUrl('http://127.0.0.1:9999/reporting/x', BASE), 'anderer Port');
  assert.ok(!isReportingUrl('http://localhost:8123/reporting/x', BASE), 'anderer Host');
  assert.ok(!isReportingUrl(`${BASE}/app/ares.html`, BASE));
  assert.ok(!isReportingUrl(`${BASE}/reportingx/a`, BASE));
  assert.ok(!isReportingUrl('http://u:p@127.0.0.1:8123/reporting/x', BASE), 'Zugangsdaten in URL');
});

test('Sitzungsdaten in einer URL werden erkannt', () => {
  assert.ok(urlCarriesSession(`${BASE}/reporting/x#token=abc`));
  assert.ok(urlCarriesSession(`${BASE}/reporting/x?access_token=abc`));
  assert.ok(urlCarriesSession(`${BASE}/reporting/x#${JWT}`));
  assert.ok(!urlCarriesSession(`${BASE}/reporting/mandates/m1/report`));
});

test('erlaubte Reporting-Endpunkte passieren, alles andere nicht', () => {
  for (const [method, ok] of [['GET', '/mandates/m1/advisory-report'], ['PUT', '/mandates/m1/goals/g1'], ['GET', '/clients'],
    ['GET', '/clients?search=muster&advisor_id=a1'], ['GET', '/clients/c1/cashflows-derived'], ['PUT', '/wealth-inflows/i2'],
    ['GET', '/auth/me']]) {
    assert.strictEqual(canonicalRequest({ method, path: ok, body: method === 'GET' ? undefined : '{}' }).path, ok);
  }
  for (const bad of ['/users', '/auth/2fa/disable', '/admin/x', 'https://evil.test/x', '//evil.test/x', '/mandates/../users',
    '/mandates/%2e%2e/users', '/mandates/m1\\x', '/mandates/m1#frag', '/clients?token=abc', 'mandates/m1', '/me', '/me/x',
    '/clients/c1/cashflows-derived?year=2027', '/clients?search=a&limit=5', '/mandates/m1/report']) {
    assert.throws(() => canonicalRequest({ method: 'GET', path: bad }), { code: 'REPORTING_PATH_REJECTED' }, bad);
  }
  assert.throws(() => canonicalRequest({ method: 'TRACE', path: '/auth/me' }), { code: 'REPORTING_METHOD_REJECTED' });
  assert.throws(() => canonicalRequest({ method: 'GET', path: '/auth/me', body: '{}' }), { code: 'REPORTING_BODY_REJECTED' });
  assert.throws(() => canonicalRequest({ method: 'PUT', path: '/clients/c1', body: { a: 1 } }), { code: 'REPORTING_BODY_REJECTED' });
});

// ── H-219 / C-H220-01: exakte (Methode, Pfad)-Matrix, Standard verboten ────────

// Inventar: jede Funktion aus frontend/reporting/src/api, die die Oberflaeche
// importiert, mit Methode und Pfadvorlage. Eine neue Reporting-Funktion braucht
// einen Eintrag hier UND in REPORTING_API_MATRIX.
const REPORTING_UI_INVENTORY = [
  ['GET', '/auth/me'], // useUserRole
  ['GET', '/mandates/{id}'], ['PUT', '/mandates/{id}'], // mandate.fetchMandate/updateMandate
  ['GET', '/mandates/{id}/advisory-report'], // client.fetchAdvisoryReport
  ['POST', '/mandates/{id}/advisory-log'], ['POST', '/mandates/{id}/advisory-log/from-report-generation'],
  ['GET', '/mandates/{id}/report-notes'], ['PUT', '/mandates/{id}/report-notes'],
  ['GET', '/mandates/{id}/cost-disclosure/ex-ante'], ['GET', '/mandates/{id}/risk-capacity-plausibility'],
  ['GET', '/mandates/{id}/target-allocation/current'], ['GET', '/mandates/{id}/target-allocation/current/analysis-integrity'],
  ['POST', '/mandates/{id}/target-allocation'], ['POST', '/mandates/{id}/target-allocation/generate'],
  ['GET', '/mandates/{id}/goals'], ['POST', '/mandates/{id}/goals'], ['PUT', '/mandates/{id}/goals/order'],
  ['POST', '/mandates/{id}/goals/calculate-max-pension-spending'], ['PUT', '/mandates/{id}/goals/{id}'],
  ['DELETE', '/mandates/{id}/goals/{id}'],
  ['GET', '/clients'], ['GET', '/clients/{id}'], ['PUT', '/clients/{id}'], ['POST', '/clients/{id}/opt-history'],
  ['GET', '/clients/{id}/mandates'],
  ['GET', '/clients/{id}/cashflows'], ['POST', '/clients/{id}/cashflows'], ['PUT', '/clients/{id}/cashflows/{id}'],
  ['DELETE', '/clients/{id}/cashflows/{id}'], ['GET', '/clients/{id}/cashflows-derived'],
  ['GET', '/clients/{id}/wealth-inflows'], ['POST', '/clients/{id}/wealth-inflows'],
  ['PUT', '/wealth-inflows/{id}'], ['DELETE', '/wealth-inflows/{id}'],
];

function concrete(template) {
  let n = 0;
  return template.replace(/\{id\}/g, () => `x${++n}`);
}

test('Matrix entspricht exakt dem Oberflaechen-Inventar (kein Eintrag zu viel oder zu wenig)', () => {
  const matrix = REPORTING_API_MATRIX.map((entry) => `${entry.method} ${entry.template}`).sort();
  const inventory = REPORTING_UI_INVENTORY.map(([method, template]) => `${method} ${template}`).sort();
  assert.deepStrictEqual(matrix, inventory);
  for (const [method, template] of REPORTING_UI_INVENTORY) {
    const body = method === 'GET' || method === 'DELETE' ? undefined : '{}';
    assert.doesNotThrow(() => canonicalRequest({ method, path: concrete(template), body }), `${method} ${template}`);
  }
});

function openapiOperations() {
  const file = path.join(__dirname, '..', 'frontend', 'reporting', 'src', 'api', 'generated', 'openapi.ts');
  const text = fs.readFileSync(file, 'utf8');
  const start = text.indexOf('export interface paths {');
  const end = text.indexOf('\nexport ', start + 10);
  const ops = [];
  let current = null;
  for (const line of text.slice(start, end).split('\n')) {
    const p = /^ {4}"(\/[^"]*)": \{$/.exec(line);
    if (p) { current = p[1]; continue; }
    const m = /^ {8}(get|put|post|delete|patch): operations\[/.exec(line);
    if (current && m) ops.push([m[1].toUpperCase(), current.replace(/\{[a-z_]+\}/g, '{id}')]);
  }
  return ops;
}

test('jeder Matrix-Eintrag existiert im Backend-Vertrag (OpenAPI)', () => {
  const ops = new Set(openapiOperations().map(([m, t]) => `${m} ${t}`));
  assert.ok(ops.size > 300, 'OpenAPI-Inventar unerwartet klein');
  for (const entry of REPORTING_API_MATRIX) {
    assert.ok(ops.has(`${entry.method} ${entry.template}`), `${entry.method} ${entry.template} fehlt im Backend`);
  }
});

test('jede andere Backend-Operation wird vor dem Backend gesperrt (Standard verboten)', () => {
  const allowed = new Set(REPORTING_API_MATRIX.map((entry) => `${entry.method} ${entry.template}`));
  let rejected = 0;
  for (const [method, template] of openapiOperations()) {
    if (allowed.has(`${method} ${template}`)) continue;
    const body = method === 'GET' || method === 'DELETE' ? undefined : '{}';
    assert.throws(() => canonicalRequest({ method, path: concrete(template), body }),
      (error) => error && error.code === 'REPORTING_PATH_REJECTED', `${method} ${template} muss gesperrt sein`);
    rejected += 1;
  }
  assert.ok(rejected > 300, `zu wenige Gegenproben (${rejected})`);
});

test('kundenwirksame Aktionen ausserhalb der Reporting-App bleiben gesperrt', () => {
  for (const [method, p] of [
    ['POST', '/mandates/m1/documents/d1/sign'], ['POST', '/mandates/m1/onsite-signature/t1/finalize'],
    ['POST', '/mandates/m1/onsite-signature/t1/deliver'], ['POST', '/mandates/m1/recommendations/generate'],
    ['POST', '/mandates/m1/recommendations/r1/finalize'], ['POST', '/mandates/m1/recommendations/r1/portfolio-handoffs'],
    ['POST', '/clients/c1/erase'], ['DELETE', '/clients/c1'], ['GET', '/clients/c1/data-export'],
    ['POST', '/mandates/m1/allocation-publication'], ['POST', '/mandates/m1/risk-assessments/r1/override'],
    ['POST', '/clients/c1/mandates'], ['GET', '/mandates/m1/advisory-log'], ['POST', '/mandates/m1/target-allocation/sensitivity'],
  ]) {
    const body = method === 'GET' || method === 'DELETE' ? undefined : '{}';
    assert.throws(() => canonicalRequest({ method, path: p, body }), { code: 'REPORTING_PATH_REJECTED' }, `${method} ${p}`);
  }
});

test('Methode ist Teil der Regel: erlaubter Pfad mit fremder Methode ist gesperrt', () => {
  assert.throws(() => canonicalRequest({ method: 'DELETE', path: '/mandates/m1' }), { code: 'REPORTING_PATH_REJECTED' });
  assert.throws(() => canonicalRequest({ method: 'POST', path: '/clients/c1', body: '{}' }), { code: 'REPORTING_PATH_REJECTED' });
  assert.throws(() => canonicalRequest({ method: 'PATCH', path: '/mandates/m1/report-notes', body: '{}' }), { code: 'REPORTING_PATH_REJECTED' });
});

test('nur Accept/Content-Type werden weitergereicht, Authorization setzt der Main-Prozess', async () => {
  const calls = [];
  const out = await proxyReportingRequest(
    { method: 'put', path: '/mandates/m1/report-notes', body: '{"x":1}',
      headers: { Authorization: 'Bearer gefaelscht', Cookie: 'a=b', 'Content-Type': 'application/json', Host: 'evil' } },
    { baseUrl: BASE, token: JWT, fetchImpl: fakeFetch(calls) },
  );
  assert.strictEqual(calls.length, 1);
  assert.strictEqual(calls[0].url, `${BASE}/mandates/m1/report-notes`);
  assert.deepStrictEqual(calls[0].init.headers, { 'content-type': 'application/json', authorization: `Bearer ${JWT}` });
  assert.strictEqual(calls[0].init.redirect, 'error');
  assert.strictEqual(out.status, 200);
  assert.ok(!JSON.stringify(out).includes(JWT), 'Antwort an den Renderer enthaelt nie den Token');
  assert.strictEqual(Buffer.from(out.bodyBase64, 'base64').toString(), '{"ok":true}');
});

test('Ziel ist immer das eigene Backend, nie eine Renderer-URL', async () => {
  const calls = [];
  await assert.rejects(proxyReportingRequest({ path: 'http://evil.test/mandates/m1' }, { baseUrl: BASE, token: JWT, fetchImpl: fakeFetch(calls) }));
  assert.strictEqual(calls.length, 0);
});

test('Main-Prozess: Reporting nie per Systembrowser, eigenes Fenster ohne Token-Bridge', () => {
  const root = path.join(__dirname, '..');
  const main = fs.readFileSync(path.join(root, 'main.js'), 'utf8');
  const handler = main.slice(main.indexOf('function handleWindowOpen'), main.indexOf("app.on('web-contents-created'"));
  assert.ok(handler.indexOf('openReportingWindow(url)') < handler.indexOf('confirmAndOpenExternal(url)'));
  assert.ok(!handler.includes('shell.openExternal('), 'kein direkter Systembrowser-Aufruf ohne Bestaetigung');
  assert.match(main, /preload: path\.join\(__dirname, 'reporting-preload\.js'\)/);
  assert.match(main, /'auth:clear-token', \(\) => \{ closeReportingWindows\(\);/);
  assert.match(main, /if \(!event \|\| !isReportingWebContents\(event\.sender\)\) return \{ ok: false/);
  assert.match(main, /\}, reportingWindowSender\);/);
  const preload = fs.readFileSync(path.join(root, 'reporting-preload.js'), 'utf8');
  assert.ok(!/getAuthToken|auth:get|refresh/i.test(preload.replace(/^\s*\/\/.*$/gm, '')), 'Reporting-Preload ohne Token-Zugang');
  const pkg = JSON.parse(fs.readFileSync(path.join(root, 'package.json'), 'utf8'));
  for (const file of ['reporting-preload.js', 'reporting-bridge.js']) assert.ok(pkg.build.files.includes(file), file);
  assert.match(pkg.scripts.test, /tests\/reporting-bridge\.test\.js/);
});

test('kodierte Trenner in einem {id}-Segment koennen die Matrix nicht umgehen (R2-1)', () => {
  for (const [method, p] of [
    ['PUT', '/mandates/X1%2Frecommendations%2FR1%2Ffinalize'], ['PUT', '/mandates/X1%2frecommendations%2fR1%2ffinalize'],
    ['GET', '/clients/c1%2Fdata-export'], ['GET', '/mandates/m1%2Freports%2Fadvisory-report.pdf'],
    ['PUT', '/clients/c1%5Cdue-diligence'], ['PUT', '/mandates/m1%252Ffinalize'], ['GET', '/mandates/m1%00'],
  ]) {
    const body = method === 'GET' ? undefined : '{}';
    assert.throws(() => canonicalRequest({ method, path: p, body }), { code: 'REPORTING_PATH_REJECTED' }, `${method} ${p}`);
  }
  // Positivkontrolle: normale prozentkodierte IDs (z. B. Leerzeichen) bleiben moeglich.
  assert.doesNotThrow(() => canonicalRequest({ method: 'GET', path: '/clients/K%20001' }));
});

test('jede andere Backend-Operation bleibt auch mit kodiertem Schraegstrich im {id} gesperrt', () => {
  const allowed = new Set(REPORTING_API_MATRIX.map((entry) => `${entry.method} ${entry.template}`));
  let probes = 0;
  for (const [method, template] of openapiOperations()) {
    if (allowed.has(`${method} ${template}`)) continue;
    const parts = concrete(template).split('/').filter(Boolean);
    if (parts.length < 3) continue;
    // Alles ab dem zweiten Segment in ein einziges, kodiertes {id}-Segment packen.
    const smuggled = `/${parts[0]}/${parts.slice(1).join('%2F')}`;
    const body = method === 'GET' || method === 'DELETE' ? undefined : '{}';
    for (const m of [method, 'GET', 'PUT']) {
      assert.throws(() => canonicalRequest({ method: m, path: smuggled, body: m === 'GET' ? undefined : body || '{}' }),
        (error) => error && error.code === 'REPORTING_PATH_REJECTED', `${m} ${smuggled}`);
    }
    probes += 1;
  }
  assert.ok(probes > 200, `zu wenige Proben (${probes})`);
});

