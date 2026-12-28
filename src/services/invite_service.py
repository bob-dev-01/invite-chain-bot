"""Business rules: issuing codes, the queue, debts, replacements and bans.

Every state change is one atomic commit built from freshly read data. If anything changed in
between, the commit raises Conflict and the whole decision is made again.
"""

import logging
import random
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import Enum, auto

import keyboards
import texts
from config import Settings
from models import Available, Code, CodeStatus, User, UserStatus, Waiting, from_iso, to_iso
from repositories.base import Changes, Conflict, Repository
from services.notifier import Delivery, Keyboard, Notifier

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 8
SESSION_SECONDS = 15 * 60


def mask(code: str) -> str:
    return code[:2] + "***"


class Outcome(Enum):
    ACCEPTED = auto()
    DUPLICATE = auto()
    INVALID = auto()


class ReportOutcome(Enum):
    REPLACING = auto()
    NOT_CURRENT = auto()
    EXPIRED = auto()
    SENT_TO_ADMIN = auto()
    ALREADY_SENT = auto()


@dataclass
class SubmitReport:
    lines: list[tuple[str, Outcome]] = field(default_factory=list)
    credited: int = 0
    issued: int = 0

    def count(self, outcome: Outcome) -> int:
        return sum(1 for _, item in self.lines if item is outcome)


@dataclass
class Stats:
    users: dict[UserStatus, int]
    codes: dict[CodeStatus, int]
    waiting: int
    available: int


