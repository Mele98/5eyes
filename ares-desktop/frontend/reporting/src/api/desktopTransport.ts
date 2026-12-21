/**
 * H-218 C-G1-14 (SG1-F): Transport im abgeschotteten Desktop-Fenster.
 *
 * Ist `window.aresReporting` vorhanden (reporting-preload.js), laufen alle
 * Backend-Anfragen der App ueber den Main-Prozess: er prueft Methode und Pfad
 * gegen die feste Liste der Reporting-Endpunkte, setzt die Anmeldung ein und
 * spricht nur das eigene Backend an. Der Renderer sieht nie einen Token.
 * Die API-Module bleiben unveraendert (sie rufen weiter `fetch` mit relativen
 * Pfaden); dieser Adapter ersetzt `fetch` nur fuer Anfragen an den eigenen
 * Origin. Alles andere (fremde Ziele) wird verweigert.
 */

interface BridgeResponse {
  status: number;
  statusText?: string;
  headers?: Record<string, string>;
  bodyBase64?: string;
}

function decodeBase64(value: string): Uint8Array<ArrayBuffer> {
  const binary = atob(value || '');
  const bytes = new Uint8Array(new ArrayBuffer(binary.length));
  for (let i = 0; i < binary.length; i += 1) bytes[i] = binary.charCodeAt(i);
  return bytes;
}

function plainHeaders(headers: HeadersInit | undefined): Record<string, string> {
  const out: Record<string, string> = {};
  new Headers(headers || {}).forEach((value, key) => {
    out[key] = value;
  });
  return out;
}

/** Ersetzt `fetch` im Desktop-Fenster; liefert true, wenn installiert. */
export function installDesktopTransport(): boolean {
  if (typeof window === 'undefined' || !window.aresReporting || typeof window.aresReporting.request !== 'function') {
    return false;
  }
  const bridge = window.aresReporting;
  const ownOrigin = window.location.origin;
  const desktopFetch = async (input: RequestInfo | URL, init: RequestInit = {}): Promise<Response> => {
    const raw = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
    const target = new URL(raw, window.location.href);
    if (target.origin !== ownOrigin) {
      throw new TypeError('Ziel ausserhalb des eigenen Backends verweigert.');
    }
    if (init.signal?.aborted) throw new DOMException('Abgebrochen', 'AbortError');
    const body = init.body === undefined || init.body === null ? undefined : String(init.body);
    const result = (await bridge.request({
      method: init.method || 'GET',
      path: target.pathname + target.search,
      headers: plainHeaders(init.headers),
      body,
    })) as BridgeResponse;
    if (!result || result.status === 0) {
      throw new TypeError(`Anfrage nicht moeglich (${(result && result.statusText) || 'unbekannt'}).`);
    }
    const noBody = result.status === 204 || result.status === 304;
    return new Response(noBody ? null : decodeBase64(result.bodyBase64 || ''), {
      status: result.status,
      statusText: result.statusText || '',
      headers: result.headers || {},
    });
  };
  window.fetch = desktopFetch as typeof window.fetch;
  return true;
}
