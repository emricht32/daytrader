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

    def cancel_entries(self, reason: str) -> int:
        """Cancel every pending (unfilled) entry. Returns how many."""
        ...

    def flatten_all(self, reason: str, at: datetime) -> int:
        """Cancel pending entries and send a market exit for every open position, requested
        at ``at`` (market time). An exit fills at the next real price from a bar starting at
        or after ``at``, never a remembered or earlier one. Idempotent (the first request
        keeps its reason and time); returns how many entries were canceled plus exits newly
        requested."""
        ...

    def request_exit(self, symbol: str, reason: str, at: datetime) -> bool:
        """A market exit for one open position, filled like ``flatten_all``'s (first bar
        starting at or after ``at``). Idempotent; True if newly requested."""
        ...

    def drain_closed_trades(self) -> list[Trade]:
        """Round trips closed since the last call."""
        ...

    def drain_canceled_entries(self) -> list[tuple[BracketOrder, str]]:
        """(order, reason) for entries canceled unfilled since the last call: expired, or
        canceled by cancel_entries / flatten_all."""
        ...

    def cancel_expired(self, now: datetime) -> None:
        """Cancel pending entries whose ``expires_at`` <= ``now`` (engine time): no bar
        still to come could fill them."""
        ...


@runtime_checkable
class BarDriven(Protocol):
    """Simulated brokers need to see every bar to produce fills. Live brokers don't."""

    def process_bar(self, bar: Bar) -> None: ...


@runtime_checkable
class Polled(Protocol):
    """Live brokers learn about fills by asking. The engine calls ``sync`` before each
    minute's decisions (and the live clock tick); the broker decides how often to really poll."""

    def sync(self, *, force: bool = False) -> None: ...
