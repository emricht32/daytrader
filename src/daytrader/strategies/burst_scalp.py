"""Scalp: volume-burst continuation. A one-minute up move on several times the stock's
recent volume, above its session VWAP, tends to carry on for a few minutes; buy it and get
out fast.

Each day, from the symbols in the data:
1. Universe: prior close >= ``min_price`` and 20-session median dollar volume >=
   ``min_dollar_volume`` (point-in-time; S2's filter). ``ignored_symbols`` (index ETFs)
   and the risk layer's excluded symbols are never traded.
2. Each minute from the 09:45 bar to the bar ending ``LAST_SIGNAL`` (11:30), a signal bar
   must:
   - close up at least ``min_bar_return_pct`` on its own open;
   - close above the session VWAP so far (bar VWAP x volume; typical price when the data
     has no VWAP);
   - have a stop (its low) at least ``min_risk_pct`` below the close, so the move isn't
     smaller than the costs;
   - **the burst:** volume >= ``min_relative_volume`` x the average of the symbol's
     ``BASELINE_BARS`` (15) bars just before it today, all present.
3. Rank the minute's signals by bar return. The risk layer's position and trade limits
   decide how many fill; ``cooldown_minutes`` blocks re-signalling a symbol.
4. Long, ``position_pct`` of equity. Stop at the signal bar's low, take-profit
   ``reward_risk`` x the actual fill-to-stop risk, and a time stop: out at the open
   ``hold_minutes`` after the entry. Whatever comes first.

Benchmark: ``burst_filter = false`` drops only the volume condition (same window, up bar,
VWAP, minimum stop, ranking, exits and size). If the burst doesn't beat that, volume isn't
the edge.

Minute bars can't see the spread, the queue or anything inside a minute: entries fill at
the next bar's open (or at the limit inside it), never on the signal bar. Each round trip
pays slippage on its market fills, which is large next to a 5-minute move.
"""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from daytrader.market import OPEN, et, trading_day
from daytrader.models import Bar, Side, Signal, check
from daytrader.strategies.universe import DailyLiquidity

LOOKBACK = 20  # sessions, for the liquidity filter
BASELINE_BARS = 15  # the minutes before a signal bar that set its normal volume
FIRST_SIGNAL = time(9, 45)  # the first signal bar STARTS here (09:30-09:44 is its baseline)
EPS = 1e-9  # percent: absorbs float error at a threshold, far below any real price step
LAST_SIGNAL = time(11, 30)  # the last signal bar ENDS here


@dataclass(frozen=True, slots=True)
class BurstScalpConfig:
    burst_filter: bool = True  # False: the benchmark
    min_price: float = 5.0
    min_dollar_volume: float = 25_000_000.0  # per the feed's volume: SIP and IEX differ a lot
    min_relative_volume: float = 3.0
    min_bar_return_pct: float = 0.1
    min_risk_pct: float = 0.15  # stop distance, % of the close
    reward_risk: float = 1.0
    hold_minutes: int = 5
    cooldown_minutes: int = 10
    position_pct: float = 25.0
    ignored_symbols: frozenset[str] = field(default_factory=lambda: frozenset({"SPY"}))  # never traded

    def __post_init__(self) -> None:
        check("min_price", self.min_price, self.min_price >= 0, ">= 0")
        check("min_dollar_volume", self.min_dollar_volume, self.min_dollar_volume >= 0, ">= 0")
        check("min_relative_volume", self.min_relative_volume, self.min_relative_volume > 0, "> 0")
        check("min_bar_return_pct", self.min_bar_return_pct, self.min_bar_return_pct >= 0, ">= 0")
        check("min_risk_pct", self.min_risk_pct, self.min_risk_pct > 0, "> 0")
        check("reward_risk", self.reward_risk, self.reward_risk > 0, "> 0")
        check("hold_minutes", self.hold_minutes, self.hold_minutes >= 1, ">= 1")
        check("cooldown_minutes", self.cooldown_minutes, self.cooldown_minutes >= 0, ">= 0")
        check("position_pct", self.position_pct, 0 < self.position_pct <= 100, "in (0, 100]")


