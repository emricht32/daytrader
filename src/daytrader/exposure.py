"""Which symbols were exposed during which closed minutes, and the bar each was processed with.

Exposed = an open position or a pending entry at the START of the minute: that minute's bar
could fill the entry or trigger the stop/target. A bar that arrives after its minute closed
is classified against this history, not against current holdings: a symbol that is flat
NOW may still have been held when its missing bar printed (the gap that would have stopped
it out shows up after it already exited elsewhere).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum

from daytrader.models import Bar

MINUTE = timedelta(minutes=1)


class Late(Enum):
    REPEAT = "identical to the bar already processed"  # harmless
    UNEXPOSED = "symbol was not exposed that minute"  # harmless
    EXPOSED = "symbol was exposed that minute"  # outcome unknowable


@dataclass
class ExposureLog:
    _spans: list[tuple[datetime, datetime, frozenset[str]]] = field(default_factory=list)
    _processed: dict[tuple[str, datetime], Bar] = field(default_factory=dict)

    def record(self, first: datetime, last: datetime, symbols: Iterable[str], bars: Iterable[Bar] = ()) -> None:
        """Minutes ``first``..``last`` (inclusive) closed with ``symbols`` exposed, using ``bars``."""
        symbols = frozenset(symbols)
        if not symbols:
            return
        if self._spans and self._spans[-1][2] == symbols and self._spans[-1][1] + MINUTE == first:
            first = self._spans.pop()[0]  # extend the previous span: one entry per exposure change
        self._spans.append((first, last, symbols))
        for bar in bars:
            if bar.symbol in symbols:
                self._processed[(bar.symbol, bar.ts)] = bar

    def classify(self, bar: Bar) -> Late:
        if self._processed.get((bar.symbol, bar.ts)) == bar:
            return Late.REPEAT
        if any(first <= bar.ts <= last and bar.symbol in symbols for first, last, symbols in self._spans):
            return Late.EXPOSED
        return Late.UNEXPOSED

    def forget_before(self, moment: datetime) -> None:
        self._spans = [span for span in self._spans if span[1] >= moment]
        self._processed = {key: bar for key, bar in self._processed.items() if key[1] >= moment}
