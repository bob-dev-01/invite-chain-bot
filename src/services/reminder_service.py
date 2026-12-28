"""Daily reminders for users who still owe codes."""

import asyncio
import logging
from datetime import timedelta

import keyboards
import texts
from models import User, UserStatus, from_iso, to_iso
from services.invite_service import InviteService
from services.notifier import Delivery

log = logging.getLogger(__name__)

REMIND_INTERVAL = timedelta(hours=23)
SEND_PAUSE_SECONDS = 0.05  # at most 20 messages per second


class ReminderService:
    def __init__(self, invites: InviteService, pause: float = SEND_PAUSE_SECONDS) -> None:
        self._invites = invites
        self._pause = pause

    async def run(self) -> int:
        await self._invites.drain_queue()
        sent = 0
        for candidate in list(self._invites.repo.iter_debtors()):
            try:
                if await self._remind(candidate.user_id):
                    sent += 1
            except Exception:
                log.exception("Reminder for user %s failed", candidate.user_id)
        log.info("Reminders sent: %s", sent)
        return sent

    def _is_due(self, user: User) -> bool:
        if user.status is not UserStatus.DEBTOR or user.bot_blocked or not user.debt_since:
            return False
        now = self._invites.clock()
        grace = timedelta(hours=self._invites.settings.grace_period_hours)
        if now - from_iso(user.debt_since) < grace:
            return False
        last = user.last_reminded_at
        return last is None or now - from_iso(last) >= REMIND_INTERVAL

    async def _remind(self, user_id: int) -> bool:
        # The index may lag, so the decision is based on the table itself.
        user = self._invites.repo.get_user(user_id)
        if user is None or not self._is_due(user):
            return False
        text = texts.reminder(user.claimed_code_id, user.debt_count)
        delivery = await self._invites.notify(user_id, text, keyboards.return_code())
        await asyncio.sleep(self._pause)
        if delivery is Delivery.BLOCKED:
            return False

        def mark(fresh: User) -> bool:
            fresh.last_reminded_at = to_iso(self._invites.clock())
            return True

        self._invites.change_user(user_id, mark)
        return delivery is Delivery.OK
