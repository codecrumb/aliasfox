import json
import secrets
from dataclasses import asdict, dataclass, field
from typing import NamedTuple

from sqlalchemy import Engine, delete, func, select, update
from sqlalchemy.orm import Session, sessionmaker

from aliasfox.crypto import DecryptionError, decrypt, encrypt
from aliasfox.db import AppleSessionRow, User
from aliasfox.keys import KeyRing


class SessionUnreadable(Exception):
    """The stored session cannot be decrypted or parsed (rotated key, corruption,
    missing user or wrapped key).
    Fixed message: never carries blob or key material."""

    def __init__(self) -> None:
        super().__init__("stored session is unreadable; reconnect")


MAX_ACCOUNTS = 5


class Ref(NamedTuple):
    """One Apple account of one user."""

    user_id: int
    account_id: int = 1


def ref(who: "int | Ref") -> Ref:
    """A bare user id means that user's first account."""
    return who if isinstance(who, Ref) else Ref(who)


@dataclass
class AppleSessionState:
    cookies: dict[str, str] = field(repr=False)
    webservices_url: str
    dsid: str | None = None
    # Whether Apple reported Hide My Email as available (iCloud+) when this
    # session was last validated. None means Apple did not say.
    hme_available: bool | None = None
    extra: dict = field(default_factory=dict, repr=False)


class SessionStore:
    """Apple session blobs, each encrypted under its user's own data key.

    The data key is unwrapped from `users.wrapped_key` on every operation and is
    never cached. The blob's AAD is the user id, so a blob copied into another
    user's row fails to decrypt even before the key mismatch.
    """

    def __init__(self, engine: Engine, keyring: KeyRing) -> None:
        self._keyring = keyring
        self._sessions = sessionmaker(engine, expire_on_commit=False)

    @staticmethod
    def _aad(who: Ref) -> bytes:
        # Account 1 keeps the pre-multi-account AAD, so old blobs still decrypt.
        if who.account_id == 1:
            return str(who.user_id).encode()
        return f"{who.user_id}:{who.account_id}".encode()

    def _data_key(self, s: Session, user_id: int) -> bytes:
        """Missing user, missing wrapped key or unwrap failure: SessionUnreadable."""
        wrapped = s.scalar(select(User.wrapped_key).where(User.id == user_id))
        if wrapped is None:
            raise SessionUnreadable()
        try:
            return self._keyring.unwrap(user_id, wrapped)
        except DecryptionError:
            raise SessionUnreadable() from None

    def save(self, who: "int | Ref", state: AppleSessionState) -> None:
        who = ref(who)
        plaintext = json.dumps(asdict(state)).encode()
        with self._sessions.begin() as s:
            blob = encrypt(self._data_key(s, who.user_id), plaintext, aad=self._aad(who))
            row = s.get(AppleSessionRow, tuple(who))
            if row is None:
                count = s.scalar(
                    select(func.count()).select_from(AppleSessionRow)
                    .where(AppleSessionRow.user_id == who.user_id)
                )
                s.add(AppleSessionRow(
                    user_id=who.user_id, account_id=who.account_id,
                    name=f"Account {count + 1}", blob=blob,
                ))
            else:
                row.blob = blob

    def load(self, who: "int | Ref") -> AppleSessionState | None:
        who = ref(who)
        with self._sessions() as s:
            blob = s.scalar(
                select(AppleSessionRow.blob).where(
                    AppleSessionRow.user_id == who.user_id,
                    AppleSessionRow.account_id == who.account_id,
                )
            )
            if blob is None:
                return None
            key = self._data_key(s, who.user_id)
        try:
            data = json.loads(decrypt(key, blob, aad=self._aad(who)))
            return AppleSessionState(**data)
        except (DecryptionError, ValueError, TypeError, KeyError):
            raise SessionUnreadable() from None

    def accounts(self, user_id: int) -> list[tuple[int, str]]:
        """(account_id, name), oldest first. Reads no secrets."""
        with self._sessions() as s:
            rows = s.execute(
                select(AppleSessionRow.account_id, AppleSessionRow.name)
                .where(AppleSessionRow.user_id == user_id)
                .order_by(AppleSessionRow.created_at, AppleSessionRow.account_id)
            )
            return [(r.account_id, r.name) for r in rows]

    def new_account_id(self, user_id: int) -> int:
        taken = {a for a, _ in self.accounts(user_id)}
        if not taken:
            return 1
        while (candidate := secrets.randbelow(2**31 - 2) + 2) in taken:
            pass
        return candidate

    def rename(self, who: Ref, name: str) -> bool:
        with self._sessions.begin() as s:
            row = s.get(AppleSessionRow, tuple(who))
            if row is None:
                return False
            row.name = name
            return True

    def rekey(self, user_id: int) -> None:
        """Give an EXISTING user a new data key and delete their Apple sessions
        (which no key we hold can read any more), in one transaction. Raises
        SessionUnreadable, changing nothing, if the user does not exist."""
        with self._sessions.begin() as s:
            _, wrapped = self._keyring.new_wrapped(user_id)
            if not s.execute(
                update(User).where(User.id == user_id).values(wrapped_key=wrapped)
            ).rowcount:
                raise SessionUnreadable()
            s.execute(delete(AppleSessionRow).where(AppleSessionRow.user_id == user_id))

    def delete(self, who: "int | Ref") -> None:
        with self._sessions.begin() as s:
            row = s.get(AppleSessionRow, tuple(ref(who)))
            if row is not None:
                s.delete(row)
