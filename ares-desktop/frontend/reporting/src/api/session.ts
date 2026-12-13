/**
 * H-218 C-G1-14 (SG1-F): Sitzung der Reporting-/Editor-App ohne URL-Token.
 *
 * - Desktop: Das abgeschottete Ares-Fenster besitzt keinen Token. Anfragen
 *   laufen ueber `window.aresReporting.request` (desktopTransport.ts); der
 *   Main-Prozess setzt die Anmeldung ein. `resolveAuthToken` liefert hier null.
 * - Browser-Betrieb (gleicher Origin wie die Hauptapp): Der Token wird beim Start
 *   ueber den origin-gebundenen BroadcastChannel erbeten, gebunden an den
 *   Einmalwert im Fensternamen, den die Hauptapp beim Klick vergeben hat
 *   (frontend/subapp-handoff.js; einmal, 30 s). NUR im Speicher gehalten -- nie
 *   in URL, Verlauf, sessionStorage oder localStorage.
 * - Entwicklung: optional `VITE_ARES_TOKEN` (nur im Dev-Build).
 */

const CHANNEL = 'ares-subapp-handoff';
const NAME_PREFIX = 'ares-subapp-';
const REQUEST = 'ares-subapp-token-request';
const REPLY = 'ares-subapp-token';
const HANDOFF_TIMEOUT_MS = 5000;

let memoryToken: string | null = null;
let pending: Promise<string | null> | null = null;

declare global {
  interface Window {
    aresReporting?: {
      request: (request: unknown) => Promise<unknown>;
    };
  }
}

/** Nur fuer Tests und Abmeldung: Speicher-Token setzen bzw. leeren. */
export function setSessionToken(token: string | null): void {
  memoryToken = token || null;
  pending = null;
}

function requestFromMainApp(): Promise<string | null> {
  if (typeof window === 'undefined' || window.aresReporting || typeof BroadcastChannel !== 'function') {
    return Promise.resolve(null);
  }
  // Nur fragen, wenn die Hauptapp diese Ansicht mit einem Einmalwert geoeffnet hat.
  const name = window.name || '';
  if (!name.startsWith(NAME_PREFIX)) return Promise.resolve(null);
  const nonce = name.slice(NAME_PREFIX.length);
  window.name = ''; // Einmalwert verbrauchen (kein Wiederholen nach Neuladen)
  return new Promise((resolve) => {
    const channel = new BroadcastChannel(CHANNEL);
    const timer = window.setTimeout(() => finish(null), HANDOFF_TIMEOUT_MS);
    function finish(token: string | null) {
      window.clearTimeout(timer);
      channel.close();
      resolve(token);
    }
    channel.onmessage = (event: MessageEvent) => {
      const data = event.data as { type?: unknown; nonce?: unknown; token?: unknown } | null;
      if (!data || data.type !== REPLY || data.nonce !== nonce) return;
      finish(typeof data.token === 'string' && data.token ? data.token : null);
    };
    channel.postMessage({ type: REQUEST, nonce });
  });
}

/** Token fuer den Browser-Betrieb (einmal erbeten, danach aus dem Speicher). */
export async function sessionToken(): Promise<string | null> {
  if (memoryToken) return memoryToken;
  if (!pending) {
    pending = requestFromMainApp().then((token) => {
      memoryToken = token;
      return token;
    });
  }
  return pending;
}
