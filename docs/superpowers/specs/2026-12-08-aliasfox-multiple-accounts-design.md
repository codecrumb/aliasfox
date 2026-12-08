# AliasFox multiple Apple accounts: design

Status: approved in outline by the owner, 2026-12-08.

## 1. Intent

One AliasFox user can connect several iCloud accounts and switch between them from the command panel or a
chip at the top right. One account is shown at a time; there is no merged list.

## 2. Data

- `apple_sessions` primary key becomes `(user_id, account_id)`, plus `name VARCHAR(40)` and `created_at`.
- Existing rows become `account_id = 1`. Their encryption AAD stays `str(user_id)`, so nothing is re-encrypted.
- A user with no accounts gets `account_id = 1` (seeding and old clients keep working; same as today's
  disconnect then connect). Every additional account gets a random id in [2, 2^31-1], AAD
  `"<user_id>:<account_id>"`, so a removed id is not handed to a different account. Disconnecting revokes the
  account's keys, so a reused id 1 never inherits them.
- `api_keys.account_id INTEGER NOT NULL DEFAULT 1`.
- At most 5 accounts per user.

## 3. Choosing the account

- Cookie routes read the header `X-AliasFox-Account: <id>`. The choice lives in the browser, per tab.
- Header present but not one of this user's accounts: 404 `account_not_found`. Never fall back.
- Header absent: the oldest account (keeps old clients and tabs working).
- Key routes (`/api/v1`, MCP, Bitwarden) use the key's own `account_id` and ignore the header.
- An OAuth grant is bound to the account selected on the consent screen, which names it.

## 4. Routes

- `GET /api/accounts` -> `[{id, name, hme_available}]`, oldest first.
- `PATCH /api/accounts/{id}` `{name}` renames.
- `DELETE /api/connect` disconnects the selected account and revokes the keys bound to it.
- Connect (`cookie`, `login`, `verify`) takes the header as the target:
  - no header: add an account. If its `dsid` matches a connected one, that one is updated instead.
  - header: reconnect that account. A different `dsid` is refused with 409 `wrong_apple_account`.
  - sixth account: 409 `too_many_accounts`.

## 5. Server state

Locks, the alias cache, session generations, the refresh throttle and pending 2FA targets are per
`(user_id, account_id)`. Create budgets and Apple sign-in limits stay per user, so more accounts do not
raise the limits. Deleting the AliasFox account removes every Apple account and key.

## 6. Web

- The selected id is kept in `localStorage` and sent on every request.
- Offline records are per account: account 1 keeps `aliases` and `queue`; others use `aliases:<id>` and
  `queue:<id>`. A queued change is only ever replayed against its own account.
- Switching drops the in-memory list, spare address and selection, then loads the other account. It is refused
  while a change is in flight or waiting to sync, so a bulk action or offline queue can never carry over, and
  logout can never silently drop another account's unsynced changes. Logout still wipes everything.
- `GET /api/status` returns `account_id`, so the client knows which account it is on before reading its cache.
- Chip at the top right (name of the current account), "Switch account" and "Add account" in the command
  panel. With one account the chip and "Switch account" are hidden; "Add Apple account" stays in the command
  panel (owner, 2026-12-08).
- The user types the name; default "Account N". The Apple ID email is not stored.

## 7. Testing

Migration of an existing database; isolation between two accounts of one user and between users; header
validation; connect add/update/mismatch/cap; key binding and revocation on disconnect; per-account cache and
queue; switching while a request is in flight. Live check (owner): two real iCloud accounts.
