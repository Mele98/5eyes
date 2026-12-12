const { app, BrowserWindow, clipboard, dialog, ipcMain, safeStorage, shell } = require('electron');
// UPDATE-001: electron-updater wird erst geladen, wenn das Build-Gate in der
// gepackten package.json offen ist (siehe update-gate.js); sonst nie.
const { evaluateEgressApproval, evaluateRuntimeUpdateGate } = require('./update-gate');
let autoUpdater = null;
const { spawn, spawnSync } = require('child_process');
const crypto = require('crypto');
const fs = require('fs');
const http = require('http');
const net = require('net');
const path = require('path');
const { checkTrustedIpcSender, checkTrustedRendererUrl, describeSenderForLog } = require('./ipc-sender-guard');
const { isReportingUrl, proxyReportingRequest, urlCarriesSession } = require('./reporting-bridge');
const { createStartupStatusChannel, discardStartupStatus, readStartupStatus } = require('./startup-status');

// N-935-01 (H-187 Fixrunde 1, CTO-Entscheid): die installierte App liest keine
// .env-Datei (weder neben der App noch unter resources/backend noch im
// Arbeitsverzeichnis) -- sonst kaeme eine abgelegte Datei ueber die Shell doch
// beim Backend an. Nur der Entwicklungsstart liest sie wie bisher.
function envFileCandidates(isPackaged = app.isPackaged) {
  if (isPackaged) return [];
  return [path.join(process.cwd(), '.env'), path.join(__dirname, '.env')];
}

function loadEnvIntoProcess() {
  for (const envPath of envFileCandidates()) {
    if (!fs.existsSync(envPath)) continue;
    try {
      const content = fs.readFileSync(envPath, 'utf8');
      for (const rawLine of content.split(/\r?\n/)) {
        const line = rawLine.trim();
        if (!line || line.startsWith('#')) continue;
        const idx = line.indexOf('=');
        if (idx <= 0) continue;
        const key = line.slice(0, idx).trim();
        let value = line.slice(idx + 1).trim();
        if ((value.startsWith('"') && value.endsWith('"')) || (value.startsWith("'") && value.endsWith("'"))) {
          value = value.slice(1, -1);
        }
        if (!(key in process.env)) {
          process.env[key] = value;
        }
      }
    } catch (error) {
      console.error(`Failed to load env file ${envPath}:`, error);
    }
  }
}

loadEnvIntoProcess();

const DEFAULT_BACKEND_HOST = process.env.APP_HOST || '127.0.0.1';
const DEFAULT_BACKEND_PORT = Number.parseInt(process.env.APP_PORT || '8000', 10);
// Kennung im `app`-Feld von /health/ready (Backend `settings.app_name`).
// Fester Wert ohne Umgebungs-Override; eine ausgerollte .env mit
// abweichendem APP_NAME wird bei der Uebernahme bereinigt.
const EXPECTED_BACKEND_APP = 'Ares API';
const BACKEND_READY_TIMEOUT_MS = 60_000;
const BACKEND_POLL_INTERVAL_MS = 500;

// H-218 C-G1-15: externe Ziele nur als HTTPS-Hostname -- kein http:, keine
// Zugangsdaten in der URL, kein localhost/IP-Literal, kein einteiliger oder
// typisch interner Hostname (intranet, *.local, *.internal, *.lan, *.home.arpa),
// keine Sitzungsdaten. Geoeffnet wird erst nach Bestaetigung
// (confirmAndOpenExternal). Frueher: jede HTTPS-Domain und http://localhost:*
// ohne Rueckfrage.
// H-219 / C-H220-02 (ehrliche Grenze): DNS wird hier bewusst NICHT aufgeloest --
// der Systembrowser loest den Namen beim Oeffnen selbst erneut auf, eine
// Vorab-Pruefung waere gegen DNS-Rebinding wirkungslos. Ein oeffentlich
// aussehender Name kann also auf ein internes Ziel zeigen; die Kontrolle dafuer
// ist der Bestaetigungsdialog mit sichtbarem Hostnamen, nicht diese Funktion.
function isSafeExternalUrl(url) {
  try {
    const parsed = new URL(url);
    if (parsed.protocol !== 'https:' || parsed.username || parsed.password) return false;
    // H-219 (Ersatzpruefung R2-2): abschliessender Punkt (FQDN-Schreibweise,
    // "localhost.") darf keine der Sperren unten umgehen.
    const host = parsed.hostname.toLowerCase().replace(/\.+$/, '');
    if (!host || host === 'localhost' || host.endsWith('.localhost') || host.endsWith('.local')) return false;
    if (!host.includes('.') || /\.(?:internal|intranet|lan|home\.arpa|corp|localdomain)$/.test(host)) return false;
    if (/^[0-9.]+$/.test(host) || host.includes(':') || host.startsWith('[')) return false; // IPv4/IPv6-Literal
    return !urlCarriesSession(url);
  } catch {
    return false;
  }
}

async function confirmAndOpenExternal(url) {
  if (!isSafeExternalUrl(url)) {
    logLine('Externer Link verweigert (nicht erlaubt)');
    return false;
  }
  const host = new URL(url).hostname;
  const choice = await dialog.showMessageBox(mainWindow || undefined, {
    type: 'question',
    buttons: ['Abbrechen', 'Im Browser öffnen'],
    defaultId: 0,
    cancelId: 0,
    noLink: true,
    title: 'Externe Seite öffnen?',
    message: `Ares öffnet eine externe Seite im Browser: ${host}`,
    detail: url.length > 300 ? url.slice(0, 300) + '…' : url,
  });
  if (choice.response !== 1) return false;
  await shell.openExternal(url);
  return true;
}

let mainWindow = null;
let backendProcess = null;
let backendManagedByApp = false;
let isQuitting = false;
let backendRuntime = buildBackendRuntime(DEFAULT_BACKEND_HOST, Number.isFinite(DEFAULT_BACKEND_PORT) ? DEFAULT_BACKEND_PORT : 8000);
let updateState = {
  enabled: false,
  checking: false,
  available: false,
  downloaded: false,
  error: null,
  currentVersion: app.getVersion(),
  latestVersion: null,
  lastCheckedAt: null,
};

// H-224 (Sicherheits-Vollaudit): Startgeheimnis. Die Oberflaeche laeuft aus
// file:// (Ursprung "null"); denselben Ursprung hat jedes sandboxed iframe einer
// fremden Webseite. Die gepackte App gibt dem Backend je Start ein Zufalls-
// geheimnis mit und setzt es in JEDE eigene Anfrage (Renderer per webRequest,
// Hauptprozess per backendHeaders). Fremde Seiten kennen es nicht.
const DESKTOP_LAUNCH_HEADER = 'X-Ares-Launch';
const DESKTOP_LAUNCH_TOKEN = crypto.randomBytes(32).toString('hex');

function backendHeaders(headers = {}) {
  return { ...headers, [DESKTOP_LAUNCH_HEADER]: DESKTOP_LAUNCH_TOKEN };
}

function backendFetch(url, options = {}) {
  return fetch(url, { ...options, headers: backendHeaders(options.headers || {}) });
}

function isBackendRequestUrl(url) {
  return !!(backendRuntime && typeof url === 'string' && url.startsWith(`${backendRuntime.baseUrl}/`));
}

const launchHeaderSessions = new WeakSet();
function attachLaunchHeader(targetSession) {
  if (!targetSession || launchHeaderSessions.has(targetSession)) return;
  launchHeaderSessions.add(targetSession);
  targetSession.webRequest.onBeforeSendHeaders((details, callback) => {
    if (!isBackendRequestUrl(details.url)) {
      callback({ requestHeaders: details.requestHeaders });
      return;
    }
    callback({ requestHeaders: backendHeaders(details.requestHeaders) });
  });
}

function buildBackendRuntime(host, port) {
  const safePort = Number.isFinite(port) ? port : 8000;
  const baseUrl = `http://${host}:${safePort}`;
  return {
    host,
    port: safePort,
    baseUrl,
    healthUrl: `${baseUrl}/health/ready`,
  };
}

function setBackendRuntime(host, port) {
  backendRuntime = buildBackendRuntime(host, port);
  logLine(`Backend runtime configured | base_url=${backendRuntime.baseUrl}`);
  return backendRuntime;
}

function resolveUserLogDir() {
  const logDir = path.join(app.getPath('userData'), 'logs');
  fs.mkdirSync(logDir, { recursive: true });
  return logDir;
}

