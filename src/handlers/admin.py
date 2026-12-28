"""Commands for ADMIN_IDS. For everyone else these commands look unknown."""

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, Message, Update

import keyboards
import texts
from handlers.common import acknowledge
from models import MAX_CODE_LENGTH, CodeLength, User, from_iso
from services.invite_service import InviteService, Outcome, SubmitReport

PAGE_SIZE = 15
MAX_CODES = 300
MAX_FILE_BYTES = 256 * 1024


async def overview(message: Message, user: User, service: InviteService) -> None:
    await service.notify(user.user_id, texts.ADMIN_HELP)
    await show_stats(message, user, service)


async def show_stats(message: Message, user: User, service: InviteService) -> None:
    stats = service.stats()
    text = texts.stats(stats.users, stats.codes, stats.waiting, stats.available)
    await service.notify(user.user_id, text)


async def _read_codes(
    message: Message, command: CommandObject, user: User, service: InviteService, bot: Bot
) -> list[str] | None:
    """Codes from the command text or the attached file; None if an error was reported."""
    content = command.args or ""
    if message.document:
        if (message.document.file_size or 0) > MAX_FILE_BYTES:
            await service.notify(user.user_id, texts.FILE_TOO_BIG)
            return None
        try:
            file = await bot.download(message.document)
            content = file.read().decode("utf-8-sig") if file else ""
        except (TelegramAPIError, UnicodeDecodeError):
            await service.notify(user.user_id, texts.FILE_UNREADABLE)
            return None
    lines = [line for line in content.splitlines() if line.strip()]
    if len(lines) > MAX_CODES:
        await service.notify(user.user_id, texts.TOO_MANY_ADMIN_CODES)
        return None
    if not lines:
        await service.notify(user.user_id, texts.ADMIN_HELP)
        return None
    return lines


def _import_text(report: SubmitReport, issued: int | None) -> str:
    return texts.import_result(
        report.count(Outcome.ACCEPTED),
        report.count(Outcome.DUPLICATE),
        report.count(Outcome.INVALID),
        issued,
    )


async def add_codes(
    message: Message,
    command: CommandObject,
    user: User,
    service: InviteService,
    bot: Bot,
    event_update: Update,
) -> None:
    lines = await _read_codes(message, command, user, service, bot)
    if lines:
        report = await service.submit_codes(user.user_id, lines, event_update.update_id)
        await service.notify(user.user_id, _import_text(report, report.issued))


async def import_used(
    message: Message,
    command: CommandObject,
    user: User,
    service: InviteService,
    bot: Bot,
    event_update: Update,
) -> None:
    lines = await _read_codes(message, command, user, service, bot)
    if lines:
        report = service.import_used(user.user_id, lines, event_update.update_id)
        await service.notify(user.user_id, _import_text(report, None))


async def list_debtors(
    message: Message, command: CommandObject, user: User, service: InviteService
) -> None:
    debtors = list(service.repo.iter_debtors())
    if not debtors:
        await service.notify(user.user_id, texts.NO_DEBTORS)
        return
    pages = (len(debtors) + PAGE_SIZE - 1) // PAGE_SIZE
    requested = int(command.args) if command.args and command.args.isdecimal() else 1
    page = min(max(requested, 1), pages)
    now = service.clock()
    rows = [
        (debtor, (now - from_iso(debtor.debt_since)).days if debtor.debt_since else 0)
        for debtor in debtors[(page - 1) * PAGE_SIZE : page * PAGE_SIZE]
    ]
    await service.notify(user.user_id, texts.debtors(rows, page, pages))


async def code_length(
    message: Message, command: CommandObject, user: User, service: InviteService
) -> None:
    """Show the accepted code length, or change it when one or two numbers are given."""
    args = (command.args or "").split()
    if len(args) in (1, 2) and all(arg.isdecimal() for arg in args):
        minimum, maximum = int(args[0]), int(args[-1])
        if 1 <= minimum <= maximum <= MAX_CODE_LENGTH:
            service.repo.set_code_length(CodeLength(minimum=minimum, maximum=maximum))
            await service.notify(user.user_id, texts.DONE)
    await service.notify(user.user_id, texts.code_length(service.repo.get_code_length()))


async def moderate(
    message: Message, command: CommandObject, user: User, service: InviteService
) -> None:
    """/admin_replace, /admin_forgive, /admin_redebt, /admin_ban and /admin_unban."""
    name = command.command
    args = (command.args or "").split()
    debt = 2
    if name == "admin_redebt":
        extra = " [1|2]"
        if len(args) == 2 and args[1] in ("1", "2"):
            debt = int(args.pop())
    else:
        extra = ""
    if len(args) != 1:
        await service.notify(user.user_id, texts.usage(name, extra))
        return
    found = service.find_users(args[0])
    if len(found) != 1:
        text = texts.ambiguous(found) if found else texts.NOT_FOUND
        await service.notify(user.user_id, text)
        return

    target = found[0].user_id
    if name == "admin_replace":
        done = await service.replace_by_admin(target)
    elif name == "admin_forgive":
        done = await service.forgive(target)
    elif name == "admin_redebt":
        done = await service.set_debt(target, debt)
    elif name == "admin_ban":
        done = service.ban(target)
    else:
        done = service.unban(target) is not None
    fresh = service.repo.get_user(target) or found[0]
    await service.notify(user.user_id, texts.user_now(fresh) if done else texts.refused(fresh))


async def penalize_button(callback: CallbackQuery, user: User, service: InviteService) -> None:
    code = (callback.data or "").removeprefix(keyboards.CB_PENALIZE)
    done = await service.penalize_author(code)
    await acknowledge(callback)
    text = texts.penalized(code) if done else texts.PENALIZE_REFUSED
    await service.notify(user.user_id, text)


async def ban_button(callback: CallbackQuery, user: User, service: InviteService) -> None:
    await acknowledge(callback)
    target = (callback.data or "").removeprefix(keyboards.CB_BAN)
    found = service.find_users(target) if target.isdecimal() else []
    if not found:
        await service.notify(user.user_id, texts.NOT_FOUND)
        return
    done = service.ban(found[0].user_id)
    fresh = service.repo.get_user(found[0].user_id) or found[0]
    person = texts.person(fresh, fresh.user_id)
    result = texts.user_now(fresh) if done else texts.refused(fresh)
    await service.notify(user.user_id, f"{person}: {result}")


def create_router(admin_ids: frozenset[int]) -> Router:
    router = Router(name="admin")
    router.message.filter(F.from_user.id.in_(admin_ids))
    router.callback_query.filter(F.from_user.id.in_(admin_ids))
    router.message.register(overview, Command("admin"))
    router.message.register(show_stats, Command("admin_stats"))
    router.message.register(add_codes, Command("admin_add"))
    router.message.register(import_used, Command("admin_import_used"))
    router.message.register(code_length, Command("admin_code_length"))
    router.message.register(list_debtors, Command("admin_debtors"))
    router.message.register(
        moderate,
        Command("admin_replace", "admin_forgive", "admin_redebt", "admin_ban", "admin_unban"),
    )
    router.callback_query.register(penalize_button, F.data.startswith(keyboards.CB_PENALIZE))
    router.callback_query.register(ban_button, F.data.startswith(keyboards.CB_BAN))
    return router
