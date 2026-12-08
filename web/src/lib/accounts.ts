import { writable } from 'svelte/store';
import { aliasStore } from './aliases';
import { api } from './api';
import { selectAccount, selectedAccount } from './selected';
import { sessionStore } from './session';
import { toasts } from './toasts';
import type { AppleAccount } from './types';

export const MAX_ACCOUNTS = 5;
export const accounts = writable<AppleAccount[]>([]);

/** Best effort: without the list there is simply no switcher. */
export async function loadAccounts(): Promise<void> {
  try {
    const res: unknown = await api.listAccounts();
    accounts.set(Array.isArray(res) ? (res as AppleAccount[]) : []);
  } catch {
    accounts.set([]);
  }
}

/** False (and says why) while leaving this account could lose or misdirect a change. */
export function canLeaveAccount(): boolean {
  if (!aliasStore.busy()) return true;
  toasts.push({ kind: 'error', text: 'Wait for your changes to finish syncing, then switch accounts.' });
  return false;
}

/** Shows another account. `null` lets the server pick the oldest one. */
export async function switchAccount(id: number | null): Promise<void> {
  if (id !== null && id === selectedAccount()) return;
  aliasStore.detach();
  for (const t of toastsNow()) if (t.action) toasts.dismiss(t.id); // an Undo belongs to the old account
  selectAccount(id);
  await sessionStore.restart();
}

function toastsNow(): { id: number; action?: unknown }[] {
  let now: { id: number; action?: unknown }[] = [];
  toasts.subscribe((t) => (now = t))();
  return now;
}

export async function renameAccount(id: number, name: string): Promise<void> {
  await api.renameAccount(id, name);
  await loadAccounts();
}
