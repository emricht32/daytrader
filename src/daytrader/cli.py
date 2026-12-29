"""Command line: ``daytrader backtest data.csv`` or ``daytrader demo``."""

from __future__ import annotations

import argparse
from pathlib import Path

from daytrader.backtest import run_backtest
from daytrader.config import load_settings
from daytrader.feeds import load_csv, synthetic_bars
from daytrader.journal import MEMORY
from daytrader.metrics import format_report


def main(argv: list[str] | None = None) -> None:
    args = _parser().parse_args(argv)
    settings = load_settings(args.config)
    if args.command == "backtest":
        bars = load_csv(args.csv)
    else:
        bars = synthetic_bars([s.strip().upper() for s in args.symbols.split(",")], args.days, seed=args.seed)
    result = run_backtest(settings, bars, args.journal)
    print(format_report(result.report, result.rejections))


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="daytrader", description="Rules-based day trading with a built-in paper broker.")
    parser.add_argument("--config", type=Path, help="TOML settings file (defaults are used if omitted)")
    parser.add_argument("--journal", default=MEMORY, help="SQLite journal path (default: in-memory)")
    commands = parser.add_subparsers(dest="command", required=True)

    backtest = commands.add_parser("backtest", help="replay historical 1-minute bars from CSV")
    backtest.add_argument("csv", type=Path)

    demo = commands.add_parser("demo", help="run on synthetic random-walk bars (should NOT be profitable)")
    demo.add_argument("--symbols", default="AAPL,MSFT,NVDA")
    demo.add_argument("--days", type=int, default=60)
    demo.add_argument("--seed", type=int, default=7)
    return parser


if __name__ == "__main__":
    main()
