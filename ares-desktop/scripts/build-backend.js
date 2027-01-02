const { spawnSync } = require('child_process');
const fs = require('fs');
const path = require('path');

// W2-804-03: Ares wird nur fuer Windows ausgeliefert. Der Bundle-Vertrag kennt
// genau ein natives Backend-Artefakt (die Windows-EXE); ausserhalb von Windows
// sofort abbrechen, bevor Build-/Dist-/Bundle-Ordner geloescht oder
// PyInstaller gestartet wird.
if (process.platform !== 'win32') {
  console.error(
    `Ares wird nur fuer Windows ausgeliefert; build:backend erzeugt ares-api.exe und ist auf Plattform '${process.platform}' nicht unterstuetzt.`
  );
  process.exit(1);
}

const projectRoot = path.resolve(__dirname, '..', '..');
const backendRoot = path.join(projectRoot, 'ares-backend');
const bundleBackendDir = path.join(projectRoot, 'ares-desktop', 'bundle', 'backend');
const distExe = path.join(backendRoot, 'dist', 'ares-api.exe');
const isWindows = process.platform === 'win32';
// EXE-P (H-187): SQLCipher ist im Release-Build Standard. Die gepackte EXE
// startet nur mit verschluesselter Datenbank (config.ensure_packaged_db_key);
// ein Build ohne SQLCipher (BUILD_WITH_SQLCIPHER=0, nur Diagnose) ergibt eine
// EXE, die mit klarem Startfehler abbricht.
const buildWithSqlcipher = process.env.BUILD_WITH_SQLCIPHER !== '0';

function run(command, args, cwd) {
  const result = spawnSync(command, args, {
    cwd,
    stdio: 'inherit',
    shell: isWindows,
  });

  if (result.status !== 0) {
    process.exit(result.status || 1);
  }
}

function copyIfExists(sourcePath, destPath) {
  if (!fs.existsSync(sourcePath)) {
    return;
  }
  fs.mkdirSync(path.dirname(destPath), { recursive: true });
  fs.copyFileSync(sourcePath, destPath);
}

function ensureMainEntrypoint() {
  const mainPy = fs.readFileSync(path.join(backendRoot, 'main.py'), 'utf8');
  if (!mainPy.includes("if __name__ == '__main__':") && !mainPy.includes('if __name__ == "__main__":')) {
    console.error('main.py has no executable __main__ entry point. The PyInstaller EXE would exit immediately.');
    process.exit(1);
  }
}

fs.rmSync(path.join(backendRoot, 'build'), { recursive: true, force: true });
fs.rmSync(path.join(backendRoot, 'dist'), { recursive: true, force: true });
fs.rmSync(path.join(backendRoot, 'ares-api.spec'), { force: true });
fs.rmSync(bundleBackendDir, { recursive: true, force: true });
fs.mkdirSync(bundleBackendDir, { recursive: true });
ensureMainEntrypoint();

const addDataArg = isWindows
  ? 'ares_schema.sql;.'
  : 'ares_schema.sql:.';
const fontDataArg = isWindows
  ? 'assets/fonts;assets/fonts'
  : 'assets/fonts:assets/fonts';
// X1/X3 (Laenderpakete): Pack-Manifeste und Pack-Texte (DocumentSet) sind
// Daten und muessen neben jurisdictions/*.py im Bundle liegen. Jede neue
// YAML-Datei unter jurisdictions/ gehoert in diese Liste
// (tests/test_jurisdiction_document_set.py prueft das).
const jurisdictionPackManifests = [
  'jurisdictions/ch/pack.yaml',
  'jurisdictions/ch/documents/de-CH/cost_disclosure.yaml',
  'jurisdictions/ch/documents/de-CH/legal.yaml',
];

