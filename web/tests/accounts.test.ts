import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cache } from '../src/lib/cache';
import { importCacheKey } from '../src/lib/crypto';
import { api } from '../src/lib/api';
import { selectAccount, selectedAccount } from '../src/lib/selected';
import * as queue from '../src/lib/queue';
import { alias } from './fakes';

const KEY = btoa(String.fromCharCode(...new Uint8Array(32).fill(5))).replace(/=+$/, '');

beforeEach(() => selectAccount(null));
afterEach(async () => {
  queue.reset();
  await cache.clear();
  vi.unstubAllGlobals();
});

describe('account header', () => {
  const sent = async (run: () => Promise<unknown>): Promise<string | undefined> => {
    const fetchMock = vi.fn(async (...args: [string, RequestInit]) => new Response(args.length ? '{}' : null));
    vi.stubGlobal('fetch', fetchMock);
    await run();
    return (fetchMock.mock.calls[0]![1].headers as Record<string, string>)['X-AliasFox-Account'];
  };

  it('is absent until an account is chosen', async () => {
    expect(await sent(() => api.listAliases())).toBeUndefined();
  });

  it('names the chosen account, and reconnects it', async () => {
    selectAccount(42);
    expect(await sent(() => api.listAliases())).toBe('42');
    expect(await sent(() => api.connectCookie('a=b'))).toBe('42');
  });

  it('is left off when adding an account', async () => {
    selectAccount(42);
    expect(await sent(() => api.connectCookie('a=b', true))).toBeUndefined();
    expect(await sent(() => api.connectVerify({ flow_id: 'f', code: '123456' }, true))).toBeUndefined();
    expect(selectedAccount()).toBe(42);
  });
});

describe('offline records', () => {
  it('are separate per account; account 1 keeps the original names', async () => {
    const key = await importCacheKey(KEY);
    await cache.save(key, [alias(1)]); // written before accounts existed
    await cache.save(key, [alias(2)], 7);
    await cache.saveQueue(key, ['q7'], 7);
    expect(await cache.load(key, 1)).toEqual([alias(1)]);
    expect(await cache.load(key, 7)).toEqual([alias(2)]);
    expect(await cache.loadQueue(key, 1)).toBeNull();
    await cache.remove(7);
    expect(await cache.load(key, 7)).toBeNull();
    expect(await cache.loadQueue(key, 7)).toBeNull();
    expect(await cache.load(key, 1)).toEqual([alias(1)]);
  });
});

describe('offline queue', () => {
  it('stops replaying once reset, so nothing is sent for the next account', async () => {
    const calls: string[] = [];
    vi.spyOn(api, 'setActive').mockImplementation(async (id: string) => {
      calls.push(id);
      queue.reset(); // the account is left while the first change is being sent
      return { ok: true };
    });
    queue.add({ kind: 'active', id: 'id-1', from: true, to: false });
    queue.add({ kind: 'active', id: 'id-2', from: true, to: false });
    await queue.flush([alias(1), alias(2)]);
    expect(calls).toEqual(['id-1']);
    vi.restoreAllMocks();
  });
});
