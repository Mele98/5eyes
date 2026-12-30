/**
 * S4b (H-208 / C-H207-06): typisierte Startstatusdatei und describeBackendExit.
 *
 * Teil 1: startup-status.js (Kanal, einmaliges Lesen, alle Ablehnungsgruende).
 * Teil 2: describeBackendExit in main.js mit gestubbtem `electron` -- Code 3
 *         mit gueltigem Status zeigt den typisierten deutschen Text, ohne
 *         Status die allgemeine Meldung; nie ein Pfad oder Schluessel.
 *
 * Lauf: `node --test tests/startup-status.test.js` (kein echtes Electron).
 */
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const Module = require('module');
const fs = require('fs');
const os = require('os');
const path = require('path');

const ss = require(path.join(__dirname, '..', 'startup-status.js'));

function tmpRuntime() {
  return fs.mkdtempSync(path.join(os.tmpdir(), 'ares-s4b-'));
}

function statusText(channel, overrides = {}) {
  const reason = overrides.reason_code || 'PACKAGED_DB_KEY_STORE_MISSING_FOR_EXISTING_DB';
  const [messageKey, retryable] = ss.STARTUP_REASONS[reason] || ['x', false];
  const body = {
    correlation_id: channel.correlationId,
    message_key: messageKey,
    reason_code: reason,
    retryable,
    schema: ss.STARTUP_STATUS_SCHEMA,
    ...overrides,
  };
  const ordered = {};
  for (const key of Object.keys(body).sort()) ordered[key] = body[key];
  return JSON.stringify(ordered);
}

function newChannel() {
  return ss.createStartupStatusChannel(path.join(tmpRuntime(), 'runtime'));
}

// ── Teil 1 ─────────────────────────────────────────────────────────────────
test('Kanal: zufaelliger Dateiname und Korrelations-ID im privaten Runtime-Ordner', () => {
  const a = newChannel();
  const b = newChannel();
  assert.match(path.basename(a.file), /^startup-[0-9a-f]{32}\.json$/);
  assert.match(a.correlationId, /^[0-9a-f]{32}$/);
  assert.notStrictEqual(a.correlationId, b.correlationId);
  assert.strictEqual(path.dirname(a.file), a.runtimeDir);
  assert.ok(!fs.existsSync(a.file), 'die Shell legt die Datei nie selbst an');
});

test('gueltiger Status wird genau einmal gelesen und danach geloescht', () => {
  const channel = newChannel();
  fs.writeFileSync(channel.file, statusText(channel));
  const result = ss.readStartupStatus(channel);
  assert.strictEqual(result.problem, null);
  assert.deepStrictEqual({ ...result.status }, {
    reason_code: 'PACKAGED_DB_KEY_STORE_MISSING_FOR_EXISTING_DB',
    message_key: 'db_key_store_missing_existing_db',
    retryable: false,
  });
  assert.ok(!fs.existsSync(channel.file));
  assert.strictEqual(ss.readStartupStatus(channel).problem, 'missing');
});

test('Backend endet vor dem Schreiben: kein Status', () => {
  assert.deepStrictEqual(ss.readStartupStatus(newChannel()), { status: null, problem: 'missing' });
});

const REJECTIONS = [
  ['falsche Korrelation', (c) => statusText(c, { correlation_id: 'f'.repeat(32) }), 'correlation'],
  ['unbekannter Grund', (c) => statusText(c, { reason_code: 'ERFUNDEN', message_key: 'x' }), 'reason'],
  ['falscher Meldungsschluessel', (c) => statusText(c, { message_key: 'db_key_conflict' }), 'reason'],
  ['falsches retryable', (c) => statusText(c, { retryable: true }), 'reason'],
  ['anderes Schema', (c) => statusText(c, { schema: 'ares-startup-status/2' }), 'schema'],
  ['Zusatzfeld (Pfad)', (c) => statusText(c, { path: 'C:/geheim/ares.db' }), 'schema'],
  ['kaputtes JSON', () => '{"schema":', 'malformed'],
  ['Leerzeichen/andere Form', (c) => statusText(c).replace(',', ', '), 'schema'],
  ['doppelter Schluessel', (c) => statusText(c).replace('{', `{"schema":"x",`), 'schema'],
  ['Nicht-ASCII', (c) => statusText(c).replace('PACKAGED', 'PÄCKAGED'), 'malformed'],
];
for (const [name, build, problem] of REJECTIONS) {
  test(`abgelehnt: ${name}`, () => {
    const channel = newChannel();
    fs.writeFileSync(channel.file, build(channel));
    const result = ss.readStartupStatus(channel);
    assert.strictEqual(result.status, null);
    assert.strictEqual(result.problem, problem);
    assert.ok(!fs.existsSync(channel.file), 'auch eine abgelehnte Datei wird geloescht');
  });
}

