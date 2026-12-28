"""End-to-end: a raw webhook request goes in, Telegram API calls come out."""

import io
import json
from itertools import count

import boto3
import pytest
from aiogram.client.session.base import BaseSession
from aiogram.exceptions import TelegramForbiddenError
from aiogram.methods import AnswerCallbackQuery, DeleteMyCommands, SendMessage, SetMyCommands
from botocore.exceptions import EndpointConnectionError
from pydantic import SecretStr

import app as app_module
import keyboards
import texts
from config import Secrets, Settings, load_parameters, load_settings
from conftest import ADMIN
from models import MAX_CODE_LENGTH, CodeStatus, UserStatus
from setup_entrypoint import configure
from webhook_entrypoint import process

SECRET = "s3cret"


class FakeSession(BaseSession):
    def __init__(self) -> None:
        super().__init__()
        self.calls = []
        self.blocked: set[int] = set()
        self.file = b""

    async def close(self) -> None: ...

    async def make_request(self, bot, method, timeout=None):  # noqa: ASYNC109
        self.calls.append(method)
        if isinstance(method, SendMessage) and method.chat_id in self.blocked:
            raise TelegramForbiddenError(method=method, message="blocked")
        return True

    async def stream_content(self, *args, **kwargs):
        yield self.file


class Chat:
    def __init__(self, application, session) -> None:
        self.app, self.session = application, session
        self.repo = application.service.repo
        self._ids = count(1)

    async def post(self, update: dict, secret: str | None = SECRET) -> int:
        headers = {"X-Telegram-Bot-Api-Secret-Token": secret} if secret else {}
        response = await process({"headers": headers, "body": json.dumps(update)}, self.app)
        return response["statusCode"]

    def message(self, user_id: int, text: str | None, chat_type="private", **extra) -> dict:
        number = next(self._ids)
        return {
            "update_id": number,
            "message": {
                "message_id": number,
                "date": 1,
                "chat": {"id": user_id, "type": chat_type},
                "from": {"id": user_id, "is_bot": False, "first_name": f"<b>{user_id}"},
                **({"text": text} if text else {}),
                **extra,
            },
        }

    async def say(self, user_id: int, text: str) -> list[str]:
        return await self.replies(user_id, self.message(user_id, text))

    async def press(self, user_id: int, data: str) -> list[str]:
        inner = self.message(user_id, "x")
        callback = {
            "id": "1",
            "chat_instance": "1",
            "data": data,
            "from": inner["message"]["from"],
            "message": inner["message"],
        }
        update = {"update_id": inner["update_id"], "callback_query": callback}
        return await self.replies(user_id, update)

    async def replies(self, user_id: int, update: dict) -> list[str]:
        self.session.calls.clear()
        assert await self.post(update) == 200
        return [m.text for m in self.sent() if m.chat_id == user_id]

    def sent(self) -> list[SendMessage]:
        return [call for call in self.session.calls if isinstance(call, SendMessage)]


@pytest.fixture
def chat(repo):
    bot = app_module.build_bot("1:test")
    bot.session = FakeSession()
    secrets = Secrets(bot_token=SecretStr("1:test"), webhook_secret=SecretStr(SECRET))
    settings = Settings(admin_ids=frozenset({ADMIN}))
    return Chat(app_module.assemble(bot, repo, settings, secrets), bot.session)


@pytest.mark.parametrize("secret", [None, "", "wrong", "секрет"])
async def test_wrong_secret_is_rejected(chat, secret):
    assert await chat.post(chat.message(10, "/start"), secret) == 401
    assert chat.session.calls == []


async def test_garbage_body_is_ignored(chat):
    assert await chat.post({"hello": 1}) == 200


async def test_full_story(chat):
    assert "передай дальше" in (await chat.say(10, "/start"))[0]
    assert "очереди: <b>1</b>" in (await chat.say(10, texts.BTN_GET))[0]
    assert "очереди: <b>1</b>" in (await chat.say(10, texts.BTN_STATUS))[0]

    assert "Выдано в очередь: 1" in (await chat.say(ADMIN, "/admin_add\nAAAA01\nbad!"))[0]
    issued = next(m for m in chat.sent() if m.chat_id == 10)
    assert "aaaa01" in issued.text
    data = [row[0].callback_data for row in issued.reply_markup.inline_keyboard]
    assert data == ["return", "broken:aaaa01"]

    assert "уже получили" in (await chat.say(10, texts.BTN_GET))[0]
    assert texts.MENU_HINT in await chat.say(10, "bbbb01")  # no session, so not a code
    assert texts.ASK_CODES in await chat.press(10, "return")
    assert any(isinstance(call, AnswerCallbackQuery) for call in chat.session.calls)
    assert "1 код" in (await chat.say(10, "bbbb01"))[0]
    assert "Долг закрыт" in (await chat.say(10, "/return bbbb02"))[0]
    assert chat.repo.get_user(10).status is UserStatus.CLEARED


