"""Command line: backtest, demo, walkforward, fetch (Alpaca history), daily (multi-day
holding strategies), paper (Alpaca live bars) and mcp (control a running paper session
from an AI assistant)."""

from __future__ import annotations

import argparse
import asyncio
import csv
import logging
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, time, timedelta
from functools import partial
from pathlib import Path
from time import monotonic, sleep
from typing import TextIO

from daytrader.config import Settings, apply_overrides, load_dotenv, load_settings, override, toml_value
from daytrader.control import SESSION_BUSY_TIMEOUT, Inbox
from daytrader.feeds import BarSource, BarStore, MemoryBars, is_store, iter_csv, load_csv, save_csv, synthetic_bars
from daytrader.journal import MEMORY, Journal
from daytrader.market import ET, is_trading_day
from daytrader.metrics import format_report
from daytrader.paired import compare, format_paired
from daytrader.runner import BacktestResult, build_engine, run_backtest, run_live
from daytrader.strategies import benchmark_switch
from daytrader.walkforward import WARMUP_DAYS, format_walk_forward, parse_grid, walk_forward

PAPER_JOURNAL = Path("data/paper.db")
ALPACA_JOURNAL = Path("data/alpaca_paper.db")
WARMUP_DIR = Path("data/warmup")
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
    start, end = args.start, args.end
    if start and end and end < start:
        raise SystemExit("--end is before --start")
    with _bar_source(args.data) as source:
        days = [d for d in source.days() if (start is None or d >= start) and (end is None or d <= end)]
        if not days:
            raise SystemExit(f"no trading days in {args.data} between --start and --end")

        def warmup():  # every earlier day in the file, orders off: lookbacks start full on --start
            return source.bars(None, start - timedelta(days=1)) if start else ()

        rule = _print_backtest(settings, source.bars(start, end), args.journal, warmup=warmup())
        if control is None:
            return
        name, control_settings = control
        other = run_backtest(control_settings, source.bars(start, end), warmup=warmup())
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


def _print_backtest(settings: Settings, bars, journal: str | None, *, warmup=()) -> BacktestResult:
    result = run_backtest(settings, bars, journal or MEMORY, warmup=warmup)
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
    rule_strategy = daily.build(args.strategy, config)
    run = partial(daily.simulate, starting_cash=settings.paper.starting_cash, slippage_bps=settings.paper.slippage_bps,
                  start=args.start, end=args.end)
    rule = run(rule_strategy, iter_csv(args.data))  # streamed: a universe file can be too big for memory
    control = run(daily.build(args.strategy, replace(config, benchmark=True)), iter_csv(args.data))
    if not rule.days:
        raise SystemExit(f"no bars in {args.data}" + (" in the --start/--end range" if args.start or args.end else ""))
    print(f"{args.strategy} {rule.days[0]} .. {rule.days[-1]}, {len(rule.days)} days, "
          f"slippage {settings.paper.slippage_bps:g} bps per side, starting cash ${settings.paper.starting_cash:,.0f}")
    if getattr(config, "universe_size", 0):
        print(_universe_check(rule_strategy, config.universe_size, daily.load_meta(args.data)))
    if getattr(config, "vol_managed", False) and (scales := [w for _, w in rule_strategy.scales]):
        print(f"Vol managed     picks held at {sum(scales) / len(scales):.0%} of equity on average "
              f"(min {min(scales):.0%}, max {max(scales):.0%}) over {len(scales)} month ends, the rest in cash")
        if fallbacks := rule_strategy.vol_fallbacks:
            print(f"                {len(fallbacks)} month end(s) without a full volatility sample (first {fallbacks[0]}) "
                  "kept the previous scale (none at first: cash); those months are NOT risk-matched")
    if missing := getattr(rule_strategy, "missing", None):
        print(f"WARNING Inputs: {len(missing)} day(s) without a usable {config.symbol} average (first {missing[0]}); "
              "the position was held, not decided")
    print(daily.format_stats("Rule", rule))
    print(daily.format_stats("Benchmark", control))
    for name, result in (("Rule", rule), ("Benchmark", control)):
        if result.unfilled or result.stale:
            print(f"WARNING {name}: never executed {list(result.unfilled)}; held at an old close "
                  f"{[f'{s} ({d})' for s, d in result.stale]}: the result is incomplete")
    print()
    print(daily.compare_daily(rule, control))


