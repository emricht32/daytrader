"""The trading loop. Identical for backtests, paper trading and (later) live trading.

Only the bar source and the Broker implementation change between those modes.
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
        self.trades: list[Trade] = []
        self.rejections: Counter[str] = Counter()

    def run(self, bars: Iterable[Bar]) -> None:
        for bar in bars:
            self.on_bar(bar)
        self.finish("end_of_data")

    def finish(self, reason: str) -> None:
        """Close everything. Call when the bar source ends or the bot shuts down."""
        if self._now is not None:
            self._flatten(reason)

    def on_bar(self, bar: Bar) -> None:
        self._now = bar.ts
        self._roll_day(bar.ts)
        if isinstance(self._broker, BarDriven):
            self._broker.process_bar(bar)
        self._collect_trades()

        account = self._broker.account()
        if self._risk.update_equity(account.equity):
            log.warning("HALT daily loss limit hit, equity %.2f", account.equity)
            self._journal.record_event(bar.ts, "halt", f"daily loss limit hit, equity {account.equity:.2f}")
            self._flatten("daily_loss_limit")
        if self._risk.should_flatten(bar.ts):
            self._flatten("eod")
            return

        signal = self._strategy.on_bar(bar)
        if signal is not None:
            self._handle(signal, account)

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
            self._flatten("missed_eod")  # safety net: data skipped the flatten window
        self._day = day
        self._risk.start_day(day, self._broker.account().equity)

    def _flatten(self, reason: str) -> None:
        if not self._broker.account().open_symbols:
            return
        self._broker.flatten_all(reason)
        log.info("FLATTEN all positions (%s)", reason)
        self._journal.record_event(self._now, "flatten", reason)
        self._collect_trades()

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
