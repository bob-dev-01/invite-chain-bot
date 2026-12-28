import pytest

from conftest import ADMIN
from models import CodeLength, CodeStatus, UserStatus
from repositories.base import Changes, Conflict
from services.invite_service import Outcome, ReportOutcome
from services.notifier import Delivery


def before_first_commit(service, monkeypatch, action):
    """Run `action` between the read and the write of the next operation."""
    original = service.repo.commit

    def commit(changes: Changes) -> None:
        monkeypatch.setattr(service.repo, "commit", original)
        action()
        original(changes)

    monkeypatch.setattr(service.repo, "commit", commit)


# --- issuing and the queue ---


async def test_new_user_gets_code_and_debt(service, world, notifier):
    await world.debtor(10, "aaaa01")
    user = world.user(10)
    assert (user.status, user.debt_count) == (UserStatus.DEBTOR, 2)
    assert world.code("aaaa01").claimed_by == 10
    assert "aaaa01" in notifier.to(10)[-1]
    assert service.repo.count_waiting() == service.repo.count_available() == 0


@pytest.mark.parametrize("returned", [[], ["bbbb01", "bbbb02"]])
async def test_second_code_is_refused(service, world, returned):
    await world.debtor(10, "aaaa01")
    await world.give(10, *returned)
    await world.give(ADMIN, "cccc01")
    user = await service.request_code(10)
    assert user.status is (UserStatus.CLEARED if returned else UserStatus.DEBTOR)
    assert user.claimed_code_id == "aaaa01"


async def test_double_click_gives_one_code(service, world, monkeypatch):
    world.join(10)
    await world.give(ADMIN, "aaaa01", "aaaa02")

    def same_user_enqueued_first():
        user = world.user(10)
        service.repo.commit(service._enqueue(user))

    before_first_commit(service, monkeypatch, same_user_enqueued_first)
    await service.request_code(10)
    assert world.user(10).status is UserStatus.DEBTOR
    assert service.repo.count_available() == 1
    assert service.repo.count_waiting() == 0


async def test_last_code_is_not_issued_twice(service, world):
    world.join(10, 11)
    await world.give(ADMIN, "aaaa01")
    first, second = world.user(10), world.user(11)
    code_a, code_b = world.code("aaaa01"), world.code("aaaa01")
    for user in (first, second):
        service.repo.commit(service._enqueue(user))
    first, second = world.user(10), world.user(11)
    service._claim(first, code_a)
    with pytest.raises(Conflict):
        service._claim(second, code_b)
    assert world.user(11).status is UserStatus.IN_QUEUE
    assert world.code("aaaa01").claimed_by == 10


async def test_drain_recovers_when_someone_else_takes_the_head(service, world, monkeypatch):
    world.join(10, 11)
    await service.request_code(10)
    await service.request_code(11)

    original = service._claim
    raced = []

    def racing_claim(user, code):
        if not raced:
            raced.append(True)
            original(world.user(10), world.code(code.code_normalized))  # another Lambda wins
        original(user, code)

    monkeypatch.setattr(service, "_claim", racing_claim)
    await world.give(ADMIN, "aaaa01", "aaaa02")
    assert world.user(10).claimed_code_id == "aaaa01"
    assert world.user(11).claimed_code_id == "aaaa02"


async def test_queue_is_served_in_order_after_codes_arrive(service, world):
    world.join(10, 11)
    await service.request_code(10)
    second = await service.request_code(11)
    assert service.place_in_queue(second) == 2

    report = await world.give(ADMIN, "aaaa01")
    assert report.issued == 1
    assert world.user(10).status is UserStatus.DEBTOR
    assert service.place_in_queue(world.user(11)) == 1

    await world.give(10, "bbbb01")
    assert world.user(11).claimed_code_id == "bbbb01"


async def test_newcomer_does_not_overtake_the_queue(service, world):
    world.join(10, 11)
    await service.request_code(10)
    # A code reached the pool, but the queue was not processed yet.
    drain, service.drain_queue = service.drain_queue, _no_drain
    await world.give(ADMIN, "aaaa01")
    service.drain_queue = drain
    await service.request_code(11)
    assert world.user(10).claimed_code_id == "aaaa01"
    assert world.user(11).status is UserStatus.IN_QUEUE


