"""Wire the paper broker, risk, strategy and journal into one backtest run."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from daytrader.brokers.paper import PaperBroker
from daytrader.config import Settings
from daytrader.engine import Engine
from daytrader.journal import MEMORY, Journal
from daytrader.metrics import Report, summarize
from daytrader.models import Bar
from daytrader.risk import RiskManager
from daytrader.strategies.orb import OpeningRangeBreakout


@dataclass(frozen=True, slots=True)
class BacktestResult:
    report: Report
    rejections: Counter[str]


def run_backtest(settings: Settings, bars: Iterable[Bar], journal_path: str | Path = MEMORY) -> BacktestResult:
    with Journal(journal_path) as journal:
        engine = Engine(
            strategy=OpeningRangeBreakout(settings.orb),
            risk=RiskManager(settings.risk),
            broker=PaperBroker(settings.paper),
            journal=journal,
        )
        engine.run(bars)
    return BacktestResult(summarize(engine.trades, settings.paper.starting_cash), engine.rejections)
