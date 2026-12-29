from __future__ import annotations

from typing import Protocol

from daytrader.models import Bar, Signal


class Strategy(Protocol):
    def on_bar(self, bar: Bar) -> Signal | None:
        """Called for every bar of every symbol, in time order."""
        ...
