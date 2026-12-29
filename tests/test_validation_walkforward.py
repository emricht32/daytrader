"""Independent checks of the walk-forward report and its account-continuity limit."""

from collections import Counter
from dataclasses import replace
from datetime import timedelta

import pytest

from daytrader.config import Settings
from daytrader.metrics import summarize
from daytrader.models import Side, Trade
from daytrader.runner import BacktestResult, run_backtest
from daytrader.walkforward import walk_forward

from helpers import MONDAY, make_bar
from test_engine import stopped_out_day


@pytest.mark.parametrize("flag", [None, "unresolved", "late_held_bars"])
def test_only_selected_test_trades_and_quality_flags_contribute(flag):
    settings = Settings()
    bars = [make_bar("10:00", 10, 10, 10, 10, day=MONDAY + timedelta(days=n)) for n in range(4)]

    def backtest(settings, span):
        # Two-day training spans lose heavily; each one-day test contributes 50 trades.
        training = len(span) == 2
        pnl = -5 if training else (3 if span[0] == bars[2] else -1)
        stamp = span[-1].ts
        trade = Trade("TEST", Side.LONG, 1, 10, 10 + pnl, 9, stamp, stamp + timedelta(minutes=1), "stop")
        trades = (trade,) * 50
        flags = {flag: 1} if flag and not training else {}
        report = summarize(trades, settings.paper.starting_cash, **flags)
        return BacktestResult(report, Counter(), trades=trades)

    result = walk_forward(settings, bars, [settings.orb], train_days=2, test_days=1, backtest=backtest)
    report = result.report
    assert (report.trades, report.net_pnl, report.profit_factor) == (100, 100, 3)
    assert report.unresolved == (2 if flag == "unresolved" else 0)
    assert report.late_held_bars == (2 if flag == "late_held_bars" else 0)
    assert result.verdict.startswith("INCOMPLETE" if flag else "GO")


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="W2: each OOS span forgets prior equity and PDT entries")
def test_fixed_strategy_respects_one_rolling_pdt_budget_across_test_spans():
    settings = Settings()
    # Monday trains; Tuesday through Friday each offer one losing round trip.
    days = [[replace(bar, ts=bar.ts + timedelta(days=n)) for bar in stopped_out_day()] for n in range(5)]
    continuous = run_backtest(settings, [bar for day in days[1:] for bar in day])
    result = walk_forward(settings, [bar for day in days for bar in day], [settings.orb],
                          train_days=1, test_days=1, min_train_trades=1)
    assert result.report.trades == continuous.report.trades
