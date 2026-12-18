'use strict';
/*
 * H-220 / C-G1-14: Kein Originalquelltext im Kundenartefakt.
 *
 * Der Reporting-Produktionsbuild erzeugte vollstaendige Source-Maps mit
 * eingebettetem TypeScript-/React-Quelltext (sourcesContent). package.json nahm
 * sie nur aus dem ASAR aus; build-backend.js bettete den ganzen dist-Ordner in
 * die Backend-EXE ein und /reporting/assets servierte ihn. Diese Pruefung ist
 * die gemeinsame, fail-closed Sperre fuer release-check.js und build-backend.js:
 * - jede Datei mit Endung .map;
 * - jede Text-Datei mit sourceMappingURL-Verweis oder sourcesContent;
 * - TypeScript-/TSX-Quellen.
 * Reine Logik ohne Electron-Abhaengigkeit (tests/source-map-gate.test.js).
 */
const fs = require('node:fs');
const path = require('node:path');

const SOURCE_SUFFIXES = Object.freeze(['.map', '.ts', '.tsx', '.mts', '.cts']);
const TEXT_SUFFIXES = Object.freeze(['.js', '.mjs', '.cjs', '.css', '.html', '.json']);
const MAX_SCAN_BYTES = 64 * 1024 * 1024;
const EMBEDDED_SOURCE = /\/[/*][#@]\s*sourceMappingURL=|"sourcesContent"\s*:/;

/** Relative Pfade aller Dateien unter ``root``, die Quelltext offenlegen. */
function findSourceExposure(root) {
  const findings = [];
  if (!fs.existsSync(root)) return findings;
  const walk = (dir) => {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) {
        walk(full);
        continue;
      }
      const rel = path.relative(root, full).split(path.sep).join('/');
      const lower = entry.name.toLowerCase();
      if (lower.endsWith('.d.ts')) {
        findings.push(rel);
        continue;
      }
      if (SOURCE_SUFFIXES.some((suffix) => lower.endsWith(suffix))) {
        findings.push(rel);
        continue;
      }
      if (TEXT_SUFFIXES.some((suffix) => lower.endsWith(suffix))) {
        const size = fs.statSync(full).size;
        if (size > MAX_SCAN_BYTES) {
          findings.push(`${rel} (zu gross fuer die Pruefung)`);
          continue;
        }
        if (EMBEDDED_SOURCE.test(fs.readFileSync(full, 'utf8'))) findings.push(rel);
      }
    }
  };
  walk(root);
  return findings.sort();
}

module.exports = { findSourceExposure, EMBEDDED_SOURCE, SOURCE_SUFFIXES };

if (require.main === module) {
  const target = process.argv[2];
  if (!target) {
    console.error('Aufruf: node scripts/source-map-gate.js <verzeichnis>');
    process.exit(2);
  }
  const found = findSourceExposure(path.resolve(target));
  if (found.length) {
    console.error(`Quelltext/Source-Maps ('.map') im Artefakt: ${found.join(', ')}`); process.exit(1);
  }
  console.log(`OK keine Source-Maps oder Quelltext unter ${target}`);
}
