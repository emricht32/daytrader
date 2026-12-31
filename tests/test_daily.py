"""Daily portfolio simulator: next-open execution, costs, month-end momentum, the SPY trend
filter, and the paired comparison with each strategy's benchmark."""

from __future__ import annotations

import random
import statistics
from dataclasses import replace
from datetime import date, time, timedelta

import pytest

from daytrader.cli import main
from daytrader.daily import (
    DailyResult, History, Momentum, MomentumConfig, Trend, TrendConfig, compare_daily, month_end, simulate, stats,
)
from daytrader.feeds import save_csv
from daytrader.market import et, is_trading_day
from daytrader.models import Bar


def sessions(start: date, count: int) -> list[date]:
    days, day = [], start
    while len(days) < count:
        if is_trading_day(day):
            days.append(day)
        day += timedelta(days=1)
    return days


def bar(symbol: str, day: date, close: float, *, open_: float | None = None, volume: float = 1_000_000) -> Bar:
    o = close if open_ is None else open_
    return Bar(symbol, et(day, time(0)), o, max(o, close), min(o, close), close, volume)


class Fixed:
    """Targets ``weights`` on the listed days, nothing otherwise; records what it saw."""

    def __init__(self, plan: dict[date, dict[str, float]]) -> None:
        self.plan, self.seen = plan, {}

    def target(self, day, history):
        self.seen[day] = (history.days[-1], history.close_ago("AAA", 0))
        return self.plan.get(day)


D = sessions(date(2026, 3, 2), 4)


# -- execution ---------------------------------------------------------------------------


def test_a_target_set_at_a_close_trades_at_the_next_open_not_that_close():
    bars = [bar("AAA", D[0], 100), bar("AAA", D[1], 110, open_=100), bar("AAA", D[2], 121, open_=110)]
    strategy = Fixed({D[0]: {"AAA": 1.0}})
    result = simulate(strategy, bars, starting_cash=10_000, slippage_bps=0)
    # decided on D0's close (100), bought 100 shares at D1's open (100), marked at 110 then 121
    assert result.returns == pytest.approx((0.0, 0.10, 0.10))
    assert result.final_equity == pytest.approx(12_100)
    assert result.turnover == pytest.approx((0.0, 1.0, 0.0)) and result.exposure[0] == 0
    assert strategy.seen[D[0]] == (D[0], 100)  # the strategy saw D0's close and nothing later


def test_slippage_is_paid_on_every_fill_and_never_borrows():
    """Fractional shares: the whole target is bought, less what slippage leaves unaffordable."""
    bars = [bar("AAA", D[0], 100), bar("AAA", D[1], 110, open_=100), bar("AAA", D[2], 100, open_=120)]
    result = simulate(Fixed({D[0]: {"AAA": 1.0}, D[1]: {}}), bars, starting_cash=10_000, slippage_bps=2)
    # buy: 100 shares wanted, 10,000 / 100.02 affordable; sell them all at 120 x (1 - 0.0002)
    held = 10_000 / 100.02
    assert result.final_equity == pytest.approx(held * 120 * 0.9998)
    assert result.turnover[1] == pytest.approx(held * 100 / 10_000)
    assert result.trades == 2 and result.rebalances == 2
    assert result.exposure[-1] == 0


def test_a_symbol_with_no_bar_on_the_rebalance_day_keeps_its_position():
    bars = [
        bar("AAA", D[0], 100), bar("BBB", D[0], 50),
        bar("AAA", D[1], 100), bar("BBB", D[1], 50),
        bar("BBB", D[2], 50),  # AAA has no bar on D2: its sale can't happen, BBB is still bought
        bar("AAA", D[3], 90), bar("BBB", D[3], 50),
    ]
    result = simulate(Fixed({D[0]: {"AAA": 0.5}, D[1]: {"BBB": 0.5}}), bars, starting_cash=10_000, slippage_bps=0)
    # 50 AAA held through D2 (marked at its last close, 100), then down 10%: -$500
    assert result.returns[2] == pytest.approx(0.0) and result.exposure[2] == pytest.approx(1.0)
    assert result.final_equity == pytest.approx(9_500)


