"""Command hints shown by Telegram. Admin commands are listed only in the chats of admins."""

import logging

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import BotCommand, BotCommandScopeChat

log = logging.getLogger(__name__)


def _commands(items: dict[str, str]) -> list[BotCommand]:
    return [BotCommand(command=name, description=text) for name, text in items.items()]


USER_COMMANDS = _commands({"start": "Правила и меню", "return": "Вернуть инвайт-код"})
ADMIN_COMMANDS = USER_COMMANDS + _commands(
    {
        "admin": "Справка и сводка",
        "admin_stats": "Статистика",
        "admin_add": "Загрузить свободные коды",
        "admin_import_used": "Загрузить использованные коды",
        "admin_debtors": "Должники",
        "admin_code_length": "Допустимая длина кода",
        "admin_replace": "Заменить код",
        "admin_forgive": "Списать долг",
        "admin_redebt": "Установить долг",
        "admin_ban": "Забанить",
        "admin_unban": "Разбанить",
        "admin_list": "Список админов",
        "admin_grant": "Назначить админа",
        "admin_revoke": "Снять админа",
    }
)


async def set_menu(bot: Bot, user_id: int, is_admin: bool) -> None:
    """Hints are cosmetic, so a failure (for example, the chat does not exist yet) is ignored."""
    scope = BotCommandScopeChat(chat_id=user_id)
    try:
        if is_admin:
            await bot.set_my_commands(ADMIN_COMMANDS, scope=scope)
        else:
            await bot.delete_my_commands(scope=scope)
    except TelegramAPIError as error:
        log.warning("Command menu for %s was not updated: %s", user_id, type(error).__name__)
