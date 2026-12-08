import { beforeEach, describe, expect, it, vi } from 'vitest';
import { get } from 'svelte/store';
import { ApiError, api } from '../src/lib/api';
import { neonAuth } from '../src/lib/neonAuth';
import { sessionStore } from '../src/lib/session';

const order: string[] = [];

beforeEach(async () => {
  order.length = 0;
  vi.restoreAllMocks();
  vi.spyOn(api, 'session').mockResolvedValue({ cache_key: 'k', mode: 'multi', auth_enabled: true } as never);
  vi.spyOn(api, 'status').mockResolvedValue({ connected: true } as never);
  vi.spyOn(neonAuth, 'signOut').mockResolvedValue(undefined);
  vi.spyOn(neonAuth, 'revokeSessions').mockImplementation(async () => void order.push('neon'));
  vi.spyOn(api, 'logoutAll').mockImplementation(async () => {
    order.push('server');
    return { ok: true };
  });
  await sessionStore.boot();
});

describe('log out of all devices', () => {
  it('ends Neon sessions, then AliasFox ones, then shows the login screen', async () => {
    await expect(sessionStore.logoutAll()).resolves.toBe(true);
    expect(order).toEqual(['neon', 'server']);
    expect(get(sessionStore).state).toBe('login');
  });

  it('reports when Neon did not confirm, and still ends AliasFox sessions', async () => {
    vi.mocked(neonAuth.revokeSessions).mockRejectedValue(new Error('no'));
    await expect(sessionStore.logoutAll()).resolves.toBe(false);
    expect(order).toEqual(['server']);
  });

  it('stays signed in when the server refuses', async () => {
    vi.mocked(api.logoutAll).mockRejectedValue(new ApiError(500, 'internal_error'));
    await expect(sessionStore.logoutAll()).rejects.toThrow();
    expect(get(sessionStore).state).toBe('ready');
  });
});
