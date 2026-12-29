"""Wiring for each run mode. Every mode uses the same Engine and built-in PaperBroker."""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import AsyncIterator, Iterable
from dataclasses import dataclass, replace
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
    """``resume`` carries paper equity, PDT history and today's trade count over from the
    journal, so restarting the bot can't reset your risk limits."""
    paper, risk = settings.paper, RiskManager(settings.risk)
    if resume:
        paper = replace(paper, starting_cash=paper.starting_cash + journal.realized_pnl())
        risk.restore_entries(journal.entry_days())
        log.info("resumed from journal: paper equity %.2f", paper.starting_cash)
    return Engine(OpeningRangeBreakout(settings.orb), risk, PaperBroker(paper), journal)


def run_backtest(settings: Settings, bars: Iterable[Bar], journal_path: str | Path = MEMORY) -> BacktestResult:
    with Journal(journal_path) as journal:
        engine = build_engine(settings, journal)
        engine.run(bars)
    return BacktestResult(
        summarize(engine.trades, settings.paper.starting_cash),
        engine.rejections,
        engine.ignored_bars,
        tuple(engine.unresolved),
    )


async def run_live(engine: Engine, feed: LiveFeed) -> None:
    """Feed live bars into the engine until cancelled (Ctrl-C) or the feed ends.

    Live-mode assumption: a minute is complete when the first bar of a later minute arrives
    (or at shutdown), so engine decisions lag the market by up to a minute. Fills are
    simulated from bar data, so paper results match a backtest of the same bars. A symbol
    that never reports keeps its last mark, its stops/targets don't trigger, and any exit
    stays pending; at shutdown it is journaled as unresolved.
    """
    try:
        async for bar in feed.bars():
            log.debug("bar %s %s o=%.2f h=%.2f l=%.2f c=%.2f", bar.symbol, bar.ts.strftime("%H:%M"), bar.open, bar.high, bar.low, bar.close)
            engine.on_bar(bar)
    finally:
        engine.finish("shutdown")
