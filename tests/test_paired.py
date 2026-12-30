"""Paired rule-vs-benchmark comparison, and keeping the benchmark switch out of tuning."""

from __future__ import annotations

from datetime import date, datetime, time

import pytest

from daytrader.cli import main
from daytrader.config import load_settings
from daytrader.market import ET
from daytrader.metrics import summarize, verdict
from daytrader.models import Side, Trade
from daytrader.paired import compare, format_paired, paired_verdict
from daytrader.strategies import STRATEGIES, SlotMomentumConfig, benchmark_switch
from daytrader.walkforward import parse_grid, walk_forward, windows

D1, D2, D3 = date(2026, 3, 2), date(2026, 3, 3), date(2026, 3, 4)
MONTH = [date(2026, 3, d) for d in range(2, 31) if date(2026, 3, d).weekday() < 5][:20]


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
    winners = [trade(day, 50) for day in MONTH for _ in range(5)]
    assert verdict(summarize(winners, 10_000)).startswith("GO (absolute)")
    p = compare(winners, winners, MONTH, 10_000)
    assert p.mean_bps == 0 and "NO EVIDENCE" in paired_verdict(p)


def test_verdict_needs_enough_days_and_complete_data():
    days = MONTH
    better = compare([trade(day, 10) for day in days], [], days, 10_000)
    assert better.low_bps > 0 and paired_verdict(better).startswith("RULE BEATS BENCHMARK")
    assert paired_verdict(compare([], [trade(day, 10) for day in days], days, 10_000)).startswith("RULE TRAILS")
    assert paired_verdict(compare([trade(D1, 10)], [], [D1], 10_000)).startswith("NOT ENOUGH DATA")
    assert paired_verdict(compare([], [], days, 10_000, incomplete=True)).startswith("INCOMPLETE")
    assert "Daily diff      +9.9" in format_paired(better)  # $10 a day on a growing account: just under 10 bps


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
    days = trading_days(date(2026, 1, 2), date(2026, 3, 31))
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


def test_cli_paired_backtest_prints_both_arms_and_the_paired_verdict(tmp_path, capsys):
    from test_slot_momentum import CONFIG, RETURNS, history, trading_days

    from daytrader.feeds import save_csv

    csv = tmp_path / "bars.csv"
    days = trading_days(date(2026, 1, 2), date(2026, 3, 31))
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
