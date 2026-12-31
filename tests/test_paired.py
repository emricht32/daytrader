"""Paired rule-vs-benchmark comparison, and keeping the benchmark switch out of tuning."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

import pytest

from daytrader.cli import main
from daytrader.config import load_settings
from daytrader.market import ET, is_trading_day
from daytrader.metrics import summarize, verdict
from daytrader.models import Side, Trade
from daytrader.paired import compare, daily_returns, format_paired, paired_verdict
from daytrader.strategies import STRATEGIES, SlotMomentumConfig, benchmark_switch
from daytrader.walkforward import parse_grid, walk_forward, windows

D1, D2, D3 = date(2026, 3, 2), date(2026, 3, 3), date(2026, 3, 4)
MONTH = [date(2026, 3, d) for d in range(2, 31) if date(2026, 3, d).weekday() < 5][:20]
SEASON = [d for d in (date(2026, 3, 2) + timedelta(days=n) for n in range(120)) if is_trading_day(d)][:60]  # 12 blocks


def trade(day: date, pnl: float, *, qty: int = 100, price: float = 100.0) -> Trade:
    opened, closed = datetime.combine(day, time(10, 0), ET), datetime.combine(day, time(15, 55), ET)
    return Trade("AAA", Side.LONG, qty, price, price + pnl / qty, price - 1, opened, closed, "eod")


# -- the comparison --------------------------------------------------------------------


def test_daily_differences_are_net_returns_on_each_arms_own_equity():
    # rule: +$100 on D1 (1% of $10k), -$101 on D2 (-1% of $10,100); benchmark: flat both days
    p = compare([trade(D1, 100), trade(D2, -101)], [], [D1, D2], 10_000)
    assert (p.mean_bps, p.stdev_bps) == pytest.approx((0.0, 141.421356))
    assert p.rule.return_pct == pytest.approx(-0.01)  # 1.01 x 0.99 - 1
    assert (p.rule.trades, p.rule.days_invested, p.benchmark.days_invested) == (2, 2, 0)
    assert p.rule.turnover == pytest.approx((1.0 + 10_000 / 10_100) / 2)  # $10k of entries a day
    assert p.t_stat == pytest.approx(0.0, abs=1e-9) and p.low_bps < 0 < p.high_bps


def test_identical_arms_are_no_evidence_even_when_both_are_an_absolute_go():
    """The reviewer's case: both arms +53.78% and GO, excess exactly zero."""
    winners = [trade(day, 50) for day in SEASON for _ in range(5)]
    assert verdict(summarize(winners, 10_000)).startswith("GO (absolute)")
    p = compare(winners, winners, SEASON, 10_000)
    assert p.mean_bps == 0 and "NO EVIDENCE" in paired_verdict(p)


def test_verdict_needs_enough_days_and_complete_data():
    days, flat = SEASON, [trade(day, 0) for day in SEASON]  # a benchmark that is exposed and makes nothing
    better = compare([trade(day, 2) for day in days for _ in range(5)], flat, days, 10_000)  # 300 trades
    assert better.low_bps > 0 and paired_verdict(better).startswith("RULE BEATS BENCHMARK")
    worse = compare([trade(day, -2) for day in days for _ in range(5)], flat, days, 10_000)
    assert paired_verdict(worse).startswith("RULE TRAILS")
    # an arm that never trades has no exposure to compare at
    assert paired_verdict(compare([], [trade(day, 10) for day in days], days, 10_000)).startswith(
        "NOT ENOUGH DATA: the rule never invested")
    assert paired_verdict(better_than_cash := compare([trade(d, 2) for d in days for _ in range(5)], [], days, 10_000)).startswith(
        "NOT ENOUGH DATA: the benchmark never invested")
    assert "Same exposure   unavailable: the benchmark was never exposed" in format_paired(better_than_cash)
    assert paired_verdict(compare([trade(D1, 10)], [], [D1], 10_000)).startswith("NOT ENOUGH DATA")
    assert paired_verdict(compare([], [], days, 10_000, incomplete=True)).startswith("INCOMPLETE")
    assert "Daily diff      +9.7" in format_paired(better)  # $10 a day on a growing account: under 10 bps


