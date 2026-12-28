"""All texts the bot sends. Messages use Telegram HTML, so user data must be escaped."""

from html import escape

from models import MAX_CODE_LENGTH, Code, CodeLength, CodeStatus, User, UserStatus

BTN_GET = "🎟 Получить инвайт"
BTN_RETURN = "📤 Вернуть инвайт"
BTN_STATUS = "📊 Мой статус"
BTN_RETURN_CODE = "📤 Вернуть код"
BTN_BROKEN = "⚠️ Код не сработал"
BTN_PENALIZE = "Вернуть долг автору"
BTN_BAN_AUTHOR = "Забанить автора"
BTN_BAN_REPORTER = "Забанить заявителя"

WELCOME = (
    "Привет! Здесь раздают инвайт-коды по принципу «передай дальше».\n\n"
    "1. Вы получаете <b>1 код</b>.\n"
    "2. Активируете его и возвращаете в общий пул <b>2 новых кода</b>.\n"
    "3. Если свободных кодов нет, вы встаёте в очередь, и бот пришлёт код сам.\n\n"
    "Каждый может получить только один инвайт."
)
MENU_HINT = "Выберите действие в меню."
BANNED = "Доступ к боту закрыт."
ASK_CODES = "Пришлите коды одним сообщением, каждый с новой строки (не больше 10)."
TOO_MANY_CODES = "Слишком много кодов. Пришлите не больше 10 за раз."
DEBT_FORGIVEN = "Ваш долг списан. Больше ничего возвращать не нужно."
REPLACED_BY_ADMIN = "Админ одобрил замену кода. Новый код придёт в этот чат."
DONE = "Готово."
NOT_FOUND = "Пользователь не найден. Он должен хотя бы раз написать боту."
FILE_TOO_BIG = "Файл слишком большой. Максимум 256 КБ."
FILE_UNREADABLE = "Не удалось прочитать файл. Нужен .txt в кодировке UTF-8."
TOO_MANY_ADMIN_CODES = "Слишком много кодов. За один раз можно загрузить не больше 300."
ADMIN_GRANTED = "Вас назначили админом бота. Список команд: /admin"
ADMIN_REVOKED = "Вы больше не админ бота."
GRANT_REFUSED = "Не выполнено: пользователь уже админ или забанен."
REVOKE_REFUSED = "Не выполнено: пользователь не админ или это владелец (его меняют только в AWS)."
NO_DEBTORS = "Должников нет."
PENALIZE_REFUSED = (
    "Не выполнено: долг за этот код уже возвращён, либо код не был засчитан или не помечен битым."
)

REPORT_NOT_CURRENT = "Эта кнопка относится к старому коду и больше не действует."
REPORT_EXPIRED = "Время для жалобы на этот код истекло."
REPORT_SENT = "Автозамена уже использована. Жалоба отправлена админу."
REPORT_ALREADY_SENT = "Жалоба на этот код уже отправлена админу."

STATUS_NAMES = {
    UserStatus.NEW: "новый",
    UserStatus.IN_QUEUE: "в очереди",
    UserStatus.DEBTOR: "должник",
    UserStatus.CLEARED: "долг закрыт",
    UserStatus.BANNED: "забанен",
}

ADMIN_HELP = """<b>Команды админа</b>
/admin_stats — статистика
/admin_add — загрузить свободные коды (списком или .txt)
/admin_import_used — загрузить уже использованные коды
/admin_debtors [страница] — должники
/admin_code_length [мин макс] — допустимая длина кода
/admin_replace &lt;id | @user&gt; — заменить код вручную
/admin_forgive &lt;id | @user&gt; — списать долг
/admin_redebt &lt;id | @user&gt; [1|2] — установить долг
/admin_ban &lt;id | @user&gt; — забанить
/admin_unban &lt;id | @user&gt; — разбанить
/admin_list — список админов
/admin_grant &lt;id | @user&gt; — назначить админа
/admin_revoke &lt;id | @user&gt; — снять админа"""


def plural(number: int, one: str, few: str, many: str) -> str:
    if number % 10 == 1 and number % 100 != 11:
        return f"{number} {one}"
    if number % 10 in (2, 3, 4) and number % 100 not in (12, 13, 14):
        return f"{number} {few}"
    return f"{number} {many}"


def codes(number: int) -> str:
    return plural(number, "код", "кода", "кодов")


def _debt_line(debt: int) -> str:
    return f"Осталось вернуть: <b>{codes(debt)}</b>." if debt else "Долга нет."


def code_issued(code: str, debt: int) -> str:
    text = f"Ваш инвайт-код:\n<code>{escape(code)}</code>\n\n"
    if debt:
        text += f"После активации верните в пул <b>{codes(debt)}</b>."
    else:
        text += "Возвращать ничего не нужно: ваш долг уже закрыт."
    return text


def already_received(code: str | None, debt: int) -> str:
    text = "Вы уже получили свой инвайт, второй получить нельзя.\n"
    if code:
        text += f"Ваш код: <code>{escape(code)}</code>\n"
    return text + _debt_line(debt)


def queued(place: int) -> str:
    return (
        f"Свободных кодов сейчас нет. Ваше место в очереди: <b>{place}</b>.\n"
        "Как только код появится, бот пришлёт его сюда."
    )