async def _no_drain() -> int:
    return 0


async def test_code_added_while_enqueueing_is_issued(service, world):
    world.join(10)
    drain = service.drain_queue
    service.drain_queue = _no_drain
    await world.give(ADMIN, "aaaa01")
    service.drain_queue = drain
    await service.request_code(10)
    assert world.user(10).claimed_code_id == "aaaa01"


async def test_blocked_user_is_skipped(service, world, notifier):
    world.join(10, 11)
    await service.request_code(10)
    await service.request_code(11)
    notifier.results[10] = Delivery.BLOCKED
    await world.give(ADMIN, "aaaa01")
    blocked = world.user(10)
    assert (blocked.status, blocked.bot_blocked) == (UserStatus.NEW, True)
    assert (blocked.debt_count, blocked.debt_on_claim) == (0, 2)
    assert world.user(11).claimed_code_id == "aaaa01"


async def test_code_returns_to_pool_when_nobody_else_waits(service, world, notifier):
    world.join(10)
    await service.request_code(10)
    notifier.results[10] = Delivery.BLOCKED
    await world.give(ADMIN, "aaaa01")
    code = world.code("aaaa01")
    assert (code.status, code.claimed_by) == (CodeStatus.AVAILABLE, None)
    assert service.repo.count_available() == 1


async def test_unknown_delivery_keeps_the_code(service, world, notifier):
    world.join(10)
    notifier.results[10] = Delivery.UNKNOWN
    await world.give(ADMIN, "aaaa01")
    await service.request_code(10)
    assert world.user(10).claimed_code_id == "aaaa01"


# --- returning codes ---


async def test_two_codes_clear_the_debt(world):
    await world.debtor(10, "aaaa01")
    await world.give(10, "bbbb01")
    assert world.user(10).debt_count == 1
    await world.give(10, "bbbb02")
    user = world.user(10)
    assert (user.status, user.debt_count, user.debt_since) == (UserStatus.CLEARED, 0, None)


async def test_known_codes_are_duplicates_in_any_status(service, world):
    await world.debtor(10, "aaaa01")  # CLAIMED
    await world.debtor(11, "aaaa02")
    await service.report_broken(11, "aaaa02")  # BROKEN
    await world.give(ADMIN, "aaaa03")  # goes to user 11
    await world.give(ADMIN, "aaaa04")  # AVAILABLE
    report = await world.give(10, "aaaa01", "aaaa02", "AAAA04 ")
    assert [outcome for _, outcome in report.lines] == [Outcome.DUPLICATE] * 3
    assert world.user(10).debt_count == 2


async def test_same_code_twice_in_one_message_counts_once(world):
    await world.debtor(10, "aaaa01")
    report = await world.give(10, "bbbb01", "BBBB01")
    assert [outcome for _, outcome in report.lines] == [Outcome.ACCEPTED, Outcome.DUPLICATE]
    assert world.user(10).debt_count == 1


@pytest.mark.parametrize("value", ["abc", "a" * 49, "with space", "привет1", "abc-123", "code²"])
async def test_invalid_format_is_rejected(world, value):
    world.join(10)
    report = await world.give(10, value)
    assert report.count(Outcome.INVALID) == 1


async def test_admin_can_narrow_the_code_length(service, world):
    world.join(10)
    service.repo.set_code_length(CodeLength(minimum=8, maximum=8))
    report = await world.give(10, "a" * 7, "a" * 8, "a" * 9)
    assert [outcome for _, outcome in report.lines] == [
        Outcome.INVALID,
        Outcome.ACCEPTED,
        Outcome.INVALID,
    ]


async def test_redelivered_message_is_not_counted_twice(service, world):
    await world.debtor(10, "aaaa01")
    for _ in range(2):
        report = await service.submit_codes(10, ["bbbb01"], update_id=5)
        assert report.count(Outcome.ACCEPTED) == 1
    assert world.user(10).debt_count == 1


