"""Unusual-volume opening-range breakout (motivated by Zarattini, Barbon & Aziz, "A Profitable
Day Trading Strategy For The U.S. Equity Market": ORB on "stocks in play").

Each day, from the symbols in the data:
1. Universe: prior close >= ``min_price`` and median daily dollar volume over the previous
   20 sessions >= ``min_dollar_volume`` (point-in-time, from bars already seen).
2. At 09:35: the first five minutes must be complete (09:30-09:34 bars all present) and
   up (09:34 close > 09:30 open). Relative volume = their volume / the average of the same
   five minutes over the previous 20 sessions (all 20 needed); keep RVOL >=
   ``min_relative_volume`` and take the ``top_n`` highest.
3. Long on the first one-minute close above the opening-range high, by the bar ending
   10:30. The engine fills it at the next bar's open, never on the signal bar.
4. Stop at the range low; take-profit ``reward_risk`` x the ACTUAL fill-to-stop risk.
   The EOD flatten (15:55) exits the rest.

Benchmark: ``volume_filter = false`` trades the same breakout on every liquid, complete,
up-opening symbol (no RVOL threshold, no top-N), sized with the same per-trade risk.
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, time, timedelta

from daytrader.market import OPEN, et, trading_day
from daytrader.models import Bar, Side, Signal, check
from daytrader.strategies.universe import DailyLiquidity, SessionSeries

LOOKBACK = 20  # sessions
RANGE_END = time(9, 35)  # the opening range is the 09:30-09:34 bars
RANGE_BARS = 5
LAST_SIGNAL = time(10, 30)  # a breakout bar must END by then


@dataclass(frozen=True, slots=True)
class RvolOrbConfig:
    volume_filter: bool = True  # False: the benchmark
    min_price: float = 5.0
    min_dollar_volume: float = 25_000_000.0  # per the feed's volume: SIP and IEX differ a lot
    min_relative_volume: float = 2.0
    top_n: int = 10
    reward_risk: float = 2.0

    def __post_init__(self) -> None:
        check("min_price", self.min_price, self.min_price >= 0, ">= 0")
        check("min_dollar_volume", self.min_dollar_volume, self.min_dollar_volume >= 0, ">= 0")
        check("min_relative_volume", self.min_relative_volume, self.min_relative_volume > 0, "> 0")
        check("top_n", self.top_n, self.top_n >= 1, ">= 1")
        check("reward_risk", self.reward_risk, self.reward_risk > 0, "> 0")


@dataclass(frozen=True, slots=True)
class _Range:
    high: float
    low: float
    note: str  # why it was picked, for the trade reason


class RvolOrb:
    def __init__(self, config: RvolOrbConfig = RvolOrbConfig(), excluded: frozenset[str] = frozenset()) -> None:
        self._config = config
        self._excluded = excluded
        self._liquidity = DailyLiquidity(LOOKBACK)
        self._opening_volume = SessionSeries(LOOKBACK)
        self._day: date | None = None
        self._opening: dict[str, list[Bar]] = defaultdict(list)
        self._watch: dict[str, _Range] = {}  # picked today, waiting for a breakout
        self._picked = False

    def on_minute(self, bars: Sequence[Bar]) -> list[Signal]:
        if not bars:
            return []
        day = trading_day(bars[0].ts)
        if day != self._day:
            self._day, self._picked, self._watch = day, False, {}
            self._opening.clear()
        for bar in bars:
            self._liquidity.observe(bar)
            if et(day, OPEN) <= bar.ts < et(day, RANGE_END):  # never a pre-market bar
                self._opening[bar.symbol].append(bar)
        if not self._picked and bars[0].end >= et(day, RANGE_END):
            self._picked = True
            self._watch = self._pick(day)
        return [signal for bar in bars if (signal := self._breakout(bar, day)) is not None]

    def _pick(self, day: date) -> dict[str, _Range]:
        c = self._config
        picks: list[tuple[float, str, _Range]] = []
        for symbol, opening in sorted(self._opening.items()):
            if [bar.ts for bar in opening] != [et(day, OPEN) + timedelta(minutes=k) for k in range(RANGE_BARS)]:
                continue  # not exactly 09:30-09:34: no range, no RVOL, no baseline entry
            volume = sum(bar.volume for bar in opening)
            baseline = self._opening_volume.window(symbol, day)  # read BEFORE today is added
            self._opening_volume.add(symbol, day, volume)
            if symbol in self._excluded or opening[-1].close <= opening[0].open:
                continue
            if not self._liquidity.liquid(symbol, day, min_price=c.min_price, min_dollar_volume=c.min_dollar_volume):
                continue
            high, low = max(b.high for b in opening), min(b.low for b in opening)
            if not c.volume_filter:
                picks.append((0.0, symbol, _Range(high, low, "no volume filter")))
                continue
            if baseline is None or (average := statistics.fmean(baseline)) <= 0:
                continue
            rvol = volume / average
            if rvol >= c.min_relative_volume:
                picks.append((rvol, symbol, _Range(high, low, f"rvol {rvol:.1f}")))
        if c.volume_filter:
            picks = sorted(picks, key=lambda pick: (-pick[0], pick[1]))[: c.top_n]
        return {symbol: opening_range for _, symbol, opening_range in picks}

    def _breakout(self, bar: Bar, day: date) -> Signal | None:
        opening_range = self._watch.get(bar.symbol)
        if opening_range is None or bar.ts < et(day, RANGE_END) or bar.end > et(day, LAST_SIGNAL):
            return None
        if bar.close <= opening_range.high:
            return None
        del self._watch[bar.symbol]  # first breakout only
        rr = self._config.reward_risk
        return Signal(
            bar.symbol, Side.LONG, bar.close, opening_range.low, bar.close + rr * (bar.close - opening_range.low),
            reason=f"{opening_range.note}, close above {opening_range.high:.2f}", target_r=rr,
        )

