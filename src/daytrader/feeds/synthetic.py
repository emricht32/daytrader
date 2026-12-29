"""Driftless random-walk 1-minute bars for demos and tests.

Sanity check: a strategy should NOT make money on a random walk after costs.
If it does, the backtester (or this generator) is lying to you. Don't add a
per-day drift here: it creates trends that are known before the open, and a
breakout strategy will happily "discover" them.
"""

from __future__ import annotations

import random
from collections.abc import Iterator, Sequence
from datetime import date, datetime, timedelta

from daytrader.market import ET, OPEN
from daytrader.models import Bar

SESSION_MINUTES = 390


def synthetic_bars(
    symbols: Sequence[str],
    days: int,
    *,
    seed: int = 0,
    start: date = date(2026, 1, 5),
    minute_vol: float = 0.0012,
) -> Iterator[Bar]:
    rng = random.Random(seed)
    prices = {symbol: rng.uniform(20, 300) for symbol in symbols}
    for day in _weekdays(start, days):
        for symbol in symbols:
            prices[symbol] *= 1 + rng.gauss(0, 0.01)  # overnight gap
        session_open = datetime.combine(day, OPEN, ET)
        for minute in range(SESSION_MINUTES):
            ts = session_open + timedelta(minutes=minute)
            for symbol in symbols:
                open_ = prices[symbol]
                close = open_ * (1 + rng.gauss(0, minute_vol))
                high = max(open_, close) * (1 + abs(rng.gauss(0, minute_vol / 2)))
                low = min(open_, close) * (1 - abs(rng.gauss(0, minute_vol / 2)))
                yield Bar(symbol, ts, open_, high, low, close, rng.randint(1_000, 50_000))
                prices[symbol] = close


def _weekdays(start: date, count: int) -> Iterator[date]:
    day = start
    while count > 0:
        if day.weekday() < 5:
            yield day
            count -= 1
        day += timedelta(days=1)
