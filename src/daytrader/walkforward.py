"""Walk-forward testing: pick strategy settings on past days, judge them on unseen days.

Tuning a plain backtest until it looks good fits the settings to that same data, so its
numbers flatter the strategy. Walk-forward splits the trading days into rolling windows. In
each one, every grid point is backtested on the TRAIN days, the best one (highest profit
factor with at least ``min_train_trades`` trades) runs once on the TEST days that follow,
and only those test-day trades count toward the verdict.

Only strategy settings are tuned; risk limits are not a source of edge. Each TRAIN run
starts from the configured starting cash. The TEST spans are traded as ONE account, in
order: cash, the PDT and per-day entry history and each day's loss baseline carry from one
test span into the next, so the out-of-sample record is a path one real account could have
taken. (Positions don't carry: every day ends flat. A position left unresolved at the end
of a span is exited at the next span's first bar and still flags the report INCOMPLETE.)
Train spans may reuse earlier test days; test spans never overlap.

Each run reads only its own days from ``bars``. With a ``BarStore`` that's a fresh read
from disk per run, so the history is never held in memory.
"""

from __future__ import annotations

import itertools
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, fields
from datetime import date
from functools import partial

from daytrader.config import Settings, override, toml_value
from daytrader.feeds.store import BarSource, MemoryBars
from daytrader.journal import Journal
from daytrader.metrics import Report, format_report, summarize, verdict
from daytrader.models import Bar
from daytrader.runner import BacktestResult, run_backtest

Backtest = Callable[[Settings, Iterable[Bar]], BacktestResult]


@dataclass(frozen=True, slots=True)
class Window:
    train: tuple[date, ...]
    test: tuple[date, ...]


@dataclass(frozen=True, slots=True)
class WindowResult:
    window: Window
    chosen: object | None  # the active strategy's config; None: no grid point had enough training trades, so no trading
    train: Report | None
    test: Report | None


@dataclass(frozen=True, slots=True)
class WalkForwardResult:
    windows: tuple[WindowResult, ...]
    report: Report  # test-day trades only
    varied: tuple[str, ...]  # grid fields that take more than one value
    min_train_trades: int

    @property
    def verdict(self) -> str:
        return verdict(self.report)


def windows(days: Sequence[date], *, train_days: int, test_days: int) -> list[Window]:
    """Rolling windows over sorted ``days``. Each test span follows its train span, and the
    next window starts ``test_days`` later. A short final test span is kept."""
    if train_days < 1 or test_days < 1:
        raise ValueError(f"train_days and test_days must be >= 1, got {train_days} and {test_days}")
    return [
        Window(tuple(days[start - train_days : start]), tuple(days[start : start + test_days]))
        for start in range(train_days, len(days), test_days)
    ]


def walk_forward(
    settings: Settings,
    bars: Iterable[Bar] | BarSource,
    grid: Sequence[object],
    *,
    train_days: int,
    test_days: int,
    min_train_trades: int = 20,
    backtest: Backtest | None = None,
    progress: Callable[[str], None] | None = None,
) -> WalkForwardResult:
    """``bars``: a ``BarSource`` (read per run) or plain bars (held in memory).
    ``backtest`` replaces EVERY run, train and test (tests inject fakes). By default,
    train runs are fresh backtests and test runs continue one shared account.
    ``progress`` gets one line per finished window ("window 3/18 ...")."""
    source = bars if isinstance(bars, BarSource) else MemoryBars(bars)
    varied = _varied(grid)

    with Journal(mode="backtest") as account:
        train_backtest = backtest or run_backtest
        test_backtest = backtest or partial(run_backtest, account=account)

        def run(config: object, days: tuple[date, ...], run_one: Backtest) -> BacktestResult:
            # window days are a contiguous run of the source's days, so first..last is exactly them
            return run_one(settings.with_active_config(config), source.bars(days[0], days[-1]))

        results, test_trades, unresolved, late = [], [], 0, 0
        spans = windows(source.days(), train_days=train_days, test_days=test_days)
        for number, window in enumerate(spans, start=1):
            scored = [(run(config, window.train, train_backtest).report, config) for config in grid]
            eligible = [(r, config) for r, config in scored if r.trades >= min_train_trades and not _incomplete(r)]
            if eligible:
                train, chosen = max(eligible, key=lambda pair: (pair[0].profit_factor, pair[0].net_pnl))  # ties: grid order
                test = run(chosen, window.test, test_backtest)
                test_trades += test.trades
                unresolved, late = unresolved + test.report.unresolved, late + test.report.late_held_bars
                result = WindowResult(window, chosen, train, test.report)
            else:
                result = WindowResult(window, None, None, None)
            results.append(result)
            if progress is not None:
                progress(f"window {number}/{len(spans)}  {_window_line(result, varied, min_train_trades)}")

    report = summarize(test_trades, settings.paper.starting_cash, unresolved=unresolved, late_held_bars=late)
    return WalkForwardResult(tuple(results), report, varied, min_train_trades)


def parse_grid[T](specs: Sequence[str], base: T) -> list[T]:
    """``["range_minutes=5,15", "reward_risk=2,3"]`` -> every combination on top of
    ``base``, checked like the TOML config. No specs -> just ``base``."""
    axes: dict[str, list[object]] = {}
    for spec in specs:
        name, sep, values = spec.partition("=")
        name = name.strip()
        if not sep or not name or not values.strip():
            raise ValueError(f"--grid {spec!r}: expected NAME=V1,V2,...")
        if name in axes:
            raise ValueError(f"--grid {name} given more than once")
        parsed = [_number(name, text) for text in values.split(",")]
        if len(set(parsed)) != len(parsed):
            raise ValueError(f"--grid {name}: repeated value in {values!r}")
        axes[name] = parsed
    return [override(base, dict(zip(axes, combo))) for combo in itertools.product(*axes.values())]


def format_walk_forward(result: WalkForwardResult) -> str:
    lines = ["Walk-forward: settings picked on each TRAIN span, then traded once on the TEST span after it.", ""]
    lines += [_window_line(w, result.varied, result.min_train_trades) for w in result.windows]
    lines += ["", "OUT-OF-SAMPLE (test spans only; the number to trust)", format_report(result.report)]
    return "\n".join(lines)


def _window_line(w: WindowResult, varied: tuple[str, ...], min_train_trades: int) -> str:
    span = f"train {w.window.train[0]}..{w.window.train[-1]}  test {w.window.test[0]}..{w.window.test[-1]}"
    if w.chosen is None:
        return f"{span}  skipped: no setting had {min_train_trades}+ training trades"
    return (
        f"{span}  {_describe(w.chosen, varied)}  "
        f"train PF {w.train.profit_factor:.2f} (n={w.train.trades})  "
        f"test PF {w.test.profit_factor:.2f} (n={w.test.trades}) ${w.test.net_pnl:+,.2f}"
    )


def _number(name: str, text: str) -> object:
    try:
        return toml_value(text)
    except ValueError:
        raise ValueError(f"--grid {name}: {text.strip()!r} is not a number") from None


def _incomplete(report: Report) -> bool:
    return bool(report.unresolved or report.late_held_bars)


def _varied(grid: Sequence[object]) -> tuple[str, ...]:
    return tuple(f.name for f in fields(grid[0]) if len({getattr(g, f.name) for g in grid}) > 1)


def _describe(config: object, varied: tuple[str, ...]) -> str:
    return " ".join(f"{name}={getattr(config, name)}" for name in varied) or "configured settings"