function resolveElectronLogFile() {
  return path.join(resolveUserLogDir(), 'electron.log');
}

function logLine(message) {
  const line = `${new Date().toISOString()} | ${message}\n`;
  try {
    fs.appendFileSync(resolveElectronLogFile(), line, 'utf8');
  } catch (error) {
    console.error('Failed to write Electron log:', error);
  }
}

function isAutoUpdateEnabled() {
  return app.isPackaged && process.env.ENABLE_AUTO_UPDATE === '1';
}

function notifyRendererUpdateState() {
  if (!mainWindow || mainWindow.isDestroyed()) return;
  // A3 P2-5: Push nur an ein Fenster, das die lokale Entry zeigt.
  const verdict = checkTrustedRendererUrl(mainWindow.webContents.getURL(), resolveFrontendPath());
  if (!verdict.ok) {
    logLine(`IPC push suppressed | channel=updates:state-changed reason=${verdict.reason}`);
    return;
  }
  mainWindow.webContents.send('updates:state-changed', { ...updateState });
}

function configureAutoUpdates() {
  const gate = evaluateRuntimeUpdateGate({ packageJson: require('./package.json'), isPackaged: app.isPackaged });
  updateState.enabled = gate.enabled && isAutoUpdateEnabled();
  if (!updateState.enabled) {
    logLine(`Auto-update disabled (UPDATE-001 gate: ${gate.enabled ? 'ENABLE_AUTO_UPDATE not set' : gate.reason}).`);
    return;
  }

  ({ autoUpdater } = require('electron-updater'));
  autoUpdater.autoDownload = true;
  autoUpdater.autoInstallOnAppQuit = true;

  autoUpdater.on('checking-for-update', () => {
    updateState = { ...updateState, checking: true, error: null, lastCheckedAt: new Date().toISOString() };
    logLine('Checking for updates');
    notifyRendererUpdateState();
  });

  autoUpdater.on('update-available', (info) => {
    updateState = { ...updateState, checking: false, available: true, downloaded: false, latestVersion: info?.version || null, error: null };
    logLine(`Update available: ${info?.version || 'unknown version'}`);
    notifyRendererUpdateState();
  });

  autoUpdater.on('update-not-available', (info) => {
    updateState = { ...updateState, checking: false, available: false, downloaded: false, latestVersion: info?.version || null, error: null };
    logLine('No update available');
    notifyRendererUpdateState();
  });

  autoUpdater.on('error', (error) => {
    updateState = { ...updateState, checking: false, error: error?.message || String(error) };
    logLine(`Auto-update error: ${error?.message || error}`);
    notifyRendererUpdateState();
  });

  autoUpdater.on('update-downloaded', (info) => {
    updateState = { ...updateState, checking: false, available: true, downloaded: true, latestVersion: info?.version || null, error: null };
    logLine(`Update downloaded: ${info?.version || 'unknown version'}`);
    notifyRendererUpdateState();
  });
}

