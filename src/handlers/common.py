"""Access rules applied before any handler, and small shared helpers."""

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.exceptions import TelegramAPIError
from aiogram.types import CallbackQuery, Message, TelegramObject

import texts
from models import UserStatus
from services.invite_service import InviteService

log = logging.getLogger(__name__)


async def acknowledge(callback: CallbackQuery, text: str | None = None) -> None:
    """Stop the button's loading animation. Failing to do so is harmless."""
    try:
        await callback.answer(text)
    except TelegramAPIError as error:
        log.info("Callback answer failed: %s", type(error).__name__)


class AccessMiddleware(BaseMiddleware):
    """Allow private chats only, refresh the profile and stop banned users."""

    def __init__(self, service: InviteService) -> None:
        self._service = service

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if isinstance(event, CallbackQuery):
            chat = event.message.chat if event.message else None
        elif isinstance(event, Message):
            chat = event.chat
        else:
            return None
        sender = event.from_user
        if sender is None or chat is None or chat.type != "private":
            return None
        user = self._service.touch(sender.id, sender.username, sender.full_name)
        if user.status is UserStatus.BANNED:
            if isinstance(event, CallbackQuery):
                await acknowledge(event)
            await self._service.notify(user.user_id, texts.BANNED)
            return None
        data["user"] = user
        data["is_admin"] = user.user_id in self._service.admin_ids()
        return await handler(event, data)