test('abgelehnt: uebergrosse Datei', () => {
  const channel = newChannel();
  fs.writeFileSync(channel.file, 'x'.repeat(ss.MAX_STARTUP_STATUS_BYTES + 1));
  assert.strictEqual(ss.readStartupStatus(channel).problem, 'too-large');
});

test('abgelehnt: alte Datei aus einem frueheren Start', () => {
  const channel = newChannel();
  fs.writeFileSync(channel.file, statusText(channel));
  const old = new Date(channel.createdAt - 60 * 60 * 1000);
  fs.utimesSync(channel.file, old, old);
  assert.strictEqual(ss.readStartupStatus(channel).problem, 'stale');
});

test('abgelehnt: Ordner statt Datei', () => {
  const channel = newChannel();
  fs.mkdirSync(channel.file);
  assert.strictEqual(ss.readStartupStatus(channel).problem, 'not-file');
});

test('abgelehnt: fremder Eigentuemer (POSIX-Pruefung)', () => {
  const channel = newChannel();
  fs.writeFileSync(channel.file, statusText(channel));
  const result = ss.readStartupStatus(channel, { getuid: () => -12345 });
  assert.strictEqual(result.problem, 'owner');
});

/**
 * Reparse-Point an der Stelle der Statusdatei. POSIX: Datei-Symlink. Windows:
 * Datei-Symlink, wenn erlaubt (Entwicklermodus/Admin), sonst eine Junction --
 * ebenfalls ein Reparse-Point, braucht keine Sonderrechte. Nie ein Skip: die
 * Probe ist Pflicht (H-210 Pflichtfix 5, Windows-CI "Packaging Smoke").
 */
function makeFileReparse(target, linkPath) {
  try {
    fs.symlinkSync(target, linkPath, 'file');
    return 'file-symlink';
  } catch (error) {
    if (process.platform !== 'win32') throw error;
  }
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'ares-s4b-junction-'));
  fs.copyFileSync(target, path.join(dir, 'inhalt.json'));
  fs.symlinkSync(dir, linkPath, 'junction');
  return 'junction';
}

test('abgelehnt: Reparse-Point (Symlink/Junction) auf eine fremde Datei, Ziel bleibt unberuehrt', () => {
  const channel = newChannel();
  const target = path.join(tmpRuntime(), 'fremd.json');
  fs.writeFileSync(target, statusText(channel));
  const kind = makeFileReparse(target, channel.file);
  assert.ok(fs.lstatSync(channel.file).isSymbolicLink(), kind);
  assert.strictEqual(ss.readStartupStatus(channel).problem, 'symlink');
  assert.ok(fs.existsSync(target), 'Ziel unberuehrt');
  assert.strictEqual(fs.readFileSync(target, 'utf8'), statusText(channel));
  assert.ok(!fs.existsSync(channel.file) && !lexists(channel.file), 'nur der Link selbst wird entfernt');
});

test('abgelehnt: Ordner-Reparse-Point (Junction/Ordner-Symlink), Inhalt bleibt unberuehrt', () => {
  const channel = newChannel();
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'ares-s4b-zielordner-'));
  fs.writeFileSync(path.join(dir, 'bleibt.txt'), 'bleibt');
  fs.symlinkSync(dir, channel.file, 'junction'); // POSIX: 'junction' wird zum Ordner-Symlink
  assert.ok(fs.lstatSync(channel.file).isSymbolicLink());
  assert.strictEqual(ss.readStartupStatus(channel).problem, 'symlink');
  assert.strictEqual(fs.readFileSync(path.join(dir, 'bleibt.txt'), 'utf8'), 'bleibt');
  assert.ok(!lexists(channel.file), 'der Link ist entfernt, der Zielordner nicht');
  assert.ok(fs.existsSync(dir));
});