# -- the benchmark is never a tuning knob --------------------------------------------


@pytest.mark.parametrize("name", [name for name, spec in STRATEGIES.items() if spec.benchmark])
def test_the_benchmark_switch_cannot_be_a_grid_axis(name):
    config = STRATEGIES[name].config()
    field, value = benchmark_switch(config)
    with pytest.raises(ValueError, match="benchmark switch"):
        parse_grid([f"{field}=true,false"], config)


def test_every_research_strategy_declares_a_benchmark_that_differs_from_its_default():
    for name, spec in STRATEGIES.items():
        if name == "orb":
            assert spec.benchmark is None
            continue
        field, value = spec.benchmark
        assert getattr(spec.config(), field) != value, name


# -- walk-forward and CLI ------------------------------------------------------------


def test_walk_forward_runs_the_benchmark_on_the_same_test_days_from_the_same_cash():
    from test_slot_momentum import CONFIG, RETURNS, history, trading_days

    settings = load_settings(CONFIG)
    days = trading_days(date(2026, 1, 2), date(2026, 6, 30))
    bars = sorted(history(RETURNS, days=days), key=lambda b: (b.ts, b.symbol))
    result = walk_forward(
        settings, bars, [settings.active_config], train_days=10, test_days=10, min_train_trades=0,
        benchmark=benchmark_switch(settings.active_config),
    )
    p = result.paired
    assert p.days == len({day for w in windows(days, train_days=10, test_days=10) for day in w.test})
    assert p.rule.trades == result.report.trades
    assert p.benchmark.trades > p.rule.trades  # every eligible stock (CCC too), not the top scores
    # every day the same: rule AAA+BBB at 20% each beats the equal-weight AAA/BBB/CCC basket
    assert p.mean_bps > 0 and paired_verdict(p).startswith("RULE BEATS BENCHMARK")


def test_walk_forward_refuses_a_config_that_already_is_the_benchmark():
    from test_slot_momentum import CONFIG

    benchmark = load_settings(CONFIG).with_active_config(SlotMomentumConfig(benchmark=True))
    with pytest.raises(ValueError, match="already the benchmark"):
        walk_forward(benchmark, [], [benchmark.active_config], train_days=1, test_days=1, benchmark=("benchmark", True))


def test_walk_forward_refuses_a_grid_that_mixes_rule_and_benchmark():
    """Recheck 5: a benchmark member passed straight to walk_forward (not via parse_grid)
    was selected as 'the rule' on some windows."""
    from test_slot_momentum import CONFIG

    settings = load_settings(CONFIG)
    grid = [SlotMomentumConfig(), SlotMomentumConfig(benchmark=True)]
    for benchmark in (None, ("benchmark", True)):
        with pytest.raises(ValueError, match="mixes rule and benchmark"):
            walk_forward(settings, [], grid, train_days=1, test_days=1, benchmark=benchmark)


def test_cli_paired_backtest_prints_both_arms_and_the_paired_verdict(tmp_path, capsys):
    from test_slot_momentum import CONFIG, RETURNS, history, trading_days

    from daytrader.feeds import save_csv

    csv = tmp_path / "bars.csv"
    days = trading_days(date(2026, 1, 2), date(2026, 6, 30))
    save_csv(sorted(history(RETURNS, days=days), key=lambda b: (b.ts, b.symbol)), csv)
    main(["--config", str(CONFIG), "backtest", str(csv), "--paired"])
    out = capsys.readouterr().out
    assert "BENCHMARK (benchmark=true)" in out
    assert f"PAIRED vs BENCHMARK ({len(days)} matched days" in out
    assert "Paired verdict  RULE BEATS BENCHMARK" in out


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--set", "strategy.slot_momentum.benchmark=true"], "already true"),
        (["--set", "strategy.name=orb"], "has no benchmark"),
    ],
)
def test_cli_paired_refuses_no_benchmark_or_a_benchmark_config(tmp_path, args, message):
    from test_slot_momentum import CONFIG

    with pytest.raises(SystemExit, match=message):
        main(["--config", str(CONFIG), *args, "backtest", str(tmp_path / "none.csv"), "--paired"])


