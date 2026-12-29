"""Wiring for each run mode. Every mode uses the same Engine and built-in PaperBroker."""

from __future__ import annotations

import asyncio
import logging
from collections import Counter
from collections.abc import AsyncIterator, Callable, Iterable
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol

from daytrader.brokers.paper import PaperBroker
from daytrader.config import Settings
from daytrader.engine import Engine
from daytrader.journal import MEMORY, Journal
from daytrader.metrics import Report, summarize
from daytrader.models import Bar
from daytrader.risk import RiskManager
from daytrader.strategies.orb import OpeningRangeBreakout

log = logging.getLogger(__name__)


class LiveFeed(Protocol):
    def bars(self) -> AsyncIterator[Bar]: ...


@dataclass(frozen=True, slots=True)
class BacktestResult:
    report: Report
    rejections: Counter[str]
    ignored_bars: int = 0
    unresolved: tuple[str, ...] = ()  # open at end of data; excluded from the report


def build_engine(settings: Settings, journal: Journal, *, resume: bool = False) -> Engine:
    """``resume`` rebuilds the session from the journal so a restart can't reset risk or
    lose exposure: closed P&L, open positions (with their pending exits and the entry fees
    already paid), executed-entry history (PDT, trades per day) and the latest day's
    baseline and halt state."""
    paper, risk, positions = settings.paper, RiskManager(settings.risk), []
    if resume:
        positions = journal.open_positions()
        paid_entry_fees = sum(p.entry_commission for p in positions)
        paper = replace(paper, starting_cash=paper.starting_cash + journal.realized_pnl() - paid_entry_fees)
        risk.restore_entries(journal.entry_days())
        if (session := journal.last_session()) is not None:
            risk.restore_session(*session)
        log.info("resumed from journal: cash %.2f, %d open position(s)", paper.starting_cash, len(positions))
    return Engine(OpeningRangeBreakout(settings.orb), risk, PaperBroker(paper, positions), journal)


def run_backtest(settings: Settings, bars: Iterable[Bar], journal_path: str | Path = MEMORY) -> BacktestResult:
    with Journal(journal_path, mode="backtest") as journal:
        engine = build_engine(settings, journal)
        engine.run(bars)
    return BacktestResult(
        summarize(
            engine.trades, settings.paper.starting_cash,
            unresolved=len(engine.unresolved), late_held_bars=engine.late_held_bars,
        ),
        engine.rejections,
        engine.ignored_bars,
        tuple(engine.unresolved),
    )


async def run_live(
    engine: Engine,
    feed: LiveFeed,
    *,
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    tick_seconds: float = 1.0,
) -> None:
    """Feed live bars into the engine until cancelled (Ctrl-C) or the feed ends.

    Every ``tick_seconds`` (bars or not) the engine closes minutes the wall clock says are
    overdue (minute end + grace), so decisions lag the market by at most ~75 s even if the
    feed goes silent. Fills are simulated from bar data only; a symbol with no bar gets no
    fill. A held symbol's bar arriving after its minute closed makes the run INCOMPLETE.
    """
    queue: asyncio.Queue = asyncio.Queue()

    async def pump() -> None:
        try:
            async for bar in feed.bars():
                await queue.put(bar)
        finally:
            queue.put_nowait(_END)

    pump_task = asyncio.create_task(pump())
    try:
        while True:
            try:
                item = await asyncio.wait_for(queue.get(), tick_seconds)
            except TimeoutError:
                item = None
            if item is _END:
                break
            if item is not None:
                log.debug("bar %s %s o=%.2f h=%.2f l=%.2f c=%.2f", item.symbol, item.ts.strftime("%H:%M"), item.open, item.high, item.low, item.close)
                engine.on_bar(item)
            engine.close_due(clock())
        await pump_task  # re-raise a feed error (auth failure, ...) instead of hiding it
    finally:
        pump_task.cancel()
        engine.finish("shutdown")


_END = object()  # end-of-feed sentinel
