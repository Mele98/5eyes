/**
 * H-218 C-G1-14 (SG1-F): Token-Quellen der Reporting-App.
 *
 * Erlaubt sind nur noch:
 *  1. der vom Opener per postMessage erhaltene Speicher-Token (Browser-Betrieb);
 *  2. `VITE_ARES_TOKEN` im Dev-Build.
 * NICHT mehr: `window.desktop.getAuthToken` (das Desktop-Fenster hat keinen
 * Token, der Main-Prozess setzt die Anmeldung ein), `sessionStorage`,
 * `localStorage`, URL-Fragment.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { resolveAuthToken } from './client';
import { sessionToken, setSessionToken } from './session';

const STORAGE_KEY = 'ares.token';

function reset(): void {
  window.sessionStorage.clear();
  window.localStorage.clear();
  delete (window as { desktop?: unknown }).desktop;
  setSessionToken(null);
}

describe('resolveAuthToken — nur Speicher-Token oder Dev-Wert', () => {
  beforeEach(reset);
  afterEach(() => {
    reset();
    vi.unstubAllEnvs();
  });

  it('Speicher-Token wird verwendet', async () => {
    setSessionToken('jwt.header.payload');
    expect(await resolveAuthToken()).toBe('jwt.header.payload');
  });

  it('sessionStorage, localStorage und eine Desktop-Token-Bridge sind KEINE Quellen', async () => {
    window.sessionStorage.setItem(STORAGE_KEY, 'session-token');
    window.localStorage.setItem(STORAGE_KEY, 'local-token');
    (window as { desktop?: { getAuthToken: () => Promise<string> } }).desktop = {
      getAuthToken: vi.fn().mockResolvedValue('electron-token'),
    };
    expect(await resolveAuthToken()).toBeNull();
    expect((window as unknown as { desktop: { getAuthToken: ReturnType<typeof vi.fn> } }).desktop.getAuthToken).not.toHaveBeenCalled();
  });

  it('URL-Fragment mit token= wird ignoriert', async () => {
    window.history.replaceState(null, '', '/reporting/mandates/m1/report#token=abc');
    expect(await resolveAuthToken()).toBeNull();
    expect(window.sessionStorage.getItem(STORAGE_KEY)).toBeNull();
    window.history.replaceState(null, '', '/');
  });

  it('VITE_ARES_TOKEN als Dev-Default', async () => {
    vi.stubEnv('VITE_ARES_TOKEN', 'dev-env-token');
    expect(await resolveAuthToken()).toBe('dev-env-token');
  });
});

describe('session — Handoff vom Opener nur bei gleichem Origin', () => {
  beforeEach(reset);
  afterEach(() => {
    reset();
    Object.defineProperty(window, 'opener', { value: null, configurable: true });
  });

  function fakeOpener(reply: (post: (data: unknown, origin: string) => void) => void) {
    const opener = {
      postMessage: vi.fn((data: { type?: string }, origin: string) => {
        expect(data).toEqual({ type: 'ares-subapp-token-request' });
        expect(origin).toBe(window.location.origin);
        reply((payload, from) => {
          window.dispatchEvent(new MessageEvent('message', { data: payload, origin: from, source: opener as unknown as Window }));
        });
      }),
    };
    Object.defineProperty(window, 'opener', { value: opener, configurable: true });
    return opener;
  }

  it('Antwort des Openers mit gleichem Origin wird im Speicher gehalten', async () => {
    fakeOpener((send) => send({ type: 'ares-subapp-token', token: 'opener-jwt' }, window.location.origin));
    expect(await sessionToken()).toBe('opener-jwt');
    expect(window.sessionStorage.getItem(STORAGE_KEY)).toBeNull();
    expect(window.localStorage.getItem(STORAGE_KEY)).toBeNull();
  });

  it('Antwort von fremdem Origin wird verworfen', async () => {
    vi.useFakeTimers();
    try {
      fakeOpener((send) => send({ type: 'ares-subapp-token', token: 'evil' }, 'https://evil.test'));
      const pending = sessionToken();
      vi.advanceTimersByTime(6000);
      expect(await pending).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it('im Desktop-Fenster (aresReporting) wird kein Token erbeten', async () => {
    const opener = fakeOpener(() => undefined);
    (window as { aresReporting?: unknown }).aresReporting = { request: vi.fn() };
    try {
      expect(await sessionToken()).toBeNull();
      expect(opener.postMessage).not.toHaveBeenCalled();
    } finally {
      delete (window as { aresReporting?: unknown }).aresReporting;
    }
  });
});
