"""Paired comparison: did the rule beat its own benchmark on the same days?

An absolute GO (profit factor, expectancy) can't tell a rule from its control: on a market
that rises every day, the rule and "buy everything" both print GO. A research strategy's
benchmark is the same strategy minus the idea being tested, so the question is the
DIFFERENCE. Both arms trade the same days from the same starting cash after the same costs;
each day's net return is that day's closed P&L over the arm's equity at the day's start
(every day ends flat). The per-day differences give a mean, a t-statistic and a 95%
interval (normal approximation) treating days as independent, and a second interval from
5-day blocks, which allows for differences that persist for a week.

Exposure: a rule that trades rarely "beats" a benchmark that loses its costs every day just
by sitting in cash (on a random walk, 2 trades beat 1,938). So a third interval compares
the rule with the benchmark SCALED to the rule's exposure: each benchmark day's return
times (rule turnover / benchmark turnover), averaged over the run. That's a linear
approximation, costs scaled with the rest. RULE BEATS BENCHMARK needs all three intervals
above zero and at least ``MIN_TRADES`` rule trades.

The comparison is intraday: a trade held across sessions (a missed EOD exit) has no
marked equity at the close it skipped, so its P&L would land on the wrong day. Either arm
holding one makes the comparison INCOMPLETE; its realized P&L still counts in each arm's
own report.
"""

from __future__ import annotations

import math
import statistics
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from daytrader.market import trading_day
from daytrader.metrics import MIN_TRADES
from daytrader.models import Trade

MIN_DAYS = 20
BLOCK_DAYS = 5
Z95 = 1.96


@dataclass(frozen=True, slots=True)
class Arm:
    trades: int
    days_invested: int  # days with at least one entry
    return_pct: float  # compounded over the matched days
    turnover: float  # average traded notional (entries) per day, as a multiple of that day's starting equity
    overnight: int = 0  # trades that closed on a later session than they opened
    halt_days: int = 0  # days the daily loss limit tripped


@dataclass(frozen=True, slots=True)
class Paired:
    days: int
    rule: Arm
    benchmark: Arm
    mean_bps: float  # mean daily net return difference, rule minus benchmark, basis points
    stdev_bps: float
    t_stat: float
    low_bps: float  # 95% interval of the mean difference, days independent
    high_bps: float
    block_low_bps: float  # 95% interval from 5-day block means
    block_high_bps: float
    blocks: int
    exposure_scale: float  # rule turnover / benchmark turnover: the benchmark's weight in the matched diff
    matched_mean_bps: float  # rule minus the exposure-scaled benchmark
    matched_low_bps: float
    matched_high_bps: float
    incomplete: bool = False  # an arm had unresolved positions or late held bars

    @property
    def overnight(self) -> int:
        return self.rule.overnight + self.benchmark.overnight


def daily_returns(trades: Sequence[Trade], days: Sequence[date], starting_cash: float) -> tuple[list[float], list[float]]:
    """(net return, entry turnover) for each of ``days``, compounding from ``starting_cash``.
    P&L counts on the day a trade closed, turnover on the day it opened."""
    pnl, notional = defaultdict(float), defaultdict(float)
    for t in trades:
        pnl[trading_day(t.closed_at)] += t.pnl
        notional[trading_day(t.opened_at)] += t.entry_price * t.qty
    equity, returns, turnover = starting_cash, [], []
    for day in days:
        returns.append(pnl[day] / equity)
        turnover.append(notional[day] / equity)
        equity += pnl[day]
    return returns, turnover


def compare(
    rule: Sequence[Trade],
    benchmark: Sequence[Trade],
    days: Sequence[date],
    starting_cash: float,
    *,
    incomplete: bool = False,
    halts: tuple[int, int] = (0, 0),
) -> Paired:
    """``halts``: (rule, benchmark) days the daily loss limit tripped, for the report."""
    days = sorted(set(days))
    if not days:
        raise ValueError("no matched days to compare")
    rule_returns, rule_turnover = daily_returns(rule, days, starting_cash)
    bench_returns, bench_turnover = daily_returns(benchmark, days, starting_cash)
    diffs = [(r - b) * 10_000 for r, b in zip(rule_returns, bench_returns, strict=True)]
    mean, stdev, t_stat, low, high = _interval(diffs)
    blocks = [statistics.fmean(diffs[i : i + BLOCK_DAYS]) for i in range(0, len(diffs) - BLOCK_DAYS + 1, BLOCK_DAYS)]
    _, _, _, block_low, block_high = _interval(blocks) if blocks else (0.0, 0.0, 0.0, -math.inf, math.inf)
    bench_exposure = statistics.fmean(bench_turnover)
    scale = statistics.fmean(rule_turnover) / bench_exposure if bench_exposure > 0 else 0.0
    matched = [(r - scale * b) * 10_000 for r, b in zip(rule_returns, bench_returns, strict=True)]
    matched_mean, _, _, matched_low, matched_high = _interval(matched)
    return Paired(
        len(days),
        _arm(rule, days, rule_returns, rule_turnover, halts[0]),
        _arm(benchmark, days, bench_returns, bench_turnover, halts[1]),
        mean, stdev, t_stat, low, high, block_low, block_high, len(blocks),
        scale, matched_mean, matched_low, matched_high, incomplete,
    )


