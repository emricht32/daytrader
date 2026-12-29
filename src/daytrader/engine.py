"""The trading loop. Identical for backtests, paper trading and (later) live trading.

Only the bar source and the Broker implementation change between those modes.

Bars are processed one MINUTE at a time, never one bar at a time, so results can't depend
on the order bars arrive in:

1. Bars are buffered per minute (several minutes may be open at once).
2. The oldest open minute CLOSES when a later minute exists and either every held symbol
   (open position or pending entry) has reported for it, or the lateness deadline passed:
   a bar ``lateness_minutes`` newer arrived (bar time) or, live, ``close_due`` saw the wall
   clock pass minute end + grace. ``finish`` closes everything.
3. A closing minute runs at its DECISION time, the minute's end (bar start + 1 minute):
   every symbol's fills (sorted by symbol) -> portfolio checks (daily loss halt, EOD
   flatten) on fresh marks -> strategy signals (sorted by symbol).
4. A bar for an already-closed minute, or a second bar for a symbol in an open minute, is
   ignored and journaled. If an ignored late bar belonged to a HELD symbol, the outcome it
   could have changed is unknowable: it's counted in ``late_held_bars`` and the run is
   reported INCOMPLETE, never clean.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Iterable
from datetime import date, datetime, timedelta

from daytrader.brokers.base import BarDriven, Broker
from daytrader.journal import Journal
from daytrader.market import trading_day
from daytrader.models import Bar, BracketOrder, Position, Side, Signal, Trade
from daytrader.risk import Decision, RiskManager
from daytrader.strategies.base import Strategy

log = logging.getLogger(__name__)
MINUTE = timedelta(minutes=1)


class Engine:
    def __init__(
        self,
        strategy: Strategy,
        risk: RiskManager,
        broker: Broker,
        journal: Journal,
        *,
        lateness_minutes: int = 2,
        wall_grace: timedelta = timedelta(seconds=15),
    ) -> None:
        self._strategy = strategy
        self._risk = risk
        self._broker = broker
        self._journal = journal
        self._lateness = timedelta(minutes=lateness_minutes)
        self._wall_grace = wall_grace
        self._day: date | None = None
        self._decided_at: datetime | None = None
        self._open: dict[datetime, dict[str, Bar]] = {}  # minute -> symbol -> bar
        self._closed_through: datetime | None = None
        self.trades: list[Trade] = []
        self.rejections: Counter[str] = Counter()
        self.ignored_bars = 0
        self.late_held_bars = 0  # ignored late bars of held symbols: outcome unknowable
        self.unresolved: list[str] = []  # symbols still open when the run ended
        self._checkpointed = _position_key(broker.positions())  # restored positions are already saved

    def run(self, bars: Iterable[Bar]) -> None:
        for bar in bars:
            self.on_bar(bar)
        self.finish("end_of_data")

    def on_bar(self, bar: Bar) -> None:
        if self._closed_through is not None and bar.ts <= self._closed_through:
            self._ignore(bar, f"minute {bar.ts:%H:%M} already closed", late=True)
            return
        minute = self._open.setdefault(bar.ts, {})
        if bar.symbol in minute:
            self._ignore(bar, "duplicate in open minute", late=False)
            return
        minute[bar.symbol] = bar
        self._close_ready()

    def close_due(self, now: datetime) -> None:
        """Live only: close every open minute whose bars are overdue by the wall clock, so
        feed silence can't stall decisions. Closing never invents a fill: a symbol with no
        bar simply has no fill that minute."""
        while self._open and now >= min(self._open) + MINUTE + self._wall_grace:
            self._close_minute(min(self._open))

    def finish(self, reason: str) -> None:
        """Call when the bar source ends or the bot shuts down. Positions that get no later
        bar to exit on stay open and are reported as unresolved, not as fake sales."""
        while self._open:
            self._close_minute(min(self._open))
        if self._decided_at is None:
            return
        self._flatten(reason)
        self._collect(force=True)  # persist final marks: a restart resumes these positions
        positions = sorted(self._broker.positions(), key=lambda p: p.symbol)
        self.unresolved = [p.symbol for p in positions]
        for p in positions:
            detail = f"{p.symbol} x{p.qty}: exit requested ({p.exit_requested}), not filled by run end ({reason}); resumes on restart"
            log.warning("UNRESOLVED %s", detail)
            self._journal.record_event(self._decided_at, "unresolved", detail)

    # -- minute batching ---------------------------------------------------

    def _close_ready(self) -> None:
        while len(self._open) > 1:
            oldest, newest = min(self._open), max(self._open)
            complete = self._broker.account().open_symbols <= self._open[oldest].keys()
            if not (complete or newest - oldest >= self._lateness):
                return  # a held symbol may still report for `oldest`: wait
            self._close_minute(oldest)

    def _close_minute(self, minute: datetime) -> None:
        batch = self._open.pop(minute)
        bars = [batch[symbol] for symbol in sorted(batch)]
        self._closed_through = minute
        self._decided_at = minute + MINUTE
        self._roll_day(minute)
        if isinstance(self._broker, BarDriven):
            for bar in bars:
                self._broker.process_bar(bar)
        self._collect()

        equity = self._broker.account().equity
        if self._risk.update_equity(equity):
            log.warning("HALT daily loss limit hit, equity %.2f", equity)
            self._journal.record_event(self._decided_at, "halt", f"daily loss limit hit, equity {equity:.2f}")
            self._journal.save_session(self._day, self._risk.day_start_equity, halted=True)
            self._flatten("daily_loss_limit")
        if self._risk.should_flatten(self._decided_at):
            self._flatten("eod")
            return

        for bar in bars:
            signal = self._strategy.on_bar(bar)
            if signal is not None:
                self._handle(signal)

    def _ignore(self, bar: Bar, why: str, *, late: bool) -> None:
        self.ignored_bars += 1
        detail = f"{bar.symbol} {bar.ts.isoformat()}: {why}"
        if late and bar.symbol in self._broker.account().open_symbols:
            self.late_held_bars += 1
            log.warning("LATE bar for held %s: risk outcome of that minute is unknowable", detail)
            self._journal.record_event(bar.ts, "late_held_bar", detail)
            return
        log.warning("IGNORED bar %s", detail)
        self._journal.record_event(bar.ts, "ignored_bar", detail)

    # -- decisions ---------------------------------------------------------

    def _handle(self, signal: Signal) -> None:
        decision = self._risk.evaluate(signal, self._broker.account(), self._decided_at)
        self._journal.record_decision(self._decided_at, signal, decision)
        log.info(
            "SIGNAL %s %s @ %.2f stop %.2f target %.2f -> %s",
            signal.symbol, signal.side.name, signal.entry, signal.stop, signal.target, _outcome(signal, decision),
        )
        if not decision.approved:
            self.rejections[decision.reason] += 1
            return
        self._broker.submit_bracket(
            BracketOrder(
                signal.symbol, signal.side, decision.qty, signal.stop, signal.target, signal.reason,
                placed_at=self._decided_at, expires_at=self._risk.entry_expiry(self._decided_at),
            )
        )
        self._risk.record_entry(trading_day(self._decided_at))

    def _roll_day(self, minute: datetime) -> None:
        day = trading_day(minute)
        if day == self._day:
            return
        if self._day is not None:
            self._flatten("missed_eod")  # safety net: exits fill at today's first bars, never backdated
        self._day = day
        self._risk.start_day(day, self._broker.account().equity)
        self._journal.save_session(day, self._risk.day_start_equity, self._risk.halted)

    def _flatten(self, reason: str) -> None:
        if self._broker.flatten_all(reason):
            log.info("FLATTEN requested (%s): market exits fill on each symbol's next bar", reason)
            self._journal.record_event(self._decided_at, "flatten", reason)
        self._collect()

    def _collect(self, *, force: bool = False) -> None:
        for order, reason in self._broker.drain_canceled_entries():
            self._risk.release_entry(trading_day(order.placed_at or self._decided_at))
            log.info("CANCELED entry %s x%d (%s)", order.symbol, order.qty, reason)
            self._journal.record_event(self._decided_at, "entry_canceled", f"{order.symbol} x{order.qty}: {reason}")
        trades = self._broker.drain_closed_trades()
        for trade in trades:
            log.info(
                "CLOSED %s %s x%d %.2f -> %.2f (%s) P&L %+.2f (%+.2fR)",
                trade.symbol, trade.side.name, trade.qty, trade.entry_price, trade.exit_price,
                trade.exit_reason, trade.pnl, trade.r_multiple,
            )
            self.trades.append(trade)
        # Checkpoint when trades closed or the position set / exit requests changed. Marks
        # alone don't trigger a write: after a crash, a mark is at worst one change stale.
        positions = self._broker.positions()
        key = _position_key(positions)
        if trades or force or key != self._checkpointed:
            self._journal.checkpoint(trades, positions)
            self._checkpointed = key


def _position_key(positions: Iterable[Position]) -> tuple[tuple[str, str], ...]:
    return tuple(sorted((p.symbol, p.exit_requested or "") for p in positions))


def _outcome(signal: Signal, decision: Decision) -> str:
    if not decision.approved:
        return f"rejected ({decision.reason})"
    action = "BUY" if signal.side is Side.LONG else "SELL SHORT"
    return f"{action} x{decision.qty}"
