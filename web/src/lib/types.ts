export interface Alias {
  anonymous_id: string;
  hme: string;
  label: string | null;
  note: string | null;
  is_active: boolean;
  forward_to: string | null;
  origin: string | null;
  domain: string | null;
  created_ms: number | null;
  origin_app_name: string | null;
  app_bundle_id: string | null;
}

export interface ApiKey {
  account_id?: number;
  id: number;
  name: string;
  preset: string | null;
  scopes: string[];
  prefix: string;
  created_at: string;
  last_used_at: string | null;
  expires_at: string | null;
}
export type CreatedApiKey = ApiKey & { key: string };

export interface SessionInfo {
  cache_key: string;
  mode: string;
  auth_enabled: boolean;
}

export interface StatusInfo {
  account_id?: number;
  connected: boolean;
  mode: string;
  auth_enabled: boolean;
  reason?: string;
  /** null/undefined: Apple did not say. */
  hme_available?: boolean | null;
}

export type ConnectLoginResult = { status: 'ok'; account_id?: number } | { status: 'needs_2fa'; flow_id: string };

export type SessionState = 'loading' | 'login' | 'connect' | 'ready' | 'reconnect' | 'error';

export interface AppleAccount {
  id: number;
  name: string;
  hme_available: boolean | null;
}
