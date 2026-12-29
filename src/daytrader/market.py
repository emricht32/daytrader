"""US equity market clock helpers (regular session only, holidays ignored)."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
OPEN = time(9, 30)
CLOSE = time(16, 0)


def _minute_of_day(t: time) -> int:
    return t.hour * 60 + t.minute


def minutes_since_open(ts: datetime) -> int:
    return _minute_of_day(ts.astimezone(ET).time()) - _minute_of_day(OPEN)


def minutes_until_close(ts: datetime) -> int:
    return _minute_of_day(CLOSE) - _minute_of_day(ts.astimezone(ET).time())


def trading_day(ts: datetime) -> date:
    return ts.astimezone(ET).date()


def business_days_back(day: date, count: int) -> date:
    """The weekday ``count`` business days before ``day``."""
    current = day
    while count > 0:
        current -= timedelta(days=1)
        if current.weekday() < 5:
            count -= 1
    return current