test('neuer Kanal raeumt eine liegengebliebene Junction weg, ohne ihr Ziel anzufassen', () => {
  const dir = path.join(tmpRuntime(), 'runtime');
  const first = ss.createStartupStatusChannel(dir);
  const target = fs.mkdtempSync(path.join(os.tmpdir(), 'ares-s4b-rest-'));
  fs.writeFileSync(path.join(target, 'bleibt.txt'), 'bleibt');
  fs.symlinkSync(target, first.file, 'junction');
  ss.createStartupStatusChannel(dir);
  assert.ok(!lexists(first.file));
  assert.strictEqual(fs.readFileSync(path.join(target, 'bleibt.txt'), 'utf8'), 'bleibt');
});

test('Aufraeumen: scheitert unlink an einer Junction, entfernt rmdir nur den Link (nie rekursiv)', () => {
  const calls = [];
  const fakeFs = {
    unlinkSync: (p) => { calls.push(['unlink', p]); const e = new Error('EPERM'); e.code = 'EPERM'; throw e; },
    lstatSync: (p) => { calls.push(['lstat', p]); return { isSymbolicLink: () => true }; },
    rmdirSync: (p, opts) => { calls.push(['rmdir', p, opts]); },
  };
  ss.discardStartupStatus({ file: 'X:/runtime/startup-' + 'a'.repeat(32) + '.json' }, { fsImpl: fakeFs });
  assert.deepStrictEqual(calls.map((c) => c[0]), ['unlink', 'lstat', 'rmdir']);
  assert.strictEqual(calls[2][2], undefined, 'rmdir ohne recursive');
  const noLink = [];
  ss.discardStartupStatus({ file: 'X:/runtime/startup-b.json' }, { fsImpl: {
    unlinkSync: () => { throw new Error('EPERM'); },
    lstatSync: () => ({ isSymbolicLink: () => false }),
    rmdirSync: () => { noLink.push('rmdir'); },
  } });
  assert.deepStrictEqual(noLink, [], 'ein echter Ordner wird nie entfernt');
});

function lexists(p) {
  try {
    fs.lstatSync(p);
    return true;
  } catch (_error) {
    return false;
  }
}

test('abgelehnt: Datei ausserhalb des Runtime-Ordners', () => {
  const channel = newChannel();
  const foreign = { ...channel, file: path.join(tmpRuntime(), path.basename(channel.file)) };
  fs.writeFileSync(foreign.file, statusText(channel));
  assert.strictEqual(ss.readStartupStatus(foreign).problem, 'location');
});

test('neuer Kanal raeumt Reste frueherer Starts weg', () => {
  const dir = path.join(tmpRuntime(), 'runtime');
  const first = ss.createStartupStatusChannel(dir);
  fs.writeFileSync(first.file, statusText(first));
  fs.writeFileSync(path.join(first.runtimeDir, '.ares-startup-abc.tmp'), 'x');
  fs.writeFileSync(path.join(first.runtimeDir, 'andere-datei.txt'), 'bleibt');
  ss.createStartupStatusChannel(dir);
  assert.deepStrictEqual(fs.readdirSync(first.runtimeDir), ['andere-datei.txt']);
});

// ── Teil 2: describeBackendExit in main.js ──────────────────────────────────
const tmpUserData = fs.mkdtempSync(path.join(os.tmpdir(), 'ares-s4b-userdata-'));
const electronStub = {
  app: {
    getPath: () => tmpUserData,
    requestSingleInstanceLock: () => true,
    on: () => {},
    whenReady: () => new Promise(() => {}),
    getVersion: () => '0.0.0-test',
    isPackaged: false,
    setAppUserModelId() {},
    quit: () => {},
  },
  BrowserWindow: class { static getAllWindows() { return []; } },
  dialog: { showErrorBox: () => {}, showSaveDialog: async () => ({ canceled: true }) },
  ipcMain: { handle: () => {} },
  safeStorage: { isEncryptionAvailable: () => false, getSelectedStorageBackend: () => 'basic_text' },
  shell: { openExternal: async () => true },
  Menu: { setApplicationMenu() {}, buildFromTemplate: () => ({}) },
  nativeTheme: {},
};
const originalLoad = Module._load;
Module._load = function (request, parent, isMain) {
  if (request === 'electron') return electronStub;
  if (request === 'electron-updater') return { autoUpdater: { on: () => {}, checkForUpdates: async () => {} } };
  return originalLoad.call(this, request, parent, isMain);
};
const mainExports = require(path.join(__dirname, '..', 'main.js'));
Module._load = originalLoad;

