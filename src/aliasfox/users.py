"""The `users` table: identity (auth subject), wrapped data key, session epoch.

Also serves as the epochs store for auth (`get`/`bump`), replacing DbEpochs.
"""
import secrets
from datetime import datetime, timezone

from sqlalchemy import Engine, delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from aliasfox.crypto import DecryptionError
from aliasfox.db import DEFAULT_USER_ID, ApiKeyRow, AppleSessionRow, RevokedSessionRow, User
from aliasfox.keys import KeyRing

SINGLE_SUBJECT = "single"
# New users start at a random epoch in [1, 2**30], leaving headroom below the
# int32 column limit for bumps. On SQLite a deleted highest id can be reused;
# a random start keeps the deleted user's cookie {u: N, e: start} from
# matching the new user. Epochs are only compared for equality and bumped by 1.
_START_EPOCH_RANGE = 2**30


def _start_epoch() -> int:
    return secrets.randbelow(_START_EPOCH_RANGE) + 1


class UserDirectory:
    def __init__(self, engine: Engine, keyring: KeyRing) -> None:
        self._keyring = keyring
        self._sessions = sessionmaker(engine, expire_on_commit=False)

    # --- epochs protocol (read on every authenticated request) -----------------

    def get(self, user_id: int) -> int | None:
        with self._sessions() as s:
            return s.scalar(select(User.session_epoch).where(User.id == user_id))

    def bump(self, user_id: int) -> int:
        with self._sessions.begin() as s:
            s.execute(
                update(User)
                .where(User.id == user_id)
                .values(session_epoch=User.session_epoch + 1)
            )
            return s.scalar(select(User.session_epoch).where(User.id == user_id))

    # --- single sessions ---------------------------------------------------------

    def revoke_session(self, user_id: int, session_id: str, expires_at: datetime) -> None:
        """Refuse one cookie until it would have expired anyway. Old entries go here too."""
        try:
            with self._sessions.begin() as s:
                s.execute(
                    delete(RevokedSessionRow)
                    .where(RevokedSessionRow.expires_at < datetime.now(timezone.utc))
                )
                s.add(RevokedSessionRow(id=session_id, user_id=user_id, expires_at=expires_at))
        except IntegrityError:
            pass  # already revoked

    def is_revoked(self, session_id: str) -> bool:
        with self._sessions() as s:
            return s.get(RevokedSessionRow, session_id) is not None

    def revoke_subjects(self, subjects: frozenset[str]) -> int:
        """Bump the epoch of each existing user among `subjects`, so their old cookies stop
        working now instead of at expiry. Returns how many users were revoked."""
        if not subjects:
            return 0
        with self._sessions.begin() as s:
            result = s.execute(
                update(User)
                .where(User.auth_subject.in_(subjects))
                .values(session_epoch=User.session_epoch + 1)
            )
            return result.rowcount

    # --- identity ----------------------------------------------------------------

    def find_by_subject(self, subject: str) -> int | None:
        with self._sessions() as s:
            return s.scalar(select(User.id).where(User.auth_subject == subject))

    def create(self, subject: str) -> int:
        """Create the user for `subject` with a fresh wrapped data key, or return
        the existing id (including when a concurrent create wins the race)."""
        existing = self.find_by_subject(subject)
        if existing is not None:
            return existing
        try:
            with self._sessions.begin() as s:
                user = User(auth_subject=subject, session_epoch=_start_epoch())
                s.add(user)
                s.flush()  # assigns the id the wrapped key is bound to
                _, user.wrapped_key = self._keyring.new_wrapped(user.id)
            return user.id
        except IntegrityError:
            existing = self.find_by_subject(subject)
            if existing is None:
                raise
            return existing

    def _unwraps(self, user_id: int, wrapped: bytes) -> bool:
        try:
            self._keyring.unwrap(user_id, wrapped)
        except DecryptionError:
            return False
        return True

    def ensure_single_user(self) -> int:
        """Single mode: user DEFAULT_USER_ID with subject "single" and a wrapped key.

        If the stored wrapped key does not unwrap under the current secret (the
        secret was rotated), user 1 is re-keyed and its Apple session row, which
        no key we hold can read, is deleted in the same transaction. Single mode
        only: multi mode never calls this.
        """
        for _ in range(2):
            try:
                with self._sessions.begin() as s:
                    user = s.get(User, DEFAULT_USER_ID)
                    if user is None:
                        _, wrapped = self._keyring.new_wrapped(DEFAULT_USER_ID)
                        s.add(
                            User(
                                id=DEFAULT_USER_ID,
                                auth_subject=SINGLE_SUBJECT,
                                wrapped_key=wrapped,
                            )
                        )
                    elif user.auth_subject != SINGLE_SUBJECT:
                        raise RuntimeError("user 1 is not the single-mode user")
                    elif user.wrapped_key is None:
                        _, wrapped = self._keyring.new_wrapped(DEFAULT_USER_ID)
                        # Conditional: a concurrent starter may have keyed it already.
                        s.execute(
                            update(User)
                            .where(User.id == DEFAULT_USER_ID, User.wrapped_key.is_(None))
                            .values(wrapped_key=wrapped)
                        )
                    elif not self._unwraps(DEFAULT_USER_ID, user.wrapped_key):
                        _, wrapped = self._keyring.new_wrapped(DEFAULT_USER_ID)
                        rekeyed = s.execute(
                            update(User)
                            .where(
                                User.id == DEFAULT_USER_ID,
                                User.wrapped_key == user.wrapped_key,
                            )
                            .values(wrapped_key=wrapped)
                        )
                        if rekeyed.rowcount:
                            s.execute(
                                delete(AppleSessionRow).where(
                                    AppleSessionRow.user_id == DEFAULT_USER_ID
                                )
                            )
                return DEFAULT_USER_ID
            except IntegrityError:
                continue  # another process inserted the row; re-check it
        raise RuntimeError("could not ensure the single-mode user")

    def remove_single_user(self) -> bool:
        """Multi mode only, at startup: delete a leftover single-mode user (subject
        "single") and its Apple session in one transaction. Returns whether a
        row was removed. Its old cookie then names no user (or, if SQLite reuses
        the id, a user with a different random epoch)."""
        with self._sessions.begin() as s:
            user_id = s.scalar(select(User.id).where(User.auth_subject == SINGLE_SUBJECT))
            if user_id is None:
                return False
            s.execute(delete(AppleSessionRow).where(AppleSessionRow.user_id == user_id))
            s.execute(delete(ApiKeyRow).where(ApiKeyRow.user_id == user_id))
            s.execute(delete(RevokedSessionRow).where(RevokedSessionRow.user_id == user_id))
            s.execute(delete(User).where(User.id == user_id))
            return True

    def delete(self, user_id: int) -> None:
        """Remove the user's Apple session, API keys and user row (with its wrapped key).

        Callers must also drop all in-process per-user state for this id: the
        AliasService cache (`AliasService.disconnect` clears it, bumps the
        session generation and deletes the stored session), pending login flows
        and per-user limiter state, and call `AliasService.purge` so connects
        already in flight fail. Do NOT pop the service's generation entries:
        they must outlive the user. On SQLite a deleted highest id can be
        reused by the next `create`, and a new user must never inherit state.
        """
        with self._sessions.begin() as s:
            s.execute(delete(AppleSessionRow).where(AppleSessionRow.user_id == user_id))
            s.execute(delete(ApiKeyRow).where(ApiKeyRow.user_id == user_id))
            s.execute(delete(RevokedSessionRow).where(RevokedSessionRow.user_id == user_id))
            s.execute(delete(User).where(User.id == user_id))
