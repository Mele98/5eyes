/**
 * H-219: Die Rolle kommt vom Backend-Endpunkt `/auth/me`. Vorher fragte der
 * Hook `/me` ab (gibt es im Backend nicht -> 404); `canEdit` blieb dadurch
 * immer false und kein Bearbeiten-Knopf im Bericht war je sichtbar.
 */
import { renderHook, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { useUserRole } from './useUserRole';

afterEach(() => {
  vi.unstubAllGlobals();
});

function stubFetch(role: string) {
  const calls: string[] = [];
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    calls.push(url);
    if (url !== '/auth/me') return new Response('{"detail":"Not Found"}', { status: 404 });
    return new Response(JSON.stringify({ id: 'u1', username: 'berater', full_name: 'B', role }), {
      status: 200,
      headers: { 'content-type': 'application/json' },
    });
  }));
  return calls;
}

describe('useUserRole', () => {
  it('fragt /auth/me ab und erlaubt Beratern das Bearbeiten', async () => {
    const calls = stubFetch('advisor');
    const { result } = renderHook(() => useUserRole());
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(calls).toEqual(['/auth/me']);
    expect(result.current.role).toBe('advisor');
    expect(result.current.canEdit).toBe(true);
  });

  it('readonly sieht keinen Bearbeiten-Knopf', async () => {
    stubFetch('readonly');
    const { result } = renderHook(() => useUserRole());
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.canEdit).toBe(false);
  });
});
