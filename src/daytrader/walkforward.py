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
"""

from __future__ import annotations

import itertools
import tomllib
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, fields, replace
from datetime import date
from functools import partial

from daytrader.config import Settings, override
from daytrader.journal import Journal
from daytrader.market import trading_day
from daytrader.metrics import Report, format_report, summarize, verdict
from daytrader.models import Bar
from daytrader.runner import BacktestResult, run_backtest
from daytrader.strategies.orb import OrbConfig

Backtest = Callable[[Settings, list[Bar]], BacktestResult]


@dataclass(frozen=True, slots=True)
class Window:
    train: tuple[date, ...]
    test: tuple[date, ...]


@dataclass(frozen=True, slots=True)
class WindowResult:
    window: Window
    chosen: OrbConfig | None  # None: no grid point had enough training trades, so no trading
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
    bars: Sequence[Bar],
    grid: Sequence[OrbConfig],
    *,
    train_days: int,
    test_days: int,
    min_train_trades: int = 20,
    backtest: Backtest | None = None,
) -> WalkForwardResult:
    """``backtest`` replaces EVERY run, train and test (tests inject fakes). By default,
    train runs are fresh backtests and test runs continue one shared account."""
    by_day: dict[date, list[Bar]] = defaultdict(list)
    for bar in bars:
        by_day[trading_day(bar.ts)].append(bar)

    with Journal(mode="backtest") as account:
        train_backtest = backtest or run_backtest
        test_backtest = backtest or partial(run_backtest, account=account)

        def run(orb: OrbConfig, days: tuple[date, ...], run_one: Backtest) -> BacktestResult:
            return run_one(replace(settings, orb=orb), [bar for day in days for bar in by_day[day]])

        results, test_trades, unresolved, late = [], [], 0, 0
        for window in windows(sorted(by_day), train_days=train_days, test_days=test_days):
            scored = [(run(orb, window.train, train_backtest).report, orb) for orb in grid]
            eligible = [(r, orb) for r, orb in scored if r.trades >= min_train_trades and not _incomplete(r)]
            if not eligible:
                results.append(WindowResult(window, None, None, None))
                continue
            train, chosen = max(eligible, key=lambda pair: (pair[0].profit_factor, pair[0].net_pnl))  # ties: grid order
            test = run(chosen, window.test, test_backtest)
            test_trades += test.trades
            unresolved, late = unresolved + test.report.unresolved, late + test.report.late_held_bars
            results.append(WindowResult(window, chosen, train, test.report))

    report = summarize(test_trades, settings.paper.starting_cash, unresolved=unresolved, late_held_bars=late)
    return WalkForwardResult(tuple(results), report, _varied(grid), min_train_trades)


def parse_grid(specs: Sequence[str], base: OrbConfig) -> list[OrbConfig]:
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
    for w in result.windows:
        span = f"train {w.window.train[0]}..{w.window.train[-1]}  test {w.window.test[0]}..{w.window.test[-1]}"
        if w.chosen is None:
            lines.append(f"{span}  skipped: no setting had {result.min_train_trades}+ training trades")
            continue
        lines.append(
            f"{span}  {_describe(w.chosen, result.varied)}  "
            f"train PF {w.train.profit_factor:.2f} (n={w.train.trades})  "
            f"test PF {w.test.profit_factor:.2f} (n={w.test.trades}) ${w.test.net_pnl:+,.2f}"
        )
    lines += ["", "OUT-OF-SAMPLE (test spans only; the number to trust)", format_report(result.report)]
    return "\n".join(lines)


def _number(name: str, text: str) -> object:
    try:
        return tomllib.loads(f"v = {text.strip()}")["v"]
    except tomllib.TOMLDecodeError:
        raise ValueError(f"--grid {name}: {text.strip()!r} is not a number") from None


def _incomplete(report: Report) -> bool:
    return bool(report.unresolved or report.late_held_bars)


def _varied(grid: Sequence[OrbConfig]) -> tuple[str, ...]:
    return tuple(f.name for f in fields(OrbConfig) if len({getattr(g, f.name) for g in grid}) > 1)


def _describe(orb: OrbConfig, varied: tuple[str, ...]) -> str:
    return " ".join(f"{name}={getattr(orb, name)}" for name in varied) or "configured settings"
