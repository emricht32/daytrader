"""Historical bars from CSV: timestamp,symbol,open,high,low,close[,volume,trades,vwap].

Timestamps are ISO 8601 bar *start* times. Naive timestamps are treated as US/Eastern.
``trades`` and ``vwap`` are optional: a missing column or an empty cell means unknown.
"""

from __future__ import annotations

import csv
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path

from daytrader.market import ET
from daytrader.models import Bar

REQUIRED_COLUMNS = ("timestamp", "symbol", "open", "high", "low", "close")
COLUMNS = (*REQUIRED_COLUMNS, "volume", "trades", "vwap")


def load_csv(path: Path) -> list[Bar]:
    with path.open(newline="") as handle:
        reader = csv.DictReader(handle)
        missing = set(REQUIRED_COLUMNS) - set(reader.fieldnames or ())
        if missing:
            raise ValueError(f"{path}: missing columns {sorted(missing)}")
        bars = []
        for line, row in enumerate(reader, start=2):  # line 1 is the header
            try:
                bars.append(_parse(row))
            except ValueError as exc:
                raise ValueError(f"{path}:{line}: {exc}") from None
    bars.sort(key=lambda bar: (bar.ts, bar.symbol))
    return bars


def save_csv(bars: Iterable[Bar], path: Path) -> int:
    """Write bars in the format ``load_csv`` reads. Returns the row count."""
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with path.open("w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(COLUMNS)
        for bar in bars:
            writer.writerow((
                bar.ts.isoformat(), bar.symbol, bar.open, bar.high, bar.low, bar.close, bar.volume,
                "" if bar.trades is None else bar.trades, "" if bar.vwap is None else bar.vwap,
            ))
            count += 1
    return count


def _parse(row: dict[str, str]) -> Bar:
    ts = datetime.fromisoformat(row["timestamp"])
    ts = ts.replace(tzinfo=ET) if ts.tzinfo is None else ts.astimezone(ET)
    return Bar(
        symbol=row["symbol"].strip().upper(),
        ts=ts,
        open=float(row["open"]),
        high=float(row["high"]),
        low=float(row["low"]),
        close=float(row["close"]),
        volume=float(row.get("volume") or 0),
        trades=int(trades) if (trades := (row.get("trades") or "").strip()) else None,
        vwap=float(vwap) if (vwap := (row.get("vwap") or "").strip()) else None,
    )
