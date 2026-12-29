"""The trading loop. Identical for backtests, paper trading and (later) live trading.

Only the bar source and the Broker implementation change between those modes.

Bars are processed one MINUTE at a time, never one bar at a time, so results can't depend
on the order bars arrive within a minute:

1. A bar older than the open minute, or a second bar for a symbol already in it, is
   ignored (and journaled). Feeds can't replay or reorder history into the engine.
2. A minute is complete when a bar for a later minute arrives, or the run ends.
3. A complete minute runs: every symbol's fills (sorted by symbol) -> portfolio checks
   (daily loss halt, EOD flatten) on fresh marks -> strategy signals (sorted by symbol).
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Iterable
from datetime import date, datetime

from daytrader.brokers.base import BarDriven, Broker
from daytrader.journal import Journal
from daytrader.market import trading_day
from daytrader.models import AccountSnapshot, Bar, BracketOrder, Side, Signal, Trade
from daytrader.risk import Decision, RiskManager
from daytrader.strategies.base import Strategy

log = logging.getLogger(__name__)


class Engine:
    def __init__(self, strategy: Strategy, risk: RiskManager, broker: Broker, journal: Journal) -> None:
        self._strategy = strategy
        self._risk = risk
        self._broker = broker
        self._journal = journal
        self._day: date | None = None
        self._now: datetime | None = None
        self._minute: datetime | None = None  # the open (not yet complete) minute
        self._batch: dict[str, Bar] = {}
        self.trades: list[Trade] = []
        self.rejections: Counter[str] = Counter()
        self.ignored_bars = 0
        self.unresolved: list[str] = []  # symbols still open when the run ended

    def run(self, bars: Iterable[Bar]) -> None:
        for bar in bars:
            self.on_bar(bar)
        self.finish("end_of_data")

    def finish(self, reason: str) -> None:
        """Call when the bar source ends or the bot shuts down. Positions that get no later
        bar to exit on stay open and are reported as unresolved, not as fake sales."""
        if self._batch:
            self._close_minute()
        if self._now is None:
            return
        self._flatten(reason)
        self.unresolved = sorted(self._broker.account().open_symbols)
        for symbol in self.unresolved:
            log.warning("UNRESOLVED %s: exit requested (%s) but no later bar to fill it", symbol, reason)
            self._journal.record_event(self._now, "unresolved", f"{symbol}: exit requested ({reason}), not filled")

    def on_bar(self, bar: Bar) -> None:
        if self._minute is not None and (
            bar.ts < self._minute or (bar.ts == self._minute and bar.symbol in self._batch)
        ):
            self._ignore(bar)
            return
        if self._minute is not None and bar.ts > self._minute:
            self._close_minute()
        self._minute = bar.ts
        self._batch[bar.symbol] = bar

    def _close_minute(self) -> None:
        bars = [self._batch[symbol] for symbol in sorted(self._batch)]
        self._batch = {}
        self._now = self._minute
        self._roll_day(self._now)
        if isinstance(self._broker, BarDriven):
            for bar in bars:
                self._broker.process_bar(bar)
        self._collect_trades()

        equity = self._broker.account().equity
        if self._risk.update_equity(equity):
            log.warning("HALT daily loss limit hit, equity %.2f", equity)
            self._journal.record_event(self._now, "halt", f"daily loss limit hit, equity {equity:.2f}")
            self._flatten("daily_loss_limit")
        if self._risk.should_flatten(self._now):
            self._flatten("eod")
            return

        for bar in bars:
            signal = self._strategy.on_bar(bar)
            if signal is not None:
                self._handle(signal, self._broker.account())

    def _ignore(self, bar: Bar) -> None:
        self.ignored_bars += 1
        detail = f"{bar.symbol} {bar.ts.isoformat()} is not newer than open minute {self._minute.isoformat()}"
        log.warning("IGNORED bar: %s", detail)
        self._journal.record_event(bar.ts, "ignored_bar", detail)

    def _handle(self, signal: Signal, account: AccountSnapshot) -> None:
        decision = self._risk.evaluate(signal, account, self._now)
        self._journal.record_decision(self._now, signal, decision)
        log.info(
            "SIGNAL %s %s @ %.2f stop %.2f target %.2f -> %s",
            signal.symbol, signal.side.name, signal.entry, signal.stop, signal.target, _outcome(signal, decision),
        )
        if not decision.approved:
            self.rejections[decision.reason] += 1
            return
        self._broker.submit_bracket(
            BracketOrder(signal.symbol, signal.side, decision.qty, signal.stop, signal.target, signal.reason)
        )
        self._risk.record_entry(trading_day(self._now))

    def _roll_day(self, ts: datetime) -> None:
        day = trading_day(ts)
        if day == self._day:
            return
        if self._day is not None:
            self._flatten("missed_eod")  # safety net: exits fill at today's first bars, never backdated
        self._day = day
        self._risk.start_day(day, self._broker.account().equity)

    def _flatten(self, reason: str) -> None:
        if not self._broker.flatten_all(reason):
            return  # nothing new: no orders to cancel, every exit already requested
        log.info("FLATTEN requested (%s): market exits fill on each symbol's next bar", reason)
        self._journal.record_event(self._now, "flatten", reason)

    def _collect_trades(self) -> None:
        for trade in self._broker.drain_closed_trades():
            log.info(
                "CLOSED %s %s x%d %.2f -> %.2f (%s) P&L %+.2f (%+.2fR)",
                trade.symbol, trade.side.name, trade.qty, trade.entry_price, trade.exit_price,
                trade.exit_reason, trade.pnl, trade.r_multiple,
            )
            self.trades.append(trade)
            self._journal.record_trade(trade)


def _outcome(signal: Signal, decision: Decision) -> str:
    if not decision.approved:
        return f"rejected ({decision.reason})"
    action = "BUY" if signal.side is Side.LONG else "SELL SHORT"
    return f"{action} x{decision.qty}"
