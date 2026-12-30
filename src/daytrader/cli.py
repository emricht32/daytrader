"""Command line: backtest, demo, walkforward, fetch (Alpaca history), daily (multi-day
holding strategies), paper (Alpaca live bars) and mcp (control a running paper session
from an AI assistant)."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, time, timedelta
from functools import partial
from pathlib import Path
from time import monotonic
from typing import TextIO

from daytrader.config import Settings, apply_overrides, load_dotenv, load_settings, override, toml_value
from daytrader.control import SESSION_BUSY_TIMEOUT, Inbox
from daytrader.feeds import BarSource, BarStore, MemoryBars, is_store, load_csv, save_csv, synthetic_bars
from daytrader.journal import MEMORY, Journal
from daytrader.market import ET
from daytrader.metrics import format_report
from daytrader.paired import compare, format_paired
from daytrader.runner import BacktestResult, build_engine, run_backtest, run_live
from daytrader.strategies import benchmark_switch
from daytrader.walkforward import WARMUP_DAYS, format_walk_forward, parse_grid, walk_forward

PAPER_JOURNAL = Path("data/paper.db")
DATA_HELP = "bars: a .csv (loaded into memory) or a .db bar store from fetch (streamed from disk)"
PAIRED_HELP = "also run the strategy's benchmark on the same days and compare daily net returns"
log = logging.getLogger(__name__)


def main(argv: list[str] | None = None) -> None:
    args = _parser().parse_args(argv)
    configure_logging(verbose=args.verbose, command=args.command)
    load_dotenv(Path(".env"))
    try:
        args.handler(args, apply_overrides(load_settings(args.config), args.set))
    except Exception as exc:  # AlpacaError, bad CSV, bad config: one clean line, not a traceback
        if args.verbose:
            raise
        raise SystemExit(f"error: {exc}") from None


def configure_logging(*, verbose: bool, command: str, stream: TextIO | None = None) -> None:
    """-v raises only OUR loggers to DEBUG. Third-party DEBUG output is never enabled: the
    websockets library logs raw frames, and the Alpaca auth frame carries the key and secret."""
    logging.basicConfig(
        level=logging.WARNING,
        format="%(asctime)s %(levelname)-7s %(message)s",
        datefmt="%H:%M:%S",
        stream=stream,
        force=True,
    )
    app_level = logging.DEBUG if verbose else logging.INFO if command == "paper" else logging.WARNING
    logging.getLogger("daytrader").setLevel(app_level)
    logging.getLogger("websockets").setLevel(logging.WARNING)


@contextmanager
def _bar_source(path: Path) -> Iterator[BarSource]:
    """A ``.db`` bar store is streamed from disk; a CSV is loaded into memory."""
    if is_store(path):
        with BarStore.open(path) as store:
            yield store
    else:
        yield MemoryBars(load_csv(path))


def _backtest(args: argparse.Namespace, settings: Settings) -> None:
    control = _control(args, settings)
    with _bar_source(args.data) as source:
        rule = _print_backtest(settings, source.bars(), args.journal)
        if control is None:
            return
        name, control_settings = control
        other = run_backtest(control_settings, source.bars())
        days = source.days()
    print(f"\n{name}")
    _print_result(other)
    incomplete = any(r.report.unresolved or r.report.late_held_bars for r in (rule, other))
    paired = compare(
        rule.trades, other.trades, days, settings.paper.starting_cash,
        incomplete=incomplete, halts=(len(rule.halt_days), len(other.halt_days)),
    )
    print()
    print(format_paired(paired, "Control" if args.against else "Benchmark"))


def _control(args: argparse.Namespace, settings: Settings) -> tuple[str, Settings] | None:
    """The second arm of a paired backtest: ``--against`` overrides (a direct ablation
    comparison, e.g. B size-rank vs B return-rank), else the declared benchmark."""
    if args.against:
        prefix = f"strategy.{settings.strategy}."
        if bad := [spec for spec in args.against if not spec.strip().startswith(prefix)]:
            raise SystemExit(f"--against {bad[0]!r}: only {prefix}KEY=V (same strategy, capital and risk limits)")
        control = apply_overrides(settings, args.against)
        if control == settings:
            raise SystemExit("--against: the control is identical to the rule")
        return f"CONTROL ({', '.join(spec.strip().removeprefix(prefix) for spec in args.against)})", control
    if not args.paired:
        return None
    switch = _benchmark(settings)
    control = settings.with_active_config(override(settings.active_config, dict([switch])))
    return f"BENCHMARK ({switch[0]}={_toml(switch[1])})", control


def _toml(value: object) -> str:
    return str(value).lower() if isinstance(value, bool) else str(value)


def _benchmark(settings: Settings) -> tuple[str, object]:
    """The active strategy's benchmark switch, refusing a config that already IS the benchmark."""
    switch = benchmark_switch(settings.active_config)
    if switch is None:
        raise SystemExit(f"--paired: strategy {settings.strategy!r} has no benchmark")
    if getattr(settings.active_config, switch[0]) == switch[1]:
        raise SystemExit(f"--paired: {switch[0]} is already {_toml(switch[1])}; drop that --set, --paired runs both arms")
    return switch