class InviteService:
    def __init__(
        self,
        repo: Repository,
        notifier: Notifier,
        settings: Settings,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.repo = repo
        self.notifier = notifier
        self.settings = settings
        self.clock = clock

    # --- helpers ---

    def _now(self) -> str:
        return to_iso(self.clock())

    def _retry[T](self, action: Callable[[], T]) -> T:
        for attempt in range(MAX_ATTEMPTS):
            try:
                return action()
            except Conflict:
                if attempt == MAX_ATTEMPTS - 1:
                    raise
                self._pause(attempt)
        raise AssertionError("unreachable")

    @staticmethod
    def _pause(attempt: int) -> None:
        time.sleep(random.uniform(0, 0.02 * 2**attempt))  # noqa: S311

    def change_user(self, user_id: int, change: Callable[[User], bool]) -> User | None:
        """Apply `change` to a fresh copy; it returns False when there is nothing to save."""

        def attempt() -> User | None:
            user = self.repo.get_user(user_id)
            if user is None or not change(user):
                return None
            self.repo.commit(Changes(users=[user]))
            return user

        return self._retry(attempt)

    async def notify(self, user_id: int, text: str, keyboard: Keyboard = None) -> Delivery:
        delivery = await self.notifier.send(user_id, text, keyboard)
        if delivery is Delivery.BLOCKED:
            self.change_user(user_id, _mark_blocked)
        return delivery

    async def _alert_admins(self, text: str, keyboard: Keyboard = None) -> None:
        for admin_id in sorted(self.admin_ids()):
            if await self.notifier.send(admin_id, text, keyboard) is not Delivery.OK:
                log.warning("Admin %s did not receive an alert", admin_id)

    # --- profile ---

    def touch(self, user_id: int, username: str | None, full_name: str) -> User:
        """Create or refresh the profile. Any message from a user means the bot is not blocked."""
        profile = {
            "username": username.lower() if username else None,
            "full_name": full_name,
            "bot_blocked": False,
        }

        def attempt() -> User:
            user = self.repo.get_user(user_id) or User(user_id=user_id, created_at=self._now())
            if user.version and all(getattr(user, k) == v for k, v in profile.items()):
                return user
            self.repo.commit(Changes(users=[user.model_copy(update=profile)]))
            return self.repo.get_user(user_id) or user

        return self._retry(attempt)

    def find_users(self, reference: str) -> list[User]:
        reference = reference.strip()
        if reference.isdecimal():
            user = self.repo.get_user(int(reference))
            return [user] if user else []
        username = reference.removeprefix("@").lower()
        return self.repo.find_users_by_username(username) if username else []

    # --- issuing ---

    async def request_code(self, user_id: int) -> User:
        """Put a NEW user in the queue and issue whatever can be issued."""

        def attempt() -> UserStatus:
            user = self._existing(user_id)
            if user.status is UserStatus.NEW:
                self.repo.commit(self._enqueue(user))
            return user.status

        # Also for users already waiting: an earlier request may have failed before issuing.
        if self._retry(attempt) is UserStatus.IN_QUEUE:
            await self.drain_queue()
        return self._existing(user_id)

    def _existing(self, user_id: int) -> User:
        user = self.repo.get_user(user_id)
        if user is None:
            raise LookupError(f"User {user_id} is not stored")
        return user

    def _enqueue(self, user: User) -> Changes:
        priority = 0 if user.replacement_pending else 1
        user.status = UserStatus.IN_QUEUE
        user.queue_position = f"{priority}#{self._now()}#{user.user_id}"
        waiting = Waiting(position=user.queue_position, user_id=user.user_id)
        return Changes(users=[user], add_waiting=[waiting])

    def place_in_queue(self, user: User) -> int:
        return self.repo.count_waiting(before=user.queue_position) + 1

    async def drain_queue(self) -> int:
        """Give available codes to waiting users until one side runs out."""
        issued = 0
        conflicts = 0
        while True:
            waiting = self.repo.first_waiting()
            available = self.repo.first_available() if waiting else None
            if waiting is None or available is None:
                return issued
            user = self.repo.get_user(waiting.user_id)
            code = self.repo.get_code(available.code_normalized)
            try:
                if (
                    user is None
                    or code is None
                    or user.queue_position != waiting.position
                    or code.status is not CodeStatus.AVAILABLE
                ):
                    raise Conflict
                before = user.model_copy()
                self._claim(user, code)
            except Conflict:
                conflicts += 1
                if conflicts >= MAX_ATTEMPTS:
                    log.error("Queue head keeps changing, giving up until the next trigger")
                    return issued
                self._pause(conflicts)
                continue
            conflicts = 0

            keyboard = keyboards.issued_code(code.code_normalized)
            text = texts.code_issued(code.code_normalized, user.debt_count)
            delivery = await self.notifier.send(user.user_id, text, keyboard)
            if delivery is Delivery.BLOCKED:
                self._retry(lambda before=before, code=code: self._undo_claim(before, code))
                log.info("User %s blocked the bot, code returned to the pool", before.user_id)
            else:
                issued += 1

    def _claim(self, user: User, code: Code) -> None:
        now = self._now()
        position = user.queue_position
        code.status = CodeStatus.CLAIMED
        code.claimed_by = user.user_id
        code.claimed_at = now
        user.queue_position = None
        user.claimed_code_id = code.code_normalized
        user.claimed_at = now
        user.debt_count = user.debt_on_claim
        _settle_debt(user, now)
        if user.replacement_pending:
            user.replacement_pending = False
            user.replacement_count += 1
        self.repo.commit(
            Changes(
                users=[user],
                codes=[code],
                remove_waiting=[position] if position else [],
                remove_available=[code.pool_position],
            )
        )

    def _undo_claim(self, before: User, claimed: Code) -> None:
        user = self.repo.get_user(before.user_id)
        code = self.repo.get_code(claimed.code_normalized)
        if user is None or code is None or code.status is not CodeStatus.CLAIMED:
            return
        if user.claimed_code_id != code.code_normalized:
            return
        code.status = CodeStatus.AVAILABLE
        code.claimed_by = None
        code.claimed_at = None
        user.status = UserStatus.NEW
        user.claimed_code_id = None
        user.claimed_at = None
        user.debt_count = 0
        user.debt_since = None
        user.debt_on_claim = before.debt_on_claim
        user.replacement_pending = before.replacement_pending
        user.replacement_count = before.replacement_count
        user.bot_blocked = True
        self.repo.commit(Changes(users=[user], codes=[code], add_available=[_pool_item(code)]))

    # --- returning codes ---

    def open_session(self, user_id: int) -> None:
        self.repo.open_session(user_id, int(self.clock().timestamp()) + SESSION_SECONDS)

    def has_session(self, user_id: int) -> bool:
        return self.repo.has_session(user_id, int(self.clock().timestamp()))

    async def submit_codes(
        self, user_id: int, raw_lines: Iterable[str], update_id: int
    ) -> SubmitReport:
        report = SubmitReport()
        seen: set[str] = set()
        length = self.repo.get_code_length()
        for value in _clean(raw_lines):
            if value in seen:
                report.lines.append((value, Outcome.DUPLICATE))
                continue
            seen.add(value)
            if not length.accepts(value):
                report.lines.append((value, Outcome.INVALID))
                continue
            outcome, credited = self._submit_one(user_id, value, update_id)
            report.lines.append((value, outcome))
            report.credited += credited
        if report.count(Outcome.ACCEPTED):
            report.issued = await self.drain_queue()
        return report

    def _submit_one(self, user_id: int, value: str, update_id: int) -> tuple[Outcome, bool]:
        def attempt() -> tuple[Outcome, bool]:
            existing = self.repo.get_code(value)
            if existing:
                # Telegram may deliver the same message twice; that is not a duplicate code.
                if (existing.submitted_by, existing.submitted_update_id) == (user_id, update_id):
                    return Outcome.ACCEPTED, existing.credited
                return Outcome.DUPLICATE, False
            code = Code(
                code_normalized=value,
                submitted_by=user_id,
                submitted_update_id=update_id,
                created_at=self._now(),
            )
            changes = Changes(codes=[code], add_available=[_pool_item(code)])
            user = self.repo.get_user(user_id)
            if user and user.status is UserStatus.DEBTOR:
                code.credited = True
                user.debt_count -= 1
                _settle_debt(user, user.debt_since or self._now())
                changes.users.append(user)
            self.repo.commit(changes)
            return Outcome.ACCEPTED, code.credited

        return self._retry(attempt)

    def import_used(self, admin_id: int, raw_lines: Iterable[str], update_id: int) -> SubmitReport:
        """Store codes that were used before the bot existed, so nobody can return them."""
        report = SubmitReport()
        length = self.repo.get_code_length()
        for value in _clean(raw_lines):
            if not length.accepts(value):
                report.lines.append((value, Outcome.INVALID))
                continue
            code = Code(
                code_normalized=value,
                status=CodeStatus.CLAIMED,
                submitted_by=admin_id,
                submitted_update_id=update_id,
                created_at=self._now(),
            )
            try:
                self.repo.commit(Changes(codes=[code]))
                report.lines.append((value, Outcome.ACCEPTED))
            except Conflict:
                report.lines.append((value, Outcome.DUPLICATE))
        return report

    # --- broken codes ---

    async def report_broken(self, user_id: int, value: str) -> ReportOutcome:
        def attempt() -> tuple[ReportOutcome, Code | None]:
            user = self._existing(user_id)
            code = self.repo.get_code(value)
            if (
                code is None
                or code.status is not CodeStatus.CLAIMED
                or user.status not in (UserStatus.DEBTOR, UserStatus.CLEARED)
                or user.claimed_code_id != value
                or user.claimed_at is None
            ):
                return ReportOutcome.NOT_CURRENT, None
            window = timedelta(hours=self.settings.report_window_hours)
            if self.clock() - from_iso(user.claimed_at) > window:
                return ReportOutcome.EXPIRED, None
            if user.replacement_count >= self.settings.max_auto_replacements:
                if code.reported_by == user_id:
                    return ReportOutcome.ALREADY_SENT, None
                code.reported_by = user_id
                self.repo.commit(Changes(codes=[code]))
                return ReportOutcome.SENT_TO_ADMIN, code
            self.repo.commit(self._break_and_enqueue(user, code))
            return ReportOutcome.REPLACING, code

        outcome, code = self._retry(attempt)
        replacing = outcome is ReportOutcome.REPLACING
        if replacing:
            await self.drain_queue()
        if code:
            await self._alert_about(code, user_id, replacing)
        return outcome

    def _break_and_enqueue(self, user: User, code: Code) -> Changes:
        code.status = CodeStatus.BROKEN
        code.reported_by = user.user_id
        user.debt_on_claim = user.debt_count
        user.debt_count = 0
        user.debt_since = None
        user.claimed_code_id = None
        user.claimed_at = None
        user.replacement_pending = True
        changes = self._enqueue(user)
        changes.codes.append(code)
        return changes

    async def _alert_about(self, code: Code, reporter_id: int, replaced: bool) -> None:
        author = self.repo.get_user(code.submitted_by)
        broken = sum(
            1
            for item in self.repo.iter_codes()
            if item.submitted_by == code.submitted_by and item.status is CodeStatus.BROKEN
        )
        await self._alert_admins(
            texts.broken_alert(
                code, self._existing(reporter_id), author, code.submitted_by, broken, replaced
            ),
            keyboards.broken_alert(code, reporter_id, self.admin_ids()),
        )

    async def replace_by_admin(self, user_id: int) -> bool:
        def attempt() -> bool:
            user = self._existing(user_id)
            if user.status not in (UserStatus.DEBTOR, UserStatus.CLEARED):
                return False
            code = self.repo.get_code(user.claimed_code_id) if user.claimed_code_id else None
            if code is None:
                return False
            self.repo.commit(self._break_and_enqueue(user, code))
            return True

        if not self._retry(attempt):
            return False
        await self.notify(user_id, texts.REPLACED_BY_ADMIN)
        await self.drain_queue()
        return True

    async def penalize_author(self, value: str) -> bool:
        """Give the debt back to the author of a broken code. Works once per code."""

        def attempt() -> User | None:
            code = self.repo.get_code(value)
            if code is None or code.status is not CodeStatus.BROKEN:
                return None
            if not code.credited or code.author_penalized:
                return None
            author = self.repo.get_user(code.submitted_by)
            if author is None:
                return None
            code.author_penalized = True
            waiting = (UserStatus.NEW, UserStatus.IN_QUEUE)
            state = author.previous_status if author.status is UserStatus.BANNED else author.status
            if state in waiting:
                author.debt_on_claim += 1
            else:
                author.debt_count += 1
                if author.status is not UserStatus.BANNED:
                    self._start_debt(author)
            self.repo.commit(Changes(users=[author], codes=[code]))
            return author

        author = self._retry(attempt)
        if author is None:
            return False
        if author.status is not UserStatus.BANNED:
            debt = author.debt_count or author.debt_on_claim
            await self.notify(author.user_id, texts.debt_returned(value, debt))
        return True

    # --- admins ---

    def admin_ids(self) -> frozenset[int]:
        """Owners from ADMIN_IDS plus admins appointed from the chat."""
        return self.settings.admin_ids | self.repo.get_added_admins()

    async def grant_admin(self, user_id: int) -> bool:
        if self._existing(user_id).status is UserStatus.BANNED or user_id in self.admin_ids():
            return False
        self._retry(lambda: self.repo.change_added_admins(add=user_id))
        await self.notify(user_id, texts.ADMIN_GRANTED)
        return True

    async def revoke_admin(self, user_id: int) -> bool:
        """Owners cannot be removed from the chat, so the bot never loses its last admin."""
        if user_id in self.settings.admin_ids or user_id not in self.admin_ids():
            return False
        self._retry(lambda: self.repo.change_added_admins(remove=user_id))
        await self.notify(user_id, texts.ADMIN_REVOKED)
        return True

    # --- moderation ---

    def _start_debt(self, user: User) -> None:
        if user.status is not UserStatus.DEBTOR:
            user.debt_since = None
            user.last_reminded_at = None
        _settle_debt(user, user.debt_since or self._now())

    async def forgive(self, user_id: int) -> bool:
        def change(user: User) -> bool:
            if user.status is not UserStatus.DEBTOR:
                return False
            user.debt_count = 0
            _settle_debt(user, self._now())
            return True

        if self.change_user(user_id, change) is None:
            return False
        await self.notify(user_id, texts.DEBT_FORGIVEN)
        return True

    async def set_debt(self, user_id: int, debt: int) -> bool:
        def change(user: User) -> bool:
            if user.status not in (UserStatus.DEBTOR, UserStatus.CLEARED):
                return False
            user.debt_count = debt
            self._start_debt(user)
            return True

        if self.change_user(user_id, change) is None:
            return False
        await self.notify(user_id, texts.debt_set(debt), keyboards.return_code())
        return True

    def ban(self, user_id: int) -> bool:
        if user_id in self.admin_ids():
            return False

        def attempt() -> bool:
            user = self.repo.get_user(user_id)
            if user is None or user.status is UserStatus.BANNED:
                return False
            changes = Changes(users=[user])
            if user.queue_position:
                changes.remove_waiting.append(user.queue_position)
            user.previous_status = user.status
            user.status = UserStatus.BANNED
            user.queue_position = None
            user.debt_since = None
            self.repo.commit(changes)
            return True

        return self._retry(attempt)

    def unban(self, user_id: int) -> User | None:
        def change(user: User) -> bool:
            if user.status is not UserStatus.BANNED:
                return False
            if user.previous_status in (UserStatus.DEBTOR, UserStatus.CLEARED):
                user.last_reminded_at = None
                _settle_debt(user, self._now())
            else:
                user.status = UserStatus.NEW
            user.previous_status = None
            return True

        return self.change_user(user_id, change)

    # --- statistics ---

    def stats(self) -> Stats:
        codes = dict.fromkeys(CodeStatus, 0)
        for code in self.repo.iter_codes():
            codes[code.status] += 1
        return Stats(
            users=self.repo.count_users(),
            codes=codes,
            waiting=self.repo.count_waiting(),
            available=self.repo.count_available(),
        )


def _mark_blocked(user: User) -> bool:
    if user.bot_blocked:
        return False
    user.bot_blocked = True
    return True


def _settle_debt(user: User, since: str) -> None:
    """Make status and debt_since match debt_count."""
    if user.debt_count > 0:
        user.status = UserStatus.DEBTOR
        user.debt_since = since
    else:
        user.debt_count = 0
        user.status = UserStatus.CLEARED
        user.debt_since = None


def _pool_item(code: Code) -> Available:
    return Available(position=code.pool_position, code_normalized=code.code_normalized)


def _clean(raw_lines: Iterable[str]) -> list[str]:
    return [line.strip().lower() for line in raw_lines if line.strip()]