async def test_contribution_before_receiving_does_not_reduce_debt(service, world):
    world.join(10)
    await world.give(10, "bbbb01", "bbbb02")
    assert world.code("bbbb01").credited is False
    await service.request_code(10)
    assert world.user(10).debt_count == 2


# --- broken codes ---


async def test_broken_code_is_replaced_and_admin_alerted(service, world, notifier):
    await world.debtor(20, "aaaa01")
    await world.give(20, "bbbb01")
    world.join(10)
    await service.request_code(10)
    await world.give(ADMIN, "cccc01")

    assert await service.report_broken(10, "bbbb01") is ReportOutcome.REPLACING
    code = world.code("bbbb01")
    assert (code.status, code.reported_by) == (CodeStatus.BROKEN, 10)
    user = world.user(10)
    assert (user.claimed_code_id, user.debt_count) == ("cccc01", 2)
    assert (user.replacement_count, user.replacement_pending) == (1, False)
    alert = notifier.to(ADMIN)[-1]
    assert "bbbb01" in alert and "@user20" in alert and "@user10" in alert


async def test_replacement_goes_before_the_ordinary_queue(service, world):
    await world.debtor(10, "aaaa01")
    world.join(11)
    await service.request_code(11)
    await service.report_broken(10, "aaaa01")
    assert service.place_in_queue(world.user(10)) == 1
    await world.give(ADMIN, "cccc01")
    assert world.user(10).claimed_code_id == "cccc01"
    assert world.user(11).status is UserStatus.IN_QUEUE


@pytest.mark.parametrize(
    ("returned", "status", "debt"),
    [(["bbbb01"], UserStatus.DEBTOR, 1), (["bbbb01", "bbbb02"], UserStatus.CLEARED, 0)],
)
async def test_replacement_keeps_what_was_already_returned(service, world, returned, status, debt):
    await world.debtor(10, "aaaa01")
    await world.give(10, *returned)
    await service.report_broken(10, "aaaa01")
    user = world.user(10)
    assert user.claimed_code_id == "bbbb01"
    assert (user.status, user.debt_count) == (status, debt)


async def test_button_under_old_code_does_nothing(service, world):
    await world.debtor(10, "aaaa01")
    await world.give(ADMIN, "cccc01")
    await service.report_broken(10, "aaaa01")
    assert await service.report_broken(10, "aaaa01") is ReportOutcome.NOT_CURRENT
    assert world.code("cccc01").status is CodeStatus.CLAIMED


async def test_foreign_code_cannot_be_reported(service, world):
    await world.debtor(10, "aaaa01")
    await world.debtor(11, "aaaa02")
    assert await service.report_broken(11, "aaaa01") is ReportOutcome.NOT_CURRENT


async def test_report_window(service, world, clock):
    await world.debtor(10, "aaaa01")
    clock.advance(hours=25)
    assert await service.report_broken(10, "aaaa01") is ReportOutcome.EXPIRED


async def test_replacement_limit_and_manual_replacement(service, world, notifier):
    await world.debtor(10, "aaaa01")
    await world.give(ADMIN, "cccc01", "cccc02")
    await service.report_broken(10, "aaaa01")
    assert await service.report_broken(10, "cccc01") is ReportOutcome.SENT_TO_ADMIN
    alerts = len(notifier.to(ADMIN))
    assert await service.report_broken(10, "cccc01") is ReportOutcome.ALREADY_SENT
    assert len(notifier.to(ADMIN)) == alerts
    assert world.user(10).claimed_code_id == "cccc01"

    assert await service.replace_by_admin(10)
    assert world.user(10).claimed_code_id == "cccc02"
    assert world.code("cccc01").status is CodeStatus.BROKEN


