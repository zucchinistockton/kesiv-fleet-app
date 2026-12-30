"""Renewal dates. A contract keeps its day of month: Jan 31 -> Feb 28 -> Mar 31, no drift."""

from __future__ import annotations

import calendar
import datetime as dt
from zoneinfo import ZoneInfo

CYCLE_MONTHS = {
    "monthly": 1,
    "quarterly": 3,
    "semiannual": 6,
    "annual": 12,
    "biennial": 24,
    "triennial": 36,
}
CYCLES = (*CYCLE_MONTHS, "one_time", "free")


END_OF_DAY = dt.time(23, 59, 59)


def today_in(tz: str) -> dt.date:
    return dt.datetime.now(ZoneInfo(tz)).date()


def in_zone(moment: dt.datetime, tz: str) -> dt.datetime:
    """A time without a zone is the owner's local time."""
    zone = ZoneInfo(tz)
    return moment.astimezone(zone) if moment.tzinfo else moment.replace(tzinfo=zone)


def add_months(day: dt.date, months: int, anchor_day: int | None = None) -> dt.date:
    index = day.year * 12 + day.month - 1 + months
    year, month = index // 12, index % 12 + 1
    last = calendar.monthrange(year, month)[1]
    return dt.date(year, month, min(anchor_day or day.day, last))


def next_period(due: dt.date, cycle: str, anchor_day: int | None) -> dt.date | None:
    months = CYCLE_MONTHS.get(cycle)
    return add_months(due, months, anchor_day) if months else None


def first_due_after(start: dt.date, cycle: str, today: dt.date) -> dt.date | None:
    """First renewal on or after today for a contract that began on ``start``."""
    months = CYCLE_MONTHS.get(cycle)
    if not months:
        return None
    n = 1
    while (due := add_months(start, n * months, start.day)) < today:
        n += 1
    return due


def anchor_for(due: dt.date | None, start: dt.date | None) -> int | None:
    """Day of month to return to after a short month, taken from the start date if it agrees."""
    if due is None:
        return None
    if start and min(start.day, calendar.monthrange(due.year, due.month)[1]) == due.day:
        return start.day
    return due.day
