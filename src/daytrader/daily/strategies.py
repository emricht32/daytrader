"""Daily strategies, each with the benchmark it must beat.

Both are textbook rules with decades of published evidence, chosen because the intraday
rules found nothing. Neither is tuned here: the parameters are the literature's defaults.

- ``momentum``: cross-sectional 12-1 momentum. On the last trading day of each month, rank
  every liquid stock by its return from 12 months ago to 1 month ago (skipping the most
  recent month, which tends to reverse) and hold the top ``top_n`` equally until the next
  month end. Benchmark: the same universe, equal weight, rebalanced on the same days.
  With ``universe_size`` N > 0 the universe is point in time: each month end, only the N
  stocks with the highest 63-session median dollar volume *as of that day* are eligible,
  so a list of today's winners can't pick the past's.
  With ``vol_managed`` (after Barroso & Santa-Clara 2015, "Momentum has its moments"),
  the picks are scaled down so their volatility over the last 126 sessions is no more
  than the benchmark basket's over the same sessions: w = min(1, vol(benchmark) /
  vol(picks)), the rest in cash. Momentum's extra return came with twice the benchmark's
  volatility at the same Sharpe; this asks whether it wins at the benchmark's risk. The
  paper scales a long-short factor by its own past volatility to a fixed target; this
  long-only version targets the benchmark's current volatility instead, and caps at 1
  (no leverage). Fixed in advance; not tuned.
- ``trend``: hold SPY while its close is above its 200-day average, cash otherwise.
  Benchmark: hold SPY from the same day (the first day the average exists).
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from datetime import date, timedelta

from daytrader.daily.portfolio import DailyStrategy, History
from daytrader.market import is_trading_day

YEAR, MONTH, QUARTER, HALF_YEAR = 252, 21, 63, 126
MIN_BASKET_COVERAGE = 0.9  # share of the benchmark basket with 127 closes for its volatility to count


@dataclass(frozen=True, slots=True)
class MomentumConfig:
    benchmark: bool = False  # equal weight across every eligible stock instead of the top scores
    top_n: int = 10
    min_price: float = 5.0
    min_dollar_volume: float = 25_000_000.0  # 63-session median close x volume
    universe_size: int = 0  # > 0: only the N most-traded stocks at each month end (0: every stock in the data)
    vol_managed: bool = False  # scale the picks to the benchmark basket's 126-session volatility (never above 1)
    ignored_symbols: frozenset[str] = field(default_factory=lambda: frozenset({"SPY"}))

    def __post_init__(self) -> None:
        if self.top_n < 1 or self.min_price < 0 or self.min_dollar_volume < 0 or self.universe_size < 0:
            raise ValueError("momentum: top_n must be >= 1; min_price, min_dollar_volume, universe_size >= 0")


@dataclass(frozen=True, slots=True)
class TrendConfig:
    benchmark: bool = False  # always hold SPY once the average exists
    symbol: str = "SPY"
    sma_days: int = 200

    def __post_init__(self) -> None:
        if self.sma_days < 2:
            raise ValueError("trend: sma_days must be >= 2")


def month_end(day: date) -> bool:
    """The last trading day of its month: the next trading day is in another month."""
    following = day + timedelta(days=1)
    while not is_trading_day(following):
        following += timedelta(days=1)
    return following.month != day.month


class Momentum:
    def __init__(self, config: MomentumConfig) -> None:
        self.config = config
        # (month end, dollar volume of the universe's last member): with universe_size, the
        # lowest one says how far down a pre-filtered file must reach (see daily.universe)
        self.cutoffs: list[tuple[date, float]] = []
        self.scales: list[tuple[date, float]] = []  # (month end, fraction of equity in the picks)
        self.vol_fallbacks: list[date] = []  # month ends whose volatility couldn't be measured
        self.underfilled: list[date] = []  # investable month ends with fewer than universe_size members
        self._last_scale: float | None = None

    def target(self, day: date, history: History) -> dict[str, float] | None:
        if not month_end(day):
            return None
        members = self.universe(day, history)
        scores = {s: score for s in members if (score := self.score(s, history)) is not None}
        if self.config.universe_size and scores and len(members) < self.config.universe_size:
            self.underfilled.append(day)  # a pre-filtered file may be missing who belonged here
        if self.config.benchmark:
            return {s: 1 / len(scores) for s in sorted(scores)}
        chosen = sorted(scores, key=lambda s: (-scores[s], s))[: self.config.top_n]
        if not chosen:
            return {}
        scale = 1.0
        if self.config.vol_managed:
            measured = self.vol_scale(chosen, sorted(scores), history)
            if measured is None:  # never MORE risk for lack of an estimate: last month's scale, or none
                self.vol_fallbacks.append(day)
                scale = self._last_scale if self._last_scale is not None else 0.0
            else:
                scale = self._last_scale = measured
        self.scales.append((day, scale))
        return {s: scale / len(chosen) for s in chosen}

    def vol_scale(self, picks: list[str], basket: list[str], history: History) -> float | None:
        """min(1, vol of the equal-weight basket / vol of the equal-weight picks), both over
        the last 126 sessions' close-to-close returns. None (unmeasured) unless every pick
        and at least 90% of the basket have all 127 closes: a gap must not raise the risk."""
        picks_vol, picks_measured = _basket_vol(picks, history)
        basket_vol, basket_measured = _basket_vol(basket, history)
        if picks_measured < len(picks) or basket_measured < MIN_BASKET_COVERAGE * len(basket):
            return None
        if picks_vol == 0:
            return 1.0  # flat picks: nothing to scale down
        return min(1.0, basket_vol / picks_vol)

    def universe(self, day: date, history: History) -> list[str]:
        """Stocks trading today at >= min_price with a full 63-session dollar volume, the
        most-traded ``universe_size`` of them when that is set. Uses nothing after today."""
        c = self.config
        liquid = {}
        for symbol in history.symbols:
            price = history.traded_price(symbol)  # as traded: a later split mustn't push it under the floor
            if symbol in c.ignored_symbols or price is None or price < c.min_price:
                continue
            dollars = history.median_dollar_volume(symbol, QUARTER)
            if dollars is not None and dollars >= c.min_dollar_volume:
                liquid[symbol] = dollars
        if not c.universe_size:
            return sorted(liquid)
        ranked = sorted(liquid, key=lambda s: (-liquid[s], s))[: c.universe_size]
        if len(ranked) == c.universe_size:
            self.cutoffs.append((day, liquid[ranked[-1]]))
        return sorted(ranked)

    def score(self, symbol: str, history: History) -> float | None:
        """12-1 return of a universe member, or None without 12 months of closes."""
        recent, old = history.close_ago(symbol, MONTH), history.close_ago(symbol, YEAR)
        return None if recent is None or old is None else recent / old - 1


def _basket_vol(symbols: list[str], history: History) -> tuple[float, int]:
    """(standard deviation of an equal-weight basket's daily returns over the last 126
    sessions, rebalanced daily, from the members with all 127 closes; how many had them)."""
    series = [c for s in symbols if (c := history.closes(s, HALF_YEAR + 1)) is not None]
    if not series:
        return 0.0, 0
    daily = [statistics.fmean(c[i] / c[i - 1] - 1 for c in series) for i in range(1, HALF_YEAR + 1)]
    return statistics.stdev(daily), len(series)


class Trend:
    """Instructs a trade only when the signal changes: holding SPY needs no daily rebalance."""

    def __init__(self, config: TrendConfig) -> None:
        self.config = config
        self._last: dict[str, float] | None = None
        self.missing: list[date] = []  # days with history but no usable SPY input: held, not decided

    def target(self, day: date, history: History) -> dict[str, float] | None:
        # the last 200 closes that exist within 220 sessions: one missing close costs one
        # session of reach, not 200 days of frozen decisions
        within = self.config.sma_days + self.config.sma_days // 10
        closes = history.recent_closes(self.config.symbol, self.config.sma_days, within=within)
        if closes is None:
            if len(history.days) >= self.config.sma_days:
                self.missing.append(day)  # warm enough, but SPY's input is missing: not a cash decision
            return None
        want = {self.config.symbol: 1.0} if self.config.benchmark or closes[-1] > statistics.fmean(closes) else {}
        if want == self._last:
            return None
        self._last = want
        return want


DAILY_STRATEGIES: dict[str, tuple[type, type]] = {
    "momentum": (MomentumConfig, Momentum),
    "trend": (TrendConfig, Trend),
}


def build(name: str, config: object) -> DailyStrategy:
    return DAILY_STRATEGIES[name][1](config)
