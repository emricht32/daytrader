"""Wiring for each run mode. Every mode uses the same Engine and built-in PaperBroker."""

from __future__ import annotations

import asyncio
import logging
from collections import Counter
from collections.abc import AsyncIterator, Callable, Iterable
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Protocol

from daytrader.brokers.paper import PaperBroker
from daytrader.config import Settings
from daytrader.control import Inbox, SessionControl
from daytrader.engine import Engine
from daytrader.journal import MEMORY, Journal
from daytrader.metrics import Report, summarize
from daytrader.models import Bar, Trade
from daytrader.risk import RiskManager
from daytrader.strategies import STRATEGIES

log = logging.getLogger(__name__)


class LiveFeed(Protocol):
    def bars(self) -> AsyncIterator[Bar]: ...


@dataclass(frozen=True, slots=True)
class BacktestResult:
    report: Report
    rejections: Counter[str]
    ignored_bars: int = 0
    unresolved: tuple[str, ...] = ()  # open at end of data; excluded from the report
    trades: tuple[Trade, ...] = ()  # the closed trades the report summarizes
    halt_days: tuple[date, ...] = ()  # days the daily loss limit flattened everything


BrokerFactory = Callable[[float, list], object]  # (starting cash, restored positions) -> Broker


def build_engine(
    settings: Settings, journal: Journal, *, resume: bool = False, broker: BrokerFactory | None = None,
) -> Engine:
    """``resume`` rebuilds the session from the journal so a restart can't reset risk or
    lose exposure: closed P&L, open positions (with their pending exits and the entry fees
    already paid), executed-entry history (PDT, trades per day) and the latest day's
    baseline and halt state, and the operator pause. ``broker``: a real broker in place of
    the built-in PaperBroker (it keeps its positions open when the session stops)."""
    paper, risk, positions, resume_from = settings.paper, RiskManager(settings.risk), [], None
    if resume:
        journal.claim_starting_cash(paper.starting_cash)
        positions = journal.open_positions()
        resume_from = journal.resume_point()
        paper = replace(paper, starting_cash=journal.cash(paper.starting_cash))
        risk.restore_entries(journal.entry_days())
        if (session := journal.last_session()) is not None:
            risk.restore_session(*session)
        risk.set_paused(journal.paused(), journal.resumed_at())
        log.info(
            "resumed from journal: cash %.2f, %d open position(s)%s",
            paper.starting_cash, len(positions), ", PAUSED (no new entries)" if risk.paused else "",
        )
    strategy = STRATEGIES[settings.strategy].build(settings.active_config, settings.risk.excluded_symbols)
    if broker is not None:
        return Engine(strategy, risk, broker(paper.starting_cash, positions), journal,  # type: ignore[arg-type]
                      resume_from=resume_from, flatten_on_finish=False)
    return Engine(strategy, risk, PaperBroker(paper, positions), journal, resume_from=resume_from)


def run_backtest(
    settings: Settings,
    bars: Iterable[Bar],
    journal_path: str | Path = MEMORY,
    *,
    account: Journal | None = None,
    warmup: Iterable[Bar] = (),
) -> BacktestResult:
    """``account``: an open backtest journal to CONTINUE (cash, executed-entry history for
    the PDT and per-day limits, session state) instead of starting a fresh account. The
    report covers only this run's trades. ``warmup``: earlier bars shown to the strategy
    only, orders off (``Engine.warm_up``), so its lookbacks start full."""
    if account is not None:
        return _backtest(settings, bars, account, resume=True, warmup=warmup)
    with Journal(journal_path, mode="backtest") as journal:
        return _backtest(settings, bars, journal, resume=False, warmup=warmup)


def _backtest(
    settings: Settings, bars: Iterable[Bar], journal: Journal, *, resume: bool, warmup: Iterable[Bar]
) -> BacktestResult:
    engine = build_engine(settings, journal, resume=resume)
    engine.warm_up(warmup)
    engine.run(bars)
    return BacktestResult(
        summarize(
            engine.trades, settings.paper.starting_cash,
            unresolved=len(engine.unresolved), late_held_bars=engine.late_held_bars,
        ),
        engine.rejections,
        engine.ignored_bars,
        tuple(engine.unresolved),
        tuple(engine.trades),
        tuple(engine.halt_days),
    )


async def run_live(
    engine: Engine,
    feed: LiveFeed,
    *,
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    tick_seconds: float = 1.0,
    inbox: Inbox | None = None,
    stop_at: datetime | None = None,
) -> None:
    """Feed live bars into the engine until cancelled (Ctrl-C), the feed ends, or, with
    ``stop_at``, the clock passes it with nothing open (no position, no pending entry). If
    something is still open then, the session keeps running (and keeps requesting its
    exit), warning once a minute, until it is flat.

    Every ``tick_seconds`` (bars or not), all bars already received are ingested, then the
    engine closes the minutes the wall clock says are over (minute end + grace) and requests
    the EOD exit on time even if the feed is silent. Fills are simulated from bar data only;
    a symbol with no bar gets no fill. A bar for a minute the clock already closed, from a
    symbol exposed that minute, makes the run INCOMPLETE. Operator commands in ``inbox`` are
    applied each tick before that tick's bars, as of the tick's clock time; a busy inbox
    delays them, never the bars.
    """
    queue: asyncio.Queue = asyncio.Queue()
    control = SessionControl(inbox, engine) if inbox is not None else None

    async def pump() -> None:
        try:
            async for bar in feed.bars():
                await queue.put(bar)
        finally:
            queue.put_nowait(_END)

    pump_task = asyncio.create_task(pump())
    warned: datetime | None = None
    try:
        done = stopped = False
        while not done:
            try:
                batch = [await asyncio.wait_for(queue.get(), tick_seconds)]
            except TimeoutError:
                batch = []
            while not queue.empty():  # everything already received goes in BEFORE the clock closes minutes
                batch.append(queue.get_nowait())
            if control is not None:
                control.drain(clock())
            for item in batch:
                if item is _END:
                    done = True
                    break
                log.debug("bar %s %s o=%.2f h=%.2f l=%.2f c=%.2f", item.symbol, item.ts.strftime("%H:%M"), item.open, item.high, item.low, item.close)
                engine.on_bar(item)
            if not done:
                now = clock()
                engine.close_due(now)
                if stop_at is not None and now >= stop_at:
                    if engine.flat:
                        log.info("flat after %s: session done", f"{stop_at:%H:%M}")
                        done = stopped = True
                    elif warned is None or now - warned >= timedelta(minutes=1):
                        warned = now
                        log.warning("past %s but still open (%s): waiting for the exits before stopping",
                                    f"{stop_at:%H:%M}", ", ".join(sorted(engine.open_symbols)))
        if not stopped:
            await pump_task  # re-raise a feed error (auth failure, ...) instead of hiding it
    finally:
        pump_task.cancel()
        engine.finish("shutdown")


_END = object()  # end-of-feed sentinel
