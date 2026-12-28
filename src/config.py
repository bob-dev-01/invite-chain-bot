"""Settings from environment variables and secrets from SSM Parameter Store."""

import os
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, SecretStr


class Settings(BaseModel):
    admin_ids: frozenset[int]
    grace_period_hours: int = 24
    report_window_hours: int = 24
    max_auto_replacements: int = 1


class Secrets(BaseModel):
    bot_token: SecretStr
    webhook_secret: SecretStr


def load_settings(admin_ids: str, env: Mapping[str, str] = os.environ) -> Settings:
    names = ("grace_period_hours", "report_window_hours", "max_auto_replacements")
    values = {name: env[name.upper()] for name in names if env.get(name.upper())}
    ids = frozenset(int(item) for item in admin_ids.replace(" ", "").split(",") if item)
    return Settings(admin_ids=ids, **values)


def load_parameters(ssm: Any, prefix: str) -> dict[str, str]:
    names = ("BOT_TOKEN", "WEBHOOK_SECRET", "ADMIN_IDS")
    response = ssm.get_parameters(Names=[f"{prefix}/{n}" for n in names], WithDecryption=True)
    if response["InvalidParameters"]:
        missing = ", ".join(response["InvalidParameters"])
        raise RuntimeError(f"Missing SSM parameters: {missing}")
    return {
        item["Name"].rsplit("/", 1)[1]: item["Value"].strip() for item in response["Parameters"]
    }
