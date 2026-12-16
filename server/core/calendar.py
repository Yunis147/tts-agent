from datetime import UTC, date, datetime, timedelta
import re

DateBounds = tuple[date, date]
_DAY = timedelta(days=1)
_ROLLING = re.compile(r"\b(?:last|past) ([1-9][0-9]{0,3}) days?\b", re.IGNORECASE)


def utc_today() -> date:
    return datetime.now(UTC).date()


def relative_dates(today: date, text: str = "") -> dict[str, DateBounds]:
    monday = today - timedelta(days=today.weekday())
    month = today.replace(day=1)
    next_month = (month + timedelta(days=32)).replace(day=1)
    year = today.replace(month=1, day=1)
    periods = {
        "today": (today, today + _DAY),
        "yesterday": (today - _DAY, today),
        "this week": (monday, monday + timedelta(days=7)),
        "last week": (monday - timedelta(days=7), monday),
        "this month": (month, next_month),
        "last month": ((month - _DAY).replace(day=1), month),
        "this year": (year, year.replace(year=year.year + 1)),
        "last year": (year.replace(year=year.year - 1), year),
    }
    for phrase in _ROLLING.finditer(text):
        periods[phrase[0].casefold()] = (today - timedelta(days=int(phrase[1])), today)
    return periods


def mentioned_dates(today: date, text: str) -> set[DateBounds]:
    return {
        bounds for label, bounds in relative_dates(today, text).items()
        if re.search(rf"\b{re.escape(label)}\b", text, re.IGNORECASE)
    }


def calendar_context(today: date, text: str) -> dict[str, object]:
    return {
        "today": today.isoformat(),
        "timezone": "UTC",
        "week_starts": "Monday",
        "rolling_days": "Complete days preceding today",
        "ranges_start_inclusive_end_exclusive": {
            name: (start.isoformat(), end.isoformat())
            for name, (start, end) in relative_dates(today, text).items()
            if re.search(rf"\b{re.escape(name)}\b", text, re.IGNORECASE)
        },
    }
