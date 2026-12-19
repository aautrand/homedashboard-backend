from contextlib import ExitStack
from datetime import datetime, time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask

from dashboard.src.prints.daily_receipt import DINNER_TITLE
from dashboard.src.prints.demo_receipt import (
    DEFAULTS,
    DemoReceiptError,
    build_demo_receipt,
)
from dashboard.src.prints.orchestration import print_tasks
from dashboard.src.prints.receipts.formatter import RECEIPT_WIDTH

NOW = datetime(2026, 12, 16, 7, 0)


class TestDefaults:

    def test_every_section_has_sample_data(self):
        receipt = build_demo_receipt(now=NOW)
        assert list(receipt) == [
            "title",
            "",
            DINNER_TITLE,
            "Weather",
            " Birthdays ",
            " All Day Events ",
            " Calendar ",
            " Routines ",
            " Reminders ",
            " To Do ",
            " Today's Study ",
        ]

    def test_events_are_split_and_sorted_like_real_ones(self):
        receipt = build_demo_receipt(now=NOW)
        assert receipt[" Birthdays "] == ["Mia"]
        assert receipt[" All Day Events "] == ["-Farmers market"]
        assert receipt[" Calendar "] == [
            "*09:30 - Dentist appointment",
            "*12:00 - Lunch with Sam",
            "*18:30 - Book club",
        ]

    def test_weather_uses_the_real_formatter(self):
        receipt = build_demo_receipt(now=NOW)
        assert receipt["Weather"][0] == "Current:               18C / 64F"
        assert receipt["Weather"][-1] == "Forecast Conditions:   clear sky"

    def test_quotes_are_centred(self):
        receipt = build_demo_receipt(now=NOW)
        assert any(
            line.strip() == '"Make it work, make it right, make it fast."'
            for line in receipt[""]
        )
        assert all(
            line == line.strip().center(RECEIPT_WIDTH).rstrip() for line in receipt[""]
        )

    def test_pop_quiz_only_when_enabled(self):
        assert " Pop Quiz " not in build_demo_receipt(now=NOW)
        receipt = build_demo_receipt(include_pop_quiz=True, now=NOW)
        assert receipt[" Pop Quiz "] == [f"[] {q}" for q in DEFAULTS["pop_quiz"]]

    def test_defaults_are_not_mutated(self):
        build_demo_receipt({"todos": ["x"]}, now=NOW)
        assert DEFAULTS["todos"] == [
            "Buy milk",
            "Fix the bike light",
            "Reply to Jordan",
        ]


class TestOverrides:

    def test_replaces_a_section(self):
        receipt = build_demo_receipt({"todos": ["Film the intro"]}, now=NOW)
        assert receipt[" To Do "] == ["[ ] 1 Film the intro"]
        # Untouched sections keep their sample data.
        assert receipt[" Reminders "] == ["o Renew library books"]

    def test_empty_list_removes_a_section(self):
        receipt = build_demo_receipt({"routines": [], "events": []}, now=NOW)
        for title in (" Routines ", " Birthdays ", " All Day Events ", " Calendar "):
            assert title not in receipt

    def test_null_quotes_and_study_remove_their_sections(self):
        receipt = build_demo_receipt(
            {"quote": None, "pinned_quote": None, "study": None}, now=NOW
        )
        assert "" not in receipt
        assert " Today's Study " not in receipt

    def test_weather_is_merged_with_defaults(self):
        receipt = build_demo_receipt({"weather": {"conditions": "snow"}}, now=NOW)
        assert receipt["Weather"][0] == "Current:               18C / 64F"
        assert receipt["Weather"][-1] == "Forecast Conditions:   snow"

    @pytest.mark.parametrize(
        "overrides, message",
        [
            ([], "Body must be a JSON object"),
            ({"nope": 1}, "Unknown keys: nope"),
            ({"todos": "Buy milk"}, "todos must be a list of strings"),
            ({"todos": [1]}, "todos must be a list of strings"),
            ({"quote": "text"}, "quote must be null or an object with a text string"),
            ({"quote": {"text": "a", "author": 3}}, "quote.author must be a string"),
            ({"weather": []}, "weather must be an object"),
            ({"weather": {"wind": 3}}, "Unknown weather keys: wind"),
            ({"weather": {"temp_c": "hot"}}, "weather.temp_c must be a number"),
            ({"weather": {"temp_c": True}}, "weather.temp_c must be a number"),
            ({"weather": {"conditions": 1}}, "weather.conditions must be a string"),
            ({"events": {}}, "events must be a list"),
            ({"events": [{"time": "09:00"}]}, "each event needs a summary string"),
            ({"events": [{"summary": "x", "time": "9am"}]}, "event time must be HH:MM"),
            ({"study": 3}, "study must be a string or null"),
        ],
    )
    def test_invalid(self, overrides, message):
        with pytest.raises(DemoReceiptError, match=f"^{message}$"):
            build_demo_receipt(overrides, now=NOW)


