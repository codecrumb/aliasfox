import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/svelte';

const h = vi.hoisted(() => ({ oauthClient: vi.fn(), oauthApprove: vi.fn() }));
vi.mock('../src/lib/api', async (orig) => ({
  ...(await orig<typeof import('../src/lib/api')>()),
  api: { oauthClient: h.oauthClient, oauthApprove: h.oauthApprove }
}));

import { ApiError } from '../src/lib/api';
import { PENDING_TTL_MS, loadPending, parseGrantRequest, savePending, type GrantRequest } from '../src/lib/oauth';
import ConsentDialog from '../src/components/ConsentDialog.svelte';

const Q = 'client_id=cid&redirect_uri=https%3A%2F%2Fapp.example%2Fcb&code_challenge=ch&code_challenge_method=S256&response_type=code';
const at = (pathname: string, search: string) => ({ pathname, search });

describe('parseGrantRequest', () => {
  const without = (k: string) => Q.split('&').filter((p) => !p.startsWith(`${k}=`)).join('&');
  it.each([
    ['wrong path', '/login', Q],
    ['response_type=token', '/oauth/authorize', Q.replace('response_type=code', 'response_type=token')],
    ['missing method', '/oauth/authorize', without('code_challenge_method')],
    ['missing client_id', '/oauth/authorize', without('client_id')],
    ['missing redirect_uri', '/oauth/authorize', without('redirect_uri')],
    ['missing code_challenge', '/oauth/authorize', without('code_challenge')]
  ])('is null for %s', (_n, path, q) => {
    expect(parseGrantRequest(at(path, `?${q}`))).toBeNull();
  });
  it('reads a full query, keeping a state with %26 intact', () => {
    expect(parseGrantRequest(at('/oauth/authorize', `?${Q}&state=a%26b%3Dc&scope=x`))).toEqual({
      clientId: 'cid', redirectUri: 'https://app.example/cb', state: 'a&b=c', challenge: 'ch', method: 'S256', resource: null
    });
  });
});

describe('pending storage', () => {
  const r: GrantRequest = { clientId: 'c', redirectUri: 'https://x/cb', state: null, challenge: 'ch', method: 'S256', resource: null };
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });
  it('round trips and clears', () => {
    savePending(r);
    expect(loadPending()).toEqual(r);
    savePending(null);
    expect(loadPending()).toBeNull();
  });
  it('ignores and clears an entry older than the TTL', () => {
    vi.useFakeTimers();
    savePending(r);
    vi.advanceTimersByTime(PENDING_TTL_MS - 1);
    expect(loadPending()).toEqual(r);
    vi.advanceTimersByTime(2);
    expect(loadPending()).toBeNull();
    expect(sessionStorage.length).toBe(0);
  });
  it('survives sessionStorage throwing', () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new Error('no'); });
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('no'); });
    expect(() => savePending(r)).not.toThrow();
    expect(loadPending()).toBeNull();
  });
});

describe('ConsentDialog', () => {
  const req: GrantRequest = { clientId: 'cid', redirectUri: 'https://app.example/cb', state: 'st', challenge: 'ch', method: 'S256', resource: null };
  let assign: ReturnType<typeof vi.fn>;
  beforeEach(() => {
    h.oauthClient.mockReset().mockResolvedValue({ name: 'Claude', redirect_host: 'app.example' });
    h.oauthApprove.mockReset().mockResolvedValue({ redirect: 'https://app.example/cb?code=z&state=st' });
    assign = vi.fn();
    vi.stubGlobal('location', { ...window.location, assign });
  });
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });
  const mount = (onDone = vi.fn()) => (render(ConsentDialog, { request: req, onDone }), onDone);

  it('shows the client and host, defaults to Assistant, and Allow navigates to the redirect', async () => {
    mount();
    expect(await screen.findByText(/Claude wants to connect/)).toBeInTheDocument();
    expect(screen.getByText('app.example')).toBeInTheDocument();
    expect((screen.getByRole('radio', { name: 'Assistant (MCP)' }) as HTMLInputElement).checked).toBe(true);
    await fireEvent.click(screen.getByRole('button', { name: 'Allow' }));
    await waitFor(() => expect(assign).toHaveBeenCalledWith('https://app.example/cb?code=z&state=st'));
    expect(h.oauthApprove).toHaveBeenCalledWith({
      client_id: 'cid', redirect_uri: 'https://app.example/cb', state: 'st', code_challenge: 'ch',
      code_challenge_method: 'S256', preset: 'assistant', decision: 'allow', resource: null
    });
  });

  it('Deny posts decision deny', async () => {
    mount();
    await fireEvent.click(await screen.findByRole('button', { name: 'Deny' }));
    await waitFor(() => expect(assign).toHaveBeenCalled());
    expect(h.oauthApprove.mock.calls[0]![0]).toMatchObject({ decision: 'deny' });
  });

  it('Full access shows the warning and is sent as the preset', async () => {
    mount();
    expect(screen.queryByText(/permanently delete/)).toBeNull();
    await fireEvent.click(await screen.findByRole('radio', { name: 'Full access' }));
    expect(screen.getByText(/permanently delete/)).toBeInTheDocument();
    await fireEvent.click(screen.getByRole('button', { name: 'Allow' }));
    await waitFor(() => expect(h.oauthApprove.mock.calls[0]![0]).toMatchObject({ preset: 'full' }));
  });

  it('an invalid client shows the error, no Allow, and Close does not navigate', async () => {
    h.oauthClient.mockRejectedValue(new ApiError(400, 'invalid_client'));
    const onDone = mount();
    expect(await screen.findByRole('alert')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Allow' })).toBeNull();
    await fireEvent.click(screen.getByRole('button', { name: 'Close' }));
    expect(onDone).toHaveBeenCalled();
    expect(assign).not.toHaveBeenCalled();
  });

  it('an invalid client: Close makes no approve call', async () => {
    h.oauthClient.mockRejectedValue(new ApiError(400, 'invalid_client'));
    mount();
    await fireEvent.click(await screen.findByRole('button', { name: 'Close' }));
    expect(h.oauthApprove).not.toHaveBeenCalled();
  });

  it('Escape on a valid request denies and navigates to the server redirect', async () => {
    const onDone = mount();
    await screen.findByText(/Claude wants to connect/);
    await fireEvent.keyDown(document.activeElement ?? document.body, { key: 'Escape' });
    await waitFor(() => expect(assign).toHaveBeenCalledWith('https://app.example/cb?code=z&state=st'));
    expect(h.oauthApprove.mock.calls[0]![0]).toMatchObject({ decision: 'deny', preset: 'assistant' });
    expect(onDone).not.toHaveBeenCalled();
  });

  it('Escape falls back to closing when the deny call fails', async () => {
    h.oauthApprove.mockRejectedValue(new Error('net'));
    const onDone = mount();
    await screen.findByText(/Claude wants to connect/);
    await fireEvent.keyDown(document.activeElement ?? document.body, { key: 'Escape' });
    await waitFor(() => expect(onDone).toHaveBeenCalled());
    expect(assign).not.toHaveBeenCalled();
  });
});