async def test_blocked_user_keeps_the_right_to_replacement(service, world, notifier):
    await world.debtor(10, "aaaa01")
    await world.give(10, "bbbb01")
    await service.request_code(10)
    notifier.results[10] = Delivery.BLOCKED
    await service.report_broken(10, "aaaa01")
    user = world.user(10)
    assert (user.status, user.replacement_pending) == (UserStatus.NEW, True)
    assert (user.debt_on_claim, user.replacement_count) == (1, 0)
    notifier.results.clear()
    await service.request_code(10)
    assert (world.user(10).claimed_code_id, world.user(10).debt_count) == ("bbbb01", 1)


async def test_author_gets_debt_back_once(service, world, notifier):
    await world.debtor(20, "aaaa01")
    await world.give(20, "bbbb01", "bbbb02")
    world.join(10)
    await service.request_code(10)
    assert await service.penalize_author("bbbb01") is False  # not reported yet
    await service.report_broken(10, "bbbb01")
    assert await service.penalize_author("bbbb01") is True
    assert await service.penalize_author("bbbb01") is False
    author = world.user(20)
    assert (author.status, author.debt_count) == (UserStatus.DEBTOR, 1)
    assert author.debt_since is not None
    assert "bbbb01" in notifier.to(20)[-1]


async def test_uncredited_code_gives_no_penalty(service, world):
    await world.debtor(10, "aaaa01")
    await service.report_broken(10, "aaaa01")
    assert await service.penalize_author("aaaa01") is False


# --- moderation ---


async def test_ban_removes_from_queue_and_unban_allows_again(service, world):
    world.join(10)
    await service.request_code(10)
    assert service.ban(10)
    assert service.repo.count_waiting() == 0
    await world.give(ADMIN, "aaaa01")
    assert world.user(10).status is UserStatus.BANNED
    assert service.unban(10).status is UserStatus.NEW
    await service.request_code(10)
    assert world.user(10).claimed_code_id == "aaaa01"


async def test_ban_keeps_debt(service, world):
    await world.debtor(10, "aaaa01")
    service.ban(10)
    assert list(service.repo.iter_debtors()) == []
    service.unban(10)
    user = world.user(10)
    assert (user.status, user.debt_count) == (UserStatus.DEBTOR, 2)
    assert user.debt_since is not None


def test_admin_cannot_be_banned(service, world):
    world.join(ADMIN)
    assert service.ban(ADMIN) is False


async def test_forgive_and_set_debt(service, world):
    await world.debtor(10, "aaaa01")
    assert await service.forgive(10)
    assert world.user(10).status is UserStatus.CLEARED
    assert await service.set_debt(10, 1)
    assert [user.debt_count for user in service.repo.iter_debtors()] == [1]
    world.join(11)
    assert await service.set_debt(11, 1) is False


# --- profile, import, statistics ---


def test_user_without_username_is_stored_and_unblocked(service, world):
    service.touch(10, None, "Имя")
    assert world.user(10).username is None
    service.change_user(10, lambda user: setattr(user, "bot_blocked", True) or True)
    service.touch(10, None, "Имя")
    assert world.user(10).bot_blocked is False


def test_find_users(service, world):
    world.join(10)
    assert [user.user_id for user in service.find_users("@USER10")] == [10]
    assert [user.user_id for user in service.find_users("10")] == [10]
    service.touch(10, "renamed", "Name")
    assert service.find_users("user10") == []


async def test_imported_used_codes_cannot_be_returned(service, world):
    report = service.import_used(ADMIN, ["AAAA01", "aaaa01", "?"], 1)
    assert [outcome for _, outcome in report.lines] == [
        Outcome.ACCEPTED,
        Outcome.DUPLICATE,
        Outcome.INVALID,
    ]
    assert service.repo.count_available() == 0
    world.join(10)
    result = await world.give(10, "aaaa01")
    assert result.count(Outcome.DUPLICATE) == 1


async def test_stats(service, world):
    await world.debtor(10, "aaaa01")
    await world.give(ADMIN, "aaaa02")
    stats = service.stats()
    assert (stats.available, stats.waiting) == (1, 0)
    assert stats.codes[CodeStatus.CLAIMED] == 1
    assert stats.users[UserStatus.DEBTOR] == 1