// W1-803-03: Die Reporting-Sub-App wird in die EXE eingebettet (Ziel
// `reporting_dist`, aufgeloest in ares-backend/main.py). Vorher lag sie nur im
// app.asar, das der Python-Prozess nicht lesen kann -> /reporting gab in jeder
// gepackten App 404. Fail-closed: ohne gebaute Sub-App kein Backend-Build.
const reportingDistDir = path.join(projectRoot, 'ares-desktop', 'frontend', 'reporting', 'dist');
if (!fs.existsSync(path.join(reportingDistDir, 'index.html'))) {
  console.error(
    `Reporting-Sub-App nicht gebaut (${path.join(reportingDistDir, 'index.html')} fehlt). ` +
      'Zuerst `npm run build:reporting` ausfuehren.'
  );
  process.exit(1);
}
// H-220 / C-G1-14: der dist-Ordner wird ungefiltert in die EXE eingebettet und
// unter /reporting/assets ausgeliefert -- keine Source-Map, kein Quelltext.
const { findSourceExposure } = require('./source-map-gate');
const reportingExposure = findSourceExposure(reportingDistDir);
if (reportingExposure.length) {
  console.error(`Reporting-dist enthaelt Source-Maps ('.map') oder Quelltext: ${reportingExposure.join(', ')}`); process.exit(1);
}
// Relativ zu ares-backend (cwd von PyInstaller): run() nutzt unter Windows
// shell:true, ein absoluter Pfad mit Leerzeichen wuerde zerfallen.
const reportingDataArg = `../ares-desktop/frontend/reporting/dist${isWindows ? ';' : ':'}reporting_dist`;

const hiddenImports = [
  'uvicorn.logging',
  'uvicorn.loops',
  'uvicorn.loops.auto',
  'uvicorn.protocols',
  'uvicorn.protocols.http',
  'uvicorn.protocols.http.auto',
  'uvicorn.protocols.websockets',
  'uvicorn.protocols.websockets.auto',
  'uvicorn.lifespan',
  'uvicorn.lifespan.on',
  'sqlalchemy.dialects.sqlite',
  'sqlalchemy.orm',
  'pydantic_settings',
  'jwt',
  'passlib.handlers.bcrypt',
  'multipart',
  'apscheduler.schedulers.background',
  'apscheduler.triggers.cron',
  'aiofiles',
  'yfinance',
  'pandas',
  'numpy',
  'requests',
  'requests.adapters',
  'urllib3',
  'certifi',
  'dateutil',
  'dateutil.tz',
  'tzdata',
  'packaging',
  'anyio',
  'sniffio',
  'starlette',
  'fastapi',
  'bcrypt',
  'services.pdf.documents.anlagestrategie',
  // U-6: advisory_report + depotcheck + backtest fehlten — sie waren
  // seit Sprint U-P26 hinzugekommen und ohne expliziten Hidden-Import
  // wurde der PyInstaller-EXE-Build mit ModuleNotFoundError bei
  // Advisory-Report-Requests laufzeitlich crashen.
  'services.pdf.documents.advisory_report',
  'services.pdf.documents.asset_allocation',
  'services.pdf.documents.backtest',
  'services.pdf.documents.depotcheck',
  'services.pdf.documents.portfolio',
  'services.pdf.documents.protokoll',
  'services.pdf.documents.risikoprofil',
  'services.pdf.documents.vertrag',
  'services.market_data.annual_returns_backfill',
  'services.market_data.asset_class_price_backfill',
  // U-6: advisory_report-Aggregator + advisory_log_service werden
  // lazy aus routers.pdf_reports / routers.allocation importiert —
  // PyInstaller statisch-Analyse uebersieht das.
  'services.advisory_report',
  'services.advisory_log_service',
  // H-180 (EXE-01): Import-Selbsttest des Artefakts (main.py --self-test-imports).
  'packaging_selftest',
  // N-935-01 (H-187): Strategie-Selbsttest (main.py --self-test-strategy).
  'packaging_selftest_strategy',
];

const collectSubmodules = [
  'uvicorn',
  'fastapi',
  'starlette',
  'sqlalchemy',
  'apscheduler',
  'yfinance',
  'pydantic',
  'pydantic_core',
  'pydantic_settings',
  'passlib',
  'bcrypt',
  'pandas',
  'numpy',
  'dateutil',
  'requests',
  'urllib3',
  'anyio',
  'services.pdf',
  // U-6: defensive Erweiterung — neue Module unter routers/, services/,
  // models/ koennen so dazukommen ohne build-backend.js anfassen zu
  // muessen. PyInstaller scannt rekursiv und nimmt alle Sub-Module
  // automatisch mit.
  'services',
  'routers',
  'models',
  'jurisdictions',
  // H-180 (EXE-01): core/ und schemas/ wurden bisher nur ueber statische
  // Imports erfasst; scipy 1.18 laedt scipy._external.array_api_compat.*
  // dynamisch -- ohne diese Zeile fiel die gepackte EXE still vom
  // stochastischen Optimizer auf den House-Matrix-Default zurueck.
  'core',
  'schemas',
  'scipy._external',
];