def _demo(args: argparse.Namespace, settings: Settings) -> None:
    _print_backtest(settings, synthetic_bars(_symbols(args.symbols), args.days, seed=args.seed), args.journal)


def _print_backtest(settings: Settings, bars, journal: str | None) -> BacktestResult:
    result = run_backtest(settings, bars, journal or MEMORY)
    _print_result(result)
    return result


def _print_result(result: BacktestResult) -> None:
    print(format_report(result.report, result.rejections))
    if result.halt_days:
        print(f"Loss-limit days {len(result.halt_days)} day(s) the daily loss limit tripped (open positions, if any, flattened)")
    if result.ignored_bars:
        print(f"Ignored bars    {result.ignored_bars} (duplicate or out of order)")
    if result.unresolved:
        print(f"UNRESOLVED      {', '.join(result.unresolved)} still open at end of data, excluded from P&L")


def _walkforward(args: argparse.Namespace, settings: Settings) -> None:

    started = monotonic()

    def progress(line: str) -> None:  # stderr, so stdout stays just the report
        print(f"[{(monotonic() - started) / 60:5.1f} min] {line}", file=sys.stderr, flush=True)

    with _bar_source(args.data) as source:
        result = walk_forward(
            settings, source, parse_grid(args.grid, settings.active_config),
            train_days=args.train_days, test_days=args.test_days, min_train_trades=args.min_train_trades,
            warmup_days=args.warmup_days, benchmark=_benchmark(settings) if args.paired else None, progress=progress,
        )
    print(format_walk_forward(result))


def _fetch(args: argparse.Namespace, settings: Settings) -> None:
    from daytrader.feeds import alpaca

    symbols = _symbols(args.symbols)
    fetch = partial(
        alpaca.fetch_bars, alpaca.Credentials.from_env(),
        start=datetime.combine(args.start, time(0), ET),
        end=datetime.combine(args.end + timedelta(days=1), time(0), ET),  # --end is inclusive
        feed=args.feed, adjustment=args.adjustment, timeframe=args.timeframe,
    )
    if args.timeframe != "1Min" and is_store(args.out):
        raise SystemExit("--timeframe 1Day: save to a .csv (a .db bar store holds minute bars only)")
    if not is_store(args.out):
        print(f"saved {save_csv(fetch(symbols), args.out)} bars to {args.out}")
        return
    with BarStore.create(args.out, feed=args.feed, adjustment=args.adjustment, start=args.start, end=args.end) as store:
        stored = store.symbols()
        for symbol in symbols:  # one symbol in memory at a time; each commits on its own
            if symbol in stored:
                print(f"{symbol}: already stored ({stored[symbol]} bars), skipped", flush=True)
                continue
            count = store.add(symbol, fetch([symbol]))
            print(f"{symbol}: {count} bars" + ("  WARNING: no data in range" if not count else ""), flush=True)
        print(f"{len(store.symbols())} symbols in {args.out}")


