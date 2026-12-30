"""Strategy A: participation momentum. A morning move made on far more trades than usual is
more likely to keep going than one made on thin trading.

Each day, from the symbols in the data:
1. Universe: prior close >= ``min_price`` and median daily dollar volume over the previous
   20 sessions >= ``min_dollar_volume`` (point-in-time, S2's filter). ``ignored_symbols``
   (index ETFs like SPY, kept in the data for other strategies) and the risk layer's
   excluded symbols are never picked.
2. At 10:00 (decided on the 09:59 close), the morning window 09:30-09:59 must be complete
   (all 30 bars). Morning return = 09:59 close / 09:30 open - 1, and must be > 0.
3. Relative trade count = the window's trades / their average over the same window in the
   previous 20 sessions (all 20 needed). Keep >= ``min_relative_trades``, with the 09:59
   close above the session VWAP so far (from each bar's VWAP and volume).
4. Buy the ``top_n`` highest morning returns, each 1/``top_n`` of equity; unused slots stay
   in cash. Stop at the window's low. No take-profit: the EOD flatten (15:55) exits.

Benchmark: ``participation_filter = false`` buys the top ``top_n`` positive morning returns
with no trade-count and no VWAP condition. Same universe, size, stop and exit.

Trade counts are prints, not orders, and depend on the feed: SIP (backtests) counts are
many times IEX's (live paper). The rule needs bars with ``trades`` and ``vwap``: a format 1
store or an old CSV has neither, and the rule stops with an error rather than trade blind.
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, time

from daytrader.market import et, trading_day
from daytrader.models import Bar, Side, Signal, check, no_target
from daytrader.strategies.universe import DailyLiquidity, SessionSeries

LOOKBACK = 20  # sessions
WINDOW_START, DECISION_BAR = time(9, 30), time(9, 59)  # the morning window: 30 bars, decided at 10:00
WINDOW_BARS = 30


@dataclass(frozen=True, slots=True)
class ParticipationMomentumConfig:
    participation_filter: bool = True  # False: the benchmark
    min_price: float = 5.0
    min_dollar_volume: float = 25_000_000.0  # per the feed's volume: SIP and IEX differ a lot
    min_relative_trades: float = 2.0
    top_n: int = 5
    ignored_symbols: frozenset[str] = field(default_factory=lambda: frozenset({"SPY"}))  # never picked

    def __post_init__(self) -> None:
        check("min_price", self.min_price, self.min_price >= 0, ">= 0")
        check("min_dollar_volume", self.min_dollar_volume, self.min_dollar_volume >= 0, ">= 0")
        check("min_relative_trades", self.min_relative_trades, self.min_relative_trades > 0, "> 0")
        check("top_n", self.top_n, self.top_n >= 1, ">= 1")


@dataclass(frozen=True, slots=True)
class _Pick:
    morning_return: float
    note: str
    bar: Bar  # the 09:59 bar
    low: float  # the window's low: the stop


class ParticipationMomentum:
    def __init__(
        self, config: ParticipationMomentumConfig = ParticipationMomentumConfig(), excluded: frozenset[str] = frozenset()
    ) -> None:
        self._config = config
        self._never = frozenset(excluded) | config.ignored_symbols
        self._liquidity = DailyLiquidity(LOOKBACK)
        self._morning_trades = SessionSeries(LOOKBACK)
        self._day: date | None = None
        self._window: dict[str, list[Bar]] = defaultdict(list)

    def on_minute(self, bars: Sequence[Bar]) -> list[Signal]:
        if not bars:
            return []
        day = trading_day(bars[0].ts)
        if day != self._day:
            self._day = day
            self._window.clear()
        for bar in bars:
            self._liquidity.observe(bar)
            if et(day, WINDOW_START) <= bar.ts <= et(day, DECISION_BAR):
                self._window[bar.symbol].append(bar)
        if bars[0].ts != et(day, DECISION_BAR):
            return []
        return self._basket(day)

    def _basket(self, day: date) -> list[Signal]:
        c = self._config
        picks = []
        for symbol, window in sorted(self._window.items()):
            if len(window) != WINDOW_BARS:
                continue  # incomplete morning: no return, no trade count, no baseline entry
            relative = self._relative_trades(symbol, day, window)  # also records today for later days
            if symbol in self._never:
                continue
            if not self._liquidity.liquid(symbol, day, min_price=c.min_price, min_dollar_volume=c.min_dollar_volume):
                continue
            first, last = window[0], window[-1]
            morning_return = last.close / first.open - 1
            if morning_return <= 0:
                continue
            note = "no participation filter"
            if c.participation_filter:
                vwap = _session_vwap(window)
                if relative is None or relative < c.min_relative_trades or vwap is None or last.close <= vwap:
                    continue
                note = f"trades x{relative:.1f}, above VWAP {vwap:.2f}"
            low = min(bar.low for bar in window)
            if low < last.close:  # a stop below the entry is needed for a valid signal
                picks.append(_Pick(morning_return, note, last, low))
        picks.sort(key=lambda pick: (-pick.morning_return, pick.bar.symbol))
        return [
            Signal(
                pick.bar.symbol, Side.LONG, pick.bar.close, pick.low, no_target(Side.LONG),
                reason=f"morning {pick.morning_return:+.2%}, {pick.note}", size_pct=100 / c.top_n,
            )
            for pick in picks[: c.top_n]
        ]

    def _relative_trades(self, symbol: str, day: date, window: list[Bar]) -> float | None:
        if not self._config.participation_filter:
            return None  # the benchmark never reads trade counts, so it runs on data without them
        if any(bar.trades is None or bar.vwap is None for bar in window):
            raise ValueError(
                f"participation_momentum needs each bar's trade count and VWAP; {symbol} on {day} has none. "
                "Fetch into a new .db store (format 2) to get them."
            )
        trades = sum(bar.trades for bar in window)
        baseline = self._morning_trades.window(symbol, day)  # read BEFORE today is added
        self._morning_trades.add(symbol, day, trades)
        if baseline is None or (average := statistics.fmean(baseline)) <= 0:
            return None
        return trades / average


def _session_vwap(window: list[Bar]) -> float | None:
    volume = sum(bar.volume for bar in window)
    return sum(bar.vwap * bar.volume for bar in window) / volume if volume > 0 else None