// H-180 (EXE-03): Build-Kennung (Version aus package.json, Git-SHA) wird in die
// EXE eingebettet (ares_build_info.json, gelesen von config.build_info) und als
// Windows-Dateieigenschaften gesetzt. Nur unter build/ (gitignored) erzeugt;
// der Build veraendert keine versionierte Datei.
const desktopPackage = JSON.parse(fs.readFileSync(path.join(projectRoot, 'ares-desktop', 'package.json'), 'utf8'));
function gitHeadSha() {
  const result = spawnSync('git', ['rev-parse', 'HEAD'], { cwd: projectRoot, encoding: 'utf8' });
  const sha = (result.stdout || '').trim();
  return /^[0-9a-f]{40}$/.test(sha) ? sha : 'unknown';
}
const buildInfo = {
  product: desktopPackage.productName,
  version: desktopPackage.version,
  git_sha: process.env.ARES_BUILD_SHA || gitHeadSha(),
};
const generatedDir = path.join(backendRoot, 'build', 'ares-generated');
fs.mkdirSync(generatedDir, { recursive: true });
const buildInfoFile = path.join(generatedDir, 'ares_build_info.json');
fs.writeFileSync(buildInfoFile, `${JSON.stringify(buildInfo, null, 2)}\n`, 'utf8');
const versionParts = String(buildInfo.version).split('.').map((n) => Number.parseInt(n, 10) || 0);
while (versionParts.length < 4) versionParts.push(0);
const versionTuple = versionParts.slice(0, 4).join(', ');
const versionFile = path.join(generatedDir, 'ares-api-version.txt');
fs.writeFileSync(versionFile, `VSVersionInfo(
  ffi=FixedFileInfo(filevers=(${versionTuple}), prodvers=(${versionTuple}), mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040704b0', [
      StringStruct('ProductName', '${buildInfo.product}'),
      StringStruct('FileDescription', '${buildInfo.product} Backend'),
      StringStruct('FileVersion', '${buildInfo.version}'),
      StringStruct('ProductVersion', '${buildInfo.version}'),
      StringStruct('InternalName', 'ares-api'),
      StringStruct('OriginalFilename', 'ares-api.exe'),
      StringStruct('Comments', 'Build ${buildInfo.git_sha}')])]),
    VarFileInfo([VarStruct('Translation', [0x0407, 1200])])
  ]
)
`, 'utf8');
console.log(`Build-Kennung: ${buildInfo.product} ${buildInfo.version} (${buildInfo.git_sha})`);

// H10 (DSG-Technikaudit 2026-11-11): versionierte Datenschutz-Daten
// (Bearbeitungsverzeichnis, Egress-Manifest) liegen unter config/ und werden
// zur Laufzeit gelesen; fehlen sie, bleibt die kundenwirksame Ausgabe bzw.
// jeder externe Kanal gesperrt (fail-closed).
const privacyConfigFiles = [
  'config/processing_activities.json',
  'config/outbound_processing_manifest.json',
];

// K-15 (Kaeuferpruefung H-282): die Freigabedateien der Depotdaten-Policy und
// der Vor-Ort-Signatur werden zur Laufzeit relativ zum Backend-Root gelesen
// (services/portfolio_data_policy.py, services/onsite_signature/policy.py).
// Sie fehlten in der EXE; "nicht ladbar" gilt dort als "nie aktiv" -- die
// Funktionen blieben im gepackten Produkt unabhaengig vom Freigabestand
// gesperrt. Jede Datei, die Laufzeitcode ueber einen gepackten Pfad laedt,
// gehoert in eine dieser Listen (tests/test_k15_packaged_runtime_data_files.py).
const releasePolicyFiles = [
  'config/portfolio_data_policy.json',
  'config/onsite_signature_policy.json',
];

