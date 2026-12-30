"""US equity market clock: regular session only, on the NYSE calendar.

Holidays follow NYSE rules (a Saturday holiday is observed Friday, a Sunday one Monday,
except New Year's Day on a Saturday, which isn't observed). Early closes are at 13:00.
One-off closures (national days of mourning, ...) must be added to SPECIAL_CLOSURES by hand.

Coverage: full-day closures are listed from 2001 on. Early-close rules are checked against
the 2025 and 2026 NYSE calendars only; older years may differ. A future one-off closure is
unknowable until announced: add it here when it is.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from functools import cache
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
OPEN = time(9, 30)
CLOSE = time(16, 0)
EARLY_CLOSE = time(13, 0)
SPECIAL_CLOSURES = frozenset({  # NYSE one-off full-day closures since 2001
    date(2001, 9, 11), date(2001, 9, 12), date(2001, 9, 13), date(2001, 9, 14),  # September 11 attacks
    date(2004, 6, 11),  # President Reagan's national day of mourning
    date(2007, 1, 2),  # President Ford's national day of mourning
    date(2012, 10, 29), date(2012, 10, 30),  # Hurricane Sandy
    date(2018, 12, 5),  # President George H. W. Bush's national day of mourning
    date(2025, 1, 9),  # President Carter's national day of mourning
})


def _minute_of_day(t: time) -> int:
    return t.hour * 60 + t.minute


def minutes_since_open(ts: datetime) -> int:
    return _minute_of_day(ts.astimezone(ET).time()) - _minute_of_day(OPEN)


def minutes_until_close(ts: datetime) -> int:
    local = ts.astimezone(ET)
    return _minute_of_day(session_close(local.date())) - _minute_of_day(local.time())


def et(day: date, wall: time) -> datetime:
    """``wall`` o'clock ET on ``day``."""
    return datetime.combine(day, wall, ET)


def trading_day(ts: datetime) -> date:
    return ts.astimezone(ET).date()


def is_trading_day(day: date) -> bool:
    return day.weekday() < 5 and day not in _holidays(day.year)


def session_close(day: date) -> time:
    return EARLY_CLOSE if day in _early_closes(day.year) else CLOSE


def business_days_back(day: date, count: int) -> date:
    """The trading day ``count`` trading days before ``day``."""
    return _days_back(day, count, is_trading_day)


def is_full_session(day: date) -> bool:
    """A trading day with the regular 16:00 close (not an early close)."""
    return is_trading_day(day) and session_close(day) == CLOSE


def full_sessions_back(day: date, count: int) -> date:
    """The full session ``count`` full sessions before ``day`` (early closes don't count)."""
    return _days_back(day, count, is_full_session)


def _days_back(day: date, count: int, counts: Callable[[date], bool]) -> date:
    current = day
    while count > 0:
        current -= timedelta(days=1)
        if counts(current):
            count -= 1
    return current


# -- calendar rules -------------------------------------------------------------------


@cache
def _holidays(year: int) -> frozenset[date]:
    fixed = [date(year, 7, 4), date(year, 12, 25)] + ([date(year, 6, 19)] if year >= 2022 else [])
    new_year = date(year, 1, 1)
    days = {
        *(_observed(d) for d in fixed),
        *([] if new_year.weekday() == 5 else [_observed(new_year)]),  # Saturday: not observed
        _nth_weekday(year, 1, 0, 3),  # Martin Luther King Jr. Day: 3rd Monday of January
        _nth_weekday(year, 2, 0, 3),  # Washington's Birthday: 3rd Monday of February
        _easter(year) - timedelta(days=2),  # Good Friday
        _nth_weekday(year, 5, 0, -1),  # Memorial Day: last Monday of May
        _nth_weekday(year, 9, 0, 1),  # Labor Day: 1st Monday of September
        _nth_weekday(year, 11, 3, 4),  # Thanksgiving: 4th Thursday of November
    }
    return frozenset(days | {d for d in SPECIAL_CLOSURES if d.year == year})


@cache
def _early_closes(year: int) -> frozenset[date]:
    candidates = [
        date(year, 7, 3),  # only when July 4 itself is the holiday (Tue-Fri)
        _nth_weekday(year, 11, 3, 4) + timedelta(days=1),  # day after Thanksgiving
        date(year, 12, 24),
    ]
    return frozenset(d for d in candidates if is_trading_day(d) and (d.month != 7 or d.weekday() < 4))


def _observed(day: date) -> date:
    return {5: day - timedelta(days=1), 6: day + timedelta(days=1)}.get(day.weekday(), day)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    """The ``n``-th ``weekday`` (Mon=0) of the month; n=-1 is the last one."""
    if n > 0:
        first = date(year, month, 1)
        return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))
    next_month = date(year + month // 12, month % 12 + 1, 1)
    last = next_month - timedelta(days=1)
    return last - timedelta(days=(last.weekday() - weekday) % 7)


def _easter(year: int) -> date:
    """Gregorian Easter Sunday (anonymous Gregorian algorithm)."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month, day = divmod(h + l - 7 * m + 114, 31)
    return date(year, month, day + 1)
