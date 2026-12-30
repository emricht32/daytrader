"""Risk manager: position sizing, daily kill switch, PDT counter, entry windows.

This is the part that keeps one bad day from wiping out the account. It holds
per-day state but does no I/O, so it's trivially testable.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from daytrader.market import (
    CLOSE, ET, business_days_back, minutes_since_open, minutes_until_close, session_close, trading_day,
)
from daytrader.models import AccountSnapshot, Side, Signal, check


@dataclass(frozen=True, slots=True)
class RiskConfig:
    risk_per_trade_pct: float = 0.5  # % of equity lost if the stop is hit
    max_position_pct: float = 25.0  # cap on notional per position, % of equity
    max_daily_loss_pct: float = 2.0  # kill switch: flatten + stop for the day
    max_open_positions: int = 2
    max_trades_per_day: int = 4
    no_entry_first_minutes: int = 5
    no_entry_last_minutes: int = 15
    entry_ttl_minutes: int = 2  # an approved entry must fill on a bar starting this soon, or it's canceled
    entry_limit_r: float = 0.1  # entry is a limit this many R beyond the signal price; size assumes it fills there
    flatten_at: time = time(15, 55)  # on early-close days: the same offset before the 13:00 close
    allow_short: bool = False
    enforce_pdt: bool = True
    pdt_equity_threshold: float = 25_000.0
    pdt_max_day_trades: int = 3  # per rolling 5 business days
    excluded_symbols: frozenset[str] = frozenset({"WMT"})

    def __post_init__(self) -> None:
        check("risk_per_trade_pct", self.risk_per_trade_pct, 0 < self.risk_per_trade_pct <= 100, "in (0, 100]")
        check("max_position_pct", self.max_position_pct, 0 < self.max_position_pct <= 100, "in (0, 100]")
        check("max_daily_loss_pct", self.max_daily_loss_pct, 0 < self.max_daily_loss_pct < 100, "in (0, 100)")
        check("max_open_positions", self.max_open_positions, self.max_open_positions >= 1, ">= 1")
        check("max_trades_per_day", self.max_trades_per_day, self.max_trades_per_day >= 1, ">= 1")
        check("no_entry_first_minutes", self.no_entry_first_minutes, self.no_entry_first_minutes >= 0, ">= 0")
        check("no_entry_last_minutes", self.no_entry_last_minutes, self.no_entry_last_minutes >= 0, ">= 0")
        check("entry_ttl_minutes", self.entry_ttl_minutes, self.entry_ttl_minutes >= 1, ">= 1")
        check("entry_limit_r", self.entry_limit_r, 0 <= self.entry_limit_r <= 1, "in [0, 1]")
        check("pdt_equity_threshold", self.pdt_equity_threshold, self.pdt_equity_threshold >= 0, ">= 0")
        check("pdt_max_day_trades", self.pdt_max_day_trades, self.pdt_max_day_trades >= 0, ">= 0")


@dataclass(frozen=True, slots=True)
class Decision:
    approved: bool
    qty: int = 0
    reason: str = "approved"
    entry_limit: float | None = None  # worst price the entry may fill at

    @classmethod
    def reject(cls, reason: str) -> Decision:
        return cls(approved=False, reason=reason)


class RiskManager:
    def __init__(self, config: RiskConfig = RiskConfig()) -> None:
        self._config = config
        self._day: date | None = None
        self._day_start_equity = 0.0
        self._halted = False
        self._paused = False  # set by an operator (MCP pause / flatten_all); only blocks entries
        self._resumed_at: datetime | None = None  # entries decided before this stay blocked
        self._saved_session: tuple[date, float, bool] | None = None
        self._entry_days: list[date] = []  # every entry is a day trade: we always flatten by the close

    @property
    def halted(self) -> bool:
        return self._halted

    @property
    def paused(self) -> bool:
        return self._paused

    def set_paused(self, paused: bool, at: datetime | None = None) -> None:
        """Pausing blocks entries at once. Resuming at ``at`` unblocks only decisions made at
        or after it: a backlog of older bars can't authorize a retroactive entry."""
        self._paused = paused
        self._resumed_at = None if paused else at

    @property
    def day_start_equity(self) -> float:
        return self._day_start_equity

    def restore_entries(self, days: Iterable[date]) -> None:
        """Reload past entries (from the journal) so a restart can't reset the PDT or per-day limits."""
        self._entry_days.extend(days)

    def restore_session(self, day: date, start_equity: float, halted: bool) -> None:
        """A restart on ``day`` keeps that day's original baseline and halt state, so it
        can't buy a fresh daily loss allowance."""
        self._saved_session = (day, start_equity, halted)

    def start_day(self, day: date, equity: float) -> None:
        """A nonfinite or nonpositive baseline would make every loss check fail open
        (NaN compares False), so the day starts halted instead."""
        halted = False
        if self._saved_session is not None and self._saved_session[0] == day:
            _, equity, halted = self._saved_session
        self._day = day
        self._day_start_equity = equity
        self._halted = halted or not (math.isfinite(equity) and equity > 0)
        window_start = business_days_back(day, 4)  # 5 business days including today
        self._entry_days = [d for d in self._entry_days if d >= window_start]

    def update_equity(self, equity: float) -> bool:
        """True only at the moment the daily loss limit trips. Nonfinite equity (bad data
        slipped through) trips it too: fail closed, never open."""
        if self._halted:
            return False
        floor = self._day_start_equity * (1 - self._config.max_daily_loss_pct / 100)
        self._halted = not math.isfinite(equity) or equity <= floor
        return self._halted

    def should_flatten(self, now: datetime) -> bool:
        return now >= self.flatten_time(trading_day(now))

    def flatten_time(self, day: date) -> datetime:
        """When ``day``'s end-of-day exit is decided."""
        before_close = datetime.combine(day, CLOSE) - datetime.combine(day, self._config.flatten_at)
        return datetime.combine(day, session_close(day), ET) - before_close

    def evaluate(self, signal: Signal, account: AccountSnapshot, now: datetime) -> Decision:
        c = self._config
        if not math.isfinite(account.equity):
            return Decision.reject("equity not finite")
        if self._halted:
            return Decision.reject("halted: daily loss limit")
        if self._paused or (self._resumed_at is not None and now < self._resumed_at):
            return Decision.reject("paused by operator")
        if signal.symbol in c.excluded_symbols:
            return Decision.reject("excluded symbol")
        if signal.side is Side.SHORT and not c.allow_short:
            return Decision.reject("shorting disabled")
        if not self._in_entry_window(now):
            return Decision.reject("outside entry window")
        if signal.exit_at is not None and signal.exit_at <= now:
            return Decision.reject("scheduled exit already passed")  # it would buy after its own exit
        if signal.symbol in account.open_symbols:
            return Decision.reject("already in symbol")
        if account.open_count >= c.max_open_positions:
            return Decision.reject("max open positions")
        if self._entry_days.count(self._day) >= c.max_trades_per_day:
            return Decision.reject("max trades per day")
        if self._pdt_blocked(account.equity):
            return Decision.reject("PDT limit")
        limit = signal.entry + signal.side.sign * c.entry_limit_r * signal.risk_per_share
        if signal.size_pct is not None:  # equal-dollar: the stop only protects, it doesn't size
            qty = math.floor(account.equity * min(signal.size_pct, c.max_position_pct) / 100 / limit)
        else:
            loss_per_share = abs(limit - signal.stop) + 2 * account.fee_per_share  # round-trip fees are known up front
            qty = self._size(limit, loss_per_share, account.equity)
        if qty < 1:
            return Decision.reject("size rounds to 0 shares")
        return Decision(approved=True, qty=qty, entry_limit=limit)

    def record_entry(self, day: date) -> None:
        self._entry_days.append(day)

    def release_entry(self, day: date) -> None:
        """An approved entry was canceled unfilled: it no longer counts against any limit."""
        if day in self._entry_days:
            self._entry_days.remove(day)

    def entry_expiry(self, decided_at: datetime, exit_at: datetime | None = None) -> datetime:
        """The entry approved at ``decided_at`` may only fill on a bar starting BEFORE this:
        the end of the entry window, never more than ``entry_ttl_minutes`` after the
        decision (a morning signal must not fill on a bar hours later), and never at or after
        the signal's own scheduled exit ``exit_at``.

        ``entry_ttl_minutes = 1`` makes it "the next bar or nothing": the entry fills at that
        bar's open, or at its limit inside that bar if the open gapped past the limit, else
        it expires. Larger values let a capped entry wait for a later bar."""
        c = self._config
        day = trading_day(decided_at)
        window_end = min(
            datetime.combine(day, session_close(day), ET) - timedelta(minutes=c.no_entry_last_minutes),
            self.flatten_time(day),
        )
        latest = min(window_end, decided_at + timedelta(minutes=c.entry_ttl_minutes))
        return latest if exit_at is None else min(latest, exit_at)

    def _in_entry_window(self, now: datetime) -> bool:
        c = self._config
        return (
            minutes_since_open(now) >= c.no_entry_first_minutes
            and minutes_until_close(now) > c.no_entry_last_minutes
            and not self.should_flatten(now)
        )

    def _pdt_blocked(self, equity: float) -> bool:
        c = self._config
        return (
            c.enforce_pdt
            and equity < c.pdt_equity_threshold
            and len(self._entry_days) >= c.pdt_max_day_trades
        )

    def _size(self, price: float, loss_per_share: float, equity: float) -> int:
        """Shares such that a stop-out from ``price`` loses at most the per-trade risk,
        fees included. This is PLANNED risk: a gap through the stop, or stop slippage, can
        lose more. It is not a loss cap."""
        c = self._config
        by_risk = equity * c.risk_per_trade_pct / 100 / loss_per_share
        by_notional = equity * c.max_position_pct / 100 / price
        return math.floor(min(by_risk, by_notional))