def test_targets_must_be_long_only_and_fully_funded_at_most():
    bars = [bar("AAA", D[0], 100), bar("BBB", D[0], 100)]
    for bad in ({"AAA": 0.6, "BBB": 0.6}, {"AAA": -0.1}, {"AAA": float("nan")}):
        with pytest.raises(ValueError, match="target weights"):
            simulate(Fixed({D[0]: bad}), bars)


def test_history_lines_up_symbols_that_start_late_or_miss_days():
    h = History()
    h.add(D[0], {"AAA": bar("AAA", D[0], 10)})
    h.add(D[1], {"AAA": bar("AAA", D[1], 11), "BBB": bar("BBB", D[1], 20)})
    h.add(D[2], {"BBB": bar("BBB", D[2], 21)})
    assert (h.close_ago("AAA", 0), h.close_ago("AAA", 1), h.close_ago("BBB", 2)) == (None, 11, None)
    assert h.closes("BBB", 2) == [20, 21] and h.closes("BBB", 3) is None and h.closes("AAA", 2) is None
    with pytest.raises(ValueError, match="added after"):
        h.add(D[2], {})


# -- momentum ----------------------------------------------------------------------------


def test_month_end_is_the_last_trading_day_of_the_month():
    assert month_end(date(2026, 1, 30))  # Friday; Saturday the 31st
    assert not month_end(date(2026, 1, 29))
    assert month_end(date(2026, 4, 30))
    assert not month_end(date(2026, 7, 2))  # July 3 is the observed holiday; July 6..31 still follow
    assert month_end(date(2026, 7, 31))


YEAR_DAYS = sessions(date(2025, 1, 2), 300)


def trending(symbol: str, daily: float, *, start: float = 100.0, volume: float = 1_000_000, jump_last: int = 0):
    out = []
    for i, day in enumerate(YEAR_DAYS):
        close = start * (1 + daily) ** i
        if jump_last and i >= len(YEAR_DAYS) - jump_last:
            close *= 2
        out.append(bar(symbol, day, close, volume=volume))
    return out


def universe():
    return [
        *trending("AAA", 0.002), *trending("BBB", 0.001), *trending("CCC", -0.0005),
        *trending("FFF", 0.0, jump_last=10),  # flat for 11 months, doubled in the last 10 days
        *trending("CHEAP", 0.003, start=1.0, volume=50_000_000),  # best trend, under $5
        *trending("THIN", 0.003, volume=1_000),  # best trend, $100k a day
        *trending("SPY", 0.004),  # ignored: never a momentum pick
    ]


def history_through(day: date) -> History:
    h = History()
    by_day: dict[date, dict[str, Bar]] = {}
    for b in universe():
        by_day.setdefault(b.ts.date(), {})[b.symbol] = b
    for d in YEAR_DAYS:
        if d > day:
            break
        h.add(d, by_day[d])
    return h


def test_12_1_momentum_ranks_by_the_return_that_skips_the_last_month():
    day = next(d for d in YEAR_DAYS[253:] if month_end(d))
    h = history_through(day)
    strategy = Momentum(MomentumConfig(top_n=2))
    assert strategy.score("AAA", h) == pytest.approx(1.002**231 - 1)  # 21 to 252 sessions back
    assert strategy.score("FFF", h) == pytest.approx(0.0)  # its jump is inside the skipped month
    assert strategy.universe(day, h) == ["AAA", "BBB", "CCC", "FFF"]  # not CHEAP (< $5), THIN ($100k a day), SPY
    assert strategy.target(day, h) == {"AAA": 0.5, "BBB": 0.5}
    benchmark = Momentum(MomentumConfig(benchmark=True))
    assert benchmark.target(day, h) == dict.fromkeys(["AAA", "BBB", "CCC", "FFF"], 0.25)
    assert strategy.target(YEAR_DAYS[YEAR_DAYS.index(day) - 1], h) is None  # not a month end


