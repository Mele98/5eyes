'use strict';
// H-220 / C-G1-14: kein Originalquelltext (Source-Maps, TypeScript) im Kundenartefakt.
const test = require('node:test');
const assert = require('node:assert');
const childProcess = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { findSourceExposure } = require('../scripts/source-map-gate');

const ROOT = path.join(__dirname, '..');

function tempDist(files) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'ares-dist-'));
  for (const [rel, text] of Object.entries(files)) {
    const full = path.join(dir, rel);
    fs.mkdirSync(path.dirname(full), { recursive: true });
    fs.writeFileSync(full, text);
  }
  return dir;
}

test('sauberer Build ohne Maps besteht (Positivkontrolle)', () => {
  const dir = tempDist({
    'index.html': '<!doctype html><script type="module" src="/reporting/assets/index-a.js"></script>',
    'assets/index-a.js': 'const rows=[1,2].map((r)=>r*2);export{rows};',
    'assets/index-a.css': 'body{margin:0}',
  });
  assert.deepStrictEqual(findSourceExposure(dir), []);
});

test('Mutation: synthetische Map, Map-Verweis, sourcesContent oder TS-Quelle sind rot', () => {
  for (const [rel, text] of [
    ['assets/index-a.js.map', '{"version":3}'],
    ['assets/index-b.js', 'x();\n//# sourceMappingURL=index-b.js.map'],
    ['assets/index-c.css', 'a{}\n/*# sourceMappingURL=index-c.css.map */'],
    ['assets/bundle.json', '{"version":3,"sourcesContent":["export const geheim = 1;"]}'],
    ['src/main.tsx', 'export {};'],
    ['assets/types.d.ts', 'export {};'],
  ]) {
    const dir = tempDist({ 'index.html': '<!doctype html>', [rel]: text });
    assert.deepStrictEqual(findSourceExposure(dir), [rel], rel);
  }
});

test('release-check.js und build-backend.js brechen bei einer Map fail-closed ab', () => {
  for (const file of ['scripts/release-check.js', 'scripts/build-backend.js']) {
    const text = fs.readFileSync(path.join(ROOT, file), 'utf8');
    assert.match(text, /require\('\.\/source-map-gate'\)/, file);
    assert.match(text, /findSourceExposure\(/, file);
  }
  const builder = fs.readFileSync(path.join(ROOT, 'scripts', 'build-backend.js'), 'utf8');
  const gateAt = builder.indexOf('findSourceExposure(reportingDistDir)');
  assert.ok(gateAt > 0 && gateAt < builder.indexOf('const reportingDataArg'), 'Sperre vor dem Einbetten');
  assert.match(builder.slice(gateAt, gateAt + 400), /process\.exit\(1\)/);
  const check = fs.readFileSync(path.join(ROOT, 'scripts', 'release-check.js'), 'utf8');
  assert.match(check, /if \(sourceMaps\.length\) errors\.push\(/);
  assert.match(check, /if \(sources\.length\) errors\.push\(/);
});

test('CLI der Sperre: Exit 1 bei Map, 0 bei sauberem Build', () => {
  const gate = path.join(ROOT, 'scripts', 'source-map-gate.js');
  const bad = tempDist({ 'index.html': '<!doctype html>', 'assets/a.js.map': '{}' });
  const good = tempDist({ 'index.html': '<!doctype html>', 'assets/a.js': 'x()' });
  assert.strictEqual(childProcess.spawnSync(process.execPath, [gate, bad]).status, 1);
  assert.strictEqual(childProcess.spawnSync(process.execPath, [gate, good]).status, 0);
});

test('Produktions-Build erzeugt keine Source-Maps', () => {
  const vite = fs.readFileSync(path.join(ROOT, 'frontend', 'reporting', 'vite.config.ts'), 'utf8');
  assert.match(vite, /\bsourcemap:\s*false\b/);
  assert.doesNotMatch(vite, /\bsourcemap:\s*(true|'inline'|"inline"|'hidden'|"hidden")/);
});
