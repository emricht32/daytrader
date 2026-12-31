"""Core value types shared by every layer. No I/O lives here."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum


def check(name: str, value: float, ok: bool, rule: str) -> None:
    """Raise ValueError naming the field unless ``ok`` holds and ``value`` is finite."""
    if not ok or not math.isfinite(value):
        raise ValueError(f"{name} must be {rule}, got {value!r}")


class Side(Enum):
    LONG = 1
    SHORT = -1

    @property
    def sign(self) -> int:
        return self.value


@dataclass(frozen=True, slots=True)
class Bar:
    """One 1-minute OHLCV bar. ``ts`` is the bar's *start* time: tz-aware and on the minute
    grid. Invalid bars are rejected here, at ingestion, so a NaN can never reach equity or
    the loss check, and a 09:45:01 "bar" can't fill an order before 09:45's close is known.

    ``trades`` (number of trade prints, Alpaca ``n``) and ``vwap`` (volume-weighted average
    price, Alpaca ``vw``) are None when the source doesn't provide them (an older CSV or
    store). Trades are prints, not orders: one order can fill as many prints. Like volume,
    they depend on the feed (SIP vs IEX)."""

    symbol: str
    ts: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0
    trades: int | None = None
    vwap: float | None = None
    # the as-traded close when the prices are adjusted (daily universe files): a $5 floor is
    # a fact about the price people paid, not about a price rescaled by a later split
    raw_close: float | None = None

    def __post_init__(self) -> None:
        where = f"bad bar {self.symbol} {self.ts.isoformat()}"
        if self.ts.tzinfo is None or self.ts.second or self.ts.microsecond:
            raise ValueError(f"{where}: not a tz-aware whole minute")
        prices = (self.open, self.high, self.low, self.close)
        consistent = self.low <= min(self.open, self.close) and self.high >= max(self.open, self.close)
        if not (all(math.isfinite(p) and p > 0 for p in prices) and consistent):
            raise ValueError(f"{where}: OHLC {prices}")
        if not (math.isfinite(self.volume) and self.volume >= 0):
            raise ValueError(f"{where}: volume {self.volume!r}")
        if self.trades is not None and not (type(self.trades) is int and self.trades >= 0):
            raise ValueError(f"{where}: trades {self.trades!r}")
        number = isinstance(self.vwap, float | int) and not isinstance(self.vwap, bool)
        if self.vwap is not None and not (number and math.isfinite(self.vwap) and self.vwap > 0):
            raise ValueError(f"{where}: vwap {self.vwap!r}")
        raw = isinstance(self.raw_close, float | int) and not isinstance(self.raw_close, bool)
        if self.raw_close is not None and not (raw and math.isfinite(self.raw_close) and self.raw_close > 0):
            raise ValueError(f"{where}: raw_close {self.raw_close!r}")

    @property
    def end(self) -> datetime:
        """When the bar's close printed (and became known)."""
        return self.ts + timedelta(minutes=1)


@dataclass(frozen=True, slots=True)
class Signal:
    """A strategy's trade idea. Risk decides whether (and how big) it happens.

    ``stop`` always protects the position at the broker. ``target`` may be ``no_target(side)``
    (no take-profit). ``exit_at``: a scheduled market exit, filled at the first bar starting
    at or after it. ``size_pct``: size as this % of equity in notional (equal-dollar
    strategies) instead of from the stop distance; ``stop`` is then only a protective stop.
    ``target_r``: re-anchor the take-profit to the ACTUAL fill, at ``target_r`` times the
    fill-to-stop distance (``target`` is then the plan at the signal price)."""

    symbol: str
    side: Side
    entry: float
    stop: float
    target: float
    reason: str = ""
    exit_at: datetime | None = None
    size_pct: float | None = None
    target_r: float | None = None

    def __post_init__(self) -> None:
        sign = self.side.sign
        if (self.entry - self.stop) * sign <= 0:
            raise ValueError(f"stop {self.stop} is on the wrong side of entry {self.entry} for {self.side.name}")
        if (self.target - self.entry) * sign <= 0:
            raise ValueError(f"target {self.target} is on the wrong side of entry {self.entry} for {self.side.name}")
        if self.size_pct is not None:
            check("size_pct", self.size_pct, 0 < self.size_pct <= 100, "in (0, 100]")
        if self.target_r is not None:
            check("target_r", self.target_r, self.target_r > 0, "> 0")
        if self.exit_at is not None and (self.exit_at.second or self.exit_at.microsecond):
            # minute bars can't say what happened inside a minute: an exit at 15:35:30 would
            # be filled as if at a bar boundary, so refuse it rather than guess
            raise ValueError(f"exit_at {self.exit_at} must be on a whole minute (minute bars have no intrabar timing)")

    @property
    def risk_per_share(self) -> float:
        return abs(self.entry - self.stop)


def no_target(side: Side) -> float:
    """A take-profit no price can reach: every 'traded through it' comparison is False."""
    return side.sign * math.inf


@dataclass(frozen=True, slots=True)
class BracketOrder:
    """Entry plus a protective stop and a take-profit limit (one-cancels-other). The entry
    is a limit at ``limit`` (None: market). It may only fill on a bar starting before
    ``expires_at`` (None: no expiry). ``exit_at``: scheduled market exit once filled.
    ``target_r``: the take-profit is set at fill time, ``target_r`` x fill-to-stop away."""

    symbol: str
    side: Side
    qty: int
    stop: float
    target: float
    reason: str = ""
    placed_at: datetime | None = None
    expires_at: datetime | None = None
    limit: float | None = None
    exit_at: datetime | None = None
    target_r: float | None = None


@dataclass(frozen=True, slots=True)
class Position:
    """An open position as a broker reports it: what you hold, its latest mark, and the
    reason for a market exit already requested but not yet filled (if any). The exit fills
    on the first bar starting at or after ``exit_requested_at`` (None: the next bar)."""

    symbol: str
    side: Side
    qty: int
    entry_price: float
    stop: float
    target: float
    opened_at: datetime
    mark: float
    entry_commission: float = 0.0
    exit_requested: str | None = None
    exit_requested_at: datetime | None = None
    marked_at: datetime | None = None  # end of the bar whose close is ``mark`` (None: unknown)
    exit_at: datetime | None = None  # scheduled market exit (None: only stop, target, EOD)

    @property
    def unrealized(self) -> float:
        return (self.mark - self.entry_price) * self.qty * self.side.sign


@dataclass(frozen=True, slots=True)
class Trade:
    """A closed round trip."""

    symbol: str
    side: Side
    qty: int
    entry_price: float
    exit_price: float
    stop: float  # initial stop, used for the R multiple
    opened_at: datetime
    closed_at: datetime
    exit_reason: str
    commission: float = 0.0

    @property
    def pnl(self) -> float:
        gross = (self.exit_price - self.entry_price) * self.qty * self.side.sign
        return gross - self.commission

    @property
    def r_multiple(self) -> float:
        risk = abs(self.entry_price - self.stop) * self.qty
        return self.pnl / risk if risk else 0.0


@dataclass(frozen=True, slots=True)
class AccountSnapshot:
    equity: float
    open_symbols: frozenset[str]  # open positions AND pending entries
    fee_per_share: float = 0.0  # commission per share per side (entry and exit each pay it)

    @property
    def open_count(self) -> int:
        return len(self.open_symbols)