def test_momentum_rebalances_its_picks_back_to_equal_weight_every_month_end():
    """Audit: a repeated target was a no-op, so the 'monthly equal weight' benchmark drifted."""
    bars = sorted(universe(), key=lambda b: (b.ts, b.symbol))
    result = simulate(Momentum(MomentumConfig(top_n=2)), bars, starting_cash=100_000, slippage_bps=0)
    ends = [i + 1 for i, d in enumerate(YEAR_DAYS[:-1]) if i >= 252 and month_end(d)]
    traded = [i for i, t in enumerate(result.turnover) if t > 0]
    assert traded == ends and len(ends) > 1  # the same two leaders, re-weighted each month
    assert result.turnover[ends[1]] < 0.05  # only the drift trades: AAA grows faster than BBB


def test_a_repeated_50_50_instruction_trades_the_drift_back():
    """The audit's case: A doubles, B stays flat; the next instruction must bring both back
    to half. Then A halves: $11,250 rebalanced vs $10,000 drifted (zero costs)."""
    d = sessions(date(2026, 3, 2), 4)
    a = [bar("A", d[0], 100), bar("A", d[1], 200, open_=100), bar("A", d[2], 200), bar("A", d[3], 100, open_=200)]
    bars = sorted(a + [bar("B", day, 100) for day in d], key=lambda b: (b.ts, b.symbol))
    half = {"A": 0.5, "B": 0.5}
    result = simulate(Fixed({d[0]: half, d[2]: half}), bars, starting_cash=10_000, slippage_bps=0)
    assert result.final_equity == pytest.approx(11_250)
    assert result.rebalances == 2


def test_an_exit_without_an_open_is_retried_not_forgotten():
    """The audit's case: one share bought at $100, then 'go to cash' on a day the holding has
    no bar, repeated; the old code marked it done and rode the share down to $50."""
    d = sessions(date(2026, 3, 2), 5)
    bars = [bar("AAA", d[0], 100), bar("AAA", d[1], 100), bar("ZZZ", d[2], 10),  # no AAA bar on d[2]
            bar("AAA", d[3], 100), bar("AAA", d[4], 50)]
    plan = {d[0]: {"AAA": 1.0}, d[1]: {}, d[2]: {}}
    result = simulate(Fixed(plan), bars, starting_cash=100, slippage_bps=0)
    assert result.final_equity == pytest.approx(100)  # sold at d[3]'s open, the first one it had
    assert result.unfilled == () and result.stale == ()


def test_an_instruction_that_never_finds_an_open_is_reported():
    d = sessions(date(2026, 3, 2), 4)
    bars = [bar("AAA", d[0], 100), bar("AAA", d[1], 100), bar("ZZZ", d[2], 10), bar("ZZZ", d[3], 10)]
    result = simulate(Fixed({d[0]: {"AAA": 1.0}, d[1]: {}}), bars, starting_cash=100, slippage_bps=0)
    assert result.unfilled == ("AAA",)  # the sale never happened
    assert result.stale == (("AAA", d[1]),)  # and it's still marked at d[1]'s close


def oscillating(symbol: str, swing: float, *, drift: float = 0.0, days=YEAR_DAYS) -> list[Bar]:
    """Daily returns of exactly drift + swing, drift - swing, alternating."""
    out, close = [], 100.0
    for i, day in enumerate(days):
        if i:
            close *= 1 + drift + (swing if i % 2 else -swing)
        out.append(bar(symbol, day, close))
    return out


def history_of(*bar_lists) -> History:
    h, by_day = History(), {}
    for b in (b for bars in bar_lists for b in bars):
        by_day.setdefault(b.ts.date(), {})[b.symbol] = b
    for day in sorted(by_day):
        h.add(day, by_day[day])
    return h