// d1chf2 (H-354 P2-G): versioniertes Referenzpaket der Jahresrenditen
// (Schweizer Anleihen, amtliche Jahreswerte). Der Lader
// (services/market_data/symbol_catalog.py) liest es relativ zum Backend-Root;
// fehlt es, bleibt die Reihe leer und der CHF-Backtest gesperrt (fail-closed).
const referenceDataFiles = [
  'config/reference_returns_sbi_aaa_bbb_tr.json',
  // d1chf3 (H-354 B-1): Modellreihe Obligationen CHF fuer den Stress (SNB-Renditen).
  'config/stress_model_bonds_chf.json',
  // h357b (Codex C-H357-04): Freigabeverzeichnis der Modellreihe; fehlt es, gilt
  // keine Freigabe (Modellwerte im Kundenkanal nicht berechnet).
  'config/stress_model_releases.json',
];

// K-16 (Drittlizenzen): ohne aktuelle Hinweisdatei kein Build. `check` prueft
// das Inventar gegen die Lockdateien, die Lizenz-Positivliste und dass
// ares-backend/THIRD_PARTY_NOTICES.md dem Inventar entspricht.
const noticesTool = path.join(projectRoot, 'scripts', 'generate_third_party_notices.py');
const noticesFile = path.join(backendRoot, 'THIRD_PARTY_NOTICES.md');
function runNoticesTool(args) {
  // Ohne cmd.exe (shell:false): Pfade mit Leerzeichen bleiben ein Argument.
  const result = spawnSync('python', [noticesTool, ...args], { cwd: backendRoot, encoding: 'utf8', shell: false });
  if (result.status !== 0) {
    console.error(String(result.stdout || ''));
    console.error(String(result.stderr || result.error || ''));
    console.error(`Drittlizenz-Pruefung fehlgeschlagen: python scripts/generate_third_party_notices.py ${args[0]}`);
    process.exit(1);
  }
  return String(result.stdout || '');
}
runNoticesTool(['check']);
// K-16 (LGPL): die LGPL-Pakete werden NICHT in die Ein-Datei-EXE eingebettet,
// sondern unveraendert als ersetzbare Dateien nach bundle/backend/lgpl kopiert
// (landet per extraResources neben ares-api.exe). Die EXE laedt sie ueber
// packaging_lgpl_rthook.py. `lgpl-export` liefert die Modulnamen, die
// PyInstaller auslassen muss, und schreibt ares_lgpl_dependencies.py: dessen
// Importe (Standardbibliothek, Fremdpakete) braucht die EXE weiterhin, obwohl
// PyInstaller die ausgelagerten Pakete nicht mehr analysiert.
const lgplDir = path.join(bundleBackendDir, 'lgpl');
const lgplExport = JSON.parse(
  runNoticesTool(['lgpl-export', '--dest', lgplDir, '--hook-dir', generatedDir]).trim().split(/\r?\n/).pop()
);
if (!Array.isArray(lgplExport.excluded_modules) || lgplExport.excluded_modules.length === 0) {
  console.error('lgpl-export lieferte keine ausgelagerten Module.');
  process.exit(1);
}
console.log(`LGPL-Pakete als ersetzbare Dateien: ${lgplExport.packages.join(', ')} -> ${lgplDir}`);

const pyInstallerArgs = [
  '--noconfirm',
  '--clean',
  '--onefile',
  '--name',
  'ares-api',
  '--add-data',
  addDataArg,
  '--add-data',
  fontDataArg,
  '--add-data',
  reportingDataArg,
  '--add-data',
  // Relativ zu ares-backend (shell:true, siehe reportingDataArg).
  isWindows ? 'build/ares-generated/ares_build_info.json;.' : 'build/ares-generated/ares_build_info.json:.',
  '--version-file',
  'build/ares-generated/ares-api-version.txt',
  // K-16: Hinweise zu Drittkomponenten auch in der EXE selbst.
  '--add-data',
  isWindows ? 'THIRD_PARTY_NOTICES.md;.' : 'THIRD_PARTY_NOTICES.md:.',
  // K-16 (LGPL): Finder fuer den Ordner lgpl, Importe der ausgelagerten Pakete.
  '--runtime-hook',
  'packaging_lgpl_rthook.py',
  '--paths',
  'build/ares-generated',
  '--hidden-import',
  'ares_lgpl_dependencies',
];
for (const mod of lgplExport.excluded_modules) {
  pyInstallerArgs.push('--exclude-module', mod);
}
for (const manifest of jurisdictionPackManifests) {
  const targetDir = path.posix.dirname(manifest);
  pyInstallerArgs.push('--add-data', isWindows ? `${manifest};${targetDir}` : `${manifest}:${targetDir}`);
}