// N-899-09 (H10): Freigabestatus des Egress-Manifests beim lokalen Backend
// abfragen. Ohne Token, ohne Backend oder bei Fehler -> null (gesperrt).
async function fetchEgressStatus() {
  try {
    const token = readStoredToken();
    if (!token) return null;
    const response = await backendFetch(`${backendRuntime.baseUrl}/privacy/egress-status`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    if (!response.ok) return null;
    return await response.json();
  } catch (_error) {
    return null;
  }
}

let egressStatusFetcher = fetchEgressStatus;

async function checkForUpdates() {
  if (!updateState.enabled || !autoUpdater) {
    return { ...updateState, message: 'Auto-update disabled' };
  }
  const egress = evaluateEgressApproval(await egressStatusFetcher());
  if (!egress.allowed) {
    updateState = { ...updateState, checking: false, blockedReason: egress.reason };
    logLine(`Update check blocked by egress manifest | reason=${egress.reason}`);
    notifyRendererUpdateState();
    return { ...updateState, message: `Update-Pruefung gesperrt (${egress.reason})` };
  }
  updateState = { ...updateState, blockedReason: null };
  try {
    const result = await autoUpdater.checkForUpdates();
    return { ...updateState, checkResult: result?.updateInfo || null };
  } catch (error) {
    updateState = { ...updateState, checking: false, error: error?.message || String(error) };
    notifyRendererUpdateState();
    return { ...updateState };
  }
}

const AUTH_TOKEN_STORE_FILE = path.join(app.getPath('userData'), 'auth-token.bin');
// Roadmap #28 (2026-08-08 Backend, 2026-08-09 Frontend): Refresh-Token
// bekommt eine EIGENE, vom Access-Token getrennte Datei -- beide sind
// unterschiedlich langlebige Secrets (Access-Token Minuten/Stunden,
// Refresh-Token Tage) und werden unabhaengig voneinander rotiert/geleert
// (z.B. Logout loescht beide, aber ein abgelaufener Access-Token allein
// loescht den Refresh-Token NICHT -- der wird ja gerade benutzt, um einen
// neuen Access-Token zu holen).
const REFRESH_TOKEN_STORE_FILE = path.join(app.getPath('userData'), 'refresh-token.bin');

// DESK-003 (Codex-Audit 2026-08-26): safeStorage.isEncryptionAvailable() liefert
// unter Linux bereits `true`, wenn Electron mangels GNOME-Keyring/KWallet auf das
// `basic_text`-Backend zurueckfaellt -- das ist KEINE echte Verschluesselung,
// sondern Klartext-Speicherung, die nur so aussieht. getSelectedStorageBackend()
// (Electron >= 32, hier ^33.2.1 vorhanden) verraet das tatsaechlich gewaehlte
// Backend und erlaubt es, `basic_text`/`unknown` als "nicht verfuegbar" zu werten.
// Unter Windows (dpapi) und macOS (keychain_access) aendert sich dadurch nichts.
function _isStrongEncryptionAvailable() {
  if (!safeStorage.isEncryptionAvailable()) return false;
  if (typeof safeStorage.getSelectedStorageBackend !== 'function') return true;
  const backend = safeStorage.getSelectedStorageBackend();
  return backend !== 'basic_text' && backend !== 'unknown';
}

// Generische, dateibasierte Secret-Ablage (OS-Keychain/DPAPI via safeStorage)
// -- extrahiert aus der urspruenglichen Access-Token-Implementierung, damit
// der Refresh-Token denselben, bereits gehaerteten Mechanismus 1:1 wiederverwenden
// kann statt ihn zu duplizieren (EM-5-Fix unten gilt dann fuer beide Secrets).
function readStoredSecret(storeFile, label) {
  try {
    if (!fs.existsSync(storeFile)) return null;
    const raw = fs.readFileSync(storeFile);
    if (!raw || raw.length === 0) return null;
    if (_isStrongEncryptionAvailable()) {
      return safeStorage.decryptString(raw);
    }
    // EM-5: Encryption nur *vorübergehend* nicht verfügbar (z.B. Keychain/DPAPI noch
    // nicht bereit). writeStoredSecret persistiert NIE Klartext, die Datei ist also
    // immer ein gültiges Ciphertext. Datei daher NICHT löschen — nur ignorieren und
    // re-login erzwingen; sobald safeStorage wieder verfügbar ist, lässt sie sich
    // erneut entschlüsseln. (Vorher: clearStoredSecret() verwarf das Secret unnötig.)
    logLine(`WARNING: safeStorage encryption not available — stored ${label} will not be used this session. User must log in again.`);
    return null;
  } catch (error) {
    // Echte Entschlüsselungs-/Lesefehler eines vorhandenen Ciphertext: Datei ist
    // korrupt/fremd -> bereinigen, damit sie nicht bei jedem Start erneut scheitert.
    logLine(`Failed to read stored ${label} (clearing corrupt file): ${error.message || error}`);
    clearStoredSecret(storeFile, label);
    return null;
  }
}

function writeStoredSecret(storeFile, value, label) {
  try {
    if (!_isStrongEncryptionAvailable()) {
      // Refuse to persist secret as plaintext — user will need to log in each session.
      logLine(`WARNING: safeStorage encryption not available — ${label} will not be persisted to disk.`);
      return false;
    }
    fs.mkdirSync(path.dirname(storeFile), { recursive: true });
    const payload = safeStorage.encryptString(String(value || ''));
    fs.writeFileSync(storeFile, payload);
    return true;
  } catch (error) {
    logLine(`Failed to store ${label}: ${error.message || error}`);
    return false;
  }
}

function clearStoredSecret(storeFile, label) {
  try {
    if (fs.existsSync(storeFile)) fs.unlinkSync(storeFile);
    return true;
  } catch (error) {
    logLine(`Failed to clear stored ${label}: ${error.message || error}`);
    return false;
  }
}

function readStoredToken() { return readStoredSecret(AUTH_TOKEN_STORE_FILE, 'token'); }
function writeStoredToken(token) { return writeStoredSecret(AUTH_TOKEN_STORE_FILE, token, 'token'); }
function clearStoredToken() { return clearStoredSecret(AUTH_TOKEN_STORE_FILE, 'token'); }
function readStoredRefreshToken() { return readStoredSecret(REFRESH_TOKEN_STORE_FILE, 'refresh token'); }
function writeStoredRefreshToken(token) { return writeStoredSecret(REFRESH_TOKEN_STORE_FILE, token, 'refresh token'); }
function clearStoredRefreshToken() { return clearStoredSecret(REFRESH_TOKEN_STORE_FILE, 'refresh token'); }

// H-180 (EXE-02): vorlaeufige App-ID ohne Altnamen -- identisch mit
// package.json build.appId (tests/user-data-identity.test.js). Finale App-ID
// ist Owner-Entscheid OWN-BRAND-03 und muss vor dem ersten verteilten
// Installer feststehen (danach unveraenderlich: Upgrade-Pfad/Deinstallation).
app.setAppUserModelId('ch.ares.desktop');

// EM-4: Single-Instance-Lock-Ergebnis festhalten. app.quit() ist asynchron, daher
// darf der whenReady-Bootstrap (Backend-Spawn + Fenster) bei fehlendem Lock NICHT
// laufen — sonst startet eine zweite Instanz kurzzeitig ein zweites Backend/Fenster,
// bevor quit greift.
const hasSingleInstanceLock = app.requestSingleInstanceLock();
if (!hasSingleInstanceLock) {
  app.quit();
}

function resolveFrontendPath() {
  return path.join(__dirname, 'frontend', 'ares.html');
}

// W2-804-03: Ares wird nur fuer Windows ausgeliefert; das gepackte Backend ist
// ausschliesslich `ares-api.exe`. Auf jeder anderen Plattform sofort mit klarer
// Meldung abbrechen (landet im Dialog "App-Start fehlgeschlagen"), statt still
// eine Windows-Datei zu erwarten und erst am fehlenden Pfad zu scheitern.
function resolvePackagedBackendExe() {
  if (process.platform !== 'win32') {
    throw new Error(
      `Ares wird nur fuer Windows ausgeliefert; die gepackte App kann auf Plattform '${process.platform}' kein Backend starten.`
    );
  }
  return path.join(process.resourcesPath, 'backend', 'ares-api.exe');
}

function attachBackendProcessLogging(proc) {
  if (!proc) return;
  const forward = (stream, label) => {
    if (!stream) return;
    stream.on('data', (chunk) => {
      const text = Buffer.isBuffer(chunk) ? chunk.toString('utf8') : String(chunk);
      for (const line of text.split(/\r?\n/)) {
        if (line.trim()) {
          logLine(`[backend:${label}] ${line}`);
        }
      }
    });
  };
  forward(proc.stdout, 'stdout');
  forward(proc.stderr, 'stderr');
  // EM-1: 'error' MUSS behandelt werden — sonst wird ein Spawn-Fehler (dev: python
  // nicht auf PATH -> ENOENT; packaged: exe von AV/EACCES blockiert) als uncaught
  // Exception geworfen und crasht den Electron-Main-Prozess, bevor irgendein Dialog
  // erscheint. Mit Listener läuft waitForBackendReady stattdessen sauber in den Timeout.
  proc.on('error', (err) => {
    logLine(`Backend-Prozess konnte nicht gestartet werden: ${err && err.message ? err.message : err}`);
  });
}

async function resolveFreePort(host) {
  return new Promise((resolve, reject) => {
    const server = net.createServer();
    server.unref();
    server.on('error', reject);
    server.listen({ host, port: 0 }, () => {
      const address = server.address();
      const port = typeof address === 'object' && address ? address.port : null;
      server.close(() => {
        if (!port) reject(new Error('No free port could be determined.'));
        else resolve(port);
      });
    });
  });
}

async function isTcpPortInUse(host, port) {
  return new Promise((resolve) => {
    const server = net.createServer();
    server.unref();
    server.once('error', (error) => {
      // EM-6: jeder Bind-Fehler bedeutet "Port nicht sicher nutzbar" -> als belegt
      // melden, damit pickBackendRuntime auf einen freien Ephemeral-Port ausweicht.
      // Vorher rejectete ein Nicht-EADDRINUSE-Fehler die Promise und riss den
      // gesamten Bootstrap (-> App-Quit) mit, statt nur den Port-Fallback zu nehmen.
      if (error && error.code !== 'EADDRINUSE') {
        logLine(`Port-Probe ${host}:${port} fehlgeschlagen (${error.code || error.message || error}) — behandle Port als belegt.`);
      }
      resolve(true);
    });
    server.listen({ host, port }, () => {
      server.close(() => resolve(false));
    });
  });
}

function httpGetJson(url) {
  return new Promise((resolve) => {
    const req = http.get(url, { headers: backendHeaders() }, (res) => {
      let body = '';
      res.setEncoding('utf8');
      res.on('data', (chunk) => { body += chunk; });
      res.on('end', () => {
        let json = null;
        try {
          json = body ? JSON.parse(body) : null;
        } catch (_error) {
          json = null;
        }
        resolve({
          ok: !!(res.statusCode && res.statusCode >= 200 && res.statusCode < 300),
          statusCode: res.statusCode || 0,
          json,
          body,
        });
      });
    });

    req.on('error', (error) => resolve({ ok: false, statusCode: 0, error }));
    req.setTimeout(1500, () => {
      req.destroy();
      resolve({ ok: false, statusCode: 0, timeout: true });
    });
  });
}

async function probeBackend(host, port) {
  const runtime = buildBackendRuntime(host, port);
  const result = await httpGetJson(runtime.healthUrl);
  const appName = result.json && typeof result.json === 'object' ? result.json.app : null;
  const matchesApp = appName === EXPECTED_BACKEND_APP;
  return {
    ...runtime,
    reachable: result.statusCode > 0,
    matchesApp,
    payload: result.json,
    statusCode: result.statusCode,
    error: result.error ? String(result.error.message || result.error) : null,
    ready: result.ok && matchesApp,
  };
}

async function pickBackendRuntime() {
  // DESK-001 (Codex-Audit 2026-08-26): in einer gepackten (installierten)
  // App gibt es dank app.requestSingleInstanceLock() (siehe oben) nie einen
  // legitimen Grund, einen bereits laufenden Fremdprozess als "unseren"
  // Backend zu uebernehmen -- /health/ready ist unauthentisiert und der
  // dort gemeldete app-String ist kein Secret (er steht im Backend-Quellcode).
  // Ein beliebiger lokaler Prozess, der diesen String zurueckgibt, wurde
  // bisher klaglos uebernommen und bekam anschliessend gespeicherte Access-/
  // Refresh-Tokens per IPC zugespielt. Die gepackte App spawnt deshalb IMMER
  // ihren eigenen Kindprozess -- nie eine bereits laufende Fremdinstanz.
  // Der Dev-Modus (app.isPackaged=false) behaelt den Reuse-Komfort (z.B.
  // Backend separat per `python main.py` fuer schnellere Iteration
  // gestartet); ein vollstaendiger, TOCTOU-freier Nonce-/Socket-Handshake
  // fuer BEIDE Modi bleibt ein separates, groesseres Folge-Vorhaben.
  if (!app.isPackaged) {
    const defaultProbe = await probeBackend(DEFAULT_BACKEND_HOST, DEFAULT_BACKEND_PORT);
    if (defaultProbe.ready) {
      logLine(`Reusing compatible backend already running at ${defaultProbe.baseUrl}`);
      return defaultProbe;
    }
  }

  const portInUse = await isTcpPortInUse(DEFAULT_BACKEND_HOST, DEFAULT_BACKEND_PORT);
  if (!portInUse) {
    return buildBackendRuntime(DEFAULT_BACKEND_HOST, DEFAULT_BACKEND_PORT);
  }

  logLine(`Default backend port ${DEFAULT_BACKEND_PORT} is occupied by another service; selecting a free local port.`);
  const fallbackPort = await resolveFreePort(DEFAULT_BACKEND_HOST);
  return buildBackendRuntime(DEFAULT_BACKEND_HOST, fallbackPort);
}

// RB-1: Ablageort der DPAPI-geschuetzten Master-KEK (Benutzer-Scope) im
// userData-Ordner. Das Backend erzeugt die KEK beim Erststart (noch keine
// Datenbank), legt sie dort ab und laedt sie bei jedem weiteren Start; eine
// vorhandene Ablage wird nie ueberschrieben (config.ensure_tenant_master_kek).
// Der Pfad wird immer hier gesetzt -- eine .env kann ihn nicht umlenken. Die
// KEK selbst kennt Electron nicht und loggt sie folglich nie.
const TENANT_MASTER_KEK_STORE_FILE = path.join(app.getPath('userData'), 'tenant-master-kek.dpapi');
// EXE-P (H-187): Ablageort des SQLCipher-Datenbankschluessels (DPAPI, Benutzer-
// Scope) im userData-Ordner. Die gepackte Backend-EXE startet nur mit
// verschluesselter Datenbank (config.ensure_packaged_db_key); den Schluessel
// selbst kennt Electron nicht.
const DB_KEY_STORE_FILE = path.join(app.getPath('userData'), 'db-key.dpapi');
// H-217 C-G1-02: DPAPI-Ablage des installationsspezifischen Anmeldeschluessels.
const SECRET_KEY_STORE_FILE = path.join(app.getPath('userData'), 'jwt-key.dpapi');
// S4b (H-208 / C-H207-06): privater Runtime-Ordner fuer die pro Start
// korrelierte Statusdatei des Backends (startup-status.js).
const STARTUP_RUNTIME_DIR = path.join(app.getPath('userData'), 'runtime');
let startupStatusChannel = null;
let backendReady = false;
// N-935-01: Variablen, die das Backend nie aus der geerbten Umgebung bekommt --
// unabhaengig von der Schreibweise (Windows und pydantic unterscheiden sie nicht).
// Das Backend kennt seit Fixrunde 1 gar kein Testpaket mehr; die Sperre bleibt
// als zweite Linie.
const BACKEND_ENV_NEVER_INHERITED = ['TEST_REFERENCE_PACKAGE_FILE'];
// Von der Shell selbst gesetzte Werte: eine geerbte Variante in anderer
// Schreibweise wird vorher entfernt, damit nur der Wert der Shell ankommt.
const BACKEND_ENV_SET_BY_SHELL = ['PYTHONUNBUFFERED', 'APP_HOST', 'APP_PORT', 'TENANT_MASTER_KEK_FILE',
  'DB_KEY_FILE', 'SECRET_KEY_FILE', 'DESKTOP_UPDATE_FEED_URL', 'STARTUP_STATUS_FILE', 'STARTUP_CORRELATION_ID',
  'APP_ENV', 'CORS_ORIGINS'];
// H-217 C-G1-03: die installierte Version erbt KEINE Benutzerumgebung ausser
// diesen Betriebssystemvariablen (Prozessstart, Profil- und Temp-Pfade). Jede
// Ares-Einstellung (Modus, Datenbank, Schluessel, CORS, 2FA, Provider, Egress)
// kommt ausschliesslich von der Shell selbst. Proxy-Variablen werden bewusst
// nicht durchgereicht (offener P2-Entscheid fuer Firmennetze).
const BACKEND_ENV_INHERITED_ALLOWLIST = Object.freeze([
  'SYSTEMROOT', 'SYSTEMDRIVE', 'WINDIR', 'COMSPEC', 'PATHEXT', 'PATH', 'OS',
  'NUMBER_OF_PROCESSORS', 'PROCESSOR_ARCHITECTURE', 'PROCESSOR_IDENTIFIER',
  'TEMP', 'TMP', 'USERPROFILE', 'HOMEDRIVE', 'HOMEPATH', 'APPDATA', 'LOCALAPPDATA',
  'PROGRAMDATA', 'PROGRAMFILES', 'USERNAME', 'USERDOMAIN', 'COMPUTERNAME', 'PUBLIC', 'ALLUSERSPROFILE',
]);

function inheritedBackendEnv(source = process.env, isPackaged = app.isPackaged) {
  if (isPackaged) {
    // Positivliste; Varianten in anderer Schreibweise (Duplikate) und leere Werte
    // werden verworfen -- mehrdeutige Angaben gelten nie.
    const allowed = new Set(BACKEND_ENV_INHERITED_ALLOWLIST);
    const seen = new Map();
    for (const [key, value] of Object.entries(source || {})) {
      const upper = String(key).toUpperCase();
      if (!allowed.has(upper)) continue;
      seen.set(upper, seen.has(upper) ? null : value);
    }
    const env = {};
    for (const [key, value] of seen) {
      if (typeof value === 'string' && value !== '') env[key] = value;
    }
    return env;
  }
  // Entwicklung (nicht gepackt, sichtbar als Entwicklungsmodus): bisherige
  // Vererbung ohne die Testpaket-Variable und ohne die Shell-eigenen Werte.
  const blocked = new Set([...BACKEND_ENV_NEVER_INHERITED, ...BACKEND_ENV_SET_BY_SHELL]);
  const env = {};
  for (const [key, value] of Object.entries(source)) {
    if (!blocked.has(key.toUpperCase())) env[key] = value;
  }
  return env;
}

// N-899-13 (H10): Feed-URL aus der gepackten Build-Konfiguration (asar),
// leer solange das Build-Gate zu ist. Das Backend liest keine package.json.
function desktopUpdateFeedUrl() {
  const gate = evaluateRuntimeUpdateGate({ packageJson: require('./package.json'), isPackaged: app.isPackaged });
  return gate.enabled ? gate.feedUrl : '';
}

// H11 N-907-03: Opt-in fuer die Owner-DB nur im gepackten Produktivstart --
// nie im Test- oder Dev-Modus (dort nur eine ausdruecklich gesetzte Variable).
function ownerDbOptInAllowed(isPackaged = app.isPackaged, env = process.env) {
  return Boolean(isPackaged) && env.NODE_ENV !== 'test' && env.ARES_TEST !== '1';
}

function buildBackendChildEnv(runtime = backendRuntime, statusChannel = startupStatusChannel) {
  const env = {
    ...inheritedBackendEnv(),
    PYTHONUNBUFFERED: '1',
    APP_HOST: runtime.host,
    APP_PORT: String(runtime.port),
    TENANT_MASTER_KEK_FILE: TENANT_MASTER_KEK_STORE_FILE,
    DB_KEY_FILE: DB_KEY_STORE_FILE,
    SECRET_KEY_FILE: SECRET_KEY_STORE_FILE,
    // H-217 C-G1-02: installiert immer Produktion (unveraenderlich von der Shell);
    // einzig erlaubter Ursprung ist die lokale Oberflaeche (file:// -> "null").
    ...(app.isPackaged ? { APP_ENV: 'production', CORS_ORIGINS: '["null"]' } : {}),
    // H-224: Startgeheimnis immer (auch Dev-Kindprozess) -- nur eigene Anfragen tragen es.
    DESKTOP_LAUNCH_TOKEN,
    // Immer gesetzt (auch leer): eine geerbte Umgebung kann den Kanal nicht vortaeuschen.
    DESKTOP_UPDATE_FEED_URL: desktopUpdateFeedUrl(),
    // S4b: nur Pfad und Korrelations-ID der Statusdatei (immer gesetzt, auch leer).
    STARTUP_STATUS_FILE: statusChannel ? statusChannel.file : '',
    STARTUP_CORRELATION_ID: statusChannel ? statusChannel.correlationId : '',
  };
  // H11 N1: der gepackte Produktivstart gibt die Owner-DB (~/ares/ares.db) frei;
  // unter pytest/CI/Testmodus verweigert das Backend trotzdem.
  if (ownerDbOptInAllowed()) env.ARES_OWNER_DB_OPT_IN = '1';
  return env;
}

function openStartupStatusChannel() {
  try {
    return createStartupStatusChannel(STARTUP_RUNTIME_DIR);
  } catch (error) {
    // Ohne Kanal bleibt nur die allgemeine Startmeldung -- nie ein Abbruch.
    logLine(`Startstatus-Kanal nicht verfuegbar: ${error && error.code ? error.code : 'unbekannt'}`);
    return null;
  }
}

function spawnBackendProcess() {
  backendReady = false;
  startupStatusChannel = openStartupStatusChannel();
  const childEnv = buildBackendChildEnv();

  if (app.isPackaged) {
    const backendExe = resolvePackagedBackendExe();
    if (!fs.existsSync(backendExe)) {
      throw new Error(`Bundled backend executable not found: ${backendExe}`);
    }

    logLine(`Starting packaged backend: ${backendExe} on ${backendRuntime.baseUrl}`);
    backendProcess = spawn(backendExe, [], {
      cwd: path.dirname(backendExe),
      stdio: ['ignore', 'pipe', 'pipe'],
      windowsHide: true,
      env: childEnv,
    });
    attachBackendProcessLogging(backendProcess);
    backendManagedByApp = true;
    return;
  }

  const backendRoot = path.resolve(__dirname, '..', 'ares-backend');
  const pythonBin = process.env.PYTHON_BIN || (process.platform === 'win32' ? 'python' : 'python3');
  logLine(`Starting development backend via ${pythonBin} in ${backendRoot} on ${backendRuntime.baseUrl}`);
  backendProcess = spawn(
    pythonBin,
    ['main.py'],
    {
      cwd: backendRoot,
      stdio: ['ignore', 'pipe', 'pipe'],
      windowsHide: true,
      env: childEnv,
    }
  );
  attachBackendProcessLogging(backendProcess);
  backendManagedByApp = true;
}

// EM-7-Fix: child.killed bedeutet NUR "ein Signal wurde erfolgreich gesendet",
// nicht "der Prozess ist beendet". Für die SIGKILL-Eskalation muss echte
// Lebendigkeit geprüft werden: exitCode/signalCode sind null, solange der
// Prozess läuft, und werden beim Beenden gesetzt.
function backendProcessStillAlive(proc) {
  return !!proc && proc.exitCode === null && proc.signalCode === null;
}

function terminateBackendProcess() {
  if (!backendManagedByApp || !backendProcess || backendProcess.killed) {
    return;
  }

  const pid = backendProcess.pid;
  const proc = backendProcess;
  try {
    logLine(`Terminating managed backend process pid=${pid}`);
    if (process.platform === 'win32') {
      // EM-7: spawnSync-Ergebnis auswerten — taskkill kann fehlschlagen (Prozess
      // schon weg, fehlende Rechte). status/error explizit loggen statt blind
      // anzunehmen, dass terminiert wurde.
      const result = spawnSync('taskkill', ['/pid', String(pid), '/t', '/f'], { windowsHide: true });
      if (result.error) {
        logLine(`taskkill spawn failed for pid=${pid}: ${result.error.message || result.error}`);
      } else if (result.status !== 0) {
        const stderr = result.stderr ? String(result.stderr).trim() : '';
        logLine(`taskkill exited status=${result.status} for pid=${pid}${stderr ? ` (${stderr})` : ''}`);
      }
    } else {
      // EM-7: POSIX-Eskalation SIGTERM -> SIGKILL. Nach kurzer Gnadenfrist
      // hart killen, falls der Prozess SIGTERM ignoriert.
      proc.kill('SIGTERM');
      setTimeout(() => {
        try {
          // EM-7-Fix: NICHT proc.killed prüfen — das ist nach kill('SIGTERM')
          // sofort true (= "Signal gesendet", nicht "Prozess tot"), wodurch die
          // Eskalation nie feuerte. Echte Lebendigkeit über exit-/signalCode.
          if (backendProcessStillAlive(proc)) {
            logLine(`Backend pid=${pid} did not exit on SIGTERM — escalating to SIGKILL`);
            proc.kill('SIGKILL');
          }
        } catch (escErr) {
          logLine(`SIGKILL escalation failed for pid=${pid}: ${escErr.message || escErr}`);
        }
      }, 2000).unref();
    }
  } catch (error) {
    logLine(`Failed to terminate backend process: ${error.message || error}`);
  } finally {
    backendProcess = null;
    backendManagedByApp = false;
  }
}

function sanitizePdfFilename(name) {
  const fallback = `report_${new Date().toISOString().slice(0, 10)}.pdf`;
  const raw = String(name || fallback).trim() || fallback;
  const base = path.basename(raw).replace(/[<>:"/\\|?*\x00-\x1F]/g, '_');
  const withExtension = base.toLowerCase().endsWith('.pdf') ? base : `${base}.pdf`;
  return withExtension.slice(0, 180) || fallback;
}

// S4b (H-208 / C-H207-06): typisierte, verstaendliche Startmeldung statt
// Rohcode. Grundlage ist nur eine gepruefte Statusdatei (startup-status.js);
// ohne gueltigen Status erscheint die allgemeine Meldung. Kein Text bietet an,
// die Verschluesselung zu umgehen, eine Datenbank zu ersetzen oder einen
// Schluessel neu zu erzeugen. Der Rueckgabewert steht nur in den technischen
// Angaben.
const DB_KEEP_STEP = 'Datenbank und Schlüsselablage nicht löschen, umbenennen oder ersetzen.';
const SUPPORT_STEP = 'Bei Unsicherheit den Ares-Support beiziehen und diese Meldung mitschicken.';
const BACKEND_START_MESSAGES = Object.freeze({
  PACKAGED_DB_KEY_STORE_MISSING_FOR_EXISTING_DB: {
    title: 'Datenbank gefunden – Schlüsselablage fehlt',
    text: 'Ares hat eine bestehende Datenbank gefunden, aber keine passende Schlüsselablage. Zum Schutz der Daten erzeugt Ares keinen neuen Schlüssel und öffnet keine unverschlüsselte Datenbank.',
    steps: ['Die Schlüsselablage aus der Sicherung zurückspielen (gleiches Windows-Konto) oder die Datenübernahme mit dem Migrator durchführen.', DB_KEEP_STEP, SUPPORT_STEP],
  },
  PACKAGED_DB_KEY_STORE_UNREADABLE: {
    title: 'Schlüsselablage nicht lesbar',
    text: 'Die Schlüsselablage der Datenbank lässt sich nicht lesen oder entschlüsseln – zum Beispiel unter einem anderen Windows-Konto oder bei einer beschädigten Datei. Ares startet deshalb nicht.',
    steps: ['Ares mit demselben Windows-Konto starten, unter dem die Daten angelegt wurden.', 'Sonst die Schlüsselablage aus der Sicherung zurückspielen.', DB_KEEP_STEP, SUPPORT_STEP],
  },
  PACKAGED_DB_KEY_CONFLICT: {
    title: 'Zwei verschiedene Datenbankschlüssel',
    text: 'Ein ausdrücklich gesetzter Datenbankschlüssel widerspricht der Schlüsselablage. Ares startet nicht, damit keine Daten mit dem falschen Schlüssel geöffnet werden.',
    steps: ['Die zusätzliche Schlüsselangabe in der Umgebung entfernen und Ares erneut starten.', DB_KEEP_STEP, SUPPORT_STEP],
  },
  PACKAGED_DB_ENCRYPTION_UNAVAILABLE: {
    title: 'Datenbank-Verschlüsselung fehlt',
    text: 'Diese Ares-Installation enthält keine Datenbank-Verschlüsselung. Ares öffnet nie eine unverschlüsselte Datenbank und startet deshalb nicht.',
    steps: ['Eine vollständige, offiziell gebaute Ares-Version installieren.', SUPPORT_STEP],
  },
  PACKAGED_DB_KEY_LOCATION_MISSING: {
    title: 'Ablageort der Schlüsselablage fehlt',
    text: 'Das Backend wurde ohne Ablageort für die Schlüsselablage gestartet. Die installierte Version startet nur über die Ares-Desktop-App.',
    steps: ['Ares über die Desktop-Verknüpfung starten.', SUPPORT_STEP],
  },
  PACKAGED_DB_KEY_INVALID: {
    title: 'Datenbankschlüssel ungültig',
    text: 'Der gesetzte Datenbankschlüssel hat kein gültiges Format. Ares startet nicht.',
    steps: ['Die zusätzliche Schlüsselangabe in der Umgebung entfernen und Ares erneut starten.', SUPPORT_STEP],
  },
  PACKAGED_DB_KEY_STORE_CREATE_FAILED: {
    title: 'Schlüsselablage konnte nicht angelegt werden',
    text: 'Beim ersten Start konnte Ares die Schlüsselablage nicht sicher anlegen. Es wurden keine Daten gespeichert.',
    steps: ['Ares schliessen und erneut starten.', 'Prüfen, ob das Windows-Benutzerprofil beschreibbar ist.', SUPPORT_STEP],
  },
  PACKAGED_DB_UNENCRYPTED_REFUSED: {
    title: 'Unverschlüsselte Datenbank verweigert',
    text: 'Die installierte Version startet nur mit verschlüsselter Datenbank. Ares hat den Start abgebrochen, ohne Daten zu verändern.',
    steps: [DB_KEEP_STEP, SUPPORT_STEP],
  },
  PACKAGED_SECRET_KEY_UNAVAILABLE: {
    title: 'Anmeldeschlüssel nicht verfügbar',
    text: 'Der eigene Anmeldeschlüssel dieser Installation fehlt oder lässt sich nicht lesen. Ares startet nicht mit einem unsicheren Ersatz. Ihre Daten sind davon nicht betroffen.',
    steps: ['Ares über die Desktop-Verknüpfung mit demselben Windows-Konto starten.', SUPPORT_STEP],
  },
  PACKAGED_SECRET_KEY_STORE_CREATE_FAILED: {
    title: 'Anmeldeschlüssel konnte nicht angelegt werden',
    text: 'Beim Start konnte Ares den eigenen Anmeldeschlüssel nicht sicher anlegen. Es wurden keine Daten verändert.',
    steps: ['Ares schliessen und erneut starten.', 'Prüfen, ob das Windows-Benutzerprofil beschreibbar ist.', SUPPORT_STEP],
  },
  TENANT_KEK_UNAVAILABLE: {
    title: 'Hauptschlüssel der Firma nicht verfügbar',
    text: 'Der Hauptschlüssel für die Firmendaten fehlt oder lässt sich nicht lesen. Ares erzeugt keinen neuen Schlüssel für bestehende Daten und startet deshalb nicht.',
    steps: ['Ares mit demselben Windows-Konto starten, unter dem die Daten angelegt wurden.', 'Sonst die Ablage des Hauptschlüssels aus der Sicherung zurückspielen.', DB_KEEP_STEP, SUPPORT_STEP],
  },
  DEPLOYMENT_MODE_INVALID: {
    title: 'Betriebsart passt nicht zu den Daten',
    text: 'Die gespeicherte Betriebsart (Einzelfirma) passt nicht zum Datenbestand. Ares startet nicht, damit Firmendaten getrennt bleiben.',
    steps: [SUPPORT_STEP],
  },
  AUTHENTICATION_GUARD_UNAVAILABLE: {
    title: 'Anmeldeschutz nicht verfügbar',
    text: 'Ares konnte den Schutz gegen wiederholte Fehlanmeldungen nicht prüfen und startet deshalb nicht. Es wurden keine Daten verändert.',
    steps: ['Ares schliessen und erneut starten.', 'Prüfen, ob genügend freier Speicherplatz vorhanden ist.', SUPPORT_STEP],
  },
  PRE_MIGRATION_BACKUP_FAILED: {
    title: 'Sicherung vor der Aktualisierung fehlgeschlagen',
    text: 'Ares konnte die Datenbank vor der Aktualisierung des Datenbestands nicht sichern und startet deshalb nicht. Es wurden keine Daten verändert.',
    steps: ['Prüfen, ob der Sicherungsordner erreichbar ist und genügend freier Speicherplatz vorhanden ist.', 'Ares schliessen und erneut starten.', SUPPORT_STEP],
  },
  BACKEND_STARTUP_FAILED: {
    title: 'Ares konnte nicht starten',
    text: 'Der lokale Ares-Dienst hat den Start abgebrochen.',
    steps: ['Ares schliessen und erneut starten.', SUPPORT_STEP],
  },
});
const BACKEND_START_GENERIC = Object.freeze({
  title: 'Ares konnte nicht starten',
  text: 'Der lokale Ares-Dienst wurde beim Start beendet. Ein genauer Grund liegt nicht vor.',
  steps: ['Ares schliessen und erneut starten.', SUPPORT_STEP],
});

function describeBackendExit(exitCode, status) {
  const reason = status && typeof status.reason_code === 'string'
    && Object.prototype.hasOwnProperty.call(BACKEND_START_MESSAGES, status.reason_code)
    ? status.reason_code : null;
  const entry = reason ? BACKEND_START_MESSAGES[reason] : BACKEND_START_GENERIC;
  const code = Number.isInteger(exitCode) ? String(exitCode) : 'unbekannt';
  const technical = `Technische Angaben: Rückgabewert ${code}${reason ? `, Grund ${reason}` : ''}.`;
  const steps = entry.steps.map((step, index) => `${index + 1}. ${step}`).join('\n');
  return {
    title: entry.title,
    message: `${entry.text}\n\nNächste Schritte:\n${steps}\n\n${technical}`,
    reasonCode: reason,
    retryable: Boolean(status && reason && status.retryable),
  };
}

// Liest den Startstatus genau einmal (danach geloescht) und liefert die Meldung.
function backendExitReport(exitCode) {
  const result = readStartupStatus(startupStatusChannel);
  startupStatusChannel = null;
  logLine(`Backend-Startstatus: ${result.status ? result.status.reason_code : `kein gueltiger Status (${result.problem})`}`);
  return describeBackendExit(exitCode, result.status);
}

function backendStartError(exitCode) {
  const report = backendExitReport(exitCode);
  const error = new Error(report.title);
  error.dialogTitle = report.title;
  error.dialogMessage = report.message;
  return error;
}

async function waitForBackendReady() {
  const startedAt = Date.now();
  while (Date.now() - startedAt < BACKEND_READY_TIMEOUT_MS) {
    if (backendManagedByApp && backendProcess && backendProcess.exitCode !== null) {
      throw backendStartError(backendProcess.exitCode);
    }

    const probe = await probeBackend(backendRuntime.host, backendRuntime.port);
    if (probe.ready) {
      logLine(`Backend is ready at ${probe.baseUrl}`);
      setBackendRuntime(probe.host, probe.port);
      backendReady = true;
      discardStartupStatus(startupStatusChannel);
      return;
    }

    await new Promise((resolve) => setTimeout(resolve, BACKEND_POLL_INTERVAL_MS));
  }

  throw new Error(`Backend did not become ready within ${Math.round(BACKEND_READY_TIMEOUT_MS / 1000)} seconds.`);
}

async function createMainWindow() {
  mainWindow = new BrowserWindow({
    width: 1600,
    height: 980,
    minWidth: 1280,
    minHeight: 820,
    autoHideMenuBar: true,
    backgroundColor: '#0f1e34',
    show: false,
    icon: path.join(__dirname, 'assets', 'icons', 'app.png'),
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      webSecurity: true,
      allowRunningInsecureContent: false,
      experimentalFeatures: false,
      devTools: !app.isPackaged,
    },
  });

  // H-218 C-G1-14: offene Reporting-Fenster schliessen mit dem Hauptfenster.
  mainWindow.on('closed', () => closeReportingWindows());

  mainWindow.once('ready-to-show', () => {
    mainWindow.show();
    logLine('Main window shown');
  });

  // Navigation und window.open sichert der globale Hook in
  // 'web-contents-created' (gilt auch fuer dieses Fenster); ein zweiter
  // window-lokaler Hook wuerde externe Links doppelt oeffnen.

  // H-217 (Electron >= 35): Angaben als Eigenschaften des Ereignisses; die
  // frueheren Positionsargumente bleiben als Rueckfall lesbar.
  mainWindow.webContents.on('console-message', (event, level, message, line, sourceId) => {
    const details = event && typeof event === 'object' ? event : {};
    const rawLevel = details.level !== undefined ? details.level : level;
    const severity = typeof rawLevel === 'string' ? rawLevel : (['verbose', 'info', 'warning', 'error'][rawLevel] || String(rawLevel));
    const text = details.message !== undefined ? details.message : message;
    const at = `${details.sourceId || sourceId || 'unknown'}:${details.lineNumber || line || 0}`;
    logLine(`Renderer ${severity}: ${text} (${at})`);
  });

  mainWindow.webContents.on('render-process-gone', (_event, details) => {
    logLine(`Renderer process gone: ${JSON.stringify(details || {})}`);
  });

  // Intro bei jedem echten Desktop-Start zeigen. Das Query-Flag umgeht nur
  // den persistenten Renderer-Sessionstatus; Reloads innerhalb derselben
  // laufenden App werden dadurch nicht zusätzlich ausgelöst.
  await mainWindow.loadFile(resolveFrontendPath(), {
    query: { intro: '1' },
  });
}

async function bootstrap() {
  const selectedRuntime = await pickBackendRuntime();
  setBackendRuntime(selectedRuntime.host, selectedRuntime.port);

  if (selectedRuntime.ready) {
    logLine(`Reusing already running backend at ${selectedRuntime.baseUrl}`);
  } else {
    spawnBackendProcess();

    if (backendManagedByApp && backendProcess) {
      backendProcess.on('exit', (code, signal) => {
        logLine(`Backend process exited code=${code ?? 'n/a'} signal=${signal ?? 'n/a'}`);
        // Vor der Betriebsbereitschaft meldet waitForBackendReady den Abbruch
        // (genau eine Meldung); danach ist es ein unerwartetes Ende im Betrieb.
        if (!isQuitting && backendReady) {
          const report = backendExitReport(code);
          dialog.showErrorBox('Ares-Dienst beendet', report.message);
          app.quit();
        }
      });
    }
  }

  await waitForBackendReady();
  await createMainWindow();
  notifyRendererUpdateState();
}

// A3 P2-5 / U-6: jeder IPC-Kanal laeuft ueber diese zentrale Absender-Pruefung
// (senderFrame vorhanden, Top-Level-Frame, URL = lokale Entry-Datei). Fremde
// Absender werden abgelehnt, ohne den Handler auszufuehren; geloggt werden nur
// Kanal, Grund und Schema/Host -- nie Argumente, Pfad, Query oder Fragment.
function mainEntrySender(event) {
  return checkTrustedIpcSender(event, resolveFrontendPath());
}

// H-218 C-G1-14: Absender-Regel fuer das abgeschottete Reporting-Fenster -- nur
// registrierte Reporting-Fenster mit Reporting-Frame-URL des eigenen Backends.
// Das Hauptfenster erreicht diesen Kanal nicht, das Reporting-Fenster keinen anderen.
function reportingWindowSender(event) {
  const frameUrl = event && event.senderFrame ? event.senderFrame.url : '';
  if (!event || !isReportingWebContents(event.sender)) return { ok: false, reason: 'not-a-reporting-window' };
  if (!isReportingUrl(frameUrl, backendRuntime.baseUrl)) return { ok: false, reason: 'frame-outside-reporting' };
  return { ok: true };
}

function clearClipboardIfEquals(board, value) {
  if (typeof value !== 'string' || value.length < 8 || value.length > 4096) return false;
  try {
    if (board.readText() !== value) return false;
    board.clear();
    return true;
  } catch (_err) {
    return false;
  }
}

function handleTrustedIpc(channel, handler, senderRule = mainEntrySender) {
  ipcMain.handle(channel, (event, ...args) => {
    const verdict = senderRule(event);
    if (!verdict.ok) {
      logLine(`IPC rejected | channel=${channel} reason=${verdict.reason} ${describeSenderForLog(event)}`);
      throw new Error('IPC sender not allowed');
    }
    return handler(event, ...args);
  });
}

handleTrustedIpc('app:get-version', () => app.getVersion());
handleTrustedIpc('backend:get-base-url', () => backendRuntime.baseUrl);
handleTrustedIpc('backend:get-runtime', () => ({ ...backendRuntime }));
handleTrustedIpc('backend:health', async () => probeBackend(backendRuntime.host, backendRuntime.port));
// H-218 C-G1-15: der fruehere Kanal 'shell:open-external' (beliebige HTTPS-Ziele aus
// dem Renderer) ist entfernt -- die Oberflaeche rief ihn nie auf; er waere nach einer
// Renderer-Injektion nur ein Ausleitungskanal gewesen.
handleTrustedIpc('auth:get-token', () => readStoredToken());
handleTrustedIpc('auth:set-token', (_event, token) => writeStoredToken(token));
handleTrustedIpc('auth:clear-token', () => { closeReportingWindows(); return clearStoredToken(); });
// Roadmap #28 (2026-08-09 Frontend-Wiring): Refresh-Token separat gespeichert,
// siehe Kommentar bei REFRESH_TOKEN_STORE_FILE weiter oben.
handleTrustedIpc('auth:get-refresh-token', () => readStoredRefreshToken());
handleTrustedIpc('auth:set-refresh-token', (_event, token) => writeStoredRefreshToken(token));
handleTrustedIpc('auth:clear-refresh-token', () => clearStoredRefreshToken());
handleTrustedIpc('file:save-pdf', async (_event, payload) => {
  // EM-2: Handler-Body komplett in try/catch — fehlende Daten und fs-Fehler
  // (ENOSPC, EACCES/EPERM auf gewähltem Pfad) als strukturiertes Ergebnis
  // zurückgeben statt als rejected Promise, das der Renderer als unbehandelte
  // Exception sieht.
  try {
    const filename = sanitizePdfFilename(payload && payload.filename);
    const base64 = String((payload && payload.base64) || '');
    if (!base64) {
      return { ok: false, error: 'PDF-Daten fehlen.' };
    }
    // Base64 validieren: zuerst Whitespace/Zeilenumbrüche entfernen (manche Renderer
    // chunken Base64), DANN Round-Trip-Vergleich. So werden valide, nur anders
    // formatierte PDFs akzeptiert, echter Müll (Nicht-Base64) aber weiterhin
    // abgelehnt — Buffer.from ist beim Dekodieren tolerant und würde sonst Bytes
    // aus Garbage erzeugen.
    const compact = base64.replace(/\s+/g, '');
    const buffer = Buffer.from(compact, 'base64');
    if (buffer.length === 0 || buffer.toString('base64').replace(/=+$/, '') !== compact.replace(/=+$/, '')) {
      return { ok: false, error: 'PDF-Daten sind ungültig (kein valides Base64).' };
    }
    const target = await dialog.showSaveDialog(mainWindow || undefined, {
      title: 'PDF speichern',
      defaultPath: path.join(app.getPath('downloads'), filename),
      filters: [{ name: 'PDF', extensions: ['pdf'] }],
    });
    if (target.canceled || !target.filePath) {
      return { ok: false, canceled: true };
    }
    await fs.promises.writeFile(target.filePath, buffer);
    return { ok: true, path: target.filePath };
  } catch (error) {
    logLine(`file:save-pdf failed: ${error && error.message ? error.message : error}`);
    return { ok: false, error: String((error && error.message) || error) };
  }
});
// C-H225-02: Zwischenablage nach 60 s nur leeren, wenn sie noch EXAKT das von
// Ares kopierte Geheimnis enthaelt. Der Renderer erhaelt keine Leseberechtigung
// (Permission-Handler bleibt deny) und keine Antwort ueber den Inhalt.
handleTrustedIpc('clipboard:clear-if-equals', (_event, value) => {
  clearClipboardIfEquals(clipboard, value);
});
handleTrustedIpc('updates:get-state', () => ({ ...updateState }));
handleTrustedIpc('updates:check', async () => checkForUpdates());
handleTrustedIpc('updates:install-downloaded', async () => {
  if (updateState.downloaded) {
    setImmediate(() => autoUpdater.quitAndInstall(false, true));
    return { ok: true };
  }
  return { ok: false, message: 'No downloaded update available.' };
});

// ELECTRON-NAV-URL-001: will-navigate, will-redirect und window.open
// entscheiden ueber dieselbe Pruefung wie die IPC-Absender
// (checkTrustedRendererUrl). Geladen werden darf nur die lokale Entry, inkl.
// Query und Fragment; alles andere wird verhindert. Erlaubte externe Links
// (isSafeExternalUrl) gehen wie bisher an den System-Browser.
function isLocalEntryUrl(url) {
  return checkTrustedRendererUrl(url, resolveFrontendPath()).ok;
}

// H-218 C-G1-14 (SG1-F): Reporting-/Editor-Ansichten laufen in einem eigenen,
// abgeschotteten Ares-Fenster -- nie im Systembrowser. Der Token bleibt im
// Main-Prozess; das Fenster erhaelt nur aresReporting.request (reporting-
// preload.js), jede Anfrage prueft reporting-bridge.js.
const reportingWindows = new Set();

function isReportingWebContents(contents) {
  for (const win of reportingWindows) {
    if (!win.isDestroyed() && win.webContents === contents) return true;
  }
  return false;
}

function closeReportingWindows() {
  for (const win of Array.from(reportingWindows)) {
    if (!win.isDestroyed()) win.close();
  }
  reportingWindows.clear();
}

function openReportingWindow(url) {
  if (!isReportingUrl(url, backendRuntime.baseUrl) || urlCarriesSession(url)) {
    logLine('Reporting-Fenster verweigert: Ziel ausserhalb der Reporting-App oder mit Sitzungsdaten');
    return null;
  }
  const win = new BrowserWindow({
    width: 1400,
    height: 940,
    autoHideMenuBar: true,
    backgroundColor: '#0f1e34',
    icon: path.join(__dirname, 'assets', 'icons', 'app.png'),
    webPreferences: {
      preload: path.join(__dirname, 'reporting-preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      webSecurity: true,
      allowRunningInsecureContent: false,
      experimentalFeatures: false,
      devTools: !app.isPackaged,
    },
  });
  reportingWindows.add(win);
  win.on('closed', () => reportingWindows.delete(win));
  win.loadURL(url);
  return win;
}

handleTrustedIpc('reporting:request', async (_event, request) => {
  try {
    return await proxyReportingRequest(request, { baseUrl: backendRuntime.baseUrl, token: readStoredToken(), fetchImpl: backendFetch });
  } catch (error) {
    const code = error && error.code ? error.code : 'REPORTING_REQUEST_FAILED';
    logLine(`reporting:request abgelehnt/fehlgeschlagen: ${code}`);
    return { status: 0, statusText: code, headers: {}, bodyBase64: '' };
  }
}, reportingWindowSender);

function guardNavigation(event, url) {
  if (isLocalEntryUrl(url)) return;
  // Innerhalb eines Reporting-Fensters bleibt die Reporting-App erlaubt.
  if (event && event.sender && isReportingWebContents(event.sender) && isReportingUrl(url, backendRuntime.baseUrl)) return;
  event.preventDefault();
  if (isReportingUrl(url, backendRuntime.baseUrl)) {
    openReportingWindow(url);
    return;
  }
  void confirmAndOpenExternal(url);
}

function handleWindowOpen({ url }) {
  // Nie ein vom Renderer erzeugtes Fenster: Reporting-Ziele oeffnet der
  // Main-Prozess selbst im abgeschotteten Fenster; erlaubte externe Links
  // (ohne Sitzungsdaten) gehen an den System-Browser.
  if (isReportingUrl(url, backendRuntime.baseUrl)) {
    openReportingWindow(url);
  } else if (!isLocalEntryUrl(url)) {
    void confirmAndOpenExternal(url);
  }
  return { action: 'deny' };
}

// Sprint U-61 (2026-06-01): Globaler Security-Hook fuer alle WebContents.
// Greift auch fuer kuenftige Fenster/PDF-Viewer/etc. — zentraler Audit-Punkt.
app.on('web-contents-created', (_event, contents) => {
  // 0. H-224: Startgeheimnis an jede Anfrage dieser Session zum eigenen Backend.
  attachLaunchHeader(contents.session);
  // 1. Permission-Requests (geolocation, notifications, midi, media, ...)
  //    -> default deny. Whitelist hinzufuegen wenn ein konkreter Use-Case kommt.
  contents.session.setPermissionRequestHandler((_wc, _permission, callback) => {
    callback(false);
  });

  // 2. Navigation und Weiterleitung: nur die lokale Entry (ELECTRON-NAV-URL-001).
  contents.on('will-navigate', guardNavigation);
  contents.on('will-redirect', guardNavigation);

  // 3. setWindowOpenHandler global — alle Popups/window.open() -> deny + Shell.
  contents.setWindowOpenHandler(handleWindowOpen);

  // 4. WebView-Attachments blockieren (FINMA: keine eingebetteten Renderer).
  contents.on('will-attach-webview', (event, webPreferences, _params) => {
    event.preventDefault();
    delete webPreferences.preload;
    webPreferences.nodeIntegration = false;
    webPreferences.contextIsolation = true;
    webPreferences.sandbox = true;
  });
});

app.whenReady().then(async () => {
  // EM-4: zweite Instanz hat keinen Lock — Bootstrap überspringen (quit läuft bereits).
  if (!hasSingleInstanceLock) return;
  try {
    logLine(`App starting | version=${app.getVersion()} packaged=${app.isPackaged}`);
    configureAutoUpdates();
    await bootstrap();
    if (updateState.enabled) {
      void checkForUpdates();
    }
  } catch (error) {
    logLine(`App bootstrap failed: ${error.message || error}`);
    terminateBackendProcess();
    discardStartupStatus(startupStatusChannel);
    dialog.showErrorBox(error.dialogTitle || 'App-Start fehlgeschlagen', error.dialogMessage || String(error.message || error));
    app.quit();
  }
});

app.on('second-instance', () => {
  if (mainWindow) {
    if (mainWindow.isMinimized()) {
      mainWindow.restore();
    }
    mainWindow.focus();
  }
});

app.on('before-quit', () => {
  isQuitting = true;
  terminateBackendProcess();
});

app.on('window-all-closed', () => {
  app.quit();
});

app.on('activate', async () => {
  if (BrowserWindow.getAllWindows().length === 0) {
    await createMainWindow();
  }
});

// Nur für Tests exportiert (Electron ignoriert module.exports am Entrypoint).
// Erlaubt das deterministische Prüfen der EM-7-Lebendigkeitslogik.
if (typeof module !== 'undefined' && module.exports) {
  // UPDATE-001: Update-Gate deterministisch pruefbar (tests/update-gate.test.js).
  module.exports._configureAutoUpdatesForTest = configureAutoUpdates;
  module.exports._checkForUpdatesForTest = checkForUpdates;
  // N-899-14 (H10): Test-Naht fuer den Freigabestatus nur in Testlaeufen.
  if (process.env.NODE_ENV === 'test' || process.env.ARES_TEST === '1') {
    module.exports._setEgressStatusFetcherForTest = (fn) => { egressStatusFetcher = fn || fetchEgressStatus; };
  }
  module.exports._getUpdateStateForTest = () => ({ ...updateState });
  // H-218 C-G1-15: Regeln fuer externe Ziele (tests/ipc-sender-guard.test.js).
  module.exports._isSafeExternalUrlForTest = isSafeExternalUrl;
  module.exports._confirmAndOpenExternalForTest = confirmAndOpenExternal;
  module.exports.backendProcessStillAlive = backendProcessStillAlive;
  // DESK-001: erlaubt das deterministische Pruefen, dass eine gepackte App
  // niemals einen bereits laufenden Fremdprozess als Backend uebernimmt.
  module.exports.pickBackendRuntime = pickBackendRuntime;
  module.exports.DESKTOP_LAUNCH_HEADER = DESKTOP_LAUNCH_HEADER;
  module.exports._backendHeadersForTest = backendHeaders;
  module.exports._clearClipboardIfEqualsForTest = clearClipboardIfEquals;
  module.exports.EXPECTED_BACKEND_APP = EXPECTED_BACKEND_APP;
  // DESK-003: erlaubt das deterministische Pruefen, dass ein `basic_text`/
  // `unknown` safeStorage-Backend (Linux ohne Keyring/KWallet) NICHT als
  // echte Verschluesselung durchgeht.
  module.exports._isStrongEncryptionAvailable = _isStrongEncryptionAvailable;
  // A3 P2-5: IPC-Absender-Pruefung und Push-Kanal deterministisch testbar.
  module.exports.resolveFrontendPath = resolveFrontendPath;
  // W2-804-03: Windows-only-Vertrag des gepackten Backend-Resolvers testbar.
  module.exports.resolvePackagedBackendExe = resolvePackagedBackendExe;
  // RB-1: Kind-Umgebung des Backends (KEK-Ablageort) deterministisch testbar.
  module.exports.buildBackendChildEnv = buildBackendChildEnv;
  // S4b: typisierte Startmeldung deterministisch testbar.
  module.exports.describeBackendExit = describeBackendExit;
  module.exports.BACKEND_START_MESSAGES = BACKEND_START_MESSAGES;
  module.exports.ownerDbOptInAllowed = ownerDbOptInAllowed;
  module.exports.TENANT_MASTER_KEK_STORE_FILE = TENANT_MASTER_KEK_STORE_FILE;
  module.exports.DB_KEY_STORE_FILE = DB_KEY_STORE_FILE;
  module.exports.SECRET_KEY_STORE_FILE = SECRET_KEY_STORE_FILE;
  // N-935-01: keine .env in der installierten App; geerbte Umgebung ohne Schreibweisen-Luecke.
  module.exports.envFileCandidates = envFileCandidates;
  module.exports.inheritedBackendEnv = inheritedBackendEnv;
  module.exports.BACKEND_ENV_INHERITED_ALLOWLIST = BACKEND_ENV_INHERITED_ALLOWLIST;
  module.exports.notifyRendererUpdateState = notifyRendererUpdateState;
  module.exports._setMainWindowForTest = (win) => { mainWindow = win; };
}
