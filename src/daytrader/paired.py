"""Paired comparison: did the rule beat its own benchmark on the same days?

An absolute GO (profit factor, expectancy) can't tell a rule from its control: on a market
that rises every day, the rule and "buy everything" both print GO. A research strategy's
benchmark is the same strategy minus the idea being tested, so the question is the
DIFFERENCE. Both arms trade the same days from the same starting cash after the same costs;
each day's net return is that day's closed P&L over the arm's equity at the day's start
(every day ends flat).

Three 95% intervals of the mean daily difference (``difference``):

- daily: Student t over the days, treating them as independent;
- blocks: Student t over the means of consecutive blocks (5 days here, 21 for the daily
  simulator), which allows for differences that persist; a trailing partial block of at
  least half a block counts as its own, a shorter one joins the block before it, so no
  day is dropped. Fewer than ``MIN_BLOCKS`` blocks is NOT ENOUGH DATA: a handful of block
  means can't estimate their own spread;
- same exposure: a rule that trades rarely "beats" a benchmark that loses its costs every
  day just by sitting in cash (on a random walk, 2 trades beat 1,938). So the rule is
  compared with the benchmark SCALED to the rule's exposure (rule / benchmark average
  capital-time exposure: notional x the fraction of the session it was held). The scale is
  estimated from the same days, so the interval resamples whole blocks and refits the scale
  in each of ``RESAMPLES`` resamples (percentile interval, fixed seed). A benchmark with no
  exposure has nothing to scale: the match is unavailable, not a zero.

RULE BEATS BENCHMARK needs all three intervals above zero and at least ``MIN_TRADES`` rule
trades on the compared days. Intervals entirely on opposite sides of zero are CONFLICTING,
not "no evidence". An arm that never invested makes the comparison NOT ENOUGH DATA.

The comparison is intraday: a trade held across sessions (a missed EOD exit) has no
marked equity at the close it skipped, so its P&L would land on the wrong day. Either arm
holding one makes the comparison INCOMPLETE; its realized P&L still counts in each arm's
own report.
"""

from __future__ import annotations

import math
import random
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
MIN_BLOCKS = 10
RESAMPLES = 2_000
SESSION_MINUTES = 390
# two-sided 95% Student t critical values for 1..30 degrees of freedom
T95 = (12.706, 4.303, 3.182, 2.776, 2.571, 2.447, 2.365, 2.306, 2.262, 2.228, 2.201, 2.179, 2.160, 2.145, 2.131,
       2.120, 2.110, 2.101, 2.093, 2.086, 2.080, 2.074, 2.069, 2.064, 2.060, 2.056, 2.052, 2.048, 2.045, 2.042)


def t95(df: int) -> float:
    """The two-sided 95% Student t critical value: the table to 30 degrees of freedom, then
    the Cornish-Fisher expansion around 1.96 (error under 1e-4 beyond 30)."""
    if df < 1:
        raise ValueError("df must be >= 1")
    if df <= len(T95):
        return T95[df - 1]
    z = 1.959964
    return (z + (z**3 + z) / (4 * df) + (5 * z**5 + 16 * z**3 + 3 * z) / (96 * df**2)
            + (3 * z**7 + 19 * z**5 + 17 * z**3 - 15 * z) / (384 * df**3))


@dataclass(frozen=True, slots=True)
class Difference:
    """Rule minus control, in basis points of each arm's own equity per day."""

    days: int
    mean_bps: float
    stdev_bps: float
    t_stat: float
    low_bps: float  # daily interval, days independent
    high_bps: float
    block_low_bps: float
    block_high_bps: float
    blocks: int
    block_days: int
    rule_exposure: float  # average exposure per day (capital-time, as a multiple of equity)
    control_exposure: float
    exposure_scale: float | None  # rule / control exposure; None: the control was never exposed
    matched_mean_bps: float | None  # rule minus the scaled control; None: no match
    matched_low_bps: float | None
    matched_high_bps: float | None

    @property
    def intervals(self) -> list[tuple[float, float]]:
        matched = [] if self.matched_low_bps is None else [(self.matched_low_bps, self.matched_high_bps)]
        return [(self.low_bps, self.high_bps), (self.block_low_bps, self.block_high_bps), *matched]


def difference(
    rule: Sequence[float],
    control: Sequence[float],
    rule_exposure: Sequence[float],
    control_exposure: Sequence[float],
    *,
    block_days: int,
    resamples: int = RESAMPLES,
) -> Difference:
    """The three intervals of the daily return difference (returns as fractions)."""
    n = len(rule)
    if not n or not len(control) == len(rule_exposure) == len(control_exposure) == n:
        raise ValueError("rule, control and both exposures must be the same nonzero length")
    diffs = [(r - c) * 10_000 for r, c in zip(rule, control, strict=True)]
    mean, stdev, t_stat, low, high = interval(diffs)
    spans = block_spans(n, block_days)
    _, _, _, block_low, block_high = interval([statistics.fmean(diffs[a:b]) for a, b in spans])
    rule_x, control_x = statistics.fmean(rule_exposure), statistics.fmean(control_exposure)
    scale = rule_x / control_x if control_x > 0 else None
    matched = (None, None, None)
    if scale is not None:
        sums = [(sum(rule[a:b]), sum(control[a:b]), sum(rule_exposure[a:b]), sum(control_exposure[a:b]), b - a)
                for a, b in spans]
        matched = _matched(sums, resamples)
    return Difference(n, mean, stdev, t_stat, low, high, block_low, block_high, len(spans), block_days,
                      rule_x, control_x, scale, *matched)


