"""Settings from environment variables and secrets from SSM Parameter Store."""

import os
import re
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, SecretStr, field_validator

# callback_data is limited to 64 bytes and the longest prefix is "penalize:".
MAX_CODE_LENGTH = 48


class Settings(BaseModel):
    admin_ids: frozenset[int]
    code_pattern: str = "^[a-z0-9]{6,16}$"
    grace_period_hours: int = 24
    report_window_hours: int = 24
    max_auto_replacements: int = 1

    @field_validator("code_pattern")
    @classmethod
    def _pattern_fits_callback_data(cls, value: str) -> str:
        if re.compile(value).fullmatch("a" * (MAX_CODE_LENGTH + 1)):
            raise ValueError(f"CODE_PATTERN must not allow codes over {MAX_CODE_LENGTH} characters")
        return value


class Secrets(BaseModel):
    bot_token: SecretStr
    webhook_secret: SecretStr


def load_settings(admin_ids: str, env: Mapping[str, str] = os.environ) -> Settings:
    names = ("code_pattern", "grace_period_hours", "report_window_hours", "max_auto_replacements")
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
