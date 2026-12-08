"""Per-user serialized, cached access to Hide My Email.

Each operation takes the user's lock, loads the stored session, builds a fresh
blocking client and runs it in the threadpool. Rotated cookies are persisted
best-effort; aliases are cached in memory only.
"""

import asyncio
import logging
import threading
import time
from collections.abc import Callable
from typing import Any

from starlette.concurrency import run_in_threadpool

from aliasfox.apple.connect import InvalidCookie, validate_state
from aliasfox.apple.hme import Alias, HmeClient, HmeError, SessionExpired
from aliasfox.sessions import (
    MAX_ACCOUNTS,
    AppleSessionState,
    Ref,
    SessionStore,
    SessionUnreadable,
    ref,
)

log = logging.getLogger(__name__)

# Apple's "slow down" reply for alias creation. A failed create with this code
# is a quota problem, not a subscription problem, so it never triggers a
# subscription re-check.
RATE_LIMIT_CODES = frozenset({"-41015"})


class NotConnected(Exception):
    """The user has no stored Apple session."""


class HmeUnavailable(Exception):
    """The Apple account has no active Hide My Email entitlement (no iCloud+)."""


class AccountDeleted(Exception):
    """The user's account was deleted after the caller captured its account generation."""


class AccountNotFound(Exception):
    """The user has no Apple account with that id."""


class WrongAppleAccount(Exception):
    """A reconnect signed in to a different Apple account than the one chosen."""


class TooManyAccounts(Exception):
    pass


Who = int | Ref  # a bare user id means that user's first account


