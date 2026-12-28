"""Commands and buttons available to everyone."""

from aiogram import F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import CallbackQuery, Message, Update

import keyboards
import texts
from handlers.common import acknowledge
from models import User, UserStatus
from services.invite_service import InviteService, Outcome, ReportOutcome

MAX_CODES_PER_MESSAGE = 10

REPORT_TEXTS = {
    ReportOutcome.NOT_CURRENT: texts.REPORT_NOT_CURRENT,
    ReportOutcome.EXPIRED: texts.REPORT_EXPIRED,
    ReportOutcome.SENT_TO_ADMIN: texts.REPORT_SENT,
    ReportOutcome.ALREADY_SENT: texts.REPORT_ALREADY_SENT,
}


async def start(message: Message, user: User, service: InviteService) -> None:
    await service.notify(user.user_id, texts.WELCOME, keyboards.menu())


async def get_code(message: Message, user: User, service: InviteService) -> None:
    was_new = user.status is UserStatus.NEW
    user = await service.request_code(user.user_id)
    if user.status is UserStatus.IN_QUEUE:
        text = texts.queued(service.place_in_queue(user))
        await service.notify(user.user_id, text, keyboards.menu())
    elif not was_new and user.status in (UserStatus.DEBTOR, UserStatus.CLEARED):
        # Shows the code again, in case the first message was lost.
        text = texts.already_received(user.claimed_code_id, user.debt_count)
        keyboard = keyboards.issued_code(user.claimed_code_id) if user.claimed_code_id else None
        await service.notify(user.user_id, text, keyboard)


async def show_status(message: Message, user: User, service: InviteService) -> None:
    place = service.place_in_queue(user) if user.status is UserStatus.IN_QUEUE else None
    keyboard = keyboards.issued_code(user.claimed_code_id) if user.claimed_code_id else None
    await service.notify(user.user_id, texts.status(user, place), keyboard)


async def ask_codes(message: Message, user: User, service: InviteService) -> None:
    service.open_session(user.user_id)
    await service.notify(user.user_id, texts.ASK_CODES)


async def return_command(
    message: Message,
    command: CommandObject,
    user: User,
    service: InviteService,
    event_update: Update,
) -> None:
    if command.args:
        await _submit(command.args, user, service, event_update.update_id)
    else:
        await ask_codes(message, user, service)


async def plain_text(
    message: Message, user: User, service: InviteService, event_update: Update
) -> None:
    text = message.text or ""
    if text and not text.startswith("/") and service.has_session(user.user_id):
        await _submit(text, user, service, event_update.update_id)
    else:
        await service.notify(user.user_id, texts.MENU_HINT, keyboards.menu())


async def _submit(text: str, user: User, service: InviteService, update_id: int) -> None:
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) > MAX_CODES_PER_MESSAGE:
        await service.notify(user.user_id, texts.TOO_MANY_CODES)
        return
    report = await service.submit_codes(user.user_id, lines, update_id)
    fresh = service.repo.get_user(user.user_id) or user
    by_outcome = {
        outcome: [code for code, item in report.lines if item is outcome] for outcome in Outcome
    }
    if by_outcome[Outcome.ACCEPTED] and fresh.status is not UserStatus.DEBTOR:
        service.repo.close_session(user.user_id)
    await service.notify(
        user.user_id,
        texts.submit_result(
            by_outcome[Outcome.ACCEPTED],
            by_outcome[Outcome.DUPLICATE],
            by_outcome[Outcome.INVALID],
            report.credited,
            fresh,
        ),
    )


async def return_button(callback: CallbackQuery, user: User, service: InviteService) -> None:
    await acknowledge(callback)
    service.open_session(user.user_id)
    await service.notify(user.user_id, texts.ASK_CODES)


async def broken_button(callback: CallbackQuery, user: User, service: InviteService) -> None:
    await acknowledge(callback)
    code = (callback.data or "").removeprefix(keyboards.CB_BROKEN)
    outcome = await service.report_broken(user.user_id, code)
    if outcome is not ReportOutcome.REPLACING:
        await service.notify(user.user_id, REPORT_TEXTS[outcome])
        return
    fresh = service.repo.get_user(user.user_id) or user
    if fresh.status is UserStatus.IN_QUEUE:
        await service.notify(user.user_id, texts.queued(service.place_in_queue(fresh)))


def create_router() -> Router:
    router = Router(name="user")
    router.message.register(start, CommandStart())
    router.message.register(return_command, Command("return"))
    router.message.register(get_code, F.text == texts.BTN_GET)
    router.message.register(ask_codes, F.text == texts.BTN_RETURN)
    router.message.register(show_status, F.text == texts.BTN_STATUS)
    router.message.register(plain_text)
    router.callback_query.register(return_button, F.data == keyboards.CB_RETURN)
    router.callback_query.register(broken_button, F.data.startswith(keyboards.CB_BROKEN))
    return router
