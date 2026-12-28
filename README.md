# Invite Chain Bot

Telegram-бот для раздачи инвайт-кодов по принципу «передай дальше»: получил один код — верни в пул два новых.

- [Инструкция пользователя](docs/user-guide.md)
- [Инструкция админа](docs/admin-guide.md)
- [Техническая спецификация](spec/invite_chain_bot.md)

## Разработка

Нужен [uv](https://docs.astral.sh/uv/).

```bash
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run cfn-lint infra/*.yaml
```

Тестам не нужны ни AWS, ни Telegram.

После изменения зависимостей обновите список пакетов для Lambda:

```bash
uv export --no-dev --no-hashes --no-emit-project -o src/requirements.txt
```

## Деплой

Push в `main` запускает проверки и деплой в AWS (`ap-south-1`).

Один раз владелец разворачивает `infra/bootstrap.yaml` и сохраняет его выходные значения в переменных репозитория `AWS_DEPLOY_ROLE_ARN`, `AWS_EXECUTION_ROLE_ARN`, `AWS_BOUNDARY_ARN` и `AWS_ARTIFACT_BUCKET`. Пока их нет, шаг деплоя пропускается.

Секреты хранятся только в SSM Parameter Store, в `/invite-chain-bot/prod/`: `BOT_TOKEN`, `WEBHOOK_SECRET`, `ADMIN_IDS`.