class AliasService:
    def __init__(
        self,
        store: SessionStore,
        *,
        client_factory: Callable[..., HmeClient] = HmeClient,
        ttl_seconds: float = 60,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._store = store
        self._factory = client_factory
        self._ttl = ttl_seconds
        self._clock = clock
        self._locks: dict[Ref, asyncio.Lock] = {}
        # Serializes add/reconnect per user, so the cap and the dsid match hold.
        self._connect_locks: dict[int, asyncio.Lock] = {}
        self._cache: dict[Ref, tuple[float, list[Alias]]] = {}
        # Bumped by replace_session/disconnect. A client built earlier must not
        # write its rotated cookies over a newer session (or resurrect a deleted
        # one); the check and the write share _write_lock so they are atomic.
        self._gen: dict[Ref, int] = {}
        # Bumped only by purge (account deletion), never by disconnect: a connect
        # that began before the account was deleted must not store its Apple
        # session under a new user that reuses the id. Entries are never popped.
        self._account_gen: dict[int, int] = {}
        self._write_lock = threading.Lock()

    def _lock(self, who: Who) -> asyncio.Lock:
        who = ref(who)
        lock = self._locks.get(who)
        if lock is None:
            lock = self._locks[who] = asyncio.Lock()
        return lock

    def _persist(self, who: Who) -> Callable[[AppleSessionState], None]:
        who = ref(who)
        generation = self._gen.get(who, 0)

        def persist(state: AppleSessionState) -> None:
            try:
                with self._write_lock:
                    if self._gen.get(who, 0) != generation:
                        return  # session replaced or disconnected since this client was built
                    self._store.save(who, state)
            except Exception as exc:  # never mask the Apple result
                log.warning("failed to persist session: %s", type(exc).__name__)

        return persist

    def _fresh(self, who: Who) -> list[Alias] | None:
        who = ref(who)
        hit = self._cache.get(who)
        if hit and self._clock() - hit[0] < self._ttl:
            return list(hit[1])
        return None

    async def is_connected(self, who: Who) -> bool:
        who = ref(who)
        return await run_in_threadpool(self._store.load, who) is not None

    async def availability(self, who: Who) -> bool | None:
        """The Hide My Email entitlement Apple last reported, or None if unknown."""
        who = ref(who)
        state = await run_in_threadpool(self._store.load, who)
        if state is None:
            raise NotConnected(who)
        return state.hme_available

    async def recheck(self, who: Who) -> bool | None:
        """Validate the stored session against Apple and persist what it says now.

        This is how a subscription that lapsed (or was renewed) is noticed without
        reconnecting. Apple can rotate cookies here too, so the new state is saved.
        Raises SessionExpired when Apple rejects the cookie."""
        who = ref(who)
        async with self._lock(who):
            state = await run_in_threadpool(self._store.load, who)
            if state is None:
                raise NotConnected(who)
            fresh = await self._recheck_locked(who, state)
            return fresh.hme_available

    async def _recheck_locked(
        self, who: Who, state: AppleSessionState
    ) -> AppleSessionState:
        """Caller holds the account's lock. Validate and persist a replaced session."""
        who = ref(who)
        try:
            url, dsid, available = await run_in_threadpool(validate_state, state)
        except InvalidCookie:
            raise SessionExpired(401, "session expired") from None
        fresh = AppleSessionState(
            cookies=state.cookies,
            webservices_url=url or "",
            dsid=dsid or state.dsid,
            hme_available=available,
            extra=state.extra,
        )
        await self._save_replacing(who, fresh)
        return fresh

    async def _create(self, who: Who, call: Callable[[HmeClient], Any]) -> Any:
        """Create an alias under the user's lock.

        A flagged-unavailable account gets one live check first, so a renewed
        subscription is not blocked by a stale flag. A failed create triggers one
        more check: a lapsed subscription then becomes a clear `hme_unavailable`
        instead of a generic Apple error."""
        who = ref(who)
        async with self._lock(who):
            state = await run_in_threadpool(self._store.load, who)
            if state is None:
                raise NotConnected(who)
            if state.hme_available is False:
                state = await self._recheck_locked(who, state)
                if state.hme_available is False:
                    raise HmeUnavailable(who)
            try:
                return await self._run_locked(who, call, state=state)
            except SessionExpired:
                raise
            except HmeError as exc:
                if str(exc.code) in RATE_LIMIT_CODES:
                    raise
                try:
                    fresh = await self._recheck_locked(who, state)
                except Exception:
                    raise exc from None
                if fresh.hme_available is False:
                    raise HmeUnavailable(who) from None
                raise

    async def _run(self, who: Who, call: Callable[[HmeClient], Any]) -> Any:
        """Run `call(client)` under the user's lock; caller holds no lock."""
        who = ref(who)
        async with self._lock(who):
            return await self._run_locked(who, call)

    async def _run_locked(
        self,
        who: Who,
        call: Callable[[HmeClient], Any],
        *,
        state: AppleSessionState | None = None,
    ) -> Any:
        who = ref(who)
        if state is None:
            state = await run_in_threadpool(self._store.load, who)
        if state is None:
            raise NotConnected(who)
        if not state.webservices_url:
            # The account validated but Apple returned no Hide My Email service.
            raise HmeUnavailable(who)
        client = self._factory(state, on_state_change=self._persist(who))

        def work() -> Any:
            try:
                return call(client)
            finally:
                try:
                    client.close()
                except Exception as exc:  # never mask the Apple result/error
                    log.warning("failed to close client: %s", type(exc).__name__)

        return await run_in_threadpool(work)

    def evict_expired(self) -> int:
        """Drop cached alias lists older than the TTL; returns how many. Runs
        on the event loop (no await), so no coroutine sees a half-done sweep."""
        now = self._clock()
        expired = [u for u, (at, _) in self._cache.items() if now - at >= self._ttl]
        for who in expired:
            self._cache.pop(who, None)
        return len(expired)

    async def forget(self, user_id: int) -> None:
        """Drop the cached alias lists of every account the user has (logout)."""
        for who in [r for r in {*self._cache, *self._locks} if r.user_id == user_id]:
            async with self._lock(who):
                self._cache.pop(who, None)

    def account_generation(self, user_id: int) -> int:
        """Capture before calling Apple; pass to replace_session as expected_account_gen."""
        return self._account_gen.get(user_id, 0)

    async def purge(self, user_id: int) -> None:
        """Account deletion: invalidate every connect that captured an earlier
        account generation. Call before disconnect and UserDirectory.delete."""
        with self._write_lock:
            self._account_gen[user_id] = self._account_gen.get(user_id, 0) + 1

    async def accounts(self, user_id: int) -> list[tuple[int, str]]:
        return await run_in_threadpool(self._store.accounts, user_id)

    async def connect(
        self,
        user_id: int,
        state: AppleSessionState,
        *,
        target: int | None = None,
        expected_account_gen: int | None = None,
    ) -> int:
        """Reconnect `target`, or add an account (an already connected Apple
        account is updated instead). Returns the account id."""
        lock = self._connect_locks.setdefault(user_id, asyncio.Lock())
        async with lock:
            existing = [a for a, _ in await self.accounts(user_id)]

            async def dsid_of(account_id: int) -> str | None:
                try:
                    old = await run_in_threadpool(self._store.load, Ref(user_id, account_id))
                except SessionUnreadable:
                    return None
                return None if old is None else old.dsid

            if target is not None:
                if target not in existing:
                    raise AccountNotFound(target)
                old = await dsid_of(target)
                if old and state.dsid and old != state.dsid:
                    raise WrongAppleAccount(target)
            else:
                readable = False
                for account_id in existing:
                    try:
                        old = await run_in_threadpool(self._store.load, Ref(user_id, account_id))
                    except SessionUnreadable:
                        continue
                    readable = True
                    if old is not None and state.dsid and old.dsid == state.dsid:
                        target = account_id
                        break
                if existing and not readable:
                    target = existing[0]  # nothing can be read (secret rotated): replace, don't add
                if target is None:
                    if len(existing) >= MAX_ACCOUNTS:
                        raise TooManyAccounts(user_id)
                    target = await run_in_threadpool(self._store.new_account_id, user_id)
            await self.replace_session(
                Ref(user_id, target), state, expected_account_gen=expected_account_gen
            )
            return target

    async def disconnect_all(self, user_id: int) -> None:
        """Account deletion: drop every Apple account and its in-memory state."""
        stored = {Ref(user_id, a) for a, _ in await self.accounts(user_id)}
        for who in stored | {r for r in self._locks if r.user_id == user_id} | {Ref(user_id)}:
            await self.disconnect(who)

    async def replace_session(
        self,
        who: Who,
        state: AppleSessionState,
        *,
        expected_account_gen: int | None = None,
    ) -> None:
        """Store a freshly connected session (the only writer besides rotation).

        If the user's stored data key cannot be unwrapped (secret rotated), the
        user is re-keyed first. Raises AccountDeleted if `expected_account_gen`
        no longer matches, SessionUnreadable if the user does not exist."""
        who = ref(who)
        async with self._lock(who):
            await self._save_replacing(
                who, state, expected_account_gen=expected_account_gen
            )

    async def _save_replacing(
        self,
        who: Who,
        state: AppleSessionState,
        *,
        expected_account_gen: int | None = None,
    ) -> None:
        """Caller holds the account's lock (connect and recheck both use this)."""
        who = ref(who)

        def write() -> None:
            with self._write_lock:
                if (
                    expected_account_gen is not None
                    and self._account_gen.get(who.user_id, 0) != expected_account_gen
                ):
                    raise AccountDeleted(who.user_id)
                self._gen[who] = self._gen.get(who, 0) + 1
                try:
                    self._store.save(who, state)
                except SessionUnreadable as exc:
                    # The user's data key no longer unwraps (ALIASFOX_SECRET_KEY
                    # changed): re-key and drop the unreadable session, then save
                    # once more. rekey raises for a user that no longer exists.
                    log.warning("unreadable data key on save, re-keying: %s", type(exc).__name__)
                    self._store.rekey(who.user_id)
                    self._store.save(who, state)

        await run_in_threadpool(write)
        self._cache.pop(who, None)

    async def disconnect(self, who: Who) -> None:
        who = ref(who)

        def delete() -> None:
            with self._write_lock:
                self._gen[who] = self._gen.get(who, 0) + 1
                self._store.delete(who)

        async with self._lock(who):
            await run_in_threadpool(delete)
            self._cache.pop(who, None)

    async def _mutate(self, who: Who, call: Callable[[HmeClient], Any]) -> Any:
        who = ref(who)
        result = await self._run(who, call)
        self._cache.pop(who, None)
        return result

    async def list_aliases(self, who: Who, *, refresh: bool = False) -> list[Alias]:
        who = ref(who)
        if not refresh and (cached := self._fresh(who)) is not None:
            return cached  # fast path: no lock, so a slow call cannot stall reads
        async with self._lock(who):
            if not refresh and (cached := self._fresh(who)) is not None:
                return cached
            aliases = await self._run_locked(who, lambda c: c.list())
            self._cache[who] = (self._clock(), list(aliases))
            return list(aliases)

    async def generate(self, who: Who) -> str:
        who = ref(who)
        return await self._create(who, lambda c: c.generate())

    async def reserve(self, who: Who, hme: str, label: str, note: str = "") -> Alias:
        who = ref(who)
        result = await self._create(who, lambda c: c.reserve(hme, label, note))
        self._cache.pop(who, None)
        return result

    async def update(
        self, who: Who, anonymous_id: str, label: str, note: str | None
    ) -> None:
        who = ref(who)
        await self._mutate(who, lambda c: c.update_metadata(anonymous_id, label, note))

    async def set_active(self, who: Who, anonymous_id: str, active: bool) -> None:
        who = ref(who)
        await self._mutate(who, lambda c: c.set_active(anonymous_id, active))

    async def delete(self, who: Who, anonymous_id: str) -> None:
        who = ref(who)
        await self._mutate(who, lambda c: c.delete(anonymous_id))

    async def forward_options(self, who: Who) -> tuple[list[str], str]:
        who = ref(who)
        return await self._run(who, lambda c: c.forward_options())

    async def set_forward_to(self, who: Who, address: str) -> None:
        who = ref(who)
        await self._mutate(who, lambda c: c.update_forward_to(address))