async def test_broken_button(chat):
    await chat.say(ADMIN, "/admin_add aaaa01")
    await chat.say(10, texts.BTN_GET)
    replies = await chat.press(10, "broken:aaaa01")
    assert "очереди" in replies[0]
    alert = next(m for m in chat.sent() if m.chat_id == ADMIN)
    assert "&lt;b&gt;10" in alert.text  # user names are escaped
    assert chat.repo.get_code("aaaa01").status is CodeStatus.BROKEN
    assert texts.REPORT_NOT_CURRENT in await chat.press(10, "broken:aaaa01")


async def test_admin_buttons(chat):
    await chat.say(ADMIN, "/admin_add aaaa01")
    await chat.say(20, texts.BTN_GET)
    await chat.say(20, "/return bbbb01")
    await chat.say(10, texts.BTN_GET)
    await chat.press(10, "broken:bbbb01")
    alert = next(m for m in chat.sent() if m.chat_id == ADMIN)
    data = [row[0].callback_data for row in alert.reply_markup.inline_keyboard]
    assert data == ["penalize:bbbb01", "ban:20", "ban:10"]

    assert await chat.press(10, "penalize:bbbb01") == []  # not an admin
    assert chat.repo.get_user(20).debt_count == 1
    await chat.press(ADMIN, "penalize:bbbb01")
    assert chat.repo.get_user(20).debt_count == 2
    await chat.press(ADMIN, "ban:20")
    assert await chat.say(20, "/start") == [texts.BANNED]


async def test_admin_commands_are_hidden_from_others(chat):
    assert await chat.say(10, "/admin_stats") == [texts.MENU_HINT]
    assert await chat.say(10, "/admin_add aaaa01") == [texts.MENU_HINT]
    assert chat.repo.get_code("aaaa01") is None


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("/admin", "Команды админа"),
        ("/admin_stats", "Должников: 1"),
        ("/admin_debtors", "долг 2 кода, 0 дней"),
        ("/admin_debtors 99", "страница 1 из 1"),
        ("/admin_forgive 10", "долг закрыт"),
        ("/admin_redebt 10 1", "долг: 1 код"),
        ("/admin_replace 10", "в очереди"),
        ("/admin_ban 10", "забанен"),
        ("/admin_unban 10", "Не выполнено"),
        ("/admin_ban", "Формат"),
        ("/admin_ban @nobody", "не найден"),
    ],
)
async def test_admin_commands(chat, command, expected):
    await chat.say(ADMIN, "/admin_add aaaa01")
    await chat.say(10, texts.BTN_GET)
    assert expected in (await chat.say(ADMIN, command))[0]


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("/admin_code_length", "от 4 до 48"),
        ("/admin_code_length 8 12", "от 8 до 12"),
        ("/admin_code_length 10", "от 10 до 10"),
        ("/admin_code_length 12 8", "от 4 до 48"),
        ("/admin_code_length 1 49", "от 4 до 48"),
        ("/admin_code_length abc", "от 4 до 48"),
    ],
)
async def test_code_length_command(chat, command, expected):
    assert expected in (await chat.say(ADMIN, command))[-1]
    assert expected in (await chat.say(ADMIN, "/admin_code_length"))[-1]


async def test_grant_and_revoke_admin(chat):
    await chat.say(10, "/start")
    assert "Админы" in (await chat.say(ADMIN, "/admin_grant 10"))[0]
    assert texts.ADMIN_GRANTED in [m.text for m in chat.sent() if m.chat_id == 10]
    menu = next(call for call in chat.session.calls if isinstance(call, SetMyCommands))
    assert menu.scope.chat_id == 10
    assert "admin_grant" in {command.command for command in menu.commands}

    assert "Команды админа" in (await chat.say(10, "/admin"))[0]
    assert await chat.say(ADMIN, "/admin_grant 10") == [texts.GRANT_REFUSED]
    assert "Не выполнено" in (await chat.say(ADMIN, "/admin_ban 10"))[0]
    assert await chat.say(10, f"/admin_revoke {ADMIN}") == [texts.REVOKE_REFUSED]  # the owner

    await chat.say(ADMIN, "/admin_revoke @nobody")
    assert chat.app.service.admin_ids() == {ADMIN, 10}
    await chat.say(ADMIN, "/admin_revoke 10")
    assert any(isinstance(call, DeleteMyCommands) for call in chat.session.calls)
    assert await chat.say(10, "/admin") == [texts.MENU_HINT]