def _universe_check(strategy, size: int, meta: dict | None) -> str:
    """Was the file's pre-filter loose enough? Every investable month end's Nth-ranked stock
    must have been liquid enough to survive it, or stocks that belonged in the universe are
    missing. A month with fewer than N members certifies nothing: the filter may be why."""
    cutoffs, underfilled = strategy.cutoffs, strategy.underfilled
    if not cutoffs:
        return f"Universe        WARNING: never {size} liquid stocks on a month end; every month used all of them"
    day, lowest = min(cutoffs, key=lambda c: c[1])
    line = f"Universe        top {size} by 63-day median dollar volume, {len(cutoffs)} month ends; lowest cut-off ${lowest / 1e6:,.1f}M ({day})"
    floor = (meta or {}).get("min_dollar_volume")
    warnings = []
    if floor is None:
        warnings.append("not a `daytrader universe` file: the stocks in it were chosen some other way (hindsight?)")
    elif lowest < floor:
        warnings.append(f"below the file's ${floor / 1e6:,.1f}M pre-filter: stocks that belonged in the universe may "
                        "be missing. Rebuild with a lower --min-dollar-volume")
    if underfilled:
        warnings.append(f"{len(underfilled)} investable month end(s) had fewer than {size} eligible stocks (first "
                        f"{underfilled[0]}): the cut-off check can't speak for them")
    if meta is not None and not meta.get("raw_close"):
        warnings.append("no as-traded closes in the file: the price floor used split-adjusted prices. Rebuild it")
    if not warnings:
        return line + f", above the file's ${floor / 1e6:,.1f}M pre-filter"
    return line + "".join(f"\n                WARNING: {w}" for w in warnings)


def _universe(args: argparse.Namespace, settings: Settings) -> None:
    from daytrader.daily.universe import build_universe, stock_assets
    from daytrader.feeds import alpaca

    credentials = alpaca.Credentials.from_env()
    decisions = stock_assets(alpaca.fetch_assets(credentials, **({"url": args.assets_url} if args.assets_url else {})))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.with_suffix(".assets.csv").open("w", newline="") as handle:  # every filter decision, for review
        writer = csv.writer(handle)
        writer.writerow(("symbol", "name", "exchange", "status", "excluded", "listings"))
        writer.writerows((d.symbol, d.name, d.exchange, d.status, d.reason, d.listings) for d in decisions)
    symbols = [d.symbol for d in decisions if d.kept]
    print(f"{len(decisions)} assets, {len(symbols)} look like stocks "
          f"({sum(d.status != 'active' for d in decisions if d.kept)} delisted); decisions in {args.out.with_suffix('.assets.csv')}")
    if reused := sum(d.listings > 1 for d in decisions if d.kept):
        print(f"{reused} kept ticker(s) have more than one Alpaca listing (reused tickers): see the listings column")

    def fetcher(adjustment: str):
        fetch = partial(
            alpaca.fetch_bars, credentials,
            start=datetime.combine(args.start, time(0), ET),
            end=datetime.combine(args.end + timedelta(days=1), time(0), ET),
            feed=args.feed, adjustment=adjustment, timeframe="1Day",
        )

        def fetch_batch(batch: list[str], on_bad_bar) -> list:
            for attempt in range(6):  # rate limits and server hiccups over thousands of requests
                try:
                    return fetch(batch, on_bad_bar=on_bad_bar)
                except (alpaca.AlpacaError, OSError) as exc:
                    if attempt == 5 or (isinstance(exc, alpaca.AlpacaError) and not _transient(exc)):
                        raise
                    log.warning("batch failed (%s), retrying in 60s", exc)
                    sleep(60)
            raise AssertionError("unreachable")

        return fetch_batch

    meta = {"start": args.start, "end": args.end, "feed": args.feed, "adjustment": args.adjustment}
    raw = None if args.adjustment == "raw" else fetcher("raw")  # as-traded closes for the price floor
    summary = build_universe(fetcher(args.adjustment), symbols, args.out, min_dollar_volume=args.min_dollar_volume,
                             meta=meta, fetch_raw=raw, batch_size=args.batch_size,
                             progress=lambda line: print(line, flush=True))
    print(f"{summary['symbols_kept']} of {summary['symbols_with_bars']} stocks with bars kept, "
          f"{summary['bars']} bars in {args.out}; {len(summary['bad_bars'])} bad bars skipped")