// d1chf2 (H-354 P2-G): + versioniertes Referenzpaket (referenceDataFiles).
for (const file of [...privacyConfigFiles, ...releasePolicyFiles, ...referenceDataFiles]) {
  pyInstallerArgs.push('--add-data', isWindows ? `${file};config` : `${file}:config`);
}

for (const mod of hiddenImports) {
  pyInstallerArgs.push('--hidden-import', mod);
}
for (const mod of collectSubmodules) {
  pyInstallerArgs.push('--collect-submodules', mod);
}
for (const pkg of [
  'fastapi',
  'starlette',
  'uvicorn',
  'sqlalchemy',
  'pydantic',
  'pydantic-settings',
  'passlib',
  'apscheduler',
  'yfinance',
  'pandas',
  'numpy',
  'requests',
  'urllib3',
  'certifi',
  'python-dateutil',
  'tzdata',
]) {
  pyInstallerArgs.push('--copy-metadata', pkg);
}

if (buildWithSqlcipher) {
  // Fail-closed: ohne installierten Treiber kein Release-Build (PyInstaller
  // meldet einen fehlenden --hidden-import nur als Warnung).
  const probe = spawnSync('python', ['-c', 'import sqlcipher3; print(sqlcipher3.connect(":memory:").execute("PRAGMA cipher_version").fetchone()[0])'], {
    cwd: backendRoot,
    encoding: 'utf8',
    shell: false, // ohne cmd.exe: das Python-Argument enthaelt Anfuehrungszeichen
  });
  if (probe.status !== 0 || !String(probe.stdout || '').trim()) {
    console.error(String(probe.stderr || probe.error || '').slice(-2000));
    console.error('SQLCipher-Treiber (sqlcipher3) fehlt: pip install --require-hashes --only-binary=:all: -r ares-backend/requirements-sqlcipher.txt');
    process.exit(1);
  }
  console.log(`SQLCipher im Build: ${String(probe.stdout).trim()}`);
  pyInstallerArgs.push('--hidden-import', 'sqlcipher3');
  pyInstallerArgs.push('--collect-submodules', 'sqlcipher3');
}

pyInstallerArgs.push('main.py');

run('pyinstaller', pyInstallerArgs, backendRoot);

if (!fs.existsSync(distExe)) {
  console.error(`Expected executable was not created: ${distExe}`);
  process.exit(1);
}

copyIfExists(distExe, path.join(bundleBackendDir, 'ares-api.exe'));
// DESK-002 (Codex-Audit 2026-08-26): frueher wurde ein evtl. vorhandenes
// ares-backend/.env (mit echten SECRET_KEY/DB_KEY/API-Key-Werten des
// Build-Rechners) 1:1 in den Bundle-Ordner kopiert. package.json packt
// bundle/backend komplett per extraResources in JEDEN Installer, der auf
// diesem Rechner gebaut wird -- damit haetten echte Produktionsgeheimnisse
// in jeder ausgelieferten .exe gesteckt. Ein .env mit echten Werten darf
// NIE gebaut, kopiert oder ausgeliefert werden. Nur die secret-freie
// .env.example (Platzhalter-Werte) bleibt Teil des Bundles;
// scripts/bundle-secret-scan.js prueft das nach diesem Build-Schritt
// zusaetzlich als harte Absicherung.
copyIfExists(path.join(backendRoot, '.env.example'), path.join(bundleBackendDir, '.env.example'));
copyIfExists(path.join(backendRoot, 'README_price_updater.md'), path.join(bundleBackendDir, 'README_price_updater.md'));
// K-16: Hinweisdatei lesbar neben der EXE (resources/backend/THIRD_PARTY_NOTICES.md).
fs.copyFileSync(noticesFile, path.join(bundleBackendDir, 'THIRD_PARTY_NOTICES.md'));
// K-16 (Codex H-287): Lizenzdokument der Python-Laufzeit dieses Builds unveraendert neben
// die EXE (LICENSE.python.txt). Es deckt die eingebetteten Dateien der Laufzeit und die
// C/C++-Laufzeit von Microsoft ab; fehlt es in der Build-Umgebung, bricht der Build ab.
runNoticesTool(['runtime-license', '--dest', bundleBackendDir]);
console.log(`Backend bundle ready at ${path.join(bundleBackendDir, 'ares-api.exe')}`);
