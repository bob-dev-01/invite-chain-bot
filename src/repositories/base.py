"""Storage interface. Business rules live in services; storage only commits atomically."""

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Protocol

from models import Available, Code, CodeLength, User, UserStatus, Waiting


class Conflict(Exception):
    """Data changed since it was read. Nothing was written; re-read and retry."""


@dataclass
class Changes:
    """A set of writes that is applied completely or not at all.

    `users` and `codes` are written only if the stored version equals the version that was read
    (version 0: the item must not exist). Queue items must exist to be removed and must not
    exist to be added.
    """

    users: list[User] = field(default_factory=list)
    codes: list[Code] = field(default_factory=list)
    add_waiting: list[Waiting] = field(default_factory=list)
    remove_waiting: list[str] = field(default_factory=list)
    add_available: list[Available] = field(default_factory=list)
    remove_available: list[str] = field(default_factory=list)


class Repository(Protocol):
    def commit(self, changes: Changes) -> None:
        """Apply atomically or raise Conflict."""

    def get_user(self, user_id: int) -> User | None: ...

    def get_code(self, code_normalized: str) -> Code | None: ...

    def find_users_by_username(self, username: str) -> list[User]: ...

    def iter_debtors(self) -> Iterator[User]:
        """Debtors ordered by debt_since. May lag slightly behind recent writes."""

    def first_waiting(self) -> Waiting | None: ...

    def first_available(self) -> Available | None: ...

    def count_waiting(self, before: str | None = None) -> int: ...

    def count_available(self) -> int: ...

    def count_users(self) -> dict[UserStatus, int]: ...

    def iter_codes(self) -> Iterator[Code]: ...

    def get_code_length(self) -> CodeLength:
        """The saved setting, or the default one."""

    def set_code_length(self, length: CodeLength) -> None: ...

    def get_added_admins(self) -> frozenset[int]:
        """Admins appointed from the chat, without the owners from ADMIN_IDS."""

    def change_added_admins(self, add: int | None = None, remove: int | None = None) -> None:
        """Raise Conflict if the list was changed by someone else at the same time."""

    def is_update_done(self, update_id: int) -> bool: ...

    def mark_update_done(self, update_id: int, expires_at: int) -> None: ...

    def open_session(self, user_id: int, expires_at: int) -> None: ...

    def has_session(self, user_id: int, now: int) -> bool: ...

    def close_session(self, user_id: int) -> None: ...
