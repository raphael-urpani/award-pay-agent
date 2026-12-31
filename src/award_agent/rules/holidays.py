"""Holiday calendar: Victorian public holidays from the .ics file.

Design: docs/design/rules-engine.md section 5.

Load once with load_public_holidays() and pass the HolidayCalendar in.
Lookups never read files. The .ics file is read with a small parser below:
it only needs all-day events with a date, a name and a description, so no
extra package is used.
"""

import re
from datetime import date, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Self

from pydantic import PrivateAttr, model_validator

from award_agent.rules.models import DayKind, Frozen

AFL_FRIDAY = "Friday before the AFL Grand Final"

# Decision 17. When Australia Day falls on a weekend, the Monday *replaces* it,
# but the .ics file still lists the weekend date. These are not holidays.
REPLACED_DATES: frozenset[date] = frozenset(
    {
        date(
            2019, 1, 26
        ),  # Sat. ics: "26 Jan is a Saturday, hence Monday is the public holiday"
        date(
            2020, 1, 26
        ),  # Sun. ics: "26 Jan is a Sunday, hence Monday is a public holiday"
        date(2025, 1, 26),  # Sun. ics: "the public holiday is on the following Monday"
    }
)

# Decision 7. In a year whose AFL Friday entry is a placeholder (not a Friday),
# every Friday in these months might be the holiday. October is included
# because the 2020 date (23 October) shows it can move.
UNCONFIRMED_MONTHS = (9, 10)

FRIDAY, SATURDAY, SUNDAY = 4, 5, 6


class HolidayDataError(Exception):
    """The .ics data is malformed or inconsistent. Fix the data, not the call.

    Not a ValueError, so Pydantic does not wrap it in a ValidationError.
    """


class HolidayStatus(StrEnum):
    HOLIDAY = "holiday"
    NOT_HOLIDAY = "not_holiday"
    UNCONFIRMED = "unconfirmed"  # might be a holiday; the data can't say
    NO_DATA = "no_data"  # outside the years the file covers


class HolidayEntry(Frozen):
    """One event from the .ics file, exactly as listed."""

    date: date
    name: str
    description: str = ""


# --- Parser --------------------------------------------------------------------

_ESCAPES = re.compile(r"\\([\\;,nN])")


def _unescape(value: str) -> str:
    """iCalendar text escapes: \\, \\; \\\\ and \\n (newline)."""
    return _ESCAPES.sub(lambda m: "\n" if m.group(1) in "nN" else m.group(1), value)


def _date(value: str, where: str) -> date:
    if not re.fullmatch(r"\d{8}", value):
        raise HolidayDataError(f"{where}: expected an all-day date, got {value!r}")
    return date(int(value[:4]), int(value[4:6]), int(value[6:]))


def parse_ics(text: str) -> list[HolidayEntry]:
    """Read every VEVENT as a one-day HolidayEntry.

    Raises HolidayDataError on anything this parser does not handle (events
    without a date, events longer than one day), rather than guessing.
    """
    # Line endings may be CRLF. A line starting with a space or tab continues
    # the previous one ("folding").
    text = text.replace("\r\n", "\n")
    text = re.sub(r"\n[ \t]", "", text)

    entries: list[HolidayEntry] = []
    event: dict[str, str] | None = None
    for number, line in enumerate(text.split("\n"), start=1):
        if line == "BEGIN:VEVENT":
            event = {}
        elif line == "END:VEVENT":
            if event is None:
                raise HolidayDataError(f"line {number}: END:VEVENT without BEGIN")
            entries.append(_entry(event, number))
            event = None
        elif event is not None and ":" in line:
            name_and_params, value = line.split(":", 1)
            event[name_and_params.split(";", 1)[0].upper()] = value
    if event is not None:
        raise HolidayDataError("file ends inside a VEVENT")
    return entries


def _entry(event: dict[str, str], line: int) -> HolidayEntry:
    where = f"event ending on line {line}"
    if "DTSTART" not in event:
        raise HolidayDataError(f"{where}: no DTSTART")
    if "SUMMARY" not in event:
        raise HolidayDataError(f"{where}: no SUMMARY")
    start = _date(event["DTSTART"], where)
    if "DTEND" in event and _date(event["DTEND"], where) != start + timedelta(days=1):
        raise HolidayDataError(f"{where}: holidays must last one day")
    return HolidayEntry(
        date=start,
        name=_unescape(event["SUMMARY"]).strip(),
        description=_unescape(event.get("DESCRIPTION", "")).strip(),
    )


# --- Calendar ------------------------------------------------------------------


class HolidayCalendar(Frozen):
    """Public holidays, with the rules for decisions 7 and 17 applied."""

    entries: tuple[HolidayEntry, ...]

    _holidays: frozenset[date] = PrivateAttr()
    _unconfirmed_years: frozenset[int] = PrivateAttr()
    _first_year: int = PrivateAttr()
    _last_year: int = PrivateAttr()

    @model_validator(mode="after")
    def _index(self) -> Self:
        if not self.entries:
            raise HolidayDataError("no holidays loaded")
        holidays: set[date] = set()
        unconfirmed: set[int] = set()
        for entry in self.entries:
            if entry.name == AFL_FRIDAY and entry.date.weekday() != FRIDAY:
                unconfirmed.add(entry.date.year)  # placeholder date
            elif entry.date not in REPLACED_DATES:
                holidays.add(entry.date)
        years = [entry.date.year for entry in self.entries]
        self._holidays = frozenset(holidays)
        self._unconfirmed_years = frozenset(unconfirmed)
        self._first_year, self._last_year = min(years), max(years)
        return self

    def status(self, on: date) -> HolidayStatus:
        if not self._first_year <= on.year <= self._last_year:
            return HolidayStatus.NO_DATA
        if on in self._holidays:
            return HolidayStatus.HOLIDAY
        if (
            on.year in self._unconfirmed_years
            and on.month in UNCONFIRMED_MONTHS
            and on.weekday() == FRIDAY
        ):
            return HolidayStatus.UNCONFIRMED
        return HolidayStatus.NOT_HOLIDAY

    def day_kind(self, on: date) -> DayKind | None:
        """Which rate applies on this date, or None if the calendar can't say.

        Public holiday beats Saturday and Sunday (award cl. 24.3, decision 14).
        None means "unconfirmed" or "no data": the engine reports that as
        "can't check" rather than guessing.
        """
        status = self.status(on)
        if status is HolidayStatus.HOLIDAY:
            return DayKind.PUBLIC_HOLIDAY
        if status is not HolidayStatus.NOT_HOLIDAY:
            return None
        if on.weekday() == SUNDAY:
            return DayKind.SUNDAY
        if on.weekday() == SATURDAY:
            return DayKind.SATURDAY
        return DayKind.WEEKDAY


def load_public_holidays(path: Path) -> HolidayCalendar:
    """Read the .ics file into a HolidayCalendar."""
    return HolidayCalendar(entries=tuple(parse_ics(path.read_text(encoding="utf-8"))))