def block_spans(n: int, size: int) -> list[tuple[int, int]]:
    """Consecutive (start, end) blocks of ``size`` covering all ``n`` days: a remainder of at
    least half a block is a block of its own, a shorter one joins the last full block."""
    spans = [(a, min(a + size, n)) for a in range(0, n, size)]
    if len(spans) > 1 and (spans[-1][1] - spans[-1][0]) * 2 < size:
        (a, _), (_, b) = spans[-2], spans.pop()
        spans[-1] = (a, b)
    return spans


def _matched(sums: list[tuple[float, float, float, float, int]], resamples: int) -> tuple:
    """(estimate, low, high) of rule minus the exposure-scaled control, bps per day; the
    interval from whole-block resamples, the scale refit in each. All None if more than
    2.5% of resamples had no control exposure (the match isn't defined often enough)."""

    def estimate(blocks) -> float | None:
        r, c, rx, cx, days = (sum(col) for col in zip(*blocks, strict=True))
        return None if cx <= 0 else (r - rx / cx * c) / days * 10_000

    point = estimate(sums)
    rng = random.Random(0)  # fixed: the same data always gives the same interval
    draws = [estimate(rng.choices(sums, k=len(sums))) for _ in range(resamples)]
    valid = sorted(d for d in draws if d is not None)
    if point is None or len(valid) < 0.975 * resamples:
        return None, None, None
    return point, valid[int(0.025 * (len(valid) - 1))], valid[math.ceil(0.975 * (len(valid) - 1))]


def difference_verdict(d: Difference, control: str, *, min_days: int, rule_trades: int | None = None) -> str:
    """The verdict on a ``Difference``. ``rule_trades``: trades on the compared days, gated
    at ``MIN_TRADES`` before RULE BEATS (None: not gated)."""
    if d.days < min_days:
        return f"NOT ENOUGH DATA: {d.days} days, need {min_days}+."
    if d.rule_exposure <= 0 or d.control_exposure <= 0:
        idle = "rule" if d.rule_exposure <= 0 else control
        return f"NOT ENOUGH DATA: the {idle} never invested on the compared days: there is nothing to compare."
    if d.blocks < MIN_BLOCKS:
        return (f"NOT ENOUGH DATA: {d.blocks} blocks of {d.block_days} days, need {MIN_BLOCKS}+ "
                "for the blocked interval to mean anything.")
    if d.matched_low_bps is None:
        return f"NO EVIDENCE the rule beats its {control}: the exposure match is unavailable (the {control} was rarely exposed)."
    intervals = d.intervals
    if all(low > 0 for low, _ in intervals):
        if rule_trades is not None and rule_trades < MIN_TRADES:  # cash alone can beat a benchmark that pays costs
            return f"NOT ENOUGH DATA: the rule made {rule_trades} trades on the compared days, need {MIN_TRADES}+ before it can beat its {control}."
        return f"RULE BEATS {control.upper()}: all three 95% intervals (daily, blocks, same exposure) are above zero."
    if all(high < 0 for _, high in intervals):
        return f"RULE TRAILS {control.upper()}: all three 95% intervals are below zero."
    if any(low > 0 for low, _ in intervals) and any(high < 0 for _, high in intervals):
        return (f"CONFLICTING: one 95% interval is above zero and another below; the answer depends on how "
                f"exposure and persistence are treated, so it is not evidence either way.")
    return f"NO EVIDENCE the rule beats its {control}: a 95% interval of the difference includes zero."


def format_difference(d: Difference, control: str) -> list[str]:
    """The interval lines shared by the intraday and daily reports."""
    if d.matched_mean_bps is None:
        same = ("Same exposure   unavailable: " + (f"the {control} was never exposed" if d.exposure_scale is None
                else f"the {control} was unexposed in too many resamples"))
    else:
        same = (f"Same exposure   {d.matched_mean_bps:+.2f} bps, 95% [{d.matched_low_bps:+.2f}, {d.matched_high_bps:+.2f}]"
                f" ({control} scaled x{d.exposure_scale:.2f} to the rule's capital-time exposure, refit in each of"
                f" {RESAMPLES:,} block resamples)")
    return [
        f"Daily diff      {d.mean_bps:+.2f} bps (sd {d.stdev_bps:.2f}, t {d.t_stat:+.2f}, "
        f"95% [{d.low_bps:+.2f}, {d.high_bps:+.2f}], days treated as independent)",
        f"{d.block_days}-day blocks{' ' * (5 - len(str(d.block_days)))}  95% [{d.block_low_bps:+.2f}, {d.block_high_bps:+.2f}] "
        f"over {d.blocks} blocks (t, {d.blocks - 1} df)",
        same,
    ]


