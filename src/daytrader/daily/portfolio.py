"""Daily portfolio simulator: hold positions for days to months, rebalance to target weights.

The intraday engine is flat every night by design. Strategies that hold overnight (monthly
momentum, a trend filter) need a different model, and a much simpler one:

- Each day, after the close, the strategy sees history through that close and may return
  target weights (symbol -> fraction of equity, long only, summing to <= 1): an instruction
  to rebalance to exactly those weights, even if they equal the last ones (a monthly
  equal-weight mandate trades its drift back). None means "keep holding, no trade".
- A new target is traded at the NEXT day's open: never at the close it was decided on.
  Sells first, then buys, each fill paying ``slippage_bps`` on its notional. Shares are
  fractional (Alpaca trades fractional shares): with whole shares, 1% of $25k in a $300
  stock is 0 shares, and an equal-weight benchmark of 100 names would sit ~20% in cash.
  A symbol without a bar that day can't be traded: its part of the instruction stays
  outstanding and is retried at its next open, until a new instruction replaces it. What
  is still outstanding at the end is reported (``DailyResult.unfilled``), not hidden.
- Positions are marked at each close (a symbol without a bar keeps its last close). No
  margin, no shorting, no dividends beyond what the price adjustment folds in: fetch with
  ``--adjustment all`` so prices are total-return-like.

Between instructions weights drift with prices, as in a real account that doesn't churn.
"""

from __future__ import annotations

import math
import statistics
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from typing import Protocol

from daytrader.market import trading_day
from daytrader.models import Bar
from daytrader.paired import difference, difference_verdict, format_difference

TRADING_DAYS = 252
MIN_DAYS = 252  # a year of matched days before a comparison can say anything
BLOCK_DAYS = 21  # monthly rebalances make differences persist for about a month
DUST = 1e-9  # shares: below this a position or a trade is rounding, not a holding


class History:
    """Every symbol's daily closes and dollar volumes, aligned to the data's calendar (the
    sorted days any symbol traded). A symbol missing a day has None there."""

    def __init__(self) -> None:
        self.days: list[date] = []
        self._close: dict[str, list[float | None]] = defaultdict(list)
        self._dollars: dict[str, list[float | None]] = defaultdict(list)
        self._raw_today: dict[str, float] = {}  # today's as-traded closes, where the file has them

    def add(self, day: date, bars: Mapping[str, Bar]) -> None:
        if self.days and day <= self.days[-1]:
            raise ValueError(f"{day} added after {self.days[-1]}")
        self.days.append(day)
        for symbol in set(self._close) | set(bars):
            closes, dollars = self._close[symbol], self._dollars[symbol]
            closes.extend([None] * (len(self.days) - 1 - len(closes)))  # a symbol new today
            dollars.extend([None] * (len(self.days) - 1 - len(dollars)))
            bar = bars.get(symbol)
            closes.append(bar.close if bar else None)
            dollars.append(bar.close * bar.volume if bar else None)
        self._raw_today = {s: b.raw_close for s, b in bars.items() if b.raw_close is not None}

    @property
    def symbols(self) -> list[str]:
        return sorted(self._close)

    def close_ago(self, symbol: str, sessions: int) -> float | None:
        """The close ``sessions`` sessions before the latest (0: today), None if missing."""
        closes = self._close.get(symbol, [])
        return closes[-1 - sessions] if sessions < len(closes) else None

    def traded_price(self, symbol: str) -> float | None:
        """Today's close as traded: the raw close when the file carries one (adjusted
        prices), else the close. For price floors; returns use the adjusted closes."""
        return self._raw_today.get(symbol, self.close_ago(symbol, 0))

    def recent_closes(self, symbol: str, count: int, *, within: int) -> list[float] | None:
        """The last ``count`` closes that exist within the last ``within`` sessions, oldest
        first; None if today's is missing or there are fewer. A one-day gap costs one
        session of reach, not ``count`` days of decisions."""
        window = self._close.get(symbol, [])[-within:]
        if not window or window[-1] is None:
            return None
        present = [c for c in window if c is not None][-count:]
        return present if len(present) == count else None

    def closes(self, symbol: str, count: int) -> list[float] | None:
        """The last ``count`` closes through today, None unless all are present."""
        window = self._close.get(symbol, [])[-count:]
        return window if len(window) == count and None not in window else None  # type: ignore[return-value]

    def median_dollar_volume(self, symbol: str, count: int) -> float | None:
        window = self._dollars.get(symbol, [])[-count:]
        return statistics.median(window) if len(window) == count and None not in window else None  # type: ignore[arg-type]


