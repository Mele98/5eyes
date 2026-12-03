const fs = require('fs');
const path = require('path');
const { evaluateBuildGate } = require('../update-gate.js');
const { findExternalFrontendReferences } = require('./frontend-external-refs.js');

// W2-804-03: Ares wird nur fuer Windows ausgeliefert. Ausserhalb von Windows
// sofort abbrechen, statt die uebrigen Pruefungen gegen ein Windows-Bundle
// (Backend-EXE, .ico-Ressourcen) laufen zu lassen.
if (process.platform !== 'win32') {
  console.log('Release-Preflight für Ares');
  console.error(
    `FEHLER: Ares wird nur fuer Windows ausgeliefert; Release-Preflight auf Plattform '${process.platform}' nicht unterstuetzt.`
  );
  process.exit(1);
}

const projectRoot = path.resolve(__dirname, '..');
const packageJson = JSON.parse(fs.readFileSync(path.join(projectRoot, 'package.json'), 'utf8'));
const strict = process.env.STRICT_RELEASE === '1';
const frontendHtmlPath = path.join(projectRoot, 'frontend', 'ares.html');
const frontendHtml = fs.readFileSync(frontendHtmlPath, 'utf8');
const backendRoot = path.resolve(projectRoot, '..', 'ares-backend');

function exists(relPath) {
  return fs.existsSync(path.join(projectRoot, relPath));
}

const warnings = [];
const errors = [];

['assets/icons/app.ico', 'assets/icons/installer-icon.ico', 'assets/icons/uninstaller-icon.ico'].forEach((file) => {
  if (!exists(file)) {
    errors.push(`Fehlende Build-Ressource: ${file}`);
  }
});

[
  'CormorantGaramond-Regular.ttf',
  'CormorantGaramond-Italic.ttf',
  'CormorantGaramond-SemiBold.ttf',
  'Inter-Regular.ttf',
  'Inter-SemiBold.ttf',
  'Inter-Medium.ttf',
  'DMMono-Regular.ttf',
].forEach((file) => {
  const fontPath = path.join(backendRoot, 'assets', 'fonts', file);
  if (!fs.existsSync(fontPath)) {
    errors.push(`Fehlende PDF-Font-Ressource: ares-backend/assets/fonts/${file}`);
  }
});

if (!frontendHtml.trim().endsWith('</html>')) {
  errors.push('frontend/ares.html endet nicht sauber mit </html>.');
}

// U-6: Sub-App muss vor dem electron-builder-Lauf gebaut sein, sonst
// landet eine veraltete oder leere `dist/` im Installer.
const reportingDistIndex = path.join(projectRoot, 'frontend', 'reporting', 'dist', 'index.html');
const reportingSrcEntry = path.join(projectRoot, 'frontend', 'reporting', 'src', 'main.tsx');
if (!fs.existsSync(reportingDistIndex)) {
  errors.push(
    'frontend/reporting/dist/index.html fehlt. `npm run build:reporting` ausfuehren oder `npm run dist:win` (chained den Build automatisch).'
  );
} else if (fs.existsSync(reportingSrcEntry)) {
  const distMtime = fs.statSync(reportingDistIndex).mtimeMs;
  const srcMtime = fs.statSync(reportingSrcEntry).mtimeMs;
  if (srcMtime > distMtime) {
    warnings.push(
      'frontend/reporting/dist ist aelter als frontend/reporting/src — Sub-App vor Release neu bauen (`npm run build:reporting`).'
    );
    if (strict) {
      errors.push('STRICT_RELEASE=1: reporting/dist ist veraltet gegen reporting/src.');
    }
  }
}

// H-220 / C-G1-14: keine Source-Map und kein Quelltext im Reporting-dist (es
// landet im ASAR UND in der Backend-EXE) -- immer ein Fehler, nicht nur STRICT.
{
  const { findSourceExposure } = require('./source-map-gate');
  const exposure = findSourceExposure(path.join(projectRoot, 'frontend', 'reporting', 'dist'));
  const sourceMaps = exposure.filter((rel) => rel.endsWith('.map'));
  const sources = exposure.filter((rel) => !rel.endsWith('.map'));
  if (sourceMaps.length) errors.push(`${sourceMaps.length} Source-Map(s) im Reporting-dist: ${sourceMaps.join(', ')}`);
  if (sources.length) errors.push(`Quelltext/Map-Verweis im Reporting-dist: ${sources.join(', ')}`);
}

// U-6: bundle/backend/ares-api.exe muss existieren, sonst hat der
// electron-builder-Lauf keinen Backend-Server zum Mitpacken.
const bundleBackendExe = path.join(projectRoot, 'bundle', 'backend', 'ares-api.exe');
if (!fs.existsSync(bundleBackendExe)) {
  warnings.push(
    'bundle/backend/ares-api.exe fehlt. `npm run build:backend` ausfuehren (laeuft automatisch in `npm run dist:win`).'
  );
  if (strict) {
    errors.push('STRICT_RELEASE=1: bundle/backend/ares-api.exe fehlt.');
  }
}

if (frontendHtml.includes('vendor/chart.min.js') && !exists('frontend/vendor/chart.min.js')) {
  warnings.push('Lokale Chart.js-Referenz vorhanden, aber frontend/vendor/chart.min.js fehlt noch. vendor_assets.py ausführen.');
  if (strict) {
    errors.push('STRICT_RELEASE=1 gesetzt, aber vendor/chart.min.js fehlt.');
  }
}

// N-875-02: ares.html UND alle lokal eingebundenen Dateien (ares.css,
// ausgelagerte Skripte, Module, vendor/) pruefen, nicht nur ares.html.
const remainingExternal = findExternalFrontendReferences(path.join(projectRoot, 'frontend')).map(
  (finding) => `${finding.file}: ${finding.marker}`
);
if (remainingExternal.length > 0) {
  warnings.push(`Frontend enthält noch externe CDN-/Font-Referenzen: ${remainingExternal.join(', ')}`);
  if (strict) {
    errors.push('STRICT_RELEASE=1 gesetzt, aber externe Frontend-Referenzen sind noch vorhanden.');
  }
}

// UPDATE-001: Auto-Update ist ein Build-Gate (fail-closed). Ohne
// UPDATES_ENABLED=true bleibt build.publish null und der Updater wird im
// Artefakt nicht registriert; mit UPDATES_ENABLED=true muss die Konfiguration
// (HTTPS-Feed-URL + Code-Signing) vollstaendig sein, sonst bricht der Build ab.
const updateGate = evaluateBuildGate({ env: process.env, packageJson });
errors.push(...updateGate.errors);
if (!updateGate.updatesEnabled) {
  warnings.push('Auto-Update ist im Build deaktiviert (UPDATES_ENABLED=false).');
}

if (!process.env.CSC_LINK) {
  warnings.push('CSC_LINK nicht gesetzt. Der Windows-Build wird unsigniert erstellt.');
}
if (!process.env.CSC_KEY_PASSWORD && process.env.CSC_LINK) {
  warnings.push('CSC_LINK gesetzt, aber CSC_KEY_PASSWORD fehlt. Signierung wird scheitern.');
  if (strict) {
    errors.push('STRICT_RELEASE=1 gesetzt, aber CSC_KEY_PASSWORD fehlt.');
  }
}

console.log('Release-Preflight für Ares');
for (const warning of warnings) console.warn(`WARNUNG: ${warning}`);
for (const error of errors) console.error(`FEHLER: ${error}`);

if (errors.length > 0) {
  process.exit(1);
}
