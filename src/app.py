"""Wiring shared by the Lambda entry points."""

import asyncio
import logging
import os
from dataclasses import dataclass
from functools import cache

import boto3
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from pydantic import SecretStr

from config import Secrets, Settings, load_parameters, load_settings
from handlers import admin, user
from handlers.common import AccessMiddleware
from repositories.base import Repository
from repositories.dynamodb import DynamoRepository
from services.invite_service import InviteService
from services.notifier import TelegramNotifier

logging.getLogger().setLevel(logging.INFO)


@dataclass
class App:
    bot: Bot
    dispatcher: Dispatcher
    service: InviteService
    secrets: Secrets


def build_bot(token: str) -> Bot:
    return Bot(token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))


def assemble(bot: Bot, repo: Repository, settings: Settings, secrets: Secrets) -> App:
    service = InviteService(repo, TelegramNotifier(bot), settings)
    dispatcher = Dispatcher(service=service)
    access = AccessMiddleware(service)
    dispatcher.message.outer_middleware(access)
    dispatcher.callback_query.outer_middleware(access)
    dispatcher.include_routers(admin.create_router(settings.admin_ids), user.create_router())
    return App(bot, dispatcher, service, secrets)


@cache
def get_app() -> App:
    """Built once per Lambda container."""
    values = load_parameters(boto3.client("ssm"), os.environ["SSM_PREFIX"])
    secrets = Secrets(
        bot_token=SecretStr(values["BOT_TOKEN"]),
        webhook_secret=SecretStr(values["WEBHOOK_SECRET"]),
    )
    return assemble(
        build_bot(values["BOT_TOKEN"]),
        DynamoRepository(boto3.client("dynamodb"), os.environ["TABLE_PREFIX"]),
        load_settings(values["ADMIN_IDS"]),
        secrets,
    )


@cache
def event_loop() -> asyncio.AbstractEventLoop:
    """One loop per container: the bot's HTTP session is bound to the loop it was created in."""
    return asyncio.new_event_loop()
