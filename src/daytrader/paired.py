"""Paired comparison: did the rule beat its own benchmark on the same days?

An absolute GO (profit factor, expectancy) can't tell a rule from its control: on a market
that rises every day, the rule and "buy everything" both print GO. A research strategy's
benchmark is the same strategy minus the idea being tested, so the question is the
DIFFERENCE. Both arms trade the same days from the same starting cash after the same costs;
each day's net return is that day's closed P&L over the arm's equity at the day's start
(every day ends flat). The per-day differences give a mean, a t-statistic and a 95%
interval (normal approximation; days are treated as independent).
"""

from __future__ import annotations

import math
import statistics
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from daytrader.market import trading_day
from daytrader.models import Trade

MIN_DAYS = 20
Z95 = 1.96


@dataclass(frozen=True, slots=True)
class Arm:
    trades: int
    days_invested: int  # days with at least one closed trade
    return_pct: float  # compounded over the matched days
    turnover: float  # average traded notional (entries) per day, as a multiple of that day's starting equity


@dataclass(frozen=True, slots=True)
class Paired:
    days: int
    rule: Arm
    benchmark: Arm
    mean_bps: float  # mean daily net return difference, rule minus benchmark, basis points
    stdev_bps: float
    t_stat: float
    low_bps: float  # 95% interval of the mean difference
    high_bps: float
    incomplete: bool = False  # an arm had unresolved positions or late held bars


def daily_returns(trades: Sequence[Trade], days: Sequence[date], starting_cash: float) -> tuple[list[float], list[float]]:
    """(net return, entry turnover) for each of ``days``, compounding from ``starting_cash``.
    A trade counts on the day it closed."""
    pnl, notional = defaultdict(float), defaultdict(float)
    for t in trades:
        day = trading_day(t.closed_at)
        pnl[day] += t.pnl
        notional[day] += t.entry_price * t.qty
    equity, returns, turnover = starting_cash, [], []
    for day in days:
        returns.append(pnl[day] / equity)
        turnover.append(notional[day] / equity)
        equity += pnl[day]
    return returns, turnover


def compare(
    rule: Sequence[Trade], benchmark: Sequence[Trade], days: Sequence[date], starting_cash: float, *, incomplete: bool = False
) -> Paired:
    days = sorted(set(days))
    if not days:
        raise ValueError("no matched days to compare")
    rule_returns, rule_turnover = daily_returns(rule, days, starting_cash)
    bench_returns, bench_turnover = daily_returns(benchmark, days, starting_cash)
    diffs = [(r - b) * 10_000 for r, b in zip(rule_returns, bench_returns, strict=True)]
    mean = statistics.fmean(diffs)
    stdev = statistics.stdev(diffs) if len(diffs) > 1 else 0.0
    error = stdev / math.sqrt(len(diffs))
    t_stat = mean / error if error else (math.copysign(math.inf, mean) if mean else 0.0)
    return Paired(
        len(days),
        _arm(rule, days, rule_returns, rule_turnover),
        _arm(benchmark, days, bench_returns, bench_turnover),
        mean, stdev, t_stat, mean - Z95 * error, mean + Z95 * error, incomplete,
    )


def paired_verdict(p: Paired) -> str:
    if p.incomplete:
        return "INCOMPLETE: an arm has unresolved positions or late held bars; fix the data before comparing."
    if p.days < MIN_DAYS:
        return f"NOT ENOUGH DATA: {p.days} matched days, need {MIN_DAYS}+."
    if p.low_bps > 0:
        return "RULE BEATS BENCHMARK: the 95% interval of the daily difference is above zero."
    if p.high_bps < 0:
        return "RULE TRAILS BENCHMARK: the 95% interval of the daily difference is below zero."
    return "NO EVIDENCE the rule beats its benchmark: the 95% interval of the daily difference includes zero."


def format_paired(p: Paired) -> str:
    def arm(name: str, a: Arm) -> str:
        return (
            f"{name:<15} {a.return_pct:+.2f}%  {a.trades} trades  invested {a.days_invested}/{p.days} days"
            f"  turnover {a.turnover:.2f}x/day"
        )

    return "\n".join([
        f"PAIRED vs BENCHMARK ({p.days} matched days, same starting cash and costs)",
        arm("Rule", p.rule),
        arm("Benchmark", p.benchmark),
        f"Daily diff      {p.mean_bps:+.2f} bps (sd {p.stdev_bps:.2f}, t {p.t_stat:+.2f}, "
        f"95% [{p.low_bps:+.2f}, {p.high_bps:+.2f}])",
        f"Paired verdict  {paired_verdict(p)}",
    ])


def _arm(trades: Sequence[Trade], days: Sequence[date], returns: list[float], turnover: list[float]) -> Arm:
    growth = math.prod(1 + r for r in returns)
    invested = len({trading_day(t.closed_at) for t in trades} & set(days))
    return Arm(len(trades), invested, (growth - 1) * 100, statistics.fmean(turnover))