def _transient(exc: Exception) -> bool:
    return any(f"returned {code}" in str(exc) for code in (429, 500, 502, 503, 504))


def _paper(args: argparse.Namespace, settings: Settings) -> None:
    from daytrader.feeds import alpaca

    credentials, symbols = alpaca.Credentials.from_env(), _symbols(args.symbols)
    stop_at = None
    if args.stop_after is not None:
        if args.feed != "test" and not is_trading_day(_today()):
            print(f"{_today()} is not a trading day: nothing to do")
            return
        stop_at = datetime.combine(_today(), args.stop_after, ET)
    if args.feed == "iex":
        log.warning("feed iex: volume is IEX's share of the tape, a few percent of the SIP volume every backtest "
                    "used. Volume and dollar-volume rules (rvol_orb, ...) won't see the signals they were "
                    "tested on; --feed sip (Alpaca's paid live data) trades what was tested")
    feed = alpaca.BarStream(credentials, symbols, feed=args.feed)
    asyncio.run(feed.check())  # a plan or key problem fails here, not after the warm-up
    journal_path = Path(args.journal) if args.journal else ALPACA_JOURNAL if args.broker == "alpaca" else PAPER_JOURNAL
    mode = "alpaca-paper" if args.broker == "alpaca" else "paper"  # a journal never mixes simulated and Alpaca fills
    with Journal(journal_path, mode=mode) as journal, Inbox(journal_path, busy_timeout=SESSION_BUSY_TIMEOUT) as inbox:
        engine = build_engine(settings, journal, resume=True, broker=_alpaca_broker(credentials, symbols, journal)
                              if args.broker == "alpaca" else None)
        if args.warmup_days and args.feed != "test":  # FAKEPACA has no history
            _warm_paper(engine, credentials, symbols, args)
        log.info("paper trading %s; Ctrl-C to stop", args.symbols)
        try:
            asyncio.run(run_live(engine, feed, inbox=inbox, stop_at=stop_at))
        except KeyboardInterrupt:
            pass
        session_pnl = sum(trade.pnl for trade in engine.trades)
        print(f"\nsession: {len(engine.trades)} closed trades, closed P&L ${session_pnl:+,.2f}, journal {journal_path}")
        if engine.unresolved and args.broker == "alpaca":
            print(f"OPEN AT ALPACA: {', '.join(engine.unresolved)}; their stop and target orders keep working "
                  "until 16:00 ET. Restart the session to manage them (and to exit them at 15:55)")
        elif engine.unresolved:
            print(f"UNRESOLVED: {', '.join(engine.unresolved)} still open with no bar to exit on; "
                  "saved in the journal, exits on its first bar when you restart")


def _alpaca_broker(credentials, symbols: list[str], journal: Journal):
    """Real orders on Alpaca's paper account: checks the account first (refuses one that
    can't trade or already holds this session's symbols, cancels leftover entries)."""
    from daytrader.brokers.alpaca import AlpacaBroker, AlpacaTrading, check_account

    api = AlpacaTrading(credentials)
    for warning in check_account(api, symbols, journal.open_positions()):
        log.warning("Alpaca: %s", warning)
    log.info("orders go to Alpaca's PAPER account (%s); fills are Alpaca's", "paper-api.alpaca.markets")
    return lambda cash, positions: AlpacaBroker(api, starting_cash=cash, positions=positions)


def _mcp(args: argparse.Namespace, settings: Settings) -> None:
    from daytrader.mcp_server import serve

    serve(Path(args.journal) if args.journal else PAPER_JOURNAL)