class TestSameAsRealPrint:
    """The demo and GET /tasks/print must print the same thing for the same data."""

    def _real_receipt(self):
        def quote(value, quote_id):
            return SimpleNamespace(id=quote_id, **value)

        def event(value):
            at = time.min
            if value.get("time"):
                at = datetime.strptime(value["time"], "%H:%M").time()
            return SimpleNamespace(
                summary=value["summary"], start_time=datetime.combine(NOW.date(), at)
            )

        weather = DEFAULTS["weather"]
        patches = {
            "datetime": MagicMock(now=MagicMock(return_value=NOW)),
            "QuoteManager": MagicMock(
                return_value=MagicMock(
                    get_random_quote=MagicMock(
                        return_value=quote(DEFAULTS["quote"], 1)
                    ),
                    get_pinned_quote=MagicMock(
                        return_value=quote(DEFAULTS["pinned_quote"], 2)
                    ),
                )
            ),
            "get_weather_client": MagicMock(),
            "OpenWeather": MagicMock(
                from_current_and_forecast=MagicMock(
                    return_value=SimpleNamespace(
                        weather=[SimpleNamespace(description=weather["conditions"])],
                        main=SimpleNamespace(temp=weather["temp_c"]),
                        daily_min_temp=weather["min_c"],
                        daily_max_temp=weather["max_c"],
                    )
                )
            ),
            "CalendarEventManager": MagicMock(
                return_value=MagicMock(
                    get_events_for_date=MagicMock(
                        return_value=[event(e) for e in DEFAULTS["events"]]
                    )
                )
            ),
            "RoutineTaskManager": MagicMock(
                return_value=MagicMock(
                    get_tasks_for_date=MagicMock(
                        return_value=[
                            SimpleNamespace(id=i, title=t, interval_days=None)
                            for i, t in enumerate(DEFAULTS["routines"])
                        ]
                    )
                )
            ),
            "ReminderManager": MagicMock(
                return_value=MagicMock(
                    get_active_reminders=MagicMock(
                        return_value=[
                            SimpleNamespace(id=i, title=t)
                            for i, t in enumerate(DEFAULTS["reminders"])
                        ]
                    )
                )
            ),
            "TodoManager": MagicMock(
                return_value=MagicMock(
                    get_active_todos=MagicMock(
                        return_value=[
                            SimpleNamespace(id=i, title=t)
                            for i, t in enumerate(DEFAULTS["todos"], start=1)
                        ]
                    )
                )
            ),
            "SubjectManager": MagicMock(
                return_value=MagicMock(
                    get_subjects_for_study_today=MagicMock(
                        return_value=[SimpleNamespace(id=1, name=DEFAULTS["study"])]
                    )
                )
            ),
            "CardManager": MagicMock(
                return_value=MagicMock(
                    get_non_grokked_cards=MagicMock(
                        return_value=[
                            SimpleNamespace(title=t) for t in DEFAULTS["pop_quiz"]
                        ]
                    )
                )
            ),
        }

        app = Flask(__name__)
        app.config.update(
            LAT_LONG="0,0", MAIN_CALENDAR="Home", DAILY_PRINT_POP_QUIZ=True
        )
        with app.test_request_context():
            from flask import request

            request.db = MagicMock()
            with ExitStack() as stack:
                for name, mock in patches.items():
                    stack.enter_context(
                        patch(f"dashboard.src.prints.orchestration.{name}", mock)
                    )
                return print_tasks()

    def test_identical_receipts(self):
        demo = build_demo_receipt(include_pop_quiz=True, now=NOW)
        real = self._real_receipt()
        assert list(demo) == list(real)
        assert demo == real
