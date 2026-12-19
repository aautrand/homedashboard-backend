from datetime import datetime

from dashboard.src.prints.daily_receipt import (
    DINNER_LINES,
    DINNER_TITLE,
    DailyReceiptContent,
    build_daily_receipt,
)

NOW = datetime(2026, 12, 16, 7, 0)


def _full_content():
    return DailyReceiptContent(
        quote_lines=["", "   quote", ""],
        weather_lines=["Current: 18C"],
        birthdays=["Mia"],
        all_day_events=["Farmers market"],
        timed_events=[("09:30", "Dentist")],
        routines=["Water the plants"],
        reminders=["Renew library books"],
        todos=[(12, "Buy milk")],
        study_subjects=["Spanish verbs"],
        pop_quiz=["Capital of Australia?"],
    )


class TestBuildDailyReceipt:

    def test_section_order(self):
        receipt = build_daily_receipt(_full_content(), NOW)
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
            " Pop Quiz ",
        ]

    def test_empty_content_keeps_dinner_and_weather_only(self):
        receipt = build_daily_receipt(DailyReceiptContent(), NOW)
        assert list(receipt) == ["title", DINNER_TITLE, "Weather"]
        assert receipt[DINNER_TITLE] == DINNER_LINES
        assert receipt["Weather"] == []

    def test_title_is_the_date(self):
        receipt = build_daily_receipt(DailyReceiptContent(), NOW)
        assert receipt["title"] == "  Dec 16, 2026  "

    def test_line_formats(self):
        receipt = build_daily_receipt(_full_content(), NOW)
        assert receipt[""] == ["", "   quote", ""]
        assert receipt["Weather"] == ["Current: 18C"]
        assert receipt[" Birthdays "] == ["Mia"]
        assert receipt[" All Day Events "] == ["-Farmers market"]
        assert receipt[" Calendar "] == ["*09:30 - Dentist"]
        assert receipt[" Routines "] == ["[ ] Water the plants"]
        assert receipt[" Reminders "] == ["o Renew library books"]
        assert receipt[" To Do "] == ["[ ] 12 Buy milk"]
        assert receipt[" Today's Study "] == ["*Study: Spanish verbs"]
        assert receipt[" Pop Quiz "] == ["[] Capital of Australia?"]
