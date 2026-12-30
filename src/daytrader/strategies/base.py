from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from daytrader.models import Bar, Signal


class Strategy(Protocol):
    def on_minute(self, bars: Sequence[Bar]) -> list[Signal]:
        """Called once per closed minute, in time order, with every symbol's bar for that
        minute (sorted by symbol; a symbol with no bar that minute is absent). Seeing the
        whole minute at once lets a strategy rank symbols against each other."""
        ...


class PerSymbol:
    """Mixin for strategies that judge each symbol on its own: ``on_minute`` asks
    ``on_bar`` about every bar."""

    def on_bar(self, bar: Bar) -> Signal | None:
        raise NotImplementedError

    def on_minute(self, bars: Sequence[Bar]) -> list[Signal]:
        return [signal for bar in bars if (signal := self.on_bar(bar)) is not None]