class DailyStrategy(Protocol):
    def target(self, day: date, history: History) -> dict[str, float] | None: ...


@dataclass(frozen=True, slots=True)
class DailyResult:
    days: tuple[date, ...]
    returns: tuple[float, ...]  # net, close to close (the first day: from starting cash)
    exposure: tuple[float, ...]  # position value / equity at each close
    turnover: tuple[float, ...]  # traded notional / equity at that day's open
    trades: int  # fills (one per symbol per rebalance that changed its shares)
    rebalances: int
    starting_cash: float
    unfilled: tuple[str, ...] = ()  # instruction parts never executed (no open bar since)
    stale: tuple[tuple[str, date], ...] = ()  # held at the end, marked at an old close: (symbol, last bar day)

    @property
    def final_equity(self) -> float:
        return self.starting_cash * math.prod(1 + r for r in self.returns)


def simulate(
    strategy: DailyStrategy,
    bars: Iterable[Bar],
    *,
    starting_cash: float = 25_000.0,
    slippage_bps: float = 2.0,
    start: date | None = None,
    end: date | None = None,
) -> DailyResult:
    """Run ``strategy`` over daily ``bars`` (in day order). With ``start``, earlier days only
    fill the strategy's history (orders off), and the account opens on ``start`` holding
    whatever the strategy last targeted, bought at that day's open. ``end`` is the last day."""
    if starting_cash <= 0 or slippage_bps < 0:
        raise ValueError("starting_cash must be > 0 and slippage_bps >= 0")
    if start and end and end < start:
        raise ValueError(f"end {end} is before start {start}")
    slip = slippage_bps / 10_000
    history, cash, shares, last_close, last_seen = History(), starting_cash, defaultdict(float), {}, {}
    pending: dict[str, float] | None = None  # a new instruction, traded at the next open
    outstanding: dict[str, float] = {}  # parts of the last instruction that had no open yet
    days, returns, exposure, turnover = [], [], [], []
    trades = rebalances = 0
    equity = starting_cash
    for day, today in _by_day(bars):
        if end and day > end:
            break
        if start and day < start:  # warm-up: the strategy sees the day, the account doesn't exist yet
            history.add(day, today)
            target = strategy.target(day, history)
            if target is not None:
                _check_target(target)
                pending = target or None
            continue
        opens = {s: b.open for s, b in today.items()}
        value = cash + sum(n * opens.get(s, last_close.get(s, 0.0)) for s, n in shares.items())
        traded = 0.0
        if pending is not None:  # a new instruction replaces whatever was outstanding
            outstanding = {s: pending.get(s, 0.0) for s in set(pending) | set(shares)}
            pending, rebalances = None, rebalances + 1
        if ready := {s: w for s, w in outstanding.items() if s in opens}:
            cash, traded, fills = _rebalance(ready, shares, opens, cash, value, slip)
            trades += fills
            outstanding = {s: w for s, w in outstanding.items() if s not in opens}
        turnover.append(traded / value if value > 0 else 0.0)
        last_close.update({s: b.close for s, b in today.items()})
        last_seen.update(dict.fromkeys(today, day))
        positions = sum(n * last_close[s] for s, n in shares.items())
        new_equity = cash + positions
        days.append(day)
        returns.append(new_equity / equity - 1)
        exposure.append(positions / new_equity if new_equity > 0 else 0.0)
        equity = new_equity
        history.add(day, today)
        target = strategy.target(day, history)
        if target is not None:
            _check_target(target)
            pending = target
    final = days[-1] if days else None
    unfilled = tuple(sorted(s for s, w in outstanding.items() if abs(w * equity) > DUST or shares.get(s, 0) > DUST))
    stale = tuple(sorted((s, last_seen[s]) for s, n in shares.items() if n > DUST and last_seen.get(s) != final))
    return DailyResult(
        tuple(days), tuple(returns), tuple(exposure), tuple(turnover), trades, rebalances, starting_cash, unfilled, stale,
    )


def _by_day(bars: Iterable[Bar]) -> Iterable[tuple[date, dict[str, Bar]]]:
    day, today = None, {}
    for bar in bars:
        d = trading_day(bar.ts)
        if day is not None and d < day:
            raise ValueError(f"bars out of order: {bar.symbol} {d} after {day}")
        if d != day:
            if day is not None:
                yield day, today
            day, today = d, {}
        if bar.symbol in today:
            raise ValueError(f"two bars for {bar.symbol} on {d}: daily bars expected (minute bars?)")
        today[bar.symbol] = bar
    if day is not None:
        yield day, today


