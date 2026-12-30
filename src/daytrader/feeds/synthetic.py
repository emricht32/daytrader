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

from daytrader.market import ET, OPEN, is_trading_day, session_close
from daytrader.models import Bar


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
    for day in _trading_days(start, days):
        for symbol in symbols:
            prices[symbol] *= 1 + rng.gauss(0, 0.01)  # overnight gap
        session_open = datetime.combine(day, OPEN, ET)
        session_minutes = (datetime.combine(day, session_close(day), ET) - session_open) // timedelta(minutes=1)
        for minute in range(session_minutes):
            ts = session_open + timedelta(minutes=minute)
            for symbol in symbols:
                open_ = prices[symbol]
                close = open_ * (1 + rng.gauss(0, minute_vol))
                high = max(open_, close) * (1 + abs(rng.gauss(0, minute_vol / 2)))
                low = min(open_, close) * (1 - abs(rng.gauss(0, minute_vol / 2)))
                volume = rng.randint(1_000, 50_000)
                # trades and VWAP come from values already drawn, so every seed's prices stay the same
                yield Bar(symbol, ts, open_, high, low, close, volume, volume // 100 + 1, (high + low + close) / 3)
                prices[symbol] = close


def _trading_days(start: date, count: int) -> Iterator[date]:
    day = start
    while count > 0:
        if is_trading_day(day):
            yield day
            count -= 1
        day += timedelta(days=1)