def test_vol_managed_momentum_scales_its_picks_to_the_benchmark_baskets_volatility():
    """Momentum ran at twice its benchmark's volatility for the same Sharpe. Managed, the
    picks get only as much equity as keeps them at the basket's 126-session volatility."""
    h = history_of(oscillating("HI", 0.02), *(oscillating(f"LO{i}", 0.005) for i in range(3)))
    strategy = Momentum(MomentumConfig(vol_managed=True))
    basket = ["HI", "LO0", "LO1", "LO2"]
    # basket daily returns: +-(0.02 + 3 x 0.005) / 4 = +-0.00875, the pick's +-0.02
    assert strategy.vol_scale(["HI"], basket, h) == pytest.approx(0.00875 / 0.02)
    assert strategy.vol_scale(["LO0"], basket, h) == 1.0  # calmer than the basket: never levered up
    # the window is the last 126 sessions: a pick that only got wild 50 sessions ago
    swings = [0.005] * (len(YEAR_DAYS) - 51) + [0.02] * 50
    wild_late = [bar("LATE", YEAR_DAYS[0], 100.0)]
    for i, (day, swing) in enumerate(zip(YEAR_DAYS[1:], swings, strict=True), start=1):
        wild_late.append(bar("LATE", day, wild_late[-1].close * (1 + (swing if i % 2 else -swing))))
    h = history_of(wild_late, *(oscillating(f"LO{i}", 0.005) for i in range(3)))
    late = [(swing if i % 2 else -swing) for i, swing in enumerate(swings, start=1)][-126:]
    lo = [(0.005 if i % 2 else -0.005) for i in range(1, len(YEAR_DAYS))][-126:]
    expected = statistics.stdev([(a + 3 * b) / 4 for a, b in zip(late, lo, strict=True)]) / statistics.stdev(late)
    assert strategy.vol_scale(["LATE"], ["LATE", "LO0", "LO1", "LO2"], h) == pytest.approx(expected)
    short = history_of(oscillating("NEW", 0.02, days=YEAR_DAYS[:100]))
    assert strategy.vol_scale(["NEW"], ["NEW"], short) is None  # can't measure 126 sessions


def test_a_missing_close_never_raises_the_vol_managed_allocation():
    """The audit's case: one volatile pick, two flat basket members, so the pick gets a
    third. Remove one of its closes 80 sessions ago (momentum endpoints intact): it went to
    100%. Now the month is unmeasured and keeps last month's scale, or holds nothing."""
    day = next(d for d in YEAR_DAYS[253:] if month_end(d))
    days = YEAR_DAYS[: YEAR_DAYS.index(day) + 1]
    hot = oscillating("HOT", 0.05, drift=0.003, days=days)
    flat = [b for i in range(2) for b in oscillating(f"FLAT{i}", 0.0, days=days)]
    config = MomentumConfig(top_n=1, vol_managed=True, min_dollar_volume=0)
    complete = Momentum(config)
    assert complete.target(day, history_of(hot, flat)) == {"HOT": pytest.approx(1 / 3)}
    gap = history_of([b for b in hot if b.ts.date() != days[-80]], flat)
    cold = Momentum(config)
    assert cold.target(day, gap) == {"HOT": 0.0} and cold.vol_fallbacks == [day]
    warm = Momentum(config)
    warm._last_scale = 0.25  # last month measured a quarter
    assert warm.target(day, gap) == {"HOT": 0.25}


