// The pending OAuth grant request. It lives in memory and sessionStorage because the sign-in,
// sign-up and email-code steps rewrite the URL.
export interface GrantRequest {
  clientId: string;
  redirectUri: string;
  state: string | null;
  challenge: string;
  method: string;
  resource: string | null;
}

const KEY = 'aliasfox.oauth.pending';

export function parseGrantRequest(loc: Pick<Location, 'pathname' | 'search'>): GrantRequest | null {
  if (loc.pathname !== '/oauth/authorize') return null;
  const q = new URLSearchParams(loc.search);
  const clientId = q.get('client_id');
  const redirectUri = q.get('redirect_uri');
  const challenge = q.get('code_challenge');
  const method = q.get('code_challenge_method');
  if (q.get('response_type') !== 'code' || !clientId || !redirectUri || !challenge || !method) return null;
  return { clientId, redirectUri, state: q.get('state'), challenge, method, resource: q.get('resource') };
}

export function savePending(r: GrantRequest | null): void {
  try {
    if (r) sessionStorage.setItem(KEY, JSON.stringify(r));
    else sessionStorage.removeItem(KEY);
  } catch {
    /* storage unavailable: the in-memory copy still works */
  }
}

export function loadPending(): GrantRequest | null {
  try {
    const v: unknown = JSON.parse(sessionStorage.getItem(KEY) ?? 'null');
    if (!v || typeof v !== 'object') return null;
    const r = v as Partial<GrantRequest>;
    const ok = [r.clientId, r.redirectUri, r.challenge, r.method].every((s) => typeof s === 'string' && s);
    return ok ? (r as GrantRequest) : null;
  } catch {
    return null;
  }
}
