// Which Apple account this tab is on. Held in memory so another tab switching cannot move this one;
// localStorage only restores the choice on the next load.
const KEY = 'aliasfox.account';

function read(): number | null {
  try {
    const n = Number(localStorage.getItem(KEY));
    return Number.isInteger(n) && n > 0 ? n : null;
  } catch {
    return null;
  }
}

let id: number | null = read();

export const selectedAccount = (): number | null => id;

export function selectAccount(next: number | null): void {
  id = next;
  try {
    if (next === null) localStorage.removeItem(KEY);
    else localStorage.setItem(KEY, String(next));
  } catch {
    /* private mode: the choice lasts for this visit */
  }
}
