'use strict';
/**
 * S4b (H-208 / C-H207-06): private, pro Backend-Start korrelierte Statusdatei.
 *
 * Die Shell legt vor jedem Start einen zufaelligen Dateinamen im privaten
 * Runtime-Ordner und eine nicht erratbare Korrelations-ID fest und gibt dem
 * Backend nur diese beiden Werte (STARTUP_STATUS_FILE / STARTUP_CORRELATION_ID).
 * Bricht das Backend vor der Betriebsbereitschaft ab, schreibt es atomar ein
 * begrenztes JSON (ares-backend/core/startup_status.py). Gelesen wird die
 * Datei genau einmal und danach geloescht; jeder Zweifel (Symlink, falscher
 * Ort, fremder Eigentuemer, zu gross, zu alt, anderes Schema, falsche
 * Korrelation, unbekannter Grund) heisst: kein gueltiger Status. Es wird nie
 * aus stderr geparst und nie ein Pfad oder Dateiinhalt geloggt.
 */
const crypto = require('crypto');
const fs = require('fs');
const path = require('path');

const STARTUP_STATUS_SCHEMA = 'ares-startup-status/1';
const STARTUP_STATUS_KEYS = ['correlation_id', 'message_key', 'reason_code', 'retryable', 'schema'];
const MAX_STARTUP_STATUS_BYTES = 1024;
const STATUS_FILE_PATTERN = /^startup-[0-9a-f]{32}\.json$/;
const TEMP_FILE_PATTERN = /^\.ares-startup-.*\.tmp$/;
const CLOCK_TOLERANCE_MS = 5000;
// reason_code -> [message_key, retryable]; gleich wie core/startup_status.py (Test).
const STARTUP_REASONS = Object.freeze({
  PACKAGED_DB_KEY_STORE_MISSING_FOR_EXISTING_DB: ['db_key_store_missing_existing_db', false],
  PACKAGED_DB_KEY_STORE_UNREADABLE: ['db_key_store_unreadable', false],
  PACKAGED_DB_KEY_CONFLICT: ['db_key_conflict', false],
  PACKAGED_DB_ENCRYPTION_UNAVAILABLE: ['db_encryption_unavailable', false],
  PACKAGED_DB_KEY_LOCATION_MISSING: ['db_key_location_missing', false],
  PACKAGED_DB_KEY_INVALID: ['db_key_invalid', false],
  PACKAGED_DB_KEY_STORE_CREATE_FAILED: ['db_key_store_create_failed', true],
  PACKAGED_DB_UNENCRYPTED_REFUSED: ['db_unencrypted_refused', false],
  PACKAGED_SECRET_KEY_UNAVAILABLE: ['secret_key_unavailable', false],
  PACKAGED_SECRET_KEY_STORE_CREATE_FAILED: ['secret_key_store_create_failed', true],
  TENANT_KEK_UNAVAILABLE: ['tenant_kek_unavailable', false],
  DEPLOYMENT_MODE_INVALID: ['deployment_mode_invalid', false],
  AUTHENTICATION_GUARD_UNAVAILABLE: ['auth_guard_unavailable', true],
  PRE_MIGRATION_BACKUP_FAILED: ['pre_migration_backup_failed', true],
  BACKEND_STARTUP_FAILED: ['backend_startup_failed', true],
});

/**
 * Entfernt genau den Eintrag selbst, nie ein Ziel: Datei oder Symlink per
 * unlink; eine Windows-Junction (Reparse-Point auf einen Ordner) laesst sich
 * nicht per unlink loeschen -- dann rmdir auf den Link (nicht rekursiv, das
 * Ziel und sein Inhalt bleiben unberuehrt).
 */
function removeEntry(target, fsImpl) {
  try {
    fsImpl.unlinkSync(target);
    return;
  } catch (_error) {
    // weiter unten: Junction/Ordner-Link
  }
  try {
    if (fsImpl.lstatSync(target).isSymbolicLink()) fsImpl.rmdirSync(target);
  } catch (_error) {
    // nicht vorhanden oder nicht entfernbar; der naechste Kanal nutzt einen neuen Namen
  }
}

function removeLeftovers(runtimeDir, fsImpl) {
  let names = [];
  try {
    names = fsImpl.readdirSync(runtimeDir);
  } catch (_error) {
    return;
  }
  for (const name of names) {
    if (!STATUS_FILE_PATTERN.test(name) && !TEMP_FILE_PATTERN.test(name)) continue;
    // entfernt bei einem Symlink/einer Junction nur den Link, nie das Ziel.
    removeEntry(path.join(runtimeDir, name), fsImpl);
  }
}

function createStartupStatusChannel(runtimeDir, { fsImpl = fs, randomBytes = crypto.randomBytes, now = Date.now } = {}) {
  fsImpl.mkdirSync(runtimeDir, { recursive: true, mode: 0o700 });
  const dirStat = fsImpl.lstatSync(runtimeDir);
  if (!dirStat.isDirectory() || dirStat.isSymbolicLink()) {
    throw new Error('Runtime-Ordner ist kein gewoehnlicher Ordner');
  }
  const realDir = fsImpl.realpathSync(runtimeDir);
  removeLeftovers(realDir, fsImpl);
  return Object.freeze({
    file: path.join(realDir, `startup-${randomBytes(16).toString('hex')}.json`),
    correlationId: randomBytes(16).toString('hex'),
    runtimeDir: realDir,
    createdAt: now(),
  });
}