class BurstScalp:
    def __init__(self, config: BurstScalpConfig = BurstScalpConfig(), excluded: frozenset[str] = frozenset()) -> None:
        self._config = config
        self._never = frozenset(excluded) | config.ignored_symbols
        self._liquidity = DailyLiquidity(LOOKBACK)
        self._day: date | None = None
        self._recent: dict[str, deque[Bar]] = defaultdict(lambda: deque(maxlen=BASELINE_BARS))
        self._vwap: dict[str, tuple[float, float]] = {}  # symbol -> (sum price x volume, sum volume) today
        self._last_signal: dict[str, datetime] = {}

    def on_minute(self, bars: Sequence[Bar]) -> list[Signal]:
        if not bars:
            return []
        day = trading_day(bars[0].ts)
        if day != self._day:
            self._day = day
            self._recent.clear()
            self._vwap.clear()
            self._last_signal.clear()
        for bar in bars:
            self._liquidity.observe(bar)
        if bars[0].ts < et(day, OPEN):
            return []  # pre-market: no baseline, no VWAP, no signal
        ranked: list[tuple[float, Signal]] = []
        for bar in bars:
            self._add_vwap(bar)
            if (found := self._signal(bar, day)) is not None:
                ranked.append(found)
            self._recent[bar.symbol].append(bar)  # AFTER the check: a bar is never its own baseline
        ranked.sort(key=lambda pair: (-pair[0], pair[1].symbol))
        for _, signal in ranked:
            self._last_signal[signal.symbol] = bars[0].ts
        return [signal for _, signal in ranked]

    def _signal(self, bar: Bar, day: date) -> tuple[float, Signal] | None:
        """(bar return %, the signal), or None."""
        c = self._config
        if bar.symbol in self._never or bar.ts < et(day, FIRST_SIGNAL) or bar.end > et(day, LAST_SIGNAL):
            return None
        if (last := self._last_signal.get(bar.symbol)) is not None and bar.ts < last + timedelta(minutes=c.cooldown_minutes):
            return None
        bar_return = (bar.close / bar.open - 1) * 100
        risk = (bar.close - bar.low) / bar.close * 100
        # EPS: 100 -> 100.10 is exactly the 0.1% gate, but computes as 0.09999...
        if bar_return < c.min_bar_return_pct - EPS or bar_return <= 0 or risk < c.min_risk_pct - EPS:
            return None
        vwap = self._session_vwap(bar.symbol)
        if vwap is None or bar.close <= vwap:
            return None
        recent = self._recent[bar.symbol]
        if len(recent) < BASELINE_BARS or recent[0].ts != bar.ts - timedelta(minutes=BASELINE_BARS):
            return None  # not the 15 consecutive minutes just before; checked in BOTH arms (same eligibility)
        note = "no burst filter"
        if c.burst_filter:
            average = sum(b.volume for b in recent) / BASELINE_BARS
            if average <= 0 or (relative := bar.volume / average) < c.min_relative_volume:
                return None
            note = f"volume x{relative:.1f}"
        if not self._liquidity.liquid(bar.symbol, day, min_price=c.min_price, min_dollar_volume=c.min_dollar_volume):
            return None
        rr = c.reward_risk
        return bar_return, Signal(
            bar.symbol, Side.LONG, bar.close, bar.low, bar.close + rr * (bar.close - bar.low),
            reason=f"bar {bar_return:+.2f}%, {note}, above VWAP {vwap:.2f}", target_r=rr,
            size_pct=c.position_pct, exit_at=bar.end + timedelta(minutes=c.hold_minutes),
        )

    def _add_vwap(self, bar: Bar) -> None:
        price = bar.vwap if bar.vwap is not None else (bar.high + bar.low + bar.close) / 3
        value, volume = self._vwap.get(bar.symbol, (0.0, 0.0))
        self._vwap[bar.symbol] = (value + price * bar.volume, volume + bar.volume)

    def _session_vwap(self, symbol: str) -> float | None:
        value, volume = self._vwap.get(symbol, (0.0, 0.0))
        return value / volume if volume > 0 else None
