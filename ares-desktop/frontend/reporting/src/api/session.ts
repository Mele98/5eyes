/**
 * H-218 C-G1-14 (SG1-F): Sitzung der Reporting-/Editor-App ohne URL-Token.
 *
 * - Desktop: Das abgeschottete Ares-Fenster besitzt keinen Token. Anfragen
 *   laufen ueber `window.aresReporting.request` (desktopTransport.ts); der
 *   Main-Prozess setzt die Anmeldung ein. `resolveAuthToken` liefert hier null.
 * - Browser-Betrieb (gleicher Origin wie die Hauptapp): Der Token wird beim Start
 *   per postMessage vom Opener erbeten und NUR im Speicher gehalten -- nie in
 *   URL, Verlauf, sessionStorage oder localStorage. Antworten werden nur vom
 *   Opener mit exakt gleichem Origin angenommen.
 * - Entwicklung: optional `VITE_ARES_TOKEN` (nur im Dev-Build).
 */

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

function requestFromOpener(): Promise<string | null> {
  if (typeof window === 'undefined' || window.aresReporting) return Promise.resolve(null);
  const opener = window.opener as Window | null;
  if (!opener || opener === window) return Promise.resolve(null);
  return new Promise((resolve) => {
    const origin = window.location.origin;
    const timer = window.setTimeout(() => finish(null), HANDOFF_TIMEOUT_MS);
    function finish(token: string | null) {
      window.clearTimeout(timer);
      window.removeEventListener('message', onMessage);
      resolve(token);
    }
    function onMessage(event: MessageEvent) {
      if (event.source !== opener || event.origin !== origin) return;
      const data = event.data as { type?: unknown; token?: unknown } | null;
      if (!data || data.type !== REPLY) return;
      finish(typeof data.token === 'string' && data.token ? data.token : null);
    }
    window.addEventListener('message', onMessage);
    try {
      opener.postMessage({ type: REQUEST }, origin);
    } catch {
      finish(null);
    }
  });
}

/** Token fuer den Browser-Betrieb (einmal erbeten, danach aus dem Speicher). */
export async function sessionToken(): Promise<string | null> {
  if (memoryToken) return memoryToken;
  if (!pending) {
    pending = requestFromOpener().then((token) => {
      memoryToken = token;
      return token;
    });
  }
  return pending;
}