async def test_grant_needs_a_known_user_who_is_not_banned(chat):
    assert await chat.say(ADMIN, "/admin_grant 99") == [texts.NOT_FOUND]
    await chat.say(10, "/start")
    await chat.say(ADMIN, "/admin_ban 10")
    assert await chat.say(ADMIN, "/admin_grant 10") == [texts.GRANT_REFUSED]


async def test_added_admin_receives_alerts(chat):
    await chat.say(10, "/start")
    await chat.say(ADMIN, "/admin_grant 10")
    await chat.say(ADMIN, "/admin_add aaaa01")
    await chat.say(20, texts.BTN_GET)
    await chat.press(20, "broken:aaaa01")
    assert {m.chat_id for m in chat.sent() if "Код не сработал" in m.text} == {ADMIN, 10}


@pytest.mark.parametrize("command", ["/admin_add", "/admin_import_used"])
async def test_codes_from_file(chat, monkeypatch, command):
    async def download(document):
        return io.BytesIO("\ufeffaaaa01\r\naaaa02\r\n".encode())

    monkeypatch.setattr(type(chat.app.bot), "download", lambda self, doc: download(doc))
    document = {"file_id": "f", "file_unique_id": "u", "file_size": 20}
    update = chat.message(ADMIN, None, document=document, caption=command)
    assert "Добавлено: 2" in (await chat.replies(ADMIN, update))[0]
    assert chat.repo.count_available() == (2 if command == "/admin_add" else 0)


async def test_groups_are_ignored(chat):
    assert await chat.post(chat.message(10, "/start", chat_type="group")) == 200
    assert chat.session.calls == []


async def test_repeated_update_is_processed_once(chat):
    update = chat.message(10, "/start")
    assert len(await chat.replies(10, update)) == 1
    assert await chat.replies(10, update) == []


async def test_storage_error_asks_telegram_to_retry(chat, monkeypatch):
    def fail(*args):
        raise EndpointConnectionError(endpoint_url="x")

    update = chat.message(10, "/start")
    with monkeypatch.context() as patch:
        patch.setattr(chat.repo, "get_user", fail)
        assert await chat.post(update) == 500
    assert len(await chat.replies(10, update)) == 1


async def test_bug_does_not_block_following_updates(chat, monkeypatch):
    monkeypatch.setattr(chat.repo, "get_user", lambda user_id: 1 / 0)
    assert await chat.post(chat.message(10, "/start")) == 200


async def test_blocked_bot(chat):
    chat.session.blocked.add(10)
    await chat.say(10, texts.BTN_GET)
    assert chat.repo.get_user(10).bot_blocked is True


async def test_setup_registers_webhook(chat):
    await configure(chat.app, "https://example.test/")
    webhook = chat.session.calls[0]
    assert (webhook.url, webhook.secret_token) == ("https://example.test/", SECRET)
    assert webhook.allowed_updates == ["message", "callback_query"]
    public, private = [c for c in chat.session.calls if isinstance(c, SetMyCommands)]
    assert public.scope is None
    assert not any("admin" in command.command for command in public.commands)
    assert private.scope.chat_id == ADMIN


def test_longest_code_fits_callback_data():
    longest = max(keyboards.CB_BROKEN, keyboards.CB_PENALIZE, key=len) + "a" * MAX_CODE_LENGTH
    assert len(longest.encode()) <= 64


def test_settings_and_secrets(repo):
    settings = load_settings("1, 2", {"GRACE_PERIOD_HOURS": "5"})
    assert (settings.admin_ids, settings.grace_period_hours) == (frozenset({1, 2}), 5)
    ssm = boto3.client("ssm")
    ssm.put_parameter(Name="/p/BOT_TOKEN", Value="t", Type="SecureString")
    with pytest.raises(RuntimeError, match="ADMIN_IDS"):
        load_parameters(ssm, "/p")
