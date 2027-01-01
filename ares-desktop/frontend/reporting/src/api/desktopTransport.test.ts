/**
 * H-218 C-G1-14 (SG1-F): Im Desktop-Fenster laeuft jede Anfrage ueber die
 * gepruefte Main-Prozess-Bruecke; der Renderer setzt keinen Token und erreicht
 * kein fremdes Ziel.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';

import { installDesktopTransport } from './desktopTransport';
import { fetchMandate } from './mandate';

const originalFetch = window.fetch;

afterEach(() => {
  window.fetch = originalFetch;
  delete (window as { aresReporting?: unknown }).aresReporting;
});

function bridgeReturning(status: number, body: unknown) {
  const request = vi.fn().mockResolvedValue({
    status,
    statusText: 'OK',
    headers: { 'content-type': 'application/json' },
    bodyBase64: btoa(JSON.stringify(body)),
  });
  (window as { aresReporting?: unknown }).aresReporting = { request };
  return request;
}

describe('installDesktopTransport', () => {
  it('ohne Bruecke bleibt fetch unveraendert', () => {
    expect(installDesktopTransport()).toBe(false);
    expect(window.fetch).toBe(originalFetch);
  });

  it('API-Module laufen ueber die Bruecke, ohne Authorization-Header', async () => {
    const request = bridgeReturning(200, { id: 'm1' });
    expect(installDesktopTransport()).toBe(true);
    const mandate = await fetchMandate('m1');
    expect(mandate).toEqual({ id: 'm1' });
    expect(request).toHaveBeenCalledTimes(1);
    const sent = request.mock.calls[0][0] as { method: string; path: string; headers: Record<string, string> };
    expect(sent.method).toBe('GET');
    expect(sent.path).toBe('/mandates/m1');
    expect(Object.keys(sent.headers).map((k) => k.toLowerCase())).not.toContain('authorization');
  });

  it('fremde Ziele werden verweigert, ohne die Bruecke zu fragen', async () => {
    const request = bridgeReturning(200, {});
    installDesktopTransport();
    await expect(window.fetch('https://evil.test/steal')).rejects.toThrow(TypeError);
    expect(request).not.toHaveBeenCalled();
  });

  it('abgelehnte Bruecken-Anfrage wird zum Netzwerkfehler, 204 ohne Inhalt', async () => {
    (window as { aresReporting?: unknown }).aresReporting = {
      request: vi.fn().mockResolvedValueOnce({ status: 0, statusText: 'REPORTING_PATH_REJECTED' })
        .mockResolvedValueOnce({ status: 204, headers: {}, bodyBase64: '' }),
    };
    installDesktopTransport();
    await expect(window.fetch('/users')).rejects.toThrow(/REPORTING_PATH_REJECTED/);
    const empty = await window.fetch('/wealth-inflows/i1', { method: 'DELETE' });
    expect(empty.status).toBe(204);
  });
});
