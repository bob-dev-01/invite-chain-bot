"""AWS Lambda handler for Telegram webhook requests (Lambda Function URL)."""

import base64
import hmac
import logging
import time
from typing import Any

from aiogram.types import Update
from botocore.exceptions import BotoCoreError, ClientError
from pydantic import ValidationError

from app import App, event_loop, get_app
from repositories.base import Conflict

log = logging.getLogger(__name__)

SECRET_HEADER = "x-telegram-bot-api-secret-token"  # noqa: S105
DEDUPLICATION_SECONDS = 24 * 3600


def _response(status: int) -> dict[str, Any]:
    return {"statusCode": status, "body": ""}


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    return event_loop().run_until_complete(process(event, get_app()))


async def process(event: dict[str, Any], app: App) -> dict[str, Any]:
    headers = {key.lower(): value for key, value in (event.get("headers") or {}).items()}
    expected = app.secrets.webhook_secret.get_secret_value()
    if not hmac.compare_digest(headers.get(SECRET_HEADER, "").encode(), expected.encode()):
        return _response(401)

    body = event.get("body") or ""
    if event.get("isBase64Encoded"):
        body = base64.b64decode(body)
    try:
        update = Update.model_validate_json(body, context={"bot": app.bot})
    except ValidationError:
        log.warning("Ignored a request that is not a valid update")
        return _response(200)

    repo = app.service.repo
    try:
        if repo.is_update_done(update.update_id):
            return _response(200)
        await app.dispatcher.feed_update(app.bot, update)
        repo.mark_update_done(update.update_id, int(time.time()) + DEDUPLICATION_SECONDS)
    except (ClientError, BotoCoreError, Conflict):
        # Storage problems are temporary: Telegram will deliver the update again.
        log.exception("Update %s failed and will be retried", update.update_id)
        return _response(500)
    except Exception:
        # A retry would fail the same way and hold back the following updates.
        log.exception("Update %s failed and was skipped", update.update_id)
    return _response(200)
