"""Strategy B: big-print momentum. When the average trade size (shares per print) rises
well above normal while price rises, large buyers may be working an order; follow them.

Universe, 10:00 window, size, stop and exit: ``strategies/morning.py``. The filter:
average trade size over 09:30-09:59 (window volume / window trades) divided by its
average over the same window in the previous 20 sessions (all 20 needed) must be >=
``min_size_ratio``. Rank: that ratio, highest first (not the morning return).

Benchmark: ``size_filter = false`` ranks the same up-morning candidates by morning return,
with no trade-size condition. That's the same picks as strategy A's benchmark, so one
benchmark run serves both A and B.

The rule changes two things at once, the size threshold and the ranking. The ablation
``rank_by = "return"`` (``--set``, not a tuning knob) keeps the threshold but ranks by
morning return like the benchmark, so the threshold's effect and the ranking's can be
told apart.

A large average print can be an institution, or one block trade. A single block print
(a prearranged cross) moves the average without any buying pressure behind it. Prints,
not orders, and feed-dependent (SIP vs IEX), as in A. The rule needs ``trades``: data
without them stops it with an error; VWAP is never read.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from datetime import date

from daytrader.models import Bar, check
from daytrader.strategies.morning import LOOKBACK, Candidate, MorningBasket, check_morning_config, require_bar_fields
from daytrader.strategies.universe import SessionSeries


RANKINGS = ("size", "return")


@dataclass(frozen=True, slots=True)
class BigPrintMomentumConfig:
    size_filter: bool = True  # False: the benchmark
    min_price: float = 5.0
    min_dollar_volume: float = 25_000_000.0  # per the feed's volume: SIP and IEX differ a lot
    min_size_ratio: float = 1.5
    top_n: int = 5
    ignored_symbols: frozenset[str] = field(default_factory=lambda: frozenset({"SPY"}))  # never picked
    rank_by: str = "size"  # "size": the trade-size ratio; "return" (ablation): morning return

    def __post_init__(self) -> None:
        check_morning_config(self)
        check("min_size_ratio", self.min_size_ratio, self.min_size_ratio > 0, "> 0")
        if self.rank_by not in RANKINGS:
            raise ValueError(f"rank_by must be one of {', '.join(RANKINGS)}, got {self.rank_by!r}")


class BigPrintMomentum(MorningBasket):
    def __init__(
        self, config: BigPrintMomentumConfig = BigPrintMomentumConfig(), excluded: frozenset[str] = frozenset()
    ) -> None:
        super().__init__(config, excluded)
        self._config = config
        self._trade_size = SessionSeries(LOOKBACK)

    def _measure(self, symbol: str, day: date, window: list[Bar]) -> float | None:
        """Today's average trade size / its 20-session norm."""
        if not self._config.size_filter:
            return None  # the benchmark never reads trade counts, so it runs on data without them
        require_bar_fields("big_print_momentum", symbol, day, window, "trades")
        trades = sum(bar.trades for bar in window)
        baseline = self._trade_size.window(symbol, day)  # read BEFORE today is added
        if trades <= 0:
            return None  # no prints: no size; not added, so a gap for the next 20 sessions
        size = sum(bar.volume for bar in window) / trades
        self._trade_size.add(symbol, day, size)
        if baseline is None or (average := statistics.fmean(baseline)) <= 0:
            return None
        return size / average

    def _judge(self, candidate: Candidate, measure: float | None) -> tuple[float, str] | None:
        if not self._config.size_filter:
            return candidate.morning_return, "no trade-size filter"
        if measure is None or measure < self._config.min_size_ratio:
            return None
        rank = measure if self._config.rank_by == "size" else candidate.morning_return
        return rank, f"trade size x{measure:.1f}"
