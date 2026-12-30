"""Walk-forward: settings are chosen on training days only and judged on unseen test days."""

from collections import Counter
from dataclasses import replace
from datetime import date, timedelta

import pytest

from daytrader.cli import main
from daytrader.config import Settings
from daytrader.feeds import save_csv, synthetic_bars
from daytrader.market import trading_day
from daytrader.metrics import summarize
from daytrader.runner import BacktestResult
from daytrader.strategies.orb import OrbConfig
from daytrader.walkforward import format_walk_forward, parse_grid, walk_forward, windows

from helpers import make_bar

DAYS = [date(2026, 1, 5) + timedelta(days=n) for n in range(10)]  # calendar-agnostic for windows()
CAUTIOUS, BOLD = OrbConfig(reward_risk=1.5), OrbConfig(reward_risk=3.0)


# -- windows ---------------------------------------------------------------------------


def test_windows_roll_forward_by_the_test_length():
    spans = [(w.train[0], w.train[-1], w.test[0], w.test[-1]) for w in windows(DAYS, train_days=4, test_days=2)]
    d = DAYS
    assert spans == [(d[0], d[3], d[4], d[5]), (d[2], d[5], d[6], d[7]), (d[4], d[7], d[8], d[9])]


def test_a_short_last_test_window_is_kept():
    last = windows(DAYS[:9], train_days=4, test_days=2)[-1]
    assert last.test == (DAYS[8],)


def test_test_days_never_overlap_and_always_follow_their_training_days():
    seen: set[date] = set()
    for window in windows(DAYS, train_days=3, test_days=2):
        assert max(window.train) < min(window.test)
        assert not seen & set(window.test)
        seen |= set(window.test)


@pytest.mark.parametrize(("train", "test"), [(0, 2), (4, 0)])
def test_window_lengths_must_be_positive(train, test):
    with pytest.raises(ValueError):
        windows(DAYS, train_days=train, test_days=test)


# -- choosing on training days only -----------------------------------------------------

TRADING_DAYS = [date(2026, 1, 5) + timedelta(days=n) for n in range(12) if (date(2026, 1, 5) + timedelta(days=n)).weekday() < 5]


def one_bar_per_day(days=TRADING_DAYS):
    return [make_bar("09:30", 100, 101, 99, 100, day=day) for day in days]


class FakeBacktest:
    """CAUTIOUS wins every training window and BOLD every test window, so a walk-forward that
    peeked at test results would pick BOLD."""

    def __init__(self, train_trades=30):
        self.calls: list[tuple[OrbConfig, tuple[date, ...]]] = []
        self.train_trades = train_trades
        self.test_windows: set[tuple[date, ...]] = set()  # later training windows reuse test days

    def __call__(self, settings, bars, warmup=()):
        days = tuple(sorted({trading_day(bar.ts) for bar in bars}))
        self.calls.append((settings.orb, days))
        good = (settings.orb == BOLD) == (days in self.test_windows)
        report = replace(summarize([], 25_000), trades=self.train_trades, profit_factor=2.0 if good else 0.8)
        return BacktestResult(report, Counter())


def run_fake(fake, **kwargs):
    for window in windows(TRADING_DAYS, train_days=4, test_days=2):
        fake.test_windows.add(window.test)
    return walk_forward(Settings(), one_bar_per_day(), [CAUTIOUS, BOLD], train_days=4, test_days=2, backtest=fake, **kwargs)


def test_settings_are_chosen_on_training_results_only():
    result = run_fake(FakeBacktest())
    assert [w.chosen for w in result.windows] == [CAUTIOUS] * len(result.windows)


def test_each_run_sees_only_its_own_days():
    fake = FakeBacktest()
    result = run_fake(fake)
    expected = []
    for w in result.windows:
        expected += [(CAUTIOUS, w.window.train), (BOLD, w.window.train), (CAUTIOUS, w.window.test)]
    assert fake.calls == expected


def test_progress_reports_each_window_as_it_finishes():
    lines: list[str] = []
    result = run_fake(FakeBacktest(), progress=lines.append)
    total = len(result.windows)
    assert total > 1 and len(lines) == total
    report_lines = format_walk_forward(result).splitlines()
    for number, (line, window) in enumerate(zip(lines, result.windows), start=1):
        assert line.startswith(f"window {number}/{total}  train {window.window.train[0]}..")
        assert line.removeprefix(f"window {number}/{total}  ") in report_lines  # same line as the final report


def test_a_window_with_too_few_training_trades_is_not_traded():
    result = run_fake(FakeBacktest(train_trades=5), min_train_trades=20)
    assert all(w.chosen is None and w.test is None for w in result.windows)
    assert result.report.trades == 0


# -- grid ------------------------------------------------------------------------------


def test_grid_is_the_product_of_every_spec_on_top_of_the_base():
    grid = parse_grid(["range_minutes=5,15", "reward_risk=2,3.5"], OrbConfig(min_range_pct=0.3))
    assert [(g.range_minutes, g.reward_risk, g.min_range_pct) for g in grid] == [
        (5, 2.0, 0.3), (5, 3.5, 0.3), (15, 2.0, 0.3), (15, 3.5, 0.3),
    ]


def test_no_grid_means_the_configured_settings():
    assert parse_grid([], OrbConfig(range_minutes=30)) == [OrbConfig(range_minutes=30)]


