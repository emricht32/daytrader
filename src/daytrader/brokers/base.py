"""The contract every broker (paper, Webull, ...) must satisfy."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from daytrader.models import AccountSnapshot, Bar, BracketOrder, Trade


class Broker(Protocol):
    def account(self) -> AccountSnapshot: ...

    def submit_bracket(self, order: BracketOrder) -> str:
        """Place entry + stop + target. Stop/target must live at the broker so they
        survive the bot crashing. Returns a broker order id."""
        ...

    def flatten_all(self, reason: str) -> None:
        """Cancel pending entries and close every open position at market."""
        ...

    def drain_closed_trades(self) -> list[Trade]:
        """Round trips closed since the last call."""
        ...


@runtime_checkable
class BarDriven(Protocol):
    """Simulated brokers need to see every bar to produce fills. Live brokers don't."""

    def process_bar(self, bar: Bar) -> None: ...
