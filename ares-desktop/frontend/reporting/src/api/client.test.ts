/**
 * H-218 C-G1-14 (SG1-F): Token-Quellen der Reporting-App.
 *
 * Erlaubt sind nur noch:
 *  1. der von der Hauptapp per BroadcastChannel erhaltene Speicher-Token (Browser-Betrieb);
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

describe('session — Handoff ueber den origin-gebundenen BroadcastChannel', () => {
  class FakeChannel {
    static instances: FakeChannel[] = [];
    static reply: ((channel: FakeChannel) => void) | null = null;
    onmessage: ((event: MessageEvent) => void) | null = null;
    posted: unknown[] = [];
    closed = false;
    constructor(public readonly name: string) {
      FakeChannel.instances.push(this);
    }
    postMessage(data: unknown) {
      this.posted.push(data);
      FakeChannel.reply?.(this);
    }
    close() {
      this.closed = true;
    }
    deliver(data: unknown) {
      this.onmessage?.(new MessageEvent('message', { data }));
    }
  }

  beforeEach(() => {
    reset();
    FakeChannel.instances = [];
    FakeChannel.reply = null;
    vi.stubGlobal('BroadcastChannel', FakeChannel);
    window.name = 'ares-subapp-abc123';
  });
  afterEach(() => {
    reset();
    vi.unstubAllGlobals();
    window.name = '';
  });

  it('ohne Einmalwert der Hauptapp im Fensternamen wird nicht gefragt', async () => {
    window.name = 'irgendein-fenster';
    expect(await sessionToken()).toBeNull();
    expect(FakeChannel.instances).toHaveLength(0);
  });

  it('Antwort der Hauptapp wird nur im Speicher gehalten, Kanal danach geschlossen', async () => {
    FakeChannel.reply = (channel) => channel.deliver({ type: 'ares-subapp-token', nonce: 'abc123', token: 'main-jwt' });
    expect(await sessionToken()).toBe('main-jwt');
    const [channel] = FakeChannel.instances;
    expect(channel.name).toBe('ares-subapp-handoff');
    expect(channel.posted).toEqual([{ type: 'ares-subapp-token-request', nonce: 'abc123' }]);
    expect(window.name).toBe(''); // Einmalwert verbraucht
    expect(channel.closed).toBe(true);
    expect(window.sessionStorage.getItem(STORAGE_KEY)).toBeNull();
    expect(window.localStorage.getItem(STORAGE_KEY)).toBeNull();
    expect(await sessionToken()).toBe('main-jwt'); // aus dem Speicher, keine zweite Anfrage
    expect(FakeChannel.instances).toHaveLength(1);
  });

  it('ohne Antwort (kein Klick in der Hauptapp) bleibt es nach Ablauf bei null', async () => {
    vi.useFakeTimers();
    try {
      const pending = sessionToken();
      vi.advanceTimersByTime(6000);
      expect(await pending).toBeNull();
      expect(FakeChannel.instances[0].closed).toBe(true);
    } finally {
      vi.useRealTimers();
    }
  });

  it('fremde Nachrichtentypen und fremde Einmalwerte werden ignoriert', async () => {
    vi.useFakeTimers();
    try {
      FakeChannel.reply = (channel) => {
        channel.deliver({ type: 'etwas-anderes', nonce: 'abc123', token: 'x' });
        channel.deliver({ type: 'ares-subapp-token', nonce: 'anderer-tab', token: 'y' });
      };
      const pending = sessionToken();
      vi.advanceTimersByTime(6000);
      expect(await pending).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it('im Desktop-Fenster (aresReporting) wird kein Token erbeten', async () => {
    (window as { aresReporting?: unknown }).aresReporting = { request: vi.fn() };
    try {
      expect(await sessionToken()).toBeNull();
      expect(FakeChannel.instances).toHaveLength(0);
    } finally {
      delete (window as { aresReporting?: unknown }).aresReporting;
    }
  });
});
