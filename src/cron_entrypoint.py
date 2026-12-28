"""AWS Lambda handler for the daily reminder schedule."""

from typing import Any

from app import event_loop, get_app
from services.reminder_service import ReminderService


def handler(event: dict[str, Any], context: Any) -> dict[str, int]:
    reminders = ReminderService(get_app().service)
    return {"sent": event_loop().run_until_complete(reminders.run())}