def _daily(args: argparse.Namespace, settings: Settings) -> None:
    from daytrader import daily

    config_cls, _ = daily.DAILY_STRATEGIES[args.strategy]
    params = {}
    for spec in args.param:
        key, sep, text = spec.partition("=")
        if not sep or key.strip() == "benchmark":
            raise SystemExit(f"--param {spec!r}: expected KEY=VALUE (the benchmark always runs alongside)")
        try:
            params[key.strip()] = toml_value(text)
        except ValueError:
            params[key.strip()] = text.strip()
    config = override(config_cls(), params)
    bars = load_csv(args.data)
    run = partial(daily.simulate, bars=bars, starting_cash=settings.paper.starting_cash,
                  slippage_bps=settings.paper.slippage_bps)
    rule = run(daily.build(args.strategy, config))
    control = run(daily.build(args.strategy, replace(config, benchmark=True)))
    if not rule.days:
        raise SystemExit(f"no bars in {args.data}")
    print(f"{args.strategy} {rule.days[0]} .. {rule.days[-1]}, {len(rule.days)} days, "
          f"slippage {settings.paper.slippage_bps:g} bps per side, starting cash ${settings.paper.starting_cash:,.0f}")
    print(daily.format_stats("Rule", rule))
    print(daily.format_stats("Benchmark", control))
    print()
    print(daily.compare_daily(rule, control))


def _paper(args: argparse.Namespace, settings: Settings) -> None:
    from daytrader.feeds.alpaca import BarStream, Credentials

    feed = BarStream(Credentials.from_env(), _symbols(args.symbols), feed=args.feed)
    journal_path = Path(args.journal) if args.journal else PAPER_JOURNAL
    with Journal(journal_path, mode="paper") as journal, Inbox(journal_path, busy_timeout=SESSION_BUSY_TIMEOUT) as inbox:
        engine = build_engine(settings, journal, resume=True)
        log.info("paper trading %s; Ctrl-C to stop", args.symbols)
        try:
            asyncio.run(run_live(engine, feed, inbox=inbox))
        except KeyboardInterrupt:
            pass
        session_pnl = sum(trade.pnl for trade in engine.trades)
        print(f"\nsession: {len(engine.trades)} closed trades, closed P&L ${session_pnl:+,.2f}, journal {journal_path}")
        if engine.unresolved:
            print(f"UNRESOLVED: {', '.join(engine.unresolved)} still open with no bar to exit on; "
                  "saved in the journal, exits on its first bar when you restart")


def _mcp(args: argparse.Namespace, settings: Settings) -> None:
    from daytrader.mcp_server import serve

    serve(Path(args.journal) if args.journal else PAPER_JOURNAL)


def _symbols(text: str) -> list[str]:
    return [symbol.strip().upper() for symbol in text.split(",") if symbol.strip()]


