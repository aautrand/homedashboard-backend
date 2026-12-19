"""
Layout of the daily receipt, separated from gathering its data.

`build_daily_receipt()` is pure: it takes already-gathered content and decides
section order, titles, bullets and which sections are skipped when empty. Both
the real print (`orchestration.print_tasks`) and the demo print
(`demo_receipt`) go through it, so they cannot drift apart.
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import List, Optional, Tuple

from dashboard.src.prints.receipts.formatter import RECEIPT_WIDTH, ReceiptFormatter
from dashboard.src.prints.receipts.section import MultiElementSection

DINNER_TITLE = " Tonight's Dinner "
# A blank line, then a full-width line to write the dinner on by hand.
DINNER_LINES = ["", "_" * RECEIPT_WIDTH]


@dataclass
class DailyReceiptContent:
    """Everything the daily receipt shows, already reduced to text.

    An empty list skips its section, except weather and Tonight's Dinner,
    which always print.
    """

    # Centred lines from PrintManager.extract_quotes().
    quote_lines: List[str] = field(default_factory=list)
    # Lines from PrintManager.extract_weather().
    weather_lines: List[str] = field(default_factory=list)
    birthdays: List[str] = field(default_factory=list)
    all_day_events: List[str] = field(default_factory=list)
    # (HH:MM, summary), sorted by time.
    timed_events: List[Tuple[str, str]] = field(default_factory=list)
    routines: List[str] = field(default_factory=list)
    reminders: List[str] = field(default_factory=list)
    # (id, title), so a todo can be completed or edited by the printed id.
    todos: List[Tuple[int, str]] = field(default_factory=list)
    study_subjects: List[str] = field(default_factory=list)
    pop_quiz: List[str] = field(default_factory=list)


def build_daily_receipt(
    content: DailyReceiptContent, dt: Optional[datetime] = None
) -> dict:
    """Lay out the daily receipt. Returns the dict published to `text_print`."""
    receipt_formatter = ReceiptFormatter(dt)

    # Quotes first, so they print directly under the date header.
    if content.quote_lines:
        receipt_formatter.add_section(
            MultiElementSection(title="", items=content.quote_lines, bullet="")
        )

    # Filled in by hand in the morning, so anything to defrost comes out in time.
    receipt_formatter.add_section(
        MultiElementSection(title=DINNER_TITLE, items=DINNER_LINES, bullet="")
    )

    receipt_formatter.add_section(
        MultiElementSection(title="Weather", items=content.weather_lines, bullet="")
    )

    if content.birthdays:
        receipt_formatter.add_section(
            MultiElementSection(" Birthdays ", content.birthdays)
        )

    if content.all_day_events:
        receipt_formatter.add_section(
            MultiElementSection(" All Day Events ", content.all_day_events, bullet="-")
        )

    if content.timed_events:
        receipt_formatter.add_section(
            MultiElementSection(
                " Calendar ",
                content.timed_events,
                bullet="*",
                formatter=lambda t: f"{t[0]} - {t[1]}",
            )
        )

    if content.routines:
        receipt_formatter.add_section(
            MultiElementSection(
                " Routines ",
                [f"[ ] {title}" for title in content.routines],
                bullet="",
            )
        )

    if content.reminders:
        receipt_formatter.add_section(
            MultiElementSection(" Reminders ", content.reminders, bullet="o ")
        )

    if content.todos:
        receipt_formatter.add_section(
            MultiElementSection(
                " To Do ",
                content.todos,
                bullet="[ ] ",
                formatter=lambda t: f"{t[0]} {t[1]}",
            )
        )

    if content.study_subjects:
        receipt_formatter.add_section(
            MultiElementSection(
                " Today's Study ",
                [f"Study: {name}" for name in content.study_subjects],
                bullet="*",
            )
        )

    if content.pop_quiz:
        receipt_formatter.add_section(
            MultiElementSection(" Pop Quiz ", content.pop_quiz, bullet="[] ")
        )

    return receipt_formatter.build()
