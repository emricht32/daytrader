"""Point-in-time per-symbol history built only from bars already seen (no lookahead).

The universe is whatever symbols are in the data: there is no historical membership list,
so a file of today's survivors carries survivorship bias. Only the filters (price, dollar
volume) are point-in-time.
"""

from __future__ import annotations

import statistics
from collections import defaultdict, deque
from datetime import date, timedelta

from daytrader.market import (
    OPEN, business_days_back, et, full_sessions_back, is_full_session, is_trading_day, session_close, trading_day,
)
from daytrader.models import Bar


class SessionSeries:
    """One value per symbol per trading day, keeping the last ``length`` days.

    ``full_sessions_only``: count only full (16:00-close) sessions. For a value that only
    exists on full sessions, like a 14:00-14:30 return, an early close is then not a gap."""

    def __init__(self, length: int, *, full_sessions_only: bool = False) -> None:
        self._length = length
        self._full_only = full_sessions_only
        self._back = full_sessions_back if full_sessions_only else business_days_back
        self._values: dict[str, deque[tuple[date, float]]] = defaultdict(lambda: deque(maxlen=length))

    def add(self, symbol: str, day: date, value: float) -> None:
        if not is_trading_day(day):
            raise ValueError(f"{symbol}: {day} is not a trading day")
        if self._full_only and not is_full_session(day):
            raise ValueError(f"{symbol}: {day} is not a full session")
        series = self._values[symbol]
        if series and series[-1][0] >= day:
            raise ValueError(f"{symbol}: {day} added after {series[-1][0]}")
        series.append((day, value))

    def window(self, symbol: str, today: date) -> list[float] | None:
        """The values of EXACTLY the ``length`` sessions before ``today``, or None if any of
        them is missing (a gap must not be papered over with older days)."""
        series = self._values.get(symbol)
        if not series or len(series) < self._length:
            return None
        expected = today
        for day, _ in reversed(series):  # every day, not just the ends: no session may be missing
            expected = self._back(expected, 1)
            if day != expected:
                return None
        return [value for _, value in series]


class DailyLiquidity:
    """Each symbol's prior close and median daily dollar volume, from minute bars.

    Only REGULAR-session bars count (09:30 to the close, 13:00 on early-close days):
    pre-market and after-hours volume is a different, thinner market. Dollar volume is the
    sum of close x volume over those bars, so it depends on the feed: SIP (consolidated)
    and IEX volumes are not interchangeable. The prior close is the close of the session's
    FINAL minute bar; a session whose bars stop early (a truncated file, a halt into the
    close) has no prior close. Call ``observe`` with every bar in time order; a session is
    final once a bar of a later day arrives.

    Prices are as the data has them: on split-adjusted data, a price floor compares against
    the ADJUSTED price, not what the stock traded at that day (dollar volume is unaffected)."""

    def __init__(self, sessions: int = 20) -> None:
        self._dollar_volume = SessionSeries(sessions)
        self._closes: dict[str, tuple[date, float]] = {}
        self._day: date | None = None
        self._today_volume: dict[str, float] = defaultdict(float)
        self._today_close: dict[str, float] = {}  # only from the session's final minute

    def observe(self, bar: Bar) -> None:
        day = trading_day(bar.ts)
        if day != self._day:  # ANY bar of a new day finalizes the last one, a pre-market bar too
            self._finish_day()
            self._day = day
        close = et(day, session_close(day))
        if not et(day, OPEN) <= bar.ts < close:
            return  # pre-market or after-hours: not counted
        self._today_volume[bar.symbol] += bar.close * bar.volume
        if bar.ts == close - timedelta(minutes=1):
            self._today_close[bar.symbol] = bar.close

    def median_dollar_volume(self, symbol: str, today: date) -> float | None:
        window = self._dollar_volume.window(symbol, today)
        return statistics.median(window) if window is not None else None

    def prior_close(self, symbol: str, today: date) -> float | None:
        """The close of the previous trading day's final minute (None if it has no such bar)."""
        day, close = self._closes.get(symbol, (None, None))
        return close if day == business_days_back(today, 1) else None

    def liquid(self, symbol: str, today: date, *, min_price: float, min_dollar_volume: float) -> bool:
        close, volume = self.prior_close(symbol, today), self.median_dollar_volume(symbol, today)
        return close is not None and volume is not None and close >= min_price and volume >= min_dollar_volume

    def _finish_day(self) -> None:
        if self._day is None:
            return
        for symbol, volume in self._today_volume.items():
            self._dollar_volume.add(symbol, self._day, volume)
        for symbol, close in self._today_close.items():
            self._closes[symbol] = (self._day, close)
        self._today_volume.clear()
        self._today_close.clear()
