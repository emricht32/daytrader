"""Shared machinery for the 10:00 morning-momentum strategies (A and B).

Each day, from the symbols in the data:
1. Universe: prior close >= ``min_price`` and median daily dollar volume over the previous
   20 sessions >= ``min_dollar_volume`` (point-in-time, S2's filter). ``ignored_symbols``
   (index ETFs like SPY, kept in the data for other strategies) and the risk layer's
   excluded symbols are never picked.
2. At 10:00 (decided on the 09:59 close), the morning window 09:30-09:59 must be complete
   (all 30 bars), and the same window in each of the previous 20 sessions complete and
   usable (shares and prints traded): the history the rule's baseline needs. The benchmark needs it too, so the two arms choose
   from the same stock-days and differ only in the filter. Morning return = 09:59 close /
   09:30 open - 1, and must be > 0.
3. The subclass's filter keeps or drops each candidate and gives its rank (``_judge``).
4. Buy the ``top_n`` highest ranks, each 1/``top_n`` of equity; unused slots stay in cash.
   Stop at the window's low. No take-profit: the EOD flatten (15:55) exits.

Ignored and excluded symbols are dropped first, before any of their data is read: an index
ETF without trade counts must not stop the run. ``_measure`` then sees EVERY complete
window of the rest, even of a symbol illiquid or down that day, so the 20-session
baselines have no holes the market didn't make.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, time
from typing import Protocol

from daytrader.market import et, trading_day
from daytrader.models import Bar, Side, Signal, check, no_target
from daytrader.strategies.universe import DailyLiquidity, SessionSeries

LOOKBACK = 20  # sessions
WINDOW_START, DECISION_BAR = time(9, 30), time(9, 59)  # the morning window: 30 bars, decided at 10:00
WINDOW_BARS = 30


class MorningConfig(Protocol):
    min_price: float
    min_dollar_volume: float
    top_n: int
    ignored_symbols: frozenset[str]


def check_morning_config(config: MorningConfig) -> None:
    check("min_price", config.min_price, config.min_price >= 0, ">= 0")
    check("min_dollar_volume", config.min_dollar_volume, config.min_dollar_volume >= 0, ">= 0")
    check("top_n", config.top_n, config.top_n >= 1, ">= 1")


@dataclass(frozen=True, slots=True)
class Candidate:
    symbol: str
    window: list[Bar]  # the 30 bars 09:30-09:59
    morning_return: float

    @property
    def last(self) -> Bar:
        return self.window[-1]


class MorningBasket:
    def __init__(self, config: MorningConfig, excluded: frozenset[str] = frozenset()) -> None:
        self._base_config = config
        self._never = frozenset(excluded) | config.ignored_symbols
        self._liquidity = DailyLiquidity(LOOKBACK)
        self._complete = SessionSeries(LOOKBACK)  # 1.0 per usable morning window: shared history eligibility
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

    def _measure(self, symbol: str, day: date, window: list[Bar]) -> float | None:
        """Today's filter statistic (None: unknown), recorded for later days' baselines."""
        raise NotImplementedError

    def _judge(self, candidate: Candidate, measure: float | None) -> tuple[float, str] | None:
        """``(rank, note)`` to keep the candidate (higher rank first), None to drop it."""
        raise NotImplementedError

    def _basket(self, day: date) -> list[Signal]:
        c = self._base_config
        picks: list[tuple[float, str, Candidate]] = []
        for symbol, window in sorted(self._window.items()):
            if symbol in self._never or len(window) != WINDOW_BARS:
                continue  # never picked; or an incomplete morning: no return, no statistic, no baseline entry
            history = self._complete.window(symbol, day)  # read BEFORE today is added
            if usable(window):
                self._complete.add(symbol, day, 1.0)
            measure = self._measure(symbol, day, window)
            if history is None:
                continue  # not 20 complete prior mornings: neither arm may pick it
            if not self._liquidity.liquid(symbol, day, min_price=c.min_price, min_dollar_volume=c.min_dollar_volume):
                continue
            candidate = Candidate(symbol, window, window[-1].close / window[0].open - 1)
            if candidate.morning_return <= 0 or min(bar.low for bar in window) >= candidate.last.close:
                continue  # down morning, or no stop below the entry
            if (judged := self._judge(candidate, measure)) is not None:
                picks.append((*judged, candidate))
        picks.sort(key=lambda pick: (-pick[0], pick[2].symbol))
        return [
            Signal(
                pick.symbol, Side.LONG, pick.last.close, min(bar.low for bar in pick.window), no_target(Side.LONG),
                reason=f"morning {pick.morning_return:+.2%}, {note}", size_pct=100 / c.top_n,
            )
            for _, note, pick in picks[: c.top_n]
        ]


def require_bar_fields(strategy: str, symbol: str, day: date, window: list[Bar], *names: str) -> None:
    """Stop the run if a bar lacks a field the rule reads (``"trades"``, ``"vwap"``): no
    silent trading blind. Check only the fields this rule actually uses."""
    missing = [name for name in names if any(getattr(bar, name) is None for bar in window)]
    if missing:
        raise ValueError(
            f"{strategy} needs each bar's {' and '.join(missing)}; {symbol} on {day} has none. "
            "Fetch into a new .db store (format 2) to get them."
        )


def usable(window: list[Bar]) -> bool:
    """A morning both arms can learn from: shares traded and, when the data has trade
    counts, prints. A zero-print morning gives B's rule no trade size; counting it as
    history for the benchmark alone would let the arms pick from different stock-days."""
    if sum(bar.volume for bar in window) <= 0:
        return False
    counts = [bar.trades for bar in window]
    return None in counts or sum(counts) > 0


def session_vwap(window: list[Bar]) -> float | None:
    volume = sum(bar.volume for bar in window)
    return sum(bar.vwap * bar.volume for bar in window) / volume if volume > 0 else None
