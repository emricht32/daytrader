"""Tiny bar factory shared by tests."""

from __future__ import annotations

from datetime import date, datetime, time

from daytrader.market import ET
from daytrader.models import Bar

MONDAY = date(2026, 1, 5)


def make_bar(hhmm: str, o: float, h: float, l: float, c: float, *, symbol: str = "TEST", day: date = MONDAY) -> Bar:
    hour, minute = map(int, hhmm.split(":"))
    return Bar(symbol, datetime.combine(day, time(hour, minute), ET), o, h, l, c, 1_000)


def at(hhmm: str, day: date = MONDAY) -> datetime:
    hour, minute = map(int, hhmm.split(":"))
    return datetime.combine(day, time(hour, minute), ET)


def minutes(start: str, end: str) -> list[str]:
    """Every HH:MM from start (inclusive) to end (exclusive)."""
    sh, sm = map(int, start.split(":"))
    eh, em = map(int, end.split(":"))
    return [f"{m // 60:02d}:{m % 60:02d}" for m in range(sh * 60 + sm, eh * 60 + em)]