def _date(text: str):
    return datetime.strptime(text, "%Y-%m-%d").date()


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="daytrader", description="Rules-based day trading with a built-in paper broker.")
    parser.add_argument("--config", type=Path, help="TOML settings file (defaults are used if omitted)")
    parser.add_argument(
        "--set", action="append", default=[], metavar="SECTION.KEY=VALUE",
        help="override one setting after --config, repeatable, e.g. --set risk.flatten_at=15:59",
    )
    parser.add_argument("--journal", help=f"SQLite journal path (backtests: in-memory, paper: {PAPER_JOURNAL})")
    parser.add_argument("-v", "--verbose", action="store_true", help="log every bar and show full tracebacks")
    commands = parser.add_subparsers(dest="command", required=True)

    backtest = commands.add_parser("backtest", help="replay historical 1-minute bars from a CSV or a .db bar store")
    backtest.add_argument("data", type=Path, help=DATA_HELP)
    backtest.add_argument("--paired", action="store_true", help=PAIRED_HELP)
    backtest.add_argument(
        "--against", action="append", default=[], metavar="strategy.NAME.KEY=VALUE",
        help="paired run against this variant instead of the benchmark (repeatable), e.g. an ablation",
    )
    backtest.set_defaults(handler=_backtest)

    walkforward = commands.add_parser(
        "walkforward", help="tune strategy settings on past days, judge them on the unseen days after"
    )
    walkforward.add_argument("data", type=Path, help=DATA_HELP)
    walkforward.add_argument("--train-days", type=int, default=120, help="trading days to pick settings on (default 120)")
    walkforward.add_argument("--test-days", type=int, default=20, help="unseen trading days to trade them on (default 20)")
    walkforward.add_argument("--paired", action="store_true", help=PAIRED_HELP)
    walkforward.add_argument("--min-train-trades", type=int, default=20, help="ignore settings with fewer training trades")
    walkforward.add_argument(
        "--warmup-days", type=int, default=WARMUP_DAYS,
        help=f"trading days before each run the strategy sees with orders off, to fill its lookbacks (default {WARMUP_DAYS})",
    )
    walkforward.add_argument(
        "--grid", action="append", default=[], metavar="NAME=V1,V2",
        help="values to try for the active [strategy.<name>], repeatable, e.g. --grid range_minutes=5,15,30",
    )
    walkforward.set_defaults(handler=_walkforward)

    mcp = commands.add_parser("mcp", help="MCP server (stdio): status, pnl, pause, resume, flatten_all for a paper session")
    mcp.set_defaults(handler=_mcp)

    demo = commands.add_parser("demo", help="run on synthetic random-walk bars (should NOT be profitable)")
    demo.add_argument("--symbols", default="AAPL,MSFT,NVDA")
    demo.add_argument("--days", type=int, default=60)
    demo.add_argument("--seed", type=int, default=7)
    demo.set_defaults(handler=_demo)

    fetch = commands.add_parser("fetch", help="download Alpaca 1-minute bars to a CSV or a .db bar store")
    fetch.add_argument("--symbols", required=True)
    fetch.add_argument("--start", type=_date, required=True, help="YYYY-MM-DD")
    fetch.add_argument("--end", type=_date, required=True, help="YYYY-MM-DD, inclusive")
    fetch.add_argument(
        "--out", type=Path, default=Path("data/bars.csv"),
        help="a .csv (all symbols in memory, written at the end) or a .db bar store (one symbol at a time, "
             "committed as it finishes; rerun the same command to resume after a failure)",
    )
    fetch.add_argument("--feed", choices=["sip", "iex"], default="sip")
    fetch.add_argument(
        "--timeframe", choices=["1Min", "1Day"], default="1Min",
        help="1Min (default) for the intraday engine; 1Day (to a .csv) for the daily simulator",
    )
    fetch.add_argument(
        "--adjustment", choices=["raw", "split", "dividend", "all"], default="split",
        help="price adjustment; 'all' also removes dividend drops (needed by spy_momentum's prior close)",
    )
    fetch.set_defaults(handler=_fetch)

    daily_cmd = commands.add_parser(
        "daily", help="hold for days to months: simulate a daily strategy and its benchmark on daily bars"
    )
    daily_cmd.add_argument("data", type=Path, help="daily bars: a .csv from fetch --timeframe 1Day --adjustment all")
    daily_cmd.add_argument("--strategy", choices=["momentum", "trend"], required=True)
    daily_cmd.add_argument(
        "--param", action="append", default=[], metavar="KEY=VALUE",
        help="override one strategy setting, repeatable, e.g. --param top_n=20 (costs: --set paper.slippage_bps=1)",
    )
    daily_cmd.set_defaults(handler=_daily)

    paper = commands.add_parser("paper", help="paper trade live Alpaca minute bars with the built-in paper broker")
    paper.add_argument("--symbols", required=True)
    paper.add_argument("--feed", choices=["iex", "sip", "test"], default="iex", help="test = FAKEPACA, works 24/7")
    paper.set_defaults(handler=_paper)
    return parser


if __name__ == "__main__":
    main()
