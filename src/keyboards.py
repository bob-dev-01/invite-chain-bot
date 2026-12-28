"""Reply and inline keyboards."""

from collections.abc import Container

from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)

import texts
from models import Code

CB_RETURN = "return"
CB_BROKEN = "broken:"
CB_PENALIZE = "penalize:"
CB_BAN = "ban:"


def _button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def menu() -> ReplyKeyboardMarkup:
    rows = [[texts.BTN_GET], [texts.BTN_RETURN, texts.BTN_STATUS]]
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=text) for text in row] for row in rows],
        resize_keyboard=True,
    )


def return_code() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[_button(texts.BTN_RETURN_CODE, CB_RETURN)]])


def issued_code(code: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [_button(texts.BTN_RETURN_CODE, CB_RETURN)],
            [_button(texts.BTN_BROKEN, CB_BROKEN + code)],
        ]
    )


def broken_alert(code: Code, reporter_id: int, admin_ids: Container[int]) -> InlineKeyboardMarkup:
    rows = []
    if code.credited:
        rows.append([_button(texts.BTN_PENALIZE, CB_PENALIZE + code.code_normalized)])
    if code.submitted_by not in admin_ids:
        rows.append([_button(texts.BTN_BAN_AUTHOR, f"{CB_BAN}{code.submitted_by}")])
    if reporter_id not in admin_ids:
        rows.append([_button(texts.BTN_BAN_REPORTER, f"{CB_BAN}{reporter_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)
