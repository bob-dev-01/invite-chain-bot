"""Domain models. Timestamps are fixed-width ISO-8601 UTC strings, so they sort as text."""

from datetime import UTC, datetime
from enum import StrEnum

from pydantic import BaseModel

TIME_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"


def to_iso(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime(TIME_FORMAT)


def from_iso(value: str) -> datetime:
    return datetime.strptime(value, TIME_FORMAT).replace(tzinfo=UTC)


class UserStatus(StrEnum):
    NEW = "NEW"
    IN_QUEUE = "IN_QUEUE"
    DEBTOR = "DEBTOR"
    CLEARED = "CLEARED"
    BANNED = "BANNED"


class CodeStatus(StrEnum):
    AVAILABLE = "AVAILABLE"
    CLAIMED = "CLAIMED"
    BROKEN = "BROKEN"


class User(BaseModel):
    user_id: int
    username: str | None = None
    full_name: str = ""
    status: UserStatus = UserStatus.NEW
    previous_status: UserStatus | None = None
    queue_position: str | None = None
    claimed_code_id: str | None = None
    claimed_at: str | None = None
    debt_count: int = 0
    debt_on_claim: int = 2
    debt_since: str | None = None
    replacement_pending: bool = False
    replacement_count: int = 0
    last_reminded_at: str | None = None
    bot_blocked: bool = False
    created_at: str
    version: int = 0  # 0 means "not stored yet"


class Code(BaseModel):
    code_normalized: str
    status: CodeStatus = CodeStatus.AVAILABLE
    submitted_by: int
    submitted_update_id: int
    credited: bool = False
    author_penalized: bool = False
    claimed_by: int | None = None
    reported_by: int | None = None
    created_at: str
    claimed_at: str | None = None
    version: int = 0

    @property
    def pool_position(self) -> str:
        return f"{self.created_at}#{self.code_normalized}"


# callback_data is limited to 64 bytes and the longest prefix is "penalize:".
MAX_CODE_LENGTH = 48


class CodeLength(BaseModel):
    """Accepted length of a code; admins can change it from the chat."""

    minimum: int = 4
    maximum: int = MAX_CODE_LENGTH

    def accepts(self, code: str) -> bool:
        valid_characters = code.isascii() and code.isalnum()
        return valid_characters and self.minimum <= len(code) <= self.maximum


class Waiting(BaseModel):
    position: str
    user_id: int


class Available(BaseModel):
    position: str
    code_normalized: str
