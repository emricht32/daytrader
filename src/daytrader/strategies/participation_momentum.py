"""Strategy A: participation momentum. A morning move made on far more trades than usual is
more likely to keep going than one made on thin trading.

Universe, 10:00 window, size, stop and exit: ``strategies/morning.py``. The filter: the
09:30-09:59 trade count / its average over the same window in the previous 20 sessions
(all 20 needed) must be >= ``min_relative_trades``, and the 09:59 close must be above the
session VWAP so far (from each bar's VWAP and volume). Rank: morning return.

Benchmark: ``participation_filter = false`` buys the top ``top_n`` positive morning returns
with no trade-count and no VWAP condition (the same benchmark as strategy B's).

Ablations, to tell which half of the filter does the work (``--set``, one at a time; not
tuning knobs): ``use_trade_count = false`` keeps only the VWAP condition, ``use_vwap =
false`` only the trade-count condition. Both false is the benchmark: say so with
``participation_filter = false``.

Trade counts are prints, not orders, and depend on the feed: SIP (backtests) counts are
many times IEX's (live paper). The rule needs bars with ``trades`` (trade-count condition)
and ``vwap`` (VWAP condition): a format 1 store or an old CSV has neither, and the rule
stops with an error rather than trade blind.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from datetime import date

from daytrader.models import Bar, check
from daytrader.strategies.morning import (
    LOOKBACK, Candidate, MorningBasket, check_morning_config, require_bar_fields, session_vwap,
)
from daytrader.strategies.universe import SessionSeries


@dataclass(frozen=True, slots=True)
class ParticipationMomentumConfig:
    participation_filter: bool = True  # False: the benchmark
    min_price: float = 5.0
    min_dollar_volume: float = 25_000_000.0  # per the feed's volume: SIP and IEX differ a lot
    min_relative_trades: float = 2.0
    top_n: int = 5
    ignored_symbols: frozenset[str] = field(default_factory=lambda: frozenset({"SPY"}))  # never picked
    use_trade_count: bool = True  # ablation: False drops the trade-count condition
    use_vwap: bool = True  # ablation: False drops the VWAP condition

    def __post_init__(self) -> None:
        check_morning_config(self)
        check("min_relative_trades", self.min_relative_trades, self.min_relative_trades > 0, "> 0")
        if self.participation_filter and not (self.use_trade_count or self.use_vwap):
            raise ValueError("use_trade_count and use_vwap both false is the benchmark: set participation_filter = false")


class ParticipationMomentum(MorningBasket):
    def __init__(
        self, config: ParticipationMomentumConfig = ParticipationMomentumConfig(), excluded: frozenset[str] = frozenset()
    ) -> None:
        super().__init__(config, excluded)
        self._config = config
        self._morning_trades = SessionSeries(LOOKBACK)

    def _measure(self, symbol: str, day: date, window: list[Bar]) -> float | None:
        """Relative trade count."""
        c = self._config
        if not c.participation_filter:
            return None  # the benchmark reads neither field, so it runs on data without them
        needed = [name for name, used in (("trades", c.use_trade_count), ("vwap", c.use_vwap)) if used]
        require_bar_fields("participation_momentum", symbol, day, window, *needed)
        if not c.use_trade_count:
            return None
        trades = sum(bar.trades for bar in window)
        baseline = self._morning_trades.window(symbol, day)  # read BEFORE today is added
        self._morning_trades.add(symbol, day, trades)
        if baseline is None or (average := statistics.fmean(baseline)) <= 0:
            return None
        return trades / average

    def _judge(self, candidate: Candidate, measure: float | None) -> tuple[float, str] | None:
        c = self._config
        if not c.participation_filter:
            return candidate.morning_return, "no participation filter"
        notes = []
        if c.use_trade_count:
            if measure is None or measure < c.min_relative_trades:
                return None
            notes.append(f"trades x{measure:.1f}")
        if c.use_vwap:
            vwap = session_vwap(candidate.window)
            if vwap is None or candidate.last.close <= vwap:
                return None
            notes.append(f"above VWAP {vwap:.2f}")
        return candidate.morning_return, ", ".join(notes)