def paired_verdict(p: Paired, control: str = "benchmark") -> str:
    """``control``: what the second arm is called ("benchmark", or "control" for --against)."""
    if p.incomplete:
        return "INCOMPLETE: an arm has unresolved positions or late held bars; fix the data before comparing."
    if p.overnight:
        return (
            f"INCOMPLETE: {p.overnight} trade(s) held across sessions (rule {p.rule.overnight}, {control} "
            f"{p.benchmark.overnight}); an intraday comparison can't date their P&L. Fix the data (missing EOD bars)."
        )
    if p.days < MIN_DAYS:
        return f"NOT ENOUGH DATA: {p.days} matched days, need {MIN_DAYS}+."
    if p.low_bps > 0 and p.block_low_bps > 0 and p.matched_low_bps > 0:
        if p.rule.trades < MIN_TRADES:  # cash alone can beat a benchmark that pays costs every day
            return f"NOT ENOUGH DATA: the rule made {p.rule.trades} trades, need {MIN_TRADES}+ before it can beat its {control}."
        return f"RULE BEATS {control.upper()}: all three 95% intervals (daily, 5-day blocks, exposure-matched) are above zero."
    if p.high_bps < 0 and p.block_high_bps < 0 and p.matched_high_bps < 0:
        return f"RULE TRAILS {control.upper()}: all three 95% intervals are below zero."
    return f"NO EVIDENCE the rule beats its {control}: a 95% interval of the difference includes zero."


def format_paired(p: Paired, control: str = "Benchmark") -> str:
    def arm(name: str, a: Arm) -> str:
        return (
            f"{name:<15} {a.return_pct:+.2f}%  {a.trades} trades  invested {a.days_invested}/{p.days} days"
            f"  turnover {a.turnover:.2f}x/day  loss-limit days {a.halt_days}"
            + (f"  OVERNIGHT {a.overnight}" if a.overnight else "")
        )

    return "\n".join([
        f"PAIRED vs {control.upper()} ({p.days} matched days, same starting cash and costs)",
        arm("Rule", p.rule),
        arm(control, p.benchmark),
        f"Daily diff      {p.mean_bps:+.2f} bps (sd {p.stdev_bps:.2f}, t {p.t_stat:+.2f}, "
        f"95% [{p.low_bps:+.2f}, {p.high_bps:+.2f}], days treated as independent)",
        f"5-day blocks    95% [{p.block_low_bps:+.2f}, {p.block_high_bps:+.2f}] over {p.blocks} blocks",
        f"Same exposure   {p.matched_mean_bps:+.2f} bps, 95% [{p.matched_low_bps:+.2f}, {p.matched_high_bps:+.2f}]"
        f" ({control.lower()} scaled x{p.exposure_scale:.2f} to the rule's turnover)",
        f"Paired verdict  {paired_verdict(p, control.lower())}",
    ])


def _interval(values: Sequence[float]) -> tuple[float, float, float, float, float]:
    """(mean, sd, t, low, high) of the mean, normal approximation."""
    mean = statistics.fmean(values)
    stdev = statistics.stdev(values) if len(values) > 1 else 0.0
    error = stdev / math.sqrt(len(values))
    if len(values) < 2:
        return mean, stdev, 0.0, -math.inf, math.inf  # one value: no spread, no interval
    t_stat = mean / error if error else (math.copysign(math.inf, mean) if mean else 0.0)
    return mean, stdev, t_stat, mean - Z95 * error, mean + Z95 * error


def _arm(trades: Sequence[Trade], days: Sequence[date], returns: list[float], turnover: list[float], halts: int) -> Arm:
    growth = math.prod(1 + r for r in returns)
    invested = len({trading_day(t.opened_at) for t in trades} & set(days))
    overnight = sum(trading_day(t.opened_at) != trading_day(t.closed_at) for t in trades)
    return Arm(len(trades), invested, (growth - 1) * 100, statistics.fmean(turnover), overnight, halts)