def _warm_paper(engine, credentials, symbols: list[str], args: argparse.Namespace) -> None:
    """The sessions before today from the same feed, so lookbacks are full on the first
    live minute (rvol_orb needs 20 sessions). Cached in WARMUP_DIR for same-day restarts."""
    from daytrader.feeds import alpaca
    from daytrader.feeds.warmup import replay, warmup_store

    def fetch(batch: list[str], start: datetime, end: datetime) -> list:
        return alpaca.fetch_bars(credentials, batch, start, end, feed=args.feed, adjustment="split")

    started = monotonic()
    with warmup_store(fetch, symbols, today=_today(), sessions=args.warmup_days, feed=args.feed, adjustment="split",
                      directory=WARMUP_DIR, progress=log.info) as store:
        engine.warm_up(replay(store, symbols))  # not every symbol an earlier run cached
        log.info("warm-up: %d sessions in %.0fs; start before 09:30 so the opening bars are seen live",
                 len(store.days()), monotonic() - started)


def _today():
    return datetime.now(ET).date()


def _symbols(text: str) -> list[str]:
    return [symbol.strip().upper() for symbol in text.split(",") if symbol.strip()]


def _hhmm(text: str):
    return datetime.strptime(text, "%H:%M").time()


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
    backtest.add_argument("--start", type=_date, help="first traded day; earlier days in the file only warm the strategy")
    backtest.add_argument("--end", type=_date, help="last traded day, inclusive")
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
    daily_cmd.add_argument("--start", type=_date, help="first day of the account (earlier days only warm the strategy)")
    daily_cmd.add_argument("--end", type=_date, help="last day, inclusive")
    daily_cmd.set_defaults(handler=_daily)

    universe = commands.add_parser(
        "universe", help="daily bars for every US stock Alpaca lists (delisted too), kept if ever liquid, for daily"
    )
    universe.add_argument("--start", type=_date, required=True, help="YYYY-MM-DD")
    universe.add_argument("--end", type=_date, required=True, help="YYYY-MM-DD, inclusive")
    universe.add_argument("--out", type=Path, default=Path("data/universe.csv"), help="day-ordered CSV (+ .json, .assets.csv)")
    universe.add_argument(
        "--min-dollar-volume", type=float, default=50_000_000.0,
        help="keep a stock if its 63-session median dollar volume ever reached this (default $50M)",
    )
    universe.add_argument("--batch-size", type=int, default=100, help="symbols per request batch (default 100)")
    universe.add_argument("--feed", choices=["sip", "iex"], default="sip")
    universe.add_argument("--adjustment", choices=["raw", "split", "dividend", "all"], default="all")
    universe.add_argument("--assets-url", help="Alpaca asset list URL (default paper-api; live keys need api.alpaca.markets)")
    universe.set_defaults(handler=_universe)

    paper = commands.add_parser("paper", help="paper trade live Alpaca minute bars with the built-in paper broker")
    paper.add_argument("--symbols", required=True)
    paper.add_argument("--feed", choices=["iex", "sip", "test"], default="iex", help="test = FAKEPACA, works 24/7")
    paper.add_argument(
        "--broker", choices=["sim", "alpaca"], default="sim",
        help=f"sim: the built-in simulated fills (journal {PAPER_JOURNAL}); alpaca: real orders on your Alpaca "
             f"PAPER account, filled by Alpaca (journal {ALPACA_JOURNAL})",
    )
    paper.add_argument(
        "--warmup-days", type=int, default=WARMUP_DAYS,
        help=f"sessions before today fetched (same feed) and shown to the strategy first, orders off "
             f"(default {WARMUP_DAYS}; 0 = none). Cached in {WARMUP_DIR} for restarts the same day",
    )
    paper.add_argument(
        "--stop-after", type=_hhmm, metavar="HH:MM",
        help="ET: end the session by itself once past this time with nothing open (e.g. 16:05); "
             "on a day the market is closed, exit at once",
    )
    paper.set_defaults(handler=_paper)
    return parser


if __name__ == "__main__":
    main()
