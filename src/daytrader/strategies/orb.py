"""Opening Range Breakout: trade the first close outside the first N minutes' range."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date

from daytrader.market import minutes_since_open, trading_day
from daytrader.models import Bar, Side, Signal, check
from daytrader.strategies.base import PerSymbol


@dataclass(frozen=True, slots=True)
class OrbConfig:
    range_minutes: int = 15
    reward_risk: float = 2.0  # target distance = reward_risk x stop distance
    min_range_pct: float = 0.2  # skip days where the range is just noise
    max_range_pct: float = 3.0  # skip days where the stop would be miles away

    def __post_init__(self) -> None:
        check("range_minutes", self.range_minutes, self.range_minutes >= 1, ">= 1")
        check("reward_risk", self.reward_risk, self.reward_risk > 0, "> 0")
        check("min_range_pct", self.min_range_pct, 0 <= self.min_range_pct < self.max_range_pct, ">= 0 and < max_range_pct")
        check("max_range_pct", self.max_range_pct, self.max_range_pct > 0, "> 0")


@dataclass(slots=True)
class _DayState:
    day: date
    high: float = -math.inf
    low: float = math.inf
    bars: int = 0  # bars seen inside the opening range
    done: bool = False


class OpeningRangeBreakout(PerSymbol):
    """One signal per symbol per day. Stop is the opposite side of the range. A range with
    any minute missing (late start, data gap) is not traded that day."""

    def __init__(self, config: OrbConfig = OrbConfig()) -> None:
        self._config = config
        self._state: dict[str, _DayState] = {}

    def on_bar(self, bar: Bar) -> Signal | None:
        state = self._day_state(bar)
        minute = minutes_since_open(bar.ts)
        if minute < 0 or state.done:
            return None
        if minute < self._config.range_minutes:
            state.high = max(state.high, bar.high)
            state.low = min(state.low, bar.low)
            state.bars += 1
            return None
        if not self._range_ok(state):
            state.done = True
            return None
        side = _breakout_side(bar.close, state)
        if side is None:
            return None
        state.done = True
        stop = state.low if side is Side.LONG else state.high
        target = bar.close + side.sign * self._config.reward_risk * abs(bar.close - stop)
        return Signal(
            symbol=bar.symbol,
            side=side,
            entry=bar.close,
            stop=stop,
            target=target,
            reason=f"ORB{self._config.range_minutes} {side.name.lower()} breakout",
        )

    def _day_state(self, bar: Bar) -> _DayState:
        day = trading_day(bar.ts)
        state = self._state.get(bar.symbol)
        if state is None or state.day != day:
            state = self._state[bar.symbol] = _DayState(day)
        return state

    def _range_ok(self, state: _DayState) -> bool:
        if state.bars < self._config.range_minutes or state.low <= 0:
            return False  # a missing range minute may have held the real high or low
        width_pct = (state.high - state.low) / state.low * 100
        return self._config.min_range_pct <= width_pct <= self._config.max_range_pct


def _breakout_side(close: float, state: _DayState) -> Side | None:
    if close > state.high:
        return Side.LONG
    if close < state.low:
        return Side.SHORT
    return None