def test_vol_managed_rule_holds_cash_and_its_benchmark_does_not():
    bars = sorted([*oscillating("HOT", 0.03, drift=0.003), *oscillating("MID", 0.005, drift=0.001),
                   *oscillating("SLOW", 0.005, drift=0.0005)], key=lambda b: (b.ts, b.symbol))
    config = MomentumConfig(top_n=1, vol_managed=True, min_dollar_volume=0)
    rule, control = Momentum(config), Momentum(replace(config, benchmark=True))
    rule_result = simulate(rule, bars, starting_cash=100_000, slippage_bps=0)
    control_result = simulate(control, bars, starting_cash=100_000, slippage_bps=0)
    (day, scale), *_ = rule.scales
    assert 0.3 < scale < 0.5  # HOT swings 3%; the HOT/MID/SLOW basket about 1.3%
    first = YEAR_DAYS.index(day) + 1
    assert rule_result.exposure[first] == pytest.approx(scale, rel=0.05)  # the rest is cash
    assert control_result.exposure[first] > 0.99 and not control.scales  # the benchmark is never scaled


# -- trend -------------------------------------------------------------------------------


def spy_path() -> list[Bar]:
    """210 days up 0.1% a day, then 30 days down 1% a day, then 60 flat days."""
    closes, close = [], 100.0
    for i in range(300):
        close *= 1.001 if i < 210 else 0.99 if i < 240 else 1.0
        closes.append(close)
    return [bar("SPY", d, c) for d, c in zip(YEAR_DAYS, closes, strict=True)]


def test_the_trend_filter_exits_below_the_200_day_average_and_its_benchmark_holds():
    bars = spy_path()
    rule = simulate(Trend(TrendConfig()), bars, starting_cash=100_000, slippage_bps=0)
    control = simulate(Trend(TrendConfig(benchmark=True)), bars, starting_cash=100_000, slippage_bps=0)
    entry = 200  # the average exists on day 199's close; both buy at day 200's open
    assert rule.exposure[entry - 1] == control.exposure[entry - 1] == 0 and rule.exposure[entry] > 0.99
    assert control.exposure[entry] > 0.99
    assert 210 < next(i for i in range(entry, 300) if rule.exposure[i] == 0) < 225  # sold early in the slide
    assert control.exposure[-1] > 0.99 and rule.exposure[-1] == 0  # flat SPY never recrosses its average
    assert stats(rule).total_pct > stats(control).total_pct and stats(rule).max_drawdown_pct > stats(control).max_drawdown_pct
    assert (rule.trades, control.trades) == (2, 1)  # in, out; and the benchmark buys once: holding is not churn


def test_one_missing_spy_close_costs_one_day_not_two_hundred():
    """Audit: a single gap made the 200-day average unavailable for 200 signal days, and
    'no signal' kept the position through the slide."""
    spy = [b for i, b in enumerate(spy_path()) if i != 205]  # a gap just before the slide
    bars = sorted(spy + [bar("OTHER", d, 10) for d in YEAR_DAYS], key=lambda b: (b.ts, b.symbol))
    strategy = Trend(TrendConfig())
    result = simulate(strategy, bars, starting_cash=100_000, slippage_bps=0)
    assert strategy.missing == [YEAR_DAYS[205]]  # that day is held, and counted as missing input
    assert 210 < next(i for i in range(200, len(result.exposure)) if result.exposure[i] == 0) < 225


def test_two_bars_for_one_symbol_on_one_day_are_rejected():
    """Audit: minute bars fed as daily kept the 09:30 bar ($100) and dropped the 15:59 one ($50)."""
    d = date(2026, 3, 2)
    minute = [Bar("AAA", et(d, time(9, 30)), 100, 100, 100, 100, 1), Bar("AAA", et(d, time(15, 59)), 50, 50, 50, 50, 1)]
    with pytest.raises(ValueError, match="two bars for AAA"):
        simulate(Fixed({}), minute)