@dataclass(frozen=True, slots=True)
class Arm:
    trades: int  # opened on the compared days
    days_invested: int  # days with at least one entry
    return_pct: float  # compounded over the matched days
    turnover: float  # average traded notional (entries) per day, as a multiple of that day's starting equity
    overnight: int = 0  # trades that closed on a later session than they opened
    halt_days: int = 0  # days the daily loss limit tripped
    exposure: float = 0.0  # average capital-time per day: notional x share of the session held, over equity


@dataclass(frozen=True, slots=True)
class Paired:
    days: int
    rule: Arm
    benchmark: Arm
    diff: Difference
    incomplete: bool = False  # an arm had unresolved positions or late held bars

    def __getattr__(self, name: str):  # mean_bps, low_bps, matched_low_bps, ...: the Difference's
        if name == "diff":  # not set yet (copy, unpickle): no recursion
            raise AttributeError(name)
        return getattr(self.diff, name)

    @property
    def overnight(self) -> int:
        return self.rule.overnight + self.benchmark.overnight


def daily_returns(
    trades: Sequence[Trade], days: Sequence[date], starting_cash: float
) -> tuple[list[float], list[float], list[float]]:
    """(net return, entry turnover, capital-time exposure) for each of ``days``, compounding
    from ``starting_cash``. P&L counts on the day a trade closed, turnover and exposure on
    the day it opened. Exposure weights each entry by the share of a 390-minute session it
    was held (at least a minute): a 25-minute hold is 5x a 5-minute one at equal notional."""
    pnl, notional, held = defaultdict(float), defaultdict(float), defaultdict(float)
    for t in trades:
        pnl[trading_day(t.closed_at)] += t.pnl
        opened = trading_day(t.opened_at)
        notional[opened] += t.entry_price * t.qty
        minutes = max((t.closed_at - t.opened_at).total_seconds() / 60, 1.0)
        held[opened] += t.entry_price * t.qty * minutes / SESSION_MINUTES
    equity, returns, turnover, exposure = starting_cash, [], [], []
    for day in days:
        returns.append(pnl[day] / equity)
        turnover.append(notional[day] / equity)
        exposure.append(held[day] / equity)
        equity += pnl[day]
    return returns, turnover, exposure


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
    rule_returns, rule_turnover, rule_exposure = daily_returns(rule, days, starting_cash)
    bench_returns, bench_turnover, bench_exposure = daily_returns(benchmark, days, starting_cash)
    diff = difference(rule_returns, bench_returns, rule_exposure, bench_exposure, block_days=BLOCK_DAYS)
    return Paired(
        len(days),
        _arm(rule, days, rule_returns, rule_turnover, rule_exposure, halts[0]),
        _arm(benchmark, days, bench_returns, bench_turnover, bench_exposure, halts[1]),
        diff,
        incomplete,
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
    return difference_verdict(p.diff, control, min_days=MIN_DAYS, rule_trades=p.rule.trades)


def format_paired(p: Paired, control: str = "Benchmark") -> str:
    def arm(name: str, a: Arm) -> str:
        return (
            f"{name:<15} {a.return_pct:+.2f}%  {a.trades} trades  invested {a.days_invested}/{p.days} days"
            f"  turnover {a.turnover:.2f}x/day  exposure {a.exposure:.2f}x/day  loss-limit days {a.halt_days}"
            + (f"  OVERNIGHT {a.overnight}" if a.overnight else "")
        )

    return "\n".join([
        f"PAIRED vs {control.upper()} ({p.days} matched days, same starting cash and costs)",
        arm("Rule", p.rule),
        arm(control, p.benchmark),
        *format_difference(p.diff, control.lower()),
        f"Paired verdict  {paired_verdict(p, control.lower())}",
    ])


def interval(values: Sequence[float]) -> tuple[float, float, float, float, float]:
    """(mean, sd, t, low, high) of the mean, Student t with n - 1 degrees of freedom."""
    mean = statistics.fmean(values)
    if len(values) < 2:
        return mean, 0.0, 0.0, -math.inf, math.inf  # one value: no spread, no interval
    stdev = statistics.stdev(values)
    error = stdev / math.sqrt(len(values))
    t_stat = mean / error if error else (math.copysign(math.inf, mean) if mean else 0.0)
    margin = t95(len(values) - 1) * error
    return mean, stdev, t_stat, mean - margin, mean + margin


def _arm(
    trades: Sequence[Trade], days: Sequence[date], returns: list[float], turnover: list[float],
    exposure: list[float], halts: int,
) -> Arm:
    growth = math.prod(1 + r for r in returns)
    compared = set(days)
    opened = [t for t in trades if trading_day(t.opened_at) in compared]  # a trade outside the days proves nothing
    invested = len({trading_day(t.opened_at) for t in opened})
    overnight = sum(trading_day(t.opened_at) != trading_day(t.closed_at) for t in trades)
    return Arm(len(opened), invested, (growth - 1) * 100, statistics.fmean(turnover), overnight, halts,
               statistics.fmean(exposure))