def _check_target(target: Mapping[str, float]) -> None:
    if any(not math.isfinite(w) or w < 0 for w in target.values()) or sum(target.values()) > 1 + 1e-9:
        raise ValueError(f"target weights must be >= 0 and sum to <= 1, got {dict(target)}")


def _rebalance(
    target: Mapping[str, float], shares: dict[str, float], opens: Mapping[str, float], cash: float, value: float, slip: float
) -> tuple[float, float, int]:
    """Trade every symbol in ``target`` (all with an open today) to its weight of ``value``
    at today's open; other holdings are untouched. Returns (cash, traded notional, fills)."""
    want = {s: w * value / opens[s] for s, w in target.items()}
    traded, fills = 0.0, 0
    for symbol, n in sorted(want.items()):  # sells first: they fund the buys
        if (delta := n - shares[symbol]) < -DUST:
            cash += -delta * opens[symbol] * (1 - slip)
            traded, fills, shares[symbol] = traded - delta * opens[symbol], fills + 1, n
    for symbol, n in sorted(want.items()):
        if (delta := n - shares[symbol]) > DUST:
            price = opens[symbol] * (1 + slip)
            delta = min(delta, cash / price)  # never borrow: slippage makes a fully invested target overshoot
            if delta > DUST:
                cash -= delta * price
                traded, fills, shares[symbol] = traded + delta * opens[symbol], fills + 1, shares[symbol] + delta
    for symbol in [s for s, n in shares.items() if n <= DUST]:
        del shares[symbol]
    return max(cash, 0.0), traded, fills


# -- statistics and the paired comparison ------------------------------------------


@dataclass(frozen=True, slots=True)
class Stats:
    total_pct: float
    cagr_pct: float
    vol_pct: float  # annualized
    sharpe: float  # annualized, zero risk-free rate
    max_drawdown_pct: float
    exposure: float  # average fraction invested at the close
    turnover: float  # traded notional per year, multiple of equity


def stats(result: DailyResult) -> Stats:
    r = result.returns
    growth = math.prod(1 + x for x in r)
    sd = statistics.stdev(r) if len(r) > 1 else 0.0
    peak, worst, level = 1.0, 0.0, 1.0
    for x in r:
        level *= 1 + x
        peak = max(peak, level)
        worst = min(worst, level / peak - 1)
    return Stats(
        (growth - 1) * 100,
        (growth ** (TRADING_DAYS / len(r)) - 1) * 100 if r and growth > 0 else -100.0,
        sd * math.sqrt(TRADING_DAYS) * 100,
        statistics.fmean(r) / sd * math.sqrt(TRADING_DAYS) if sd else 0.0,
        worst * 100,
        statistics.fmean(result.exposure) if r else 0.0,
        statistics.fmean(result.turnover) * TRADING_DAYS if r else 0.0,
    )


def format_stats(name: str, result: DailyResult) -> str:
    s = stats(result)
    return (
        f"{name:<15} {s.total_pct:+8.2f}%  CAGR {s.cagr_pct:+6.2f}%  vol {s.vol_pct:5.1f}%  Sharpe {s.sharpe:+.2f}"
        f"  max DD {s.max_drawdown_pct:6.1f}%  invested {s.exposure:.0%}  turnover {s.turnover:.1f}x/yr"
        f"  {result.trades} fills"
    )


def compare_daily(rule: DailyResult, control: DailyResult, name: str = "benchmark") -> str:
    """Rule minus control, day by day: the daily interval, 21-day blocks, and the control
    scaled to the rule's average exposure (refit in each block resample). RULE BEATS needs
    all three above zero and a year of days; see ``daytrader.paired`` for the statistics."""
    if rule.days != control.days:
        raise ValueError("the two runs must cover the same days")
    if not rule.days:
        return f"PAIRED vs {name.upper()} (0 days)\nPaired verdict  NOT ENOUGH DATA: no days."
    diff = difference(rule.returns, control.returns, rule.exposure, control.exposure, block_days=BLOCK_DAYS)
    return "\n".join([
        f"PAIRED vs {name.upper()} ({diff.days} days, same starting cash and costs)",
        *format_difference(diff, name),
        f"Paired verdict  {difference_verdict(diff, name, min_days=MIN_DAYS)}",
    ])
