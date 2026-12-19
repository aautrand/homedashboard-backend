"""
The daily receipt with sample data, for demos and filming.

It goes through the same layout as the real print (`build_daily_receipt`) and
the same PrintManager helpers for quotes, weather and events, so it looks
exactly like it. It reads nothing from the database or outside services and
changes no state: no calendar sync, no quote rotation, nothing marked shown.

Any section can be replaced through `overrides` (the request body of
`POST /tasks/print/demo`). See `DEFAULTS` for the shape of each key.
"""

from copy import deepcopy
from datetime import date, datetime, time
from types import SimpleNamespace
from typing import Optional

from dashboard.src.prints.daily_receipt import DailyReceiptContent, build_daily_receipt
from dashboard.src.prints.print_manager import PrintManager

DEFAULTS = {
    "quote": {
        "text": "The best way to predict the future is to invent it.",
        "author": "Alan Kay",
    },
    "pinned_quote": {
        "text": "Make it work, make it right, make it fast.",
        "author": "Kent Beck",
    },
    "weather": {"temp_c": 18, "min_c": 9, "max_c": 21, "conditions": "clear sky"},
    # No "time" means an all-day event. A summary containing "birthday" goes
    # to the Birthdays section, as with real calendar events.
    "events": [
        {"summary": "Mia's Birthday"},
        {"summary": "Farmers market"},
        {"time": "09:30", "summary": "Dentist appointment"},
        {"time": "12:00", "summary": "Lunch with Sam"},
        {"time": "18:30", "summary": "Book club"},
    ],
    "routines": ["Water the plants", "Take out the recycling"],
    "reminders": ["Renew library books"],
    "todos": ["Buy milk", "Fix the bike light", "Reply to Jordan"],
    "study": "Spanish verbs",
    # Printed only when DAILY_PRINT_POP_QUIZ is on, like the real receipt.
    "pop_quiz": [
        "What is the capital of Australia?",
        "What does HTTP status 202 mean?",
    ],
}

_STRING_LISTS = ("routines", "reminders", "todos", "pop_quiz")
_WEATHER_NUMBERS = ("temp_c", "min_c", "max_c")


class DemoReceiptError(ValueError):
    """The overrides are not valid. The message is safe to show the caller."""


def build_demo_receipt(
    overrides: Optional[dict] = None,
    include_pop_quiz: bool = False,
    now: Optional[datetime] = None,
) -> dict:
    """Build the daily receipt from sample data, with `overrides` applied."""
    now = now or datetime.now()
    data = _merge({} if overrides is None else overrides)
    today = now.date()

    content = DailyReceiptContent()
    content.quote_lines = PrintManager.extract_quotes(
        _quote(data["quote"]), _quote(data["pinned_quote"])
    )
    content.weather_lines = PrintManager.extract_weather(_weather(data["weather"]))

    events = [_event(e, today) for e in data["events"]]
    content.birthdays, others = PrintManager.extract_birthdays_from_db(events)
    content.all_day_events, content.timed_events = PrintManager.extract_events_from_db(
        others, today
    )

    content.routines = list(data["routines"])
    content.reminders = list(data["reminders"])
    # Sample todos have no real ids, so number them 1, 2, 3, ...
    content.todos = list(enumerate(data["todos"], start=1))
    content.study_subjects = [data["study"]] if data["study"] else []
    if include_pop_quiz:
        content.pop_quiz = list(data["pop_quiz"])

    return build_daily_receipt(content, now)


def _merge(overrides: dict) -> dict:
    if not isinstance(overrides, dict):
        raise DemoReceiptError("Body must be a JSON object")

    unknown = sorted(set(overrides) - set(DEFAULTS))
    if unknown:
        raise DemoReceiptError(f"Unknown keys: {', '.join(unknown)}")

    data = deepcopy(DEFAULTS)
    for key, value in overrides.items():
        if key in ("quote", "pinned_quote"):
            data[key] = _check_quote(key, value)
        elif key == "weather":
            data[key] = _check_weather(value)
        elif key == "events":
            data[key] = _check_events(value)
        elif key == "study":
            if value is not None and not isinstance(value, str):
                raise DemoReceiptError("study must be a string or null")
            data[key] = value
        elif key in _STRING_LISTS:
            if not isinstance(value, list) or not all(
                isinstance(v, str) for v in value
            ):
                raise DemoReceiptError(f"{key} must be a list of strings")
            data[key] = value
    return data


def _check_quote(key: str, value):
    if value is None:
        return None
    if not isinstance(value, dict) or not isinstance(value.get("text"), str):
        raise DemoReceiptError(f"{key} must be null or an object with a text string")
    author = value.get("author")
    if author is not None and not isinstance(author, str):
        raise DemoReceiptError(f"{key}.author must be a string")
    return {"text": value["text"], "author": author}


def _check_weather(value):
    if not isinstance(value, dict):
        raise DemoReceiptError("weather must be an object")
    unknown = sorted(set(value) - set(DEFAULTS["weather"]))
    if unknown:
        raise DemoReceiptError(f"Unknown weather keys: {', '.join(unknown)}")
    merged = {**DEFAULTS["weather"], **value}
    for key in _WEATHER_NUMBERS:
        number = merged[key]
        if isinstance(number, bool) or not isinstance(number, (int, float)):
            raise DemoReceiptError(f"weather.{key} must be a number")
    if not isinstance(merged["conditions"], str):
        raise DemoReceiptError("weather.conditions must be a string")
    return merged


def _check_events(value):
    if not isinstance(value, list):
        raise DemoReceiptError("events must be a list")
    for event in value:
        if not isinstance(event, dict) or not isinstance(event.get("summary"), str):
            raise DemoReceiptError("each event needs a summary string")
        if "time" in event and event["time"] is not None:
            try:
                datetime.strptime(event["time"], "%H:%M")
            except (TypeError, ValueError):
                raise DemoReceiptError("event time must be HH:MM") from None
    return value


def _quote(value):
    if not value:
        return None
    return SimpleNamespace(text=value["text"], author=value.get("author"))


def _weather(value):
    """The attributes PrintManager.extract_weather reads from OpenWeather."""
    return SimpleNamespace(
        weather=[SimpleNamespace(description=value["conditions"])],
        main=SimpleNamespace(temp=value["temp_c"]),
        daily_min_temp=value["min_c"],
        daily_max_temp=value["max_c"],
    )


def _event(value, today: date):
    """The attributes the PrintManager event helpers read from CalendarEvent.

    No time means midnight, which those helpers treat as all-day.
    """
    at = time.min
    if value.get("time"):
        at = datetime.strptime(value["time"], "%H:%M").time()
    return SimpleNamespace(
        summary=value["summary"], start_time=datetime.combine(today, at)
    )
