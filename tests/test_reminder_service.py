import pytest

from services.notifier import Delivery
from services.reminder_service import ReminderService


@pytest.fixture
def reminders(service):
    return ReminderService(service, pause=0)


async def test_grace_period_then_once_a_day(reminders, world, clock, notifier):
    await world.debtor(10, "aaaa01")
    clock.advance(hours=23)
    assert await reminders.run() == 0
    clock.advance(hours=2)
    assert await reminders.run() == 1
    assert "2 кода" in notifier.to(10)[-1] and "aaaa01" in notifier.to(10)[-1]
    clock.advance(hours=1)
    assert await reminders.run() == 0
    clock.advance(hours=23)
    assert await reminders.run() == 1


async def test_blocked_user_is_marked_and_left_alone(reminders, world, clock, notifier):
    await world.debtor(10, "aaaa01")
    notifier.results[10] = Delivery.BLOCKED
    clock.advance(hours=25)
    assert await reminders.run() == 0
    assert world.user(10).bot_blocked is True
    messages = len(notifier.sent)
    clock.advance(hours=25)
    await reminders.run()
    assert len(notifier.sent) == messages


async def test_cleared_user_gets_no_reminder(reminders, world, clock):
    await world.debtor(10, "aaaa01")
    await world.give(10, "bbbb01", "bbbb02")
    clock.advance(hours=48)
    assert await reminders.run() == 0


async def test_replacement_restarts_grace_period(reminders, service, world, clock):
    await world.debtor(10, "aaaa01")
    clock.advance(hours=23)
    await world.give(1, "cccc01")
    await service.report_broken(10, "aaaa01")
    clock.advance(hours=23)
    assert await reminders.run() == 0


async def test_one_failure_does_not_stop_the_rest(reminders, world, clock, notifier, monkeypatch):
    await world.debtor(10, "aaaa01")
    await world.debtor(11, "aaaa02")
    clock.advance(hours=25)
    send = notifier.send

    async def flaky(user_id, text, keyboard=None):
        if user_id == 10:
            raise RuntimeError("boom")
        return await send(user_id, text, keyboard)

    monkeypatch.setattr(notifier, "send", flaky)
    assert await reminders.run() == 1