@pytest.mark.parametrize(
    ("spec", "message"),
    [
        ("range_minute=5", "unknown keys"),  # typo
        ("range_minutes=1.5", "expected int"),
        ("range_minutes=0", "range_minutes"),  # OrbConfig's own range check
        ("reward_risk=two", "reward_risk"),
        ("reward_risk", "NAME=V1,V2"),
        ("reward_risk=2,2", "repeated"),
    ],
)
def test_bad_grid_specs_are_errors(spec, message):
    with pytest.raises(ValueError, match=message):
        parse_grid([spec], OrbConfig())


def test_a_field_given_twice_is_an_error():
    with pytest.raises(ValueError, match="more than once"):
        parse_grid(["reward_risk=2", "reward_risk=3"], OrbConfig())


# -- end to end ------------------------------------------------------------------------


def test_random_walk_never_gets_a_go_out_of_sample():
    bars = list(synthetic_bars(["AAA", "BBB"], 80, seed=3))
    grid = parse_grid(["reward_risk=1.5,3"], OrbConfig())
    result = walk_forward(Settings(), bars, grid, train_days=40, test_days=20, min_train_trades=5)
    assert len(result.windows) == 2
    traded = [w for w in result.windows if w.test is not None]
    assert result.report.trades == sum(w.test.trades for w in traded)
    assert not result.verdict.startswith("GO")


def test_cli_prints_each_window_and_the_out_of_sample_verdict(tmp_path, capsys):
    csv = tmp_path / "bars.csv"
    save_csv(synthetic_bars(["AAA"], 60, seed=5), csv)
    main(["walkforward", str(csv), "--train-days", "40", "--test-days", "20", "--min-train-trades", "1",
          "--grid", "reward_risk=1.5,3"])
    captured = capsys.readouterr()
    assert "train 2026-01-05..2026-03-03" in captured.out
    assert "OUT-OF-SAMPLE" in captured.out and "Verdict" in captured.out
    assert "window 1/1  train 2026-01-05..2026-03-03" in captured.err  # progress on stderr, not in the report
    assert "window 1/" not in captured.out


# -- warm-up: a fresh strategy per run still starts with full lookbacks ------------------


def _lookback_market():
    """30 sessions of AAA/BBB/CCC. Each symbol has a heavy, rising morning every 4th day
    (4x its usual trade count, above VWAP: Strategy A buys it) and flat ones otherwise. A
    needs 20 sessions of trade-count history, so nothing can trade before session 21."""
    from test_participation_momentum import morning, trading_days

    days, bars = trading_days(date(2026, 1, 5), 30), []
    for k, day in enumerate(days):
        for i, symbol in enumerate(("AAA", "BBB", "CCC")):
            heavy = (k + i) % 4 == 0
            end = 101.0 if heavy else 100.0
            bars += morning(symbol, day, end=end, trades=40 if heavy else 10)
            bars += [make_bar(at, end, end, end, end, day=day, symbol=symbol) for at in ("10:00", "15:55", "15:59")]
    return days, sorted(bars, key=lambda b: (b.ts, b.symbol))


def test_warmed_test_spans_trade_exactly_like_one_continuous_replay():
    from test_participation_momentum import CONFIG

    from daytrader.config import load_settings
    from daytrader.runner import run_backtest

    settings = load_settings(CONFIG)
    days, bars = _lookback_market()
    spans = windows(days, train_days=5, test_days=5)
    tested = {day for w in spans for day in w.test}
    continuous = [(t.symbol, t.opened_at) for t in run_backtest(settings, bars).trades if trading_day(t.opened_at) in tested]
    assert len(continuous) >= 5  # sessions 21-30 trade

    def walk(**kwargs):
        result = walk_forward(settings, bars, [settings.active_config], train_days=5, test_days=5, min_train_trades=0, **kwargs)
        return [(t.symbol, t.opened_at) for t in result.trades]

    assert walk() == continuous
    assert walk(warmup_days=0) == []  # the bug: each 5-day run starts with empty baselines


def test_default_warmup_covers_s3s_monthly_freeze_and_20_session_scores():
    """The reviewer's case: S3 freezes its universe on a month's first session from the 20
    sessions before it. Unwarmed 10-day test runs never trade; warmed ones match one replay."""
    from test_slot_momentum import CONFIG, RETURNS, history, trading_days as slot_days

    from daytrader.config import load_settings
    from daytrader.runner import run_backtest

    settings = load_settings(CONFIG)
    days = slot_days(date(2026, 1, 2), date(2026, 3, 31))
    bars = sorted(history(RETURNS, days=days), key=lambda b: (b.ts, b.symbol))
    tested = {day for w in windows(days, train_days=10, test_days=10) for day in w.test}
    continuous = [(t.symbol, t.opened_at) for t in run_backtest(settings, bars).trades if trading_day(t.opened_at) in tested]
    assert len(continuous) > 50  # AAA and BBB every session from Feb 2

    def walk(**kwargs):
        result = walk_forward(settings, bars, [settings.active_config], train_days=10, test_days=10, min_train_trades=0, **kwargs)
        return [(t.symbol, t.opened_at) for t in result.trades]

    assert walk() == continuous
    assert walk(warmup_days=0) == []
