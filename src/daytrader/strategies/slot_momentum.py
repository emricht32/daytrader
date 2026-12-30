"""Same-time-of-day momentum (motivated by Heston, Korajczyk & Sadka 2010, "Intraday
patterns in the cross-section of stock returns": a stock's return in a half-hour slot
tends to repeat in the same slot on the following days).

ONE predetermined slot, 14:00-14:30. Don't search the 13 half-hour slots for the best
one: that's fitting noise, and the slot is deliberately not a setting.

1. Universe: on each month's FIRST session, freeze the ``universe_size`` symbols with the
   highest median daily dollar volume over the previous 20 sessions (point-in-time, from
   bars already seen). The market symbol and the risk layer's excluded symbols are never
   in it. If a month's first session isn't in the data (a run starting mid-month), that
   month has no universe and no trades.
2. Slot return = the 14:29 close / the 13:59 close - 1, on full (16:00-close) sessions
   only. An early close has no 14:00 slot, so it is skipped, not a gap.
3. At 14:00 (decided on the 13:59 close): score = the stock's mean slot return over the
   previous 20 full sessions minus the market symbol's mean over the same sessions. All 20
   observations are required for both.
4. Buy the ``top_n`` highest POSITIVE scores, each 1/``top_n`` of equity; unused slots
   stay in cash. Scheduled exit at 14:30 (fills at the 14:30 open). One basket a day, no
   re-entry. A protective ``stop_pct`` stop the rule itself doesn't have.

Benchmark: ``benchmark = true`` buys EVERY eligible stock (a universe member with a score
and a 13:59 bar), equal dollars, with the same times, stop and costs. Run both with a large
research account (configs/slot_momentum.toml) so ~1% positions round to whole shares.
"""

from __future__ import annotations

import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, time

from daytrader.market import OPEN, business_days_back, et, is_full_session, trading_day
from daytrader.models import Bar, Side, Signal, check, no_target
from daytrader.strategies.universe import DailyLiquidity, SessionSeries

LOOKBACK = 20  # sessions, for both the universe and the scores
DECISION_BAR = time(13, 59)  # its close starts the slot and is the entry signal (decided at 14:00)
LAST_SLOT_BAR = time(14, 29)  # its close ends the slot
EXIT_AT = time(14, 30)  # the scheduled exit fills at this bar's open


@dataclass(frozen=True, slots=True)
class SlotMomentumConfig:
    benchmark: bool = False  # True: buy every eligible stock, equal dollars
    universe_size: int = 100
    top_n: int = 5
    stop_pct: float = 2.0  # protective stop below the signal price; the rule itself has none
    market_symbol: str = "SPY"  # the market leg: in the data, never ranked or traded

    def __post_init__(self) -> None:
        check("universe_size", self.universe_size, self.universe_size >= 1, ">= 1")
        check("top_n", self.top_n, 1 <= self.top_n <= self.universe_size, "in [1, universe_size]")
        check("stop_pct", self.stop_pct, 0 < self.stop_pct < 100, "in (0, 100)")
        symbol = self.market_symbol  # check() is for numbers
        if not symbol or symbol != symbol.strip().upper():
            raise ValueError(f"market_symbol must be an upper-case ticker like \"SPY\", got {symbol!r}")


class SlotMomentum:
    def __init__(self, config: SlotMomentumConfig = SlotMomentumConfig(), excluded: frozenset[str] = frozenset()) -> None:
        self._config = config
        self._never = frozenset(excluded) | {config.market_symbol}  # never in the universe
        self._liquidity = DailyLiquidity(LOOKBACK)
        self._slot_returns = SessionSeries(LOOKBACK, full_sessions_only=True)
        self._symbols: set[str] = set()  # every symbol seen, universe candidates
        self._universe: frozenset[str] = frozenset()
        self._month: tuple[int, int] | None = None
        self._day: date | None = None
        self._slot_start: dict[str, float] = {}  # today's 13:59 closes

    @property
    def universe(self) -> frozenset[str]:
        return self._universe

    def on_minute(self, bars: Sequence[Bar]) -> list[Signal]:
        if not bars:
            return []
        day = trading_day(bars[0].ts)
        for bar in bars:  # before a new day starts: its first bar finalizes yesterday's volume
            self._liquidity.observe(bar)
            self._symbols.add(bar.symbol)
        if bars[0].ts < et(day, OPEN):
            return []  # pre-market: the day (and a month's universe freeze) starts at 09:30
        if day != self._day:
            self._start_day(day)
        if not is_full_session(day):
            return []
        if bars[0].ts == et(day, DECISION_BAR):
            self._slot_start = {bar.symbol: bar.close for bar in bars}
            return self._basket(day, bars)
        if bars[0].ts == et(day, LAST_SLOT_BAR):
            for bar in bars:
                if (start := self._slot_start.get(bar.symbol)) is not None:
                    self._slot_returns.add(bar.symbol, day, bar.close / start - 1)
        return []

    def _start_day(self, day: date) -> None:
        self._day, self._slot_start = day, {}
        if (day.year, day.month) == self._month:
            return  # frozen for the month
        self._month = (day.year, day.month)
        first_session = business_days_back(day, 1).month != day.month
        self._universe = self._select(day) if first_session else frozenset()

    def _select(self, day: date) -> frozenset[str]:
        ranked = sorted(
            (-volume, symbol)
            for symbol in self._symbols - self._never
            if (volume := self._liquidity.median_dollar_volume(symbol, day)) is not None and volume > 0
        )  # no volume, no liquidity: never a member by ticker order
        return frozenset(symbol for _, symbol in ranked[: self._config.universe_size])

    def _basket(self, day: date, bars: Sequence[Bar]) -> list[Signal]:
        c = self._config
        market = self._slot_returns.window(c.market_symbol, day)
        if market is None:
            return []
        market_mean = statistics.fmean(market)
        scored = [
            (statistics.fmean(window) - market_mean, bar)
            for bar in bars
            if bar.symbol in self._universe and (window := self._slot_returns.window(bar.symbol, day)) is not None
        ]
        if c.benchmark:
            picks, size_pct = scored, 100 / len(scored) if scored else 0.0
        else:
            positive = sorted(((s, b) for s, b in scored if s > 0), key=lambda pick: (-pick[0], pick[1].symbol))
            picks, size_pct = positive[: c.top_n], 100 / c.top_n
        return [
            Signal(
                bar.symbol, Side.LONG, bar.close, bar.close * (1 - c.stop_pct / 100), no_target(Side.LONG),
                reason=f"slot score {score:+.3%} vs {c.market_symbol}" + (f", 1 of {len(picks)}" if c.benchmark else ""),
                exit_at=et(day, EXIT_AT), size_pct=size_pct,
            )
            for score, bar in picks
        ]
