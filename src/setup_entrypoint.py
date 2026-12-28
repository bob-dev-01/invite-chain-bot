"""AWS Lambda handler called by CI after a deploy: registers the webhook and bot commands."""

import os
from typing import Any

from app import App, event_loop, get_app
from commands import USER_COMMANDS, set_menu


def handler(event: dict[str, Any], context: Any) -> dict[str, str]:
    return event_loop().run_until_complete(configure(get_app(), os.environ["WEBHOOK_URL"]))


async def configure(app: App, url: str) -> dict[str, str]:
    await app.bot.set_webhook(
        url,
        secret_token=app.secrets.webhook_secret.get_secret_value(),
        allowed_updates=["message", "callback_query"],
        max_connections=5,
    )
    await app.bot.set_my_commands(USER_COMMANDS)
    for admin_id in app.service.admin_ids():
        await set_menu(app.bot, admin_id, is_admin=True)
    return {"status": "ok"}
