'use strict';
// H-218 C-G1-14 (SG1-F): Abnahme der Reporting-Grenze im Main-Prozess.
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const { canonicalRequest, isReportingUrl, proxyReportingRequest, urlCarriesSession } = require('../reporting-bridge');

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
  for (const ok of ['/mandates/m1/report', '/mandates/m1/goals/g1', '/clients', '/clients/c1/cashflows-derived?year=2027',
    '/wealth-inflows/i2', '/me']) {
    assert.strictEqual(canonicalRequest({ method: 'GET', path: ok }).path, ok);
  }
  for (const bad of ['/users', '/auth/2fa/disable', '/admin/x', 'https://evil.test/x', '//evil.test/x', '/mandates/../users',
    '/mandates/%2e%2e/users', '/mandates/m1\\x', '/mandates/m1#frag', '/clients?token=abc', 'mandates/m1', '/me/x']) {
    assert.throws(() => canonicalRequest({ method: 'GET', path: bad }), { code: 'REPORTING_PATH_REJECTED' }, bad);
  }
  assert.throws(() => canonicalRequest({ method: 'TRACE', path: '/me' }), { code: 'REPORTING_METHOD_REJECTED' });
  assert.throws(() => canonicalRequest({ method: 'GET', path: '/me', body: '{}' }), { code: 'REPORTING_BODY_REJECTED' });
  assert.throws(() => canonicalRequest({ method: 'POST', path: '/clients', body: { a: 1 } }), { code: 'REPORTING_BODY_REJECTED' });
});

test('nur Accept/Content-Type werden weitergereicht, Authorization setzt der Main-Prozess', async () => {
  const calls = [];
  const out = await proxyReportingRequest(
    { method: 'post', path: '/mandates/m1/report-notes', body: '{"x":1}',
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