function sameId(a, b) {
  if (typeof a !== 'string' || typeof b !== 'string' || a.length !== b.length) return false;
  return crypto.timingSafeEqual(Buffer.from(a, 'utf8'), Buffer.from(b, 'utf8'));
}

function canonicalStatusText(status) {
  const ordered = {};
  for (const key of STARTUP_STATUS_KEYS) ordered[key] = status[key];
  return JSON.stringify(ordered);
}

function validateStatusBytes(raw, channel) {
  let text;
  let parsed;
  try {
    text = raw.toString('utf8');
    if (!/^[\x20-\x7e]+$/.test(text)) return { status: null, problem: 'malformed' };
    parsed = JSON.parse(text);
  } catch (_error) {
    return { status: null, problem: 'malformed' };
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return { status: null, problem: 'malformed' };
  const keys = Object.keys(parsed).sort();
  if (keys.length !== STARTUP_STATUS_KEYS.length || keys.some((key, i) => key !== STARTUP_STATUS_KEYS[i])) {
    return { status: null, problem: 'schema' };
  }
  // Geschlossene, kanonische Form (wie das Backend schreibt): keine doppelten
  // Schluessel, kein Zusatz, keine andere Schreibweise.
  if (canonicalStatusText(parsed) !== text) return { status: null, problem: 'schema' };
  if (parsed.schema !== STARTUP_STATUS_SCHEMA) return { status: null, problem: 'schema' };
  if (typeof parsed.correlation_id !== 'string' || !/^[0-9a-f]{32}$/.test(parsed.correlation_id)
      || !sameId(parsed.correlation_id, channel.correlationId)) {
    return { status: null, problem: 'correlation' };
  }
  const expected = Object.prototype.hasOwnProperty.call(STARTUP_REASONS, parsed.reason_code)
    ? STARTUP_REASONS[parsed.reason_code] : null;
  if (!expected) return { status: null, problem: 'reason' };
  if (parsed.message_key !== expected[0] || parsed.retryable !== expected[1]) {
    return { status: null, problem: 'reason' };
  }
  return {
    status: Object.freeze({
      reason_code: parsed.reason_code,
      message_key: parsed.message_key,
      retryable: parsed.retryable,
    }),
    problem: null,
  };
}

/**
 * Liest die Statusdatei genau einmal und loescht sie danach immer.
 * Ergebnis: { status: {reason_code, message_key, retryable} | null, problem: string | null }.
 */
function readStartupStatus(channel, { fsImpl = fs, now = Date.now, getuid = process.getuid } = {}) {
  if (!channel || typeof channel.file !== 'string') return { status: null, problem: 'no-channel' };
  const file = channel.file;
  let fd = null;
  try {
    let st;
    try {
      st = fsImpl.lstatSync(file);
    } catch (_error) {
      return { status: null, problem: 'missing' };
    }
    if (st.isSymbolicLink()) return { status: null, problem: 'symlink' };
    if (!st.isFile()) return { status: null, problem: 'not-file' };
    if (st.size <= 0) return { status: null, problem: 'malformed' };
    if (st.size > MAX_STARTUP_STATUS_BYTES) return { status: null, problem: 'too-large' };
    if (path.dirname(file) !== channel.runtimeDir || fsImpl.realpathSync(path.dirname(file)) !== channel.runtimeDir) {
      return { status: null, problem: 'location' };
    }
    if (typeof getuid === 'function' && st.uid !== getuid()) return { status: null, problem: 'owner' };
    const mtime = Number(st.mtimeMs);
    if (!(mtime >= channel.createdAt - CLOCK_TOLERANCE_MS && mtime <= now() + CLOCK_TOLERANCE_MS)) {
      return { status: null, problem: 'stale' };
    }
    const noFollow = fsImpl.constants && fsImpl.constants.O_NOFOLLOW ? fsImpl.constants.O_NOFOLLOW : 0;
    fd = fsImpl.openSync(file, fsImpl.constants.O_RDONLY | noFollow);
    const opened = fsImpl.fstatSync(fd);
    if (!opened.isFile() || opened.size !== st.size || opened.ino !== st.ino || opened.dev !== st.dev) {
      return { status: null, problem: 'changed' };
    }
    const buffer = Buffer.alloc(MAX_STARTUP_STATUS_BYTES + 1);
    const length = fsImpl.readSync(fd, buffer, 0, buffer.length, 0);
    if (length !== st.size) return { status: null, problem: 'changed' };
    return validateStatusBytes(buffer.subarray(0, length), channel);
  } catch (_error) {
    return { status: null, problem: 'unreadable' };
  } finally {
    if (fd !== null) {
      try { fsImpl.closeSync(fd); } catch (_error) { /* bereits zu */ }
    }
    removeEntry(file, fsImpl);
  }
}

/** Raeumt die Statusdatei weg, falls das Backend normal laeuft oder endet. */
function discardStartupStatus(channel, { fsImpl = fs } = {}) {
  if (!channel || typeof channel.file !== 'string') return;
  removeEntry(channel.file, fsImpl);
}

module.exports = {
  MAX_STARTUP_STATUS_BYTES,
  STARTUP_REASONS,
  STARTUP_STATUS_KEYS,
  STARTUP_STATUS_SCHEMA,
  createStartupStatusChannel,
  discardStartupStatus,
  readStartupStatus,
};