test('Code 3 mit gueltigem Status: typisierte Meldung mit sicheren Schritten', () => {
  const report = mainExports.describeBackendExit(3, {
    reason_code: 'PACKAGED_DB_KEY_STORE_MISSING_FOR_EXISTING_DB', message_key: 'db_key_store_missing_existing_db',
    retryable: false,
  });
  assert.strictEqual(report.reasonCode, 'PACKAGED_DB_KEY_STORE_MISSING_FOR_EXISTING_DB');
  assert.match(report.title, /Schlüsselablage/);
  assert.match(report.message, /Nächste Schritte/);
  assert.match(report.message, /nicht löschen/);
  assert.match(report.message, /Rückgabewert 3/);
  assert.match(report.message, /Grund PACKAGED_DB_KEY_STORE_MISSING_FOR_EXISTING_DB/);
});

test('ohne gueltigen Status: allgemeine Meldung, Rohcode nur in den technischen Angaben', () => {
  for (const [code, status] of [[3, null], [1, null], [3, { reason_code: 'ERFUNDEN' }], [null, null]]) {
    const report = mainExports.describeBackendExit(code, status);
    assert.strictEqual(report.reasonCode, null);
    assert.strictEqual(report.title, 'Ares konnte nicht starten');
    assert.match(report.message, /Ein genauer Grund liegt nicht vor/);
    assert.match(report.message, /Technische Angaben: Rückgabewert/);
  }
});

test('jeder bekannte Grund hat einen deutschen Text; kein Text nennt Pfade oder Schluesselmaterial', () => {
  const reasons = Object.keys(ss.STARTUP_REASONS).sort();
  assert.deepStrictEqual(Object.keys(mainExports.BACKEND_START_MESSAGES).sort(), reasons);
  for (const reason of reasons) {
    const report = mainExports.describeBackendExit(3, { reason_code: reason });
    assert.strictEqual(report.reasonCode, reason);
    assert.ok(!/[A-Za-z]:[\\/]|\\\\|\/home\/|\/Users\/|\.db\b|\.dpapi\b|[0-9a-f]{32}/.test(report.message), reason);
    assert.ok(!/(neu(en)? Schlüssel (erzeugen|anlegen)|Verschlüsselung (umgehen|ausschalten)|Datenbank (ersetzen|löschen))(?! nicht)/i
      .test(report.message.replace(/nicht löschen, umbenennen oder ersetzen/g, '')), reason);
  }
});

test('Kind-Umgebung: nur Pfad und Korrelations-ID, immer gesetzt', () => {
  const channel = newChannel();
  const env = mainExports.buildBackendChildEnv({ host: '127.0.0.1', port: 8123 }, channel);
  assert.strictEqual(env.STARTUP_STATUS_FILE, channel.file);
  assert.strictEqual(env.STARTUP_CORRELATION_ID, channel.correlationId);
  const none = mainExports.buildBackendChildEnv({ host: '127.0.0.1', port: 8123 }, null);
  assert.strictEqual(none.STARTUP_STATUS_FILE, '');
  assert.strictEqual(none.STARTUP_CORRELATION_ID, '');
  const before = process.env.STARTUP_STATUS_FILE;
  process.env.startup_status_file = 'geerbt';
  try {
    assert.ok(!('startup_status_file' in mainExports.buildBackendChildEnv({ host: '127.0.0.1', port: 8123 }, null)));
  } finally {
    delete process.env.startup_status_file;
    if (before !== undefined) process.env.STARTUP_STATUS_FILE = before;
  }
});
