// The sign-up "enter the code" step survives a reload. Mobile Safari discards background tabs
// while the user fetches the code from their mail, so the step cannot live only in memory.
// Only the email and a timestamp are kept, never the password.
const KEY = 'aliasfox.signup.verify';
export const VERIFY_TTL_MS = 30 * 60_000;

export function saveVerify(email: string): void {
  try {
    sessionStorage.setItem(KEY, JSON.stringify({ email, ts: Date.now() }));
  } catch {
    /* storage unavailable: the in-memory step still works */
  }
}

export function clearVerify(): void {
  try {
    sessionStorage.removeItem(KEY);
  } catch {
    /* ignore */
  }
}

/** The email whose code step was open before a reload, or null when none or too old. */
export function loadVerify(): string | null {
  try {
    const v: unknown = JSON.parse(sessionStorage.getItem(KEY) ?? 'null');
    const e = v as { email?: unknown; ts?: unknown } | null;
    const age = typeof e?.ts === 'number' ? Date.now() - e.ts : -1;
    if (typeof e?.email === 'string' && e.email !== '' && age >= 0 && age < VERIFY_TTL_MS) return e.email;
    if (v) clearVerify();
    return null;
  } catch {
    return null;
  }
}
