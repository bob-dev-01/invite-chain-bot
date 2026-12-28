"""AWS Lambda handler called by CI after a deploy: registers the webhook and bot commands."""

import os
from typing import Any

from aiogram.types import BotCommand

from app import App, event_loop, get_app

COMMANDS = [
    BotCommand(command="start", description="Правила и меню"),
    BotCommand(command="return", description="Вернуть инвайт-код"),
]


def handler(event: dict[str, Any], context: Any) -> dict[str, str]:
    return event_loop().run_until_complete(configure(get_app(), os.environ["WEBHOOK_URL"]))


async def configure(app: App, url: str) -> dict[str, str]:
    await app.bot.set_webhook(
        url,
        secret_token=app.secrets.webhook_secret.get_secret_value(),
        allowed_updates=["message", "callback_query"],
        max_connections=5,
    )
    await app.bot.set_my_commands(COMMANDS)
    return {"status": "ok"}