# -- recheck: overnight exposure, blocked intervals, direct controls --------------------


def test_a_trade_held_across_sessions_makes_the_comparison_incomplete():
    """Recheck 1: an entry on D1 exited on D2's open (missed EOD) passed as clean, with its
    turnover and P&L both on D2."""
    held = Trade("AAA", Side.LONG, 100, 100.0, 101.0, 99.0, datetime.combine(D1, time(10), ET),
                 datetime.combine(D2, time(9, 30), ET), "missed_eod")
    p = compare([held] + [trade(day, 10) for day in MONTH[2:]], [], MONTH, 10_000)
    assert p.rule.overnight == 1 and paired_verdict(p).startswith("INCOMPLETE: 1 trade(s) held across sessions")
    _, turnover, exposure = daily_returns([held], [D1, D2], 10_000)
    assert turnover[0] == pytest.approx(1.0) and turnover[1] == 0  # dated on the entry day
    assert exposure[1] == 0


def test_cash_cannot_beat_a_costly_benchmark():
    """A random walk: the burst scalp made 2 trades and its benchmark 1,938, losing to costs.
    The rule 'won' by sitting in cash. Scaled to the rule's exposure, the benchmark's loss
    nearly vanishes; and fewer than 100 rule trades can't win anyway."""
    costly = [trade(day, -20) for day in SEASON for _ in range(5)]
    idle = compare([trade(D1, -1)], costly, SEASON, 10_000)
    assert idle.mean_bps > 100  # the plain daily difference: the rule "wins" by ~1% a day
    assert idle.exposure_scale < 0.01 and idle.matched_mean_bps < 1  # at the rule's exposure: <1 bp
    assert not paired_verdict(idle).startswith("RULE BEATS")
    few = compare([trade(day, 5) for day in SEASON[:20]], costly, SEASON, 10_000)  # 20 winning trades
    assert few.matched_low_bps > 0 and paired_verdict(few).startswith("NOT ENOUGH DATA: the rule made 20 trades")


def test_the_trade_gate_counts_only_trades_on_the_compared_days():
    """Audit: 20 compared trades plus 80 from before the window passed the 100-trade gate."""
    costly = [trade(day, -20) for day in SEASON for _ in range(5)]
    before = [trade(date(2026, 1, 5), 0) for _ in range(80)]
    p = compare(before + [trade(day, 5) for day in SEASON[:20]], costly, SEASON, 10_000)
    assert p.rule.trades == 20 and paired_verdict(p).startswith("NOT ENOUGH DATA: the rule made 20 trades")


def test_exposure_is_capital_time_not_entry_turnover():
    """Audit: equal entry notional held 25 vs 5 minutes is 5x the capital-time."""
    def held(minutes):
        opened = datetime.combine(D1, time(10), ET)
        return Trade("AAA", Side.LONG, 100, 100.0, 100.0, 99.0, opened, opened + timedelta(minutes=minutes), "time_exit")

    (_, long_turnover, long_exposure), (_, short_turnover, short_exposure) = (
        daily_returns([held(m)], [D1], 10_000) for m in (25, 5))
    assert long_turnover == short_turnover == [1.0]
    assert long_exposure[0] == pytest.approx(5 * short_exposure[0]) == pytest.approx(25 / 390)