def status(user: User, place: int | None) -> str:
    if place is not None:
        return queued(place)
    if user.status is UserStatus.NEW:
        return f"Вы ещё не получали инвайт. Нажмите «{BTN_GET}»."
    code = f"Ваш код: <code>{escape(user.claimed_code_id)}</code>\n" if user.claimed_code_id else ""
    return code + _debt_line(user.debt_count)


def submit_result(
    accepted: list[str], duplicates: list[str], invalid: list[str], credited: int, user: User
) -> str:
    lines = [f"✅ <code>{escape(code)}</code> — принят" for code in accepted]
    lines += [f"❌ <code>{escape(code)}</code> — уже есть в базе" for code in duplicates]
    lines += [f"❌ <code>{escape(code[:64])}</code> — не похоже на код" for code in invalid]
    if user.status is UserStatus.DEBTOR:
        lines += ["", _debt_line(user.debt_count)]
    elif credited:
        lines += ["", "Долг закрыт. Спасибо!"]
    elif accepted:
        lines += ["", "Спасибо за вклад в общий пул!"]
        if user.status in (UserStatus.NEW, UserStatus.IN_QUEUE):
            lines.append("Будущий долг он не уменьшает и место в очереди не меняет.")
    return "\n".join(lines)


def reminder(code: str | None, debt: int) -> str:
    text = f"Напоминаем: вы получили инвайт и обещали вернуть новые коды.\n{_debt_line(debt)}"
    return text + (f"\nВаш код: <code>{escape(code)}</code>" if code else "")


def debt_returned(code: str, debt: int) -> str:
    return (
        f"Код <code>{escape(code)}</code>, который вы сдали, не сработал. "
        f"Он снова засчитан в долг.\nНужно вернуть: <b>{codes(debt)}</b>."
    )


def debt_set(debt: int) -> str:
    return f"Админ изменил ваш долг.\n{_debt_line(debt)}"


def person(user: User | None, user_id: int) -> str:
    if user is None:
        return f"<code>{user_id}</code>"
    name = f"@{escape(user.username)}" if user.username else escape(user.full_name)
    return f"{name} (<code>{user_id}</code>)"


def admins(rows: list[tuple[User | None, int, bool]]) -> str:
    lines = [person(user, uid) + (" — владелец" if owner else "") for user, uid, owner in rows]
    return "\n".join(["<b>Админы</b>", *lines])


def broken_alert(
    code: Code, reporter: User, author: User | None, author_id: int, broken: int, replaced: bool
) -> str:
    text = (
        "⚠️ <b>Код не сработал</b>\n"
        f"Код: <code>{escape(code.code_normalized)}</code>\n"
        f"Заявитель: {person(reporter, reporter.user_id)}\n"
        f"Автор: {person(author, author_id)}\n"
        f"Битых кодов у автора: {broken}\n"
    )
    if replaced:
        return text + "Замена назначена автоматически."
    return text + f"Лимит автозамен исчерпан. Заменить: /admin_replace {reporter.user_id}"


def import_result(accepted: int, duplicates: int, invalid: int, issued: int | None) -> str:
    text = f"Добавлено: {accepted}\nДубликаты: {duplicates}\nНеверный формат: {invalid}"
    return text if issued is None else f"{text}\nВыдано в очередь: {issued}"


def stats(
    users: dict[UserStatus, int], codes_: dict[CodeStatus, int], waiting: int, available: int
) -> str:
    return (
        "<b>Статистика</b>\n"
        f"Свободных кодов: {available}\n"
        f"Выдано и использовано: {codes_[CodeStatus.CLAIMED]}\n"
        f"Битых: {codes_[CodeStatus.BROKEN]}\n"
        f"В очереди: {waiting}\n"
        f"Пользователей: {sum(users.values())}\n"
        f"Должников: {users.get(UserStatus.DEBTOR, 0)}"
    )


def debtors(rows: list[tuple[User, int]], page: int, pages: int) -> str:
    lines = [f"<b>Должники</b>, страница {page} из {pages}"]
    for user, days in rows:
        blocked = ", заблокировал бота" if user.bot_blocked else ""
        age = plural(days, "день", "дня", "дней")
        lines.append(
            f"{person(user, user.user_id)} — долг {codes(user.debt_count)}, {age}{blocked}"
        )
    return "\n".join(lines)


def code_length(length: CodeLength) -> str:
    return (
        f"Бот принимает коды из латинских букв и цифр длиной от {length.minimum} "
        f"до {length.maximum}.\n"
        "Изменить: /admin_code_length 8 12\n"
        f"Для точной длины укажите одно число. Допустимо от 1 до {MAX_CODE_LENGTH}."
    )


def penalized(code: str) -> str:
    return f"Долг возвращён автору кода <code>{escape(code)}</code>."


def usage(command: str, extra: str = "") -> str:
    return f"Формат: /{command} &lt;id | @user&gt;{extra}"


def ambiguous(users: list[User]) -> str:
    found = "\n".join(person(user, user.user_id) for user in users)
    return f"Найдено несколько пользователей, укажите ID:\n{found}"


def refused(user: User) -> str:
    return f"Не выполнено. Текущий статус пользователя: {STATUS_NAMES[user.status]}."


def user_now(user: User) -> str:
    return f"Готово. Статус: {STATUS_NAMES[user.status]}, долг: {codes(user.debt_count)}."
