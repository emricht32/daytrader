"""SPY last-half-hour momentum (motivated by Gao, Han, Li & Zhou 2018, "Market intraday
momentum": the first half-hour's return predicts the last half-hour's).

Rule, on full-length NYSE sessions only (early-close days are skipped):
- Morning return = close of the 09:59 bar (known at 10:00) / the prior session's close - 1.
  The prior close is the close of the previous trading day's FINAL regular-session minute.
  If either bar is missing the day is skipped: a stale price is not a close.
- If the morning return is positive, buy on the close of the 15:29 bar (decided at 15:30),
  so the entry fills at the 15:30 open. If the 15:29 bar is missing, the day is skipped:
  a later decision could land after a short ``exit_at``, and its price isn't the 15:30 one.
- Scheduled exit at ``exit_at`` (15:55 by default; the risk layer's EOD flatten also
  fires then). For the to-the-close variant set ``exit_at`` and ``[risk] flatten_at`` to
  15:59: the exit fills at the 15:59 open, the last price this fill model can trade.

Benchmark: ``require_positive_morning = false`` buys every eligible day with the same
size, exit and costs. The rule must beat that, not just make money.

Prices must use ONE consistent adjustment across days: fetch with ``--adjustment all``,
or every ex-dividend morning looks like a drop of the dividend.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, time, timedelta

from daytrader.market import CLOSE, business_days_back, et, session_close, trading_day
from daytrader.models import Bar, Side, Signal, check, no_target

SYMBOL = "SPY"
MORNING_BAR = time(9, 59)  # its close is the 10:00 price
ENTRY_FROM = time(15, 30)


@dataclass(frozen=True, slots=True)
class SpyMomentumConfig:
    exit_at: time = time(15, 55)
    require_positive_morning: bool = True  # False: the benchmark, buy every eligible day
    size_pct: float = 25.0  # notional, % of equity (also capped by [risk] max_position_pct)
    stop_pct: float = 2.0  # protective stop below the signal price; the rule itself has none

    def __post_init__(self) -> None:
        if not ENTRY_FROM < self.exit_at < CLOSE:
            raise ValueError(f"exit_at must be after 15:30 and before 16:00, got {self.exit_at}")
        check("size_pct", self.size_pct, 0 < self.size_pct <= 100, "in (0, 100]")
        check("stop_pct", self.stop_pct, 0 < self.stop_pct < 100, "in (0, 100)")


class SpyLastHalfHour:
    def __init__(self, config: SpyMomentumConfig = SpyMomentumConfig()) -> None:
        self._config = config
        self._day: date | None = None
        self._last: Bar | None = None  # latest SPY bar seen
        self._prior_close: float | None = None
        self._morning: float | None = None
        self._decided = False  # today's one entry decision is made

    def on_minute(self, bars: Sequence[Bar]) -> list[Signal]:
        bar = next((b for b in bars if b.symbol == SYMBOL), None)
        if bar is None:
            return []
        day = trading_day(bar.ts)
        if day != self._day:
            self._start_day(day)
        self._last = bar
        if bar.ts == et(day, MORNING_BAR) and self._prior_close is not None:
            self._morning = bar.close / self._prior_close - 1
        if self._decided or bar.end < et(day, ENTRY_FROM):
            return []
        self._decided = True
        if bar.end != et(day, ENTRY_FROM):
            return []  # no 15:29 bar: skip the day rather than buy late
        return [signal] if (signal := self._signal(bar, day)) is not None else []

    def _start_day(self, day: date) -> None:
        prior = business_days_back(day, 1)
        final_minute = et(prior, session_close(prior)) - timedelta(minutes=1)
        last = self._last
        self._prior_close = last.close if last is not None and last.ts == final_minute else None
        self._day, self._morning, self._decided = day, None, False

    def _signal(self, bar: Bar, day: date) -> Signal | None:
        c = self._config
        if session_close(day) != CLOSE or self._morning is None:
            return None  # not a full session, or no clean morning return: not an eligible day
        if c.require_positive_morning and self._morning <= 0:
            return None
        return Signal(
            SYMBOL, Side.LONG, bar.close, bar.close * (1 - c.stop_pct / 100), no_target(Side.LONG),
            reason=f"morning {self._morning:+.2%}", exit_at=et(day, c.exit_at), size_pct=c.size_pct,
        )