def test_too_few_blocks_and_a_trailing_partial_block():
    """Audit: four block means of -2, +10, +10, +10 got a normal interval of [1.12, 12.88];
    with 3 degrees of freedom it is [-2.55, 16.55]. And 20 days at +10 then 4 at -10 lost
    the last 4 days and showed [+10, +10]."""
    from daytrader.paired import block_spans, difference, interval as _interval

    assert _interval([-2.0, 10.0, 10.0, 10.0])[3:] == pytest.approx((-2.546, 16.546), abs=1e-3)
    assert block_spans(24, 5) == [(0, 5), (5, 10), (10, 15), (15, 20), (20, 24)]  # 4 of 5: its own block
    assert block_spans(21, 5)[-1] == (15, 21)  # 1 of 5: joins the block before
    returns = [0.001] * 20 + [-0.001] * 4
    d = difference(returns, [0.0] * 24, [1.0] * 24, [1.0] * 24, block_days=5)
    assert d.blocks == 5 and d.block_low_bps < 0


def test_the_exposure_scale_is_refit_in_each_resample():
    """Audit: a scale fitted once on the whole sample showed a matched interval of [+1, +1];
    weekly turnover that varies with the returns makes the refit interval wide."""
    from daytrader.paired import difference

    rule, control, rule_x, control_x = [], [], [], []
    for week in range(20):
        heavy = week % 2 == 0
        for _ in range(5):
            rule.append(0.0011), control.append(0.0010 if heavy else -0.0010)
            rule_x.append(1.0), control_x.append(2.0 if heavy else 0.5)
    d = difference(rule, control, rule_x, control_x, block_days=5)
    assert d.matched_high_bps - d.matched_low_bps > 2


def test_persistent_weekly_differences_widen_the_blocked_interval():
    """Recheck: four weeks of +10, +10, +10, -5 bps, each repeated on 5 days. Treated as 20
    independent days the interval excludes zero; as 4 blocks it doesn't."""
    from daytrader.paired import interval as _interval

    weekly = [10.0, 10.0, 10.0, -5.0]
    _, _, _, low, high = _interval([d for d in weekly for _ in range(5)])
    assert (low, high) == pytest.approx((3.13, 9.37), abs=0.01)  # t, 19 df
    _, _, _, low, high = _interval(weekly)
    assert (low, high) == pytest.approx((-5.68, 18.18), abs=0.01)  # t, 3 df
    pnl = {day: 2 if n < 15 else -1 for n, day in enumerate(MONTH)}  # same shape: 5 trades a day on $10k
    flat = [trade(day, 0) for day in MONTH]
    p = compare([trade(day, pnl[day]) for day in MONTH for _ in range(5)], flat, MONTH, 10_000)
    assert p.low_bps > 0 and p.blocks == 4 and p.block_low_bps < 0
    assert paired_verdict(p).startswith("NOT ENOUGH DATA: 4 blocks of 5 days")


def test_cli_against_compares_two_variants_directly(tmp_path, capsys):
    """Recheck 6: ablations compared with each other, not each with the common benchmark."""
    from test_slot_momentum import CONFIG, RETURNS, history, trading_days

    from daytrader.feeds import save_csv

    csv = tmp_path / "bars.csv"
    days = trading_days(date(2026, 1, 2), date(2026, 6, 30))
    save_csv(sorted(history(RETURNS, days=days), key=lambda b: (b.ts, b.symbol)), csv)
    main(["--config", str(CONFIG), "backtest", str(csv), "--against", "strategy.slot_momentum.top_n=1"])
    out = capsys.readouterr().out
    assert "CONTROL (top_n=1)" in out and "PAIRED vs CONTROL" in out
    assert "the rule beats its benchmark" not in out  # the owner's run: --against output said "benchmark"
    # AAA+BBB make more per day than AAA alone, but AAA alone at the same exposure makes more:
    # the daily interval is above zero, the exposure-matched one below: they disagree
    assert "Paired verdict  CONFLICTING" in out
    assert "Same exposure   -" in out and "(control scaled x2.00" in out
    with pytest.raises(SystemExit, match="only strategy.slot_momentum."):
        main(["--config", str(CONFIG), "backtest", str(csv), "--against", "risk.max_open_positions=1"])
