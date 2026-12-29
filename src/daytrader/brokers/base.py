"""The contract every broker (paper, Webull, ...) must satisfy."""

from __future__ import annotations

from datetime import datetime
from typing import Protocol, runtime_checkable

from daytrader.models import AccountSnapshot, Bar, BracketOrder, Position, Trade


class Broker(Protocol):
    def account(self) -> AccountSnapshot: ...

    def positions(self) -> list[Position]:
        """Open positions, with marks and any exit already requested."""
        ...

    def submit_bracket(self, order: BracketOrder) -> str:
        """Place entry + stop + target. Stop/target must live at the broker so they
        survive the bot crashing. Returns a broker order id."""
        ...

    def flatten_all(self, reason: str) -> int:
        """Cancel pending entries and send a market exit for every open position.
        Exits fill at the next real price, never a remembered one. Idempotent; returns
        how many entries were canceled plus exits newly requested."""
        ...

    def drain_closed_trades(self) -> list[Trade]:
        """Round trips closed since the last call."""
        ...

    def drain_canceled_entries(self) -> list[tuple[BracketOrder, str]]:
        """(order, reason) for entries canceled unfilled since the last call: expired, or
        canceled by flatten_all."""
        ...

    def cancel_expired(self, now: datetime) -> None:
        """Cancel pending entries whose ``expires_at`` <= ``now`` (engine time): no bar
        still to come could fill them."""
        ...


@runtime_checkable
class BarDriven(Protocol):
    """Simulated brokers need to see every bar to produce fills. Live brokers don't."""

    def process_bar(self, bar: Bar) -> None: ...