def test_the_price_floor_uses_the_as_traded_close():
    """Audit: a later 2:1 split turns an $8 stock into a $4 adjusted price, under the $5
    floor, though its dollar volume ($80M) is unchanged."""
    split = [replace(b, raw_close=b.close * 2) for b in trending("SPLIT", 0.0, start=4.0, volume=20_000_000)]
    h = history_of(split)
    day = YEAR_DAYS[-1]
    assert h.traded_price("SPLIT") > 5 > h.close_ago("SPLIT", 0)
    assert Momentum(MomentumConfig()).universe(day, h) == ["SPLIT"]
    assert Momentum(MomentumConfig()).universe(day, history_of([replace(b, raw_close=None) for b in split])) == []


# -- comparison and CLI -------------------------------------------------------------------


def result(returns, exposure=1.0, days=None) -> DailyResult:
    days = days or tuple(date(2020, 1, 1) + timedelta(days=i) for i in range(len(returns)))
    return DailyResult(tuple(days), tuple(returns), (exposure,) * len(returns), (0.0,) * len(returns), 0, 0, 10_000)


def test_the_comparison_needs_a_year_and_all_three_intervals():
    rng = random.Random(1)
    market = [rng.gauss(0.0004, 0.01) for _ in range(500)]
    better = [m + 0.001 + rng.gauss(0, 0.001) for m in market]  # +10 bps a day, consistently
    assert "RULE BEATS BENCHMARK" in compare_daily(result(better), result(market))
    assert "RULE TRAILS BENCHMARK" in compare_daily(result(market), result(better))
    assert "NO EVIDENCE" in compare_daily(result(market), result(market))
    assert "NOT ENOUGH DATA: 100 days" in compare_daily(result(better[:100]), result(market[:100]))
    # half invested, it beats the benchmark at half its size, not the whole benchmark: the
    # plain difference is below zero, the exposure-matched one above
    half = [m / 2 + 0.0005 for m in market]
    text = compare_daily(result(half, exposure=0.5), result(market))
    assert "NO EVIDENCE" in text and "scaled x0.50" in text and "Same exposure   +5.00 bps" in text
    # the reverse: +10 bps a day over a benchmark invested half as much. The daily interval
    # is above zero, but against the benchmark at twice its size the edge is lost in noise
    levered = compare_daily(result(better, exposure=1.0), result(market, exposure=0.5))
    assert "scaled x2.00" in levered and "NO EVIDENCE" in levered
    with pytest.raises(ValueError, match="same days"):
        compare_daily(result(market), result(market, days=[date(2021, 1, 1) + timedelta(days=i) for i in range(500)]))


def test_arms_that_never_invested_are_not_compared():
    """Audit: 252 sessions without SPY, zero fills in both arms, and the verdict was NO EVIDENCE."""
    idle = result([0.0] * 300, exposure=0.0)
    assert "NOT ENOUGH DATA: the rule never invested" in compare_daily(idle, idle)
    text = compare_daily(result([0.0001] * 300), idle)
    assert "NOT ENOUGH DATA: the benchmark never invested" in text and "Same exposure   unavailable" in text


def test_cli_daily_prints_both_arms_and_the_paired_verdict(tmp_path, capsys):
    csv = tmp_path / "daily.csv"
    save_csv(spy_path(), csv)
    main(["--set", "paper.slippage_bps=0", "daily", str(csv), "--strategy", "trend"])
    out = capsys.readouterr().out
    assert "trend 2025-01-02 .. " in out and "300 days, slippage 0 bps" in out
    assert "\nRule " in out and "\nBenchmark " in out and "PAIRED vs BENCHMARK (300 days" in out
    assert "Paired verdict  NOT ENOUGH DATA" not in out  # 300 days is enough


@pytest.mark.parametrize(
    ("param", "message"), [("benchmark=true", "always runs alongside"), ("top_n=0", "top_n"), ("nope=1", "nope")]
)
def test_cli_daily_rejects_bad_params(tmp_path, param, message):
    csv = tmp_path / "daily.csv"
    save_csv(spy_path(), csv)
    with pytest.raises(SystemExit, match=message):
        main(["daily", str(csv), "--strategy", "momentum", "--param", param])
