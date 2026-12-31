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
   exits already due before the minute's open (missed EOD, halt, an EOD time that fell in
   a gap with no bars) and scheduled exits due by the decision time are requested -> every
   symbol's fills (sorted by symbol) -> portfolio checks (daily loss halt, EOD flatten) on
   fresh marks -> the strategy sees the whole minute's bars and returns its signals (it sees
   every minute; signals decided at or after the EOD flatten time are dropped).
4. A bar for an already-closed minute, or a second bar for a symbol in an open minute, is
   ignored and journaled. If an ignored late bar belonged to a HELD symbol, the outcome it
   could have changed is unknowable: it's counted in ``late_held_bars`` and the run is
5. Every exit request carries the market time it was made; it fills only on a bar that
   STARTED at or after it. Operator commands apply at the time the session applies them,
   so a backlog of older bars can't fill a manual exit or authorize an entry after resume.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Iterable
from datetime import date, datetime, timedelta

from daytrader.brokers.base import BarDriven, Broker, Polled
from daytrader.exposure import ExposureLog, Late
from daytrader.journal import Journal
from daytrader.market import ET, trading_day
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
        resume_from: datetime | None = None,
        flatten_on_finish: bool = True,
    ) -> None:
        """``resume_from``: the last minute the journaled state reflects. Older bars are
        rejected, and a first bar on a later day enforces the missed EOD flatten.
        ``flatten_on_finish`` False: stopping the session leaves positions open at the broker
        (a real broker's stop and target keep protecting them) instead of requesting exits."""
        self._flatten_on_finish = flatten_on_finish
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
        self._saved_through: datetime | None = None  # resume point last written to the journal
        self._resumed_day: date | None = None
        self._exposure = ExposureLog()
        self.trades: list[Trade] = []
        self.rejections: Counter[str] = Counter()
        self._ran = False  # any bar seen yet (warm_up only before that)
        self.halt_days: list[date] = []  # days the daily loss limit flattened everything
        self.ignored_bars = 0
        self.late_held_bars = 0  # ignored late bars of symbols exposed that minute: outcome unknowable
        self.unresolved: list[str] = []  # symbols still open when the run ended
        self._checkpointed = _position_key(broker.positions())  # restored positions are already saved
        if resume_from is not None:
            self._closed_through, self._decided_at = resume_from, resume_from + MINUTE
            self._saved_through = resume_from
            self._resumed_day = trading_day(resume_from)
            for p in broker.positions():
                self._exposure.record(p.opened_at, resume_from, [p.symbol])

    @property
    def open_symbols(self) -> frozenset[str]:
        """Symbols with an open position or a pending entry at the broker."""
        return self._broker.account().open_symbols

    @property
    def flat(self) -> bool:
        return not self.open_symbols

    def run(self, bars: Iterable[Bar]) -> None:
        for bar in bars:
            self.on_bar(bar)
        self.finish("end_of_data")

    def warm_up(self, bars: Iterable[Bar]) -> None:
        """Show the strategy history from BEFORE this run, one whole minute at a time, with
        orders off: its signals are discarded, nothing reaches risk, the broker or the journal.
        So lookbacks (20-session baselines, a monthly universe) are as full on the run's first
        day as in one continuous replay. ``bars`` must be in time order and end before the
        run's first bar; like a live minute, the first bar per symbol in a minute wins."""
        if self._ran:
            raise RuntimeError("warm_up must run before the first bar")
        ts, minute = None, {}
        for bar in bars:
            if ts is not None and bar.ts < ts:
                raise ValueError(f"warm-up bars out of order: {bar.symbol} {bar.ts} after {ts}")
            if bar.ts != ts:
                self._warm(minute)
                ts, minute = bar.ts, {}
            minute.setdefault(bar.symbol, bar)
        self._warm(minute)

    def _warm(self, minute: dict[str, Bar]) -> None:
        if minute:
            self._strategy.on_minute([minute[symbol] for symbol in sorted(minute)])

    def on_bar(self, bar: Bar) -> None:
        self._ran = True
        if self._closed_through is not None and bar.ts <= self._closed_through:
            self._ignore_late(bar)
            return
        minute = self._open.setdefault(bar.ts, {})
        if bar.symbol in minute:
            self._record_ignored(bar, "duplicate in open minute")
            return
        minute[bar.symbol] = bar
        self._close_ready()

    def close_due(self, now: datetime) -> None:
        """Live only: the wall clock is the authority on which minutes are over. Close every
        buffered minute that is overdue (end + grace), mark minutes with no bars at all as
        closed too (a bar for them later is late), checkpoint, and request the EOD exit even if
        nothing is buffered. Never invents a fill: requested exits fill on each symbol's next bar.

        The checkpoint here, about once a second and only when the resume point moved, keeps
        it and the saved marks current through quiet stretches: a restart rejects bars from
        minutes already over, and `daytrader mcp` reports prices at most a minute old.
        Backtests never call this (they never resume), so they skip the per-minute write."""
        due = (now - MINUTE - self._wall_grace).astimezone(ET).replace(second=0, microsecond=0)
        self._sync()
        while self._open and min(self._open) <= due:
            self._close_minute(min(self._open))
        if self._closed_through is not None and due > self._closed_through:
            self._exposure.record(self._closed_through + MINUTE, due, self._broker.account().open_symbols)
            self._closed_through = due
        if self._closed_through != self._saved_through:
            self._collect(force=True)
        if self._day is None or not self._broker.account().open_symbols:
            return
        if trading_day(now) != self._day:
            self._flatten("missed_eod", at=now)
        elif self._risk.should_flatten(now):
            self._flatten("eod", at=self._risk.flatten_time(self._day))

    def set_paused(self, paused: bool, at: datetime) -> int:
        """Operator control. Paused: no new entries, and approved entries not yet filled are
        canceled; stops, targets and the EOD exit keep working. Resumed: entries decided at
        or after ``at`` are allowed again. Saved in the journal, so a restart stays paused.
        Returns how many pending entries the pause canceled."""
        self._risk.set_paused(paused, at)
        self._journal.save_paused(paused, at)
        self._journal.record_event(at, "pause" if paused else "resume", "operator")
        if not paused:
            return 0
        canceled = self._broker.cancel_entries("paused")
        self._collect(at=at)
        return canceled

    def flatten_all(self, reason: str, at: datetime) -> int:
        """Cancel pending entries and request market exits as of ``at``; each fills on the
        first bar of its symbol starting at or after ``at``. Returns how many orders that touched."""
        return self._flatten(reason, at=at)

    def finish(self, reason: str) -> None:
        """Call when the bar source ends or the bot shuts down. Positions that get no later
        bar to exit on stay open and are reported as unresolved, not as fake sales."""
        while self._open:
            self._close_minute(min(self._open))
        if self._decided_at is None:
            return
        if self._flatten_on_finish:
            self._flatten(reason)
        self._collect(force=True)  # persist final marks: a restart resumes these positions
        positions = sorted(self._broker.positions(), key=lambda p: p.symbol)
        self.unresolved = [p.symbol for p in positions]
        for p in positions:
            detail = (f"{p.symbol} x{p.qty}: exit requested ({p.exit_requested}), not filled by run end ({reason}); resumes on restart"
                      if self._flatten_on_finish else
                      f"{p.symbol} x{p.qty}: left open at the broker ({reason}), its stop and target still working; resumes on restart")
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
        self._sync()
        self._closed_through = minute
        self._decided_at = minute + MINUTE
        self._roll_day(minute)
        self._exposure.record(minute, minute, self._broker.account().open_symbols, bars)
        if self._risk.halted:  # idempotent; after a crash between halt and flatten, this sends the exits
            self._flatten("halted", at=minute)
        if self._risk.should_flatten(minute):  # EOD came due in a gap with no bars: exit at this open
            self._flatten("eod", at=self._risk.flatten_time(self._day))
        self._request_scheduled_exits()
        if isinstance(self._broker, BarDriven):
            for bar in bars:
                self._broker.process_bar(bar)
        self._broker.cancel_expired(self._decided_at)  # no later bar can fill them: free the slot now
        self._collect()

        equity = self._broker.account().equity
        if self._risk.update_equity(equity):
            # INFO, not WARNING: a backtest can halt on dozens of days; the report counts them
            log.info("HALT %s daily loss limit hit, equity %.2f", f"{self._decided_at:%Y-%m-%d %H:%M}", equity)
            self.halt_days.append(self._day)
            self._journal.record_event(self._decided_at, "halt", f"daily loss limit hit, equity {equity:.2f}")
            self._journal.save_session(self._day, self._risk.day_start_equity, halted=True)
            self._flatten("daily_loss_limit")
        eod = self._risk.should_flatten(self._decided_at)
        if eod:
            self._flatten("eod")
        signals = self._strategy.on_minute(bars)  # every minute, even after the EOD exit: a
        if eod:  # strategy's history (a prior close, a volume baseline) needs the last bars too
            return
        for signal in signals:
            self._handle(signal)

    def _sync(self) -> None:
        if isinstance(self._broker, Polled):
            self._broker.sync()
            self._collect()

    def _ignore_late(self, bar: Bar) -> None:
        kind = self._exposure.classify(bar)
        if kind is not Late.EXPOSED:
            self._record_ignored(bar, f"minute {bar.ts:%H:%M} already closed; {kind.value}")
            return
        self.ignored_bars += 1
        self.late_held_bars += 1
        detail = f"{bar.symbol} {bar.ts.isoformat()}: arrived after its minute closed; {kind.value}"
        log.warning("LATE bar %s: risk outcome of that minute is unknowable", detail)
        self._journal.record_event(bar.ts, "late_held_bar", detail)

    def _record_ignored(self, bar: Bar, why: str) -> None:
        self.ignored_bars += 1
        detail = f"{bar.symbol} {bar.ts.isoformat()}: {why}"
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
                placed_at=self._decided_at, expires_at=self._risk.entry_expiry(self._decided_at, signal.exit_at),
                limit=decision.entry_limit, exit_at=signal.exit_at, target_r=signal.target_r,
            )
        )
        self._risk.record_entry(trading_day(self._decided_at))

    def _request_scheduled_exits(self) -> None:
        """Positions whose scheduled exit is due by this minute's decision time. Requested AT
        the scheduled time, so the exit fills on the first bar starting at or after it, also
        when that time fell in a gap with no bars (then it fills at this minute's open)."""
        for p in self._broker.positions():
            if p.exit_at is None or p.exit_at > self._decided_at:
                continue
            if self._broker.request_exit(p.symbol, "time_exit", p.exit_at):
                self._journal.record_event(p.exit_at, "time_exit", f"{p.symbol} x{p.qty}")

    def _roll_day(self, minute: datetime) -> None:
        day = trading_day(minute)
        if day == self._day:
            return
        last_day = self._day or self._resumed_day
        if last_day is not None and last_day != day:
            self._flatten("missed_eod", at=minute)  # safety net (also after a crash): exits fill at today's first bars
        self._day = day
        self._exposure.forget_before(minute - timedelta(days=1))
        self._risk.start_day(day, self._broker.account().equity)
        self._journal.save_session(day, self._risk.day_start_equity, self._risk.halted)

    def _flatten(self, reason: str, *, at: datetime | None = None) -> int:
        at = at or self._decided_at
        touched = self._broker.flatten_all(reason, at)
        if touched:
            log.info("FLATTEN requested (%s): market exits fill on each symbol's next bar", reason)
            self._journal.record_event(at, "flatten", reason)
        self._collect(at=at)
        return touched

    def _collect(self, *, force: bool = False, at: datetime | None = None) -> None:
        """``at``: when entries canceled since the last call were canceled (default: now)."""
        for order, reason in self._broker.drain_canceled_entries():
            self._risk.release_entry(trading_day(order.placed_at or self._decided_at))
            log.info("CANCELED entry %s x%d (%s)", order.symbol, order.qty, reason)
            self._journal.record_event(at or self._decided_at, "entry_canceled", f"{order.symbol} x{order.qty}: {reason}")
        trades = self._broker.drain_closed_trades()
        for trade in trades:
            log.info(
                "CLOSED %s %s x%d %.2f -> %.2f (%s) P&L %+.2f (%+.2fR)",
                trade.symbol, trade.side.name, trade.qty, trade.entry_price, trade.exit_price,
                trade.exit_reason, trade.pnl, trade.r_multiple,
            )
            self.trades.append(trade)
        # Checkpoint when trades closed or the position set / exit requests changed, with the
        # last closed minute as the resume point. Price-only changes don't trigger a write:
        # after a crash, saved marks can lag many price updates (the next bar replaces them).
        # Live, close_due also checkpoints every minute, which refreshes the saved marks.
        positions = self._broker.positions()
        key = _position_key(positions)
        if trades or force or key != self._checkpointed:
            self._journal.checkpoint(trades, positions, self._closed_through)
            self._checkpointed, self._saved_through = key, self._closed_through


def _position_key(positions: Iterable[Position]) -> tuple[tuple[str, str], ...]:
    return tuple(sorted((p.symbol, p.exit_requested or "") for p in positions))


def _outcome(signal: Signal, decision: Decision) -> str:
    if not decision.approved:
        return f"rejected ({decision.reason})"
    action = "BUY" if signal.side is Side.LONG else "SELL SHORT"
    return f"{action} x{decision.qty} limit {decision.entry_limit:.2f}"
