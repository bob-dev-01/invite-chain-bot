"""Outgoing messages. Delivery problems are reported as a value, never raised."""

import asyncio
import logging
from enum import Enum
from typing import Protocol

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import InlineKeyboardMarkup, ReplyKeyboardMarkup

log = logging.getLogger(__name__)

Keyboard = InlineKeyboardMarkup | ReplyKeyboardMarkup | None
MAX_RETRY_AFTER_SECONDS = 15


class Delivery(Enum):
    OK = "ok"
    BLOCKED = "blocked"  # the user blocked the bot; the message was definitely not delivered
    UNKNOWN = "unknown"  # timeout or server error; the message may have been delivered


class Notifier(Protocol):
    async def send(self, user_id: int, text: str, keyboard: Keyboard = None) -> Delivery: ...


class TelegramNotifier:
    def __init__(self, bot: Bot) -> None:
        self._bot = bot

    async def send(self, user_id: int, text: str, keyboard: Keyboard = None) -> Delivery:
        for attempt in range(2):
            try:
                await self._bot.send_message(user_id, text, reply_markup=keyboard)
                return Delivery.OK
            except TelegramForbiddenError:
                return Delivery.BLOCKED
            except TelegramRetryAfter as error:
                if attempt or error.retry_after > MAX_RETRY_AFTER_SECONDS:
                    break
                await asyncio.sleep(error.retry_after)
            except TelegramAPIError as error:
                log.warning("Message to %s failed: %s", user_id, type(error).__name__)
                return Delivery.UNKNOWN
        log.warning("Message to %s was rate limited", user_id)
        return Delivery.UNKNOWN
